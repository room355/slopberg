"""Tests for M3 strategy-agnostic notification digest, SQLite delivery store, and sinks."""

from __future__ import annotations

from datetime import date
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest

from slopberg.core.pit import close_cutoff
from slopberg.core.privacy import PrivacyMode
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
from slopberg.signals.contracts import (
    ActionTier,
    Coverage,
    FactorState,
    SignalEvaluation,
    SignalFactor,
    SignalSide,
    SignalVeto,
)
from slopberg.signals.runner import SignalRunResult


def _eval(
    symbol: str,
    *,
    side: SignalSide = SignalSide.BUY,
    tier: ActionTier = ActionTier.QUIET,
    rank: int = 10,
    vetoes: tuple[SignalVeto, ...] = (),
    factors: tuple[SignalFactor, ...] = (),
    engine_id: str = "custom-engine-v1",
) -> SignalEvaluation:
    day = date(2026, 6, 12)
    return SignalEvaluation(
        engine_id=engine_id,
        engine_version="1.2.0",
        symbol=symbol,
        side=side,
        as_of=day,
        cutoff_instant=close_cutoff(day),
        status=f"{tier.value}_state",
        coverage=Coverage.COMPLETE,
        severity_rank=rank,
        action_tier=tier,
        label=f"{symbol} {tier.value}",
        summary=f"Summary for {symbol}",
        guidance=f"Review {symbol} setup.",
        factors=factors,
        vetoes=vetoes,
    )


class TestSignalDigest(unittest.TestCase):
    def test_zero_signal_heartbeat_en_and_zh(self) -> None:
        day = date(2026, 6, 12)
        board = SignalRunResult(
            as_of=day,
            cutoff_instant=close_cutoff(day),
            privacy_mode=PrivacyMode.RESEARCH,
            primary_engine_id="custom-engine-v1",
            compare_engine_ids=("shadow-v1",),
            primary=(_eval("AAA", tier=ActionTier.QUIET), _eval("BBB", tier=ActionTier.QUIET)),
            # Shadow actionable signal MUST NEVER leak into the digest!
            comparisons=(("shadow-v1", (_eval("ZZZ", tier=ActionTier.ACTIONABLE, rank=95, engine_id="shadow-v1"),)),),
        )
        en = format_signal_digest(board, locale="en")
        self.assertTrue(en.is_quiet_heartbeat)
        self.assertEqual(en.actionable_count, 0)
        self.assertIn("No active signals", en.text)
        self.assertNotIn("ZZZ", en.text)

        zh = format_signal_digest(board, locale="zh-CN")
        self.assertTrue(zh.is_quiet_heartbeat)
        self.assertIn("今日无显著信号", zh.text)
        self.assertNotIn("ZZZ", zh.text)

    def test_actionable_vetoed_and_watch_sections_are_strategy_agnostic(self) -> None:
        day = date(2026, 6, 12)
        factors = (
            SignalFactor("f1", "Breakout", FactorState.TRIGGERED, 102.5, "USD"),
            SignalFactor("f2", "Volume", FactorState.WARNING, 2.3, "x"),
            SignalFactor("f3", "Trend", FactorState.NEUTRAL, 1.0),
        )
        board = SignalRunResult(
            as_of=day,
            cutoff_instant=close_cutoff(day),
            privacy_mode=PrivacyMode.ANALYTICS,
            primary_engine_id="any-5-factor-v1",
            compare_engine_ids=(),
            primary=(
                _eval("AAA", side=SignalSide.BUY, tier=ActionTier.ACTIONABLE, rank=88, factors=factors, engine_id="any-5-factor-v1"),
                _eval(
                    "BBB",
                    side=SignalSide.TRIM,
                    tier=ActionTier.ACTIONABLE,
                    rank=82,
                    vetoes=(SignalVeto("blackout", "Blackout", "Earnings tomorrow", blocks_action=True),),
                    engine_id="any-5-factor-v1",
                ),
                _eval("CCC", side=SignalSide.BUY, tier=ActionTier.WATCH, rank=45, factors=factors[:1], engine_id="any-5-factor-v1"),
                _eval("DDD", side=SignalSide.BUY, tier=ActionTier.QUIET, rank=5, engine_id="any-5-factor-v1"),
            ),
            comparisons=(),
        )
        digest = format_signal_digest(board, locale="en")
        self.assertFalse(digest.is_quiet_heartbeat)
        self.assertEqual(digest.actionable_count, 1)
        self.assertEqual(digest.vetoed_actionable_count, 1)
        self.assertEqual(digest.watch_count, 1)
        self.assertEqual(digest.quiet_count, 1)
        self.assertIn("ACTIONABLE SIGNALS", digest.text)
        self.assertIn("Breakout=102.5 USD [triggered]", digest.text)
        self.assertIn("VETO-BLOCKED SIGNALS", digest.text)
        self.assertIn("blocked by: blackout", digest.text)
        self.assertIn("WATCH LIST", digest.text)
        self.assertNotIn("DDD —", digest.text)


class TestDeliveryAndSinks(unittest.TestCase):
    def _sample_digest(self, *, rank: int = 85) -> object:
        day = date(2026, 6, 12)
        board = SignalRunResult(
            as_of=day,
            cutoff_instant=close_cutoff(day),
            privacy_mode=PrivacyMode.RESEARCH,
            primary_engine_id="custom-engine-v1",
            compare_engine_ids=(),
            primary=(_eval("AAA", tier=ActionTier.ACTIONABLE, rank=rank),),
            comparisons=(),
        )
        return format_signal_digest(board, locale="en")

    def test_sqlite_idempotency_skips_duplicate_and_resends_on_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "state" / "deliveries.sqlite3"
            buf = StringIO()
            sink = StdoutSink(stream=buf)
            digest1 = self._sample_digest(rank=85)

            # Dry run must neither send nor create/open SQLite state
            r_dry = deliver_digest(digest1, sink, state_db=db, dry_run=True)
            self.assertEqual(r_dry.status, DeliveryStatus.DRY_RUN)
            self.assertEqual(buf.getvalue(), "")
            self.assertFalse(db.exists())

            # First real send delivers and persists
            r1 = deliver_digest(digest1, sink, state_db=db)
            self.assertEqual(r1.status, DeliveryStatus.SENT)
            self.assertEqual(r1.message_count, 1)
            self.assertIn("AAA", buf.getvalue())

            # Subsequent dry run STILL returns DRY_RUN without reporting duplicate
            r_dry2 = deliver_digest(digest1, sink, state_db=db, dry_run=True)
            self.assertEqual(r_dry2.status, DeliveryStatus.DRY_RUN)

            # Second identical run is skipped cleanly
            r2 = deliver_digest(digest1, sink, state_db=db)
            self.assertEqual(r2.status, DeliveryStatus.SKIPPED_DUPLICATE)
            self.assertEqual(r2.message_count, 0)

            # Changed severity_rank produces a new digest_hash and delivers
            digest2 = self._sample_digest(rank=92)
            self.assertNotEqual(digest1.digest_hash, digest2.digest_hash)
            r3 = deliver_digest(digest2, sink, state_db=db)
            self.assertEqual(r3.status, DeliveryStatus.SENT)

            store = DeliveryStore(db)
            self.assertEqual(len(store.list_recent()), 2)

    def test_webhook_and_telegram_sinks_with_chunking_and_secret_redaction(self) -> None:
        sent_webhook: list[tuple[str, dict, dict]] = []

        def fake_post(url: str, body: bytes, headers: dict) -> int:
            sent_webhook.append((url, json.loads(body.decode("utf-8")), dict(headers)))
            return 200

        digest = self._sample_digest()
        wh = WebhookSink("https://hooks.example.com/slopberg", bearer_token="tok-123", http_post=fake_post)
        self.assertEqual(wh.send(digest), 1)
        self.assertEqual(sent_webhook[0][1]["event"], "slopberg.signal_digest")
        self.assertEqual(sent_webhook[0][2]["Authorization"], "Bearer tok-123")

        # Reject unsafe URL schemes
        with self.assertRaises(ValueError):
            WebhookSink("file:///etc/passwd")

        # Telegram UTF-16 chunking (emojis occupy 2 UTF-16 code units each!)
        long_text = "\n".join(f"Line {i}: 🚀📈 " + ("x" * 60) for i in range(40))
        chunks = chunk_utf16_text(long_text, max_units=500)
        self.assertGreater(len(chunks), 3)
        for ch in chunks:
            self.assertLessEqual(len(ch.encode("utf-16-le")) // 2, 500)

        tg_calls: list[dict] = []
        tg = TelegramSink(
            bot_token="12345:SECRET_TOKEN",
            chat_id="-100999",
            http_post=lambda url, body, hdrs: (tg_calls.append(json.loads(body.decode("utf-8"))) or 200),
        )
        self.assertEqual(tg.send(digest), 1)
        self.assertEqual(tg_calls[0]["chat_id"], "-100999")

        # Ensure bot token is redacted if transport throws an OSError containing the URL
        def boom(url: str, body: bytes, hdrs: dict) -> int:
            raise OSError(f"Connection refused for {url}")

        tg_fail = TelegramSink(bot_token="12345:SECRET_TOKEN", chat_id="-100999", http_post=boom)
        with self.assertRaises(RuntimeError) as ctx_err:
            tg_fail.send(digest)
        self.assertNotIn("SECRET_TOKEN", str(ctx_err.exception))


if __name__ == "__main__":
    unittest.main()
