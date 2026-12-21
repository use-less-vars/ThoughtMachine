"""
test_security_gate_disk.py — Disk mode of ``get_effective_permissions``.

Dual-mode contract (security/security_gate.py):

* **Legacy mode** (unchanged, byte-for-byte): explicit in-memory
  ``session`` + ``workspace`` + ``workspace_permissions``.
* **Disk mode** (new, keyword-only ``session_id`` + ``workspace_id``):
  engages ONLY when both ids are supplied AND ``workspace_permissions`` is
  None.  The grant profile is read from the vault permission store
  (``<vault>/workspaces/<ws>/sessions/<sid>/permissions.json``) and the
  workspace ceiling from ``<vault>/workspaces/<ws>/config.json``.  Disk
  mode fails CLOSED: missing/corrupt store state yields the all-denied
  result shape (canonical ENTRY MAPS: every catalog resource present, every
  entry ``deny``), never default grants.

The ``hermetic_vault`` fixture (tests/conftest.py) monkeypatches
``thoughtmachine.vault.vault_root()`` to a temp vault, which the gate's
lazy ``import thoughtmachine.vault`` picks up (same module object).
"""

import json

from thoughtmachine.permission_store import session_grants_path, write_session_permissions
from thoughtmachine.security import SessionPermissions
from thoughtmachine.workspace_capabilities import WorkspaceCapabilities
from security.security_gate import get_effective_permissions

# Fully-permissive workspace capabilities (all-True defaults) — used so the
# merge below never downgrades beyond what the disk ceiling/grants dictate.
_FULL_CAPS = WorkspaceCapabilities()

# The fail-closed shape produced by a deny-all session + deny-all ceiling
# merged with the fully-permissive workspace caps: the CANONICAL ENTRY-MAP
# profile -- every catalog resource present, every entry denied.
ALL_BANNED = {
    "ci": {"read": "deny"},
    "container": {"use": "deny"},
    "credential": {"use": "deny"},
    "ee_solver": {"use": "deny"},
    "filesystem": {"read": "deny", "write": "deny"},
    "git": {
        "read": "deny",
        "commit_on_feature_branches": "deny",
        "commit_all_branches": "deny",
        "push": "deny",
    },
    "host_bash": {"use": "deny"},
    "mcp": {"call": "deny", "connect": "deny"},
    "network": {"use": "deny"},
    "visual": {"view": "deny"},
}

#: git with only the feature-branch commit entry granted (the disk
#: ``git: write`` grant maps onto the branch-write ENTRY, never onto push or
#: the all-branches commit).
_GIT_BRANCH_WRITE = {
    "read": "allow",
    "commit_on_feature_branches": "allow",
    "commit_all_branches": "allow",
    "push": "deny",
}

_FS_ALLOW_ALL = {"read": "allow", "write": "allow"}
_GIT_ALL_DENY = ALL_BANNED["git"]


def _write_config(vault, ws_id, permissions):
    """Write a workspace config.json with an explicit permission ceiling."""
    ws_dir = vault / "workspaces" / ws_id
    ws_dir.mkdir(parents=True, exist_ok=True)
    (ws_dir / "config.json").write_text(
        json.dumps({"purpose": "coding", "permissions": permissions})
    )


def _write_corrupt_config(vault, ws_id):
    ws_dir = vault / "workspaces" / ws_id
    ws_dir.mkdir(parents=True, exist_ok=True)
    (ws_dir / "config.json").write_text("{not json")


def _write_corrupt_sidecar(vault, ws_id, session_id):
    path = session_grants_path(vault, ws_id, session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json")


def test_disk_mode_grant_wider_than_ceiling_is_capped(hermetic_vault):
    """(a) A disk grant wider than the workspace ceiling shrinks via the
    monotone-∧ merge: a write grant under a legacy read ceiling (a bound the
    BINARY ceiling refuses) is DENIED -- the deny token, never "read"."""
    ws_id, sid = "ws-a", "sess-1"
    write_session_permissions(
        hermetic_vault, ws_id, sid,
        {"filesystem": "write", "git": "write"},
    )
    _write_config(hermetic_vault, ws_id, {"filesystem": "read", "git": "read"})

    eff = get_effective_permissions(
        SessionPermissions(),  # ignored in disk mode
        _FULL_CAPS,
        session_id=sid,
        workspace_id=ws_id,
    )
    assert eff["filesystem"] == {"read": "deny", "write": "deny"}  # capped by the ceiling
    assert eff["git"] == _GIT_ALL_DENY
    assert eff["container"] == {"use": "deny"}  # session default (no grant)
    assert eff["network"] == {"use": "deny"}  # session default (no grant)
    assert eff["mcp"] == {"call": "deny", "connect": "deny"}
    assert eff["host_bash"] == {"use": "deny"}


def test_disk_mode_compatible_grants_pass_ceiling(hermetic_vault):
    """(b) Compatible disk state passes through: write grant + the grain's own
    top token as ceiling (``git``/``filesystem`` = "write", ``docker`` =
    "write" for the boolean container grain) -> write; explicit container True
    survives the docker ceiling.  ``network``'s top token is "outbound", so a
    legacy network "write" BOUND is refused and the grain is DENIED."""
    ws_id, sid = "ws-b", "sess-1"
    write_session_permissions(
        hermetic_vault, ws_id, sid,
        {
            "filesystem": "write",
            "git": "write",
            "network": "write",
            "container": True,
        },
    )
    _write_config(
        hermetic_vault, ws_id,
        {"filesystem": "write", "docker": "write", "git": "write", "network": "write"},
    )

    eff = get_effective_permissions(
        SessionPermissions(),
        _FULL_CAPS,
        session_id=sid,
        workspace_id=ws_id,
    )
    assert eff["filesystem"] == _FS_ALLOW_ALL
    assert eff["git"] == _GIT_BRANCH_WRITE
    assert eff["network"] == {"use": "deny"}  # legacy "write" bound refused
    assert eff["container"] == {"use": "allow"}
    assert eff["mcp"] == {"call": "deny", "connect": "deny"}
    assert eff["host_bash"] == {"use": "deny"}


def test_disk_mode_missing_session_record_fails_closed(hermetic_vault):
    """(c) Missing session record (no sidecar, no legacy fallback) -> the
    all-banned six-key shape, no exception — even with a permissive ceiling."""
    ws_id = "ws-c"
    _write_config(
        hermetic_vault, ws_id,
        {"filesystem": "write", "git": "write", "network": "write"},
    )
    eff = get_effective_permissions(
        SessionPermissions(),
        _FULL_CAPS,
        session_id="no-such-session",
        workspace_id=ws_id,
    )
    assert eff == ALL_BANNED


def test_disk_mode_corrupt_sidecar_fails_closed(hermetic_vault):
    """(d) Corrupt permission sidecar -> all-banned six-key shape, no exception."""
    ws_id, sid = "ws-d", "sess-1"
    _write_corrupt_sidecar(hermetic_vault, ws_id, sid)
    _write_config(
        hermetic_vault, ws_id,
        {"filesystem": "write", "git": "write"},
    )
    eff = get_effective_permissions(
        SessionPermissions(),
        _FULL_CAPS,
        session_id=sid,
        workspace_id=ws_id,
    )
    assert eff == ALL_BANNED


def test_disk_mode_missing_or_corrupt_config_fails_closed(hermetic_vault):
    """(e) Missing or corrupt workspace config.json (no ceiling readable) ->
    all-banned six-key shape, no exception."""
    ws_id, sid = "ws-e", "sess-1"
    # Grant is perfectly readable — the unreadable ceiling still fails closed.
    write_session_permissions(
        hermetic_vault, ws_id, sid,
        {"filesystem": "write", "git": "write"},
    )
    eff = get_effective_permissions(
        SessionPermissions(),
        _FULL_CAPS,
        session_id=sid,
        workspace_id=ws_id,
    )
    assert eff == ALL_BANNED

    # Corrupt config variant.
    ws2, sid2 = "ws-e2", "sess-1"
    write_session_permissions(
        hermetic_vault, ws2, sid2,
        {"filesystem": "write", "git": "write"},
    )
    _write_corrupt_config(hermetic_vault, ws2)
    eff2 = get_effective_permissions(
        SessionPermissions(),
        _FULL_CAPS,
        session_id=sid2,
        workspace_id=ws2,
    )
    assert eff2 == ALL_BANNED


def test_disk_mode_present_config_without_permissions_key_fails_closed(hermetic_vault):
    """(e3) PRESENT config.json with NO ``permissions`` key must fail CLOSED
    exactly like an unreadable config.

    The store's documented contract is that a config-present-but-no-key
    ceiling reads as ``{}`` (the purpose-preset fallback being the caller's
    job).  Before the fix the gate treats that empty ceiling as "no ceiling",
    so a perfectly readable PERMISSIVE grant sidecar survives UNCAPPED -- the
    present-but-empty ceiling is fail-OPEN.  After the fix the empty ceiling
    is routed through the EXISTING fail-closed path, so the whole effective
    profile collapses to the all-banned six-key shape.
    """
    ws_id, sid = "ws-e3", "sess-1"
    # A readable, permissive grant sidecar -- only the CEILING is "empty".
    write_session_permissions(
        hermetic_vault, ws_id, sid,
        {
            "filesystem": "write",
            "git": "write",
            "network": "write",
            "mcp": "full",
            "host_bash": "allow",
            "container": True,
        },
    )
    # Config PRESENT, but with NO ``permissions`` key at all.
    ws_dir = hermetic_vault / "workspaces" / ws_id
    ws_dir.mkdir(parents=True, exist_ok=True)
    (ws_dir / "config.json").write_text(json.dumps({"purpose": "coding"}))

    eff = get_effective_permissions(
        SessionPermissions(),  # ignored in disk mode
        _FULL_CAPS,
        session_id=sid,
        workspace_id=ws_id,
    )
    assert eff == ALL_BANNED


def test_disk_mode_equals_legacy_explicit_args(hermetic_vault):
    """(f) For identical content, the legacy explicit-args call and the disk
    mode call produce the same result (disk grants == session arg, disk
    ceiling == workspace_permissions arg)."""
    grants = {
        "filesystem": "write",
        "git": "write",
        "network": "write",
        "container": True,
    }
    ceiling = {"filesystem": "write", "git": "read", "network": "write"}

    ws_id, sid = "ws-f", "sess-1"
    write_session_permissions(hermetic_vault, ws_id, sid, dict(grants))
    _write_config(hermetic_vault, ws_id, dict(ceiling))

    legacy = get_effective_permissions(
        SessionPermissions(**grants),
        _FULL_CAPS,
        dict(ceiling),
    )
    disk = get_effective_permissions(
        SessionPermissions(),  # ignored in disk mode
        _FULL_CAPS,
        session_id=sid,
        workspace_id=ws_id,
    )
    assert disk == legacy
    # Sanity on the shared shape: the legacy read git ceiling and the legacy
    # network "write" bound are both DENIED by the binary ceiling, while
    # filesystem "write" is its grain's own top token (a permit).
    assert legacy["git"] == _GIT_ALL_DENY
    assert legacy["filesystem"] == _FS_ALLOW_ALL
    assert legacy["network"] == {"use": "deny"}
    assert legacy["container"] == {"use": "allow"}


def test_disk_ids_win_over_explicit_workspace_permissions(hermetic_vault):
    """(g) Precedence rule (Edge 2 Change 4): when BOTH ids are supplied the
    disk read is authoritative — an explicit in-memory ``workspace_permissions``
    dict no longer wins; the stored grant profile + ceiling are used instead."""
    ws_id, sid = "ws-g", "sess-1"
    # Disk state that allows write (grant + ceiling both write).
    write_session_permissions(
        hermetic_vault, ws_id, sid,
        {"filesystem": "write", "git": "write"},
    )
    _write_config(
        hermetic_vault, ws_id,
        {"filesystem": "write", "git": "write"},
    )

    # A DIVERGENT explicit ceiling (read) supplied ALONGSIDE both ids: before
    # Edge 2 Change 4 this won; now the disk read governs -> write.
    eff = get_effective_permissions(
        SessionPermissions(filesystem="write", git="write"),
        _FULL_CAPS,
        {"filesystem": "read", "git": "read"},  # explicit ceiling — ignored
        session_id=sid,
        workspace_id=ws_id,
    )
    assert eff["filesystem"] == _FS_ALLOW_ALL  # disk wins, NOT the explicit "read"
    assert eff["git"] == _GIT_BRANCH_WRITE
    assert eff["container"] == {"use": "deny"}

    # Control: with NO ids the in-memory path still governs, so the explicit
    # read ceilings apply as before -- and, being legacy BOUNDS, they DENY.
    legacy = get_effective_permissions(
        SessionPermissions(filesystem="write", git="write"),
        _FULL_CAPS,
        {"filesystem": "read", "git": "read"},
    )
    assert legacy["filesystem"] == {"read": "deny", "write": "deny"}
    assert legacy["git"] == _GIT_ALL_DENY


def test_disk_mode_schema_invalid_ceiling_fails_closed(hermetic_vault, monkeypatch):
    """A schema-invalid capped profile must fail CLOSED, not keep the grant.

    R2/S4: when applying the workspace ceiling yields a dict that is not a
    schema-valid ``SessionPermissions`` profile, the session collapses to the
    deny-all ``_DISK_FAIL_CLOSED_SESSION``.  The resulting effective profile
    is all-banned AND carries NO ceiling annotation (the annotation is
    suppressed for the fail-closed session).
    """
    ws_id, sid = "ws-s4", "sess-1"
    write_session_permissions(
        hermetic_vault, ws_id, sid,
        {"filesystem": "write", "git": "write"},
    )
    _write_config(hermetic_vault, ws_id, {"filesystem": "write", "git": "write"})

    # Force the ceiling pass to produce a schema-INVALID profile.
    monkeypatch.setattr(
        "security.security_gate.apply_workspace_ceiling",
        lambda workspace_permissions, raw: {
            "filesystem": "not-a-level",
            "git": 123,
            "network": object(),
            "mcp": ["nope"],
            "container": "maybe",
            "host_bash": None,
        },
    )

    eff = get_effective_permissions(
        SessionPermissions(),  # ignored in disk mode
        _FULL_CAPS,
        session_id=sid,
        workspace_id=ws_id,
    )

    assert eff == ALL_BANNED  # (a) deny-all session
    # (b) NO ceiling annotation attached: the fail-closed deny-all was caused
    # by an unusable ceiling, not a legitimate reduction, so the result must
    # NOT carry the _ceiling_annotations provenance attribute.
    assert getattr(eff, "_ceiling_annotations", None) in (None, {})


# ── B5: the fail-closed CEILING must deny ``mcp`` too ────────────────────────
def test_disk_fail_closed_ceiling_bans_mcp():
    """The paired fail-closed sentinels must cover the SAME six resources.

    ``_DISK_FAIL_CLOSED_CEILING`` must ban ``mcp`` exactly like
    ``_DISK_FAIL_CLOSED_SESSION`` does, so a fail-closed ceiling is genuinely
    deny-all: applied over a permissive ``mcp`` grant it must cap ``mcp`` to
    ``banned`` (an unreadable ceiling denies ``mcp`` rather than leaving it
    uncapped).  RED before ``mcp`` is added to the ceiling.  The sentinel is a
    real BINARY ceiling, so its value for each grain is the JSON bool ``False``
    -- the ceiling is reinterpreted by ``apply_workspace_ceiling``, which emits
    the grain's deny token (``banned``) on the session side.
    """
    from security import security_gate as sg
    from security.security_gate import apply_workspace_ceiling

    # (1) Structural: the ceiling covers the same resources as the session.
    session_keys = set(sg._DISK_FAIL_CLOSED_SESSION.model_dump())
    assert set(sg._DISK_FAIL_CLOSED_CEILING) == session_keys
    assert sg._DISK_FAIL_CLOSED_CEILING["mcp"] is False

    # (2) Behavioural: used as a ceiling over a permissive ``mcp`` grant, the
    # fail-closed ceiling caps ``mcp`` to ``banned`` (an absent key = fail-open,
    # the grant would survive).
    capped = apply_workspace_ceiling(sg._DISK_FAIL_CLOSED_CEILING, {"mcp": "full"})
    assert capped["mcp"] == "banned"


# ── B4: the module fail-policy has two directions ────────────────────────────
def test_fail_policy_unknown_io_is_fail_closed(hermetic_vault):
    """The *I/O* direction of the module fail-policy.

    Contrast the *value* direction, which is fail-OPEN.

    An unreadable/missing on-disk configuration (here: NO ``config.json``, so
    no ceiling is readable) must resolve to the most-restrictive sentinel --
    fail-CLOSED -- even though the session GRANT sidecar is perfectly
    readable.  The unreadable I/O is what forces the deny-all shape; a mere
    unknown ceiling *value* never would.
    """
    ws_id, sid = "ws-b4io", "sess-1"
    # A readable GRANT sidecar only -- the ceiling/config I/O is what fails.
    write_session_permissions(
        hermetic_vault, ws_id, sid,
        {"filesystem": "write", "git": "write", "network": "write"},
    )
    eff = get_effective_permissions(
        SessionPermissions(),  # ignored in disk mode
        _FULL_CAPS,
        session_id=sid,
        workspace_id=ws_id,
    )
    # Most-restrictive sentinel: the deny-all six-key shape, never a grant,
    # despite the permissive grant sidecar above.
    assert eff == ALL_BANNED
    # Distinct from the existing pins: the fail-closed result NAMES its I/O
    # cause, proving the deny-all came from the unreadable I/O path (not from a
    # legitimate ceiling reduction) -- this is the fail-CLOSED half of the
    # policy that fail-OPENS for an unknown ceiling *value*.
    assert getattr(eff, "_fail_closed_reason", "") != ""
