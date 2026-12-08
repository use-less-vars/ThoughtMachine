"""
provider_ops.py -- the one implementation of a provider-profile write.

Both surfaces that mutate the provider store -- the REST routes in
``provider_routes.py`` and the WebSocket commands in ``server.py`` -- used to
carry their own copy of the same four steps: load the store, keep a stored
``api_key`` when the incoming one is blank, validate into a
``ProviderProfile``, persist.  The copies had drifted (only the WS path
echoed the stored object, and neither path told the other open tabs), so
every provider write now goes through this module:

* persistence is ``ProviderManager.save()`` (atomic, owner-only 0600);
* an empty incoming ``api_key`` preserves the stored key instead of blanking
  it -- the GUI never receives the key, so it cannot send it back;
* the payload is validated by ``ProviderProfile`` (unknown fields rejected);
* every successful write publishes the new, secret-free list to every open
  tab via ``EventForwarder.broadcast_providers_list()``, so a tab that did
  not make the change still sees it.

Refusals raise :class:`ProviderOpError`, carrying the HTTP status the REST
layer should answer with; the WebSocket layer renders ``.message`` into a
``status_message`` frame.  Payloads are always
``ProviderProfile.public_dict()`` -- the raw ``api_key`` is write-only.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional

from pydantic import ValidationError

import agent.config.provider_profile as provider_profile
from agent.config.provider_profile import ProviderManager, ProviderProfile
from web_ui.backend.event_forwarder import EventForwarder


logger = logging.getLogger(__name__)


class ProviderOpError(Exception):
    """A refused provider operation, with the status the REST layer should use."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class ProviderSaveResult(NamedTuple):
    """Outcome of ``save_provider`` for a caller that must say which it was."""

    profile: ProviderProfile
    providers: List[Dict[str, Any]]
    created: bool
    active_profile_id: Optional[str]


def _store_path(store_path: Optional[Path] = None) -> Path:
    """Resolve the store location AT CALL TIME.

    ``provider_profile.PROVIDERS_FILE`` is read through the module (not bound
    at import) so that rebinding it -- how every provider test redirects the
    store -- still reaches this write path.
    """
    return store_path or provider_profile.PROVIDERS_FILE


def providers_payload(store_path: Optional[Path] = None) -> Dict[str, Any]:
    """Return the secret-free provider list AND the id of the active profile.

    The envelope is ``{"providers": [public_dict(), ...],
    "active_profile_id": <id or None>}``: the list alone cannot say which
    profile is the default, and ``public_dict()`` carries no active flag, so
    the id travels beside it.  Every entry is ``public_dict()`` -- the raw
    ``api_key`` never crosses this boundary.
    """
    manager = ProviderManager(file_path=_store_path(store_path))
    return {
        "providers": [p.public_dict() for p in manager.list_profiles()],
        "active_profile_id": manager.active_profile_id,
    }


def save_provider(
    provider_data: Dict[str, Any],
    store_path: Optional[Path] = None,
) -> ProviderSaveResult:
    """Create or update *provider_data* and announce the new list.

    ``provider_data`` needs an ``id``; a blank ``api_key`` keeps the key
    already stored under that id.  Returns the STORED profile (re-read from
    disk), the new public list, and whether the profile was created.
    """
    if not isinstance(provider_data, dict) or not provider_data.get("id"):
        raise ProviderOpError("Provider must have an id")
    provider_data = dict(provider_data)

    store_path = _store_path(store_path)
    manager = ProviderManager(file_path=store_path)
    existing = manager.get_profile(provider_data["id"])
    # Preserve the stored api_key when the incoming value is blank: the client
    # never holds the key (it is write-only), so a blank field means "unchanged".
    if not provider_data.get("api_key") and existing and existing.api_key:
        provider_data["api_key"] = existing.api_key
    try:
        profile = ProviderProfile(**provider_data)
    except ValidationError as exc:
        raise ProviderOpError(f"Invalid provider: {exc}")
    manager.add_profile(profile)
    if not manager.save():
        raise ProviderOpError("Failed to save provider", status_code=500)

    # Re-read: the stored profile is the truth (save() auto-activates too).
    # save() promotes the first profile when none is active, so the active id
    # must be read back from the store rather than assumed.
    stored = ProviderManager(file_path=store_path)
    providers = [p.public_dict() for p in stored.list_profiles()]
    active_profile_id = stored.active_profile_id
    EventForwarder.broadcast_providers_list(providers, active_profile_id)
    return ProviderSaveResult(
        profile=stored.get_profile(profile.id) or profile,
        providers=providers,
        created=existing is None,
        active_profile_id=active_profile_id,
    )


def delete_provider(
    provider_id: str,
    store_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Delete *provider_id* and announce the new list; 404 when it is unknown.

    Returns the same envelope as :func:`providers_payload`, so a client that
    deleted the active profile learns the promoted id instead of keeping a
    dangling default marker.
    """
    provider_id = (provider_id or "").strip()
    if not provider_id:
        raise ProviderOpError("Provider id is required")
    store_path = _store_path(store_path)
    manager = ProviderManager(file_path=store_path)
    if not manager.delete_profile(provider_id):
        raise ProviderOpError(f"Provider '{provider_id}' not found", status_code=404)
    if not manager.save():
        raise ProviderOpError("Failed to save provider", status_code=500)
    payload = providers_payload(store_path)
    EventForwarder.broadcast_providers_list(
        payload["providers"], payload["active_profile_id"]
    )
    return payload


def activate_provider(
    provider_id: str,
    store_path: Optional[Path] = None,
) -> Optional[ProviderProfile]:
    """Make *provider_id* the active profile; 404 when it is unknown."""
    provider_id = (provider_id or "").strip()
    if not provider_id:
        raise ProviderOpError("Provider id is required")
    store_path = _store_path(store_path)
    manager = ProviderManager(file_path=store_path)
    if manager.get_profile(provider_id) is None:
        raise ProviderOpError(f"Provider '{provider_id}' not found", status_code=404)
    try:
        profile = manager.set_active_profile(provider_id)
    except (ValueError, RuntimeError) as exc:
        # ValueError: the id vanished between the check and the write.
        # RuntimeError: the store could not be persisted.
        raise ProviderOpError(str(exc), status_code=500)
    return profile or manager.get_profile(provider_id)
