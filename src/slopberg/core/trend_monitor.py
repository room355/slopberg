"""Close-based systematic trend style, MA trigger thresholds, and RV20 projections.

Computes:
  - Trend & Style synthesis (`SPY` vs SMA50/SMA200/40W/12M, `QQQ` vs SMA30,
    `QQQ/SPY` vs 10-week mean, and `UNRATE` vs 12-month mean)
  - Exact next-close and 5-session-flat moving-average trigger levels
  - 50/200 moving-average crossover projections under flat closes
  - 20-day realized volatility (RV20) 1D/5D flat-close rolloff projections
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from slopberg.core.pit import Bar

DEFAULT_WINDOWS: Mapping[str, tuple[int, ...]] = {
    "SPY": (20, 50, 100, 200),
    "QQQ": (20, 30, 50, 100, 200),
}


def _finite_pos(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0


def _valid_tail(bars: Sequence[Bar]) -> list[Bar]:
    """Return the longest trailing contiguous run of valid positive closes."""
    valid: list[Bar] = []
    for bar in reversed(bars):
        if not _finite_pos(bar.close):
            break
        valid.append(bar)
    valid.reverse()
    return valid


def _ma_threshold(closes: Sequence[float], window: int) -> dict[str, Any]:
    if len(closes) < window:
        return {"window": window, "line": f"SMA{window}", "status": "insufficient_history"}
    price = float(closes[-1])
    sma = sum(closes[-window:]) / window
    distance_pct = 100.0 * (price / sma - 1.0)
    # Solve C_next = (sum(last n-1) + C_next) / n  =>  C_next = sum(last n-1) / (n-1)
    next_close = sum(closes[-(window - 1) :]) / (window - 1)
    fifth_close = (sum(closes[-(window - 5) :]) + 4.0 * price) / (window - 1) if window > 5 else price
    state = "above" if price > sma else ("below" if price < sma else "at")
    return {
        "window": window,
        "line": f"SMA{window}",
        "status": "available",
        "sma": round(sma, 4),
        "distance_pct": round(distance_pct, 4),
        "state": state,
        "next_close_trigger": round(next_close, 4),
        "next_close_move_pct": round(100.0 * (next_close / price - 1.0), 4),
        "fifth_close_trigger": round(fifth_close, 4),
        "fifth_close_move_pct": round(100.0 * (fifth_close / price - 1.0), 4),
        "direction_zh": "跌破转弱" if price >= sma else "收复转强",
        "direction_en": "Break below" if price >= sma else "Reclaim above",
        "flat_crosses_next": next_close > price if price >= sma else next_close < price,
        "near_threshold": abs(distance_pct) < 1.0,
    }


def _crossover_projection(closes: Sequence[float], symbol: str) -> dict[str, Any] | None:
    if len(closes) < 200:
        return None

    def spread(tape: Sequence[float]) -> float:
        return sum(tape[-50:]) / 50.0 - sum(tape[-200:]) / 200.0

    initial = spread(closes)
    last = float(closes[-1])
    for sessions in range(1, 6):
        projected = spread(list(closes) + [last] * sessions)
        if initial > 0.0 >= projected:
            return {
                "symbol": symbol,
                "kind": "death_cross_if_flat",
                "sessions": sessions,
                "label_zh": f"若 {symbol} 横盘，{sessions} 个交易日内 50 日线将下穿 200 日线",
                "label_en": f"If {symbol} stays flat, SMA50 crosses below SMA200 within {sessions} session(s)",
            }
        if initial < 0.0 <= projected:
            return {
                "symbol": symbol,
                "kind": "golden_cross_if_flat",
                "sessions": sessions,
                "label_zh": f"若 {symbol} 横盘，{sessions} 个交易日内 50 日线将上穿 200 日线",
                "label_en": f"If {symbol} stays flat, SMA50 crosses above SMA200 within {sessions} session(s)",
            }
    return None


def _rv20_projection(closes: Sequence[float]) -> dict[str, Any] | None:
    if len(closes) < 21:
        return None
    squares = [math.log(b / a) ** 2 for a, b in zip(closes[-21:-1], closes[-20:])]

    def flat_vol(drop_days: int) -> float:
        return 100.0 * math.sqrt((252.0 / 20.0) * sum(squares[drop_days:]))

    current = flat_vol(0)
    after_1d = flat_vol(1)
    after_5d = flat_vol(5)
    return {
        "current_pct": round(current, 2),
        "after_1d_flat_pct": round(after_1d, 2),
        "after_5d_flat_pct": round(after_5d, 2),
        "delta_5d_pp": round(after_5d - current, 2),
    }


def _weekly_closes(bars: Sequence[Bar]) -> list[tuple[tuple[int, int], float]]:
    """Last trading close per ISO calendar week, preserving causal order."""
    by_week: dict[tuple[int, int], float] = {}
    for bar in bars:
        iso = bar.date.isocalendar()
        by_week[(iso[0], iso[1])] = float(bar.close)
    return [(k, by_week[k]) for k in sorted(by_week)]


def _monthly_closes(bars: Sequence[Bar]) -> list[tuple[tuple[int, int], float]]:
    """Last trading close per calendar month, preserving causal order."""
    by_month: dict[tuple[int, int], float] = {}
    for bar in bars:
        by_month[(bar.date.year, bar.date.month)] = float(bar.close)
    return [(k, by_month[k]) for k in sorted(by_month)]


def _build_trend_style(
    instruments: Mapping[str, Mapping[str, Any]],
    tails: Mapping[str, list[Bar]],
    unrate_values: Sequence[float],
    crossover: Mapping[str, Any] | None,
    triggers: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    spy_inst = instruments.get("SPY") or {}
    qqq_inst = instruments.get("QQQ") or {}
    spy_px = spy_inst.get("close") if spy_inst.get("status") == "available" else None
    qqq_px = qqq_inst.get("close") if qqq_inst.get("status") == "available" else None

    averages: dict[tuple[str, int], float] = {}
    for sym, inst in instruments.items():
        if inst.get("status") != "available":
            continue
        for h in inst.get("horizons") or ():
            if h.get("status") == "available" and h.get("sma") is not None:
                averages[(sym, int(h["window"]))] = float(h["sma"])

    fast = averages.get(("SPY", 50))
    slow = averages.get(("SPY", 200))
    growth = averages.get(("QQQ", 30))

    if spy_px is None or fast is None or slow is None:
        regime_code, regime_zh, regime_en, regime_tone = "unavailable", "资料待补", "Unavailable", "muted"
    elif spy_px > fast > slow and (qqq_px is None or growth is None or qqq_px > growth):
        regime_code, regime_zh, regime_en, regime_tone = "strong", "偏强", "Bullish", "calm"
    elif spy_px < fast < slow and (qqq_px is None or growth is None or qqq_px < growth):
        regime_code, regime_zh, regime_en, regime_tone = "weak", "偏弱", "Weak", "alert"
    else:
        regime_code, regime_zh, regime_en, regime_tone = "mixed", "分化", "Mixed", "watch"

    distances: list[dict[str, Any]] = []

    def add_cmp(label_zh: str, label_en: str, cur: float | None, bench: float | None, *, pp: bool = False, digits: int = 2) -> None:
        if cur is None or bench is None:
            return
        if not (math.isfinite(cur) and math.isfinite(bench)):
            return
        if not pp and min(cur, bench) <= 0:
            return
        dist = (cur - bench) if pp else 100.0 * (cur / bench - 1.0)
        distances.append({
            "label_zh": label_zh,
            "label_en": label_en,
            "current": round(cur, digits),
            "benchmark": round(bench, digits),
            "digits": digits,
            "is_pp": pp,
            "distance_pp": round(dist, 2) if pp else None,
            "distance_pct": None if pp else round(dist, 2),
            "near_threshold": (not pp) and abs(dist) < 1.0,
        })

    add_cmp("SPY vs 50日线", "SPY vs SMA50", spy_px, fast)
    add_cmp("SPY vs 200日线", "SPY vs SMA200", spy_px, slow)
    add_cmp("SPY 50日线 vs 200日线", "SPY SMA50 vs SMA200", fast, slow)
    add_cmp("QQQ vs 30日线", "QQQ vs SMA30", qqq_px, growth)

    spy_tail = tails.get("SPY") or []
    qqq_tail = tails.get("QQQ") or []
    spy_weekly = _weekly_closes(spy_tail)
    if spy_px is not None and len(spy_weekly) >= 40:
        sma40w = sum(v for _, v in spy_weekly[-40:]) / 40.0
        add_cmp("SPY vs 40周线", "SPY vs 40W SMA", spy_px, sma40w)

    spy_monthly = _monthly_closes(spy_tail)
    if spy_px is not None and len(spy_monthly) >= 12:
        sma12m = sum(v for _, v in spy_monthly[-12:]) / 12.0
        add_cmp("SPY vs 12月线", "SPY vs 12M SMA", spy_px, sma12m)

    emp_zh, emp_en = "失业率待补", "UNRATE unavailable"
    finite_unrate = [float(v) for v in unrate_values if isinstance(v, (int, float)) and math.isfinite(v)]
    if len(finite_unrate) >= 12:
        u_cur = finite_unrate[-1]
        u_sma12 = sum(finite_unrate[-12:]) / 12.0
        add_cmp("UNRATE − 12月均值", "UNRATE − 12M Mean", u_cur, u_sma12, pp=True)
        if u_cur > u_sma12:
            emp_zh, emp_en = "失业率高于 12 月均值", "UNRATE above 12M mean"
        else:
            emp_zh, emp_en = "失业率未高于 12 月均值", "UNRATE at/below 12M mean"

    style_zh: str | None = None
    style_en: str | None = None
    if spy_tail and qqq_tail:
        spy_wk_map = dict(spy_weekly)
        qqq_wk_map = dict(_weekly_closes(qqq_tail))
        common_wks = sorted(spy_wk_map.keys() & qqq_wk_map.keys())
        if len(common_wks) >= 10:
            ratios = [qqq_wk_map[w] / spy_wk_map[w] for w in common_wks[-10:] if spy_wk_map[w] > 0]
            if len(ratios) == 10:
                cur_ratio = ratios[-1]
                mean_10w = sum(ratios) / 10.0
                add_cmp("QQQ/SPY vs 10周均值", "QQQ/SPY vs 10W Mean", cur_ratio, mean_10w, digits=4)
                if cur_ratio > mean_10w:
                    style_zh, style_en = "成长占优", "Growth Leading"
                elif cur_ratio < mean_10w:
                    style_zh, style_en = "大盘占优", "Broad Market Leading"
                else:
                    style_zh, style_en = "风格持平", "Style Balanced"

    headline_zh = f"大盘趋势{regime_zh}，{style_zh or '风格待补'}，{emp_zh}"
    headline_en = f"Trend {regime_en}, {style_en or 'style pending'}, {emp_en}"
    parts_zh = [headline_zh]
    parts_en = [headline_en]
    near = min((r for r in triggers if r.get("near_threshold")), key=lambda r: abs(float(r["distance_pct"])), default=None)
    if near:
        sym = near["symbol"]
        win = near["window"]
        d = float(near["distance_pct"])
        side_zh = "支撑" if d > 0 else "阻力"
        side_en = "support" if d > 0 else "resistance"
        parts_zh.append(f"{sym} 距 {win} 日线{side_zh}仅 {abs(d):.2f}%")
        parts_en.append(f"{sym} sits {abs(d):.2f}% from SMA{win} {side_en}")
    if crossover:
        parts_zh.append(str(crossover["label_zh"]))
        parts_en.append(str(crossover["label_en"]))

    return {
        "regime": {"code": regime_code, "label_zh": regime_zh, "label_en": regime_en, "tone": regime_tone},
        "style_label_zh": style_zh,
        "style_label_en": style_en,
        "distances": distances,
        "near_threshold": any(r.get("near_threshold") for r in distances) or any(r.get("near_threshold") for r in triggers),
        "crossover_projection": crossover,
        "headline_zh": headline_zh,
        "headline_en": headline_en,
        "summary_zh": "。".join(parts_zh) + "。",
        "summary_en": ". ".join(parts_en) + ".",
    }


def build_systematic_triggers(
    bars_by_symbol: Mapping[str, Sequence[Bar]],
    *,
    windows_by_symbol: Mapping[str, Sequence[int]] | None = None,
    unrate_values: Sequence[float] = (),
) -> dict[str, Any]:
    """Build trend/style synthesis, moving-average trigger levels, and RV20 rolloff projections."""
    windows_map = windows_by_symbol or DEFAULT_WINDOWS
    instruments: dict[str, dict[str, Any]] = {}
    tails: dict[str, list[Bar]] = {}
    triggers: list[dict[str, Any]] = []
    crossover: dict[str, Any] | None = None

    for symbol, windows in windows_map.items():
        tail = _valid_tail(bars_by_symbol.get(symbol, ()))
        tails[symbol] = tail
        if not tail:
            instruments[symbol] = {"status": "missing", "symbol": symbol}
            continue
        closes = [float(bar.close) for bar in tail]
        horizons = [_ma_threshold(closes, n) for n in windows]
        rv20 = _rv20_projection(closes)
        instruments[symbol] = {
            "status": "available",
            "symbol": symbol,
            "as_of": tail[-1].date.isoformat(),
            "close": round(closes[-1], 4),
            "horizons": horizons,
            "rv20": rv20,
        }
        if symbol == "SPY" and crossover is None:
            crossover = _crossover_projection(closes, symbol)
        for item in horizons:
            if item.get("status") == "available":
                triggers.append({**item, "symbol": symbol})

    triggers.sort(key=lambda row: abs(float(row["next_close_move_pct"])))
    active_as_of = max(
        (inst["as_of"] for inst in instruments.values() if inst.get("status") == "available" and inst.get("as_of")),
        default=None,
    )
    style = _build_trend_style(instruments, tails, unrate_values, crossover, triggers)
    return {
        "status": "available" if triggers or any(i.get("rv20") for i in instruments.values()) else "unavailable",
        "as_of": active_as_of,
        "instruments": instruments,
        "nearest_triggers": triggers,
        "crossover_projection": crossover,
        "trend_style": style,
    }
