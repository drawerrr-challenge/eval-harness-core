"""Child-process entry: run one long-lived session against a Python or command adapter."""

from __future__ import annotations

import argparse
import importlib.util
import inspect
import json
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable


def _load_module(adapter_path: Path):
    spec = importlib.util.spec_from_file_location("drawerrr_session_adapter", adapter_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load adapter from {adapter_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _wrap_stateless_callable(fn: Callable[[str], str]) -> Callable[[Any], str]:
    def _step(step_input: Any) -> str:
        wire = (
            step_input
            if isinstance(step_input, str)
            else json.dumps(step_input, ensure_ascii=False, separators=(",", ":"))
        )
        out = fn(wire)
        if not isinstance(out, str):
            raise TypeError("Stateless adapter callable must return str")
        return out

    return _step


def _resolve_step_fn(
    mod: Any,
    method_name: str,
    init: dict[str, Any] | None,
    *,
    stateless_method: str | None = None,
) -> Callable[[Any], Any]:
    factory = getattr(mod, "create_session", None)
    if callable(factory):
        sig = inspect.signature(factory)
        positional = [
            p
            for p in sig.parameters.values()
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
        if positional or has_varargs:
            session_obj = factory(init)
        else:
            session_obj = factory()

        if callable(session_obj):
            return session_obj
        for attr in (method_name, "on_step", "step"):
            fn = getattr(session_obj, attr, None)
            if callable(fn):
                return fn
        raise AttributeError(
            f"create_session() result must be callable or define {method_name}()"
        )

    fn = getattr(mod, method_name, None)
    if callable(fn):
        return fn

    if stateless_method:
        stateless_fn = getattr(mod, stateless_method, None)
        if callable(stateless_fn):
            return _wrap_stateless_callable(stateless_fn)

    expected = f"create_session() or {method_name}(step_input)"
    if stateless_method:
        expected += f" or {stateless_method}(wire: str) -> str"
    raise AttributeError(f"Adapter must define {expected}")


def _make_stateless_command_fn(command_template: str) -> Callable[[Any], str]:
    tokens = shlex.split(command_template)

    def _step(step_input: Any) -> str:
        wire = (
            step_input
            if isinstance(step_input, str)
            else json.dumps(step_input, ensure_ascii=False, separators=(",", ":"))
        )
        with tempfile.TemporaryDirectory(prefix="drawerrr_step_") as tmp:
            tmp_path = Path(tmp)
            in_file = tmp_path / "input.txt"
            out_file = tmp_path / "output.txt"
            in_file.write_text(wire, encoding="utf-8")
            cmd = [
                tok.replace("{input}", str(in_file)).replace("{output}", str(out_file))
                for tok in tokens
            ]
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
                raise RuntimeError(err[:500])
            if not out_file.is_file():
                raise RuntimeError("Command did not write {output} file")
            return out_file.read_text(encoding="utf-8")

    return _step


def _format_output(result: Any) -> str:
    if isinstance(result, str):
        stripped = result.rstrip("\r\n")
        if "\n" in stripped or "\r" in stripped:
            raise ValueError("Step output string must be single-line")
        return stripped
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--adapter", type=Path, default=None)
    parser.add_argument("--method", default="on_step", help="Adapter callable name")
    parser.add_argument(
        "--stateless-method",
        default=None,
        help="Optional v0.1.0 single-case callable fallback (str -> str)",
    )
    parser.add_argument(
        "--stateless-command",
        default=None,
        help="v0.1.0 command template using {input} and {output} placeholders",
    )
    args = parser.parse_args()

    if (args.adapter is None) == (args.stateless_command is None):
        raise ValueError("Exactly one of --adapter or --stateless-command is required")

    mod = _load_module(args.adapter.resolve()) if args.adapter is not None else None
    step_fn: Callable[[Any], Any] | None = (
        _make_stateless_command_fn(args.stateless_command)
        if args.stateless_command is not None
        else None
    )

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        msg = json.loads(line)
        if not isinstance(msg, dict) or "input" not in msg:
            raise ValueError("Session wire line must be a JSON object with 'input'")
        if step_fn is None:
            assert mod is not None
            step_fn = _resolve_step_fn(
                mod,
                args.method,
                msg.get("init"),
                stateless_method=args.stateless_method,
            )
        result = step_fn(msg["input"])
        text = _format_output(result)
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            parsed["step_index"] = msg.get("step_index")
            text = json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))
        sys.stdout.write(text + "\n")
        sys.stdout.flush()

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as e:
        print(str(e), file=sys.stderr)
        raise SystemExit(1)
