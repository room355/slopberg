"""Server-side privacy tiers enforced before querying data or evaluating signals."""

from __future__ import annotations

from enum import StrEnum


class PrivacyMode(StrEnum):
    """Access tier controlling private portfolio visibility."""

    RESEARCH = "research"
    ANALYTICS = "analytics"
    PERSONAL = "personal"


def parse_privacy_mode(value: str | PrivacyMode | None) -> PrivacyMode:
    if isinstance(value, PrivacyMode):
        return value
    if value is None:
        return PrivacyMode.RESEARCH
    normalized = str(value).strip().lower()
    try:
        return PrivacyMode(normalized)
    except ValueError as exc:
        allowed = ", ".join(mode.value for mode in PrivacyMode)
        raise ValueError(f"Unsupported privacy_mode {value!r}; expected one of: {allowed}") from exc
