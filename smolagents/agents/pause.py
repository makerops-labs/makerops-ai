"""Graceful pause: free the GPU without losing an agent's place.

A human sets the pause flag (``jobs/PAUSED``) from the mcp-tools Pause page
(or ``scripts/gpu.sh pause``). The worker keeps running work until the next
step boundary of whichever agent is active (a top-level agent or a
sub-agent), then blocks right there: the agent's memory stays in this
process, every model is unloaded from the llama.cpp router and Ollama, and
``pause_state.json`` says "paused". Clearing the flag lets the blocked step
callback return, and the agent carries on as though it never stopped (the
next model call reloads the model). An idle worker pauses between jobs.

If the worker restarts while the flag is set, a cut-off job is re-queued as
paused (jobs._recover_stale) and resumes from its step journal instead.
"""

import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from smolagents.memory import ActionStep, PlanningStep

from . import config

_POLL_S = 2.0
_lock = threading.Lock()
_paused_total = 0.0       # seconds spent paused, process-wide (guard subtracts it)
_paused_since: float | None = None
_last_resumed = 0.0       # wall-clock time of the last resume (stall watchdog)


def flag_path() -> Path:
    return Path(config.JOBS_DIR) / "PAUSED"


def state_path() -> Path:
    return Path(config.JOBS_DIR) / "pause_state.json"


def requested() -> bool:
    return flag_path().exists()


def paused_total() -> float:
    """Seconds this process has spent paused, including a pause in progress."""
    with _lock:
        extra = time.monotonic() - _paused_since if _paused_since is not None else 0.0
        return _paused_total + extra


def last_resumed() -> float:
    return _last_resumed


def write_state(state: str, **fields) -> None:
    path = state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({
            "state": state, "since": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            **fields}))
        tmp.replace(path)
    except OSError:
        pass


def _router_base() -> str:
    base = config.LLAMACPP_API_BASE.rstrip("/")
    return base[:-3] if base.endswith("/v1") else base


def _ollama_base() -> str:
    base = config.OLLAMA_API_BASE.rstrip("/")
    return base[:-3] if base.endswith("/v1") else base


def free_gpu() -> list[str]:
    """Unload every model the router and Ollama hold. Best-effort: returns
    what was unloaded; an unreachable engine is skipped."""
    freed = []
    try:
        base = _router_base()
        for m in httpx.get(f"{base}/v1/models", timeout=10).json().get("data", []):
            if (m.get("status") or {}).get("value") in ("unloaded", None):
                continue
            httpx.post(f"{base}/models/unload", json={"model": m["id"]}, timeout=60)
            freed.append(m["id"])
    except Exception:  # noqa: BLE001 — pausing must never crash the worker
        pass
    try:
        base = _ollama_base()
        for m in httpx.get(f"{base}/api/ps", timeout=10).json().get("models", []):
            httpx.post(f"{base}/api/generate", json={"model": m["name"], "keep_alive": 0},
                       timeout=60)
            freed.append(m["name"])
    except Exception:  # noqa: BLE001
        pass
    return freed


def wait_if_paused(where: str, job_id: str | None = None) -> bool:
    """Block while the pause flag is set. Returns True if it paused."""
    global _paused_total, _paused_since, _last_resumed
    if not requested():
        return False
    with _lock:
        _paused_since = time.monotonic()
    freed = free_gpu()
    print(f"[pause] paused at {where}; unloaded {', '.join(freed) or 'nothing'}", flush=True)
    write_state("paused", at=where, job_id=job_id, unloaded=freed)
    try:
        while requested():
            time.sleep(_POLL_S)
    finally:
        with _lock:
            _paused_total += time.monotonic() - _paused_since
            _paused_since = None
            _last_resumed = time.time()
        write_state("running")
        print(f"[pause] resumed at {where}", flush=True)
    return True


def _job_id(agent) -> str | None:
    cur = getattr(agent, "_jobs_current", None)
    return cur["job"].get("id") if cur else None


def check(agent, step) -> None:
    if not isinstance(step, (ActionStep, PlanningStep)) or not requested():
        return
    name = getattr(agent, "name", None) or type(agent).__name__
    wait_if_paused(f"{name} step {getattr(step, 'step_number', '?')}", _job_id(agent))


def install(agent) -> None:
    """Register the pause check on an agent and all its sub-agents (once)."""
    if (isinstance(agent, dict) or not hasattr(agent, "step_callbacks")
            or getattr(agent, "_pause_installed", False)):
        return
    for kind in (ActionStep, PlanningStep):
        agent.step_callbacks.register(kind, lambda step, agent=agent: check(agent, step))
    agent._pause_installed = True
    for sub in (getattr(agent, "managed_agents", None) or {}).values():
        install(sub)
