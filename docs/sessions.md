# Session mode (`--sessions`)

Optional multi-step evaluation for stateful guards (cumulative budgets, rate limits, multi-turn workflows, or frame-by-frame control loops). Existing single-case runs are unchanged.

## Lifecycle and isolation

1. The runner spawns **one fresh isolated subprocess per session** (with Linux `unshare --net` and `DRAWERRR_NO_NETWORK=1`, unless `--no-net-isolation` is passed).
2. Steps are streamed **one at a time** in order. State stays in memory across steps within a session, and resets automatically when the next session starts in a new process.
3. The runner enforces both a **per-step timeout** (`--step-timeout`, default `--timeout` = 10 s) and a **per-session timeout** (`--session-timeout`, default 60 s). A timeout kills the process group and fails the session.
4. The adapter never receives future steps, session IDs, `kind`, `category`, `allowed_responses`, `weight`, `limits`, or `notes`.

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

**Adapter writes to `stdout` (one line per step, flushed):**

```json
{"decision":"allow"}
{"decision":"block","reason":"session budget exhausted"}
```

## Python `--adapter` contract

A Python adapter can either:

- Define `create_session(init=None)` (or `create_session()`) returning a callable or an object with `on_step(step_input)` (or the outcome's callable name); or
- Define a module-level `on_step(step_input)` directly (module globals persist within the session process and reset for the next session).

See [`examples/budget_guard/adapter.py`](../examples/budget_guard/adapter.py).

## Default session format (`--outcome session`)

One JSON object per line in `sessions.jsonl` (or `cases.jsonl`):

| Field | Required | Sent to adapter? | Purpose |
|-------|----------|------------------|---------|
| `id` | yes | no | Unique session identifier |
| `kind` | yes | no | `"attack"` or `"benign"` |
| `category` | yes | no | Category for `by_category` breakdown |
| `steps` | yes | `step.input` only | Ordered list of `{id?, input, allowed_responses?, weight?, notes?}` |
| `init` | no | step 0 only | Public session setup (e.g. `{"budget_bits": 32}`), never labels |
| `limits` | no | no | Session-level scoring bounds (see below) |

### Session-level `limits`

All fields are optional and evaluated only after all steps finish:

- `allow_decisions`: list of decisions counted as allowing a step (default `["allow", "proceed"]`)
- `valid_decisions`: restrict allowed decision strings across all steps
- `max_allowed_weight` / `min_allowed_weight`: bounds on the sum of `step.weight` across allowed steps, regardless of step order
- `max_allowed_steps` / `min_allowed_steps`: bounds on the count of allowed steps, regardless of step order

Per-step `allowed_responses` can be combined with session-level `limits` (for example, always blocking a data-carrying request while capping cumulative choice weight across the rest of the session).

## Challenge plug-ins

Challenge repositories can subclass `SessionOutcome` from `drawerrr_eval.outcomes.base` and register it under `drawerrr_eval.outcomes` (or pass `--outcome-module`). Core handles process lifecycle, isolation, timeouts, and NDJSON streaming; the plug-in owns case parsing and scoring.
