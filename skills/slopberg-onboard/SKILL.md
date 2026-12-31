---
name: slopberg-onboard
description: >-
  Guide and automate local-first Slopberg onboarding: inspect current dataset
  readiness (`slopberg doctor`), convert any broker CSV export into Slopberg's
  strict PIT `trades.csv`, sync market prices (Yahoo Finance), SEC EDGAR filings,
  and FRED macro series, format earnings call transcripts and valuation bands
  into local JSON files, generate `slopberg.toml`, verify custom signal engines,
  and configure read-only MCP clients. Use whenever a user asks to onboard,
  import broker positions/trades, fetch fundamentals or transcripts, or wire up
  Slopberg with real local data.
---

# Slopberg Data Onboarding & Import Skill

Use this workflow when helping a user transition Slopberg from built-in `demo` data to real local data (`--provider local --data-dir ./local/data`), import a broker ledger, or add new companies, earnings calls, and macro datasets.

## Hard Safety & Privacy Rules

1. **Local-First & Zero Exfiltration**: Keep all private files (`trades.csv`, `watchlist.json`, `decisions.json`, `slopberg.toml`) inside gitignored `./local/` or the user's chosen local data directory. Never commit private ledgers, API keys, or emails to Git.
2. **Never Fabricate Missing Financial Data**: Never invent share counts, fill prices, dates, EPS, or transcript quotes. When a broker export lacks a required column (`trade_date`, `symbol`, `action`, `quantity`, `price`), ask the user to confirm before writing.
3. Preserve **point-in-time (PIT) timestamps** for all filings, earnings calls, valuations and optional overlays, including `market_risk.json`. Record both observation and availability times. Never backdate future information.
4. **Safe Privacy Defaults**:
   - Start verification with `--privacy-mode research` (public market data only).
   - Recommend `--privacy-mode analytics` (weights & NAV without dollar amounts or trade rows) for AI MCP clients.
   - Use `--privacy-mode personal` only on loopback (`127.0.0.1` / `localhost`) when the user explicitly wants full dollar values and trade history.

---

## Step 1 — Run Readiness Audit First

Before editing or fetching anything, inspect what is already configured:

```bash
slopberg doctor --json
```

If the user already has a local directory, pass `--provider local --data-dir ./local/data`. Summarize clearly:
- Active provider (`demo` vs `local`) and privacy tier (`research` / `analytics` / `personal`)
- Which datasets are `ready` vs `missing` (`prices`, `portfolio`, `fundamentals`, `earnings_calls`, `macro`, `market_risk`)
- Which environment variables are set (check presence only — never echo secret token values!)

---

## Step 2 — Convert Broker Exports to `./local/data/trades.csv`

Slopberg reconstructs FIFO holdings, realized/unrealized P&L, and cash-flow-adjusted NAV directly from a single standard CSV:

**Required columns** (first 5):
```csv
trade_date,symbol,action,quantity,price,fees,currency,note
2026-01-05,AAPL,buy,20,224.50,0,USD,Core entry
2026-03-18,AAPL,sell,5,242.00,0,USD,Partial trim
```

### Broker Column Mapping Checklist
When the user provides a raw CSV (Schwab, IBKR, Fidelity, Robinhood, Vanguard, Futu, or custom):
1. Map date -> `trade_date` in ISO `YYYY-MM-DD` format.
2. Normalize ticker -> uppercase `symbol` (e.g., `BRK.B`, `AAPL`, `SPY`).
3. Normalize side -> strictly lowercase `buy` or `sell` (`Bought`/`BOT`/`Purchase` -> `buy`; `Sold`/`SLD` -> `sell`). Skip non-execution rows (dividends, interest, cash transfers, journal adjustments) and explicitly report skipped row counts to the user.
4. Ensure `quantity` and `price` are strictly positive numbers (`abs(...)`), and `fees` is non-negative (`0` if absent).
5. Default `currency` to `USD` unless another ISO currency code is present.
6. Write atomically to `./local/data/trades.csv`, then verify every held symbol has price bars synced (Step 3) so positions can be priced cleanly.

Optional companion files in `./local/data/`:
- `watchlist.json`: `{"symbols": ["AAPL", "MSFT", "NVDA", "SPY"]}`
- `decisions.json`: `{"decisions": [{"decision_id": "dec-1", "event_id": "evt-1", "symbol": "AAPL", "side": "buy", "session": "2026-01-05", "known_at": "2026-01-05T21:00:00Z", "decision": "executed", "engine_id": "value-momentum-v1", "note": "Entry thesis"}]}`

---

## Step 3 — Sync Market Prices, SEC Filings & FRED Macro Series

1. **Daily OHLCV Bars (Yahoo Finance — Free, No API Key)**:
   Include `SPY` alongside all held and watched tickers so portfolio Beta and Market Risk index trend work automatically:
   ```bash
   slopberg sync --data-dir ./local/data --symbols AAPL,MSFT,NVDA,SPY,TLT,GLD
   ```

2. **SEC EDGAR Fundamentals (Free, Contact User-Agent Only)**:
   Ask the user for their contact email (required by SEC fair-access policy) if `SLOPBERG_SEC_USER_AGENT` is not set. Pass each equity as `--sec-cik SYMBOL=CIK` (repeat flag per ticker; ETFs do not have 10-K/10-Q company facts):
   ```bash
   export SLOPBERG_SEC_USER_AGENT="SlopbergResearch/0.1 (you@example.com)"
   slopberg sync --data-dir ./local/data \
     --sec-cik AAPL=0000320193 \
     --sec-cik MSFT=0000789019 \
     --sec-cik NVDA=0001045810
   ```

3. **Macro & Volatility Series (FRED Public CSV — Free, No API Key)**:
   Use native FRED series IDs (`CPIAUCSL` for CPI index, `UNRATE` for unemployment & Sahm Rule, `DGS10`/`DGS2`/`DGS3MO`/`T10Y2Y` for yields, `VIXCLS` for VIX):
   ```bash
   slopberg sync --data-dir ./local/data \
     --macro DGS10,DGS2,DGS3MO,T10Y2Y,CPIAUCSL,UNRATE,VIXCLS
   ```

4. To add **credit spreads and financial conditions**, sync high-yield OAS (`BAMLH0A0HYM2`), investment-grade OAS (`BAMLC0A0CM`) and the Chicago Fed NFCI. For **sector rotation**, include SPY with all 11 sector ETFs to compare excess returns over 5, 20 and 60 sessions. The longest horizon needs 61 closes.

   ```bash
   slopberg sync --data-dir ./local/data --macro BAMLH0A0HYM2,BAMLC0A0CM,NFCI
   slopberg sync --data-dir ./local/data --symbols SPY,XLK,XLF,XLV,XLY,XLP,XLE,XLI,XLB,XLU,XLRE,XLC
   ```

   FRED CSV sync records retrieval time in `known_at`. Earlier cutoffs may exclude newly synced data. Market Risk converts FRED spreads from percent to basis points and uses the latest visible FRED value for each spread and NFCI before consulting the local snapshot.

5. **Official Macro Calendar, FOMC Statement Diff & 4D FOMC Minutes (Free, No API Key)**:
   Fetch BLS/OMB CPI/NFP/PPI, BEA PCE/GDP, and Federal Reserve FOMC calendars, latest 2 FOMC statement diffs, and deterministic zero-LLM 4-dimension FOMC Minutes analysis directly into `./local/data/macro_calendar.json`:
   ```bash
   slopberg sync --data-dir ./local/data --macro-calendar
   ```

6. **Full 5-Tab Liquidity Monitor (Free, No API Key)**:
   Fetch NY Fed SOFR/EFFR/ON RRP/SRF, Federal Reserve H.4.1 balance sheet & reserves, US Treasury DTS TGA balance, MSPD debt share/maturities, TreasuryDirect upcoming settlements, 6–7 liquidity rules, and 8-week fiscal reserve outlook directly into `./local/data/liquidity.json`:
   ```bash
   slopberg sync --data-dir ./local/data --liquidity
   ```

---

## Step 4 — Import Earnings Call Transcripts & Optional Valuations / Overlays

1. **Earnings Call Transcripts (`./local/data/earnings_calls/<SYMBOL>.json`)**:
   When the user shares an IR transcript, PDF, or text notes, segment it into ordered turns (`prepared_remarks` / `qa`) with the real call UTC timestamp (`event_time`):
   ```json
   {
     "turns": [
       {
         "period": "2026Q1",
         "event_time": "2026-01-30T22:00:00Z",
         "section": "prepared_remarks",
         "turn_index": 1,
         "speaker": "CEO",
         "role": "executive",
         "text": "Verbatim or faithfully summarized remark..."
       }
     ]
   }
   ```

2. **Optional Valuation Bands (`./local/data/valuations/<SYMBOL>.json`)**:
   ```json
   {
     "valuations": [
       {
         "as_of": "2026-01-15",
         "pe_ttm": 28.5,
         "pe_percentile_3y": 42.0,
         "fair_value_low": 190.0,
         "fair_value_base": 225.0,
         "fair_value_high": 260.0,
         "method": "composite"
       }
     ]
   }
   ```

3. **Optional Macro/Liquidity/Live Overlays**. Save regular, non-symlink JSON files in `./local/data/`. Use ISO dates and finite numbers. Omit missing sections.
   - `liquidity.json` requires `as_of`. Record `known_at` when available. Each section works independently of the 8-week reserve model and H.4.1 balance sheet.
     - In `funding`, supply `sofr_pct`, `effr_pct`, `iorb_pct`, `sofr_effr_bp`, `srf_usage_b` and a `series` array of up to 120 points with `date`, `sofr_effr_bp` and optional `on_rrp_b`. Check the 20/60/120-session chart against observations available through the cutoff.
     - In `settlements`, supply up to 60 schedule rows with `date`, `security_type`, `gross_issuance_b`, `maturities_b`, `net_settlement_b`, `note_zh` and `note_en`. Use USD billions for `_b` amounts. Verify net issuance equals gross issuance minus maturities. Check the 14/30/60/90-day totals against the schedule known at the cutoff.
   - In `macro_calendar.json`, give each `events` entry a `name_en` or `name_zh`, `scheduled_date_et`, `time_et` and `status` (`awaiting_release` or `released_complete`). Optional fields include `prior`, `consensus` (or `forecast`), `summary_zh`, `summary_en` and `series_id` for a linked chart. Keep summaries safe to show before release. Record the actual availability time in `known_at`. Only released events within both date cutoffs can show `actual`, `surprise`, `revision` and `rates_reaction_bp` (`dgs2_bp`, `dgs10_bp`). The file also supports an optional `fomc_diff`.
   - Open a Macro indicator to compare 1Y/3Y/5Y/All history in Raw, YoY and MoM views. Verify changes in percentage points for rates and spreads, and percent changes against positive prior levels for indexes.
   - `live_sessions.json` contains FOMC press conference hawk-dove signals and bilingual segments. Include `started_at` for each session.

4. For **market risk history**, either run the built-in zero-key collector:
   ```bash
   slopberg sync --data-dir ./local/data --market-risk
   ```
   (fetches Cboe VIX/VIX3M, Yahoo `^MOVE`/DXY/WTI/Copper/Gold, and RSP/SPY & QQQE/QQQ equal-weight breadth proxies while preserving any user-imported constituent breadth or dealer Gamma), or manually save `./local/data/market_risk.json` as a regular file up to 5 MiB. Supply one snapshot, an array or the envelope below. Use finite numbers and omit unavailable metrics. Replace all sample values with sourced observations.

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

   - Require the observation date (`as_of`) and actual availability time (`known_at`, with UTC offset or `Z`) on every snapshot. Keep previous snapshots when appending observations.
   - Pair `vix` and `vix3m` for the ratio over 21, 63 or 126 sessions. Supply spreads in basis points, MOVE and NFCI in index units and `gamma_direction` as `positive` or `negative` when known.
   - Only supply `sector_strength` as a fallback when no sector ETF bars are visible. Use the tickers in Step 3, returns in percent and excess over SPY in percentage points.

---

## Step 5 — Generate `slopberg.toml`, Verify & Wire MCP

1. **Create `slopberg.toml`** (do not overwrite an existing config without asking):
   ```toml
   [general]
   locale = "zh-CN"
   privacy_mode = "personal"

   [data]
   provider = "local"
   data_dir = "./local/data"

   [signals]
   primary = "value-momentum-v1"
   compare = ["ma-trend-v1"]
   plugin_dirs = []
   ```

2. **Run End-to-End Local Checks**:
   ```bash
   slopberg doctor --provider local --data-dir ./local/data --privacy-mode research
   slopberg verify --engine value-momentum-v1
   slopberg notify --dry-run
   slopberg serve --provider local --data-dir ./local/data --privacy-mode personal --port 8780
   ```

3. **Configure Read-Only MCP Client** (always use an **absolute path** for `--data-dir` and default to `--privacy-mode analytics` unless the user asks for `personal`):
   ```json
   {
     "mcpServers": {
       "slopberg": {
         "command": "slopberg",
         "args": [
           "mcp",
           "--provider", "local",
           "--data-dir", "/absolute/path/to/slopberg/local/data",
           "--privacy-mode", "analytics"
         ]
       }
     }
   }
   ```
