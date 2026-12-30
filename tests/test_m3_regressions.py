"""Regression tests locking in all Milestone M3 Codex review findings (#1-#38)."""

from __future__ import annotations

from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from slopberg.core.config import DataConfig, SlopbergConfig
from slopberg.core.instruments import AssetClass, CycleBucket, Instrument, InstrumentCatalog
from slopberg.core.pit import Bar, TransactionRecord, close_cutoff
from slopberg.core.privacy import PrivacyMode
from slopberg.mcp import McpContext, call_tool
from slopberg.notify import (
    DeliveryStatus,
    DeliveryStore,
    StdoutSink,
    TelegramSink,
    WebhookSink,
    chunk_utf16_text,
    deliver_digest,
    format_signal_digest,
)
from slopberg.providers import (
    LocalCompositeProvider,
    SecEdgarClient,
    build_portfolio_history,
    build_portfolio_snapshot,
    load_transactions_csv,
    parse_sec_company_facts,
    save_bars_json,
)
from slopberg.providers.demo import DemoProvider
from slopberg.signals.contracts import ActionTier, Coverage, SignalEvaluation, SignalSide
from slopberg.signals.registry import EngineRegistry
from slopberg.signals.runner import SignalRunResult
from slopberg.web import WebApp, create_server


class TestProviderAndLedgerRegressions(unittest.TestCase):
    def test_01_research_mode_never_leaks_private_trade_or_watchlist_symbols(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            save_bars_json(
                root / "prices" / "PUB.json",
                [Bar(date(2025, 1, 2), 100.0, 101.0, 99.0, 100.0, 1000.0, close_cutoff(date(2025, 1, 2)))],
            )
            (root / "trades.csv").write_text(
                "trade_date,symbol,action,quantity,price\n2025-01-02,SECRET1,buy,5,10.0\n",
                encoding="utf-8",
            )
            (root / "watchlist.json").write_text(json.dumps({"symbols": ["SECRET2"]}), encoding="utf-8")

            provider = LocalCompositeProvider(root)
            listed = {inst.symbol for inst in provider.list_instruments()}
            self.assertEqual(listed, {"PUB"})
            self.assertNotIn("SECRET1", listed)
            self.assertNotIn("SECRET2", listed)

    def test_04_05_30_31_sec_per_accession_tags_same_day_amendment_no_unpaid_capex_and_strict_cik(self) -> None:
        facts = {
            "facts": {
                "us-gaap": {
                    # Earlier 2023 filing used legacy `Revenues`; 2024+ migrated to ASC 606 tag.
                    "RevenueFromContractWithCustomerExcludingAssessedTax": {
                        "units": {
                            "USD": [
                                {"form": "10-Q", "start": "2024-01-01", "end": "2024-03-31", "filed": "2024-05-01", "val": 2000.0, "accn": "0002"},
                                # Same-day amendment with distinct accession must NOT overwrite 0002!
                                {"form": "10-Q/A", "start": "2024-01-01", "end": "2024-03-31", "filed": "2024-05-01", "val": 2050.0, "accn": "0003"},
                                # Missing start date must be rejected (Finding #31)
                                {"form": "10-Q", "end": "2024-06-30", "filed": "2024-08-01", "val": 9999.0, "accn": "0004"},
                            ]
                        }
                    },
                    "Revenues": {
                        "units": {
                            "USD": [
                                {"form": "10-Q", "start": "2023-01-01", "end": "2023-03-31", "filed": "2023-05-01", "val": 1000.0, "accn": "0001"},
                            ]
                        }
                    },
                    "NetCashProvidedByUsedInOperatingActivities": {
                        "units": {
                            "USD": [
                                {"form": "10-Q", "start": "2024-01-01", "end": "2024-03-31", "filed": "2024-05-01", "val": 500.0, "accn": "0002"},
                            ]
                        }
                    },
                    # Unpaid capex MUST NOT be subtracted as cash capex (Finding #5)
                    "CapitalExpendituresIncurredButNotYetPaid": {
                        "units": {
                            "USD": [
                                {"form": "10-Q", "start": "2024-01-01", "end": "2024-03-31", "filed": "2024-05-01", "val": 800.0, "accn": "0002"},
                            ]
                        }
                    },
                }
            }
        }
        snaps = parse_sec_company_facts("ACME", facts)
        # 2023 Q1 preserved + 2024 Q1 rev1 + 2024 Q1 rev2 (same-day); missing-start 2024 Q2 excluded
        self.assertEqual(len(snaps), 3)
        q1_23 = [s for s in snaps if s.period_end == date(2023, 3, 31)][0]
        self.assertAlmostEqual(q1_23.revenue or 0.0, 1000.0)
        q1_24_revs = [s for s in snaps if s.period_end == date(2024, 3, 31)]
        self.assertEqual([s.revision for s in q1_24_revs], [1, 2])
        self.assertAlmostEqual(q1_24_revs[0].revenue or 0.0, 2000.0)
        self.assertAlmostEqual(q1_24_revs[1].revenue or 0.0, 2050.0)
        self.assertIsNone(q1_24_revs[0].free_cash_flow)  # unpaid capex did NOT create a bogus -300 FCF!

        # Non-ASCII digits and zero CIK rejected (Finding #30)
        sec = SecEdgarClient(user_agent="Slopberg research@example.com", http_get=lambda u, h: b"{}")
        for bad_cik in ("0", "0000000000", "12²", "-5"):
            with self.assertRaises(ValueError):
                sec.fetch_fundamentals("ACME", bad_cik)

    def test_06_07_08_09_16_17_csv_ledger_accounting_invariants(self) -> None:
        # Finding #6: Late-disclosed bar (Jan 6 bar disclosed on Jan 7) must not rewrite Jan 6 return
        day1, day2, day3 = date(2025, 1, 2), date(2025, 1, 3), date(2025, 1, 6)
        bars = {
            "AAA": (
                Bar(day1, 100.0, 100.0, 100.0, 100.0, 100.0, close_cutoff(day1), known_at=close_cutoff(day1)),
                # Disclosed a day late (Jan 6) -> NOT visible on Jan 3!
                Bar(day2, 100.0, 110.0, 100.0, 110.0, 100.0, close_cutoff(day2), known_at=close_cutoff(day3)),
                Bar(day3, 110.0, 120.0, 110.0, 120.0, 100.0, close_cutoff(day3), known_at=close_cutoff(day3)),
            )
        }
        txs = (
            TransactionRecord("tx-1", "AAA", day1, close_cutoff(day1), "buy", 1.0, 100.0),
        )
        hist = build_portfolio_history(txs, bars, as_of=day3, cutoff_instant=close_cutoff(day3), privacy_mode=PrivacyMode.PERSONAL)
        # Jan 3 had no bar known by Jan 3 close, so only Jan 2 and Jan 6 appear, with Jan 6 return = +20% (not 9.09%).
        self.assertEqual([p.as_of for p in hist], [day1, day3])
        self.assertAlmostEqual(hist[-1].daily_return_pct, 20.0, places=2)

        # Finding #8: Buy $100 -> Full exit $110 -> Re-enter $100 => NAV = 110 (NOT 50!)
        bars_exit = {
            "AAA": (
                Bar(day1, 100.0, 100.0, 100.0, 100.0, 100.0, close_cutoff(day1)),
                Bar(day2, 110.0, 110.0, 110.0, 110.0, 100.0, close_cutoff(day2)),
                Bar(day3, 100.0, 100.0, 100.0, 100.0, 100.0, close_cutoff(day3)),
            )
        }
        txs_exit = (
            TransactionRecord("t1", "AAA", day1, close_cutoff(day1), "buy", 1.0, 100.0),
            TransactionRecord("t2", "AAA", day2, close_cutoff(day2), "sell", 1.0, 110.0),
            TransactionRecord("t3", "AAA", day3, close_cutoff(day3), "buy", 1.0, 100.0),
        )
        hist_exit = build_portfolio_history(
            txs_exit, bars_exit, as_of=day3, cutoff_instant=close_cutoff(day3), privacy_mode=PrivacyMode.PERSONAL
        )
        self.assertAlmostEqual(hist_exit[-1].nav_index, 110.0, places=2)

        # Finding #7: Full exit of BBB on day2 advances remaining AAA position's weight `known_at` to day2!
        bars_two = {
            "AAA": (Bar(day1, 100.0, 100.0, 100.0, 100.0, 100.0, close_cutoff(day1)),),
            "BBB": (Bar(day1, 100.0, 100.0, 100.0, 100.0, 100.0, close_cutoff(day1)),),
        }
        txs_two = (
            TransactionRecord("a1", "AAA", day1, close_cutoff(day1), "buy", 1.0, 100.0),
            TransactionRecord("b1", "BBB", day1, close_cutoff(day1), "buy", 1.0, 100.0),
            TransactionRecord("b2", "BBB", day2, close_cutoff(day2), "sell", 1.0, 100.0),
        )
        snap = build_portfolio_snapshot(
            txs_two, bars_two, InstrumentCatalog(), as_of=day2, cutoff_instant=close_cutoff(day2), privacy_mode=PrivacyMode.ANALYTICS
        )
        assert snap is not None
        self.assertEqual(snap.known_at, close_cutoff(day2))
        self.assertEqual(snap.positions[0].known_at, close_cutoff(day2))

        # Finding #9 & #16: Duplicate IDs, oversells, zero price, unsupported action, mixed currencies all rejected
        with self.assertRaises(ValueError):
            build_portfolio_snapshot(
                (
                    TransactionRecord("dup", "AAA", day1, close_cutoff(day1), "buy", 1.0, 100.0),
                    TransactionRecord("dup", "AAA", day1, close_cutoff(day1), "buy", 1.0, 100.0),
                ),
                bars_exit,
                InstrumentCatalog(),
                as_of=day1,
                cutoff_instant=close_cutoff(day1),
                privacy_mode=PrivacyMode.PERSONAL,
            )
        with self.assertRaises(ValueError):
            build_portfolio_snapshot(
                (
                    TransactionRecord("x1", "AAA", day1, close_cutoff(day1), "buy", 1.0, 100.0),
                    TransactionRecord("x2", "AAA", day2, close_cutoff(day2), "sell", 2.0, 110.0),
                ),
                bars_exit,
                InstrumentCatalog(),
                as_of=day2,
                cutoff_instant=close_cutoff(day2),
                privacy_mode=PrivacyMode.PERSONAL,
            )
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "bad.csv"
            p.write_text("trade_date,symbol,action,quantity,price,currency\n2025-01-02,AAA,buy,1,0,USD\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_transactions_csv(p)
            p.write_text("trade_date,symbol,action,quantity,price,currency\n2025-01-02,AAA,dividend,1,10,USD\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_transactions_csv(p)
            p.write_text(
                "trade_date,symbol,action,quantity,price,currency\n"
                "2025-01-02,AAA,buy,1,10,USD\n"
                "2025-01-02,BBB,buy,1,10,EUR\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_transactions_csv(p)

        # Finding #17: Cash-equivalent holding without bars preserves portfolio history via catalog
        cat = InstrumentCatalog([Instrument("SGOV", AssetClass.CASH_EQUIVALENT, "Cash", CycleBucket.NON_EQUITY)])
        cash_txs = (
            TransactionRecord("c1", "AAA", day1, close_cutoff(day1), "buy", 1.0, 100.0),
            TransactionRecord("c2", "SGOV", day1, close_cutoff(day1), "buy", 100.0, 1.0),
        )
        hist_cash = build_portfolio_history(
            cash_txs, bars_exit, as_of=day2, cutoff_instant=close_cutoff(day2), privacy_mode=PrivacyMode.PERSONAL, catalog=cat
        )
        self.assertEqual(len(hist_cash), 2)
        self.assertAlmostEqual(hist_cash[0].total_value or 0.0, 200.0)

    def test_15_18_19_local_provider_isolation_analytics_redaction_and_future_clock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Valid bar in 2025 + future-dated bar in 2099
            save_bars_json(
                root / "prices" / "AAA.json",
                [
                    Bar(date(2025, 1, 2), 100.0, 101.0, 99.0, 100.0, 1000.0, close_cutoff(date(2025, 1, 2))),
                    Bar(date(2099, 1, 2), 200.0, 201.0, 199.0, 200.0, 1000.0, close_cutoff(date(2099, 1, 2))),
                ],
            )
            # Malformed optional valuations file must NOT crash startup (Finding #19)
            (root / "valuations").mkdir()
            (root / "valuations" / "AAA.json").write_text("{not-valid-json", encoding="utf-8")
            # Unpriceable holding UNPRICED in trades.csv -> portfolio health UNAVAILABLE, not READY (Finding #18)
            (root / "trades.csv").write_text(
                "trade_date,symbol,action,quantity,price\n"
                "2025-01-02,AAA,buy,1,100\n"
                "2025-01-02,AAA,buy,1,100\n"
                "2025-01-02,UNPRICED,buy,1,50\n",
                encoding="utf-8",
            )
            prov = LocalCompositeProvider(root)
            self.assertEqual(prov.latest_session(now="2025-06-01T21:00:00Z"), date(2025, 1, 2))
            status = prov.get_data_status(privacy_mode=PrivacyMode.ANALYTICS)
            by_name = {d.dataset: d for d in status.datasets}
            self.assertEqual(by_name["prices"].status.value, "ready")
            self.assertEqual(by_name["valuations"].status.value, "validation_failed")
            self.assertEqual(by_name["portfolio"].status.value, "unavailable")
            self.assertEqual(by_name["portfolio"].reason_code, "UNPRICEABLE_HOLDINGS")

            # Remove unpriced trade -> analytics portfolio reports open position count (1), NOT raw tx count (2)
            (root / "trades.csv").write_text(
                "trade_date,symbol,action,quantity,price\n"
                "2025-01-02,AAA,buy,1,100\n"
                "2025-01-02,AAA,buy,1,100\n",
                encoding="utf-8",
            )
            prov2 = LocalCompositeProvider(root)
            st2 = {d.dataset: d for d in prov2.get_data_status(privacy_mode=PrivacyMode.ANALYTICS).datasets}
            self.assertEqual(st2["portfolio"].status.value, "ready")
            self.assertEqual(st2["portfolio"].record_count, 1)


class TestNotifyRegressions(unittest.TestCase):
    def _board(self, *, guidance: str = "Review setup", is_error: bool = False) -> SignalRunResult:
        day = date(2026, 6, 12)
        ev = SignalEvaluation(
            engine_id="eng-v1",
            engine_version="1.0.0",
            symbol="AAA",
            side=SignalSide.BUY,
            driver_id="engine_error" if is_error else "primary",
            as_of=day,
            cutoff_instant=close_cutoff(day),
            status="engine_error" if is_error else "buy_ready",
            coverage=Coverage.UNAVAILABLE if is_error else Coverage.COMPLETE,
            severity_rank=0 if is_error else 85,
            action_tier=ActionTier.QUIET if is_error else ActionTier.ACTIONABLE,
            label="Engine Error" if is_error else "Entry Ready",
            summary="Engine crashed" if is_error else "Strong setup",
            guidance="" if is_error else guidance,
        )
        return SignalRunResult(
            as_of=day,
            cutoff_instant=close_cutoff(day),
            privacy_mode=PrivacyMode.RESEARCH,
            primary_engine_id="eng-v1",
            compare_engine_ids=(),
            primary=(ev,),
            comparisons=(),
        )

    def test_10_11_https_credentials_and_sanitized_unchained_errors(self) -> None:
        # HTTP with bearer token or Telegram HTTP api_base MUST be rejected (Finding #11)
        with self.assertRaises(ValueError):
            WebhookSink("http://hooks.example.com/in", bearer_token="secret-tok")
        with self.assertRaises(ValueError):
            TelegramSink(bot_token="123:SECRET", chat_id="-1001", api_base="http://api.telegram.org")

        # Chained raw transport errors must not leak URLs or secrets (Finding #10)
        def boom(url: str, body: bytes, hdrs: dict) -> int:
            raise OSError(f"failed talking to {url} with SECRET_XYZ")

        wh = WebhookSink("https://hooks.example.com/SECRET_PATH", bearer_token="SECRET_XYZ", http_post=boom)
        with self.assertRaises(RuntimeError) as wh_err:
            wh.send(format_signal_digest(self._board()))
        self.assertIsNone(wh_err.exception.__cause__)
        self.assertNotIn("SECRET_PATH", str(wh_err.exception))
        self.assertNotIn("SECRET_XYZ", str(wh_err.exception))

        tg = TelegramSink("123:SECRET_XYZ", "-1001", http_post=boom)
        with self.assertRaises(RuntimeError) as tg_err:
            tg.send(format_signal_digest(self._board()))
        self.assertIsNone(tg_err.exception.__cause__)
        self.assertNotIn("SECRET_XYZ", str(tg_err.exception))

    def test_12_21_23_33_34_concurrency_chunk_resume_destinations_guidance_hash_and_degraded(self) -> None:
        # Finding #23: Engine errors must NEVER look like a quiet heartbeat
        degraded = format_signal_digest(self._board(is_error=True))
        self.assertFalse(degraded.is_quiet_heartbeat)
        self.assertTrue(degraded.is_degraded)
        self.assertEqual(degraded.engine_error_count, 1)
        self.assertIn("DEGRADED", degraded.text)

        # Finding #21: Changed guidance produces a new digest_hash
        d1 = format_signal_digest(self._board(guidance="Stage 1 entry"))
        d2 = format_signal_digest(self._board(guidance="Wait for earnings"))
        self.assertNotEqual(d1.digest_hash, d2.digest_hash)

        # Finding #34: Blank line between full chunks never produces empty chunk
        spaced = ("A" * 20) + "\n\n" + ("B" * 20)
        chunks = chunk_utf16_text(spaced, max_units=20)
        self.assertEqual(chunks, ("A" * 20, "B" * 20))

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "deliveries.sqlite3"
            # Finding #12: Two concurrent workers only send ONCE
            barrier = threading.Barrier(2)
            send_count = 0
            lock = threading.Lock()

            class _SlowSink:
                channel = "stdout"
                destination_id = "worker-test"

                def send(self, _digest) -> int:
                    nonlocal send_count
                    with lock:
                        send_count += 1
                    return 1

            receipts: list[DeliveryStatus] = []

            def worker() -> None:
                barrier.wait()
                r = deliver_digest(d1, _SlowSink(), state_db=db)
                with lock:
                    receipts.append(r.status)

            t1 = threading.Thread(target=worker)
            t2 = threading.Thread(target=worker)
            t1.start()
            t2.start()
            t1.join()
            t2.join()
            self.assertEqual(send_count, 1)
            self.assertEqual(sorted(s.value for s in receipts), ["sent", "skipped_duplicate"])

            # Finding #33: SQLite file mode is 0600 on POSIX
            if os.name == "posix":
                self.assertEqual(db.stat().st_mode & 0o777, 0o600)

            # Finding #21: Different destinations do not collide in DeliveryStore
            wh_a = WebhookSink("https://a.example.com/hook", http_post=lambda u, b, h: 200)
            wh_b = WebhookSink("https://b.example.com/hook", http_post=lambda u, b, h: 200)
            self.assertEqual(deliver_digest(d1, wh_a, state_db=db).status, DeliveryStatus.SENT)
            self.assertEqual(deliver_digest(d1, wh_b, state_db=db).status, DeliveryStatus.SENT)

            # Finding #12: Telegram multi-chunk retry resumes without resending chunk 0!
            sent_texts: list[str] = []
            fail_once = {"flag": True}

            def flaky_post(url: str, body: bytes, hdrs: dict) -> int:
                txt = json.loads(body.decode("utf-8"))["text"]
                if len(sent_texts) == 1 and fail_once["flag"]:
                    fail_once["flag"] = False
                    raise OSError("transient network drop on chunk 1")
                sent_texts.append(txt)
                return 200

            tg = TelegramSink("123:TOK", "-10042", http_post=flaky_post, max_chunk_units=80)
            with self.assertRaises(RuntimeError):
                deliver_digest(d1, tg, state_db=db)
            self.assertEqual(len(sent_texts), 1)

            # Retry resumes at chunk 1 and NEVER resends chunk 0
            r_retry = deliver_digest(d1, tg, state_db=db)
            self.assertEqual(r_retry.status, DeliveryStatus.SENT)
            self.assertEqual(len(sent_texts), len(set(sent_texts)))
            self.assertGreater(len(sent_texts), 1)


class TestWebAndConfigRegressions(unittest.TestCase):
    def test_14_25_26_35_web_security_host_origin_pagination_trailing_charts_and_config_order(self) -> None:
        # Finding #35: Positional DataConfig & SlopbergConfig backwards compatibility
        dc = DataConfig("demo", None)
        self.assertEqual(dc.provider, "demo")
        self.assertIsNone(dc.instruments_file)
        self.assertIsNone(dc.data_dir)
        sc = SlopbergConfig("en", PrivacyMode.RESEARCH)
        self.assertEqual(sc.notify.channel, "stdout")

        # Finding #14: Refuse non-loopback bind when privacy_mode != research
        for priv in (PrivacyMode.ANALYTICS, PrivacyMode.PERSONAL):
            ctx = McpContext.build(
                config=SlopbergConfig(privacy_mode=priv),
                provider=DemoProvider(),
                registry=EngineRegistry.discover(),
            )
            with self.assertRaises(ValueError):
                create_server(ctx, host="0.0.0.0", port=0)

        # Finding #14: Validate Host and Origin headers against DNS rebinding / cross-origin reads
        ctx_p = McpContext.build(
            config=SlopbergConfig(privacy_mode=PrivacyMode.PERSONAL),
            provider=DemoProvider(),
            registry=EngineRegistry.discover(),
        )
        app = WebApp(ctx_p, bound_host="127.0.0.1")
        st_bad_host, _, _ = app.dispatch("GET", "/api/portfolio", request_headers={"Host": "evil.example.com:8780"})
        self.assertEqual(st_bad_host, 403)
        st_bad_orig, _, _ = app.dispatch(
            "GET",
            "/api/portfolio",
            request_headers={"Host": "127.0.0.1:8780", "Origin": "https://attacker.example"},
        )
        self.assertEqual(st_bad_orig, 403)
        st_ok_local, _, _ = app.dispatch(
            "GET",
            "/api/portfolio",
            request_headers={"Host": "127.0.0.1:8780", "Origin": "http://127.0.0.1:8780"},
        )
        self.assertEqual(st_ok_local, 200)

        # Finding #25: /api/instruments rejects limit=200 and accepts limit=100
        st_200, _, _ = app.dispatch("GET", "/api/instruments?limit=200")
        self.assertEqual(st_200, 400)
        st_100, _, b_100 = app.dispatch("GET", "/api/instruments?limit=100")
        self.assertEqual(st_100, 200)
        self.assertGreater(len(json.loads(b_100)["data"]["items"]), 0)

        # Finding #26: /api/ticker/<sym> and /api/portfolio?view=history return TRAILING 2026 observations!
        st_tk, _, b_tk = app.dispatch("GET", "/api/ticker/AAPL?bars_limit=60")
        self.assertEqual(st_tk, 200)
        tk_doc = json.loads(b_tk)
        pts = tk_doc["prices"]["data"]["points"]
        self.assertEqual(len(pts), 60)
        self.assertEqual(pts[-1]["date"], tk_doc["as_of"])

        st_hist, _, b_hist = app.dispatch("GET", "/api/portfolio?view=history&limit=50")
        self.assertEqual(st_hist, 200)
        hist_pts = json.loads(b_hist)["data"]["points"]
        self.assertEqual(len(hist_pts), 50)
        self.assertTrue(hist_pts[-1]["as_of"].startswith("2026-"))

    def test_20_24_empty_sync_preserves_existing_file_and_notify_json_isolates_plugin_stdout(self) -> None:
        from contextlib import redirect_stdout
        from io import StringIO
        from slopberg.cli import main

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            existing = data_dir / "prices" / "AAPL.json"
            save_bars_json(
                existing,
                [Bar(date(2025, 1, 2), 100.0, 101.0, 99.0, 100.0, 1000.0, close_cutoff(date(2025, 1, 2)))],
            )
            before_bytes = existing.read_bytes()

            with patch("slopberg.cli.YahooPriceClient.fetch_daily_bars", return_value=()):
                code = main(["sync", "--data-dir", str(data_dir), "--symbols", "AAPL"])
            self.assertEqual(code, 1)
            self.assertEqual(existing.read_bytes(), before_bytes)

            # Noisy plugin that prints to stdout during import must not corrupt `notify --json`
            plugin_dir = Path(tmp) / "noisy_plugins"
            plugin_dir.mkdir()
            (plugin_dir / "noisy.py").write_text(
                'print("NOISY_PLUGIN_BANNER")\n'
                'from slopberg.signals.builtins.ma_trend import MaTrendEngine\n'
                'def create_engine():\n'
                '    return MaTrendEngine()\n',
                encoding="utf-8",
            )
            buf = StringIO()
            with redirect_stdout(buf):
                code_n = main(
                    [
                        "notify",
                        "--provider",
                        "demo",
                        "--channel",
                        "stdout",
                        "--plugin-dir",
                        str(plugin_dir),
                        "--dry-run",
                        "--json",
                    ]
                )
            self.assertEqual(code_n, 0)
            parsed = json.loads(buf.getvalue())
            self.assertEqual(parsed["receipt"]["status"], "dry_run")
            self.assertNotIn("NOISY_PLUGIN_BANNER", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
