"""Automated conformance, determinism, PIT prefix-invariance, and privacy verifier for SignalEngine plugins."""

from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import json
from typing import Any, Callable, Iterable, Mapping

from slopberg.core.config import SlopbergConfig
from slopberg.core.instruments import AssetClass, CycleBucket, Instrument, InstrumentCatalog, normalize_symbol
from slopberg.core.pit import (
    Bar,
    FundamentalSnapshot,
    MacroPoint,
    PositionSnapshot,
    ValuationSnapshot,
    close_cutoff,
    filter_causal_bars,
    is_visible,
    parse_iso_date,
)
from slopberg.core.privacy import PrivacyMode
from slopberg.providers.base import DataProvider
from slopberg.signals.contracts import (
    ActionTier,
    EngineManifest,
    LadderStep,
    SignalContext,
    SignalEngine,
    SignalEvaluation,
    SignalEvidence,
    SignalFactor,
    SignalVeto,
)
from slopberg.signals.registry import EngineRegistry
from slopberg.signals.runner import SignalRunner, _validate_plugin_results


@dataclass(frozen=True)
class VerificationCheck:
    """Result of a single conformance or PIT invariance check."""

    name: str
    passed: bool
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "passed": self.passed,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class VerificationReport:
    """Structured conformance report produced by `verify_engine()`."""

    engine_id: str
    engine_version: str
    symbols_tested: tuple[str, ...]
    sessions_sampled: tuple[date, ...]
    checks: tuple[VerificationCheck, ...]

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks)

    def to_dict(self) -> dict[str, Any]:
        return {
            "engine_id": self.engine_id,
            "engine_version": self.engine_version,
            "passed": self.passed,
            "symbols_tested": list(self.symbols_tested),
            "sessions_sampled": [d.isoformat() for d in self.sessions_sampled],
            "checks": [c.to_dict() for c in self.checks],
        }


def _safe_add_days(base_day: date, days: int) -> date | None:
    try:
        return base_day + timedelta(days=days)
    except OverflowError:
        return None


def _strict_validate_and_serialize(
    raw_results: object,
    *,
    manifest: EngineManifest,
    ctx: SignalContext,
) -> tuple[tuple[SignalEvaluation, ...], str]:
    """Validate outer and nested SignalEvaluation contracts and return canonical JSON."""
    validated = _validate_plugin_results(raw_results, manifest=manifest, ctx=ctx)
    for ev in validated:
        for factor in ev.factors:
            if not isinstance(factor, SignalFactor):
                raise TypeError(f"SignalEvaluation.factors contains non-SignalFactor: {type(factor).__name__}")
        for step in ev.ladder:
            if not isinstance(step, LadderStep):
                raise TypeError(f"SignalEvaluation.ladder contains non-LadderStep: {type(step).__name__}")
        for veto in ev.vetoes:
            if not isinstance(veto, SignalVeto):
                raise TypeError(f"SignalEvaluation.vetoes contains non-SignalVeto: {type(veto).__name__}")
        for item in ev.evidence:
            if not isinstance(item, SignalEvidence):
                raise TypeError(f"SignalEvaluation.evidence contains non-SignalEvidence: {type(item).__name__}")
    canonical = json.dumps(
        [ev.to_dict() for ev in validated],
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return validated, canonical


def _serialize_evals(evals: Iterable[SignalEvaluation]) -> str:
    return json.dumps(
        [ev.to_dict() for ev in evals],
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _strict_check_evals(evals: tuple[SignalEvaluation, ...]) -> tuple[bool, str, str]:
    """Validate nested types & JSON serializability on evaluations returned by SignalRunner."""
    for ev in evals:
        if ev.status == "engine_error":
            return False, ev.summary, ""
        for factor in ev.factors:
            if not isinstance(factor, SignalFactor):
                return False, f"non-SignalFactor in factors: {type(factor).__name__}", ""
        for step in ev.ladder:
            if not isinstance(step, LadderStep):
                return False, f"non-LadderStep in ladder: {type(step).__name__}", ""
        for veto in ev.vetoes:
            if not isinstance(veto, SignalVeto):
                return False, f"non-SignalVeto in vetoes: {type(veto).__name__}", ""
        for item in ev.evidence:
            if not isinstance(item, SignalEvidence):
                return False, f"non-SignalEvidence in evidence: {type(item).__name__}", ""
    try:
        canonical = _serialize_evals(evals)
    except (TypeError, ValueError) as exc:
        return False, f"non-JSON output ({type(exc).__name__}: {exc})", ""
    return True, "", canonical


class _PublicOnlyProvider:
    """Wrapper prohibiting any reads of private portfolios, watchlists, trades, or decisions."""

    def __init__(self, base: DataProvider) -> None:
        self._base = base
        self.provider_id = base.provider_id

    def instrument_catalog(self) -> InstrumentCatalog:
        return self._base.instrument_catalog()

    def latest_session(self) -> date:
        return self._base.latest_session()

    def list_instruments(self, *, as_of: date | None = None) -> tuple[Instrument, ...]:
        return self._base.list_instruments(as_of=as_of)

    def watchlist_symbols(self, *, as_of: date | None = None) -> tuple[str, ...]:
        return ()

    def get_bars(
        self, symbol: str, *, as_of: date, cutoff_instant: datetime, start: date | None = None
    ) -> tuple[Bar, ...]:
        return self._base.get_bars(symbol, as_of=as_of, cutoff_instant=cutoff_instant, start=start)

    def get_fundamentals(
        self, symbol: str, *, as_of: date, cutoff_instant: datetime
    ) -> tuple[FundamentalSnapshot, ...]:
        return self._base.get_fundamentals(symbol, as_of=as_of, cutoff_instant=cutoff_instant)

    def get_valuation(self, symbol: str, *, as_of: date, cutoff_instant: datetime) -> ValuationSnapshot | None:
        return self._base.get_valuation(symbol, as_of=as_of, cutoff_instant=cutoff_instant)

    def get_valuation_history(
        self, symbol: str, *, as_of: date, cutoff_instant: datetime, start: date | None = None
    ) -> tuple[ValuationSnapshot, ...]:
        return self._base.get_valuation_history(symbol, as_of=as_of, cutoff_instant=cutoff_instant, start=start)

    def list_macro_series(self) -> tuple[str, ...]:
        return self._base.list_macro_series()

    def get_macro_series(
        self, series_id: str, *, as_of: date, cutoff_instant: datetime, start: date | None = None
    ) -> tuple[MacroPoint, ...]:
        return self._base.get_macro_series(series_id, as_of=as_of, cutoff_instant=cutoff_instant, start=start)

    def get_market_risk(self, *, as_of: date, cutoff_instant: datetime) -> Any:
        return self._base.get_market_risk(as_of=as_of, cutoff_instant=cutoff_instant)

    def get_portfolio_snapshot(self, **kwargs: Any) -> None:
        return None

    def get_portfolio_history(self, **kwargs: Any) -> tuple[Any, ...]:
        return ()

    def get_transactions(self, **kwargs: Any) -> tuple[Any, ...]:
        return ()

    def list_earnings_call_symbols(self, *, as_of: date, cutoff_instant: datetime) -> tuple[str, ...]:
        return self._base.list_earnings_call_symbols(as_of=as_of, cutoff_instant=cutoff_instant)

    def get_earnings_call_turns(self, symbol: str, *, as_of: date, cutoff_instant: datetime) -> tuple[Any, ...]:
        return self._base.get_earnings_call_turns(symbol, as_of=as_of, cutoff_instant=cutoff_instant)

    def get_decisions(self, **kwargs: Any) -> tuple[Any, ...]:
        return ()

    def get_data_status(self, *, privacy_mode: PrivacyMode | str) -> Any:
        return self._base.get_data_status(privacy_mode=PrivacyMode.RESEARCH)


class _PitProbeProvider(_PublicOnlyProvider):
    """PIT probe provider supporting `truncate`, `perturb_future`, and `late_revision` modes."""

    def __init__(
        self,
        base: DataProvider,
        *,
        pivot_day: date,
        pivot_cutoff: datetime,
        mode: str,
        omit_base_valuation: bool = False,
    ) -> None:
        super().__init__(base)
        self._pivot_day = pivot_day
        self._pivot_cutoff = pivot_cutoff
        self._mode = mode  # "truncate" | "perturb_future" | "late_revision"
        self._omit_base_valuation = omit_base_valuation
        self.provider_id = f"{base.provider_id}:{mode}"

    def latest_session(self) -> date:
        return self._pivot_day

    def get_bars(
        self, symbol: str, *, as_of: date, cutoff_instant: datetime, start: date | None = None
    ) -> tuple[Bar, ...]:
        causal = filter_causal_bars(
            self._base.get_bars(symbol, as_of=self._pivot_day, cutoff_instant=self._pivot_cutoff, start=start),
            as_of=self._pivot_day,
            cutoff_instant=self._pivot_cutoff,
        )
        if self._mode == "truncate" or not causal:
            return causal

        last = causal[-1]
        base_px = max(float(last.close), 1.0)
        if self._mode == "perturb_future":
            fut_day = _safe_add_days(self._pivot_day, 7)
            if fut_day is None:
                return causal
            mutated = Bar(
                date=fut_day,
                open=round(base_px * 5.0, 4),
                high=round(base_px * 6.0, 4),
                low=round(base_px * 4.5, 4),
                close=round(base_px * 5.5, 4),
                volume=max(last.volume * 10.0, 1_000_000.0),
                close_at=close_cutoff(fut_day),
                known_at=close_cutoff(fut_day),
                adjusted=last.adjusted,
            )
            return causal + (mutated,)

        # late_revision: observation date is ON pivot_day, but known_at is AFTER pivot_cutoff!
        late_known = self._pivot_cutoff + timedelta(days=1)
        rev_bar = Bar(
            date=self._pivot_day,
            open=round(base_px * 0.25, 4),
            high=round(base_px * 0.30, 4),
            low=round(base_px * 0.20, 4),
            close=round(base_px * 0.25, 4),
            volume=max(last.volume * 5.0, 500_000.0),
            close_at=close_cutoff(self._pivot_day),
            known_at=late_known,
            adjusted=last.adjusted,
        )
        return causal + (rev_bar,)

    def get_fundamentals(
        self, symbol: str, *, as_of: date, cutoff_instant: datetime
    ) -> tuple[FundamentalSnapshot, ...]:
        base_rows = tuple(
            f
            for f in self._base.get_fundamentals(symbol, as_of=self._pivot_day, cutoff_instant=self._pivot_cutoff)
            if is_visible(f.period_end, f.known_at, as_of=self._pivot_day, cutoff_instant=self._pivot_cutoff)
        )
        if self._mode == "truncate":
            return base_rows
        if self._mode == "perturb_future":
            fut_end = _safe_add_days(self._pivot_day, 30)
            fut_filed = _safe_add_days(self._pivot_day, 45)
            if fut_end is None or fut_filed is None:
                return base_rows
            mutated = FundamentalSnapshot(
                symbol=normalize_symbol(symbol),
                period_end=fut_end,
                known_at=close_cutoff(fut_filed),
                period_type="quarterly",
                revenue=1.0,
                free_cash_flow=-999_999.0,
                revenue_yoy_pct=-95.0,
                fcf_yoy_pct=-200.0,
                filing_ref="FUTURE-SYNTH",
            )
            return base_rows + (mutated,)

        # late_revision: period_end <= pivot_day, but known_at > pivot_cutoff!
        late_fund = FundamentalSnapshot(
            symbol=normalize_symbol(symbol),
            period_end=self._pivot_day,
            known_at=self._pivot_cutoff + timedelta(days=1),
            period_type="quarterly",
            revenue=1.0,
            free_cash_flow=-999_999.0,
            revenue_yoy_pct=-99.0,
            fcf_yoy_pct=-99.0,
            filing_ref="LATE-REV-SYNTH",
            revision=99,
        )
        return base_rows + (late_fund,)

    def get_valuation(self, symbol: str, *, as_of: date, cutoff_instant: datetime) -> ValuationSnapshot | None:
        if self._omit_base_valuation:
            if self._mode == "truncate":
                return None
            if self._mode == "perturb_future":
                fut_day = _safe_add_days(self._pivot_day, 7)
                if fut_day is None:
                    return None
                return ValuationSnapshot(
                    symbol=normalize_symbol(symbol),
                    as_of=fut_day,
                    known_at=close_cutoff(fut_day),
                    pe_ttm=1.0,
                    pe_percentile_3y=0.1,
                    fair_value_low=1.0,
                    fair_value_base=2.0,
                    fair_value_high=3.0,
                    method="future_probe",
                )
            # late_revision: as_of == pivot_day, known_at > pivot_cutoff
            return ValuationSnapshot(
                symbol=normalize_symbol(symbol),
                as_of=self._pivot_day,
                known_at=self._pivot_cutoff + timedelta(days=1),
                pe_ttm=1.0,
                pe_percentile_3y=0.1,
                fair_value_low=1.0,
                fair_value_base=2.0,
                fair_value_high=3.0,
                method="late_revision_probe",
            )
        raw = self._base.get_valuation(symbol, as_of=self._pivot_day, cutoff_instant=self._pivot_cutoff)
        if raw is not None and is_visible(raw.as_of, raw.known_at, as_of=self._pivot_day, cutoff_instant=self._pivot_cutoff):
            return raw
        return None

    def get_macro_series(
        self, series_id: str, *, as_of: date, cutoff_instant: datetime, start: date | None = None
    ) -> tuple[MacroPoint, ...]:
        base_pts = tuple(
            p
            for p in self._base.get_macro_series(
                series_id, as_of=self._pivot_day, cutoff_instant=self._pivot_cutoff, start=start
            )
            if is_visible(p.observation_date, p.known_at, as_of=self._pivot_day, cutoff_instant=self._pivot_cutoff)
        )
        if self._mode == "truncate":
            return base_pts
        if self._mode == "perturb_future":
            fut_day = _safe_add_days(self._pivot_day, 7)
            if fut_day is None:
                return base_pts
            mutated = MacroPoint(
                series_id=normalize_symbol(series_id),
                observation_date=fut_day,
                known_at=close_cutoff(fut_day),
                value=99.9,
                unit="percent",
                revision=1,
            )
            return base_pts + (mutated,)

        late_pt = MacroPoint(
            series_id=normalize_symbol(series_id),
            observation_date=self._pivot_day,
            known_at=self._pivot_cutoff + timedelta(days=1),
            value=99.9,
            unit="percent",
            revision=99,
        )
        return base_pts + (late_pt,)


def _normalize_symbols_arg(symbols: Iterable[str] | str | None) -> tuple[str, ...] | None:
    if symbols is None:
        return None
    if isinstance(symbols, str):
        return (normalize_symbol(symbols),)
    items = tuple(dict.fromkeys(normalize_symbol(s) for s in symbols))
    if not items:
        raise ValueError("symbols must not be empty when explicitly provided.")
    return items


def _collect_bar_dates(
    provider: DataProvider,
    symbols: tuple[str, ...],
    *,
    end_day: date,
) -> tuple[dict[str, tuple[date, ...]], tuple[date, ...]]:
    cutoff = close_cutoff(end_day)
    per_symbol: dict[str, tuple[date, ...]] = {}
    union_dates: set[date] = set()
    for sym in symbols:
        bars = filter_causal_bars(
            provider.get_bars(sym, as_of=end_day, cutoff_instant=cutoff),
            as_of=end_day,
            cutoff_instant=cutoff,
        )
        days = tuple(b.date for b in bars)
        per_symbol[sym] = days
        union_dates.update(days)
    return per_symbol, tuple(sorted(union_dates))


def _select_sample_sessions(ordered_dates: tuple[date, ...], *, sample_sessions: int) -> tuple[date, ...]:
    if len(ordered_dates) <= sample_sessions:
        return ordered_dates
    step = (len(ordered_dates) - 1) / max(1, sample_sessions - 1)
    indices = sorted({round(i * step) for i in range(sample_sessions)})
    return tuple(ordered_dates[idx] for idx in indices)


def _select_eligible_pivot(
    per_symbol_dates: Mapping[str, tuple[date, ...]],
    ordered_dates: tuple[date, ...],
    catalog: InstrumentCatalog,
    *,
    min_bars: int,
    end_day: date,
) -> date | None:
    """Select an interior historical pivot with >= min_bars prior bars and >= 1 future bar."""
    if len(ordered_dates) < 2:
        return None
    eligible_days: list[date] = []
    for sym, days in per_symbol_dates.items():
        if catalog.resolve(sym, as_of=end_day).is_cash_equivalent:
            continue
        if len(days) > min_bars:
            # All indices from (min_bars - 1) through (len(days) - 2) have >= min_bars bars AND future bars after them.
            eligible_days.extend(days[min_bars - 1 : -1])
    if not eligible_days:
        return None
    unique = sorted(set(eligible_days))
    return unique[len(unique) // 2]


def _make_engine_clone(
    engine: SignalEngine,
    *,
    engine_factory: Callable[[], SignalEngine] | None,
) -> SignalEngine | None:
    if engine_factory is not None:
        return engine_factory()
    try:
        return copy.deepcopy(engine)
    except Exception:
        return None


def _assert_context_causal(ctx: SignalContext, *, pivot_day: date, pivot_cutoff: datetime) -> str | None:
    for b in ctx.bars:
        if not is_visible(b.date, b.effective_known_at, as_of=pivot_day, cutoff_instant=pivot_cutoff):
            return f"host leaked non-causal bar {b.date} (known_at={b.effective_known_at.isoformat()})"
    for f in ctx.fundamentals:
        if not is_visible(f.period_end, f.known_at, as_of=pivot_day, cutoff_instant=pivot_cutoff):
            return f"host leaked non-causal fundamental {f.period_end} (known_at={f.known_at.isoformat()})"
    if ctx.valuation is not None and not is_visible(
        ctx.valuation.as_of, ctx.valuation.known_at, as_of=pivot_day, cutoff_instant=pivot_cutoff
    ):
        return f"host leaked non-causal valuation {ctx.valuation.as_of} (known_at={ctx.valuation.known_at.isoformat()})"
    for sid, pts in ctx.macro:
        for p in pts:
            if not is_visible(p.observation_date, p.known_at, as_of=pivot_day, cutoff_instant=pivot_cutoff):
                return f"host leaked non-causal macro {sid}@{p.observation_date}"
    return None


def verify_engine(
    provider: DataProvider,
    engine: SignalEngine,
    symbols: Iterable[str] | str | None = None,
    *,
    sample_sessions: int = 8,
    as_of: date | str | None = None,
    settings: Mapping[str, Any] | None = None,
    macro_series_ids: tuple[str, ...] = ("DGS10", "UNRATE"),
    engine_factory: Callable[[], SignalEngine] | None = None,
) -> VerificationReport:
    """Run automated contract, determinism, PIT invariance, privacy, and edge-asset checks on any SignalEngine.

    All provider reads are strictly isolated to public market/fundamental/macro datasets; private
    portfolio ledgers are never accessed during verification. Elevated privacy tiers (`analytics`,
    `personal`) are tested exclusively with synthetic positions.
    """
    if type(sample_sessions) is not int or sample_sessions < 2:
        raise ValueError(f"sample_sessions must be an integer >= 2, got {sample_sessions!r}")

    manifest = getattr(engine, "manifest", None)
    if not isinstance(manifest, EngineManifest):
        return VerificationReport(
            engine_id="unknown",
            engine_version="0.0.0",
            symbols_tested=(),
            sessions_sampled=(),
            checks=(
                VerificationCheck(
                    name="contract_validation",
                    passed=False,
                    detail="Engine is missing a valid EngineManifest attribute.",
                ),
            ),
        )

    if not callable(getattr(engine, "evaluate", None)):
        return VerificationReport(
            engine_id=manifest.engine_id,
            engine_version=manifest.version,
            symbols_tested=(),
            sessions_sampled=(),
            checks=(
                VerificationCheck(
                    name="contract_validation",
                    passed=False,
                    detail="Engine does not implement a callable evaluate(ctx) method.",
                ),
            ),
        )

    public_provider = _PublicOnlyProvider(provider)
    end_day = parse_iso_date(as_of) if as_of is not None else public_provider.latest_session()
    normalized_symbols = _normalize_symbols_arg(symbols)
    if normalized_symbols is not None:
        target_symbols = normalized_symbols
    else:
        target_symbols = tuple(
            dict.fromkeys(inst.symbol for inst in public_provider.list_instruments(as_of=end_day))
        )
    if not target_symbols:
        raise ValueError("No instruments available in provider for verification.")

    per_symbol_dates, ordered_dates = _collect_bar_dates(public_provider, target_symbols, end_day=end_day)
    if not ordered_dates:
        return VerificationReport(
            engine_id=manifest.engine_id,
            engine_version=manifest.version,
            symbols_tested=target_symbols,
            sessions_sampled=(),
            checks=(
                VerificationCheck(
                    name="contract_validation",
                    passed=False,
                    detail=f"No historical price bars available as of {end_day.isoformat()} for requested symbols.",
                ),
            ),
        )

    sampled = _select_sample_sessions(ordered_dates, sample_sessions=sample_sessions)
    pivot_day = _select_eligible_pivot(
        per_symbol_dates,
        ordered_dates,
        public_provider.instrument_catalog(),
        min_bars=manifest.min_bars,
        end_day=end_day,
    )

    # Capture fresh clones BEFORE any evaluation so warmed caches on `self` cannot mask order dependence.
    engine_fwd = _make_engine_clone(engine, engine_factory=engine_factory) or engine
    engine_rev = _make_engine_clone(engine, engine_factory=engine_factory)
    engine_ctrl = _make_engine_clone(engine, engine_factory=engine_factory) or engine
    engine_pit = _make_engine_clone(engine, engine_factory=engine_factory) or engine
    engine_priv = _make_engine_clone(engine, engine_factory=engine_factory) or engine
    engine_edge = _make_engine_clone(engine, engine_factory=engine_factory) or engine

    cfg = SlopbergConfig(privacy_mode=PrivacyMode.RESEARCH)
    eff_settings = {**manifest.default_settings_dict, **(dict(settings) if settings else {})}
    frozen_settings = tuple(sorted(eff_settings.items()))

    def _runner_for(prov: DataProvider, eng: SignalEngine) -> SignalRunner:
        reg = EngineRegistry()
        reg.register(eng, source="verify", location=manifest.engine_id)
        return SignalRunner(prov, reg, config=cfg, macro_series_ids=macro_series_ids)

    checks: list[VerificationCheck] = []

    # 1. Contract validation & strict nested-type/JSON validation across sampled sessions.
    runner_fwd = _runner_for(public_provider, engine_fwd)
    contract_failures: list[str] = []
    baseline_json: dict[tuple[str, date], str] = {}
    for sess in sampled:
        cutoff = close_cutoff(sess)
        for sym in target_symbols:
            evals = runner_fwd.evaluate_symbol(
                engine_fwd,
                sym,
                as_of=sess,
                cutoff_instant=cutoff,
                privacy_mode=PrivacyMode.RESEARCH,
                settings=settings,
            )
            ok, err_msg, canonical = _strict_check_evals(evals)
            if not ok:
                contract_failures.append(f"{sym}@{sess.isoformat()}: {err_msg}")
            else:
                baseline_json[(sym, sess)] = canonical

    checks.append(
        VerificationCheck(
            name="contract_validation",
            passed=not contract_failures,
            detail=(
                f"All {len(baseline_json)} (symbol, session) evaluations satisfied SignalEvaluation contract and JSON schema."
                if not contract_failures
                else f"{len(contract_failures)} contract violation(s): {contract_failures[0]}"
            ),
        )
    )

    # 2. Determinism check:
    #    (a) identical-input immediate repeat control;
    #    (b) freshly initialized engine evaluated in reversed session & reversed symbol order.
    nondet_failures: list[str] = []
    ctrl_sym = target_symbols[0]
    ctrl_sess = sampled[-1]
    ctrl_cutoff = close_cutoff(ctrl_sess)
    ctrl_runner1 = _runner_for(public_provider, engine_ctrl)
    ctrl_runner2 = _runner_for(public_provider, engine_ctrl)
    ctrl_ev1 = ctrl_runner1.evaluate_symbol(
        engine_ctrl, ctrl_sym, as_of=ctrl_sess, cutoff_instant=ctrl_cutoff, privacy_mode=PrivacyMode.RESEARCH, settings=settings
    )
    ctrl_ev2 = ctrl_runner2.evaluate_symbol(
        engine_ctrl, ctrl_sym, as_of=ctrl_sess, cutoff_instant=ctrl_cutoff, privacy_mode=PrivacyMode.RESEARCH, settings=settings
    )
    ok1, _, j1 = _strict_check_evals(ctrl_ev1)
    ok2, _, j2 = _strict_check_evals(ctrl_ev2)
    identical_control_stable = ok1 and ok2 and j1 == j2
    if not identical_control_stable:
        nondet_failures.append(f"identical repeat control drifted on {ctrl_sym}@{ctrl_sess.isoformat()}")

    if identical_control_stable and not contract_failures:
        rev_eng = engine_rev if engine_rev is not None else engine_fwd
        runner_rev = _runner_for(public_provider, rev_eng)
        for sess in reversed(sampled):
            cutoff = close_cutoff(sess)
            for sym in reversed(target_symbols):
                rerun = runner_rev.evaluate_symbol(
                    rev_eng,
                    sym,
                    as_of=sess,
                    cutoff_instant=cutoff,
                    privacy_mode=PrivacyMode.RESEARCH,
                    settings=settings,
                )
                ok_r, err_r, j_r = _strict_check_evals(rerun)
                if not ok_r or j_r != baseline_json.get((sym, sess)):
                    nondet_failures.append(f"{sym}@{sess.isoformat()}")

    determinism_passed = not nondet_failures
    checks.append(
        VerificationCheck(
            name="determinism",
            passed=determinism_passed,
            detail=(
                f"Identical outputs across repeated controls and fresh reversed-order runs ({len(baseline_json)} checks)."
                if determinism_passed
                else f"Non-deterministic or order-dependent evaluation detected: {nondet_failures[0]}"
            ),
        )
    )

    # 3. PIT zero-lookahead prefix invariance (truncate vs future-perturbed vs late-revision, plus None-valuation control).
    if not determinism_passed:
        checks.append(
            VerificationCheck(
                name="pit_prefix_invariance",
                passed=False,
                detail="Inconclusive: baseline determinism control drifted; fix determinism before certifying PIT invariance.",
            )
        )
    elif pivot_day is None:
        checks.append(
            VerificationCheck(
                name="pit_prefix_invariance",
                passed=False,
                detail=(
                    f"Insufficient history to select an interior PIT pivot with >= {manifest.min_bars} prior bars "
                    f"and >= 1 future session as of {end_day.isoformat()}."
                ),
            )
        )
    else:
        pivot_cutoff = close_cutoff(pivot_day)
        pit_failures: list[str] = []

        # Probe A: standard datasets (truncate vs future-perturbed vs late-revision with known_at > pivot_cutoff)
        prov_trunc = _PitProbeProvider(public_provider, pivot_day=pivot_day, pivot_cutoff=pivot_cutoff, mode="truncate")
        prov_fut = _PitProbeProvider(public_provider, pivot_day=pivot_day, pivot_cutoff=pivot_cutoff, mode="perturb_future")
        prov_late = _PitProbeProvider(public_provider, pivot_day=pivot_day, pivot_cutoff=pivot_cutoff, mode="late_revision")
        # Probe B: valuation None-control (base has no valuation; future & late-revision probes inject valuations)
        prov_v_trunc = _PitProbeProvider(
            public_provider, pivot_day=pivot_day, pivot_cutoff=pivot_cutoff, mode="truncate", omit_base_valuation=True
        )
        prov_v_fut = _PitProbeProvider(
            public_provider, pivot_day=pivot_day, pivot_cutoff=pivot_cutoff, mode="perturb_future", omit_base_valuation=True
        )
        prov_v_late = _PitProbeProvider(
            public_provider, pivot_day=pivot_day, pivot_cutoff=pivot_cutoff, mode="late_revision", omit_base_valuation=True
        )

        r_trunc = _runner_for(prov_trunc, engine_pit)
        r_fut = _runner_for(prov_fut, engine_pit)
        r_late = _runner_for(prov_late, engine_pit)
        r_v_trunc = _runner_for(prov_v_trunc, engine_pit)
        r_v_fut = _runner_for(prov_v_fut, engine_pit)
        r_v_late = _runner_for(prov_v_late, engine_pit)

        for sym in target_symbols:
            # Verify host context filtering explicitly on both future and late-revision probes.
            for label_name, probe_runner in (
                ("perturb_future", r_fut),
                ("late_revision", r_late),
                ("valuation_future", r_v_fut),
                ("valuation_late", r_v_late),
            ):
                p_ctx, _ = probe_runner.build_context(
                    sym, as_of=pivot_day, cutoff_instant=pivot_cutoff, privacy_mode=PrivacyMode.RESEARCH, settings=settings
                )
                ctx_err = _assert_context_causal(p_ctx, pivot_day=pivot_day, pivot_cutoff=pivot_cutoff)
                if ctx_err is not None:
                    pit_failures.append(f"{label_name}/{sym}: {ctx_err}")

            ev_t = r_trunc.evaluate_symbol(engine_pit, sym, as_of=pivot_day, cutoff_instant=pivot_cutoff, privacy_mode=PrivacyMode.RESEARCH, settings=settings)
            ev_f = r_fut.evaluate_symbol(engine_pit, sym, as_of=pivot_day, cutoff_instant=pivot_cutoff, privacy_mode=PrivacyMode.RESEARCH, settings=settings)
            ev_l = r_late.evaluate_symbol(engine_pit, sym, as_of=pivot_day, cutoff_instant=pivot_cutoff, privacy_mode=PrivacyMode.RESEARCH, settings=settings)
            ok_t, _, j_t = _strict_check_evals(ev_t)
            ok_f, _, j_f = _strict_check_evals(ev_f)
            ok_l, _, j_l = _strict_check_evals(ev_l)
            if not (ok_t and ok_f and ok_l) or j_t != j_f or j_t != j_l:
                pit_failures.append(f"{sym} (bars/fundamentals/macro)")

            ev_vt = r_v_trunc.evaluate_symbol(engine_pit, sym, as_of=pivot_day, cutoff_instant=pivot_cutoff, privacy_mode=PrivacyMode.RESEARCH, settings=settings)
            ev_vf = r_v_fut.evaluate_symbol(engine_pit, sym, as_of=pivot_day, cutoff_instant=pivot_cutoff, privacy_mode=PrivacyMode.RESEARCH, settings=settings)
            ev_vl = r_v_late.evaluate_symbol(engine_pit, sym, as_of=pivot_day, cutoff_instant=pivot_cutoff, privacy_mode=PrivacyMode.RESEARCH, settings=settings)
            ok_vt, _, j_vt = _strict_check_evals(ev_vt)
            ok_vf, _, j_vf = _strict_check_evals(ev_vf)
            ok_vl, _, j_vl = _strict_check_evals(ev_vl)
            if not (ok_vt and ok_vf and ok_vl) or j_vt != j_vf or j_vt != j_vl:
                pit_failures.append(f"{sym} (valuation)")

        checks.append(
            VerificationCheck(
                name="pit_prefix_invariance",
                passed=not pit_failures,
                detail=(
                    f"Outputs at interior pivot {pivot_day.isoformat()} are invariant across truncated, "
                    "future-perturbed, and post-cutoff late-revision host probes (bars, fundamentals, valuations, macro)."
                    if not pit_failures
                    else f"PIT invariance failure at {pivot_day.isoformat()}: {pit_failures[0]}"
                ),
            )
        )

    # 4. Privacy isolation check using EXCLUSIVELY synthetic positions (never reading real private ledgers!).
    #    Verifies contract + JSON serialization across RESEARCH, ANALYTICS, PERSONAL AND asserts BOTH
    #    ANALYTICS and RESEARCH remain identical immediately after PERSONAL for every symbol.
    privacy_failures: list[str] = []
    latest_cutoff = close_cutoff(end_day)
    priv_runner = _runner_for(public_provider, engine_priv)
    for sym in target_symbols:
        base_ctx, _ = priv_runner.build_context(
            sym, as_of=end_day, cutoff_instant=latest_cutoff, privacy_mode=PrivacyMode.RESEARCH, settings=eff_settings
        )
        probe_price = max(float(base_ctx.latest_bar.close), 1.0) if base_ctx.latest_bar is not None else 100.0
        full_pos = PositionSnapshot(
            symbol=sym,
            as_of=end_day,
            known_at=latest_cutoff,
            asset_class=base_ctx.instrument.asset_class.value,
            weight=0.15,
            quantity=10.0,
            market_price=probe_price,
            market_value=round(probe_price * 10.0, 2),
            cost_basis=round(probe_price * 8.0, 2),
            average_cost=round(probe_price * 0.8, 4),
            unrealized_pnl=round(probe_price * 2.0, 2),
            unrealized_pnl_pct=0.25,
        )
        redacted_pos = full_pos.redact(PrivacyMode.ANALYTICS)

        ctx_research = base_ctx
        ctx_analytics = SignalContext(
            instrument=base_ctx.instrument,
            as_of=base_ctx.as_of,
            cutoff_instant=base_ctx.cutoff_instant,
            privacy_mode=PrivacyMode.ANALYTICS,
            interval=base_ctx.interval,
            bars=base_ctx.bars,
            fundamentals=base_ctx.fundamentals,
            valuation=base_ctx.valuation,
            position=redacted_pos,
            macro=base_ctx.macro,
            settings=base_ctx.settings,
        )
        ctx_personal = SignalContext(
            instrument=base_ctx.instrument,
            as_of=base_ctx.as_of,
            cutoff_instant=base_ctx.cutoff_instant,
            privacy_mode=PrivacyMode.PERSONAL,
            interval=base_ctx.interval,
            bars=base_ctx.bars,
            fundamentals=base_ctx.fundamentals,
            valuation=base_ctx.valuation,
            position=full_pos,
            macro=base_ctx.macro,
            settings=base_ctx.settings,
        )

        try:
            _, res_before = _strict_validate_and_serialize(engine_priv.evaluate(ctx_research), manifest=manifest, ctx=ctx_research)
            _, ana_before = _strict_validate_and_serialize(engine_priv.evaluate(ctx_analytics), manifest=manifest, ctx=ctx_analytics)
            _strict_validate_and_serialize(engine_priv.evaluate(ctx_personal), manifest=manifest, ctx=ctx_personal)
            _, ana_after = _strict_validate_and_serialize(engine_priv.evaluate(ctx_analytics), manifest=manifest, ctx=ctx_analytics)
            _, res_after = _strict_validate_and_serialize(engine_priv.evaluate(ctx_research), manifest=manifest, ctx=ctx_research)
        except Exception as exc:
            privacy_failures.append(f"{sym}: raised {type(exc).__name__}: {exc}")
            continue

        if determinism_passed:
            if ana_after != ana_before:
                privacy_failures.append(f"cross-privacy leak from personal into analytics on {sym}")
            if res_after != res_before:
                privacy_failures.append(f"cross-privacy leak from personal into research on {sym}")

    if not determinism_passed and not privacy_failures:
        checks.append(
            VerificationCheck(
                name="privacy_isolation",
                passed=False,
                detail="Inconclusive: cross-tier leakage comparison requires a deterministic engine.",
            )
        )
    else:
        checks.append(
            VerificationCheck(
                name="privacy_isolation",
                passed=not privacy_failures,
                detail=(
                    f"Evaluated cleanly across synthetic research, analytics, and personal contexts for {len(target_symbols)} "
                    "symbol(s) with zero cross-tier leakage and zero real-ledger reads."
                    if not privacy_failures
                    else f"Privacy isolation failure(s): {privacy_failures[0]}"
                ),
            )
        )

    # 5. Edge-asset and empty-history safety across synthetic AND actual asset classes.
    edge_failures: list[str] = []
    requires_bars = "bars" in manifest.required_inputs
    edge_cases: list[tuple[str, Instrument, tuple[Bar, ...], bool]] = [
        (
            "cash_equivalent_empty",
            Instrument("CASHX", AssetClass.CASH_EQUIVALENT, "Cash", CycleBucket.NON_EQUITY),
            (),
            True,
        ),
        (
            "equity_empty_bars",
            Instrument("EQX", AssetClass.EQUITY, "Information Technology", CycleBucket.GROWTH_TECH),
            (),
            requires_bars,
        ),
        (
            "unknown_empty_bars",
            Instrument("UNKX", AssetClass.OTHER, "Unclassified", CycleBucket.UNCLASSIFIED),
            (),
            requires_bars,
        ),
    ]
    seen_classes = {AssetClass.CASH_EQUIVALENT, AssetClass.EQUITY, AssetClass.OTHER}
    catalog = public_provider.instrument_catalog()
    for sym in target_symbols:
        inst = catalog.resolve(sym, as_of=end_day)
        if inst.asset_class not in seen_classes:
            seen_classes.add(inst.asset_class)
            edge_cases.append((f"{inst.asset_class.value}_empty_bars", inst, (), requires_bars))

    # Also probe cash-equivalent with real bar history when cash is not explicitly supported.
    cash_supported = (
        bool(manifest.supported_asset_classes) and AssetClass.CASH_EQUIVALENT in manifest.supported_asset_classes
    )
    sample_bars: list[Bar] = []
    cur_d = end_day - timedelta(days=40)
    while len(sample_bars) < 25 and cur_d <= end_day:
        if cur_d.weekday() < 5:
            sample_bars.append(Bar(cur_d, 100.0, 100.05, 99.95, 100.0, 10000.0, close_cutoff(cur_d)))
        cur_d += timedelta(days=1)
    edge_cases.append(
        (
            "cash_equivalent_with_bars",
            Instrument("CASHX", AssetClass.CASH_EQUIVALENT, "Cash", CycleBucket.NON_EQUITY),
            tuple(sample_bars),
            not cash_supported,
        )
    )

    for case_name, inst, bars, forbid_actionable in edge_cases:
        ctx = SignalContext(
            instrument=inst,
            as_of=end_day,
            cutoff_instant=latest_cutoff,
            privacy_mode=PrivacyMode.RESEARCH,
            bars=bars,
            settings=frozen_settings,
        )
        try:
            validated, _ = _strict_validate_and_serialize(engine_edge.evaluate(ctx), manifest=manifest, ctx=ctx)
        except Exception as exc:
            edge_failures.append(f"{case_name}: raised {type(exc).__name__}: {exc}")
            continue
        if forbid_actionable and any(ev.action_tier is ActionTier.ACTIONABLE for ev in validated):
            edge_failures.append(f"{case_name}: emitted ACTIONABLE unexpectedly")

    checks.append(
        VerificationCheck(
            name="edge_asset_safety",
            passed=not edge_failures,
            detail=(
                f"Passed {len(edge_cases)} empty-history and cash-equivalent safety probes cleanly."
                if not edge_failures
                else f"Edge-asset failure(s): {edge_failures[0]}"
            ),
        )
    )

    return VerificationReport(
        engine_id=manifest.engine_id,
        engine_version=manifest.version,
        symbols_tested=target_symbols,
        sessions_sampled=sampled,
        checks=tuple(checks),
    )


def format_verification_markdown(report: VerificationReport) -> str:
    status_str = "PASS" if report.passed else "FAIL"
    lines = [
        f"# Slopberg Plugin Verification — `{report.engine_id}` v{report.engine_version} [{status_str}]",
        "",
        f"- Symbols tested ({len(report.symbols_tested)}): {', '.join(report.symbols_tested)}",
        f"- Sessions sampled ({len(report.sessions_sampled)}): {report.sessions_sampled[0].isoformat()} .. {report.sessions_sampled[-1].isoformat()}"
        if report.sessions_sampled
        else "- Sessions sampled: 0",
        "",
        "| Check | Result | Detail |",
        "| --- | --- | --- |",
    ]
    for chk in report.checks:
        badge = "PASS" if chk.passed else "FAIL"
        safe_detail = " ".join(chk.detail.split()).replace("|", "\\|")
        lines.append(f"| `{chk.name}` | **{badge}** | {safe_detail} |")
    return "\n".join(lines)
