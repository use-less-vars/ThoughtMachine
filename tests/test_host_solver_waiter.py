"""``wait_for_solver_job``: the wake is the registry's condition variable.

The waiter NEVER polls with ``time.sleep``: it blocks on the registry's
``wait_for_change`` and RE-READS the record after every wake, so a spurious
wake, a timeout slice and an unrelated job's completion are indistinguishable
on purpose -- the predicate decides, never the wake.
"""

from __future__ import annotations

import ast
import inspect
import pathlib
import threading
import time
import types

import pytest

import tools.host_solver_tool as solver_mod
from tools.host_solver_tool import SOLVER_WAIT_SLICE_SECONDS, wait_for_solver_job
from tools.workspace.job_registry import TERMINAL_STATUSES

WAIT_JOB = "job-wait"
OTHER_JOB = "job-other"


class _WaiterRegistry:
    """Stand-in for ``WorkerJobRegistry`` (only ``job`` / ``wait_for_change``).

    With ``script`` given, ``wait_for_change`` returns the scripted booleans
    immediately (a scripted wake).  Otherwise it blocks on a real condition
    variable and returns as soon as :meth:`finish` notifies -- the shape the
    real registry has.
    """

    def __init__(self, records=None, script=None):
        self._cond = threading.Condition()
        self.records = {jid: dict(rec) for jid, rec in (records or {}).items()}
        self.script = list(script) if script is not None else None
        self.job_reads = 0
        self.waits = 0
        self.wait_timeouts = []
        self.wake_results = []

    def job(self, job_id, *, session_id=None):
        with self._cond:
            self.job_reads += 1
            record = self.records.get(job_id)
            return dict(record) if record is not None else None

    def wait_for_change(self, timeout):
        with self._cond:
            self.waits += 1
            self.wait_timeouts.append(timeout)
            if self.script is not None:
                woke = self.script.pop(0) if self.script else False
            else:
                woke = self._cond.wait(timeout)
            self.wake_results.append(woke)
            return woke

    def finish(self, job_id, status="completed", envelope=None):
        with self._cond:
            record = self.records.setdefault(
                job_id, {"job_id": job_id, "status": "running"}
            )
            record["status"] = status
            record["result"] = envelope
            self._cond.notify_all()
            return dict(record)


class _FakeClock:
    """A monotonic clock that only advances when the waiter spends a slice."""

    def __init__(self, now=1000.0):
        self.now = now

    def monotonic(self):
        return self.now


class _SlicedWakeRegistry(_WaiterRegistry):
    """A registry whose slice wait ADVANCES the fake clock by the slice.

    Every ``wait_for_change(timeout)`` spends exactly ``timeout`` of fake
    clock, so the waiter's budget arithmetic runs deterministically and the
    exact number of slices in a budget is pinned instead of measured.
    """

    def __init__(self, clock, **kwargs):
        super().__init__(**kwargs)
        self.clock = clock

    def wait_for_change(self, timeout):
        with self._cond:
            self.waits += 1
            self.wait_timeouts.append(timeout)
            self.clock.now += timeout
            self.wake_results.append(False)
            return False


class _OverrunningWaitRegistry(_WaiterRegistry):
    """A wait that is descheduled past the whole budget (the macOS CI shape)."""

    def __init__(self, clock, overrun, **kwargs):
        super().__init__(**kwargs)
        self.clock = clock
        self.overrun = overrun

    def wait_for_change(self, timeout):
        with self._cond:
            self.waits += 1
            self.wait_timeouts.append(timeout)
            self.clock.now += self.overrun
            self.wake_results.append(False)
            return False


class _ReadyAfterReads(_WaiterRegistry):
    """Reports the job as running until ``ready_after`` reads have happened."""

    def __init__(self, ready_after, **kwargs):
        super().__init__(**kwargs)
        self.ready_after = ready_after

    def job(self, job_id, *, session_id=None):
        with self._cond:
            self.job_reads += 1
            record = dict(self.records[job_id])
            if self.job_reads >= self.ready_after:
                record["status"] = "completed"
                record["result"] = {"outcome": "completed"}
            return record


def _running(job_id):
    return {"job_id": job_id, "status": "running"}


class TestPredicateDecides:
    def test_a_true_wake_with_the_job_still_running_does_not_end_the_wait(self):
        registry = _ReadyAfterReads(
            ready_after=3,
            records={WAIT_JOB: _running(WAIT_JOB)},
            script=[True, True, True],
        )
        record = wait_for_solver_job(
            WAIT_JOB, registry=registry, timeout=5.0, slice_seconds=0.01
        )
        assert record["status"] == "completed"
        # TWO true wakes were NOT trusted; only the third read reported terminal.
        assert registry.job_reads == 3
        assert registry.waits == 2
        assert registry.wake_results == [True, True]

    def test_a_false_wake_keeps_waiting_until_the_predicate_accepts(self):
        registry = _ReadyAfterReads(
            ready_after=3,
            records={WAIT_JOB: _running(WAIT_JOB)},
            script=[False, False],
        )
        record = wait_for_solver_job(
            WAIT_JOB, registry=registry, timeout=5.0, slice_seconds=0.01
        )
        assert record["status"] == "completed"
        assert registry.waits == 2
        assert registry.wake_results == [False, False]
        assert registry.job_reads == 3

    def test_an_already_terminal_record_returns_without_any_wait(self):
        registry = _WaiterRegistry(
            records={
                WAIT_JOB: {
                    "job_id": WAIT_JOB,
                    "status": "stopped",
                    "result": {"outcome": "stopped"},
                }
            }
        )
        record = wait_for_solver_job(
            WAIT_JOB, registry=registry, timeout=5.0, slice_seconds=0.05
        )
        assert record["status"] == "stopped"
        assert record["result"] == {"outcome": "stopped"}
        assert registry.waits == 0


class TestWakes:
    def test_the_wake_is_the_registry_condition_not_a_poll(self):
        registry = _WaiterRegistry(records={WAIT_JOB: _running(WAIT_JOB)})
        out = {}

        def waiter():
            out["record"] = wait_for_solver_job(
                WAIT_JOB, registry=registry, timeout=5.0, slice_seconds=0.05
            )

        thread = threading.Thread(target=waiter, name="waiter-test", daemon=True)
        thread.start()
        time.sleep(0.05)
        assert thread.is_alive(), "the waiter must still be blocked on the condition"
        registry.finish(WAIT_JOB, envelope={"outcome": "completed"})
        thread.join(5)
        assert not thread.is_alive()
        assert out["record"]["status"] == "completed"
        assert out["record"]["result"] == {"outcome": "completed"}
        assert registry.waits >= 1

    def test_an_unrelated_job_completing_does_not_report_this_job_complete(self):
        registry = _WaiterRegistry(
            records={WAIT_JOB: _running(WAIT_JOB), OTHER_JOB: _running(OTHER_JOB)}
        )
        out = {}

        def waiter():
            out["record"] = wait_for_solver_job(
                WAIT_JOB, registry=registry, timeout=5.0, slice_seconds=0.05
            )

        thread = threading.Thread(target=waiter, name="waiter-other", daemon=True)
        thread.start()
        time.sleep(0.05)
        registry.finish(OTHER_JOB, envelope={"outcome": "completed"})
        time.sleep(0.15)
        # The other job's notify_all woke the waiter; THIS job is not done, so
        # the waiter re-read its own record and went back to waiting.
        assert thread.is_alive()
        assert "record" not in out
        registry.finish(WAIT_JOB, envelope={"outcome": "completed"})
        thread.join(5)
        assert not thread.is_alive()
        assert out["record"]["job_id"] == WAIT_JOB
        assert out["record"]["status"] == "completed"


class TestTimeout:
    def test_the_deadline_ends_the_wait_and_returns_the_last_record(self):
        registry = _WaiterRegistry(records={WAIT_JOB: _running(WAIT_JOB)})
        started = time.monotonic()
        record = wait_for_solver_job(
            WAIT_JOB, registry=registry, timeout=0.15, slice_seconds=0.03
        )
        elapsed = time.monotonic() - started
        assert record["status"] == "running"  # non-terminal: the caller checks
        assert elapsed >= 0.14
        # A slice wait can be descheduled past the whole budget (measured on
        # macOS CI: waits == 1 with elapsed >= 0.14), so the COUNT of slice-waits
        # inside a real-clock budget is scheduling-dependent and is NOT asserted
        # here.  The exact slicing is pinned deterministically by the new
        # fake-clock test below and by the scripted-wake tests in TestPredicateDecides.
        assert registry.waits >= 1
        # Schedule-independent invariant of the loop: a read precedes and
        # follows every wait, in every single-threaded run.
        assert registry.job_reads == registry.waits + 1
        # No single wake outlives the slice OR the remaining budget.
        assert max(registry.wait_timeouts) <= 0.03 + 1e-6

    def test_the_slice_loop_re_waits_until_the_budget_is_spent(self, monkeypatch):
        clock = _FakeClock()
        registry = _SlicedWakeRegistry(clock, records={WAIT_JOB: _running(WAIT_JOB)})
        monkeypatch.setattr(
            solver_mod, "time", types.SimpleNamespace(monotonic=clock.monotonic)
        )
        # 0.25 = 4 x 0.0625: the waiter spends the budget in slices and only the
        # deadline ends the wait.
        record = wait_for_solver_job(
            WAIT_JOB, registry=registry, timeout=0.25, slice_seconds=0.0625
        )
        assert record["status"] == "running"
        assert registry.waits == 4
        assert registry.job_reads == 5
        assert registry.wait_timeouts == [0.0625] * 4

    def test_one_wait_that_overruns_the_budget_still_ends_the_wait(self, monkeypatch):
        clock = _FakeClock()
        registry = _OverrunningWaitRegistry(
            clock, overrun=0.15, records={WAIT_JOB: _running(WAIT_JOB)}
        )
        monkeypatch.setattr(
            solver_mod, "time", types.SimpleNamespace(monotonic=clock.monotonic)
        )
        record = wait_for_solver_job(
            WAIT_JOB, registry=registry, timeout=0.15, slice_seconds=0.03
        )
        # The macOS CI shape: ONE slice wait was descheduled past the whole
        # budget.  The waiter returns the last record and never asks for a
        # second wait past the deadline.
        assert record["status"] == "running"
        assert registry.waits == 1
        assert registry.job_reads == 2
        assert registry.wait_timeouts == [0.03]

    def test_an_unknown_job_times_out_to_none(self):
        registry = _WaiterRegistry()
        assert (
            wait_for_solver_job(
                "job-nobody-registered", registry=registry, timeout=0.1, slice_seconds=0.02
            )
            is None
        )
        assert registry.waits >= 1

    def test_the_default_slice_is_the_module_constant(self):
        default = inspect.signature(wait_for_solver_job).parameters["slice_seconds"].default
        assert default == SOLVER_WAIT_SLICE_SECONDS

    def test_the_terminal_statuses_cover_both_completion_and_release(self):
        assert {"completed", "stopped"} <= set(TERMINAL_STATUSES)


def _waiter_node():
    source = pathlib.Path(solver_mod.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "wait_for_solver_job":
            return node
    raise AssertionError("wait_for_solver_job not found in tools/host_solver_tool.py")


class TestNoSleep:
    def test_the_waiter_source_contains_no_time_sleep(self):
        node = _waiter_node()
        for sub in ast.walk(node):
            if isinstance(sub, ast.Attribute):
                assert sub.attr != "sleep", "the waiter must not sleep-poll the store"
            if isinstance(sub, ast.Name):
                assert sub.id != "sleep"
                assert sub.id != "sleep_forever"
        calls = [sub for sub in ast.walk(node) if isinstance(sub, ast.Call)]
        for call in calls:
            if isinstance(call.func, ast.Name):
                assert call.func.id not in {"sleep", "eval", "exec"}

    def test_the_waiter_wakes_on_the_registry_condition_variable(self):
        node = _waiter_node()
        wait_calls = [
            sub
            for sub in ast.walk(node)
            if isinstance(sub, ast.Call)
            and isinstance(sub.func, ast.Attribute)
            and sub.func.attr == "wait_for_change"
        ]
        assert wait_calls, "the waiter must block on registry.wait_for_change"
        # ...and it re-reads the record on every iteration (the predicate read).
        job_calls = [
            sub
            for sub in ast.walk(node)
            if isinstance(sub, ast.Call)
            and isinstance(sub.func, ast.Attribute)
            and sub.func.attr == "job"
        ]
        assert job_calls, "the waiter must re-read the record after each wake"
