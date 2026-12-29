"""Implementation of the 8 core read-only Slopberg MCP tools."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
import re
import secrets
from typing import Any, Mapping, Sequence

from slopberg import __version__
from slopberg.core.config import SlopbergConfig
from slopberg.core.instruments import AssetClass, normalize_symbol
from slopberg.core.pit import (
    Bar,
    close_cutoff,
    filter_causal_bars,
    is_visible,
    parse_instant,
    parse_iso_date,
)
from slopberg.core.privacy import PrivacyMode, parse_privacy_mode
from slopberg.providers.base import DataProvider, DatasetHealth, DatasetStatus
from slopberg.signals.contracts import ActionTier, Coverage, SignalEvaluation
from slopberg.signals.registry import EngineRegistry
from slopberg.signals.runner import SignalRunner

from .pagination import McpInputError, paginate, project_dict, query_fingerprint, validate_fields
from .schemas import MCP_SCHEMA_VERSION, TOOL_SCHEMA_MAP, TOOL_SPECS, envelope, validate_arguments

MAX_EVENT_SESSIONS = 90

PRICE_FIELDS = frozenset({"open", "high", "low", "close", "volume", "adjusted", "known_at"})
MACRO_FIELDS = frozenset({"value", "unit", "revision", "known_at"})
VALUATION_FIELDS = frozenset(
    {
        "pe_ttm",
        "pe_percentile_3y",
        "pb",
        "ps",
        "earnings_yield_pct",
        "fair_value_low",
        "fair_value_base",
        "fair_value_high",
        "method",
        "known_at",
    }
)
FUNDAMENTAL_FIELDS = frozenset(
    {
        "period_type",
        "revenue",
        "operating_income",
        "net_income",
        "free_cash_flow",
        "diluted_eps",
        "revenue_yoy_pct",
        "eps_yoy_pct",
        "fcf_yoy_pct",
        "roe_pct",
        "debt_to_equity",
        "filing_ref",
        "revision",
        "known_at",
    }
)
PORTFOLIO_OVERVIEW_FIELDS = frozenset(
    {
        "currency",
        "total_value",
        "total_cost_basis",
        "unrealized_pnl",
        "asset_class_weights",
        "sector_weights",
        "position_count",
        "positions",
    }
)
PORTFOLIO_POSITION_DERIVED_FIELDS = frozenset({"asset_class_weights", "sector_weights", "position_count", "positions"})
PORTFOLIO_HISTORY_FIELDS = frozenset(
    {
        "nav_index",
        "daily_return_pct",
        "cumulative_return_pct",
        "benchmark_symbol",
        "benchmark_cumulative_return_pct",
        "drawdown_pct",
        "total_value",
        "known_at",
    }
)
TRANSACTION_FIELDS = frozenset({"symbol", "trade_date", "action", "quantity", "price", "fees", "currency", "note", "known_at"})
TICKER_RESEARCH_FIELDS = frozenset({"instrument", "latest_bar", "valuation", "latest_fundamentals", "signals", "position"})
SCAN_RESEARCH_FIELDS = frozenset({"primary_engine_id", "compare_engine_ids", "summary", "primary", "comparisons"})
MARKET_RESEARCH_FIELDS = frozenset({"vix", "breadth", "cross_market", "macro_rates", "macro_indicators"})
CALL_CATALOG_FIELDS = frozenset({"quarter_count", "periods", "latest_period", "latest_event_time", "total_turns"})
CALL_QUARTER_FIELDS = frozenset({"event_time", "known_at", "turn_count", "sections"})
CALL_TURN_FIELDS = frozenset({"period", "event_time", "section", "turn_index", "speaker", "role", "text", "matched_terms", "known_at"})
EVENT_FIELDS = frozenset(
    {
        "event_type",
        "symbol",
        "as_of",
        "side",
        "engine_id",
        "engine_version",
        "driver_id",
        "status",
        "coverage",
        "severity_rank",
        "action_tier",
        "label",
        "summary",
        "guidance",
        "factors",
        "vetoes",
        "evidence",
        "decision",
        "note",
        "known_at",
    }
)


@dataclass(frozen=True)
class McpContext:
    """Read-only runtime context shared by MCP handlers."""

    config: SlopbergConfig
    provider: DataProvider
    registry: EngineRegistry
    runner: SignalRunner
    privacy_mode: PrivacyMode
    cursor_key: bytes = field(default_factory=lambda: secrets.token_bytes(32))

    @classmethod
    def build(
        cls,
        *,
        config: SlopbergConfig,
        provider: DataProvider,
        registry: EngineRegistry,
        macro_series_ids: tuple[str, ...] = ("DGS10", "UNRATE", "CPI_YOY"),
        cursor_key: bytes | None = None,
    ) -> McpContext:
        mode = parse_privacy_mode(config.privacy_mode)
        runner = SignalRunner(provider, registry, config=config, macro_series_ids=macro_series_ids)
        return cls(
            config=config,
            provider=provider,
            registry=registry,
            runner=runner,
            privacy_mode=mode,
            cursor_key=cursor_key if cursor_key is not None else secrets.token_bytes(32),
        )


def _max_instant(*values: datetime | None) -> datetime | None:
    valid = [v for v in values if v is not None]
    return max(valid) if valid else None


def _sanitize_evaluation_dict(ev: SignalEvaluation) -> dict[str, Any]:
    """Serialize a SignalEvaluation while redacting raw exception messages on engine errors."""
    raw = ev.to_dict()
    if ev.status == "engine_error":
        raw["summary"] = f"Signal engine {ev.engine_id!r} failed during evaluation."
        raw["guidance"] = ""
    return raw


def _resolve_clock(args: Mapping[str, Any], provider: DataProvider) -> tuple[date, datetime, date | None, date]:
    start = parse_iso_date(args["start"]) if args.get("start") else None
    end = parse_iso_date(args["end"]) if args.get("end") else None
    if args.get("as_of"):
        as_of = parse_iso_date(args["as_of"])
    elif end is not None:
        as_of = end
    else:
        as_of = provider.latest_session()
    cutoff = parse_instant(args["cutoff_instant"]) if args.get("cutoff_instant") else close_cutoff(as_of)
    bounded_end = as_of if end is None else min(end, as_of)
    if start is not None and start > bounded_end:
        raise McpInputError(f"start ({start.isoformat()}) cannot be after end/as_of ({bounded_end.isoformat()}).")
    return as_of, cutoff, start, bounded_end


def _bucket_key(day: date, interval: str) -> tuple[int, int]:
    if interval == "1w":
        iso = day.isocalendar()
        return (iso.year, iso.week)
    if interval == "1m":
        return (day.year, day.month)
    return (day.toordinal(), 0)


def _resample_bars(bars: Sequence[Bar], interval: str) -> list[dict[str, Any]]:
    if interval == "1d":
        return [
            {
                "date": b.date.isoformat(),
                "open": b.open,
                "high": b.high,
                "low": b.low,
                "close": b.close,
                "volume": b.volume,
                "adjusted": b.adjusted,
                "known_at": b.effective_known_at.isoformat(),
            }
            for b in bars
        ]
    grouped: list[list[Bar]] = []
    current_key: tuple[int, int] | None = None
    for b in bars:
        key = _bucket_key(b.date, interval)
        if key != current_key:
            grouped.append([b])
            current_key = key
        else:
            grouped[-1].append(b)
    out: list[dict[str, Any]] = []
    for bucket in grouped:
        first, last = bucket[0], bucket[-1]
        out.append(
            {
                "date": last.date.isoformat(),
                "open": first.open,
                "high": max(x.high for x in bucket),
                "low": min(x.low for x in bucket),
                "close": last.close,
                "volume": round(sum(x.volume for x in bucket), 2),
                "adjusted": all(x.adjusted for x in bucket),
                "known_at": max(x.effective_known_at for x in bucket).isoformat(),
            }
        )
    return out


def _resample_dated_rows(rows: Sequence[tuple[date, dict[str, Any]]], interval: str) -> list[dict[str, Any]]:
    if interval == "1d":
        return [row for _, row in rows]
    latest_by_bucket: dict[tuple[int, int], dict[str, Any]] = {}
    order: list[tuple[int, int]] = []
    for day, row in rows:
        key = _bucket_key(day, interval)
        if key not in latest_by_bucket:
            order.append(key)
        latest_by_bucket[key] = row
    return [latest_by_bucket[k] for k in order]


def _sanitize_dataset_health(ds: DatasetHealth, privacy_mode: PrivacyMode) -> DatasetHealth:
    """Independently enforce server privacy boundaries even if a provider returns over-scoped health."""
    name = ds.dataset.strip().lower()
    if privacy_mode is PrivacyMode.RESEARCH and name in ("portfolio", "transactions", "decisions"):
        code = "REQUIRES_PERSONAL_PRIVACY_MODE" if name in ("transactions", "decisions") else "REDACTED_BY_PRIVACY_MODE"
        return DatasetHealth(
            dataset=ds.dataset,
            status=DatasetStatus.PERMISSION_DENIED,
            reason_code=code,
            detail="Redacted under active server privacy mode.",
        )
    if privacy_mode is PrivacyMode.ANALYTICS and name in ("transactions", "decisions"):
        return DatasetHealth(
            dataset=ds.dataset,
            status=DatasetStatus.PERMISSION_DENIED,
            reason_code="REQUIRES_PERSONAL_PRIVACY_MODE",
            detail="Requires personal privacy mode.",
        )
    return ds


def _handle_get_data_status(args: Mapping[str, Any], ctx: McpContext) -> dict[str, Any]:
    report = ctx.provider.get_data_status(privacy_mode=ctx.privacy_mode)
    sanitized = tuple(_sanitize_dataset_health(ds, ctx.privacy_mode) for ds in report.datasets)
    as_of_dates = [ds.as_of for ds in sanitized if ds.as_of is not None]
    known_dates = [ds.known_at for ds in sanitized if ds.known_at is not None]
    data: dict[str, Any] = {
        "provider_id": report.provider_id,
        "datasets": {ds.dataset: ds.to_dict() for ds in sanitized},
        "capabilities": {
            "server_version": __version__,
            "schema_version": MCP_SCHEMA_VERSION,
            "tools": [spec["name"] for spec in TOOL_SPECS],
            "privacy_tiers": [m.value for m in PrivacyMode],
            "macro_series": list(ctx.provider.list_macro_series()),
        },
    }
    if args["include_engines"]:
        data["signals"] = {
            "primary_engine": ctx.config.signals.primary,
            "compare_engines": list(ctx.config.signals.compare),
            "engines": [
                {**entry.manifest.to_dict(), "source": entry.source} for entry in ctx.registry.all_entries()
            ],
            # Never expose local filesystem paths or raw exception strings over MCP.
            "load_error_count": len(ctx.registry.load_errors),
            "load_errors": [
                {"source": e.source, "reason_code": "PLUGIN_LOAD_ERROR"} for e in ctx.registry.load_errors
            ],
        }
    return envelope(
        status="ok",
        reason_code="OK",
        as_of=max(as_of_dates) if as_of_dates else None,
        known_at=_max_instant(*known_dates),
        privacy_mode=ctx.privacy_mode,
        source=ctx.provider.provider_id,
        coverage=1.0,
        data=data,
    )


def _handle_list_instruments(args: Mapping[str, Any], ctx: McpContext) -> dict[str, Any]:
    as_of, cutoff, _start, _end = _resolve_clock(args, ctx.provider)
    allowed_classes = {AssetClass(c) for c in args["asset_classes"]} if args.get("asset_classes") else None
    allowed_sectors = {s.strip().lower() for s in args["sectors"]} if args.get("sectors") else None

    call_symbols = set(ctx.provider.list_earnings_call_symbols(as_of=as_of, cutoff_instant=cutoff))
    rows: list[dict[str, Any]] = []
    latest_known: datetime | None = None

    for inst in ctx.provider.list_instruments(as_of=as_of):
        if allowed_classes and inst.asset_class not in allowed_classes:
            continue
        if allowed_sectors and inst.sector.strip().lower() not in allowed_sectors:
            continue
        bars = filter_causal_bars(
            ctx.provider.get_bars(inst.symbol, as_of=as_of, cutoff_instant=cutoff),
            as_of=as_of,
            cutoff_instant=cutoff,
        )
        funds = [
            f
            for f in ctx.provider.get_fundamentals(inst.symbol, as_of=as_of, cutoff_instant=cutoff)
            if is_visible(f.period_end, f.known_at, as_of=as_of, cutoff_instant=cutoff)
        ]
        val = ctx.provider.get_valuation(inst.symbol, as_of=as_of, cutoff_instant=cutoff)
        has_val = val is not None and is_visible(val.as_of, val.known_at, as_of=as_of, cutoff_instant=cutoff)
        has_fund = bool(funds)
        turns = (
            [
                t
                for t in ctx.provider.get_earnings_call_turns(inst.symbol, as_of=as_of, cutoff_instant=cutoff)
                if is_visible(t.event_time.date(), t.known_at, as_of=as_of, cutoff_instant=cutoff)
            ]
            if inst.symbol in call_symbols
            else []
        )

        if args.get("has_fundamentals") is not None and has_fund != args["has_fundamentals"]:
            continue
        if args.get("has_valuation") is not None and has_val != args["has_valuation"]:
            continue

        if bars:
            latest_known = _max_instant(latest_known, max(b.effective_known_at for b in bars))
        if funds:
            latest_known = _max_instant(latest_known, max(f.known_at for f in funds))
        if has_val and val is not None:
            latest_known = _max_instant(latest_known, val.known_at)
        if turns:
            latest_known = _max_instant(latest_known, max(t.known_at for t in turns))

        rows.append(
            {
                "symbol": inst.symbol,
                "exchange": inst.exchange,
                "name": inst.name,
                "asset_class": inst.asset_class.value,
                "sector": inst.sector,
                "cycle_bucket": inst.cycle_bucket.value,
                "currency": inst.currency,
                "available_datasets": {
                    "prices": bool(bars),
                    "fundamentals": has_fund,
                    "valuation": has_val,
                    "earnings_calls": bool(turns),
                },
                "price_coverage": {
                    "start": bars[0].date.isoformat() if bars else None,
                    "end": bars[-1].date.isoformat() if bars else None,
                    "bar_count": len(bars),
                },
            }
        )

    fp = query_fingerprint(
        {
            "as_of": as_of.isoformat(),
            "cutoff": cutoff.isoformat(),
            "asset_classes": sorted(args.get("asset_classes") or ()),
            "sectors": sorted(args.get("sectors") or ()),
            "has_fundamentals": args.get("has_fundamentals"),
            "has_valuation": args.get("has_valuation"),
        }
    )
    page, next_cursor, total = paginate(
        rows,
        tool="list_instruments",
        fingerprint=fp,
        limit=args["limit"],
        cursor=args.get("cursor"),
        privacy_mode=ctx.privacy_mode,
        secret_key=ctx.cursor_key,
    )
    return envelope(
        status="ok" if page else "empty",
        reason_code="OK" if page else "NO_MATCHING_INSTRUMENTS",
        as_of=as_of,
        known_at=latest_known,
        privacy_mode=ctx.privacy_mode,
        source=ctx.provider.provider_id,
        coverage=1.0 if page else 0.0,
        data={"total_count": total, "items": page},
        next_cursor=next_cursor,
    )


def _handle_get_time_series(args: Mapping[str, Any], ctx: McpContext) -> dict[str, Any]:
    dataset = args["dataset"]
    interval = args["interval"]
    as_of, cutoff, start, end = _resolve_clock(args, ctx.provider)
    allowed_fields = {"prices": PRICE_FIELDS, "macro": MACRO_FIELDS, "valuation": VALUATION_FIELDS}[dataset]
    selected_fields = validate_fields(args.get("fields"), allowed=allowed_fields)

    symbols: list[str] = []
    for raw_sym in args["symbols"]:
        try:
            norm = normalize_symbol(raw_sym)
        except ValueError as exc:
            raise McpInputError(str(exc), reason_code="INVALID_SYMBOL") from exc
        if norm not in symbols:
            symbols.append(norm)

    points: list[dict[str, Any]] = []
    missing_symbols: list[str] = []
    latest_known: datetime | None = None

    for sym in symbols:
        if dataset == "prices":
            raw_bars = ctx.provider.get_bars(sym, as_of=end, cutoff_instant=cutoff, start=start)
            causal = filter_causal_bars(raw_bars, as_of=end, cutoff_instant=cutoff)
            if start is not None:
                causal = tuple(b for b in causal if b.date >= start)
            if not causal:
                missing_symbols.append(sym)
                continue
            latest_known = _max_instant(latest_known, max(b.effective_known_at for b in causal))
            for row in _resample_bars(causal, interval):
                projected = project_dict(row, selected_fields, always_keep=("date",))
                points.append({"symbol": sym, **projected})

        elif dataset == "macro":
            raw_pts = ctx.provider.get_macro_series(sym, as_of=end, cutoff_instant=cutoff, start=start)
            visible = [
                p
                for p in raw_pts
                if is_visible(p.observation_date, p.known_at, as_of=end, cutoff_instant=cutoff)
                and (start is None or p.observation_date >= start)
            ]
            if not visible:
                missing_symbols.append(sym)
                continue
            latest_known = _max_instant(latest_known, max(p.known_at for p in visible))
            dated = [
                (
                    p.observation_date,
                    {
                        "date": p.observation_date.isoformat(),
                        "value": p.value,
                        "unit": p.unit,
                        "revision": p.revision,
                        "known_at": p.known_at.isoformat(),
                    },
                )
                for p in sorted(visible, key=lambda x: (x.observation_date, x.known_at, x.revision))
            ]
            for row in _resample_dated_rows(dated, interval):
                projected = project_dict(row, selected_fields, always_keep=("date",))
                points.append({"series_id": sym, **projected})

        else:  # valuation
            raw_vals = ctx.provider.get_valuation_history(sym, as_of=end, cutoff_instant=cutoff, start=start)
            visible_v = [
                v
                for v in raw_vals
                if is_visible(v.as_of, v.known_at, as_of=end, cutoff_instant=cutoff)
                and (start is None or v.as_of >= start)
            ]
            if not visible_v:
                missing_symbols.append(sym)
                continue
            latest_known = _max_instant(latest_known, max(v.known_at for v in visible_v))
            dated_v = [
                (
                    v.as_of,
                    {
                        "date": v.as_of.isoformat(),
                        "pe_ttm": v.pe_ttm,
                        "pe_percentile_3y": v.pe_percentile_3y,
                        "pb": v.pb,
                        "ps": v.ps,
                        "earnings_yield_pct": v.earnings_yield_pct,
                        "fair_value_low": v.fair_value_low,
                        "fair_value_base": v.fair_value_base,
                        "fair_value_high": v.fair_value_high,
                        "method": v.method,
                        "known_at": v.known_at.isoformat(),
                    },
                )
                for v in sorted(visible_v, key=lambda x: (x.as_of, x.known_at))
            ]
            for row in _resample_dated_rows(dated_v, interval):
                projected = project_dict(row, selected_fields, always_keep=("date",))
                points.append({"symbol": sym, **projected})

    fp = query_fingerprint(
        {
            "dataset": dataset,
            "symbols": symbols,
            "start": start.isoformat() if start else None,
            "end": end.isoformat(),
            "as_of": as_of.isoformat(),
            "cutoff": cutoff.isoformat(),
            "interval": interval,
            "fields": list(selected_fields) if selected_fields else None,
        }
    )
    page, next_cursor, total = paginate(
        points,
        tool="get_time_series",
        fingerprint=fp,
        limit=args["limit"],
        cursor=args.get("cursor"),
        privacy_mode=ctx.privacy_mode,
        secret_key=ctx.cursor_key,
    )
    found_ratio = (len(symbols) - len(missing_symbols)) / len(symbols)
    if not points:
        status, reason = "empty", "NO_SNAPSHOT_AS_OF"
    elif missing_symbols:
        status, reason = "partial", "PARTIAL_SYMBOL_COVERAGE"
    else:
        status, reason = "ok", "OK"
    warnings = [f"No {dataset} observations available as of {end.isoformat()} for: {', '.join(missing_symbols)}"] if missing_symbols else []
    return envelope(
        status=status,
        reason_code=reason,
        as_of=as_of,
        known_at=latest_known,
        privacy_mode=ctx.privacy_mode,
        source=ctx.provider.provider_id,
        coverage=found_ratio,
        warnings=warnings,
        data={
            "dataset": dataset,
            "interval": interval,
            "total_count": total,
            "missing_symbols": missing_symbols,
            "points": page,
        },
        next_cursor=next_cursor,
    )


def _handle_get_fundamentals(args: Mapping[str, Any], ctx: McpContext) -> dict[str, Any]:
    as_of, cutoff, _start, _end = _resolve_clock(args, ctx.provider)
    selected_fields = validate_fields(args.get("fields"), allowed=FUNDAMENTAL_FIELDS)
    period_type = args["period_type"]
    max_periods = args["periods"]

    symbols: list[str] = []
    for raw_sym in args["symbols"]:
        try:
            norm = normalize_symbol(raw_sym)
        except ValueError as exc:
            raise McpInputError(str(exc), reason_code="INVALID_SYMBOL") from exc
        if norm not in symbols:
            symbols.append(norm)

    records: list[dict[str, Any]] = []
    missing_symbols: list[str] = []
    latest_known: datetime | None = None

    for sym in symbols:
        raw = ctx.provider.get_fundamentals(sym, as_of=as_of, cutoff_instant=cutoff)
        visible = [
            f
            for f in raw
            if is_visible(f.period_end, f.known_at, as_of=as_of, cutoff_instant=cutoff)
            and (period_type == "all" or f.period_type == period_type)
        ]
        # Select distinct reporting periods first so multiple revisions of one quarter never crowd out earlier quarters.
        distinct_periods = sorted({(f.period_end, f.period_type) for f in visible})[-max_periods:]
        allowed_periods = set(distinct_periods)
        selected = sorted(
            (f for f in visible if (f.period_end, f.period_type) in allowed_periods),
            key=lambda f: (f.period_end, f.known_at, f.revision),
        )
        if not selected:
            missing_symbols.append(sym)
            continue
        latest_known = _max_instant(latest_known, max(f.known_at for f in selected))
        for f in selected:
            full_row = {
                "symbol": sym,
                "period_end": f.period_end.isoformat(),
                "period_type": f.period_type,
                "revenue": f.revenue,
                "operating_income": f.operating_income,
                "net_income": f.net_income,
                "free_cash_flow": f.free_cash_flow,
                "diluted_eps": f.diluted_eps,
                "revenue_yoy_pct": f.revenue_yoy_pct,
                "eps_yoy_pct": f.eps_yoy_pct,
                "fcf_yoy_pct": f.fcf_yoy_pct,
                "roe_pct": f.roe_pct,
                "debt_to_equity": f.debt_to_equity,
                "filing_ref": f.filing_ref,
                "revision": f.revision,
                "known_at": f.known_at.isoformat(),
            }
            records.append(project_dict(full_row, selected_fields, always_keep=("symbol", "period_end")))

    fp = query_fingerprint(
        {
            "symbols": symbols,
            "period_type": period_type,
            "periods": max_periods,
            "as_of": as_of.isoformat(),
            "cutoff": cutoff.isoformat(),
            "fields": list(selected_fields) if selected_fields else None,
        }
    )
    page, next_cursor, total = paginate(
        records,
        tool="get_fundamentals",
        fingerprint=fp,
        limit=args["limit"],
        cursor=args.get("cursor"),
        privacy_mode=ctx.privacy_mode,
        secret_key=ctx.cursor_key,
    )
    found_ratio = (len(symbols) - len(missing_symbols)) / len(symbols)
    status = "empty" if not records else ("partial" if missing_symbols else "ok")
    reason = "NO_SNAPSHOT_AS_OF" if not records else ("PARTIAL_SYMBOL_COVERAGE" if missing_symbols else "OK")
    warnings = [f"No fundamentals visible as of {as_of.isoformat()} for: {', '.join(missing_symbols)}"] if missing_symbols else []
    return envelope(
        status=status,
        reason_code=reason,
        as_of=as_of,
        known_at=latest_known,
        privacy_mode=ctx.privacy_mode,
        source=ctx.provider.provider_id,
        coverage=found_ratio,
        warnings=warnings,
        data={"total_count": total, "missing_symbols": missing_symbols, "records": page},
        next_cursor=next_cursor,
    )


def _handle_get_portfolio(args: Mapping[str, Any], ctx: McpContext) -> dict[str, Any]:
    view = args["view"]

    # Enforce privacy boundaries BEFORE resolving provider clocks.
    if ctx.privacy_mode is PrivacyMode.RESEARCH:
        return envelope(
            status="permission_denied",
            reason_code="REDACTED_BY_PRIVACY_MODE",
            privacy_mode=ctx.privacy_mode,
            source=ctx.provider.provider_id,
            coverage=0.0,
            warnings=["Portfolio access requires privacy_mode=analytics or personal."],
            data=None,
        )

    if view == "transactions" and ctx.privacy_mode is not PrivacyMode.PERSONAL:
        return envelope(
            status="permission_denied",
            reason_code="REQUIRES_PERSONAL_PRIVACY_MODE",
            privacy_mode=ctx.privacy_mode,
            source=ctx.provider.provider_id,
            coverage=0.0,
            warnings=["Transaction history requires privacy_mode=personal."],
            data=None,
        )

    as_of, cutoff, start, end = _resolve_clock(args, ctx.provider)
    sym_filter: str | None = None
    if args.get("symbol"):
        try:
            sym_filter = normalize_symbol(args["symbol"])
        except ValueError as exc:
            raise McpInputError(str(exc), reason_code="INVALID_SYMBOL") from exc

    if view == "overview":
        selected_fields = validate_fields(args.get("fields"), allowed=PORTFOLIO_OVERVIEW_FIELDS)
        if not args["include_positions"] and selected_fields is not None:
            blocked = [f for f in selected_fields if f in PORTFOLIO_POSITION_DERIVED_FIELDS]
            if blocked:
                raise McpInputError(
                    f"Fields {', '.join(blocked)} cannot be requested when include_positions=false.",
                    reason_code="INVALID_ARGUMENTS",
                )
        # Bound overview strictly by `end` (not unbounded `as_of`).
        raw_snap = ctx.provider.get_portfolio_snapshot(as_of=end, cutoff_instant=cutoff, privacy_mode=ctx.privacy_mode)
        snap = (
            raw_snap.redact(ctx.privacy_mode)
            if raw_snap is not None and is_visible(raw_snap.as_of, raw_snap.known_at, as_of=end, cutoff_instant=cutoff)
            else None
        )
        if snap is None:
            return envelope(
                status="empty",
                reason_code="NO_SNAPSHOT_AS_OF",
                as_of=end,
                privacy_mode=ctx.privacy_mode,
                source=ctx.provider.provider_id,
                coverage=0.0,
                data={"view": "overview"},
            )
        # Reject temporally inconsistent snapshots where any constituent exceeds (end, cutoff).
        for raw_pos in snap.positions:
            if not is_visible(raw_pos.as_of, raw_pos.known_at, as_of=end, cutoff_instant=cutoff):
                return envelope(
                    status="unavailable",
                    reason_code="TEMPORALLY_INCONSISTENT_SNAPSHOT",
                    as_of=end,
                    privacy_mode=ctx.privacy_mode,
                    source=ctx.provider.provider_id,
                    coverage=0.0,
                    warnings=["Portfolio snapshot rejected because a constituent exceeds the requested PIT cutoff."],
                    data=None,
                )

        visible_positions = [pos for raw_pos in snap.positions if (pos := raw_pos.redact(ctx.privacy_mode)) is not None]
        catalog = ctx.provider.instrument_catalog()
        full_data: dict[str, Any] = {
            "view": "overview",
            "currency": snap.currency,
            "total_value": snap.total_value,
            "total_cost_basis": snap.total_cost_basis,
            "unrealized_pnl": snap.unrealized_pnl,
        }
        if args["include_positions"]:
            sector_weights: dict[str, float] = {}
            for pos in visible_positions:
                inst = catalog.resolve(pos.symbol, as_of=end)
                sector_weights[inst.sector] = round(sector_weights.get(inst.sector, 0.0) + pos.weight, 6)
            filtered_positions = [p for p in visible_positions if sym_filter is None or p.symbol == sym_filter]
            full_data["asset_class_weights"] = snap.asset_class_weight_map
            full_data["sector_weights"] = dict(sorted(sector_weights.items()))
            full_data["position_count"] = len(visible_positions)
            full_data["positions"] = [
                {
                    "symbol": p.symbol,
                    "as_of": p.as_of.isoformat(),
                    "asset_class": p.asset_class,
                    "sector": catalog.resolve(p.symbol, as_of=end).sector,
                    "weight": p.weight,
                    "quantity": p.quantity,
                    "market_price": p.market_price,
                    "market_value": p.market_value,
                    "cost_basis": p.cost_basis,
                    "average_cost": p.average_cost,
                    "unrealized_pnl": p.unrealized_pnl,
                    "unrealized_pnl_pct": p.unrealized_pnl_pct,
                }
                for p in filtered_positions
            ]
        projected = project_dict(full_data, selected_fields, always_keep=("view",))
        return envelope(
            status="ok",
            reason_code="OK",
            as_of=snap.as_of,
            known_at=_max_instant(snap.known_at, *(p.known_at for p in visible_positions)),
            privacy_mode=ctx.privacy_mode,
            source=ctx.provider.provider_id,
            coverage=1.0,
            data=projected,
        )

    if view == "history":
        selected_fields = validate_fields(args.get("fields"), allowed=PORTFOLIO_HISTORY_FIELDS)
        raw_hist = ctx.provider.get_portfolio_history(
            as_of=end,
            cutoff_instant=cutoff,
            privacy_mode=ctx.privacy_mode,
            start=start,
        )
        points: list[dict[str, Any]] = []
        latest_known: datetime | None = None
        for raw_pt in raw_hist:
            if not is_visible(raw_pt.as_of, raw_pt.known_at, as_of=end, cutoff_instant=cutoff):
                continue
            if start is not None and raw_pt.as_of < start:
                continue
            pt = raw_pt.redact(ctx.privacy_mode)
            if pt is None:
                continue
            latest_known = _max_instant(latest_known, pt.known_at)
            row = {
                "as_of": pt.as_of.isoformat(),
                "nav_index": pt.nav_index,
                "daily_return_pct": pt.daily_return_pct,
                "cumulative_return_pct": pt.cumulative_return_pct,
                "benchmark_symbol": pt.benchmark_symbol,
                "benchmark_cumulative_return_pct": pt.benchmark_cumulative_return_pct,
                "drawdown_pct": pt.drawdown_pct,
                "total_value": pt.total_value,
                "known_at": pt.known_at.isoformat(),
            }
            points.append(project_dict(row, selected_fields, always_keep=("as_of",)))

        fp = query_fingerprint(
            {
                "view": "history",
                "start": start.isoformat() if start else None,
                "end": end.isoformat(),
                "cutoff": cutoff.isoformat(),
                "fields": list(selected_fields) if selected_fields else None,
            }
        )
        page, next_cursor, total = paginate(
            points,
            tool="get_portfolio",
            fingerprint=fp,
            limit=args["limit"],
            cursor=args.get("cursor"),
            privacy_mode=ctx.privacy_mode,
            secret_key=ctx.cursor_key,
        )
        return envelope(
            status="ok" if page else "empty",
            reason_code="OK" if page else "NO_SNAPSHOT_AS_OF",
            as_of=end,
            known_at=latest_known,
            privacy_mode=ctx.privacy_mode,
            source=ctx.provider.provider_id,
            coverage=1.0 if page else 0.0,
            data={"view": "history", "total_count": total, "points": page},
            next_cursor=next_cursor,
        )

    # view == "transactions" (PERSONAL guaranteed above)
    selected_fields = validate_fields(args.get("fields"), allowed=TRANSACTION_FIELDS)
    raw_tx = ctx.provider.get_transactions(
        as_of=end,
        cutoff_instant=cutoff,
        privacy_mode=ctx.privacy_mode,
        symbol=sym_filter,
        start=start,
    )
    tx_rows: list[dict[str, Any]] = []
    latest_known = None
    for tx in raw_tx:
        if not is_visible(tx.trade_date, tx.known_at, as_of=end, cutoff_instant=cutoff):
            continue
        if sym_filter and normalize_symbol(tx.symbol) != sym_filter:
            continue
        if start is not None and tx.trade_date < start:
            continue
        latest_known = _max_instant(latest_known, tx.known_at)
        row = {
            "transaction_id": tx.transaction_id,
            "symbol": tx.symbol,
            "trade_date": tx.trade_date.isoformat(),
            "action": tx.action,
            "quantity": tx.quantity,
            "price": tx.price,
            "fees": tx.fees,
            "currency": tx.currency,
            "note": tx.note,
            "known_at": tx.known_at.isoformat(),
        }
        tx_rows.append(project_dict(row, selected_fields, always_keep=("transaction_id",)))

    fp = query_fingerprint(
        {
            "view": "transactions",
            "symbol": sym_filter,
            "start": start.isoformat() if start else None,
            "end": end.isoformat(),
            "cutoff": cutoff.isoformat(),
            "fields": list(selected_fields) if selected_fields else None,
        }
    )
    page, next_cursor, total = paginate(
        tx_rows,
        tool="get_portfolio",
        fingerprint=fp,
        limit=args["limit"],
        cursor=args.get("cursor"),
        privacy_mode=ctx.privacy_mode,
        secret_key=ctx.cursor_key,
    )
    return envelope(
        status="ok" if page else "empty",
        reason_code="OK" if page else "NO_TRANSACTIONS",
        as_of=end,
        known_at=latest_known,
        privacy_mode=ctx.privacy_mode,
        source=ctx.provider.provider_id,
        coverage=1.0 if page else 0.0,
        data={"view": "transactions", "total_count": total, "transactions": page},
        next_cursor=next_cursor,
    )


def _handle_get_research(args: Mapping[str, Any], ctx: McpContext) -> dict[str, Any]:
    view = args["view"]
    as_of, cutoff, _start, _end = _resolve_clock(args, ctx.provider)
    side_filter = args["side"]

    def _filter_evals(rows: Sequence[SignalEvaluation]) -> list[SignalEvaluation]:
        out = list(rows)
        if side_filter != "all":
            out = [ev for ev in out if ev.side.value == side_filter]
        if args["actionable_only"]:
            out = [ev for ev in out if ev.is_actionable]
        return out

    if view == "ticker":
        if not args.get("symbol"):
            raise McpInputError("Argument 'symbol' is required when view='ticker'.")
        try:
            symbol = normalize_symbol(args["symbol"])
        except ValueError as exc:
            raise McpInputError(str(exc), reason_code="INVALID_SYMBOL") from exc
        selected_fields = validate_fields(args.get("fields"), allowed=TICKER_RESEARCH_FIELDS)

        primary_id = args.get("engine_id") or ctx.config.signals.primary
        try:
            primary_engine = ctx.registry.get(primary_id)
        except KeyError as exc:
            raise McpInputError(str(exc), reason_code="UNKNOWN_ENGINE") from exc

        sig_ctx, _fp = ctx.runner.build_context(symbol, as_of=as_of, cutoff_instant=cutoff, privacy_mode=ctx.privacy_mode)
        evals = _filter_evals(
            ctx.runner.evaluate_symbol(primary_engine, symbol, as_of=as_of, cutoff_instant=cutoff, privacy_mode=ctx.privacy_mode)
        )

        comparisons: dict[str, list[dict[str, Any]]] = {}
        if args["include_comparisons"]:
            for cid in ctx.config.signals.compare:
                if cid == primary_id:
                    continue
                comp_evals = _filter_evals(
                    ctx.runner.evaluate_symbol(
                        ctx.registry.get(cid),
                        symbol,
                        as_of=as_of,
                        cutoff_instant=cutoff,
                        privacy_mode=ctx.privacy_mode,
                    )
                )
                comparisons[cid] = [_sanitize_evaluation_dict(ev) for ev in comp_evals]

        bar = sig_ctx.latest_bar
        val = sig_ctx.valuation
        fund = sig_ctx.latest_fundamentals
        pos = sig_ctx.position

        bar_sec: dict[str, Any] = (
            {"available": False, "reason_code": "NO_SNAPSHOT_AS_OF"}
            if bar is None
            else {
                "available": True,
                "date": bar.date.isoformat(),
                "open": bar.open,
                "high": bar.high,
                "low": bar.low,
                "close": bar.close,
                "volume": bar.volume,
                "adjusted": bar.adjusted,
                "known_at": bar.effective_known_at.isoformat(),
            }
        )
        val_sec: dict[str, Any] = (
            {"available": False, "reason_code": "NO_SNAPSHOT_AS_OF"}
            if val is None
            else {
                "available": True,
                "as_of": val.as_of.isoformat(),
                "known_at": val.known_at.isoformat(),
                "pe_ttm": val.pe_ttm,
                "pe_percentile_3y": val.pe_percentile_3y,
                "pb": val.pb,
                "ps": val.ps,
                "earnings_yield_pct": val.earnings_yield_pct,
                "fair_value_low": val.fair_value_low,
                "fair_value_base": val.fair_value_base,
                "fair_value_high": val.fair_value_high,
                "method": val.method,
            }
        )
        fund_sec: dict[str, Any] = (
            {"available": False, "reason_code": "NO_SNAPSHOT_AS_OF"}
            if fund is None
            else {
                "available": True,
                "period_end": fund.period_end.isoformat(),
                "known_at": fund.known_at.isoformat(),
                "revenue": fund.revenue,
                "operating_income": fund.operating_income,
                "free_cash_flow": fund.free_cash_flow,
                "diluted_eps": fund.diluted_eps,
                "revenue_yoy_pct": fund.revenue_yoy_pct,
                "fcf_yoy_pct": fund.fcf_yoy_pct,
                "roe_pct": fund.roe_pct,
                "filing_ref": fund.filing_ref,
            }
        )
        if ctx.privacy_mode is PrivacyMode.RESEARCH:
            pos_sec: dict[str, Any] = {"available": False, "reason_code": "REDACTED_BY_PRIVACY_MODE"}
        elif pos is None:
            pos_sec = {"available": False, "reason_code": "NOT_HELD"}
        else:
            pos_sec = {
                "available": True,
                "as_of": pos.as_of.isoformat(),
                "asset_class": pos.asset_class,
                "weight": pos.weight,
                "quantity": pos.quantity,
                "market_value": pos.market_value,
                "cost_basis": pos.cost_basis,
                "unrealized_pnl": pos.unrealized_pnl,
            }

        sections_present = sum(1 for s in (bar_sec, val_sec, fund_sec) if s["available"])
        latest_known = _max_instant(
            *(b.effective_known_at for b in sig_ctx.bars),
            *(f.known_at for f in sig_ctx.fundamentals),
            val.known_at if val else None,
            pos.known_at if pos else None,
        )
        full_data: dict[str, Any] = {
            "view": "ticker",
            "symbol": symbol,
            "point_in_time": True,
            "instrument": {
                "symbol": sig_ctx.instrument.symbol,
                "exchange": sig_ctx.instrument.exchange,
                "name": sig_ctx.instrument.name,
                "asset_class": sig_ctx.instrument.asset_class.value,
                "sector": sig_ctx.instrument.sector,
                "cycle_bucket": sig_ctx.instrument.cycle_bucket.value,
                "currency": sig_ctx.instrument.currency,
            },
            "latest_bar": bar_sec,
            "valuation": val_sec,
            "latest_fundamentals": fund_sec,
            "signals": {
                "primary_engine_id": primary_id,
                "evaluations": [_sanitize_evaluation_dict(ev) for ev in evals],
                "comparisons": comparisons,
            },
            "position": pos_sec,
        }
        projected = project_dict(full_data, selected_fields, always_keep=("view", "symbol", "point_in_time"))
        if bar is None and val is None and fund is None:
            status, reason, cov = "empty", "NO_SNAPSHOT_AS_OF", 0.0
        elif sections_present < 3:
            status, reason, cov = "partial", "PARTIAL_SECTION_COVERAGE", sections_present / 3.0
        else:
            status, reason, cov = "ok", "OK", 1.0
        return envelope(
            status=status,
            reason_code=reason,
            as_of=as_of,
            known_at=latest_known,
            privacy_mode=ctx.privacy_mode,
            source=ctx.provider.provider_id,
            coverage=cov,
            data=projected,
        )

    if view == "scan":
        selected_fields = validate_fields(args.get("fields"), allowed=SCAN_RESEARCH_FIELDS)
        primary_id = args.get("engine_id") or ctx.config.signals.primary
        if primary_id not in ctx.registry.ids():
            raise McpInputError(f"Unknown signal engine: {primary_id!r}", reason_code="UNKNOWN_ENGINE")
        compare_ids = ctx.config.signals.compare if args["include_comparisons"] else ()
        target_symbols = None
        if args.get("symbols"):
            try:
                target_symbols = [normalize_symbol(s) for s in args["symbols"]]
            except ValueError as exc:
                raise McpInputError(str(exc), reason_code="INVALID_SYMBOL") from exc
        board = ctx.runner.run_board(
            symbols=target_symbols,
            as_of=as_of,
            cutoff_instant=cutoff,
            privacy_mode=ctx.privacy_mode,
            primary_engine_id=primary_id,
            compare_engine_ids=compare_ids,
        )
        primary_filtered = _filter_evals(board.primary)
        comp_filtered = {
            cid: [_sanitize_evaluation_dict(ev) for ev in _filter_evals(rows)] for cid, rows in board.comparisons
        }
        usable = [ev for ev in primary_filtered if ev.coverage in (Coverage.COMPLETE, Coverage.PARTIAL, Coverage.INAPPLICABLE)]
        cov = (len(usable) / len(primary_filtered)) if primary_filtered else 0.0
        full_scan = {
            "view": "scan",
            "primary_engine_id": board.primary_engine_id,
            "compare_engine_ids": list(board.compare_engine_ids),
            "summary": {
                "total_evaluations": len(primary_filtered),
                "actionable_count": sum(1 for ev in primary_filtered if ev.is_actionable and not ev.has_blocking_veto),
                "vetoed_actionable_count": sum(1 for ev in primary_filtered if ev.is_actionable and ev.has_blocking_veto),
                "watch_count": sum(1 for ev in primary_filtered if ev.action_tier is ActionTier.WATCH),
                "quiet_count": sum(1 for ev in primary_filtered if ev.action_tier is ActionTier.QUIET),
            },
            "primary": [_sanitize_evaluation_dict(ev) for ev in primary_filtered],
            "comparisons": comp_filtered,
        }
        projected = project_dict(full_scan, selected_fields, always_keep=("view",))
        if not primary_filtered:
            status, reason = "empty", "NO_MATCHING_SIGNALS"
        elif cov == 0.0:
            status, reason = "empty", "NO_SNAPSHOT_AS_OF"
        elif cov < 1.0:
            status, reason = "partial", "PARTIAL_EVALUATION_COVERAGE"
        else:
            status, reason = "ok", "OK"
        return envelope(
            status=status,
            reason_code=reason,
            as_of=as_of,
            known_at=cutoff,
            privacy_mode=ctx.privacy_mode,
            source=ctx.provider.provider_id,
            coverage=cov,
            data=projected,
        )

    # view == "market"
    selected_fields = validate_fields(args.get("fields"), allowed=MARKET_RESEARCH_FIELDS)
    mkt = ctx.provider.get_market_risk(as_of=as_of, cutoff_instant=cutoff)
    if mkt is not None and not is_visible(mkt.as_of, mkt.known_at, as_of=as_of, cutoff_instant=cutoff):
        mkt = None

    macro_latest: dict[str, dict[str, Any]] = {}
    latest_known = mkt.known_at if mkt is not None else None
    for sid in ctx.provider.list_macro_series():
        pts = [
            p
            for p in ctx.provider.get_macro_series(sid, as_of=as_of, cutoff_instant=cutoff)
            if is_visible(p.observation_date, p.known_at, as_of=as_of, cutoff_instant=cutoff)
        ]
        if pts:
            latest_pt = sorted(pts, key=lambda p: (p.observation_date, p.known_at, p.revision))[-1]
            latest_known = _max_instant(latest_known, latest_pt.known_at)
            macro_latest[sid] = {
                "observation_date": latest_pt.observation_date.isoformat(),
                "known_at": latest_pt.known_at.isoformat(),
                "value": latest_pt.value,
                "unit": latest_pt.unit,
                "revision": latest_pt.revision,
            }

    if mkt is None and not macro_latest:
        return envelope(
            status="empty",
            reason_code="NO_SNAPSHOT_AS_OF",
            as_of=as_of,
            privacy_mode=ctx.privacy_mode,
            source=ctx.provider.provider_id,
            coverage=0.0,
            data={"view": "market"},
        )

    full_market: dict[str, Any] = {
        "view": "market",
        "vix": None
        if mkt is None
        else {
            "as_of": mkt.as_of.isoformat(),
            "vix": mkt.vix,
            "vix3m": mkt.vix3m,
            "vix_term_ratio": mkt.vix_term_ratio,
            "regime": mkt.vix_regime,
        },
        "breadth": None
        if mkt is None
        else {
            "as_of": mkt.as_of.isoformat(),
            "spx_above_sma50_pct": mkt.spx_above_sma50_pct,
            "spx_above_sma200_pct": mkt.spx_above_sma200_pct,
            "ndx_above_sma50_pct": mkt.ndx_above_sma50_pct,
            "ndx_above_sma200_pct": mkt.ndx_above_sma200_pct,
        },
        "cross_market": mkt.cross_market_dict if mkt is not None else {},
        "macro_rates": {k: v for k, v in macro_latest.items() if k.startswith("DGS")},
        "macro_indicators": {k: v for k, v in macro_latest.items() if not k.startswith("DGS")},
    }
    projected = project_dict(full_market, selected_fields, always_keep=("view",))
    return envelope(
        status="ok" if (mkt is not None and macro_latest) else "partial",
        reason_code="OK" if (mkt is not None and macro_latest) else "PARTIAL_SECTION_COVERAGE",
        as_of=mkt.as_of if mkt is not None else as_of,
        known_at=latest_known,
        privacy_mode=ctx.privacy_mode,
        source=ctx.provider.provider_id,
        coverage=1.0 if (mkt is not None and macro_latest) else 0.5,
        data=projected,
    )


def _handle_get_earnings_call_evidence(args: Mapping[str, Any], ctx: McpContext) -> dict[str, Any]:
    mode = args["mode"]
    # Validate mode prerequisites BEFORE fetching any data.
    if mode != "catalog" and not args.get("symbol"):
        raise McpInputError(f"Argument 'symbol' is required when mode={mode!r}.")

    terms: list[str] = []
    if mode == "search":
        raw_q = (args.get("query") or "").strip()
        if not raw_q:
            raise McpInputError("Argument 'query' is required when mode='search'.")
        terms = [tok.strip('"').strip().lower() for tok in re.findall(r'"[^"]+"|\S+', raw_q) if tok.strip('"').strip()]
        if not terms:
            raise McpInputError("Search query must contain at least one non-empty search term.")

    as_of, cutoff, _start, _end = _resolve_clock(args, ctx.provider)

    if mode == "catalog":
        selected_fields = validate_fields(args.get("fields"), allowed=CALL_CATALOG_FIELDS)
        items: list[dict[str, Any]] = []
        latest_known: datetime | None = None
        for sym in ctx.provider.list_earnings_call_symbols(as_of=as_of, cutoff_instant=cutoff):
            turns = [
                t
                for t in ctx.provider.get_earnings_call_turns(sym, as_of=as_of, cutoff_instant=cutoff)
                if is_visible(t.event_time.date(), t.known_at, as_of=as_of, cutoff_instant=cutoff)
            ]
            if not turns:
                continue
            periods = sorted({t.period for t in turns})
            latest_evt = max(t.event_time for t in turns)
            latest_known = _max_instant(latest_known, max(t.known_at for t in turns))
            full_item = {
                "symbol": sym,
                "quarter_count": len(periods),
                "periods": periods,
                "latest_period": periods[-1],
                "latest_event_time": latest_evt.isoformat(),
                "total_turns": len(turns),
            }
            items.append(project_dict(full_item, selected_fields, always_keep=("symbol",)))
        fp = query_fingerprint(
            {
                "mode": "catalog",
                "as_of": as_of.isoformat(),
                "cutoff": cutoff.isoformat(),
                "fields": list(selected_fields) if selected_fields else None,
            }
        )
        page, next_cursor, total = paginate(
            items,
            tool="get_earnings_call_evidence",
            fingerprint=fp,
            limit=args["limit"],
            cursor=args.get("cursor"),
            privacy_mode=ctx.privacy_mode,
            secret_key=ctx.cursor_key,
        )
        return envelope(
            status="ok" if page else "empty",
            reason_code="OK" if page else "NO_TRANSCRIPTS_AVAILABLE",
            as_of=as_of,
            known_at=latest_known,
            privacy_mode=ctx.privacy_mode,
            source=ctx.provider.provider_id,
            coverage=1.0 if page else 0.0,
            data={"mode": "catalog", "total_count": total, "items": page},
            next_cursor=next_cursor,
        )

    try:
        symbol = normalize_symbol(args["symbol"])
    except ValueError as exc:
        raise McpInputError(str(exc), reason_code="INVALID_SYMBOL") from exc

    turns = [
        t
        for t in ctx.provider.get_earnings_call_turns(symbol, as_of=as_of, cutoff_instant=cutoff)
        if is_visible(t.event_time.date(), t.known_at, as_of=as_of, cutoff_instant=cutoff)
    ]
    if not turns:
        return envelope(
            status="empty",
            reason_code="NO_SNAPSHOT_AS_OF",
            as_of=as_of,
            privacy_mode=ctx.privacy_mode,
            source=ctx.provider.provider_id,
            coverage=0.0,
            data={"mode": mode, "symbol": symbol},
        )

    all_periods = sorted({t.period for t in turns})
    window_periods = set(all_periods[-args["max_quarters"] :])
    turns = [t for t in turns if t.period in window_periods]
    latest_known = max(t.known_at for t in turns)

    if mode == "quarters":
        selected_fields = validate_fields(args.get("fields"), allowed=CALL_QUARTER_FIELDS)
        quarters: list[dict[str, Any]] = []
        for period in sorted(window_periods):
            q_turns = [t for t in turns if t.period == period]
            full_q = {
                "period": period,
                "event_time": q_turns[0].event_time.isoformat(),
                "known_at": max(t.known_at for t in q_turns).isoformat(),
                "turn_count": len(q_turns),
                "sections": {
                    sec: sum(1 for t in q_turns if t.section == sec)
                    for sec in ("prepared_remarks", "Q&A", "operator")
                },
            }
            quarters.append(project_dict(full_q, selected_fields, always_keep=("period",)))
        fp = query_fingerprint(
            {
                "mode": "quarters",
                "symbol": symbol,
                "max_quarters": args["max_quarters"],
                "as_of": as_of.isoformat(),
                "cutoff": cutoff.isoformat(),
                "fields": list(selected_fields) if selected_fields else None,
            }
        )
        page, next_cursor, total = paginate(
            quarters,
            tool="get_earnings_call_evidence",
            fingerprint=fp,
            limit=args["limit"],
            cursor=args.get("cursor"),
            privacy_mode=ctx.privacy_mode,
            secret_key=ctx.cursor_key,
        )
        return envelope(
            status="ok" if page else "empty",
            reason_code="OK" if page else "NO_SNAPSHOT_AS_OF",
            as_of=as_of,
            known_at=latest_known,
            privacy_mode=ctx.privacy_mode,
            source=ctx.provider.provider_id,
            coverage=1.0 if page else 0.0,
            data={"mode": "quarters", "symbol": symbol, "total_count": total, "quarters": page},
            next_cursor=next_cursor,
        )

    selected_fields = validate_fields(args.get("fields"), allowed=CALL_TURN_FIELDS)
    period_filter = args["period"].strip()
    section_filter = args["section"]
    filtered = [
        t
        for t in turns
        if (period_filter == "all" or t.period == period_filter)
        and (section_filter == "all" or t.section == section_filter)
    ]

    rows: list[dict[str, Any]] = []
    for t in filtered:
        matched: list[str] = []
        if mode == "search":
            lower = t.text.lower()
            matched = [term for term in terms if term in lower]
            if not matched:
                continue
        full_row = {
            "symbol": symbol,
            "period": t.period,
            "event_time": t.event_time.isoformat(),
            "known_at": t.known_at.isoformat(),
            "section": t.section,
            "turn_index": t.turn_index,
            "speaker": t.speaker,
            "role": t.role,
            "text": t.text,
            "matched_terms": matched,
        }
        rows.append(project_dict(full_row, selected_fields, always_keep=("period", "turn_index")))

    fp = query_fingerprint(
        {
            "mode": mode,
            "symbol": symbol,
            "query": args.get("query"),
            "period": period_filter,
            "section": section_filter,
            "max_quarters": args["max_quarters"],
            "as_of": as_of.isoformat(),
            "cutoff": cutoff.isoformat(),
            "fields": list(selected_fields) if selected_fields else None,
        }
    )
    page, next_cursor, total = paginate(
        rows,
        tool="get_earnings_call_evidence",
        fingerprint=fp,
        limit=args["limit"],
        cursor=args.get("cursor"),
        privacy_mode=ctx.privacy_mode,
        secret_key=ctx.cursor_key,
    )
    key = "hits" if mode == "search" else "turns"
    return envelope(
        status="ok" if page else "empty",
        reason_code="OK" if page else "NO_MATCHING_EXCERPTS",
        as_of=as_of,
        known_at=latest_known,
        privacy_mode=ctx.privacy_mode,
        source=ctx.provider.provider_id,
        coverage=1.0 if page else 0.0,
        data={"mode": mode, "symbol": symbol, "total_count": total, key: page},
        next_cursor=next_cursor,
    )


def _handle_get_events(args: Mapping[str, Any], ctx: McpContext) -> dict[str, Any]:
    event_types = tuple(dict.fromkeys(args["event_types"]))
    want_signals = "signals" in event_types
    want_decisions = "decisions" in event_types
    warnings: list[str] = []

    # Authorize decisions-only privacy BEFORE resolving clocks.
    if want_decisions and ctx.privacy_mode is not PrivacyMode.PERSONAL:
        if not want_signals:
            return envelope(
                status="permission_denied",
                reason_code="REQUIRES_PERSONAL_PRIVACY_MODE",
                privacy_mode=ctx.privacy_mode,
                source=ctx.provider.provider_id,
                coverage=0.0,
                warnings=["Private decision events require privacy_mode=personal."],
                data=None,
            )
        warnings.append("Private decisions omitted under current privacy mode (requires personal).")
        want_decisions = False

    as_of, cutoff, start, end = _resolve_clock(args, ctx.provider)
    selected_fields = validate_fields(args.get("fields"), allowed=EVENT_FIELDS)
    side_filter = args["side"]
    allowed_tiers = {ActionTier(t) for t in args["action_tiers"]} if args.get("action_tiers") else None

    target_symbols: list[str] | None = None
    if args.get("symbols"):
        try:
            target_symbols = list(dict.fromkeys(normalize_symbol(s) for s in args["symbols"]))
        except ValueError as exc:
            raise McpInputError(str(exc), reason_code="INVALID_SYMBOL") from exc

    resolved_engine_id: str | None = None
    resolved_engine_version: str | None = None
    events: list[dict[str, Any]] = []
    latest_known: datetime | None = None
    signal_total = 0
    signal_usable = 0

    if want_signals:
        resolved_engine_id = args.get("engine_id") or ctx.config.signals.primary
        try:
            engine = ctx.registry.get(resolved_engine_id)
        except KeyError as exc:
            raise McpInputError(f"Unknown signal engine: {resolved_engine_id!r}", reason_code="UNKNOWN_ENGINE") from exc
        resolved_engine_version = engine.manifest.version

        # Determine sessions to evaluate strictly causally:
        # single session [end] when `start` is omitted, or all visible sessions in [start, end].
        eval_symbols = (
            target_symbols
            if target_symbols is not None
            else [inst.symbol for inst in ctx.provider.list_instruments(as_of=end)]
        )
        if start is None:
            session_cutoffs: list[tuple[date, datetime]] = [(end, min(cutoff, close_cutoff(end)))]
        else:
            session_map: dict[date, datetime] = {}
            for sym in eval_symbols:
                bars = filter_causal_bars(
                    ctx.provider.get_bars(sym, as_of=end, cutoff_instant=cutoff, start=start),
                    as_of=end,
                    cutoff_instant=cutoff,
                )
                for b in bars:
                    if start <= b.date <= end:
                        bound = min(cutoff, b.effective_known_at)
                        prev = session_map.get(b.date)
                        session_map[b.date] = bound if prev is None else max(prev, bound)
            if len(session_map) > MAX_EVENT_SESSIONS:
                raise McpInputError(
                    f"Requested date span covers {len(session_map)} sessions (max {MAX_EVENT_SESSIONS}); narrow start/end.",
                    reason_code="RANGE_TOO_LARGE",
                )
            session_cutoffs = sorted(session_map.items())

        for sess_day, sess_cutoff in session_cutoffs:
            board = ctx.runner.run_board(
                symbols=target_symbols,
                as_of=sess_day,
                cutoff_instant=sess_cutoff,
                privacy_mode=ctx.privacy_mode,
                primary_engine_id=resolved_engine_id,
                compare_engine_ids=(),
            )
            for ev in board.primary:
                if side_filter != "all" and ev.side.value != side_filter:
                    continue
                if allowed_tiers and ev.action_tier not in allowed_tiers:
                    continue
                if ev.coverage in (Coverage.UNAVAILABLE, Coverage.INAPPLICABLE) and allowed_tiers and ActionTier.QUIET not in allowed_tiers:
                    continue
                signal_total += 1
                if ev.coverage in (Coverage.COMPLETE, Coverage.PARTIAL, Coverage.INAPPLICABLE):
                    signal_usable += 1
                latest_known = _max_instant(latest_known, ev.cutoff_instant)
                clean = _sanitize_evaluation_dict(ev)
                full_row = {
                    "event_id": clean["event_id"],
                    "evaluation_id": clean["evaluation_id"],
                    "event_type": "signal",
                    "symbol": clean["symbol"],
                    "as_of": clean["as_of"],
                    "known_at": clean["cutoff_instant"],
                    "side": clean["side"],
                    "engine_id": clean["engine_id"],
                    "engine_version": clean["engine_version"],
                    "driver_id": clean["driver_id"],
                    "status": clean["status"],
                    "coverage": clean["coverage"],
                    "severity_rank": clean["severity_rank"],
                    "action_tier": clean["action_tier"],
                    "label": clean["label"],
                    "summary": clean["summary"],
                    "guidance": clean["guidance"],
                    "factors": clean["factors"],
                    "vetoes": clean["vetoes"],
                    "evidence": clean["evidence"],
                }
                events.append(project_dict(full_row, selected_fields, always_keep=("event_id", "event_type")))

    if want_decisions:
        sym_set = set(target_symbols) if target_symbols is not None else None
        raw_decisions = ctx.provider.get_decisions(
            as_of=end,
            cutoff_instant=cutoff,
            privacy_mode=ctx.privacy_mode,
            start=start,
        )
        for dec in raw_decisions:
            if not is_visible(dec.session, dec.known_at, as_of=end, cutoff_instant=cutoff):
                continue
            if sym_set is not None and normalize_symbol(dec.symbol) not in sym_set:
                continue
            if side_filter != "all" and dec.side != side_filter:
                continue
            if args.get("engine_id") and dec.engine_id != args["engine_id"]:
                continue
            if start is not None and dec.session < start:
                continue
            latest_known = _max_instant(latest_known, dec.known_at)
            full_row = {
                "event_id": dec.event_id,
                "decision_id": dec.decision_id,
                "event_type": "decision",
                "symbol": dec.symbol,
                "as_of": dec.session.isoformat(),
                "known_at": dec.known_at.isoformat(),
                "side": dec.side,
                "engine_id": dec.engine_id,
                "decision": dec.decision,
                "note": dec.note,
            }
            events.append(project_dict(full_row, selected_fields, always_keep=("event_id", "event_type")))

    fp = query_fingerprint(
        {
            "event_types": list(event_types),
            "symbols": target_symbols,
            "engine_id": resolved_engine_id,
            "engine_version": resolved_engine_version,
            "side": side_filter,
            "action_tiers": sorted(args.get("action_tiers") or ()),
            "start": start.isoformat() if start else None,
            "end": end.isoformat(),
            "cutoff": cutoff.isoformat(),
            "fields": list(selected_fields) if selected_fields else None,
        }
    )
    page, next_cursor, total = paginate(
        events,
        tool="get_events",
        fingerprint=fp,
        limit=args["limit"],
        cursor=args.get("cursor"),
        privacy_mode=ctx.privacy_mode,
        secret_key=ctx.cursor_key,
    )
    if signal_total > 0 and not want_decisions:
        sig_cov = signal_usable / signal_total
    else:
        sig_cov = 1.0 if page else 0.0

    if warnings:
        status, reason, cov = ("partial" if page else "empty"), "PARTIAL_PRIVACY_SCOPE", (0.5 * sig_cov if page else 0.0)
    elif not page:
        status, reason, cov = "empty", "NO_MATCHING_EVENTS", 0.0
    elif sig_cov == 0.0:
        status, reason, cov = "empty", "NO_SNAPSHOT_AS_OF", 0.0
    elif sig_cov < 1.0:
        status, reason, cov = "partial", "PARTIAL_EVALUATION_COVERAGE", sig_cov
    else:
        status, reason, cov = "ok", "OK", 1.0
    return envelope(
        status=status,
        reason_code=reason,
        as_of=end,
        known_at=latest_known,
        privacy_mode=ctx.privacy_mode,
        source=ctx.provider.provider_id,
        coverage=cov,
        warnings=warnings,
        data={"total_count": total, "events": page},
        next_cursor=next_cursor,
    )


_HANDLERS = {
    "get_data_status": _handle_get_data_status,
    "list_instruments": _handle_list_instruments,
    "get_time_series": _handle_get_time_series,
    "get_fundamentals": _handle_get_fundamentals,
    "get_portfolio": _handle_get_portfolio,
    "get_research": _handle_get_research,
    "get_earnings_call_evidence": _handle_get_earnings_call_evidence,
    "get_events": _handle_get_events,
}


def call_tool(name: str, arguments: Any, ctx: McpContext) -> dict[str, Any]:
    """Validate arguments and dispatch one read-only MCP tool returning a uniform sanitized envelope."""
    if not isinstance(name, str) or name not in TOOL_SCHEMA_MAP:
        return envelope(
            status="invalid_arguments",
            reason_code="UNKNOWN_TOOL",
            privacy_mode=ctx.privacy_mode,
            source=ctx.provider.provider_id,
            coverage=0.0,
            warnings=["Unknown MCP tool requested."],
            data=None,
        )
    try:
        validated = validate_arguments(TOOL_SCHEMA_MAP[name], arguments)
        return _HANDLERS[name](validated, ctx)
    except McpInputError as exc:
        return envelope(
            status="invalid_arguments",
            reason_code=exc.reason_code,
            privacy_mode=ctx.privacy_mode,
            source=ctx.provider.provider_id,
            coverage=0.0,
            warnings=[str(exc)],
            data=None,
        )
    except Exception:
        # Never leak internal paths, host details, or raw exception messages over MCP.
        return envelope(
            status="unavailable",
            reason_code="INTERNAL_TOOL_ERROR",
            privacy_mode=ctx.privacy_mode,
            source=ctx.provider.provider_id,
            coverage=0.0,
            warnings=["Internal data source error."],
            data=None,
        )
