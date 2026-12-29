"""Built-in 1-factor textbook Moving Average Trend Crossover example signal engine."""

from __future__ import annotations

from statistics import fmean

from slopberg.signals.contracts import (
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
    LadderStep(rank=85, status="golden_cross", label="Golden Cross", condition="Fast SMA crosses above Slow SMA"),
    LadderStep(rank=45, status="uptrend", label="Uptrend", condition="Close and Fast SMA remain above Slow SMA"),
    LadderStep(rank=10, status="quiet", label="No Buy Signal", condition="Fast SMA is at or below Slow SMA"),
)

TRIM_LADDER = (
    LadderStep(rank=85, status="death_cross", label="Death Cross", condition="Fast SMA crosses below Slow SMA"),
    LadderStep(rank=50, status="downtrend", label="Downtrend", condition="Close and Fast SMA remain below Slow SMA"),
    LadderStep(rank=10, status="quiet", label="Trend Intact", condition="Fast SMA remains above Slow SMA"),
)


class MovingAverageTrendEngine:
    """Minimal 1-factor buy/sell signal engine demonstrating the SignalEngine protocol."""

    manifest = EngineManifest(
        engine_id="ma-trend-v1",
        version="1.0.0",
        name="Moving Average Trend",
        description="Single-factor SMA(fast)/SMA(slow) crossover example engine for trend following.",
        sides=(SignalSide.BUY, SignalSide.TRIM),
        min_bars=201,
        required_inputs=("bars",),
        default_settings=(("fast_window", 50), ("slow_window", 200)),
    )

    def evaluate(self, ctx: SignalContext) -> tuple[SignalEvaluation, ...]:
        if ctx.instrument.is_cash_equivalent:
            return (
                self._inapplicable(ctx, SignalSide.BUY, BUY_LADDER),
                self._inapplicable(ctx, SignalSide.TRIM, TRIM_LADDER),
            )

        fast = max(2, int(ctx.setting("fast_window", 50)))
        slow = max(fast + 1, int(ctx.setting("slow_window", 200)))
        if len(ctx.bars) < slow + 1:
            return (
                self._unavailable(ctx, SignalSide.BUY, BUY_LADDER, slow + 1),
                self._unavailable(ctx, SignalSide.TRIM, TRIM_LADDER, slow + 1),
            )

        closes = [bar.close for bar in ctx.bars]
        fast_now = fmean(closes[-fast:])
        slow_now = fmean(closes[-slow:])
        fast_prev = fmean(closes[-fast - 1 : -1])
        slow_prev = fmean(closes[-slow - 1 : -1])
        spread_pct = round((fast_now / slow_now - 1.0) * 100.0, 2)
        last_close = closes[-1]

        golden_cross = fast_prev <= slow_prev and fast_now > slow_now
        death_cross = fast_prev >= slow_prev and fast_now < slow_now
        uptrend = fast_now > slow_now and last_close > slow_now
        downtrend = fast_now < slow_now and last_close < slow_now

        buy_factor = SignalFactor(
            key="ma_spread",
            label=f"SMA({fast})/SMA({slow})",
            state=FactorState.TRIGGERED if golden_cross else (FactorState.MILD if uptrend else FactorState.NEUTRAL),
            value=spread_pct,
            unit="%",
            explanation=f"SMA({fast})={fast_now:.2f}, SMA({slow})={slow_now:.2f}",
        )
        if golden_cross:
            buy_status, buy_rank, buy_tier, buy_label = "golden_cross", 85, ActionTier.ACTIONABLE, "Golden Cross"
            buy_summary = f"SMA({fast}) crossed above SMA({slow}) ({spread_pct:+.2f}%)."
        elif uptrend:
            buy_status, buy_rank, buy_tier, buy_label = "uptrend", 45, ActionTier.WATCH, "Uptrend"
            buy_summary = f"Price holds above SMA({slow}) with positive MA spread ({spread_pct:+.2f}%)."
        else:
            buy_status, buy_rank, buy_tier, buy_label = "quiet", 10, ActionTier.QUIET, "No Buy Signal"
            if fast_now > slow_now:
                buy_summary = f"Fast SMA({fast}) is above SMA({slow}) ({spread_pct:+.2f}%), but close sits at/below SMA({slow})."
            else:
                buy_summary = f"SMA({fast}) sits at or below SMA({slow}) ({spread_pct:+.2f}%)."

        trim_factor = SignalFactor(
            key="ma_spread",
            label=f"SMA({fast})/SMA({slow})",
            state=FactorState.TRIGGERED if death_cross else (FactorState.MILD if downtrend else FactorState.NEUTRAL),
            value=spread_pct,
            unit="%",
            explanation=f"SMA({fast})={fast_now:.2f}, SMA({slow})={slow_now:.2f}",
        )
        if death_cross:
            trim_status, trim_rank, trim_tier, trim_label = "death_cross", 85, ActionTier.ACTIONABLE, "Death Cross"
            trim_summary = f"SMA({fast}) crossed below SMA({slow}) ({spread_pct:+.2f}%)."
        elif downtrend:
            trim_status, trim_rank, trim_tier, trim_label = "downtrend", 50, ActionTier.WATCH, "Downtrend"
            trim_summary = f"Price trades below SMA({slow}) ({spread_pct:+.2f}%)."
        else:
            trim_status, trim_rank, trim_tier, trim_label = "quiet", 10, ActionTier.QUIET, "Trend Intact"
            trim_summary = f"Uptrend structure remains intact ({spread_pct:+.2f}%)."

        latest_bar_day = ctx.bars[-1].date
        evidence = (
            SignalEvidence(kind="indicator", label=f"SMA({fast})", value=round(fast_now, 4), observed_on=latest_bar_day),
            SignalEvidence(kind="indicator", label=f"SMA({slow})", value=round(slow_now, 4), observed_on=latest_bar_day),
        )
        return (
            SignalEvaluation(
                engine_id=self.manifest.engine_id,
                engine_version=self.manifest.version,
                symbol=ctx.symbol,
                side=SignalSide.BUY,
                as_of=ctx.as_of,
                cutoff_instant=ctx.cutoff_instant,
                status=buy_status,
                coverage=Coverage.COMPLETE,
                severity_rank=buy_rank,
                action_tier=buy_tier,
                label=buy_label,
                summary=buy_summary,
                factors=(buy_factor,),
                ladder=BUY_LADDER,
                evidence=evidence,
                tie_break=spread_pct,
            ),
            SignalEvaluation(
                engine_id=self.manifest.engine_id,
                engine_version=self.manifest.version,
                symbol=ctx.symbol,
                side=SignalSide.TRIM,
                as_of=ctx.as_of,
                cutoff_instant=ctx.cutoff_instant,
                status=trim_status,
                coverage=Coverage.COMPLETE,
                severity_rank=trim_rank,
                action_tier=trim_tier,
                label=trim_label,
                summary=trim_summary,
                factors=(trim_factor,),
                ladder=TRIM_LADDER,
                evidence=evidence,
                tie_break=-spread_pct,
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
            summary="Cash equivalents do not use moving-average trend signals.",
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
            summary=f"Requires at least {needed} daily bars; found {len(ctx.bars)}.",
            ladder=ladder,
        )


def create_engine() -> MovingAverageTrendEngine:
    return MovingAverageTrendEngine()
