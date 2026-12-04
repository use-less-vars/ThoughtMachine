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

import json
import queue
import threading
import time

from tools.sleep_tool import Sleep, bind_pause_event, bind_turn_cancel, unbind
from tools.workspace.worker_runtime_process import (
    PAUSE_REPLY_STATUSES,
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
    worker = WorkerThread(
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


def test_the_pause_verb_answers_the_in_flight_query_at_once(tmp_path):
    """``pause()`` ITSELF puts one pause reply on the in-flight query's queue.

    The cross-process test below proves the whole chain, but its child is a
    stand-in. THIS one runs the real ``WorkerThread.pause()``: no turn, no
    agent, no child -- the bookkeeping pair the run loop keeps is set by hand,
    and the reply has to be on the queue by the time ``pause()`` returns.
    """
    worker = _real_worker(tmp_path)
    reply_q: "queue.Queue[object]" = queue.Queue()
    worker._current_query_id = "q-pause-instant"
    worker._current_reply_queue = reply_q

    assert worker.pause() is True, "the pause was refused"

    # Already there: no turn has run, so nothing else could have put it there.
    envelope = json.loads(reply_q.get_nowait())
    assert envelope["status"] == "pause", envelope
    assert envelope["query_id"] == "q-pause-instant", envelope
    assert envelope["content"] == "", envelope
    assert worker._pause_replied_query_id == "q-pause-instant"

    # One query, one pause reply: a second pause() adds nothing.
    assert worker.pause() is True
    assert reply_q.empty(), (
        "a second pause re-answered the same query: the latch did not hold"
    )


def test_the_pause_verb_never_answers_into_the_shared_queue(tmp_path):
    """No private queue (WLM handler, spawn auto-query): pause emits NOTHING.

    ``_output_queue`` is drained wholesale between callers, so a pause reply
    put there could be read as the answer to a different query entirely.
    """
    worker = _real_worker(tmp_path)
    worker._drain_queue(worker._output_queue)
    worker._current_query_id = "q-without-private-queue"
    worker._current_reply_queue = None

    assert worker.pause() is True

    assert worker._output_queue.empty(), (
        "the pause reply fell back to the shared output queue"
    )
    assert worker._pause_replied_query_id is None, (
        "the latch was set for a query that was never answered"
    )


def test_a_query_the_pause_answered_gets_no_second_pause_reply(tmp_path):
    """The instant frame and the turn-boundary frame are the SAME event.

    Driven for real, not simulated: ``run()`` dequeues a
    ``(query_id, query, reply_q)`` triple, the tool loop blocks inside
    ``Agent.process_query`` until this test has paused the worker, and only
    then returns. The pause is therefore already applied when the turn
    boundary (``run()``'s ``if self._holding_park():`` block) executes -- the
    one state in which a duplicate pause reply can appear. ``pause()``
    answers at the instant, so that boundary block must stay silent and the
    query's private queue must hold exactly ONE pause frame.

    The boundary's completion is observed, not slept for: it ends by parking
    the worker, and the park exit sets ``status = "ready"`` only AFTER the
    block (emission included) has run -- so seeing ``"ready"`` after
    ``resume()`` is proof the boundary was crossed.
    """
    worker = _real_worker(tmp_path)
    reply_q: "queue.Queue[object]" = queue.Queue()
    entered = threading.Event()
    release = threading.Event()

    class _TurnHeldOpen:
        """Minimal agent: the turn stays open until the test releases it."""

        session_id = "sess-sleep-pause"

        def process_query(self, query):
            entered.set()
            release.wait(WAKE_DEADLINE * 2)
            return iter(())

    worker._agent = _TurnHeldOpen()
    runner = threading.Thread(
        target=worker.run, name="sleeper-run", daemon=True
    )
    runner.start()
    try:
        worker._input_queue.put(("q-once", "hold the turn open", reply_q))
        assert entered.wait(WAKE_DEADLINE), (
            "the run loop never reached the turn: nothing was in flight"
        )
        assert worker._current_query_id == "q-once"

        assert worker.pause() is True, "the pause was refused"
        assert not reply_q.empty(), (
            "pause() did not answer the in-flight query at the pause instant"
        )

        # Let the turn finish and cross its boundary with the pause in force.
        release.set()
        deadline = time.monotonic() + WAKE_DEADLINE
        while time.monotonic() < deadline:
            if worker.status == "paused" and worker.current_task is None:
                break
            time.sleep(0.01)
        else:
            raise AssertionError(
                f"the pause never parked the worker (status={worker.status!r})"
            )

        assert worker.resume() is True
        while time.monotonic() < deadline:
            if worker.status == "ready":
                break
            time.sleep(0.01)
        else:
            raise AssertionError("the worker never left the pause")

        frames = []
        while True:
            try:
                frames.append(json.loads(reply_q.get_nowait()))
            except queue.Empty:
                break
        pause_frames = [
            frame for frame in frames
            if frame.get("status") in PAUSE_REPLY_STATUSES
            and frame.get("query_id") == "q-once"
        ]
        assert len(pause_frames) == 1, (
            f"one query got {len(pause_frames)} pause replies ({frames!r}): "
            "the pause-instant frame and the turn-boundary frame are the same "
            "event, so a second one is a duplicate reply for a query that "
            "already has its verdict"
        )
    finally:
        release.set()
        worker._stop_event.set()
        runner.join(timeout=WAKE_DEADLINE)


# ---------------------------------------------------------------------------
# Cross-process: the real control plane wakes a real Sleep in a child
# ---------------------------------------------------------------------------


def build_sleeping_worker(*, report_path=None):
    """A ``worker_factory`` that runs the REAL ``Sleep`` tool in the child.

    Built inside the child process, named by ``module:attr`` in the runtime
    spec. It mirrors the THREE contracts the runtime relies on -- the
    ``(query_id, query, reply_q)`` input triple, the control verbs, and the
    pause reply a paused body owes the query it is in -- and binds the tool
    exactly where ``WorkerThread._run_tool_loop`` does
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
            #: The in-flight query, mirroring the body's own bookkeeping
            #: (worker_thread.py:2769, :5810-5811): ``pause()`` answers this
            #: query on its PRIVATE queue, at the pause instant.
            self._current_query_id = None
            self._current_reply_queue = None
            #: The one-shot latch: the query id whose pause reply already went
            #: out (worker_thread.py:2770-2776).
            self._pause_replied_query_id = None

        def run(self) -> None:
            while True:
                try:
                    item = self._input_queue.get(timeout=0.02)
                except queue.Empty:
                    continue
                if item is None:
                    return
                _query_id, _query, _reply_q = item
                # Latch first, then the new id -- the same order the real body
                # keeps, so a pause racing this dequeue cannot answer twice.
                self._pause_replied_query_id = None
                self._current_query_id = _query_id
                self._current_reply_queue = _reply_q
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
                # The query was already answered -- at the pause instant, by
                # pause() below -- so the body stays parked and then leaves
                # without a SECOND reply, exactly as the real body does.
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
            # The third contract (worker_thread.py:3646-3675): answer the query
            # this pause landed ON, now, on its private queue -- once per
            # query, never the shared _output_queue.
            query_id = self._current_query_id
            reply_q = self._current_reply_queue
            if (
                query_id is not None
                and reply_q is not None
                and self._pause_replied_query_id != query_id
            ):
                self._pause_replied_query_id = query_id
                reply_q.put(json.dumps({
                    "content": "",
                    "status": "pause",
                    "query_id": query_id,
                }))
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
    tmp_path,
):
    """MEASURED across the socket: ``control pause`` ends a real child's Sleep.

    Both halves are timed: the child's own ``Sleep`` clock and the pause -> wake
    latency observed by the supervisor.
    """

    # UNPINNED on purpose: this runs the production default, PAUSE_HOLD, under
    # which the supervisor's wait continues until the child REPLIES. It ends
    # here because the paused body answers the query it is in at the pause
    # instant (worker_thread.pause() -> that query's private reply queue), so
    # the supervisor learns the pause from the child's own reply instead of by
    # abandoning the wait. Pinning the ABANDON policy was once the only way
    # this test could finish; that pin is gone, and the wait below still has to
    # end well inside WAKE_DEADLINE. Both policies live in
    # tests/test_pause_in_flight_policy.py.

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
