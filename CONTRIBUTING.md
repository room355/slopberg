# Contributing to Slopberg

Thank you for your interest in contributing to Slopberg!

## Architecture Rules

1. **Zero Third-Party Runtime Dependencies in Core**: `src/slopberg/` uses Python 3.11+ standard library modules only. Keep optional provider or strategy integrations as standalone plugin packages.
2. **Strict Point-in-Time (PIT) Causality**: Never let future observations (`date > as_of` or `known_at > cutoff_instant`) affect historical evaluations, replays, or portfolio snapshots.
3. **Strategy-Agnostic Core**: Buy/sell signal logic belongs behind the `SignalEngine` protocol (`src/slopberg/signals/` or an external plugin). Core UI, CLI, MCP, replay, and notification code must never branch on specific strategy IDs or hardcoded factor counts.
4. **Fail-Closed Privacy**: Never touch private ledgers or watchlists in `research` mode, and never expose monetary values in `analytics` mode.

## Local Development Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python -m pip install -e ./examples/custom_signal_plugin
```

## Running Tests & Checks

```bash
# Full Python test suite (includes hygiene gate and regression suites)
python -m unittest discover -s tests -v

# External plugin conformance tests
python -m unittest discover -s examples/custom_signal_plugin/tests -v

# Automated plugin conformance verification
slopberg verify --engine value-momentum-v1
slopberg verify --engine ma-trend-v1
slopberg verify --engine donchian-breakout-v1

# Frontend ES module syntax check (if Node.js is installed)
node --check src/slopberg/web/static/app.js
```

## Pull Request Checklist

- Add focused unit/regression tests for every bug fix or new feature.
- Confirm `test_hygiene_gate.py` passes (no machine-specific home paths, API tokens, or private datasets).
- Keep commits focused and run `git diff --check` before opening a PR.
