"""
provider_routes.py — REST CRUD for LLM provider profiles.

Mirrors the WebSocket command surface (``get_providers`` / ``save_provider`` /
``delete_provider`` in ``server.py``) as REST endpoints backed by the same
``ProviderManager`` (``agent/config/provider_profile.py``), which persists
profiles to ``~/.thoughtmachine/providers.json``.

Endpoints:
  GET    /api/providers                bare array of provider profiles
  POST   /api/providers                create/upsert a provider (``{"provider": {...}}``)
  POST   /api/providers/{id}/activate  select the active provider (404 when unknown);
                                       the echo carries ``active_profile_id``
  DELETE /api/providers/{provider_id}  delete a provider (404 when unknown)

Every write goes through ``web_ui.backend.provider_ops``, the same helper the
WebSocket commands use, so persistence, validation, ``api_key`` preservation
and the cross-tab ``providers_list`` announcement cannot drift between the two
surfaces.

Secret values (``api_key``) are write-only: they are accepted inbound on POST
and persisted server-side, but never echoed back.  Every response carries the
``ProviderProfile.public_dict()`` view instead, where the key is represented
only as ``key_set`` (bool) and ``key_hint`` (masked tail) — the same contract
the WebSocket surface uses.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from agent.config.provider_profile import (
    PROVIDERS_FILE,
    ProviderManager,
    ProviderProfile,
)
from web_ui.backend import provider_ops


router = APIRouter(prefix="/api")

#: Canonical provider store; overridable in tests via monkeypatch.
PROVIDERS_STORE: Path = PROVIDERS_FILE


def _json_error(message: str, status_code: int = 500):
    """JSON error response mirroring the existing API error style."""
    return JSONResponse({"error": message}, status_code=status_code)


def _provider_manager() -> ProviderManager:
    """Construct a ProviderManager bound to the canonical store file."""
    return ProviderManager(file_path=PROVIDERS_STORE)


def _safe_profile(profile: ProviderProfile) -> Dict[str, Any]:
    """Serialize one provider profile (same fields as the WS providers_list).

    Delegates to ``ProviderProfile.public_dict()`` so the raw ``api_key``
    can never leak through this boundary.
    """
    return profile.public_dict()


class ProviderPayload(BaseModel):
    """POST /api/providers request body (mirrors the WS ``save_provider`` shape)."""

    provider: Dict[str, Any]


@router.get("/providers")
def list_providers():
    """Return all provider profiles as a bare array (safe fields only)."""
    try:
        profiles = _provider_manager().list_profiles()
    except Exception as exc:  # pragma: no cover - defensive
        return _json_error(str(exc), status_code=500)
    return [_safe_profile(p) for p in profiles]


@router.post("/providers")
def upsert_provider(request: Request, payload: ProviderPayload):
    """Create or update a provider profile; 400 on invalid payloads.

    Mirrors the WS ``save_provider`` semantics, both routed through
    ``provider_ops.save_provider``: an ``id`` is required, an empty incoming
    ``api_key`` preserves the existing one (prevents accidental overwrite
    when the frontend field is blank), the profile is validated against
    ``ProviderProfile`` (unknown fields rejected), and every open tab is told
    the new list.
    """
    provider_data = payload.provider if isinstance(payload.provider, dict) else {}
    try:
        result = provider_ops.save_provider(provider_data, store_path=PROVIDERS_STORE)
    except provider_ops.ProviderOpError as exc:
        return _json_error(exc.message, status_code=exc.status_code)
    if result.created:
        return {"created": True, "provider": _safe_profile(result.profile)}
    return {"updated": True, "provider": _safe_profile(result.profile)}


@router.delete("/providers/{provider_id}")
def delete_provider(request: Request, provider_id: str):
    """Delete a provider profile; 404 when the id is unknown."""
    try:
        provider_ops.delete_provider(provider_id, store_path=PROVIDERS_STORE)
    except provider_ops.ProviderOpError as exc:
        return _json_error(exc.message, status_code=exc.status_code)
    return {"deleted": True}


@router.post("/providers/{provider_id}/activate")
def activate_provider(provider_id: str):
    """Make one provider profile the active one; 404 when the id is unknown.

    The active profile is what ``SessionManager`` falls back to when a session
    carries no provider of its own, so the choice is persisted through
    ``ProviderManager.set_active_profile()``.
    """
    try:
        profile = provider_ops.activate_provider(provider_id, store_path=PROVIDERS_STORE)
    except provider_ops.ProviderOpError as exc:
        return _json_error(exc.message, status_code=exc.status_code)
    return {
        "activated": True,
        "provider": _safe_profile(profile),
        "active_profile_id": profile.id,
    }
