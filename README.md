# Slopberg

**Local-first, point-in-time investment research infrastructure with pluggable buy/sell signal engines.**

Slopberg separates **data governance, point-in-time (PIT) evidence, and visualization/delivery** from **buy/sell signal logic**. Developers can swap, compare, or build completely custom buy/sell strategies as standalone Python plugins without modifying a single line of core code.

## Web Terminal Preview

Built-in retro-amber local Web Terminal with one-click **English / 中文** switching, live signal-engine inspection, and an 8-tool read-only MCP sidebar (shown below with a synthetic `$100k` 40/60 bond-equity demo portfolio):

![Slopberg Web Terminal — Portfolio Overview (English UI)](docs/screenshots/hero-en-portfolio.webp)

<details>
<summary><strong>Explore all 9 Terminal Views (中文 UI · 3×3 Gallery)</strong></summary>
<br>

<table>
  <tr>
    <td align="center" width="33%">
      <a href="docs/screenshots/01-portfolio-overview.webp"><img src="docs/screenshots/01-portfolio-overview.webp" alt="Portfolio Overview & Beta"></a><br>
      <sub><b>01 · Portfolio Overview</b><br>Allocation donut, Beta &amp; NAV vs SPY</sub>
    </td>
    <td align="center" width="33%">
      <a href="docs/screenshots/02-trades-pnl.webp"><img src="docs/screenshots/02-trades-pnl.webp" alt="Trade Ledger & YoY Daily PnL"></a><br>
      <sub><b>02 · Trade Ledger</b><br>Cashflow-adjusted equity &amp; YoY daily PnL</sub>
    </td>
    <td align="center" width="33%">
      <a href="docs/screenshots/03-company-kline.webp"><img src="docs/screenshots/03-company-kline.webp" alt="Company K-Line & Technicals"></a><br>
      <sub><b>03 · Company K-Line</b><br>140D candles, SMA20/50/200 &amp; cost basis</sub>
    </td>
  </tr>
  <tr>
    <td align="center" width="33%">
      <a href="docs/screenshots/04-company-fundamentals-calls.webp"><img src="docs/screenshots/04-company-fundamentals-calls.webp" alt="SEC PIT Fundamentals & Earnings Call Search"></a><br>
      <sub><b>04 · PIT Fundamentals &amp; Calls</b><br>Filing-dated SEC financials &amp; transcript search</sub>
    </td>
    <td align="center" width="33%">
      <a href="docs/screenshots/05-market-risk-vix.webp"><img src="docs/screenshots/05-market-risk-vix.webp" alt="Market Risk & VIX Term Structure"></a><br>
      <sub><b>05 · Market Risk &amp; VIX</b><br>VIX/VIX3M term structure &amp; SPX implied moves</sub>
    </td>
    <td align="center" width="33%">
      <a href="docs/screenshots/06-market-risk-sectors.webp"><img src="docs/screenshots/06-market-risk-sectors.webp" alt="11-Sector Relative Strength"></a><br>
      <sub><b>06 · Sector Relative Strength</b><br>11 SPDR sectors vs SPY &amp; portfolio beta tie-in</sub>
    </td>
  </tr>
  <tr>
    <td align="center" width="33%">
      <a href="docs/screenshots/07-liquidity-forward.webp"><img src="docs/screenshots/07-liquidity-forward.webp" alt="Liquidity Monitor & 8-Week Fiscal Forward"></a><br>
      <sub><b>07 · Liquidity Forward</b><br>4-week summary &amp; 8-week Treasury net flow</sub>
    </td>
    <td align="center" width="33%">
      <a href="docs/screenshots/08-liquidity-funding.webp"><img src="docs/screenshots/08-liquidity-funding.webp" alt="Repo Funding Stress & Tiering"></a><br>
      <sub><b>08 · Funding Stress</b><br>SOFR/EFFR/IORB spreads, SRF &amp; repo tiering</sub>
    </td>
    <td align="center" width="33%">
      <a href="docs/screenshots/09-macro-fomc.webp"><img src="docs/screenshots/09-macro-fomc.webp" alt="Macro Monitor & FOMC Statement Diff"></a><br>
      <sub><b>09 · Macro &amp; FOMC Diff</b><br>FOMC minutes digest &amp; statement paragraph diff</sub>
    </td>
  </tr>
</table>

</details>

## Key Design Principles

- **Strict Point-in-Time (PIT) Causality**: Every observation carries an observation date (`as_of`) and knowledge timestamp (`known_at`). The host filters all inputs *before* calling any signal engine so future bars, revisions, or filings cannot leak into historical runs or backtests.
- **Pluggable Buy/Sell Signal Engines (`SignalEngine` Protocol)**: Core ranking, digesting, replay, and UI consume a strategy-agnostic `SignalEvaluation` contract (`severity_rank`, `action_tier`, arbitrary `factors[]`, dynamic `ladder[]`, `vetoes[]`, `evidence[]`). A 1-factor moving-average strategy, a 4-factor fundamental-momentum strategy, and an external 5-factor breakout plugin all run on the exact same pipeline.
- **Server-Side Privacy Tiers**: Enforced before querying data or evaluating signals (`research` -> `analytics` -> `personal`), with caches partitioned by privacy scope and engine version.
- **Effective-Dated Instrument Classification**: Multi-asset classification (`equity`, `equity_etf`, `bond_etf`, `commodity_etf`, `cash_equivalent`, `crypto`, `other`) lives in an extensible catalog instead of hardcoded ticker lists.
- **Zero-Dependency Core**: Pure Python 3.11+ standard library for the core engine, SDK, and offline demo.

## 60-Second Quickstart

```bash
python -m pip install -e .

# Inspect environment, privacy mode, and loaded signal engines
slopberg doctor
slopberg engines

# Run the built-in multi-asset offline demo (primary + shadow comparison engine)
slopberg demo

# Run a strictly causal point-in-time replay and automated plugin conformance check
slopberg verify --engine value-momentum-v1
slopberg replay --engine value-momentum-v1 --symbols AAPL,MSFT,SPY

# Inspect or invoke the built-in 8-tool read-only MCP server (zero API keys needed)
slopberg mcp --list-tools
slopberg mcp --call get_data_status --args '{}'
slopberg mcp --call get_research --args '{"view":"market","fields":["vix","macro_rates"]}'

# Launch the strategy-agnostic local Web Terminal (EN / zh-CN, live engine switcher, MCP sidebar)
slopberg serve --host 127.0.0.1 --port 8780

# Preview or idempotently deliver a strategy-agnostic signal digest (stdout / webhook / Telegram)
slopberg notify --dry-run
```

## Real-World Local Data (`provider = "local"`)

Switch from the synthetic offline dataset to your own local files without changing any signal or MCP code:

```bash
# Sync public Yahoo Finance prices, FRED macro series, and SEC EDGAR XBRL fundamentals
# (./local/data and /data/ are gitignored so private trades.csv cannot be committed accidentally)
slopberg sync \
  --data-dir ./local/data \
  --symbols AAPL,MSFT,SPY,TLT \
  --macro DGS10,UNRATE \
  --sec-cik AAPL=0000320193 \
  --sec-user-agent "Slopberg research@example.com"

# Inspect and serve your local dataset (add ./local/data/trades.csv for FIFO portfolio tracking)
slopberg doctor --provider local --data-dir ./local/data --privacy-mode analytics
slopberg serve --provider local --data-dir ./local/data --privacy-mode analytics
```

Expected local directory layout:
- `prices/<SYMBOL>.json` — daily OHLCV bars (`slopberg sync --symbols`)
- `macro/<SERIES_ID>.json` — FRED macro observations (`slopberg sync --macro`)
- `liquidity.json`, `macro_calendar.json` — optional funding, Treasury settlement and economic release data
- `market_risk.json` — optional dated snapshots for the Market Risk page
- `fundamentals/<SYMBOL>.json` — SEC EDGAR filing-dated fundamentals (`slopberg sync --sec-cik`)
- `valuations/<SYMBOL>.json`, `earnings_calls/<SYMBOL>.json`, `instruments.json`, `watchlist.json`, `decisions.json` (optional)
- `trades.csv` — generic broker CSV (`trade_date,symbol,action,quantity,price[,fees,currency,known_at,note]`) for strictly PIT FIFO portfolio reconstruction

### Market Risk (`#market-risk`)

Sync VIX, credit spreads, financial conditions and the 11 sector ETFs with SPY.

```bash
slopberg sync --data-dir ./local/data --macro VIXCLS,BAMLH0A0HYM2,BAMLC0A0CM,NFCI
slopberg sync --data-dir ./local/data --symbols SPY,XLK,XLF,XLV,XLY,XLP,XLE,XLI,XLB,XLU,XLRE,XLC
```

The page shows up to 21, 63 or 126 sessions of VIX history. Add VIX3M observations to plot the VIX/VIX3M ratio. Sector rankings default to the 20-session return minus SPY's return, with 5- and 60-session options. A 60-session return needs 61 closes.

For optional local inputs, save a regular file at `./local/data/market_risk.json` (up to 5 MiB). Supply one snapshot, an array of snapshots or the following envelope. Replace the example values with finite observations and omit unavailable metrics.

```json
{
  "snapshots": [
    {
      "as_of": "2026-01-15",
      "known_at": "2026-01-15T21:00:00Z",
      "vix": 18.0, "vix3m": 20.0, "spx_above_sma50_pct": 61.5,
      "hy_oas_bp": 325, "ig_oas_bp": 94, "move_index": 85.2, "nfci": -0.35,
      "gamma_direction": "positive", "gamma_flip_spx": 5800,
      "sector_strength": [
        {
          "symbol": "XLK",
          "ret_5d_pct": 1.2, "ret_20d_pct": 3.4, "ret_60d_pct": 6.2,
          "excess_5d_pct": 0.5, "excess_20d_pct": 1.1, "excess_60d_pct": -0.4
        }
      ]
    }
  ]
}
```

Each snapshot needs its observation date (`as_of`) and the time the data became available (`known_at`, with UTC offset or `Z`). Both must fall within the requested cutoffs. FRED CSV sync records retrieval time, so an earlier replay may exclude recently downloaded observations.

Visible FRED high-yield (`BAMLH0A0HYM2`) and investment-grade (`BAMLC0A0CM`) spreads convert from percent to basis points. The page uses snapshot values for missing spreads, NFCI and MOVE. It uses `sector_strength` only when no sector ETF bars are visible. Enter returns in percent and excess returns in percentage points.

### Liquidity and Macro (`#liquidity`, `#macro`)

In `liquidity.json`, set `as_of` to the snapshot date (`YYYY-MM-DD`). Either section below can stand alone. Use finite numbers and report `_b` amounts in billions of US dollars.

- **Funding Stress** reads `funding` with `sofr_pct`, `effr_pct`, `iorb_pct`, `sofr_effr_bp`, `srf_usage_b` and a `series` array of up to 120 points. Each point has `date`, `sofr_effr_bp` and optionally `on_rrp_b`. The 20/60/120-session chart uses only observations through the requested date.
- **Settlements** reads up to 60 `settlements` rows with `date`, `security_type`, `gross_issuance_b`, `maturities_b`, `net_settlement_b`, `note_zh` and `note_en`. Include future dates only for schedules already known. The 14/30/60/90-day windows start on the snapshot date. Positive net issuance (gross issuance minus maturities) reduces market cash.

In `macro_calendar.json`, each entry in `events` can include `consensus` (or `forecast`), `summary_zh`, `summary_en` and a `series_id` such as `UNRATE`. Open a calendar row or Tier-1 card to see the linked chart when loaded. The sheet shows `actual`, `surprise`, `revision` and `rates_reaction_bp` (`dgs2_bp`, `dgs10_bp`) only for `released_complete` events whose `scheduled_date_et` and any `known_at` are within the cutoff.

Open an indicator card for 1Y, 3Y, 5Y or all available history (up to 84 observations). Switch between raw values, YoY (same month last year) and MoM (previous observation). Rates and spreads change in percentage points. Level series show percent changes only when the comparison value is positive.

### AI-Assisted Onboarding Skill (`skills/slopberg-onboard/SKILL.md`)

Bundled with an Agent Skill at `skills/slopberg-onboard/SKILL.md` (compatible with Antigravity, Claude Code, Codex, and Cursor) that guides an AI assistant to convert broker CSV exports into `trades.csv`, sync Yahoo/FRED/SEC data, format earnings call JSON, and configure read-only MCP safely. You can also open the live interactive **Setup Guide (`#onboarding`)** directly inside `slopberg serve`.

## Read-Only MCP Server (8 Core Tools)

Slopberg ships a zero-dependency **MCP 2025-06-18** stdio server with `inputSchema`, `outputSchema`, strict point-in-time cutoffs (`as_of` / `cutoff_instant`), tamper-evident cursor pagination, `fields` projection, and server-enforced privacy tiers (`research` / `analytics` / `personal`):

| Tool | Responsibility |
| --- | --- |
| `get_data_status` | Dataset health, date coverage, typed failure codes, privacy tier, and loaded signal engines |
| `list_instruments` | Effective-dated instrument discovery, asset classes, sectors, and dataset availability |
| `get_time_series` | Point-in-time historical series for `prices` (`1d`/`1w`/`1m`), `macro`, and `valuation` |
| `get_fundamentals` | Filing-dated financial metrics, ratios, provenance, and revisions |
| `get_portfolio` | `view=overview\|history\|transactions` strictly gated by privacy mode |
| `get_research` | Strict PIT `view=ticker\|scan\|market` (supports custom signal engines & `fields` projection) |
| `get_earnings_call_evidence` | Transcript `catalog`, `quarters`, keyword `search`, and sequential `turns` |
| `get_events` | Versioned buy/sell signal events and (in `personal` mode) private decision records |

Example MCP client configuration (works out of the box with offline demo data):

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

Want to switch the active signal engine without touching core code?

```bash
# Install the example external 5-factor plugin
python -m pip install -e ./examples/custom_signal_plugin

# Run immediately using the newly discovered entry-point engine
slopberg demo --primary donchian-breakout-v1
```

## Writing Your Own Buy/Sell Signal Engine

Implement the `SignalEngine` protocol (see `examples/custom_signal_plugin/` for a complete installable template):

```python
from slopberg.signals import (
    ActionTier, Coverage, EngineManifest, LadderStep,
    SignalContext, SignalEngine, SignalEvaluation, SignalFactor, SignalSide,
)

class MyStrategy:
    manifest = EngineManifest(
        engine_id="my-strategy-v1",
        version="1.0.0",
        name="My Custom Strategy",
        sides=(SignalSide.BUY, SignalSide.TRIM),
        min_bars=20,
    )

    def evaluate(self, ctx: SignalContext) -> tuple[SignalEvaluation, ...]:
        # ctx.bars, ctx.valuation, ctx.fundamentals, ctx.macro, ctx.position
        # are already filtered to obs <= ctx.as_of and known_at <= ctx.cutoff_instant.
        ...
```

Register it either via `pyproject.toml`:

```toml
[project.entry-points."slopberg.signal_engines"]
my-strategy-v1 = "my_pkg.strategy:create_engine"
```

Or drop a `.py` file exporting `create_engine()` into a directory listed under `plugin_dirs` in `slopberg.toml`.

## Documentation

- [Custom Signal Plugin Guide](docs/signal-plugin-guide.md) — contracts, packaging (`slopberg.signal_engines` / `plugin_dirs`), shadow comparison, and `slopberg verify`
- [PIT Semantics, Privacy Tiers & Local Data](docs/pit-and-privacy.md) — `as_of` / `known_at` causality, `research` / `analytics` / `personal` boundaries, and `trades.csv` accounting
- [MCP Server Reference](docs/mcp-reference.md) — client setup and example invocations for all 8 read-only tools
- [Runnable PIT & Conformance Walkthrough](examples/pit_verification.py) — zero-dependency script verifying built-in and external engines
- [Contributing](CONTRIBUTING.md) · [Security Policy](SECURITY.md) · [Changelog](CHANGELOG.md)

## Architecture & Roadmap

| Milestone | Scope | Status |
| --- | --- | --- |
| **M1** | Clean-room core package, PIT contracts, effective-dated instrument catalog, 3-tier privacy enforcement, `SignalEngine` plugin SDK, 2 heterogeneous built-ins, causal replay SDK, CLI, and CI hygiene gate | **Implemented** |
| **M2** | Read-only 8-tool MCP server (`outputSchema`, `fields` projection, cursor pagination, `get_data_status`, privacy tiers) | **Implemented** |
| **M3** | Pluggable real-world data providers (Yahoo, FRED, SEC EDGAR, CSV FIFO ledger), strategy-agnostic web terminal (EN / zh-CN), and idempotent notification sinks | **Implemented** |
| **M4** | Automated plugin conformance & PIT verifier (`slopberg verify`), external plugin test template, runnable PIT walkthrough, developer docs, wheel packaging CI, and `v0.1.0` readiness | **Implemented** |

## License

MIT — see [LICENSE](LICENSE).
