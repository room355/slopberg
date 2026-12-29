"""Server-side privacy tier enforcement, asset classification, and cache isolation tests."""

from __future__ import annotations

from datetime import date
import unittest

from slopberg.core.instruments import AssetClass
from slopberg.core.pit import close_cutoff
from slopberg.core.privacy import PrivacyMode
from slopberg.providers.base import DatasetStatus
from slopberg.providers.demo import DemoProvider
from slopberg.signals.contracts import (
    ActionTier,
    Coverage,
    EngineManifest,
    SignalContext,
    SignalEvaluation,
    SignalSide,
)
from slopberg.signals.registry import EngineRegistry
from slopberg.signals.runner import SignalRunner


class PositionSpyEngine:
    """Test engine recording whether private position fields were visible."""

    manifest = EngineManifest(
        engine_id="position-spy-v1",
        version="1.0.0",
        name="Position Spy",
        sides=(SignalSide.TRIM,),
        min_bars=1,
    )

    def evaluate(self, ctx: SignalContext) -> tuple[SignalEvaluation, ...]:
        if ctx.position is None:
            status = "no_position"
            summary = "none"
        elif ctx.position.market_value is None:
            status = "analytics_only"
            summary = f"weight={ctx.position.weight:.4f}"
        else:
            status = "personal_full"
            summary = f"mv={ctx.position.market_value:.2f}"
        return (
            SignalEvaluation(
                engine_id=self.manifest.engine_id,
                engine_version=self.manifest.version,
                symbol=ctx.symbol,
                side=SignalSide.TRIM,
                as_of=ctx.as_of,
                cutoff_instant=ctx.cutoff_instant,
                status=status,
                coverage=Coverage.COMPLETE,
                severity_rank=10,
                action_tier=ActionTier.QUIET,
                label=status,
                summary=summary,
            ),
        )


class PrivacyAndClassificationTests(unittest.TestCase):
    def test_privacy_tiers_redact_portfolio_correctly(self) -> None:
        provider = DemoProvider()
        day = provider.latest_session()
        cutoff = close_cutoff(day)

        research = provider.get_portfolio_snapshot(as_of=day, cutoff_instant=cutoff, privacy_mode=PrivacyMode.RESEARCH)
        self.assertIsNone(research)
        r_status = provider.get_data_status(privacy_mode=PrivacyMode.RESEARCH)
        port_health = next(ds for ds in r_status.datasets if ds.dataset == "portfolio")
        self.assertEqual(port_health.status, DatasetStatus.PERMISSION_DENIED)
        self.assertEqual(port_health.reason_code, "REDACTED_BY_PRIVACY_MODE")

        analytics = provider.get_portfolio_snapshot(as_of=day, cutoff_instant=cutoff, privacy_mode=PrivacyMode.ANALYTICS)
        self.assertIsNotNone(analytics)
        assert analytics is not None
        self.assertIsNone(analytics.total_value)
        self.assertIsNone(analytics.total_cost_basis)
        self.assertIsNone(analytics.unrealized_pnl)
        for pos in analytics.positions:
            self.assertGreater(pos.weight, 0.0)
            self.assertIsNone(pos.quantity)
            self.assertIsNone(pos.market_value)
            self.assertIsNone(pos.cost_basis)

        personal = provider.get_portfolio_snapshot(as_of=day, cutoff_instant=cutoff, privacy_mode=PrivacyMode.PERSONAL)
        self.assertIsNotNone(personal)
        assert personal is not None
        self.assertIsNotNone(personal.total_value)
        self.assertGreater(personal.total_value or 0.0, 0.0)
        self.assertTrue(all(pos.market_value is not None and pos.cost_basis is not None for pos in personal.positions))

    def test_multi_asset_classification_distinguishes_slv_tlt_sgov(self) -> None:
        provider = DemoProvider()
        day = provider.latest_session()
        snap = provider.get_portfolio_snapshot(as_of=day, cutoff_instant=close_cutoff(day), privacy_mode=PrivacyMode.ANALYTICS)
        assert snap is not None
        by_sym = {pos.symbol: pos.asset_class for pos in snap.positions}
        self.assertEqual(by_sym["SLV"], AssetClass.COMMODITY_ETF.value)
        self.assertEqual(by_sym["TLT"], AssetClass.BOND_ETF.value)
        self.assertEqual(by_sym["SGOV"], AssetClass.CASH_EQUIVALENT.value)
        self.assertEqual(by_sym["SPY"], AssetClass.EQUITY_ETF.value)
        self.assertEqual(by_sym["MSFT"], AssetClass.EQUITY.value)

        weights = snap.asset_class_weight_map
        self.assertIn("commodity_etf", weights)
        self.assertIn("bond_etf", weights)
        self.assertIn("cash_equivalent", weights)
        self.assertAlmostEqual(sum(weights.values()), 1.0, places=4)

    def test_evaluation_cache_is_isolated_across_privacy_tiers(self) -> None:
        provider = DemoProvider()
        registry = EngineRegistry()
        spy = PositionSpyEngine()
        registry.register(spy)
        runner = SignalRunner(provider, registry)
        day = provider.latest_session()

        # Run PERSONAL first to warm the cache, then ANALYTICS and RESEARCH on the exact same session.
        ev_personal = runner.evaluate_symbol(spy, "MSFT", as_of=day, privacy_mode=PrivacyMode.PERSONAL)[0]
        ev_analytics = runner.evaluate_symbol(spy, "MSFT", as_of=day, privacy_mode=PrivacyMode.ANALYTICS)[0]
        ev_research = runner.evaluate_symbol(spy, "MSFT", as_of=day, privacy_mode=PrivacyMode.RESEARCH)[0]

        self.assertEqual(ev_personal.status, "personal_full")
        self.assertEqual(ev_analytics.status, "analytics_only")
        self.assertEqual(ev_research.status, "no_position")
        self.assertEqual(len({ev_personal.evaluation_id, ev_analytics.evaluation_id, ev_research.evaluation_id}), 3)


if __name__ == "__main__":
    unittest.main()
