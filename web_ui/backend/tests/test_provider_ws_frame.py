"""The ``get_providers`` WebSocket frame's provider-store payload.

``server.py`` answers ``{"command": "get_providers"}`` with a ``providers_list``
frame whose sibling keys carry what a single profile cannot say about itself:
``active_profile_id`` (which profile is the default) and ``invalid_profiles``
(the entries the store QUARANTINED as unusable on load).

``invalid_profiles`` has no other surface -- a quarantined entry is absent from
``providers`` by construction -- so a frame that dropped the key would leave a
tab silently showing an incomplete store. Both frames are pinned here:

  * the success frame carries the manager's OWN quarantined list (the wiring
    ``frame <- manager.invalid_profiles()``);
  * the ``except`` frame carries an EMPTY list -- the key is always present, and
    the degraded frame never invents quarantined entries.

The manager is replaced instead of seeded: what is under test is the wiring, not
the quarantine logic (that lives with ``ProviderManager``).
"""

from __future__ import annotations

import importlib

import pytest
from starlette.testclient import TestClient

import agent.config.provider_profile as provider_profile
from web_ui.backend.server import app

QUARANTINED = [{"id": "broken", "reason": "provider_type is missing"}]


class _PublicProfile:
    """Minimal stand-in for a stored profile's ``public_dict()`` view."""

    def __init__(self, ident):
        self._ident = ident

    def public_dict(self):
        return {"id": self._ident, "label": self._ident,
                "provider_type": "openai_compatible", "key_set": True}


class _GoodManager:
    """A manager with one usable profile and one quarantined entry."""

    active_profile_id = "good"

    def list_profiles(self):
        return [_PublicProfile("good")]

    def invalid_profiles(self):
        return [dict(entry) for entry in QUARANTINED]


class _ExplodingManager:
    """A manager whose store cannot be read at all."""

    def list_profiles(self):
        raise RuntimeError("providers.json is unreadable")

    def invalid_profiles(self):
        raise AssertionError("the degraded frame must not consult the manager")


def _providers_frame(ws, max_events=40):
    ws.send_json({"command": "get_providers"})
    for _ in range(max_events):
        evt = ws.receive_json()
        if evt.get("type") == "providers_list":
            return evt
    raise AssertionError("never received a providers_list frame")


@pytest.mark.trust_harness
def test_get_providers_frame_carries_the_managers_quarantined_profiles(monkeypatch):
    # Resolve the module AT CALL TIME rather than through the collection-time
    # binding above.  ``server.py`` imports ``ProviderManager`` inside its
    # handler, so a module purge between collection and execution leaves the
    # patch on a module object the server never consults -- the frame would
    # then carry the REAL manager's (empty) store and fail with ``[] != 'good'``.
    # Patching the live module is the only form that survives reimports.
    live_provider_profile = importlib.import_module("agent.config.provider_profile")
    monkeypatch.setattr(live_provider_profile, "ProviderManager", _GoodManager)

    # NOT ``with TestClient(app)``: that runs the lifespan, which is not what
    # this frame's contract depends on, and the lighter client is the pattern
    # the rest of this suite uses for handshake-level tests.
    client = TestClient(app)
    with client.websocket_connect("/ws") as ws:
        evt = _providers_frame(ws)

    assert [p["id"] for p in evt["providers"]] == ["good"]
    assert evt["active_profile_id"] == "good"
    assert "invalid_profiles" in evt, (
        f"providers_list must carry invalid_profiles (got keys: {sorted(evt)})"
    )
    assert evt["invalid_profiles"] == QUARANTINED, (
        "the success frame must carry the manager's quarantined entries "
        f"(got {evt['invalid_profiles']!r})"
    )


@pytest.mark.trust_harness
def test_get_providers_error_frame_carries_an_empty_quarantine_list(monkeypatch):
    monkeypatch.setattr(provider_profile, "ProviderManager", _ExplodingManager)

    # NOT ``with TestClient(app)``: that runs the lifespan, which is not what
    # this frame's contract depends on, and the lighter client is the pattern
    # the rest of this suite uses for handshake-level tests.
    client = TestClient(app)
    with client.websocket_connect("/ws") as ws:
        evt = _providers_frame(ws)

    assert evt["providers"] == []
    assert evt["active_profile_id"] is None
    assert "invalid_profiles" in evt, (
        f"the degraded frame must still carry invalid_profiles (got keys: {sorted(evt)})"
    )
    assert evt["invalid_profiles"] == [], (
        f"the degraded frame must carry an empty list (got {evt['invalid_profiles']!r})"
    )
