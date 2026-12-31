"""Rich read-only, strictly PIT and privacy-enforced view builders for the 8-panel Slopberg Web Terminal."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict, deque
from datetime import date, datetime, timedelta
from itertools import groupby
import json
from math import isfinite, prod, sin, sqrt
import os
from pathlib import Path
import re
from statistics import fmean, stdev
from typing import Any, Callable, Iterator, Mapping, Sequence

from slopberg.core.instruments import AssetClass, Instrument, normalize_symbol
from slopberg.core.pit import (
    SECTOR_ETFS, Bar, MacroPoint, MarketRiskSnapshot, close_cutoff, filter_causal_bars, is_visible,
    parse_instant, parse_iso_date,
)
from slopberg.core.market_analytics import (
    compute_cross_asset_linkages,
    compute_policy_rate,
    compute_rate_regime,
    compute_usd_richness,
    series_cadence_stats,
)
from slopberg.core.privacy import PrivacyMode
from slopberg.core.trend_monitor import build_systematic_triggers
from slopberg.mcp import McpContext
from slopberg.signals.runner import evaluation_sort_key

CallMcpFn = Callable[[str, dict[str, Any]], dict[str, Any]]
CallMcpTrailingFn = Callable[..., dict[str, Any]]

DEFAULT_COMPANY_BARS = 260
_TRADING_DAYS_PER_YEAR = 252.0
_SCAN_BATCH_SIZE = 25

_CORE_MACRO_SERIES: tuple[str, ...] = (
    "DGS10",
    "DGS2",
    "DGS3MO",
    "T10Y2Y",
    "CPI_YOY",
    "CPIAUCSL",
    "UNRATE",
    "VIXCLS",
)


def _reject_non_finite(token: str) -> Any:
    raise ValueError(f"Non-finite JSON constant not allowed: {token!r}")


def _is_finite_number(val: Any) -> bool:
    if not isinstance(val, (int, float)) or isinstance(val, bool):
        return False
    try:
        return isfinite(float(val))
    except OverflowError:
        return False


def _as_float(val: Any) -> float | None:
    return float(val) if _is_finite_number(val) else None


def _as_str(val: Any, max_len: int = 2000) -> str | None:
    if not isinstance(val, str):
        return None
    s = val.strip()
    return s[:max_len] if s else None


_MAX_OPTIONAL_JSON_BYTES = 5 * 1024 * 1024
_MAX_JSON_DEPTH = 32


def _has_non_finite(obj: Any, *, _depth: int = 0) -> bool:
    if _depth > _MAX_JSON_DEPTH:
        return True
    if isinstance(obj, bool) or obj is None or isinstance(obj, str):
        return False
    if isinstance(obj, int):
        # Reject absurdly oversized integers that could fail float conversion or DoS serialization
        return obj.bit_length() > 1024
    if isinstance(obj, float):
        return not isfinite(obj)
    if isinstance(obj, list):
        return any(_has_non_finite(item, _depth=_depth + 1) for item in obj)
    if isinstance(obj, dict):
        return any(_has_non_finite(v, _depth=_depth + 1) for v in obj.values())
    return False


def _safe_shift_date(base: date, days: int) -> date:
    ordinal = base.toordinal() + days
    min_ord = date.min.toordinal()
    max_ord = date.max.toordinal()
    return date.fromordinal(max(min_ord, min(max_ord, ordinal)))


def _parse_optional_date(raw: Any) -> date | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        return parse_iso_date(text[:10])
    except ValueError:
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            return dt.date()
        except ValueError:
            return None


def _read_optional_local_json(ctx: McpContext, filename: str) -> Any | None:
    """Safely read an allowlisted regular JSON file inside `data_dir` (never following symlinks)."""
    data_dir = getattr(ctx.provider, "data_dir", None)
    if not isinstance(data_dir, Path):
        return None
    raw_path = data_dir / filename
    try:
        # Block symlinks so an in-directory alias (e.g. liquidity.json -> watchlist.json) cannot leak data.
        if raw_path.is_symlink():
            return None
        resolved_dir = data_dir.resolve()
        candidate = raw_path.resolve()
        if not candidate.is_relative_to(resolved_dir) or not candidate.is_file():
            return None
        if candidate.stat().st_size > _MAX_OPTIONAL_JSON_BYTES:
            return None
        parsed = json.loads(candidate.read_text(encoding="utf-8"), parse_constant=_reject_non_finite)
    except (OSError, ValueError, json.JSONDecodeError, RecursionError):
        return None
    try:
        if _has_non_finite(parsed):
            return None
    except RecursionError:
        return None
    return parsed


def _call_mcp_all_pages(
    call_mcp: CallMcpFn,
    tool_name: str,
    base_args: dict[str, Any],
    *,
    list_key: str,
    page_limit: int = 200,
    max_pages: int = 200,
) -> tuple[dict[str, Any], list[dict[str, Any]], bool]:
    """Exhaust cursor pagination on an MCP list endpoint before aggregating totals."""
    args = {**base_args, "limit": page_limit}
    first = call_mcp(tool_name, args)
    if first.get("status") not in ("ok", "partial") or not isinstance(first.get("data"), dict):
        return first, [], False
    rows = list(first["data"].get(list_key) or [])
    cursor = first.get("next_cursor")
    pages = 1
    while cursor and pages < max_pages:
        nxt = call_mcp(tool_name, {**args, "cursor": cursor})
        if nxt.get("status") not in ("ok", "partial") or not isinstance(nxt.get("data"), dict):
            break
        rows.extend(nxt["data"].get(list_key) or [])
        cursor = nxt.get("next_cursor")
        pages += 1
    return first, rows, bool(cursor)


def _rolling_sma(values: Sequence[float], window: int) -> list[float | None]:
    out: list[float | None] = []
    running = 0.0
    for idx, val in enumerate(values):
        running += val
        if idx >= window:
            running -= values[idx - window]
        if idx + 1 >= window:
            out.append(round(running / window, 4))
        else:
            out.append(None)
    return out


def _rolling_wilder_rsi(values: Sequence[float], period: int = 14) -> list[float | None]:
    """Compute rolling Wilder RSI matching `slopberg.signals.builtins.value_momentum.wilder_rsi`."""
    n = len(values)
    if n == 0:
        return []
    out: list[float | None] = [None] * n
    if n < period + 1:
        return out

    gains: list[float] = []
    losses: list[float] = []
    for idx in range(1, period + 1):
        delta = values[idx] - values[idx - 1]
        gains.append(max(delta, 0.0))
        losses.append(max(-delta, 0.0))

    avg_gain = fmean(gains)
    avg_loss = fmean(losses)

    def _rsi_from(ag: float, al: float) -> float:
        if al == 0.0:
            return 100.0 if ag > 0.0 else 50.0
        rs = ag / al
        return round(100.0 - (100.0 / (1.0 + rs)), 2)

    out[period] = _rsi_from(avg_gain, avg_loss)
    for idx in range(period + 1, n):
        delta = values[idx] - values[idx - 1]
        avg_gain = (avg_gain * (period - 1) + max(delta, 0.0)) / period
        avg_loss = (avg_loss * (period - 1) + max(-delta, 0.0)) / period
        out[idx] = _rsi_from(avg_gain, avg_loss)
    return out


def _calc_ols_beta(
    port_rets: Sequence[float], bench_rets: Sequence[float], *, min_obs: int,
) -> float | None:
    """OLS slope with an intercept, for paired daily returns in decimal units."""
    if len(bench_rets) < min_obs:
        return None
    mean_b, mean_p = fmean(bench_rets), fmean(port_rets)
    var_b = fmean((b - mean_b) ** 2 for b in bench_rets)
    if var_b <= 1e-12:
        return None
    cov = fmean((p - mean_p) * (b - mean_b) for p, b in zip(port_rets, bench_rets, strict=True))
    return cov / var_b


def _portfolio_betas(points: Sequence[Mapping[str, Any]]) -> dict[str, float | int | None]:
    # Strictly consecutive benchmark-aligned beta (reset on any missing benchmark observation)
    bench_daily: list[float] = []
    port_aligned: list[float] = []
    prev_b: float | None = None
    for pt in points:
        b_cum = pt.get("benchmark_cumulative_return_pct")
        p_ret = pt.get("daily_return_pct")
        if _is_finite_number(b_cum):
            b_lvl = 1.0 + float(b_cum) / 100.0
            if prev_b is not None and prev_b > 0 and _is_finite_number(p_ret):
                bench_daily.append(b_lvl / prev_b - 1.0)
                port_aligned.append(float(p_ret) / 100.0)
            prev_b = b_lvl
        else:
            prev_b = None

    beta_vs_bench = _calc_ols_beta(port_aligned, bench_daily, min_obs=15)
    up_port, up_bench, down_port, down_bench = [], [], [], []
    for p, b in zip(port_aligned, bench_daily):
        if b > 0:
            up_port.append(p)
            up_bench.append(b)
        elif b < 0:
            down_port.append(p)
            down_bench.append(b)

    return {
        "beta_vs_benchmark": round(beta_vs_bench, 2) if beta_vs_bench is not None else None,
        "beta_rolling_63d": _calc_ols_beta(port_aligned[-63:], bench_daily[-63:], min_obs=63),
        "beta_rolling_252d": _calc_ols_beta(port_aligned[-252:], bench_daily[-252:], min_obs=252),
        "upside_beta": _calc_ols_beta(up_port, up_bench, min_obs=10),
        "downside_beta": _calc_ols_beta(down_port, down_bench, min_obs=10),
        "upside_days": len(up_bench),
        "downside_days": len(down_bench),
    }


def _compute_portfolio_risk_metrics(
    points: Sequence[Mapping[str, Any]],
    *,
    rf_annual: float,
    rf_label: str,
    rf_label_en: str,
    rf_source: str,
) -> dict[str, Any]:
    betas = _portfolio_betas(points)
    if len(points) < 20:
        return {
            **betas,
            "status": "insufficient_history",
            "observations": len(points),
            "minimum_observations": 20,
            "risk_free_rate_used": round(rf_annual, 6),
            "risk_free_label": rf_label,
            "risk_free_label_en": rf_label_en,
            "risk_free_source": rf_source,
        }

    daily_rets = [
        float(p["daily_return_pct"]) / 100.0
        for p in points[1:]
        if _is_finite_number(p.get("daily_return_pct"))
    ]
    if len(daily_rets) < 15:
        return {
            **betas,
            "status": "insufficient_history",
            "observations": len(daily_rets),
            "minimum_observations": 15,
            "risk_free_rate_used": round(rf_annual, 6),
            "risk_free_label": rf_label,
            "risk_free_label_en": rf_label_en,
            "risk_free_source": rf_source,
        }

    first_nav = float(points[0]["nav_index"])
    last_nav = float(points[-1]["nav_index"])
    years = max(len(daily_rets) / _TRADING_DAYS_PER_YEAR, 1.0 / _TRADING_DAYS_PER_YEAR)
    ann_ret = ((last_nav / first_nav) ** (1.0 / years) - 1.0) if first_nav > 0 and last_nav > 0 else 0.0

    # Consistent daily arithmetic excess returns for Sharpe and Sortino
    rf_daily = rf_annual / _TRADING_DAYS_PER_YEAR
    excess = [r - rf_daily for r in daily_rets]
    mean_excess = fmean(excess)
    vol_daily = stdev(daily_rets) if len(daily_rets) >= 2 else 0.0
    ann_vol = vol_daily * sqrt(_TRADING_DAYS_PER_YEAR)
    ex_vol_daily = stdev(excess) if len(excess) >= 2 else 0.0
    sharpe = (mean_excess / ex_vol_daily) * sqrt(_TRADING_DAYS_PER_YEAR) if ex_vol_daily > 1e-12 else None

    downside_sq = [min(0.0, e) ** 2 for e in excess]
    down_dev_daily = sqrt(fmean(downside_sq)) if downside_sq else 0.0
    sortino = (mean_excess / down_dev_daily) * sqrt(_TRADING_DAYS_PER_YEAR) if down_dev_daily > 1e-12 else None

    # Exact peak-to-trough max drawdown and recovery status
    peak_nav = float(points[0]["nav_index"])
    peak_day = str(points[0]["as_of"])
    max_dd = 0.0
    dd_peak_day = peak_day
    dd_trough_day = peak_day
    dd_trough_idx = 0
    dd_peak_nav = peak_nav

    for idx, pt in enumerate(points):
        nav = float(pt["nav_index"])
        day = str(pt["as_of"])
        if nav > peak_nav:
            peak_nav = nav
            peak_day = day
        dd = (nav / peak_nav - 1.0) if peak_nav > 0 else 0.0
        if dd < max_dd:
            max_dd = dd
            dd_peak_day = peak_day
            dd_trough_day = day
            dd_trough_idx = idx
            dd_peak_nav = peak_nav

    recovered_date: str | None = None
    if max_dd < 0:
        for pt in points[dd_trough_idx + 1 :]:
            if float(pt["nav_index"]) >= dd_peak_nav - 1e-6:
                recovered_date = str(pt["as_of"])
                break

    return {
        "status": "available",
        "observations": len(daily_rets),
        "period_start": str(points[0]["as_of"]),
        "period_end": str(points[-1]["as_of"]),
        "annualized_return": round(ann_ret, 6),
        "annualized_volatility": round(ann_vol, 6),
        "sharpe_ratio": round(sharpe, 2) if sharpe is not None else None,
        "sortino_ratio": round(sortino, 2) if sortino is not None else None,
        **betas,
        "max_drawdown": round(max_dd, 6),
        "peak_date": dd_peak_day,
        "trough_date": dd_trough_day,
        "recovered": recovered_date is not None if max_dd < 0 else True,
        "recovered_date": recovered_date,
        "risk_free_rate_used": round(rf_annual, 6),
        "risk_free_label": rf_label,
        "risk_free_label_en": rf_label_en,
        "risk_free_source": rf_source,
    }


def _extract_cross_metric(cross: Mapping[str, Any], *keys: str) -> dict[str, float | None]:
    """Read either flat numeric cross-market fields or structured nested dicts ({value, change_5d_pct, change_20d_pct})."""
    for key in keys:
        if key not in cross:
            continue
        raw = cross.get(key)
        if _is_finite_number(raw):
            return {"value": float(raw), "change_5d_pct": None, "change_20d_pct": None, "change_5d_bp": None}
        if isinstance(raw, Mapping):
            val = _as_float(raw.get("value"))
            if val is not None:
                return {
                    "value": val,
                    "change_5d_pct": _as_float(raw.get("change_5d_pct")),
                    "change_20d_pct": _as_float(raw.get("change_20d_pct")),
                    "change_5d_bp": _as_float(raw.get("change_5d_bp")),
                }
    return {"value": None, "change_5d_pct": None, "change_20d_pct": None, "change_5d_bp": None}


def _market_snapshots(ctx: McpContext, day: date, cutoff: datetime) -> list[MarketRiskSnapshot]:
    """Read history when supported, retaining the five-session lookup for older providers."""
    history = getattr(ctx.provider, "get_market_risk_history", None)
    if callable(history):
        try:
            return [
                snap for snap in history(as_of=day, cutoff_instant=cutoff, limit=130)
                if is_visible(snap.as_of, snap.known_at, as_of=day, cutoff_instant=cutoff)
            ]
        except (NotImplementedError, OSError, ValueError):
            pass
    snapshots = []
    session = day
    for _ in range(15):
        try:
            snap = ctx.provider.get_market_risk(as_of=session, cutoff_instant=cutoff)
        except (NotImplementedError, OSError, ValueError):
            break
        if snap is not None and is_visible(snap.as_of, snap.known_at, as_of=session, cutoff_instant=cutoff):
            snapshots.append(snap)
            session = snap.as_of
        if len(snapshots) == 6 or session == date.min:
            break
        session -= timedelta(days=1)
    return snapshots[::-1]


def _vix_history(
    snapshots: Sequence[MarketRiskSnapshot], macro: Sequence[MacroPoint], spy: Mapping[str, float],
) -> list[dict[str, Any]]:
    """Join only same-session observations. Later visible revisions replace earlier ones."""
    by_day: dict[str, dict[str, Any]] = {}
    for obs in sorted(macro, key=lambda p: (p.observation_date, p.known_at, p.revision)):
        day = obs.observation_date.isoformat()
        by_day[day] = {"date": day, "vix": obs.value}
    for snap in snapshots:
        day = snap.as_of.isoformat()
        vix = snap.vix if snap.vix is not None else by_day.get(day, {}).get("vix")
        if vix is None:
            continue
        point = {"date": day, "vix": vix}
        ratio = snap.vix_term_ratio
        if snap.vix3m is not None:
            point["vix3m"] = snap.vix3m
            if ratio is None:
                ratio = _as_float(vix / snap.vix3m)
        if ratio is not None:
            point["ratio"] = ratio
        by_day[day] = point
    series = [by_day[key] for key in sorted(by_day)[-126:]]
    for pt in series:
        if pt["date"] in spy:
            pt["spx"] = round(spy[pt["date"]] * 10, 2)
    return series


def _recent_vix_inversion(series: Sequence[Mapping[str, Any]], spy: Mapping[str, float]) -> bool:
    """Count missing term observations as sessions when SPY is present. Bound sparse data to two weeks."""
    if not series:
        return False
    day = series[-1]["date"]
    earliest = _safe_shift_date(parse_iso_date(day), -14).isoformat()
    ratios = {pt["date"]: pt.get("ratio") for pt in series[-6:-1]}
    sessions = set(ratios).union(d for d in spy if earliest <= d < day)
    return any(d >= earliest and (ratios.get(d) or 0) >= 1.0 for d in sorted(sessions)[-5:])


def _vix_streak_meta(series: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Compute current contango/inversion streak and most recent regime flip."""
    dated = [(str(pt["date"]), float(pt["ratio"])) for pt in series if _is_finite_number(pt.get("ratio"))]
    if not dated:
        return {"state_zh": None, "state_en": None, "streak_sessions": 0, "streak_start": None, "latest_change": None}
    state_of = lambda r: "inverted" if r >= 1.0 else "contango"
    labels = {"inverted": ("倒挂", "Inverted"), "contango": ("升水", "Contango")}
    cur_state = state_of(dated[-1][1])
    streak_start = dated[-1][0]
    streak_sessions = 1
    latest_change: dict[str, Any] | None = None
    for idx in range(len(dated) - 2, -1, -1):
        st = state_of(dated[idx][1])
        if st == cur_state:
            streak_sessions += 1
            streak_start = dated[idx][0]
        else:
            b_zh, b_en = labels[st]
            a_zh, a_en = labels[cur_state]
            latest_change = {
                "day": dated[idx + 1][0],
                "before_zh": b_zh,
                "after_zh": a_zh,
                "before_en": b_en,
                "after_en": a_en,
            }
            break
    s_zh, s_en = labels[cur_state]
    return {
        "state_zh": s_zh,
        "state_en": s_en,
        "streak_sessions": streak_sessions,
        "streak_start": streak_start,
        "latest_change": latest_change,
    }


def _load_visible_macro_tape(
    ctx: McpContext,
    series_id: str,
    resolved_day: date,
    cutoff: datetime,
    *,
    as_bp: bool = False,
) -> list[tuple[date, float]]:
    try:
        raw = ctx.provider.get_macro_series(series_id, as_of=resolved_day, cutoff_instant=cutoff)
    except (NotImplementedError, OSError, ValueError):
        return []
    by_day: dict[date, float] = {}
    for pt in sorted(raw, key=lambda p: (p.observation_date, p.known_at, p.revision)):
        if not is_visible(pt.observation_date, pt.known_at, as_of=resolved_day, cutoff_instant=cutoff):
            continue
        val = _as_float(pt.value)
        if val is None:
            continue
        if as_bp and str(pt.unit or "").strip().lower() not in {"bp", "bps", "basis points", "basis_points"}:
            val = round(val * 100.0, 6)
        by_day[pt.observation_date] = val
    return sorted(by_day.items())


def _credit_conditions(
    macro: Mapping[str, Mapping[str, Any]],
    snapshot: MarketRiskSnapshot | None,
    *,
    ctx: McpContext | None = None,
    resolved_day: date | None = None,
    cutoff: datetime | None = None,
    snapshots: Sequence[MarketRiskSnapshot] = (),
    spy_ret_5d_pct: float | None = None,
    macro_tapes: Mapping[str, Sequence[tuple[date, float]]] | None = None,
) -> dict[str, Any]:
    def to_bp(value: float, unit: Any) -> float:
        if str(unit or "").strip().lower() in {"bp", "bps", "basis points", "basis_points"}:
            return value
        return round(value * 100.0, 6)

    def spread_bp(series: str, fallback: float | None) -> float | None:
        point = macro.get(series, {})
        value = _as_float(point.get("value"))
        if value is None:
            return fallback
        return _as_float(to_bp(value, point.get("unit", "")))

    def get_tape(series_id: str, *, as_bp: bool = False) -> list[tuple[date, float]]:
        if macro_tapes and series_id in macro_tapes:
            raw_tape = list(macro_tapes[series_id])
            if as_bp and raw_tape and max(abs(v) for _, v in raw_tape[-5:]) < 40.0:
                return [(d, round(v * 100.0, 6)) for d, v in raw_tape]
            return raw_tape
        if ctx is None or resolved_day is None or cutoff is None:
            return []
        return _load_visible_macro_tape(ctx, series_id, resolved_day, cutoff, as_bp=as_bp)

    hy = spread_bp("BAMLH0A0HYM2", snapshot.hy_oas_bp if snapshot else None)
    ig = spread_bp("BAMLC0A0CM", snapshot.ig_oas_bp if snapshot else None)
    nfci = _as_float(macro.get("NFCI", {}).get("value"))
    if nfci is None and snapshot:
        nfci = snapshot.nfci
    move_tape_macro = get_tape("MOVE", as_bp=False)
    move_tape_snap = [(s.as_of, float(s.move_index)) for s in snapshots if _is_finite_number(s.move_index)]
    move_tape = move_tape_macro if len(move_tape_macro) >= len(move_tape_snap) else move_tape_snap
    move_val = snapshot.move_index if snapshot else (move_tape[-1][1] if move_tape else None)

    hy_stats = series_cadence_stats(get_tape("BAMLH0A0HYM2", as_bp=True), is_spread_bp=True)
    ig_stats = series_cadence_stats(get_tape("BAMLC0A0CM", as_bp=True), is_spread_bp=True)
    nfci_stats = series_cadence_stats(get_tape("NFCI", as_bp=False), is_spread_bp=False)
    move_stats = series_cadence_stats(move_tape, is_spread_bp=False)

    hy_5d = hy_stats["change_5d"]
    ig_5d = ig_stats["change_5d"]
    move_5d_pct = move_stats["change_5d_pct"]
    pct_5y_high = any((s["percentile_5y"] or 0.0) >= 80.0 for s in (hy_stats, ig_stats))

    if hy is None and ig is None and move_val is None and nfci is None:
        tone, status, zh, en = "muted", "unavailable", "高收益债利差暂缺", "HY unavailable"
    elif (
        (hy is not None and hy >= 550.0)
        or (hy_5d is not None and hy_5d >= 30.0)
        or (ig_5d is not None and ig_5d >= 15.0)
        or pct_5y_high
        or (move_val is not None and move_val >= 120.0 and (move_5d_pct or 0.0) >= 10.0)
    ):
        tone, status = "alert", "credit_stress"
        zh, en = "信用利差走阔或债市波动抬升", "Credit Stress / Widening"
    elif (
        spy_ret_5d_pct is not None
        and spy_ret_5d_pct <= -1.0
        and hy_5d is not None
        and hy_5d < 0.0
        and (ig_5d is None or ig_5d < 0.0)
    ):
        tone, status = "calm", "unconfirmed_panic"
        zh, en = "股市回落但信用利差收窄（暂未确认恐慌）", "Unconfirmed Panic (Spreads Tighter)"
    elif (hy is not None and hy >= 400.0) or (nfci is not None and nfci > 0.0):
        tone, status = "watch", "watch"
        zh, en = "观察", "Watch"
    elif hy is None:
        tone, status = "muted", "partial"
        zh, en = "高收益债利差暂缺", "HY unavailable"
    else:
        tone, status = "calm", "calm"
        zh, en = "信用利差与债市波动平稳", "Calm"

    return {
        "hy_oas_bp": hy,
        "ig_oas_bp": ig,
        "nfci": nfci,
        "move_index": move_val,
        "hy_detail": {"change_5d_bp": hy_5d, "percentile_3y": hy_stats["percentile_3y"], "percentile_5y": hy_stats["percentile_5y"], "as_of": hy_stats["as_of"]},
        "ig_detail": {"change_5d_bp": ig_5d, "percentile_3y": ig_stats["percentile_3y"], "percentile_5y": ig_stats["percentile_5y"], "as_of": ig_stats["as_of"]},
        "move_detail": {"change_5d_pts": move_stats["change_5d"], "change_5d_pct": move_5d_pct, "percentile_3y": move_stats["percentile_3y"], "percentile_5y": move_stats["percentile_5y"], "as_of": move_stats["as_of"]},
        "nfci_detail": {
            "change_5d": nfci_stats["change_5d"],
            "percentile_3y": nfci_stats["percentile_3y"],
            "percentile_5y": nfci_stats["percentile_5y"],
            "as_of": nfci_stats["as_of"],
            "regime": ("tight" if nfci > 0 else "loose") if nfci is not None else None,
        },
        "confirmation_status": status,
        "posture": tone,
        "tone": tone,
        "summary_zh": zh,
        "summary_en": en,
    }


_SECTOR_WINDOWS = (5, 20, 60)
_DEMO_SECTOR_EXCESS = {
    "XLK": (0.8, 3.2, 5.1), "XLF": (-0.3, 1.4, 2.3), "XLV": (0.2, -1.6, -3.1),
    "XLY": (0.5, 0.9, -1.2), "XLP": (-0.4, -2.1, -2.8), "XLE": (1.3, -0.6, 3.8),
    "XLI": (-0.1, 1.7, 1.1), "XLB": (-0.7, -1.1, 0.6), "XLU": (0.4, -0.8, -4.1),
    "XLRE": (-1.1, -2.6, -1.9), "XLC": (0.6, 2.3, 4.5),
}


def _sector_row(symbol: str, values: Mapping[str, Any]) -> dict[str, Any]:
    zh, en = SECTOR_ETFS[symbol]
    row = {"symbol": symbol, "name_zh": zh, "name_en": en}
    for n in _SECTOR_WINDOWS:
        for key in (f"ret_{n}d_pct", f"excess_{n}d_pct"):
            row[key] = values.get(key)
    return row


def _sector_strength(
    ctx: McpContext, day: date, cutoff: datetime, spy: Mapping[str, float], snapshot: MarketRiskSnapshot | None,
) -> list[dict[str, Any]]:
    rows = []
    for symbol in SECTOR_ETFS:
        try:
            raw = ctx.provider.get_bars(symbol, as_of=day, cutoff_instant=cutoff)
            bars = filter_causal_bars(raw, as_of=day, cutoff_instant=cutoff)
        except (NotImplementedError, OSError, ValueError):
            continue
        if not bars:
            continue
        row = _sector_row(symbol, {})
        end = bars[-1]
        spy_end = spy.get(end.date.isoformat())
        for n in _SECTOR_WINDOWS:
            ret = excess = None
            if len(bars) > n:
                start = bars[-n - 1]
                ret = _as_float((end.close / start.close - 1) * 100)
                # Missing benchmark endpoints never shift a comparison to another session.
                spy_start = spy.get(start.date.isoformat())
                if ret is not None and spy_start and spy_end:
                    excess = _as_float(ret - (spy_end / spy_start - 1) * 100)
            row[f"ret_{n}d_pct"] = round(ret, 6) if ret is not None else None
            row[f"excess_{n}d_pct"] = round(excess, 6) if excess is not None else None
        rows.append(row)

    if not rows and snapshot:
        rows = [_sector_row(str(item["symbol"]), item) for item in snapshot.sector_strength]
    if not rows and ctx.provider.provider_id == "demo" and spy:
        # Anchor all simulated sectors to the same visible demo benchmark over each horizon.
        closes = list(spy.values())
        for symbol, offsets in _DEMO_SECTOR_EXCESS.items():
            row = _sector_row(symbol, {})
            for n, offset in zip(_SECTOR_WINDOWS, offsets):
                if len(closes) > n:
                    row[f"ret_{n}d_pct"] = round((closes[-1] / closes[-n - 1] - 1) * 100 + offset, 6)
                    row[f"excess_{n}d_pct"] = offset
            rows.append(row)

    def rank(row: dict[str, Any]) -> tuple[float, float, str]:
        excess, ret = row["excess_20d_pct"], row["ret_20d_pct"]
        return (-excess if excess is not None else float("inf"),
                -ret if ret is not None else float("inf"), row["symbol"])

    return sorted(rows, key=rank)


def _classify_vix_regime(
    vix_val: float | None, ratio: float | None, *, prior_inverted: bool = False
) -> tuple[str, str, str]:
    """Single source of truth for VIX term-structure regime classification and UI rules."""
    if vix_val is None or ratio is None:
        return "暂缺", "Unavailable", "muted"
    if ratio >= 1.0 and vix_val >= 25.0:
        return "近端冲击（倒挂）", "Front-End Spike", "alert"
    if ratio >= 1.0:
        return "期限倒挂", "Inverted", "alert"
    if prior_inverted:
        return "回落修复观察", "Post-Spike Unwind", "watch"
    if vix_val >= 16.0 or ratio >= 0.90:
        return "警戒边缘", "Watch Boundary", "watch"
    return "平静升水", "Calm Contango", "calm"


_VIX_RULES: list[dict[str, str]] = [
    {
        "name_zh": "平静升水",
        "name_en": "Calm Contango",
        "criteria": "VIX < 16 & R < 0.90",
        "note_zh": "波动环境平稳，维持正常仓位节奏，留意盈利仓位止盈保护。",
        "note_en": "Calm volatility backdrop; maintain normal pacing and protect winners.",
    },
    {
        "name_zh": "警戒边缘",
        "name_en": "Watch Boundary",
        "criteria": "(VIX ≥ 16 或 R ≥ 0.90) & R < 1.00",
        "note_zh": "波动中枢抬升或期限走平，控制杠杆与追高仓位，结合个股价格结构判断。",
        "note_en": "Elevated vol or flattening term structure; restrain leverage and avoid chasing.",
    },
    {
        "name_zh": "期限倒挂",
        "name_en": "Inverted",
        "criteria": "R ≥ 1.00 & VIX < 25",
        "note_zh": "近端隐含波动已高于远端，市场进入事件防御期，减少新增高贝塔暴露。",
        "note_en": "Front-month vol exceeds 3M vol; reduce incremental high-beta risk.",
    },
    {
        "name_zh": "近端冲击",
        "name_en": "Front-End Spike",
        "criteria": "R ≥ 1.00 & VIX ≥ 25",
        "note_zh": "高波动叠加倒挂，暂停加杠杆与追高，等待冲击充分消化。",
        "note_en": "Acute vol shock with inversion; pause new leverage until pressure eases.",
    },
    {
        "name_zh": "回落修复观察",
        "name_en": "Post-Spike Unwind",
        "criteria": "R < 1.00 & max(R[t−5…t−1]) ≥ 1.00",
        "note_zh": "期限结构脱离倒挂后，待大盘均线结构企稳再分批复核配置机会。",
        "note_en": "Once term structure exits inversion, wait for index stabilization before adding risk.",
    },
]


def _derive_cpi_yoy(points: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Match PIT-visible monthly index observations by calendar month, even across gaps."""
    levels: dict[tuple[int, int], tuple[float, str | None]] = {}
    history: list[dict[str, Any]] = []
    for point in points:
        day = _parse_optional_date(point.get("date"))
        current = _as_float(point.get("value"))
        if day is None or current is None:
            continue
        known_at = point.get("known_at")
        levels[day.year, day.month] = current, known_at
        prior, prior_known = levels.get((day.year - 1, day.month), (None, None))
        if prior is None or prior <= 0:
            continue
        change = (current / prior - 1.0) * 100.0
        if not isfinite(change):
            continue
        observation = {
            "series_id": "CPI_YOY",
            "date": day.isoformat(),
            "value": round(change, 2),
            "unit": "%",
            "derived_from": "CPIAUCSL",
        }
        if prior_known and known_at:
            # A revision of the base month can postdate the current month's release.
            observation["known_at"] = max(parse_instant(prior_known), parse_instant(known_at)).isoformat()
        history.append(observation)
    return history


def _compute_sahm_rule(unrate_points: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Causally compute the Sahm Rule Recession Indicator from monthly UNRATE history (>=14 obs)."""
    vals = [float(p["value"]) for p in unrate_points if _is_finite_number(p.get("value"))]
    if len(vals) < 14:
        return {"status": "insufficient_history", "value_pp": None, "triggered": None, "observations": len(vals)}
    ma3 = [fmean(vals[i - 2 : i + 1]) for i in range(2, len(vals))]
    if len(ma3) < 12:
        return {"status": "insufficient_history", "value_pp": None, "triggered": None, "observations": len(vals)}
    curr_ma3 = ma3[-1]
    prior_12m_min = min(ma3[-12:])
    sahm_pp = round(curr_ma3 - prior_12m_min, 2)
    return {
        "status": "available",
        "value_pp": sahm_pp,
        "triggered": sahm_pp >= 0.50,
        "observations": len(vals),
    }


def _dated_liquidity_rows(raw: Any, resolved_day: date) -> Iterator[tuple[date, Mapping[str, Any]]]:
    """Only observations and announced schedules known by the requested day are visible."""
    if not isinstance(raw, list):
        return
    for row in raw:
        if not isinstance(row, Mapping):
            continue
        try:
            day = parse_iso_date(row.get("date"))
        except ValueError:
            continue
        if row.get("known_at") is not None:
            known = _parse_optional_date(row["known_at"])
            if known is None or known > resolved_day:
                continue
        yield day, row


def _sanitize_window_stats(raw: Any, resolved_day: date) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    start = _parse_optional_date(raw.get("start"))
    end = _parse_optional_date(raw.get("end"))
    if (start and start > resolved_day) or (end and end > resolved_day):
        return None
    out: dict[str, Any] = {
        "count": int(raw["count"]) if type(raw.get("count")) is int and raw["count"] >= 0 else 0,
        "start": start.isoformat() if start else None,
        "end": end.isoformat() if end else None,
    }
    for k in (
        "sofr_bp", "effr_bp", "basis_bp", "sofr_peak_bp", "sofr_p99_bp", "sofr_tail_bp",
        "srf_total_b", "srf_peak_b", "sofr_p25_bp", "sofr_p75_bp", "effr_p25_bp", "effr_p75_bp",
    ):
        v = _as_float(raw.get(k))
        if v is not None:
            out[k] = v
    for k in ("srf_days", "sofr_watch_days"):
        if type(raw.get(k)) is int and raw[k] >= 0:
            out[k] = raw[k]
    return out


def _sanitize_funding(raw: Any, resolved_day: date) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    levels = {key: _as_float(raw.get(key)) for key in (
        "sofr_pct", "effr_pct", "iorb_pct", "sofr_effr_bp", "srf_usage_b",
    )}
    extra_num_keys = (
        "sofr_iorb_bp", "effr_iorb_bp", "sofr_p99_bp", "sofr_tail_bp",
        "srf_7d_b", "srf_30d_b", "target_low_pct", "target_high_pct",
    )
    series_extra_keys = (
        "sofr_pct", "effr_pct", "iorb_pct", "sofr_iorb_bp", "effr_iorb_bp",
        "sofr_p99_bp", "sofr_tail_bp", "sofr_p1", "sofr_p25", "sofr_p75",
        "sofr_p99", "sofr_volume_b", "effr_p1", "effr_p25", "effr_p75",
        "effr_p99", "effr_volume_b", "srf_b", "tga_b",
    )
    by_day: dict[date, dict[str, Any]] = {}
    for day, point in _dated_liquidity_rows(raw.get("series"), resolved_day):
        spread = _as_float(point.get("sofr_effr_bp"))
        if day > resolved_day or spread is None:
            continue
        rec: dict[str, Any] = {
            "date": day.isoformat(),
            "sofr_effr_bp": spread,
            "on_rrp_b": _as_float(point.get("on_rrp_b")),
        }
        for k in series_extra_keys:
            if k in point:
                v = _as_float(point.get(k))
                if v is not None:
                    rec[k] = v
        by_day[day] = rec
    if not by_day and all(value is None for value in levels.values()):
        return None
    out: dict[str, Any] = {**levels, "series": [by_day[day] for day in sorted(by_day)[-120:]]}
    for k in extra_num_keys:
        if k in raw:
            v = _as_float(raw.get(k))
            if v is not None:
                out[k] = v
    if isinstance(raw.get("srf_active"), bool):
        out["srf_active"] = raw["srf_active"]
    if isinstance(raw.get("compare_5d"), Mapping):
        c5 = raw["compare_5d"]
        out["compare_5d"] = {
            "previous": _sanitize_window_stats(c5.get("previous"), resolved_day),
            "recent": _sanitize_window_stats(c5.get("recent"), resolved_day),
            "baseline": _sanitize_window_stats(c5.get("baseline"), resolved_day),
        }
    if isinstance(raw.get("persistent_basis"), Mapping):
        pb = raw["persistent_basis"]
        rrp_dt = _parse_optional_date(pb.get("rrp_date"))
        out["persistent_basis"] = {
            "status": _as_str(pb.get("status"), 40) or "insufficient",
            "prior_median_bp": _as_float(pb.get("prior_median_bp")),
            "recent_median_bp": _as_float(pb.get("recent_median_bp")),
            "both_positive": bool(pb.get("both_positive")),
            "rrp_b": _as_float(pb.get("rrp_b")),
            "rrp_date": rrp_dt.isoformat() if (rrp_dt and rrp_dt <= resolved_day) else None,
        }
    if isinstance(raw.get("segments"), Mapping):
        seg_hist: list[dict[str, Any]] = []
        for day, srow in _dated_liquidity_rows(raw["segments"].get("history"), resolved_day):
            if day > resolved_day:
                continue
            item: dict[str, Any] = {"date": day.isoformat()}
            for k in (
                "tgcr_pct", "tgcr_p99", "tgcr_volume_b", "bgcr_pct", "bgcr_p99",
                "bgcr_volume_b", "sofr_pct", "sofr_p99", "sofr_volume_b",
                "sofr_bgcr_bp", "bgcr_tgcr_bp", "tgcr_iorb_bp",
            ):
                item[k] = _as_float(srow.get(k))
            seg_hist.append(item)
        if seg_hist:
            seg_hist.sort(key=lambda r: r["date"])
            out["segments"] = {"latest": seg_hist[-1], "history": seg_hist[-15:]}
    if isinstance(raw.get("transmission"), list):
        trans: list[dict[str, Any]] = []
        for trow in raw["transmission"][:8]:
            if not isinstance(trow, Mapping):
                continue
            d_cur = _parse_optional_date(trow.get("date"))
            if d_cur is None or d_cur > resolved_day:
                continue
            d_pri = _parse_optional_date(trow.get("prior_date"))
            val = _as_float(trow.get("value"))
            if val is None:
                continue
            trans.append({
                "series_id": _as_str(trow.get("series_id"), 32) or "",
                "label_zh": _as_str(trow.get("label_zh"), 80) or "",
                "label_en": _as_str(trow.get("label_en"), 80) or "",
                "is_rate": bool(trow.get("is_rate")),
                "prior_date": d_pri.isoformat() if (d_pri and d_pri <= resolved_day) else None,
                "prior_value": _as_float(trow.get("prior_value")),
                "date": d_cur.isoformat(),
                "value": val,
                "delta": _as_float(trow.get("delta")),
                "delta_unit": _as_str(trow.get("delta_unit"), 16) or "",
            })
        if trans:
            out["transmission"] = trans
    return out


def _sanitize_settlements(raw: Any, resolved_day: date, snapshot_day: date) -> list[dict[str, Any]]:
    # The settlement date can be in the future. Multiple issues can settle on the same date.
    rows: list[dict[str, Any]] = []
    for day, row in _dated_liquidity_rows(raw, resolved_day):
        amounts = {key: _as_float(row.get(key)) for key in (
            "gross_issuance_b", "maturities_b", "net_settlement_b",
        )}
        if all(value is None for value in amounts.values()):
            continue
        rows.append({
            "date": day.isoformat(),
            **amounts,
            "security_type": _as_str(row.get("security_type"), 64) or "",
            "note_zh": _as_str(row.get("note_zh"), 400) or "",
            "note_en": _as_str(row.get("note_en"), 400) or "",
        })
    rows.sort(key=lambda row: row["date"])
    # Keep the nearest announced issues first when applying the cap. Retain older rows if space permits.
    upcoming = bisect_left(rows, snapshot_day.isoformat(), key=lambda row: row["date"])
    end = min(len(rows), upcoming + 60)
    return rows[max(0, end - 60):end]


def _sanitize_liquidity_payload(raw: Any, resolved_day: date) -> dict[str, Any] | None:
    """Allowlist & PIT-validate local liquidity.json so private keys or future data can never leak."""
    if not isinstance(raw, Mapping):
        return None
    doc_as_of = _parse_optional_date(raw.get("as_of"))
    doc_known = _parse_optional_date(raw.get("known_at"))
    if doc_as_of is None or doc_as_of > resolved_day:
        return None
    if doc_known is not None and doc_known > resolved_day:
        return None

    raw_sum = raw.get("summary")
    summary: dict[str, Any] | None = None
    if isinstance(raw_sum, Mapping) and raw_sum:
        summary = {
            "regime": _as_str(raw_sum.get("regime"), 32) or "watch",
            "regime_label_zh": _as_str(raw_sum.get("regime_label_zh"), 120) or "观察",
            "regime_label_en": _as_str(raw_sum.get("regime_label_en"), 120) or "Watch",
            "headline_zh": _as_str(raw_sum.get("headline_zh"), 500) or "",
            "headline_en": _as_str(raw_sum.get("headline_en"), 500) or "",
            "tga_b": _as_float(raw_sum.get("tga_b")),
            "on_rrp_b": _as_float(raw_sum.get("on_rrp_b")),
            "reserves_b": _as_float(raw_sum.get("reserves_b")),
            "sofr_effr_bp": _as_float(raw_sum.get("sofr_effr_bp")),
        }

    weeks: list[dict[str, Any]] = []
    if isinstance(raw.get("forward_weeks"), list):
        for item in raw["forward_weeks"][:16]:
            if not isinstance(item, Mapping):
                continue
            wk = _as_str(item.get("week"), 16)
            if not wk:
                continue
            weeks.append(
                {
                    "week": wk,
                    "tag": _as_str(item.get("tag"), 32) or "",
                    "tag_en": _as_str(item.get("tag_en"), 32) or (_as_str(item.get("tag"), 32) or ""),
                    "start_date": _as_str(item.get("start_date"), 24) or "",
                    "end_date": _as_str(item.get("end_date"), 24) or "",
                    "base_b": _as_float(item.get("base_b")),
                    "tight_b": _as_float(item.get("tight_b")),
                    "loose_b": _as_float(item.get("loose_b")),
                    "tax_spend_b": _as_float(item.get("tax_spend_b")),
                    "debt_net_b": _as_float(item.get("debt_net_b")),
                    "cum_base_b": _as_float(item.get("cum_base_b")),
                    "cum_tight_b": _as_float(item.get("cum_tight_b")),
                    "cum_loose_b": _as_float(item.get("cum_loose_b")),
                    "note": _as_str(item.get("note"), 400) or "",
                    "note_en": _as_str(item.get("note_en"), 400) or (_as_str(item.get("note"), 400) or ""),
                }
            )

    anchors: dict[str, Any] = {}
    if isinstance(raw.get("anchors"), Mapping):
        a = raw["anchors"]
        targets: list[dict[str, Any]] = []
        if isinstance(a.get("targets"), list):
            for t in a["targets"][:10]:
                if isinstance(t, Mapping) and _as_float(t.get("value_b")) is not None:
                    lbl = _as_str(t.get("label"), 120) or "Target"
                    targets.append(
                        {
                            "label": lbl,
                            "label_en": _as_str(t.get("label_en"), 120) or lbl,
                            "value_b": _as_float(t.get("value_b")),
                        }
                    )
        anchors = {
            "as_of": doc_as_of.isoformat(),
            "tga_start_b": _as_float(a.get("tga_start_b")),
            "targets": targets,
        }

    balance_sheet: list[dict[str, Any]] = []
    if isinstance(raw.get("balance_sheet"), list):
        for b in raw["balance_sheet"][:20]:
            if not isinstance(b, Mapping):
                continue
            item_zh = _as_str(b.get("item_zh"), 120) or _as_str(b.get("item_en"), 120)
            if not item_zh:
                continue
            balance_sheet.append(
                {
                    "item_zh": item_zh,
                    "item_en": _as_str(b.get("item_en"), 120) or item_zh,
                    "level_b": _as_float(b.get("level_b")),
                    "wow_b": _as_float(b.get("wow_b")),
                    "role": _as_str(b.get("role"), 32) or "item",
                }
            )

    rules: list[dict[str, Any]] = []
    if isinstance(raw.get("rules"), list):
        for r in raw["rules"][:20]:
            if not isinstance(r, Mapping):
                continue
            lbl_zh = _as_str(r.get("label_zh"), 120) or _as_str(r.get("label_en"), 120)
            if not lbl_zh:
                continue
            rule_obj: dict[str, Any] = {
                "code": _as_str(r.get("code"), 64) or "RULE",
                "status": _as_str(r.get("status"), 32) or "normal",
                "label_zh": lbl_zh,
                "label_en": _as_str(r.get("label_en"), 120) or lbl_zh,
                "value": _as_str(r.get("value"), 64) or "—",
                "detail_zh": _as_str(r.get("detail_zh"), 400) or "",
                "detail_en": _as_str(r.get("detail_en"), 400) or (_as_str(r.get("detail_zh"), 400) or ""),
            }
            tab = _as_str(r.get("target_tab"), 32)
            if tab in ("forward", "funding", "balance", "settlements", "policy", "rules", "coverage"):
                rule_obj["target_tab"] = tab
            for tk in ("threshold_zh", "threshold_en"):
                tv = _as_str(r.get(tk), 240)
                if tv:
                    rule_obj[tk] = tv
            rules.append(rule_obj)

    funding = _sanitize_funding(raw.get("funding"), resolved_day)
    settlements = _sanitize_settlements(raw.get("settlements"), resolved_day, doc_as_of)
    overview_4w = _sanitize_overview_4w(raw.get("overview_4w"), resolved_day)
    reserves_detail = _sanitize_reserves_detail(raw.get("reserves_detail"), resolved_day)
    policy = _sanitize_policy(raw.get("policy"), resolved_day)
    coverage = _sanitize_coverage(raw.get("coverage"), resolved_day)
    if (
        summary is None and not weeks and not funding and not balance_sheet
        and not settlements and not rules and not policy and not coverage
    ):
        return None
    result: dict[str, Any] = {
        "status": "ok",
        "reason_code": "OK",
        "as_of": doc_as_of.isoformat(),
        "summary": summary,
        "forward_weeks": weeks,
        "funding": funding,
        "settlements": settlements,
        "anchors": anchors,
        "balance_sheet": balance_sheet,
        "rules": rules,
    }
    if overview_4w is not None:
        result["overview_4w"] = overview_4w
    if reserves_detail is not None:
        result["reserves_detail"] = reserves_detail
    if policy is not None:
        result["policy"] = policy
    if coverage is not None:
        result["coverage"] = coverage
    return result


def _safe_https_url(raw: Any) -> str | None:
    u = _as_str(raw, 400)
    return u if (u and u.startswith("https://")) else None


def _sanitize_overview_4w(raw: Any, resolved_day: date) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    reg_zh = _as_str(raw.get("regime_zh"), 64)
    sent_zh = _as_str(raw.get("sentence_zh"), 500)
    if not reg_zh and not sent_zh:
        return None
    ft = raw.get("funding_tile") if isinstance(raw.get("funding_tile"), Mapping) else {}
    rt = raw.get("reserves_tile") if isinstance(raw.get("reserves_tile"), Mapping) else {}
    bt = raw.get("buffer_tile") if isinstance(raw.get("buffer_tile"), Mapping) else {}
    wt = raw.get("forward_tile") if isinstance(raw.get("forward_tile"), Mapping) else {}
    wow_bars = []
    for b in (rt.get("wow_bars") or [])[:6]:
        if isinstance(b, Mapping):
            bd = _parse_optional_date(b.get("date"))
            ch = _as_float(b.get("change_b"))
            if bd and bd <= resolved_day and ch is not None:
                wow_bars.append({"date": bd.isoformat(), "change_b": ch})
    path_bp = [v for v in (_as_float(x) for x in (ft.get("path_bp") or [])[:6]) if v is not None]
    return {
        "regime_zh": reg_zh or "平稳",
        "regime_en": _as_str(raw.get("regime_en"), 64) or "Calm",
        "tone": _as_str(raw.get("tone"), 24) or "calm",
        "sentence_zh": sent_zh or "",
        "sentence_en": _as_str(raw.get("sentence_en"), 500) or "",
        "review_condition_zh": _as_str(raw.get("review_condition_zh"), 400) or "",
        "review_condition_en": _as_str(raw.get("review_condition_en"), 400) or "",
        "funding_tile": {
            "as_of": _as_str(ft.get("as_of"), 24),
            "tone": _as_str(ft.get("tone"), 24) or "calm",
            "path_bp": path_bp,
            "path_label_zh": _as_str(ft.get("path_label_zh"), 80) or "",
            "path_label_en": _as_str(ft.get("path_label_en"), 80) or "",
            "effr_prev_bp": _as_float(ft.get("effr_prev_bp")),
            "effr_recent_bp": _as_float(ft.get("effr_recent_bp")),
            "basis_prev_bp": _as_float(ft.get("basis_prev_bp")),
            "basis_recent_bp": _as_float(ft.get("basis_recent_bp")),
            "srf_prev_b": _as_float(ft.get("srf_prev_b")),
            "srf_recent_b": _as_float(ft.get("srf_recent_b")),
        },
        "reserves_tile": {
            "as_of": _as_str(rt.get("as_of"), 24),
            "tone": _as_str(rt.get("tone"), 24) or "muted",
            "avg4_b": _as_float(rt.get("avg4_b")),
            "delta4_b": _as_float(rt.get("delta4_b")),
            "delta4_pct": _as_float(rt.get("delta4_pct")),
            "wow_bars": wow_bars,
            "cum4_b": _as_float(rt.get("cum4_b")),
            "latest_wed_date": _as_str(rt.get("latest_wed_date"), 24),
            "latest_wed_change_b": _as_float(rt.get("latest_wed_change_b")),
        },
        "buffer_tile": {
            "span": _as_str(bt.get("span"), 40) or "",
            "tone": _as_str(bt.get("tone"), 24) or "muted",
            "driver_zh": _as_str(bt.get("driver_zh"), 120) or "",
            "driver_en": _as_str(bt.get("driver_en"), 120) or "",
            "walcl_4w_b": _as_float(bt.get("walcl_4w_b")),
            "tga_4w_b": _as_float(bt.get("tga_4w_b")),
            "rrp_4w_b": _as_float(bt.get("rrp_4w_b")),
            "residual_4w_b": _as_float(bt.get("residual_4w_b")),
            "opposed": bool(bt.get("opposed")),
            "combined_as_of": _as_str(bt.get("combined_as_of"), 24),
            "combined_b": _as_float(bt.get("combined_b")),
            "rrp_as_of": _as_str(bt.get("rrp_as_of"), 24),
            "rrp_b": _as_float(bt.get("rrp_b")),
            "note_zh": _as_str(bt.get("note_zh"), 160) or "",
            "note_en": _as_str(bt.get("note_en"), 160) or "",
        },
        "forward_tile": {
            "span": _as_str(wt.get("span"), 40) or "",
            "tone": _as_str(wt.get("tone"), 24) or "muted",
            "sum4_b": _as_float(wt.get("sum4_b")),
            "week1_b": _as_float(wt.get("week1_b")),
            "tightest_week": _as_str(wt.get("tightest_week"), 16),
            "tightest_start": _as_str(wt.get("tightest_start"), 24),
            "tightest_b": _as_float(wt.get("tightest_b")),
            "sum8_b": _as_float(wt.get("sum8_b")),
        },
    }


def _sanitize_reserves_detail(raw: Any, resolved_day: date) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    hist: list[dict[str, Any]] = []
    for day, row in _dated_liquidity_rows(raw.get("history"), resolved_day):
        if day > resolved_day:
            continue
        p_day = _parse_optional_date(row.get("prior_date"))
        if p_day is None or p_day > resolved_day:
            continue
        cur = row.get("current") if isinstance(row.get("current"), Mapping) else {}
        pri = row.get("prior") if isinstance(row.get("prior"), Mapping) else {}
        con = row.get("contribution") if isinstance(row.get("contribution"), Mapping) else {}
        hist.append({
            "date": day.isoformat(),
            "prior_date": p_day.isoformat(),
            "current": {k: _as_float(cur.get(k)) for k in ("walcl", "tga", "rrp", "reserves")},
            "prior": {k: _as_float(pri.get(k)) for k in ("walcl", "tga", "rrp", "reserves")},
            "contribution": {k: _as_float(con.get(k)) for k in ("walcl", "tga", "rrp", "proxy", "residual", "reserves")},
            "opposed": bool(row.get("opposed")),
        })
    hist.sort(key=lambda r: r["date"])
    hist = hist[-12:]

    w_avg = raw.get("weekly_avg") if isinstance(raw.get("weekly_avg"), Mapping) else {}
    w_as_of = _parse_optional_date(w_avg.get("as_of"))
    weekly_avg = {
        "as_of": w_as_of.isoformat() if (w_as_of and w_as_of <= resolved_day) else None,
        "value_b": _as_float(w_avg.get("value_b")),
        "wow_b": _as_float(w_avg.get("wow_b")),
        "avg4_b": _as_float(w_avg.get("avg4_b")),
        "prior4_b": _as_float(w_avg.get("prior4_b")),
        "delta4_b": _as_float(w_avg.get("delta4_b")),
        "delta4_pct": _as_float(w_avg.get("delta4_pct")),
        "delta13_b": _as_float(w_avg.get("delta13_b")),
    }

    cb = raw.get("combined_buffer") if isinstance(raw.get("combined_buffer"), Mapping) else {}
    cb_as_of = _parse_optional_date(cb.get("as_of"))
    combined_buffer = {
        "as_of": cb_as_of.isoformat() if (cb_as_of and cb_as_of <= resolved_day) else None,
        "value_b": _as_float(cb.get("value_b")),
        "reserves_b": _as_float(cb.get("reserves_b")),
        "rrp_b": _as_float(cb.get("rrp_b")),
        "delta_1w_b": _as_float(cb.get("delta_1w_b")),
        "rrp_low": bool(cb.get("rrp_low")),
    }

    core_components: list[dict[str, Any]] = []
    for c in (raw.get("core_components") or [])[:10]:
        if not isinstance(c, Mapping):
            continue
        code = _as_str(c.get("code"), 32)
        if not code:
            continue
        c_dt = _parse_optional_date(c.get("as_of"))
        if c_dt and c_dt > resolved_day:
            continue
        core_components.append({
            "code": code,
            "label_zh": _as_str(c.get("label_zh"), 80) or code,
            "label_en": _as_str(c.get("label_en"), 80) or code,
            "as_of": c_dt.isoformat() if c_dt else None,
            "value_b": _as_float(c.get("value_b")),
            "d7_b": _as_float(c.get("d7_b")),
            "d7_pct": _as_float(c.get("d7_pct")),
            "d30_b": _as_float(c.get("d30_b")),
            "d30_pct": _as_float(c.get("d30_pct")),
            "d90_b": _as_float(c.get("d90_b")),
            "d90_pct": _as_float(c.get("d90_pct")),
        })

    nl_raw = raw.get("net_liquidity") if isinstance(raw.get("net_liquidity"), Mapping) else {}
    nl_hist: list[dict[str, Any]] = []
    for day, pt in _dated_liquidity_rows(nl_raw.get("history"), resolved_day):
        v = _as_float(pt.get("value_b"))
        if day <= resolved_day and v is not None:
            nl_hist.append({
                "date": day.isoformat(),
                "value_b": v,
                "walcl_date": _as_str(pt.get("walcl_date"), 24),
                "tga_date": _as_str(pt.get("tga_date"), 24),
                "rrp_date": _as_str(pt.get("rrp_date"), 24),
            })
    nl_hist.sort(key=lambda r: r["date"])
    nl_hist = nl_hist[-60:]
    cf_raw = nl_raw.get("latest_carry_forward") if isinstance(nl_raw.get("latest_carry_forward"), Mapping) else None
    cf_out = None
    if cf_raw:
        cf_dt = _parse_optional_date(cf_raw.get("as_of"))
        if cf_dt and cf_dt <= resolved_day and _as_float(cf_raw.get("value_b")) is not None:
            cf_out = {
                "as_of": cf_dt.isoformat(),
                "value_b": _as_float(cf_raw.get("value_b")),
                "walcl_lag_days": int(cf_raw["walcl_lag_days"]) if type(cf_raw.get("walcl_lag_days")) is int else None,
                "walcl_date": _as_str(cf_raw.get("walcl_date"), 24),
                "tga_date": _as_str(cf_raw.get("tga_date"), 24),
                "rrp_date": _as_str(cf_raw.get("rrp_date"), 24),
            }

    dts_ledger: list[dict[str, Any]] = []
    for day, drow in _dated_liquidity_rows(raw.get("dts_ledger"), resolved_day):
        if day > resolved_day:
            continue
        dts_ledger.append({
            "date": day.isoformat(),
            "opening_b": _as_float(drow.get("opening_b")),
            "deposits_b": _as_float(drow.get("deposits_b")),
            "withdrawals_b": _as_float(drow.get("withdrawals_b")),
            "closing_b": _as_float(drow.get("closing_b")),
            "delta_b": _as_float(drow.get("delta_b")),
            "residual_b": _as_float(drow.get("residual_b")),
        })
    dts_ledger.sort(key=lambda r: r["date"])
    dts_ledger = dts_ledger[-30:]

    if not hist and not core_components and not nl_hist and not dts_ledger:
        return None
    return {
        "history": hist,
        "weekly_avg": weekly_avg,
        "combined_buffer": combined_buffer,
        "tga_target_b": _as_float(raw.get("tga_target_b")),
        "tga_target_gap_b": _as_float(raw.get("tga_target_gap_b")),
        "core_components": core_components,
        "net_liquidity": {
            "weekly_aligned": nl_hist[-1] if nl_hist else None,
            "latest_carry_forward": cf_out,
            "history": nl_hist,
        },
        "dts_ledger": dts_ledger,
    }


def _sanitize_policy(raw: Any, resolved_day: date) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    imp_raw = raw.get("implementation") if isinstance(raw.get("implementation"), Mapping) else {}
    imp_dt = _parse_optional_date(imp_raw.get("as_of"))
    implementation = {
        "as_of": imp_dt.isoformat() if (imp_dt and imp_dt <= resolved_day) else None,
        "target_low_pct": _as_float(imp_raw.get("target_low_pct")),
        "target_high_pct": _as_float(imp_raw.get("target_high_pct")),
        "iorb_pct": _as_float(imp_raw.get("iorb_pct")),
        "sofr_pct": _as_float(imp_raw.get("sofr_pct")),
        "effr_pct": _as_float(imp_raw.get("effr_pct")),
        "on_rrp_b": _as_float(imp_raw.get("on_rrp_b")),
        "source_url": _safe_https_url(imp_raw.get("source_url")),
    }

    soma_raw = raw.get("soma") if isinstance(raw.get("soma"), Mapping) else None
    soma_out = None
    if soma_raw:
        s_dt = _parse_optional_date(soma_raw.get("as_of"))
        if s_dt and s_dt <= resolved_day:
            comps = []
            for c in (soma_raw.get("components") or [])[:8]:
                if isinstance(c, Mapping) and _as_str(c.get("code"), 32):
                    comps.append({
                        "code": _as_str(c.get("code"), 32),
                        "label_zh": _as_str(c.get("label_zh"), 80) or "",
                        "label_en": _as_str(c.get("label_en"), 80) or "",
                        "value_b": _as_float(c.get("value_b")),
                        "as_of": s_dt.isoformat(),
                        "d30_b": _as_float(c.get("d30_b")),
                        "d30_pct": _as_float(c.get("d30_pct")),
                        "d90_b": _as_float(c.get("d90_b")),
                        "d90_pct": _as_float(c.get("d90_pct")),
                    })
            if comps:
                soma_out = {"as_of": s_dt.isoformat(), "components": comps}

    fed_ops_raw = raw.get("fed_treasury_ops") if isinstance(raw.get("fed_treasury_ops"), Mapping) else {}
    fed_rows = []
    for r in (fed_ops_raw.get("recent_results") or [])[:15]:
        if not isinstance(r, Mapping):
            continue
        od = _parse_optional_date(r.get("operation_date"))
        if od is None or od > resolved_day:
            continue
        fed_rows.append({
            "operation_date": od.isoformat(),
            "settlement_date": _as_str(r.get("settlement_date"), 24) or "",
            "operation_type": _as_str(r.get("operation_type"), 80) or "",
            "maturity_range": _as_str(r.get("maturity_range"), 64) or "—",
            "submitted_b": _as_float(r.get("submitted_b")),
            "accepted_b": _as_float(r.get("accepted_b")),
        })
    fed_ops_out = {
        "accepted_30d_b": _as_float(fed_ops_raw.get("accepted_30d_b")),
        "latest_accepted_b": _as_float(fed_ops_raw.get("latest_accepted_b")),
        "latest_date": fed_rows[0]["operation_date"] if fed_rows else None,
        "recent_results": fed_rows,
    }

    stock_raw = raw.get("stock_structure") if isinstance(raw.get("stock_structure"), Mapping) else None
    stock_out = None
    if stock_raw:
        st_dt = _parse_optional_date(stock_raw.get("as_of"))
        if st_dt and st_dt <= resolved_day:
            s_comps = []
            for c in (stock_raw.get("components") or [])[:10]:
                if isinstance(c, Mapping) and _as_str(c.get("code"), 48):
                    s_comps.append({
                        "code": _as_str(c.get("code"), 48),
                        "label_zh": _as_str(c.get("label_zh"), 80) or "",
                        "label_en": _as_str(c.get("label_en"), 80) or "",
                        "value_b": _as_float(c.get("value_b")),
                        "share_pct": _as_float(c.get("share_pct")),
                        "as_of": st_dt.isoformat(),
                    })
            if s_comps:
                stock_out = {
                    "as_of": st_dt.isoformat(),
                    "bills_share_pct": _as_float(stock_raw.get("bills_share_pct")),
                    "coupons_share_pct": _as_float(stock_raw.get("coupons_share_pct")),
                    "bills_band_position": _as_str(stock_raw.get("bills_band_position"), 24) or "unknown",
                    "components": s_comps,
                }

    bb_raw = raw.get("buybacks") if isinstance(raw.get("buybacks"), Mapping) else {}
    bb_rows = []
    for r in (bb_raw.get("recent_results") or [])[:15]:
        if not isinstance(r, Mapping):
            continue
        od = _parse_optional_date(r.get("operation_date"))
        if od is None or od > resolved_day:
            continue
        bb_rows.append({
            "operation_date": od.isoformat(),
            "settlement_date": _as_str(r.get("settlement_date"), 24) or "",
            "operation_type": _as_str(r.get("operation_type"), 64) or "",
            "security_type": _as_str(r.get("security_type"), 64) or "",
            "maturity_bucket": _as_str(r.get("maturity_bucket"), 64) or "—",
            "max_par_b": _as_float(r.get("max_par_b")),
            "offered_b": _as_float(r.get("offered_b")),
            "accepted_b": _as_float(r.get("accepted_b")),
        })
    bb_out = {
        "accepted_30d_b": _as_float(bb_raw.get("accepted_30d_b")),
        "latest_accepted_b": _as_float(bb_raw.get("latest_accepted_b")),
        "latest_date": bb_rows[0]["operation_date"] if bb_rows else None,
        "recent_results": bb_rows,
    }

    return {
        "implementation": implementation,
        "soma": soma_out,
        "fed_treasury_ops": fed_ops_out,
        "stock_structure": stock_out,
        "buybacks": bb_out,
    }


def _sanitize_coverage(raw: Any, resolved_day: date) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    st_raw = raw.get("stats") if isinstance(raw.get("stats"), Mapping) else {}
    feeds: list[dict[str, Any]] = []
    for f in (raw.get("feeds") or [])[:25]:
        if not isinstance(f, Mapping):
            continue
        fid = _as_str(f.get("id"), 48)
        if not fid:
            continue
        ld = _parse_optional_date(f.get("latest_date"))
        # Forward auction schedules legitimately report future settlement dates up to ~120d ahead
        max_allowed = resolved_day + timedelta(days=120) if fid == "td_auctions" else resolved_day
        feeds.append({
            "id": fid,
            "name_zh": _as_str(f.get("name_zh"), 120) or fid,
            "name_en": _as_str(f.get("name_en"), 120) or fid,
            "status": _as_str(f.get("status"), 24) or "missing",
            "count": int(f["count"]) if type(f.get("count")) is int and f["count"] >= 0 else 0,
            "latest_date": ld.isoformat() if (ld and ld <= max_allowed) else None,
            "url": _safe_https_url(f.get("url")),
        })
    if not feeds and not st_raw:
        return None
    stats: dict[str, Any] = {}
    for k in ("common_rate_days", "reconciled_weeks", "settlement_rows"):
        if type(st_raw.get(k)) is int and st_raw[k] >= 0:
            stats[k] = st_raw[k]
    for k in ("latest_rate_date", "latest_wed_date", "tga_date", "rrp_date", "soma_date", "mspd_date", "last_announced_issue_date", "as_of", "known_at"):
        v = _as_str(st_raw.get(k), 40)
        if v:
            stats[k] = v
    return {"stats": stats, "feeds": feeds}


def _calendar_value(raw: Any) -> str | float | None:
    return _as_str(raw, 120) if isinstance(raw, str) else _as_float(raw)


def _sanitize_fomc_minutes(raw: Any, resolved_day: date) -> dict[str, Any] | None:
    """PIT-guarded allowlist for deterministic 4-dimension FOMC Minutes analysis."""
    if not isinstance(raw, Mapping):
        return None
    meeting = _as_str(raw.get("meeting_date"), 32)
    meeting_day = _parse_optional_date(meeting)
    if meeting_day is None:
        return None
    rel_day = _parse_optional_date(raw.get("published_at")) or _parse_optional_date(raw.get("release_date"))
    if rel_day is None or rel_day > resolved_day:
        return None
    stance = _as_str(raw.get("overall_stance"), 32) or "neutral"
    if stance not in ("hawkish", "leaning_hawkish", "neutral", "leaning_dovish", "dovish"):
        stance = "neutral"
    url = _as_str(raw.get("source_url"), 300)
    if url and not url.startswith("https://"):
        url = None

    dims: list[dict[str, Any]] = []
    for d in (raw.get("dimensions") or [])[:6]:
        if not isinstance(d, Mapping):
            continue
        key = _as_str(d.get("key"), 40)
        if not key:
            continue
        excerpts: list[dict[str, str]] = []
        for ex in (d.get("excerpts") or [])[:5]:
            if isinstance(ex, Mapping) and _as_str(ex.get("text"), 600):
                excerpts.append({
                    "section": _as_str(ex.get("section"), 180) or "",
                    "text": _as_str(ex.get("text"), 600) or "",
                    "stance": _as_str(ex.get("stance"), 32) or "neutral",
                })
        dims.append({
            "key": key,
            "label_zh": _as_str(d.get("label_zh"), 64) or key,
            "label_en": _as_str(d.get("label_en"), 64) or key,
            "status": _as_str(d.get("status"), 32) or "mentioned",
            "stance": _as_str(d.get("stance"), 32) or "neutral",
            "stance_label_zh": _as_str(d.get("stance_label_zh"), 32) or "中性",
            "stance_label_en": _as_str(d.get("stance_label_en"), 32) or "Neutral",
            "breadth": _as_str(d.get("breadth"), 32) or "未明确量化",
            "breadth_en": _as_str(d.get("breadth_en"), 32) or "Unquantified",
            "has_dissent": bool(d.get("has_dissent")),
            "summary_zh": _as_str(d.get("summary_zh"), 400) or "",
            "summary_en": _as_str(d.get("summary_en"), 400) or "",
            "excerpts": excerpts,
        })
    if not dims:
        return None

    raw_vote = raw.get("vote") if isinstance(raw.get("vote"), Mapping) else {}
    vote = {
        "summary_zh": _as_str(raw_vote.get("summary_zh"), 200) or "未见明确的政策表决记录。",
        "summary_en": _as_str(raw_vote.get("summary_en"), 200) or "No explicit policy roll-call recorded.",
        "unanimous": raw_vote.get("unanimous") if isinstance(raw_vote.get("unanimous"), bool) else None,
        "dissent_count": raw_vote.get("dissent_count") if type(raw_vote.get("dissent_count")) is int else None,
        "excerpt": _as_str(raw_vote.get("excerpt"), 480),
    }
    deltas: list[dict[str, str]] = []
    for dl in (raw.get("delta_vs_statement") or [])[:6]:
        if isinstance(dl, Mapping) and _as_str(dl.get("summary_zh"), 300):
            deltas.append({
                "topic": _as_str(dl.get("topic"), 40) or "",
                "label_zh": _as_str(dl.get("label_zh"), 64) or "",
                "label_en": _as_str(dl.get("label_en"), 64) or "",
                "summary_zh": _as_str(dl.get("summary_zh"), 300) or "",
                "summary_en": _as_str(dl.get("summary_en"), 300) or "",
                "excerpt": _as_str(dl.get("excerpt"), 500) or "",
            })

    return {
        "analysis_version": _as_str(raw.get("analysis_version"), 32) or "fomc-minutes-2",
        "meeting_date": meeting_day.isoformat(),
        "release_date": (_parse_optional_date(raw.get("release_date")) or rel_day).isoformat(),
        "published_at": _as_str(raw.get("published_at"), 64) or f"{rel_day.isoformat()}T19:00:00Z",
        "source_url": url,
        "overall_stance": stance,
        "overall_label_zh": _as_str(raw.get("overall_label_zh"), 32) or "中性",
        "overall_label_en": _as_str(raw.get("overall_label_en"), 32) or "Neutral",
        "net_score": int(raw["net_score"]) if type(raw.get("net_score")) is int else 0,
        "vote": vote,
        "highlights_zh": [s for s in (_as_str(x, 300) for x in (raw.get("highlights_zh") or [])[:6]) if s],
        "highlights_en": [s for s in (_as_str(x, 300) for x in (raw.get("highlights_en") or [])[:6]) if s],
        "dimensions": dims,
        "statement_compared": bool(raw.get("statement_compared")),
        "delta_vs_statement": deltas,
    }


def _sanitize_calendar_payload(
    raw: Any, resolved_day: date
) -> tuple[list[dict[str, Any]], dict[str, Any] | None, dict[str, Any] | None]:
    """Allowlist calendar metadata separately from realized results, FOMC diffs, and FOMC Minutes."""
    if not isinstance(raw, Mapping):
        return [], None, None
    events: list[dict[str, Any]] = []
    if isinstance(raw.get("events"), list):
        for idx, ev in enumerate(raw["events"][:200]):
            if not isinstance(ev, Mapping):
                continue
            sched_str = _as_str(ev.get("scheduled_date_et"), 32)
            sched_date = _parse_optional_date(sched_str)
            if sched_date is None:
                continue
            known_date = _parse_optional_date(ev.get("known_at"))
            tier = ev["tier"] if type(ev.get("tier")) is int and ev["tier"] in (1, 2, 3) else 2
            name_zh = _as_str(ev.get("name_zh"), 160) or _as_str(ev.get("name_en"), 160)
            if not name_zh:
                continue
            status = _as_str(ev.get("status"), 32) or "awaiting_release"
            if sched_date > resolved_day or (ev.get("known_at") is not None and (known_date is None or known_date > resolved_day)):
                status = "awaiting_release"
            released = status == "released_complete"
            reaction = None
            raw_reaction = ev.get("rates_reaction_bp")
            if released and isinstance(raw_reaction, Mapping):
                values = {key: _as_float(raw_reaction.get(key)) for key in ("dgs2_bp", "dgs10_bp")}
                if any(value is not None for value in values.values()):
                    reaction = values
            try:
                series_id = normalize_symbol(ev.get("series_id"))
            except ValueError:
                series_id = None
            events.append(
                {
                    "event_id": _as_str(ev.get("event_id"), 64) or f"evt-{idx}",
                    "family": _as_str(ev.get("family"), 32) or "macro",
                    "tier": tier,
                    "name_zh": name_zh,
                    "name_en": _as_str(ev.get("name_en"), 160) or name_zh,
                    "status": status,
                    "scheduled_date_et": sched_date.isoformat(),
                    "time_et": _as_str(ev.get("time_et"), 32) or "",
                    "reference_period": _as_str(ev.get("reference_period"), 32) or "",
                    "prior": _calendar_value(ev.get("prior")),
                    "consensus": _as_str(ev.get("consensus"), 120) or _as_str(ev.get("forecast"), 120),
                    "actual": _calendar_value(ev.get("actual")) if released else None,
                    "surprise": _as_str(ev.get("surprise"), 120) if released else None,
                    "revision": _as_str(ev.get("revision"), 240) if released else None,
                    "rates_reaction_bp": reaction,
                    "series_id": series_id,
                    "summary_zh": _as_str(ev.get("summary_zh"), 600),
                    "summary_en": _as_str(ev.get("summary_en"), 600),
                }
            )

    fomc_diff: dict[str, Any] | None = None
    raw_diff = raw.get("fomc_diff")
    if isinstance(raw_diff, Mapping) and isinstance(raw_diff.get("paragraphs"), list):
        diff_date = _parse_optional_date(raw_diff.get("known_at")) or _parse_optional_date(raw_diff.get("as_of"))
        curr_m = _as_str(raw_diff.get("curr_meeting"), 32) or ""
        # Require either explicit as_of/known_at <= resolved_day or curr_meeting YYYY-MM <= resolved_day YYYY-MM
        allowed = False
        if diff_date is not None:
            allowed = diff_date <= resolved_day
        elif len(curr_m) >= 7 and curr_m[:7] <= resolved_day.strftime("%Y-%m"):
            allowed = True
        if allowed:
            paras: list[dict[str, str]] = []
            for p in raw_diff["paragraphs"][:100]:
                if isinstance(p, Mapping):
                    txt = _as_str(p.get("text"), 2000)
                    st = _as_str(p.get("status"), 16)
                    if txt and st in ("added", "removed", "unchanged"):
                        paras.append({"status": st, "text": txt})
            if paras:
                fomc_diff = {
                    "prev_meeting": _as_str(raw_diff.get("prev_meeting"), 32) or "",
                    "curr_meeting": curr_m,
                    "paragraphs": paras,
                }
    fomc_minutes = _sanitize_fomc_minutes(raw.get("fomc_minutes"), resolved_day)
    return events, fomc_diff, fomc_minutes


def _derive_live_stats(signals: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts = {"hawkish": 0, "dovish": 0, "two_sided": 0, "neutral": 0}
    net = 0
    for sig in signals:
        st = sig.get("stance")
        if st in counts:
            counts[st] += 1
        sc = sig.get("score")
        if isinstance(sc, (int, float)) and not isinstance(sc, bool) and isfinite(float(sc)):
            net += int(sc)
    return {"net_score": net, **counts}


def _live_time_visible(raw: Any, resolved_day: date) -> bool:
    if not isinstance(raw, str):
        return False
    try:
        if len(raw) == 10:
            return parse_iso_date(raw) <= resolved_day
        return parse_instant(raw) <= close_cutoff(resolved_day)
    except (ValueError, OverflowError):
        return False


def _sanitize_live_card(raw: Any, resolved_day: date) -> str | dict[str, str] | None:
    """A plain note inherits the session clock. A bilingual note may have a later release."""
    if not isinstance(raw, Mapping):
        return _as_str(raw)
    card = {
        key: text for key in ("zh", "en", "text_zh", "text_en", "summary_zh", "summary_en")
        if (text := _as_str(raw.get(key)))
    }
    if not card:
        return None
    if "known_at" in raw:
        if not _live_time_visible(raw["known_at"], resolved_day):
            return None
        card["known_at"] = raw["known_at"]
    return card


def _sanitize_live_sessions(raw: Any, resolved_day: date) -> list[dict[str, Any]]:
    """Allowlist & PIT-filter local live_sessions.json."""
    if not isinstance(raw, Mapping) or not isinstance(raw.get("sessions"), list):
        return []
    out: list[dict[str, Any]] = []
    for idx, sess in enumerate(raw["sessions"][:30]):
        if not isinstance(sess, Mapping):
            continue
        started_raw = _as_str(sess.get("started_at"), 64)
        known_at = sess.get("known_at", started_raw)
        if not _live_time_visible(known_at, resolved_day):
            continue
        if started_raw and not _live_time_visible(started_raw, resolved_day):
            continue
        title_zh = _as_str(sess.get("title_zh"), 200) or _as_str(sess.get("title_en"), 200) or f"Session {idx + 1}"
        signals: list[dict[str, Any]] = []
        if isinstance(sess.get("signals"), list):
            for s_idx, sig in enumerate(sess["signals"][:200]):
                if not isinstance(sig, Mapping):
                    continue
                summary_zh = _as_str(sig.get("summary_zh"), 600) or _as_str(sig.get("summary_en"), 600) or ""
                stance = _as_str(sig.get("stance"), 24) or "neutral"
                if stance not in ("hawkish", "dovish", "two_sided", "neutral"):
                    stance = "neutral"
                score = int(sig["score"]) if isinstance(sig.get("score"), int) and not isinstance(sig.get("score"), bool) else 0
                signals.append(
                    {
                        "seq": int(sig["seq"]) if isinstance(sig.get("seq"), int) else s_idx + 1,
                        "offset_s": max(0, int(sig["offset_s"])) if isinstance(sig.get("offset_s"), int) else 0,
                        "stance": stance,
                        "score": score,
                        "topic": _as_str(sig.get("topic"), 32) or "rates_path",
                        "summary_zh": summary_zh,
                        "summary_en": _as_str(sig.get("summary_en"), 600) or summary_zh,
                        "delta_vs_statement": _as_str(sig.get("delta_vs_statement"), 400),
                        "delta_vs_statement_en": _as_str(sig.get("delta_vs_statement_en"), 400) or _as_str(sig.get("delta_vs_statement"), 400),
                        "quote_en": _as_str(sig.get("quote_en"), 600),
                    }
                )
        segments: list[dict[str, Any]] = []
        if isinstance(sess.get("segments"), list):
            for g_idx, seg in enumerate(sess["segments"][:500]):
                if not isinstance(seg, Mapping):
                    continue
                spk = _as_str(seg.get("speaker"), 24) or "chair"
                lbl_zh = _as_str(seg.get("speaker_label"), 64) or spk
                segments.append(
                    {
                        "seq": int(seg["seq"]) if isinstance(seg.get("seq"), int) else g_idx + 1,
                        "offset_s": max(0, int(seg["offset_s"])) if isinstance(seg.get("offset_s"), int) else 0,
                        "speaker": spk,
                        "speaker_label": lbl_zh,
                        "speaker_label_en": _as_str(seg.get("speaker_label_en"), 64) or lbl_zh,
                        "text_zh": _as_str(seg.get("text_zh"), 2000),
                        "text_en": _as_str(seg.get("text_en"), 2000),
                    }
                )
        out.append(
            {
                "session_id": _as_str(sess.get("session_id"), 64) or f"sess-{idx + 1}",
                "title_zh": title_zh,
                "title_en": _as_str(sess.get("title_en"), 200) or title_zh,
                "status": "live" if sess.get("status") == "live" else "stopped",
                "started_at": started_raw or known_at,
                "statement_baseline": _sanitize_live_card(sess.get("statement_baseline"), resolved_day),
                "recap": _sanitize_live_card(sess.get("recap"), resolved_day),
                "stats": _derive_live_stats(signals),
                "signals": signals,
                "segments": segments,
            }
        )
    return out


_LEVERAGED_ETFS = frozenset({
    "TQQQ", "SQQQ", "SOXL", "SOXS", "UPRO", "SPXL", "SPXU", "QLD", "QID",
    "SSO", "SDS", "NVDL", "TSLL", "TMF", "TMV",
})
_BOND_BUCKETS = {
    "TLT": "long", "EDV": "long", "ZROZ": "long",
    "IEF": "intermediate", "LQD": "credit", "HYG": "credit",
    "SHY": "short", "SGOV": "short", "BIL": "short",
}


def _metadata_number(raw: str | None) -> float | None:
    """Catalog metadata values are strings even for numeric JSON inputs."""
    if raw is None:
        return None
    try:
        return _as_float(float(raw))
    except ValueError:
        return None


def _structure_notes(inst: Instrument, weight: float) -> list[dict[str, Any]]:
    notes: list[dict[str, Any]] = []
    metadata = inst.metadata_dict
    factor = _metadata_number(metadata.get("leverage_factor"))
    if (
        inst.asset_class is AssetClass.LEVERAGED_ETF
        or inst.symbol in _LEVERAGED_ETFS
        or str(metadata.get("leveraged", "")).strip().lower() in {"true", "1", "yes"}
        or (factor is not None and (factor < 0 or factor > 1))
    ):
        notes.append({
            "symbol": inst.symbol, "kind": "leveraged_etf", "severity": "watch", "weight": weight,
            "badge_zh": "杠杆损耗", "badge_en": "Leveraged",
            "title_zh": "每日重置与波动损耗", "title_en": "Daily reset and volatility drag",
            "detail_zh": "杠杆或反向 ETF 每日重置敞口，震荡行情下的复利效应可能使多日回报低于目标倍数对应的回报。",
            "detail_en": "Daily resets can erode returns in volatile markets. Multi-day returns may differ from the daily target multiple.",
        })

    bucket = _BOND_BUCKETS.get(inst.symbol)
    # A catalog may classify Treasury bills as cash equivalents or leave a ticker unclassified.
    if inst.asset_class is not AssetClass.BOND_ETF and not (
        bucket and inst.asset_class in (AssetClass.CASH_EQUIVALENT, AssetClass.OTHER)
    ):
        return notes

    years = _metadata_number(metadata.get("duration_years"))
    prefix_zh = prefix_en = ""
    if years is not None and years >= 0:
        bucket = "long" if years >= 10 else "short" if years <= 3 else "intermediate"
        prefix_zh = f"有效久期 {years:g} 年。"
        prefix_en = f"Effective duration is {years:g} years. "
    if bucket == "long":
        badge_zh, badge_en = "长久期", "Long duration"
        if _BOND_BUCKETS.get(inst.symbol) == "long":
            detail_zh = "对 10–30 年期美债收益率较敏感，长端收益率上升时价格可能明显下跌。"
            detail_en = "High sensitivity to 10–30 year Treasury yields can magnify losses when long rates rise."
        else:
            detail_zh = "久期较长，收益率上升时价格可能明显下跌。"
            detail_en = "Long duration can magnify price declines when yields rise."
    elif bucket == "short":
        badge_zh, badge_en = "短久期", "Short duration"
        detail_zh = "久期较短，收益率变化对价格的影响通常较小。"
        detail_en = "Short duration generally limits price changes as yields move."
    else:
        badge_zh, badge_en = "利率敏感", "Rate sensitive"
        detail_zh = "收益率上升通常会压低债券价格，久期越长影响越大。"
        detail_en = "Rising yields typically lower bond prices, with larger moves at longer durations."
        if bucket == "credit":
            detail_zh += "信用利差扩大也可能压低价格。"
            detail_en += " Widening credit spreads can also lower prices."
    notes.append({
        "symbol": inst.symbol, "kind": "bond_duration", "weight": weight,
        "severity": "watch" if bucket == "long" else "info",
        "badge_zh": badge_zh, "badge_en": badge_en,
        "title_zh": "债券久期与利率风险", "title_en": "Bond duration and rate risk",
        "detail_zh": prefix_zh + detail_zh, "detail_en": prefix_en + detail_en,
    })
    return notes


def build_portfolio_view(
    ctx: McpContext,
    call_mcp: CallMcpFn,
    call_trailing: CallMcpTrailingFn,
    *,
    engine_id: str | None = None,
    as_of: str | None = None,
) -> tuple[int, dict[str, Any]]:
    # Validate requested engine_id even if the portfolio has zero holdings
    active_engine_id = engine_id or ctx.config.signals.primary
    if active_engine_id not in {e.manifest.engine_id for e in ctx.registry.all_entries()}:
        return 400, {
            "status": "invalid_arguments",
            "reason_code": "UNKNOWN_ENGINE",
            "privacy_mode": ctx.privacy_mode.value,
            "warnings": [f"Unknown signal engine: {active_engine_id!r}."],
            "data": None,
        }

    ov_args: dict[str, Any] = {"view": "overview"}
    if as_of:
        ov_args["as_of"] = as_of
    ov_env = call_mcp("get_portfolio", ov_args)
    if ov_env.get("status") == "permission_denied":
        return 403, ov_env
    if ov_env.get("status") in ("invalid_arguments", "unavailable"):
        return (400 if ov_env["status"] == "invalid_arguments" else 503), ov_env

    hist_args: dict[str, Any] = {"view": "history"}
    if as_of:
        hist_args["as_of"] = as_of
    hist_env = call_trailing("get_portfolio", hist_args, list_key="points", tail_limit=260)
    if hist_env.get("status") in ("invalid_arguments", "unavailable"):
        return (400 if hist_env["status"] == "invalid_arguments" else 503), hist_env
    hist_points = (hist_env.get("data") or {}).get("points") or []

    # Derive risk-free rate causally from Treasury macro series when available
    rf_annual = 0.0
    rf_label = "默认假设"
    rf_label_en = "Default assumption"
    rf_source = "default_zero"
    mkt_args: dict[str, Any] = {"view": "market"}
    if as_of:
        mkt_args["as_of"] = as_of
    mkt_env = call_mcp("get_research", mkt_args)
    macro_rates = ((mkt_env.get("data") or {}).get("macro_rates")) or {}
    for sid, label_zh, label_en in (
        ("DGS3MO", "3M 美债收益率", "3M US Treasury"),
        ("DGS2", "2Y 美债收益率", "2Y US Treasury"),
        ("DGS10", "10Y 美债收益率", "10Y US Treasury"),
    ):
        if sid in macro_rates and _is_finite_number(macro_rates[sid].get("value")):
            rf_annual = float(macro_rates[sid]["value"]) / 100.0
            rf_label = f"{label_zh} ({macro_rates[sid]['observation_date']})"
            rf_label_en = f"{label_en} ({macro_rates[sid]['observation_date']})"
            rf_source = sid
            break

    risk_metrics = _compute_portfolio_risk_metrics(
        hist_points,
        rf_annual=rf_annual,
        rf_label=rf_label,
        rf_label_en=rf_label_en,
        rf_source=rf_source,
    )

    ov_data = ov_env.get("data") or {}
    positions = ov_data.get("positions") or []
    catalog = ctx.provider.instrument_catalog()
    resolved_as_of = parse_iso_date(ov_env["as_of"]) if ov_env.get("as_of") else ctx.provider.latest_session()

    cycle_weights: dict[str, float] = {}
    enriched_positions: list[dict[str, Any]] = []
    structure_notes: list[dict[str, Any]] = []
    held_symbols: list[str] = []
    for pos in positions:
        sym = pos["symbol"]
        held_symbols.append(sym)
        inst = catalog.resolve(sym, as_of=resolved_as_of)
        bucket = inst.cycle_bucket.value
        weight = float(pos.get("weight") or 0.0)
        cycle_weights[bucket] = round(cycle_weights.get(bucket, 0.0) + weight, 6)
        notes = _structure_notes(inst, weight)
        structure_notes.extend(notes)
        tk_args: dict[str, Any] = {
            "view": "ticker",
            "symbol": sym,
            "include_comparisons": False,
            "fields": ["valuation", "latest_bar"],
        }
        if as_of:
            tk_args["as_of"] = as_of
        tk_env = call_mcp("get_research", tk_args)
        tk_data = tk_env.get("data") or {}
        enriched = {
            **pos,
            "name": inst.name or sym,
            "cycle_bucket": bucket,
            "valuation": tk_data.get("valuation"),
            "latest_bar": tk_data.get("latest_bar"),
        }
        if notes:
            # Leveraged bond funds can have both notes. Show the daily reset badge first.
            enriched["structure_badge"] = {k: notes[0][k] for k in ("kind", "badge_zh", "badge_en")}
        enriched_positions.append(enriched)

    # Batch post-close risk scan in <=25 symbol chunks to respect MCP's 25-symbol scan cap
    risk_evals: list[dict[str, Any]] = []
    for start in range(0, len(held_symbols), _SCAN_BATCH_SIZE):
        batch = held_symbols[start : start + _SCAN_BATCH_SIZE]
        scan_args: dict[str, Any] = {
            "view": "scan",
            "symbols": batch,
            "side": "trim",
            "include_comparisons": False,
            "engine_id": active_engine_id,
        }
        if as_of:
            scan_args["as_of"] = as_of
        scan_env = call_mcp("get_research", scan_args)
        if scan_env.get("status") == "invalid_arguments":
            return 400, scan_env
        if scan_env.get("status") == "unavailable":
            return 503, scan_env
        if scan_env.get("status") in ("ok", "partial", "empty"):
            risk_evals.extend((scan_env.get("data") or {}).get("primary") or [])

    risk_evals.sort(
        key=lambda ev: evaluation_sort_key(
            action_tier=ev["action_tier"],
            has_blocking_veto=any(v["blocks_action"] for v in ev["vetoes"]),
            coverage=ev["coverage"],
            severity_rank=ev["severity_rank"],
            tie_break=ev["tie_break"],
            symbol=ev["symbol"],
            side=ev["side"],
            driver_id=ev["driver_id"],
        )
    )
    attention_count = sum(1 for ev in risk_evals if ev.get("action_tier") in ("actionable", "watch"))

    return 200, {
        "status": ov_env.get("status"),
        "reason_code": ov_env.get("reason_code"),
        "as_of": ov_env.get("as_of"),
        "known_at": ov_env.get("known_at"),
        "privacy_mode": ctx.privacy_mode.value,
        "provider_id": ctx.provider.provider_id,
        "engine_id": active_engine_id,
        "overview": {**ov_data, "positions": enriched_positions},
        "cycle_weights": dict(sorted(cycle_weights.items(), key=lambda kv: -kv[1])),
        "structure_notes": structure_notes,
        "risk_metrics": risk_metrics,
        "history": hist_points,
        "risk_review": {
            "engine_id": active_engine_id,
            "attention_count": attention_count,
            "evaluations": risk_evals,
        },
    }


def _annual_returns(points: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Compound chronological NAV returns and compare adjacent SPY year ends."""
    rows: list[dict[str, Any]] = []
    benchmark_ends: dict[int, float | None] = {}
    for year, group in groupby(points, key=lambda pt: int(pt["as_of"][:4])):
        sessions = list(group)
        daily = [pt["daily_return_pct"] for pt in sessions if _is_finite_number(pt.get("daily_return_pct"))]
        portfolio = _as_float((prod(1 + r / 100 for r in daily) - 1) * 100) if daily else None
        start = benchmark_ends.get(year - 1) if rows else 0.0
        end = next((
            pt["benchmark_cumulative_return_pct"] for pt in reversed(sessions)
            if pt.get("benchmark_symbol", "SPY") == "SPY" and _is_finite_number(pt.get("benchmark_cumulative_return_pct"))
        ), None)
        benchmark_ends[year] = end
        benchmark = None
        if start is not None and start > -100 and end is not None:
            benchmark = _as_float(((1 + end / 100) / (1 + start / 100) - 1) * 100)
        rows.append({
            "year": year,
            "trading_days": len(sessions),
            "portfolio_return_pct": round(portfolio, 6) if portfolio is not None else None,
            "benchmark_return_pct": round(benchmark, 6) if benchmark is not None else None,
            "excess_pct": round(portfolio - benchmark, 6) if portfolio is not None and benchmark is not None else None,
        })
    return rows


def _realized_by_symbol(
    transactions: Sequence[Mapping[str, Any]], *, include_average_cost: bool = False,
) -> list[dict[str, Any]]:
    """Match chronological fills to FIFO lots, retaining the full precision of partial lots."""
    by_symbol: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for tx in transactions:
        if tx["action"] in ("buy", "sell") and tx["quantity"] > 0:
            by_symbol[tx["symbol"]].append(tx)

    rows: list[dict[str, Any]] = []
    for symbol, fills in by_symbol.items():
        lots: deque[tuple[float, float]] = deque()
        buys = sells = 0
        bought = sold = cost = proceeds = total_fees = 0.0
        for tx in fills:
            qty, price, fees = tx["quantity"], tx["price"], tx.get("fees") or 0.0
            total_fees += fees
            if tx["action"] == "buy":
                buys += 1
                bought += qty
                lots.append((qty, price + fees / qty))
                continue

            sells += 1
            sold += qty
            # An unmatched sell still counts as a fill. Only matched shares and
            # their proportional fees contribute to realized proceeds.
            unit_proceeds = price - fees / qty
            while qty > 1e-9 and lots:
                available, basis = lots.popleft()
                matched = min(qty, available)
                cost += matched * basis
                proceeds += matched * unit_proceeds
                qty -= matched
                if available - matched > 1e-9:
                    lots.appendleft((available - matched, basis))

        remaining = sum(qty for qty, _ in lots)
        pnl = proceeds - cost
        rows.append({
            "symbol": symbol, "buy_count": buys, "sell_count": sells,
            "buy_qty": round(bought, 10), "sell_qty": round(sold, 10),
            "remaining_qty": round(remaining, 10) if remaining > 1e-9 else 0.0,
            "realized_cost": round(cost, 8), "realized_proceeds": round(proceeds, 8),
            "realized_pnl": round(pnl, 8), "realized_pnl_pct": round(pnl / cost * 100, 6) if cost > 0 else None,
            "total_fees": round(total_fees, 8), "status": "open" if remaining > 1e-9 else "closed",
        })
        if include_average_cost:
            rows[-1]["average_cost"] = (
                round(sum(qty * basis for qty, basis in lots) / remaining, 8) if remaining > 1e-9 else None
            )
    return sorted(rows, key=lambda row: (-abs(row["realized_pnl"]), row["symbol"]))


_FORWARD_HORIZONS = (5, 20, 60)


def _forward_returns(
    bars: Sequence[Bar],
    spy: Mapping[date, float],
    *,
    day: date,
    side: str,
    price: float | None = None,
    excess_horizons: tuple[int, ...] = _FORWARD_HORIZONS,
) -> dict[str, float | None]:
    """Measure trade timing against SPY over the exact same pair of sessions."""
    forward: dict[str, float | None] = {}
    idx = bisect_left(bars, day, key=lambda bar: bar.date)
    sign = -1 if side in ("sell", "trim") else 1
    for h in _FORWARD_HORIZONS:
        forward[f"d{h}_pct"] = None
        if h in excess_horizons:
            forward[f"d{h}_excess_pct"] = None
        if idx + h >= len(bars) or side not in ("buy", "sell", "trim"):
            continue
        anchor, end = bars[idx], bars[idx + h]
        entry = price if price is not None and price > 0 else anchor.close
        timing = sign * (end.close / entry - 1) * 100
        if not isfinite(timing):
            continue
        forward[f"d{h}_pct"] = round(timing, 6)
        if h not in excess_horizons:
            continue
        start_spy, end_spy = spy.get(anchor.date), spy.get(end.date)
        if start_spy and end_spy:
            excess = timing - sign * (end_spy / start_spy - 1) * 100
            forward[f"d{h}_excess_pct"] = round(excess, 6) if isfinite(excess) else None
    return forward


def _attach_forward_returns(
    ctx: McpContext,
    transactions: Sequence[dict[str, Any]],
    decisions: Sequence[dict[str, Any]],
    as_of: date,
    *,
    decision_excess_horizons: tuple[int, ...] = (20,),
) -> dict[str, tuple[Bar, ...]]:
    """Load each symbol once, bounded by its earliest visible event and the requested close."""
    starts: dict[str, date] = {}
    for rows, key in ((transactions, "trade_date"), (decisions, "as_of")):
        for row in rows:
            symbol = row["symbol"]
            starts[symbol] = min(starts.get(symbol, as_of), parse_iso_date(row[key]))
    if not starts:
        return {}
    starts["SPY"] = min(starts.values())
    cutoff = close_cutoff(as_of)
    prices: dict[str, tuple[Bar, ...]] = {}
    for symbol, start in starts.items():
        try:
            raw = ctx.provider.get_bars(normalize_symbol(symbol), as_of=as_of, cutoff_instant=cutoff, start=start)
            prices[symbol] = filter_causal_bars(raw, as_of=as_of, cutoff_instant=cutoff)
        except (NotImplementedError, OSError, ValueError):
            prices[symbol] = ()
    spy = {bar.date: bar.close for bar in prices["SPY"]}
    for tx in transactions:
        tx["forward"] = _forward_returns(
            prices[tx["symbol"]], spy, day=parse_iso_date(tx["trade_date"]), side=tx["action"], price=tx["price"],
        )
    for event in decisions:
        event["forward"] = _forward_returns(
            prices[event["symbol"]], spy, day=parse_iso_date(event["as_of"]), side=event["side"],
            excess_horizons=decision_excess_horizons,
        )
    return prices


def _attribution_summary(transactions: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    summary = {}
    for h in _FORWARD_HORIZONS:
        returns = [v for tx in transactions if (v := tx["forward"][f"d{h}_pct"]) is not None]
        excess = [v for tx in transactions if (v := tx["forward"][f"d{h}_excess_pct"]) is not None]
        summary[f"d{h}"] = {
            "sample_count": len(returns),
            "win_rate_pct": round(100 * sum(r > 0 for r in returns) / len(returns), 6) if returns else None,
            "avg_return_pct": round(fmean(returns), 6) if returns else None,
            "avg_excess_pct": round(fmean(excess), 6) if excess else None,
            "beat_spy_rate_pct": round(100 * sum(r > 0 for r in excess) / len(excess), 6) if excess else None,
        }
    return summary


def _yearly_daily_curves(
    points: Sequence[Mapping[str, Any]],
    transactions: Sequence[Mapping[str, Any]] | None = None,
    *,
    personal: bool = False,
    symbol_bars: Mapping[str, tuple[list[str], list[float]]] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Build per-year daily YTD return curves (plus personal-only daily FIFO MTM & realized P&L)."""
    tx_list: list[Mapping[str, Any]] = []
    if personal and transactions:
        tx_list = sorted(
            (tx for tx in transactions if tx.get("symbol") and tx.get("action") in ("buy", "sell")),
            key=lambda tx: (str(tx.get("trade_date", "")), str(tx.get("known_at", ""))),
        )
    bars_lookup = symbol_bars or {}

    def _close_on_or_before(sym: str, day_str: str) -> float | None:
        entry = bars_lookup.get(sym)
        if not entry:
            return None
        dates, closes = entry
        pos = bisect_right(dates, day_str) - 1
        return closes[pos] if pos >= 0 else None

    def _mark_lots(open_lots: Mapping[str, deque[tuple[float, float]]], day_str: str) -> tuple[float, float]:
        total_cost = 0.0
        total_unrl = 0.0
        for sym, sym_lots in open_lots.items():
            if not sym_lots:
                continue
            qty_sum = 0.0
            cost_sum = 0.0
            for q, basis in sym_lots:
                qty_sum += q
                cost_sum += q * basis
            if qty_sum <= 1e-9:
                continue
            total_cost += cost_sum
            px = _close_on_or_before(sym, day_str)
            if px is not None:
                total_unrl += qty_sum * px - cost_sum
        return total_cost, total_unrl

    lots: dict[str, deque[tuple[float, float]]] = defaultdict(deque)
    tx_cursor = 0

    def _advance_txs_through(day_str: str, active_year: str | None) -> float:
        nonlocal tx_cursor
        realized_delta = 0.0
        while tx_cursor < len(tx_list) and str(tx_list[tx_cursor]["trade_date"]) <= day_str:
            tx = tx_list[tx_cursor]
            tx_cursor += 1
            action = tx.get("action")
            qty = float(tx.get("quantity") or 0.0)
            price = float(tx.get("price") or 0.0)
            fees = float(tx.get("fees") or 0.0)
            sym = str(tx.get("symbol") or "")
            if not sym or qty <= 0:
                continue
            if action == "buy":
                lots[sym].append((qty, price + fees / qty))
                continue
            unit_proceeds = price - fees / qty
            rem = qty
            tx_pnl = 0.0
            while rem > 1e-9 and lots[sym]:
                avail, basis = lots[sym].popleft()
                matched = min(rem, avail)
                tx_pnl += matched * (unit_proceeds - basis)
                rem -= matched
                if avail - matched > 1e-9:
                    lots[sym].appendleft((avail - matched, basis))
            if active_year and str(tx["trade_date"]).startswith(f"{active_year}-"):
                realized_delta += tx_pnl
        return realized_delta

    curves: dict[str, list[dict[str, Any]]] = {}
    prior_nav_end: float | None = None
    prior_bench_end: float | None = None
    prior_unrl_end: float | None = None
    for year, group in groupby(points, key=lambda pt: int(pt["as_of"][:4])):
        sessions = list(group)
        if not sessions:
            continue
        year_str = str(year)
        base_nav = prior_nav_end
        if base_nav is None or base_nav <= 0:
            first_nav = _as_float(sessions[0].get("nav_index"))
            base_nav = first_nav if first_nav and first_nav > 0 else 100.0
        base_bench = prior_bench_end if prior_bench_end is not None else 0.0

        # Establish prior-year baseline unrealized P&L for true YTD total P&L accounting.
        year_start_unrl = 0.0
        if personal:
            _advance_txs_through(f"{year - 1}-12-31", None)
            if prior_unrl_end is not None:
                year_start_unrl = prior_unrl_end
            elif any(lots.values()):
                _, year_start_unrl = _mark_lots(lots, f"{year - 1}-12-31")

        cum_realized = 0.0
        rows: list[dict[str, Any]] = []
        last_nav = base_nav
        last_bench = prior_bench_end
        last_unrl = year_start_unrl
        for pt in sessions:
            day = str(pt["as_of"])
            nav = _as_float(pt.get("nav_index"))
            ytd_ret = round((nav / base_nav - 1.0) * 100.0, 4) if nav is not None and base_nav > 0 else None
            if nav is not None and nav > 0:
                last_nav = nav
            bench_cum = (
                _as_float(pt.get("benchmark_cumulative_return_pct"))
                if pt.get("benchmark_symbol", "SPY") == "SPY"
                else None
            )
            bench_ytd = None
            if bench_cum is not None and base_bench is not None and base_bench > -100:
                bench_ytd = round(((1.0 + bench_cum / 100.0) / (1.0 + base_bench / 100.0) - 1.0) * 100.0, 4)
                last_bench = bench_cum

            row: dict[str, Any] = {
                "date": day,
                "mmdd": day[5:],
                "ytd_return_pct": ytd_ret,
                "benchmark_ytd_return_pct": bench_ytd,
            }
            if personal:
                cum_realized += _advance_txs_through(day, year_str)
                open_cost, unrl = _mark_lots(lots, day)
                last_unrl = unrl
                ytd_total = (unrl - year_start_unrl) + cum_realized
                row["ytd_realized_pnl"] = round(cum_realized, 2)
                row["unrealized_pnl"] = round(unrl, 2)
                row["unrealized_return_pct"] = round(unrl / open_cost * 100.0, 4) if open_cost > 1e-9 else None
                row["ytd_total_pnl"] = round(ytd_total, 2)
            rows.append(row)
        curves[year_str] = rows
        prior_nav_end = last_nav
        prior_bench_end = last_bench
        if personal:
            prior_unrl_end = last_unrl
    return curves


def build_trades_view(
    ctx: McpContext,
    call_mcp: CallMcpFn,
    call_trailing: CallMcpTrailingFn,
    *,
    as_of: str | None = None,
) -> tuple[int, dict[str, Any]]:
    if ctx.privacy_mode is PrivacyMode.RESEARCH:
        return 403, {
            "status": "permission_denied",
            "reason_code": "REDACTED_BY_PRIVACY_MODE",
            "privacy_mode": ctx.privacy_mode.value,
            "warnings": ["Trading desk requires privacy_mode=analytics (NAV and annual returns) or personal (full ledger)."],
            "data": None,
        }

    hist_args: dict[str, Any] = {"view": "history"}
    if as_of:
        hist_args["as_of"] = as_of
    # A rolling NAV window loses the starting benchmark and splits calendar years.
    hist_env = call_trailing("get_portfolio", hist_args, list_key="points", tail_limit=None)
    if hist_env.get("status") == "invalid_arguments":
        return 400, hist_env
    if hist_env.get("status") == "unavailable":
        return 503, hist_env
    hist_data = hist_env.get("data") or {}
    points = sorted(hist_data.get("points") or [], key=lambda pt: pt["as_of"])

    transactions: list[dict[str, Any]] = []
    decisions: list[dict[str, Any]] = []
    realized: list[dict[str, Any]] = []
    attribution = None
    ledger_status = "redacted_analytics"
    truncated = bool(hist_data.get("truncated"))
    personal = ctx.privacy_mode is PrivacyMode.PERSONAL
    symbol_bars: dict[str, tuple[list[str], list[float]]] = {}
    if personal:
        resolved = hist_env["as_of"]
        resolved_day = parse_iso_date(resolved)
        cutoff = close_cutoff(resolved_day)
        tx_args: dict[str, Any] = {"view": "transactions", "as_of": resolved}
        dec_args: dict[str, Any] = {"event_types": ["decisions"], "as_of": resolved}
        tx_env, all_txs, tx_trunc = _call_mcp_all_pages(
            call_mcp, "get_portfolio", tx_args, list_key="transactions", page_limit=200
        )
        if tx_env.get("status") == "invalid_arguments":
            return 400, tx_env
        dec_env, all_decs, dec_trunc = _call_mcp_all_pages(
            call_mcp, "get_events", dec_args, list_key="events", page_limit=100
        )
        if dec_env.get("status") == "invalid_arguments":
            return 400, dec_env
        truncated = truncated or tx_trunc or dec_trunc
        # Stable sort preserves broker order when execution clocks are tied.
        all_txs.sort(key=lambda tx: (tx["trade_date"], tx["known_at"]))
        realized = _realized_by_symbol(all_txs)
        fetched_prices = _attach_forward_returns(ctx, all_txs, all_decs, resolved_day)
        attribution = _attribution_summary(all_txs)
        for sym, sym_bars in fetched_prices.items():
            if sym_bars:
                symbol_bars[sym] = ([b.date.isoformat() for b in sym_bars], [float(b.close) for b in sym_bars])
        transactions = list(reversed(all_txs))
        decisions = list(reversed(all_decs))
        ledger_status = "ready" if transactions else "empty"

    return 200, {
        "status": "ok",
        "reason_code": "OK",
        "as_of": hist_env.get("as_of"),
        "privacy_mode": ctx.privacy_mode.value,
        "ledger_status": ledger_status,
        "truncated": truncated,
        "summary": {
            "transaction_count": len(transactions) if personal else None,
            "buy_count": sum(tx["action"] == "buy" for tx in transactions) if personal else None,
            "sell_count": sum(tx["action"] == "sell" for tx in transactions) if personal else None,
            "total_fees": round(sum(tx.get("fees") or 0.0 for tx in transactions), 2) if personal else None,
            "decision_count": len(decisions) if personal else None,
            "latest_nav": points[-1]["nav_index"] if points else None,
            "cumulative_return_pct": points[-1]["cumulative_return_pct"] if points else None,
            "benchmark_cumulative_return_pct": points[-1].get("benchmark_cumulative_return_pct") if points else None,
        },
        "history": points,
        "annual_returns": _annual_returns(points),
        "yearly_curves": _yearly_daily_curves(
            points,
            list(reversed(transactions)) if personal else None,
            personal=personal,
            symbol_bars=symbol_bars if personal else None,
        ),
        "realized_by_symbol": realized,
        "attribution_summary": attribution,
        "transactions": transactions,
        "decisions": decisions,
        "csv_schema": {
            "required": ["trade_date", "symbol", "action", "quantity", "price"],
            "optional": ["transaction_id", "known_at", "fees", "currency", "note"],
            "target_path": "./local/data/trades.csv",
        } if personal else None,
    }


def _company_ledger(ctx: McpContext, call_mcp: CallMcpFn, symbol: str, as_of: str) -> dict[str, Any]:
    if ctx.privacy_mode is not PrivacyMode.PERSONAL:
        return {
            "status": "redacted", "reason_code": "REQUIRES_PERSONAL_PRIVACY_MODE",
            "summary": None, "transactions": [], "decisions": [],
        }

    # Both tools independently check the requested symbol, session and knowledge
    # cutoff. Never compute a FIFO balance from an incomplete set of pages.
    tx_env, fills, tx_truncated = _call_mcp_all_pages(
        call_mcp, "get_portfolio", {"view": "transactions", "symbol": symbol, "as_of": as_of},
        list_key="transactions",
    )
    dec_env, decisions, dec_truncated = _call_mcp_all_pages(
        call_mcp, "get_events", {"event_types": ["decisions"], "symbols": [symbol], "as_of": as_of},
        list_key="events", page_limit=100,
    )
    if tx_truncated or dec_truncated or any(env.get("status") not in ("ok", "empty") for env in (tx_env, dec_env)):
        return {
            "status": "unavailable", "reason_code": "INCOMPLETE_LEDGER",
            "summary": None, "transactions": [], "decisions": [],
        }

    # MCP filters on canonical symbols but can retain a provider's exchange prefix.
    # Merge aliases before matching lots, preserving broker order on timestamp ties.
    for rows, date_key in ((fills, "trade_date"), (decisions, "as_of")):
        for row in rows:
            row["symbol"] = normalize_symbol(row["symbol"])
        rows.sort(key=lambda row: (row[date_key], row["known_at"]))
    realized = _realized_by_symbol(fills, include_average_cost=True)
    summary = realized[0] if realized else {
        "symbol": symbol, "buy_count": 0, "sell_count": 0, "remaining_qty": 0,
        "average_cost": None, "realized_pnl": 0, "total_fees": 0,
    }
    _attach_forward_returns(ctx, fills, decisions, parse_iso_date(as_of), decision_excess_horizons=_FORWARD_HORIZONS)
    return {
        "status": "ok", "reason_code": "OK", "summary": summary,
        "transactions": list(reversed(fills)), "decisions": list(reversed(decisions)),
    }


_CALL_QUARTER = re.compile(r"[0-9]{4}Q[1-4]")
_CALL_SECTIONS = {"prepared_remarks": "prepared_remarks", "qa": "Q&A", "operator": "operator"}


def _company_earnings_calls(
    ctx: McpContext, symbol: str, as_of: date, *, query: str | None, quarter: str | None, section: str | None,
) -> dict[str, Any]:
    quarter = (quarter or "").strip().upper()
    section = (section or "").strip().lower()
    if section == "q&a":
        section = "qa"
    if quarter and not _CALL_QUARTER.fullmatch(quarter):
        raise ValueError("call_quarter must be a quarter such as 2026Q3.")
    if section and section not in _CALL_SECTIONS:
        raise ValueError("call_section must be prepared_remarks, qa or operator.")

    # Match the evidence tool's quoted-phrase and case-insensitive keyword search.
    query = (query or "").strip()
    if len(query) > 120:
        raise ValueError("call_query must be at most 120 characters.")
    terms = [t.strip('"').strip().lower() for t in re.findall(r'"[^"]+"|\S+', query) if t.strip('"').strip()]
    if query and not terms:
        raise ValueError("call_query must contain at least one non-empty search term.")

    # The evidence tool windows the latest 12 quarters before filtering. Use
    # visible provider turns so older quarters remain selectable and searchable.
    cutoff = close_cutoff(as_of)
    search_error = None
    try:
        turns = ctx.provider.get_earnings_call_turns(symbol, as_of=as_of, cutoff_instant=cutoff)
    except (OSError, RuntimeError, ValueError):
        # An optional transcript source must not block the rest of company research.
        turns = ()
        search_error = "EARNINGS_CALLS_UNAVAILABLE"
    quarters: dict[str, dict[str, Any]] = {}
    sections: set[str] = set()
    excerpts: deque[dict[str, Any]] = deque(maxlen=None if quarter else (20 if query else 12))
    total = 0
    for turn in sorted(turns, key=lambda t: (t.event_time, t.turn_index)):
        if turn.symbol != symbol or turn.event_time > cutoff or turn.known_at > cutoff:
            continue
        sections.add(turn.section)
        period = turn.period.strip().upper()
        if period not in quarters:
            quarters[period] = {
                "period": period, "event_time": turn.event_time.isoformat(),
                "known_at": turn.known_at.isoformat(), "turn_count": 0,
                "sections": dict.fromkeys(_CALL_SECTIONS.values(), 0),
            }
        row = quarters[period]
        row["turn_count"] += 1
        row["sections"][turn.section] += 1
        row["known_at"] = max(row["known_at"], turn.known_at.isoformat())
        if (quarter and period != quarter) or (section and turn.section != _CALL_SECTIONS[section]):
            continue
        text = turn.text.lower() if terms else ""
        matches = [term for term in terms if term in text]
        if terms and not matches:
            continue
        total += 1
        excerpts.append({
            "symbol": symbol, "period": period, "event_time": turn.event_time.isoformat(),
            "known_at": turn.known_at.isoformat(), "section": turn.section, "turn_index": turn.turn_index,
            "speaker": turn.speaker, "role": turn.role, "text": turn.text, "matched_terms": matches,
        })
    return {
        # Keep nonstandard archive labels searchable but never offer an invalid filter.
        "quarters": [quarters[key] for key in sorted(quarters) if _CALL_QUARTER.fullmatch(key)],
        "available_sections": [key for key, name in _CALL_SECTIONS.items() if name in sections],
        "active_filters": {"query": query, "quarter": quarter, "section": section},
        "query": query, "excerpts": list(excerpts), "total_count": total, "search_error": search_error,
    }


def build_company_view(
    ctx: McpContext,
    call_mcp: CallMcpFn,
    call_trailing: CallMcpTrailingFn,
    symbol: str,
    *,
    engine_id: str | None = None,
    as_of: str | None = None,
    include_comparisons: bool = True,
    bars_limit: int = DEFAULT_COMPANY_BARS,
    call_query: str | None = None,
    call_quarter: str | None = None,
    call_section: str | None = None,
) -> tuple[int, dict[str, Any]]:
    canonical = normalize_symbol(symbol)
    res_args: dict[str, Any] = {
        "view": "ticker",
        "symbol": canonical,
        "include_comparisons": include_comparisons,
    }
    if engine_id:
        res_args["engine_id"] = engine_id
    if as_of:
        res_args["as_of"] = as_of
    research_env = call_mcp("get_research", res_args)
    if research_env.get("status") == "invalid_arguments":
        return 400, research_env
    if research_env.get("status") == "unavailable":
        return 503, research_env

    # Pin all secondary reads to the session resolved by ticker research.
    as_of = research_env["as_of"]
    research_data = dict(research_env.get("data") or {})
    # Ticker research omits the unit cost. Use the same dated portfolio snapshot
    # as the holdings view, requesting the position only for a personal ledger.
    pos = research_data.get("position")
    if isinstance(pos, dict) and pos.get("available"):
        personal = ctx.privacy_mode is PrivacyMode.PERSONAL
        ov_args: dict[str, Any] = {
            "view": "overview",
            "symbol": canonical,
            "as_of": as_of,
            "fields": ["currency", "positions"] if personal else ["currency"],
        }
        overview = call_mcp("get_portfolio", ov_args).get("data") or {}
        position = dict(pos)
        if overview.get("currency"):
            position["currency"] = overview["currency"]
        if personal:
            for holding in overview.get("positions") or []:
                if holding["symbol"] == canonical:
                    position["average_cost"] = _as_float(holding.get("average_cost"))
                    break
        else:
            position.pop("average_cost", None)
        research_data["position"] = position

    ts_args = {"dataset": "prices", "symbols": [canonical], "interval": "1d", "as_of": as_of}
    fund_args = {"symbols": [canonical], "period_type": "all", "periods": 8, "limit": 16, "as_of": as_of}
    calls = _company_earnings_calls(
        ctx, canonical, parse_iso_date(as_of), query=call_query, quarter=call_quarter, section=call_section,
    )

    # Wilder smoothing carries information from the entire visible series.
    # Apply the display limit only after computing the indicators.
    raw_bars_env = call_trailing(
        "get_time_series",
        ts_args,
        list_key="points",
        tail_limit=None,
    )
    raw_bars_data = raw_bars_env.get("data") or {}
    all_pts = raw_bars_data.get("points") or []
    closes = [float(p["close"]) for p in all_pts]
    sma20 = _rolling_sma(closes, 20)
    sma50 = _rolling_sma(closes, 50)
    sma200 = _rolling_sma(closes, 200)
    rsi14 = _rolling_wilder_rsi(closes, 14)

    start = max(0, len(all_pts) - bars_limit)
    enriched_bars = [
        {**all_pts[i], "sma20": sma20[i], "sma50": sma50[i], "sma200": sma200[i], "rsi14": rsi14[i]}
        for i in range(start, len(all_pts))
    ]

    funds_env = call_mcp("get_fundamentals", fund_args)

    latest_ind = enriched_bars[-1] if enriched_bars else {}
    return 200, {
        "status": research_env.get("status"),
        "reason_code": research_env.get("reason_code"),
        "as_of": research_env.get("as_of"),
        "known_at": research_env.get("known_at"),
        "privacy_mode": ctx.privacy_mode.value,
        "symbol": canonical,
        "research": research_data,
        "ledger": _company_ledger(ctx, call_mcp, canonical, as_of),
        "kline": {
            "bars": enriched_bars,
            "truncated": bool(raw_bars_data.get("truncated")),
            "rsi_method": "wilder_14",
            "latest_indicators": {
                "close": latest_ind.get("close"),
                "sma20": latest_ind.get("sma20"),
                "sma50": latest_ind.get("sma50"),
                "sma200": latest_ind.get("sma200"),
                "rsi14": latest_ind.get("rsi14"),
            },
        },
        "fundamentals": (funds_env.get("data") or {}).get("records") or [],
        "earnings_calls": calls,
    }


def build_watchlist_view(
    ctx: McpContext,
    call_mcp: CallMcpFn,
    *,
    engine_id: str | None = None,
    side: str = "all",
    actionable_only: bool = False,
    include_comparisons: bool = True,
    as_of: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Build personal-style ticker list enriched with price, return, valuation, and signal status."""
    sig_args: dict[str, Any] = {
        "view": "scan",
        "side": side,
        "actionable_only": actionable_only,
        "include_comparisons": include_comparisons,
    }
    if engine_id:
        sig_args["engine_id"] = engine_id
    if as_of:
        sig_args["as_of"] = as_of
    sig_env = call_mcp("get_research", sig_args)
    if sig_env.get("status") == "invalid_arguments":
        return 400, sig_env
    if sig_env.get("status") in ("error", "unavailable"):
        return 503, sig_env

    resolved_str = sig_env.get("as_of") or ctx.provider.latest_session().isoformat()
    resolved_day = parse_iso_date(resolved_str)
    cutoff = close_cutoff(resolved_day)
    sig_data = sig_env.get("data") or {}
    primary_evals = list(sig_data.get("primary") or [])

    inst_map: dict[str, Instrument] = {}
    for inst in ctx.provider.list_instruments():
        inst_map[normalize_symbol(inst.symbol)] = inst

    # Rank order matching personal Watchlist signal priority
    _STATE_RANK = {"actionable": 0, "watch": 1, "vetoed_actionable": 2, "quiet": 3}
    eval_by_sym: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for ev in primary_evals:
        eval_by_sym[normalize_symbol(ev.get("symbol", ""))].append(ev)

    symbols = sorted(eval_by_sym.keys()) if (side != "all" or actionable_only) else sorted(set(inst_map) | set(eval_by_sym))
    items: list[dict[str, Any]] = []
    for sym in symbols:
        inst = inst_map.get(sym)
        sym_evals = sorted(
            eval_by_sym.get(sym, []),
            key=lambda e: (_STATE_RANK.get(str(e.get("state", "quiet")), 9), -float(e.get("severity") or 0.0)),
        )
        lead = sym_evals[0] if sym_evals else None
        latest_close = ret_1d = ret_20d = pe_ttm = pe_pct = None
        fair_low = fair_high = None
        try:
            bars = filter_causal_bars(
                ctx.provider.get_bars(sym, as_of=resolved_day, cutoff_instant=cutoff, start=_safe_shift_date(resolved_day, -45)),
                as_of=resolved_day,
                cutoff_instant=cutoff,
            )
            if bars:
                latest_close = round(float(bars[-1].close), 4)
                if len(bars) >= 2 and bars[-2].close > 0:
                    ret_1d = round((bars[-1].close / bars[-2].close - 1.0) * 100.0, 2)
                if len(bars) >= 21 and bars[-21].close > 0:
                    ret_20d = round((bars[-1].close / bars[-21].close - 1.0) * 100.0, 2)
        except (NotImplementedError, OSError, ValueError):
            pass
        try:
            latest_val = ctx.provider.get_valuation(sym, as_of=resolved_day, cutoff_instant=cutoff)
            if latest_val is not None:
                pe_ttm = _as_float(latest_val.pe_ttm)
                pe_pct = _as_float(latest_val.pe_percentile_3y)
                fair_low = _as_float(latest_val.fair_value_low)
                fair_high = _as_float(latest_val.fair_value_high)
        except (NotImplementedError, OSError, ValueError):
            pass
        items.append({
            "symbol": sym,
            "name": inst.name if inst else sym,
            "asset_class": inst.asset_class.value if inst else "equity",
            "sector": inst.sector if inst else None,
            "currency": inst.currency if inst else "USD",
            "latest_close": latest_close,
            "ret_1d_pct": ret_1d,
            "ret_20d_pct": ret_20d,
            "pe_ttm": round(pe_ttm, 1) if pe_ttm is not None else None,
            "pe_percentile_3y": round(pe_pct, 1) if pe_pct is not None else None,
            "fair_value_low": fair_low,
            "fair_value_high": fair_high,
            "signal_state": lead.get("state") if lead else "quiet",
            "signal_side": lead.get("side") if lead else None,
            "signal_severity": lead.get("severity") if lead else 0.0,
            "signal_summary": lead.get("summary") if lead else None,
            "signal_summary_zh": lead.get("summary_zh") if lead else None,
            "signal_count": len(sym_evals),
        })

    items.sort(key=lambda r: (_STATE_RANK.get(r["signal_state"], 9), -float(r["signal_severity"] or 0.0), r["symbol"]))
    return 200, {
        "status": sig_env.get("status", "ok"),
        "reason_code": sig_env.get("reason_code", "OK"),
        "as_of": resolved_str,
        "known_at": sig_env.get("known_at"),
        "privacy_mode": ctx.privacy_mode.value,
        "primary_engine_id": sig_data.get("primary_engine_id"),
        "summary": sig_data.get("summary") or {},
        "items": items,
        "primary": primary_evals,
        "comparisons": sig_data.get("comparisons") or {},
    }


def build_market_risk_view(
    ctx: McpContext,
    call_mcp: CallMcpFn,
    call_trailing: CallMcpTrailingFn,
    *,
    as_of: str | None = None,
    cutoff_instant: str | None = None,
) -> tuple[int, dict[str, Any]]:
    # The market envelope can refer to an older snapshot. All datasets share the requested clock.
    clock = {"as_of": as_of or ctx.provider.latest_session().isoformat()}
    if cutoff_instant:
        clock["cutoff_instant"] = cutoff_instant
    mkt_env = call_mcp("get_research", {"view": "market", **clock})
    if mkt_env.get("status") == "invalid_arguments":
        return 400, mkt_env
    if mkt_env.get("status") == "unavailable":
        return 503, mkt_env

    mdata = mkt_env.get("data") or {}
    is_demo = ctx.provider.provider_id == "demo"
    breadth = mdata.get("breadth") or {}
    cross = mdata.get("cross_market") or {}
    rates = mdata.get("macro_rates") or {}
    indicators = mdata.get("macro_indicators") or {}
    all_macro = {**rates, **indicators}

    resolved_day = parse_iso_date(clock["as_of"])
    cutoff = parse_instant(cutoff_instant) if cutoff_instant else close_cutoff(resolved_day)
    snapshots = _market_snapshots(ctx, resolved_day, cutoff)
    snapshot = snapshots[-1] if snapshots else None
    spy_args = {"dataset": "prices", "symbols": ["SPY"], "interval": "1d", **clock}
    spy_env = call_trailing("get_time_series", spy_args, list_key="points", tail_limit=None)
    spy_data = spy_env.get("data") or {}
    spy = {pt["date"]: float(pt["close"]) for pt in spy_data.get("points") or []}
    spy_closes = list(spy.values())[-220:]
    spy_ret_5d_pct = (
        round((spy_closes[-1] / spy_closes[-6] - 1.0) * 100.0, 2)
        if len(spy_closes) >= 6 and spy_closes[-6] > 0
        else None
    )
    spy_by_date: dict[date, float] = {}
    for day_str, px_val in spy.items():
        try:
            spy_by_date[parse_iso_date(day_str)] = px_val
        except ValueError:
            continue

    macro_tapes: dict[str, list[tuple[date, float]]] = {}
    for sid in (
        "DGS2", "DGS10", "DGS30", "T10Y2Y", "DFII10", "T10YIE",
        "DFEDTARL", "DFEDTARU", "FEDFUNDS", "RTWEXBGS", "DTWEXBGS",
        "CPIAUCSL", "UNRATE", "BAMLH0A0HYM2", "BAMLC0A0CM", "NFCI",
        "MOVE", "DXY", "GLD", "USDJPY", "DEXJPUS", "BTCUSD",
    ):
        tape = _load_visible_macro_tape(ctx, sid, resolved_day, cutoff)
        if tape:
            macro_tapes[sid] = tape

    credit = _credit_conditions(
        all_macro,
        snapshot,
        ctx=ctx,
        resolved_day=resolved_day,
        cutoff=cutoff,
        snapshots=snapshots,
        spy_ret_5d_pct=spy_ret_5d_pct,
        macro_tapes=macro_tapes,
    )
    sectors = _sector_strength(ctx, resolved_day, cutoff, spy, snapshot)
    spy_last = spy_closes[-1] if spy_closes else None
    spx_est = round(spy_last * 10.0, 2) if spy_last is not None else None

    trigger_bars: dict[str, tuple[Bar, ...]] = {}
    for sym in ("SPY", "QQQ"):
        try:
            raw_b = ctx.provider.get_bars(sym, as_of=resolved_day, cutoff_instant=cutoff)
            causal_b = filter_causal_bars(raw_b, as_of=resolved_day, cutoff_instant=cutoff)
            if causal_b:
                trigger_bars[sym] = causal_b
        except (NotImplementedError, OSError, ValueError):
            continue
    unrate_vals = [v for _, v in macro_tapes.get("UNRATE", ())]
    systematic_triggers = build_systematic_triggers(trigger_bars, unrate_values=unrate_vals)
    trend_style = systematic_triggers.get("trend_style") or {}

    macro_vix: list[MacroPoint] = []
    if "VIXCLS" in all_macro:
        # A full FRED series can span decades. Filter revisions once before taking the daily tail.
        macro_vix = [
            p for p in ctx.provider.get_macro_series("VIXCLS", as_of=resolved_day, cutoff_instant=cutoff)
            if is_visible(p.observation_date, p.known_at, as_of=resolved_day, cutoff_instant=cutoff)
        ]
    vix_series = _vix_history(snapshots, macro_vix, spy)
    vix_streak = _vix_streak_meta(vix_series)
    latest = vix_series[-1] if vix_series else {}
    vix_val = latest.get("vix")
    vix3m_val = snapshot.vix3m if not latest and snapshot else latest.get("vix3m")
    ratio = snapshot.vix_term_ratio if not latest and snapshot else latest.get("ratio")
    prior_inverted = ratio is not None and ratio < 1.0 and _recent_vix_inversion(vix_series, spy)
    vix_regime_zh, vix_regime_en, vix_tone = _classify_vix_regime(vix_val, ratio, prior_inverted=prior_inverted)
    ratio_display = f"{ratio:.3f}" if ratio is not None else "—"
    # Presentation rounding must not imply a crossing of the inversion threshold.
    if ratio is not None and ratio < 1.0 and ratio_display == "1.000":
        ratio_display = "<1.000"

    sma30 = _rolling_sma(spy_closes, 30)[-1] if len(spy_closes) >= 30 else None
    sma50 = _rolling_sma(spy_closes, 50)[-1] if len(spy_closes) >= 50 else None
    sma200 = _rolling_sma(spy_closes, 200)[-1] if len(spy_closes) >= 200 else None

    def _dist(level: float | None) -> float | None:
        return round((spy_last / level - 1.0) * 100.0, 2) if (spy_last is not None and level and level > 0) else None

    if spy_last is None:
        trend_tone, trend_label_zh, trend_label_en = "muted", "暂缺", "Unavailable"
    elif sma50 is None and sma200 is None:
        trend_tone, trend_label_zh, trend_label_en = "muted", "均线样本不足", "Insufficient History"
    elif sma50 is not None and sma200 is not None and spy_last > sma50 > sma200:
        trend_tone, trend_label_zh, trend_label_en = "calm", "多头排列", "Bullish Stack"
    elif sma200 is not None and spy_last < sma200:
        trend_tone, trend_label_zh, trend_label_en = "alert", "跌破长期均线", "Below SMA200"
    else:
        trend_tone, trend_label_zh, trend_label_en = "watch", "震荡整理", "Consolidating"

    # Implied ±1σ expected move table using exact 252 trading-day scaling (round ONLY after computing points)
    expected_moves: list[dict[str, Any]] = []
    if vix_val is not None and spx_est is not None:
        for key, label_zh, label_en, trading_days in (
            ("1d", "1 个交易日", "1 Trading Day", 1.0),
            ("1w", "1 周（5 日）", "1 Week (5d)", 5.0),
            ("1m", "1 个月（21 日）", "1 Month (21d)", 21.0),
        ):
            raw_pct = vix_val * sqrt(trading_days / _TRADING_DAYS_PER_YEAR)
            raw_pts = spx_est * raw_pct / 100.0
            expected_moves.append(
                {
                    "horizon": key,
                    "label_zh": label_zh,
                    "label_en": label_en,
                    "pct": round(raw_pct, 2),
                    "points": round(raw_pts, 1),
                    "low": round(spx_est - raw_pts, 1),
                    "high": round(spx_est + raw_pts, 1),
                }
            )

    # Read actual nested cross-market observations (dxy, wti, copper/gold, dgs10)
    dxy_info = _extract_cross_metric(cross, "dxy")
    wti_info = _extract_cross_metric(cross, "wti", "wti_oil")
    copper_info = _extract_cross_metric(cross, "copper")
    gold_info = _extract_cross_metric(cross, "gold")
    dgs10_cross = _extract_cross_metric(cross, "dgs10")

    dxy_val = dxy_info["value"]
    dxy_5d_pct = dxy_info["change_5d_pct"]
    dxy_20d_pct = dxy_info["change_20d_pct"]
    oil_val = wti_info["value"]
    copper_val = copper_info["value"]
    gold_val = gold_info["value"]

    dxy_series: list[dict[str, Any]] = []
    for snap in snapshots[-60:]:
        snap_cross = {k: dict(v) for k, v in snap.cross_market}
        dxy_pt = _as_float((snap_cross.get("dxy") or {}).get("value"))
        if dxy_pt is not None:
            dxy_series.append({"date": snap.as_of.isoformat(), "value": round(dxy_pt, 2)})
    if not dxy_series and is_demo and dxy_val is not None:
        start_val = dxy_val / (1.0 + (dxy_20d_pct or 0.0) / 100.0)
        day15_val = dxy_val / (1.0 + (dxy_5d_pct or 0.0) / 100.0)
        for i in range(21):
            if i <= 15:
                frac = i / 15.0
                val = start_val + (day15_val - start_val) * frac
            else:
                frac = (i - 15) / 5.0
                val = day15_val + (dxy_val - day15_val) * frac
            dxy_series.append({"date": _safe_shift_date(resolved_day, -(20 - i)).isoformat(), "value": round(val, 2)})

    def _latest_cross_entry(key: str) -> tuple[str | None, Mapping[str, Any]]:
        if isinstance(cross.get(key), Mapping):
            return (snapshot.as_of.isoformat() if snapshot else None), cross[key]
        for snap in reversed(snapshots[-5:]):
            snap_cross = {k: dict(v) for k, v in snap.cross_market}
            if isinstance(snap_cross.get(key), Mapping):
                return snap.as_of.isoformat(), snap_cross[key]
        return None, {}

    equal_weight_proxies: list[dict[str, Any]] = []
    for pair_label, raw_key in (
        ("RSP / SPY", "rsp_spy"),
        ("QQQE / QQQ", "qqqe_qqq"),
    ):
        ew_as_of, raw_entry = _latest_cross_entry(raw_key)
        diff5 = _as_float(raw_entry.get("change_5d_pct"))
        diff20 = _as_float(raw_entry.get("change_20d_pct"))
        if diff5 is not None or diff20 is not None:
            equal_weight_proxies.append({
                "pair": pair_label,
                "as_of": ew_as_of,
                "diff_5d_pp": diff5,
                "diff_20d_pp": diff20,
                "ew_5d_pct": _as_float(raw_entry.get("ew_5d_pct")),
                "cap_5d_pct": _as_float(raw_entry.get("cap_5d_pct")),
                "ew_20d_pct": _as_float(raw_entry.get("ew_20d_pct")),
                "cap_20d_pct": _as_float(raw_entry.get("cap_20d_pct")),
            })

    spx50 = _as_float(breadth.get("spx_above_sma50_pct"))
    breadth_tone = (
        "calm" if (spx50 is not None and spx50 >= 55)
        else ("alert" if (spx50 is not None and spx50 < 35) else ("watch" if spx50 is not None else "muted"))
    )
    gamma_dir = snapshot.gamma_direction if snapshot else None
    gamma_flip_spx = snapshot.gamma_flip_spx if snapshot else None
    if is_demo and vix_val is not None:
        gamma_dir = gamma_dir or ("positive" if vix_val < 20.0 else "negative")
        if spx_est is not None and gamma_flip_spx is None:
            gamma_flip_spx = round(spx_est * 0.985, 0)

    dxy_tape: list[tuple[date, float]] = list(macro_tapes.get("DXY") or ())
    if not dxy_tape:
        for s in snapshots:
            sc = {k: dict(v) for k, v in s.cross_market}
            dxy_entry = sc.get("dxy")
            if isinstance(dxy_entry, Mapping) and _is_finite_number(dxy_entry.get("value")):
                dxy_tape.append((s.as_of, float(dxy_entry["value"])))
    rate_regime = compute_rate_regime(macro_tapes, spy_by_date)
    policy_rate = compute_policy_rate(macro_tapes)
    usd_richness = compute_usd_richness(macro_tapes, dxy_tape, dxy_latest_override=dxy_info)
    cross_asset_linkages = compute_cross_asset_linkages(macro_tapes, spy_by_date, dxy_tape)

    # Privacy-gated portfolio risk linkage (Beta & asset weights only — zero dollar amounts in analytics)
    portfolio_context: dict[str, Any] | None = None
    if ctx.privacy_mode is not PrivacyMode.RESEARCH:
        try:
            pf_args: dict[str, Any] = {"as_of": clock["as_of"]}
            if cutoff_instant:
                pf_args["cutoff_instant"] = cutoff_instant
            pf_ov_env = call_mcp("get_portfolio", {"view": "overview", **pf_args})
            pf_hist_env = call_trailing("get_portfolio", {"view": "history", **pf_args}, list_key="points", tail_limit=260)
            pf_ov = pf_ov_env.get("data") if pf_ov_env.get("status") == "ok" else None
            pf_pts = (pf_hist_env.get("data") or {}).get("points") or [] if pf_hist_env.get("status") == "ok" else []
            if pf_ov or pf_pts:
                rm_pf = (
                    _compute_portfolio_risk_metrics(
                        pf_pts,
                        rf_annual=0.0,
                        rf_label="",
                        rf_label_en="",
                        rf_source="none",
                    )
                    if len(pf_pts) >= 20
                    else {}
                )
                beta_d = _as_float(rm_pf.get("beta_vs_benchmark"))
                w1_pct = next((h["pct"] for h in expected_moves if h["horizon"] == "1w"), None)
                cls_weights = (pf_ov or {}).get("asset_class_weights") or {}
                eq_w = _as_float(cls_weights.get("equity")) or 0.0
                etf_w = _as_float(cls_weights.get("etf")) or 0.0
                bond_w = (
                    _as_float(cls_weights.get("fixed_income"))
                    or _as_float(cls_weights.get("bond"))
                    or _as_float(cls_weights.get("treasury"))
                    or 0.0
                )
                portfolio_context = {
                    "available": beta_d is not None or bool(cls_weights),
                    "as_of": pf_ov_env.get("as_of") or resolved_day.isoformat(),
                    "beta_daily": beta_d,
                    "weekly_move_pct": round(abs(beta_d * w1_pct), 2) if (beta_d is not None and w1_pct is not None) else None,
                    "equity_weight": round(eq_w + etf_w, 4) if cls_weights else None,
                    "bond_weight": round(bond_w, 4) if cls_weights else None,
                }
        except Exception:  # noqa: BLE001
            portfolio_context = None

    dgs10_val = _as_float(rates.get("DGS10", {}).get("value"))
    if dgs10_val is None and rate_regime and rate_regime["series"].get("DGS10"):
        dgs10_val = _as_float(rate_regime["series"]["DGS10"].get("latest"))
    if dgs10_val is None:
        dgs10_val = dgs10_cross["value"]
    dgs2_val = _as_float(rates.get("DGS2", {}).get("value"))
    if dgs2_val is None and rate_regime and rate_regime["series"].get("DGS2"):
        dgs2_val = _as_float(rate_regime["series"]["DGS2"].get("latest"))
    t10y2y_val = _as_float(all_macro.get("T10Y2Y", {}).get("value"))
    spread_2s10s = (
        round(dgs10_val - dgs2_val, 2)
        if (dgs10_val is not None and dgs2_val is not None)
        else t10y2y_val
    )

    sections_present = sum(
        1
        for flag in (
            any(x is not None for x in (vix_val, vix3m_val, ratio)),
            spy_last is not None,
            any(v is not None for k, v in breadth.items() if k.endswith("_pct"))
            or gamma_dir is not None or gamma_flip_spx is not None or bool(equal_weight_proxies),
            any(x is not None for x in (dxy_val, oil_val, copper_val, gold_val, dgs10_val, dgs2_val, spread_2s10s)),
            any(credit[k] is not None for k in ("hy_oas_bp", "ig_oas_bp", "move_index", "nfci")),
            bool(sectors),
        )
        if flag
    )
    status = "empty" if sections_present == 0 else ("ok" if sections_present >= 3 else "partial")
    reason_code = "NO_MARKET_RISK_DATA" if status == "empty" else ("OK" if status == "ok" else "PARTIAL_MARKET_RISK")
    dist200 = _dist(sma200)

    # Synthesize 5-pillar clickable overview matching personal Slopberg
    ts_reg = (trend_style.get("regime") or {})
    ts_tone = ts_reg.get("tone") or trend_tone
    if trend_style.get("near_threshold") or trend_style.get("crossover_projection"):
        if ts_tone == "calm":
            ts_tone = "watch"
    nearest_tr = (systematic_triggers.get("nearest_triggers") or [None])[0]
    ts_value_zh = " · ".join(p for p in (ts_reg.get("label_zh") or trend_label_zh, trend_style.get("style_label_zh")) if p)
    ts_value_en = " · ".join(p for p in (ts_reg.get("label_en") or trend_label_en, trend_style.get("style_label_en")) if p)
    ts_detail_zh = (
        f"{nearest_tr['symbol']} {nearest_tr['line']} {nearest_tr['next_close_move_pct']:+.2f}%"
        if nearest_tr and _is_finite_number(nearest_tr.get("next_close_move_pct"))
        else (f"SPY {spy_last:.2f} · SMA200 {f'{dist200:+.1f}%' if dist200 is not None else '—'}" if spy_last is not None else "—")
    )

    ew_lead = equal_weight_proxies[0] if equal_weight_proxies else None
    breadth_val_zh = (
        f"SPX>50D {spx50:.1f}%" if spx50 is not None
        else (f"RSP−SPY 20D {ew_lead['diff_20d_pp']:+.2f}pp" if ew_lead and ew_lead.get("diff_20d_pp") is not None else "—")
    )
    breadth_det_zh = (
        "正 Gamma（波动收敛）" if gamma_dir == "positive"
        else ("负 Gamma（波动放大）" if gamma_dir == "negative"
              else (f"5D {ew_lead['diff_5d_pp']:+.2f}pp · 等权代理" if ew_lead and ew_lead.get("diff_5d_pp") is not None else "—"))
    )
    breadth_det_en = (
        "Positive Gamma (Pinning)" if gamma_dir == "positive"
        else ("Negative Gamma (Amplified)" if gamma_dir == "negative"
              else (f"5D {ew_lead['diff_5d_pp']:+.2f}pp · EW proxy" if ew_lead and ew_lead.get("diff_5d_pp") is not None else "—"))
    )
    if spx50 is None and ew_lead and ew_lead.get("diff_20d_pp") is not None:
        breadth_tone = "watch" if ew_lead["diff_20d_pp"] <= -1.5 else "calm"

    yen_surge = bool((cross_asset_linkages or {}).get("usdjpy", {}).get("yen_surge_flag"))
    rc_tone = (
        "alert" if credit.get("tone") == "alert"
        else ("watch" if (credit.get("tone") == "watch" or yen_surge or (dxy_20d_pct is not None and abs(dxy_20d_pct) >= 2.0))
              else ("calm" if (credit.get("tone") == "calm" or dgs10_val is not None or dxy_val is not None) else "muted"))
    )
    rc_val_zh = (
        "信用平稳" if credit.get("confirmation_status") == "calm"
        else (credit.get("summary_zh") if credit.get("tone") in ("alert", "watch") else (f"10Y {dgs10_val:.2f}%" if dgs10_val is not None else "—"))
    )
    rc_val_en = (
        "Credit Calm" if credit.get("confirmation_status") == "calm"
        else (credit.get("summary_en") if credit.get("tone") in ("alert", "watch") else (f"10Y {dgs10_val:.2f}%" if dgs10_val is not None else "—"))
    )
    rc_detail_parts = []
    if dgs10_val is not None:
        rc_detail_parts.append(f"10Y {dgs10_val:.2f}%")
    if dxy_20d_pct is not None:
        rc_detail_parts.append(f"DXY 20D {dxy_20d_pct:+.2f}%")
    elif dxy_val is not None:
        rc_detail_parts.append(f"DXY {dxy_val:.2f}")
    rc_detail = " · ".join(rc_detail_parts) if rc_detail_parts else "—"

    pf_beta = (portfolio_context or {}).get("beta_daily")
    pf_w1 = (portfolio_context or {}).get("weekly_move_pct")
    pf_eq = (portfolio_context or {}).get("equity_weight")
    pf_tone = "watch" if (pf_beta is not None and pf_beta >= 1.5) else ("calm" if pf_beta is not None else "muted")
    pf_val_zh = f"日 Beta {pf_beta:.2f}" if pf_beta is not None else ("研究模式已隐藏" if ctx.privacy_mode is PrivacyMode.RESEARCH else "—")
    pf_val_en = f"Beta {pf_beta:.2f}" if pf_beta is not None else ("Hidden in research" if ctx.privacy_mode is PrivacyMode.RESEARCH else "—")
    pf_det_parts_zh = []
    pf_det_parts_en = []
    if pf_w1 is not None:
        pf_det_parts_zh.append(f"1周随大盘 ±{pf_w1:.2f}%")
        pf_det_parts_en.append(f"1W ±{pf_w1:.2f}% vs SPX")
    if pf_eq is not None:
        pf_det_parts_zh.append(f"股票 {pf_eq * 100:.0f}%")
        pf_det_parts_en.append(f"Equity {pf_eq * 100:.0f}%")

    overview_tiles = [
        {
            "id": "vix",
            "target": "mr-vix",
            "label_zh": "波动与期限",
            "label_en": "Vol & Term",
            "value": f"R {ratio_display} · {vix_regime_zh}" if ratio is not None else (f"VIX {vix_val:.2f}" if vix_val is not None else "—"),
            "value_en": f"R {ratio_display} · {vix_regime_en}" if ratio is not None else (f"VIX {vix_val:.2f}" if vix_val is not None else "—"),
            "detail": f"VIX {vix_val:.2f} / VIX3M {vix3m_val:.2f}" if (vix_val is not None and vix3m_val is not None) else (f"VIX {vix_val:.2f}" if vix_val is not None else "—"),
            "tone": vix_tone,
        },
        {
            "id": "trend",
            "target": "mr-trend",
            "label_zh": "趋势与触发位",
            "label_en": "Trend & Triggers",
            "value": ts_value_zh or "—",
            "value_en": ts_value_en or "—",
            "detail": ts_detail_zh,
            "tone": ts_tone,
        },
        {
            "id": "breadth",
            "target": "mr-breadth",
            "label_zh": "宽度与 Gamma",
            "label_en": "Breadth & Gamma",
            "value": breadth_val_zh,
            "value_en": breadth_val_zh,
            "detail": breadth_det_zh,
            "detail_en": breadth_det_en,
            "tone": breadth_tone,
        },
        {
            "id": "rates_credit",
            "target": "mr-credit",
            "label_zh": "利率、信用与美元",
            "label_en": "Rates, Credit & USD",
            "value": rc_val_zh,
            "value_en": rc_val_en,
            "detail": rc_detail,
            "tone": rc_tone,
        },
        {
            "id": "portfolio",
            "target": "mr-portfolio",
            "label_zh": "组合敞口",
            "label_en": "Portfolio Exposure",
            "value": pf_val_zh,
            "value_en": pf_val_en,
            "detail": " · ".join(pf_det_parts_zh) if pf_det_parts_zh else "—",
            "detail_en": " · ".join(pf_det_parts_en) if pf_det_parts_en else "—",
            "tone": pf_tone,
        },
    ]
    alert_tiles = [t for t in overview_tiles if t["tone"] == "alert"]
    watch_tiles = [t for t in overview_tiles if t["tone"] == "watch"]
    ov_tone = "muted" if status == "empty" else ("alert" if alert_tiles else ("watch" if watch_tiles else "calm"))
    ov_posture_zh = "数据暂缺" if status == "empty" else ("多项警戒" if alert_tiles else ("局部留意" if watch_tiles else "整体平稳"))
    ov_posture_en = "No Data" if status == "empty" else ("Alerts Active" if alert_tiles else ("Partial Watch" if watch_tiles else "Constructive"))
    ov_summary_zh = (
        "暂无可用市场风险数据。" if status == "empty"
        else ("，".join(f"{t['label_zh']}（{t['value']}）" for t in (alert_tiles + watch_tiles)) + "。"
              if (alert_tiles or watch_tiles)
              else "波动、趋势、市场宽度、利率信用美元和组合敞口均未触发警戒。")
    )
    ov_summary_en = (
        "No market risk readings loaded." if status == "empty"
        else ("; ".join(f"{t['label_en']} ({t['value_en']})" for t in (alert_tiles + watch_tiles)) + "."
              if (alert_tiles or watch_tiles)
              else "Volatility, trend, breadth, rates/credit/USD, and portfolio exposure are all calm.")
    )

    return 200, {
        "status": status,
        "reason_code": reason_code,
        "as_of": resolved_day.isoformat(),
        "privacy_mode": ctx.privacy_mode.value,
        "overview": {
            "tone": ov_tone,
            "posture_zh": ov_posture_zh,
            "posture_en": ov_posture_en,
            "alert_count": len(alert_tiles),
            "watch_count": len(watch_tiles),
            "summary_zh": ov_summary_zh,
            "summary_en": ov_summary_en,
            "tiles": overview_tiles,
        },
        "vix": {
            "vix": vix_val,
            "vix3m": vix3m_val,
            "ratio": ratio,
            "ratio_display": ratio_display,
            "regime": vix_regime_zh,
            "regime_en": vix_regime_en,
            "tone": vix_tone,
            **vix_streak,
            "series": vix_series,
            "rules": _VIX_RULES,
        },
        "credit": credit,
        "sectors": sectors,
        "expected_moves": {
            "spx_ref": spx_est,
            "spx_proxy_source": "SPY×10" if spx_est is not None else None,
            "vix": vix_val,
            "horizons": expected_moves,
        },
        "breadth": {
            "spx_above_sma50_pct": spx50,
            "spx_above_sma200_pct": _as_float(breadth.get("spx_above_sma200_pct")),
            "ndx_above_sma50_pct": _as_float(breadth.get("ndx_above_sma50_pct")),
            "ndx_above_sma200_pct": _as_float(breadth.get("ndx_above_sma200_pct")),
            "gamma_direction": gamma_dir,
            "gamma_flip_spx": gamma_flip_spx,
            "equal_weight": equal_weight_proxies,
        },
        "trend_style": trend_style,
        "systematic_triggers": systematic_triggers,
        "rate_regime": rate_regime,
        "usd_richness": usd_richness,
        "cross_asset_linkages": cross_asset_linkages,
        "portfolio_context": portfolio_context,
        "cross_market": {
            "wti_oil": oil_val,
            "wti_5d_pct": wti_info["change_5d_pct"],
            "wti_20d_pct": wti_info["change_20d_pct"],
            "copper": copper_val,
            "copper_5d_pct": copper_info["change_5d_pct"],
            "copper_20d_pct": copper_info["change_20d_pct"],
            "gold": gold_val,
            "gold_5d_pct": gold_info["change_5d_pct"],
            "gold_20d_pct": gold_info["change_20d_pct"],
            "dxy": dxy_val,
            "dxy_5d_pct": dxy_5d_pct,
            "dxy_20d_pct": dxy_20d_pct,
            "dxy_series": dxy_series,
            "dgs10": dgs10_val,
            "dgs2": dgs2_val,
            "spread_2s10s": spread_2s10s,
            "policy_rate": policy_rate,
        },
        "trend": {
            "symbol": "SPY",
            "close": spy_last,
            "truncated": bool(spy_data.get("truncated")),
            "regime_label": trend_label_zh,
            "regime_label_en": trend_label_en,
            "tone": trend_tone,
            "lines": [
                {"name": "SMA 30", "level": sma30, "distance_pct": _dist(sma30)},
                {"name": "SMA 50", "level": sma50, "distance_pct": _dist(sma50)},
                {"name": "SMA 200", "level": sma200, "distance_pct": _dist(sma200)},
            ],
        },
    }


def _demo_funding(resolved_day: date) -> dict[str, Any]:
    # Use the same weekday session convention as the demo provider.
    series: list[dict[str, Any]] = []
    day = resolved_day
    while len(series) < 60:
        if day.weekday() < 5:
            lag = len(series)
            series.append({
                "date": day.isoformat(),
                "sofr_effr_bp": round(4 - 0.09 * lag + 2.5 * sin(lag / 4) + 1.3 * sin(lag * 1.7), 1),
                "on_rrp_b": round(42.8 + 1.2 * lag + 7 * sin(lag / 3), 1),
            })
        if day == date.min:
            break
        day -= timedelta(days=1)
    return {
        "sofr_pct": 4.17,
        "effr_pct": 4.13,
        "iorb_pct": 4.15,
        "sofr_effr_bp": series[0]["sofr_effr_bp"],
        "srf_usage_b": 0.2,
        "series": series[::-1],
    }


def _demo_settlements(resolved_day: date, weeks: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    # Net issuance drains reserves. Match the forward model for the first eight weeks.
    weekly_net = [-week["debt_net_b"] for week in weeks] + [14.5, 8.0, 24.0, -4.5, 12.5]
    rows: list[dict[str, Any]] = []
    end = _safe_shift_date(resolved_day, 90)
    for index, net in enumerate(weekly_net):
        offset = 7 * index + 1
        if offset > (end - resolved_day).days:
            break
        start = resolved_day + timedelta(days=offset)
        week_end = min(_safe_shift_date(start, 6), end)
        # Tuesday bill rollovers, plus a mid-month or month-end coupon settlement.
        # Include the prior weekend in case a coupon rolls into this week on Monday.
        for delta in range(-2, 7):
            day = _safe_shift_date(start, delta)
            if day.day != 15 and _safe_shift_date(day, 1).month == day.month:
                continue
            coupon = _safe_shift_date(day, 7 - day.weekday()) if day.weekday() >= 5 else day
            if not start <= coupon <= week_end:
                continue
            rows.append({
                "date": coupon.isoformat(), "security_type": "Coupon",
                "gross_issuance_b": 125.0, "maturities_b": 98.0, "net_settlement_b": 27.0,
                "note_zh": "中长期国债交割", "note_en": "Treasury note and bond settlement",
            })
            net -= 27.0
            break
        bill = _safe_shift_date(start, (1 - start.weekday()) % 7)
        if bill > week_end or bill.weekday() != 1:
            break
        gross = 180.0 + 5 * (index % 4)
        rows.append({
            "date": bill.isoformat(), "security_type": "Bill",
            "gross_issuance_b": gross, "maturities_b": round(gross - net, 1), "net_settlement_b": round(net, 1),
            "note_zh": "短期国债滚动发行", "note_en": "Treasury bill rollover",
        })
    return sorted(rows, key=lambda row: row["date"])


def build_liquidity_view(
    ctx: McpContext,
    *,
    as_of: str | None = None,
) -> tuple[int, dict[str, Any]]:
    resolved_day = parse_iso_date(as_of) if as_of else ctx.provider.latest_session()
    raw_custom = _read_optional_local_json(ctx, "liquidity.json")
    sanitized = _sanitize_liquidity_payload(raw_custom, resolved_day)
    if sanitized is not None:
        # Hydrate FOMC statement paragraph diff from local macro_calendar.json into policy tab (PIT-validated)
        if "policy" in sanitized:
            raw_cal = _read_optional_local_json(ctx, "macro_calendar.json")
            _, fomc_diff, fomc_minutes = _sanitize_calendar_payload(raw_cal, resolved_day)
            if fomc_diff is not None:
                sanitized["policy"]["fomc_diff"] = fomc_diff
            if fomc_minutes is not None:
                sanitized["policy"]["fomc_minutes"] = fomc_minutes
        return 200, {**sanitized, "privacy_mode": ctx.privacy_mode.value, "source": ctx.provider.provider_id}

    if ctx.provider.provider_id != "demo":
        return 200, {
            "status": "empty",
            "reason_code": "NO_LOCAL_LIQUIDITY",
            "as_of": resolved_day.isoformat(),
            "privacy_mode": ctx.privacy_mode.value,
            "source": ctx.provider.provider_id,
            "summary": None,
            "forward_weeks": [],
        }

    # Coherent 8-week Treasury/TGA reserve impact model (bank reserve perspective: + release, - drain)
    raw_weeks = [
        ("W1", "季末", "Qtr-End", 24.1, -37.4, 91.2, 84.7, -60.6, "季末结算与社保批次释放，国债净发行部分对冲。", "Quarter-end benefit outlays offset partially by net Treasury issuance."),
        ("W2", "", "", -6.2, -52.0, 41.5, 18.4, -24.6, "常规国债滚动发行，财政收支接近平衡。", "Routine bill rollovers; fiscal flows near neutral."),
        ("W3", "税期", "Tax", -70.5, -124.0, -18.2, -45.2, -25.3, "企业与个人预估税入库叠加中长期国债交割，形成八周最强回笼。", "Estimated tax receipts plus coupon settlements create the largest weekly reserve drain."),
        ("W4", "", "", 15.4, -34.0, 68.0, 39.2, -23.8, "税期回落，财政常规支出小幅回补银行准备金。", "Post-tax outlays modestly replenish bank reserves."),
        ("W5", "FOMC", "FOMC", -31.2, -82.5, 19.8, -11.0, -20.2, "FOMC 窗口与月末国债交割，需同步跟踪 SOFR-EFFR 利差。", "FOMC window plus month-end Treasury settlements; monitor SOFR-EFFR spread."),
        ("W6", "", "", 110.1, 32.5, 184.0, 128.6, -18.5, "月初社保、医保与利息集中支付，预计形成最大单周流动性释放。", "Start-of-month Social Security, Medicare, and coupon disbursements drive peak reserve release."),
        ("W7", "", "", 10.3, -40.5, 62.0, 26.8, -16.5, "净影响趋于温和，重点核对短债拍卖规模变化。", "Moderate net reserve flow; watch T-bill auction sizing."),
        ("W8", "", "", 24.0, -28.0, 78.5, 42.0, -18.0, "远期按历史同期财政收支中位数估算，其他联储科目保持不变。", "Outer week anchored to seasonal fiscal medians holding other Fed items constant."),
    ]
    weeks: list[dict[str, Any]] = []
    cum_b, cum_t, cum_l = 0.0, 0.0, 0.0
    for idx, (wk, tag_zh, tag_en, base, tight, loose, tax_spend, debt_net, note_zh, note_en) in enumerate(raw_weeks):
        w_start = _safe_shift_date(resolved_day, idx * 7 + 1)
        w_end = _safe_shift_date(w_start, 6)
        cum_b = round(cum_b + base, 2)
        cum_t = round(cum_t + tight, 2)
        cum_l = round(cum_l + loose, 2)
        weeks.append(
            {
                "week": wk,
                "tag": tag_zh,
                "tag_en": tag_en,
                "start_date": w_start.isoformat(),
                "end_date": w_end.isoformat(),
                "base_b": base,
                "tight_b": tight,
                "loose_b": loose,
                "tax_spend_b": tax_spend,
                "debt_net_b": debt_net,
                "cum_base_b": cum_b,
                "cum_tight_b": cum_t,
                "cum_loose_b": cum_l,
                "note": note_zh,
                "note_en": note_en,
            }
        )

    funding = _demo_funding(resolved_day)
    return 200, {
        "status": "ok",
        "reason_code": "OK",
        "as_of": resolved_day.isoformat(),
        "privacy_mode": ctx.privacy_mode.value,
        "source": ctx.provider.provider_id,
        "summary": {
            "regime": "watch",
            "regime_label_zh": "观察 · 缓冲偏薄",
            "regime_label_en": "Watch · Thin Buffer",
            "headline_zh": "ON RRP 已降至 500 亿美元以下，后续税期与国债交割冲击将更直接传导至银行准备金与回购利差。",
            "headline_en": "ON RRP sits below $50B; upcoming tax receipts and Treasury settlements pass through more directly into bank reserves and repo spreads.",
            "tga_b": 742.5,
            "on_rrp_b": funding["series"][-1]["on_rrp_b"],
            "reserves_b": 3218.4,
            "sofr_effr_bp": funding["sofr_effr_bp"],
        },
        "forward_weeks": weeks,
        "funding": funding,
        "settlements": _demo_settlements(resolved_day, weeks),
        "anchors": {
            "as_of": resolved_day.isoformat(),
            "tga_start_b": 742.5,
            "targets": [
                {"label": "季末 TGA 基准假设", "label_en": "Quarter-End TGA Base", "value_b": 750.0},
                {"label": "税期 TGA 峰值情景", "label_en": "Tax-Peak TGA Scenario", "value_b": 860.0},
                {"label": "财政支出回落情景", "label_en": "Fiscal Drawdown Scenario", "value_b": 650.0},
            ],
        },
        "balance_sheet": [
            {"item_zh": "联储总资产 (WALCL)", "item_en": "Fed Total Assets (WALCL)", "level_b": 6892.0, "wow_b": -14.2, "role": "supply"},
            {"item_zh": "财政部一般账户 (TGA)", "item_en": "Treasury General Account (TGA)", "level_b": 742.5, "wow_b": 18.6, "role": "drain"},
            {"item_zh": "隔夜逆回购 (ON RRP)", "item_en": "Overnight RRP", "level_b": 42.8, "wow_b": -9.4, "role": "buffer"},
            {"item_zh": "流通中货币", "item_en": "Currency in Circulation", "level_b": 2354.1, "wow_b": 3.1, "role": "drain"},
            {"item_zh": "存款机构准备金余额", "item_en": "Bank Reserve Balances", "level_b": 3218.4, "wow_b": -26.5, "role": "measured"},
        ],
        "rules": [
            {
                "code": "ON_RRP_LOW",
                "status": "watch",
                "label_zh": "ON RRP 缓冲低于 $50B",
                "label_en": "ON RRP Buffer Below $50B",
                "value": "$42.8B",
                "detail_zh": "缓冲垫较薄，税期与发债净吸金更易直接消耗准备金。",
                "detail_en": "Thin RRP cushion means tax drains and net issuance transmit directly into bank reserves.",
            },
            {
                "code": "SOFR_EFFR_SPREAD",
                "status": "watch",
                "label_zh": "非季末 SOFR − EFFR 转正",
                "label_en": "Non-Quarter-End SOFR − EFFR Positive",
                "value": "+4.0 bp",
                "detail_zh": "回购市场边际融资成本抬升，关注季末是否进一步走阔。",
                "detail_en": "Marginal repo funding cost is firmer; monitor for quarter-end widening.",
            },
            {
                "code": "RESERVES_ADEQUACY",
                "status": "normal",
                "label_zh": "准备金总量安全垫",
                "label_en": "Reserve Adequacy Cushion",
                "value": "$3.22T",
                "detail_zh": "仍高于历史充裕下沿，但需连续跟踪八周窗口累计变化。",
                "detail_en": "Still above ample-reserves floor, though cumulative 8-week drains warrant tracking.",
            },
        ],
    }


def _demo_calendar_events(
    resolved_day: date, series_history: Mapping[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = [
        {
            "event_id": "evt-fomc-next", "family": "fomc", "tier": 1, "series_id": "DGS10",
            "name_zh": "FOMC 利率决议", "name_en": "FOMC Rate Decision",
            "scheduled_date_et": _safe_shift_date(resolved_day, 29).isoformat(), "time_et": "14:00 ET",
            "reference_period": _safe_shift_date(resolved_day.replace(day=28), 5).strftime("%Y-%m"),
            "prior": "4.00–4.25%", "consensus": "4.00–4.25%",
            "summary_zh": "关注联邦基金利率目标区间与声明中的通胀措辞。",
            "summary_en": "Watch the policy target range and the statement’s inflation language.",
        },
        {
            "event_id": "evt-claims-1", "family": "claims", "tier": 2, "series_id": "UNRATE",
            "name_zh": "初请失业金人数", "name_en": "Initial Jobless Claims",
            "scheduled_date_et": _safe_shift_date(resolved_day, 2).isoformat(), "time_et": "08:30 ET",
            "reference_period": resolved_day.isoformat(), "prior": "221K", "consensus": "224K",
            "summary_zh": "周度初请失业金人数可与月度失业率对照。",
            "summary_en": "Compare weekly initial claims with the monthly unemployment rate.",
        },
    ]
    for family, sid, name_zh, name_en, days, summary_zh, summary_en in (
        ("cpi", "CPI_YOY", "美国 CPI 通胀", "US CPI Inflation", 15,
         "消费者价格指数较上年同月的变化。", "Annual change in the consumer price index."),
        ("nfp", "UNRATE", "非农就业与失业率", "Nonfarm Payrolls & Unemployment", 10,
         "就业报告中的失业率，单位为百分比。", "Unemployment rate from the monthly jobs report."),
    ):
        points = series_history.get(sid, [])
        is_cpi = family == "cpi"
        unit = "% YoY" if is_cpi else "%"
        actual = f"{points[-1]['value']:.2f}{unit}" if points else None
        common = {
            "family": family, "tier": 1, "series_id": sid, "time_et": "08:30 ET",
            "summary_zh": summary_zh, "summary_en": summary_en,
        }
        events.append({
            **common, "event_id": f"evt-{family}-next", "name_zh": name_zh, "name_en": name_en,
            "scheduled_date_et": _safe_shift_date(resolved_day, days).isoformat(),
            "reference_period": resolved_day.strftime("%Y-%m"), "prior": actual,
            "consensus": "2.6% YoY" if is_cpi else "4.1%",
        })
        if not points:
            continue
        # Link each prior result to the date when the corresponding observation became visible.
        latest = points[-1]
        surprise = -0.10 if is_cpi else 0.05
        events.append({
            **common, "event_id": f"evt-{family}-prev", "status": "released_complete",
            "name_zh": f"{name_zh}（前次）", "name_en": f"{name_en} (Prior)",
            "scheduled_date_et": latest["known_at"][:10], "known_at": latest["known_at"],
            "reference_period": _safe_shift_date(parse_iso_date(latest["date"]), -1).strftime("%Y-%m"),
            "prior": f"{points[-2]['value']:.2f}{unit}" if len(points) > 1 else None,
            "consensus": f"{latest['value'] - surprise:.2f}{unit}", "actual": actual,
            "surprise": f"{surprise:+.2f} pp", "revision": "0.00 pp" if is_cpi else "+0.02 pp",
            "rates_reaction_bp": {"dgs2_bp": -6.0, "dgs10_bp": -4.0} if is_cpi else {"dgs2_bp": -3.5, "dgs10_bp": -2.0},
        })
    return _sanitize_calendar_payload({"events": events}, resolved_day)[0]


def build_macro_view(
    ctx: McpContext,
    call_mcp: CallMcpFn,
    call_trailing: CallMcpTrailingFn,
    *,
    as_of: str | None = None,
) -> tuple[int, dict[str, Any]]:
    mkt_args: dict[str, Any] = {"view": "market"}
    if as_of:
        mkt_args["as_of"] = as_of
    mkt_env = call_mcp("get_research", mkt_args)
    if mkt_env.get("status") == "invalid_arguments":
        return 400, mkt_env
    if mkt_env.get("status") == "unavailable":
        return 503, mkt_env

    mdata = mkt_env.get("data") or {}
    macro_latest = {**(mdata.get("macro_rates") or {}), **(mdata.get("macro_indicators") or {})}
    resolved_day = parse_iso_date(mkt_env["as_of"]) if mkt_env.get("as_of") else ctx.provider.latest_session()
    is_demo = ctx.provider.provider_id == "demo"

    # Prioritize core macro series, then scan remaining series keeping ONLY PIT-visible non-empty charts
    all_sids = list(ctx.provider.list_macro_series())
    ordered_sids = [sid for sid in _CORE_MACRO_SERIES if sid in all_sids] + [
        sid for sid in all_sids if sid not in _CORE_MACRO_SERIES
    ]
    series_history: dict[str, list[dict[str, Any]]] = {}
    for sid in ordered_sids:
        ts_args: dict[str, Any] = {"dataset": "macro", "symbols": [sid], "interval": "1m"}
        if as_of:
            ts_args["as_of"] = as_of
        ts_env = call_trailing("get_time_series", ts_args, list_key="points", tail_limit=84)
        pts = (ts_env.get("data") or {}).get("points") or []
        if pts:
            series_history[sid] = pts
            if len(series_history) >= 16:
                break

    def _obs(sid: str, unit: str) -> dict[str, Any]:
        entry = macro_latest.get(sid)
        if entry and _is_finite_number(entry.get("value")):
            return {
                "series_id": sid,
                "value": float(entry["value"]),
                "unit": entry.get("unit") or unit,
                "date": entry.get("observation_date"),
            }
        pts = series_history.get(sid) or []
        if pts and _is_finite_number(pts[-1].get("value")):
            return {
                "series_id": sid,
                "value": float(pts[-1]["value"]),
                "unit": pts[-1].get("unit") or unit,
                "date": pts[-1].get("date"),
            }
        return {"series_id": sid, "value": None, "unit": unit, "date": None}

    dgs10 = _obs("DGS10", "%")
    dgs2 = _obs("DGS2", "%")
    t10y2y = _obs("T10Y2Y", "pp")
    unrate = _obs("UNRATE", "%")
    cpi = _obs("CPI_YOY", "%")
    if cpi["value"] is None:
        derived = _derive_cpi_yoy(series_history.get("CPIAUCSL", []))
        if derived:
            series_history["CPI_YOY"] = derived
            cpi = derived[-1]
    spread = (
        round(float(dgs10["value"]) - float(dgs2["value"]), 2)
        if (dgs10["value"] is not None and dgs2["value"] is not None)
        else t10y2y["value"]
    )
    spread_date = dgs10["date"] or t10y2y["date"]

    # Causal Sahm Rule calculation directly from visible UNRATE monthly history (never fabricated!)
    sahm = _compute_sahm_rule(series_history.get("UNRATE") or [])
    if sahm["status"] == "available" and sahm["value_pp"] is not None:
        sahm_zh = f"萨姆指标 {sahm['value_pp']:+.2f}pp（{'触发 ≥0.50pp' if sahm['triggered'] else '低于 0.50pp'}）· {unrate['date'] or ''}"
        sahm_en = f"Sahm {sahm['value_pp']:+.2f}pp ({'Triggered ≥0.50pp' if sahm['triggered'] else 'Below 0.50pp'}) · {unrate['date'] or ''}"
    elif unrate["date"]:
        sahm_zh = f"萨姆指标需 ≥14 月 UNRATE 历史（当前 {sahm['observations']} 期）· {unrate['date']}"
        sahm_en = f"Sahm needs ≥14m UNRATE history ({sahm['observations']} obs) · {unrate['date']}"
    else:
        sahm_zh = "—"
        sahm_en = "—"

    custom_cal = _read_optional_local_json(ctx, "macro_calendar.json")
    fomc_minutes: dict[str, Any] | None = None
    if custom_cal is not None:
        calendar_events, fomc_diff, fomc_minutes = _sanitize_calendar_payload(custom_cal, resolved_day)
    elif is_demo and bool(macro_latest):
        # Anchor demo calendar dates & reference periods causally to `resolved_day`
        prev_month_day = _safe_shift_date(resolved_day.replace(day=1), -1)
        curr_ym = resolved_day.strftime("%Y-%m")
        prev_ym = prev_month_day.strftime("%Y-%m")
        calendar_events = _demo_calendar_events(resolved_day, series_history)
        fomc_diff = {
            "prev_meeting": prev_ym,
            "curr_meeting": curr_ym,
            "paragraphs": [
                {"status": "unchanged", "text": "Recent indicators suggest that economic activity has continued to expand at a solid pace."},
                {"status": "removed", "text": "Inflation has made further progress toward the Committee's 2 percent objective but remains elevated."},
                {"status": "added", "text": "Inflation has eased closer to the Committee's 2 percent objective, though core services remain sticky."},
                {"status": "added", "text": "In considering the extent and timing of additional adjustments to the target range, the Committee will carefully assess incoming data, the evolving outlook, and the balance of risks."},
            ],
        }
        demo_meet = _safe_shift_date(resolved_day, -24).isoformat()
        demo_rel = _safe_shift_date(resolved_day, -3).isoformat()
        fomc_minutes = {
            "analysis_version": "fomc-minutes-2",
            "meeting_date": demo_meet,
            "release_date": demo_rel,
            "published_at": f"{demo_rel}T19:00:00Z",
            "source_url": "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
            "overall_stance": "leaning_hawkish",
            "overall_label_zh": "偏鹰",
            "overall_label_en": "Leaning Hawkish",
            "net_score": 1,
            "vote": {
                "summary_zh": "政策表决一致通过。",
                "summary_en": "Policy action approved unanimously.",
                "unanimous": True,
                "dissent_count": 0,
                "excerpt": "Voting against this action: None.",
            },
            "highlights_zh": [
                "通胀整体信号为偏鹰。纪要提到通胀压力、通胀上行风险。相关措辞包括“多数委员”。",
                "就业与增长整体信号为中性。纪要提到增长强劲、风险权衡。相关措辞包括“多数委员”。",
                "利率路径与内部分歧整体信号为中性。纪要提到维持利率、谨慎态度。相关措辞包括“部分委员”。",
                "缩表与流动性整体信号为中性。纪要提到准备金充裕、回购交易。相关措辞包括“普遍共识”。",
                "政策表决一致通过。",
            ],
            "highlights_en": [
                "Inflation reads leaning hawkish. Mentions elevated inflation and upside risks. Breadth: Most.",
                "Labor & Growth reads neutral with balanced risks. Breadth: Most.",
                "Rate Path reads neutral with cautious tone. Breadth: Several/Some.",
                "Balance Sheet & Liquidity reads neutral on ample reserves and repo operations. Breadth: Broad consensus.",
                "Policy action approved unanimously.",
            ],
            "dimensions": [
                {
                    "key": "inflation", "label_zh": "通胀", "label_en": "Inflation", "status": "matched",
                    "stance": "leaning_hawkish", "stance_label_zh": "偏鹰", "stance_label_en": "Leaning Hawkish",
                    "breadth": "多数委员", "breadth_en": "Most", "has_dissent": False,
                    "summary_zh": "通胀整体信号为偏鹰。纪要提到通胀压力、通胀上行风险。相关措辞包括“多数委员”。",
                    "summary_en": "Inflation reads leaning hawkish. Mentions elevated inflation and upside risks.",
                    "excerpts": [{"section": "Policymakers' Discussion", "stance": "leaning_hawkish",
                                  "text": "Most participants noted that inflation remained somewhat elevated relative to the Committee's 2 percent goal and saw upside risks."}],
                },
                {
                    "key": "labor_growth", "label_zh": "就业与增长", "label_en": "Labor & Growth", "status": "matched",
                    "stance": "neutral", "stance_label_zh": "中性", "stance_label_en": "Neutral",
                    "breadth": "多数委员", "breadth_en": "Most", "has_dissent": False,
                    "summary_zh": "就业与增长整体信号为中性。纪要提到经济活动稳健、风险大致平衡。",
                    "summary_en": "Labor & Growth reads neutral with solid activity and broadly balanced risks.",
                    "excerpts": [{"section": "Policymakers' Discussion", "stance": "neutral",
                                  "text": "Most participants characterized the risks to economic activity and employment as broadly balanced."}],
                },
                {
                    "key": "rate_path_dissent", "label_zh": "利率路径与内部分歧", "label_en": "Rate Path & Dissent", "status": "matched",
                    "stance": "neutral", "stance_label_zh": "中性", "stance_label_en": "Neutral",
                    "breadth": "部分委员", "breadth_en": "Several/Some", "has_dissent": True,
                    "summary_zh": "利率路径与内部分歧整体信号为中性。纪要提到谨慎态度、维持利率。相关措辞包括“部分委员”。",
                    "summary_en": "Rate Path reads neutral with cautious tone on holding rates steady.",
                    "excerpts": [{"section": "Policymakers' Discussion", "stance": "neutral",
                                  "text": "Several participants emphasized a cautious approach to assessing incoming data before adjusting the target range."}],
                },
                {
                    "key": "balance_sheet_liquidity", "label_zh": "缩表与流动性", "label_en": "Balance Sheet & Liquidity", "status": "matched",
                    "stance": "neutral", "stance_label_zh": "中性", "stance_label_en": "Neutral",
                    "breadth": "普遍共识", "breadth_en": "Broad consensus", "has_dissent": False,
                    "summary_zh": "缩表与流动性整体信号为中性。纪要提到准备金充裕、回购交易。相关措辞包括“普遍共识”。",
                    "summary_en": "Liquidity reads neutral on ample reserves and standing repo operations.",
                    "excerpts": [{"section": "Developments in Financial Markets", "stance": "neutral",
                                  "text": "All members reaffirmed the policy of maintaining ample reserves in the banking system."}],
                },
            ],
            "statement_compared": True,
            "delta_vs_statement": [
                {
                    "topic": "inflation", "label_zh": "通胀", "label_en": "Inflation",
                    "summary_zh": "纪要提及通胀上行风险，书面声明中未匹配到相同信号。",
                    "summary_en": "Minutes add upside inflation risks beyond the written statement.",
                    "excerpt": "Most participants noted that inflation remained somewhat elevated relative to the Committee's 2 percent goal and saw upside risks.",
                }
            ],
        }
    else:
        calendar_events = []
        fomc_diff = None

    # Sort calendar chronologically and select true chronological min upcoming / max released Tier-1
    calendar_events.sort(key=lambda e: (e["scheduled_date_et"], e["time_et"], e["event_id"]))
    upcoming_t1 = [e for e in calendar_events if e["tier"] == 1 and e["status"] == "awaiting_release"]
    released_t1 = [e for e in calendar_events if e["tier"] == 1 and e["status"] == "released_complete"]
    next_t1 = min(upcoming_t1, key=lambda e: (e["scheduled_date_et"], e["time_et"])) if upcoming_t1 else None
    latest_t1 = max(released_t1, key=lambda e: (e["scheduled_date_et"], e["time_et"])) if released_t1 else None

    # Build indicator groups, plus any additional visible series so local macro datasets are never hidden
    known_core = {"DGS10", "DGS2", "T10Y2Y", "CPI_YOY", "UNRATE"}
    groups: list[dict[str, Any]] = [
        {
            "id": "rates",
            "title_zh": "美债利率与曲线",
            "title_en": "Treasury Rates & Yield Curve",
            "items": [
                {"series_id": "DGS10", "label_zh": "10Y 美债收益率", "label_en": "10Y Treasury", "value": dgs10["value"], "unit": "%", "date": dgs10["date"]},
                {"series_id": "DGS2", "label_zh": "2Y 美债收益率", "label_en": "2Y Treasury", "value": dgs2["value"], "unit": "%", "date": dgs2["date"]},
                {"series_id": "T10Y2Y", "label_zh": "10Y − 2Y 利差", "label_en": "10Y − 2Y Spread", "value": spread, "unit": "pp", "date": spread_date},
            ],
        },
        {
            "id": "inflation",
            "title_zh": "通胀观测",
            "title_en": "Inflation",
            "items": [
                {**cpi, "label_zh": "CPI 同比", "label_en": "CPI YoY", "unit": "%"},
            ],
        },
        {
            "id": "labor",
            "title_zh": "就业与萨姆法则",
            "title_en": "Labor Market & Sahm Rule",
            "items": [
                {"series_id": "UNRATE", "label_zh": "美国失业率", "label_en": "Unemployment Rate", "value": unrate["value"], "unit": "%", "date": unrate["date"]},
            ],
        },
    ]

    extra_items: list[dict[str, Any]] = []
    rate_units = {"%": "%", "percent": "%", "pp": "pp", "percentage_points": "pp"}
    for sid, pts in series_history.items():
        if sid in known_core:
            continue
        obs = _obs(sid, "")
        if obs["value"] is not None:
            extra_items.append(
                {
                    "series_id": sid,
                    "label_zh": sid,
                    "label_en": sid,
                    "value": obs["value"],
                    "unit": rate_units.get(obs["unit"].strip().lower(), ""),
                    "date": obs["date"],
                }
            )
    if extra_items:
        groups.append(
            {
                "id": "additional",
                "title_zh": "其他宏观序列",
                "title_en": "Additional Macro Series",
                "items": extra_items,
            }
        )

    has_series = bool(macro_latest) or bool(series_history)
    has_cal = bool(calendar_events) or fomc_diff is not None or fomc_minutes is not None
    if has_series:
        status, reason_code = "ok", "OK"
    elif has_cal:
        status, reason_code = "partial", "PARTIAL_MACRO"
    else:
        status, reason_code = "empty", "NO_MACRO_DATA"

    return 200, {
        "status": status,
        "reason_code": reason_code,
        "as_of": resolved_day.isoformat(),
        "privacy_mode": ctx.privacy_mode.value,
        "sahm_rule": sahm,
        "overview_tiles": [
            {
                "id": "rates",
                "label_zh": "美债利率与曲线",
                "label_en": "Rates & Curve",
                "value": f"10Y {dgs10['value']}%" if dgs10["value"] is not None else "—",
                "value_en": f"10Y {dgs10['value']}%" if dgs10["value"] is not None else "—",
                "detail": f"2Y {dgs2['value'] if dgs2['value'] is not None else '—'}% · 2s10s {f'{spread:+.2f}pp' if spread is not None else '—'}",
                "tone": "watch" if (spread is not None and spread < 0) else ("calm" if (dgs10["value"] is not None or spread is not None) else "muted"),
            },
            {
                "id": "inflation",
                "label_zh": "通胀",
                "label_en": "Inflation",
                "value": f"CPI {cpi['value']}%" if cpi["value"] is not None else "—",
                "value_en": f"CPI {cpi['value']}%" if cpi["value"] is not None else "—",
                "detail": f"截至 {cpi['date']}" if cpi["date"] else "—",
                "detail_en": f"As of {cpi['date']}" if cpi["date"] else "—",
                "tone": "watch" if (cpi["value"] is not None and cpi["value"] >= 3.0) else ("calm" if cpi["value"] is not None else "muted"),
            },
            {
                "id": "labor",
                "label_zh": "就业与萨姆法则",
                "label_en": "Labor & Sahm",
                "value": f"失业率 {unrate['value']}%" if unrate["value"] is not None else "—",
                "value_en": f"Unemp {unrate['value']}%" if unrate["value"] is not None else "—",
                "detail": sahm_zh,
                "detail_en": sahm_en,
                "tone": "alert" if sahm["triggered"] else ("watch" if (unrate["value"] is not None and unrate["value"] >= 4.5) else ("calm" if unrate["value"] is not None else "muted")),
            },
            {
                "id": "policy",
                "label_zh": "下场 Tier-1",
                "label_en": "Next Tier-1",
                "value": next_t1["name_zh"] if next_t1 else "暂无排期",
                "value_en": next_t1.get("name_en", next_t1["name_zh"]) if next_t1 else "None scheduled",
                "detail": f"{next_t1['scheduled_date_et']} {next_t1['time_et']}" if next_t1 else "—",
                "tone": "calm" if next_t1 else "muted",
            },
        ],
        "hero": {"next_tier1": next_t1, "latest_tier1": latest_t1},
        "groups": groups,
        "series_history": series_history,
        "calendar": calendar_events,
        "fomc_diff": fomc_diff,
        "fomc_minutes": fomc_minutes,
    }


def build_live_view(
    ctx: McpContext,
    *,
    as_of: str | None = None,
) -> tuple[int, dict[str, Any]]:
    resolved_day = parse_iso_date(as_of) if as_of else ctx.provider.latest_session()
    raw_custom = _read_optional_local_json(ctx, "live_sessions.json")
    if raw_custom is not None:
        sessions = _sanitize_live_sessions(raw_custom, resolved_day)
        return 200, {
            "status": "ok" if sessions else "empty",
            "reason_code": "OK" if sessions else "NO_LIVE_SESSIONS",
            "privacy_mode": ctx.privacy_mode.value,
            "source": ctx.provider.provider_id,
            "sessions": sessions,
        }

    if ctx.provider.provider_id != "demo":
        return 200, {
            "status": "empty",
            "reason_code": "NO_LIVE_SESSIONS",
            "privacy_mode": ctx.privacy_mode.value,
            "source": ctx.provider.provider_id,
            "sessions": [],
        }

    demo_signals = [
        {
            "seq": 1,
            "offset_s": 145,
            "stance": "hawkish",
            "score": 2,
            "topic": "rates_path",
            "summary_zh": "主席强调不急于进一步降息，后续路径完全取决于通胀继续向 2% 回落的实证数据。",
            "summary_en": "Chair emphasized there is no hurry to cut further; future steps remain strictly data-dependent.",
            "delta_vs_statement": "较声明措辞更强调“保持耐心”与政策限制性。",
            "delta_vs_statement_en": "More emphatic on patience and policy restrictiveness than the written statement.",
            "quote_en": "We do not need to be in a hurry to adjust our policy stance while the economy remains strong.",
        },
        {
            "seq": 2,
            "offset_s": 420,
            "stance": "two_sided",
            "score": 0,
            "topic": "labor",
            "summary_zh": "劳动力市场降温但未失速，就业与通胀双向风险已更趋平衡。",
            "summary_en": "Labor market has cooled from overheated levels without stalling; risks are roughly balanced.",
            "delta_vs_statement": "与声明保持一致。",
            "delta_vs_statement_en": "Consistent with the statement.",
            "quote_en": "Labor market conditions have eased, yet remain solid and broadly consistent with maximum employment.",
        },
        {
            "seq": 3,
            "offset_s": 780,
            "stance": "dovish",
            "score": -1,
            "topic": "balance_sheet",
            "summary_zh": "回应准备金与 ON RRP 余额问题时，提示将密切观察货币市场利差，适时放缓缩表节奏。",
            "summary_en": "Noted close monitoring of money-market spreads and ON RRP balances to calibrate balance-sheet runoff smoothly.",
            "delta_vs_statement": "问答环节首次明确点出关注回购利差信号。",
            "delta_vs_statement_en": "First explicit reference in Q&A to repo-spread monitoring.",
            "quote_en": "We are watching money market indicators closely to ensure a smooth transition toward ample reserves.",
        },
    ]

    demo_session = {
        "session_id": f"fomc-demo-{resolved_day.isoformat()}",
        "title_zh": f"FOMC 利率决议与主席新闻发布会（演示归档） · {resolved_day.isoformat()}",
        "title_en": f"FOMC Press Conference (Demo Archive) · {resolved_day.isoformat()}",
        "status": "stopped",
        "started_at": f"{resolved_day.isoformat()}T19:30:00Z",
        "statement_baseline": {
            "zh": "委员会维持政策利率不变。就业增长放缓，通胀仍高于 2% 的目标。下一次调整将取决于后续数据和风险变化。",
            "en": "The committee held rates steady. Hiring has slowed and inflation remains above the 2% target. Incoming data and the balance of risks will guide the next decision.",
        },
        "recap": {
            "zh": "发布会在利率路径上略偏鹰。主席强调降息仍需耐心，同时指出，如果回购市场趋紧，委员会可能放慢缩表。",
            "en": "The press conference sounded slightly more hawkish on rates. The chair urged patience on cuts and left room to slow balance sheet runoff if repo markets tighten.",
        },
        "stats": _derive_live_stats(demo_signals),
        "signals": demo_signals,
        "segments": [
            {
                "seq": 1,
                "offset_s": 120,
                "speaker": "chair",
                "speaker_label": "美联储主席",
                "speaker_label_en": "Fed Chair",
                "text_zh": "下午好。我的同事与我始终致力于实现充分就业和物价稳定的双重使命。当前经济活动继续稳健扩张，因此我们在调整政策立场方面无需操之过急。",
                "text_en": "Good afternoon. My colleagues and I remain squarely focused on achieving our dual mandate goals. Economic activity continues to expand at a solid pace, so we do not need to be in a hurry to adjust our policy stance.",
            },
            {
                "seq": 2,
                "offset_s": 395,
                "speaker": "reporter",
                "speaker_label": "记者提问",
                "speaker_label_en": "Reporter Q&A",
                "text_zh": "考虑到近期核心服务通胀粘性与劳动力市场降温，委员会如何权衡下一次会议维持利率不变与继续降息？",
                "text_en": "Given sticky core services inflation alongside softer hiring, how is the Committee weighing a pause versus another cut at the next meeting?",
            },
            {
                "seq": 3,
                "offset_s": 420,
                "speaker": "chair",
                "speaker_label": "美联储主席",
                "speaker_label_en": "Fed Chair",
                "text_zh": "我们将逐次会议评估即将公布的数据。劳动力市场已从过热状态回归更平衡水平，但通胀回落仍可能出现波折。",
                "text_en": "We will take decisions meeting by meeting based on incoming data. Labor market conditions have eased into better balance, while the path down on inflation can be bumpy.",
            },
            {
                "seq": 4,
                "offset_s": 780,
                "speaker": "chair",
                "speaker_label": "美联储主席",
                "speaker_label_en": "Fed Chair",
                "text_zh": "关于资产负债表，准备金整体仍然充裕，我们正持续跟踪隔夜逆回购与回购市场利差，确保平稳过渡。",
                "text_en": "On the balance sheet, reserves remain abundant and we are watching ON RRP and repo market spreads closely to ensure a smooth transition.",
            },
        ],
    }
    return 200, {
        "status": "ok",
        "reason_code": "OK",
        "privacy_mode": ctx.privacy_mode.value,
        "source": ctx.provider.provider_id,
        "sessions": [demo_session],
    }


def build_onboarding_view(
    ctx: McpContext,
    call_mcp: CallMcpFn,
    *,
    env: Mapping[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Build a read-only, privacy-safe live setup & data onboarding guide (never leaks secret values or host paths)."""
    environ = env if env is not None else os.environ
    health_env = call_mcp("get_data_status", {"include_engines": True})
    if health_env.get("status") == "invalid_arguments":
        return 400, health_env
    if health_env.get("status") == "unavailable":
        return 503, health_env

    hdata = health_env.get("data") or {}
    datasets = hdata.get("datasets") or {}
    engines = (hdata.get("signals") or {}).get("engines") or []
    is_demo = ctx.provider.provider_id == "demo"
    mode = ctx.privacy_mode

    def _has_env(name: str) -> bool:
        return bool(str(environ.get(name) or "").strip())

    def _ds_state(name: str) -> tuple[str, int | None, str | None, str, str]:
        ds = datasets.get(name)
        if not isinstance(ds, Mapping):
            return ("demo" if is_demo else "missing"), None, None, "", ""
        raw_st = str(ds.get("status") or "")
        raw_rc = str(ds.get("reason_code") or "")
        raw_detail = str(ds.get("detail") or "")
        cnt = ds.get("record_count") if isinstance(ds.get("record_count"), int) else None
        as_of_val = ds.get("as_of") if isinstance(ds.get("as_of"), str) else None
        if raw_rc == "REDACTED_BY_PRIVACY_MODE" or raw_st == "redacted":
            return "redacted", None, None, raw_rc, ""
        if is_demo:
            return "demo", cnt, as_of_val, raw_rc, raw_detail
        if raw_st == "ready" and (cnt is None or cnt > 0):
            return "ready", cnt, as_of_val, raw_rc, raw_detail
        if raw_st in ("degraded", "error", "invalid"):
            return "error", cnt, as_of_val, raw_rc, raw_detail
        return "missing", cnt, as_of_val, raw_rc, raw_detail

    prices_st, prices_cnt, prices_dt, prices_rc, prices_err = _ds_state("prices")
    portfolio_st, portfolio_cnt, portfolio_dt, portfolio_rc, portfolio_err = _ds_state("portfolio")
    fund_st, fund_cnt, fund_dt, fund_rc, fund_err = _ds_state("fundamentals")
    calls_st, calls_cnt, calls_dt, calls_rc, calls_err = _ds_state("earnings_calls")
    macro_st, macro_cnt, macro_dt, macro_rc, macro_err = _ds_state("macro")
    risk_st, _, _, risk_rc, risk_source = _ds_state("market_risk")

    # Detect optional local JSON extensions safely (non-symlink regular files inside data_dir)
    resolved_day = ctx.provider.latest_session()
    has_liq = False if is_demo else (_sanitize_liquidity_payload(_read_optional_local_json(ctx, "liquidity.json"), resolved_day) is not None)
    raw_cal = None if is_demo else _read_optional_local_json(ctx, "macro_calendar.json")
    cal_evs, cal_diff, cal_min = _sanitize_calendar_payload(raw_cal, resolved_day) if raw_cal is not None else ([], None, None)
    has_cal = bool(cal_evs) or (cal_diff is not None) or (cal_min is not None)
    has_live = False if is_demo else bool(_sanitize_live_sessions(_read_optional_local_json(ctx, "live_sessions.json"), resolved_day))

    sec_ua_ok = _has_env("SLOPBERG_SEC_USER_AGENT")
    tg_ok = _has_env("SLOPBERG_TELEGRAM_BOT_TOKEN") and _has_env("SLOPBERG_TELEGRAM_CHAT_ID")
    wh_ok = _has_env("SLOPBERG_WEBHOOK_URL")

    # Strict ledger existence confidentiality: only PERSONAL mode inspects or discloses local trades.csv status
    if mode is not PrivacyMode.PERSONAL:
        pf_step_st = "redacted"
        pf_cnt = None
        pf_as_of = None
        pf_detail_zh = (
            f"当前处于 {mode.value} 隐私模式，已隐藏个人账本存在性与明细检测；仅在本机使用 --privacy-mode personal 时检查 ./local/data/trades.csv。"
        )
        pf_detail_en = (
            f"Ledger existence check is hidden under privacy_mode={mode.value}; start locally with --privacy-mode personal to inspect ./local/data/trades.csv."
        )
    elif is_demo:
        pf_step_st = "demo"
        pf_cnt = portfolio_cnt
        pf_as_of = portfolio_dt
        pf_detail_zh = f"当前使用内置演示持仓（{portfolio_cnt or 0} 条记录）；按下方模板放入 ./local/data/trades.csv 即可切换真实仓位。"
        pf_detail_en = f"Running on built-in demo holdings ({portfolio_cnt or 0} records); place ./local/data/trades.csv to load your ledger."
    elif portfolio_st == "ready":
        pf_step_st = "ready"
        pf_cnt = portfolio_cnt
        pf_as_of = portfolio_dt
        pf_detail_zh = f"已从本地账本加载真实持仓（截止 {portfolio_dt or '—'}）。"
        pf_detail_en = f"Local portfolio ledger active (as of {portfolio_dt or '—'})."
    elif portfolio_st == "error" or (portfolio_rc and portfolio_rc not in ("EMPTY", "NO_SNAPSHOT_AS_OF", "MISSING_LEDGER")):
        pf_step_st = "missing"
        pf_cnt = portfolio_cnt
        pf_as_of = portfolio_dt
        pf_detail_zh = f"检测到账本异常（{portfolio_rc or 'INVALID_LEDGER'}）：{portfolio_err or '请检查 trades.csv 格式及持仓标的是否已同步行情'}。"
        pf_detail_en = f"Ledger issue ({portfolio_rc or 'INVALID_LEDGER'}): {portfolio_err or 'check trades.csv schema and ensure held symbols have synced prices'}."
    else:
        pf_step_st = "missing"
        pf_cnt = 0
        pf_as_of = None
        pf_detail_zh = "尚未检测到可用的 ./local/data/trades.csv，可按下方格式从任意券商导出成交 CSV 放入。"
        pf_detail_en = "No usable ./local/data/trades.csv detected yet; export broker trades using the CSV schema below."

    def _norm_st(st: str) -> str:
        return "missing" if st == "error" else st

    def _err_hint(st: str, rc: str, detail: str, default_zh: str, default_en: str) -> tuple[str, str]:
        if st == "error" or (st == "missing" and rc and rc not in ("EMPTY", "NO_DATA", "NO_SNAPSHOT_AS_OF")):
            zh = f"数据源异常（{rc}）：{detail or default_zh}"
            en = f"Dataset issue ({rc}): {detail or default_en}"
            return zh, en
        return default_zh, default_en

    prices_missing_zh, prices_missing_en = _err_hint(
        prices_st, prices_rc, prices_err,
        "尚未同步本地行情文件，请先运行 slopberg sync --symbols。",
        "No local price files yet; run slopberg sync --symbols.",
    )
    fund_missing_zh, fund_missing_en = _err_hint(
        fund_st, fund_rc, fund_err,
        f"尚未抓取本地 SEC 财报；SLOPBERG_SEC_USER_AGENT 当前{'已配置' if sec_ua_ok else '未配置（同步前需设置）'}。",
        f"No local SEC filings yet; SLOPBERG_SEC_USER_AGENT is {'configured' if sec_ua_ok else 'not set'}.",
    )
    calls_missing_zh, calls_missing_en = _err_hint(
        calls_st, calls_rc, calls_err,
        "尚未导入本地财报电话会 JSON，可按下方格式放置即可生效。",
        "No local earnings call JSON files yet; follow the template below.",
    )
    macro_missing_zh, macro_missing_en = _err_hint(
        macro_st, "" if macro_rc == "NO_LOCAL_MACRO" else macro_rc, macro_err,
        "尚未同步本地 FRED 序列。",
        "No local FRED series yet.",
    )
    if risk_rc == "VALIDATION_FAILED":
        risk_zh, risk_en = "校验失败", "invalid"
    elif risk_st == "ready" and risk_source == "market_risk.json":
        risk_zh, risk_en = "✓", "OK"
    elif risk_st == "ready" and risk_source == "VIXCLS fallback":
        risk_zh, risk_en = "使用 VIXCLS", "using VIXCLS"
    else:
        risk_zh, risk_en = "未配置", "none"
    overlays_zh = (
        f"market_risk.json {risk_zh} · liquidity.json {'✓' if has_liq else '未配置'} · "
        f"macro_calendar.json {'✓' if has_cal else '未配置'} · live_sessions.json {'✓' if has_live else '未配置'}"
    )
    overlays_en = (
        f"market_risk.json {risk_en} · liquidity.json {'OK' if has_liq else 'none'} · "
        f"macro_calendar.json {'OK' if has_cal else 'none'} · live_sessions.json {'OK' if has_live else 'none'}"
    )

    steps: list[dict[str, Any]] = [
        {
            "id": "prices",
            "category": "data",
            "status": _norm_st(prices_st),
            "key_requirement": "free_no_key",
            "record_count": prices_cnt,
            "as_of": prices_dt,
            "title_zh": "1. 行情与 K 线数据（Yahoo Finance）",
            "title_en": "1. Market Prices & Daily K-Lines (Yahoo Finance)",
            "summary_zh": "免费免 API Key 拉取美股/ETF 未复权日线 OHLCV，自动对齐均线（SMA20/50/200）与 Wilder RSI(14)。",
            "summary_en": "Zero-key daily OHLCV bars from Yahoo Finance powering K-lines, moving averages, and Wilder RSI(14).",
            "status_detail_zh": (
                f"当前为演示行情（{prices_cnt or 0} 条 K 线）；运行下方同步命令即可抓取真实行情。"
                if prices_st == "demo"
                else (f"已就绪：{prices_cnt or 0} 条本地日线（截止 {prices_dt or '—'}）。" if prices_st == "ready" else prices_missing_zh)
            ),
            "status_detail_en": (
                f"Showing built-in demo bars ({prices_cnt or 0} bars); run sync below to fetch real prices."
                if prices_st == "demo"
                else (f"Ready: {prices_cnt or 0} local bars (as of {prices_dt or '—'})." if prices_st == "ready" else prices_missing_en)
            ),
            "modules": [
                {"route": "company", "label_zh": "公司研究", "label_en": "Company"},
                {"route": "watch", "label_zh": "观察名单", "label_en": "Watchlist"},
                {"route": "market-risk", "label_zh": "市场风险", "label_en": "Market Risk"},
            ],
            "target_path": "./local/data/prices/<SYMBOL>.json",
            "target_path_en": "./local/data/prices/<SYMBOL>.json",
            "commands": [
                {
                    "label_zh": "同步自选与基准指数行情（含 SPY 基准）",
                    "label_en": "Sync equities & SPY benchmark bars",
                    "code": "slopberg sync --data-dir ./local/data --symbols AAPL,MSFT,NVDA,SPY,TLT,GLD",
                },
                {
                    "label_zh": "以本地真实数据启动终端（先用 research 公开模式验证）",
                    "label_en": "Launch terminal on local data (safe research mode first)",
                    "code": "slopberg serve --provider local --data-dir ./local/data --privacy-mode research --port 8780",
                },
            ],
            "template": None,
        },
        {
            "id": "portfolio",
            "category": "portfolio",
            "status": pf_step_st,
            "key_requirement": "free_no_key",
            "record_count": pf_cnt,
            "as_of": pf_as_of,
            "title_zh": "2. 导入个人持仓与交易台账（券商 CSV）",
            "title_en": "2. Import Your Portfolio & Trade Ledger (CSV)",
            "summary_zh": "将任意券商导出的成交记录整理为标准 CSV 放入 ./local/data/trades.csv，自动按严格 FIFO 与现金流口径重建净值、Beta、最大回撤与盘后持仓风险。",
            "summary_en": "Drop broker executions into ./local/data/trades.csv to reconstruct strict FIFO lots, cash-flow NAV, Beta, max drawdown, and post-close risk reviews.",
            "status_detail_zh": pf_detail_zh,
            "status_detail_en": pf_detail_en,
            "modules": [
                {"route": "portfolio", "label_zh": "我的持仓", "label_en": "Portfolio"},
                {"route": "portfolio/risk", "label_zh": "风险与盘后复核", "label_en": "Risk Review"},
                {"route": "trades", "label_zh": "交易台账", "label_en": "Trade Ledger"},
            ],
            "target_path": "./local/data/trades.csv（+ 可选 watchlist.json / decisions.json）",
            "target_path_en": "./local/data/trades.csv (+ optional watchlist.json / decisions.json)",
            "commands": [
                {
                    "label_zh": "个人完整模式（本机 127.0.0.1，显示金额与成交明细）",
                    "label_en": "Personal mode (localhost only, full values & trades)",
                    "code": "slopberg serve --provider local --data-dir ./local/data --privacy-mode personal",
                },
                {
                    "label_zh": "脱敏分析模式（仅显示权重、比例与净值曲线，隐藏金额与单笔成交）",
                    "label_en": "Analytics mode (weights & NAV only, amounts redacted)",
                    "code": "slopberg serve --provider local --data-dir ./local/data --privacy-mode analytics",
                },
            ],
            "template": {
                "label_zh": "trades.csv 标准模板（必填前 5 列）",
                "label_en": "trades.csv template (first 5 columns required)",
                "content": (
                    "trade_date,symbol,action,quantity,price,fees,currency,note\n"
                    "2026-01-05,AAPL,buy,20,224.50,0,USD,Core entry\n"
                    "2026-02-10,MSFT,buy,10,412.00,0,USD,Cloud position\n"
                    "2026-03-18,AAPL,sell,5,242.00,0,USD,Partial trim"
                ),
            },
        },
        {
            "id": "fundamentals",
            "category": "data",
            "status": _norm_st(fund_st),
            "key_requirement": "free_contact",
            "record_count": fund_cnt,
            "as_of": fund_dt,
            "title_zh": "3. 公司基本面、SEC 财报与估值区间",
            "title_en": "3. Company Fundamentals (SEC EDGAR) & Valuations",
            "summary_zh": "直接抓取 SEC EDGAR 官方 XBRL CompanyFacts（免费，仅需按 SEC 规范在环境变量声明你的邮箱联系头），严格按申报披露日过滤防止未来函数；估值区间可放入 valuations/<SYM>.json。",
            "summary_en": "Fetch official SEC EDGAR XBRL CompanyFacts (free; only requires a contact User-Agent header) with strict filing-date PIT filtering, plus optional valuations/<SYM>.json bands.",
            "status_detail_zh": (
                f"当前为演示财报（{fund_cnt or 0} 条）；SLOPBERG_SEC_USER_AGENT {'已配置' if sec_ua_ok else '未配置'}。"
                if fund_st == "demo"
                else (
                    f"已就绪：{fund_cnt or 0} 条财报记录（截止 {fund_dt or '—'}）；SLOPBERG_SEC_USER_AGENT {'已配置' if sec_ua_ok else '未配置'}。"
                    if fund_st == "ready"
                    else fund_missing_zh
                )
            ),
            "status_detail_en": (
                f"Demo filings loaded ({fund_cnt or 0} records); SLOPBERG_SEC_USER_AGENT is {'configured' if sec_ua_ok else 'not set'}."
                if fund_st == "demo"
                else (
                    f"Ready: {fund_cnt or 0} filings (as of {fund_dt or '—'}); SLOPBERG_SEC_USER_AGENT is {'configured' if sec_ua_ok else 'not set'}."
                    if fund_st == "ready"
                    else fund_missing_en
                )
            ),
            "modules": [
                {"route": "company", "label_zh": "公司研究", "label_en": "Company"},
                {"route": "watch", "label_zh": "观察名单", "label_en": "Watchlist"},
            ],
            "target_path": "./local/data/fundamentals/<SYMBOL>.json & valuations/<SYMBOL>.json",
            "target_path_en": "./local/data/fundamentals/<SYMBOL>.json & valuations/<SYMBOL>.json",
            "commands": [
                {
                    "label_zh": "设置 SEC 合规联系头并拉取财报（按 SYMBOL=CIK 传入）",
                    "label_en": "Set SEC User-Agent and sync EDGAR CompanyFacts (SYMBOL=CIK)",
                    "code": (
                        'export SLOPBERG_SEC_USER_AGENT="SlopbergResearch/0.1 (you@example.com)"\n'
                        "slopberg sync --data-dir ./local/data --sec-cik AAPL=0000320193 --sec-cik MSFT=0000789019 --sec-cik NVDA=0001045810"
                    ),
                },
            ],
            "template": {
                "label_zh": "valuations/AAPL.json 可选估值区间模板",
                "label_en": "Optional valuations/AAPL.json band template",
                "content": json.dumps(
                    {
                        "valuations": [
                            {
                                "as_of": "2026-01-15",
                                "pe_ttm": 28.5,
                                "pe_percentile_3y": 42.0,
                                "fair_value_low": 190.0,
                                "fair_value_base": 225.0,
                                "fair_value_high": 260.0,
                                "method": "composite",
                            }
                        ]
                    },
                    indent=2,
                ),
            },
        },
        {
            "id": "earnings_calls",
            "category": "data",
            "status": _norm_st(calls_st),
            "key_requirement": "free_no_key",
            "record_count": calls_cnt,
            "as_of": calls_dt,
            "title_zh": "4. 财报电话会与会议证据库",
            "title_en": "4. Earnings Call Transcripts & Evidence Library",
            "summary_zh": "由于开源版不内置收费转录源，可将你从 IR 官网、券商或 AI 整理出的逐字稿按标准 JSON 放入 earnings_calls/<SYM>.json，即可解锁页面关键词检索与 MCP get_earnings_call_evidence 工具。",
            "summary_en": "Store earnings call transcripts from IR pages or your own notes in earnings_calls/<SYM>.json to unlock live keyword search and the MCP get_earnings_call_evidence tool.",
            "status_detail_zh": (
                f"当前展示演示电话会（{calls_cnt or 0} 段发言）；切换到 local 后可按下方 JSON 导入真实季度记录。"
                if calls_st == "demo"
                else (f"已就绪：{calls_cnt or 0} 段本地会议记录（截止 {calls_dt or '—'}）。" if calls_st == "ready" else calls_missing_zh)
            ),
            "status_detail_en": (
                f"Demo transcripts loaded ({calls_cnt or 0} turns); import real transcripts with the JSON template below."
                if calls_st == "demo"
                else (f"Ready: {calls_cnt or 0} local transcript turns (as of {calls_dt or '—'})." if calls_st == "ready" else calls_missing_en)
            ),
            "modules": [
                {"route": "company", "label_zh": "公司研究 · 财报会议", "label_en": "Company · Calls"},
            ],
            "target_path": "./local/data/earnings_calls/<SYMBOL>.json",
            "target_path_en": "./local/data/earnings_calls/<SYMBOL>.json",
            "commands": [
                {
                    "label_zh": "通过 MCP 测试财报电话会检索",
                    "label_en": "Verify transcript search via MCP",
                    "code": """slopberg mcp --provider local --data-dir ./local/data --call get_earnings_call_evidence --args '{"mode":"search","symbol":"AAPL","query":"margin"}'""",
                },
            ],
            "template": {
                "label_zh": "earnings_calls/AAPL.json 标准结构模板",
                "label_en": "earnings_calls/AAPL.json schema template",
                "content": json.dumps(
                    {
                        "turns": [
                            {
                                "period": "2026Q1",
                                "event_time": "2026-01-30T22:00:00Z",
                                "section": "prepared_remarks",
                                "turn_index": 1,
                                "speaker": "Tim Cook",
                                "role": "executive",
                                "text": "Services revenue reached an all-time high and gross margin expanded sequentially.",
                            }
                        ]
                    },
                    indent=2,
                ),
            },
        },
        {
            "id": "macro_liquidity",
            "category": "data",
            "status": _norm_st(macro_st),
            "key_requirement": "free_no_key",
            "record_count": macro_cnt,
            "as_of": macro_dt,
            "title_zh": "5. 宏观指标、VIX 风险、流动性与联储直播",
            "title_en": "5. Macro Series (FRED), Market Risk, Liquidity & Fed Live",
            "summary_zh": (
                "免密钥同步 FRED 利率、CPIAUCSL、UNRATE 和 VIXCLS。宏观页优先使用 CPI_YOY，缺失时按 CPIAUCSL 计算同比。"
                "萨姆指标需要 14 期 UNRATE。可选同步高收益债和投资级债利差（百分比转基点）、NFCI，以及 11 只板块 ETF 与 SPY。"
                "可用 market_risk.json 补充 VIX3M、市场宽度和 MOVE。每条快照都需注明观测日 as_of 和带时区的实际获知时间 known_at。"
            ),
            "summary_en": (
                "Sync Treasury yields, CPIAUCSL, UNRATE and VIXCLS from FRED without a key. Macro uses CPI_YOY when available "
                "or calculates annual growth from CPIAUCSL. The Sahm Rule needs 14 UNRATE observations. "
                "Optionally sync high-yield and investment-grade spreads (percent converted to bp), NFCI and 11 sector ETFs with SPY. "
                "Add VIX3M, breadth and MOVE in market_risk.json. Each snapshot needs an observation date (as_of) "
                "and the time it became available (known_at, with time zone)."
            ),
            "status_detail_zh": (
                f"当前展示演示宏观与流动性数据（{macro_cnt or 0} 条观测）；运行下方 FRED 命令即可同步真实序列。"
                if macro_st == "demo"
                else (f"FRED 序列已就绪（{macro_cnt or 0} 条）。" if macro_st == "ready" else macro_missing_zh)
                + overlays_zh
            ),
            "status_detail_en": (
                f"Demo macro and liquidity data ({macro_cnt or 0} observations). Run FRED sync below for local data."
                if macro_st == "demo"
                else (f"FRED ready ({macro_cnt or 0} observations)." if macro_st == "ready" else macro_missing_en)
                + " " + overlays_en
            ),
            "modules": [
                {"route": "macro", "label_zh": "宏观监控", "label_en": "Macro"},
                {"route": "market-risk", "label_zh": "市场风险", "label_en": "Market Risk"},
                {"route": "liquidity", "label_zh": "流动性监控", "label_en": "Liquidity"},
                {"route": "live", "label_zh": "联储直播", "label_en": "Fed Live"},
            ],
            "target_path": "./local/data/macro/<SERIES_ID>.json（可选 market_risk.json / liquidity.json / macro_calendar.json / live_sessions.json 放在 ./local/data/ 下）",
            "target_path_en": "./local/data/macro/<SERIES_ID>.json (optional market_risk.json / liquidity.json / macro_calendar.json / live_sessions.json in ./local/data/)",
            "commands": [
                {
                    "label_zh": "同步 FRED 宏观与 VIX 序列（最后三项信用与金融条件指标可选）",
                    "label_en": "Sync FRED macro and VIX series (the last three credit and conditions series are optional)",
                    "code": "slopberg sync --data-dir ./local/data --macro DGS10,DGS2,DGS3MO,T10Y2Y,CPIAUCSL,UNRATE,VIXCLS,BAMLH0A0HYM2,BAMLC0A0CM,NFCI",
                },
                {
                    "label_zh": "同步 11 只板块 ETF 与 SPY，比较 5、20、60 个交易日的超额收益",
                    "label_en": "Sync 11 sector ETFs and SPY to compare excess returns over 5, 20 and 60 sessions",
                    "code": "slopberg sync --data-dir ./local/data --symbols SPY,XLK,XLF,XLV,XLY,XLP,XLE,XLI,XLB,XLU,XLRE,XLC",
                },
                {
                    "label_zh": "可选 market_risk.json 示例（请换成真实观测值，可在 snapshots 数组中追加历史快照）",
                    "label_en": "Optional market_risk.json example (replace sample values with observations and append history to snapshots)",
                    "code": json.dumps(
                        {
                            "snapshots": [
                                {
                                    "as_of": "2026-01-15",
                                    "known_at": "2026-01-15T21:00:00Z",
                                    "vix": 18.0,
                                    "vix3m": 20.0,
                                    "spx_above_sma50_pct": 61.5,
                                    "hy_oas_bp": 325,
                                    "ig_oas_bp": 94,
                                    "move_index": 85.2,
                                    "nfci": -0.35,
                                    "gamma_direction": "positive",
                                    "gamma_flip_spx": 5800,
                                    "sector_strength": [
                                        {
                                            "symbol": "XLK",
                                            "ret_5d_pct": 1.2,
                                            "ret_20d_pct": 3.4,
                                            "ret_60d_pct": 6.2,
                                            "excess_5d_pct": 0.5,
                                            "excess_20d_pct": 1.1,
                                            "excess_60d_pct": -0.4,
                                        }
                                    ],
                                }
                            ]
                        },
                        indent=2,
                    ),
                },
                {
                    "label_zh": "同步官方宏观日历、FOMC 声明段落对比与会议纪要四维解读（免密钥，直连 BLS / BEA / 美联储官网）",
                    "label_en": "Sync official BLS/BEA macro calendar, FOMC statement diff & 4D Minutes analysis (free, no key)",
                    "code": "slopberg sync --data-dir ./local/data --macro-calendar",
                },
                {
                    "label_zh": "同步完整流动性监控（免密钥，直连纽约联储 SOFR/EFFR/SRF + 美国财政部 TGA/MSPD/国债拍卖 + FRED 准备金与八周前瞻）",
                    "label_en": "Sync full Liquidity Monitor (free, no key: NY Fed SOFR/EFFR/SRF + US Treasury TGA/MSPD/Auctions + FRED H.4.1 & 8W Outlook)",
                    "code": "slopberg sync --data-dir ./local/data --liquidity",
                },
                {
                    "label_zh": "同步市场风险公开数据（免密钥，直连 Cboe VIX/VIX3M + Yahoo MOVE/美元/原油/铜/黄金 + 等权/市值加权广度代理）",
                    "label_en": "Sync public Market Risk snapshot (free, no key: Cboe VIX/VIX3M + Yahoo MOVE/DXY/WTI/Copper/Gold + RSP/SPY breadth proxy)",
                    "code": "slopberg sync --data-dir ./local/data --market-risk",
                },
            ],
            "template": {
                "label_zh": "可选 liquidity.json 示例（数据仅供演示，需填写 as_of 并替换为真实观测和已知结算计划）",
                "label_en": "Optional liquidity.json example (demo values only). Set as_of and use actual observations and known schedules.",
                "content": json.dumps(
                    {
                        "as_of": "2026-01-15",
                        "summary": {
                            "regime": "watch",
                            "regime_label_zh": "观察",
                            "regime_label_en": "Watch",
                            "headline_zh": "财政缴税周叠加国债发行，关注准备金变化。",
                            "headline_en": "Tax receipts and Treasury issuance coincide; monitor reserve drainage.",
                            "tga_b": 740.0,
                            "on_rrp_b": 48.0,
                            "reserves_b": 3210.0,
                            "sofr_effr_bp": 3.0,
                        },
                        "forward_weeks": [],
                        "funding": {
                            "sofr_pct": 4.16, "effr_pct": 4.13, "iorb_pct": 4.15, "sofr_effr_bp": 3.0, "srf_usage_b": 0,
                            "series": [
                                {"date": "2026-01-14", "sofr_effr_bp": 1.0, "on_rrp_b": 50.5},
                                {"date": "2026-01-15", "sofr_effr_bp": 3.0, "on_rrp_b": 48.0},
                            ],
                        },
                        "settlements": [
                            {
                                "date": "2026-01-20", "security_type": "Bill",
                                "gross_issuance_b": 180.0, "maturities_b": 168.0, "net_settlement_b": 12.0,
                                "note_zh": "短期国债滚动发行", "note_en": "Treasury bill rollover",
                            }
                        ],
                    },
                    indent=2,
                    ensure_ascii=False,
                ),
            },
        },
        {
            "id": "signals_notify",
            "category": "ecosystem",
            "status": "ready" if len(engines) > 0 else "missing",
            "key_requirement": "optional_key",
            "record_count": len(engines),
            "as_of": None,
            "title_zh": "6. 自定义买卖信号引擎 & 收盘推送（可选）",
            "title_en": "6. Custom Signal Engine Plugins & Post-Close Alerts (Optional)",
            "summary_zh": "无需改动主程序即可通过 --plugin-dir 或 pip entry point 挂载自己的买卖/风控策略；可选配置 Telegram Bot 或 Discord/Slack Webhook 每日收盘自动播报可执行信号。",
            "summary_en": "Plug in your own buy/trim strategy via --plugin-dir or pip entry points without editing core code; optionally push daily actionable digests via Telegram or Webhook.",
            "status_detail_zh": f"已发现 {len(engines)} 个信号引擎；推送通道：Telegram {'已配置' if tg_ok else '未配置'} · Webhook {'已配置' if wh_ok else '未配置'}。",
            "status_detail_en": f"{len(engines)} signal engines loaded; Alerts: Telegram {'configured' if tg_ok else 'not set'} · Webhook {'configured' if wh_ok else 'not set'}.",
            "modules": [
                {"route": "portfolio/risk", "label_zh": "风险与盘后复核", "label_en": "Risk Review"},
                {"route": "watch", "label_zh": "观察名单", "label_en": "Watchlist"},
                {"route": "health", "label_zh": "数据与引擎状态", "label_en": "Data & Engines"},
            ],
            "target_path": "./my_plugins/my_engine.py 或独立 pip 包",
            "target_path_en": "./my_plugins/my_engine.py or standalone pip package",
            "commands": [
                {
                    "label_zh": "校验自定义引擎协议与无未来函数（PIT 前缀不变性）",
                    "label_en": "Verify plugin conformance & PIT causality",
                    "code": "slopberg verify --engine value-momentum-v1",
                },
                {
                    "label_zh": "预览每日收盘信号播报（Dry Run，不发送）",
                    "label_en": "Dry-run daily close signal digest",
                    "code": "slopberg notify --dry-run --locale zh-CN",
                    "code_en": "slopberg notify --dry-run --locale en",
                },
            ],
            "template": None,
        },
        {
            "id": "mcp",
            "category": "ecosystem",
            "status": "ready",
            "key_requirement": "free_no_key",
            "record_count": 8,
            "as_of": None,
            "title_zh": "7. 接入 AI 助手（原生只读 MCP 服务端）",
            "title_en": "7. Connect AI Assistants (Native Read-Only MCP Server)",
            "summary_zh": "内置零依赖 MCP 2025-06-18 stdio 协议，提供 8 个严格只读、带隐私脱敏的投研工具，可直接挂入 Antigravity、Claude Desktop 或 Cursor 对财报、持仓和宏观数据提问。",
            "summary_en": "Zero-dependency MCP 2025-06-18 stdio server exposing 8 strict read-only, privacy-enforced tools for Antigravity, Claude Desktop, or Cursor.",
            "status_detail_zh": f"已内置就绪（8 个只读工具，当前隐私档位：{mode.value}）。",
            "status_detail_en": f"Built-in and ready (8 read-only tools, active privacy tier: {mode.value}).",
            "modules": [
                {"route": "company", "label_zh": "公司研究", "label_en": "Company"},
                {"route": "health", "label_zh": "数据与引擎状态", "label_en": "Data & Engines"},
            ],
            "target_path": "MCP 客户端配置（stdio）",
            "target_path_en": "MCP client config (stdio)",
            "commands": [
                {
                    "label_zh": "终端自检全部 8 个 MCP 工具",
                    "label_en": "List all 8 MCP tool schemas via CLI",
                    "code": "slopberg mcp --list-tools",
                },
            ],
            "template": {
                "label_zh": "MCP 客户端配置片段（请将 data-dir 替换为绝对路径；默认推荐 analytics 脱敏档位）",
                "label_en": "MCP client JSON snippet (use an absolute path for --data-dir; analytics mode recommended)",
                "content": json.dumps(
                    {
                        "mcpServers": {
                            "slopberg": {
                                "command": "slopberg",
                                "args": [
                                    "mcp",
                                    "--provider",
                                    "local",
                                    "--data-dir",
                                    "/absolute/path/to/slopberg/local/data",
                                    "--privacy-mode",
                                    "analytics",
                                ],
                            }
                        }
                    },
                    indent=2,
                ),
            },
        },
    ]

    env_vars = [
        {
            "name": "SLOPBERG_SEC_USER_AGENT",
            "requirement": "free_contact",
            "configured": sec_ua_ok,
            "purpose_zh": "SEC EDGAR 官方财报同步必填联系头（免费，写项目名+邮箱即可）",
            "purpose_en": "Required by SEC EDGAR for XBRL filings (free; app name + email)",
            "example": 'export SLOPBERG_SEC_USER_AGENT="SlopbergResearch/0.1 (you@example.com)"',
        },
        {
            "name": "SLOPBERG_DATA_DIR",
            "requirement": "local_config",
            "configured": _has_env("SLOPBERG_DATA_DIR") or (ctx.config.data.data_dir is not None),
            "purpose_zh": "指定本地真实数据目录（或用 --data-dir / slopberg.toml 配置）",
            "purpose_en": "Path to your local data directory (or pass --data-dir / slopberg.toml)",
            "example": 'export SLOPBERG_DATA_DIR="./local/data"',
        },
        {
            "name": "SLOPBERG_PRIVACY_MODE",
            "requirement": "local_config",
            "configured": _has_env("SLOPBERG_PRIVACY_MODE"),
            "purpose_zh": "隐私档位：research（公开） / analytics（仅权重净值） / personal（本机完整账本）",
            "purpose_en": "Privacy tier: research (public) / analytics (weights & NAV) / personal (full local ledger)",
            "example": 'export SLOPBERG_PRIVACY_MODE="personal"',
        },
        {
            "name": "SLOPBERG_TELEGRAM_BOT_TOKEN",
            "requirement": "optional_key",
            "configured": _has_env("SLOPBERG_TELEGRAM_BOT_TOKEN"),
            "purpose_zh": "可选：Telegram Bot Token，用于 slopberg notify --channel telegram 推送",
            "purpose_en": "Optional: Telegram Bot Token for daily signal digests",
            "example": 'export SLOPBERG_TELEGRAM_BOT_TOKEN="<your-bot-token>"',
        },
        {
            "name": "SLOPBERG_TELEGRAM_CHAT_ID",
            "requirement": "optional_key",
            "configured": _has_env("SLOPBERG_TELEGRAM_CHAT_ID"),
            "purpose_zh": "可选：Telegram 接收会话 Chat ID",
            "purpose_en": "Optional: Telegram target chat ID",
            "example": 'export SLOPBERG_TELEGRAM_CHAT_ID="<your-chat-id>"',
        },
        {
            "name": "SLOPBERG_WEBHOOK_URL",
            "requirement": "optional_key",
            "configured": wh_ok,
            "purpose_zh": "可选：Discord / Slack / 自定义 HTTPS Webhook 推送地址",
            "purpose_en": "Optional: HTTPS webhook URL (Discord / Slack / custom)",
            "example": 'export SLOPBERG_WEBHOOK_URL="https://hooks.example.com/..."',
        },
    ]

    ready_count = sum(1 for s in steps if s["status"] == "ready")
    demo_count = sum(1 for s in steps if s["status"] == "demo")
    missing_count = sum(1 for s in steps if s["status"] == "missing")
    redacted_count = sum(1 for s in steps if s["status"] == "redacted")

    data_layout_zh = "\n".join(
        [
            "./local/data/                      # gitignore 保护的本地真实数据根目录",
            "├── trades.csv                     # 你的券商成交记录（自动建 FIFO 持仓与净值）",
            "├── watchlist.json                 # 可选自选观察名单 {\"symbols\": [\"AAPL\", ...]}",
            "├── instruments.json               # 可选自定义标的名称/板块/周期映射",
            "├── decisions.json                 # 可选交易前决策复盘记录",
            "├── prices/<SYMBOL>.json           # slopberg sync --symbols 自动生成",
            "├── fundamentals/<SYMBOL>.json     # slopberg sync --sec-cik 自动生成",
            "├── valuations/<SYMBOL>.json       # 可选历史 PE 与合理估值区间",
            "├── earnings_calls/<SYMBOL>.json   # 可选季度财报电话会逐字稿",
            "├── macro/<SERIES_ID>.json         # slopberg sync --macro 自动生成（FRED）",
            "├── market_risk.json               # 可选 VIX 期限结构、市场宽度、信用利差与板块强弱快照",
            "├── liquidity.json                 # 可选八周前瞻、融资压力、国债结算与 H.4.1 快照",
            "├── macro_calendar.json            # 可选宏观事件日历与 FOMC 声明对比",
            "└── live_sessions.json             # 可选 FOMC 发布会鹰鸽信号与双语归档",
        ]
    )
    data_layout_en = "\n".join(
        [
            "./local/data/                      # gitignored local data root",
            "├── trades.csv                     # Broker executions (builds FIFO holdings & NAV)",
            "├── watchlist.json                 # Optional watchlist {\"symbols\": [\"AAPL\", ...]}",
            "├── instruments.json               # Optional custom sector/cycle metadata",
            "├── decisions.json                 # Optional pre-trade decision journal",
            "├── prices/<SYMBOL>.json           # Generated by: slopberg sync --symbols",
            "├── fundamentals/<SYMBOL>.json     # Generated by: slopberg sync --sec-cik",
            "├── valuations/<SYMBOL>.json       # Optional historical P/E & fair-value bands",
            "├── earnings_calls/<SYMBOL>.json   # Optional quarterly earnings call transcripts",
            "├── macro/<SERIES_ID>.json         # Generated by: slopberg sync --macro (FRED)",
            "├── market_risk.json               # Optional VIX, breadth, credit and sector snapshots",
            "├── liquidity.json                 # Optional 8-week outlook, funding, settlements and H.4.1 snapshot",
            "├── macro_calendar.json            # Optional macro calendar & FOMC statement diff",
            "└── live_sessions.json             # Optional FOMC live hawk-dove archive",
        ]
    )

    toml_starter = "\n".join(
        [
            "[general]",
            'locale = "zh-CN"',
            'privacy_mode = "personal"',
            "",
            "[data]",
            'provider = "local"',
            'data_dir = "./local/data"',
            "",
            "[signals]",
            'primary = "value-momentum-v1"',
            'compare = ["ma-trend-v1"]',
            "plugin_dirs = []",
        ]
    )

    ai_skill = {
        "name": "slopberg-onboard",
        "path": "skills/slopberg-onboard/SKILL.md",
        "title_zh": "让 AI 助手帮你一键完成导入与接入（slopberg-onboard Skill）",
        "title_en": "Let Your AI Assistant Onboard For You (slopberg-onboard Skill)",
        "summary_zh": "仓库内置了标准 Agent Skill（兼容 Antigravity / Claude Code / Codex / Cursor）。安装后直接把券商 CSV 或财报电话会原文丢给 AI，它会自动转换格式、拉取行情/SEC/FRED 数据、校验插件并生成本地 MCP 配置。",
        "summary_en": "Drop the bundled Agent Skill (compatible with Antigravity, Claude Code, Codex, and Cursor) into your agent, then hand it any broker CSV or earnings transcript to automate conversion, syncing, verification, and MCP setup.",
        "install_commands": [
            {
                "label_zh": "复制到当前 Agent 的全局 Skills 目录（通用标准路径）",
                "label_en": "Copy into your agent's skills folder",
                "code": "mkdir -p ~/.agents/skills/slopberg-onboard && cp skills/slopberg-onboard/SKILL.md ~/.agents/skills/slopberg-onboard/SKILL.md",
            },
        ],
        "prompts_zh": [
            "用 slopberg-onboard 帮我把这份券商成交 CSV 转成 ./local/data/trades.csv，并同步持仓标的的日线行情和 SPY。",
            "用 slopberg-onboard 帮我给 AAPL、MSFT、NVDA 同步 SEC EDGAR 财报和 FRED 宏观序列，并检查 slopberg doctor 状态。",
            "用 slopberg-onboard 帮我把这段财报电话会纪要整理成 ./local/data/earnings_calls/AAPL.json，并配好只读 MCP。",
        ],
        "prompts_en": [
            "Use slopberg-onboard to convert this broker CSV export into ./local/data/trades.csv and sync daily bars plus SPY.",
            "Use slopberg-onboard to sync SEC EDGAR filings for AAPL, MSFT, NVDA and core FRED macro series, then run slopberg doctor.",
            "Use slopberg-onboard to format this earnings call transcript into ./local/data/earnings_calls/AAPL.json and configure read-only MCP.",
        ],
    }

    return 200, {
        "status": "ok",
        "reason_code": "OK",
        "provider_id": ctx.provider.provider_id,
        "privacy_mode": mode.value,
        "summary": {
            "is_demo": is_demo,
            "total_steps": len(steps),
            "ready_count": ready_count,
            "demo_count": demo_count,
            "missing_count": missing_count,
            "redacted_count": redacted_count,
            "banner_needed": is_demo or missing_count > 0,
        },
        "ai_skill": ai_skill,
        "steps": steps,
        "env_vars": env_vars,
        "data_layout": data_layout_zh,
        "data_layout_en": data_layout_en,
        "toml_starter": toml_starter,
    }
