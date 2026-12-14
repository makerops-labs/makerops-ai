# practice-scan

A weekly scan of what researchers and hobbyists publish about making AI
components and agent systems work better, graded for credibility and turned
into experiments this stack can run. Nothing found outside changes the stack
until it beats the current setup on this rig's own eval or benchmark.

It runs entirely on the local general lead (Qwen4 on the llama.cpp router,
:8110). No cloud model is involved; the eval, not the grader, decides what is
adopted, so a misgraded finding costs one experiment slot, not a bad change.

It complements the maintainer agent's on-demand external sweep (see the
top-level README, "Self-improvement loop"). The maintainer searches freely
for whatever a review needs. This scan runs on a schedule, collects by code,
and grades against the fetched text, so its findings can be trusted as input.
A natural next step is for the maintainer to read the open cards instead of
re-sweeping.

## What a run does

| Step | Who | What |
| --- | --- | --- |
| Collect | code | Release notes of watched components (stable channel only), new Hugging Face models from the families in `sources.yaml`, HF Daily Papers above an upvote cutoff, arXiv searches, practitioner and project feeds (RSS/Atom), Hacker News stories. Items already seen are skipped. Source choices are explained in `docs/upgrade-policy.md`. |
| Screen | model | Keeps items that could improve capability, speed, reliability or cost here. |
| Grade | model, then code | Proposes A/B/C/drop with a verbatim evidence quote and an experiment. Code then enforces the rules below against the text it fetched itself. |
| Plan | code | Writes an experiment card for each A or B finding. C findings become watch notes for 120 days. |
| Report | code | Writes the brief to `data/briefs/<date>.md` and emails it. |

### Grades

| Grade | Needs | Becomes |
| --- | --- | --- |
| A | Primary source with reproducible numbers: code, config or weights linked | Experiment card |
| B | Numbers without a reproduction, or a C finding a second source confirms | Experiment card |
| C | A claim without numbers, an anecdote, or a title | Watch note |
| drop | Marketing, or not applicable | Nothing |

The rules code enforces, whatever the model proposed:

- A or B needs an evidence quote that appears **verbatim** in the fetched
  source and contains a number. Otherwise the finding becomes C. This is the
  scan's citation gate: the model can't invent evidence.
- A needs a code, config or weights link that appears in the source. Invented
  links are removed, and the finding becomes B.
- A finding with no way to test it here (`judge: none`) becomes C.
- A C finding that confirms an open watch note becomes B.

### The brief

- **Updates available:** pinned version against latest stable upstream release for
  each component. A pin on a nightly newer than the latest stable release is not
  reported (llama.cpp's stable notes name the nightly they were cut from).
- **New experiment cards** and **Watching** (new C notes).
- **Cards waiting for a run.**
- **Stack images with no watchlist entry:** every `image:` in makerops-ai and
  makerops-core/ai must map to a component in `sources.yaml`, so the
  watchlist follows the stack.
- **Trim candidates** (`scan/trim.py`): Ollama models no live config, `.env` or
  Open WebUI preset uses; image tags superseded by a newer referenced tag and
  used by no container; worktrees whose branch was merged. Listed, never deleted:
  act on them under `docs/upgrade-policy.md`.
- **Sources that failed:** a failed source never fails the run.

## Experiment cards

`data/cards/<id>.md` gives the claim, the verbatim evidence, the exact change,
what judges it (`ops-eval`, `speed-bench` or `quality-check`), the expected
gain and the GPU cost. Run two passes before the change and two after. Keep
the change only if it wins on both, and land it as a PR. A practice worth
keeping also goes into [docs/guidance/](../docs/guidance/), following that
README's distillation convention. Then record the outcome:

```bash
python3 -m scan cards                      # cards waiting for a run
python3 -m scan record <card-id> rejected --evidence "evals/results/2026-12-20-...json x2"
```

Outcomes go to `data/results.jsonl`, so a dead end is not re-tested every
week. They will move into the shared agent memory once it exists. Cards are
run by hand for now; the planned work board will run them in idle windows.

## Install and run

```bash
./install.sh                               # systemd user timer: Sundays 04:30, Persistent
systemctl --user start practice-scan       # run now
journalctl --user -u practice-scan -f
python3 -m scan run --no-email --max-grade 5   # manual run from this directory
python3 -m unittest discover -s tests      # offline tests
```

Host requirements: `python3` with PyYAML, an authenticated `gh` CLI (GitHub
releases), Docker access, and the llama.cpp router from makerops-core
`ai/llamacpp`. A run grades at most 25 relevant items (`--max-grade`). The
rest wait for the next run.

- **Deferred runs:** if trellis is up (it starves the 35b-class load of host
  RAM) or the router can't start, the run exits 75. The unit retries every
  30 minutes. If the scan started the llamacpp container, it stops it again
  afterwards.
- **Email:** `~/.config/makerops/email.json` (chmod 600; keys `smtp_host`,
  `smtp_port`, `user`, `app_password`, `to`), or the path in
  `PRACTICE_SCAN_EMAIL_CONFIG`. Without it, the brief is written to
  `data/outbox/`.
- **Optional `.env`** (copy `.env.example`; read by the unit; keep comments on their own lines):
  `PRACTICE_SCAN_MODEL` (default `qwen4-35b-64k`),
  `PRACTICE_SCAN_LLAMACPP_BASE` (default `http://localhost:8110`),
  `PRACTICE_SCAN_DATA`.

## Known gaps

- Reddit and X are not read, by decision (`docs/upgrade-policy.md`, "Sources").
- The brief compares release tags only. A component pinned by digest or
  `latest` shows no pin.
