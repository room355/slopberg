"""Offline unit tests for public BLS/BEA/Fed macro calendar, FOMC diff, and FOMC Minutes sync."""

from __future__ import annotations

from datetime import date
import io
import json
from pathlib import Path
import tempfile
import unittest

from slopberg.core.config import SlopbergConfig
from slopberg.core.privacy import PrivacyMode
from slopberg.mcp import McpContext
from slopberg.providers.local import LocalCompositeProvider
from slopberg.providers.macro_public import (
    BEA_ICS_URL,
    BLS_ICS_URL,
    FED_CALENDAR_URL,
    analyze_fomc_minutes,
    parse_fomc_calendar_html,
    parse_fomc_minutes_html,
    parse_fomc_statement_html,
    parse_ics_events,
    sync_macro_calendar,
)
from slopberg.signals import EngineRegistry
from slopberg.web.server import WebApp


BLS_ICS = b"""BEGIN:VCALENDAR
BEGIN:VEVENT
SUMMARY:Consumer Price Index for December 2026
DTSTART;TZID=America/New_York:20270113T083000
DESCRIPTION:Consumer Price Index for December 2026
END:VEVENT
BEGIN:VEVENT
SUMMARY:The Employment Situation for December 2026
DTSTART;TZID=America/New_York:20270108T083000
END:VEVENT
END:VCALENDAR
"""

BEA_ICS = b"""BEGIN:VCALENDAR
BEGIN:VEVENT
SUMMARY:Personal Income and Outlays, November 2026
DTSTART;TZID=America/New_York:20261223T083000
END:VEVENT
BEGIN:VEVENT
SUMMARY:Gross Domestic Product (Advance Estimate), 4th Quarter 2026
DTSTART;TZID=America/New_York:20270128T083000
END:VEVENT
END:VCALENDAR
"""

FED_CAL = b"""<html><body>
<h4>2026 FOMC Meetings</h4>
<div>October</div><div>27-28</div>
<a href="/newsevents/pressreleases/monetary20261028a.htm">Statement</a>
<a href="/monetarypolicy/fomcminutes20261028.htm">HTML</a> (Released November 18, 2026)
<div>December</div><div>8-9</div>
<a href="/newsevents/pressreleases/monetary20261209a.htm">Statement</a>
<a href="/monetarypolicy/fomcminutes20261209.htm">HTML</a> (Released December 30, 2026)
<h4>2027 FOMC Meetings</h4>
<div>January</div><div>26-27</div>
</body></html>
"""

STMT_OCT = b"""<html><body><div id="article">
<p>Recent indicators suggest that economic activity has continued to expand at a solid pace.</p>
<p>Inflation remains somewhat elevated relative to the Committee's 2 percent objective.</p>
<p>The Committee decided to maintain the target range for the federal funds rate at 3-3/4 to 4 percent.</p>
</div></body></html>"""

STMT_DEC = b"""<html><body><div id="article">
<p>Recent indicators suggest that economic activity has continued to expand at a solid pace.</p>
<p>Inflation remains elevated relative to the Committee's 2 percent objective.</p>
<p>The Committee decided to raise the target range for the federal funds rate by 1/4 percentage point to 4 to 4-1/4 percent.</p>
</div></body></html>"""

MINUTES_DEC = b"""<html><body><div id="article">
<h2>Minutes of the Federal Open Market Committee</h2>
<h3>Developments in Financial Markets and Open Market Operations</h3>
<p>Equity prices declined amid an ongoing reassessment of downside risks to technology-sector firms' earnings growth.</p>
<p>The median respondent expected three policy rate reductions over 2028 and 2029.</p>
<p>Higher repurchase agreement (repo) rates prompted significant usage of standing repo (SRP) operations.</p>
<h3>Policymakers' Discussion of Current Conditions, the Economic Outlook, and Monetary Policy Considerations</h3>
<p>Almost all participants viewed inflation risks as elevated and tilted to the upside.</p>
<p>Participants observed that inflation remained elevated and that economic activity had continued to expand at a strong pace.</p>
<p>In their consideration of monetary policy at this meeting, all participants supported raising the target range for the federal funds rate 1/4 percentage point.</p>
<p>Almost all participants judged that policy firming was necessary under their modal outlooks.</p>
<h3>Committee Policy Actions</h3>
<p>All members agreed to reaffirm the policy of maintaining ample reserves in the banking system.</p>
<p>Voting against this action: None.</p>
</div></body></html>"""


class _FakeResp(io.BytesIO):
    def __init__(self, body: bytes, url: str) -> None:
        super().__init__(body)
        self._url = url

    def geturl(self) -> str:
        return self._url


class TestMacroPublic(unittest.TestCase):
    def test_ics_and_fomc_parsers(self) -> None:
        bls = parse_ics_events(BLS_ICS, BLS_ICS_URL)
        self.assertEqual([e["family"] for e in bls], ["cpi", "nfp"])
        self.assertEqual(bls[0]["scheduled_date_et"], "2027-01-13")
        bea = parse_ics_events(BEA_ICS, BEA_ICS_URL)
        self.assertEqual([e["family"] for e in bea], ["pce", "gdp_advance"])
        fed = parse_fomc_calendar_html(FED_CAL)
        self.assertTrue(any(e["event_id"] == "fomc_decision-2026-12-09" and e["status"] == "released_complete" for e in fed))
        self.assertTrue(any(e["event_id"] == "fomc_minutes-2026-12-09" and e["scheduled_date_et"] == "2026-12-30" for e in fed))
        self.assertTrue(any(e["event_id"] == "fomc_decision-2027-01-27" and e["status"] == "awaiting_release" for e in fed))

    def test_fomc_minutes_2026_heading_and_desk_isolation(self) -> None:
        parsed = parse_fomc_minutes_html(MINUTES_DEC, meeting_date="2026-12-09")
        stmt = parse_fomc_statement_html(STMT_DEC)
        res = analyze_fomc_minutes(parsed, statement_paragraphs=stmt)
        self.assertEqual(res["overall_stance"], "hawkish")
        self.assertEqual(res["vote"]["unanimous"], True)
        self.assertEqual(res["vote"]["dissent_count"], 0)
        dims = {d["key"]: d for d in res["dimensions"]}
        self.assertEqual(dims["inflation"]["stance"], "hawkish")
        self.assertEqual(dims["inflation"]["breadth"], "普遍共识")
        self.assertIn("Almost all participants viewed inflation risks", dims["inflation"]["excerpts"][0]["text"])
        self.assertNotIn("Equity prices", str(dims["inflation"]["excerpts"]))
        self.assertEqual(dims["rate_path_dissent"]["dovish_hits"], 0)
        self.assertEqual(dims["balance_sheet_liquidity"]["status"], "matched")

    def test_sync_macro_calendar_and_pit_gating_in_web_terminal(self) -> None:
        fixtures = {
            BLS_ICS_URL: BLS_ICS,
            BEA_ICS_URL: BEA_ICS,
            FED_CALENDAR_URL: FED_CAL,
            "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261028a.htm": STMT_OCT,
            "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261209a.htm": STMT_DEC,
            "https://www.federalreserve.gov/monetarypolicy/fomcminutes20261209.htm": MINUTES_DEC,
        }

        def opener(req, timeout):
            url = req.full_url
            if url not in fixtures:
                raise OSError(f"unexpected url {url}")
            return _FakeResp(fixtures[url], url)

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            result = sync_macro_calendar(data_dir, today=date(2026, 12, 30), opener=opener)
            self.assertGreaterEqual(result["event_count"], 6)
            self.assertTrue(result["has_fomc_diff"])
            self.assertEqual(result["fomc_minutes_meeting"], "2026-12-09")

            # Seed minimal local price/macro files so LocalDirectoryProvider resolves sessions
            (data_dir / "prices").mkdir()
            (data_dir / "prices" / "SPY.json").write_text(json.dumps({
                "bars": [
                    {"date": "2026-12-28", "open": 600, "high": 605, "low": 599, "close": 604, "volume": 1000, "known_at": "2026-12-28T21:00:00Z"},
                    {"date": "2026-12-30", "open": 604, "high": 608, "low": 603, "close": 607, "volume": 1000, "known_at": "2026-12-30T21:00:00Z"},
                ]
            }))
            cfg = SlopbergConfig(privacy_mode=PrivacyMode.RESEARCH)
            provider = LocalCompositeProvider(data_dir)
            ctx = McpContext.build(config=cfg, provider=provider, registry=EngineRegistry.discover())
            app = WebApp(ctx)

            # On 2026-12-30, FOMC Minutes released 2026-12-30 are visible
            st, _, raw = app.dispatch("GET", "/api/terminal/macro?as_of=2026-12-30")
            self.assertEqual(st, 200)
            doc = json.loads(raw.decode("utf-8"))
            self.assertIsNotNone(doc["fomc_minutes"])
            self.assertEqual(doc["fomc_minutes"]["meeting_date"], "2026-12-09")
            self.assertIsNotNone(doc["fomc_diff"])
            self.assertTrue(any(e["family"] == "cpi" for e in doc["calendar"]))

            # Strict PIT check: on 2026-12-28 (before Dec 30 release), Dec 30 FOMC Minutes MUST NOT leak!
            st_early, _, raw_early = app.dispatch("GET", "/api/terminal/macro?as_of=2026-12-28")
            self.assertEqual(st_early, 200)
            doc_early = json.loads(raw_early.decode("utf-8"))
            self.assertIsNone(doc_early["fomc_minutes"])

            # Onboarding detects macro_calendar.json as ready
            st_onb, _, raw_onb = app.dispatch("GET", "/api/terminal/onboarding")
            self.assertEqual(st_onb, 200)
            onb = json.loads(raw_onb.decode("utf-8"))
            macro_step = next(s for s in onb["steps"] if s["id"] == "macro_liquidity")
            self.assertIn("macro_calendar.json ✓", macro_step["status_detail_zh"])
            self.assertTrue(any("--macro-calendar" in c["code"] for c in macro_step["commands"]))


if __name__ == "__main__":
    unittest.main()
