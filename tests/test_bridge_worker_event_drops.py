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

Two things the defect fix pinned here add:

* the ring is filled ONLY while no callback is registered -- every handler now
  calls ``_buffer_worker_event`` *inside* its ``not self._forwarder._callbacks``
  drop gate, so a live connection's events are delivered directly instead of
  evicting the genuine reconnect-gap events (and logging overflow WARNINGs for
  events nobody lost);
* a drop inside a gap is reported to the client that finally reconnects:
  ``_flush_worker_event_buffer`` prepends a ``status_message`` notice naming the
  number of lost events and saying the replayed stream is incomplete, so the UI
  can tell the operator to reload instead of silently rendering a partial turn.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

from agent.events import EventType, create_event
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


# ── a live connection must not fill the ring ─────────────────────────────────────

def test_a_live_connection_never_fills_the_reconnect_ring(monkeypatch):
    """With a callback registered, worker events bypass the ring entirely.

    WHY: every handler used to buffer BEFORE its ``not _callbacks`` drop gate,
    so a busy turn pushed its own live events into the reconnect ring.  The
    ring then evicted the events that were actually published during an F5 gap
    and logged ``Worker event buffer overflow`` WARNINGs for events nobody had
    lost -- the operator-visible symptom was "the stream is dropping events" on
    a connection that was never disconnected.
    """
    bridge, records, received = _make_bridge(monkeypatch)
    session_id = 'sess-live'
    bridge._session_id = session_id

    total = bridge._worker_event_buffer_max * 2 + 50
    for seq in range(total):
        bridge._forward_worker_event(create_event(
            EventType.WORKER_STATUS,
            data={
                'worker_name': 'w1',
                'instance_id': 1,
                'status': 'running',
                'session_id': session_id,
                'seq': seq,
            },
            source='worker:w1',
            session_id=session_id,
        ))

    assert len(received) == total, (
        f"a live connection received {len(received)} of {total} forwarded events"
    )
    assert bridge._worker_event_buffer == [], (
        f"a live connection filled the reconnect ring: "
        f"{len(bridge._worker_event_buffer)} buffered event(s)"
    )
    assert bridge._worker_event_buffer_dropped == 0, (
        f"live events were counted as dropped: {bridge._worker_event_buffer_dropped}"
    )
    assert [r for r in records if 'overflow' in r[2].lower()] == [], (
        f"a live connection logged an overflow WARNING: {records!r}"
    )


# ── the state stream stays live while history is being dropped ───────────────────

def test_execution_state_change_still_reaches_the_client_after_an_overflow(monkeypatch):
    """A saturated ring must not delay or swallow ``state_changed``.

    The overflow defect was reported as "the UI stops updating", so this pins
    the frame that must keep flowing regardless of worker history: an
    ``execution_state_change`` is emitted by ``_map_and_emit`` straight through
    ``EventForwarder.broadcast`` and never enters the ring, so 250 buffered
    worker events (150 of them dropped) cannot cost the client its run state.
    """
    bridge, records, received = _make_bridge(monkeypatch)
    session_id = 'sess-pin'
    bridge._session_id = session_id

    for seq in range(250):
        bridge._buffer_worker_event({'seq': seq})
    assert bridge._worker_event_buffer_dropped == 150, (
        f"expected 150 dropped of 250 buffered, got "
        f"{bridge._worker_event_buffer_dropped}"
    )
    assert len(bridge._worker_event_buffer) == bridge._worker_event_buffer_max

    bridge._map_and_emit({'type': 'execution_state_change', 'new_state': 'thinking'})

    state_frames = [
        frame for frame in received
        if isinstance(frame, dict) and frame.get('type') == 'state_changed'
    ]
    assert len(state_frames) == 1, (
        f"the state stream was starved by the worker-event overflow: {received!r}"
    )
    assert state_frames[0].get('state'), f"state_changed carried no state: {state_frames[0]!r}"
    assert state_frames[0].get('is_running') is False, (
        f"unexpected is_running in {state_frames[0]!r}"
    )


# ── a drop inside the gap is reported to the reconnecting client ───────────────────

def test_dropped_events_are_reported_to_the_reconnecting_client(monkeypatch):
    """The reconnect replay opens with a notice that events were lost.

    A count in the backend log does not reach the operator looking at the UI:
    the replayed stream is a partial turn and renders as if it were complete.
    The flush therefore prepends an existing session-level ``status_message``
    (rendered as a client-only system notification) naming the number of lost
    events, ONCE -- a later flush must not repeat it.
    """
    bridge, _records, _ = _make_bridge(monkeypatch)
    bridge._session_id = 'sess-notice'
    dropped, surviving = _overflow_drop(bridge)

    replayed = []
    bridge._forwarder._callbacks[7] = replayed.append
    bridge._flush_worker_event_buffer(key=7)

    assert replayed, "the reconnect replay delivered nothing"
    notice = replayed[0]
    assert isinstance(notice, dict) and notice.get('type') == 'status_message', (
        f"the replay did not open with a status_message notice: {notice!r}"
    )
    text = notice.get('text', '')
    assert f'{dropped} worker event(s) were dropped' in text, (
        f"the notice does not name the {dropped} dropped event(s): {text!r}"
    )
    assert 'incomplete' in text, (
        f"the notice does not say the replayed stream is incomplete: {text!r}"
    )
    assert notice.get('session_id') == 'sess-notice', (
        f"the notice is not scoped to the session: {notice!r}"
    )
    assert replayed[1:] == surviving, (
        f"the surviving events did not follow the notice: {replayed!r}"
    )

    # Reported once: the loss belongs to the gap that was just replayed.
    bridge._flush_worker_event_buffer(key=7)

    assert sum(1 for f in replayed if f.get('type') == 'status_message') == 1, (
        f"a second flush repeated the notice: {replayed!r}"
    )
