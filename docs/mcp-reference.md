# Slopberg MCP Server Reference (Read-Only)

Slopberg provides a zero-dependency **MCP 2025-06-18** stdio server with `inputSchema`, `outputSchema`, strict PIT cutoffs (`as_of` / `cutoff_instant`), HMAC-signed privacy-bound pagination cursors, `fields` projection, and server-side privacy enforcement.

## Client Configuration

Add Slopberg to any MCP-compatible host (Claude Desktop, Cursor, Antigravity, etc.):

```json
{
  "mcpServers": {
    "slopberg": {
      "command": "slopberg",
      "args": ["mcp", "--privacy-mode", "research"]
    }
  }
}
```

To expose local synced datasets and analytics-level portfolio exposure (exposing held symbols, asset-class/sector weights, normalized NAV, returns, and drawdowns while redacting monetary values, quantities, and raw trades):

```json
{
  "mcpServers": {
    "slopberg": {
      "command": "slopberg",
      "args": [
        "mcp",
        "--provider", "local",
        "--data-dir", "/path/to/local/data",
        "--privacy-mode", "analytics"
      ]
    }
  }
}
```

## Tools & Single-Call CLI Examples

Inspect all machine-readable schemas at any time:

```bash
slopberg mcp --list-tools
```

| Tool | Example CLI Call |
| --- | --- |
| `get_data_status` | `slopberg mcp --call get_data_status --args '{}'` |
| `list_instruments` | `slopberg mcp --call list_instruments --args '{"asset_classes":["equity","commodity_etf"],"limit":50}'` |
| `get_time_series` | `slopberg mcp --call get_time_series --args '{"dataset":"prices","symbols":["AAPL"],"interval":"1w","limit":52}'` |
| `get_fundamentals` | `slopberg mcp --call get_fundamentals --args '{"symbols":["AAPL"],"period_type":"quarterly","periods":4}'` |
| `get_portfolio` | `slopberg mcp --privacy-mode analytics --call get_portfolio --args '{"view":"overview"}'` |
| `get_research` | `slopberg mcp --call get_research --args '{"view":"ticker","symbol":"AAPL","include_comparisons":true}'` |
| `get_earnings_call_evidence` | `slopberg mcp --call get_earnings_call_evidence --args '{"mode":"search","symbol":"AAPL","query":"margin"}'` |
| `get_events` | `slopberg mcp --call get_events --args '{"event_types":["signals"],"action_tiers":["actionable"]}'` |

## Standard Response Envelope

Every tool returns a uniform envelope (for example, `slopberg mcp --call get_research --args '{"view":"market","fields":["vix"]}'`):

```json
{
  "schema_version": "1.0",
  "status": "ok",
  "reason_code": "OK",
  "as_of": "2026-12-29",
  "known_at": "2026-12-29T21:00:00+00:00",
  "privacy_mode": "research",
  "source": "demo",
  "coverage": 1.0,
  "warnings": [],
  "data": {
    "view": "market",
    "vix": {
      "as_of": "2026-12-29",
      "vix": 16.5,
      "vix3m": 18.8,
      "vix_term_ratio": 0.8777,
      "regime": "normal"
    }
  },
  "next_cursor": null
}
```
