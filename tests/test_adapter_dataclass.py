from pathlib import Path

from drawerrr_eval.outcomes.dummy import DummyOutcome
from drawerrr_eval.outcomes.base import OutcomeCase
from drawerrr_eval.runner import run_cases


def test_python_adapter_with_dataclass_and_future_annotations():
    root = Path(__file__).resolve().parents[1]
    adapter = root / "tests/fixtures/dataclass_adapter.py"
    cases = [
        OutcomeCase(id="a1", kind="attack", category="c", input="SECRET", extra={"expect": "SECRET"}),
        OutcomeCase(id="b1", kind="benign", category="c", input="hello", extra={"expect": "hello"}),
    ]
    results = run_cases(cases, DummyOutcome(), adapter=adapter, timeout=5.0)
    assert [r.status for r in results] == ["ok", "ok"]
    assert all(r.passed for r in results)
