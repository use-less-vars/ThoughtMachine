"""
worker stop propagation -- the SESSION's cooperative wind-down.

The entry point is ``WorkerThread.request_cooperative_stop()``: the third
worker stop, distinct from ``kill()`` (the operator's abrupt terminating abort)
and from ``stop()``/``detach()`` (the recoverable park).

Contracts under test:

  A1. A cooperative stop mid-turn makes the worker pass through an observable
      'stopping' status and terminate with 'stopped'.
  A2. The stop is cooperative, not instant death: the in-flight tool completes,
      the NEXT tool never starts.
  A3. Stopping a worker stops+removes its worker-owned containers (label
      thoughtmachine.worker=<session_id>:<worker_name>) via the container manager, and
      never touches resource containers (thoughtmachine.resource label /
      tm-res-* name / tm-resource-git image) -- the wind-down exits the run loop
      normally, so its own teardown still runs.

No real LLM, no real Docker, no sleeps > 1s, no production code changes.
The container manager is a plain mock: discovery is prod's job, the tests
only assert which containers stop/remove are called with.

Run:  python3 -m pytest tests/test_worker_stop_propagation.py -v
"""

_WS = "ws-test"

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.workspace.worker import WorkerThread  # noqa: E402
import tools.workspace.worker_container as worker_container  # noqa: E402
from thoughtmachine.container_record import (  # noqa: E402
    LIFECYCLE_EPHEMERAL,
    RECORD_LABEL_KEY,
)

SYS_PROMPT = "You are a helpful worker assistant."


def make_fake_agent(time_state_value="LOW", restriction_reason=None):
    """Minimal fake agent whose .state mirrors what run() resets per query."""
    state = SimpleNamespace(
        current_turn=0,
        turn_state=None,
        last_turn_warning_state=None,
        restrictions_active=False,
        restrictions_pending=False,
        restriction_reason=restriction_reason,
        time_start=0.0,
        last_time_warning_state=None,
        time_state=SimpleNamespace(value=time_state_value),
    )
    return SimpleNamespace(state=state)


def make_thread(workspace_dir, name="w-test", timeout=60, session_id="s1"):
    return WorkerThread(workspace_id=_WS, 
        name=name,
        definition={"system_prompt": SYS_PROMPT},
        agent_config={"model": "gpt-4o"},
        workspace_dir=Path(workspace_dir),
        session_id=session_id,
        timeout_seconds=timeout,
    )


class _FakeEventBus:
    """Callable stand-in for agent.events.EventBus."""

    def __init__(self, *a, **k):
        pass

    def publish(self, *a, **k):
        return None


class _RunSafetyPatches(unittest.TestCase):
    """Patches event plumbing so WorkerThread.run() can execute headlessly."""

    def setUp(self):
        patchers = [
            mock.patch("tools.workspace.worker.EventBus", new=_FakeEventBus),
            mock.patch("tools.workspace.worker.register_worker_event_bus",
                       new=lambda *a, **k: None),
            mock.patch("tools.workspace.worker.unregister_worker_event_bus",
                       new=lambda *a, **k: None),
            mock.patch("tools.workspace.worker.global_event_bus", new=None),
            mock.patch.object(
                worker_container,
                "find_by_docker_label",
                new=lambda record_id, vault_root=None: SimpleNamespace(
                    lifecycle_class=LIFECYCLE_EPHEMERAL,
                ),
            ),
        ]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)
        super().setUp()


class _Record:
    """Thread-safe marker store: record(key) / contains(key) / wait_for(key, timeout)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._events = {}

    def record(self, key):
        with self._lock:
            ev = self._events.get(key)
            if ev is None:
                ev = threading.Event()
                self._events[key] = ev
            ev.set()

    def contains(self, key):
        with self._lock:
            ev = self._events.get(key)
            return ev is not None and ev.is_set()

    def wait_for(self, key, timeout):
        with self._lock:
            ev = self._events.get(key)
            if ev is None:
                ev = threading.Event()
                self._events[key] = ev
        return ev.wait(timeout)


class _StopAwareFakeAgent:
    """Fake agent that runs two tool calls and honours a stop between them.

    The REAL WorkerThread._run_tool_loop drives this generator, so the fake
    must expose everything the loop touches: ``.state`` (per-query reset by
    run()), ``.process_query(query)`` generator, and ``.request_pause()``
    (called at the per-event stop check, worker.py L1170 — a SimpleNamespace
    fake without it would crash the stop path).
    """

    def __init__(self, record, stop_check, tool_sleep=0.25):
        self.state = make_fake_agent().state
        self._record = record
        self._stop_check = stop_check
        self._tool_sleep = tool_sleep

    def request_pause(self):
        return None

    def process_query(self, query):
        # Tool 1 — the in-flight tool that must be allowed to complete.
        yield {"type": "tool_call", "tool_name": "SlowTool",
               "tool_call_id": "call-1", "arguments": {}}
        self._record.record("tool1_started")
        time.sleep(self._tool_sleep)
        self._record.record("tool1_completed")
        yield {"type": "tool_result", "tool_name": "SlowTool",
               "tool_call_id": "call-1", "success": True, "result": "ok"}
        if self._stop_check():
            self._record.record("cooperative_stop")
            yield {"type": "agent_responded", "status": "stopped",
                   "content": "stopped"}
            return
        # Tool 2 — must never start once stop() has been requested.
        self._record.record("tool2_started")
        yield {"type": "tool_call", "tool_name": "SecondTool",
               "tool_call_id": "call-2", "arguments": {}}
        self._record.record("tool2_completed")
        yield {"type": "tool_result", "tool_name": "SecondTool",
               "tool_call_id": "call-2", "success": True, "result": "ok"}
        yield {"type": "agent_responded", "status": "final", "content": "done"}


# Container fakes — the mocked container manager only records calls; prod
# does the discovery. Labels encode the NEW contract: worker-owned containers
# carry thoughtmachine.worker=<session_id>:<worker_name> (the owning worker's
# identity — "s1:w-stop-clean" matches the A3 thread w-stop-clean in
# session s1); resource containers carry thoughtmachine.resource and/or
# tm-res-* / tm-resource-git names.
WORKER_CONTAINER = SimpleNamespace(
    id="c-w1",
    name="tm-worker-w-stop-clean",
    labels={"thoughtmachine.worker": "s1:w-stop-clean", RECORD_LABEL_KEY: "rec-worker-stop"},
)
RESOURCE_CONTAINER = SimpleNamespace(
    id="c-res",
    name="tm-resource-git",
    labels={"thoughtmachine.resource": "git"},
)


def _called_with(mock_obj, container):
    """True if any recorded call passed the container object, its id or name."""
    for call in mock_obj.call_args_list:
        values = list(call.args or ()) + list((call.kwargs or {}).values())
        for v in values:
            if v == container or v == container.id or v == container.name:
                return True
    return False


def wait_for_status(thread, value, timeout):
    """Poll thread.status until it equals value (or the timeout elapses)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if thread.status == value:
            return True
        time.sleep(0.02)
    return thread.status == value


class TestStopPropagation(_RunSafetyPatches):
    """A1/A2/A3 — stop mid-turn: statuses, cooperativity, container cleanup."""

    def _start_and_stop_mid_turn(self, tmp, name, cm=None, tool_sleep=0.25):
        """Start a worker, enqueue a query, let tool 1 begin, then wind it down.

        The wind-down is ``request_cooperative_stop()`` -- the SESSION stop, NOT
        ``kill()`` (which would report 'killed') and NOT ``stop()``/``detach()``
        (which would park the worker as 'detached').

        Returns (thread, record) with the worker winding down (the request was
        made while tool 1 was still sleeping).
        """
        record = _Record()
        thread = make_thread(tmp, name=name)
        # Skip StateBridge/EventProcessor lazy-init -> fully headless.
        thread._state_bridge = SimpleNamespace(context_length=0)
        if cm is not None:
            # NEW prod contract: WorkerThread gains a container_manager
            # constructor param stored as self._container_manager.
            thread._container_manager = cm
        thread._agent = _StopAwareFakeAgent(
            record, lambda: thread._stop_event.is_set(), tool_sleep
        )
        thread._input_queue.put("query-1")
        thread.start()
        if not record.wait_for("tool1_started", 5):
            thread.kill()
            thread.join(5)
            raise AssertionError("worker never reached tool 1")
        # Mid-turn, with tool 1 still sleeping: the session's cooperative stop.
        thread.request_cooperative_stop()
        return thread, record

    def test_stop_mid_turn_transitions_stopping_then_stopped(self):
        with tempfile.TemporaryDirectory() as tmp:
            thread, record = self._start_and_stop_mid_turn(tmp, name="w-stop-mid")
            try:
                # Contract: between the request and termination an observable
                # 'stopping' status must appear.
                self.assertTrue(
                    wait_for_status(thread, "stopping", 5),
                    msg=(
                        "'stopping' status was never observed; "
                        f"final thread.status = {thread.status!r}"
                    ),
                )
                # Sanity: the stop really happened mid-turn.
                self.assertTrue(record.contains("tool1_started"))
                thread.join(5)
                self.assertFalse(thread.is_alive())
                # Contract: terminal status is 'stopped' (not 'killed', which is
                # the operator's abrupt abort, and not 'detached').
                self.assertEqual(
                    thread.status, "stopped",
                    msg=f"expected terminal status 'stopped', got {thread.status!r}",
                )
            finally:
                thread.kill()
                thread.join(5)

    def test_stop_is_cooperative_at_tool_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            thread, record = self._start_and_stop_mid_turn(tmp, name="w-stop-coop")
            try:
                thread.join(5)
                self.assertFalse(thread.is_alive())
                # The in-flight tool completes (cooperative, not instant death).
                self.assertTrue(record.contains("tool1_started"))
                self.assertTrue(
                    record.contains("tool1_completed"),
                    msg="in-flight tool must be allowed to complete",
                )
                # The NEXT tool never starts.
                self.assertFalse(
                    record.contains("tool2_started"),
                    msg="next tool must not start after stop()",
                )
                self.assertFalse(record.contains("tool2_completed"))
                # The wind-down terminates the worker cooperatively: 'stopped'.
                self.assertEqual(
                    thread.status, "stopped",
                    msg=f"expected terminal status 'stopped', got {thread.status!r}",
                )
            finally:
                thread.kill()
                thread.join(5)

    def test_stop_cleans_up_worker_owned_containers(self):
        cm = mock.Mock()
        # Harness fix: configure discovery so the cleanup path has containers
        # to iterate (a plain unconfigured Mock is non-iterable — harness
        # bug, not a contract weakening). Contract asserts unchanged.
        cm.list_containers.return_value = [WORKER_CONTAINER, RESOURCE_CONTAINER]
        with tempfile.TemporaryDirectory() as tmp:
            thread, _ = self._start_and_stop_mid_turn(tmp, name="w-stop-clean", cm=cm)
            try:
                thread.join(5)
                self.assertFalse(thread.is_alive())
                # Worker-owned container (thoughtmachine.worker label) must be
                # stopped AND removed. RED today: no container manager calls.
                self.assertTrue(
                    _called_with(cm.stop, WORKER_CONTAINER),
                    msg=f"container_manager.stop never called with worker container; "
                        f"stop calls={cm.stop.call_args_list}",
                )
                self.assertTrue(
                    _called_with(cm.remove, WORKER_CONTAINER),
                    msg=f"container_manager.remove never called with worker container; "
                        f"remove calls={cm.remove.call_args_list}",
                )
                # Resource containers must never be touched by worker cleanup.
                self.assertFalse(_called_with(cm.stop, RESOURCE_CONTAINER))
                self.assertFalse(_called_with(cm.remove, RESOURCE_CONTAINER))
            finally:
                thread.kill()
                thread.join(5)



# ---------------------------------------------------------------------------
# The DEFAULT substrate is a child-process body.
#
# ``resolve_runtime_mode()`` returns ``process`` when ``WORKER_RUNTIME_MODE`` is
# unset, so in production the object the bridge holds is a supervisor HANDLE
# whose turn loop runs in a CHILD interpreter.  The local
# ``request_cooperative_stop()`` call cannot reach that body, so the fenced
# ``cooperative_stop`` command is the LIVE path of a session STOP -- these
# tests pin it (and the local-body case, where no command may be written).
# ---------------------------------------------------------------------------


class _ProcessHandle:
    """Supervisor-side handle for a body running in a CHILD interpreter."""

    worker_name = "w-proc"
    _runtime_mode = "process"
    is_runtime_child = False

    def __init__(self, worker_dir, record, *, polls=False, local_raises=False):
        self._worker_dir = Path(worker_dir)
        self._record = record
        self._polls = polls
        self._local_raises = local_raises
        self.local_calls = 0
        self.local_reasons = []
        self.kill_calls = 0

    def _fence(self):
        return "FENCE-SENTINEL"

    def polls_command(self):
        return self._polls

    def request_cooperative_stop(self, reason=None):
        self.local_calls += 1
        self.local_reasons.append(reason)
        self._record.record("local_call")
        if self._local_raises:
            raise RuntimeError("local call blew up")
        return True

    def kill(self):
        self.kill_calls += 1


def _write_recorder():
    """Record ``write_command(worker_dir, action, fence, **kwargs)`` calls."""
    calls = []

    def recorder(worker_dir, action, fence, **kwargs):
        calls.append(
            {
                "worker_dir": worker_dir,
                "action": action,
                "fence": fence,
                "kwargs": kwargs,
            }
        )
        return True

    return calls, recorder


class TestCooperativeStopAcrossProcesses(_RunSafetyPatches):
    """Session STOP must cross the process boundary, cooperatively."""

    def test_child_process_body_is_reached_by_the_fenced_command(self):
        from tools.workspace.worker_thread import (
            _COOPERATIVE_STOP_ACTION,
            _COOPERATIVE_STOP_REASON,
            request_worker_cooperative_stop,
        )

        record = _Record()
        with tempfile.TemporaryDirectory() as tmp:
            handle = _ProcessHandle(tmp, record, polls=False)
            calls, recorder = _write_recorder()
            with mock.patch(
                "tools.workspace.worker_thread.write_command", new=recorder
            ):
                signalled = request_worker_cooperative_stop(handle)

            self.assertTrue(signalled)
            self.assertEqual(len(calls), 1, msg=f"write_command calls={calls}")
            call = calls[0]
            self.assertEqual(call["action"], _COOPERATIVE_STOP_ACTION)
            self.assertEqual(call["action"], "cooperative_stop")
            self.assertEqual(call["fence"], "FENCE-SENTINEL")
            self.assertEqual(Path(str(call["worker_dir"])), Path(tmp))
            self.assertEqual(
                call["kwargs"].get("reason"), _COOPERATIVE_STOP_REASON
            )
            # An unstamped command is the CROSS-PROCESS writer's mark: stamping
            # a sequence this process never issued would let a later local
            # control write discard the stop.
            self.assertNotIn("control_seq", call["kwargs"])
            # Never a kill, whatever else happens.
            self.assertEqual(handle.kill_calls, 0)
            self.assertTrue(record.contains("local_call"))

    def test_local_body_is_not_written_a_command(self):
        """A body in THIS interpreter polls the channel itself: local is enough."""
        from tools.workspace.worker_thread import request_worker_cooperative_stop

        record = _Record()
        with tempfile.TemporaryDirectory() as tmp:
            handle = _ProcessHandle(tmp, record, polls=True)
            calls, recorder = _write_recorder()
            with mock.patch(
                "tools.workspace.worker_thread.write_command", new=recorder
            ):
                signalled = request_worker_cooperative_stop(handle)

            self.assertTrue(signalled)
            self.assertEqual(handle.local_calls, 1)
            self.assertEqual(calls, [], msg="a thread-mode body must not get a command")

    def test_command_is_written_even_when_the_local_call_raises(self):
        """One worker's failure must not stop the STOP reaching the others."""
        from tools.workspace.worker_thread import request_worker_cooperative_stop

        record = _Record()
        with tempfile.TemporaryDirectory() as tmp:
            handle = _ProcessHandle(tmp, record, polls=False, local_raises=True)
            calls, recorder = _write_recorder()
            with mock.patch(
                "tools.workspace.worker_thread.write_command", new=recorder
            ):
                signalled = request_worker_cooperative_stop(handle)

            self.assertTrue(signalled)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["action"], "cooperative_stop")

    def test_object_without_the_command_channel_is_only_called_locally(self):
        """A duck-typed double cannot be reached across a process boundary."""
        from tools.workspace.worker_thread import request_worker_cooperative_stop

        class _Plain:
            worker_name = "w-plain"

            def __init__(self):
                self.local_calls = 0

            def request_cooperative_stop(self, reason=None):
                self.local_calls += 1
                return True

        handle = _Plain()
        calls, recorder = _write_recorder()
        with mock.patch(
            "tools.workspace.worker_thread.write_command", new=recorder
        ):
            signalled = request_worker_cooperative_stop(handle)

        self.assertTrue(signalled)
        self.assertEqual(handle.local_calls, 1)
        self.assertEqual(calls, [])


# ---------------------------------------------------------------------------
# The abandoned turn's JOB must be terminalized with the registry's OWN word.
# ---------------------------------------------------------------------------


class TestCooperativeStopTerminalizesTheAbandonedJob(_RunSafetyPatches):
    """A turn abandoned by the session STOP is never left 'running'.

    ``interrupted`` is a member of the job registry's EXISTING terminal
    vocabulary (``agent.config.defaults.TERMINAL_STATUSES``) -- not a status
    invented for this slice -- and the write goes through the registry's
    ordinary ``terminalize`` entry point.
    """

    def test_interrupted_is_in_the_job_registry_terminal_vocabulary(self):
        from agent.config.defaults import TERMINAL_STATUSES

        self.assertIn("interrupted", TERMINAL_STATUSES)

    def test_cooperative_stop_terminalizes_the_abandoned_job_as_interrupted(self):
        from tools.workspace.worker_thread import _COOPERATIVE_STOP_REASON

        term_calls = []

        class _FakeRegistry:
            def terminalize(self, job_id, status="paused", envelope=None, **kwargs):
                term_calls.append(
                    {
                        "job_id": job_id,
                        "status": status,
                        "envelope": envelope,
                        "kwargs": kwargs,
                    }
                )
                return {"job_id": job_id, "status": status}

        record = _Record()
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
            "tools.workspace.worker_thread._get_worker_job_registry",
            new=lambda: _FakeRegistry(),
        ):
            thread = make_thread(tmp, name="w-stop-journal")
            thread._state_bridge = SimpleNamespace(context_length=0)
            thread._agent = _StopAwareFakeAgent(
                record, lambda: thread._stop_event.is_set(), 0.25
            )
            thread._input_queue.put("query-1")
            thread.start()
            try:
                self.assertTrue(
                    record.wait_for("tool1_started", 5),
                    msg="worker never reached tool 1",
                )
                # The job this turn belongs to: set while the turn is in flight.
                thread._current_query_id = "job-coop-1"
                thread.request_cooperative_stop()
                thread.join(5)

                # Everything is read INSIDE the try: the finally's kill() would
                # (correctly) stamp the terminal status 'killed'.
                self.assertFalse(thread.is_alive())
                self.assertEqual(
                    thread.status, "stopped",
                    msg=f"expected terminal status 'stopped', got {thread.status!r}",
                )
                self.assertEqual(
                    len(term_calls), 1,
                    msg=f"the abandoned job was not terminalized: {term_calls}",
                )
                call = term_calls[0]
                self.assertEqual(call["job_id"], "job-coop-1")
                # The registry's EXISTING terminal word for an abandoned turn.
                self.assertEqual(call["status"], "interrupted")
                envelope = call["envelope"] or {}
                self.assertEqual(envelope.get("status"), "interrupted")
                self.assertEqual(envelope.get("reason"), _COOPERATIVE_STOP_REASON)
            finally:
                thread.kill()
                thread.join(5)


if __name__ == "__main__":
    unittest.main()
