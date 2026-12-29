"""MCP 2025-06-18 JSON-RPC 2.0 protocol, outputSchema, wire safety, and CLI tests."""

from __future__ import annotations

from contextlib import redirect_stdout
from io import StringIO
import json
import unittest

from slopberg.cli import main
from slopberg.core.config import SlopbergConfig
from slopberg.core.privacy import PrivacyMode
from slopberg.mcp import MCP_SCHEMA_VERSION, TOOL_SPECS, McpContext, dispatch_request, serve_stdio
from slopberg.providers.demo import DemoProvider
from slopberg.signals.contracts import (
    ActionTier,
    Coverage,
    EngineManifest,
    SignalContext,
    SignalEvaluation,
    SignalSide,
)
from slopberg.signals.registry import EngineRegistry


class NoisyPluginEngine:
    """Plugin that prints to stdout to ensure MCP stdio wire framing stays uncorrupted."""

    manifest = EngineManifest(
        engine_id="noisy-stdout-v1",
        version="1.0.0",
        name="Noisy Stdout Engine",
        sides=(SignalSide.BUY,),
    )

    def evaluate(self, ctx: SignalContext) -> tuple[SignalEvaluation, ...]:
        print("STRAY STDOUT NOISE THAT MUST NEVER LEAK TO JSON-RPC WIRE")
        return (
            SignalEvaluation(
                engine_id=self.manifest.engine_id,
                engine_version=self.manifest.version,
                symbol=ctx.symbol,
                side=SignalSide.BUY,
                as_of=ctx.as_of,
                cutoff_instant=ctx.cutoff_instant,
                status="quiet",
                coverage=Coverage.COMPLETE,
                severity_rank=10,
                action_tier=ActionTier.QUIET,
                label="Quiet",
                summary="ok",
            ),
        )


def _make_ctx(privacy_mode: PrivacyMode = PrivacyMode.RESEARCH, extra_engines=()) -> McpContext:
    cfg = SlopbergConfig(privacy_mode=privacy_mode)
    provider = DemoProvider()
    registry = EngineRegistry.discover(include_entry_points=False, include_builtins=True)
    for eng in extra_engines:
        registry.register(eng)
    return McpContext.build(config=cfg, provider=provider, registry=registry)


class McpProtocolTests(unittest.TestCase):
    def test_exactly_eight_read_only_tools_with_input_and_output_schemas(self) -> None:
        names = [spec["name"] for spec in TOOL_SPECS]
        self.assertEqual(
            names,
            [
                "get_data_status",
                "list_instruments",
                "get_time_series",
                "get_fundamentals",
                "get_portfolio",
                "get_research",
                "get_earnings_call_evidence",
                "get_events",
            ],
        )
        for spec in TOOL_SPECS:
            self.assertTrue(spec["title"])
            self.assertEqual(spec["inputSchema"]["additionalProperties"], False, spec["name"])
            self.assertEqual(spec["outputSchema"]["properties"]["schema_version"]["const"], MCP_SCHEMA_VERSION)
            self.assertTrue(spec["annotations"]["readOnlyHint"])
            self.assertFalse(spec["annotations"]["destructiveHint"])

    def test_stdio_handshake_and_tool_dispatch_with_stdout_isolation(self) -> None:
        ctx = _make_ctx(extra_engines=(NoisyPluginEngine(),))
        requests = [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "get_research",
                        "arguments": {"view": "scan", "engine_id": "noisy-stdout-v1", "symbols": ["AAPL"]},
                    },
                }
            ),
            "{not valid json",
            '{"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":"get_data_status","arguments":{"x":NaN}}}',
        ]
        out = StringIO()
        serve_stdio(StringIO("\n".join(requests) + "\n"), out, ctx)

        lines = [line for line in out.getvalue().splitlines() if line.strip()]
        # 6 responses (notification produces no line) and ZERO stray stdout noise!
        self.assertEqual(len(lines), 6)
        responses = [json.loads(line) for line in lines]

        self.assertEqual(responses[0]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(responses[1]["result"], {})
        self.assertEqual(len(responses[2]["result"]["tools"]), 8)

        call_res = responses[3]["result"]
        self.assertFalse(call_res["isError"])
        self.assertEqual(call_res["structuredContent"]["status"], "ok")
        self.assertEqual(json.loads(call_res["content"][0]["text"]), call_res["structuredContent"])

        self.assertEqual(responses[4]["error"]["code"], -32700)
        self.assertEqual(responses[5]["error"]["code"], -32700)

    def test_unknown_tool_and_unknown_method_error_codes(self) -> None:
        ctx = _make_ctx()
        bad_tool = dispatch_request(
            {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "no_such_tool", "arguments": {}}},
            ctx,
        )
        assert bad_tool is not None
        self.assertEqual(bad_tool["error"]["code"], -32602)

        bad_method = dispatch_request({"jsonrpc": "2.0", "id": 11, "method": "resources/list"}, ctx)
        assert bad_method is not None
        self.assertEqual(bad_method["error"]["code"], -32601)

    def test_mcp_cli_list_tools_and_single_call(self) -> None:
        buf = StringIO()
        with redirect_stdout(buf):
            code = main(["mcp", "--list-tools"])
        self.assertEqual(code, 0)
        specs = json.loads(buf.getvalue())
        self.assertEqual(len(specs), 8)

        buf2 = StringIO()
        with redirect_stdout(buf2):
            code2 = main(["mcp", "--call", "get_data_status", "--args", "{}"])
        self.assertEqual(code2, 0)
        payload = json.loads(buf2.getvalue())
        self.assertEqual(payload["status"], "ok")

        buf3 = StringIO()
        with redirect_stdout(buf3):
            code3 = main(["mcp", "--privacy-mode", "research", "--call", "get_portfolio", "--args", '{"view":"overview"}'])
        self.assertEqual(code3, 1)
        denied = json.loads(buf3.getvalue())
        self.assertEqual(denied["status"], "permission_denied")
        self.assertEqual(denied["reason_code"], "REDACTED_BY_PRIVACY_MODE")


if __name__ == "__main__":
    unittest.main()
