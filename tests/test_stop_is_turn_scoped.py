"""Stop is SESSION-scoped for workers: ``request_stop()`` winds them down.

The Stop button path is ``server.py`` ``stop_session`` -> ``bridge.request_stop()``.
It has TWO halves.  The turn half truncates the parent agent's CURRENT TURN (the
controller halt plus the main agent's turn token).  The worker half asks every
worker of THIS session to wind down COOPERATIVELY: finish the event in flight,
abandon the rest of the turn, exit the loop as ``stopped`` and run the normal
teardown (so worker-owned containers are still stopped and removed).

There are THREE distinct worker-stop contracts and this file pins the third:

  * ``kill()``  -- the operator's TERMINATING abort.  Never called from Stop.
  * ``stop()`` / ``detach()`` -- the recoverable PARK (thread and containers
    survive, turn recoverable).  Never called from Stop.
  * ``request_cooperative_stop()`` -- the SESSION's wind-down.  The ONE worker
    method Stop calls.

Contract under test:

  * ``request_stop()`` calls ``request_cooperative_stop()`` on every worker of
    this session -- and on NO worker of any other session.  ``kill()`` and
    ``stop()`` stay at zero everywhere.
  * The wind-down call happens OUTSIDE ``_registry_lock``: a worker being wound
    down tears down its containers and unregisters itself, both of which take
    that same lock, so calling one while holding it would deadlock.  The lock
    probe below turns that into a clean failure instead of a hang.
  * It still does its turn-scoped job: the main agent's turn token is set (with
    ``reason='stopped_by_operator'``), the controller gets ``request_halt()``,
    and ``controller.stop()``/``_stop_event`` stay untouched on the controller
    path, so the session and the bridge loop survive.
  * Fail-closed without a session id, and idempotent: pressing Stop twice asks
    the workers to wind down twice, and nothing else twice.

NOTE: this file has pinned all three positions in its life.  It was
``tests/test_stop_cascade_to_workers.py`` (Stop KILLED every worker of the
session); it was then inverted to "Stop touches no worker at all"; it now pins
the cooperative wind-down.  The fakes still RECORD ``kill()``/``stop()`` so a
regression back to the abrupt levers fails loudly instead of passing silently.

Determinism: hand-written fake worker threads plus a fake controller; no real
worker threads, no LLM, no Docker, no sleeps beyond one bounded lock probe.
"""

import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

import web_ui.backend.bridge as bridge_mod
from tools.workspace import worker as worker_module
from web_ui.backend.bridge import WebAgentBridge
from session.store import FileSystemSessionStore

SID = "sess-stop-cascade"
OTHER_SID = "sess-stop-cascade-other"


# -- fakes -------------------------------------------------------------------


class _FakeController:
    """Records exactly which stop lever the bridge pulled."""

    def __init__(self, busy=False):
        self.is_busy = busy
        self.halt_calls = 0
        self.stop_calls = 0

    def request_halt(self):
        self.halt_calls += 1

    def stop(self):
        self.stop_calls += 1


class _FakeAgent:
    """Stand-in for the main agent: only the turn token matters here."""

    def __init__(self):
        self._turn_cancel_event = threading.Event()


class _FakeWorker:
    """Registry stand-in: records every stop lever and probes the lock.

    ``request_cooperative_stop()`` is the ONE method the Stop button may call.
    ``stop()`` (DETACH/park) and ``kill()`` (TERMINATE) must stay at zero; they
    are kept, not deleted, so a regression that re-introduces either fails
    loudly.

    A real ``WorkerThread`` tears down its containers and unregisters itself
    while winding down -- both take ``_registry_lock``.  So the probe below
    records whether the lock was FREE when a worker method ran, turning "a
    worker method ran while the registry lock was held" into a clean failure
    instead of a deadlock.  ``lock_free_during_worker_call is None`` also proves
    that no probed method was reached at all.
    """

    def __init__(self, name, *, alive=True, status="ready", probe_lock=None):
        self.name = name
        self.status = status
        self.alive = alive
        self.stop_calls = 0
        self.kill_calls = 0
        self.coop_stop_calls = 0
        self.coop_stop_reasons = []
        self.lock_free_during_worker_call = None
        self._probe_lock = probe_lock

    def is_alive(self):
        return self.alive

    def _probe(self):
        if self._probe_lock is not None and self.lock_free_during_worker_call is None:
            acquired = self._probe_lock.acquire(timeout=0.5)
            self.lock_free_during_worker_call = acquired
            if acquired:
                self._probe_lock.release()

    def request_cooperative_stop(self, reason="session_stopped"):
        """The session wind-down: cooperative, never a kill, never a detach."""
        self.coop_stop_calls += 1
        self.coop_stop_reasons.append(reason)
        self._probe()
        if self.alive:
            self.status = "stopping"
        return True

    def stop(self):
        # PHASE 2.1a: detach only -- the thread and its containers survive.
        self.stop_calls += 1
        if self.alive:
            self.status = "detached"

    def kill(self):
        self.kill_calls += 1
        # Faithful to WorkerThread.kill(): the thread marks itself 'killed'
        # synchronously and exits its run loop from there.
        if self.alive:
            self.status = "killed"
        self._probe()


# -- fixtures / helpers ------------------------------------------------------


def _record_log(monkeypatch):
    """Capture ``web_ui.backend.bridge.log(level, category, message, ...)``."""
    events = []

    def recorder(level, category, message, *args, **kwargs):
        events.append((level, category, message))

    monkeypatch.setattr(bridge_mod, "log", recorder)
    return events


@pytest.fixture(autouse=True)
def _clean_registry():
    """Drop registry entries created by the test (they are shared process-wide)."""
    with worker_module._registry_lock:
        preexisting = set(worker_module._worker_registry.keys())
    yield
    with worker_module._registry_lock:
        added = [k for k in worker_module._worker_registry.keys() if k not in preexisting]
        for key in added:
            worker_module._worker_registry.pop(key, None)


@pytest.fixture
def bridge(tmp_path):
    store = FileSystemSessionStore(
        sessions_dir=str(tmp_path / "sessions"),
        state_dir=str(tmp_path / "state"),
    )
    bridge = WebAgentBridge(event_callback=lambda e: None, session_store=store)
    bridge._session_id = SID
    return bridge


def _register(session_id, name, thread, instance_id=None):
    """Put *thread* in the real registry under the real key shapes.

    The registry is keyed ``(session_id, worker_name[, instance_id])``; both
    shapes occur in the wild, so the session filters have to handle both.
    """
    key = (session_id, name) if instance_id is None else (session_id, name, instance_id)
    with worker_module._registry_lock:
        worker_module._worker_registry[key] = thread
    return thread


# -- tests -------------------------------------------------------------------


def test_request_stop_winds_down_every_worker_of_the_session(bridge, monkeypatch):
    """Press Stop: every worker of THIS session is asked to wind down."""
    events = _record_log(monkeypatch)
    controller = _FakeController(busy=True)
    bridge._controller = controller
    w1 = _register(SID, "w1", _FakeWorker("w1"))
    w2 = _register(SID, "w2", _FakeWorker("w2"), instance_id=2)

    assert bridge.request_stop() is True

    for worker in (w1, w2):
        assert worker.coop_stop_calls == 1, (
            f"{worker.name} was NOT asked to wind down: Stop is the session's "
            "cooperative stop, so every worker of the session must get it once"
        )
        assert worker.status == "stopping", (
            f"{worker.name} did not enter 'stopping': got {worker.status!r}"
        )
        assert worker.kill_calls == 0, (
            f"{worker.name} was KILLED by the Stop button: a kill is the "
            "operator's abrupt abort, never the session's wind-down"
        )
        assert worker.stop_calls == 0, (
            f"{worker.name} was DETACHED by the Stop button: detach is the "
            "recoverable park, not the session's wind-down"
        )
    assert controller.halt_calls == 1, "the turn-level halt must still be requested"
    assert controller.stop_calls == 0, "Stop is turn-scoped: the controller must survive"
    assert not bridge._stop_event.is_set(), "Stop is turn-scoped: the bridge loop must survive"
    assert any("workers_wound_down=2" in message for _lvl, _cat, message in events), (
        f"the operator log must report how many workers were wound down: {events}"
    )


def test_request_stop_with_no_live_workers_is_a_no_op(bridge, monkeypatch):
    """Stop with nothing to wind down: no crash, no worker lever, turn half still runs.

    The session has a registry entry for ANOTHER session only, so
    ``_stop_session_workers()`` finds zero targets.  The worker half must be a
    clean no-op (reported as ``workers_wound_down=0``) while the turn half --
    the controller halt -- still happens.
    """
    events = _record_log(monkeypatch)
    controller = _FakeController(busy=True)
    bridge._controller = controller
    theirs = _register(OTHER_SID, "w-other", _FakeWorker("w-other"))

    assert bridge.request_stop() is True

    assert theirs.coop_stop_calls == 0, "another session's worker must stay untouched"
    assert theirs.kill_calls == 0 and theirs.stop_calls == 0
    assert theirs.status == "ready"
    assert controller.halt_calls == 1, "the turn half must run even with no workers"
    assert any("workers_wound_down=0" in message for _lvl, _cat, message in events), (
        f"the operator log must report zero workers wound down: {events}"
    )


def test_request_stop_sets_the_main_agent_turn_token(bridge, monkeypatch):
    """This is what actually unblocks a Worker join that is blocked right now."""
    _record_log(monkeypatch)
    controller = _FakeController(busy=True)
    bridge._controller = controller
    agent = _FakeAgent()
    bridge._agent = agent
    _register(SID, "w1", _FakeWorker("w1"))

    assert bridge.request_stop() is True

    event = agent._turn_cancel_event
    assert event.is_set(), (
        "the main agent's turn token must be set: a blocked Worker join polls it "
        "between 0.25 s slices and reports status='interrupted'"
    )
    assert event.reason == "stopped_by_operator"
    assert controller.halt_calls == 1


def test_request_stop_leaves_other_sessions_workers_alone(bridge, monkeypatch):
    """The wind-down is the SESSION's: another session's workers are untouched."""
    _record_log(monkeypatch)
    bridge._controller = _FakeController(busy=True)
    ours = _register(SID, "w1", _FakeWorker("w1"))
    theirs = _register(OTHER_SID, "w1", _FakeWorker("w1"))

    assert bridge.request_stop() is True

    assert ours.coop_stop_calls == 1 and ours.status == "stopping"
    assert theirs.coop_stop_calls == 0, (
        "a worker of ANOTHER session was asked to stop by this session's Stop"
    )
    assert theirs.kill_calls == 0 and theirs.stop_calls == 0
    assert theirs.status == "ready"


def test_request_stop_without_session_id_touches_nothing(bridge, monkeypatch):
    """Fail-closed: no session id means no session filter, so touch nothing."""
    _record_log(monkeypatch)
    controller = _FakeController(busy=True)
    bridge._controller = controller
    bridge._session_id = None
    w1 = _register(SID, "w1", _FakeWorker("w1"))

    assert bridge.request_stop() is True  # must not raise

    assert w1.coop_stop_calls == 0
    assert w1.kill_calls == 0 and w1.stop_calls == 0
    assert w1.status == "ready"
    assert controller.halt_calls == 1


def test_request_stop_winds_workers_down_outside_the_registry_lock(bridge, monkeypatch):
    """The wind-down call must run with ``_registry_lock`` FREE, or it deadlocks.

    A worker being wound down stops and removes its containers and unregisters
    itself -- both take the registry lock.  So the bridge collects its targets
    under the lock and calls them after releasing it; the probe records that the
    lock was free when the call ran.
    """
    _record_log(monkeypatch)
    bridge._controller = _FakeController(busy=True)
    w1 = _register(
        SID, "w1", _FakeWorker("w1", probe_lock=worker_module._registry_lock)
    )

    assert bridge.request_stop() is True

    assert w1.coop_stop_calls == 1
    assert w1.lock_free_during_worker_call is True, (
        "the cooperative-stop call ran while the registry lock was held: a real "
        "worker would deadlock tearing its containers down"
    )
    assert w1.kill_calls == 0


def test_request_stop_is_idempotent(bridge, monkeypatch):
    """Pressing Stop twice asks the workers to wind down twice -- and nothing else."""
    _record_log(monkeypatch)
    controller = _FakeController(busy=True)
    bridge._controller = controller
    w1 = _register(SID, "w1", _FakeWorker("w1"))

    assert bridge.request_stop() is True
    assert bridge.request_stop() is True

    assert controller.halt_calls == 2
    assert w1.coop_stop_calls == 2, "each press must ask again (a wind-down may be lost)"
    assert w1.kill_calls == 0 and w1.stop_calls == 0
    assert not bridge._stop_event.is_set()


def test_request_stop_legacy_no_controller_path_sets_stop_event(bridge, monkeypatch):
    """The legacy path still tears the loop down -- and still winds workers down."""
    events = _record_log(monkeypatch)
    bridge._controller = None
    w1 = _register(SID, "w1", _FakeWorker("w1"))

    assert bridge.request_stop() is True

    assert bridge._stop_event.is_set()
    # The teardown RELEASES any pause (``_paused_event`` is SET == paused).
    assert bridge._paused_event.is_set() is False
    # The worker half of Stop is not a controller-path privilege: the workers
    # are asked to wind down here too.
    assert w1.coop_stop_calls == 1 and w1.status == "stopping"
    assert w1.kill_calls == 0 and w1.stop_calls == 0
    assert any(
        level == "WARNING" and "no controller" in message
        for level, _cat, message in events
    ), events


def test_bridge_has_a_session_wide_worker_stop_helper():
    """The cooperative wind-down is a named, session-scoped helper -- not a kill."""
    assert hasattr(WebAgentBridge, "_stop_session_workers"), (
        "the session-wide cooperative wind-down helper is missing: Stop must "
        "reach the session's workers, and not through kill()/stop()"
    )
