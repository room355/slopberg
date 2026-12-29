"""Modular buy/sell signal engine contracts, registry, and runner."""

from .contracts import (
    SIGNAL_CONTRACT_VERSION,
    ActionTier,
    Coverage,
    EngineManifest,
    FactorState,
    LadderStep,
    SignalContext,
    SignalEngine,
    SignalEvaluation,
    SignalEvidence,
    SignalFactor,
    SignalSide,
    SignalVeto,
    compute_evaluation_id,
    compute_event_id,
    hash_settings,
)
from .registry import ENTRY_POINT_GROUP, EngineRegistry, PluginLoadError, RegisteredEngine
from .runner import SignalRunner, SignalRunResult, rank_evaluations

__all__ = [
    "ActionTier",
    "Coverage",
    "ENTRY_POINT_GROUP",
    "EngineManifest",
    "EngineRegistry",
    "FactorState",
    "LadderStep",
    "PluginLoadError",
    "RegisteredEngine",
    "SIGNAL_CONTRACT_VERSION",
    "SignalContext",
    "SignalEngine",
    "SignalEvaluation",
    "SignalEvidence",
    "SignalFactor",
    "SignalRunResult",
    "SignalRunner",
    "SignalSide",
    "SignalVeto",
    "compute_evaluation_id",
    "compute_event_id",
    "hash_settings",
    "rank_evaluations",
]
