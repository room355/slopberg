#!/usr/bin/env python3
"""Executable Point-in-Time (PIT) & Plugin Conformance walkthrough for Slopberg.

Run from the repository root with zero external dependencies:
    PYTHONPATH=src:examples/custom_signal_plugin/src python examples/pit_verification.py
"""

from __future__ import annotations

from slopberg.providers.demo import DemoProvider
from slopberg.sdk import (
    format_replay_markdown,
    format_verification_markdown,
    replay_engine,
    verify_engine,
)
from slopberg.signals import (
    ActionTier,
    Coverage,
    EngineManifest,
    SignalContext,
    SignalEvaluation,
    SignalSide,
)
from slopberg.signals.builtins import MovingAverageTrendEngine, ValueMomentumEngine


class _StatefulLeakyExampleEngine:
    """Deliberately flawed engine that mutates internal state across calls (caught by `verify_engine`)."""

    manifest = EngineManifest(
        engine_id="leaky-demo-v1",
        version="0.1.0",
        name="Deliberately Stateful Engine",
        sides=(SignalSide.BUY,),
        min_bars=5,
    )

    def __init__(self) -> None:
        self._calls = 0

    def evaluate(self, ctx: SignalContext) -> tuple[SignalEvaluation, ...]:
        self._calls += 1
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
                severity_rank=min(100, self._calls % 100),
                action_tier=ActionTier.QUIET,
                label=f"Call #{self._calls}",
                summary="Demonstrates non-determinism caused by mutable engine state.",
            ),
        )


def main() -> int:
    provider = DemoProvider()
    engines = [ValueMomentumEngine(), MovingAverageTrendEngine()]
    try:
        from donchian_example.engine import DonchianBreakoutEngine

        engines.append(DonchianBreakoutEngine())
    except ImportError:
        pass

    print("=== 1. Automated Conformance & PIT Prefix-Invariance Verification ===\n")
    for eng in engines:
        report = verify_engine(provider, eng, sample_sessions=6)
        print(format_verification_markdown(report))
        print()
        if not report.passed:
            return 1

    print("=== 2. Detecting a Deliberately Non-Deterministic Engine ===\n")
    bad_report = verify_engine(provider, _StatefulLeakyExampleEngine(), symbols=("AAPL",), sample_sessions=4)
    print(format_verification_markdown(bad_report))
    print()
    by_name = {c.name: c for c in bad_report.checks}
    if bad_report.passed or by_name["determinism"].passed:
        raise RuntimeError("Expected stateful demo engine to fail determinism check")

    print("=== 3. Causal Forward-Outcome Replay (AAPL, MSFT, SPY) ===\n")
    summary = replay_engine(
        provider,
        ValueMomentumEngine(),
        symbols=("AAPL", "MSFT", "SPY"),
        start="2026-06-01",
        side=SignalSide.BUY,
        horizons=(5, 10, 20),
    )
    print(format_replay_markdown(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
