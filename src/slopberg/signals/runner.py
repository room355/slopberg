"""Host-side signal runner with strict PIT filtering, privacy isolation, caching, and shadow comparison."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
from hashlib import sha256
import json
from typing import Any, Iterable, Mapping

from slopberg.core.config import SlopbergConfig
from slopberg.core.instruments import normalize_symbol
from slopberg.core.pit import (
    Bar,
    FundamentalSnapshot,
    MacroPoint,
    PortfolioSnapshot,
    PositionSnapshot,
    ValuationSnapshot,
    close_cutoff,
    filter_causal_bars,
    is_visible,
    parse_instant,
    parse_iso_date,
)
from slopberg.core.privacy import PrivacyMode, parse_privacy_mode
from slopberg.providers.base import DataProvider

from .contracts import (
    ActionTier,
    Coverage,
    EngineManifest,
    SignalContext,
    SignalEngine,
    SignalEvaluation,
    SignalSide,
    compute_evaluation_id,
    freeze_settings_items,
    hash_settings,
)
from .registry import EngineRegistry

_TIER_ORDER: dict[str, int] = {
    ActionTier.ACTIONABLE: 0,
    ActionTier.WATCH: 1,
    ActionTier.QUIET: 2,
}

_COVERAGE_ORDER: dict[str, int] = {
    Coverage.COMPLETE: 0,
    Coverage.PARTIAL: 1,
    Coverage.UNAVAILABLE: 2,
    Coverage.INAPPLICABLE: 3,
}


def evaluation_sort_key(
    *,
    action_tier: str,
    has_blocking_veto: bool,
    coverage: str,
    severity_rank: int,
    tie_break: float,
    symbol: str,
    side: str,
    driver_id: str,
) -> tuple[int, bool, int, int, float, str, str, str]:
    """Shared ordering for engine evaluations and merged, serialized scan batches."""
    return (
        _TIER_ORDER.get(action_tier, len(_TIER_ORDER)),
        action_tier == ActionTier.ACTIONABLE and has_blocking_veto,
        _COVERAGE_ORDER.get(coverage, len(_COVERAGE_ORDER)),
        -severity_rank,
        -tie_break,
        symbol,
        side,
        driver_id,
    )


def rank_evaluations(evaluations: Iterable[SignalEvaluation]) -> tuple[SignalEvaluation, ...]:
    """Strategy-agnostic ranking: unvetoed actionable > veto-blocked actionable > watch > quiet."""
    return tuple(
        sorted(
            evaluations,
            key=lambda ev: evaluation_sort_key(
                action_tier=ev.action_tier,
                has_blocking_veto=ev.has_blocking_veto,
                coverage=ev.coverage,
                severity_rank=ev.severity_rank,
                tie_break=ev.tie_break,
                symbol=ev.symbol,
                side=ev.side.value,
                driver_id=ev.driver_id,
            ),
        )
    )


def _context_fingerprint(ctx: SignalContext) -> str:
    """Fingerprint the complete canonical, PIT-filtered, privacy-redacted SignalContext."""
    payload = {
        "instrument": {
            "symbol": ctx.instrument.symbol,
            "asset_class": ctx.instrument.asset_class.value,
            "sector": ctx.instrument.sector,
            "cycle_bucket": ctx.instrument.cycle_bucket.value,
            "exchange": ctx.instrument.exchange,
            "currency": ctx.instrument.currency,
            "metadata": list(ctx.instrument.metadata),
        },
        "as_of": ctx.as_of.isoformat(),
        "cutoff_instant": ctx.cutoff_instant.isoformat(),
        "privacy_mode": ctx.privacy_mode.value,
        "interval": ctx.interval,
        "bars": [
            (
                b.date.isoformat(),
                b.open,
                b.high,
                b.low,
                b.close,
                b.volume,
                b.close_at.isoformat(),
                b.effective_known_at.isoformat(),
                b.adjusted,
            )
            for b in ctx.bars
        ],
        "fundamentals": [
            (
                f.period_end.isoformat(),
                f.known_at.isoformat(),
                f.period_type,
                f.revenue,
                f.operating_income,
                f.net_income,
                f.free_cash_flow,
                f.diluted_eps,
                f.revenue_yoy_pct,
                f.eps_yoy_pct,
                f.fcf_yoy_pct,
                f.roe_pct,
                f.debt_to_equity,
                f.filing_ref,
                f.revision,
            )
            for f in ctx.fundamentals
        ],
        "valuation": None
        if ctx.valuation is None
        else (
            ctx.valuation.as_of.isoformat(),
            ctx.valuation.known_at.isoformat(),
            ctx.valuation.pe_ttm,
            ctx.valuation.pe_percentile_3y,
            ctx.valuation.pb,
            ctx.valuation.ps,
            ctx.valuation.earnings_yield_pct,
            ctx.valuation.fair_value_low,
            ctx.valuation.fair_value_base,
            ctx.valuation.fair_value_high,
            ctx.valuation.method,
        ),
        "position": None
        if ctx.position is None
        else (
            ctx.position.symbol,
            ctx.position.as_of.isoformat(),
            ctx.position.known_at.isoformat(),
            ctx.position.asset_class,
            ctx.position.weight,
            ctx.position.quantity,
            ctx.position.market_price,
            ctx.position.market_value,
            ctx.position.cost_basis,
            ctx.position.average_cost,
            ctx.position.unrealized_pnl,
            ctx.position.unrealized_pnl_pct,
        ),
        "macro": [
            (
                sid,
                [
                    (p.observation_date.isoformat(), p.known_at.isoformat(), p.value, p.unit, p.revision)
                    for p in pts
                ],
            )
            for sid, pts in ctx.macro
        ],
        "settings": list(ctx.settings),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str, allow_nan=False)
    return sha256(encoded.encode("utf-8")).hexdigest()[:24]


def _validate_plugin_results(
    raw_results: object,
    *,
    manifest: EngineManifest,
    ctx: SignalContext,
) -> tuple[SignalEvaluation, ...]:
    if not isinstance(raw_results, (tuple, list)):
        raise TypeError(
            f"{manifest.engine_id}.evaluate() must return a tuple/list of SignalEvaluation, got {type(raw_results).__name__}"
        )
    validated: list[SignalEvaluation] = []
    seen_keys: set[tuple[SignalSide, str]] = set()
    for item in raw_results:
        if not isinstance(item, SignalEvaluation):
            raise TypeError(f"{manifest.engine_id} emitted non-SignalEvaluation item: {type(item).__name__}")
        if item.engine_id != manifest.engine_id or item.engine_version != manifest.version:
            raise ValueError(
                f"Engine identity mismatch: emitted {item.engine_id}@{item.engine_version}, "
                f"expected {manifest.engine_id}@{manifest.version}"
            )
        if item.symbol != ctx.symbol:
            raise ValueError(f"Symbol mismatch: emitted {item.symbol!r}, expected {ctx.symbol!r}")
        if item.as_of != ctx.as_of or item.cutoff_instant != ctx.cutoff_instant:
            raise ValueError(
                f"Timestamp mismatch: emitted ({item.as_of}, {item.cutoff_instant}), "
                f"expected ({ctx.as_of}, {ctx.cutoff_instant})"
            )
        if item.side not in manifest.sides:
            raise ValueError(f"Undeclared side {item.side.value!r} for engine {manifest.engine_id!r}")
        for ev_item in item.evidence:
            if ev_item.observed_on is not None and ev_item.observed_on > ctx.as_of:
                raise ValueError(
                    f"Future evidence observed_on {ev_item.observed_on} exceeds evaluation session {ctx.as_of}"
                )
            if ev_item.known_at is not None and ev_item.known_at > ctx.cutoff_instant:
                raise ValueError(
                    f"Future evidence known_at {ev_item.known_at} exceeds cutoff {ctx.cutoff_instant}"
                )
        dedup_key = (item.side, item.driver_id)
        if dedup_key in seen_keys:
            raise ValueError(f"Duplicate (side, driver_id) emitted: {dedup_key}")
        seen_keys.add(dedup_key)
        validated.append(item)
    return tuple(validated)


@dataclass(frozen=True)
class SignalRunResult:
    as_of: date
    cutoff_instant: datetime
    privacy_mode: PrivacyMode
    primary_engine_id: str
    compare_engine_ids: tuple[str, ...]
    primary: tuple[SignalEvaluation, ...]
    comparisons: tuple[tuple[str, tuple[SignalEvaluation, ...]], ...]

    @property
    def comparisons_map(self) -> dict[str, tuple[SignalEvaluation, ...]]:
        return dict(self.comparisons)

    def actionable_notifications(self) -> tuple[SignalEvaluation, ...]:
        """Only the primary engine may emit actionable notifications; shadow engines never notify."""
        return tuple(ev for ev in self.primary if ev.is_actionable and not ev.has_blocking_veto)

    def to_dict(self) -> dict[str, Any]:
        return {
            "as_of": self.as_of.isoformat(),
            "cutoff_instant": self.cutoff_instant.isoformat(),
            "privacy_mode": self.privacy_mode.value,
            "primary_engine_id": self.primary_engine_id,
            "compare_engine_ids": list(self.compare_engine_ids),
            "primary": [ev.to_dict() for ev in self.primary],
            "comparisons": {eid: [ev.to_dict() for ev in rows] for eid, rows in self.comparisons},
        }


class SignalRunner:
    """Evaluates symbols across primary and shadow comparison engines with strict host guards."""

    def __init__(
        self,
        provider: DataProvider,
        registry: EngineRegistry,
        *,
        config: SlopbergConfig | None = None,
        macro_series_ids: tuple[str, ...] = ("DGS10", "UNRATE"),
    ) -> None:
        self._provider = provider
        self._registry = registry
        self._config = config or SlopbergConfig()
        self._macro_series_ids = tuple(macro_series_ids)
        self._cache: dict[tuple[str, ...], tuple[SignalEvaluation, ...]] = {}

    def clear_cache(self) -> None:
        self._cache.clear()

    def build_context(
        self,
        symbol: str,
        *,
        as_of: date | str,
        cutoff_instant: datetime | str | None = None,
        privacy_mode: PrivacyMode | str | None = None,
        settings: Mapping[str, Any] | None = None,
        portfolio: PortfolioSnapshot | None = None,
    ) -> tuple[SignalContext, str]:
        """Build a strictly causal, fail-closed privacy-redacted SignalContext."""
        session = parse_iso_date(as_of)
        cutoff = parse_instant(cutoff_instant) if cutoff_instant is not None else close_cutoff(session)
        mode = parse_privacy_mode(privacy_mode if privacy_mode is not None else self._config.privacy_mode)
        canonical = normalize_symbol(symbol)
        instrument = self._provider.instrument_catalog().resolve(canonical, as_of=session)

        raw_bars = self._provider.get_bars(canonical, as_of=session, cutoff_instant=cutoff)
        bars = filter_causal_bars(raw_bars, as_of=session, cutoff_instant=cutoff)

        raw_funds = self._provider.get_fundamentals(canonical, as_of=session, cutoff_instant=cutoff)
        funds = tuple(
            sorted(
                (f for f in raw_funds if is_visible(f.period_end, f.known_at, as_of=session, cutoff_instant=cutoff)),
                key=lambda f: (f.period_end, f.known_at, f.revision),
            )
        )

        raw_val = self._provider.get_valuation(canonical, as_of=session, cutoff_instant=cutoff)
        valuation = (
            raw_val
            if raw_val is not None and is_visible(raw_val.as_of, raw_val.known_at, as_of=session, cutoff_instant=cutoff)
            else None
        )

        macro_pairs: list[tuple[str, tuple[MacroPoint, ...]]] = []
        for sid in self._macro_series_ids:
            pts = self._provider.get_macro_series(sid, as_of=session, cutoff_instant=cutoff)
            causal_pts = tuple(
                sorted(
                    (p for p in pts if is_visible(p.observation_date, p.known_at, as_of=session, cutoff_instant=cutoff)),
                    key=lambda p: (p.observation_date, p.known_at, p.revision),
                )
            )
            if causal_pts:
                macro_pairs.append((sid, causal_pts))

        position: PositionSnapshot | None = None
        if mode is not PrivacyMode.RESEARCH:
            snap = (
                portfolio
                if portfolio is not None
                else self._provider.get_portfolio_snapshot(as_of=session, cutoff_instant=cutoff, privacy_mode=mode)
            )
            if snap is not None and is_visible(snap.as_of, snap.known_at, as_of=session, cutoff_instant=cutoff):
                for row in snap.positions:
                    if normalize_symbol(row.symbol) == canonical and is_visible(
                        row.as_of, row.known_at, as_of=session, cutoff_instant=cutoff
                    ):
                        position = row.redact(mode)
                        break

        ctx = SignalContext(
            instrument=instrument,
            as_of=session,
            cutoff_instant=cutoff,
            privacy_mode=mode,
            bars=bars,
            fundamentals=funds,
            valuation=valuation,
            position=position,
            macro=tuple(macro_pairs),
            settings=freeze_settings_items(settings),
        )
        fingerprint = _context_fingerprint(ctx)
        return ctx, fingerprint

    def evaluate_symbol(
        self,
        engine: SignalEngine,
        symbol: str,
        *,
        as_of: date | str,
        cutoff_instant: datetime | str | None = None,
        privacy_mode: PrivacyMode | str | None = None,
        settings: Mapping[str, Any] | None = None,
        portfolio: PortfolioSnapshot | None = None,
    ) -> tuple[SignalEvaluation, ...]:
        manifest = engine.manifest
        effective_settings = {
            **manifest.default_settings_dict,
            **self._config.signals.settings_for(manifest.engine_id),
            **(dict(settings) if settings else {}),
        }
        mode = parse_privacy_mode(privacy_mode if privacy_mode is not None else self._config.privacy_mode)
        ctx, fingerprint = self.build_context(
            symbol,
            as_of=as_of,
            cutoff_instant=cutoff_instant,
            privacy_mode=mode,
            settings=effective_settings,
            portfolio=portfolio,
        )
        cfg_hash = hash_settings(ctx.settings)
        cache_key = (
            manifest.engine_id,
            manifest.version,
            cfg_hash,
            mode.value,
            ctx.symbol,
            ctx.as_of.isoformat(),
            ctx.cutoff_instant.isoformat(),
            fingerprint,
        )
        if cache_key in self._cache:
            return self._cache[cache_key]

        try:
            validated = _validate_plugin_results(engine.evaluate(ctx), manifest=manifest, ctx=ctx)
        except Exception as exc:
            fallback_side = manifest.sides[0]
            validated = (
                SignalEvaluation(
                    engine_id=manifest.engine_id,
                    engine_version=manifest.version,
                    symbol=ctx.symbol,
                    side=fallback_side,
                    driver_id="engine_error",
                    as_of=ctx.as_of,
                    cutoff_instant=ctx.cutoff_instant,
                    status="engine_error",
                    coverage=Coverage.UNAVAILABLE,
                    severity_rank=0,
                    action_tier=ActionTier.QUIET,
                    label="Engine Error",
                    summary=f"{manifest.engine_id} failed ({type(exc).__name__}): {exc}",
                ),
            )

        stamped: list[SignalEvaluation] = []
        for item in validated:
            eval_id = compute_evaluation_id(
                engine_id=item.engine_id,
                engine_version=item.engine_version,
                config_hash=cfg_hash,
                privacy_mode=mode,
                symbol=item.symbol,
                side=item.side,
                driver_id=item.driver_id,
                as_of=item.as_of,
                cutoff_instant=item.cutoff_instant,
                input_fingerprint=fingerprint,
            )
            stamped.append(replace(item, evaluation_id=eval_id))
        result = tuple(stamped)
        self._cache[cache_key] = result
        return result

    def run_board(
        self,
        *,
        symbols: Iterable[str] | None = None,
        as_of: date | str | None = None,
        cutoff_instant: datetime | str | None = None,
        privacy_mode: PrivacyMode | str | None = None,
        primary_engine_id: str | None = None,
        compare_engine_ids: Iterable[str] | None = None,
    ) -> SignalRunResult:
        session = parse_iso_date(as_of) if as_of is not None else self._provider.latest_session()
        cutoff = parse_instant(cutoff_instant) if cutoff_instant is not None else close_cutoff(session)
        mode = parse_privacy_mode(privacy_mode if privacy_mode is not None else self._config.privacy_mode)
        primary_id = primary_engine_id or self._config.signals.primary
        compare_ids = tuple(
            dict.fromkeys(
                eid
                for eid in (compare_engine_ids if compare_engine_ids is not None else self._config.signals.compare)
                if eid != primary_id
            )
        )

        # Never query private portfolio storage in RESEARCH mode, and enforce PIT visibility on snapshots.
        portfolio: PortfolioSnapshot | None = None
        if mode is not PrivacyMode.RESEARCH:
            raw_portfolio = self._provider.get_portfolio_snapshot(
                as_of=session,
                cutoff_instant=cutoff,
                privacy_mode=mode,
            )
            if raw_portfolio is not None and is_visible(
                raw_portfolio.as_of, raw_portfolio.known_at, as_of=session, cutoff_instant=cutoff
            ):
                visible_positions = tuple(
                    redacted
                    for pos in raw_portfolio.positions
                    if is_visible(pos.as_of, pos.known_at, as_of=session, cutoff_instant=cutoff)
                    and (redacted := pos.redact(mode)) is not None
                )
                portfolio = replace(raw_portfolio, positions=visible_positions).redact(mode)

        if symbols is not None:
            target_symbols = tuple(dict.fromkeys(normalize_symbol(s) for s in symbols))
        elif mode is PrivacyMode.RESEARCH:
            # In RESEARCH mode, evaluate the public instrument universe without leaking watchlist/holdings split.
            target_symbols = tuple(
                dict.fromkeys(normalize_symbol(inst.symbol) for inst in self._provider.list_instruments(as_of=session))
            )
        else:
            collected: list[str] = []
            if portfolio is not None:
                collected.extend(pos.symbol for pos in portfolio.positions)
            collected.extend(self._provider.watchlist_symbols(as_of=session))
            if not collected:
                collected.extend(inst.symbol for inst in self._provider.list_instruments(as_of=session))
            target_symbols = tuple(dict.fromkeys(normalize_symbol(s) for s in collected))

        primary_engine = self._registry.get(primary_id)
        primary_rows: list[SignalEvaluation] = []
        for sym in target_symbols:
            primary_rows.extend(
                self.evaluate_symbol(
                    primary_engine,
                    sym,
                    as_of=session,
                    cutoff_instant=cutoff,
                    privacy_mode=mode,
                    portfolio=portfolio,
                )
            )

        comparisons: list[tuple[str, tuple[SignalEvaluation, ...]]] = []
        for cid in compare_ids:
            engine = self._registry.get(cid)
            comp_rows: list[SignalEvaluation] = []
            for sym in target_symbols:
                comp_rows.extend(
                    self.evaluate_symbol(
                        engine,
                        sym,
                        as_of=session,
                        cutoff_instant=cutoff,
                        privacy_mode=mode,
                        portfolio=portfolio,
                    )
                )
            comparisons.append((cid, rank_evaluations(comp_rows)))

        return SignalRunResult(
            as_of=session,
            cutoff_instant=cutoff,
            privacy_mode=mode,
            primary_engine_id=primary_id,
            compare_engine_ids=compare_ids,
            primary=rank_evaluations(primary_rows),
            comparisons=tuple(comparisons),
        )
