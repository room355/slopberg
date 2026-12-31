"""Zero-dependency public market-risk data collector (no API keys required).

Syncs official/public market-risk series into `<data_dir>/market_risk.json`
and supporting `<data_dir>/macro/*.json` histories:
  - Cboe VIX and VIX3M daily history CSVs (with Yahoo index fallback for latest close)
  - Yahoo Finance daily closes:
      * 5Y `^MOVE` (ICE BofA MOVE Bond Volatility — saved to macro/MOVE.json for 5Y percentile)
      * 2Y `DX-Y.NYB` (DXY — saved to macro/DXY.json for 20D/60D correlation & sparkline)
      * 2Y `CL=F` (WTI), `HG=F` (Copper), `GC=F` (Gold), `GLD` (macro/GLD.json)
      * 2Y `JPY=X` (USD/JPY — macro/USDJPY.json), `BTC-USD` (macro/BTCUSD.json)
      * 1Y `RSP`/`SPY` and `QQQE`/`QQQ` equal-weight vs cap-weight breadth proxies
  - Optional FRED public CSV macro rates & USD richness series (non-fatal):
      `DGS2`, `DGS10`, `DGS30`, `T10Y2Y`, `DFII10`, `T10YIE`,
      `DFEDTARL`, `DFEDTARU`, `RTWEXBGS`, `DTWEXBGS`,
      `BAMLH0A0HYM2`, `BAMLC0A0CM`, `NFCI`, `UNRATE`, `CPIAUCSL`

Preserves any existing user-imported constituent breadth (`spx_above_sma50_pct`, etc.),
dealer Gamma (`gamma_direction`, `gamma_flip_spx`), or custom overrides already present
in `<data_dir>/market_risk.json`.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import date, datetime, timezone
from io import StringIO
import json
from math import isfinite
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import quote
from zoneinfo import ZoneInfo

from slopberg.core.pit import MacroPoint, close_cutoff, parse_instant, parse_iso_date
from slopberg.providers.fetchers import (
    HttpGetter,
    default_http_get,
    parse_yahoo_chart_json,
)
from slopberg.providers.local import save_macro_json

_MARKET_TZ = ZoneInfo("America/New_York")
_USER_AGENT = "Slopberg/0.1 (+https://github.com/slopberg)"

CBOE_VIX_CSV_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"
CBOE_VIX3M_CSV_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX3M_History.csv"
TREASURY_NOMINAL_URL_TMPL = (
    "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
    "daily-treasury-rates.csv/{year}/all?type=daily_treasury_yield_curve&field_tdr_date_value={year}&page&_format=csv"
)
TREASURY_REAL_URL_TMPL = (
    "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
    "daily-treasury-rates.csv/{year}/all?type=daily_treasury_real_yield_curve&field_tdr_date_value={year}&page&_format=csv"
)
NYFED_EFFR_TARGET_URL = "https://markets.newyorkfed.org/api/rates/unsecured/effr/last/60.json"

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
        c1 = _pct_change_sessions(days, closes, idx, 1)
        c5 = _pct_change_sessions(days, closes, idx, 5)
        c20 = _pct_change_sessions(days, closes, idx, 20)
        if c1 is not None:
            entry["change_1d_pct"] = float(c1)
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


def _merge_save_macro(data_dir: Path, series_id: str, closes: Mapping[date, float], unit: str) -> int:
    if not closes:
        return 0
    path = Path(data_dir) / "macro" / f"{series_id}.json"
    merged: dict[date, MacroPoint] = {}
    if path.is_file() and not path.is_symlink():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            rows = raw.get("points", raw) if isinstance(raw, dict) else raw
            if isinstance(rows, list):
                for r in rows:
                    if not isinstance(r, dict) or not r.get("observation_date"):
                        continue
                    try:
                        d = parse_iso_date(str(r["observation_date"]))
                        v = float(r["value"])
                    except (ValueError, TypeError, KeyError):
                        continue
                    if not isfinite(v):
                        continue
                    known = parse_instant(r["known_at"]) if r.get("known_at") else close_cutoff(d)
                    merged[d] = MacroPoint(
                        series_id=series_id,
                        observation_date=d,
                        known_at=known,
                        value=v,
                        unit=str(r.get("unit") or unit),
                        revision=int(r.get("revision") or 1),
                    )
        except (OSError, ValueError):
            pass
    for day, val in closes.items():
        if not isfinite(val):
            continue
        merged[day] = MacroPoint(
            series_id=series_id,
            observation_date=day,
            known_at=close_cutoff(day),
            value=round(float(val), 4),
            unit=unit,
            revision=1,
        )
    ordered = tuple(merged[d] for d in sorted(merged))
    save_macro_json(path, ordered)
    return len(ordered)


def parse_treasury_yield_csv(payload: bytes | str, column_map: Mapping[str, str]) -> dict[str, dict[date, float]]:
    """Parse official US Treasury daily par/real yield curve CSV."""
    text = payload.decode("utf-8-sig", errors="replace") if isinstance(payload, bytes) else payload
    reader = csv.DictReader(StringIO(text))
    if not reader.fieldnames:
        return {}
    fields_norm = {c.strip().lower(): c for c in reader.fieldnames if c}
    date_col = fields_norm.get("date")
    if not date_col:
        return {}
    resolved_cols = {
        sid: fields_norm[col_key.lower()]
        for sid, col_key in column_map.items()
        if col_key.lower() in fields_norm
    }
    out: dict[str, dict[date, float]] = {sid: {} for sid in resolved_cols}
    for row in reader:
        day = _parse_cboe_date(str(row.get(date_col) or ""))
        if day is None:
            continue
        for sid, col in resolved_cols.items():
            raw_v = str(row.get(col) or "").strip()
            if not raw_v or raw_v.upper() == "N/A":
                continue
            try:
                val = float(raw_v)
            except ValueError:
                continue
            if isfinite(val):
                out[sid][day] = round(val, 4)
    return out


def parse_nyfed_effr_targets(payload: bytes | str) -> tuple[dict[date, float], dict[date, float]]:
    doc = json.loads(payload.decode("utf-8") if isinstance(payload, bytes) else payload)
    lows: dict[date, float] = {}
    highs: dict[date, float] = {}
    for row in doc.get("refRates") or ():
        if not isinstance(row, dict):
            continue
        raw_day = row.get("effectiveDate")
        lo, hi = row.get("targetRateFrom"), row.get("targetRateTo")
        if not raw_day or lo is None or hi is None:
            continue
        try:
            day = parse_iso_date(str(raw_day))
            lo_f, hi_f = float(lo), float(hi)
        except (ValueError, TypeError):
            continue
        if isfinite(lo_f) and isfinite(hi_f):
            lows[day] = round(lo_f, 4)
            highs[day] = round(hi_f, 4)
    return lows, highs


def sync_market_risk(
    data_dir: Path,
    *,
    max_sessions: int = 504,
    include_official_rates: bool = True,
    http_get: HttpGetter | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Fetch public VIX/VIX3M, MOVE (5Y), cross-market, FX/BTC/GLD, breadth proxies & Treasury/NY Fed rates."""
    use_parallel = http_get is None
    getter = http_get or (lambda url, headers: default_http_get(url, headers, timeout=12.0))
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

    yahoo_tasks: list[tuple[str, str, str, str]] = [
        ("move", "^MOVE", "Yahoo ^MOVE", "5y"),
        ("dxy", "DX-Y.NYB", "Yahoo DXY", "2y"),
        ("wti", "CL=F", "Yahoo WTI", "2y"),
        ("copper", "HG=F", "Yahoo Copper", "2y"),
        ("gold", "GC=F", "Yahoo Gold", "2y"),
        ("gld", "GLD", "Yahoo GLD", "2y"),
        ("usdjpy", "JPY=X", "Yahoo USD/JPY", "2y"),
        ("btc", "BTC-USD", "Yahoo BTC-USD", "2y"),
        ("rsp", "RSP", "Yahoo RSP", "1y"),
        ("spy", "SPY", "Yahoo SPY", "1y"),
        ("qqqe", "QQQE", "Yahoo QQQE", "1y"),
        ("qqq", "QQQ", "Yahoo QQQ", "1y"),
        ("vix_y", "^VIX", "Yahoo ^VIX", "2y"),
        ("vix3m_y", "^VIX3M", "Yahoo ^VIX3M", "2y"),
    ]

    results: dict[str, dict[date, float]] = {}
    if use_parallel:
        with ThreadPoolExecutor(max_workers=6) as pool:
            f_vix = pool.submit(_safe_cboe, CBOE_VIX_CSV_URL, "Cboe VIX")
            f_vix3m = pool.submit(_safe_cboe, CBOE_VIX3M_CSV_URL, "Cboe VIX3M")
            f_yahoo = {key: pool.submit(_safe_yahoo, sym, lbl, rng) for key, sym, lbl, rng in yahoo_tasks}
            vix_map = f_vix.result()
            vix3m_map = f_vix3m.result()
            for key, fut in f_yahoo.items():
                results[key] = fut.result()
    else:
        vix_map = _safe_cboe(CBOE_VIX_CSV_URL, "Cboe VIX")
        vix3m_map = _safe_cboe(CBOE_VIX3M_CSV_URL, "Cboe VIX3M")
        for key, sym, lbl, rng in yahoo_tasks:
            results[key] = _safe_yahoo(sym, lbl, rng)

    for day, val in results.get("vix_y", {}).items():
        vix_map.setdefault(day, val)
    for day, val in results.get("vix3m_y", {}).items():
        vix3m_map.setdefault(day, val)

    move_map = results.get("move", {})
    dxy_map = results.get("dxy", {})
    wti_map = results.get("wti", {})
    copper_map = results.get("copper", {})
    gold_map = results.get("gold", {})
    gld_map = results.get("gld", {})
    usdjpy_map = results.get("usdjpy", {})
    btc_map = results.get("btc", {})
    rsp_map = results.get("rsp", {})
    spy_map = results.get("spy", {})
    qqqe_map = results.get("qqqe", {})
    qqq_map = results.get("qqq", {})

    # Persist multi-year public cross-asset histories as macro JSON for 5Y percentiles & 60D correlations.
    saved_aux: dict[str, int] = {}
    for sid, cmap, unit in (
        ("MOVE", move_map, "index"),
        ("DXY", dxy_map, "index"),
        ("GLD", gld_map, "usd"),
        ("USDJPY", usdjpy_map, "jpy_per_usd"),
        ("BTCUSD", btc_map, "usd"),
    ):
        cnt = _merge_save_macro(data_dir, sid, cmap, unit)
        if cnt:
            saved_aux[sid] = cnt

    # Fetch fast, zero-key official US Treasury par/real yield curves & NY Fed EFFR target range.
    rates_synced: list[str] = []
    if include_official_rates and http_get is None:
        cur_yr = now_utc.astimezone(_MARKET_TZ).year
        rate_maps: dict[str, dict[date, float]] = {
            "DGS2": {}, "DGS10": {}, "DGS30": {}, "DFII10": {}, "DFEDTARL": {}, "DFEDTARU": {},
        }

        def _fetch_url_safe(url: str, label: str) -> bytes | None:
            try:
                return getter(url, {"User-Agent": _USER_AGENT})
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"{label}: {exc}")
                return None

        years_nom = (cur_yr - 1, cur_yr)
        years_real = tuple(range(cur_yr - 9, cur_yr + 1))  # 10Y real yield history for DFII10 10Y percentile!
        with ThreadPoolExecutor(max_workers=6) as pool:
            nom_futs = {yr: pool.submit(_fetch_url_safe, TREASURY_NOMINAL_URL_TMPL.format(year=yr), f"Treasury Nominal {yr}") for yr in years_nom}
            real_futs = {yr: pool.submit(_fetch_url_safe, TREASURY_REAL_URL_TMPL.format(year=yr), f"Treasury Real {yr}") for yr in years_real}
            effr_fut = pool.submit(_fetch_url_safe, NYFED_EFFR_TARGET_URL, "NY Fed EFFR Target")

            for yr in years_nom:
                raw = nom_futs[yr].result()
                if raw:
                    parsed = parse_treasury_yield_csv(raw, {"DGS2": "2 Yr", "DGS10": "10 Yr", "DGS30": "30 Yr"})
                    for sid, vals in parsed.items():
                        rate_maps[sid].update(vals)
            for yr in years_real:
                raw = real_futs[yr].result()
                if raw:
                    parsed = parse_treasury_yield_csv(raw, {"DFII10": "10 YR"})
                    rate_maps["DFII10"].update(parsed.get("DFII10", {}))
            raw_effr = effr_fut.result()
            if raw_effr:
                lo_m, hi_m = parse_nyfed_effr_targets(raw_effr)
                rate_maps["DFEDTARL"].update(lo_m)
                rate_maps["DFEDTARU"].update(hi_m)

        # Derive exact T10Y2Y (10Y - 2Y) and T10YIE (10Y nominal - 10Y real) on aligned Treasury sessions.
        rate_maps["T10Y2Y"] = {
            d: round(rate_maps["DGS10"][d] - rate_maps["DGS2"][d], 4)
            for d in sorted(rate_maps["DGS10"].keys() & rate_maps["DGS2"].keys())
        }
        rate_maps["T10YIE"] = {
            d: round(rate_maps["DGS10"][d] - rate_maps["DFII10"][d], 4)
            for d in sorted(rate_maps["DGS10"].keys() & rate_maps["DFII10"].keys())
        }
        for sid, cmap in rate_maps.items():
            if _merge_save_macro(data_dir, sid, cmap, "percent"):
                rates_synced.append(sid)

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
        "aux_series": saved_aux,
        "rates_synced": sorted(rates_synced),
        "warnings": warnings,
    }
