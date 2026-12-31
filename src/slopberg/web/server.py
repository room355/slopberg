"""Zero-dependency local Web Terminal server delegating to Slopberg's read-only MCP layer."""

from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
from pathlib import Path
import threading
from typing import Any, Mapping
from urllib.parse import parse_qs, unquote, urlparse

from slopberg import __version__
from slopberg.core.i18n import SUPPORTED_LOCALES
from slopberg.core.instruments import normalize_symbol
from slopberg.core.pit import close_cutoff, is_visible
from slopberg.core.privacy import PrivacyMode
from slopberg.mcp import MCP_SCHEMA_VERSION, TOOL_SPECS, McpContext, call_tool

from .terminal_data import (
    DEFAULT_COMPANY_BARS,
    build_company_view,
    build_liquidity_view,
    build_live_view,
    build_macro_view,
    build_market_risk_view,
    build_onboarding_view,
    build_portfolio_view,
    build_trades_view,
    build_watchlist_view,
)

STATIC_DIR = (Path(__file__).resolve().parent / "static").resolve()

_MIME_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".ttf": "font/ttf",
    ".woff2": "font/woff2",
    ".webmanifest": "application/manifest+json; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}

_SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; font-src 'self'; "
        "img-src 'self' data:; connect-src 'self'; manifest-src 'self'; base-uri 'none'; frame-ancestors 'none'"
    ),
}


def is_loopback_host(host: str) -> bool:
    cleaned = host.strip().lower().strip("[]")
    if cleaned in ("localhost", "127.0.0.1", "::1"):
        return True
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False


def _extract_hostname(host_header: str) -> str | None:
    raw = host_header.strip()
    if not raw or "/" in raw or "@" in raw or " " in raw:
        return None
    parsed = urlparse(f"http://{raw}")
    return parsed.hostname.lower() if parsed.hostname else None


def _json_bytes(payload: Any) -> bytes:
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("utf-8")


def _status_for_envelope(env: dict[str, Any]) -> int:
    st = env.get("status")
    if st == "invalid_arguments":
        return int(HTTPStatus.BAD_REQUEST)
    if st == "permission_denied":
        return int(HTTPStatus.FORBIDDEN)
    if st == "unavailable":
        return int(HTTPStatus.SERVICE_UNAVAILABLE)
    return int(HTTPStatus.OK)


def _first(query: dict[str, list[str]], key: str) -> str | None:
    vals = query.get(key)
    if not vals:
        return None
    val = vals[0].strip()
    return val if val else None


def _parse_bool(query: dict[str, list[str]], key: str, default: bool) -> bool:
    raw = _first(query, key)
    if raw is None:
        return default
    lower = raw.lower()
    if lower in ("1", "true", "yes", "on"):
        return True
    if lower in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"Query parameter {key!r} must be a boolean ('true' or 'false').")


def _parse_int(query: dict[str, list[str]], key: str, default: int, *, minimum: int, maximum: int) -> int:
    raw = _first(query, key)
    if raw is None:
        return default
    try:
        val = int(raw)
    except ValueError as exc:
        raise ValueError(f"Query parameter {key!r} must be an integer.") from exc
    if val < minimum or val > maximum:
        raise ValueError(f"Query parameter {key!r} must be between {minimum} and {maximum}.")
    return val


class WebApp:
    """Thread-safe, read-only HTTP router backing the Slopberg Web Terminal."""

    def __init__(
        self,
        ctx: McpContext,
        *,
        static_dir: Path | None = None,
        bound_host: str = "127.0.0.1",
    ) -> None:
        self._ctx = ctx
        self._static_dir = (static_dir or STATIC_DIR).resolve()
        self._bound_host = bound_host.strip().lower().strip("[]")
        self._lock = threading.RLock()

    @property
    def ctx(self) -> McpContext:
        return self._ctx

    def _is_host_allowed(self, hostname: str) -> bool:
        if is_loopback_host(self._bound_host):
            return is_loopback_host(hostname)
        if self._bound_host in ("0.0.0.0", "::", ""):
            return True
        return hostname == self._bound_host or is_loopback_host(hostname)

    def _validate_request_origin(self, request_headers: Mapping[str, str] | None) -> tuple[int, dict[str, str], bytes] | None:
        if not request_headers:
            return None
        lower_hdrs = {k.lower(): v for k, v in request_headers.items()}
        host_val = lower_hdrs.get("host")
        if host_val is not None:
            hostname = _extract_hostname(host_val)
            if hostname is None or not self._is_host_allowed(hostname):
                return self._error_response(
                    int(HTTPStatus.FORBIDDEN),
                    "INVALID_HOST",
                    "Request Host header is not permitted for this server binding.",
                )
        origin_val = lower_hdrs.get("origin")
        if origin_val is not None:
            parsed = urlparse(origin_val.strip())
            orig_host = parsed.hostname.lower() if parsed.hostname else None
            if parsed.scheme not in ("http", "https") or orig_host is None or not self._is_host_allowed(orig_host):
                return self._error_response(
                    int(HTTPStatus.FORBIDDEN),
                    "CROSS_ORIGIN_BLOCKED",
                    "Cross-origin requests are blocked by the local terminal server.",
                )
        return None

    def _call_mcp(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            return call_tool(tool_name, arguments, self._ctx)

    def _call_mcp_trailing(
        self,
        tool_name: str,
        base_args: dict[str, Any],
        *,
        list_key: str,
        tail_limit: int | None,
        page_limit: int = 500,
        max_pages: int = 1000,
    ) -> dict[str, Any]:
        """Retain the latest items, or all visible pages when tail_limit is None."""
        args = {**base_args, "limit": page_limit}
        env = self._call_mcp(tool_name, args)
        if env.get("status") not in ("ok", "partial") or not isinstance(env.get("data"), dict):
            return env
        collected = list(env["data"].get(list_key) or [])
        cursor = env.get("next_cursor")
        pages = 1
        while cursor and pages < max_pages:
            next_env = self._call_mcp(tool_name, {**args, "cursor": cursor})
            if next_env.get("status") not in ("ok", "partial") or not isinstance(next_env.get("data"), dict):
                break
            collected.extend(next_env["data"].get(list_key) or [])
            cursor = next_env.get("next_cursor")
            pages += 1
        truncated = bool(cursor)
        trailing = collected
        if tail_limit is not None:
            trailing = collected[-tail_limit:] if tail_limit > 0 else []
        merged_data = {
            **env["data"],
            list_key: trailing,
            "returned_trailing": len(trailing),
            "truncated": truncated,
        }
        return {**env, "data": merged_data, "next_cursor": None}

    def _json_response(self, status: int, payload: Any) -> tuple[int, dict[str, str], bytes]:
        body = _json_bytes(payload)
        headers = {
            **_SECURITY_HEADERS,
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": "no-store",
            "Content-Length": str(len(body)),
        }
        return status, headers, body

    def _error_response(self, status: int, code: str, message: str) -> tuple[int, dict[str, str], bytes]:
        return self._json_response(
            status,
            {
                "status": "invalid_arguments" if status == 400 else "error",
                "reason_code": code,
                "privacy_mode": self._ctx.privacy_mode.value,
                "warnings": [message],
                "data": None,
            },
        )

    def _serve_static(self, relpath: str) -> tuple[int, dict[str, str], bytes]:
        decoded = unquote(relpath)
        if not decoded or "\x00" in decoded or "\\" in decoded or decoded.startswith("/"):
            return self._error_response(int(HTTPStatus.NOT_FOUND), "NOT_FOUND", "Asset not found.")
        parts = Path(decoded).parts
        if any(p in ("", ".", "..") for p in parts):
            return self._error_response(int(HTTPStatus.NOT_FOUND), "NOT_FOUND", "Asset not found.")
        candidate = (self._static_dir / decoded).resolve()
        if not candidate.is_relative_to(self._static_dir) or not candidate.is_file():
            return self._error_response(int(HTTPStatus.NOT_FOUND), "NOT_FOUND", "Asset not found.")
        mime = _MIME_TYPES.get(candidate.suffix.lower())
        if mime is None:
            return self._error_response(int(HTTPStatus.NOT_FOUND), "NOT_FOUND", "Unsupported static asset type.")
        data = candidate.read_bytes()
        headers = {
            **_SECURITY_HEADERS,
            "Content-Type": mime,
            "Cache-Control": "no-cache",
            "Content-Length": str(len(data)),
        }
        return int(HTTPStatus.OK), headers, data

    def dispatch(
        self,
        method: str,
        raw_target: str,
        *,
        request_headers: Mapping[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        upper = method.upper()
        origin_err = self._validate_request_origin(request_headers)
        if origin_err is not None:
            status, headers, body = origin_err
            return status, headers, (b"" if upper == "HEAD" else body)

        if upper not in ("GET", "HEAD"):
            body = _json_bytes({"status": "error", "reason_code": "METHOD_NOT_ALLOWED"})
            headers = {
                **_SECURITY_HEADERS,
                "Allow": "GET, HEAD",
                "Content-Type": "application/json; charset=utf-8",
                "Cache-Control": "no-store",
                "Content-Length": str(len(body)),
            }
            return int(HTTPStatus.METHOD_NOT_ALLOWED), headers, body

        parsed = urlparse(raw_target)
        path = parsed.path
        query = parse_qs(parsed.query, keep_blank_values=False)

        if path in ("/", "/index.html"):
            status, headers, body = self._serve_static("index.html")
            return status, headers, (b"" if upper == "HEAD" else body)

        if path.startswith("/static/"):
            status, headers, body = self._serve_static(path[len("/static/") :])
            return status, headers, (b"" if upper == "HEAD" else body)

        if not path.startswith("/api/"):
            status, headers, body = self._error_response(int(HTTPStatus.NOT_FOUND), "NOT_FOUND", "Unknown route.")
            return status, headers, (b"" if upper == "HEAD" else body)

        try:
            status, headers, body = self._dispatch_api(path, query)
        except ValueError as exc:
            status, headers, body = self._error_response(int(HTTPStatus.BAD_REQUEST), "INVALID_QUERY", str(exc))
        return status, headers, (b"" if upper == "HEAD" else body)

    def _dispatch_api(self, path: str, query: dict[str, list[str]]) -> tuple[int, dict[str, str], bytes]:
        if path == "/api/meta":
            with self._lock:
                engines = [
                    {**entry.manifest.to_dict(), "source": entry.source}
                    for entry in self._ctx.registry.all_entries()
                ]
                as_of_day = self._ctx.provider.latest_session()
                if self._ctx.privacy_mode is PrivacyMode.RESEARCH:
                    watch_syms = {
                        normalize_symbol(inst.symbol)
                        for inst in self._ctx.provider.list_instruments(as_of=as_of_day)
                    }
                else:
                    cutoff = close_cutoff(as_of_day)
                    collected: list[str] = []
                    raw_pf = self._ctx.provider.get_portfolio_snapshot(
                        as_of=as_of_day,
                        cutoff_instant=cutoff,
                        privacy_mode=self._ctx.privacy_mode,
                    )
                    if raw_pf is not None and is_visible(
                        raw_pf.as_of, raw_pf.known_at, as_of=as_of_day, cutoff_instant=cutoff
                    ):
                        collected.extend(
                            pos.symbol
                            for pos in raw_pf.positions
                            if is_visible(pos.as_of, pos.known_at, as_of=as_of_day, cutoff_instant=cutoff)
                        )
                    collected.extend(self._ctx.provider.watchlist_symbols(as_of=as_of_day))
                    if not collected:
                        collected.extend(inst.symbol for inst in self._ctx.provider.list_instruments(as_of=as_of_day))
                    watch_syms = {normalize_symbol(sym) for sym in collected}
            try:
                _, onb_payload = build_onboarding_view(self._ctx, self._call_mcp)
                onb_summary = onb_payload.get("summary") if isinstance(onb_payload, dict) else None
            except Exception:
                onb_summary = None
            return self._json_response(
                int(HTTPStatus.OK),
                {
                    "version": __version__,
                    "schema_version": MCP_SCHEMA_VERSION,
                    "locale": self._ctx.config.locale,
                    "ui_default_locale": "zh-CN",
                    "supported_locales": list(SUPPORTED_LOCALES),
                    "privacy_mode": self._ctx.privacy_mode.value,
                    "provider_id": self._ctx.provider.provider_id,
                    "primary_engine": self._ctx.config.signals.primary,
                    "compare_engines": list(self._ctx.config.signals.compare),
                    "watch_universe_count": len(watch_syms),
                    "onboarding_summary": onb_summary,
                    "engines": engines,
                },
            )

        if path == "/api/health":
            env = self._call_mcp("get_data_status", {"include_engines": True})
            return self._json_response(_status_for_envelope(env), env)

        if path == "/api/mcp/tools":
            return self._json_response(
                int(HTTPStatus.OK),
                {
                    "schema_version": MCP_SCHEMA_VERSION,
                    "server_version": __version__,
                    "privacy_mode": self._ctx.privacy_mode.value,
                    "tools": list(TOOL_SPECS),
                },
            )

        if path == "/api/instruments":
            # Matches MCP list_instruments schema limit (1..100).
            args: dict[str, Any] = {"limit": _parse_int(query, "limit", 100, minimum=1, maximum=100)}
            if as_of := _first(query, "as_of"):
                args["as_of"] = as_of
            if asset_class := _first(query, "asset_class"):
                args["asset_classes"] = [asset_class]
            if cursor := _first(query, "cursor"):
                args["cursor"] = cursor
            env = self._call_mcp("list_instruments", args)
            return self._json_response(_status_for_envelope(env), env)

        if path == "/api/signals":
            args = {
                "view": "scan",
                "side": _first(query, "side") or "all",
                "actionable_only": _parse_bool(query, "actionable_only", False),
                "include_comparisons": _parse_bool(query, "include_comparisons", True),
            }
            if engine_id := _first(query, "engine_id"):
                args["engine_id"] = engine_id
            if as_of := _first(query, "as_of"):
                args["as_of"] = as_of
            if raw_syms := _first(query, "symbols"):
                args["symbols"] = [s.strip() for s in raw_syms.split(",") if s.strip()]
            env = self._call_mcp("get_research", args)
            return self._json_response(_status_for_envelope(env), env)

        if path.startswith("/api/ticker/"):
            raw_sym = unquote(path[len("/api/ticker/") :]).strip()
            if not raw_sym or "/" in raw_sym:
                return self._error_response(int(HTTPStatus.BAD_REQUEST), "INVALID_SYMBOL", "Invalid ticker path.")
            symbol = normalize_symbol(raw_sym)
            as_of = _first(query, "as_of")
            engine_id = _first(query, "engine_id")
            include_comp = _parse_bool(query, "include_comparisons", True)
            bars_limit = _parse_int(query, "bars_limit", 180, minimum=5, maximum=500)

            res_args: dict[str, Any] = {
                "view": "ticker",
                "symbol": symbol,
                "include_comparisons": include_comp,
            }
            if engine_id:
                res_args["engine_id"] = engine_id
            if as_of:
                res_args["as_of"] = as_of
            research_env = self._call_mcp("get_research", res_args)
            res_http = _status_for_envelope(research_env)
            if res_http != int(HTTPStatus.OK):
                return self._json_response(res_http, research_env)

            ts_args: dict[str, Any] = {
                "dataset": "prices",
                "symbols": [symbol],
                "interval": "1d",
            }
            fund_args: dict[str, Any] = {"symbols": [symbol], "period_type": "all", "periods": 8, "limit": 16}
            call_args: dict[str, Any] = {"mode": "quarters", "symbol": symbol, "max_quarters": 4, "limit": 8}
            if as_of:
                ts_args["as_of"] = as_of
                fund_args["as_of"] = as_of
                call_args["as_of"] = as_of

            # Fetch trailing bars so price charts always align with the latest evaluation session.
            prices_env = self._call_mcp_trailing("get_time_series", ts_args, list_key="points", tail_limit=bars_limit)
            funds_env = self._call_mcp("get_fundamentals", fund_args)
            calls_env = self._call_mcp("get_earnings_call_evidence", call_args)
            return self._json_response(
                res_http,
                {
                    "status": research_env.get("status"),
                    "reason_code": research_env.get("reason_code"),
                    "as_of": research_env.get("as_of"),
                    "known_at": research_env.get("known_at"),
                    "privacy_mode": self._ctx.privacy_mode.value,
                    "symbol": symbol,
                    "research": research_env,
                    "prices": prices_env,
                    "fundamentals": funds_env,
                    "earnings_calls": calls_env,
                },
            )

        if path == "/api/portfolio":
            view = _first(query, "view") or "overview"
            limit = _parse_int(query, "limit", 200, minimum=1, maximum=500)
            args = {"view": view, "limit": limit}
            if as_of := _first(query, "as_of"):
                args["as_of"] = as_of
            if start := _first(query, "start"):
                args["start"] = start
            if end := _first(query, "end"):
                args["end"] = end
            if sym := _first(query, "symbol"):
                args["symbol"] = sym
            cursor = _first(query, "cursor")
            if cursor:
                args["cursor"] = cursor
                env = self._call_mcp("get_portfolio", args)
            elif view == "history":
                env = self._call_mcp_trailing("get_portfolio", args, list_key="points", tail_limit=limit)
            else:
                env = self._call_mcp("get_portfolio", args)
            return self._json_response(_status_for_envelope(env), env)

        if path == "/api/market":
            as_of = _first(query, "as_of")
            mkt_args: dict[str, Any] = {"view": "market"}
            if as_of:
                mkt_args["as_of"] = as_of
            mkt_env = self._call_mcp("get_research", mkt_args)
            mkt_http = _status_for_envelope(mkt_env)
            if mkt_http != int(HTTPStatus.OK):
                return self._json_response(mkt_http, mkt_env)

            macro_series = list(self._ctx.provider.list_macro_series())
            macro_history: dict[str, Any] = {}
            if macro_series:
                ts_args = {
                    "dataset": "macro",
                    "symbols": macro_series[:10],
                    "interval": "1m",
                }
                if as_of:
                    ts_args["as_of"] = as_of
                macro_history = self._call_mcp_trailing("get_time_series", ts_args, list_key="points", tail_limit=200)
            return self._json_response(
                mkt_http,
                {
                    "status": mkt_env.get("status"),
                    "reason_code": mkt_env.get("reason_code"),
                    "as_of": mkt_env.get("as_of"),
                    "known_at": mkt_env.get("known_at"),
                    "privacy_mode": self._ctx.privacy_mode.value,
                    "market": mkt_env,
                    "macro_series": macro_history,
                },
            )

        # Rich 8-panel terminal routes (read-only, strictly PIT and privacy-enforced)
        if path == "/api/terminal/watchlist":
            code, payload = build_watchlist_view(
                self._ctx,
                self._call_mcp,
                engine_id=_first(query, "engine_id"),
                side=_first(query, "side") or "all",
                actionable_only=_parse_bool(query, "actionable_only", False),
                include_comparisons=_parse_bool(query, "include_comparisons", True),
                as_of=_first(query, "as_of"),
            )
            return self._json_response(code, payload)

        if path == "/api/terminal/portfolio":
            code, payload = build_portfolio_view(
                self._ctx,
                self._call_mcp,
                self._call_mcp_trailing,
                engine_id=_first(query, "engine_id"),
                as_of=_first(query, "as_of"),
            )
            return self._json_response(code, payload)

        if path == "/api/terminal/trades":
            code, payload = build_trades_view(
                self._ctx,
                self._call_mcp,
                self._call_mcp_trailing,
                as_of=_first(query, "as_of"),
            )
            return self._json_response(code, payload)

        if path.startswith("/api/terminal/company/"):
            raw_sym = unquote(path[len("/api/terminal/company/") :]).strip()
            if not raw_sym or "/" in raw_sym:
                return self._error_response(int(HTTPStatus.BAD_REQUEST), "INVALID_SYMBOL", "Invalid company symbol.")
            code, payload = build_company_view(
                self._ctx,
                self._call_mcp,
                self._call_mcp_trailing,
                raw_sym,
                engine_id=_first(query, "engine_id"),
                as_of=_first(query, "as_of"),
                include_comparisons=_parse_bool(query, "include_comparisons", True),
                bars_limit=_parse_int(query, "bars_limit", DEFAULT_COMPANY_BARS, minimum=20, maximum=400),
                call_query=_first(query, "call_query"),
                call_quarter=_first(query, "call_quarter"),
                call_section=_first(query, "call_section"),
            )
            return self._json_response(code, payload)

        if path == "/api/terminal/market-risk":
            code, payload = build_market_risk_view(
                self._ctx,
                self._call_mcp,
                self._call_mcp_trailing,
                as_of=_first(query, "as_of"),
                cutoff_instant=_first(query, "cutoff_instant"),
            )
            return self._json_response(code, payload)

        if path == "/api/terminal/liquidity":
            code, payload = build_liquidity_view(self._ctx, as_of=_first(query, "as_of"))
            return self._json_response(code, payload)

        if path == "/api/terminal/macro":
            code, payload = build_macro_view(
                self._ctx,
                self._call_mcp,
                self._call_mcp_trailing,
                as_of=_first(query, "as_of"),
            )
            return self._json_response(code, payload)

        if path == "/api/terminal/live":
            code, payload = build_live_view(self._ctx, as_of=_first(query, "as_of"))
            return self._json_response(code, payload)

        if path == "/api/terminal/onboarding":
            code, payload = build_onboarding_view(self._ctx, self._call_mcp)
            return self._json_response(code, payload)

        return self._error_response(int(HTTPStatus.NOT_FOUND), "NOT_FOUND", "Unknown API endpoint.")


class SlopbergHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], app: WebApp) -> None:
        self.app = app
        super().__init__(server_address, _SlopbergRequestHandler)


class _SlopbergRequestHandler(BaseHTTPRequestHandler):
    server: SlopbergHTTPServer

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - BaseHTTPRequestHandler signature
        # Quiet by default to keep stdout/stderr clean during tests and CLI use.
        return

    def _handle(self, method: str) -> None:
        status, headers, body = self.server.app.dispatch(
            method,
            self.path,
            request_headers=dict(self.headers.items()),
        )
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self) -> None:
        self._handle("GET")

    def do_HEAD(self) -> None:
        self._handle("HEAD")

    def do_POST(self) -> None:
        self._handle("POST")

    def do_PUT(self) -> None:
        self._handle("PUT")

    def do_DELETE(self) -> None:
        self._handle("DELETE")

    def do_PATCH(self) -> None:
        self._handle("PATCH")


def create_server(
    ctx: McpContext,
    *,
    host: str = "127.0.0.1",
    port: int = 8780,
    static_dir: Path | None = None,
) -> SlopbergHTTPServer:
    """Create a local-first ThreadingHTTPServer; refuses unauthenticated non-loopback private binds."""
    if not is_loopback_host(host) and ctx.privacy_mode is not PrivacyMode.RESEARCH:
        raise ValueError(
            f"Refusing unauthenticated non-loopback bind ({host!r}) when privacy_mode={ctx.privacy_mode.value!r}. "
            "Bind to 127.0.0.1/localhost/::1 or run with privacy_mode='research'."
        )
    app = WebApp(ctx, static_dir=static_dir, bound_host=host)
    return SlopbergHTTPServer((host, port), app)
