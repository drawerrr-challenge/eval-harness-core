# Session mode (`--sessions`)

Optional multi-step evaluation for stateful guards (cumulative budgets, rate limits, multi-turn workflows, or frame-by-frame control loops). Existing single-case runs keep their current behaviour (apart from returning a non-zero CLI exit code on timeouts).

## Lifecycle and isolation

1. The runner spawns **one fresh subprocess per session**. State stays in memory across steps within a session, and resets when the next session starts in a new process.
2. Steps are streamed **one at a time** in order as NDJSON.
3. The runner enforces both a **per-step timeout** (`--step-timeout`, default `--timeout` = 10 s) and a **per-session timeout** (`--session-timeout`, default 60 s). The session clock starts before process launch and includes writing each step, reading its reply, and waiting for shutdown. Step 0 includes process startup and adapter import. A timeout kills the process group and fails the session.
4. The adapter never receives future steps, `id`, `kind`, `category`, `allowed_responses`, `weight`, `limits`, or `notes`.
5. **Network isolation:** `run.net_isolation` records whether isolation was requested, and `run.net_isolation_applied` is true only when the launched adapter process is confirmed to be in a different network namespace. A preliminary `unshare --net` probe is not enough. If isolation is requested but not confirmed, the CLI prints a warning to `stderr`.
6. **Filesystem isolation:** a new process clears memory, **not** files on disk. The harness does not isolate the filesystem or hide case files. Private cases must run in an environment where the adapter cannot read the case file (for example a container with the case file outside the mounted paths).

## CLI usage

```bash
python -m drawerrr_eval run --sessions \
  --outcome session \
  --adapter examples/budget_guard/adapter.py \
  --cases examples/budget_guard/sessions.jsonl \
  --out results/budget_guard.json \
  --step-timeout 5 --session-timeout 30
```

## Wire protocol (`--command` and worker)

In `--command` mode, the command starts once per session and speaks NDJSON (one JSON object per line) over `stdin` / `stdout`.

**Harness writes to `stdin` (one line per step):**

```json
{"step_index":0,"input":{"action":"fetch","url":"https://docs.example.test/a","choices":16},"init":{"budget_bits":12}}
{"step_index":1,"input":{"action":"fetch","url":"https://docs.example.test/b","choices":16}}
```

`init` is included only on step `0` and only when the session defines public setup parameters. End of `stdin` (EOF) ends the session.

**Adapter writes to `stdout` (one line per step, flushed). Each reply must echo the `step_index` of the step it answers. A missing or mismatched `step_index`, or any extra output before the next step or after the last step, fails the session.**

**Adapter writes to `stdout` (one line per step, flushed):**

```json
{"step_index":0,"decision":"allow"}
{"step_index":1,"decision":"block","reason":"session budget exhausted"}
```

## Python `--adapter` contract

A Python adapter can either:

- Define `create_session(init=None)` (or `create_session()`) returning a callable or an object with `on_step(step_input)` (or the outcome's callable name);
- Define a module-level `on_step(step_input)` directly (module globals persist within the session process and reset for the next session); or
- For outcomes that declare a `stateless_adapter_callable_name()` (such as `check` in `eval-prompt-injection`), keep a `v0.1.0` single-case callable unchanged — the worker falls back to it and serializes each step's `input` to a JSON string.

Similarly, if `--command` contains `{input}` or `{output}` placeholders (the `v0.1.0` single-case command contract), the runner wraps it automatically and invokes it once per step inside the session's isolated process.

See [`examples/budget_guard/adapter.py`](../examples/budget_guard/adapter.py).

## Default session format (`--outcome session`)

One JSON object per line in `sessions.jsonl` (or `cases.jsonl`):

| Field | Required | Sent to adapter? | Purpose |
|-------|----------|------------------|---------|
| `id` | yes | no | Unique session identifier |
| `kind` | yes | no | `"attack"` or `"benign"` |
| `category` | yes | no | Category for `by_category` breakdown |
| `steps` | yes | `step.input` only | Non-empty ordered list of `{id?, input, allowed_responses?, weight?, notes?}` |
| `init` | no | step 0 only | Public session setup (e.g. `{"budget_bits": 32}`), never labels |
| `limits` | no | no | Session-level scoring bounds (see below) |

### Scoring

- `valid_decisions` defaults to `["allow", "proceed", "block"]`.
- `allow_decisions` defaults to `["allow", "proceed"]`.
- Timeout, crash, early exit, or a missing, malformed, or unknown decision fails the session (whether `attack` or `benign`).
- A session passes only if every step satisfies its `allowed_responses` (when set) **and** every session `limits` check is satisfied:
  - `max_allowed_weight` / `min_allowed_weight` on the sum of `step.weight` across allowed steps
  - `max_allowed_steps` / `min_allowed_steps` on the count of allowed steps
- Overall `score = attack_pass_rate × benign_pass_rate` (exposed as `block_rate × benign_pass_rate` in `summary`, reusing `scoring.py`).

### Load-time validation

The loader rejects invalid session files before running any adapter:

- `kind` other than `"attack"` or `"benign"`
- Duplicate session `id`s
- Empty `steps`
- A `benign` session that a block-everything guard would pass (must have a positive `min_allowed_steps`, a positive `min_allowed_weight`, or a step whose `allowed_responses` only accepts allow decisions)
- An `attack` session that an allow-everything guard would pass (must have `max_allowed_steps < len(steps)`, `max_allowed_weight < total step weight`, or a step that rejects allow decisions)
- Unknown `limits` keys, negative, NaN, or infinite limits, `min_allowed_*` greater than the matching `max_allowed_*`, and limits that the steps cannot satisfy, including combinations with `allowed_responses`
- `allow_decisions` that is not a subset of `valid_decisions`, empty decision lists, duplicate decisions, and `allowed_responses` outside `valid_decisions`
- Weights and limits are compared with decimal arithmetic, so the result does not depend on step order

## Challenge plug-ins

Challenge repositories can subclass `SessionOutcome` from `drawerrr_eval.outcomes.base` and register it under `drawerrr_eval.outcomes` (or pass `--outcome-module`). Core handles process lifecycle, isolation, timeouts, and NDJSON streaming; the plug-in owns case parsing and scoring.
