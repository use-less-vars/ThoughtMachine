"""
test_gate_contract.py — Trust-level contract tests for the security gate.

Extends the docker-level ``tests/docker/test_gate_contract.py`` with
additional trust assertions that verify the gate behaves correctly for
edge values not covered in the original parametrized matrix:

Gaps filled here:
  - filesystem="ask"   → "ro"   (ask is treated restrictively at config level)
  - Container config with invalid session values → safe defaults
  - filesystem="full"  → REJECTED (removed from the SessionPermissions
                                 vocabulary; no longer an admitted grant)

Also tests ``resolve_container_config()`` as the canonical reference for
container config derivation.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from security.security_gate import (
    ContainerConfigError,
    check_required_categories,
    get_effective_permissions,
    resolve_container_config,
)
from thoughtmachine.workspace_capabilities import WorkspaceCapabilities
from thoughtmachine.container_record import LIFECYCLE_PERSISTENT
from thoughtmachine.security import SessionPermissions


# ══════════════════════════════════════════════════════════════════════════
#  Helpers (mirror tests/docker/test_gate_contract.py)
# ══════════════════════════════════════════════════════════════════════════


def _make_session(
    network: str = "write",
    filesystem: str = "write",
    container: bool = True,
    git: str = "write",
    security: str = "write",
) -> SessionPermissions:
    return SessionPermissions(
        network=network,
        filesystem=filesystem,
        container=container,
        git=git,
        security=security,
    )


def _make_workspace(
    allow_network: bool = True,
    filesystem_write: bool = True,
    git_available: bool = True,
    allow_docker: bool = True,
) -> WorkspaceCapabilities:
    return WorkspaceCapabilities(
        allow_network=allow_network,
        filesystem_write=filesystem_write,
        git_available=git_available,
        allow_docker=allow_docker,
    )


def _expected_config(eff: dict) -> tuple[str, str]:
    """Compute expected (network_mode, workspace_mode) from an effective dict.

    SUPERSEDES the flat-scalar read (``eff["network"] == "write"``,
    ``eff["filesystem"] == "write"``): the effective profile now carries a
    COMPLETE entry map per resource -- ``network: {"use": <policy>}`` and
    ``filesystem: {"read": ..., "write": ...}``.  ``bridge`` / ``rw`` are
    granted only by an explicit ``allow`` on the entry that unlocks them
    (``network:use`` / ``filesystem:write``).  A legacy scalar is still read
    here so a hand-written legacy shape keeps working.
    """
    net = eff.get("network")
    if isinstance(net, dict):
        net = "allow" if net.get("use") == "allow" else "deny"
    network_mode = "bridge" if net in (True, "write", "allow") else "none"
    fs = eff.get("filesystem", "read")
    if isinstance(fs, dict):
        fs = "write" if fs.get("write") == "allow" else "read"
    workspace_mode = "rw" if fs in ("write", "full") else "ro"
    return network_mode, workspace_mode


# ══════════════════════════════════════════════════════════════════════════
#  Missing effective-permissions values
# ══════════════════════════════════════════════════════════════════════════


class TestEffectivePermissionsEdgeValues:
    """Cover values missing from the original parametrized matrix."""

    def test_filesystem_full(self):
        """filesystem='full' is rejected at construction (token removed).

        'full' was removed from the SessionPermissions vocabulary; 'write'
        is now the maximum filesystem grant.  The former "full passes
        through unchanged (highest level)" premise is dead and is replaced
        by a fail-closed rejection check."""
        with pytest.raises(ValidationError):
            _make_session(filesystem="full")

    def test_filesystem_full_workspace_denies_write_no_downgrade(self):
        """filesystem='full' is rejected before any workspace merge.

        The former "full is NOT downgraded by workspace write deny" premise
        died with the removal of the 'full' token (and 'write', the new max
        level, *is* downgraded to 'read' by a workspace write deny).  The
        token is now rejected at construction, so no merge is reached."""
        with pytest.raises(ValidationError):
            _make_session(filesystem="full")

    def test_filesystem_ask(self):
        """filesystem='ask' expands to the entry map ``{read: ask, write: deny}``.

        SUPERSEDES the policy-axis pair ``{"level": "read", "policy": "ask"}``
        (that shape is retired by the entry-policy model).  A legacy scalar
        ``"ask"`` names the prompt on the READ entry only; the WRITE entry the
        scalar never granted is an explicit ``deny`` -- the expansion never
        widens.
        """
        session = _make_session(filesystem="ask")
        workspace = _make_workspace(filesystem_write=True)
        eff = get_effective_permissions(session, workspace)
        assert eff["filesystem"] == {"read": "ask", "write": "deny"}

    def test_filesystem_ask_with_workspace_deny(self):
        """filesystem='ask' keeps ``read: ask`` when the workspace denies write."""
        session = _make_session(filesystem="ask")
        workspace = _make_workspace(filesystem_write=False)
        eff = get_effective_permissions(session, workspace)
        assert eff["filesystem"] == {"read": "ask", "write": "deny"}


# ══════════════════════════════════════════════════════════════════════════
#  Missing container-config translations
# ══════════════════════════════════════════════════════════════════════════


class TestContainerConfigEdgeValues:
    """Verify edge-value translations that the original matrix skips."""

    @pytest.mark.parametrize(
        "session_fs, ws_fs_write, expected_mode",
        [
            # Original covers: write→rw, write+deny→ro, read→ro, banned→ro
            # Gaps: ask → ro  (ask is treated restrictively at config level)
            # ('full' was removed from the filesystem vocabulary; the former
            #  "full→rw" / "full not downgraded" rows are gone.)
            ("write", True, "rw"),
            ("write", False, "ro"),  # write IS downgraded by workspace deny
            ("ask", True, "ro"),
            ("ask", False, "ro"),
        ],
    )
    def test_workspace_mode_edge(
        self,
        session_fs: str,
        ws_fs_write: bool,
        expected_mode: str,
    ):
        """filesystem='write' produces 'rw' (unless downgraded); 'ask' → 'ro'."""
        session = _make_session(filesystem=session_fs)
        workspace = _make_workspace(filesystem_write=ws_fs_write)
        eff = get_effective_permissions(session, workspace)
        _, workspace_mode = _expected_config(eff)
        assert workspace_mode == expected_mode, (
            f"session.fs={session_fs!r} ws.fs_write={ws_fs_write} "
            f"→ effective.fs={eff['filesystem']!r} → mode={workspace_mode!r}"
        )


# ══════════════════════════════════════════════════════════════════════════
#  resolve_container_config — canonical reference
# ══════════════════════════════════════════════════════════════════════════


class TestResolveContainerConfigSlice:
    """Tests for the canonical container-config resolver."""

    def test_write_all_allowed(self):
        """write permissions + fully-permissive workspace → bridge + rw."""
        result = resolve_container_config(
            {"network": "write", "filesystem": "write", "container": True},
            WorkspaceCapabilities.default(),
            LIFECYCLE_PERSISTENT,
        )
        assert result.network_mode == "bridge"
        assert result.workspace_mode == "rw"
        # Legacy scalar INPUT ("write"/True) resolves to a COMPLETE entry map.
        assert result.effective["network"] == {"use": "allow"}
        assert result.effective["filesystem"] == {"read": "allow", "write": "allow"}

    def test_write_downgraded_by_workspace(self):
        """write + workspace denies filesystem_write → bridge + ro."""
        ws = _make_workspace(filesystem_write=False)
        result = resolve_container_config(
            {"network": "write", "filesystem": "write", "container": True},
            ws,
            LIFECYCLE_PERSISTENT,
        )
        assert result.network_mode == "bridge"
        assert result.workspace_mode == "ro"
        assert result.effective["filesystem"] == {"read": "allow", "write": "deny"}

    def test_banned_network(self):
        """banned + fully-permissive → none + rw."""
        result = resolve_container_config(
            {"network": "banned", "filesystem": "write", "container": True},
            WorkspaceCapabilities.default(),
            LIFECYCLE_PERSISTENT,
        )
        assert result.network_mode == "none"
        assert result.workspace_mode == "rw"

    def test_full_filesystem(self):
        """full filesystem → ContainerConfigError (token removed).

        'full' was removed from the SessionPermissions vocabulary, so the
        resolver fails closed instead of admitting it.  (The former
        "full → rw" premise is dead.)"""
        result = resolve_container_config(
            {"network": "write", "filesystem": "full", "container": True},
            WorkspaceCapabilities.default(),
            LIFECYCLE_PERSISTENT,
        )
        assert isinstance(result, ContainerConfigError)
        assert result.code == "bad_permissions"

    def test_ask_filesystem(self):
        """ask filesystem → ro (ask is not write-level)."""
        result = resolve_container_config(
            {"network": "write", "filesystem": "ask", "container": True},
            WorkspaceCapabilities.default(),
            LIFECYCLE_PERSISTENT,
        )
        assert result.network_mode == "bridge"
        assert result.workspace_mode == "ro"

    def test_ask_network(self):
        """ask network → none."""
        result = resolve_container_config(
            {"network": "ask", "filesystem": "write", "container": True},
            WorkspaceCapabilities.default(),
            LIFECYCLE_PERSISTENT,
        )
        assert result.network_mode == "none"
        assert result.workspace_mode == "rw"

    def test_full_filesystem_not_downgraded_by_workspace(self):
        """full filesystem → ContainerConfigError regardless of workspace.

        The former "full stays rw even when workspace denies write" premise
        died with the removal of the 'full' token (and 'write', the new max,
        *is* downgraded to 'read'/'ro' by a deny).  The resolver now fails
        closed on the removed token, so a workspace deny is moot."""
        ws = _make_workspace(filesystem_write=False)
        result = resolve_container_config(
            {"network": "write", "filesystem": "full", "container": True},
            ws,
            LIFECYCLE_PERSISTENT,
        )
        assert isinstance(result, ContainerConfigError)
        assert result.code == "bad_permissions"

    def test_workspace_denies_network(self):
        """Workspace network deny overrides session write."""
        ws = _make_workspace(allow_network=False)
        result = resolve_container_config(
            {"network": "write", "filesystem": "write", "container": True},
            ws,
            LIFECYCLE_PERSISTENT,
        )
        assert result.network_mode == "none"
        assert result.effective["network"] == {"use": "deny"}

    def test_workspace_denies_container(self):
        """Workspace container deny overrides session container."""
        ws = _make_workspace(allow_docker=False)
        result = resolve_container_config(
            {"network": "write", "filesystem": "write", "container": True},
            ws,
            LIFECYCLE_PERSISTENT,
        )
        assert result.effective["container"] == {"use": "deny"}

    def test_default_workspace_caps(self):
        """Fully-permissive workspace caps → bridge + rw."""
        result = resolve_container_config(
            {"network": "write", "filesystem": "write", "container": True},
            WorkspaceCapabilities.default(),
            LIFECYCLE_PERSISTENT,
        )
        assert result.network_mode == "bridge"
        assert result.workspace_mode == "rw"

    def test_matches_expected_config_helper(self):
        """resolve_container_config must match _expected_config helper."""
        test_cases = [
            ({"network": "write", "filesystem": "write", "container": True}, "bridge", "rw"),
            ({"network": "banned", "filesystem": "read", "container": True}, "none", "ro"),
            ({"network": "ask", "filesystem": "write", "container": True}, "none", "rw"),
            ({"network": "write", "filesystem": "ask", "container": True}, "bridge", "ro"),
        ]
        for sp, exp_net, exp_fs in test_cases:
            result = resolve_container_config(
                sp, WorkspaceCapabilities.default(), LIFECYCLE_PERSISTENT
            )
            assert result.network_mode == exp_net, (
                f"network_mode: {sp} → {result.network_mode!r}, expected {exp_net!r}"
            )
            assert result.workspace_mode == exp_fs, (
                f"workspace_mode: {sp} → {result.workspace_mode!r}, expected {exp_fs!r}"
            )

    def test_invalid_network_value_returns_error(self):
        """Unknown network value → ContainerConfigError(bad_permissions)."""
        result = resolve_container_config(
            {"network": "invalid", "filesystem": "write", "container": True},
            WorkspaceCapabilities.default(),
            LIFECYCLE_PERSISTENT,
        )
        assert isinstance(result, ContainerConfigError)
        assert result.code == "bad_permissions"

    def test_invalid_filesystem_value_returns_error(self):
        """Unknown filesystem value → ContainerConfigError(bad_permissions)."""
        result = resolve_container_config(
            {"network": "write", "filesystem": "bogus", "container": True},
            WorkspaceCapabilities.default(),
            LIFECYCLE_PERSISTENT,
        )
        assert isinstance(result, ContainerConfigError)
        assert result.code == "bad_permissions"

    def test_empty_session_permissions_returns_safe_defaults(self):
        """Empty dict for session_permissions → safe defaults."""
        result = resolve_container_config(
            {}, WorkspaceCapabilities.default(), LIFECYCLE_PERSISTENT
        )
        assert result.network_mode == "none"
        assert result.workspace_mode == "ro"


# ══════════════════════════════════════════════════════════════════════════
#  _resolve_container_config_via_gate — standalone function
# ══════════════════════════════════════════════════════════════════════════


class TestResolveContainerConfigFromPermissions:
    """Tests for the standalone ``_resolve_container_config_via_gate``
    function in ``docker_executor.py``.

    Two code paths:
      1. workspace_id + session_permissions → security gate SSOT
      2. no workspace_id (or no permissions) → safe defaults ("none", "ro")

    Uses ``monkeypatch`` (built-in pytest) rather than ``pytest-mock`` because
    ``pytest-mock`` is not installed in the CI/test environment.
    """

    # ── Path 1: workspace_id + session_permissions → security gate ────

    def test_gate_write_all_allowed(self, monkeypatch):
        """workspace + write perms → bridge + rw."""
        import security.security_gate as sg
        monkeypatch.setattr(sg, "get_workspace_capabilities", lambda wid: _make_workspace())
        # Disk-authoritative: the gate reads the on-disk envelope (stubbed here),
        # then merges it with the capabilities via get_effective_permissions
        # (called with the ceiling -> 3-arg signature).
        monkeypatch.setattr(
            sg, "_read_disk_permission_sources",
            lambda workspace_id, session_id: ({}, None),
        )
        monkeypatch.setattr(
            sg, "get_effective_permissions",
            lambda s, w, wp=None: {"network": "write", "filesystem": "write", "container": True},
        )
        from infra.containers.executor import _resolve_container_config_via_gate
        net, mode = _resolve_container_config_via_gate(
            "ws-123", {"network": "write", "filesystem": "write"},
        )
        assert net == "bridge"
        assert mode == "rw"

    def test_gate_write_workspace_denies_network(self, monkeypatch):
        """workspace denies network → none."""
        import security.security_gate as sg
        monkeypatch.setattr(
            sg, "get_workspace_capabilities",
            lambda wid: _make_workspace(allow_network=False),
        )
        monkeypatch.setattr(
            sg, "_read_disk_permission_sources",
            lambda workspace_id, session_id: ({}, None),
        )
        monkeypatch.setattr(
            sg, "get_effective_permissions",
            lambda s, w, wp=None: {"network": False, "filesystem": "write", "container": True},
        )
        from infra.containers.executor import _resolve_container_config_via_gate
        net, mode = _resolve_container_config_via_gate(
            "ws-123", {"network": "write", "filesystem": "write"},
        )
        assert net == "none"
        assert mode == "rw"

    def test_gate_workspace_denies_fs_write(self, monkeypatch):
        """workspace denies filesystem write → bridge + ro."""
        import security.security_gate as sg
        monkeypatch.setattr(
            sg, "get_workspace_capabilities",
            lambda wid: _make_workspace(filesystem_write=False),
        )
        monkeypatch.setattr(
            sg, "_read_disk_permission_sources",
            lambda workspace_id, session_id: ({}, None),
        )
        monkeypatch.setattr(
            sg, "get_effective_permissions",
            lambda s, w, wp=None: {"network": "write", "filesystem": "read", "container": False},
        )
        from infra.containers.executor import _resolve_container_config_via_gate
        net, mode = _resolve_container_config_via_gate(
            "ws-123", {"network": "write", "filesystem": "write"},
        )
        assert net == "bridge"
        assert mode == "ro"

    def test_gate_ask_filesystem(self, monkeypatch):
        """ask filesystem → ro."""
        import security.security_gate as sg
        monkeypatch.setattr(sg, "get_workspace_capabilities", lambda wid: _make_workspace())
        monkeypatch.setattr(
            sg, "_read_disk_permission_sources",
            lambda workspace_id, session_id: ({}, None),
        )
        monkeypatch.setattr(
            sg, "get_effective_permissions",
            lambda s, w, wp=None: {"network": "write", "filesystem": "ask", "container": True},
        )
        from infra.containers.executor import _resolve_container_config_via_gate
        net, mode = _resolve_container_config_via_gate(
            "ws-123", {"network": "write", "filesystem": "ask"},
        )
        assert net == "bridge"
        assert mode == "ro"

    def test_gate_full_filesystem(self, monkeypatch):
        """full filesystem → fail-closed none + ro (token removed)."""
        import security.security_gate as sg
        monkeypatch.setattr(sg, "get_workspace_capabilities", lambda wid: _make_workspace())
        from infra.containers.executor import _resolve_container_config_via_gate
        net, mode = _resolve_container_config_via_gate(
            "ws-123", {"network": "write", "filesystem": "full"},
        )
        assert net == "none"
        assert mode == "ro"

    def test_gate_banned_network(self, monkeypatch):
        """banned network → none."""
        import security.security_gate as sg
        monkeypatch.setattr(sg, "get_workspace_capabilities", lambda wid: _make_workspace())
        monkeypatch.setattr(
            sg, "_read_disk_permission_sources",
            lambda workspace_id, session_id: ({}, None),
        )
        monkeypatch.setattr(
            sg, "get_effective_permissions",
            lambda s, w, wp=None: {"network": "banned", "filesystem": "write", "container": True},
        )
        from infra.containers.executor import _resolve_container_config_via_gate
        net, mode = _resolve_container_config_via_gate(
            "ws-123", {"network": "banned", "filesystem": "write"},
        )
        assert net == "none"
        assert mode == "rw"

    def test_gate_gate_lookup_exception(self, monkeypatch):
        """If the security gate raises, safe defaults are returned."""
        import security.security_gate as sg
        def _raise(*a):
            raise RuntimeError("gate down")
        monkeypatch.setattr(sg, "get_workspace_capabilities", _raise)
        from infra.containers.executor import _resolve_container_config_via_gate
        net, mode = _resolve_container_config_via_gate(
            "ws-123", {"network": "write", "filesystem": "write"},
        )
        assert net == "none"
        assert mode == "ro"

    # ── Path 2: no workspace_id + session_permissions → fallback ───

    def test_fallback_write_network_and_fs(self, monkeypatch):
        """No workspace_id, write perms → fail-closed none + ro."""
        from infra.containers.executor import _resolve_container_config_via_gate
        net, mode = _resolve_container_config_via_gate(
            None, {"network": "write", "filesystem": "write"},
        )
        assert net == "none"
        assert mode == "ro"

    def test_fallback_banned_network(self, monkeypatch):
        """No workspace_id, banned network → fail-closed none + ro."""
        from infra.containers.executor import _resolve_container_config_via_gate
        net, mode = _resolve_container_config_via_gate(
            None, {"network": "banned", "filesystem": "write"},
        )
        assert net == "none"
        assert mode == "ro"

    def test_fallback_ask_network(self, monkeypatch):
        """No workspace_id, ask network → fail-closed none + ro."""
        from infra.containers.executor import _resolve_container_config_via_gate
        net, mode = _resolve_container_config_via_gate(
            None, {"network": "ask", "filesystem": "write"},
        )
        assert net == "none"
        assert mode == "ro"

    def test_fallback_read_filesystem(self, monkeypatch):
        """No workspace_id, read filesystem → fail-closed none + ro."""
        from infra.containers.executor import _resolve_container_config_via_gate
        net, mode = _resolve_container_config_via_gate(
            None, {"network": "write", "filesystem": "read"},
        )
        assert net == "none"
        assert mode == "ro"

    def test_fallback_ask_filesystem_ro(self, monkeypatch):
        """No workspace_id, ask filesystem → fail-closed none + ro."""
        from infra.containers.executor import _resolve_container_config_via_gate
        net, mode = _resolve_container_config_via_gate(
            None, {"network": "write", "filesystem": "ask"},
        )
        assert net == "none"
        assert mode == "ro"

    def test_fallback_full_filesystem(self, monkeypatch):
        """No workspace_id, full filesystem → fail-closed none + ro."""
        from infra.containers.executor import _resolve_container_config_via_gate
        net, mode = _resolve_container_config_via_gate(
            None, {"network": "write", "filesystem": "full"},
        )
        assert net == "none"
        assert mode == "ro"

    def test_fallback_defaults_when_missing_keys(self, monkeypatch):
        """No workspace_id, empty perms dict → defaults (none + ro)."""
        from infra.containers.executor import _resolve_container_config_via_gate
        net, mode = _resolve_container_config_via_gate(
            None, {},
        )
        assert net == "none"
        assert mode == "ro"

    # ── Path 3: no workspace_id + no session_permissions → safe defaults ──

    def test_safe_defaults_no_permissions(self, monkeypatch):
        """Both None → none + ro."""
        from infra.containers.executor import _resolve_container_config_via_gate
        net, mode = _resolve_container_config_via_gate(
            None, None,
        )
        assert net == "none"
        assert mode == "ro"

    def test_safe_defaults_no_workspace_id_no_permissions(self, monkeypatch):
        """workspace_id None + permissions None → none + ro."""
        from infra.containers.executor import _resolve_container_config_via_gate
        net, mode = _resolve_container_config_via_gate(
            None, None,
        )
        assert net == "none"
        assert mode == "ro"


# ══════════════════════════════════════════════════════════════════════════
#  check_required_categories applies NO worker-permission overlay
# ══════════════════════════════════════════════════════════════════════════


class TestCheckRequiredCategoriesHasNoWorkerOverlay:
    """
    INVERTED, not weakened.

    This class used to pin the ``permission_footprint`` keyword argument of
    ``check_required_categories``: a second, worker-declared permission dict
    that was merged restrictively into the effective dict before the required
    categories were checked.  That overlay is now DELETED.  The gate consumes
    exactly one permission dict -- the output of
    ``get_effective_permissions(session, caps, ceiling)`` -- and never learns
    that a caller is a worker at all, apart from the ``is_worker_context``
    ask-tier denial.

    What confines a worker now (all of it verified here or in the sibling
    modules, none of it in this overlay):

      * the SESSION grant (``SessionPermissions``) -- the only authority over
        which level a category holds;
      * the WORKSPACE CEILING, already folded into ``effective`` by
        ``get_effective_permissions`` (a worker cannot exceed its parent's
        ceiling because it cannot exceed the session it inherited);
      * ``is_worker_context=True``, which turns any ``ask``-tier outcome into
        an immediate denial because no interactive user is available.

    The tests below are the inverse of the four cases the removed overlay
    used to cover (narrow / hard-deny / passthrough / multi-category), pinned
    as properties of the surviving surface instead.
    """

    def test_permission_footprint_is_no_longer_accepted(self):
        """
        INVERTED, not weakened: the keyword that supplied the overlay is gone.

        Passing it now raises ``TypeError`` rather than silently narrowing, so
        a caller still trying to declare a footprint fails loudly at the call
        site instead of believing it is confined by it.
        """
        with pytest.raises(TypeError):
            check_required_categories(
                ["filesystem:write"],
                {"network": "write", "filesystem": "write"},
                "WriteTool",
                {},
                "",
                None,
                permission_footprint={"filesystem": "read"},
            )

    def test_effective_dict_is_not_mutated(self):
        """
        The gate treats ``effective`` as read-only input.

        The deleted overlay merged the footprint INTO a copy of this dict; with
        the overlay gone there is nothing left that could write to it, so the
        caller's dict must come back byte-identical after a successful check.
        """
        eff = {"network": "write", "filesystem": "write"}
        ok, msg = check_required_categories(
            ["filesystem:read", "network:use"],
            eff,
            "ReadTool",
            {},
            "",
            None,
        )
        assert ok is True, msg
        assert eff == {"network": "write", "filesystem": "write"}

    def test_session_grant_is_the_only_authority_over_the_grain(self):
        """
        INVERTED, not weakened: the session grant alone decides the grain.

        The removed ``test_worker_read_narrows_write`` asserted that a worker
        footprint of ``filesystem:read`` narrowed an effective ``write`` down
        to ``read``.  Nothing narrows it now: a ``read`` grant denies
        ``filesystem:write`` and a ``write`` grant allows both ``read`` and
        ``write`` -- i.e. the effective dict is taken at face value, and only
        ``get_effective_permissions`` (session x ceiling) can lower it.
        """
        ok, _ = check_required_categories(
            ["filesystem:read"], {"filesystem": "read"}, "ReadTool", {}, "", None
        )
        assert ok is True

        ok2, msg2 = check_required_categories(
            ["filesystem:write"], {"filesystem": "read"}, "WriteTool", {}, "", None
        )
        assert ok2 is False
        assert "filesystem:write" in msg2

        ok3, msg3 = check_required_categories(
            ["filesystem:write"], {"filesystem": "write"}, "WriteTool", {}, "", None
        )
        assert ok3 is True, msg3

    def test_worker_context_denies_the_ask_tier_outright(self):
        """
        INVERTED, not weakened: ``is_worker_context`` is what is left.

        The removed ``test_worker_banned_hard_denies`` used the footprint to
        hard-deny a category.  With no footprint layer the equivalent hard
        denial is the ``ask`` tier in a worker: an ``ask`` grant would need an
        interactive approval, so a worker gets an immediate denial instead of a
        blocked prompt.
        """
        ok, msg = check_required_categories(
            ["filesystem:write"],
            {"filesystem": {"read": "deny", "write": "ask"}},
            "WriteTool",
            {},
            "",
            None,
            is_worker_context=True,
        )
        assert ok is False
        assert "ask" in msg
        assert "interactive approval" in msg
