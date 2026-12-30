"""Strategy-agnostic notification digests and idempotent delivery sinks."""

from .delivery import (
    TELEGRAM_MAX_UTF16_UNITS,
    DeliveryReceipt,
    DeliveryStatus,
    DeliveryStore,
    NotificationSink,
    StdoutSink,
    TelegramSink,
    WebhookSink,
    chunk_utf16_text,
    deliver_digest,
)
from .digest import SignalDigest, format_signal_digest

__all__ = [
    "TELEGRAM_MAX_UTF16_UNITS",
    "DeliveryReceipt",
    "DeliveryStatus",
    "DeliveryStore",
    "NotificationSink",
    "SignalDigest",
    "StdoutSink",
    "TelegramSink",
    "WebhookSink",
    "chunk_utf16_text",
    "deliver_digest",
    "format_signal_digest",
]
