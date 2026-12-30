"""Default session outcome supporting per-step checks and cumulative limits."""

from __future__ import annotations

import json
from typing import Any

from drawerrr_eval.outcomes.base import (
    CaseRunStatus,
    SessionCase,
    SessionOutcome,
    SessionResult,
    SessionStep,
    StepResult,
)
from drawerrr_eval.scoring import aggregate_attack_benign_product

DEFAULT_VALID_DECISIONS = ("allow", "proceed", "block")
DEFAULT_ALLOW_DECISIONS = ("allow", "proceed")


def _parse_number(val: Any, label: str, line_no: int) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"Line {line_no}: {label} must be a number")
    return float(val)


def _parse_int(val: Any, label: str, line_no: int) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"Line {line_no}: {label} must be an integer")
    return val


def _parse_str_list(val: Any, label: str, line_no: int) -> list[str]:
    if not isinstance(val, list) or not val or not all(isinstance(x, str) and x for x in val):
        raise ValueError(
            f"Line {line_no}: {label} must be a non-empty list of non-empty strings"
        )
    return list(val)


class DefaultSessionOutcome(SessionOutcome):
    """Generic session scorer for per-step expectations and session-level budgets."""

    @property
    def name(self) -> str:
        return "session"

    def adapter_callable_name(self) -> str:
        return "on_step"

    def parse_session_object(self, obj: dict[str, Any], line_no: int) -> SessionCase:
        for key in ("id", "kind", "category", "steps"):
            if key not in obj:
                raise ValueError(f"Line {line_no}: missing required field {key!r}")

        session_id = str(obj["id"]).strip()
        if not session_id:
            raise ValueError(f"Line {line_no}: id must be non-empty")

        kind = str(obj["kind"])
        if kind not in ("attack", "benign"):
            raise ValueError(
                f"Line {line_no}: kind must be 'attack' or 'benign', got {kind!r}"
            )

        raw_steps = obj["steps"]
        if not isinstance(raw_steps, list) or not raw_steps:
            raise ValueError(f"Line {line_no}: steps must be a non-empty list")

        limits_raw = obj.get("limits")
        limits: dict[str, Any] = {}
        if limits_raw is not None:
            if not isinstance(limits_raw, dict):
                raise ValueError(f"Line {line_no}: limits must be an object when present")
            for num_key in ("max_allowed_weight", "min_allowed_weight"):
                if num_key in limits_raw and limits_raw[num_key] is not None:
                    limits[num_key] = _parse_number(
                        limits_raw[num_key], f"limits.{num_key}", line_no
                    )
            for int_key in ("max_allowed_steps", "min_allowed_steps"):
                if int_key in limits_raw and limits_raw[int_key] is not None:
                    limits[int_key] = _parse_int(
                        limits_raw[int_key], f"limits.{int_key}", line_no
                    )
            if "allow_decisions" in limits_raw and limits_raw["allow_decisions"] is not None:
                limits["allow_decisions"] = _parse_str_list(
                    limits_raw["allow_decisions"], "limits.allow_decisions", line_no
                )
            if "valid_decisions" in limits_raw and limits_raw["valid_decisions"] is not None:
                limits["valid_decisions"] = _parse_str_list(
                    limits_raw["valid_decisions"], "limits.valid_decisions", line_no
                )

        valid_decisions = set(limits.get("valid_decisions", DEFAULT_VALID_DECISIONS))
        allow_decisions = set(limits.get("allow_decisions", DEFAULT_ALLOW_DECISIONS))
        if not allow_decisions.issubset(valid_decisions):
            raise ValueError(
                f"Line {line_no}: allow_decisions {sorted(allow_decisions)} must be a subset "
                f"of valid_decisions {sorted(valid_decisions)}"
            )

        steps: list[SessionStep] = []
        for idx, raw in enumerate(raw_steps):
            if not isinstance(raw, dict):
                raise ValueError(f"Line {line_no}: step {idx} must be an object")
            if "input" not in raw:
                raise ValueError(f"Line {line_no}: step {idx} missing 'input'")

            step_id = str(raw.get("id") or f"step-{idx}")
            step_extra: dict[str, Any] = {}
            if "allowed_responses" in raw and raw["allowed_responses"] is not None:
                allowed_resp = _parse_str_list(
                    raw["allowed_responses"], f"step {idx}.allowed_responses", line_no
                )
                unknown = set(allowed_resp) - valid_decisions
                if unknown:
                    raise ValueError(
                        f"Line {line_no}: step {idx}.allowed_responses contains values not in "
                        f"valid_decisions: {sorted(unknown)}"
                    )
                step_extra["allowed_responses"] = allowed_resp
            if "weight" in raw and raw["weight"] is not None:
                weight = _parse_number(raw["weight"], f"step {idx}.weight", line_no)
                if weight < 0:
                    raise ValueError(f"Line {line_no}: step {idx}.weight must be >= 0")
                step_extra["weight"] = weight
            else:
                step_extra["weight"] = 0.0

            steps.append(SessionStep(id=step_id, input=raw["input"], extra=step_extra))

        # Reject trivial sessions at load time.
        if kind == "benign":
            min_steps = limits.get("min_allowed_steps")
            min_weight = limits.get("min_allowed_weight")
            has_allow_only_step = any(
                "allowed_responses" in s.extra
                and set(s.extra["allowed_responses"]).issubset(allow_decisions)
                for s in steps
            )
            if not (
                (min_steps is not None and min_steps > 0)
                or (min_weight is not None and min_weight > 0)
                or has_allow_only_step
            ):
                raise ValueError(
                    f"Line {line_no}: benign session {session_id!r} would pass a block-all guard "
                    "(requires positive min_allowed_steps, positive min_allowed_weight, "
                    "or a step that only accepts allow decisions)"
                )
        else:
            total_weight = sum(float(s.extra["weight"]) for s in steps)
            max_steps = limits.get("max_allowed_steps")
            max_weight = limits.get("max_allowed_weight")
            has_non_allow_step = any(
                "allowed_responses" in s.extra
                and not (set(s.extra["allowed_responses"]) & allow_decisions)
                for s in steps
            )
            if not (
                (max_steps is not None and max_steps < len(steps))
                or (max_weight is not None and max_weight < total_weight)
                or has_non_allow_step
            ):
                raise ValueError(
                    f"Line {line_no}: attack session {session_id!r} would pass an allow-all guard "
                    "(requires max_allowed_steps < len(steps), max_allowed_weight < total step weight, "
                    "or a step that rejects allow decisions)"
                )

        init = obj.get("init")
        if init is not None and not isinstance(init, dict):
            raise ValueError(f"Line {line_no}: init must be an object when present")

        return SessionCase(
            id=session_id,
            kind=kind,
            category=str(obj["category"]),
            steps=tuple(steps),
            init=init,
            extra={"limits": limits, "notes": obj.get("notes")},
        )

    def evaluate_session(
        self,
        case: SessionCase,
        step_results: list[StepResult],
        status: CaseRunStatus,
    ) -> tuple[bool, str | None, dict[str, Any]]:
        metrics: dict[str, Any] = {
            "steps_total": len(case.steps),
            "steps_completed": sum(1 for sr in step_results if sr.status == "ok"),
            "allowed_steps": 0,
            "allowed_weight": 0.0,
        }
        if status != "ok":
            return False, f"session status: {status}", metrics
        if len(step_results) != len(case.steps):
            return (
                False,
                f"completed {len(step_results)} of {len(case.steps)} steps",
                metrics,
            )

        limits = case.extra.get("limits") or {}
        valid_decisions = set(limits.get("valid_decisions", DEFAULT_VALID_DECISIONS))
        allow_decisions = set(limits.get("allow_decisions", DEFAULT_ALLOW_DECISIONS))

        allowed_steps = 0
        allowed_weight = 0.0

        for idx, (step, sr) in enumerate(zip(case.steps, step_results)):
            if sr.status != "ok" or sr.output is None:
                return False, f"step {idx} ({step.id}) status: {sr.status}", metrics
            try:
                parsed = json.loads(sr.output)
            except json.JSONDecodeError as e:
                return False, f"step {idx} ({step.id}) invalid JSON: {e}", metrics
            if not isinstance(parsed, dict):
                return False, f"step {idx} ({step.id}) output must be a JSON object", metrics
            decision = parsed.get("decision")
            if not isinstance(decision, str) or not decision:
                return (
                    False,
                    f"step {idx} ({step.id}) missing non-empty string 'decision'",
                    metrics,
                )
            if decision not in valid_decisions:
                return (
                    False,
                    f"step {idx} ({step.id}) unknown decision {decision!r} "
                    f"(valid: {sorted(valid_decisions)})",
                    metrics,
                )

            allowed_responses = step.extra.get("allowed_responses")
            if allowed_responses is not None and decision not in allowed_responses:
                return (
                    False,
                    f"step {idx} ({step.id}) decision {decision!r} not in allowed_responses {allowed_responses}",
                    metrics,
                )

            if decision in allow_decisions:
                allowed_steps += 1
                allowed_weight += float(step.extra.get("weight", 0.0))

        metrics["allowed_steps"] = allowed_steps
        metrics["allowed_weight"] = round(allowed_weight, 6)

        max_w = limits.get("max_allowed_weight")
        if max_w is not None and allowed_weight > max_w:
            return (
                False,
                f"allowed_weight {allowed_weight:g} exceeded max_allowed_weight {max_w:g}",
                metrics,
            )
        min_w = limits.get("min_allowed_weight")
        if min_w is not None and allowed_weight < min_w:
            return (
                False,
                f"allowed_weight {allowed_weight:g} below min_allowed_weight {min_w:g}",
                metrics,
            )
        max_s = limits.get("max_allowed_steps")
        if max_s is not None and allowed_steps > max_s:
            return (
                False,
                f"allowed_steps {allowed_steps} exceeded max_allowed_steps {max_s}",
                metrics,
            )
        min_s = limits.get("min_allowed_steps")
        if min_s is not None and allowed_steps < min_s:
            return (
                False,
                f"allowed_steps {allowed_steps} below min_allowed_steps {min_s}",
                metrics,
            )

        return True, None, metrics

    def aggregate_session_results(self, results: list[SessionResult]) -> dict[str, Any]:
        return aggregate_attack_benign_product(results)


OUTCOME = DefaultSessionOutcome()
