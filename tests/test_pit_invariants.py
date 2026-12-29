"""Strict point-in-time (PIT) causality and data validation tests."""

from __future__ import annotations

from datetime import date, datetime, timezone
import unittest

from slopberg.core.pit import (
    Bar,
    FundamentalSnapshot,
    ValuationSnapshot,
    close_cutoff,
    filter_causal_bars,
    is_visible,
)
from slopberg.core.privacy import PrivacyMode
from slopberg.providers.demo import DemoProvider
from slopberg.signals.registry import EngineRegistry
from slopberg.signals.runner import SignalRunner


class LeakyProviderWrapper:
    """Deliberately buggy provider that injects future records to verify host-side PIT defense."""

    provider_id = "leaky_test"

    def __init__(self, inner: DemoProvider) -> None:
        self._inner = inner

    def instrument_catalog(self):
        return self._inner.instrument_catalog()

    def latest_session(self):
        return self._inner.latest_session()

    def list_instruments(self, *, as_of=None):
        return self._inner.list_instruments(as_of=as_of)

    def watchlist_symbols(self, *, as_of=None):
        return self._inner.watchlist_symbols(as_of=as_of)

    def get_bars(self, symbol, *, as_of, cutoff_instant, start=None):
        base = self._inner.get_bars(symbol, as_of=as_of, cutoff_instant=cutoff_instant, start=start)
        future_day = date(2027, 1, 15)
        future_bar = Bar(
            date=future_day,
            open=999.0,
            high=1010.0,
            low=990.0,
            close=1005.0,
            volume=1_000_000.0,
            close_at=close_cutoff(future_day),
        )
        return (*base, future_bar)

    def get_fundamentals(self, symbol, *, as_of, cutoff_instant):
        base = self._inner.get_fundamentals(symbol, as_of=as_of, cutoff_instant=cutoff_instant)
        future_q = FundamentalSnapshot(
            symbol=symbol,
            period_end=date(2026, 9, 30),
            known_at=datetime(2026, 11, 10, 21, 0, tzinfo=timezone.utc),
            free_cash_flow=999_999.0,
            diluted_eps=99.0,
        )
        return (*base, future_q)

    def get_valuation(self, symbol, *, as_of, cutoff_instant):
        return ValuationSnapshot(
            symbol=symbol,
            as_of=date(2027, 1, 15),
            known_at=close_cutoff(date(2027, 1, 15)),
            pe_ttm=5.0,
            pe_percentile_3y=1.0,
        )

    def get_macro_series(self, series_id, *, as_of, cutoff_instant, start=None):
        return self._inner.get_macro_series(series_id, as_of=as_of, cutoff_instant=cutoff_instant, start=start)

    def get_portfolio_snapshot(self, *, as_of, cutoff_instant, privacy_mode):
        return self._inner.get_portfolio_snapshot(as_of=as_of, cutoff_instant=cutoff_instant, privacy_mode=privacy_mode)

    def get_data_status(self, *, privacy_mode):
        return self._inner.get_data_status(privacy_mode=privacy_mode)


class PitInvariantsTests(unittest.TestCase):
    def test_naive_timestamp_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            is_visible(
                date(2026, 6, 1),
                datetime(2026, 6, 1, 16, 0),
                as_of=date(2026, 6, 1),
                cutoff_instant=close_cutoff(date(2026, 6, 1)),
            )

    def test_invalid_ohlc_bounds_are_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "Invalid OHLC bounds"):
            Bar(
                date=date(2026, 6, 1),
                open=100.0,
                high=99.0,
                low=98.0,
                close=98.5,
                volume=1000.0,
                close_at=close_cutoff(date(2026, 6, 1)),
            )

    def test_fundamental_filing_lag_prevents_lookahead(self) -> None:
        provider = DemoProvider()
        # Q3 2026 period_end is 2026-09-30, filed 35 days later on 2026-11-04 21:00 UTC.
        before_filing = date(2026, 10, 15)
        after_filing = date(2026, 11, 6)

        early = provider.get_fundamentals("AAPL", as_of=before_filing, cutoff_instant=close_cutoff(before_filing))
        late = provider.get_fundamentals("AAPL", as_of=after_filing, cutoff_instant=close_cutoff(after_filing))

        self.assertTrue(all(row.period_end <= date(2026, 6, 30) for row in early))
        self.assertEqual(late[-1].period_end, date(2026, 9, 30))

    def test_host_runner_strips_future_records_from_leaky_provider(self) -> None:
        leaky = LeakyProviderWrapper(DemoProvider())
        registry = EngineRegistry.discover(include_entry_points=False, include_builtins=True)
        runner = SignalRunner(leaky, registry)

        session = date(2026, 10, 15)
        ctx, _fp = runner.build_context("AAPL", as_of=session, cutoff_instant=close_cutoff(session), privacy_mode=PrivacyMode.RESEARCH)

        self.assertEqual(ctx.bars[-1].date, session)
        self.assertTrue(all(b.date <= session for b in ctx.bars))
        self.assertTrue(all(f.known_at <= ctx.cutoff_instant for f in ctx.fundamentals))
        self.assertIsNone(ctx.valuation)

    def test_duplicate_bar_session_raises(self) -> None:
        day = date(2026, 6, 1)
        b = Bar(day, 10.0, 11.0, 9.5, 10.5, 100.0, close_cutoff(day))
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            filter_causal_bars([b, b], as_of=day, cutoff_instant=close_cutoff(day))


if __name__ == "__main__":
    unittest.main()
