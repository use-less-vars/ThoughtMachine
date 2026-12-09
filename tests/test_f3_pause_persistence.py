"""F3 — a manually paused worker must not be un-paused by a restart.

THE INVARIANT (not any analysis's wording)
==========================================
A worker that a user MANUALLY paused stays paused after a restart / boot sweep.
A restart is two things in this codebase, and the invariant needs BOTH halves:

  T-WRITE  the pause is a DURABLE FACT the moment the pause is taken, i.e. the
           status payload ``WorkerThread._write_status_file`` emits already
           declares the manual pause when ``WorkerThread.pause(manual_only=True)``
           returns.  Without this a restart reads a stale "running, not paused"
           record and resumes the worker.

  T-READ   the boot sweep (``infra.container_manager.sweep_stale_worker_containers``)
           does NOT reap a manually paused worker's containers.  Without this a
           restart destroys the containers the paused worker was holding.

Both are unit-level and Docker-free: T-WRITE builds a real ``WorkerThread`` and
never starts its run loop (so the only writer of ``status.json`` is the code
under test), T-READ drives the real boot sweep over a fake docker client.

Vacuity guards, because each half has a way to go green while proving nothing:
  * T-WRITE pre-asserts the payload as a RUNNING worker leaves it
    (``paused_manually is False``), so "the key happens to be True" cannot pass
    for the wrong reason, and asserts on the BYTES on disk, not on the attribute.
  * T-READ ships its control case in the same file: the identical fixture with an
    unpaused record IS reaped, and the catalogue is asserted to have read the
    record as ``"paused"`` rather than falling into the fail-closed
    ``"unknown"`` branch, which spares for an unrelated reason.
"""

from __future__ import annotations

import json

import pytest

import infra.container_manager as container_manager
from infra.container_lifecycle import ContainerLifecycle
from infra.container_manager import iter_persisted_workers, sweep_stale_worker_containers
from tools.workspace import worker_thread as worker_module
from tools.workspace.worker_thread import WorkerThread

_WORKER_LABEL = "thoughtmachine.worker"


# ---------------------------------------------------------------------------
# T-WRITE fixture: a real WorkerThread whose run loop is NEVER started
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    """No latch leakage between tests, no detached-registry leakage, silent log."""
    with worker_module._MANUAL_ONLY_PAUSED_LOCK:
        worker_module._MANUAL_ONLY_PAUSED.clear()
    monkeypatch.setattr(container_manager, "_DETACHED_WORKER_IDENTITIES", set())
    monkeypatch.setattr(container_manager, "_gc_should_skip", lambda c: False)
    monkeypatch.setattr(container_manager, "log", lambda *a, **k: None)
    yield
    with worker_module._MANUAL_ONLY_PAUSED_LOCK:
        worker_module._MANUAL_ONLY_PAUSED.clear()


def _unstarted_worker(workspace_dir, monkeypatch, name, session_id):
    """A ``WorkerThread`` that exists but whose ``run()`` was never called.

    That is the point: ``status.json`` then has exactly ONE possible writer --
    ``WorkerThread.pause()`` itself -- so the assertion cannot be satisfied by
    the run loop's ``_reassert_parked_status()`` tick instead of by the pause.
    """
    monkeypatch.setattr(WorkerThread, "_load_context", lambda self: None)
    monkeypatch.setattr(WorkerThread, "_save_context", lambda self: None)
    monkeypatch.setattr(WorkerThread, "_heartbeat_tick", lambda self: None)
    thread = WorkerThread(
        name=name,
        definition={"name": name, "system_prompt": "You are a test worker."},
        agent_config={},
        workspace_dir=workspace_dir,
        session_id=session_id,
        container_manager=None,
        max_container_count=4,
        max_token_usage=None,
        max_runtime_s=None,
    )
    return thread


def _payload(worker_dir):
    path = worker_dir / "status.json"
    assert path.exists(), (
        f"no status.json at {path}: nothing durable was written for this worker, "
        f"so a restart has nothing to read"
    )
    return json.loads(path.read_text(encoding="utf-8"))


# ===========================================================================
# T-WRITE — the payload a manual pause leaves behind declares the manual pause
# ===========================================================================
def test_manual_pause_declares_itself_in_the_status_payload(tmp_path, monkeypatch):
    thread = _unstarted_worker(tmp_path, monkeypatch, "w1", "sess-f3")

    # 1. The record a RUNNING worker leaves behind (the run loop publishes this on
    #    start / on query; here we publish it directly so the fixture is exact).
    thread._write_status_file()
    before = _payload(thread._worker_dir)
    assert before["paused_manually"] is False, (
        f"fixture broken: a running worker must not look paused; got {before!r}"
    )

    # 2. The operator pauses manually.
    assert thread.pause(manual_only=True) is True
    assert thread._manual_only_pause is True  # the in-memory half (not the test)

    # 3. THE INVARIANT: the durable record already says so, from the pause itself.
    after = _payload(thread._worker_dir)
    assert after["paused_manually"] is True, (
        "a manual pause did not reach status.json: the last payload on disk is "
        f"still {after!r}, so a restart reads 'not paused' and resumes the "
        "worker the operator paused"
    )
    assert after["runtime_status"] == "paused", (
        "a manual pause did not reach status.json: runtime_status is "
        f"{after['runtime_status']!r}, so a restart reads the worker as running"
    )


# ===========================================================================
# T-READ fixture: fakes shaped like the docker SDK, then the REAL boot sweep
# ===========================================================================
class _FakeContainer:
    def __init__(self, *, name="c1", cid="c1", status="exited", labels=None):
        self.name = name
        self.id = cid
        self.status = status
        self.labels = dict(labels or {})
        self.attrs = {
            "State": {
                "Status": status,
                "Running": status == "running",
                "FinishedAt": "2020-01-01T00:00:00Z",
            }
        }
        self.remove_calls = []

    def remove(self, force=False):
        self.remove_calls.append({"force": force})


class _FakeContainers:
    def __init__(self, containers=None):
        self._containers = list(containers or [])
        self.list_calls = []

    def list(self, all=False, filters=None):  # noqa: A002 - docker SDK signature
        self.list_calls.append({"all": all, "filters": filters})
        return list(self._containers)


class _FakeClient:
    def __init__(self, containers=None):
        self.containers = _FakeContainers(containers)


@pytest.fixture()
def reap_intents(monkeypatch):
    """Every ``ContainerIntent`` that reaches the lifecycle funnel."""
    intents = []
    real = ContainerLifecycle.reconcile

    def spy(container, session, intent=None):
        intents.append(intent)
        return real(container, session, intent)

    monkeypatch.setattr(ContainerLifecycle, "reconcile", spy)
    return intents


def _session_scoped_worker(workers_dir, session_id, worker_name, payload):
    """``workers/<session_id>/<worker_name>/status.json`` -- shipped layout."""
    worker_dir = workers_dir / session_id / worker_name
    worker_dir.mkdir(parents=True, exist_ok=True)
    (worker_dir / "status.json").write_text(json.dumps(payload), encoding="utf-8")
    return worker_dir


def _worker_container(cid, owner_identity):
    return _FakeContainer(
        name=cid, cid=cid, status="exited", labels={_WORKER_LABEL: owner_identity}
    )


# ===========================================================================
# T-READ — the boot sweep spares a manually paused worker's containers
# ===========================================================================
def test_boot_sweep_spares_a_manually_paused_workers_containers(
    tmp_path, monkeypatch, reap_intents
):
    workers_dir = tmp_path / "workers"
    # Exactly what a manual pause must have left behind (see T-WRITE).
    _session_scoped_worker(
        workers_dir,
        "sess-1",
        "w1",
        {
            "session_id": "sess-1",
            "runtime_status": "paused",
            "paused_manually": True,
        },
    )
    container = _worker_container("c1", "sess-1:w1")
    client = _FakeClient([container])

    # Anti-vacuity (a): the catalogue really read this record, and read it as
    # "paused" -- NOT as the fail-closed "unknown", which spares for its own reason.
    catalogued = iter_persisted_workers(workers_dir)
    assert [w.identity for w in catalogued] == ["sess-1:w1"], catalogued
    assert catalogued[0].status == "paused", (
        f"the boot catalogue did not read the pause record: {catalogued[0]!r}"
    )

    removed = sweep_stale_worker_containers(client, workers_dir)

    # THE INVARIANT: the paused worker keeps its containers across the restart.
    assert removed == [], (
        f"the boot sweep reaped a manually paused worker's containers: removed="
        f"{removed!r}; the worker the operator paused cannot continue after the "
        f"restart"
    )
    assert container.remove_calls == [], (
        f"a manually paused worker's container was removed: "
        f"{container.remove_calls!r}"
    )
    assert [i for i in reap_intents if getattr(i, "kind", None) == "reap"] == [], (
        "a reap intent reached the lifecycle funnel for a manually paused worker"
    )


# ===========================================================================
# T-READ control — the SAME fixture, one flag flip, IS reaped
# (half the test: proves the spare above came from the pause, not from the tree)
# ===========================================================================
def test_boot_sweep_reaps_the_same_worker_when_it_was_not_paused(
    tmp_path, monkeypatch, reap_intents
):
    workers_dir = tmp_path / "workers"
    _session_scoped_worker(
        workers_dir,
        "sess-1",
        "w1",
        {
            "session_id": "sess-1",
            "runtime_status": "ready",
            "paused_manually": False,
        },
    )
    container = _worker_container("c1", "sess-1:w1")
    client = _FakeClient([container])

    removed = sweep_stale_worker_containers(client, workers_dir)

    assert removed == ["c1"], (
        f"control case did not reap an unpaused worker's container: {removed!r} -- "
        f"the spare in the sibling test proves nothing"
    )
    assert container.remove_calls == [{"force": True}]
