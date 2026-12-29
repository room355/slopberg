"""Pluggable read-only data provider protocol and typed dataset health diagnostics."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable

from slopberg.core.instruments import Instrument, InstrumentCatalog
from slopberg.core.pit import (
    Bar,
    DecisionEvent,
    EarningsCallTurn,
    FundamentalSnapshot,
    MacroPoint,
    MarketRiskSnapshot,
    PortfolioHistoryPoint,
    PortfolioSnapshot,
    TransactionRecord,
    ValuationSnapshot,
)
from slopberg.core.privacy import PrivacyMode


class DatasetStatus(StrEnum):
    READY = "ready"
    STALE = "stale"
    PARTIAL = "partial"
    UNCONFIGURED = "unconfigured"
    UNAVAILABLE = "unavailable"
    PERMISSION_DENIED = "permission_denied"
    VALIDATION_FAILED = "validation_failed"


@dataclass(frozen=True)
class DatasetHealth:
    dataset: str
    status: DatasetStatus
    reason_code: str = "OK"
    as_of: date | None = None
    known_at: datetime | None = None
    coverage_start: date | None = None
    coverage_end: date | None = None
    record_count: int = 0
    detail: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "dataset": self.dataset,
            "status": self.status.value,
            "reason_code": self.reason_code,
            "as_of": self.as_of.isoformat() if self.as_of else None,
            "known_at": self.known_at.isoformat() if self.known_at else None,
            "coverage_start": self.coverage_start.isoformat() if self.coverage_start else None,
            "coverage_end": self.coverage_end.isoformat() if self.coverage_end else None,
            "record_count": self.record_count,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class DataStatusReport:
    provider_id: str
    privacy_mode: PrivacyMode
    datasets: tuple[DatasetHealth, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "provider_id": self.provider_id,
            "privacy_mode": self.privacy_mode.value,
            "datasets": {item.dataset: item.to_dict() for item in self.datasets},
        }


@runtime_checkable
class DataProvider(Protocol):
    """Read-only, strictly point-in-time data source contract."""

    provider_id: str

    def instrument_catalog(self) -> InstrumentCatalog: ...

    def latest_session(self) -> date: ...

    def list_instruments(self, *, as_of: date | None = None) -> tuple[Instrument, ...]: ...

    def watchlist_symbols(self, *, as_of: date | None = None) -> tuple[str, ...]: ...

    def get_bars(
        self,
        symbol: str,
        *,
        as_of: date,
        cutoff_instant: datetime,
        start: date | None = None,
    ) -> tuple[Bar, ...]: ...

    def get_fundamentals(
        self,
        symbol: str,
        *,
        as_of: date,
        cutoff_instant: datetime,
    ) -> tuple[FundamentalSnapshot, ...]: ...

    def get_valuation(
        self,
        symbol: str,
        *,
        as_of: date,
        cutoff_instant: datetime,
    ) -> ValuationSnapshot | None: ...

    def get_valuation_history(
        self,
        symbol: str,
        *,
        as_of: date,
        cutoff_instant: datetime,
        start: date | None = None,
    ) -> tuple[ValuationSnapshot, ...]: ...

    def get_macro_series(
        self,
        series_id: str,
        *,
        as_of: date,
        cutoff_instant: datetime,
        start: date | None = None,
    ) -> tuple[MacroPoint, ...]: ...

    def list_macro_series(self) -> tuple[str, ...]: ...

    def get_market_risk(
        self,
        *,
        as_of: date,
        cutoff_instant: datetime,
    ) -> MarketRiskSnapshot | None: ...

    def get_portfolio_snapshot(
        self,
        *,
        as_of: date,
        cutoff_instant: datetime,
        privacy_mode: PrivacyMode | str,
    ) -> PortfolioSnapshot | None: ...

    def get_portfolio_history(
        self,
        *,
        as_of: date,
        cutoff_instant: datetime,
        privacy_mode: PrivacyMode | str,
        start: date | None = None,
    ) -> tuple[PortfolioHistoryPoint, ...]: ...

    def get_transactions(
        self,
        *,
        as_of: date,
        cutoff_instant: datetime,
        privacy_mode: PrivacyMode | str,
        symbol: str | None = None,
        start: date | None = None,
    ) -> tuple[TransactionRecord, ...]: ...

    def list_earnings_call_symbols(
        self,
        *,
        as_of: date,
        cutoff_instant: datetime,
    ) -> tuple[str, ...]: ...

    def get_earnings_call_turns(
        self,
        symbol: str,
        *,
        as_of: date,
        cutoff_instant: datetime,
    ) -> tuple[EarningsCallTurn, ...]: ...

    def get_decisions(
        self,
        *,
        as_of: date,
        cutoff_instant: datetime,
        privacy_mode: PrivacyMode | str,
        symbol: str | None = None,
        start: date | None = None,
    ) -> tuple[DecisionEvent, ...]: ...

    def get_data_status(self, *, privacy_mode: PrivacyMode | str) -> DataStatusReport: ...
