"""``join``/``wait_for_job`` must decide "the worker is gone" MODE-AWARE.

A process-mode worker keeps its body in a child interpreter: the supervisor's
own ``is_alive()`` goes False as soon as the supervising thread hands off, while
the child process is still healthy and answering.  The join poll loop used to
test ``thread.is_alive()`` directly, so a LIVE process-mode worker was reported
as ``status='stopped'`` ("Worker thread is no longer alive") and the wait ended
on a worker that was still running the job.

The loop now asks :func:`tools.workspace.worker_runtime.worker_is_live`, the one
liveness predicate for both runtime modes.  These tests pin both directions:
a process-mode worker with a live handle keeps waiting (timeout), and the same
shape WITHOUT the process stamp still stops on a dead ``is_alive()``.

Hermetic: no real worker thread, no child process, no LLM, no Docker.

Run:  python3 -m pytest tests/test_join_uses_mode_aware_liveness.py -q
"""

import sys
import threading
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.workspace import worker_thread as wt  # noqa: E402
from tools.workspace.job_registry import WorkerJobRegistry  # noqa: E402
from tools.workspace.worker_runtime import MODE_PROCESS, worker_is_live  # noqa: E402
from tools.workspace.worker_thread import Worker  # noqa: E402

WORKER = "w-live"
SESSION = "s-live"
IID = 1

STOPPED_NOTE = (
    "Worker thread is no longer alive; job did not reach a terminal state."
)


class _NullBus:
    """Stand-in event bus: the registry is fed directly in these tests."""

    def subscribe(self, *a, **k):
        return None

    def publish(self, *a, **k):
        return None


class _FakeWorkerThread:
    """A worker-shaped object whose OWN ``is_alive()`` always says False.

    That is exactly the process-mode shape: the supervising thread object is
    dead while the worker's body (the child process) is still reachable.
    """

    def __init__(self, *, process_mode=True, handle_alive=True):
        self.status = "ready"
        self._stop_event = threading.Event()  # present but NOT set
        if process_mode:
            self._runtime_mode = MODE_PROCESS
            self._runtime_handle = SimpleNamespace(alive=handle_alive)

    def is_alive(self):  # the raw predicate the join loop used to call
        return False


def _make_tool(job_id, timeout=1):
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


def _registry_with_job(job_id):
    registry = WorkerJobRegistry(event_bus=_NullBus())
    registry.register(job_id, WORKER, session_id=SESSION, instance_id=IID)
    return registry


def test_process_mode_worker_with_live_handle_keeps_waiting(monkeypatch):
    """A live child body is NOT reportable as a dead worker."""
    fake = _FakeWorkerThread(process_mode=True, handle_alive=True)

    # Non-vacuous: the raw predicate the code used before says "dead" here,
    # while the mode-aware predicate (what the code must now use) says "live".
    assert fake.is_alive() is False
    assert worker_is_live(fake) is True

    registry = _registry_with_job("job-live")
    _patch(monkeypatch, registry, fake)

    result = _make_tool("job-live", timeout=1)._action_join([])

    assert result["status"] == "timeout", result
    assert result["note"].startswith("Timed out after "), result
    assert result["job_id"] == "job-live"


def test_thread_mode_worker_that_is_dead_still_stops(monkeypatch):
    """Without the process stamp the historical reading is unchanged."""
    fake = _FakeWorkerThread(process_mode=False)

    # Non-vacuous in the other direction: both predicates agree here, and the
    # disagreement above is what the fix is about.
    assert fake.is_alive() is False
    assert worker_is_live(fake) is False

    registry = _registry_with_job("job-dead")
    _patch(monkeypatch, registry, fake)

    result = _make_tool("job-dead", timeout=1)._action_join([])

    assert result["status"] == "stopped", result
    assert result["note"] == STOPPED_NOTE, result


def test_process_mode_worker_with_dead_handle_still_stops(monkeypatch):
    """The process branch still fails CLOSED on an explicitly dead handle."""
    fake = _FakeWorkerThread(process_mode=True, handle_alive=False)

    assert fake.is_alive() is False
    assert worker_is_live(fake) is False

    registry = _registry_with_job("job-dead-child")
    _patch(monkeypatch, registry, fake)

    result = _make_tool("job-dead-child", timeout=1)._action_join([])

    assert result["status"] == "stopped", result
    assert result["note"] == STOPPED_NOTE, result
