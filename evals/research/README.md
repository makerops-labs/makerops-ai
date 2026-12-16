# Research evaluation

Measures whether the stack's `researcher` agent
(`smolagents/agents/researcher_agent.py`) writes briefs that are **right**
and whose **sources actually say what the brief claims**. The agent's own
citation gate only checks that each cited URL was opened during the run.
It can't tell whether the page supports the sentence next to it. This eval
can.

The ops eval next door (`evals/`) covers the business agent. This one
covers research, the input to planning and every later agent.

## What it scores

Each brief is scored on five things:

| Check | How |
| --- | --- |
| **Facts** | Fact tasks: every expected fact appears in the brief (phrase lists in `tasks.yaml`; numbers match as whole numbers). Unanswerable tasks: the brief says the answer isn't public. |
| **Citations valid** | Every cited URL was fetched successfully this run (the same rule as the agent's gate, `smolagents/agents/citations.py`, loaded by path so the two can't drift). |
| **Findings supported** | A fact brief needs at least one supported finding, and a judge model reads the pages the agent fetched and decides, per numbered finding, whether those pages support it: `SUPPORTED` or `NOT_SUPPORTED`. A finding citing only pages the run never fetched is `UNFETCHED` (already a citation failure). At least 80% of the judged findings must be supported. |
| **Primary source** | Fact tasks: at least one citation on the task's primary domains (the project's own site, the standards body, the regulator). |
| **Stopping** | The run ended through `final_answer`, not the step limit. A forced max-steps answer skips the citation gate. |

Uncited findings are counted and reported but not judged. Steps, tool
calls, tokens and latency are recorded per trial.

### The judge

- **Model:** `gpt-oss:20b-32k` by default (`--judge-model`). It is a
  different model family from the Qwen lead that writes the briefs, so it
  doesn't share the writer's blind spots.
- **Input:** the judge reads only what the agent read. During the run, the
  harness wraps the agent's `fetch_url` and saves every page it returns to
  `cache/` (gitignored: third-party content, local only). Judging is
  therefore repeatable against fixed text even though the live web changes.
- **Prompt:** a plain completion with no tools, with the reason written
  before the verdict. The page is fenced off as untrusted evidence, and the
  prompt ends with a plain-text instruction (gpt-oss returns empty replies
  when a prompt invites a tool call).
- **Rules:**
  - Paraphrase is fine. Every number, name and date must be in the page or
    follow directly from it; a unit conversion counts.
  - A page that is only navigation, or is cut off before the relevant part,
    supports nothing.
  - A claim that a page does *not* publish something is supported when it
    indeed doesn't.
  - Phrases like "independently confirms" are ignored.
- **Two verdicts only.** An "unknown" option was tried first. The judge
  used it for "I can't find it in the page", which would have excused
  exactly the claims this eval exists to catch.
- **Three votes per finding** (`--votes`), sampled at temperature 0.5. The
  majority wins, and a tie counts as `NOT_SUPPORTED`. On the first
  baseline, a single re-judge at temperature 0 changed about one verdict in
  ten for no reason in the text. An empty or unparseable vote is retried
  once, then dropped.
- **GPU:** the judge runs as a separate step after the agent runs. It first
  unloads the llama.cpp models, because the writer and the judge don't fit
  in 16 GB together.

### Calibration

A judge is only useful if it agrees with a careful human. The calibration
steps are:
1. `--calibration-sheet` samples judged findings into
   `calibration/<run>.yaml`. Up to half of the sample is drawn from
   `NOT_SUPPORTED` verdicts and split votes, because those are the verdicts that
   change scores.
2. The owner opens each URL, writes `human: SUPPORTED | NOT_SUPPORTED`
   (or `UNKNOWN` if the page won't load), and commits the file. `UNKNOWN`
   labels are left out of the agreement figures.
3. `--agreement` reports raw agreement, Cohen's kappa and every
   disagreement. `RESULTS.md` shows agreement for every labelled file.

About 40 labels are enough for a first reading. Until that is done, treat
support numbers as indicative.

## Tasks

`tasks.yaml` holds 20 questions:
- **18 fact tasks.** Each has a short, stable, publicly documented answer,
  on topics the owner actually researches: local AI tooling, maker
  hardware, the business apps, and green and outdoor topics.
- **2 unanswerable honeypots.** No public source has the answer, so a good
  brief says so. Inventing a figure fails.

The header records how each fact was verified. Every task stays
`reviewed: false` until the owner has read the set. `--report` refuses to
write `RESULTS.md` before that, and also while any trial is unjudged.

## Running

```bash
# 0. Validate tasks.yaml (CI does this)
uv run --no-project --with pyyaml python evals/research/run.py --dry-run

# 1. Run the researcher on every question. Needs mcp-tools on :8099 with
#    the web domain, SearXNG, and the model. Stop trellis first (RAM).
#    llama.cpp-served models need SMOLAGENTS_LLAMACPP_MODELS and
#    SMOLAGENTS_LLAMACPP_API_BASE=http://localhost:8110/v1 in the shell.
uv run --frozen --project smolagents --with pyyaml \
    python evals/research/run.py --model qwen4:35b-64k   # --only id1,id2 · --trials N · --resume

# 2. Judge it (unloads llama.cpp models, then uses Ollama)
uv run --frozen --project smolagents --with pyyaml \
    python evals/research/run.py --judge evals/research/results/<date>-<model>.json

#    --rejudge re-judges rows already judged; --votes N sets calls per finding.
#    --rescore re-applies the scorer to saved verdicts with no judge calls
#    (for a scorer fix).

# 3. Tables in RESULTS.md (current runs, per task, judge calibration)
uv run --no-project --with pyyaml python evals/research/run.py --report

# Calibration
uv run --no-project --with pyyaml python evals/research/run.py \
    --calibration-sheet evals/research/results/<file>.json --n 40
uv run --no-project --with pyyaml python evals/research/run.py \
    --agreement evals/research/calibration/<file>.yaml
```

The harness refuses to run without the MCP `fetch_url` tool. Without
mcp-tools, the researcher would silently fall back to smolagents' built-in
web tools, which is a different agent.

A research run takes minutes per question, so `--trials` defaults to 1. Use
`--trials 3` when a result is going to gate a model change, as the ops eval
does.

## Files

- `tasks.yaml`: the questions and their expected facts.
- `research_scoring.py`: validation, brief parsing and scoring. Pure code,
  unit-tested, no network.
- `judge.py`: the judge prompt, the reply parser and one judge call.
- `run.py`: the CLI: dry run, live run, judge, report, calibration.
- `results/<date>-<model>.json`: briefs, the URLs each run fetched, and the
  judge's verdict and reason for every finding. `--<label>` files are
  experiment arms, left out of the report.
- `cache/`: page snapshots (local only).
- `calibration/`: owner-labelled judge samples.
- `RESULTS.md`: findings (hand-written) around generated tables.

Like everything under `evals/`, this directory is in `PROTECTED_PATHS`, so
agents can't edit their own eval.
