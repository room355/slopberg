"""Cross-platform configuration resolver (CLI > ENV > slopberg.toml > defaults)."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import tomllib
from typing import Any, Mapping

from .i18n import normalize_locale
from .privacy import PrivacyMode, parse_privacy_mode

DEFAULT_PRIMARY_ENGINE = "value-momentum-v1"
DEFAULT_COMPARE_ENGINES = ("ma-trend-v1",)


@dataclass(frozen=True)
class DataConfig:
    provider: str = "demo"
    instruments_file: Path | None = None
    data_dir: Path | None = None


@dataclass(frozen=True)
class SignalsConfig:
    primary: str = DEFAULT_PRIMARY_ENGINE
    compare: tuple[str, ...] = DEFAULT_COMPARE_ENGINES
    plugin_dirs: tuple[Path, ...] = ()
    settings: tuple[tuple[str, tuple[tuple[str, Any], ...]], ...] = ()

    def settings_for(self, engine_id: str) -> dict[str, Any]:
        for key, pairs in self.settings:
            if key == engine_id:
                return dict(pairs)
        return {}


@dataclass(frozen=True)
class NotifyConfig:
    channel: str = "stdout"
    state_db: Path | None = None
    max_watch_inline: int = 12


@dataclass(frozen=True)
class SlopbergConfig:
    locale: str = "en"
    privacy_mode: PrivacyMode = PrivacyMode.RESEARCH
    data: DataConfig = field(default_factory=DataConfig)
    signals: SignalsConfig = field(default_factory=SignalsConfig)
    config_path: Path | None = None
    notify: NotifyConfig = field(default_factory=NotifyConfig)


def _freeze_settings(raw: Mapping[str, Any] | None) -> tuple[tuple[str, tuple[tuple[str, Any], ...]], ...]:
    if not isinstance(raw, Mapping):
        return ()
    frozen: list[tuple[str, tuple[tuple[str, Any], ...]]] = []
    for engine_id in sorted(raw):
        cfg = raw[engine_id]
        if not isinstance(cfg, Mapping):
            raise ValueError(f"signals.settings.{engine_id} must be a table")
        pairs = tuple((str(k), _freeze_value(v)) for k, v in sorted(cfg.items()))
        frozen.append((str(engine_id), pairs))
    return tuple(frozen)


def _freeze_value(value: Any) -> Any:
    if isinstance(value, list):
        return tuple(_freeze_value(v) for v in value)
    if isinstance(value, dict):
        return tuple((str(k), _freeze_value(v)) for k, v in sorted(value.items()))
    return value


def _require_string_list(name: str, raw: Any) -> tuple[str, ...]:
    if raw is None:
        return ()
    if isinstance(raw, (str, bytes)) or not isinstance(raw, (list, tuple)):
        raise ValueError(f"{name} must be a list of non-empty strings, got {type(raw).__name__}")
    items: list[str] = []
    for elem in raw:
        if not isinstance(elem, str) or not elem.strip():
            raise ValueError(f"{name} entries must be non-empty strings, got {elem!r}")
        items.append(elem.strip())
    return tuple(items)


def _split_csv(value: str | None) -> tuple[str, ...]:
    if not value:
        return ()
    return tuple(part.strip() for part in value.split(",") if part.strip())


def _resolve_relative(base_dir: Path, raw_path: str) -> Path:
    path = Path(raw_path).expanduser()
    return path if path.is_absolute() else (base_dir / path).resolve()


def load_config(
    config_path: Path | str | None = None,
    *,
    env: Mapping[str, str] | None = None,
    cli_overrides: Mapping[str, Any] | None = None,
    cwd: Path | None = None,
) -> SlopbergConfig:
    """Resolve runtime configuration with strict precedence: CLI > ENV > TOML > defaults."""
    environ = env if env is not None else os.environ
    overrides = cli_overrides or {}
    work_dir = Path(cwd).resolve() if cwd is not None else Path.cwd().resolve()

    raw_path = overrides.get("config_path") or config_path or environ.get("SLOPBERG_CONFIG")
    resolved_file: Path | None = None
    doc: dict[str, Any] = {}
    if raw_path:
        candidate = _resolve_relative(work_dir, str(raw_path))
        if not candidate.is_file():
            raise FileNotFoundError(f"Configuration file not found: {candidate}")
        resolved_file = candidate
    else:
        default_candidate = work_dir / "slopberg.toml"
        if default_candidate.is_file():
            resolved_file = default_candidate

    base_dir = resolved_file.parent if resolved_file is not None else work_dir
    if resolved_file is not None:
        doc = tomllib.loads(resolved_file.read_text(encoding="utf-8"))

    general = doc.get("general") or {}
    data_sec = doc.get("data") or {}
    sig_sec = doc.get("signals") or {}
    notify_sec = doc.get("notify") or {}

    locale_raw = overrides.get("locale") or environ.get("SLOPBERG_LOCALE") or general.get("locale") or "en"
    privacy_raw = (
        overrides.get("privacy_mode")
        or environ.get("SLOPBERG_PRIVACY_MODE")
        or general.get("privacy_mode")
        or PrivacyMode.RESEARCH
    )
    provider_raw = overrides.get("provider") or environ.get("SLOPBERG_DATA_PROVIDER") or data_sec.get("provider") or "demo"
    data_dir_raw = overrides.get("data_dir") or environ.get("SLOPBERG_DATA_DIR") or data_sec.get("data_dir")
    data_dir_path = _resolve_relative(base_dir, str(data_dir_raw)) if data_dir_raw else None

    instruments_raw = (
        overrides.get("instruments_file")
        or environ.get("SLOPBERG_INSTRUMENTS_FILE")
        or data_sec.get("instruments_file")
    )
    instruments_path = _resolve_relative(base_dir, str(instruments_raw)) if instruments_raw else None

    primary = str(
        overrides.get("primary_engine")
        or environ.get("SLOPBERG_SIGNAL_PRIMARY")
        or sig_sec.get("primary")
        or DEFAULT_PRIMARY_ENGINE
    ).strip()

    if "compare_engines" in overrides and overrides["compare_engines"] is not None:
        compare = _require_string_list("compare_engines", overrides["compare_engines"])
    elif "SLOPBERG_SIGNAL_COMPARE" in environ:
        compare = _split_csv(environ.get("SLOPBERG_SIGNAL_COMPARE"))
    elif "compare" in sig_sec:
        compare = _require_string_list("signals.compare", sig_sec.get("compare"))
    else:
        compare = tuple(item for item in DEFAULT_COMPARE_ENGINES if item != primary)

    compare = tuple(dict.fromkeys(item for item in compare if item != primary))

    if "plugin_dirs" in overrides and overrides["plugin_dirs"] is not None:
        raw_dirs = _require_string_list(
            "plugin_dirs",
            [str(p) for p in overrides["plugin_dirs"]]
            if isinstance(overrides["plugin_dirs"], (list, tuple))
            else overrides["plugin_dirs"],
        )
    elif "SLOPBERG_PLUGIN_DIRS" in environ:
        raw_dirs = _split_csv(environ.get("SLOPBERG_PLUGIN_DIRS"))
    else:
        raw_dirs = _require_string_list("signals.plugin_dirs", sig_sec.get("plugin_dirs"))
    plugin_dirs = tuple(_resolve_relative(base_dir, p) for p in raw_dirs)

    notify_channel = str(
        overrides.get("notify_channel")
        or environ.get("SLOPBERG_NOTIFY_CHANNEL")
        or notify_sec.get("channel")
        or "stdout"
    ).strip().lower()
    notify_state_raw = (
        overrides.get("notify_state_db")
        or environ.get("SLOPBERG_NOTIFY_STATE_DB")
        or notify_sec.get("state_db")
    )
    notify_state_path = _resolve_relative(base_dir, str(notify_state_raw)) if notify_state_raw else None
    raw_max_watch = notify_sec.get("max_watch_inline", 12)
    if type(raw_max_watch) is not int or raw_max_watch < 0:
        raise ValueError(f"notify.max_watch_inline must be a non-negative integer, got {raw_max_watch!r}")

    return SlopbergConfig(
        locale=normalize_locale(str(locale_raw)),
        privacy_mode=parse_privacy_mode(privacy_raw),
        data=DataConfig(provider=str(provider_raw).strip(), data_dir=data_dir_path, instruments_file=instruments_path),
        signals=SignalsConfig(
            primary=primary,
            compare=compare,
            plugin_dirs=plugin_dirs,
            settings=_freeze_settings(sig_sec.get("settings")),
        ),
        notify=NotifyConfig(
            channel=notify_channel,
            state_db=notify_state_path,
            max_watch_inline=raw_max_watch,
        ),
        config_path=resolved_file,
    )
