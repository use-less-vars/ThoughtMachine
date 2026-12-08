"""
EventForwarder — Pure callback registry and message routing for WebAgentBridge.

Maintains a multi-key callback registry so that multiple WebSocket connections
can receive the same event stream.  < 100 lines of pure message routing —
no event mapping logic.

Architecture
────────────
    bridge._map_and_emit()  ──(type, data)──▶  forwarder.broadcast(type, data)
                                                    │
                                          callback₁  callback₂  callback₃ …
                                                    │
                                              WebSocket.send()
"""

from __future__ import annotations

import importlib
import traceback
from typing import Any, Callable, Dict, Optional

from agent.logging import log


# Global registry of active tab bridges — used by broadcast_rename and
# broadcast_logging_config to reach across all open tabs holding the same session.
_active_tab_bridges: set = set()


class EventForwarder:
    """
    Manages event callbacks and provides broadcast helpers.

    * ``_callbacks`` — ``Dict[int, Callable]`` keyed by WebSocket id.
    * ``register_websocket(key, callback)`` — register a callback by ws id.
    * ``unregister_websocket(key)`` — remove a callback by ws id.
    * ``send_personal(ws_key, event_type, data)`` — send to one callback.
    * ``broadcast(session_id, event_type, data)`` — send to all callbacks.
    * ``broadcast_rename`` / ``broadcast_logging_config`` — static cross-tab broadcasts.
    """

    def __init__(
        self,
        owner: Any,
        event_callback: Callable[[Dict[str, Any]], None] | None = None,
    ) -> None:
        self._owner = owner
        self._callbacks: Dict[int, Callable] = {}
        if event_callback is not None:
            self._callbacks[id(event_callback)] = event_callback

    # ── Callback management ──────────────────────────────────────────────────

    def register_websocket(
        self,
        key: int | None,
        callback: Callable[[Dict[str, Any]], None],
    ) -> None:
        """Register an event callback by WebSocket id.  If *key* is None, replaces all callbacks."""
        if key is None:
            self._callbacks.clear()
            self._callbacks[id(callback)] = callback
        else:
            self._callbacks[key] = callback

    def unregister_websocket(self, key: int) -> None:
        """Remove a previously registered callback by its WebSocket id."""
        self._callbacks.pop(key, None)

    # ── Event emission ───────────────────────────────────────────────────────

    def send_personal(
        self,
        ws_key: int,
        event_type: str,
        data: Dict[str, Any],
    ) -> None:
        """Send an event to a single registered callback by WebSocket key."""
        cb = self._callbacks.get(ws_key)
        if cb is not None:
            try:
                cb({"type": event_type, **data})
            except Exception:
                traceback.print_exc()

    def broadcast(
        self,
        _session_id: str,
        event_type: str,
        data: Dict[str, Any],
    ) -> None:
        """Broadcast an event to every registered callback."""
        for cb in list(self._callbacks.values()):
            if cb is not None:
                try:
                    cb({"type": event_type, **data})
                except Exception:
                    traceback.print_exc()

    # ── Cross‑tab broadcasts (static) ────────────────────────────────────────

    @staticmethod
    def broadcast_rename(session_id: str, new_name: str) -> None:
        """Update in-memory session name on every bridge that has this session loaded."""
        for b in list(_active_tab_bridges):
            try:
                if b._loaded_session and b._loaded_session.session_id == session_id:
                    b._loaded_session.metadata["name"] = new_name
                if b._session and b._session.session_id == session_id:
                    b._session.metadata["name"] = new_name
            except Exception:
                pass

    @staticmethod
    def broadcast_logging_config(config: Dict[str, Any]) -> None:
        """Emit a logging_config_changed event to every active tab bridge."""
        for b in list(_active_tab_bridges):
            try:
                b._forwarder.broadcast("", "logging_config_changed", {"config": config})
            except Exception:
                pass

    @staticmethod
    def broadcast_providers_list(
        providers: list, active_profile_id: Optional[str] = None
    ) -> None:
        """Emit a providers_list event to every active tab bridge.

        A provider write (REST POST/DELETE, or the WS ``save_provider`` /
        ``delete_provider`` commands) changes the store every open tab renders
        from, so each connected socket is told the new, secret-free list
        instead of waiting for its own next ``get_providers`` round-trip.

        ``active_profile_id`` rides along as a sibling of the list: the list
        entries are ``public_dict()`` and carry no active flag, so a tab
        cannot otherwise tell which profile is the default after a write it
        did not make itself (notably a delete of the then-active profile,
        where ``save()`` promotes another one).

        The registry is resolved AT CALL TIME through ``sys.modules`` for the
        same reason as ``broadcast_permissions_changed``: a module reload
        gives the live module a NEW ``_active_tab_bridges`` set, and walking
        this class's ``__globals__`` copy would publish to nobody.  A dead
        socket is logged as a WARNING and swallowed -- an announcement must
        never fail a write that already reached the disk.
        """
        registry = importlib.import_module(__name__)._active_tab_bridges
        for b in list(registry):
            try:
                b._forwarder.broadcast(
                    "",
                    "providers_list",
                    {"providers": providers, "active_profile_id": active_profile_id},
                )
            except Exception as exc:  # noqa: BLE001 - a dead socket must not fail the write
                log(
                    "WARNING",
                    "event_forwarder",
                    "providers_list publish failed for bridge "
                    f"{getattr(b, '_session_id', None) or type(b).__name__} "
                    f"(id={id(b)}): {exc}",
                )

    @staticmethod
    def broadcast_permissions_changed(
        session_id: str,
        effective: Dict[str, Any],
        raw: Dict[str, Any],
        resolved_at: str,
    ) -> None:
        """Emit a permissions_changed event carrying the recomputed effective set.

        Published on every write of a session's permission overlay, so a tab
        whose pill is on screen learns about a change made from anywhere else
        instead of waiting for its next poll. The frame carries exactly what the
        PUT returned -- ``permissions`` is the *effective* set the backend will
        enforce, not the raw overlay -- so the pill cannot render a permission
        the ceiling already revoked. Silence with no bridges.
        """
        # Resolve the registry AT CALL TIME through ``sys.modules``.
        #
        # A module reload gives the live module a NEW ``_active_tab_bridges``
        # set, while this class keeps ``__globals__`` pointing at the dict of
        # the module it was DEFINED in.  ``tests/integration/harness.py``
        # (``SysModulesSnapshot`` / ``_purge_modules``) drops every
        # ``web_ui.backend*`` module and lets the next import rebuild it, and
        # ``from web_ui.backend.event_forwarder import _active_tab_bridges``
        # then resolves the NEW set that holds the tab -- so iterating the
        # module-level name here would walk the OLD, empty set and publish the
        # write to nobody: a 200 with no frame, which is precisely the silent
        # staleness this broadcast exists to prevent.
        registry = importlib.import_module(__name__)._active_tab_bridges
        for b in list(registry):
            try:
                b._forwarder.broadcast(
                    "",
                    "permissions_changed",
                    {
                        "session_id": session_id,
                        "permissions": effective,
                        "raw": raw,
                        "resolved_at": resolved_at,
                    },
                )
            except Exception as exc:  # noqa: BLE001 - a dead socket must not fail the write
                # ...but it must not be silent either: a publish that fails
                # invisibly is a control that cannot do its job.  Logged as a
                # WARNING and swallowed, exactly like the live-agent notice
                # path in ``session_routes._notify_permissions_changed``.
                log(
                    "WARNING",
                    "event_forwarder",
                    "permissions_changed publish failed for bridge "
                    f"{getattr(b, '_session_id', None) or type(b).__name__} "
                    f"(id={id(b)}, session={session_id}): {exc}",
                )
