"""Slopberg command-line interface (`slopberg demo | engines | replay | doctor`)."""

from __future__ import annotations

import argparse
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
from typing import Any, Sequence

from slopberg import __version__
from slopberg.core.config import SlopbergConfig, load_config
from slopberg.core.i18n import t
from slopberg.core.instruments import InstrumentCatalog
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
from slopberg.providers.demo import create_provider
from slopberg.sdk.replay import format_replay_markdown, replay_engine
from slopberg.signals.contracts import SignalSide
from slopberg.signals.registry import EngineRegistry
from slopberg.signals.runner import SignalRunner


def _load_runtime(args: argparse.Namespace) -> tuple[SlopbergConfig, Any, EngineRegistry]:
    overrides: dict[str, Any] = {}
    if getattr(args, "privacy_mode", None):
        overrides["privacy_mode"] = args.privacy_mode
    if getattr(args, "locale", None):
        overrides["locale"] = args.locale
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
    provider = create_provider(config.data.provider, catalog=custom_catalog)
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="slopberg", description="Slopberg open-source investment research CLI")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", type=Path, help="Path to slopberg.toml")
    common.add_argument("--privacy-mode", choices=[m.value for m in PrivacyMode], help="Override privacy mode")
    common.add_argument("--locale", choices=["en", "zh-CN"], help="Output locale")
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

    p_mcp = sub.add_parser("mcp", parents=[common], help="Run the read-only stdio MCP server or call one tool")
    mcp_mode = p_mcp.add_mutually_exclusive_group()
    mcp_mode.add_argument("--list-tools", action="store_true", help="Print MCP tool specs (inputSchema + outputSchema)")
    mcp_mode.add_argument("--call", metavar="TOOL", help="Invoke a single MCP tool and exit")
    p_mcp.add_argument("--args", default="{}", metavar="JSON", help="JSON arguments object for --call")
    p_mcp.set_defaults(func=_cmd_mcp)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
