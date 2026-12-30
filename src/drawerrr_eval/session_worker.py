"""Child-process entry: run one long-lived session against a Python adapter."""

from __future__ import annotations

import argparse
import importlib.util
import inspect
import json
import sys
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


def _resolve_step_fn(mod: Any, method_name: str, init: dict[str, Any] | None) -> Callable[[Any], Any]:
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
    raise AttributeError(
        f"Adapter must define create_session() or {method_name}(step_input)"
    )


def _format_output(result: Any) -> str:
    if isinstance(result, str):
        stripped = result.rstrip("\r\n")
        if "\n" in stripped or "\r" in stripped:
            raise ValueError("Step output string must be single-line")
        return stripped
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--adapter", type=Path, required=True)
    parser.add_argument("--method", default="on_step", help="Adapter callable name")
    args = parser.parse_args()

    mod = _load_module(args.adapter.resolve())
    step_fn: Callable[[Any], Any] | None = None

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        msg = json.loads(line)
        if not isinstance(msg, dict) or "input" not in msg:
            raise ValueError("Session wire line must be a JSON object with 'input'")
        if step_fn is None:
            step_fn = _resolve_step_fn(mod, args.method, msg.get("init"))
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
