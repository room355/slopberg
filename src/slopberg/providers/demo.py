"""Zero-network deterministic multi-asset synthetic provider for demos and tests."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import math
from pathlib import Path
from typing import Iterable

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
    PositionSnapshot,
    TransactionRecord,
    ValuationSnapshot,
    close_cutoff,
    filter_causal_bars,
    is_visible,
    parse_instant,
)
from slopberg.core.privacy import PrivacyMode, parse_privacy_mode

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


def _synth_earnings_calls() -> dict[str, tuple[EarningsCallTurn, ...]]:
    specs = {
        "AAPL": (
            (
                "2026Q1",
                datetime(2026, 5, 1, 21, 0, tzinfo=timezone.utc),
                "Services gross margin expanded 90 bps YoY while active installed base reached a new all-time high across all geographies.",
                "On-device AI feature adoption is driving shorter upgrade cycles in flagship tiers with disciplined operating expense growth.",
                "We returned $29 billion to shareholders via buybacks and dividends while keeping net cash neutral as our long-term target.",
            ),
            (
                "2026Q2",
                datetime(2026, 8, 1, 21, 0, tzinfo=timezone.utc),
                "Services revenue grew 13% YoY with strong subscription retention, offsetting seasonal hardware softness.",
                "Component cost inflation remained manageable through multi-year supply agreements and product mix optimization.",
                "Capital expenditure stays focused on private cloud compute infrastructure supporting AI services.",
            ),
            (
                "2026Q3",
                datetime(2026, 11, 2, 21, 0, tzinfo=timezone.utc),
                "Gross margin held above 46% despite FX headwinds, supported by double-digit Services growth and silicon efficiency.",
                "Management guided next-quarter revenue growth in the mid-to-high single digits with stable gross margin.",
                "Free cash flow remained robust, enabling continued share repurchase authorization.",
            ),
        ),
        "MSFT": (
            (
                "2026Q1",
                datetime(2026, 4, 29, 21, 30, tzinfo=timezone.utc),
                "Cloud revenue accelerated 24% YoY as enterprise AI workload demand exceeded near-term datacenter capacity.",
                "Capital expenditure increased to expand GPU clusters and long-lived datacenter leases with multi-year contracted backlog.",
                "Commercial remaining performance obligations expanded to record levels with stable operating margin.",
            ),
            (
                "2026Q2",
                datetime(2026, 7, 29, 21, 30, tzinfo=timezone.utc),
                "AI infrastructure utilization improved sequentially while enterprise Copilot seat expansion drove higher ARPU.",
                "Depreciation expense rose alongside datacenter buildouts, partially offset by software efficiency and cloud mix.",
                "Management reiterated disciplined OpEx growth below revenue growth for the fiscal year.",
            ),
            (
                "2026Q3",
                datetime(2026, 10, 28, 21, 30, tzinfo=timezone.utc),
                "Cloud demand remained capacity-constrained in key regions; management expects new capacity to come online next half.",
                "Gross margin eased modestly due to AI infrastructure scaling while operating cash flow grew double digits.",
                "Guidance calls for sustained cloud momentum alongside moderating CapEx intensity over the next four quarters.",
            ),
        ),
        "XOM": (
            (
                "2026Q1",
                datetime(2026, 5, 2, 14, 30, tzinfo=timezone.utc),
                "Upstream production met plan in the Permian and Guyana while refining margins compressed on softer distillate cracks.",
                "Capital spending stayed within annual guidance as major chemical expansion projects entered commissioning.",
                "Shareholder distributions remained prioritized despite cyclical commodity price volatility.",
            ),
            (
                "2026Q2",
                datetime(2026, 8, 2, 14, 30, tzinfo=timezone.utc),
                "Lower realized crude prices and narrower chemical spreads weighed on quarterly operating cash flow.",
                "Higher project CapEx and working capital outflows pushed free cash flow negative for the quarter.",
                "Management emphasized structural cost reductions and portfolio divestments to defend dividend coverage.",
            ),
            (
                "2026Q3",
                datetime(2026, 11, 1, 14, 30, tzinfo=timezone.utc),
                "Revenue contracted YoY on softer energy prices while free cash flow remained negative due to turnaround CapEx.",
                "Management expects capital intensity to normalize next year once offshore projects ramp to full run-rate.",
                "Analysts questioned buyback pace if crude prices remain below mid-cycle assumptions.",
            ),
        ),
    }
    out: dict[str, tuple[EarningsCallTurn, ...]] = {}
    for sym, quarters in specs.items():
        turns: list[EarningsCallTurn] = []
        for period, evt_dt, prep1, qa1, qa2 in quarters:
            known = evt_dt + timedelta(hours=2)
            turns.extend(
                (
                    EarningsCallTurn(sym, period, evt_dt, known, "prepared_remarks", 0, "Chief Executive Officer", "executive", prep1),
                    EarningsCallTurn(sym, period, evt_dt, known, "Q&A", 1, "Chief Financial Officer", "executive", qa1),
                    EarningsCallTurn(sym, period, evt_dt, known, "Q&A", 2, "Chief Financial Officer", "executive", qa2),
                )
            )
        out[sym] = tuple(turns)
    return out


def _synth_transactions() -> tuple[TransactionRecord, ...]:
    return (
        TransactionRecord("tx-001", "MSFT", date(2024, 2, 15), close_cutoff(date(2024, 2, 15)), "buy", 50.0, 360.0, 0.0, "USD", "Initial core entry"),
        TransactionRecord("tx-002", "MSFT", date(2024, 9, 10), close_cutoff(date(2024, 9, 10)), "buy", 40.0, 393.75, 0.0, "USD", "Add on pullback"),
        TransactionRecord("tx-003", "XOM", date(2024, 4, 18), close_cutoff(date(2024, 4, 18)), "buy", 180.0, 112.0, 0.0, "USD", "Energy allocation"),
        TransactionRecord("tx-004", "SPY", date(2024, 1, 16), close_cutoff(date(2024, 1, 16)), "buy", 85.0, 505.0, 0.0, "USD", "Broad equity index core"),
        TransactionRecord("tx-005", "TLT", date(2024, 5, 22), close_cutoff(date(2024, 5, 22)), "buy", 220.0, 91.5, 0.0, "USD", "Duration hedge"),
        TransactionRecord("tx-006", "SLV", date(2024, 6, 12), close_cutoff(date(2024, 6, 12)), "buy", 450.0, 26.5, 0.0, "USD", "Commodity diversification"),
        TransactionRecord("tx-007", "SGOV", date(2024, 3, 5), close_cutoff(date(2024, 3, 5)), "buy", 150.0, 100.25, 0.0, "USD", "Cash reserve"),
    )


def _synth_decisions() -> tuple[DecisionEvent, ...]:
    return (
        DecisionEvent(
            decision_id="dec-001",
            event_id="sig-demo-aapl-20261224",
            symbol="AAPL",
            side="buy",
            session=date(2026, 12, 24),
            known_at=datetime(2026, 12, 24, 22, 15, tzinfo=timezone.utc),
            decision="plan",
            engine_id="value-momentum-v1",
            note="Staged entry candidate after oversold pullback; review position sizing.",
        ),
        DecisionEvent(
            decision_id="dec-002",
            event_id="sig-demo-xom-20261228",
            symbol="XOM",
            side="trim",
            session=date(2026, 12, 28),
            known_at=datetime(2026, 12, 28, 22, 5, tzinfo=timezone.utc),
            decision="watch",
            engine_id="value-momentum-v1",
            note="Review Q3 negative FCF and capital intensity before trimming.",
        ),
    )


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
        self._earnings_calls = _synth_earnings_calls()
        self._transactions = _synth_transactions()
        self._decisions = _synth_decisions()
        self._market_risk_by_day: dict[date, MarketRiskSnapshot] = {}
        dgs10_series = self._macro["DGS10"]
        for idx, day in enumerate(self._days):
            vix = round(16.2 + 3.8 * math.sin(idx / 41.0) + 1.1 * math.cos(idx / 17.0), 2)
            vix3m = round(vix * (1.08 + 0.05 * math.cos(idx / 53.0)), 2)
            ratio = round(vix / vix3m, 4)
            regime = "backwardation" if ratio >= 1.0 else ("elevated" if vix >= 22.0 else "contango_normal")
            spx50 = round(max(10.0, min(95.0, 62.0 + 18.0 * math.sin(idx / 37.0))), 2)
            spx200 = round(max(15.0, min(95.0, 68.0 + 12.0 * math.sin(idx / 61.0))), 2)
            ndx50 = round(max(10.0, min(95.0, 58.0 + 20.0 * math.cos(idx / 33.0))), 2)
            ndx200 = round(max(15.0, min(95.0, 66.0 + 14.0 * math.cos(idx / 57.0))), 2)
            dgs10_val = dgs10_series[idx].value
            dgs10_5d_bp = round((dgs10_val - dgs10_series[idx - 5].value) * 100.0, 1) if idx >= 5 else 0.0
            stress = (vix - 16.0) / 5.0 + 0.5 * math.sin(idx / 75.0)
            cross = (
                ("dgs10", (("value", dgs10_val), ("unit", "percent"), ("change_5d_bp", dgs10_5d_bp))),
                ("dxy", (("value", round(103.5 + 2.5 * math.cos(idx / 45.0), 2)), ("unit", "index"), ("change_5d_pct", round(0.45 * math.sin(idx / 11.0), 2)), ("change_20d_pct", round(1.1 * math.cos(idx / 29.0), 2)))),
                ("wti", (("value", round(74.0 + 8.0 * math.sin(idx / 55.0), 2)), ("unit", "usd_bbl"), ("change_5d_pct", round(1.4 * math.cos(idx / 15.0), 2)))),
                ("gold", (("value", round(2350.0 + 280.0 * (idx / max(len(self._days) - 1, 1)), 2)), ("unit", "usd_oz"), ("change_5d_pct", round(0.9 * math.sin(idx / 19.0), 2)))),
            )
            self._market_risk_by_day[day] = MarketRiskSnapshot(
                as_of=day,
                known_at=close_cutoff(day),
                vix=vix,
                vix3m=vix3m,
                vix_term_ratio=ratio,
                vix_regime=regime,
                spx_above_sma50_pct=spx50,
                spx_above_sma200_pct=spx200,
                ndx_above_sma50_pct=ndx50,
                ndx_above_sma200_pct=ndx200,
                cross_market=cross,
                hy_oas_bp=round(340 + 65 * stress, 1),
                ig_oas_bp=round(92 + 14 * stress + 4 * math.sin(idx / 34.0), 1),
                move_index=round(101 + 14 * stress + 9 * math.cos(idx / 24.0), 2),
                nfci=round(-0.38 + 0.18 * stress, 3),
            )

    def _fifo_holdings(self, *, as_of: date, cutoff_instant: datetime) -> dict[str, tuple[float, float, datetime]]:
        """Reconstruct strictly causal FIFO open quantities and cost basis from visible trades."""
        lots_by_sym: dict[str, list[list[float]]] = {}
        latest_tx_known: dict[str, datetime] = {}
        visible_tx = [
            tx
            for tx in self._transactions
            if is_visible(tx.trade_date, tx.known_at, as_of=as_of, cutoff_instant=cutoff_instant)
        ]
        visible_tx.sort(key=lambda t: (t.trade_date, t.known_at, t.transaction_id))
        for tx in visible_tx:
            if tx.action == "buy" and tx.quantity > 0:
                unit_cost = (tx.quantity * tx.price + tx.fees) / tx.quantity
                lots_by_sym.setdefault(tx.symbol, []).append([tx.quantity, unit_cost])
                prev_k = latest_tx_known.get(tx.symbol)
                latest_tx_known[tx.symbol] = tx.known_at if prev_k is None else max(prev_k, tx.known_at)
            elif tx.action == "sell" and tx.quantity > 0:
                rem = tx.quantity
                lots = lots_by_sym.get(tx.symbol, [])
                while rem > 1e-9 and lots:
                    take = min(rem, lots[0][0])
                    lots[0][0] -= take
                    rem -= take
                    if lots[0][0] <= 1e-9:
                        lots.pop(0)
                prev_k = latest_tx_known.get(tx.symbol)
                latest_tx_known[tx.symbol] = tx.known_at if prev_k is None else max(prev_k, tx.known_at)
        out: dict[str, tuple[float, float, datetime]] = {}
        for sym, lots in lots_by_sym.items():
            total_qty = sum(lot[0] for lot in lots)
            if total_qty <= 1e-9:
                continue
            total_cost = sum(lot[0] * lot[1] for lot in lots)
            out[sym] = (total_qty, total_cost / total_qty, latest_tx_known[sym])
        return out

    def instrument_catalog(self) -> InstrumentCatalog:
        return self._catalog

    def latest_session(self) -> date:
        if not self._days:
            raise ValueError("DemoProvider has no trading sessions in the configured date range")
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
        history = self.get_valuation_history(symbol, as_of=as_of, cutoff_instant=cutoff_instant)
        return history[-1] if history else None

    def get_valuation_history(
        self,
        symbol: str,
        *,
        as_of: date,
        cutoff_instant: datetime,
        start: date | None = None,
    ) -> tuple[ValuationSnapshot, ...]:
        canonical = normalize_symbol(symbol)
        raw = self._valuations.get(canonical, ())
        eligible = [
            row for row in raw if is_visible(row.as_of, row.known_at, as_of=as_of, cutoff_instant=cutoff_instant)
        ]
        if start is not None:
            eligible = [row for row in eligible if row.as_of >= start]
        return tuple(eligible)

    def list_macro_series(self) -> tuple[str, ...]:
        return tuple(sorted(self._macro))

    def get_market_risk(
        self,
        *,
        as_of: date,
        cutoff_instant: datetime,
    ) -> MarketRiskSnapshot | None:
        exact = self._market_risk_by_day.get(as_of)
        if exact and is_visible(exact.as_of, exact.known_at, as_of=as_of, cutoff_instant=cutoff_instant):
            return exact
        for snap in reversed(self._market_risk_by_day.values()):
            if is_visible(snap.as_of, snap.known_at, as_of=as_of, cutoff_instant=cutoff_instant):
                return snap
        return None

    def get_market_risk_history(
        self, *, as_of: date, cutoff_instant: datetime, limit: int = 130
    ) -> tuple[MarketRiskSnapshot, ...]:
        """Read exact demo sessions via the provider's public snapshot lookup."""
        history: list[MarketRiskSnapshot] = []
        cutoff = parse_instant(cutoff_instant)
        for day in reversed(self._days):
            if len(history) >= limit:
                break
            if day > as_of or close_cutoff(day) > cutoff:
                continue
            try:
                snap = self.get_market_risk(as_of=day, cutoff_instant=cutoff)
            except NotImplementedError:
                continue
            if snap and snap.as_of == day and is_visible(snap.as_of, snap.known_at, as_of=as_of, cutoff_instant=cutoff):
                history.append(snap)
        return tuple(reversed(history))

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
        mode = parse_privacy_mode(privacy_mode)
        if mode is PrivacyMode.RESEARCH:
            return None
        holdings = self._fifo_holdings(as_of=as_of, cutoff_instant=cutoff_instant)
        if not holdings:
            return None
        raw_positions: list[tuple[str, Instrument, float, float, float, float, date, datetime]] = []
        total_mv = 0.0
        total_cost = 0.0
        latest_day: date | None = None
        latest_known: datetime | None = None
        for sym, (qty, avg_cost, tx_known) in holdings.items():
            bars = self.get_bars(sym, as_of=as_of, cutoff_instant=cutoff_instant)
            if not bars:
                continue
            bar = bars[-1]
            inst = self._catalog.resolve(sym, as_of=as_of)
            mv = qty * bar.close
            cb = qty * avg_cost
            pos_known = max(bar.effective_known_at, tx_known)
            total_mv += mv
            total_cost += cb
            latest_day = bar.date if latest_day is None else max(latest_day, bar.date)
            latest_known = pos_known if latest_known is None else max(latest_known, pos_known)
            raw_positions.append((sym, inst, qty, avg_cost, bar.close, mv, bar.date, pos_known))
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

    def get_portfolio_history(
        self,
        *,
        as_of: date,
        cutoff_instant: datetime,
        privacy_mode: PrivacyMode | str,
        start: date | None = None,
    ) -> tuple[PortfolioHistoryPoint, ...]:
        mode = parse_privacy_mode(privacy_mode)
        if mode is PrivacyMode.RESEARCH:
            return ()
        spy_bars = self.get_bars("SPY", as_of=as_of, cutoff_instant=cutoff_instant)
        if not spy_bars:
            return ()
        bar_maps: dict[str, dict[date, Bar]] = {
            sym: {b.date: b for b in self.get_bars(sym, as_of=as_of, cutoff_instant=cutoff_instant)}
            for sym in self._bars
        }
        visible_tx = [
            tx
            for tx in self._transactions
            if is_visible(tx.trade_date, tx.known_at, as_of=as_of, cutoff_instant=cutoff_instant)
        ]
        tx_by_day: dict[date, list[TransactionRecord]] = {}
        for tx in sorted(visible_tx, key=lambda t: (t.trade_date, t.known_at, t.transaction_id)):
            tx_by_day.setdefault(tx.trade_date, []).append(tx)

        qty_by_sym: dict[str, float] = {}
        nav = 100.0
        peak_nav = 100.0
        prev_val: float | None = None
        spy_base: float | None = None
        points: list[PortfolioHistoryPoint] = []

        for spy_bar in spy_bars:
            day = spy_bar.date
            day_cutoff = min(cutoff_instant, spy_bar.effective_known_at)
            cash_flow = 0.0
            latest_known = spy_bar.effective_known_at
            for tx in tx_by_day.get(day, ()):
                if tx.known_at > day_cutoff:
                    continue
                latest_known = max(latest_known, tx.known_at)
                if tx.action == "buy":
                    qty_by_sym[tx.symbol] = qty_by_sym.get(tx.symbol, 0.0) + tx.quantity
                    cash_flow += tx.quantity * tx.price + tx.fees
                elif tx.action == "sell":
                    qty_by_sym[tx.symbol] = max(0.0, qty_by_sym.get(tx.symbol, 0.0) - tx.quantity)
                    cash_flow -= max(0.0, tx.quantity * tx.price - tx.fees)
            active = {sym: q for sym, q in qty_by_sym.items() if q > 1e-9}
            if not active:
                continue
            total_val = 0.0
            complete = True
            for sym, qty in active.items():
                b = bar_maps.get(sym, {}).get(day)
                if b is None:
                    complete = False
                    break
                total_val += qty * b.close
                latest_known = max(latest_known, b.effective_known_at)
            if not complete or total_val <= 0:
                continue
            if prev_val is None:
                daily_ret = 0.0
                spy_base = spy_bar.close
            else:
                denom = prev_val + max(cash_flow, 0.0)
                daily_ret = ((total_val - cash_flow) / prev_val - 1.0) if cash_flow < 0 else (total_val / denom - 1.0) if denom > 0 else 0.0
                nav *= 1.0 + daily_ret
            peak_nav = max(peak_nav, nav)
            cum_ret_pct = round(nav - 100.0, 4)
            bench_ret_pct = round((spy_bar.close / (spy_base or spy_bar.close) - 1.0) * 100.0, 4)
            dd_pct = round((nav / peak_nav - 1.0) * 100.0, 4)
            prev_val = total_val
            if start is not None and day < start:
                continue
            point = PortfolioHistoryPoint(
                as_of=day,
                known_at=latest_known,
                nav_index=round(nav, 4),
                daily_return_pct=round(daily_ret * 100.0, 4),
                cumulative_return_pct=cum_ret_pct,
                benchmark_symbol="SPY",
                benchmark_cumulative_return_pct=bench_ret_pct,
                drawdown_pct=dd_pct,
                total_value=round(total_val, 2),
            )
            redacted = point.redact(mode)
            if redacted is not None:
                points.append(redacted)
        return tuple(points)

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
        target_sym = normalize_symbol(symbol) if symbol else None
        rows = [
            tx
            for tx in self._transactions
            if is_visible(tx.trade_date, tx.known_at, as_of=as_of, cutoff_instant=cutoff_instant)
            and (target_sym is None or tx.symbol == target_sym)
            and (start is None or tx.trade_date >= start)
        ]
        rows.sort(key=lambda r: (r.trade_date, r.transaction_id))
        return tuple(rows)

    def list_earnings_call_symbols(
        self,
        *,
        as_of: date,
        cutoff_instant: datetime,
    ) -> tuple[str, ...]:
        available: list[str] = []
        for sym in sorted(self._earnings_calls):
            if self.get_earnings_call_turns(sym, as_of=as_of, cutoff_instant=cutoff_instant):
                available.append(sym)
        return tuple(available)

    def get_earnings_call_turns(
        self,
        symbol: str,
        *,
        as_of: date,
        cutoff_instant: datetime,
    ) -> tuple[EarningsCallTurn, ...]:
        canonical = normalize_symbol(symbol)
        raw = self._earnings_calls.get(canonical, ())
        visible = [
            turn
            for turn in raw
            if is_visible(turn.event_time.date(), turn.known_at, as_of=as_of, cutoff_instant=cutoff_instant)
        ]
        visible.sort(key=lambda t: (t.event_time, t.turn_index))
        return tuple(visible)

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
        target_sym = normalize_symbol(symbol) if symbol else None
        rows = [
            dec
            for dec in self._decisions
            if is_visible(dec.session, dec.known_at, as_of=as_of, cutoff_instant=cutoff_instant)
            and (target_sym is None or dec.symbol == target_sym)
            and (start is None or dec.session >= start)
        ]
        rows.sort(key=lambda d: (d.session, d.decision_id))
        return tuple(rows)

    def get_data_status(self, *, privacy_mode: PrivacyMode | str) -> DataStatusReport:
        mode = parse_privacy_mode(privacy_mode)
        all_bars = [b for rows in self._bars.values() for b in rows]
        all_funds = [f for rows in self._fundamentals.values() for f in rows]
        all_vals = [v for rows in self._valuations.values() for v in rows]
        all_macro = [m for rows in self._macro.values() for m in rows]
        all_turns = [t for turns in self._earnings_calls.values() for t in turns]
        last_day = self._days[-1] if self._days else None
        last_known = close_cutoff(last_day) if last_day is not None else None

        datasets: list[DatasetHealth] = [
            DatasetHealth(
                dataset="prices",
                status=DatasetStatus.READY if all_bars else DatasetStatus.UNAVAILABLE,
                reason_code="OK" if all_bars else "EMPTY_DATASET",
                as_of=max(b.date for b in all_bars) if all_bars else None,
                known_at=max(b.effective_known_at for b in all_bars) if all_bars else None,
                coverage_start=min(b.date for b in all_bars) if all_bars else None,
                coverage_end=max(b.date for b in all_bars) if all_bars else None,
                record_count=len(all_bars),
                detail=f"{len(self._bars)} synthetic multi-asset instruments",
            ),
            DatasetHealth(
                dataset="fundamentals",
                status=DatasetStatus.READY if all_funds else DatasetStatus.UNAVAILABLE,
                reason_code="OK" if all_funds else "EMPTY_DATASET",
                as_of=max(f.period_end for f in all_funds) if all_funds else None,
                known_at=max(f.known_at for f in all_funds) if all_funds else None,
                coverage_start=min(f.period_end for f in all_funds) if all_funds else None,
                coverage_end=max(f.period_end for f in all_funds) if all_funds else None,
                record_count=len(all_funds),
                detail=f"{len(self._fundamentals)} issuers with 35d filing lag",
            ),
            DatasetHealth(
                dataset="valuations",
                status=DatasetStatus.READY if all_vals else DatasetStatus.UNAVAILABLE,
                reason_code="OK" if all_vals else "EMPTY_DATASET",
                as_of=max(v.as_of for v in all_vals) if all_vals else None,
                known_at=max(v.known_at for v in all_vals) if all_vals else None,
                coverage_start=min(v.as_of for v in all_vals) if all_vals else None,
                coverage_end=max(v.as_of for v in all_vals) if all_vals else None,
                record_count=len(all_vals),
                detail="PIT TTM PE band valuations",
            ),
            DatasetHealth(
                dataset="macro",
                status=DatasetStatus.READY if all_macro else DatasetStatus.UNAVAILABLE,
                reason_code="OK" if all_macro else "EMPTY_DATASET",
                as_of=max(m.observation_date for m in all_macro) if all_macro else None,
                known_at=max(m.known_at for m in all_macro) if all_macro else None,
                coverage_start=min(m.observation_date for m in all_macro) if all_macro else None,
                coverage_end=max(m.observation_date for m in all_macro) if all_macro else None,
                record_count=len(all_macro),
                detail=", ".join(sorted(self._macro)),
            ),
            DatasetHealth(
                dataset="market_risk",
                status=DatasetStatus.READY if self._market_risk_by_day else DatasetStatus.UNAVAILABLE,
                reason_code="OK" if self._market_risk_by_day else "EMPTY_DATASET",
                as_of=last_day,
                known_at=last_known,
                coverage_start=self._days[0] if self._days else None,
                coverage_end=last_day,
                record_count=len(self._market_risk_by_day),
                detail="VIX term structure, index breadth, credit, and cross-market indicators",
            ),
            DatasetHealth(
                dataset="earnings_calls",
                status=DatasetStatus.READY if all_turns else DatasetStatus.UNAVAILABLE,
                reason_code="OK" if all_turns else "EMPTY_DATASET",
                as_of=max(t.event_time.date() for t in all_turns) if all_turns else None,
                known_at=max(t.known_at for t in all_turns) if all_turns else None,
                coverage_start=min(t.event_time.date() for t in all_turns) if all_turns else None,
                coverage_end=max(t.event_time.date() for t in all_turns) if all_turns else None,
                record_count=len(all_turns),
                detail=f"{len(self._earnings_calls)} issuers with synthetic quarterly transcripts",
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
            datasets.append(
                DatasetHealth(
                    dataset="transactions",
                    status=DatasetStatus.PERMISSION_DENIED,
                    reason_code="REQUIRES_PERSONAL_PRIVACY_MODE",
                    detail="Transactions require privacy_mode=personal",
                )
            )
        elif mode is PrivacyMode.ANALYTICS:
            datasets.append(
                DatasetHealth(
                    dataset="portfolio",
                    status=DatasetStatus.READY if all_bars else DatasetStatus.UNAVAILABLE,
                    reason_code="OK" if all_bars else "EMPTY_DATASET",
                    as_of=last_day,
                    known_at=last_known,
                    coverage_start=self._days[0] if self._days else None,
                    coverage_end=last_day,
                    record_count=len(self._holdings_lots) if all_bars else 0,
                    detail="Multi-asset portfolio (analytics view, monetary values redacted)",
                )
            )
            datasets.append(
                DatasetHealth(
                    dataset="transactions",
                    status=DatasetStatus.PERMISSION_DENIED,
                    reason_code="REQUIRES_PERSONAL_PRIVACY_MODE",
                    detail="Transactions require privacy_mode=personal",
                )
            )
        else:
            datasets.append(
                DatasetHealth(
                    dataset="portfolio",
                    status=DatasetStatus.READY if all_bars else DatasetStatus.UNAVAILABLE,
                    reason_code="OK" if all_bars else "EMPTY_DATASET",
                    as_of=last_day,
                    known_at=last_known,
                    coverage_start=self._days[0] if self._days else None,
                    coverage_end=last_day,
                    record_count=len(self._holdings_lots) if all_bars else 0,
                    detail="Multi-asset portfolio (personal full view)",
                )
            )
            datasets.append(
                DatasetHealth(
                    dataset="transactions",
                    status=DatasetStatus.READY if self._transactions else DatasetStatus.UNAVAILABLE,
                    reason_code="OK" if self._transactions else "EMPTY_DATASET",
                    as_of=max(t.trade_date for t in self._transactions) if self._transactions else None,
                    known_at=max(t.known_at for t in self._transactions) if self._transactions else None,
                    coverage_start=min(t.trade_date for t in self._transactions) if self._transactions else None,
                    coverage_end=max(t.trade_date for t in self._transactions) if self._transactions else None,
                    record_count=len(self._transactions),
                    detail="Executed trade ledger (personal view)",
                )
            )
        return DataStatusReport(provider_id=self.provider_id, privacy_mode=mode, datasets=tuple(datasets))


def create_provider(
    provider_id: str,
    *,
    catalog: InstrumentCatalog | None = None,
    data_dir: Path | str | None = None,
):
    if provider_id == "demo":
        return DemoProvider(catalog=catalog)
    if provider_id == "local":
        if data_dir is None:
            raise ValueError("provider='local' requires data_dir to be configured")
        from .local import LocalCompositeProvider

        return LocalCompositeProvider(data_dir, catalog=catalog)
    raise ValueError(f"Unsupported data provider {provider_id!r}; built-in providers: demo, local")
