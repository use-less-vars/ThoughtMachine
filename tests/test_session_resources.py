"""Pins for ``GET /api/session/{session_id}/resources`` (session resource list).

LIST-ONLY endpoint: one row per resource of the union of the SESSION grant map
(the vault permission-store sidecar) and the WORKSPACE ceiling map
(``config.json['permissions']``, ``docker`` folded onto ``container`` by the
gate's own ``_WORKSPACE_RESOURCE_MAP``), restricted to ``RESOURCE_CATALOG``
resources.  Each row carries the stored grant's two axes
(``session_level`` / ``session_policy``), the raw ``workspace_ceiling`` value,
the gate's own resolved ``effective_level`` and the ``source`` layer that
decided it -- in the gate's refusal vocabulary
(``security.security_gate._denial_layer_label``).

Isolation follows ``tests/test_two_axis_policy_deny_wire.py``: all vault-backed
state goes to a per-test temp vault via ``THOUGHTMACHINE_VAULT_ROOT``, and the
session store is stubbed.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import web_ui.backend.session_routes as session_routes
from web_ui.backend.server import app
from security.resource_catalog import RESOURCE_CATALOG
from security.security_gate import _denial_layer_label, _mark_host_resource_veto
from thoughtmachine.permission_store import session_grants_path

client = TestClient(app)

#: A fully permissive workspace ceiling, so a session grant survives the merge
#: and the assertions are about the GRANT, not about the ceiling.
PERMISSIVE_CEILING = {
    "container": True,
    "filesystem": True,
    "git": True,
    "host_bash": True,
    "mcp": True,
    "network": True,
}


# ---------------------------------------------------------------------------
# helpers / fixtures
# ---------------------------------------------------------------------------


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _write_ceiling(vault: Path, ws: str, permissions: dict) -> None:
    """Write a permissive capability set plus the workspace ceiling."""
    _write_json(
        vault / "workspaces" / ws / "capabilities.json",
        {
            "allow_docker": True,
            "allow_network": True,
            "filesystem_write": True,
            "git_available": True,
        },
    )
    _write_json(
        vault / "workspaces" / ws / "config.json",
        {"permissions": permissions, "allow_host_resources": True},
    )


def _write_sidecar(vault: Path, ws: str, sid: str, grants: dict) -> None:
    """Write a PARTIAL session grant sidecar directly (bypassing the PUT, which
    always stores the full session schema)."""
    _write_json(session_grants_path(vault, ws, sid), grants)


class _FakeSession:
    def __init__(self, session_id: str, workspace_id: str):
        self.session_id = session_id
        self.workspace_id = workspace_id
        self.id = session_id


class _StubSessionStore:
    def __init__(self):
        self.sessions = {}

    def register(self, session_id: str, workspace_id: str) -> None:
        self.sessions[session_id] = _FakeSession(session_id, workspace_id)

    def load_session(self, session_id: str, workspace_id=None):
        return self.sessions.get(session_id)


@pytest.fixture
def vault(tmp_path, monkeypatch):
    root = tmp_path / "vault"
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(root))
    return root


@pytest.fixture
def stub_store(monkeypatch):
    store = _StubSessionStore()
    monkeypatch.setattr(session_routes, "_get_store", lambda: store)
    return store


def _get(vault, stub_store, sid: str) -> dict:
    resp = client.get(f"/api/session/{sid}/resources")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _row(payload: dict, name: str) -> dict:
    rows = {row["name"]: row for row in payload["resources"]}
    assert name in rows, f"no row for {name!r}; got {sorted(rows)}"
    return rows[name]


# ---------------------------------------------------------------------------
# 1. the LIST-ONLY endpoint shape
# ---------------------------------------------------------------------------


class TestSessionResourcesList:
    SID = "sess-resources-001"
    WS = "ws-resources-a"

    def _setup(self, vault, stub_store, ceiling=None):
        stub_store.register(self.SID, self.WS)
        _write_ceiling(vault, self.WS, dict(ceiling or PERMISSIVE_CEILING))

    @pytest.mark.trust_harness
    def test_grant_allowed_under_permissive_ceiling_is_attributed_to_the_grant(
        self, vault, stub_store
    ):
        self._setup(vault, stub_store)
        put = client.put(
            f"/api/session/{self.SID}/permissions",
            json={"git": "write", "filesystem": "read"},
        )
        assert put.status_code == 200, put.text

        payload = _get(vault, stub_store, self.SID)
        git = _row(payload, "git")
        assert git["session_level"] == "write"
        assert git["session_policy"] == "allow"
        assert git["workspace_ceiling"] is True
        # the gate's own resolved value: the ENTRY MAP it grants, verbatim
        assert git["effective_level"] == {
            "read": "allow",
            "commit_on_feature_branches": "allow",
            "commit_all_branches": "allow",
            "push": "deny",
        }
        assert git["source"] == "session grant"
        # The response is a plain JSON object: the rows plus the resolution
        # timestamp and the gate's fail-closed cause ("" on a clean read).
        assert sorted(payload) == ["fail_closed_reason", "resolved_at", "resources"]
        assert payload["fail_closed_reason"] == ""
        assert isinstance(payload["resolved_at"], str)

    @pytest.mark.trust_harness
    def test_ceiling_that_lowers_the_grant_is_named_as_the_source(
        self, vault, stub_store
    ):
        ceiling = dict(PERMISSIVE_CEILING)
        ceiling["git"] = "banned"
        self._setup(vault, stub_store, ceiling)
        put = client.put(
            f"/api/session/{self.SID}/permissions", json={"git": "write"}
        )
        assert put.status_code == 200, put.text

        git = _row(_get(vault, stub_store, self.SID), "git")
        assert git["session_level"] == "write"
        assert git["session_policy"] == "allow"
        assert git["workspace_ceiling"] == "banned"
        assert git["effective_level"] == {
            "read": "deny",
            "commit_on_feature_branches": "deny",
            "commit_all_branches": "deny",
            "push": "deny",
        }
        # the binary ceiling DERIVES a deny from the legacy "banned" bound, so
        # the gate's own level label for the ceiling is the binary "false"
        assert git["source"] == "workspace ceiling (false)"

    @pytest.mark.trust_harness
    def test_stored_deny_reports_both_axes_and_collapses_only_the_effective_level(
        self, vault, stub_store
    ):
        self._setup(vault, stub_store)
        put = client.put(
            f"/api/session/{self.SID}/permissions",
            json={"git": {"level": "write", "policy": "deny"}},
        )
        assert put.status_code == 200, put.text

        git = _row(_get(vault, stub_store, self.SID), "git")
        # The STORED axes are reported as written ...
        assert git["session_level"] == "write"
        assert git["session_policy"] == "deny"
        # ... and only the EFFECTIVE value is the deny collapse: the all-deny
        # entry map the gate resolved.
        assert git["effective_level"] == {
            "read": "deny",
            "commit_on_feature_branches": "deny",
            "commit_all_branches": "deny",
            "push": "deny",
        }
        # The ceiling did not restrict it (the stored deny already did), so the
        # gate attributes the value to the session's own grant.
        assert git["source"] == "session grant"

    @pytest.mark.trust_harness
    def test_ceiling_only_resource_is_listed_with_the_default_grant(
        self, vault, stub_store
    ):
        """A ceiling key with NO stored grant is still a row: ``session_level``
        reports the ``SessionPermissions`` default the gate fills the absent key
        with, as a scalar (policy ``allow``)."""
        self._setup(vault, stub_store, {"network": "write"})
        _write_sidecar(vault, self.WS, self.SID, {"git": "write"})

        payload = _get(vault, stub_store, self.SID)
        network = _row(payload, "network")
        assert network["session_level"] == "banned"  # SessionPermissions default
        assert network["session_policy"] == "allow"
        assert network["workspace_ceiling"] == "write"
        assert network["effective_level"] == {"use": "deny"}
        assert network["source"] == "session grant"

    @pytest.mark.trust_harness
    def test_resource_in_neither_map_is_absent_from_the_row_set(
        self, vault, stub_store
    ):
        """Row set = (session grants | workspace ceiling) & RESOURCE_CATALOG: a
        catalog resource in NEITHER map -- and any non-catalog key -- is absent."""
        self._setup(vault, stub_store, {"container": True})
        _write_sidecar(vault, self.WS, self.SID, {"git": "write"})

        payload = _get(vault, stub_store, self.SID)
        names = [row["name"] for row in payload["resources"]]
        assert names == ["container", "git"]
        assert "credential" not in names
        assert "network" not in names
        assert "host_bash" not in names
        assert all(name in RESOURCE_CATALOG for name in names)

    @pytest.mark.trust_harness
    def test_non_catalog_keys_are_dropped_by_the_row_set_rule(self):
        """Unit pin on the row-set rule: an unknown key in EITHER map never
        becomes a row, and a legacy ``docker`` CEILING key folds onto
        ``container`` (the gate's own ``_WORKSPACE_RESOURCE_MAP``)."""
        rows = session_routes._session_resource_rows(
            grants={"git": "write", "not_a_resource": "write"},
            ceiling={"docker": True, "another_bogus_key": "write"},
            effective={"container": True, "git": "write"},
        )
        by_name = {row["name"]: row for row in rows}
        assert sorted(by_name) == ["container", "git"]
        assert by_name["container"]["workspace_ceiling"] is True
        assert by_name["container"]["effective_level"] is True

    @pytest.mark.trust_harness
    def test_unknown_session_is_404_with_the_permissions_endpoint_wording(self):
        resources = client.get("/api/session/no-such-session/resources")
        permissions = client.get("/api/session/no-such-session/permissions")
        assert resources.status_code == 404
        assert permissions.status_code == 404
        assert resources.json() == permissions.json()
        assert resources.json()["detail"] == "Session not found: no-such-session"


# ---------------------------------------------------------------------------
# 2. the source vocabulary must not drift from the gate's own
# ---------------------------------------------------------------------------


class TestSourceVocabularyMatchesTheGate:
    @pytest.mark.trust_harness
    def test_labels_are_the_gate_denial_layer_labels(self):
        assert session_routes._SOURCE_SESSION_GRANT == _denial_layer_label({}, "")
        assert (
            session_routes._SOURCE_HOST_RESOURCE_POLICY
            == _denial_layer_label(_mark_host_resource_veto({}), "")
        )
        assert (
            session_routes._ceiling_source_label("write")
            == _denial_layer_label({}, "write")
        )
        assert (
            session_routes._ceiling_source_label("banned")
            == _denial_layer_label({}, "banned")
        )
