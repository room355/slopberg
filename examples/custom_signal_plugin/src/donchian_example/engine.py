"""Example 5-factor external buy/sell signal plugin for Slopberg.

Demonstrates how a developer can ship a completely custom multi-factor strategy
(Donchian channel breakout, relative volume, ATR volatility regime, trend slope,
and macro yield backdrop) without changing any Slopberg core code.
"""

from __future__ import annotations

from statistics import fmean

from slopberg.signals import (
    ActionTier,
    Coverage,
    EngineManifest,
    FactorState,
    LadderStep,
    SignalContext,
    SignalEvaluation,
    SignalEvidence,
    SignalFactor,
    SignalSide,
)

BUY_LADDER = (
    LadderStep(rank=92, status="confirmed_breakout", label="Confirmed Breakout", condition="Close exceeds 20d high on above-average volume with rising trend"),
    LadderStep(rank=68, status="channel_breakout", label="Channel Breakout", condition="Close exceeds 20d high"),
    LadderStep(rank=40, status="coiling", label="Near High Watch", condition="Within 3% of 20d channel high"),
    LadderStep(rank=10, status="quiet", label="No Breakout", condition="Inside Donchian channel"),
)

TRIM_LADDER = (
    LadderStep(rank=88, status="channel_breakdown", label="Channel Breakdown", condition="Close breaks below 20d low with rising volatility"),
    LadderStep(rank=62, status="trailing_stop_watch", label="Trailing Stop Watch", condition="Close breaks below 10d low"),
    LadderStep(rank=10, status="quiet", label="Channel Intact", condition="Above trailing Donchian floor"),
)


class DonchianBreakoutEngine:
    """Five-factor breakout & trailing channel exit engine."""

    manifest = EngineManifest(
        engine_id="donchian-breakout-v1",
        version="1.0.0",
        name="Donchian Channel Breakout (5-Factor)",
        description="External 5-factor breakout example using Donchian channels, relative volume, ATR%, slope, and 10Y yield.",
        sides=(SignalSide.BUY, SignalSide.TRIM),
        min_bars=25,
        required_inputs=("bars",),
        default_settings=(("lookback", 20), ("exit_lookback", 10), ("min_rvol", 1.0)),
    )

    def evaluate(self, ctx: SignalContext) -> tuple[SignalEvaluation, ...]:
        if ctx.instrument.is_cash_equivalent:
            return (
                self._inapplicable(ctx, SignalSide.BUY, BUY_LADDER),
                self._inapplicable(ctx, SignalSide.TRIM, TRIM_LADDER),
            )

        lookback = max(5, int(ctx.setting("lookback", 20)))
        exit_lb = max(3, int(ctx.setting("exit_lookback", 10)))
        min_rvol = float(ctx.setting("min_rvol", 1.0))
        needed = max(lookback + 2, exit_lb + 2, 15)
        if len(ctx.bars) < needed:
            return (
                self._unavailable(ctx, SignalSide.BUY, BUY_LADDER, needed),
                self._unavailable(ctx, SignalSide.TRIM, TRIM_LADDER, needed),
            )

        last = ctx.bars[-1]
        prior = ctx.bars[-lookback - 1 : -1]
        prior_exit = ctx.bars[-exit_lb - 1 : -1]

        high_20 = max(b.high for b in prior)
        low_20 = min(b.low for b in prior)
        low_10 = min(b.low for b in prior_exit)
        avg_vol = fmean(b.volume for b in prior)
        rvol = round(last.volume / avg_vol, 2) if avg_vol > 0 else None

        tr_values = [
            max(cur.high - cur.low, abs(cur.high - prev.close), abs(cur.low - prev.close))
            for prev, cur in zip(ctx.bars[-15:-1], ctx.bars[-14:])
        ]
        atr_pct = round((fmean(tr_values) / last.close) * 100.0, 2)
        slope_pct = round((last.close / ctx.bars[-lookback].close - 1.0) * 100.0, 2)

        dgs10_pts = ctx.macro_map.get("DGS10", ())
        dgs10 = dgs10_pts[-1].value if dgs10_pts else None

        breakout = last.close > high_20
        near_high = (not breakout) and last.close >= high_20 * 0.97
        breakdown_20 = last.close < low_20
        breakdown_10 = last.close < low_10
        vol_ok = rvol is not None and rvol >= min_rvol
        slope_up = slope_pct > 0

        common_macro = SignalFactor(
            key="macro_10y",
            label="10Y Yield Context",
            state=FactorState.UNAVAILABLE if dgs10 is None else (FactorState.WARNING if dgs10 >= 5.0 else FactorState.NEUTRAL),
            value=dgs10,
            unit="%",
            explanation="No DGS10 observation" if dgs10 is None else f"10Y Treasury at {dgs10:.2f}%",
        )
        atr_factor = SignalFactor(
            key="atr_pct",
            label="14d ATR%",
            state=FactorState.WARNING if atr_pct >= 3.5 else FactorState.NEUTRAL,
            value=atr_pct,
            unit="%",
            explanation=f"Average daily range {atr_pct:.2f}% of close",
        )

        buy_factors = (
            SignalFactor(
                key="donchian_high",
                label=f"{lookback}d High Break",
                state=FactorState.TRIGGERED if breakout else (FactorState.MILD if near_high else FactorState.NEUTRAL),
                value=round((last.close / high_20 - 1.0) * 100.0, 2),
                unit="%",
                explanation=f"Close {last.close:.2f} vs {lookback}d high {high_20:.2f}",
            ),
            SignalFactor(
                key="rel_volume",
                label="Relative Volume",
                state=FactorState.UNAVAILABLE if rvol is None else (FactorState.TRIGGERED if vol_ok else FactorState.NEUTRAL),
                value=rvol,
                unit="x",
                explanation="Undefined relative volume (zero trailing average)" if rvol is None else f"{rvol:.2f}x {lookback}d average volume",
            ),
            SignalFactor(
                key="trend_slope",
                label=f"{lookback}d Slope",
                state=FactorState.TRIGGERED if slope_up else FactorState.NEUTRAL,
                value=slope_pct,
                unit="%",
                explanation=f"{lookback}-session return {slope_pct:+.2f}%",
            ),
            atr_factor,
            common_macro,
        )

        if breakout and vol_ok and slope_up:
            b_status, b_rank, b_tier, b_label = "confirmed_breakout", 92, ActionTier.ACTIONABLE, "Confirmed Breakout"
            b_summary = f"Breakout above {lookback}d high ({high_20:.2f}) on {rvol:.2f}x volume."
        elif breakout:
            b_status, b_rank, b_tier, b_label = "channel_breakout", 68, ActionTier.ACTIONABLE, "Channel Breakout"
            b_summary = f"Close {last.close:.2f} cleared {lookback}d high {high_20:.2f}."
        elif near_high:
            b_status, b_rank, b_tier, b_label = "coiling", 40, ActionTier.WATCH, "Near High Watch"
            b_summary = f"Trading within 3% of {lookback}d high ({high_20:.2f})."
        else:
            b_status, b_rank, b_tier, b_label = "quiet", 10, ActionTier.QUIET, "No Breakout"
            b_summary = f"Price remains inside {lookback}d Donchian channel."

        trim_factors = (
            SignalFactor(
                key="donchian_low",
                label=f"{lookback}d Low Break",
                state=FactorState.TRIGGERED if breakdown_20 else (FactorState.MILD if breakdown_10 else FactorState.NEUTRAL),
                value=round((last.close / low_20 - 1.0) * 100.0, 2),
                unit="%",
                explanation=f"Close {last.close:.2f} vs {lookback}d low {low_20:.2f}",
            ),
            SignalFactor(
                key="rel_volume",
                label="Relative Volume",
                state=FactorState.UNAVAILABLE if rvol is None else (FactorState.TRIGGERED if (breakdown_20 and vol_ok) else FactorState.NEUTRAL),
                value=rvol,
                unit="x",
                explanation="Undefined relative volume (zero trailing average)" if rvol is None else f"{rvol:.2f}x {lookback}d average volume",
            ),
            SignalFactor(
                key="trend_slope",
                label=f"{lookback}d Slope",
                state=FactorState.TRIGGERED if not slope_up else FactorState.NEUTRAL,
                value=slope_pct,
                unit="%",
                explanation=f"{lookback}-session return {slope_pct:+.2f}%",
            ),
            atr_factor,
            common_macro,
        )

        if breakdown_20:
            t_status, t_rank, t_tier, t_label = "channel_breakdown", 88, ActionTier.ACTIONABLE, "Channel Breakdown"
            t_summary = f"Close {last.close:.2f} broke below {lookback}d channel low {low_20:.2f}."
        elif breakdown_10:
            t_status, t_rank, t_tier, t_label = "trailing_stop_watch", 62, ActionTier.WATCH, "Trailing Stop Watch"
            t_summary = f"Close {last.close:.2f} slipped under {exit_lb}d trailing low {low_10:.2f}."
        else:
            t_status, t_rank, t_tier, t_label = "quiet", 10, ActionTier.QUIET, "Channel Intact"
            t_summary = f"Holding above {exit_lb}d trailing low ({low_10:.2f})."

        coverage = Coverage.COMPLETE if (dgs10 is not None and rvol is not None) else Coverage.PARTIAL
        evidence = (
            SignalEvidence(kind="channel", label=f"Donchian {lookback}d High", value=high_20, observed_on=last.date),
            SignalEvidence(kind="channel", label=f"Donchian {lookback}d Low", value=low_20, observed_on=last.date),
        )
        return (
            SignalEvaluation(
                engine_id=self.manifest.engine_id,
                engine_version=self.manifest.version,
                symbol=ctx.symbol,
                side=SignalSide.BUY,
                as_of=ctx.as_of,
                cutoff_instant=ctx.cutoff_instant,
                status=b_status,
                coverage=coverage,
                severity_rank=b_rank,
                action_tier=b_tier,
                label=b_label,
                summary=b_summary,
                factors=buy_factors,
                ladder=BUY_LADDER,
                evidence=evidence,
                tie_break=slope_pct,
            ),
            SignalEvaluation(
                engine_id=self.manifest.engine_id,
                engine_version=self.manifest.version,
                symbol=ctx.symbol,
                side=SignalSide.TRIM,
                as_of=ctx.as_of,
                cutoff_instant=ctx.cutoff_instant,
                status=t_status,
                coverage=coverage,
                severity_rank=t_rank,
                action_tier=t_tier,
                label=t_label,
                summary=t_summary,
                factors=trim_factors,
                ladder=TRIM_LADDER,
                evidence=evidence,
                tie_break=-slope_pct,
            ),
        )

    def _inapplicable(
        self, ctx: SignalContext, side: SignalSide, ladder: tuple[LadderStep, ...]
    ) -> SignalEvaluation:
        return SignalEvaluation(
            engine_id=self.manifest.engine_id,
            engine_version=self.manifest.version,
            symbol=ctx.symbol,
            side=side,
            as_of=ctx.as_of,
            cutoff_instant=ctx.cutoff_instant,
            status="inapplicable",
            coverage=Coverage.INAPPLICABLE,
            severity_rank=0,
            action_tier=ActionTier.QUIET,
            label="Not Applicable",
            summary="Cash equivalents do not use Donchian breakout signals.",
            ladder=ladder,
        )

    def _unavailable(
        self, ctx: SignalContext, side: SignalSide, ladder: tuple[LadderStep, ...], needed: int
    ) -> SignalEvaluation:
        return SignalEvaluation(
            engine_id=self.manifest.engine_id,
            engine_version=self.manifest.version,
            symbol=ctx.symbol,
            side=side,
            as_of=ctx.as_of,
            cutoff_instant=ctx.cutoff_instant,
            status="insufficient_history",
            coverage=Coverage.UNAVAILABLE,
            severity_rank=0,
            action_tier=ActionTier.QUIET,
            label="Insufficient History",
            summary=f"Requires at least {needed} bars; found {len(ctx.bars)}.",
            ladder=ladder,
        )


def create_engine() -> DonchianBreakoutEngine:
    return DonchianBreakoutEngine()
