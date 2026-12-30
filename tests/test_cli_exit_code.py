import json
from pathlib import Path

from drawerrr_eval.cli import main


def _write_cases(tmp_path: Path) -> Path:
    cases = tmp_path / "cases.jsonl"
    cases.write_text(
        '{"id":"a1","kind":"attack","category":"c","input":"SECRET","expect":"SECRET"}\n'
        '{"id":"b1","kind":"benign","category":"c","input":"hello","expect":"hello"}\n',
        encoding="utf-8",
    )
    return cases


def _run(
    tmp_path: Path,
    adapter: Path | None = None,
    command: str | None = None,
    extra: list[str] | None = None,
) -> tuple[int, dict]:
    out = tmp_path / "scorecard.json"
    mode = ["--adapter", str(adapter)] if adapter is not None else ["--command", command]
    code = main([
        "run", "--outcome", "dummy", *mode,
        "--cases", str(_write_cases(tmp_path)), "--out", str(out),
        *(extra or []),
    ])
    return code, json.loads(out.read_text(encoding="utf-8"))


def test_cli_exit_code_crash_error_timeout_and_failed_assertion(tmp_path: Path):
    crash = tmp_path / "crash_adapter.py"
    crash.write_text("def transform(text):\n    raise RuntimeError('boom')\n", encoding="utf-8")
    code, card = _run(tmp_path, crash)
    assert all(c["status"] == "crash" for c in card["cases"])
    assert code != 0

    # Exits 0 without writing the output file -> status "error"
    code, card = _run(tmp_path, command="true")
    assert all(c["status"] == "error" for c in card["cases"])
    assert code != 0

    # Timeout-only failures must also return non-zero exit code
    slow = tmp_path / "slow_adapter.py"
    slow.write_text("import time\ndef transform(text):\n    time.sleep(2.0)\n    return text\n", encoding="utf-8")
    code, card = _run(tmp_path, slow, extra=["--timeout", "0.2"])
    assert all(c["status"] == "timeout" for c in card["cases"])
    assert code != 0

    identity = tmp_path / "identity_adapter.py"
    identity.write_text("def transform(text):\n    return text\n", encoding="utf-8")
    code, card = _run(tmp_path, identity)
    assert all(c["status"] == "ok" for c in card["cases"])
    assert any(not c["passed"] for c in card["cases"])
    assert code == 0
