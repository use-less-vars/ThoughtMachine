"""GREEN receipt: a write REFUSED by an older incarnation is RECLAIMED (F2b).

``WorkerThread._journal_write`` no longer leaves a successor unjournalled
forever behind a leftover ``recoverable`` record: the refusal (the one
``_REFUSAL_OTHER_INCARNATION_REASON`` class, matched through the public
:data:`REFUSAL_OTHER_INCARNATION_MARKER`) buys ONE retry, and the retry is
preceded by an archive of the unownable record through
``inflight_journal.reclaim_inflight``.

Driven through the REAL turn loop (``WorkerThread._run_tool_loop``) with the
same ``_unstarted_thread`` / ``_wire`` / ``_ScriptedAgent`` harness as
``tests/test_worker_journal_silent_refusal.py``.  No thread is ``start()``ed,
no sleeps, no Docker, no network.

1. ``test_an_older_incarnations_recoverable_record_is_reclaimed_and_the_write_lands``
   A ``recoverable`` record written by a STRICTLY OLDER incarnation is
   archived to ``inflight.reclaimed.<author>.<stamp>.json``, the successor's
   own record then lands (the mid-turn read names the successor's query), and
   NO degraded signal fires -- the refusal was CURED, not merely surfaced.

2. ``test_a_live_older_incarnations_record_is_not_reclaimed``
   The liveness gate: when another incarnation of this worker SLOT is live
   (a registry entry asking ``worker_is_live``), nothing is archived, the
   planted bytes are untouched, and the refusal still surfaces on the
   structured channel.

3. ``test_a_clean_worker_directory_reclaims_nothing``
   The control: with nothing foreign on disk no archive appears and no
   degraded signal fires, so a passing test 1 cannot be bought by alarming (or
   archiving) unconditionally.

4. ``test_journal_degraded_is_a_declared_event_type`` /
   ``test_a_refused_write_publishes_a_declared_event_type``
   ``_publish_event`` resolves the name through ``EventType(...)`` and only
   LOGS "Unknown event type" for a missing member, so the one channel that
   made a refused journal write audible was itself being dropped.
"""

from __future__ import annotations

_WS = "ws-test"

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools.workspace import worker_thread as worker_thread_module
from tools.workspace.command_channel import CommandFence
from tools.workspace.inflight_journal import (
    STATUS_RECOVERABLE,
    InflightRecord,
    journal_path,
    read_inflight_unfenced,
    utcnow_iso,
    write_inflight,
)
from tools.workspace.worker_thread import WorkerThread

#: The answer the successor's turn produces.
WORK = "THE SUCCESSOR'S OWN ANSWER, delivered."

#: The query the leftover record names.
FOREIGN_QUERY = "the foreign record's own unfinished work"

#: The successor's query.
NEW_QUERY = "the successor's own new work"


# -- harness (copied from tests/test_worker_journal_silent_refusal.py) --------

def _unstarted_thread(tmp_path) -> WorkerThread:
    """A REAL ``WorkerThread`` that is never ``start()``ed."""
    return WorkerThread(workspace_id=_WS,
        name="test-worker-adoption",
        definition={"name": "test-worker-adoption",
                    "system_prompt": "You are a test worker."},
        agent_config={},
        workspace_dir=Path(tmp_path),
        session_id="sess-adoption",
        container_manager=None,
        max_container_count=4,
        max_token_usage=None,
        max_runtime_s=None,
    )


class _ScriptedAgent:
    """Agent stand-in that records every query the loop actually runs."""

    def __init__(self, mid_turn=None) -> None:
        self.queries = []
        self._mid_turn = mid_turn

    def enter_reading_mode(self, reason: str = "pause") -> None:
        pass

    def request_pause(self) -> None:
        self.enter_reading_mode("pause")

    def process_query(self, query: str):
        self.queries.append(query)
        yield {"type": "assistant_message", "content": "working on it..."}
        if self._mid_turn is not None:
            self._mid_turn()
        yield {
            "type": "agent_responded",
            "content": WORK,
            "status": "success",
            "confidence": "high",
        }


class _NullStateBridge:
    """Keeps the loop's presenter lazy-init out of these tests."""

    context_length = 0


def _wire(thread: WorkerThread) -> WorkerThread:
    """Install the null presenter and a recording agent; leave the rest alone."""
    thread._state_bridge = _NullStateBridge()
    thread._publish_event = lambda etype, data: None
    thread._agent = _ScriptedAgent()
    return thread


def _predecessor_fence(thread: WorkerThread, *, epoch_delta: int = -1) -> CommandFence:
    """The fence of the incarnation that preceded this one (a LOWER epoch)."""
    return CommandFence(
        session_id=thread.session_id or "",
        worker_name=thread.worker_name,
        instance_id=(thread.instance_id or 1),
        epoch=thread._generation + epoch_delta,
    )


def _plant_record(
    thread: WorkerThread,
    *,
    status: str = STATUS_RECOVERABLE,
    query: str = FOREIGN_QUERY,
    query_id: str = "q-detached",
    attempts: int = 0,
):
    """Write the record a FOREIGN (older) incarnation left, with its own fence."""
    stamp = utcnow_iso()
    record = InflightRecord(
        query_id=query_id,
        query=query,
        status=status,
        attempts=attempts,
        requested_by="send_query",
        created_at=stamp,
        updated_at=stamp,
    )
    fence = _predecessor_fence(thread)
    assert write_inflight(thread._worker_dir, record, fence) is None, (
        "the fixture could not plant the foreign record"
    )
    return record, fence


def _snapshot(thread: WorkerThread):
    """The record as the unfenced reader sees it: ``(record, axes, reason)``."""
    return read_inflight_unfenced(thread._worker_dir)


def _archives(thread: WorkerThread):
    """Every F2b archive in this worker's directory."""
    return sorted(Path(thread._worker_dir).glob("inflight.reclaimed.*.json"))


def _degraded_events(events):
    """Only the journal-health publishes (a turn publishes other events too)."""
    return [item for item in events if item[0] == "journal_degraded"]


# -- 1. an older incarnation's recoverable record IS reclaimed ----------------

def test_an_older_incarnations_recoverable_record_is_reclaimed_and_the_write_lands(
    tmp_path,
):
    """The successor's write lands after the unownable record is archived."""
    thread = _wire(_unstarted_thread(tmp_path))
    _plant_record(thread, status=STATUS_RECOVERABLE, query_id="q-detached")

    events = []
    thread._publish_event = lambda etype, data: events.append((etype, data))
    thread._current_query_id = "q-successor"
    mid_turn = {}
    thread._agent = _ScriptedAgent(
        mid_turn=lambda: mid_turn.update(snapshot=_snapshot(thread))
    )

    thread._run_tool_loop(NEW_QUERY)

    archives = _archives(thread)
    assert len(archives) == 1, (
        "the older incarnation's `recoverable` record was not archived exactly "
        f"once: archives={[p.name for p in archives]!r}, "
        f"degraded={getattr(thread, '_journal_degraded', None)!r}, "
        f"events={events!r}"
    )
    assert FOREIGN_QUERY in archives[0].read_text(), (
        "the archive does not hold the record it displaced -- an archive is "
        f"EVIDENCE: {archives[0].name} = {archives[0].read_text()[:400]!r}"
    )

    recorded, _axes, why = mid_turn["snapshot"]
    assert why is None and recorded is not None, (
        "the successor's WRITE POINT 1 did not land after the reclaim: "
        f"read reason={why!r}"
    )
    assert recorded.query == NEW_QUERY, (
        "the record on disk mid-turn still names the FOREIGN query: "
        f"{recorded.query!r}"
    )
    assert _degraded_events(events) == [], (
        "the refusal was CURED (archived + retried), so no degraded signal may "
        f"fire: events={events!r}"
    )


# -- 2. a LIVE foreign incarnation's record is NOT reclaimed ------------------

class _LiveFake:
    """Another incarnation of this worker SLOT that is live right now.

    ``worker_is_live`` asks ``is_alive()`` for anything not stamped process
    mode, so this fake obeys the same contract a real thread does.
    """

    def is_alive(self) -> bool:
        return True


def test_a_live_older_incarnations_record_is_not_reclaimed(tmp_path, monkeypatch):
    """Never take a record out from under a live foreign incarnation."""
    thread = _wire(_unstarted_thread(tmp_path))
    _plant_record(thread, status=STATUS_RECOVERABLE, query_id="q-detached")
    planted_bytes = journal_path(thread._worker_dir).read_bytes()

    # The registry entry for THIS worker slot, alive.  monkeypatch restores it.
    monkeypatch.setitem(
        worker_thread_module._worker_registry,
        ("sess-adoption", thread.worker_name, thread.instance_id or 1, _WS),
        _LiveFake(),
    )
    assert thread._journal_foreign_incarnation_is_live() is True, (
        "the fixture could not make another incarnation of this slot read as "
        "live, so the gate under test was never armed"
    )

    events = []
    thread._publish_event = lambda etype, data: events.append((etype, data))
    thread._current_query_id = "q-successor"

    thread._run_tool_loop(NEW_QUERY)

    assert _archives(thread) == [], (
        "a LIVE foreign incarnation's record was taken from under it: "
        f"archives={[p.name for p in _archives(thread)]!r}"
    )
    assert journal_path(thread._worker_dir).read_bytes() == planted_bytes, (
        "the planted record was rewritten even though the reclaim was declined"
    )
    assert getattr(thread, "_journal_write_failures", 0) >= 1, (
        "the refusal was neither cured nor surfaced: "
        f"failures={getattr(thread, '_journal_write_failures', None)!r}"
    )
    assert getattr(thread, "_journal_degraded", None), (
        "no degraded flag was recorded for the refused write"
    )
    assert _degraded_events(events), (
        f"no journal_degraded event was published: events={events!r}"
    )


# -- 3. CONTROL: a clean directory reclaims nothing ---------------------------

def test_a_clean_worker_directory_reclaims_nothing(tmp_path):
    """Nothing foreign on disk -> no archive, no degraded signal."""
    thread = _wire(_unstarted_thread(tmp_path))
    assert journal_path(thread._worker_dir).exists() is False

    events = []
    thread._publish_event = lambda etype, data: events.append((etype, data))
    thread._current_query_id = "q-clean"

    thread._run_tool_loop(NEW_QUERY)

    assert thread._agent.queries == [NEW_QUERY], thread._agent.queries
    assert _archives(thread) == [], (
        f"a clean directory produced an archive: {[p.name for p in _archives(thread)]!r}"
    )
    assert _degraded_events(events) == [] and getattr(
        thread, "_journal_degraded", None
    ) is None, (
        "a CLEAN worker directory raised a degraded signal: "
        f"flag={getattr(thread, '_journal_degraded', None)!r}, events={events!r}"
    )


# -- 4. journal_degraded is a DECLARED event type -----------------------------

def test_journal_degraded_is_a_declared_event_type():
    """``EventType('journal_degraded')`` must resolve, and be PERSISTED.

    ``_publish_event`` resolves the name through ``EventType(...)`` and a
    missing member is only a WARNING log plus a DROPPED event -- which is what
    was happening to every refused journal write.
    """
    from agent.events import PERSISTED_EVENT_TYPES, EventType

    assert EventType("journal_degraded") is EventType.JOURNAL_DEGRADED
    assert EventType.JOURNAL_DEGRADED in PERSISTED_EVENT_TYPES


def test_a_refused_write_publishes_a_declared_event_type(tmp_path):
    """The publish site's own string resolves to the declared member."""
    from agent.events import EventType

    thread = _wire(_unstarted_thread(tmp_path))
    events = []
    thread._publish_event = lambda etype, data: events.append((etype, data))

    thread._journal_note_refusal("write", "refused: for the test")

    assert events, "a refused journal write published nothing"
    etype, data = events[0]
    assert etype == "journal_degraded", etype
    assert EventType(etype) is EventType.JOURNAL_DEGRADED
    assert data.get("journal_degraded") is True, data
