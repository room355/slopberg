"""Close-based systematic trend thresholds and conditional volatility projections.

Computes exact next-close and 5-session-flat moving-average trigger levels,
50/200 moving-average crossover projections under flat closes, and 20-day
realized volatility (RV20) rolloff projections from public daily closes.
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
    # Assume next 4 closes stay flat at current price; solve equality on day 5.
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


def build_systematic_triggers(
    bars_by_symbol: Mapping[str, Sequence[Bar]],
    *,
    windows_by_symbol: Mapping[str, Sequence[int]] | None = None,
) -> dict[str, Any]:
    """Build systematic moving-average trigger levels and RV20 rolloff projections."""
    windows_map = windows_by_symbol or DEFAULT_WINDOWS
    instruments: dict[str, dict[str, Any]] = {}
    triggers: list[dict[str, Any]] = []
    crossover: dict[str, Any] | None = None

    for symbol, windows in windows_map.items():
        tail = _valid_tail(bars_by_symbol.get(symbol, ()))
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
    return {
        "status": "available" if triggers or any(i.get("rv20") for i in instruments.values()) else "unavailable",
        "as_of": active_as_of,
        "instruments": instruments,
        "nearest_triggers": triggers,
        "crossover_projection": crossover,
    }
