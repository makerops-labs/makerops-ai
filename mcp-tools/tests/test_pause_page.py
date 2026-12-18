"""The /pause page: token-protected; Pause writes the flag the smolagents
worker watches, Resume removes it; the page reflects the worker's state."""

import json

import pytest
from starlette.testclient import TestClient

from tools import config, jobs_store

TOKEN = "test-token"


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "APPROVALS_TOKEN", TOKEN)
    monkeypatch.setattr(jobs_store, "JOBS_DIR", tmp_path)
    import server
    return TestClient(server.app, follow_redirects=False)


def test_pause_requires_token(client, tmp_path):
    assert client.get("/pause").status_code == 401
    assert client.post("/pause/pause").status_code == 401
    assert not (tmp_path / "PAUSED").exists()


def test_pause_and_resume_toggle_the_flag(client, tmp_path):
    assert "Running" in client.get(f"/pause?token={TOKEN}").text
    assert client.post("/pause/pause").status_code == 303
    assert (tmp_path / "PAUSED").exists()
    assert "Pausing" in client.get("/pause").text      # worker hasn't stopped yet
    (tmp_path / "pause_state.json").write_text(json.dumps(
        {"state": "paused", "at": "manager step 4", "job_id": "job-1",
         "unloaded": ["qwen4-35b-64k"], "since": "now"}))
    page = client.get("/pause").text
    assert "GPU free" in page and "manager step 4" in page and "qwen4-35b-64k" in page
    assert client.post("/pause/resume").status_code == 303
    assert not (tmp_path / "PAUSED").exists()
    assert "Running" in client.get("/pause").text


def test_unknown_verb_changes_nothing(client, tmp_path):
    client.get(f"/pause?token={TOKEN}")
    assert client.post("/pause/explode").status_code == 400
    assert not (tmp_path / "PAUSED").exists()
