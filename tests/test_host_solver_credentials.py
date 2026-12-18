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
from thoughtmachine.host_port import host_run_async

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
