"""The job waiter is WOKEN by the registry, never sleep-polled.

``WorkerJobRegistry`` owns ONE condition variable (``wait_for_change``) and is
the only notifier for its store; ``Worker._action_join`` blocks on it instead
of ``time.sleep(0.25)``-polling the record.  The poll slice is only the bound
on how often the NON-registry wake conditions (turn cancel, pause, thread
death, deadline) are re-checked -- so the receipt test below pins the latency
of a terminal transition with the slice pushed out to 30 s: a sleep-poll would
take 30 s, a notification takes milliseconds.

Hermetic: no LLM, no Docker, no network.  The join-level receipt reuses the
harness of ``tests/test_worker_join_interrupt.py`` (a real
``Worker._action_join`` on a fresh thread, a fake live thread object, a real
``WorkerJobRegistry`` patched in as the worker_thread singleton).

Run:  python3 -m pytest tests/test_job_registry_wake.py -q
"""

import sys
import threading
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent.events import EventType, create_event  # noqa: E402
from tools.workspace import worker_thread as wt  # noqa: E402
from tools.workspace.job_registry import WorkerJobRegistry  # noqa: E402
from tools.workspace.worker_thread import Worker  # noqa: E402

WORKER = "w-wake"
SESSION = "s-wake"
IID = 1

#: Wall-clock ceiling for "the waiter was NOTIFIED" (not "the slice elapsed").
WAKE_SECONDS = 1.0


class _NullBus:
    """Stand-in event bus: the registry is fed directly in these tests."""

    def subscribe(self, *a, **k):
        return None

    def publish(self, *a, **k):
        return None


class _DispatchBus:
    """Minimal bus: records subscriptions and dispatches publishes to them."""

    def __init__(self):
        self._subs = {}

    def subscribe(self, event_type, callback):
        self._subs.setdefault(event_type, []).append(callback)

    def publish(self, event):
        for callback in list(self._subs.get(event.type, [])):
            callback(event)


def _wait_until(predicate, timeout):
    """Test-side poll of the test's OWN condition (never of the job store)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def _wake_receipt(registry, mutate):
    """Block a waiter in ``wait_for_change``, run *mutate*, return its result.

    Returns ``(notified, elapsed)`` -- the waiter's own return value and the
    wall time from the mutation to the waiter's wake.
    """
    out = []

    def _waiter():
        out.append(registry.wait_for_change(timeout=5))

    waiter = threading.Thread(target=_waiter, daemon=True)
    waiter.start()
    assert _wait_until(lambda: registry.waiting() == 1, 5), (
        "the waiter never blocked in wait_for_change"
    )
    started = time.monotonic()
    mutate()
    waiter.join(timeout=5)
    elapsed = time.monotonic() - started
    assert out, "the waiter never returned"
    return out[0], elapsed


# ── registry-level wake ────────────────────────────────────────────────────


def test_complete_wakes_a_blocked_waiter():
    reg = WorkerJobRegistry(event_bus=_NullBus())
    reg.register("job-c", WORKER, session_id=SESSION, instance_id=IID)

    notified, elapsed = _wake_receipt(
        reg, lambda: reg.complete("job-c", {"content": "done"})
    )

    assert notified is True
    assert elapsed < WAKE_SECONDS, f"wake took {elapsed:.2f}s"


def test_terminalize_wakes_a_blocked_waiter():
    reg = WorkerJobRegistry(event_bus=_NullBus())
    reg.register("job-t", WORKER, session_id=SESSION, instance_id=IID)

    notified, elapsed = _wake_receipt(
        reg,
        lambda: reg.terminalize("job-t", "interrupted", {"content": "stopped"}),
    )

    assert notified is True
    assert elapsed < WAKE_SECONDS, f"wake took {elapsed:.2f}s"


def test_update_wakes_a_blocked_waiter():
    """A non-terminal mutation (a partial preview) is a wake too."""
    reg = WorkerJobRegistry(event_bus=_NullBus())
    reg.register("job-u", WORKER, session_id=SESSION, instance_id=IID)

    notified, elapsed = _wake_receipt(
        reg,
        lambda: reg.update("job-u", status="partial", preview="x"),
    )

    assert notified is True
    assert elapsed < WAKE_SECONDS, f"wake took {elapsed:.2f}s"
    assert reg.job("job-u")["status"] == "partial"


def test_event_fed_completion_wakes_a_blocked_waiter():
    """The WORKER_* feed's terminal path must wake the waiter as well."""
    bus = _DispatchBus()
    reg = WorkerJobRegistry(event_bus=bus)
    assert reg.ensure_subscribed(), "registry did not subscribe to the fake bus"
    reg.register("job-e", WORKER, session_id=SESSION, instance_id=IID)

    notified, elapsed = _wake_receipt(
        reg,
        lambda: bus.publish(
            create_event(
                EventType("worker_completed"),
                data={
                    "query_id": "job-e",
                    "worker_name": WORKER,
                    "session_id": SESSION,
                    "content": "done",
                },
            )
        ),
    )

    assert notified is True
    assert elapsed < WAKE_SECONDS, f"wake took {elapsed:.2f}s"
    assert reg.job("job-e")["status"] == "completed"


def test_wait_without_a_mutation_times_out_and_leaves_no_waiter():
    reg = WorkerJobRegistry(event_bus=_NullBus())

    started = time.monotonic()
    notified = reg.wait_for_change(0.05)
    elapsed = time.monotonic() - started

    assert notified is False
    assert elapsed >= 0.04, f"timed out too early: {elapsed:.3f}s"
    assert reg.waiting() == 0


# ── JOIN-level receipt: the waiter is WOKEN, not polled ────────────────────


def _live_fake_thread():
    """A live thread object shaped like a WorkerThread (running, not stopped)."""
    latch = threading.Event()
    t = threading.Thread(target=latch.wait, daemon=True)
    t.status = "running"
    t._stop_event = threading.Event()  # present but NOT set
    t.start()
    return t, latch


def _make_tool(job_id, timeout=20):
    return Worker(
        action="join",
        worker_name=WORKER,
        worker_query=job_id,
        timeout_seconds=timeout,
        session_id=SESSION,
        instance_id=IID,
        agent_config={},
    )


def test_join_is_woken_by_the_registry_not_by_a_30s_poll_slice(monkeypatch):
    """THE RECEIPT: with a 30 s poll slice, a completion still returns at once."""
    monkeypatch.setattr(wt, "JOIN_POLL_SLICE_SECONDS", 30)
    registry = WorkerJobRegistry(event_bus=_NullBus())
    registry.register("job-wait", WORKER, session_id=SESSION, instance_id=IID)
    thread, latch = _live_fake_thread()
    monkeypatch.setattr(wt, "_get_worker_job_registry", lambda: registry)
    monkeypatch.setattr(
        wt, "_resolve_worker_thread", lambda *a, **k: (thread, SESSION, IID)
    )

    out = []
    tool = _make_tool("job-wait")
    runner = threading.Thread(
        target=lambda: out.append(tool._action_join([])), daemon=True
    )
    runner.start()
    try:
        assert _wait_until(lambda: registry.waiting() >= 1, 5), (
            "the join loop never blocked on the registry's condition variable"
        )
        started = time.monotonic()
        registry.complete("job-wait", {"content": "done"})
        runner.join(timeout=10)
        elapsed = time.monotonic() - started
    finally:
        latch.set()

    assert out, "the join never returned"
    result = out[0]
    assert result["status"] == "completed"
    assert result["has_result"] is True
    assert result["result"] == {"content": "done"}
    assert elapsed < 2.0, (
        f"the join took {elapsed:.2f}s: it slept out the 30s poll slice instead "
        "of being woken by the registry"
    )
    record = registry.job("job-wait")
    assert record["status"] == "completed"
