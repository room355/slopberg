"""Immutable, strictly causal point-in-time (PIT) financial data models."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from functools import lru_cache
from math import isfinite
from typing import Iterable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .privacy import PrivacyMode, parse_privacy_mode

US_EQUITY_CLOSE = time(16, 0, 0)


@lru_cache(maxsize=8)
def get_timezone(name: str = "America/New_York") -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:
        raise RuntimeError(
            f"IANA timezone {name!r} is unavailable; install system tzdata or the Python 'tzdata' package."
        ) from exc


def parse_iso_date(value: date | str) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        raise ValueError(f"Expected ISO date string, got {type(value).__name__}")
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError(f"Date must be canonical YYYY-MM-DD, got {value!r}")
    return parsed


def parse_instant(value: datetime | str) -> datetime:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    else:
        raise ValueError(f"Expected timezone-aware datetime or ISO string, got {type(value).__name__}")
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"Timestamp must be timezone-aware, got {value!r}")
    return dt.astimezone(timezone.utc)


def close_cutoff(session: date | str, *, tz_name: str = "America/New_York", close_time: time = US_EQUITY_CLOSE) -> datetime:
    """Return the UTC instant of a trading session's regular market close."""
    session_day = parse_iso_date(session)
    return datetime.combine(session_day, close_time, tzinfo=get_timezone(tz_name)).astimezone(timezone.utc)


def is_visible(
    observation_date: date,
    known_at: datetime,
    *,
    as_of: date,
    cutoff_instant: datetime,
) -> bool:
    """True iff an observation existed on/before `as_of` AND was known on/before `cutoff_instant`."""
    aware_known = parse_instant(known_at)
    aware_cutoff = parse_instant(cutoff_instant)
    return observation_date <= as_of and aware_known <= aware_cutoff


def _require_finite(
    name: str,
    value: float | None,
    *,
    required: bool = False,
    positive: bool = False,
    non_negative: bool = False,
) -> None:
    if value is None:
        if required:
            raise ValueError(f"{name} is required and cannot be None")
        return
    if isinstance(value, bool) or type(value) not in (int, float) or not isfinite(value):
        raise ValueError(f"{name} must be a finite number, got {value!r}")
    if positive and value <= 0:
        raise ValueError(f"{name} must be positive, got {value!r}")
    if non_negative and value < 0:
        raise ValueError(f"{name} must be non-negative, got {value!r}")


@dataclass(frozen=True)
class Bar:
    """Single OHLCV price bar with distinct market-close and knowledge timestamps."""

    date: date
    open: float
    high: float
    low: float
    close: float
    volume: float
    close_at: datetime
    adjusted: bool = True
    known_at: datetime | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "date", parse_iso_date(self.date))
        parsed_close = parse_instant(self.close_at)
        object.__setattr__(self, "close_at", parsed_close)
        object.__setattr__(
            self,
            "known_at",
            parsed_close if self.known_at is None else parse_instant(self.known_at),
        )
        for field_name in ("open", "high", "low", "close"):
            _require_finite(field_name, getattr(self, field_name), required=True, positive=True)
        _require_finite("volume", self.volume, required=True, non_negative=True)
        if not (self.low <= min(self.open, self.close) <= max(self.open, self.close) <= self.high):
            raise ValueError(
                f"Invalid OHLC bounds on {self.date}: O={self.open} H={self.high} L={self.low} C={self.close}"
            )

    @property
    def effective_known_at(self) -> datetime:
        return self.known_at if self.known_at is not None else self.close_at


def filter_causal_bars(bars: Iterable[Bar], *, as_of: date, cutoff_instant: datetime) -> tuple[Bar, ...]:
    """Filter bars strictly causally (using distinct `effective_known_at`) in ascending session order."""
    aware_cutoff = parse_instant(cutoff_instant)
    visible = [
        bar
        for bar in bars
        if is_visible(bar.date, bar.effective_known_at, as_of=as_of, cutoff_instant=aware_cutoff)
    ]
    visible.sort(key=lambda b: b.date)
    prev: date | None = None
    for bar in visible:
        if prev is not None and bar.date <= prev:
            raise ValueError(f"Duplicate or out-of-order bar session: {bar.date}")
        prev = bar.date
    return tuple(visible)


@dataclass(frozen=True)
class FundamentalSnapshot:
    """Point-in-time issuer fundamental record keyed by period end and filing knowledge time."""

    symbol: str
    period_end: date
    known_at: datetime
    period_type: str = "quarterly"
    revenue: float | None = None
    operating_income: float | None = None
    net_income: float | None = None
    free_cash_flow: float | None = None
    diluted_eps: float | None = None
    revenue_yoy_pct: float | None = None
    eps_yoy_pct: float | None = None
    fcf_yoy_pct: float | None = None
    roe_pct: float | None = None
    debt_to_equity: float | None = None
    filing_ref: str = ""
    revision: int = 1

    def __post_init__(self) -> None:
        object.__setattr__(self, "period_end", parse_iso_date(self.period_end))
        object.__setattr__(self, "known_at", parse_instant(self.known_at))
        for field_name in (
            "revenue",
            "operating_income",
            "net_income",
            "free_cash_flow",
            "diluted_eps",
            "revenue_yoy_pct",
            "eps_yoy_pct",
            "fcf_yoy_pct",
            "roe_pct",
            "debt_to_equity",
        ):
            _require_finite(field_name, getattr(self, field_name))


@dataclass(frozen=True)
class ValuationSnapshot:
    """Point-in-time valuation multiples and bands."""

    symbol: str
    as_of: date
    known_at: datetime
    pe_ttm: float | None = None
    pe_percentile_3y: float | None = None
    pb: float | None = None
    ps: float | None = None
    earnings_yield_pct: float | None = None
    fair_value_low: float | None = None
    fair_value_base: float | None = None
    fair_value_high: float | None = None
    method: str = "composite"

    def __post_init__(self) -> None:
        object.__setattr__(self, "as_of", parse_iso_date(self.as_of))
        object.__setattr__(self, "known_at", parse_instant(self.known_at))
        for field_name in (
            "pe_ttm",
            "pe_percentile_3y",
            "pb",
            "ps",
            "earnings_yield_pct",
            "fair_value_low",
            "fair_value_base",
            "fair_value_high",
        ):
            _require_finite(field_name, getattr(self, field_name))


@dataclass(frozen=True)
class MacroPoint:
    """Single point-in-time macroeconomic observation."""

    series_id: str
    observation_date: date
    known_at: datetime
    value: float
    unit: str
    revision: int = 1

    def __post_init__(self) -> None:
        object.__setattr__(self, "observation_date", parse_iso_date(self.observation_date))
        object.__setattr__(self, "known_at", parse_instant(self.known_at))
        _require_finite("value", self.value, required=True)


@dataclass(frozen=True)
class PositionSnapshot:
    """Single held position with fail-closed privacy tier redaction."""

    symbol: str
    as_of: date
    known_at: datetime
    asset_class: str
    weight: float
    quantity: float | None = None
    market_price: float | None = None
    market_value: float | None = None
    cost_basis: float | None = None
    average_cost: float | None = None
    unrealized_pnl: float | None = None
    unrealized_pnl_pct: float | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "as_of", parse_iso_date(self.as_of))
        object.__setattr__(self, "known_at", parse_instant(self.known_at))
        _require_finite("weight", self.weight, required=True, non_negative=True)
        for field_name in (
            "quantity",
            "market_price",
            "market_value",
            "cost_basis",
            "average_cost",
            "unrealized_pnl",
            "unrealized_pnl_pct",
        ):
            _require_finite(field_name, getattr(self, field_name))

    def redact(self, mode: PrivacyMode | str) -> PositionSnapshot | None:
        normalized = parse_privacy_mode(mode)
        if normalized is PrivacyMode.PERSONAL:
            return self
        if normalized is PrivacyMode.ANALYTICS:
            return PositionSnapshot(
                symbol=self.symbol,
                as_of=self.as_of,
                known_at=self.known_at,
                asset_class=self.asset_class,
                weight=self.weight,
            )
        return None


@dataclass(frozen=True)
class PortfolioSnapshot:
    """Frozen portfolio view with authoritative asset-class weights and fail-closed redaction."""

    as_of: date
    known_at: datetime
    currency: str
    positions: tuple[PositionSnapshot, ...]
    asset_class_weights: tuple[tuple[str, float], ...]
    total_value: float | None = None
    total_cost_basis: float | None = None
    unrealized_pnl: float | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "as_of", parse_iso_date(self.as_of))
        object.__setattr__(self, "known_at", parse_instant(self.known_at))
        object.__setattr__(self, "positions", tuple(self.positions))
        object.__setattr__(self, "asset_class_weights", tuple(sorted(self.asset_class_weights)))
        for field_name in ("total_value", "total_cost_basis", "unrealized_pnl"):
            _require_finite(field_name, getattr(self, field_name))

    @property
    def asset_class_weight_map(self) -> dict[str, float]:
        return dict(self.asset_class_weights)

    def redact(self, mode: PrivacyMode | str) -> PortfolioSnapshot | None:
        normalized = parse_privacy_mode(mode)
        if normalized is PrivacyMode.PERSONAL:
            return self
        if normalized is PrivacyMode.ANALYTICS:
            redacted_positions = tuple(
                pos for item in self.positions if (pos := item.redact(normalized)) is not None
            )
            return PortfolioSnapshot(
                as_of=self.as_of,
                known_at=self.known_at,
                currency=self.currency,
                positions=redacted_positions,
                asset_class_weights=self.asset_class_weights,
                total_value=None,
                total_cost_basis=None,
                unrealized_pnl=None,
            )
        return None
