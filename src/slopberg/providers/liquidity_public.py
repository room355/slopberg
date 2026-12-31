"""Zero-dependency official US liquidity monitor collector & forward reserve model.

Fetches strictly public, key-less US government and central-bank endpoints:
- NY Fed Markets API (`markets.newyorkfed.org`): SOFR, EFFR, ON RRP, Standing Repo (SRF)
- US Treasury Fiscal Data API (`api.fiscaldata.treasury.gov`):
  - Daily Treasury Statement (TGA closing cash balance)
  - Treasury Auctions (announced upcoming bill/note/bond/TIPS settlements)
  - MSPD Table 1 & Table 3 (marketable debt bills share + upcoming maturities)
- FRED Public CSV (`fred.stlouisfed.org`): WALCL, WRBWFRBL, IORB, WCURCIR, RRPONTSYD

Computes and writes `<data_dir>/liquidity.json` matching Slopberg's 5-tab Liquidity Monitor schema.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
import json
import math
import os
from pathlib import Path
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
NYFED_RP_URL = "https://markets.newyorkfed.org/api/rp/results/search.json"
FED_H41_URL = "https://www.federalreserve.gov/releases/h41/current/h41.htm"
DTS_TGA_URL = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/dts/operating_cash_balance"
TREASURYDIRECT_UPCOMING_URL = "https://www.treasurydirect.gov/TA_WS/securities/upcoming?format=json"
AUCTIONS_URL = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/od/auctions_query"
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


def parse_fed_h41_html(raw: bytes) -> dict[str, tuple[float | None, float | None]]:
    """Extract Wednesday levels & WoW deltas (in billions USD) from official Fed H.4.1 HTML Table 1."""
    parser = _H41TableParser()
    parser.feed(raw.decode("utf-8-sig", errors="replace"))
    parser.close()
    # Table 1 columns: [Label, Averages of daily figures, Change from prior week, Change from prior year, Wednesday level]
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
    """Extract {YYYY-MM-DD: percent_rate} from NY Fed SOFR/EFFR response."""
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
        # NY Fed API reports totalAmtAccepted in USD dollars -> convert to billions
        billions = accepted / 1e9
        if op_type == "Reverse Repo":
            rrp[day] += billions
        else:
            srf[day] += billions
    return (
        {d: round(v, 3) for d, v in sorted(rrp.items())},
        {d: round(v, 3) for d, v in sorted(srf.items())},
    )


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
            # DTS reports amounts in millions USD -> convert to billions
            out[day] = round(val_m / 1000.0, 3)
    return dict(sorted(out.items()))


def parse_mspd_bills_share(payload: Mapping[str, Any]) -> tuple[str | None, float | None]:
    """Extract (record_date, bills_share_pct) from MSPD Table 1 (supports real security_class_desc & fallback)."""
    rows = payload.get("data")
    if not isinstance(rows, list) or not rows:
        return None, None
    latest_date = max((str(r.get("record_date") or "")[:10] for r in rows if isinstance(r, Mapping)), default="")
    if len(latest_date) != 10:
        return None, None
    bills = total = None
    marketable_sum = 0.0
    for row in rows:
        if not isinstance(row, Mapping) or str(row.get("record_date") or "")[:10] != latest_date:
            continue
        cls_desc = str(row.get("security_class_desc") or "").strip().lower()
        typ_desc = str(row.get("security_type_desc") or "").strip().lower()
        amt = _to_float(row.get("total_mil_amt")) or _to_float(row.get("debt_held_public_mil_amt"))
        if amt is None:
            continue
        if cls_desc == "bills" or typ_desc == "bills":
            bills = amt
        if "total marketable" in cls_desc or "total marketable" in typ_desc:
            total = amt
        elif typ_desc == "marketable" and cls_desc and "total" not in cls_desc:
            marketable_sum += amt
    denom = total if (total and total > 0) else (marketable_sum if marketable_sum > 0 else None)
    if bills is not None and denom:
        return latest_date, round(bills / denom * 100.0, 2)
    return latest_date, None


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

    # 1. TreasuryDirect announced upcoming securities (live bill/note/bond/TIPS schedules)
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

    # 2. Fiscal Data auctions_query (supplements/backfills accepted amounts without double-counting CUSIPs)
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

    # 3. MSPD Table 3 marketable maturities (real API uses security_class1_desc & outstanding_amt in millions)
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

    # Roll up per (date, security_type)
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


def _build_8w_forward_weeks(
    today: date,
    settlements: Sequence[Mapping[str, Any]],
    tga_series: Mapping[str, float],
    fomc_dates: set[date],
) -> list[dict[str, Any]]:
    """Deterministic 8-week fiscal & Treasury settlement impact model on bank reserves (+ releases, - drains)."""
    # Start Monday of current settlement week
    week0_start = today - timedelta(days=today.weekday())

    # Estimate baseline weekly fiscal seasonality from historical TGA changes where available
    # Plus known US federal disbursement / tax dates:
    # - Mid-month tax dates: Jan 15, Apr 15, Jun 15, Sep 15 (corporate/estimated tax drain)
    # - Month-end / 1st-3rd of month: Social Security / Medicare / federal payroll release
    # - Quarter-end: Mar 31, Jun 30, Sep 30, Dec 31
    tax_months = {1, 4, 6, 9}
    # Separate fully-matched settlement days (known issuance & maturity) from unannounced rollover maturities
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
                # Bank-reserve perspective: net_settlement = issuance - maturities, so reserve impact = -net_settlement
                matched_net_by_week[idx] += -float(net_s)
                matched_cnt_by_week[idx] += 1
            elif iss_v > 0:
                unmatched_iss_by_week[idx] += iss_v
            elif mat_v > 0:
                unannounced_mat_by_week[idx] += mat_v

    # Historical average weekly volatility for tight/loose scenario bands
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

        # 1. Fiscal tax/spend leg (bank-reserve perspective: + = Treasury spends / TGA falls; - = tax inflow / TGA rises)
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

        # 2. Treasury debt settlement leg (bank-reserve perspective: + releases reserves, - drains reserves)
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


def sync_liquidity_snapshot(
    data_dir: Path,
    *,
    today: date | None = None,
    timeout: float = 20.0,
    opener: Callable[[Request, float], Any] | None = None,
    fred_client: FredMacroClient | None = None,
) -> dict[str, Any]:
    """Fetch public NY Fed, Treasury Fiscal Data & FRED liquidity datasets and write liquidity.json."""
    now_utc = datetime.now(UTC)
    ref_day = today or now_utc.astimezone(ET).date()
    start_120 = (ref_day - timedelta(days=120)).isoformat()
    end_iso = ref_day.isoformat()
    end_90 = (ref_day + timedelta(days=90)).isoformat()
    warnings: list[str] = []

    sofr_map: dict[str, float] = {}
    effr_map: dict[str, float] = {}
    rrp_map: dict[str, float] = {}
    srf_map: dict[str, float] = {}
    tga_map: dict[str, float] = {}
    bills_share_pct: float | None = None
    mspd_date: str | None = None
    auctions_raw: dict[str, Any] | None = None
    mspd_t3_raw: dict[str, Any] | None = None

    # 1. NY Fed SOFR / EFFR / ON RRP & SRF
    for label, url, rate_type, target in (
        ("NY Fed SOFR", NYFED_SOFR_URL, "SOFR", sofr_map),
        ("NY Fed EFFR", NYFED_EFFR_URL, "EFFR", effr_map),
    ):
        try:
            raw = _fetch_json(url, {"startDate": start_120, "endDate": end_iso}, timeout=timeout, opener=opener)
            target.update(parse_nyfed_ref_rates(raw, rate_type))
        except (HTTPError, URLError, OSError, ValueError) as exc:
            warnings.append(f"{label} fetch failed: {exc}")

    try:
        rp_raw = _fetch_json(NYFED_RP_URL, {"startDate": start_120, "endDate": end_iso}, timeout=timeout, opener=opener)
        rrp_map, srf_map = parse_nyfed_rp_ops(rp_raw)
    except (HTTPError, URLError, OSError, ValueError) as exc:
        warnings.append(f"NY Fed RP/SRF fetch failed: {exc}")

    # 2. US Treasury Fiscal Data: DTS TGA, Auctions, MSPD Table 1 & Table 3
    try:
        dts_raw = _fetch_json(
            DTS_TGA_URL,
            {"filter": f"record_date:gte:{start_120}", "sort": "-record_date", "page[size]": "1000"},
            timeout=timeout,
            opener=opener,
        )
        tga_map = parse_dts_tga(dts_raw)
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
        mspd_t1_raw = _fetch_json(
            MSPD_T1_URL,
            {"sort": "-record_date", "page[size]": "100"},
            timeout=timeout,
            opener=opener,
        )
        mspd_date, bills_share_pct = parse_mspd_bills_share(mspd_t1_raw)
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

    # 3. Direct Official Federal Reserve H.4.1 HTML (fast, zero key, no FRED CSV timeout!)
    h41_levels: dict[str, tuple[float | None, float | None]] = {}
    if fred_client is None:
        try:
            h41_raw = _fetch_bytes(FED_H41_URL, accept="text/html", timeout=timeout, opener=opener)
            h41_levels = parse_fed_h41_html(h41_raw)
        except (HTTPError, URLError, OSError, ValueError) as exc:
            warnings.append(f"Fed H.4.1 fetch failed: {exc}")

    # Fallback / supplement via local macro/<SID>.json or FRED client (for IORB or injected test client)
    fred_maps: dict[str, dict[str, float]] = {}
    needed_fred = [
        sid for sid, h41_key in (("WALCL", "walcl"), ("WRBWFRBL", "reserves"), ("WCURCIR", "currency"))
        if h41_key not in h41_levels
    ] + ["IORB"]
    if not rrp_map:
        needed_fred.append("RRPONTSYD")

    for sid in needed_fred:
        local_file = data_dir / "macro" / f"{sid}.json"
        if local_file.is_file() and fred_client is None:
            try:
                doc = json.loads(local_file.read_text(encoding="utf-8"))
                pts_raw = doc.get("points") if isinstance(doc, Mapping) else None
                if isinstance(pts_raw, list):
                    fred_maps[sid] = {
                        str(p["observation_date"])[:10]: float(p["value"])
                        for p in pts_raw
                        if isinstance(p, Mapping) and str(p.get("observation_date") or "")[:10] <= end_iso
                        and _to_float(p.get("value")) is not None
                    }
                    if fred_maps[sid]:
                        continue
            except (OSError, ValueError, TypeError):
                pass
        # Optional official FRED API if user set FRED_API_KEY / SLOPBERG_FRED_API_KEY
        fred_key = (os.environ.get("SLOPBERG_FRED_API_KEY") or os.environ.get("FRED_API_KEY") or "").strip()
        if fred_key and fred_client is None:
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
        if fred_client is not None or sid != "IORB":
            fred = fred_client or FredMacroClient()
            try:
                pts = fred.fetch_series(sid)
                fred_maps[sid] = {
                    p.observation_date.isoformat(): float(p.value)
                    for p in pts
                    if p.observation_date <= ref_day and math.isfinite(p.value)
                }
            except (HTTPError, URLError, OSError, ValueError, RuntimeError) as exc:
                warnings.append(f"FRED {sid} fetch failed: {exc}")

    if not rrp_map and fred_maps.get("RRPONTSYD"):
        rrp_map = {d: round(v, 3) for d, v in sorted(fred_maps["RRPONTSYD"].items())[-120:]}

    # Unit normalization: FRED WALCL and WRBWFRBL are in millions USD -> billions; WCURCIR is already in billions
    walcl_b = {d: round(v / 1000.0, 2) for d, v in sorted(fred_maps.get("WALCL", {}).items())[-60:]}
    reserves_b = {d: round(v / 1000.0, 2) for d, v in sorted(fred_maps.get("WRBWFRBL", {}).items())[-60:]}
    currency_b = {d: round(v, 2) for d, v in sorted(fred_maps.get("WCURCIR", {}).items())[-60:]}
    iorb_map = fred_maps.get("IORB", {})

    if not sofr_map and not tga_map and not h41_levels and not walcl_b and not reserves_b:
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

    # Funding Stress series & latest readings
    common_rate_days = sorted(set(sofr_map) & set(effr_map))
    funding_series: list[dict[str, Any]] = []
    for day in common_rate_days[-90:]:
        spread_bp = round((sofr_map[day] - effr_map[day]) * 100.0, 2)
        funding_series.append({
            "date": day,
            "sofr_effr_bp": spread_bp,
            "on_rrp_b": rrp_map.get(day),
        })

    _, latest_sofr, _ = _latest_and_delta(sofr_map)
    _, latest_effr, _ = _latest_and_delta(effr_map)
    _, latest_iorb, _ = _latest_and_delta(iorb_map)
    _, latest_srf, _ = _latest_and_delta(srf_map)
    _, latest_rrp, rrp_wow = _latest_and_delta(rrp_map, lookback=5)
    _, latest_tga, tga_wow = _latest_and_delta(tga_map, lookback=5)
    _, latest_walcl, walcl_wow = _latest_and_delta(walcl_b, lookback=1)
    _, latest_reserves, reserves_wow = _latest_and_delta(reserves_b, lookback=1)
    _, latest_curr, curr_wow = _latest_and_delta(currency_b, lookback=1)
    if "walcl" in h41_levels:
        latest_walcl, walcl_wow = h41_levels["walcl"]
    if "reserves" in h41_levels:
        latest_reserves, reserves_wow = h41_levels["reserves"]
    if "currency" in h41_levels:
        latest_curr, curr_wow = h41_levels["currency"]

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

    # Treasury settlements & 8-week fiscal forward model
    settlements = parse_treasury_settlements(
        auctions_raw,
        mspd_t3_raw,
        start_day=ref_day,
        end_day=ref_day + timedelta(days=90),
        upcoming_payload=upcoming_raw,
    )
    forward_weeks = _build_8w_forward_weeks(ref_day, settlements, tga_map, fomc_dates)

    # Balance Sheet Identity table
    balance_sheet = [
        {"item_zh": "联储总资产 (WALCL)", "item_en": "Fed Total Assets (WALCL)", "level_b": latest_walcl, "wow_b": walcl_wow, "role": "supply"},
        {"item_zh": "财政部一般账户 (TGA)", "item_en": "Treasury General Account (TGA)", "level_b": latest_tga, "wow_b": tga_wow, "role": "drain"},
        {"item_zh": "隔夜逆回购 (ON RRP)", "item_en": "Overnight RRP", "level_b": latest_rrp, "wow_b": rrp_wow, "role": "buffer"},
        {"item_zh": "流通中货币 (WCURCIR)", "item_en": "Currency in Circulation", "level_b": latest_curr, "wow_b": curr_wow, "role": "drain"},
        {"item_zh": "存款机构准备金余额 (WRBWFRBL)", "item_en": "Bank Reserve Balances", "level_b": latest_reserves, "wow_b": reserves_wow, "role": "measured"},
    ]

    # Deterministic Liquidity Rules (mirroring personal macro-data anomaly engine)
    rules: list[dict[str, Any]] = []
    if sofr_iorb_bp is not None:
        st = "alert" if sofr_iorb_bp >= 15 else "watch" if sofr_iorb_bp >= 5 else "normal"
        rules.append({
            "code": "SOFR_IORB_SPREAD",
            "status": st,
            "label_zh": "SOFR − IORB 融资利差",
            "label_en": "SOFR minus IORB Spread",
            "value": f"{sofr_iorb_bp:+.1f} bp",
            "detail_zh": "警戒线 ≥15bp，观察线 ≥5bp；走阔说明抵押品融资边际偏紧。",
            "detail_en": "Alert ≥15bp, Watch ≥5bp; widening indicates firmer secured funding pressure.",
        })
    if latest_sofr_effr_bp is not None:
        st = "alert" if latest_sofr_effr_bp >= 12 else "watch" if latest_sofr_effr_bp >= 2 else "normal"
        rules.append({
            "code": "SOFR_EFFR_SPREAD",
            "status": st,
            "label_zh": "SOFR − EFFR 回购利差",
            "label_en": "SOFR minus EFFR Spread",
            "value": f"{latest_sofr_effr_bp:+.1f} bp",
            "detail_zh": "正值扩大表明回购市场利率相对联邦基金利率偏高。",
            "detail_en": "Sustained positive spread signals elevated repo funding relative to fed funds.",
        })
    if latest_srf is not None:
        st = "alert" if latest_srf >= 15 else "watch" if latest_srf >= 5 else "normal"
        rules.append({
            "code": "STANDING_REPO_USAGE",
            "status": st,
            "label_zh": "常备回购便利 (SRF) 动用规模",
            "label_en": "Standing Repo Facility (SRF) Take-Up",
            "value": f"${latest_srf:.2f}B",
            "detail_zh": "单日 ≥$15B 警戒、≥$5B 观察；正常日通常接近 $0B。",
            "detail_en": "Alert ≥$15B, Watch ≥$5B; normally near $0B outside stress or readiness tests.",
        })
    if latest_rrp is not None:
        st = "watch" if latest_rrp < 50.0 else "normal"
        rules.append({
            "code": "ON_RRP_LOW",
            "status": st,
            "label_zh": "ON RRP 隔夜逆回购缓冲垫",
            "label_en": "ON RRP Liquidity Buffer",
            "value": f"${latest_rrp:.1f}B",
            "detail_zh": "低于 $50B 后，税期与发债净回笼将更直接消耗银行准备金。",
            "detail_en": "Below $50B, tax drains and net Treasury issuance transmit directly into bank reserves.",
        })
    if latest_reserves is not None:
        st = "alert" if latest_reserves < 2800 else "watch" if (latest_reserves < 3000 or (reserves_wow is not None and reserves_wow <= -120)) else "normal"
        rules.append({
            "code": "RESERVES_ADEQUACY",
            "status": st,
            "label_zh": "银行准备金总量安全垫",
            "label_en": "Bank Reserve Adequacy Cushion",
            "value": f"${latest_reserves / 1000.0:.2f}T",
            "detail_zh": f"周变动 {f'{reserves_wow:+.1f}B' if reserves_wow is not None else '—'}；关注是否跌破 $3.0T 充裕心理线。",
            "detail_en": f"WoW {f'{reserves_wow:+.1f}B' if reserves_wow is not None else '—'}; monitor $3.0T ample-reserves threshold.",
        })
    if latest_tga is not None:
        st = "alert" if (tga_wow is not None and tga_wow >= 200) else "watch" if (tga_wow is not None and tga_wow >= 100) else "normal"
        rules.append({
            "code": "TGA_SWING",
            "status": st,
            "label_zh": "财政部 TGA 现金账户变动",
            "label_en": "Treasury TGA Cash Balance Swing",
            "value": f"${latest_tga:.1f}B",
            "detail_zh": f"近 5 个交易日变动 {f'{tga_wow:+.1f}B' if tga_wow is not None else '—'}；TGA 上行对应从市场回笼流动性。",
            "detail_en": f"5-session change {f'{tga_wow:+.1f}B' if tga_wow is not None else '—'}; rising TGA drains market reserves.",
        })
    if bills_share_pct is not None:
        st = "watch" if (bills_share_pct > 20.0 or bills_share_pct < 15.0) else "normal"
        rules.append({
            "code": "BILLS_SHARE_TBAC_BAND",
            "status": st,
            "label_zh": "国库券占可流通国债比重 (TBAC)",
            "label_en": "T-Bills Share of Marketable Debt (TBAC)",
            "value": f"{bills_share_pct:.1f}%",
            "detail_zh": "TBAC 常规参考区间为 15%–20%；高于区间意味着短期滚续密度偏高。",
            "detail_en": "TBAC reference band is 15%–20%; above band implies heavier short-term bill rollover.",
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

    tga_anchor = latest_tga if latest_tga is not None else 750.0
    anchors = {
        "as_of": ref_day.isoformat(),
        "tga_start_b": tga_anchor,
        "targets": [
            {"label": "财政部基准现金目标", "label_en": "Baseline TGA Target", "value_b": round(tga_anchor, 1)},
            {"label": "偏紧（税期高位）情景", "label_en": "Tight (Tax Peak) TGA", "value_b": round(tga_anchor + 100.0, 1)},
            {"label": "偏松（财政支出回落）情景", "label_en": "Loose (Fiscal Drawdown) TGA", "value_b": max(300.0, round(tga_anchor - 100.0, 1))},
        ],
    }

    known_day = min(now_utc.date(), ref_day)
    known_stamp = now_utc.isoformat().replace("+00:00", "Z") if now_utc.date() <= ref_day else f"{known_day.isoformat()}T21:00:00Z"
    payload: dict[str, Any] = {
        "schema_version": 1,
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
        "forward_weeks": forward_weeks,
        "funding": {
            "sofr_pct": latest_sofr,
            "effr_pct": latest_effr,
            "iorb_pct": latest_iorb,
            "sofr_effr_bp": latest_sofr_effr_bp,
            "srf_usage_b": latest_srf,
            "series": funding_series,
        },
        "settlements": settlements,
        "anchors": anchors,
        "balance_sheet": balance_sheet,
        "rules": rules,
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
