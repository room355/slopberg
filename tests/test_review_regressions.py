"""Targeted regression tests locking every security, PIT, privacy, and plugin-isolation fix."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
import sys
import tempfile
import unittest

from slopberg.core.config import load_config
from slopberg.core.instruments import AssetClass, CycleBucket, Instrument, InstrumentCatalog
from slopberg.core.pit import (
    Bar,
    FundamentalSnapshot,
    PortfolioSnapshot,
    PositionSnapshot,
    close_cutoff,
)
from slopberg.core.privacy import PrivacyMode
from slopberg.providers.demo import DemoProvider
from slopberg.sdk.replay import replay_engine
from slopberg.signals.builtins.value_momentum import ValueMomentumEngine
from slopberg.signals.contracts import (
    ActionTier,
    Coverage,
    EngineManifest,
    FactorState,
    SignalContext,
    SignalEvaluation,
    SignalEvidence,
    SignalSide,
)
from slopberg.signals.registry import EngineRegistry
from slopberg.signals.runner import SignalRunner, rank_evaluations
from test_pit_invariants import LeakyProviderWrapper


class NoPortfolioInResearchProvider:
    provider_id = "strict_research_guard"

    def __init__(self, inner: DemoProvider) -> None:
        self._inner = inner

    def instrument_catalog(self):
        return self._inner.instrument_catalog()

    def latest_session(self):
        return self._inner.latest_session()

    def list_instruments(self, *, as_of=None):
        return self._inner.list_instruments(as_of=as_of)

    def watchlist_symbols(self, *, as_of=None):
        return self._inner.watchlist_symbols(as_of=as_of)

    def get_bars(self, symbol, *, as_of, cutoff_instant, start=None):
        return self._inner.get_bars(symbol, as_of=as_of, cutoff_instant=cutoff_instant, start=start)

    def get_fundamentals(self, symbol, *, as_of, cutoff_instant):
        return self._inner.get_fundamentals(symbol, as_of=as_of, cutoff_instant=cutoff_instant)

    def get_valuation(self, symbol, *, as_of, cutoff_instant):
        return self._inner.get_valuation(symbol, as_of=as_of, cutoff_instant=cutoff_instant)

    def get_macro_series(self, series_id, *, as_of, cutoff_instant, start=None):
        return self._inner.get_macro_series(series_id, as_of=as_of, cutoff_instant=cutoff_instant, start=start)

    def get_portfolio_snapshot(self, *, as_of, cutoff_instant, privacy_mode):
        raise AssertionError("Portfolio storage must NEVER be queried in research mode")

    def get_data_status(self, *, privacy_mode):
        return self._inner.get_data_status(privacy_mode=privacy_mode)


class FuturePortfolioProvider(NoPortfolioInResearchProvider):
    def get_portfolio_snapshot(self, *, as_of, cutoff_instant, privacy_mode):
        future_day = date(2028, 1, 10)
        return PortfolioSnapshot(
            as_of=future_day,
            known_at=close_cutoff(future_day),
            currency="USD",
            positions=(
                PositionSnapshot(
                    symbol="FUTUREONLY",
                    as_of=future_day,
                    known_at=close_cutoff(future_day),
                    asset_class="equity",
                    weight=1.0,
                    quantity=10.0,
                    market_value=1000.0,
                ),
            ),
            asset_class_weights=(("equity", 1.0),),
            total_value=1000.0,
        )


class ReviewRegressionTests(unittest.TestCase):
    def test_string_plugin_dirs_and_compare_in_toml_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_dirs = Path(tmp) / "bad_dirs.toml"
            bad_dirs.write_text('[signals]\nplugin_dirs = "./plugins"\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "list of non-empty strings"):
                load_config(bad_dirs, env={})

            bad_cmp = Path(tmp) / "bad_cmp.toml"
            bad_cmp.write_text('[signals]\ncompare = "ma-trend-v1"\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "list of non-empty strings"):
                load_config(bad_cmp, env={})

    def test_string_privacy_mode_fails_closed(self) -> None:
        provider = DemoProvider()
        registry = EngineRegistry.discover(include_entry_points=False, include_builtins=True)
        runner = SignalRunner(provider, registry)
        day = provider.latest_session()

        ctx_r, _ = runner.build_context("MSFT", as_of=day, privacy_mode="research")
        self.assertIsNone(ctx_r.position)

        ctx_a, _ = runner.build_context("MSFT", as_of=day, privacy_mode="analytics")
        self.assertIsNotNone(ctx_a.position)
        assert ctx_a.position is not None
        self.assertIsNone(ctx_a.position.quantity)
        self.assertIsNone(ctx_a.position.market_value)
        self.assertIsNone(ctx_a.position.cost_basis)

        with self.assertRaisesRegex(ValueError, "Unsupported privacy_mode"):
            runner.build_context("MSFT", as_of=day, privacy_mode="unknown_tier")

    def test_research_mode_never_queries_portfolio_and_scans_full_public_universe(self) -> None:
        base = DemoProvider()
        guarded = NoPortfolioInResearchProvider(base)
        registry = EngineRegistry.discover(include_entry_points=False, include_builtins=True)
        runner = SignalRunner(guarded, registry)

        board = runner.run_board(privacy_mode="research")
        symbols_seen = {ev.symbol for ev in board.primary}
        self.assertEqual(symbols_seen, {"AAPL", "MSFT", "XOM", "SPY", "TLT", "SLV", "SGOV"})

    def test_future_portfolio_snapshot_never_contaminates_historical_board(self) -> None:
        provider = FuturePortfolioProvider(DemoProvider())
        registry = EngineRegistry.discover(include_entry_points=False, include_builtins=True)
        runner = SignalRunner(provider, registry)

        board = runner.run_board(as_of=date(2026, 6, 15), privacy_mode=PrivacyMode.ANALYTICS)
        self.assertNotIn("FUTUREONLY", {ev.symbol for ev in board.primary})

    def test_replay_blocks_leaky_provider_post_end_outcomes_and_scores_cleanly(self) -> None:
        class LeakyBarsOnlyProvider(LeakyProviderWrapper):
            def get_valuation(self, symbol, *, as_of, cutoff_instant):
                return self._inner.get_valuation(symbol, as_of=as_of, cutoff_instant=cutoff_instant)

        leaky = LeakyBarsOnlyProvider(DemoProvider())
        registry = EngineRegistry.discover(include_entry_points=False, include_builtins=True)
        engine = registry.get("value-momentum-v1")

        end_day = date(2026, 12, 29)
        summary = replay_engine(
            leaky,
            engine,
            ["AAPL"],
            start=date(2026, 12, 20),
            end=end_day,
            side=SignalSide.BUY,
            horizons=(1,),
        )
        # On the final day (end_day), horizon 1d extends beyond end_day so it MUST be None (not +435% from 2027-01-15!).
        final_records = [r for r in summary.records if r.session == end_day]
        self.assertTrue(final_records)
        self.assertIsNone(final_records[0].forward_return_map[1])
        # Every computed BUY adverse excursion must be <= 0.0 (never positive in favorable-only windows).
        for rec in summary.records:
            adv = dict(rec.max_adverse_pct).get(1)
            if adv is not None:
                self.assertLessEqual(adv, 0.0)

        # Verify actionable_only=False still excludes INAPPLICABLE (SGOV) and engine errors.
        sgov_summary = replay_engine(
            DemoProvider(),
            engine,
            ["SGOV"],
            start=date(2026, 12, 1),
            end=end_day,
            side=SignalSide.BUY,
            actionable_only=False,
        )
        self.assertEqual(sgov_summary.total_signals, 0)

    def test_cache_and_evaluation_id_invalidate_when_instrument_reclassified(self) -> None:
        provider = DemoProvider()
        registry = EngineRegistry.discover(include_entry_points=False, include_builtins=True)
        runner = SignalRunner(provider, registry)
        engine = registry.get("value-momentum-v1")
        day = provider.latest_session()

        ev_before = runner.evaluate_symbol(engine, "AAPL", as_of=day)[0]
        self.assertEqual(ev_before.coverage, Coverage.COMPLETE)

        # Reclassify AAPL as cash_equivalent in the catalog and re-evaluate WITHOUT clearing cache.
        provider.instrument_catalog().register(
            Instrument(
                symbol="AAPL",
                asset_class=AssetClass.CASH_EQUIVALENT,
                sector="Treasury / Cash Equivalent",
                cycle_bucket=CycleBucket.NON_EQUITY,
                effective_from=date(2026, 1, 1),
            )
        )
        ev_after = runner.evaluate_symbol(engine, "AAPL", as_of=day)[0]
        self.assertEqual(ev_after.coverage, Coverage.INAPPLICABLE)
        self.assertNotEqual(ev_before.evaluation_id, ev_after.evaluation_id)

    def test_unvetoed_actionable_ranks_above_vetoed_actionable(self) -> None:
        provider = DemoProvider()
        registry = EngineRegistry.discover(include_entry_points=False, include_builtins=True)
        runner = SignalRunner(provider, registry)
        board = runner.run_board(symbols=("XOM", "AAPL"), privacy_mode=PrivacyMode.RESEARCH)

        buy_rows = [ev for ev in board.primary if ev.side is SignalSide.BUY]
        self.assertEqual(buy_rows[0].symbol, "AAPL")
        self.assertFalse(buy_rows[0].has_blocking_veto)
        self.assertEqual(buy_rows[1].symbol, "XOM")
        self.assertTrue(buy_rows[1].has_blocking_veto)

    def test_invalid_plugin_outputs_are_isolated_inside_error_boundary(self) -> None:
        class BadReturnEngine:
            manifest = EngineManifest(engine_id="bad-return-v1", version="1.0.0", name="Bad", sides=(SignalSide.BUY,))

            def evaluate(self, ctx: SignalContext):
                return (None,)

        class ForgedSymbolEngine:
            manifest = EngineManifest(engine_id="forged-sym-v1", version="1.0.0", name="Forged", sides=(SignalSide.BUY,))

            def evaluate(self, ctx: SignalContext):
                return (
                    SignalEvaluation(
                        engine_id="forged-sym-v1",
                        engine_version="1.0.0",
                        symbol="OTHER",
                        side=SignalSide.BUY,
                        as_of=ctx.as_of,
                        cutoff_instant=ctx.cutoff_instant,
                        status="buy",
                        coverage=Coverage.COMPLETE,
                        severity_rank=99,
                        action_tier=ActionTier.ACTIONABLE,
                        label="Forged",
                        summary="Forged",
                    ),
                )

        provider = DemoProvider()
        registry = EngineRegistry()
        registry.register(BadReturnEngine())
        registry.register(ForgedSymbolEngine())
        runner = SignalRunner(provider, registry)
        day = provider.latest_session()

        for eid in ("bad-return-v1", "forged-sym-v1"):
            rows = runner.evaluate_symbol(registry.get(eid), "AAPL", as_of=day)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].status, "engine_error")
            self.assertEqual(rows[0].coverage, Coverage.UNAVAILABLE)
            self.assertEqual(rows[0].symbol, "AAPL")

    def test_nested_mutable_settings_are_recursively_frozen(self) -> None:
        nested = {"windows": [10, 20], "meta": {"tag": "a"}}
        ctx = SignalContext(
            instrument=Instrument("AAPL", AssetClass.EQUITY),
            as_of=date(2026, 12, 29),
            cutoff_instant=close_cutoff(date(2026, 12, 29)),
            settings=nested,
        )
        nested["windows"].append(999)
        nested["meta"]["tag"] = "mutated"
        self.assertEqual(ctx.setting("windows"), (10, 20))
        self.assertEqual(ctx.setting("meta"), (("tag", "a"),))

    def test_directory_plugin_with_dataclass_and_postponed_annotations(self) -> None:
        plugin_code = (
            "from __future__ import annotations\n"
            "from dataclasses import dataclass\n"
            "from slopberg.signals import ActionTier, Coverage, EngineManifest, SignalContext, SignalEvaluation, SignalSide\n"
            "@dataclass(frozen=True)\n"
            "class LocalDcEngine:\n"
            "    manifest: EngineManifest = EngineManifest(engine_id='local-dc-v1', version='1.0.0', name='DC', sides=(SignalSide.BUY,))\n"
            "    def evaluate(self, ctx: SignalContext) -> tuple[SignalEvaluation, ...]:\n"
            "        return (SignalEvaluation(engine_id=self.manifest.engine_id, engine_version=self.manifest.version,\n"
            "            symbol=ctx.symbol, side=SignalSide.BUY, as_of=ctx.as_of, cutoff_instant=ctx.cutoff_instant,\n"
            "            status='quiet', coverage=Coverage.COMPLETE, severity_rank=10, action_tier=ActionTier.QUIET,\n"
            "            label='Quiet', summary='ok'),)\n"
            "def create_engine():\n"
            "    return LocalDcEngine()\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "dc_plugin.py").write_text(plugin_code, encoding="utf-8")
            registry = EngineRegistry.discover(include_entry_points=False, include_builtins=False, plugin_dirs=(tmp,), strict=True)
            self.assertEqual(registry.ids(), ("local-dc-v1",))

            bad_dir = Path(tmp) / "bad"
            bad_dir.mkdir()
            (bad_dir / "fail_mod.py").write_text("raise RuntimeError('boom')\n", encoding="utf-8")
            before_mods = set(sys.modules)
            bad_reg = EngineRegistry.discover(include_entry_points=False, include_builtins=False, plugin_dirs=(bad_dir,), strict=False)
            self.assertEqual(len(bad_reg.load_errors), 1)
            self.assertFalse(any("fail_mod" in name for name in set(sys.modules) - before_mods))

    def test_value_momentum_distinguishes_missing_fcf_and_contracting_growth(self) -> None:
        provider = DemoProvider()
        day = provider.latest_session()
        cutoff = close_cutoff(day)
        bars = provider.get_bars("AAPL", as_of=day, cutoff_instant=cutoff)
        val = provider.get_valuation("AAPL", as_of=day, cutoff_instant=cutoff)
        engine = ValueMomentumEngine()

        # Case 1: fundamental filing present, but free_cash_flow is None -> PARTIAL + UNAVAILABLE factor.
        missing_fcf = FundamentalSnapshot(symbol="AAPL", period_end=date(2026, 9, 30), known_at=cutoff, free_cash_flow=None)
        ctx_missing = SignalContext(
            instrument=provider.instrument_catalog().resolve("AAPL"),
            as_of=day,
            cutoff_instant=cutoff,
            bars=bars,
            valuation=val,
            fundamentals=(missing_fcf,),
        )
        buy_missing = next(ev for ev in engine.evaluate(ctx_missing) if ev.side is SignalSide.BUY)
        self.assertEqual(buy_missing.coverage, Coverage.PARTIAL)
        health_factor = next(f for f in buy_missing.factors if f.key == "fundamental_health")
        self.assertEqual(health_factor.state, FactorState.UNAVAILABLE)

        # Case 2: positive FCF, but both revenue_yoy and fcf_yoy negative -> CONTRACTING_GROWTH_GUARDRAIL.
        contracting = FundamentalSnapshot(
            symbol="AAPL",
            period_end=date(2026, 9, 30),
            known_at=cutoff,
            free_cash_flow=1000.0,
            revenue_yoy_pct=-5.0,
            fcf_yoy_pct=-12.0,
        )
        ctx_contracting = SignalContext(
            instrument=provider.instrument_catalog().resolve("AAPL"),
            as_of=day,
            cutoff_instant=cutoff,
            bars=bars,
            valuation=val,
            fundamentals=(contracting,),
        )
        buy_contracting = next(ev for ev in engine.evaluate(ctx_contracting) if ev.side is SignalSide.BUY)
        self.assertEqual(buy_contracting.vetoes[0].code, "CONTRACTING_GROWTH_GUARDRAIL")

    def test_pre_close_demo_portfolio_snapshot_uses_visible_bar_timestamp(self) -> None:
        provider = DemoProvider()
        day = provider.latest_session()
        midday_utc = datetime(day.year, day.month, day.day, 15, 0, tzinfo=timezone.utc)
        snap = provider.get_portfolio_snapshot(as_of=day, cutoff_instant=midday_utc, privacy_mode=PrivacyMode.ANALYTICS)
        self.assertIsNotNone(snap)
        assert snap is not None
        self.assertLessEqual(snap.known_at, midday_utc)

        registry = EngineRegistry.discover(include_entry_points=False, include_builtins=True)
        runner = SignalRunner(provider, registry)
        ctx, _ = runner.build_context("MSFT", as_of=day, cutoff_instant=midday_utc, privacy_mode=PrivacyMode.ANALYTICS)
        self.assertIsNotNone(ctx.position)

    def test_contradictory_tier_coverage_and_nan_evidence_and_future_other_rejected(self) -> None:
        day = date(2026, 12, 29)
        with self.assertRaisesRegex(ValueError, "Contradictory"):
            SignalEvaluation(
                engine_id="x-v1",
                engine_version="1.0.0",
                symbol="AAPL",
                side=SignalSide.BUY,
                as_of=day,
                cutoff_instant=close_cutoff(day),
                status="buy",
                coverage=Coverage.UNAVAILABLE,
                severity_rank=90,
                action_tier=ActionTier.ACTIONABLE,
                label="Bad",
                summary="Bad",
            )

        with self.assertRaisesRegex(ValueError, "finite"):
            SignalEvidence(kind="metric", label="Bad", value=float("nan"))

        catalog = InstrumentCatalog(
            (Instrument(symbol="FUTURE", asset_class=AssetClass.OTHER, effective_from=date(2028, 1, 1)),)
        )
        self.assertEqual(catalog.list_instruments(as_of=date(2026, 12, 29)), ())


if __name__ == "__main__":
    unittest.main()
