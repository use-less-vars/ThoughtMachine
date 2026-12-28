"""``join_job``: the ONE job-keyed wait, pinned at its own seam.

The woken-not-polled rule, the interrupt vocabulary (STOP before PAUSE) and the
non-pollable denial are all asserted on ``join_job`` itself, because every
job-keyed wait in this tree is that ONE function.

The fakes are the neighbouring suites' own: ``_WaiterRegistry`` is the record
store (``job`` / ``finish``) exactly as ``tests/test_host_solver_waiter.py``
defines it, and a REAL ``WorkerJobRegistry`` (``tests/test_job_registry_wake.py``)
wherever the wake must come from the registry's own publish on
``job:<id>:done``.

Hermetic: no LLM, no Docker, no network.  Every test builds its OWN registry and
binds its OWN interrupt events on a fresh thread, so nothing leaks between
tests.

Run:  python3 -m pytest tests/test_job_join.py -q
"""

from __future__ import annotations

import ast
import pathlib
import sys
import threading
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import pytest  # noqa: E402

import tools.host_solver_tool as solver_mod  # noqa: E402
import tools.workspace.job_join as job_join_mod  # noqa: E402
from tools.cancellation import bind_pause_event, bind_stop_event  # noqa: E402
from tools.host_solver_tool import wait_for_solver_job  # noqa: E402
from tools.sleep_tool import unbind  # noqa: E402
from tools.workspace.job_join import join_job  # noqa: E402
from tools.workspace.job_registry import WorkerJobRegistry  # noqa: E402

WAIT_JOB = "job-join"
WORKER = "w-join-pin"
SESSION = "s-join-pin"
IID = 1


class _NullBus:
    """Stand-in event bus: the registry is fed directly in these tests."""

    def subscribe(self, *a, **k):
        return None

    def publish(self, *a, **k):
        return None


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


def _real_registry():
    """A REAL ``WorkerJobRegistry`` of this test's own (never the singleton)."""
    return WorkerJobRegistry(event_bus=_NullBus())


def _running(job_id):
    return {"job_id": job_id, "status": "running"}


def _run_with_binding(fn, bind):
    """Run *fn* on a fresh thread with *bind()* applied to THAT thread first."""
    out = []

    def _target():
        bind()
        try:
            out.append(fn())
        finally:
            unbind()

    t = threading.Thread(target=_target, daemon=True)
    t.start()
    return t, out


class TestTerminalWake:
    def test_a_completion_wakes_the_join_with_a_30s_slice(self):
        """THE RECEIPT: a 30 s slice still returns as soon as the job is terminal."""
        registry = _real_registry()
        registry.register(WAIT_JOB, WORKER, session_id=SESSION, instance_id=IID)

        def completer():
            time.sleep(0.05)
            registry.complete(WAIT_JOB, {"content": "done"})

        worker = threading.Thread(target=completer, name="join-completer", daemon=True)
        worker.start()
        started = time.monotonic()
        verdict = join_job(WAIT_JOB, registry=registry, timeout=30, slice_seconds=30)
        elapsed = time.monotonic() - started
        worker.join(timeout=5)

        assert verdict["outcome"] == "terminal"
        assert verdict["reason"] is None
        assert verdict["denied_by"] is None
        assert verdict["record"]["status"] == "completed"
        assert verdict["record"]["result"] == {"content": "done"}
        assert elapsed < 2.0, (
            f"the join took {elapsed:.2f}s: it slept out the 30s slice instead of "
            "being woken by the registry's publish on the channel"
        )
        assert verdict["waited_seconds"] < 2.0

    def test_the_module_contains_no_time_sleep_call(self):
        """The wake is named, never a poll: no ``time.sleep`` in the module."""
        source = pathlib.Path(job_join_mod.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        sleeps = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and (
                (isinstance(node.func, ast.Attribute) and node.func.attr == "sleep")
                or (isinstance(node.func, ast.Name) and node.func.id == "sleep")
            )
        ]
        assert sleeps == [], (
            "tools/workspace/job_join.py must not sleep-poll: "
            f"{[ast.dump(node) for node in sleeps]}"
        )


class TestInterruptPrecedence:
    def test_stop_outranks_a_simultaneous_pause(self):
        """STOP first: a stop PREEMPTS a pause (``signal_bus.wait``'s rule)."""
        registry = _WaiterRegistry(records={WAIT_JOB: _running(WAIT_JOB)})
        pause_event = threading.Event()
        stop_event = threading.Event()
        pause_event.set()
        stop_event.set()

        runner, out = _run_with_binding(
            lambda: join_job(
                WAIT_JOB, registry=registry, timeout=5.0, slice_seconds=0.05
            ),
            lambda: (
                bind_pause_event(pause_event),
                bind_stop_event(stop_event),
            ),
        )
        runner.join(timeout=5)

        assert out, "the interrupted join never returned"
        verdict = out[0]
        assert verdict["outcome"] == "interrupted"
        assert verdict["reason"] == "stop", f"expected 'stop', got {verdict['reason']!r}"
        assert verdict["record"]["job_id"] == WAIT_JOB

    def test_a_pause_alone_is_reported_as_paused(self):
        registry = _WaiterRegistry(records={WAIT_JOB: _running(WAIT_JOB)})
        pause_event = threading.Event()
        pause_event.set()

        runner, out = _run_with_binding(
            lambda: join_job(
                WAIT_JOB, registry=registry, timeout=5.0, slice_seconds=0.05
            ),
            lambda: bind_pause_event(pause_event),
        )
        runner.join(timeout=5)

        assert out, "the paused join never returned"
        verdict = out[0]
        assert verdict["outcome"] == "interrupted"
        assert verdict["reason"] == "paused"
        assert verdict["record"]["job_id"] == WAIT_JOB


class TestTimeout:
    def test_the_deadline_returns_timeout_with_the_last_record(self):
        registry = _WaiterRegistry(records={WAIT_JOB: _running(WAIT_JOB)})

        verdict = join_job(WAIT_JOB, registry=registry, timeout=0.3, slice_seconds=0.05)

        assert verdict["outcome"] == "timeout"
        assert verdict["reason"] is None
        assert verdict["record"] == {"job_id": WAIT_JOB, "status": "running"}
        assert verdict["record"] == registry.job(WAIT_JOB)
        # A slice wait can be descheduled, so the bound is loose on purpose.
        assert 0.25 <= verdict["waited_seconds"] <= 2.0, verdict["waited_seconds"]
        assert registry.job_reads >= 2, "the record is re-read after every slice"

    def test_an_unknown_job_times_out_with_no_record(self):
        registry = _real_registry()

        verdict = join_job(
            "job-nobody-registered",
            registry=registry,
            timeout=0.05,
            slice_seconds=0.01,
        )

        assert verdict["outcome"] == "timeout"
        assert verdict["record"] is None


class TestDenial:
    def test_an_empty_job_id_is_denied_and_named(self):
        registry = _WaiterRegistry()

        verdict = join_job("", registry=registry)

        assert verdict["outcome"] == "denied"
        assert verdict["denied_by"] == "job_handle_nonpollable"
        assert verdict["why"], "a denial must name what made the handle non-pollable"
        assert verdict["record"] is None
        assert verdict["waited_seconds"] == 0.0
        assert registry.job_reads == 0, "a denial is decided before any read"

    def test_the_wrapper_raises_valueerror_naming_the_denial(self, monkeypatch):
        monkeypatch.setattr(solver_mod, "solver_job_registry", lambda: _WaiterRegistry())

        with pytest.raises(ValueError) as excinfo:
            wait_for_solver_job("")

        # Em dash U+2014 between the denial name and the clause.
        expected_prefix = "(denied by: job_handle_nonpollable \u2014 "
        assert str(excinfo.value).startswith(expected_prefix), str(excinfo.value)

    @pytest.mark.parametrize(
        "slice_seconds", [0, -0.5, None, "x", float("nan"), float("inf")]
    )
    def test_an_unusable_slice_is_denied_not_raised(self, slice_seconds):
        """The slice guard fails CLOSED: no TypeError, the SAME denial dict."""
        registry = _WaiterRegistry(records={WAIT_JOB: _running(WAIT_JOB)})

        verdict = join_job(
            WAIT_JOB, registry=registry, timeout=5.0, slice_seconds=slice_seconds
        )

        assert verdict["outcome"] == "denied"
        assert verdict["denied_by"] == "job_handle_nonpollable"
        assert verdict["why"] == "slice_seconds must be > 0"
        assert verdict["record"] is None
        assert verdict["waited_seconds"] == 0.0
        assert registry.job_reads == 0


class TestRegistrySeam:
    def test_the_wrapper_resolves_the_registry_through_its_own_accessor(
        self, monkeypatch
    ):
        """No ``registry=`` passed => ``solver_job_registry()`` still steers it."""
        registry = _WaiterRegistry(
            records={
                WAIT_JOB: {
                    "job_id": WAIT_JOB,
                    "status": "stopped",
                    "result": {"outcome": "stopped"},
                }
            }
        )
        monkeypatch.setattr(solver_mod, "solver_job_registry", lambda: registry)

        record = wait_for_solver_job(WAIT_JOB, timeout=1.0, slice_seconds=0.01)

        assert record["status"] == "stopped"
        assert record["result"] == {"outcome": "stopped"}
        assert registry.job_reads == 1
