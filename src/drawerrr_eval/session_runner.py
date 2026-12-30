"""Execute adapters against multi-step sessions with per-session process isolation."""

from __future__ import annotations

import contextlib
import json
import os
import selectors
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from drawerrr_eval.isolation import build_isolated_command
from drawerrr_eval.outcomes.base import (
    CaseRunStatus,
    SessionCase,
    SessionOutcome,
    SessionResult,
    StepResult,
)

SESSION_WORKER_MODULE = "drawerrr_eval.session_worker"
STDERR_CAPTURE_MAX = 4096


def _kill_process_group(proc: subprocess.Popen[bytes]) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(OSError):
        proc.kill()
    with contextlib.suppress(subprocess.TimeoutExpired, OSError):
        proc.wait(timeout=2.0)


def _read_line_with_timeout(
    proc: subprocess.Popen[bytes],
    stdout_buf: bytearray,
    stderr_buf: bytearray,
    *,
    timeout: float,
) -> tuple[str | None, bool, bool]:
    """Read one newline-terminated UTF-8 line from proc.stdout.

    Returns (line_or_none, timed_out, eof).
    """
    assert proc.stdout is not None
    assert proc.stderr is not None

    nl = stdout_buf.find(b"\n")
    if nl != -1:
        raw = bytes(stdout_buf[:nl])
        del stdout_buf[: nl + 1]
        return raw.rstrip(b"\r").decode("utf-8", errors="replace"), False, False

    deadline = time.monotonic() + max(0.0, timeout)
    sel = selectors.DefaultSelector()
    stdout_fd = proc.stdout.fileno()
    stderr_fd = proc.stderr.fileno()
    sel.register(stdout_fd, selectors.EVENT_READ, "stdout")
    stderr_open = True
    try:
        sel.register(stderr_fd, selectors.EVENT_READ, "stderr")
    except (OSError, ValueError):
        stderr_open = False

    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None, True, False
            events = sel.select(timeout=remaining)
            if not events:
                return None, True, False
            for key, _ in events:
                if key.data == "stdout":
                    chunk = os.read(stdout_fd, 4096)
                    if not chunk:
                        if stdout_buf:
                            raw = bytes(stdout_buf)
                            stdout_buf.clear()
                            return raw.rstrip(b"\r").decode("utf-8", errors="replace"), False, False
                        return None, False, True
                    stdout_buf.extend(chunk)
                    nl = stdout_buf.find(b"\n")
                    if nl != -1:
                        raw = bytes(stdout_buf[:nl])
                        del stdout_buf[: nl + 1]
                        return raw.rstrip(b"\r").decode("utf-8", errors="replace"), False, False
                elif key.data == "stderr" and stderr_open:
                    chunk = os.read(stderr_fd, 4096)
                    if not chunk:
                        sel.unregister(stderr_fd)
                        stderr_open = False
                    elif len(stderr_buf) < STDERR_CAPTURE_MAX:
                        stderr_buf.extend(chunk[: STDERR_CAPTURE_MAX - len(stderr_buf)])
    finally:
        sel.close()


def _drain_stderr(proc: subprocess.Popen[bytes], stderr_buf: bytearray) -> str:
    if proc.stderr is not None and len(stderr_buf) < STDERR_CAPTURE_MAX:
        with contextlib.suppress(OSError, ValueError):
            rest = proc.stderr.read(STDERR_CAPTURE_MAX - len(stderr_buf))
            if rest:
                stderr_buf.extend(rest)
    return stderr_buf.decode("utf-8", errors="replace").strip()[:500]


def _step_wire_payload(
    step_index: int, step_input: Any, session_init: dict[str, Any] | None
) -> bytes:
    """Serialize only the public step input (never labels, ids, or weights)."""
    msg: dict[str, Any] = {"step_index": step_index, "input": step_input}
    if step_index == 0 and session_init is not None:
        msg["init"] = session_init
    return (json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def _run_one_session(
    cmd: list[str],
    session: SessionCase,
    *,
    step_timeout: float,
    session_timeout: float,
    no_net_isolation: bool,
) -> tuple[CaseRunStatus, list[StepResult], str | None]:
    isolated_cmd, full_env = build_isolated_command(
        cmd, no_net_isolation=no_net_isolation
    )
    try:
        proc = subprocess.Popen(
            isolated_cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            env=full_env,
            start_new_session=True,
        )
    except OSError as e:
        return "error", [], f"failed to launch adapter: {e}"

    assert proc.stdin is not None
    assert proc.stdout is not None
    assert proc.stderr is not None

    stdout_buf = bytearray()
    stderr_buf = bytearray()
    step_results: list[StepResult] = []
    session_deadline = time.monotonic() + session_timeout

    try:
        for idx, step in enumerate(session.steps):
            remaining = session_deadline - time.monotonic()
            if remaining <= 0:
                _kill_process_group(proc)
                step_results.append(
                    StepResult(
                        step_index=idx,
                        step_id=step.id,
                        status="timeout",
                        detail="session timeout",
                    )
                )
                return "timeout", step_results, "session timeout"

            eff_timeout = min(step_timeout, remaining)
            is_session_bound = remaining <= step_timeout
            payload = _step_wire_payload(idx, step.input, session.init)
            t_step = time.perf_counter()

            try:
                proc.stdin.write(payload)
                proc.stdin.flush()
            except (BrokenPipeError, OSError):
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=1.0)
                err = _drain_stderr(proc, stderr_buf)
                status: CaseRunStatus = (
                    "crash" if proc.returncode not in (0, None) else "error"
                )
                detail = err or f"adapter pipe closed at step {idx}"
                step_results.append(
                    StepResult(
                        step_index=idx,
                        step_id=step.id,
                        status=status,
                        latency_ms=(time.perf_counter() - t_step) * 1000.0,
                        detail=detail,
                    )
                )
                return status, step_results, detail

            line, timed_out, eof = _read_line_with_timeout(
                proc, stdout_buf, stderr_buf, timeout=eff_timeout
            )
            step_ms = (time.perf_counter() - t_step) * 1000.0

            if timed_out:
                _kill_process_group(proc)
                reason = "session timeout" if is_session_bound else "step timeout"
                step_results.append(
                    StepResult(
                        step_index=idx,
                        step_id=step.id,
                        status="timeout",
                        latency_ms=step_ms,
                        detail=reason,
                    )
                )
                return "timeout", step_results, reason

            if eof or line is None:
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=1.0)
                err = _drain_stderr(proc, stderr_buf)
                if proc.returncode not in (0, None):
                    detail = err or f"exit code {proc.returncode}"
                    step_results.append(
                        StepResult(
                            step_index=idx,
                            step_id=step.id,
                            status="crash",
                            latency_ms=step_ms,
                            detail=detail,
                        )
                    )
                    return "crash", step_results, detail
                detail = err or "adapter exited early without output"
                step_results.append(
                    StepResult(
                        step_index=idx,
                        step_id=step.id,
                        status="error",
                        latency_ms=step_ms,
                        detail=detail,
                    )
                )
                return "error", step_results, detail

            step_results.append(
                StepResult(
                    step_index=idx,
                    step_id=step.id,
                    status="ok",
                    output=line,
                    latency_ms=step_ms,
                )
            )

        with contextlib.suppress(OSError):
            proc.stdin.close()

        wait_budget = max(0.1, min(2.0, session_deadline - time.monotonic()))
        try:
            proc.wait(timeout=wait_budget)
        except subprocess.TimeoutExpired:
            _kill_process_group(proc)
            return "timeout", step_results, "session shutdown timeout"

        if proc.returncode != 0:
            err = _drain_stderr(proc, stderr_buf)
            return "crash", step_results, err or f"exit code {proc.returncode}"

        return "ok", step_results, None
    finally:
        with contextlib.suppress(OSError):
            proc.stdin.close()
        with contextlib.suppress(OSError):
            proc.stdout.close()
        with contextlib.suppress(OSError):
            proc.stderr.close()
        if proc.poll() is None:
            _kill_process_group(proc)


def run_sessions(
    sessions: list[SessionCase],
    outcome: SessionOutcome,
    *,
    adapter: Path | None = None,
    command_template: str | None = None,
    step_timeout: float = 10.0,
    session_timeout: float = 60.0,
    no_net_isolation: bool = False,
) -> list[SessionResult]:
    if (adapter is None) == (command_template is None):
        raise ValueError("Exactly one of adapter or command_template must be set")

    method_name = outcome.adapter_callable_name()
    if adapter is not None:
        cmd = [
            sys.executable,
            "-m",
            SESSION_WORKER_MODULE,
            "--adapter",
            str(adapter.resolve()),
            "--method",
            method_name,
        ]
    else:
        assert command_template is not None
        cmd = shlex.split(command_template)

    results: list[SessionResult] = []
    for session in sessions:
        t0 = time.perf_counter()
        status, step_results, run_detail = _run_one_session(
            cmd,
            session,
            step_timeout=step_timeout,
            session_timeout=session_timeout,
            no_net_isolation=no_net_isolation,
        )
        latency_ms = (time.perf_counter() - t0) * 1000.0

        passed, eval_detail, metrics = outcome.evaluate_session(
            session, step_results, status
        )
        combined_detail = run_detail if status != "ok" else eval_detail

        results.append(
            SessionResult(
                id=session.id,
                kind=session.kind,
                category=session.category,
                status=status,
                passed=passed,
                latency_ms=latency_ms,
                step_results=step_results,
                detail=combined_detail,
                metrics=metrics,
            )
        )
    return results
