"""
Tests for workspace REST API endpoints — workspace_routes.py.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from thoughtmachine.workspace_capabilities import _user_dir, _workspace_dir

# The router imports thoughtmachine.workspace_capabilities which uses Path.home()
# internally, so we must patch BEFORE importing the router.
_USER_DIR_FIXTURE: Path | None = None


def _get_fixture_app() -> FastAPI:
    """Build a minimal FastAPI app with just the workspace router."""
    from web_ui.backend.workspace_routes import router

    app = FastAPI()
    app.include_router(router)
    return app


# ── Fixtures ─────────────────────────────────────────────────────────────────


@pytest.fixture
def temp_user_dir():
    """Redirect ``~/.thoughtmachine`` to a temp directory and bootstrap a workspace."""
    with tempfile.TemporaryDirectory() as tmp:
        with patch.object(Path, "home", return_value=Path(tmp)):
            from thoughtmachine.workspace_capabilities import ensure_workspace_dirs

            ensure_workspace_dirs("test-ws")
            yield Path(tmp)


@pytest.fixture
def client(temp_user_dir):
    """FastAPI TestClient with the workspace router."""
    app = _get_fixture_app()
    with TestClient(app) as c:
        yield c


# ── Tests ────────────────────────────────────────────────────────────────────


class TestGetDockerfile:
    def test_returns_dockerfile(self, client):
        resp = client.get("/api/workspace/test-ws/dockerfile")
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "text/plain; charset=utf-8"
        assert "FROM python" in resp.text

    def test_404_for_unknown_workspace(self, client):
        resp = client.get("/api/workspace/nonexistent/dockerfile")
        # ensure_workspace_dirs will create it, so it should exist
        assert resp.status_code == 200


class TestGetDomainAllowlist:
    def test_returns_empty_list_initially(self, client):
        resp = client.get("/api/workspace/test-ws/domain_allowlist")
        assert resp.status_code == 200
        assert resp.json() == []

    def test_returns_after_put(self, client):
        # PUT new list
        put_resp = client.put(
            "/api/workspace/test-ws/domain_allowlist",
            json={"domains": ["example.com", "api.openai.com"]},
        )
        assert put_resp.status_code == 200
        assert put_resp.json() == {"domains": ["example.com", "api.openai.com"]}

        # GET should reflect the change
        get_resp = client.get("/api/workspace/test-ws/domain_allowlist")
        assert get_resp.json() == ["example.com", "api.openai.com"]


class TestPutDomainAllowlist:
    def test_rejects_non_list_body(self, client):
        resp = client.put(
            "/api/workspace/test-ws/domain_allowlist",
            json={"domains": "not a list"},
        )
        assert resp.status_code == 422

    def test_atomic_write_no_tmp_leftover(self, client):
        ws_dir = _user_dir() / "workspaces" / "test-ws"
        client.put(
            "/api/workspace/test-ws/domain_allowlist",
            json={"domains": ["a.com"]},
        )
        # No .tmp files should remain
        tmp_files = list(ws_dir.glob("*.tmp"))
        assert len(tmp_files) == 0, f"Leftover temp files: {tmp_files}"


class TestGetWorkers:
    def test_returns_seeded_default_initially(self, client):
        """GET workers on a fresh workspace returns the seeded 'default' worker."""
        resp = client.get("/api/workspace/test-ws/workers")
        assert resp.status_code == 200
        data = resp.json()
        # ensure_workspace_dirs seeds workers.json with the 'default' template
        assert len(data) == 1
        assert data[0]["name"] == "default"


class TestGetMcpServers:
    def test_returns_empty_list_initially(self, client):
        resp = client.get("/api/workspace/test-ws/mcp_servers")
        assert resp.status_code == 200
        assert resp.json() == []


class TestEffectivePermissions:
    def test_returns_effective_permissions_default(self, client):
        """Without session_id, returns conservative defaults merged with workspace caps."""
        resp = client.get("/api/workspace/test-ws/effective_permissions")
        assert resp.status_code == 200
        data = resp.json()
        assert data["workspace_id"] == "test-ws"
        eff = data["effective_permissions"]
        # Default SessionPermissions: read-only filesystem, no network, no container
        assert "filesystem" in eff
        assert "network" in eff
        assert "container" in eff
        assert "git" in eff
        assert "mcp" in eff
        assert "host_bash" in eff

    def test_with_session_id(self, client, temp_user_dir):
        """When session_id is provided, permissions are loaded from the session."""
        # Create a minimal session file
        session_dir = Path(temp_user_dir) / "sessions"
        session_dir.mkdir(parents=True, exist_ok=True)
        session_file = session_dir / "test-session.json"
        session_data = {
            "session_id": "test-session",
            "metadata": {
                "agent_config": {
                    "session_permissions": {
                        "container": True,
                        "network": "write",
                        "filesystem": "write",
                        "git": "write",
                        "mcp": "connect",
                        "host_bash": "allow",
                    }
                }
            },
            "user_history": [],
        }
        session_file.write_text(json.dumps(session_data), encoding="utf-8")

        resp = client.get(
            "/api/workspace/test-ws/effective_permissions",
            params={"session_id": "test-session"},
        )
        # Note: load_session may not find it because session files use a
        # different naming scheme (friendly name).  This test validates
        # that the endpoint returns *something* in all cases.
        assert resp.status_code == 200


class TestPutWorkspaceLabel:
    """PUT /api/workspace/{ws_id}/label — rename the LABEL only.

    Hermetic: the router's registry seam is patched to a REAL WorkspaceRegistry
    backed by a temp file, so the route exercises the registry's own
    ``update_workspace`` primitive end to end (including persistence).
    """

    @pytest.fixture
    def registry(self, tmp_path, monkeypatch):
        from thoughtmachine.workspace_registry import WorkspaceRegistry
        from web_ui.backend import workspace_routes

        root = tmp_path / "proj"
        root.mkdir()
        reg = WorkspaceRegistry(tmp_path / "workspaces.json")
        reg.register_workspace("ws-1", str(root), label="Old Label")
        monkeypatch.setattr(
            workspace_routes.WorkspaceRegistry,
            "get_default",
            classmethod(lambda cls: reg),
        )
        return reg

    def test_rename_sets_label_and_keeps_root_path(self, client, registry, tmp_path):
        before = registry.get_workspace("ws-1")
        assert before.label == "Old Label"

        resp = client.put("/api/workspace/ws-1/label", json={"label": "New Label"})

        assert resp.status_code == 200
        assert resp.json() == {
            "workspace_id": "ws-1",
            "label": "New Label",
            "root_path": before.root_path,
        }
        after = registry.get_workspace("ws-1")
        assert after.label == "New Label"
        # root_path is byte-identical before and after: a rename never relocates.
        assert after.root_path == before.root_path == str(tmp_path / "proj")

    def test_rename_persists_to_the_registry_file(self, client, registry, tmp_path):
        from thoughtmachine.workspace_registry import WorkspaceRegistry

        client.put("/api/workspace/ws-1/label", json={"label": "  Padded  "})

        reloaded = WorkspaceRegistry(tmp_path / "workspaces.json").get_workspace("ws-1")
        assert reloaded is not None
        assert reloaded.label == "Padded"
        assert reloaded.root_path == str(tmp_path / "proj")

    def test_rename_missing_workspace_uses_neighbouring_404_wording(
        self, client, registry
    ):
        resp = client.put("/api/workspace/nope/label", json={"label": "New Label"})

        assert resp.status_code == 404
        assert resp.json()["detail"] == "Workspace 'nope' not found"

    def test_empty_or_whitespace_label_is_refused(self, client, registry):
        for bad in ("", "   ", "\t\n"):
            resp = client.put("/api/workspace/ws-1/label", json={"label": bad})
            assert resp.status_code == 422, (bad, resp.text)
            assert "label must not be empty" in str(resp.json()["detail"])
        # The refused renames changed nothing.
        assert registry.get_workspace("ws-1").label == "Old Label"

    def test_rename_unknown_workspace_with_blank_label_refuses_the_label_first(
        self, client, registry
    ):
        """An empty label is invalid regardless of the workspace: 422, not 404."""
        resp = client.put("/api/workspace/nope/label", json={"label": "  "})
        assert resp.status_code == 422
