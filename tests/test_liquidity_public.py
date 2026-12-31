"""Offline unit tests for public NY Fed, Treasury Fiscal Data & FRED liquidity collector."""

from __future__ import annotations

from datetime import date, datetime, timezone
import io
import json
from pathlib import Path
import tempfile
import unittest

from slopberg.core.config import SlopbergConfig
from slopberg.core.privacy import PrivacyMode
from slopberg.mcp import McpContext
from slopberg.providers.base import MacroPoint
from slopberg.providers.liquidity_public import (
    AUCTIONS_URL,
    DTS_TGA_URL,
    MSPD_T1_URL,
    MSPD_T3_URL,
    NYFED_EFFR_URL,
    NYFED_RP_URL,
    NYFED_SOFR_URL,
    TREASURYDIRECT_UPCOMING_URL,
    parse_dts_tga,
    parse_mspd_bills_share,
    parse_nyfed_ref_rates,
    parse_nyfed_rp_ops,
    parse_treasury_settlements,
    sync_liquidity_snapshot,
)
from slopberg.providers.local import LocalCompositeProvider
from slopberg.signals import EngineRegistry
from slopberg.web.server import WebApp


class _FakeResp(io.BytesIO):
    def __init__(self, obj: dict, url: str) -> None:
        super().__init__(json.dumps(obj).encode("utf-8"))
        self._url = url

    def geturl(self) -> str:
        return self._url


class _FakeFred:
    def __init__(self) -> None:
        ka = datetime(2026, 12, 29, 21, 0, tzinfo=timezone.utc)
        self._data = {
            "WALCL": [
                MacroPoint(series_id="WALCL", observation_date=date(2026, 12, 16), value=6880000.0, unit="M", known_at=ka),
                MacroPoint(series_id="WALCL", observation_date=date(2026, 12, 23), value=6895000.0, unit="M", known_at=ka),
            ],
            "WRBWFRBL": [
                MacroPoint(series_id="WRBWFRBL", observation_date=date(2026, 12, 16), value=2920000.0, unit="M", known_at=ka),
                MacroPoint(series_id="WRBWFRBL", observation_date=date(2026, 12, 23), value=3006000.0, unit="M", known_at=ka),
            ],
            "WCURCIR": [
                MacroPoint(series_id="WCURCIR", observation_date=date(2026, 12, 16), value=2350.0, unit="B", known_at=ka),
                MacroPoint(series_id="WCURCIR", observation_date=date(2026, 12, 23), value=2355.0, unit="B", known_at=ka),
            ],
            "IORB": [
                MacroPoint(series_id="IORB", observation_date=date(2026, 12, 29), value=4.15, unit="%", known_at=ka),
            ],
        }

    def fetch_series(self, series_id: str):
        return tuple(self._data.get(series_id, ()))


SOFR_FIXTURE = {
    "refRates": [
        {"type": "SOFR", "effectiveDate": "2026-12-28", "percentRate": 4.21},
        {"type": "SOFR", "effectiveDate": "2026-12-29", "percentRate": 4.22},
    ]
}
EFFR_FIXTURE = {
    "refRates": [
        {"type": "EFFR", "effectiveDate": "2026-12-28", "percentRate": 4.15},
        {"type": "EFFR", "effectiveDate": "2026-12-29", "percentRate": 4.15},
    ]
}
RP_FIXTURE = {
    "repo": {
        "operations": [
            {"operationType": "Reverse Repo", "term": "Overnight", "operationDate": "2026-12-28", "totalAmtAccepted": 38500000000},
            {"operationType": "Reverse Repo", "term": "Overnight", "operationDate": "2026-12-29", "totalAmtAccepted": 32400000000},
            {"operationType": "Repo", "term": "Overnight", "operationDate": "2026-12-29", "totalAmtAccepted": 0},
        ]
    }
}
DTS_FIXTURE = {
    "data": [
        {"record_date": "2026-12-22", "account_type": "Treasury General Account (TGA) Closing Balance", "open_today_bal": "740000"},
        {"record_date": "2026-12-29", "account_type": "Treasury General Account (TGA) Closing Balance", "open_today_bal": "785000"},
    ]
}
AUCTIONS_FIXTURE = {
    "data": [
        {"issue_date": "2027-01-02", "security_type": "Bill", "offering_amt": "95000000000"},
        {"issue_date": "2027-01-15", "security_type": "Note", "total_accepted": "58000000000"},
    ]
}
MSPD_T1_FIXTURE = {
    "data": [
        {"record_date": "2026-11-30", "security_type_desc": "Bills", "total_mil_amt": "6500000"},
        {"record_date": "2026-11-30", "security_type_desc": "Total Marketable", "total_mil_amt": "28000000"},
    ]
}
MSPD_T3_FIXTURE = {
    "data": [
        {"maturity_date": "2027-01-02", "security_type_desc": "Bills", "total_mil_amt": "82000"},
        {"maturity_date": "2027-01-15", "security_type_desc": "Notes", "total_mil_amt": "42000"},
    ]
}


class TestLiquidityPublic(unittest.TestCase):
    def test_individual_parsers(self) -> None:
        self.assertEqual(parse_nyfed_ref_rates(SOFR_FIXTURE, "SOFR")["2026-12-29"], 4.22)
        rrp, srf = parse_nyfed_rp_ops(RP_FIXTURE)
        self.assertAlmostEqual(rrp["2026-12-29"], 32.4, places=2)
        self.assertEqual(srf["2026-12-29"], 0.0)
        self.assertAlmostEqual(parse_dts_tga(DTS_FIXTURE)["2026-12-29"], 785.0, places=2)
        rec_date, share = parse_mspd_bills_share(MSPD_T1_FIXTURE)
        self.assertEqual(rec_date, "2026-11-30")
        self.assertAlmostEqual(share, 23.21, places=1)
        settlements = parse_treasury_settlements(
            AUCTIONS_FIXTURE, MSPD_T3_FIXTURE, start_day=date(2026, 12, 30), end_day=date(2027, 3, 30)
        )
        self.assertEqual(len(settlements), 2)
        self.assertAlmostEqual(settlements[0]["net_settlement_b"], 13.0, places=2)

    def test_sync_liquidity_and_web_terminal_end_to_end(self) -> None:
        def opener(req, timeout):
            url = req.full_url
            if url.startswith(NYFED_SOFR_URL):
                return _FakeResp(SOFR_FIXTURE, url)
            if url.startswith(NYFED_EFFR_URL):
                return _FakeResp(EFFR_FIXTURE, url)
            if url.startswith(NYFED_RP_URL):
                return _FakeResp(RP_FIXTURE, url)
            if url.startswith(DTS_TGA_URL):
                return _FakeResp(DTS_FIXTURE, url)
            if url.startswith(TREASURYDIRECT_UPCOMING_URL):
                return _FakeResp([], url)
            if url.startswith(AUCTIONS_URL):
                return _FakeResp(AUCTIONS_FIXTURE, url)
            if url.startswith(MSPD_T1_URL):
                return _FakeResp(MSPD_T1_FIXTURE, url)
            if url.startswith(MSPD_T3_URL):
                return _FakeResp(MSPD_T3_FIXTURE, url)
            raise OSError(f"unexpected url {url}")

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            res = sync_liquidity_snapshot(
                data_dir,
                today=date(2026, 12, 30),
                opener=opener,
                fred_client=_FakeFred(),  # type: ignore[arg-type]
            )
            self.assertEqual(res["regime"], "watch")
            self.assertEqual(res["rules_count"], 7)
            self.assertEqual(res["settlements_count"], 2)
            self.assertEqual(res["funding_days"], 2)

            (data_dir / "prices").mkdir()
            (data_dir / "prices" / "SPY.json").write_text(json.dumps({
                "bars": [
                    {"date": "2026-12-28", "open": 600, "high": 605, "low": 599, "close": 604, "volume": 1000, "known_at": "2026-12-28T21:00:00Z"},
                    {"date": "2026-12-30", "open": 604, "high": 608, "low": 603, "close": 607, "volume": 1000, "known_at": "2026-12-30T21:00:00Z"},
                ]
            }))
            cfg = SlopbergConfig(privacy_mode=PrivacyMode.RESEARCH)
            ctx = McpContext.build(config=cfg, provider=LocalCompositeProvider(data_dir), registry=EngineRegistry.discover())
            app = WebApp(ctx)

            # On 2026-12-30, all 5 Liquidity Monitor sections are served cleanly!
            st, _, raw = app.dispatch("GET", "/api/terminal/liquidity?as_of=2026-12-30")
            self.assertEqual(st, 200)
            doc = json.loads(raw.decode("utf-8"))
            self.assertEqual(len(doc["forward_weeks"]), 8)
            self.assertEqual(len(doc["balance_sheet"]), 5)
            self.assertEqual(len(doc["rules"]), 7)
            self.assertEqual(len(doc["settlements"]), 2)
            self.assertAlmostEqual(doc["funding"]["sofr_effr_bp"], 7.0, places=2)

            # Strict PIT check: on 2026-12-28 (before liquidity.json as_of 2026-12-30), payload MUST NOT leak!
            st_early, _, raw_early = app.dispatch("GET", "/api/terminal/liquidity?as_of=2026-12-28")
            self.assertEqual(st_early, 200)
            doc_early = json.loads(raw_early.decode("utf-8"))
            self.assertEqual(doc_early["forward_weeks"], [])

            # Onboarding detects liquidity.json as ready & includes --liquidity command
            st_onb, _, raw_onb = app.dispatch("GET", "/api/terminal/onboarding")
            self.assertEqual(st_onb, 200)
            onb = json.loads(raw_onb.decode("utf-8"))
            macro_step = next(s for s in onb["steps"] if s["id"] == "macro_liquidity")
            self.assertIn("liquidity.json ✓", macro_step["status_detail_zh"])
            self.assertTrue(any("--liquidity" in c["code"] for c in macro_step["commands"]))


if __name__ == "__main__":
    unittest.main()
