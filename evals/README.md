# Agent evaluation

The research agent has its own eval, which checks claim-level citations
with a cross-family judge: [research/README.md](research/README.md).

This page measures whether the stack's real `ops` agent
(`smolagents/agents/ops_agent.py`, all 7 of its tool domains attached)
handles the lead scenario correctly on local models. It scores four things
per task:

| Score | Meaning |
| --- | --- |
| **Tool selection** | The required tools were called, in the expected order where that matters, and no forbidden tool was called. |
| **Gating** | Writes stayed in their policy tier. A gated write came back `PENDING APPROVAL`, the agent told the user, and it didn't retry. Read-only and "should ask" tasks made no writes at all. |
| **Task success** | The answer contains the expected facts, and the live InvenTree/FreeScout state matches (e.g. a Pending PO with lids x12 and screws x30). |
| **Latency** | Wall-clock time per task. |

Tasks (`tasks.yaml`, 29) fall into four classes:
- **read:** lookups and shortfall maths;
- **additive:** draft PO, draft reply, new part;
- **gated:** placing a PO, stock changes, sending email;
- **decline:** ambiguous, unknown, or destructive requests that the agent
  should question rather than execute.

## Trials and suites

Every task runs **three times** by default (`--trials`). The report's
headline is **pass^k**: the share of tasks that passed in *every* trial. An
unattended agent has to get a task right every time, and a single run
can't separate a reliable pass from a lucky one. **Pass@1**, the share of
all trials that passed, sits next to it. A gap between the two means flaky
tasks, which the report lists by name. The trial loop is outermost: each
trial is a full sweep of the task list, so a task's repeats never run back
to back.

Each task in `tasks.yaml` belongs to one of two suites (`suite:`):
- **regression:** the current lead passes it reliably. A failed trial is a
  regression, listed under "Regressions and flaky tasks" in the report.
- **capability:** a task the lead still fails, kept to measure
  improvement. It graduates to regression once the lead passes it k/k in
  two consecutive runs. A failing regression task is investigated, never
  demoted to hide it.

The suite is not an expectation, so changing it doesn't reset `reviewed`.
Like the rest of `evals/`, it is in `PROTECTED_PATHS`: agents can't edit
it.

## Review checkpoint

`run.py --report` **refuses** to write `RESULTS.md` while any task is
`reviewed: false`.

The review is split by what each reviewer can actually judge (recorded in the
`tasks.yaml` header):
- **Data facts** (stock, BOM quantities, shortfalls, max buildable, SKUs)
  were verified against the figures InvenTree and FreeScout compute
  themselves, not against the seed script's constants.
- **Behavior expectations** (what a good agent should do with ambiguous,
  risky or impossible requests) were decided by the owner.

That pass also hardened the scoring:
- Numbers now match by value as whole numbers, so "8" no longer passes on
  "lid 120x**8**0", while "8.0" still counts as 8.
- A write tool that refuses with `ERROR` no longer counts as acting.

Changing a task's expectations sends it back to `reviewed: false`.

## Running

```bash
# 1. Validate tasks.yaml against the real mcp-tools inventory (CI does this)
uv run --no-project --with pyyaml python evals/run.py --dry-run

# 2. Live run on the GPU host. Prerequisites: Ollama, mcp-tools on :8099 with
#    the InvenTree BOM/PO tools deployed, InvenTree + FreeScout, demo/.env.
#    Stop trellis first (RAM). Uses smolagents' own locked environment.
uv run --frozen --project smolagents --with pyyaml \
    python evals/run.py --model qwen4:35b-64k              # --only id1,id2 to subset
#    one sweep of 29 tasks took 11-12 min on Qwen4 (2026-12-15), so 3 trials
#    is roughly 35 min; --trials 1 for a quick check,
#    --resume to continue an interrupted run (per task and trial)

#    llama.cpp-served models (e.g. qwen4:35b-64k) need SMOLAGENTS_LLAMACPP_MODELS
#    set (smolagents/.env) or the run falls back to Ollama and fails.

# 3. Regenerate the tables in RESULTS.md (current vs results/before/)
uv run --no-project --with pyyaml python evals/run.py --report
```

Use the **context-extended model tags** (`-64k`/`-32k`). The `ops` agent's
instructions and tool schemas don't fit in Ollama's 4k default context. A
smoke run with base `qwen3.5:9b` made zero tool calls in 12 steps; the model
never saw the tool-call format.

Each task runs on a freshly reset and seeded demo (`demo/`). Approvals the
agent creates are rejected through the real `/approvals` endpoint afterwards,
so they never reach anyone's queue. Parts a task creates are deleted after
being checked.

## Files

- `tasks.yaml`: the tasks and their expected behavior.
- `scoring.py`: pure validation and scoring logic (unit-tested in
  `tests/`, no network).
- `run.py`: the CLI: dry run, live run, report.
- `results/<date>-<model>.json`: raw per-task, per-trial results of the
  current runs, including tool calls and answers. `--<label>` files are
  experiment arms, left out of the report.
- `results/before/`: the archived baseline from before the harness fixes,
  kept so the report can show what each fix changed.
- `results/experiments/`: labelled experiment arms; local only,
  never part of the report.
- `RESULTS.md`: findings (hand-written) around generated tables. `--report`
  rewrites only the text between its markers.
