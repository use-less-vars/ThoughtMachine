"""``wait_for_solver_job``: the wake is the signal bus channel ``job:<id>:done``.

The waiter NEVER polls with ``time.sleep``: it blocks on the bus channel the
watcher publishes once the record is terminal, and RE-READS the record after
every wake, so a timeout slice, a wake and an unrelated job's advance are
indistinguishable on purpose -- the predicate decides, never the wake.

The fakes: ``_WaiterRegistry`` is the record store (``job`` / ``finish``) and
``_FakeBus`` stands in for the process bus, so a test can drive the wake itself
-- scripted, through a fake clock, or (by delegating to the real bus) through
the bus's own condition variable.
"""

from __future__ import annotations

import ast
import inspect
import pathlib
import threading
import time
import types

import pytest

import tools.workspace.job_join as job_join_mod
from tools.host_solver_tool import SOLVER_WAIT_SLICE_SECONDS, wait_for_solver_job
from tools.signal_bus import SignalBus
from tools.workspace.job_registry import TERMINAL_STATUSES

WAIT_JOB = "job-wait"
OTHER_JOB = "job-other"


def _job_channel(job_id):
    return f"job:{job_id}:done"


def _timed_out():
    """The bus wait's answer for a slice that produced nothing."""
    return {
        "channel": None,
        "seq": None,
        "payload": None,
        "timed_out": True,
        "interrupted": None,
    }


class _WaiterRegistry:
    """Stand-in for ``WorkerJobRegistry`` (only the ``job`` read and ``finish``)."""

    def __init__(self, records=None):
        self._cond = threading.Condition()
        self.records = {jid: dict(rec) for jid, rec in (records or {}).items()}
        self.job_reads = 0

    def job(self, job_id, *, session_id=None):
        with self._cond:
            self.job_reads += 1
            record = self.records.get(job_id)
            return dict(record) if record is not None else None

    def finish(self, job_id, status="completed", envelope=None):
        with self._cond:
            record = self.records.setdefault(
                job_id, {"job_id": job_id, "status": "running"}
            )
            record["status"] = status
            record["result"] = envelope
            return dict(record)


class _FakeBus(SignalBus):
    """The bus the waiter is handed, with the counters a test asserts on.

    Three modes, chosen by what the test passes:

    * ``clock`` set -- every wait SPENDS fake clock (``spend``, or the wait's
      own timeout when that is None) and returns ``timed_out``, so the waiter's
      budget arithmetic runs deterministically;
    * ``script`` set -- every wait returns the next scripted boolean: True is a
      real advance (the channel moves one seq past the caller's cursor), False
      is a slice that produced nothing;
    * neither -- the REAL :meth:`SignalBus.wait`, so a threaded test can wake
      the waiter by publishing on the bus.
    """

    def __init__(self, script=None, clock=None, spend=None):
        super().__init__()
        self.script = list(script) if script is not None else None
        self.clock = clock
        self.spend = spend
        self.waits = 0
        self.wait_timeouts = []
        self.wake_results = []

    def wait(
        self,
        channels,
        cursors,
        timeout=None,
        *,
        pause_event=None,
        stop_event=None,
        slice_seconds=0.1,
    ):
        self.waits += 1
        self.wait_timeouts.append(timeout)
        if self.clock is not None:
            self.clock.now += (
                self.spend if self.spend is not None else float(timeout or 0.0)
            )
            self.wake_results.append(False)
            return _timed_out()
        if self.script is not None:
            woke = self.script.pop(0) if self.script else False
            self.wake_results.append(woke)
            if not woke:
                return _timed_out()
            channel = list(channels)[0]
            cursor = int((cursors or {}).get(channel, 0) or 0)
            return {
                "channel": channel,
                "seq": cursor + 1,
                "payload": None,
                "timed_out": False,
                "interrupted": None,
            }
        return super().wait(
            channels,
            cursors,
            timeout,
            pause_event=pause_event,
            stop_event=stop_event,
            slice_seconds=slice_seconds,
        )


def _install_bus(monkeypatch, **kwargs):
    """Hand the waiter a fake bus (see :class:`_FakeBus`) and return it.

    The slice loop now lives in ``tools/workspace/job_join.py``, so the fake bus
    is installed THERE -- the module whose ``signal_bus`` the loop calls.
    """
    bus = _FakeBus(**kwargs)
    monkeypatch.setattr(job_join_mod, "signal_bus", bus)
    return bus


class _FakeClock:
    """A monotonic clock that only advances when the waiter spends a slice."""

    def __init__(self, now=1000.0):
        self.now = now

    def monotonic(self):
        return self.now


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
    def test_a_true_wake_with_the_job_still_running_does_not_end_the_wait(
        self, monkeypatch
    ):
        bus = _install_bus(monkeypatch, script=[True, True, True])
        registry = _ReadyAfterReads(
            ready_after=3, records={WAIT_JOB: _running(WAIT_JOB)}
        )
        record = wait_for_solver_job(
            WAIT_JOB, registry=registry, timeout=5.0, slice_seconds=0.01
        )
        assert record["status"] == "completed"
        # TWO advanced wakes were NOT trusted; only the third read reported
        # terminal.
        assert registry.job_reads == 3
        assert bus.waits == 2
        assert bus.wake_results == [True, True]

    def test_a_false_wake_keeps_waiting_until_the_predicate_accepts(self, monkeypatch):
        bus = _install_bus(monkeypatch, script=[False, False])
        registry = _ReadyAfterReads(
            ready_after=3, records={WAIT_JOB: _running(WAIT_JOB)}
        )
        record = wait_for_solver_job(
            WAIT_JOB, registry=registry, timeout=5.0, slice_seconds=0.01
        )
        assert record["status"] == "completed"
        assert bus.waits == 2
        assert bus.wake_results == [False, False]
        assert registry.job_reads == 3

    def test_an_already_terminal_record_returns_without_any_wait(self, monkeypatch):
        bus = _install_bus(monkeypatch)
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
        assert bus.waits == 0


class TestWakes:
    def test_the_wake_is_the_bus_channel_not_a_poll(self, monkeypatch):
        bus = _install_bus(monkeypatch)
        registry = _WaiterRegistry(records={WAIT_JOB: _running(WAIT_JOB)})
        out = {}

        def waiter():
            out["record"] = wait_for_solver_job(
                WAIT_JOB, registry=registry, timeout=5.0, slice_seconds=0.05
            )

        thread = threading.Thread(target=waiter, name="waiter-test", daemon=True)
        thread.start()
        time.sleep(0.05)
        assert thread.is_alive(), "the waiter must still be blocked on the bus channel"
        registry.finish(WAIT_JOB, envelope={"outcome": "completed"})
        bus.publish(_job_channel(WAIT_JOB), {"job_id": WAIT_JOB, "outcome": "completed"})
        thread.join(5)
        assert not thread.is_alive()
        assert out["record"]["status"] == "completed"
        assert out["record"]["result"] == {"outcome": "completed"}
        assert bus.waits >= 1

    def test_an_unrelated_job_completing_does_not_report_this_job_complete(
        self, monkeypatch
    ):
        bus = _install_bus(monkeypatch)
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
        bus.publish(_job_channel(OTHER_JOB), {"job_id": OTHER_JOB, "outcome": "done"})
        time.sleep(0.15)
        # Another job's channel advanced; THIS job's did not, so the waiter
        # re-read its own record and went back to waiting.
        assert thread.is_alive()
        assert "record" not in out
        registry.finish(WAIT_JOB, envelope={"outcome": "completed"})
        bus.publish(_job_channel(WAIT_JOB), {"job_id": WAIT_JOB, "outcome": "completed"})
        thread.join(5)
        assert not thread.is_alive()
        assert out["record"]["job_id"] == WAIT_JOB
        assert out["record"]["status"] == "completed"


class TestTimeout:
    def test_the_deadline_ends_the_wait_and_returns_the_last_record(self, monkeypatch):
        bus = _install_bus(monkeypatch)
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
        assert bus.waits >= 1
        # Schedule-independent invariant of the loop: a read precedes and
        # follows every wait, in every single-threaded run.
        assert registry.job_reads == bus.waits + 1
        # No single wake outlives the slice OR the remaining budget.
        assert max(bus.wait_timeouts) <= 0.03 + 1e-6

    def test_the_slice_loop_re_waits_until_the_budget_is_spent(self, monkeypatch):
        clock = _FakeClock()
        bus = _install_bus(monkeypatch, clock=clock)
        registry = _WaiterRegistry(records={WAIT_JOB: _running(WAIT_JOB)})
        monkeypatch.setattr(
            job_join_mod, "time", types.SimpleNamespace(monotonic=clock.monotonic)
        )
        # 0.25 = 4 x 0.0625: the waiter spends the budget in slices and only the
        # deadline ends the wait.
        record = wait_for_solver_job(
            WAIT_JOB, registry=registry, timeout=0.25, slice_seconds=0.0625
        )
        assert record["status"] == "running"
        assert bus.waits == 4
        assert registry.job_reads == 5
        assert bus.wait_timeouts == [0.0625] * 4

    def test_one_wait_that_overruns_the_budget_still_ends_the_wait(self, monkeypatch):
        clock = _FakeClock()
        bus = _install_bus(monkeypatch, clock=clock, spend=0.15)
        registry = _WaiterRegistry(records={WAIT_JOB: _running(WAIT_JOB)})
        monkeypatch.setattr(
            job_join_mod, "time", types.SimpleNamespace(monotonic=clock.monotonic)
        )
        record = wait_for_solver_job(
            WAIT_JOB, registry=registry, timeout=0.15, slice_seconds=0.03
        )
        # The macOS CI shape: ONE slice wait was descheduled past the whole
        # budget.  The waiter returns the last record and never asks for a
        # second wait past the deadline.
        assert record["status"] == "running"
        assert bus.waits == 1
        assert registry.job_reads == 2
        assert bus.wait_timeouts == [0.03]

    def test_an_unknown_job_times_out_to_none(self, monkeypatch):
        bus = _install_bus(monkeypatch)
        registry = _WaiterRegistry()
        assert (
            wait_for_solver_job(
                "job-nobody-registered", registry=registry, timeout=0.1, slice_seconds=0.02
            )
            is None
        )
        assert bus.waits >= 1

    def test_the_default_slice_is_the_module_constant(self):
        default = inspect.signature(wait_for_solver_job).parameters["slice_seconds"].default
        assert default == SOLVER_WAIT_SLICE_SECONDS

    def test_the_terminal_statuses_cover_both_completion_and_release(self):
        assert {"completed", "stopped"} <= set(TERMINAL_STATUSES)


def _waiter_node():
    """The AST node of the job-keyed wait LOOP.

    The loop moved to ``tools/workspace/job_join.py::join_job`` (the ONE
    job-keyed slice loop); ``wait_for_solver_job`` is now a thin wrapper, so the
    source-shape pins below are retargeted at the loop itself.
    """
    source = pathlib.Path(job_join_mod.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "join_job":
            return node
    raise AssertionError("join_job not found in tools/workspace/job_join.py")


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

    def test_the_waiter_wakes_on_the_signal_bus(self):
        node = _waiter_node()
        wait_calls = [
            sub
            for sub in ast.walk(node)
            if isinstance(sub, ast.Call)
            and isinstance(sub.func, ast.Attribute)
            and sub.func.attr == "wait"
            and isinstance(sub.func.value, ast.Name)
            and sub.func.value.id == "signal_bus"
        ]
        assert wait_calls, "the waiter must block on signal_bus.wait"
        # ...and it re-reads the record on every iteration (the predicate read).
        job_calls = [
            sub
            for sub in ast.walk(node)
            if isinstance(sub, ast.Call)
            and isinstance(sub.func, ast.Attribute)
            and sub.func.attr == "job"
        ]
        assert job_calls, "the waiter must re-read the record after each wake"
        # The registry's condition variable is no longer the wake.
        assert all(
            not (
                isinstance(sub, ast.Call)
                and isinstance(sub.func, ast.Attribute)
                and sub.func.attr == "wait_for_change"
            )
            for sub in ast.walk(node)
        ), "the waiter must not wake on the registry's condition variable"
