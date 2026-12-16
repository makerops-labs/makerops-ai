"""The worker's per-job health flags (smolagents/agents/health.py) reach the
owner: job status/result tools, history lines, and the inbox card."""

import ast
import json
from pathlib import Path

import pytest

import server
from tools import agents_domain, jobs_store


def _tool(name):
    obj = getattr(agents_domain, name)
    return getattr(obj, "fn", obj)  # FastMCP tool object or plain function


@pytest.fixture
def job_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs_store, "JOBS_DIR", tmp_path)
    return tmp_path


def _job(job_dir, flags, **extra):
    job = {"id": "job-1-aaaaaa", "status": "completed", "created_at": "2026-12-15T10:00:00+0000",
           "brief": {"objective": "research things"},
           "report": {"status": "completed", "summary": "done"},
           "health": {"flags": flags, "steps": 4, "tool_calls": 0}, **extra}
    (job_dir / f"{job['id']}.json").write_text(json.dumps(job))
    return job


def test_flags_shown_in_status_result_and_history(job_dir):
    job = _job(job_dir, ["no_tool_calls"])
    status = _tool("agent_job_status")(job["id"])
    assert "Health flags" in status and "no_tool_calls" in status
    result = json.loads(_tool("agent_job_result")(job["id"]))
    assert result["health"]["flags"] == ["no_tool_calls"]
    assert "HEALTH FLAGS: no_tool_calls" in agents_domain._job_summary_line(job)


def test_clean_job_shows_no_flags(job_dir):
    job = _job(job_dir, [])
    assert "Health flags" not in _tool("agent_job_status")(job["id"])
    assert "HEALTH FLAGS" not in agents_domain._job_summary_line(job)


def test_job_without_health_record_still_renders(job_dir):
    job = _job(job_dir, [])
    job.pop("health")
    assert "HEALTH" not in agents_domain._job_summary_line(job)
    assert "tool calls" not in server._job_card(job)


def test_inbox_card_explains_flags(job_dir):
    card = server._job_card(_job(job_dir, ["subagent_forced_answer", "made_up_flag"]))
    assert "skipped the final-answer checks" in card
    assert "made_up_flag" in card  # unknown flags still shown, by name
    assert "4 steps, 0 tool calls" in card


def test_flag_texts_cover_every_worker_flag():
    # Read the worker's flag list from its source (no smolagents import
    # here), so a new or renamed flag in health.py fails this test.
    src = Path(__file__).resolve().parents[2] / "smolagents" / "agents" / "health.py"
    tree = ast.parse(src.read_text())
    worker_flags = next(
        {k.value for k in node.value.keys}
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and any(getattr(t, "id", None) == "_EXPLAIN" for t in node.targets))
    assert worker_flags == set(server._HEALTH_FLAG_TEXT)
