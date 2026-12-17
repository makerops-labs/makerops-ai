"""Run guard (agents/guard.py): loop stops, budgets, per-run reset, and a
real ToolCallingAgent run with a scripted model that repeats one call."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("smolagents")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from smolagents import ToolCallingAgent, tool  # noqa: E402
from smolagents.memory import ActionStep, ToolCall  # noqa: E402
from smolagents.models import (ChatMessage, ChatMessageToolCall,  # noqa: E402
                               ChatMessageToolCallFunction, MessageRole, Model)
from smolagents.monitoring import Timing, TokenUsage  # noqa: E402

from agents import config, guard  # noqa: E402


def _step(n, calls, tokens=0):
    return ActionStep(step_number=n, timing=Timing(start_time=0.0),
                      tool_calls=[ToolCall(name=c[0], arguments=c[1], id=f"c{n}{i}")
                                  for i, c in enumerate(calls)],
                      observations="obs",
                      token_usage=TokenUsage(input_tokens=tokens, output_tokens=0))


def _agent():
    return SimpleNamespace(name="tester", logger=None, memory=SimpleNamespace(steps=[]))


def test_fingerprint_ignores_key_order_and_whitespace():
    assert guard.fingerprint("t", {"a": 1, "b": 2}) == guard.fingerprint("t", {"b": 2, "a": 1})
    assert guard.fingerprint("python_interpreter", "x = 1\n  y") == \
        guard.fingerprint("python_interpreter", "x = 1 y")
    assert guard.fingerprint("t", {"a": 1}) != guard.fingerprint("t", {"a": 2})


def test_repeat_warns_then_stops(monkeypatch):
    monkeypatch.setattr(config, "LOOP_REPEAT_STOP", 3)
    g, agent = guard.RunGuard(), _agent()
    call = ("web_search", {"query": "x"})
    s1 = _step(1, [call])
    g.check(agent, s1)
    agent.memory.steps.append(s1)
    assert "[run guard]" not in s1.observations
    s2 = _step(2, [call])
    g.check(agent, s2)
    agent.memory.steps.append(s2)
    assert "[run guard]" in s2.observations
    with pytest.raises(guard.GuardStop) as err:
        g.check(agent, _step(3, [call]))
    assert err.value.reason == "loop" and "web_search" in str(err.value)


def test_different_arguments_are_not_a_loop(monkeypatch):
    monkeypatch.setattr(config, "LOOP_REPEAT_STOP", 3)
    g, agent = guard.RunGuard(), _agent()
    for i in range(6):
        s = _step(i + 1, [("web_search", {"query": f"q{i}"})])
        g.check(agent, s)
        agent.memory.steps.append(s)


def test_final_answer_and_errored_steps_do_not_count(monkeypatch):
    monkeypatch.setattr(config, "LOOP_REPEAT_STOP", 2)
    g, agent = guard.RunGuard(), _agent()
    for i in range(3):
        s = _step(i + 1, [("final_answer", {"answer": "x"})])
        g.check(agent, s)
        agent.memory.steps.append(s)
    bad = _step(4, [("t", {"a": 1})])
    bad.error = Exception("parse error")
    g.check(agent, bad)
    agent.memory.steps.append(bad)
    g.check(agent, _step(5, [("t", {"a": 1})]))   # first counted call: fine


def test_token_budget(monkeypatch):
    monkeypatch.setattr(config, "RUN_TOKEN_BUDGET", 1000)
    g, agent = guard.RunGuard(), _agent()
    s = _step(1, [], tokens=600)
    g.check(agent, s)
    agent.memory.steps.append(s)
    with pytest.raises(guard.GuardStop) as err:
        g.check(agent, _step(2, [], tokens=600))
    assert err.value.reason == "token_budget"


def test_wall_clock(monkeypatch):
    monkeypatch.setattr(config, "RUN_WALL_CLOCK_S", 60)
    now = [0.0]
    g, agent = guard.RunGuard(clock=lambda: now[0]), _agent()
    s = _step(1, [])
    g.check(agent, s)
    agent.memory.steps.append(s)
    now[0] = 61
    with pytest.raises(guard.GuardStop) as err:
        g.check(agent, _step(2, []))
    assert err.value.reason == "wall_clock"


def test_new_run_resets_counts(monkeypatch):
    monkeypatch.setattr(config, "LOOP_REPEAT_STOP", 2)
    g, agent = guard.RunGuard(), _agent()
    call = ("t", {"a": 1})
    s = _step(1, [call])
    g.check(agent, s)
    agent.memory.steps = [SimpleNamespace()]   # a new run: only the task step
    g.check(agent, _step(1, [call]))           # counts start over: no stop


# ── a real agent run ─────────────────────────────────────────────────────────

@tool
def lookup(query: str) -> str:
    """Look something up.

    Args:
        query: what to look up.
    """
    return "nothing found"


class RepeatingModel(Model):
    """Always asks for the same lookup: a stuck model."""

    def __init__(self):
        super().__init__(model_id="scripted")
        self.calls = 0

    def generate(self, messages, stop_sequences=None, response_format=None,
                 tools_to_call_from=None, **kwargs):
        self.calls += 1
        self.last_messages = messages
        return ChatMessage(
            role=MessageRole.ASSISTANT, content="",
            tool_calls=[ChatMessageToolCall(
                id=f"call{self.calls}", type="function",
                function=ChatMessageToolCallFunction(name="lookup",
                                                     arguments=json.dumps({"query": "same"})))],
            token_usage=TokenUsage(input_tokens=10, output_tokens=5))


def test_real_agent_loop_is_stopped(monkeypatch):
    monkeypatch.setattr(config, "LOOP_REPEAT_STOP", 3)
    model = RepeatingModel()
    agent = ToolCallingAgent(tools=[lookup], model=model, max_steps=10, verbosity_level=0)
    guard.install(agent)
    with pytest.raises(guard.GuardStop) as err:
        agent.run("find it")
    stop = guard.stop_of(err.value, agent)
    assert stop is not None and stop.reason == "loop"
    assert model.calls == 3, "the third identical call ends the run"
    # the model was warned before the stop
    assert any("[run guard]" in str(m) for m in model.last_messages)
    # a fresh run starts clean
    model2 = RepeatingModel()
    agent.model = model2
    with pytest.raises(guard.GuardStop):
        agent.run("again")
    assert model2.calls == 3


def test_install_reaches_managed_agents():
    sub = ToolCallingAgent(tools=[lookup], model=RepeatingModel(), name="helper",
                           description="helps", verbosity_level=0)
    top = ToolCallingAgent(tools=[], model=RepeatingModel(), managed_agents=[sub],
                           verbosity_level=0)
    guard.install(top)
    guard.install(top)   # idempotent
    assert top._run_guard is not None and sub._run_guard is not None


def test_worker_reports_a_guard_stop_as_needs_attention(monkeypatch, tmp_path):
    from agents import jobs
    saved, notified = [], []
    monkeypatch.setattr(jobs, "_save", lambda job: saved.append(dict(job)))
    monkeypatch.setattr(jobs, "_notify", lambda event, job: notified.append(event))
    (tmp_path / "synopsis.md").write_text("found two of three parts")

    class Stuck:
        max_steps = 10
        _run_guard = None

        def run(self, *a, **k):
            raise guard.GuardStop("loop", "manager stopped by the run guard: it called "
                                  "web_search with identical arguments 3 times.")

    job = {"id": "j1", "segments": 1}
    report = jobs._run_report_segments(Stuck(), job, tmp_path, lambda j, w: "task")
    assert report["status"] == "needs_attention"
    assert "web_search" in report["summary"] and "found two of three parts" in report["summary"]
    assert job["status"] == "needs_attention" and job["guard_stop"] == "loop"
    assert notified == ["job.needs_attention"]
