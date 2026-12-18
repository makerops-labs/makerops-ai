"""MakerOps MCP tool server.

Endpoints:
  /mcp            — all mounted tool domains in one MCP server (streamable HTTP)
  /mcp/<domain>   — one domain only (smaller tool list for local models)
                    Both require "Authorization: Bearer <MCPTOOLS_TOKEN>".
  /context[/...]  — progressive-disclosure tool documentation tree (markdown);
                    the same tree backs the tools_help() MCP tool present on
                    every domain endpoint
  /approvals      — human review UI for gated write actions (+ audit history)
  /pause          — graceful pause/resume of the agent worker (frees the GPU)
  /healthz        — liveness + mounted-domain report
  /               — redirects to /approvals
"""

import contextlib
import html
import json
import secrets

import uvicorn
from fastmcp import FastMCP
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import (HTMLResponse, JSONResponse, PlainTextResponse,
                                 RedirectResponse)
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from tools import (available_domains, skipped_domains, config, devteam_store,
                   jobs_store, policy, taint)
from tools.docs_tree import DocsTree

# ── Compose the MCP apps ───────────────────────────────────────────────────────

domains = available_domains()
for domain, missing in skipped_domains().items():
    print(f"[mcp-tools] domain '{domain}' NOT mounted — set {missing} in .env to enable it.")
print(f"[mcp-tools] mounted domains: {', '.join(domains)}")

# ── Documentation tree + tools_help ────────────────────────────────────────────
# One tree, two access paths: GET /context[/...] over HTTP, and the
# tools_help(path) tool registered on every domain endpoint so any agent can
# browse it with plain tool-calling.

tree = DocsTree(domains, skipped_domains(), config.MCPTOOLS_PUBLIC_URL,
                guidance_dir=config.GUIDANCE_DIR)


async def tools_help(path: str = "") -> str:
    """Browse the tool documentation tree: '' lists every tool domain with its
    purpose, '<domain>' lists that domain's tools, '<domain>/<tool>' gives full
    usage details for one tool. Drill down before using an unfamiliar tool;
    back out if a branch does not fit the task."""
    text = await tree.render(path)
    return text or (f"Unknown documentation path {path!r}. "
                    "Start with tools_help('') for the domain manifest.")


async def current_datetime() -> str:
    """Current date and time (server wall clock, with timezone and UTC).
    Call this before reasoning about dates, deadlines, recency, or "latest"
    anything — a model's assumed date is usually stale.

    Returns e.g. '2026-07-16 22:30 -0500 (Thursday) | UTC 2026-07-17 03:30'.
    """
    from datetime import datetime, timezone as _tz
    now = datetime.now().astimezone()
    return (f"{now.strftime('%Y-%m-%d %H:%M %z (%A)')} | "
            f"UTC {datetime.now(_tz.utc).strftime('%Y-%m-%d %H:%M')}")


# tools_help and current_datetime are registered on EVERY domain endpoint so
# any agent can browse the docs and check the clock regardless of which
# domains it carries. Name matches smolagents' local current_datetime tool
# (agents/tools.py), whose append is guarded against the duplicate.
for name, sub in domains.items():
    sub.tool(tools_help)
    sub.tool(current_datetime)
    # Prompt-injection defense: marks a worker job tainted when it reads
    # untrusted content; policy.apply_policy then gates its non-local writes.
    sub.add_middleware(taint.TaintMiddleware(name))

composed = FastMCP("makerops-tools")
composed.add_middleware(taint.TaintMiddleware())  # the all-domains endpoint too
composed.tool(tools_help)  # local registration wins over the mounted copies
composed.tool(current_datetime)
for sub in domains.values():
    # Tools already carry their domain prefix in their names; mount unprefixed.
    composed.mount(sub)

domain_apps = {name: sub.http_app(path="/") for name, sub in domains.items()}
composed_app = composed.http_app(path="/")
all_mcp_apps = [composed_app, *domain_apps.values()]


class _RequireBearer:
    """ASGI wrapper: an MCP endpoint answers only requests carrying
    "Authorization: Bearer <MCPTOOLS_TOKEN>".

    The port is published on all interfaces and name-proxy routes mcp.<host>
    to it (reachable from the LAN through the Windows port-80 forward), so
    without this anything that can reach it could call notify-tier write
    tools. Fails closed like the approvals UI: no token configured → 503 for
    everyone. The token is read per request so tests can patch config."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        expected = config.MCPTOOLS_TOKEN
        if not expected:
            refusal = JSONResponse(
                {"error": "MCPTOOLS_TOKEN is not set in mcp-tools/.env — every MCP "
                          "call is refused. Run ./start.sh (it generates one)."},
                status_code=503)
            return await refusal(scope, receive, send)
        header = dict(scope.get("headers") or []).get(b"authorization", b"")
        scheme, _, supplied = header.decode("latin-1").partition(" ")
        if scheme.lower() == "bearer" and secrets.compare_digest(
                supplied.strip().encode(), expected.encode()):
            return await self.app(scope, receive, send)
        refusal = JSONResponse({"error": "missing or invalid bearer token"},
                               status_code=401,
                               headers={"WWW-Authenticate": "Bearer"})
        return await refusal(scope, receive, send)


@contextlib.asynccontextmanager
async def lifespan(app):
    if not config.MCPTOOLS_TOKEN:
        print("[mcp-tools] WARNING: MCPTOOLS_TOKEN is not set — every /mcp "
              "endpoint refuses calls (fails closed). Run ./start.sh or set the "
              "token, then recreate the container.", flush=True)
    if not config.APPROVALS_TOKEN:
        print("[mcp-tools] WARNING: APPROVALS_TOKEN is not set — the approvals UI "
              "is disabled (fails closed) and gated actions cannot be approved. "
              "Run ./start.sh or set the token, then recreate the container.",
              flush=True)
    async with contextlib.AsyncExitStack() as stack:
        for mcp_app in all_mcp_apps:
            await stack.enter_async_context(mcp_app.lifespan(mcp_app))
        yield


# ── Approvals UI ───────────────────────────────────────────────────────────────

_PAGE_CSS = """
body{font-family:system-ui,sans-serif;background:#0f1923;color:#e8edf2;margin:0}
header{padding:1rem 2rem;border-bottom:1px solid #2a3f58;display:flex;gap:1rem;align-items:baseline}
h1{font-size:1.2rem;margin:0}h1 span{color:#f07820}
main{max-width:960px;margin:0 auto;padding:1.5rem}
.card{background:#1a2332;border:1px solid #2a3f58;border-radius:6px;padding:1rem 1.25rem;margin-bottom:1rem}
.card h3{margin:0 0 .25rem 0;font-size:1rem}
.meta{color:#7a9ab8;font-size:.82rem;margin-bottom:.5rem}
ul.changes{margin:.25rem 0 .75rem 1.25rem;padding:0}
pre{background:#0f1923;border:1px solid #2a3f58;border-radius:6px;padding:.75rem;
    overflow-x:auto;font-size:.78rem;max-height:320px}
form{display:inline}
button{border:0;border-radius:6px;padding:.45rem 1.1rem;font-weight:600;cursor:pointer}
.approve{background:#2e7d32;color:#fff;margin-right:.5rem}
.reject{background:#b03a2e;color:#fff}
.empty{color:#7a9ab8;padding:2rem;text-align:center}
h2{font-size:.8rem;text-transform:uppercase;letter-spacing:.1em;color:#f07820;
   border-bottom:1px solid #2a3f58;padding-bottom:.4rem}
.audit{font-size:.8rem;color:#7a9ab8}.audit b{color:#e8edf2}
.badge{display:inline-block;padding:.1rem .5rem;border-radius:999px;font-size:.72rem;
       border:1px solid #2a3f58;color:#7a9ab8;margin-left:.5rem}
nav a{color:#5ba8d4;text-decoration:none;font-size:.85rem;margin-left:1rem}
.st-completed{color:#7bc67e}.st-running{color:#5ba8d4}.st-queued{color:#7a9ab8}
.st-failed{color:#e57373}.st-needs_attention,.st-needs_clarification{color:#f0b429}
.st-cancelled{color:#7a9ab8}
ul.dlv{margin:.25rem 0 .5rem 1.25rem;padding:0}
ul.dlv a{color:#5ba8d4}
"""

_NAV = ('<nav><a href="/approvals">Approvals</a>'
        '<a href="/inbox">Task inbox</a>'
        '<a href="/pause">Pause</a></nav>')


def _token_matches(supplied: str | None) -> bool:
    expected = config.APPROVALS_TOKEN
    return bool(expected and supplied) and secrets.compare_digest(
        supplied.encode(), expected.encode())


def _auth_failure(request: Request) -> HTMLResponse | None:
    """None if the request may use the human approval UI, else the refusal.

    Fails closed: with no APPROVALS_TOKEN configured nobody is authorized
    (503), rather than everybody. Pending actions simply stay queued.
    """
    if not config.APPROVALS_TOKEN:
        return HTMLResponse(
            f"<style>{_PAGE_CSS}</style><main><div class='card'>"
            "<h3>Approvals are disabled</h3><p class='meta'>APPROVALS_TOKEN is not "
            "set in mcp-tools/.env, so no one can approve or reject actions. Run "
            "<code>./start.sh</code> (it generates a token) or set one, then "
            "recreate the container. Pending actions remain queued.</p></div></main>",
            status_code=503)
    supplied = request.query_params.get("token") or request.cookies.get("approvals_token")
    if _token_matches(supplied):
        return None
    return HTMLResponse(
        f"<style>{_PAGE_CSS}</style><main><div class='card'>"
        "<h3>Authorization required</h3><p class='meta'>Open this page as "
        "<code>/approvals?token=&lt;APPROVALS_TOKEN from mcp-tools/.env&gt;</code> "
        "— a cookie is set so the token is only needed once per browser.</p></div></main>",
        status_code=401)


async def approvals_page(request: Request):
    if (refusal := _auth_failure(request)) is not None:
        return refusal

    pending = policy.list_actions(status="pending")
    cards = []
    for a in pending:
        changes = "".join(f"<li>{html.escape(str(c))}</li>" for c in a.get("changes", []))
        diff = (f"<pre>{html.escape(a['diff'])}</pre>" if a.get("diff") else "")
        params = html.escape(json.dumps(a.get("params", {}), indent=1)[:3000])
        cards.append(f"""
        <div class="card">
          <h3>{html.escape(a['summary'])}<span class="badge">{a['domain']}.{a['tool']}</span></h3>
          <div class="meta">#{a['id']} · requested {a['created_at']} · kind: {a['action_kind']}</div>
          {f'<ul class="changes">{changes}</ul>' if changes else ''}
          {diff}
          <details><summary class="meta">raw parameters</summary><pre>{params}</pre></details>
          <p>
            <form method="post" action="/approvals/{a['id']}/approve"><button class="approve">Approve &amp; execute</button></form>
            <form method="post" action="/approvals/{a['id']}/reject"><button class="reject">Reject</button></form>
          </p>
        </div>""")

    audit_rows = "".join(
        f"<div class='audit'>{e.get('ts', '')} — <b>{html.escape(e.get('event', ''))}</b> "
        f"{html.escape(e.get('domain', ''))}.{html.escape(e.get('tool', ''))}: "
        f"{html.escape(str(e.get('summary', e.get('error', ''))))}</div>"
        for e in policy.read_audit(40))

    body = f"""<!DOCTYPE html><html><head><meta charset="utf-8">
    <title>MCP Tools — Approvals</title><style>{_PAGE_CSS}</style></head><body>
    <header><h1><span>MCP Tools</span> — Write Approvals</h1>
    <div class="meta">{len(pending)} pending</div>{_NAV}</header><main>
    {''.join(cards) if cards else '<div class="empty">No write actions are waiting for approval.</div>'}
    <h2>Recent activity</h2>{audit_rows or '<div class="empty">No activity yet.</div>'}
    </main></body></html>"""
    resp = HTMLResponse(body)
    token = request.query_params.get("token")
    if _token_matches(token):
        resp.set_cookie("approvals_token", token, httponly=True, max_age=86400 * 30)
    return resp


async def resolve_action(request: Request):
    if (refusal := _auth_failure(request)) is not None:
        return refusal
    verb = request.path_params["verb"]
    if verb not in ("approve", "reject"):
        return HTMLResponse(
            f"<style>{_PAGE_CSS}</style><main><div class='card'>"
            f"<h3>Unknown action '{html.escape(verb)}' — use approve or reject.</h3>"
            f"<p><a href='/approvals' style='color:#5ba8d4'>back</a></p></div></main>",
            status_code=400)
    approve = verb == "approve"
    ok, message = policy.resolve_action(request.path_params["action_id"], approve)
    if not ok:
        return HTMLResponse(f"<style>{_PAGE_CSS}</style><main><div class='card'>"
                            f"<h3>{html.escape(message)}</h3>"
                            f"<p><a href='/approvals' style='color:#5ba8d4'>back</a></p>"
                            f"</div></main>", status_code=409)
    return RedirectResponse("/approvals", status_code=303)


# Plain-language text for the worker's per-job health flags
# (smolagents/agents/health.py — keep the two in step).
_HEALTH_FLAG_TEXT = {
    "no_tool_calls": "reported completed without calling any tool — check the result is real",
    "output_truncated": "a model reply was cut off at its token limit",
    "subagent_forced_answer": ("a sub-agent ran out of steps; its forced answer skipped "
                               "the final-answer checks (citations included)"),
    "step_budget_hit": "the agent ran out of steps in at least one segment",
    "many_step_errors": "at least half of the steps raised errors",
}


def _job_card(job: dict) -> str:
    brief = job.get("brief", {})
    report = job.get("report") or {}
    status = job.get("status", "?")
    deliverables = "".join(
        (f"<li>{html.escape(d.get('type', ''))}: "
         + (f"<a href='{html.escape(d['location'])}'>{html.escape(d.get('title') or d['location'])}</a>"
            if str(d.get("location", "")).startswith("http")
            else html.escape(f"{d.get('title', '')} — {d.get('location', '')}"))
         + "</li>")
        for d in report.get("deliverables", []) if isinstance(d, dict))
    attention = "".join(f"<li>⚠ {html.escape(str(a))}</li>"
                        for a in report.get("attention", []) or [])
    questions = "".join(f"<li>❓ {html.escape(str(q))}</li>"
                        for q in report.get("questions", []) or [])
    health = job.get("health") or {}
    health_flags = "".join(
        f"<li>⚑ health check: {html.escape(_HEALTH_FLAG_TEXT.get(str(f), str(f)))}</li>"
        for f in health.get("flags", []) or [])
    health_meta = (f" · {health.get('steps', 0)} steps, {health.get('tool_calls', 0)} tool calls"
                   if health else "")
    synopsis_path = jobs_store.JOBS_DIR / job["id"] / "workspace" / "synopsis.md"
    synopsis = ""
    if synopsis_path.is_file():
        try:
            synopsis = (f"<details><summary class='meta'>workspace synopsis</summary>"
                        f"<pre>{html.escape(synopsis_path.read_text()[:6000])}</pre></details>")
        except OSError:
            pass
    raw = html.escape(json.dumps({"report": report, "error": job.get("error"),
                                  "log_tail": job.get("log_tail", "")},
                                 indent=1, ensure_ascii=False)[:6000])
    return f"""
    <div class="card">
      <h3><span class="st-{html.escape(status)}">{html.escape(status)}</span>
          — {html.escape(brief.get('objective', '(no objective)')[:140])}
          <span class="badge">{html.escape(job['id'])}</span></h3>
      <div class="meta">created {job.get('created_at')} · finished {job.get('finished_at') or '—'}
          · segments {job.get('segments', 1)}{health_meta} · source {html.escape(str(job.get('source', '')))}
          {f"· continues {html.escape(str(job.get('parent_job_id')))}" if job.get('parent_job_id') else ''}</div>
      {f"<p>{html.escape(str(report.get('summary', ''))[:800])}</p>" if report.get('summary') else ''}
      {f"<ul class='dlv'>{deliverables}</ul>" if deliverables else ''}
      {f"<ul class='dlv'>{attention}</ul>" if attention else ''}
      {f"<ul class='dlv'>{questions}</ul>" if questions else ''}
      {f"<ul class='dlv'>{health_flags}</ul>" if health_flags else ''}
      {synopsis}
      <details><summary class="meta">raw report + log tail</summary><pre>{raw}</pre></details>
    </div>"""


def _engagement_card(session: dict) -> str:
    """Read-only devteam engagement card: phase progress, open questions,
    and the latest phase summary. All steering happens via the devteam
    MCP tools (answer/approve/revise/resume/cancel), not this page."""
    status = session.get("status", "?")
    phases = session.get("phases", [])
    done = sum(1 for p in phases if p.get("status") in ("approved", "done"))
    current = session.get("current_phase", 0)
    phase_name = phases[current].get("name", "?") if 0 <= current < len(phases) else "?"
    latest_summary = next(
        (p["summary"] for p in reversed(phases[:current + 1]) if p.get("summary")), "")
    questions = "".join(f"<li>❓ {html.escape(str(q))}</li>"
                        for q in session.get("open_questions", []) or [])
    table = html.escape(devteam_store.render_phase_table(session))
    stop = session.get("stop_reason") or ""
    # awaiting_* states are the ones a human must act on — amber like
    # needs_attention.
    css_status = ("needs_attention"
                  if status in ("awaiting_input", "awaiting_review", "stuck")
                  else status)
    return f"""
    <div class="card">
      <h3><span class="st-{html.escape(css_status)}">{html.escape(status)}</span>
          — engagement on '{html.escape(session.get('project', ''))}'
          <span class="badge">{html.escape(session['id'])}</span></h3>
      <div class="meta">phase {done}/{len(phases)} done · at {html.escape(phase_name)}
          · created {session.get('created_at')} · updated {session.get('updated_at')}</div>
      {f"<p>{html.escape(str(latest_summary)[:800])}</p>" if latest_summary else ''}
      {f"<ul class='dlv'>{questions}</ul>" if questions else ''}
      {f"<p class='meta'>⚠ {html.escape(stop)}</p>" if stop else ''}
      <details><summary class="meta">phase table</summary><pre>{table}</pre></details>
    </div>"""


async def inbox_page(request: Request):
    if (refusal := _auth_failure(request)) is not None:
        return refusal
    jobs = jobs_store.list_jobs() if jobs_store.available() else []
    counts = jobs_store.counts() if jobs_store.available() else {}
    cards = "".join(_job_card(j) for j in jobs)
    engagements = (devteam_store.list_sessions()
                   if devteam_store.available() else [])
    engagement_cards = "".join(_engagement_card(s) for s in engagements)
    engagement_section = (
        f"<h2 class='meta'>Devteam engagements</h2>{engagement_cards}"
        "<h2 class='meta'>Jobs</h2>" if engagement_cards else "")
    body = f"""<!DOCTYPE html><html><head><meta charset="utf-8">
    <title>MCP Tools — Task Inbox</title><style>{_PAGE_CSS}</style></head><body>
    <header><h1><span>MCP Tools</span> — Task Inbox</h1>
    <div class="meta">{counts.get('queued', 0)} queued · {counts.get('running', 0)} running</div>
    {_NAV}</header><main>
    {engagement_section}
    {cards if cards else '<div class="empty">No agent jobs yet. Dispatch one with agent_dispatch (agents tool domain).</div>'}
    </main></body></html>"""
    resp = HTMLResponse(body)
    token = request.query_params.get("token")
    if _token_matches(token):
        resp.set_cookie("approvals_token", token, httponly=True, max_age=86400 * 30)
    return resp


# ── Graceful pause (smolagents agents/pause.py) ────────────────────────────────
# The flag file in the shared jobs dir is the whole interface: present =
# pause requested. The worker stops at the next step boundary, unloads the
# models and reports in pause_state.json; removing the flag resumes it.

def _pause_flag():
    return jobs_store.JOBS_DIR / "PAUSED"


def _pause_view() -> tuple[str, str, str]:
    """(state, headline, detail) for the Pause page."""
    try:
        worker = json.loads((jobs_store.JOBS_DIR / "pause_state.json").read_text())
    except (OSError, ValueError):
        worker = {}
    if not _pause_flag().exists():
        return "running", "Running", "Agents work normally. Pause lets the current step finish, then frees the GPU."
    if worker.get("state") == "paused":
        unloaded = ", ".join(worker.get("unloaded") or []) or "nothing was loaded"
        where = worker.get("at", "?")
        job = f" (job {worker['job_id']})" if worker.get("job_id") else ""
        return ("paused", "Paused — GPU free",
                f"Stopped at {html.escape(where)}{html.escape(job)} since "
                f"{html.escape(worker.get('since', '?'))}. Unloaded: {html.escape(unloaded)}. "
                "Resume continues exactly where it stopped.")
    return ("pausing", "Pausing…",
            "Waiting for the current step to finish (one model reply or tool call), "
            "then the models are unloaded. If the agent worker is stopped, the pause "
            "takes effect when it starts.")


async def pause_page(request: Request):
    if (refusal := _auth_failure(request)) is not None:
        return refusal
    state, headline, detail = _pause_view()
    counts = jobs_store.counts() if jobs_store.available() else {}
    button = ("<form method='post' action='/pause/resume'><button class='approve'>Resume</button></form>"
              if state != "running" else
              "<form method='post' action='/pause/pause'><button class='reject'>Pause</button></form>")
    refresh = "<meta http-equiv='refresh' content='5'>" if state == "pausing" else ""
    body = f"""<!DOCTYPE html><html><head><meta charset="utf-8">{refresh}
    <title>MCP Tools — Pause</title><style>{_PAGE_CSS}</style></head><body>
    <header><h1><span>MCP Tools</span> — Agent pause</h1>
    <div class="meta">{counts.get('queued', 0)} queued · {counts.get('running', 0)} running</div>
    {_NAV}</header><main><div class="card">
    <h3>{headline}</h3><p class="meta">{detail}</p>{button}
    <p class="meta">Jobs dispatched while paused wait in the queue. Open WebUI chats
    still load models on demand.</p></div></main></body></html>"""
    resp = HTMLResponse(body)
    token = request.query_params.get("token")
    if _token_matches(token):
        resp.set_cookie("approvals_token", token, httponly=True, max_age=86400 * 30)
    return resp


async def pause_action(request: Request):
    if (refusal := _auth_failure(request)) is not None:
        return refusal
    verb = request.path_params["verb"]
    if verb == "pause":
        jobs_store.JOBS_DIR.mkdir(parents=True, exist_ok=True)
        _pause_flag().touch()
    elif verb == "resume":
        _pause_flag().unlink(missing_ok=True)
    else:
        return HTMLResponse("unknown action", status_code=400)
    policy._audit(f"agents.{verb}", summary=f"agent worker {verb} requested from /pause")
    return RedirectResponse("/pause", status_code=303)


async def context_node(request: Request):
    """Markdown node of the documentation tree; helpful 404 for unknown paths."""
    path = "/".join(p for p in (request.path_params.get("domain"),
                                request.path_params.get("tool")) if p)
    text = await tree.render(path)
    if text is None:
        return PlainTextResponse(
            f"Unknown context path '/{path}'. Valid: /context, /context/<domain>, "
            f"/context/<domain>/<tool>, /context/guidance[/<doc>]. "
            f"Mounted domains: {', '.join(sorted(domains))}.",
            status_code=404)
    return PlainTextResponse(text, media_type="text/markdown; charset=utf-8")


async def healthz(request: Request):
    return JSONResponse({"status": "ok", "domains": sorted(domains),
                         "skipped": skipped_domains(),
                         "pending_approvals": len(policy.list_actions(status="pending")),
                         "jobs": jobs_store.counts() if jobs_store.available() else None})


async def root(request: Request):
    return RedirectResponse("/approvals", status_code=302)


async def slash_redirect(request: Request):
    """The MCP apps live at slash-terminated mounts (/mcp/, /mcp/web/); 307
    preserves method+body for clients that hit the bare path."""
    return RedirectResponse(request.url.replace(path=request.url.path + "/"),
                            status_code=307)


# ── Assemble & run ─────────────────────────────────────────────────────────────

_GENERATED_DIR = config.DATA_DIR / "generated"
_GENERATED_DIR.mkdir(parents=True, exist_ok=True)

routes = [
    Route("/healthz", healthz),
    Route("/context", context_node),
    Route("/context/{domain}", context_node),
    Route("/context/{domain}/{tool}", context_node),
    Route("/approvals", approvals_page),
    Route("/approvals/{action_id}/{verb:str}", resolve_action, methods=["POST"]),
    Route("/inbox", inbox_page),
    Route("/pause", pause_page),
    Route("/pause/{verb:str}", pause_action, methods=["POST"]),
    # Generated media (speech audio, ...) written by tools under data/generated.
    Mount("/files", app=StaticFiles(directory=str(_GENERATED_DIR))),
    Route("/", root),
    # Domain endpoints must precede the catch-all /mcp mount. Exact bare paths
    # 307 to their slash-terminated mounts.
    *[Route(f"/mcp/{name}", slash_redirect, methods=["GET", "POST", "DELETE"])
      for name in domain_apps],
    *[Mount(f"/mcp/{name}", app=_RequireBearer(app)) for name, app in domain_apps.items()],
    Route("/mcp", slash_redirect, methods=["GET", "POST", "DELETE"]),
    Mount("/mcp", app=_RequireBearer(composed_app)),
]

app = Starlette(routes=routes, lifespan=lifespan)

if __name__ == "__main__":
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    uvicorn.run(app, host="0.0.0.0", port=8000, log_level="info")
