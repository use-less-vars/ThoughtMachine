"""``HostSolverTool`` reads the ``host_bash`` grant through the ONE reader.

R0 regression: the gate compared the RAW value in ``effective_permissions``
against the string ``"allow"``.  The canonical profile stores an ENTRY MAP
(``{"use": "allow"}``), which is never equal to ``"allow"`` -- so an operator's
outright allow was refused outright.  A truthiness test on the raw value would
be worse still: ``{"use": "deny"}`` is a NON-EMPTY, therefore truthy, mapping.

The grant is therefore read by
:func:`security.resource_catalog.normalize_session_grant` (the single
session-grant reader), and only the resolved ``use`` policy gates.  A refusal
reports a readable LEVEL LABEL, never a raw mapping.

The spawn, the job registry and the workspace policy are stubbed: this file is
about the decision the tool makes BEFORE anything runs.
"""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest

import tools.host_resource_policy as host_resource_policy
import tools.host_solver_tool as solver_mod
from tools.host_solver_tool import SOLVER_DEFINITION, HostSolverTool
from tools.resource_registry import definition_revision


class _FakeRegistry:
    """In-memory stand-in for ``WorkerJobRegistry`` (only what the tool uses)."""

    def __init__(self):
        self._cond = threading.Condition()
        self.records = {}
        self.registered = {}
        self.completed = {}
        self.terminalized = {}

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
            record = self.records.setdefault(
                job_id, {"job_id": job_id, "session_id": session_id or ""}
            )
            record["status"] = "completed"
            record["result"] = envelope
            self.completed[job_id] = {"envelope": envelope, "worker_name": worker_name,
                                      "session_id": session_id}
            self._cond.notify_all()
            return dict(record)

    def terminalize(self, job_id, status="paused", envelope=None, *, worker_name=None,
                    session_id=None, instance_id=None, work_may_still_be_running=False):
        with self._cond:
            record = self.records.setdefault(
                job_id, {"job_id": job_id, "session_id": session_id or ""}
            )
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


def _import_ref(definition):
    """One workspace import reference, pinned to the definition's revision."""
    return {
        "kind": definition.kind,
        "name": definition.name,
        "revision": definition_revision(definition),
    }


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Stub policy + registry + spawn; return the call recorder."""
    registry = _FakeRegistry()
    calls = []

    def fake_spawn(argv, **kwargs):
        calls.append({"argv": list(argv), "kwargs": kwargs})
        return _FakeHandle()

    monkeypatch.setattr(solver_mod, "host_run_async", fake_spawn)
    monkeypatch.setattr(solver_mod, "solver_job_registry", lambda: registry)
    monkeypatch.setattr(host_resource_policy, "workspace_allows_host_resources", lambda ws_id: True)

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
    return SimpleNamespace(calls=calls, registry=registry, config_path=config_path)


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


class TestEntryMapGrant:
    """The CANONICAL shape: the effective grant is an ENTRY MAP."""

    def test_entry_map_allow_is_permitted(self, env):
        payload = _payload(_tool(effective_permissions={"host_bash": {"use": "allow"}}))
        assert payload["success"] is True
        assert payload["outcome"] == "started"
        assert payload["permission_level"] == "allow"
        assert len(env.calls) == 1

    def test_entry_map_deny_is_refused_and_never_truthy(self, env):
        """A non-empty entry map is TRUTHY -- it must still be refused."""
        payload = _payload(_tool(effective_permissions={"host_bash": {"use": "deny"}}))
        assert payload["success"] is False
        assert payload["outcome"] == "denied"
        assert payload["permission_level"] == "deny"
        assert "not allowed (requires allow)" in payload["error"]
        assert env.calls == []

    def test_entry_map_ask_is_refused(self, env):
        payload = _payload(_tool(effective_permissions={"host_bash": {"use": "ask"}}))
        assert payload["success"] is False
        assert payload["outcome"] == "denied"
        assert payload["permission_level"] == "ask"
        assert env.calls == []

    def test_entry_map_without_the_use_entry_is_refused(self, env):
        """An absent entry is a deny: nothing is implied by an empty mapping."""
        payload = _payload(_tool(effective_permissions={"host_bash": {}}))
        assert payload["success"] is False
        assert payload["outcome"] == "denied"
        assert env.calls == []

    def test_entry_map_naming_only_an_unknown_entry_is_refused(self, env):
        payload = _payload(_tool(effective_permissions={"host_bash": {"read": "allow"}}))
        assert payload["success"] is False
        assert payload["outcome"] == "denied"
        assert env.calls == []

    def test_refusal_message_never_renders_the_raw_mapping(self, env):
        payload = _payload(_tool(effective_permissions={"host_bash": {"use": "deny"}}))
        assert "{" not in payload["error"]
        assert "'deny'" in payload["error"]

    def test_unreadable_grant_fails_closed(self, env):
        payload = _payload(_tool(effective_permissions={"host_bash": 123}))
        assert payload["success"] is False
        assert payload["outcome"] == "denied"
        assert env.calls == []


class TestLegacyScalarGrant:
    """An OLDER stored profile still holds the level token: it must keep working."""

    def test_legacy_allow_still_starts(self, env):
        payload = _payload(_tool(effective_permissions={"host_bash": "allow"}))
        assert payload["success"] is True
        assert payload["permission_level"] == "allow"
        assert len(env.calls) == 1

    @pytest.mark.parametrize("grain", ["banned", "ask"])
    def test_legacy_below_allow_is_refused_with_the_token_echoed(self, env, grain):
        payload = _payload(_tool(effective_permissions={"host_bash": grain}))
        assert payload["success"] is False
        assert payload["permission_level"] == grain
        assert env.calls == []

    def test_absent_grant_reports_banned(self, env):
        payload = _payload(_tool(effective_permissions={}))
        assert payload["success"] is False
        assert payload["permission_level"] == "banned"
        assert env.calls == []
