# Security Policy

## Scope & Threat Model

Slopberg is designed as a **local-first, read-only** investment research terminal and MCP server:

- **Privacy Boundaries**: Server-side privacy tiers (`research`, `analytics`, `personal`) are enforced before querying private datasets or running signal engines.
- **Network Binding**: `slopberg serve` binds `127.0.0.1` by default, rejects unauthenticated non-loopback binds when `privacy_mode` is `analytics` or `personal`, and validates `Host` and `Origin` headers to mitigate DNS rebinding and cross-origin browser reads.
- **Credentials & Sinks**: Notification secrets (`SLOPBERG_WEBHOOK_TOKEN`, `SLOPBERG_TELEGRAM_BOT_TOKEN`) are read exclusively from environment variables, require `https://`, disable automatic HTTP redirects, and are suppressed from error messages and SQLite delivery records.
- **Trusted Plugins**: Signal plugins loaded via entry points or `plugin_dirs` execute arbitrary Python code in-process. Only install or point `plugin_dirs` at code you trust.

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities (privacy bypasses, path traversal, credential leakage, XSS, or DNS-rebinding issues).

Instead, report the issue privately using GitHub's **Security Advisories** ("Report a vulnerability") on the repository, including:

1. Affected component (`mcp`, `web`, `notify`, `providers`, `signals`) and version.
2. Minimal reproduction steps or failing test case.
3. Expected vs. actual security boundary behavior.

We aim to acknowledge reports within 72 hours and ship a fix with a dedicated regression test as quickly as possible.
