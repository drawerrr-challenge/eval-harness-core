"""Load outcome plug-ins by name."""

from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path
from typing import TypeVar

from drawerrr_eval.outcomes.base import Outcome, SessionOutcome

_T = TypeVar("_T", Outcome, SessionOutcome)


def _load_entry_point_as(name: str, expected_type: type[_T]) -> type[_T] | None:
    try:
        from importlib.metadata import entry_points
    except ImportError:
        return None

    eps = entry_points()
    group = "drawerrr_eval.outcomes"
    if hasattr(eps, "select"):
        selected = eps.select(group=group, name=name)
    else:
        selected = [ep for ep in eps.get(group, []) if ep.name == name]  # type: ignore[attr-defined]

    for ep in selected:
        loaded = ep.load()
        if isinstance(loaded, type) and issubclass(loaded, expected_type):
            return loaded
        if isinstance(loaded, expected_type):
            return type(loaded)
        if callable(loaded):
            inst = loaded()
            if isinstance(inst, expected_type):
                return type(inst)
        raise TypeError(
            f"Entry point {ep.name!r} is not a valid {expected_type.__name__}"
        )

    return None


def _load_entry_point(name: str) -> type[Outcome] | None:
    return _load_entry_point_as(name, Outcome)


def _load_from_module_as(path: Path, name: str, expected_type: type[_T]) -> type[_T]:
    spec = importlib.util.spec_from_file_location(f"drawerrr_outcome_{name}", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load outcome module from {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)

    candidates = (
        ("SESSION_OUTCOME", "OUTCOME", "get_outcome", "SessionOutcome", "Outcome")
        if expected_type is SessionOutcome
        else ("OUTCOME", "get_outcome", "Outcome")
    )
    for attr in candidates:
        if not hasattr(mod, attr):
            continue
        obj = getattr(mod, attr)
        if isinstance(obj, type) and issubclass(obj, expected_type):
            return obj
        if isinstance(obj, expected_type):
            return type(obj)
        if callable(obj) and attr not in ("Outcome", "SessionOutcome"):
            instance = obj()
            if isinstance(instance, expected_type):
                return type(instance)

    raise AttributeError(
        f"Outcome module {path} must expose OUTCOME, get_outcome(), or a "
        f"{expected_type.__name__} subclass"
    )


def _load_from_module(path: Path, name: str) -> type[Outcome]:
    return _load_from_module_as(path, name, Outcome)


def load_outcome(name: str, *, module_path: Path | None = None) -> Outcome:
    if module_path is not None:
        cls = _load_from_module_as(module_path, name, Outcome)
        inst = cls()
        if inst.name != name:
            raise ValueError(
                f"Outcome module declares name {inst.name!r}, expected {name!r}"
            )
        return inst

    cls = _load_entry_point_as(name, Outcome)
    if cls is None:
        try:
            mod = importlib.import_module(f"drawerrr_eval.outcomes.{name}")
        except ModuleNotFoundError as e:
            raise LookupError(
                f"Unknown outcome {name!r}. Install a package that registers "
                f"entry point group 'drawerrr_eval.outcomes' or pass --outcome-module."
            ) from e
        for attr in ("OUTCOME", "get_outcome"):
            if hasattr(mod, attr):
                obj = getattr(mod, attr)
                return obj() if callable(obj) else obj
        raise LookupError(f"Module drawerrr_eval.outcomes.{name} has no OUTCOME")

    return cls()


def load_session_outcome(
    name: str, *, module_path: Path | None = None
) -> SessionOutcome:
    if module_path is not None:
        cls = _load_from_module_as(module_path, name, SessionOutcome)
        inst = cls()
        if inst.name != name:
            raise ValueError(
                f"Session outcome module declares name {inst.name!r}, expected {name!r}"
            )
        return inst

    cls = _load_entry_point_as(name, SessionOutcome)
    if cls is None:
        try:
            mod = importlib.import_module(f"drawerrr_eval.outcomes.{name}")
        except ModuleNotFoundError as e:
            raise LookupError(
                f"Unknown session outcome {name!r}. Use 'session', install a package "
                f"that registers a SessionOutcome in 'drawerrr_eval.outcomes', or pass "
                f"--outcome-module."
            ) from e
        for attr in ("SESSION_OUTCOME", "OUTCOME", "get_outcome"):
            if hasattr(mod, attr):
                obj = getattr(mod, attr)
                inst = obj() if callable(obj) else obj
                if isinstance(inst, SessionOutcome):
                    return inst
        raise LookupError(
            f"Module drawerrr_eval.outcomes.{name} has no SessionOutcome"
        )

    return cls()
