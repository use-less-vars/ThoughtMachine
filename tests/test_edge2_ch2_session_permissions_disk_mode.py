"""Edge-2 / Change-2: session permission helper now resolves in DISK mode.

The REST helper ``web_ui.backend.session_routes._compute_effective_session_permissions``
used to compute a *hybrid* effective profile: the session grants were taken from
the in-memory ``raw_perms`` argument while only the workspace ceiling was read
from disk, and an unreadable ceiling (missing / corrupt ``config.json``) was
swallowed as "no ceiling" (``{}``) -- a FAIL-OPEN grant.

After the migration the helper delegates to the security gate's **disk mode**
(``get_effective_permissions(SessionPermissions(), caps, session_id=..., workspace_id=...)``),
where BOTH the session grant profile and the workspace ceiling come from the
vault permission store and a store read failure fails CLOSED.

Differential (confirmed against the pre-migration helper):

* readable ``config.json`` (with or without a ``permissions`` key) -- hybrid and
  disk agree exactly (same grants, same ceiling);
* a legacy session record with NO sidecar is no longer a grant source: the
  sidecar-only store read fails, so the helper fails CLOSED to the all-banned
  profile (the retired metadata fallback is never consulted);
* the other divergence: a MISSING or CORRUPT ``config.json`` -- hybrid returned the
  stored grants (filesystem/git ``write`` pass through), disk fails CLOSED to the
  all-banned profile.

Those two unreadable-config cases are the RED tests below (they fail against the
pre-migration hybrid helper and pass once the helper uses disk mode).

All tests build a hermetic vault under ``tmp_path`` and point
``THOUGHTMACHINE_VAULT_ROOT`` at it, so the real vault is never touched.
"""

import json
import sys
from pathlib import Path

# Add project root so that imports work (same pattern as sibling tests).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from web_ui.backend import session_routes  # noqa: E402
from web_ui.backend.session_routes import (  # noqa: E402
    _compute_effective_session_permissions as _effective,
)

WS_ID = "ws-a"
SESSION_ID = "sess-1"

# Deny-all / fail-closed shape produced by the gate's disk-mode sentinel: an
# ENTRY MAP per catalog resource, every entry present and explicitly ``deny``
# (SUPERSEDES the nine-resource legacy scalar dict: ``filesystem: "banned"``,
# ``container: False``, ... -- the effective profile is an entry map now).
FAIL_CLOSED = {
    "filesystem": {"read": "deny", "write": "deny"},
    "network": {"use": "deny"},
    "container": {"use": "deny"},
    "git": {
        "read": "deny",
        "commit_on_feature_branches": "deny",
        "commit_all_branches": "deny",
        "push": "deny",
    },
    "mcp": {"connect": "deny", "call": "deny"},
    "host_bash": {"use": "deny"},
    "ci": {"read": "deny"},
    "visual": {"view": "deny"},
    "credential": {"use": "deny"},
    "ee_solver": {"use": "deny"},
}


# ---------------------------------------------------------------------------
# Helpers: build a hermetic vault layout under tmp_path
# ---------------------------------------------------------------------------


def _vault(tmp_path, monkeypatch) -> Path:
    vault = tmp_path / "vault"
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(vault))
    return vault


def _write_config(vault, permissions=None, *, corrupt=False) -> Path:
    cfg = Path(vault) / "workspaces" / WS_ID / "config.json"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    if corrupt:
        cfg.write_text("{ not json !!!", encoding="utf-8")
        return cfg
    payload = {"purpose": "coding"}
    if permissions is not None:
        payload["permissions"] = permissions
    cfg.write_text(json.dumps(payload), encoding="utf-8")
    return cfg


def _write_grants_sidecar(vault, grants) -> Path:
    sidecar = (
        Path(vault) / "workspaces" / WS_ID / "sessions" / SESSION_ID / "permissions.json"
    )
    sidecar.parent.mkdir(parents=True, exist_ok=True)
    sidecar.write_text(json.dumps(grants), encoding="utf-8")
    return sidecar


def _write_permissive_capabilities(vault) -> Path:
    """Seed a fully-permissive ``capabilities.json`` for the workspace.

    These tests pin the *session / workspace-ceiling* axis.  The capabilities
    the gate merges in are resolved by
    ``security.security_gate.get_workspace_capabilities``, which is fail-closed:
    with no capabilities file the workspace resolves to the deny-everything
    profile, whose denials short-circuit the session-grant entry maps this
    suite asserts -- the capability axis would then be deciding the outcome
    under test.  Seeding the permissive profile keeps that axis neutral so
    what is
    observed is the deny decided by the session-grants x workspace-ceiling
    merge.
    """
    caps = Path(vault) / "workspaces" / WS_ID / "capabilities.json"
    caps.parent.mkdir(parents=True, exist_ok=True)
    caps.write_text(
        json.dumps(
            {
                "allow_network": True,
                "allow_docker": True,
                "filesystem_write": True,
                "git_available": True,
            }
        ),
        encoding="utf-8",
    )
    return caps


# ---------------------------------------------------------------------------
# Agreement with disk mode when the store is readable
# ---------------------------------------------------------------------------


def test_binary_ceiling_permits_or_denies_session_grants(tmp_path, monkeypatch):
    """The workspace ceiling is BINARY (design §4): it permits or denies a whole
    grain and can express no level bound.

    A PERMITTING ceiling (``True``) lets the session's own grant stand -- the
    retired level-cap model narrowed filesystem/git ``write`` -> ``read`` here;
    a DENYING ceiling (``False``) denies the grain however wide the session
    grant is.  Both readings match the gate's own disk-mode resolution.
    """
    vault = _vault(tmp_path, monkeypatch)
    _write_permissive_capabilities(vault)
    _write_config(vault, permissions={"filesystem": True, "git": True})
    _write_grants_sidecar(vault, {"filesystem": "write", "git": "write"})

    effective = dict(_effective(WS_ID, SESSION_ID))

    # The stored ``filesystem``/``git`` ``write`` grants are migrated on read
    # (never widened: ``git:push`` stays ``deny``) and the effective profile is
    # the entry map.
    assert effective == {
        "filesystem": {"read": "allow", "write": "allow"},
        "network": {"use": "deny"},
        "container": {"use": "deny"},
        "git": {
            "read": "allow",
            "commit_on_feature_branches": "allow",
            "commit_all_branches": "allow",
            "push": "deny",
        },
        "mcp": {"connect": "deny", "call": "deny"},
        "host_bash": {"use": "deny"},
        "ci": {"read": "deny"},
        "visual": {"view": "deny"},
        "credential": {"use": "deny"},
        "ee_solver": {"use": "deny"},
    }

    # True differential: identical to the gate's disk-mode call.
    from security.security_gate import get_effective_permissions
    from thoughtmachine.security import SessionPermissions
    from thoughtmachine.workspace_capabilities import (
        WorkspaceCapabilities,
        load_workspace_capabilities,
    )

    caps = load_workspace_capabilities(WS_ID) or WorkspaceCapabilities.default()
    expected = get_effective_permissions(
        SessionPermissions(), caps, session_id=SESSION_ID, workspace_id=WS_ID
    )
    assert effective == dict(expected)

    # A DENYING ceiling denies the grain outright, whatever the session granted.
    _write_config(vault, permissions={"filesystem": False, "git": False})
    assert dict(_effective(WS_ID, SESSION_ID)) == FAIL_CLOSED


def test_config_without_permissions_key_fails_closed(tmp_path, monkeypatch):
    """A ``config.json`` with no ``permissions`` key fails CLOSED.

    Re-pinned to the fail-closed contract: an ABSENT ``permissions`` key and an
    explicit ``permissions: {}`` are indistinguishable -- both leave the
    workspace ceiling unspecified, so the gate denies all rather than passing
    the stored session grants through unchanged (the retired reading treated a
    missing key as a legitimate empty ceiling -- a FAIL-OPEN grant).
    """
    vault = _vault(tmp_path, monkeypatch)
    _write_permissive_capabilities(vault)
    _write_config(vault)  # no "permissions" key
    _write_grants_sidecar(vault, {"filesystem": "write", "git": "write"})

    assert dict(_effective(WS_ID, SESSION_ID)) == FAIL_CLOSED


def test_legacy_record_without_sidecar_fails_closed(tmp_path, monkeypatch):
    """A legacy session record that carries grants but has NO sidecar is no
    longer a grant source for reads: the sidecar-only store read fails, so the
    helper fails CLOSED to the all-banned profile -- even though a PERMITTING
    binary ceiling is present."""
    vault = _vault(tmp_path, monkeypatch)
    _write_permissive_capabilities(vault)
    # A PERMITTING ceiling: the sidecar-less session still fails CLOSED.
    _write_config(vault, permissions={"filesystem": True, "git": True})
    sessions = Path(vault) / "workspaces" / WS_ID / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    (sessions / "my-session_ab12cd.json").write_text(
        json.dumps(
            {
                "session_id": SESSION_ID,
                "name": "my-session",
                "metadata": {
                    "session_config": {
                        "session_permissions": {
                            "filesystem": "write",
                            "git": "write",
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    assert dict(_effective(WS_ID, SESSION_ID)) == FAIL_CLOSED


# ---------------------------------------------------------------------------
# RED: an unreadable workspace config must fail CLOSED (not fall open)
# ---------------------------------------------------------------------------


def test_corrupt_workspace_config_fails_closed(tmp_path, monkeypatch):
    """A corrupt ``config.json`` makes the store read fail -> deny-all profile.

    Pre-migration the hybrid helper swallowed the ceiling error as ``{}`` and
    returned the stored ``filesystem``/``git`` ``write`` grants (FAIL-OPEN);
    post-migration the disk-mode store read fails CLOSED.
    """
    vault = _vault(tmp_path, monkeypatch)
    _write_permissive_capabilities(vault)
    _write_config(vault, corrupt=True)
    _write_grants_sidecar(vault, {"filesystem": "write", "git": "write"})

    effective = dict(_effective(WS_ID, SESSION_ID))

    assert effective == FAIL_CLOSED


def test_missing_workspace_config_fails_closed(tmp_path, monkeypatch):
    """A missing ``config.json`` (no workspace dir config at all) likewise fails
    CLOSED rather than passing the stored grants through."""
    vault = _vault(tmp_path, monkeypatch)
    # No config.json written at all -- only the readable grants sidecar.
    _write_permissive_capabilities(vault)
    _write_grants_sidecar(vault, {"filesystem": "write", "git": "write"})

    assert dict(_effective(WS_ID, SESSION_ID)) == FAIL_CLOSED


def test_fail_closed_result_carries_no_ceiling_provenance(tmp_path, monkeypatch):
    """The fail-closed sentinel is not attributed to a legitimate ceiling
    reduction, so the provenance annotation stays empty."""
    vault = _vault(tmp_path, monkeypatch)
    _write_config(vault, corrupt=True)
    _write_grants_sidecar(vault, {"filesystem": "write", "git": "write"})

    effective = _effective(WS_ID, SESSION_ID)
    provenance = session_routes._ceiling_provenance(effective)

    assert provenance["workspace_ceiling"] == {}
    assert provenance["contradictions"] == []
