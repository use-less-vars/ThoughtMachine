"""``needs.credentials`` -- the solver's DECLARED credential NAMES (R1 slice 2).

The declaration lives in the shipped ``ee_solver`` resource definition
(``needs.credentials``); the solver adapter reads it through the ONE definition
loader and forwards the NAMES to ``host_run_async``'s ``credential_ref``, which
now accepts a SEQUENCE of names beside the bare ``str`` it always accepted.
Nothing here resolves a value at import: import is a REGEX rule only, and
existence is the port's CALL-TIME refusal.
"""

from __future__ import annotations

import ast
import json
import os
import pathlib
import shutil
import subprocess
import sys
import threading

import pytest

from session.session_registry import SessionRegistry
from thoughtmachine.resource_definitions import loader
from thoughtmachine.host_port import host_run, host_run_async

import tools.host_solver_tool as solver_mod
from tools.host_solver_tool import SOLVER_DEFINITION, HostSolverTool, wait_for_solver_job
from tools.resource_registry import definition_revision

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
SOLVER_PATH = REPO_ROOT / "tools" / "host_solver_tool.py"
LOADER_PATH = REPO_ROOT / "thoughtmachine" / "resource_definitions" / "loader.py"
AUDIT_FILENAME = "host_port_audit.jsonl"
WS_ID = "ws-solver-needs"
SESSION_ID = "session-of-needs"
USER_NAME = "SMTP_USER"
PASS_NAME = "SMTP_PASSWORD"
USER_VALUE = "smtp-user-value-do-not-leak"
PASS_VALUE = "smtp-pass-value-do-not-leak"
INHERITED_KEY = "GITHUB_TOKEN"
INHERITED_VALUE = "ghp_inherited_value_do_not_leak"

USE = {"host_bash": "allow", "credential": "use"}


class _StubRegistry:
    def __init__(self, entries):
        self._entries = entries

    def get(self, session_id):
        return self._entries.get(session_id)

    def get_all(self):
        return dict(self._entries)


class _JobRegistry:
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


class Sandbox:
    """Hermetic vault + workspace + session registry for one solver run."""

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
        monkeypatch.setattr(
            SessionRegistry,
            "get_default",
            classmethod(
                lambda cls: _StubRegistry(
                    {SESSION_ID: {"session_id": SESSION_ID, "workspace_id": WS_ID}}
                )
            ),
            raising=True,
        )

    def pin(self, definition):
        config_path = self.vault / "workspaces" / WS_ID / "config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["resources"] = [
            {
                "kind": definition.kind,
                "name": definition.name,
                "revision": definition_revision(definition),
            }
        ]
        config_path.write_text(json.dumps(config), encoding="utf-8")

    def write_credential(self, name, value):
        path = self.vault / "credentials" / WS_ID / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value + "\n", encoding="utf-8")
        return path

    def audit_text(self):
        path = self.audit_dir / AUDIT_FILENAME
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def audit_lines(self):
        return [json.loads(line) for line in self.audit_text().splitlines() if line.strip()]

    def kwargs(self, **overrides):
        base = {
            "workspace_id": self.workspace_id,
            "session_id": self.session_id,
            "grain": "host_bash",
            "effective_permissions": dict(USE),
            "audit_dir": self.audit_dir,
            "cwd": str(self.ws_root),
            "timeout": 10,
        }
        base.update(overrides)
        return base


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    return Sandbox(tmp_path, monkeypatch)


@pytest.fixture
def registry():
    return _JobRegistry()


def _definition(**overrides):
    """The default solver, declaring TWO credential NAMES."""
    base = dict(
        kind=SOLVER_DEFINITION.kind,
        name=SOLVER_DEFINITION.name,
        executable=SOLVER_DEFINITION.executable,
        argument_schema=SOLVER_DEFINITION.argument_schema,
        timeout=SOLVER_DEFINITION.timeout,
        needs_credentials=(USER_NAME, PASS_NAME),
    )
    base.update(overrides)
    return solver_mod.SolverDefinition(**base)


def _env_script(marker, keys):
    return (
        "import os, pathlib; "
        f"pathlib.Path({str(marker)!r}).write_text("
        f"','.join(k for k in {list(keys)!r} if k in os.environ))"
    )


class TestTheDeclarationIsData:
    def test_the_shipped_definition_is_the_solver_s_credential_declaration(self):
        shipped = loader.load_definitions()["ee_solver"]["needs"]["credentials"]
        assert shipped == []
        assert SOLVER_DEFINITION.needs_credentials == tuple(shipped)

    def test_the_adapter_reads_it_through_the_loader_and_forwards_the_names(self):
        source = SOLVER_PATH.read_text(encoding="utf-8")
        assert "credential_ref=definition.needs_credentials," in source
        assert "load_definitions(" in source

    def test_the_loader_never_reads_the_vault(self):
        source = LOADER_PATH.read_text(encoding="utf-8")
        for forbidden in ("CredentialInjector", "agent.credentials", "credentials_dir"):
            assert forbidden not in source

    def test_import_succeeds_with_no_vault_at_all(self, tmp_path):
        env = dict(os.environ, THOUGHTMACHINE_VAULT_ROOT=str(tmp_path / "absent-vault"))
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import tools.host_solver_tool as m; print(m.SOLVER_DEFINITION.needs_credentials)",
            ],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.strip().endswith("()")

    def test_a_display_only_definition_may_not_declare_needs(self, tmp_path):
        copy = tmp_path / "defs"
        shutil.copytree(loader.DEFINITIONS_DIR, copy)
        display_only = next(
            name for name, defn in loader.load_definitions().items()
            if defn.get("display_only")
        )
        path = copy / f"{display_only}.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["needs"] = {"credentials": []}
        path.write_text(json.dumps(data), encoding="utf-8")
        with pytest.raises(loader.DefinitionInvalid, match=rf"{display_only}\.json: needs:"):
            loader.load_definitions(copy)


class TestTheDeclaredNamesReachThePort:
    def test_the_tool_spawns_with_its_declared_names(self, sandbox, registry, monkeypatch):
        sandbox.write_credential(USER_NAME, USER_VALUE)
        sandbox.write_credential(PASS_NAME, PASS_VALUE)
        definition = _definition()
        monkeypatch.setitem(
            solver_mod.SOLVER_DEFINITIONS, (definition.kind, definition.name), definition
        )
        sandbox.pin(definition)
        monkeypatch.setattr(solver_mod, "solver_job_registry", lambda: registry)

        marker = sandbox.tmp_path / "child_env.txt"
        script = _env_script(marker, (USER_NAME, PASS_NAME))
        tool = HostSolverTool(
            tool="host_solver",
            kind=definition.kind,
            solver_name=definition.name,
            arguments={"script": script},
            effective_permissions=dict(USE),
            session_id=sandbox.session_id,
            agent_config={
                "workspace_id": sandbox.workspace_id,
                "log_dir": str(sandbox.audit_dir),
            },
        )
        payload = json.loads(tool.execute())
        assert payload["success"] is True
        record = wait_for_solver_job(
            payload["job_id"], registry=registry, timeout=30, slice_seconds=0.02
        )
        assert record["status"] == "completed"
        assert record["result"]["exit_code"] == 0
        # BOTH declared names arrived in the child env, and ONLY those two.
        assert marker.read_text(encoding="utf-8") == f"{USER_NAME},{PASS_NAME}"

        pre = sandbox.audit_lines()[0]
        assert pre["event"] == "pre"
        # JSON round-trip: the declared sequence is audited as a list of NAMES.
        assert pre["credential_ref"] == [USER_NAME, PASS_NAME]
        assert pre["credential_names"] == [USER_NAME, PASS_NAME]
        assert pre["credential_key_names"] == sorted([USER_NAME, PASS_NAME])
        assert pre["credential_inject"] is False

        text = sandbox.audit_text()
        assert USER_NAME in text and PASS_NAME in text
        assert USER_VALUE not in text and PASS_VALUE not in text
        assert "***" not in text

    def test_the_child_env_holds_exactly_the_declared_keys(self, sandbox, tmp_path):
        sandbox.write_credential(USER_NAME, USER_VALUE)
        sandbox.write_credential(PASS_NAME, PASS_VALUE)
        sandbox.write_credential("UNDECLARED_TOKEN", "nope-value-do-not-leak")
        marker = tmp_path / "child_env.txt"
        script = _env_script(marker, (USER_NAME, PASS_NAME, "UNDECLARED_TOKEN"))
        result = host_run(
            [sys.executable, "-c", script],
            credential_ref=(USER_NAME, PASS_NAME),
            **sandbox.kwargs(),
        )
        assert result.exit_code == 0
        assert marker.read_text(encoding="utf-8") == f"{USER_NAME},{PASS_NAME}"

    def test_an_undeclared_inherited_credential_shaped_key_is_still_stripped(
        self, sandbox, tmp_path, monkeypatch
    ):
        sandbox.write_credential(USER_NAME, USER_VALUE)
        sandbox.write_credential(PASS_NAME, PASS_VALUE)
        monkeypatch.setenv(INHERITED_KEY, INHERITED_VALUE)
        marker = tmp_path / "child_env.txt"
        script = _env_script(marker, (INHERITED_KEY, USER_NAME, PASS_NAME))
        result = host_run(
            [sys.executable, "-c", script],
            credential_ref=(USER_NAME, PASS_NAME),
            **sandbox.kwargs(),
        )
        assert result.exit_code == 0
        assert marker.read_text(encoding="utf-8") == f"{USER_NAME},{PASS_NAME}"
        pre = sandbox.audit_lines()[0]
        assert INHERITED_KEY in pre["stripped_env_keys"]
        assert INHERITED_VALUE not in sandbox.audit_text()

    def test_a_bare_name_still_works(self, sandbox, tmp_path):
        sandbox.write_credential(PASS_NAME, PASS_VALUE)
        marker = tmp_path / "child_env.txt"
        script = _env_script(marker, (PASS_NAME,))
        result = host_run(
            [sys.executable, "-c", script],
            credential_ref=PASS_NAME,
            **sandbox.kwargs(),
        )
        assert result.exit_code == 0
        assert marker.read_text(encoding="utf-8") == PASS_NAME
        pre = sandbox.audit_lines()[0]
        assert pre["credential_ref"] == PASS_NAME
        assert pre["credential_names"] == [PASS_NAME]
        assert PASS_VALUE not in sandbox.audit_text()


class TestRefusals:
    @pytest.mark.parametrize("level", ["banned", "read", "ask"])
    def test_the_declared_names_need_the_credential_use_grant(self, sandbox, tmp_path, level):
        sandbox.write_credential(USER_NAME, USER_VALUE)
        sandbox.write_credential(PASS_NAME, PASS_VALUE)
        marker = tmp_path / "child_ran.txt"
        with pytest.raises(PermissionError) as excinfo:
            host_run_async(
                [sys.executable, "-c", f"import pathlib; pathlib.Path({str(marker)!r}).write_text('ran')"],
                credential_ref=(USER_NAME, PASS_NAME),
                **sandbox.kwargs(effective_permissions={"host_bash": "allow", "credential": level}),
            )
        assert f"the effective grant for grain 'credential' is {level!r}" in str(excinfo.value)
        assert "but this port requires 'use'" in str(excinfo.value)
        assert [row["event"] for row in sandbox.audit_lines()] == ["refused"]
        assert not marker.exists(), "no child was spawned"

    def test_a_missing_vault_entry_refuses_naming_the_credential(self, sandbox, tmp_path):
        sandbox.write_credential(USER_NAME, USER_VALUE)  # PASS_NAME is absent
        marker = tmp_path / "child_ran.txt"
        with pytest.raises(PermissionError) as excinfo:
            host_run_async(
                [sys.executable, "-c", f"import pathlib; pathlib.Path({str(marker)!r}).write_text('ran')"],
                credential_ref=(USER_NAME, PASS_NAME),
                **sandbox.kwargs(),
            )
        assert PASS_NAME in str(excinfo.value), "the refusal names the missing credential"
        lines = sandbox.audit_lines()
        assert [row["event"] for row in lines] == ["refused"], "no PRE 'allow' row, no child"
        assert lines[0]["decision"] == "deny"
        assert not marker.exists()

    def test_one_bad_name_refuses_the_whole_call(self, sandbox, tmp_path):
        sandbox.write_credential(USER_NAME, USER_VALUE)
        marker = tmp_path / "child_ran.txt"
        with pytest.raises(PermissionError) as excinfo:
            host_run_async(
                [sys.executable, "-c", f"import pathlib; pathlib.Path({str(marker)!r}).write_text('ran')"],
                credential_ref=(USER_NAME, "solver-api-token"),
                **sandbox.kwargs(),
            )
        assert str(excinfo.value) == (
            "credential_ref 'solver-api-token' is not a usable child env key name "
            "(must match ^[A-Z][A-Z0-9_]*$): the port does not guess a variable name"
        )
        assert [row["event"] for row in sandbox.audit_lines()] == ["refused"]
        assert not marker.exists(), "no PARTIAL injection: the good name was never used"

    def test_more_than_eight_names_is_refused(self, sandbox):
        names = tuple(f"CRED_{i}" for i in range(9))
        for name in names:
            sandbox.write_credential(name, "value")
        with pytest.raises(PermissionError) as excinfo:
            host_run_async(
                [sys.executable, "-c", "print('x')"],
                credential_ref=names,
                **sandbox.kwargs(),
            )
        assert "over the cap of 8" in str(excinfo.value)
        assert [row["event"] for row in sandbox.audit_lines()] == ["refused"]

    def test_a_duplicate_name_is_refused(self, sandbox):
        sandbox.write_credential(PASS_NAME, PASS_VALUE)
        with pytest.raises(PermissionError) as excinfo:
            host_run_async(
                [sys.executable, "-c", "print('x')"],
                credential_ref=(PASS_NAME, PASS_NAME),
                **sandbox.kwargs(),
            )
        assert "declared more than once" in str(excinfo.value)
        assert [row["event"] for row in sandbox.audit_lines()] == ["refused"]

    def test_a_non_name_non_sequence_is_refused(self, sandbox):
        with pytest.raises(PermissionError) as excinfo:
            host_run_async(
                [sys.executable, "-c", "print('x')"],
                credential_ref=7,
                **sandbox.kwargs(),
            )
        assert "credential NAME or a sequence of credential NAMES" in str(excinfo.value)
        assert [row["event"] for row in sandbox.audit_lines()] == ["refused"]
