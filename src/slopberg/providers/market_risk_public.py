"""Zero-dependency public market-risk data collector (no API keys required).

Syncs official/public market-risk series into `<data_dir>/market_risk.json`:
  - Cboe VIX and VIX3M daily history CSVs
  - Yahoo Finance daily closes for MOVE (`^MOVE`), DXY (`DX-Y.NYB`), WTI (`CL=F`),
    Copper (`HG=F`), Gold (`GC=F`), and equal-weight vs cap-weight breadth proxies
    (`RSP` vs `SPY`, `QQQE` vs `QQQ`)

Preserves any existing user-imported constituent breadth (`spx_above_sma50_pct`, etc.),
dealer Gamma (`gamma_direction`, `gamma_flip_spx`), or credit metrics already present
in `<data_dir>/market_risk.json`.
"""

from __future__ import annotations

import csv
from datetime import date, datetime, timezone
from io import StringIO
import json
from math import isfinite
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import quote
from zoneinfo import ZoneInfo

from slopberg.core.pit import close_cutoff, parse_iso_date
from slopberg.providers.fetchers import HttpGetter, default_http_get, parse_yahoo_chart_json

_MARKET_TZ = ZoneInfo("America/New_York")
_USER_AGENT = "Slopberg/0.1 (+https://github.com/slopberg)"

CBOE_VIX_CSV_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"
CBOE_VIX3M_CSV_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX3M_History.csv"

_PRESERVED_FIELDS = (
    "spx_above_sma50_pct",
    "spx_above_sma200_pct",
    "ndx_above_sma50_pct",
    "ndx_above_sma200_pct",
    "gamma_direction",
    "gamma_flip_spx",
    "hy_oas_bp",
    "ig_oas_bp",
    "nfci",
    "sector_strength",
)


def _parse_cboe_date(raw: str) -> date | None:
    text = raw.strip()
    if not text:
        return None
    if "-" in text:
        try:
            return parse_iso_date(text)
        except ValueError:
            return None
    parts = text.split("/")
    if len(parts) == 3:
        try:
            month, day, year = int(parts[0]), int(parts[1]), int(parts[2])
            if year < 100:
                year += 2000
            return date(year, month, day)
        except ValueError:
            return None
    return None


def parse_cboe_history_csv(payload: bytes | str) -> dict[date, float]:
    """Parse Cboe VIX / VIX3M daily history CSV into {date: close}."""
    text = payload.decode("utf-8-sig", errors="replace") if isinstance(payload, bytes) else payload
    reader = csv.DictReader(StringIO(text))
    if not reader.fieldnames:
        return {}
    date_col = next((c for c in reader.fieldnames if c and c.strip().upper() == "DATE"), None)
    close_col = next((c for c in reader.fieldnames if c and c.strip().upper() == "CLOSE"), None)
    if not date_col or not close_col:
        return {}
    out: dict[date, float] = {}
    for row in reader:
        day = _parse_cboe_date(str(row.get(date_col) or ""))
        raw_val = str(row.get(close_col) or "").strip()
        if day is None or not raw_val:
            continue
        try:
            val = float(raw_val)
        except ValueError:
            continue
        if isfinite(val) and val > 0:
            out[day] = round(val, 4)
    return out


def _bars_to_close_map(bars: Any) -> dict[date, float]:
    out: dict[date, float] = {}
    for bar in bars or ():
        if isfinite(bar.close) and bar.close > 0:
            out[bar.date] = round(float(bar.close), 4)
    return out


def _pct_change_sessions(sorted_days: list[date], closes: Mapping[date, float], idx: int, lookback: int) -> float | None:
    if idx < lookback:
        return None
    cur = closes.get(sorted_days[idx])
    prev = closes.get(sorted_days[idx - lookback])
    if cur is None or prev is None or prev <= 0:
        return None
    val = (cur / prev - 1.0) * 100.0
    return round(val, 4) if isfinite(val) else None


def _build_factor_series(closes: Mapping[date, float], unit: str) -> dict[date, dict[str, Any]]:
    days = sorted(closes)
    out: dict[date, dict[str, Any]] = {}
    for idx, day in enumerate(days):
        entry: dict[str, Any] = {"value": float(closes[day]), "unit": unit}
        c5 = _pct_change_sessions(days, closes, idx, 5)
        c20 = _pct_change_sessions(days, closes, idx, 20)
        if c5 is not None:
            entry["change_5d_pct"] = float(c5)
        if c20 is not None:
            entry["change_20d_pct"] = float(c20)
        out[day] = entry
    return out


def _build_ew_spread_series(ew_closes: Mapping[date, float], cap_closes: Mapping[date, float]) -> dict[date, dict[str, Any]]:
    common = sorted(set(ew_closes) & set(cap_closes))
    out: dict[date, dict[str, Any]] = {}
    for idx, day in enumerate(common):
        ew5 = _pct_change_sessions(common, ew_closes, idx, 5)
        cap5 = _pct_change_sessions(common, cap_closes, idx, 5)
        ew20 = _pct_change_sessions(common, ew_closes, idx, 20)
        cap20 = _pct_change_sessions(common, cap_closes, idx, 20)
        ratio = ew_closes[day] / cap_closes[day] if cap_closes[day] > 0 else None
        if ratio is None or not isfinite(ratio):
            continue
        entry: dict[str, Any] = {"value": float(round(ratio, 4)), "unit": "ratio"}
        if ew5 is not None and cap5 is not None:
            entry["change_5d_pct"] = float(round(ew5 - cap5, 4))
            entry["ew_5d_pct"] = float(round(ew5, 4))
            entry["cap_5d_pct"] = float(round(cap5, 4))
        if ew20 is not None and cap20 is not None:
            entry["change_20d_pct"] = float(round(ew20 - cap20, 4))
            entry["ew_20d_pct"] = float(round(ew20, 4))
            entry["cap_20d_pct"] = float(round(cap20, 4))
        out[day] = entry
    return out


def _load_existing_snapshots(path: Path) -> dict[date, dict[str, Any]]:
    if not path.is_file() or path.is_symlink():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    rows = raw.get("snapshots", [raw]) if isinstance(raw, dict) else raw
    if not isinstance(rows, list):
        return {}
    by_day: dict[date, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict) or not row.get("as_of"):
            continue
        try:
            day = parse_iso_date(str(row["as_of"]))
        except ValueError:
            continue
        by_day[day] = dict(row)
    return by_day


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def sync_market_risk(
    data_dir: Path,
    *,
    max_sessions: int = 504,
    http_get: HttpGetter | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Fetch public VIX/VIX3M, MOVE, cross-market, and equal-weight breadth proxies into market_risk.json."""
    getter = http_get or default_http_get
    now_utc = now or datetime.now(timezone.utc)
    warnings: list[str] = []

    def _safe_cboe(url: str, label: str) -> dict[date, float]:
        try:
            raw = getter(url, {"User-Agent": _USER_AGENT})
            return parse_cboe_history_csv(raw)
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"{label}: {exc}")
            return {}

    def _safe_yahoo(ticker: str, label: str, range_str: str = "2y") -> dict[date, float]:
        try:
            url = (
                f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(ticker)}"
                f"?interval=1d&range={quote(range_str)}&includeAdjustedClose=false"
            )
            raw = getter(url, {"User-Agent": _USER_AGENT})
            bars = parse_yahoo_chart_json(raw, now=now_utc)
            return _bars_to_close_map(bars)
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"{label}: {exc}")
            return {}

    vix_map = _safe_cboe(CBOE_VIX_CSV_URL, "Cboe VIX")
    vix3m_map = _safe_cboe(CBOE_VIX3M_CSV_URL, "Cboe VIX3M")
    # Supplement any latest session not yet posted to Cboe's overnight CSV with Yahoo index closes.
    for day, val in _safe_yahoo("^VIX", "Yahoo ^VIX", range_str="1mo" if vix_map else "2y").items():
        vix_map.setdefault(day, val)
    for day, val in _safe_yahoo("^VIX3M", "Yahoo ^VIX3M", range_str="1mo" if vix3m_map else "2y").items():
        vix3m_map.setdefault(day, val)

    move_map = _safe_yahoo("^MOVE", "Yahoo ^MOVE")
    dxy_map = _safe_yahoo("DX-Y.NYB", "Yahoo DXY")
    wti_map = _safe_yahoo("CL=F", "Yahoo WTI")
    copper_map = _safe_yahoo("HG=F", "Yahoo Copper")
    gold_map = _safe_yahoo("GC=F", "Yahoo Gold")
    rsp_map = _safe_yahoo("RSP", "Yahoo RSP", range_str="1y")
    spy_map = _safe_yahoo("SPY", "Yahoo SPY", range_str="1y")
    qqqe_map = _safe_yahoo("QQQE", "Yahoo QQQE", range_str="1y")
    qqq_map = _safe_yahoo("QQQ", "Yahoo QQQ", range_str="1y")

    dxy_series = _build_factor_series(dxy_map, "index")
    wti_series = _build_factor_series(wti_map, "usd/bbl")
    copper_series = _build_factor_series(copper_map, "usd/lb")
    gold_series = _build_factor_series(gold_map, "usd/oz")
    rsp_spy_series = _build_ew_spread_series(rsp_map, spy_map)
    qqqe_qqq_series = _build_ew_spread_series(qqqe_map, qqq_map)

    target_path = Path(data_dir) / "market_risk.json"
    existing = _load_existing_snapshots(target_path)

    all_days = sorted(
        set(vix_map)
        | set(vix3m_map)
        | set(move_map)
        | set(dxy_map)
        | set(wti_map)
        | set(existing)
    )
    if not all_days:
        raise RuntimeError("No public market-risk observations could be fetched; existing dataset left untouched.")
    selected_days = all_days[-max(1, max_sessions) :]

    # Forward-fill last known slow/holiday-mismatched cross-market factor by at most 1 calendar session? No:
    # Keep strictly same-session observations so PIT & alignment stay exact, falling back only to existing snapshot fields.
    snapshots: list[dict[str, Any]] = []
    for day in selected_days:
        prev = existing.get(day, {})
        snap: dict[str, Any] = {
            "as_of": day.isoformat(),
            "known_at": close_cutoff(day).isoformat(),
        }
        vix_v = vix_map.get(day, prev.get("vix"))
        vix3m_v = vix3m_map.get(day, prev.get("vix3m"))
        move_v = move_map.get(day, prev.get("move_index"))
        if vix_v is not None:
            snap["vix"] = float(vix_v)
        if vix3m_v is not None:
            snap["vix3m"] = float(vix3m_v)
        if move_v is not None:
            snap["move_index"] = float(move_v)

        for field in _PRESERVED_FIELDS:
            if field in prev and prev[field] is not None:
                snap[field] = prev[field]

        cross: dict[str, dict[str, Any]] = {}
        if isinstance(prev.get("cross_market"), dict):
            for k, v in prev["cross_market"].items():
                if isinstance(v, dict):
                    cross[str(k)] = dict(v)
        for key, series_map in (
            ("dxy", dxy_series),
            ("wti", wti_series),
            ("copper", copper_series),
            ("gold", gold_series),
            ("rsp_spy", rsp_spy_series),
            ("qqqe_qqq", qqqe_qqq_series),
        ):
            if day in series_map:
                cross[key] = series_map[day]
        if cross:
            snap["cross_market"] = cross

        snapshots.append(snap)

    _atomic_write_json(target_path, {"snapshots": snapshots})
    latest = snapshots[-1]
    latest_cross = latest.get("cross_market") or {}
    return {
        "snapshots": len(snapshots),
        "latest_as_of": latest["as_of"],
        "vix": latest.get("vix"),
        "vix3m": latest.get("vix3m"),
        "move_index": latest.get("move_index"),
        "cross_keys": sorted(latest_cross.keys()),
        "warnings": warnings,
    }
