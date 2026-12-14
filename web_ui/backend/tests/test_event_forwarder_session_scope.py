"""A frame published FOR one session must not reach another session's socket.

``EventForwarder.broadcast(session_id, ...)`` accepted the session id and threw
it away, so every frame a bridge published was rendered by every registered
tab: a tab showing session B received session A's ``permissions_changed`` /
``session_renamed`` / conversation frames and had to discard them after the
fact.  The scope now applies in the backend, before the frame is sent.

The falsy cases are contracts, not conveniences: the static publishers
(``broadcast_logging_config``, ``broadcast_providers_list``) and
``close_session``'s ``session_cleared``/``state_changed`` pass ``""``/``None``
and must still reach every socket.
"""

import pytest

from web_ui.backend.event_forwarder import EventForwarder
from web_ui.tab_registry import ACTIVE_TAB_BRIDGES as _active_tab_bridges


class _Tab:
    """One connected socket, plus the bridge it belongs to."""

    def __init__(self, session_id=None):
        self._session_id = session_id
        self.frames = []
        self._forwarder = EventForwarder(owner=self)

    def register(self):
        """Bring this tab live: the cross-tab publishers walk the registry."""
        self._forwarder.register_websocket(id(self), self.frames.append)
        _active_tab_bridges.add(self)

    def unregister(self):
        _active_tab_bridges.discard(self)
        self._forwarder.unregister_websocket(id(self))


def test_one_forwarder_never_leaks_a_session_a_frame_to_a_session_b_sink():
    """The shared-bridge shape: several sockets, one callback registry."""
    tab_a, tab_b = _Tab("sess-a"), _Tab("sess-b")
    forwarder = EventForwarder(owner=tab_a)
    forwarder.register_websocket(1, tab_a.frames.append, session_id="sess-a")
    forwarder.register_websocket(2, tab_b.frames.append, session_id="sess-b")

    forwarder.broadcast("sess-a", "permissions_changed", {"session_id": "sess-a"})

    assert [f["type"] for f in tab_a.frames] == ["permissions_changed"]
    assert tab_b.frames == [], "session B rendered session A's frame"


def test_an_unbound_callback_is_scoped_by_its_owning_bridge():
    """The production registration path runs before the bridge has a session.

    Freezing ``None`` there would starve the tab; the binding is therefore read
    from the owner's LIVE ``_session_id`` at publish time.
    """
    tab = _Tab(session_id=None)
    forwarder = EventForwarder(owner=tab)
    forwarder.register_websocket(1, tab.frames.append)  # no explicit binding

    forwarder.broadcast("sess-a", "session_loaded", {"session_id": "sess-a"})
    assert tab.frames == [], "an unbound tab received another session's frame"

    tab._session_id = "sess-a"
    forwarder.broadcast("sess-a", "session_loaded", {"session_id": "sess-a"})
    assert [f["type"] for f in tab.frames] == ["session_loaded"], (
        "the tab never received its own session's frame"
    )


def test_an_unbound_subscriber_denial_is_counted_rather_than_silent():
    """Deny-by-default must be OBSERVABLE: a refusal that cannot be seen is
    indistinguishable from a socket that simply went quiet."""
    tab = _Tab(session_id=None)
    forwarder = EventForwarder(owner=tab)
    forwarder.register_websocket(1, tab.frames.append)

    assert forwarder._undelivered_scoped_frames == 0
    forwarder.broadcast("sess-a", "session_loaded", {"session_id": "sess-a"})
    tab._session_id = "sess-a"
    forwarder.broadcast("sess-a", "session_loaded", {"session_id": "sess-a"})

    assert forwarder._undelivered_scoped_frames == 1, (
        "the refused frame for an unbound subscriber was not counted, so a "
        "starving tab would be silent"
    )


@pytest.mark.parametrize("scope", ["", None])
def test_a_process_wide_frame_still_reaches_every_tab(scope):
    tab_a, tab_b = _Tab("sess-a"), _Tab("sess-b")
    forwarder = EventForwarder(owner=tab_a)
    forwarder.register_websocket(1, tab_a.frames.append, session_id="sess-a")
    forwarder.register_websocket(2, tab_b.frames.append, session_id="sess-b")

    forwarder.broadcast(scope, "providers_list", {"providers": []})

    assert len(tab_a.frames) == 1
    assert len(tab_b.frames) == 1


def test_permissions_changed_only_reaches_tabs_loaded_with_that_session():
    """The publisher that walks every tab bridge: this is the reachable leak."""
    ours, theirs = _Tab("sess-ours"), _Tab("sess-theirs")
    ours.register(), theirs.register()
    try:
        EventForwarder.broadcast_permissions_changed(
            "sess-ours", {"tools": True}, {"tools": True}, "2026-01-01T00:00:00Z",
        )
    finally:
        ours.unregister(), theirs.unregister()

    assert [f["type"] for f in ours.frames] == ["permissions_changed"]
    assert theirs.frames == [], "another session's permission change was rendered"
