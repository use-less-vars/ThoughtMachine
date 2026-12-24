"""Credential hygiene on the solver path (the port's own strip, unweakened).

Two things are pinned here:

* a CALLER cannot hand a credential-shaped variable to the solver: the tool
  has no ``env`` field and passes no ``env`` / ``credential_inject`` to the
  port; and a call that reaches the port directly with one is REFUSED
  (``credential_inject=False``), with no PRE row and no child;
* an INHERITED credential-shaped variable in the server's own environment (an
  exported token, a CI job token) is stripped from the child's environment
  copy, only its NAME is recorded in the PRE row's ``stripped_env_keys``, and
  the VALUE appears nowhere in the audit file.
"""

from __future__ import annotations

import ast
import json
import pathlib
import sys
import threading

import pytest

from session.session_registry import SessionRegistry
from thoughtmachine.host_port import host_run, host_run_async

import tools.host_solver_tool as solver_mod
from tools.host_solver_tool import SOLVER_DEFINITION, HostSolverTool, wait_for_solver_job
from tools.resource_registry import definition_revision

SOLVER_PATH = pathlib.Path(__file__).resolve().parent.parent / "tools" / "host_solver_tool.py"
AUDIT_FILENAME = "host_port_audit.jsonl"
WS_ID = "ws-solver-cred"
SESSION_ID = "session-of-cred"
SECRET_KEY = "GITHUB_TOKEN"
SECRET_VALUE = "ghp_solver_test_value_do_not_leak"
SAFE_KEY = "SOLVER_SAFE_VAR"

#: A vault credential entry: its NAME is the child's env KEY (the port never
#: invents a variable name) and its VALUE may appear nowhere but the child env.
CRED_NAME = "SOLVER_API_TOKEN"
CRED_VALUE = "solver_credential_value_do_not_leak"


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

        entries = {SESSION_ID: {"session_id": SESSION_ID, "workspace_id": WS_ID}}
        monkeypatch.setattr(
            SessionRegistry,
            "get_default",
            classmethod(lambda cls: _StubRegistry(dict(entries))),
            raising=True,
        )

    def pin(self, definition):
        """Re-pin the workspace import to *definition*'s current revision."""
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

    def write_credential(self, name=CRED_NAME, value=CRED_VALUE):
        """Drop one credential file into this workspace's vault scope."""
        path = self.vault / "credentials" / WS_ID / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value + "\n", encoding="utf-8")
        return path

    @property
    def audit_path(self):
        return self.audit_dir / AUDIT_FILENAME

    def audit_text(self):
        return self.audit_path.read_text(encoding="utf-8") if self.audit_path.exists() else ""

    def audit_lines(self):
        return [json.loads(line) for line in self.audit_text().splitlines() if line.strip()]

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


def _tool(sandbox, script):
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


class TestCallerSuppliedCredential:
    def test_the_port_refuses_a_credential_shaped_caller_env_key(self, sandbox):
        with pytest.raises(PermissionError) as excinfo:
            host_run_async(
                [sys.executable, "-c", "print('x')"],
                env={SECRET_KEY: SECRET_VALUE},
                **sandbox.kwargs(),
            )
        assert "looks credential-shaped" in str(excinfo.value)

        lines = sandbox.audit_lines()
        assert [row["event"] for row in lines] == ["refused"], "no PRE row, no child"
        assert lines[0]["decision"] == "deny"
        assert SECRET_VALUE not in sandbox.audit_text()

    def test_the_solver_tool_has_no_env_field(self):
        assert "env" not in HostSolverTool.model_fields
        assert "credential_inject" not in HostSolverTool.model_fields
        assert "credential_ref" not in HostSolverTool.model_fields
        assert "network_allowlist" not in HostSolverTool.model_fields

    def test_the_solver_spawn_passes_no_env_and_no_credential_inject(self):
        tree = ast.parse(SOLVER_PATH.read_text(encoding="utf-8"))
        calls = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "host_run_async"
        ]
        assert len(calls) == 1
        keywords = {kw.arg for kw in calls[0].keywords}
        assert "env" not in keywords
        assert "credential_inject" not in keywords
        # The two declared-inert fields are FORWARDED (as keywords) and nothing
        # else: the adapter never resolves the credential itself.  R1-2: the
        # port's credential_ref param is fed the definition's needs_credentials
        # DECLARATION (names read from the shipped ee_solver definition).
        assert "credential_ref" in keywords
        assert "network_allowlist" in keywords
        forwarded = {
            kw.arg: kw.value
            for kw in calls[0].keywords
            if kw.arg in {"credential_ref", "network_allowlist"}
        }
        expected_source = {
            "credential_ref": "needs_credentials",
            "network_allowlist": "network_allowlist",
        }
        for arg, value in forwarded.items():
            assert isinstance(value, ast.Attribute), f"{arg} must come from the definition"
            assert value.attr == expected_source[arg]
            assert isinstance(value.value, ast.Name) and value.value.id == "definition"

    def test_the_solver_tool_never_touches_the_credential_reader(self):
        source = SOLVER_PATH.read_text(encoding="utf-8")
        assert "CredentialInjector" not in source
        assert "agent.credentials" not in source


class TestInheritedCredential:
    def test_an_inherited_credential_shaped_key_is_stripped_and_never_audited(
        self, sandbox, registry, monkeypatch, tmp_path
    ):
        monkeypatch.setenv(SECRET_KEY, SECRET_VALUE)
        monkeypatch.setenv(SAFE_KEY, "kept")

        marker = tmp_path / "child_env.txt"
        script = (
            "import os, pathlib; "
            f"pathlib.Path({str(marker)!r}).write_text("
            f"str(os.environ.get({SECRET_KEY!r})) + '|' + str(os.environ.get({SAFE_KEY!r})))"
        )

        monkeypatch.setattr(solver_mod, "solver_job_registry", lambda: registry)
        payload = json.loads(_tool(sandbox, script).execute())
        assert payload["success"] is True

        record = wait_for_solver_job(
            payload["job_id"], registry=registry, timeout=30, slice_seconds=0.02
        )
        assert record["status"] == "completed"
        assert record["result"]["exit_code"] == 0

        # The child ran, and its environment copy did NOT carry the token while
        # an ordinary variable came through untouched.
        assert marker.read_text(encoding="utf-8") == "None|kept"

        pre = sandbox.audit_lines()[0]
        assert pre["event"] == "pre"
        assert pre["credential_inject"] is False
        assert SECRET_KEY in pre["stripped_env_keys"]

        text = sandbox.audit_text()
        assert SECRET_KEY in text, "the stripped key NAME is what gets audited"
        assert SECRET_VALUE not in text, "the credential VALUE must never be audited"
        assert SECRET_VALUE not in marker.read_text(encoding="utf-8")


def _credential_definition(**overrides):
    """The default solver, plus the inert ``needs_credentials`` declaration."""
    base = dict(
        kind=SOLVER_DEFINITION.kind,
        name=SOLVER_DEFINITION.name,
        executable=SOLVER_DEFINITION.executable,
        argument_schema=SOLVER_DEFINITION.argument_schema,
        timeout=SOLVER_DEFINITION.timeout,
        needs_credentials=(CRED_NAME,),
    )
    base.update(overrides)
    return solver_mod.SolverDefinition(**base)


class TestCredentialRef:
    """``credential_ref``: the credential grain's ``use`` tier, and nothing else."""

    @pytest.mark.parametrize("level", ["banned", "read", "ask"])
    def test_a_credential_ref_needs_the_credential_use_grant(self, sandbox, level):
        sandbox.write_credential()
        with pytest.raises(PermissionError) as excinfo:
            host_run_async(
                [sys.executable, "-c", "print('x')"],
                credential_ref=CRED_NAME,
                **sandbox.kwargs(
                    effective_permissions={"host_bash": "allow", "credential": level}
                ),
            )
        assert str(excinfo.value) == (
            f"credential_ref {CRED_NAME!r} is refused: the effective grant for grain "
            f"'credential' is {level!r} but this port requires 'use' "
            "(an 'ask' policy has nowhere to go: the port cannot prompt)"
        )
        assert [row["event"] for row in sandbox.audit_lines()] == ["refused"], (
            "no PRE row, no child"
        )
        assert sandbox.audit_lines()[0]["decision"] == "deny"

    def test_a_missing_credential_grant_reads_as_banned(self, sandbox):
        sandbox.write_credential()
        with pytest.raises(PermissionError) as excinfo:
            host_run_async(
                [sys.executable, "-c", "print('x')"],
                credential_ref=CRED_NAME,
                **sandbox.kwargs(),
            )
        assert "the effective grant for grain 'credential' is 'banned'" in str(excinfo.value)
        assert [row["event"] for row in sandbox.audit_lines()] == ["refused"]

    def test_a_credential_ref_that_is_not_an_env_key_name_is_refused(self, sandbox):
        sandbox.write_credential()
        with pytest.raises(PermissionError) as excinfo:
            host_run_async(
                [sys.executable, "-c", "print('x')"],
                credential_ref="solver-api-token",
                **sandbox.kwargs(
                    effective_permissions={"host_bash": "allow", "credential": "use"}
                ),
            )
        assert str(excinfo.value) == (
            "credential_ref 'solver-api-token' is not a usable child env key name "
            "(must match ^[A-Z][A-Z0-9_]*$): the port does not guess a variable name"
        )
        assert [row["event"] for row in sandbox.audit_lines()] == ["refused"]

    def test_a_missing_vault_entry_is_refused(self, sandbox):
        with pytest.raises(PermissionError) as excinfo:
            host_run_async(
                [sys.executable, "-c", "print('x')"],
                credential_ref="NOT_IN_THE_VAULT",
                **sandbox.kwargs(
                    effective_permissions={"host_bash": "allow", "credential": "use"}
                ),
            )
        assert "NOT_IN_THE_VAULT" in str(excinfo.value)
        assert [row["event"] for row in sandbox.audit_lines()] == ["refused"]

    def test_the_value_reaches_the_child_and_only_the_entry_name_is_audited(
        self, sandbox, tmp_path
    ):
        sandbox.write_credential()
        marker = tmp_path / "child_env.txt"
        script = (
            "import os, pathlib; "
            f"pathlib.Path({str(marker)!r}).write_text(str(os.environ.get({CRED_NAME!r})))"
        )
        result = host_run(
            [sys.executable, "-c", script],
            credential_ref=CRED_NAME,
            **sandbox.kwargs(
                effective_permissions={"host_bash": "allow", "credential": "use"}
            ),
        )
        assert result.exit_code == 0
        assert marker.read_text(encoding="utf-8") == CRED_VALUE, (
            "the child got the real value, not the '***' mask"
        )
        assert CRED_VALUE not in (result.stdout or "")
        assert CRED_VALUE not in (result.stderr or "")

        lines = sandbox.audit_lines()
        pre = lines[0]
        assert pre["event"] == "pre"
        assert pre["credential_ref"] == CRED_NAME
        assert pre["credential_key_names"] == [CRED_NAME]
        assert pre["credential_inject"] is False, "the opt-in flag is untouched"
        assert isinstance(pre["stripped_env_keys"], list)

        text = sandbox.audit_text()
        assert CRED_NAME in text, "the entry NAME is what gets audited"
        assert CRED_VALUE not in text, "the credential VALUE must never be audited"
        assert "***" not in text, "and never the mask either"

    def test_the_tool_result_the_job_record_and_the_config_carry_no_secret(
        self, sandbox, registry, monkeypatch, tmp_path
    ):
        sandbox.write_credential()
        definition = _credential_definition()
        monkeypatch.setitem(
            solver_mod.SOLVER_DEFINITIONS, (definition.kind, definition.name), definition
        )
        sandbox.pin(definition)
        monkeypatch.setattr(solver_mod, "solver_job_registry", lambda: registry)

        marker = tmp_path / "child_env.txt"
        script = (
            "import os, pathlib; "
            f"pathlib.Path({str(marker)!r}).write_text(str(os.environ.get({CRED_NAME!r}))); "
            "print('solver-done')"
        )
        tool = HostSolverTool(
            tool="host_solver",
            kind=definition.kind,
            solver_name=definition.name,
            arguments={"script": script},
            effective_permissions={"host_bash": "allow", "credential": "use"},
            session_id=sandbox.session_id,
            agent_config={
                "workspace_id": sandbox.workspace_id,
                "log_dir": str(sandbox.audit_dir),
            },
        )
        raw = tool.execute()
        payload = json.loads(raw)
        assert payload["success"] is True

        record = wait_for_solver_job(
            payload["job_id"], registry=registry, timeout=30, slice_seconds=0.02
        )
        assert record["status"] == "completed"
        assert record["result"]["exit_code"] == 0
        # An async run's stdout/stderr are the child's live pipes, never a
        # captured buffer, so the terminal envelope carries empty strings.
        # The marker file is the proof the child ran and got the value.
        assert record["result"]["stdout"] == ""
        assert record["result"]["stderr"] == ""

        assert marker.read_text(encoding="utf-8") == CRED_VALUE, "the child got the value"
        assert CRED_VALUE not in raw, "the tool JSON result never carries the credential"
        assert CRED_VALUE not in json.dumps(record, default=str), "nothing on the job record"
        config_text = (
            sandbox.vault / "workspaces" / WS_ID / "config.json"
        ).read_text(encoding="utf-8")
        assert CRED_VALUE not in config_text
        assert CRED_VALUE not in sandbox.audit_text()


class TestNetworkAllowlist:
    """A host child's network is the host's: any non-empty list is refused."""

    def test_an_empty_network_allowlist_is_admitted_and_ignored(self, sandbox):
        result = host_run(
            [sys.executable, "-c", "print('ok')"],
            network_allowlist=(),
            **sandbox.kwargs(),
        )
        assert result.exit_code == 0
        assert "ok" in result.stdout
        assert sandbox.audit_lines()[0]["event"] == "pre"

    def test_a_non_empty_network_allowlist_is_refused_with_no_pre_row_and_no_child(
        self, sandbox, tmp_path
    ):
        marker = tmp_path / "child_ran.txt"
        script = f"import pathlib; pathlib.Path({str(marker)!r}).write_text('ran')"
        with pytest.raises(PermissionError) as excinfo:
            host_run_async(
                [sys.executable, "-c", script],
                network_allowlist=("api.example.com",),
                **sandbox.kwargs(),
            )
        assert str(excinfo.value) == (
            "network_allowlist ['api.example.com'] is refused by the host-trusted "
            "placement layer: a host child's network is the host's and this "
            "placement has no per-destination control"
        )
        assert [row["event"] for row in sandbox.audit_lines()] == ["refused"], (
            "no PRE row, no child"
        )
        assert not marker.exists()

