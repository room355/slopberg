"""Immutable, strictly causal point-in-time (PIT) financial data models."""

from __future__ import annotations

from dataclasses import KW_ONLY, dataclass, field
from datetime import date, datetime, time, timezone
from functools import lru_cache
from math import isfinite
from types import MappingProxyType
from typing import Iterable, Mapping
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


@dataclass(frozen=True)
class PortfolioHistoryPoint:
    """Point-in-time historical portfolio performance point with fail-closed privacy redaction."""

    as_of: date
    known_at: datetime
    nav_index: float
    daily_return_pct: float
    cumulative_return_pct: float
    benchmark_symbol: str
    # Keep drawdown required without silently swapping two positional percentages.
    _: KW_ONLY
    benchmark_cumulative_return_pct: float | None = None
    drawdown_pct: float
    total_value: float | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "as_of", parse_iso_date(self.as_of))
        object.__setattr__(self, "known_at", parse_instant(self.known_at))
        _require_finite("nav_index", self.nav_index, required=True, positive=True)
        for field_name in ("daily_return_pct", "cumulative_return_pct", "drawdown_pct"):
            _require_finite(field_name, getattr(self, field_name), required=True)
        _require_finite("benchmark_cumulative_return_pct", self.benchmark_cumulative_return_pct, required=False)
        _require_finite("total_value", self.total_value, positive=True)

    def redact(self, mode: PrivacyMode | str) -> PortfolioHistoryPoint | None:
        normalized = parse_privacy_mode(mode)
        if normalized is PrivacyMode.PERSONAL:
            return self
        if normalized is PrivacyMode.ANALYTICS:
            return PortfolioHistoryPoint(
                as_of=self.as_of,
                known_at=self.known_at,
                nav_index=self.nav_index,
                daily_return_pct=self.daily_return_pct,
                cumulative_return_pct=self.cumulative_return_pct,
                benchmark_symbol=self.benchmark_symbol,
                benchmark_cumulative_return_pct=self.benchmark_cumulative_return_pct,
                drawdown_pct=self.drawdown_pct,
                total_value=None,
            )
        return None


@dataclass(frozen=True)
class TransactionRecord:
    """Single executed trade record (strictly personal privacy tier)."""

    transaction_id: str
    symbol: str
    trade_date: date
    known_at: datetime
    action: str
    quantity: float
    price: float
    fees: float = 0.0
    currency: str = "USD"
    note: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "trade_date", parse_iso_date(self.trade_date))
        object.__setattr__(self, "known_at", parse_instant(self.known_at))
        action_norm = str(self.action).strip().lower()
        if action_norm not in ("buy", "sell", "dividend", "deposit", "withdrawal"):
            raise ValueError(f"Unsupported transaction action: {self.action!r}")
        object.__setattr__(self, "action", action_norm)
        _require_finite("quantity", self.quantity, required=True, non_negative=True)
        _require_finite("price", self.price, required=True, non_negative=True)
        _require_finite("fees", self.fees, required=True, non_negative=True)


@dataclass(frozen=True)
class EarningsCallTurn:
    """Single speaker turn in an archived earnings call transcript."""

    symbol: str
    period: str
    event_time: datetime
    known_at: datetime
    section: str
    turn_index: int
    speaker: str
    role: str
    text: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "event_time", parse_instant(self.event_time))
        object.__setattr__(self, "known_at", parse_instant(self.known_at))
        if self.section not in ("prepared_remarks", "Q&A", "operator"):
            raise ValueError(f"Unsupported transcript section: {self.section!r}")
        if type(self.turn_index) is not int or self.turn_index < 0:
            raise ValueError("turn_index must be a non-negative integer")


@dataclass(frozen=True)
class DecisionEvent:
    """Strategy-agnostic user investment decision record (personal privacy tier)."""

    decision_id: str
    event_id: str
    symbol: str
    side: str
    session: date
    known_at: datetime
    decision: str
    engine_id: str
    note: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "session", parse_iso_date(self.session))
        object.__setattr__(self, "known_at", parse_instant(self.known_at))
        dec = str(self.decision).strip().lower()
        if dec not in ("watch", "plan", "skip"):
            raise ValueError(f"Unsupported decision action {self.decision!r}; expected watch, plan, or skip")
        object.__setattr__(self, "decision", dec)


SECTOR_ETFS = {
    "XLK": ("科技", "Tech"),
    "XLF": ("金融", "Financials"),
    "XLV": ("医疗", "Health Care"),
    "XLY": ("可选消费", "Cons. Disc."),
    "XLP": ("必选消费", "Cons. Staples"),
    "XLE": ("能源", "Energy"),
    "XLI": ("工业", "Industrials"),
    "XLB": ("材料", "Materials"),
    "XLU": ("公用事业", "Utilities"),
    "XLRE": ("房地产", "Real Estate"),
    "XLC": ("通信", "Comm. Services"),
}


@dataclass(frozen=True)
class MarketRiskSnapshot:
    """Point-in-time market regime, volatility, breadth, and cross-market context."""

    as_of: date
    known_at: datetime
    vix: float | None = None
    vix3m: float | None = None
    vix_term_ratio: float | None = None
    vix_regime: str | None = None
    spx_above_sma50_pct: float | None = None
    spx_above_sma200_pct: float | None = None
    ndx_above_sma50_pct: float | None = None
    ndx_above_sma200_pct: float | None = None
    cross_market: tuple[tuple[str, tuple[tuple[str, float | str | None], ...]], ...] = ()
    hy_oas_bp: float | None = None
    ig_oas_bp: float | None = None
    move_index: float | None = None
    nfci: float | None = None
    gamma_direction: str | None = None
    gamma_flip_spx: float | None = None
    sector_strength: tuple[Mapping[str, str | float | None], ...] = field(default=(), hash=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "as_of", parse_iso_date(self.as_of))
        object.__setattr__(self, "known_at", parse_instant(self.known_at))
        for name in ("vix", "vix3m", "move_index", "gamma_flip_spx"):
            _require_finite(name, getattr(self, name), positive=True)
        if self.vix_term_ratio is None and self.vix is not None and self.vix3m is not None:
            object.__setattr__(self, "vix_term_ratio", self.vix / self.vix3m)
        _require_finite("vix_term_ratio", self.vix_term_ratio, positive=True)
        for name in ("hy_oas_bp", "ig_oas_bp", "nfci"):
            _require_finite(name, getattr(self, name))
        for name in (
            "spx_above_sma50_pct",
            "spx_above_sma200_pct",
            "ndx_above_sma50_pct",
            "ndx_above_sma200_pct",
        ):
            value = getattr(self, name)
            _require_finite(name, value, non_negative=True)
            if value is not None and value > 100:
                raise ValueError(f"{name} exceeds 100 percent")
        if self.vix_regime is not None and not isinstance(self.vix_regime, str):
            raise ValueError("Invalid VIX regime")
        if self.gamma_direction not in (None, "positive", "negative"):
            raise ValueError("Invalid gamma direction")

        rows = {}
        for row in self.sector_strength:
            if not isinstance(row, Mapping) or not isinstance(row.get("symbol"), str):
                raise ValueError("Invalid sector entry")
            symbol = row["symbol"].strip().upper()
            if symbol not in SECTOR_ETFS:
                continue
            values = {}
            for horizon in ("5d", "20d", "60d"):
                for key in (f"ret_{horizon}_pct", f"excess_{horizon}_pct"):
                    if row.get(key) is not None:
                        _require_finite(key, row[key])
                        values[key] = row[key]
            if values:
                rows[symbol] = MappingProxyType({"symbol": symbol, **values})
        object.__setattr__(self, "sector_strength", tuple(rows.values()))
        object.__setattr__(
            self,
            "cross_market",
            tuple((str(k), tuple((str(fk), fv) for fk, fv in sorted(v))) for k, v in sorted(self.cross_market)),
        )

    @property
    def cross_market_dict(self) -> dict[str, dict[str, float | str | None]]:
        return {k: dict(v) for k, v in self.cross_market}
