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


class _SpyBus:
    """Wraps the real bus and records the channel lists handed to ``wait()``.

    Pins WHICH channels the join blocks on, which the latency receipt alone
    cannot show: it only shows the join came back quickly.
    """

    def __init__(self, inner):
        self._inner = inner
        self.waits = []

    def publish(self, channel, payload=None):
        return self._inner.publish(channel, payload)

    def cursor(self, channel):
        return self._inner.cursor(channel)

    def wait(self, channels, cursors, timeout=None, **kwargs):
        self.waits.append(list(channels))
        return self._inner.wait(channels, cursors, timeout, **kwargs)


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
    """THE RECEIPT: with a 30 s poll slice, a completion still returns at once.

    The join BLOCKS ON THE BUS CHANNEL (pinned via the spy: ``job:<id>:done``
    and ``worker:<name>:done``), and the wake is the advance the registry
    publishes from the ONE terminal-transition site -- not the 30 s slice.
    """
    from tools import signal_bus as signal_bus_mod

    monkeypatch.setattr(wt, "JOIN_POLL_SLICE_SECONDS", 30)
    spy = _SpyBus(signal_bus_mod.SIGNAL_BUS)
    monkeypatch.setattr(signal_bus_mod, "SIGNAL_BUS", spy)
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
        assert _wait_until(lambda: spy.waits, 5), (
            "the join loop never blocked on the bus channel"
        )
        assert "job:job-wait:done" in spy.waits[0], spy.waits[0]
        assert f"worker:{WORKER}:done" in spy.waits[0], spy.waits[0]
        before = spy.cursor("job:job-wait:done")
        started = time.monotonic()
        registry.complete("job-wait", {"content": "done"})
        runner.join(timeout=10)
        elapsed = time.monotonic() - started
        after = spy.cursor("job:job-wait:done")
    finally:
        latch.set()

    assert out, "the join never returned"
    result = out[0]
    assert result["status"] == "completed"
    assert result["has_result"] is True
    assert result["result"] == {"content": "done"}
    assert after > before, (
        "the registry's terminal transition did not publish the channel the "
        "join waits on"
    )
    assert elapsed < 2.0, (
        f"the join took {elapsed:.2f}s: it slept out the 30s poll slice instead "
        "of being woken by the registry's publish on the channel"
    )
    record = registry.job("job-wait")
    assert record["status"] == "completed"


def test_worker_finish_advances_the_channel_and_wakes_a_join_with_the_record(
    monkeypatch,
):
    """(a) The worker's terminal publish wakes a join on BOTH channels at once.

    The join returns the REGISTRY RECORD (the bus payload is only a doorbell),
    and it does so with the slice pushed out to 30 s.
    """
    from tools import signal_bus as signal_bus_mod

    monkeypatch.setattr(wt, "JOIN_POLL_SLICE_SECONDS", 30)
    spy = _SpyBus(signal_bus_mod.SIGNAL_BUS)
    monkeypatch.setattr(signal_bus_mod, "SIGNAL_BUS", spy)
    registry = WorkerJobRegistry(event_bus=_NullBus())
    registry.register("job-fin", WORKER, session_id=SESSION, instance_id=IID)
    thread, latch = _live_fake_thread()
    monkeypatch.setattr(wt, "_get_worker_job_registry", lambda: registry)
    monkeypatch.setattr(
        wt, "_resolve_worker_thread", lambda *a, **k: (thread, SESSION, IID)
    )

    out = []
    tool = _make_tool("job-fin")
    runner = threading.Thread(
        target=lambda: out.append(tool._action_join([])), daemon=True
    )
    runner.start()
    try:
        assert _wait_until(lambda: spy.waits, 5), (
            "the join loop never blocked on the bus channel"
        )
        job_before = spy.cursor("job:job-fin:done")
        worker_before = spy.cursor(f"worker:{WORKER}:done")
        started = time.monotonic()
        registry.complete("job-fin", {"content": "finished"})
        runner.join(timeout=10)
        elapsed = time.monotonic() - started
    finally:
        latch.set()

    assert out, "the join never returned"
    assert out[0]["status"] == "completed"
    assert out[0]["result"] == {"content": "finished"}
    assert spy.cursor("job:job-fin:done") > job_before
    assert spy.cursor(f"worker:{WORKER}:done") > worker_before
    assert elapsed < 2.0, f"the join took {elapsed:.2f}s instead of being woken"


def test_the_registry_publish_wakes_a_direct_channel_waiter():
    """(b) ``registry.complete`` advances ``job:<id>:done`` and wakes a waiter."""
    from tools import signal_bus as signal_bus_mod

    bus = signal_bus_mod.SIGNAL_BUS
    registry = WorkerJobRegistry(event_bus=_NullBus())
    registry.register("job-pub", WORKER, session_id=SESSION, instance_id=IID)
    channel = "job:job-pub:done"
    worker_channel = f"worker:{WORKER}:done"
    before = bus.cursor(channel)
    worker_before = bus.cursor(worker_channel)
    out = []

    def _waiter():
        out.append(bus.wait([channel], {channel: before}, 5))

    waiter = threading.Thread(target=_waiter, daemon=True)
    waiter.start()
    time.sleep(0.05)
    started = time.monotonic()
    registry.complete("job-pub", {"content": "done"})
    waiter.join(timeout=5)
    elapsed = time.monotonic() - started

    assert out, "the channel waiter never returned"
    receipt = out[0]
    assert receipt["timed_out"] is False, "the waiter timed out: no publish"
    assert receipt["channel"] == channel
    assert receipt["payload"]["job_id"] == "job-pub"
    assert receipt["payload"]["status"] == "completed"
    assert bus.cursor(channel) > before
    assert bus.cursor(worker_channel) > worker_before
    assert elapsed < WAKE_SECONDS, f"the channel wake took {elapsed:.2f}s"
