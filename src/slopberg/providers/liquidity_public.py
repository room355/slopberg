"""Zero-dependency official US liquidity monitor collector & forward reserve model.

Fetches strictly public, key-less US government and central-bank endpoints:
- NY Fed Markets API (`markets.newyorkfed.org`):
  - Reference rates with P1/P25/P75/P99 & volume: SOFR, EFFR (with policy target range), TGCR, BGCR
  - Repo & Reverse Repo operations: ON RRP, Standing Repo Facility (SRF)
  - SOMA Holdings summary (`soma/summary.json`)
  - Outright Treasury Operations (`tsy/all/results/summary/last/20.json`)
- Federal Reserve H.4.1 HTML (`federalreserve.gov/releases/h41/current/h41.htm`):
  - Wednesday level & WoW reserve balances, total assets, currency in circulation
- US Treasury Fiscal Data API (`api.fiscaldata.treasury.gov`):
  - Daily Treasury Statement (TGA opening/deposits/withdrawals/closing ledger)
  - Treasury Buybacks (`accounting/od/buybacks_operations`)
  - Treasury Auctions (`accounting/od/auctions_query`)
  - MSPD Table 1 (full marketable debt structure + TBAC bills share) & Table 3 (maturities)
- TreasuryDirect (`treasurydirect.gov/TA_WS/securities/upcoming`): announced upcoming auctions
- Local `<data_dir>/macro/*.json` (WALCL, WRESBAL, WRBWFRBL, IORB, RRPONTSYD, DFII10, DGS10, DXY, NFCI)

Computes and writes `<data_dir>/liquidity.json` powering Slopberg's 7-tab Liquidity Monitor.
"""

from __future__ import annotations

from collections import defaultdict
import csv
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
import io
import json
import math
import os
from pathlib import Path
from statistics import median
from typing import Any, Callable, Mapping, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from .fetchers import FredMacroClient

ET = ZoneInfo("America/New_York")
UTC = timezone.utc

NYFED_SOFR_URL = "https://markets.newyorkfed.org/api/rates/secured/sofr/search.json"
NYFED_EFFR_URL = "https://markets.newyorkfed.org/api/rates/unsecured/effr/search.json"
NYFED_TGCR_URL = "https://markets.newyorkfed.org/api/rates/secured/tgcr/search.json"
NYFED_BGCR_URL = "https://markets.newyorkfed.org/api/rates/secured/bgcr/search.json"
NYFED_RP_URL = "https://markets.newyorkfed.org/api/rp/results/search.json"
NYFED_SOMA_URL = "https://markets.newyorkfed.org/api/soma/summary.json"
NYFED_TSY_OPS_URL = "https://markets.newyorkfed.org/api/tsy/all/results/summary/last/20.json"
FED_H41_URL = "https://www.federalreserve.gov/releases/h41/current/h41.htm"
FED_H41_T1_CSV_URL = "https://www.federalreserve.gov/datadownload/Output.aspx?rel=H41&series=f52e72511be65e16f71d4f5858951312&lastobs=65&from=&to=&filetype=csv&label=include&layout=seriescolumn&type=package"
FED_H41_T5_CSV_URL = "https://www.federalreserve.gov/datadownload/Output.aspx?rel=H41&series=95f48646a08920cfaebeeb8eae925dea&lastobs=65&from=&to=&filetype=csv&label=include&layout=seriescolumn&type=package"
DTS_TGA_URL = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/dts/operating_cash_balance"
TREASURYDIRECT_UPCOMING_URL = "https://www.treasurydirect.gov/TA_WS/securities/upcoming?format=json"
AUCTIONS_URL = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/od/auctions_query"
BUYBACKS_URL = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/od/buybacks_operations"
MSPD_T1_URL = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/debt/mspd/mspd_table_1"
MSPD_T3_URL = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/debt/mspd/mspd_table_3_market"

_ALLOWED_HOSTS = frozenset({
    "markets.newyorkfed.org",
    "www.federalreserve.gov",
    "federalreserve.gov",
    "api.fiscaldata.treasury.gov",
    "www.treasurydirect.gov",
    "treasurydirect.gov",
    "fred.stlouisfed.org",
    "api.stlouisfed.org",
})
_DEFAULT_UA = "SlopbergOpenResearch/0.1 (+https://github.com/room355/slopberg)"

_TGA_ACCOUNT_FIELDS = {
    "Treasury General Account (TGA) Closing Balance": "open_today_bal",
    "Treasury General Account (TGA)": "close_today_bal",
    "Federal Reserve Account": "close_today_bal",
}


def _to_float(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return float(raw) if math.isfinite(float(raw)) else None
    text = str(raw).strip().replace(",", "").lstrip("$")
    if not text or text.lower() in ("null", "none", "n/a", "-", "."):
        return None
    try:
        val = float(text)
    except ValueError:
        return None
    return val if math.isfinite(val) else None


def _r(val: float | None, digits: int = 2) -> float | None:
    if val is None or not math.isfinite(val):
        return None
    return round(float(val), digits)


def _fetch_bytes(
    url: str,
    params: Mapping[str, str] | None = None,
    *,
    accept: str = "application/json",
    timeout: float = 15.0,
    opener: Callable[[Request, float], Any] | None = None,
) -> bytes:
    full_url = f"{url}?{urlencode(params)}" if params else url
    parsed = urlparse(full_url)
    if parsed.scheme != "https" or parsed.hostname not in _ALLOWED_HOSTS:
        raise ValueError(f"Disallowed liquidity host: {full_url}")
    req = Request(full_url, headers={"User-Agent": _DEFAULT_UA, "Accept": accept})
    fn = opener or (lambda r, t: urlopen(r, timeout=t))
    with fn(req, timeout) as resp:
        final = resp.geturl() if hasattr(resp, "geturl") else full_url
        if urlparse(final).hostname not in _ALLOWED_HOSTS:
            raise ValueError(f"Redirected outside official liquidity hosts: {final}")
        return resp.read(20 * 1024 * 1024)


def _fetch_json(
    url: str,
    params: Mapping[str, str] | None = None,
    *,
    timeout: float = 15.0,
    opener: Callable[[Request, float], Any] | None = None,
) -> Any:
    raw = _fetch_bytes(url, params, accept="application/json", timeout=timeout, opener=opener)
    data = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(data, (dict, list)):
        raise ValueError(f"Expected JSON from {url}")
    return data


class _H41TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr":
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row:
            self.rows.append(self._row)
            self._row = None

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)


def parse_fed_h41_ddp_csv(
    raw: bytes,
    code_map: Mapping[str, str],
    *,
    end_iso: str | None = None,
) -> dict[str, dict[str, float]]:
    """Parse official Federal Reserve H.4.1 DDP CSV packages into {target_key: {YYYY-MM-DD: billions_usd}}."""
    text = raw.decode("utf-8-sig", errors="replace")
    rows = list(csv.reader(io.StringIO(text)))
    if len(rows) < 7:
        return {}
    # Find the row containing series codes (e.g. 'RESH4R_N.WW', 'RESPPA_N.WW')
    header_idx: int | None = None
    col_targets: dict[int, str] = {}
    for r_idx in range(min(10, len(rows))):
        matches = {
            c_idx: code_map[cell.strip()]
            for c_idx, cell in enumerate(rows[r_idx])
            if cell.strip() in code_map
        }
        if matches:
            header_idx = r_idx
            col_targets = matches
            break
    if header_idx is None:
        return {}
    out: dict[str, dict[str, float]] = {v: {} for v in code_map.values()}
    for row in rows[header_idx + 1 :]:
        if not row:
            continue
        day = row[0].strip()[:10]
        if len(day) != 10 or day[4] != "-" or day[7] != "-":
            continue
        if end_iso and day > end_iso:
            continue
        for c_idx, target_key in col_targets.items():
            if c_idx >= len(row):
                continue
            val_m = _to_float(row[c_idx])
            if val_m is not None:
                out[target_key][day] = round(val_m / 1000.0, 3)
    return {k: dict(sorted(v.items())) for k, v in out.items() if v}


def parse_fed_h41_html(raw: bytes) -> dict[str, tuple[float | None, float | None]]:
    """Extract Wednesday levels & WoW deltas (in billions USD) from official Fed H.4.1 HTML Table 1."""
    parser = _H41TableParser()
    parser.feed(raw.decode("utf-8-sig", errors="replace"))
    parser.close()
    targets = {
        "walcl": "total factors supplying reserve funds",
        "reserves": "reserve balances with federal reserve banks",
        "currency": "currency in circulation",
    }
    found: dict[str, tuple[float | None, float | None]] = {}
    for row in parser.rows:
        if len(row) < 5:
            continue
        label = row[0].lower()
        for key, needle in targets.items():
            if key in found or not label.startswith(needle):
                continue
            wed_m = _to_float(row[4].replace(" ", ""))
            wow_m = _to_float(row[2].replace(" ", ""))
            if wed_m is not None:
                found[key] = (
                    round(wed_m / 1000.0, 2),
                    round(wow_m / 1000.0, 2) if wow_m is not None else None,
                )
    return found


def parse_nyfed_ref_rates(payload: Mapping[str, Any], rate_type: str) -> dict[str, float]:
    """Extract {YYYY-MM-DD: percent_rate} from NY Fed SOFR/EFFR/TGCR/BGCR response."""
    rows = payload.get("refRates")
    if not isinstance(rows, list):
        return {}
    out: dict[str, float] = {}
    for row in rows:
        if not isinstance(row, Mapping) or row.get("type") != rate_type:
            continue
        day = str(row.get("effectiveDate") or "").strip()[:10]
        val = _to_float(row.get("percentRate"))
        if len(day) == 10 and val is not None:
            out[day] = val
    return dict(sorted(out.items()))


def parse_nyfed_rate_details(payload: Mapping[str, Any], rate_type: str) -> dict[str, dict[str, float | None]]:
    """Extract full percentile distribution, volume ($B), and policy target bounds per effectiveDate."""
    rows = payload.get("refRates")
    if not isinstance(rows, list):
        return {}
    out: dict[str, dict[str, float | None]] = {}
    for row in rows:
        if not isinstance(row, Mapping) or row.get("type") != rate_type:
            continue
        day = str(row.get("effectiveDate") or "").strip()[:10]
        val = _to_float(row.get("percentRate"))
        if len(day) != 10 or val is None:
            continue
        out[day] = {
            "rate": val,
            "p1": _to_float(row.get("percentPercentile1")),
            "p25": _to_float(row.get("percentPercentile25")),
            "p75": _to_float(row.get("percentPercentile75")),
            "p99": _to_float(row.get("percentPercentile99")),
            "volume_b": _to_float(row.get("volumeInBillions")),
            "target_low": _to_float(row.get("targetRateFrom")),
            "target_high": _to_float(row.get("targetRateTo")),
        }
    return dict(sorted(out.items()))


def parse_nyfed_rp_ops(payload: Mapping[str, Any]) -> tuple[dict[str, float], dict[str, float]]:
    """Extract daily (on_rrp_b, srf_b) in billions USD from NY Fed repo/reverse-repo results."""
    ops = (payload.get("repo") or {}).get("operations") if isinstance(payload.get("repo"), Mapping) else None
    if not isinstance(ops, list):
        return {}, {}
    rrp: dict[str, float] = defaultdict(float)
    srf: dict[str, float] = defaultdict(float)
    for op in ops:
        if not isinstance(op, Mapping):
            continue
        op_type = op.get("operationType")
        if op_type not in ("Reverse Repo", "Repo"):
            continue
        term = str(op.get("term") or op.get("termType") or "").strip().lower()
        if term not in ("overnight", "o/n"):
            continue
        day = str(op.get("operationDate") or "").strip()[:10]
        accepted = _to_float(op.get("totalAmtAccepted"))
        if len(day) != 10 or accepted is None:
            continue
        billions = accepted / 1e9
        if op_type == "Reverse Repo":
            rrp[day] += billions
        else:
            srf[day] += billions
    return (
        {d: round(v, 3) for d, v in sorted(rrp.items())},
        {d: round(v, 3) for d, v in sorted(srf.items())},
    )


def parse_nyfed_soma(payload: Mapping[str, Any], *, ref_iso: str | None = None) -> dict[str, Any] | None:
    """Extract SOMA holdings summary (Total, Treasury, Bills, MBS in $B) with 30d/90d deltas."""
    rows = (payload.get("soma") or {}).get("summary") if isinstance(payload.get("soma"), Mapping) else None
    if not isinstance(rows, list) or not rows:
        return None
    parsed: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        day = str(row.get("asOfDate") or "").strip()[:10]
        if len(day) != 10 or (ref_iso and day > ref_iso):
            continue
        total = _to_float(row.get("total"))
        if total is None:
            continue
        bills = _to_float(row.get("bills")) or 0.0
        notesbonds = _to_float(row.get("notesbonds")) or 0.0
        tips = _to_float(row.get("tips")) or 0.0
        tips_comp = _to_float(row.get("tipsInflationCompensation")) or 0.0
        frn = _to_float(row.get("frn")) or 0.0
        mbs = (_to_float(row.get("mbs")) or 0.0) + (_to_float(row.get("cmbs")) or 0.0)
        treasury = bills + notesbonds + tips + tips_comp + frn
        parsed.append({
            "date": day,
            "total_b": round(total / 1e9, 2),
            "treasury_b": round(treasury / 1e9, 2),
            "bills_b": round(bills / 1e9, 2),
            "mbs_b": round(mbs / 1e9, 2),
        })
    if not parsed:
        return None
    parsed.sort(key=lambda r: r["date"])
    latest = parsed[-1]
    latest_dt = date.fromisoformat(latest["date"])

    def _prior(days_back: int) -> dict[str, Any] | None:
        cutoff = (latest_dt - timedelta(days=days_back)).isoformat()
        cands = [r for r in parsed if r["date"] <= cutoff]
        return cands[-1] if cands else None

    p30 = _prior(28)
    p90 = _prior(84)

    def _item(key: str, code: str, label_zh: str, label_en: str) -> dict[str, Any]:
        cur = latest[key]
        d30 = _r(cur - p30[key], 2) if p30 else None
        d30_pct = _r((cur - p30[key]) / p30[key] * 100.0, 2) if (p30 and p30[key] > 0) else None
        d90 = _r(cur - p90[key], 2) if p90 else None
        d90_pct = _r((cur - p90[key]) / p90[key] * 100.0, 2) if (p90 and p90[key] > 0) else None
        return {
            "code": code,
            "label_zh": label_zh,
            "label_en": label_en,
            "value_b": cur,
            "as_of": latest["date"],
            "d30_b": d30,
            "d30_pct": d30_pct,
            "d90_b": d90,
            "d90_pct": d90_pct,
        }

    return {
        "as_of": latest["date"],
        "components": [
            _item("total_b", "SOMA_TOTAL", "合计", "Total SOMA"),
            _item("treasury_b", "SOMA_TREASURY", "美国国债", "US Treasuries"),
            _item("bills_b", "SOMA_BILLS", "短期国债", "Treasury Bills"),
            _item("mbs_b", "SOMA_MBS", "抵押贷款支持证券", "Agency MBS"),
        ],
    }


def parse_nyfed_tsy_ops(payload: Mapping[str, Any], *, ref_day: date) -> dict[str, Any]:
    """Extract NY Fed outright Treasury purchase/sale operations and 30d accepted total ($B)."""
    auctions = (payload.get("treasury") or {}).get("auctions") if isinstance(payload.get("treasury"), Mapping) else None
    if not isinstance(auctions, list):
        return {"accepted_30d_b": 0.0, "latest_accepted_b": None, "latest_date": None, "recent_results": []}
    cutoff_30 = (ref_day - timedelta(days=30)).isoformat()
    ref_iso = ref_day.isoformat()
    rows: list[dict[str, Any]] = []
    sum_30 = 0.0
    for row in auctions:
        if not isinstance(row, Mapping):
            continue
        op_date = str(row.get("operationDate") or "").strip()[:10]
        if len(op_date) != 10 or op_date > ref_iso:
            continue
        settle_date = str(row.get("settlementDate") or "").strip()[:10]
        submitted = _to_float(row.get("totalParAmtSubmitted"))
        accepted = _to_float(row.get("totalParAmtAccepted"))
        sub_b = round(submitted / 1e9, 3) if submitted is not None else None
        acc_b = round(accepted / 1e9, 3) if accepted is not None else None
        if acc_b is not None and op_date >= cutoff_30:
            sum_30 += acc_b
        m_start = str(row.get("maturityRangeStart") or "").strip()[:10]
        m_end = str(row.get("maturityRangeEnd") or "").strip()[:10]
        rows.append({
            "operation_date": op_date,
            "settlement_date": settle_date,
            "operation_type": str(row.get("operationType") or "Treasury Operation")[:80],
            "maturity_range": f"{m_start} – {m_end}" if (m_start and m_end) else (m_start or m_end or "—"),
            "submitted_b": sub_b,
            "accepted_b": acc_b,
        })
    rows.sort(key=lambda r: (r["operation_date"], r["settlement_date"]), reverse=True)
    return {
        "accepted_30d_b": round(sum_30, 3),
        "latest_accepted_b": rows[0]["accepted_b"] if rows else None,
        "latest_date": rows[0]["operation_date"] if rows else None,
        "recent_results": rows[:15],
    }


def parse_treasury_buybacks(payload: Mapping[str, Any], *, ref_day: date) -> dict[str, Any]:
    """Extract US Treasury buyback operations & 30d accepted total ($B) from Fiscal Data."""
    data = payload.get("data") if isinstance(payload, Mapping) else None
    if not isinstance(data, list):
        return {"accepted_30d_b": 0.0, "latest_accepted_b": None, "latest_date": None, "recent_results": []}
    cutoff_30 = (ref_day - timedelta(days=30)).isoformat()
    ref_iso = ref_day.isoformat()
    rows: list[dict[str, Any]] = []
    sum_30 = 0.0
    for row in data:
        if not isinstance(row, Mapping):
            continue
        op_date = str(row.get("operation_date") or "").strip()[:10]
        if len(op_date) != 10 or op_date > ref_iso:
            continue
        settle_date = str(row.get("settlement_date") or "").strip()[:10]
        max_par = _to_float(row.get("max_par_amt_redeemed"))
        offered = _to_float(row.get("total_par_amt_offered"))
        accepted = _to_float(row.get("total_par_amt_accepted"))
        max_b = round(max_par / 1e9, 3) if max_par is not None else None
        off_b = round(offered / 1e9, 3) if offered is not None else None
        acc_b = round(accepted / 1e9, 3) if accepted is not None else None
        if acc_b is not None and op_date >= cutoff_30:
            sum_30 += acc_b
        rows.append({
            "operation_date": op_date,
            "settlement_date": settle_date,
            "operation_type": str(row.get("operation_type") or "Buyback")[:64],
            "security_type": str(row.get("security_type") or "Treasury")[:64],
            "maturity_bucket": str(row.get("maturity_bucket") or "—").replace("_to_", " – ")[:64],
            "max_par_b": max_b,
            "offered_b": off_b,
            "accepted_b": acc_b,
        })
    rows.sort(key=lambda r: (r["operation_date"], r["settlement_date"]), reverse=True)
    return {
        "accepted_30d_b": round(sum_30, 3),
        "latest_accepted_b": rows[0]["accepted_b"] if rows else None,
        "latest_date": rows[0]["operation_date"] if rows else None,
        "recent_results": rows[:15],
    }


def parse_dts_tga(payload: Mapping[str, Any]) -> dict[str, float]:
    """Extract {YYYY-MM-DD: tga_billions_usd} from Treasury DTS operating cash balance."""
    rows = payload.get("data")
    if not isinstance(rows, list):
        return {}
    out: dict[str, float] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        field = _TGA_ACCOUNT_FIELDS.get(str(row.get("account_type") or ""))
        if not field:
            continue
        day = str(row.get("record_date") or "").strip()[:10]
        val_m = _to_float(row.get(field))
        if len(day) == 10 and val_m is not None:
            out[day] = round(val_m / 1000.0, 3)
    return dict(sorted(out.items()))


def parse_dts_cash_ledger(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Extract daily TGA opening/deposits/withdrawals/closing reconciliation ($B) from DTS Table I."""
    rows = payload.get("data")
    if not isinstance(rows, list):
        return []
    by_day: dict[str, dict[str, float | None]] = defaultdict(lambda: {
        "opening_b": None, "deposits_b": None, "withdrawals_b": None, "closing_b": None,
    })
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        day = str(row.get("record_date") or "").strip()[:10]
        if len(day) != 10:
            continue
        acct = str(row.get("account_type") or "").strip()
        val_m = _to_float(row.get("open_today_bal"))
        if val_m is None:
            val_m = _to_float(row.get("close_today_bal"))
        if val_m is None:
            continue
        val_b = round(val_m / 1000.0, 3)
        if "Opening Balance" in acct and "TGA" in acct:
            by_day[day]["opening_b"] = val_b
        elif "Total TGA Deposits" in acct:
            by_day[day]["deposits_b"] = val_b
        elif "Total TGA Withdrawals" in acct:
            by_day[day]["withdrawals_b"] = val_b
        elif "Closing Balance" in acct and "TGA" in acct:
            by_day[day]["closing_b"] = val_b
        elif acct in ("Treasury General Account (TGA)", "Federal Reserve Account"):
            close_m = _to_float(row.get("close_today_bal"))
            open_m = _to_float(row.get("open_today_bal"))
            if close_m is not None:
                by_day[day]["closing_b"] = round(close_m / 1000.0, 3)
            if open_m is not None and by_day[day]["opening_b"] is None:
                by_day[day]["opening_b"] = round(open_m / 1000.0, 3)
    out: list[dict[str, Any]] = []
    for day in sorted(by_day)[-30:]:
        rec = by_day[day]
        op, dep, wdr, cl = rec["opening_b"], rec["deposits_b"], rec["withdrawals_b"], rec["closing_b"]
        if cl is None and op is None:
            continue
        delta = round(cl - op, 3) if (cl is not None and op is not None) else None
        residual = (
            round((op + dep - wdr) - cl, 3)
            if (op is not None and dep is not None and wdr is not None and cl is not None)
            else None
        )
        out.append({
            "date": day,
            "opening_b": op,
            "deposits_b": dep,
            "withdrawals_b": wdr,
            "closing_b": cl,
            "delta_b": delta,
            "residual_b": residual,
        })
    return out


def parse_mspd_stock_structure(payload: Mapping[str, Any]) -> dict[str, Any] | None:
    """Extract full MSPD Table 1 marketable debt composition ($B & %) and TBAC bills band status."""
    rows = payload.get("data")
    if not isinstance(rows, list) or not rows:
        return None
    latest_date = max((str(r.get("record_date") or "")[:10] for r in rows if isinstance(r, Mapping)), default="")
    if len(latest_date) != 10:
        return None
    buckets: dict[str, float] = {}
    total_marketable: float | None = None
    marketable_sum = 0.0
    for row in rows:
        if not isinstance(row, Mapping) or str(row.get("record_date") or "")[:10] != latest_date:
            continue
        cls_desc = str(row.get("security_class_desc") or "").strip().lower()
        typ_desc = str(row.get("security_type_desc") or "").strip().lower()
        amt_m = _to_float(row.get("total_mil_amt")) or _to_float(row.get("debt_held_public_mil_amt"))
        if amt_m is None:
            continue
        amt_b = round(amt_m / 1000.0, 2)
        if "total marketable" in cls_desc or "total marketable" in typ_desc:
            total_marketable = amt_b
            continue
        if cls_desc == "bills" or typ_desc == "bills":
            buckets["BILLS"] = amt_b
        elif cls_desc == "notes" or typ_desc == "notes":
            buckets["NOTES"] = amt_b
        elif cls_desc == "bonds" or typ_desc == "bonds":
            buckets["BONDS"] = amt_b
        elif "inflation" in cls_desc or "tips" in cls_desc or "tips" in typ_desc:
            buckets["TIPS"] = amt_b
        elif "floating" in cls_desc or "frn" in cls_desc or "frn" in typ_desc:
            buckets["FRN"] = amt_b
        if typ_desc == "marketable" and cls_desc and "total" not in cls_desc:
            marketable_sum += amt_b
    denom = total_marketable if (total_marketable and total_marketable > 0) else (round(marketable_sum, 2) if marketable_sum > 0 else None)
    if not denom:
        return None
    bills = buckets.get("BILLS")
    notes = buckets.get("NOTES")
    bonds = buckets.get("BONDS")
    bills_share = round(bills / denom * 100.0, 2) if bills is not None else None
    coupons_val = (notes or 0.0) + (bonds or 0.0)
    coupons_share = round(coupons_val / denom * 100.0, 2) if (notes is not None or bonds is not None) else None
    band = (
        "above" if (bills_share is not None and bills_share > 20.0)
        else "below" if (bills_share is not None and bills_share < 15.0)
        else "within" if bills_share is not None
        else "unknown"
    )
    meta = [
        ("BILLS", "短债 Bills", "Treasury Bills"),
        ("NOTES", "中期国债 Notes", "Treasury Notes"),
        ("BONDS", "长期国债 Bonds", "Treasury Bonds"),
        ("TIPS", "通胀保值债 TIPS", "TIPS"),
        ("FRN", "浮息债 FRN", "Floating Rate Notes"),
    ]
    components: list[dict[str, Any]] = []
    for code, zh, en in meta:
        val = buckets.get(code)
        if val is not None:
            components.append({
                "code": f"TSY_MSPD_{code}",
                "label_zh": zh,
                "label_en": en,
                "value_b": val,
                "share_pct": round(val / denom * 100.0, 2),
                "as_of": latest_date,
            })
    components.append({
        "code": "TSY_MSPD_TOTAL_MARKETABLE",
        "label_zh": "可交易国债合计",
        "label_en": "Total Marketable",
        "value_b": denom,
        "share_pct": 100.0,
        "as_of": latest_date,
    })
    return {
        "as_of": latest_date,
        "bills_share_pct": bills_share,
        "coupons_share_pct": coupons_share,
        "bills_band_position": band,
        "components": components,
    }


def parse_mspd_bills_share(payload: Mapping[str, Any]) -> tuple[str | None, float | None]:
    """Extract (record_date, bills_share_pct) from MSPD Table 1 (supports real security_class_desc & fallback)."""
    struct = parse_mspd_stock_structure(payload)
    if struct is None:
        return None, None
    return struct["as_of"], struct["bills_share_pct"]


def parse_treasury_settlements(
    auctions_payload: Any,
    mspd_t3_payload: Mapping[str, Any] | None,
    *,
    start_day: date,
    end_day: date,
    upcoming_payload: Any = None,
) -> list[dict[str, Any]]:
    """Combine TreasuryDirect upcoming auctions, Fiscal Data auctions, and MSPD Table 3 maturities."""
    issuance: dict[tuple[str, str], float] = defaultdict(float)
    maturities: dict[tuple[str, str], float] = defaultdict(float)
    seen_cusip_issue: set[tuple[str, str]] = set()

    def _norm_sec_type(raw_type: str) -> str:
        low = raw_type.lower()
        if "bill" in low:
            return "Bill"
        if "note" in low:
            return "Note"
        if "bond" in low:
            return "Bond"
        if "inflation" in low or "tips" in low:
            return "TIPS"
        if "floating" in low or "frn" in low:
            return "FRN"
        return raw_type[:24] or "Treasury"

    if isinstance(upcoming_payload, list):
        for row in upcoming_payload:
            if not isinstance(row, Mapping):
                continue
            settle_s = str(row.get("issueDate") or "").strip()[:10]
            if len(settle_s) != 10:
                continue
            try:
                s_day = date.fromisoformat(settle_s)
            except ValueError:
                continue
            if s_day < start_day or s_day > end_day:
                continue
            sec_type = _norm_sec_type(str(row.get("securityType") or "Treasury"))
            amt_usd = _to_float(row.get("offeringAmount")) or _to_float(row.get("totalAccepted"))
            cusip = str(row.get("cusip") or "").strip()
            if amt_usd is not None and amt_usd > 0:
                if cusip:
                    seen_cusip_issue.add((cusip, settle_s))
                issuance[(settle_s, sec_type)] += amt_usd / 1e9

    if isinstance(auctions_payload, Mapping) and isinstance(auctions_payload.get("data"), list):
        for row in auctions_payload["data"]:
            if not isinstance(row, Mapping):
                continue
            settle_s = str(row.get("issue_date") or "").strip()[:10]
            if len(settle_s) != 10:
                continue
            try:
                s_day = date.fromisoformat(settle_s)
            except ValueError:
                continue
            if s_day < start_day or s_day > end_day:
                continue
            cusip = str(row.get("cusip") or "").strip()
            if cusip and (cusip, settle_s) in seen_cusip_issue:
                continue
            sec_type = _norm_sec_type(str(row.get("security_type") or "Treasury"))
            amt_usd = _to_float(row.get("total_accepted")) or _to_float(row.get("offering_amt"))
            if amt_usd is not None and amt_usd > 0:
                issuance[(settle_s, sec_type)] += amt_usd / 1e9

    if isinstance(mspd_t3_payload, Mapping) and isinstance(mspd_t3_payload.get("data"), list):
        for row in mspd_t3_payload["data"]:
            if not isinstance(row, Mapping):
                continue
            mat_s = str(row.get("maturity_date") or "").strip()[:10]
            if len(mat_s) != 10:
                continue
            try:
                m_day = date.fromisoformat(mat_s)
            except ValueError:
                continue
            if m_day < start_day or m_day > end_day:
                continue
            raw_type = str(row.get("security_class1_desc") or row.get("security_type_desc") or "Treasury").strip()
            sec_type = _norm_sec_type(raw_type)
            amt_m = (
                _to_float(row.get("outstanding_amt"))
                or _to_float(row.get("total_mil_amt"))
                or _to_float(row.get("debt_held_public_mil_amt"))
            )
            if amt_m is not None and amt_m > 0:
                maturities[(mat_s, sec_type)] += amt_m / 1000.0

    keys = sorted(set(issuance) | set(maturities))
    rows: list[dict[str, Any]] = []
    for s_day, sec_type in keys:
        gross = round(issuance.get((s_day, sec_type), 0.0), 3)
        mat = round(maturities.get((s_day, sec_type), 0.0), 3)
        has_iss = gross > 0
        has_mat = mat > 0
        net = round(gross - mat, 3) if (has_iss and has_mat) else None
        if has_iss and has_mat:
            note_zh = f"{sec_type} 已知发行与存量到期滚动"
            note_en = f"{sec_type} announced issuance vs MSPD maturities"
        elif has_iss:
            note_zh = f"{sec_type} 已公告发行交割"
            note_en = f"{sec_type} announced issuance settlement"
        else:
            note_zh = f"{sec_type} MSPD 存量本金到期（待公告滚动发行）"
            note_en = f"{sec_type} MSPD principal maturity (rollover pending announcement)"
        rows.append({
            "date": s_day,
            "security_type": sec_type,
            "gross_issuance_b": gross if has_iss else None,
            "maturities_b": mat if has_mat else None,
            "net_settlement_b": net,
            "note_zh": note_zh,
            "note_en": note_en,
        })
    return rows[:60]


def _is_quarter_end_window(day_iso: str) -> bool:
    """True for last 2 weekdays of Mar/Jun/Sep/Dec or first weekday of Jan/Apr/Jul/Oct."""
    d = date.fromisoformat(day_iso)
    if d.month in (3, 6, 9, 12):
        # Find last weekday of month
        nxt = date(d.year + (1 if d.month == 12 else 0), 1 if d.month == 12 else d.month + 1, 1)
        last_wd = nxt - timedelta(days=1)
        while last_wd.weekday() >= 5:
            last_wd -= timedelta(days=1)
        prev_wd = last_wd - timedelta(days=1)
        while prev_wd.weekday() >= 5:
            prev_wd -= timedelta(days=1)
        return d in (last_wd, prev_wd)
    if d.month in (1, 4, 7, 10):
        first_wd = date(d.year, d.month, 1)
        if d.month == 1 and first_wd.day == 1:
            first_wd = date(d.year, 1, 2)
        while first_wd.weekday() >= 5:
            first_wd += timedelta(days=1)
        return d == first_wd
    return False


def _percentile(values: Sequence[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = q * (len(ordered) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return ordered[lo]
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def _window_stats(slice_rows: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    if not slice_rows:
        return None
    sofr_bp = [r["sofr_iorb_bp"] for r in slice_rows if r.get("sofr_iorb_bp") is not None]
    effr_bp = [r["effr_iorb_bp"] for r in slice_rows if r.get("effr_iorb_bp") is not None]
    basis_bp = [r["sofr_effr_bp"] for r in slice_rows if r.get("sofr_effr_bp") is not None]
    p99_bp = [r["sofr_p99_bp"] for r in slice_rows if r.get("sofr_p99_bp") is not None]
    tail_bp = [r["sofr_tail_bp"] for r in slice_rows if r.get("sofr_tail_bp") is not None]
    srf_vals = [r["srf_b"] for r in slice_rows if r.get("srf_b") is not None]
    return {
        "count": len(slice_rows),
        "start": slice_rows[0]["date"],
        "end": slice_rows[-1]["date"],
        "sofr_bp": _r(median(sofr_bp), 2) if sofr_bp else None,
        "effr_bp": _r(median(effr_bp), 2) if effr_bp else None,
        "basis_bp": _r(median(basis_bp), 2) if basis_bp else None,
        "sofr_peak_bp": _r(max(sofr_bp), 2) if sofr_bp else None,
        "sofr_p99_bp": _r(median(p99_bp), 2) if p99_bp else None,
        "sofr_tail_bp": _r(median(tail_bp), 2) if tail_bp else None,
        "srf_total_b": _r(sum(srf_vals), 3) if srf_vals else None,
        "srf_peak_b": _r(max(srf_vals), 3) if srf_vals else None,
        "srf_days": sum(1 for v in srf_vals if v > 0),
        "sofr_watch_days": sum(1 for v in sofr_bp if v >= 5.0),
    }


def _compute_funding_analytics(
    series: Sequence[Mapping[str, Any]],
    *,
    latest_rrp: float | None,
    rrp_date: str | None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, list[float]]:
    """Build 5-day vs prior-5-day comparison, 60d baseline, non-quarter-end persistent basis, and 20d path."""
    if not series:
        return None, None, []
    recent = _window_stats(series[-5:]) if len(series) >= 5 else _window_stats(series)
    previous = _window_stats(series[-10:-5]) if len(series) >= 10 else None
    base_slice = series[-65:-5] if len(series) >= 15 else series[:-5]
    baseline = None
    if base_slice:
        s_vals = [r["sofr_iorb_bp"] for r in base_slice if r.get("sofr_iorb_bp") is not None]
        e_vals = [r["effr_iorb_bp"] for r in base_slice if r.get("effr_iorb_bp") is not None]
        if s_vals or e_vals:
            baseline = {
                "count": len(base_slice),
                "start": base_slice[0]["date"],
                "end": base_slice[-1]["date"],
                "sofr_p25_bp": _r(_percentile(s_vals, 0.25), 2) if s_vals else None,
                "sofr_bp": _r(median(s_vals), 2) if s_vals else None,
                "sofr_p75_bp": _r(_percentile(s_vals, 0.75), 2) if s_vals else None,
                "effr_p25_bp": _r(_percentile(e_vals, 0.25), 2) if e_vals else None,
                "effr_bp": _r(median(e_vals), 2) if e_vals else None,
                "effr_p75_bp": _r(_percentile(e_vals, 0.75), 2) if e_vals else None,
            }
    compare_5d = {"previous": previous, "recent": recent, "baseline": baseline}

    # 20-session path: 4 consecutive 5-day medians of SOFR - IORB (or SOFR - EFFR fallback)
    path_key = "sofr_iorb_bp" if any(r.get("sofr_iorb_bp") is not None for r in series[-20:]) else "sofr_effr_bp"
    path_20d: list[float] = []
    if len(series) >= 20:
        tail20 = series[-20:]
        chunks = [tail20[i : i + 5] for i in (0, 5, 10, 15)]
        meds = [
            _r(median([x[path_key] for x in ch if x.get(path_key) is not None]), 1)
            for ch in chunks
            if any(x.get(path_key) is not None for x in ch)
        ]
        if len(meds) == 4 and all(v is not None for v in meds):
            path_20d = [float(v) for v in meds if v is not None]
    if not path_20d and previous and recent:
        p_v = previous["sofr_bp"] if path_key == "sofr_iorb_bp" else previous["basis_bp"]
        r_v = recent["sofr_bp"] if path_key == "sofr_iorb_bp" else recent["basis_bp"]
        if p_v is not None and r_v is not None:
            path_20d = [round(p_v, 1), round(r_v, 1)]

    # Non-quarter-end persistent SOFR - EFFR basis
    non_qe = [r for r in series if not _is_quarter_end_window(r["date"]) and r.get("sofr_effr_bp") is not None]
    persistent_basis: dict[str, Any]
    if len(non_qe) >= 10:
        prior_m = round(median([r["sofr_effr_bp"] for r in non_qe[-10:-5]]), 2)
        recent_m = round(median([r["sofr_effr_bp"] for r in non_qe[-5:]]), 2)
        both_pos = prior_m > 0 and recent_m > 0
        if both_pos:
            st = "watch" if (latest_rrp is not None and latest_rrp < 50.0) else "elevated_with_rrp_buffer"
        else:
            st = "normal"
        persistent_basis = {
            "status": st,
            "prior_median_bp": prior_m,
            "recent_median_bp": recent_m,
            "both_positive": both_pos,
            "rrp_b": latest_rrp,
            "rrp_date": rrp_date,
        }
    else:
        persistent_basis = {
            "status": "insufficient",
            "prior_median_bp": None,
            "recent_median_bp": None,
            "both_positive": False,
            "rrp_b": latest_rrp,
            "rrp_date": rrp_date,
        }
    return compare_5d, persistent_basis, path_20d


def _load_local_macro_series(data_dir: Path, series_id: str, end_iso: str) -> dict[str, float]:
    local_file = data_dir / "macro" / f"{series_id}.json"
    if not local_file.is_file():
        return {}
    try:
        doc = json.loads(local_file.read_text(encoding="utf-8"))
        pts_raw = doc.get("points") if isinstance(doc, Mapping) else None
        if not isinstance(pts_raw, list):
            return {}
        out: dict[str, float] = {}
        for p in pts_raw:
            if not isinstance(p, Mapping):
                continue
            d = str(p.get("observation_date") or "")[:10]
            v = _to_float(p.get("value"))
            if len(d) == 10 and d <= end_iso and v is not None:
                out[d] = v
        return dict(sorted(out.items()))
    except (OSError, ValueError, TypeError):
        return {}


def _series_delta_stats(series: Mapping[str, float]) -> dict[str, Any]:
    """Compute latest value + 7d/30d/90d delta & percent change from a {YYYY-MM-DD: value_b} map."""
    if not series:
        return {"value_b": None, "as_of": None, "d7_b": None, "d7_pct": None, "d30_b": None, "d30_pct": None, "d90_b": None, "d90_pct": None}
    days = sorted(series)
    latest_d = days[-1]
    latest_v = series[latest_d]
    latest_dt = date.fromisoformat(latest_d)

    def _ago(n_days: int) -> tuple[float | None, float | None]:
        cutoff = (latest_dt - timedelta(days=n_days)).isoformat()
        cands = [d for d in days if d <= cutoff]
        if not cands:
            return None, None
        prev_v = series[cands[-1]]
        diff = round(latest_v - prev_v, 2)
        pct = round(diff / prev_v * 100.0, 2) if prev_v and abs(prev_v) > 1e-6 else None
        return diff, pct

    d7_b, d7_pct = _ago(7)
    d30_b, d30_pct = _ago(30)
    d90_b, d90_pct = _ago(90)
    return {
        "value_b": round(latest_v, 2),
        "as_of": latest_d,
        "d7_b": d7_b,
        "d7_pct": d7_pct,
        "d30_b": d30_b,
        "d30_pct": d30_pct,
        "d90_b": d90_b,
        "d90_pct": d90_pct,
    }


def _nearest_on_or_before(series: Mapping[str, float], day_iso: str, max_gap_days: int = 3) -> tuple[str | None, float | None]:
    if not series:
        return None, None
    if day_iso in series:
        return day_iso, series[day_iso]
    target_dt = date.fromisoformat(day_iso)
    min_iso = (target_dt - timedelta(days=max_gap_days)).isoformat()
    cands = [d for d in series if min_iso <= d <= day_iso]
    if not cands:
        return None, None
    best = max(cands)
    return best, series[best]


def _compute_reserves_detail(
    *,
    walcl_b: Mapping[str, float],
    reserves_wed_b: Mapping[str, float],
    reserves_avg_b: Mapping[str, float],
    tga_b: Mapping[str, float],
    rrp_b: Mapping[str, float],
    tga_target_b: float | None,
    dts_ledger: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compute Wednesday reserve reconciliation, 4-week rolling avg, combined buffer, and Net Liquidity."""
    # Prefer Wednesday level series if multiple weeks exist, else weekly average WRESBAL
    res_series = reserves_wed_b if len(reserves_wed_b) >= 4 else (reserves_avg_b or reserves_wed_b)
    common_weds = sorted(set(walcl_b) & set(res_series))
    history: list[dict[str, Any]] = []
    for idx in range(1, len(common_weds)):
        cur_d = common_weds[idx]
        pri_d = common_weds[idx - 1]
        if (date.fromisoformat(cur_d) - date.fromisoformat(pri_d)).days != 7:
            continue
        _, cur_tga = _nearest_on_or_before(tga_b, cur_d, max_gap_days=2)
        _, pri_tga = _nearest_on_or_before(tga_b, pri_d, max_gap_days=2)
        _, cur_rrp = _nearest_on_or_before(rrp_b, cur_d, max_gap_days=2)
        _, pri_rrp = _nearest_on_or_before(rrp_b, pri_d, max_gap_days=2)
        c_walcl, p_walcl = walcl_b[cur_d], walcl_b[pri_d]
        c_res, p_res = res_series[cur_d], res_series[pri_d]
        d_walcl = round(c_walcl - p_walcl, 2)
        d_tga = round(-(cur_tga - pri_tga), 2) if (cur_tga is not None and pri_tga is not None) else None
        d_rrp = round(-(cur_rrp - pri_rrp), 2) if (cur_rrp is not None and pri_rrp is not None) else None
        d_res = round(c_res - p_res, 2)
        proxy = round(d_walcl + d_tga + d_rrp, 2) if (d_tga is not None and d_rrp is not None) else None
        residual = round(d_res - proxy, 2) if proxy is not None else None
        opposed = bool(proxy is not None and d_res != 0 and proxy != 0 and (d_res * proxy < 0))
        history.append({
            "date": cur_d,
            "prior_date": pri_d,
            "current": {"walcl": round(c_walcl, 2), "tga": _r(cur_tga, 2), "rrp": _r(cur_rrp, 2), "reserves": round(c_res, 2)},
            "prior": {"walcl": round(p_walcl, 2), "tga": _r(pri_tga, 2), "rrp": _r(pri_rrp, 2), "reserves": round(p_res, 2)},
            "contribution": {
                "walcl": d_walcl,
                "tga": d_tga,
                "rrp": d_rrp,
                "proxy": proxy,
                "residual": residual,
                "reserves": d_res,
            },
            "opposed": opposed,
        })
    history = history[-12:]

    # Weekly moving average (4W vs prior 4W, 13W change)
    avg_src = reserves_avg_b or reserves_wed_b
    avg_days = sorted(avg_src)
    weekly_avg: dict[str, Any] = {
        "as_of": avg_days[-1] if avg_days else None,
        "value_b": round(avg_src[avg_days[-1]], 2) if avg_days else None,
        "wow_b": round(avg_src[avg_days[-1]] - avg_src[avg_days[-2]], 2) if len(avg_days) >= 2 else None,
        "avg4_b": round(sum(avg_src[d] for d in avg_days[-4:]) / 4.0, 2) if len(avg_days) >= 4 else None,
        "prior4_b": round(sum(avg_src[d] for d in avg_days[-8:-4]) / 4.0, 2) if len(avg_days) >= 8 else None,
        "delta4_b": None,
        "delta4_pct": None,
        "delta13_b": round(avg_src[avg_days[-1]] - avg_src[avg_days[-14]], 2) if len(avg_days) >= 14 else None,
    }
    if weekly_avg["avg4_b"] is not None and weekly_avg["prior4_b"] is not None:
        weekly_avg["delta4_b"] = round(weekly_avg["avg4_b"] - weekly_avg["prior4_b"], 2)
        if weekly_avg["prior4_b"] > 0:
            weekly_avg["delta4_pct"] = round(weekly_avg["delta4_b"] / weekly_avg["prior4_b"] * 100.0, 2)

    # Combined buffer (Reserves + ON RRP on same Wednesday)
    combined_buffer: dict[str, Any] = {"as_of": None, "value_b": None, "reserves_b": None, "rrp_b": None, "delta_1w_b": None, "rrp_low": False}
    if history:
        last_h = history[-1]
        c_res = last_h["current"]["reserves"]
        c_rrp = last_h["current"]["rrp"]
        p_res = last_h["prior"]["reserves"]
        p_rrp = last_h["prior"]["rrp"]
        if c_res is not None and c_rrp is not None:
            cur_comb = round(c_res + c_rrp, 2)
            pri_comb = round(p_res + p_rrp, 2) if (p_res is not None and p_rrp is not None) else None
            combined_buffer = {
                "as_of": last_h["date"],
                "value_b": cur_comb,
                "reserves_b": c_res,
                "rrp_b": c_rrp,
                "delta_1w_b": round(cur_comb - pri_comb, 2) if pri_comb is not None else None,
                "rrp_low": c_rrp < 50.0,
            }

    # Net Liquidity (WALCL - TGA - ON RRP): weekly aligned history & latest carry-forward
    net_hist: list[dict[str, Any]] = []
    for d in sorted(walcl_b)[-60:]:
        t_d, t_v = _nearest_on_or_before(tga_b, d, max_gap_days=3)
        r_d, r_v = _nearest_on_or_before(rrp_b, d, max_gap_days=3)
        if t_v is not None and r_v is not None:
            net_hist.append({
                "date": d,
                "value_b": round(walcl_b[d] - t_v - r_v, 2),
                "walcl_date": d,
                "tga_date": t_d,
                "rrp_date": r_d,
            })
    latest_walcl_d = max(walcl_b) if walcl_b else None
    latest_tga_d = max(tga_b) if tga_b else None
    latest_rrp_d = max(rrp_b) if rrp_b else None
    carry_fwd = None
    if latest_walcl_d and latest_tga_d and latest_rrp_d:
        cf_date = max(latest_walcl_d, latest_tga_d, latest_rrp_d)
        lag = (date.fromisoformat(cf_date) - date.fromisoformat(latest_walcl_d)).days
        carry_fwd = {
            "as_of": cf_date,
            "value_b": round(walcl_b[latest_walcl_d] - tga_b[latest_tga_d] - rrp_b[latest_rrp_d], 2),
            "walcl_lag_days": max(0, lag),
            "walcl_date": latest_walcl_d,
            "tga_date": latest_tga_d,
            "rrp_date": latest_rrp_d,
        }

    core_components = [
        {"code": "WALCL", "label_zh": "美联储总资产", "label_en": "Fed Total Assets", **_series_delta_stats(walcl_b)},
        {"code": "WRBWFRBL", "label_zh": "周三银行准备金", "label_en": "Wed Bank Reserves", **_series_delta_stats(reserves_wed_b or reserves_avg_b)},
        {"code": "WRESBAL", "label_zh": "周均准备金参考", "label_en": "Weekly Avg Reserves", **_series_delta_stats(reserves_avg_b or reserves_wed_b)},
        {"code": "TGA_CLOSE", "label_zh": "财政部一般账户 TGA", "label_en": "Treasury General Account", **_series_delta_stats(tga_b)},
        {"code": "ON_RRP", "label_zh": "隔夜逆回购 ON RRP", "label_en": "Overnight RRP", **_series_delta_stats(rrp_b)},
    ]

    latest_tga_v = tga_b[latest_tga_d] if latest_tga_d else None
    target_gap = round(tga_target_b - latest_tga_v, 2) if (tga_target_b is not None and latest_tga_v is not None) else None

    return {
        "history": history,
        "weekly_avg": weekly_avg,
        "combined_buffer": combined_buffer,
        "tga_target_b": _r(tga_target_b, 1),
        "tga_target_gap_b": target_gap,
        "core_components": core_components,
        "net_liquidity": {
            "weekly_aligned": net_hist[-1] if net_hist else None,
            "latest_carry_forward": carry_fwd,
            "history": net_hist,
        },
        "dts_ledger": dts_ledger,
    }


def _compute_overview_4w(
    *,
    compare_5d: Mapping[str, Any] | None,
    persistent_basis: Mapping[str, Any] | None,
    path_20d: Sequence[float],
    reserves_detail: Mapping[str, Any],
    forward_weeks: Sequence[Mapping[str, Any]],
    rules: Sequence[Mapping[str, Any]],
    latest_rrp: float | None,
    rrp_date: str | None,
) -> dict[str, Any]:
    """Synthesize the top '近四周流动性总览' 4-tile assessment matching personal Slopberg."""
    prev_w = (compare_5d or {}).get("previous") or {}
    rec_w = (compare_5d or {}).get("recent") or {}
    sofr_chg = (rec_w["sofr_bp"] - prev_w["sofr_bp"]) if (rec_w.get("sofr_bp") is not None and prev_w.get("sofr_bp") is not None) else None
    effr_chg = (rec_w["effr_bp"] - prev_w["effr_bp"]) if (rec_w.get("effr_bp") is not None and prev_w.get("effr_bp") is not None) else None
    srf_chg = (rec_w["srf_total_b"] - prev_w["srf_total_b"]) if (rec_w.get("srf_total_b") is not None and prev_w.get("srf_total_b") is not None) else None

    w_avg = reserves_detail.get("weekly_avg") or {}
    delta4 = w_avg.get("delta4_b")
    has_alert = any(r.get("status") == "alert" for r in rules)
    basis_watch = (persistent_basis or {}).get("status") == "watch"

    if has_alert or (sofr_chg is not None and effr_chg is not None and delta4 is not None and sofr_chg > 0 and effr_chg > 0 and delta4 < 0):
        reg_zh, reg_en, tone = "承压", "Stressed", "alert"
    elif basis_watch or (sofr_chg is not None and srf_chg is not None and sofr_chg > 0 and srf_chg > 0):
        reg_zh, reg_en, tone = "边际偏紧", "Marginally Tight", "watch"
    elif sofr_chg is None or delta4 is None:
        reg_zh, reg_en, tone = ("观察", "Watch", "watch") if any(r.get("status") == "watch" for r in rules) else ("平稳", "Calm", "calm")
    elif sofr_chg < 0 and (effr_chg is None or effr_chg <= 0) and delta4 > 0:
        reg_zh, reg_en, tone = "宽松", "Easy", "calm"
    else:
        reg_zh, reg_en, tone = "平稳", "Calm", "calm"

    # 4-week Wednesday reserve attribution
    hist = reserves_detail.get("history") or []
    last4 = hist[-4:]
    wow_bars = [{"date": h["date"], "change_b": h["contribution"]["reserves"]} for h in last4]
    cum4_b = _r(sum(h["contribution"]["reserves"] for h in last4), 1) if len(last4) == 4 else None
    totals_4w: dict[str, float | None] = {}
    for k in ("walcl", "tga", "rrp", "residual"):
        vals = [h["contribution"].get(k) for h in last4]
        totals_4w[k] = _r(sum(v for v in vals if v is not None), 1) if (len(last4) == 4 and all(v is not None for v in vals)) else None
    complete_attr = all(v is not None for v in totals_4w.values())
    opposed_4w = any(h.get("opposed") for h in last4) or (
        complete_attr and cum4_b is not None
        and cum4_b * ((totals_4w["walcl"] or 0) + (totals_4w["tga"] or 0) + (totals_4w["rrp"] or 0)) < 0
    )
    driver_key = max(totals_4w, key=lambda k: abs(totals_4w[k] or 0.0)) if complete_attr else None
    if not driver_key:
        drv_zh, drv_en = "四周归因待核", "4W attribution pending"
    else:
        dv = totals_4w[driver_key] or 0.0
        if driver_key == "residual":
            drv_zh = f"其余差额最大 {dv:+.1f}B"
            drv_en = f"Residual largest {dv:+.1f}B"
        elif opposed_4w:
            drv_zh, drv_en = "代理与实测反向", "Proxy vs measured diverged"
        elif driver_key == "walcl":
            drv_zh = f"联储总资产{'增加' if dv > 0 else '减少'} {abs(dv):.1f}B"
            drv_en = f"Fed assets {'+' if dv > 0 else '−'}{abs(dv):.1f}B"
        elif driver_key == "tga":
            drv_zh = f"财政{'释放' if dv > 0 else '回笼'} {abs(dv):.1f}B"
            drv_en = f"TGA {'release' if dv > 0 else 'drain'} {abs(dv):.1f}B"
        else:
            drv_zh = f"ON RRP {'释放' if dv > 0 else '回笼'} {abs(dv):.1f}B"
            drv_en = f"ON RRP {'release' if dv > 0 else 'drain'} {abs(dv):.1f}B"

    # Forward 4W fiscal window
    first4 = list(forward_weeks[:4])
    sum4_b = _r(sum(float(w["base_b"]) for w in first4 if w.get("base_b") is not None), 1) if len(first4) == 4 else None
    sum8_b = _r(float(forward_weeks[-1]["cum_base_b"]), 1) if (len(forward_weeks) == 8 and forward_weeks[-1].get("cum_base_b") is not None) else None
    tight_candidates = [w for w in first4 if (w.get("base_b") or 0) < 0]
    tightest = min(tight_candidates, key=lambda w: float(w["base_b"])) if tight_candidates else None

    dir_zh = "上升" if (delta4 is not None and delta4 > 0) else "下降" if (delta4 is not None and delta4 < 0) else "持平" if delta4 == 0 else "待核"
    dir_en = "rose" if (delta4 is not None and delta4 > 0) else "fell" if (delta4 is not None and delta4 < 0) else "held flat" if delta4 == 0 else "pending"
    if len(path_20d) == 4 and path_20d[0] > path_20d[1] <= path_20d[2] < path_20d[3]:
        fund_zh, fund_en = "先降后升", "dipped then firmed"
    elif len(path_20d) == 4 and path_20d[0] < path_20d[1] >= path_20d[2] > path_20d[3]:
        fund_zh, fund_en = "先升后降", "spiked then eased"
    else:
        fdir_zh = "上升" if (sofr_chg is not None and sofr_chg > 0) else "下降" if (sofr_chg is not None and sofr_chg < 0) else "持平" if sofr_chg == 0 else "待核"
        fdir_en = "firmed" if (sofr_chg is not None and sofr_chg > 0) else "eased" if (sofr_chg is not None and sofr_chg < 0) else "held steady"
        fund_zh, fund_en = f"近五日{fdir_zh}", f"{fdir_en} over 5d"
    buf_zh = "余额待核" if latest_rrp is None else ("可释放的缓冲有限" if latest_rrp < 50.0 else f"余额 ${latest_rrp:.1f}B")
    buf_en = "balance pending" if latest_rrp is None else ("thin cushion (<$50B)" if latest_rrp < 50.0 else f"at ${latest_rrp:.1f}B")
    fisc_zh = (
        f"未来四周财政基准情景{'净释放 ' if sum4_b > 0 else '净回笼 ' if sum4_b < 0 else '收支相抵'}{f'{abs(sum4_b):.1f}B' if sum4_b else ''}"
        if sum4_b is not None else "未来财政现金流待核"
    )
    fisc_en = (
        f"next 4W fiscal base projects {'net release +' if sum4_b > 0 else 'net drain '}{f'{sum4_b:+.1f}B' if sum4_b else 'neutral'}"
        if sum4_b is not None else "4W fiscal outlook pending"
    )

    comb = reserves_detail.get("combined_buffer") or {}
    return {
        "regime_zh": reg_zh,
        "regime_en": reg_en,
        "tone": tone,
        "sentence_zh": f"准备金四周均值{dir_zh}，担保融资利差{fund_zh}，ON RRP {buf_zh}，{fisc_zh}。",
        "sentence_en": f"4W average reserves {dir_en}, secured funding spreads {fund_en}, ON RRP {buf_en}, and {fisc_en}.",
        "review_condition_zh": "若连续两个非季末五日窗口 SOFR−IORB 扩大且 EFFR 同步上移、SRF 连续动用，或周三准备金跌破 $3.0T，则升级流动性警戒。",
        "review_condition_en": "Escalate if SOFR−IORB widens alongside EFFR across two non-quarter-end 5-day windows with active SRF take-up, or Wednesday reserves drop below $3.0T.",
        "funding_tile": {
            "as_of": rec_w.get("end"),
            "tone": tone,
            "path_bp": list(path_20d),
            "path_label_zh": "20 日 · 每 5 日中位" if len(path_20d) == 4 else ("前 5 日 → 近 5 日中位" if len(path_20d) == 2 else "共同日不足"),
            "path_label_en": "20D · 5-day medians" if len(path_20d) == 4 else ("Prior 5D → Recent 5D" if len(path_20d) == 2 else "Insufficient sessions"),
            "effr_prev_bp": prev_w.get("effr_bp"),
            "effr_recent_bp": rec_w.get("effr_bp"),
            "basis_prev_bp": (persistent_basis or {}).get("prior_median_bp"),
            "basis_recent_bp": (persistent_basis or {}).get("recent_median_bp"),
            "srf_prev_b": prev_w.get("srf_total_b"),
            "srf_recent_b": rec_w.get("srf_total_b"),
        },
        "reserves_tile": {
            "as_of": w_avg.get("as_of"),
            "tone": "muted" if delta4 is None else ("watch" if delta4 < 0 else "calm"),
            "avg4_b": w_avg.get("avg4_b"),
            "delta4_b": delta4,
            "delta4_pct": w_avg.get("delta4_pct"),
            "wow_bars": wow_bars,
            "cum4_b": cum4_b,
            "latest_wed_date": last4[-1]["date"] if last4 else None,
            "latest_wed_change_b": last4[-1]["contribution"]["reserves"] if last4 else None,
        },
        "buffer_tile": {
            "span": f"{last4[0]['prior_date'][5:]}–{last4[-1]['date'][5:]}" if last4 else "",
            "tone": "watch" if (opposed_4w or driver_key == "residual" or comb.get("rrp_low")) else ("calm" if driver_key else "muted"),
            "driver_zh": drv_zh,
            "driver_en": drv_en,
            "walcl_4w_b": totals_4w.get("walcl"),
            "tga_4w_b": totals_4w.get("tga"),
            "rrp_4w_b": totals_4w.get("rrp"),
            "residual_4w_b": totals_4w.get("residual"),
            "opposed": opposed_4w,
            "combined_as_of": comb.get("as_of"),
            "combined_b": comb.get("value_b"),
            "rrp_as_of": rrp_date,
            "rrp_b": latest_rrp,
            "note_zh": "逆回购余额低，缓冲有限" if (latest_rrp is not None and latest_rrp < 50.0) else "合并水位取同一周三余额",
            "note_en": "Low ON RRP balance limits shock absorption" if (latest_rrp is not None and latest_rrp < 50.0) else "Combined buffer aligned on common Wednesday",
        },
        "forward_tile": {
            "span": f"{first4[0]['start_date'][5:]}–{first4[-1]['end_date'][5:]}" if len(first4) == 4 else "",
            "tone": "muted" if sum4_b is None else ("watch" if sum4_b < 0 else "calm"),
            "sum4_b": sum4_b,
            "week1_b": first4[0].get("base_b") if first4 else None,
            "tightest_week": tightest.get("week") if tightest else None,
            "tightest_start": tightest.get("start_date") if tightest else None,
            "tightest_b": tightest.get("base_b") if tightest else None,
            "sum8_b": sum8_b,
        },
    }


def _build_8w_forward_weeks(
    today: date,
    settlements: Sequence[Mapping[str, Any]],
    tga_series: Mapping[str, float],
    fomc_dates: set[date],
) -> list[dict[str, Any]]:
    """Deterministic 8-week fiscal & Treasury settlement impact model on bank reserves (+ releases, - drains)."""
    week0_start = today - timedelta(days=today.weekday())
    tax_months = {1, 4, 6, 9}
    matched_net_by_week: dict[int, float] = defaultdict(float)
    unannounced_mat_by_week: dict[int, float] = defaultdict(float)
    unmatched_iss_by_week: dict[int, float] = defaultdict(float)
    matched_cnt_by_week: dict[int, int] = defaultdict(int)
    for row in settlements:
        try:
            d = date.fromisoformat(str(row["date"]))
        except ValueError:
            continue
        idx = (d - week0_start).days // 7
        if 0 <= idx < 8:
            net_s = row.get("net_settlement_b")
            iss_v = float(row.get("gross_issuance_b") or 0.0)
            mat_v = float(row.get("maturities_b") or 0.0)
            if net_s is not None:
                matched_net_by_week[idx] += -float(net_s)
                matched_cnt_by_week[idx] += 1
            elif iss_v > 0:
                unmatched_iss_by_week[idx] += iss_v
            elif mat_v > 0:
                unannounced_mat_by_week[idx] += mat_v

    tga_vals = list(tga_series.values())
    weekly_diffs = [abs(tga_vals[i] - tga_vals[i - 5]) for i in range(5, len(tga_vals))]
    band_half = round(min(65.0, max(22.0, (sum(weekly_diffs) / len(weekly_diffs)) if weekly_diffs else 35.0)), 1)

    weeks: list[dict[str, Any]] = []
    cum_b = cum_t = cum_l = 0.0
    for idx in range(8):
        w_start = week0_start + timedelta(days=idx * 7)
        w_end = w_start + timedelta(days=4)
        days_in_wk = [w_start + timedelta(days=k) for k in range(5)]

        tags_zh: list[str] = []
        tags_en: list[str] = []
        notes_zh: list[str] = []
        notes_en: list[str] = []

        tax_spend = 0.0
        has_tax = any(d.month in tax_months and 13 <= d.day <= 17 for d in days_in_wk)
        has_qend = any((d.month, d.day) in ((3, 31), (6, 30), (9, 30), (12, 31)) or (d.month in (3, 6, 9, 12) and d.day >= 28) for d in days_in_wk)
        has_month_start = any(1 <= d.day <= 4 for d in days_in_wk)
        has_mid_ss = any(10 <= d.day <= 14 or 18 <= d.day <= 24 for d in days_in_wk)
        has_fomc = any(d in fomc_dates for d in days_in_wk)

        if has_tax:
            tax_spend -= 72.0
            tags_zh.append("税期")
            tags_en.append("Tax")
            notes_zh.append("季度预缴/企业税入库窗口（TGA 上升回笼准备金）")
            notes_en.append("Quarterly/corporate tax receipts window (TGA builds, draining reserves)")
        if has_month_start:
            tax_spend += 52.0
            notes_zh.append("月初社保/联邦支出集中拨付（释放准备金）")
            notes_en.append("Start-of-month Social Security & federal disbursements (releases reserves)")
        elif has_mid_ss:
            tax_spend += 14.0
            notes_zh.append("常规社保批次与财政支出")
            notes_en.append("Regular Social Security batch & fiscal outlays")
        if has_qend:
            tax_spend += 18.0
            tags_zh.append("季末")
            tags_en.append("Q-End")
            notes_zh.append("季末/月末财政拨付与结算叠加")
            notes_en.append("Quarter-end/month-end fiscal settlements")
        if has_fomc:
            tags_zh.append("FOMC")
            tags_en.append("FOMC")

        matched_net = matched_net_by_week.get(idx, 0.0)
        matched_cnt = matched_cnt_by_week.get(idx, 0)
        unmatched_iss = unmatched_iss_by_week.get(idx, 0.0)
        unannounced_mat = unannounced_mat_by_week.get(idx, 0.0)
        if matched_cnt > 0 or unmatched_iss > 0 or unannounced_mat > 0:
            debt_net = round(matched_net - unmatched_iss * 0.25 - unannounced_mat * 0.05, 2)
            if matched_cnt > 0:
                notes_zh.append(f"{matched_cnt} 批已公告交割净影响 {matched_net:+.1f}B")
                notes_en.append(f"{matched_cnt} announced settlement(s) net {matched_net:+.1f}B")
            if unannounced_mat > 0:
                notes_zh.append(f"其余 ${unannounced_mat:.1f}B 存量到期按温和净滚动估算")
                notes_en.append(f"${unannounced_mat:.1f}B remaining maturities modeled at modest net rollover")
        else:
            debt_net = -15.0
            notes_zh.append("远期债务净额按常规发债节奏估算")
            notes_en.append("Forward net debt flow estimated from regular auction cadence")

        base = round(tax_spend + debt_net, 2)
        spread = round(band_half * (1.0 + 0.08 * idx), 1)
        tight = round(base - spread, 2)
        loose = round(base + spread, 2)
        cum_b = round(cum_b + base, 2)
        cum_t = round(cum_t + tight, 2)
        cum_l = round(cum_l + loose, 2)

        weeks.append({
            "week": f"W{idx + 1}",
            "tag": " / ".join(tags_zh[:2]),
            "tag_en": " / ".join(tags_en[:2]),
            "start_date": w_start.isoformat(),
            "end_date": w_end.isoformat(),
            "base_b": base,
            "tight_b": tight,
            "loose_b": loose,
            "tax_spend_b": round(tax_spend, 2),
            "debt_net_b": debt_net,
            "cum_base_b": cum_b,
            "cum_tight_b": cum_t,
            "cum_loose_b": cum_l,
            "note": "；".join(notes_zh) if notes_zh else "常规财政与国债结算周",
            "note_en": "; ".join(notes_en) if notes_en else "Regular fiscal & Treasury settlement week",
        })
    return weeks


def _latest_and_delta(series: Mapping[str, float], lookback: int = 1) -> tuple[str | None, float | None, float | None]:
    if not series:
        return None, None, None
    days = sorted(series)
    latest_day = days[-1]
    latest_val = series[latest_day]
    if len(days) > lookback:
        prior_val = series[days[-1 - lookback]]
        return latest_day, round(latest_val, 3), round(latest_val - prior_val, 3)
    return latest_day, round(latest_val, 3), None


def _compute_transmission(data_dir: Path, end_iso: str) -> list[dict[str, Any]]:
    """Build market transmission check rows (DFII10, DGS10, DXY, NFCI) from local macro series."""
    specs = [
        ("DFII10", "10 年实际利率", "10Y Real Yield", True, 5),
        ("DGS10", "10 年名义利率", "10Y Treasury Yield", True, 5),
        ("DXY", "美元指数 DXY", "US Dollar Index (DXY)", False, 5),
        ("NFCI", "芝加哥联储金融条件", "Chicago Fed NFCI", False, 1),
    ]
    rows: list[dict[str, Any]] = []
    for sid, zh, en, is_rate, step in specs:
        series = _load_local_macro_series(data_dir, sid, end_iso)
        if not series:
            continue
        days = sorted(series)
        cur_d = days[-1]
        cur_v = series[cur_d]
        pri_idx = max(0, len(days) - 1 - step)
        pri_d = days[pri_idx] if len(days) > step else None
        pri_v = series[pri_d] if pri_d else None
        diff = round((cur_v - pri_v) * (100.0 if is_rate else 1.0), 2) if pri_v is not None else None
        rows.append({
            "series_id": sid,
            "label_zh": zh,
            "label_en": en,
            "is_rate": is_rate,
            "prior_date": pri_d,
            "prior_value": round(pri_v, 3) if pri_v is not None else None,
            "date": cur_d,
            "value": round(cur_v, 3),
            "delta": diff,
            "delta_unit": "bp" if is_rate else "pt",
        })
    return rows


def sync_liquidity_snapshot(
    data_dir: Path,
    *,
    today: date | None = None,
    timeout: float = 20.0,
    opener: Callable[[Request, float], Any] | None = None,
    fred_client: FredMacroClient | None = None,
) -> dict[str, Any]:
    """Fetch public NY Fed, Fed H.4.1, Treasury Fiscal Data & local macro series and write liquidity.json."""
    now_utc = datetime.now(UTC)
    ref_day = today or now_utc.astimezone(ET).date()
    start_120 = (ref_day - timedelta(days=120)).isoformat()
    end_iso = ref_day.isoformat()
    end_90 = (ref_day + timedelta(days=90)).isoformat()
    warnings: list[str] = []

    sofr_det: dict[str, dict[str, float | None]] = {}
    effr_det: dict[str, dict[str, float | None]] = {}
    tgcr_det: dict[str, dict[str, float | None]] = {}
    bgcr_det: dict[str, dict[str, float | None]] = {}
    rrp_map: dict[str, float] = {}
    srf_map: dict[str, float] = {}
    tga_map: dict[str, float] = {}
    dts_ledger: list[dict[str, Any]] = []
    mspd_stock: dict[str, Any] | None = None
    bills_share_pct: float | None = None
    mspd_date: str | None = None
    auctions_raw: dict[str, Any] | None = None
    mspd_t3_raw: dict[str, Any] | None = None
    soma_summary: dict[str, Any] | None = None
    tsy_ops: dict[str, Any] = {"accepted_30d_b": 0.0, "latest_accepted_b": None, "latest_date": None, "recent_results": []}
    buybacks: dict[str, Any] = {"accepted_30d_b": 0.0, "latest_accepted_b": None, "latest_date": None, "recent_results": []}

    # 1. NY Fed SOFR / EFFR (core) + TGCR / BGCR (market segmentation)
    for label, url, rate_type, target, optional in (
        ("NY Fed SOFR", NYFED_SOFR_URL, "SOFR", sofr_det, False),
        ("NY Fed EFFR", NYFED_EFFR_URL, "EFFR", effr_det, False),
        ("NY Fed TGCR", NYFED_TGCR_URL, "TGCR", tgcr_det, True),
        ("NY Fed BGCR", NYFED_BGCR_URL, "BGCR", bgcr_det, True),
    ):
        try:
            raw = _fetch_json(url, {"startDate": start_120, "endDate": end_iso}, timeout=timeout, opener=opener)
            target.update(parse_nyfed_rate_details(raw, rate_type))
        except (HTTPError, URLError, OSError, ValueError) as exc:
            if not optional or opener is None:
                warnings.append(f"{label} fetch failed: {exc}")

    sofr_map = {d: float(v["rate"]) for d, v in sofr_det.items() if v.get("rate") is not None}
    effr_map = {d: float(v["rate"]) for d, v in effr_det.items() if v.get("rate") is not None}

    try:
        rp_raw = _fetch_json(NYFED_RP_URL, {"startDate": start_120, "endDate": end_iso}, timeout=timeout, opener=opener)
        rrp_map, srf_map = parse_nyfed_rp_ops(rp_raw)
    except (HTTPError, URLError, OSError, ValueError) as exc:
        warnings.append(f"NY Fed RP/SRF fetch failed: {exc}")

    # Optional Policy & Ops feeds (SOMA, NY Fed Treasury Ops, Treasury Buybacks)
    try:
        soma_raw = _fetch_json(NYFED_SOMA_URL, timeout=timeout, opener=opener)
        soma_summary = parse_nyfed_soma(soma_raw, ref_iso=end_iso)
    except (HTTPError, URLError, OSError, ValueError) as exc:
        if opener is None:
            warnings.append(f"NY Fed SOMA fetch failed: {exc}")

    try:
        tsy_ops_raw = _fetch_json(NYFED_TSY_OPS_URL, timeout=timeout, opener=opener)
        tsy_ops = parse_nyfed_tsy_ops(tsy_ops_raw, ref_day=ref_day)
    except (HTTPError, URLError, OSError, ValueError) as exc:
        if opener is None:
            warnings.append(f"NY Fed Treasury Ops fetch failed: {exc}")

    # 2. US Treasury Fiscal Data: DTS TGA + Cash Ledger, Auctions, Buybacks, MSPD Table 1 & Table 3
    try:
        dts_raw = _fetch_json(
            DTS_TGA_URL,
            {"filter": f"record_date:gte:{start_120}", "sort": "-record_date", "page[size]": "1000"},
            timeout=timeout,
            opener=opener,
        )
        tga_map = parse_dts_tga(dts_raw)
        dts_ledger = parse_dts_cash_ledger(dts_raw)
    except (HTTPError, URLError, OSError, ValueError) as exc:
        warnings.append(f"Treasury DTS TGA fetch failed: {exc}")

    upcoming_raw: Any = None
    try:
        upcoming_raw = _fetch_json(TREASURYDIRECT_UPCOMING_URL, timeout=timeout, opener=opener)
    except (HTTPError, URLError, OSError, ValueError) as exc:
        warnings.append(f"TreasuryDirect upcoming fetch failed: {exc}")

    try:
        auctions_raw = _fetch_json(
            AUCTIONS_URL,
            {"filter": f"issue_date:gte:{end_iso},issue_date:lte:{end_90}", "sort": "issue_date", "page[size]": "500"},
            timeout=timeout,
            opener=opener,
        )
    except (HTTPError, URLError, OSError, ValueError) as exc:
        warnings.append(f"Treasury Auctions fetch failed: {exc}")

    try:
        bb_raw = _fetch_json(
            BUYBACKS_URL,
            {"sort": "-operation_date", "page[size]": "30"},
            timeout=timeout,
            opener=opener,
        )
        buybacks = parse_treasury_buybacks(bb_raw, ref_day=ref_day)
    except (HTTPError, URLError, OSError, ValueError) as exc:
        if opener is None:
            warnings.append(f"Treasury Buybacks fetch failed: {exc}")

    try:
        mspd_t1_raw = _fetch_json(
            MSPD_T1_URL,
            {"sort": "-record_date", "page[size]": "100"},
            timeout=timeout,
            opener=opener,
        )
        mspd_stock = parse_mspd_stock_structure(mspd_t1_raw)
        if mspd_stock:
            mspd_date = mspd_stock["as_of"]
            bills_share_pct = mspd_stock["bills_share_pct"]
    except (HTTPError, URLError, OSError, ValueError) as exc:
        warnings.append(f"Treasury MSPD Table 1 fetch failed: {exc}")

    if mspd_date:
        try:
            mspd_t3_raw = _fetch_json(
                MSPD_T3_URL,
                {
                    "filter": f"record_date:eq:{mspd_date},maturity_date:gte:{end_iso},maturity_date:lte:{end_90}",
                    "sort": "maturity_date",
                    "page[size]": "1000",
                },
                timeout=timeout,
                opener=opener,
            )
        except (HTTPError, URLError, OSError, ValueError) as exc:
            warnings.append(f"Treasury MSPD Table 3 fetch failed: {exc}")

    # 3. Direct Official Federal Reserve H.4.1 DDP CSV (65 weeks of Wednesday WRBWFRBL, WRESBAL, WCURCIR, WALCL — zero key!)
    h41_ddp: dict[str, dict[str, float]] = {}
    h41_levels: dict[str, tuple[float | None, float | None]] = {}
    if fred_client is None:
        try:
            t1_raw = _fetch_bytes(FED_H41_T1_CSV_URL, accept="text/csv", timeout=timeout, opener=opener)
            h41_ddp.update(parse_fed_h41_ddp_csv(
                t1_raw,
                {
                    "RESH4R_N.WW": "reserves_wed",
                    "RESH4R_XAW_N.WW": "reserves_avg",
                    "RESTBC_N.WW": "currency",
                },
                end_iso=end_iso,
            ))
        except (HTTPError, URLError, OSError, ValueError) as exc:
            if opener is None:
                warnings.append(f"Fed H.4.1 Table 1 DDP fetch failed: {exc}")
        try:
            t5_raw = _fetch_bytes(FED_H41_T5_CSV_URL, accept="text/csv", timeout=timeout, opener=opener)
            h41_ddp.update(parse_fed_h41_ddp_csv(t5_raw, {"RESPPA_N.WW": "walcl"}, end_iso=end_iso))
        except (HTTPError, URLError, OSError, ValueError) as exc:
            if opener is None:
                warnings.append(f"Fed H.4.1 Table 5 DDP fetch failed: {exc}")
        if not h41_ddp:
            try:
                h41_raw = _fetch_bytes(FED_H41_URL, accept="text/html", timeout=timeout, opener=opener)
                h41_levels = parse_fed_h41_html(h41_raw)
            except (HTTPError, URLError, OSError, ValueError) as exc:
                warnings.append(f"Fed H.4.1 fetch failed: {exc}")

    # Load local macro/*.json for historical WALCL, WRESBAL, WRBWFRBL, WCURCIR, IORB, RRPONTSYD, WTREGEN
    fred_maps: dict[str, dict[str, float]] = {}
    for sid in ("WALCL", "WRBWFRBL", "WRESBAL", "WCURCIR", "IORB", "RRPONTSYD", "WTREGEN"):
        if fred_client is None:
            local_pts = _load_local_macro_series(data_dir, sid, end_iso)
            if local_pts:
                fred_maps[sid] = local_pts
                continue
        fred_key = (os.environ.get("SLOPBERG_FRED_API_KEY") or os.environ.get("FRED_API_KEY") or "").strip()
        if fred_key and fred_client is None and sid not in fred_maps:
            try:
                api_raw = _fetch_json(
                    "https://api.stlouisfed.org/fred/series/observations",
                    {"series_id": sid, "api_key": fred_key, "file_type": "json", "observation_start": start_120},
                    timeout=timeout,
                    opener=opener,
                )
                obs = api_raw.get("observations") if isinstance(api_raw, Mapping) else None
                if isinstance(obs, list):
                    fred_maps[sid] = {
                        str(o["date"])[:10]: float(v)
                        for o in obs
                        if isinstance(o, Mapping) and (v := _to_float(o.get("value"))) is not None
                        and str(o.get("date") or "")[:10] <= end_iso
                    }
                    if fred_maps[sid]:
                        continue
            except (HTTPError, URLError, OSError, ValueError):
                pass
        if fred_client is not None and sid in ("WALCL", "WRBWFRBL", "WCURCIR", "IORB", "RRPONTSYD"):
            try:
                pts = fred_client.fetch_series(sid)
                fred_maps[sid] = {
                    p.observation_date.isoformat(): float(p.value)
                    for p in pts
                    if p.observation_date <= ref_day and math.isfinite(p.value)
                }
            except (HTTPError, URLError, OSError, ValueError, RuntimeError) as exc:
                warnings.append(f"FRED {sid} fetch failed: {exc}")

    if not rrp_map and fred_maps.get("RRPONTSYD"):
        rrp_map = {d: round(v, 3) for d, v in sorted(fred_maps["RRPONTSYD"].items())[-120:]}
    elif fred_maps.get("RRPONTSYD"):
        # Backfill older RRP dates for 90d deltas & Net Liquidity history while keeping NY Fed fresh values on top
        merged_rrp = {d: round(v, 3) for d, v in fred_maps["RRPONTSYD"].items() if d >= (ref_day - timedelta(days=450)).isoformat()}
        merged_rrp.update(rrp_map)
        rrp_map = dict(sorted(merged_rrp.items()))

    # Backfill older weekly TGA history from WTREGEN (millions -> billions) for 60W Net Liquidity without altering recent daily DTS
    tga_hist_map = dict(tga_map)
    if fred_maps.get("WTREGEN"):
        min_dts = min(tga_map) if tga_map else "9999-12-31"
        cutoff_450 = (ref_day - timedelta(days=450)).isoformat()
        for d, v_m in fred_maps["WTREGEN"].items():
            if cutoff_450 <= d < min_dts:
                tga_hist_map[d] = round(v_m / 1000.0, 3)
        tga_hist_map = dict(sorted(tga_hist_map.items()))

    walcl_b = {d: round(v / 1000.0, 2) for d, v in sorted(fred_maps.get("WALCL", {}).items())[-80:]}
    reserves_wed_b = {d: round(v / 1000.0, 2) for d, v in sorted(fred_maps.get("WRBWFRBL", {}).items())[-80:]}
    reserves_avg_b = {d: round(v / 1000.0, 2) for d, v in sorted(fred_maps.get("WRESBAL", {}).items())[-80:]}
    currency_b = {d: round(v, 2) for d, v in sorted(fred_maps.get("WCURCIR", {}).items())[-80:]}
    # Overlay official Fed H.4.1 DDP Wednesday series (exact WRBWFRBL, WRESBAL, WALCL, WCURCIR)
    if h41_ddp.get("walcl"):
        walcl_b.update({d: round(v, 2) for d, v in h41_ddp["walcl"].items()})
        walcl_b = dict(sorted(walcl_b.items())[-80:])
    if h41_ddp.get("reserves_wed"):
        reserves_wed_b.update({d: round(v, 2) for d, v in h41_ddp["reserves_wed"].items()})
        reserves_wed_b = dict(sorted(reserves_wed_b.items())[-80:])
    if h41_ddp.get("reserves_avg"):
        reserves_avg_b.update({d: round(v, 2) for d, v in h41_ddp["reserves_avg"].items()})
        reserves_avg_b = dict(sorted(reserves_avg_b.items())[-80:])
    if h41_ddp.get("currency"):
        currency_b.update({d: round(v, 2) for d, v in h41_ddp["currency"].items()})
        currency_b = dict(sorted(currency_b.items())[-80:])
    iorb_map = fred_maps.get("IORB", {})

    if not sofr_map and not tga_map and not h41_levels and not walcl_b and not reserves_wed_b and not reserves_avg_b:
        raise RuntimeError("Unable to fetch any liquidity data: " + ("; ".join(warnings) or "empty response"))

    # Read optional FOMC dates from local macro_calendar.json to tag FOMC weeks in 8W outlook
    fomc_dates: set[date] = set()
    cal_path = data_dir / "macro_calendar.json"
    if cal_path.is_file():
        try:
            cal_doc = json.loads(cal_path.read_text(encoding="utf-8"))
            for ev in cal_doc.get("events") or ():
                if isinstance(ev, Mapping) and ev.get("family") == "fomc_decision":
                    fomc_dates.add(date.fromisoformat(str(ev["scheduled_date_et"])[:10]))
        except (OSError, ValueError, TypeError):
            pass

    # Enriched Funding Stress series (joint SOFR + EFFR days)
    common_rate_days = sorted(set(sofr_map) & set(effr_map))
    funding_series: list[dict[str, Any]] = []
    for day in common_rate_days[-120:]:
        s_row = sofr_det.get(day) or {}
        e_row = effr_det.get(day) or {}
        s_val = sofr_map[day]
        e_val = effr_map[day]
        _, i_val = _nearest_on_or_before(iorb_map, day, max_gap_days=5)
        spread_bp = round((s_val - e_val) * 100.0, 2)
        s_iorb = round((s_val - i_val) * 100.0, 2) if i_val is not None else None
        e_iorb = round((e_val - i_val) * 100.0, 2) if i_val is not None else None
        s_p99 = s_row.get("p99")
        s_p99_bp = round((s_p99 - i_val) * 100.0, 2) if (s_p99 is not None and i_val is not None) else None
        s_tail_bp = round((s_p99 - s_val) * 100.0, 2) if s_p99 is not None else None
        funding_series.append({
            "date": day,
            "sofr_pct": s_val,
            "effr_pct": e_val,
            "iorb_pct": i_val,
            "sofr_effr_bp": spread_bp,
            "sofr_iorb_bp": s_iorb,
            "effr_iorb_bp": e_iorb,
            "sofr_p99_bp": s_p99_bp,
            "sofr_tail_bp": s_tail_bp,
            "sofr_p1": s_row.get("p1"),
            "sofr_p25": s_row.get("p25"),
            "sofr_p75": s_row.get("p75"),
            "sofr_p99": s_p99,
            "sofr_volume_b": s_row.get("volume_b"),
            "effr_p1": e_row.get("p1"),
            "effr_p25": e_row.get("p25"),
            "effr_p75": e_row.get("p75"),
            "effr_p99": e_row.get("p99"),
            "effr_volume_b": e_row.get("volume_b"),
            "on_rrp_b": rrp_map.get(day),
            "srf_b": srf_map.get(day),
            "tga_b": tga_map.get(day),
        })

    sofr_date, latest_sofr, _ = _latest_and_delta(sofr_map)
    effr_date, latest_effr, _ = _latest_and_delta(effr_map)
    _, latest_iorb, _ = _latest_and_delta(iorb_map)
    srf_date, latest_srf, _ = _latest_and_delta(srf_map)
    rrp_date, latest_rrp, rrp_wow = _latest_and_delta(rrp_map, lookback=5)
    tga_date, latest_tga, tga_wow = _latest_and_delta(tga_map, lookback=5)
    _, latest_walcl, walcl_wow = _latest_and_delta(walcl_b, lookback=1)
    _, latest_reserves, reserves_wow = _latest_and_delta(reserves_wed_b or reserves_avg_b, lookback=1)
    _, latest_curr, curr_wow = _latest_and_delta(currency_b, lookback=1)
    if "walcl" in h41_levels:
        latest_walcl, walcl_wow = h41_levels["walcl"]
    if "reserves" in h41_levels:
        latest_reserves, reserves_wow = h41_levels["reserves"]
    if "currency" in h41_levels:
        latest_curr, curr_wow = h41_levels["currency"]

    # Policy target bounds from EFFR feed
    latest_effr_det = effr_det.get(effr_date or "") or {}
    target_low_pct = latest_effr_det.get("target_low")
    target_high_pct = latest_effr_det.get("target_high")

    # SRF 7d & 30d totals (strictly within trailing 7/30 calendar days; active reflects latest session)
    srf_cut_7 = (ref_day - timedelta(days=7)).isoformat()
    srf_cut_30 = (ref_day - timedelta(days=30)).isoformat()
    srf_7d_b = round(sum(v for d, v in srf_map.items() if d > srf_cut_7), 3) if srf_map else None
    srf_30d_b = round(sum(v for d, v in srf_map.items() if d > srf_cut_30), 3) if srf_map else None

    latest_sofr_effr_bp = (
        funding_series[-1]["sofr_effr_bp"]
        if funding_series
        else (round((latest_sofr - latest_effr) * 100.0, 2) if (latest_sofr is not None and latest_effr is not None) else None)
    )
    sofr_iorb_bp = (
        round((latest_sofr - latest_iorb) * 100.0, 2)
        if (latest_sofr is not None and latest_iorb is not None)
        else None
    )
    effr_iorb_bp = (
        round((latest_effr - latest_iorb) * 100.0, 2)
        if (latest_effr is not None and latest_iorb is not None)
        else None
    )
    latest_pt = funding_series[-1] if funding_series else {}
    compare_5d, persistent_basis, path_20d = _compute_funding_analytics(
        funding_series, latest_rrp=latest_rrp, rrp_date=rrp_date
    )

    # Repo Market Segmentation (TGCR / BGCR / SOFR)
    seg_days = sorted(set(tgcr_det) & set(bgcr_det) & set(sofr_det))
    segments_block: dict[str, Any] | None = None
    if seg_days:
        seg_hist: list[dict[str, Any]] = []
        for d in seg_days[-15:]:
            t_r, b_r, s_r = tgcr_det[d], bgcr_det[d], sofr_det[d]
            _, i_v = _nearest_on_or_before(iorb_map, d, max_gap_days=5)
            seg_hist.append({
                "date": d,
                "tgcr_pct": t_r["rate"],
                "tgcr_p99": t_r["p99"],
                "tgcr_volume_b": t_r["volume_b"],
                "bgcr_pct": b_r["rate"],
                "bgcr_p99": b_r["p99"],
                "bgcr_volume_b": b_r["volume_b"],
                "sofr_pct": s_r["rate"],
                "sofr_p99": s_r["p99"],
                "sofr_volume_b": s_r["volume_b"],
                "sofr_bgcr_bp": round((s_r["rate"] - b_r["rate"]) * 100.0, 2) if (s_r["rate"] is not None and b_r["rate"] is not None) else None,
                "bgcr_tgcr_bp": round((b_r["rate"] - t_r["rate"]) * 100.0, 2) if (b_r["rate"] is not None and t_r["rate"] is not None) else None,
                "tgcr_iorb_bp": round((t_r["rate"] - i_v) * 100.0, 2) if (t_r["rate"] is not None and i_v is not None) else None,
            })
        segments_block = {"latest": seg_hist[-1], "history": seg_hist}

    transmission_rows = _compute_transmission(data_dir, end_iso)

    # Treasury settlements & 8-week fiscal forward model
    settlements = parse_treasury_settlements(
        auctions_raw,
        mspd_t3_raw,
        start_day=ref_day,
        end_day=ref_day + timedelta(days=90),
        upcoming_payload=upcoming_raw,
    )
    forward_weeks = _build_8w_forward_weeks(ref_day, settlements, tga_map, fomc_dates)

    # Balance Sheet Identity table (5 core rows)
    balance_sheet = [
        {"item_zh": "联储总资产 (WALCL)", "item_en": "Fed Total Assets (WALCL)", "level_b": latest_walcl, "wow_b": walcl_wow, "role": "supply"},
        {"item_zh": "财政部一般账户 (TGA)", "item_en": "Treasury General Account (TGA)", "level_b": latest_tga, "wow_b": tga_wow, "role": "drain"},
        {"item_zh": "隔夜逆回购 (ON RRP)", "item_en": "Overnight RRP", "level_b": latest_rrp, "wow_b": rrp_wow, "role": "buffer"},
        {"item_zh": "流通中货币 (WCURCIR)", "item_en": "Currency in Circulation", "level_b": latest_curr, "wow_b": curr_wow, "role": "drain"},
        {"item_zh": "存款机构准备金余额 (WRBWFRBL)", "item_en": "Bank Reserve Balances", "level_b": latest_reserves, "wow_b": reserves_wow, "role": "measured"},
    ]

    tga_anchor = latest_tga if latest_tga is not None else 750.0
    reserves_detail = _compute_reserves_detail(
        walcl_b=walcl_b,
        reserves_wed_b=reserves_wed_b,
        reserves_avg_b=reserves_avg_b,
        tga_b=tga_hist_map,
        rrp_b=rrp_map,
        tga_target_b=tga_anchor,
        dts_ledger=dts_ledger,
    )

    # Deterministic Liquidity Rules (7 rules matching personal & open-source anomaly engine)
    rules: list[dict[str, Any]] = []
    if sofr_iorb_bp is not None:
        st = "alert" if sofr_iorb_bp >= 15 else "watch" if sofr_iorb_bp >= 5 else "normal"
        rules.append({
            "code": "SOFR_IORB_SPREAD",
            "status": st,
            "target_tab": "funding",
            "label_zh": "SOFR − IORB 融资利差",
            "label_en": "SOFR minus IORB Spread",
            "value": f"{sofr_iorb_bp:+.1f} bp",
            "detail_zh": "警戒线 ≥15bp，观察线 ≥5bp；走阔说明抵押品融资边际偏紧。",
            "detail_en": "Alert ≥15bp, Watch ≥5bp; widening indicates firmer secured funding pressure.",
            "threshold_zh": "警戒 ≥ +15 bp · 观察 ≥ +5 bp",
            "threshold_en": "Alert ≥ +15 bp · Watch ≥ +5 bp",
        })
    if latest_sofr_effr_bp is not None:
        st = "alert" if latest_sofr_effr_bp >= 12 else "watch" if latest_sofr_effr_bp >= 2 else "normal"
        rules.append({
            "code": "SOFR_EFFR_SPREAD",
            "status": st,
            "target_tab": "funding",
            "label_zh": "SOFR − EFFR 回购利差",
            "label_en": "SOFR minus EFFR Spread",
            "value": f"{latest_sofr_effr_bp:+.1f} bp",
            "detail_zh": "正值扩大表明回购市场利率相对联邦基金利率偏高。",
            "detail_en": "Sustained positive spread signals elevated repo funding relative to fed funds.",
            "threshold_zh": "警戒 ≥ +12 bp · 观察 ≥ +2 bp",
            "threshold_en": "Alert ≥ +12 bp · Watch ≥ +2 bp",
        })
    if latest_srf is not None:
        st = "alert" if latest_srf >= 15 else "watch" if latest_srf >= 5 else "normal"
        rules.append({
            "code": "STANDING_REPO_USAGE",
            "status": st,
            "target_tab": "funding",
            "label_zh": "常备回购便利 (SRF) 动用规模",
            "label_en": "Standing Repo Facility (SRF) Take-Up",
            "value": f"${latest_srf:.2f}B",
            "detail_zh": f"单日 ≥$15B 警戒、≥$5B 观察；近 7 日合计 ${srf_7d_b or 0.0:.2f}B。",
            "detail_en": f"Alert ≥$15B, Watch ≥$5B; 7-day cumulative ${srf_7d_b or 0.0:.2f}B.",
            "threshold_zh": "警戒 ≥ $15B · 观察 ≥ $5B",
            "threshold_en": "Alert ≥ $15B · Watch ≥ $5B",
        })
    if latest_rrp is not None:
        st = "watch" if latest_rrp < 50.0 else "normal"
        rules.append({
            "code": "ON_RRP_LOW",
            "status": st,
            "target_tab": "balance",
            "label_zh": "ON RRP 隔夜逆回购缓冲垫",
            "label_en": "ON RRP Liquidity Buffer",
            "value": f"${latest_rrp:.1f}B",
            "detail_zh": "低于 $50B 后，税期与发债净回笼将更直接消耗银行准备金。",
            "detail_en": "Below $50B, tax drains and net Treasury issuance transmit directly into bank reserves.",
            "threshold_zh": "观察 < $50B（缓冲偏薄）",
            "threshold_en": "Watch < $50B (thin shock absorber)",
        })
    if latest_reserves is not None:
        st = "alert" if latest_reserves < 2800 else "watch" if (latest_reserves < 3000 or (reserves_wow is not None and reserves_wow <= -120)) else "normal"
        rules.append({
            "code": "RESERVES_ADEQUACY",
            "status": st,
            "target_tab": "balance",
            "label_zh": "银行准备金总量安全垫",
            "label_en": "Bank Reserve Adequacy Cushion",
            "value": f"${latest_reserves / 1000.0:.2f}T",
            "detail_zh": f"周变动 {f'{reserves_wow:+.1f}B' if reserves_wow is not None else '—'}；关注是否跌破 $3.0T 充裕心理线。",
            "detail_en": f"WoW {f'{reserves_wow:+.1f}B' if reserves_wow is not None else '—'}; monitor $3.0T ample-reserves threshold.",
            "threshold_zh": "警戒 < $2.8T · 观察 < $3.0T 或周降 ≥ $120B",
            "threshold_en": "Alert < $2.8T · Watch < $3.0T or WoW ≤ -$120B",
        })
    if latest_tga is not None:
        st = "alert" if (tga_wow is not None and tga_wow >= 200) else "watch" if (tga_wow is not None and tga_wow >= 100) else "normal"
        rules.append({
            "code": "TGA_SWING",
            "status": st,
            "target_tab": "balance",
            "label_zh": "财政部 TGA 现金账户变动",
            "label_en": "Treasury TGA Cash Balance Swing",
            "value": f"${latest_tga:.1f}B",
            "detail_zh": f"近 5 个交易日变动 {f'{tga_wow:+.1f}B' if tga_wow is not None else '—'}；TGA 上行对应从市场回笼流动性。",
            "detail_en": f"5-session change {f'{tga_wow:+.1f}B' if tga_wow is not None else '—'}; rising TGA drains market reserves.",
            "threshold_zh": "警戒 5 日升 ≥ +$200B · 观察 ≥ +$100B",
            "threshold_en": "Alert 5d ≥ +$200B · Watch ≥ +$100B",
        })
    if bills_share_pct is not None:
        st = "watch" if (bills_share_pct > 20.0 or bills_share_pct < 15.0) else "normal"
        rules.append({
            "code": "BILLS_SHARE_TBAC_BAND",
            "status": st,
            "target_tab": "policy",
            "label_zh": "国库券占可流通国债比重 (TBAC)",
            "label_en": "T-Bills Share of Marketable Debt (TBAC)",
            "value": f"{bills_share_pct:.1f}%",
            "detail_zh": "TBAC 常规参考区间为 15%–20%；高于区间意味着短期滚续密度偏高。",
            "detail_en": "TBAC reference band is 15%–20%; above band implies heavier short-term bill rollover.",
            "threshold_zh": "TBAC 建议区间 15%–20%",
            "threshold_en": "TBAC reference band 15%–20%",
        })

    statuses = [r["status"] for r in rules]
    if "alert" in statuses:
        regime, reg_zh, reg_en = "alert", "预警 · 资金面承压", "Alert · Funding Stress"
    elif "watch" in statuses:
        regime, reg_zh, reg_en = "watch", "观察 · 缓冲偏薄 / 利差走阔", "Watch · Thin Buffer / Firmer Spreads"
    else:
        regime, reg_zh, reg_en = "normal", "正常 · 流动性充裕", "Normal · Ample Liquidity"

    triggered = [r for r in rules if r["status"] in ("alert", "watch")]
    if triggered:
        headline_zh = "；".join(f"{r['label_zh']} {r['value']}" for r in triggered[:2])
        headline_en = "; ".join(f"{r['label_en']} {r['value']}" for r in triggered[:2])
    else:
        headline_zh = "主要货币市场利差与银行准备金处于正常充裕区间。"
        headline_en = "Money-market spreads and bank reserves sit comfortably in ample territory."

    overview_4w = _compute_overview_4w(
        compare_5d=compare_5d,
        persistent_basis=persistent_basis,
        path_20d=path_20d,
        reserves_detail=reserves_detail,
        forward_weeks=forward_weeks,
        rules=rules,
        latest_rrp=latest_rrp,
        rrp_date=rrp_date,
    )

    anchors = {
        "as_of": ref_day.isoformat(),
        "tga_start_b": tga_anchor,
        "targets": [
            {"label": "财政部基准现金目标", "label_en": "Baseline TGA Target", "value_b": round(tga_anchor, 1)},
            {"label": "偏紧（税期高位）情景", "label_en": "Tight (Tax Peak) TGA", "value_b": round(tga_anchor + 100.0, 1)},
            {"label": "偏松（财政支出回落）情景", "label_en": "Loose (Fiscal Drawdown) TGA", "value_b": max(300.0, round(tga_anchor - 100.0, 1))},
        ],
    }

    policy_block = {
        "implementation": {
            "as_of": effr_date or sofr_date or ref_day.isoformat(),
            "target_low_pct": target_low_pct,
            "target_high_pct": target_high_pct,
            "iorb_pct": latest_iorb,
            "sofr_pct": latest_sofr,
            "effr_pct": latest_effr,
            "on_rrp_b": latest_rrp,
            "source_url": "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
        },
        "soma": soma_summary,
        "fed_treasury_ops": tsy_ops,
        "stock_structure": mspd_stock,
        "buybacks": buybacks,
    }

    announced_issue_dates = [r["date"] for r in settlements if r.get("gross_issuance_b") is not None]
    known_day = min(now_utc.date(), ref_day)
    known_stamp = now_utc.isoformat().replace("+00:00", "Z") if now_utc.date() <= ref_day else f"{known_day.isoformat()}T21:00:00Z"

    coverage_block = {
        "stats": {
            "common_rate_days": len(funding_series),
            "latest_rate_date": funding_series[-1]["date"] if funding_series else None,
            "reconciled_weeks": len(reserves_detail["history"]),
            "latest_wed_date": reserves_detail["history"][-1]["date"] if reserves_detail["history"] else None,
            "tga_date": tga_date,
            "rrp_date": rrp_date,
            "soma_date": soma_summary["as_of"] if soma_summary else None,
            "mspd_date": mspd_date,
            "settlement_rows": len(settlements),
            "last_announced_issue_date": max(announced_issue_dates) if announced_issue_dates else None,
            "as_of": ref_day.isoformat(),
            "known_at": known_stamp,
        },
        "feeds": [
            {"id": "nyfed_sofr", "name_zh": "纽约联储 SOFR 成交分布", "name_en": "NY Fed SOFR Distribution", "status": "ok" if sofr_det else "missing", "count": len(sofr_det), "latest_date": sofr_date, "url": "https://markets.newyorkfed.org/markets/reference-rates/sofr"},
            {"id": "nyfed_effr", "name_zh": "纽约联储 EFFR 与目标区间", "name_en": "NY Fed EFFR & Policy Target", "status": "ok" if effr_det else "missing", "count": len(effr_det), "latest_date": effr_date, "url": "https://markets.newyorkfed.org/markets/reference-rates/effr"},
            {"id": "nyfed_seg", "name_zh": "纽约联储回购分层 (TGCR/BGCR)", "name_en": "NY Fed Repo Segments (TGCR/BGCR)", "status": "ok" if segments_block else "missing", "count": len(segments_block["history"]) if segments_block else 0, "latest_date": segments_block["latest"]["date"] if segments_block else None, "url": "https://markets.newyorkfed.org/markets/reference-rates/tgcr"},
            {"id": "nyfed_rp", "name_zh": "纽约联储 ON RRP 与常备回购 SRF", "name_en": "NY Fed ON RRP & SRF Operations", "status": "ok" if (rrp_map or srf_map) else "missing", "count": len(rrp_map), "latest_date": rrp_date or srf_date, "url": "https://markets.newyorkfed.org/markets/domestic-market-operations/monetary-policy-implementation/repo-reverse-repo-agreements"},
            {"id": "nyfed_soma", "name_zh": "纽约联储 SOMA 证券持仓", "name_en": "NY Fed SOMA Holdings", "status": "ok" if soma_summary else "missing", "count": 4 if soma_summary else 0, "latest_date": soma_summary["as_of"] if soma_summary else None, "url": "https://www.newyorkfed.org/markets/soma-holdings"},
            {"id": "nyfed_tsy_ops", "name_zh": "纽约联储国债直接操作", "name_en": "NY Fed Outright Treasury Ops", "status": "ok" if tsy_ops["recent_results"] else "missing", "count": len(tsy_ops["recent_results"]), "latest_date": tsy_ops["latest_date"], "url": "https://www.newyorkfed.org/markets/domestic-market-operations/monetary-policy-implementation/treasury-securities"},
            {"id": "fed_h41", "name_zh": "美联储 H.4.1 周度资产负债表", "name_en": "Federal Reserve H.4.1 Balance Sheet", "status": "ok" if (h41_levels or walcl_b) else "missing", "count": len(walcl_b) or len(h41_levels), "latest_date": max(walcl_b) if walcl_b else ref_day.isoformat(), "url": FED_H41_URL},
            {"id": "dts_tga", "name_zh": "美国财政部 DTS 现金日账 (TGA)", "name_en": "US Treasury DTS Cash Ledger (TGA)", "status": "ok" if tga_map else "missing", "count": len(dts_ledger) or len(tga_map), "latest_date": tga_date, "url": "https://fiscaldata.treasury.gov/datasets/daily-treasury-statement/operating-cash-balance"},
            {"id": "mspd_stock", "name_zh": "美国财政部 MSPD 存量与到期", "name_en": "US Treasury MSPD Stock & Maturities", "status": "ok" if mspd_stock else "missing", "count": len(mspd_stock["components"]) if mspd_stock else 0, "latest_date": mspd_date, "url": "https://fiscaldata.treasury.gov/datasets/monthly-statement-public-debt/summary-of-treasury-securities-outstanding"},
            {"id": "tsy_buybacks", "name_zh": "美国财政部国债买回 (Buybacks)", "name_en": "US Treasury Buybacks", "status": "ok" if buybacks["recent_results"] else "missing", "count": len(buybacks["recent_results"]), "latest_date": buybacks["latest_date"], "url": "https://fiscaldata.treasury.gov/datasets/treasury-securities-buybacks/treasury-securities-buybacks-operations"},
            {"id": "td_auctions", "name_zh": "TreasuryDirect 近期与即将招标", "name_en": "TreasuryDirect Upcoming & Auctions", "status": "ok" if settlements else "missing", "count": len(settlements), "latest_date": max(announced_issue_dates) if announced_issue_dates else None, "url": "https://www.treasurydirect.gov/auctions/upcoming/"},
        ],
    }

    payload: dict[str, Any] = {
        "schema_version": 2,
        "as_of": ref_day.isoformat(),
        "known_at": known_stamp,
        "summary": {
            "regime": regime,
            "regime_label_zh": reg_zh,
            "regime_label_en": reg_en,
            "headline_zh": headline_zh,
            "headline_en": headline_en,
            "tga_b": latest_tga,
            "on_rrp_b": latest_rrp,
            "reserves_b": latest_reserves,
            "sofr_effr_bp": latest_sofr_effr_bp,
        },
        "overview_4w": overview_4w,
        "forward_weeks": forward_weeks,
        "funding": {
            "sofr_pct": latest_sofr,
            "effr_pct": latest_effr,
            "iorb_pct": latest_iorb,
            "sofr_effr_bp": latest_sofr_effr_bp,
            "sofr_iorb_bp": sofr_iorb_bp,
            "effr_iorb_bp": effr_iorb_bp,
            "sofr_p99_bp": latest_pt.get("sofr_p99_bp"),
            "sofr_tail_bp": latest_pt.get("sofr_tail_bp"),
            "srf_usage_b": latest_srf,
            "srf_7d_b": srf_7d_b,
            "srf_30d_b": srf_30d_b,
            "srf_active": bool((latest_srf or 0.0) > 0),
            "target_low_pct": target_low_pct,
            "target_high_pct": target_high_pct,
            "compare_5d": compare_5d,
            "persistent_basis": persistent_basis,
            "segments": segments_block,
            "transmission": transmission_rows,
            "series": funding_series,
        },
        "settlements": settlements,
        "anchors": anchors,
        "balance_sheet": balance_sheet,
        "reserves_detail": reserves_detail,
        "policy": policy_block,
        "rules": rules,
        "coverage": coverage_block,
        "warnings": warnings,
    }

    data_dir.mkdir(parents=True, exist_ok=True)
    target = data_dir / "liquidity.json"
    tmp = data_dir / ".liquidity.json.tmp"
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    tmp.replace(target)
    return {
        "path": str(target),
        "as_of": ref_day.isoformat(),
        "regime": regime,
        "rules_count": len(rules),
        "settlements_count": len(settlements),
        "funding_days": len(funding_series),
        "warnings": warnings,
    }
