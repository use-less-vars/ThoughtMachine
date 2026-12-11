"""NS-3: the one real loss path for a buffered worker event is overflow.

The bridge keeps a reconnect ring buffer of worker events
(``WebAgentBridge._worker_event_buffer``, ``max=100``) so events published while
no WebSocket callback is registered survive an F5 reload and are replayed by
``_flush_worker_event_buffer``.

Exactly one path can lose an event: **overflow**.  ``_buffer_worker_event`` pops
the oldest entry on every push past the bound, so a burst eats history; it bumps
``WebAgentBridge._worker_event_buffer_dropped`` by the number lost and emits one
``WARNING`` naming that number.  A ``WARNING`` and not ``DEBUG``:
``agent.logging.log`` shows ``WARNING`` and above on the console by default, so a
``DEBUG`` line is invisible when someone is trying to find out why a turn's rows
went missing.

The other path only used to look like a loss.  ``_flush_worker_event_buffer``
resolves the callbacks *before* it drains the queue: when no callback matches the
replay key (or none are registered at all) it returns with the buffer intact, so
the events are not lost at all -- they are replayed to the next connection that
does resolve one.  Nothing is counted and nothing is logged on that path, and the
buffer is bounded, so a permanently unresolvable key cannot grow it without limit.

The log call is captured by replacing the module attribute ``bridge.log`` (the
same technique ``tests/test_config_architecture.py`` uses) rather than with
``caplog``: ``agent.logging.log`` is the facility actually used by the module.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

import web_ui.backend.bridge as bridge_module
from web_ui.backend.bridge import WebAgentBridge


def _make_bridge(monkeypatch):
    """Return ``(bridge, records, received)`` with the log call captured.

    No agent thread is started and no session is bound; ``event_callback`` is
    registered the way a live WebSocket connection registers one.
    """
    records = []
    monkeypatch.setattr(
        bridge_module, 'log',
        lambda level, category, message: records.append((level, category, message)),
    )
    received = []
    bridge = WebAgentBridge(event_callback=lambda ev: received.append(ev))
    # Constructor chatter is not what these tests measure.
    records.clear()
    return bridge, records, received


# ── the one real loss path ────────────────────────────────────────────────────

def _overflow_drop(bridge):
    """Bound of 2, three pushes: the oldest event is the one that is lost."""
    bridge._worker_event_buffer_max = 2
    for seq in (0, 1, 2):
        bridge._buffer_worker_event({'seq': seq})
    return 1, [{'seq': 1}, {'seq': 2}]


# Overflow is the only path that still loses an event; an unresolvable flush
# preserves the queue instead, so it no longer belongs in this table.
DROP_PATHS = [
    pytest.param(_overflow_drop, id="overflow"),
]


@pytest.mark.parametrize("drop", DROP_PATHS)
def test_a_dropped_worker_event_is_counted_and_logged_once(monkeypatch, drop):
    """Overflow: the events are gone, counted, and announced at WARNING."""
    bridge, records, received = _make_bridge(monkeypatch)

    dropped, surviving = drop(bridge)

    assert bridge._worker_event_buffer == surviving, (
        f"buffer after the drop is {bridge._worker_event_buffer!r}, "
        f"expected {surviving!r}"
    )
    assert bridge._worker_event_buffer_dropped == dropped, (
        f"dropped counter is {bridge._worker_event_buffer_dropped}, expected {dropped}"
    )
    assert received == [], f"a dropped event was still forwarded: {received!r}"

    warnings = [r for r in records if r[0] == 'WARNING']
    assert len(warnings) == 1, (
        f"expected exactly one WARNING for {dropped} dropped event(s), "
        f"got {records!r}"
    )
    level, category, message = warnings[0]
    assert category == 'server.bridge', f"unexpected log category: {category!r}"
    assert f'dropped {dropped}' in message, (
        f"the WARNING does not name the {dropped} dropped event(s): {message!r}"
    )


# ── the path that only looks like a loss ─────────────────────────────────────

def test_an_unresolvable_flush_preserves_the_buffer(monkeypatch):
    """No callback for the replay key: nothing is dropped, counted, or logged."""
    bridge, records, received = _make_bridge(monkeypatch)
    for seq in (0, 1):
        bridge._buffer_worker_event({'seq': seq})
    # No callback registered for key 1 (the constructor's own entry is gone).
    bridge._forwarder._callbacks.clear()

    bridge._flush_worker_event_buffer(key=1)

    assert bridge._worker_event_buffer == [{'seq': 0}, {'seq': 1}], (
        f"an unresolvable flush drained the buffer: {bridge._worker_event_buffer!r}"
    )
    assert bridge._worker_event_buffer_dropped == 0, (
        f"a preserved event was counted as dropped: "
        f"{bridge._worker_event_buffer_dropped}"
    )
    assert records == [], f"an unresolvable flush logged something: {records!r}"
    assert received == [], f"an unresolvable flush replayed something: {received!r}"


def test_preserved_events_are_replayed_by_the_next_resolvable_flush(monkeypatch):
    """The preserved events reach the next connection that does resolve one."""
    bridge, records, _ = _make_bridge(monkeypatch)
    for seq in (0, 1):
        bridge._buffer_worker_event({'seq': seq})
    bridge._forwarder._callbacks.clear()

    bridge._flush_worker_event_buffer(key=1)
    assert len(bridge._worker_event_buffer) == 2, bridge._worker_event_buffer

    replayed = []
    bridge._forwarder._callbacks[7] = replayed.append
    bridge._flush_worker_event_buffer(key=7)

    assert replayed == [{'seq': 0}, {'seq': 1}], replayed
    assert bridge._worker_event_buffer == []
    assert bridge._worker_event_buffer_dropped == 0, (
        f"the replay counted a drop: {bridge._worker_event_buffer_dropped}"
    )
    assert records == [], f"a successful replay logged something: {records!r}"


def test_a_second_flush_does_not_replay_the_same_events_again(monkeypatch):
    """A drained queue stays drained: a second flush replays nothing."""
    bridge, records, _ = _make_bridge(monkeypatch)
    replayed = []
    bridge._forwarder._callbacks[7] = replayed.append
    for seq in (0, 1):
        bridge._buffer_worker_event({'seq': seq})

    bridge._flush_worker_event_buffer(key=7)
    bridge._flush_worker_event_buffer(key=7)

    assert replayed == [{'seq': 0}, {'seq': 1}], (
        f"the second flush replayed events again: {replayed!r}"
    )
    assert bridge._worker_event_buffer == []
    assert records == [], f"a double flush logged something: {records!r}"
