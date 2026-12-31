"""Offline deterministic tests for systematic triggers, public market-risk sync, and daily FIFO P&L curves."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest

from slopberg.core.config import SlopbergConfig
from slopberg.core.market_analytics import (
    compute_cross_asset_linkages,
    compute_policy_rate,
    compute_rate_regime,
    compute_usd_richness,
    series_cadence_stats,
)
from slopberg.core.pit import Bar, close_cutoff
from slopberg.core.privacy import PrivacyMode
from slopberg.core.trend_monitor import build_systematic_triggers
from slopberg.mcp import McpContext
from slopberg.providers.local import LocalCompositeProvider
from slopberg.providers.market_risk_public import (
    parse_cboe_history_csv,
    parse_nyfed_effr_targets,
    parse_treasury_yield_csv,
    sync_market_risk,
)
from slopberg.signals import EngineRegistry
from slopberg.web.server import WebApp
from slopberg.web.terminal_data import _yearly_daily_curves


def _make_bars(start: date, closes: list[float]) -> list[Bar]:
    bars: list[Bar] = []
    day = start
    for close in closes:
        while day.weekday() >= 5:
            day += timedelta(days=1)
        bars.append(
            Bar(
                date=day,
                open=close,
                high=close * 1.01,
                low=close * 0.99,
                close=close,
                volume=1_000_000.0,
                close_at=close_cutoff(day),
                known_at=close_cutoff(day),
            )
        )
        day += timedelta(days=1)
    return bars


def _yahoo_json(dates: list[date], closes: list[float]) -> bytes:
    ts = [int(datetime(d.year, d.month, d.day, 20, 0, tzinfo=timezone.utc).timestamp()) for d in dates]
    payload = {
        "chart": {
            "result": [
                {
                    "meta": {"exchangeTimezoneName": "America/New_York"},
                    "timestamp": ts,
                    "indicators": {
                        "quote": [
                            {
                                "open": closes,
                                "high": [c * 1.01 for c in closes],
                                "low": [c * 0.99 for c in closes],
                                "close": closes,
                                "volume": [100000.0] * len(closes),
                            }
                        ]
                    },
                }
            ]
        }
    }
    return json.dumps(payload).encode("utf-8")


class TestSystematicTriggers(unittest.TestCase):
    def test_next_close_trigger_exact_equality_and_rv20(self) -> None:
        closes = [100.0 + i * 0.25 for i in range(210)]
        bars = _make_bars(date(2025, 1, 2), closes)
        result = build_systematic_triggers({"SPY": bars})
        self.assertEqual(result["status"], "available")
        spy = result["instruments"]["SPY"]
        self.assertEqual(spy["status"], "available")
        sma20 = next(h for h in spy["horizons"] if h["window"] == 20)
        # Verify C_next = (sum(last 19) + C_next) / 20
        expected_next = sum(closes[-19:]) / 19.0
        self.assertAlmostEqual(sma20["next_close_trigger"], expected_next, places=3)
        self.assertEqual(sma20["state"], "above")
        self.assertIsNotNone(spy["rv20"])
        self.assertGreaterEqual(spy["rv20"]["current_pct"], spy["rv20"]["after_5d_flat_pct"])


class TestPublicMarketRiskSync(unittest.TestCase):
    def test_parse_cboe_csv_and_sync_preserves_imported_breadth_and_gex(self) -> None:
        sample_csv = "DATE,OPEN,HIGH,LOW,CLOSE\n01/02/2026,15.0,16.0,14.5,15.25\n01/05/2026,15.2,16.1,15.0,15.80\n"
        parsed = parse_cboe_history_csv(sample_csv)
        self.assertEqual(parsed[date(2026, 1, 2)], 15.25)
        self.assertEqual(parsed[date(2026, 1, 5)], 15.80)

        days = [d for d in (date(2025, 11, 1) + timedelta(days=i) for i in range(60)) if d.weekday() < 5][:30]
        vix_csv = "DATE,OPEN,HIGH,LOW,CLOSE\n" + "\n".join(
            f"{d.strftime('%m/%d/%Y')},15,16,14,{15.0 + i * 0.1:.2f}" for i, d in enumerate(days)
        )
        vix3m_csv = "DATE,OPEN,HIGH,LOW,CLOSE\n" + "\n".join(
            f"{d.strftime('%m/%d/%Y')},18,19,17,{18.5 + i * 0.05:.2f}" for i, d in enumerate(days)
        )
        yahoo_series = {
            "%5EVIX": [15.0 + i * 0.1 for i in range(len(days))],
            "%5EVIX3M": [18.5 + i * 0.05 for i in range(len(days))],
            "%5EMOVE": [95.0 + i * 0.2 for i in range(len(days))],
            "DX-Y.NYB": [103.0 + i * 0.1 for i in range(len(days))],
            "CL%3DF": [70.0 + i * 0.2 for i in range(len(days))],
            "HG%3DF": [4.1 + i * 0.01 for i in range(len(days))],
            "GC%3DF": [2650.0 + i * 2.0 for i in range(len(days))],
            "GLD": [240.0 + i * 0.5 for i in range(len(days))],
            "JPY%3DX": [155.0 - i * 0.2 for i in range(len(days))],
            "BTC-USD": [90000.0 + i * 200.0 for i in range(len(days))],
            "RSP": [180.0 + i * 0.3 for i in range(len(days))],
            "SPY": [600.0 + i * 0.6 for i in range(len(days))],
            "QQQE": [90.0 + i * 0.2 for i in range(len(days))],
            "QQQ": [520.0 + i * 0.7 for i in range(len(days))],
        }

        def fake_http(url: str, _headers: dict[str, str]) -> bytes:
            if "VIX_History.csv" in url:
                return vix_csv.encode("utf-8")
            if "VIX3M_History.csv" in url:
                return vix3m_csv.encode("utf-8")
            for token, vals in yahoo_series.items():
                if f"/chart/{token}?" in url:
                    return _yahoo_json(days, vals)
            raise ValueError(f"Unexpected URL: {url}")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Pre-seed user-imported constituent breadth & dealer Gamma on the latest date
            latest_day = days[-1]
            (root / "market_risk.json").write_text(
                json.dumps(
                    {
                        "snapshots": [
                            {
                                "as_of": latest_day.isoformat(),
                                "known_at": close_cutoff(latest_day).isoformat(),
                                "spx_above_sma50_pct": 63.5,
                                "gamma_direction": "positive",
                                "gamma_flip_spx": 5950.0,
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            summary = sync_market_risk(
                root,
                http_get=fake_http,
                now=datetime(2026, 2, 1, 12, 0, tzinfo=timezone.utc),
            )
            self.assertEqual(summary["warnings"], [])
            self.assertEqual(summary["latest_as_of"], latest_day.isoformat())
            self.assertIn("rsp_spy", summary["cross_keys"])
            self.assertIn("dxy", summary["cross_keys"])

            # Load through LocalCompositeProvider and verify zero validation errors + preserved fields
            provider = LocalCompositeProvider(root)
            snap = provider.get_market_risk(as_of=latest_day, cutoff_instant=close_cutoff(latest_day))
            self.assertIsNotNone(snap)
            assert snap is not None
            self.assertAlmostEqual(snap.spx_above_sma50_pct or 0.0, 63.5)
            self.assertEqual(snap.gamma_direction, "positive")
            self.assertIsNotNone(snap.move_index)

            # Verify terminal market-risk view consumes synced data cleanly
            cfg = SlopbergConfig(privacy_mode=PrivacyMode.RESEARCH)
            ctx = McpContext.build(config=cfg, provider=provider, registry=EngineRegistry.discover())
            app = WebApp(ctx)
            status, _headers, body = app.dispatch("GET", "/api/terminal/market-risk")
            self.assertEqual(status, 200)
            payload = json.loads(body)
            self.assertEqual(len(payload["breadth"]["equal_weight"]), 2)
            self.assertGreaterEqual(len(payload["cross_market"]["dxy_series"]), 20)
            self.assertEqual(payload["vix"]["state_en"], "Contango")
            self.assertGreater(payload["vix"]["streak_sessions"], 0)
            self.assertEqual(len(payload["overview"]["tiles"]), 5)
            self.assertIsNotNone(payload["usd_richness"])
            self.assertIsNotNone(payload["cross_asset_linkages"])


class TestMarketAnalytics(unittest.TestCase):
    def test_treasury_csv_effr_rate_regime_and_weekly_cadence_percentile(self) -> None:
        nom_csv = 'Date,"2 Yr","10 Yr","30 Yr"\n12/29/2026,4.80,5.00,5.40\n12/30/2026,4.83,5.06,5.47\n'
        parsed_nom = parse_treasury_yield_csv(nom_csv, {"DGS2": "2 Yr", "DGS10": "10 Yr", "DGS30": "30 Yr"})
        self.assertAlmostEqual(parsed_nom["DGS10"][date(2026, 12, 30)], 5.06)

        effr_json = json.dumps({"refRates": [{"effectiveDate": "2026-12-29", "targetRateFrom": 4.0, "targetRateTo": 4.25}]})
        lo, hi = parse_nyfed_effr_targets(effr_json)
        self.assertEqual((lo[date(2026, 12, 29)], hi[date(2026, 12, 29)]), (4.0, 4.25))

        # Weekly NFCI over 5.5 years (~286 weekly points) should compute both 3Y & 5Y percentiles
        weekly_nfci = [(date(2021, 6, 1) + timedelta(days=7 * i), -0.6 + 0.002 * i) for i in range(286)]
        stats = series_cadence_stats(weekly_nfci)
        self.assertIsNotNone(stats["percentile_3y"])
        self.assertIsNotNone(stats["percentile_5y"])

        # Rate regime & cross-asset linkages
        days = [d for d in (date(2026, 9, 1) + timedelta(days=i) for i in range(110)) if d.weekday() < 5][:70]
        macro_tapes = {
            "DGS2": [(d, 4.20 + i * 0.005 + (0.01 if i % 3 == 0 else 0.0)) for i, d in enumerate(days)],
            "DGS10": [(d, 4.40 + i * 0.008 + (0.015 if i % 2 else -0.005)) for i, d in enumerate(days)],
            "DGS30": [(d, 4.70 + i * 0.009) for i, d in enumerate(days)],
            "DFII10": [(d, 2.00 + i * 0.010 + (0.01 if i % 2 else -0.004)) for i, d in enumerate(days)],
            "T10YIE": [(d, 2.40 + i * 0.002) for i, d in enumerate(days)],
            "DFEDTARL": [(d, 4.0) for d in days],
            "DFEDTARU": [(d, 4.25) for d in days],
            "USDJPY": [(d, 155.0 - (0.0 if i < 64 else (i - 63) * 1.0)) for i, d in enumerate(days)],
            "GLD": [(d, 230.0 + i * 0.4) for i, d in enumerate(days)],
            "BTCUSD": [(d, 85000.0 + i * 150.0) for i, d in enumerate(days)],
        }
        spy_map = {d: 600.0 + i * 0.5 + (0.4 if i % 2 else -0.3) for i, d in enumerate(days)}
        dxy_tape = [(d, 102.0 + i * 0.10) for i, d in enumerate(days)]

        regime = compute_rate_regime(macro_tapes, spy_map)
        self.assertIsNotNone(regime)
        assert regime is not None
        self.assertEqual(regime["driver"]["20d"]["code"], "real_rate_driven")
        self.assertIsNotNone(regime["correlations"]["spx_vs_dgs10"]["20d"])

        pol = compute_policy_rate(macro_tapes)
        self.assertIsNotNone(pol)
        assert pol is not None
        self.assertEqual((pol["target_low"], pol["target_high"]), (4.0, 4.25))

        usd = compute_usd_richness(macro_tapes, dxy_tape)
        self.assertIsNotNone(usd)
        assert usd is not None
        self.assertEqual(usd["dxy"]["trend_zh"], "短中期走强")

        linkages = compute_cross_asset_linkages(macro_tapes, spy_map, dxy_tape)
        self.assertIsNotNone(linkages)
        assert linkages is not None
        self.assertTrue(linkages["usdjpy"]["yen_surge_flag"])
        self.assertTrue(linkages["gld_dfii10"]["same_direction_flag"])

    def test_portfolio_context_populated_in_analytics_and_redacted_in_research(self) -> None:
        from slopberg.providers import create_provider

        for mode, expect_present in ((PrivacyMode.RESEARCH, False), (PrivacyMode.ANALYTICS, True), (PrivacyMode.PERSONAL, True)):
            cfg = SlopbergConfig(privacy_mode=mode)
            ctx = McpContext.build(config=cfg, provider=create_provider("demo"), registry=EngineRegistry.discover())
            app = WebApp(ctx)
            st, _, raw = app.dispatch("GET", "/api/terminal/market-risk")
            self.assertEqual(st, 200)
            payload = json.loads(raw)
            pf = payload.get("portfolio_context")
            if expect_present:
                self.assertIsNotNone(pf)
                assert pf is not None
                self.assertTrue(pf["available"])
                self.assertIsNotNone(pf["beta_daily"])
            else:
                self.assertIsNone(pf)


class TestYearlyDailyCurvesFifo(unittest.TestCase):
    def test_personal_includes_mtm_and_analytics_redacts_money(self) -> None:
        points = [
            {"as_of": "2026-01-02", "nav_index": 100.0, "benchmark_cumulative_return_pct": 0.0},
            {"as_of": "2026-01-05", "nav_index": 110.0, "benchmark_cumulative_return_pct": 2.0},
        ]
        txs = [
            {"trade_date": "2026-01-02", "known_at": "2026-01-02T15:00:00Z", "symbol": "AAA", "action": "buy", "quantity": 10.0, "price": 100.0, "fees": 0.0},
            {"trade_date": "2026-01-05", "known_at": "2026-01-05T15:00:00Z", "symbol": "AAA", "action": "sell", "quantity": 4.0, "price": 110.0, "fees": 0.0},
        ]
        bars = {"AAA": (["2026-01-02", "2026-01-05"], [100.0, 110.0])}

        personal_curves = _yearly_daily_curves(points, txs, personal=True, symbol_bars=bars)
        day2 = personal_curves["2026"][1]
        self.assertAlmostEqual(day2["ytd_realized_pnl"], 40.0)
        self.assertAlmostEqual(day2["unrealized_pnl"], 60.0)
        self.assertAlmostEqual(day2["ytd_total_pnl"], 100.0)
        self.assertAlmostEqual(day2["unrealized_return_pct"], 10.0)

        analytics_curves = _yearly_daily_curves(points, txs, personal=False, symbol_bars=bars)
        for money_key in ("ytd_realized_pnl", "unrealized_pnl", "ytd_total_pnl", "unrealized_return_pct"):
            self.assertNotIn(money_key, analytics_curves["2026"][1])


if __name__ == "__main__":
    unittest.main()
