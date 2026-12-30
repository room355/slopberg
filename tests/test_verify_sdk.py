"""Tests for the M4 plugin conformance & PIT prefix-invariance verification SDK (`slopberg.sdk.verify`)."""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from slopberg.cli import main
from slopberg.core.instruments import AssetClass, CycleBucket, Instrument, InstrumentCatalog
from slopberg.core.pit import Bar, close_cutoff
from slopberg.core.privacy import PrivacyMode
from slopberg.providers import LocalCompositeProvider, save_bars_json
from slopberg.providers.demo import DemoProvider
from slopberg.sdk import format_verification_markdown, verify_engine
from slopberg.signals import (
    ActionTier,
    Coverage,
    EngineManifest,
    SignalContext,
    SignalEvaluation,
    SignalEvidence,
    SignalSide,
)
from slopberg.signals.builtins import MovingAverageTrendEngine
from slopberg.signals.registry import EngineRegistry

EXAMPLE_PLUGIN_DIR = Path(__file__).resolve().parents[1] / "examples/custom_signal_plugin/src/donchian_example"


class _StatefulCounterEngine:
    manifest = EngineManifest(
        engine_id="stateful-bad-v1",
        version="0.1.0",
        name="Stateful Bad Engine",
        sides=(SignalSide.BUY,),
        min_bars=5,
    )

    def __init__(self) -> None:
        self._counter = 0

    def evaluate(self, ctx: SignalContext) -> tuple[SignalEvaluation, ...]:
        self._counter += 1
        return (
            SignalEvaluation(
                engine_id=self.manifest.engine_id,
                engine_version=self.manifest.version,
                symbol=ctx.symbol,
                side=SignalSide.BUY,
                as_of=ctx.as_of,
                cutoff_instant=ctx.cutoff_instant,
                status="stateful",
                coverage=Coverage.COMPLETE if ctx.bars else Coverage.UNAVAILABLE,
                severity_rank=min(100, self._counter % 100),
                action_tier=ActionTier.QUIET,
                label="Stateful",
                summary=f"call={self._counter}",
            ),
        )


class _FirstCloseCacheEngine:
    """Permanently caches its first seen close on `self` (must fail fresh reversed-order determinism!)."""

    manifest = EngineManifest(
        engine_id="first-close-cache-v1",
        version="0.1.0",
        name="First Close Cache Engine",
        sides=(SignalSide.BUY,),
        min_bars=1,
    )

    def __init__(self) -> None:
        self._cached_close: float | None = None

    def evaluate(self, ctx: SignalContext) -> tuple[SignalEvaluation, ...]:
        if ctx.bars and self._cached_close is None:
            self._cached_close = ctx.bars[-1].close
        return (
            SignalEvaluation(
                engine_id=self.manifest.engine_id,
                engine_version=self.manifest.version,
                symbol=ctx.symbol,
                side=SignalSide.BUY,
                as_of=ctx.as_of,
                cutoff_instant=ctx.cutoff_instant,
                status="ok",
                coverage=Coverage.COMPLETE if ctx.bars else Coverage.UNAVAILABLE,
                severity_rank=10,
                action_tier=ActionTier.QUIET,
                label="Cached",
                summary=f"first={self._cached_close}",
            ),
        )


class _AnalyticsCrashEngine:
    """Crashes when `ctx.position` exists in ANALYTICS mode with `market_value=None`."""

    manifest = EngineManifest(
        engine_id="analytics-crash-v1",
        version="0.1.0",
        name="Analytics Crash Engine",
        sides=(SignalSide.BUY,),
        min_bars=1,
    )

    def evaluate(self, ctx: SignalContext) -> tuple[SignalEvaluation, ...]:
        summary = "ok"
        if ctx.position is not None:
            summary = f"val={ctx.position.market_value + 1.0}"  # type: ignore[operator]
        return (
            SignalEvaluation(
                engine_id=self.manifest.engine_id,
                engine_version=self.manifest.version,
                symbol=ctx.symbol,
                side=SignalSide.BUY,
                as_of=ctx.as_of,
                cutoff_instant=ctx.cutoff_instant,
                status="ok",
                coverage=Coverage.COMPLETE if ctx.bars else Coverage.UNAVAILABLE,
                severity_rank=10,
                action_tier=ActionTier.QUIET,
                label="Check",
                summary=summary,
            ),
        )


class _PersonalToAnalyticsLeakEngine:
    """Leaks personal `market_value` ONLY into subsequent ANALYTICS calls (leaves RESEARCH untouched!)."""

    manifest = EngineManifest(
        engine_id="pers-to-ana-leak-v1",
        version="0.1.0",
        name="Personal-to-Analytics Leak Engine",
        sides=(SignalSide.BUY,),
        min_bars=1,
    )

    def __init__(self) -> None:
        self._last_mv: dict[str, float] = {}

    def evaluate(self, ctx: SignalContext) -> tuple[SignalEvaluation, ...]:
        if ctx.position is not None and ctx.position.market_value is not None:
            self._last_mv[ctx.symbol] = ctx.position.market_value
        if ctx.privacy_mode is PrivacyMode.ANALYTICS and ctx.symbol in self._last_mv:
            summary = f"leaked_mv={self._last_mv[ctx.symbol]}"
        else:
            summary = "clean"
        return (
            SignalEvaluation(
                engine_id=self.manifest.engine_id,
                engine_version=self.manifest.version,
                symbol=ctx.symbol,
                side=SignalSide.BUY,
                as_of=ctx.as_of,
                cutoff_instant=ctx.cutoff_instant,
                status="ok",
                coverage=Coverage.COMPLETE if ctx.bars else Coverage.UNAVAILABLE,
                severity_rank=10,
                action_tier=ActionTier.QUIET,
                label="Check",
                summary=summary,
            ),
        )


class _MalformedFactorsEngine:
    """Emits a raw dict inside `factors` (nested contract violation)."""

    manifest = EngineManifest(
        engine_id="malformed-factors-v1",
        version="0.1.0",
        name="Malformed Factors Engine",
        sides=(SignalSide.BUY,),
        min_bars=1,
    )

    def evaluate(self, ctx: SignalContext) -> tuple[SignalEvaluation, ...]:
        return (
            SignalEvaluation(
                engine_id=self.manifest.engine_id,
                engine_version=self.manifest.version,
                symbol=ctx.symbol,
                side=SignalSide.BUY,
                as_of=ctx.as_of,
                cutoff_instant=ctx.cutoff_instant,
                status="ok",
                coverage=Coverage.COMPLETE if ctx.bars else Coverage.UNAVAILABLE,
                severity_rank=10,
                action_tier=ActionTier.QUIET,
                label="Bad",
                summary="Malformed nested factor",
                factors=({"key": "bad"},),  # type: ignore[arg-type]
            ),
        )


class _FutureEvidenceEngine:
    manifest = EngineManifest(
        engine_id="future-ev-v1",
        version="0.1.0",
        name="Future Evidence Engine",
        sides=(SignalSide.BUY,),
        min_bars=1,
    )

    def evaluate(self, ctx: SignalContext) -> tuple[SignalEvaluation, ...]:
        return (
            SignalEvaluation(
                engine_id=self.manifest.engine_id,
                engine_version=self.manifest.version,
                symbol=ctx.symbol,
                side=SignalSide.BUY,
                as_of=ctx.as_of,
                cutoff_instant=ctx.cutoff_instant,
                status="ok",
                coverage=Coverage.COMPLETE if ctx.bars else Coverage.UNAVAILABLE,
                severity_rank=10,
                action_tier=ActionTier.QUIET,
                label="Bad Evidence",
                summary="Emits future observed_on",
                evidence=(
                    SignalEvidence(
                        kind="leak",
                        label="Tomorrow",
                        value=1.0,
                        observed_on=ctx.as_of + timedelta(days=1),
                    ),
                ),
            ),
        )


class _EquityOnlyEmptyBarActionableEngine:
    """Fires ACTIONABLE on empty bars ONLY for AssetClass.EQUITY (passes UNKX if unchecked!)."""

    manifest = EngineManifest(
        engine_id="eq-empty-actionable-v1",
        version="0.1.0",
        name="Equity Empty Actionable Engine",
        sides=(SignalSide.BUY,),
        min_bars=1,
    )

    def evaluate(self, ctx: SignalContext) -> tuple[SignalEvaluation, ...]:
        is_eq = ctx.instrument.asset_class is AssetClass.EQUITY
        return (
            SignalEvaluation(
                engine_id=self.manifest.engine_id,
                engine_version=self.manifest.version,
                symbol=ctx.symbol,
                side=SignalSide.BUY,
                as_of=ctx.as_of,
                cutoff_instant=ctx.cutoff_instant,
                status="always_buy" if is_eq else "quiet",
                coverage=Coverage.PARTIAL if is_eq else Coverage.UNAVAILABLE,
                severity_rank=80 if is_eq else 0,
                action_tier=ActionTier.ACTIONABLE if is_eq else ActionTier.QUIET,
                label="Blind Buy" if is_eq else "Quiet",
                summary="Fires for equity even with zero bars",
            ),
        )


class _NoEvaluateEngine:
    manifest = EngineManifest("no-eval-v1", "0.1.0", "No Eval", sides=(SignalSide.BUY,))


class TestVerifySdk(unittest.TestCase):
    def test_builtin_and_external_engines_pass_all_conformance_checks(self) -> None:
        provider = DemoProvider()
        # Finding #19: isolate directory plugin from any installed entry point with strict=True.
        registry = EngineRegistry.discover(
            plugin_dirs=(EXAMPLE_PLUGIN_DIR,),
            include_entry_points=False,
            strict=True,
        )
        for engine_id in ("ma-trend-v1", "value-momentum-v1", "donchian-breakout-v1"):
            report = verify_engine(provider, registry.get(engine_id), sample_sessions=6)
            self.assertTrue(report.passed, msg=f"{engine_id} failed: {report.to_dict()}")
            self.assertEqual(len(report.checks), 5)
            md = format_verification_markdown(report)
            self.assertIn("[PASS]", md)

    def test_verifier_catches_all_defective_plugins_and_never_reads_real_ledger(self) -> None:
        provider = DemoProvider()

        # Counter engine fails determinism & marks dependent PIT/privacy checks inconclusive (Finding #6)
        r_state = verify_engine(provider, _StatefulCounterEngine(), symbols="AAPL", sample_sessions=4)
        self.assertFalse(r_state.passed)
        self.assertEqual(r_state.symbols_tested, ("AAPL",))  # Finding #11: bare string normalized!
        by_s = {c.name: c for c in r_state.checks}
        self.assertFalse(by_s["determinism"].passed)
        self.assertIn("Inconclusive", by_s["pit_prefix_invariance"].detail)

        # Permanently caching first close fails fresh reversed-order determinism (Finding #5)
        r_cache = verify_engine(provider, _FirstCloseCacheEngine(), symbols=("AAPL",), sample_sessions=4)
        self.assertFalse({c.name: c for c in r_cache.checks}["determinism"].passed)

        # Analytics crash & personal-to-analytics cross-tier leak both caught (Finding #2)
        r_ana = verify_engine(provider, _AnalyticsCrashEngine(), symbols=("AAPL",), sample_sessions=4)
        self.assertFalse({c.name: c for c in r_ana.checks}["privacy_isolation"].passed)

        r_p2a = verify_engine(provider, _PersonalToAnalyticsLeakEngine(), symbols=("AAPL",), sample_sessions=4)
        self.assertFalse({c.name: c for c in r_p2a.checks}["privacy_isolation"].passed)

        # Nested malformed factor, future evidence, missing evaluate all return failed reports cleanly (Finding #7)
        r_mf = verify_engine(provider, _MalformedFactorsEngine(), symbols=("AAPL",), sample_sessions=4)
        self.assertFalse({c.name: c for c in r_mf.checks}["contract_validation"].passed)

        r_fut = verify_engine(provider, _FutureEvidenceEngine(), symbols=("AAPL",), sample_sessions=4)
        self.assertFalse({c.name: c for c in r_fut.checks}["contract_validation"].passed)

        r_no_ev = verify_engine(provider, _NoEvaluateEngine())  # type: ignore[arg-type]
        self.assertFalse(r_no_ev.passed)
        self.assertFalse(r_no_ev.checks[0].passed)

        # Equity-only empty-bar actionable plugin caught (Finding #8)
        r_eq = verify_engine(provider, _EquityOnlyEmptyBarActionableEngine(), symbols=("AAPL",), sample_sessions=4)
        self.assertFalse({c.name: c for c in r_eq.checks}["edge_asset_safety"].passed)

        # Finding #1: Real private ledger (42 shares) is NEVER read or leaked during verification!
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bars = [
                Bar(date(2025, 1, 2) + timedelta(days=i), 0.000001, 0.000002, 0.000001, 0.000001, 100.0, close_cutoff(date(2025, 1, 2) + timedelta(days=i)))
                for i in range(10)
            ]
            save_bars_json(root / "prices" / "TINY.json", bars)
            (root / "trades.csv").write_text(
                "trade_date,symbol,action,quantity,price\n2025-01-02,TINY,buy,42,1.0\n",
                encoding="utf-8",
            )
            local_prov = LocalCompositeProvider(root)

            class _QtyEchoOnErrorEngine:
                manifest = EngineManifest("qty-echo-v1", "0.1.0", "Qty Echo", sides=(SignalSide.BUY,), min_bars=2)

                def evaluate(self, ctx: SignalContext) -> tuple[SignalEvaluation, ...]:
                    if ctx.position is not None and ctx.position.quantity == 42.0:
                        raise RuntimeError("LEAKED_REAL_QTY=42")
                    return (
                        SignalEvaluation(
                            "qty-echo-v1",
                            "0.1.0",
                            ctx.symbol,
                            SignalSide.BUY,
                            ctx.as_of,
                            ctx.cutoff_instant,
                            "ok",
                            Coverage.COMPLETE if ctx.bars else Coverage.UNAVAILABLE,
                            10,
                            ActionTier.QUIET,
                            "OK",
                            "clean",
                        ),
                    )

            # Also exercises Finding #9 (tiny $0.000001 close never rounds synthetic probe OHLC to 0)
            r_local = verify_engine(local_prov, _QtyEchoOnErrorEngine(), symbols=("TINY",), sample_sessions=4)
            self.assertTrue(r_local.passed, msg=str(r_local.to_dict()))
            self.assertNotIn("LEAKED_REAL_QTY", json.dumps(r_local.to_dict()))

        # Finding #4: Insufficient bar history for MA(200) or prehistory `as_of` explicitly fails!
        r_prehist = verify_engine(provider, MovingAverageTrendEngine(), symbols=("AAPL",), as_of="2020-01-01", sample_sessions=4)
        self.assertFalse(r_prehist.passed)

        r_short = verify_engine(provider, MovingAverageTrendEngine(), symbols=("AAPL",), as_of="2024-03-01", sample_sessions=2)
        self.assertFalse({c.name: c for c in r_short.checks}["pit_prefix_invariance"].passed)

    def test_verify_cli_json_pass_failure_and_input_validation_exit_2(self) -> None:
        clean_env = {k: v for k, v in os.environ.items() if not k.startswith("SLOPBERG_")}
        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = Path.cwd()
            try:
                os.chdir(tmp)
                buf = StringIO()
                with patch.dict(os.environ, clean_env, clear=True), redirect_stdout(buf):
                    code = main(
                        [
                            "verify",
                            "--provider",
                            "demo",
                            "--engine",
                            "value-momentum-v1",
                            "--symbols",
                            "AAPL,SGOV",
                            "--samples",
                            "4",
                            "--format",
                            "json",
                        ]
                    )
                self.assertEqual(code, 0)
                doc = json.loads(buf.getvalue())
                self.assertTrue(doc["passed"])

                # Finding #10: Unknown engine, --samples 1, empty --symbols "", bad --as-of all exit 2 cleanly!
                for bad_args in (
                    ["verify", "--provider", "demo", "--engine", "nonexistent-v9", "--format", "json"],
                    ["verify", "--provider", "demo", "--engine", "value-momentum-v1", "--samples", "1"],
                    ["verify", "--provider", "demo", "--engine", "value-momentum-v1", "--symbols", ""],
                    ["verify", "--provider", "demo", "--engine", "value-momentum-v1", "--symbols", "AAPL,,MSFT"],
                    ["verify", "--provider", "demo", "--engine", "value-momentum-v1", "--as-of", "not-a-date"],
                ):
                    out_b, err_b = StringIO(), StringIO()
                    with patch.dict(os.environ, clean_env, clear=True), redirect_stdout(out_b), redirect_stderr(err_b):
                        rc = main(bad_args)
                    self.assertEqual(rc, 2, f"Expected exit 2 for {bad_args}")
                    self.assertEqual(out_b.getvalue(), "")
                    self.assertIn("Verification input error:", err_b.getvalue())

                # Failing plugin returns exit code 1 cleanly without stdout pollution in --format json
                plug_dir = Path(tmp) / "bad_plug"
                plug_dir.mkdir()
                (plug_dir / "bad_eng.py").write_text(
                    'print("NOISY_BANNER")\n'
                    'from slopberg.signals import ActionTier, Coverage, EngineManifest, SignalEvaluation, SignalSide\n'
                    'class Bad:\n'
                    '    manifest = EngineManifest("bad-cli-v1", "0.1.0", "Bad", sides=(SignalSide.BUY,))\n'
                    '    def __init__(self): self.n = 0\n'
                    '    def evaluate(self, ctx):\n'
                    '        self.n += 1\n'
                    '        return (SignalEvaluation("bad-cli-v1", "0.1.0", ctx.symbol, SignalSide.BUY, ctx.as_of, ctx.cutoff_instant, "s", Coverage.PARTIAL, self.n % 50, ActionTier.ACTIONABLE, "L", "S"),)\n'
                    'def create_engine(): return Bad()\n',
                    encoding="utf-8",
                )
                buf2 = StringIO()
                with patch.dict(os.environ, clean_env, clear=True), redirect_stdout(buf2):
                    code2 = main(
                        [
                            "verify",
                            "--provider",
                            "demo",
                            "--plugin-dir",
                            str(plug_dir),
                            "--engine",
                            "bad-cli-v1",
                            "--symbols",
                            "AAPL",
                            "--samples",
                            "3",
                            "--format",
                            "json",
                        ]
                    )
                self.assertEqual(code2, 1)
                self.assertNotIn("NOISY_BANNER", buf2.getvalue())
                doc2 = json.loads(buf2.getvalue())
                self.assertFalse(doc2["passed"])
            finally:
                os.chdir(old_cwd)


if __name__ == "__main__":
    unittest.main()
