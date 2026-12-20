# tests/test_wlm_query_wait_observes_stop.py
"""The WLM worker-query wait OBSERVES the TURN'S STOP.

The bug this file pins
----------------------
``WorkerSupervisor.process_query`` slices its reply wait at 0.5 s
(``self._output_queue.get(timeout=min(remaining, 0.5))``) but re-reads NO
signal, so a Stop press on the turn sat behind the WHOLE caller timeout
(``send_query``'s 120 s default).  On the WLM path ``send_query`` skips its
legacy interruptible loop entirely (``_process_query_via_wlm`` returns
``(True, supervisor.process_query(...))``), so this is the only wait, and the
wait runs on the CALLER's thread -- the thread running the turn, where the STOP
kill switch ``tools.cancellation.active_stop_event()`` is bound.

``_wlm_handler``'s own ``_output_queue.get(timeout=HARD_TIMEOUT)`` is NOT the
wait to fix: ``process_query`` starts it on a FRESH daemon thread with no
cancellation bindings, so a stop check there would be dead code.

What must be true after the fix
-------------------------------
* A stop ALREADY set ends the wait at once -- well under a second -- with the
  same TIMED_OUT transition the timeout path performs, the outcome recorded as
  abandoned, and ``QueryWaitStopped`` raised;
* a stop raised MID-WAIT from another thread ends the wait within a fraction
  of a second (one 0.5 s slice), not at the 30 s budget;
* the positive control is unchanged: a reply that arrives wins, the state ends
  IDLE and the outcome is recorded completed;
* with no stop bound (``stop_event=None``) or a bound-but-CLEARED event the
  wait is exactly what it was: it times out with ``TimeoutError``;
* end to end through ``Worker._process_query_via_wlm`` the stop token is read
  on the CALLING thread and the caller gets the SAME interrupted envelope the
  legacy path returns (``status='interrupted'``, ``interrupted=True``,
  ``reason='stop'``) -- only the WAIT ended, the query was NOT cancelled.

PAUSE is deliberately NOT observed: a pause does not end a stop wait.

Run:  python3 -m pytest tests/test_wlm_query_wait_observes_stop.py -q
"""

from __future__ import annotations

import json
import queue
import threading
import time

import pytest

from infra.workspace_lifecycle_manager import (
    QueryWaitStopped,
    WorkerState,
    WorkerSupervisor,
)
from tools import cancellation
from tools.cancellation import bind_stop_event

# A STOP must end the wait well inside this many seconds.  The wait it replaces
# is ``send_query``'s 120 s default.
STOP_GRACE = 2.0

# Long enough that the wait is genuinely parked inside a 0.5 s slice, short
# enough to keep the suite fast.
STOP_DELAY = 0.2

# The query budget the stop tests pass: nobody waits 120 s (or even 30 s) here.
LONG_BUDGET = 30.0


# ---------------------------------------------------------------------------
# fixtures + helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def unbound_stop_binding():
    """Guarantee this thread has NO stop binding after every test.

    The binding is THREAD-LOCAL (``tools.cancellation``), so a test that binds
    an event must drop it again or the next test on this worker inherits it.
    """
    cancellation.bind_stop_event(None)
    try:
        yield
    finally:
        cancellation.bind_stop_event(None)
        cancellation.unbind()


def _supervisor(handler=None):
    sup = WorkerSupervisor(
        "w-stop", None, None, feature_flag_check=lambda: True
    )
    if handler is not None:
        sup.query_handler = handler
    return sup


def _silent_handler(query, query_id):
    """A handler that never publishes a reply (the wedged-worker shape)."""
    return None


def _set_stop_after(event, delay=STOP_DELAY):
    timer = threading.Timer(delay, event.set)
    timer.daemon = True
    timer.start()
    return timer


# ---------------------------------------------------------------------------
# WorkerSupervisor.process_query(stop_event=...)
# ---------------------------------------------------------------------------


def test_stop_already_set_ends_the_wait_at_once():
    """A set stop ends the wait before any queue read, and records TIMED_OUT."""
    sup = _supervisor(_silent_handler)
    stop = threading.Event()
    stop.set()

    started = time.monotonic()
    with pytest.raises(QueryWaitStopped) as excinfo:
        sup.process_query("q", timeout=LONG_BUDGET, stop_event=stop)
    elapsed = time.monotonic() - started

    assert elapsed < 1.0, (
        f"a set stop must end the wait at once; it took {elapsed:.2f}s"
    )
    report = sup.status_report()
    query_id = report["query_id"]
    assert str(excinfo.value) == (
        f"query {query_id} wait ended: the turn was stopped"
    )
    # The SAME state the timeout path produces, so the state machine stays
    # usable, and the outcome is recorded as abandoned.
    assert report["state"] == WorkerState.TIMED_OUT
    assert report["timeout_triggered"] is True
    assert sup.abandoned_query_ids() == [query_id]


def test_stop_raised_mid_wait_ends_the_wait_within_a_slice():
    """A stop raised while parked in a 0.5 s slice ends the wait in <2 s."""
    sup = _supervisor(_silent_handler)
    stop = threading.Event()
    timer = _set_stop_after(stop)

    started = time.monotonic()
    try:
        with pytest.raises(QueryWaitStopped):
            sup.process_query("q", timeout=LONG_BUDGET, stop_event=stop)
    finally:
        timer.cancel()
    elapsed = time.monotonic() - started

    assert elapsed >= STOP_DELAY, (
        f"the stop was raised at {STOP_DELAY}s but the wait ended at "
        f"{elapsed:.2f}s -- the test proved nothing"
    )
    assert elapsed < STOP_GRACE, (
        f"the stop must end the wait within a slice, not the {LONG_BUDGET}s "
        f"budget; it took {elapsed:.2f}s"
    )
    report = sup.status_report()
    assert report["state"] == WorkerState.TIMED_OUT
    assert sup.abandoned_query_ids() == [report["query_id"]]


def test_reply_still_wins_when_the_stop_is_not_set():
    """Positive control: a cleared event ends nothing; the reply is returned."""
    sup = _supervisor()
    sup.query_handler = lambda query, query_id: sup._publish_reply(
        query_id, {"ok": query}
    )
    stop = threading.Event()  # bound but CLEAR -- the running polarity

    reply = sup.process_query("hello", timeout=2.0, stop_event=stop)

    assert reply == {"ok": "hello"}
    report = sup.status_report()
    assert report["state"] == WorkerState.IDLE
    assert report["query_id"] is None
    assert len(sup.completed_query_ids()) == 1
    assert sup.abandoned_query_ids() == []


@pytest.mark.parametrize(
    "stop_event_factory",
    [
        pytest.param(lambda: None, id="unbound-None"),
        pytest.param(lambda: threading.Event(), id="bound-but-cleared"),
    ],
)
def test_no_stop_still_times_out_as_before(stop_event_factory):
    """Regression guard: no stop (or a cleared one) times out with TimeoutError."""
    sup = _supervisor(_silent_handler)

    started = time.monotonic()
    with pytest.raises(TimeoutError):
        sup.process_query("q", timeout=0.15, stop_event=stop_event_factory())
    elapsed = time.monotonic() - started

    assert elapsed >= 0.1, f"the budget was not walked ({elapsed:.3f}s)"
    report = sup.status_report()
    assert report["state"] == WorkerState.TIMED_OUT
    assert report["timeout_triggered"] is True


# ---------------------------------------------------------------------------
# End to end: Worker._process_query_via_wlm
# ---------------------------------------------------------------------------


class _FakeWorker:
    """Duck-typed WorkerThread exposing only what _get_wlm touches."""

    def __init__(self, agent_config=None, definition=None):
        self.worker_name = "fake-wlm-worker"
        self._agent_config_dict = agent_config or {}
        self.definition = definition or {}
        self.session_id = None
        self._session_permissions = {}
        self._input_queue = queue.Queue()
        self._output_queue = queue.Queue()


def _wlm_worker():
    """A fake worker with the REAL integration methods bound onto it."""
    tools_worker = pytest.importorskip("tools.workspace.worker")
    WorkerThread = tools_worker.WorkerThread
    _FakeWorker._get_wlm = WorkerThread._get_wlm
    _FakeWorker._wlm_flag_enabled = WorkerThread._wlm_flag_enabled
    _FakeWorker._process_query_via_wlm = WorkerThread._process_query_via_wlm
    _FakeWorker._interrupted_reply = WorkerThread._interrupted_reply
    return _FakeWorker(
        agent_config={
            "session_config": {"use_workspace_lifecycle_manager": True}
        }
    )


def test_wlm_worker_query_wait_returns_the_interrupted_envelope_on_stop(
    unbound_stop_binding,
):
    """A stop on the calling thread -> the legacy path's interrupted envelope."""
    fake = _wlm_worker()
    # Pre-answer the bridge's own _output_queue read so its daemon thread
    # cannot outlive the test.  The stop is SET, and the stop check runs BEFORE
    # any queue read, so this reply is never consumed.
    fake._output_queue.put("reply from the worker")
    stop = threading.Event()
    stop.set()
    bind_stop_event(stop)
    assert cancellation.active_stop_event() is stop

    started = time.monotonic()
    used, reply = fake._process_query_via_wlm("a query", timeout=LONG_BUDGET)
    elapsed = time.monotonic() - started

    assert used is True
    assert elapsed < 1.0, f"the caller waited {elapsed:.2f}s on a set stop"
    payload = json.loads(reply)
    assert payload["status"] == "interrupted"
    assert payload["interrupted"] is True
    assert payload["reason"] == "stop"
    assert payload["worker_name"] == fake.worker_name
    assert "NOT cancelled" in payload["note"]
    # The query id is the supervisor's own in-flight id (the state machine
    # keeps it after the TIMED_OUT transition), and its outcome is abandoned.
    supervisor = fake._get_wlm()
    assert payload["query_id"]
    assert payload["query_id"] in supervisor.abandoned_query_ids()


def test_wlm_worker_query_wait_returns_the_reply_without_a_stop(
    unbound_stop_binding,
):
    """Control: no stop bound -> the bridge's reply is returned unchanged."""
    fake = _wlm_worker()
    assert cancellation.active_stop_event() is None, "fixture: no stop bound"
    fake._output_queue.put("reply from the worker")

    used, reply = fake._process_query_via_wlm("a query", timeout=5.0)

    assert used is True
    assert reply == "reply from the worker"
