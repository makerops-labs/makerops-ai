# Upgrade and trim policy

How this stack stays current without losing stability, and how it stays lean.
The weekly practice scan (`practice-scan/`) finds what changed; this document
says what to do about it. The same procedure runs every time, whether the
change is a patch release or a new model.

## Principles

1. **Current, on stable channels.** Run the newest release that works on this
   rig (one 16 GB GPU, 24 GB WSL2 RAM), taken from each project's stable
   channel: tagged releases, never `latest`, `main` or a nightly. Pin every
   image to a version tag or digest.
2. **One component per phase, lowest risk first.** Patch releases, then minor
   releases, then major versions and replacements. A phase changes one thing,
   so a regression has one suspect.
3. **Every phase passes a gate before the next starts** (table below). A
   failed gate rolls back; it never gets "fixed forward" in the same phase.
4. **Everything is reversible until it has soaked.** Keep the previous image,
   model or database backup until the change has run for one weekly scan
   cycle without trouble. Then trimming it is part of the work, not an
   optional extra.
5. **Trim what gives no value.** A model, image, service, patch or document
   that nothing uses, or that something newer has superseded, is removed. The
   scan's "Trim candidates" section lists the mechanical cases each week.

## Phase order

| Order | Kind of change | Examples |
| --- | --- | --- |
| 0 | Safety and trims that cannot break anything | Backups; superseded image tags no container uses; merged worktrees |
| 1 | Patch releases of engines | Ollama 0.40.x, llama.cpp stable point releases |
| 2 | Minor releases of services with schema or API changes | Open WebUI 0.x (database migrations), n8n-mcp |
| 3 | Major versions of libraries our code calls | FastMCP 2 → 4, smolagents |
| 4 | Unpinned images and abandoned upstreams | Pin `latest` images; replace an image whose upstream stopped publishing |
| 5 | Model changes | New leads, retiring fallbacks (see `docs/model-stack.md`) |
| 6 | Experiments | Experiment cards from the scan; adopted only on a measured win |

Within a wave, a later phase may start before an earlier one's soak ends, but
never before its gate has passed.

## Gates

| Change touches | Gate |
| --- | --- |
| Any service | Container healthy; its health endpoint answers; no new errors in its logs |
| An inference engine | Same-conditions A/B decode and prefill benchmark against the old version (old image still on the host); smoke test of chat, tool calling and embeddings |
| The general lead's engine or model | The ops eval (`evals/`, 3 trials per task): every regression-suite task passes 3/3, and pass^3 and pass@1 are compared with the last recorded run. A failed regression trial is read call by call and rerun (`--only <id>`) before the change goes ahead |
| Open WebUI | `webui.db` backed up through the container first; preset count and preset tool links unchanged; `openwebui/patches/apply.sh` applied; a preset chat opened without `tool_ids` still gets its tools |
| Library code (mcp-tools, smolagents) | Unit tests; every MCP domain endpoint answers `/healthz`; one agent job runs end to end; restart smolagents after any mcp-tools restart |

Each phase is one branch and one pull request. The PR records the gate
evidence and the rollback recipe.

## Rollback

- **Image bump:** set the tag back (the old image is still on the host) and
  run `docker compose -p <project> up -d`.
- **Open WebUI:** also restore the pre-upgrade `webui.db` backup; schema
  migrations do not run backwards.
- **Library bump:** revert the lockfile commit and rebuild the image.

## Trimming

| Candidate | Removed when | How |
| --- | --- | --- |
| Previous image of an upgraded service | Its upgrade has soaked one scan cycle | `docker rmi`; the scan lists superseded tags |
| Ollama model or tag nothing references | Immediately, unless it is a documented fallback with an end date | `ollama rm`; the scan lists unreferenced models |
| Fallback model with an end date | On its end date, if nothing fell back to it | Remove from `SMOLAGENTS_LLAMACPP_MODELS` / router `models.ini`, then the weights |
| Runtime patch | Upstream fixes the bug (re-check on every bump) | Delete the patch and its docs |
| Service or tool domain | Nothing has used it for a scan cycle and something newer covers its job | Owner decision: stop, then tear down |
| Merged worktrees and stale branches | After merge | `git worktree remove`; the scan lists them |

"References" means a live config line: compose files, `.env` files, code
defaults or an Open WebUI preset. Docs and eval results describe history, so
mentioning a model there is not use. When a doc or script still tells people
to install something retired, update the doc; don't keep the thing.

## Sources

The scan reads sources with a high ratio of measured, reproducible results:

- **Primary:** GitHub releases of every component, arXiv keyword queries,
  Hugging Face model uploads from the labs we use, and HF Daily Papers (the
  community's upvoted picks).
- **Practitioner:** project discussion boards where people post benchmark
  numbers (llama.cpp discussions), model-lab and project blogs, a few
  practitioners who test things themselves, and Hacker News above 100 points.
- **Not used:**
  - **Reddit** refuses unauthenticated scripts. Its best hobbyist results now
    resurface on HN and in project discussions.
  - **X** is paid per post read, and the AI posts worth reading there mostly
    point at a paper, repo or release the scan already reads directly. X
    stays available to the maintainer agent for targeted, budgeted lookups,
    not for weekly sweeps.

Whatever the source, the grading rules are the same: an A or B finding needs
a measured result quoted word for word from text the code fetched itself.
