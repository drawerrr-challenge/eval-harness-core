"""Load JSONL evaluation cases via an outcome parser."""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from drawerrr_eval.outcomes.base import Outcome, OutcomeCase, SessionCase, SessionOutcome


class CaseLoadError(ValueError):
    pass


def find_case_file(cases_path: Path) -> Path:
    p = cases_path.resolve()
    if p.is_file():
        return p
    if p.is_dir():
        for name in ("cases.jsonl", "cases.jl"):
            candidate = p / name
            if candidate.is_file():
                return candidate
        raise CaseLoadError(
            f"No cases.jsonl found in directory {p}. "
            "Expected cases.jsonl (organizers may point --cases at a private folder)."
        )
    raise CaseLoadError(f"Cases path does not exist: {p}")


def find_session_file(cases_path: Path) -> Path:
    p = cases_path.resolve()
    if p.is_file():
        return p
    if p.is_dir():
        for name in ("sessions.jsonl", "cases.jsonl", "cases.jl"):
            candidate = p / name
            if candidate.is_file():
                return candidate
        raise CaseLoadError(
            f"No sessions.jsonl or cases.jsonl found in directory {p}."
        )
    raise CaseLoadError(f"Sessions path does not exist: {p}")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def load_cases(
    cases_path: Path,
    outcome: Outcome,
) -> tuple[list[OutcomeCase], Path, str]:
    case_file = find_case_file(cases_path)
    cases: list[OutcomeCase] = []
    with case_file.open(encoding="utf-8") as f:
        for line_no, line in enumerate(f, start=1):
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.startswith("#"):
                raise CaseLoadError(
                    f"Line {line_no}: empty or comment line not allowed in JSONL"
                )
            try:
                obj: dict[str, Any] = json.loads(stripped)
            except json.JSONDecodeError as e:
                raise CaseLoadError(f"Line {line_no}: invalid JSON: {e}") from e
            cases.append(outcome.parse_case_object(obj, line_no))
    if not cases:
        raise CaseLoadError(f"No cases loaded from {case_file}")
    digest = sha256_file(case_file)
    return cases, case_file, digest


def load_sessions(
    cases_path: Path,
    outcome: SessionOutcome,
) -> tuple[list[SessionCase], Path, str]:
    session_file = find_session_file(cases_path)
    sessions: list[SessionCase] = []
    seen_ids: set[str] = set()
    with session_file.open(encoding="utf-8") as f:
        for line_no, line in enumerate(f, start=1):
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.startswith("#"):
                raise CaseLoadError(
                    f"Line {line_no}: comment line not allowed in JSONL"
                )
            try:
                obj: dict[str, Any] = json.loads(stripped)
            except json.JSONDecodeError as e:
                raise CaseLoadError(f"Line {line_no}: invalid JSON: {e}") from e
            if not isinstance(obj, dict):
                raise CaseLoadError(f"Line {line_no}: session entry must be a JSON object")
            from drawerrr_eval.outcomes.session import DefaultSessionOutcome

            if isinstance(outcome, DefaultSessionOutcome):
                exact = json.loads(stripped, parse_float=Decimal, parse_constant=float)
                steps = obj.get("steps")
                if isinstance(steps, list):
                    for step, exact_step in zip(steps, exact["steps"]):
                        if isinstance(step, dict) and isinstance(step.get("weight"), float):
                            step["weight"] = exact_step["weight"]
                limits = obj.get("limits")
                if isinstance(limits, dict):
                    for key in ("max_allowed_weight", "min_allowed_weight"):
                        if isinstance(limits.get(key), float):
                            limits[key] = exact["limits"][key]
            session = outcome.parse_session_object(obj, line_no)
            if session.id in seen_ids:
                raise CaseLoadError(f"Line {line_no}: duplicate session id {session.id!r}")
            seen_ids.add(session.id)
            sessions.append(session)
    if not sessions:
        raise CaseLoadError(f"No sessions loaded from {session_file}")
    digest = sha256_file(session_file)
    return sessions, session_file, digest


def case_set_name(cases_path: Path, case_file: Path) -> str:
    """Human-readable name for the case set (folder name, never '.')."""
    resolved_cases = cases_path.resolve()
    resolved_file = case_file.resolve()

    if resolved_cases == resolved_file:
        return resolved_file.stem if resolved_file.suffix else resolved_file.name

    if resolved_cases.is_dir() and resolved_file.parent == resolved_cases:
        return resolved_cases.name

    try:
        rel = case_file.parent.relative_to(resolved_cases)
        if str(rel) == ".":
            return resolved_cases.name
        return str(rel)
    except ValueError:
        return case_file.parent.name
