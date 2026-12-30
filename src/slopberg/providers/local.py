"""Local directory DataProvider backed by JSON/CSV files (synced via Yahoo/FRED/SEC or custom tools)."""

from __future__ import annotations

from datetime import date, datetime, timezone
import json
from math import isfinite
import os
from pathlib import Path
import tempfile
from typing import Any, Iterable

from slopberg.core.instruments import AssetClass, CycleBucket, Instrument, InstrumentCatalog, normalize_symbol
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
    close_cutoff,
    filter_causal_bars,
    is_visible,
    parse_instant,
    parse_iso_date,
)
from slopberg.core.privacy import PrivacyMode, parse_privacy_mode

from .base import DataStatusReport, DatasetHealth, DatasetStatus
from .csv_ledger import build_portfolio_history, build_portfolio_snapshot, load_transactions_csv

_MAX_MARKET_RISK_BYTES = 5 * 1024 * 1024


def _finite_number(token: str) -> float:
    value = float(token)
    if not isfinite(value):
        raise ValueError("Expected a finite number")
    return value


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(payload, indent=2, allow_nan=False)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def save_bars_json(path: Path, bars: Iterable[Bar]) -> None:
    rows = [
        {
            "date": b.date.isoformat(),
            "open": b.open,
            "high": b.high,
            "low": b.low,
            "close": b.close,
            "volume": b.volume,
            "close_at": b.close_at.isoformat(),
            "known_at": b.effective_known_at.isoformat(),
            "adjusted": b.adjusted,
        }
        for b in bars
    ]
    _atomic_write_json(path, {"bars": rows})


def save_macro_json(path: Path, points: Iterable[MacroPoint]) -> None:
    rows = [
        {
            "series_id": p.series_id,
            "observation_date": p.observation_date.isoformat(),
            "known_at": p.known_at.isoformat(),
            "value": p.value,
            "unit": p.unit,
            "revision": p.revision,
        }
        for p in points
    ]
    _atomic_write_json(path, {"points": rows})


def save_fundamentals_json(path: Path, records: Iterable[FundamentalSnapshot]) -> None:
    rows = [
        {
            "symbol": f.symbol,
            "period_end": f.period_end.isoformat(),
            "known_at": f.known_at.isoformat(),
            "period_type": f.period_type,
            "revenue": f.revenue,
            "operating_income": f.operating_income,
            "net_income": f.net_income,
            "free_cash_flow": f.free_cash_flow,
            "diluted_eps": f.diluted_eps,
            "revenue_yoy_pct": f.revenue_yoy_pct,
            "eps_yoy_pct": f.eps_yoy_pct,
            "fcf_yoy_pct": f.fcf_yoy_pct,
            "roe_pct": f.roe_pct,
            "debt_to_equity": f.debt_to_equity,
            "filing_ref": f.filing_ref,
            "revision": f.revision,
        }
        for f in records
    ]
    _atomic_write_json(path, {"records": rows})


class LocalCompositeProvider:
    """File-backed local-first provider reading standard JSON/CSV datasets under `data_dir`.

    Public discovery (`instrument_catalog`, `list_instruments`) is built exclusively from public
    datasets (`instruments.json`, `prices/`, `fundamentals/`, `valuations/`, `earnings_calls/`).
    Private datasets (`trades.csv`, `watchlist.json`, `decisions.json`) are deferred until
    authorized by server privacy mode, and malformed optional datasets fail cleanly in isolation.
    """

    provider_id = "local"

    def __init__(self, data_dir: Path | str, *, catalog: InstrumentCatalog | None = None) -> None:
        self._root = Path(data_dir).expanduser().resolve()
        self._dataset_errors: dict[str, str] = {}

        base_catalog = self._load_public_catalog()
        self._catalog = base_catalog.extend(catalog.all_entries()) if catalog is not None else base_catalog

        self._bars: dict[str, tuple[Bar, ...]] = self._load_isolated("prices", self._load_all_bars, {})
        self._fundamentals: dict[str, tuple[FundamentalSnapshot, ...]] = self._load_isolated(
            "fundamentals", self._load_all_fundamentals, {}
        )
        self._valuations: dict[str, tuple[ValuationSnapshot, ...]] = self._load_isolated(
            "valuations", self._load_all_valuations, {}
        )
        self._macro: dict[str, tuple[MacroPoint, ...]] = self._load_isolated("macro", self._load_all_macro, {})
        self._market_risk: tuple[MarketRiskSnapshot, ...] = self._load_isolated(
            "market_risk", self._load_market_risk, ()
        )
        self._earnings_calls: dict[str, tuple[EarningsCallTurn, ...]] = self._load_isolated(
            "earnings_calls", self._load_all_earnings_calls, {}
        )

        # Register ONLY symbols discovered from public market/fundamental datasets (never private trades/watchlist!).
        known_syms = {entry.symbol for entry in self._catalog.all_entries()}
        public_syms = (
            set(self._bars) | set(self._fundamentals) | set(self._valuations) | set(self._earnings_calls)
        )
        for sym in sorted(public_syms):
            if sym not in known_syms:
                self._catalog.register(
                    Instrument(
                        symbol=sym,
                        asset_class=AssetClass.OTHER,
                        sector="Unclassified",
                        cycle_bucket=CycleBucket.UNCLASSIFIED,
                    )
                )

        # Private datasets are lazily loaded ONLY when an authorized privacy mode requests them.
        self._transactions_loaded = False
        self._transactions_cache: tuple[TransactionRecord, ...] = ()
        self._watchlist_loaded = False
        self._watchlist_cache: tuple[str, ...] = ()
        self._decisions_loaded = False
        self._decisions_cache: tuple[DecisionEvent, ...] = ()

    @property
    def data_dir(self) -> Path:
        return self._root

    def _load_isolated(self, dataset: str, loader: Any, fallback: Any) -> Any:
        try:
            return loader()
        except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
            self._dataset_errors[dataset] = "VALIDATION_FAILED"
            return fallback

    def _load_public_catalog(self) -> InstrumentCatalog:
        inst_file = self._root / "instruments.json"
        if not inst_file.is_file():
            return InstrumentCatalog()
        try:
            return InstrumentCatalog.from_json_file(inst_file)
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
            self._dataset_errors["instruments"] = "VALIDATION_FAILED"
            return InstrumentCatalog()

    def _ensure_transactions(self) -> tuple[TransactionRecord, ...]:
        if not self._transactions_loaded:
            self._transactions_loaded = True
            self._transactions_cache = self._load_isolated(
                "transactions",
                lambda: load_transactions_csv(self._root / "trades.csv"),
                (),
            )
        return self._transactions_cache

    def _ensure_watchlist(self) -> tuple[str, ...]:
        if not self._watchlist_loaded:
            self._watchlist_loaded = True
            self._watchlist_cache = self._load_isolated("watchlist", self._load_watchlist, ())
        return self._watchlist_cache

    def _ensure_decisions(self) -> tuple[DecisionEvent, ...]:
        if not self._decisions_loaded:
            self._decisions_loaded = True
            self._decisions_cache = self._load_isolated("decisions", self._load_decisions, ())
        return self._decisions_cache

    def _load_all_bars(self) -> dict[str, tuple[Bar, ...]]:
        folder = self._root / "prices"
        out: dict[str, tuple[Bar, ...]] = {}
        if not folder.is_dir():
            return out
        for file in sorted(folder.glob("*.json")):
            sym = normalize_symbol(file.stem)
            raw = _read_json(file)
            rows = raw.get("bars", raw) if isinstance(raw, dict) else raw
            if not isinstance(rows, list):
                raise ValueError("Invalid bars JSON structure")
            bars = [
                Bar(
                    date=parse_iso_date(row["date"]),
                    open=float(row["open"]),
                    high=float(row["high"]),
                    low=float(row["low"]),
                    close=float(row["close"]),
                    volume=float(row.get("volume", 0.0)),
                    close_at=parse_instant(row["close_at"]) if row.get("close_at") else close_cutoff(row["date"]),
                    known_at=parse_instant(row["known_at"]) if row.get("known_at") else None,
                    adjusted=bool(row.get("adjusted", False)),
                )
                for row in rows
            ]
            bars.sort(key=lambda b: (b.date, b.effective_known_at))
            if bars:
                out[sym] = tuple(bars)
        return out

    def _load_all_fundamentals(self) -> dict[str, tuple[FundamentalSnapshot, ...]]:
        folder = self._root / "fundamentals"
        out: dict[str, tuple[FundamentalSnapshot, ...]] = {}
        if not folder.is_dir():
            return out
        for file in sorted(folder.glob("*.json")):
            sym = normalize_symbol(file.stem)
            raw = _read_json(file)
            rows = raw.get("records", raw) if isinstance(raw, dict) else raw
            if not isinstance(rows, list):
                raise ValueError("Invalid fundamentals JSON structure")
            items = [
                FundamentalSnapshot(
                    symbol=sym,
                    period_end=parse_iso_date(r["period_end"]),
                    known_at=parse_instant(r["known_at"]),
                    period_type=str(r.get("period_type") or "quarterly"),
                    revenue=r.get("revenue"),
                    operating_income=r.get("operating_income"),
                    net_income=r.get("net_income"),
                    free_cash_flow=r.get("free_cash_flow"),
                    diluted_eps=r.get("diluted_eps"),
                    revenue_yoy_pct=r.get("revenue_yoy_pct"),
                    eps_yoy_pct=r.get("eps_yoy_pct"),
                    fcf_yoy_pct=r.get("fcf_yoy_pct"),
                    roe_pct=r.get("roe_pct"),
                    debt_to_equity=r.get("debt_to_equity"),
                    filing_ref=str(r.get("filing_ref") or ""),
                    revision=int(r.get("revision") or 1),
                )
                for r in rows
            ]
            items.sort(key=lambda x: (x.period_end, x.known_at, x.revision))
            if items:
                out[sym] = tuple(items)
        return out

    def _load_all_valuations(self) -> dict[str, tuple[ValuationSnapshot, ...]]:
        folder = self._root / "valuations"
        out: dict[str, tuple[ValuationSnapshot, ...]] = {}
        if not folder.is_dir():
            return out
        for file in sorted(folder.glob("*.json")):
            sym = normalize_symbol(file.stem)
            raw = _read_json(file)
            rows = raw.get("valuations", raw) if isinstance(raw, dict) else raw
            if not isinstance(rows, list):
                raise ValueError("Invalid valuations JSON structure")
            items = [
                ValuationSnapshot(
                    symbol=sym,
                    as_of=parse_iso_date(r["as_of"]),
                    known_at=parse_instant(r["known_at"]) if r.get("known_at") else close_cutoff(r["as_of"]),
                    pe_ttm=r.get("pe_ttm"),
                    pe_percentile_3y=r.get("pe_percentile_3y"),
                    pb=r.get("pb"),
                    ps=r.get("ps"),
                    earnings_yield_pct=r.get("earnings_yield_pct"),
                    fair_value_low=r.get("fair_value_low"),
                    fair_value_base=r.get("fair_value_base"),
                    fair_value_high=r.get("fair_value_high"),
                    method=str(r.get("method") or "composite"),
                )
                for r in rows
            ]
            items.sort(key=lambda x: (x.as_of, x.known_at))
            if items:
                out[sym] = tuple(items)
        return out

    def _load_all_macro(self) -> dict[str, tuple[MacroPoint, ...]]:
        folder = self._root / "macro"
        out: dict[str, tuple[MacroPoint, ...]] = {}
        if not folder.is_dir():
            return out
        for file in sorted(folder.glob("*.json")):
            sid = normalize_symbol(file.stem)
            raw = _read_json(file)
            rows = raw.get("points", raw) if isinstance(raw, dict) else raw
            if not isinstance(rows, list):
                raise ValueError("Invalid macro JSON structure")
            items = [
                MacroPoint(
                    series_id=sid,
                    observation_date=parse_iso_date(r["observation_date"]),
                    known_at=parse_instant(r["known_at"]) if r.get("known_at") else close_cutoff(r["observation_date"]),
                    value=float(r["value"]),
                    unit=str(r.get("unit") or "index"),
                    revision=int(r.get("revision") or 1),
                )
                for r in rows
            ]
            items.sort(key=lambda x: (x.observation_date, x.known_at, x.revision))
            if items:
                out[sid] = tuple(items)
        return out

    def _load_market_risk(self) -> tuple[MarketRiskSnapshot, ...]:
        path = self._root / "market_risk.json"
        if path.is_symlink():
            raise ValueError("Market risk data cannot be a symlink")
        if not path.is_file():
            return ()
        # Bound the actual read and disallow following a link swapped in after the check.
        with open(path, "rb", opener=lambda p, flags: os.open(p, flags | getattr(os, "O_NOFOLLOW", 0))) as file:
            payload = file.read(_MAX_MARKET_RISK_BYTES + 1)
        if len(payload) > _MAX_MARKET_RISK_BYTES:
            raise ValueError("Market risk data exceeds 5 MiB")
        raw = json.loads(
            payload.decode("utf-8"), parse_int=_finite_number, parse_float=_finite_number, parse_constant=_finite_number
        )
        rows = raw.get("snapshots", [raw]) if isinstance(raw, dict) else raw
        if not isinstance(rows, list):
            raise ValueError("Invalid market risk JSON structure")
        snapshots = []
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("Invalid market risk snapshot")
            cross = row.pop("cross_market", {})
            if not isinstance(cross, dict):
                raise ValueError("Invalid cross-market observations")
            observations = []
            for metric, fields in cross.items():
                if not isinstance(fields, dict):
                    fields = {"value": fields}
                for key, value in fields.items():
                    if value is not None and not isinstance(value, str if key == "unit" else float):
                        raise ValueError("Invalid cross-market metric")
                observations.append((metric, tuple(fields.items())))
            snapshots.append(MarketRiskSnapshot(**row, cross_market=tuple(observations)))
        return tuple(sorted(snapshots, key=lambda s: (s.as_of, s.known_at)))

    def _load_all_earnings_calls(self) -> dict[str, tuple[EarningsCallTurn, ...]]:
        folder = self._root / "earnings_calls"
        out: dict[str, tuple[EarningsCallTurn, ...]] = {}
        if not folder.is_dir():
            return out
        for file in sorted(folder.glob("*.json")):
            sym = normalize_symbol(file.stem)
            raw = _read_json(file)
            rows = raw.get("turns", raw) if isinstance(raw, dict) else raw
            if not isinstance(rows, list):
                raise ValueError("Invalid earnings calls JSON structure")
            turns = [
                EarningsCallTurn(
                    symbol=sym,
                    period=str(r["period"]),
                    event_time=parse_instant(r["event_time"]),
                    known_at=parse_instant(r["known_at"]) if r.get("known_at") else parse_instant(r["event_time"]),
                    section=str(r.get("section") or "prepared_remarks"),
                    turn_index=int(r["turn_index"]),
                    speaker=str(r.get("speaker") or "Speaker"),
                    role=str(r.get("role") or "executive"),
                    text=str(r.get("text") or ""),
                )
                for r in rows
            ]
            turns.sort(key=lambda t: (t.event_time, t.turn_index))
            if turns:
                out[sym] = tuple(turns)
        return out

    def _load_watchlist(self) -> tuple[str, ...]:
        path = self._root / "watchlist.json"
        if not path.is_file():
            return ()
        raw = _read_json(path)
        items = raw.get("symbols", raw) if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            raise ValueError("Invalid watchlist JSON structure")
        return tuple(dict.fromkeys(normalize_symbol(s) for s in items))

    def _load_decisions(self) -> tuple[DecisionEvent, ...]:
        path = self._root / "decisions.json"
        if not path.is_file():
            return ()
        raw = _read_json(path)
        items = raw.get("decisions", raw) if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            raise ValueError("Invalid decisions JSON structure")
        out = [
            DecisionEvent(
                decision_id=str(r["decision_id"]),
                event_id=str(r["event_id"]),
                symbol=normalize_symbol(r["symbol"]),
                side=str(r["side"]),
                session=parse_iso_date(r["session"]),
                known_at=parse_instant(r["known_at"]),
                decision=str(r["decision"]),
                engine_id=str(r["engine_id"]),
                note=str(r.get("note") or ""),
            )
            for r in items
        ]
        out.sort(key=lambda d: (d.session, d.decision_id))
        return tuple(out)

    def instrument_catalog(self) -> InstrumentCatalog:
        return self._catalog

    def latest_session(self, *, now: datetime | str | None = None) -> date:
        """Select the latest visible, completed session (never advancing on future observations)."""
        effective_now = parse_instant(now) if now is not None else datetime.now(timezone.utc)
        dates: list[date] = []
        for rows in self._bars.values():
            for b in rows:
                if b.effective_known_at <= effective_now and b.close_at <= effective_now:
                    dates.append(b.date)
        for rows in self._macro.values():
            for p in rows:
                if p.known_at <= effective_now:
                    dates.append(p.observation_date)
        dates.extend(
            snap.as_of for snap in self._market_risk
            if is_visible(snap.as_of, snap.known_at, as_of=effective_now.date(), cutoff_instant=effective_now)
        )
        if dates:
            return max(dates)
        return effective_now.date()

    def list_instruments(self, *, as_of: date | None = None) -> tuple[Instrument, ...]:
        return self._catalog.list_instruments(as_of=as_of)

    def watchlist_symbols(self, *, as_of: date | None = None) -> tuple[str, ...]:
        return self._ensure_watchlist()

    def get_bars(self, symbol: str, *, as_of: date, cutoff_instant: datetime, start: date | None = None) -> tuple[Bar, ...]:
        canonical = normalize_symbol(symbol)
        causal = filter_causal_bars(self._bars.get(canonical, ()), as_of=as_of, cutoff_instant=cutoff_instant)
        if start is not None:
            causal = tuple(b for b in causal if b.date >= start)
        return causal

    def get_fundamentals(self, symbol: str, *, as_of: date, cutoff_instant: datetime) -> tuple[FundamentalSnapshot, ...]:
        canonical = normalize_symbol(symbol)
        return tuple(
            row
            for row in self._fundamentals.get(canonical, ())
            if is_visible(row.period_end, row.known_at, as_of=as_of, cutoff_instant=cutoff_instant)
        )

    def get_valuation(self, symbol: str, *, as_of: date, cutoff_instant: datetime) -> ValuationSnapshot | None:
        hist = self.get_valuation_history(symbol, as_of=as_of, cutoff_instant=cutoff_instant)
        return hist[-1] if hist else None

    def get_valuation_history(
        self, symbol: str, *, as_of: date, cutoff_instant: datetime, start: date | None = None
    ) -> tuple[ValuationSnapshot, ...]:
        canonical = normalize_symbol(symbol)
        rows = [
            v
            for v in self._valuations.get(canonical, ())
            if is_visible(v.as_of, v.known_at, as_of=as_of, cutoff_instant=cutoff_instant)
            and (start is None or v.as_of >= start)
        ]
        return tuple(rows)

    def list_macro_series(self) -> tuple[str, ...]:
        return tuple(sorted(self._macro))

    def get_macro_series(
        self, series_id: str, *, as_of: date, cutoff_instant: datetime, start: date | None = None
    ) -> tuple[MacroPoint, ...]:
        rows = [
            p
            for p in self._macro.get(normalize_symbol(series_id), ())
            if is_visible(p.observation_date, p.known_at, as_of=as_of, cutoff_instant=cutoff_instant)
            and (start is None or p.observation_date >= start)
        ]
        return tuple(rows)

    def get_market_risk(self, *, as_of: date, cutoff_instant: datetime) -> MarketRiskSnapshot | None:
        history = self.get_market_risk_history(as_of=as_of, cutoff_instant=cutoff_instant, limit=1)
        return history[-1] if history else None

    def get_market_risk_history(
        self, *, as_of: date, cutoff_instant: datetime, limit: int = 130
    ) -> tuple[MarketRiskSnapshot, ...]:
        """Return the most recent visible revision per session, oldest session first."""
        history: list[MarketRiskSnapshot] = []
        for snap in reversed(self._market_risk):
            if len(history) >= limit:
                break
            if history and history[-1].as_of == snap.as_of:
                continue
            if is_visible(snap.as_of, snap.known_at, as_of=as_of, cutoff_instant=cutoff_instant):
                history.append(snap)
        return tuple(reversed(history))

    def get_portfolio_snapshot(
        self, *, as_of: date, cutoff_instant: datetime, privacy_mode: PrivacyMode | str
    ) -> PortfolioSnapshot | None:
        mode = parse_privacy_mode(privacy_mode)
        if mode is PrivacyMode.RESEARCH:
            return None
        txs = self._ensure_transactions()
        if "transactions" in self._dataset_errors or not txs:
            return None
        try:
            return build_portfolio_snapshot(
                txs,
                self._bars,
                self._catalog,
                as_of=as_of,
                cutoff_instant=cutoff_instant,
                privacy_mode=mode,
            )
        except ValueError:
            self._dataset_errors["transactions"] = "VALIDATION_FAILED"
            return None

    def get_portfolio_history(
        self, *, as_of: date, cutoff_instant: datetime, privacy_mode: PrivacyMode | str, start: date | None = None
    ) -> tuple[PortfolioHistoryPoint, ...]:
        mode = parse_privacy_mode(privacy_mode)
        if mode is PrivacyMode.RESEARCH:
            return ()
        txs = self._ensure_transactions()
        if "transactions" in self._dataset_errors or not txs:
            return ()
        try:
            return build_portfolio_history(
                txs,
                self._bars,
                as_of=as_of,
                cutoff_instant=cutoff_instant,
                privacy_mode=mode,
                catalog=self._catalog,
                start=start,
            )
        except ValueError:
            self._dataset_errors["transactions"] = "VALIDATION_FAILED"
            return ()

    def get_transactions(
        self,
        *,
        as_of: date,
        cutoff_instant: datetime,
        privacy_mode: PrivacyMode | str,
        symbol: str | None = None,
        start: date | None = None,
    ) -> tuple[TransactionRecord, ...]:
        mode = parse_privacy_mode(privacy_mode)
        if mode is not PrivacyMode.PERSONAL:
            return ()
        txs = self._ensure_transactions()
        target = normalize_symbol(symbol) if symbol else None
        return tuple(
            tx
            for tx in txs
            if is_visible(tx.trade_date, tx.known_at, as_of=as_of, cutoff_instant=cutoff_instant)
            and (target is None or tx.symbol == target)
            and (start is None or tx.trade_date >= start)
        )

    def list_earnings_call_symbols(self, *, as_of: date, cutoff_instant: datetime) -> tuple[str, ...]:
        return tuple(
            sym
            for sym in sorted(self._earnings_calls)
            if self.get_earnings_call_turns(sym, as_of=as_of, cutoff_instant=cutoff_instant)
        )

    def get_earnings_call_turns(
        self, symbol: str, *, as_of: date, cutoff_instant: datetime
    ) -> tuple[EarningsCallTurn, ...]:
        canonical = normalize_symbol(symbol)
        return tuple(
            t
            for t in self._earnings_calls.get(canonical, ())
            if is_visible(t.event_time.date(), t.known_at, as_of=as_of, cutoff_instant=cutoff_instant)
        )

    def get_decisions(
        self,
        *,
        as_of: date,
        cutoff_instant: datetime,
        privacy_mode: PrivacyMode | str,
        symbol: str | None = None,
        start: date | None = None,
    ) -> tuple[DecisionEvent, ...]:
        mode = parse_privacy_mode(privacy_mode)
        if mode is not PrivacyMode.PERSONAL:
            return ()
        decisions = self._ensure_decisions()
        target = normalize_symbol(symbol) if symbol else None
        return tuple(
            d
            for d in decisions
            if is_visible(d.session, d.known_at, as_of=as_of, cutoff_instant=cutoff_instant)
            and (target is None or d.symbol == target)
            and (start is None or d.session >= start)
        )

    def _public_dataset_health(
        self,
        name: str,
        items: list[Any],
        *,
        missing_code: str,
        detail: str,
        date_fn: Any,
        known_fn: Any,
    ) -> DatasetHealth:
        if name in self._dataset_errors:
            return DatasetHealth(
                dataset=name,
                status=DatasetStatus.VALIDATION_FAILED,
                reason_code="VALIDATION_FAILED",
                detail=f"Local {name} dataset failed validation.",
            )
        if not items:
            return DatasetHealth(
                dataset=name,
                status=DatasetStatus.UNAVAILABLE,
                reason_code=missing_code,
                detail=detail,
            )
        dates = [date_fn(x) for x in items]
        knowns = [known_fn(x) for x in items]
        return DatasetHealth(
            dataset=name,
            status=DatasetStatus.READY,
            reason_code="OK",
            as_of=max(dates),
            known_at=max(knowns),
            coverage_start=min(dates),
            coverage_end=max(dates),
            record_count=len(items),
            detail=detail,
        )

    def get_data_status(self, *, privacy_mode: PrivacyMode | str) -> DataStatusReport:
        mode = parse_privacy_mode(privacy_mode)
        all_bars = [b for rows in self._bars.values() for b in rows]
        all_funds = [f for rows in self._fundamentals.values() for f in rows]
        all_vals = [v for rows in self._valuations.values() for v in rows]
        all_macro = [m for rows in self._macro.values() for m in rows]
        vix_fallback = self._macro.get("VIXCLS", ())
        all_turns = [t for rows in self._earnings_calls.values() for t in rows]

        datasets: list[DatasetHealth] = []
        if "instruments" in self._dataset_errors:
            datasets.append(
                DatasetHealth(
                    dataset="instruments",
                    status=DatasetStatus.VALIDATION_FAILED,
                    reason_code="VALIDATION_FAILED",
                    detail="Local instruments catalog failed validation.",
                )
            )
        datasets.extend(
            [
                self._public_dataset_health(
                "prices",
                all_bars,
                missing_code="NO_LOCAL_PRICES",
                detail=f"{len(self._bars)} local price series",
                date_fn=lambda b: b.date,
                known_fn=lambda b: b.effective_known_at,
            ),
            self._public_dataset_health(
                "fundamentals",
                all_funds,
                missing_code="NO_LOCAL_FUNDAMENTALS",
                detail=f"{len(self._fundamentals)} local issuers",
                date_fn=lambda f: f.period_end,
                known_fn=lambda f: f.known_at,
            ),
            self._public_dataset_health(
                "valuations",
                all_vals,
                missing_code="NO_LOCAL_VALUATIONS",
                detail=f"{len(self._valuations)} valuation files",
                date_fn=lambda v: v.as_of,
                known_fn=lambda v: v.known_at,
            ),
            self._public_dataset_health(
                "macro",
                all_macro,
                missing_code="NO_LOCAL_MACRO",
                detail=", ".join(sorted(self._macro)) or "none",
                date_fn=lambda m: m.observation_date,
                known_fn=lambda m: m.known_at,
            ),
            self._public_dataset_health(
                "market_risk",
                list(self._market_risk or vix_fallback),
                missing_code="NO_LOCAL_MARKET_RISK",
                detail="market_risk.json" if self._market_risk else (
                    "VIXCLS fallback" if vix_fallback else "No market_risk.json or VIXCLS"
                ),
                date_fn=lambda r: r.as_of if isinstance(r, MarketRiskSnapshot) else r.observation_date,
                known_fn=lambda r: r.known_at,
            ),
            self._public_dataset_health(
                "earnings_calls",
                all_turns,
                missing_code="NO_LOCAL_TRANSCRIPTS",
                detail=f"{len(self._earnings_calls)} transcript files",
                date_fn=lambda t: t.event_time.date(),
                known_fn=lambda t: t.known_at,
            ),
        ]
        )

        if mode is PrivacyMode.RESEARCH:
            datasets.append(DatasetHealth("portfolio", DatasetStatus.PERMISSION_DENIED, "REDACTED_BY_PRIVACY_MODE"))
            datasets.append(DatasetHealth("transactions", DatasetStatus.PERMISSION_DENIED, "REQUIRES_PERSONAL_PRIVACY_MODE"))
            datasets.append(DatasetHealth("decisions", DatasetStatus.PERMISSION_DENIED, "REQUIRES_PERSONAL_PRIVACY_MODE"))
        else:
            txs = self._ensure_transactions()
            session = self.latest_session()
            cutoff = close_cutoff(session)
            snap = self.get_portfolio_snapshot(as_of=session, cutoff_instant=cutoff, privacy_mode=mode)
            if "transactions" in self._dataset_errors:
                datasets.append(
                    DatasetHealth(
                        dataset="portfolio",
                        status=DatasetStatus.VALIDATION_FAILED,
                        reason_code="VALIDATION_FAILED",
                        detail="Local trades ledger failed validation.",
                    )
                )
            elif not txs:
                datasets.append(
                    DatasetHealth(
                        dataset="portfolio",
                        status=DatasetStatus.UNAVAILABLE,
                        reason_code="NO_LOCAL_LEDGER",
                        detail="No local trades ledger loaded.",
                    )
                )
            elif snap is None:
                datasets.append(
                    DatasetHealth(
                        dataset="portfolio",
                        status=DatasetStatus.UNAVAILABLE,
                        reason_code="UNPRICEABLE_HOLDINGS",
                        detail="Portfolio holdings could not be priced as of latest session.",
                    )
                )
            else:
                # Never leak raw transaction counts in ANALYTICS mode; report visible open positions only.
                datasets.append(
                    DatasetHealth(
                        dataset="portfolio",
                        status=DatasetStatus.READY,
                        reason_code="OK",
                        as_of=snap.as_of,
                        known_at=snap.known_at,
                        record_count=len(snap.positions),
                        detail=f"CSV ledger ({mode.value} view)",
                    )
                )

            if mode is PrivacyMode.PERSONAL:
                if "transactions" in self._dataset_errors:
                    datasets.append(
                        DatasetHealth("transactions", DatasetStatus.VALIDATION_FAILED, "VALIDATION_FAILED", detail="Invalid trades.csv")
                    )
                else:
                    datasets.append(
                        DatasetHealth(
                            dataset="transactions",
                            status=DatasetStatus.READY if txs else DatasetStatus.UNAVAILABLE,
                            reason_code="OK" if txs else "NO_LOCAL_LEDGER",
                            as_of=max(t.trade_date for t in txs) if txs else None,
                            known_at=max(t.known_at for t in txs) if txs else None,
                            record_count=len(txs),
                            detail="Local trades.csv",
                        )
                    )
                decisions = self._ensure_decisions()
                if "decisions" in self._dataset_errors:
                    datasets.append(
                        DatasetHealth("decisions", DatasetStatus.VALIDATION_FAILED, "VALIDATION_FAILED", detail="Invalid decisions.json")
                    )
                else:
                    datasets.append(
                        DatasetHealth(
                            dataset="decisions",
                            status=DatasetStatus.READY if decisions else DatasetStatus.UNAVAILABLE,
                            reason_code="OK" if decisions else "NO_LOCAL_DECISIONS",
                            as_of=max(d.session for d in decisions) if decisions else None,
                            known_at=max(d.known_at for d in decisions) if decisions else None,
                            record_count=len(decisions),
                            detail="Local decisions.json",
                        )
                    )
            else:
                datasets.append(DatasetHealth("transactions", DatasetStatus.PERMISSION_DENIED, "REQUIRES_PERSONAL_PRIVACY_MODE"))
                datasets.append(DatasetHealth("decisions", DatasetStatus.PERMISSION_DENIED, "REQUIRES_PERSONAL_PRIVACY_MODE"))

        return DataStatusReport(provider_id=self.provider_id, privacy_mode=mode, datasets=tuple(datasets))
