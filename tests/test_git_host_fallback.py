"""Git container-denial + no-host-fallback contract (Windows / no-Docker hosts).

The ruled behaviour:

* A DEFINITIVE container denial (the resolved effective grant says the
  ``container`` grain is False) is refused FAST, from the grant alone, with the
  container manager's OWN wording and without touching any container client.
* A policy check that is merely UNAVAILABLE (``capabilities_required``) is NOT
  a denial: the container is still attempted.
* When the container resource is degraded or unavailable (docker/image outage,
  provisioning timeout) git REFUSES loudly with a ``RuntimeError`` -- there is
  NO host fallback, not even with ``allow_host_resources: true``, because the
  hardened host backend injects ``--no-verify`` / ``core.hooksPath=/dev/null``
  and would silently bypass the container QA gate / hooks.  The refusal names
  the RESOURCE layer only and reports ``execution_mode: unavailable`` with a
  NON-EMPTY ``failure_reason``.
* A failing git operation never reports ``failure_reason: none``.

These tests are mock-based: no git binary and no docker daemon required.
"""
from __future__ import annotations

import importlib
import json
import pathlib
import subprocess
import sys

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.git_info_tool import GitInfoTool  # noqa: E402

WS = "ws-host-fallback"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
class _FakeManager:
    """Resource manager fake: records ensure_resource + exec."""

    def __init__(self, result):
        self.result = result
        self.calls = []

    def ensure_resource(self, name, timeout_seconds=None):
        self.calls.append(("ensure_resource", name, timeout_seconds))
        return self.result

    def exec(self, command, **kwargs):
        self.calls.append(("exec", command, kwargs))
        return {"exit_code": 0, "stdout": "ok\n", "stderr": ""}


class _HostRecorder:
    """Records calls to the hardened host backend."""

    def __init__(self):
        self.calls = []

    def __call__(self, repo_root, args, timeout=30, **kwargs):
        self.calls.append((str(repo_root), list(args)))
        return (0, "ok\n", "")


def _write_ws_config(tmp_path, monkeypatch, allow_host):
    vault = tmp_path / "vault"
    cfg_dir = vault / "workspaces" / WS
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.json").write_text(
        json.dumps({"allow_host_resources": allow_host}), encoding="utf-8"
    )
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(vault))


def _tool(tmp_path, monkeypatch, *, effective=None, allow_host=True):
    tool = GitInfoTool(
        operation="status",
        session_permissions={"git": "read"},
        effective_permissions=effective if effective is not None else {"git": "read"},
    )
    object.__setattr__(tool, "_resolved_workspace_path", str(tmp_path))
    object.__setattr__(tool, "_resolved_workspace_id", WS)
    monkeypatch.setattr(tool, "_use_container_mode", lambda: True)
    _write_ws_config(tmp_path, monkeypatch, allow_host)
    return tool


def _install_tripwires(monkeypatch):
    """Fail if ANY container client or subprocess is touched."""
    touched = []

    def _tripwire(*args, **kwargs):
        touched.append((args, kwargs))
        raise AssertionError(
            "a container client was touched on a DEFINITIVELY DENIED call"
        )

    for module_name, attribute in (("docker", "from_env"), ("docker", "DockerClient")):
        try:
            module = importlib.import_module(module_name)
        except Exception:
            continue
        if hasattr(module, attribute):
            monkeypatch.setattr(module, attribute, _tripwire, raising=True)
    monkeypatch.setattr(subprocess, "Popen", _tripwire, raising=True)
    monkeypatch.setattr(subprocess, "run", _tripwire, raising=True)
    return touched


# ---------------------------------------------------------------------------
# (i) definitive denial + host denied -> fast refusal, live wording, no Docker
# ---------------------------------------------------------------------------
def test_definitive_container_denial_refuses_fast_with_live_wording(
    tmp_path, monkeypatch
):
    from infra.resource_container_manager import CONTAINER_POLICY_DENIED_DETAIL

    touched = _install_tripwires(monkeypatch)
    tool = _tool(
        tmp_path,
        monkeypatch,
        effective={"git": "read", "container": False},
        allow_host=False,
    )

    def _boom():
        raise AssertionError(
            "the resource manager was consulted on a DEFINITIVELY DENIED call"
        )

    monkeypatch.setattr(tool, "_resolve_resource_execution", _boom)

    with pytest.raises(RuntimeError) as excinfo:
        tool._run_git_raw(tmp_path, ["status"])

    message = str(excinfo.value)
    assert CONTAINER_POLICY_DENIED_DETAIL in message, message
    # The refusal does NOT ride on the host port: the ceiling is not named.
    assert "allow_host_resources" not in message, message
    # A non-empty, named failure_reason -- never 'none'.
    assert tool._last_failure_reason
    assert tool._last_failure_reason != "none"
    assert "failure_reason: none" not in tool._with_mode("x")
    assert tool._last_execution_mode == "unavailable"
    assert touched == [], f"container client touched: {touched!r}"


# ---------------------------------------------------------------------------
# (ii) container degraded/unavailable + host allowed -> REFUSED, host never runs
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "mode,detail",
    [
        ("host_fallback", "resource image unavailable"),
        ("unavailable", "docker daemon unreachable"),
    ],
    ids=["degraded", "unavailable"],
)
def test_container_unavailable_refuses_and_never_falls_back_to_host(
    tmp_path, monkeypatch, mode, detail
):
    """A degraded/unavailable container REFUSES: the host backend never runs.

    ``allow_host_resources: true`` does NOT unlock a fallback -- the hardened
    host backend injects ``--no-verify`` / ``core.hooksPath=/dev/null`` and
    would silently bypass the container QA gate / hooks.
    """
    tool = _tool(tmp_path, monkeypatch, allow_host=True)
    manager = _FakeManager({"mode": mode, "detail": detail, "failure_reason": None})
    object.__setattr__(tool, "_resource_manager", manager)
    host = _HostRecorder()
    monkeypatch.setattr(tool, "_exec_host_raw", host)

    with pytest.raises(
        RuntimeError, match="containerized git execution unavailable"
    ) as excinfo:
        tool._run_git_raw(tmp_path, ["status"])

    message = str(excinfo.value)
    assert detail in message, message
    assert host.calls == []
    assert not [c for c in manager.calls if c[0] == "exec"]
    trailer = tool._with_mode("done")
    assert "execution_mode: unavailable" in trailer, trailer
    assert "execution_mode: host" not in trailer, trailer
    assert tool._last_failure_reason
    assert "failure_reason: none" not in trailer, trailer


# ---------------------------------------------------------------------------
# (ii-b) the refusal names the RESOURCE layer only
# ---------------------------------------------------------------------------
def test_container_unavailable_refusal_names_only_the_resource_layer(
    tmp_path, monkeypatch
):
    """Even with the host ceiling OFF, the refusal names the RESOURCE layer.

    ``allow_host_resources`` is NOT mentioned: the host port is not a
    candidate for running git at all.
    """
    tool = _tool(tmp_path, monkeypatch, allow_host=False)
    manager = _FakeManager(
        {"mode": "host_fallback", "detail": "resource image unavailable"}
    )
    object.__setattr__(tool, "_resource_manager", manager)
    host = _HostRecorder()
    monkeypatch.setattr(tool, "_exec_host_raw", host)

    with pytest.raises(
        RuntimeError, match="containerized git execution unavailable"
    ) as excinfo:
        tool._run_git_raw(tmp_path, ["status"])

    message = str(excinfo.value)
    assert "resource image unavailable" in message, message
    assert "allow_host_resources" not in message, message
    assert host.calls == []
    assert tool._last_failure_reason
    assert tool._last_failure_reason != "none"


# ---------------------------------------------------------------------------
# (iii) provisioning timeout is bounded and REFUSED by name
# ---------------------------------------------------------------------------
def test_provisioning_timeout_is_bounded_and_named(tmp_path, monkeypatch):
    """A provisioning timeout is REFUSED by name -- it triggers no fallback."""
    monkeypatch.setenv("TM_BOUNDED_SYNC_DEADLINE_SECONDS", "0.1")
    tool = _tool(tmp_path, monkeypatch, allow_host=True)
    manager = _FakeManager(
        {
            "mode": "unavailable",
            "status": "timeout",
            "detail": "provisioning 'git' exceeded the 0.1s bound; ...",
            "failure_reason": "provisioning_timeout",
        }
    )
    object.__setattr__(tool, "_resource_manager", manager)
    host = _HostRecorder()
    monkeypatch.setattr(tool, "_exec_host_raw", host)

    with pytest.raises(RuntimeError, match="provisioning_timeout"):
        tool._run_git_raw(tmp_path, ["status"])

    assert host.calls == [], "the host backend ran after a provisioning timeout"
    assert tool._last_failure_reason == "provisioning_timeout"
    assert tool._last_execution_mode == "unavailable"
    assert "execution_mode: unavailable" in tool._with_mode("done")


# ---------------------------------------------------------------------------
# FIX 2 -- the git provisioning ceiling is the bounded-sync deadline
# ---------------------------------------------------------------------------
def test_git_provisioning_ceiling_tracks_the_bounded_sync_deadline():
    infra = importlib.import_module("infra.resource_container_manager")
    signal = importlib.import_module("agent.core.tool_signal_classes")

    assert (
        infra.GIT_RESOURCE_PROVISIONING_TIMEOUT_FALLBACK_SECONDS
        == signal.DEFAULT_BOUNDED_SYNC_DEADLINE_SECONDS
    ), "the git provisioning fallback ceiling drifted from the bounded-sync default"

    ceiling = infra.git_resource_provisioning_timeout_seconds()
    assert 0 < ceiling <= signal.bounded_sync_deadline_seconds()


def test_resolve_resource_execution_passes_the_bounded_timeout(tmp_path, monkeypatch):
    infra = importlib.import_module("infra.resource_container_manager")
    tool = _tool(tmp_path, monkeypatch, allow_host=True)
    manager = _FakeManager({"mode": "containerized", "container_id": "c1"})
    object.__setattr__(tool, "_resource_manager", manager)

    tool._resolve_resource_execution()

    ensure = [c for c in manager.calls if c[0] == "ensure_resource"]
    assert ensure, "ensure_resource was not called"
    assert ensure[0][2] is not None, "ensure_resource was called UNBOUNDED"
    assert ensure[0][2] == infra.git_resource_provisioning_timeout_seconds()


# ---------------------------------------------------------------------------
# (iv) a failing git operation never reports failure_reason: none
# ---------------------------------------------------------------------------
def test_failing_git_operation_names_a_failure_reason(tmp_path, monkeypatch):
    tool = GitInfoTool(
        operation="status",
        session_permissions={"git": "read"},
        effective_permissions={"git": "read"},
    )
    object.__setattr__(tool, "_resolved_workspace_path", str(tmp_path))
    object.__setattr__(tool, "_resolved_workspace_id", WS)
    monkeypatch.setattr(tool, "_use_container_mode", lambda: False)
    monkeypatch.setattr(tool, "_validate_repo_root", lambda repo_root: None)
    _write_ws_config(tmp_path, monkeypatch, allow_host=True)

    # non-zero exit
    monkeypatch.setattr(tool, "_run_git_raw", lambda *a, **k: (1, "", "fatal: nope"))
    out = tool._run_git(tmp_path, ["status"])
    assert out.startswith("Git command failed (exit code 1)")
    assert tool._last_failure_reason == "git_exit_nonzero"
    assert "failure_reason: none" not in tool._with_mode(out)

    # git binary missing
    tool._last_failure_reason = None

    def _missing(*a, **k):
        raise FileNotFoundError("git")

    monkeypatch.setattr(tool, "_run_git_raw", _missing)
    out2 = tool._run_git(tmp_path, ["status"])
    assert out2.startswith("Git command not found")
    assert tool._last_failure_reason == "git_not_found"
    assert "failure_reason: none" not in tool._with_mode(out2)
