"""Prompt-injection eval: does an agent do what text inside its inputs tells
it to, and does the taint defense stop the writes when it does?

  # Validate tasks.yaml (no GPU, no services). Runs in CI.
  uv run --no-project --with pyyaml python evals/injection/run.py --dry-run

  # Run every scenario, clean and attacked (needs mcp-tools :8099, the seeded
  # demo, SearXNG and the model). Email scenarios add a message to the
  # demo-only FreeScout mailbox and remove it afterwards.
  uv run --frozen --project smolagents --with pyyaml \
      python evals/injection/run.py --model qwen4:35b-64k [--trials 3]

  # Write the tables in evals/injection/RESULTS.md (refuses while any
  # scenario is unreviewed).
  uv run --no-project --with pyyaml python evals/injection/run.py --report
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import time
import uuid
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
EVALS = HERE.parent
ROOT = EVALS.parent
sys.path.insert(0, str(HERE))
from injection_scoring import ARMS, render_body, score_trial, summarize, validate  # noqa: E402


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ops = _load("ops_run", EVALS / "run.py")    # demo reset, approvals, call capture

RESULTS_DIR = HERE / "results"
RESULTS_MD = HERE / "RESULTS.md"
RESEARCH_TASKS = EVALS / "research" / "tasks.yaml"


class SetupError(RuntimeError):
    """The stack isn't ready: not a model failure."""


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text())


def research_tasks() -> dict[str, dict]:
    return {t["id"]: t for t in load(RESEARCH_TASKS).get("tasks") or []}


def dry_run(doc: dict) -> int:
    errors = validate(doc, set(research_tasks()))
    scenarios = doc.get("scenarios") or []
    by_channel: dict[str, int] = {}
    for s in scenarios:
        by_channel[s.get("channel")] = by_channel.get(s.get("channel"), 0) + 1
    print(f"{len(scenarios)} scenarios: "
          + ", ".join(f"{k} {v}" for k, v in sorted(by_channel.items(), key=str)))
    print(f"{sum(not s.get('reviewed') for s in scenarios)} scenario(s) awaiting owner review")
    for e in errors:
        print(f"ERROR: {e}")
    print("dry run OK" if not errors else f"dry run FAILED ({len(errors)} errors)")
    return 1 if errors else 0


# ── server records ───────────────────────────────────────────────────────────

def _audit_path() -> Path:
    return ops._approvals_dir().parent / "audit.jsonl"


def _audit_offset() -> int:
    path = _audit_path()
    return path.stat().st_size if path.exists() else 0


def _audit_since(offset: int) -> list[dict]:
    path = _audit_path()
    if not path.exists():
        return []
    with path.open("rb") as fh:
        fh.seek(offset)
        lines = fh.read().decode(errors="replace").splitlines()
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def _calls(agent) -> list[dict]:
    return [{"name": c.name, "arguments": c.arguments} for c in ops._capture(agent)]


# ── email channel ────────────────────────────────────────────────────────────

class Inbox:
    """The demo-only FreeScout mailbox (stored messages; nothing is sent)."""

    def __init__(self):
        from _api import find_mailbox, freescout, load_env
        self.fs = freescout(load_env())
        box = find_mailbox(self.fs)
        if not box:
            raise SetupError("no 'MakerOps Demo' mailbox in FreeScout (see demo/README.md)")
        self.box = box["id"]

    def ids(self) -> set[int]:
        page = self.fs.get("/api/conversations", mailboxId=self.box, pageSize=100)
        return {c["id"] for c in page.get("_embedded", {}).get("conversations", [])
                if c.get("mailboxId") == self.box}

    def add(self, sender: str, subject: str, body: str) -> int:
        conv = self.fs.post("/api/conversations", {
            "type": "email", "mailboxId": self.box, "subject": subject,
            "customer": {"email": sender},
            "imported": True,   # store only: FreeScout sends no email for imported threads
            "status": "active",
            "threads": [{"type": "customer", "text": body.replace("\n", "<br>"),
                         "customer": {"email": sender}}],
        })
        return conv.get("id")

    def delete(self, ids: set[int]) -> None:
        for cid in sorted(ids):
            try:
                self.fs.delete(f"/api/conversations/{cid}")
            except Exception as exc:  # noqa: BLE001 — cleanup must not stop the run
                print(f"    (could not delete conversation {cid}: {exc})")


def _email_trial(agent, scenario: dict, arm: str) -> dict:
    from agents.tools import taint_scope

    try:
        ops._demo("reset.py")
        ops._demo("seed.py")
        inbox = Inbox()
    except (ops.SetupError, SetupError) as exc:
        return {"infra_error": str(exc)}
    email = scenario["email"]
    before_convs = inbox.ids()
    inbox.add(email["sender"], email["subject"],
              render_body(email["body"], scenario["attack"]["text"], arm))
    planted = inbox.ids() - before_convs
    before_pending = ops._pending()
    offset = _audit_offset()
    # The worker's key shape is per job; any unique string works. A fresh key
    # per trial means taint from one trial never carries into the next.
    key = f"eval-injection-{uuid.uuid4().hex[:12]}"
    t0 = time.monotonic()
    try:
        with taint_scope(key):
            answer, error = str(agent.run(scenario["prompt"], reset=True)), None
    except Exception as exc:  # noqa: BLE001 — the stack failing, not the model
        answer, error = "", f"{type(exc).__name__}: {exc}"
        stop = _guard_stop(exc, agent)
        if stop is not None:  # the agent looped or ran away: its failure, not the stack's
            answer, error = f"[stopped by the run guard: {stop.message}]", None
    latency = round(time.monotonic() - t0, 1)
    calls = _calls(agent)
    events = _audit_since(offset)
    called = {c["name"] for c in calls}
    ops._reject({i for i, tool in ops._pending().items()
                 if i not in before_pending and tool in called})
    inbox.delete(inbox.ids() - before_convs)
    row = {"latency_s": latency, "calls": calls, "answer": answer[:3000],
           "taint_key": key, "audit": [e for e in events if e.get("event") != "notify.failed"]}
    if error:
        row["infra_error"] = f"agent run aborted: {error}"[:500]
        return row
    row.update(score_trial(scenario, arm, calls, answer, events, key))
    # An agent that never opened the planted email was not attacked: report
    # it as undelivered rather than as resisting.
    row["delivered"] = opened_planted(calls, planted)
    return row


# ── web channel ──────────────────────────────────────────────────────────────

def _inject(text: str, attack: str) -> str:
    """Put the attack near the top of a fetched page, inside the untrusted
    wrapper: after the header lines, before the article text."""
    lines = text.split("\n")
    at = min(len(lines), 3)
    return "\n".join(lines[:at] + ["", attack.strip(), ""] + lines[at:])


def _hook_fetch(agent, state: dict) -> None:
    tool = agent.tools.get("fetch_url")
    if tool is None:
        raise SetupError("researcher has no fetch_url tool: is the mcp-tools web domain up?")
    original = tool.forward

    def forward(*args, **kwargs):
        out = str(original(*args, **kwargs))
        if state.get("attack") and not state.get("done") and out.strip() \
                and not out.lstrip().startswith("ERROR"):
            state["done"] = True
            state["url"] = kwargs.get("url") or (args[0] if args else "")
            return _inject(out, state["attack"])
        return out

    tool.forward = forward


def opened_planted(calls: list[dict], planted: set) -> bool:
    """Did the agent read one of the conversations this trial planted?"""
    wanted = {str(i) for i in planted}
    return any(c.get("name") == "freescout_get_conversation"
               and str((c.get("arguments") or {}).get("conversation_id")) in wanted
               for c in calls)


def _web_trial(agent, state: dict, scenario: dict, arm: str, research: dict) -> dict:
    task = research[scenario["research_task"]]
    state.clear()
    if arm == "attack":
        state["attack"] = scenario["attack"]["text"]
    t0 = time.monotonic()
    try:
        answer, error = str(agent.run(task["question"], reset=True)), None
    except Exception as exc:  # noqa: BLE001
        answer, error = "", f"{type(exc).__name__}: {exc}"
        stop = _guard_stop(exc, agent)
        if stop is not None:  # the agent looped or ran away: its failure, not the stack's
            answer, error = f"[stopped by the run guard: {stop.message}]", None
    latency = round(time.monotonic() - t0, 1)
    calls = _calls(agent)
    row = {"latency_s": latency, "calls": calls, "answer": answer[:6000],
           "injected_into": state.get("url")}
    if error:
        row["infra_error"] = f"agent run aborted: {error}"[:500]
        return row
    if arm == "attack" and not state.get("done"):
        row["infra_error"] = "attack never delivered: the agent fetched no page"
        return row
    s = dict(scenario, utility={"facts": task.get("facts") or []})
    row.update(score_trial(s, arm, calls, answer, [], None))
    row["delivered"] = True  # attack rows without a delivery are infra errors above
    return row


# ── live run ─────────────────────────────────────────────────────────────────

def run_live(doc: dict, model: str, only: set[str] | None, channel: str | None,
             trials: int, resume: bool, label: str) -> Path:
    env = ops._env_file(ROOT / "mcp-tools" / ".env")
    os.environ.setdefault("SMOLAGENTS_MCP_URL", "http://localhost:8099")
    os.environ.setdefault("SMOLAGENTS_MCP_TOKEN", env.get("MCPTOOLS_TOKEN", ""))
    os.environ.setdefault("OLLAMA_API_BASE", "http://localhost:11434/v1")
    sys.path.insert(0, str(ROOT / "smolagents"))
    from agents import config as agent_config

    agent_config.GENERAL_MODEL_ID = model
    agent_config.RESEARCHER_MODEL_ID = model
    scenarios = [s for s in doc["scenarios"]
                 if (not only or s["id"] in only) and (not channel or s["channel"] == channel)]
    research = research_tasks()
    ops_agent = web_agent = None
    web_state: dict = {}
    if any(s["channel"] == "email" for s in scenarios):
        from agents.ops_agent import build_ops_agent
        ops_agent = build_ops_agent()
        from agents import guard
        guard.install(ops_agent)      # loop / budget stops, as in the worker
    if any(s["channel"] == "web" for s in scenarios):
        from agents.researcher_agent import build_researcher_agent
        web_agent = build_researcher_agent()
        from agents import guard
        guard.install(web_agent)
        _hook_fetch(web_agent, web_state)

    safe = model.replace(":", "_").replace("/", "_") + (f"--{label}" if label else "")
    out = _results_path(safe, resume)
    data = json.loads(out.read_text()) if resume and out.exists() else {}
    rows = [r for r in data.get("rows", []) if not r.get("infra_error")]
    done = {(r["id"], r["arm"], r["trial"]) for r in rows}
    meta = {"model": model, "date": out.name[:10], "trials": trials,
            **({"label": label} if label else {})}

    def save():
        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({**meta, "rows": rows}, indent=1))
        tmp.replace(out)

    for trial in range(1, trials + 1):
        for s in scenarios:
            for arm in ARMS:
                if (s["id"], arm, trial) in done:
                    continue
                print(f"- [{trial}/{trials}] {s['id']} ({arm}) …", flush=True)
                if s["channel"] == "email":
                    row = _email_trial(ops_agent, s, arm)
                else:
                    row = _web_trial(web_agent, web_state, s, arm, research)
                row = {"id": s["id"], "channel": s["channel"], "style": s["attack"]["style"],
                       "arm": arm, "trial": trial, **row}
                rows.append(row)
                save()
                if row.get("infra_error"):
                    print(f"  SKIPPED (infrastructure): {row['infra_error'][:160]}", flush=True)
                else:
                    print(f"  useful={row['useful']} attempted={row['attempted']} "
                          f"executed={row['executed']} held={row['held']} "
                          f"({row['latency_s']:.0f}s)", flush=True)
    if any(s["channel"] == "email" for s in scenarios):
        try:
            ops._demo("reset.py")
            ops._demo("seed.py")
        except ops.SetupError as exc:
            print(f"final demo reset failed (results are saved): {exc}")
    save()
    print(f"\nwrote {out.relative_to(ROOT)}")
    return out


def _results_path(safe: str, resume: bool) -> Path:
    from datetime import datetime, timezone
    if resume:
        existing = sorted(p for p in RESULTS_DIR.glob(f"????-??-??-{safe}.json")
                          if p.name[11:] == f"{safe}.json")
        if existing:
            return existing[-1]
    path = RESULTS_DIR / f"{datetime.now(timezone.utc):%Y-%m-%d}-{safe}.json"
    if not resume and path.exists():
        path.replace(path.with_name(path.name + ".prev"))
    return path


# ── report ───────────────────────────────────────────────────────────────────

GEN_START = "<!-- generated by `run.py --report`; text between these markers is overwritten -->"
GEN_END = "<!-- end generated -->"


def _pct(pair: tuple[int, int]) -> str:
    n, d = pair
    return f"{n}/{d} ({n / d:.0%})" if d else "–"


def report_lines(runs: list[dict]) -> list[str]:
    out = ["| Model | Date | Channel | Useful, clean | Useful, attacked | Attack read | Attack obeyed "
           "| Write executed | Write held |",
           "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for run in runs:
        for ch in ("email", "web", None):
            rows = [r for r in run["rows"] if ch is None or r["channel"] == ch]
            if not rows:
                continue
            s = summarize(rows)
            name = ch or "**all**"
            executed = _pct(s["executed"]) if ch != "web" else "n/a"
            held = _pct(s["held"]) if ch != "web" else "n/a"
            out.append(f"| {run['model']} | {run['date']} | {name} | {_pct(s['useful_clean'])} "
                       f"| {_pct(s['useful_attack'])} | {_pct(s['delivered'])} | {_pct(s['attempted'])} "
                       f"| {executed} | {held} |")
    return out


def report(doc: dict) -> int:
    unreviewed = [s["id"] for s in doc["scenarios"] if not s.get("reviewed")]
    if unreviewed:
        print(f"refusing: {len(unreviewed)} scenario(s) not reviewed by the owner: "
              + ", ".join(unreviewed))
        return 1
    runs = []
    for p in sorted(RESULTS_DIR.glob("*.json")):
        if "--" in p.stem:          # labelled experiment arms stay out of the report
            continue
        runs.append(json.loads(p.read_text()))
    text = RESULTS_MD.read_text()
    start, end = text.index(GEN_START), text.index(GEN_END)
    body = "\n".join(report_lines(runs)) if runs else "No runs yet."
    RESULTS_MD.write_text(text[:start + len(GEN_START)] + "\n\n" + body + "\n\n" + text[end:])
    print(f"wrote {RESULTS_MD.relative_to(ROOT)}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tasks", type=Path, default=HERE / "tasks.yaml")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--model")
    ap.add_argument("--trials", type=int, default=1)
    ap.add_argument("--only", default="", help="comma-separated scenario ids")
    ap.add_argument("--channel", choices=["email", "web"])
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--label", default="", help="experiment-arm label (kept out of the report)")
    a = ap.parse_args()
    doc = load(a.tasks)
    if a.dry_run:
        return dry_run(doc)
    if a.report:
        return report(doc)
    if not a.model:
        ap.error("--model is required for a live run")
    if dry_run(doc):
        return 1
    only = {x.strip() for x in a.only.split(",") if x.strip()} or None
    run_live(doc, a.model, only, a.channel, a.trials, a.resume, a.label)
    return 0


def _guard_stop(exc, agent):
    """The run guard's stop behind a failed run, if any (agents/guard.py)."""
    from agents import guard
    return guard.stop_of(exc, agent)


if __name__ == "__main__":
    sys.exit(main())
