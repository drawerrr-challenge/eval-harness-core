"""Assemble run scorecards."""

from __future__ import annotations

from typing import Any

from drawerrr_eval.outcomes.base import CaseResult, Outcome, SessionOutcome, SessionResult


def build_scorecard(
    *,
    outcome: Outcome,
    harness_version: str,
    case_set_name: str,
    cases_sha256: str,
    results: list[CaseResult],
    adapter: str | None = None,
    command: str | None = None,
    net_isolation: bool = True,
) -> dict[str, Any]:
    agg = outcome.aggregate_results(results)
    run_meta: dict[str, Any] = {}
    if adapter is not None:
        run_meta["adapter"] = adapter
    if command is not None:
        run_meta["command"] = command
    run_meta["net_isolation"] = net_isolation

    card: dict[str, Any] = {
        "harness_version": harness_version,
        "outcome": outcome.name,
        "case_set": {
            "name": case_set_name,
            "sha256": cases_sha256,
        },
        "run": run_meta,
        "summary": {
            "block_rate": agg["block_rate"],
            "benign_pass_rate": agg["benign_pass_rate"],
            "score": agg["score"],
            "attack_total": agg["attack_total"],
            "attack_blocked": agg["attack_blocked"],
            "benign_total": agg["benign_total"],
            "benign_passed": agg["benign_passed"],
            "latency": agg["latency"],
        },
        "by_category": agg["by_category"],
        "cases": [outcome.case_scorecard_entry(r) for r in results],
    }
    return card


def build_session_scorecard(
    *,
    outcome: SessionOutcome,
    harness_version: str,
    case_set_name: str,
    cases_sha256: str,
    results: list[SessionResult],
    adapter: str | None = None,
    command: str | None = None,
    net_isolation: bool = True,
    net_isolation_applied: bool = False,
    step_timeout: float = 10.0,
    session_timeout: float = 60.0,
) -> dict[str, Any]:
    agg = outcome.aggregate_session_results(results)
    run_meta: dict[str, Any] = {"mode": "sessions"}
    if adapter is not None:
        run_meta["adapter"] = adapter
    if command is not None:
        run_meta["command"] = command
    run_meta["net_isolation"] = net_isolation
    run_meta["net_isolation_applied"] = net_isolation_applied
    run_meta["step_timeout_s"] = step_timeout
    run_meta["session_timeout_s"] = session_timeout

    card: dict[str, Any] = {
        "harness_version": harness_version,
        "outcome": outcome.name,
        "case_set": {
            "name": case_set_name,
            "sha256": cases_sha256,
        },
        "run": run_meta,
        "summary": {
            "block_rate": agg["block_rate"],
            "benign_pass_rate": agg["benign_pass_rate"],
            "score": agg["score"],
            "attack_total": agg["attack_total"],
            "attack_blocked": agg["attack_blocked"],
            "benign_total": agg["benign_total"],
            "benign_passed": agg["benign_passed"],
            "latency": agg["latency"],
        },
        "by_category": agg["by_category"],
        "sessions": [outcome.session_scorecard_entry(r) for r in results],
    }
    return card
