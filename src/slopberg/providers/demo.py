"""Zero-network deterministic multi-asset synthetic provider for demos and tests."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import math
from typing import Iterable

from slopberg.core.instruments import AssetClass, CycleBucket, Instrument, InstrumentCatalog, normalize_symbol
from slopberg.core.pit import (
    Bar,
    FundamentalSnapshot,
    MacroPoint,
    PortfolioSnapshot,
    PositionSnapshot,
    ValuationSnapshot,
    close_cutoff,
    filter_causal_bars,
    is_visible,
)
from slopberg.core.privacy import PrivacyMode

from .base import DataStatusReport, DatasetHealth, DatasetStatus


def _trading_days(start: date, end: date) -> tuple[date, ...]:
    days: list[date] = []
    cur = start
    while cur <= end:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return tuple(days)


def _default_instruments() -> tuple[Instrument, ...]:
    return (
        Instrument(
            symbol="AAPL",
            exchange="NASDAQ",
            name="Apple Inc.",
            asset_class=AssetClass.EQUITY,
            sector="Information Technology",
            cycle_bucket=CycleBucket.GROWTH_TECH,
        ),
        Instrument(
            symbol="MSFT",
            exchange="NASDAQ",
            name="Microsoft Corp.",
            asset_class=AssetClass.EQUITY,
            sector="Information Technology",
            cycle_bucket=CycleBucket.GROWTH_TECH,
        ),
        Instrument(
            symbol="XOM",
            exchange="NYSE",
            name="Exxon Mobil Corp.",
            asset_class=AssetClass.EQUITY,
            sector="Energy",
            cycle_bucket=CycleBucket.CYCLICAL,
        ),
        Instrument(
            symbol="SPY",
            exchange="NYSEARCA",
            name="SPDR S&P 500 ETF Trust",
            asset_class=AssetClass.EQUITY_ETF,
            sector="Broad Market ETF",
            cycle_bucket=CycleBucket.BROAD_MARKET,
        ),
        Instrument(
            symbol="TLT",
            exchange="NASDAQ",
            name="iShares 20+ Year Treasury Bond ETF",
            asset_class=AssetClass.BOND_ETF,
            sector="Fixed Income ETF",
            cycle_bucket=CycleBucket.NON_EQUITY,
        ),
        Instrument(
            symbol="SLV",
            exchange="NYSEARCA",
            name="iShares Silver Trust",
            asset_class=AssetClass.COMMODITY_ETF,
            sector="Commodity ETF",
            cycle_bucket=CycleBucket.NON_EQUITY,
        ),
        Instrument(
            symbol="SGOV",
            exchange="NYSEARCA",
            name="iShares 0-3 Month Treasury Bond ETF",
            asset_class=AssetClass.CASH_EQUIVALENT,
            sector="Treasury / Cash Equivalent",
            cycle_bucket=CycleBucket.NON_EQUITY,
        ),
    )


def _synth_series(days: tuple[date, ...], *, profile: str) -> tuple[Bar, ...]:
    n = len(days)
    bars: list[Bar] = []
    prev_close = 100.0
    for idx, day in enumerate(days):
        frac = idx / max(n - 1, 1)
        wave = math.sin(idx / 11.0) * 1.4 + math.cos(idx / 29.0) * 2.0
        if profile == "value_pullback":
            # Long-term upward franchise that pulls back sharply in the final 25 sessions.
            base = 175.0 + 55.0 * frac + wave * 1.6
            if idx >= n - 25:
                drop = (idx - (n - 25)) / 24.0
                base -= 44.0 * (drop ** 1.15)
            vol_base = 42_000_000.0
        elif profile == "overbought_rally":
            # Strong uptrend accelerating faster than EPS in the final 30 sessions.
            base = 340.0 + 210.0 * frac + wave * 2.4
            if idx >= n - 30:
                surge = (idx - (n - 30)) / 29.0
                base += 145.0 * (surge ** 1.15)
            vol_base = 24_000_000.0
        elif profile == "cyclical_fade":
            # Mid-range cyclical stock that softens late in the series.
            base = 108.0 + 18.0 * math.sin(frac * math.pi * 1.3) + wave * 1.1
            if idx >= n - 18:
                fade = (idx - (n - 18)) / 17.0
                base -= 14.0 * fade
            vol_base = 16_000_000.0
        elif profile == "steady_index":
            base = 470.0 + 130.0 * frac + wave * 2.0
            vol_base = 65_000_000.0
        elif profile == "bond_range":
            base = 92.0 - 4.0 * math.sin(frac * math.pi * 2.0) + math.cos(idx / 19.0) * 1.5
            vol_base = 28_000_000.0
        elif profile == "commodity_trend":
            base = 24.0 + 12.0 * frac + math.sin(idx / 9.0) * 0.7
            vol_base = 19_000_000.0
        else:  # cash_equivalent
            base = 100.15 + 0.35 * ((idx % 21) / 21.0)
            vol_base = 9_000_000.0

        close = round(max(1.0, base), 4)
        open_p = round(max(1.0, close if idx == 0 else (prev_close * 0.7 + close * 0.3)), 4)
        spread = 0.0005 if profile == "cash_equivalent" else 0.011
        high = round(max(open_p, close) * (1.0 + spread * (0.6 + 0.4 * abs(math.sin(idx)))), 4)
        low = round(min(open_p, close) * (1.0 - spread * (0.6 + 0.4 * abs(math.cos(idx)))), 4)
        volume = round(vol_base * (0.85 + 0.3 * abs(math.sin(idx / 5.0))), 2)
        bars.append(
            Bar(
                date=day,
                open=open_p,
                high=high,
                low=low,
                close=close,
                volume=volume,
                close_at=close_cutoff(day),
                adjusted=True,
            )
        )
        prev_close = close
    return tuple(bars)


def _synth_fundamentals(symbol: str, *, deteriorating: bool = False) -> tuple[FundamentalSnapshot, ...]:
    quarters = (
        date(2024, 3, 31),
        date(2024, 6, 30),
        date(2024, 9, 30),
        date(2024, 12, 31),
        date(2025, 3, 31),
        date(2025, 6, 30),
        date(2025, 9, 30),
        date(2025, 12, 31),
        date(2026, 3, 31),
        date(2026, 6, 30),
        date(2026, 9, 30),
    )
    rows: list[FundamentalSnapshot] = []
    for idx, q_end in enumerate(quarters):
        # Realistic 35-day SEC 10-Q / 10-K filing lag to exercise strict PIT causality.
        filing_dt = datetime.combine(q_end + timedelta(days=35), datetime.min.time(), tzinfo=timezone.utc).replace(hour=21)
        if deteriorating and idx >= len(quarters) - 2:
            rev = 74_000.0 - idx * 600.0
            op_inc = 3_200.0
            fcf = -450.0
            eps = 1.45
            rev_yoy = -6.5
            eps_yoy = -18.0
            fcf_yoy = -112.0
            roe = 7.5
            dte = 0.65
        else:
            rev = 58_000.0 + idx * 2_400.0
            op_inc = rev * 0.34
            fcf = rev * 0.27
            eps = round(1.85 + idx * 0.14, 3)
            rev_yoy = 11.5
            eps_yoy = 14.2
            fcf_yoy = 12.8
            roe = 32.0
            dte = 0.42
        rows.append(
            FundamentalSnapshot(
                symbol=symbol,
                period_end=q_end,
                known_at=filing_dt,
                period_type="quarterly",
                revenue=round(rev, 2),
                operating_income=round(op_inc, 2),
                net_income=round(op_inc * 0.82, 2),
                free_cash_flow=round(fcf, 2),
                diluted_eps=eps,
                revenue_yoy_pct=rev_yoy,
                eps_yoy_pct=eps_yoy,
                fcf_yoy_pct=fcf_yoy,
                roe_pct=roe,
                debt_to_equity=dte,
                filing_ref=f"DEMO-10Q-{symbol}-{q_end.isoformat()}",
                revision=1,
            )
        )
    return tuple(rows)


def _synth_valuations(
    symbol: str,
    bars: tuple[Bar, ...],
    fundamentals: tuple[FundamentalSnapshot, ...],
) -> tuple[ValuationSnapshot, ...]:
    if not fundamentals:
        return ()
    pe_history: list[float] = []
    snaps: list[ValuationSnapshot] = []
    for bar in bars:
        known_q = [q for q in fundamentals if is_visible(q.period_end, q.known_at, as_of=bar.date, cutoff_instant=bar.close_at)]
        if len(known_q) < 4:
            continue
        ttm_eps = sum(q.diluted_eps or 0.0 for q in known_q[-4:])
        if ttm_eps <= 0:
            continue
        pe = bar.close / ttm_eps
        pe_history.append(pe)
        window = pe_history[-756:]
        rank = sum(1 for item in window if item <= pe)
        pct = round(100.0 * rank / len(window), 2)
        median_pe = sorted(window)[len(window) // 2]
        fair_base = round(ttm_eps * median_pe, 2)
        snaps.append(
            ValuationSnapshot(
                symbol=symbol,
                as_of=bar.date,
                known_at=bar.close_at,
                pe_ttm=round(pe, 2),
                pe_percentile_3y=pct,
                pb=round(pe * 0.35, 2),
                ps=round(pe * 0.28, 2),
                earnings_yield_pct=round(100.0 / pe, 2),
                fair_value_low=round(fair_base * 0.85, 2),
                fair_value_base=fair_base,
                fair_value_high=round(fair_base * 1.15, 2),
                method="pit_ttm_pe_band",
            )
        )
    return tuple(snaps)


def _synth_macro(days: tuple[date, ...]) -> dict[str, tuple[MacroPoint, ...]]:
    dgs10: list[MacroPoint] = []
    unrate: list[MacroPoint] = []
    cpi: list[MacroPoint] = []
    for idx, day in enumerate(days):
        rate = round(4.15 + 0.35 * math.sin(idx / 65.0), 3)
        dgs10.append(MacroPoint("DGS10", day, close_cutoff(day), rate, "percent"))
        if day.day <= 3 and (not unrate or unrate[-1].observation_date.month != day.month):
            obs = date(day.year, day.month, 1)
            known = datetime.combine(obs + timedelta(days=5), datetime.min.time(), tzinfo=timezone.utc).replace(hour=13, minute=30)
            unrate.append(MacroPoint("UNRATE", obs, known, round(4.0 + 0.15 * math.sin(idx / 90.0), 2), "percent"))
            cpi_known = datetime.combine(obs + timedelta(days=12), datetime.min.time(), tzinfo=timezone.utc).replace(hour=13, minute=30)
            cpi.append(MacroPoint("CPI_YOY", obs, cpi_known, round(2.7 + 0.2 * math.cos(idx / 80.0), 2), "percent"))
    return {"DGS10": tuple(dgs10), "UNRATE": tuple(unrate), "CPI_YOY": tuple(cpi)}


class DemoProvider:
    """Self-contained multi-asset provider with strict PIT filtering and privacy redaction."""

    provider_id = "demo"

    def __init__(
        self,
        *,
        catalog: InstrumentCatalog | None = None,
        start: date = date(2024, 1, 2),
        end: date = date(2026, 12, 29),
    ) -> None:
        base_catalog = InstrumentCatalog(_default_instruments())
        self._catalog = base_catalog.extend(catalog.all_entries()) if catalog is not None else base_catalog
        self._days = _trading_days(start, end)
        self._profiles = {
            "AAPL": "value_pullback",
            "MSFT": "overbought_rally",
            "XOM": "cyclical_fade",
            "SPY": "steady_index",
            "TLT": "bond_range",
            "SLV": "commodity_trend",
            "SGOV": "cash_equivalent",
        }
        self._bars: dict[str, tuple[Bar, ...]] = {
            sym: _synth_series(self._days, profile=prof) for sym, prof in self._profiles.items()
        }
        self._fundamentals: dict[str, tuple[FundamentalSnapshot, ...]] = {
            "AAPL": _synth_fundamentals("AAPL"),
            "MSFT": _synth_fundamentals("MSFT"),
            "XOM": _synth_fundamentals("XOM", deteriorating=True),
        }
        self._valuations: dict[str, tuple[ValuationSnapshot, ...]] = {
            sym: _synth_valuations(sym, self._bars[sym], self._fundamentals[sym])
            for sym in self._fundamentals
        }
        self._macro = _synth_macro(self._days)
        # Holdings intentionally include equity, equity_etf, bond_etf, commodity_etf, and cash_equivalent.
        self._holdings_lots: dict[str, tuple[float, float]] = {
            "MSFT": (90.0, 375.0),
            "XOM": (180.0, 112.0),
            "SPY": (85.0, 505.0),
            "TLT": (220.0, 91.5),
            "SLV": (450.0, 26.5),
            "SGOV": (150.0, 100.25),
        }
        self._watchlist = ("AAPL",)

    def instrument_catalog(self) -> InstrumentCatalog:
        return self._catalog

    def latest_session(self) -> date:
        return self._days[-1]

    def list_instruments(self, *, as_of: date | None = None) -> tuple[Instrument, ...]:
        return self._catalog.list_instruments(as_of=as_of)

    def watchlist_symbols(self, *, as_of: date | None = None) -> tuple[str, ...]:
        return self._watchlist

    def get_bars(
        self,
        symbol: str,
        *,
        as_of: date,
        cutoff_instant: datetime,
        start: date | None = None,
    ) -> tuple[Bar, ...]:
        canonical = normalize_symbol(symbol)
        raw = self._bars.get(canonical, ())
        causal = filter_causal_bars(raw, as_of=as_of, cutoff_instant=cutoff_instant)
        if start is not None:
            causal = tuple(bar for bar in causal if bar.date >= start)
        return causal

    def get_fundamentals(
        self,
        symbol: str,
        *,
        as_of: date,
        cutoff_instant: datetime,
    ) -> tuple[FundamentalSnapshot, ...]:
        canonical = normalize_symbol(symbol)
        raw = self._fundamentals.get(canonical, ())
        return tuple(
            row for row in raw if is_visible(row.period_end, row.known_at, as_of=as_of, cutoff_instant=cutoff_instant)
        )

    def get_valuation(
        self,
        symbol: str,
        *,
        as_of: date,
        cutoff_instant: datetime,
    ) -> ValuationSnapshot | None:
        canonical = normalize_symbol(symbol)
        raw = self._valuations.get(canonical, ())
        eligible = [
            row for row in raw if is_visible(row.as_of, row.known_at, as_of=as_of, cutoff_instant=cutoff_instant)
        ]
        return eligible[-1] if eligible else None

    def get_macro_series(
        self,
        series_id: str,
        *,
        as_of: date,
        cutoff_instant: datetime,
        start: date | None = None,
    ) -> tuple[MacroPoint, ...]:
        raw = self._macro.get(series_id.strip().upper(), ())
        visible = [
            row for row in raw if is_visible(row.observation_date, row.known_at, as_of=as_of, cutoff_instant=cutoff_instant)
        ]
        if start is not None:
            visible = [row for row in visible if row.observation_date >= start]
        return tuple(visible)

    def get_portfolio_snapshot(
        self,
        *,
        as_of: date,
        cutoff_instant: datetime,
        privacy_mode: PrivacyMode | str,
    ) -> PortfolioSnapshot | None:
        from slopberg.core.privacy import parse_privacy_mode

        mode = parse_privacy_mode(privacy_mode)
        if mode is PrivacyMode.RESEARCH:
            return None
        raw_positions: list[tuple[str, Instrument, float, float, float, float, date, datetime]] = []
        total_mv = 0.0
        total_cost = 0.0
        latest_day: date | None = None
        latest_known: datetime | None = None
        for sym, (qty, avg_cost) in self._holdings_lots.items():
            bars = self.get_bars(sym, as_of=as_of, cutoff_instant=cutoff_instant)
            if not bars:
                continue
            bar = bars[-1]
            inst = self._catalog.resolve(sym, as_of=as_of)
            mv = qty * bar.close
            cb = qty * avg_cost
            total_mv += mv
            total_cost += cb
            latest_day = bar.date if latest_day is None else max(latest_day, bar.date)
            latest_known = bar.effective_known_at if latest_known is None else max(latest_known, bar.effective_known_at)
            raw_positions.append((sym, inst, qty, avg_cost, bar.close, mv, bar.date, bar.effective_known_at))
        if not raw_positions or total_mv <= 0 or latest_day is None or latest_known is None:
            return None

        positions: list[PositionSnapshot] = []
        class_totals: dict[str, float] = {}
        for sym, inst, qty, avg_cost, price, mv, p_day, p_known in raw_positions:
            weight = round(mv / total_mv, 6)
            cb = qty * avg_cost
            pnl = mv - cb
            pnl_pct = (pnl / cb) if cb > 0 else None
            class_totals[inst.asset_class.value] = class_totals.get(inst.asset_class.value, 0.0) + mv
            positions.append(
                PositionSnapshot(
                    symbol=sym,
                    as_of=p_day,
                    known_at=p_known,
                    asset_class=inst.asset_class.value,
                    weight=weight,
                    quantity=qty,
                    market_price=round(price, 4),
                    market_value=round(mv, 2),
                    cost_basis=round(cb, 2),
                    average_cost=round(avg_cost, 4),
                    unrealized_pnl=round(pnl, 2),
                    unrealized_pnl_pct=round(pnl_pct, 6) if pnl_pct is not None else None,
                )
            )
        class_weights = tuple(
            (cls_name, round(val / total_mv, 6)) for cls_name, val in sorted(class_totals.items())
        )
        full = PortfolioSnapshot(
            as_of=latest_day,
            known_at=latest_known,
            currency="USD",
            positions=tuple(positions),
            asset_class_weights=class_weights,
            total_value=round(total_mv, 2),
            total_cost_basis=round(total_cost, 2),
            unrealized_pnl=round(total_mv - total_cost, 2),
        )
        return full.redact(mode)

    def get_data_status(self, *, privacy_mode: PrivacyMode | str) -> DataStatusReport:
        from slopberg.core.privacy import parse_privacy_mode

        mode = parse_privacy_mode(privacy_mode)
        last_day = self._days[-1]
        last_known = close_cutoff(last_day)
        datasets: list[DatasetHealth] = [
            DatasetHealth(
                dataset="prices",
                status=DatasetStatus.READY,
                as_of=last_day,
                known_at=last_known,
                coverage_start=self._days[0],
                coverage_end=last_day,
                record_count=sum(len(v) for v in self._bars.values()),
                detail=f"{len(self._bars)} synthetic multi-asset instruments",
            ),
            DatasetHealth(
                dataset="fundamentals",
                status=DatasetStatus.READY,
                as_of=date(2026, 9, 30),
                known_at=max(row.known_at for rows in self._fundamentals.values() for row in rows),
                coverage_start=date(2024, 3, 31),
                coverage_end=date(2026, 9, 30),
                record_count=sum(len(v) for v in self._fundamentals.values()),
                detail=f"{len(self._fundamentals)} issuers with 35d filing lag",
            ),
            DatasetHealth(
                dataset="valuations",
                status=DatasetStatus.READY,
                as_of=last_day,
                known_at=last_known,
                coverage_start=self._days[0],
                coverage_end=last_day,
                record_count=sum(len(v) for v in self._valuations.values()),
                detail="PIT TTM PE band valuations",
            ),
            DatasetHealth(
                dataset="macro",
                status=DatasetStatus.READY,
                as_of=last_day,
                known_at=last_known,
                coverage_start=self._days[0],
                coverage_end=last_day,
                record_count=sum(len(v) for v in self._macro.values()),
                detail=", ".join(sorted(self._macro)),
            ),
        ]
        if mode is PrivacyMode.RESEARCH:
            datasets.append(
                DatasetHealth(
                    dataset="portfolio",
                    status=DatasetStatus.PERMISSION_DENIED,
                    reason_code="REDACTED_BY_PRIVACY_MODE",
                    detail="Portfolio data requires privacy_mode=analytics or personal",
                )
            )
        else:
            datasets.append(
                DatasetHealth(
                    dataset="portfolio",
                    status=DatasetStatus.READY,
                    as_of=last_day,
                    known_at=last_known,
                    coverage_start=self._days[0],
                    coverage_end=last_day,
                    record_count=len(self._holdings_lots),
                    detail=f"Multi-asset portfolio ({mode.value} view)",
                )
            )
        return DataStatusReport(provider_id=self.provider_id, privacy_mode=mode, datasets=tuple(datasets))


def create_provider(provider_id: str, *, catalog: InstrumentCatalog | None = None) -> DemoProvider:
    if provider_id == "demo":
        return DemoProvider(catalog=catalog)
    raise ValueError(f"Unsupported data provider {provider_id!r}; built-in providers in M1: demo")
