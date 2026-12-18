"""Idempotent writes: a worker job repeating a call does not write twice."""

import time

import pytest

from tools import config, policy, taint

JOB = "job-123"


@pytest.fixture
def in_job(monkeypatch):
    def set_key(key=JOB):
        monkeypatch.setattr(taint, "current_key", lambda: key)
    set_key()
    return set_key


def _call(kind, *, tool="demo_write", params=None, target_id=None, domain="demo"):
    return policy.apply_policy(domain=domain, tool=tool, action_kind=kind,
                               summary=f"{kind} something",
                               params=params if params is not None else {"x": 1},
                               target_id=target_id)


def _pending_id(result: str) -> str:
    assert result.startswith("PENDING APPROVAL #"), result
    return result.split("#", 1)[1].split(":", 1)[0]


def test_repeated_create_runs_once(spy_executor, in_job):
    spy = spy_executor("demo", "demo_write")
    first = _call("create")
    second = _call("create")
    assert len(spy.calls) == 1
    assert second.startswith("done")
    assert "idempotent" in second and "idempotent" not in first
    events = [e["event"] for e in policy.read_audit()]
    assert "action.deduplicated" in events


def test_different_arguments_both_run(spy_executor, in_job):
    spy = spy_executor("demo", "demo_write")
    _call("create", params={"x": 1})
    _call("create", params={"x": 2})
    assert len(spy.calls) == 2


def test_argument_order_does_not_matter(spy_executor, in_job):
    spy = spy_executor("demo", "demo_write")
    _call("create", params={"a": 1, "b": 2})
    _call("create", params={"b": 2, "a": 1})
    assert len(spy.calls) == 1


def test_another_job_is_not_deduplicated(spy_executor, in_job):
    spy = spy_executor("demo", "demo_write")
    _call("create")
    in_job("job-456")
    _call("create")
    assert len(spy.calls) == 2


def test_calls_without_a_job_key_always_run(spy_executor, in_job):
    spy = spy_executor("demo", "demo_write")
    in_job(None)
    _call("create")
    _call("create")
    assert len(spy.calls) == 2


def test_exempt_tool_repeats(spy_executor, in_job):
    spy = spy_executor("project", "project_run_command")
    _call("create", domain="project", tool="project_run_command")
    _call("create", domain="project", tool="project_run_command")
    assert len(spy.calls) == 2


def test_updates_are_not_replayed(spy_executor, in_job):
    """A revert (A → B → A) must still write A the second time."""
    spy = spy_executor("demo", "demo_write")
    policy.record_created("demo", "doc-1")  # agent-owned → notify tier
    _call("update", target_id="doc-1", params={"body": "A"})
    _call("update", target_id="doc-1", params={"body": "B"})
    _call("update", target_id="doc-1", params={"body": "A"})
    assert len(spy.calls) == 3


def test_failed_call_can_be_retried(spy_executor, in_job):
    spy = spy_executor("demo", "demo_write")
    spy.result = "ERROR: upstream down"
    _call("create")
    spy.result = "done"
    assert _call("create").startswith("done")
    assert len(spy.calls) == 2


def test_repeated_gated_call_reuses_pending_approval(spy_executor, in_job):
    spy_executor("demo", "demo_write")
    first = _call("effect")
    second = _call("effect")
    assert _pending_id(second) == _pending_id(first)
    assert len(policy.list_actions("pending")) == 1


def test_repeated_gated_update_reuses_pending_approval(spy_executor, in_job):
    spy_executor("demo", "demo_write")
    first = _call("update", target_id="user-doc")
    second = _call("update", target_id="user-doc")
    assert _pending_id(second) == _pending_id(first)


def test_held_update_revert_queues_again(spy_executor, in_job):
    """A → B → A on user content: the revert is a new approval, not A's."""
    spy_executor("demo", "demo_write")
    a = _pending_id(_call("update", target_id="user-doc", params={"body": "A"}))
    b = _pending_id(_call("update", target_id="user-doc", params={"body": "B"}))
    a2 = _pending_id(_call("update", target_id="user-doc", params={"body": "A"}))
    assert len({a, b, a2}) == 3


def test_approved_effect_is_not_repeated(spy_executor, in_job):
    spy = spy_executor("demo", "demo_write")
    action_id = _pending_id(_call("effect"))
    ok, _ = policy.resolve_action(action_id, approve=True)
    assert ok and len(spy.calls) == 1
    again = _call("effect")
    assert len(spy.calls) == 1
    assert "approved" in again and not again.startswith("PENDING")


def test_rejected_action_is_reported_not_requeued(spy_executor, in_job):
    spy_executor("demo", "demo_write")
    action_id = _pending_id(_call("effect"))
    policy.resolve_action(action_id, approve=False)
    again = _call("effect")
    assert again.startswith("REJECTED")
    assert len(policy.list_actions("pending")) == 0


def test_expired_approval_queues_a_new_one(spy_executor, in_job, monkeypatch):
    spy_executor("demo", "demo_write")
    first = _pending_id(_call("effect"))
    action = policy.get_action(first)
    action["created_ts"] = time.time() - 48 * 3600
    policy._save_action(action)
    second = _pending_id(_call("effect"))
    assert second != first


def test_memory_expires(spy_executor, in_job, monkeypatch):
    spy = spy_executor("demo", "demo_write")
    _call("create")
    monkeypatch.setattr(config, "IDEMPOTENCY_TTL_HOURS", -1.0)
    _call("create")
    assert len(spy.calls) == 2


def test_tainted_job_hold_is_deduplicated(spy_executor, in_job):
    """A taint-promoted create is held once, not once per retry."""
    spy_executor("outline", "outline_create_document")
    taint.mark(JOB, "fetch_url")
    first = _call("create", domain="outline", tool="outline_create_document")
    second = _call("create", domain="outline", tool="outline_create_document")
    assert _pending_id(first) == _pending_id(second)
