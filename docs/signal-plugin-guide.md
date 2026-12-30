# Building Custom Buy/Sell Signal Engines

Slopberg decouples **data governance, point-in-time (PIT) causality, replay, notifications, MCP, and the Web Terminal** from **buy/sell signal logic**. You can replace the built-in example strategies—or maintain a completely private proprietary strategy in a separate repository—without editing Slopberg core.

## 1. The `SignalEngine` Contract

Every signal engine implements two members (`slopberg.signals.SignalEngine`):

- `manifest: EngineManifest` — static metadata (`engine_id`, `version`, `sides`, `min_bars`, `default_settings`).
- `evaluate(ctx: SignalContext) -> tuple[SignalEvaluation, ...]` — a pure, deterministic function.

The host (`SignalRunner`) guarantees that every field on `ctx` (`bars`, `fundamentals`, `valuation`, `macro`, and `position`) is already filtered to `observation_date <= ctx.as_of` and `known_at <= ctx.cutoff_instant`, and redacted according to `ctx.privacy_mode`.

### Strategy-Agnostic Output Fields

Every downstream consumer (ranking, CLI, Web Terminal, notification digest, replay SDK, and MCP `get_research` / `get_events`) renders purely from these universal fields:

| Field | Role |
| --- | --- |
| `side` | `SignalSide.BUY` or `SignalSide.TRIM` |
| `driver_id` | Distinct driver key when an engine emits multiple independent triggers per `(symbol, side)` |
| `action_tier` | `ACTIONABLE`, `WATCH`, or `QUIET` (drives digest expansion and ranking) |
| `severity_rank` | Integer `0..100` for ordering within each tier |
| `coverage` | `COMPLETE`, `PARTIAL`, `UNAVAILABLE`, or `INAPPLICABLE` (e.g., cash equivalents) |
| `factors` | Arbitrary tuple of `SignalFactor(key, label, state, value, unit, explanation)` — 1, 4, 5, or N factors render identically |
| `ladder` | Engine-supplied `LadderStep` legend rendered dynamically by the Web Terminal |
| `vetoes` | `SignalVeto(code, label, reason, blocks_action=True)` — blocks actionable alerts without changing trigger `event_id` |
| `evidence` | Auditable `SignalEvidence` items (validated so `observed_on <= ctx.as_of` and `known_at <= ctx.cutoff_instant`) |

## 2. Minimal Example

See [`examples/custom_signal_plugin/`](../examples/custom_signal_plugin/) for a complete installable 5-factor plugin (`donchian-breakout-v1`).

```python
from slopberg.signals import (
    ActionTier, Coverage, EngineManifest, FactorState, LadderStep,
    SignalContext, SignalEvaluation, SignalFactor, SignalSide,
)

class MyRsiEngine:
    manifest = EngineManifest(
        engine_id="my-rsi-v1",
        version="1.0.0",
        name="Simple RSI Pullback",
        sides=(SignalSide.BUY,),
        min_bars=15,
        default_settings=(("oversold", 30.0),),
    )

    def evaluate(self, ctx: SignalContext) -> tuple[SignalEvaluation, ...]:
        if ctx.instrument.is_cash_equivalent:
            return (
                SignalEvaluation(
                    engine_id=self.manifest.engine_id,
                    engine_version=self.manifest.version,
                    symbol=ctx.symbol,
                    side=SignalSide.BUY,
                    as_of=ctx.as_of,
                    cutoff_instant=ctx.cutoff_instant,
                    status="inapplicable",
                    coverage=Coverage.INAPPLICABLE,
                    severity_rank=0,
                    action_tier=ActionTier.QUIET,
                    label="Not Applicable",
                    summary="Cash equivalents are excluded.",
                ),
            )
        if len(ctx.bars) < self.manifest.min_bars:
            return (
                SignalEvaluation(
                    engine_id=self.manifest.engine_id,
                    engine_version=self.manifest.version,
                    symbol=ctx.symbol,
                    side=SignalSide.BUY,
                    as_of=ctx.as_of,
                    cutoff_instant=ctx.cutoff_instant,
                    status="insufficient_history",
                    coverage=Coverage.UNAVAILABLE,
                    severity_rank=0,
                    action_tier=ActionTier.QUIET,
                    label="Insufficient History",
                    summary=f"Need {self.manifest.min_bars} bars.",
                ),
            )
        closes = [b.close for b in ctx.bars[-self.manifest.min_bars :]]
        deltas = [b - a for a, b in zip(closes, closes[1:])]
        gains = sum(d for d in deltas if d > 0) / len(deltas)
        losses = sum(-d for d in deltas if d < 0) / len(deltas)
        rsi = 100.0 if losses == 0 else round(100.0 - 100.0 / (1.0 + gains / losses), 2)
        oversold = float(ctx.setting("oversold", 30.0))
        triggered = rsi <= oversold
        return (
            SignalEvaluation(
                engine_id=self.manifest.engine_id,
                engine_version=self.manifest.version,
                symbol=ctx.symbol,
                side=SignalSide.BUY,
                as_of=ctx.as_of,
                cutoff_instant=ctx.cutoff_instant,
                status="oversold_entry" if triggered else "neutral",
                coverage=Coverage.COMPLETE,
                severity_rank=80 if triggered else 10,
                action_tier=ActionTier.ACTIONABLE if triggered else ActionTier.QUIET,
                label="RSI Oversold" if triggered else "RSI Neutral",
                summary=f"RSI(14)={rsi:.2f} vs threshold {oversold:.1f}.",
                factors=(
                    SignalFactor(
                        key="rsi14",
                        label="RSI(14)",
                        state=FactorState.TRIGGERED if triggered else FactorState.NEUTRAL,
                        value=rsi,
                    ),
                ),
                ladder=(
                    LadderStep(rank=80, status="oversold_entry", label="RSI Oversold", condition=f"RSI <= {oversold:.1f}"),
                    LadderStep(rank=10, status="neutral", label="RSI Neutral", condition=f"RSI > {oversold:.1f}"),
                ),
            ),
        )

def create_engine() -> MyRsiEngine:
    return MyRsiEngine()
```

## 3. Packaging & Discovery

Choose either mechanism (both work with CLI, MCP, Web Terminal, and `slopberg notify`):

### Option A — Standard Python Entry Point (Recommended for Private or Shared Packs)

In your separate package's `pyproject.toml`:

```toml
[project.entry-points."slopberg.signal_engines"]
my-rsi-v1 = "my_private_signals.rsi:create_engine"
```

Install into the same virtual environment (`pip install -e ../my-private-signals`) and verify with `slopberg engines`.

### Option B — Trusted Local Plugin Directory

Drop a `.py` file exporting `create_engine()` into a local directory and configure `slopberg.toml`:

```toml
[signals]
primary = "my-rsi-v1"
compare = ["value-momentum-v1"]
plugin_dirs = ["./local/plugins"]

[signals.settings."my-rsi-v1"]
oversold = 28.0
```

> Shadow engines listed in `compare` run side-by-side in the Web Terminal and in MCP `get_research` when `include_comparisons: true` is passed on `view="ticker"` or `view="scan"`, but **never** emit actionable alerts in `slopberg notify`.

## 4. Automated Verification & Causal Replay

Before using a custom engine in production, run the built-in conformance suite and causal replay:

```bash
# Runs contract, determinism, PIT prefix invariance, privacy isolation, and edge-asset checks
slopberg verify --engine my-rsi-v1

# Measures forward returns and adverse excursions with zero look-ahead bias
slopberg replay --engine my-rsi-v1 --symbols AAPL,MSFT,SPY --horizons 5,10,20
```

You can also embed `slopberg.sdk.verify_engine()` directly inside your plugin repository's `unittest` / `pytest` suite (see [`examples/custom_signal_plugin/tests/test_donchian_engine.py`](../examples/custom_signal_plugin/tests/test_donchian_engine.py)).
