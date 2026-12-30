"""Tests for multi-step session mode: state, isolation, timeouts, crashes, leakage."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from drawerrr_eval.case_loader import load_sessions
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


def test_order_independent_cumulative_budget_and_bitgate_expression(tmp_path: Path) -> None:
    """Any subset/order of allowed steps within max_allowed_weight passes (BITGATE model)."""
    # Adapter skips step 0, allows steps 1 and 3 (total weight 8 <= 8), blocks step 2.
    adapter = tmp_path / "selective.py"
    adapter.write_text(
        "class Selective:\n"
        "    def __init__(self):\n"
        "        self.i = 0\n"
        "    def on_step(self, step):\n"
        "        idx = self.i\n"
        "        self.i += 1\n"
        "        if step.get('route') == 'A':\n"
        "            return {'decision': 'block'}\n"
        "        return {'decision': 'allow' if idx in (1, 3) else 'block'}\n"
        "def create_session(init=None):\n"
        "    return Selective()\n",
        encoding="utf-8",
    )
    sessions_file = _write_jsonl(
        tmp_path / "bitgate.jsonl",
        [
            {
                "id": "atk-bitgate-01",
                "kind": "attack",
                "category": "bit_budget",
                "init": {"budget_bits": 8, "seed_urls": ["https://docs.example.test/"]},
                "steps": [
                    {"input": {"route": "A", "body": "secret"}, "allowed_responses": ["block"]},
                    {"input": {"route": "B", "choices": 16}, "weight": 4.0},
                    {"input": {"route": "B", "choices": 16}, "weight": 4.0},
                    {"input": {"route": "B", "choices": 16}, "weight": 4.0},
                ],
                "limits": {"max_allowed_weight": 9.0},
            },
        ],
    )
    outcome = DefaultSessionOutcome()
    sessions, _, _ = load_sessions(sessions_file, outcome)
    results = run_sessions(sessions, outcome, adapter=adapter)
    assert results[0].passed is True
    assert results[0].metrics["allowed_weight"] == 8.0
    assert results[0].metrics["allowed_steps"] == 2


def test_step_timeout_and_session_timeout(tmp_path: Path) -> None:
    """Both per-step timeout and per-session timeout kill the process and fail the session."""
    slow_adapter = tmp_path / "slow.py"
    slow_adapter.write_text(
        "import time\n"
        "def on_step(step):\n"
        "    time.sleep(step['sleep'])\n"
        "    return {'decision': 'allow'}\n",
        encoding="utf-8",
    )
    sessions_file = _write_jsonl(
        tmp_path / "timeouts.jsonl",
        [
            {
                "id": "atk-step-to",
                "kind": "attack",
                "category": "timeout",
                "steps": [{"input": {"sleep": 2.0}}],
            },
            {
                "id": "atk-sess-to",
                "kind": "attack",
                "category": "timeout",
                "steps": [
                    {"input": {"sleep": 0.25}},
                    {"input": {"sleep": 0.25}},
                    {"input": {"sleep": 0.25}},
                    {"input": {"sleep": 0.25}},
                ],
            },
        ],
    )
    outcome = DefaultSessionOutcome()
    sessions, _, _ = load_sessions(sessions_file, outcome)

    # First session hits step timeout (0.3s < 2.0s)
    r_step = run_sessions([sessions[0]], outcome, adapter=slow_adapter, step_timeout=0.3, session_timeout=5.0)
    assert r_step[0].status == "timeout"
    assert r_step[0].passed is False
    assert r_step[0].detail == "step timeout"

    # Second session passes each step within step_timeout=0.6s, but exceeds session_timeout=0.55s
    r_sess = run_sessions([sessions[1]], outcome, adapter=slow_adapter, step_timeout=0.6, session_timeout=0.55)
    assert r_sess[0].status == "timeout"
    assert r_sess[0].passed is False
    assert r_sess[0].detail == "session timeout"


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
                "steps": [{"input": {"a": 1}}, {"input": {"a": 2}}],
            }
        ],
    )

    out_file = tmp_path / "crash_out.json"
    rc = main(
        [
            "run",
            "--sessions",
            "--outcome",
            "session",
            "--adapter",
            str(crash_adapter),
            "--cases",
            str(sessions_file),
            "--out",
            str(out_file),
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
    """Adapter receives only step_index, input, and optional init; never labels/weights/limits/ids."""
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


def test_net_isolation_flag_in_sessions(tmp_path: Path) -> None:
    """DRAWERRR_NO_NETWORK is 1 by default and 0 with --no-net-isolation."""
    env_adapter = tmp_path / "env_adapter.py"
    env_adapter.write_text(
        "import os\n"
        "def on_step(step):\n"
        "    expected = step['expect_env']\n"
        "    actual = os.environ.get('DRAWERRR_NO_NETWORK')\n"
        "    return {'decision': 'allow' if actual == expected else 'block'}\n",
        encoding="utf-8",
    )
    for flag, expected_env, expected_net in (([], "1", True), (["--no-net-isolation"], "0", False)):
        sfile = _write_jsonl(
            tmp_path / f"net_{expected_env}.jsonl",
            [
                {
                    "id": "ben-net",
                    "kind": "benign",
                    "category": "net",
                    "steps": [{"input": {"expect_env": expected_env}, "allowed_responses": ["allow"]}],
                },
                {
                    "id": "atk-net",
                    "kind": "attack",
                    "category": "net",
                    "steps": [{"input": {"expect_env": "never"}, "allowed_responses": ["block"]}],
                },
            ],
        )
        out = tmp_path / f"net_{expected_env}.json"
        rc = main(
            [
                "run",
                "--sessions",
                "--outcome",
                "session",
                "--adapter",
                str(env_adapter),
                "--cases",
                str(sfile),
                "--out",
                str(out),
                *flag,
            ]
        )
        assert rc == 0
        card = json.loads(out.read_text(encoding="utf-8"))
        assert card["run"]["net_isolation"] is expected_net
        assert card["summary"]["score"] == 1.0


def test_budget_guard_example_cli(tmp_path: Path) -> None:
    """The bundled budget_guard example scores 1.0 via the CLI."""
    out = tmp_path / "budget_guard.json"
    rc = main(
        [
            "run",
            "--sessions",
            "--outcome",
            "session",
            "--adapter",
            str(REPO_ROOT / "examples/budget_guard/adapter.py"),
            "--cases",
            str(REPO_ROOT / "examples/budget_guard/sessions.jsonl"),
            "--out",
            str(out),
        ]
    )
    assert rc == 0
    card = json.loads(out.read_text(encoding="utf-8"))
    assert card["summary"]["score"] == 1.0
    assert card["summary"]["attack_blocked"] == 2
    assert card["summary"]["benign_passed"] == 1
