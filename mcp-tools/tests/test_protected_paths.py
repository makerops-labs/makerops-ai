"""propose_code_change refuses paths listed in the repo's PROTECTED_PATHS."""

from pathlib import Path

import pytest

from tools import agents_domain, config

REAL_LIST = Path(__file__).resolve().parents[2] / "PROTECTED_PATHS"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    (tmp_path / "PROTECTED_PATHS").write_text(REAL_LIST.read_text())
    monkeypatch.setattr(config, "REPO_ROOT", tmp_path)
    return tmp_path


@pytest.mark.parametrize("path", [
    "evals/tasks.yaml",
    "evals/scoring.py",
    "mcp-tools/tools/policy.py",
    "mcp-tools/server.py",
    "smolagents/agents/citations.py",
    "smolagents/agents/jobs.py",
    "mcp-tools/tools/taint.py",
    "smolagents/agents/telemetry.py",
    "smolagents/agents/health.py",
    "phoenix/docker-compose.yml",
    "redeploy/main.py",
    ".github/workflows/ci.yml",
    "PROTECTED_PATHS",
    "smolagents/../evals/run.py",          # normalised before matching
])
def test_protected_paths_are_refused(repo, path):
    result = agents_domain._resolve_repo_path(path)
    assert isinstance(result, str) and "protected" in result


@pytest.mark.parametrize("path", [
    "smolagents/agents/manager.py",
    "docs/guidance/README.md",
    "mcp-tools/tools/outline.py",
    "evalsX/notes.md",                      # prefix match is per directory
])
def test_other_paths_are_allowed(repo, path):
    assert isinstance(agents_domain._resolve_repo_path(path), Path)


def test_missing_list_refuses_everything(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "REPO_ROOT", tmp_path)
    result = agents_domain._resolve_repo_path("smolagents/agents/manager.py")
    assert isinstance(result, str) and "fails closed" in result
