"""Check that a plugin's ranking survives serialization and portfolio scan batching."""

from datetime import date, timedelta
import json
from pathlib import Path
import tempfile
import unittest

from donchian_example.engine import create_engine
from slopberg.core.config import SlopbergConfig
from slopberg.core.pit import Bar, close_cutoff
from slopberg.core.privacy import PrivacyMode
from slopberg.mcp import McpContext
from slopberg.providers import LocalCompositeProvider, save_bars_json
from slopberg.signals import EngineRegistry, SignalSide
from slopberg.web import WebApp


class TestPluginConformance(unittest.TestCase):
    def test_terminal_preserves_donchian_tie_break_across_batches(self) -> None:
        registry = EngineRegistry.discover(include_entry_points=False)
        engine_id = registry.register(create_engine()).manifest.engine_id
        symbols = [f"S{i:02d}" for i in range(26)]
        end = date(2026, 4, 30)
        days = [end - timedelta(days=i) for i in range(36, 0, -1)]
        prior = [Bar(d, 100, 101, 99, 100, 1000, close_cutoff(d)) for d in days if d.weekday() < 5]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            trades = ["trade_date,symbol,action,quantity,price"]
            for symbol in symbols:
                # Same severity for both breakdowns. The steeper decline wins the tie.
                price = {"S00": 95, "S25": 90}.get(symbol, 100)
                final = Bar(end, price, price, price, price, 1000, close_cutoff(end))
                save_bars_json(root / "prices" / f"{symbol}.json", [*prior, final])
                trades.append(f"{end},{symbol},buy,1,{price}")
            (root / "trades.csv").write_text("\n".join(trades), encoding="utf-8")
            ctx = McpContext.build(
                config=SlopbergConfig(privacy_mode=PrivacyMode.ANALYTICS),
                provider=LocalCompositeProvider(data_dir=root),
                registry=registry,
            )
            board = ctx.runner.run_board(symbols=symbols, as_of=end, primary_engine_id=engine_id)
            status, _, raw = WebApp(ctx).dispatch("GET", f"/api/terminal/portfolio?engine_id={engine_id}&as_of={end}")

        self.assertEqual(status, 200)
        review = json.loads(raw)["risk_review"]["evaluations"]
        self.assertEqual([row["symbol"] for row in review[:2]], ["S25", "S00"])
        self.assertEqual(
            [row["evaluation_id"] for row in review],
            [ev.evaluation_id for ev in board.primary if ev.side is SignalSide.TRIM],
        )
