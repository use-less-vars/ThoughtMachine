"""
test_gate_catalog_migration.py — security_gate consuming resource_catalog.

Phase-2 migration contract (security/security_gate.py now consumes
``security/resource_catalog.py``):

* **Ceiling-value validation (fail-CLOSED, resource validation fail-open):**
  ``apply_workspace_ceiling`` recognises the canonical catalog resource keys
  (filesystem, git, container, network, mcp, host_bash) plus the legacy
  workspace alias ``docker`` (normalised onto ``container``).  An unknown
  ceiling *level* for a known resource is logged at WARNING and now FAILS
  CLOSED — the resource is denied (``banned``; ``False`` for ``container``).
  An unknown ceiling *resource* keeps the separate fail-OPEN policy: it is
  logged at WARNING and ignored, so the session value stands
  (forward-compatible workspace maps never break resolution).  The legacy
  ``git_read``/``git_write`` ceiling grains were removed in the
  permission-schema unification and are unknown resources now.
* **write_on_feature_branch is a first-class git level:** it sits on the
  SAME tier as ``write`` in the per-grain tier table
  (``GRANT_LEVEL_TIERS["git"]``, ranked by
  ``security.resource_catalog.tier_rank``) and is read by the per-grain
  comparator ``security.permission_axis.level_satisfies``, in ceiling
  comparisons AND in the outer ``git:write`` category gate (the
  feature-branch-only restriction is enforced inside the git write tool at
  commit time), it survives disk-mode coercion (catalog-valid), and it
  satisfies ``git:read``.  The effective dict exposes
  the single ``git`` value — the ``git_read``/``git_write`` split exists
  only inside ``split_git_permission`` (used by the git tools), never as
  effective keys.
* **No worker-footprint layer:** ``check_required_categories`` no longer
  merges a worker ``permission_footprint`` -- a worker has no permissions of
  its own and inherits the session grant, so the gate reads only the session
  × workspace-ceiling resolution.
* **Disk mode** (``hermetic_vault`` fixture) coerces stored grants through
  the catalog before constructing ``SessionPermissions``; a read ceiling
  caps a stored branch-write grant.

The ``hermetic_vault`` fixture (tests/conftest.py) monkeypatches
``thoughtmachine.vault.vault_root()`` to a temp vault, which the gate's
lazy ``import thoughtmachine.vault`` picks up (same module object).
"""

import json
import logging

import pytest

from thoughtmachine.permission_store import write_session_permissions
from thoughtmachine.security import SessionPermissions
from thoughtmachine.workspace_capabilities import WorkspaceCapabilities
from security.resource_catalog import GRANT_LEVEL_TIERS, tier_rank
from security.security_gate import (
    apply_workspace_ceiling,
    check_atomic_operation,
    check_required_categories,
    get_effective_permissions,
    split_git_permission,
)

# Fully-permissive workspace capabilities (all-True defaults) — used so the
# merge below never downgrades beyond what the ceiling/grants dictate.
_FULL_CAPS = WorkspaceCapabilities()


def _write_config(vault, ws_id, permissions):
    """Write a workspace config.json with an explicit permission ceiling."""
    ws_dir = vault / "workspaces" / ws_id
    ws_dir.mkdir(parents=True, exist_ok=True)
    (ws_dir / "config.json").write_text(
        json.dumps({"purpose": "coding", "permissions": permissions})
    )


# ── Ceiling-vocabulary validation (E4): fail-open warnings ────────────────


def test_ceiling_unknown_resource_denies_instead_of_warning(caplog):
    """A ceiling key outside RESOURCE_CATALOG + legacy grains DENIES every grain.

    New policy (resource-KEY direction): the ceiling cannot be evaluated, so
    the WHOLE effective set is denied -- ``banned`` on every level-string axis
    and ``False`` on the boolean ``container`` axis -- and the refusal is
    logged at ERROR naming the offending key.

    Previously fail-OPEN for forward compatibility: a ceiling key from a
    newer/older build was logged at WARNING and ignored so session resolution
    never broke.  Reversed because the price of ignoring was a ceiling that
    silently stopped applying, and the loader/PUT path already prevents
    unknown keys from arriving legitimately.
    """
    with caplog.at_level(logging.ERROR):
        result = apply_workspace_ceiling(
            {"mystery_resource": "banned"}, {"filesystem": "write"}
        )
    assert result == {"filesystem": "banned"}
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert any("mystery_resource" in r.getMessage() for r in errors), [
        r.message for r in caplog.records
    ]


def test_ceiling_unknown_level_fails_closed(caplog):
    """An unknown ceiling level is logged and FAILS CLOSED.

    Re-pinned: this used to assert the fail-open reading ("logged and ignored,
    the session value stands").  An unknown VALUE for a known resource now
    denies the resource outright, so a typo in a security ceiling can never
    silently mean "no restriction".
    """
    with caplog.at_level(logging.WARNING):
        result = apply_workspace_ceiling(
            {"filesystem": "mega"}, {"filesystem": "write"}
        )
    assert result == {"filesystem": "banned"}
    # The binary ceiling logs a NAMED refusal line for the unknown token (the
    # old "ignoring workspace ceiling" wording is gone): the grain is DENIED
    # and the report names the resource, the value and the remedy.
    assert any(
        "workspace ceiling filesystem = 'mega'" in r.message
        and "unknown ceiling token" in r.message
        for r in caplog.records
    )


def test_catalog_ceiling_keys_recognised_no_warning(caplog):
    """Every canonical catalog key + the legacy ``docker`` alias is a
    recognised ceiling resource: applying them emits no unknown-resource
    warning.  (``git_read``/``git_write`` were removed in the
    permission-schema unification and are no longer recognised.)"""
    ceiling = {
        "git": "read",
        "filesystem": "read",
        "container": "banned",
        "network": "banned",
        "mcp": "banned",
        "host_bash": "banned",
        "docker": "banned",  # legacy alias normalised onto container
    }
    session = {
        "git": "write",
        "filesystem": "write",
        "container": True,
        "network": "write",
        "mcp": "connect",
        "host_bash": "allow",
    }
    with caplog.at_level(logging.WARNING):
        result = apply_workspace_ceiling(ceiling, session)
    assert not any(
        "ignoring workspace ceiling" in r.message for r in caplog.records
    )
    # A legacy level BOUND ("read") is DENIED by the binary ceiling -- it is
    # never promoted to a permit -- so both grains come out as the deny token.
    assert result["git"] == "banned"
    assert result["filesystem"] == "banned"
    assert result["container"] is False
    assert result["network"] == "banned"
    assert result["mcp"] == "banned"
    assert result["host_bash"] == "banned"
    assert set(result) == {"git", "filesystem", "container", "network", "mcp", "host_bash"}


# ── host_bash ceiling semantics (banned < ask < allow) ─────────────────────


def test_host_bash_ceiling_allow_keeps_ask_grant():
    """An 'allow' host_bash ceiling never caps a lower session grant: an
    'ask' session grant stands (banned < ask < allow)."""
    assert apply_workspace_ceiling(
        {"host_bash": "allow"}, {"host_bash": "ask"}
    ) == {"host_bash": "ask"}


def test_host_bash_ceiling_ask_keeps_banned_grant():
    """An 'ask' host_bash ceiling leaves an already-banned session grant
    untouched (banned is below the ceiling)."""
    assert apply_workspace_ceiling(
        {"host_bash": "ask"}, {"host_bash": "banned"}
    ) == {"host_bash": "banned"}


def test_host_bash_ceiling_allow_without_grant_stays_banned():
    """A host_bash ceiling never fabricates a grant: with no session value
    the key stays absent after the ceiling pass, and the effective profile
    resolves to the pydantic default 'banned'."""
    assert apply_workspace_ceiling({"host_bash": "allow"}, {}) == {}
    eff = get_effective_permissions(
        SessionPermissions(), _FULL_CAPS, {"host_bash": "allow"}
    )
    assert eff["host_bash"] == {"use": "deny"}


def test_host_bash_grant_allow_without_ceiling_passes(monkeypatch):
    """With no host_bash ceiling, an 'allow' session grant stands both in
    the raw ceiling pass and in the effective profile.

    The workspace is assumed to opt into host resources (the orthogonal
    allow_host_resources policy is stubbed True) so this test isolates the
    ceiling mechanics; the ban when no opt-in exists is covered by
    test_host_bash_denied_without_host_resource_optin below.
    """
    monkeypatch.setattr(
        "tools.host_resource_policy.workspace_allows_host_resources",
        lambda _ws: True,
    )
    assert apply_workspace_ceiling({}, {"host_bash": "allow"}) == {
        "host_bash": "allow"
    }
    eff = get_effective_permissions(
        SessionPermissions(host_bash="allow"), _FULL_CAPS
    )
    assert eff["host_bash"] == {"use": "allow"}


def test_default_session_effective_contains_host_bash_banned():
    """A default session carries host_bash 'banned' in its effective
    profile (safe pydantic default: no accidental host-shell grant)."""
    eff = get_effective_permissions(SessionPermissions(), _FULL_CAPS)
    assert eff["host_bash"] == {"use": "deny"}


def test_host_bash_denied_without_host_resource_optin():
    """The resolution layer bans host_bash unless the workspace opts into
    host resources (allow_host_resources: true), even when the session
    grants 'allow' and no ceiling restricts it."""
    eff = get_effective_permissions(
        SessionPermissions(host_bash="allow"), _FULL_CAPS
    )
    assert eff["host_bash"] == {"use": "deny"}


def test_disk_mode_host_bash_grant_capped_by_ceiling(hermetic_vault, monkeypatch):
    """Disk mode: a stored 'ask' host_bash grant survives an 'allow'
    ceiling and is capped to 'banned' by a 'banned' ceiling (control).

    The workspace is assumed to opt into host resources (the orthogonal
    allow_host_resources policy is stubbed True) so this test isolates the
    disk ceiling mechanics from the host-resource ban."""
    monkeypatch.setattr(
        "tools.host_resource_policy.workspace_allows_host_resources",
        lambda _ws: True,
    )
    ws_id, sid = "ws-a", "sess-1"
    write_session_permissions(hermetic_vault, ws_id, sid, {"host_bash": "ask"})
    _write_config(hermetic_vault, ws_id, {"host_bash": "allow"})
    eff = get_effective_permissions(
        SessionPermissions(),  # ignored in disk mode
        _FULL_CAPS,
        session_id=sid,
        workspace_id=ws_id,
    )
    # The stored ``ask`` policy survives as the ``use`` entry's own policy and
    # the ``allow`` ceiling does not cap it -- the prompt survives the ceiling.
    assert eff["host_bash"] == {"use": "ask"}

    _write_config(hermetic_vault, ws_id, {"host_bash": "banned"})
    eff2 = get_effective_permissions(
        SessionPermissions(),  # ignored in disk mode
        _FULL_CAPS,
        session_id=sid,
        workspace_id=ws_id,
    )
    assert eff2["host_bash"] == {"use": "deny"}


# ── write_on_feature_branch vs ceilings (E3/E4 gap #2 fix) ───────────────


def test_ceiling_read_caps_branch_write_session():
    """The binary ceiling: a legacy read git ceiling and an honest deny both
    deny a write_on_feature_branch session grant."""
    assert apply_workspace_ceiling(
        {"git": "read"}, {"git": "write_on_feature_branch"}
    ) == {"git": "banned"}
    assert apply_workspace_ceiling(
        {"git": False}, {"git": "write_on_feature_branch"}
    ) == {"git": "banned"}
    assert apply_workspace_ceiling(
        {"git": "banned"}, {"git": "write_on_feature_branch"}
    ) == {"git": "banned"}


def test_ceiling_write_keeps_branch_write():
    """A write-level git ceiling leaves write_on_feature_branch standing
    (both rank at write level; equal rank keeps the session value)."""
    assert apply_workspace_ceiling(
        {"git": "write"}, {"git": "write_on_feature_branch"}
    ) == {"git": "write_on_feature_branch"}


# ── split_git_permission sub-grains (E5) ─────────────────────────────────


def test_split_git_permission_branch_write():
    """write_on_feature_branch splits into git_read 'read' + git_write
    'write_on_feature_branch' (case-insensitive); unknown levels still
    fail closed to (False, False)."""
    assert split_git_permission("write_on_feature_branch") == (
        "read",
        "write_on_feature_branch",
    )
    assert split_git_permission("WRITE_ON_FEATURE_BRANCH") == (
        "read",
        "write_on_feature_branch",
    )
    assert split_git_permission("write_on_feature_branch")[0] == "read"
    assert split_git_permission("unknown_level") == (False, False)


# ── Effective permissions for a branch-write session ─────────────────────


def _branch_write_eff():
    return get_effective_permissions(
        SessionPermissions(git="write_on_feature_branch"), _FULL_CAPS
    )


def test_effective_branch_write_session_grains():
    """A branch-write session yields git='write_on_feature_branch' as the
    single canonical git category value.  The effective dict exposes only
    the seven canonical keys — the derived git_read/git_write split lives in
    ``split_git_permission`` (consumed by the git tools), never as
    effective keys."""
    eff = _branch_write_eff()
    assert eff["git"] == {
        "read": "allow",
        "commit_on_feature_branches": "allow",
        "commit_all_branches": "deny",
        "push": "deny",
    }
    assert set(eff) == {"filesystem", "network", "container", "git", "mcp", "host_bash", "ci", "credential", "visual", "ee_solver"}


def test_outer_gate_branch_write_allows_write_and_read():
    """The branch-write session grant admits git:read AND
    git:commit_on_feature_branches at the outer gate; git:commit_all_branches
    stays out of reach (the tool-side commit gate enforces the branch
    restriction)."""
    eff = _branch_write_eff()
    assert check_atomic_operation("git:read", eff, "GitReadTool") is True
    assert check_atomic_operation("git:write", eff, "GitWriteTool") is True
    assert (
        check_atomic_operation(
            "git:commit_on_feature_branches", eff, "GitWriteTool"
        )
        is True
    )
    assert (
        check_atomic_operation("git:commit_all_branches", eff, "GitWriteTool")
        is False
    )

    ok, msg = check_required_categories(
        ["git:read"], dict(eff), "GitReadTool", {}, "read git", event_bus=None
    )
    assert ok is True and msg == ""
    ok, msg = check_required_categories(
        ["git:commit_on_feature_branches"],
        dict(eff),
        "GitWriteTool",
        {},
        "write git",
        event_bus=None,
    )
    assert ok is True and msg == ""
    ok, msg = check_required_categories(
        ["git:commit_all_branches"],
        dict(eff),
        "GitWriteTool",
        {},
        "write git",
        event_bus=None,
    )
    assert ok is False and msg != ""


def test_branch_write_grant_is_not_capped_by_a_worker_footprint():
    """E6, INVERTED (not weakened): the gate applies NO worker footprint.

    Before: a worker ``permission_footprint`` of git='read' capped the
    branch-write session level down to read (git:read allowed, git:write
    denied after the footprint).  That merge layer is deleted -- a worker
    inherits the session grant -- so the same session now passes BOTH
    requirements.  What still confines the worker is (a) the SESSION ×
    WORKSPACE CEILING resolution the gate does read (pinned by
    ``test_disk_mode_branch_write_grant_capped_by_ceiling`` below), (b) the
    rank-3 tie asserted here (a wofb grant never satisfies ``full``), and
    (c) the tool-side protected-branch restriction in
    ``tools/git_write_tool.py``.
    """
    # ``write_on_feature_branch`` sits AT the write tier of the git grain --
    # the ceiling comparison and the per-grain comparator
    # (``permission_axis.level_satisfies``) rely on it, and it is why the
    # ``full`` requirement stays out of reach (``full`` is not a git tier
    # token at all, so the comparison fails CLOSED).
    assert any(
        "write" in tier and "write_on_feature_branch" in tier
        for tier in GRANT_LEVEL_TIERS["git"]
    )
    assert tier_rank("git", "write_on_feature_branch") == tier_rank("git", "write")

    eff = _branch_write_eff()
    ok, _ = check_required_categories(
        ["git:read"], dict(eff), "GitReadTool", {}, "read git", event_bus=None,
    )
    assert ok is True
    ok, msg = check_required_categories(
        ["git:commit_on_feature_branches"],
        dict(eff),
        "GitWriteTool",
        {},
        "write git",
        event_bus=None,
    )
    assert ok is True and msg == ""


# ── Disk mode (E7): catalog coercion at the gate boundary ────────────────


def test_disk_mode_branch_write_grant_capped_by_ceiling(hermetic_vault):
    """A stored write_on_feature_branch grant is catalog-valid (survives
    coercion); a legacy read ceiling (a bound, refused by the binary ceiling)
    DENIES the merged git level.  The grain's own top token (``write``) leaves
    the branch-write grant standing.  The effective dict always exposes the
    single canonical ``git`` value."""
    ws_id, sid = "ws-a", "sess-1"
    write_session_permissions(
        hermetic_vault, ws_id, sid, {"git": "write_on_feature_branch"}
    )
    _write_config(hermetic_vault, ws_id, {"git": "read"})

    eff = get_effective_permissions(
        SessionPermissions(),  # ignored in disk mode
        _FULL_CAPS,
        session_id=sid,
        workspace_id=ws_id,
    )
    assert eff["git"] == {
        "read": "deny",
        "commit_on_feature_branches": "deny",
        "commit_all_branches": "deny",
        "push": "deny",
    }
    assert set(eff) == {"filesystem", "network", "container", "git", "mcp", "host_bash", "ci", "credential", "visual", "ee_solver"}

    # Control: a write-level ceiling leaves the branch-write grant standing.
    _write_config(hermetic_vault, ws_id, {"git": "write"})
    eff2 = get_effective_permissions(
        SessionPermissions(),  # ignored in disk mode
        _FULL_CAPS,
        session_id=sid,
        workspace_id=ws_id,
    )
    assert eff2["git"] == {
        "read": "allow",
        "commit_on_feature_branches": "allow",
        "commit_all_branches": "deny",
        "push": "deny",
    }


def test_disk_mode_non_catalog_grant_keys_dropped(
    hermetic_vault, monkeypatch, caplog
):
    """E7 belt-and-braces: even if the store ever returned a non-catalog
    grant key (system / stray), the gate's coerce drops it and the pydantic
    defaults stand — a non-catalog key never reaches SessionPermissions."""
    import thoughtmachine.permission_store

    ws_id, sid = "ws-a", "sess-1"
    _write_config(hermetic_vault, ws_id, {"git": "read"})

    monkeypatch.setattr(
        thoughtmachine.permission_store,
        "read_session_permissions",
        lambda vault_root, ws, s: {"git": "read", "system": "write", "stray": "full"},
    )

    with caplog.at_level(logging.WARNING):
        eff = get_effective_permissions(
            SessionPermissions(),  # ignored in disk mode
            _FULL_CAPS,
            session_id=sid,
            workspace_id=ws_id,
        )
    # The effective dict carries only the seven canonical keys; the dropped
    # system/stray grants leave the pydantic defaults standing.
    assert eff == {
        "filesystem": {"read": "allow", "write": "deny"},  # session default
        "network": {"use": "deny"},  # session default
        "container": {"use": "deny"},  # session default
        # read-grain CEILING bound -> the entry map is denied (binary ceiling)
        "git": {
            "read": "deny",
            "commit_on_feature_branches": "deny",
            "commit_all_branches": "deny",
            "push": "deny",
        },
        "mcp": {"connect": "deny", "call": "deny"},  # session default
        "host_bash": {"use": "deny"},  # session default
        "ci": {"read": "deny"},  # session default
        "visual": {"view": "deny"},  # session default
        "credential": {"use": "deny"},  # session default
        "ee_solver": {"use": "deny"},  # session default
    }
    assert "system" not in eff
    assert "execution" not in eff
    assert any(
        "dropping unknown session permission key" in r.message
        for r in caplog.records
    )
