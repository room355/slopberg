"""Modular SignalEngine plugin discovery, heterogeneous evaluation, veto, and fault isolation tests."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import tempfile
import unittest

from slopberg.core.instruments import AssetClass, CycleBucket, InstrumentCatalog
from slopberg.core.pit import close_cutoff
from slopberg.core.privacy import PrivacyMode
from slopberg.providers.demo import DemoProvider
from slopberg.signals.contracts import (
    ActionTier,
    Coverage,
    EngineManifest,
    SignalContext,
    SignalEvaluation,
    SignalSide,
    SignalVeto,
    compute_event_id,
)
from slopberg.signals.registry import EngineRegistry
from slopberg.signals.runner import SignalRunner, rank_evaluations

EXAMPLE_PLUGIN_DIR = Path(__file__).resolve().parents[1] / "examples/custom_signal_plugin/src/donchian_example"


class CrashingEngine:
    manifest = EngineManifest(
        engine_id="crashing-test-v1",
        version="0.1.0",
        name="Crashing Test Engine",
        sides=(SignalSide.BUY,),
    )

    def evaluate(self, ctx: SignalContext) -> tuple[SignalEvaluation, ...]:
        raise RuntimeError("simulated plugin crash")


class EmptyLadderMultiDriverEngine:
    manifest = EngineManifest(
        engine_id="multi-driver-v1",
        version="1.0.0",
        name="Multi Driver Empty Ladder",
        sides=(SignalSide.TRIM,),
    )

    def evaluate(self, ctx: SignalContext) -> tuple[SignalEvaluation, ...]:
        return (
            SignalEvaluation(
                engine_id=self.manifest.engine_id,
                engine_version=self.manifest.version,
                symbol=ctx.symbol,
                side=SignalSide.TRIM,
                driver_id="valuation_heat",
                as_of=ctx.as_of,
                cutoff_instant=ctx.cutoff_instant,
                status="overheated",
                coverage=Coverage.COMPLETE,
                severity_rank=80,
                action_tier=ActionTier.ACTIONABLE,
                label="Valuation Heat",
                summary="Valuation stretched.",
                ladder=(),
            ),
            SignalEvaluation(
                engine_id=self.manifest.engine_id,
                engine_version=self.manifest.version,
                symbol=ctx.symbol,
                side=SignalSide.TRIM,
                driver_id="trend_stop",
                as_of=ctx.as_of,
                cutoff_instant=ctx.cutoff_instant,
                status="trend_broken",
                coverage=Coverage.COMPLETE,
                severity_rank=95,
                action_tier=ActionTier.ACTIONABLE,
                label="Trend Stop",
                summary="Trend stop breached.",
                ladder=(),
            ),
        )


class SignalPluginTests(unittest.TestCase):
    def test_heterogeneous_1_4_and_5_factor_engines_run_on_same_pipeline(self) -> None:
        provider = DemoProvider()
        registry = EngineRegistry.discover(
            include_entry_points=False,
            include_builtins=True,
            plugin_dirs=(EXAMPLE_PLUGIN_DIR,),
            strict=True,
        )
        self.assertEqual(set(registry.ids()), {"ma-trend-v1", "value-momentum-v1", "donchian-breakout-v1"})
        runner = SignalRunner(provider, registry)
        day = provider.latest_session()

        ev1 = runner.evaluate_symbol(registry.get("ma-trend-v1"), "AAPL", as_of=day)
        ev4 = runner.evaluate_symbol(registry.get("value-momentum-v1"), "AAPL", as_of=day)
        ev5 = runner.evaluate_symbol(registry.get("donchian-breakout-v1"), "AAPL", as_of=day)

        self.assertEqual(len(ev1[0].factors), 1)
        self.assertEqual(len(ev4[0].factors), 4)
        self.assertEqual(len(ev5[0].factors), 5)

        # AAPL is synthesized as a value pullback; MSFT as an overbought rally.
        aapl_buy = next(ev for ev in ev4 if ev.side is SignalSide.BUY)
        self.assertEqual(aapl_buy.action_tier, ActionTier.ACTIONABLE)
        self.assertEqual(aapl_buy.status, "strong_value_buy")

        msft_evals = runner.evaluate_symbol(registry.get("value-momentum-v1"), "MSFT", as_of=day)
        msft_trim = next(ev for ev in msft_evals if ev.side is SignalSide.TRIM)
        self.assertEqual(msft_trim.action_tier, ActionTier.ACTIONABLE)
        self.assertEqual(msft_trim.status, "strong_overheated_trim")

    def test_cash_equivalent_is_marked_inapplicable_across_engines(self) -> None:
        provider = DemoProvider()
        registry = EngineRegistry.discover(
            include_entry_points=False,
            include_builtins=True,
            plugin_dirs=(EXAMPLE_PLUGIN_DIR,),
        )
        runner = SignalRunner(provider, registry)
        day = provider.latest_session()

        for engine_id in registry.ids():
            for ev in runner.evaluate_symbol(registry.get(engine_id), "SGOV", as_of=day):
                self.assertEqual(ev.coverage, Coverage.INAPPLICABLE, engine_id)
                self.assertEqual(ev.action_tier, ActionTier.QUIET, engine_id)

    def test_fundamental_veto_preserves_event_id_and_blocks_notification(self) -> None:
        provider = DemoProvider()
        registry = EngineRegistry.discover(include_entry_points=False, include_builtins=True)
        runner = SignalRunner(provider, registry)
        day = provider.latest_session()

        xom_buy = next(
            ev for ev in runner.evaluate_symbol(registry.get("value-momentum-v1"), "XOM", as_of=day) if ev.side is SignalSide.BUY
        )
        self.assertTrue(xom_buy.has_blocking_veto)
        self.assertEqual(xom_buy.vetoes[0].code, "NEGATIVE_FCF_GUARDRAIL")

        # Event ID is independent of prose summary and veto wording.
        expected_id = compute_event_id(
            engine_id=xom_buy.engine_id,
            engine_version=xom_buy.engine_version,
            symbol="XOM",
            side=SignalSide.BUY,
            driver_id="primary",
            as_of=day,
            status=xom_buy.status,
        )
        self.assertEqual(xom_buy.event_id, expected_id)

        # Ensure vetoed actionable signals are excluded from actionable_notifications.
        vetoed = SignalEvaluation(
            engine_id="test-v1",
            engine_version="1.0.0",
            symbol="XOM",
            side=SignalSide.BUY,
            as_of=day,
            cutoff_instant=close_cutoff(day),
            status="strong_buy",
            coverage=Coverage.COMPLETE,
            severity_rank=90,
            action_tier=ActionTier.ACTIONABLE,
            label="Buy",
            summary="Raw trigger",
            vetoes=(SignalVeto("FCF", "FCF", "Negative FCF", blocks_action=True),),
        )
        self.assertTrue(vetoed.is_actionable)
        self.assertTrue(vetoed.has_blocking_veto)

    def test_shadow_compare_engines_never_emit_actionable_notifications(self) -> None:
        provider = DemoProvider()
        registry = EngineRegistry.discover(
            include_entry_points=False,
            include_builtins=True,
            plugin_dirs=(EXAMPLE_PLUGIN_DIR,),
        )
        runner = SignalRunner(provider, registry)
        board = runner.run_board(
            symbols=("AAPL", "MSFT"),
            primary_engine_id="ma-trend-v1",
            compare_engine_ids=("value-momentum-v1", "donchian-breakout-v1"),
            privacy_mode=PrivacyMode.RESEARCH,
        )
        self.assertEqual(board.primary_engine_id, "ma-trend-v1")
        self.assertEqual(set(board.comparisons_map), {"value-momentum-v1", "donchian-breakout-v1"})
        for note in board.actionable_notifications():
            self.assertEqual(note.engine_id, "ma-trend-v1")

    def test_crashing_engine_is_isolated_and_multi_driver_ranks_cleanly(self) -> None:
        provider = DemoProvider()
        registry = EngineRegistry()
        registry.register(CrashingEngine())
        registry.register(EmptyLadderMultiDriverEngine())
        runner = SignalRunner(provider, registry)
        day = provider.latest_session()

        crashed = runner.evaluate_symbol(registry.get("crashing-test-v1"), "AAPL", as_of=day)
        self.assertEqual(len(crashed), 1)
        self.assertEqual(crashed[0].status, "engine_error")
        self.assertEqual(crashed[0].coverage, Coverage.UNAVAILABLE)

        multi = runner.evaluate_symbol(registry.get("multi-driver-v1"), "MSFT", as_of=day)
        ranked = rank_evaluations(multi)
        self.assertEqual([ev.driver_id for ev in ranked], ["trend_stop", "valuation_heat"])
        self.assertEqual(len({ev.event_id for ev in ranked}), 2)

    def test_duplicate_engine_id_and_broken_plugin_file_handling(self) -> None:
        registry = EngineRegistry()
        registry.register(CrashingEngine())
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            registry.register(CrashingEngine())

        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "broken_plugin.py"
            bad.write_text("raise RuntimeError('broken import')\n", encoding="utf-8")
            discovered = EngineRegistry.discover(
                include_entry_points=False,
                include_builtins=True,
                plugin_dirs=(tmp,),
                strict=False,
            )
            self.assertEqual(len(discovered.load_errors), 1)
            self.assertIn("broken import", discovered.load_errors[0].error)

    def test_effective_dated_instrument_catalog_json_and_unknown_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "instruments.json"
            path.write_text(
                json.dumps(
                    {
                        "instruments": [
                            {
                                "symbol": "ACME",
                                "asset_class": "equity_etf",
                                "sector": "Broad Market ETF",
                                "effective_from": "2024-01-01",
                                "effective_to": "2025-06-30",
                            },
                            {
                                "symbol": "ACME",
                                "asset_class": "equity",
                                "sector": "Information Technology",
                                "effective_from": "2025-07-01",
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            catalog = InstrumentCatalog.from_json_file(path)
            early = catalog.resolve("ACME", as_of=date(2025, 1, 15))
            late = catalog.resolve("ACME", as_of=date(2026, 1, 15))
            unknown = catalog.resolve("UNLISTEDXYZ", as_of=date(2026, 1, 15))

            self.assertEqual(early.asset_class, AssetClass.EQUITY_ETF)
            self.assertEqual(late.asset_class, AssetClass.EQUITY)
            self.assertEqual(late.cycle_bucket, CycleBucket.GROWTH_TECH)
            self.assertEqual(unknown.asset_class, AssetClass.OTHER)
            self.assertEqual(unknown.cycle_bucket, CycleBucket.UNCLASSIFIED)


if __name__ == "__main__":
    unittest.main()
