"""
Tests for workspace purpose presets and workspace registration with a purpose.
"""

from __future__ import annotations

import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

import pytest

from agent.config.resource_catalog import validate_workspace_permissions
from agent.config.workspace_purpose import (
    WORKSPACE_PURPOSES,
    apply_purpose_preset,
    preset_default_permissions,
)


def test_purpose_presets_apply_default_permissions():
    """Presets resolve from the BINARY ceiling base with per-purpose overrides.

    The ceiling is BINARY (§4): ``True`` permits the grain, ``False`` denies
    it.  The legacy level spellings the presets used to carry ("git": "ask" /
    "read", "network": "ask", "filesystem": "write") would now be read as
    inexpressible BOUNDS and would silently DENY the grain, so every emitted
    value is a real bool.
    """
    assert WORKSPACE_PURPOSES == ["coding", "research", "general"]

    coding = preset_default_permissions("coding")
    assert coding["git"] is True
    assert coding["filesystem"] is True
    assert coding["network"] is True
    assert coding["host_bash"] is False
    assert coding["container"] is False

    research = preset_default_permissions("research")
    assert research["git"] is True
    assert research["filesystem"] is True
    assert research["network"] is True
    assert research["container"] is False

    general = preset_default_permissions("general")
    assert general["git"] is True
    assert general["filesystem"] is True
    assert general["network"] is False

    # Custom overrides win over preset defaults.
    merged = apply_purpose_preset("coding", custom_permissions={"git": False})
    assert merged["git"] is False


@pytest.mark.parametrize("purpose", ["coding", "research", "general"])
def test_purpose_presets_emit_ceilings_the_binary_validator_accepts(purpose):
    """Every preset emits a ceiling the workspace-creation path can persist:
    ``validate_workspace_permissions`` accepts it verbatim (no errors, no
    coercion), so no legacy level spelling can reach a stored ceiling."""
    emitted = apply_purpose_preset(purpose)
    assert all(isinstance(v, bool) for v in emitted.values()), emitted
    normalized, errors = validate_workspace_permissions(emitted)
    assert errors == []
    assert normalized == emitted


def test_workspace_registration_with_purpose(tmp_path, monkeypatch):
    """POST /api/workspace registers a workspace with the selected purpose."""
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
            "/api/workspace", json={"path": str(proj), "purpose": "coding"}
        )
        assert resp.status_code == 201
        data = resp.json()
        assert data["purpose"] == "coding"
        assert data["permissions"]["git"] is True
        assert data["permissions"]["host_bash"] is False
        assert data["risk"]["level"] in ("low", "medium", "high")

        ws_id = data["workspace_id"]
        summary = client.get(f"/api/workspace/{ws_id}")
        assert summary.status_code == 200
        assert summary.json()["purpose"] == "coding"

    saved = json.loads(
        (vault / "workspaces" / ws_id / "config.json").read_text(encoding="utf-8")
    )
    assert saved["purpose"] == "coding"
    assert saved["permissions"]["filesystem"] is True
    assert saved["permissions"]["git"] is True
