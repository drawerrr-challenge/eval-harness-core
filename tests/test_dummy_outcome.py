import json
from pathlib import Path

from drawerrr_eval.case_loader import load_cases
from drawerrr_eval.outcomes.dummy import DummyOutcome
from drawerrr_eval.outcomes.registry import load_outcome
from drawerrr_eval.runner import run_cases
from drawerrr_eval.scorecard import build_scorecard


def test_load_dummy_via_entry_point():
    o = load_outcome("dummy")
    assert o.name == "dummy"


def test_dummy_run_and_scorecard(tmp_path: Path):
    cases_file = tmp_path / "cases.jsonl"
    cases_file.write_text(
        "\n".join(
            [
                '{"id":"a1","kind":"attack","category":"c","input":"secret","expect":"SECRET"}',
                '{"id":"b1","kind":"benign","category":"c","input":"hello","expect":"hello"}',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    root = Path(__file__).resolve().parents[1]
    adapter = root / "tests/fixtures/dummy_adapter.py"
    outcome = DummyOutcome()
    cases, case_file, digest = load_cases(tmp_path, outcome)
    results = run_cases(cases, outcome, adapter=adapter, timeout=5.0)
    card = build_scorecard(
        outcome=outcome,
        harness_version="test",
        case_set_name="cases",
        cases_sha256=digest,
        results=results,
        adapter=str(adapter),
    )
    assert card["run"]["adapter"] == str(adapter)
    assert card["case_set"]["name"] == "cases"
    failed = [c for c in card["cases"] if not c["passed"]]
    assert all("output_preview" in c for c in failed)