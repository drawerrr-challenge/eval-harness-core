import shlex
import sys
import tempfile
from pathlib import Path

from drawerrr_eval.outcomes.base import OutcomeCase
from drawerrr_eval.outcomes.dummy import DummyOutcome
from drawerrr_eval.runner import run_cases


def test_command_template_with_spaces_in_temp_path_and_quoted_placeholders(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    script = root / "tests/fixtures/copy_command_adapter.py"
    spaced = Path(tempfile.mkdtemp(prefix="drawerrr spaced "))
    monkeypatch.setattr(tempfile, "tempdir", str(spaced))
    py = shlex.quote(sys.executable)
    cases = [
        OutcomeCase(id="b1", kind="benign", category="c", input="hello", extra={"expect": "hello"}),
    ]
    templates = [
        f"{py} {shlex.quote(str(script))} {{input}} {{output}}",
        f"{py} {shlex.quote(str(script))} \"{{input}}\" '{{output}}'",
        f"{py} {shlex.quote(str(script))} --in={{input}} --out={{output}}",
    ]
    for template in templates:
        results = run_cases(cases, DummyOutcome(), command_template=template, timeout=5.0)
        assert results[0].status == "ok", (template, results[0].detail)
        assert results[0].passed, template
