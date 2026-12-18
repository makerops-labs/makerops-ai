"""Restart resume (agents/jobs.py): a job cut off by a worker restart is
re-queued with its step journal, a bounded number of times."""

import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("smolagents")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from smolagents.memory import ActionStep, PlanningStep, ToolCall  # noqa: E402
from smolagents.monitoring import Timing  # noqa: E402

from agents import config, jobs  # noqa: E402


@pytest.fixture
def queue(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "_jobs_dir", tmp_path)
    monkeypatch.setattr(config, "RESTART_RESUMES", 1)
    events, stuck = [], []
    monkeypatch.setattr(jobs, "_notify", lambda event, job: events.append(event))
    for kind in ("debate", "devteam", "hardware"):
        monkeypatch.setattr(jobs, f"_mark_{kind}_stuck",
                            lambda job, report, kind=kind: stuck.append(kind))

    def put(job_id="job-1", **fields):
        job = {"id": job_id, "status": "running", "created_at": "t", **fields}
        (tmp_path / f"{job_id}.json").write_text(json.dumps(job))

    def get(job_id="job-1"):
        return json.loads((tmp_path / f"{job_id}.json").read_text())

    return put, get, events, stuck


def test_interrupted_job_is_requeued_once(queue):
    put, get, events, stuck = queue
    put()
    jobs._recover_stale()
    job = get()
    assert job["status"] == "queued" and job["restarts"] == 1
    assert events == ["job.resumed"]
    assert [j["id"] for j in jobs._queued_jobs()] == ["job-1"]

    job["status"] = "running"                      # cut off again
    (jobs._jobs_dir / "job-1.json").write_text(json.dumps(job))
    jobs._recover_stale()
    job = get()
    assert job["status"] == "failed" and job["error"] == "worker restarted mid-job"
    assert events == ["job.resumed", "job.failed"]


def test_session_phase_resumes_without_parking_the_session(queue):
    put, get, events, stuck = queue
    put(devteam={"session_id": "s1", "phase_index": 2, "phase_name": "build"})
    jobs._recover_stale()
    assert get()["status"] == "queued" and stuck == []


def test_resumes_disabled_keeps_the_old_behaviour(queue, monkeypatch):
    put, get, events, stuck = queue
    monkeypatch.setattr(config, "RESTART_RESUMES", 0)
    put(hardware={"session_id": "h1", "phase_index": 0, "phase_name": "req"})
    jobs._recover_stale()
    assert get()["status"] == "failed" and stuck == ["hardware"]


def test_liaison_turns_are_never_resumed(queue):
    put, get, events, stuck = queue
    put(liaison={"session": "x"})
    jobs._recover_stale()
    assert get()["status"] == "failed"


def test_other_statuses_are_untouched(queue):
    put, get, events, stuck = queue
    put(status="completed")
    jobs._recover_stale()
    assert get()["status"] == "completed" and events == []


def _action(n, name, args, obs="", error=None):
    step = ActionStep(step_number=n, timing=Timing(start_time=0.0),
                      tool_calls=[ToolCall(name=name, arguments=args, id=f"c{n}")],
                      observations=obs)
    step.error = error
    return step


def test_journal_entries_are_short_and_skip_planning():
    entry = jobs._journal_entry(_action(3, "web_search", {"query": "x" * 500},
                                        obs="y" * 2000), segment=2)
    assert entry["step"] == 3 and entry["segment"] == 2
    assert entry["calls"][0].startswith('web_search({"query": "xxx')
    assert len(entry["calls"][0]) < 230 and len(entry["observation"]) <= 401
    assert jobs._journal_entry(PlanningStep(model_input_messages=[], model_output_message=None,
                                            plan="p", timing=Timing(start_time=0.0)), 1) is None


def test_resumed_task_lists_the_last_steps(tmp_path):
    workspace = tmp_path / "job-1" / "workspace"
    workspace.mkdir(parents=True)
    job = {"id": "job-1", "brief": {"objective": "o"}, "segments": 1}
    path = jobs._journal_path(job, workspace)
    for n in range(1, 10):
        jobs._append_journal(path, jobs._journal_entry(
            _action(n, "outline_create_document", {"title": f"t{n}"}, obs=f"made {n}"), 1))
    jobs._append_journal(path, jobs._journal_entry(
        _action(10, "fetch_url", {"url": "u"}, error="timeout"), 1))

    assert "RESUMED" not in jobs._format_task(job, workspace)   # a normal run
    job["restarts"] = 1
    task = jobs._format_task(job, workspace)
    assert "RESUMED AFTER A WORKER RESTART" in task
    assert "stopped after step 10 of segment 1" in task
    assert "step 5:" in task and "step 4:" not in task          # last 6 only
    assert "ERROR timeout" in task
    assert path.parent == workspace.parent                       # not in the listing


def test_resume_without_a_journal(tmp_path):
    workspace = tmp_path / "w"
    workspace.mkdir()
    lines = jobs._resume_lines({"id": "j", "restarts": 1}, workspace)
    assert "No steps were recorded" in lines[-1]


def test_worker_journals_each_step_of_a_real_run(tmp_path, monkeypatch):
    """_run_job's step callback writes the journal a resume reads back."""
    from smolagents import ToolCallingAgent

    from tests.test_guard import RepeatingModel, lookup
    monkeypatch.setattr(jobs, "_jobs_dir", tmp_path)
    monkeypatch.setattr(jobs, "_notify", lambda event, job: None)
    monkeypatch.setattr(config, "LOOP_REPEAT_STOP", 3)
    agent = ToolCallingAgent(tools=[lookup], model=RepeatingModel(), max_steps=10,
                             verbosity_level=0)
    job = {"id": "job-9", "status": "queued", "created_at": "t",
           "brief": {"objective": "find it"}}
    jobs._run_job({"manager": agent}, job)
    assert job["status"] == "needs_attention"            # the guard stopped the loop
    rows = [json.loads(r) for r in
            (tmp_path / "job-9" / "steps-job-9.jsonl").read_text().splitlines()]
    assert [r["step"] for r in rows] == [1, 2, 3]
    assert rows[0]["calls"] == ['lookup({"query": "same"})']
    assert "nothing found" in rows[0]["observation"]


def test_paused_job_resumes_without_using_up_restarts(queue):
    put, get, events, stuck = queue
    put(restarts=1)                                # restart budget already spent
    jobs._pause_marker().touch()
    jobs._recover_stale()
    job = get()
    assert job["status"] == "queued" and job["pauses"] == 1 and job["restarts"] == 1
    assert not jobs._pause_marker().exists(), "the marker is consumed"
    job["status"] = "running"                      # paused again later
    (jobs._jobs_dir / "job-1.json").write_text(json.dumps(job))
    jobs._pause_marker().touch()
    jobs._recover_stale()
    assert get()["pauses"] == 2 and get()["status"] == "queued"


def test_marker_without_running_jobs_is_cleared(queue):
    jobs._pause_marker().touch()
    jobs._recover_stale()
    assert not jobs._pause_marker().exists()


def test_paused_liaison_turn_still_fails(queue):
    put, get, events, stuck = queue
    put(liaison={"session": "x"})
    jobs._pause_marker().touch()
    jobs._recover_stale()
    assert get()["status"] == "failed"


def test_paused_job_is_told_its_last_steps(tmp_path):
    workspace = tmp_path / "w"
    workspace.mkdir()
    lines = jobs._resume_lines({"id": "j", "pauses": 1}, workspace)
    assert "RESTART OR PAUSE" in lines[0]
