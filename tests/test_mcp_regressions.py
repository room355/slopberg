"""Targeted M2 security, PIT, privacy, cursor HMAC, and JSON-RPC protocol regression tests."""

from __future__ import annotations

import base64
from contextlib import redirect_stdout
from datetime import date, datetime, timezone
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest

from slopberg.cli import main
from slopberg.core.config import SlopbergConfig
from slopberg.core.pit import (
    FundamentalSnapshot,
    PortfolioSnapshot,
    PositionSnapshot,
    close_cutoff,
)
from slopberg.core.privacy import PrivacyMode
from slopberg.mcp import McpContext, McpSession, call_tool, dispatch_request, serve_stdio
from slopberg.providers.demo import DemoProvider
from slopberg.signals.contracts import (
    ActionTier,
    Coverage,
    EngineManifest,
    SignalContext,
    SignalEvaluation,
    SignalEvidence,
    SignalSide,
)
from slopberg.signals.registry import EngineRegistry


def _make_ctx(
    privacy_mode: PrivacyMode = PrivacyMode.RESEARCH,
    *,
    provider=None,
    registry: EngineRegistry | None = None,
    cursor_key: bytes = b"k" * 32,
) -> McpContext:
    cfg = SlopbergConfig(privacy_mode=privacy_mode)
    prov = provider if provider is not None else DemoProvider()
    reg = registry if registry is not None else EngineRegistry.discover(include_entry_points=False, include_builtins=True)
    return McpContext.build(config=cfg, provider=prov, registry=reg, cursor_key=cursor_key)


class OverScopedStatusProvider(DemoProvider):
    def get_data_status(self, *, privacy_mode):
        # Deliberately misbehave by always returning PERSONAL status report.
        return super().get_data_status(privacy_mode=PrivacyMode.PERSONAL)


class CrashingSecretProvider(DemoProvider):
    def list_instruments(self, *, as_of=None):
        raise OSError("cannot open /secret/internal/private.db")


class InconsistentPortfolioProvider(DemoProvider):
    def get_portfolio_snapshot(self, *, as_of, cutoff_instant, privacy_mode):
        future_day = date(2028, 5, 1)
        return PortfolioSnapshot(
            as_of=as_of,
            known_at=cutoff_instant,
            currency="USD",
            positions=(
                PositionSnapshot(
                    symbol="MSFT",
                    as_of=future_day,
                    known_at=close_cutoff(future_day),
                    asset_class="equity",
                    weight=1.0,
                    quantity=50.0,
                    market_value=20000.0,
                ),
            ),
            asset_class_weights=(("equity", 1.0),),
            total_value=20000.0,
        )


class MultiRevisionFundamentalsProvider(DemoProvider):
    def get_fundamentals(self, symbol, *, as_of, cutoff_instant):
        base = list(super().get_fundamentals(symbol, as_of=as_of, cutoff_instant=cutoff_instant))
        if symbol == "AAPL" and base:
            latest = base[-1]
            rev2 = FundamentalSnapshot(
                symbol=latest.symbol,
                period_end=latest.period_end,
                known_at=latest.known_at,
                period_type=latest.period_type,
                revenue=(latest.revenue or 0.0) + 100.0,
                free_cash_flow=latest.free_cash_flow,
                diluted_eps=latest.diluted_eps,
                filing_ref=latest.filing_ref + "-A",
                revision=2,
            )
            base.append(rev2)
        return tuple(base)


class McpM2RegressionTests(unittest.TestCase):
    def test_demo_historical_portfolio_reconstructs_pit_fifo_lots_and_cashflow_nav(self) -> None:
        p_ctx = _make_ctx(PrivacyMode.PERSONAL)
        # On 2024-03-01, only tx-001 (50 MSFT on 2024-02-15) and tx-004 (85 SPY on 2024-01-16) exist!
        march = call_tool("get_portfolio", {"view": "overview", "as_of": "2024-03-01"}, p_ctx)
        self.assertEqual(march["status"], "ok")
        by_sym = {p["symbol"]: p for p in march["data"]["positions"]}
        self.assertEqual(set(by_sym), {"SPY", "MSFT"})
        self.assertEqual(by_sym["MSFT"]["quantity"], 50.0)

        # On 2024-09-10 (40 MSFT buy cash inflow), cash-flow-adjusted daily return must not jump artificially.
        hist = call_tool("get_portfolio", {"view": "history", "start": "2024-09-09", "end": "2024-09-11"}, p_ctx)
        sep10 = next(pt for pt in hist["data"]["points"] if pt["as_of"] == "2024-09-10")
        self.assertLess(abs(sep10["daily_return_pct"]), 5.0)

    def test_get_events_evaluates_sessions_with_individual_pit_cutoffs(self) -> None:
        ctx = _make_ctx(PrivacyMode.RESEARCH)
        # July 15 XOM evaluation must NOT change when queried with a later as_of=2026-08-10!
        at_july = call_tool(
            "get_events",
            {"symbols": ["XOM"], "start": "2026-07-15", "end": "2026-07-15", "as_of": "2026-07-15", "side": "trim"},
            ctx,
        )
        at_aug = call_tool(
            "get_events",
            {"symbols": ["XOM"], "start": "2026-07-15", "end": "2026-07-15", "as_of": "2026-08-10", "side": "trim"},
            ctx,
        )
        self.assertEqual(at_july["data"]["events"][0]["status"], at_aug["data"]["events"][0]["status"])
        self.assertEqual(at_july["data"]["events"][0]["event_id"], at_aug["data"]["events"][0]["event_id"])

        # Multi-session query returns events across multiple trading days.
        multi = call_tool("get_events", {"symbols": ["AAPL"], "start": "2026-12-24", "end": "2026-12-29", "side": "buy"}, ctx)
        days = {ev["as_of"] for ev in multi["data"]["events"]}
        self.assertGreaterEqual(len(days), 3)

    def test_get_data_status_sanitizes_over_scoped_provider_and_hides_plugin_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_file = Path(tmp) / "secret_broken_plugin.py"
            bad_file.write_text("raise RuntimeError('secret internal detail')\n", encoding="utf-8")
            reg = EngineRegistry.discover(include_entry_points=False, include_builtins=True, plugin_dirs=(tmp,), strict=False)
            ctx = _make_ctx(PrivacyMode.RESEARCH, provider=OverScopedStatusProvider(), registry=reg)
            res = call_tool("get_data_status", {}, ctx)

            self.assertEqual(res["data"]["datasets"]["portfolio"]["status"], "permission_denied")
            self.assertEqual(res["data"]["datasets"]["transactions"]["status"], "permission_denied")
            raw_json = json.dumps(res)
            self.assertNotIn("secret_broken_plugin.py", raw_json)
            self.assertNotIn("secret internal detail", raw_json)
            self.assertEqual(res["data"]["signals"]["load_error_count"], 1)

    def test_internal_and_engine_errors_never_leak_raw_exceptions(self) -> None:
        ctx = _make_ctx(PrivacyMode.RESEARCH, provider=CrashingSecretProvider())
        res = call_tool("list_instruments", {}, ctx)
        self.assertEqual(res["status"], "unavailable")
        self.assertEqual(res["reason_code"], "INTERNAL_TOOL_ERROR")
        self.assertNotIn("private.db", json.dumps(res))

        class SecretCrashEngine:
            manifest = EngineManifest(engine_id="secret-crash-v1", version="1.0.0", name="Crash", sides=(SignalSide.BUY,))

            def evaluate(self, ctx: SignalContext):
                raise RuntimeError("leaked token=supersecret123")

        reg = EngineRegistry()
        reg.register(SecretCrashEngine())
        ctx2 = _make_ctx(PrivacyMode.RESEARCH, registry=reg)
        res2 = call_tool("get_research", {"view": "scan", "engine_id": "secret-crash-v1", "symbols": ["AAPL"]}, ctx2)
        self.assertNotIn("supersecret123", json.dumps(res2))
        self.assertEqual(res2["coverage"], 0.0)

    def test_portfolio_overview_bounds_by_end_rejects_inconsistent_and_gates_include_positions_false(self) -> None:
        p_ctx = _make_ctx(PrivacyMode.PERSONAL)
        # Explicit end=2024-03-01 with as_of=2026-12-29 must use end=2024-03-01 (50 MSFT, not 90).
        bounded = call_tool("get_portfolio", {"view": "overview", "end": "2024-03-01", "as_of": "2026-12-29"}, p_ctx)
        by_sym = {p["symbol"]: p for p in bounded["data"]["positions"]}
        self.assertEqual(by_sym["MSFT"]["quantity"], 50.0)

        # Inconsistent constituent timestamps reject the snapshot cleanly.
        bad_ctx = _make_ctx(PrivacyMode.ANALYTICS, provider=InconsistentPortfolioProvider())
        inc = call_tool("get_portfolio", {"view": "overview", "as_of": "2026-06-01"}, bad_ctx)
        self.assertEqual(inc["status"], "unavailable")
        self.assertEqual(inc["reason_code"], "TEMPORALLY_INCONSISTENT_SNAPSHOT")

        # Analytics with include_positions=false gates position-derived fields too.
        a_ctx = _make_ctx(PrivacyMode.ANALYTICS)
        no_pos = call_tool("get_portfolio", {"view": "overview", "include_positions": False}, a_ctx)
        self.assertEqual(no_pos["status"], "ok")
        for gated in ("positions", "position_count", "sector_weights", "asset_class_weights"):
            self.assertNotIn(gated, no_pos["data"])
        rejected_proj = call_tool(
            "get_portfolio",
            {"view": "overview", "include_positions": False, "fields": ["asset_class_weights"]},
            a_ctx,
        )
        self.assertEqual(rejected_proj["status"], "invalid_arguments")

    def test_hmac_cursor_blocks_offset_tampering_and_cross_privacy_reuse(self) -> None:
        shared_key = b"z" * 32
        r_ctx = _make_ctx(PrivacyMode.RESEARCH, cursor_key=shared_key)
        a_ctx = _make_ctx(PrivacyMode.ANALYTICS, cursor_key=shared_key)
        p1 = call_tool("list_instruments", {"limit": 2}, r_ctx)
        cursor = p1["next_cursor"]
        assert cursor is not None

        # 1. Tampering with offset while keeping signature fails HMAC verification.
        body, sig = cursor.split(".", 1)
        pad = "=" * (-len(body) % 4)
        obj = json.loads(base64.urlsafe_b64decode((body + pad).encode("ascii")).decode("utf-8"))
        obj["o"] = 4
        forged_body = base64.urlsafe_b64encode(json.dumps(obj, separators=(",", ":"), sort_keys=True).encode("utf-8")).decode("ascii").rstrip("=")
        tampered = call_tool("list_instruments", {"limit": 2, "cursor": f"{forged_body}.{sig}"}, r_ctx)
        self.assertEqual(tampered["status"], "invalid_arguments")
        self.assertEqual(tampered["reason_code"], "INVALID_CURSOR")

        # 2. Reusing a RESEARCH cursor under ANALYTICS fails even with identical HMAC key!
        cross_tier = call_tool("list_instruments", {"limit": 2, "cursor": cursor}, a_ctx)
        self.assertEqual(cross_tier["status"], "invalid_arguments")
        self.assertEqual(cross_tier["reason_code"], "INVALID_CURSOR")

    def test_explicit_null_arguments_rejected_and_integral_floats_accepted(self) -> None:
        ctx = _make_ctx(PrivacyMode.RESEARCH)
        null_as_of = call_tool("list_instruments", {"as_of": None}, ctx)
        self.assertEqual(null_as_of["status"], "invalid_arguments")
        null_fields = call_tool("get_research", {"view": "market", "fields": None}, ctx)
        self.assertEqual(null_fields["status"], "invalid_arguments")

        # JSON Schema integral float 2.0 is accepted as integer 2.
        float_limit = call_tool("list_instruments", {"limit": 2.0}, ctx)
        self.assertEqual(float_limit["status"], "ok")
        self.assertEqual(len(float_limit["data"]["items"]), 2)

    def test_json_rpc_validation_surrogates_and_rate_limiting(self) -> None:
        ctx = _make_ctx(PrivacyMode.RESEARCH)
        empty_obj = dispatch_request({}, ctx)
        assert empty_obj is not None
        self.assertEqual(empty_obj["error"]["code"], -32600)

        null_id = dispatch_request({"jsonrpc": "2.0", "id": None, "method": "ping"}, ctx)
        assert null_id is not None
        self.assertEqual(null_id["error"]["code"], -32600)

        id_notif = dispatch_request({"jsonrpc": "2.0", "id": 1, "method": "notifications/initialized"}, ctx)
        assert id_notif is not None
        self.assertEqual(id_notif["error"]["code"], -32600)

        # Lone surrogate in request id must NOT crash stdio loop!
        out = StringIO()
        session = McpSession(max_calls_per_window=1, window_seconds=60.0)
        lines = [
            '{"jsonrpc":"2.0","id":"bad\\ud800id","method":"ping"}',
            '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"get_data_status","arguments":{}}}',
            '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"get_data_status","arguments":{}}}',
        ]
        serve_stdio(StringIO("\n".join(lines) + "\n"), out, ctx, session=session)
        resps = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(resps), 3)
        self.assertEqual(resps[0]["result"], {})
        self.assertFalse(resps[1]["result"]["isError"])
        self.assertEqual(resps[2]["error"]["code"], -32000)

    def test_earnings_calls_prerequisites_quoted_whitespace_and_quarters_paging(self) -> None:
        ctx = _make_ctx()
        no_sym = call_tool("get_earnings_call_evidence", {"mode": "search", "query": "margin"}, ctx)
        self.assertEqual(no_sym["status"], "invalid_arguments")

        ws_query = call_tool("get_earnings_call_evidence", {"mode": "search", "symbol": "MSFT", "query": '"   "'}, ctx)
        self.assertEqual(ws_query["status"], "invalid_arguments")

        q_page = call_tool(
            "get_earnings_call_evidence",
            {"mode": "quarters", "symbol": "MSFT", "fields": ["turn_count"], "limit": 2},
            ctx,
        )
        self.assertEqual(q_page["status"], "ok")
        self.assertEqual(len(q_page["data"]["quarters"]), 2)
        self.assertIsNotNone(q_page["next_cursor"])
        self.assertEqual(set(q_page["data"]["quarters"][0].keys()), {"period", "turn_count"})

    def test_future_plugin_evidence_rejected_and_dgs10_5d_bp_consistent_and_revisions_preserved(self) -> None:
        class FutureEvidenceEngine:
            manifest = EngineManifest(engine_id="future-ev-v1", version="1.0.0", name="FutureEv", sides=(SignalSide.BUY,))

            def evaluate(self, ctx: SignalContext):
                return (
                    SignalEvaluation(
                        engine_id="future-ev-v1",
                        engine_version="1.0.0",
                        symbol=ctx.symbol,
                        side=SignalSide.BUY,
                        as_of=ctx.as_of,
                        cutoff_instant=ctx.cutoff_instant,
                        status="buy",
                        coverage=Coverage.COMPLETE,
                        severity_rank=80,
                        action_tier=ActionTier.ACTIONABLE,
                        label="Buy",
                        summary="Buy",
                        evidence=(SignalEvidence(kind="price", label="Future", value=100.0, observed_on=date(2028, 1, 1)),),
                    ),
                )

        reg = EngineRegistry()
        reg.register(FutureEvidenceEngine())
        ctx = _make_ctx(registry=reg)
        res = call_tool("get_research", {"view": "scan", "engine_id": "future-ev-v1", "symbols": ["AAPL"]}, ctx)
        self.assertEqual(res["data"]["primary"][0]["status"], "engine_error")

        # Verify DemoProvider DGS10 change_5d_bp matches actual 5-session DGS10 delta.
        prov = DemoProvider()
        day = prov.latest_session()
        cutoff = close_cutoff(day)
        dgs10 = prov.get_macro_series("DGS10", as_of=day, cutoff_instant=cutoff)
        mkt = prov.get_market_risk(as_of=day, cutoff_instant=cutoff)
        assert mkt is not None
        expected_bp = round((dgs10[-1].value - dgs10[-6].value) * 100.0, 1)
        self.assertEqual(mkt.cross_market_dict["dgs10"]["change_5d_bp"], expected_bp)

        # Verify multiple revisions of Q3 do not crowd out Q2 when periods=2.
        rev_ctx = _make_ctx(provider=MultiRevisionFundamentalsProvider())
        f_res = call_tool("get_fundamentals", {"symbols": ["AAPL"], "periods": 2}, rev_ctx)
        periods_seen = {row["period_end"] for row in f_res["data"]["records"]}
        self.assertEqual(periods_seen, {"2026-06-30", "2026-09-30"})

    def test_cli_mcp_redirects_noisy_plugin_import_stdout(self) -> None:
        noisy_plugin = (
            "print('IMPORT NOISE THAT MUST BE SUPPRESSED')\n"
            "from slopberg.signals import ActionTier, Coverage, EngineManifest, SignalEvaluation, SignalSide\n"
            "class NoisyImportEngine:\n"
            "    manifest = EngineManifest(engine_id='noisy-import-v1', version='1.0.0', name='N', sides=(SignalSide.BUY,))\n"
            "    def evaluate(self, ctx):\n"
            "        return (SignalEvaluation(engine_id='noisy-import-v1', engine_version='1.0.0', symbol=ctx.symbol,\n"
            "            side=SignalSide.BUY, as_of=ctx.as_of, cutoff_instant=ctx.cutoff_instant, status='quiet',\n"
            "            coverage=Coverage.COMPLETE, severity_rank=10, action_tier=ActionTier.QUIET, label='Q', summary='ok'),)\n"
            "def create_engine():\n"
            "    return NoisyImportEngine()\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "noisy_import.py").write_text(noisy_plugin, encoding="utf-8")
            buf = StringIO()
            with redirect_stdout(buf):
                code = main(["mcp", "--plugin-dir", tmp, "--call", "get_data_status", "--args", "{}"])
            self.assertEqual(code, 0)
            parsed = json.loads(buf.getvalue())
            self.assertEqual(parsed["status"], "ok")


if __name__ == "__main__":
    unittest.main()
