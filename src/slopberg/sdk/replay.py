"""Strictly causal point-in-time offline signal replay & forward-outcome verification SDK."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from statistics import fmean, median
from typing import Any, Iterable, Mapping

from slopberg.core.instruments import normalize_symbol
from slopberg.core.pit import close_cutoff, filter_causal_bars, parse_iso_date
from slopberg.core.privacy import PrivacyMode, parse_privacy_mode
from slopberg.providers.base import DataProvider
from slopberg.signals.contracts import Coverage, SignalEngine, SignalEvaluation, SignalSide
from slopberg.signals.registry import EngineRegistry
from slopberg.signals.runner import SignalRunner


@dataclass(frozen=True)
class ReplaySignalRecord:
    symbol: str
    session: date
    side: SignalSide
    status: str
    severity_rank: int
    entry_close: float
    event_id: str
    has_blocking_veto: bool
    forward_returns_pct: tuple[tuple[int, float | None], ...]
    max_adverse_pct: tuple[tuple[int, float | None], ...]

    @property
    def forward_return_map(self) -> dict[int, float | None]:
        return dict(self.forward_returns_pct)


@dataclass(frozen=True)
class HorizonStats:
    horizon_days: int
    sample_count: int
    win_rate_pct: float | None
    mean_return_pct: float | None
    median_return_pct: float | None
    median_adverse_pct: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "horizon_days": self.horizon_days,
            "sample_count": self.sample_count,
            "win_rate_pct": self.win_rate_pct,
            "mean_return_pct": self.mean_return_pct,
            "median_return_pct": self.median_return_pct,
            "median_adverse_pct": self.median_adverse_pct,
        }


@dataclass(frozen=True)
class ReplaySummary:
    engine_id: str
    engine_version: str
    side: SignalSide
    symbols: tuple[str, ...]
    sessions_checked: int
    total_signals: int
    horizons: tuple[HorizonStats, ...]
    records: tuple[ReplaySignalRecord, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "engine_id": self.engine_id,
            "engine_version": self.engine_version,
            "side": self.side.value,
            "symbols": list(self.symbols),
            "sessions_checked": self.sessions_checked,
            "total_signals": self.total_signals,
            "horizons": {str(h.horizon_days): h.to_dict() for h in self.horizons},
            "records": [
                {
                    "symbol": r.symbol,
                    "session": r.session.isoformat(),
                    "side": r.side.value,
                    "status": r.status,
                    "severity_rank": r.severity_rank,
                    "entry_close": r.entry_close,
                    "event_id": r.event_id,
                    "has_blocking_veto": r.has_blocking_veto,
                    "forward_returns_pct": {str(k): v for k, v in r.forward_returns_pct},
                }
                for r in self.records
            ],
        }


def replay_engine(
    provider: DataProvider,
    engine: SignalEngine,
    symbols: Iterable[str] | None = None,
    *,
    start: date | str | None = None,
    end: date | str | None = None,
    side: SignalSide = SignalSide.BUY,
    horizons: tuple[int, ...] = (5, 10, 20),
    privacy_mode: PrivacyMode | str = PrivacyMode.RESEARCH,
    settings: Mapping[str, Any] | None = None,
    actionable_only: bool = True,
    respect_vetoes: bool = True,
    macro_series_ids: tuple[str, ...] = ("DGS10", "UNRATE"),
) -> ReplaySummary:
    """Replay any SignalEngine causally session-by-session with zero look-ahead bias."""
    target_side = SignalSide(side)
    mode = parse_privacy_mode(privacy_mode)
    end_day = parse_iso_date(end) if end is not None else provider.latest_session()
    end_cutoff = close_cutoff(end_day)
    start_day = parse_iso_date(start) if start is not None else None
    clean_horizons = tuple(sorted({int(h) for h in horizons if int(h) > 0}))
    if not clean_horizons:
        raise ValueError("horizons must contain at least one positive trading-day integer")

    if symbols is None:
        # Derive default universe at `end_day`; per-session applicability (e.g. cash reclassifications)
        # is determined causally inside each session's SignalContext.
        normalized_symbols = tuple(
            dict.fromkeys(normalize_symbol(inst.symbol) for inst in provider.list_instruments(as_of=end_day))
        )
    else:
        normalized_symbols = tuple(dict.fromkeys(normalize_symbol(s) for s in symbols))

    registry = EngineRegistry()
    registry.register(engine, source="replay")
    runner = SignalRunner(provider, registry, macro_series_ids=macro_series_ids)

    sessions_checked = 0
    records: list[ReplaySignalRecord] = []

    for sym in normalized_symbols:
        # Defense-in-depth: strictly clamp the outcome tape to `end_day` / `end_cutoff`
        # so even a leaky provider cannot inject post-end outcomes.
        raw_full = provider.get_bars(sym, as_of=end_day, cutoff_instant=end_cutoff)
        full_bars = filter_causal_bars(raw_full, as_of=end_day, cutoff_instant=end_cutoff)
        if not full_bars:
            continue
        for idx, bar in enumerate(full_bars):
            if start_day is not None and bar.date < start_day:
                continue
            if bar.date > end_day:
                break
            sessions_checked += 1
            session_cutoff = bar.effective_known_at
            ctx, _fp = runner.build_context(
                sym,
                as_of=bar.date,
                cutoff_instant=session_cutoff,
                privacy_mode=mode,
                settings=settings,
            )
            if ctx.latest_bar is None or ctx.latest_bar.date != bar.date:
                continue
            evals = runner.evaluate_symbol(
                engine,
                sym,
                as_of=bar.date,
                cutoff_instant=session_cutoff,
                privacy_mode=mode,
                settings=settings,
            )
            matched: list[SignalEvaluation] = [
                ev
                for ev in evals
                if ev.side is target_side
                and ev.coverage in (Coverage.COMPLETE, Coverage.PARTIAL)
                and (not actionable_only or ev.is_actionable)
                and (not respect_vetoes or not ev.has_blocking_veto)
            ]
            if not matched:
                continue
            # Use the strictly session-visible bar close as entry so retroactive revisions cannot rewrite entries.
            entry = ctx.latest_bar.close
            fwd_pairs: list[tuple[int, float | None]] = []
            mae_pairs: list[tuple[int, float | None]] = []
            for h in clean_horizons:
                if idx + h >= len(full_bars):
                    fwd_pairs.append((h, None))
                    mae_pairs.append((h, None))
                    continue
                window = full_bars[idx + 1 : idx + 1 + h]
                exit_close = window[-1].close
                ret = round((exit_close / entry - 1.0) * 100.0, 4)
                if target_side is SignalSide.BUY:
                    worst_low = min(entry, *(b.low for b in window))
                    adverse = round((worst_low / entry - 1.0) * 100.0, 4)
                else:
                    # For trim signals, adverse excursion is upside missed above entry after trimming.
                    worst_high = max(entry, *(b.high for b in window))
                    adverse = round((worst_high / entry - 1.0) * 100.0, 4)
                fwd_pairs.append((h, ret))
                mae_pairs.append((h, adverse))
            for ev in matched:
                records.append(
                    ReplaySignalRecord(
                        symbol=sym,
                        session=bar.date,
                        side=ev.side,
                        status=ev.status,
                        severity_rank=ev.severity_rank,
                        entry_close=entry,
                        event_id=ev.event_id,
                        has_blocking_veto=ev.has_blocking_veto,
                        forward_returns_pct=tuple(fwd_pairs),
                        max_adverse_pct=tuple(mae_pairs),
                    )
                )

    horizon_stats: list[HorizonStats] = []
    for h in clean_horizons:
        rets = [r.forward_return_map[h] for r in records if r.forward_return_map.get(h) is not None]
        maes = [dict(r.max_adverse_pct)[h] for r in records if dict(r.max_adverse_pct).get(h) is not None]
        if not rets:
            horizon_stats.append(HorizonStats(h, 0, None, None, None, None))
            continue
        if target_side is SignalSide.BUY:
            wins = sum(1 for val in rets if val > 0)
        else:
            # Trim succeeds when price stays flat or declines after trimming.
            wins = sum(1 for val in rets if val <= 0)
        horizon_stats.append(
            HorizonStats(
                horizon_days=h,
                sample_count=len(rets),
                win_rate_pct=round(100.0 * wins / len(rets), 2),
                mean_return_pct=round(fmean(rets), 2),
                median_return_pct=round(median(rets), 2),
                median_adverse_pct=round(median(maes), 2) if maes else None,
            )
        )

    return ReplaySummary(
        engine_id=engine.manifest.engine_id,
        engine_version=engine.manifest.version,
        side=target_side,
        symbols=normalized_symbols,
        sessions_checked=sessions_checked,
        total_signals=len(records),
        horizons=tuple(horizon_stats),
        records=tuple(records),
    )


def format_replay_markdown(summary: ReplaySummary) -> str:
    lines = [
        f"Engine: `{summary.engine_id}` v{summary.engine_version} | Side: `{summary.side.value}` | "
        f"Symbols: {', '.join(summary.symbols)} | Sessions checked: {summary.sessions_checked} | "
        f"Signals: {summary.total_signals}",
        "",
        "| Horizon | Samples | Win% | Mean% | Median% | Median Adverse% |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]

    def fmt(val: float | None) -> str:
        return "—" if val is None else f"{val:+.2f}%"

    def fmt_pct(val: float | None) -> str:
        return "—" if val is None else f"{val:.2f}%"

    for h in summary.horizons:
        lines.append(
            f"| {h.horizon_days}d | {h.sample_count} | {fmt_pct(h.win_rate_pct)} | "
            f"{fmt(h.mean_return_pct)} | {fmt(h.median_return_pct)} | {fmt(h.median_adverse_pct)} |"
        )
    return "\n".join(lines)
