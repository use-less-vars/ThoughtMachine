"""Per-session permission persistence across a simulated server restart (Gap B).

Runtime ``session_permissions`` grants are persisted as a **sidecar file**, not
in the session record: ``thoughtmachine.permission_store.write_session_permissions``
writes ``<vault>/workspaces/<ws>/sessions/<sid>/permissions.json`` and
``read_session_permissions`` reads it back (normalising legacy ``git_read`` /
``git_write`` grains and dropping non-catalog keys).  The session record itself
no longer carries a grants map -- ``create_session`` emits no
``session_permissions`` under ``metadata["session_config"]`` and there is no
``agent_config`` fallback on the write path.

The workspace permission ceiling is still re-applied *after* the raw sidecar
grants are read, via ``ConfigManager.resolve_effective_permissions`` (the
runtime order) and via the ``GET /api/workspace/{ws_id}/effective_permissions``
route (``workspace_routes.get_effective_permissions``).

The regression this suite guards: ``workspace_routes._load_session_permissions``
used to read only ``metadata["agent_config"]``, so after a restart
``GET /api/workspace/{ws_id}/effective_permissions`` fell back to safe defaults
even though the grants were on disk.  ``_load_session_permissions`` is now the
*legacy* fallback only (reached when the canonical sidecar read raises).

All session storage is redirected to the pytest ``tmp_path``; a "restart" is a
brand-new ``FileSystemSessionStore`` / ``SessionManager`` over the same
directories.
"""

import asyncio
import json

from session import store as session_store_mod
from session.store import FileSystemSessionStore
from thoughtmachine.permission_store import (
    read_session_permissions,
    session_grants_path,
    write_session_permissions,
)
from web_ui.backend import workspace_routes
from web_ui.backend.config_manager import ConfigManager
from web_ui.backend.session_manager import SessionManager

#: The canonical session-grant ENTRY MAP (design §4):
#: ``{resource: {entry: policy}}``, written LITERALLY (this is the design, never
#: a value read back from the code under test).  A grant that GRANTS is SPARSE
#: -- it names the entries it allows and an ABSENT entry is deny, so ``git``
#: carries no ``push`` entry and push is denied -- while a resource that grants
#: nothing is spelled as its explicit deny map.  This is the exact shape the
#: sidecar stores and reads back: no legacy level survives the round-trip.
GRANTS = {
    "container": {"use": "deny"},
    "network": {"use": "deny"},
    "filesystem": {"read": "allow", "write": "allow"},
    "git": {
        "read": "allow",
        "commit_on_feature_branches": "allow",
        "commit_all_branches": "allow",
    },
    "mcp": {"connect": "deny", "call": "deny"},
    "host_bash": {"use": "deny"},
}


def _make_store(tmp_path):
    return FileSystemSessionStore(
        sessions_dir=str(tmp_path / "sessions"),
        state_dir=str(tmp_path / "state"),
        enable_session_history_pruning=False,
    )


def _make_manager(tmp_path):
    store = _make_store(tmp_path)
    return store, SessionManager(session_store=store, config_manager=ConfigManager())


def _patch_store_factory(monkeypatch, tmp_path):
    """Point every no-arg ``FileSystemSessionStore()`` constructed inside
    ``workspace_routes`` / ``config_manager`` at the tmp_path store.

    Patches the class on BOTH the module object this file imported at
    collection time and the module currently registered under
    ``sys.modules["session.store"]``.  Integration fixtures (e.g. the
    contract-server hermetic bootstrap) purge ``session.store`` from
    ``sys.modules`` and re-import it without restoring the original, and
    ``workspace_routes._load_session_permissions`` resolves the class via a
    function-local ``from session.store import ...`` at call time, so it sees
    whichever module object is registered *then*.  Patching only the imported
    module leaves the real (default-dir) class in the live module, which
    silently resolves to the hermetic vault and returns None.
    """
    import sys as _sys

    store = _make_store(tmp_path)
    factory = lambda *a, **k: store
    monkeypatch.setattr(session_store_mod, "FileSystemSessionStore", factory)
    current = _sys.modules.get("session.store")
    if current is not None and current is not session_store_mod:
        monkeypatch.setattr(current, "FileSystemSessionStore", factory)
    return store


def _write_workspace_config(vault, ws_id, permissions):
    ws_dir = vault / "workspaces" / ws_id
    ws_dir.mkdir(parents=True, exist_ok=True)
    (ws_dir / "config.json").write_text(json.dumps({
        "purpose": "general",
        "permissions": permissions,
    }))


def _write_permissive_capabilities(vault, ws_id):
    """Seed a fully-permissive ``capabilities.json`` for the workspace.

    The capabilities merged into the effective profile are resolved by
    ``security.security_gate.get_workspace_capabilities``, which is fail-closed:
    with no capabilities file the workspace resolves to the deny-everything
    profile, so the boolean denials (``network: False``, ``git: False``) would
    replace the ``banned`` levels asserted here.  This test pins the *session /
    ceiling* axis, so the capability axis is kept neutral.
    """
    ws_dir = vault / "workspaces" / ws_id
    ws_dir.mkdir(parents=True, exist_ok=True)
    (ws_dir / "capabilities.json").write_text(json.dumps({
        "allow_network": True,
        "allow_docker": True,
        "filesystem_write": True,
        "git_available": True,
    }))


# ── Store round-trip (the runtime persistence path) ──────────────────────────


def test_session_permissions_survive_store_roundtrip(tmp_path):
    """Grants written to the sidecar persist across a store/manager restart."""
    vault = tmp_path / ".thoughtmachine"
    store1, manager = _make_manager(tmp_path)
    session_id, _ = manager.create_session(mode="agent")

    write_session_permissions(vault, "ws-1", session_id, GRANTS)
    assert session_grants_path(vault, "ws-1", session_id).exists()

    # The session record is NOT a grants holder: neither the canonical
    # session_config key nor the legacy agent_config key carries them.
    session = store1.load_session(session_id)
    assert session is not None
    assert "session_permissions" not in (session.metadata.get("session_config") or {})
    assert "agent_config" not in session.metadata

    # ── simulated restart: brand-new store + manager over the same dirs ──
    store2 = _make_store(tmp_path)
    manager2 = SessionManager(session_store=store2, config_manager=ConfigManager())
    loaded = manager2.load_session(session_id)
    assert loaded is not None

    # The sidecar is the source of truth and round-trips the full grants map.
    assert read_session_permissions(vault, "ws-1", session_id) == GRANTS


def test_session_permissions_roundtrip_with_ceiling_reapplication(
    tmp_path, monkeypatch, hermetic_vault
):
    """After restart the sidecar returns the raw saved grants while
    resolve_effective_permissions re-applies the workspace BINARY permission
    ceiling (the exact order the runtime follows)."""
    vault = hermetic_vault
    # The ceiling is binary (design §4): False DENIES the grain outright, True
    # permits it without widening the session's own grant.
    _write_workspace_config(
        vault, "ws-1", {"filesystem": False, "git": True}
    )
    grants = {
        "container": {"use": "deny"},
        "network": {"use": "deny"},
        # DENIED by the ceiling: the binary ceiling denies the RESOURCE, so
        # both of its entries are refused even though the grant allows them.
        "filesystem": {"read": "allow", "write": "allow"},
        # permitted by the ceiling: the ceiling never widens, so only the
        # entries the grant actually allows survive (no push).
        "git": {
            "read": "allow",
            "commit_on_feature_branches": "allow",
            "commit_all_branches": "allow",
        },
        "mcp": {"connect": "deny", "call": "deny"},
        "host_bash": {"use": "deny"},
    }
    store, manager = _make_manager(tmp_path)
    session_id, _ = manager.create_session(mode="agent")
    write_session_permissions(vault, "ws-1", session_id, grants)

    # ── simulated restart ──
    _patch_store_factory(monkeypatch, tmp_path)
    store2 = _make_store(tmp_path)
    manager2 = SessionManager(session_store=store2, config_manager=ConfigManager())
    loaded = manager2.load_session(session_id)
    assert loaded is not None

    # Raw sidecar grants are uncapped, and SPARSE: only the entries the grant
    # allowed are named (``git`` has no ``push`` entry).
    assert read_session_permissions(vault, "ws-1", session_id) == grants
    assert read_session_permissions(vault, "ws-1", session_id)["filesystem"] == {
        "read": "allow",
        "write": "allow",
    }

    # ...and the ceiling is re-applied by the runtime resolver, which returns
    # the COMPLETE entry map over all ten canonical resources.
    sp = ConfigManager.resolve_effective_permissions(
        None, session_id=session_id, workspace_id="ws-1"
    )
    assert sp == {
        "ci": {"read": "deny"},
        "container": {"use": "deny"},
        "credential": {"use": "deny"},
        "ee_solver": {"use": "deny"},
        # denied by the saved BINARY workspace ceiling: every entry refused
        "filesystem": {"read": "deny", "write": "deny"},
        # permitted ceiling never widens: exactly the granted entries survive
        "git": {
            "read": "allow",
            "commit_on_feature_branches": "allow",
            "commit_all_branches": "allow",
            "push": "deny",
        },
        "host_bash": {"use": "deny"},
        "mcp": {"connect": "deny", "call": "deny"},
        "network": {"use": "deny"},
        "visual": {"view": "deny"},
    }


# ── workspace_routes._load_session_permissions (the legacy fallback) ─────────


def test_load_session_permissions_reads_session_config(tmp_path, hermetic_vault):
    """The route helper reads the canonical permission sidecar (P1).

    The session record is no longer a grants holder; the grants live in
    ``<vault>/workspaces/<ws>/sessions/<sid>/permissions.json`` written by
    ``write_session_permissions``.
    """
    vault = hermetic_vault
    store, manager = _make_manager(tmp_path)
    session_id, _ = manager.create_session(mode="agent")
    write_session_permissions(vault, "ws-1", session_id, GRANTS)

    assert workspace_routes._load_session_permissions(session_id, "ws-1") == GRANTS


def test_load_session_permissions_missing_session_returns_none(tmp_path, hermetic_vault):
    """Unknown session id still yields None (route falls back to safe defaults)."""
    assert workspace_routes._load_session_permissions("does-not-exist", "ws-1") is None


# ── GET .../effective_permissions after restart ──────────────────────────────


def test_effective_permissions_restores_grants_after_restart(
    tmp_path, monkeypatch, hermetic_vault
):
    """Full route round-trip: grants saved before a restart are returned by the
    effective-permissions endpoint afterwards (not the safe defaults)."""
    vault = hermetic_vault
    # Permissive BINARY ceiling (design §4: ``True`` permits a resource without
    # widening the session's own grant) so the saved grants survive uncapped.
    _write_workspace_config(
        vault, "ws-1", {"filesystem": True, "git": True}
    )
    _write_permissive_capabilities(vault, "ws-1")
    store, manager = _make_manager(tmp_path)
    session_id, _ = manager.create_session(mode="agent")
    write_session_permissions(vault, "ws-1", session_id, GRANTS)

    # ── simulated restart: fresh store factory + hermetic workspace dirs ──
    _patch_store_factory(monkeypatch, tmp_path)
    monkeypatch.setattr(workspace_routes, "ensure_workspace_dirs", lambda ws_id: None)
    # No capabilities monkeypatch: the route resolves them through
    # ``security.security_gate.get_workspace_capabilities`` (fail-closed), so
    # the permissive ``capabilities.json`` written above is what the merge
    # sees.  Patching ``workspace_routes.load_workspace_capabilities`` here
    # would be inert and would silently re-introduce the deny-all capability
    # profile if it ever became live.

    result = asyncio.run(
        workspace_routes.get_effective_permissions("ws-1", session_id=session_id)
    )
    eff = result["effective_permissions"]
    # Pre-fix these would be the safe defaults (filesystem read-only, git
    # read-only, network/mcp/host_bash denied).
    assert eff == {
        "ci": {"read": "deny"},
        "container": {"use": "deny"},
        "credential": {"use": "deny"},
        "ee_solver": {"use": "deny"},
        "filesystem": {"read": "allow", "write": "allow"},
        "git": {
            "read": "allow",
            "commit_on_feature_branches": "allow",
            "commit_all_branches": "allow",
            "push": "deny",
        },
        "host_bash": {"use": "deny"},
        "mcp": {"connect": "deny", "call": "deny"},
        "network": {"use": "deny"},
        "visual": {"view": "deny"},
    }
