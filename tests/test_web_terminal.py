"""Tests for M3 strategy-agnostic Web Terminal server, APIs, privacy, and security headers."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta
from io import BytesIO
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import threading
import tomllib
import unittest
from urllib.error import URLError
from urllib.request import urlopen

from slopberg.core.config import SlopbergConfig
from slopberg.core.pit import (
    Bar, DecisionEvent, EarningsCallTurn, MarketRiskSnapshot, PortfolioHistoryPoint, TransactionRecord, close_cutoff,
)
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

    def _make_local_app(self, root: Path) -> WebApp:
        return WebApp(McpContext.build(
            config=SlopbergConfig(), provider=LocalCompositeProvider(data_dir=root),
            registry=EngineRegistry.discover(include_entry_points=False),
        ))

    def test_trades_annual_returns_compound_visible_history_and_require_benchmark_endpoints(self) -> None:
        class HistoryProvider(DemoProvider):
            def get_portfolio_history(self, **kwargs):
                rows = [
                    ("2020-01-02", 10, 0), ("2020-12-30", -10, 20), ("2020-12-31", 0, None),
                    ("2021-01-04", -25, 15), ("2021-12-31", 20, 8),
                    ("2022-12-30", 10, None), ("2023-12-29", 0, 35),
                    ("2024-12-31", 5, -100), ("2025-12-31", 0, 10), ("2026-01-02", 50, 50),
                ]
                return tuple(
                    PortfolioHistoryPoint(
                        date.fromisoformat(day), close_cutoff(day), 100, daily, 0, "SPY",
                        benchmark_cumulative_return_pct=spy, drawdown_pct=0, total_value=2500,
                    )
                    for day, daily, spy in reversed(rows)
                )

        app = WebApp(McpContext.build(
            config=SlopbergConfig(privacy_mode=PrivacyMode.ANALYTICS),
            provider=HistoryProvider(), registry=EngineRegistry.discover(),
        ))
        status, _, body = app.dispatch("GET", "/api/terminal/trades?as_of=2025-12-31")
        self.assertEqual(status, 200)
        doc = json.loads(body)
        self.assertTrue(all(pt["total_value"] is None for pt in doc["history"]))
        annual = doc["annual_returns"]
        self.assertEqual([r["year"] for r in annual], list(range(2020, 2026)))
        self.assertEqual(annual[0], {
            "year": 2020, "trading_days": 3, "portfolio_return_pct": -1,
            "benchmark_return_pct": 20, "excess_pct": -21,
        })
        self.assertEqual(annual[1], {
            "year": 2021, "trading_days": 2, "portfolio_return_pct": -10,
            "benchmark_return_pct": -10, "excess_pct": 0,
        })
        for i in (2, 3, 5):
            self.assertIsNone(annual[i]["benchmark_return_pct"])
            self.assertIsNone(annual[i]["excess_pct"])
        self.assertEqual(annual[4]["benchmark_return_pct"], -100)

    def test_trades_realized_fifo_fees_partial_sales_zero_basis_and_oversell(self) -> None:
        first, second = date(2025, 1, 2), date(2025, 1, 3)

        def fill(tx_id, symbol, day, action, quantity, price, fees=0):
            return TransactionRecord(tx_id, symbol, day, close_cutoff(day), action, quantity, price, fees)

        class FillsProvider(DemoProvider):
            def get_portfolio_history(self, **kwargs):
                return ()

            def get_transactions(self, **kwargs):
                return (
                    fill("sale-1", "AAA", second, "sell", 2, 115, 2),
                    # Ties follow broker order, even with out-of-order identifiers.
                    fill("z", "AAA", first, "buy", 3, 100, 3),
                    fill("a", "AAA", first, "buy", 2, 120, 4),
                    fill("sale-2", "AAA", second, "sell", 2, 130, 3),
                    fill("b1", "BBB", first, "buy", 2, 100),
                    fill("b2", "BBB", second, "sell", 2, 45, 2),
                    fill("c1", "CCC", first, "buy", 1, 0),
                    fill("c2", "CCC", second, "sell", 1, 25),
                    fill("d1", "DDD", first, "buy", 0.1, 10),
                    fill("d2", "DDD", first, "buy", 0.2, 10),
                    fill("d3", "DDD", second, "sell", 0.3, 10),
                    fill("e1", "EEE", first, "buy", 1, 10),
                    fill("e2", "EEE", second, "sell", 3, 15, 3),
                    fill("future", "AAA", date(2025, 1, 6), "sell", 1, 500),
                )

        app = WebApp(McpContext.build(
            config=SlopbergConfig(privacy_mode=PrivacyMode.PERSONAL),
            provider=FillsProvider(), registry=EngineRegistry.discover(),
        ))
        status, _, body = app.dispatch("GET", "/api/terminal/trades?as_of=2025-01-03")
        self.assertEqual(status, 200)
        rows = json.loads(body)["realized_by_symbol"]
        self.assertEqual([r["symbol"] for r in rows], ["BBB", "AAA", "CCC", "EEE", "DDD"])
        loss, partial, zero_basis, oversell, dust = rows
        self.assertEqual(partial, {
            "symbol": "AAA", "buy_count": 2, "sell_count": 2, "buy_qty": 5, "sell_qty": 4,
            "remaining_qty": 1, "total_fees": 12, "status": "open", "realized_cost": 425,
            "realized_proceeds": 485, "realized_pnl": 60, "realized_pnl_pct": 14.117647,
        })
        self.assertEqual((loss["realized_pnl"], loss["realized_pnl_pct"], loss["status"]), (-112, -56, "closed"))
        self.assertEqual(zero_basis["realized_pnl"], 25)
        self.assertIsNone(zero_basis["realized_pnl_pct"])
        self.assertEqual((oversell["realized_proceeds"], oversell["remaining_qty"]), (14, 0))
        self.assertEqual((dust["remaining_qty"], dust["status"]), (0, "closed"))

    def test_trades_forward_attribution_uses_visible_sessions_and_matched_spy_dates(self) -> None:
        sunday = date(2025, 1, 5)
        days = [sunday + timedelta(days=i) for i in range(1, 90) if i % 7 in range(1, 6)]
        lookups = []

        class AttributionProvider(DemoProvider):
            missing_spy = False

            def get_portfolio_history(self, **kwargs):
                return ()

            def get_transactions(self, **kwargs):
                return (
                    TransactionRecord("entry", "AAA", sunday, close_cutoff(sunday), "buy", 1, 80),
                    TransactionRecord("fallback", "AAA", sunday, close_cutoff(sunday), "buy", 1, 0),
                    TransactionRecord("exit", "AAA", sunday, close_cutoff(sunday), "sell", 1, 100),
                    TransactionRecord("late", "AAA", days[56], close_cutoff(days[56]), "buy", 1, 100),
                )

            def get_decisions(self, **kwargs):
                return (
                    DecisionEvent("t", "trim", "AAA", "trim", sunday, close_cutoff(sunday), "watch", "ma-trend-v1"),
                    DecisionEvent("b", "buy", "ALT", "buy", sunday, close_cutoff(sunday), "plan", "ma-trend-v1"),
                )

            def get_bars(self, symbol, **kwargs):
                # Include future sessions and a delayed publication to challenge both PIT gates.
                lookups.append(symbol)
                prices = {
                    "AAA": {5: 90, 20: 120, 60: 70},
                    "ALT": {5: 110, 20: 120, 60: 130},
                    "SPY": {5: 95, 20: 110, 60: 80},
                }
                bars = []
                for i, day in enumerate(days):
                    if self.missing_spy and symbol == "SPY" and i == 20:
                        continue
                    price = prices[symbol].get(i, 100)
                    known_at = close_cutoff(days[21]) if symbol == "ALT" and i == 20 else close_cutoff(day)
                    bars.append(Bar(day, price, price, price, price, 100, close_cutoff(day), known_at=known_at))
                return tuple(bars)

        provider = AttributionProvider()
        app = WebApp(McpContext.build(
            config=SlopbergConfig(privacy_mode=PrivacyMode.PERSONAL),
            provider=provider, registry=EngineRegistry.discover(),
        ))

        def snapshot(index):
            lookups.clear()
            status, _, body = app.dispatch("GET", f"/api/terminal/trades?as_of={days[index]}")
            self.assertEqual(status, 200)
            doc = json.loads(body)
            fills = {tx["transaction_id"]: tx["forward"] for tx in doc["transactions"]}
            decisions = {d["side"]: d["forward"] for d in doc["decisions"]}
            self.assertCountEqual(lookups, ["AAA", "ALT", "SPY"])
            return fills, decisions, doc["attribution_summary"]

        early, early_decisions, early_summary = snapshot(4)
        self.assertNotIn("late", early)
        for observed in [*early.values(), *early_decisions.values()]:
            self.assertTrue(all(v is None for v in observed.values()))
        self.assertEqual(early_summary["d5"], {
            "sample_count": 0, "win_rate_pct": None, "avg_return_pct": None,
            "avg_excess_pct": None, "beat_spy_rate_pct": None,
        })
        short, journal, summary = snapshot(5)
        self.assertEqual(short["fallback"]["d5_pct"], -10)
        self.assertEqual(short["entry"]["d5_pct"], 12.5)
        self.assertEqual(short["exit"]["d5_pct"], 10)
        self.assertIsNone(short["entry"]["d20_pct"])
        self.assertIsNone(journal["trim"]["d20_pct"])
        self.assertEqual(summary["d5"], {
            "sample_count": 3, "win_rate_pct": 66.666667, "avg_return_pct": 4.166667,
            "avg_excess_pct": 5.833333, "beat_spy_rate_pct": 66.666667,
        })
        medium, journal, _ = snapshot(20)
        self.assertEqual(medium["entry"]["d20_excess_pct"], 40)
        self.assertIsNone(medium["exit"]["d60_pct"])
        self.assertEqual(journal["trim"]["d20_excess_pct"], -10)
        self.assertIsNone(journal["buy"]["d20_pct"])
        self.assertIsNone(journal["trim"]["d60_pct"])
        long, journal, summary = snapshot(60)
        self.assertEqual(long["exit"], {
            "d5_pct": 10, "d5_excess_pct": 5, "d20_pct": -20, "d20_excess_pct": -10,
            "d60_pct": 30, "d60_excess_pct": 10,
        })
        self.assertTrue(all(v is None for v in long["late"].values()))
        self.assertEqual(journal["trim"], {"d5_pct": 10, "d20_pct": -20, "d60_pct": 30, "d20_excess_pct": -10})
        self.assertEqual(journal["buy"]["d60_pct"], 30)
        self.assertEqual(summary["d60"]["sample_count"], 3)
        self.assertAlmostEqual(summary["d60"]["win_rate_pct"], 100 / 3, places=5)
        self.assertAlmostEqual(summary["d60"]["beat_spy_rate_pct"], 200 / 3, places=5)
        provider.missing_spy = True
        fills, journal, summary = snapshot(60)
        self.assertEqual(fills["exit"]["d20_pct"], -20)
        self.assertIsNone(fills["exit"]["d20_excess_pct"])
        self.assertIsNone(journal["trim"]["d20_excess_pct"])
        self.assertIsNone(summary["d20"]["avg_excess_pct"])
        self.assertIsNone(summary["d20"]["beat_spy_rate_pct"])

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

    def test_terminal_holdings_fields_follow_privacy_mode(self) -> None:
        for mode in (PrivacyMode.PERSONAL, PrivacyMode.ANALYTICS):
            status, _, body = self._make_app(mode).dispatch("GET", "/api/terminal/portfolio")
            self.assertEqual(status, 200)
            positions = json.loads(body)["overview"]["positions"]
            self.assertTrue(positions)
            for position in positions:
                for field in ("quantity", "average_cost", "cost_basis"):
                    with self.subTest(mode=mode, symbol=position["symbol"], field=field):
                        if mode is PrivacyMode.PERSONAL:
                            self.assertGreater(position[field], 0)
                        else:
                            self.assertIsNone(position.get(field))

    def test_terminal_browser_interactions(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js unavailable for DOM interaction tests")
        # Older Node versions need explicit ES module mode for the browser's .js files.
        version = subprocess.check_output([node, "--version"], text=True, timeout=5)
        major, minor = map(int, version.lstrip("v").split(".")[:2])
        if (major, minor) < (20, 10):
            self.skipTest("DOM interaction tests require Node.js 20.10 or newer")
        flags = ["--experimental-default-type=module"] if (major, minor) < (22, 7) else []
        script = Path(__file__).with_suffix(".mjs")
        result = subprocess.run(
            [node, *flags, str(script)], input=json.dumps([spec["name"] for spec in TOOL_SPECS]),
            text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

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
        self.assertEqual(tr_a["decisions"], [])
        self.assertEqual(tr_a["realized_by_symbol"], [])
        self.assertIsNone(tr_a["attribution_summary"])
        self.assertIsNone(tr_a.get("csv_schema"))
        self.assertGreater(len(tr_a["history"]), 500)
        self.assertEqual(sum(row["trading_days"] for row in tr_a["annual_returns"]), len(tr_a["history"]))
        for field in ("transaction_count", "buy_count", "sell_count", "total_fees", "decision_count"):
            self.assertIsNone(tr_a["summary"][field])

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
        self.assertIn("trade_date", tr_p["csv_schema"]["required"])
        self.assertEqual(tr_p["annual_returns"], tr_a["annual_returns"])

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
        for key in ("statement_baseline", "recap"):
            for language in ("zh", "en"):
                self.assertTrue(lv["sessions"][0][key][language])

        # Malformed as_of rejected consistently with HTTP 400 across all terminal routes
        for route in (
            "/api/terminal/market-risk?as_of=bad-date",
            "/api/terminal/liquidity?as_of=bad-date",
            "/api/terminal/macro?as_of=bad-date",
            "/api/terminal/live?as_of=bad-date",
        ):
            st_bad, _, _ = app_r.dispatch("GET", route)
            self.assertEqual(st_bad, 400, f"Expected 400 for {route}")

    def test_live_cards_are_allowlisted_and_obey_their_release_time(self) -> None:
        baseline = {"zh": "利率不变", "en": "Rates unchanged"}
        recap = {"zh": "强调耐心", "en": "Patience emphasized", "known_at": "2026-01-07T22:00:00Z"}
        sessions = [
            {
                "started_at": "2026-01-07T19:30:00Z",
                "statement_baseline": {**baseline, "extra": "hidden"},
                "recap": recap,
            },
            {"started_at": "2026-01-06", "statement_baseline": "  Hold  ", "recap": {"en": ["invalid"]}},
            {"started_at": "2026-01-09", "recap": "Future session"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "live_sessions.json").write_text(json.dumps({"sessions": sessions}), encoding="utf-8")
            app = WebApp(McpContext.build(
                config=SlopbergConfig(), provider=LocalCompositeProvider(data_dir=root),
                registry=EngineRegistry.discover(include_entry_points=False),
            ))
            for day in ("2026-01-07", "2026-01-08"):
                status, _, raw = app.dispatch("GET", f"/api/terminal/live?as_of={day}")
                self.assertEqual(status, 200)
                current, previous = json.loads(raw)["sessions"]
                self.assertEqual(current["statement_baseline"], baseline)
                self.assertEqual(current.get("recap"), recap if day == "2026-01-08" else None)
                self.assertEqual(previous["statement_baseline"], "Hold")
                self.assertIsNone(previous.get("recap"))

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
            for field in ("hy_oas_bp", "ig_oas_bp", "move_index", "nfci"):
                self.assertIsNone(mr["credit"][field])
            self.assertEqual(mr["credit"]["tone"], "muted")
            self.assertEqual(mr["sectors"], [])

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
            "three" + "-lamp",
            "4" + "33",
            "holding-risk" + "-score",
            "inner" + "HTML",
            *(f"C{i:02d}" for i in range(3, 11)),
        )
        for path in STATIC_DIR.rglob("*"):
            if path.is_file() and path.suffix.lower() in (".html", ".css", ".js", ".webmanifest"):
                text = path.read_text(encoding="utf-8")
                for term in forbidden:
                    self.assertNotIn(term, text, f"Forbidden term found in {path}")
                self.assertNotRegex(text, r"\bE" + r"P\b|\bstyle\s*=", str(path))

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
            # Only the second batch has a bearish crossover on the final day.
            end = date(2026, 1, 6)
            days = [end - timedelta(days=i) for i in reversed(range(300))]
            bars = []
            for day in days:
                if day.weekday() < 5:
                    price = 90.0 if day == end else 100.0
                    bars.append(Bar(day, price, price, price, price, 1000, close_cutoff(day)))
            save_bars_json(prices_dir / "S25.json", bars)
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
            st_pf_big, _, b_pf_big = app_big.dispatch("GET", "/api/terminal/portfolio?engine_id=ma-trend-v1")
            self.assertEqual(st_pf_big, 200)
            pf_big = json.loads(b_pf_big)
            self.assertEqual(len(pf_big["overview"]["positions"]), 26)
            self.assertEqual(len(pf_big["risk_review"]["evaluations"]), 26)
            self.assertEqual(pf_big["overview"]["positions"][-1]["symbol"], "S25")
            ranked = pf_big["risk_review"]["evaluations"]
            self.assertEqual(ranked[0]["action_tier"], "actionable")
            self.assertEqual([ev["symbol"] for ev in ranked], ["S25", *[f"S{i:02d}" for i in range(25)]])

            # 206 trades must ALL be aggregated (not truncated at 200)
            st_tr_big, _, b_tr_big = app_big.dispatch("GET", "/api/terminal/trades")
            self.assertEqual(st_tr_big, 200)
            tr_big = json.loads(b_tr_big)
            self.assertEqual(tr_big["summary"]["transaction_count"], 206)
            self.assertAlmostEqual(tr_big["summary"]["total_fees"], 206.0, places=2)
            self.assertEqual(len(tr_big["transactions"]), 206)

    @staticmethod
    def _portfolio_metrics(returns, *, gap=None):
        """Build a portfolio path from daily (benchmark, portfolio) percentage returns."""
        points = []
        benchmark = nav = 1.0
        for i, (b, p) in enumerate([(0, 0), *returns]):
            benchmark *= 1 + b / 100
            nav *= 1 + p / 100
            points.append({
                "as_of": (date(2025, 1, 1) + timedelta(days=i)).isoformat(),
                "daily_return_pct": p, "nav_index": nav,
                "benchmark_cumulative_return_pct": None if i == gap else (benchmark - 1) * 100,
            })
        return _compute_portfolio_risk_metrics(points, rf_annual=0, rf_label="", rf_label_en="", rf_source="test")

    def test_portfolio_rolling_and_conditional_betas(self) -> None:
        # Symmetric weeks with a nonzero intercept. Both slopes rise by one in the last 63 days.
        returns = [
            (b, 0.3 + b * ((1.5 if b > 0 else 0.5) + int(week >= 27)))
            for week in range(36) for b in (1, -1, 2, -2, 3, -3, 0)
        ]
        metrics = self._portfolio_metrics(returns)
        self.assertAlmostEqual(metrics["beta_rolling_63d"], 2.0)
        self.assertAlmostEqual(metrics["beta_rolling_252d"], 1.25)
        self.assertAlmostEqual(metrics["upside_beta"], 1.75)
        self.assertAlmostEqual(metrics["downside_beta"], 0.75)
        self.assertEqual((metrics["upside_days"], metrics["downside_days"]), (108, 108))
        # An earlier outlier must be outside both trailing windows.
        longer = self._portfolio_metrics([(4, -12), *returns])
        self.assertAlmostEqual(longer["beta_rolling_252d"], 1.25)
        self.assertIsNone(self._portfolio_metrics(returns[:-1])["beta_rolling_252d"])
        self.assertIsNone(self._portfolio_metrics(returns[:62])["beta_rolling_63d"])

    def test_portfolio_beta_counts_gaps_and_degenerate_samples(self) -> None:
        returns = [(1, 2), (-1, -2), (2, 4), (-2, -4)] * 17
        exact = self._portfolio_metrics(returns[:20])
        self.assertAlmostEqual(exact["upside_beta"], 2)
        self.assertAlmostEqual(exact["downside_beta"], 2)
        # Missing one benchmark level removes both adjacent pairs, without bridging the gap.
        few = self._portfolio_metrics(returns[:20], gap=5)
        self.assertEqual((few["upside_days"], few["downside_days"]), (9, 9))
        self.assertIsNone(few["upside_beta"])
        self.assertIsNone(few["downside_beta"])
        self.assertIsNone(self._portfolio_metrics(returns[:64], gap=5)["beta_rolling_63d"])
        self.assertAlmostEqual(self._portfolio_metrics(returns[:65], gap=5)["beta_rolling_63d"], 2)
        flat = self._portfolio_metrics([(1, 2), (1, -1)] * 126)
        for key in ("beta_vs_benchmark", "beta_rolling_63d", "beta_rolling_252d", "upside_beta", "downside_beta"):
            self.assertIsNone(flat[key])
        # Conditional samples have their own minimum even before the broad risk panel is ready.
        short = self._portfolio_metrics([(1, 2), (2, 4)] * 5)
        self.assertEqual(short["status"], "insufficient_history")
        self.assertEqual((short["upside_days"], short["downside_days"]), (10, 0))
        self.assertAlmostEqual(short["upside_beta"], 2)
        self.assertIsNone(short["downside_beta"])

    def test_portfolio_structure_uses_effective_metadata_and_ticker_fallbacks(self) -> None:
        day = date(2026, 1, 5)
        instruments = [
            {"symbol": "MULT", "asset_class": "equity_etf", "metadata": {"leverage_factor": 2}},
            {"symbol": "INV", "asset_class": "equity_etf", "metadata": {"leverage_factor": -1}},
            {"symbol": "FLAG", "asset_class": "other", "metadata": {"leveraged": True}},
            {"symbol": "TLT", "asset_class": "bond_etf", "metadata": {"duration_years": "NaN"}},
            {"symbol": "SGOV", "asset_class": "cash_equivalent"},
            {"symbol": "DEBT", "asset_class": "bond_etf", "metadata": {"duration_years": 12.5}},
            {"symbol": "PLAIN", "asset_class": "equity_etf", "metadata": {"leveraged": False, "leverage_factor": 1}},
        ]
        symbols = ["TQQQ", *(row["symbol"] for row in instruments)]
        instruments.append({"symbol": "PLAIN", "asset_class": "leveraged_etf", "effective_from": "2026-01-06"})
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "instruments.json").write_text(json.dumps(instruments))
            (root / "trades.csv").write_text("trade_date,symbol,action,quantity,price\n" + "".join(
                f"{day},{sym},buy,1,100\n" for sym in symbols
            ))
            for sym in symbols:
                save_bars_json(root / "prices" / f"{sym}.json", [Bar(day, 100, 100, 100, 100, 1000, close_cutoff(day))])
            ctx = McpContext.build(
                config=SlopbergConfig(privacy_mode=PrivacyMode.ANALYTICS),
                provider=LocalCompositeProvider(data_dir=root),
                registry=EngineRegistry.discover(),
            )
            status, _, body = WebApp(ctx).dispatch("GET", f"/api/terminal/portfolio?as_of={day}")
        self.assertEqual(status, 200)
        doc = json.loads(body)
        notes = {n["symbol"]: n for n in doc["structure_notes"]}
        positions = {p["symbol"]: p for p in doc["overview"]["positions"]}
        self.assertEqual(set(notes), set(symbols) - {"PLAIN"})
        self.assertIsNone(positions["PLAIN"].get("structure_badge"))
        for sym, note in notes.items():
            leveraged = sym in {"TQQQ", "MULT", "FLAG", "INV"}
            self.assertEqual(note["kind"], "leveraged_etf" if leveraged else "bond_duration")
            self.assertEqual(note["severity"], "info" if sym == "SGOV" else "watch")
            self.assertEqual(note["weight"], 0.125)
            self.assertEqual(positions[sym]["structure_badge"], {k: note[k] for k in ("kind", "badge_zh", "badge_en")})
            for field in ("title_zh", "title_en", "detail_zh", "detail_en"):
                self.assertTrue(note[field])
        self.assertEqual(notes["MULT"]["badge_zh"], "杠杆损耗")
        self.assertIn("12.5", notes["DEBT"]["detail_en"])

    def test_demo_calendar_details_link_to_visible_series(self) -> None:
        app = self._make_app()
        _, _, body = app.dispatch("GET", "/api/terminal/macro?as_of=2025-05-09")
        doc = json.loads(body)
        self.assertEqual(len(doc["calendar"]), 6)
        for event in doc["calendar"]:
            self.assertIn(event["series_id"], doc["series_history"])
            for key in ("summary_zh", "summary_en", "consensus"):
                self.assertTrue(event[key])
            released = event["status"] == "released_complete"
            self.assertEqual(released, event["scheduled_date_et"] <= doc["as_of"])
            for key in ("surprise", "revision", "rates_reaction_bp", "actual"):
                self.assertEqual(event[key] is not None, released)
            if released:
                point = doc["series_history"][event["series_id"]][-1]
                self.assertEqual(event["scheduled_date_et"], point["known_at"][:10])
                self.assertEqual(float(event["actual"].split("%")[0]), point["value"])

    def test_calendar_detail_exposes_results_only_when_known_and_released(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            event = {
                "tier": 1, "name_en": "Jobs", "status": "released_complete", "scheduled_date_et": "2025-04-03",
                "known_at": "2025-04-04T12:30:00Z", "series_id": "UNRATE", "forecast": "4.0%",
                "prior": 4.1, "actual": "3.9%", "surprise": "-0.1 pp", "revision": "4.2% to 4.1%",
                "rates_reaction_bp": {"dgs2_bp": 0, "dgs10_bp": -2.5, "extra": "hidden"},
                "summary_zh": "月度失业率", "summary_en": "Monthly unemployment rate", "extra": "hidden",
            }
            events = [
                {**event, "event_id": "released", "consensus": "4.0% median"},
                {**event, "event_id": "future", "scheduled_date_et": "2025-04-05"},
                {**event, "event_id": "delayed", "known_at": "2025-04-05T14:00:00Z"},
                {**event, "event_id": "pending", "status": "awaiting_release"},
            ]
            (root / "macro_calendar.json").write_text(json.dumps({"events": events}))
            app = self._make_local_app(root)
            status, _, body = app.dispatch("GET", "/api/terminal/macro?as_of=2025-04-04")
            self.assertEqual(status, 200)
            doc = json.loads(body)
            by_id = {row["event_id"]: row for row in doc["calendar"]}
            released = by_id["released"]
            self.assertEqual(doc["hero"]["latest_tier1"], released)
            self.assertEqual(released["consensus"], "4.0% median")
            self.assertEqual(released["rates_reaction_bp"], {"dgs2_bp": 0, "dgs10_bp": -2.5})
            for key in ("actual", "surprise", "revision", "prior"):
                self.assertEqual(released[key], event[key])
            self.assertNotIn(b"hidden", body)
            for key in ("future", "delayed", "pending"):
                with self.subTest(event=key):
                    row = by_id[key]
                    self.assertEqual(row["status"], "awaiting_release")
                    self.assertEqual(row["consensus"], event["forecast"])
                    for field in ("series_id", "summary_zh", "summary_en"):
                        self.assertEqual(row[field], event[field])
                    for field in ("actual", "surprise", "revision", "rates_reaction_bp"):
                        self.assertIsNone(row[field])

    def test_macro_history_preserves_seven_years_and_rate_units(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            macro = root / "macro"
            macro.mkdir()
            for sid, unit in (("DGS3MO", "percent"), ("YIELDGAP", "percentage_points"), ("VIXCLS", "index")):
                points = [
                    {"observation_date": f"{year}-{month:02d}-01", "value": month, "unit": unit}
                    for year in range(2018, 2027) for month in range(1, 13)
                ]
                (macro / f"{sid}.json").write_text(json.dumps(points))
            app = self._make_local_app(root)
            status, _, body = app.dispatch("GET", "/api/terminal/macro?as_of=2026-03-15")
            self.assertEqual(status, 200)
            doc = json.loads(body)
            items = next(g["items"] for g in doc["groups"] if g["id"] == "additional")
            self.assertEqual({i["series_id"]: i["unit"] for i in items}, {"DGS3MO": "%", "YIELDGAP": "pp", "VIXCLS": ""})
            for points in doc["series_history"].values():
                self.assertEqual(len(points), 84)
                self.assertEqual((points[0]["date"], points[-1]["date"]), ("2019-04-01", "2026-03-01"))

    def test_macro_derives_cpi_from_visible_exact_month_pairs_until_direct_release(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            macro = Path(tmp) / "macro"
            macro.mkdir()
            # CPI must still be loaded when earlier alphabetical series fill the chart budget.
            for i in range(16):
                (macro / f"A{i}.json").write_text('[{"observation_date":"2024-01-01","value":1}]')
            index = [
                {"observation_date": f"{year}-{month:02d}-01", "value": 100}
                for year in range(2017, 2024)
                for month in range(1, 13)
            ]
            index.extend([
                {"observation_date": "2024-01-01", "value": 200},
                # February is missing and March has a zero base.
                {"observation_date": "2024-03-01", "value": 0},
                {"observation_date": "2024-04-01", "value": 300, "known_at": "2025-05-20T13:00:00Z"},
                {"observation_date": "2024-05-01", "value": 100},
                {"observation_date": "2025-01-01", "value": 205},
                {"observation_date": "2025-02-01", "value": 206},
                {"observation_date": "2025-03-01", "value": 207},
                {"observation_date": "2025-04-01", "value": 310},
                {"observation_date": "2025-05-01", "value": 104, "known_at": "2025-06-05T13:00:00Z"},
            ])
            (macro / "CPIAUCSL.json").write_text(json.dumps(index))
            (macro / "CPI_YOY.json").write_text(json.dumps([
                {"observation_date": "2025-04-01", "value": 2.8, "known_at": "2025-06-01T13:00:00Z"},
            ]))
            app = WebApp(McpContext.build(
                config=SlopbergConfig(), provider=LocalCompositeProvider(data_dir=Path(tmp)),
                registry=EngineRegistry.discover(),
            ))
            status, _, body = app.dispatch("GET", "/api/terminal/macro?as_of=2025-05-30")
            self.assertEqual(status, 200)
            doc = json.loads(body)
            cpi = next(g for g in doc["groups"] if g["id"] == "inflation")["items"][0]
            self.assertEqual((cpi["value"], cpi["date"], cpi["derived_from"]), (3.33, "2025-04-01", "CPIAUCSL"))
            self.assertEqual(cpi["known_at"], "2025-05-20T13:00:00+00:00")
            self.assertEqual(doc["series_history"]["CPI_YOY"][-1]["known_at"], cpi["known_at"])
            self.assertEqual(len(doc["series_history"]["CPIAUCSL"]), 84)
            self.assertEqual(
                [(p["date"], p["value"]) for p in doc["series_history"]["CPI_YOY"] if p["date"] >= "2025"],
                [("2025-01-01", 2.5), ("2025-04-01", 3.33)],
            )
            # A visible direct series takes precedence even when the index is newer.
            _, _, body = app.dispatch("GET", "/api/terminal/macro?as_of=2025-06-06")
            direct = json.loads(body)
            cpi = next(g for g in direct["groups"] if g["id"] == "inflation")["items"][0]
            self.assertEqual(cpi["value"], 2.8)
            self.assertNotIn("derived_from", cpi)
            self.assertEqual([p["value"] for p in direct["series_history"]["CPI_YOY"]], [2.8])

    def _local_market_risk(self, root: Path, query: str) -> dict:
        app = WebApp(McpContext.build(
            config=SlopbergConfig(), provider=LocalCompositeProvider(data_dir=root),
            registry=EngineRegistry.discover(include_entry_points=False),
        ))
        status, _, body = app.dispatch("GET", f"/api/terminal/market-risk?{query}")
        self.assertEqual(status, 200)
        return json.loads(body)

    def test_market_risk_demo_history_uses_126_real_demo_sessions(self) -> None:
        app = self._make_app()
        status, _, body = app.dispatch("GET", "/api/terminal/market-risk?as_of=2025-03-14")
        self.assertEqual(status, 200)
        doc = json.loads(body)
        vix = doc["vix"]
        series = vix["series"]
        self.assertEqual(len(series), 126)
        days = [date.fromisoformat(pt["date"]) for pt in series]
        self.assertEqual(days, sorted(set(days)))
        self.assertTrue(all(day.weekday() < 5 for day in days))
        self.assertEqual(days[-1], date(2025, 3, 14))
        for key in ("vix", "vix3m", "ratio"):
            self.assertEqual(series[-1][key], vix[key])
        self.assertEqual(series[-1]["spx"], doc["expected_moves"]["spx_ref"])
        self.assertGreater(len({pt["ratio"] for pt in series}), 1)

    def test_market_risk_local_vix_history_revisions_and_unwind_at_request_cutoff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "macro").mkdir()
            (root / "macro" / "VIXCLS.json").write_text(json.dumps([
                {"observation_date": "2025-03-06", "value": 13},
                {"observation_date": "2025-03-06", "value": 14, "revision": 2},
                {"observation_date": "2025-03-07", "value": 18},
                {"observation_date": "2025-03-10", "value": 12, "known_at": "2025-03-10T20:01:00Z"},
            ]))
            (root / "market_risk.json").write_text(json.dumps({"snapshots": [
                {"as_of": "2025-03-07", "known_at": "2025-03-07T21:00:00Z", "vix": 15, "vix3m": 20},
                {"as_of": "2025-03-07", "known_at": "2025-03-10T19:30:00Z", "vix": 24, "vix3m": 20},
                {"as_of": "2025-03-10", "known_at": "2025-03-10T18:00:00Z", "vix": 14, "vix3m": 20},
                {"as_of": "2025-03-11", "known_at": "2025-03-10T19:00:00Z", "vix": 35, "vix3m": 20},
            ]}))
            query = "as_of=2025-03-10"
            before = self._local_market_risk(root, query + "&cutoff_instant=2025-03-10T19:00:00Z")["vix"]
            self.assertEqual(before["regime_en"], "Calm Contango")
            self.assertEqual([p["vix"] for p in before["series"]], [14, 15, 14])
            vix = self._local_market_risk(root, query)["vix"]
            self.assertEqual(vix["regime_en"], "Post-Spike Unwind")
            self.assertEqual(vix["series"], [
                {"date": "2025-03-06", "vix": 14},
                {"date": "2025-03-07", "vix": 24, "vix3m": 20, "ratio": 1.2},
                {"date": "2025-03-10", "vix": 14, "vix3m": 20, "ratio": 0.7},
            ])

    def test_market_risk_partial_breadth_and_local_macro_term_pairing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            day = date(2025, 3, 3)
            (root / "market_risk.json").write_text(json.dumps({
                "as_of": str(day), "known_at": close_cutoff(day).isoformat(),
                "vix3m": 20, "ndx_above_sma200_pct": 54,
            }))
            partial = self._local_market_risk(root, f"as_of={day}")
            self.assertEqual(partial["status"], "partial")
            self.assertEqual(partial["breadth"]["ndx_above_sma200_pct"], 54)
            self.assertIsNone(partial["vix"]["ratio"])

            (root / "macro").mkdir()
            (root / "macro" / "VIXCLS.json").write_text(json.dumps([
                {"observation_date": str(day - timedelta(days=i)), "value": 18 if i == 0 else 16}
                for i in range(-1, 200) if (day - timedelta(days=i)).weekday() < 5
            ]))
            paired = self._local_market_risk(root, f"as_of={day}")["vix"]
            self.assertEqual(len(paired["series"]), 126)
            self.assertEqual(paired["series"][-1], {"date": str(day), "vix": 18, "vix3m": 20, "ratio": 0.9})
            newer = self._local_market_risk(root, "as_of=2025-03-04")["vix"]
            self.assertEqual(newer["vix"], 16)
            self.assertIsNone(newer["vix3m"])
            self.assertIsNone(newer["ratio"])

    def test_market_risk_sparse_snapshots_cannot_extend_unwind_across_missing_sessions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "market_risk.json").write_text(json.dumps([
                {"as_of": "2025-01-02", "known_at": "2025-01-02T21:00:00Z", "vix": 24, "vix3m": 20},
                {"as_of": "2025-03-03", "known_at": "2025-03-03T21:00:00Z", "vix": 14, "vix3m": 20},
                {"as_of": "2025-03-04", "known_at": "2025-03-04T21:00:00Z", "vix": 23, "vix3m": 20},
                {"as_of": "2025-03-12", "known_at": "2025-03-12T20:00:00Z", "vix": 14, "vix3m": 20},
            ]))
            self.assertEqual(self._local_market_risk(root, "as_of=2025-03-03")["vix"]["regime_en"], "Calm Contango")
            days = [date(2025, 3, n) for n in (4, 5, 6, 7, 10, 11, 12)]
            save_bars_json(root / "prices" / "SPY.json", [
                Bar(day, 100, 100, 100, 100, 1, close_cutoff(day)) for day in days
            ])
            self.assertEqual(self._local_market_risk(root, "as_of=2025-03-12")["vix"]["regime_en"], "Calm Contango")

    def test_market_risk_credit_uses_visible_fred_then_snapshot_and_applies_bp_thresholds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "market_risk.json").write_text(json.dumps({
                "as_of": "2025-03-03", "known_at": "2025-03-03T21:00:00Z",
                "hy_oas_bp": 399, "ig_oas_bp": 88, "move_index": 91.25, "nfci": -0.3,
                "gamma_direction": "negative", "gamma_flip_spx": 5100,
            }))
            macro = root / "macro"
            macro.mkdir()
            (macro / "BAMLH0A0HYM2.json").write_text(json.dumps([
                {"observation_date": "2025-03-04", "value": 4, "unit": "percent"},
                {"observation_date": "2025-03-05", "value": 5.5, "unit": "%"},
                {"observation_date": "2025-03-05", "value": 1, "known_at": "2025-03-06T12:00:00Z"},
            ]))
            (macro / "BAMLC0A0CM.json").write_text(json.dumps([
                {"observation_date": "2025-03-04", "value": 1.13},
                {"observation_date": "2025-03-05", "value": 128, "unit": "bp"},
            ]))
            (macro / "NFCI.json").write_text(json.dumps([
                {"observation_date": "2025-03-03", "value": 0, "known_at": "2025-03-04T15:00:00Z"},
            ]))
            for day, hy, ig, nfci, tone in (
                ("03", 399, 88, -0.3, "calm"), ("04", 400, 113, 0, "watch"), ("05", 550, 128, 0, "alert"),
            ):
                with self.subTest(day=day):
                    doc = self._local_market_risk(root, f"as_of=2025-03-{day}")
                    self.assertNotEqual(doc["status"], "empty")
                    self.assertEqual(doc["as_of"], f"2025-03-{day}")
                    credit = doc["credit"]
                    self.assertEqual((credit["hy_oas_bp"], credit["ig_oas_bp"], credit["nfci"]), (hy, ig, nfci))
                    self.assertEqual((credit["move_index"], credit["tone"]), (91.25, tone))
                    self.assertTrue(credit["summary_zh"] and credit["summary_en"])
                    self.assertEqual(doc["breadth"]["gamma_direction"], "negative")
                    self.assertEqual(doc["breadth"]["gamma_flip_spx"], 5100)

    def test_market_risk_sector_returns_use_visible_closes_and_matching_spy_dates(self) -> None:
        start = date(2025, 1, 2)
        days = [start + timedelta(days=i) for i in range(100)]
        days = [day for day in days if day.weekday() < 5][:63]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "market_risk.json").write_text(json.dumps({
                "as_of": str(days[0]), "known_at": close_cutoff(days[0]).isoformat(),
                "sector_strength": [{"symbol": "XLRE", "ret_20d_pct": 99}],
            }))

            def save_prices(symbol, levels, *, omit=()):
                bars = []
                for index, day in enumerate(days):
                    if index in omit:
                        continue
                    price = levels.get(index, 100) if index <= 60 else 1000
                    known = close_cutoff(days[62]) if index == 61 else close_cutoff(day)
                    bars.append(Bar(day, price, price, price, price, 100, close_cutoff(day), known_at=known))
                save_bars_json(root / "prices" / f"{symbol}.json", bars)

            save_prices("SPY", {0: 80, 40: 100, 55: 125, 60: 100}, omit=(54,))
            save_prices("XLK", {0: 60, 40: 96, 55: 100, 60: 120})
            save_prices("XLE", {60: 95})
            save_prices("XLF", {59: 105}, omit=(60,))
            save_prices("XLU", {60: 90}, omit=range(55))
            for query in (f"as_of={days[61]}", f"as_of={days[62]}&cutoff_instant={days[61]}T21:00:00Z"):
                with self.subTest(query=query):
                    doc = self._local_market_risk(root, query)
                    self.assertEqual(doc["trend"]["close"], 100)
                    rows = doc["sectors"]
                    self.assertEqual([row["symbol"] for row in rows], ["XLK", "XLF", "XLE", "XLU"])
                    tech, financials, energy, utilities = rows
                    self.assertEqual((tech["name_zh"], tech["name_en"]), ("科技", "Tech"))
                    self.assertEqual([tech[f"ret_{n}d_pct"] for n in (5, 20, 60)], [20, 25, 100])
                    self.assertEqual([tech[f"excess_{n}d_pct"] for n in (5, 20, 60)], [40, 25, 75])
                    self.assertEqual(energy["excess_20d_pct"], -5)
                    self.assertEqual(financials["ret_5d_pct"], 5)
                    self.assertIsNone(financials["excess_5d_pct"])  # SPY missing on its start date
                    self.assertEqual(utilities["ret_5d_pct"], -10)
                    self.assertIsNone(utilities["ret_20d_pct"])
                    self.assertIsNone(utilities["excess_60d_pct"])

    def test_market_risk_retains_spy_endpoints_older_than_the_trend_window(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            days = [date(2024, 1, 2) + timedelta(days=i) for i in range(365)]
            days = [d for d in days if d.weekday() < 5]
            save_bars_json(root / "prices" / "SPY.json", [
                Bar(d, 105, 105, 105, 105, 1, close_cutoff(d)) for d in days
            ])
            save_bars_json(root / "prices" / "XLV.json", [
                Bar(d, p, p, p, p, 1, close_cutoff(d)) for d, p in zip(days, (100, 102, 103, 105, 107, 110))
            ])
            (root / "market_risk.json").write_text(json.dumps({
                "as_of": str(days[5]), "known_at": close_cutoff(days[5]).isoformat(), "vix": 18,
            }))
            doc = self._local_market_risk(root, f"as_of={days[-1]}")
            self.assertEqual(doc["sectors"][0]["excess_5d_pct"], 10)
            self.assertEqual(doc["vix"]["series"][0]["spx"], 1050)

    def test_market_risk_sector_fallback_is_sanitized_ranked_and_cutoff_bound(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "market_risk.json").write_text(json.dumps({
                "as_of": "2025-03-03", "known_at": "2025-03-04T12:00:00Z",
                "sector_strength": [
                    {"symbol": "XLK", "ret_20d_pct": 3, "excess_20d_pct": 1, "name_en": "ignored"},
                    {"symbol": "xle", "ret_20d_pct": 3, "excess_20d_pct": 1},
                    {"symbol": "XLF", "ret_20d_pct": 4, "excess_20d_pct": 1},
                    {"symbol": "XLB", "ret_20d_pct": 8},
                    {"symbol": "SPY", "ret_20d_pct": 20},
                ],
            }))
            self.assertEqual(self._local_market_risk(root, "as_of=2025-03-03")["sectors"], [])
            doc = self._local_market_risk(root, "as_of=2025-03-04")
            self.assertEqual(doc["status"], "partial")
            self.assertEqual([r["symbol"] for r in doc["sectors"]], ["XLF", "XLE", "XLK", "XLB"])
            self.assertEqual(doc["sectors"][2]["name_en"], "Tech")
            self.assertIsNone(doc["sectors"][2]["ret_5d_pct"])
            self.assertIsNone(doc["sectors"][3]["excess_20d_pct"])

    def test_market_risk_demo_credit_and_all_eleven_sectors(self) -> None:
        app = self._make_app()
        status, _, body = app.dispatch("GET", "/api/terminal/market-risk")
        self.assertEqual(status, 200)
        doc = json.loads(body)
        self.assertTrue(all(doc["credit"][k] is not None for k in ("hy_oas_bp", "ig_oas_bp", "move_index", "nfci")))
        rows = doc["sectors"]
        self.assertCountEqual([r["symbol"] for r in rows], "XLK XLF XLV XLY XLP XLE XLI XLB XLU XLRE XLC".split())
        excess = [row["excess_20d_pct"] for row in rows]
        self.assertEqual(excess, sorted(excess, reverse=True))
        self.assertGreater(excess[0], 0)
        self.assertLess(excess[-1], 0)
        for n in (5, 20, 60):
            spy = {round(row[f"ret_{n}d_pct"] - row[f"excess_{n}d_pct"], 4) for row in rows}
            self.assertEqual(len(spy), 1)

    def test_market_risk_vix_regimes_use_only_five_prior_sessions(self) -> None:
        class TermStructureProvider(DemoProvider):
            def get_market_risk(self, *, as_of: date, cutoff_instant: datetime) -> MarketRiskSnapshot | None:
                snap = super().get_market_risk(as_of=as_of, cutoff_instant=cutoff_instant)
                if snap is None:
                    return None
                # Friday's term ratio is below one before presentation rounding.
                vix = {4: 16.0, 5: 25.0, 6: 20.0, 7: 19.995}.get(snap.as_of.day, 14.0)
                return replace(snap, vix=vix, vix3m=20.0, vix_term_ratio=vix / 20.0)

        app = WebApp(McpContext.build(
            config=SlopbergConfig(),
            provider=TermStructureProvider(start=date(2025, 3, 3), end=date(2025, 3, 14)),
            registry=EngineRegistry.discover(),
        ))
        for day, regime, tone in (
            ("03", "Calm Contango", "calm"),
            ("04", "Watch Boundary", "watch"),
            ("05", "Front-End Spike", "alert"),
            ("06", "Inverted", "alert"),
            ("07", "Post-Spike Unwind", "watch"),
            ("09", "Post-Spike Unwind", "watch"),  # Sunday still resolves to Friday.
            ("13", "Post-Spike Unwind", "watch"),  # Fifth session after the inversion.
            ("14", "Calm Contango", "calm"),
        ):
            with self.subTest(day=day):
                status, _, body = app.dispatch("GET", f"/api/terminal/market-risk?as_of=2025-03-{day}")
                self.assertEqual(status, 200)
                doc = json.loads(body)
                vix = doc["vix"]
                self.assertEqual((vix["regime_en"], vix["tone"]), (regime, tone))
                if regime == "Post-Spike Unwind":
                    self.assertLess(vix["ratio"], 1.0)
                    self.assertEqual(vix["regime"], "回落修复观察")
                    self.assertNotIn("R 1.00", doc["overview"]["tiles"][0]["value_en"])

    def test_vix_lookback_crosses_weekends_with_exact_date_snapshots(self) -> None:
        friday = date(2025, 3, 7)
        monday = date(2025, 3, 10)

        class ExactDateProvider(DemoProvider):
            history = "available"

            def get_market_risk(self, *, as_of: date, cutoff_instant: datetime) -> MarketRiskSnapshot | None:
                if as_of < monday and self.history == "unavailable":
                    raise NotImplementedError
                snap = super().get_market_risk(as_of=as_of, cutoff_instant=cutoff_instant)
                if snap is None or snap.as_of != as_of:
                    return None
                if as_of == friday:
                    known = close_cutoff(monday + timedelta(days=1)) if self.history == "future" else snap.known_at
                    return replace(snap, known_at=known, vix=22.0, vix3m=20.0, vix_term_ratio=1.1)
                return replace(snap, vix=14.0, vix3m=20.0, vix_term_ratio=0.7)

        provider = ExactDateProvider(start=friday, end=monday)
        app = WebApp(McpContext.build(config=SlopbergConfig(), provider=provider, registry=EngineRegistry.discover()))
        for history, expected in (
            ("available", "Post-Spike Unwind"),
            ("future", "Calm Contango"),
            ("unavailable", "Calm Contango"),
        ):
            with self.subTest(history=history):
                provider.history = history
                status, _, body = app.dispatch("GET", f"/api/terminal/market-risk?as_of={monday}")
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body)["vix"]["regime_en"], expected)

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
        sector_cmd, risk_json = steps_by_id["macro_liquidity"]["commands"][1:3]
        for sid in ("BAMLH0A0HYM2", "BAMLC0A0CM", "NFCI"):
            self.assertIn(sid, macro_cmd)
            self.assertIn(sid, skill_text)
        symbols = "SPY,XLK,XLF,XLV,XLY,XLP,XLE,XLI,XLB,XLU,XLRE,XLC"
        self.assertIn(f"--symbols {symbols}", sector_cmd["code"])
        self.assertIn(symbols, skill_text)
        self.assertIn("market_risk.json", skill_text)
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "market_risk.json").write_text(risk_json["code"])
            sample = self._local_market_risk(Path(tmp), "as_of=2026-01-15")
            self.assertEqual(sample["credit"]["hy_oas_bp"], 325)
            self.assertEqual(sample["sectors"][0]["symbol"], "XLK")
            self.assertEqual(sample["vix"]["ratio"], 0.9)
            (Path(tmp) / "liquidity.json").write_text(steps_by_id["macro_liquidity"]["template"]["content"])
            _, _, body = self._make_local_app(Path(tmp)).dispatch("GET", "/api/terminal/liquidity?as_of=2026-01-15")
            liquidity = json.loads(body)
            self.assertEqual(liquidity["funding"]["series"][-1]["sofr_effr_bp"], liquidity["summary"]["sofr_effr_bp"])
            self.assertEqual(liquidity["settlements"][0]["net_settlement_b"], 12)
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

    def test_demo_funding_sessions_and_announced_settlements_follow_as_of(self) -> None:
        app = self._make_app()
        cutoff = date(2025, 2, 14)
        endpoint = f"/api/terminal/liquidity?as_of={cutoff}"
        status, _, body = app.dispatch("GET", endpoint)
        self.assertEqual(status, 200)
        doc = json.loads(body)
        funding = doc["funding"]
        self.assertEqual(funding, json.loads(app.dispatch("GET", endpoint)[2])["funding"])
        dates = [date.fromisoformat(p["date"]) for p in funding["series"]]
        self.assertEqual(len(dates), 60)
        self.assertEqual(dates, sorted(set(dates)))
        self.assertEqual(dates[-1], cutoff)
        self.assertTrue(all(d.weekday() < 5 for d in dates))
        spread = doc["summary"]["sofr_effr_bp"]
        self.assertEqual(funding["series"][-1]["sofr_effr_bp"], spread)
        self.assertEqual(funding["sofr_effr_bp"], spread)
        self.assertAlmostEqual((funding["sofr_pct"] - funding["effr_pct"]) * 100, spread)
        rows = doc["settlements"]
        offsets = [(date.fromisoformat(row["date"]) - cutoff).days for row in rows]
        self.assertTrue(all(0 < d <= 90 for d in offsets))
        for start, end in ((0, 14), (14, 30), (30, 60), (60, 90)):
            self.assertTrue(any(start < d <= end for d in offsets))
        self.assertGreater(len({row["security_type"] for row in rows}), 1)
        for row in rows:
            self.assertAlmostEqual(row["net_settlement_b"], row["gross_issuance_b"] - row["maturities_b"])
        # A weekend month-end can roll into the next forward week.
        for as_of in ("2025-02-14", "2025-05-27", "2025-06-01"):
            _, _, body = app.dispatch("GET", f"/api/terminal/liquidity?as_of={as_of}")
            forecast = json.loads(body)
            for week in forecast["forward_weeks"]:
                issues = [r for r in forecast["settlements"] if week["start_date"] <= r["date"] <= week["end_date"]]
                self.assertAlmostEqual(sum(r["net_settlement_b"] for r in issues), -week["debt_net_b"])

    def test_local_funding_uses_only_visible_finite_observations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = self._make_local_app(root)
            path = root / "liquidity.json"
            cutoff = date(2026, 1, 2)
            funding = {
                "sofr_pct": 4.11, "effr_pct": 4.12, "sofr_effr_bp": -1,
                "iorb_pct": "4.15", "srf_usage_b": False, "extra": "hidden",
                "series": [
                    {"date": "2026-01-03", "sofr_effr_bp": 999},
                    {"date": "2025-12-29", "known_at": "2026-01-03", "sofr_effr_bp": 999},
                    {"date": "2026-01-01", "sofr_effr_bp": True},
                    {"date": "2025-12-30", "sofr_effr_bp": "NaN"},
                    {"date": "2025-12-31bad", "sofr_effr_bp": 2},
                    {"date": "2026-01-02", "sofr_effr_bp": -1, "on_rrp_b": 0, "extra": "hidden"},
                    {"date": "2025-12-31", "sofr_effr_bp": 0, "on_rrp_b": "NaN"},
                ],
            }
            payload = {"as_of": cutoff.isoformat(), "funding": funding}
            path.write_text(json.dumps(payload))
            endpoint = "/api/terminal/liquidity?as_of=2026-01-02"
            status, _, body = app.dispatch("GET", endpoint)
            self.assertEqual(status, 200)
            doc = json.loads(body)
            self.assertEqual(doc["status"], "ok")
            self.assertIsNone(doc["summary"])
            self.assertFalse(doc.get("settlements"))
            self.assertEqual(doc["funding"], {
                "sofr_pct": 4.11, "effr_pct": 4.12, "sofr_effr_bp": -1,
                "iorb_pct": None, "srf_usage_b": None,
                "series": [
                    {"date": "2025-12-31", "sofr_effr_bp": 0, "on_rrp_b": None},
                    {"date": "2026-01-02", "sofr_effr_bp": -1, "on_rrp_b": 0},
                ],
            })
            funding["series"] = [
                {"date": (cutoff - timedelta(days=i)).isoformat(), "sofr_effr_bp": i}
                for i in range(122, -2, -1)
            ]
            path.write_text(json.dumps(payload))
            series = json.loads(app.dispatch("GET", endpoint)[2])["funding"]["series"]
            self.assertEqual(len(series), 120)
            self.assertEqual((series[0]["sofr_effr_bp"], series[-1]["date"]), (119, "2026-01-02"))
            for bad in ('{"sofr_pct":1e309}', '{"sofr_pct":NaN}', '{"series":[{"date":"2026-01-03","sofr_effr_bp":1}]}'):
                path.write_text('{"as_of":"2026-01-02","funding":' + bad + '}')
                self.assertEqual(json.loads(app.dispatch("GET", endpoint)[2])["status"], "empty")

    def test_settlements_preserve_announced_dates_and_cap_ordered_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = self._make_local_app(root)
            day = date(2026, 1, 2)
            rows = [
                {"date": "2026-01-05T01:02", "net_settlement_b": 99},
                {"date": "2026-02-30", "net_settlement_b": 99},
                {"date": "2026-01-03", "net_settlement_b": False},
                {"date": "2026-01-05", "gross_issuance_b": 55, "maturities_b": 70.2, "net_settlement_b": -15.2,
                 "security_type": "Bill", "note_zh": "短债", "note_en": "Roll", "private": "hidden"},
                {"date": "2026-01-05", "net_settlement_b": 0, "security_type": "Note", "gross_issuance_b": "Inf"},
                {"date": "2026-01-04", "known_at": "2026-01-03", "net_settlement_b": 99},
            ]
            rows.extend({"date": (day + timedelta(days=i)).isoformat(), "net_settlement_b": i}
                        for i in range(80, 3, -1))
            # A file can also contain prior issues. They must not displace the upcoming schedule.
            rows.extend({"date": (day - timedelta(days=i)).isoformat(), "net_settlement_b": -i}
                        for i in range(1, 62))
            payload = {"as_of": day.isoformat(), "settlements": rows}
            path = root / "liquidity.json"
            path.write_text(json.dumps(payload))
            endpoint = "/api/terminal/liquidity?as_of=2026-01-02"
            status, _, body = app.dispatch("GET", endpoint)
            self.assertEqual(status, 200)
            doc = json.loads(body)
            self.assertEqual(doc["status"], "ok")
            self.assertIsNone(doc["summary"])
            self.assertFalse(doc.get("funding"))
            settlements = doc["settlements"]
            self.assertEqual(len(settlements), 60)
            self.assertEqual(settlements[0], {k: v for k, v in rows[3].items() if k != "private"})
            self.assertEqual((settlements[1]["security_type"], settlements[1]["net_settlement_b"]), ("Note", 0))
            self.assertIsNone(settlements[1]["gross_issuance_b"])
            self.assertEqual(settlements[-1]["net_settlement_b"], 61)
            for field in ("as_of", "known_at"):
                path.write_text(json.dumps({**payload, field: "2026-01-03"}))
                self.assertEqual(json.loads(app.dispatch("GET", endpoint)[2])["status"], "empty")

    def test_partial_liquidity_without_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            app = WebApp(McpContext.build(
                config=SlopbergConfig(privacy_mode=PrivacyMode.RESEARCH),
                provider=LocalCompositeProvider(data_dir=data_dir),
                registry=EngineRegistry.discover(),
            ))
            for key, row, extra in (
                ("forward_weeks", {"week": "W1", "base_b": 8.0}, {}),
                ("balance_sheet", {"item_en": "Reserves", "level_b": 3000.0}, {}),
                ("rules", {"label_en": "Reserve buffer"}, {"summary": {}}),
            ):
                with self.subTest(section=key):
                    payload = {"as_of": "2026-01-02", key: [row], **extra}
                    (data_dir / "liquidity.json").write_text(json.dumps(payload), encoding="utf-8")
                    status, _, body = app.dispatch("GET", "/api/terminal/liquidity?as_of=2026-01-02")
                    self.assertEqual(status, 200)
                    doc = json.loads(body)
                    self.assertEqual(doc["status"], "ok")
                    self.assertIsNone(doc["summary"])
                    self.assertEqual(len(doc[key]), 1)
                    self.assertLessEqual(row.items(), doc[key][0].items())

    def test_terminal_company_call_filters(self) -> None:
        app = self._make_app()
        endpoint = "/api/terminal/company/AAPL?"

        def calls(query: str) -> dict:
            status, _, body = app.dispatch("GET", endpoint + query)
            self.assertEqual(status, 200)
            return json.loads(body)["earnings_calls"]

        result = calls("call_quarter=2026q3&call_section=QA&call_query=%22gross+margin%22")
        self.assertEqual(result["active_filters"], {"quarter": "2026Q3", "section": "qa", "query": '"gross margin"'})
        self.assertEqual(result["available_sections"], ["prepared_remarks", "qa"])
        self.assertEqual([q["period"] for q in result["quarters"]], ["2026Q1", "2026Q2", "2026Q3"])
        self.assertEqual(len(result["excerpts"]), 1)
        excerpt = result["excerpts"][0]
        self.assertEqual((excerpt["period"], excerpt["section"], excerpt["matched_terms"]), ("2026Q3", "Q&A", ["gross margin"]))
        self.assertEqual((excerpt["speaker"], excerpt["role"]), ("Chief Financial Officer", "executive"))

        prepared = calls("call_section=prepared_remarks")
        self.assertEqual([t["period"] for t in prepared["excerpts"]], ["2026Q1", "2026Q2", "2026Q3"])
        self.assertTrue(all(t["section"] == "prepared_remarks" for t in prepared["excerpts"]))
        self.assertEqual(len(calls("call_quarter=2026Q1")["excerpts"]), 3)
        self.assertEqual(len(calls("call_quarter=2026Q2&call_section=Q%26A")["excerpts"]), 2)
        unseen = calls("as_of=2026-11-02&call_quarter=2026Q3&call_query=margin")
        self.assertEqual([q["period"] for q in unseen["quarters"]], ["2026Q1", "2026Q2"])
        self.assertEqual(unseen["excerpts"], [])
        self.assertIsNone(unseen["search_error"])

        for query in ("call_section=unexpected", "call_quarter=2026Q5", "call_quarter=2026", "call_query=%22+%22", "call_query=" + "a" * 121):
            with self.subTest(query=query):
                status, _, body = app.dispatch("GET", endpoint + query)
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(body)["reason_code"], "INVALID_QUERY")

    def test_terminal_company_calls_old_quarters_and_visibility(self) -> None:
        class ArchiveProvider(DemoProvider):
            def get_earnings_call_turns(self, symbol, **kwargs):
                turns = []
                for i in range(13):
                    event = close_cutoff(date(2022 + i // 4, 3 * (i % 4) + 3, 28))
                    turns.append(EarningsCallTurn(
                        symbol, f"{2022 + i // 4}Q{i % 4 + 1}", event, event,
                        "prepared_remarks", 0, "CEO", "executive", f"Report {i}",
                    ))
                late = close_cutoff(date(2025, 4, 1)) + timedelta(seconds=1)
                turns[0] = replace(turns[0], period=" 2022q1 ")
                return (*turns, replace(turns[0], known_at=late, section="operator"),
                        replace(turns[0], event_time=late, period="2025Q2"),
                        replace(turns[0], symbol="MSFT", section="Q&A"),
                        replace(turns[0], period="undated"))

        app = WebApp(McpContext.build(
            config=SlopbergConfig(), provider=ArchiveProvider(), registry=EngineRegistry.discover(),
        ))
        endpoint = "/api/terminal/company/AAPL?as_of=2025-04-01&call_quarter=2022Q1&call_query=report"
        status, _, body = app.dispatch("GET", endpoint)
        self.assertEqual(status, 200)
        result = json.loads(body)["earnings_calls"]
        self.assertEqual(len(result["quarters"]), 13)
        self.assertEqual(result["quarters"][0]["period"], "2022Q1")
        self.assertEqual(result["quarters"][0]["turn_count"], 1)
        self.assertEqual(result["available_sections"], ["prepared_remarks"])
        self.assertEqual([t["text"] for t in result["excerpts"]], ["Report 0"])

    def test_terminal_company_optional_transcript_failure_is_isolated(self) -> None:
        class MissingTranscripts(DemoProvider):
            def get_earnings_call_turns(self, symbol, **kwargs):
                raise OSError("sensitive provider detail")

        app = WebApp(McpContext.build(
            config=SlopbergConfig(), provider=MissingTranscripts(), registry=EngineRegistry.discover(),
        ))
        status, _, body = app.dispatch("GET", "/api/terminal/company/AAPL?call_section=qa")
        self.assertEqual(status, 200)
        self.assertNotIn(b"sensitive provider detail", body)
        doc = json.loads(body)
        self.assertTrue(doc["kline"]["bars"])
        self.assertTrue(doc["earnings_calls"]["search_error"])
        self.assertEqual(doc["earnings_calls"]["excerpts"], [])

    def test_terminal_company_trailing_bars_and_indicator_warmup(self) -> None:
        app = self._make_app()
        day = date(2026, 8, 31)
        endpoint = f"/api/terminal/company/MSFT?as_of={day}"
        prices = app.ctx.provider.get_bars("MSFT", as_of=day, cutoff_instant=close_cutoff(day))
        for query, count in (("", 260), ("&bars_limit=400", 400), ("&bars_limit=20", 20)):
            with self.subTest(query=query):
                status, _, body = app.dispatch("GET", endpoint + query)
                self.assertEqual(status, 200)
                bars = json.loads(body)["kline"]["bars"]
                self.assertEqual([row["date"] for row in bars], [b.date.isoformat() for b in prices[-count:]])
                # The first displayed bar must already include the earlier warm-up sessions.
                closes = [bar.close for bar in prices[:len(prices) - count + 1]]
                for window in (20, 50, 200):
                    self.assertAlmostEqual(bars[0][f"sma{window}"], sum(closes[-window:]) / window, places=4)
                self.assertEqual(bars[0]["rsi14"], wilder_rsi(closes))

        for limit in ("0", "19", "401", "30.5", "invalid"):
            with self.subTest(limit=limit):
                status, _, body = app.dispatch("GET", f"{endpoint}&bars_limit={limit}")
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(body)["reason_code"], "INVALID_QUERY")

    def test_terminal_company_rsi_retains_history_across_price_pages(self) -> None:
        # A single gain followed by flat closes keeps Wilder RSI at 100. A
        # sliding warm-up that discards the gain would incorrectly give 50.
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            days = [date(2023, 1, 2) + timedelta(days=i) for i in range(1000)]
            prices = []
            for day in days:
                if day.weekday() < 5:
                    price = 100 if not prices else 101
                    prices.append(Bar(day, price, price, price, price, 100, close_cutoff(day)))
            save_bars_json(data_dir / "prices" / "AAA.json", prices)
            app = WebApp(McpContext.build(
                config=SlopbergConfig(), provider=LocalCompositeProvider(data_dir=data_dir),
                registry=EngineRegistry.discover(),
            ))
            status, _, body = app.dispatch("GET", f"/api/terminal/company/AAA?as_of={days[-1]}&bars_limit=400")
            self.assertEqual(status, 200)
            chart = json.loads(body)["kline"]
            self.assertEqual(chart["bars"][0]["rsi14"], 100)
            self.assertEqual(chart["latest_indicators"]["rsi14"], 100)

    def test_terminal_company_cost_only_for_personal_holdings(self) -> None:
        for mode in PrivacyMode:
            with self.subTest(mode=mode):
                app = self._make_app(mode)
                status, _, body = app.dispatch("GET", "/api/terminal/company/MSFT?as_of=2026-08-31")
                self.assertEqual(status, 200)
                position = json.loads(body)["research"]["position"]
                if mode is PrivacyMode.PERSONAL:
                    self.assertEqual(position["average_cost"], 375.0)
                    self.assertEqual(position["currency"], "USD")
                else:
                    self.assertIsNone(position.get("average_cost"))

    def test_company_ledger_is_redacted_without_reading_private_rows(self) -> None:
        class PrivateRowsGuard(DemoProvider):
            def get_transactions(self, **kwargs):
                reads.append("transactions")
                return super().get_transactions(**kwargs)

            def get_decisions(self, **kwargs):
                reads.append("decisions")
                return super().get_decisions(**kwargs)

        for mode in (PrivacyMode.RESEARCH, PrivacyMode.ANALYTICS):
            with self.subTest(mode=mode):
                reads = []
                app = WebApp(McpContext.build(
                    config=SlopbergConfig(privacy_mode=mode), provider=PrivateRowsGuard(),
                    registry=EngineRegistry.discover(),
                ))
                status, _, body = app.dispatch("GET", "/api/terminal/company/MSFT")
                self.assertEqual(status, 200)
                self.assertEqual(reads, [])
                self.assertEqual(json.loads(body)["ledger"], {
                    "status": "redacted", "reason_code": "REQUIRES_PERSONAL_PRIVACY_MODE",
                    "summary": None, "transactions": [], "decisions": [],
                })
                for field in ("transaction_id", "decision_id", "realized_pnl", "buy_count", "sell_count", "total_fees"):
                    self.assertNotIn(f'"{field}"', body.decode())

    def test_company_ledger_scopes_fifo_and_forward_returns_to_visible_events(self) -> None:
        monday = date(2025, 1, 6)
        days = [monday + timedelta(days=i) for i in range(90) if i % 7 < 5]
        first, next_day, future = days[0], days[1], days[61]

        class LedgerProvider(DemoProvider):
            # Supply unsorted, mixed-symbol rows even when filters are requested.
            def get_portfolio_snapshot(self, **kwargs):
                return None

            def get_transactions(self, **kwargs):
                return (
                    TransactionRecord("exit", "MSFT", next_day, close_cutoff(next_day), "sell", 4, 130, 4),
                    TransactionRecord("z", "nasdaq:msft", first, close_cutoff(first), "buy", 3, 100, 3),
                    TransactionRecord("a", "MSFT", first, close_cutoff(first), "buy", 2, 120, 4),
                    TransactionRecord("late", "MSFT", first, close_cutoff(future), "buy", 1, 99),
                    TransactionRecord("future", "MSFT", future, close_cutoff(first), "sell", 1, 99),
                    TransactionRecord("other", "AAPL", first, close_cutoff(first), "buy", 1, 99),
                )

            def get_decisions(self, **kwargs):
                return tuple(
                    DecisionEvent(key, key, symbol, "buy", day, close_cutoff(known), "plan", "ma-trend-v1")
                    for key, symbol, day, known in (
                        ("second", "MSFT", next_day, next_day), ("first", "msft", first, first),
                        ("late", "MSFT", first, future), ("future", "MSFT", future, first),
                        ("other", "AAPL", first, first),
                    )
                )

            def get_bars(self, symbol, **kwargs):
                result = []
                for i, day in enumerate(days):
                    price = 100 + (i if symbol == "SPY" else 2 * i)
                    result.append(Bar(day, price, price, price, price, 10, close_cutoff(day)))
                return tuple(result)

        app = WebApp(McpContext.build(
            config=SlopbergConfig(privacy_mode=PrivacyMode.PERSONAL), provider=LedgerProvider(),
            registry=EngineRegistry.discover(),
        ))

        def ledger_at(index, symbol="msft"):
            status, _, body = app.dispatch("GET", f"/api/terminal/company/{symbol}?as_of={days[index]}")
            self.assertEqual(status, 200)
            ledger = json.loads(body)["ledger"]
            self.assertEqual((ledger["status"], ledger["reason_code"]), ("ok", "OK"))
            return ledger

        early = ledger_at(4)
        for row in [*early["transactions"], *early["decisions"]]:
            self.assertTrue(all(value is None for value in row["forward"].values()))
        ledger = ledger_at(60)
        fills, decisions, summary = ledger["transactions"], ledger["decisions"], ledger["summary"]
        self.assertEqual([tx["transaction_id"] for tx in fills], ["exit", "a", "z"])
        self.assertEqual([d["decision_id"] for d in decisions], ["second", "first"])
        self.assertEqual({row["symbol"] for row in [*fills, *decisions]}, {"MSFT"})
        self.assertEqual((summary["buy_count"], summary["sell_count"], summary["total_fees"]), (2, 1, 11))
        # Sell the entire first lot (303) and one share of the second (122) for 516 net.
        self.assertEqual((summary["realized_pnl"], summary["remaining_qty"], summary["average_cost"]), (91, 1, 122))
        self.assertIsNone(fills[0]["forward"]["d60_pct"])
        for row in (fills[-1], decisions[-1]):
            self.assertEqual(row["forward"], {
                "d5_pct": 10, "d5_excess_pct": 5, "d20_pct": 40, "d20_excess_pct": 20,
                "d60_pct": 120, "d60_excess_pct": 60,
            })
        empty = ledger_at(60, "NVDA")
        self.assertEqual((empty["transactions"], empty["decisions"]), ([], []))
        self.assertEqual(empty["summary"]["remaining_qty"], 0)
        self.assertIsNone(empty["summary"]["average_cost"])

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

    def test_batch1_watchlist_and_trades_yearly_curves_privacy(self) -> None:
        cfg_pub = SlopbergConfig(privacy_mode=PrivacyMode.ANALYTICS)
        ctx_pub = McpContext.build(config=cfg_pub, provider=DemoProvider(), registry=EngineRegistry.discover())
        app_pub = WebApp(ctx_pub)

        code_w, _, raw_w = app_pub.dispatch("GET", "/api/terminal/watchlist")
        doc_w = json.loads(raw_w.decode("utf-8"))
        self.assertEqual(code_w, 200)
        self.assertEqual(doc_w["status"], "ok")
        self.assertTrue(doc_w["items"])
        first = doc_w["items"][0]
        self.assertIn("latest_close", first)
        self.assertIn("signal_state", first)
        self.assertNotIn("market_value", first)

        code_t, _, raw_t = app_pub.dispatch("GET", "/api/terminal/trades")
        doc_t = json.loads(raw_t.decode("utf-8"))
        self.assertEqual(code_t, 200)
        self.assertTrue(doc_t["yearly_curves"])
        sample_day = next(iter(doc_t["yearly_curves"].values()))[0]
        self.assertIn("ytd_return_pct", sample_day)
        self.assertNotIn("ytd_realized_pnl", sample_day)

        cfg_per = SlopbergConfig(privacy_mode=PrivacyMode.PERSONAL)
        ctx_per = McpContext.build(config=cfg_per, provider=DemoProvider(), registry=EngineRegistry.discover())
        app_per = WebApp(ctx_per)
        code_tp, _, raw_tp = app_per.dispatch("GET", "/api/terminal/trades")
        doc_tp = json.loads(raw_tp.decode("utf-8"))
        self.assertEqual(code_tp, 200)
        sample_p = next(iter(doc_tp["yearly_curves"].values()))[0]
        self.assertIn("ytd_realized_pnl", sample_p)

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
