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
    BUYBACKS_URL,
    DTS_TGA_URL,
    MSPD_T1_URL,
    MSPD_T3_URL,
    NYFED_BGCR_URL,
    NYFED_EFFR_URL,
    NYFED_RP_URL,
    NYFED_SOFR_URL,
    NYFED_SOMA_URL,
    NYFED_TGCR_URL,
    NYFED_TSY_OPS_URL,
    TREASURYDIRECT_UPCOMING_URL,
    parse_dts_cash_ledger,
    parse_dts_tga,
    parse_fed_h41_ddp_csv,
    parse_mspd_bills_share,
    parse_mspd_stock_structure,
    parse_nyfed_rate_details,
    parse_nyfed_ref_rates,
    parse_nyfed_rp_ops,
    parse_nyfed_soma,
    parse_nyfed_tsy_ops,
    parse_treasury_buybacks,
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

    def test_enriched_7tab_parsers_and_fomc_diff_hydration(self) -> None:
        sofr_rich = {
            "refRates": [
                {
                    "type": "SOFR", "effectiveDate": "2026-12-29", "percentRate": 4.21,
                    "percentPercentile1": 4.16, "percentPercentile25": 4.19,
                    "percentPercentile75": 4.27, "percentPercentile99": 4.30, "volumeInBillions": 3277,
                }
            ]
        }
        effr_rich = {
            "refRates": [
                {
                    "type": "EFFR", "effectiveDate": "2026-12-29", "percentRate": 4.14,
                    "percentPercentile1": 4.11, "percentPercentile25": 4.13,
                    "percentPercentile75": 4.15, "percentPercentile99": 4.20,
                    "targetRateFrom": 4.0, "targetRateTo": 4.25, "volumeInBillions": 105,
                }
            ]
        }
        tgcr_rich = {"refRates": [{"type": "TGCR", "effectiveDate": "2026-12-29", "percentRate": 4.19, "percentPercentile99": 4.23, "volumeInBillions": 1281}]}
        bgcr_rich = {"refRates": [{"type": "BGCR", "effectiveDate": "2026-12-29", "percentRate": 4.19, "percentPercentile99": 4.25, "volumeInBillions": 1308}]}
        soma_raw = {
            "soma": {
                "summary": [
                    {"asOfDate": "2026-09-23", "total": "6420000000000", "bills": "550000000000", "notesbonds": "3620000000000", "tips": "280000000000", "frn": "22000000000", "tipsInflationCompensation": "108000000000", "mbs": "1890000000000"},
                    {"asOfDate": "2026-11-25", "total": "6390000000000", "bills": "580000000000", "notesbonds": "3600000000000", "tips": "280000000000", "frn": "22000000000", "tipsInflationCompensation": "109000000000", "mbs": "1870000000000"},
                    {"asOfDate": "2026-12-23", "total": "6373666000000", "bills": "605904900000", "notesbonds": "3595906200000", "tips": "279614100000", "frn": "22873000000", "tipsInflationCompensation": "109484000000", "mbs": "1859728400000"},
                ]
            }
        }
        tsy_ops_raw = {
            "treasury": {
                "auctions": [
                    {
                        "operationDate": "2026-12-21", "settlementDate": "2026-12-22",
                        "operationType": "Outright Bill Purchase", "maturityRangeStart": "2027-01-21",
                        "maturityRangeEnd": "2027-04-15", "totalParAmtSubmitted": "41356000000",
                        "totalParAmtAccepted": "4199000000",
                    }
                ]
            }
        }
        buybacks_raw = {
            "data": [
                {
                    "operation_date": "2026-12-22", "settlement_date": "2026-12-23",
                    "operation_type": "Liquidity Support", "security_type": "Nominal Coupons",
                    "maturity_bucket": "10Y to 20Y", "max_par_amt_redeemed": "6000000000",
                    "total_par_amt_offered": "74103000000", "total_par_amt_accepted": "6000000000",
                }
            ]
        }
        dts_ledger_raw = {
            "data": [
                {"record_date": "2026-12-29", "account_type": "Treasury General Account (TGA) Opening Balance", "open_today_bal": "947561"},
                {"record_date": "2026-12-29", "account_type": "Total TGA Deposits (Table II)", "open_today_bal": "295595"},
                {"record_date": "2026-12-29", "account_type": "Total TGA Withdrawals (Table II) (-)", "open_today_bal": "329211"},
                {"record_date": "2026-12-29", "account_type": "Treasury General Account (TGA) Closing Balance", "open_today_bal": "913945"},
            ]
        }
        mspd_full_raw = {
            "data": [
                {"record_date": "2026-11-30", "security_type_desc": "Marketable", "security_class_desc": "Bills", "total_mil_amt": "7608574.84"},
                {"record_date": "2026-11-30", "security_type_desc": "Marketable", "security_class_desc": "Notes", "total_mil_amt": "16420171.46"},
                {"record_date": "2026-11-30", "security_type_desc": "Marketable", "security_class_desc": "Bonds", "total_mil_amt": "5592216.25"},
                {"record_date": "2026-11-30", "security_type_desc": "Marketable", "security_class_desc": "Treasury Inflation-Protected Securities", "total_mil_amt": "2190536.26"},
                {"record_date": "2026-11-30", "security_type_desc": "Marketable", "security_class_desc": "Floating Rate Notes", "total_mil_amt": "682803.58"},
                {"record_date": "2026-11-30", "security_type_desc": "Total Marketable", "security_class_desc": "_", "total_mil_amt": "32497893.35"},
            ]
        }

        self.assertEqual(parse_nyfed_rate_details(sofr_rich, "SOFR")["2026-12-29"]["p99"], 4.30)
        soma = parse_nyfed_soma(soma_raw, ref_iso="2026-12-30")
        self.assertIsNotNone(soma)
        self.assertEqual(soma["as_of"], "2026-12-23")
        self.assertEqual(len(soma["components"]), 4)
        self.assertAlmostEqual(soma["components"][0]["d30_b"], -16.33, places=1)

        ops = parse_nyfed_tsy_ops(tsy_ops_raw, ref_day=date(2026, 12, 30))
        self.assertAlmostEqual(ops["accepted_30d_b"], 4.199, places=3)
        bb = parse_treasury_buybacks(buybacks_raw, ref_day=date(2026, 12, 30))
        self.assertAlmostEqual(bb["accepted_30d_b"], 6.0, places=2)
        ledger = parse_dts_cash_ledger(dts_ledger_raw)
        self.assertEqual(len(ledger), 1)
        self.assertAlmostEqual(ledger[0]["residual_b"], 0.0, places=3)
        stock = parse_mspd_stock_structure(mspd_full_raw)
        self.assertIsNotNone(stock)
        self.assertEqual(stock["bills_band_position"], "above")
        self.assertEqual(len(stock["components"]), 6)

        h41_csv = (
            "Series Description,Reserves Wed,Reserves Avg\n"
            "Unit:,Millions,Millions\n"
            "Multiplier:,1,1\n"
            "Currency:,USD,USD\n"
            "Unique Identifier:,A,B\n"
            "Time Period,RESH4R_N.WW,RESH4R_XAW_N.WW\n"
            "2026-12-16,2919473,2995713\n"
            "2026-12-23,3006153,2950373\n"
        ).encode("utf-8")
        ddp = parse_fed_h41_ddp_csv(h41_csv, {"RESH4R_N.WW": "reserves_wed", "RESH4R_XAW_N.WW": "reserves_avg"}, end_iso="2026-12-30")
        self.assertAlmostEqual(ddp["reserves_wed"]["2026-12-23"], 3006.153, places=3)
        self.assertAlmostEqual(ddp["reserves_avg"]["2026-12-23"], 2950.373, places=3)

        def opener(req, timeout):
            url = req.full_url
            if url.startswith(NYFED_SOFR_URL):
                return _FakeResp(sofr_rich, url)
            if url.startswith(NYFED_EFFR_URL):
                return _FakeResp(effr_rich, url)
            if url.startswith(NYFED_TGCR_URL):
                return _FakeResp(tgcr_rich, url)
            if url.startswith(NYFED_BGCR_URL):
                return _FakeResp(bgcr_rich, url)
            if url.startswith(NYFED_RP_URL):
                return _FakeResp(RP_FIXTURE, url)
            if url.startswith(NYFED_SOMA_URL):
                return _FakeResp(soma_raw, url)
            if url.startswith(NYFED_TSY_OPS_URL):
                return _FakeResp(tsy_ops_raw, url)
            if url.startswith(DTS_TGA_URL):
                return _FakeResp(dts_ledger_raw, url)
            if url.startswith(TREASURYDIRECT_UPCOMING_URL):
                return _FakeResp([], url)
            if url.startswith(AUCTIONS_URL):
                return _FakeResp(AUCTIONS_FIXTURE, url)
            if url.startswith(BUYBACKS_URL):
                return _FakeResp(buybacks_raw, url)
            if url.startswith(MSPD_T1_URL):
                return _FakeResp(mspd_full_raw, url)
            if url.startswith(MSPD_T3_URL):
                return _FakeResp(MSPD_T3_FIXTURE, url)
            raise OSError(f"unexpected url {url}")

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            # Add macro_calendar.json with fomc_diff to verify hydration into policy tab
            (data_dir / "macro_calendar.json").write_text(json.dumps({
                "as_of": "2026-12-30",
                "events": [],
                "fomc_diff": {
                    "prev_meeting": "2026-10-28",
                    "curr_meeting": "2026-12-09",
                    "as_of": "2026-12-09",
                    "paragraphs": [{"status": "added", "text": "Target range lowered."}],
                },
            }))
            sync_liquidity_snapshot(data_dir, today=date(2026, 12, 30), opener=opener, fred_client=_FakeFred())  # type: ignore[arg-type]
            (data_dir / "prices").mkdir()
            (data_dir / "prices" / "SPY.json").write_text(json.dumps({
                "bars": [{"date": "2026-12-30", "open": 604, "high": 608, "low": 603, "close": 607, "volume": 1000, "known_at": "2026-12-30T21:00:00Z"}]
            }))
            cfg = SlopbergConfig(privacy_mode=PrivacyMode.RESEARCH)
            ctx = McpContext.build(config=cfg, provider=LocalCompositeProvider(data_dir), registry=EngineRegistry.discover())
            app = WebApp(ctx)
            st, _, raw = app.dispatch("GET", "/api/terminal/liquidity?as_of=2026-12-30")
            self.assertEqual(st, 200)
            doc = json.loads(raw.decode("utf-8"))
            self.assertIn("overview_4w", doc)
            self.assertIn("reserves_detail", doc)
            self.assertIn("policy", doc)
            self.assertIn("coverage", doc)
            self.assertEqual(doc["policy"]["fomc_diff"]["curr_meeting"], "2026-12-09")
            self.assertEqual(doc["funding"]["segments"]["latest"]["sofr_bgcr_bp"], 2.0)
            self.assertEqual(len(doc["reserves_detail"]["dts_ledger"]), 1)
            self.assertEqual(len(doc["policy"]["stock_structure"]["components"]), 6)
            self.assertEqual(len(doc["coverage"]["feeds"]), 11)


if __name__ == "__main__":
    unittest.main()
