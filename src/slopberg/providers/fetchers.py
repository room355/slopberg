"""Zero-dependency HTTP clients for public market, macro, and SEC EDGAR data.

All network I/O is isolated behind an injectable `http_get(url, headers)` callable
so every parser is 100% deterministic and offline-testable.
"""

from __future__ import annotations

import csv
from datetime import date, datetime, timezone
from io import StringIO
import json
from math import isfinite
import re
from typing import Callable, Mapping
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from slopberg.core.instruments import normalize_symbol
from slopberg.core.pit import Bar, FundamentalSnapshot, MacroPoint, close_cutoff, parse_instant, parse_iso_date

_MARKET_TZ = ZoneInfo("America/New_York")

HttpGetter = Callable[[str, Mapping[str, str]], bytes]

_ASCII_CIK_RE = re.compile(r"^[0-9]{1,10}$")

DEFAULT_FRED_UNITS: Mapping[str, str] = {
    "DGS10": "percent",
    "DGS2": "percent",
    "DGS30": "percent",
    "DGS3MO": "percent",
    "FEDFUNDS": "percent",
    "UNRATE": "percent",
    "SOFR": "percent",
    "EFFR": "percent",
    "T10Y2Y": "percent",
    "T10YIE": "percent",
    "BAMLH0A0HYM2": "percent",
    "BAMLC0A0CM": "percent",
    "NFCI": "index",
    "CPIAUCSL": "index",
    "CPILFESL": "index",
    "PCEPI": "index",
    "PCEPILFE": "index",
    "VIXCLS": "index",
    "WTREGEN": "millions_usd",
    "RRPONTSYD": "billions_usd",
    "WALCL": "millions_usd",
}


def default_http_get(url: str, headers: Mapping[str, str], *, timeout: float = 15.0) -> bytes:
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError(f"Refusing non-HTTPS fetch URL: {url!r}")
    req = Request(url, headers=dict(headers))
    with urlopen(req, timeout=timeout) as resp:  # noqa: S310 - scheme validated as https above
        return resp.read()


def _sec_filing_known_at(filed: date, raw_accepted: object = None) -> datetime:
    """Resolve conservative PIT dissemination timestamp for an SEC filing.

    SEC EDGAR accepts filings after regular equity market close (up to 22:00 ET).
    Unless an explicit acceptance timestamp is present, stamp end-of-day ET (23:59:59)
    so an after-hours filing never leaks prematurely into the same session's 16:00 ET close.
    """
    if isinstance(raw_accepted, str) and raw_accepted.strip():
        try:
            return parse_instant(raw_accepted)
        except ValueError:
            pass
    return datetime(filed.year, filed.month, filed.day, 23, 59, 59, tzinfo=_MARKET_TZ)


class YahooPriceClient:
    """Fetch execution-compatible unadjusted daily OHLCV bars from Yahoo Finance v8 chart JSON."""

    def __init__(self, *, http_get: HttpGetter | None = None) -> None:
        self._http_get = http_get or default_http_get

    def fetch_daily_bars(
        self,
        symbol: str,
        *,
        range_str: str = "5y",
        now: datetime | str | None = None,
    ) -> tuple[Bar, ...]:
        canonical = normalize_symbol(symbol)
        url = (
            f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(canonical)}"
            f"?interval=1d&range={quote(range_str)}&includeAdjustedClose=false"
        )
        raw = self._http_get(url, {"User-Agent": "Slopberg/0.1 (+https://github.com/slopberg)"})
        return parse_yahoo_chart_json(raw, now=now)


def parse_yahoo_chart_json(
    payload: bytes | str | Mapping[str, object],
    *,
    now: datetime | str | None = None,
) -> tuple[Bar, ...]:
    """Parse Yahoo v8 chart JSON preserving unadjusted execution prices and excluding unfinished sessions."""
    doc = json.loads(payload) if isinstance(payload, (bytes, str)) else payload
    chart = doc.get("chart") if isinstance(doc, Mapping) else None
    results = chart.get("result") if isinstance(chart, Mapping) else None
    if not isinstance(results, list) or not results:
        return ()
    series = results[0]
    if not isinstance(series, Mapping):
        return ()
    meta = series.get("meta") if isinstance(series.get("meta"), Mapping) else {}
    tz_name = meta.get("exchangeTimezoneName") if isinstance(meta, Mapping) else None
    bar_tz: timezone | ZoneInfo = _MARKET_TZ
    if isinstance(tz_name, str) and tz_name.strip():
        try:
            bar_tz = ZoneInfo(tz_name.strip())
        except ZoneInfoNotFoundError:
            bar_tz = _MARKET_TZ

    effective_now = parse_instant(now) if now is not None else datetime.now(timezone.utc)
    timestamps = series.get("timestamp") or []
    ind = series.get("indicators") or {}
    quote_rows = ind.get("quote") or []
    if not quote_rows or not isinstance(quote_rows[0], Mapping):
        return ()
    q = quote_rows[0]
    opens = q.get("open") or []
    highs = q.get("high") or []
    lows = q.get("low") or []
    closes = q.get("close") or []
    volumes = q.get("volume") or []

    by_day: dict[date, Bar] = {}
    for idx, ts in enumerate(timestamps):
        if isinstance(ts, bool) or not isinstance(ts, (int, float)) or not isfinite(ts):
            continue
        try:
            o, h, l, c = opens[idx], highs[idx], lows[idx], closes[idx]
            v = volumes[idx] if idx < len(volumes) else 0.0
        except IndexError:
            continue
        if any(
            x is None or isinstance(x, bool) or not isinstance(x, (int, float)) or not isfinite(x) or x <= 0
            for x in (o, h, l, c)
        ):
            continue
        day = datetime.fromtimestamp(ts, tz=bar_tz).date()
        bar_close = close_cutoff(day)
        # Never ingest unfinished/in-progress intraday bars as completed daily closes.
        if bar_close > effective_now:
            continue

        raw_o = round(float(o), 4)
        raw_h = round(float(h), 4)
        raw_l = round(float(l), 4)
        raw_c = round(float(c), 4)
        raw_h = max(raw_h, raw_o, raw_c)
        raw_l = min(raw_l, raw_o, raw_c)
        vol = float(v) if (not isinstance(v, bool) and isinstance(v, (int, float)) and isfinite(v) and v >= 0) else 0.0
        by_day[day] = Bar(
            date=day,
            open=raw_o,
            high=raw_h,
            low=raw_l,
            close=raw_c,
            volume=round(vol, 2),
            close_at=bar_close,
            known_at=bar_close,
            adjusted=False,
        )
    return tuple(by_day[d] for d in sorted(by_day))


class FredMacroClient:
    """Fetch official FRED economic series via public CSV endpoints (no API key required)."""

    def __init__(self, *, http_get: HttpGetter | None = None) -> None:
        self._http_get = http_get or default_http_get

    def fetch_series(
        self,
        series_id: str,
        *,
        unit: str | None = None,
        retrieved_at: datetime | str | None = None,
    ) -> tuple[MacroPoint, ...]:
        sid = normalize_symbol(series_id)
        resolved_unit = unit if unit is not None else DEFAULT_FRED_UNITS.get(sid, "index")
        url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={quote(sid)}"
        raw = self._http_get(url, {"User-Agent": "Slopberg/0.1"})
        return parse_fred_csv(sid, raw, unit=resolved_unit, retrieved_at=retrieved_at)


def parse_fred_csv(
    series_id: str,
    payload: bytes | str,
    *,
    unit: str | None = None,
    retrieved_at: datetime | str | None = None,
) -> tuple[MacroPoint, ...]:
    """Parse FRED CSV with conservative retrieval-time `known_at` (no fabricated ALFRED vintages)."""
    sid = normalize_symbol(series_id)
    resolved_unit = unit if unit is not None else DEFAULT_FRED_UNITS.get(sid, "index")
    effective_retrieved = parse_instant(retrieved_at) if retrieved_at is not None else datetime.now(timezone.utc)
    text = payload.decode("utf-8-sig") if isinstance(payload, bytes) else payload
    reader = csv.reader(StringIO(text))
    header = next(reader, None)
    if not header or len(header) < 2:
        return ()
    points: list[MacroPoint] = []
    for row in reader:
        if len(row) < 2:
            continue
        raw_day = row[0].strip()
        raw_val = row[1].strip()
        if not raw_day or not raw_val or raw_val == ".":
            continue
        try:
            obs_day = parse_iso_date(raw_day)
            val = float(raw_val)
        except ValueError:
            continue
        if not isfinite(val):
            continue
        # FRED graph CSV omits ALFRED vintage dates; stamp retrieval time to prevent revision lookahead.
        known = max(close_cutoff(obs_day), effective_retrieved)
        points.append(
            MacroPoint(
                series_id=sid,
                observation_date=obs_day,
                known_at=known,
                value=val,
                unit=resolved_unit,
                revision=1,
            )
        )
    points.sort(key=lambda p: (p.observation_date, p.known_at))
    return tuple(points)


class SecEdgarClient:
    """Fetch official SEC EDGAR XBRL Company Facts with true filing-date PIT timestamps."""

    def __init__(self, *, user_agent: str, http_get: HttpGetter | None = None) -> None:
        if not isinstance(user_agent, str) or "@" not in user_agent:
            raise ValueError("SEC EDGAR requires a contact User-Agent string (e.g. 'Slopberg research@example.com')")
        self._user_agent = user_agent.strip()
        self._http_get = http_get or default_http_get

    def fetch_fundamentals(self, symbol: str, cik: str | int) -> tuple[FundamentalSnapshot, ...]:
        canonical = normalize_symbol(symbol)
        raw_cik = str(cik).strip()
        if not _ASCII_CIK_RE.fullmatch(raw_cik) or int(raw_cik) <= 0:
            raise ValueError(f"Invalid SEC CIK {cik!r}; expected positive 1 to 10 ASCII digits")
        cik_digits = raw_cik.zfill(10)
        url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik_digits}.json"
        raw = self._http_get(url, {"User-Agent": self._user_agent, "Accept": "application/json"})
        return parse_sec_company_facts(canonical, raw)


def _duration_matches(raw_start: object, p_end: date, period_type: str) -> bool:
    """Strictly require valid start dates on flow facts and filter out cumulative 6M/9M YTD lines."""
    if not isinstance(raw_start, str) or not raw_start.strip():
        return False
    try:
        p_start = parse_iso_date(raw_start)
    except ValueError:
        return False
    days = (p_end - p_start).days
    if period_type == "quarterly":
        return 70 <= days <= 115
    if period_type == "annual":
        return 330 <= days <= 400
    return False


def _extract_us_gaap_by_filing(
    us_gaap: Mapping[str, object],
    tags: tuple[str, ...],
    unit_key: str,
) -> dict[tuple[date, str, date, str], tuple[float, str, datetime]]:
    """Extract (period_end, period_type, filed, accn) -> (value, filing_ref, known_at).

    Tag priority is applied PER ACCESSION so migrating from legacy tags (e.g. `Revenues`)
    to newer tags (`RevenueFromContractWithCustomerExcludingAssessedTax`) never erases
    historical filings, and same-day amendments with distinct accessions stay separate.
    """
    selected: dict[tuple[date, str, date, str], tuple[int, float, str, datetime]] = {}
    for priority, tag in enumerate(tags):
        entry = us_gaap.get(tag)
        if not isinstance(entry, Mapping):
            continue
        units = entry.get("units")
        if not isinstance(units, Mapping):
            continue
        rows = units.get(unit_key)
        if not isinstance(rows, list):
            continue
        for item in rows:
            if not isinstance(item, Mapping):
                continue
            form = str(item.get("form") or "").upper()
            if form.startswith("10-K"):
                period_type = "annual"
            elif form.startswith("10-Q"):
                period_type = "quarterly"
            else:
                continue
            raw_end = item.get("end")
            raw_filed = item.get("filed")
            val = item.get("val")
            if not isinstance(raw_end, str) or not isinstance(raw_filed, str):
                continue
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not isfinite(val):
                continue
            try:
                p_end = parse_iso_date(raw_end)
                filed = parse_iso_date(raw_filed)
            except ValueError:
                continue
            if not _duration_matches(item.get("start"), p_end, period_type):
                continue
            accn = str(item.get("accn") or "").strip() or f"{form}-{filed.isoformat()}"
            filing_key = (p_end, period_type, filed, accn)
            known = _sec_filing_known_at(filed, item.get("acceptanceDateTime") or item.get("accepted"))
            existing = selected.get(filing_key)
            if existing is None or priority < existing[0]:
                selected[filing_key] = (priority, float(val), f"{form}:{accn}", known)
    return {k: (val, ref, known) for k, (_prio, val, ref, known) in selected.items()}


def _pct_yoy(current: float | None, prior: float | None) -> float | None:
    if current is None or prior is None or abs(prior) < 1e-9 or prior <= 0:
        return None
    return round((current / prior - 1.0) * 100.0, 2)


def parse_sec_company_facts(symbol: str, payload: bytes | str | Mapping[str, object]) -> tuple[FundamentalSnapshot, ...]:
    canonical = normalize_symbol(symbol)
    doc = json.loads(payload) if isinstance(payload, (bytes, str)) else payload
    facts = doc.get("facts") if isinstance(doc, Mapping) else None
    us_gaap = facts.get("us-gaap") if isinstance(facts, Mapping) else None
    if not isinstance(us_gaap, Mapping):
        return ()

    rev_map = _extract_us_gaap_by_filing(
        us_gaap,
        ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet"),
        "USD",
    )
    op_map = _extract_us_gaap_by_filing(us_gaap, ("OperatingIncomeLoss",), "USD")
    ni_map = _extract_us_gaap_by_filing(us_gaap, ("NetIncomeLoss",), "USD")
    cfo_map = _extract_us_gaap_by_filing(us_gaap, ("NetCashProvidedByUsedInOperatingActivities",), "USD")
    # Strictly cash capital expenditures (never subtract non-cash accrued/unpaid capex).
    capex_map = _extract_us_gaap_by_filing(us_gaap, ("PaymentsToAcquirePropertyPlantAndEquipment",), "USD")
    eps_map = _extract_us_gaap_by_filing(us_gaap, ("EarningsPerShareDiluted",), "USD/shares")

    all_maps = (rev_map, op_map, ni_map, cfo_map, capex_map, eps_map)
    filings_by_period: dict[tuple[date, str], list[tuple[date, str]]] = {}
    for m in all_maps:
        for p_end, p_type, filed, accn in m:
            filings_by_period.setdefault((p_end, p_type), []).append((filed, accn))

    raw_snapshots: list[FundamentalSnapshot] = []
    for p_end, period_type in sorted(filings_by_period):
        ordered_filings = sorted(set(filings_by_period[(p_end, period_type)]))
        cur_rev: float | None = None
        cur_op: float | None = None
        cur_ni: float | None = None
        cur_cfo: float | None = None
        cur_capex: float | None = None
        cur_eps: float | None = None

        for rev_idx, (filed, accn) in enumerate(ordered_filings, start=1):
            fkey = (p_end, period_type, filed, accn)
            known_candidates: list[datetime] = []
            refs: list[str] = []

            if fkey in rev_map:
                cur_rev, ref, kn = rev_map[fkey]
                refs.append(ref)
                known_candidates.append(kn)
            if fkey in op_map:
                cur_op, ref, kn = op_map[fkey]
                refs.append(ref)
                known_candidates.append(kn)
            if fkey in ni_map:
                cur_ni, ref, kn = ni_map[fkey]
                refs.append(ref)
                known_candidates.append(kn)
            if fkey in cfo_map:
                cur_cfo, ref, kn = cfo_map[fkey]
                refs.append(ref)
                known_candidates.append(kn)
            if fkey in capex_map:
                capex_val, ref, kn = capex_map[fkey]
                cur_capex = abs(capex_val)
                refs.append(ref)
                known_candidates.append(kn)
            if fkey in eps_map:
                cur_eps, ref, kn = eps_map[fkey]
                refs.append(ref)
                known_candidates.append(kn)

            fcf = (cur_cfo - cur_capex) if (cur_cfo is not None and cur_capex is not None) else None
            known_at = max(known_candidates) if known_candidates else _sec_filing_known_at(filed)
            raw_snapshots.append(
                FundamentalSnapshot(
                    symbol=canonical,
                    period_end=p_end,
                    known_at=known_at,
                    period_type=period_type,
                    revenue=cur_rev,
                    operating_income=cur_op,
                    net_income=cur_ni,
                    free_cash_flow=fcf,
                    diluted_eps=cur_eps,
                    filing_ref=refs[0] if refs else f"SEC:{accn}",
                    revision=rev_idx,
                )
            )

    # Strictly causal YoY growth rates using only prior-year filings known on or before `snap.known_at`.
    enriched: list[FundamentalSnapshot] = []
    for snap in raw_snapshots:
        prior_candidates = [
            cand
            for cand in raw_snapshots
            if cand.period_type == snap.period_type
            and cand.known_at <= snap.known_at
            and 340 <= (snap.period_end - cand.period_end).days <= 390
        ]
        prior = (
            max(prior_candidates, key=lambda c: (c.period_end, c.known_at, c.revision))
            if prior_candidates
            else None
        )
        if prior is None:
            enriched.append(snap)
        else:
            enriched.append(
                FundamentalSnapshot(
                    symbol=snap.symbol,
                    period_end=snap.period_end,
                    known_at=snap.known_at,
                    period_type=snap.period_type,
                    revenue=snap.revenue,
                    operating_income=snap.operating_income,
                    net_income=snap.net_income,
                    free_cash_flow=snap.free_cash_flow,
                    diluted_eps=snap.diluted_eps,
                    revenue_yoy_pct=_pct_yoy(snap.revenue, prior.revenue),
                    eps_yoy_pct=_pct_yoy(snap.diluted_eps, prior.diluted_eps),
                    fcf_yoy_pct=_pct_yoy(snap.free_cash_flow, prior.free_cash_flow),
                    filing_ref=snap.filing_ref,
                    revision=snap.revision,
                )
            )
    enriched.sort(key=lambda s: (s.period_end, s.known_at, s.revision))
    return tuple(enriched)
