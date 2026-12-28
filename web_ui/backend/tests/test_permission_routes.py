"""Integration tests (TestClient) for the Step-5 permission REST endpoints.

Covers the session-scoped and workspace-scoped permission routes:

* ``GET/PUT /api/session/{session_id}/permissions``
* ``GET/PUT /api/workspace/{workspace_id}/permissions``

Session tests isolate the permission layer from the real session store by
monkeypatching ``session_routes._get_store`` with a stub store whose
``load_session()`` returns lightweight session objects with the attributes the
permission routes rely on (``session_id`` / ``workspace_id``) for registered
ids and ``None`` otherwise.

All vault-backed state (session permission sidecars, legacy session records,
workspace ``config.json`` ceilings, capabilities) is redirected to a per-test
temporary vault via ``THOUGHTMACHINE_VAULT_ROOT``; every function in the
permission chain reads that env var per call, so no module attribute patching
is needed.
"""

from __future__ import annotations

import importlib
import json
import sys
import threading
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import web_ui.backend.session_routes as session_routes
import web_ui.backend.workspace_routes as workspace_routes
from web_ui.backend.server import app
from thoughtmachine.permission_store import session_grants_path
from thoughtmachine.security import PERMISSION_SCHEMA, SAFE_DEFAULTS
from thoughtmachine.workspace_capabilities import DEFAULT_GIT_IDENTITY
from agent.core.message import SYSTEM_NOTICE_PREFIX

client = TestClient(app)

SESSION_SCHEMA_KEYS = sorted(PERMISSION_SCHEMA.keys())

# The ceiling a FRESH workspace is seeded with, pinned as a LITERAL on purpose:
# an independent expectation, NOT derived from the production constant.  The
# workspace ceiling is BINARY (design §4) -- true permits the grain, false
# denies it -- so the seeded map is the binary base (git/filesystem permitted,
# every other grain denied).  It is deliberately NOT the session-level
# SAFE_DEFAULTS / catalog-defaults map (git/filesystem 'read', network 'banned'):
# a level string is an inexpressible ceiling BOUND and would deny the grain for
# every fresh workspace.
FRESH_WORKSPACE_CEILING = {
    "container": False,
    "network": False,
    "filesystem": True,
    "git": True,
    "mcp": False,
    "host_bash": False,
    "ci": False,
    "credential": False,
    "ee_solver": False,
    "visual": False,
}

CODING_PRESET = {
    "container": False,
    "filesystem": "write",
    "git": "ask",
    "host_bash": "banned",
    "mcp": "banned",
    "network": "ask",
}

# ── N+1 entry-policy literals ──────────────────────────────────────────────
#
# A session grant map is an ENTRY map: ``{resource: {entry: policy}}`` over the
# canonical 10-resource ENTRY vocabulary (design §4).  The stored (``raw``)
# map is SPARSE -- only the entries a grant names are present -- while the
# resolved ``effective`` map is COMPLETE: EVERY entry its resource declares is
# present and carries its policy.
#
# The shapes below are spelled out LITERALLY on purpose.  They are the design,
# NOT a value computed by the gate / catalog code under test, so a wrong default
# shows up as a diff instead of agreeing with itself.

#: The COMPLETE effective profile of a fresh session: the safe defaults grant
#: ``filesystem.read`` and ``git.read`` and deny every other entry.
_FRESH_EFFECTIVE = {
    "ci": {"read": "deny"},
    "container": {"use": "deny"},
    "credential": {"use": "deny"},
    "ee_solver": {"use": "deny"},
    "filesystem": {"read": "allow", "write": "deny"},
    "git": {
        "read": "allow",
        "commit_on_feature_branches": "deny",
        "commit_all_branches": "deny",
        "push": "deny",
    },
    "host_bash": {"use": "deny"},
    "mcp": {"connect": "deny", "call": "deny"},
    "network": {"use": "deny"},
    "visual": {"view": "deny"},
}

#: The COMPLETE deny-all effective profile (the fail-closed sentinel): every
#: entry of every resource denied.
_DENY_ALL_EFFECTIVE = {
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
    "mcp": {"connect": "deny", "call": "deny"},
    "network": {"use": "deny"},
    "visual": {"view": "deny"},
}


def _effective(**overrides) -> dict:
    """``_FRESH_EFFECTIVE`` with whole per-resource entry maps replaced."""
    merged = {
        resource: dict(entries) for resource, entries in _FRESH_EFFECTIVE.items()
    }
    merged.update(overrides)
    return merged


def _raw(**overrides) -> dict:
    """The safe-default STORED grant map with per-resource maps replaced.

    A session's stored map starts from ``SAFE_DEFAULTS``; a PUT body replaces
    the entry map of every resource it names and the resources it does not name
    keep their safe-default entry map.
    """
    merged = {
        resource: dict(entries) for resource, entries in SAFE_DEFAULTS.items()
    }
    merged.update(overrides)
    return merged


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _write_capabilities(vault: Path, ws: str, **overrides) -> None:
    """Write the workspace capability flags (``capabilities.json``).

    A workspace with no ``capabilities.json`` fails CLOSED: the gate's
    capability merge then denies docker, network and git outright, so every
    test that expects a session grant to survive the merge has to declare the
    permissive capabilities it assumes.  The ceiling is independent of this
    file (it can only lower grants) -- the flags only stop the *capability*
    layer from denying them.
    """
    caps = {
        "allow_docker": True,
        "allow_network": True,
        "filesystem_write": True,
        "git_available": True,
    }
    caps.update(overrides)
    _write_json(vault / "workspaces" / ws / "capabilities.json", caps)


def _write_ceiling(
    vault: Path,
    ws: str,
    permissions: dict,
    allow_host_resources: bool | None = None,
) -> None:
    """Write the workspace ceiling (config.json ``"permissions"``).

    ``host_bash`` is additionally hard-gated by the workspace's top-level
    ``allow_host_resources`` policy: the security gate forces
    ``host_bash`` to ``banned`` unless that key is the JSON boolean ``True``.
    Ceilings that need a non-banned ``host_bash`` must pass
    ``allow_host_resources=True``.
    """
    _write_capabilities(vault, ws)
    config = {"permissions": permissions}
    if allow_host_resources is not None:
        config["allow_host_resources"] = allow_host_resources
    _write_json(
        vault / "workspaces" / ws / "config.json",
        config,
    )


def _assert_iso_utc(value: str) -> None:
    parsed = datetime.fromisoformat(value)
    assert parsed.tzinfo is not None


class _FakeSession:
    """Minimal session object: exposes the attrs the permission routes read."""

    def __init__(self, session_id: str, workspace_id: str):
        self.session_id = session_id
        self.workspace_id = workspace_id
        self.id = session_id


class _StubSessionStore:
    """Deterministic stand-in for the session store.

    ``load_session`` returns a registered fake session (or ``None``).  The
    real ``FileSystemSessionStore`` is a process-wide singleton rooted at the
    real home directory, so it cannot see per-test temporary vaults; the route
    under test only consumes ``session_id`` / ``workspace_id``, which the fake
    provides.
    """

    def __init__(self):
        self.sessions = {}

    def register(self, session_id: str, workspace_id: str) -> None:
        self.sessions[session_id] = _FakeSession(session_id, workspace_id)

    def load_session(self, session_id: str, workspace_id=None):
        return self.sessions.get(session_id)


@pytest.fixture
def vault(tmp_path, monkeypatch):
    """Point the whole vault-backed chain at an empty temp vault."""
    root = tmp_path / "vault"
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(root))
    return root


@pytest.fixture
def stub_store(monkeypatch):
    """Route ``session_routes._get_store()`` to an isolated stub store."""
    store = _StubSessionStore()
    monkeypatch.setattr(session_routes, "_get_store", lambda: store)
    return store


class TestSessionPermissionsRoutes:
    SID = "sess-perm-001"
    WS = "ws-sess-a"

    def _register(self, stub_store, sid=SID, ws=WS):
        stub_store.register(sid, ws)

    # --- 404 handling ------------------------------------------------------

    @pytest.mark.trust_harness
    def test_get_permissions_unknown_session_404(self, vault, stub_store):
        resp = client.get(f"/api/session/{self.SID}/permissions")
        assert resp.status_code == 404
        assert "Session not found" in str(resp.json().get("detail"))

    @pytest.mark.trust_harness
    def test_put_permissions_unknown_session_404(self, vault, stub_store):
        resp = client.put(
            f"/api/session/{self.SID}/permissions",
            json={"filesystem": "write"},
        )
        assert resp.status_code == 404
        assert "Session not found" in str(resp.json().get("detail"))

    @pytest.mark.trust_harness
    def test_get_permissions_existing_session_without_source_404(
        self, vault, stub_store
    ):
        self._register(stub_store)
        resp = client.get(f"/api/session/{self.SID}/permissions")
        assert resp.status_code == 404
        assert (
            f"no session permissions stored for session {self.SID}"
            in str(resp.json().get("detail"))
        )

    # --- validation (422) --------------------------------------------------

    @pytest.mark.trust_harness
    def test_put_unknown_session_permission_key_422(self, vault, stub_store):
        self._register(stub_store)
        resp = client.put(
            f"/api/session/{self.SID}/permissions",
            json={"bogus": "read"},
        )
        assert resp.status_code == 422
        errors = resp.json().get("detail", {}).get("errors", [])
        assert any(
            "unknown session permission key: bogus" in err for err in errors
        )

    @pytest.mark.trust_harness
    def test_put_invalid_session_permission_value_422(self, vault, stub_store):
        self._register(stub_store)
        resp = client.put(
            f"/api/session/{self.SID}/permissions",
            json={"network": "frobnicate"},
        )
        assert resp.status_code == 422
        errors = resp.json().get("detail", {}).get("errors", [])
        assert errors and any("network" in err for err in errors)

    # --- happy path roundtrip ---------------------------------------------

    @pytest.mark.trust_harness
    def test_put_get_permissions_roundtrip(self, vault, stub_store):
        self._register(stub_store)
        _write_ceiling(
            vault,
            self.WS,
            {
                "container": True,
                "filesystem": True,
                "git": True,
                "host_bash": False,
                "mcp": True,
                "network": True,
            },
        )
        body = {
            "filesystem": "write",
            "network": "write",
            "container": True,
            "git": "read",
            "mcp": "connect",
        }
        put = client.put(f"/api/session/{self.SID}/permissions", json=body)
        assert put.status_code == 200, put.text
        put_data = put.json()

        # The STORED map is the safe defaults with the body's five resources
        # replaced by the entry map each legacy value migrates to: a legacy
        # scalar mints ONLY the entries it grants (sparse -- ``mcp`` gains
        # ``connect`` but no ``call``).
        expected_raw = _raw(
            filesystem={"read": "allow", "write": "allow"},
            network={"use": "allow"},
            container={"use": "allow"},
            git={"read": "allow"},
            mcp={"connect": "allow"},
        )
        # The EFFECTIVE map is COMPLETE: the same policies, with every entry
        # each resource declares present (``git`` spells out its three denials,
        # ``mcp`` its denied ``call``).
        expected_effective = _effective(
            filesystem={"read": "allow", "write": "allow"},
            network={"use": "allow"},
            container={"use": "allow"},
            git={
                "read": "allow",
                "commit_on_feature_branches": "deny",
                "commit_all_branches": "deny",
                "push": "deny",
            },
            mcp={"connect": "allow", "call": "deny"},
        )
        assert sorted(put_data["raw"].keys()) == SESSION_SCHEMA_KEYS
        assert put_data["raw"] == expected_raw
        assert put_data["effective"] == expected_effective
        _assert_iso_utc(put_data["resolved_at"])
        # The session responses are raw/effective/resolved_at only.
        for forbidden in ("live_ok", "restart_required", "message"):
            assert forbidden not in put_data

        # Sidecar persisted atomically under the temp vault: it holds the STORED
        # (raw) grant map, never the resolved one.
        sidecar = session_grants_path(vault, self.WS, self.SID)
        assert sidecar.exists()
        assert json.loads(sidecar.read_text(encoding="utf-8")) == expected_raw

        get = client.get(f"/api/session/{self.SID}/permissions")
        assert get.status_code == 200, get.text
        get_data = get.json()
        assert get_data["raw"] == expected_raw
        assert get_data["effective"] == expected_effective
        _assert_iso_utc(get_data["resolved_at"])

    @pytest.mark.trust_harness
    def test_put_get_permissions_host_bash_ask_roundtrip(self, vault, stub_store):
        self._register(stub_store)
        _write_ceiling(
            vault,
            self.WS,
            {
                "container": False,
                "filesystem": True,
                "git": True,
                "host_bash": True,
                "mcp": False,
                "network": False,
            },
            allow_host_resources=True,
        )
        body = {"host_bash": "ask"}
        put = client.put(f"/api/session/{self.SID}/permissions", json=body)
        assert put.status_code == 200, put.text
        put_data = put.json()

        # A stored flat ``ask`` migrates to the entry map ``{use: ask}``: the
        # prompt survives as the host_bash POLICY and never widens to ``allow``.
        expected_raw = _raw(host_bash={"use": "ask"})
        assert sorted(put_data["raw"].keys()) == SESSION_SCHEMA_KEYS
        assert put_data["raw"] == expected_raw

        # The REST ``effective`` map is the SAME entry map: design §4 carries the
        # policy AS the value, so there is no flat projection and no separate
        # ``policies`` key riding alongside it.
        expected_effective = _effective(host_bash={"use": "ask"})
        assert put_data["effective"] == expected_effective
        assert put_data["effective"]["host_bash"] == {"use": "ask"}
        assert "policies" not in put_data

        # Sidecar holds the stored grant map with the new host_bash entry.
        sidecar = session_grants_path(vault, self.WS, self.SID)
        assert sidecar.exists()
        assert json.loads(sidecar.read_text(encoding="utf-8")) == expected_raw
        assert json.loads(sidecar.read_text(encoding="utf-8"))["host_bash"] == {
            "use": "ask"
        }

        get = client.get(f"/api/session/{self.SID}/permissions")
        assert get.status_code == 200, get.text
        get_data = get.json()
        assert get_data["raw"] == expected_raw
        assert get_data["effective"] == expected_effective
        assert "policies" not in get_data

    @pytest.mark.trust_harness
    def test_put_get_permissions_host_bash_allow_roundtrip(self, vault, stub_store):
        self._register(stub_store)
        _write_ceiling(
            vault,
            self.WS,
            {
                "container": False,
                "filesystem": True,
                "git": True,
                "host_bash": True,
                "mcp": "banned",
                "network": "banned",
            },
            allow_host_resources=True,
        )
        body = {"host_bash": "allow"}
        put = client.put(f"/api/session/{self.SID}/permissions", json=body)
        assert put.status_code == 200, put.text
        put_data = put.json()

        expected_raw = _raw(host_bash={"use": "allow"})
        assert sorted(put_data["raw"].keys()) == SESSION_SCHEMA_KEYS
        assert put_data["raw"] == expected_raw
        expected_effective = _effective(host_bash={"use": "allow"})
        assert put_data["effective"] == expected_effective
        assert put_data["effective"]["host_bash"] == {"use": "allow"}

        # Sidecar holds the stored grant map with the new host_bash entry.
        sidecar = session_grants_path(vault, self.WS, self.SID)
        assert sidecar.exists()
        assert json.loads(sidecar.read_text(encoding="utf-8")) == expected_raw
        assert json.loads(sidecar.read_text(encoding="utf-8"))["host_bash"] == {
            "use": "allow"
        }

        get = client.get(f"/api/session/{self.SID}/permissions")
        assert get.status_code == 200, get.text
        get_data = get.json()
        assert get_data["raw"] == expected_raw
        assert get_data["effective"] == expected_effective

    @pytest.mark.trust_harness
    def test_put_host_bash_write_422(self, vault, stub_store):
        # host_bash is a session-storable grain with its own banned/ask/allow
        # vocabulary; the legacy 'write' level must be rejected.
        self._register(stub_store)
        resp = client.put(
            f"/api/session/{self.SID}/permissions",
            json={"host_bash": "write"},
        )
        assert resp.status_code == 422
        errors = resp.json().get("detail", {}).get("errors", [])
        assert errors and any("host_bash" in err for err in errors)

    @pytest.mark.trust_harness
    def test_put_accepts_nested_pair_body(self, vault, stub_store):
        # PUT takes BOTH a legacy scalar and the legacy two-axis nested pair:
        # either is coerced to the entry map the store holds.
        self._register(stub_store)
        _write_ceiling(
            vault,
            self.WS,
            {
                "container": False,
                "filesystem": True,
                "git": True,
                "host_bash": True,
                "mcp": False,
                "network": True,
            },
            allow_host_resources=True,
        )
        resp = client.put(
            f"/api/session/{self.SID}/permissions",
            json={"network": {"level": "write", "policy": "allow"}},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        # The nested PAIR was ACCEPTED and coerced to the entry map: the stored
        # ``raw`` carries ``{use: allow}`` and the resolved ``effective`` carries
        # the same entry, with no separate ``policies`` key alongside them.
        assert data["raw"]["network"] == {"use": "allow"}
        assert data["effective"]["network"] == {"use": "allow"}
        assert "policies" not in data

    @pytest.mark.trust_harness
    def test_put_non_object_body_422(self, vault, stub_store):
        self._register(stub_store)
        resp = client.put(
            f"/api/session/{self.SID}/permissions",
            json=["host_bash", "ask"],
        )
        assert resp.status_code == 422

    @pytest.mark.trust_harness
    def test_put_empty_body_resets_to_safe_defaults(self, vault, stub_store):
        self._register(stub_store)
        _write_ceiling(
            vault,
            self.WS,
            {
                "container": False,
                "filesystem": True,
                "git": True,
                "host_bash": False,
                "mcp": False,
                "network": False,
            },
        )
        resp = client.put(f"/api/session/{self.SID}/permissions", json={})
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["raw"] == SAFE_DEFAULTS
        assert sorted(data["raw"].keys()) == SESSION_SCHEMA_KEYS
        # ``raw`` is the SPARSE stored map while ``effective`` is COMPLETE: the
        # same safe-default policies with every declared entry materialised.
        assert data["effective"] == _FRESH_EFFECTIVE

    # --- workspace ceiling capping ----------------------------------------

    @pytest.mark.trust_harness
    def test_ceiling_caps_session_grants(self, vault, stub_store):
        self._register(stub_store)
        _write_capabilities(vault, self.WS)
        _write_json(
            vault / "workspaces" / self.WS / "config.json",
            {"permissions": {"filesystem": False, "network": False,
                             "container": False}},
        )
        body = {
            "filesystem": "write",
            "network": "write",
            "container": True,
        }
        put = client.put(f"/api/session/{self.SID}/permissions", json=body)
        assert put.status_code == 200, put.text
        data = put.json()
        # Raw grants are stored uncapped ...
        assert data["raw"]["filesystem"] == {"read": "allow", "write": "allow"}
        assert data["raw"]["network"] == {"use": "allow"}
        assert data["raw"]["container"] == {"use": "allow"}
        # ... while effective permissions are capped by the workspace ceiling.
        # The ceiling is BINARY: a denied (False) ceiling grain denies EVERY
        # entry the resource declares, it never widens or trims a policy.
        assert data["effective"]["filesystem"] == {
            "read": "deny",
            "write": "deny",
        }
        assert data["effective"]["network"] == {"use": "deny"}
        assert data["effective"]["container"] == {"use": "deny"}
        # GET reflects the same capped effective profile.
        get = client.get(f"/api/session/{self.SID}/permissions")
        assert get.status_code == 200, get.text
        assert get.json()["effective"]["filesystem"] == {
            "read": "deny",
            "write": "deny",
        }
        # The ceiling config was written (atomic workspace config write).
        config_path = vault / "workspaces" / self.WS / "config.json"
        assert config_path.exists()
        assert json.loads(config_path.read_text(encoding="utf-8")) == {
            "permissions": {
                "filesystem": False,
                "network": False,
                "container": False,
            }
        }

    @pytest.mark.trust_harness
    def test_ceiling_caps_git_raw_kept(self, vault, stub_store):
        self._register(stub_store)
        _write_capabilities(vault, self.WS)
        _write_json(
            vault / "workspaces" / self.WS / "config.json",
            {"permissions": {"git": False}},
        )
        put = client.put(
            f"/api/session/{self.SID}/permissions", json={"git": "write"}
        )
        assert put.status_code == 200, put.text
        data = put.json()
        # The stored grant is the migration of the legacy ``write`` level: read
        # plus both commit entries, and NO ``push`` (legacy git write never
        # pushed), so the stored map stays sparse.
        assert data["raw"]["git"] == {
            "read": "allow",
            "commit_on_feature_branches": "allow",
            "commit_all_branches": "allow",
        }
        assert data["effective"]["git"] == {
            "read": "deny",
            "commit_on_feature_branches": "deny",
            "commit_all_branches": "deny",
            "push": "deny",
        }

    @pytest.mark.trust_harness
    def test_no_ceiling_fails_closed_to_banned(self, vault, stub_store):
        # With no saved workspace ceiling the disk-mode gate fails closed: the
        # raw session grant is stored uncapped but every effective entry is
        # denied, never passed through raw.
        self._register(stub_store)
        put = client.put(
            f"/api/session/{self.SID}/permissions", json={"git": "write"}
        )
        assert put.status_code == 200, put.text
        data = put.json()
        assert data["raw"]["git"] == {
            "read": "allow",
            "commit_on_feature_branches": "allow",
            "commit_all_branches": "allow",
        }
        assert data["effective"]["git"] == {
            "read": "deny",
            "commit_on_feature_branches": "deny",
            "commit_all_branches": "deny",
            "push": "deny",
        }

    @pytest.mark.trust_harness
    def test_put_git_write_on_feature_branch_persists(self, vault, stub_store):
        # Regression: git="write_on_feature_branch" is a git-only level that the
        # PUT validation must persist verbatim instead of clamping to "read".
        self._register(stub_store)
        _write_ceiling(
            vault,
            self.WS,
            {
                "container": False,
                "filesystem": True,
                "git": True,
                "host_bash": False,
                "mcp": False,
                "network": False,
            },
        )
        put = client.put(
            f"/api/session/{self.SID}/permissions",
            json={"git": "write_on_feature_branch"},
        )
        assert put.status_code == 200, put.text
        data = put.json()
        # ``write_on_feature_branch`` migrates to a SPARSE stored entry map: the
        # feature-branch commit entry is granted, the all-branches one is not.
        assert data["raw"]["git"] == {
            "read": "allow",
            "commit_on_feature_branches": "allow",
        }
        # ``effective`` is COMPLETE: the same two allows plus the two denies.
        assert data["effective"]["git"] == {
            "read": "allow",
            "commit_on_feature_branches": "allow",
            "commit_all_branches": "deny",
            "push": "deny",
        }

        get = client.get(f"/api/session/{self.SID}/permissions")
        assert get.status_code == 200, get.text
        assert get.json()["raw"]["git"] == {
            "read": "allow",
            "commit_on_feature_branches": "allow",
        }
        assert get.json()["effective"]["git"] == {
            "read": "allow",
            "commit_on_feature_branches": "allow",
            "commit_all_branches": "deny",
            "push": "deny",
        }

    # --- legacy record fallback / corruption ------------------------------

    @pytest.mark.xfail(
        reason="legacy session-record grants read 500s; "
        "tracked by bug/legacy-record-read-500s"
    )
    def test_get_falls_back_to_legacy_record_permissions(self, vault, stub_store):
        self._register(stub_store)
        _write_json(
            vault / "workspaces" / self.WS / "sessions" / f"{self.SID}.json",
            {
                "session_id": self.SID,
                "metadata": {
                    "session_config": {
                        "session_permissions": {
                            "filesystem": "write",
                            "network": "write",
                        }
                    }
                },
            },
        )
        resp = client.get(f"/api/session/{self.SID}/permissions")
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["raw"] == {"filesystem": "write", "network": "write"}
        assert data["effective"]["filesystem"] == "write"
        assert data["effective"]["network"] == "write"

    @pytest.mark.trust_harness
    def test_get_corrupt_sidecar_500_fail_closed(self, vault, stub_store):
        self._register(stub_store)
        sidecar = session_grants_path(vault, self.WS, self.SID)
        sidecar.parent.mkdir(parents=True, exist_ok=True)
        sidecar.write_text("{ not valid json !!!", encoding="utf-8")
        resp = client.get(f"/api/session/{self.SID}/permissions")
        assert resp.status_code == 500
        assert "permission store read failed" in str(resp.json().get("detail"))


class TestWorkspacePermissionsRoutes:
    WS = "ws-perm-b"

    @pytest.mark.trust_harness
    def test_get_fresh_workspace_returns_safe_defaults(self, vault):
        # A fresh workspace is bootstrapped by ensure_workspace_dirs(), which
        # seeds config.json['permissions'] with the BINARY ceiling base (the
        # session-level safe defaults are NOT a ceiling: 'read'/'banned' would
        # read as a level bound and deny the grain); the GET therefore returns
        # exactly that stored map.
        resp = client.get(f"/api/workspace/{self.WS}/permissions")
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["workspace_id"] == self.WS
        assert data["purpose"] == "general"
        assert data["allow_host_resources"] is False
        assert data["raw"] == FRESH_WORKSPACE_CEILING
        assert data["permissions"] == FRESH_WORKSPACE_CEILING
        assert data["declared_ceiling"] == FRESH_WORKSPACE_CEILING
        _assert_iso_utc(data["resolved_at"])

    @pytest.mark.trust_harness
    def test_put_then_get_roundtrip_persists_config(self, vault):
        perms = {
            "filesystem": True,
            "network": True,
            "git": True,
        }
        put = client.put(
            f"/api/workspace/{self.WS}/permissions",
            json={"permissions": perms, "allow_host_resources": True},
        )
        assert put.status_code == 200, put.text
        data = put.json()
        assert data["workspace_id"] == self.WS
        assert data["purpose"] == "general"
        assert data["permissions"] == perms
        assert data["raw"] == perms
        assert data["effective"] == perms
        assert data["allow_host_resources"] is True
        risk = data["risk"]
        assert {"level", "score", "factors", "granted_count"} <= set(risk)
        _assert_iso_utc(data["resolved_at"])

        # config.json written atomically under the temp vault.
        config_path = vault / "workspaces" / self.WS / "config.json"
        assert config_path.exists()
        assert json.loads(config_path.read_text(encoding="utf-8")) == {
            "permissions": perms,
            "allow_host_resources": True,
            # The PUT merges into the config workspace bootstrapping seeded, and
            # that seed carries the fictional default author (D1) so a fresh
            # workspace can commit out of the box.  The PUT did not touch it.
            "git_identity": dict(DEFAULT_GIT_IDENTITY),
        }

        # GET returns exactly the saved map (no default merging).
        get = client.get(f"/api/workspace/{self.WS}/permissions")
        assert get.status_code == 200, get.text
        get_data = get.json()
        assert get_data["permissions"] == perms
        assert get_data["raw"] == perms
        assert get_data["allow_host_resources"] is True

    @pytest.mark.trust_harness
    def test_put_unknown_resource_422(self, vault):
        resp = client.put(
            f"/api/workspace/{self.WS}/permissions",
            json={"permissions": {"bogus_resource": "read"}},
        )
        assert resp.status_code == 422
        errors = resp.json().get("detail", {}).get("errors", [])
        assert errors and "unknown resource 'bogus_resource'" in errors[0]

    @pytest.mark.trust_harness
    def test_put_unknown_ceiling_token_422(self, vault):
        # The workspace ceiling is BINARY: a level token is no longer a ceiling
        # value and must be rejected naming the resource and the binary rule.
        resp = client.put(
            f"/api/workspace/{self.WS}/permissions",
            json={"permissions": {"network": "superuser"}},
        )
        assert resp.status_code == 422
        errors = resp.json().get("detail", {}).get("errors", [])
        assert errors and "unknown ceiling token" in errors[0]
        assert "network" in errors[0]

    @pytest.mark.trust_harness
    def test_put_ceiling_host_bash_levels_accepted(self, vault):
        # The workspace ceiling stores host_bash as a BOOLEAN: the legacy
        # 'allow' / 'banned' spellings normalise to True / False.
        for token, expected in (
            (True, True),
            (False, False),
            ("allow", True),
            ("banned", False),
        ):
            put = client.put(
                f"/api/workspace/{self.WS}/permissions",
                json={"permissions": {"host_bash": token}},
            )
            assert put.status_code == 200, put.text
            data = put.json()
            assert data["permissions"] == {"host_bash": expected}
            assert data["raw"] == {"host_bash": expected}
            get = client.get(f"/api/workspace/{self.WS}/permissions")
            assert get.status_code == 200, get.text
            assert get.json()["permissions"] == {"host_bash": expected}

    @pytest.mark.trust_harness
    def test_put_ceiling_host_bash_write_422(self, vault):
        resp = client.put(
            f"/api/workspace/{self.WS}/permissions",
            json={"permissions": {"host_bash": "write"}},
        )
        assert resp.status_code == 422
        errors = resp.json().get("detail", {}).get("errors", [])
        assert errors and "unknown ceiling token" in errors[0]
        assert "host_bash" in errors[0]

    @pytest.mark.trust_harness
    def test_put_empty_permissions_then_get_returns_empty(self, vault):
        put = client.put(
            f"/api/workspace/{self.WS}/permissions", json={"permissions": {}}
        )
        assert put.status_code == 200, put.text
        assert put.json()["raw"] == {}
        assert put.json()["permissions"] == {}
        assert put.json()["allow_host_resources"] is False

        get = client.get(f"/api/workspace/{self.WS}/permissions")
        assert get.status_code == 200, get.text
        get_data = get.json()
        assert get_data["raw"] == {}
        assert get_data["permissions"] == {}
        assert get_data["declared_ceiling"] == {}
        assert get_data["allow_host_resources"] is False

    @pytest.mark.trust_harness
    def test_put_empty_permissions_keeps_allow_host_resources(self, vault):
        first = client.put(
            f"/api/workspace/{self.WS}/permissions",
            json={"permissions": {"filesystem": "write"},
                  "allow_host_resources": True},
        )
        assert first.status_code == 200, first.text
        second = client.put(
            f"/api/workspace/{self.WS}/permissions", json={"permissions": {}}
        )
        assert second.status_code == 200, second.text

        get = client.get(f"/api/workspace/{self.WS}/permissions")
        assert get.status_code == 200, get.text
        get_data = get.json()
        assert get_data["allow_host_resources"] is True
        assert get_data["raw"] == {}
        assert get_data["permissions"] == {}

    @pytest.mark.trust_harness
    def test_purpose_preset_not_resolved_when_no_permissions_saved(self, vault):
        _write_json(
            vault / "workspaces" / self.WS / "config.json",
            {"purpose": "coding"},
        )
        resp = client.get(f"/api/workspace/{self.WS}/permissions")
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["purpose"] == "coding"
        assert data["raw"] == {}
        # No stored permissions -> empty (no read-time preset fallback).
        assert data["permissions"] == {}
        assert data["declared_ceiling"] == {}


class TestWorkspaceEffectivePermissionsRoutes:
    """GET /api/workspace/{ws_id}/effective_permissions session resolution.

    The effective-permissions endpoint resolves a session's grants sidecar
    first (``permission_store.read_session_permissions``), then falls back to
    the saved session's embedded metadata; an unknown session (or one with no
    stored source) yields the read-only default rather than a 404.
    """

    SID = "sess-eff-001"
    WS = "ws-eff-a"

    @pytest.mark.trust_harness
    def test_effective_reads_sidecar_after_session_put(self, vault, stub_store):
        stub_store.register(self.SID, self.WS)
        _write_ceiling(vault, self.WS, {"filesystem": "write"})
        put = client.put(
            f"/api/session/{self.SID}/permissions", json={"filesystem": "write"}
        )
        assert put.status_code == 200, put.text
        sidecar = session_grants_path(vault, self.WS, self.SID)
        assert sidecar.exists()

        resp = client.get(
            f"/api/workspace/{self.WS}/effective_permissions",
            params={"session_id": self.SID},
        )
        assert resp.status_code == 200, resp.text
        effective = resp.json()["effective_permissions"]
        assert effective["filesystem"] == {"read": "allow", "write": "allow"}

    @pytest.mark.trust_harness
    def test_effective_sidecar_supersedes_stale_metadata(self, vault):
        # Legacy record on disk says "read"; the sidecar (written later) says
        # "write".  The sidecar must win while it exists; once it is gone the
        # read fail-closes to the deny-all sentinel -- the stale legacy
        # metadata is NOT resurrected as a grant.
        _write_ceiling(vault, self.WS, {"filesystem": "write"})
        _write_json(
            vault / "workspaces" / self.WS / "sessions" / f"{self.SID}.json",
            {
                "session_id": self.SID,
                "metadata": {
                    "session_config": {
                        "session_permissions": {"filesystem": "read"}
                    }
                },
            },
        )
        sidecar = session_grants_path(vault, self.WS, self.SID)
        _write_json(
            sidecar, {"filesystem": {"read": "allow", "write": "allow"}}
        )

        resp = client.get(
            f"/api/workspace/{self.WS}/effective_permissions",
            params={"session_id": self.SID},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["effective_permissions"]["filesystem"] == {
            "read": "allow",
            "write": "allow",
        }

        sidecar.unlink()
        resp = client.get(
            f"/api/workspace/{self.WS}/effective_permissions",
            params={"session_id": self.SID},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["effective_permissions"]["filesystem"] == {
            "read": "deny",
            "write": "deny",
        }

    @pytest.mark.trust_harness
    def test_effective_unknown_session_returns_deny_all(self, vault):
        # An unknown session id has BOTH ids present, so the grants sidecar is
        # the sole source: its absence is an UNREADABLE grants path, and the
        # effective read fail-closes to the deny-all sentinel (every entry of
        # every resource denied) -- never the permissive read-only default (R1:
        # deny-all is the fail-closed direction).
        resp = client.get(
            f"/api/workspace/{self.WS}/effective_permissions",
            params={"session_id": "no-such-session"},
        )
        assert resp.status_code == 200, resp.text
        effective = resp.json()["effective_permissions"]
        assert effective == _DENY_ALL_EFFECTIVE
        assert effective["container"] == {"use": "deny"}
        assert effective["filesystem"] == {"read": "deny", "write": "deny"}
        assert effective["git"] == {
            "read": "deny",
            "commit_on_feature_branches": "deny",
            "commit_all_branches": "deny",
            "push": "deny",
        }
        assert effective["host_bash"] == {"use": "deny"}
        assert effective["mcp"] == {"connect": "deny", "call": "deny"}
        assert effective["network"] == {"use": "deny"}



# ── live-session permission notice ───────────────────────────────────────────


class _RecordingForwarder:
    """Records ``broadcast`` calls so notice delivery can be asserted."""

    def __init__(self):
        self.calls = []

    def broadcast(self, session_id, event_type, data=None):
        self.calls.append((session_id, event_type, data))

    def conversation_events(self):
        return [call for call in self.calls if call[1] == "conversation_changed"]


class _FakeNoticeBridge:
    """Bridge double that runs the PRODUCTION ``inject_system_notice``.

    The real method touches only ``_agent`` / ``_session`` /
    ``_loaded_session`` / ``_session_state_lock`` / ``_forwarder`` /
    ``_session_id`` plus the ``Session`` it appends to, so delegating to the
    unbound implementation exercises the real code path without constructing a
    full bridge.
    """

    def __init__(self, session, workspace_id):
        self.workspace_id = workspace_id
        self._workspace_id = workspace_id
        self._agent = None
        self._session = session
        self._loaded_session = None
        self._session_state_lock = threading.RLock()
        self._session_id = session.session_id
        self._forwarder = _RecordingForwarder()
        self._history_version = session.conversation_version

    def inject_system_notice(self, text, *, kind):
        from web_ui.backend.bridge import WebAgentBridge

        return WebAgentBridge.inject_system_notice(self, text, kind=kind)

    def append_system_notice(self, text, kind):
        from web_ui.backend.bridge import WebAgentBridge

        return WebAgentBridge.append_system_notice(self, text, kind)

    def drain_pending_notices(self):
        from web_ui.backend.bridge import WebAgentBridge

        return WebAgentBridge.drain_pending_notices(self)

    def continue_session(self, query, config_dict=None, images=None):
        from web_ui.backend.bridge import WebAgentBridge

        return WebAgentBridge.continue_session(self, query, config_dict, images)

    @staticmethod
    def _normalize_for_frontend(messages):
        from web_ui.backend.bridge import WebAgentBridge

        return WebAgentBridge._normalize_for_frontend(messages)


def _live_session(sid: str, ws: str):
    """A real ``Session`` plus a bridge double that holds it."""
    from session.models import Session

    session = Session(session_id=sid, workspace_id=ws)
    return session, _FakeNoticeBridge(session, ws)


def _notices(session):
    return [m for m in session.user_history if m.get("is_system_notification")]


@pytest.fixture
def live_bridges():
    """Run against an EMPTY live-bridge registry (restored afterwards)."""
    from web_ui.backend.event_forwarder import _active_tab_bridges

    saved = set(_active_tab_bridges)
    _active_tab_bridges.clear()
    try:
        yield _active_tab_bridges
    finally:
        _active_tab_bridges.clear()
        _active_tab_bridges.update(saved)


class TestSessionPermissionsNotice:
    """A session-permission PUT tells the live agent its permissions changed."""

    SID = "sess-notice-001"
    WS = "ws-notice-a"

    @pytest.mark.trust_harness
    def test_put_appends_one_notice_to_the_live_session(
        self, vault, stub_store, live_bridges
    ):
        stub_store.register(self.SID, self.WS)
        session, bridge = _live_session(self.SID, self.WS)
        live_bridges.add(bridge)

        put = client.put(
            f"/api/session/{self.SID}/permissions", json={"filesystem": "write"}
        )
        assert put.status_code == 200, put.text

        notices = _notices(session)
        assert len(notices) == 1
        notice = notices[0]
        compact = json.dumps(
            put.json()["effective"], sort_keys=True, separators=(",", ":")
        )
        assert notice["role"] == "user"
        assert notice["content"].startswith(SYSTEM_NOTICE_PREFIX)
        assert notice["metadata"]["kind"] == "permissions_changed"
        assert notice["metadata"]["system_notice"] is True
        assert notice["content"] == (
            "[System Notice: Your permissions have been updated. "
            f"Current permissions: {compact}. Adjust your plan accordingly.]"
        )

        # Exactly one conversation_changed push, normalised like any snapshot.
        events = bridge._forwarder.conversation_events()
        assert len(events) == 1
        assert events[0][0] == self.SID
        assert events[0][2]["messages"][-1]["is_system_notification"] is True

        # The permission write itself still persisted.
        assert session_grants_path(vault, self.WS, self.SID).exists()

    @pytest.mark.trust_harness
    def test_put_without_live_session_succeeds_silently(
        self, vault, stub_store, live_bridges
    ):
        stub_store.register(self.SID, self.WS)
        assert not live_bridges

        put = client.put(
            f"/api/session/{self.SID}/permissions", json={"filesystem": "write"}
        )
        assert put.status_code == 200, put.text
        assert put.json()["raw"]["filesystem"] == {
            "read": "allow",
            "write": "allow",
        }
        assert session_grants_path(vault, self.WS, self.SID).exists()

    @pytest.mark.trust_harness
    def test_notice_failure_never_fails_the_write(
        self, vault, stub_store, live_bridges, monkeypatch
    ):
        stub_store.register(self.SID, self.WS)
        session, bridge = _live_session(self.SID, self.WS)
        live_bridges.add(bridge)

        def _boom(text, *, kind):
            raise RuntimeError("bridge exploded")

        monkeypatch.setattr(bridge, "inject_system_notice", _boom)

        put = client.put(
            f"/api/session/{self.SID}/permissions", json={"filesystem": "write"}
        )
        assert put.status_code == 200, put.text
        assert _notices(session) == []


class TestSessionPermissionsChangedBroadcast:
    """A session-permission PUT publishes the effective set to connected tabs.

    The permission pill lives in the tab, not in the agent: a grant revoked
    behind the tab's back must reach it as a frame, whether or not an
    agent-bearing bridge holds the session.
    """

    SID = "sess-broadcast-001"
    WS = "ws-broadcast-a"

    @staticmethod
    def _frames(bridge):
        return [c for c in bridge._forwarder.calls if c[1] == "permissions_changed"]

    @pytest.mark.trust_harness
    def test_revoke_publishes_the_effective_set_to_the_connected_tab(
        self, vault, stub_store, live_bridges
    ):
        stub_store.register(self.SID, self.WS)
        _write_ceiling(
            vault,
            self.WS,
            {
                "container": False,
                "filesystem": "read",
                "git": "read",
                "host_bash": "allow",
                "mcp": "banned",
                "network": "banned",
            },
            allow_host_resources=True,
        )
        _session, bridge = _live_session(self.SID, self.WS)
        live_bridges.add(bridge)

        put = client.put(
            f"/api/session/{self.SID}/permissions", json={"host_bash": "banned"}
        )
        assert put.status_code == 200, put.text
        payload = put.json()
        assert payload["effective"]["host_bash"] == {"use": "deny"}

        frames = self._frames(bridge)
        assert len(frames) == 1
        _sid_arg, event_type, data = frames[0]
        assert event_type == "permissions_changed"
        assert data["session_id"] == self.SID
        # The frame carries the ENFORCED set, not the raw overlay: a pill fed
        # from ``raw`` would render a grant the ceiling had already revoked.
        assert data["permissions"] == payload["effective"]
        assert data["raw"] == payload["raw"]
        assert data["resolved_at"] == payload["resolved_at"]
        _assert_iso_utc(data["resolved_at"])

    @pytest.mark.trust_harness
    def test_tab_holding_no_agent_bridge_still_gets_the_frame(
        self, vault, stub_store, live_bridges
    ):
        # The publish is NOT gated on the live-agent notice path: a tab with no
        # agent for this session still needs the pill to refresh.
        stub_store.register(self.SID, self.WS)
        other_session, other_bridge = _live_session("sess-broadcast-other", "ws-other")
        live_bridges.add(other_bridge)

        put = client.put(
            f"/api/session/{self.SID}/permissions", json={"filesystem": "write"}
        )
        assert put.status_code == 200, put.text

        frames = self._frames(other_bridge)
        assert len(frames) == 1
        assert frames[0][2]["session_id"] == self.SID
        # ... while the agent-facing notice stays session-scoped.
        assert _notices(other_session) == []

    @pytest.mark.trust_harness
    def test_publish_is_silent_with_no_connected_tabs(self, vault, stub_store, live_bridges):
        stub_store.register(self.SID, self.WS)
        assert not live_bridges

        put = client.put(
            f"/api/session/{self.SID}/permissions", json={"filesystem": "write"}
        )
        assert put.status_code == 200, put.text
        assert put.json()["raw"]["filesystem"] == {
            "read": "allow",
            "write": "allow",
        }

    @pytest.mark.trust_harness
    def test_publish_survives_a_module_reload_that_rebinds_the_registry(
        self, vault, stub_store, live_bridges
    ):
        """A module reload must NOT rebind the tab registry: it is a singleton.

        Reproduces, deterministically and in-process, the shape a full-repo CI
        run creates via ``tests/integration/harness.py`` (``SysModulesSnapshot``
        / ``_purge_modules``): every ``web_ui.backend*`` module is dropped from
        ``sys.modules`` and the next import builds FRESH module objects.

        The registry used to be a module-level set owned by
        ``web_ui.backend.event_forwarder``, so a purge minted a second, empty
        set: a class defined against the OLD module kept ``__globals__`` = the
        OLD dict and published to nobody (a 200 with no frame -- precisely the
        silent staleness this broadcast exists to prevent).  The set now lives
        in ``web_ui.tab_registry``, which is outside every purge prefix, and
        this module merely aliases it.  The invariant is therefore an IDENTITY
        that survives the reload, asserted positively: a regression breaks the
        identity, it does not merely change a frame count.
        """
        stub_store.register(self.SID, self.WS)
        _session, bridge = _live_session(self.SID, self.WS)

        import web_ui.backend as backend_pkg

        name = "web_ui.backend.event_forwarder"
        saved_module = sys.modules[name]
        saved_attr = backend_pkg.event_forwarder
        saved_registry = set(saved_module._active_tab_bridges)
        reloaded = None
        try:
            # ── the harness purge: drop the module, import it again ────────
            del sys.modules[name]
            reloaded = importlib.import_module(name)
            assert reloaded is not saved_module

            # THE INVARIANT: a FRESH module object, but ONE registry object.
            assert reloaded._active_tab_bridges is saved_module._active_tab_bridges, (
                "the reload rebound the tab registry: a publisher bound to the "
                "previous module object would publish into a set no tab "
                f"registers in (old id={id(saved_module._active_tab_bridges)}, "
                f"new id={id(reloaded._active_tab_bridges)})"
            )

            # Registering through EITHER module object must land in the one set
            # the publisher walks, so the order the harness creates (purge
            # first, fixtures resolving the registry later) is no longer
            # load-bearing.
            reloaded._active_tab_bridges.add(bridge)

            bound = session_routes.EventForwarder.broadcast_permissions_changed
            publisher_registry = bound.__globals__["_active_tab_bridges"]
            assert publisher_registry is reloaded._active_tab_bridges, (
                "the publisher does not walk the shared registry object "
                f"(publisher id={id(publisher_registry)}, current id="
                f"{id(reloaded._active_tab_bridges)})"
            )

            put = client.put(
                f"/api/session/{self.SID}/permissions", json={"filesystem": "write"}
            )
            assert put.status_code == 200, put.text

            frames = self._frames(bridge)
            assert len(frames) == 1, (
                "the PUT returned 200 but published to no bridge: the tab was "
                "registered in a registry the publisher does not walk "
                f"(publisher registry id={id(publisher_registry)} "
                f"size={len(publisher_registry)}, current registry id="
                f"{id(reloaded._active_tab_bridges)} "
                f"size={len(reloaded._active_tab_bridges)})"
            )
            assert frames[0][2]["permissions"] == put.json()["effective"]
        finally:
            # MANDATORY: put ``sys.modules`` and the package attribute back
            # exactly as found, and restore the shared registry's contents.
            # (There is only ONE set now, so clearing it here would be the
            # restore -- and must happen before the update, not instead.)
            sys.modules[name] = saved_module
            backend_pkg.event_forwarder = saved_attr
            saved_module._active_tab_bridges.clear()
            saved_module._active_tab_bridges.update(saved_registry)


class TestWorkspacePermissionsNotice:
    """A workspace-ceiling PUT notifies every live session in that workspace."""

    WS = "ws-notice-b"
    SID = "sess-notice-002"

    @pytest.mark.trust_harness
    def test_put_notifies_only_live_sessions_of_that_workspace(
        self, vault, live_bridges
    ):
        session, bridge = _live_session(self.SID, self.WS)
        live_bridges.add(bridge)
        other_session, other_bridge = _live_session("sess-notice-other", "ws-other")
        live_bridges.add(other_bridge)

        put = client.put(
            f"/api/workspace/{self.WS}/permissions",
            json={"permissions": {"filesystem": "write"}},
        )
        assert put.status_code == 200, put.text

        notices = _notices(session)
        assert len(notices) == 1
        assert notices[0]["metadata"]["kind"] == "permissions_changed"
        assert notices[0]["content"].startswith(SYSTEM_NOTICE_PREFIX)
        assert other_session.user_history == []

    @pytest.mark.trust_harness
    def test_broken_bridge_never_fails_the_write(
        self, vault, live_bridges, monkeypatch
    ):
        session, bridge = _live_session(self.SID, self.WS)
        live_bridges.add(bridge)

        def _boom(text, *, kind):
            raise RuntimeError("bridge exploded")

        monkeypatch.setattr(bridge, "inject_system_notice", _boom)

        put = client.put(
            f"/api/workspace/{self.WS}/permissions",
            json={"permissions": {"filesystem": "write"}},
        )
        assert put.status_code == 200, put.text
        assert _notices(session) == []


# (The two content-sniffing pins that used to live here -- class
# TestSystemNoticeNormalisation -- asserted that a message *content* starting
# with a notice prefix was flagged as a system notification.  That is exactly
# the content-based derivation this fix deleted: the flag is declared by the
# producer (``make_system_notice``), never sniffed.  The new contract is pinned
# for BOTH normaliser copies in
# ``tests/test_bridge_normalize_for_frontend.py`` ("Core-R1" section).)



# ── a system notice must never vanish ────────────────────────────────────────


class TestNoticeCannotBeLost:
    """A permission notice must be DELIVERED, QUEUED, or REFUSED -- never dropped.

    A permission write is enforced on every tool call (``security_gate``
    re-reads the grants), so the notice is the *advisory* half of the same
    control: the agent's live picture of what it may do.  A control whose
    advisory half silently disappears is worse than one with no advisory half
    at all, because the agent keeps planning against a stale picture while
    every call is judged by the new one.

    Two ways it disappeared before this test:

    * the bridge held a session but no LIVE one -> ``inject_system_notice``
      logged at DEBUG and answered a bare ``False``;
    * no bridge held the session at all -> ``_notify_permissions_changed``
      returned, with no queue and no record anywhere.

    Both are asserted here as a FATE, not an intent.
    """

    SID = "sess-notice-lost-001"
    WS = "ws-notice-lost"

    @pytest.mark.trust_harness
    def test_bridge_with_no_live_session_queues_the_notice(self):
        """The bridge cannot append now -- so it must queue for the next turn."""
        _session, bridge = _live_session(self.SID, self.WS)
        bridge._session = None
        bridge._loaded_session = None

        outcome = bridge.inject_system_notice("hello", kind="permissions_changed")

        assert getattr(outcome, "status", outcome) == "queued", (
            "a notice the bridge could not deliver must be QUEUED for the next "
            f"turn (and say so), got {outcome!r}"
        )
        from tools.workspace import notice_delivery

        assert [n.text for n in notice_delivery.pending_notices(self.SID)] == ["hello"]

    @pytest.mark.trust_harness
    def test_put_with_no_live_bridge_records_a_fate(
        self, vault, stub_store, live_bridges
    ):
        """No bridge holds the session: the fate must still be observable."""
        stub_store.register(self.SID, self.WS)
        assert not live_bridges

        from agent import control_ledger

        seen = []
        control_ledger.register_sink(seen.append)
        try:
            put = client.put(
                f"/api/session/{self.SID}/permissions", json={"filesystem": "write"}
            )
        finally:
            control_ledger.unregister_sink(seen.append)
        assert put.status_code == 200, put.text

        fates = [r for r in seen if r.get("kind") == "system_notice"]
        assert fates, (
            "the notice vanished: nothing was appended, nothing was queued and "
            "nothing was recorded, so nobody can observe that the agent was "
            "never told its permissions changed"
        )
        assert fates[0]["outcome"] == "queued"

    @pytest.mark.trust_harness
    def test_drain_puts_the_queued_notice_in_the_transcript(self):
        """``queued`` is a stored row, not a promise: the drain proves the row."""
        from tools.workspace import notice_delivery

        session, bridge = _live_session(self.SID, self.WS)
        notice_delivery.clear_pending_notices(self.SID)
        bridge._session = None
        bridge._loaded_session = None
        queued = bridge.inject_system_notice("drain me", kind="permissions_changed")
        assert getattr(queued, "status", queued) == "queued"
        assert _notices(session) == []

        bridge._session = session
        drained = bridge.drain_pending_notices()

        assert [o.status for o in drained] == ["delivered"], (
            "the drain must deliver the queued notice, got "
            f"{[o.status for o in drained]!r}"
        )
        assert [m["content"] for m in _notices(session)] == ["[System Notice: drain me]"]
        assert notice_delivery.pending_notice_count(self.SID) == 0

    @pytest.mark.trust_harness
    def test_continue_session_drains_before_submitting_the_query(self):
        """The trigger that makes ``queued`` mean "the agent is told" -- order."""
        from tools.workspace import notice_delivery

        session, bridge = _live_session(self.SID, self.WS)
        notice_delivery.clear_pending_notices(self.SID)
        bridge._session = None
        bridge._loaded_session = None
        bridge.inject_system_notice("read me first", kind="permissions_changed")
        bridge._session = session

        seen = {}

        class _StubController:
            is_running = True

            def continue_session(self, query, images=None):
                # Snapshot what the model would read the instant the turn
                # starts: the notice must already be in the transcript.
                seen["query"] = query
                seen["notices_at_submit"] = [
                    m["content"] for m in _notices(session)
                ]

        bridge._controller = _StubController()
        bridge.continue_session("hi")

        assert seen.get("query") == "hi"
        assert seen.get("notices_at_submit") == ["[System Notice: read me first]"], (
            "the queued notice must be drained BEFORE the query is submitted, "
            f"got {seen.get('notices_at_submit')!r}"
        )
        assert [m["content"] for m in _notices(session)] == [
            "[System Notice: read me first]"
        ]

    @pytest.mark.trust_harness
    def test_undeliverable_notice_is_refused_loudly(self, caplog):
        """Neither deliverable nor queueable -> ``refused`` and an ERROR."""
        import logging

        from tools.workspace import notice_delivery

        with caplog.at_level(logging.ERROR):
            outcome = notice_delivery.deliver_system_notice(
                session_id=None, text="x", kind="permissions_changed"
            )

        assert outcome.status == "refused", (
            f"a notice with no session to key a queue on must be REFUSED, got {outcome!r}"
        )
        assert notice_delivery.REFUSAL_MARKER in caplog.text

    @pytest.mark.trust_harness
    def test_a_mock_verdict_is_not_a_delivery(self):
        """A truthy double must never be mistaken for a real delivery."""
        from unittest.mock import MagicMock

        from tools.workspace import notice_delivery

        notice_delivery.clear_pending_notices(self.SID)
        outcome = notice_delivery.deliver_system_notice(
            session_id=self.SID,
            workspace_id=self.WS,
            text="strict",
            kind="permissions_changed",
            deliver=MagicMock(),
        )

        assert outcome.status == "queued", (
            f"a Mock verdict is not a fate and must not count as delivered: {outcome!r}"
        )
        assert notice_delivery.pending_notice_count(self.SID) == 1



# ── host_bash_state: the sibling key that drives the UI badge ──────────────────────


class TestHostBashState:
    """``host_bash_state`` rides the permission responses as a TOP-LEVEL sibling.

    The badge has four states and NONE of them is derivable from the
    effective map alone: ``live`` (granted AND neither the workspace
    ``allow_host_resources`` policy nor the workspace ceiling refuses it),
    ``armed`` (the grant is intact and is refused ONLY by that operator
    policy, so one policy flip enables it), ``capped`` (the grant is intact
    and is refused ONLY by the workspace CEILING, so raising the ceiling
    enables it -- the host-resource policy is not what blocks it), ``off``
    (no grant enabling the host shell).  A client re-deriving the badge from
    ``effective["host_bash"]`` would render ``deny`` for all of ``armed``,
    ``capped`` and ``off`` and could not tell the user their grant is one
    policy flip or one ceiling change from working.

    Pinned here as a FATE of the wire: the state rides the session GET/PUT
    bodies and the ``permissions_changed`` broadcast frame, ALWAYS as a
    sibling of the permission maps -- never as a key inside them.
    """

    SID = "sess-host-state-001"
    WS = "ws-host-state"

    #: Ceiling that grants host_bash; ``allow_host_resources`` decides whether
    #: the operator policy honours the grant (live) or vetoes it (armed).
    CEILING = {
        "container": False,
        "filesystem": True,
        "git": True,
        "host_bash": True,
        "mcp": False,
        "network": False,
    }

    @pytest.mark.trust_harness
    def test_put_and_get_report_live_for_an_enabled_grant(self, vault, stub_store):
        stub_store.register(self.SID, self.WS)
        _write_ceiling(
            vault, self.WS, dict(self.CEILING), allow_host_resources=True
        )

        put = client.put(
            f"/api/session/{self.SID}/permissions", json={"host_bash": "allow"}
        )
        assert put.status_code == 200, put.text
        put_data = put.json()
        assert put_data["effective"]["host_bash"] == {"use": "allow"}
        assert put_data["host_bash_state"] == "live"

        get = client.get(f"/api/session/{self.SID}/permissions")
        assert get.status_code == 200, get.text
        assert get.json()["host_bash_state"] == "live"

    @pytest.mark.trust_harness
    def test_put_and_get_report_off_for_a_ceiling_denied_grant(
        self, vault, stub_store
    ):
        # The ceiling is BINARY: a DENIED host_bash ceiling grain revokes the
        # session's grant outright, so the effective entry is ``deny`` and the
        # badge reports ``off`` (nothing granted -- the session's own ask never
        # reaches the gate).
        stub_store.register(self.SID, self.WS)
        _write_ceiling(
            vault,
            self.WS,
            {**self.CEILING, "host_bash": False},
            allow_host_resources=True,
        )

        put = client.put(
            f"/api/session/{self.SID}/permissions", json={"host_bash": "ask"}
        )
        assert put.status_code == 200, put.text
        put_data = put.json()
        assert put_data["effective"]["host_bash"] == {"use": "deny"}
        assert put_data["host_bash_state"] == "off"

        get = client.get(f"/api/session/{self.SID}/permissions")
        assert get.status_code == 200, get.text
        assert get.json()["host_bash_state"] == "off"

    @pytest.mark.trust_harness
    def test_armed_when_only_the_operator_policy_vetoes_the_grant(
        self, vault, stub_store
    ):
        """A vetoed allow is ``armed``, not ``off``: the grant is intact."""
        stub_store.register(self.SID, self.WS)
        # No allow_host_resources key -> the operator policy forces host_bash
        # to banned WITHOUT the session having asked for a ban.
        _write_ceiling(vault, self.WS, dict(self.CEILING))

        put = client.put(
            f"/api/session/{self.SID}/permissions", json={"host_bash": "allow"}
        )
        assert put.status_code == 200, put.text
        put_data = put.json()
        # Enforced: the veto still denies it.
        assert put_data["effective"]["host_bash"] == {"use": "deny"}
        assert put_data["raw"]["host_bash"] == {"use": "allow"}
        # ... but the badge is told the grant is one policy flip away.
        assert put_data["host_bash_state"] == "armed"

        get = client.get(f"/api/session/{self.SID}/permissions")
        assert get.status_code == 200, get.text
        assert get.json()["host_bash_state"] == "armed"

    @pytest.mark.trust_harness
    def test_state_is_a_sibling_never_a_key_inside_the_permission_maps(
        self, vault, stub_store
    ):
        stub_store.register(self.SID, self.WS)
        _write_ceiling(
            vault, self.WS, dict(self.CEILING), allow_host_resources=True
        )

        put = client.put(
            f"/api/session/{self.SID}/permissions", json={"host_bash": "allow"}
        )
        assert put.status_code == 200, put.text
        put_data = put.json()
        assert put_data["host_bash_state"] == "live"
        assert "host_bash_state" not in put_data["effective"]
        assert "host_bash_state" not in put_data["raw"]

    @pytest.mark.trust_harness
    def test_broadcast_frame_carries_the_state_as_a_sibling(
        self, vault, stub_store, live_bridges
    ):
        stub_store.register(self.SID, self.WS)
        _write_ceiling(
            vault, self.WS, dict(self.CEILING), allow_host_resources=True
        )
        _session, bridge = _live_session(self.SID, self.WS)
        live_bridges.add(bridge)

        put = client.put(
            f"/api/session/{self.SID}/permissions", json={"host_bash": "allow"}
        )
        assert put.status_code == 200, put.text

        frames = [
            c for c in bridge._forwarder.calls if c[1] == "permissions_changed"
        ]
        assert len(frames) == 1
        data = frames[0][2]
        assert data["host_bash_state"] == "live"
        assert "host_bash_state" not in data["permissions"]

    # --- entry-map native grants (the authoritative stored shape) ----------

    def _seed_sidecar(self, vault, host_bash):
        """Write a session grants sidecar carrying *host_bash* VERBATIM.

        The sidecar is the authoritative stored shape (one entry map per
        resource), so a hand-written literal here is the only way to pin the
        reader against values the PUT normalizer would have rewritten.
        """
        _write_json(
            session_grants_path(vault, self.WS, self.SID),
            _raw(host_bash=host_bash),
        )

    @pytest.mark.trust_harness
    def test_hand_written_entry_map_allow_reads_live(self, vault, stub_store):
        stub_store.register(self.SID, self.WS)
        _write_ceiling(
            vault, self.WS, dict(self.CEILING), allow_host_resources=True
        )
        self._seed_sidecar(vault, {"use": "allow"})

        get = client.get(f"/api/session/{self.SID}/permissions")
        assert get.status_code == 200, get.text
        data = get.json()
        assert data["effective"]["host_bash"] == {"use": "allow"}
        assert data["host_bash_state"] == "live"

    @pytest.mark.trust_harness
    def test_hand_written_entry_map_deny_reads_off(self, vault, stub_store):
        stub_store.register(self.SID, self.WS)
        _write_ceiling(
            vault, self.WS, dict(self.CEILING), allow_host_resources=True
        )
        self._seed_sidecar(vault, {"use": "deny"})

        get = client.get(f"/api/session/{self.SID}/permissions")
        assert get.status_code == 200, get.text
        data = get.json()
        assert data["effective"]["host_bash"] == {"use": "deny"}
        assert data["host_bash_state"] == "off"

    @pytest.mark.trust_harness
    def test_hand_written_entry_map_ask_reads_off(self, vault, stub_store):
        # ``ask`` is not meaningful for host_bash: it refuses, so it never
        # counts as a granted host shell and the badge stays ``off``.
        stub_store.register(self.SID, self.WS)
        _write_ceiling(
            vault, self.WS, dict(self.CEILING), allow_host_resources=True
        )
        self._seed_sidecar(vault, {"use": "ask"})

        get = client.get(f"/api/session/{self.SID}/permissions")
        assert get.status_code == 200, get.text
        data = get.json()
        assert data["effective"]["host_bash"] == {"use": "ask"}
        assert data["host_bash_state"] == "off"

    @pytest.mark.trust_harness
    def test_hand_written_legacy_scalar_allow_reads_live(
        self, vault, stub_store
    ):
        # The legacy scalar spelling must read the SAME as its entry map.
        stub_store.register(self.SID, self.WS)
        _write_ceiling(
            vault, self.WS, dict(self.CEILING), allow_host_resources=True
        )
        _write_json(
            session_grants_path(vault, self.WS, self.SID),
            {"host_bash": "allow"},
        )

        get = client.get(f"/api/session/{self.SID}/permissions")
        assert get.status_code == 200, get.text
        data = get.json()
        assert data["effective"]["host_bash"] == {"use": "allow"}
        assert data["host_bash_state"] == "live"

    def test_host_bash_grant_enabled_reads_every_grant_spelling(self):
        """The ONE reader: entry map, legacy scalar and boolean agree."""
        from security.security_gate import host_bash_grant_enabled

        # Enabled spellings.
        assert host_bash_grant_enabled({"use": "allow"}) is True
        assert host_bash_grant_enabled("allow") is True
        assert host_bash_grant_enabled(True) is True
        # A non-empty TRUTHY deny map must NOT read as enabled (a bare
        # truthiness test would wrongly grant it).
        assert host_bash_grant_enabled({"use": "deny"}) is False
        assert host_bash_grant_enabled({"use": "ask"}) is False
        assert host_bash_grant_enabled("ask") is False
        assert host_bash_grant_enabled("banned") is False
        assert host_bash_grant_enabled(False) is False
        # Absent / unreadable values fail closed.
        assert host_bash_grant_enabled(None) is False
        assert host_bash_grant_enabled({}) is False
        assert host_bash_grant_enabled(object()) is False


class TestPutEntryMapSpelling:
    """PUT accepts the ENTRY-MAP spelling (the canonical stored shape).

    Before the fix the body dict was fed straight to the legacy two-axis
    parser, so a perfectly canonical ``{"git": {"read": "allow"}}`` was
    refused 422.  The map is now validated PER ENTRY (naming the vocab layer
    and the valid entries / policies) and stored through
    ``normalize_session_grant`` with NO widening: an entry the caller did not
    name stays deny.  Every expectation below is a LITERAL.
    """

    SID = "sess-entrymap-001"
    WS = "ws-entrymap-a"

    CEILING = {
        "container": False,
        "filesystem": True,
        "git": True,
        "host_bash": False,
        "mcp": False,
        "network": False,
    }

    @pytest.mark.trust_harness
    def test_put_entry_map_is_accepted_and_stored_canonically(
        self, vault, stub_store
    ):
        stub_store.register(self.SID, self.WS)
        _write_ceiling(vault, self.WS, dict(self.CEILING))

        body = {"git": {"read": "allow", "commit_on_feature_branches": "allow"}}
        put = client.put(f"/api/session/{self.SID}/permissions", json=body)
        assert put.status_code == 200, put.text
        data = put.json()

        # STORED: exactly the entries the caller named (sparse).
        assert data["raw"]["git"] == {
            "read": "allow",
            "commit_on_feature_branches": "allow",
        }
        # EFFECTIVE: every declared git entry spelled out -- push stays DENY,
        # and commit_all_branches stays DENY (a named entry implies nothing).
        assert data["effective"]["git"] == {
            "read": "allow",
            "commit_on_feature_branches": "allow",
            "commit_all_branches": "deny",
            "push": "deny",
        }

        sidecar = json.loads(
            session_grants_path(vault, self.WS, self.SID).read_text(
                encoding="utf-8"
            )
        )
        assert sidecar["git"] == {
            "read": "allow",
            "commit_on_feature_branches": "allow",
        }

    @pytest.mark.trust_harness
    def test_put_entry_map_ask_policy_is_stored_not_refused(
        self, vault, stub_store
    ):
        # The two-axis NESTED form refuses an ``ask`` policy by name; an ENTRY
        # map entry legitimately carries 'ask' (design 4: the policy IS the
        # value), and it is enforced -- never silently widened -- at decision
        # time.
        stub_store.register(self.SID, self.WS)
        _write_ceiling(vault, self.WS, dict(self.CEILING))

        put = client.put(
            f"/api/session/{self.SID}/permissions",
            json={"git": {"read": "ask"}},
        )
        assert put.status_code == 200, put.text
        data = put.json()
        assert data["raw"]["git"] == {"read": "ask"}
        assert data["effective"]["git"] == {
            "read": "ask",
            "commit_on_feature_branches": "deny",
            "commit_all_branches": "deny",
            "push": "deny",
        }

    @pytest.mark.trust_harness
    def test_put_entry_map_unknown_entry_name_422(self, vault, stub_store):
        stub_store.register(self.SID, self.WS)
        _write_ceiling(vault, self.WS, dict(self.CEILING))

        put = client.put(
            f"/api/session/{self.SID}/permissions",
            json={"git": {"bogus_entry": "allow"}},
        )
        assert put.status_code == 422
        errors = put.json().get("detail", {}).get("errors", [])
        assert errors == [
            "git: unknown entry 'bogus_entry' (valid entries for git: "
            "['read', 'commit_on_feature_branches', 'commit_all_branches', "
            "'push'])"
        ]
        # Nothing was written: the store still carries no git sidecar.
        assert not session_grants_path(vault, self.WS, self.SID).exists()

    @pytest.mark.trust_harness
    def test_put_entry_map_invalid_policy_422(self, vault, stub_store):
        stub_store.register(self.SID, self.WS)
        _write_ceiling(vault, self.WS, dict(self.CEILING))

        put = client.put(
            f"/api/session/{self.SID}/permissions",
            json={"git": {"read": "maybe"}},
        )
        assert put.status_code == 422
        errors = put.json().get("detail", {}).get("errors", [])
        assert errors == [
            "git:read: unknown permission policy 'maybe' (valid: "
            "['deny', 'ask', 'allow'])"
        ]
        assert not session_grants_path(vault, self.WS, self.SID).exists()

    @pytest.mark.trust_harness
    def test_put_entry_map_reports_every_bad_pair(self, vault, stub_store):
        stub_store.register(self.SID, self.WS)
        _write_ceiling(vault, self.WS, dict(self.CEILING))

        put = client.put(
            f"/api/session/{self.SID}/permissions",
            json={"git": {"read": "maybe", "nope": "allow"}},
        )
        assert put.status_code == 422
        errors = put.json().get("detail", {}).get("errors", [])
        # Every bad pair is reported, in BODY order -- neither error short-
        # circuits the other (the first bad pair is the policy on git:read,
        # the second is the undeclared entry name 'nope').
        assert errors == [
            "git:read: unknown permission policy 'maybe' (valid: "
            "['deny', 'ask', 'allow'])",
            "git: unknown entry 'nope' (valid entries for git: "
            "['read', 'commit_on_feature_branches', 'commit_all_branches', "
            "'push'])",
        ]
        assert not session_grants_path(vault, self.WS, self.SID).exists()

    @pytest.mark.trust_harness
    def test_put_legacy_scalar_still_migrates_in_a_mixed_body(
        self, vault, stub_store
    ):
        # A legacy scalar beside an entry map: the scalar keeps the migration
        # path, the entry map is stored as given, and git:write-style widening
        # never happens for either spelling.
        stub_store.register(self.SID, self.WS)
        _write_ceiling(vault, self.WS, dict(self.CEILING))

        put = client.put(
            f"/api/session/{self.SID}/permissions",
            json={"filesystem": "write", "git": {"read": "allow"}},
        )
        assert put.status_code == 200, put.text
        data = put.json()
        assert data["raw"]["filesystem"] == {"read": "allow", "write": "allow"}
        assert data["raw"]["git"] == {"read": "allow"}
        assert data["effective"]["git"] == {
            "read": "allow",
            "commit_on_feature_branches": "deny",
            "commit_all_branches": "deny",
            "push": "deny",
        }
