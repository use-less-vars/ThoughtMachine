# tests/test_worker_pause_propagates_to_blocked_worker.py
"""A session Pause must reach a worker that is BLOCKED inside a tool call.

One defect, seen from its two ends
----------------------------------
``pause`` used to travel over the FILE command channel only, and a worker reads
that channel between events (``worker_thread._poll_command`` at the event loop,
the idle loop and the 1s idle wake-up). A body parked inside a long tool emits
no events, so neither end of the pause happened:

1. **the body** -- the child's park event stayed clear and its agent never
   entered reading mode, so it was still free to call the next tool;
2. **the waiter** -- the supervisor's blocking
   ``ProcessWorkerRuntime.dispatch_query`` kept waiting for the whole query
   budget and then answered ``WorkerQueryTimeout``, which the caller resolves by
   **killing** the worker: the exact opposite of what a pause asks for.

Both ends already have a live channel (§10 control frames, drained by
``worker_runtime_main``'s reader thread, which stays readable while the worker is
busy). So the fix adds no transport: ``ProcessWorkerRuntime.request_pause``
raises a flag on THIS side (the waiter) and sends the ``control pause`` frame
(the body), and ``WorkerThread.pause`` calls it for a process-mode body.

Red before the fix: ``WorkerQueryPaused`` did not exist, so a dispatch abandoned
by a pause could only be reported as a timeout.

Run:  python3 -m pytest tests/test_worker_pause_propagates_to_blocked_worker.py -q
"""

from __future__ import annotations

_WS = "ws-test"

import json
import os
import queue
import threading
import time

import pytest

from tools.workspace import worker_runtime_process
from tools.workspace.worker_runtime import MODE_PROCESS
from tools.workspace.worker_runtime_process import (
    PAUSE_ABANDON,
    ProcessWorkerRuntime,
    WorkerQueryPaused,
)
from tools.workspace.worker_thread import WorkerThread

#: Deliberately far longer than any assertion window below, so "the pause
#: reached the waiter" can never be satisfied by the query's own budget running
#: out. Before the fix the test sat here for this long.
QUERY_BUDGET = 120.0


# ---------------------------------------------------------------------------
# The child's worker: a body that blocks in a tool and only a pause can wake
# ---------------------------------------------------------------------------


def build_pausable_worker(*, report_path=None, release_path=None):
    """A duck-typed ``WorkerThread`` stand-in, built INSIDE the child process.

    Named by ``module:attr`` in the runtime spec, so the child resolves it the
    way it resolves the real factory. It mirrors the two contracts the runtime
    relies on -- the ``(query_id, query, reply_q)`` input-queue triple and the
    control verbs -- and adds the one this test is about: a query that blocks in
    a "long tool" that only the worker's own park event can interrupt.
    """

    class _PausableFake(threading.Thread):
        def __init__(self) -> None:
            super().__init__(name="pausable-fake-worker", daemon=True)
            self._input_queue: "queue.Queue[object]" = queue.Queue()
            self._stop = threading.Event()
            self._stop_event = threading.Event()
            self._turn_cancel = threading.Event()
            self._frame_sink = None
            #: The child's own pause latch -- what ``WorkerThread.pause`` sets and
            #: what a bound tool thread watches (``tools.cancellation``).
            self._pause_event = threading.Event()
            self.status = "ready"
            self.current_task = None
            self.error = None

        def run(self) -> None:
            while True:
                try:
                    item = self._input_queue.get(timeout=0.02)
                except queue.Empty:
                    continue
                if item is None:
                    return
                _query_id, query, reply_q = item
                self.status = "running"
                self._report(event="tool_call_started", query=query)
                # BLOCKED INSIDE THE TOOL. The loop exits for exactly one of two
                # reasons, and it reports which, so the assertion never depends on
                # a wall-clock sleep: the pause really reached this body, or the
                # test's release file appeared (only ever created in teardown).
                while not self._pause_event.wait(0.01):
                    if release_path and os.path.exists(release_path):
                        self._report(event="tool_call_exited", cause="release")
                        return
                self._report(event="tool_call_exited", cause="park_event")
                # A paused worker must not answer: it stays parked, and the
                # supervisor has already stopped waiting for this query.

        def _report(self, **fields) -> None:
            """Append one JSON line the parent can watch (cross-process channel)."""
            if not report_path:
                return
            with open(report_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(fields, sort_keys=True) + "\n")

        # -- control surface (the verbs ``_CONTROL_VERBS`` names) --------------
        def pause(self, *, manual_only: bool = False) -> None:
            was_paused = self._pause_event.is_set()
            self._pause_event.set()
            self.status = "paused"
            self._report(
                event="pause_applied",
                manual_only=bool(manual_only),
                was_paused=was_paused,
            )

        def resume(self) -> bool:
            self._pause_event.clear()
            self.status = "ready"
            self._report(event="resumed")
            return True

        def stop(self) -> None:
            self.detach()

        def detach(self) -> None:
            self.status = "detached"
            self._report(event="detached")

        def kill(self) -> None:
            self.status = "killed"
            self._stop.set()
            self._stop_event.set()

    return _PausableFake()


def _spec(**worker_kwargs) -> dict:
    """A runtime spec whose factory re-resolves in a freshly spawned child."""
    return {
        "worker": "alpha",
        "instance": 1,
        "epoch": 7,
        "worker_factory": f"{__name__}:build_pausable_worker",
        "worker_kwargs": dict(worker_kwargs),
    }


# ---------------------------------------------------------------------------
# Watching the child
# ---------------------------------------------------------------------------


def _events(report_path) -> "list[dict]":
    """Every report line the child has written so far (tolerant of a part line)."""
    try:
        raw = open(report_path, "r", encoding="utf-8").read()
    except FileNotFoundError:
        return []
    events = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except ValueError:
            continue  # a line still being appended
    return events


def _wait_for(report_path, event: str, timeout: float = 20.0) -> "list[dict]":
    """Block until the child reports *event*; return every event seen so far."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        events = _events(report_path)
        if any(e.get("event") == event for e in events):
            return events
        time.sleep(0.01)
    raise AssertionError(
        f"the child never reported {event!r}; it reported "
        f"{[e.get('event') for e in _events(report_path)]}"
    )


# ---------------------------------------------------------------------------
# The cross-process proof
# ---------------------------------------------------------------------------


def test_a_session_pause_reaches_a_worker_blocked_inside_a_tool_call(
    tmp_path,
    monkeypatch,
):
    """Pause lands on a parked body AND releases the supervisor's blocked wait."""
    # Pinned to PAUSE_ABANDON on purpose: this test asserts that the SUPERVISOR'S
    # own wait ends when the pause lands, while the production default is
    # PAUSE_HOLD -- under which the waiter is SUPPOSED to keep waiting for the
    # paused child's reply (see tests/test_pause_in_flight_policy.py).
    monkeypatch.setattr(
        worker_runtime_process, "PAUSE_WHILE_IN_FLIGHT_QUERY", PAUSE_ABANDON
    )
    report = tmp_path / "child-report.jsonl"
    runtime = ProcessWorkerRuntime(_spec(report_path=str(report)))
    outcome: "dict[str, object]" = {}
    try:
        runtime.start()

        def dispatch() -> None:
            started_at = time.monotonic()
            try:
                outcome["reply"] = runtime.dispatch_query(
                    "run the long job", timeout=QUERY_BUDGET
                )
            except BaseException as exc:  # noqa: BLE001 - the test reads the type
                outcome["error"] = exc
            outcome["elapsed"] = time.monotonic() - started_at

        waiter = threading.Thread(target=dispatch, name="dispatch", daemon=True)
        waiter.start()
        # The body must be INSIDE the tool before the pause is sent: that is the
        # state the defect is about (no events -> no command-channel poll).
        _wait_for(report, "tool_call_started")

        # THE PAUSE. This is the half `bridge.pause()` performs per worker thread
        # (`WorkerThread.pause(manual_only=True)`), reached here directly.
        assert runtime.request_pause() is True, "the child refused the pause"

        waiter.join(timeout=25)
        assert not waiter.is_alive(), (
            "the blocking dispatch never returned after the pause: the pause did "
            f"not reach the waiter (still parked in a {QUERY_BUDGET}s budget)"
        )
        elapsed = float(outcome["elapsed"])
        assert elapsed < 25, (
            f"the pause reached the waiter after {elapsed:.1f}s of a "
            f"{QUERY_BUDGET}s budget -- that is the budget expiring, not a pause"
        )
        error = outcome.get("error")
        assert isinstance(error, WorkerQueryPaused), (
            f"a paused-while-blocked dispatch must report a PAUSE verdict, got "
            f"{error!r}"
        )
        # Not a timeout: the caller's answer to a timeout is to KILL the worker,
        # which is the one thing a pause must never cause.
        assert not isinstance(error, TimeoutError)
        assert outcome.get("reply") is None, (
            "no reply may be handed back as if the query had succeeded"
        )

        # ... and the BODY got it: its own pause() ran, and the tool it was
        # blocked in was released by the park event rather than by the test.
        events = _wait_for(report, "pause_applied")
        names = [e.get("event") for e in events]
        assert names.index("tool_call_started") < names.index("pause_applied"), (
            "the pause was applied before the body was blocked in the tool, so "
            "this test proved nothing about a blocked worker"
        )
        events = _wait_for(report, "tool_call_exited")
        causes = {e.get("cause") for e in events if e.get("event") == "tool_call_exited"}
        assert causes == {"park_event"}, f"the blocked tool exited by {causes}"
    finally:
        runtime.close()


# ---------------------------------------------------------------------------
# The supervisor side: WorkerThread.pause() must hand the pause to the child
# ---------------------------------------------------------------------------


class _Handle:
    """A process-mode handle that records the pause/resume it is asked for."""

    mode = MODE_PROCESS

    def __init__(self) -> None:
        self.requests: "list[str]" = []

    def request_pause(self, **_kwargs) -> bool:
        self.requests.append("pause")
        return True

    def clear_pause(self, **_kwargs) -> bool:
        self.requests.append("resume")
        return True


def _worker(tmp_path) -> WorkerThread:
    """A real ``WorkerThread`` (never started), stamped for a process body."""
    worker = WorkerThread(workspace_id=_WS, 
        name="alpha",
        definition={},
        agent_config={"provider": "openai", "model": "gpt-4"},
        workspace_dir=tmp_path,
        session_permissions={},
        instance_id=1,
    )
    worker.session_id = "sess-pause"
    worker._runtime_mode = MODE_PROCESS
    worker._runtime_handle = _Handle()
    return worker


def test_worker_thread_pause_hands_the_pause_to_the_live_child(tmp_path):
    """``pause()`` reaches the body over the live control plane, not just the file."""
    worker = _worker(tmp_path)
    handle = worker._runtime_handle

    worker.pause(manual_only=True)

    assert handle.requests == ["pause"], (
        "pause() only wrote the command-channel file, which a body blocked in a "
        f"tool never reads; the child was never told: {handle.requests!r}"
    )
    # The supervisor's own latch still lands (nothing about it is replaced).
    assert worker._pause_event.is_set()
    # INVARIANT: a pause raises USER PAUSE and must never PARK. _park_event is
    # owned by detach()/stop(); conflating the two is what the split fixed.
    assert not worker._park_event.is_set(), (
        "a pause must never park the worker: _park_event is detach/stop-only"
    )

    assert worker.resume() is True
    assert handle.requests == ["pause", "resume"], (
        "resume() must lift the child's pause too, or a worker paused while "
        f"blocked could never run again: {handle.requests!r}"
    )
    assert not worker._pause_event.is_set()
    assert not worker._park_event.is_set()


def test_a_paused_worker_is_never_reported_as_a_timeout():
    """The verdict types stay distinct: only a timeout licenses a kill."""
    assert not issubclass(WorkerQueryPaused, TimeoutError)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
