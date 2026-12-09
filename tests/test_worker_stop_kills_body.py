"""A worker stop must kill the BODY, not just forget the thread (§5.1).

Two independent bodies exist behind one registry entry: the supervisor
``WorkerThread`` (never started under ``MODE_PROCESS``) and the runtime process
the handle owns. Every stop path that asks only ``thread.is_alive()`` therefore
skips exactly the workers it was built to reap, and a ``pop`` from the registry
turns a live child into an unnameable orphan.

These legs are fakes only -- nothing is spawned -- because the bugs they lock
down are about the DECISION to stop, which happens in the parent:

* T1: ``shutdown_workers`` reaches a worker whose thread is dead but whose
  child is alive (pre-fix the ``continue`` skipped it: ``kill_calls`` 0);
* T2: ``stop`` kills the body BEFORE the registry entry can be dropped, and
  never touches the control-plane (parking) verb;
* T3: a kill whose death cannot be verified keeps the runtime reference,
  reports ``False``, logs ``WORKER-STOP-UNVERIFIED``, blocks unregistration and
  makes ``detach`` raise instead of pretending the worker was parked.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

import tools.workspace.worker_registry as registry_module
import tools.workspace.worker_runtime as runtime_module
from tools.workspace.worker_registry import WorkerRegistry
from tools.workspace.worker_runtime import (
    WorkerBodyNotStopped,
    WorkerRuntimeHandle,
)

#: Workspace every registry key in this module is scoped to.  A registry key
#: carries a workspace component, so a registration without one is not visible
#: to these lookups.
_WS = "ws-test"


class _FakeBody:
    """``ProcessWorkerRuntime`` stand-in: records the verbs, answers liveness."""

    def __init__(self, *, alive_after_close: bool = False, events=None) -> None:
        self.pid = 4242
        self.close_calls: list[int | None] = []
        self.kill_calls = 0
        self.closed = False
        self.alive_after_close = alive_after_close
        self.events = events

    @property
    def child_pid(self) -> int:
        return self.pid

    @property
    def alive(self) -> bool:
        return (not self.closed) or self.alive_after_close

    def is_body_alive(self) -> bool:
        return self.alive

    def close(self, *, grace_ms: int | None = None) -> None:
        self.close_calls.append(grace_ms)
        self.closed = True
        if self.events is not None:
            self.events.append("close")

    def kill(self) -> bool:
        self.kill_calls += 1
        return True


class _WorkerDouble:
    """``WorkerThread`` stand-in carrying only what the handle may call."""

    def __init__(self) -> None:
        self._generation = 1
        self.status = "ready"
        self.stop_calls = 0
        self.kill_calls = 0
        self._worker_ctx = None
        self._runtime_handle = None

    def is_alive(self) -> bool:
        return True

    def stop(self) -> None:
        self.stop_calls += 1

    def kill(self) -> None:
        self.kill_calls += 1

    def _save_context(self) -> None:
        return None


class _DeadThreadWithLiveBody:
    """Registry entry whose thread is gone while its runtime child is not."""

    def __init__(self, body: _FakeBody) -> None:
        self.status = "running"
        self.worker_name = "w"
        self.session_id = "s1"
        self.kill_calls = 0
        self.join_timeouts: list[float | None] = []
        self.save_calls = 0
        self._worker_ctx = None
        self._runtime_handle = SimpleNamespace(_process_runtime=body)

    def is_alive(self) -> bool:
        return False

    def kill(self) -> bool:
        self.kill_calls += 1
        return True

    def join(self, timeout: float | None = None) -> None:
        self.join_timeouts.append(timeout)

    def _save_context(self) -> None:
        self.save_calls += 1


def _process_handle(body: _FakeBody, worker=None) -> WorkerRuntimeHandle:
    """A real process-mode handle around *body* (no child, no event bus)."""
    worker = worker if worker is not None else _WorkerDouble()
    handle = WorkerRuntimeHandle(worker, mode="process")
    handle._process_runtime = body
    return handle


@pytest.fixture
def registry():
    """Fresh registry view; the singleton's dicts are restored afterwards."""
    wr = WorkerRegistry.get_instance()
    with wr._registry_lock:
        old_workers = dict(wr._worker_registry)
        old_epochs = dict(wr._worker_epochs)
        wr._worker_registry.clear()
        wr._worker_epochs.clear()
    yield wr
    with wr._registry_lock:
        wr._worker_registry.clear()
        wr._worker_registry.update(old_workers)
        wr._worker_epochs.clear()
        wr._worker_epochs.update(old_epochs)


# ---------------------------------------------------------------------------
# T1: the sweep must not skip a live child behind a dead thread
# ---------------------------------------------------------------------------


def test_shutdown_workers_kills_body_when_thread_not_alive(registry):
    """``is_alive()`` is False, the child is alive: the sweep must still kill.

    Pre-fix ``shutdown_workers`` did ``if thread is None or not
    thread.is_alive(): continue``, so this entry was skipped and the runtime
    child outlived the shutdown with no record left to reach it.
    """
    body = _FakeBody()
    thread = _DeadThreadWithLiveBody(body)
    registry.register_worker("s1", "w", thread, 1, workspace_id=_WS)

    registry.shutdown_workers(0.1, session_id="s1")

    assert thread.kill_calls == 1, "the sweep must kill, not skip, this worker"
    assert thread.save_calls == 1, "the swept worker's context is still persisted"
    assert thread.join_timeouts == [0.1]


def test_shutdown_workers_still_skips_a_bodyless_dead_thread(registry):
    """CONTROL: an entry with no runtime handle is still skipped untouched."""
    body = _FakeBody()
    thread = _DeadThreadWithLiveBody(body)
    thread._runtime_handle = None
    registry.register_worker("s1", "w", thread, 1, workspace_id=_WS)

    registry.shutdown_workers(0.1, session_id="s1")

    assert thread.kill_calls == 0


# ---------------------------------------------------------------------------
# T2: the body dies BEFORE the registry can forget it
# ---------------------------------------------------------------------------


def test_stop_closes_body_before_the_registry_forgets(registry, monkeypatch):
    """``stop`` reaps the child, then (and only then) the entry may be dropped.

    Also pins that process-mode ``stop`` never falls through to the worker's own
    ``stop``: that verb only PARKS, so calling it would leave the body running.
    """
    events: list[str] = []
    body = _FakeBody(events=events)
    worker = _WorkerDouble()
    handle = _process_handle(body, worker)
    handle._worker_name = "w"
    registry.register_worker("s1", "w", worker, 1, workspace_id=_WS)

    real_unregister = WorkerRegistry.unregister_worker

    def spy(self, *args, **kwargs):
        events.append("unregister")
        return real_unregister(self, *args, **kwargs)

    monkeypatch.setattr(WorkerRegistry, "unregister_worker", spy)

    assert handle.stop() is True
    registry.unregister_worker("s1", "w", 1, default=None, workspace_id=_WS)

    assert events == ["close", "unregister"]
    assert worker.stop_calls == 0, "process-mode stop must not merely park"
    assert handle._process_runtime is None
    assert registry.get_worker("s1", "w", 1, workspace_id=_WS) is None


# ---------------------------------------------------------------------------
# T3: an unverifiable stop is reported as one, and never as success
# ---------------------------------------------------------------------------


def test_unverifiable_kill_keeps_reference_and_logs_error(
    registry, monkeypatch, caplog
):
    """A body that survives ``close`` must not be forgotten, anywhere."""
    monkeypatch.setenv(runtime_module.WORKER_STOP_GRACE_MS_ENV, "0")
    monkeypatch.setenv(runtime_module.WORKER_STOP_VERIFY_MS_ENV, "0")

    body = _FakeBody(alive_after_close=True)
    worker = _WorkerDouble()
    handle = _process_handle(body, worker)
    handle._worker_name = "w"
    worker._runtime_handle = handle  # the registry probes through the worker

    logged: list[str] = []

    def fake_log_worker_event(worker_name, event, **kwargs):
        logged.append(event)

    monkeypatch.setattr(
        registry_module, "log_worker_event", fake_log_worker_event
    )
    registry.register_worker("s1", "w", worker, 1, workspace_id=_WS)
    assert logged == ["spawned"]

    with caplog.at_level(logging.ERROR):
        assert handle.kill() is False

    assert handle._process_runtime is body, "an unverified stop retains the runtime"
    assert "WORKER-STOP-UNVERIFIED" in caplog.text

    # The registry must refuse to forget what is still running.
    assert registry.unregister_worker("s1", "w", 1, default=None, workspace_id=_WS) is None
    assert registry.get_worker("s1", "w", 1, workspace_id=_WS) is worker
    assert logged == ["spawned"], "a refused unregister logs no 'stopped'"

    # And a detach has no verdict of its own, so it must raise rather than
    # return as if the worker had been parked.
    with pytest.raises(WorkerBodyNotStopped):
        handle.detach()
