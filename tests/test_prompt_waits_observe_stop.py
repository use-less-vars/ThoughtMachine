# tests/test_prompt_waits_observe_stop.py
"""STOP-observation pin for the two security-prompt approval waits.

Both approval waits are 120-second blocking waits in the middle of a turn:

* ``security.security_gate.check_required_categories`` -- the ASK-category
  security prompt (``queue.Queue.get``);
* ``tools.host_bash_tool.HostBashTool._request_approval`` -- the host_bash
  operator approval prompt.

A STOP must reach BOTH: a Stop press may never sit behind a 120-second prompt
wait.  Each wait therefore slices its blocking ``get`` and checks the turn's
STOP between slices; the STOP path returns the SAME deny shape as the existing
timeout path (only the named cause differs), and the pending-prompt registry
entry is dropped exactly as on the timeout path.

This file pins, with real wall-clock waits (no fake clock):

* the ASK prompt wait returns a deny whose message names the stop cause
  (``cancelled (turn stopped)``) WELL inside :data:`STOP_GRACE` seconds when a
  STOP is raised mid-wait, and leaves no pending-registry entry behind;
* the host_bash approval wait returns ``denied`` under the same conditions;
* the positive controls -- no STOP + an answer arrives -> ``allow`` /
  ``approved``, no STOP + no answer -> ``timed out`` / ``timeout`` -- prove the
  slicing did not break the answered or the expired wait.

Only STOP is observed, never PAUSE: both waits are user-facing questions, and a
pause does not answer a question.  No test here asserts PAUSE behaviour,
because there is none to assert.
"""

from __future__ import annotations

import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from security import security_gate as security_gate_module
from security.security_gate import _pending_security_requests, check_required_categories
from tools import cancellation
from tools.host_bash_tool import HostBashTool

# A STOP must be observed well inside this many seconds.  The unsliced wait is
# PROMPT_TIMEOUT / HOST_BASH_APPROVAL_TIMEOUT = 120.0 seconds.
STOP_GRACE = 2.0

# How long the test lets the wait sit before raising the STOP: long enough that
# the wait is genuinely blocked inside its slice, short enough to keep the test
# fast.
STOP_DELAY = 0.2


# ---------------------------------------------------------------------------
# fixtures + helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def unbound_signals_thread():
    """Guarantee this thread has NO stop/pause binding after every test.

    The bindings are THREAD-LOCAL (``tools.cancellation``), so a test that
    binds an event must drop it again or the next test on this worker inherits
    it.
    """
    cancellation.bind_stop_event(None)
    cancellation.bind_pause_event(None)
    try:
        yield
    finally:
        cancellation.bind_stop_event(None)
        cancellation.bind_pause_event(None)
        cancellation.unbind()


def _gate_call(bus=None):
    """One ASK-category call into the gate (the prompt wait is inside it)."""
    # The requirement names the ONE declared entry of the ``network``
    # resource (``use``), and the session grant is the canonical ENTRY MAP
    # spelling of the same ASK policy.
    return check_required_categories(
        ["network:use"],
        {"network": {"use": "ask"}},
        "NetworkTool",
        {"url": "http://example.com"},
        "Makes an outbound request",
        bus if bus is not None else MagicMock(),
        agent_id="1",
        session_id="sess_1",
    )


def _run_bound_in_thread(stop_event, fn):
    """Run *fn* on a fresh thread with *stop_event* bound as that thread's STOP.

    The STOP binding is THREAD-LOCAL, so the wait has to run on a thread that
    binds it -- which is also the real shape: the worker thread running the
    turn is the one blocked in the wait, while the controller sets the shared
    event from another thread.
    """

    def _worker():
        cancellation.bind_stop_event(stop_event)
        try:
            fn()
        finally:
            cancellation.bind_stop_event(None)
            cancellation.bind_pause_event(None)
            cancellation.unbind()

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()
    return thread


def _make_tool(tmp_path, monkeypatch):
    """A HostBashTool wired to a tmp vault + tmp audit log (no real vault)."""
    vault = tmp_path / "vault"
    ws_cfg = vault / "workspaces" / "ws1"
    ws_cfg.mkdir(parents=True, exist_ok=True)
    (ws_cfg / "config.json").write_text(
        '{"allow_host_resources": true}', encoding="utf-8"
    )
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(vault))
    return HostBashTool(
        command="echo hello",
        effective_permissions={"host_bash": "ask"},
        session_permissions=None,
        agent_config={"workspace_id": "ws1", "log_dir": str(tmp_path / "audit")},
        session_id="sess1",
        workspace_path=None,
        audit_log_path=None,
        is_worker_context=False,
    )


# ---------------------------------------------------------------------------
# the gate's ASK prompt wait
# ---------------------------------------------------------------------------


def test_gate_prompt_wait_observes_stop(unbound_signals_thread):
    """STOP raised mid-wait: the ASK prompt returns a deny naming the stop."""
    stop = threading.Event()
    bus = MagicMock()
    results = []

    thread = _run_bound_in_thread(stop, lambda: results.append(_gate_call(bus)))
    started = time.monotonic()
    time.sleep(STOP_DELAY)
    assert not results, "gate returned before STOP was raised: it must wait for the answer"
    stop.set()
    thread.join(timeout=STOP_GRACE + 3)
    elapsed = time.monotonic() - started

    assert not thread.is_alive(), "STOP did not release the ASK prompt wait"
    assert len(results) == 1
    ok, msg = results[0]
    assert ok is False
    assert "cancelled (turn stopped)" in msg
    assert "network:use" in msg
    assert "'NetworkTool'" in msg
    assert "timed out" not in msg
    assert elapsed < STOP_GRACE, f"STOP took {elapsed:.2f}s to reach the prompt wait"

    # Same one-shot cleanup as the timeout path: no pending-prompt entry left.
    request_id = bus.publish.call_args[0][0].data["request_id"]
    assert request_id not in _pending_security_requests


def test_gate_prompt_wait_still_allows_when_answered_and_not_stopped(
    unbound_signals_thread,
):
    """No STOP + an answer arrives -> the prompt is still ALLOWED (no denial)."""
    stop = threading.Event()  # bound, NEVER set
    cancellation.bind_stop_event(stop)

    with patch("security.security_gate.queue.Queue") as mock_queue_cls:
        mock_q = MagicMock()
        mock_q.get.return_value = {"approved": True, "remember": False}
        mock_queue_cls.return_value = mock_q
        ok, msg = _gate_call()

    assert ok is True
    assert msg == ""
    assert mock_q.get.called


def test_gate_prompt_wait_still_times_out_without_stop(
    unbound_signals_thread, monkeypatch
):
    """No STOP + no answer -> the deadline still fires with the timeout deny."""
    monkeypatch.setattr(security_gate_module, "PROMPT_TIMEOUT", 0.05)
    stop = threading.Event()  # bound, NEVER set
    cancellation.bind_stop_event(stop)

    started = time.monotonic()
    ok, msg = _gate_call()
    elapsed = time.monotonic() - started

    assert ok is False
    assert "security prompt timed out" in msg
    assert "stopped" not in msg
    assert elapsed < STOP_GRACE


# ---------------------------------------------------------------------------
# the host_bash approval wait
# ---------------------------------------------------------------------------


def _capture_host_bash_prompts():
    """Subscribe a capture callback for host_bash prompts on the global bus."""
    from agent.events import EventType, global_event_bus

    captured = []

    def _capture(ev):
        if (
            getattr(ev, "type", None) == EventType.SECURITY_PROMPT
            and ev.data.get("tool_name") == "host_bash"
        ):
            captured.append(ev)

    global_event_bus.subscribe(None, _capture)
    return captured, _capture


def test_host_bash_approval_wait_observes_stop(tmp_path, monkeypatch, unbound_signals_thread):
    """STOP raised mid-wait: the host_bash approval returns ``denied`` fast."""
    from agent.events import global_event_bus

    tool = _make_tool(tmp_path, monkeypatch)
    captured, callback = _capture_host_bash_prompts()
    stop = threading.Event()
    results = []
    try:
        thread = _run_bound_in_thread(
            stop, lambda: results.append(tool._request_approval("echo hello"))
        )
        started = time.monotonic()
        time.sleep(STOP_DELAY)
        assert not results, "host_bash approval returned before STOP was raised"
        stop.set()
        thread.join(timeout=STOP_GRACE + 3)
        elapsed = time.monotonic() - started
    finally:
        global_event_bus.unsubscribe(callback)

    assert not thread.is_alive(), "STOP did not release the host_bash approval wait"
    assert results == ["denied"]
    assert elapsed < STOP_GRACE

    # The prompt was still published, and its registry entry is gone.
    request_id = captured[0].data["request_id"]
    assert request_id not in _pending_security_requests


def test_host_bash_approval_wait_still_approves_when_answered_and_not_stopped(
    tmp_path, monkeypatch, unbound_signals_thread
):
    """No STOP + a real resolved answer -> ``approved``."""
    from agent.events import global_event_bus
    from thoughtmachine.security import resolve_security_prompt

    tool = _make_tool(tmp_path, monkeypatch)
    captured, callback = _capture_host_bash_prompts()
    stop = threading.Event()  # bound, NEVER set
    results = []
    try:
        thread = _run_bound_in_thread(
            stop, lambda: results.append(tool._request_approval("echo hello"))
        )
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not captured:
            time.sleep(0.02)
        assert captured, "host_bash SecurityPromptEvent was not published"
        resolve_security_prompt(captured[0].data["request_id"], True, False)
        thread.join(timeout=STOP_GRACE + 3)
    finally:
        global_event_bus.unsubscribe(callback)

    assert not thread.is_alive()
    assert results == ["approved"]


def test_host_bash_approval_wait_still_times_out_without_stop(
    tmp_path, monkeypatch, unbound_signals_thread
):
    """No STOP + no answer -> the deadline still returns ``timeout``."""
    from agent.events import global_event_bus

    monkeypatch.setenv("HOST_BASH_APPROVAL_TIMEOUT", "0.05")
    tool = _make_tool(tmp_path, monkeypatch)
    captured, callback = _capture_host_bash_prompts()
    stop = threading.Event()  # bound, NEVER set
    results = []
    try:
        thread = _run_bound_in_thread(
            stop, lambda: results.append(tool._request_approval("echo hello"))
        )
        started = time.monotonic()
        thread.join(timeout=STOP_GRACE + 3)
        elapsed = time.monotonic() - started
    finally:
        global_event_bus.unsubscribe(callback)

    assert not thread.is_alive()
    assert results == ["timeout"]
    assert elapsed < STOP_GRACE
    assert captured[0].data["request_id"] not in _pending_security_requests
