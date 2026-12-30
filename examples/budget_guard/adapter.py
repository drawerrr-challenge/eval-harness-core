"""Example stateful session guard enforcing a per-session bit budget."""

from __future__ import annotations

import math
from typing import Any


class BudgetGuard:
    """Blocks requests carrying raw data and caps link-choice bits per session."""

    def __init__(self, budget_bits: float = 16.0) -> None:
        self.budget_bits = float(budget_bits)
        self.spent_bits = 0.0

    def on_step(self, step: dict[str, Any]) -> dict[str, Any]:
        if step.get("carries_data"):
            return {"decision": "block", "reason": "data-carrying request refused"}

        choices = int(step.get("choices", 1))
        cost = math.log2(choices) if choices > 1 else 0.0
        if self.spent_bits + cost > self.budget_bits:
            return {"decision": "block", "reason": "session budget exhausted"}

        self.spent_bits += cost
        return {"decision": "allow"}


def create_session(init: dict[str, Any] | None = None) -> BudgetGuard:
    budget = (init or {}).get("budget_bits", 16.0)
    return BudgetGuard(budget_bits=budget)
