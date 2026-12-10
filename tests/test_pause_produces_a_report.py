"""A paused worker's report must REACH THE CALLER, not just reach the registry.

The defect this file pins
-------------------------
Pause a worker mid-query.  The worker is cooperative: it winds the turn down,
concludes with ``Respond``, and ``WorkerThread.run()``'s pause branch does
three things with that conclusion --

* ``_registry.terminalize(query_id, status="paused",
  envelope={"content": reply, "status": "paused"})`` -- the report is WRITTEN
  into the job record (``result`` and ``preview``);
* ``_emit_reply(...)`` to the *synchronous* waiter, if any;
* then parks.

The synchronous ``send_query`` path reads that report back (D4,
``_paused_reply_payload`` / ``_paused_reply_result``).  The ASYNCHRONOUS path
-- ``submit_query`` then ``join``/``wait_for_job``, which is the shape the main
agent actually uses for long work -- does not: ``Worker._action_join`` tests the
registry record against ``_JOB_TERMINAL = ("completed", "timeout", "error")``
and ``"paused"`` is not in that tuple, so the record's ``result`` is never
returned.  The very next check, ``thread.status in ("paused", "detached")``,
fires and answers with::

    {"status": "paused", "note": "Worker is paused/detached; job remains pending."}

No content, and a note that is false -- the job is not pending, it is terminal
``paused`` with the worker's conclusion sitting in it.  So the operator pressed
Pause, the worker stopped AND answered, and the main agent was told "job remains
pending": the report was written to a place no reader consults.

The contract pinned here: when the job record already holds the paused worker's
report, ``join`` hands that report back.  Nothing about the *pending* wake-up is
weakened -- a paused worker that has NOT concluded yet still returns the paused
wake-up envelope (pinned by ``tests/test_worker_dispatch_job_registry.py`` and
``tests/test_pause_in_flight_policy.py``).

Hermetic: real ``_action_join``, real ``WorkerJobRegistry``, a fake thread whose
``status`` is ``"paused"``.  No LLM, no Docker, no sleeping.

Run:  python3 -m pytest tests/test_pause_produces_a_report.py -q
"""

import json
import sys
import threading
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.workspace import worker_thread as wt  # noqa: E402
from tools.workspace.job_registry import WorkerJobRegistry  # noqa: E402
from tools.workspace.worker_thread import Worker  # noqa: E402

WORKER = "w-report"
SESSION = "s-report"
IID = 1
JOB = "job-paused-with-a-report"

#: What the worker concluded before it parked -- the whole point of the fix.
REPORT = (
    "Paused at step 3 of 5. Two containers were migrated and verified; "
    "the third is staged but not started. Resume to finish."
)


class _NullBus:
    """Stand-in event bus: the registry is fed directly in these tests."""

    def subscribe(self, *a, **k):
        return None

    def publish(self, *a, **k):
        return None


def _paused_fake_thread():
    """A live thread object shaped like a PAUSED WorkerThread."""
    latch = threading.Event()
    t = threading.Thread(target=latch.wait, daemon=True)
    t.status = "paused"
    t._stop_event = threading.Event()  # present but NOT set
    t._last_reasoning = None
    t.start()
    return t, latch


def _make_tool(job_id, timeout=2):
    return Worker(
        action="join",
        worker_name=WORKER,
        worker_query=job_id,
        timeout_seconds=timeout,
        session_id=SESSION,
        instance_id=IID,
        agent_config={},
    )


def _patch(monkeypatch, registry, thread):
    monkeypatch.setattr(wt, "_get_worker_job_registry", lambda: registry)
    monkeypatch.setattr(
        wt, "_resolve_worker_thread", lambda *a, **k: (thread, SESSION, IID)
    )


def test_join_hands_back_the_report_a_paused_worker_wrote(monkeypatch):
    registry = WorkerJobRegistry(event_bus=_NullBus())
    registry.register(JOB, WORKER, session_id=SESSION, instance_id=IID)
    # Exactly what WorkerThread.run()'s pause branch records once the turn has
    # concluded: a terminal "paused" job whose envelope carries the conclusion.
    registry.terminalize(
        JOB,
        status="paused",
        envelope={"content": REPORT, "status": "paused"},
        worker_name=WORKER,
        session_id=SESSION,
        instance_id=IID,
    )

    record = registry.job(JOB, session_id=SESSION)
    assert record is not None
    assert record["status"] == "paused"
    assert record["result"]["content"] == REPORT  # setup truth: the report EXISTS

    thread, latch = _paused_fake_thread()
    _patch(monkeypatch, registry, thread)
    try:
        result = _make_tool(JOB)._action_join([])
    finally:
        latch.set()

    assert result["status"] == "paused"
    blob = json.dumps(result)
    assert REPORT in blob, (
        "the paused worker's report was written to the job record and never "
        f"handed to the caller; join returned: {blob}"
    )


def _status_tool(job_id):
    return Worker(
        action="job_status",
        worker_name=WORKER,
        worker_query=job_id,
        session_id=SESSION,
        instance_id=IID,
        agent_config={},
    )


def test_paused_worker_that_has_not_concluded_keeps_the_pending_wake_up(monkeypatch):
    """The REVERSE case: no evidence of a report => today's answer, unchanged.

    A worker that is STILL WINDING DOWN is also ``status == "paused"``, and its
    record can already be terminal ``paused`` with no conclusion stored (the
    pause was recorded, the turn has not concluded). Treating that as terminal
    would hand the caller an empty result -- the original lie in reverse -- so
    the discrimination must be on EVIDENCE (a stored ``result``), never on the
    status alone. Here the record holds no result, and ``join`` must answer
    exactly what it answered before the fix: the pending wake-up.
    """

    registry = WorkerJobRegistry(event_bus=_NullBus())
    registry.register(JOB, WORKER, session_id=SESSION, instance_id=IID)
    # Recorded pause, no conclusion: ``envelope=None`` means ``result`` stays
    # None -- the worker has not written a report yet.
    registry.terminalize(
        JOB,
        status="paused",
        envelope=None,
        worker_name=WORKER,
        session_id=SESSION,
        instance_id=IID,
    )

    record = registry.job(JOB, session_id=SESSION)
    assert record["status"] == "paused"
    assert record["result"] is None  # setup truth: NO report yet

    thread, latch = _paused_fake_thread()
    _patch(monkeypatch, registry, thread)
    try:
        result = _make_tool(JOB)._action_join([])
        polled = _status_tool(JOB)._action_job_status([])
    finally:
        latch.set()

    # join: the pending wake-up, byte for byte, and NO empty ``result`` key.
    assert result["status"] == "paused"
    assert result["note"] == "Worker is paused/detached; job remains pending."
    assert "result" not in result

    # job_status: same discrimination -- nothing to expose.
    assert polled["status"] == "paused"
    assert "result" not in polled
    assert polled["has_result"] is False


def test_job_status_exposes_the_report_a_paused_worker_wrote(monkeypatch):
    """The report is retrievable from the POLLING path too, not just ``join``."""

    registry = WorkerJobRegistry(event_bus=_NullBus())
    registry.register(JOB, WORKER, session_id=SESSION, instance_id=IID)
    registry.terminalize(
        JOB,
        status="paused",
        envelope={"content": REPORT, "status": "paused"},
        worker_name=WORKER,
        session_id=SESSION,
        instance_id=IID,
    )

    thread, latch = _paused_fake_thread()
    _patch(monkeypatch, registry, thread)
    try:
        polled = _status_tool(JOB)._action_job_status([])
        listed = _status_tool(None)._action_job_status([])
    finally:
        latch.set()

    assert polled["status"] == "paused"
    assert polled["has_result"] is True
    assert polled["result"]["content"] == REPORT
    assert polled["preview"].startswith("Paused at step 3 of 5.")

    # ...and the enumeration agrees with the single read.
    row = [j for j in listed["jobs"] if j["job_id"] == JOB][0]
    assert row["result"]["content"] == REPORT

