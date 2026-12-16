"""Deterministic per-job health checks.

Agents self-report "completed"; these checks look at what actually happened
in the run and flag the failure shapes that have bitten this stack before:

- ``no_tool_calls`` — a manager/devteam/hardware job reported success without
  calling a single tool (the 2026-07-16 dead-MCP-session incident: toolless
  engagements that said "completed").
- ``output_truncated`` — a model call stopped at its token limit
  (``finish_reason == "length"``): the step's code or answer is cut off.
- ``subagent_forced_answer`` — a managed agent (e.g. the researcher) ran out
  of steps. smolagents then forces a final answer that BYPASSES
  ``final_answer_checks`` (citation gates included), and the caller used it.
- ``step_budget_hit`` — the job's own agent ran out of steps in a segment
  (the worker continues from the synopsis; recorded so it shows in review).
- ``many_step_errors`` — at least half the steps raised errors (and >= 3).

Flags never change a job's status — they are recorded on the job
(``job["health"]``), on its trace span, in the log, and sent as one
``job.flagged`` webhook, for the owner to look at.

Collection is a step callback registered once on every agent in the tree
(managed agents included — their steps never reach the caller's memory).
It records into the collector ``collect()`` makes active for one worker job.
That is a process-wide slot, not a ContextVar: a CodeAgent runs its code —
and so any managed agent it calls — in a ThreadPoolExecutor thread, which a
ContextVar does not reach. Safe because the worker runs one job at a time and
only the worker's agents are registered (the Gradio chat UI builds its own).
"""

from __future__ import annotations

import contextlib
import re
import threading
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field

from smolagents.memory import ActionStep
from smolagents.utils import AgentMaxStepsError

_FINAL = "final_answer"
_INTERPRETER = "python_interpreter"


@dataclass
class JobHealth:
    steps: int = 0
    tool_calls: int = 0
    tools_used: dict[str, int] = field(default_factory=dict)
    step_errors: int = 0
    length_cuts: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    # Runs that hit max steps: the job's own agent, and sub-agents by name.
    exhausted_top: int = 0
    exhausted_sub: dict[str, int] = field(default_factory=dict)
    top_id: int | None = field(default=None, repr=False)

    def as_dict(self) -> dict:
        d = asdict(self)
        d.pop("top_id", None)
        return d


_lock = threading.Lock()
_active: JobHealth | None = None


def _current() -> JobHealth | None:
    return _active


@contextlib.contextmanager
def collect() -> Iterator[JobHealth]:
    """Make a fresh collector active for the duration of one worker job."""
    global _active
    health = JobHealth()
    previous, _active = _active, health
    try:
        yield health
    finally:
        _active = previous


def set_top(agent) -> None:
    """Mark the agent the worker runs for this job (vs its sub-agents)."""
    health = _current()
    if health is not None:
        health.top_id = id(agent)


def _finish_reason(step: ActionStep) -> str | None:
    msg = getattr(step, "model_output_message", None)
    raw = getattr(msg, "raw", None)
    if raw is None:
        return None
    try:
        choices = raw["choices"] if isinstance(raw, dict) else raw.choices
        choice = choices[0]
        return (choice.get("finish_reason") if isinstance(choice, dict)
                else getattr(choice, "finish_reason", None))
    except (KeyError, IndexError, AttributeError, TypeError):
        return None


def _callable_names(agent) -> set[str]:
    names = set(getattr(agent, "tools", {}) or {})
    names |= set(getattr(agent, "managed_agents", {}) or {})
    return names - {_FINAL}


def tools_called(agent, step: ActionStep) -> list[str]:
    """Real tool/managed-agent calls made in a step. A CodeAgent records one
    ``python_interpreter`` call holding its code, so the code is scanned for
    calls to the agent's own tools instead."""
    names = _callable_names(agent)
    used: list[str] = []
    for call in getattr(step, "tool_calls", None) or []:
        name = getattr(call, "name", "")
        if name == _INTERPRETER:
            continue
        if name and name != _FINAL:
            used.append(name)
    code = getattr(step, "code_action", None)
    if code and names:
        pattern = r"\b(" + "|".join(re.escape(n) for n in sorted(names)) + r")\s*\("
        used.extend(re.findall(pattern, code))
    return used


def observe(agent, step) -> None:
    """Step callback. No-op outside a collecting worker job."""
    health = _current()
    if health is None or not isinstance(step, ActionStep):
        return
    try:
        with _lock:
            health.steps += 1
            for name in tools_called(agent, step):
                health.tool_calls += 1
                health.tools_used[name] = health.tools_used.get(name, 0) + 1
            if step.error is not None:
                health.step_errors += 1
                if isinstance(step.error, AgentMaxStepsError):
                    if id(agent) == health.top_id:
                        health.exhausted_top += 1
                    else:
                        key = getattr(agent, "name", None) or "agent"
                        health.exhausted_sub[key] = health.exhausted_sub.get(key, 0) + 1
            if _finish_reason(step) == "length":
                health.length_cuts += 1
            usage = getattr(step, "token_usage", None)
            if usage is not None:
                health.input_tokens += getattr(usage, "input_tokens", 0) or 0
                health.output_tokens += getattr(usage, "output_tokens", 0) or 0
    except Exception as exc:  # noqa: BLE001 — health checks must never break a job
        print(f"[health] observe failed: {exc!r}")


def register(agent, _seen: set[int] | None = None) -> None:
    """Register ``observe`` once on an agent and, recursively, its managed
    agents. Safe to call repeatedly (agents are rebuilt after MCP resets)."""
    seen = _seen if _seen is not None else set()
    if id(agent) in seen or isinstance(agent, dict):
        return
    seen.add(id(agent))
    if not getattr(agent, "_health_registered", False) and hasattr(agent, "step_callbacks"):
        # The registry passes agent=<the stepping agent> to two-parameter
        # callbacks (smolagents memory.CallbackRegistry.callback).
        agent.step_callbacks.register(
            ActionStep, lambda step, agent=agent: observe(agent, step))
        agent._health_registered = True
    for sub in (getattr(agent, "managed_agents", {}) or {}).values():
        register(sub, seen)


# Job kinds whose agent is expected to use tools. Debate personas and
# liaison turns can legitimately answer from the prompt alone.
_TOOL_EXPECTED = ("manager", "devteam", "hardware")


def job_kind(job: dict) -> str:
    return next((k for k in ("devteam", "hardware", "debate", "liaison")
                 if job.get(k)), "manager")


def evaluate(job: dict, health: JobHealth) -> list[str]:
    """Flags for a finished job (see module docstring)."""
    flags: list[str] = []
    status = job.get("status")
    if (status == "completed" and job_kind(job) in _TOOL_EXPECTED
            and health.steps > 0 and health.tool_calls == 0):
        flags.append("no_tool_calls")
    if health.length_cuts:
        flags.append("output_truncated")
    if health.exhausted_sub:
        flags.append("subagent_forced_answer")
    if health.exhausted_top:
        flags.append("step_budget_hit")
    if health.step_errors >= 3 and health.step_errors * 2 >= health.steps:
        flags.append("many_step_errors")
    return flags


_EXPLAIN = {
    "no_tool_calls": "reported completed without calling any tool",
    "output_truncated": "a model reply was cut off at its token limit",
    "subagent_forced_answer": ("a sub-agent ran out of steps; its forced answer "
                               "skipped the final-answer checks (citations included)"),
    "step_budget_hit": "the agent ran out of steps in at least one segment",
    "many_step_errors": "at least half of the steps raised errors",
}


def describe(flags: list[str]) -> str:
    return "; ".join(f"{f}: {_EXPLAIN.get(f, f)}" for f in flags)
