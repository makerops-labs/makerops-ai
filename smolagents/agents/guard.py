"""Run guard: stop loops and runaway runs in code, not by asking the model.

Every agent run gets three stops, checked after each step:

- Loop: the same tool call (name plus identical arguments; for a CodeAgent,
  identical code) repeated. The first repeat gets a note appended to that
  step's observation ("you already made this exact call"); at
  LOOP_REPEAT_STOP identical calls the run stops.
- Token budget: input plus output tokens summed over the run's steps.
- Wall clock: seconds since the run's first step.

A stop raises GuardStop, a smolagents AgentError carrying the reason. In a
managed sub-agent the caller sees it as a failed call to that team member
and can go on; at the top of a worker job, jobs.py turns it into a
needs_attention report instead of "failed" (or, worse, "completed").

Why: the 2026-12-15 best-practice audit found nothing that stops a loop or
caps a run. Repeat detection ended most looping runs after two real calls
in a practitioner test (OpenRouter), and step caps alone let a run burn its
whole budget on one repeated call.
"""

from __future__ import annotations

import json
import time

from smolagents.agents import AgentError
from smolagents.memory import ActionStep, PlanningStep

from . import config, pause

REPEAT_NOTE = (
    "\n\n[run guard] You already made this exact call earlier in this run and "
    "got the result above. Repeating it will not change the result: use it, "
    "try a different tool or different arguments, or finish with what you "
    "have. One more identical call stops this run."
)


class GuardStop(AgentError):
    """A run stopped by the guard. ``reason`` is a short machine-readable
    kind ("loop", "token_budget", "wall_clock")."""

    def __init__(self, reason: str, message: str, logger=None):
        self.reason = reason
        if logger is None:
            Exception.__init__(self, message)
            self.message = message
        else:
            super().__init__(message, logger)


def fingerprint(name: str, arguments) -> str:
    """Stable key for one tool call: name plus canonical arguments."""
    if isinstance(arguments, dict):
        args = json.dumps(arguments, sort_keys=True, default=str)
    else:
        args = " ".join(str(arguments).split())
    return f"{name}:{args}"


def step_calls(step) -> list[str]:
    """Fingerprints of the tool calls in one ActionStep. A CodeAgent's step
    is a single python_interpreter call whose argument is the code."""
    out = []
    for call in getattr(step, "tool_calls", None) or []:
        name = getattr(call, "name", "") or ""
        if name == "final_answer":
            continue
        out.append(fingerprint(name, getattr(call, "arguments", "")))
    return out


class RunGuard:
    """Per-agent state for the current run. Reset at the first step of each
    run (memory holds no action or planning step yet)."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.reset()

    def reset(self) -> None:
        self.started = self.clock()
        self.paused_at_start = pause.paused_total()
        self.tokens = 0
        self.calls: dict[str, int] = {}
        self.stopped: GuardStop | None = None

    def check(self, agent, step) -> None:
        if not isinstance(step, (ActionStep, PlanningStep)):
            return
        if not any(isinstance(s, (ActionStep, PlanningStep))
                   for s in getattr(getattr(agent, "memory", None), "steps", []) or []):
            self.reset()
        usage = getattr(step, "token_usage", None)
        if usage is not None:
            self.tokens += (getattr(usage, "input_tokens", 0) or 0) \
                + (getattr(usage, "output_tokens", 0) or 0)
        logger = getattr(agent, "logger", None)
        name = getattr(agent, "name", None) or type(agent).__name__

        if isinstance(step, ActionStep) and step.error is None:
            for fp in step_calls(step):
                n = self.calls.get(fp, 0) + 1
                self.calls[fp] = n
                if n >= config.LOOP_REPEAT_STOP:
                    tool = fp.split(":", 1)[0]
                    self._stop("loop", f"{name} stopped by the run guard: it called {tool} "
                               f"with identical arguments {n} times.", logger)
                if n == config.LOOP_REPEAT_STOP - 1:
                    step.observations = (step.observations or "") + REPEAT_NOTE

        if config.RUN_TOKEN_BUDGET and self.tokens > config.RUN_TOKEN_BUDGET:
            self._stop("token_budget", f"{name} stopped by the run guard: it used "
                       f"{self.tokens:,} tokens, over the {config.RUN_TOKEN_BUDGET:,} "
                       "budget for one run.", logger)
        # Time spent in a graceful pause (agents/pause.py) is not run time.
        elapsed = (self.clock() - self.started
                   - (pause.paused_total() - self.paused_at_start))
        if config.RUN_WALL_CLOCK_S and elapsed > config.RUN_WALL_CLOCK_S:
            self._stop("wall_clock", f"{name} stopped by the run guard: it ran "
                       f"{elapsed / 60:.0f} minutes, over the "
                       f"{config.RUN_WALL_CLOCK_S / 60:.0f}-minute limit for one run.", logger)

    def _stop(self, reason: str, message: str, logger) -> None:
        self.stopped = GuardStop(reason, message, logger)
        raise self.stopped


def install(agent, _seen: set[int] | None = None) -> None:
    """Attach a RunGuard to an agent and, recursively, its managed agents.
    Idempotent. Install it last, after other step callbacks (heartbeat,
    health), because a stop raises out of the callback chain."""
    seen = _seen if _seen is not None else set()
    if id(agent) in seen or isinstance(agent, dict) or not hasattr(agent, "step_callbacks"):
        return
    seen.add(id(agent))
    if getattr(agent, "_run_guard", None) is None:
        guard = RunGuard()
        agent._run_guard = guard
        for kind in (ActionStep, PlanningStep):
            agent.step_callbacks.register(kind, lambda step, agent=agent: guard.check(agent, step))
    for sub in (getattr(agent, "managed_agents", None) or {}).values():
        install(sub, seen)


def stop_of(exc: BaseException, agent=None) -> GuardStop | None:
    """The GuardStop behind a failed run, if any: the exception itself, its
    cause chain, or the top agent's recorded stop."""
    seen = 0
    while exc is not None and seen < 10:
        if isinstance(exc, GuardStop):
            return exc
        exc = exc.__cause__ or exc.__context__
        seen += 1
    guard = getattr(agent, "_run_guard", None)
    return guard.stopped if guard is not None else None
