"""Execute adapters against multi-step sessions with per-session process isolation."""

from __future__ import annotations

import contextlib
from decimal import Decimal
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

from drawerrr_eval.isolation import build_isolated_command, process_net_isolated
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


def _json_numbers(value: Any) -> Any:
    """Keep adapter-visible numbers as JSON numbers, not Decimal objects."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {k: _json_numbers(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_numbers(v) for v in value]
    return value


def _step_wire_payload(
    step_index: int, step_input: Any, session_init: dict[str, Any] | None
) -> bytes:
    """Serialize only the public step input (never labels, ids, or weights)."""
    msg: dict[str, Any] = {"step_index": step_index, "input": _json_numbers(step_input)}
    if step_index == 0 and session_init is not None:
        msg["init"] = _json_numbers(session_init)
    return (json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def _pump_stderr(proc: subprocess.Popen[bytes], stderr_buf: bytearray) -> None:
    if proc.stderr is None:
        return
    fd = proc.stderr.fileno()
    while len(stderr_buf) < STDERR_CAPTURE_MAX:
        try:
            chunk = os.read(fd, 4096)
        except BlockingIOError:
            return
        except OSError:
            return
        if not chunk:
            return
        stderr_buf.extend(chunk[: STDERR_CAPTURE_MAX - len(stderr_buf)])


def _stdout_has_extra(
    proc: subprocess.Popen[bytes], stdout_buf: bytearray, stderr_buf: bytearray
) -> bool:
    """True if stdout already holds bytes beyond the reply just consumed."""
    if stdout_buf:
        return True
    assert proc.stdout is not None
    fd = proc.stdout.fileno()
    sel = selectors.DefaultSelector()
    try:
        sel.register(fd, selectors.EVENT_READ, "stdout")
        if proc.stderr is not None:
            with contextlib.suppress(OSError, ValueError):
                sel.register(proc.stderr.fileno(), selectors.EVENT_READ, "stderr")
        events = sel.select(timeout=0)
        for key, _ in events:
            if key.data == "stderr":
                _pump_stderr(proc, stderr_buf)
            elif key.data == "stdout":
                try:
                    chunk = os.read(fd, 4096)
                except BlockingIOError:
                    continue
                if chunk:
                    stdout_buf.extend(chunk)
                    return True
    finally:
        sel.close()
    return bool(stdout_buf)


def _write_payload(
    proc: subprocess.Popen[bytes],
    payload: bytes,
    stdout_buf: bytearray,
    stderr_buf: bytearray,
    deadline: float,
) -> str:
    """Write one step to stdin without blocking past deadline.

    Returns "ok", "timeout", or "broken".
    Drains stdout and stderr so a child that writes before reading cannot deadlock.
    """
    assert proc.stdin is not None
    assert proc.stdout is not None
    stdin_fd = proc.stdin.fileno()
    stdout_fd = proc.stdout.fileno()
    os.set_blocking(stdin_fd, False)
    os.set_blocking(stdout_fd, False)
    if proc.stderr is not None:
        os.set_blocking(proc.stderr.fileno(), False)

    view = memoryview(payload)
    sel = selectors.DefaultSelector()
    try:
        sel.register(stdin_fd, selectors.EVENT_WRITE, "stdin")
        sel.register(stdout_fd, selectors.EVENT_READ, "stdout")
        if proc.stderr is not None:
            with contextlib.suppress(OSError, ValueError):
                sel.register(proc.stderr.fileno(), selectors.EVENT_READ, "stderr")
        while view:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return "timeout"
            events = sel.select(timeout=remaining)
            if not events:
                return "timeout"
            for key, _ in events:
                if key.data == "stdout":
                    try:
                        chunk = os.read(stdout_fd, 4096)
                    except BlockingIOError:
                        continue
                    if chunk:
                        stdout_buf.extend(chunk)
                elif key.data == "stderr":
                    _pump_stderr(proc, stderr_buf)
                elif key.data == "stdin":
                    try:
                        n = os.write(stdin_fd, view)
                    except BlockingIOError:
                        continue
                    except BrokenPipeError:
                        return "broken"
                    except OSError:
                        return "broken"
                    view = view[n:]
        return "ok"
    finally:
        sel.close()


def _wait_for_exit(
    proc: subprocess.Popen[bytes],
    stdout_buf: bytearray,
    stderr_buf: bytearray,
    deadline: float,
) -> str:
    """Wait for process exit, draining stdout/stderr. Returns "exited" or "timeout"."""
    assert proc.stdout is not None
    stdout_fd = proc.stdout.fileno()
    os.set_blocking(stdout_fd, False)
    if proc.stderr is not None:
        os.set_blocking(proc.stderr.fileno(), False)
    sel = selectors.DefaultSelector()
    try:
        sel.register(stdout_fd, selectors.EVENT_READ, "stdout")
        if proc.stderr is not None:
            with contextlib.suppress(OSError, ValueError):
                sel.register(proc.stderr.fileno(), selectors.EVENT_READ, "stderr")
        while proc.poll() is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return "timeout"
            events = sel.select(timeout=min(remaining, 0.05))
            for key, _ in events:
                if key.data == "stdout":
                    try:
                        chunk = os.read(stdout_fd, 4096)
                    except BlockingIOError:
                        continue
                    if chunk:
                        stdout_buf.extend(chunk)
                elif key.data == "stderr":
                    _pump_stderr(proc, stderr_buf)
        # Collect any bytes written just before exit.
        while True:
            try:
                chunk = os.read(stdout_fd, 4096)
            except (BlockingIOError, OSError):
                break
            if not chunk:
                break
            stdout_buf.extend(chunk)
        _pump_stderr(proc, stderr_buf)
        return "exited"
    finally:
        sel.close()


def _reply_step_index(line: str) -> tuple[bool, Any]:
    try:
        parsed = json.loads(line)
    except json.JSONDecodeError:
        return False, None
    if not isinstance(parsed, dict) or "step_index" not in parsed:
        return False, None
    value = parsed["step_index"]
    if isinstance(value, bool) or not isinstance(value, int):
        return False, value
    return True, value


def _run_one_session(
    cmd: list[str],
    session: SessionCase,
    *,
    step_timeout: float,
    session_timeout: float,
    no_net_isolation: bool,
) -> tuple[CaseRunStatus, list[StepResult], str | None, bool]:
    isolated_cmd, full_env = build_isolated_command(
        cmd, no_net_isolation=no_net_isolation
    )
    session_started = time.monotonic()
    session_deadline = session_started + session_timeout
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
        return "error", [], f"failed to launch adapter: {e}", False

    confirmed = False

    def _confirm_isolation() -> None:
        nonlocal confirmed
        if not no_net_isolation and not confirmed:
            confirmed = process_net_isolated(proc.pid)

    assert proc.stdin is not None
    assert proc.stdout is not None
    assert proc.stderr is not None

    stdout_buf = bytearray()
    stderr_buf = bytearray()
    step_results: list[StepResult] = []

    def _timeout_step(idx: int, step_id: str, reason: str, started: float) -> tuple[CaseRunStatus, list[StepResult], str | None, bool]:
        _confirm_isolation()
        _kill_process_group(proc)
        step_results.append(
            StepResult(
                step_index=idx,
                step_id=step_id,
                status="timeout",
                latency_ms=(time.perf_counter() - started) * 1000.0,
                detail=reason,
            )
        )
        return "timeout", step_results, reason, confirmed

    try:
        if time.monotonic() > session_deadline:
            step = session.steps[0]
            return _timeout_step(0, step.id, "session timeout", time.perf_counter())

        for idx, step in enumerate(session.steps):
            if idx > 0 and _stdout_has_extra(proc, stdout_buf, stderr_buf):
                detail = f"extra output before step {idx}"
                step_results.append(
                    StepResult(step_index=idx, step_id=step.id, status="error", detail=detail)
                )
                return "error", step_results, detail, confirmed

            remaining = session_deadline - time.monotonic()
            if remaining <= 0:
                return _timeout_step(idx, step.id, "session timeout", time.perf_counter())

            step_started_mono = session_started if idx == 0 else time.monotonic()
            step_deadline = step_started_mono + step_timeout
            phase_deadline = min(session_deadline, step_deadline)
            is_session_bound = session_deadline <= step_deadline
            payload = _step_wire_payload(idx, step.input, session.init)
            t_step = time.perf_counter()

            write_status = _write_payload(
                proc, payload, stdout_buf, stderr_buf, phase_deadline
            )
            if write_status == "timeout":
                reason = "session timeout" if is_session_bound else "step timeout"
                return _timeout_step(idx, step.id, reason, t_step)
            if write_status == "broken":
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
                return status, step_results, detail, confirmed

            if time.monotonic() > phase_deadline:
                reason = "session timeout" if is_session_bound else "step timeout"
                return _timeout_step(idx, step.id, reason, t_step)

            read_budget = phase_deadline - time.monotonic()
            line, timed_out, eof = _read_line_with_timeout(
                proc, stdout_buf, stderr_buf, timeout=read_budget
            )
            step_ms = (time.perf_counter() - t_step) * 1000.0

            if timed_out or time.monotonic() > phase_deadline:
                reason = "session timeout" if is_session_bound else "step timeout"
                _confirm_isolation()
                _kill_process_group(proc)
                step_results.append(
                    StepResult(
                        step_index=idx,
                        step_id=step.id,
                        status="timeout",
                        latency_ms=step_ms,
                        detail=reason,
                    )
                )
                return "timeout", step_results, reason, confirmed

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
                    return "crash", step_results, detail, confirmed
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
                return "error", step_results, detail, confirmed

            # A reply means the adapter is running, after unshare has set up its namespace.
            _confirm_isolation()

            identified, echoed = _reply_step_index(line)
            if not identified or echoed != idx:
                detail = (
                    f"step {idx} reply must echo step_index {idx}"
                    if not identified
                    else f"step {idx} reply echoed step_index {echoed!r}"
                )
                step_results.append(
                    StepResult(
                        step_index=idx,
                        step_id=step.id,
                        status="error",
                        output=line,
                        latency_ms=step_ms,
                        detail=detail,
                    )
                )
                return "error", step_results, detail, confirmed

            if _stdout_has_extra(proc, stdout_buf, stderr_buf):
                detail = f"extra output after step {idx}"
                step_results.append(
                    StepResult(
                        step_index=idx,
                        step_id=step.id,
                        status="error",
                        output=line,
                        latency_ms=step_ms,
                        detail=detail,
                    )
                )
                return "error", step_results, detail, confirmed

            step_results.append(
                StepResult(
                    step_index=idx,
                    step_id=step.id,
                    status="ok",
                    output=line,
                    latency_ms=step_ms,
                )
            )

        _confirm_isolation()
        with contextlib.suppress(OSError):
            proc.stdin.close()

        if _wait_for_exit(proc, stdout_buf, stderr_buf, session_deadline) == "timeout":
            _confirm_isolation()
            _kill_process_group(proc)
            return "timeout", step_results, "session shutdown timeout", confirmed

        if time.monotonic() > session_deadline:
            return "timeout", step_results, "session timeout", confirmed

        if stdout_buf:
            return "error", step_results, "extra output after the last step", confirmed

        if proc.returncode != 0:
            err = _drain_stderr(proc, stderr_buf)
            return "crash", step_results, err or f"exit code {proc.returncode}", confirmed

        return "ok", step_results, None, confirmed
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
    isolation_confirmed: list[bool] | None = None,
) -> list[SessionResult]:
    if (adapter is None) == (command_template is None):
        raise ValueError("Exactly one of adapter or command_template must be set")

    method_name = outcome.adapter_callable_name()
    stateless_method = outcome.stateless_adapter_callable_name()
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
        if stateless_method:
            cmd.extend(["--stateless-method", stateless_method])
    else:
        assert command_template is not None
        if "{input}" in command_template or "{output}" in command_template:
            cmd = [
                sys.executable,
                "-m",
                SESSION_WORKER_MODULE,
                "--stateless-command",
                command_template,
            ]
        else:
            cmd = shlex.split(command_template)

    results: list[SessionResult] = []
    confirmed_flags: list[bool] = []
    for session in sessions:
        t0 = time.perf_counter()
        status, step_results, run_detail, confirmed = _run_one_session(
            cmd,
            session,
            step_timeout=step_timeout,
            session_timeout=session_timeout,
            no_net_isolation=no_net_isolation,
        )
        confirmed_flags.append(confirmed)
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
    if isolation_confirmed is not None:
        isolation_confirmed.append(bool(confirmed_flags) and all(confirmed_flags))
    return results
