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

import traceback
from typing import Any, Callable, Dict, Optional

from agent.logging import log


# Tab registry, held by ``web_ui.tab_registry`` -- a module that is NOT under
# any purge prefix in ``tests/integration/harness.py``.  It is imported (not
# re-exported as a class attribute) precisely so that reloading THIS module
# cannot mint a second, empty set: the identity below is the single set every
# live tab registers into and every publisher walks.
from web_ui.tab_registry import ACTIVE_TAB_BRIDGES as _active_tab_bridges


class EventForwarder:
    """
    Manages event callbacks and provides broadcast helpers.

    * ``_callbacks`` — ``Dict[int, Callable]`` keyed by WebSocket id.
    * ``_callback_sessions`` — ``Dict[int, str]``: the session a callback
      was explicitly registered FOR (absent -> the owner's current one).
    * ``register_websocket(key, callback, session_id=None)`` — register a
      callback by ws id, optionally bound to a session.
    * ``unregister_websocket(key)`` — remove a callback by ws id.
    * ``send_personal(ws_key, event_type, data)`` — send to one callback.
    * ``broadcast(session_id, event_type, data)`` — send to the callbacks
      that belong to *session_id* (falsy -> every callback).
    * ``broadcast_rename`` / ``broadcast_logging_config`` — static cross-tab broadcasts.
    """

    def __init__(
        self,
        owner: Any,
        event_callback: Callable[[Dict[str, Any]], None] | None = None,
    ) -> None:
        self._owner = owner
        self._callbacks: Dict[int, Callable] = {}
        #: Explicit per-callback session binding. A callback missing from this
        #: map is scoped by its owner bridge's CURRENT ``_session_id`` instead
        #: (see ``_callback_session``) -- a tab that registers before the
        #: bridge has loaded its session must still receive that session's
        #: frames once it does.
        self._callback_sessions: Dict[int, str] = {}
        #: Frames REFUSED because a publisher named a session and the
        #: subscriber's own session could not be discovered (see
        #: ``_delivers_to``). Exposed so the deny-by-default rule is
        #: observable -- in tests, and in a debugging session.
        self._undelivered_scoped_frames = 0
        #: Callback keys already logged for such a refusal: the log fires ONCE
        #: per key, so a per-frame publish loop cannot flood the log.
        self._undelivered_logged_keys: set = set()
        if event_callback is not None:
            self._callbacks[id(event_callback)] = event_callback

    # ── Callback management ──────────────────────────────────────────────────

    def register_websocket(
        self,
        key: int | None,
        callback: Callable[[Dict[str, Any]], None],
        session_id: str | None = None,
    ) -> None:
        """Register an event callback by WebSocket id.  If *key* is None, replaces all callbacks.

        ``session_id`` binds the callback to a session for ``broadcast``
        scoping. It is OPTIONAL on purpose: the production registration path
        (``WebAgentBridge.set_event_callback``) runs before the bridge knows
        its session id, so leaving it unset defers the binding to the owner's
        live ``_session_id`` rather than freezing a value that is still None.
        """
        if key is None:
            self._callbacks.clear()
            self._callback_sessions.clear()
            self._callbacks[id(callback)] = callback
            if session_id:
                self._callback_sessions[id(callback)] = session_id
        else:
            self._callbacks[key] = callback
            if session_id:
                self._callback_sessions[key] = session_id
            else:
                self._callback_sessions.pop(key, None)

    def unregister_websocket(self, key: int) -> None:
        """Remove a previously registered callback by its WebSocket id."""
        self._callbacks.pop(key, None)
        self._callback_sessions.pop(key, None)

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
        session_id: str,
        event_type: str,
        data: Dict[str, Any],
    ) -> None:
        """Broadcast an event to every registered callback OF ``session_id``.

        ``session_id`` used to be accepted and discarded, so every frame
        published FOR one session was rendered by every tab: a tab showing
        session B saw session A's ``permissions_changed`` /
        ``session_renamed`` / conversation frames, and the frontend's own
        session guards then had to discard them after the fact. The scope is
        applied here, before the frame leaves the backend.

        A falsy ``session_id`` (``""`` / ``None``) still means PROCESS-WIDE --
        the static publishers (``broadcast_logging_config``,
        ``broadcast_providers_list``) and ``close_session``'s
        ``session_cleared``/``state_changed`` publish with it and must reach
        every socket.
        """
        for key, cb in list(self._callbacks.items()):
            if cb is None:
                continue
            if not self._delivers_to(key, session_id):
                continue
            try:
                cb({"type": event_type, **data})
            except Exception:
                traceback.print_exc()

    def _callback_session(self, key: int) -> Optional[str]:
        """The session callback *key* belongs to: explicit binding, else the owner's."""
        explicit = self._callback_sessions.get(key)
        if explicit:
            return explicit
        return getattr(self._owner, "_session_id", None)

    def _delivers_to(self, key: int, session_id) -> bool:
        """True when a frame published for *session_id* may reach callback *key*.

        FAIL CLOSED. An unscoped frame (falsy ``session_id`` -- ``""`` / ``None``)
        is process-wide and reaches every callback. A frame that NAMES a
        session reaches a callback only when that callback's own session is
        discoverable AND equal to it: a callback whose session cannot be
        discovered (no explicit binding, and an owner whose ``_session_id`` is
        unset) is DENIED.

        Delivering on unknown is precisely how one session's frame reaches
        another session's socket, which is the leak this scope exists to
        close; refusing merely starves that socket, and a control that cannot
        establish the scope must refuse rather than degrade to a broadcast.
        The refusal is kept OBSERVABLE rather than silent --
        ``_undelivered_scoped_frames`` counts it and each callback key is
        logged at DEBUG once -- so a starving tab is diagnosable instead of
        looking like a quiet socket.
        """
        if not session_id:
            return True
        owner_session = self._callback_session(key)
        if owner_session and owner_session == session_id:
            return True
        if not owner_session:
            self._undelivered_scoped_frames += 1
            if key not in self._undelivered_logged_keys:
                self._undelivered_logged_keys.add(key)
                log(
                    "DEBUG",
                    "event_forwarder",
                    f"denied a scoped frame to callback key={key}: the "
                    f"subscriber names no session and cannot be discovered "
                    f"(frame published for session={session_id!r}). "
                    "Denied by default -- an undiscoverable scope is never "
                    "broadcast to. Bind the session at registration or set "
                    "the owner's _session_id.",
                )
        return False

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

        The registry is the process-wide singleton owned by
        ``web_ui.tab_registry``, imported at module scope above -- the same
        object ``broadcast_permissions_changed`` walks, and for the same
        reason: a reload of THIS module cannot orphan it, and resolving
        through ``sys.modules`` would silently stop seeing in-process
        registered or patched state.  A dead socket is logged as a WARNING and
        swallowed -- an announcement must never fail a write that already
        reached the disk.
        """
        registry = _active_tab_bridges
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

        ``host_bash_state`` rides along as a TOP-LEVEL sibling of
        ``permissions`` (never inside it): the badge state the UI renders for
        the host shell -- ``live`` / ``armed`` / ``off`` -- decided by the gate
        (``security.security_gate.host_bash_state``) so no client re-derives it
        from ``permissions["host_bash"]``, which reads ``banned`` both when the
        grant never allowed the host shell and when the workspace switch vetoed
        it.
        """
        # Lazy gate import (precedent: session_routes._ceiling_provenance):
        # event_forwarder stays free of a module-scope security import.
        from security.security_gate import host_bash_state
        # The registry is a process-wide singleton owned by
        # ``web_ui.tab_registry``, so a reload of THIS module cannot orphan it:
        # tabs registered through an older module object are still reachable
        # here, and a test that patched the set is still patched.  Resolving
        # through ``sys.modules`` would do the opposite -- it would silently
        # stop seeing in-process patched/registered state.
        registry = _active_tab_bridges
        for b in list(registry):
            try:
                # Published with the REAL session id (not ""): the frame is
                # for one session's permission overlay, and broadcast() now
                # refuses it to a tab loaded with a different session.
                b._forwarder.broadcast(
                    session_id,
                    "permissions_changed",
                    {
                        "session_id": session_id,
                        "permissions": effective,
                        "raw": raw,
                        "resolved_at": resolved_at,
                        "host_bash_state": host_bash_state(effective),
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
