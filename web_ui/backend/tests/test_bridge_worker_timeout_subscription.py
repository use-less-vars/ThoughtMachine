"""A timed-out worker must reach the tab, and must not take its bus with it.

``job_registry._JOB_EVENT_TYPES`` already listens to ``WORKER_TIMEOUT``, so a
timed-out query went terminal in the backend job store -- but the bridge had no
global subscription for it, so the tab was never told: the row stayed on screen
looking in flight while every completion reader had already recorded the
ending.  ``WORKER_TIMEOUT`` is therefore the EIGHTH worker lifecycle event this
bridge subscribes to.

The teardown asymmetry is deliberate and is what test 3 pins down.  A timeout
ends the WAIT (the query's deadline), not the WORKER's work: tool_call /
tool_result frames can still arrive afterwards.  So ``_on_worker_timeout``
forwards exactly like completed/error but leaves the per-worker EventBus
subscribed; that unsubscribe stays on WORKER_COMPLETED / WORKER_ERROR.

Hermetic: no LLM, no Docker, no vault, no real socket, no threads of its own.
The bridge is built with ``object.__new__`` so the test sees the subscription
machinery (and nothing else) rather than a full live session.
"""

import threading

from agent.events import EventType, create_event
import web_ui.backend.bridge as bridge_module
from web_ui.backend.bridge import WebAgentBridge
from web_ui.backend.event_forwarder import EventForwarder


#: The eight worker lifecycle events the bridge subscribes to on the global
#: bus.  ``WORKER_TIMEOUT`` is the one this file exists for.
_WORKER_SUB_TYPES = {
    EventType.WORKER_SPAWNED,
    EventType.WORKER_STATUS,
    EventType.WORKER_COMPLETED,
    EventType.WORKER_ERROR,
    EventType.WORKER_TIMEOUT,
    EventType.WORKER_PARTIAL_RESULT,
    EventType.TOKEN_WARNING,
    EventType.WORKER_MESSAGE,
}


def _bare_bridge(session_id):
    """A bridge carrying only what the worker-event path touches.

    ``session_id`` falsy is the subscribe-time truth for a bridge that has not
    loaded a session yet -- and it is also what keeps
    ``_subscribe_to_worker_events`` from probing the workspace worker registry
    for already-running workers (that guard is gated on ``self._session_id``).
    """
    bridge = object.__new__(WebAgentBridge)
    bridge._session_id = session_id
    bridge._forwarder = EventForwarder(owner=bridge)
    bridge._worker_bus_subs = {}
    bridge._worker_event_buffer = []
    bridge._worker_event_buffer_max = 100
    bridge._worker_event_buffer_dropped = 0
    bridge._worker_event_buffer_lock = threading.Lock()
    return bridge


def _timeout_event(session_id):
    """A real WORKER_TIMEOUT event (``create_event`` requires name + reason)."""
    return create_event(
        EventType.WORKER_TIMEOUT,
        data={
            "worker_name": "w1",
            "instance_id": 1,
            "query_id": "job-1",
            "session_id": session_id,
            "reason": "query_timeout",
        },
        source="worker_thread",
        session_id=session_id,
    )


def test_worker_timeout_is_subscribed_and_the_set_is_eight(monkeypatch):
    """WHY: an unsubscribed terminal event is a job the tab never sees end."""
    recorded = []

    def _fake_subscribe(event_type, callback):
        recorded.append((event_type, callback))
        return (event_type, callback)

    monkeypatch.setattr(bridge_module, "_subscribe_global", _fake_subscribe)

    bridge = _bare_bridge("")
    bridge._subscribe_to_worker_events()

    types = [event_type for event_type, _ in recorded]
    assert len(types) == 8, f"expected eight worker subscriptions, got {len(types)}: {types}"
    assert set(types) == _WORKER_SUB_TYPES, (
        "the worker subscription set changed; missing="
        f"{_WORKER_SUB_TYPES - set(types)} unexpected={set(types) - _WORKER_SUB_TYPES}"
    )
    assert EventType.WORKER_TIMEOUT in types, "WORKER_TIMEOUT is not subscribed"
    assert bridge._worker_timeout_sub == (
        EventType.WORKER_TIMEOUT,
        bridge._on_worker_timeout,
    ), "the stored pair is not the detachable (type, callback) the teardown needs"


def test_teardown_detaches_the_timeout_subscription(monkeypatch):
    """WHY: a pair that teardown skips is a listener leaked per closed bridge."""
    detached = []

    monkeypatch.setattr(
        bridge_module,
        "_subscribe_global",
        lambda event_type, callback: (event_type, callback),
    )
    monkeypatch.setattr(
        bridge_module.global_event_bus,
        "unsubscribe",
        lambda event_type, callback: detached.append((event_type, callback)),
    )

    bridge = _bare_bridge("")
    bridge._subscribe_to_worker_events()
    bridge._unsubscribe_worker_events()

    assert (EventType.WORKER_TIMEOUT, bridge._on_worker_timeout) in detached, (
        "teardown never detached WORKER_TIMEOUT; detached=" + repr(detached)
    )
    assert bridge._worker_timeout_sub is None


def test_a_timeout_reaches_the_tab_and_keeps_the_worker_bus(monkeypatch):
    """WHY: the ending must be visible, and the worker's frames must keep flowing."""
    bridge = _bare_bridge("sess-1")
    frames = []
    bridge._forwarder.register_websocket(id(frames), frames.append, session_id="sess-1")

    # A live per-worker subscription the timeout must NOT disturb.
    live_key = WebAgentBridge._bus_key("w1", "sess-1")
    bridge._worker_bus_subs[live_key] = {"handlers": ["tool_call"], "bus": object()}
    torn_down = []
    monkeypatch.setattr(
        bridge,
        "_unsubscribe_worker_bus",
        lambda *args, **kwargs: torn_down.append((args, kwargs)),
    )

    bridge._on_worker_timeout(_timeout_event("sess-1"))

    assert [frame["type"] for frame in frames] == ["worker:worker_timeout"], (
        "the timeout did not reach the tab as one frame; frames=" + repr(frames)
    )
    assert frames[0]["data"]["worker_name"] == "w1"
    assert frames[0]["session_id"] == "sess-1"
    assert torn_down == [], (
        "a timeout ends the wait, not the work: the per-worker bus was torn down"
    )
    assert list(bridge._worker_bus_subs) == [live_key], (
        "the per-worker bus subscription was dropped on timeout; subs="
        + repr(bridge._worker_bus_subs)
    )
