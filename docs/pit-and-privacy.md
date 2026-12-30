# Point-in-Time (PIT) Semantics, Privacy Tiers & Local Data

## 1. Bi-Temporal Point-in-Time Model

Every time-varying record in Slopberg carries two distinct timestamps:

- **Observation Date (`date` / `period_end` / `observation_date` / `as_of`)**: The business period or trading session the metric describes.
- **Knowledge Timestamp (`known_at`, timezone-aware)**: When that observation or revision actually became observable.

A record is visible at `(as_of, cutoff_instant)` **if and only if**:

```text
observation_date <= as_of  AND  known_at <= cutoff_instant
```

### Real-World Provider Guarantees (`slopberg sync`)

- **Yahoo Finance (`YahooPriceClient`)**: Preserves unadjusted execution-compatible daily OHLCV bars (`adjusted=False`) and skips unfinished intraday bars whose session close (`16:00 America/New_York`) is still in the future.
- **SEC EDGAR (`SecEdgarClient`)**: Uses conservative end-of-day dissemination timestamps (`23:59:59 America/New_York` unless an explicit acceptance timestamp is present) so after-hours filings never leak into the same day's 16:00 ET close. Filters duration-dependent flow lines strictly to quarterly (70–115d) or annual (330–400d) spans, selects XBRL tags per accession, preserves same-day amendments as separate revisions, and excludes non-cash accrued capital expenditures from free cash flow.
- **FRED (`FredMacroClient`)**: Because public `fredgraph.csv` lacks ALFRED vintage timestamps, observations are conservatively stamped with `max(close_cutoff(observation_date), retrieved_at)` to prevent retroactive revision lookahead.

## 2. Server-Side Privacy Tiers

Privacy is enforced **server-side before querying private datasets or evaluating signals**, and caches / pagination cursors are isolated per privacy tier:

| Privacy Mode | Market / Macro / Signals | Portfolio Weights & Exposures | Quantities, Cost Basis, Values, Trades & Decisions | Non-Loopback Web Bind |
| --- | --- | --- | --- | --- |
| `research` (default) | Allowed | Hidden (`403` / `REDACTED_BY_PRIVACY_MODE`) | Hidden | Allowed (with notice) |
| `analytics` | Allowed | Allowed (`total_value = null`, tx count redacted) | Hidden (`403` / `REQUIRES_PERSONAL_PRIVACY_MODE`) | Rejected (loopback only) |
| `personal` | Allowed | Allowed | Allowed | Rejected (loopback only) |

In `research` mode, `LocalCompositeProvider` does not read `trades.csv`, `watchlist.json`, or `decisions.json`, and builds `list_instruments` strictly from public datasets.

## 3. Local Dataset Directory (`provider = "local"`)

Store private datasets under gitignored `./local/data` (or `/data/`):

```text
local/data/
├── instruments.json          # Optional effective-dated AssetClass / sector overrides
├── prices/<SYMBOL>.json      # Daily OHLCV bars (`slopberg sync --symbols`)
├── macro/<SERIES_ID>.json    # Macro time series (`slopberg sync --macro`)
├── fundamentals/<SYMBOL>.json# Filing-dated XBRL metrics (`slopberg sync --sec-cik`)
├── valuations/<SYMBOL>.json  # Optional historical valuation multiples & fair value bands
├── earnings_calls/<SYM>.json # Optional timestamped transcript turns
├── watchlist.json            # Optional private watchlist ({"symbols": ["AAPL", ...]})
├── decisions.json            # Optional private decision journal
└── trades.csv                # Optional generic broker trade ledger
```

### `trades.csv` Format & Accounting Rules

Required columns: `trade_date,symbol,action,quantity,price`
Optional columns: `transaction_id,known_at,fees,currency,note`

- `action` must be `buy` or `sell`; `quantity > 0`, `price > 0`, `fees >= 0`.
- `transaction_id` values must be unique; CSV row order is preserved when both `trade_date` and `known_at` tie.
- Oversells (selling more than currently held FIFO quantity) and mixed currencies fail validation loudly instead of silently distorting weights or NAV.
- Instruments classified as `cash_equivalent` fall back to par `1.0` when price bars are absent; unpriceable non-cash holdings fail closed rather than inflating remaining portfolio weights.
- `build_portfolio_history()` enforces per-session `day_cutoff` bar visibility, settles full liquidations cleanly before re-entry, and carries pending cash flows across unpriced sessions.
