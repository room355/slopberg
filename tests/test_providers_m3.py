"""Tests for M3 real-world providers: CSV FIFO ledger, Yahoo/FRED/SEC parsers, and LocalCompositeProvider."""

from __future__ import annotations

from datetime import date, datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest

from slopberg.core.config import SlopbergConfig, load_config
from slopberg.core.instruments import AssetClass, CycleBucket, Instrument, InstrumentCatalog
from slopberg.core.pit import Bar, close_cutoff
from slopberg.core.privacy import PrivacyMode
from slopberg.mcp import McpContext, call_tool
from slopberg.providers import (
    FredMacroClient,
    LocalCompositeProvider,
    SecEdgarClient,
    YahooPriceClient,
    build_portfolio_history,
    build_portfolio_snapshot,
    create_provider,
    load_transactions_csv,
    parse_fred_csv,
    parse_sec_company_facts,
    parse_yahoo_chart_json,
    reconstruct_fifo_lots,
    save_bars_json,
    save_fundamentals_json,
    save_macro_json,
)
from slopberg.signals.registry import EngineRegistry
from slopberg.signals.runner import SignalRunner


class TestCsvLedger(unittest.TestCase):
    def _sample_bars(self) -> dict[str, tuple[Bar, ...]]:
        return {
            "AAA": (
                Bar(date(2025, 1, 2), 100.0, 101.0, 99.0, 100.0, 1000.0, close_cutoff(date(2025, 1, 2))),
                Bar(date(2025, 1, 3), 100.0, 112.0, 100.0, 110.0, 1200.0, close_cutoff(date(2025, 1, 3))),
                Bar(date(2025, 1, 6), 110.0, 122.0, 109.0, 120.0, 1400.0, close_cutoff(date(2025, 1, 6))),
            ),
            "SPY": (
                Bar(date(2025, 1, 2), 500.0, 502.0, 498.0, 500.0, 5000.0, close_cutoff(date(2025, 1, 2))),
                Bar(date(2025, 1, 3), 500.0, 506.0, 499.0, 505.0, 5100.0, close_cutoff(date(2025, 1, 3))),
                Bar(date(2025, 1, 6), 505.0, 512.0, 504.0, 510.0, 5200.0, close_cutoff(date(2025, 1, 6))),
            ),
        }

    def test_fifo_lots_and_privacy_tiers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "trades.csv"
            csv_path.write_text(
                "trade_date,symbol,action,quantity,price,fees,currency,note\n"
                "2025-01-02,AAA,buy,10,100.0,0,USD,Lot 1\n"
                "2025-01-03,AAA,buy,10,110.0,0,USD,Lot 2\n"
                "2025-01-06,AAA,sell,5,120.0,0,USD,Trim FIFO\n",
                encoding="utf-8",
            )
            txs = load_transactions_csv(csv_path)
            self.assertEqual(len(txs), 3)

            # On Jan 3 (before Jan 6 sell): 20 shares, avg cost 105.0
            lots_jan3 = reconstruct_fifo_lots(txs, as_of=date(2025, 1, 3), cutoff_instant=close_cutoff(date(2025, 1, 3)))
            self.assertAlmostEqual(lots_jan3["AAA"][0], 20.0)
            self.assertAlmostEqual(lots_jan3["AAA"][1], 105.0)

            # On Jan 6 (after FIFO sell of 5 from $100 lot): 5@$100 + 10@$110 -> avg cost 106.6667
            lots_jan6 = reconstruct_fifo_lots(txs, as_of=date(2025, 1, 6), cutoff_instant=close_cutoff(date(2025, 1, 6)))
            self.assertAlmostEqual(lots_jan6["AAA"][0], 15.0)
            self.assertAlmostEqual(lots_jan6["AAA"][1], (5 * 100.0 + 10 * 110.0) / 15.0, places=4)

            catalog = InstrumentCatalog([Instrument("AAA", AssetClass.EQUITY, "Tech", CycleBucket.GROWTH_TECH)])
            bars = self._sample_bars()

            # Privacy tiers: RESEARCH -> None; ANALYTICS -> weights only; PERSONAL -> full values
            self.assertIsNone(
                build_portfolio_snapshot(
                    txs, bars, catalog, as_of=date(2025, 1, 6), cutoff_instant=close_cutoff(date(2025, 1, 6)), privacy_mode=PrivacyMode.RESEARCH
                )
            )
            ana = build_portfolio_snapshot(
                txs, bars, catalog, as_of=date(2025, 1, 6), cutoff_instant=close_cutoff(date(2025, 1, 6)), privacy_mode=PrivacyMode.ANALYTICS
            )
            self.assertIsNotNone(ana)
            assert ana is not None
            self.assertIsNone(ana.total_value)
            self.assertEqual(ana.positions[0].weight, 1.0)
            self.assertIsNone(ana.positions[0].market_value)

            pers = build_portfolio_snapshot(
                txs, bars, catalog, as_of=date(2025, 1, 6), cutoff_instant=close_cutoff(date(2025, 1, 6)), privacy_mode=PrivacyMode.PERSONAL
            )
            assert pers is not None
            self.assertAlmostEqual(pers.total_value or 0.0, 15.0 * 120.0, places=2)
            self.assertAlmostEqual(pers.total_cost_basis or 0.0, 1600.0, places=2)

    def test_cash_flow_adjusted_nav_and_holiday_trade(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "trades.csv"
            # Buy on New Year's Day (before first bar on Jan 2) and add more on Jan 3
            csv_path.write_text(
                "trade_date,symbol,action,quantity,price,fees\n"
                "2025-01-01,AAA,buy,10,100.0,0\n"
                "2025-01-03,AAA,buy,10,110.0,0\n",
                encoding="utf-8",
            )
            txs = load_transactions_csv(csv_path)
            hist = build_portfolio_history(
                txs,
                self._sample_bars(),
                as_of=date(2025, 1, 6),
                cutoff_instant=close_cutoff(date(2025, 1, 6)),
                privacy_mode=PrivacyMode.ANALYTICS,
            )
            self.assertEqual([pt.as_of for pt in hist], [date(2025, 1, 2), date(2025, 1, 3), date(2025, 1, 6)])
            # Contribution on Jan 3 should not look like a +100% return jump.
            self.assertLess(hist[1].daily_return_pct, 15.0)
            self.assertIsNone(hist[0].total_value)

    def test_unpriced_non_cash_holding_fails_closed_while_cash_uses_par(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "trades.csv"
            csv_path.write_text(
                "trade_date,symbol,action,quantity,price,fees\n"
                "2025-01-02,AAA,buy,10,100.0,0\n"
                "2025-01-02,CASH,buy,1000,1.0,0\n",
                encoding="utf-8",
            )
            txs = load_transactions_csv(csv_path)
            catalog = InstrumentCatalog(
                [
                    Instrument("AAA", AssetClass.EQUITY, "Tech", CycleBucket.GROWTH_TECH),
                    Instrument("CASH", AssetClass.CASH_EQUIVALENT, "Cash", CycleBucket.NON_EQUITY),
                ]
            )
            snap = build_portfolio_snapshot(
                txs,
                self._sample_bars(),
                catalog,
                as_of=date(2025, 1, 2),
                cutoff_instant=close_cutoff(date(2025, 1, 2)),
                privacy_mode=PrivacyMode.PERSONAL,
            )
            assert snap is not None
            self.assertAlmostEqual(snap.total_value or 0.0, 2000.0)
            self.assertEqual(snap.asset_class_weight_map["cash_equivalent"], 0.5)

            # Now mark CASH as EQUITY with no bars -> must fail closed instead of distorting AAA to 100%
            bad_catalog = InstrumentCatalog(
                [
                    Instrument("AAA", AssetClass.EQUITY, "Tech", CycleBucket.GROWTH_TECH),
                    Instrument("CASH", AssetClass.EQUITY, "Unknown", CycleBucket.UNCLASSIFIED),
                ]
            )
            self.assertIsNone(
                build_portfolio_snapshot(
                    txs,
                    self._sample_bars(),
                    bad_catalog,
                    as_of=date(2025, 1, 2),
                    cutoff_instant=close_cutoff(date(2025, 1, 2)),
                    privacy_mode=PrivacyMode.PERSONAL,
                )
            )


class TestOfflineFetchers(unittest.TestCase):
    def test_yahoo_chart_parser_preserves_unadjusted_prices_and_skips_unfinished_session(self) -> None:
        # 2025-01-02 14:30 UTC (09:30 America/New_York), 2025-01-03 14:30 UTC, and an unfinished future bar
        ts1 = int(datetime(2025, 1, 2, 14, 30, tzinfo=timezone.utc).timestamp())
        ts2 = int(datetime(2025, 1, 3, 14, 30, tzinfo=timezone.utc).timestamp())
        ts3 = int(datetime(2025, 1, 6, 14, 30, tzinfo=timezone.utc).timestamp())
        payload = json.dumps(
            {
                "chart": {
                    "result": [
                        {
                            "meta": {"exchangeTimezoneName": "America/New_York"},
                            "timestamp": [ts1, ts2, ts3],
                            "indicators": {
                                "quote": [
                                    {
                                        "open": [200.0, 100.0, 105.0],
                                        "high": [204.0, 105.0, 108.0],
                                        "low": [198.0, 99.0, 104.0],
                                        "close": [200.0, 104.0, 107.0],
                                        "volume": [1000000, 2000000, 500000],
                                    }
                                ],
                                "adjclose": [{"adjclose": [100.0, 104.0, 107.0]}],
                            },
                        }
                    ]
                }
            }
        ).encode("utf-8")

        # As of Jan 6 at 12:00 ET (before 16:00 ET close), Jan 6 bar is unfinished and excluded.
        client = YahooPriceClient(http_get=lambda url, hdrs: payload)
        bars = client.fetch_daily_bars("AAPL", range_str="1mo", now="2025-01-06T17:00:00Z")
        self.assertEqual(len(bars), 2)
        self.assertEqual(bars[0].date, date(2025, 1, 2))
        self.assertAlmostEqual(bars[0].close, 200.0)
        self.assertFalse(bars[0].adjusted)
        self.assertAlmostEqual(bars[1].close, 104.0)

    def test_fred_csv_parser_skips_missing_dots_and_assigns_units_and_retrieval_time(self) -> None:
        csv_bytes = b"observation_date,DGS10\n2025-01-02,4.55\n2025-01-03,.\n2025-01-06,4.61\n"
        ret_ts = datetime(2025, 1, 10, 15, 0, tzinfo=timezone.utc)
        client = FredMacroClient(http_get=lambda url, hdrs: csv_bytes)
        pts = client.fetch_series("DGS10", retrieved_at=ret_ts)
        self.assertEqual(len(pts), 2)
        self.assertEqual(pts[0].observation_date, date(2025, 1, 2))
        self.assertEqual(pts[0].known_at, ret_ts)
        self.assertAlmostEqual(pts[1].value, 4.61)
        self.assertEqual(pts[1].unit, "percent")
        self.assertEqual(parse_fred_csv("DGS10", ""), ())

    def test_sec_edgar_parser_preserves_filing_pit_filters_ytd_and_computes_yoy(self) -> None:
        facts = {
            "facts": {
                "us-gaap": {
                    "RevenueFromContractWithCustomerExcludingAssessedTax": {
                        "units": {
                            "USD": [
                                # Q1 2024 single quarter (90 days)
                                {"form": "10-Q", "start": "2024-01-01", "end": "2024-03-31", "filed": "2024-05-02", "val": 1000.0, "accn": "0001"},
                                # Q1 2025 single quarter (90 days)
                                {"form": "10-Q", "start": "2025-01-01", "end": "2025-03-31", "filed": "2025-05-01", "val": 1200.0, "accn": "0002"},
                                # 9-month YTD figure on same end date (must be ignored for quarterly bucket!)
                                {"form": "10-Q", "start": "2024-07-01", "end": "2025-03-31", "filed": "2025-05-01", "val": 3600.0, "accn": "0002"},
                                # Later restatement in Q1 2025 (must be revision=2 without erasing revision=1)
                                {"form": "10-Q/A", "start": "2025-01-01", "end": "2025-03-31", "filed": "2025-06-15", "val": 1180.0, "accn": "0003"},
                            ]
                        }
                    },
                    "NetCashProvidedByUsedInOperatingActivities": {
                        "units": {
                            "USD": [
                                {"form": "10-Q", "start": "2024-01-01", "end": "2024-03-31", "filed": "2024-05-02", "val": 300.0, "accn": "0001"},
                                {"form": "10-Q", "start": "2025-01-01", "end": "2025-03-31", "filed": "2025-05-01", "val": 400.0, "accn": "0002"},
                            ]
                        }
                    },
                    "PaymentsToAcquirePropertyPlantAndEquipment": {
                        "units": {
                            "USD": [
                                {"form": "10-Q", "start": "2024-01-01", "end": "2024-03-31", "filed": "2024-05-02", "val": 100.0, "accn": "0001"},
                                {"form": "10-Q", "start": "2025-01-01", "end": "2025-03-31", "filed": "2025-05-01", "val": 100.0, "accn": "0002"},
                            ]
                        }
                    },
                }
            }
        }
        client = SecEdgarClient(user_agent="Slopberg research@example.com", http_get=lambda url, hdrs: json.dumps(facts).encode())
        snaps = client.fetch_fundamentals("TEST", "320193")
        self.assertEqual(len(snaps), 3)
        q1_25_rev1 = [s for s in snaps if s.period_end == date(2025, 3, 31) and s.revision == 1][0]
        q1_25_rev2 = [s for s in snaps if s.period_end == date(2025, 3, 31) and s.revision == 2][0]
        self.assertAlmostEqual(q1_25_rev1.revenue or 0.0, 1200.0)
        self.assertAlmostEqual(q1_25_rev1.free_cash_flow or 0.0, 300.0)
        self.assertAlmostEqual(q1_25_rev1.revenue_yoy_pct or 0.0, 20.0)
        self.assertAlmostEqual(q1_25_rev1.fcf_yoy_pct or 0.0, 50.0)
        # Conservative end-of-day dissemination prevents after-close filings leaking into 16:00 ET close
        self.assertGreater(q1_25_rev1.known_at, close_cutoff(date(2025, 5, 1)))
        self.assertAlmostEqual(q1_25_rev2.revenue or 0.0, 1180.0)
        self.assertGreater(q1_25_rev2.known_at, close_cutoff(date(2025, 6, 15)))

        with self.assertRaises(ValueError):
            SecEdgarClient(user_agent="no-email-here")
        with self.assertRaises(ValueError):
            client.fetch_fundamentals("TEST", "not-a-cik")

    def test_empty_payloads_return_empty_tuples(self) -> None:
        self.assertEqual(parse_yahoo_chart_json({}), ())
        self.assertEqual(parse_sec_company_facts("TEST", {}), ())


class TestLocalCompositeProviderEndToEnd(unittest.TestCase):
    def test_local_provider_with_signal_runner_and_mcp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "local_data"
            # Generate 230 daily bars for ACME so ma-trend-v1 and value-momentum-v1 both have full coverage
            bars: list[Bar] = []
            day = date(2025, 1, 2)
            price = 100.0
            while len(bars) < 230:
                if day.weekday() < 5:
                    price = round(price + 0.25, 2)
                    bars.append(Bar(day, price - 0.5, price + 1.0, price - 1.0, price, 100000.0, close_cutoff(day)))
                day = date.fromordinal(day.toordinal() + 1)
            save_bars_json(root / "prices" / "ACME.json", bars)
            save_macro_json(
                root / "macro" / "DGS10.json",
                parse_fred_csv(
                    "DGS10",
                    "observation_date,DGS10\n2025-01-02,4.40\n2025-06-02,4.25\n",
                    unit="percent",
                    retrieved_at=close_cutoff(date(2025, 6, 3)),
                ),
            )
            save_fundamentals_json(
                root / "fundamentals" / "ACME.json",
                parse_sec_company_facts(
                    "ACME",
                    {
                        "facts": {
                            "us-gaap": {
                                "Revenues": {
                                    "units": {
                                        "USD": [
                                            {"form": "10-Q", "start": "2024-01-01", "end": "2024-03-31", "filed": "2024-05-01", "val": 500.0, "accn": "A1"},
                                            {"form": "10-Q", "start": "2025-01-01", "end": "2025-03-31", "filed": "2025-05-01", "val": 600.0, "accn": "A2"},
                                        ]
                                    }
                                }
                            }
                        }
                    },
                ),
            )
            (root / "instruments.json").write_text(
                json.dumps(
                    {
                        "instruments": [
                            {"symbol": "ACME", "name": "Acme Corp", "asset_class": "equity", "sector": "Industrials", "cycle_bucket": "cyclical"}
                        ]
                    }
                ),
                encoding="utf-8",
            )
            (root / "trades.csv").write_text(
                "trade_date,symbol,action,quantity,price,fees\n"
                "2025-01-02,ACME,buy,10,100.25,0\n",
                encoding="utf-8",
            )
            (root / "watchlist.json").write_text(json.dumps({"symbols": ["ACME"]}), encoding="utf-8")

            provider = create_provider("local", data_dir=root)
            self.assertIsInstance(provider, LocalCompositeProvider)
            self.assertEqual(provider.latest_session(), bars[-1].date)

            registry = EngineRegistry.discover()
            cfg = load_config(
                cli_overrides={
                    "provider": "local",
                    "data_dir": root,
                    "privacy_mode": "analytics",
                    "primary_engine": "ma-trend-v1",
                }
            )
            ctx = McpContext.build(config=cfg, provider=provider, registry=registry)
            status_env = call_tool("get_data_status", {}, ctx)
            self.assertEqual(status_env["status"], "ok")
            self.assertEqual(status_env["data"]["datasets"]["prices"]["status"], "ready")
            self.assertEqual(status_env["data"]["datasets"]["portfolio"]["status"], "ready")
            self.assertEqual(status_env["data"]["datasets"]["transactions"]["status"], "permission_denied")

            scan_env = call_tool("get_research", {"view": "scan"}, ctx)
            self.assertEqual(scan_env["status"], "ok")
            self.assertGreaterEqual(len(scan_env["data"]["primary"]), 1)

            port_env = call_tool("get_portfolio", {"view": "overview"}, ctx)
            self.assertEqual(port_env["status"], "ok")
            self.assertIsNone(port_env["data"]["total_value"])
            self.assertEqual(port_env["data"]["positions"][0]["symbol"], "ACME")

            runner = SignalRunner(provider, registry, config=SlopbergConfig(privacy_mode=PrivacyMode.RESEARCH))
            board = runner.run_board(primary_engine_id="ma-trend-v1")
            self.assertEqual(board.primary[0].symbol, "ACME")


if __name__ == "__main__":
    unittest.main()
