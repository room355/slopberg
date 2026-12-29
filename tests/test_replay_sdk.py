"""Deterministic point-in-time replay SDK verification tests."""

from __future__ import annotations

from datetime import date
import unittest

from slopberg.providers.demo import DemoProvider
from slopberg.sdk.replay import format_replay_markdown, replay_engine
from slopberg.signals.contracts import SignalSide
from slopberg.signals.registry import EngineRegistry


class ReplaySdkTests(unittest.TestCase):
    def test_causal_replay_prefix_invariance_guarantees_zero_lookahead(self) -> None:
        provider = DemoProvider()
        registry = EngineRegistry.discover(include_entry_points=False, include_builtins=True)
        engine = registry.get("value-momentum-v1")

        cutoff_day = date(2026, 9, 30)
        short_run = replay_engine(
            provider,
            engine,
            ["AAPL", "MSFT"],
            start=date(2025, 6, 1),
            end=cutoff_day,
            side=SignalSide.BUY,
        )
        full_run = replay_engine(
            provider,
            engine,
            ["AAPL", "MSFT"],
            start=date(2025, 6, 1),
            end=date(2026, 12, 29),
            side=SignalSide.BUY,
        )

        # Every signal triggered on or before cutoff_day must be byte-for-byte identical
        # regardless of whether future bars after cutoff_day exist in the replay range.
        short_keys = [(r.symbol, r.session, r.status, r.severity_rank, r.event_id) for r in short_run.records]
        full_prefix_keys = [
            (r.symbol, r.session, r.status, r.severity_rank, r.event_id)
            for r in full_run.records
            if r.session <= cutoff_day
        ]
        self.assertEqual(short_keys, full_prefix_keys)

    def test_replay_markdown_and_trim_side_scoring(self) -> None:
        provider = DemoProvider()
        registry = EngineRegistry.discover(include_entry_points=False, include_builtins=True)
        engine = registry.get("value-momentum-v1")

        summary = replay_engine(
            provider,
            engine,
            ["MSFT", "AAPL"],
            start=date(2026, 1, 2),
            end=date(2026, 12, 29),
            side=SignalSide.TRIM,
            horizons=(5, 10),
        )
        self.assertGreater(summary.sessions_checked, 400)
        self.assertGreater(summary.total_signals, 0)
        md = format_replay_markdown(summary)
        self.assertIn("value-momentum-v1", md)
        self.assertIn("| 5d |", md)
        self.assertIn("| 10d |", md)


if __name__ == "__main__":
    unittest.main()
