"""``host_run_async`` carries the pause/stop hooks -- and one solver run still
spends exactly ONE PRE and ONE POST audit row.

The pause slice loop now lives in the PORT for BOTH doors, and the solver owns
no pause machine of its own: the events are the controller's, bound to the
calling thread (``active_pause_event()`` / ``active_stop_event()``) and handed
to ``host_run_async`` at spawn.  So:

* a set ``pause_event`` ABANDONS the wait and NEVER kills the child (the result
  reports ``paused=True`` / ``exit_code=None``; the solver record is
  terminalised ``paused`` and flags ``work_may_still_be_running``), and
* a set ``stop_event`` KILLS the process group (``stopped=True``, ONE POST row
  carrying ``"stopped": true``), and
* the async door's signature still ends at ``audit_dir`` -- ``pause_event`` /
  ``stop_event`` sit BEFORE it, defaulting to ``None`` (the historical
  uninterruptible wait, unchanged).

The end-to-end tests drive the DEFAULT python solver through the real host
port into a hermetic sandbox (tmp vault + tmp audit dir + stubbed session
registry), and assert the port's own audit trail is one PRE and one POST row
for that run -- never one per poll, and never a second row when a paused child
is later killed.
"""

from __future__ import annotations

import inspect
import json
import os
import pathlib
import signal
import sys
import threading
import time

import pytest

from session.session_registry import SessionRegistry
from thoughtmachine.host_port import host_run_async

import tools.host_solver_tool as solver_mod
from tools.cancellation import (
    active_pause_event,
    active_stop_event,
    bind_pause_event,
    bind_stop_event,
)
from tools.host_solver_tool import (
    SOLVER_DEFINITION,
    HostSolverTool,
    wait_for_solver_job,
)
from tools.resource_registry import definition_revision
from tools.workspace.job_registry import TERMINAL_STATUSES

AUDIT_FILENAME = "host_port_audit.jsonl"
WS_ID = "ws-solver-async"
SESSION_ID = "session-of-solver"
OTHER_WS_ID = "ws-other"
OTHER_SESSION_ID = "session-of-other"


class _StubRegistry:
    """Minimal stand-in for :class:`SessionRegistry` (only ``get`` is used)."""

    def __init__(self, entries):
        self._entries = entries

    def get(self, session_id):
        return self._entries.get(session_id)

    def get_all(self):
        return dict(self._entries)


class Sandbox:
    """Hermetic vault + workspace + session registry (as ``test_host_port_async``)."""

    def __init__(self, tmp_path, monkeypatch):
        self.tmp_path = pathlib.Path(tmp_path)
        self.vault = self.tmp_path / "vault"
        self.ws_root = self.tmp_path / "ws_root"
        self.audit_dir = self.tmp_path / "audit"
        self.workspace_id = WS_ID
        self.session_id = SESSION_ID

        self.ws_root.mkdir(parents=True, exist_ok=True)
        self.audit_dir.mkdir(parents=True, exist_ok=True)

        monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(self.vault))
        monkeypatch.delenv("HOST_PORT_AUDIT_DIR", raising=False)

        config_path = self.vault / "workspaces" / WS_ID / "config.json"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(
            json.dumps(
                {
                    "allow_host_resources": True,
                    "root": str(self.ws_root),
                    # The workspace imports the default solver, pinned to its revision.
                    "resources": [
                        {
                            "kind": SOLVER_DEFINITION.kind,
                            "name": SOLVER_DEFINITION.name,
                            "revision": definition_revision(SOLVER_DEFINITION),
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

        entries = {
            SESSION_ID: {"session_id": SESSION_ID, "workspace_id": WS_ID},
            OTHER_SESSION_ID: {
                "session_id": OTHER_SESSION_ID,
                "workspace_id": OTHER_WS_ID,
            },
        }
        monkeypatch.setattr(
            SessionRegistry,
            "get_default",
            classmethod(lambda cls: _StubRegistry(dict(entries))),
            raising=True,
        )

    @property
    def audit_path(self):
        return self.audit_dir / AUDIT_FILENAME

    def audit_lines(self):
        if not self.audit_path.exists():
            return []
        text = self.audit_path.read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    def kwargs(self, **overrides):
        base = {
            "workspace_id": self.workspace_id,
            "session_id": self.session_id,
            "grain": "host_bash",
            "effective_permissions": {"host_bash": "allow"},
            "audit_dir": self.audit_dir,
            "cwd": str(self.ws_root),
            "timeout": 10,
        }
        base.update(overrides)
        return base


class _JobRegistry:
    """In-memory ``WorkerJobRegistry``: the watcher's wake is a condition var."""

    def __init__(self):
        self._cond = threading.Condition()
        self.records = {}

    def register(self, job_id, worker_name, session_id=None, instance_id=None):
        with self._cond:
            record = {
                "job_id": job_id,
                "worker_name": worker_name,
                "session_id": session_id or "",
                "instance_id": instance_id,
                "status": "submitted",
                "result": None,
            }
            self.records[job_id] = record
            return dict(record)

    def complete(self, job_id, envelope, *, worker_name=None, session_id=None, instance_id=None):
        with self._cond:
            record = self.records.setdefault(job_id, {"job_id": job_id})
            if record.get("status") in {"completed", "stopped", "error", "timeout"}:
                return dict(record)
            record["status"] = "completed"
            record["result"] = envelope
            self._cond.notify_all()
            return dict(record)

    def terminalize(self, job_id, status="paused", envelope=None, **kwargs):
        with self._cond:
            record = self.records.setdefault(job_id, {"job_id": job_id})
            record["status"] = status
            record["result"] = envelope
            record["work_may_still_be_running"] = kwargs.get(
                "work_may_still_be_running", False
            )
            self._cond.notify_all()
            return dict(record)

    def job(self, job_id, *, session_id=None):
        with self._cond:
            record = self.records.get(job_id)
            return dict(record) if record is not None else None

    def wait_for_change(self, timeout):
        with self._cond:
            return self._cond.wait(timeout)


def _tool(sandbox, *, script="print('solver-ok')"):
    return HostSolverTool(
        tool="host_solver",
        kind=SOLVER_DEFINITION.kind,
        solver_name=SOLVER_DEFINITION.name,
        arguments={"script": script},
        effective_permissions={"host_bash": "allow"},
        session_id=sandbox.session_id,
        agent_config={
            "workspace_id": sandbox.workspace_id,
            "log_dir": str(sandbox.audit_dir),
        },
    )


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    return Sandbox(tmp_path, monkeypatch)


@pytest.fixture
def registry():
    return _JobRegistry()


# ---------------------------------------------------------------------------
# helpers: an event set after a delay, and "is this child actually alive"
# ---------------------------------------------------------------------------


def _timed_event(delay=0.3):
    """Return ``(event, timer)``: *event* is set after *delay* seconds."""
    event = threading.Event()
    timer = threading.Timer(delay, event.set)
    timer.start()
    return event, timer


def _read_pid(pid_file, timeout=2.0):
    """Wait for *pid_file* to hold a pid; return it (or ``None``)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pid_file.exists():
            text = pid_file.read_text(encoding="utf-8").strip()
            if text.isdigit():
                return int(text)
        time.sleep(0.05)
    return None


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # pragma: no cover - defensive
        return True
    return True


def _kill_group(pid):
    """Best-effort SIGKILL of a leftover child's process group."""
    for killer in (lambda: os.killpg(pid, signal.SIGKILL), lambda: os.kill(pid, signal.SIGKILL)):
        try:
            killer()
            return
        except (ProcessLookupError, PermissionError):
            continue


def _sleeper(pid_file):
    """argv of a child that writes its pid and then outlives the wait."""
    return [
        sys.executable,
        "-c",
        "import os, sys, time; open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(30)",
        str(pid_file),
    ]


class TestSignature:
    def test_the_async_door_carries_pause_event_and_stop_event(self):
        parameters = inspect.signature(host_run_async).parameters
        for name in ("pause_event", "stop_event"):
            assert name in parameters, f"the async door must offer {name}"
            assert parameters[name].default is None
            assert parameters[name].kind is inspect.Parameter.KEYWORD_ONLY

    def test_the_signature_ends_at_audit_dir(self):
        parameters = list(inspect.signature(host_run_async).parameters)
        assert parameters[-1] == "audit_dir"
        assert parameters[0] == "command"


class TestOnePreOnePost:
    def test_the_default_python_solver_runs_through_the_port(self, sandbox, registry, monkeypatch):
        monkeypatch.setattr(solver_mod, "solver_job_registry", lambda: registry)
        handles = []
        real_spawn = host_run_async

        def capture(*args, **kwargs):
            handle = real_spawn(*args, **kwargs)
            handles.append(handle)
            return handle

        monkeypatch.setattr(solver_mod, "host_run_async", capture)

        payload = json.loads(_tool(sandbox).execute())
        assert payload["success"] is True
        assert payload["outcome"] == "started"
        assert payload["grain"] == "host_bash"
        assert len(handles) == 1, "one solver call is exactly one host spawn"

        record = wait_for_solver_job(
            payload["job_id"], registry=registry, timeout=30, slice_seconds=0.02
        )
        envelope = record["result"]
        assert record["status"] == "completed"
        assert envelope["success"] is True
        assert envelope["outcome"] == "completed"
        assert envelope["exit_code"] == 0
        assert envelope["timed_out"] is False
        # The async door surfaces the child's live pipes, not a captured buffer.
        assert envelope["stdout"] == ""

        lines = sandbox.audit_lines()
        assert [row["event"] for row in lines] == ["pre", "post"]
        pre, post = lines
        assert pre["grain"] == "host_bash"
        assert pre["decision"] == "allow"
        assert pre["credential_inject"] is False
        assert pre["workspace_id"] == WS_ID
        assert pre["session_id"] == SESSION_ID
        assert post["exit_code"] == 0
        assert isinstance(post["duration_ms"], int) and post["duration_ms"] >= 0
        # No pause/stop was requested: the historical POST field set is
        # unchanged -- neither marker appears.
        assert "paused" not in post
        assert "stopped" not in post

        # A second poll() / wait() / kill() on the finished handle adds NO row.
        handle = handles[0]
        assert handle.poll() is not None
        handle.wait()
        handle.kill()
        assert len(sandbox.audit_lines()) == 2
        assert [row["event"] for row in sandbox.audit_lines()] == ["pre", "post"]

    def test_a_non_zero_solver_exit_is_reported_as_an_error_outcome(
        self, sandbox, registry, monkeypatch
    ):
        monkeypatch.setattr(solver_mod, "solver_job_registry", lambda: registry)
        payload = json.loads(_tool(sandbox, script="import sys; sys.exit(3)").execute())
        record = wait_for_solver_job(
            payload["job_id"], registry=registry, timeout=30, slice_seconds=0.02
        )
        envelope = record["result"]
        assert record["status"] == "completed"
        assert envelope["success"] is False
        assert envelope["outcome"] == "error"
        assert envelope["exit_code"] == 3
        assert [row["event"] for row in sandbox.audit_lines()] == ["pre", "post"]


class TestAbandonedHandle:
    def test_an_abandoned_run_writes_no_post_row(self, sandbox):
        """Nobody ever polls, waits or kills: the PRE row is the only row."""
        handle = host_run_async(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            **sandbox.kwargs(timeout=60),
        )
        try:
            time.sleep(0.25)
            assert handle.poll() is None, "the abandoned child is still running"
            lines = sandbox.audit_lines()
            assert [row["event"] for row in lines] == ["pre"]
            assert not [row for row in lines if row["event"] == "post"]
        finally:
            handle.kill()


# ---------------------------------------------------------------------------
# the pause / stop hooks on the async door
# ---------------------------------------------------------------------------


class TestPauseAndStopOnTheAsyncDoor:
    def test_a_pause_abandons_the_wait_and_leaves_the_child_alive(self, sandbox):
        pid_file = sandbox.tmp_path / "pause-pid"
        event, timer = _timed_event(0.3)
        handle = host_run_async(
            _sleeper(pid_file), **sandbox.kwargs(timeout=20, pause_event=event)
        )
        try:
            result = handle.wait()
        finally:
            timer.cancel()
        try:
            assert result.paused is True
            assert result.stopped is False
            assert result.timed_out is False
            assert result.ok is False
            assert result.exit_code is None

            pid = _read_pid(pid_file)
            assert pid is not None, "the child never wrote its pid"
            assert _alive(pid), "a pause must never kill the child"

            lines = sandbox.audit_lines()
            assert [row["event"] for row in lines] == ["pre", "post"]
            post = lines[1]
            assert post["paused"] is True
            assert post["exit_code"] is None
            assert "stopped" not in post
        finally:
            handle.kill()

    def test_a_stop_kills_the_child_and_returns_the_stop_receipt(self, sandbox):
        pid_file = sandbox.tmp_path / "stop-pid"
        event, timer = _timed_event(0.3)
        handle = host_run_async(
            _sleeper(pid_file), **sandbox.kwargs(timeout=20, stop_event=event)
        )
        try:
            result = handle.wait()
        finally:
            timer.cancel()

        assert result.stopped is True
        assert result.paused is False
        assert result.timed_out is False
        assert result.ok is False
        assert result.exit_code is not None

        pid = _read_pid(pid_file)
        assert pid is not None, "the child never wrote its pid"
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and _alive(pid):
            time.sleep(0.05)
        if _alive(pid):  # pragma: no cover - failure path cleanup
            _kill_group(pid)
        assert not _alive(pid), "a stop must terminate the process group"

        lines = sandbox.audit_lines()
        assert [row["event"] for row in lines] == ["pre", "post"]
        post = lines[1]
        assert post["stopped"] is True
        assert "paused" not in post

    def test_stop_wins_when_both_events_are_set(self, sandbox):
        pid_file = sandbox.tmp_path / "both-pid"
        pause = threading.Event()
        stop = threading.Event()

        def _both():
            pause.set()
            stop.set()

        timer = threading.Timer(0.3, _both)
        timer.start()
        handle = host_run_async(
            _sleeper(pid_file),
            **sandbox.kwargs(timeout=20, pause_event=pause, stop_event=stop),
        )
        try:
            result = handle.wait()
        finally:
            timer.cancel()

        assert result.stopped is True
        assert result.paused is False
        lines = sandbox.audit_lines()
        assert [row["event"] for row in lines] == ["pre", "post"]
        post = lines[1]
        assert post["stopped"] is True
        assert "paused" not in post

    def test_kill_after_a_pause_reaps_the_child_and_adds_no_second_post_row(self, sandbox):
        pid_file = sandbox.tmp_path / "kill-pid"
        event, timer = _timed_event(0.3)
        handle = host_run_async(
            _sleeper(pid_file), **sandbox.kwargs(timeout=20, pause_event=event)
        )
        try:
            result = handle.wait()
        finally:
            timer.cancel()
        assert result.paused is True

        pid = _read_pid(pid_file)
        assert pid is not None, "the child never wrote its pid"
        assert _alive(pid), "a pause must never kill the child"

        handle.kill()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and _alive(pid):
            time.sleep(0.05)
        if _alive(pid):  # pragma: no cover - failure path cleanup
            _kill_group(pid)
        assert not _alive(pid), "kill() on a paused handle must reap the child"

        lines = sandbox.audit_lines()
        assert [row["event"] for row in lines] == ["pre", "post"]
        assert lines[1]["paused"] is True


# ---------------------------------------------------------------------------
# the solver path: the controller's thread-bound events are what is handed over
# ---------------------------------------------------------------------------


class TestTheSolverThreadsTheControllersEvents:
    def test_the_solver_spawn_passes_the_threads_events_and_invents_nothing(
        self, sandbox, monkeypatch
    ):
        seen = {}

        class _Exploding:
            def __init__(self, *args, **kwargs):
                seen.update(kwargs)
                raise RuntimeError("stop")

        monkeypatch.setattr(solver_mod, "host_run_async", _Exploding)
        payload = json.loads(_tool(sandbox).execute())
        assert payload["success"] is False
        # No event is bound on this thread: the accessors answer None and the
        # solver invents no pause of its own.
        assert seen["pause_event"] is active_pause_event() is None
        assert seen["stop_event"] is active_stop_event() is None
        assert seen["shell"] is False
        assert seen["grain"] == "host_bash"

    def test_a_bound_event_is_handed_to_the_port_by_identity(self, sandbox, monkeypatch):
        pause = threading.Event()
        stop = threading.Event()
        bind_pause_event(pause)
        bind_stop_event(stop)
        seen = {}

        class _Exploding:
            def __init__(self, *args, **kwargs):
                seen.update(kwargs)
                raise RuntimeError("stop")

        monkeypatch.setattr(solver_mod, "host_run_async", _Exploding)
        try:
            json.loads(_tool(sandbox).execute())
        finally:
            bind_pause_event(None)
            bind_stop_event(None)
        assert seen["pause_event"] is pause
        assert seen["stop_event"] is stop


class TestPausedAndStoppedSolverRecords:
    """The watcher's terminal record for a paused / stopped solver run."""

    def _capture_spawns(self, sandbox, monkeypatch, registry):
        handles = []
        real_spawn = host_run_async

        def capture(*args, **kwargs):
            handle = real_spawn(*args, **kwargs)
            handles.append(handle)
            return handle

        monkeypatch.setattr(solver_mod, "host_run_async", capture)
        monkeypatch.setattr(solver_mod, "solver_job_registry", lambda: registry)
        return handles

    def _wait_until_terminal(self, job_id, registry, timeout=15.0):
        """Poll the waiter until the watcher has published a terminal record."""
        deadline = time.monotonic() + timeout
        record = None
        while time.monotonic() < deadline:
            record = wait_for_solver_job(
                job_id, registry=registry, timeout=1.0, slice_seconds=0.05
            )
            if record is not None and record.get("status") in TERMINAL_STATUSES:
                return record
            time.sleep(0.05)
        return record

    def test_a_paused_solver_record_is_paused_and_may_still_be_running(
        self, sandbox, registry, monkeypatch
    ):
        pause = threading.Event()
        bind_pause_event(pause)
        handles = self._capture_spawns(sandbox, monkeypatch, registry)
        try:
            payload = json.loads(
                _tool(sandbox, script="import time; time.sleep(30)").execute()
            )
            assert payload["success"] is True
            assert len(handles) == 1, "one solver call is exactly one host spawn"
            pause.set()
            record = self._wait_until_terminal(payload["job_id"], registry)
        finally:
            bind_pause_event(None)
            for handle in handles:
                handle.kill()

        assert record["status"] == "paused"
        assert record["work_may_still_be_running"] is True
        envelope = record["result"]
        assert envelope["success"] is False
        assert envelope["outcome"] == "paused"
        assert envelope["exit_code"] is None
        assert envelope["timed_out"] is False

        lines = sandbox.audit_lines()
        assert [row["event"] for row in lines] == ["pre", "post"]
        assert lines[1]["paused"] is True
        assert "stopped" not in lines[1]

    def test_a_stopped_solver_record_reports_the_stopped_outcome(
        self, sandbox, registry, monkeypatch
    ):
        """A stopped run is terminalised ``stopped``: the stop KILLED and reaped
        the child's process group, so nothing of that run is still running."""
        stop = threading.Event()
        bind_stop_event(stop)
        handles = self._capture_spawns(sandbox, monkeypatch, registry)
        try:
            payload = json.loads(
                _tool(sandbox, script="import time; time.sleep(30)").execute()
            )
            assert payload["success"] is True
            stop.set()
            record = self._wait_until_terminal(payload["job_id"], registry)
        finally:
            bind_stop_event(None)
            for handle in handles:
                handle.kill()

        assert record["status"] == "stopped"
        assert record["work_may_still_be_running"] is False
        envelope = record["result"]
        assert envelope["success"] is False
        assert envelope["outcome"] == "stopped"
        assert envelope["timed_out"] is False

        lines = sandbox.audit_lines()
        assert [row["event"] for row in lines] == ["pre", "post"]
        assert lines[1]["stopped"] is True
        assert "paused" not in lines[1]
