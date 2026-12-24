"""The resource scope ladder: global definition -> workspace import -> session slice.

A workspace reaches a declared resource only by IMPORTING it: a bare reference
in ``workspaces/<id>/config.json`` under ``resources``, pinned to the
definition's revision.  Every layer is read at the moment of use, so each test
below is about ONE layer refusing (or admitting) a call, and about the refusal
naming the layer that refused.

The spawn seam (``host_run_async``) and the job registry are stubbed exactly as
``tests/test_host_solver_tool.py`` does: nothing here starts a child.
"""

from __future__ import annotations

import json
import sys
import threading
from types import SimpleNamespace

import pytest

import tools.host_resource_policy as host_resource_policy
import tools.host_solver_tool as solver_mod
from tools.host_solver_tool import SOLVER_DEFINITION, HostSolverTool, SolverDefinition
from tools.resource_registry import (
    LAYER_GLOBAL_DEFINITION,
    LAYER_WORKSPACE_IMPORT,
    LAYER_WORKSPACE_IMPORT_REVISION,
    ResourceRefusal,
    ResolvedResource,
    definition_revision,
    resolve_resource,
    workspace_resource_imports,
)

WS_ID = "ws-ladder"


class _FakeRegistry:
    """In-memory stand-in for ``WorkerJobRegistry`` (only what the tool uses)."""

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


class _FakeHandle:
    def __init__(self):
        self.result = SimpleNamespace(
            exit_code=0, stdout="", stderr="", duration_ms=1, timed_out=False, ok=True
        )

    def wait(self, timeout=None):
        return self.result

    def poll(self):
        return self.result

    def kill(self):
        return None


def _import_ref(definition):
    """One workspace import reference, pinned to the definition's revision."""
    return {
        "kind": definition.kind,
        "name": definition.name,
        "revision": definition_revision(definition),
    }


class _Workspace:
    """Hermetic vault + workspace config, re-writable between calls."""

    def __init__(self, tmp_path, monkeypatch, resources):
        self.vault = tmp_path / "vault"
        self.config_path = self.vault / "workspaces" / WS_ID / "config.json"
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(self.vault))
        self.write(resources)

    def write(self, resources):
        self.config_path.write_text(
            json.dumps({"allow_host_resources": True, "resources": resources}),
            encoding="utf-8",
        )


@pytest.fixture
def ladder(tmp_path, monkeypatch):
    """Import the default solver, stub the spawn + registry; return the env."""
    registry = _FakeRegistry()
    calls = []

    def fake_spawn(argv, **kwargs):
        calls.append({"argv": list(argv), "kwargs": kwargs})
        return _FakeHandle()

    monkeypatch.setattr(solver_mod, "host_run_async", fake_spawn)
    monkeypatch.setattr(solver_mod, "solver_job_registry", lambda: registry)
    monkeypatch.setattr(host_resource_policy, "workspace_allows_host_resources", lambda ws_id: True)
    workspace = _Workspace(tmp_path, monkeypatch, [_import_ref(SOLVER_DEFINITION)])
    return SimpleNamespace(calls=calls, registry=registry, workspace=workspace)


def _tool(**overrides):
    params = dict(
        tool="host_solver",
        kind=SOLVER_DEFINITION.kind,
        solver_name=SOLVER_DEFINITION.name,
        arguments={"script": "print('solver-ok')"},
        effective_permissions={"host_bash": "allow"},
        session_id="sess-1",
        agent_config={"workspace_id": WS_ID, "log_dir": "/tmp/unused-host-solver-audit"},
    )
    params.update(overrides)
    return HostSolverTool(**params)


def _payload(tool):
    return json.loads(tool.execute())


class TestWorkspaceImportLayerRefuses:
    def test_a_resource_the_workspace_does_not_import_is_refused_before_any_spawn(self, ladder):
        ladder.workspace.write([])
        payload = _payload(_tool())
        assert payload["success"] is False
        assert payload["outcome"] == "error"
        assert LAYER_WORKSPACE_IMPORT in payload["error"]
        assert ladder.calls == [], "the refusal landed before any spawn"

    def test_an_unimported_resource_is_refused_with_a_named_layer_refusal(self, ladder):
        ladder.workspace.write([])
        result = resolve_resource(WS_ID, SOLVER_DEFINITION.kind, SOLVER_DEFINITION.name)
        assert isinstance(result, ResourceRefusal)
        assert result.layer == LAYER_WORKSPACE_IMPORT


class TestGlobalDefinitionLayerRefuses:
    def test_an_unknown_global_definition_is_refused_with_the_global_definition_layer(self, ladder):
        payload = _payload(_tool(solver_name="no-such-solver"))
        assert payload["success"] is False
        assert payload["outcome"] == "error"
        assert LAYER_GLOBAL_DEFINITION in payload["error"]
        assert "unknown solver 'solver/no-such-solver'" in payload["error"]
        assert ladder.calls == []

    def test_an_unknown_global_definition_is_refused_even_when_imported(self, ladder):
        rogue = SolverDefinition(kind="solver", name="ghost", executable=("/bin/echo",))
        ladder.workspace.write([_import_ref(rogue)])
        result = resolve_resource(WS_ID, rogue.kind, rogue.name)
        assert isinstance(result, ResourceRefusal)
        assert result.layer == LAYER_GLOBAL_DEFINITION


class TestWorkspaceImportRevisionRefuses:
    def test_an_import_pinned_to_an_old_revision_is_refused_naming_the_revision_layer(self, ladder):
        stale = dict(_import_ref(SOLVER_DEFINITION), revision="0123456789abcdef")
        ladder.workspace.write([stale])
        payload = _payload(_tool())
        assert payload["success"] is False
        assert payload["outcome"] == "error"
        assert LAYER_WORKSPACE_IMPORT_REVISION in payload["error"]
        assert ladder.calls == [], "a changed definition never re-resolves silently"

    def test_a_changed_global_definition_refuses_the_pinned_import(self, ladder, monkeypatch):
        """The definition changes under a live import: the revision no longer matches."""
        ladder.workspace.write([_import_ref(SOLVER_DEFINITION)])
        changed = SolverDefinition(
            kind=SOLVER_DEFINITION.kind,
            name=SOLVER_DEFINITION.name,
            executable=(sys.executable or "python3", "--version"),
            argument_schema=SOLVER_DEFINITION.argument_schema,
            timeout=SOLVER_DEFINITION.timeout,
        )
        assert definition_revision(changed) != definition_revision(SOLVER_DEFINITION)
        monkeypatch.setitem(solver_mod.SOLVER_DEFINITIONS, (changed.kind, changed.name), changed)
        payload = _payload(_tool())
        assert payload["success"] is False
        assert LAYER_WORKSPACE_IMPORT_REVISION in payload["error"]
        assert ladder.calls == []


class TestImportAdmitsTheCall:
    def test_an_imported_resource_with_allow_and_workspace_policy_proceeds_to_the_spawn(
        self, ladder
    ):
        payload = _payload(_tool())
        assert payload["success"] is True
        assert payload["outcome"] == "started"
        assert len(ladder.calls) == 1, "the spawn seam was reached"
        result = resolve_resource(WS_ID, SOLVER_DEFINITION.kind, SOLVER_DEFINITION.name)
        assert isinstance(result, ResolvedResource)
        assert result.definition is SOLVER_DEFINITION
        assert result.pinned_revision == result.revision == definition_revision(SOLVER_DEFINITION)


class TestNoCacheAcrossCalls:
    def test_deleting_the_import_makes_the_next_call_refused(self, ladder):
        assert _payload(_tool())["success"] is True
        assert len(ladder.calls) == 1

        ladder.workspace.write([])

        payload = _payload(_tool())
        assert payload["success"] is False
        assert LAYER_WORKSPACE_IMPORT in payload["error"]
        assert len(ladder.calls) == 1, "no second spawn: the import is gone"

    def test_imports_are_read_from_config_on_every_call(self, ladder, monkeypatch):
        assert len(workspace_resource_imports(WS_ID)) == 1
        seen = []
        from tools import host_resource_policy as policy_mod

        real = policy_mod.load_workspace_config

        def counting(workspace_id):
            seen.append(workspace_id)
            return real(workspace_id)

        monkeypatch.setattr(policy_mod, "load_workspace_config", counting)
        assert len(workspace_resource_imports(WS_ID)) == 1
        assert len(workspace_resource_imports(WS_ID)) == 1
        assert seen == [WS_ID, WS_ID], "one read per call, never a cached copy"


class TestWorkspaceImportReaderIsFailClosed:
    def test_a_missing_workspace_id_contributes_no_imports(self):
        assert workspace_resource_imports("") == []

    def test_a_missing_key_contributes_no_imports(self, tmp_path, monkeypatch):
        workspace = _Workspace(tmp_path, monkeypatch, [])
        workspace.config_path.write_text(
            json.dumps({"allow_host_resources": True}), encoding="utf-8"
        )
        assert workspace_resource_imports(WS_ID) == []

    def test_a_non_list_value_contributes_no_imports(self, tmp_path, monkeypatch):
        workspace = _Workspace(tmp_path, monkeypatch, [])
        workspace.config_path.write_text(
            json.dumps({"resources": {"kind": "solver"}}), encoding="utf-8"
        )
        assert workspace_resource_imports(WS_ID) == []

    def test_malformed_entries_contribute_no_imports(self, tmp_path, monkeypatch):
        workspace = _Workspace(tmp_path, monkeypatch, [])
        workspace.config_path.write_text(
            json.dumps(
                {
                    "resources": [
                        "solver/python",
                        {"kind": "solver", "name": "python"},
                        {"kind": "", "name": "python", "revision": "abc"},
                        {"kind": "solver", "name": 7, "revision": "abc"},
                        {"kind": "solver", "name": "python", "revision": None},
                    ]
                }
            ),
            encoding="utf-8",
        )
        assert workspace_resource_imports(WS_ID) == []

    def test_an_unreadable_config_contributes_no_imports(self, tmp_path, monkeypatch):
        workspace = _Workspace(tmp_path, monkeypatch, [])
        workspace.config_path.write_text("{ not json", encoding="utf-8")
        assert workspace_resource_imports(WS_ID) == []


class TestDefinitionRevisionIsAPureHash:
    def test_the_revision_is_a_stable_16_char_hex_digest(self):
        first = definition_revision(SOLVER_DEFINITION)
        assert first == definition_revision(SOLVER_DEFINITION)
        assert len(first) == 16
        assert all(char in "0123456789abcdef" for char in first)

    def test_any_field_change_changes_the_revision(self):
        base = SolverDefinition(kind="solver", name="hash-me", executable=("/bin/echo",))
        same = SolverDefinition(kind="solver", name="hash-me", executable=("/bin/echo",))
        other = SolverDefinition(kind="solver", name="hash-me", executable=("/bin/echo",), timeout=7)
        assert definition_revision(base) == definition_revision(same)
        assert definition_revision(base) != definition_revision(other)


class TestCredentialRefAndNetworkAllowlistFields:
    """``credential_ref`` / ``network_allowlist`` are DECLARED, never acted on."""

    @staticmethod
    def _definition(**overrides):
        base = dict(
            kind=SOLVER_DEFINITION.kind,
            name=SOLVER_DEFINITION.name,
            executable=SOLVER_DEFINITION.executable,
            argument_schema=SOLVER_DEFINITION.argument_schema,
            timeout=SOLVER_DEFINITION.timeout,
        )
        base.update(overrides)
        return SolverDefinition(**base)

    def test_the_new_fields_move_the_definition_revision(self):
        plain = self._definition()
        assert definition_revision(plain) == definition_revision(SOLVER_DEFINITION), (
            "the defaults are inert: an undeclared solver hashes as before"
        )
        with_ref = self._definition(needs_credentials=("SOLVER_API_TOKEN",))
        with_list = self._definition(network_allowlist=("api.example.com",))
        assert definition_revision(with_ref) != definition_revision(plain)
        assert definition_revision(with_list) != definition_revision(plain)
        assert definition_revision(with_list) != definition_revision(with_ref)
        assert definition_revision(with_ref) == definition_revision(
            self._definition(needs_credentials=("SOLVER_API_TOKEN",))
        ), "the hash stays pure"

    def test_a_declared_credential_ref_refuses_a_stale_pin_and_admits_after_repinning(
        self, ladder, monkeypatch
    ):
        changed = self._definition(needs_credentials=("SOLVER_API_TOKEN",))
        assert definition_revision(changed) != definition_revision(SOLVER_DEFINITION)
        monkeypatch.setitem(
            solver_mod.SOLVER_DEFINITIONS, (changed.kind, changed.name), changed
        )

        # The workspace still pins the revision it imported BEFORE the new
        # field existed: the changed definition refuses, by name.
        ladder.workspace.write([_import_ref(SOLVER_DEFINITION)])
        payload = _payload(_tool())
        assert payload["success"] is False
        assert payload["outcome"] == "error"
        assert LAYER_WORKSPACE_IMPORT_REVISION in payload["error"]
        assert ladder.calls == [], "a changed definition never re-resolves silently"

        # Re-pinning the import to the current revision admits the call, and the
        # declaration is handed to the host port, which owns the credential.
        ladder.workspace.write([_import_ref(changed)])
        payload = _payload(_tool())
        assert payload["success"] is True
        assert payload["outcome"] == "started"
        assert len(ladder.calls) == 1
        kwargs = ladder.calls[0]["kwargs"]
        assert kwargs["credential_ref"] == ("SOLVER_API_TOKEN",)
        assert kwargs["network_allowlist"] == ()

    def test_a_non_empty_network_allowlist_is_refused_by_the_adapter_before_any_spawn(
        self, ladder, monkeypatch
    ):
        changed = self._definition(network_allowlist=("api.example.com",))
        monkeypatch.setitem(
            solver_mod.SOLVER_DEFINITIONS, (changed.kind, changed.name), changed
        )
        ladder.workspace.write([_import_ref(changed)])
        payload = _payload(_tool())
        assert payload["success"] is False
        assert payload["outcome"] == "error"
        assert (
            "network_allowlist ['api.example.com'] is refused by the host-trusted "
            "placement layer" in payload["error"]
        )
        assert ladder.calls == [], "the refusal landed before any spawn"

    @pytest.mark.parametrize("placement", ["containerized", "somewhere-else"])
    def test_a_non_host_placement_still_refuses_at_the_placement_layer(
        self, ladder, monkeypatch, placement
    ):
        changed = self._definition(
            placement=placement, network_allowlist=("api.example.com",)
        )
        monkeypatch.setitem(
            solver_mod.SOLVER_DEFINITIONS, (changed.kind, changed.name), changed
        )
        ladder.workspace.write([_import_ref(changed)])
        payload = _payload(_tool())
        assert payload["success"] is False
        assert payload["outcome"] == "error"
        assert f"declares placement '{placement}'" in payload["error"]
        assert "network_allowlist" not in payload["error"], (
            "the placement refusal comes first"
        )
        assert ladder.calls == []

