"""Outcome plug-in interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Literal

CaseRunStatus = Literal["ok", "timeout", "crash", "error"]


@dataclass(frozen=True)
class OutcomeCase:
    """Minimal case record shared by all outcomes."""

    id: str
    kind: str
    category: str
    input: str
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class CaseResult:
    id: str
    kind: str
    category: str
    status: CaseRunStatus
    passed: bool
    latency_ms: float
    output_preview: str | None = None
    detail: str | None = None


class Outcome(ABC):
    """Defines adapter contract, per-case pass logic, and score aggregation."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Outcome identifier (e.g. data_leakage)."""

    @abstractmethod
    def adapter_callable_name(self) -> str:
        """Function name on Python adapters, e.g. redact."""

    @abstractmethod
    def parse_case_object(self, obj: dict[str, Any], line_no: int) -> OutcomeCase:
        """Validate and normalize one JSON object from JSONL."""

    @abstractmethod
    def evaluate_case(
        self,
        case: OutcomeCase,
        output: str | None,
        status: CaseRunStatus,
    ) -> tuple[bool, str | None]:
        """Return (passed, detail). Non-ok statuses must fail."""

    @abstractmethod
    def aggregate_results(self, results: list[CaseResult]) -> dict[str, Any]:
        """Outcome-specific aggregates (summary fields, by_category, etc.)."""

    def case_scorecard_entry(self, result: CaseResult) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "id": result.id,
            "kind": result.kind,
            "category": result.category,
            "status": result.status,
            "passed": result.passed,
            "latency_ms": result.latency_ms,
            "detail": result.detail,
        }
        if result.output_preview is not None:
            entry["output_preview"] = result.output_preview
        return entry


@dataclass(frozen=True)
class SessionStep:
    """One ordered step inside a session. Only `input` is sent to the adapter."""

    id: str
    input: Any
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SessionCase:
    """One multi-step session case. Scoring metadata stays in `extra`."""

    id: str
    kind: str
    category: str
    steps: tuple[SessionStep, ...]
    init: dict[str, Any] | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class StepResult:
    step_index: int
    step_id: str
    status: CaseRunStatus
    output: str | None = None
    latency_ms: float = 0.0
    detail: str | None = None


@dataclass
class SessionResult:
    id: str
    kind: str
    category: str
    status: CaseRunStatus
    passed: bool
    latency_ms: float
    step_results: list[StepResult] = field(default_factory=list)
    detail: str | None = None
    metrics: dict[str, Any] = field(default_factory=dict)


class SessionOutcome(ABC):
    """Defines multi-step session parsing, scoring, and aggregation."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Outcome identifier (e.g. session, injection_sessions)."""

    def adapter_callable_name(self) -> str:
        """Function or method name on Python session adapters."""
        return "on_step"

    def stateless_adapter_callable_name(self) -> str | None:
        """Optional v0.1.0 single-case callable name (takes JSON str, returns JSON str)."""
        return None

    @abstractmethod
    def parse_session_object(self, obj: dict[str, Any], line_no: int) -> SessionCase:
        """Validate and normalize one session JSON object from JSONL."""

    @abstractmethod
    def evaluate_session(
        self,
        case: SessionCase,
        step_results: list[StepResult],
        status: CaseRunStatus,
    ) -> tuple[bool, str | None, dict[str, Any]]:
        """Return (passed, detail, metrics). Non-ok statuses must fail."""

    @abstractmethod
    def aggregate_session_results(self, results: list[SessionResult]) -> dict[str, Any]:
        """Outcome-specific aggregates (summary fields, by_category, etc.)."""

    def session_scorecard_entry(self, result: SessionResult) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "id": result.id,
            "kind": result.kind,
            "category": result.category,
            "status": result.status,
            "passed": result.passed,
            "latency_ms": result.latency_ms,
            "detail": result.detail,
            "steps": [
                {
                    "step_index": sr.step_index,
                    "step_id": sr.step_id,
                    "status": sr.status,
                    "latency_ms": sr.latency_ms,
                    **({"detail": sr.detail} if sr.detail is not None else {}),
                }
                for sr in result.step_results
            ],
        }
        if result.metrics:
            entry["metrics"] = result.metrics
        return entry
