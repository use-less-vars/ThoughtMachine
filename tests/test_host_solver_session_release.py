"""``release_session``: a solver never outlives the session that spawned it.

End-of-session teardown, the O3 lifetime rule: a solver holds no grant of its
own -- the attachment does -- so when the session is over the host child is
killed through its port handle (which kills the process group and writes the
POST audit row) and its job record is terminalised as ``stopped``.

``web_ui/backend/bridge.py`` is the ONE caller: this file also asserts that
wiring, because a release that is never called is the same as no release.
"""

from __future__ import annotations

import ast
import json
import pathlib
import threading
from types import SimpleNamespace

import pytest

import tools.host_resource_policy as host_resource_policy
import tools.host_solver_tool as solver_mod
from tools.host_solver_tool import (
    SOLVER_DEFINITION,
    SOLVER_WORKER_NAME,
    HostSolverTool,
    release_session,
)
from tools.resource_registry import definition_revision

BRIDGE_PATH = pathlib.Path(__file__).resolve().parent.parent / "web_ui" / "backend" / "bridge.py"


class _FakeRegistry:
    """In-memory stand-in for ``WorkerJobRegistry`` (the parts release uses)."""

    def __init__(self):
        self._cond = threading.Condition()
        self.records = {}
        self.terminalized = {}
        self.completed = {}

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
            record = self.records.setdefault(
                job_id, {"job_id": job_id, "session_id": session_id or ""}
            )
            record["status"] = "completed"
            record["result"] = envelope
            self.completed[job_id] = envelope
            return dict(record)

    def terminalize(
        self,
        job_id,
        status="paused",
        envelope=None,
        *,
        worker_name=None,
        session_id=None,
        instance_id=None,
        work_may_still_be_running=False,
    ):
        with self._cond:
            record = self.records.setdefault(
                job_id, {"job_id": job_id, "session_id": session_id or ""}
            )
            record["status"] = status
            record["result"] = envelope
            self.terminalized[job_id] = {
                "status": status,
                "envelope": envelope,
                "worker_name": worker_name,
                "session_id": session_id,
            }
            return dict(record)

    def job(self, job_id, *, session_id=None):
        with self._cond:
            record = self.records.get(job_id)
            return dict(record) if record is not None else None


class _Handle:
    """A port handle that records kills (optionally refusing to be killed)."""

    def __init__(self, *, fail_kill=False):
        self.killed = 0
        self.fail_kill = fail_kill

    def kill(self):
        self.killed += 1
        if self.fail_kill:
            raise OSError("kill refused")

    def wait(self, timeout=None):
        return SimpleNamespace(
            exit_code=0, stdout="", stderr="", duration_ms=1, timed_out=False, ok=True
        )


class _BlockingHandle(_Handle):
    """A handle whose ``wait()`` never returns -- a child that stays live.

    The tool's watcher thread blocks on it, so the register -> release path is
    exercised without the watcher publishing a completion underneath the test.
    """

    def __init__(self):
        super().__init__()
        self._never = threading.Event()

    def wait(self, timeout=None):
        self._never.wait()
        return super().wait(timeout)


@pytest.fixture
def jobs():
    """An empty ``_SOLVER_JOBS`` map, restored to empty afterwards."""
    with solver_mod._SOLVER_JOBS_LOCK:
        solver_mod._SOLVER_JOBS.clear()
    yield solver_mod._SOLVER_JOBS
    with solver_mod._SOLVER_JOBS_LOCK:
        solver_mod._SOLVER_JOBS.clear()


@pytest.fixture
def registry(monkeypatch):
    reg = _FakeRegistry()
    monkeypatch.setattr(solver_mod, "solver_job_registry", lambda: reg)
    return reg


def _plant(jobs, job_id, *, session_id="sess-1", workspace_id="ws-1", handle=None):
    entry = solver_mod._SolverJob(
        job_id=job_id,
        kind=SOLVER_DEFINITION.kind,
        name=SOLVER_DEFINITION.name,
        workspace_id=workspace_id,
        session_id=session_id,
        handle=handle if handle is not None else _Handle(),
    )
    with solver_mod._SOLVER_JOBS_LOCK:
        solver_mod._SOLVER_JOBS[job_id] = entry
    return entry


class TestReleaseSession:
    def test_kills_and_terminalises_only_that_sessions_jobs(self, jobs, registry):
        mine = _plant(jobs, "job-mine", session_id="sess-1")
        theirs = _plant(jobs, "job-theirs", session_id="sess-2")

        released = release_session("ws-1", "sess-1")

        assert released == 1
        assert mine.handle.killed == 1
        assert theirs.handle.killed == 0
        # The entry is evicted from the live map; the other session's stays.
        assert "job-mine" not in jobs
        assert "job-theirs" in jobs
        assert "job-theirs" not in registry.terminalized

    def test_the_record_is_terminalised_as_stopped_with_its_envelope(self, jobs, registry):
        _plant(jobs, "job-stop", session_id="sess-1")

        assert release_session("ws-1", "sess-1") == 1

        assert registry.job("job-stop")["status"] == "stopped"
        term = registry.terminalized["job-stop"]
        assert term["status"] == "stopped"
        assert term["worker_name"] == SOLVER_WORKER_NAME
        assert term["session_id"] == "sess-1"
        envelope = term["envelope"]
        assert envelope["success"] is False
        assert envelope["job_id"] == "job-stop"
        assert envelope["kind"] == SOLVER_DEFINITION.kind
        assert envelope["name"] == SOLVER_DEFINITION.name
        assert envelope["outcome"] == "stopped"
        assert envelope["message"] == "the solver was killed when its session was released"

    def test_every_job_of_the_session_is_released_and_a_second_call_is_a_noop(
        self, jobs, registry
    ):
        first = _plant(jobs, "job-1", session_id="sess-1")
        second = _plant(jobs, "job-2", session_id="sess-1")

        assert release_session("ws-1", "sess-1") == 2
        assert first.handle.killed == 1
        assert second.handle.killed == 1
        assert jobs == {}

        assert release_session("ws-1", "sess-1") == 0
        assert first.handle.killed == 1  # not killed twice

    def test_the_workspace_scope_is_honoured_when_one_is_given(self, jobs, registry):
        mine = _plant(jobs, "job-ws1", session_id="sess-1", workspace_id="ws-1")
        other = _plant(jobs, "job-ws2", session_id="sess-1", workspace_id="ws-2")

        assert release_session("ws-1", "sess-1") == 1
        assert mine.handle.killed == 1
        assert other.handle.killed == 0
        assert "job-ws2" in jobs
        assert "job-ws2" not in registry.terminalized

    def test_an_unknown_or_missing_session_is_a_noop(self, jobs, registry):
        survivor = _plant(jobs, "job-live", session_id="sess-1")

        assert release_session("ws-1", "sess-unknown") == 0
        assert release_session("ws-1", None) == 0
        assert release_session("ws-1", "") == 0
        assert survivor.handle.killed == 0
        assert "job-live" in jobs
        assert registry.terminalized == {}

    def test_a_failing_kill_still_terminalises_the_record(self, jobs, registry):
        entry = _plant(jobs, "job-stubborn", session_id="sess-1", handle=_Handle(fail_kill=True))

        assert release_session("ws-1", "sess-1") == 1
        assert entry.handle.killed == 1
        assert registry.job("job-stubborn")["status"] == "stopped"
        assert "job-stubborn" not in jobs


class TestToolRegisteredJobIsReleasable:
    def test_a_job_the_tool_started_is_released_by_its_own_session(
        self, jobs, registry, monkeypatch, tmp_path
    ):
        """The identity the tool registers is the identity release filters on."""
        handle = _BlockingHandle()
        monkeypatch.setattr(solver_mod, "host_run_async", lambda argv, **kwargs: handle)
        monkeypatch.setattr(host_resource_policy, "workspace_allows_host_resources", lambda ws: True)
        # The workspace imports the default solver, pinned to its revision.
        config_path = tmp_path / "vault" / "workspaces" / "ws-1" / "config.json"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(
            json.dumps(
                {
                    "allow_host_resources": True,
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
        monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(tmp_path / "vault"))
        tool = HostSolverTool(
            tool="host_solver",
            kind=SOLVER_DEFINITION.kind,
            solver_name=SOLVER_DEFINITION.name,
            arguments={"script": "print('solver-ok')"},
            effective_permissions={"host_bash": "allow"},
            session_id="sess-1",
            agent_config={"workspace_id": "ws-1", "log_dir": "/tmp/unused-host-solver-audit"},
        )
        payload = json.loads(tool.execute())
        assert payload["success"] is True
        job_id = payload["job_id"]
        assert job_id in jobs

        # Another session's release leaves it alone...
        assert release_session("ws-1", "sess-other") == 0
        assert handle.killed == 0
        assert job_id in jobs

        # ...this session's release kills it and terminalises the record.
        assert release_session("ws-1", "sess-1") == 1
        assert handle.killed == 1
        assert job_id not in jobs
        assert registry.job(job_id)["status"] == "stopped"


class TestBridgeWiring:
    def _close_session_block(self):
        source = BRIDGE_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source)
        node = None
        for sub in ast.walk(tree):
            if isinstance(sub, ast.FunctionDef) and sub.name == "close_session":
                node = sub
        assert node is not None, "web_ui/backend/bridge.py has no close_session"
        lines = source.splitlines()
        return "\n".join(lines[node.lineno - 1 : node.end_lineno])

    def test_close_session_releases_the_solver_jobs_of_that_session(self):
        block = self._close_session_block()
        assert "from tools.host_solver_tool import release_session as release_solver_session" in block
        assert 'release_solver_session(getattr(self, "_workspace_id", None), sid)' in block

    def test_the_release_sits_between_the_mcp_release_and_the_state_clear(self):
        block = self._close_session_block()
        mcp = block.index("from tools.mcp_manager import release_session")
        solver = block.index(
            "from tools.host_solver_tool import release_session as release_solver_session"
        )
        cleared = block.index("self._persisted_workers.clear()")
        assert mcp < solver < cleared

    def test_the_release_is_scoped_by_the_session_id_guard_and_is_fail_open(self):
        block = self._close_session_block()
        solver = block.index(
            "release_solver_session(getattr(self, \"_workspace_id\", None), sid)"
        )
        guard = block.rindex("if sid:", 0, solver)
        assert guard < solver
        # The release is wrapped so a solver teardown error cannot abort the
        # rest of the session close.
        tail = block[solver:]
        assert "except Exception:" in tail
        assert "Error releasing host solver jobs during session close" in tail
