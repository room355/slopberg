"""MCP 2025-06-18 tool specifications, uniform envelope builder, outputSchema, and validator."""

from __future__ import annotations

from datetime import date, datetime
from math import isfinite
from typing import Any, Mapping, Sequence

from slopberg.core.pit import parse_instant, parse_iso_date
from slopberg.core.privacy import PrivacyMode, parse_privacy_mode

from .pagination import McpInputError

MCP_SCHEMA_VERSION = "1.0"
ENVELOPE_STATUSES = ("ok", "partial", "empty", "unavailable", "permission_denied", "invalid_arguments")

_DATE_PROP = {"type": "string", "format": "date", "description": "Canonical ISO date (YYYY-MM-DD)."}
_INSTANT_PROP = {
    "type": "string",
    "format": "date-time",
    "description": "Timezone-aware ISO-8601 UTC/offset cutoff timestamp (defaults to session market close).",
}
_SYMBOL_PROP = {"type": "string", "minLength": 1, "maxLength": 40, "description": "Ticker or exchange-qualified symbol, e.g. AAPL or NASDAQ:AAPL."}
_CURSOR_PROP = {"type": "string", "minLength": 1, "maxLength": 512, "description": "Opaque next_cursor token returned by a prior call."}
_FIELDS_PROP = {
    "type": "array",
    "items": {"type": "string", "minLength": 1, "maxLength": 64},
    "minItems": 1,
    "maxItems": 32,
    "description": "Optional whitelist of fields/sections to return to minimize payload size.",
}


def envelope(
    *,
    status: str,
    reason_code: str,
    privacy_mode: PrivacyMode | str,
    source: str,
    data: dict[str, Any] | None,
    as_of: date | str | None = None,
    known_at: datetime | str | None = None,
    coverage: float = 1.0,
    warnings: Sequence[str] = (),
    next_cursor: str | None = None,
) -> dict[str, Any]:
    if status not in ENVELOPE_STATUSES:
        raise ValueError(f"Unsupported envelope status: {status!r}")
    mode = parse_privacy_mode(privacy_mode)
    as_of_str = as_of.isoformat() if isinstance(as_of, date) else as_of
    known_str = known_at.isoformat() if isinstance(known_at, datetime) else known_at
    cov = round(max(0.0, min(1.0, float(coverage))), 4)
    return {
        "schema_version": MCP_SCHEMA_VERSION,
        "status": status,
        "reason_code": reason_code,
        "as_of": as_of_str,
        "known_at": known_str,
        "privacy_mode": mode.value,
        "source": source,
        "coverage": cov,
        "warnings": list(warnings),
        "data": data,
        "next_cursor": next_cursor,
    }


def _output_schema(data_schema: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": [
            "schema_version",
            "status",
            "reason_code",
            "as_of",
            "known_at",
            "privacy_mode",
            "source",
            "coverage",
            "warnings",
            "data",
            "next_cursor",
        ],
        "properties": {
            "schema_version": {"type": "string", "const": MCP_SCHEMA_VERSION},
            "status": {"type": "string", "enum": list(ENVELOPE_STATUSES)},
            "reason_code": {"type": "string"},
            "as_of": {"type": ["string", "null"]},
            "known_at": {"type": ["string", "null"]},
            "privacy_mode": {"type": "string", "enum": [m.value for m in PrivacyMode]},
            "source": {"type": "string"},
            "coverage": {"type": "number", "minimum": 0.0, "maximum": 1.0},
            "warnings": {"type": "array", "items": {"type": "string"}},
            "data": {"anyOf": [data_schema, {"type": "null"}]},
            "next_cursor": {"type": ["string", "null"]},
        },
    }


def _spec(
    *,
    name: str,
    title: str,
    description: str,
    properties: dict[str, Any],
    data_schema: dict[str, Any],
    required: Sequence[str] = (),
) -> dict[str, Any]:
    input_schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        input_schema["required"] = list(required)
    return {
        "name": name,
        "title": title,
        "description": description,
        "inputSchema": input_schema,
        "outputSchema": _output_schema(data_schema),
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    }


TOOL_SPECS: tuple[dict[str, Any], ...] = (
    _spec(
        name="get_data_status",
        title="Data & Engine Health",
        description="Inspect dataset readiness, date coverage, typed failure codes, active privacy tier, and discovered signal engines.",
        properties={
            "include_engines": {"type": "boolean", "default": True, "description": "Include discovered signal engine manifests and plugin load errors."},
        },
        data_schema={
            "type": "object",
            "properties": {
                "provider_id": {"type": "string"},
                "datasets": {"type": "object"},
                "signals": {"type": "object"},
                "capabilities": {"type": "object"},
            },
            "required": ["provider_id", "datasets", "capabilities"],
        },
    ),
    _spec(
        name="list_instruments",
        title="List Instruments",
        description="Discover available instruments with effective-dated asset classes, sectors, cycle buckets, and dataset coverage.",
        properties={
            "as_of": _DATE_PROP,
            "cutoff_instant": _INSTANT_PROP,
            "asset_classes": {
                "type": "array",
                "items": {
                    "type": "string",
                    "enum": [
                        "equity",
                        "equity_etf",
                        "bond_etf",
                        "commodity_etf",
                        "cash_equivalent",
                        "crypto",
                        "volatility_etf",
                        "leveraged_etf",
                        "other",
                    ],
                },
                "minItems": 1,
                "maxItems": 9,
            },
            "sectors": {"type": "array", "items": {"type": "string", "minLength": 1, "maxLength": 80}, "minItems": 1, "maxItems": 20},
            "has_fundamentals": {"type": "boolean"},
            "has_valuation": {"type": "boolean"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 50},
            "cursor": _CURSOR_PROP,
        },
        data_schema={
            "type": "object",
            "properties": {
                "total_count": {"type": "integer"},
                "items": {"type": "array", "items": {"type": "object"}},
            },
            "required": ["total_count", "items"],
        },
    ),
    _spec(
        name="get_time_series",
        title="Historical Time Series",
        description="Query strictly point-in-time historical time series for prices (OHLCV with 1d/1w/1m intervals), macro indicators, or valuations.",
        properties={
            "dataset": {"type": "string", "enum": ["prices", "macro", "valuation"]},
            "symbols": {
                "type": "array",
                "items": _SYMBOL_PROP,
                "minItems": 1,
                "maxItems": 25,
                "description": "One or more instrument symbols (for prices/valuation) or macro series IDs (for macro).",
            },
            "start": _DATE_PROP,
            "end": _DATE_PROP,
            "as_of": _DATE_PROP,
            "cutoff_instant": _INSTANT_PROP,
            "interval": {"type": "string", "enum": ["1d", "1w", "1m"], "default": "1d"},
            "fields": _FIELDS_PROP,
            "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 120},
            "cursor": _CURSOR_PROP,
        },
        required=("dataset", "symbols"),
        data_schema={
            "type": "object",
            "properties": {
                "dataset": {"type": "string"},
                "interval": {"type": "string"},
                "total_count": {"type": "integer"},
                "missing_symbols": {"type": "array", "items": {"type": "string"}},
                "points": {"type": "array", "items": {"type": "object"}},
            },
            "required": ["dataset", "interval", "total_count", "missing_symbols", "points"],
        },
    ),
    _spec(
        name="get_fundamentals",
        title="Issuer Fundamentals",
        description="Query point-in-time financial statement metrics, profitability ratios, filing references, and revision history.",
        properties={
            "symbols": {"type": "array", "items": _SYMBOL_PROP, "minItems": 1, "maxItems": 10},
            "period_type": {"type": "string", "enum": ["quarterly", "annual", "all"], "default": "quarterly"},
            "periods": {"type": "integer", "minimum": 1, "maximum": 40, "default": 8},
            "as_of": _DATE_PROP,
            "cutoff_instant": _INSTANT_PROP,
            "fields": _FIELDS_PROP,
            "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
            "cursor": _CURSOR_PROP,
        },
        required=("symbols",),
        data_schema={
            "type": "object",
            "properties": {
                "total_count": {"type": "integer"},
                "missing_symbols": {"type": "array", "items": {"type": "string"}},
                "records": {"type": "array", "items": {"type": "object"}},
            },
            "required": ["total_count", "missing_symbols", "records"],
        },
    ),
    _spec(
        name="get_portfolio",
        title="Portfolio Views",
        description="Query portfolio overview, historical NAV/drawdown series, or executed transactions, strictly gated by server privacy mode.",
        properties={
            "view": {"type": "string", "enum": ["overview", "history", "transactions"], "default": "overview"},
            "as_of": _DATE_PROP,
            "cutoff_instant": _INSTANT_PROP,
            "start": _DATE_PROP,
            "end": _DATE_PROP,
            "symbol": _SYMBOL_PROP,
            "include_positions": {"type": "boolean", "default": True},
            "fields": _FIELDS_PROP,
            "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 120},
            "cursor": _CURSOR_PROP,
        },
        data_schema={
            "type": "object",
            "properties": {
                "view": {"type": "string"},
                "points": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "benchmark_cumulative_return_pct": {"type": ["number", "null"]},
                        },
                    },
                },
            },
            "required": ["view"],
        },
    ),
    _spec(
        name="get_research",
        title="Research & Signal Views",
        description="Strict point-in-time single-ticker review (view=ticker), multi-symbol signal scan (view=scan), or market/macro risk summary (view=market).",
        properties={
            "view": {"type": "string", "enum": ["ticker", "scan", "market"]},
            "symbol": _SYMBOL_PROP,
            "symbols": {"type": "array", "items": _SYMBOL_PROP, "minItems": 1, "maxItems": 25},
            "engine_id": {"type": "string", "minLength": 2, "maxLength": 64},
            "side": {"type": "string", "enum": ["all", "buy", "trim"], "default": "all"},
            "actionable_only": {"type": "boolean", "default": False},
            "include_comparisons": {"type": "boolean", "default": False},
            "as_of": _DATE_PROP,
            "cutoff_instant": _INSTANT_PROP,
            "point_in_time": {"type": "boolean", "const": True, "default": True},
            "fields": _FIELDS_PROP,
        },
        required=("view",),
        data_schema={
            "type": "object",
            "properties": {
                "view": {"type": "string"},
            },
            "required": ["view"],
        },
    ),
    _spec(
        name="get_earnings_call_evidence",
        title="Earnings Call Evidence",
        description="Browse archived earnings calls (mode=catalog), list quarters (mode=quarters), search keyword excerpts (mode=search), or read transcript turns (mode=turns).",
        properties={
            "mode": {"type": "string", "enum": ["catalog", "quarters", "search", "turns"], "default": "catalog"},
            "symbol": _SYMBOL_PROP,
            "query": {"type": "string", "minLength": 1, "maxLength": 120},
            "period": {"type": "string", "minLength": 1, "maxLength": 16, "default": "all"},
            "section": {"type": "string", "enum": ["all", "prepared_remarks", "Q&A", "operator"], "default": "all"},
            "max_quarters": {"type": "integer", "minimum": 1, "maximum": 12, "default": 4},
            "as_of": _DATE_PROP,
            "cutoff_instant": _INSTANT_PROP,
            "fields": _FIELDS_PROP,
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
            "cursor": _CURSOR_PROP,
        },
        data_schema={
            "type": "object",
            "properties": {
                "mode": {"type": "string"},
            },
            "required": ["mode"],
        },
    ),
    _spec(
        name="get_events",
        title="Signal & Decision Events",
        description="Query versioned buy/sell signal events from any installed SignalEngine and (in personal mode) private investment decision records.",
        properties={
            "event_types": {
                "type": "array",
                "items": {"type": "string", "enum": ["signals", "decisions"]},
                "minItems": 1,
                "maxItems": 2,
                "default": ["signals"],
            },
            "symbols": {"type": "array", "items": _SYMBOL_PROP, "minItems": 1, "maxItems": 25},
            "engine_id": {"type": "string", "minLength": 2, "maxLength": 64},
            "side": {"type": "string", "enum": ["all", "buy", "trim"], "default": "all"},
            "action_tiers": {
                "type": "array",
                "items": {"type": "string", "enum": ["actionable", "watch", "quiet"]},
                "minItems": 1,
                "maxItems": 3,
            },
            "start": _DATE_PROP,
            "end": _DATE_PROP,
            "as_of": _DATE_PROP,
            "cutoff_instant": _INSTANT_PROP,
            "fields": _FIELDS_PROP,
            "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
            "cursor": _CURSOR_PROP,
        },
        data_schema={
            "type": "object",
            "properties": {
                "total_count": {"type": "integer"},
                "events": {"type": "array", "items": {"type": "object"}},
            },
            "required": ["total_count", "events"],
        },
    ),
)

TOOL_SCHEMA_MAP: dict[str, dict[str, Any]] = {spec["name"]: spec["inputSchema"] for spec in TOOL_SPECS}


def _validate_value(name: str, value: Any, prop: Mapping[str, Any]) -> Any:
    expected_type = prop.get("type")
    if value is None:
        raise McpInputError(f"Argument {name!r} cannot be null.")
    if expected_type == "string":
        if not isinstance(value, str):
            raise McpInputError(f"Argument {name!r} must be a string.")
        if "minLength" in prop and len(value) < prop["minLength"]:
            raise McpInputError(f"Argument {name!r} is too short.")
        if "maxLength" in prop and len(value) > prop["maxLength"]:
            raise McpInputError(f"Argument {name!r} exceeds maxLength {prop['maxLength']}.")
        if "enum" in prop and value not in prop["enum"]:
            raise McpInputError(f"Argument {name!r} must be one of {prop['enum']}; got {value!r}.")
        fmt = prop.get("format")
        if fmt == "date":
            try:
                parse_iso_date(value)
            except (ValueError, OverflowError) as exc:
                raise McpInputError(f"Argument {name!r} must be canonical YYYY-MM-DD.") from exc
        elif fmt == "date-time":
            try:
                parse_instant(value)
            except (ValueError, OverflowError) as exc:
                raise McpInputError(f"Argument {name!r} must be a timezone-aware ISO-8601 timestamp.") from exc
        return value

    if expected_type == "boolean":
        if type(value) is not bool:
            raise McpInputError(f"Argument {name!r} must be a boolean.")
        if "const" in prop and value != prop["const"]:
            raise McpInputError(f"Argument {name!r} must equal {prop['const']!r}.")
        return value

    if expected_type == "integer":
        if isinstance(value, bool):
            raise McpInputError(f"Argument {name!r} must be an integer.")
        if type(value) is float:
            if not isfinite(value) or not value.is_integer():
                raise McpInputError(f"Argument {name!r} must be an integer.")
            value = int(value)
        elif type(value) is not int:
            raise McpInputError(f"Argument {name!r} must be an integer.")
        if "minimum" in prop and value < prop["minimum"]:
            raise McpInputError(f"Argument {name!r} must be >= {prop['minimum']}.")
        if "maximum" in prop and value > prop["maximum"]:
            raise McpInputError(f"Argument {name!r} must be <= {prop['maximum']}.")
        return value

    if expected_type == "number":
        if isinstance(value, bool) or type(value) not in (int, float) or not isfinite(value):
            raise McpInputError(f"Argument {name!r} must be a finite number.")
        return float(value)

    if expected_type == "array":
        if not isinstance(value, list):
            raise McpInputError(f"Argument {name!r} must be an array.")
        if "minItems" in prop and len(value) < prop["minItems"]:
            raise McpInputError(f"Argument {name!r} requires at least {prop['minItems']} item(s).")
        if "maxItems" in prop and len(value) > prop["maxItems"]:
            raise McpInputError(f"Argument {name!r} allows at most {prop['maxItems']} item(s).")
        item_schema = prop.get("items", {})
        return [_validate_value(f"{name}[{i}]", elem, item_schema) for i, elem in enumerate(value)]

    return value


def validate_arguments(schema: Mapping[str, Any], arguments: Any) -> dict[str, Any]:
    """Validate and materialize defaults against a tool inputSchema."""
    if arguments is None:
        raise McpInputError("Tool arguments must be a JSON object, not null.")
    if not isinstance(arguments, dict):
        raise McpInputError("Tool arguments must be a JSON object.")
    props: Mapping[str, Any] = schema.get("properties", {})
    if schema.get("additionalProperties") is False:
        unknown = sorted(k for k in arguments if k not in props)
        if unknown:
            raise McpInputError(f"Unknown argument(s): {', '.join(unknown)}.")
    for req in schema.get("required", ()):
        if req not in arguments:
            raise McpInputError(f"Missing required argument: {req!r}.")
    validated: dict[str, Any] = {}
    for key, prop in props.items():
        if key in arguments:
            validated[key] = _validate_value(key, arguments[key], prop)
        elif "default" in prop:
            default = prop["default"]
            validated[key] = list(default) if isinstance(default, list) else default
    return validated
