# tests/test_pause_reaches_sleep_tool.py
"""Does an in-flight ``sleep`` really WAKE when the session is paused?

Measured, not assumed. The earlier live attempt proved nothing: the pause never
reached the worker at all, so "sleep(120) returned at 120 s" was arithmetic.

Why the honest answer is WakesEarly -- the whole chain, read off the code:

* ``Sleep.execute`` never calls ``time.sleep(budget)``. It waits in
  ``SLICE_SECONDS = 0.1`` slices and re-checks, at the TOP of every slice, the
  pause event bound to its own thread (tools/sleep_tool.py:184-207, the check
  is :191).
* That pause event is bound ONCE per turn, on the thread that executes the tool
  (agent/core/tool_executor.py:407 -> :1135), to the worker's OWN
  ``_pause_event`` (tools/workspace/worker_thread.py:4779-4792).
* ``WorkerThread.pause()`` sets exactly that event, unconditionally and before
  any I/O (tools/workspace/worker_thread.py:3480); the child's control plane
  reaches the method by name (``_CONTROL_VERBS['pause']``,
  tools/workspace/worker_runtime_main.py:475-480 -> :507).

So the wake latency is bounded by one slice, in-process AND across the socket.
Nothing below re-asserts that reading: both tests time a REAL ``Sleep.execute``
with a pause injected mid-call, and the numbers are in the failure messages.

Run:  python3 -m pytest tests/test_pause_reaches_sleep_tool.py -q
"""

from __future__ import annotations

_WS = "ws-test"

import json
import queue
import threading
import time

from tools.sleep_tool import Sleep, bind_pause_event, bind_turn_cancel, unbind
from tools.workspace import worker_runtime_process
from tools.workspace.worker_runtime_process import (
    PAUSE_ABANDON,
    ProcessWorkerRuntime,
    WorkerQueryPaused,
)
from tools.workspace.worker_thread import WorkerThread

#: A pace long enough that "it returned early" cannot be confused with "the
#: budget happened to be short", short enough to keep the suite fast ONLY if the
#: wake works: a broken implementation costs the full 10 s per test.
SLEEP_BUDGET = 10.0

#: How long after the call starts the pause is injected (in-process test).
PAUSE_AFTER = 0.3

#: Anything the pause fails to cut short is a red, not a slow test. One slice is
#: 0.1 s, so this is ~30 slices of slack.
WAKE_DEADLINE = 3.0

#: The supervisor's own wait. Deliberately far longer than every assertion
#: window above, so "the pause reached the waiter" can never be satisfied by
#: the query's own budget running out.
QUERY_BUDGET = 120.0


# ---------------------------------------------------------------------------
# In-process: the real WorkerThread.pause() verb, the real Sleep tool
# ---------------------------------------------------------------------------


def _real_worker(tmp_path) -> WorkerThread:
    """A real (never started) thread-mode ``WorkerThread``.

    Thread mode on purpose: no process handle, so ``pause()`` is the bare
    verb -- park latch, command-channel file -- exactly as the child's control
    plane invokes it (``worker_runtime_main._handle_control`` -> ``pause()``).
    """
    worker = WorkerThread(workspace_id=_WS, 
        name="sleeper",
        definition={},
        agent_config={"provider": "openai", "model": "gpt-4"},
        workspace_dir=tmp_path,
        session_permissions={},
        instance_id=1,
    )
    worker.session_id = "sess-sleep-pause"
    return worker


def test_pause_wakes_an_in_flight_sleep_long_before_its_budget(tmp_path):
    """MEASURED: a pause injected mid-sleep returns in ~a slice, not in 10 s."""
    worker = _real_worker(tmp_path)
    box: "dict[str, dict]" = {}

    def _body() -> None:
        # The production binding site, verbatim (worker_thread.py:4864-4876):
        # this worker's turn token plus USER PAUSE. The tool thread binds
        # _pause_event, NOT the park flag: a pause must never park, so do
        # not rebind this to _park_event.
        bind_turn_cancel(worker._turn_cancel)
        bind_pause_event(worker._pause_event)
        try:
            box["envelope"] = json.loads(Sleep(seconds=SLEEP_BUDGET).execute())
        finally:
            unbind()

    sleeper = threading.Thread(target=_body, name="sleeping-tool", daemon=True)
    started = time.monotonic()
    sleeper.start()
    time.sleep(PAUSE_AFTER)
    paused_at = time.monotonic()
    worker.pause()  # the verb the cross-process control plane calls
    sleeper.join(WAKE_DEADLINE)  # cannot wake => join times out => red below
    woke_at = time.monotonic()

    assert not sleeper.is_alive(), (
        f"the sleep did not wake within {WAKE_DEADLINE}s of a pause "
        f"(budget {SLEEP_BUDGET}s): a pause cannot interrupt an in-flight Sleep"
    )
    envelope = box["envelope"]
    wake_latency = woke_at - paused_at

    # It did NOT report a completed sleep...
    assert envelope["ok"] is False, envelope
    assert envelope["interrupted"] is True, envelope
    assert envelope["requested_seconds"] == SLEEP_BUDGET, envelope
    # ...it returned a PAUSE verdict, not a Stop/cancel one.
    assert envelope["reason"] == "paused", (
        f"the wake must be a pause verdict, got {envelope['reason']!r}: "
        f"{envelope}"
    )
    # The wake came from the park latch, so a pause never touches the cancel
    # token (a cancel is a Stop, and only a Stop may end a tool outright).
    assert worker._turn_cancel.is_set() is False, (
        "pause() set the turn-cancel token: a pause must not become a Stop"
    )
    # MEASURED: the sleep's own clock against its 10 s budget.
    assert envelope["elapsed_seconds"] < SLEEP_BUDGET / 2, (
        f"sleep elapsed {envelope['elapsed_seconds']}s of a {SLEEP_BUDGET}s "
        f"budget -- that is not an early wake"
    )
    assert wake_latency < WAKE_DEADLINE, (
        f"pause -> return took {wake_latency:.2f}s of a {SLEEP_BUDGET}s budget"
    )
    print(
        f"\n[in-process] sleep({SLEEP_BUDGET}s) returned after "
        f"{envelope['elapsed_seconds']}s, {wake_latency:.3f}s after the pause "
        f"(reason={envelope['reason']!r}, ok={envelope['ok']})"
    )


# ---------------------------------------------------------------------------
# Cross-process: the real control plane wakes a real Sleep in a child
# ---------------------------------------------------------------------------


def build_sleeping_worker(*, report_path=None):
    """A ``worker_factory`` that runs the REAL ``Sleep`` tool in the child.

    Built inside the child process, named by ``module:attr`` in the runtime
    spec. It mirrors the two contracts the runtime relies on -- the
    ``(query_id, query, reply_q)`` input triple and the control verbs -- and
    binds the tool exactly where ``WorkerThread._run_tool_loop`` does
    (worker_thread.py:4779-4792): its own ``_turn_cancel`` token and its own
    ``_pause_event`` as the pause signal.
    """

    class _SleepingFake(threading.Thread):
        def __init__(self) -> None:
            super().__init__(name="sleeping-fake-worker", daemon=True)
            self._input_queue: "queue.Queue[object]" = queue.Queue()
            self._stop_event = threading.Event()
            self._turn_cancel = threading.Event()
            #: The child's own pause latch -- what ``pause()`` sets and what a
            #: bound tool watches (tools/workspace/worker_thread.py:4792).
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
                _query_id, _query, _reply_q = item
                self.status = "running"
                self._report(event="tool_call_started")
                bind_turn_cancel(self._turn_cancel)
                bind_pause_event(self._pause_event)
                started = time.monotonic()
                try:
                    envelope = json.loads(
                        Sleep(seconds=SLEEP_BUDGET).execute()
                    )
                finally:
                    unbind()
                self._report(
                    event="sleep_returned",
                    sleep_elapsed=round(time.monotonic() - started, 3),
                    envelope=envelope,
                )
                # A paused body must not answer the query the supervisor has
                # already abandoned: it stays parked, as the real body does.
                self._pause_event.wait(30.0)
                return

        def _report(self, **fields) -> None:
            """Append one JSON line the parent can watch (cross-process)."""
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
            self.status = "detached"
            self._report(event="detached")

        def kill(self) -> None:
            self.status = "killed"
            self._stop_event.set()

    return _SleepingFake()


def _spec(**worker_kwargs) -> dict:
    """A runtime spec whose factory re-resolves in a freshly spawned child."""
    return {
        "worker": "sleeper",
        "instance": 1,
        "epoch": 7,
        "worker_factory": f"{__name__}:build_sleeping_worker",
        "worker_kwargs": dict(worker_kwargs),
    }


def _events(report_path) -> "list[dict]":
    """Every report line the child has written so far (tolerates a part line)."""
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
        f"the child never reported {event!r} within {timeout}s; it reported "
        f"{[e.get('event') for e in _events(report_path)]}"
    )


def test_a_control_pause_wakes_the_sleep_tool_inside_the_child_process(
    tmp_path, monkeypatch
):
    """MEASURED across the socket: ``control pause`` ends a real child's Sleep.

    Both halves are timed: the child's own ``Sleep`` clock and the pause -> wake
    latency observed by the supervisor.
    """

    # Pinned to PAUSE_ABANDON on purpose: this test asserts that the
    # supervisor's wait ENDS when a pause lands -- the ABANDON verdict and
    # nothing else. The production default is PAUSE_HOLD, under which that wait
    # is SUPPOSED to continue until the child replies or its budget expires.
    # Both policies live in tests/test_pause_in_flight_policy.py.
    monkeypatch.setattr(
        worker_runtime_process, "PAUSE_WHILE_IN_FLIGHT_QUERY", PAUSE_ABANDON
    )

    report = tmp_path / "sleep-report.jsonl"
    runtime = ProcessWorkerRuntime(_spec(report_path=str(report)))
    outcome: "dict[str, object]" = {}
    try:
        runtime.start()

        def dispatch() -> None:
            started_at = time.monotonic()
            try:
                outcome["reply"] = runtime.dispatch_query(
                    "sleep for a while", timeout=QUERY_BUDGET
                )
            except BaseException as exc:  # noqa: BLE001 - the test reads the type
                outcome["error"] = exc
            outcome["dispatch_elapsed"] = time.monotonic() - started_at

        waiter = threading.Thread(target=dispatch, name="dispatch", daemon=True)
        waiter.start()
        # The sleep must be IN FLIGHT before the pause: that is the state the
        # defect was about (a body blocked in a tool emits no events).
        _wait_for(report, "tool_call_started")

        paused_at = time.monotonic()
        assert runtime.request_pause() is True, "the child refused the pause"
        events = _wait_for(report, "sleep_returned", timeout=WAKE_DEADLINE)
        wake_latency = time.monotonic() - paused_at

        waiter.join(timeout=10)
        assert not waiter.is_alive(), (
            "the blocking dispatch never returned after the pause: the pause "
            f"did not reach the waiter (still parked in a {QUERY_BUDGET}s budget)"
        )

        returned = [e for e in events if e.get("event") == "sleep_returned"][0]
        envelope = returned["envelope"]

        # The child's Sleep did NOT report a completed sleep...
        assert envelope["ok"] is False, envelope
        assert envelope["interrupted"] is True, envelope
        assert envelope["requested_seconds"] == SLEEP_BUDGET, envelope
        # ...it returned a PAUSE verdict, not a Stop/cancel one.
        assert envelope["reason"] == "paused", (
            f"the child's sleep woke with {envelope['reason']!r}: {envelope}"
        )
        # MEASURED: the child's own clock against the 10 s budget, plus the
        # pause -> wake latency measured on this side of the socket.
        assert envelope["elapsed_seconds"] < SLEEP_BUDGET / 2, (
            f"the child's sleep ran {envelope['elapsed_seconds']}s of a "
            f"{SLEEP_BUDGET}s budget across the process boundary"
        )
        assert wake_latency < WAKE_DEADLINE, (
            f"pause -> wake took {wake_latency:.2f}s across the socket"
        )

        # And the supervisor's half: a PAUSE verdict, never a timeout (a
        # timeout's handler kills the worker, the one thing a pause must not do).
        error = outcome.get("error")
        assert isinstance(error, WorkerQueryPaused), (
            f"a paused-while-blocked dispatch must report a PAUSE verdict, got "
            f"{error!r}"
        )
        assert not isinstance(error, TimeoutError)
        assert outcome.get("reply") is None, (
            "no reply may be handed back as if the query had succeeded"
        )
        print(
            f"\n[cross-process] child sleep({SLEEP_BUDGET}s) returned after "
            f"{envelope['elapsed_seconds']}s; pause -> wake {wake_latency:.3f}s; "
            f"dispatch abandoned after {outcome['dispatch_elapsed']:.3f}s with "
            f"{type(error).__name__}"
        )
    finally:
        runtime.close()
