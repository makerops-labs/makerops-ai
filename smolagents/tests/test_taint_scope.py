"""The worker names each job on every MCP call so mcp-tools can track
prompt-injection taint (mcp-tools/tools/taint.py)."""

import sys
from pathlib import Path

import httpx
import pytest

pytest.importorskip("smolagents")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # the image runs from smolagents/

from agents import jobs, tools  # noqa: E402


def _sent_headers() -> httpx.Headers:
    request = httpx.Request("POST", "http://mcp-tools/mcp/web/")
    return next(tools._TaintKeyAuth().auth_flow(request)).headers


def test_header_only_inside_a_job_scope():
    assert tools.TAINT_HEADER not in _sent_headers()
    with tools.taint_scope("job:job-1-abc123"):
        assert _sent_headers()[tools.TAINT_HEADER] == "job:job-1-abc123"
    assert tools.TAINT_HEADER not in _sent_headers()


def test_scope_resets_after_an_exception():
    with pytest.raises(RuntimeError), tools.taint_scope("job:x"):
        raise RuntimeError("job crashed")
    assert tools.TAINT_HEADER not in _sent_headers()


@pytest.mark.parametrize("job, key", [
    ({"id": "job-1-aaaaaa"}, "job:job-1-aaaaaa"),
    ({"id": "job-2-bbbbbb", "devteam": {"session_id": "dt-1", "phase_index": 2}}, "devteam:dt-1"),
    ({"id": "job-3-cccccc", "hardware": {"session_id": "hw-1"}}, "hardware:hw-1"),
    ({"id": "job-4-dddddd", "debate": {"session_id": "db-1", "round": 3}}, "debate:db-1"),
    ({"id": "job-5-eeeeee", "liaison": {"user_id": "u1"}}, "job:job-5-eeeeee"),
])
def test_taint_key_follows_the_engagement(job, key):
    assert jobs._taint_key(job) == key
