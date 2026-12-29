"""Deterministic signal plugin discovery via entry points and trusted local directories."""

from __future__ import annotations

from dataclasses import dataclass
from importlib import metadata, util as importlib_util
from pathlib import Path
import sys
from typing import Iterable

from .contracts import EngineManifest, SignalEngine

ENTRY_POINT_GROUP = "slopberg.signal_engines"


@dataclass(frozen=True)
class RegisteredEngine:
    engine: SignalEngine
    source: str
    location: str

    @property
    def manifest(self) -> EngineManifest:
        return self.engine.manifest


@dataclass(frozen=True)
class PluginLoadError:
    source: str
    location: str
    error: str


def _instantiate(candidate: object) -> tuple[SignalEngine, ...]:
    if isinstance(candidate, (list, tuple)):
        engines: list[SignalEngine] = []
        for item in candidate:
            engines.extend(_instantiate(item))
        return tuple(engines)
    if callable(candidate) and not isinstance(candidate, SignalEngine):
        created = candidate()
        return _instantiate(created)
    if not isinstance(candidate, SignalEngine):
        raise TypeError(f"Plugin object {candidate!r} does not implement SignalEngine")
    if not isinstance(candidate.manifest, EngineManifest):
        raise TypeError(f"Plugin {candidate!r} must expose an EngineManifest")
    return (candidate,)


class EngineRegistry:
    """Registry validating unique IDs, contract versions, and deterministic plugin ordering."""

    def __init__(self) -> None:
        self._entries: dict[str, RegisteredEngine] = {}
        self._load_errors: list[PluginLoadError] = []

    def register(self, engine: SignalEngine, *, source: str = "manual", location: str = "") -> RegisteredEngine:
        if not isinstance(engine, SignalEngine):
            raise TypeError(f"{engine!r} does not implement SignalEngine")
        manifest = engine.manifest
        if not isinstance(manifest, EngineManifest):
            raise TypeError("SignalEngine.manifest must be an EngineManifest instance")
        if manifest.engine_id in self._entries:
            raise ValueError(f"Duplicate signal engine_id: {manifest.engine_id!r}")
        entry = RegisteredEngine(engine=engine, source=source, location=location)
        self._entries[manifest.engine_id] = entry
        return entry

    def get(self, engine_id: str) -> SignalEngine:
        if engine_id not in self._entries:
            available = ", ".join(sorted(self._entries)) or "<none>"
            raise KeyError(f"Unknown signal engine {engine_id!r}; available: {available}")
        return self._entries[engine_id].engine

    def get_entry(self, engine_id: str) -> RegisteredEngine:
        if engine_id not in self._entries:
            available = ", ".join(sorted(self._entries)) or "<none>"
            raise KeyError(f"Unknown signal engine {engine_id!r}; available: {available}")
        return self._entries[engine_id]

    def all_entries(self) -> tuple[RegisteredEngine, ...]:
        return tuple(self._entries[key] for key in sorted(self._entries))

    def all(self) -> tuple[SignalEngine, ...]:
        return tuple(entry.engine for entry in self.all_entries())

    def ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._entries))

    @property
    def load_errors(self) -> tuple[PluginLoadError, ...]:
        return tuple(self._load_errors)

    def load_entry_points(
        self,
        *,
        group: str = ENTRY_POINT_GROUP,
        include_builtins: bool = True,
        strict: bool = False,
    ) -> None:
        eps = sorted(metadata.entry_points(group=group), key=lambda ep: (ep.name, ep.value))
        for ep in eps:
            if not include_builtins and ep.value.startswith("slopberg.signals.builtins."):
                continue
            try:
                loaded = ep.load()
                for engine in _instantiate(loaded):
                    if not include_builtins and type(engine).__module__.startswith("slopberg.signals.builtins."):
                        continue
                    if engine.manifest.engine_id in self._entries:
                        raise ValueError(f"Duplicate signal engine_id: {engine.manifest.engine_id!r}")
                    self.register(engine, source="entry_point", location=f"{ep.name}={ep.value}")
            except Exception as exc:
                if strict:
                    raise
                self._load_errors.append(PluginLoadError("entry_point", f"{ep.name}={ep.value}", str(exc)))

    def load_builtins(self) -> None:
        from .builtins import builtin_engines

        for engine in builtin_engines():
            if engine.manifest.engine_id not in self._entries:
                self.register(engine, source="builtin", location=type(engine).__module__)

    def load_directory(self, directory: Path | str, *, strict: bool = False) -> None:
        folder = Path(directory).expanduser().resolve()
        if not folder.is_dir():
            err = f"Plugin directory does not exist: {folder}"
            if strict:
                raise FileNotFoundError(err)
            self._load_errors.append(PluginLoadError("plugin_dir", str(folder), err))
            return
        for path in sorted(folder.glob("*.py")):
            if path.name.startswith("_"):
                continue
            try:
                mod_name = f"slopberg_plugin_{path.stem}_{abs(hash(str(path)))}"
                spec = importlib_util.spec_from_file_location(mod_name, path)
                if spec is None or spec.loader is None:
                    raise ImportError(f"Cannot load Python module from {path}")
                module = importlib_util.module_from_spec(spec)
                # Register before exec so @dataclass + postponed annotations resolve cls.__module__.
                sys.modules[mod_name] = module
                try:
                    spec.loader.exec_module(module)
                except Exception:
                    sys.modules.pop(mod_name, None)
                    raise
                if hasattr(module, "create_engine"):
                    candidate = getattr(module, "create_engine")
                elif hasattr(module, "ENGINES"):
                    candidate = getattr(module, "ENGINES")
                elif hasattr(module, "ENGINE"):
                    candidate = getattr(module, "ENGINE")
                else:
                    raise AttributeError(
                        f"Plugin file {path.name} must export create_engine(), ENGINE, or ENGINES"
                    )
                for engine in _instantiate(candidate):
                    self.register(engine, source="plugin_dir", location=str(path))
            except Exception as exc:
                if strict:
                    raise
                self._load_errors.append(PluginLoadError("plugin_dir", str(path), str(exc)))

    @classmethod
    def discover(
        cls,
        *,
        include_entry_points: bool = True,
        include_builtins: bool = True,
        plugin_dirs: Iterable[Path | str] = (),
        strict: bool = False,
    ) -> EngineRegistry:
        registry = cls()
        if include_entry_points:
            registry.load_entry_points(include_builtins=include_builtins, strict=strict)
        if include_builtins:
            registry.load_builtins()
        for folder in plugin_dirs:
            registry.load_directory(folder, strict=strict)
        return registry
