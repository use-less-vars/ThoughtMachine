"""A PAUSE that lands during a ``bounded_sync`` tool call releases the waiter.

Measured on dev 7216da3f (`.thoughtmachine/working_docs/p0-pause-remaining-2026-12-30.md` §2b):
a ``bounded_sync`` tool (Contract 12) runs on a daemon worker thread and the
executor joins that thread ONCE for the whole ``bounded_sync_deadline_seconds()``
budget (`agent/core/tool_executor.py::_run_under_signal_class`).  A pause is
sampled only BETWEEN calls (`tool_executor.py:463-464`), so a pause raised while
a bounded-sync call is in flight is noticed only after the call ends -- and the
call ends only at its deadline.  Worst-case pause latency there is therefore the
whole deadline, not the pause event.

The pinned behaviour: the join is SLICED and breaks on the bound pause event,
returning the EXISTING paused envelope (`_paused_tool_content`) instead of
waiting out the deadline.  The ordering is load-bearing (audit D16, the same rule
as `tools/workspace/worker_thread.py:3386-3390`): the interrupt check PRECEDES
the deadline check, so a pause is reported as a pause and never as a timeout.

Residual stated honestly, NOT pinned as a pass: the daemon thread is ABANDONED,
not killed -- Python cannot kill a thread.  These tests therefore assert only
the WAITER's envelope and never assert that the tool body was stopped.

Stop (the turn's halt) is a DIFFERENT signal and this patch does not touch it:
a stop mid-call keeps today's outcome exactly (the call abandons at its deadline
with `failure_reason='tool_timeout'`), because returning the *paused* envelope on
a STOP would announce a terminal stop in resumable vocabulary.
"""
from __future__ import annotations

import importlib
import json
import pathlib
import sys
import threading
import time

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

SIGNAL_MODULE = "agent.core.tool_signal_classes"
EXECUTOR_MODULE = "agent.core.tool_executor"


def _signal_module():
    return importlib.import_module(SIGNAL_MODULE)


def _executor_module():
    return importlib.import_module(EXECUTOR_MODULE)


#: ``signal_class`` must be a CLASS attribute: ``signal_class_for`` reads it off
#: the CLASS, and a double that declares nothing runs INLINE (the test-double
#: escape hatch), which would measure the tool body instead of the executor.
_BOUNDED_SYNC = _signal_module().BOUNDED_SYNC


class _SlowBoundedSyncTool:
    """A bounded-sync tool double that blocks until it is RELEASED.

    It blocks on an event (not ``time.sleep``) so the test can release the
    abandoned daemon thread at teardown instead of leaking it for 30 s.
    """

    name = "container_status"
    signal_class = _BOUNDED_SYNC

    def __init__(self):
        self.released = threading.Event()

    def execute(self):  # noqa: D102 - test double
        self.released.wait(30)
        return "never"


@pytest.fixture(autouse=True)
def _unbound_signals_thread():
    """The signal bindings are THREAD-LOCAL: drop them after every test."""
    from tools import cancellation

    cancellation.bind_pause_event(None)
    cancellation.bind_stop_event(None)
    try:
        yield
    finally:
        cancellation.bind_pause_event(None)
        cancellation.bind_stop_event(None)
        cancellation.unbind()


# ---------------------------------------------------------------------------
# (a) pause mid-call: the waiter is released WELL BEFORE the deadline
# ---------------------------------------------------------------------------

def test_pause_mid_bounded_sync_call_returns_the_paused_envelope(monkeypatch):
    """A pause during a bounded-sync call returns the paused envelope, fast."""
    from tools.cancellation import bind_pause_event

    monkeypatch.setenv("TM_BOUNDED_SYNC_DEADLINE_SECONDS", "30")

    executor_module = _executor_module()
    executor = object.__new__(executor_module.ToolExecutor)
    tool = _SlowBoundedSyncTool()
    pause_event = threading.Event()          # cleared = running, set = paused
    bind_pause_event(pause_event)

    timer = threading.Timer(0.3, pause_event.set)
    started = time.monotonic()
    try:
        timer.start()
        content = executor._run_under_signal_class(
            tool, _SlowBoundedSyncTool, "container_status",
        )
        elapsed = time.monotonic() - started
    finally:
        timer.cancel()
        # Residual: the daemon thread is abandoned, NOT killed.  Releasing the
        # double only lets it finish on its own; nothing here asserts a kill.
        tool.released.set()

    assert elapsed < 2.0, (
        "a pause during a bounded-sync call waited for the 30 s deadline "
        f"instead of the pause event: {elapsed:.2f}s"
    )
    payload = json.loads(content)
    assert payload["status"] == "interrupted", payload
    assert payload["interrupted"] is True, payload
    assert payload["reason"] == "paused", payload


# ---------------------------------------------------------------------------
# (d) the envelope REUSED, no new vocabulary invented
# ---------------------------------------------------------------------------

def test_the_paused_envelope_is_the_existing_one(monkeypatch):
    """The returned envelope is the between-calls paused shape, unchanged."""
    from tools.cancellation import bind_pause_event

    monkeypatch.setenv("TM_BOUNDED_SYNC_DEADLINE_SECONDS", "5")

    executor_module = _executor_module()
    executor = object.__new__(executor_module.ToolExecutor)
    tool = _SlowBoundedSyncTool()
    pause_event = threading.Event()
    bind_pause_event(pause_event)

    timer = threading.Timer(0.2, pause_event.set)
    try:
        timer.start()
        content = executor._run_under_signal_class(
            tool, _SlowBoundedSyncTool, "container_status",
        )
    finally:
        timer.cancel()
        tool.released.set()  # abandoned thread, not killed

    payload = json.loads(content)
    assert set(payload) == {
        "status", "interrupted", "reason", "skipped", "message",
    }, f"the pause envelope gained or lost keys: {sorted(payload)}"
    assert payload["skipped"] is True, payload
    assert isinstance(payload["message"], str) and payload["message"], payload


# ---------------------------------------------------------------------------
# (b) control: NO pause -> the deadline still produces the timeout outcome
# ---------------------------------------------------------------------------

def test_without_a_pause_the_deadline_still_produces_tool_timeout(monkeypatch):
    """Control: the bounded-sync deadline behaviour is unchanged."""
    from tools.cancellation import bind_pause_event

    monkeypatch.setenv("TM_BOUNDED_SYNC_DEADLINE_SECONDS", "0.2")

    executor_module = _executor_module()
    executor = object.__new__(executor_module.ToolExecutor)
    tool = _SlowBoundedSyncTool()
    bind_pause_event(threading.Event())      # bound, never set

    started = time.monotonic()
    try:
        with pytest.raises(executor_module.ToolDeadlineExceeded) as excinfo:
            executor._run_under_signal_class(
                tool, _SlowBoundedSyncTool, "container_status",
            )
        elapsed = time.monotonic() - started
    finally:
        tool.released.set()

    assert excinfo.value.failure_reason == "tool_timeout"
    assert elapsed < 5.0, f"the deadline did not bound the call: {elapsed:.1f}s"


# ---------------------------------------------------------------------------
# (c) STOP mid-call: today's outcome, pinned as UNCHANGED
# ---------------------------------------------------------------------------

def test_a_stop_mid_call_leaves_the_bounded_sync_outcome_unchanged(monkeypatch):
    """A STOP is a different signal: the abandon path is byte-for-byte today's.

    Today the bounded-sync join does not observe the stop event at all, so a stop
    mid-call still ends at the DEADLINE with ``failure_reason='tool_timeout'``.
    This patch deliberately adds no stop branch: the paused envelope must never
    be used to announce a terminal stop, and minting a stop envelope inside the
    abandon path would be new vocabulary, not the smallest patch.
    """
    from tools.cancellation import bind_stop_event

    monkeypatch.setenv("TM_BOUNDED_SYNC_DEADLINE_SECONDS", "0.5")

    executor_module = _executor_module()
    executor = object.__new__(executor_module.ToolExecutor)
    tool = _SlowBoundedSyncTool()
    stop_event = threading.Event()
    bind_stop_event(stop_event)

    timer = threading.Timer(0.05, stop_event.set)
    started = time.monotonic()
    try:
        timer.start()
        with pytest.raises(executor_module.ToolDeadlineExceeded) as excinfo:
            executor._run_under_signal_class(
                tool, _SlowBoundedSyncTool, "container_status",
            )
        elapsed = time.monotonic() - started
    finally:
        timer.cancel()
        tool.released.set()

    assert excinfo.value.failure_reason == "tool_timeout"
    assert elapsed >= 0.35, (
        "a stop ended the bounded-sync wait before its deadline -- that is a "
        f"behaviour CHANGE, not today's outcome: {elapsed:.2f}s"
    )
