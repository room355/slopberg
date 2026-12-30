"""Regression tests for local market risk and portfolio history."""

from dataclasses import replace
from datetime import date
import json
from pathlib import Path
import tempfile
import unittest

from slopberg.core.config import SlopbergConfig
from slopberg.core.pit import Bar, PortfolioHistoryPoint, close_cutoff
from slopberg.core.privacy import PrivacyMode
from slopberg.mcp import TOOL_SPECS, McpContext, call_tool
from slopberg.providers import DatasetStatus, DemoProvider, LocalCompositeProvider, parse_fred_csv, save_bars_json
from slopberg.signals.registry import EngineRegistry
from slopberg.web import WebApp


class TestMarketRiskProvider(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "market_risk.json"
        self.day = date(2025, 10, 3)
        self.cutoff = close_cutoff(self.day)

    def test_single_partial_snapshot_has_no_invented_breadth(self) -> None:
        self.path.write_text(json.dumps({
            "as_of": "2025-10-03", "known_at": "2025-10-03T16:00:00-04:00",
            "vix": 16, "vix3m": 20, "spx_above_sma50_pct": 58.5,
            "cross_market": {"dxy": {"value": 103.2, "unit": "index"}, "wti": 70},
            "hy_oas_bp": 340, "ig_oas_bp": 95, "move_index": 96.5, "nfci": -0.4,
            "gamma_direction": "positive", "gamma_flip_spx": 5600,
            "sector_strength": [
                {"symbol": "xlk", "ret_20d_pct": 3, "excess_20d_pct": 1.5, "name": "ignored"},
                {"symbol": "OTHER", "ret_20d_pct": 5},
            ],
        }))
        provider = LocalCompositeProvider(self.root)
        snap = provider.get_market_risk(as_of=self.day, cutoff_instant=self.cutoff)
        self.assertIsNotNone(snap)
        self.assertEqual((snap.as_of, snap.known_at), (self.day, self.cutoff))
        self.assertEqual((snap.vix, snap.vix3m, snap.vix_term_ratio), (16, 20, 0.8))
        self.assertEqual(snap.spx_above_sma50_pct, 58.5)
        self.assertIsNone(snap.ndx_above_sma200_pct)
        self.assertEqual(snap.cross_market_dict["dxy"], {"value": 103.2, "unit": "index"})
        self.assertEqual(snap.cross_market_dict["wti"], {"value": 70})
        self.assertEqual((snap.hy_oas_bp, snap.ig_oas_bp, snap.move_index, snap.nfci), (340, 95, 96.5, -0.4))
        self.assertEqual((snap.gamma_direction, snap.gamma_flip_spx), ("positive", 5600))
        self.assertEqual(snap.sector_strength, ({"symbol": "XLK", "ret_20d_pct": 3, "excess_20d_pct": 1.5},))

        ctx = McpContext.build(
            config=SlopbergConfig(), provider=provider, registry=EngineRegistry.discover(include_entry_points=False),
        )
        market = call_tool("get_research", {"view": "market", "as_of": str(self.day)}, ctx)
        data = json.loads(json.dumps(market, allow_nan=False))["data"]
        self.assertEqual(set(data), {"view", "vix", "breadth", "cross_market", "macro_rates", "macro_indicators"})
        self.assertEqual(data["vix"]["vix_term_ratio"], 0.8)
        self.assertEqual(data["cross_market"]["dxy"]["value"], 103.2)
        self.assertIsNone(data["breadth"]["ndx_above_sma200_pct"])

    def test_history_filters_before_selecting_latest_revision_per_session(self) -> None:
        rows = [
            {"as_of": "2025-10-03", "known_at": "2025-10-03T20:00:01Z", "vix": 26},
            {"as_of": "2025-10-02", "known_at": "2025-10-03T19:00:00Z", "vix": 19},
            {"as_of": "2025-10-06", "known_at": "2025-10-02T20:00:00Z", "vix": 45},
            {"as_of": "2025-10-01", "known_at": "2025-10-01T20:00:00Z", "vix": 16},
            {"as_of": "2025-10-02", "known_at": "2025-10-02T20:00:00Z", "vix": 18},
        ]
        for data in (rows, {"snapshots": rows}):
            with self.subTest(envelope=isinstance(data, dict)):
                self.path.write_text(json.dumps(data))
                provider = LocalCompositeProvider(self.root)
                query = {"as_of": self.day, "cutoff_instant": self.cutoff}
                self.assertEqual(provider.get_market_risk(**query).vix, 19)
                self.assertEqual([s.vix for s in provider.get_market_risk_history(**query)], [16, 19])
                self.assertEqual([s.vix for s in provider.get_market_risk_history(**query, limit=1)], [19])
                self.assertEqual(provider.get_market_risk_history(**query, limit=0), ())
                self.assertEqual(provider.latest_session(now=self.cutoff), date(2025, 10, 2))
                self.assertIsNone(provider.get_market_risk(as_of=date(2025, 9, 30), cutoff_instant=self.cutoff))
                self.assertEqual(provider.get_market_risk(as_of=self.day, cutoff_instant=close_cutoff("2025-10-02")).vix, 18)

    def test_demo_history_respects_both_clocks_and_limit(self) -> None:
        provider = DemoProvider(start=date(2025, 9, 1), end=date(2025, 10, 10))
        history = provider.get_market_risk_history(
            as_of=self.day, cutoff_instant=close_cutoff("2025-10-02"), limit=2,
        )
        self.assertEqual([s.as_of for s in history], [date(2025, 10, 1), date(2025, 10, 2)])
        for name in ("hy_oas_bp", "ig_oas_bp", "move_index", "nfci"):
            with self.subTest(metric=name):
                values = [getattr(s, name) for s in history]
                self.assertTrue(all(isinstance(value, float) for value in values))
                self.assertNotEqual(values[0], values[1])
        self.assertTrue(all(s.hy_oas_bp > s.ig_oas_bp > 0 and s.move_index > 0 for s in history))
        history = provider.get_market_risk_history(as_of=self.day, cutoff_instant=close_cutoff("2025-10-10"))
        self.assertEqual(history[-1], provider.get_market_risk(as_of=self.day, cutoff_instant=self.cutoff))

    def test_health_distinguishes_missing_vix_fallback_and_snapshot(self) -> None:
        def health():
            report = LocalCompositeProvider(self.root).get_data_status(privacy_mode="research")
            return next(d for d in report.datasets if d.dataset == "market_risk")

        self.assertEqual(health().status, DatasetStatus.UNAVAILABLE)
        (self.root / "macro").mkdir()
        (self.root / "macro" / "VIXCLS.json").write_text(json.dumps([
            {"observation_date": "2025-10-01", "value": 18.2},
            {"observation_date": "2025-10-02", "value": 17.1},
        ]))
        fallback = health()
        self.assertEqual((fallback.status, fallback.record_count), (DatasetStatus.READY, 2))
        self.assertIn("VIXCLS", fallback.detail)
        self.path.write_text(json.dumps({
            "as_of": "2025-10-03", "known_at": "2025-10-03T20:00:00Z", "vix": 18,
        }))
        snapshot = health()
        self.assertEqual((snapshot.status, snapshot.record_count), (DatasetStatus.READY, 1))
        self.assertIn("market_risk.json", snapshot.detail)
        self.assertEqual((snapshot.as_of, snapshot.known_at), (self.day, self.cutoff))

    def test_fred_credit_series_units_and_retrieval_cutoff(self) -> None:
        for series, unit in (("BAMLH0A0HYM2", "percent"), ("BAMLC0A0CM", "percent"), ("NFCI", "index")):
            with self.subTest(series=series):
                csv = f"observation_date,{series}\n2025-10-01,1.25\n"
                point, = parse_fred_csv(series, csv, retrieved_at=self.cutoff)
                self.assertEqual((point.value, point.unit, point.known_at), (1.25, unit, self.cutoff))

    def test_unsafe_or_malformed_file_fails_in_isolation(self) -> None:
        bar = Bar(self.day, 100, 100, 100, 100, 50, self.cutoff)
        save_bars_json(self.root / "prices" / "SPY.json", [bar])
        valid = {"as_of": "2025-10-03", "known_at": "2025-10-03T20:00:00Z", "vix": 16}
        cases = {
            "malformed": "{",
            "missing timestamp": json.dumps({"as_of": "2025-10-03", "vix": 1}),
            "naive timestamp": json.dumps({**valid, "known_at": "2025-10-03T18:00:00"}),
            "wrong type": json.dumps({**valid, "nfci": True}),
            "negative denominator": json.dumps({**valid, "vix3m": -20}),
            "out-of-range breadth": json.dumps({**valid, "spx_above_sma50_pct": 101}),
            "malformed nested observation": json.dumps({**valid, "cross_market": {"dxy": []}}),
            "nonfinite": json.dumps([valid, {**valid, "hy_oas_bp": float("nan")}]),
            "overflow": json.dumps({**valid, "cross_market": {"dxy": 1.0}}).replace("1.0", "1e999"),
            "sector overflow": json.dumps({**valid, "sector_strength": [{"symbol": "XLK", "ret_5d_pct": 10**350}]}),
            "deep nesting": "[" * 4000 + "]" * 4000,
            "oversize": json.dumps(valid).ljust(5 * 1024 * 1024 + 1),
            "symlink": None,
        }
        for name, data in cases.items():
            with self.subTest(case=name):
                if data is None:
                    source = self.root / "other.json"
                    source.write_text(json.dumps(valid))
                    self.path.unlink(missing_ok=True)
                    self.path.symlink_to(source)
                else:
                    self.path.write_text(data)
                provider = LocalCompositeProvider(self.root)
                statuses = provider.get_data_status(privacy_mode="research")
                health = next(d for d in statuses.datasets if d.dataset == "market_risk")
                self.assertEqual(health.status, DatasetStatus.VALIDATION_FAILED)
                self.assertIsNone(provider.get_market_risk(as_of=self.day, cutoff_instant=self.cutoff))
                self.assertEqual(provider.get_bars("SPY", as_of=self.day, cutoff_instant=self.cutoff), (bar,))


class TestPortfolioBenchmark(unittest.TestCase):
    def test_missing_benchmark_defaults_to_none_and_rejects_nonfinite_values(self) -> None:
        day = date(2025, 10, 1)
        point = PortfolioHistoryPoint(
            as_of=day, known_at=close_cutoff(day), nav_index=100, daily_return_pct=0,
            cumulative_return_pct=0, benchmark_symbol="SPY", drawdown_pct=0,
        )
        self.assertIsNone(point.benchmark_cumulative_return_pct)
        for invalid in (False, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                replace(point, benchmark_cumulative_return_pct=invalid)

    def test_portfolio_history_schema_allows_null_and_projected_fields(self) -> None:
        spec = next(tool for tool in TOOL_SPECS if tool["name"] == "get_portfolio")
        data = spec["outputSchema"]["properties"]["data"]["anyOf"][0]
        point = data["properties"]["points"]["items"]
        key = "benchmark_cumulative_return_pct"
        self.assertCountEqual(point["properties"][key]["type"], ["number", "null"])
        self.assertNotIn(key, point.get("required", []))

    def test_missing_spy_on_active_and_exit_dates_does_not_distort_beta(self) -> None:
        days = [date(2025, 10, d) for d in range(1, 32)]
        sessions = [day for day in days if day.weekday() < 5]
        holdings, benchmark = [], []
        for i, day in enumerate(sessions):
            price = 100.0 if i % 2 == 0 else 102.0
            holdings.append(Bar(day, price, price, price, price, 1000, close_cutoff(day)))
            # Both series have identical daily returns except for a jump across the gap.
            if i != 10 and day != sessions[-1]:
                spy = price if i < 10 else price * 1.5
                benchmark.append(Bar(day, spy, spy, spy, spy, 1000, close_cutoff(day)))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            save_bars_json(root / "prices" / "AAA.json", holdings)
            save_bars_json(root / "prices" / "SPY.json", benchmark)
            (root / "trades.csv").write_text(
                "trade_date,symbol,action,quantity,price,fees\n"
                "2025-10-01,AAA,buy,1,100,0\n"
                "2025-10-31,AAA,sell,1,100,0\n",
                encoding="utf-8",
            )
            ctx = McpContext.build(
                config=SlopbergConfig(privacy_mode=PrivacyMode.ANALYTICS),
                provider=LocalCompositeProvider(data_dir=root),
                registry=EngineRegistry.discover(include_entry_points=False),
            )
            status, _, body = WebApp(ctx).dispatch("GET", "/api/terminal/portfolio?as_of=2025-10-31")

        self.assertEqual(status, 200)
        doc = json.loads(body)
        points = doc["history"]
        self.assertEqual([p["as_of"] for p in points], [d.isoformat() for d in sessions])
        returns = [p["benchmark_cumulative_return_pct"] for p in points]
        self.assertEqual(returns[0], 0.0)
        self.assertIsNone(returns[10])
        self.assertEqual(returns[11], 53.0)
        self.assertIsNone(returns[-1])
        self.assertEqual(doc["risk_metrics"]["beta_vs_benchmark"], 1.0)
