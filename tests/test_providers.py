"""Regression tests for benchmark gaps in local portfolio history."""

from dataclasses import replace
from datetime import date
import json
from pathlib import Path
import tempfile
import unittest

from slopberg.core.config import SlopbergConfig
from slopberg.core.pit import Bar, PortfolioHistoryPoint, close_cutoff
from slopberg.core.privacy import PrivacyMode
from slopberg.mcp import TOOL_SPECS, McpContext
from slopberg.providers import LocalCompositeProvider, save_bars_json
from slopberg.signals.registry import EngineRegistry
from slopberg.web import WebApp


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
