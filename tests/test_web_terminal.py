"""Tests for M3 strategy-agnostic Web Terminal server, APIs, privacy, and security headers."""

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import threading
import unittest
from urllib.error import URLError
from urllib.request import urlopen

from slopberg.core.config import SlopbergConfig
from slopberg.core.privacy import PrivacyMode
from slopberg.mcp import TOOL_SPECS, McpContext
from slopberg.providers.demo import DemoProvider
from slopberg.signals.registry import EngineRegistry
from slopberg.web import STATIC_DIR, WebApp, create_server, is_loopback_host
from slopberg.web.server import _SlopbergRequestHandler


class TestWebTerminal(unittest.TestCase):
    def _make_app(self, privacy: PrivacyMode = PrivacyMode.RESEARCH) -> WebApp:
        cfg = SlopbergConfig(privacy_mode=privacy)
        ctx = McpContext.build(config=cfg, provider=DemoProvider(), registry=EngineRegistry.discover())
        return WebApp(ctx)

    def test_static_assets_security_headers_and_path_traversal_blocked(self) -> None:
        app = self._make_app()
        status, headers, body = app.dispatch("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["Content-Type"])
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["X-Frame-Options"], "DENY")
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        self.assertIn("script-src 'self'", headers["Content-Security-Policy"])
        self.assertNotIn("unsafe-inline", headers["Content-Security-Policy"])
        self.assertIn(b"/static/app.js", body)

        for asset in ("styles.css", "app.js"):
            st, hdrs, data = app.dispatch("GET", f"/static/{asset}")
            self.assertEqual(st, 200)
            self.assertGreater(len(data), 100)
            self.assertIn("Content-Security-Policy", hdrs)

        # HEAD returns headers with empty body
        st_head, _, body_head = app.dispatch("HEAD", "/static/app.js")
        self.assertEqual(st_head, 200)
        self.assertEqual(body_head, b"")

        # Read-only: POST/PUT/DELETE rejected with 405
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            st_m, hdrs_m, _ = app.dispatch(method, "/api/meta")
            self.assertEqual(st_m, 405)
            self.assertEqual(hdrs_m["Allow"], "GET, HEAD")

        # Path traversal attacks must all return 404
        for attack in (
            "/static/../server.py",
            "/static/%2e%2e/server.py",
            "/static/..%5cserver.py",
            "/static//etc/passwd",
        ):
            st_att, _, _ = app.dispatch("GET", attack)
            self.assertEqual(st_att, 404, f"Expected 404 for {attack}")

        self.assertTrue((STATIC_DIR / "index.html").is_file())
        self.assertTrue(is_loopback_host("127.0.0.1"))
        self.assertTrue(is_loopback_host("localhost"))
        self.assertFalse(is_loopback_host("0.0.0.0"))

    def test_api_endpoints_and_engine_switching(self) -> None:
        app = self._make_app(PrivacyMode.RESEARCH)

        st, hdrs, body = app.dispatch("GET", "/api/meta")
        self.assertEqual(st, 200)
        self.assertEqual(hdrs["Cache-Control"], "no-store")
        meta = json.loads(body)
        self.assertEqual(meta["privacy_mode"], "research")
        self.assertIn("value-momentum-v1", {e["engine_id"] for e in meta["engines"]})
        self.assertIn("ma-trend-v1", {e["engine_id"] for e in meta["engines"]})

        # MCP tools sidebar endpoint exposes all 8 read-only tool specs
        st_tools, _, body_tools = app.dispatch("GET", "/api/mcp/tools")
        self.assertEqual(st_tools, 200)
        tools_doc = json.loads(body_tools)
        self.assertEqual(len(tools_doc["tools"]), len(TOOL_SPECS))

        # Signals API supports switching engine_id dynamically
        st_sig1, _, b_sig1 = app.dispatch("GET", "/api/signals?engine_id=value-momentum-v1&include_comparisons=true")
        st_sig2, _, b_sig2 = app.dispatch("GET", "/api/signals?engine_id=ma-trend-v1&include_comparisons=false")
        self.assertEqual(st_sig1, 200)
        self.assertEqual(st_sig2, 200)
        self.assertEqual(json.loads(b_sig1)["data"]["primary_engine_id"], "value-momentum-v1")
        self.assertEqual(json.loads(b_sig2)["data"]["primary_engine_id"], "ma-trend-v1")

        # Unknown engine returns 400
        st_bad, _, _ = app.dispatch("GET", "/api/signals?engine_id=nonexistent-v9")
        self.assertEqual(st_bad, 400)

        # Ticker composite endpoint
        st_tk, _, b_tk = app.dispatch("GET", "/api/ticker/AAPL?engine_id=value-momentum-v1")
        self.assertEqual(st_tk, 200)
        tk_doc = json.loads(b_tk)
        self.assertEqual(tk_doc["symbol"], "AAPL")
        self.assertEqual(tk_doc["research"]["status"], "ok")
        self.assertGreater(len(tk_doc["prices"]["data"]["points"]), 50)
        self.assertGreater(len(tk_doc["fundamentals"]["data"]["records"]), 0)
        self.assertGreater(len(tk_doc["earnings_calls"]["data"]["quarters"]), 0)

        # Market & Health endpoints
        st_mkt, _, b_mkt = app.dispatch("GET", "/api/market")
        self.assertEqual(st_mkt, 200)
        self.assertIsNotNone(json.loads(b_mkt)["market"]["data"]["vix"])

        st_hlth, _, b_hlth = app.dispatch("GET", "/api/health")
        self.assertEqual(st_hlth, 200)
        self.assertEqual(json.loads(b_hlth)["data"]["provider_id"], "demo")

    def test_portfolio_privacy_enforcement_across_tiers(self) -> None:
        # RESEARCH -> 403 permission_denied
        st_r, _, b_r = self._make_app(PrivacyMode.RESEARCH).dispatch("GET", "/api/portfolio?view=overview")
        self.assertEqual(st_r, 403)
        self.assertEqual(json.loads(b_r)["reason_code"], "REDACTED_BY_PRIVACY_MODE")

        # ANALYTICS -> 200 with weights, total_value=None; transactions -> 403
        app_a = self._make_app(PrivacyMode.ANALYTICS)
        st_a, _, b_a = app_a.dispatch("GET", "/api/portfolio?view=overview")
        self.assertEqual(st_a, 200)
        doc_a = json.loads(b_a)
        self.assertIsNone(doc_a["data"]["total_value"])
        self.assertIn("asset_class_weights", doc_a["data"])

        st_atx, _, _ = app_a.dispatch("GET", "/api/portfolio?view=transactions")
        self.assertEqual(st_atx, 403)

        # PERSONAL -> 200 with monetary values and transactions
        app_p = self._make_app(PrivacyMode.PERSONAL)
        st_p, _, b_p = app_p.dispatch("GET", "/api/portfolio?view=overview")
        self.assertEqual(st_p, 200)
        self.assertIsNotNone(json.loads(b_p)["data"]["total_value"])
        st_ptx, _, b_ptx = app_p.dispatch("GET", "/api/portfolio?view=transactions")
        self.assertEqual(st_ptx, 200)
        self.assertGreater(len(json.loads(b_ptx)["data"]["transactions"]), 0)

    def test_http_request_handler_wire_framing(self) -> None:
        app = self._make_app(PrivacyMode.RESEARCH)

        class _FakeSocket:
            def __init__(self, raw_request: bytes) -> None:
                self._in = BytesIO(raw_request)
                self._out = BytesIO()

            def makefile(self, mode: str, *_args: object, **_kwargs: object) -> BytesIO:
                return self._in if "r" in mode else self._out

            def sendall(self, data: bytes) -> None:
                self._out.write(data)

            @property
            def response_bytes(self) -> bytes:
                return self._out.getvalue()

        class _FakeServer:
            def __init__(self, web_app: WebApp) -> None:
                self.app = web_app

        sock = _FakeSocket(b"GET /api/meta HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        _SlopbergRequestHandler(sock, ("127.0.0.1", 12345), _FakeServer(app))  # type: ignore[arg-type]
        raw = sock.response_bytes.decode("utf-8")
        self.assertTrue(raw.startswith("HTTP/1.0 200 OK\r\n"))
        self.assertIn("X-Content-Type-Options: nosniff\r\n", raw)
        body = raw.split("\r\n\r\n", 1)[1]
        self.assertEqual(json.loads(body)["provider_id"], "demo")

    def test_live_loopback_http_server_smoke(self) -> None:
        cfg = SlopbergConfig(privacy_mode=PrivacyMode.RESEARCH)
        ctx = McpContext.build(config=cfg, provider=DemoProvider(), registry=EngineRegistry.discover())
        try:
            server = create_server(ctx, host="127.0.0.1", port=0)
        except PermissionError:
            self.skipTest("Loopback socket binding restricted in sandbox")
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            try:
                with urlopen(f"http://127.0.0.1:{port}/api/meta", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    doc = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(doc["provider_id"], "demo")
            except URLError as exc:
                if isinstance(exc.reason, PermissionError):
                    self.skipTest("Loopback socket connection restricted in sandbox")
                raise
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
