"""Slopberg command-line interface (`slopberg demo | engines | replay | verify | mcp | serve | notify | sync | doctor`)."""

from __future__ import annotations

import argparse
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sys
from typing import Any, Sequence

from slopberg import __version__
from slopberg.core.config import SlopbergConfig, load_config
from slopberg.core.i18n import t
from slopberg.core.instruments import InstrumentCatalog, normalize_symbol
from slopberg.core.pit import close_cutoff, parse_iso_date
from slopberg.core.privacy import PrivacyMode
from slopberg.mcp import (
    ERROR_STATUSES,
    TOOL_SPECS,
    McpContext,
    call_tool as mcp_call_tool,
    envelope as mcp_envelope,
    parse_json_args,
    serve_stdio,
)
from slopberg.notify import (
    NotificationSink,
    StdoutSink,
    TelegramSink,
    WebhookSink,
    deliver_digest,
    format_signal_digest,
)
from slopberg.providers import (
    FredMacroClient,
    SecEdgarClient,
    YahooPriceClient,
    create_provider,
    save_bars_json,
    save_fundamentals_json,
    save_macro_json,
)
from slopberg.providers.liquidity_public import sync_liquidity_snapshot
from slopberg.providers.macro_public import sync_macro_calendar
from slopberg.providers.market_risk_public import sync_market_risk
from slopberg.sdk.replay import format_replay_markdown, replay_engine
from slopberg.sdk.verify import format_verification_markdown, verify_engine
from slopberg.signals.contracts import SignalSide
from slopberg.signals.registry import EngineRegistry
from slopberg.signals.runner import SignalRunner
from slopberg.web import create_server, is_loopback_host


def _load_runtime(args: argparse.Namespace) -> tuple[SlopbergConfig, Any, EngineRegistry]:
    overrides: dict[str, Any] = {}
    if getattr(args, "privacy_mode", None):
        overrides["privacy_mode"] = args.privacy_mode
    if getattr(args, "locale", None):
        overrides["locale"] = args.locale
    if getattr(args, "provider", None):
        overrides["provider"] = args.provider
    if getattr(args, "data_dir", None):
        overrides["data_dir"] = args.data_dir
    if getattr(args, "primary", None):
        overrides["primary_engine"] = args.primary
    if getattr(args, "compare", None) is not None:
        overrides["compare_engines"] = [s.strip() for s in args.compare.split(",") if s.strip()]
    if getattr(args, "plugin_dir", None):
        overrides["plugin_dirs"] = list(args.plugin_dir)

    config = load_config(getattr(args, "config", None), cli_overrides=overrides)
    custom_catalog = (
        InstrumentCatalog.from_json_file(config.data.instruments_file)
        if config.data.instruments_file is not None
        else None
    )
    provider = create_provider(
        config.data.provider,
        catalog=custom_catalog,
        data_dir=config.data.data_dir,
    )
    registry = EngineRegistry.discover(plugin_dirs=config.signals.plugin_dirs)
    return config, provider, registry


def _cmd_doctor(args: argparse.Namespace) -> int:
    config, provider, registry = _load_runtime(args)
    status = provider.get_data_status(privacy_mode=config.privacy_mode)
    payload = {
        "version": __version__,
        "config_path": str(config.config_path) if config.config_path else None,
        "locale": config.locale,
        "privacy_mode": config.privacy_mode.value,
        "primary_engine": config.signals.primary,
        "compare_engines": list(config.signals.compare),
        "discovered_engines": list(registry.ids()),
        "plugin_load_errors": [
            {"source": e.source, "location": e.location, "error": e.error} for e in registry.load_errors
        ],
        "data_status": status.to_dict(),
    }
    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False))
        return 0

    print(f"Slopberg v{__version__} Doctor")
    print(f"  Config       : {payload['config_path'] or '(defaults / env)'}")
    print(f"  Locale       : {config.locale}")
    print(f"  Privacy mode : {config.privacy_mode.value}")
    print(f"  Engines      : {', '.join(registry.ids()) or '(none)'}")
    print(f"  Primary      : {config.signals.primary}")
    if config.signals.compare:
        print(f"  Compare      : {', '.join(config.signals.compare)}")
    print("  Datasets     :")
    for ds in status.datasets:
        print(f"    - {ds.dataset:13s} [{ds.status.value}] ({ds.reason_code}) {ds.detail}")
    if registry.load_errors:
        print("  Plugin errors:")
        for err in registry.load_errors:
            print(f"    ! [{err.source}] {err.location}: {err.error}")
    return 0


def _cmd_engines(args: argparse.Namespace) -> int:
    config, _provider, registry = _load_runtime(args)
    rows = [
        {
            **entry.manifest.to_dict(),
            "source": entry.source,
            "location": entry.location,
            "is_primary": entry.manifest.engine_id == config.signals.primary,
            "is_compare": entry.manifest.engine_id in config.signals.compare,
        }
        for entry in registry.all_entries()
    ]
    payload = {
        "engines": rows,
        "load_errors": [
            {"source": e.source, "location": e.location, "error": e.error} for e in registry.load_errors
        ],
    }
    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False))
        return 0

    print("Discovered Signal Engines:")
    for row in rows:
        role = " [PRIMARY]" if row["is_primary"] else (" [COMPARE]" if row["is_compare"] else "")
        sides = "/".join(row["sides"])
        print(f"  - {row['engine_id']} v{row['version']}{role} ({sides}, min_bars={row['min_bars']}, via {row['source']})")
        if row["description"]:
            print(f"      {row['description']}")
    return 0


def _cmd_demo(args: argparse.Namespace) -> int:
    config, provider, registry = _load_runtime(args)
    runner = SignalRunner(provider, registry, config=config)
    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()] if args.symbols else None
    session = parse_iso_date(args.as_of) if args.as_of else provider.latest_session()
    cutoff = close_cutoff(session)
    board = runner.run_board(symbols=symbols, as_of=session, cutoff_instant=cutoff, privacy_mode=config.privacy_mode)
    portfolio = provider.get_portfolio_snapshot(as_of=session, cutoff_instant=cutoff, privacy_mode=config.privacy_mode)

    payload: dict[str, Any] = {
        "board": board.to_dict(),
        "actionable_notifications": [ev.to_dict() for ev in board.actionable_notifications()],
        "portfolio": None
        if portfolio is None
        else {
            "as_of": portfolio.as_of.isoformat(),
            "currency": portfolio.currency,
            "total_value": portfolio.total_value,
            "total_cost_basis": portfolio.total_cost_basis,
            "unrealized_pnl": portfolio.unrealized_pnl,
            "asset_class_weights": portfolio.asset_class_weight_map,
            "position_count": len(portfolio.positions),
        },
    }
    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False))
        return 0

    loc = config.locale
    print(f"{t('signal_board_title', locale=loc)} — {board.as_of.isoformat()}")
    print(f"  {t('privacy_mode', locale=loc)}: {config.privacy_mode.value}")
    print(f"  {t('primary_engine', locale=loc)}: {board.primary_engine_id}")
    if board.compare_engine_ids:
        print(f"  {t('shadow_engines', locale=loc)}: {', '.join(board.compare_engine_ids)}")
    print()

    for ev in board.primary:
        side_txt = t("side_buy" if ev.side is SignalSide.BUY else "side_trim", locale=loc)
        veto_tag = f" [VETO: {', '.join(v.code for v in ev.vetoes)}]" if ev.vetoes else ""
        factors_txt = ", ".join(f"{f.label}={f.state.value}" for f in ev.factors)
        print(
            f"  [{ev.action_tier.value.upper():10s} | r={ev.severity_rank:3d}] "
            f"{ev.symbol:5s} ({side_txt}) -> {ev.label}{veto_tag}"
        )
        print(f"      {ev.summary}")
        if factors_txt:
            print(f"      Factors ({len(ev.factors)}): {factors_txt}")

    print()
    print(f"{t('portfolio_breakdown', locale=loc)}:")
    if portfolio is None:
        print(f"  {t('no_positions_in_mode', locale=loc)} ({config.privacy_mode.value}).")
    else:
        for cls_name, weight in sorted(portfolio.asset_class_weight_map.items(), key=lambda kv: -kv[1]):
            print(f"  - {cls_name:16s}: {weight * 100:5.2f}%")
        if portfolio.total_value is not None:
            print(f"  Total Value: ${portfolio.total_value:,.2f} (Cost Basis: ${portfolio.total_cost_basis:,.2f})")
    return 0


def _cmd_replay(args: argparse.Namespace) -> int:
    config, provider, registry = _load_runtime(args)
    engine = registry.get(args.engine)
    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()] if args.symbols else None
    horizons = tuple(int(part.strip()) for part in args.horizons.split(",") if part.strip())
    summary = replay_engine(
        provider,
        engine,
        symbols,
        start=args.start,
        end=args.end,
        side=SignalSide(args.side),
        horizons=horizons,
        privacy_mode=config.privacy_mode,
        settings=config.signals.settings_for(engine.manifest.engine_id),
    )
    if args.format == "json":
        print(json.dumps(summary.to_dict(), indent=2, ensure_ascii=False, allow_nan=False))
    else:
        print(format_replay_markdown(summary))
    return 0


def _parse_symbols_flag(raw: str | None) -> list[str] | None:
    if raw is None:
        return None
    parts = [part.strip() for part in raw.split(",")]
    if not parts or any(not p for p in parts):
        raise ValueError("--symbols must be a non-empty comma-separated list of ticker symbols.")
    return [normalize_symbol(p) for p in parts]


def _cmd_verify(args: argparse.Namespace) -> int:
    try:
        if args.samples < 2:
            raise ValueError(f"--samples must be an integer >= 2, got {args.samples}")
        symbols = _parse_symbols_flag(args.symbols)
        if args.as_of is not None:
            parse_iso_date(args.as_of)

        def _run_verify() -> Any:
            config, provider, registry = _load_runtime(args)
            engine = registry.get(args.engine)
            return verify_engine(
                provider,
                engine,
                symbols,
                sample_sessions=args.samples,
                as_of=args.as_of,
                settings=config.signals.settings_for(engine.manifest.engine_id),
            )

        if args.format == "json":
            with redirect_stdout(StringIO()):
                report = _run_verify()
        else:
            report = _run_verify()
    except (KeyError, ValueError, FileNotFoundError) as exc:
        print(f"Verification input error: {exc}", file=sys.stderr)
        return 2

    if args.format == "json":
        print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False, allow_nan=False))
    else:
        print(format_verification_markdown(report))
    return 0 if report.passed else 1


def _cmd_mcp(args: argparse.Namespace) -> int:
    if args.list_tools:
        print(json.dumps(list(TOOL_SPECS), indent=2, ensure_ascii=True, allow_nan=False))
        return 0
    # Protect stdout from noisy third-party plugins imported during discovery or evaluation.
    with redirect_stdout(StringIO()):
        config, provider, registry = _load_runtime(args)
        ctx = McpContext.build(config=config, provider=provider, registry=registry)
    if args.call is not None:
        try:
            raw_args = parse_json_args(args.args)
        except (ValueError, RecursionError) as exc:
            payload = mcp_envelope(
                status="invalid_arguments",
                reason_code="INVALID_JSON",
                privacy_mode=ctx.privacy_mode,
                source=ctx.provider.provider_id,
                coverage=0.0,
                warnings=[f"Invalid JSON arguments: {exc}"],
                data=None,
            )
        else:
            with redirect_stdout(StringIO()):
                payload = mcp_call_tool(args.call, raw_args, ctx)
        print(json.dumps(payload, separators=(",", ":"), ensure_ascii=True, allow_nan=False))
        return 1 if payload["status"] in ERROR_STATUSES else 0
    serve_stdio(sys.stdin, sys.stdout, ctx)
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    if not (0 <= args.port <= 65535):
        print(f"Invalid port: {args.port}", file=sys.stderr)
        return 2
    config, provider, registry = _load_runtime(args)
    ctx = McpContext.build(config=config, provider=provider, registry=registry)
    try:
        server = create_server(ctx, host=args.host, port=args.port)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    bound_host, bound_port = server.server_address[:2]
    print(f"Slopberg Web Terminal v{__version__} listening on http://{bound_host}:{bound_port}")
    print(f"  Provider: {provider.provider_id} | Privacy: {ctx.privacy_mode.value} | Primary: {config.signals.primary}")
    if not is_loopback_host(args.host):
        print(
            f"  NOTE: Serving public research mode on non-loopback host {args.host!r}.",
            file=sys.stderr,
        )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def _cmd_notify(args: argparse.Namespace) -> int:
    # Protect stdout from noisy third-party plugins during discovery and evaluation when --json is used.
    if args.json:
        with redirect_stdout(StringIO()):
            config, provider, registry = _load_runtime(args)
            runner = SignalRunner(provider, registry, config=config)
            symbols = [s.strip() for s in args.symbols.split(",") if s.strip()] if args.symbols else None
            session = parse_iso_date(args.as_of) if args.as_of else provider.latest_session()
            cutoff = close_cutoff(session)
            primary_id = config.signals.primary
            primary_engine = registry.get(primary_id)
            board = runner.run_board(
                symbols=symbols,
                as_of=session,
                cutoff_instant=cutoff,
                privacy_mode=config.privacy_mode,
                primary_engine_id=primary_id,
                compare_engine_ids=(),
            )
    else:
        config, provider, registry = _load_runtime(args)
        runner = SignalRunner(provider, registry, config=config)
        symbols = [s.strip() for s in args.symbols.split(",") if s.strip()] if args.symbols else None
        session = parse_iso_date(args.as_of) if args.as_of else provider.latest_session()
        cutoff = close_cutoff(session)
        primary_id = config.signals.primary
        primary_engine = registry.get(primary_id)
        board = runner.run_board(
            symbols=symbols,
            as_of=session,
            cutoff_instant=cutoff,
            privacy_mode=config.privacy_mode,
            primary_engine_id=primary_id,
            compare_engine_ids=(),
        )

    digest = format_signal_digest(
        board,
        engine_version=primary_engine.manifest.version,
        locale=config.locale,
        max_watch_inline=config.notify.max_watch_inline,
    )

    channel = (args.channel or config.notify.channel or "stdout").strip().lower()
    sink: NotificationSink
    try:
        if channel == "stdout":
            sink = StdoutSink(stream=StringIO() if args.json else sys.stdout)
        elif channel == "webhook":
            url = (args.webhook_url or os.environ.get("SLOPBERG_WEBHOOK_URL") or "").strip()
            if not url:
                print("Webhook channel requires --webhook-url or SLOPBERG_WEBHOOK_URL.", file=sys.stderr)
                return 2
            sink = WebhookSink(url, bearer_token=os.environ.get("SLOPBERG_WEBHOOK_TOKEN"))
        elif channel == "telegram":
            bot_token = (os.environ.get("SLOPBERG_TELEGRAM_BOT_TOKEN") or "").strip()
            chat_id = (args.telegram_chat_id or os.environ.get("SLOPBERG_TELEGRAM_CHAT_ID") or "").strip()
            if not bot_token or not chat_id:
                print(
                    "Telegram channel requires SLOPBERG_TELEGRAM_BOT_TOKEN and --telegram-chat-id (or SLOPBERG_TELEGRAM_CHAT_ID).",
                    file=sys.stderr,
                )
                return 2
            sink = TelegramSink(bot_token=bot_token, chat_id=chat_id)
        else:
            print(f"Unsupported notification channel: {channel!r}", file=sys.stderr)
            return 2

        state_db = args.state_db if args.state_db is not None else config.notify.state_db
        receipt = deliver_digest(digest, sink, state_db=state_db, dry_run=args.dry_run)
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"Notification delivery failed: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(
            json.dumps(
                {"digest": digest.to_dict(), "receipt": receipt.to_dict()},
                indent=2,
                ensure_ascii=False,
                allow_nan=False,
            )
        )
    elif args.dry_run or channel != "stdout":
        print(digest.text)
        print(f"[{receipt.status.value}] {receipt.detail}", file=sys.stderr)
    return 0


def _cmd_sync(args: argparse.Namespace) -> int:
    overrides: dict[str, Any] = {}
    if getattr(args, "data_dir", None):
        overrides["data_dir"] = args.data_dir
    config = load_config(getattr(args, "config", None), cli_overrides=overrides)
    target_dir = config.data.data_dir
    if target_dir is None:
        print("slopberg sync requires --data-dir (or data.data_dir in slopberg.toml).", file=sys.stderr)
        return 2

    symbols = [normalize_symbol(s) for s in (args.symbols or "").split(",") if s.strip()]
    macro_ids = [normalize_symbol(s) for s in (args.macro or "").split(",") if s.strip()]
    sec_pairs: list[tuple[str, str]] = []
    for raw in args.sec_cik or ():
        if "=" not in raw:
            print(f"Invalid --sec-cik {raw!r}; expected SYMBOL=CIK.", file=sys.stderr)
            return 2
        sym_part, cik_part = raw.split("=", 1)
        sec_pairs.append((normalize_symbol(sym_part), cik_part.strip()))

    do_macro_cal = bool(getattr(args, "macro_calendar", False))
    do_liquidity = bool(getattr(args, "liquidity", False))
    do_market_risk = bool(getattr(args, "market_risk", False))
    if not symbols and not macro_ids and not sec_pairs and not do_macro_cal and not do_liquidity and not do_market_risk:
        print(
            "Specify at least one of --symbols, --macro, --sec-cik, --macro-calendar, --liquidity, or --market-risk.",
            file=sys.stderr,
        )
        return 2

    summary: dict[str, Any] = {
        "data_dir": str(target_dir),
        "prices": {},
        "macro": {},
        "fundamentals": {},
        "macro_calendar": None,
        "liquidity": None,
        "market_risk": None,
    }
    try:
        if symbols:
            yahoo = YahooPriceClient()
            for sym in symbols:
                bars = yahoo.fetch_daily_bars(sym, range_str=args.range)
                if not bars:
                    raise RuntimeError(f"Empty price response for {sym}; existing dataset left untouched.")
                save_bars_json(target_dir / "prices" / f"{sym}.json", bars)
                summary["prices"][sym] = len(bars)

        if macro_ids:
            fred = FredMacroClient()
            for sid in macro_ids:
                pts = fred.fetch_series(sid)
                if not pts:
                    raise RuntimeError(f"Empty macro response for {sid}; existing dataset left untouched.")
                save_macro_json(target_dir / "macro" / f"{sid}.json", pts)
                summary["macro"][sid] = len(pts)

        if sec_pairs:
            ua = (args.sec_user_agent or os.environ.get("SLOPBERG_SEC_USER_AGENT") or "").strip()
            if not ua:
                print("SEC EDGAR sync requires --sec-user-agent or SLOPBERG_SEC_USER_AGENT.", file=sys.stderr)
                return 2
            sec = SecEdgarClient(user_agent=ua)
            for sym, cik in sec_pairs:
                records = sec.fetch_fundamentals(sym, cik)
                if not records:
                    raise RuntimeError(f"Empty SEC EDGAR response for {sym}; existing dataset left untouched.")
                save_fundamentals_json(target_dir / "fundamentals" / f"{sym}.json", records)
                summary["fundamentals"][sym] = len(records)

        if do_macro_cal:
            summary["macro_calendar"] = sync_macro_calendar(target_dir)

        if do_liquidity:
            summary["liquidity"] = sync_liquidity_snapshot(target_dir)

        if do_market_risk:
            summary["market_risk"] = sync_market_risk(target_dir)
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"Sync failed: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(summary, indent=2, ensure_ascii=False, allow_nan=False))
    else:
        print(f"Synced datasets into {target_dir}:")
        for kind in ("prices", "macro", "fundamentals"):
            if summary[kind]:
                parts = ", ".join(f"{k}={v}" for k, v in summary[kind].items())
                print(f"  {kind:13s}: {parts}")
        if summary["macro_calendar"]:
            mc = summary["macro_calendar"]
            print(
                f"  macro_calendar: events={mc['event_count']}, fomc_diff={'yes' if mc['has_fomc_diff'] else 'no'}, "
                f"fomc_minutes={mc['fomc_minutes_meeting'] or 'none'}"
            )
            for warn in mc.get("warnings") or ():
                print(f"  [warn] {warn}", file=sys.stderr)
        if summary["liquidity"]:
            lq = summary["liquidity"]
            print(
                f"  liquidity     : regime={lq['regime']}, rules={lq['rules_count']}, "
                f"settlements={lq['settlements_count']}, funding_days={lq['funding_days']}"
            )
            for warn in lq.get("warnings") or ():
                print(f"  [warn] {warn}", file=sys.stderr)
        if summary["market_risk"]:
            mr = summary["market_risk"]
            print(
                f"  market_risk   : snapshots={mr['snapshots']}, as_of={mr['latest_as_of']}, "
                f"vix={mr['vix']}, vix3m={mr['vix3m']}, move={mr['move_index']}, "
                f"cross={','.join(mr.get('cross_keys') or ()) or 'none'}"
            )
            for warn in mr.get("warnings") or ():
                print(f"  [warn] {warn}", file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="slopberg", description="Slopberg open-source investment research CLI")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", type=Path, help="Path to slopberg.toml")
    common.add_argument("--privacy-mode", choices=[m.value for m in PrivacyMode], help="Override privacy mode")
    common.add_argument("--locale", choices=["en", "zh-CN"], help="Output locale")
    common.add_argument("--provider", choices=["demo", "local"], help="Override data provider ('demo' or 'local')")
    common.add_argument("--data-dir", type=Path, help="Local dataset directory when using --provider local")
    common.add_argument("--plugin-dir", action="append", default=None, help="Trusted local directory of signal plugins")

    sub = parser.add_subparsers(dest="command", required=True)

    p_doctor = sub.add_parser("doctor", parents=[common], help="Inspect config, dataset health, and plugins")
    p_doctor.add_argument("--json", action="store_true", help="Emit JSON output")
    p_doctor.set_defaults(func=_cmd_doctor)

    p_engines = sub.add_parser("engines", parents=[common], help="List discovered buy/sell signal engines")
    p_engines.add_argument("--json", action="store_true", help="Emit JSON output")
    p_engines.set_defaults(func=_cmd_engines)

    p_demo = sub.add_parser("demo", parents=[common], help="Run the offline multi-asset signal board demo")
    p_demo.add_argument("--primary", help="Primary signal engine ID")
    p_demo.add_argument("--compare", help="Comma-separated shadow comparison engine IDs")
    p_demo.add_argument("--symbols", help="Comma-separated symbols to evaluate")
    p_demo.add_argument("--as-of", help="Evaluation session date (YYYY-MM-DD)")
    p_demo.add_argument("--json", action="store_true", help="Emit JSON output")
    p_demo.set_defaults(func=_cmd_demo)

    p_replay = sub.add_parser("replay", parents=[common], help="Run a causal point-in-time replay for any signal engine")
    p_replay.add_argument("--engine", required=True, help="Signal engine ID to replay")
    p_replay.add_argument("--symbols", help="Comma-separated symbols (default: all non-cash instruments)")
    p_replay.add_argument("--side", choices=[s.value for s in SignalSide], default=SignalSide.BUY.value)
    p_replay.add_argument("--start", help="Replay start date (YYYY-MM-DD)")
    p_replay.add_argument("--end", help="Replay end date (YYYY-MM-DD)")
    p_replay.add_argument("--horizons", default="5,10,20", help="Comma-separated forward trading-day horizons")
    p_replay.add_argument("--format", choices=["markdown", "json"], default="markdown")
    p_replay.set_defaults(func=_cmd_replay)

    p_verify = sub.add_parser("verify", parents=[common], help="Verify contract, determinism, PIT invariance, and privacy for a signal engine")
    p_verify.add_argument("--engine", required=True, help="Signal engine ID to verify")
    p_verify.add_argument("--symbols", help="Comma-separated symbols (default: all public instruments)")
    p_verify.add_argument("--as-of", help="Upper session date bound (YYYY-MM-DD)")
    p_verify.add_argument("--samples", type=int, default=8, help="Number of historical sessions to sample (default: 8)")
    p_verify.add_argument("--format", choices=["markdown", "json"], default="markdown")
    p_verify.set_defaults(func=_cmd_verify)

    p_mcp = sub.add_parser("mcp", parents=[common], help="Run the read-only stdio MCP server or call one tool")
    mcp_mode = p_mcp.add_mutually_exclusive_group()
    mcp_mode.add_argument("--list-tools", action="store_true", help="Print MCP tool specs (inputSchema + outputSchema)")
    mcp_mode.add_argument("--call", metavar="TOOL", help="Invoke a single MCP tool and exit")
    p_mcp.add_argument("--args", default="{}", metavar="JSON", help="JSON arguments object for --call")
    p_mcp.set_defaults(func=_cmd_mcp)

    p_serve = sub.add_parser("serve", parents=[common], help="Start the local read-only Web Terminal")
    p_serve.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    p_serve.add_argument("--port", type=int, default=8780, help="Bind port (default: 8780)")
    p_serve.add_argument("--primary", help="Primary signal engine ID")
    p_serve.add_argument("--compare", help="Comma-separated shadow comparison engine IDs")
    p_serve.set_defaults(func=_cmd_serve)

    p_notify = sub.add_parser("notify", parents=[common], help="Format and idempotently deliver a signal digest")
    p_notify.add_argument("--primary", help="Primary signal engine ID")
    p_notify.add_argument("--symbols", help="Comma-separated symbols to evaluate")
    p_notify.add_argument("--as-of", help="Evaluation session date (YYYY-MM-DD)")
    p_notify.add_argument("--channel", choices=["stdout", "webhook", "telegram"], help="Delivery channel")
    p_notify.add_argument("--state-db", type=Path, help="SQLite file for idempotent delivery tracking")
    p_notify.add_argument("--webhook-url", help="Webhook URL (or set SLOPBERG_WEBHOOK_URL)")
    p_notify.add_argument("--telegram-chat-id", help="Telegram chat ID (bot token via SLOPBERG_TELEGRAM_BOT_TOKEN)")
    p_notify.add_argument("--dry-run", action="store_true", help="Render digest without sending or writing state")
    p_notify.add_argument("--json", action="store_true", help="Emit structured JSON output")
    p_notify.set_defaults(func=_cmd_notify)

    p_sync = sub.add_parser("sync", help="Fetch public Yahoo/FRED/SEC EDGAR data into a local data_dir")
    p_sync.add_argument("--config", type=Path, help="Path to slopberg.toml")
    p_sync.add_argument("--data-dir", type=Path, help="Destination local data directory")
    p_sync.add_argument("--symbols", help="Comma-separated Yahoo Finance symbols (e.g. AAPL,MSFT,SPY)")
    p_sync.add_argument("--range", default="2y", help="Yahoo chart history range (default: 2y)")
    p_sync.add_argument("--macro", help="Comma-separated FRED series IDs (e.g. DGS10,UNRATE)")
    p_sync.add_argument(
        "--macro-calendar",
        action="store_true",
        help="Fetch official BLS/BEA calendars + Fed FOMC statements & Minutes into macro_calendar.json",
    )
    p_sync.add_argument(
        "--liquidity",
        action="store_true",
        help="Fetch official NY Fed (SOFR/EFFR/RP/SRF), Treasury (TGA/MSPD/Auctions) & FRED H.4.1 into liquidity.json",
    )
    p_sync.add_argument(
        "--market-risk",
        action="store_true",
        help="Fetch public Cboe VIX/VIX3M, MOVE, DXY/WTI/Copper/Gold & equal-weight breadth proxies into market_risk.json",
    )
    p_sync.add_argument("--sec-cik", action="append", help="Repeatable SYMBOL=CIK pair for SEC EDGAR fundamentals")
    p_sync.add_argument("--sec-user-agent", help="Contact User-Agent for SEC EDGAR (or SLOPBERG_SEC_USER_AGENT)")
    p_sync.add_argument("--json", action="store_true", help="Emit JSON sync summary")
    p_sync.set_defaults(func=_cmd_sync)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
