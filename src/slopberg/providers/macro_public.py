"""Zero-dependency official US macro calendar, FOMC statement diff, and FOMC Minutes collector.

Fetches strictly public, key-less US government sources:
- BLS official iCalendar (`bls.gov`) -> CPI, NFP, PPI, JOLTS
- BEA official iCalendar (`bea.gov`) -> PCE, GDP (Advance / Second / Third)
- Federal Reserve FOMC calendar (`federalreserve.gov`) -> FOMC decisions, statements, and minutes
"""

from __future__ import annotations

import calendar
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
import difflib
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from typing import Any, Callable, Mapping, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen
import zlib
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
UTC = timezone.utc

BLS_ICS_URL = "https://www.bls.gov/schedule/news_release/bls.ics"
OMB_PFEI_URL = "https://statspolicy.gov/policies/"
BEA_ICS_URL = "https://www.bea.gov/news/schedule/ics/online-calendar-subscription.ics"
FED_CALENDAR_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"

_ALLOWED_HOSTS = frozenset({
    "www.bls.gov",
    "bls.gov",
    "statspolicy.gov",
    "www.statspolicy.gov",
    "www.bea.gov",
    "bea.gov",
    "www.federalreserve.gov",
    "federalreserve.gov",
})
_DEFAULT_UA = "SlopbergOpenResearch/0.1 (+https://github.com/room355/slopberg)"

_MONTHS = {
    name.lower(): idx
    for names in (calendar.month_name, calendar.month_abbr)
    for idx, name in enumerate(names)
    if name
}
_MONTHS["sept"] = 9
_MONTH_RE = r"(?:" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")"

_FAMILY_META: dict[str, dict[str, Any]] = {
    "fomc_decision": {
        "tier": 1,
        "name_zh": "FOMC 利率决议",
        "name_en": "FOMC Rate Decision",
        "series_id": "DGS2",
        "summary_zh": "美联储联邦公开市场委员会利率目标区间与书面政策声明。",
        "summary_en": "Federal Open Market Committee target range decision and policy statement.",
    },
    "fomc_minutes": {
        "tier": 2,
        "name_zh": "FOMC 会议纪要",
        "name_en": "FOMC Minutes",
        "series_id": "DGS10",
        "summary_zh": "美联储会议三周后公布的完整讨论纪要（通胀、就业、利率路径与流动性）。",
        "summary_en": "Minutes of the FOMC meeting released three weeks after the policy decision.",
    },
    "cpi": {
        "tier": 1,
        "name_zh": "美国 CPI 通胀",
        "name_en": "US CPI Inflation",
        "series_id": "CPI_YOY",
        "summary_zh": "美国劳工统计局公布的消费者价格指数，核心通胀与同比变化直接定价利率预期。",
        "summary_en": "BLS Consumer Price Index measuring headline and core consumer inflation.",
    },
    "nfp": {
        "tier": 1,
        "name_zh": "非农就业与失业率",
        "name_en": "Nonfarm Payrolls & Unemployment",
        "series_id": "UNRATE",
        "summary_zh": "美国劳工统计局就业形势报告，包含非农新增就业、失业率与时薪增速。",
        "summary_en": "BLS Employment Situation report covering payroll gains, unemployment, and wages.",
    },
    "pce": {
        "tier": 1,
        "name_zh": "核心 PCE 通胀与个人收支",
        "name_en": "PCE Inflation & Personal Income",
        "series_id": "CPI_YOY",
        "summary_zh": "美联储首选通胀指标（个人消费支出物价指数）与居民收入支出。",
        "summary_en": "BEA Personal Income and Outlays release including the Fed's preferred PCE price index.",
    },
    "gdp_advance": {
        "tier": 1,
        "name_zh": "美国 GDP 初值",
        "name_en": "US GDP (Advance)",
        "series_id": "DGS10",
        "summary_zh": "美国经济分析局季度实际 GDP 首次预估。",
        "summary_en": "BEA advance estimate of quarterly real US GDP.",
    },
    "gdp_second": {
        "tier": 2,
        "name_zh": "美国 GDP 修正值",
        "name_en": "US GDP (Second)",
        "series_id": "DGS10",
        "summary_zh": "美国经济分析局季度实际 GDP 第二次修正值。",
        "summary_en": "BEA second estimate of quarterly real US GDP.",
    },
    "gdp_third": {
        "tier": 2,
        "name_zh": "美国 GDP 终值",
        "name_en": "US GDP (Third)",
        "series_id": "DGS10",
        "summary_zh": "美国经济分析局季度实际 GDP 最终修订值。",
        "summary_en": "BEA third estimate of quarterly real US GDP.",
    },
    "ppi": {
        "tier": 2,
        "name_zh": "美国 PPI 生产者通胀",
        "name_en": "US PPI Inflation",
        "series_id": "CPI_YOY",
        "summary_zh": "生产者价格指数，反映上游成本及 PCE 医疗/金融分项传导。",
        "summary_en": "BLS Producer Price Index tracking upstream pipeline inflation and PCE inputs.",
    },
    "jolts": {
        "tier": 2,
        "name_zh": "JOLTS 职位空缺与离职率",
        "name_en": "JOLTS Job Openings",
        "series_id": "UNRATE",
        "summary_zh": "衡量劳动力市场供需松紧度与主动离职率。",
        "summary_en": "BLS Job Openings and Labor Turnover Survey tracking labor demand and quits.",
    },
}


class _TextBlocks(HTMLParser):
    def __init__(self, raw: bytes) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.feed(raw.decode("utf-8-sig", errors="replace"))
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("div", "p", "tr", "h1", "h2", "h3", "h4", "br", "li"):
            self.parts.append("\n")
        if tag == "a":
            href = dict(attrs).get("href") or ""
            if href:
                self.parts.append(f" [link={href}] ")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("div", "p", "tr", "h1", "h2", "h3", "h4", "li"):
            self.parts.append("\n")
        if tag in ("td", "th"):
            self.parts.append(" | ")

    def handle_data(self, data: str) -> None:
        self.parts.append(re.sub(r"\s+", " ", data))

    def text(self) -> str:
        return "".join(self.parts)


class _ArticleParagraphs(HTMLParser):
    """Extract ordered paragraphs and headings from Federal Reserve article HTML."""

    def __init__(self, raw: bytes) -> None:
        super().__init__()
        self._in_article = False
        self._article_depth = 0
        self._skip_depth = 0
        self._tag: str | None = None
        self._buf: list[str] = []
        self._strong_depth = 0
        self._strong_buf: list[str] = []
        self.blocks: list[tuple[str, str]] = []
        self.all_blocks: list[tuple[str, str]] = []
        self.feed(raw.decode("utf-8-sig", errors="replace"))
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        if tag in ("script", "style", "nav", "header", "footer"):
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if not self._in_article and (
            tag == "article" or (tag == "div" and attr_map.get("id") == "article")
        ):
            self._in_article = True
            self._article_depth = 1
        elif self._in_article:
            self._article_depth += 1
        if tag in ("h1", "h2", "h3", "h4", "h5", "p"):
            self._tag = tag
            self._buf = []
            self._strong_buf = []
        elif self._tag == "p" and tag in ("strong", "b"):
            self._strong_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "nav", "header", "footer") and self._skip_depth:
            self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if self._tag == "p" and tag in ("strong", "b") and self._strong_depth:
            self._strong_depth -= 1
        if self._tag == tag:
            text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
            strong_text = re.sub(r"\s+", " ", "".join(self._strong_buf)).strip()
            if text:
                effective_tag = "h3" if (tag == "p" and strong_text and strong_text == text and len(text) <= 140) else tag
                entry = (effective_tag, text)
                self.all_blocks.append(entry)
                if self._in_article:
                    self.blocks.append(entry)
            self._tag = None
            self._buf = []
            self._strong_buf = []
            self._strong_depth = 0
        if self._in_article:
            self._article_depth -= 1
            if self._article_depth <= 0:
                self._in_article = False

    def handle_data(self, data: str) -> None:
        if not self._skip_depth and self._tag:
            self._buf.append(data)
            if self._strong_depth:
                self._strong_buf.append(data)


def _month_period(label: str) -> date | None:
    m = re.search(r"\b(" + _MONTH_RE + r")\.?\s+(\d{4})\b", label, re.I)
    if m:
        return date(int(m[2]), _MONTHS[m[1].lower()], 1)
    q = re.search(r"([1-4])(?:st|nd|rd|th)?\s+quarter(?:\s+and\s+year)?[,\s]+(\d{4})", label, re.I)
    if q:
        return date(int(q[2]), int(q[1]) * 3 - 2, 1)
    return None


def _classify_ics(label: str) -> str | None:
    low = label.lower()
    for fragment, family in (
        ("consumer price index", "cpi"),
        ("employment situation", "nfp"),
        ("producer price index", "ppi"),
        ("job openings", "jolts"),
        ("personal income and outlays", "pce"),
    ):
        if fragment in low:
            return family
    if re.search(r"\bGDP\b|gross domestic product", label, re.I):
        for edition in ("advance", "second", "third"):
            if edition in low:
                return f"gdp_{edition}"
    return None


def parse_ics_events(raw: bytes, source_url: str = "") -> list[dict[str, Any]]:
    """Parse official BLS / BEA iCalendar feeds into normalized macro calendar rows."""
    text = re.sub(r"\r?\n[ \t]", "", raw.decode("utf-8-sig", errors="replace"))
    events: list[dict[str, Any]] = []
    for block in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", text, re.S):
        props: dict[str, str] = {}
        attrs: dict[str, str] = {}
        for line in block.splitlines():
            key, sep, value = line.partition(":")
            if sep:
                name, _, params = key.partition(";")
                props[name] = value.replace(r"\,", ",").replace(r"\n", " ")
                attrs[name] = params
        label = f"{props.get('SUMMARY', '')} {props.get('DESCRIPTION', '')}".strip()
        family = _classify_ics(label)
        if not family or "DTSTART" not in props:
            continue
        raw_start = props["DTSTART"].strip()
        at: datetime | None = None
        try:
            if "T" in raw_start:
                zone_match = re.search(r'TZID="?([^";]+)', attrs.get("DTSTART", ""))
                tz = UTC if raw_start.endswith("Z") else ZoneInfo(zone_match[1]) if zone_match else ET
                at = datetime.strptime(raw_start.rstrip("Z"), "%Y%m%dT%H%M%S").replace(tzinfo=tz)
                sched_day = at.astimezone(ET).date()
                time_et = at.astimezone(ET).strftime("%H:%M ET")
            else:
                sched_day = datetime.strptime(raw_start[:8], "%Y%m%d").date()
                time_et = "08:30 ET"
        except (ValueError, KeyError):
            continue
        period = _month_period(label)
        if period is None:
            continue
        meta = _FAMILY_META[family]
        cancelled = props.get("STATUS", "").upper() == "CANCELLED"
        if cancelled:
            continue
        ref = period.strftime("%Y-%m") if not family.startswith("gdp_") else f"{period.year}Q{(period.month - 1) // 3 + 1}"
        events.append({
            "event_id": f"{family}-{period.isoformat()}",
            "family": family,
            "tier": meta["tier"],
            "name_zh": meta["name_zh"],
            "name_en": meta["name_en"],
            "scheduled_date_et": sched_day.isoformat(),
            "time_et": time_et,
            "reference_period": ref,
            "series_id": meta["series_id"],
            "summary_zh": meta["summary_zh"],
            "summary_en": meta["summary_en"],
            "source_url": props.get("URL") or source_url,
        })
    return events


def parse_fomc_calendar_html(raw: bytes) -> list[dict[str, Any]]:
    """Parse official Federal Reserve FOMC meeting calendar HTML (decisions + minutes)."""
    text = _TextBlocks(raw).text()
    sections = re.split(r"\b(20\d\d)\s+FOMC Meetings\b", text, flags=re.I)
    events: list[dict[str, Any]] = []
    for year, section in zip(sections[1::2], sections[2::2]):
        pattern = (
            r"(?:^|\n)\s*("
            + _MONTH_RE
            + r"(?:\s*/\s*"
            + _MONTH_RE
            + r")?)\s*\n+\s*(\d{1,2})(?:\s*[-–]\s*(\d{1,2}))?\b"
        )
        matches = list(re.finditer(pattern, section, re.I))
        for idx, match in enumerate(matches):
            month_name = match[1].split("/")[-1].strip().lower()
            month = _MONTHS.get(month_name)
            if not month:
                continue
            try:
                meeting_day = date(int(year), month, int(match[3] or match[2]))
            except ValueError:
                continue
            details = section[match.end() : matches[idx + 1].start() if idx + 1 < len(matches) else len(section)]

            stmt_match = re.search(r"\[link=([^]]*monetary\d{8}a\.htm)\]", details)
            stmt_url = urljoin(FED_CALENDAR_URL, stmt_match[1]) if stmt_match else FED_CALENDAR_URL
            d_meta = _FAMILY_META["fomc_decision"]
            events.append({
                "event_id": f"fomc_decision-{meeting_day.isoformat()}",
                "family": "fomc_decision",
                "tier": d_meta["tier"],
                "name_zh": d_meta["name_zh"],
                "name_en": d_meta["name_en"],
                "scheduled_date_et": meeting_day.isoformat(),
                "time_et": "14:00 ET",
                "reference_period": meeting_day.isoformat(),
                "status": "released_complete" if stmt_match else "awaiting_release",
                "series_id": d_meta["series_id"],
                "summary_zh": d_meta["summary_zh"],
                "summary_en": d_meta["summary_en"],
                "source_url": stmt_url,
                "_has_statement_link": bool(stmt_match),
            })

            rel_match = re.search(r"Released\s+(" + _MONTH_RE + r")\s+(\d{1,2}),\s*(\d{4})", details, re.I)
            if rel_match:
                try:
                    minutes_day = date(int(rel_match[3]), _MONTHS[rel_match[1].lower()], int(rel_match[2]))
                except ValueError:
                    minutes_day = meeting_day + timedelta(weeks=3)
            else:
                minutes_day = meeting_day + timedelta(weeks=3)
            min_match = re.search(r"\[link=([^]]*fomcminutes\d{8}\.htm)\]", details)
            min_url = urljoin(FED_CALENDAR_URL, min_match[1]) if min_match else FED_CALENDAR_URL
            m_meta = _FAMILY_META["fomc_minutes"]
            events.append({
                "event_id": f"fomc_minutes-{meeting_day.isoformat()}",
                "family": "fomc_minutes",
                "tier": m_meta["tier"],
                "name_zh": m_meta["name_zh"],
                "name_en": m_meta["name_en"],
                "scheduled_date_et": minutes_day.isoformat(),
                "time_et": "14:00 ET",
                "reference_period": meeting_day.isoformat(),
                "status": "released_complete" if (rel_match and min_match) else "awaiting_release",
                "series_id": m_meta["series_id"],
                "summary_zh": m_meta["summary_zh"],
                "summary_en": m_meta["summary_en"],
                "source_url": min_url,
                "_has_minutes_link": bool(rel_match and min_match),
            })
    return events


def parse_fomc_statement_html(raw: bytes) -> list[str]:
    """Extract clean policy statement paragraphs from Federal Reserve statement HTML."""
    parser = _ArticleParagraphs(raw)
    blocks = parser.blocks or parser.all_blocks
    paragraphs: list[str] = []
    for tag, text in blocks:
        if tag != "p":
            continue
        low = text.lower()
        if any(
            skip in low
            for skip in (
                "for release at",
                "for media inquiries",
                "implementation note issued",
                "last update:",
                "share",
                "back to top",
            )
        ):
            continue
        if len(text) < 25:
            continue
        paragraphs.append(text)
    return paragraphs


def build_fomc_statement_diff(
    prev_meeting: str,
    prev_paragraphs: Sequence[str],
    curr_meeting: str,
    curr_paragraphs: Sequence[str],
    *,
    as_of: date,
) -> dict[str, Any] | None:
    """Compute a clean paragraph-level diff between two consecutive FOMC written statements."""
    if not prev_paragraphs or not curr_paragraphs:
        return None
    matcher = difflib.SequenceMatcher(a=list(prev_paragraphs), b=list(curr_paragraphs))
    diff_rows: list[dict[str, str]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for txt in curr_paragraphs[j1:j2]:
                diff_rows.append({"status": "unchanged", "text": txt[:1800]})
        elif tag in ("replace", "delete"):
            for txt in prev_paragraphs[i1:i2]:
                diff_rows.append({"status": "removed", "text": txt[:1800]})
            if tag == "replace":
                for txt in curr_paragraphs[j1:j2]:
                    diff_rows.append({"status": "added", "text": txt[:1800]})
        elif tag == "insert":
            for txt in curr_paragraphs[j1:j2]:
                diff_rows.append({"status": "added", "text": txt[:1800]})
    if not diff_rows:
        return None
    return {
        "prev_meeting": prev_meeting,
        "curr_meeting": curr_meeting,
        "as_of": as_of.isoformat(),
        "known_at": f"{curr_meeting}T19:00:00Z",
        "paragraphs": diff_rows[:80],
    }


# ---------------------------------------------------------------------------
# Deterministic Zero-LLM FOMC Minutes Parser & 4-Dimension Analyzer (fomc-minutes-2)
# ---------------------------------------------------------------------------

MINUTES_ANALYSIS_VERSION = "fomc-minutes-2"

_FOCUS_HEADING = re.compile(
    r"participants['’]? views|^policymakers['’]? discussion|committee policy action|developments in financial markets",
    re.I,
)
_ACTION_HEADING = re.compile(r"committee policy action", re.I)
_MARKETS_HEADING = re.compile(r"developments in financial markets", re.I)
_SENTENCE_SPLIT = re.compile(r"(?<!\b[A-Z]\.)(?<!Mr\.)(?<!Ms\.)(?<!Mrs\.)(?<!Dr\.)(?<!Jr\.)(?<=[.!?])\s+")
_NEGATION = re.compile(
    r"\b(?:not|no|never|neither|nor|premature|unlikely|without|did not|do not|would not|should not)\b",
    re.I,
)
_HISTORICAL = re.compile(
    r"\b(?:in 20(?:0\d|1\d|2[0-4])|last year|previous meeting|prior meeting|earlier meeting)\b",
    re.I,
)
_BOARD_VOTE = re.compile(
    r"\b(?:board of governors|discount rate|reserve balances)\b.*\bvot\w*"
    r"|\bvot\w*.*\b(?:board of governors|discount rate|reserve balances)\b",
    re.I,
)
_MARKET_VIEW = re.compile(
    r"\b(?:market participants|survey respondents|(?:median|most|some|many|several) respondents?|"
    r"respondents? to (?:the )?survey|desk(?:['’]s)? surveys?|"
    r"survey of (?:primary dealers|market expectations)|market[- ]implied|futures prices|"
    r"staff(?:['’]s)? models?)\b",
    re.I,
)
_AGAINST = re.compile(
    r"\b(?:voting|votes?) against(?: (?:this|the)(?: monetary policy)? action)?\s*(?::|was\b|were\b)\s*(.+)",
    re.I,
)
_NO_DISSENT = re.compile(
    r"\b(?:voting|votes?) against[^.:]*(?::|was|were)\s*(?:none|no one|0)\b|\bno (?:members?|one) dissented\b",
    re.I,
)
_TALLY = re.compile(r"\b(?:by a vote of|voted|vote was) \d{1,2}\s*(?:to|[-–])\s*(\d{1,2})\b", re.I)

_STANCE_LABELS = {
    "hawkish": ("鹰派", "Hawkish"),
    "leaning_hawkish": ("偏鹰", "Leaning Hawkish"),
    "neutral": ("中性", "Neutral"),
    "leaning_dovish": ("偏鸽", "Leaning Dovish"),
    "dovish": ("鸽派", "Dovish"),
}
_QUANTIFIERS = (
    ("普遍共识", "Broad consensus", r"almost all|all"),
    ("多数委员", "Most", r"most|majority"),
    ("多位委员", "Many", r"many"),
    ("部分委员", "Several/Some", r"several|some"),
    ("少数委员", "A few", r"a few|a couple"),
)
_BREADTH_RANK = {zh: len(_QUANTIFIERS) - i for i, (zh, _, _) in enumerate(_QUANTIFIERS)}
_BREADTH_EN = {zh: en for zh, en, _ in _QUANTIFIERS}
_GROUP = r"(?: of)?(?: the)? (?:committee )?(?:participants|members|policymakers)"

_TOPICS: dict[str, tuple[str, str, str]] = {
    "inflation": (
        "通胀",
        "Inflation",
        r"inflation(?:ary)?|(?<!equity )(?<!stock )(?<!asset )(?<!futures )prices?|price stability|pce",
    ),
    "labor_growth": (
        "就业与增长",
        "Labor & Growth",
        r"labor market|employment|unemployment|jobs?|payrolls?|hiring|(?<!earnings )growth|economic activity|gdp",
    ),
    "rate_path_dissent": (
        "利率路径与内部分歧",
        "Rate Path & Dissent",
        r"federal funds|target range|policy (?:rates?|stance|firming)|interest rates?|"
        r"rate (?:cuts?|increases?|hikes?)|monetary policy|restrictive|policy restraint",
    ),
    "balance_sheet_liquidity": (
        "缩表与流动性",
        "Balance Sheet & Liquidity",
        r"balance[- ]sheet|liquidity|reserves|reserve balances?|repos?|"
        r"repurchase agreements?|rmps?|qt|soma|sofr|iorb|on rrp|runoff|money markets?",
    ),
}

_RULES: dict[str, tuple[tuple[str, str, int, str], ...]] = {
    "inflation": (
        (
            "通胀压力",
            "elevated inflation",
            1,
            r"inflation (?:is |remains? |remained |still )*(?:somewhat )?(?:elevated|high|persistent)|"
            r"persistent inflation|broad-based inflation pressures?|above (?:the )?(?:committee's )?(?:2|two)(?: percent|%)",
        ),
        (
            "通胀上行风险",
            "upside inflation risks",
            1,
            r"upside risks? to inflation|inflation risks? (?:as |were |are |remains? )*(?:elevated and )?(?:tilted|weighted) to the upside",
        ),
        (
            "通胀回落",
            "disinflation",
            -1,
            r"disinflation|inflation (?:has |had )?(?:eased|moderated|cooled|declined|moved down)|progress toward 2 percent",
        ),
    ),
    "labor_growth": (
        (
            "劳动力市场偏紧",
            "tight labor market",
            1,
            r"labor market (?:conditions )?(?:remains? |remained |is )?(?:tight|strong|firm)|labor market may have firmed",
        ),
        (
            "增长强劲",
            "strong growth",
            1,
            r"(?:growth|economic activity|productivity growth) (?:remains? |remained |is |had continued to )?(?:robust|strong|expand strongly|expand at a strong)|"
            r"strong (?:economic |gdp )?growth",
        ),
        (
            "就业或增长下行压力",
            "labor/growth cooling",
            -1,
            r"downside risks? to (?:employment|the labor market|economic activity)|"
            r"(?:job gains|hiring|economic activity|growth|labor market(?: conditions)?) "
            r"(?:has |have |had |continued to |were )*(?:slow\w*|soften\w*|weaken\w*|cool\w*)",
        ),
    ),
    "rate_path_dissent": (
        (
            "加息",
            "rate hikes / firming",
            1,
            r"(?:rais\w*|increas\w*|firm\w*) (?:the )?(?:target range|policy rate|federal funds rate)|"
            r"policy firming|further increases in the target range|higher policy rate",
        ),
        (
            "政策限制性",
            "restrictive stance",
            1,
            r"sufficiently restrictive|policy restraint|higher for longer|higher (?:estimates of the )?neutral rate",
        ),
        (
            "降息",
            "rate cuts",
            -1,
            r"(?:lower\w*|cut\w*|reduc\w*) (?:the )?(?:target range|policy rate|federal funds rate)|rate cuts?",
        ),
        ("放松政策", "policy easing", -1, r"eas\w* (?:monetary )?policy|less restrictive"),
        (
            "维持利率",
            "hold rates steady",
            0,
            r"(?:maintain\w*|hold\w*|keep\w*) (?:the )?(?:target range|(?:policy |interest )?rates?)",
        ),
        ("风险权衡", "balanced risks", 0, r"broadly balanced|two-sided risks|carefully assess"),
    ),
    "balance_sheet_liquidity": (
        ("准备金管理购买", "RMPs", 0, r"reserve management purchases?|rmps?"),
        ("准备金充裕", "ample reserves", 0, r"(?<!less )ample (?:level of )?reserves"),
        ("回购交易", "repo / SRP", 0, r"repos?|repurchase agreements?|standing repo|srp|on rrp"),
        (
            "放缓或停止缩表",
            "slow/end runoff",
            -1,
            r"(?:slow\w*|end\w*|stop\w*|reduc\w*|halt\w*) (?:the )?(?:pace of )?(?:qt|quantitative tightening|runoff|balance sheet runoff)",
        ),
        ("缩表", "balance-sheet runoff", 1, r"qt|quantitative tightening|balance sheet (?:reduction|runoff)"),
        ("资金压力", "funding pressures", 1, r"funding pressures?|money market pressures?|reserves are declining"),
    ),
}

_SPLIT_CUES = (
    ("政策偏好分歧", "differing preferences", r"preferred to|would have preferred"),
    ("倾向维持现状", "favored holding", r"favored holding"),
    ("选项难分高下", "closely balanced", r"closely balanced"),
    ("双向风险", "two-sided risks", r"two[- ]sided"),
    ("谨慎态度", "cautious tone", r"cautious\w*"),
    ("暂停调整", "policy pause", r"\bpause\w*\b"),
    ("重新评估政策", "policy reassessment", r"reassess\w*(?: the)? (?:monetary )?(?:policy|stance|outlook|path|target range)"),
)


def _stance_for_score(score: int) -> str:
    if score >= 2:
        return "hawkish"
    if score == 1:
        return "leaning_hawkish"
    if score <= -2:
        return "dovish"
    if score == -1:
        return "leaning_dovish"
    return "neutral"


def _positive_match(pattern: str, text: str) -> bool:
    for m in re.finditer(pattern, text, re.I):
        window = text[max(0, m.start() - 48) : m.start()]
        if not _NEGATION.search(window):
            return True
    return False


def _breadth(text: str) -> str | None:
    if _positive_match(r"\bunanimous(?:ly)?\b", text):
        return "普遍共识"
    for label_zh, _, terms in _QUANTIFIERS:
        if _positive_match(rf"\b(?:{terms}){_GROUP}\b", text):
            return label_zh
    return None


def _count_dissent_names(names: str) -> int | None:
    if ";" in names:
        parts = [_count_dissent_names(chunk) for chunk in re.split(r";\s*(?:and )?", names)]
        return sum(parts) if all(p is not None for p in parts) else None
    num = re.match(r"(\d+|one|two|three|four|five|six)\s+(?:members?|participants?|voters?)\b", names, re.I)
    if num:
        token = num[1].lower()
        return int(token) if token.isdigit() else "zero one two three four five six".split().index(token)
    clean = re.split(r",?\s+(?:who|because|as (?:he|she|they))\b", names, flags=re.I)[0].strip(" .")
    clean = re.sub(r",\s*(?:Jr\.?|Sr\.?|II|III)\b", "", clean)
    people = [p.strip() for p in re.split(r",\s*(?:and )?|\s+and\s+", clean) if p.strip()]
    if people and all(re.fullmatch(r"[A-Z][a-zA-Z.'’-]*(?: [A-Z][a-zA-Z.'’-]*)*", p) for p in people):
        return len(people)
    return None


_INLINE_HEADING = re.compile(
    r"^(Developments in Financial Markets and Open Market Operations|"
    r"Staff Review of the Economic Situation|"
    r"Staff Review of the Financial Situation|"
    r"Staff Economic Outlook|"
    r"Staff Review and Policymakers['’]? Discussion of Financial Stability|"
    r"Policymakers['’]? Discussion of Current Conditions, the Economic Outlook, and Monetary Policy Considerations|"
    r"Participants['’]? Views on Current Conditions and the Economic Outlook|"
    r"Committee Policy Actions?|"
    r"Notation Vote)\s+(.*)$",
    re.I,
)


def parse_fomc_minutes_html(raw: bytes, *, meeting_date: str) -> dict[str, Any]:
    """Parse official Federal Reserve FOMC Minutes HTML into normalized heading/paragraph sections."""
    parser = _ArticleParagraphs(raw)
    blocks = parser.blocks or parser.all_blocks
    sections: list[dict[str, Any]] = []
    current_heading = "Minutes of the Federal Open Market Committee"
    current_paras: list[str] = []
    for tag, text in blocks:
        if tag in ("h1", "h2", "h3", "h4", "h5"):
            if current_paras:
                sections.append({"heading": current_heading, "paragraphs": current_paras})
                current_paras = []
            current_heading = text
        elif tag == "p" and len(text) >= 15:
            inline_m = _INLINE_HEADING.match(text)
            if inline_m:
                if current_paras:
                    sections.append({"heading": current_heading, "paragraphs": current_paras})
                    current_paras = []
                current_heading = inline_m[1].strip()
                rest = inline_m[2].strip()
                if len(rest) >= 15:
                    current_paras.append(rest)
            else:
                current_paras.append(text)
    if current_paras:
        sections.append({"heading": current_heading, "paragraphs": current_paras})

    full_text = "\n".join(p for s in sections for p in s["paragraphs"])
    return {
        "meeting_date": meeting_date,
        "sections": sections,
        "paragraph_count": sum(len(s["paragraphs"]) for s in sections),
        "word_count": len(full_text.split()),
        "text_sha256": hashlib.sha256(full_text.encode("utf-8")).hexdigest(),
    }


def _extract_vote(sections: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {
        "summary_zh": "未见明确的政策表决记录。",
        "summary_en": "No explicit policy roll-call recorded.",
        "unanimous": None,
        "dissent_count": None,
        "excerpt": None,
    }
    for sec in sections:
        if not _ACTION_HEADING.search(str(sec.get("heading", ""))):
            continue
        for sentence in _SENTENCE_SPLIT.split(" ".join(sec.get("paragraphs", ()))):
            low = sentence.lower()
            if _HISTORICAL.search(low) or _BOARD_VOTE.search(low):
                continue
            against = _AGAINST.search(sentence)
            tally = _TALLY.search(sentence)
            if _NO_DISSENT.search(low):
                unanimous, count = True, 0
            elif against and _positive_match(r"(?:voting|votes?) against", low):
                unanimous, count = False, _count_dissent_names(against[1])
            elif tally and _positive_match(_TALLY.pattern, low):
                count = int(tally[1])
                unanimous = count == 0
            elif _positive_match(r"unanimous vote|vote was unanimous|voted unanimously|unanimously voted", low):
                unanimous, count = True, 0
            else:
                continue
            if unanimous:
                szh, sen = "政策表决一致通过。", "Policy action approved unanimously."
            elif count:
                szh, sen = f"政策表决有 {count} 票反对。", f"Policy action passed with {count} dissent(s)."
            else:
                szh, sen = "政策表决存在反对票。", "Policy action passed with recorded dissent."
            result = {
                "summary_zh": szh,
                "summary_en": sen,
                "unanimous": unanimous,
                "dissent_count": count,
                "excerpt": sentence[:420],
            }
            if against:
                return result
    return result


def analyze_fomc_minutes(
    parsed: Mapping[str, Any],
    *,
    statement_paragraphs: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Deterministic, zero-LLM 4-dimension analysis of FOMC Minutes with verbatim excerpts."""
    sections = list(parsed.get("sections") or [])
    focus = [s for s in sections if _FOCUS_HEADING.search(str(s.get("heading", "")))]
    active_sections = focus or sections
    vote = _extract_vote(sections)

    def collect_evidence(sec_list: Sequence[Mapping[str, Any]]) -> dict[str, list[dict[str, Any]]]:
        ev: dict[str, list[dict[str, Any]]] = {k: [] for k in _TOPICS}
        for sec in sec_list:
            heading = str(sec.get("heading", ""))
            markets_only = bool(_MARKETS_HEADING.search(heading))
            for para in sec.get("paragraphs", ()):
                for sentence in _SENTENCE_SPLIT.split(para):
                    if _BOARD_VOTE.search(sentence) or _NO_DISSENT.search(sentence) or _HISTORICAL.search(sentence):
                        continue
                    market_view = bool(_MARKET_VIEW.search(sentence))
                    breadth = None if (market_view or markets_only) else _breadth(sentence)
                    split_hits = []
                    if not market_view and not markets_only:
                        split_hits = [(zh, en) for zh, en, pat in _SPLIT_CUES if _positive_match(pat, sentence)]
                        if _positive_match(r"(?:voting|votes?) against|dissented", sentence):
                            split_hits.append(("反对意见", "formal dissent"))
                    for key, (_, _, topic_pat) in _TOPICS.items():
                        if (market_view or markets_only) and key != "balance_sheet_liquidity":
                            continue
                        hits: dict[str, tuple[str, int]] = {}
                        for zh, en, sign, pat in _RULES[key]:
                            if _positive_match(pat, sentence):
                                hits[zh] = (en, sign)
                                if key == "balance_sheet_liquidity" and sign:
                                    break
                        if hits or _positive_match(topic_pat, sentence) or (key == "rate_path_dissent" and split_hits):
                            ev[key].append({
                                "section": heading,
                                "text": sentence[:420],
                                "hits": hits,
                                "breadth": breadth,
                                "split": split_hits if key == "rate_path_dissent" else [],
                            })
        return ev

    evidence = collect_evidence(active_sections)
    baseline = collect_evidence([{"heading": "", "paragraphs": list(statement_paragraphs or ())}])

    dimensions: list[dict[str, Any]] = []
    for key, (label_zh, label_en, _) in _TOPICS.items():
        rows = evidence[key]
        merged_hits: dict[str, tuple[str, int]] = {}
        for row in rows:
            merged_hits.update(row["hits"])
        signs = Counter(sign for _, sign in merged_hits.values())
        score = sum(sign for _, sign in merged_hits.values())
        stance = _stance_for_score(score)
        stance_zh, stance_en = _STANCE_LABELS[stance]

        hit_rows = [r for r in rows if r["hits"] or r["split"]] or rows
        quant_counts = Counter(r["breadth"] for r in hit_rows if r["breadth"])
        breadth_zh = (
            max(quant_counts, key=lambda lbl: (quant_counts[lbl], _BREADTH_RANK.get(lbl, 0)))
            if quant_counts
            else "未明确量化"
        )
        breadth_en = _BREADTH_EN.get(breadth_zh, "Unquantified")
        has_dissent = any(r["split"] for r in rows)
        status = "matched" if (merged_hits or has_dissent) else "mentioned" if rows else "not_mentioned"

        if not rows:
            summary_zh = f"未匹配到{label_zh}相关表述。"
            summary_en = f"No {label_en.lower()} signals matched."
        else:
            cues_zh = ([next(r["split"][0][0] for r in rows if r["split"])] if has_dissent else []) + list(merged_hits.keys())
            cues_en = ([next(r["split"][0][1] for r in rows if r["split"])] if has_dissent else []) + [
                en for en, _ in merged_hits.values()
            ]
            summary_zh = f"{label_zh}整体信号为{stance_zh}。"
            summary_en = f"{label_en} reads {stance_en.lower()}."
            if cues_zh:
                summary_zh += "纪要提到" + "、".join(cues_zh[:3]) + "。"
                summary_en += " Mentions " + ", ".join(cues_en[:3]) + "."
            if quant_counts:
                summary_zh += f"相关措辞包括“{breadth_zh}”。"
                summary_en += f" Consensus breadth: {breadth_en}."

        ranked = sorted(
            rows,
            key=lambda r: (bool(r["split"]), bool(r["hits"]), _BREADTH_RANK.get(r["breadth"] or "", 0), len(r["hits"])),
            reverse=True,
        )
        excerpts = [
            {
                "section": r["section"],
                "text": r["text"],
                "stance": _stance_for_score(sum(s for _, s in r["hits"].values())),
            }
            for r in ranked[:3]
        ]
        dimensions.append({
            "key": key,
            "label_zh": label_zh,
            "label_en": label_en,
            "status": status,
            "stance": stance,
            "stance_label_zh": stance_zh,
            "stance_label_en": stance_en,
            "hawkish_hits": signs[1],
            "dovish_hits": signs[-1],
            "balance_hits": signs[0],
            "breadth": breadth_zh,
            "breadth_en": breadth_en,
            "has_dissent": has_dissent,
            "summary_zh": summary_zh,
            "summary_en": summary_en,
            "excerpts": excerpts,
        })

    hawkish_hits = sum(d["hawkish_hits"] for d in dimensions)
    dovish_hits = sum(d["dovish_hits"] for d in dimensions)
    balance_hits = sum(d["balance_hits"] for d in dimensions)
    net_score = hawkish_hits - dovish_hits
    overall_stance = _stance_for_score(net_score)
    overall_zh, overall_en = _STANCE_LABELS[overall_stance]

    compared = bool(statement_paragraphs)
    deltas: list[dict[str, str]] = []
    for key, (label_zh, label_en, _) in _TOPICS.items():
        known_zh = {
            cue
            for r in baseline[key]
            for cue in ([sp[0] for sp in r["split"]] + list(r["hits"].keys()))
        }
        for row in sorted(
            evidence[key],
            key=lambda r: (bool(r["split"]), bool(r["hits"]), _BREADTH_RANK.get(r["breadth"] or "", 0)),
            reverse=True,
        ):
            novel = [
                c
                for c in dict.fromkeys([sp[0] for sp in row["split"]] + list(row["hits"].keys()))
                if c not in known_zh
            ]
            if novel:
                deltas.append({
                    "topic": key,
                    "label_zh": label_zh,
                    "label_en": label_en,
                    "summary_zh": "纪要提及" + "、".join(novel[:3]) + ("，书面声明中未匹配到相同信号。" if compared else "。"),
                    "summary_en": f"Minutes add {', '.join(novel[:3])}" + (" beyond the written statement." if compared else "."),
                    "excerpt": row["text"],
                })
                break

    highlights_zh = [d["summary_zh"] for d in dimensions]
    highlights_en = [d["summary_en"] for d in dimensions]
    if vote["excerpt"]:
        highlights_zh.append(vote["summary_zh"])
        highlights_en.append(vote["summary_en"])

    return {
        "analysis_version": MINUTES_ANALYSIS_VERSION,
        "meeting_date": parsed.get("meeting_date"),
        "word_count": parsed.get("word_count", 0),
        "paragraph_count": parsed.get("paragraph_count", 0),
        "text_sha256": parsed.get("text_sha256", ""),
        "overall_stance": overall_stance,
        "overall_label_zh": overall_zh,
        "overall_label_en": overall_en,
        "net_score": net_score,
        "hawkish_hits": hawkish_hits,
        "dovish_hits": dovish_hits,
        "balance_hits": balance_hits,
        "vote": vote,
        "highlights_zh": highlights_zh,
        "highlights_en": highlights_en,
        "dimensions": dimensions,
        "statement_compared": compared,
        "delta_vs_statement": deltas,
    }


def _fetch_official_bytes(
    url: str,
    *,
    timeout: float = 20.0,
    opener: Callable[[Request, float], Any] | None = None,
) -> bytes:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in _ALLOWED_HOSTS:
        raise ValueError(f"Disallowed macro source host: {url}")
    req = Request(url, headers={"User-Agent": _DEFAULT_UA, "Accept": "*/*"})
    fn = opener or (lambda r, t: urlopen(r, timeout=t))
    with fn(req, timeout) as resp:
        final_url = resp.geturl() if hasattr(resp, "geturl") else url
        if urlparse(final_url).hostname not in _ALLOWED_HOSTS:
            raise ValueError(f"Redirected outside official macro hosts: {final_url}")
        return resp.read(15 * 1024 * 1024)


def _month_shift(day: date, delta_months: int) -> date:
    total = day.year * 12 + (day.month - 1) + delta_months
    y, m0 = divmod(total, 12)
    return date(y, m0 + 1, 1)


def _pdf_literal_text(stream: bytes) -> str:
    out: list[str] = []
    n = len(stream)
    i = 0
    in_array = False
    arr: list[str] = []
    escapes = {ord("n"): "\n", ord("r"): "\r", ord("t"): "\t", ord("b"): "\b", ord("f"): "\f"}
    while i < n:
        ch = stream[i]
        if ch == 91:
            in_array, arr = True, []
            i += 1
            continue
        if ch == 93 and in_array:
            in_array = False
            if arr:
                out.append("".join(arr))
            arr = []
            i += 1
            continue
        if ch != 40:
            i += 1
            continue
        i += 1
        depth = 1
        buf = bytearray()
        while i < n and depth > 0:
            c = stream[i]
            if c == 92 and i + 1 < n:
                nxt = stream[i + 1]
                if 48 <= nxt <= 55:
                    oct_end = min(n, i + 4)
                    oct_str = bytes(b for b in stream[i + 1 : oct_end] if 48 <= b <= 55)
                    buf.append(int(oct_str, 8) & 0xFF)
                    i += 1 + len(oct_str)
                    continue
                if nxt in escapes:
                    buf.append(ord(escapes[nxt]))
                elif nxt not in (10, 13):
                    buf.append(nxt)
                i += 2
                continue
            if c == 40:
                depth += 1
            elif c == 41:
                depth -= 1
                if depth == 0:
                    i += 1
                    break
            buf.append(c)
            i += 1
        piece = buf.decode("latin-1", errors="ignore")
        if in_array:
            arr.append(piece)
        else:
            out.append(piece)
    return " ".join(out)


def parse_omb_pfei_links(raw: bytes, years: Sequence[int]) -> dict[int, str]:
    wanted = {int(y) for y in years}
    text = raw.decode("utf-8-sig", errors="replace")
    found: dict[int, str] = {}
    for href in re.findall(r'href\s*=\s*["\']([^"\']+\.pdf)["\']', text, re.I):
        m = re.search(r"omb_pfei_schedule[^/]*?(20\d\d)\.pdf$", href, re.I)
        if not m:
            continue
        yr = int(m[1])
        if yr not in wanted or yr in found:
            continue
        resolved = urljoin(OMB_PFEI_URL, href)
        if urlparse(resolved).hostname in _ALLOWED_HOSTS:
            found[yr] = resolved
    return found


def parse_omb_pfei_pdf(raw: bytes, source_url: str = OMB_PFEI_URL) -> list[dict[str, Any]]:
    """Fallback parser for official OMB Principal Federal Economic Indicators PDF (CPI/NFP/PPI)."""
    bls_page: str | None = None
    year: int | None = None
    for match in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", raw, re.S):
        blob = match.group(1)
        data = None
        for cand in (blob, blob.rstrip(b"\r\n")):
            try:
                data = zlib.decompress(cand)
                break
            except zlib.error:
                continue
        if data is None or b"BT" not in data or (b"Tj" not in data and b"TJ" not in data):
            continue
        text = _pdf_literal_text(data)
        title = re.search(r"PRINCIPAL\s+FEDERAL\s+ECONOMIC\s+INDICATORS\s+FOR\s+(20\d\d)\b", text, re.I)
        if title and re.search(r"BUREAU\s+OF\s+LABOR\s+STATISTICS", text, re.I):
            bls_page, year = text, int(title[1])
            break
    if not bls_page or year is None:
        return []
    start = re.search(r"BUREAU\s+OF\s+LABOR\s+STATISTICS", bls_page, re.I).end()  # type: ignore[union-attr]
    end_m = re.search(r"(?:FEDERAL\s+RESERVE\s+BOARD|DEPT\s+AGENCY/INDICATORS)", bls_page[start:], re.I)
    section = bls_page[start : start + end_m.start()] if end_m else bls_page[start:]
    rows: list[dict[str, Any]] = []
    for family, label_re in (
        ("nfp", r"The\s+Employment\s+Situation"),
        ("ppi", r"Producer\s+Price\s+Index(?:es)?"),
        ("cpi", r"Consumer\s+Price\s+Index"),
    ):
        rm = re.search(
            label_re + r"(?:\s*\d+)?\s*\(\s*Data\s+are\s+for\s+previous\s+month\s*\)\s*"
            r"((?:(?:\d{1,2}|--)\s+){11}(?:\d{1,2}|--))\b",
            section,
            re.I,
        )
        if not rm:
            continue
        meta = _FAMILY_META[family]
        for month, tok in enumerate(rm[1].split(), 1):
            if tok == "--":
                continue
            try:
                rel_day = date(year, month, int(tok))
            except ValueError:
                continue
            period = _month_shift(date(year, month, 1), -1)
            rows.append({
                "event_id": f"{family}-{period.isoformat()}",
                "family": family,
                "tier": meta["tier"],
                "name_zh": meta["name_zh"],
                "name_en": meta["name_en"],
                "scheduled_date_et": rel_day.isoformat(),
                "time_et": "08:30 ET",
                "reference_period": period.strftime("%Y-%m"),
                "series_id": meta["series_id"],
                "summary_zh": meta["summary_zh"],
                "summary_en": meta["summary_en"],
                "source_url": source_url,
            })
    return rows


def sync_macro_calendar(
    data_dir: Path,
    *,
    today: date | None = None,
    timeout: float = 20.0,
    opener: Callable[[Request, float], Any] | None = None,
) -> dict[str, Any]:
    """Fetch official BLS/OMB/BEA/Fed calendars, latest FOMC statement diff, and FOMC Minutes into macro_calendar.json."""
    now_utc = datetime.now(UTC)
    ref_day = today or now_utc.astimezone(ET).date()
    window_start = ref_day - timedelta(days=90)
    window_end = ref_day + timedelta(days=180)
    warnings: list[str] = []
    collected: list[dict[str, Any]] = []
    fomc_events: list[dict[str, Any]] = []
    bls_ok = False

    for label, url, parser in (
        ("BLS ICS", BLS_ICS_URL, lambda b: parse_ics_events(b, BLS_ICS_URL)),
        ("BEA ICS", BEA_ICS_URL, lambda b: parse_ics_events(b, BEA_ICS_URL)),
        ("Fed FOMC Calendar", FED_CALENDAR_URL, parse_fomc_calendar_html),
    ):
        try:
            raw = _fetch_official_bytes(url, timeout=timeout, opener=opener)
            rows = parser(raw)
            if url == FED_CALENDAR_URL:
                fomc_events = rows
            if url == BLS_ICS_URL and rows:
                bls_ok = True
            collected.extend(rows)
        except (HTTPError, URLError, OSError, ValueError) as exc:
            warnings.append(f"{label} fetch failed: {exc}")

    # Automatic fallback to official US OMB PFEI PDF (statspolicy.gov) when BLS blocks automated ICS fetches
    if not bls_ok:
        try:
            omb_html = _fetch_official_bytes(OMB_PFEI_URL, timeout=timeout, opener=opener)
            years = sorted({window_start.year, ref_day.year, window_end.year})
            pdf_links = parse_omb_pfei_links(omb_html, years)
            omb_rows: list[dict[str, Any]] = []
            for yr, pdf_url in sorted(pdf_links.items()):
                try:
                    pdf_raw = _fetch_official_bytes(pdf_url, timeout=timeout, opener=opener)
                    omb_rows.extend(parse_omb_pfei_pdf(pdf_raw, source_url=pdf_url))
                except (HTTPError, URLError, OSError, ValueError) as exc:
                    warnings.append(f"OMB PFEI {yr} fetch failed: {exc}")
            if omb_rows:
                collected.extend(omb_rows)
                warnings = [w for w in warnings if not w.startswith("BLS ICS fetch failed")]
        except (HTTPError, URLError, OSError, ValueError) as exc:
            warnings.append(f"OMB PFEI fallback failed: {exc}")

    # Latest 2 released FOMC statements -> paragraph diff
    released_stmts = sorted(
        (
            e
            for e in fomc_events
            if e["family"] == "fomc_decision"
            and e.get("_has_statement_link")
            and e["scheduled_date_et"] <= ref_day.isoformat()
        ),
        key=lambda e: e["scheduled_date_et"],
    )[-2:]
    stmt_texts: dict[str, list[str]] = {}
    for ev in released_stmts:
        try:
            raw = _fetch_official_bytes(ev["source_url"], timeout=timeout, opener=opener)
            paras = parse_fomc_statement_html(raw)
            if paras:
                stmt_texts[ev["reference_period"]] = paras
        except (HTTPError, URLError, OSError, ValueError) as exc:
            warnings.append(f"FOMC statement {ev['reference_period']} fetch failed: {exc}")

    fomc_diff: dict[str, Any] | None = None
    stmt_dates = sorted(stmt_texts)
    if len(stmt_dates) >= 2:
        p_day, c_day = stmt_dates[-2], stmt_dates[-1]
        fomc_diff = build_fomc_statement_diff(p_day, stmt_texts[p_day], c_day, stmt_texts[c_day], as_of=ref_day)

    # Latest released FOMC Minutes -> zero-LLM 4-dimension structured analysis
    released_minutes = sorted(
        (
            e
            for e in fomc_events
            if e["family"] == "fomc_minutes"
            and e.get("_has_minutes_link")
            and e["scheduled_date_et"] <= ref_day.isoformat()
        ),
        key=lambda e: e["scheduled_date_et"],
    )
    fomc_minutes: dict[str, Any] | None = None
    if released_minutes:
        latest_min = released_minutes[-1]
        try:
            raw_min = _fetch_official_bytes(latest_min["source_url"], timeout=timeout, opener=opener)
            parsed_min = parse_fomc_minutes_html(raw_min, meeting_date=latest_min["reference_period"])
            if parsed_min["sections"]:
                analyzed = analyze_fomc_minutes(
                    parsed_min,
                    statement_paragraphs=stmt_texts.get(latest_min["reference_period"]),
                )
                analyzed.update({
                    "release_date": latest_min["scheduled_date_et"],
                    "published_at": f"{latest_min['scheduled_date_et']}T19:00:00Z",
                    "source_url": latest_min["source_url"],
                })
                fomc_minutes = analyzed
        except (HTTPError, URLError, OSError, ValueError) as exc:
            warnings.append(f"FOMC minutes {latest_min['reference_period']} fetch failed: {exc}")

    # Deduplicate and keep events within [-90d, +180d] window
    by_id: dict[str, dict[str, Any]] = {}
    for ev in collected:
        sched = date.fromisoformat(ev["scheduled_date_et"])
        if sched < window_start or sched > window_end:
            continue
        clean = {k: v for k, v in ev.items() if not k.startswith("_")}
        if "status" not in clean:
            clean["status"] = "released_complete" if sched < ref_day else "awaiting_release"
        if clean["status"] == "released_complete" and not clean.get("known_at"):
            clean["known_at"] = f"{clean['scheduled_date_et']}T19:00:00Z"
        by_id[clean["event_id"]] = clean

    events = sorted(by_id.values(), key=lambda e: (e["scheduled_date_et"], e["tier"], e["event_id"]))
    known_stamp = now_utc.isoformat().replace("+00:00", "Z") if now_utc.date() <= ref_day else f"{ref_day.isoformat()}T21:00:00Z"
    payload: dict[str, Any] = {
        "schema_version": 1,
        "as_of": ref_day.isoformat(),
        "known_at": known_stamp,
        "events": events,
        "fomc_diff": fomc_diff,
        "fomc_minutes": fomc_minutes,
        "warnings": warnings,
    }
    if not events and fomc_diff is None and fomc_minutes is None:
        raise RuntimeError(
            "Unable to fetch any macro calendar or FOMC data: " + ("; ".join(warnings) or "empty response")
        )

    data_dir.mkdir(parents=True, exist_ok=True)
    target = data_dir / "macro_calendar.json"
    tmp = data_dir / ".macro_calendar.json.tmp"
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    tmp.replace(target)
    return {
        "path": str(target),
        "event_count": len(events),
        "has_fomc_diff": fomc_diff is not None,
        "fomc_minutes_meeting": fomc_minutes["meeting_date"] if fomc_minutes else None,
        "warnings": warnings,
    }
