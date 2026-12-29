"""Zero-dependency stdio JSON-RPC 2.0 MCP server (2025-06-18 compliant)."""

from __future__ import annotations

from collections import deque
from contextlib import redirect_stdout
from io import StringIO
import json
import time
from typing import Any, Callable, TextIO

from slopberg import __version__

from .schemas import TOOL_SCHEMA_MAP, TOOL_SPECS
from .tools import McpContext, call_tool

PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
ERROR_STATUSES = frozenset({"unavailable", "permission_denied", "invalid_arguments"})
DEFAULT_MAX_CALLS_PER_MINUTE = 120


def _json_dumps(obj: Any) -> str:
    # ensure_ascii=True safely encodes any lone surrogates without crashing UTF-8 stdio streams.
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def _reject_constant(token: str) -> None:
    raise ValueError(f"Non-standard JSON constant not allowed: {token!r}")


def _rpc_error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def _is_valid_request_id(request_id: Any) -> bool:
    return (isinstance(request_id, str) and bool(request_id)) or (type(request_id) is int)


class McpSession:
    """Stateful MCP session tracking protocol initialization and bounded tool rate limits."""

    def __init__(
        self,
        *,
        max_calls_per_window: int = DEFAULT_MAX_CALLS_PER_MINUTE,
        window_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.initialized = False
        self.protocol_version: str | None = None
        self._max_calls = max(1, int(max_calls_per_window))
        self._window = float(window_seconds)
        self._clock = clock
        self._call_times: deque[float] = deque()

    def allow_tool_call(self) -> bool:
        now = self._clock()
        cutoff = now - self._window
        while self._call_times and self._call_times[0] <= cutoff:
            self._call_times.popleft()
        if len(self._call_times) >= self._max_calls:
            return False
        self._call_times.append(now)
        return True


def dispatch_request(
    request: Any,
    ctx: McpContext,
    *,
    session: McpSession | None = None,
) -> dict[str, Any] | None:
    """Handle one parsed JSON-RPC 2.0 message and return a response object (or None for valid notifications)."""
    if not isinstance(request, dict):
        return _rpc_error(None, -32600, "Invalid Request")
    if request.get("jsonrpc") != "2.0":
        return _rpc_error(None, -32600, "Invalid Request")
    method = request.get("method")
    if not isinstance(method, str) or not method:
        return _rpc_error(None, -32600, "Invalid Request")

    has_id = "id" in request
    if not has_id:
        # Notifications carry no id and receive no response.
        if method == "notifications/initialized" and session is not None:
            session.initialized = True
        return None

    request_id = request["id"]
    if not _is_valid_request_id(request_id):
        return _rpc_error(None, -32600, "Request id must be a non-empty string or integer")

    if method.startswith("notifications/"):
        return _rpc_error(request_id, -32600, "Notifications must not include a request id")

    params = request.get("params", {})
    if not isinstance(params, dict):
        return _rpc_error(request_id, -32602, "Invalid params")

    if method == "initialize":
        req_ver = params.get("protocolVersion")
        if req_ver is not None and not isinstance(req_ver, str):
            return _rpc_error(request_id, -32602, "protocolVersion must be a string")
        if "clientInfo" in params and not isinstance(params["clientInfo"], dict):
            return _rpc_error(request_id, -32602, "clientInfo must be an object")
        negotiated = req_ver if req_ver in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
        if session is not None:
            session.initialized = True
            session.protocol_version = negotiated
        result: dict[str, Any] = {
            "protocolVersion": negotiated,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "slopberg-mcp", "version": __version__},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": list(TOOL_SPECS)}
    elif method == "tools/call":
        if session is not None and not session.allow_tool_call():
            return _rpc_error(request_id, -32000, "Rate limit exceeded")
        name = params.get("name")
        arguments = params.get("arguments", {})
        if not isinstance(name, str) or not isinstance(arguments, dict):
            return _rpc_error(request_id, -32602, "Expected tool name string and arguments object")
        if name not in TOOL_SCHEMA_MAP:
            return _rpc_error(request_id, -32602, f"Unknown tool: {name}")
        # Protect JSON-RPC stdio wire from stray stdout prints in third-party plugins.
        with redirect_stdout(StringIO()):
            payload = call_tool(name, arguments, ctx)
        try:
            serialized = _json_dumps(payload)
        except (TypeError, ValueError):
            return _rpc_error(request_id, -32603, "Failed to serialize tool response")
        result = {
            "content": [{"type": "text", "text": serialized}],
            "structuredContent": payload,
            "isError": payload["status"] in ERROR_STATUSES,
        }
    else:
        return _rpc_error(request_id, -32601, f"Method not found: {method}")

    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def serve_stdio(
    stdin: TextIO,
    stdout: TextIO,
    ctx: McpContext,
    *,
    session: McpSession | None = None,
) -> None:
    """Line-delimited JSON-RPC 2.0 server loop over stdio with per-request serialization isolation."""
    active_session = session if session is not None else McpSession()
    for line in stdin:
        if not line.strip():
            continue
        try:
            request = json.loads(line, parse_constant=_reject_constant)
        except (ValueError, RecursionError):
            response: dict[str, Any] | None = _rpc_error(None, -32700, "Parse error")
        else:
            response = dispatch_request(request, ctx, session=active_session)
        if response is None:
            continue
        try:
            encoded = _json_dumps(response)
        except (TypeError, ValueError):
            fallback_id = response.get("id") if isinstance(response, dict) and _is_valid_request_id(response.get("id")) else None
            encoded = _json_dumps(_rpc_error(fallback_id, -32603, "Internal serialization error"))
        stdout.write(encoded + "\n")
        stdout.flush()


def parse_json_args(raw: str) -> Any:
    return json.loads(raw, parse_constant=_reject_constant)
