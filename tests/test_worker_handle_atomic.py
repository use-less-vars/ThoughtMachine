"""The instance record and its handle are ONE step -- spawn refuses, not shutdown.

Measured defect: eight ``multiprocessing.spawn spawn_main`` server children
survived, roughly one per ``Worker(action=spawn, force=True)``.  Each force
spawn left its predecessor's child alive, the runtime tracker held no pid for
it, and shutdown could only print ``... has no pid -- cannot terminate the
child; it may outlive shutdown`` (15x) while the child kept running.

The invariant these tests pin:

* a live child without a handle is impossible **by construction** --
  ``ExecutionTracker.register_live_child`` reads the pid from the child BEFORE
  anything is stored and inserts the record in a single step, so a spawn whose
  handle cannot be recorded RAISES and leaves no record behind;
* ``terminate_all`` has exactly three behaviours: no live child -> silent
  skip; a handle -> reap it; a LIVE child with no handle -> raise.

Only the process objects are fakes.  No real process is spawned or signalled.
"""

from __future__ import annotations

import json
import os
import signal
import sys
import threading

import pytest

from tools.workspace.worker_execution import (
    ExecutionTracker,
    UnreapedWorkerChildError,
    WorkerHandleError,
    WorkerHandleRegistrationError,
)


# ---------------------------------------------------------------------------
# fakes -- process HANDLES only, nothing is started
# ---------------------------------------------------------------------------

class _LiveChild:
    """A live child process handle with a real-looking pid."""

    def __init__(self, pid: int = 4242) -> None:
        self.pid = pid
        self.terminate_calls = 0

    def is_alive(self) -> bool:  # noqa: D102 - fake
        return True

    def kill(self) -> None:  # noqa: D102 - fake
        self.terminate_calls += 1


class _HandlelessChild:
    """A LIVE child whose pid cannot be read (the unrecordable handle)."""

    @property
    def pid(self):  # noqa: D102 - fake: reading the handle is what fails
        raise AttributeError("pid")

    def is_alive(self) -> bool:  # noqa: D102 - fake
        return True

    def kill(self) -> None:  # noqa: D102 - fake
        pass


class _GoneChild:
    """A child handle for a process that is already gone."""

    pid = None

    def is_alive(self) -> bool:  # noqa: D102 - fake
        return False


class _Logs:
    """Capture ``worker_execution._log`` lines instead of emitting them."""

    def __init__(self) -> None:
        self.lines = []

    def __call__(self, level, component, message) -> None:
        self.lines.append((level, str(message)))

    def install(self, monkeypatch) -> "_Logs":
        import tools.workspace.worker_execution as worker_execution_module

        monkeypatch.setattr(worker_execution_module, "_log", self)
        return self

    def messages(self):
        return [m for _level, m in self.lines]


# ---------------------------------------------------------------------------
# 1. fail closed at SPAWN: no record without a handle
# ---------------------------------------------------------------------------

def test_spawn_without_handle_fails_loudly():
    """A child that exists but whose pid cannot be attached raises -- no record.

    The registry must be EMPTY afterwards: a half-registered instance is
    exactly the orphan (a live child nobody can name) this guard removes.
    """
    tracker = ExecutionTracker()
    child = _HandlelessChild()

    with pytest.raises(WorkerHandleRegistrationError) as excinfo:
        tracker.register_live_child(
            "worker-a", child, query_id="q1", tool_call_id="call_01"
        )

    message = str(excinfo.value)
    assert "worker-a" in message, message
    assert "pid=" in message, f"the refusal must name the pid: {message!r}"
    assert "handle='pid'" in message, message
    assert isinstance(excinfo.value, WorkerHandleError)

    assert tracker.active_count() == 0, (
        "a child whose handle could not be recorded left a half-registered "
        f"record behind: {tracker._executions!r}"
    )
    assert tracker._executions == {}


def test_spawn_registers_the_pid_and_the_handle_together():
    """The positive direction: one step, one record, handle and pid both there."""
    tracker = ExecutionTracker()
    child = _LiveChild(pid=4243)

    execution_id = tracker.register_live_child(
        "worker-a", child, query_id="q1", tool_call_id="call_02"
    )

    details = tracker._executions[execution_id]
    assert details["pid"] == 4243
    assert details["process"] is child
    assert details["tool_call_id"] == "call_02"
    assert details["type"] == "subprocess"


# ---------------------------------------------------------------------------
# 2. terminate_all: (i) nothing live -> silent skip
# ---------------------------------------------------------------------------

def test_terminate_all_skips_when_no_live_child(monkeypatch):
    """No live child is a NORMAL state: no raise, and no 'has no pid' line.

    CHANGED (D1): a ``subprocess`` record that names NO child can no longer be
    created at all -- ``register`` refuses it -- so "nothing was started here"
    is expressed by having no record, not by a pid-less one.  The sweep must
    stay SILENT for the remaining legitimate shape: a handle whose process is
    already gone.  The refusal itself is pinned at the end of this test (and in
    ``test_register_refuses_a_subprocess_without_a_pid``).
    """
    logs = _Logs().install(monkeypatch)
    tracker = ExecutionTracker()
    tracker.add("w1:call_dead", {"type": "subprocess", "process": _GoneChild()})

    tracker.terminate_all("w1", None, None)

    assert tracker.active_count() == 0
    assert not [m for m in logs.messages() if "has no pid" in m], logs.messages()
    assert not [m for m in logs.messages() if "cannot terminate" in m], logs.messages()

    # The pid-less record this test used to store is now refused at the door.
    with pytest.raises(WorkerHandleRegistrationError):
        tracker.register("w1", tool_call_id="call_book", type="subprocess")
    assert tracker.active_count() == 0, (
        f"a pid-less subprocess record was stored anyway: {tracker._executions!r}"
    )


# ---------------------------------------------------------------------------
# 3. terminate_all: (ii) a handle exists -> reap it, exactly once
# ---------------------------------------------------------------------------

def test_terminate_all_reaps_when_handle_exists(monkeypatch):
    """A child with a pid is signalled ONCE (and never as a process group)."""
    killed = []
    killed_groups = []

    monkeypatch.setattr("os.getpgid", lambda p: 5555 if p == 4242 else 111)
    monkeypatch.setattr("os.kill", lambda p, sig: killed.append((p, sig)))
    monkeypatch.setattr("os.killpg", lambda p, sig: killed_groups.append((p, sig)))

    tracker = ExecutionTracker()
    tracker.kill_grace_seconds = 0.0
    child = _LiveChild(pid=4242)
    tracker.register_live_child("w1", child, tool_call_id="call_03")

    tracker.terminate_all("w1", None, None)

    assert killed.count((4242, signal.SIGTERM)) == 1, (
        f"the tracked child was not reaped exactly once: {killed!r}"
    )
    assert killed_groups == [], (
        f"a non-leader pid was signalled as a process group: {killed_groups!r}"
    )
    assert tracker.active_count() == 0


# ---------------------------------------------------------------------------
# 4. terminate_all: (iii) a LIVE child with no handle -> RAISE, never warn
# ---------------------------------------------------------------------------

def test_terminate_all_raises_on_live_child_without_handle(monkeypatch):
    """A live child nobody can name is a BUG: raise, naming worker and call id."""
    logs = _Logs().install(monkeypatch)
    killed = []
    monkeypatch.setattr("os.kill", lambda p, sig: killed.append((p, sig)))

    tracker = ExecutionTracker()
    tracker.kill_grace_seconds = 0.0
    tracker.add("w1:call_09", {"type": "subprocess", "process": _HandlelessChild()})

    with pytest.raises(UnreapedWorkerChildError) as excinfo:
        tracker.terminate_all("w1", None, None)

    message = str(excinfo.value)
    assert "w1" in message, f"the refusal must name the worker: {message!r}"
    assert "call_09" in message, f"the refusal must name the call id: {message!r}"
    assert isinstance(excinfo.value, WorkerHandleError)

    assert killed == [], f"an unnameable child was 'reaped' blind: {killed!r}"
    assert not [m for m in logs.messages() if "has no pid" in m], logs.messages()
    assert tracker.active_count() == 1, (
        "the unreapable record was forgotten -- a live child must never be "
        "dropped from the tracker"
    )


# ---------------------------------------------------------------------------
# 5. force-replace: the PREDECESSOR's child is reaped before the successor
# ---------------------------------------------------------------------------

class _Predecessor:
    """The instance a force-spawn REPLACES: a tracker and an identity only."""

    def __init__(self, tracker, worker_name: str = "worker-a", session_id: str = "s1"):
        self._execution_tracker = tracker
        self.worker_name = worker_name
        self.session_id = session_id
        self._container_manager = None


class _Spawner:
    """The only attribute ``_reap_predecessor_executions`` reads off ``self``."""

    worker_name = "worker-a"


def test_force_replace_reaps_the_predecessors_child(monkeypatch):
    """Force-replace reaps the OLD instance's child -- exactly once.

    The predecessor's tracker is the only thing that still names the child it
    forked; once the force loop unregisters the thread, nothing can reap it.
    So the reap happens on the predecessor itself, before the successor exists.
    """
    from tools.workspace.worker_thread import Worker

    killed = []
    killed_groups = []
    monkeypatch.setattr("os.getpgid", lambda p: 5555 if p == 4242 else 111)
    monkeypatch.setattr("os.kill", lambda p, sig: killed.append((p, sig)))
    monkeypatch.setattr("os.killpg", lambda p, sig: killed_groups.append((p, sig)))

    tracker = ExecutionTracker()
    tracker.kill_grace_seconds = 0.0
    child = _LiveChild(pid=4242)
    tracker.register_live_child("worker-a", child, tool_call_id="call_10")
    predecessor = _Predecessor(tracker)

    Worker._reap_predecessor_executions(
        _Spawner(), predecessor, "worker-a (session=s1)"
    )

    assert killed.count((4242, signal.SIGTERM)) == 1, (
        "the replaced instance's child was not reaped exactly once: "
        f"{killed!r}"
    )
    assert killed_groups == [], (
        f"the child was signalled as a process group: {killed_groups!r}"
    )
    assert tracker.active_count() == 0, (
        "the predecessor's tracker still holds the child it just reaped"
    )



# ---------------------------------------------------------------------------
# 6. D1 -- the second birth path: a record that names no child is refused
# ---------------------------------------------------------------------------

def test_register_refuses_a_subprocess_without_a_pid():
    """CASE (A): a child that EXISTS with no reported handle is refused.

    ``register()`` is the BIRTH path: a caller reaching it is naming the handle
    that will reap a child.  D1's defect was storing ``pid=None`` here, which at
    teardown is indistinguishable from "nothing was ever started", so the sweep
    reported success while the child kept running.  The refusal must NAME the
    worker and the call, and must store NOTHING.

    This is deliberately SEPARATE from case (B): a call-START event (no child
    born) must register nothing and raise nothing -- see
    ``test_execution_kill_target_guard.py::
    test_call_start_event_registers_nothing_and_raises_nothing``.
    """
    tracker = ExecutionTracker()

    with pytest.raises(WorkerHandleRegistrationError) as excinfo:
        tracker.register("worker-a", tool_call_id="call_book", type="subprocess")

    message = str(excinfo.value)
    assert "worker-a" in message, message
    assert "call_book" in message, message
    assert isinstance(excinfo.value, WorkerHandleError)
    assert tracker.active_count() == 0, (
        f"a pid-less subprocess record was stored anyway: {tracker._executions!r}"
    )

    # A container execution is a different handle: it is still registrable
    # without a pid, because the container id is what terminates it.
    assert tracker.register(
        "worker-a", tool_call_id="call_cont", type="docker_exec", container_id="c1"
    )
    assert tracker.active_count() == 1


# ---------------------------------------------------------------------------
# 7. D5 -- force-replace is atomic across ALL stale instances
# ---------------------------------------------------------------------------

class _Double:
    """A stale instance: identity, tracker and a kill counter."""

    status = "running"

    def __init__(self, tracker, session_id: str, instance_id: int = 1) -> None:
        self._execution_tracker = tracker
        self.worker_name = "worker-a"
        self.session_id = session_id
        self.instance_id = instance_id
        self._container_manager = None
        self._worker_ctx = None
        self.killed = False

    def is_alive(self) -> bool:  # noqa: D102 - fake
        return True

    def kill(self) -> None:  # noqa: D102 - fake
        self.killed = True

    def _save_context(self) -> None:  # noqa: D102 - fake
        return None


class _CleanTracker:
    """A predecessor tracker that released everything."""

    def __init__(self) -> None:
        self.reaped = 0

    def terminate_all(self, *args, **kwargs):  # noqa: D102 - fake
        self.reaped += 1


class _RefusingTracker:
    """A predecessor tracker that REFUSES to release its child."""

    def __init__(self, worker: str, call_id: str, pid: int) -> None:
        self._exc = WorkerHandleError(f"call {call_id} cannot be reaped")
        self._exc.unreaped_executions = [
            {"execution_id": f"{worker}:{call_id}", "pid": pid}
        ]
        self.reaped = 0

    def terminate_all(self, *args, **kwargs):  # noqa: D102 - fake
        self.reaped += 1
        raise self._exc


class _ForceSpawner:
    """A stand-in ``self`` for the ``_action_spawn`` force block."""

    worker_name = "worker-a"
    session_id = "s1"
    force = True

    def __init__(self, stale) -> None:
        self._stale = stale

    def _find_worker(self, workers, name):  # noqa: D102 - fake
        return workers[0]

    def _find_all_worker_threads(self, worker_name, session_id=None):  # noqa: D102
        return list(self._stale)

    _reap_predecessor_executions = None  # bound in the tests below


def test_force_replace_two_stale_instances_is_atomic(monkeypatch):
    """D5: a refusal on instance 2 must leave instance 1 untouched too.

    The reap is a precondition of the WHOLE replacement.  Sequential reaping
    inside the kill loop would kill+unregister instance 1 and only then discover
    that instance 2 refuses -- a half-replaced worker (1 dead, 2 alive) with no
    way back.  Both passes must therefore be separate: reap all, then kill.
    """
    from tools.workspace.worker import _worker_registry
    from tools.workspace.worker_thread import Worker as WorkerTool

    ok_tracker = _CleanTracker()
    ok = _Double(ok_tracker, "s1")
    refusing_tracker = _RefusingTracker("worker-a", "call_77", 4242)
    refusing = _Double(refusing_tracker, "s2", instance_id=2)

    spawner = _ForceSpawner([("s1", ok), ("s2", refusing)])
    spawner._reap_predecessor_executions = (
        lambda thread, label: WorkerTool._reap_predecessor_executions(
            spawner, thread, label
        )
    )
    before = sorted(_worker_registry.keys())

    result = WorkerTool._action_spawn(
        spawner, [{"name": "worker-a", "status": "ready"}], "ws-1"
    )

    assert "error" in result, f"the replacement was not refused: {result!r}"
    assert "s2" in result["error"], f"the failing instance is not named: {result['error']!r}"
    assert "call_77" in result["error"], (
        f"the refusal does not name the unreapable child: {result['error']!r}"
    )
    assert ok.killed is False, (
        "instance 1 was killed even though instance 2 could not release its child"
    )
    assert refusing.killed is False, "the refusing instance was killed anyway"
    assert ok_tracker.reaped == 1, (
        "pass 1 must still REAP what it can -- the reap is not the failure"
    )
    assert sorted(_worker_registry.keys()) == before, (
        "the registry changed despite the refusal (a successor or an "
        "unregistration leaked out of the failure path)"
    )


# ---------------------------------------------------------------------------
# 8. D4 -- an unreapable child is not forgotten; the shutdown sweep refuses
# ---------------------------------------------------------------------------

class _FailingTracker:
    """A tracker whose sweep raises a handle refusal naming one child."""

    def terminate_all(self, *args, **kwargs):  # noqa: D102 - fake
        exc = WorkerHandleError("call_42 is a LIVE child that cannot be signalled")
        exc.unreaped_executions = [{"execution_id": "w1:call_42", "pid": 4242}]
        raise exc


class _Sweep:
    """The attributes ``WorkerSupervisor._terminate_all`` reads off ``self``."""

    worker_id = "w1"
    session_id = "s1"
    _container_manager = None
    _resource_container_manager = None

    def __init__(self, tracker) -> None:
        self.execution_tracker = tracker


class _SilentTracker:
    """A tracker whose sweep succeeds (nothing left to reap)."""

    def terminate_all(self, *args, **kwargs):  # noqa: D102 - fake
        return None


def test_unreaped_child_surfaces_at_the_shutdown_sweep(monkeypatch):
    """D4: the stop does not lie, and it does not swallow -- it escalates.

    ``_terminate_tracked_executions`` must not abort a stop (the thread still has
    to die), so it RECORDS the child.  The last layer that still runs on the way
    out -- the lifecycle sweep -- is what turns that record into a refusal, and
    it drains the ledger so one leak cannot poison the next sweep.
    """
    import tools.workspace.worker_thread as worker_thread_module
    from infra.workspace_lifecycle_manager import WorkerSupervisor
    from tools.workspace.worker_thread import WorkerThread
    from tools.workspace.worker_thread import pop_unreaped_children

    pop_unreaped_children()  # start clean: this ledger is process-wide

    logged = []
    monkeypatch.setattr(
        worker_thread_module,
        "log",
        lambda level, component, message: logged.append((level, str(message))),
    )

    thread = _Double(_FailingTracker(), "s1")
    thread.unreaped_children = []

    # 1. The stop path records the child instead of raising.  The recorder lives
    # on WorkerThread (the class that owns the tracker); Worker is the TOOL
    # wrapper and has no such method.
    WorkerThread._terminate_tracked_executions(thread)

    assert thread.unreaped_children == [
        {"worker": "worker-a", "execution_id": "w1:call_42", "pid": 4242}
    ], thread.unreaped_children
    assert worker_thread_module._UNREAPED_CHILDREN, (
        "the unreapable child was logged and then forgotten"
    )
    errors = [m for level, m in logged if level == "ERROR"]
    assert errors, f"the missing reap was not logged at ERROR: {logged!r}"
    assert "UNABLE TO REAP" in errors[0], errors[0]
    assert "call_42" in errors[0], errors[0]

    # 2. The shutdown sweep refuses, naming the child, and drains the ledger.
    with pytest.raises(WorkerHandleError) as excinfo:
        WorkerSupervisor._terminate_all(_Sweep(_SilentTracker()))

    message = str(excinfo.value)
    assert "call_42" in message, message
    assert "4242" in message, message
    assert "worker-a" in message, message
    assert pop_unreaped_children() == [], (
        "the ledger was not drained -- one leak would fail every later sweep"
    )


# ---------------------------------------------------------------------------
# 9. D6 -- a DEAD predecessor's live child is still reaped
# ---------------------------------------------------------------------------

def test_dead_predecessor_thread_is_still_reaped(monkeypatch):
    """D6: liveness of the THREAD says nothing about its tracked child.

    The registry lookup that force-replace relies on must stay liveness-blind: a
    dead thread object still owns the tracker its child was registered in, and a
    child outliving a dead parent is exactly the leak.  Filtering on
    ``is_alive()`` would make those children unreachable.
    """
    from tools.workspace.worker import _registry_lock, _worker_registry
    from tools.workspace.worker_thread import Worker as WorkerTool

    killed = []
    killed_groups = []
    monkeypatch.setattr("os.getpgid", lambda p: 5555 if p == 4242 else 111)
    monkeypatch.setattr("os.kill", lambda p, sig: killed.append((p, sig)))
    monkeypatch.setattr("os.killpg", lambda p, sig: killed_groups.append((p, sig)))

    tracker = ExecutionTracker()
    tracker.kill_grace_seconds = 0.0
    tracker.register_live_child(
        "worker-dead", _LiveChild(pid=4242), tool_call_id="call_dead"
    )

    dead = _Double(tracker, "s9")
    dead.is_alive = lambda: False  # the THREAD is gone; its child is not

    key = ("s9", "worker-dead", 1)
    with _registry_lock:
        _worker_registry[key] = dead
    try:
        found = WorkerTool._find_all_worker_threads(
            _ForceSpawner([]), "worker-dead", session_id="s9"
        )
        assert [(sid, thread) for sid, thread in found] == [("s9", dead)], (
            "the lookup filtered out a dead predecessor, so its child became "
            f"unreachable: {found!r}"
        )

        WorkerTool._reap_predecessor_executions(
            _ForceSpawner([]), dead, "worker-dead (session=s9)"
        )
    finally:
        with _registry_lock:
            _worker_registry.pop(key, None)

    assert killed.count((4242, signal.SIGTERM)) == 1, (
        f"the dead predecessor's live child was not reaped: {killed!r}"
    )
    assert killed_groups == [], killed_groups
    assert tracker.active_count() == 0


# ---------------------------------------------------------------------------
# 10. item 4 -- "cannot tell" is its own outcome, never "alive"
# ---------------------------------------------------------------------------

def test_failed_kill_with_unanswerable_probe_is_named_unknown_not_alive(monkeypatch):
    """A probe that cannot answer must not be reported as a live child.

    THE RULE: at the kill-failure decision, liveness is three-valued --
    alive / gone / unknown.  ``_pid_is_alive`` (the escalation poll's yes/no
    question, where "cannot tell" must not stop the escalation) is NOT reused
    here, because reporting an unanswerable probe as "still ALIVE" fabricates
    the very fact the check exists to establish, and skipping it would bury a
    real leak.  So ``unknown`` is its own named outcome and it still refuses.
    """
    logs = _Logs().install(monkeypatch)
    # A non-leader pid, so the kill goes through ``os.kill`` (single target)...
    monkeypatch.setattr("os.getpgid", lambda p: 5555 if p == 4242 else 111)

    def _uninterpretable_kill(pid, sig):  # noqa: D102 - fake
        raise OSError(999, "an errno the probe cannot interpret")

    monkeypatch.setattr("os.kill", _uninterpretable_kill)

    tracker = ExecutionTracker()
    tracker.kill_grace_seconds = 0.0
    tracker.register("w1", tool_call_id="call_probe", type="subprocess", pid=4242)

    with pytest.raises(UnreapedWorkerChildError) as excinfo:
        tracker.terminate_all("w1", None, None)

    message = str(excinfo.value)
    assert "UNKNOWN" in message, (
        f"an unanswerable probe was not named as unknown: {message!r}"
    )
    assert "still ALIVE" not in message, (
        f"an unanswerable probe was reported as a live child: {message!r}"
    )
    assert "call_probe" in message, message
    assert [m for m in logs.messages() if "unknown_liveness" in m], logs.messages()
    assert tracker.active_count() == 1, (
        "the record was dropped although its child may still be running"
    )



# ---------------------------------------------------------------------------
# 11. the loop refuses to DOWNGRADE a birth refusal to a WARNING
# ---------------------------------------------------------------------------

class _RefusingRegisterTracker:
    """A tracker whose birth-path ``register()`` refuses (no handle)."""

    def __init__(self) -> None:
        self.calls = []

    def register(self, **kwargs):
        self.calls.append(kwargs)
        raise WorkerHandleRegistrationError(
            "worker 'w1': the child process was started but its pid could not "
            "be recorded (pid=None, missing handle='pid'); refusing to "
            "register an instance with no handle"
        )


class _FakeAgent:
    """Yields ONE ``tool_call`` event carrying a pid, then stops."""

    state = None

    def process_query(self, query):  # noqa: D102 - fake
        yield {
            "type": "tool_call",
            "tool_call_id": "call_refused",
            "name": "Bash",
            "pid": 4242,
        }


class _QuietLogger:
    """Stand-in for the module logger: records ``exception()`` and its type."""

    def __init__(self) -> None:
        self.exceptions = []

    def exception(self, *args, **kwargs) -> None:  # noqa: D102 - fake
        self.exceptions.append((args, sys.exc_info()[0]))

    def warning(self, *args, **kwargs) -> None:  # noqa: D102 - fake
        pass

    info = debug = warning

    def error(self, *args, **kwargs) -> None:  # noqa: D102 - fake
        pass


class _LoopShim:
    """Just enough of ``WorkerThread`` for ``_run_tool_loop``'s loop path.

    ``_run_tool_loop`` is driven as an UNBOUND function with this object as
    ``self``: the real ``WorkerThread.__init__`` builds agents, WLM and
    journals, none of which this invariant needs, so every side effect the
    loop touches before the ``tool_call`` branch is a no-op here.
    """

    def __init__(self, tracker) -> None:
        self.worker_name = "w1"
        self.owner_identity = "sess:w1"
        self.session_id = "sess"
        self.instance_id = 1
        self.instance_label = "1"
        self.current_task = None
        self.status = "running"
        self.error = None
        self.last_heartbeat = None
        self._agent = _FakeAgent()
        self._execution_tracker = tracker
        self._current_query_id = "q-1"
        self._tool_call_count = 0
        self._turn_cancel = threading.Event()
        self._stop_event = threading.Event()
        self._park_event = threading.Event()
        # Two SIGNALS, not one: _holding_park() reads BOTH (ITEM 3).
        self._pause_event = threading.Event()
        # Non-None: skips the presenter lazy-init block wholesale.
        self._state_bridge = object()
        self._event_processor = None
        self._worker_bus_adapter = None
        self._wlm = None
        self._wlm_soft_warning_received = True
        self._journal_adopted = False
        self._journal_parked = False
        self._journal_cancel_reason = None
        self._journal_replay_attempts = {}

    # -- the loop's LEVEL reader (ITEM 3: pause OR park) ---------------------
    def _holding_park(self) -> bool:
        return self._pause_event.is_set() or self._park_event.is_set()

    # -- side effects the loop performs around the branch: all no-ops -------
    def _publish_event(self, *args, **kwargs) -> None:
        pass

    def _publish_global_event(self, *args, **kwargs) -> None:
        pass

    def _poll_command(self) -> None:
        pass

    def _budget_check(self):
        return None

    def _write_status_file(self) -> None:
        pass

    def _heartbeat_tick(self) -> None:
        pass

    def _log_stream_diag(self, *args, **kwargs) -> None:
        pass

    def _journal_write(self, **kwargs) -> None:
        pass

    def _journal_clear(self) -> None:
        pass

    def _wlm_flag_enabled(self) -> bool:
        return False

    def get_current_context_tokens(self) -> int:
        return 0


def test_birth_refusal_is_not_downgraded_to_a_warning(monkeypatch):
    """A ``WorkerHandleRegistrationError`` from the birth path must ESCAPE.

    THE RULE: the ``tool_call`` branch's ``except Exception`` is a nuisance
    handler for a registration that could not be decorated; a REFUSAL means a
    live child nobody can name, so downgrading it to WARNING is precisely the
    swallow this change exists to kill.

    SEAM: ``_run_tool_loop`` wraps the whole event loop in ``except Exception``
    (it converts to ``{"error": "Worker execution failed: ..."}``), so the
    escape is asserted at that OUTER handler -- the narrowest seam that still
    fails if the ``except WorkerHandleRegistrationError`` clause is reverted:
    the recorded ``logger.exception`` carries ``WorkerHandleRegistrationError``
    as the live exception TYPE, and the converted result names the refusal.
    With the old blanket handler the loop swallows, the generator ends and this
    call returns ``""``, so both assertions fail.
    """
    import tools.workspace.worker_thread as worker_thread_module

    logs = []

    def _log(level, component, message) -> None:
        logs.append((level, str(message)))

    monkeypatch.setattr(worker_thread_module, "log", _log)
    quiet = _QuietLogger()
    monkeypatch.setattr(worker_thread_module, "logger", quiet)

    tracker = _RefusingRegisterTracker()
    shim = _LoopShim(tracker)

    result = worker_thread_module.WorkerThread._run_tool_loop(shim, "hello")

    # (a) the exception escaped the loop and reached the outer handler AS ITSELF
    assert quiet.exceptions, (
        "the refusal never reached the loop's outer handler -- it was swallowed "
        "by the tool_call branch (the exact downgrade this test pins)"
    )
    assert quiet.exceptions[0][1] is WorkerHandleRegistrationError, (
        f"the escaped exception was {quiet.exceptions[0][1]!r}, not the birth refusal"
    )
    payload = json.loads(result)
    assert payload["error"].startswith("Worker execution failed:"), payload
    assert "w1" in payload["error"], payload
    assert "refusing to register an instance with no handle" in payload["error"], payload

    # (b) an ERROR line names the worker, the tool and the reason
    error_lines = [message for level, message in logs if level == "ERROR"]
    assert error_lines, f"no ERROR line was emitted: {logs!r}"
    assert any(
        "w1" in message and "Bash" in message and "refusing to register" in message
        for message in error_lines
    ), error_lines
    assert not [
        message
        for level, message in logs
        if level == "WARNING" and "Execution registration failed" in message
    ], f"the refusal was downgraded to WARNING: {logs!r}"

    # The refusal is what the tracker was asked to record, once.
    assert len(tracker.calls) == 1, tracker.calls
    assert tracker.calls[0]["pid"] == 4242, tracker.calls

