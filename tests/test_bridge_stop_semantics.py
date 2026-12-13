"""Stop semantics: ``stop()`` is TEARDOWN, ``request_stop()`` truncates a TURN.

Two distinct operations live on ``WebAgentBridge`` and must not be confused:

* ``stop()`` — teardown. Used by ``close_session`` / server shutdown / config
  swap. It drops queued config, unregisters, unsubscribes and calls
  ``controller.stop()`` (or, on the legacy no-controller path, sets
  ``_stop_event``), ending the session.
* ``request_stop()`` — turn-scoped. The Stop button. It asks the controller for
  a graceful halt so the agent breaks out of the stream, commits the partial
  assistant text and emits its ``interrupted`` terminal. The bridge thread and
  the session survive: no ``_stop_event``, no ``controller.stop()``, no
  unregister/unsubscribe, no queued-config drop.

``request_stop()`` returns the *pre-halt* ``controller.is_busy`` so a caller CAN
tell "a turn was halted" from "nothing was running", but ``server.py``
``stop_session`` deliberately does not use it: the idle-stop acknowledgement
'⏹ Stopped.' is a pinned contract
(``tests/integration/test_state_transitions.py::test_ws_stop_session_status_only``).

The final hop — the bridge mapping an agent ``interrupted`` event onto the
frontend ``interrupted`` broadcast — is covered here too: if that hop drops the
event the frontend never learns the halt happened, however correct the rest is.

Determinism: a hand-written fake controller records calls; no threads, sleeps or
timeouts. ``agent.logging.log`` emits no stdlib logging records, so the module
level ``log`` binding is monkeypatched (the seam used by
``tests/test_bridge_continue_session_config_log.py``).
"""

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

import web_ui.backend.bridge as bridge_mod
from agent.controller import AgentController
from agent.core.state import ExecutionState
from web_ui.backend.bridge import WebAgentBridge
from session.store import FileSystemSessionStore
from tests.test_pause_winddown_delivers import _make_pausable_agent


class _FakeController:
    """Records exactly which stop lever the bridge pulled."""

    def __init__(self, busy=False, with_halt=True):
        self.is_busy = busy
        # ``_map_and_emit`` logs ``self._controller.is_running`` on the
        # session_stop path, so the fake has to answer it as well: a stop lever
        # and a turn flag.  (A real controller answers both.)
        self.is_running = False
        self.halt_calls = 0
        self.stop_calls = 0
        if not with_halt:
            # Simulate an older controller that predates request_halt().
            self.request_halt = None

    def request_halt(self):  # noqa: F811 - replaced by None above when absent
        self.halt_calls += 1

    def stop(self):
        self.stop_calls += 1


class _RecordingForwarder:
    """Minimal EventForwarder stand-in: records broadcasts, returns nothing.

    ``EventForwarder.broadcast(session_id, event_type, payload)`` IGNORES the
    ``session_id`` argument — the session id that reaches the browser is the one
    the payload carries — so the fake takes it and records it verbatim.
    """

    def __init__(self):
        self.broadcasts = []

    def broadcast(self, session_id, event_type, payload=None):
        self.broadcasts.append((session_id, event_type, payload))


def _record_log(monkeypatch):
    """Capture ``web_ui.backend.bridge.log(level, category, message, ...)``."""
    events = []

    def recorder(level, category, message, *args, **kwargs):
        events.append((level, category, message))

    monkeypatch.setattr(bridge_mod, "log", recorder)
    return events


def _state_frames(broadcasts):
    """The ``state_changed`` payloads, in the order a client receives them."""
    return [payload for (_session_id, event_type, payload) in broadcasts
            if event_type == "state_changed"]


def _assert_park_is_final(states, *, stop_reason, label):
    """Pin the PAUSE invariant: the park is the LAST frame, nothing un-parks it.

    Deliberately NOT an exact frame list.  How many frames arrive BEFORE the
    park is incidental: ``agent_responded`` broadcasts an IDLE of its own
    (bridge.py:4213) on this branch, and the sibling branch
    ``fix/bridge-pause-idle-flap`` DELETES that broadcast, so an exact list
    (``PAUSING, IDLE, PAUSED, PAUSED`` here, ``PAUSING, PAUSED, PAUSED`` there)
    is true on one tree only and turns CI red for whichever branch merges
    second.  What both trees must share, and what the fix actually bought, is
    narrower: a parked session ends on PAUSED carrying its reason, and no later
    frame repaints it.
    """
    assert states, f"{label} emitted no state frames at all: {states!r}"

    assert states[-1]["state"] == "PAUSED", (
        f"{label} must end on the park, not {states[-1]['state']!r}: {states!r}"
    )
    assert states[-1]["stop_reason"] == stop_reason, (
        f"the settling frame must still report {stop_reason!r}: {states[-1]!r}"
    )

    first_park = next(i for i, s in enumerate(states) if s["state"] == "PAUSED")
    tail = [s["state"] for s in states[first_park:]]
    assert tail == ["PAUSED"] * len(tail), (
        "every frame from the park on must be the park -- an IDLE here is the "
        "pre-fix behaviour (session_stop idled every reason) and repaints a "
        f"suspended, resumable session as finished: {states!r}"
    )


@pytest.fixture
def bridge(tmp_path):
    # ``WebAgentBridge.__init__`` subscribes to the *global* event bus, so a
    # bridge that is never stopped keeps its handlers registered for the rest of
    # the pytest process.  Those handlers read ``self._forwarder._callbacks``;
    # the tests below swap in ``_RecordingForwarder`` (which has no such
    # attribute), so every later WORKER_* publish in the same process runs a
    # leaked handler that raises AttributeError and is logged as
    # "Error in event subscriber".  Restore the real forwarder and tear the
    # bridge down, so nothing of this test survives it.
    store = FileSystemSessionStore(
        sessions_dir=str(tmp_path / "sessions"),
        state_dir=str(tmp_path / "state"),
    )
    bridge = WebAgentBridge(event_callback=lambda e: None, session_store=store)
    original_forwarder = bridge._forwarder
    try:
        yield bridge
    finally:
        bridge._forwarder = original_forwarder
        bridge.stop()


def test_request_stop_while_busy_halts_turn_only(bridge, monkeypatch):
    """(a) Busy: halt the turn, never tear the bridge down."""
    events = _record_log(monkeypatch)
    controller = _FakeController(busy=True)
    bridge._controller = controller

    assert bridge.request_stop() is True, "busy session must report a turn was halted"

    assert controller.halt_calls == 1, "request_halt() must be called exactly once"
    assert controller.stop_calls == 0, "request_stop() must never call controller.stop()"
    assert not bridge._stop_event.is_set(), (
        "request_stop() must not set _stop_event — that is teardown, and the "
        "bridge thread has to survive a Stop button press"
    )

    info = [m for (lvl, _cat, m) in events if lvl == "INFO"]
    assert any("request_stop" in str(m) for m in info), (
        f"no INFO log announcing the turn-level halt: {events!r}"
    )


def test_request_stop_while_idle_still_calls_halt_and_reports_false(bridge, monkeypatch):
    """(b) Idle: the halt is turn-scoped and cleared per query, so it is still sent."""
    _record_log(monkeypatch)
    controller = _FakeController(busy=False)
    bridge._controller = controller

    assert bridge.request_stop() is False, (
        "an idle session must report 'nothing to stop' so the ack is honest"
    )

    assert controller.halt_calls == 1, (
        "the halt flag is cleared per query, so it is set unconditionally; the "
        "busy sample only decides what we TELL the user"
    )
    assert controller.stop_calls == 0
    assert not bridge._stop_event.is_set()


def test_stop_is_still_teardown(bridge, monkeypatch):
    """(c) stop() keeps its teardown contract: controller.stop(), exactly once."""
    _record_log(monkeypatch)
    controller = _FakeController(busy=True)
    bridge._controller = controller

    bridge.stop()

    assert controller.stop_calls == 1, "stop() must tear the controller down"
    assert controller.halt_calls == 0, "stop() must not degrade into a turn-level halt"


def test_interrupted_event_crosses_the_bridge_hop(bridge):
    """The halt terminal must reach the socket, carrying the partial text.

    This is the delivery hop (``_map_and_emit``'s ``interrupted`` branch): the
    agent committing a partial message is worthless to the user if the bridge
    drops the event, and nothing else in the suite exercised this branch.
    """
    forwarder = _RecordingForwarder()
    bridge._forwarder = forwarder

    bridge._map_and_emit({
        "type": "interrupted",
        "content": "Partial",
        "stop_reason": "interrupted",
        "turn": 3,
    })

    interrupted = [b for b in forwarder.broadcasts if b[1] == "interrupted"]
    assert len(interrupted) == 1, (
        f"expected exactly one 'interrupted' broadcast, got {forwarder.broadcasts!r}"
    )

    _session_id_arg, _event_type, payload = interrupted[0]
    assert payload["text"] == "Partial", "the committed partial must survive the hop"
    assert payload["stop_reason"] == "interrupted"
    assert payload["turn"] == 3
    assert payload["session_id"] == bridge._session_id, (
        "broadcast() ignores its session_id argument, so the payload must carry it"
    )


def test_interrupted_event_with_empty_content_still_broadcasts(bridge):
    """A halt before any delta broadcasts text '' and must not raise.

    ``TurnTransaction.has_assistant_message`` stops the empty message being
    committed upstream; the bridge still has to deliver the terminal.
    """
    forwarder = _RecordingForwarder()
    bridge._forwarder = forwarder

    bridge._map_and_emit({
        "type": "interrupted",
        "content": "",
        "stop_reason": "interrupted",
        "turn": 1,
    })

    interrupted = [b for b in forwarder.broadcasts if b[1] == "interrupted"]
    assert len(interrupted) == 1, (
        f"expected exactly one 'interrupted' broadcast, got {forwarder.broadcasts!r}"
    )

    payload = interrupted[0][2]
    assert payload["text"] == ""
    assert payload["session_id"] == bridge._session_id


def test_stream_paused_event_crosses_the_bridge_hop(bridge):
    """The mid-stream PAUSE must reach the socket — as ``stream_paused``.

    The pause arm persists the partial text as a ``paused_draft`` row and emits
    ``stream_paused`` (agent/core/agent.py:2478). ``_map_and_emit``'s type chain
    has NO ``else``, so an unhandled type is silently DROPPED and the frontend
    would never fold the in-flight bubble away (stuck spinner) or mark the draft.
    The type must also survive unrewritten: ``interrupted`` is terminal stop
    vocabulary and a pause is resumable.
    """
    forwarder = _RecordingForwarder()
    bridge._forwarder = forwarder

    bridge._map_and_emit({
        "type": "stream_paused",
        "content": "Partial",
        "turn": 4,
    })

    paused = [b for b in forwarder.broadcasts if b[1] == "stream_paused"]
    assert len(paused) == 1, (
        f"expected exactly one 'stream_paused' broadcast, got {forwarder.broadcasts!r}"
    )

    _session_id_arg, _event_type, payload = paused[0]
    assert payload["text"] == "Partial", "the draft partial must survive the hop"
    assert payload["turn"] == 4
    assert payload["session_id"] == bridge._session_id, (
        "broadcast() ignores its session_id argument, so the payload must carry it"
    )
    # A pause is not a stop: no fabricated terminal vocabulary, no rename.
    assert "stop_reason" not in payload, (
        f"a resumable pause must not invent a stop_reason: {payload!r}"
    )
    assert [b for b in forwarder.broadcasts if b[1] == "interrupted"] == [], (
        f"the pause must never be re-typed as the terminal 'interrupted': "
        f"{forwarder.broadcasts!r}"
    )


def test_pause_turn_end_clears_the_busy_pill_via_the_agents_own_frames(bridge):
    """1b: the pause arm adds NO idle ``state_changed`` — the agent already does.

    ``_finalize_paused_stream`` RETURNS from ``process_query``, so the
    controller's ``_run`` ``finally`` block runs unconditionally: it settles the
    run axis through ``_set_execution_state``
    (agent/controller/__init__.py:916 → state.py:509 emits
    ``execution_state_change``) and then emits ``session_stop``
    (agent/controller/__init__.py:923). Both cross the bridge as ``state_changed``
    (bridge.py:3675 and :3840) with ``is_running`` false, and the store derives
    ``isRunning`` from ``state === 'RUNNING'`` alone — so a paused turn PARKED on
    PAUSED already clears the pill. Hence this half must NOT broadcast an idle
    ``state_changed`` of its own (that would be a second, invented terminal).
    """
    forwarder = _RecordingForwarder()
    bridge._forwarder = forwarder
    # ``session_stop`` logs ``self._controller.is_running``; the fake controller
    # only models the two stop levers, so give it the (idle) thread flag.
    controller = _FakeController(busy=False)
    controller.is_running = False
    bridge._controller = controller

    # The pause frame itself: no stop_reason, so the end-of-method tail (which
    # only fires on a truthy stop_reason) emits nothing either.
    bridge._map_and_emit({"type": "stream_paused", "content": "Partial", "turn": 4})
    assert [b for b in forwarder.broadcasts if b[1] == "state_changed"] == [], (
        f"the pause arm must not fabricate a state_changed: {forwarder.broadcasts!r}"
    )

    # The frames the controller emits right after it (unconditionally) do clear
    # the pill. Feeding them here proves the delivery hop; the emission itself is
    # controller.py:916/:923.
    bridge._map_and_emit({
        "type": "execution_state_change",
        "old_state": "pausing",
        "new_state": "paused",
    })
    bridge._map_and_emit({"type": "session_stop", "stop_reason": "completed"})

    states = [b[2] for b in forwarder.broadcasts if b[1] == "state_changed"]
    assert len(states) >= 2, f"expected the turn-end state frames, got {states!r}"
    assert states[-1]["state"] == "IDLE", f"no settling IDLE frame: {states!r}"
    assert all(s["is_running"] is False for s in states), (
        f"a paused turn end must never look busy: {states!r}"
    )


def test_paused_session_stop_settles_on_paused_not_idle(bridge):
    """A pause ends on PAUSED: the LAST ``state_changed`` must never be IDLE.

    The controller settles a pause through ``_set_execution_state``
    (PAUSING → PAUSED, agent/controller/__init__.py:490/:494) and *then* emits
    ``session_stop`` with ``stop_reason='paused'`` (:506 idle branch, :923 turn
    branch).  The bridge's ``session_stop`` branch broadcast an unconditional
    IDLE for every reason, so the very last frame a client received painted a
    parked, resumable session as finished and erased the PAUSED it had just
    been told about.
    """
    forwarder = _RecordingForwarder()
    bridge._forwarder = forwarder
    controller = _FakeController(busy=False)
    controller.is_running = False
    bridge._controller = controller

    bridge._map_and_emit({
        "type": "execution_state_change",
        "old_state": "ready",
        "new_state": "pausing",
    })
    bridge._map_and_emit({
        "type": "execution_state_change",
        "old_state": "pausing",
        "new_state": "paused",
    })
    bridge._map_and_emit({"type": "session_stop", "stop_reason": "paused"})

    states = [b[2] for b in forwarder.broadcasts if b[1] == "state_changed"]
    assert [s["state"] for s in states] == ["PAUSING", "PAUSED", "PAUSED"], (
        f"a pause must settle back on PAUSED, never IDLE: {forwarder.broadcasts!r}"
    )
    assert states[-1]["stop_reason"] == "paused", (
        f"the settling frame still reports the reason: {states[-1]!r}"
    )
    assert states[-1]["is_running"] is False


def test_paused_stop_reason_tail_settles_on_paused(bridge):
    """The end-of-method ``stop_reason`` tail must not idle a pause either.

    Any non-``session_stop`` carrier with a truthy ``stop_reason`` (an
    ``interrupted``/``stream_paused`` terminal, say) reaches the same tail; it
    is the last frame in that shape, so it carries the same obligation.
    """
    forwarder = _RecordingForwarder()
    bridge._forwarder = forwarder
    bridge._controller = _FakeController(busy=False)

    bridge._map_and_emit({
        "type": "interrupted",
        "content": "Partial",
        "stop_reason": "paused",
        "turn": 2,
    })

    states = [b[2] for b in forwarder.broadcasts if b[1] == "state_changed"]
    assert [s["state"] for s in states] == ["PAUSED"], (
        f"a pause tail must settle on PAUSED, never IDLE: {forwarder.broadcasts!r}"
    )


def test_thread_finish_does_not_idle_a_paused_bridge(bridge):
    """``_run_loop``'s ``finally`` must not undo PAUSED on a parked session.

    The loop exits with an unconditional ``state_changed`` IDLE; for a session
    parked on PAUSED that frame would be the last one a client sees, so it is
    gated on the bridge not being paused.  ``thread_finished`` itself stays
    unconditional — the deferred-config apply hangs off it.
    """
    forwarder = _RecordingForwarder()
    bridge._forwarder = forwarder
    bridge._running = False          # leave the while-loop immediately
    bridge._paused_event.set()       # parked on PAUSED (`is_paused` True)

    bridge._run_loop()

    states = [b[2] for b in forwarder.broadcasts if b[1] == "state_changed"]
    assert states == [], (
        f"a paused bridge must not be painted IDLE when the loop ends: {states!r}"
    )
    assert [b for b in forwarder.broadcasts if b[1] == "thread_finished"], (
        f"thread_finished must still fire: {forwarder.broadcasts!r}"
    )


def test_thread_finish_still_idles_an_unpaused_bridge(bridge):
    """The same ``finally`` still reports IDLE for a session that is not paused."""
    forwarder = _RecordingForwarder()
    bridge._forwarder = forwarder
    bridge._running = False
    bridge._paused_event.clear()     # not paused

    bridge._run_loop()

    states = [b[2] for b in forwarder.broadcasts if b[1] == "state_changed"]
    assert [s["state"] for s in states] == ["IDLE"], (
        f"an unpaused loop end must still report IDLE: {forwarder.broadcasts!r}"
    )
    assert states[0]["is_running"] is False


def test_request_stop_without_request_halt_returns_false(bridge, monkeypatch):
    """(d) A controller predating request_halt() cannot halt a turn — say so."""
    events = _record_log(monkeypatch)
    controller = _FakeController(busy=True, with_halt=False)
    bridge._controller = controller

    assert bridge.request_stop() is False

    assert controller.stop_calls == 0
    assert not bridge._stop_event.is_set(), (
        "a missing request_halt() must degrade to 'nothing halted', not to "
        "silently tearing the bridge down"
    )

    warnings = [m for (lvl, _cat, m) in events if lvl == "WARNING"]
    assert any("request_halt" in str(m) for m in warnings), (
        f"no WARNING about the missing turn-level stop: {events!r}"
    )


class _StubAgent:
    """Replays fixed events from ``process_query``: one turn, no real agent.

    ``on_event(index)`` runs just BEFORE event ``index`` is yielded, so a pause
    landing from another thread mid-turn is simulated deterministically: the
    loop has already mapped the earlier events and the flag is set at the moment
    it asks the generator for the next one.
    """

    def __init__(self, events, on_event=None):
        self._events = events
        self._on_event = on_event
        self.calls = []

    def process_query(self, query, images=None):
        self.calls.append((query, images))
        for index, event in enumerate(self._events):
            if self._on_event is not None:
                self._on_event(index)
            yield event


def _drive_one_turn(bridge, forwarder, on_event):
    """Run exactly ONE real turn of ``_run_loop``; return its broadcasts.

    No ``_running = False`` short-circuit: a query is queued, the stub agent
    replays two ``turn`` events, and ``on_event`` owns both the pause and the
    loop exit, so the turn's own ``finally`` still synthesizes its terminal.
    """
    bridge._forwarder = forwarder
    controller = _FakeController(busy=False)
    controller.is_running = False        # read by the session_stop log line
    bridge._controller = controller
    bridge._agent = _StubAgent(
        [{"type": "turn", "turn": 1}, {"type": "turn", "turn": 1}],
        on_event=on_event,
    )
    bridge._paused_event.clear()
    bridge._stop_event.clear()
    bridge._running = True
    bridge._query_queue.put("hello")
    bridge._run_loop()
    return forwarder.broadcasts


def test_pause_break_names_its_stop_reason(bridge):
    """The mid-turn pause break must name 'paused' for the turn's terminal.

    ``_run_loop`` breaks out of the stream once the pause level is set, and the
    turn's ``finally`` then emits its own synthetic ``session_stop``.  The break
    PRE-EMPTS the agent's terminal, which would have carried
    ``stop_reason='paused'``, so the reason has to be recorded at the break: left
    unset it defaults to 'completed' and the client paints a parked, resumable
    session as finished (IDLE).
    """
    forwarder = _RecordingForwarder()

    def on_event(index):
        if index == 1:
            bridge._paused_event.set()   # pause lands mid-turn, between events
            bridge._running = False      # this is the only turn we drive

    broadcasts = _drive_one_turn(bridge, forwarder, on_event)

    stops = [b[2] for b in broadcasts if b[1] == "state_changed"]
    assert stops, f"the turn synthesized no terminal frame: {broadcasts!r}"
    assert stops[-1]["stop_reason"] == "paused", (
        "the pause break left the turn's reason unset, so the synthetic "
        f"terminal reported 'completed': {broadcasts!r}"
    )
    assert [s["state"] for s in stops] == ["PAUSED"], (
        f"a paused turn must settle on PAUSED, never IDLE: {broadcasts!r}"
    )
    assert stops[-1]["is_running"] is False
    assert [b for b in broadcasts if b[1] == "thread_finished"], (
        f"thread_finished must still fire: {broadcasts!r}"
    )


def test_turn_end_without_pause_still_reports_completed(bridge):
    """Control: a turn that merely runs out of events keeps 'completed' -> IDLE."""
    forwarder = _RecordingForwarder()

    def on_event(index):
        if index == 1:
            bridge._running = False      # this is the only turn we drive

    broadcasts = _drive_one_turn(bridge, forwarder, on_event)

    stops = [b[2] for b in broadcasts if b[1] == "state_changed"]
    assert stops[0]["stop_reason"] == "completed", (
        f"an unpaused turn end must still report 'completed': {broadcasts!r}"
    )
    assert [s["state"] for s in stops] == ["IDLE", "IDLE"], (
        "the synthesized terminal and the loop exit both settle IDLE: "
        f"{broadcasts!r}"
    )


# ── The ROOT of the pause label: the EMITTERS, not the settling map ───────────
#
# ``_to_settling_state`` can only settle on what it is told: PAUSED for
# ``stop_reason == 'paused'``, IDLE for everything else.  Both producers of that
# reason used to say something else for a pause -- the controller stamped the
# turn's own ``stop_reason or 'completed'`` while parking the run axis on PAUSED
# (agent/controller/__init__.py, ``_run``'s ``finally``), and the agent's
# checkpoint stamped a flat ``'stopped'`` (agent/core/agent.py, PAUSE CHECKPOINT
# [1]) -- so the settling map was handed the wrong label and repainted a parked
# session IDLE.  These tests pin the LABEL at its source, and the controller
# ones count the frames their real ``_run`` produces through the real bridge.


class _StubRunState:
    """Just enough of ``AgentState`` for the controller's run-axis writes."""

    def __init__(self):
        self.execution_state = ExecutionState.READY
        self.restriction_reason = None

    def set_execution_state(self, new_state):
        old_state = self.execution_state
        self.execution_state = new_state
        yield {
            "type": "execution_state_change",
            "old_state": old_state.value,
            "new_state": new_state.value,
        }


class _ControllerStubAgent:
    """One turn that ends the way an ordinary pause makes it end.

    The pause lands mid-turn through the same entry point the Pause button uses
    (``enter_reading_mode``, which is what ``request_pause`` calls), the turn
    then concludes NORMALLY with a Respond and sets NO ``stop_reason`` of its
    own -- so what the session_stop says is entirely the controller's verdict.
    """

    def __init__(self, controller, pause, stop=False):
        self.config = SimpleNamespace(stop_check=None)
        self.halt_check = None
        self.conversation = []
        self.state = _StubRunState()
        self._controller = controller
        self._pause = pause
        self._stop = stop
        # ``_run`` propagates ``self.agent.session_id`` onto every event it
        # emits; without one, agent CREATION raises, ``self.agent`` stays None
        # and ``_run`` drops into its agentless idle loop -- which never exits,
        # because nothing tells it to.  That is the hang this stub used to have.
        self.session_id = "test-controller-turn"

    def enter_reading_mode(self, reason='pause'):
        self.state.restriction_reason = reason
        return True

    def process_query(self, query, images=None):
        # Drive exactly ONE turn, and say so BEFORE the first yield: the
        # controller can break out of this stream without ever resuming the
        # generator (the between-events pause break), so a flag set after a
        # yield may never run -- and then the outer ``while _keep_alive`` loops
        # on an empty queue forever instead of returning.
        self._controller._keep_alive = False
        if self._pause:
            # ``pause()`` + reading mode, as request_pause() does them.  Reading
            # mode is what lets the turn be CONCLUDED rather than cut: without
            # ``restriction_reason == 'pause'`` the controller takes the
            # between-events pause break and never reaches the turn's own end.
            self._controller.pause_event.set()
            self.enter_reading_mode('pause')
            old = self.state.execution_state
            self.state.execution_state = ExecutionState.PAUSING
            yield {
                "type": "execution_state_change",
                "old_state": old.value,
                "new_state": ExecutionState.PAUSING.value,
            }
        if self._stop:
            # The Stop button: bridge.request_stop() -> controller.request_halt().
            # It sets halt_event and deliberately does NOT clear pause_event.
            self._controller.request_halt()
            yield {
                "type": "interrupted",
                "content": "here is where I got to",
                "stop_reason": "interrupted",
                "turn": 1,
            }
            return
        yield {"type": "turn", "turn": 1}
        # The wind-down turn's normal conclusion: no stop_reason.
        yield {"type": "agent_responded", "content": "here is where I got to"}


def _drive_one_controller_turn(pause, stop=False):
    """Run the REAL ``AgentController._run`` for one turn; return its events.

    Thread-free: a query is queued and the stub clears ``_keep_alive`` before it
    yields anything, so ``_run`` returns after the turn's own ``finally`` (which
    is where the settling frame and the session_stop are emitted).
    """
    controller = AgentController()
    controller._agent_override = _ControllerStubAgent(controller, pause, stop)
    controller.query_queue.put("hello")
    controller._run()

    events = []
    while not controller.event_queue.empty():
        events.append(controller.event_queue.get_nowait())
    return controller, events


def test_paused_turn_end_stamps_paused_and_never_settles_idle(bridge):
    """(a) A pause-caused turn end names 'paused', so the session stays PAUSED.

    Counted as FRAMES through the real bridge: the last frame a client receives
    must not be IDLE, and no IDLE may appear at all once the session is parked.
    """
    forwarder = _RecordingForwarder()
    bridge._forwarder = forwarder
    bridge._controller = _FakeController(busy=False)

    controller, events = _drive_one_controller_turn(pause=True)
    assert controller.pause_event.is_set(), "the premise: the pause is still in force"
    for event in events:
        bridge._map_and_emit(event)

    stops = [e for e in events if e["type"] == "session_stop"]
    assert len(stops) == 1, f"expected exactly one session_stop, got {stops!r}"
    assert stops[0]["stop_reason"] == "paused", (
        "a turn that ended because the session is paused must not report the "
        f"turn's own conclusion: {stops[0]!r}"
    )
    assert stops[0]["stop_reason"] != "stopped", (
        "a pause is not a stop -- the reason must never be the stop vocabulary"
    )

    states = _state_frames(forwarder.broadcasts)
    # INVARIANT, not an exact frame list -- see ``_assert_park_is_final``.  The
    # IDLE ``agent_responded`` emits (bridge.py:4213) sits BEFORE the park and
    # is deleted by the sibling branch fix/bridge-pause-idle-flap, so only the
    # post-park property survives both merge orders.  It is also precisely the
    # defect: before the fix the session_stop idled EVERY reason, so the park was
    # followed by an IDLE and the client was told a suspended session finished.
    _assert_park_is_final(states, stop_reason="paused", label="a paused session")


def test_unpaused_turn_end_still_stamps_completed_and_idles(bridge):
    """(b) Control: the same turn without a pause still ends 'completed' -> IDLE."""
    forwarder = _RecordingForwarder()
    bridge._forwarder = forwarder
    bridge._controller = _FakeController(busy=False)

    controller, events = _drive_one_controller_turn(pause=False)
    assert not controller.pause_event.is_set(), "the premise: no pause"
    for event in events:
        bridge._map_and_emit(event)

    stops = [e for e in events if e["type"] == "session_stop"]
    assert len(stops) == 1, f"expected exactly one session_stop, got {stops!r}"
    assert stops[0]["stop_reason"] == "completed", (
        f"an ordinary turn end must keep 'completed': {stops[0]!r}"
    )

    states = _state_frames(forwarder.broadcasts)
    # INVARIANT, not an exact frame list.  This tree emits THREE IDLE frames --
    # the Respond's own (bridge.py:4213), the run-axis settle to READY and the
    # session_stop -- and the sibling branch fix/bridge-pause-idle-flap deletes
    # the first, leaving two.  Counting them would be true on one tree only (red
    # CI for whichever branch merges second), so what is pinned here is the
    # control property this test exists for: an ordinary turn end settles IDLE
    # and is never parked on the resumable PAUSED.
    assert len(states) >= 2, (
        f"the run-axis settle and the session_stop must both settle the turn: "
        f"{states!r}"
    )
    assert [s["state"] for s in states] == ["IDLE"] * len(states), (
        f"a completed turn must never be parked on PAUSED: {states!r}"
    )
    assert states[-1]["stop_reason"] == "completed", (
        f"the settling frame reports the turn's own conclusion: {states[-1]!r}"
    )
    assert all(s["is_running"] is False for s in states), (
        f"a finished turn must not look busy: {states!r}"
    )


def test_stop_while_paused_keeps_the_turns_own_reason(bridge):
    """A Stop pressed while paused is a STOP, not a PAUSE.

    ``request_halt()`` -- what ``bridge.request_stop()`` calls -- sets
    ``halt_event`` and deliberately leaves ``pause_event`` SET: the pause is
    still in force, it is simply no longer WHY the turn ended.  So the pause
    flag alone cannot decide the label.  Gating the relabel on the flag alone
    turned the turn's own ``interrupted`` into ``'paused'`` and repainted a
    STOP as a PAUSE -- and PAUSED is the resumable token, so the client offered
    a Resume for a turn that was truncated.
    """
    forwarder = _RecordingForwarder()
    bridge._forwarder = forwarder
    bridge._controller = _FakeController(busy=False)

    controller, events = _drive_one_controller_turn(pause=True, stop=True)
    assert controller.pause_event.is_set(), (
        "the premise: Stop does not clear the pause event, so it is still set"
    )
    for event in events:
        bridge._map_and_emit(event)

    stops = [e for e in events if e["type"] == "session_stop"]
    assert len(stops) == 1, f"expected exactly one session_stop, got {stops!r}"
    assert stops[0]["stop_reason"] == "interrupted", (
        "a Stop keeps the reason the turn itself produced; the still-set pause "
        f"event must not relabel it: {stops[0]!r}"
    )

    states = [b[2] for b in forwarder.broadcasts if b[1] == "state_changed"]
    assert states, f"the halted turn produced no state frames: {forwarder.broadcasts!r}"
    assert states[-1]["state"] == "IDLE", (
        "a truncated turn ends idle: the last frame must never park it on the "
        f"resumable PAUSED: {states!r}"
    )
    assert states[-1]["stop_reason"] == "interrupted", (
        f"the settling frame reports the stop: {states[-1]!r}"
    )
    assert [s for s in states if s.get("stop_reason") == "paused"] == [], (
        f"no frame may call a Stop a pause: {states!r}"
    )
    assert states[-1]["is_running"] is False


def test_pause_caused_agent_terminal_reports_paused_not_stopped(monkeypatch):
    """(c) The agent's checkpoint names the pause it is honouring.

    ``stop_check`` returns ``'PAUSED'`` while the pause owns the state (the same
    predicate the controller wires in).  Discarding that return value made the
    terminal say ``'stopped'`` -- stop vocabulary for a resumable pause.
    """
    agent = _make_pausable_agent("test-agent-terminal-reason-paused", monkeypatch)
    agent.enter_reading_mode("pause")          # the Pause button

    events = list(agent.process_query("hello"))

    stopped = [e for e in events if e["type"] == "stopped"]
    assert len(stopped) == 1, [e["type"] for e in events]
    assert stopped[0]["stop_reason"] == "paused", (
        f"a pause must not be reported as a stop: {stopped[0]!r}"
    )


def test_a_genuine_stop_still_reports_stopped(monkeypatch):
    """(d) Control: a real stop keeps 'stopped' -- the label is not blurred.

    ``stop_check`` returning a plain ``True`` (a Stop, not a pause) must never be
    read as the 'PAUSED' string.
    """
    agent = _make_pausable_agent("test-agent-terminal-reason-stopped", monkeypatch)
    agent.stop_check = lambda: True

    events = list(agent.process_query("hello"))

    stopped = [e for e in events if e["type"] == "stopped"]
    assert len(stopped) == 1, [e["type"] for e in events]
    assert stopped[0]["stop_reason"] == "stopped", (
        f"a genuine stop must keep its own reason: {stopped[0]!r}"
    )
