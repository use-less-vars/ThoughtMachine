"""A re-query of a STILL-RUNNING worker is refused EXPLICITLY -- never a hang.

Binding requirement: ``Worker(query)`` aimed at a worker whose turn is still in
progress must not silently queue and must not block the caller out to the end
of the query window.  The live path is ``worker_manager.request_worker`` ->
``deliver_query_and_block`` (``tools/workspace/worker_query.py``), whose
``busy_guard`` refuses with ``WorkerBusyError`` BEFORE any wait is entered.

That refusal is what keeps the Stop-then-query race honest: a worker that is
still winding down reports ``status == 'busy'`` while the event in flight
finishes, so a caller arriving mid-wind-down is TOLD the worker is busy
instead of being parked on a queue nobody will drain.

These tests pin the refusal AND the two controls around it (an idle worker is
still delivered to; the opt-out is explicit and named), so loosening the guard
back to "queue silently" fails here loudly.

No real worker threads, no LLM, no Docker, no sleeps.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

import tools.workspace.worker_query as wq
from tools.workspace.worker_query import WorkerBusyError, deliver_query_and_block


class _BusyWorker:
    """Duck-typed busy worker: ``send_query`` must NEVER be reached."""

    worker_name = "w-busy"
    instance_label = None
    status = "busy"

    def __init__(self):
        self.send_query_calls = 0

    def send_query(self, query, timeout=None):  # pragma: no cover - asserted 0
        self.send_query_calls += 1
        raise AssertionError(
            "a busy worker must never be handed a query (that is the silent "
            "queue/hang this guard exists to prevent)"
        )


class _IdleWorker:
    """Idle worker: delivery succeeds and answers with a canonical envelope."""

    worker_name = "w-idle"
    instance_label = None
    status = "ready"

    def __init__(self):
        self.send_query_calls = 0

    def send_query(self, query, timeout=None):
        self.send_query_calls += 1
        return '{"status": "ok", "content": "done", "confidence": "high"}'


def test_busy_worker_requery_is_refused_loudly():
    """The refusal NAMES the busy worker and says the query was not queued."""
    worker = _BusyWorker()
    with pytest.raises(WorkerBusyError) as excinfo:
        deliver_query_and_block(worker, "second query")

    message = str(excinfo.value)
    assert "busy" in message.lower(), message
    assert "w-busy" in message, message
    # It must be explicit about having REFUSED, not queued.
    assert "not queued" in message, message
    # And it must name a remedy so the caller knows what to do instead.
    assert "retry" in message.lower(), message
    # The proof of "no silent queue": the worker never saw the query.
    assert worker.send_query_calls == 0


def test_busy_refusal_happens_before_any_wait_is_entered(monkeypatch):
    """The guard is UPSTREAM of the wait, so a busy re-query cannot hang."""
    entered = []

    def _explode(*a, **k):  # pragma: no cover - asserted never reached
        entered.append(True)
        raise AssertionError(
            "strict_wait_for_reply was entered for a BUSY worker -- the "
            "refusal must happen before the wait, not after it"
        )

    monkeypatch.setattr(wq, "strict_wait_for_reply", _explode)
    with pytest.raises(WorkerBusyError):
        deliver_query_and_block(_BusyWorker(), "second query")
    assert entered == []


def test_idle_worker_is_still_delivered_to():
    """Positive control: the guard does not refuse a worker that is free."""
    worker = _IdleWorker()
    envelope = deliver_query_and_block(worker, "first query")
    assert worker.send_query_calls == 1
    assert envelope["status"] == "ok"


def test_busy_guard_opt_out_is_explicit():
    """``busy_guard=False`` is the only way past the refusal, and it is named."""
    worker = _IdleWorker()
    worker.status = "busy"
    envelope = deliver_query_and_block(worker, "q", busy_guard=False)
    assert worker.send_query_calls == 1
    assert envelope["status"] == "ok"


if __name__ == "__main__":  # pragma: no cover
    import unittest

    unittest.main()
