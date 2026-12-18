"""``host_run_async`` carries NO pause/stop hook -- and one solver run spends
exactly ONE PRE and ONE POST audit row.

Q1 pin: slice 1 ships the solver without pause.  The pause slice loop and the
stop kill belong to the SYNCHRONOUS ``host_run`` only; the async door's
signature ends at ``audit_dir``, so there is no ``pause_event``/``stop_event``
for a solver to be interrupted by (a pause request cannot abandon the wait).

The end-to-end test drives the DEFAULT python solver through the real host
port into a hermetic sandbox (tmp vault + tmp audit dir + stubbed session
registry), and asserts the port's own audit trail is one PRE and one POST row
for that run -- never one per poll.
"""

from __future__ import annotations

import inspect
import json
import pathlib
import sys
import threading
import time

import pytest

from session.session_registry import SessionRegistry
from thoughtmachine.host_port import host_run_async

import tools.host_solver_tool as solver_mod
from tools.host_solver_tool import (
    SOLVER_DEFINITION,
    HostSolverTool,
    wait_for_solver_job,
)
from tools.resource_registry import definition_revision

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


class TestSignature:
    def test_the_async_door_has_no_pause_event_and_no_stop_event(self):
        parameters = inspect.signature(host_run_async).parameters
        assert "pause_event" not in parameters
        assert "stop_event" not in parameters

    def test_the_signature_ends_at_audit_dir(self):
        parameters = list(inspect.signature(host_run_async).parameters)
        assert parameters[-1] == "audit_dir"
        assert parameters[0] == "command"

    def test_pause_event_is_not_accepted_at_all(self, sandbox):
        with pytest.raises(TypeError):
            host_run_async(
                [sys.executable, "-c", "print('x')"],
                pause_event=threading.Event(),
                **sandbox.kwargs(),
            )
        assert sandbox.audit_lines() == [], "a TypeError must not reach the audit trail"

    def test_stop_event_is_not_accepted_at_all(self, sandbox):
        with pytest.raises(TypeError):
            host_run_async(
                [sys.executable, "-c", "print('x')"],
                stop_event=threading.Event(),
                **sandbox.kwargs(),
            )
        assert sandbox.audit_lines() == []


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


class TestNoPauseInTheSolverPath:
    def test_the_solver_spawn_never_requests_a_pause_or_stop_hook(self, sandbox, monkeypatch):
        seen = {}

        class _Exploding:
            def __init__(self, *args, **kwargs):
                seen.update(kwargs)
                raise RuntimeError("stop")

        monkeypatch.setattr(solver_mod, "host_run_async", _Exploding)
        payload = json.loads(_tool(sandbox).execute())
        assert payload["success"] is False
        assert "pause_event" not in seen
        assert "stop_event" not in seen
        assert seen["shell"] is False
        assert seen["grain"] == "host_bash"
