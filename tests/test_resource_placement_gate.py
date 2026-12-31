"""Receipts for resource placement, slice 1b — placement governs at the gate.

``security/resource_placement.py::placement_decision`` is the ONE placement
decision; these tests pin that the security gate CONSULTS it, so a resource's
stored placement governs EVERY tool call that belongs to that resource before
the tool body runs.

The acceptance rows:

* (a) a resource stored ``disabled`` refuses at the gate, naming the placement
  layer, for every tool of that resource (resolved from the tool's required
  categories OR from the existing catalogue's ``tools`` list);
* (b) a HOST-placed resource in a workspace whose ``allow_host_resources`` is
  not ``true`` refuses at the gate, naming the operator kill-switch layer;
* (c) with NO stored ``resource_placement`` key the gate behaves exactly as it
  did before -- including the untouched wording of the refusals that ALREADY
  exist (host_bash / ee_solver host-execution switch);
* (d) a garbled / widening stored value, or a placement setting that is not an
  object at all, refuses and names what it found (never default-to-allow);
* (e) a tool that resolves to no resource at all, and a display-only resource,
  keep today's path.
"""

from __future__ import annotations

import json

from security.resource_placement import LAYER_KILL_SWITCH, LAYER_PLACEMENT
from security.security_gate import _CeilingAnnotatedDict, check_required_categories

WS = "placement-ws"


def _write_config(tmp_path, monkeypatch, config):
    """Write ``<vault>/workspaces/<WS>/config.json`` and point the vault at it."""
    vault = tmp_path / "vault"
    ws_dir = vault / "workspaces" / WS
    ws_dir.mkdir(parents=True, exist_ok=True)
    (ws_dir / "config.json").write_text(json.dumps(config), encoding="utf-8")
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(vault))
    return vault


def _eff(grants=None):
    """The effective-permission mapping the gate reads (all-allow by default)."""
    return _CeilingAnnotatedDict(
        grants
        if grants is not None
        else {
            "filesystem": {"read": "allow", "write": "allow"},
            "git": {"read": "allow"},
            "container": {"use": "allow"},
            "host_bash": {"use": "allow"},
            "ee_solver": {"use": "allow"},
            "ci": {"read": "allow"},
            "visual": {"view": "allow"},
        }
    )


def _gate(required, tool_name, effective=None, workspace_id=WS):
    return check_required_categories(
        required,
        _eff(effective),
        tool_name,
        {"probe": True},
        "placement probe",
        workspace_id=workspace_id,
    )


# ---------------------------------------------------------------------------
# (a) stored placement 'disabled' -> refused at the gate, placement layer
# ---------------------------------------------------------------------------
def test_disabled_filesystem_write_refuses_at_gate_naming_placement_layer(
    tmp_path, monkeypatch
):
    _write_config(
        tmp_path,
        monkeypatch,
        {"resource_placement": {"filesystem": "disabled"}},
    )
    ok, msg = _gate(["filesystem:write"], "file_editor")
    assert ok is False
    assert "disabled" in msg
    assert f"layer: {LAYER_PLACEMENT}" in msg


def test_disabled_filesystem_read_refuses_at_gate_naming_placement_layer(
    tmp_path, monkeypatch
):
    _write_config(
        tmp_path,
        monkeypatch,
        {"resource_placement": {"filesystem": "disabled"}},
    )
    ok, msg = _gate(["filesystem:read"], "read_file")
    assert ok is False
    assert "disabled" in msg
    assert f"layer: {LAYER_PLACEMENT}" in msg


def test_disabled_git_refuses_git_read_resolved_from_the_catalogue(
    tmp_path, monkeypatch
):
    """``git_read`` declares NO required category; the resource comes from the
    existing catalogue's ``tools`` list (no second table)."""
    _write_config(
        tmp_path,
        monkeypatch,
        {"resource_placement": {"git": "disabled"}},
    )
    ok, msg = _gate([], "git_read")
    assert ok is False
    assert "'git' is 'disabled'" in msg
    assert f"layer: {LAYER_PLACEMENT}" in msg


def test_disabled_container_refuses_docker_code_runner_whose_primary_is_filesystem(
    tmp_path, monkeypatch
):
    """``DockerCodeRunner`` requires ``filesystem:write`` AND ``container:use``:
    the call belongs to BOTH, so disabling ``container`` must stop it even
    though ``filesystem`` resolves first."""
    _write_config(
        tmp_path,
        monkeypatch,
        {"resource_placement": {"container": "disabled"}},
    )
    ok, msg = _gate(
        ["filesystem:write", "container:use"], "docker_code_runner"
    )
    assert ok is False
    assert "'container' is 'disabled'" in msg
    assert f"layer: {LAYER_PLACEMENT}" in msg


def test_disabled_container_refuses_visual_tool_beside_its_visual_grant(
    tmp_path, monkeypatch
):
    _write_config(
        tmp_path,
        monkeypatch,
        {"resource_placement": {"container": "disabled"}},
    )
    ok, msg = _gate(
        ["visual:view", "container:use", "filesystem:write"], "VisualTool"
    )
    assert ok is False
    assert "'container' is 'disabled'" in msg


def test_disabled_git_refuses_git_write_resolved_from_the_catalogue(
    tmp_path, monkeypatch
):
    _write_config(
        tmp_path,
        monkeypatch,
        {"resource_placement": {"git": "disabled"}},
    )
    ok, msg = _gate([], "git_write")
    assert ok is False
    assert "'git' is 'disabled'" in msg


# ---------------------------------------------------------------------------
# (b) host placement + operator kill switch OFF -> kill-switch layer
# ---------------------------------------------------------------------------
def test_host_placed_resource_with_kill_switch_off_refuses_naming_kill_switch(
    tmp_path, monkeypatch
):
    """``ci`` declares ``placement: host``; the stored setting pins it and the
    workspace switch is OFF, so the kill switch is the layer that refuses."""
    _write_config(
        tmp_path,
        monkeypatch,
        {"resource_placement": {"ci": "host"}, "allow_host_resources": False},
    )
    ok, msg = _gate(["ci:read"], "ci_read")
    assert ok is False
    assert "allow_host_resources" in msg
    assert f"layer: {LAYER_KILL_SWITCH}" in msg


def test_host_placed_resource_with_switch_absent_refuses_fail_closed(
    tmp_path, monkeypatch
):
    """An absent switch is not ``true``: the kill switch still refuses."""
    _write_config(
        tmp_path,
        monkeypatch,
        {"resource_placement": {"ci": "host"}},
    )
    ok, msg = _gate(["ci:read"], "ci_read")
    assert ok is False
    assert f"layer: {LAYER_KILL_SWITCH}" in msg


def test_host_placed_resource_with_kill_switch_on_is_allowed(tmp_path, monkeypatch):
    """The paired receipt: with the switch ON the same call passes the gate."""
    _write_config(
        tmp_path,
        monkeypatch,
        {"resource_placement": {"ci": "host"}, "allow_host_resources": True},
    )
    ok, msg = _gate(["ci:read"], "ci_read")
    assert (ok, msg) == (True, "")


# ---------------------------------------------------------------------------
# (c) no stored resource_placement key -> today's behaviour, verbatim
# ---------------------------------------------------------------------------
def test_no_stored_placement_key_keeps_todays_behaviour_for_every_resource(
    tmp_path, monkeypatch
):
    _write_config(tmp_path, monkeypatch, {})
    for required, tool_name in (
        (["filesystem:write"], "file_editor"),
        (["filesystem:read"], "read_file"),
        (["container:use"], "container_start"),
        (["visual:view"], "VisualTool"),
        (["ci:read"], "ci_read"),
        ([], "git_read"),
        ([], "git_write"),
    ):
        assert _gate(required, tool_name) == (True, ""), tool_name


def test_no_stored_placement_key_leaves_existing_host_switch_wording_untouched(
    tmp_path, monkeypatch
):
    """host_bash / ee_solver ALREADY refuse when the switch is off; that
    wording is not rewritten by the placement hook."""
    _write_config(tmp_path, monkeypatch, {})
    ok, msg = _gate(["host_bash:use"], "host_bash")
    assert ok is False
    assert msg == (
        "Permission denied: Tool requires host_bash:use, host_bash:use refused: "
        "host execution is disabled for this workspace (allow_host_resources=false)."
    )
    assert "layer:" not in msg

    ok, msg = _gate(["ee_solver:use"], "host_solver")
    assert ok is False
    assert msg == (
        "Permission denied: Tool requires ee_solver:use, ee_solver:use refused: "
        "host execution is disabled for this workspace (allow_host_resources=false)."
    )
    assert "layer:" not in msg


def test_placement_of_another_resource_does_not_touch_this_one(
    tmp_path, monkeypatch
):
    _write_config(
        tmp_path,
        monkeypatch,
        {"resource_placement": {"git": "disabled"}},
    )
    assert _gate(["filesystem:write"], "file_editor") == (True, "")
    assert _gate(["container:use"], "container_start") == (True, "")


# ---------------------------------------------------------------------------
# (d) garbled / widening value, or a non-object setting -> refuse, named
# ---------------------------------------------------------------------------
def test_garbled_stored_placement_value_refuses_naming_the_value(
    tmp_path, monkeypatch
):
    _write_config(
        tmp_path,
        monkeypatch,
        {"resource_placement": {"filesystem": "garbled"}},
    )
    ok, msg = _gate(["filesystem:write"], "file_editor")
    assert ok is False
    assert "'garbled'" in msg
    assert f"layer: {LAYER_PLACEMENT}" in msg


def test_widening_stored_placement_value_refuses_naming_the_value(
    tmp_path, monkeypatch
):
    """``filesystem`` declares ``container``; storing ``host`` has no
    implementation and must refuse rather than run anywhere."""
    _write_config(
        tmp_path,
        monkeypatch,
        {"resource_placement": {"filesystem": "host"}},
    )
    ok, msg = _gate(["filesystem:write"], "file_editor")
    assert ok is False
    assert "'host'" in msg
    assert f"layer: {LAYER_PLACEMENT}" in msg


def test_non_object_placement_setting_refuses_naming_the_key(tmp_path, monkeypatch):
    _write_config(tmp_path, monkeypatch, {"resource_placement": "host"})
    ok, msg = _gate(["filesystem:write"], "file_editor")
    assert ok is False
    assert "resource_placement" in msg
    assert "not an object mapping resource name" in msg
    assert f"layer: {LAYER_PLACEMENT}" in msg


# ---------------------------------------------------------------------------
# (e) no resource / display-only resource -> today's path
# ---------------------------------------------------------------------------
def test_tool_with_no_resource_keeps_todays_path_even_with_a_garbled_setting(
    tmp_path, monkeypatch
):
    """A tool that belongs to NO resource is not governed by placement: the
    setting is not even consulted (today's path, unchanged)."""
    _write_config(tmp_path, monkeypatch, {"resource_placement": "garbled-map"})
    assert _gate([], "DateTimeTool") == (True, "")
    assert _gate([], "Thought") == (True, "")


def test_display_only_resource_keeps_todays_path(tmp_path, monkeypatch):
    """``tty`` is display-only: it carries no placement, so the gate answers
    with the historical vocabulary refusal, NOT a placement refusal."""
    _write_config(
        tmp_path,
        monkeypatch,
        {"resource_placement": {"filesystem": "disabled"}},
    )
    ok, msg = _gate(["tty:use"], "tty_probe")
    assert ok is False
    assert msg == "Permission denied: Unknown category 'tty' required by tool."
    assert "layer:" not in msg
