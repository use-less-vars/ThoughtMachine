"""
Workspace detail page core (Layer 2) — backend permission persistence.

Covers PUT /api/workspace/{ws_id}/permissions accepting an optional
``allow_host_resources`` flag:

  - explicit ``allow_host_resources: true`` is persisted to config.json and
    reflected in the response;
  - omitting the field leaves the previously saved value untouched;
  - GET /api/workspace/{ws_id}/permissions reflects the persisted value;
  - unknown resource names still reject with 422.

Run:  python3 -m pytest web_ui/backend/tests/test_workspace_routes.py -q
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

import web_ui.backend.workspace_routes as workspace_routes
from web_ui.backend.server import app

client = TestClient(app)

# The workspace ceiling is BINARY: true permits the grain, false denies it.
VALID_PERMISSIONS = {"filesystem": True, "host_bash": False}


@pytest.fixture
def fake_ws_dir(monkeypatch, tmp_path):
    """Point the permissions endpoints at a throwaway workspace directory.

    BOTH seams that touch ``config.json`` must be redirected.  The handler
    *writes* the file through ``_workspace_dir(ws_id)`` (patched here), but it
    *reads* it back through ``_load_workspace_config`` ->
    ``workspace_routes.load_workspace_config``, which resolves
    ``<vault_root>/workspaces/<id>/config.json`` and is governed by the real
    vault, NOT by ``_workspace_dir``.  Redirecting the read seam too keeps the
    two seams consistent inside the test, so a seeded config is actually seen.
    """
    ws_dir = tmp_path / "ws-test"
    ws_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(workspace_routes, "_workspace_dir", lambda ws_id: ws_dir)
    monkeypatch.setattr(workspace_routes, "ensure_workspace_dirs", lambda ws_id: None)

    def _load_from_fake_dir(ws_id):
        cfg_path = ws_dir / "config.json"
        return json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.exists() else {}

    monkeypatch.setattr(workspace_routes, "load_workspace_config", _load_from_fake_dir)
    return ws_dir


def _seed_config(ws_dir, **overrides):
    """Write a starting config.json via the module's own saver."""
    cfg = {
        "purpose": "general",
        "allow_host_resources": False,
        "permissions": dict(VALID_PERMISSIONS),
    }
    cfg.update(overrides)
    workspace_routes._save_workspace_config("ws-test", cfg)


# ══════════════════════════════════════════════════════════════════════════════
# PUT /api/workspace/{ws_id}/permissions — allow_host_resources handling
# ══════════════════════════════════════════════════════════════════════════════


class TestPutPermissionsAllowHostResources:
    @pytest.mark.trust_harness
    def test_explicit_true_persists_and_is_reflected(self, fake_ws_dir):
        _seed_config(fake_ws_dir, allow_host_resources=False)

        resp = client.put(
            "/api/workspace/ws-test/permissions",
            json={
                "permissions": dict(VALID_PERMISSIONS),
                "allow_host_resources": True,
            },
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["allow_host_resources"] is True
        assert data["permissions"] == VALID_PERMISSIONS

        # Persisted to config.json
        cfg = workspace_routes._load_workspace_config("ws-test")
        assert cfg["allow_host_resources"] is True
        assert cfg["permissions"] == VALID_PERMISSIONS

    @pytest.mark.trust_harness
    def test_explicit_false_persists(self, fake_ws_dir):
        _seed_config(fake_ws_dir, allow_host_resources=True)

        resp = client.put(
            "/api/workspace/ws-test/permissions",
            json={
                "permissions": dict(VALID_PERMISSIONS),
                "allow_host_resources": False,
            },
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["allow_host_resources"] is False
        cfg = workspace_routes._load_workspace_config("ws-test")
        assert cfg["allow_host_resources"] is False

    @pytest.mark.trust_harness
    def test_omitted_field_leaves_saved_value_untouched(self, fake_ws_dir):
        _seed_config(fake_ws_dir, allow_host_resources=False)

        resp = client.put(
            "/api/workspace/ws-test/permissions",
            json={"permissions": dict(VALID_PERMISSIONS)},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["allow_host_resources"] is False
        cfg = workspace_routes._load_workspace_config("ws-test")
        assert cfg["allow_host_resources"] is False

        # And the inverse: a previously True value survives an omission too.
        _seed_config(fake_ws_dir, allow_host_resources=True)
        resp = client.put(
            "/api/workspace/ws-test/permissions",
            json={"permissions": dict(VALID_PERMISSIONS)},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["allow_host_resources"] is True
        assert workspace_routes._load_workspace_config("ws-test")[
            "allow_host_resources"
        ] is True

    @pytest.mark.trust_harness
    def test_omitted_field_still_updates_permissions(self, fake_ws_dir):
        _seed_config(fake_ws_dir, allow_host_resources=True)

        resp = client.put(
            "/api/workspace/ws-test/permissions",
            json={"permissions": {"git": True}},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["permissions"] == {"git": True}
        assert data["allow_host_resources"] is True
        cfg = workspace_routes._load_workspace_config("ws-test")
        assert cfg["permissions"] == {"git": True}
        assert cfg["allow_host_resources"] is True


# ══════════════════════════════════════════════════════════════════════════════
# GET /api/workspace/{ws_id}/permissions — reflects persisted value
# ══════════════════════════════════════════════════════════════════════════════


class TestGetPermissionsAllowHostResources:
    @pytest.mark.trust_harness
    def test_get_reflects_persisted_value(self, fake_ws_dir):
        _seed_config(fake_ws_dir, allow_host_resources=True)

        resp = client.get("/api/workspace/ws-test/permissions")
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["allow_host_resources"] is True
        assert data["permissions"] == VALID_PERMISSIONS
        assert data["workspace_id"] == "ws-test"


# ══════════════════════════════════════════════════════════════════════════════
# Validation still enforced
# ══════════════════════════════════════════════════════════════════════════════


class TestPutPermissionsValidation:
    @pytest.mark.trust_harness
    def test_unknown_resource_rejected_with_422(self, fake_ws_dir):
        _seed_config(fake_ws_dir)

        resp = client.put(
            "/api/workspace/ws-test/permissions",
            json={"permissions": {"not_a_resource": "read"}},
        )
        assert resp.status_code == 422, resp.text
        detail = resp.json().get("detail", {})
        errors = detail.get("errors", []) if isinstance(detail, dict) else []
        assert isinstance(errors, list) and errors

    @pytest.mark.trust_harness
    def test_invalid_level_rejected_with_422(self, fake_ws_dir):
        _seed_config(fake_ws_dir)

        resp = client.put(
            "/api/workspace/ws-test/permissions",
            json={"permissions": {"filesystem": "superuser"}},
        )
        assert resp.status_code == 422, resp.text
        detail = resp.json().get("detail", {})
        errors = detail.get("errors", []) if isinstance(detail, dict) else []
        assert isinstance(errors, list) and errors


# ════════════════════════════════════════════════════════════════════════════════
# resource_placement — resolved placement payload (GET) + persistence (PUT)
# ════════════════════════════════════════════════════════════════════════════════


class TestGetPermissionsResourcePlacementPayload:
    @pytest.mark.trust_harness
    def test_get_payload_lists_every_placed_resource(self, fake_ws_dir):
        _seed_config(
            fake_ws_dir,
            allow_host_resources=True,
            resource_placement={"git": "container"},
        )

        resp = client.get("/api/workspace/ws-test/permissions")
        assert resp.status_code == 200, resp.text
        payload = resp.json()["resource_placement"]
        assert set(payload) >= {"git", "ee_solver", "host_bash", "filesystem"}

        # A resource the workspace pins is sourced from the workspace map.
        git = payload["git"]
        assert git["declared"] == "container"
        assert git["placement"] == "container"
        assert git["source"] == "workspace"
        assert git["allowed"] is True
        assert git["layer"] is None

        # A resource the workspace does not mention keeps its declared value.
        ee_solver = payload["ee_solver"]
        assert ee_solver["declared"] == "host"
        assert ee_solver["placement"] == "host"
        assert ee_solver["source"] == "declared"
        assert ee_solver["allowed"] is True
        assert ee_solver["layer"] is None

        # The workspace ceiling (permissions.host_bash is false) is its own
        # layer and refuses before the kill switch is consulted.
        host_bash = payload["host_bash"]
        assert host_bash["allowed"] is False
        assert host_bash["layer"] == "ceiling"

    @pytest.mark.trust_harness
    def test_get_payload_marks_kill_switch_refusal(self, fake_ws_dir):
        _seed_config(fake_ws_dir, allow_host_resources=False)

        resp = client.get("/api/workspace/ws-test/permissions")
        assert resp.status_code == 200, resp.text
        payload = resp.json()["resource_placement"]
        ee_solver = payload["ee_solver"]
        assert ee_solver["placement"] == "host"
        assert ee_solver["source"] == "declared"
        assert ee_solver["allowed"] is False
        assert ee_solver["layer"] == "kill switch"
        assert "allow_host_resources" in ee_solver["reason"]

    @pytest.mark.trust_harness
    def test_get_payload_marks_disabled_placement(self, fake_ws_dir):
        _seed_config(
            fake_ws_dir,
            allow_host_resources=True,
            resource_placement={"git": "disabled"},
        )

        resp = client.get("/api/workspace/ws-test/permissions")
        assert resp.status_code == 200, resp.text
        git = resp.json()["resource_placement"]["git"]
        assert git["declared"] == "container"
        assert git["placement"] == "disabled"
        assert git["source"] == "workspace"
        assert git["allowed"] is False
        assert git["layer"] == "placement"


class TestPutPermissionsResourcePlacement:
    @pytest.mark.trust_harness
    def test_placement_persists_and_is_echoed(self, fake_ws_dir):
        _seed_config(fake_ws_dir, allow_host_resources=True)

        resp = client.put(
            "/api/workspace/ws-test/permissions",
            json={
                "permissions": dict(VALID_PERMISSIONS),
                "resource_placement": {"git": "container"},
            },
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["resource_placement"]["git"]["placement"] == "container"
        assert data["resource_placement"]["git"]["source"] == "workspace"
        assert workspace_routes._load_workspace_config("ws-test")[
            "resource_placement"
        ] == {"git": "container"}

    @pytest.mark.trust_harness
    def test_omitted_placement_leaves_saved_map_untouched(self, fake_ws_dir):
        _seed_config(
            fake_ws_dir,
            allow_host_resources=True,
            resource_placement={"git": "disabled"},
        )

        resp = client.put(
            "/api/workspace/ws-test/permissions",
            json={"permissions": dict(VALID_PERMISSIONS)},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["resource_placement"]["git"]["placement"] == "disabled"
        assert data["resource_placement"]["git"]["allowed"] is False
        cfg = workspace_routes._load_workspace_config("ws-test")
        assert cfg["resource_placement"] == {"git": "disabled"}


class TestPutPermissionsResourcePlacementValidation:
    @pytest.mark.trust_harness
    @pytest.mark.parametrize(
        "bad_map",
        [
            {"git": "garbled"},
            {"not_a_resource": "host"},
            {"git": "host"},
            {"ee_solver": "container"},
            {"git": 5},
        ],
    )
    def test_invalid_placement_rejected_with_422(self, fake_ws_dir, bad_map):
        _seed_config(fake_ws_dir, allow_host_resources=True)

        resp = client.put(
            "/api/workspace/ws-test/permissions",
            json={
                "permissions": dict(VALID_PERMISSIONS),
                "resource_placement": bad_map,
            },
        )
        assert resp.status_code == 422, resp.text
        detail = resp.json().get("detail", {})
        errors = detail.get("errors", []) if isinstance(detail, dict) else []
        assert isinstance(errors, list) and errors

        # Nothing was persisted: the refusal is fail-closed.
        call_errors = [e for e in errors if "resource" in e or "placement" in e]
        assert call_errors, errors
        cfg = workspace_routes._load_workspace_config("ws-test")
        assert "resource_placement" not in cfg
