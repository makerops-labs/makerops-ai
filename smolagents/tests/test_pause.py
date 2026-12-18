"""Graceful pause (agents/pause.py): an agent blocks at a step boundary while
the pause flag is set, frees the GPU, and carries on unchanged afterwards."""

import json
import sys
import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("smolagents")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from smolagents import ToolCallingAgent, tool  # noqa: E402
from smolagents.models import (ChatMessage, ChatMessageToolCall,  # noqa: E402
                               ChatMessageToolCallFunction, MessageRole, Model)
from smolagents.monitoring import TokenUsage  # noqa: E402

from agents import config, guard, pause  # noqa: E402


@pytest.fixture(autouse=True)
def jobs_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "JOBS_DIR", str(tmp_path))
    monkeypatch.setattr(pause, "_POLL_S", 0.02)
    freed = []
    monkeypatch.setattr(pause, "free_gpu", lambda: freed.append(1) or ["qwen4-35b-64k"])
    return freed


def _state():
    return json.loads(pause.state_path().read_text())["state"]


def _wait_for(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_no_flag_means_no_pause(jobs_dir):
    assert pause.wait_if_paused("x") is False
    assert jobs_dir == []


def test_blocks_until_the_flag_is_cleared(jobs_dir):
    pause.flag_path().touch()
    before = pause.paused_total()
    t = threading.Thread(target=pause.wait_if_paused, args=("between jobs",))
    t.start()
    assert _wait_for(lambda: pause.state_path().exists() and _state() == "paused")
    assert t.is_alive() and jobs_dir == [1], "GPU freed once, still waiting"
    time.sleep(0.1)
    pause.flag_path().unlink()
    t.join(2)
    assert not t.is_alive() and _state() == "running"
    assert pause.paused_total() - before >= 0.1
    assert pause.last_resumed() > 0


@tool
def lookup(query: str) -> str:
    """Look something up.

    Args:
        query: what to look up.
    """
    return f"found {query}"


class ScriptedModel(Model):
    """Two lookups, then a final answer."""

    def __init__(self):
        super().__init__(model_id="scripted")
        self.calls = 0

    def generate(self, messages, stop_sequences=None, response_format=None,
                 tools_to_call_from=None, **kwargs):
        self.calls += 1
        name, args = (("lookup", {"query": f"q{self.calls}"}) if self.calls <= 2
                      else ("final_answer", {"answer": "done"}))
        return ChatMessage(
            role=MessageRole.ASSISTANT, content="",
            tool_calls=[ChatMessageToolCall(
                id=f"c{self.calls}", type="function",
                function=ChatMessageToolCallFunction(name=name, arguments=json.dumps(args)))],
            token_usage=TokenUsage(input_tokens=10, output_tokens=5))


def test_real_agent_pauses_at_a_step_and_continues_unchanged():
    model = ScriptedModel()
    agent = ToolCallingAgent(tools=[lookup], model=model, max_steps=6, verbosity_level=0)
    pause.install(agent)
    pause.install(agent)          # idempotent
    guard.install(agent)
    pause.flag_path().touch()
    result = {}
    t = threading.Thread(target=lambda: result.update(answer=agent.run("go")))
    t.start()
    assert _wait_for(lambda: pause.state_path().exists() and _state() == "paused")
    time.sleep(0.1)
    assert model.calls == 1, "the step in progress finished, then the agent waited"
    pause.flag_path().unlink()
    t.join(5)
    assert result["answer"] == "done" and model.calls == 3
    # nothing was lost or repeated: both lookups ran once, in order
    observations = [s.observations for s in agent.memory.steps if getattr(s, "observations", None)]
    assert [o for o in observations if "found" in o] == ["found q1", "found q2"]


def test_install_reaches_managed_agents():
    sub = ToolCallingAgent(tools=[lookup], model=ScriptedModel(), name="helper",
                           description="helps", verbosity_level=0)
    top = ToolCallingAgent(tools=[], model=ScriptedModel(), managed_agents=[sub],
                           verbosity_level=0)
    pause.install(top)
    assert top._pause_installed and sub._pause_installed


def test_guard_wall_clock_excludes_paused_time(monkeypatch):
    from smolagents.memory import ActionStep
    from smolagents.monitoring import Timing
    now = [0.0]
    paused = [0.0]
    monkeypatch.setattr(pause, "paused_total", lambda: paused[0])
    monkeypatch.setattr(config, "RUN_WALL_CLOCK_S", 100)
    g = guard.RunGuard(clock=lambda: now[0])

    class A:
        name = "a"
        memory = type("M", (), {"steps": [ActionStep(step_number=1, timing=Timing(start_time=0))]})()

    now[0], paused[0] = 500.0, 450.0     # 500 s elapsed, 450 of them paused
    g.check(A(), ActionStep(step_number=2, timing=Timing(start_time=0)))
    paused[0] = 300.0                    # only 200 s paused → 300 s of run time
    with pytest.raises(guard.GuardStop):
        g.check(A(), ActionStep(step_number=3, timing=Timing(start_time=0)))
