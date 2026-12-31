"""Deterministic, PIT-strict cross-market analytics for the Slopberg Market Risk view.

Pure-stdlib calculations over already PIT-filtered macro & asset price tapes:
  - US Treasury curve shape, 10Y nominal/real/breakeven driver attribution,
    and SPY vs 10Y yield 20D/40D/60D correlations (`compute_rate_regime`)
  - USD richness & live DXY pulse (`compute_usd_richness`)
  - Cross-asset linkages: USD/JPY, SPX–DXY, GLD–DFII10, BTC–SPY (`compute_cross_asset_linkages`)
  - Policy rate target band (`compute_policy_rate`)
"""

from __future__ import annotations

from datetime import date, timedelta
from itertools import pairwise
import math
from statistics import StatisticsError, correlation, median
from typing import Any, Mapping, Sequence

Tape = Sequence[tuple[date, float]]


def _finite(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def _change_bp(start: float | None, end: float | None) -> float | None:
    if start is None or end is None:
        return None
    delta = 100.0 * (end - start)
    return round(delta, 1) if math.isfinite(delta) else None


def _pct_change(base: float | None, latest: float | None) -> float | None:
    if base is None or latest is None or base <= 0:
        return None
    chg = (latest / base - 1.0) * 100.0
    return round(chg, 2) if math.isfinite(chg) else None


def _within_days(a: date, b: date, max_days: int = 5) -> bool:
    return abs((a - b).days) <= max_days


def _percentile_rank(tape: Tape, *, years: int) -> tuple[float | None, int]:
    if not tape:
        return None, 0
    end_day, latest = tape[-1]
    try:
        start_day = end_day.replace(year=end_day.year - years)
    except ValueError:
        start_day = end_day.replace(year=end_day.year - years, day=28)
    window = [(d, v) for d, v in tape if d >= start_day]
    if len(window) < 12:
        return None, len(window)
    # Cadence-aware minimum count & span check
    gaps = [(b[0] - a[0]).days for a, b in pairwise(window[-min(len(window), 30) :])]
    med_gap = median(gaps) if gaps else 1
    span_days = (end_day - window[0][0]).days
    min_span = int(years * 365 * 0.80)
    if med_gap <= 3:
        min_obs = int(years * 180)
    elif med_gap <= 10:
        min_obs = int(years * 40)
    else:
        min_obs = int(years * 10)
    if len(window) < min_obs or span_days < min_span:
        return None, len(window)
    rank = 100.0 * sum(1 for _, v in window if v <= latest) / len(window)
    return round(rank, 1), len(window)


def series_cadence_stats(tape: Tape, *, is_spread_bp: bool = False) -> dict[str, Any]:
    """Compute latest observation date, 5-step change, and cadence-aware 3Y/5Y percentiles."""
    if not tape:
        return {
            "as_of": None,
            "change_5d": None,
            "change_5d_pct": None,
            "percentile_3y": None,
            "percentile_5y": None,
        }
    ordered = sorted(tape, key=lambda item: item[0])
    latest_day, latest_val = ordered[-1]
    gaps = [(b[0] - a[0]).days for a, b in pairwise(ordered[-min(len(ordered), 20) :])]
    med_gap = median(gaps) if gaps else 1
    step = 1 if med_gap >= 5 else 5
    change_5d = None
    change_5d_pct = None
    if len(ordered) > step:
        prev_val = ordered[-1 - step][1]
        diff = latest_val - prev_val
        if math.isfinite(diff):
            change_5d = round(diff, 1 if is_spread_bp else 2)
        if prev_val > 0 and math.isfinite(latest_val / prev_val):
            change_5d_pct = round((latest_val / prev_val - 1.0) * 100.0, 2)
    p3, _ = _percentile_rank(ordered, years=3)
    p5, _ = _percentile_rank(ordered, years=5)
    return {
        "as_of": latest_day.isoformat(),
        "change_5d": change_5d,
        "change_5d_pct": change_5d_pct,
        "percentile_3y": p3,
        "percentile_5y": p5,
    }


def _paired_correlations(
    left: Mapping[date, float],
    right: Mapping[date, float],
    *,
    yield_changes: bool = False,
    windows: tuple[tuple[int, int], ...] = ((20, 15), (60, 40)),
) -> dict[str, float | None]:
    pairs: list[tuple[float, float]] = []
    for start, day in pairwise(sorted(left)):
        if start not in right or day not in right:
            continue
        x = _pct_change(left[start], left[day])
        y = _change_bp(right[start], right[day]) if yield_changes else _pct_change(right[start], right[day])
        if x is not None and y is not None:
            pairs.append((x, y))
    out: dict[str, float | None] = {}
    for n, minimum in windows:
        key = f"corr_{n}d"
        out[key] = None
        if len(pairs) >= minimum:
            xs, ys = zip(*pairs[-n:])
            if max(xs) - min(xs) <= 1e-12 or max(ys) - min(ys) <= 1e-12:
                continue
            try:
                r = correlation(xs, ys)
            except (StatisticsError, OverflowError):
                continue
            if math.isfinite(r):
                out[key] = round(max(-1.0, min(1.0, r)), 2)
    return out


def _curve_state(changes: Mapping[str, float | None], spans: Mapping[str, tuple[date, date]]) -> dict[str, Any] | None:
    short = changes.get("DGS2")
    if short is None or "DGS2" not in spans:
        return None
    fallback: dict[str, Any] | None = None
    for sid in ("DGS10", "DGS30"):
        long_chg = changes.get(sid)
        if long_chg is None or spans.get(sid) != spans["DGS2"]:
            continue
        if short >= 5.0 and long_chg <= -5.0:
            return {"long_end": sid, "label_zh": "短端上行，长端回落", "label_en": "Front-end up, long-end down"}
        if short <= -5.0 and long_chg >= 5.0:
            return {"long_end": sid, "label_zh": "短端下行，长端反升（长短端脱钩）", "label_en": "Bear steepening (decoupled)"}
        if short >= 5.0 and long_chg >= 5.0:
            zh, en = "全曲线同步上行", "Parallel rise"
        elif short <= -5.0 and long_chg <= -5.0:
            zh, en = "全曲线同步下行", "Parallel decline"
        else:
            zh, en = "曲线窄幅震荡", "Range-bound curve"
        if fallback is None:
            fallback = {"long_end": sid, "label_zh": zh, "label_en": en}
    return fallback


def _dgs10_driver(histories: Mapping[str, Tape]) -> dict[str, Any]:
    driver: dict[str, Any] = {"5d": None, "20d": None}
    nominal = dict(histories.get("DGS10", ()))
    real = dict(histories.get("DFII10", ()))
    breakeven = dict(histories.get("T10YIE", ()))
    common = sorted(nominal.keys() & real.keys() & breakeven.keys())
    if not common:
        return driver
    end = common[-1]
    latest_any = max(max(nominal), max(real), max(breakeven))
    if not _within_days(latest_any, end, 5):
        return driver
    for n in (5, 20):
        if len(common) <= n:
            continue
        start = common[-1 - n]
        d10 = _change_bp(nominal[start], nominal[end])
        df10 = _change_bp(real[start], real[end])
        be10 = _change_bp(breakeven[start], breakeven[end])
        if None in (d10, df10, be10):
            continue
        assert d10 is not None and df10 is not None and be10 is not None
        if abs(d10) < 5.0:
            code, zh, en = "balanced", "实际利率与通胀预期温和变动", "Balanced modest move"
        elif abs(df10) >= abs(be10):
            code, zh, en = "real_rate_driven", "实际利率主导", "Real-rate driven"
        else:
            code, zh, en = "inflation_driven", "通胀预期主导", "Breakeven-inflation driven"
        driver[f"{n}d"] = {
            "code": code,
            "label_zh": zh,
            "label_en": en,
            "as_of": end.isoformat(),
            "dgs10_bp": d10,
            "dfii10_bp": df10,
            "t10yie_bp": be10,
        }
    return driver


def _rate_sensitivity(nominal_corr: Mapping[str, float | None]) -> tuple[str | None, str | None]:
    recent = nominal_corr.get("corr_20d")
    middle = nominal_corr.get("corr_40d")
    long_c = nominal_corr.get("corr_60d")
    current = [r for r in (recent, middle) if r is not None]
    if not current:
        return None, None
    deep = any(r is not None and r <= -0.60 for r in (middle, long_c))
    if deep and recent is not None and (recent > -0.35 or (long_c is not None and recent - long_c >= 0.25)):
        return "股市对利率敏感度下降", "Easing equity rate sensitivity"
    if min(current) <= -0.50:
        return "利率高度压制股市（股债同向波动）", "Rates pressuring equities (same-sign)"
    if max(current) >= 0.20:
        return "股债跷跷板恢复（债市重现对冲属性）", "Stock-bond hedge restored"
    return "股债相关性中性", "Neutral stock-bond correlation"


def compute_rate_regime(
    macro_tapes: Mapping[str, Tape],
    spy_by_date: Mapping[date, float],
) -> dict[str, Any] | None:
    """Compute US Treasury rate curve regime, 10Y driver attribution, and SPY-yield correlations."""
    rate_ids = ("DGS2", "DGS10", "DGS30", "T10Y2Y", "DFII10", "T10YIE")
    histories = {sid: list(macro_tapes[sid]) for sid in rate_ids if macro_tapes.get(sid)}
    if not histories:
        return None

    series: dict[str, dict[str, Any]] = {}
    for sid, tape in histories.items():
        day, val = tape[-1]
        series[sid] = {"latest": round(val, 2), "as_of": day.isoformat()}

    curve: dict[str, Any] = {}
    for n in (5, 20):
        changes: dict[str, float | None] = {}
        spans: dict[str, tuple[date, date]] = {}
        for sid, tape in histories.items():
            if len(tape) > n:
                start_day, base_val = tape[-1 - n]
                end_day, end_val = tape[-1]
                spans[sid] = (start_day, end_day)
                changes[sid] = _change_bp(base_val, end_val)
            series[sid][f"change_{n}d_bp"] = changes.get(sid)
        curve[f"{n}d"] = _curve_state(changes, spans)

    driver = _dgs10_driver(histories)

    correlations: dict[str, dict[str, Any]] = {}
    if spy_by_date:
        for sid in ("DGS10", "DFII10"):
            tape = histories.get(sid)
            if not tape:
                continue
            rate_map = dict(tape)
            corrs = _paired_correlations(
                spy_by_date,
                rate_map,
                yield_changes=True,
                windows=((20, 15), (40, 30), (60, 40)),
            )
            common_days = sorted(spy_by_date.keys() & rate_map.keys())
            correlations[f"spx_vs_{sid.lower()}"] = {
                "as_of": common_days[-1].isoformat() if common_days else None,
                "20d": corrs["corr_20d"],
                "40d": corrs["corr_40d"],
                "60d": corrs["corr_60d"],
            }

    nom_raw = correlations.get("spx_vs_dgs10") or {}
    sens_zh, sens_en = _rate_sensitivity(
        {"corr_20d": nom_raw.get("20d"), "corr_40d": nom_raw.get("40d"), "corr_60d": nom_raw.get("60d")}
    )

    headlines_zh: list[str] = []
    headlines_en: list[str] = []
    c_win = "20d" if curve.get("20d") else "5d"
    if curve.get(c_win):
        prefix = f"{c_win.upper()} " + ("2Y / 30Y " if curve[c_win]["long_end"] == "DGS30" else "")
        headlines_zh.append(prefix + curve[c_win]["label_zh"])
        headlines_en.append(prefix + curve[c_win]["label_en"])
    d_win = "20d" if driver.get("20d") else "5d"
    if driver.get(d_win):
        as_of_s = driver[d_win].get("as_of") or ""
        headlines_zh.append(f"{d_win.upper()} 10Y {driver[d_win]['label_zh']}" + (f"（截至 {as_of_s}）" if as_of_s else ""))
        headlines_en.append(f"{d_win.upper()} 10Y {driver[d_win]['label_en']}" + (f" ({as_of_s})" if as_of_s else ""))

    return {
        "series": series,
        "curve": curve,
        "driver": driver,
        "correlations": correlations,
        "sensitivity_zh": sens_zh,
        "sensitivity_en": sens_en,
        "headlines_zh": headlines_zh,
        "headlines_en": headlines_en,
    }


def compute_policy_rate(macro_tapes: Mapping[str, Tape]) -> dict[str, Any] | None:
    low_tape = macro_tapes.get("DFEDTARL") or ()
    high_tape = macro_tapes.get("DFEDTARU") or ()
    if low_tape and high_tape:
        l_day, l_val = low_tape[-1]
        h_day, h_val = high_tape[-1]
        as_of = max(l_day, h_day).isoformat()
        chg5_l = _change_bp(low_tape[-6][1], l_val) if len(low_tape) > 5 else None
        chg20_l = _change_bp(low_tape[-21][1], l_val) if len(low_tape) > 20 else None
        return {
            "available": True,
            "target_low": round(l_val, 2),
            "target_high": round(h_val, 2),
            "as_of": as_of,
            "change_5d_bp": chg5_l,
            "change_20d_bp": chg20_l,
        }
    ff_tape = macro_tapes.get("FEDFUNDS") or ()
    if ff_tape:
        day, val = ff_tape[-1]
        return {
            "available": True,
            "target_low": round(val, 2),
            "target_high": round(val, 2),
            "as_of": day.isoformat(),
            "change_5d_bp": None,
            "change_20d_bp": None,
        }
    return None


def _dxy_trend_label(c5: float | None, c20: float | None) -> tuple[str | None, str | None]:
    if c5 is None or c20 is None:
        return None, None
    if c20 >= 0.5:
        if c5 >= 0.3:
            return "短中期走强", "Short & medium uptrend"
        if c5 <= -0.3:
            return "20日偏强 · 短期回调", "20D firm, 5D pullback"
        return "20日走强 · 5日钝化", "20D firm, 5D flat"
    if c20 <= -0.5:
        if c5 <= -0.3:
            return "短中期走弱", "Short & medium downtrend"
        if c5 >= 0.3:
            return "20日偏弱 · 短期反弹", "20D soft, 5D bounce"
        return "20日偏弱 · 5日企稳", "20D soft, 5D stabilizing"
    return "短中期横盘", "Sideways range"


def compute_usd_richness(
    macro_tapes: Mapping[str, Tape],
    dxy_tape: Tape,
    *,
    dxy_latest_override: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Build USD richness & live DXY pulse card matching personal Slopberg."""
    dxy_ordered = sorted(dxy_tape, key=lambda x: x[0]) if dxy_tape else []
    dxy_val = dxy_as_of = dxy_1d = dxy_5d = dxy_20d = None
    history_20d: list[dict[str, Any]] = []
    if dxy_ordered:
        dxy_as_of = dxy_ordered[-1][0].isoformat()
        dxy_val = round(dxy_ordered[-1][1], 2)
        dxy_1d = _pct_change(dxy_ordered[-2][1], dxy_ordered[-1][1]) if len(dxy_ordered) >= 2 else None
        dxy_5d = _pct_change(dxy_ordered[-6][1], dxy_ordered[-1][1]) if len(dxy_ordered) >= 6 else None
        dxy_20d = _pct_change(dxy_ordered[-21][1], dxy_ordered[-1][1]) if len(dxy_ordered) >= 21 else None
        history_20d = [{"date": d.isoformat(), "value": round(v, 2)} for d, v in dxy_ordered[-20:]]
    elif dxy_latest_override and _finite(dxy_latest_override.get("value")):
        dxy_val = round(float(dxy_latest_override["value"]), 2)
        dxy_5d = dxy_latest_override.get("change_5d_pct")
        dxy_20d = dxy_latest_override.get("change_20d_pct")

    trend_zh, trend_en = _dxy_trend_label(dxy_5d, dxy_20d)

    # 10Y Real Yield (DFII10)
    dfii_tape = macro_tapes.get("DFII10") or ()
    real_10y: dict[str, Any] = {"available": False}
    if dfii_tape:
        r_day, r_val = dfii_tape[-1]
        r_chg20 = _change_bp(dfii_tape[-21][1], r_val) if len(dfii_tape) > 20 else None
        r_pct10, _ = _percentile_rank(dfii_tape, years=10)
        real_10y = {
            "available": True,
            "as_of": r_day.isoformat(),
            "value": round(r_val, 2),
            "change_20d_bp": r_chg20,
            "percentile_10y": r_pct10,
        }

    # Real Broad USD (RTWEXBGS) 10Y median & percentile
    broad_tape = macro_tapes.get("RTWEXBGS") or ()
    broad: dict[str, Any] = {"available": False}
    if broad_tape:
        b_day, b_val = broad_tape[-1]
        b_pct10, b_cnt = _percentile_rank(broad_tape, years=10)
        try:
            cutoff_10y = b_day.replace(year=b_day.year - 10)
        except ValueError:
            cutoff_10y = b_day.replace(year=b_day.year - 10, day=28)
        w10 = [v for d, v in broad_tape if d >= cutoff_10y]
        med10 = median(w10) if len(w10) >= 60 else None
        vs_med = _pct_change(med10, b_val) if med10 else None
        band = "high" if (b_pct10 is not None and b_pct10 >= 75) else ("low" if (b_pct10 is not None and b_pct10 <= 25) else ("mid" if b_pct10 is not None else None))
        broad = {
            "available": b_pct10 is not None,
            "observation_date": b_day.isoformat(),
            "value": round(b_val, 2),
            "vs_median_10y_pct": vs_med,
            "percentile_10y": b_pct10,
            "band_10y": band,
            "window_count": b_cnt,
        }

    # Domestic USD purchasing power from CPIAUCSL YoY
    cpi_tape = macro_tapes.get("CPIAUCSL") or ()
    cpi_pp: dict[str, Any] = {"available": False}
    if len(cpi_tape) >= 13:
        c_day, c_val = cpi_tape[-1]
        prior_map = {(d.year, d.month): v for d, v in cpi_tape}
        prev_c = prior_map.get((c_day.year - 1, c_day.month))
        if prev_c and prev_c > 0 and c_val > 0:
            pp_yoy = round((prev_c / c_val - 1.0) * 100.0, 2)
            cpi_pp = {"available": True, "observation_date": c_day.isoformat(), "yoy_purchasing_power_pct": pp_yoy}

    nfci_tape = macro_tapes.get("NFCI") or ()
    nfci_val = round(nfci_tape[-1][1], 2) if nfci_tape else None
    nfci_tight = nfci_val is not None and nfci_val > 0.0

    if dxy_val is None and not real_10y["available"] and not broad["available"] and not cpi_pp["available"]:
        return None

    b_pct = broad.get("percentile_10y")
    if b_pct is not None:
        if b_pct >= 80:
            reg_zh, reg_en = "真实美元处于历史高位", "Real USD Rich (Top 20%)"
        elif b_pct <= 20:
            reg_zh, reg_en = "真实美元处于历史低位", "Real USD Cheap (Bottom 20%)"
        else:
            reg_zh, reg_en = "真实美元中性区间", "Real USD Neutral"
    elif trend_zh:
        reg_zh, reg_en = f"DXY {trend_zh}", f"DXY {trend_en}"
    else:
        reg_zh, reg_en = "历史水位待补", "Historical level pending"

    return {
        "regime_zh": reg_zh,
        "regime_en": reg_en,
        "nfci_tight": nfci_tight,
        "dxy": {
            "available": dxy_val is not None,
            "as_of": dxy_as_of,
            "value": dxy_val,
            "change_1d_pct": dxy_1d,
            "change_5d_pct": dxy_5d,
            "change_20d_pct": dxy_20d,
            "trend_zh": trend_zh,
            "trend_en": trend_en,
            "history_20d": history_20d,
        },
        "real_10y": real_10y,
        "broad": broad,
        "cpi_purchasing_power": cpi_pp,
    }


def compute_cross_asset_linkages(
    macro_tapes: Mapping[str, Tape],
    spy_by_date: Mapping[date, float],
    dxy_tape: Tape,
) -> dict[str, Any] | None:
    """Compute USD/JPY, SPX–DXY, GLD–DFII10, and BTC–SPY cross-asset linkages."""
    # USD/JPY (prefer live Yahoo USDJPY, fallback to FRED DEXJPUS)
    yen_tape = macro_tapes.get("USDJPY") or macro_tapes.get("DEXJPUS") or ()
    yen: dict[str, Any] = {"available": False}
    if yen_tape:
        y_day, y_val = yen_tape[-1]
        y5 = _pct_change(yen_tape[-6][1], y_val) if len(yen_tape) > 5 else None
        y20 = _pct_change(yen_tape[-21][1], y_val) if len(yen_tape) > 20 else None
        surge = y5 is not None and y5 <= -2.5
        yen = {
            "available": True,
            "as_of": y_day.isoformat(),
            "latest": round(y_val, 2),
            "change_5d_pct": y5,
            "change_20d_pct": y20,
            "yen_surge_flag": surge,
            "note_zh": "日元急升，留意套息交易平仓冲击" if surge else "日元汇率波动温和",
            "note_en": "Sharp yen rally — watch carry unwind" if surge else "Yen volatility contained",
        }

    # SPX–DXY correlation
    dxy_map = dict(dxy_tape) if dxy_tape else {}
    spx_dxy_corrs = _paired_correlations(spy_by_date, dxy_map) if (spy_by_date and dxy_map) else {"corr_20d": None, "corr_60d": None}
    common_dxy = sorted(spy_by_date.keys() & dxy_map.keys())
    spx_dxy = {
        "available": any(v is not None for v in spx_dxy_corrs.values()),
        "as_of": common_dxy[-1].isoformat() if common_dxy else None,
        **spx_dxy_corrs,
    }

    # GLD–DFII10
    gld_tape = macro_tapes.get("GLD") or ()
    dfii_tape = macro_tapes.get("DFII10") or ()
    gld_dfii: dict[str, Any] = {"available": False}
    if gld_tape:
        g_day, g_val = gld_tape[-1]
        g20 = _pct_change(gld_tape[-21][1], g_val) if len(gld_tape) > 20 else None
        r20_bp = _change_bp(dfii_tape[-21][1], dfii_tape[-1][1]) if len(dfii_tape) > 20 else None
        aligned = bool(dfii_tape and g20 is not None and r20_bp is not None and _within_days(g_day, dfii_tape[-1][0], 5))
        same_dir = aligned and g20 is not None and r20_bp is not None and g20 >= 3.0 and r20_bp >= 15.0
        corrs = _paired_correlations(dict(gld_tape), dict(dfii_tape), yield_changes=True) if dfii_tape else {"corr_20d": None, "corr_60d": None}
        gld_dfii = {
            "available": True,
            "gld_as_of": g_day.isoformat(),
            "gld_latest": round(g_val, 2),
            "gld_change_20d_pct": g20,
            "dfii10_change_20d_bp": r20_bp,
            "same_direction_flag": same_dir,
            "note_zh": "黄金与实际利率同涨，留意避险或财政信用定价" if same_dir else "黄金与实际利率联动常态",
            "note_en": "Gold & real yields rising together — watch fiscal/haven bid" if same_dir else "Normal gold vs real-yield relationship",
            **corrs,
        }

    # BTC-USD
    btc_tape = macro_tapes.get("BTCUSD") or ()
    btc: dict[str, Any] = {"available": False}
    if btc_tape:
        b_day, b_val = btc_tape[-1]
        b5 = _pct_change(btc_tape[-6][1], b_val) if len(btc_tape) > 5 else None
        b20 = _pct_change(btc_tape[-21][1], b_val) if len(btc_tape) > 20 else None
        corrs = _paired_correlations(spy_by_date, dict(btc_tape)) if spy_by_date else {"corr_20d": None, "corr_60d": None}
        btc = {
            "available": True,
            "as_of": b_day.isoformat(),
            "latest": round(b_val, 2),
            "change_5d_pct": b5,
            "change_20d_pct": b20,
            **corrs,
        }

    if not any(item.get("available") for item in (yen, spx_dxy, gld_dfii, btc)):
        return None
    return {"usdjpy": yen, "spx_dxy": spx_dxy, "gld_dfii10": gld_dfii, "btc": btc}
