"""HMAC-authenticated cursor pagination and strict field projection helpers for MCP tools."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from typing import Any, Mapping, Sequence, TypeVar

from slopberg.core.privacy import PrivacyMode, parse_privacy_mode

T = TypeVar("T")

_DEFAULT_CURSOR_KEY = secrets.token_bytes(32)


class McpInputError(ValueError):
    """Client-safe validation or cursor error carrying a machine-readable reason code."""

    def __init__(self, message: str, *, reason_code: str = "INVALID_ARGUMENTS") -> None:
        super().__init__(message)
        self.reason_code = reason_code


def query_fingerprint(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str, allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]


def _sign(body_b64: str, key: bytes) -> str:
    digest = hmac.new(key, body_b64.encode("ascii"), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest[:16]).decode("ascii").rstrip("=")


def encode_cursor(
    *,
    tool: str,
    fingerprint: str,
    offset: int,
    privacy_mode: PrivacyMode | str = PrivacyMode.RESEARCH,
    secret_key: bytes = _DEFAULT_CURSOR_KEY,
) -> str:
    if type(offset) is not int or offset < 0:
        raise ValueError("Cursor offset must be a non-negative integer")
    mode = parse_privacy_mode(privacy_mode)
    raw = json.dumps(
        {"t": tool, "fp": fingerprint, "p": mode.value, "o": offset},
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    body = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = _sign(body, secret_key)
    return f"{body}.{sig}"


def decode_cursor(
    cursor: str | None,
    *,
    tool: str,
    fingerprint: str,
    privacy_mode: PrivacyMode | str = PrivacyMode.RESEARCH,
    secret_key: bytes = _DEFAULT_CURSOR_KEY,
) -> int:
    if cursor is None:
        return 0
    if not isinstance(cursor, str) or not cursor or len(cursor) > 512 or cursor.count(".") != 1:
        raise McpInputError("Invalid pagination cursor.", reason_code="INVALID_CURSOR")
    body, sig = cursor.split(".", 1)
    expected_sig = _sign(body, secret_key)
    if not hmac.compare_digest(sig, expected_sig):
        raise McpInputError("Pagination cursor signature verification failed.", reason_code="INVALID_CURSOR")
    padding = "=" * (-len(body) % 4)
    try:
        decoded = base64.urlsafe_b64decode((body + padding).encode("ascii"))
        obj = json.loads(decoded.decode("utf-8"))
    except Exception as exc:
        raise McpInputError("Malformed pagination cursor.", reason_code="INVALID_CURSOR") from exc
    mode = parse_privacy_mode(privacy_mode)
    if (
        not isinstance(obj, dict)
        or set(obj.keys()) != {"t", "fp", "p", "o"}
        or obj["t"] != tool
        or obj["fp"] != fingerprint
        or obj["p"] != mode.value
        or type(obj["o"]) is not int
        or obj["o"] < 0
    ):
        raise McpInputError("Pagination cursor does not match this query or privacy tier.", reason_code="INVALID_CURSOR")
    return obj["o"]


def paginate(
    items: Sequence[T],
    *,
    tool: str,
    fingerprint: str,
    limit: int,
    cursor: str | None,
    privacy_mode: PrivacyMode | str = PrivacyMode.RESEARCH,
    secret_key: bytes = _DEFAULT_CURSOR_KEY,
) -> tuple[list[T], str | None, int]:
    """Slice a deterministic sequence using an HMAC-authenticated, privacy-bound cursor."""
    total = len(items)
    offset = decode_cursor(
        cursor,
        tool=tool,
        fingerprint=fingerprint,
        privacy_mode=privacy_mode,
        secret_key=secret_key,
    )
    if offset > total:
        raise McpInputError("Pagination cursor offset is out of range.", reason_code="INVALID_CURSOR")
    page = list(items[offset : offset + limit])
    next_offset = offset + len(page)
    next_cursor = (
        encode_cursor(
            tool=tool,
            fingerprint=fingerprint,
            offset=next_offset,
            privacy_mode=privacy_mode,
            secret_key=secret_key,
        )
        if next_offset < total
        else None
    )
    return page, next_cursor, total


def validate_fields(fields: Sequence[str] | None, *, allowed: frozenset[str], context: str = "fields") -> tuple[str, ...] | None:
    if fields is None:
        return None
    if isinstance(fields, (str, bytes)) or not isinstance(fields, Sequence):
        raise McpInputError(f"{context} must be an array of field names.", reason_code="INVALID_ARGUMENTS")
    cleaned: list[str] = []
    for raw in fields:
        if not isinstance(raw, str) or not raw.strip():
            raise McpInputError(f"{context} entries must be non-empty strings.", reason_code="INVALID_ARGUMENTS")
        name = raw.strip()
        if name not in allowed:
            supported = ", ".join(sorted(allowed))
            raise McpInputError(
                f"Unknown field {name!r} in {context}; allowed: {supported}",
                reason_code="UNKNOWN_FIELD",
            )
        if name not in cleaned:
            cleaned.append(name)
    if not cleaned:
        raise McpInputError(f"{context} cannot be empty when supplied.", reason_code="INVALID_ARGUMENTS")
    return tuple(cleaned)


def project_dict(
    row: Mapping[str, Any],
    fields: Sequence[str] | None,
    *,
    always_keep: tuple[str, ...] = (),
) -> dict[str, Any]:
    if fields is None:
        return dict(row)
    selected = tuple(dict.fromkeys((*always_keep, *fields)))
    return {k: row[k] for k in selected if k in row}
