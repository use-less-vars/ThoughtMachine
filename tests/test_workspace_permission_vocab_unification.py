"""
Tests for workspace permission vocabulary unification.

Covers the unified per-resource vocabularies accepted by the workspace
permission validator (``validate_workspace_permissions``), the BINARY ceiling
applied by the security gate (``apply_workspace_ceiling`` /
``get_effective_permissions``): a ceiling PERMITS the whole grain (``True``,
or the grain's top token) or DENIES it (``False``, or an honest deny token)
and never caps a level, the boolean ``container`` ceiling everywhere
(catalog defaults, purpose presets, validator), and a full PUT /permissions
roundtrip proving a legacy ``docker`` string ceiling persists as the
canonical ``container`` boolean.

The ceiling surface is the six canonical workspace resources
``container | network | filesystem | git | mcp | host_bash``: the legacy
grains ``git_read`` / ``git_write`` / ``system`` / ``execution`` were
removed and are rejected fail-closed by the validator (``git_read`` /
``git_write`` with a hint pointing at ``git``); the security gate no
longer recognises them as ceiling keys.

The second half of the module pins the unified 4-value *session* vocabulary
for ``filesystem`` (``banned | read | ask | write``): ``ask`` is a
first-class storable level, and the session-grant whitelist
``security.resource_catalog.RESOURCE_CATALOG`` -- consumed by
``coerce_resource_permissions`` on every session-permission read/write --
must include it so a stored ``filesystem: ask`` grant survives round-trip
instead of being silently dropped back to the safe default.
"""

from __future__ import annotations

import sys

# sys.path is prepared by tests/conftest.py, which derives the repo root from
# this checkout's own __file__.  Never insert a literal container path here:
# "/workspace" resolves to the PARENT checkout when the suite runs from a git
# worktree, so the module imported another tree's security/tools/agent and still
# went green.  Pinned by tests/test_import_provenance.py.
# Kept: the sandbox-only /tmp/stubs fake agent package is still put first.
_stubs_path = "/tmp/stubs"
if _stubs_path in sys.path:
    sys.path.remove(_stubs_path)
sys.path.insert(0, _stubs_path)

import json
import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agent.config.resource_catalog import validate_workspace_permissions
from agent.config.workspace_purpose import apply_purpose_preset
from security.permission_axis import migrate_legacy_ask
from security.resource_catalog import RESOURCE_CATALOG, coerce_resource_permissions
from security.security_gate import apply_workspace_ceiling, get_effective_permissions
from thoughtmachine.security import SessionPermissions
from thoughtmachine.workspace_capabilities import WorkspaceCapabilities


# --------------------------------------------------------------------------
# Validator: unified vocabulary acceptance
# --------------------------------------------------------------------------

def test_validator_accepts_container_booleans():
    """Canonical container booleans pass through verbatim (no errors)."""
    for value in (True, False):
        normalized, errors = validate_workspace_permissions({"container": value})
        assert errors == []
        assert normalized == {"container": value}


def test_validator_accepts_docker_alias_normalisation():
    """docker is a legacy alias of container: its top spelling permits the
    grain and persists as ``container: True``; a string level the boolean
    ceiling cannot express is refused (fail-closed), never silently mapped."""
    normalized, errors = validate_workspace_permissions({"docker": "write"})
    assert errors == []
    assert normalized == {"container": True}

    normalized, errors = validate_workspace_permissions({"docker": "ask"})
    assert normalized == {}
    assert len(errors) == 1
    assert "resource 'docker' (legacy alias of 'container')" in errors[0]
    assert "unknown ceiling token" in errors[0]


def test_validator_accepts_own_scale_top_tokens():
    """Each grain's TOP / unrestricted token resolves to the boolean that
    permits the whole grain -- the only ceiling a BINARY ceiling expresses.

    A level BOUND (``mcp: connect``, ``git: write_on_feature_branch``) is NOT
    accepted: see the bound-rejection test below.
    """
    for resource, token in (
        ("mcp", "full"),
        ("git", "write"),
        ("host_bash", "allow"),
        ("network", "outbound"),
        ("filesystem", "write"),
        ("ci", "read"),
        ("credential", "use"),
        ("visual", "view"),
    ):
        normalized, errors = validate_workspace_permissions({resource: token})
        assert errors == [], (resource, token, errors)
        assert normalized == {resource: True}, (resource, token, normalized)


def test_validator_rejects_legacy_level_bound_fail_closed():
    """A legacy level BOUND cannot be expressed by a binary ceiling: it is
    refused by name and the grain is DENIED -- never read as a permit."""
    for resource, bound in (("mcp", "connect"), ("git", "write_on_feature_branch")):
        normalized, errors = validate_workspace_permissions({resource: bound})
        assert normalized == {}
        assert len(errors) == 1
        assert "the binary ceiling has no level caps" in errors[0]


# --------------------------------------------------------------------------
# Validator: rejection with canonical per-resource level lists
# --------------------------------------------------------------------------

def test_validator_rejects_mcp_level_outside_own_scale():
    normalized, errors = validate_workspace_permissions({"mcp": "banana"})
    assert normalized == {}
    assert len(errors) == 1
    assert "resource 'mcp'" in errors[0]
    assert "unknown ceiling token" in errors[0]
    assert "the ceiling is BINARY (true/false)" in errors[0]


def test_validator_rejects_git_level_outside_own_scale():
    """git's canonical ceiling scale includes the branch-restricted write
    tier but no split grains: a level outside it is rejected."""
    normalized, errors = validate_workspace_permissions({"git": "banana"})
    assert normalized == {}
    assert len(errors) == 1
    assert "resource 'git'" in errors[0]
    assert "unknown ceiling token" in errors[0]
    assert "the ceiling is BINARY (true/false)" in errors[0]


def test_validator_rejects_legacy_split_git_grains_fail_closed():
    """The removed git_read/git_write ceiling grains are rejected with a
    precise legacy hint naming the canonical replacement -- never accepted
    as workspace ceilings."""
    for grain in ("git_write", "git_read"):
        normalized, errors = validate_workspace_permissions({grain: "write"})
        assert normalized == {}
        assert len(errors) == 1
        assert f"legacy permission resource '{grain}' is no longer supported; use 'git'" in errors[0]


def test_validator_rejects_container_string_booleans_only():
    """container accepts booleans only: any string level -- even a legacy
    'ask'/'full' form -- is rejected fail-closed (the docker alias is the
    only legacy string path, and it normalises to a container boolean)."""
    for value in ("banana", "ask", "full"):
        normalized, errors = validate_workspace_permissions({"container": value})
        assert normalized == {}
        assert len(errors) == 1
        assert f"invalid level '{value}' for resource 'container'" in errors[0]
        assert "expected a boolean" in errors[0]


def test_validator_rejects_unknown_resource():
    normalized, errors = validate_workspace_permissions({"nope": "write"})
    assert normalized == {}
    assert errors == ["unknown resource 'nope'"]


# --------------------------------------------------------------------------
# Gate: workspace ceilings for mcp (banned < connect < full)
# --------------------------------------------------------------------------

class TestWorkspaceCeilingMcp:
    """apply_workspace_ceiling over the mcp ceiling key."""

    def test_mcp_banned_ceiling_caps_full(self):
        result = apply_workspace_ceiling({"mcp": "banned"}, {"mcp": "full"})
        assert result == {"mcp": "banned"}

    def test_mcp_connect_ceiling_denies_the_grain(self):
        # 'connect' is a level BOUND of mcp, not its top token: a binary
        # ceiling cannot cap a session grant to that tier, and reading the
        # bound as a permit would WIDEN the session it was capping.  It
        # therefore DENIES the grain.
        result = apply_workspace_ceiling({"mcp": "connect"}, {"mcp": "full"})
        assert result == {"mcp": "banned"}

    def test_mcp_full_ceiling_keeps_full(self):
        result = apply_workspace_ceiling({"mcp": "full"}, {"mcp": "full"})
        assert result == {"mcp": "full"}

    def test_mcp_full_ceiling_keeps_connect_session_grant(self):
        # The more restrictive session grant (connect) stands under a full
        # ceiling -- a ceiling never raises a session value.
        result = apply_workspace_ceiling({"mcp": "full"}, {"mcp": "connect"})
        assert result == {"mcp": "connect"}

    def test_mcp_unknown_ceiling_level_fails_closed(self):
        # 'read' is not on the mcp ceiling scale (banned/connect/full), so it
        # is an UNKNOWN VALUE for a known resource: it now fails CLOSED -- the
        # session grant is denied instead of standing at 'full'.
        result = apply_workspace_ceiling({"mcp": "read"}, {"mcp": "full"})
        assert result == {"mcp": "banned"}


def test_ceiling_key_mcp_emits_no_warning(caplog):
    """mcp is a recognised ceiling key: no 'ignoring workspace ceiling'
    warning is emitted for it."""
    with caplog.at_level(logging.WARNING, logger="security.security_gate"):
        apply_workspace_ceiling({"mcp": "banned"}, {"mcp": "full"})
    warnings = [
        r.getMessage()
        for r in caplog.records
        if "ignoring workspace ceiling" in r.getMessage()
    ]
    assert warnings == []


# --------------------------------------------------------------------------
# get_effective_permissions wiring for the unified vocabulary
# --------------------------------------------------------------------------

class TestEffectivePermissionsUnifiedVocabWiring:
    """get_effective_permissions caps canonical-resource session grants."""

    @staticmethod
    def _session():
        return SessionPermissions(
            mcp="connect",
            filesystem="write",
        )

    def test_mcp_and_filesystem_ceilings_applied(self):
        # BINARY ceilings: False denies the mcp grain; True permits the
        # filesystem grain, which leaves the session grant (legacy
        # filesystem="write") standing on both of its entries.
        workspace = WorkspaceCapabilities()
        eff = get_effective_permissions(
            self._session(),
            workspace,
            {"mcp": False, "filesystem": True},
        )
        # Old pin: eff["mcp"] == "banned" (legacy scalar) -> entry map, both
        # entries denied (the ceiling denies the whole mcp grain).
        assert eff["mcp"] == {"call": "deny", "connect": "deny"}
        # Old pin: eff["filesystem"] == "write" (legacy scalar) -> entry map.
        assert eff["filesystem"] == {"read": "allow", "write": "allow"}
        # Effective permissions always carry the full canonical set
        # (ee_solver is a canonical resource in its own right).
        assert set(eff.keys()) == {
            "container", "network", "filesystem", "git", "mcp", "host_bash",
            "ci", "credential", "visual", "ee_solver",
        }

    def test_mcp_connect_ceiling_denies_the_grain(self):
        # A legacy ``connect`` ceiling is a BOUND the binary ceiling cannot
        # express: it DENIES the grain instead of passing the grant through.
        workspace = WorkspaceCapabilities()
        eff = get_effective_permissions(
            self._session(), workspace, {"mcp": "connect"}
        )
        # Old pin: eff["mcp"] == "banned" (legacy scalar) -> entry map, both
        # entries denied.
        assert eff["mcp"] == {"call": "deny", "connect": "deny"}

    def test_mcp_full_ceiling_leaves_connect_grant_standing(self):
        workspace = WorkspaceCapabilities()
        eff = get_effective_permissions(self._session(), workspace, {"mcp": "full"})
        # Old pin: eff["mcp"] == "connect" (legacy scalar) -> entry map: the
        # legacy grant mcp="connect" expands to connect:allow only, so the
        # untouched ``call`` entry is an explicit deny.
        assert eff["mcp"] == {"call": "deny", "connect": "allow"}


# --------------------------------------------------------------------------
# Purpose presets: boolean container False everywhere
# --------------------------------------------------------------------------

def test_purpose_presets_container_is_false():
    """coding/research/general all resolve container to the boolean False."""
    for purpose in ("coding", "research", "general"):
        merged = apply_purpose_preset(purpose)
        assert merged["container"] is False, purpose


# --------------------------------------------------------------------------
# PUT /permissions roundtrip: docker string grant -> container boolean
# --------------------------------------------------------------------------

def test_put_permissions_docker_write_roundtrip(tmp_path, monkeypatch):
    """PUT /permissions {'docker': 'write'} persists and serves back the
    canonical {'container': True}; invalid unified-vocab levels 422."""
    vault = tmp_path / "vault"
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(vault))
    proj = tmp_path / "project"
    proj.mkdir()
    monkeypatch.setattr(
        "web_ui.backend.workspace_routes._confine_to_home", lambda p: str(proj)
    )

    from web_ui.backend.workspace_routes import router

    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        resp = client.post(
            "/api/workspace", json={"path": str(proj), "purpose": "general"}
        )
        assert resp.status_code == 201
        data = resp.json()
        ws_id = data["workspace_id"]
        assert data["permissions"]["container"] is False

        put = client.put(
            f"/api/workspace/{ws_id}/permissions",
            json={"permissions": {"docker": "write"}},
        )
        assert put.status_code == 200
        put_data = put.json()
        assert put_data["permissions"] == {"container": True}
        assert put_data["risk"]["level"] in ("low", "medium", "high")

        get = client.get(f"/api/workspace/{ws_id}/permissions")
        assert get.status_code == 200
        assert get.json()["permissions"] == {"container": True}

        bad = client.put(
            f"/api/workspace/{ws_id}/permissions",
            json={"permissions": {"mcp": "banana"}},
        )
        assert bad.status_code == 422
        errors = bad.json()["detail"]["errors"]
        assert len(errors) == 1
        assert "unknown ceiling token" in errors[0]

    saved = json.loads(
        (vault / "workspaces" / ws_id / "config.json").read_text(encoding="utf-8")
    )
    assert saved["permissions"] == {"container": True}


# --------------------------------------------------------------------------
# Session vocabulary for ``filesystem``: ``ask`` is a first-class level
# --------------------------------------------------------------------------

_CATALOG_LOGGER = "security.resource_catalog"

#: The unified session vocab for ``filesystem`` -- exactly these four levels.
_FILESYSTEM_SESSION_VOCAB = {"banned", "read", "ask", "write"}


def test_filesystem_session_vocab_is_exactly_four_values():
    # Loud on any fifth/stray value: the session vocab is exactly these four.
    assert set(RESOURCE_CATALOG["filesystem"]) == _FILESYSTEM_SESSION_VOCAB


def test_filesystem_ask_survives_coercion(caplog):
    with caplog.at_level(logging.WARNING, logger=_CATALOG_LOGGER):
        clean = coerce_resource_permissions({"filesystem": "ask", "git": "read"})
    # Old pin: clean == {"filesystem": migrate_legacy_ask("filesystem", "ask"),
    # "git": "read"} -> entry maps: the legacy scalar ``ask`` expands to the
    # single granted entry (read:ask), the legacy ``read`` to read:allow.
    assert clean == {
        "filesystem": {"read": "ask"},
        "git": {"read": "allow"},
    }
    assert "dropping invalid value" not in caplog.text


@pytest.mark.parametrize("level", ["banned", "read", "ask", "write"])
def test_filesystem_every_documented_level_roundtrips(level, caplog):
    with caplog.at_level(logging.WARNING, logger=_CATALOG_LOGGER):
        clean = coerce_resource_permissions({"filesystem": level})
    # Old pin: clean == {"filesystem": migrate_legacy_ask("filesystem", level)}
    # -> the legacy scalar's entry expansion, pinned as literals per level.
    _expected = {
        "banned": {"read": "deny", "write": "deny"},
        "read": {"read": "allow"},
        "ask": {"read": "ask"},
        "write": {"read": "allow", "write": "allow"},
    }
    assert clean == {"filesystem": _expected[level]}
    assert "dropping invalid value" not in caplog.text


def test_filesystem_junk_value_lands_on_the_deny_token(caplog):
    """An unusable stored grant must deny, never be dropped: a dropped key is
    refilled from the SessionPermissions default (filesystem is ``'read'``),
    which is WIDER than what the stored grant asked for."""
    with caplog.at_level(logging.WARNING, logger=_CATALOG_LOGGER):
        clean = coerce_resource_permissions({"filesystem": "nonsense"})
    # Old pin: clean == {"filesystem": "banned"} -> the deny token now lands
    # on every entry of the resource as an explicit per-entry deny.
    assert clean == {"filesystem": {"read": "deny", "write": "deny"}}
    assert "dropping invalid value" not in caplog.text  # the key is NOT dropped
    # Old pin: assert "deny token 'banned'" in caplog.text -> there is no single
    # deny token any more; the equivalent warning names the junk value, the
    # resource, and that every entry of it is being denied.
    assert "unknown session grant value 'nonsense' for resource 'filesystem'" in caplog.text
    assert "denying every entry of the resource" in caplog.text


def test_session_permissions_model_accepts_filesystem_ask():
    perms = SessionPermissions(filesystem="ask")
    assert perms.filesystem == migrate_legacy_ask("filesystem", "ask")


# --------------------------------------------------------------------------
# A10: the session-grant Literals must match the canonical catalogs by token.
#      The model Literals currently admit a superset token ``full`` that the
#      canonical catalogs omit for ``git`` and ``filesystem``; after the
#      A9b+A10 fold the model must reject it fail-closed.  ``mcp`` legitimately
#      keeps ``full`` (RESOURCE_CATALOG['mcp'] includes it).
# --------------------------------------------------------------------------

from pydantic import ValidationError  # noqa: E402  (append-only block)


def test_session_permissions_git_rejects_full():
    # 'full' is NOT a canonical git level (RESOURCE_CATALOG['git'] /
    # GIT_PERMISSION_LEVELS / PERMISSION_SCHEMA['git'] omit it) -- the model
    # must reject it fail-closed rather than accept a superset token.
    with pytest.raises(ValidationError):
        SessionPermissions(git="full")


@pytest.mark.parametrize(
    "level", ["banned", "ask", "read", "write", "write_on_feature_branch"]
)
def test_session_permissions_git_accepts_every_canonical_level(level):
    assert SessionPermissions(git=level).git == migrate_legacy_ask("git", level)


def test_session_permissions_filesystem_rejects_full():
    # 'full' is NOT a canonical filesystem level (RESOURCE_CATALOG['filesystem']
    # / VALID_PERMISSION_LEVELS / PERMISSION_SCHEMA['filesystem'] omit it) --
    # the model must reject it fail-closed.
    with pytest.raises(ValidationError):
        SessionPermissions(filesystem="full")


@pytest.mark.parametrize("level", ["banned", "read", "ask", "write"])
def test_session_permissions_filesystem_accepts_every_canonical_level(level):
    assert SessionPermissions(filesystem=level).filesystem == migrate_legacy_ask(
        "filesystem", level
    )


def test_session_permissions_mcp_still_accepts_full():
    # 'full' IS a canonical mcp level (RESOURCE_CATALOG['mcp'] includes it):
    # removing the git/filesystem ``full`` superset must NOT touch mcp.
    assert SessionPermissions(mcp="full").mcp == "full"
