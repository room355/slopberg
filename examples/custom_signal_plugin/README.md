# Example External Signal Plugin (`donchian-breakout-v1`)

This standalone package shows how to implement and distribute a custom 5-factor buy/sell signal engine for Slopberg with zero edits to Slopberg core.

## Option 1: Install via Python Entry Point

```bash
python -m pip install -e ./examples/custom_signal_plugin
slopberg engines
slopberg verify --engine donchian-breakout-v1
slopberg demo --primary donchian-breakout-v1
```

## Run Plugin Conformance Tests

```bash
python -m unittest discover -s ./examples/custom_signal_plugin/tests -v
```

## Option 2: Load Directly from a Trusted Plugin Directory

```bash
slopberg demo \
  --plugin-dir ./examples/custom_signal_plugin/src/donchian_example \
  --primary donchian-breakout-v1
```
