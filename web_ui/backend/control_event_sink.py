"""Transport half of the control-plane ledger: ledger record -> WebSocket frame.

Why this module exists
----------------------
``agent/control_ledger.py`` appends the JSONL line and then fans the record out
to its registered sinks, but it CANNOT emit a WebSocket frame: frames are
produced by ``web_ui/backend/event_forwarder.py``, and the agent layer must
never import the web layer.  So the transport half lives here, in
``web_ui`` (direction is web_ui -> agent, which is the allowed one):

    agent/control_ledger.record() -> append -> _fan_out -> THIS SINK
                                                              |
                                        forwarder.broadcast(session_id,
                                                            "control_event",
                                                            {"record": record})
                                                              |
                                                    {"type": "control_event",
                                                     "record": {...}}

ONE sink for the whole process
------------------------------
:func:`install` registers exactly one sink.  It is idempotent process-wide: the
second call returns ``False`` and registers NOTHING, because a second
registration would fan one record out to the same tabs twice -- a duplicate
frame is a defect, not a nicety (the same reasoning that makes an idempotent
install that installs twice wrong).  The registry is guarded by a lock and the
sink is never unregistered/re-registered per call.

WHICH BRIDGES
-------------
The sink reads the live tab registry ``_active_tab_bridges`` from
``web_ui.backend.event_forwarder`` -- the same set ``broadcast_rename`` /
``broadcast_logging_config`` / ``broadcast_permissions_changed`` walk -- and
resolves it AT CALL TIME through ``importlib`` so a module reload (see
``tests/integration/harness.py``) cannot leave this module holding a stale,
empty set.

Measured attribute names on a live ``WebAgentBridge`` (read from
``web_ui/backend/bridge.py``, not guessed):

* ``bridge._session_id``  -- the session the tab is bound to
  (``bridge.py:635`` initialises it; ``_bind_session_id`` is the only writer).
* ``bridge._forwarder``   -- the ``EventForwarder`` instance
  (``bridge.py:604``), whose ``broadcast(session_id, event_type, data)`` sends
  ``{"type": event_type, **data}`` to every registered callback.

DROP RULES
----------
A record with no ``session_id``, or whose ``session_id`` matches no live
bridge, is DROPPED silently: a ledger line is not an event for every tab.  A
bridge whose forwarder raises is logged and SKIPPED -- the remaining bridges
still get their frame (the ledger's own ``_fan_out`` isolation only guards the
whole sink, so the per-bridge loop is guarded here).

The sink never raises and never recurses (it does not call
``control_ledger.record``).
"""

from __future__ import annotations

import importlib
import threading
from typing import Any, Dict, List

import agent.control_ledger as control_ledger
from agent.logging import log

#: The frame type the frontend receives (``{"type": "control_event", ...}``).
#: The frontend router's ``default:`` branch ignores unknown types, so a tab
#: that does not know this type only warns (SessionTab.jsx) -- it does not
#: break the store.
EVENT_TYPE = "control_event"

#: Module that owns the live tab registry.  Resolved per call (see docstring).
FORWARDER_MODULE = "web_ui.backend.event_forwarder"

#: Process-wide install flag + the lock that makes "check then register" atomic.
_installed = False
_install_lock = threading.Lock()


def install() -> bool:
    """Register the control-event sink, exactly once per process.

    Returns:
        ``True`` when this call installed the sink, ``False`` when it was
        already installed (a no-op: no second sink, so no duplicate frame per
        record).
    """
    global _installed
    with _install_lock:
        if _installed:
            return False
        control_ledger.register_sink(_on_record)
        _installed = True
        return True


def _live_bridges() -> List[Any]:
    """The live tab bridges, read from the forwarder module at call time.

    Never raises: an unimportable/odd registry answers ``[]``, which drops the
    record rather than breaking the ledger's fan-out.
    """
    try:
        module = importlib.import_module(FORWARDER_MODULE)
    except Exception:  # noqa: BLE001 - a missing registry drops the frame only
        return []
    registry = getattr(module, "_active_tab_bridges", None)
    if not registry:
        return []
    try:
        return list(registry)
    except Exception:  # noqa: BLE001 - unlistable registry == no bridges
        return []


def _on_record(record: Dict[str, Any]) -> None:
    """Deliver ONE ledger *record* to the bridge(s) bound to its session.

    *record* is the ledger's live dict: treat it as read-only and never mutate
    it -- it is shared with every other registered sink.
    """
    try:
        if not isinstance(record, dict):
            return
        session_id = record.get("session_id")
        if not session_id:
            log(
                "DEBUG",
                "control_event_sink",
                f"dropping kind={record.get('kind')!r}: record carries no "
                f"session_id (a ledger line is not an event for every tab)",
            )
            return

        delivered = 0
        for bridge in _live_bridges():
            try:
                if getattr(bridge, "_session_id", None) != session_id:
                    continue
                forwarder = getattr(bridge, "_forwarder", None)
                if forwarder is None:
                    continue
                forwarder.broadcast(session_id, EVENT_TYPE, {"record": record})
                delivered += 1
            except Exception as exc:  # noqa: BLE001 - one bridge, not the others
                log(
                    "WARNING",
                    "control_event_sink",
                    f"control_event publish failed for bridge "
                    f"{getattr(bridge, '_session_id', None) or type(bridge).__name__} "
                    f"(id={id(bridge)}, session={session_id!r}): {exc}",
                )

        if not delivered:
            log(
                "DEBUG",
                "control_event_sink",
                f"dropping kind={record.get('kind')!r}: no live bridge owns "
                f"session {session_id!r}",
            )
    except Exception as exc:  # noqa: BLE001 - the sink must never raise
        log(
            "WARNING",
            "control_event_sink",
            f"control_event sink failed for kind={record.get('kind')!r}: "
            f"{type(exc).__name__}: {exc}",
        )


def _reset_for_tests() -> None:
    """Undo :func:`install` -- TESTS ONLY, production never uninstalls.

    Removes ONLY this module's callback, through the public
    ``control_ledger.unregister_sink`` -- the blanket "drop every sink" helper
    would take other tests' sinks with it -- and clears the install flag, so a
    test can re-install and count frames exactly.
    """
    global _installed
    with _install_lock:
        _installed = False
        control_ledger.unregister_sink(_on_record)
