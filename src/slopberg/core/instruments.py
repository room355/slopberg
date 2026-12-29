"""Effective-dated multi-asset instrument classification catalog."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import StrEnum
import json
from pathlib import Path
import re
from typing import Iterable, Mapping

from .pit import parse_iso_date

SYMBOL_RE = re.compile(r"^[A-Z0-9][A-Z0-9._=-]{0,31}$")


class AssetClass(StrEnum):
    EQUITY = "equity"
    EQUITY_ETF = "equity_etf"
    BOND_ETF = "bond_etf"
    COMMODITY_ETF = "commodity_etf"
    CASH_EQUIVALENT = "cash_equivalent"
    CRYPTO = "crypto"
    VOLATILITY_ETF = "volatility_etf"
    LEVERAGED_ETF = "leveraged_etf"
    OTHER = "other"


class CycleBucket(StrEnum):
    GROWTH_TECH = "growth_tech"
    CYCLICAL = "cyclical"
    DEFENSIVE = "defensive"
    FINANCIAL_RATE_SENSITIVE = "financial_rate_sensitive"
    BROAD_MARKET = "broad_market"
    NON_EQUITY = "non_equity"
    UNCLASSIFIED = "unclassified"


SECTOR_CYCLE_BUCKET: Mapping[str, CycleBucket] = {
    "Information Technology": CycleBucket.GROWTH_TECH,
    "Communication Services": CycleBucket.GROWTH_TECH,
    "Consumer Discretionary": CycleBucket.CYCLICAL,
    "Energy": CycleBucket.CYCLICAL,
    "Industrials": CycleBucket.CYCLICAL,
    "Materials": CycleBucket.CYCLICAL,
    "Consumer Staples": CycleBucket.DEFENSIVE,
    "Health Care": CycleBucket.DEFENSIVE,
    "Utilities": CycleBucket.DEFENSIVE,
    "Financials": CycleBucket.FINANCIAL_RATE_SENSITIVE,
    "Real Estate": CycleBucket.FINANCIAL_RATE_SENSITIVE,
    "Broad Market ETF": CycleBucket.BROAD_MARKET,
    "Fixed Income ETF": CycleBucket.NON_EQUITY,
    "Commodity ETF": CycleBucket.NON_EQUITY,
    "Treasury / Cash Equivalent": CycleBucket.NON_EQUITY,
    "Crypto Spot": CycleBucket.NON_EQUITY,
    "Volatility / Leveraged ETF": CycleBucket.NON_EQUITY,
}


def normalize_symbol(raw: str) -> str:
    """Normalize exchange-qualified or bare symbols to canonical uppercase ticker."""
    if not isinstance(raw, str):
        raise ValueError("Symbol must be a string")
    token = raw.strip().upper().split(":")[-1]
    if not token or not SYMBOL_RE.fullmatch(token):
        raise ValueError(f"Invalid instrument symbol: {raw!r}")
    return token


@dataclass(frozen=True)
class Instrument:
    """Effective-dated authoritative instrument metadata."""

    symbol: str
    asset_class: AssetClass
    sector: str = "Unclassified"
    cycle_bucket: CycleBucket = CycleBucket.UNCLASSIFIED
    exchange: str = ""
    name: str = ""
    currency: str = "USD"
    effective_from: date | None = None
    effective_to: date | None = None
    metadata: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "symbol", normalize_symbol(self.symbol))
        if isinstance(self.asset_class, str):
            object.__setattr__(self, "asset_class", AssetClass(self.asset_class))
        if isinstance(self.cycle_bucket, str):
            object.__setattr__(self, "cycle_bucket", CycleBucket(self.cycle_bucket))
        if self.effective_from is not None:
            object.__setattr__(self, "effective_from", parse_iso_date(self.effective_from))
        if self.effective_to is not None:
            object.__setattr__(self, "effective_to", parse_iso_date(self.effective_to))
        if self.effective_from and self.effective_to and self.effective_from > self.effective_to:
            raise ValueError(f"effective_from ({self.effective_from}) > effective_to ({self.effective_to})")
        object.__setattr__(self, "metadata", tuple(sorted(self.metadata)))

    def is_effective_on(self, session: date | None) -> bool:
        if session is None:
            return self.effective_to is None
        if self.effective_from is not None and session < self.effective_from:
            return False
        if self.effective_to is not None and session > self.effective_to:
            return False
        return True

    @property
    def is_cash_equivalent(self) -> bool:
        return self.asset_class is AssetClass.CASH_EQUIVALENT

    @property
    def is_equity_risk(self) -> bool:
        return self.asset_class in (AssetClass.EQUITY, AssetClass.EQUITY_ETF)

    @property
    def metadata_dict(self) -> dict[str, str]:
        return dict(self.metadata)


class InstrumentCatalog:
    """Extensible, effective-dated instrument registry.

    Unknown instruments stay explicitly `AssetClass.OTHER` / `CycleBucket.UNCLASSIFIED`
    rather than silently being treated as equities.
    """

    def __init__(self, entries: Iterable[Instrument] = ()) -> None:
        self._by_symbol: dict[str, list[Instrument]] = {}
        for item in entries:
            self.register(item)

    def register(self, instrument: Instrument) -> None:
        bucket = self._by_symbol.setdefault(instrument.symbol, [])
        bucket.append(instrument)
        bucket.sort(key=lambda row: row.effective_from or date.min)

    def extend(self, entries: Iterable[Instrument]) -> InstrumentCatalog:
        merged = InstrumentCatalog(self.all_entries())
        for item in entries:
            merged.register(item)
        return merged

    def all_entries(self) -> tuple[Instrument, ...]:
        rows: list[Instrument] = []
        for sym in sorted(self._by_symbol):
            rows.extend(self._by_symbol[sym])
        return tuple(rows)

    def resolve(self, symbol: str, *, as_of: date | None = None) -> Instrument:
        canonical = normalize_symbol(symbol)
        candidates = self._by_symbol.get(canonical, ())
        matches = [row for row in candidates if row.is_effective_on(as_of)]
        if matches:
            return matches[-1]
        if as_of is None and candidates:
            return candidates[-1]
        return Instrument(
            symbol=canonical,
            asset_class=AssetClass.OTHER,
            sector="Unclassified",
            cycle_bucket=CycleBucket.UNCLASSIFIED,
        )

    def list_instruments(
        self,
        *,
        as_of: date | None = None,
        asset_classes: Iterable[AssetClass | str] | None = None,
        sectors: Iterable[str] | None = None,
    ) -> tuple[Instrument, ...]:
        allowed_classes = {AssetClass(c) for c in asset_classes} if asset_classes else None
        allowed_sectors = {s.strip().lower() for s in sectors} if sectors else None
        results: list[Instrument] = []
        for sym in sorted(self._by_symbol):
            candidates = self._by_symbol[sym]
            matches = [row for row in candidates if row.is_effective_on(as_of)]
            if not matches:
                continue
            resolved = matches[-1]
            if allowed_classes and resolved.asset_class not in allowed_classes:
                continue
            if allowed_sectors and resolved.sector.strip().lower() not in allowed_sectors:
                continue
            results.append(resolved)
        return tuple(results)

    @classmethod
    def from_json_file(cls, path: Path) -> InstrumentCatalog:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        rows = payload.get("instruments", payload) if isinstance(payload, dict) else payload
        if not isinstance(rows, list):
            raise ValueError("Instruments JSON must contain a list or {'instruments': [...]}")
        entries: list[Instrument] = []
        for raw in rows:
            if not isinstance(raw, dict):
                raise ValueError("Each instrument entry must be a JSON object")
            sector = str(raw.get("sector") or "Unclassified")
            bucket_raw = raw.get("cycle_bucket")
            bucket = CycleBucket(bucket_raw) if bucket_raw else SECTOR_CYCLE_BUCKET.get(sector, CycleBucket.UNCLASSIFIED)
            meta = raw.get("metadata") or {}
            if not isinstance(meta, dict):
                raise ValueError("Instrument metadata must be an object")
            entries.append(
                Instrument(
                    symbol=str(raw["symbol"]),
                    asset_class=AssetClass(raw["asset_class"]),
                    sector=sector,
                    cycle_bucket=bucket,
                    exchange=str(raw.get("exchange") or ""),
                    name=str(raw.get("name") or ""),
                    currency=str(raw.get("currency") or "USD"),
                    effective_from=raw.get("effective_from"),
                    effective_to=raw.get("effective_to"),
                    metadata=tuple((str(k), str(v)) for k, v in meta.items()),
                )
            )
        return cls(entries)
