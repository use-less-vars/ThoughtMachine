"""Tree identity pins: every DockerCodeRunner payload says WHICH tree and WHICH
directory the result came from.

The bug this file pins
----------------------

``DockerCodeRunner`` returned ``{success, exit_code, stdout, stderr, command,
duration, timed_out, error}`` and NOTHING about the tree it ran in.  A caller
reading ``success: true`` could not tell whether the container had mounted the
registered workspace root or some other tree, nor whether the command ran at
``/workspace`` or in a subdirectory: the two facts that decide whether a
"verification passed" says anything about the code the session is editing.

Fixed in ``tools/docker_code_runner.py``: ``_build_json_response`` now ALWAYS
carries

* ``workspace_root`` -- the container-side mount target of the workspace bind
  mount (the literal ``"/workspace"``; the mount target never narrows, only the
  mount SOURCE does -- see ``tests/test_worktree_root_binding.py``), and
* ``working_dir`` -- the effective workdir the command actually ran in
  (``None`` when the invocation refused before an effective workdir existed).

The pins below are behavioural: the container layer is faked exactly the way
``tests/test_docker_code_runner_blank_script_and_workdir.py`` fakes it, so no
Docker daemon is touched.  The load-bearing assertion is that the workdir the
payload REPORTS is the workdir ``manager.exec`` was actually handed -- a report
that drifts from the execution is the same lie in a new place.
"""

import inspect
import json

import pytest


# ---------------------------------------------------------------------------
# Fake harness (same shape as tests/test_docker_code_runner_blank_script_and_workdir.py)
# ---------------------------------------------------------------------------


class _FakeContainerManager:
    """Records what DockerCodeRunner asks the manager to do."""

    instances = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.exec_calls = []
        type(self).instances.append(self)

    def start(self, **kwargs):
        return {"id": "fake-container"}

    def exec(self, container_id, **kwargs):
        self.exec_calls.append(kwargs)
        return {"stdout": "hi\n", "stderr": "", "exit_code": 0}

    def stop(self, container_id):
        return None

    def build_image(self, tag=None):
        return None


class _RefusingStartManager(_FakeContainerManager):
    """start() returns the manager's ``{"error": ...}`` refusal shape."""

    instances = []

    def start(self, **kwargs):
        return {"error": "per-workspace container limit reached"}


class _TimeoutManager(_FakeContainerManager):
    """exec() raises TimeoutError, the timeout path of manager.exec."""

    instances = []

    def exec(self, container_id, **kwargs):
        self.exec_calls.append(kwargs)
        raise TimeoutError("exec timed out")


@pytest.fixture()
def runner_env(monkeypatch, tmp_path):
    from tools import docker_code_runner as module

    _FakeContainerManager.instances = []
    monkeypatch.setattr(module, "ContainerManager", _FakeContainerManager)
    monkeypatch.setattr(module, "DOCKER_AVAILABLE", True)
    monkeypatch.setattr(module, "audit_event", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(
        module.DockerCodeRunner,
        "_resolve_registry_workspace",
        lambda self: str(tmp_path),
    )
    return module


def _dcr():
    from tools.docker_code_runner import DockerCodeRunner

    return DockerCodeRunner


# ---------------------------------------------------------------------------
# A. the success payload reports the tree it ran in
# ---------------------------------------------------------------------------


def test_success_payload_reports_the_workspace_root_and_default_workdir(runner_env):
    payload = json.loads(_dcr()(command="pwd").execute())

    assert payload["success"] is True, payload
    assert payload["workspace_root"] == "/workspace"
    assert payload["working_dir"] == "/workspace"


@pytest.mark.parametrize(
    "working_dir, expected_workdir",
    [
        ("sub", "/workspace/sub"),
        ("sub/deep", "/workspace/sub/deep"),
        ("/workspace/sub", "/workspace/sub"),
        ("/workspace", "/workspace"),
    ],
)
def test_reported_working_dir_is_the_directory_actually_executed_in(
    runner_env, working_dir, expected_workdir
):
    """The reported working_dir must EQUAL the workdir handed to manager.exec.

    Reporting a tree the command did not run in would be the same
    unverifiable-result lie in a new field.
    """
    payload = json.loads(_dcr()(command="pwd", working_dir=working_dir).execute())

    assert payload["success"] is True, payload
    executed = _FakeContainerManager.instances[-1].exec_calls[-1]["workdir"]
    assert payload["working_dir"] == executed == expected_workdir
    assert payload["workspace_root"] == "/workspace"


def test_reported_workspace_root_is_the_live_mount_target(runner_env):
    """``workspace_root`` is the target the manager REALLY mounts the tree at."""
    from infra.container_manager import ContainerManager

    source = inspect.getsource(ContainerManager)
    assert 'target="/workspace", source=self.workspace_path' in source

    payload = json.loads(_dcr()(command="pwd", working_dir="sub").execute())

    assert payload["workspace_root"] == "/workspace"
    # The container was constructed against the resolved workspace (the bind
    # SOURCE); the payload reports the TARGET it lands on.
    assert _FakeContainerManager.instances[-1].kwargs["workspace_path"]


# ---------------------------------------------------------------------------
# B. refusals that never resolve a workdir report working_dir=None
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad", ["..", "../etc", "sub/../../etc", "/etc", "/tmp"])
def test_refused_working_dir_reports_null_working_dir(runner_env, bad):
    payload = json.loads(_dcr()(command="pwd", working_dir=bad).execute())

    assert payload["success"] is False, payload
    assert payload["workspace_root"] == "/workspace"
    assert payload["working_dir"] is None
    # Refused before any manager was constructed: nothing ran, so nothing about
    # a working directory may be claimed.
    assert _FakeContainerManager.instances == []


def test_docker_unavailable_refusal_reports_null_working_dir(runner_env, monkeypatch):
    monkeypatch.setattr(runner_env, "DOCKER_AVAILABLE", False)

    payload = json.loads(_dcr()(command="pwd", working_dir="sub").execute())

    assert payload["success"] is False, payload
    assert "Docker Python SDK not installed" in payload["error"]
    assert payload["workspace_root"] == "/workspace"
    assert payload["working_dir"] is None


def test_container_manager_missing_refusal_reports_the_resolved_workdir(
    runner_env, monkeypatch
):
    """This refusal happens AFTER the workdir is resolved, so it is reported."""
    monkeypatch.setattr(runner_env, "ContainerManager", None)

    payload = json.loads(_dcr()(command="pwd", working_dir="sub").execute())

    assert payload["success"] is False, payload
    assert "Could not import ContainerManager" in payload["error"]
    assert payload["workspace_root"] == "/workspace"
    assert payload["working_dir"] == "/workspace/sub"


def test_script_preparation_failure_reports_the_resolved_workdir(
    runner_env, monkeypatch
):
    def _boom(self, _command):
        raise ValueError("substitution exploded")

    # Patched on the CLASS: the pydantic model refuses unknown instance attrs.
    monkeypatch.setattr(_dcr(), "_substitute_variables", _boom)

    payload = json.loads(_dcr()(command="pwd", working_dir="sub").execute())

    assert payload["success"] is False, payload
    assert "Failed to prepare command/script" in payload["error"]
    assert payload["workspace_root"] == "/workspace"
    assert payload["working_dir"] == "/workspace/sub"


# ---------------------------------------------------------------------------
# C. the failure paths keep the tree identity too
# ---------------------------------------------------------------------------


def test_start_error_payload_keeps_the_resolved_workdir(runner_env, monkeypatch):
    monkeypatch.setattr(runner_env, "ContainerManager", _RefusingStartManager)

    payload = json.loads(_dcr()(command="pwd", working_dir="sub").execute())

    assert payload["success"] is False, payload
    assert payload["error"] == "per-workspace container limit reached"
    assert payload["workspace_root"] == "/workspace"
    assert payload["working_dir"] == "/workspace/sub"


def test_timeout_payload_keeps_the_resolved_workdir(runner_env, monkeypatch):
    monkeypatch.setattr(runner_env, "ContainerManager", _TimeoutManager)

    payload = json.loads(_dcr()(command="pwd", working_dir="sub").execute())

    assert payload["success"] is False, payload
    assert payload["exit_code"] == -2
    assert payload["timed_out"] is True
    assert payload["workspace_root"] == "/workspace"
    assert payload["working_dir"] == "/workspace/sub"


# ---------------------------------------------------------------------------
# D. the keys are ALWAYS present, not only when something ran
# ---------------------------------------------------------------------------


def test_build_json_response_always_emits_both_tree_identity_keys(runner_env):
    """Even the bare builder emits both keys (working_dir defaults to None)."""
    payload = json.loads(_dcr()(command="true")._build_json_response(success=True))

    assert "workspace_root" in payload
    assert "working_dir" in payload
    assert payload["workspace_root"] == "/workspace"
    assert payload["working_dir"] is None


def test_tree_identity_keys_survive_the_error_key_handling(runner_env):
    """``error`` is popped when empty; the tree identity keys never are."""
    payload = json.loads(_dcr()(command="true")._build_json_response(success=True))

    assert "error" not in payload
    assert payload["workspace_root"] == "/workspace"
    assert payload["working_dir"] is None
