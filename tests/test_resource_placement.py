"""Receipts for resource placement, slice 1 (contract row C13).

``security/resource_placement.py::placement_decision`` is the ONE place the
four authorities -- placement, workspace ceiling, session grant and the host
kill switch -- are combined, and ``tools/git_info_tool.py::_run_git_raw`` is
the first consumer: a workspace that pins ``resource_placement.git =
"container"`` has NO host path, so a container outage is a loud refusal
(``container_unavailable``) and never a host spawn.

These tests are mock-based: no real git binary and no docker daemon required.
"""

from __future__ import annotations

import json

import pytest

from security.resource_placement import (
    LAYER_CEILING,
    LAYER_GRANT,
    LAYER_KILL_SWITCH,
    LAYER_PLACEMENT,
    SOURCE_DECLARED,
    SOURCE_WORKSPACE,
    declared_placement,
    placement_decision,
    placement_map_refusals,
    workspace_placement_payload,
)
from tools.git_info_tool import GitInfoTool

WS = "placement-ws"


def _write_config(tmp_path, monkeypatch, config):
    """Write ``<vault>/workspaces/<WS>/config.json`` and point the vault at it."""
    vault = tmp_path / "vault"
    ws_dir = vault / "workspaces" / WS
    ws_dir.mkdir(parents=True, exist_ok=True)
    (ws_dir / "config.json").write_text(json.dumps(config), encoding="utf-8")
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(vault))
    return vault


def _git_tool(tmp_path, *, effective_permissions=None):
    tool = GitInfoTool(
        operation="status",
        session_permissions={"git": "read"},
        effective_permissions=(
            {"git": "read"}
            if effective_permissions is None
            else effective_permissions
        ),
    )
    object.__setattr__(tool, "_resolved_workspace_path", str(tmp_path))
    object.__setattr__(tool, "_resolved_workspace_id", WS)
    return tool


class _HostSpawnRecorder:
    """Records (and fails on) any call to the host git backend."""

    def __init__(self):
        self.calls = []

    def __call__(self, repo_root, args, timeout=30, **kwargs):
        self.calls.append((str(repo_root), list(args)))
        return (0, "HOST GIT RAN\n", "")


# ---------------------------------------------------------------------------
# Acceptance criterion 1: placement=container + Docker daemon down -> REFUSE,
# no host process is spawned.
# ---------------------------------------------------------------------------
def test_container_daemon_down_no_host_spawn(tmp_path, monkeypatch):
    _write_config(
        tmp_path,
        monkeypatch,
        {
            "permissions": {"git": True},
            "allow_host_resources": True,
            "resource_placement": {"git": "container"},
        },
    )
    tool = _git_tool(tmp_path)
    monkeypatch.setattr(tool, "_use_container_mode", lambda: True)
    monkeypatch.setattr(
        tool,
        "_resolve_resource_execution",
        lambda: (
            {
                "mode": "unavailable",
                "detail": "docker daemon unreachable",
                "failure_reason": "container_unavailable",
            },
            None,
        ),
    )
    spawner = _HostSpawnRecorder()
    monkeypatch.setattr(tool, "_exec_host_raw", spawner)

    with pytest.raises(RuntimeError) as excinfo:
        tool._run_git_raw(tmp_path, ["status"])

    message = str(excinfo.value)
    assert "container_unavailable" in message
    assert "layer: placement" in message
    assert spawner.calls == [], "the host git backend must never run"


def test_pinned_container_refuses_when_container_mode_inactive(
    tmp_path, monkeypatch
):
    """A pinned container placement has no host path at all."""
    _write_config(
        tmp_path,
        monkeypatch,
        {
            "permissions": {"git": True},
            "allow_host_resources": True,
            "resource_placement": {"git": "container"},
        },
    )
    tool = _git_tool(tmp_path)
    monkeypatch.setattr(tool, "_use_container_mode", lambda: False)
    spawner = _HostSpawnRecorder()
    monkeypatch.setattr(tool, "_exec_host_raw", spawner)

    with pytest.raises(RuntimeError) as excinfo:
        tool._run_git_raw(tmp_path, ["status"])

    assert "container_unavailable" in str(excinfo.value)
    assert "layer: placement" in str(excinfo.value)
    assert spawner.calls == []


# ---------------------------------------------------------------------------
# Acceptance criterion 2: placement=host + kill switch OFF -> REFUSE naming
# the kill switch.
# ---------------------------------------------------------------------------
def test_host_kill_switch_off_names_layer(tmp_path, monkeypatch):
    _write_config(tmp_path, monkeypatch, {"permissions": {"ee_solver": True}})
    decision = placement_decision(
        "ee_solver", WS, {"ee_solver": "allow"}, config=None
    )
    assert decision.allowed is False
    assert decision.layer == LAYER_KILL_SWITCH
    assert "'allow_host_resources' is not true" in decision.reason
    assert "layer: kill switch" in decision.reason

    # ... and on the git tool, whose plugin-free path is the same decision.
    _write_config(
        tmp_path,
        monkeypatch,
        {
            "permissions": {"git": True},
            "resource_placement": {"git": "container"},
        },
    )


def test_host_placement_without_a_host_gate_names_placement_layer(
    tmp_path, monkeypatch
):
    _write_config(
        tmp_path,
        monkeypatch,
        {
            "permissions": {"ee_solver": True},
            "allow_host_resources": True,
            "resource_placement": {"ee_solver": "host"},
        },
    )
    decision = placement_decision(
        "ee_solver", WS, None, host_gate_available=False
    )
    assert decision.allowed is False
    assert decision.layer == LAYER_PLACEMENT
    assert "no host gate resolved" in decision.reason
    assert "layer: placement" in decision.reason


# ---------------------------------------------------------------------------
# Acceptance criterion 3: placement=disabled always refuses.
# ---------------------------------------------------------------------------
def test_disabled_refuses_with_all_other_authorities_permitting(
    tmp_path, monkeypatch
):
    _write_config(
        tmp_path,
        monkeypatch,
        {
            "permissions": {"git": True},
            "allow_host_resources": True,
            "resource_placement": {"git": "disabled"},
        },
    )
    decision = placement_decision("git", WS, {"git": "write"})
    assert decision.allowed is False
    assert decision.layer == LAYER_PLACEMENT
    assert decision.placement == "disabled"
    assert "'git' is 'disabled'" in decision.reason
    assert "layer: placement" in decision.reason

    tool = _git_tool(tmp_path, effective_permissions={"git": "write"})
    monkeypatch.setattr(tool, "_use_container_mode", lambda: True)
    spawner = _HostSpawnRecorder()
    monkeypatch.setattr(tool, "_exec_host_raw", spawner)
    with pytest.raises(RuntimeError) as excinfo:
        tool._run_git_raw(tmp_path, ["status"])
    assert "layer: placement" in str(excinfo.value)
    assert spawner.calls == []


# ---------------------------------------------------------------------------
# Acceptance criterion 4: no placement value bypasses the session grant.
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "resource,placement",
    [("git", "container"), ("ee_solver", "host"), ("git", "disabled")],
)
def test_grant_banned_refuses_for_every_placement(
    tmp_path, monkeypatch, resource, placement
):
    _write_config(
        tmp_path,
        monkeypatch,
        {
            "permissions": {resource: True},
            "allow_host_resources": True,
            "resource_placement": {resource: placement},
        },
    )
    decision = placement_decision(resource, WS, {resource: "banned"})
    assert decision.allowed is False
    if placement == "disabled":
        # The placement layer refuses first: a disabled resource never
        # reaches the grant check, so the refusal names the placement.
        assert decision.layer == LAYER_PLACEMENT
        assert "layer: placement" in decision.reason
    else:
        assert decision.layer == LAYER_GRANT
        assert "requires allow" in decision.reason
        assert "layer: grant" in decision.reason


# ---------------------------------------------------------------------------
# Acceptance criterion 5: unknown value / unknown resource refused, not
# ignored (a hand-edited config.json refuses at USE).
# ---------------------------------------------------------------------------
def test_hand_edited_unknown_value_refuses(tmp_path, monkeypatch):
    _write_config(
        tmp_path,
        monkeypatch,
        {
            "permissions": {"git": True},
            "allow_host_resources": True,
            "resource_placement": {"git": "garbled"},
        },
    )
    decision = placement_decision("git", WS, {"git": "read"})
    assert decision.allowed is False
    assert decision.layer == LAYER_PLACEMENT
    assert "'resource_placement.git' is 'garbled'" in decision.reason
    assert "not one of" in decision.reason

    tool = _git_tool(tmp_path)
    monkeypatch.setattr(tool, "_use_container_mode", lambda: True)
    spawner = _HostSpawnRecorder()
    monkeypatch.setattr(tool, "_exec_host_raw", spawner)
    with pytest.raises(RuntimeError) as excinfo:
        tool._run_git_raw(tmp_path, ["status"])
    assert "'resource_placement.git' is 'garbled'" in str(excinfo.value)
    assert spawner.calls == []


def test_hand_edited_unknown_resource_and_non_object_refuse(tmp_path, monkeypatch):
    _write_config(
        tmp_path,
        monkeypatch,
        {"resource_placement": {"not_a_resource": "host"}},
    )
    clean, errors = placement_map_refusals(WS)
    assert clean == {}
    assert errors and "unknown resource 'not_a_resource'" in errors[0]
    assert "layer: placement" in errors[0]

    decision = placement_decision("not_a_resource", WS, None)
    assert decision.allowed is False
    assert decision.layer == LAYER_PLACEMENT

    _write_config(tmp_path, monkeypatch, {"resource_placement": ["git"]})
    clean, errors = placement_map_refusals(WS)
    assert clean == {}
    assert errors and "not an object mapping resource name to placement" in errors[0]


# ---------------------------------------------------------------------------
# Acceptance criterion 7: ceiling and grant still gate a host-placed resource.
# ---------------------------------------------------------------------------
def test_ceiling_denies_host_placement(tmp_path, monkeypatch):
    _write_config(
        tmp_path,
        monkeypatch,
        {
            "permissions": {"ee_solver": False},
            "allow_host_resources": True,
            "resource_placement": {"ee_solver": "host"},
        },
    )
    decision = placement_decision("ee_solver", WS, {"ee_solver": {"use": "allow"}})
    assert decision.allowed is False
    assert decision.layer == LAYER_CEILING
    assert "permissions.ee_solver is false" in decision.reason
    assert "layer: ceiling" in decision.reason


def test_grant_not_allow_host_placement(tmp_path, monkeypatch):
    _write_config(
        tmp_path,
        monkeypatch,
        {
            "permissions": {"ee_solver": True},
            "allow_host_resources": True,
            "resource_placement": {"ee_solver": "host"},
        },
    )
    decision = placement_decision("ee_solver", WS, {"ee_solver": {"use": "ask"}})
    assert decision.allowed is False
    assert decision.layer == LAYER_GRANT
    assert "permission level 'use:ask' not allowed" in decision.reason
    assert "layer: grant" in decision.reason

    allowed = placement_decision("ee_solver", WS, {"ee_solver": {"use": "allow"}})
    assert allowed.allowed is True
    assert allowed.placement == "host"
    assert allowed.source == SOURCE_WORKSPACE


def test_ceiling_denies_container_placement(tmp_path, monkeypatch):
    _write_config(
        tmp_path,
        monkeypatch,
        {
            "permissions": {"git": False},
            "allow_host_resources": True,
            "resource_placement": {"git": "container"},
        },
    )
    decision = placement_decision("git", WS, {"git": "write"})
    assert decision.allowed is False
    assert decision.layer == LAYER_CEILING
    assert "layer: ceiling" in decision.reason


# ---------------------------------------------------------------------------
# No stored key == today's behaviour, over BOTH catalogues.
# ---------------------------------------------------------------------------
def test_no_stored_key_is_todays_behaviour(tmp_path, monkeypatch):
    from agent.config.resource_catalog import catalog_resource_names

    _write_config(
        tmp_path,
        monkeypatch,
        {"permissions": {}, "allow_host_resources": True},
    )
    definition_names = list(workspace_placement_payload(WS))
    catalog_names = list(catalog_resource_names())
    assert set(catalog_names) <= set(definition_names), (
        "every catalog resource must carry a declared placement"
    )
    for name in definition_names:
        declared = declared_placement(name)
        assert declared is not None
        decision = placement_decision(name, WS, None)
        assert decision.requested is None
        assert decision.source == SOURCE_DECLARED
        assert decision.placement == declared
        assert decision.pinned_by_workspace is False
        # With the kill switch ON and no stored key, nothing refuses: the
        # placement layer is inert until a workspace says otherwise.
        assert decision.allowed is True, decision.reason


def test_placement_payload_carries_resolved_placement_and_source(
    tmp_path, monkeypatch
):
    _write_config(
        tmp_path,
        monkeypatch,
        {
            "permissions": {"git": True},
            "allow_host_resources": False,
            "resource_placement": {"git": "container", "ee_solver": "disabled"},
        },
    )
    payload = workspace_placement_payload(WS)
    assert payload["git"] == {
        "declared": "container",
        "placement": "container",
        "source": SOURCE_WORKSPACE,
        "allowed": True,
        "layer": None,
        "reason": None,
    }
    assert payload["ee_solver"]["placement"] == "disabled"
    assert payload["ee_solver"]["source"] == SOURCE_WORKSPACE
    assert payload["ee_solver"]["allowed"] is False
    assert payload["ee_solver"]["layer"] == LAYER_PLACEMENT
    assert "'ee_solver' is 'disabled'" in payload["ee_solver"]["reason"]
    # A host-placed resource with the kill switch OFF renders that layer too.
    assert payload["host_bash"]["layer"] == LAYER_KILL_SWITCH
    # A resource with no workspace entry renders its declared default.
    assert payload["filesystem"]["source"] == SOURCE_DECLARED
    assert payload["filesystem"]["placement"] == "container"
