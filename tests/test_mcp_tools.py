"""Functional, strict PIT, privacy tier, pagination, and field-projection tests for all 8 MCP tools."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import unittest

from slopberg.core.config import SlopbergConfig
from slopberg.core.privacy import PrivacyMode
from slopberg.mcp import McpContext, call_tool
from slopberg.providers.demo import DemoProvider
from slopberg.signals.registry import EngineRegistry

EXAMPLE_PLUGIN_DIR = Path(__file__).resolve().parents[1] / "examples/custom_signal_plugin/src/donchian_example"


def _ctx(privacy_mode: PrivacyMode = PrivacyMode.RESEARCH, *, with_external_plugin: bool = False) -> McpContext:
    cfg = SlopbergConfig(privacy_mode=privacy_mode)
    provider = DemoProvider()
    plugin_dirs = (EXAMPLE_PLUGIN_DIR,) if with_external_plugin else ()
    registry = EngineRegistry.discover(include_entry_points=False, include_builtins=True, plugin_dirs=plugin_dirs)
    return McpContext.build(config=cfg, provider=provider, registry=registry)


class McpEightToolsTests(unittest.TestCase):
    def test_01_get_data_status_reports_health_and_privacy(self) -> None:
        res = call_tool("get_data_status", {}, _ctx(PrivacyMode.RESEARCH))
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["data"]["datasets"]["prices"]["status"], "ready")
        self.assertEqual(res["data"]["datasets"]["portfolio"]["status"], "permission_denied")
        self.assertEqual(res["data"]["datasets"]["portfolio"]["reason_code"], "REDACTED_BY_PRIVACY_MODE")
        self.assertIn("value-momentum-v1", [e["engine_id"] for e in res["data"]["signals"]["engines"]])

    def test_02_list_instruments_filtering_and_cursor_pagination(self) -> None:
        ctx = _ctx()
        page1 = call_tool("list_instruments", {"limit": 3}, ctx)
        self.assertEqual(page1["status"], "ok")
        self.assertEqual(page1["data"]["total_count"], 7)
        self.assertEqual(len(page1["data"]["items"]), 3)
        self.assertIsNotNone(page1["next_cursor"])

        page2 = call_tool("list_instruments", {"limit": 3, "cursor": page1["next_cursor"]}, ctx)
        self.assertEqual(len(page2["data"]["items"]), 3)
        page3 = call_tool("list_instruments", {"limit": 3, "cursor": page2["next_cursor"]}, ctx)
        self.assertEqual(len(page3["data"]["items"]), 1)
        self.assertIsNone(page3["next_cursor"])

        # Reusing a cursor with changed filter parameters MUST fail loudly with INVALID_CURSOR.
        tampered = call_tool("list_instruments", {"asset_classes": ["equity"], "limit": 3, "cursor": page1["next_cursor"]}, ctx)
        self.assertEqual(tampered["status"], "invalid_arguments")
        self.assertEqual(tampered["reason_code"], "INVALID_CURSOR")

        # Filter by commodity & bond ETFs.
        non_eq = call_tool("list_instruments", {"asset_classes": ["commodity_etf", "bond_etf"]}, ctx)
        self.assertEqual({row["symbol"] for row in non_eq["data"]["items"]}, {"SLV", "TLT"})

    def test_03_get_time_series_prices_weekly_macro_valuation_and_fields(self) -> None:
        ctx = _ctx()
        weekly = call_tool(
            "get_time_series",
            {
                "dataset": "prices",
                "symbols": ["AAPL", "UNKNOWNXYZ"],
                "start": "2026-10-01",
                "end": "2026-12-29",
                "interval": "1w",
                "fields": ["close", "volume"],
            },
            ctx,
        )
        self.assertEqual(weekly["status"], "partial")
        self.assertEqual(weekly["data"]["missing_symbols"], ["UNKNOWNXYZ"])
        self.assertTrue(weekly["data"]["points"])
        self.assertEqual(set(weekly["data"]["points"][0].keys()), {"symbol", "date", "close", "volume"})

        macro = call_tool(
            "get_time_series",
            {"dataset": "macro", "symbols": ["DGS10", "UNRATE"], "start": "2026-06-01", "end": "2026-12-29", "interval": "1m"},
            ctx,
        )
        self.assertEqual(macro["status"], "ok")
        self.assertTrue(any(p["series_id"] == "DGS10" for p in macro["data"]["points"]))

        val_hist = call_tool(
            "get_time_series",
            {"dataset": "valuation", "symbols": ["AAPL"], "start": "2026-11-01", "end": "2026-12-29", "fields": ["pe_ttm", "pe_percentile_3y"]},
            ctx,
        )
        self.assertEqual(val_hist["status"], "ok")
        self.assertEqual(set(val_hist["data"]["points"][0].keys()), {"symbol", "date", "pe_ttm", "pe_percentile_3y"})

        # Unknown field name fails loudly.
        bad_field = call_tool("get_time_series", {"dataset": "prices", "symbols": ["AAPL"], "fields": ["not_a_field"]}, ctx)
        self.assertEqual(bad_field["status"], "invalid_arguments")
        self.assertEqual(bad_field["reason_code"], "UNKNOWN_FIELD")

    def test_04_get_fundamentals_respects_filing_lag_pit(self) -> None:
        ctx = _ctx()
        before_q3_filing = call_tool("get_fundamentals", {"symbols": ["AAPL"], "as_of": "2026-10-15", "fields": ["revenue", "free_cash_flow", "filing_ref"]}, ctx)
        after_q3_filing = call_tool("get_fundamentals", {"symbols": ["AAPL"], "as_of": "2026-11-10", "fields": ["revenue", "free_cash_flow", "filing_ref"]}, ctx)

        self.assertEqual(before_q3_filing["status"], "ok")
        self.assertTrue(all(rec["period_end"] <= "2026-06-30" for rec in before_q3_filing["data"]["records"]))
        self.assertEqual(after_q3_filing["data"]["records"][-1]["period_end"], "2026-09-30")

    def test_05_get_portfolio_enforces_three_privacy_tiers_and_asset_classes(self) -> None:
        # RESEARCH: completely denied across all views.
        r_ctx = _ctx(PrivacyMode.RESEARCH)
        for view in ("overview", "history", "transactions"):
            res = call_tool("get_portfolio", {"view": view}, r_ctx)
            self.assertEqual(res["status"], "permission_denied", view)
            self.assertIsNone(res["data"])

        # ANALYTICS: overview + history allowed WITHOUT monetary amounts; transactions denied!
        a_ctx = _ctx(PrivacyMode.ANALYTICS)
        ov = call_tool("get_portfolio", {"view": "overview"}, a_ctx)
        self.assertEqual(ov["status"], "ok")
        self.assertIsNone(ov["data"]["total_value"])
        self.assertIsNone(ov["data"]["total_cost_basis"])
        self.assertIn("commodity_etf", ov["data"]["asset_class_weights"])
        self.assertIn("bond_etf", ov["data"]["asset_class_weights"])
        by_sym = {p["symbol"]: p for p in ov["data"]["positions"]}
        self.assertEqual(by_sym["SLV"]["asset_class"], "commodity_etf")
        self.assertEqual(by_sym["TLT"]["asset_class"], "bond_etf")
        self.assertIsNone(by_sym["MSFT"]["market_value"])
        self.assertIsNone(by_sym["MSFT"]["quantity"])

        hist = call_tool("get_portfolio", {"view": "history", "start": "2026-12-01", "end": "2026-12-29"}, a_ctx)
        self.assertEqual(hist["status"], "ok")
        self.assertTrue(all(pt["total_value"] is None for pt in hist["data"]["points"]))

        tx_denied = call_tool("get_portfolio", {"view": "transactions"}, a_ctx)
        self.assertEqual(tx_denied["status"], "permission_denied")
        self.assertEqual(tx_denied["reason_code"], "REQUIRES_PERSONAL_PRIVACY_MODE")

        # PERSONAL: full values + transactions allowed!
        p_ctx = _ctx(PrivacyMode.PERSONAL)
        p_ov = call_tool("get_portfolio", {"view": "overview"}, p_ctx)
        self.assertGreater(p_ov["data"]["total_value"], 0.0)
        p_tx = call_tool("get_portfolio", {"view": "transactions", "symbol": "MSFT"}, p_ctx)
        self.assertEqual(p_tx["status"], "ok")
        self.assertEqual(p_tx["data"]["total_count"], 2)

    def test_06_get_research_strict_pit_ticker_external_scan_and_market_fields(self) -> None:
        ctx = _ctx(PrivacyMode.RESEARCH, with_external_plugin=True)

        # Strict PIT ticker review: on 2026-10-15 every section must be <= 2026-10-15!
        ticker = call_tool("get_research", {"view": "ticker", "symbol": "AAPL", "as_of": "2026-10-15"}, ctx)
        self.assertEqual(ticker["status"], "ok")
        self.assertEqual(ticker["data"]["latest_bar"]["date"], "2026-10-15")
        self.assertEqual(ticker["data"]["valuation"]["as_of"], "2026-10-15")
        self.assertLessEqual(ticker["data"]["latest_fundamentals"]["period_end"], "2026-06-30")
        self.assertEqual(ticker["data"]["position"]["reason_code"], "REDACTED_BY_PRIVACY_MODE")

        # Scan with external 5-factor plugin engine.
        scan = call_tool(
            "get_research",
            {"view": "scan", "engine_id": "donchian-breakout-v1", "symbols": ["MSFT", "AAPL"], "actionable_only": True},
            ctx,
        )
        self.assertEqual(scan["status"], "ok")
        self.assertEqual(scan["data"]["primary_engine_id"], "donchian-breakout-v1")
        self.assertTrue(all(len(ev["factors"]) == 5 for ev in scan["data"]["primary"]))

        # Market view field projection shrinks JSON payload substantially.
        full_mkt = call_tool("get_research", {"view": "market"}, ctx)
        slim_mkt = call_tool("get_research", {"view": "market", "fields": ["vix", "macro_rates"]}, ctx)
        self.assertEqual(set(slim_mkt["data"].keys()), {"view", "vix", "macro_rates"})
        self.assertLess(len(json.dumps(slim_mkt)), len(json.dumps(full_mkt)) * 0.65)

    def test_07_get_earnings_call_evidence_pit_catalog_search_and_turns(self) -> None:
        ctx = _ctx()
        # Before Q3 calls (late Oct / early Nov 2026), only Q1 & Q2 should appear!
        early_q = call_tool("get_earnings_call_evidence", {"mode": "quarters", "symbol": "MSFT", "as_of": "2026-09-01"}, ctx)
        self.assertEqual([q["period"] for q in early_q["data"]["quarters"]], ["2026Q1", "2026Q2"])

        catalog = call_tool("get_earnings_call_evidence", {"mode": "catalog"}, ctx)
        self.assertEqual({item["symbol"] for item in catalog["data"]["items"]}, {"AAPL", "MSFT", "XOM"})

        hits = call_tool(
            "get_earnings_call_evidence",
            {"mode": "search", "symbol": "XOM", "query": '"free cash flow" negative', "section": "all"},
            ctx,
        )
        self.assertEqual(hits["status"], "ok")
        self.assertGreaterEqual(hits["data"]["total_count"], 2)

        turns = call_tool("get_earnings_call_evidence", {"mode": "turns", "symbol": "AAPL", "period": "2026Q3", "limit": 2}, ctx)
        self.assertEqual(turns["status"], "ok")
        self.assertEqual(len(turns["data"]["turns"]), 2)
        self.assertIsNotNone(turns["next_cursor"])

    def test_08_get_events_signals_and_private_decision_gating(self) -> None:
        # In RESEARCH mode, decisions-only is permission_denied; mixed signals+decisions returns partial + warning.
        r_ctx = _ctx(PrivacyMode.RESEARCH)
        dec_only = call_tool("get_events", {"event_types": ["decisions"]}, r_ctx)
        self.assertEqual(dec_only["status"], "permission_denied")
        self.assertEqual(dec_only["reason_code"], "REQUIRES_PERSONAL_PRIVACY_MODE")

        mixed = call_tool("get_events", {"event_types": ["signals", "decisions"], "symbols": ["AAPL"], "action_tiers": ["actionable"]}, r_ctx)
        self.assertEqual(mixed["status"], "partial")
        self.assertTrue(mixed["warnings"])
        self.assertTrue(all(ev["event_type"] == "signal" for ev in mixed["data"]["events"]))

        # In PERSONAL mode, both signals and decisions are returned!
        p_ctx = _ctx(PrivacyMode.PERSONAL)
        p_mixed = call_tool("get_events", {"event_types": ["signals", "decisions"], "symbols": ["AAPL"]}, p_ctx)
        self.assertEqual(p_mixed["status"], "ok")
        types = {ev["event_type"] for ev in p_mixed["data"]["events"]}
        self.assertEqual(types, {"signal", "decision"})


if __name__ == "__main__":
    unittest.main()
