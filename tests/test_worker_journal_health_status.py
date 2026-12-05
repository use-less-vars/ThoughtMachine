"""Journal health must reach the WORKER STATUS PAYLOAD, not just the log.

F3 made a refused journal write observable (``_journal_degraded`` /
``_journal_write_failures`` / a ``journal_degraded`` event).  An operator
watching the worker tray does not read events or attributes: the tray, the
``GET /workspace/{ws_id}/workers`` payload and the cross-process mirror
``<worker_dir>/status.json`` are what they see.  Until the health fields are in
that payload the signal reaches a log reader only.

Two tests, driven through the REAL turn loop with the same ``_wire`` /
``_unstarted_thread`` / ``_ScriptedAgent`` harness as
``tests/test_worker_journal_silent_refusal.py`` (imported, not copied, so the
two receipts cannot drift):

1. ``test_status_payload_reports_a_degraded_journal`` -- after a turn whose
   journal write was REFUSED, the status payload says degraded, carries the
   failure count, and names the refusal reason.
2. ``test_status_payload_reports_a_healthy_journal`` -- the CONTROL.  A signal
   that is always on is not a signal: an untroubled turn reports healthy.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

_TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(_TESTS_DIR.parent))
sys.path.insert(0, str(_TESTS_DIR))

import test_worker_journal_silent_refusal as f3
from tools.workspace.inflight_journal import STATUS_RECOVERABLE


def _status_payload(thread) -> dict:
    """Drive the REAL writer and read back what it published.

    ``_write_status_file`` is called directly: this is a pure-filesystem unit
    test, no thread is ``start()``ed, and the method is exactly the seam the
    web API reads through (``<worker_dir>/status.json``).
    """
    thread._write_status_file()
    path = thread._worker_dir / "status.json"
    assert path.exists(), "the status mirror was not written"
    return json.loads(path.read_text(encoding="utf-8"))


def test_status_payload_reports_a_degraded_journal(tmp_path):
    """A refused journal write must show up in the payload an operator reads."""
    thread = f3._wire(f3._unstarted_thread(tmp_path))
    # The F3 fixture: a foreign generation's `recoverable` record that adoption
    # declines, so WRITE POINT 1 is REFUSED and nothing is journalled.
    f3._plant_record(thread, status=STATUS_RECOVERABLE, query_id="q-detached")

    events = []
    thread._publish_event = lambda etype, data: events.append((etype, data))
    thread._current_query_id = "q-successor"
    thread._run_tool_loop(f3.NEW_QUERY)

    assert getattr(thread, "_journal_write_failures", 0) >= 1, (
        "fixture sanity: the turn was supposed to hit a REFUSED journal write "
        f"(events={events!r})"
    )

    payload = _status_payload(thread)

    assert payload.get("journal_degraded") is True, (
        "the worker status payload does not say the journal is DEGRADED, so an "
        "operator watching the tray cannot see what the log already knows: "
        f"payload={payload!r}"
    )
    assert payload.get("journal_write_failures", 0) >= 1, (
        f"the payload carries no failure COUNT ({payload!r})"
    )
    reason = payload.get("journal_degraded_reason")
    assert isinstance(reason, str) and reason, (
        f"the payload names no refusal REASON ({reason!r}): a boolean with no "
        "reason cannot be acted on"
    )


def test_status_payload_reports_a_healthy_journal(tmp_path):
    """CONTROL: an untroubled turn reports healthy, or the signal is noise."""
    thread = f3._wire(f3._unstarted_thread(tmp_path))
    events = []
    thread._publish_event = lambda etype, data: events.append((etype, data))
    thread._current_query_id = "q-clean"

    thread._run_tool_loop(f3.NEW_QUERY)

    assert thread._agent.queries == [f3.NEW_QUERY], thread._agent.queries

    payload = _status_payload(thread)

    assert payload.get("journal_degraded") is False, (
        "a HEALTHY journal is reported as degraded (or the field is absent), "
        "so the signal cannot tell a healthy turn from an unjournalled one: "
        f"payload={payload!r}"
    )
    assert payload.get("journal_write_failures") == 0, (
        f"a healthy turn reports journal failures ({payload!r})"
    )
