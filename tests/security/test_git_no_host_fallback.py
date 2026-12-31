"""Git execution must NEVER fall back to the host.

The ruled policy (this file pins it):

* The resource container is the ONLY execution path in container mode. When
  the container resource is degraded (``host_fallback``) or otherwise
  unavailable (``unavailable``), ``_run_git_raw`` REFUSES loudly with a
  ``RuntimeError`` naming the container layer -- even when the workspace
  ceiling ALLOWS host resources.  The hardened host backend never runs, so a
  broken container can never silently bypass the container QA gate / hooks.
* The refusal names the RESOURCE layer only: the host ceiling
  (``allow_host_resources``) is never consulted, so the same call refuses with
  the same wording whether the workspace allows host resources or not.
* ``execution_mode`` therefore reports only what actually ran: ``containerized``
  (the resource container), ``host`` (host mode SELECTED by config/catalog, not
  a fallback) or ``unavailable`` (this refusal).
* The container-status route no longer projects a host-execution event, and
  the writer that produced it is gone (``web_ui.backend.server`` no longer
  exposes ``_host_execution_json``).
* Host-only execution (container mode inactive) remains gated on the workspace
  ``allow_host_resources`` kill-switch and never records a host-fallback event.
* The ``allow_host_fallback`` parameter has been dropped from the internal
  git execution helpers.

These tests are mock-based: no real git binary or docker daemon required.
"""

import inspect
import json

import pytest

from tools.git_info_tool import GitInfoTool
from tools.git_write_tool import GitWriteTool


WS = "test-ws"


class _FakeEnsureManager:
    """Manager fake exposing ensure_resource + exec for mode routing."""

    def __init__(self, result):
        self.result = result
        self.calls = []

    def ensure_resource(self, name, timeout_seconds=None):
        self.calls.append(("ensure_resource", name, timeout_seconds))
        return self.result

    def exec(self, command, **kwargs):
        self.calls.append(("exec", command, kwargs))
        return {"exit_code": 0, "stdout": "ok", "stderr": ""}


class _HostCallRecorder:
    """Records calls to ``_exec_host_raw`` (must never run in these tests)."""

    def __init__(self):
        self.calls = []

    def __call__(self, repo_root, args, timeout=30, **kwargs):
        self.calls.append((str(repo_root), list(args)))
        return (0, "ok\n", "")


def _container_tool(tmp_path, operation="commit"):
    tool_cls = (
        GitWriteTool
        if operation
        in ("commit", "stage", "unstage", "init", "clone", "branch_create", "checkout")
        else GitInfoTool
    )
    tool = tool_cls(
        operation=operation,
        message="x",
        session_permissions={"git": "write"},
        effective_permissions={"git": "write"},
    )
    object.__setattr__(tool, "_resolved_workspace_path", str(tmp_path))
    object.__setattr__(tool, "_resolved_workspace_id", WS)
    return tool


def _host_tool(tmp_path, monkeypatch, *, allow_host):
    """Tool whose git mode resolves to host (container mode inactive)."""
    tool = GitInfoTool(
        operation="status",
        session_permissions={"git": "read"},
        effective_permissions={"git": "read"},
    )
    object.__setattr__(tool, "_resolved_workspace_path", str(tmp_path))
    object.__setattr__(tool, "_resolved_workspace_id", WS)
    monkeypatch.setattr(tool, "_use_container_mode", lambda: False)
    _write_workspace_config(tmp_path, monkeypatch, allow_host)
    return tool


def _write_workspace_config(tmp_path, monkeypatch, allow_host):
    vault = tmp_path / "vault"
    cfg_dir = vault / "workspaces" / WS
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.json").write_text(
        json.dumps({"allow_host_resources": allow_host}), encoding="utf-8"
    )
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(vault))


def _host_event_log(tmp_path):
    return (
        tmp_path
        / "vault"
        / "workspaces"
        / WS
        / "resources"
        / "git.host_execution.jsonl"
    )


def _degraded_result(mode, failure_reason=None):
    """An ensure_resource result that cannot run git in the container."""
    result = {
        "mode": mode,
        "container_id": None,
        "status": None,
        "image": None,
        "detail": (
            "resource image unavailable"
            if mode == "host_fallback"
            else "container resources disabled/denied"
        ),
    }
    if failure_reason is not None:
        result["failure_reason"] = failure_reason
    return result


def _degraded_tool(tmp_path, monkeypatch, mode, operation="status", allow_host=True):
    """A container-mode tool wired to a degraded fake resource manager."""
    _write_workspace_config(tmp_path, monkeypatch, allow_host=allow_host)
    manager = _FakeEnsureManager(_degraded_result(mode))
    tool = _container_tool(tmp_path, operation=operation)
    object.__setattr__(tool, "_resource_manager", manager)
    host = _HostCallRecorder()
    monkeypatch.setattr(tool, "_exec_host_raw", host)
    return tool, manager, host


# ---------------------------------------------------------------------------
# (a) container degraded/unavailable + host ALLOWED -> refused, host never runs
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("operation", ["status", "commit"])
@pytest.mark.parametrize(
    "mode",
    ["host_fallback", "unavailable"],
    ids=["degraded", "unavailable"],
)
def test_container_unavailable_refuses_even_when_host_allowed(
    tmp_path, monkeypatch, mode, operation
):
    """A degraded/unavailable container resource REFUSES -- there is no host
    fallback, not even with ``allow_host_resources: true``.

    The refusal names the resource layer and its detail; the hardened host
    backend never runs and the container is never exec'd.
    """
    tool, manager, host = _degraded_tool(
        tmp_path, monkeypatch, mode, operation=operation, allow_host=True
    )

    args = ["commit", "-m", "x"] if operation == "commit" else ["status"]
    with pytest.raises(
        RuntimeError, match="containerized git execution unavailable"
    ) as excinfo:
        tool._run_git_raw(tmp_path, args)

    message = str(excinfo.value)
    assert tool._resource_manager.result["detail"] in message
    # The host backend never ran and the container was never exec'd.
    assert host.calls == []
    assert not [c for c in manager.calls if c[0] == "exec"]
    # The refusal does not ride on the host port: the ceiling is not named.
    assert "allow_host_resources" not in message
    # execution_mode says what actually happened: nothing ran.
    assert tool._last_execution_mode == "unavailable"
    assert tool._last_failure_reason
    assert "execution_mode: host" not in tool._with_mode("x")
    # No host-execution event is ever recorded.
    assert not _host_event_log(tmp_path).exists()


@pytest.mark.parametrize(
    "mode",
    ["host_fallback", "unavailable"],
    ids=["degraded", "unavailable"],
)
def test_refusal_wording_ignores_the_host_ceiling(tmp_path, monkeypatch, mode):
    """The host ceiling is NOT consulted: the refusal is identical either way."""
    messages = {}
    for allow_host in (True, False):
        tool, _manager, host = _degraded_tool(
            tmp_path, monkeypatch, mode, operation="status", allow_host=allow_host
        )
        with pytest.raises(RuntimeError) as excinfo:
            tool._run_git_raw(tmp_path, ["status"])
        messages[allow_host] = str(excinfo.value)
        assert host.calls == []
    assert messages[True] == messages[False]


def test_refusal_names_the_failure_reason(tmp_path, monkeypatch):
    """A named failure_reason from the resource layer reaches the refusal."""
    _write_workspace_config(tmp_path, monkeypatch, allow_host=True)
    manager = _FakeEnsureManager(
        _degraded_result("host_fallback", failure_reason="build_failed")
    )
    tool = _container_tool(tmp_path, operation="status")
    object.__setattr__(tool, "_resource_manager", manager)
    host = _HostCallRecorder()
    monkeypatch.setattr(tool, "_exec_host_raw", host)

    with pytest.raises(
        RuntimeError, match="containerized git execution unavailable"
    ) as excinfo:
        tool._run_git_raw(tmp_path, ["status"])

    assert str(excinfo.value).endswith("(failure_reason: build_failed)")
    assert tool._last_failure_reason == "build_failed"
    assert host.calls == []


def test_refusal_without_a_manager_reason_still_names_one(tmp_path, monkeypatch):
    """A degrading resource with NO failure_reason still never reports 'none'."""
    tool, _manager, host = _degraded_tool(
        tmp_path, monkeypatch, "host_fallback", operation="status", allow_host=True
    )

    with pytest.raises(RuntimeError, match="containerized git execution unavailable"):
        tool._run_git_raw(tmp_path, ["status"])

    assert tool._last_failure_reason == "container_unavailable"
    assert "failure_reason: none" not in tool._with_mode("x")
    assert host.calls == []


# ---------------------------------------------------------------------------
# (b) host-only mode: kill-switch round-trip
# ---------------------------------------------------------------------------
def test_host_mode_kill_switch_round_trip(tmp_path, monkeypatch):
    """Host-only execution is gated: OFF denies, ON runs -- no fallback event."""
    # (1) kill-switch OFF -> denied, no host exec, no event.
    tool = _host_tool(tmp_path, monkeypatch, allow_host=False)
    host = _HostCallRecorder()
    monkeypatch.setattr(tool, "_exec_host_raw", host)
    with pytest.raises(RuntimeError, match="allow_host_resources"):
        tool._run_git_raw(tmp_path, ["status"])
    assert host.calls == []
    assert not _host_event_log(tmp_path).exists()

    # (2) kill-switch ON -> host exec runs, still no fallback event.
    tool2 = _host_tool(tmp_path, monkeypatch, allow_host=True)
    host2 = _HostCallRecorder()
    monkeypatch.setattr(tool2, "_exec_host_raw", host2)
    tool2._run_git_raw(tmp_path, ["status"])
    assert len(host2.calls) == 1
    assert not _host_event_log(tmp_path).exists()


# ---------------------------------------------------------------------------
# (c) the route-side host-execution projection is gone
# ---------------------------------------------------------------------------
def test_route_side_host_execution_projection_is_gone():
    """The writer that produced host-execution events was removed."""
    import web_ui.backend.server as server_mod

    assert not hasattr(server_mod, "_host_execution_json")


# ---------------------------------------------------------------------------
# (d) internal helpers drop the allow_host_fallback parameter
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "cls,method",
    [
        (GitInfoTool, "_run_git"),
        (GitInfoTool, "_run_git_raw"),
        (GitWriteTool, "_git_add"),
    ],
)
def test_internal_helpers_drop_allow_host_fallback(cls, method):
    """The container-mandatory flag is gone from the git execution helpers."""
    params = inspect.signature(getattr(cls, method)).parameters
    assert "allow_host_fallback" not in params
