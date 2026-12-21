"""
test_edge2_change4_remove_precedence_override.py — Edge 2, Change 4.

Change 4 removes the in-memory precedence override in
``security.security_gate.get_effective_permissions``: the disk-dispatch
condition used to be ``workspace_permissions is None and session_id is not
None and workspace_id is not None``; the leading ``workspace_permissions is
None and`` conjunct is deleted, so a disk read is now authoritative whenever
BOTH ids are supplied — even when a divergent in-memory
``workspace_permissions`` dict is passed alongside them.

Contract proven here (all by OUTPUT of ``get_effective_permissions``):

1. ids + non-None ``workspace_permissions`` (divergent) -> the DISK result
   wins (the removed override no longer applies).
2. no ids + explicit ``workspace_permissions`` -> the in-memory value is
   honoured exactly as before.
3. ids + ``workspace_permissions=None`` -> the disk result (pre-existing disk
   behaviour, unchanged).
4. The module-level fail-closed sentinels still exist on
   ``security.security_gate`` AND ``web_ui.backend.config_manager`` still
   imports them (the shared fail-closed shape must not drift).
5. RED-by-output direction proof: with both ids supplied the OUTPUT is
   invariant to the in-memory ``workspace_permissions`` argument — the exact
   property the removed override violated.

The ``hermetic_vault`` fixture (tests/conftest.py) monkeypatches
``thoughtmachine.vault.vault_root()`` to a temp vault, which the gate's lazy
``import thoughtmachine.vault`` picks up (same module object).
"""

import json
from pathlib import Path

from thoughtmachine.permission_store import write_session_permissions
from thoughtmachine.security import SessionPermissions
from thoughtmachine.workspace_capabilities import WorkspaceCapabilities
from security.security_gate import get_effective_permissions

# Fully-permissive workspace capabilities (all-True defaults) — used so the
# merge never downgrades beyond what the disk ceiling/grants dictate.
_FULL_CAPS = WorkspaceCapabilities()

# The fail-closed shape of ``_DISK_FAIL_CLOSED_SESSION.model_dump()``: all ten
# catalog resources, every one denying.
#
# SUPERSEDES the nine-key legacy scalar literal (``container: False``,
# ``network: "banned"``, ... and no ``ee_solver``).  This is the SESSION MODEL
# dump, not an effective profile: ``container`` (``{use: deny}``) and
# ``ee_solver`` (``{use: deny}``) are entry maps because those two fields are
# normalised on input, while the other eight fields keep the legacy deny token
# the sentinel was constructed with.  Both shapes deny every entry of the
# resource when read through ``normalize_session_grant``.
ALL_BANNED = {
    "container": {"use": "deny"},
    "network": "banned",
    "filesystem": "banned",
    "git": "banned",
    "mcp": "banned",
    "host_bash": "banned",
    "ci": "banned",
    "visual": "banned",
    "credential": "banned",
    "ee_solver": {"use": "deny"},
}

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_config(vault, ws_id, permissions):
    """Write a workspace config.json with an explicit permission ceiling."""
    ws_dir = vault / "workspaces" / ws_id
    ws_dir.mkdir(parents=True, exist_ok=True)
    (ws_dir / "config.json").write_text(
        json.dumps({"purpose": "coding", "permissions": permissions})
    )


def test_disk_ids_win_over_populated_workspace_permissions(hermetic_vault):
    """(1) With BOTH ids supplied the disk read is authoritative even when a
    non-None ``workspace_permissions`` is passed: the stored grant + ceiling
    (write) win, not the divergent in-memory dict (read)."""
    ws_id, sid = "ws-e2c4-a", "sess-1"
    write_session_permissions(
        hermetic_vault, ws_id, sid,
        {"filesystem": "write", "git": "write"},
    )
    _write_config(
        hermetic_vault, ws_id,
        {"filesystem": "write", "git": "write"},
    )

    eff = get_effective_permissions(
        SessionPermissions(),  # ignored in disk mode
        _FULL_CAPS,
        {"filesystem": "read", "git": "read"},  # divergent — must be ignored
        session_id=sid,
        workspace_id=ws_id,
    )
    # The effective profile is an ENTRY MAP per resource; the stored legacy
    # ``write`` grants migrate on read and never widen (``git:push`` denies).
    assert eff["filesystem"] == {"read": "allow", "write": "allow"}  # disk wins
    assert eff["git"] == {
        "read": "allow",
        "commit_on_feature_branches": "allow",
        "commit_all_branches": "allow",
        "push": "deny",
    }
    assert eff["container"] == {"use": "deny"}
    assert eff["network"] == {"use": "deny"}
    assert eff["mcp"] == {"connect": "deny", "call": "deny"}
    assert eff["host_bash"] == {"use": "deny"}


def test_no_ids_honours_explicit_workspace_permissions(hermetic_vault):
    """(2) With NO ids the in-memory path is UNCHANGED: the supplied ceiling
    governs the supplied session profile."""
    eff = get_effective_permissions(
        SessionPermissions(filesystem="write", git="write"),
        _FULL_CAPS,
        # the ceiling is BINARY: False denies the grain, True permits it (the
        # session grant then stands untouched)
        {"filesystem": False, "git": True},
    )
    assert eff["filesystem"] == {"read": "deny", "write": "deny"}
    assert eff["git"] == {
        "read": "allow",
        "commit_on_feature_branches": "allow",
        "commit_all_branches": "allow",
        "push": "deny",
    }
    assert eff["container"] == {"use": "deny"}


def test_ids_with_none_workspace_permissions_use_disk(hermetic_vault):
    """(3) The pre-existing disk-mode input (both ids, workspace_permissions
    None) is unchanged: the disk grant + ceiling are used."""
    ws_id, sid = "ws-e2c4-c", "sess-1"
    write_session_permissions(
        hermetic_vault, ws_id, sid,
        {"filesystem": "write", "git": "write"},
    )
    _write_config(
        hermetic_vault, ws_id,
        {"filesystem": "write", "git": "write"},
    )
    eff = get_effective_permissions(
        SessionPermissions(),
        _FULL_CAPS,
        None,
        session_id=sid,
        workspace_id=ws_id,
    )
    assert eff["filesystem"] == {"read": "allow", "write": "allow"}
    assert eff["git"] == {
        "read": "allow",
        "commit_on_feature_branches": "allow",
        "commit_all_branches": "allow",
        "push": "deny",
    }


def test_fail_closed_sentinels_intact_and_still_imported():
    """(4) The module-level fail-closed sentinels survive the change unchanged in
    shape (now including the ``mcp`` ban added by the B5 consistency fix), and
    ``web_ui.backend.config_manager`` still imports both of them from the gate
    (the shared fail-closed shape must not drift)."""
    import security.security_gate as gate

    assert isinstance(gate._DISK_FAIL_CLOSED_SESSION, SessionPermissions)
    assert gate._DISK_FAIL_CLOSED_SESSION.model_dump() == ALL_BANNED
    assert gate._DISK_FAIL_CLOSED_CEILING == {
        "filesystem": False,
        "container": False,
        "host_bash": False,
        "git": False,
        "network": False,
        "mcp": False,
        "ci": False,
        "visual": False,
        "credential": False,
        "ee_solver": False,
    }

    # config_manager must still import both sentinels from security.security_gate
    # (read the source directly — no heavy web-app import needed).
    cm_src = (
        _REPO_ROOT / "web_ui" / "backend" / "config_manager.py"
    ).read_text(encoding="utf-8")
    assert "from security.security_gate import" in cm_src
    assert "_DISK_FAIL_CLOSED_CEILING" in cm_src
    assert "_DISK_FAIL_CLOSED_SESSION" in cm_src


def test_output_invariant_to_workspace_permissions_when_ids_supplied(hermetic_vault):
    """(5) RED-by-output direction proof: with both ids supplied the OUTPUT of
    ``get_effective_permissions`` is INVARIANT to the in-memory
    ``workspace_permissions`` argument.  Passing a divergent ceiling (read — the
    opposite of the disk write grant/ceiling) yields the SAME disk result as
    passing None.  Under the removed override the two would have differed
    (read vs write), which is exactly the regression Change 4 fixes."""
    ws_id, sid = "ws-e2c4-e", "sess-1"
    write_session_permissions(
        hermetic_vault, ws_id, sid,
        {"filesystem": "write", "git": "write"},
    )
    _write_config(
        hermetic_vault, ws_id,
        {"filesystem": "write", "git": "write"},
    )

    with_none = get_effective_permissions(
        SessionPermissions(), _FULL_CAPS, None,
        session_id=sid, workspace_id=ws_id,
    )
    with_override = get_effective_permissions(
        SessionPermissions(), _FULL_CAPS,
        {"filesystem": "read", "git": "read"},
        session_id=sid, workspace_id=ws_id,
    )

    assert with_none == with_override  # output no longer depends on the arg
    assert with_override["filesystem"] == {
        "read": "allow",
        "write": "allow",
    }  # disk wins, not "read"
    assert with_none["filesystem"] == {"read": "allow", "write": "allow"}
