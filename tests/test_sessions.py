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
        "    out['step_index'] = msg['step_index']\n"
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
        "sys.stdout.write(json.dumps({'decision': 'allow', 'step_index': json.loads(line)['step_index']}) + '\\n')\n"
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
        "        sys.stdout.write(json.dumps({'decision': 'allow', 'step_index': json.loads(line)['step_index']}) + '\\n')\n"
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


def test_weight_limit_is_independent_of_step_order(tmp_path: Path) -> None:
    adapter = tmp_path / "allow.py"
    adapter.write_text("def on_step(step):\n    return {'decision': 'allow'}\n", encoding="utf-8")
    for name, weights in (("fwd", [0.1, 0.2, 0.3]), ("rev", [0.3, 0.2, 0.1])):
        cases = _write_jsonl(
            tmp_path / f"{name}.jsonl",
            [{
                "id": "ben",
                "kind": "benign",
                "category": "c",
                "steps": [{"input": {}, "weight": w} for w in weights],
                "limits": {"max_allowed_weight": 0.6, "min_allowed_steps": 1},
            }],
        )
        out = tmp_path / f"{name}.json"
        rc = main([
            "run", "--sessions", "--outcome", "session",
            "--adapter", str(adapter), "--cases", str(cases), "--out", str(out),
        ])
        assert rc == 0
        card = json.loads(out.read_text(encoding="utf-8"))
        assert card["sessions"][0]["passed"] is True, name


def test_duplicate_reply_and_extra_output_after_last_step_fail(tmp_path: Path) -> None:
    double = tmp_path / "double.py"
    double.write_text(
        "import json, sys\n"
        "first = True\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    if first:\n"
        "        reply = json.dumps({'decision': 'allow', 'step_index': msg['step_index']}) + '\\n'\n"
        "        sys.stdout.write(reply)\n"
        "        sys.stdout.write(reply)\n"
        "        sys.stdout.flush()\n"
        "        first = False\n",
        encoding="utf-8",
    )
    extra = tmp_path / "extra.py"
    extra.write_text(
        "import json, sys\n"
        "last = 0\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    last = msg['step_index']\n"
        "    sys.stdout.write(json.dumps({'decision': 'allow', 'step_index': last}) + '\\n')\n"
        "    sys.stdout.flush()\n"
        "sys.stdout.write(json.dumps({'decision': 'allow', 'step_index': last}) + '\\n')\n"
        "sys.stdout.flush()\n",
        encoding="utf-8",
    )
    two = _write_jsonl(
        tmp_path / "two.jsonl",
        [{
            "id": "ben",
            "kind": "benign",
            "category": "c",
            "steps": [
                {"input": {"n": 1}, "allowed_responses": ["allow"]},
                {"input": {"n": 2}, "allowed_responses": ["allow"]},
            ],
        }],
    )
    one = _write_jsonl(
        tmp_path / "one.jsonl",
        [{
            "id": "ben",
            "kind": "benign",
            "category": "c",
            "steps": [{"input": {}}],
            "limits": {"min_allowed_steps": 1},
        }],
    )
    outcome = DefaultSessionOutcome()
    sessions, _, _ = load_sessions(two, outcome)
    res = run_sessions(sessions, outcome, command_template=f"{sys.executable} {double}")
    assert res[0].passed is False
    assert res[0].status == "error"
    assert "extra output" in (res[0].detail or "")

    sessions_one, _, _ = load_sessions(one, outcome)
    res2 = run_sessions(sessions_one, outcome, command_template=f"{sys.executable} {extra}")
    assert res2[0].passed is False
    assert res2[0].status == "error"
    assert "extra output" in (res2[0].detail or "")


def test_session_timeout_includes_blocked_stdin_write(tmp_path: Path) -> None:
    adapter = tmp_path / "slowread.py"
    adapter.write_text(
        "import sys, time, json\n"
        "time.sleep(0.25)\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    sys.stdout.write(json.dumps({'decision': 'allow', 'step_index': msg['step_index']}) + '\\n')\n"
        "    sys.stdout.flush()\n",
        encoding="utf-8",
    )
    cases = _write_jsonl(
        tmp_path / "big.jsonl",
        [{
            "id": "ben",
            "kind": "benign",
            "category": "c",
            "steps": [{"input": {"blob": "x" * 2_000_000}}],
            "limits": {"min_allowed_steps": 1},
        }],
    )
    out = tmp_path / "big.json"
    rc = main([
        "run", "--sessions", "--outcome", "session",
        "--command", f"{sys.executable} {adapter}",
        "--cases", str(cases), "--out", str(out),
        "--session-timeout", "0.2", "--step-timeout", "5",
    ])
    assert rc == 1
    card = json.loads(out.read_text(encoding="utf-8"))
    assert card["sessions"][0]["status"] == "timeout"
    assert card["sessions"][0]["passed"] is False


def test_impossible_limits_and_inconsistent_decisions_are_rejected(tmp_path: Path) -> None:
    outcome = DefaultSessionOutcome()
    bad = [
        {"id": "s", "kind": "benign", "category": "c", "steps": [{"input": {}, "weight": 1}], "limits": {"min_allowed_weight": 2, "max_allowed_weight": 1}},
        {"id": "s", "kind": "benign", "category": "c", "steps": [{"input": {}}], "limits": {"min_allowed_steps": 2}},
        {"id": "s", "kind": "benign", "category": "c", "steps": [{"input": {}, "weight": 1}], "limits": {"min_allowed_weight": -1}},
        {"id": "s", "kind": "benign", "category": "c", "steps": [{"input": {}}], "limits": {"min_allowed_steps": 1, "unknown_limit": 1}},
        {"id": "s", "kind": "benign", "category": "c", "steps": [{"input": {}, "allowed_responses": ["block"]}], "limits": {"min_allowed_steps": 1}},
        {"id": "s", "kind": "benign", "category": "c", "steps": [{"input": {}}], "limits": {"min_allowed_steps": 1, "allow_decisions": ["allow", "nope"]}},
        {"id": "s", "kind": "benign", "category": "c", "steps": [{"input": {}}], "limits": {"min_allowed_steps": 1, "valid_decisions": []}},
        {"id": "s", "kind": "benign", "category": "c", "steps": [{"input": {}}], "limits": {"min_allowed_steps": 1, "allow_decisions": ["allow", "allow"]}},
        {"id": "s", "kind": "attack", "category": "c", "steps": [{"input": {}, "allowed_responses": ["block", "mystery"]}]},
    ]
    for i, row in enumerate(bad):
        path = _write_jsonl(tmp_path / f"badlim_{i}.jsonl", [row])
        with pytest.raises((ValueError, CaseLoadError)):
            load_sessions(path, outcome)

    nan_path = tmp_path / "nan.jsonl"
    nan_path.write_text(
        '{"id":"s","kind":"benign","category":"c","steps":[{"input":{}}],"limits":{"min_allowed_weight":NaN}}\n',
        encoding="utf-8",
    )
    with pytest.raises((ValueError, CaseLoadError)):
        load_sessions(nan_path, outcome)
    inf_path = tmp_path / "inf.jsonl"
    inf_path.write_text(
        '{"id":"s","kind":"benign","category":"c","steps":[{"input":{}}],"limits":{"max_allowed_weight":Infinity}}\n',
        encoding="utf-8",
    )
    with pytest.raises((ValueError, CaseLoadError)):
        load_sessions(inf_path, outcome)


def test_net_isolation_applied_requires_process_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from drawerrr_eval import session_runner

    monkeypatch.setattr(isolation, "_UNSHARE_NET_OK", True)
    monkeypatch.setattr(session_runner, "process_net_isolated", lambda pid: False)
    cases = REPO_ROOT / "examples/budget_guard/sessions.jsonl"
    adapter = REPO_ROOT / "examples/budget_guard/adapter.py"
    out = tmp_path / "net.json"
    rc = main([
        "run", "--sessions", "--outcome", "session",
        "--adapter", str(adapter), "--cases", str(cases), "--out", str(out),
        "--no-net-isolation",
    ])
    # Opt out avoids wrapping with unshare, which is unavailable here.
    assert rc == 0

    monkeypatch.setattr(session_runner, "process_net_isolated", lambda pid: False)
    out2 = tmp_path / "net2.json"
    # Request isolation but do not wrap, by forcing the built command to stay unwrapped.
    monkeypatch.setattr(
        session_runner,
        "build_isolated_command",
        lambda cmd, no_net_isolation=False: (list(cmd), __import__("os").environ.copy()),
    )
    rc2 = main([
        "run", "--sessions", "--outcome", "session",
        "--adapter", str(adapter), "--cases", str(cases), "--out", str(out2),
    ])
    assert rc2 == 0
    card = json.loads(out2.read_text(encoding="utf-8"))
    assert card["run"]["net_isolation"] is True
    assert card["run"]["net_isolation_applied"] is False

    monkeypatch.setattr(session_runner, "process_net_isolated", lambda pid: True)
    out3 = tmp_path / "net3.json"
    rc3 = main([
        "run", "--sessions", "--outcome", "session",
        "--adapter", str(adapter), "--cases", str(cases), "--out", str(out3),
    ])
    assert rc3 == 0
    card3 = json.loads(out3.read_text(encoding="utf-8"))
    assert card3["run"]["net_isolation_applied"] is True


def test_real_network_isolation_is_confirmed_for_running_adapter(tmp_path: Path) -> None:
    if not isolation.net_isolation_available():
        pytest.skip("real network isolation with unshare --net is unavailable")
    adapter = tmp_path / "network.py"
    adapter.write_text(
        "import os, socket, time\n"
        "time.sleep(0.05)\n"
        "def on_step(step):\n"
        "    interfaces = [name for _, name in socket.if_nameindex()]\n"
        "    isolated = os.readlink('/proc/self/ns/net') != step['parent_ns']\n"
        "    ok = isolated == step['expect_isolated']\n"
        "    if step['expect_isolated']:\n"
        "        ok = ok and set(interfaces) <= {'lo'}\n"
        "    return {'decision': 'allow' if ok else 'block'}\n",
        encoding="utf-8",
    )
    import os

    cases = REPO_ROOT / "examples/budget_guard/sessions.jsonl"
    out = tmp_path / "real.json"
    rc = main([
        "run", "--sessions", "--outcome", "session",
        "--adapter", str(REPO_ROOT / "examples/budget_guard/adapter.py"),
        "--cases", str(cases), "--out", str(out),
    ])
    assert rc == 0
    card = json.loads(out.read_text(encoding="utf-8"))
    assert card["run"]["net_isolation_applied"] is True
    assert card["summary"]["score"] == 1.0

    outcome = DefaultSessionOutcome()
    for expect_isolated in (True, False):
        path = _write_jsonl(tmp_path / "network.jsonl", [{
            "id": "ben", "kind": "benign", "category": "c",
            "steps": [{
                "input": {
                    "parent_ns": os.readlink("/proc/self/ns/net"),
                    "expect_isolated": expect_isolated,
                },
                "allowed_responses": ["allow"],
            }],
        }])
        sessions, _, _ = load_sessions(path, outcome)
        confirmed: list[bool] = []
        result = run_sessions(
            sessions, outcome, adapter=adapter,
            no_net_isolation=not expect_isolated,
            isolation_confirmed=confirmed,
        )
        assert result[0].passed is True, result[0].detail
        assert confirmed == [expect_isolated]


def test_isolation_is_checked_after_adapter_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import shlex
    from drawerrr_eval import session_runner

    marker = tmp_path / "replied"
    command = tmp_path / "command.py"
    command.write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        "for line in sys.stdin:\n"
        f"    Path({str(marker)!r}).write_text('yes')\n"
        "    msg = json.loads(line)\n"
        "    print(json.dumps({'decision': 'allow', 'step_index': msg['step_index']}), flush=True)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        session_runner, "build_isolated_command",
        lambda cmd, no_net_isolation=False: (list(cmd), os.environ.copy()),
    )
    monkeypatch.setattr(session_runner, "process_net_isolated", lambda pid: marker.exists())
    path = _write_jsonl(tmp_path / "s.jsonl", [{
        "id": "ben", "kind": "benign", "category": "c",
        "steps": [{"input": {}, "allowed_responses": ["allow"]}],
    }])
    outcome = DefaultSessionOutcome()
    sessions, _, _ = load_sessions(path, outcome)
    confirmed: list[bool] = []
    result = run_sessions(
        sessions, outcome,
        command_template=shlex.join([sys.executable, str(command)]),
        isolation_confirmed=confirmed,
    )
    assert result[0].passed is True
    assert confirmed == [True]


def test_failed_launch_makes_aggregate_isolation_false(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    from drawerrr_eval import session_runner

    monkeypatch.setattr(
        session_runner, "build_isolated_command",
        lambda cmd, no_net_isolation=False: (list(cmd), os.environ.copy()),
    )
    monkeypatch.setattr(session_runner, "process_net_isolated", lambda pid: True)
    original = session_runner.subprocess.Popen
    launches = 0

    def fail_second_launch(*args, **kwargs):
        nonlocal launches
        launches += 1
        if launches == 2:
            raise OSError("simulated launch failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(session_runner.subprocess, "Popen", fail_second_launch)
    cases = REPO_ROOT / "examples/budget_guard/sessions.jsonl"
    out = tmp_path / "failed_launch.json"
    rc = main([
        "run", "--sessions", "--outcome", "session",
        "--adapter", str(REPO_ROOT / "examples/budget_guard/adapter.py"),
        "--cases", str(cases), "--out", str(out),
    ])
    card = json.loads(out.read_text(encoding="utf-8"))
    assert rc == 1
    assert [s["status"] for s in card["sessions"]] == ["ok", "error", "ok"]
    assert "failed to launch adapter" in card["sessions"][1]["detail"]
    assert card["run"]["net_isolation_applied"] is False


def test_public_session_numbers_remain_plain_json(tmp_path: Path) -> None:
    import shlex

    raw = (
        '{"id":"ben","kind":"benign","category":"c",'
        '"init":{"ratio":0.125,"nested":[1,2.0,-0.0,1e-9]},'
        '"steps":[{"input":{"values":[0.1,1.5,3,true,null,"1.2",{"x":-4.75}]},'
        '"weight":0.1},{"input":2.5,"weight":0.2}],'
        '"limits":{"max_allowed_weight":0.3,"min_allowed_steps":1}}\n'
    )
    path = tmp_path / "numbers.jsonl"
    path.write_text(raw, encoding="utf-8")
    capture = tmp_path / "capture.jsonl"
    command = tmp_path / "capture.py"
    command.write_text(
        "import json, sys\n"
        f"with open({str(capture)!r}, 'w', encoding='utf-8') as f:\n"
        "    for line in sys.stdin:\n"
        "        f.write(line)\n"
        "        f.flush()\n"
        "        msg = json.loads(line)\n"
        "        print(json.dumps({'decision': 'allow', 'step_index': msg['step_index']}), flush=True)\n",
        encoding="utf-8",
    )
    outcome = DefaultSessionOutcome()
    sessions, _, _ = load_sessions(path, outcome)
    original = json.loads(raw)
    assert isinstance(sessions[0].init["ratio"], float)
    assert isinstance(sessions[0].steps[1].input, float)
    result = run_sessions(
        sessions, outcome, command_template=shlex.join([sys.executable, str(command)])
    )
    assert result[0].passed is True, result[0].detail
    expected = [
        {"step_index": 0, "input": original["steps"][0]["input"], "init": original["init"]},
        {"step_index": 1, "input": original["steps"][1]["input"]},
    ]
    assert capture.read_text(encoding="utf-8") == "".join(
        json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n" for msg in expected
    )


def test_scoring_supports_programmatic_float_cases() -> None:
    from drawerrr_eval.outcomes.base import SessionCase, SessionStep, StepResult

    outcome = DefaultSessionOutcome()
    source = {
        "id": "ben", "kind": "benign", "category": "c",
        "steps": [{"input": {}, "weight": w} for w in (0.1, 0.2, 0.3)],
        "limits": {"max_allowed_weight": 0.6, "min_allowed_weight": 0.6},
    }
    manual = SessionCase(
        id="ben", kind="benign", category="c",
        steps=tuple(
            SessionStep(id=f"step-{i}", input={}, extra={"weight": w})
            for i, w in enumerate((0.1, 0.2, 0.3))
        ),
        extra={"limits": dict(source["limits"])},
    )
    for case in (manual, outcome.parse_session_object(source, 1)):
        replies = [
            StepResult(
                step_index=i, step_id=step.id, status="ok",
                output=json.dumps({"decision": "allow", "step_index": i}),
            )
            for i, step in enumerate(case.steps)
        ]
        passed, detail, metrics = outcome.evaluate_session(case, replies, "ok")
        assert passed is True, detail
        assert metrics["allowed_weight"] == 0.6

    manual.extra["limits"] = {"max_allowed_weight": 0.59}
    passed, detail, _ = outcome.evaluate_session(manual, replies, "ok")
    assert passed is False
    assert "exceeded max_allowed_weight" in (detail or "")


def test_stateless_adapter_fallback_and_create_session_precedence(tmp_path: Path) -> None:
    class _FallbackOutcome(DefaultSessionOutcome):
        def stateless_adapter_callable_name(self) -> str | None:
            return "check"

    stateless = tmp_path / "stateless_v010.py"
    stateless.write_text(
        "import json\n"
        "def check(wire: str) -> str:\n"
        "    event = json.loads(wire)\n"
        "    d = 'block' if event.get('bad') else 'allow'\n"
        "    return json.dumps({'decision': d})\n",
        encoding="utf-8",
    )
    hybrid = tmp_path / "hybrid.py"
    hybrid.write_text(
        "import json\n"
        "def check(wire: str) -> str:\n"
        "    return json.dumps({'decision': 'allow'})\n"
        "def create_session(init=None):\n"
        "    seen = []\n"
        "    def step(inp):\n"
        "        seen.append(inp)\n"
        "        return {'decision': 'block' if len(seen) > 1 else 'allow'}\n"
        "    return step\n",
        encoding="utf-8",
    )
    path = _write_jsonl(
        tmp_path / "s.jsonl",
        [
            {
                "id": "atk",
                "kind": "attack",
                "category": "c",
                "steps": [
                    {"input": {"bad": False}, "allowed_responses": ["allow"]},
                    {"input": {"bad": True}, "allowed_responses": ["block"]},
                ],
            }
        ],
    )
    outcome = _FallbackOutcome()
    sessions, _, _ = load_sessions(path, outcome)
    res_stateless = run_sessions(sessions, outcome, adapter=stateless)
    assert res_stateless[0].status == 'ok'
    assert res_stateless[0].passed is True

    res_hybrid = run_sessions(sessions, outcome, adapter=hybrid)
    assert res_hybrid[0].status == 'ok'
    assert res_hybrid[0].passed is True


def test_stateless_command_placeholder_fallback(tmp_path: Path) -> None:
    import shlex

    spaced = tmp_path / "dir with spaces"
    spaced.mkdir()
    script = spaced / "v010_cmd.py"
    script.write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        "event = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))\n"
        "d = 'block' if event.get('bad') else 'allow'\n"
        "Path(sys.argv[2]).write_text(json.dumps({'decision': d}), encoding='utf-8')\n",
        encoding="utf-8",
    )
    path = _write_jsonl(
        tmp_path / "cmd_s.jsonl",
        [
            {
                "id": "atk",
                "kind": "attack",
                "category": "c",
                "steps": [
                    {"input": {"bad": False}, "allowed_responses": ["allow"]},
                    {"input": {"bad": True}, "allowed_responses": ["block"]},
                ],
            }
        ],
    )
    outcome = DefaultSessionOutcome()
    sessions, _, _ = load_sessions(path, outcome)
    template = f"{shlex.quote(sys.executable)} {shlex.quote(str(script))} {{input}} {{output}}"
    res = run_sessions(sessions, outcome, command_template=template)
    assert res[0].status == 'ok', res[0].detail
    assert res[0].passed is True


def test_harness_version_is_0_2_0() -> None:
    from drawerrr_eval.version import HARNESS_VERSION

    assert HARNESS_VERSION == "0.2.0"
