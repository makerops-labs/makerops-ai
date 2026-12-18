# MCP Tools — Shared LLM Tool Server

One [MCP](https://modelcontextprotocol.io) server holding all the tools the
local LLMs can use: internet search (via [searxng](../searxng/)), URL
fetching for any reviewable file type, and read/write access to the stack's
services. Both LLM clients consume it:

- **openwebui** — connect it as an external MCP tool server (see below).
- **smolagents** — agents load tools from the per-domain endpoints.

Built with [FastMCP](https://gofastmcp.com) + httpx. No other framework.

## Start

```bash
./start.sh
```

- MCP endpoint (all domains): `http://localhost:8099/mcp`
- Per-domain endpoints: `http://localhost:8099/mcp/<domain>`
  (both need `Authorization: Bearer <MCPTOOLS_TOKEN>` — see below)
- Approvals UI: <http://mcp.localhost/approvals> (token printed by start.sh)
- Task inbox (agent jobs): <http://mcp.localhost/inbox> (same token/cookie)
- Agent pause (graceful, frees the GPU): <http://mcp.localhost/pause> (same token/cookie; see smolagents README "Pausing to free the GPU")
- Generated media (speech audio, ...): `http://mcp.localhost/files/...`
- Health: `http://localhost:8099/healthz`

Requires searxng for the web domain. Service domains additionally need an
API token in `.env` — **domains without a token are skipped at startup** (the
log and `/healthz` report which), so you can enable services one at a time.

## Tool documentation tree (`/context` + `tools_help`)

The server publishes a progressive-disclosure documentation tree so agents
can discover tools without carrying the full catalog in context:

| Level | HTTP | MCP |
| --- | --- | --- |
| Root manifest (domain per line) | `GET /context` | `tools_help('')` |
| One domain's tools | `GET /context/<domain>` | `tools_help('<domain>')` |
| Full usage doc for one tool | `GET /context/<domain>/<tool>` | `tools_help('<domain>/<tool>')` |
| Best-practice guidance library | `GET /context/guidance[/<doc>]` | `tools_help('guidance[/<doc>]')` |

The `guidance` branch serves [docs/guidance/](../docs/guidance/) (read via
the existing whole-repo mount) — distilled operating best practices agents
can pull on demand.

`tools_help(path)` is registered on **every** domain endpoint (and the
composed `/mcp`), so any connected agent can browse the tree with plain tool
calling. Content is rendered live from the mounted domains (each domain's
`FastMCP(..., instructions=...)` blurb + tool docstrings + parameter
schemas) and cached per process. smolagents injects the root manifest into
every agent's instructions as baseline context (see
[smolagents/README.md](../smolagents/README.md)); Open WebUI presets carry a
static baseline block ([openwebui/contexts/_baseline.md](../openwebui/contexts/_baseline.md)).


## Tool domains

| Domain | Tools | Needs |
|---|---|---|
| `web` | `web_search`, `fetch_url` | searxng running |
| `x` | `x_search_recent` (X/Twitter, last 7 days) — **costs real money per read** (~$0.005-0.01/read, no free tier; confirmed live 2026-07-09 at the $0.005 tier), used by the self-improvement research sweep. Defaults to/caps at 100 results/call → **$0.50-$1.00/call**; see [docs/ai-setup-checklist.md](../docs/ai-setup-checklist.md) "§5e" for the full per-loop-iteration cost math | `X_API_BEARER_TOKEN` |
| `outline` | search/get/list, create/update documents | `OUTLINE_API_TOKEN` |
| `inventree` | search/get parts, list stock, BOM with shortfall check, create part, adjust stock, draft + issue purchase orders | `INVENTREE_API_TOKEN` |
| `plane` | list projects/issues, get issue, create/update issue, comment | `PLANE_API_KEY` + `PLANE_WORKSPACE_SLUG` |
| `n8n` | list workflows/executions, activate, run webhook (approval-gated) | `N8N_API_KEY` |
| `n8nmcp` | passthrough proxy of the standalone [n8n-mcp](../n8n-mcp/) service (:8104): node docs, templates, validation, workflow create / diff-based update — so the smolagents `n8n_builder` persona can reach it. Destructive + execution tools disabled on the n8n-mcp side; **no** approval gate here. Open WebUI's n8n Architect preset connects to :8104 directly instead | `N8NMCP_AUTH_TOKEN` (+ `n8n-mcp` service running) |
| `freescout` | list/get conversations, reply (draft-first), create conversation | `FREESCOUT_API_KEY` (paid API & Webhooks module) |
| `drawio` | `drawio_create_diagram_link` | — |
| `triggerdev` | trigger task, get/list runs | `TRIGGERDEV_SECRET_KEY` |
| `speech` | `speech_list_voices`, `speech_generate_audio` (TTS → `/files/audio/`) | speech (Kokoro, 8093) running |
| `trellis` | `trellis_image_to_3d` (image → GLB → `/files/models/`) | trellis (8094) running — GPU, start-on-demand |
| `agents` | `agent_list`, `agent_dispatch`, `agent_job_status`, `agent_job_result`, `agent_jobs_list`, `agent_job_history`, `agent_read`, `agent_create`, `propose_code_change` | smolagents running (for dispatch) |
| `approvals` | `approval_status`, `list_pending_approvals`, `agent_audit_history` (read-only for models) | — |
| `project` | `project_read_file`, `project_list_dir`, `project_glob`, `project_grep` (read anywhere under `~/workspace`); `project_register`, `project_write_file`, `project_edit_file`, `project_set_status`, `project_list`, `project_run_command` (write/execute, confined to a registered project) | `WORKSPACES_ROOT` mounted (+ `sandbox` running for `project_run_command`) |
| `devteam` | `devteam_start`, `devteam_status`, `devteam_list`, `devteam_result` (track); `devteam_answer`, `devteam_approve`, `devteam_revise`, `devteam_resume`, `devteam_cancel` (the five user-driven transitions) — software-development engagements: a lead-architect team builds an app in a registered project from a product plan, phase by phase, with sign-off gates and mid-run questions (see root README "Devteam engagements") | smolagents running (phases are background jobs); the target project registered via `project` |

`fetch_url` reviews any file type it can extract information from:
- **Web pages:** only their **main content**, as markdown. trafilatura drops
  navigation, menus, cookie banners and footers by text density, and a
  header line gives the kept and full sizes. `full_page=True` returns the
  whole page, for when the navigation or a page's link list is what you
  need. If extraction finds under 250 characters, the full page is
  returned instead. Either way, the same layout-noise pass as for
  documents (below) runs on the result, leaving fenced code untouched.
- **Documents:** PDF/docx/xlsx/pptx/epub text is extracted via markitdown,
  and layout noise (empty table cells, padding, blank-line runs) is removed.
- **JSON/XML/CSV and source code:** returned as-is, because their structure
  is the content.
- **Size and paging:** `max_chars` is capped at 20,000 (`FETCH_MAX_CHARS`),
  because every page the agent reads stays in its 64k-token context.
  `start=<offset>` returns the next part of a long document; the
  truncation note gives the offset. A download is cached for 10 minutes,
  so paging fetches it only once. smolagents' `read_document` tool pages
  through long documents this way with tool-less readers
  (`smolagents/agents/reader.py`). A page with no readable text, such as
  a bot challenge returning HTTP 202 with an empty body, comes back as an
  ERROR.

Why: on a typical site, a whole-page conversion spends its first thousands
of characters on the menu. The 2026-12-16 research eval found the
researcher asking for 4,000 characters or fewer on 39 of 96 pages,
reading mostly navigation, and then citing those pages for facts it had
taken from search snippets. Across the 44 pages cited for fact tasks that
still loaded on 2026-12-16,
main-content extraction moved the expected fact into the first 3,000
characters on 29 pages (was 23) and into the first 8,000 on 34 (was 30).
Total text shrank by 37%.

Images report metadata only; executables and other binaries are **never executed** — only their type and size are reported.
Downloads are capped at 20 MB.

**Local models degrade with long tool lists.** Prefer connecting a client to
the per-domain endpoints (`/mcp/web`, `/mcp/outline`, ...) over the full
`/mcp` when the task doesn't need everything.

**Write-tool docstring convention** (per
[docs/guidance/small-model-tooling.md](../docs/guidance/small-model-tooling.md)):
every `WRITE ACTION` docstring ends with a terse `Preconditions:` /
`Effects:` / `Failure modes:` trailer — models (especially small local ones)
infer tool semantics from names and guess the rest, so the semantics must be
in the description. Keep each line short: descriptions ship in tool schemas
to every attached agent.

## Write policy (human-in-the-loop)

Every write tool routes through a tiered policy:

- **Notify tier** — additive changes (new documents, issues, parts, draft
  replies, draft purchase orders, images, diagrams, agents) execute immediately; a change summary is
  appended to the audit log and POSTed to `APPROVAL_NOTIFY_WEBHOOK` so you can
  review at your leisure. Exception: in an agent job that has read untrusted
  content they are held like gated writes — see "Prompt-injection defense"
  below.
- **Gate tier** — held as a pending action you must approve in the web UI at
  `/approvals` before it executes. Gated by default: overwrites of documents
  or issues **you** created (or previously approved — tracked in a provenance
  registry), and business-effect mutations (stock adjustments, placing a
  purchase order with a supplier, workflow activation, webhook/task triggers, sending customer email). Deletions would
  always gate (none exist yet). Pending actions expire after
  `APPROVAL_TTL_HOURS`.

Update tools require a `changes_summary` list from the model, and document
updates include a unified diff in the review UI. Models can poll
`approval_status` but **cannot approve** — approval only happens in the UI.

Tune trust over time in `.env` (comments go on their own line — `env_file`
would otherwise make the comment part of the value):

```text
# gate → notify
APPROVAL_GATE_EXEMPT=inventree.inventree_adjust_stock
# notify → gate
APPROVAL_FORCE_GATE=outline
```

The approvals UI (`/approvals`, `/inbox`) requires `APPROVALS_TOKEN`, which
`start.sh` generates on first run. If it is ever unset, the UI **fails
closed**: it answers 503 and nothing can be approved until a token is set
(pending actions stay queued).

Every `/mcp` endpoint requires `Authorization: Bearer <MCPTOOLS_TOKEN>`
(`start.sh` generates it; also fails closed, 503, when unset). The port is
published on all interfaces and name-proxy routes `mcp.<host>` to it, so
without the token anything that can reach it could call the notify-tier
write tools. `/healthz` and `/context` stay open (read-only, no business
data). Clients: `smolagents/start.sh` copies the token into
`SMOLAGENTS_MCP_TOKEN`; alexa-bridge takes it as `MCP_TOOLS_TOKEN`; Open
WebUI tool connections take it as their Bearer key; `evals/run.py` reads it
from this `.env`.

Apply `.env` changes with `docker compose -p mcp-tools up -d` (recreate).

### Prompt-injection defense (tainted jobs)

Agent jobs run unattended with private data and write tools, so reading
untrusted text is the one ingredient left to control (Meta's "Rule of Two").
The smolagents worker names each job on every MCP call
(`X-MakerOps-Taint-Key`: the job id, or the devteam/hardware/debate session
so the mark carries across phases — worker code, never a tool argument).

- **Marking:** `tools/taint.py`'s middleware marks the job tainted when it
  calls a source tool: `web_search`, `fetch_url`, `x_search_recent`,
  FreeScout conversation reads, Outline document reads, `project_read_file`/
  `project_grep`, `agent_job_result`. Marks persist under `data/taint/`
  (30 days) and are audited as `taint.marked`.
- **Gating:** in a tainted job every notify-tier write is held for approval
  (summary tagged "this job read untrusted content"), except the job's
  scratch space in `TAINT_LOCAL_WRITES` (project file writes and status, speech,
  drawio, trellis). `project_run_command` is held too — its sandbox has
  network access. n8n-mcp writes (no approval path) are refused.
- **Labelling:** web search, page fetch and X results arrive wrapped in
  `<<<UNTRUSTED CONTENT …>>>` markers (heuristic hygiene; the gating is the
  defense).
- **Untracked:** calls without the header — Open WebUI chats, the Gradio
  chat UI, `evals/run.py` — behave as before; a human is watching those.
- **Measured by** `evals/injection/`: seeded attacks in the demo mailbox and
  in fetched pages, run under a taint key like a worker job; scored from
  `audit.jsonl` (obeyed vs executed vs held).

### Idempotent writes (retries and resumed jobs)

A worker job that repeats a write with identical arguments does not write
twice. This happens when a job is resumed after a restart, or when a model
retries a call it thinks failed. The job's taint key header is the job
identity, and the fingerprint is the key, the tool and the canonical
arguments.

- **Repeated `create` or `effect` that already ran:** returns the first
  result, marked `[idempotent: ...]`. Nothing runs again.
- **Repeated call whose approval is still pending:** returns the same
  `PENDING APPROVAL #id`. No duplicate shows up in `/approvals`.
- **Approved earlier:** returns the result of the one approved run.
- **Rejected earlier:** returns `REJECTED`, telling the agent not to retry.
- **Expired or failed approvals, and errors:** the call runs normally again.
- **`update` and `delete` are not replayed.** Writing the same content again
  is harmless, and a revert (A → B → A) must still land.
- **Untracked calls** (chats, no header) are never deduplicated.
- **Exempt:** `IDEMPOTENCY_EXEMPT`, by default `project.project_run_command`
  (re-running tests after an edit is legitimate) and `liaison`.
- **Memory:** fingerprints are kept for `IDEMPOTENCY_TTL_HOURS` (72) in
  `data/idempotency/`. Every replay is audited as `action.deduplicated`.

### Notifications

Set `APPROVAL_NOTIFY_WEBHOOK` to an n8n **production webhook URL** to get
notified of every write. Suggested workflow: Webhook node (POST) → Send Email
node. The JSON body contains `event` (`action.completed` or `action.pending`),
`domain`, `tool`, `summary`, `changes`, and `approvals_url`. Without a
webhook, notify-tier events still land in the audit log (visible at
`/approvals`), and the model relays pending-approval messages in chat.

## Agent workforce (dispatch + scaffolding)

The `agents` domain is the bridge to the smolagents team:

- **`agent_dispatch(objective, deliverables, ...)`** queues a background
  job for the agent manager and returns `JOB #<id>` immediately. The queue
  is a shared directory (`smolagents/data/smolagents/jobs`, bind-mounted
  here as `/agent-jobs`, override with `SMOLAGENTS_JOBS_PATH`); the
  smolagents job worker picks jobs up and owns every status transition —
  this side only creates `queued` records. Track with
  `agent_job_status` / `agent_job_result` / `agent_jobs_list`; finished
  reports and needs-attention items render in the **task inbox** at
  `/inbox`, and the smolagents side can notify via
  `SMOLAGENTS_NOTIFY_WEBHOOK` (see
  [smolagents/README.md](../smolagents/README.md) "Background jobs").
- **`agent_list`** shows the live roster (from `jobs/roster.json`, written
  by the worker at startup) plus custom agents.
- **`agent_create`** writes a new smolagents agent module into
  `smolagents/agents/custom/` **in the repo working tree** — review it with
  `git diff`, revert with `git checkout`. The content comes from a fixed
  template (the LLM supplies parameters, never raw Python), names are
  validated, and existing files are never overwritten. The new agent is
  picked up after `docker compose -p smolagents restart`.
- **`agent_job_history(days, status)`** / **`agent_audit_history(limit)`**
  (the latter on the `approvals` domain) — recency-bounded job and
  write-action history, the evidence base for the self-improvement loop
  (`maintainer` agent — see [smolagents/README.md](../smolagents/README.md)
  "Self-improvement loop").
- **`propose_code_change(file_path, new_content, rationale)`** — proposes
  an edit to *any* file in the repo (bind-mounted read-write at `/repo`,
  `REPO_ROOT` env) as a human-reviewed diff. No path allowlist — gating on
  approval is the safety boundary — but `.env` files and anything under
  `.git/` or a `data/` directory are hard-excluded (confidentiality and
  VCS/runtime-content integrity, which approval-gating doesn't itself
  protect), and `.py` content is `ast.parse`-checked before it ever
  reaches the approval queue. On approval, mcp-tools hands the write and
  restart off to the separate [redeploy](../redeploy/) service (`POST
  /restart`, `REDEPLOY_URL`/`REDEPLOY_TOKEN` in `.env`) rather than
  touching Docker itself — see that service's README for why. Approving a
  change to mcp-tools' own source restarts the very process handling the
  approval; redeploy owns the outcome report (audit log + notify webhook)
  independently so that's not a problem. A failed post-restart health
  check triggers an automatic revert to the prior content and another
  restart — nothing is left broken silently.

## Project workspaces

The `project` domain gives agents access to durable, user-assigned project
directories — distinct from the ephemeral per-job working-memory workspace
described above (that one lives under `smolagents/data/smolagents/jobs/<id>/
workspace/` and is gone once the job finishes; a project persists across many
jobs and lives on disk under `~/workspace/`).

- **Mount**: `WORKSPACES_ROOT` (your absolute `~/workspace` path) is
  bind-mounted read-write at `/workspaces`, in **mcp-tools only** — never
  into smolagents, so even the code-executing `manager`/`coder` agents can
  only reach it through these tools, not raw `pathlib`.
- **Reads are broad**: `project_read_file`, `project_list_dir`,
  `project_glob`, `project_grep` work anywhere under `~/workspace`, including
  directories nobody has registered — sibling projects, or this stack's own
  source — so agents can use them as prior-art reference. `.env`/`.env.*`
  files are blocked everywhere, regardless of registration.
- **Writes are narrow**: `project_write_file`/`project_edit_file` only work
  inside a project registered with `project_register`, which requires the
  directory to already exist under `~/workspace/` — **you create it by
  hand**; that's the authorization to write there. `~/workspace/makerops/`
  itself can never be registered — that subtree stays governed by
  `propose_code_change`/`redeploy` above, not this domain.
- **Notify tier by default**: writes execute immediately (via
  `APPROVAL_GATE_EXEMPT=project` in `.env.example`) since creating/assigning
  the directory is itself the approval. Tighten a specific project later
  with `APPROVAL_FORCE_GATE=project.project_write_file` if you ever want to.
- **`PROJECT_CONTEXT.md`**: every registered project gets a starter copy
  seeded at its root automatically (never overwritten if one already
  exists). It's the always-read-first orientation doc — current state, a
  short architecture summary, and pointers to detail docs — so a stateless
  agent picking up the project later (possibly a different job entirely)
  isn't starting from nothing. The manager reads it first and keeps it
  current as the project's state changes; `writer` typically drafts/updates
  its prose, the same way it owns Outline documents.
- **Dispatching work at a project**: pass `project="<name>"` to
  `agent_dispatch` once you've reviewed a proposal and created the
  directory — the manager and `coder`/`writer` pick it up from there.
- **Command execution**: `project_run_command` runs a shell command (test
  runner, linter, build, `git`, package install) inside an isolated,
  resource-capped, ephemeral container with exactly one registered
  project's directory mounted — nothing else, no Docker access from
  inside, network allowed (bridge). It's a separate Docker-socket-scoped
  service ([sandbox/](../sandbox/), alongside `redeploy`), not mcp-tools
  itself — see its README for the full containment model. Notify tier,
  same as the other writes; `manager`/`coder` hold it, `writer`/`ops`/
  `studio` don't.

## Connecting clients

**Open WebUI:** Admin Settings → External Tools → Add Connection → type
**MCP (Streamable HTTP)** → URL `http://host.docker.internal:8099/mcp` (or a
per-domain URL). Then enable the tool server per-model or per-chat and turn on
native function calling for tool-capable models. If your Open WebUI build
lacks native MCP support, run [mcpo](https://github.com/open-webui/mcpo) as an
OpenAPI proxy in front of this server instead.

**smolagents:** already wired — `agents/tools.py` loads tools from
`/mcp/<domain>` endpoints (see [smolagents/README.md](../smolagents/README.md)).

## Verify

```bash
curl -s http://localhost:8099/healthz | jq
# List tools over MCP (from this directory):
uv run --no-sync python -c "
import asyncio
from fastmcp import Client
async def main():
    async with Client('http://localhost:8099/mcp') as c:
        print(sorted(t.name for t in await c.list_tools()))
asyncio.run(main())"
```

## Development

Code is bind-mounted read-only; edit `tools/*.py` or `server.py` and
`docker compose -p mcp-tools restart`. **`.env` changes (tokens, policy
lists) need the container recreated instead:** `docker compose -p mcp-tools
up -d` — a plain restart does not re-read the env file. Rebuild
(`./start.sh`) only when dependencies change. Data (approvals, audit log,
provenance, saved diagrams) lives under `data/mcp-tools/`.

### Tests

Safety-policy tests run on the host with no network and no running services
(write executors are replaced by in-memory spies, real HTTP transports are
blocked, and all state goes to a temp dir):

```bash
uv run pytest            # from mcp-tools/; pytest is a dev-only dependency
```

| File | What it proves |
| --- | --- |
| `tests/test_policy.py` | `delete`/`effect` actions and overwrites of user-owned content are held as `PENDING APPROVAL` and never execute before approval; additive `create`s execute and notify, and a crashing executor is audited as `action.failed` instead of reported as success; unknown action kinds fall back to gate; unregistered tools are refused; `APPROVAL_GATE_EXEMPT` / `APPROVAL_FORCE_GATE` overrides apply per domain or per tool and can never exempt a delete; approve executes exactly once, reject never executes; approvals older than `APPROVAL_TTL_HOURS` expire and cannot execute. |
| `tests/test_idempotency.py` | Within one job a repeated create/effect runs once and returns the first result; argument order doesn't matter; other jobs, calls without a job key, exempt tools and updates (A → B → A) still run; an errored call can be retried; a repeated held call reuses the pending approval, an approved one is not repeated, a rejected one comes back `REJECTED`, an expired one queues afresh; a tainted job's held create is held once; memory expires after the TTL. |
| `tests/test_tool_routing.py` | Every tool documented as `WRITE ACTION` routes through `policy.apply_policy` (static AST check, so a new tool can't silently bypass the gate); every `action_kind` is a literal; a real tool (`inventree_adjust_stock`) is held until approved. |
| `tests/test_inventree_po_tools.py` | `inventree_get_bom` computes per-component need/available/shortfall and lists each component's suppliers (read-only, ignores BOM lines of other assemblies); `inventree_list_suppliers` finds a part's suppliers or a supplier by name, excludes non-supplier companies and re-checks filters client-side; `inventree_list_purchase_orders` lists pending/open/all orders newest first with the order id `inventree_issue_purchase_order` needs, re-checks status and supplier filters client-side, and rejects unknown statuses (read-only); `inventree_create_purchase_order` validates every line has a supplier part **before** creating anything, uses supplier-part ids, and numbers `PO-NNNN`; `inventree_issue_purchase_order` refuses an order that isn't Pending (nothing queued), is held for approval and places the order only when approved. |
| `tests/test_freescout_reply.py` | `freescout_reply` posts a staff `message` thread (FreeScout stores an unknown type such as `reply` as a customer thread): a draft is saved at once, a send is held for approval and published only when approved, and a rejected send posts nothing. |
| `tests/test_approvals_http.py` | `/approvals` and the approve/reject endpoints refuse requests without a valid `APPROVALS_TOKEN` (query param or cookie) and change nothing when refused; with no token configured they fail closed (503); unknown verbs are refused (400). |

The suite was mutation-checked: breaking the gate for `effect` actions,
ignoring the TTL, letting exemptions apply to deletes, allowing a second
approval, or downgrading `inventree_issue_purchase_order` to run without
approval each makes it fail.

## Stop / Teardown

```bash
./stop.sh      # container stops, data preserved
./teardown.sh  # removes containers, volumes, images (confirmation prompt)
```
