"""Built-in 4-factor textbook Value + Momentum + Trend + Fundamental Guardrail engine."""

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
    SignalVeto,
)

BUY_LADDER = (
    LadderStep(rank=90, status="strong_value_buy", label="Strong Value Rebound", condition="Low valuation percentile + oversold RSI(14) + healthy fundamentals"),
    LadderStep(rank=70, status="momentum_oversold_buy", label="Oversold Momentum", condition="Oversold RSI(14) with intact long-term trend or supportive valuation"),
    LadderStep(rank=45, status="watch_setup", label="Watch Setup", condition="At least one buy factor active"),
    LadderStep(rank=10, status="quiet", label="No Buy Signal", condition="No valuation or oversold setup active"),
)

TRIM_LADDER = (
    LadderStep(rank=90, status="strong_overheated_trim", label="Overheated Trim", condition="High valuation percentile + overbought RSI(14)"),
    LadderStep(rank=72, status="trend_breakdown_trim", label="Trend Breakdown Risk", condition="Price below SMA(200) with deteriorating fundamentals"),
    LadderStep(rank=48, status="warm_watch", label="Elevated Watch", condition="Valuation stretched or RSI(14) overbought"),
    LadderStep(rank=10, status="quiet", label="Balanced", condition="No overheated or breakdown triggers"),
)


def wilder_rsi(closes: list[float], period: int = 14) -> float | None:
    """Compute standard Wilder RSI strictly from prior closes."""
    if len(closes) < period + 1:
        return None
    gains: list[float] = []
    losses: list[float] = []
    for idx in range(1, period + 1):
        delta = closes[idx] - closes[idx - 1]
        gains.append(max(delta, 0.0))
        losses.append(max(-delta, 0.0))
    avg_gain = fmean(gains)
    avg_loss = fmean(losses)
    for idx in range(period + 1, len(closes)):
        delta = closes[idx] - closes[idx - 1]
        avg_gain = (avg_gain * (period - 1) + max(delta, 0.0)) / period
        avg_loss = (avg_loss * (period - 1) + max(-delta, 0.0)) / period
    if avg_loss == 0.0:
        return 100.0 if avg_gain > 0.0 else 50.0
    rs = avg_gain / avg_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 2)


class ValueMomentumEngine:
    """Four-factor textbook signal engine demonstrating multi-factor cards and vetoes."""

    manifest = EngineManifest(
        engine_id="value-momentum-v1",
        version="1.0.0",
        name="Value & Momentum (4-Factor)",
        description="Textbook 4-factor valuation percentile, Wilder RSI(14), 200-day trend, and fundamental FCF guardrail.",
        sides=(SignalSide.BUY, SignalSide.TRIM),
        min_bars=50,
        required_inputs=("bars",),
        default_settings=(
            ("rsi_period", 14),
            ("rsi_oversold", 30.0),
            ("rsi_overbought", 70.0),
            ("valuation_low_pct", 25.0),
            ("valuation_high_pct", 75.0),
        ),
    )

    def evaluate(self, ctx: SignalContext) -> tuple[SignalEvaluation, ...]:
        if ctx.instrument.is_cash_equivalent:
            return (
                self._inapplicable(ctx, SignalSide.BUY, BUY_LADDER),
                self._inapplicable(ctx, SignalSide.TRIM, TRIM_LADDER),
            )

        rsi_period = max(2, int(ctx.setting("rsi_period", 14)))
        if len(ctx.bars) < max(self.manifest.min_bars, rsi_period + 1):
            return (
                self._unavailable(ctx, SignalSide.BUY, BUY_LADDER),
                self._unavailable(ctx, SignalSide.TRIM, TRIM_LADDER),
            )

        rsi_oversold = float(ctx.setting("rsi_oversold", 30.0))
        rsi_overbought = float(ctx.setting("rsi_overbought", 70.0))
        val_low = float(ctx.setting("valuation_low_pct", 25.0))
        val_high = float(ctx.setting("valuation_high_pct", 75.0))

        closes = [bar.close for bar in ctx.bars]
        last_close = closes[-1]
        rsi = wilder_rsi(closes, period=rsi_period)
        sma_window = min(200, len(closes))
        sma_long = fmean(closes[-sma_window:])
        above_trend = last_close >= sma_long
        vs_sma_pct = round((last_close / sma_long - 1.0) * 100.0, 2)

        val = ctx.valuation
        pe_pct = val.pe_percentile_3y if val is not None else None
        fund = ctx.latest_fundamentals

        val_is_low = pe_pct is not None and pe_pct <= val_low
        val_is_high = pe_pct is not None and pe_pct >= val_high
        rsi_is_oversold = rsi is not None and rsi <= rsi_oversold
        rsi_is_overbought = rsi is not None and rsi >= rsi_overbought

        fcf_available = fund is not None and fund.free_cash_flow is not None
        fcf_negative = fcf_available and (fund.free_cash_flow or 0.0) <= 0
        growth_contracting = (
            fund is not None
            and fund.revenue_yoy_pct is not None
            and fund.fcf_yoy_pct is not None
            and fund.revenue_yoy_pct < 0
            and fund.fcf_yoy_pct < 0
        )
        fundamental_weak = fcf_negative or growth_contracting
        health_available = fcf_available or growth_contracting

        coverage = Coverage.COMPLETE if (val is not None and health_available) else Coverage.PARTIAL

        # --- BUY evaluation ---
        buy_factors = (
            SignalFactor(
                key="valuation",
                label="Valuation Percentile",
                state=FactorState.TRIGGERED if val_is_low else (FactorState.UNAVAILABLE if pe_pct is None else FactorState.NEUTRAL),
                value=pe_pct,
                unit="%ile",
                explanation=f"3Y PE percentile <= {val_low:g}%" if val_is_low else ("No valuation snapshot" if pe_pct is None else f"3Y PE percentile at {pe_pct:.1f}%"),
            ),
            SignalFactor(
                key="momentum_rsi",
                label=f"RSI({rsi_period})",
                state=FactorState.TRIGGERED if rsi_is_oversold else FactorState.NEUTRAL,
                value=rsi,
                explanation=f"Oversold <= {rsi_oversold:g}" if rsi_is_oversold else f"Neutral momentum ({rsi})",
            ),
            SignalFactor(
                key="trend_200d",
                label=f"SMA({sma_window}) Trend",
                state=FactorState.MILD if above_trend else FactorState.NEUTRAL,
                value=vs_sma_pct,
                unit="%",
                explanation=f"Close vs SMA({sma_window}): {vs_sma_pct:+.2f}%",
            ),
            SignalFactor(
                key="fundamental_health",
                label="FCF & Growth Guardrail",
                state=FactorState.WARNING if fundamental_weak else (FactorState.UNAVAILABLE if not health_available else FactorState.NEUTRAL),
                value=fund.free_cash_flow if fcf_available else None,
                explanation=(
                    "Negative free cash flow guardrail triggered"
                    if fcf_negative
                    else (
                        "Revenue and FCF both contracting YoY"
                        if growth_contracting
                        else ("Missing free cash flow data" if not health_available else "Positive FCF & stable growth")
                    )
                ),
            ),
        )
        buy_vetoes: list[SignalVeto] = []
        if fcf_negative:
            buy_vetoes.append(
                SignalVeto(
                    code="NEGATIVE_FCF_GUARDRAIL",
                    label="Fundamental Guardrail",
                    reason="Latest reported free cash flow is non-positive; verify thesis before buying.",
                    blocks_action=True,
                )
            )
        elif growth_contracting:
            buy_vetoes.append(
                SignalVeto(
                    code="CONTRACTING_GROWTH_GUARDRAIL",
                    label="Growth Guardrail",
                    reason="Both revenue YoY and free cash flow YoY are contracting; verify thesis before buying.",
                    blocks_action=True,
                )
            )

        if val_is_low and rsi_is_oversold:
            buy_status, buy_rank, buy_tier, buy_label = "strong_value_buy", 90, ActionTier.ACTIONABLE, "Strong Value Rebound"
            buy_summary = f"Low valuation ({pe_pct:.1f}%ile) aligns with oversold RSI({rsi_period})={rsi}."
        elif rsi_is_oversold and (above_trend or val_is_low):
            buy_status, buy_rank, buy_tier, buy_label = "momentum_oversold_buy", 70, ActionTier.ACTIONABLE, "Oversold Momentum"
            buy_summary = f"Oversold RSI({rsi_period})={rsi} inside constructive regime."
        elif val_is_low or rsi_is_oversold:
            buy_status, buy_rank, buy_tier, buy_label = "watch_setup", 45, ActionTier.WATCH, "Watch Setup"
            buy_summary = "Single buy factor active; monitor for confirmation."
        else:
            buy_status, buy_rank, buy_tier, buy_label = "quiet", 10, ActionTier.QUIET, "No Buy Signal"
            buy_summary = "Valuation and momentum are neutral on the buy side."

        buy_guidance = (
            "Blocked by fundamental guardrail — review latest filing before acting."
            if buy_vetoes and buy_tier is ActionTier.ACTIONABLE
            else ("Candidate for staged entry review." if buy_tier is ActionTier.ACTIONABLE else "")
        )

        # --- TRIM evaluation ---
        trim_factors = (
            SignalFactor(
                key="valuation",
                label="Valuation Percentile",
                state=FactorState.TRIGGERED if val_is_high else (FactorState.UNAVAILABLE if pe_pct is None else FactorState.NEUTRAL),
                value=pe_pct,
                unit="%ile",
                explanation=f"3Y PE percentile >= {val_high:g}%" if val_is_high else ("No valuation snapshot" if pe_pct is None else f"3Y PE percentile at {pe_pct:.1f}%"),
            ),
            SignalFactor(
                key="momentum_rsi",
                label=f"RSI({rsi_period})",
                state=FactorState.TRIGGERED if rsi_is_overbought else FactorState.NEUTRAL,
                value=rsi,
                explanation=f"Overbought >= {rsi_overbought:g}" if rsi_is_overbought else f"Neutral momentum ({rsi})",
            ),
            SignalFactor(
                key="trend_200d",
                label=f"SMA({sma_window}) Trend",
                state=FactorState.TRIGGERED if not above_trend else FactorState.NEUTRAL,
                value=vs_sma_pct,
                unit="%",
                explanation=f"Below SMA({sma_window}) ({vs_sma_pct:+.2f}%)" if not above_trend else f"Above SMA({sma_window}) ({vs_sma_pct:+.2f}%)",
            ),
            SignalFactor(
                key="fundamental_health",
                label="FCF & Growth Guardrail",
                state=FactorState.WARNING if fundamental_weak else (FactorState.UNAVAILABLE if not health_available else FactorState.NEUTRAL),
                value=fund.free_cash_flow if fcf_available else None,
                explanation=(
                    "Deteriorating cash flow warrants risk review"
                    if fundamental_weak
                    else ("Missing free cash flow data" if not health_available else "Fundamentals healthy")
                ),
            ),
        )

        if val_is_high and rsi_is_overbought:
            trim_status, trim_rank, trim_tier, trim_label = "strong_overheated_trim", 90, ActionTier.ACTIONABLE, "Overheated Trim"
            trim_summary = f"Stretched valuation ({pe_pct:.1f}%ile) with overbought RSI({rsi_period})={rsi}."
            trim_guidance = "Consider staged profit-taking or tightening trailing stops."
        elif (not above_trend) and fundamental_weak:
            trim_status, trim_rank, trim_tier, trim_label = "trend_breakdown_trim", 72, ActionTier.ACTIONABLE, "Trend Breakdown Risk"
            trim_summary = f"Price below SMA({sma_window}) ({vs_sma_pct:+.2f}%) alongside weak free cash flow."
            trim_guidance = "Re-underwrite holding thesis and evaluate risk reduction."
        elif val_is_high or rsi_is_overbought or fundamental_weak:
            trim_status, trim_rank, trim_tier, trim_label = "warm_watch", 48, ActionTier.WATCH, "Elevated Watch"
            trim_summary = "Single trim or fundamental caution factor active."
            trim_guidance = "Monitor closely without forced action."
        else:
            trim_status, trim_rank, trim_tier, trim_label = "quiet", 10, ActionTier.QUIET, "Balanced"
            trim_summary = "Position momentum, valuation, and fundamentals are balanced."
            trim_guidance = ""

        latest_bar_day = ctx.bars[-1].date
        evidence = (
            SignalEvidence(kind="price", label="Close", value=last_close, observed_on=latest_bar_day),
            SignalEvidence(kind="indicator", label=f"RSI({rsi_period})", value=rsi, observed_on=latest_bar_day),
            SignalEvidence(kind="indicator", label=f"SMA({sma_window})", value=round(sma_long, 4), observed_on=latest_bar_day),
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
                coverage=coverage,
                severity_rank=buy_rank,
                action_tier=buy_tier,
                label=buy_label,
                summary=buy_summary,
                guidance=buy_guidance,
                factors=buy_factors,
                ladder=BUY_LADDER,
                vetoes=tuple(buy_vetoes),
                evidence=evidence,
                tie_break=-(rsi if rsi is not None else 50.0),
            ),
            SignalEvaluation(
                engine_id=self.manifest.engine_id,
                engine_version=self.manifest.version,
                symbol=ctx.symbol,
                side=SignalSide.TRIM,
                as_of=ctx.as_of,
                cutoff_instant=ctx.cutoff_instant,
                status=trim_status,
                coverage=coverage,
                severity_rank=trim_rank,
                action_tier=trim_tier,
                label=trim_label,
                summary=trim_summary,
                guidance=trim_guidance,
                factors=trim_factors,
                ladder=TRIM_LADDER,
                evidence=evidence,
                tie_break=(rsi if rsi is not None else 50.0),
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
            summary="Cash equivalents do not use equity value/momentum signals.",
            ladder=ladder,
        )

    def _unavailable(
        self, ctx: SignalContext, side: SignalSide, ladder: tuple[LadderStep, ...]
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
            summary=f"Requires at least {self.manifest.min_bars} daily bars; found {len(ctx.bars)}.",
            ladder=ladder,
        )


def create_engine() -> ValueMomentumEngine:
    return ValueMomentumEngine()
