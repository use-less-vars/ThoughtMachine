"""D12/D10: a spawn must REPLACE a dead instance, never reuse its corpse.

A killed (or errored / completed) instance whose thread has not exited yet is
still ``worker_is_live``.  ``_action_spawn``'s pool selection used
``worker_is_live`` alone, so such an instance stayed a REUSE candidate: the spawn
delivered its query to a body that answers nothing and handed the caller back
``spawned: False`` + ``status: killed`` -- a runtime loss the caller could only
clear by stopping and re-spawning the worker by hand.

The contract these tests pin:

  1. an END-state instance is never a reuse target -- the spawn allocates a
     FRESH generation and starts it;
  2. a genuinely live instance is still reused (no generation churn): same
     instance id, no construction, no dispatch;
  3. an instance that fails liveness and is not terminal is not reused either,
     and its still-registered id is not handed to the replacement while a live
     body holds it.

Non-vacuousness: with ``_TERMINAL_WORKER_STATUSES`` emptied the ``live_same``
filter and the ``live_any`` id set become the same list again, i.e. EXACTLY the
pre-fix pool selection (``max(live_same) + 1``).  ``_prefix_ids`` below builds
that state on demand, so the pre-fix outcome of every case is reproducible in
the same run (see ``test_pre_fix_pool_selection_reuses_the_killed_instance``).

Hermetic: the REAL ``_action_spawn`` runs, with the workspace lookup, the thread
constructor, the container manager and the frame sink stubbed -- no thread is
constructed for real, no child is forked, no Docker, no sleeps.

Run:  python3 -m pytest tests/test_spawn_replaces_dead_instance.py -q
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import tools.workspace.worker as worker_module  # noqa: E402
import tools.workspace.worker_runtime as worker_runtime_module  # noqa: E402
import tools.workspace.worker_thread as wt  # noqa: E402
from tools.workspace.worker_registry import WorkerRegistry  # noqa: E402
from tools.workspace.worker_runtime import MODE_THREAD, worker_is_live  # noqa: E402

SESSION = "sess-d12"
WORKER = "w1"
WS_ID = "ws-d12"


class _NullBus:
    def subscribe(self, *a, **k):
        return None

    def publish(self, *a, **k):
        return None


class _FakeHandle:
    def __init__(self, alive=True, mode=MODE_THREAD):
        self.alive = alive
        self.mode = mode


class _FakeThread:
    """A registry entry double: no auto-created attributes, no real thread."""

    def __init__(self, *, alive=True, status="ready", instance_id=1):
        self._alive = alive
        self.status = status
        self.instance_id = instance_id
        self.instance_label = f"{WORKER}#{instance_id}"
        self._runtime_mode = MODE_THREAD
        self._stop_event = None
        self._worker_ctx = None

    def is_alive(self):
        return self._alive


class _SpawnedThreadDouble:
    """Stands in for the ``WorkerThread`` a fresh spawn would construct."""

    def __init__(self, **kwargs):
        self.spawn_kwargs = dict(kwargs)
        self.status = "ready"
        self.instance_id = kwargs.get("instance_id")
        self.instance_label = f"{WORKER}#{self.instance_id}"
        self._runtime_mode = MODE_THREAD
        self._worker_ctx = None
        self._generation = None
        self._stop_event = None
        self._initial_context = None
        self.started = False

    def is_alive(self):
        return True

    def start(self):
        self.started = True

    def _save_context(self):
        return None

    def _load_context(self):
        return None


def _definition(name=WORKER):
    return {"name": name, "system_prompt": "You are a test worker."}


def _registry():
    return WorkerRegistry.get_instance()


def _seed(entries):
    """Install *entries* (``{instance_id: thread}``) for the test worker."""
    registry = _registry()
    with wt._registry_lock:
        registry._worker_registry.clear()
        for iid, thread in entries.items():
            registry._worker_registry[(SESSION, WORKER, int(iid))] = thread


def _keys():
    with wt._registry_lock:
        return dict(_registry()._worker_registry)


@pytest.fixture(autouse=True)
def _hermetic_spawn(tmp_path, monkeypatch):
    """Patch everything ``_action_spawn`` would touch outside the registry."""
    registry = _registry()
    with wt._registry_lock:
        old = dict(registry._worker_registry)
        registry._worker_registry.clear()
    try:
        monkeypatch.setattr(wt, "_workspace_dir", lambda *a, **k: Path(tmp_path))
        monkeypatch.setattr(wt, "WorkerThread", _SpawnedThreadDouble)
        monkeypatch.setattr(worker_module, "WorkerThread", _SpawnedThreadDouble,
                            raising=False)
        monkeypatch.setattr(wt, "_CM", None, raising=False)
        monkeypatch.setattr(
            worker_runtime_module,
            "attach_thread_frame_sink",
            lambda worker: _FakeHandle(alive=True),
        )
        yield
    finally:
        with wt._registry_lock:
            registry._worker_registry.clear()
            registry._worker_registry.update(old)


def _spawn(**fields):
    tool = wt.Worker(
        action="spawn", worker_name=WORKER, session_id=SESSION, **fields
    )
    return tool._action_spawn(workers=[_definition()], ws_id=WS_ID)


def _new_entries(old_entries):
    """Registry entries that are NOT the objects passed in."""
    old = {id(t) for t in old_entries.values()}
    return {k: v for k, v in _keys().items() if id(v) not in old}


# ── Case 1: END-state instance ─ it is REPLACED, never reused ───────────────


def test_spawn_replaces_a_killed_instance_with_a_fresh_generation():
    killed = _FakeThread(alive=True, status="killed", instance_id=1)
    _seed({1: killed})
    # The shape of the bug: the corpse is still "live" by the body predicate.
    assert worker_is_live(killed) is True

    result = _spawn()

    # It must NOT be the reuse envelope ("spawned: False" + the killed status).
    assert result.get("spawned") is not False, result
    assert result.get("status") != "killed", result
    assert result.get("instance_id") == 2, result
    # And a fresh generation really was registered beside the corpse.
    fresh = _new_entries({1: killed})
    assert fresh, f"no new generation registered: {_keys()!r}"
    (key, new_thread), = fresh.items()
    assert key[2] == 2
    assert not isinstance(new_thread, _FakeThread)
    # The killed entry was left registered (it is not ours to unregister).
    assert _keys()[(SESSION, WORKER, 1)] is killed


def test_spawn_replaces_an_errored_instance_too():
    errored = _FakeThread(alive=True, status="error", instance_id=1)
    _seed({1: errored})

    result = _spawn()

    assert result.get("spawned") is not False, result
    assert result.get("status") != "error", result
    assert result.get("instance_id") == 2, result


# ── Case 2: a LIVE instance is still reused (no generation churn) ───────────


def test_spawn_reuses_a_live_instance():
    live = _FakeThread(alive=True, status="ready", instance_id=1)
    _seed({1: live})

    result = _spawn()

    assert result.get("spawned") is False, result
    assert result.get("instance_id") == 1, result
    assert "reusing" in str(result.get("message", "")).lower()
    # No second generation, and the incumbent is still the registry's value.
    assert _new_entries({1: live}) == {}
    assert _keys()[(SESSION, WORKER, 1)] is live


# ── Case 3: fails liveness, not terminal ─ not reused either ───────────────


def test_dead_non_terminal_instance_is_not_reused():
    dead = _FakeThread(alive=False, status="ready", instance_id=1)
    _seed({1: dead})
    assert worker_is_live(dead) is False

    result = _spawn()

    # Not reused: the envelope is not the continue-existing one ...
    assert result.get("spawned") is not False, result
    # ... and a new body was registered over the dead entry (adoption path).
    assert _keys()[(SESSION, WORKER, 1)] is not dead
    assert not isinstance(_keys()[(SESSION, WORKER, 1)], _FakeThread)


def test_dead_id_is_not_handed_out_while_a_live_body_holds_one():
    """A live END-state body keeps its id; the replacement must not collide."""
    killed = _FakeThread(alive=True, status="killed", instance_id=1)
    dead = _FakeThread(alive=False, status="ready", instance_id=2)
    _seed({1: killed, 2: dead})

    result = _spawn()

    assert result.get("spawned") is not False, result
    # The killed id is NOT reused (its body is still live); the dead id IS
    # adopted, which is the documented spawn-after-crash path.
    assert result.get("instance_id") == 2, result
    assert not isinstance(_keys()[(SESSION, WORKER, 2)], _FakeThread)
    assert _keys()[(SESSION, WORKER, 1)] is killed


# ── The discriminator: the SAME call under the PRE-FIX pool selection ──────


def test_pre_fix_pool_selection_reuses_the_killed_instance(monkeypatch):
    """Emptying the END-state set restores the pre-fix selection exactly.

    Then ``live_same`` and ``live_any`` hold the same entries and the fresh id
    is allocated from the same list, so this is the code before the fix.  It
    reuses the corpse -- which is why case 1 is non-vacuous: the fix is what
    turns this envelope into a fresh generation.
    """
    monkeypatch.setattr(wt, "_TERMINAL_WORKER_STATUSES", frozenset())

    killed = _FakeThread(alive=True, status="killed", instance_id=1)
    _seed({1: killed})

    result = _spawn()

    assert result.get("spawned") is False, result
    assert result.get("instance_id") == 1, result
    assert _new_entries({1: killed}) == {}
