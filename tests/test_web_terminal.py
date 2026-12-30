"""Tests for M3 strategy-agnostic Web Terminal server, APIs, privacy, and security headers."""

from __future__ import annotations

from datetime import date
from io import BytesIO
import json
from pathlib import Path
import shlex
import tempfile
import threading
import tomllib
import unittest
from urllib.error import URLError
from urllib.request import urlopen

from slopberg.core.config import SlopbergConfig
from slopberg.core.pit import Bar, close_cutoff
from slopberg.core.privacy import PrivacyMode
from slopberg.mcp import TOOL_SPECS, McpContext
from slopberg.providers.demo import DemoProvider
from slopberg.providers.local import LocalCompositeProvider, save_bars_json
from slopberg.signals.builtins.value_momentum import wilder_rsi
from slopberg.signals.registry import EngineRegistry
from slopberg.web import STATIC_DIR, WebApp, create_server, is_loopback_host
from slopberg.web.server import _SlopbergRequestHandler
from slopberg.web.terminal_data import _compute_portfolio_risk_metrics, _rolling_wilder_rsi, build_onboarding_view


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

        for asset, expected_mime in (
            ("styles.css", "text/css"),
            ("app.js", "application/javascript"),
            ("js/core.js", "application/javascript"),
            ("js/charts.js", "application/javascript"),
            ("js/views_research.js", "application/javascript"),
            ("js/views_trading.js", "application/javascript"),
            ("js/views_market.js", "application/javascript"),
            ("js/views_onboarding.js", "application/javascript"),
            ("js/guide.js", "application/javascript"),
            ("css/portfolio.css", "text/css"),
            ("css/macro.css", "text/css"),
            ("css/monitor.css", "text/css"),
            ("css/forward.css", "text/css"),
            ("fonts/Silkscreen-Regular.ttf", "font/ttf"),
            ("fonts/fusion-pixel/fusion-pixel-12px-proportional-zh_hans.otf.woff2", "font/woff2"),
            ("icon.svg", "image/svg+xml"),
            ("favicon-32.png", "image/png"),
            ("manifest.webmanifest", "application/manifest+json"),
        ):
            st, hdrs, data = app.dispatch("GET", f"/static/{asset}")
            self.assertEqual(st, 200, f"Expected 200 for /static/{asset}")
            self.assertIn(expected_mime, hdrs["Content-Type"])
            self.assertGreater(len(data), 50)
            self.assertIn("Content-Security-Policy", hdrs)
            self.assertIn("font-src 'self'", hdrs["Content-Security-Policy"])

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
        self.assertEqual(meta["ui_default_locale"], "zh-CN")
        self.assertGreater(meta["watch_universe_count"], 0)
        self.assertTrue(meta["onboarding_summary"]["is_demo"])
        self.assertTrue(meta["onboarding_summary"]["banner_needed"])
        self.assertIn("value-momentum-v1", {e["engine_id"] for e in meta["engines"]})
        self.assertIn("ma-trend-v1", {e["engine_id"] for e in meta["engines"]})

        # /api/meta must succeed across all privacy tiers (research, analytics, personal)
        for mode in (PrivacyMode.ANALYTICS, PrivacyMode.PERSONAL):
            st_m, _, b_m = self._make_app(mode).dispatch("GET", "/api/meta")
            self.assertEqual(st_m, 200, f"/api/meta failed in {mode.value}")
            m_doc = json.loads(b_m)
            self.assertEqual(m_doc["privacy_mode"], mode.value)
            self.assertGreater(m_doc["watch_universe_count"], 0)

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

    def test_terminal_eight_panel_routes_and_privacy_isolation(self) -> None:
        # Portfolio & Trades enforce 3-tier privacy cleanly
        app_r = self._make_app(PrivacyMode.RESEARCH)
        st_pf_r, _, b_pf_r = app_r.dispatch("GET", "/api/terminal/portfolio")
        self.assertEqual(st_pf_r, 403)
        self.assertEqual(json.loads(b_pf_r)["reason_code"], "REDACTED_BY_PRIVACY_MODE")

        st_tr_r, _, _ = app_r.dispatch("GET", "/api/terminal/trades")
        self.assertEqual(st_tr_r, 403)

        app_a = self._make_app(PrivacyMode.ANALYTICS)
        st_pf_a, _, b_pf_a = app_a.dispatch("GET", "/api/terminal/portfolio?engine_id=ma-trend-v1")
        self.assertEqual(st_pf_a, 200)
        pf_a = json.loads(b_pf_a)
        self.assertIsNone(pf_a["overview"]["total_value"])
        self.assertEqual(pf_a["risk_review"]["engine_id"], "ma-trend-v1")
        self.assertGreater(pf_a["risk_metrics"]["risk_free_rate_used"], 0.0)
        self.assertNotEqual(pf_a["risk_metrics"]["risk_free_source"], "default_zero")

        st_tr_a, _, b_tr_a = app_a.dispatch("GET", "/api/terminal/trades")
        self.assertEqual(st_tr_a, 200)
        tr_a = json.loads(b_tr_a)
        self.assertEqual(tr_a["ledger_status"], "redacted_analytics")
        self.assertEqual(tr_a["transactions"], [])
        self.assertIsNone(tr_a["summary"]["transaction_count"])

        # Personal mode exposes full portfolio & ledger + invalid engine_id/as_of return 400
        app_p = self._make_app(PrivacyMode.PERSONAL)
        st_pf_p, _, b_pf_p = app_p.dispatch("GET", "/api/terminal/portfolio")
        self.assertEqual(st_pf_p, 200)
        pf_p = json.loads(b_pf_p)
        self.assertIsNotNone(pf_p["overview"]["total_value"])
        self.assertGreater(len(pf_p["risk_review"]["evaluations"]), 0)

        st_pf_bad, _, _ = app_p.dispatch("GET", "/api/terminal/portfolio?engine_id=missing-v9")
        self.assertEqual(st_pf_bad, 400)

        st_tr_p, _, b_tr_p = app_p.dispatch("GET", "/api/terminal/trades")
        self.assertEqual(st_tr_p, 200)
        tr_p = json.loads(b_tr_p)
        self.assertEqual(tr_p["ledger_status"], "ready")
        self.assertGreater(len(tr_p["transactions"]), 0)

        st_tr_bad, _, _ = app_p.dispatch("GET", "/api/terminal/trades?as_of=not-a-date")
        self.assertEqual(st_tr_bad, 400)

        # Company research with K-line SMA/RSI and earnings call keyword search
        st_co, _, b_co = app_r.dispatch("GET", "/api/terminal/company/AAPL?call_query=margin&engine_id=ma-trend-v1")
        self.assertEqual(st_co, 200)
        co = json.loads(b_co)
        self.assertEqual(co["symbol"], "AAPL")
        self.assertGreater(len(co["kline"]["bars"]), 50)
        self.assertIsNotNone(co["kline"]["latest_indicators"]["sma20"])
        self.assertIsNotNone(co["kline"]["latest_indicators"]["rsi14"])
        self.assertGreater(len(co["fundamentals"]), 0)
        self.assertEqual(co["earnings_calls"]["query"], "margin")
        self.assertGreater(len(co["earnings_calls"]["excerpts"]), 0)

        # Market Risk, Liquidity, Macro, and Fed Live endpoints
        st_mr, _, b_mr = app_r.dispatch("GET", "/api/terminal/market-risk")
        self.assertEqual(st_mr, 200)
        mr = json.loads(b_mr)
        self.assertEqual(len(mr["overview"]["tiles"]), 4)
        self.assertEqual(len(mr["expected_moves"]["horizons"]), 3)
        self.assertIsNotNone(mr["cross_market"]["dxy_5d_pct"])
        self.assertIsNotNone(mr["cross_market"]["dxy_20d_pct"])

        st_lq, _, b_lq = app_r.dispatch("GET", "/api/terminal/liquidity")
        self.assertEqual(st_lq, 200)
        lq = json.loads(b_lq)
        self.assertEqual(len(lq["forward_weeks"]), 8)
        self.assertGreater(len(lq["balance_sheet"]), 0)

        st_mc, _, b_mc = app_r.dispatch("GET", "/api/terminal/macro")
        self.assertEqual(st_mc, 200)
        mc = json.loads(b_mc)
        self.assertEqual(len(mc["overview_tiles"]), 4)
        self.assertGreater(len(mc["calendar"]), 0)
        self.assertIsNotNone(mc["fomc_diff"])

        st_lv, _, b_lv = app_r.dispatch("GET", "/api/terminal/live")
        self.assertEqual(st_lv, 200)
        lv = json.loads(b_lv)
        self.assertEqual(len(lv["sessions"]), 1)
        self.assertGreater(len(lv["sessions"][0]["signals"]), 0)

        # Malformed as_of rejected consistently with HTTP 400 across all terminal routes
        for route in (
            "/api/terminal/market-risk?as_of=bad-date",
            "/api/terminal/liquidity?as_of=bad-date",
            "/api/terminal/macro?as_of=bad-date",
            "/api/terminal/live?as_of=bad-date",
        ):
            st_bad, _, _ = app_r.dispatch("GET", route)
            self.assertEqual(st_bad, 400, f"Expected 400 for {route}")

    def test_local_provider_never_fabricates_demo_numbers_and_rejects_nan_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            # Plant a non-finite JSON payload to verify _read_optional_local_json ignores it safely
            (data_dir / "liquidity.json").write_text('{"status":"ok","summary":{"tga_b":NaN}}', encoding="utf-8")
            cfg = SlopbergConfig(privacy_mode=PrivacyMode.RESEARCH)
            ctx = McpContext.build(
                config=cfg,
                provider=LocalCompositeProvider(data_dir=data_dir),
                registry=EngineRegistry.discover(),
            )
            app = WebApp(ctx)

            st_mr, _, b_mr = app.dispatch("GET", "/api/terminal/market-risk")
            self.assertEqual(st_mr, 200)
            mr = json.loads(b_mr)
            self.assertEqual(mr["status"], "empty")
            self.assertIsNone(mr["vix"]["vix"])
            self.assertEqual(mr["vix"]["series"], [])
            self.assertEqual(mr["expected_moves"]["horizons"], [])
            self.assertIsNone(mr["cross_market"]["dxy"])

            st_mc, _, b_mc = app.dispatch("GET", "/api/terminal/macro")
            self.assertEqual(st_mc, 200)
            mc = json.loads(b_mc)
            self.assertEqual(mc["status"], "empty")
            self.assertIsNone(mc["fomc_diff"])
            self.assertEqual(mc["calendar"], [])
            for grp in mc["groups"]:
                for item in grp["items"]:
                    self.assertIsNone(item["value"])

            st_lq, _, b_lq = app.dispatch("GET", "/api/terminal/liquidity")
            self.assertEqual(st_lq, 200)
            self.assertEqual(json.loads(b_lq)["status"], "empty")

            st_lv, _, b_lv = app.dispatch("GET", "/api/terminal/live")
            self.assertEqual(st_lv, 200)
            self.assertEqual(json.loads(b_lv)["status"], "empty")

    def test_static_frontend_has_no_news_or_private_course_terms(self) -> None:
        # Constructed without embedding private literals directly in repository text
        forbidden = (
            "新闻" + "情报",
            "news" + "-intel",
            "course" + "_review",
            "三" + "灯",
            "Talk" + "Jun",
            "plan" + "_433",
            "holding-risk" + "-score",
        )
        for path in STATIC_DIR.rglob("*"):
            if path.is_file() and path.suffix.lower() in (".html", ".css", ".js", ".webmanifest"):
                text = path.read_text(encoding="utf-8")
                for term in forbidden:
                    self.assertNotIn(term, text, f"Forbidden term found in {path}")

    def test_codex_review_regressions_privacy_pit_numerics_and_pagination(self) -> None:
        # 1 & 2 & 7: Symlink escape blocked, 1e309 rejected, malformed calendar safe, PIT cutoffs enforced
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            secret = data_dir / "watchlist.json"
            secret.write_text(json.dumps({"as_of": "2026-01-01", "symbols": ["SECRET"]}), encoding="utf-8")
            (data_dir / "liquidity.json").symlink_to(secret)
            # Malformed calendar + future realized event + future FOMC diff + 1e309 live json
            (data_dir / "macro_calendar.json").write_text(
                json.dumps(
                    {
                        "events": [
                            {},
                            {
                                "event_id": "future-cpi",
                                "tier": 1,
                                "name_zh": "Future CPI",
                                "status": "released_complete",
                                "scheduled_date_et": "2026-06-15",
                                "actual": "9.9%",
                            },
                        ],
                        "fomc_diff": {
                            "as_of": "2026-06-20",
                            "prev_meeting": "2026-05",
                            "curr_meeting": "2026-06",
                            "paragraphs": [{"status": "added", "text": "Future leak"}],
                        },
                    }
                ),
                encoding="utf-8",
            )
            (data_dir / "live_sessions.json").write_text('{"sessions":[{"started_at":"2026-01-01","x":1e309}]}', encoding="utf-8")

            ctx = McpContext.build(
                config=SlopbergConfig(privacy_mode=PrivacyMode.RESEARCH),
                provider=LocalCompositeProvider(data_dir=data_dir),
                registry=EngineRegistry.discover(),
            )
            app = WebApp(ctx)

            # Symlink must NOT be read or leak watchlist
            st_lq, _, b_lq = app.dispatch("GET", "/api/terminal/liquidity?as_of=2026-02-01")
            self.assertEqual(st_lq, 200)
            lq_doc = json.loads(b_lq)
            self.assertEqual(lq_doc["status"], "empty")
            self.assertNotIn("symbols", lq_doc)

            # Malformed event skipped without KeyError, future actual suppressed, future FOMC diff hidden
            st_mc, _, b_mc = app.dispatch("GET", "/api/terminal/macro?as_of=2026-02-01")
            self.assertEqual(st_mc, 200)
            mc_doc = json.loads(b_mc)
            self.assertEqual(mc_doc["status"], "partial")
            self.assertIsNone(mc_doc["fomc_diff"])
            self.assertEqual(len(mc_doc["calendar"]), 1)
            self.assertEqual(mc_doc["calendar"][0]["status"], "awaiting_release")
            self.assertIsNone(mc_doc["calendar"][0]["actual"])

            # 1e309 overflow JSON safely ignored
            st_lv, _, b_lv = app.dispatch("GET", "/api/terminal/live?as_of=2026-02-01")
            self.assertEqual(st_lv, 200)
            self.assertEqual(json.loads(b_lv)["status"], "empty")

            # Empty portfolio still validates invalid engine_id with 400
            ctx_p = McpContext.build(
                config=SlopbergConfig(privacy_mode=PrivacyMode.PERSONAL),
                provider=LocalCompositeProvider(data_dir=data_dir),
                registry=EngineRegistry.discover(),
            )
            st_bad_eng, _, _ = WebApp(ctx_p).dispatch("GET", "/api/terminal/portfolio?engine_id=does-not-exist")
            self.assertEqual(st_bad_eng, 400)

        # 6 & 8: Arithmetic Sharpe/Sortino & strict consecutive benchmark beta alignment
        pts = []
        nav = 100.0
        b_cum = 0.0
        for i in range(25):
            r = 0.10 if i % 2 == 1 else -0.10
            if i > 0:
                nav *= 1.0 + r
                b_cum = ((1.0 + b_cum / 100.0) * (1.0 + r) - 1.0) * 100.0
            pts.append(
                {
                    "as_of": f"2026-01-{i + 1:02d}",
                    "nav_index": nav,
                    "daily_return_pct": 0.0 if i == 0 else r * 100.0,
                    # Introduce a missing benchmark observation mid-series
                    "benchmark_cumulative_return_pct": None if i == 10 else b_cum,
                }
            )
        rm = _compute_portfolio_risk_metrics(pts, rf_annual=0.0, rf_label="0%", rf_label_en="0%", rf_source="test")
        self.assertEqual(rm["status"], "available")
        self.assertAlmostEqual(rm["sharpe_ratio"], 0.0, places=2)
        self.assertAlmostEqual(rm["sortino_ratio"], 0.0, places=2)
        # With reset-on-gap, perfectly tracking series still has beta == 1.00
        self.assertAlmostEqual(rm["beta_vs_benchmark"], 1.0, places=2)

        # 9: Rolling Wilder RSI matches default signal engine Wilder RSI exactly
        sample_closes = [100.0 + (i * 0.7) + ((i % 3) - 1) * 1.4 for i in range(40)]
        self.assertEqual(_rolling_wilder_rsi(sample_closes, 14)[-1], wilder_rsi(sample_closes, 14))

        # 11, 12, 14, 16: Demo market-risk reads actual nested DXY/WTI, 252-day scaling, chronological Tier-1
        app_demo = self._make_app(PrivacyMode.RESEARCH)
        st_mr, _, b_mr = app_demo.dispatch("GET", "/api/terminal/market-risk")
        self.assertEqual(st_mr, 200)
        mr = json.loads(b_mr)
        self.assertAlmostEqual(mr["cross_market"]["dxy"], 103.64, places=2)
        self.assertAlmostEqual(mr["cross_market"]["dxy_5d_pct"], 0.44, places=2)
        self.assertAlmostEqual(mr["cross_market"]["dxy_20d_pct"], -0.21, places=2)
        self.assertAlmostEqual(mr["cross_market"]["wti_oil"], 81.99, places=2)
        # Final VIX series point equals headline VIX
        self.assertAlmostEqual(mr["vix"]["series"][-1]["vix"], mr["vix"]["vix"], places=2)
        self.assertEqual(mr["expected_moves"]["spx_proxy_source"], "SPY×10")

        # Chronological next Tier-1 selects NFP (+10d) before FOMC (+29d)
        st_mc_d, _, b_mc_d = app_demo.dispatch("GET", "/api/terminal/macro")
        self.assertEqual(st_mc_d, 200)
        mc_d = json.loads(b_mc_d)
        self.assertEqual(mc_d["hero"]["next_tier1"]["event_id"], "evt-nfp-next")
        # Historical as_of must not return future 2026-12 FOMC periods
        st_mc_old, _, b_mc_old = app_demo.dispatch("GET", "/api/terminal/macro?as_of=2024-04-03")
        self.assertEqual(st_mc_old, 200)
        mc_old = json.loads(b_mc_old)
        if mc_old["fomc_diff"]:
            self.assertLessEqual(mc_old["fomc_diff"]["curr_meeting"], "2024-04")

        # 4 & 5: Batching 26+ holdings & paginating >200 trades
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            # Write 26 distinct symbols with 1 trade each + 180 extra buys on S00 => 206 total trades!
            rows = ["trade_date,symbol,action,quantity,price,fees,currency,note"]
            prices_dir = data_dir / "prices"
            prices_dir.mkdir()
            for idx in range(26):
                sym = f"S{idx:02d}"
                rows.append(f"2026-01-05,{sym},buy,1,100.0,1.0,USD,init")
                save_bars_json(
                    prices_dir / f"{sym}.json",
                    [
                        Bar(date=date(2026, 1, 5), open=100.0, high=101.0, low=99.0, close=100.0, volume=1000, close_at=close_cutoff(date(2026, 1, 5))),
                        Bar(date=date(2026, 1, 6), open=100.0, high=102.0, low=99.0, close=101.0, volume=1000, close_at=close_cutoff(date(2026, 1, 6))),
                    ],
                )
            for j in range(180):
                rows.append(f"2026-01-06,S00,buy,1,101.0,1.0,USD,extra-{j}")
            (data_dir / "trades.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")

            ctx_big = McpContext.build(
                config=SlopbergConfig(privacy_mode=PrivacyMode.PERSONAL),
                provider=LocalCompositeProvider(data_dir=data_dir),
                registry=EngineRegistry.discover(),
            )
            app_big = WebApp(ctx_big)

            # 26 holdings must NOT fail MCP's 25-symbol scan limit
            st_pf_big, _, b_pf_big = app_big.dispatch("GET", "/api/terminal/portfolio")
            self.assertEqual(st_pf_big, 200)
            pf_big = json.loads(b_pf_big)
            self.assertEqual(len(pf_big["overview"]["positions"]), 26)
            self.assertEqual(len(pf_big["risk_review"]["evaluations"]), 26)

            # 206 trades must ALL be aggregated (not truncated at 200)
            st_tr_big, _, b_tr_big = app_big.dispatch("GET", "/api/terminal/trades")
            self.assertEqual(st_tr_big, 200)
            tr_big = json.loads(b_tr_big)
            self.assertEqual(tr_big["summary"]["transaction_count"], 206)
            self.assertAlmostEqual(tr_big["summary"]["total_fees"], 206.0, places=2)
            self.assertEqual(len(tr_big["transactions"]), 206)

    def test_onboarding_readiness_privacy_secret_isolation_and_valid_templates(self) -> None:
        # Demo mode: research hides portfolio readiness; personal shows demo status
        app_r = self._make_app(PrivacyMode.RESEARCH)
        st_r, _, b_r = app_r.dispatch("GET", "/api/terminal/onboarding")
        self.assertEqual(st_r, 200)
        doc_r = json.loads(b_r)
        self.assertTrue(doc_r["summary"]["is_demo"])
        self.assertEqual(len(doc_r["steps"]), 7)
        # Verify bundled AI onboarding skill metadata & file presence
        ai_skill = doc_r["ai_skill"]
        self.assertEqual(ai_skill["name"], "slopberg-onboard")
        skill_file = Path(__file__).resolve().parents[1] / ai_skill["path"]
        self.assertTrue(skill_file.is_file(), f"Missing skill file {skill_file}")
        skill_text = skill_file.read_text(encoding="utf-8")
        self.assertTrue(skill_text.startswith("---\nname: slopberg-onboard\n"))
        self.assertIn("--sec-cik AAPL=0000320193", skill_text)
        self.assertIn("CPIAUCSL", skill_text)
        pf_step_r = next(s for s in doc_r["steps"] if s["id"] == "portfolio")
        self.assertEqual(pf_step_r["status"], "redacted")
        self.assertIsNone(pf_step_r["record_count"])

        # Validate starter TOML, shell examples, CLI flags & JSON templates
        parsed_toml = tomllib.loads(doc_r["toml_starter"])
        self.assertEqual(parsed_toml["data"]["provider"], "local")
        steps_by_id = {s["id"]: s for s in doc_r["steps"]}
        # Step 1 verification launch command must use safe research mode
        self.assertIn("--privacy-mode research", steps_by_id["prices"]["commands"][1]["code"])
        # Step 3 SEC sync must use SYMBOL=CIK format (not colon)
        sec_cmd = steps_by_id["fundamentals"]["commands"][0]["code"]
        self.assertIn("--sec-cik AAPL=0000320193", sec_cmd)
        self.assertNotIn("AAPL:0000320193", sec_cmd)
        # Step 5 FRED sync must use native FRED series IDs (CPIAUCSL, not CPI_YOY)
        macro_cmd = steps_by_id["macro_liquidity"]["commands"][0]["code"]
        self.assertIn("CPIAUCSL", macro_cmd)
        self.assertNotIn("CPI_YOY", macro_cmd)
        # All env export examples must be shell-parseable (properly quoted)
        for ev in doc_r["env_vars"]:
            tokens = shlex.split(ev["example"])
            self.assertEqual(tokens[0], "export")
        for step in doc_r["steps"]:
            tmpl = step.get("template")
            if tmpl and tmpl["content"].lstrip().startswith("{"):
                json.loads(tmpl["content"])

        # Local provider with real secrets in env & hostile optional JSON:
        # never leak secret values, host paths, or private ledger outside personal mode, and never crash /api/meta
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            prices_dir = data_dir / "prices"
            prices_dir.mkdir()
            save_bars_json(
                prices_dir / "AAPL.json",
                [Bar(date=date(2026, 1, 5), open=100.0, high=101.0, low=99.0, close=100.0, volume=1000, close_at=close_cutoff(date(2026, 1, 5)))],
            )
            (data_dir / "trades.csv").write_text(
                "trade_date,symbol,action,quantity,price,fees,currency,note\n2026-01-05,AAPL,buy,10,100.0,0,USD,init\n",
                encoding="utf-8",
            )
            # Hostile deeply nested JSON + huge integer in liquidity.json must not crash /api/meta
            (data_dir / "liquidity.json").write_text("[" * 50 + str(10**400) + "]" * 50, encoding="utf-8")
            fake_env = {
                "SLOPBERG_SEC_USER_AGENT": "SecretAgent/1.0 (private-email@example.com)",
                "SLOPBERG_TELEGRAM_BOT_TOKEN": "999999:SUPER_SECRET_BOT_TOKEN_XYZ",
                "SLOPBERG_TELEGRAM_CHAT_ID": "123456789",
            }

            # Research AND analytics modes both hide ledger existence & never leak secrets or host paths
            for non_personal in (PrivacyMode.RESEARCH, PrivacyMode.ANALYTICS):
                ctx_np = McpContext.build(
                    config=SlopbergConfig(privacy_mode=non_personal),
                    provider=LocalCompositeProvider(data_dir=data_dir),
                    registry=EngineRegistry.discover(),
                )
                app_np = WebApp(ctx_np)
                st_meta, _, _ = app_np.dispatch("GET", "/api/meta")
                self.assertEqual(st_meta, 200)
                code_np, payload_np = build_onboarding_view(ctx_np, app_np._call_mcp, env=fake_env)
                self.assertEqual(code_np, 200)
                serialized = json.dumps(payload_np)
                self.assertNotIn("SUPER_SECRET_BOT_TOKEN_XYZ", serialized)
                self.assertNotIn("private-email@example.com", serialized)
                self.assertNotIn(str(data_dir), serialized)
                steps_np = {s["id"]: s for s in payload_np["steps"]}
                self.assertEqual(steps_np["prices"]["status"], "ready")
                self.assertEqual(steps_np["portfolio"]["status"], "redacted")
                self.assertIsNone(steps_np["portfolio"]["record_count"])
                self.assertEqual(steps_np["fundamentals"]["status"], "missing")

            env_map = {e["name"]: e["configured"] for e in payload_np["env_vars"]}
            self.assertTrue(env_map["SLOPBERG_SEC_USER_AGENT"])
            self.assertTrue(env_map["SLOPBERG_TELEGRAM_BOT_TOKEN"])
            self.assertFalse(env_map["SLOPBERG_WEBHOOK_URL"])

            # Personal mode detects valid local trades.csv as ready
            ctx_pers = McpContext.build(
                config=SlopbergConfig(privacy_mode=PrivacyMode.PERSONAL),
                provider=LocalCompositeProvider(data_dir=data_dir),
                registry=EngineRegistry.discover(),
            )
            app_pers = WebApp(ctx_pers)
            code_pers, payload_pers = build_onboarding_view(ctx_pers, app_pers._call_mcp, env=fake_env)
            self.assertEqual(code_pers, 200)
            steps_pers = {s["id"]: s for s in payload_pers["steps"]}
            self.assertEqual(steps_pers["portfolio"]["status"], "ready")

            # Corrupt trades.csv surfaces provider error code instead of claiming file is absent
            (data_dir / "trades.csv").write_text("bad_col\n123\n", encoding="utf-8")
            ctx_bad = McpContext.build(
                config=SlopbergConfig(privacy_mode=PrivacyMode.PERSONAL),
                provider=LocalCompositeProvider(data_dir=data_dir),
                registry=EngineRegistry.discover(),
            )
            app_bad = WebApp(ctx_bad)
            _, payload_bad = build_onboarding_view(ctx_bad, app_bad._call_mcp, env=fake_env)
            pf_bad = next(s for s in payload_bad["steps"] if s["id"] == "portfolio")
            self.assertIn("异常", pf_bad["status_detail_zh"])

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
