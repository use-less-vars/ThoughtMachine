"""
Tests for workspace permission validation and the permissions REST endpoints.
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

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agent.config.resource_catalog import validate_workspace_permissions


def test_workspace_permissions_validation_rejects_unknown():
    """Unknown resources and invalid (non-binary) values are dropped and reported."""
    normalized, errors = validate_workspace_permissions(
        {"git": True, "not_a_resource": "write", "filesystem": "banana"}
    )
    assert normalized == {"git": True}
    assert any("unknown resource 'not_a_resource'" in e for e in errors)
    assert any(
        "resource 'filesystem': workspace ceiling filesystem = 'banana': "
        "unknown ceiling token" in e
        for e in errors
    )

    normalized, errors = validate_workspace_permissions({"git_write": "banana"})
    assert normalized == {}
    assert errors == [
        "legacy permission resource 'git_write' is no longer supported; use 'git'"
    ]


def test_workspace_permissions_validation_docker_alias_write():
    """docker 'write' (legacy top token of the container ceiling) normalises to
    container True with no errors and never survives as a docker key."""
    normalized, errors = validate_workspace_permissions({"docker": "write"})
    assert errors == []
    assert normalized == {"container": True}
    assert "docker" not in normalized


def test_workspace_permissions_validation_docker_alias_banned_and_denied_levels():
    """docker 'banned' is an honest deny (container False, no error); a legacy
    docker LEVEL BOUND (read/ask) is refused BY NAME -- the binary ceiling has
    no level caps, and turning a bound into a permit would widen the grain."""
    normalized, errors = validate_workspace_permissions({"docker": "banned"})
    assert errors == []
    assert normalized == {"container": False}

    for level in ("read", "ask"):
        normalized, errors = validate_workspace_permissions({"docker": level})
        assert normalized == {}, level
        assert len(errors) == 1, (level, errors)
        assert errors[0].startswith(
            "resource 'docker' (legacy alias of 'container'): "
        ), (level, errors)


def test_workspace_permissions_validation_docker_alias_invalid_level():
    """docker with an unknown token errors naming the container alias -- it is
    NEVER reported as 'unknown resource docker'."""
    normalized, errors = validate_workspace_permissions({"docker": "banana"})
    assert normalized == {}
    assert len(errors) == 1
    assert "resource 'docker' (legacy alias of 'container')" in errors[0]
    assert "unknown ceiling token" in errors[0]
    assert "unknown resource" not in errors[0]


def test_workspace_permissions_validation_canonical_container_bool():
    """Canonical container booleans pass through verbatim."""
    normalized, errors = validate_workspace_permissions({"container": True})
    assert errors == []
    assert normalized == {"container": True}
    normalized, errors = validate_workspace_permissions({"container": False})
    assert errors == []
    assert normalized == {"container": False}


def test_workspace_permissions_persist_and_load(tmp_path, monkeypatch):
    """PUT /permissions validates, persists to config.json, and GET reloads it."""
    vault = tmp_path / "vault"
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(vault))
    ws_dir = vault / "workspaces" / "ws-test"
    ws_dir.mkdir(parents=True)
    (ws_dir / "config.json").write_text(
        json.dumps({"purpose": "general", "permissions": {"git": True}}),
        encoding="utf-8",
    )

    from web_ui.backend.workspace_routes import router

    app = FastAPI()
    app.include_router(router)
    saved_ceiling = {"git": True, "host_bash": False}
    with TestClient(app) as client:
        put = client.put(
            "/api/workspace/ws-test/permissions",
            json={"permissions": saved_ceiling},
        )
        assert put.status_code == 200
        data = put.json()
        assert data["permissions"] == saved_ceiling
        assert data["risk"]["level"] in ("low", "medium", "high")

        get = client.get("/api/workspace/ws-test/permissions")
        assert get.status_code == 200
        assert get.json()["permissions"] == saved_ceiling

        bad = client.put(
            "/api/workspace/ws-test/permissions", json={"permissions": {"nope": "write"}}
        )
        assert bad.status_code == 422
        assert bad.json()["detail"]["errors"] == ["unknown resource 'nope'"]

    saved = json.loads((ws_dir / "config.json").read_text(encoding="utf-8"))
    assert saved["permissions"] == saved_ceiling


def test_workspace_permissions_validation_accepts_booleans_and_top_tokens():
    """LITERAL accept table: real booleans are stored verbatim, and the ONLY
    legacy strings still accepted are each grain's top/unrestricted token
    (-> True) or an honest deny token (-> False)."""
    for entry in (
        {"git": True},
        {"git": False},
        {"filesystem": True},
        {"filesystem": False},
        {"network": True},
        {"network": False},
        {"mcp": True},
        {"mcp": False},
        {"host_bash": True},
        {"host_bash": False},
        {"ci": True},
        {"credential": True},
        {"visual": True},
        {"container": True},
        {"container": False},
    ):
        normalized, errors = validate_workspace_permissions(entry)
        assert errors == [], entry
        assert normalized == entry, entry

    allowed_tokens = [
        ({"git": "write"}, {"git": True}),
        ({"filesystem": "write"}, {"filesystem": True}),
        ({"filesystem": "full"}, {"filesystem": True}),
        ({"network": "outbound"}, {"network": True}),
        ({"mcp": "full"}, {"mcp": True}),
        ({"host_bash": "allow"}, {"host_bash": True}),
        ({"ci": "read"}, {"ci": True}),
        ({"credential": "use"}, {"credential": True}),
        ({"visual": "view"}, {"visual": True}),
        ({"git": "banned"}, {"git": False}),
        ({"filesystem": "deny"}, {"filesystem": False}),
        ({"network": "none"}, {"network": False}),
        ({"mcp": "false"}, {"mcp": False}),
    ]
    for entry, expected in allowed_tokens:
        normalized, errors = validate_workspace_permissions(entry)
        assert errors == [], entry
        assert normalized == expected, entry


def test_workspace_permissions_validation_rejects_legacy_bounds_ask_and_unknown():
    """A level BOUND, an ``ask`` ceiling and an unknown token are all rejected
    with the named report line (fail closed -- never silently a permit)."""
    bound = "the binary ceiling has no level caps"
    ask = "'ask' is a session-level level and never a ceiling"
    unknown = "unknown ceiling token"
    rejected = [
        ({"git": "read"}, bound),
        ({"git": "write_on_feature_branch"}, bound),
        ({"git": "write_feature_branches"}, bound),
        ({"filesystem": "read"}, bound),
        ({"filesystem": "ask"}, ask),
        ({"network": "write"}, bound),
        ({"network": "ask"}, ask),
        ({"network": "read"}, unknown),
        ({"mcp": "connect"}, bound),
        ({"mcp": "ask"}, unknown),
        ({"host_bash": "ask"}, ask),
        ({"host_bash": "read"}, unknown),
        ({"visual": "ask"}, ask),
        ({"ci": "write"}, unknown),
        ({"credential": "bannedx"}, unknown),
    ]
    for entry, message in rejected:
        key = next(iter(entry))
        normalized, errors = validate_workspace_permissions(entry)
        assert normalized == {}, entry
        assert len(errors) == 1, (entry, errors)
        assert errors[0].startswith(f"resource '{key}': "), (entry, errors)
        assert message in errors[0], (entry, errors)


def test_workspace_permissions_validation_container_rejects_all_string_forms():
    """container is a real-boolean ceiling: every string form is rejected
    (pre-catalog vocab and JSON-stringified booleans alike)."""
    for value in ("ask", "write", "banned", "read", "full", "true", "1"):
        normalized, errors = validate_workspace_permissions({"container": value})
        assert normalized == {}, value
        assert any(
            "invalid level %r for resource 'container' (expected a boolean)" % value in e
            for e in errors
        ), (value, errors)


from security.permission_axis import level_satisfies
from security.resource_catalog import GRANT_LEVEL_TIERS, tier_rank
from security.security_gate import apply_workspace_ceiling, get_effective_permissions
from thoughtmachine.security import SessionPermissions
from thoughtmachine.workspace_capabilities import WorkspaceCapabilities

from web_ui.backend import config_manager


def test_grant_level_tiers_order_read_strictly_below_ask():
    """A2: on the git grain's tier ladder ``read`` is STRICTLY LESS PERMISSIVE
    than ``ask`` -- an ``ask`` grant opens an interactive-approval path that
    ``read`` does not -- so its tier index must be strictly lower.

    The comparison is PER GRAIN (``GRANT_LEVEL_TIERS`` ranked by
    ``tier_rank``): the flat cross-grain ``GRANT_LEVEL_RANKS`` table is a
    legacy shim and no grant decision reads it any more."""
    assert tier_rank("git", "read") < tier_rank("git", "ask")
    # Anchor the surrounding corrected order so a bad re-rank is caught too.
    assert (
        tier_rank("git", "banned")
        < tier_rank("git", "read")
        < tier_rank("git", "ask")
        < tier_rank("git", "write")
    )
    assert (
        tier_rank("git", "write")
        == tier_rank("git", "write_on_feature_branch")
    )
    # ``outbound`` and ``full`` are the TOP tiers of DIFFERENT grains now
    # (network / mcp): each closes its own ladder, and neither satisfies the
    # other (a cross-grain pair fails CLOSED).
    assert tier_rank("network", "outbound") == len(GRANT_LEVEL_TIERS["network"]) - 1
    assert tier_rank("mcp", "full") == len(GRANT_LEVEL_TIERS["mcp"]) - 1
    assert tier_rank("network", "full") is None
    assert tier_rank("mcp", "outbound") is None


def test_grant_level_tiers_connect_aligns_with_read_tier():
    """Edge 3.1: the mcp ``connect`` grant level sits on the SECOND rung of
    its own ladder -- the position ``read`` holds on the git/filesystem
    ladders, and strictly BELOW the ``ask`` rung those grains carry.  A bare
    ``connect`` grant authorises read-equivalent mcp access, not the
    interactive ``ask`` tier nor the ``write`` tier -- and, being an mcp
    token, it satisfies no other grain's requirement at all."""
    assert tier_rank("mcp", "connect") == 1
    assert tier_rank("mcp", "connect") == tier_rank("git", "read")
    assert tier_rank("mcp", "connect") == tier_rank("filesystem", "read")
    assert tier_rank("mcp", "connect") < tier_rank("git", "ask")
    assert tier_rank("mcp", "connect") < tier_rank("mcp", "full")
    # a bare connect grant satisfies mcp:connect and nothing cross-grain
    assert level_satisfies("mcp", "connect", "connect") is True
    assert level_satisfies("mcp", "connect", "banned") is False
    assert level_satisfies("git", "read", "connect") is False


class TestApplyWorkspaceCeiling:
    """Unit tests for apply_workspace_ceiling (BINARY dict reduction).

    The ceiling is per resource and binary: True permits the grain (the
    session's own level AND policy survive untouched), False denies it
    (``banned``, or ``False`` on the boolean ``container`` grain).  A stored
    legacy level token is read through the single reader
    (``permission_axis.normalize_ceiling``); the tables below are LITERAL so
    the verdicts are pinned, not derived from the reader.
    """

    def test_false_denies_a_write_grant(self):
        result = apply_workspace_ceiling({"filesystem": False}, {"filesystem": "write"})
        assert result == {"filesystem": "banned"}

    def test_true_permits_a_write_grant(self):
        result = apply_workspace_ceiling({"filesystem": True}, {"filesystem": "write"})
        assert result == {"filesystem": "write"}

    def test_true_permits_and_keeps_the_ask_policy(self):
        # A permitting ceiling never flattens a prompt into a silent grant:
        # the session's own level and policy are kept exactly as granted.
        session = {"filesystem": {"level": "write", "policy": "ask"}}
        result = apply_workspace_ceiling({"filesystem": True}, session)
        assert result == {"filesystem": {"level": "write", "policy": "ask"}}

    def test_false_denies_and_collapses_the_ask_policy(self):
        # ``ask`` cannot survive a ceiling that forbids the grain, and the
        # policy on top of "no authority at all" collapses to the flat deny.
        result = apply_workspace_ceiling(
            {"filesystem": False}, {"filesystem": {"level": "write", "policy": "ask"}}
        )
        assert result == {"filesystem": "banned"}

    def test_true_does_not_widen_a_banned_session(self):
        session = {"git": "banned", "filesystem": "banned"}
        result = apply_workspace_ceiling(
            {"git": True, "filesystem": True}, session
        )
        assert result == session

    def test_missing_resource_not_capped(self):
        # A ceiling for a resource the session has not granted is not injected.
        result = apply_workspace_ceiling({"network": False}, {"filesystem": "write"})
        assert result == {"filesystem": "write"}

    def test_allow_token_ceilings_permit_the_session_grant(self):
        # LITERAL allow table: each grain's top/unrestricted token is the ONLY
        # legacy ceiling string that still means PERMITTED.
        cases = [
            ("git", "write", "write"),
            ("filesystem", "write", "write"),
            ("filesystem", "full", "write"),
            ("network", "outbound", "outbound"),
            ("mcp", "full", "full"),
            ("host_bash", "allow", "allow"),
            ("ci", "read", "read"),
            ("credential", "use", "use"),
            ("visual", "view", "view"),
        ]
        for resource, ceiling, session_level in cases:
            result = apply_workspace_ceiling(
                {resource: ceiling}, {resource: session_level}
            )
            assert result == {resource: session_level}, (resource, ceiling)

    def test_honest_deny_tokens_deny(self):
        for token in ("banned", "deny", "none", "false"):
            result = apply_workspace_ceiling({"git": token}, {"git": "write"})
            assert result == {"git": "banned"}, token

    def test_legacy_bounds_ask_and_unknown_tokens_all_deny(self):
        # LITERAL deny table: a legacy level BOUND, an ``ask`` ceiling and an
        # unknown token all DENY the grain -- never a silent permit (a bound
        # turned into a permit would WIDEN a session it was capping).
        top_session = {
            "git": "write",
            "filesystem": "write",
            "network": "outbound",
            "mcp": "full",
            "host_bash": "allow",
            "visual": "view",
            "ci": "read",
            "credential": "use",
        }
        cases = [
            ("git", "read"),
            ("git", "ask"),
            ("git", "write_on_feature_branch"),
            ("git", "write_feature_branches"),
            ("git", "banana"),
            ("filesystem", "read"),
            ("filesystem", "ask"),
            ("filesystem", "mega"),
            ("network", "write"),
            ("network", "ask"),
            ("network", "read"),
            ("mcp", "connect"),
            ("mcp", "ask"),
            ("host_bash", "ask"),
            ("host_bash", "read"),
            ("visual", "ask"),
            ("ci", "write"),
            ("credential", "bannedx"),
        ]
        for resource, ceiling in cases:
            result = apply_workspace_ceiling(
                {resource: ceiling}, {resource: top_session[resource]}
            )
            assert result == {resource: "banned"}, (resource, ceiling)

    def test_nested_ceiling_value_denies(self):
        # The policy axis is session-level only: a nested ceiling is refused
        # and DENIES the grain.
        result = apply_workspace_ceiling(
            {"filesystem": {"level": "write", "policy": "ask"}},
            {"filesystem": "write"},
        )
        assert result == {"filesystem": "banned"}

    def test_unknown_ceiling_level_fails_closed(self):
        # An unknown ceiling VALUE for a known resource DENIES the resource: a
        # typo in a security ceiling must never silently mean "no restriction".
        result = apply_workspace_ceiling({"filesystem": "mega"}, {"filesystem": "write"})
        assert result == {"filesystem": "banned"}

    def test_container_false_ceiling_caps_true_session(self):
        result = apply_workspace_ceiling({"container": False}, {"container": True})
        assert result == {"container": False}

    def test_container_true_ceiling_keeps_true_session(self):
        result = apply_workspace_ceiling({"container": True}, {"container": True})
        assert result == {"container": True}

    def test_container_true_ceiling_keeps_false_session(self):
        # A ceiling can only restrict; a disabled session container stays off
        # even under an unlimited (True) container ceiling.
        result = apply_workspace_ceiling({"container": True}, {"container": False})
        assert result == {"container": False}

    def test_docker_false_blocks_container_true(self):
        result = apply_workspace_ceiling({"docker": False}, {"container": True})
        assert result == {"container": False}

    def test_docker_true_permits_container_true(self):
        result = apply_workspace_ceiling({"docker": True}, {"container": True})
        assert result == {"container": True}

    def test_docker_banned_blocks_container(self):
        result = apply_workspace_ceiling({"docker": "banned"}, {"container": True})
        assert result == {"container": False}

    def test_docker_write_allows_container_write(self):
        # ``write``/``full`` are the container grain's top tokens.
        result = apply_workspace_ceiling({"docker": "write"}, {"container": True})
        assert result == {"container": True}

    def test_docker_read_blocks_container_write(self):
        result = apply_workspace_ceiling({"docker": "read"}, {"container": True})
        assert result == {"container": False}

    def test_unknown_resource_fails_closed_denying_every_grain(self, caplog):
        """An unknown ceiling RESOURCE denies EVERY grain -- not just its own key.

        The ceiling cannot be evaluated, so the WHOLE effective set is denied
        -- ``banned`` on every level-string axis and ``False`` on the boolean
        ``container`` axis -- and the refusal is logged at ERROR naming the
        offending key.

        Previously fail-OPEN for forward compatibility: a ceiling key from a
        newer/older build was logged and ignored so session resolution never
        broke.  Reversed because the price of ignoring was a ceiling that
        silently stopped applying, and the loader/PUT path already prevents
        unknown keys from arriving legitimately.
        """
        caplog.set_level("ERROR")
        result = apply_workspace_ceiling(
            {"not_a_resource": "banned"}, {"filesystem": "write", "container": True}
        )
        assert result == {"filesystem": "banned", "container": False}
        assert any(
            r.levelname == "ERROR" and "not_a_resource" in r.getMessage()
            for r in caplog.records
        ), [r.getMessage() for r in caplog.records]

    def test_fail_policy_unknown_ceiling_value_fails_closed(self):
        # Fail-policy, *value* direction: an unknown ceiling VALUE for a KNOWN
        # resource (a token that is no level of that grain) DENIES the
        # resource, and the unknown RESOURCE key denies the whole set.
        session = {"filesystem": "write", "git": "write"}
        result = apply_workspace_ceiling(
            {"filesystem": "mega", "git": "banana", "not_a_resource": "banned"},
            session,
        )
        assert result == {"filesystem": "banned", "git": "banned"}
        # Fail-closed == "deny the resource", never "inject the bad token".
        assert "mega" not in result.values()
        assert "banana" not in result.values()
        assert "not_a_resource" not in result
        assert result is not session
        assert session == {"filesystem": "write", "git": "write"}

    def test_unknown_resource_git_write_grain_denies_the_whole_effective_set(
        self, caplog
    ):
        """The legacy ``git_write`` ceiling key denies the WHOLE effective set.

        ``git_write`` is no longer a recognised ceiling RESOURCE (the catalog
        keeps the single ``git`` grain), so a ceiling stored under it cannot
        be evaluated and EVERY grain is denied -- ``banned`` on each
        level-string axis, ``False`` for ``container`` -- logged at ERROR
        naming ``git_write``.  Note the session key itself is the same legacy
        non-catalog spelling, so it is denied like everything else rather than
        left standing.
        """
        caplog.set_level("ERROR")
        result = apply_workspace_ceiling(
            {"git_write": "write_on_feature_branch"}, {"git_write": "write"}
        )
        assert result == {"git_write": "banned"}
        assert any(
            r.levelname == "ERROR" and "git_write" in r.getMessage()
            for r in caplog.records
        ), [r.getMessage() for r in caplog.records]

    def test_empty_workspace_permissions_copies_session(self):
        session = {"filesystem": "write", "network": "banned"}
        result = apply_workspace_ceiling({}, session)
        assert result == session
        assert result is not session

    def test_original_session_dict_not_mutated(self):
        session = {"filesystem": "write", "container": True}
        apply_workspace_ceiling({"filesystem": False, "docker": False}, session)
        assert session == {"filesystem": "write", "container": True}


class TestEffectivePermissionsCeilingWiring:
    """get_effective_permissions applies the binary ceiling on session perms.

    SUPERSEDES the legacy flat one-token-per-grain projection: under N+1 the
    effective profile is a per-entry policy map ``{resource: {entry: policy}}``
    (design §1.4).  The expectations below are LITERALS of that map: a legacy
    scalar grant expands to the grain's entries (git 'write' -> read +
    commit_on_feature_branches + commit_all_branches, NOT push; filesystem
    'write' -> read + write; a binary grain is the single 'use'/'view' entry),
    and deny is the entry-level 'deny' token rather than the retired 'banned'
    scalar (the ceiling values passed IN are still the legacy binary tokens).
    """

    # LITERAL entry-policy maps (never computed from the code under test).
    _FS_ALLOWED = {"read": "allow", "write": "allow"}
    _FS_DENIED = {"read": "deny", "write": "deny"}
    _USE_ALLOWED = {"use": "allow"}
    _USE_DENIED = {"use": "deny"}
    _GIT_WRITE_ALLOWED = {
        "read": "allow",
        "commit_on_feature_branches": "allow",
        "commit_all_branches": "allow",
        "push": "deny",
    }
    _GIT_DENIED = {
        "read": "deny",
        "commit_on_feature_branches": "deny",
        "commit_all_branches": "deny",
        "push": "deny",
    }
    _GIT_FEATURE_BRANCH_ONLY = {
        "read": "allow",
        "commit_on_feature_branches": "allow",
        "commit_all_branches": "deny",
        "push": "deny",
    }
    _GIT_READ_ASK = {
        "read": "ask",
        "commit_on_feature_branches": "deny",
        "commit_all_branches": "deny",
        "push": "deny",
    }
    _ALLOWED = {
        "filesystem": _FS_ALLOWED,
        "network": _USE_ALLOWED,
        "git": _GIT_WRITE_ALLOWED,
    }
    _DENIED = {
        "filesystem": _FS_DENIED,
        "network": _USE_DENIED,
        "git": _GIT_DENIED,
    }

    @staticmethod
    def _session():
        return SessionPermissions(
            filesystem="write",
            network="write",
            container=True,
            git="write",
        )

    def test_false_ceiling_denies_each_grain(self):
        workspace = WorkspaceCapabilities()
        for grain in ("filesystem", "network", "git"):
            eff = get_effective_permissions(self._session(), workspace, {grain: False})
            assert eff[grain] == self._DENIED[grain], grain
            for other in ("filesystem", "network", "git"):
                if other != grain:
                    assert eff[other] == self._ALLOWED[other], (grain, other)
            assert eff["container"] == {"use": "allow"}, grain

    def test_true_ceiling_keeps_session_grants(self):
        workspace = WorkspaceCapabilities()
        eff = get_effective_permissions(
            self._session(), workspace, {"filesystem": True, "network": True, "git": True}
        )
        assert eff["filesystem"] == {"read": "allow", "write": "allow"}
        assert eff["network"] == {"use": "allow"}
        assert eff["git"] == {
            "read": "allow",
            "commit_on_feature_branches": "allow",
            "commit_all_branches": "allow",
            "push": "deny",
        }
        assert eff["container"] == {"use": "allow"}

    def test_legacy_git_read_ceiling_denies_write_grant(self):
        workspace = WorkspaceCapabilities()
        eff = get_effective_permissions(self._session(), workspace, {"git": "read"})
        assert eff["git"] == self._GIT_DENIED

    def test_legacy_git_ask_ceiling_denies_write_grant(self):
        workspace = WorkspaceCapabilities()
        eff = get_effective_permissions(self._session(), workspace, {"git": "ask"})
        assert eff["git"] == self._GIT_DENIED

    def test_legacy_git_write_ceiling_permits_write_grant(self):
        workspace = WorkspaceCapabilities()
        eff = get_effective_permissions(self._session(), workspace, {"git": "write"})
        assert eff["git"] == self._GIT_WRITE_ALLOWED

    def test_legacy_filesystem_write_ceiling_permits_write_grant(self):
        workspace = WorkspaceCapabilities()
        eff = get_effective_permissions(
            self._session(), workspace, {"filesystem": "write"}
        )
        assert eff["filesystem"] == {"read": "allow", "write": "allow"}

    def test_genuine_session_ask_git_preserved_under_permitting_ceiling(self):
        # A session-level git ask grant (migrated to the grain's lowest usable
        # level plus the ask POLICY) survives a permitting ceiling: the
        # interactive prompt flow is not regressed.
        workspace = WorkspaceCapabilities()
        session = SessionPermissions(
            filesystem="write",
            network="write",
            container=True,
            git="ask",
        )
        eff = get_effective_permissions(session, workspace, {"git": True})
        # SUPERSEDES the legacy ``{"level": "read", "policy": "ask"}`` pair:
        # under N+1 the ask POLICY rides the entry itself (``read: "ask"``).
        assert eff["git"] == self._GIT_READ_ASK
        # ... and a denying ceiling collapses every git entry to 'deny'.
        eff = get_effective_permissions(session, workspace, {"git": False})
        assert eff["git"] == self._GIT_DENIED

    def test_docker_ceiling_banned_blocks_container(self):
        workspace = WorkspaceCapabilities()
        eff = get_effective_permissions(self._session(), workspace, {"docker": "banned"})
        assert eff["container"] == {"use": "deny"}

    def test_docker_ceiling_write_keeps_container(self):
        workspace = WorkspaceCapabilities()
        eff = get_effective_permissions(self._session(), workspace, {"docker": "write"})
        assert eff["container"] == {"use": "allow"}

    def test_container_false_ceiling_blocks_container(self):
        workspace = WorkspaceCapabilities()
        eff = get_effective_permissions(self._session(), workspace, {"container": False})
        assert eff["container"] == {"use": "deny"}

    def test_container_true_ceiling_keeps_disabled_session(self):
        workspace = WorkspaceCapabilities()
        session = SessionPermissions(
            filesystem="write",
            network="write",
            container=False,
            git="write",
            system="read",
            mcp="banned",
            execution="banned",
        )
        eff = get_effective_permissions(session, workspace, {"container": True})
        assert eff["container"] == {"use": "deny"}

    def test_legacy_network_ceiling_wiring(self):
        # LITERAL wiring table: ``outbound`` (the network top token) permits
        # the session grant, ``write`` (a bound) denies it.
        workspace = WorkspaceCapabilities()
        eff = get_effective_permissions(
            self._session(), workspace, {"network": "outbound"}
        )
        assert eff["network"] == {"use": "allow"}
        eff = get_effective_permissions(self._session(), workspace, {"network": "write"})
        assert eff["network"] == {"use": "deny"}

    def test_legacy_mcp_ceiling_wiring(self):
        # LITERAL wiring table: ``full`` permits an mcp grant, the legacy
        # bound ``connect`` denies it.
        workspace = WorkspaceCapabilities()
        session = SessionPermissions(
            filesystem="write",
            network="write",
            container=True,
            git="write",
            system="read",
            mcp="full",
            execution="banned",
        )
        eff = get_effective_permissions(session, workspace, {"mcp": "full"})
        assert eff["mcp"] == {"connect": "allow", "call": "allow"}
        eff = get_effective_permissions(session, workspace, {"mcp": "connect"})
        assert eff["mcp"] == {"connect": "deny", "call": "deny"}

    def test_write_on_feature_branch_grant_wiring(self):
        # A wofb grant is denied by a False ceiling and untouched by True;
        # a legacy ``read`` bound ceiling denies it too.
        workspace = WorkspaceCapabilities()
        session = SessionPermissions(
            filesystem="write",
            network="write",
            container=True,
            git="write_on_feature_branch",
        )
        assert (
            get_effective_permissions(session, workspace, {"git": True})["git"]
            == self._GIT_FEATURE_BRANCH_ONLY
        )
        assert self._GIT_DENIED == get_effective_permissions(
            session, workspace, {"git": False}
        )["git"]
        assert self._GIT_DENIED == get_effective_permissions(
            session, workspace, {"git": "read"}
        )["git"]

    def test_no_ceiling_keeps_session_perms(self):
        workspace = WorkspaceCapabilities()
        eff = get_effective_permissions(self._session(), workspace, None)
        assert eff["filesystem"] == {"read": "allow", "write": "allow"}
        assert eff["network"] == {"use": "allow"}
        assert eff["container"] == {"use": "allow"}
        assert eff["git"] == {
            "read": "allow",
            "commit_on_feature_branches": "allow",
            "commit_all_branches": "allow",
            "push": "deny",
        }


class TestResolveFullConfigCeiling:
    """resolve_full_config applies the workspace permission ceiling to merged config."""

    @pytest.fixture(autouse=True)
    def _stub_layers(self, monkeypatch, tmp_path):
        monkeypatch.setattr(
            config_manager,
            "_load_factory_defaults",
            lambda: {
                "session_permissions": {
                    "filesystem": "write",
                    "network": "write",
                    "container": True,
                    "git": "write",
                }
            },
        )
        monkeypatch.setattr(config_manager, "_load_global_defaults_layer", lambda: {})
        monkeypatch.setattr(config_manager, "_load_agent_config_layer", lambda: {})
        monkeypatch.setattr(
            config_manager,
            "_resolve_provider_layer",
            lambda merged, provider_id=None, fallback_any=True: merged,
        )
        monkeypatch.setattr(
            config_manager,
            "_get_workspace_defaults_path",
            lambda ws_id: tmp_path / "no-workspace" / "defaults.json",
        )

    def test_ceiling_applied_to_merged_permissions(self, monkeypatch):
        monkeypatch.setattr(
            config_manager,
            "_load_workspace_permission_ceiling",
            lambda ws_id: {
                "filesystem": True,
                "docker": False,
                "network": False,
                "git": False,
            },
        )
        merged = config_manager.resolve_full_config(workspace_id="ws1")
        assert merged["session_permissions"] == {
            "filesystem": "write",
            "network": "banned",
            "container": False,
            "git": "banned",
        }

    def test_worker_overrides_still_capped(self, monkeypatch):
        monkeypatch.setattr(
            config_manager,
            "_load_workspace_permission_ceiling",
            lambda ws_id: {"filesystem": False},
        )
        merged = config_manager.resolve_full_config(
            workspace_id="ws1",
            worker_overrides={"session_permissions": {"filesystem": "write", "network": "write"}},
        )
        perms = merged["session_permissions"]
        assert perms["filesystem"] == "banned"
        assert perms["network"] == "write"
        assert perms["container"] is True

    def test_no_workspace_skips_ceiling(self, monkeypatch):
        calls = []

        def spy(ws_id):
            calls.append(ws_id)
            return {}

        monkeypatch.setattr(config_manager, "_load_workspace_permission_ceiling", spy)
        merged = config_manager.resolve_full_config()
        assert merged["session_permissions"]["filesystem"] == "write"
        assert merged["session_permissions"]["container"] is True
        assert calls == []

    def test_no_session_permissions_key_no_crash(self, monkeypatch):
        monkeypatch.setattr(config_manager, "_load_factory_defaults", lambda: {"model": "gpt-x"})
        monkeypatch.setattr(
            config_manager,
            "_load_workspace_permission_ceiling",
            lambda ws_id: {"filesystem": False},
        )
        merged = config_manager.resolve_full_config(workspace_id="ws1")
        assert "session_permissions" not in merged

    def test_real_vault_config_file(self, monkeypatch, tmp_path):
        import thoughtmachine.workspace_capabilities as wc_mod

        monkeypatch.setattr(
            wc_mod, "_workspace_dir", lambda ws_id: tmp_path / "workspaces" / ws_id
        )
        ws_dir = tmp_path / "workspaces" / "ws1"
        ws_dir.mkdir(parents=True)
        (ws_dir / "config.json").write_text(
            json.dumps(
                {"purpose": "general", "permissions": {"filesystem": True, "docker": False}}
            ),
            encoding="utf-8",
        )
        merged = config_manager.resolve_full_config(workspace_id="ws1")
        perms = merged["session_permissions"]
        assert perms["filesystem"] == "write"
        assert perms["container"] is False

    def test_presets_not_applied_at_read_time(self, monkeypatch, tmp_path):
        import thoughtmachine.workspace_capabilities as wc_mod

        monkeypatch.setattr(
            wc_mod, "_workspace_dir", lambda ws_id: tmp_path / "workspaces" / ws_id
        )
        ws_dir = tmp_path / "workspaces" / "ws1"
        ws_dir.mkdir(parents=True)
        (ws_dir / "config.json").write_text(
            json.dumps({"purpose": "coding"}), encoding="utf-8"
        )
        merged = config_manager.resolve_full_config(workspace_id="ws1")
        perms = merged["session_permissions"]
        # No stored permissions -> NO read-time ceiling -> the factory grants
        # pass uncapped.  The purpose preset is applied at CREATION time
        # (workspace_routes.create_workspace), never at read time.
        assert perms["container"] is True
        assert perms["network"] == "write"
        assert perms["filesystem"] == "write"
        assert perms["git"] == "write"
