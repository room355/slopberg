# Changelog

All notable changes to Slopberg are documented in this file.

## [0.1.0] - Unreleased

### Added
- **Clean-Room Core (`slopberg.core`)**: Bi-temporal point-in-time (`as_of` / `known_at`) domain models, effective-dated multi-asset `InstrumentCatalog`, fail-closed 3-tier `PrivacyMode` (`research`, `analytics`, `personal`), TOML/ENV/CLI configuration loader, and English-first (`en` / `zh-CN`) localization.
- **Modular Buy/Sell Signal Engine SDK (`slopberg.signals`)**: Strategy-agnostic `SignalEngine` protocol supporting arbitrary `factors[]`, engine-supplied `ladder[]`, blocking `vetoes[]`, multi-driver evaluations, shadow comparison engines, entry-point discovery (`slopberg.signal_engines`), and trusted `plugin_dirs`. Ships two heterogeneous built-in textbook engines (`ma-trend-v1`, `value-momentum-v1`) plus a standalone 5-factor external plugin template (`examples/custom_signal_plugin` -> `donchian-breakout-v1`).
- **Causal Replay & Plugin Conformance SDK (`slopberg.sdk`)**: Zero-lookahead session-by-session `replay_engine()` and automated `verify_engine()` checking contract validity, determinism, PIT prefix invariance, cross-tier privacy isolation, and edge-asset safety (`slopberg replay`, `slopberg verify`).
- **Read-Only MCP 2025-06-18 Server (`slopberg.mcp`)**: Zero-dependency stdio server exposing 8 read-only tools (`get_data_status`, `list_instruments`, `get_time_series`, `get_fundamentals`, `get_portfolio`, `get_research`, `get_earnings_call_evidence`, `get_events`) with `inputSchema`, `outputSchema`, `fields` projection, HMAC-signed privacy-bound cursors, and rate limiting.
- **Real-World Local Providers (`slopberg.providers`)**: Offline-testable `YahooPriceClient`, `FredMacroClient`, `SecEdgarClient`, strict PIT FIFO `csv_ledger`, and isolated `LocalCompositeProvider` (`slopberg sync`).
- **Strategy-Agnostic Notifications (`slopberg.notify`)**: Compact signal-first `format_signal_digest()` (`en` / `zh-CN`), atomic SQLite `DeliveryStore` with per-chunk resume (`0600` permissions), and `StdoutSink` / `WebhookSink` / `TelegramSink` (HTTPS enforced for Telegram and credentialed webhooks, automatic redirects disabled, `slopberg notify`).
- **Local Web Terminal (`slopberg.web`)**: Zero-build dark terminal UI with dynamic N-factor cards, live engine switching, shadow comparisons, `EN / 中文` toggle, strict CSP/Host/Origin protections, and an 8-tool MCP sidebar inspector (`slopberg serve`).
