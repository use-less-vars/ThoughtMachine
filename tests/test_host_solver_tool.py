"""``HostSolverTool``: the gate, the definition resolution and the envelope.

Every call is checked on BOTH layers in ``host_bash``'s order -- the workspace
operator policy first (fail-closed), then the effective ``host_bash`` grant,
which must be the outright ``allow`` tier (the host port refuses ``ask`` by
name).  The spawn and the job registry are stubbed: this file is about the
decision the tool makes BEFORE anything runs.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from types import SimpleNamespace

import pytest

import tools.host_resource_policy as host_resource_policy
import tools.host_solver_tool as solver_mod
from tools import SIMPLIFIED_TOOL_CLASSES, TOOL_CLASSES, signal_bus
from tools.host_solver_tool import (
    SOLVER_DEFINITION,
    SOLVER_WORKER_NAME,
    HostSolverTool,
    SolverArgument,
    SolverDefinition,
)
from tools.resource_registry import definition_revision


class _FakeRegistry:
    """In-memory stand-in for ``WorkerJobRegistry`` (only what the tool uses)."""

    def __init__(self):
        self._cond = threading.Condition()
        self.records = {}
        self.registered = {}
        self.completed = {}
        self.terminalized = {}
        self.waits = 0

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
            self.registered[job_id] = record
            self._cond.notify_all()
            return dict(record)

    def complete(self, job_id, envelope, *, worker_name=None, session_id=None, instance_id=None):
        with self._cond:
            record = self.records.setdefault(job_id, {"job_id": job_id, "session_id": session_id or ""})
            record["status"] = "completed"
            record["result"] = envelope
            self.completed[job_id] = {"envelope": envelope, "worker_name": worker_name,
                                      "session_id": session_id}
            self._cond.notify_all()
            return dict(record)

    def terminalize(self, job_id, status="paused", envelope=None, *, worker_name=None,
                    session_id=None, instance_id=None, work_may_still_be_running=False):
        with self._cond:
            record = self.records.setdefault(job_id, {"job_id": job_id, "session_id": session_id or ""})
            record["status"] = status
            record["result"] = envelope
            self.terminalized[job_id] = {"envelope": envelope, "worker_name": worker_name,
                                         "session_id": session_id}
            self._cond.notify_all()
            return dict(record)

    def job(self, job_id, *, session_id=None):
        with self._cond:
            record = self.records.get(job_id)
            return dict(record) if record is not None else None

    def wait_for_change(self, timeout):
        with self._cond:
            self.waits += 1
            return self._cond.wait(timeout)


class _FakeHandle:
    def __init__(self, result=None):
        self.result = result or SimpleNamespace(
            exit_code=0, stdout="", stderr="", duration_ms=1, timed_out=False, ok=True
        )
        self.killed = 0

    def wait(self, timeout=None):
        return self.result

    def poll(self):
        return self.result

    def kill(self):
        self.killed += 1


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Stub policy + registry + spawn; return (calls, registry, spawn)."""
    registry = _FakeRegistry()
    calls = []
    handles = []

    def fake_spawn(argv, **kwargs):
        calls.append({"argv": list(argv), "kwargs": kwargs})
        handle = _FakeHandle()
        handles.append(handle)
        return handle

    monkeypatch.setattr(solver_mod, "host_run_async", fake_spawn)
    monkeypatch.setattr(solver_mod, "solver_job_registry", lambda: registry)
    monkeypatch.setattr(host_resource_policy, "workspace_allows_host_resources", lambda ws_id: True)

    # The workspace config the scope ladder reads at every call: the default
    # solver is IMPORTED (a bare reference pinned to its current revision).
    config_path = tmp_path / "vault" / "workspaces" / "ws-1" / "config.json"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(
        json.dumps(
            {
                "allow_host_resources": True,
                "resources": [_import_ref(SOLVER_DEFINITION)],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(tmp_path / "vault"))
    return SimpleNamespace(
        calls=calls,
        registry=registry,
        handles=handles,
        tmp_path=tmp_path,
        config_path=config_path,
    )


def _import_ref(definition):
    """One workspace import reference, pinned to the definition's revision."""
    return {
        "kind": definition.kind,
        "name": definition.name,
        "revision": definition_revision(definition),
    }


def _import_definition(env, definition):
    """Add one import reference for *definition* to the workspace config."""
    config = json.loads(env.config_path.read_text(encoding="utf-8"))
    config["resources"].append(_import_ref(definition))
    env.config_path.write_text(json.dumps(config), encoding="utf-8")


def _tool(**overrides):
    params = dict(
        tool="host_solver",
        kind=SOLVER_DEFINITION.kind,
        solver_name=SOLVER_DEFINITION.name,
        arguments={"script": "print('solver-ok')"},
        effective_permissions={"host_bash": "allow"},
        session_id="sess-1",
        agent_config={"workspace_id": "ws-1", "log_dir": "/tmp/unused-host-solver-audit"},
    )
    params.update(overrides)
    return HostSolverTool(**params)


def _payload(tool):
    return json.loads(tool.execute())


class TestRegistration:
    def test_tool_is_registered_under_both_toolsets(self):
        assert HostSolverTool.name == "host_solver"
        assert HostSolverTool in TOOL_CLASSES
        assert HostSolverTool in SIMPLIFIED_TOOL_CLASSES

    def test_outer_gate_requires_the_allow_tier_of_the_host_bash_grain(self):
        assert HostSolverTool.required_categories == ["host_bash:allow"]


class TestGate:
    @pytest.mark.parametrize("grain", ["banned", "ask"])
    def test_grain_below_allow_is_denied(self, env, grain):
        payload = _payload(_tool(effective_permissions={"host_bash": grain}))
        assert payload["success"] is False
        assert payload["outcome"] == "denied"
        assert payload["permission_level"] == grain
        assert "not allowed (requires allow)" in payload["error"]
        assert env.calls == []

    def test_absent_grain_resolves_to_banned(self, env):
        payload = _payload(_tool(effective_permissions={}))
        assert payload["success"] is False
        assert payload["permission_level"] == "banned"
        assert env.calls == []

    def test_session_permissions_mirror_is_never_consulted(self, env):
        payload = _payload(
            _tool(effective_permissions={}, session_permissions={"host_bash": "allow"})
        )
        assert payload["success"] is False
        assert env.calls == []

    def test_workspace_policy_denial_precedes_the_grain_flow(self, env, monkeypatch):
        monkeypatch.setattr(
            host_resource_policy, "workspace_allows_host_resources", lambda ws_id: False
        )
        payload = _payload(_tool(effective_permissions={"host_bash": "banned"}))
        assert payload["success"] is False
        assert payload["error"] == (
            "Host execution is disabled for this workspace (allow_host_resources=false)"
        )
        assert env.calls == []

    def test_unreadable_policy_fails_closed(self, env, monkeypatch):
        def _boom(ws_id):
            raise OSError("vault unreadable")

        monkeypatch.setattr(host_resource_policy, "workspace_allows_host_resources", _boom)
        payload = _payload(_tool())
        assert payload["success"] is False
        assert "allow_host_resources=false" in payload["error"]
        assert env.calls == []


class TestDefinitionResolution:
    def test_unknown_solver_is_refused(self, env):
        payload = _payload(_tool(solver_name="no-such-solver"))
        assert payload["success"] is False
        assert payload["outcome"] == "error"
        assert "unknown solver 'solver/no-such-solver'" in payload["error"]
        assert env.calls == []

    def test_definition_declaring_another_placement_is_refused(self, env, monkeypatch):
        definition = SolverDefinition(
            kind="solver", name="docker-solver", executable=("/bin/echo",), placement="containerized"
        )
        monkeypatch.setitem(solver_mod.SOLVER_DEFINITIONS, (definition.kind, definition.name), definition)
        _import_definition(env, definition)
        payload = _payload(_tool(solver_name="docker-solver"))
        assert payload["success"] is False
        assert "containerized" in payload["error"]
        assert env.calls == []

    def test_definition_declaring_another_grain_is_refused(self, env, monkeypatch):
        definition = SolverDefinition(
            kind="solver", name="net-solver", executable=("/bin/echo",), grain="network"
        )
        monkeypatch.setitem(solver_mod.SOLVER_DEFINITIONS, (definition.kind, definition.name), definition)
        _import_definition(env, definition)
        payload = _payload(_tool(solver_name="net-solver"))
        assert payload["success"] is False
        assert "network" in payload["error"]
        assert env.calls == []

    def test_bad_arguments_are_refused_before_any_spawn(self, env):
        payload = _payload(_tool(arguments={"script": "print(1)", "extra": "nope"}))
        assert payload["success"] is False
        assert payload["outcome"] == "error"
        assert "extra" in payload["error"]
        assert env.calls == []

    def test_model_supplied_executable_argument_is_refused_before_any_spawn(self, env):
        payload = _payload(_tool(arguments={"script": "print(1)", "executable": "/bin/sh"}))
        assert payload["success"] is False
        assert payload["outcome"] == "error"
        assert "executable" in payload["error"]
        assert env.calls == []


class TestStart:
    def test_happy_path_returns_a_job_id_envelope(self, env):
        payload = _payload(_tool())
        assert payload["success"] is True
        assert payload["outcome"] == "started"
        assert payload["job_id"]
        assert payload["placement"] == "host-trusted"
        assert payload["grain"] == "host_bash"
        assert payload["permission_level"] == "allow"
        assert payload["kind"] == "solver"
        assert payload["name"] == SOLVER_DEFINITION.name
        assert payload["handle_verbs"] == ["poll", "wait", "kill"]
        assert payload["argv"][0] == sys.executable
        assert payload["argv"][1:] == ["-c", "print('solver-ok')"]

    def test_spawn_goes_through_the_port_with_no_shell_and_the_controllers_events(self, env):
        payload = _payload(_tool())
        assert len(env.calls) == 1
        spawn = env.calls[0]
        assert spawn["argv"] == payload["argv"]
        kwargs = spawn["kwargs"]
        assert kwargs["shell"] is False
        assert kwargs["grain"] == "host_bash"
        assert kwargs["workspace_id"] == "ws-1"
        assert kwargs["session_id"] == "sess-1"
        assert kwargs["timeout"] == SOLVER_DEFINITION.timeout
        assert kwargs["effective_permissions"] == {"host_bash": "allow"}
        # The pause/stop hooks ARE passed: they are the controller's own
        # thread-bound events, and nothing is bound on this thread.  The solver
        # owns no pause machine of its own.
        from tools.cancellation import active_pause_event, active_stop_event

        assert kwargs["pause_event"] is active_pause_event() is None
        assert kwargs["stop_event"] is active_stop_event() is None
        assert "credential_inject" not in kwargs

    def test_job_is_registered_and_completed_by_the_watcher(self, env):
        payload = _payload(_tool())
        job_id = payload["job_id"]
        assert env.registry.registered[job_id]["worker_name"] == SOLVER_WORKER_NAME
        assert env.registry.registered[job_id]["session_id"] == "sess-1"
        deadline = time.monotonic() + 5.0
        while job_id not in env.registry.completed and time.monotonic() < deadline:
            time.sleep(0.01)
        assert job_id in env.registry.completed
        envelope = env.registry.completed[job_id]["envelope"]
        assert envelope["success"] is True
        assert envelope["outcome"] == "completed"
        assert envelope["job_id"] == job_id
        assert env.registry.completed[job_id]["worker_name"] == SOLVER_WORKER_NAME
        assert env.registry.completed[job_id]["session_id"] == "sess-1"
        assert job_id not in solver_mod._SOLVER_JOBS

    def test_port_refusal_is_reported_as_a_denial(self, env, monkeypatch):
        def _refuse(argv, **kwargs):
            raise PermissionError("grain host_bash is not authorized for this call")

        monkeypatch.setattr(solver_mod, "host_run_async", _refuse)
        payload = _payload(_tool())
        assert payload["success"] is False
        assert payload["outcome"] == "denied"
        assert "host port refused execution" in payload["error"]
        assert env.registry.registered == {}

    def test_unexpected_spawn_error_is_an_error_envelope(self, env, monkeypatch):
        def _boom(argv, **kwargs):
            raise RuntimeError("spawn exploded")

        monkeypatch.setattr(solver_mod, "host_run_async", _boom)
        payload = _payload(_tool())
        assert payload["success"] is False
        assert payload["outcome"] == "error"
        assert "spawn exploded" in payload["error"]


class TestWakeChannel:
    """A definition's declared wake channel: additive to ``job:<id>:done`` and
    scope-checked BEFORE any spawn."""

    @pytest.fixture(autouse=True)
    def _clean_bus(self):
        signal_bus.reset_for_tests()
        yield
        signal_bus.reset_for_tests()

    def _declare(self, env, monkeypatch, name, wake_channel):
        definition = SolverDefinition(
            kind="solver",
            name=name,
            executable=("/bin/echo",),
            argument_schema=(
                SolverArgument(name="script", flag="-c", pattern=r"[\s\S]{1,4096}", required=True),
            ),
            wake_channel=wake_channel,
        )
        monkeypatch.setitem(
            solver_mod.SOLVER_DEFINITIONS, (definition.kind, definition.name), definition
        )
        _import_definition(env, definition)
        return definition

    def test_declared_wake_channel_is_echoed_in_the_envelope(self, env, monkeypatch):
        declared = "session:sess-1:solver-done"
        self._declare(env, monkeypatch, "wake-solver", declared)
        payload = _payload(_tool(solver_name="wake-solver"))
        assert payload["success"] is True
        assert payload["wake_channel"] == declared

    def test_watcher_publishes_on_the_job_wake_and_the_declared_channel(self, env, monkeypatch):
        declared = "session:sess-1:solver-done"
        self._declare(env, monkeypatch, "wake-solver", declared)
        payload = _payload(_tool(solver_name="wake-solver"))
        job_id = payload["job_id"]
        job_channel = f"job:{job_id}:done"
        deadline = time.monotonic() + 5.0
        while job_id not in env.registry.completed and time.monotonic() < deadline:
            time.sleep(0.01)
        assert job_id in env.registry.completed
        while (
            signal_bus.cursor(job_channel) < 1 or signal_bus.cursor(declared) < 1
        ) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert signal_bus.cursor(job_channel) >= 1
        assert signal_bus.cursor(declared) >= 1

    def test_default_definition_reports_the_job_wake(self, env):
        payload = _payload(_tool())
        assert payload["success"] is True
        assert payload["wake_channel"] == f"job:{payload['job_id']}:done"

    def test_controller_owned_wake_channel_is_refused_before_any_spawn(self, env, monkeypatch):
        self._declare(env, monkeypatch, "pause-wake-solver", "session:sess-1:pause")
        payload = _payload(_tool(solver_name="pause-wake-solver"))
        assert payload["success"] is False
        assert payload["outcome"] == "error"
        assert "controller-owned" in payload["error"]
        assert env.calls == []

    def test_job_wake_declared_as_wake_channel_is_refused(self, env, monkeypatch):
        self._declare(env, monkeypatch, "job-wake-solver", "job:abc:done")
        payload = _payload(_tool(solver_name="job-wake-solver"))
        assert payload["success"] is False
        assert payload["outcome"] == "error"
        assert "published by the job's watcher" in payload["error"]
        assert env.calls == []

    def test_out_of_scope_wake_channel_is_refused(self, env, monkeypatch):
        self._declare(env, monkeypatch, "scope-wake-solver", "news")
        payload = _payload(_tool(solver_name="scope-wake-solver"))
        assert payload["success"] is False
        assert payload["outcome"] == "error"
        assert "layer: channel scope" in payload["error"]
        assert env.calls == []

