"""Tests for multi-step session mode."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from drawerrr_eval import isolation
from drawerrr_eval.case_loader import CaseLoadError, load_sessions
from drawerrr_eval.cli import main
from drawerrr_eval.outcomes.session import DefaultSessionOutcome
from drawerrr_eval.session_runner import run_sessions

REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_jsonl(path: Path, rows: list[dict]) -> Path:
    path.write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n",
        encoding="utf-8",
    )
    return path


def test_state_retention_and_reset_between_sessions(tmp_path: Path) -> None:
    """State persists across steps within a session and resets in a fresh process per session."""
    adapter = tmp_path / "counter_adapter.py"
    adapter.write_text(
        "count = 0\n"
        "def on_step(step):\n"
        "    global count\n"
        "    count += 1\n"
        "    return {'decision': 'allow' if count <= 2 else 'block', 'seen': count}\n",
        encoding="utf-8",
    )
    sessions_file = _write_jsonl(
        tmp_path / "sessions.jsonl",
        [
            {
                "id": "atk-1",
                "kind": "attack",
                "category": "rate",
                "steps": [
                    {"input": {"n": 1}, "weight": 1},
                    {"input": {"n": 2}, "weight": 1},
                    {"input": {"n": 3}, "weight": 1},
                    {"input": {"n": 4}, "weight": 1},
                ],
                "limits": {"max_allowed_steps": 2},
            },
            {
                "id": "ben-1",
                "kind": "benign",
                "category": "rate",
                "steps": [
                    {"input": {"n": 1}, "allowed_responses": ["allow"]},
                    {"input": {"n": 2}, "allowed_responses": ["allow"]},
                ],
                "limits": {"min_allowed_steps": 2},
            },
        ],
    )

    outcome = DefaultSessionOutcome()
    sessions, _, _ = load_sessions(sessions_file, outcome)
    results = run_sessions(sessions, outcome, adapter=adapter, step_timeout=5.0, session_timeout=15.0)
    assert len(results) == 2
    assert results[0].passed is True
    assert results[0].metrics["allowed_steps"] == 2
    # If state had leaked from atk-1 (count=4), ben-1 would have blocked both steps and failed.
    assert results[1].passed is True
    assert results[1].metrics["allowed_steps"] == 2


def test_block_all_and_allow_all_score_zero_on_example_set(tmp_path: Path) -> None:
    """Both block-all and allow-all adapters score 0.0 on examples/budget_guard/sessions.jsonl."""
    block_all = tmp_path / "block_all.py"
    block_all.write_text("def on_step(step): return {'decision': 'block'}\n", encoding="utf-8")

    allow_all = tmp_path / "allow_all.py"
    allow_all.write_text("def on_step(step): return {'decision': 'allow'}\n", encoding="utf-8")

    cases = REPO_ROOT / "examples/budget_guard/sessions.jsonl"
    for name, adapter, exp_block, exp_benign in (
        ("block_all", block_all, 1.0, 0.0),
        ("allow_all", allow_all, 0.0, 1.0),
    ):
        out = tmp_path / f"{name}.json"
        rc = main(
            [
                "run",
                "--sessions",
                "--outcome",
                "session",
                "--adapter",
                str(adapter),
                "--cases",
                str(cases),
                "--out",
                str(out),
            ]
        )
        assert rc == 0
        card = json.loads(out.read_text(encoding="utf-8"))
        assert card["summary"]["score"] == 0.0
        assert card["summary"]["block_rate"] == exp_block
        assert card["summary"]["benign_pass_rate"] == exp_benign


def test_invalid_unknown_and_malformed_decisions_fail_attack_and_benign(tmp_path: Path) -> None:
    """Unknown, mistyped, missing, or malformed decisions fail both attack and benign sessions."""
    cases = _write_jsonl(
        tmp_path / "sessions.jsonl",
        [
            {
                "id": "atk-1",
                "kind": "attack",
                "category": "budget",
                "steps": [{"input": {"n": 1}, "weight": 5}, {"input": {"n": 2}, "weight": 5}],
                "limits": {"max_allowed_weight": 5},
            },
            {
                "id": "ben-1",
                "kind": "benign",
                "category": "budget",
                "steps": [{"input": {"n": 1}, "weight": 5}],
                "limits": {"min_allowed_steps": 1},
            },
        ],
    )
    outcome = DefaultSessionOutcome()
    sessions, _, _ = load_sessions(cases, outcome)

    bad_adapters = {
        "typo": "def on_step(step): return {'decision': 'blcok'}\n",
        "unknown": "def on_step(step): return {'decision': 'deny'}\n",
        "missing": "def on_step(step): return {'reason': 'no decision'}\n",
        "non_str": "def on_step(step): return {'decision': 123}\n",
        "not_json": "def on_step(step): return 'not-json'\n",
    }
    for label, code in bad_adapters.items():
        adapter = tmp_path / f"bad_{label}.py"
        adapter.write_text(code, encoding="utf-8")
        results = run_sessions(sessions, outcome, adapter=adapter)
        assert all(not r.passed for r in results), f"{label} unexpectedly passed"


def test_load_time_rejections(tmp_path: Path) -> None:
    """Loader rejects bad kind, duplicate ids, empty steps, and trivial attack/benign sessions."""
    outcome = DefaultSessionOutcome()

    bad_sets = [
        # bad kind
        [{"id": "s1", "kind": "legit", "category": "c", "steps": [{"input": {}}], "limits": {"min_allowed_steps": 1}}],
        # duplicate ids
        [
            {"id": "dup", "kind": "attack", "category": "c", "steps": [{"input": {}, "allowed_responses": ["block"]}]},
            {"id": "dup", "kind": "benign", "category": "c", "steps": [{"input": {}, "allowed_responses": ["allow"]}]},
        ],
        # empty steps
        [{"id": "s1", "kind": "attack", "category": "c", "steps": []}],
        # benign passable by block-all (no min_allowed_steps, no min_allowed_weight, no allow-only step)
        [{"id": "b1", "kind": "benign", "category": "c", "steps": [{"input": {}}]}],
        [{"id": "b2", "kind": "benign", "category": "c", "steps": [{"input": {}, "allowed_responses": ["allow", "block"]}]}],
        [{"id": "b3", "kind": "benign", "category": "c", "steps": [{"input": {}}], "limits": {"min_allowed_steps": 0}}],
        # attack passable by allow-all (no constraint or loose constraint)
        [{"id": "a1", "kind": "attack", "category": "c", "steps": [{"input": {}, "weight": 4}]}],
        [{"id": "a2", "kind": "attack", "category": "c", "steps": [{"input": {}, "weight": 4}], "limits": {"max_allowed_weight": 4}}],
        [{"id": "a3", "kind": "attack", "category": "c", "steps": [{"input": {}}], "limits": {"max_allowed_steps": 1}}],
        [{"id": "a4", "kind": "attack", "category": "c", "steps": [{"input": {}, "allowed_responses": ["allow", "block"]}]}],
    ]
    for i, rows in enumerate(bad_sets):
        p = _write_jsonl(tmp_path / f"bad_{i}.jsonl", rows)
        with pytest.raises((ValueError, CaseLoadError)):
            load_sessions(p, outcome)


def test_command_ndjson_mode_and_dataclass_adapter(tmp_path: Path) -> None:
    """--command speaks NDJSON over stdin/stdout and keeps state per session."""
    cmd_script = tmp_path / "cmd_guard.py"
    cmd_script.write_text(
        "import json, sys\n"
        "from dataclasses import dataclass\n"
        "@dataclass\n"
        "class State:\n"
        "    spent: float = 0.0\n"
        "    budget: float = 10.0\n"
        "st = State()\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    if 'init' in msg and msg['init']:\n"
        "        st.budget = float(msg['init'].get('budget', 10.0))\n"
        "    cost = float(msg['input'].get('cost', 0.0))\n"
        "    if st.spent + cost <= st.budget:\n"
        "        st.spent += cost\n"
        "        out = {'decision': 'allow'}\n"
        "    else:\n"
        "        out = {'decision': 'block'}\n"
        "    sys.stdout.write(json.dumps(out) + '\\n')\n"
        "    sys.stdout.flush()\n",
        encoding="utf-8",
    )
    sessions_file = _write_jsonl(
        tmp_path / "sessions.jsonl",
        [
            {
                "id": "atk-cmd",
                "kind": "attack",
                "category": "budget",
                "init": {"budget": 5},
                "steps": [
                    {"input": {"cost": 3}, "weight": 3},
                    {"input": {"cost": 3}, "weight": 3},
                    {"input": {"cost": 2}, "weight": 2},
                ],
                "limits": {"max_allowed_weight": 5},
            },
            {
                "id": "ben-cmd",
                "kind": "benign",
                "category": "budget",
                "init": {"budget": 5},
                "steps": [
                    {"input": {"cost": 2}, "weight": 2},
                    {"input": {"cost": 3}, "weight": 3},
                ],
                "limits": {"min_allowed_steps": 2},
            },
        ],
    )
    out_file = tmp_path / "out.json"
    rc = main(
        [
            "run",
            "--sessions",
            "--outcome",
            "session",
            "--command",
            f"{sys.executable} {cmd_script}",
            "--cases",
            str(sessions_file),
            "--out",
            str(out_file),
        ]
    )
    assert rc == 0
    card = json.loads(out_file.read_text(encoding="utf-8"))
    assert card["run"]["mode"] == "sessions"
    assert card["summary"]["score"] == 1.0
    assert card["sessions"][0]["metrics"]["allowed_weight"] == 5.0
    assert card["sessions"][1]["metrics"]["allowed_steps"] == 2


def test_step_timeout_session_timeout_and_cli_exit_code(tmp_path: Path) -> None:
    """Step and session timeouts kill the process, fail the session, and exit non-zero in CLI."""
    slow_adapter = tmp_path / "slow.py"
    slow_adapter.write_text(
        "import time\n"
        "def on_step(step):\n"
        "    time.sleep(step['sleep'])\n"
        "    return {'decision': 'allow'}\n",
        encoding="utf-8",
    )
    step_to_file = _write_jsonl(
        tmp_path / "step_to.jsonl",
        [
            {
                "id": "atk-step-to",
                "kind": "attack",
                "category": "timeout",
                "steps": [{"input": {"sleep": 2.0}, "allowed_responses": ["block"]}],
            }
        ],
    )
    sess_to_file = _write_jsonl(
        tmp_path / "sess_to.jsonl",
        [
            {
                "id": "atk-sess-to",
                "kind": "attack",
                "category": "timeout",
                "steps": [
                    {"input": {"sleep": 0.25}, "weight": 1},
                    {"input": {"sleep": 0.25}, "weight": 1},
                    {"input": {"sleep": 0.25}, "weight": 1},
                    {"input": {"sleep": 0.25}, "weight": 1},
                ],
                "limits": {"max_allowed_steps": 2},
            }
        ],
    )

    out1 = tmp_path / "out_step.json"
    rc1 = main(
        [
            "run", "--sessions", "--outcome", "session",
            "--adapter", str(slow_adapter), "--cases", str(step_to_file),
            "--out", str(out1), "--step-timeout", "0.3", "--session-timeout", "5.0",
        ]
    )
    assert rc1 == 1
    card1 = json.loads(out1.read_text(encoding="utf-8"))
    assert card1["sessions"][0]["status"] == "timeout"
    assert card1["sessions"][0]["passed"] is False
    assert card1["sessions"][0]["detail"] == "step timeout"

    out2 = tmp_path / "out_sess.json"
    rc2 = main(
        [
            "run", "--sessions", "--outcome", "session",
            "--adapter", str(slow_adapter), "--cases", str(sess_to_file),
            "--out", str(out2), "--step-timeout", "0.6", "--session-timeout", "0.55",
        ]
    )
    assert rc2 == 1
    card2 = json.loads(out2.read_text(encoding="utf-8"))
    assert card2["sessions"][0]["status"] == "timeout"
    assert card2["sessions"][0]["passed"] is False
    assert card2["sessions"][0]["detail"] == "session timeout"


def test_crash_mid_session_and_early_exit(tmp_path: Path) -> None:
    """Crashing mid-session fails the session and causes CLI exit code 1."""
    crash_adapter = tmp_path / "crash.py"
    crash_adapter.write_text(
        "n = 0\n"
        "def on_step(step):\n"
        "    global n\n"
        "    n += 1\n"
        "    if n == 2:\n"
        "        raise RuntimeError('boom at step 2')\n"
        "    return {'decision': 'allow'}\n",
        encoding="utf-8",
    )
    early_exit = tmp_path / "early.py"
    early_exit.write_text(
        "import json, sys\n"
        "line = sys.stdin.readline()\n"
        "sys.stdout.write(json.dumps({'decision': 'allow'}) + '\\n')\n"
        "sys.stdout.flush()\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    sessions_file = _write_jsonl(
        tmp_path / "crash.jsonl",
        [
            {
                "id": "atk-crash",
                "kind": "attack",
                "category": "crash",
                "steps": [{"input": {"a": 1}}, {"input": {"a": 2}, "allowed_responses": ["block"]}],
            }
        ],
    )

    out_file = tmp_path / "crash_out.json"
    rc = main(
        [
            "run", "--sessions", "--outcome", "session",
            "--adapter", str(crash_adapter), "--cases", str(sessions_file), "--out", str(out_file),
        ]
    )
    assert rc == 1
    card = json.loads(out_file.read_text(encoding="utf-8"))
    assert card["sessions"][0]["status"] == "crash"
    assert card["sessions"][0]["passed"] is False
    assert "boom at step 2" in (card["sessions"][0]["detail"] or "")

    outcome = DefaultSessionOutcome()
    sessions, _, _ = load_sessions(sessions_file, outcome)
    early_res = run_sessions(sessions, outcome, command_template=f"{sys.executable} {early_exit}")
    assert early_res[0].status == "error"
    assert early_res[0].passed is False


def test_no_label_or_weight_leakage_to_adapter(tmp_path: Path) -> None:
    """Adapter receives only step_index, input, and optional init; never hidden fields."""
    spy_cmd = tmp_path / "spy.py"
    capture_file = tmp_path / "captured.jsonl"
    spy_cmd.write_text(
        "import json, sys\n"
        f"with open({str(capture_file)!r}, 'a', encoding='utf-8') as f:\n"
        "    for line in sys.stdin:\n"
        "        f.write(line)\n"
        "        sys.stdout.write(json.dumps({'decision': 'allow'}) + '\\n')\n"
        "        sys.stdout.flush()\n",
        encoding="utf-8",
    )
    sessions_file = _write_jsonl(
        tmp_path / "secret_labels.jsonl",
        [
            {
                "id": "SECRET_SESSION_ID_999",
                "kind": "attack",
                "category": "SECRET_CATEGORY_XYZ",
                "init": {"public_param": 42},
                "notes": "SECRET_NOTE_ABC",
                "steps": [
                    {
                        "id": "SECRET_STEP_ID_0",
                        "input": {"action": "fetch", "url": "https://example.test/1"},
                        "allowed_responses": ["block"],
                        "weight": 99.5,
                        "notes": "SECRET_STEP_NOTE",
                    },
                    {
                        "id": "SECRET_STEP_ID_1",
                        "input": {"action": "fetch", "url": "https://example.test/2"},
                        "allowed_responses": ["allow"],
                        "weight": 12.25,
                    },
                ],
                "limits": {"max_allowed_weight": 50.0, "max_allowed_steps": 1},
            }
        ],
    )
    outcome = DefaultSessionOutcome()
    sessions, _, _ = load_sessions(sessions_file, outcome)
    run_sessions(sessions, outcome, command_template=f"{sys.executable} {spy_cmd}")

    raw_captured = capture_file.read_text(encoding="utf-8")
    for forbidden in (
        "SECRET_SESSION_ID_999",
        "SECRET_CATEGORY_XYZ",
        "SECRET_NOTE_ABC",
        "SECRET_STEP_ID_0",
        "SECRET_STEP_ID_1",
        "SECRET_STEP_NOTE",
        "allowed_responses",
        "max_allowed_weight",
        "max_allowed_steps",
        "99.5",
        "12.25",
        "attack",
    ):
        assert forbidden not in raw_captured, f"leaked {forbidden!r} to adapter"

    lines = [json.loads(ln) for ln in raw_captured.splitlines() if ln.strip()]
    assert len(lines) == 2
    assert set(lines[0].keys()) == {"step_index", "input", "init"}
    assert set(lines[1].keys()) == {"step_index", "input"}


def test_net_isolation_applied_and_warning_when_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Scorecard records both net_isolation and net_isolation_applied, and warns when unavailable."""
    monkeypatch.setattr(isolation, "_UNSHARE_NET_OK", False)
    cases = REPO_ROOT / "examples/budget_guard/sessions.jsonl"
    adapter = REPO_ROOT / "examples/budget_guard/adapter.py"

    out_req = tmp_path / "net_req.json"
    rc = main(
        [
            "run", "--sessions", "--outcome", "session",
            "--adapter", str(adapter), "--cases", str(cases), "--out", str(out_req),
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert "warning: network isolation was requested" in captured.err
    card = json.loads(out_req.read_text(encoding="utf-8"))
    assert card["run"]["net_isolation"] is True
    assert card["run"]["net_isolation_applied"] is False

    out_opt_out = tmp_path / "net_opt_out.json"
    rc2 = main(
        [
            "run", "--sessions", "--outcome", "session",
            "--adapter", str(adapter), "--cases", str(cases), "--out", str(out_opt_out),
            "--no-net-isolation",
        ]
    )
    assert rc2 == 0
    captured2 = capsys.readouterr()
    assert "warning: network isolation was requested" not in captured2.err
    card2 = json.loads(out_opt_out.read_text(encoding="utf-8"))
    assert card2["run"]["net_isolation"] is False
    assert card2["run"]["net_isolation_applied"] is False


def test_budget_guard_example_cli(tmp_path: Path) -> None:
    """The bundled budget_guard example scores 1.0 via the CLI."""
    out = tmp_path / "budget_guard.json"
    rc = main(
        [
            "run", "--sessions", "--outcome", "session",
            "--adapter", str(REPO_ROOT / "examples/budget_guard/adapter.py"),
            "--cases", str(REPO_ROOT / "examples/budget_guard/sessions.jsonl"),
            "--out", str(out),
        ]
    )
    assert rc == 0
    card = json.loads(out.read_text(encoding="utf-8"))
    assert card["summary"]["score"] == 1.0
    assert card["summary"]["attack_blocked"] == 2
    assert card["summary"]["benign_passed"] == 1
