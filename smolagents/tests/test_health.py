"""Per-job health checks (agents/health.py), driven through real smolagents
agents with a scripted model so the callback path is the production one."""

import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("smolagents")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # the image runs from smolagents/

from smolagents import CodeAgent, tool  # noqa: E402
from smolagents.models import ChatMessage, Model  # noqa: E402
from smolagents.monitoring import TokenUsage  # noqa: E402

from agents import health, jobs  # noqa: E402


class ScriptedModel(Model):
    """Returns the scripted replies in order (the last one repeats)."""

    def __init__(self, replies, finish="stop"):
        super().__init__(model_id="scripted")
        self.replies = list(replies)
        self.finish = finish

    def generate(self, messages, stop_sequences=None, **kwargs):
        text = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        return ChatMessage(role="assistant", content=text,
                           raw={"choices": [{"finish_reason": self.finish}]},
                           token_usage=TokenUsage(input_tokens=10, output_tokens=5))


def code(body):
    return f"Thought: go.\n<code>\n{body}\n</code>"


@tool
def lookup(q: str) -> str:
    """Look something up.

    Args:
        q: query
    """
    return f"result for {q}"


def _agent(replies, max_steps=4):
    return CodeAgent(tools=[lookup], model=ScriptedModel(replies), max_steps=max_steps)


def _run(agent, task="do it"):
    health.register(agent)
    with health.collect() as signals:
        health.set_top(agent)
        agent.run(task)
    return signals


def test_counts_tool_calls_inside_code():
    agent = _agent([code('r = lookup(q="a")\nprint(r)'), code('final_answer("done")')])
    signals = _run(agent)
    assert signals.tool_calls == 1
    assert signals.tools_used == {"lookup": 1}
    assert signals.steps == 2
    assert signals.input_tokens == 20
    assert health.evaluate({"status": "completed"}, signals) == []


def test_completed_without_tools_is_flagged_for_manager_not_debate():
    agent = _agent([code('final_answer("all done")')])
    signals = _run(agent)
    assert signals.tool_calls == 0
    assert health.evaluate({"status": "completed"}, signals) == ["no_tool_calls"]
    assert health.evaluate({"status": "completed", "debate": {"session_id": "d"}},
                           signals) == []
    assert health.evaluate({"status": "needs_attention"}, signals) == []


def test_length_cut_flagged():
    agent = CodeAgent(tools=[lookup], max_steps=4,
                      model=ScriptedModel([code('lookup(q="x")\nfinal_answer("ok")')],
                                          finish="length"))
    signals = _run(agent)
    assert signals.length_cuts >= 1
    assert "output_truncated" in health.evaluate({"status": "completed"}, signals)


def test_top_level_exhaustion_vs_subagent_forced_answer():
    # The sub-agent never answers, so smolagents forces a final answer that
    # bypasses final_answer_checks; the manager then uses it.
    sub = CodeAgent(tools=[lookup], max_steps=1, name="researcher",
                    description="Researches things.",
                    model=ScriptedModel([code('lookup(q="loop")')]))
    manager = CodeAgent(tools=[], managed_agents=[sub], max_steps=4,
                        model=ScriptedModel([code('r = researcher(task="find x")'),
                                             code('final_answer(r)')]))
    signals = _run(manager)
    assert signals.exhausted_sub == {"researcher": 1}
    assert signals.exhausted_top == 0
    assert signals.tools_used.get("researcher") == 1
    flags = health.evaluate({"status": "completed"}, signals)
    assert "subagent_forced_answer" in flags and "step_budget_hit" not in flags

    looping = _agent([code('lookup(q="again")')], max_steps=2)
    signals = _run(looping)
    assert signals.exhausted_top == 1 and not signals.exhausted_sub
    assert "step_budget_hit" in health.evaluate({"status": "needs_attention"}, signals)


def test_outside_a_job_nothing_is_recorded():
    agent = _agent([code('final_answer("x")')])
    health.register(agent)
    agent.run("chat ui run")  # no collect(): must not raise or record
    with health.collect() as signals:
        pass
    assert signals.steps == 0


def test_register_is_idempotent():
    agent = _agent([code('lookup(q="a")\nfinal_answer("x")')])
    health.register(agent)
    health.register(agent)
    signals = _run(agent)
    assert signals.steps == 1 and signals.tool_calls == 1


def test_many_step_errors():
    s = health.JobHealth(steps=4, step_errors=3, tool_calls=2)
    assert "many_step_errors" in health.evaluate({"status": "failed"}, s)
    assert "many_step_errors" not in health.evaluate(
        {"status": "failed"}, health.JobHealth(steps=10, step_errors=3, tool_calls=2))


def test_record_health_writes_job_and_notifies(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "_jobs_dir", tmp_path)
    sent = []
    monkeypatch.setattr(jobs, "_notify", lambda event, job: sent.append((event, job)))
    job = {"id": "job-1", "status": "completed", "brief": {"objective": "o"},
           "report": {"status": "completed", "summary": "s"}}
    jobs._save(job)
    jobs._record_health("job-1", health.JobHealth(steps=3))
    saved = json.loads((tmp_path / "job-1.json").read_text())
    assert saved["health"]["flags"] == ["no_tool_calls"]
    assert saved["status"] == "completed"  # flags never change status
    assert [e for e, _ in sent] == ["job.flagged"]

    sent.clear()
    jobs._record_health("job-1", health.JobHealth(steps=3, tool_calls=2))
    assert json.loads((tmp_path / "job-1.json").read_text())["health"]["flags"] == []
    assert sent == []


def test_record_health_never_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "_jobs_dir", tmp_path / "missing")
    jobs._record_health("job-x", health.JobHealth())  # no record: quietly ignored
