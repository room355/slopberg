"""Built-in generic open-source example signal engines."""

from __future__ import annotations

from slopberg.signals.contracts import SignalEngine

from .ma_trend import MovingAverageTrendEngine
from .value_momentum import ValueMomentumEngine


def builtin_engines() -> tuple[SignalEngine, ...]:
    return (MovingAverageTrendEngine(), ValueMomentumEngine())


__all__ = ["MovingAverageTrendEngine", "ValueMomentumEngine", "builtin_engines"]
