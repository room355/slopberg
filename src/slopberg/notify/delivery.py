"""Idempotent SQLite delivery store and pluggable notification sinks (stdout, webhook, Telegram)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from enum import StrEnum
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import sys
from typing import Any, Callable, Mapping, Protocol, TextIO, runtime_checkable
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .digest import SignalDigest

TELEGRAM_MAX_UTF16_UNITS = 4096

HttpPoster = Callable[[str, bytes, Mapping[str, str]], int]


class DeliveryStatus(StrEnum):
    SENT = "sent"
    SKIPPED_DUPLICATE = "skipped_duplicate"
    DRY_RUN = "dry_run"
    PARTIAL = "partial"
    FAILED = "failed"


@dataclass(frozen=True)
class DeliveryReceipt:
    channel: str
    destination_id: str
    session: date
    engine_id: str
    engine_version: str
    digest_hash: str
    status: DeliveryStatus
    sent_at: datetime | None
    message_count: int
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "channel": self.channel,
            "destination_id": self.destination_id,
            "session": self.session.isoformat(),
            "engine_id": self.engine_id,
            "engine_version": self.engine_version,
            "digest_hash": self.digest_hash,
            "status": self.status.value,
            "sent_at": self.sent_at.isoformat() if self.sent_at else None,
            "message_count": self.message_count,
            "detail": self.detail,
        }


def _utf16_units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def chunk_utf16_text(text: str, *, max_units: int = TELEGRAM_MAX_UTF16_UNITS) -> tuple[str, ...]:
    """Split text cleanly into non-empty chunks respecting UTF-16 code unit bounds."""
    if max_units < 16:
        raise ValueError("max_units must be at least 16")
    if not text or not text.strip():
        return ()
    if _utf16_units(text) <= max_units:
        return (text,)

    chunks: list[str] = []
    current_lines: list[str] = []
    current_units = 0

    def _flush() -> None:
        nonlocal current_lines, current_units
        if current_lines:
            joined = "\n".join(current_lines).strip("\n")
            if joined.strip():
                chunks.append(joined)
            current_lines = []
            current_units = 0

    for line in text.split("\n"):
        line_units = _utf16_units(line)
        if line_units > max_units:
            _flush()
            buf: list[str] = []
            buf_units = 0
            for ch in line:
                ch_u = _utf16_units(ch)
                if buf_units + ch_u > max_units:
                    piece = "".join(buf)
                    if piece.strip():
                        chunks.append(piece)
                    buf = [ch]
                    buf_units = ch_u
                else:
                    buf.append(ch)
                    buf_units += ch_u
            if buf:
                rem = "".join(buf)
                if rem.strip():
                    current_lines = [rem]
                    current_units = buf_units
            continue

        # Never start a fresh chunk with a leading blank separator line.
        if not current_lines and not line.strip():
            continue

        added = line_units + (1 if current_lines else 0)
        if current_lines and current_units + added > max_units:
            _flush()
            if line.strip():
                current_lines = [line]
                current_units = line_units
        else:
            current_lines.append(line)
            current_units += added

    _flush()
    return tuple(chunks)


def _validate_http_url(url: str, *, require_https: bool = False) -> str:
    parsed = urlparse(url)
    allowed_schemes = ("https",) if require_https else ("https", "http")
    if parsed.scheme not in allowed_schemes or not parsed.netloc:
        expected = "https://" if require_https else "https:// or http://"
        raise ValueError(f"Invalid notification URL scheme or host (expected {expected}).")
    return url


class _NoRedirectHandler(HTTPRedirectHandler):
    """Disable automatic redirects so Authorization headers and bot tokens are never forwarded cross-origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        raise HTTPError(req.full_url, code, "Automatic redirects are disabled for notification sinks", headers, fp)


_NO_REDIRECT_OPENER = build_opener(_NoRedirectHandler())


def default_http_post(url: str, body: bytes, headers: Mapping[str, str], *, timeout: float = 15.0) -> int:
    _validate_http_url(url, require_https=False)
    req = Request(url, data=body, headers=dict(headers), method="POST")
    with _NO_REDIRECT_OPENER.open(req, timeout=timeout) as resp:  # noqa: S310 - scheme validated & redirects disabled
        return int(getattr(resp, "status", 200))


def _dest_hash(prefix: str, value: str) -> str:
    return f"{prefix}:{sha256(value.encode('utf-8')).hexdigest()[:16]}"


class DeliveryStore:
    """SQLite store tracking atomic delivery claims and per-chunk acknowledgments."""

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path).expanduser().resolve()
        if not self._path.parent.exists():
            os.makedirs(self._path.parent, mode=0o700, exist_ok=True)
            if os.name == "posix":
                os.chmod(self._path.parent, 0o700)
        # Pre-create brand-new SQLite files with mode 0600 before sqlite3 opens them.
        if not self._path.exists():
            try:
                fd = os.open(str(self._path), os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
                os.close(fd)
            except FileExistsError:
                pass
        if os.name == "posix":
            os.chmod(self._path, 0o600)
        self._init_schema()

    @property
    def path(self) -> Path:
        return self._path

    def _connect(self, *, isolation_level: str | None = "") -> sqlite3.Connection:
        conn = sqlite3.connect(self._path, timeout=15.0, isolation_level=isolation_level)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS deliveries (
                    channel TEXT NOT NULL,
                    destination_id TEXT NOT NULL,
                    session TEXT NOT NULL,
                    engine_id TEXT NOT NULL,
                    engine_version TEXT NOT NULL,
                    digest_hash TEXT NOT NULL,
                    status TEXT NOT NULL,
                    sent_at TEXT NOT NULL,
                    message_count INTEGER NOT NULL,
                    actionable_count INTEGER NOT NULL,
                    watch_count INTEGER NOT NULL,
                    PRIMARY KEY (channel, destination_id, session, engine_id, digest_hash)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS delivery_chunks (
                    channel TEXT NOT NULL,
                    destination_id TEXT NOT NULL,
                    session TEXT NOT NULL,
                    engine_id TEXT NOT NULL,
                    digest_hash TEXT NOT NULL,
                    chunk_index INTEGER NOT NULL,
                    sent_at TEXT NOT NULL,
                    PRIMARY KEY (channel, destination_id, session, engine_id, digest_hash, chunk_index)
                )
                """
            )

    def has_sent(
        self,
        *,
        channel: str,
        destination_id: str,
        session: date,
        engine_id: str,
        digest_hash: str,
    ) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM deliveries
                WHERE channel = ? AND destination_id = ? AND session = ?
                  AND engine_id = ? AND digest_hash = ? AND status = 'sent'
                LIMIT 1
                """,
                (channel, destination_id, session.isoformat(), engine_id, digest_hash),
            ).fetchone()
            return row is not None

    def reserve(
        self,
        *,
        channel: str,
        destination_id: str,
        session: date,
        engine_id: str,
        engine_version: str,
        digest_hash: str,
        actionable_count: int,
        watch_count: int,
    ) -> tuple[bool, frozenset[int]]:
        """Atomically claim a delivery lease before sending; returns (claimed, already_acked_chunks)."""
        conn = self._connect(isolation_level=None)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT status FROM deliveries
                WHERE channel = ? AND destination_id = ? AND session = ?
                  AND engine_id = ? AND digest_hash = ?
                """,
                (channel, destination_id, session.isoformat(), engine_id, digest_hash),
            ).fetchone()
            now_iso = datetime.now(timezone.utc).isoformat()
            if row is not None:
                if row["status"] in ("sent", "sending"):
                    conn.execute("ROLLBACK")
                    return False, frozenset()
                # Resuming a previously partial or failed attempt.
                conn.execute(
                    """
                    UPDATE deliveries
                    SET status = 'sending', sent_at = ?
                    WHERE channel = ? AND destination_id = ? AND session = ?
                      AND engine_id = ? AND digest_hash = ?
                    """,
                    (now_iso, channel, destination_id, session.isoformat(), engine_id, digest_hash),
                )
                acked_rows = conn.execute(
                    """
                    SELECT chunk_index FROM delivery_chunks
                    WHERE channel = ? AND destination_id = ? AND session = ?
                      AND engine_id = ? AND digest_hash = ?
                    """,
                    (channel, destination_id, session.isoformat(), engine_id, digest_hash),
                ).fetchall()
                conn.execute("COMMIT")
                return True, frozenset(int(r["chunk_index"]) for r in acked_rows)

            conn.execute(
                """
                INSERT INTO deliveries (
                    channel, destination_id, session, engine_id, engine_version, digest_hash,
                    status, sent_at, message_count, actionable_count, watch_count
                ) VALUES (?, ?, ?, ?, ?, ?, 'sending', ?, 0, ?, ?)
                """,
                (
                    channel,
                    destination_id,
                    session.isoformat(),
                    engine_id,
                    engine_version,
                    digest_hash,
                    now_iso,
                    actionable_count,
                    watch_count,
                ),
            )
            conn.execute("COMMIT")
            return True, frozenset()
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    def record_chunk_ack(
        self,
        *,
        channel: str,
        destination_id: str,
        session: date,
        engine_id: str,
        digest_hash: str,
        chunk_index: int,
    ) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO delivery_chunks (
                    channel, destination_id, session, engine_id, digest_hash, chunk_index, sent_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (channel, destination_id, session.isoformat(), engine_id, digest_hash, chunk_index, now_iso),
            )

    def finalize(
        self,
        *,
        channel: str,
        destination_id: str,
        session: date,
        engine_id: str,
        digest_hash: str,
        status: DeliveryStatus,
        message_count: int,
        sent_at: datetime | None = None,
    ) -> None:
        ts = (sent_at or datetime.now(timezone.utc)).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE deliveries
                SET status = ?, sent_at = ?, message_count = ?
                WHERE channel = ? AND destination_id = ? AND session = ?
                  AND engine_id = ? AND digest_hash = ?
                """,
                (status.value, ts, message_count, channel, destination_id, session.isoformat(), engine_id, digest_hash),
            )

    def list_recent(self, *, limit: int = 20) -> tuple[dict[str, Any], ...]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT channel, destination_id, session, engine_id, engine_version, digest_hash,
                       status, sent_at, message_count, actionable_count, watch_count
                FROM deliveries
                ORDER BY sent_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return tuple(dict(r) for r in rows)


@runtime_checkable
class NotificationSink(Protocol):
    channel: str
    destination_id: str

    def send(self, digest: SignalDigest) -> int: ...


class StdoutSink:
    """Write formatted signal digests to stdout (or any provided TextIO stream)."""

    channel = "stdout"
    destination_id = "stdout"

    def __init__(self, stream: TextIO | None = None) -> None:
        self._stream = stream

    def send(self, digest: SignalDigest) -> int:
        out = self._stream if self._stream is not None else sys.stdout
        out.write(digest.text + "\n")
        out.flush()
        return 1


class WebhookSink:
    """Deliver structured JSON digest payloads to an HTTP(S) webhook receiver (HTTPS required for credentials)."""

    channel = "webhook"

    def __init__(
        self,
        url: str,
        *,
        bearer_token: str | None = None,
        extra_headers: Mapping[str, str] | None = None,
        http_post: HttpPoster | None = None,
    ) -> None:
        token = (bearer_token or "").strip()
        extra = dict(extra_headers or {})
        parsed = urlparse(url)
        has_auth_header = any(k.strip().lower() == "authorization" for k in extra)
        has_credentials = bool(token or has_auth_header or parsed.username or parsed.password)
        self._url = _validate_http_url(url, require_https=has_credentials)
        self._bearer_token = token
        self._extra_headers = extra
        self._http_post = http_post or default_http_post
        self.destination_id = _dest_hash("webhook", self._url)

    def send(self, digest: SignalDigest) -> int:
        body = json.dumps(
            {"event": "slopberg.signal_digest", "digest": digest.to_dict()},
            ensure_ascii=True,
            allow_nan=False,
        ).encode("utf-8")
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "Slopberg/0.1",
            **self._extra_headers,
        }
        if self._bearer_token:
            headers["Authorization"] = f"Bearer {self._bearer_token}"
        try:
            status = self._http_post(self._url, body, headers)
        except HTTPError as exc:
            raise RuntimeError(f"Webhook delivery failed (HTTP {exc.code}).") from None
        except (URLError, OSError):
            raise RuntimeError("Webhook delivery failed (transport error).") from None
        if not (200 <= status < 300):
            raise RuntimeError(f"Webhook endpoint returned HTTP {status}.")
        return 1


class TelegramSink:
    """Deliver UTF-16 chunked digests over HTTPS via the official Telegram Bot API (`sendMessage`)."""

    channel = "telegram"

    def __init__(
        self,
        bot_token: str,
        chat_id: str,
        *,
        api_base: str = "https://api.telegram.org",
        http_post: HttpPoster | None = None,
        max_chunk_units: int = TELEGRAM_MAX_UTF16_UNITS,
    ) -> None:
        token = bot_token.strip()
        chat = str(chat_id).strip()
        if not token:
            raise ValueError("Telegram bot_token must be non-empty")
        if not chat:
            raise ValueError("Telegram chat_id must be non-empty")
        # Telegram bot tokens are transmitted in the endpoint path -> HTTPS is strictly required.
        base = _validate_http_url(api_base.rstrip("/"), require_https=True)
        self._bot_token = token
        self._chat_id = chat
        self._endpoint = f"{base}/bot{token}/sendMessage"
        self._http_post = http_post or default_http_post
        self._max_chunk_units = max_chunk_units
        self.destination_id = _dest_hash("telegram", f"{base}|{chat}")

    def send_chunks(
        self,
        digest: SignalDigest,
        *,
        skip_indices: frozenset[int] = frozenset(),
        on_chunk_sent: Callable[[int], None] | None = None,
    ) -> int:
        chunks = chunk_utf16_text(digest.text, max_units=self._max_chunk_units)
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "Slopberg/0.1",
        }
        sent_count = 0
        for idx, chunk in enumerate(chunks):
            if idx in skip_indices:
                continue
            body = json.dumps(
                {
                    "chat_id": self._chat_id,
                    "text": chunk,
                    "disable_web_page_preview": True,
                },
                ensure_ascii=True,
                allow_nan=False,
            ).encode("utf-8")
            try:
                status = self._http_post(self._endpoint, body, headers)
            except HTTPError as exc:
                raise RuntimeError(f"Telegram delivery failed on chunk {idx} (HTTP {exc.code}).") from None
            except (URLError, OSError):
                raise RuntimeError(f"Telegram delivery failed on chunk {idx} (transport error).") from None
            if not (200 <= status < 300):
                raise RuntimeError(f"Telegram API returned HTTP {status} on chunk {idx}.")
            sent_count += 1
            if on_chunk_sent is not None:
                on_chunk_sent(idx)
        return sent_count

    def send(self, digest: SignalDigest) -> int:
        return self.send_chunks(digest)


def deliver_digest(
    digest: SignalDigest,
    sink: NotificationSink,
    *,
    state_db: Path | str | None = None,
    dry_run: bool = False,
) -> DeliveryReceipt:
    """Deliver a SignalDigest through `sink` with atomic SQLite idempotency and chunk resume."""
    dest_id = getattr(sink, "destination_id", sink.channel)

    # Dry runs must never open/create SQLite state or report duplicate status.
    if dry_run:
        return DeliveryReceipt(
            channel=sink.channel,
            destination_id=dest_id,
            session=digest.as_of,
            engine_id=digest.engine_id,
            engine_version=digest.engine_version,
            digest_hash=digest.digest_hash,
            status=DeliveryStatus.DRY_RUN,
            sent_at=None,
            message_count=0,
            detail="Dry run; sink not invoked and state untouched.",
        )

    store = DeliveryStore(state_db) if state_db is not None else None
    acked_chunks: frozenset[int] = frozenset()
    if store is not None:
        claimed, acked_chunks = store.reserve(
            channel=sink.channel,
            destination_id=dest_id,
            session=digest.as_of,
            engine_id=digest.engine_id,
            engine_version=digest.engine_version,
            digest_hash=digest.digest_hash,
            actionable_count=digest.actionable_count,
            watch_count=digest.watch_count,
        )
        if not claimed:
            return DeliveryReceipt(
                channel=sink.channel,
                destination_id=dest_id,
                session=digest.as_of,
                engine_id=digest.engine_id,
                engine_version=digest.engine_version,
                digest_hash=digest.digest_hash,
                status=DeliveryStatus.SKIPPED_DUPLICATE,
                sent_at=None,
                message_count=0,
                detail="Already delivered or in-flight for this destination, session, and engine.",
            )

    newly_acked = 0
    try:
        if isinstance(sink, TelegramSink):
            def _on_ack(chunk_idx: int) -> None:
                nonlocal newly_acked
                newly_acked += 1
                if store is not None:
                    store.record_chunk_ack(
                        channel=sink.channel,
                        destination_id=dest_id,
                        session=digest.as_of,
                        engine_id=digest.engine_id,
                        digest_hash=digest.digest_hash,
                        chunk_index=chunk_idx,
                    )

            sent_now = sink.send_chunks(digest, skip_indices=acked_chunks, on_chunk_sent=_on_ack)
        else:
            sent_now = sink.send(digest)
            newly_acked = sent_now
    except Exception:
        if store is not None:
            total_acked = len(acked_chunks) + newly_acked
            fail_status = DeliveryStatus.PARTIAL if total_acked > 0 else DeliveryStatus.FAILED
            store.finalize(
                channel=sink.channel,
                destination_id=dest_id,
                session=digest.as_of,
                engine_id=digest.engine_id,
                digest_hash=digest.digest_hash,
                status=fail_status,
                message_count=total_acked,
            )
        raise

    now_utc = datetime.now(timezone.utc)
    total_count = len(acked_chunks) + sent_now
    if store is not None:
        store.finalize(
            channel=sink.channel,
            destination_id=dest_id,
            session=digest.as_of,
            engine_id=digest.engine_id,
            digest_hash=digest.digest_hash,
            status=DeliveryStatus.SENT,
            message_count=total_count,
            sent_at=now_utc,
        )
    return DeliveryReceipt(
        channel=sink.channel,
        destination_id=dest_id,
        session=digest.as_of,
        engine_id=digest.engine_id,
        engine_version=digest.engine_version,
        digest_hash=digest.digest_hash,
        status=DeliveryStatus.SENT,
        sent_at=now_utc,
        message_count=sent_now,
        detail=f"Delivered {sent_now} message(s) via {sink.channel}.",
    )
