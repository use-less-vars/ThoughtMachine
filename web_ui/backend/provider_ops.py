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
  it -- the GUI never receives the key, so it cannot send it back -- and an
  empty ``base_url`` preserves the stored URL through the same rule;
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
    "active_profile_id": <id or None>, "invalid_profiles": [{"id", "reason"}]}``:
    the list alone cannot say which profile is the default, and
    ``public_dict()`` carries no active flag, so the id travels beside it.
    Every entry is ``public_dict()`` -- the raw ``api_key`` never crosses this
    boundary.

    ``invalid_profiles`` names the profiles the store holds but that could not
    be loaded (the load is fail-soft, see ``ProviderManager._load``); it is an
    empty list when the whole store loaded, so a caller can tell "no providers"
    apart from "providers that were rejected".
    """
    manager = ProviderManager(file_path=_store_path(store_path))
    return {
        "providers": [p.public_dict() for p in manager.list_profiles()],
        "active_profile_id": manager.active_profile_id,
        "invalid_profiles": manager.invalid_profiles(),
    }


#: Fields the client may send blank meaning "keep what is stored".
_PRESERVED_WHEN_BLANK = ("api_key", "base_url")


def _preserve_stored_values(
    provider_data: Dict[str, Any],
    existing: Optional[ProviderProfile],
) -> None:
    """Keep the stored value of each ``_PRESERVED_WHEN_BLANK`` field if blank.

    ``api_key`` and ``base_url`` go through this ONE loop, so their
    preservation rules cannot drift apart.  The rule is "falsy incoming,
    truthy stored": the stored value is folded in only when
    ``provider_data.get(field)`` is falsy AND the store holds a truthy one.

    That treats an ABSENT field and a PRESENT-but-EMPTY (``""``/``None``) one
    identically -- both mean "unchanged" -- which is what the GUI needs: it
    never receives ``api_key`` and cannot echo it back, and its ``base_url``
    input is submitted empty when the operator did not touch it.  Consequence:
    neither field can be CLEARED through this path; send a non-empty value or
    delete the profile instead.  The profile's own defaults (``""``) still
    apply for a profile that is not stored yet.

    Mutates *provider_data* in place.
    """
    if existing is None:
        return
    for field in _PRESERVED_WHEN_BLANK:
        stored_value = getattr(existing, field, "")
        if not provider_data.get(field) and stored_value:
            provider_data[field] = stored_value


def save_provider(
    provider_data: Dict[str, Any],
    store_path: Optional[Path] = None,
) -> ProviderSaveResult:
    """Create or update *provider_data* and announce the new list.

    ``provider_data`` needs an ``id``; a blank ``api_key`` keeps the key
    already stored under that id, and a blank ``base_url`` keeps the stored
    URL (see :func:`_preserve_stored_values`).  Returns the STORED profile
    (re-read from disk), the new public list, and whether the profile was
    created.
    """
    if not isinstance(provider_data, dict) or not provider_data.get("id"):
        raise ProviderOpError("Provider must have an id")
    provider_data = dict(provider_data)

    store_path = _store_path(store_path)
    manager = ProviderManager(file_path=store_path)
    existing = manager.get_profile(provider_data["id"])
    # Preserve stored api_key/base_url when the incoming value is blank: the
    # client never holds the key (it is write-only) and submits an untouched
    # base_url empty, so an absent-or-empty field means "unchanged" for both.
    _preserve_stored_values(provider_data, existing)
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
