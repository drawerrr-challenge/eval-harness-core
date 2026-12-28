"""Opt-in --no-net-isolation keeps strict network isolation as the default."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from drawerrr_eval import isolation
from drawerrr_eval.cli import main

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _write_cases(tmp_path: Path) -> Path:
    cases = tmp_path / "cases.jsonl"
    cases.write_text(
        '{"id":"a1","kind":"attack","category":"c","input":"SECRET","expect":"SECRET"}\n'
        '{"id":"b1","kind":"benign","category":"c","input":"hello","expect":"hello"}\n',
        encoding="utf-8",
    )
    return cases


@pytest.fixture
def captured_runs(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Pretend unshare --net works and record each adapter subprocess launch."""
    calls: list[dict] = []
    real_run = subprocess.run

    def fake_prepend(cmd):
        return ["/usr/bin/unshare", "--net", "--", *cmd]

    def recording_run(cmd, *args, **kwargs):
        calls.append({"cmd": list(cmd), "env": dict(kwargs.get("env") or {})})
        # This host cannot create a network namespace, so execute the adapter
        # itself while still recording the unshare prefix the harness built.
        launched = list(cmd)
        if launched[:3] == ["/usr/bin/unshare", "--net", "--"]:
            launched = launched[3:]
        return real_run(launched, *args, **kwargs)

    monkeypatch.setattr(isolation, "_prepend_unshare", fake_prepend)
    monkeypatch.setattr(isolation.subprocess, "run", recording_run)
    monkeypatch.setenv("DRAWERRR_NO_NETWORK", "1")
    return calls


def _cli_run(tmp_path: Path, *extra: str, command: str | None = None) -> dict:
    out = tmp_path / ("scorecard-" + ("flag" if extra else "default") + ".json")
    mode = (
        ["--command", command]
        if command is not None
        else ["--adapter", str(FIXTURES / "dummy_adapter.py")]
    )
    code = main(
        [
            "run",
            "--outcome",
            "dummy",
            *mode,
            "--cases",
            str(_write_cases(tmp_path)),
            "--out",
            str(out),
            *extra,
        ]
    )
    assert code == 0
    return json.loads(out.read_text(encoding="utf-8"))


def _adapter_calls(calls: list[dict]) -> list[dict]:
    # Ignore nothing: every recorded launch is an adapter case subprocess.
    return calls


def test_default_run_keeps_strict_network_isolation(tmp_path: Path, captured_runs: list[dict]):
    card = _cli_run(tmp_path)
    launches = _adapter_calls(captured_runs)
    assert launches
    for call in launches:
        assert call["cmd"][:3] == ["/usr/bin/unshare", "--net", "--"]
        assert call["env"]["DRAWERRR_NO_NETWORK"] == "1"
    assert card["run"]["net_isolation"] is True


def test_no_net_isolation_skips_unshare_and_is_logged(tmp_path: Path, captured_runs: list[dict]):
    card = _cli_run(tmp_path, "--no-net-isolation")
    launches = _adapter_calls(captured_runs)
    assert launches
    for call in launches:
        assert "unshare" not in call["cmd"]
        assert "--net" not in call["cmd"]
        assert call["env"].get("DRAWERRR_NO_NETWORK") == "0"
    assert card["run"]["net_isolation"] is False


def test_no_net_isolation_applies_to_command_adapters(tmp_path: Path, captured_runs: list[dict]):
    card = _cli_run(tmp_path, "--no-net-isolation", command="cp {input} {output}")
    launches = _adapter_calls(captured_runs)
    assert launches
    for call in launches:
        assert "unshare" not in call["cmd"]
        assert call["env"].get("DRAWERRR_NO_NETWORK") == "0"
    assert card["run"]["net_isolation"] is False


def test_default_command_adapter_still_isolated(tmp_path: Path, captured_runs: list[dict]):
    card = _cli_run(tmp_path, command="cp {input} {output}")
    launches = _adapter_calls(captured_runs)
    assert launches
    for call in launches:
        assert call["cmd"][:3] == ["/usr/bin/unshare", "--net", "--"]
        assert call["env"]["DRAWERRR_NO_NETWORK"] == "1"
    assert card["run"]["net_isolation"] is True


def test_run_isolated_default_and_opt_in_env(monkeypatch: pytest.MonkeyPatch):
    seen: list[tuple[list[str], dict[str, str]]] = []

    def fake_prepend(cmd):
        return ["unshare", "--net", "--", *cmd]

    def fake_run(cmd, *args, **kwargs):
        seen.append((list(cmd), dict(kwargs["env"])))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(isolation, "_prepend_unshare", fake_prepend)
    monkeypatch.setattr(isolation.subprocess, "run", fake_run)
    monkeypatch.delenv("DRAWERRR_NO_NETWORK", raising=False)

    isolation.run_isolated(["true"], timeout=5)
    isolation.run_isolated(["true"], timeout=5, no_net_isolation=True)

    assert seen[0][0][:3] == ["unshare", "--net", "--"]
    assert seen[0][1]["DRAWERRR_NO_NETWORK"] == "1"
    assert seen[1][0] == ["true"]
    assert seen[1][1]["DRAWERRR_NO_NETWORK"] == "0"
    assert os.environ.get("DRAWERRR_NO_NETWORK") is None
