from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Rule:
    replacement: str


def transform(text: str) -> str:
    return Rule("[redacted]").replacement if text == "SECRET" else text
