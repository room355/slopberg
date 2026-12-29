"""Versioned, strategy-agnostic buy/sell signal engine contracts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from hashlib import sha256
import json
from math import isfinite
import re
from typing import Any, Mapping, Protocol, runtime_checkable

from slopberg.core.instruments import AssetClass, Instrument
from slopberg.core.pit import (
    Bar,
    FundamentalSnapshot,
    MacroPoint,
    PositionSnapshot,
    ValuationSnapshot,
    parse_instant,
    parse_iso_date,
)
from slopberg.core.privacy import PrivacyMode, parse_privacy_mode

SIGNAL_CONTRACT_VERSION = "1.0"
ENGINE_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
DRIVER_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")


class SignalSide(StrEnum):
    BUY = "buy"
    TRIM = "trim"


class ActionTier(StrEnum):
    ACTIONABLE = "actionable"
    WATCH = "watch"
    QUIET = "quiet"


class Coverage(StrEnum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    UNAVAILABLE = "unavailable"
    INAPPLICABLE = "inapplicable"


class FactorState(StrEnum):
    TRIGGERED = "triggered"
    MILD = "mild"
    NEUTRAL = "neutral"
    WARNING = "warning"
    UNAVAILABLE = "unavailable"
    INAPPLICABLE = "inapplicable"


@dataclass(frozen=True)
class SignalFactor:
    """Single interpretable factor rendered generically by UI, digests, and MCP."""

    key: str
    label: str
    state: FactorState
    value: float | str | bool | None = None
    unit: str | None = None
    explanation: str = ""

    def __post_init__(self) -> None:
        if isinstance(self.state, str):
            object.__setattr__(self, "state", FactorState(self.state))
        if type(self.value) is float and not isfinite(self.value):
            raise ValueError(f"SignalFactor {self.key!r} value must be finite")

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "state": self.state.value,
            "value": self.value,
            "unit": self.unit,
            "explanation": self.explanation,
        }


@dataclass(frozen=True)
class LadderStep:
    """Engine-supplied severity ladder step for generic tooltip & legend rendering."""

    rank: int
    status: str
    label: str
    condition: str

    def __post_init__(self) -> None:
        if not (0 <= self.rank <= 100):
            raise ValueError(f"LadderStep rank must be in 0..100, got {self.rank}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "rank": self.rank,
            "status": self.status,
            "label": self.label,
            "condition": self.condition,
        }


@dataclass(frozen=True)
class SignalVeto:
    """Guardrail or risk veto that adjusts guidance without mutating trigger identity."""

    code: str
    label: str
    reason: str
    blocks_action: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "label": self.label,
            "reason": self.reason,
            "blocks_action": self.blocks_action,
        }


def freeze_setting_value(value: Any) -> Any:
    """Recursively convert mutable collections into immutable tuples."""
    if isinstance(value, Mapping):
        return tuple((str(k), freeze_setting_value(v)) for k, v in sorted(value.items(), key=lambda kv: str(kv[0])))
    if isinstance(value, (list, tuple)):
        return tuple(freeze_setting_value(v) for v in value)
    if isinstance(value, (set, frozenset)):
        return tuple(sorted((freeze_setting_value(v) for v in value), key=repr))
    return value


def freeze_settings_items(raw: Mapping[str, Any] | tuple[tuple[str, Any], ...] | None) -> tuple[tuple[str, Any], ...]:
    if not raw:
        return ()
    items = raw.items() if isinstance(raw, Mapping) else raw
    return tuple(sorted(((str(k), freeze_setting_value(v)) for k, v in items), key=lambda kv: kv[0]))


@dataclass(frozen=True)
class SignalEvidence:
    """Auditable evidence item backing a signal evaluation."""

    kind: str
    label: str
    value: float | str | bool | None = None
    observed_on: date | None = None
    known_at: datetime | None = None
    source: str = ""

    def __post_init__(self) -> None:
        if type(self.value) is float and not isfinite(self.value):
            raise ValueError(f"SignalEvidence {self.label!r} value must be finite")
        if self.observed_on is not None:
            object.__setattr__(self, "observed_on", parse_iso_date(self.observed_on))
        if self.known_at is not None:
            object.__setattr__(self, "known_at", parse_instant(self.known_at))

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "label": self.label,
            "value": self.value,
            "observed_on": self.observed_on.isoformat() if self.observed_on else None,
            "known_at": self.known_at.isoformat() if self.known_at else None,
            "source": self.source,
        }


@dataclass(frozen=True)
class EngineManifest:
    """Declarative metadata validated at plugin registration time."""

    engine_id: str
    version: str
    name: str
    description: str = ""
    sides: tuple[SignalSide, ...] = (SignalSide.BUY, SignalSide.TRIM)
    contract_version: str = SIGNAL_CONTRACT_VERSION
    min_bars: int = 1
    required_inputs: tuple[str, ...] = ("bars",)
    supported_asset_classes: tuple[AssetClass, ...] = ()
    default_settings: tuple[tuple[str, Any], ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.engine_id, str) or not ENGINE_ID_RE.fullmatch(self.engine_id):
            raise ValueError(f"Invalid engine_id {self.engine_id!r}; must match {ENGINE_ID_RE.pattern}")
        if not isinstance(self.version, str) or not self.version.strip():
            raise ValueError("EngineManifest.version must be a non-empty string")
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("EngineManifest.name must be a non-empty string")
        if self.contract_version != SIGNAL_CONTRACT_VERSION:
            raise ValueError(
                f"Unsupported signal contract_version {self.contract_version!r}; expected {SIGNAL_CONTRACT_VERSION!r}"
            )
        normalized_sides = tuple(SignalSide(s) for s in self.sides)
        if not normalized_sides:
            raise ValueError("EngineManifest.sides must include at least one SignalSide")
        object.__setattr__(self, "sides", tuple(dict.fromkeys(normalized_sides)))
        if type(self.min_bars) is not int or self.min_bars < 1:
            raise ValueError("EngineManifest.min_bars must be a positive integer")
        object.__setattr__(self, "required_inputs", tuple(str(i) for i in self.required_inputs))
        object.__setattr__(
            self,
            "supported_asset_classes",
            tuple(AssetClass(c) for c in self.supported_asset_classes),
        )
        object.__setattr__(self, "default_settings", freeze_settings_items(self.default_settings))

    @property
    def default_settings_dict(self) -> dict[str, Any]:
        return dict(self.default_settings)

    def to_dict(self) -> dict[str, Any]:
        return {
            "engine_id": self.engine_id,
            "version": self.version,
            "name": self.name,
            "description": self.description,
            "sides": [side.value for side in self.sides],
            "contract_version": self.contract_version,
            "min_bars": self.min_bars,
            "required_inputs": list(self.required_inputs),
            "supported_asset_classes": [ac.value for ac in self.supported_asset_classes],
            "default_settings": self.default_settings_dict,
        }


@dataclass(frozen=True)
class SignalContext:
    """Strictly immutable, point-in-time input context supplied by the host."""

    instrument: Instrument
    as_of: date
    cutoff_instant: datetime
    privacy_mode: PrivacyMode = PrivacyMode.RESEARCH
    interval: str = "1d"
    bars: tuple[Bar, ...] = ()
    fundamentals: tuple[FundamentalSnapshot, ...] = ()
    valuation: ValuationSnapshot | None = None
    position: PositionSnapshot | None = None
    macro: tuple[tuple[str, tuple[MacroPoint, ...]], ...] = ()
    settings: tuple[tuple[str, Any], ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "as_of", parse_iso_date(self.as_of))
        object.__setattr__(self, "cutoff_instant", parse_instant(self.cutoff_instant))
        object.__setattr__(self, "privacy_mode", parse_privacy_mode(self.privacy_mode))
        object.__setattr__(self, "bars", tuple(self.bars))
        object.__setattr__(self, "fundamentals", tuple(self.fundamentals))
        object.__setattr__(self, "macro", tuple((k, tuple(v)) for k, v in sorted(self.macro)))
        object.__setattr__(self, "settings", freeze_settings_items(self.settings))

    @property
    def symbol(self) -> str:
        return self.instrument.symbol

    @property
    def latest_bar(self) -> Bar | None:
        return self.bars[-1] if self.bars else None

    @property
    def latest_fundamentals(self) -> FundamentalSnapshot | None:
        return self.fundamentals[-1] if self.fundamentals else None

    @property
    def macro_map(self) -> dict[str, tuple[MacroPoint, ...]]:
        return dict(self.macro)

    @property
    def settings_map(self) -> dict[str, Any]:
        return dict(self.settings)

    def setting(self, key: str, default: Any = None) -> Any:
        for k, v in self.settings:
            if k == key:
                return v
        return default


def compute_event_id(
    *,
    engine_id: str,
    engine_version: str,
    symbol: str,
    side: SignalSide | str,
    driver_id: str,
    as_of: date | str,
    status: str,
) -> str:
    """Stable logical trigger ID independent of prose wording or subsequent vetoes."""
    payload = json.dumps(
        {
            "engine_id": engine_id,
            "engine_version": engine_version,
            "symbol": symbol,
            "side": SignalSide(side).value,
            "driver_id": driver_id,
            "as_of": parse_iso_date(as_of).isoformat(),
            "status": status,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return "sig-" + sha256(payload.encode("utf-8")).hexdigest()[:16]


def compute_evaluation_id(
    *,
    engine_id: str,
    engine_version: str,
    config_hash: str,
    privacy_mode: PrivacyMode | str,
    symbol: str,
    side: SignalSide | str,
    driver_id: str,
    as_of: date | str,
    cutoff_instant: datetime | str,
    input_fingerprint: str,
) -> str:
    """Reproducible evaluation revision fingerprint partitioned by engine, config, cutoff, and privacy."""
    payload = json.dumps(
        {
            "engine_id": engine_id,
            "engine_version": engine_version,
            "config_hash": config_hash,
            "privacy_mode": parse_privacy_mode(privacy_mode).value,
            "symbol": symbol,
            "side": SignalSide(side).value,
            "driver_id": driver_id,
            "as_of": parse_iso_date(as_of).isoformat(),
            "cutoff_instant": parse_instant(cutoff_instant).isoformat(),
            "input_fingerprint": input_fingerprint,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return "eval-" + sha256(payload.encode("utf-8")).hexdigest()[:16]


def hash_settings(settings: Mapping[str, Any] | tuple[tuple[str, Any], ...]) -> str:
    frozen = freeze_settings_items(settings)
    encoded = json.dumps(frozen, sort_keys=True, separators=(",", ":"), default=str, allow_nan=False)
    return sha256(encoded.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class SignalEvaluation:
    """Universal, strategy-agnostic evaluation consumed by ranking, UI, digests, and MCP."""

    engine_id: str
    engine_version: str
    symbol: str
    side: SignalSide
    as_of: date
    cutoff_instant: datetime
    status: str
    coverage: Coverage
    severity_rank: int
    action_tier: ActionTier
    label: str
    summary: str
    driver_id: str = "primary"
    guidance: str = ""
    factors: tuple[SignalFactor, ...] = ()
    ladder: tuple[LadderStep, ...] = ()
    vetoes: tuple[SignalVeto, ...] = ()
    evidence: tuple[SignalEvidence, ...] = ()
    tie_break: float = 0.0
    event_id: str = ""
    evaluation_id: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "side", SignalSide(self.side))
        object.__setattr__(self, "as_of", parse_iso_date(self.as_of))
        object.__setattr__(self, "cutoff_instant", parse_instant(self.cutoff_instant))
        object.__setattr__(self, "coverage", Coverage(self.coverage))
        object.__setattr__(self, "action_tier", ActionTier(self.action_tier))
        if self.action_tier is ActionTier.ACTIONABLE and self.coverage in (
            Coverage.UNAVAILABLE,
            Coverage.INAPPLICABLE,
        ):
            raise ValueError(
                f"Contradictory SignalEvaluation: action_tier=actionable is invalid with coverage={self.coverage.value}"
            )
        if type(self.severity_rank) is not int or not (0 <= self.severity_rank <= 100):
            raise ValueError(f"severity_rank must be an integer in 0..100, got {self.severity_rank!r}")
        if not isinstance(self.driver_id, str) or not DRIVER_ID_RE.fullmatch(self.driver_id):
            raise ValueError(f"Invalid driver_id {self.driver_id!r}")
        if type(self.tie_break) not in (int, float) or not isfinite(self.tie_break):
            raise ValueError(f"tie_break must be finite, got {self.tie_break!r}")
        object.__setattr__(self, "factors", tuple(self.factors))
        object.__setattr__(self, "ladder", tuple(self.ladder))
        object.__setattr__(self, "vetoes", tuple(self.vetoes))
        object.__setattr__(self, "evidence", tuple(self.evidence))
        if not self.event_id:
            object.__setattr__(
                self,
                "event_id",
                compute_event_id(
                    engine_id=self.engine_id,
                    engine_version=self.engine_version,
                    symbol=self.symbol,
                    side=self.side,
                    driver_id=self.driver_id,
                    as_of=self.as_of,
                    status=self.status,
                ),
            )

    @property
    def is_actionable(self) -> bool:
        return self.action_tier is ActionTier.ACTIONABLE and self.coverage in (Coverage.COMPLETE, Coverage.PARTIAL)

    @property
    def has_blocking_veto(self) -> bool:
        return any(v.blocks_action for v in self.vetoes)

    def to_dict(self) -> dict[str, Any]:
        return {
            "engine_id": self.engine_id,
            "engine_version": self.engine_version,
            "symbol": self.symbol,
            "side": self.side.value,
            "driver_id": self.driver_id,
            "as_of": self.as_of.isoformat(),
            "cutoff_instant": self.cutoff_instant.isoformat(),
            "status": self.status,
            "coverage": self.coverage.value,
            "severity_rank": self.severity_rank,
            "action_tier": self.action_tier.value,
            "label": self.label,
            "summary": self.summary,
            "guidance": self.guidance,
            "factors": [f.to_dict() for f in self.factors],
            "ladder": [step.to_dict() for step in self.ladder],
            "vetoes": [v.to_dict() for v in self.vetoes],
            "evidence": [e.to_dict() for e in self.evidence],
            "tie_break": self.tie_break,
            "event_id": self.event_id,
            "evaluation_id": self.evaluation_id,
        }


@runtime_checkable
class SignalEngine(Protocol):
    """Pure, deterministic buy/sell signal plugin interface."""

    manifest: EngineManifest

    def evaluate(self, ctx: SignalContext) -> tuple[SignalEvaluation, ...]: ...
