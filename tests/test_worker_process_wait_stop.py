# tests/test_worker_process_wait_stop.py
"""The reply wait in PROCESS mode OBSERVES the bound STOP kill switch (F3).

The bug this file pins
----------------------
``ProcessWorkerRuntime._await_reply_or_pause`` sliced its wait for the PAUSE
signal only. The bound STOP event (``tools.cancellation.active_stop_event``,
which the session bus binds to the TURN-RUNNING thread -- the same thread this
wait runs on) was never read, so an operator stop could not end the wait: the
dispatcher sat out its whole ``timeout`` and then blamed the worker with a
TIMEOUT, whose answer is to KILL it.

What must be true after the fix
-------------------------------
* STOP ends the wait at the NEXT slice, whatever
  :data:`PAUSE_WHILE_IN_FLIGHT_QUERY` says: the policy is about a pause (a
  wind-down that waits for the child's own reply) and says nothing about a
  stop.
* STOP is a verdict about the WAIT, not about the query: the wait returns a
  synthesised INTERRUPTED reply (``_interrupted_reply``) whose envelope says
  ``status='interrupted'`` / ``interrupted=True`` / ``reason='stop'``, in the
  vocabulary :meth:`WorkerThread._interrupted_reply` already emits, so the
  existing terminal-status reader (``_reply_terminal_status``) records the job
  interrupted with ``work_may_still_be_running`` and no new verdict class or
  handler appears anywhere.
* Nothing is written to the child: a stop is turn-scoped. No control frame, no
  cancel -- the query is simply FORGOTTEN (``_pending`` loses the id) so a
  reply the body may still produce is dropped rather than handed to the next
  dispatch (§4.8).
* Unbound, or bound-but-CLEAR, means "no stop": timeout and pause behaviour are
  bit-for-bit what they were.

In-process only: the runtime is a real ``ProcessWorkerRuntime`` that is never
started (no child, no socket, no spawn), and the wait is driven directly with a
``futures.Future`` that nobody resolves. The stop binding is THREAD-LOCAL, so
every test binds on the thread that runs the wait and the fixture clears the
binding afterwards.

Run:  python3 -m pytest tests/test_worker_process_wait_stop.py -q
"""

from __future__ import annotations

import json
import threading
import time
from concurrent import futures
from typing import Any

import pytest

from tools import cancellation
from tools.cancellation import bind_stop_event
from tools.workspace import worker_runtime_process
from tools.workspace.worker_runtime_process import PAUSE_ABANDON
from tools.workspace.worker_runtime_process import PAUSE_HOLD
from tools.workspace.worker_runtime_process import ProcessWorkerRuntime
from tools.workspace.worker_runtime_process import WorkerQueryPaused
from tools.workspace.worker_runtime_process import WorkerRuntimeLost
from tools.workspace.worker_runtime_process import _interrupted_reply
from tools.workspace.worker_runtime_protocol import DispatchQuery
from tools.workspace.worker_runtime_protocol import Reply

WORKER = "alpha"
INSTANCE = 1
EPOCH = 7

QUERY_ID = "job-stop-wait"

#: Long enough that nothing below can be the budget running out.
BUDGET = 30.0

#: A budget the cleared-stop cases run out of, so the test does not wait 30s.
SHORT_BUDGET = 0.3

#: How long the stop is set after the wait began, and the ceiling on how long
#: the wait may take to notice it.
SET_AFTER = 0.2
RETURN_WITHIN = 3.0


@pytest.fixture
def unbound_signals_thread():
    """Guarantee this thread has NO stop/pause binding after every test."""

    cancellation.bind_stop_event(None)
    cancellation.bind_pause_event(None)
    try:
        yield
    finally:
        cancellation.bind_stop_event(None)
        cancellation.bind_pause_event(None)
        cancellation.unbind()


def _runtime() -> ProcessWorkerRuntime:
    """A REAL runtime that is never started: no child, no socket, no spawn."""

    return ProcessWorkerRuntime({"worker": WORKER, "instance": INSTANCE, "epoch": EPOCH})


def _set_later(event: threading.Event, delay: float = SET_AFTER) -> threading.Timer:
    """Set *event* after *delay*, so the wait is BLOCKED when the stop lands."""

    timer = threading.Timer(delay, event.set)
    timer.daemon = True
    timer.start()
    return timer


class _SilentOutbox:
    """An outbox that records what was put but never answers it.

    Stands in for a child process that is still working on the query: nothing
    it says will resolve the future, so the wait can only end on its own terms.
    """

    def __init__(self) -> None:
        self.sent: "list[Any]" = []

    def put(self, message: Any) -> None:
        self.sent.append(message)


# ---------------------------------------------------------------------------
# (1) bound + SET stop ends a blocked wait, and reveals it as INTERRUPTED
# ---------------------------------------------------------------------------


def test_a_set_stop_ends_the_blocked_wait_as_an_interrupted_reply(
    unbound_signals_thread,
) -> None:
    """The old wait sat out the whole 30s budget and then cried TIMEOUT."""

    runtime = _runtime()
    stop = threading.Event()
    bind_stop_event(stop)
    future: "futures.Future[Reply]" = futures.Future()
    runtime._pending[QUERY_ID] = future
    timer = _set_later(stop)
    started = time.monotonic()
    try:
        reply = runtime._await_reply_or_pause(future, QUERY_ID, BUDGET)
    finally:
        timer.cancel()
        timer.join(1.0)
    elapsed = time.monotonic() - started

    assert elapsed < RETURN_WITHIN, (
        "the stop must end the wait at the next slice, not at the budget's end: "
        f"waited {elapsed:.2f}s of {BUDGET}s"
    )
    assert reply.envelope["status"] == "interrupted"
    assert reply.envelope["interrupted"] is True
    assert reply.envelope["reason"] == "stop"
    assert reply.envelope["query_id"] == QUERY_ID
    assert reply.ok is False
    assert not future.done(), "the wait ended the WAIT; the query was not answered"


def test_the_stopped_wait_returns_an_envelope_dict_the_caller_can_read(
    unbound_signals_thread,
) -> None:
    """``_result_or_verdict`` reads ``reply.envelope.get(...)``, so it is a dict.

    The JSON text the caller finally sees is produced by that row, not by the
    reply -- which is why the envelope itself must stay a mapping.
    """

    stop = threading.Event()
    stop.set()
    bind_stop_event(stop)

    reply = _interrupted_reply(QUERY_ID, "stop", elapsed_seconds=1.234)

    assert isinstance(reply.envelope, dict)
    assert reply.envelope["status"] == "interrupted"
    assert reply.envelope["interrupted"] is True
    assert reply.envelope["reason"] == "stop"
    assert reply.envelope["query_id"] == QUERY_ID
    assert reply.envelope["elapsed_seconds"] == 1.2, "the elapsed time is rounded"
    assert "NOT cancelled" in reply.envelope["note"]


def test_the_stopped_query_is_forgotten_and_nothing_is_sent_to_the_child(
    unbound_signals_thread,
) -> None:
    """A stop is turn-scoped: no control frame, no cancel, no reply awaited."""

    runtime = _runtime()
    outbox = _SilentOutbox()
    runtime._outbox = outbox
    stop = threading.Event()
    bind_stop_event(stop)
    timer = _set_later(stop, delay=0.05)
    started = time.monotonic()
    try:
        report = runtime.dispatch_query("do something slow", BUDGET)
    finally:
        timer.cancel()
        timer.join(1.0)
    elapsed = time.monotonic() - started

    assert elapsed < RETURN_WITHIN, f"the stop did not end the dispatch: {elapsed:.2f}s"
    payload = json.loads(report)
    assert payload["status"] == "interrupted"
    assert payload["interrupted"] is True
    assert payload["reason"] == "stop"
    assert payload["query_id"] == outbox.sent[0].query_id
    assert len(outbox.sent) == 1, (
        "only the query frame itself may reach the child: a stop writes "
        f"nothing, got {outbox.sent!r}"
    )
    assert isinstance(outbox.sent[0], DispatchQuery)
    assert runtime._pending == {}, "the abandoned id must not stay in flight"
    assert runtime._accepted_events == {}


# ---------------------------------------------------------------------------
# (2) STOP preempts the pause: the policy has no say in it
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("policy", [PAUSE_ABANDON, PAUSE_HOLD])
def test_a_stop_preempts_the_pause_and_its_policy(
    monkeypatch: pytest.MonkeyPatch, unbound_signals_thread, policy: str
) -> None:
    """Even a latched pause -- even under ABANDON -- cannot outrank the stop.

    ``PAUSE_ABANDON`` raises ``WorkerQueryPaused`` at the next slice; the stop
    is read BEFORE it, so a stopping session gets the interrupted envelope and
    not a pause verdict about a worker that was never paused.
    """

    monkeypatch.setattr(worker_runtime_process, "PAUSE_WHILE_IN_FLIGHT_QUERY", policy)
    runtime = _runtime()
    runtime._pause_requested.set()
    runtime._pause_observations[QUERY_ID] = "paused"
    stop = threading.Event()
    stop.set()
    bind_stop_event(stop)
    future: "futures.Future[Reply]" = futures.Future()
    runtime._pending[QUERY_ID] = future
    started = time.monotonic()

    reply = runtime._await_reply_or_pause(future, QUERY_ID, BUDGET)
    elapsed = time.monotonic() - started

    assert elapsed < RETURN_WITHIN, f"the stop did not preempt the pause: {elapsed:.2f}s"
    assert reply.envelope["status"] == "interrupted"
    assert reply.envelope["reason"] == "stop"
    assert runtime._pause_observations == {}, "the wait releases its bookkeeping"
    assert QUERY_ID not in runtime._pending
    assert runtime._lost is False, "a stop is not a dead runtime"


# ---------------------------------------------------------------------------
# (3) bound but CLEAR (or unbound): nothing changed
# ---------------------------------------------------------------------------


def test_a_cleared_stop_leaves_the_timeout_behaviour_untouched(
    unbound_signals_thread,
) -> None:
    """Bound-but-clear is "no stop": the wait still runs out and raises."""

    runtime = _runtime()
    stop = threading.Event()
    bind_stop_event(stop)
    future: "futures.Future[Reply]" = futures.Future()
    runtime._pending[QUERY_ID] = future
    started = time.monotonic()

    with pytest.raises(futures.TimeoutError):
        runtime._await_reply_or_pause(future, QUERY_ID, SHORT_BUDGET)
    elapsed = time.monotonic() - started

    assert elapsed >= SHORT_BUDGET - 0.05, (
        "a cleared stop must not end the wait early: it ended after "
        f"{elapsed:.2f}s of {SHORT_BUDGET}s"
    )
    assert stop.is_set() is False, "the wait must not SET the stop it reads"


@pytest.mark.parametrize("policy", [PAUSE_ABANDON, PAUSE_HOLD])
def test_a_cleared_stop_leaves_the_pause_behaviour_untouched(
    monkeypatch: pytest.MonkeyPatch,
    unbound_signals_thread,
    policy: str,
) -> None:
    """A latched pause with a CLEARED stop is still a pause, not an interrupt."""

    monkeypatch.setattr(worker_runtime_process, "PAUSE_WHILE_IN_FLIGHT_QUERY", policy)
    runtime = _runtime()
    runtime._pause_requested.set()
    stop = threading.Event()
    bind_stop_event(stop)
    future: "futures.Future[Reply]" = futures.Future()
    runtime._pending[QUERY_ID] = future

    with pytest.raises(WorkerQueryPaused):
        runtime._await_reply_or_pause(future, QUERY_ID, SHORT_BUDGET)
    assert stop.is_set() is False, "a pause is not a stop"


def test_no_stop_binding_at_all_leaves_the_wait_untouched(
    unbound_signals_thread,
) -> None:
    """Unbound is the common case and must stay byte-for-byte the old path."""

    runtime = _runtime()
    assert cancellation.active_stop_event() is None
    future: "futures.Future[Reply]" = futures.Future()

    with pytest.raises(futures.TimeoutError):
        runtime._await_reply_or_pause(future, QUERY_ID, SHORT_BUDGET)


def test_a_stop_bound_on_another_thread_is_not_seen_here(
    unbound_signals_thread,
) -> None:
    """The binding is THREAD-LOCAL: another thread's stop is another thread's.

    This is the property the seam relies on, and the reason the ASYNC half
    (whose waiter is its own daemon thread) does not observe a stop the turn
    thread bound.
    """

    other = threading.Event()
    other.set()
    release = threading.Event()
    ready = threading.Event()

    def _hold_a_set_stop_elsewhere() -> None:
        bind_stop_event(other)
        ready.set()
        release.wait(5.0)
        bind_stop_event(None)

    thread = threading.Thread(
        target=_hold_a_set_stop_elsewhere, name="stop-other-thread"
    )
    thread.start()
    assert ready.wait(5.0), "the other thread never bound its stop"
    try:
        # THIS thread is unbound: the other thread's set stop is invisible.
        assert cancellation.active_stop_event() is None, "this thread stays unbound"
        runtime = _runtime()
        future: "futures.Future[Reply]" = futures.Future()
        with pytest.raises(futures.TimeoutError):
            runtime._await_reply_or_pause(future, QUERY_ID, SHORT_BUDGET)
    finally:
        release.set()
        thread.join(5.0)

    assert not thread.is_alive(), "the other thread never finished"


# ---------------------------------------------------------------------------
# (4) the verdict TABLE: the interrupted row returns, and only that row exists
# ---------------------------------------------------------------------------


def test_the_result_row_returns_the_interrupted_envelope_as_json() -> None:
    """Ranked below pause and above ``ok``: the caller gets the envelope, not a fault.

    ``_interrupted_reply`` is ``ok=False``, so ranked on ``ok`` it would have
    become ``WorkerRuntimeLost`` -- whose answer is to respawn or KILL a worker
    that is in fact still running the query.
    """

    runtime = _runtime()

    result = runtime._result_or_verdict(
        QUERY_ID, _interrupted_reply(QUERY_ID, "stop", elapsed_seconds=0.4), BUDGET
    )

    payload = json.loads(result)
    assert payload["status"] == "interrupted"
    assert payload["interrupted"] is True
    assert payload["reason"] == "stop"
    assert payload["query_id"] == QUERY_ID
    assert runtime._lost is False


def test_the_interrupted_row_also_matches_on_the_marker_alone() -> None:
    """Either spelling of an interrupted frame is read the same way (§4.4)."""

    runtime = _runtime()
    reply = Reply(
        query_id=QUERY_ID,
        ok=False,
        envelope={"status": "running", "interrupted": True, "reason": "stop"},
        elapsed_seconds=0.0,
    )

    payload = json.loads(runtime._result_or_verdict(QUERY_ID, reply, BUDGET))

    assert payload["interrupted"] is True
    assert payload["reason"] == "stop"


def test_an_ok_interrupted_reply_is_still_not_an_answer() -> None:
    """``ok=True`` must not make an interrupted frame read as a response."""

    runtime = _runtime()
    reply = Reply(
        query_id=QUERY_ID,
        ok=True,
        envelope={"status": "interrupted", "interrupted": True, "reason": "stop"},
        elapsed_seconds=0.0,
    )

    payload = json.loads(runtime._result_or_verdict(QUERY_ID, reply, BUDGET))

    assert payload["status"] == "interrupted"
    assert "response" not in payload, "an interrupted wait has no answer to hand back"


def test_a_plain_failure_is_still_a_lost_runtime() -> None:
    """The new row must not swallow the verdict it sits above."""

    runtime = _runtime()
    reply = Reply(
        query_id=QUERY_ID, ok=False, envelope={"status": "error"}, elapsed_seconds=0.0
    )

    with pytest.raises(WorkerRuntimeLost):
        runtime._result_or_verdict(QUERY_ID, reply, BUDGET)
