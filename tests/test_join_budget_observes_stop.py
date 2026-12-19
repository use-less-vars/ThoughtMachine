"""The worker join-budget wait OBSERVES THE TURN'S STOP.

``wait_for_worker_exit`` (``tools/workspace/worker_timeout.py``) and
``Worker._wait_for_worker_exit`` (``tools/workspace/worker_thread.py``) wait
(bounded) for a cooperatively-stopped worker thread to exit.  Both used to be
blind to the turn's kill switch, so a STOP arriving during that wait parked the
caller behind a wedged worker body for the whole budget (``max(30, thread
timeout)`` -- 30 s up to minutes).  Both now check
``tools.cancellation.active_stop_event()`` at the TOP of every 0.5 s slice and
LEAVE THE WAIT on a stop.

Contract pinned here:

  * a stop ALREADY set returns ``False`` at once -- the thread is not confirmed
    exited -- without joining the thread, without logging the budget warning,
    and well under a second;
  * a stop raised MID-WAIT from another thread ends the wait within a slice
    (a fraction of a second, not the 30 s budget);
  * the positive control is unchanged: a thread that is gone returns ``True``;
  * with no stop bound (``active_stop_event() is None``) the wait is exactly
    what it was: it walks the whole budget in 0.5 s slices and logs the
    unchanged ``did not stop within %ds budget`` warning;
  * a CLEARED stop event (the normal running polarity) ends nothing, and a
    PAUSE request is deliberately NOT observed -- a pause never ends a stop
    wait;
  * the same stop pin holds through the ``Worker._wait_for_worker_exit`` call
    site, whose logger is ``tools.workspace.worker``.

Harness: a thread double whose ``ident`` is non-None has to be used, or the
tree's ``_join_would_raise`` guard skips the wait entirely (a never-started
thread is covered by ``tests/test_worker_force_spawn_unstarted_thread.py``).
The budget is ``max(30, thread timeout)`` and elapsed is accounted per slice,
so a double whose ``join`` returns at once walks the whole budget instantly --
which is why the budget tests assert BOTH the 60 required slices and a
sub-second wall clock: a wait that spun against a clock of its own instead of
the slice it was given would park a test double for the real 30 s.
"""

from __future__ import annotations

import logging
import threading
import time
import unittest
from contextlib import contextmanager

from tools import cancellation
from tools.workspace.worker import Worker
from tools.workspace.worker_timeout import wait_for_worker_exit

WORKER = "stopped-join-worker"
SESSION = "sess-join-budget-stop"
TIMEOUT_LOGGER = "tools.workspace.worker_timeout"
WORKER_LOGGER = "tools.workspace.worker"

#: The stop path's log line (both call sites, logger.info).
LEFT_WAIT = "Leaving the worker-exit wait for"

#: The unchanged budget warning -- must NOT be emitted on the stop path.
BUDGET_WARNING = "did not stop within"

#: 30 s budget / 0.5 s slice.
BUDGET_SLICES = 60
SLICE = 0.5


class _ListHandler(logging.Handler):
    """Collect the formatted messages logged on one logger (any thread)."""

    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:  # noqa: D102
        self.messages.append(record.getMessage())


@contextmanager
def _capture(logger_name: str):
    """Capture every message logged on *logger_name* (DEBUG and up)."""
    logger = logging.getLogger(logger_name)
    handler = _ListHandler()
    old_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        yield handler.messages
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)


class _FakeThread:
    """A worker supervisor-thread double.

    ``ident`` is non-None by default: with ``ident is None`` the wait is
    skipped as "never started" and the loop under test never runs.
    """

    def __init__(
        self,
        *,
        alive: bool = True,
        timeout_seconds: float = 30,
        ident: int | None = 4242,
        sleep_in_join: bool = False,
    ) -> None:
        self._alive = alive
        self._timeout_seconds = timeout_seconds
        self.ident = ident
        self._sleep_in_join = sleep_in_join
        self.join_calls: list[float | None] = []

    def join(self, timeout: float | None = None) -> None:
        self.join_calls.append(timeout)
        if self._sleep_in_join and timeout:
            time.sleep(timeout)

    def is_alive(self) -> bool:
        return self._alive


def _run_bound(fn, *, stop_event=None, pause_event=None):
    """Run *fn* on a fresh thread with the given cancellation bindings.

    The bindings are thread-local, so a stop raised "by the turn" only reaches
    the wait if the wait runs on the thread that carries the binding.
    """
    box: dict = {}

    def runner() -> None:
        cancellation.bind_pause_event(pause_event)
        cancellation.bind_stop_event(stop_event)
        try:
            box["result"] = fn()
        except BaseException as exc:  # noqa: BLE001 - surfaced to the test
            box["error"] = exc
        finally:
            cancellation.unbind()

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    return thread, box


class _JoinBudgetBase(unittest.TestCase):
    def setUp(self) -> None:
        self._clear_bindings()
        self.addCleanup(self._clear_bindings)

    @staticmethod
    def _clear_bindings() -> None:
        cancellation.bind_stop_event(None)
        cancellation.bind_pause_event(None)
        cancellation.unbind()

    def _tool(self) -> Worker:
        return Worker(
            action="query",
            worker_name=WORKER,
            session_id=SESSION,
            agent_config={"provider": "openai", "model": "gpt-4"},
        )


class TestWaitForWorkerExitObservesStop(_JoinBudgetBase):
    """``worker_timeout.wait_for_worker_exit``."""

    def test_preset_stop_leaves_the_wait_immediately(self) -> None:
        stop = threading.Event()
        stop.set()
        cancellation.bind_stop_event(stop)
        thread = _FakeThread(alive=True, timeout_seconds=30)

        with _capture(TIMEOUT_LOGGER) as messages:
            started = time.monotonic()
            result = wait_for_worker_exit(thread, WORKER)
            elapsed = time.monotonic() - started

        self.assertFalse(
            result,
            "a stop ends the wait without confirming the thread exited",
        )
        self.assertLess(elapsed, 1.0, f"the wait was parked for {elapsed:.3f}s")
        self.assertLessEqual(
            len(thread.join_calls),
            2,
            f"a set stop must not join the thread: {thread.join_calls}",
        )
        left = [m for m in messages if LEFT_WAIT in m]
        self.assertEqual(len(left), 1, f"the cause was not logged once: {messages}")
        self.assertIn(WORKER, left[0])
        self.assertFalse(
            any(BUDGET_WARNING in m for m in messages),
            f"the budget warning must not fire on the stop path: {messages}",
        )
        self.assertFalse(
            any("budget" in m for m in messages),
            f"no budget accounting belongs on the stop path: {messages}",
        )

    def test_stop_raised_mid_wait_ends_the_wait_fast(self) -> None:
        stop = threading.Event()
        # Real slices: the thread double actually blocks in join(0.5).
        thread = _FakeThread(alive=True, timeout_seconds=30, sleep_in_join=True)

        with _capture(TIMEOUT_LOGGER) as messages:
            runner, box = _run_bound(
                lambda: wait_for_worker_exit(thread, WORKER), stop_event=stop
            )
            started = time.monotonic()
            time.sleep(0.2)
            stop.set()
            runner.join(timeout=5.0)
            elapsed = time.monotonic() - started

        self.assertFalse(runner.is_alive(), "the wait did not return after the stop")
        self.assertNotIn("error", box, f"the wait raised: {box.get('error')!r}")
        self.assertFalse(
            box.get("result"),
            "a mid-wait stop leaves the wait without a confirmed exit",
        )
        self.assertLess(
            elapsed, 2.0, f"a 30s budget wait answered a stop only after {elapsed:.3f}s"
        )
        self.assertLessEqual(
            len(thread.join_calls),
            4,
            f"the whole budget was joined through: {thread.join_calls}",
        )
        self.assertTrue(
            any(m.endswith("terminate on its own") for m in messages),
            f"the stop exit was not logged: {messages}",
        )
        self.assertTrue(any(LEFT_WAIT in m for m in messages), messages)
        self.assertFalse(
            any(BUDGET_WARNING in m for m in messages),
            f"the budget warning must not fire on the stop path: {messages}",
        )

    def test_thread_gone_returns_true_positive_control(self) -> None:
        thread = _FakeThread(alive=False, timeout_seconds=30)

        with _capture(TIMEOUT_LOGGER) as messages:
            result = wait_for_worker_exit(thread, WORKER)

        self.assertTrue(
            result, "a thread that is gone must still be reported as exited"
        )
        self.assertEqual(len(thread.join_calls), 1, thread.join_calls)
        self.assertFalse(
            any(BUDGET_WARNING in m for m in messages),
            f"an exited thread must not warn: {messages}",
        )

    def test_no_stop_bound_walks_the_budget_and_warns(self) -> None:
        self.assertIsNone(
            cancellation.active_stop_event(), "fixture: no stop must be bound"
        )
        thread = _FakeThread(alive=True, timeout_seconds=30)

        with _capture(TIMEOUT_LOGGER) as messages:
            started = time.monotonic()
            result = wait_for_worker_exit(thread, WORKER)
            elapsed = time.monotonic() - started

        self.assertFalse(result, "a live thread at budget end is not an exit")
        self.assertEqual(
            len(thread.join_calls),
            BUDGET_SLICES,
            "a 30s budget is walked in 0.5s slices",
        )
        self.assertTrue(
            all(t == SLICE for t in thread.join_calls),
            f"every slice must be 0.5s: {set(thread.join_calls)}",
        )
        self.assertLess(
            elapsed,
            5.0,
            f"the budget walk spun on a clock of its own for {elapsed:.3f}s instead "
            f"of accounting the slices it was given",
        )
        self.assertTrue(
            any(BUDGET_WARNING in m and "30s budget" in m for m in messages),
            f"the unchanged budget warning was not logged: {messages}",
        )
        self.assertFalse(
            any(LEFT_WAIT in m for m in messages),
            f"nothing was stopped, so the wait was never left: {messages}",
        )
        self.assertTrue(
            any("Still waiting for worker" in m for m in messages),
            f"the sliced wait was not reported: {messages}",
        )

    def test_cleared_stop_event_does_not_end_the_wait(self) -> None:
        # Normal running polarity: cleared = running.  A bound-but-cleared stop
        # must change nothing about the wait.
        cancellation.bind_stop_event(threading.Event())
        thread = _FakeThread(alive=True, timeout_seconds=30)

        with _capture(TIMEOUT_LOGGER) as messages:
            result = wait_for_worker_exit(thread, WORKER)

        self.assertFalse(result)
        self.assertEqual(len(thread.join_calls), BUDGET_SLICES)
        self.assertTrue(
            any(BUDGET_WARNING in m and "30s budget" in m for m in messages),
            f"a cleared stop ended the wait: {messages}",
        )
        self.assertFalse(
            any(LEFT_WAIT in m for m in messages),
            f"a cleared stop is not a stop: {messages}",
        )

    def test_pause_request_does_not_end_the_wait(self) -> None:
        # PAUSE is deliberately NOT observed: abandoning a bounded exit wait is
        # a STOP, never a pause.
        pause = threading.Event()
        pause.set()
        cancellation.bind_pause_event(pause)
        thread = _FakeThread(alive=True, timeout_seconds=30)

        with _capture(TIMEOUT_LOGGER) as messages:
            result = wait_for_worker_exit(thread, WORKER)

        self.assertFalse(result)
        self.assertEqual(len(thread.join_calls), BUDGET_SLICES)
        self.assertTrue(
            any(BUDGET_WARNING in m and "30s budget" in m for m in messages),
            f"a pause ended the stop wait: {messages}",
        )
        self.assertFalse(
            any(LEFT_WAIT in m for m in messages),
            f"a pause is not a stop: {messages}",
        )


class TestWorkerWaitForWorkerExitObservesStop(_JoinBudgetBase):
    """``Worker._wait_for_worker_exit`` (logger ``tools.workspace.worker``)."""

    def test_worker_wait_observes_a_preset_stop(self) -> None:
        stop = threading.Event()
        stop.set()
        cancellation.bind_stop_event(stop)
        thread = _FakeThread(alive=True, timeout_seconds=30)

        with _capture(WORKER_LOGGER) as messages:
            started = time.monotonic()
            result = self._tool()._wait_for_worker_exit(thread)
            elapsed = time.monotonic() - started

        self.assertFalse(result)
        self.assertLess(elapsed, 1.0, f"the wait was parked for {elapsed:.3f}s")
        self.assertLessEqual(
            len(thread.join_calls),
            2,
            f"a set stop must not join the thread: {thread.join_calls}",
        )
        left = [m for m in messages if LEFT_WAIT in m]
        self.assertEqual(len(left), 1, f"the cause was not logged once: {messages}")
        self.assertIn(WORKER, left[0])
        self.assertFalse(
            any(BUDGET_WARNING in m for m in messages),
            f"the budget warning must not fire on the stop path: {messages}",
        )

    def test_worker_wait_without_a_stop_walks_the_budget(self) -> None:
        self.assertIsNone(
            cancellation.active_stop_event(), "fixture: no stop must be bound"
        )
        thread = _FakeThread(alive=True, timeout_seconds=30)

        with _capture(WORKER_LOGGER) as messages:
            result = self._tool()._wait_for_worker_exit(thread)

        self.assertFalse(result)
        self.assertEqual(len(thread.join_calls), BUDGET_SLICES, thread.join_calls)
        self.assertTrue(
            any(BUDGET_WARNING in m and "30s budget" in m for m in messages),
            f"the unchanged budget warning was not logged: {messages}",
        )
        self.assertFalse(
            any(LEFT_WAIT in m for m in messages),
            f"nothing was stopped, so the wait was never left: {messages}",
        )

    def test_worker_wait_thread_gone_returns_true(self) -> None:
        thread = _FakeThread(alive=False, timeout_seconds=30)

        with _capture(WORKER_LOGGER) as messages:
            result = self._tool()._wait_for_worker_exit(thread)

        self.assertTrue(
            result, "a thread that is gone must still be reported as exited"
        )
        self.assertEqual(len(thread.join_calls), 1, thread.join_calls)
        self.assertFalse(
            any(BUDGET_WARNING in m for m in messages),
            f"an exited thread must not warn: {messages}",
        )


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
