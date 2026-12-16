"""Agent workforce domain: dispatch background jobs to the local smolagents
team (manager + specialists), track their status/results, scaffold new
custom agents from a fixed template, review job/audit history, and propose
code changes to the stack itself as a human-reviewed diff. Scaffold writes
land only in smolagents/agents/custom/ on the host (via the rw bind mount);
propose_code_change can target any repo file but is always gated on human
approval before anything is written. The LLM supplies parameters, never
raw Python."""

import ast
import json
import re
import string
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
from fastmcp import FastMCP

from . import config, jobs_store, policy

mcp = FastMCP(
    "agents",
    instructions=(
        "Agent workforce: list the local smolagents team, dispatch "
        "background jobs to it, check job status/results, review job/audit "
        "history, scaffold new specialist agents, and propose code changes "
        "to the stack itself (always gated on human approval)."))
required_env = None  # writes to the bind mount, no token

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,30}$")
_VALID_DOMAINS = ("web", "outline", "inventree", "plane", "n8n", "n8nmcp",
                  "freescout", "drawio", "triggerdev", "speech",
                  "approvals", "project")
_CUSTOM_DIR = config.SMOLAGENTS_AGENTS_DIR / "custom"

_TEMPLATE = string.Template('''"""$description

Custom agent scaffolded by mcp-tools on $created. Safe to edit by hand.
Picked up by the manager after: docker compose -p smolagents restart
"""

from smolagents import ToolCallingAgent

from ..context import with_baseline
from ..model import get_model
from ..tools import get_domains_tools


def build_${name}_agent() -> ToolCallingAgent:
    tools = get_domains_tools(*$domains)
    return ToolCallingAgent(
        name="$name",
        description="$description",
        model=get_model("$model_role"),
        tools=tools,
        instructions=with_baseline(
            $instructions
        ),
        max_steps=12,
    )
''')


@mcp.tool
def agent_list() -> str:
    """List the smolagents agent team (live roster with descriptions) plus
    any custom agents created via agent_create. Dispatch work to the team
    with agent_dispatch."""
    roster = jobs_store.load_roster()
    if roster:
        lines = [f"- {a.get('name')}: {a.get('description', '').strip()}"
                 for a in roster]
    else:
        lines = ["Built-in agents: manager, web_researcher, coder, ops, "
                 "writer, studio, auditor (live roster unavailable — is "
                 "smolagents running?)"]
    if _CUSTOM_DIR.is_dir():
        customs = sorted(p.stem for p in _CUSTOM_DIR.glob("*.py")
                         if p.stem != "__init__")
        lines.append("Custom agents: " + (", ".join(customs) if customs else "(none)"))
    else:
        lines.append("Custom agents: (none)")
    return "\n".join(lines)


@mcp.tool
def agent_read(name: str) -> str:
    """Return the source code of a custom agent for review."""
    if not _NAME_RE.match(name):
        return "ERROR: invalid agent name."
    path = _CUSTOM_DIR / f"{name}.py"
    if not path.is_file():
        return f"ERROR: no custom agent named '{name}'."
    return path.read_text()


def _do_agent_create(params: dict) -> str:
    _CUSTOM_DIR.mkdir(parents=True, exist_ok=True)
    init = _CUSTOM_DIR / "__init__.py"
    if not init.exists():
        init.write_text('"""Custom agents scaffolded via mcp-tools agent_create."""\n')

    path = _CUSTOM_DIR / f"{params['name']}.py"
    if path.exists():
        return (f"ERROR: custom agent '{params['name']}' already exists — "
                f"choose another name (overwriting is not allowed).")

    instructions_literal = repr(params["instructions"] or
                                f"You are the {params['name']} agent. "
                                f"{params['description']}")
    source = _TEMPLATE.substitute(
        name=params["name"],
        description=params["description"].replace('"', "'"),
        domains=repr(list(params["tool_domains"])),
        model_role=params["model_role"],
        instructions=instructions_literal,
        created=date.today().isoformat(),
    )
    path.write_text(source)
    return (f"OBJECT_ID={params['name']}\n"
            f"Created custom agent '{params['name']}' at agents/custom/{params['name']}.py "
            f"with tool domains {params['tool_domains']}. It becomes available "
            f"after the smolagents container restarts: "
            f"docker compose -p smolagents restart")


policy.register_executor("agents", "agent_create", _do_agent_create)


@mcp.tool
def agent_create(name: str, description: str, tool_domains: list[str],
                 model_role: str = "general", instructions: str = "") -> str:
    """WRITE ACTION — scaffolds a new smolagents agent module from a fixed
    template. name: snake_case, 3-31 chars. tool_domains: which MCP tool
    domains it gets (web, outline, inventree, plane, n8n, n8nmcp,
    freescout, drawio, triggerdev, speech, approvals, project). model_role: 'general' or
    'coding'. The file is created in the repo working tree for the user to
    review; the user is notified with a summary.
    Preconditions: name is snake_case, non-reserved; tool_domains all valid.
    Effects: new file smolagents/agents/custom/<name>.py (live after the
    smolagents container restarts); user notified.
    Failure modes: returns 'ERROR: ...' on bad name/domains/role or when the
    agents directory is not mounted; nothing is written on error."""
    if not _NAME_RE.match(name):
        return "ERROR: name must match ^[a-z][a-z0-9_]{2,30}$ (snake_case)."
    if name in ("manager", "web_researcher", "researcher", "coder", "ops",
                "writer", "studio", "auditor", "maintainer", "custom",
                "entrepreneur", "critic", "monitor"):
        return f"ERROR: '{name}' is reserved."
    bad = [d for d in tool_domains if d not in _VALID_DOMAINS]
    if bad:
        return f"ERROR: unknown tool domains {bad}; valid: {list(_VALID_DOMAINS)}."
    if model_role not in ("general", "coding"):
        return "ERROR: model_role must be 'general' or 'coding'."
    if not config.SMOLAGENTS_AGENTS_DIR.is_dir():
        return ("ERROR: the smolagents agents directory is not mounted — "
                "is mcp-tools running with its default volumes?")
    return policy.apply_policy(
        domain="agents", tool="agent_create", action_kind="create",
        summary=f"Scaffold new smolagents agent '{name}' ({model_role}) "
                f"with domains {tool_domains}",
        params={"name": name, "description": description,
                "tool_domains": tool_domains, "model_role": model_role,
                "instructions": instructions},
        changes=[f"New file smolagents/agents/custom/{name}.py"],
        created_object_id_from_result=True)


# ── Background job dispatch ────────────────────────────────────────────────────

_ENUMS = {"quality": ("standard", "high"),
          "audit": ("auto", "always", "never"),
          "urgency": ("low", "normal", "high")}


def _do_agent_dispatch(params: dict) -> str:
    job = jobs_store.create_job(params["brief"], source=params["source"],
                                parent_job_id=params.get("parent_job_id", ""))
    return (f"OBJECT_ID={job['id']}\n"
            f"JOB #{job['id']} queued. It runs in the background (typically "
            f"minutes; long jobs run in segments). Check progress with "
            f"agent_job_status('{job['id']}'); the finished report and any "
            f"needs-attention items appear in the task inbox at "
            f"{config.MCPTOOLS_PUBLIC_URL}/inbox and trigger a notification.")


policy.register_executor("agents", "agent_dispatch", _do_agent_dispatch)


@mcp.tool
def agent_dispatch(objective: str, deliverables: list[str],
                   audience: str = "", constraints: list[str] | None = None,
                   resources: list[str] | None = None,
                   quality: str = "standard", audit: str = "auto",
                   urgency: str = "normal", context: str = "",
                   parent_job_id: str = "", project: str = "") -> str:
    """WRITE ACTION — queue a background task for the local agent team
    (manager + specialists: research, coding, business ops, writing, media
    creation). Returns 'JOB #<id> queued' immediately; the job runs for
    minutes and its report lands in the task inbox. Refine the task with
    the user FIRST — a good brief has a concrete objective, explicit
    deliverables, the audience, constraints, and all needed source material
    in context/resources (the team cannot ask the user questions mid-run).
    audit: 'auto' (manager audits high-stakes outputs), 'always', or
    'never'. quality: 'standard' or 'high'. If the job later reports
    needs_clarification, answer its questions and dispatch a NEW job with
    parent_job_id set to the old id. project: name of a registered project
    (see the project domain) if this job implements an already-approved
    solution there. context carries SOURCE MATERIAL and domain constraints
    only — never operating-procedure overrides for the team (output-format
    protocols, 'do not write code', file-workflow rules): the team's
    internal procedure already handles state files and output shape, and
    contradicting it degrades every step of the job. The user is notified
    with a summary.
    Preconditions: concrete objective and >=1 explicit deliverable; all
    source material in context/resources; job queue mounted.
    Effects: queues ONE unattended background job (minutes of model time,
    jobs run one at a time); report lands in the inbox + notification.
    Failure modes: 'ERROR: ...' on empty/invalid fields or unmounted queue
    (nothing queued); the job itself may later end failed or
    needs_clarification — check agent_job_status, never re-dispatch blindly."""
    if not objective.strip():
        return "ERROR: objective is empty — refine the task with the user first."
    # A caller passing a single string instead of a list is a common mistake
    # (str is itself iterable) — without this it silently explodes into one
    # list entry per character, corrupting the brief the manager sees.
    if isinstance(deliverables, str):
        deliverables = [deliverables]
    if isinstance(constraints, str):
        constraints = [constraints]
    if isinstance(resources, str):
        resources = [resources]
    deliverables = [d for d in (deliverables or []) if d.strip()]
    if not deliverables:
        return ("ERROR: at least one explicit deliverable is required "
                "(what artifact should exist when the job is done?).")
    for field, value in (("quality", quality), ("audit", audit),
                         ("urgency", urgency)):
        if value not in _ENUMS[field]:
            return f"ERROR: {field} must be one of {_ENUMS[field]}."
    if not jobs_store.available():
        return ("ERROR: the agent job queue is not mounted — is mcp-tools "
                "running with its default volumes (and smolagents started)?")
    brief = {"objective": objective, "deliverables": deliverables,
             "audience": audience, "constraints": constraints or [],
             "resources": resources or [], "quality": quality,
             "audit": audit, "urgency": urgency, "context": context,
             "project": project}
    return policy.apply_policy(
        domain="agents", tool="agent_dispatch", action_kind="create",
        summary=f"Dispatch agent job: {objective[:100]}",
        params={"brief": brief, "source": "mcp",
                "parent_job_id": parent_job_id},
        changes=[f"New background agent job: {objective[:100]}"],
        created_object_id_from_result=True)


def _job_summary_line(job: dict) -> str:
    brief = job.get("brief", {})
    flags = (job.get("health") or {}).get("flags") or []
    return (f"{job['id']} [{job.get('status')}] "
            f"{brief.get('objective', '')[:80]} "
            f"(created {job.get('created_at')}, segments {job.get('segments', 1)})"
            + (f" HEALTH FLAGS: {', '.join(flags)}" if flags else ""))


@mcp.tool
def agent_job_status(job_id: str) -> str:
    """Status of a background agent job: queued, running (with liveness),
    or its outcome. If the status is needs_clarification, relay the
    questions to the user and dispatch a new job with parent_job_id."""
    job = jobs_store.get_job(job_id)
    if job is None:
        return f"ERROR: no job named '{job_id}'."
    lines = [_job_summary_line(job)]
    report = job.get("report") or {}
    if job.get("status") == "running" and job.get("heartbeat_ts"):
        lines.append(f"Last activity {int(time.time() - job['heartbeat_ts'])}s ago.")
    if report.get("summary"):
        lines.append(f"Summary: {report['summary'][:500]}")
    if report.get("questions"):
        lines.append("Questions for the user: " + "; ".join(report["questions"]))
    if job.get("error"):
        lines.append(f"Error: {job['error']}")
    if (job.get("health") or {}).get("flags"):
        lines.append("Health flags (automated checks on what the run actually did; "
                     "tell the user, don't treat the report as verified): "
                     + ", ".join(job["health"]["flags"]))
    lines.append(f"Full report: agent_job_result('{job_id}') · inbox: "
                 f"{config.MCPTOOLS_PUBLIC_URL}/inbox")
    return "\n".join(lines)


@mcp.tool
def agent_job_result(job_id: str) -> str:
    """Full report of a finished background agent job: summary,
    deliverables with locations, audit record, attention items."""
    job = jobs_store.get_job(job_id)
    if job is None:
        return f"ERROR: no job named '{job_id}'."
    if job.get("status") in ("queued", "running"):
        return (f"Job {job_id} is still {job['status']} — check back with "
                f"agent_job_status('{job_id}').")
    report = job.get("report") or {"summary": job.get("error", "(no report)")}
    return json.dumps({"id": job["id"], "status": job["status"],
                       "segments": job.get("segments", 1),
                       "report": report, "error": job.get("error"),
                       "health": job.get("health")},
                      indent=1, ensure_ascii=False)


@mcp.tool
def agent_jobs_list(status: str = "") -> str:
    """Recent background agent jobs, newest first. status filters to one of:
    queued, running, completed, needs_clarification, needs_attention,
    failed, cancelled. Empty lists everything."""
    if not jobs_store.available():
        return "ERROR: the agent job queue is not mounted."
    jobs = jobs_store.list_jobs(status=status)
    if not jobs:
        return "No jobs" + (f" with status '{status}'." if status else " yet.")
    return "\n".join(_job_summary_line(j) for j in jobs)


@mcp.tool
def agent_job_history(days: int = 7, status: str = "") -> str:
    """Background jobs from the last N days, compact table for spotting
    patterns (recurring failures, attention items, segments running long) —
    use this instead of agent_jobs_list when reviewing stack performance,
    since it's bounded to a recency window instead of a flat count."""
    if not jobs_store.available():
        return "ERROR: the agent job queue is not mounted."
    cutoff = datetime.now(timezone.utc) - timedelta(days=max(1, days))
    jobs = []
    for job in jobs_store.list_jobs(status=status, limit=1000):
        try:
            created = datetime.strptime(job.get("created_at", ""), "%Y-%m-%dT%H:%M:%S%z")
        except ValueError:
            continue
        if created >= cutoff:
            jobs.append(job)
    if not jobs:
        return f"No jobs in the last {days} day(s)" + (f" with status '{status}'." if status else ".")
    return "\n".join(_job_summary_line(j) for j in jobs)


# ── Self-improvement loop: propose_code_change ──────────────────────────────────
# Deliberately no file-path allowlist: gating on human approval at /approvals
# is the safety boundary here, not a path restriction (see the plan behind
# this feature). The exclusions below are a different, narrower class of
# thing — confidentiality (.env) and integrity of non-source content
# (data/, .git/) that approval-gating doesn't protect against, since the
# diff itself would already expose secrets or corrupt binary content before
# a human ever gets to click reject.

_EXCLUDED_PARTS = {".git", "data"}


def _resolve_repo_path(file_path: str) -> Path | str:
    """Returns the resolved absolute path, or an ERROR string."""
    root = config.REPO_ROOT.resolve()
    candidate = (root / file_path).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return "ERROR: file_path escapes the repository root."
    name = candidate.name
    if name == ".env" or name.startswith(".env."):
        return ("ERROR: .env files are off-limits — they hold live secrets "
                "that would be exposed in the diff/approval UI. Edit them "
                "by hand.")
    if _EXCLUDED_PARTS & set(candidate.relative_to(root).parts[:-1]):
        return "ERROR: paths under .git/ or a data/ directory are off-limits (runtime/VCS content, not source)."
    if (refusal := _protected_reason(root, candidate.relative_to(root).as_posix())):
        return refusal
    return candidate


def _protected_reason(root: Path, rel: str) -> str | None:
    """None if rel (repo-relative, resolved) may be proposed, else the refusal.

    PROTECTED_PATHS at the repo root lists what judges, limits or directs the
    agents (evals, write policy, gates, Docker-socket services, CI). The
    redeploy service enforces the same list; this early check just saves a
    proposal that could never be applied. Missing list → refuse everything."""
    try:
        lines = (root / "PROTECTED_PATHS").read_text().splitlines()
    except OSError:
        return ("ERROR: PROTECTED_PATHS is missing from the repo root, so no code "
                "change can be proposed (fails closed). Tell the owner.")
    for entry in (ln.strip() for ln in lines):
        if not entry or entry.startswith("#"):
            continue
        if rel == entry.rstrip("/") or (entry.endswith("/") and rel.startswith(entry)):
            return (f"ERROR: {rel} is protected (PROTECTED_PATHS: '{entry}') — agents "
                    f"never change what judges, limits or directs them. Describe the "
                    f"change and its evidence in your report for the owner instead.")
    return None


def _read_text_or_empty(path: Path) -> str | None:
    """None if the file exists but isn't valid UTF-8 text (binary)."""
    if not path.is_file():
        return ""
    try:
        return path.read_text()
    except (UnicodeDecodeError, OSError):
        return None


_SERVICE_BY_PREFIX = {"smolagents/": "smolagents", "mcp-tools/": "mcp-tools"}


def _do_propose_code_change(params: dict) -> str:
    # params round-trips through JSON (pending actions are persisted to disk
    # between proposal and approval) — recompute the path rather than trust
    # a stored Path object, which would come back as a plain string.
    old_content = params["old_content"]
    new_content = params["new_content"]
    service = next((svc for prefix, svc in _SERVICE_BY_PREFIX.items()
                    if params["file_path"].startswith(prefix)), "")
    try:
        resp = httpx.post(
            f"{config.REDEPLOY_URL}/restart",
            json={"service": service, "file_path": params["file_path"],
                  "new_content": new_content, "old_content": old_content},
            headers={"X-Redeploy-Token": config.REDEPLOY_TOKEN},
            timeout=10.0)
    except httpx.HTTPError as exc:
        return (f"ERROR: could not reach the redeploy service ({exc}) — "
                f"is redeploy/start.sh running? The file was NOT written.")
    if resp.status_code >= 400:
        return f"ERROR: redeploy service returned {resp.status_code}: {resp.text[:300]}"
    return (f"Change accepted for {params['file_path']}"
            + (f"; '{service}' is restarting in the background" if service else "")
            + ". Outcome (healthy or auto-reverted) will appear in "
              f"{config.MCPTOOLS_PUBLIC_URL}/approvals and via notification shortly.")


policy.register_executor("agents", "propose_code_change", _do_propose_code_change)


@mcp.tool
def propose_code_change(file_path: str, new_content: str, rationale: str) -> str:
    """WRITE ACTION — propose an edit to any file in the repository as a
    human-reviewed diff. Nothing is written until the user approves it at
    the approvals page. file_path: relative to the repo root (e.g.
    'smolagents/agents/manager.py'). new_content: the FULL new file
    content, not a patch. rationale: why this change — cite specific job
    ids or evidence, not vague impressions. On approval the file is
    written and, if it's under smolagents/ or mcp-tools/, the affected
    container restarts automatically; if it fails its health check the
    change is reverted and restarted again automatically. .env files,
    anything under .git/ or a data/ directory, and the paths listed in
    PROTECTED_PATHS (evals, write policy, gates, CI) cannot be targeted.
    Preconditions: path inside the repo and not excluded; existing file is
    UTF-8 text; for .py files new_content must parse (checked with ast).
    Effects: queues a human-gated diff at /approvals; on approval the file
    is written and the owning container restarts (auto-revert if unhealthy).
    Failure modes: 'ERROR: ...' pre-queue on path/syntax/binary violations;
    post-approval health failure notifies with the container log tail and
    the file reverted — read that tail before proposing a fix."""
    resolved = _resolve_repo_path(file_path)
    if isinstance(resolved, str):
        return resolved
    if resolved.suffix == ".py":
        try:
            ast.parse(new_content)
        except SyntaxError as exc:
            return (f"ERROR: new_content is not valid Python — {exc} — fix the "
                    f"syntax before proposing this change. Rejected before "
                    f"reaching the approval queue.")
    old_content = _read_text_or_empty(resolved)
    if old_content is None:
        return "ERROR: existing file is not valid UTF-8 text — binary files cannot be targeted."
    if "\x00" in new_content:
        return "ERROR: new_content contains a null byte — binary content cannot be proposed."
    diff = policy.make_diff(old_content, new_content, file_path)
    return policy.apply_policy(
        domain="agents", tool="propose_code_change", action_kind="update",
        target_id=file_path,
        summary=f"Propose code change: {file_path} — {rationale[:150]}",
        params={"file_path": file_path, "old_content": old_content,
                "new_content": new_content},
        changes=[rationale], diff=diff)
