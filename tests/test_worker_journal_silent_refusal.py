"""RED receipt: the journal's REFUSALS are silent, and the attempt cap is silent.

Two independent receipts, both driven through the REAL turn loop
(``WorkerThread._run_tool_loop``) with the same ``_unstarted_thread`` /
``_wire`` / ``_ScriptedAgent`` harness as
``tests/test_worker_adoption_at_spawn.py``.  No thread is ``start()``ed, no
sleeps, no Docker, no network.

1. ``test_journal_write_after_foreign_generation_record_is_accepted_or_surfaced``
   A leftover record that the adoption path declines (here ``recoverable`` --
   the DETACH park's, ``_adopt_predecessor_journal`` returns ``None`` at
   ``worker_thread.py:1977-1984``) stays on disk, and ``_refusal_for_existing``
   (``inflight_journal.py:544-561``) then REFUSES the successor's own WRITE
   POINT 1 because the stored record belongs to another INCARNATION.  The
   refusal is a ``bool``/reason that ``_journal_write`` returns and the call
   sites DISCARD (``worker_thread.py:4965`` WP1, ``:5270`` WP2), so the turn
   runs UNJOURNALLED and the caller is never told.

   WHAT IS ASSERTED: the DISJUNCTION -- either the record on disk was really
   displaced by this turn (accepted) OR the refusal reached an OBSERVABLE
   STRUCTURED channel (a ``_journal_degraded`` flag, a write-failure counter,
   or a published ``journal_degraded`` payload).  The existing
   ``[journal] write refused`` LOG line is deliberately NOT accepted as a
   channel: it already exists today, so admitting it would make this test green
   over the defect it is meant to receipt.  There is no status-file surface for
   journal health today either, which is exactly why a structured channel is
   demanded here rather than a log grep.

2. ``test_attempt_cap_closes_the_dangling_job_as_interrupted``
   A record that is otherwise adoptable but already at :data:`MAX_ATTEMPTS` is
   declined at ``worker_thread.py:1993-1995`` ("R3 territory: the caller must
   terminalize as ``interrupted``"), and the call site has NO ``else``
   (``:4917``), so nothing is terminalized: the job the record NAMES stays
   inflight forever while its record stays on disk.  The test plants the poison
   record, drives a successor turn, and asserts the job named by the RECORD
   (``q-poison``, NOT ``_current_query_id``) reached ``interrupted`` with a
   ``reason`` in its envelope.  A fix that reuses ``_journal_interrupt_job``
   verbatim would terminalize ``_current_query_id`` instead and still fail.
"""

from __future__ import annotations

_WS = "ws-test"

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools.workspace import worker_thread as worker_thread_module
from tools.workspace.command_channel import CommandFence
from tools.workspace.inflight_journal import (
    MAX_ATTEMPTS,
    STATUS_INFLIGHT,
    STATUS_RECOVERABLE,
    InflightRecord,
    journal_path,
    read_inflight_unfenced,
    utcnow_iso,
    write_inflight,
)
from tools.workspace.job_registry import WorkerJobRegistry
from tools.workspace.worker_thread import WorkerThread

#: The answer the successor's turn produces.
WORK = "THE SUCCESSOR'S OWN ANSWER, delivered."

#: The query the leftover record names.
FOREIGN_QUERY = "the foreign record's own unfinished work"

#: The successor's query.
NEW_QUERY = "the successor's own new work"

#: The query id the CAPPED record names: the dangling job.
POISON_ID = "q-poison"
POISON_QUERY = "the poison query that must never be replayed again"


# -- harness (copied from tests/test_worker_adoption_at_spawn.py) -------------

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
    status: str = STATUS_INFLIGHT,
    query: str = FOREIGN_QUERY,
    query_id: str = "q-foreign",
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


def _degraded_channels(thread: WorkerThread, events) -> list:
    """Every STRUCTURED channel that reports a degraded journal, or ``[]``.

    Exists so the receipt names the surface it wants instead of a log line:
    ``journal_degraded`` (flag), ``_journal_write_failures``/``_journal_degraded_count``
    (counter), or a published event whose payload says ``journal_degraded``.
    """
    channels = []
    if getattr(thread, "_journal_degraded", False):
        channels.append("thread._journal_degraded")
    for name in ("_journal_write_failures", "_journal_degraded_count"):
        value = getattr(thread, name, 0)
        if isinstance(value, int) and value > 0:
            channels.append(f"thread.{name}={value}")
    for etype, data in events:
        if "journal_degraded" in f"{etype} {data}":
            channels.append(f"event {etype}: {data!r}")
    return channels


# -- 1. a refused WRITE POINT 1 is accepted or SURFACED -----------------------

def test_journal_write_after_foreign_generation_record_is_accepted_or_surfaced(
    tmp_path,
):
    """The foreign ``recoverable`` record must not silence the successor's write."""
    thread = _wire(_unstarted_thread(tmp_path))
    _plant_record(thread, status=STATUS_RECOVERABLE, query_id="q-detached")
    planted_bytes = journal_path(thread._worker_dir).read_bytes()

    events = []
    thread._publish_event = lambda etype, data: events.append((etype, data))
    thread._current_query_id = "q-successor"
    mid_turn = {}
    thread._agent = _ScriptedAgent(
        mid_turn=lambda: mid_turn.update(snapshot=_snapshot(thread))
    )

    thread._run_tool_loop(NEW_QUERY)

    recorded, _axes, why = mid_turn["snapshot"]
    accepted = recorded is not None and recorded.query == NEW_QUERY and why is None
    channels = _degraded_channels(thread, events)

    assert accepted or channels, (
        "the successor's WRITE POINT 1 was refused by the leftover record and "
        f"the refusal was SILENT (read reason={why!r}, i.e. the file itself is "
        "readable -- the refused WRITE is the silent one): it still names "
        f"{getattr(recorded, 'query', None)!r} "
        f"(status={getattr(recorded, 'status', None)!r}, "
        f"bytes unchanged={journal_path(thread._worker_dir).read_bytes() == planted_bytes}) "
        "and no structured channel reported it (no _journal_degraded flag, no "
        "write-failure counter, no published journal_degraded event). The bool "
        "_journal_write returns is discarded at worker_thread.py:4965 (WP1) and "
        ":5270 (WP2), so the turn ran UNJOURNALLED and nobody can tell."
    )


# -- 2. the attempt cap CLOSES the dangling job -------------------------------

def test_attempt_cap_closes_the_dangling_job_as_interrupted(tmp_path, monkeypatch):
    """A record at MAX_ATTEMPTS names a job that must be terminalized, with a reason."""
    registry = WorkerJobRegistry()
    monkeypatch.setattr(
        worker_thread_module, "_get_worker_job_registry", lambda: registry
    )

    thread = _wire(_unstarted_thread(tmp_path))
    _plant_record(
        thread,
        status=STATUS_INFLIGHT,
        query=POISON_QUERY,
        query_id=POISON_ID,
        attempts=MAX_ATTEMPTS,
    )

    # Fixture sanity: the record IS adoptable on every axis except the cap.
    planted, _axes, why = _snapshot(thread)
    assert planted is not None and why is None, why
    assert planted.status == STATUS_INFLIGHT, planted.status
    assert planted.attempts == MAX_ATTEMPTS, planted.attempts

    # The successor's own turn: adoption runs at turn start. A fix that
    # terminalized ``self._current_query_id`` would close the WRONG job, so this
    # id is set and deliberately differs from the record's.
    thread._current_query_id = "q-successor"
    thread._run_tool_loop(NEW_QUERY)

    assert thread._journal_adopted is None, (
        "a record at MAX_ATTEMPTS was adopted: the cap must stop the replay"
    )

    entry = registry.job(POISON_ID)
    assert entry is not None, (
        f"the capped record's job {POISON_ID!r} was left DANGLING: the adoption "
        "refused at the MAX_ATTEMPTS gate (worker_thread.py:1993-1995) and the "
        "call site has no else (worker_thread.py:4917), so nothing terminalized "
        "it -- a caller blocked in wait_for_job can never learn that the turn "
        f"will not be replayed (registry={registry.jobs()!r})"
    )
    assert entry.get("status") == "interrupted", (
        f"the dangling job was terminalized with the wrong status: {entry!r}"
    )
    result = entry.get("result")
    assert isinstance(result, dict) and result.get("reason"), (
        "the interrupted job carries no REASON: R3 requires the cap decision to "
        f"be named, not merely applied ({result!r})"
    )


# -- 3. CONTROL: a healthy turn stays silent ----------------------------------

def test_a_clean_worker_directory_raises_no_degraded_signal(tmp_path):
    """A signal that fires on EVERY turn is not a signal.

    Same harness, same turn, nothing foreign on disk and no record near the
    cap: the journal write and clear both land, so no structured channel may
    be set.  This is the control that stops test 1 from being passed by
    alarming unconditionally.
    """
    thread = _wire(_unstarted_thread(tmp_path))
    assert journal_path(thread._worker_dir).exists() is False

    events = []
    thread._publish_event = lambda etype, data: events.append((etype, data))
    thread._current_query_id = "q-clean"

    thread._run_tool_loop(NEW_QUERY)

    assert thread._agent.queries == [NEW_QUERY], thread._agent.queries
    assert _degraded_channels(thread, events) == [], (
        "a CLEAN worker directory (nothing to adopt, no foreign record, no cap) "
        "raised a DEGRADED signal, so the signal cannot tell a healthy turn from "
        "an unjournalled one: "
        f"flag={getattr(thread, '_journal_degraded', None)!r}, "
        f"counter={getattr(thread, '_journal_write_failures', None)!r}, "
        f"events={events!r}"
    )

