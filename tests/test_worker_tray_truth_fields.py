"""Worker tray truth-field tests.

Verifies that ``WorkerThread`` publishes started_at / last_query_at /
paused_manually truth to ``status.json``: the thread stamps ``started_at``
at birth, ``last_query_at`` when a query is dequeued, and ``paused_manually``
exactly while the worker is manual-only paused
(``worker_query="manual_only"``), never for a plain pause.

The ``get_workers`` REST endpoint is deliberately untouched by tray
state — it returns raw worker templates without any runtime keys, so no
tray truth-field assertions live here for it.
"""

import asyncio
import json
import queue
import time
from datetime import datetime, timedelta, timezone

import pytest

# Containment-test parity imports (may be unused here).
from agent.events import EventBus, EventType, create_event  # noqa: F401
from tools.workspace import worker as worker_module
from tools.workspace.worker import Worker, WorkerThread
from tools.workspace.command_channel import write_command
from tools.workspace.worker_registry import WorkerRegistry
from web_ui.backend import workspace_routes

from tests.test_worker_sync_query_timeout_containment import _spawn_worker, _wait_until


@pytest.fixture(autouse=True)
def _registry_teardown():
    """Stop/join any worker threads this module's tests registered.

    run() does NOT unregister the thread — tests register manually and
    must pop their entries afterwards; stop/join any stragglers so
    nothing leaks into later tests.
    """
    keys_before = set(worker_module._worker_registry.keys())
    yield
    with worker_module._registry_lock:
        added = [k for k in worker_module._worker_registry.keys() if k not in keys_before]
        for k in added:
            t = worker_module._worker_registry.pop(k, None)
            if t is not None:
                try:
                    t.stop()
                except Exception:
                    pass
    for k in added:
        t = worker_module._worker_registry.get(k)
        if t is not None:
            t.join(timeout=5)


def _fake_tool_loop(self, query):
    """Fake ``_run_tool_loop``: instant JSON reply, no Agent required."""
    self._last_elapsed_val = 0.0
    return json.dumps({"response": "ok", "query": query})


def _read_status(tmp_path, name, session_id):
    """status.json of the worker this session really spawned.

    Built by ``WorkerRegistry.worker_dir`` — the one production builder — so the
    assertion cannot drift from the layout the thread writes to.  The session id
    MUST be the one passed to ``_spawn_worker``: workers are namespaced by
    session, so reading ``workers/<name>`` looks at a directory nothing writes.
    """
    path = WorkerRegistry.worker_dir(tmp_path, session_id, name) / "status.json"
    # run() flips status to "ready" BEFORE _write_status_file() lands the
    # file (atomic os.replace), so wait for existence instead of racing.
    assert _wait_until(lambda: path.exists()), f"status.json never appeared: {path}"
    return json.loads(path.read_text(encoding="utf-8"))


def test_started_at_set_when_worker_starts(tmp_path, monkeypatch):
    thread = _spawn_worker(tmp_path, monkeypatch, "w1", "sess-start")

    assert thread.started_at is not None
    started = datetime.fromisoformat(thread.started_at)
    age = (datetime.now(timezone.utc) - started).total_seconds()
    assert 0.0 <= age <= 60.0

    status = _read_status(tmp_path, "w1", "sess-start")
    assert status["started_at"] == thread.started_at
    assert status["last_query_at"] is None
    assert status["paused_manually"] is False


def test_last_query_at_updates_after_query(tmp_path, monkeypatch):
    thread = _spawn_worker(tmp_path, monkeypatch, "w1", "sess-q")
    monkeypatch.setattr(WorkerThread, "_run_tool_loop", _fake_tool_loop)
    thread._agent = object()  # skip real Agent construction in the busy path

    reply_q = queue.Queue()
    thread._input_queue.put(("q1", "hello", reply_q))
    envelope = json.loads(reply_q.get(timeout=10))
    assert envelope["query_id"] == "q1"

    first = thread.last_query_at
    assert first is not None
    assert datetime.fromisoformat(first) >= datetime.fromisoformat(thread.started_at)

    time.sleep(0.05)
    reply_q2 = queue.Queue()
    thread._input_queue.put(("q2", "again", reply_q2))
    envelope2 = json.loads(reply_q2.get(timeout=10))
    assert envelope2["query_id"] == "q2"

    second = thread.last_query_at
    assert second is not None
    assert datetime.fromisoformat(second) >= datetime.fromisoformat(first)

    status = _read_status(tmp_path, "w1", "sess-q")
    assert status["last_query_at"] == second


def test_paused_manually_true_only_for_manual_only_pause(tmp_path, monkeypatch):
    thread = _spawn_worker(tmp_path, monkeypatch, "w1", "sess-pm")
    thread._save_context = lambda: None

    def _status():
        path = WorkerRegistry.worker_dir(tmp_path, "sess-pm", "w1") / "status.json"
        # _wait_until does not swallow predicate exceptions: wait for the
        # file here (run() sets status="ready" before the atomic replace).
        assert _wait_until(lambda: path.exists()), f"status.json never appeared: {path}"
        return json.loads(path.read_text(encoding="utf-8"))

    assert _wait_until(lambda: _status()["paused_manually"] is False)

    # Plain pause (Pause All): NOT manual-only -> paused_manually False.
    tool = Worker(action="pause", worker_name="w1", worker_query="all", session_id="sess-pm")
    result = tool._action_pause([])
    assert result["manual_only"] is False
    assert _wait_until(lambda: thread.status == "paused")
    assert _wait_until(lambda: _status()["paused_manually"] is False)

    thread.resume()
    assert _wait_until(lambda: thread.status == "ready")
    assert _wait_until(lambda: _status()["paused_manually"] is False)

    # Manual-only pause: paused_manually True exactly while paused.
    tool2 = Worker(
        action="pause",
        worker_name="w1",
        worker_query="manual_only",
        session_id="sess-pm",
    )
    result2 = tool2._action_pause([])
    assert result2["manual_only"] is True
    assert _wait_until(lambda: thread.status == "paused")
    assert thread._manual_only_pause is True
    assert _wait_until(lambda: _status()["paused_manually"] is True)

    thread.resume()
    assert _wait_until(lambda: thread.status == "ready")
    assert _wait_until(lambda: _status()["paused_manually"] is False)


def test_a_stale_resume_command_cannot_clear_the_manual_only_latch(tmp_path, monkeypatch):
    """The operator latch must not depend on WHEN the run loop happens to poll.

    A plain-pause cycle leaves ``"resume"`` in command.json.  The ``pause``
    TOOL action decides on the operator latch and the worker writes its own
    ``"pause"`` command afterwards, so the channel still held that stale resume
    while the latch was already visible.  One ``_poll_command()`` in that window
    ran the channel ``resume`` branch -> ``_release_manual_only_pause()`` and
    wiped the latch: the worker then parked with ``status == "paused"`` and
    ``_manual_only_pause`` False (the CI failure this pins).

    The interleaving is PLANTED, not raced for: the poll is driven at exactly
    the adversarial point -- after the tool's decision, before ``pause()`` --
    so this is a deterministic invariant, not another timing test.
    """
    thread = _spawn_worker(tmp_path, monkeypatch, "w1", "sess-pm-stale")
    thread._save_context = lambda: None
    worker_dir = WorkerRegistry.worker_dir(tmp_path, "sess-pm-stale", "w1")
    assert _wait_until(lambda: (worker_dir / "status.json").exists())

    # The bad state, deliberately planted: the channel still holds the resume a
    # previous plain-pause cycle wrote.
    write_command(
        worker_dir, "resume", thread._fence(),
        control_seq=thread._next_control_seq(),
    )

    real_pause = thread.pause

    def _pause_after_one_poll(*args, **kwargs):
        # Exactly what the run loop does on every iteration while unparked.
        thread._poll_command()
        return real_pause(*args, **kwargs)

    monkeypatch.setattr(thread, "pause", _pause_after_one_poll)

    tool = Worker(
        action="pause",
        worker_name="w1",
        worker_query="manual_only",
        session_id="sess-pm-stale",
    )
    result = tool._action_pause([])
    assert result["manual_only"] is True
    # The poll above must not have been able to clear what the operator asked for.
    assert thread._manual_only_pause is True
    # ... and the command the worker actually wrote is the pause, so a later
    # poll agrees with the latch instead of undoing it.
    thread._poll_command()
    assert thread._manual_only_pause is True
    assert _wait_until(lambda: thread.status == "paused")


def test_get_workers_returns_templates_without_tray_fields(tmp_path, monkeypatch):
    def _use_tmp_workspace(monkeypatch, tmp_path):
        monkeypatch.setattr(workspace_routes, "_workspace_dir", lambda ws_id: tmp_path)
        monkeypatch.setattr(workspace_routes, "ensure_workspace_dirs", lambda ws_id: None)

    def _write_json(path, obj):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(obj), encoding="utf-8")

    _use_tmp_workspace(monkeypatch, tmp_path)
    _write_json(tmp_path / "workers.json", [{"name": "w1"}, {"name": "w2"}, {"name": "w3"}])

    now = datetime.now(timezone.utc)
    # Legacy layout: workers/w1/status.json (no session scope).
    _write_json(
        tmp_path / "workers" / "w1" / "status.json",
        {
            "runtime_status": "ready",
            "current_task": None,
            "last_heartbeat": now.isoformat(),
            "error": None,
            "session_id": None,
            "current_context_tokens": 10,
            "max_context_tokens": 4000,
            "started_at": (now - timedelta(minutes=10)).isoformat(),
            "last_query_at": (now - timedelta(minutes=1)).isoformat(),
            "paused_manually": True,
        },
    )
    # Session-scoped layout: workers/sess-a/w2/status.json.
    _write_json(
        tmp_path / "workers" / "sess-a" / "w2" / "status.json",
        {
            "runtime_status": "busy",
            "current_task": "working",
            "last_heartbeat": now.isoformat(),
            "error": None,
            "session_id": "sess-a",
            "current_context_tokens": 20,
            "max_context_tokens": 4000,
            "started_at": (now - timedelta(hours=1)).isoformat(),
            "last_query_at": (now - timedelta(minutes=5)).isoformat(),
            "paused_manually": False,
        },
    )
    # w3 deliberately has no status.json -> all three fields None.

    result = asyncio.run(workspace_routes.get_workers("ws-1"))
    # get_workers is TEMPLATES-ONLY: entries are the raw workers.json
    # entries verbatim, and no runtime/tray state key is ever merged in,
    # even when a status.json exists on disk for that worker.
    assert len(result) == 3
    by_name = {e["name"]: e for e in result}
    assert by_name == {c["name"]: c for c in [
        {"name": "w1"}, {"name": "w2"}, {"name": "w3"},
    ]}

    runtime_keys = (
        "started_at",
        "last_query_at",
        "paused_manually",
        "runtime_status",
        "instance_id",
        "instance_label",
        "has_persisted_context",
    )
    for entry in result:
        for key in runtime_keys:
            assert key not in entry, f"{key} leaked into template: {entry}"


def test_parked_worker_can_never_report_ready(tmp_path, monkeypatch):
    """A worker that HOLDS the park must never publish ``status == "ready"``.

    ``status == "paused"`` used to be written only at park ENTRY -- the outer
    loop's ``_PARK_SENTINEL`` branch and its after-turn twin -- i.e. on an EDGE.
    The park itself is a LEVEL (``_park_event``), so a ``pause()`` that re-sets
    the level while the EXITING park hold is still unwinding produces no edge at
    all: the worker stays parked with ``status == "ready"`` for as long as the
    park lasts, and the tray shows a paused worker as ready.

    The interleaving is PLANTED, not raced for.  The input queue is drained
    first, so no wake-up marker can ever arrive to manufacture that edge, and
    then the losing state is written directly.  Only a level-driven re-assert
    can heal it.
    """
    thread = _spawn_worker(tmp_path, monkeypatch, "w1", "sess-park")
    assert _wait_until(lambda: thread.status == "ready")

    # Park it, and let the park settle (status is written at park ENTRY).
    thread.pause()
    assert _wait_until(lambda: thread.status == "paused"), (
        f"pause() never parked the worker (status={thread.status!r})"
    )

    # Drain EVERY queued wake-up marker: from here on no edge can arrive, so a
    # status that is only repaired at park entry can never be repaired at all.
    while True:
        try:
            thread._input_queue.get_nowait()
        except queue.Empty:
            break

    # The losing interleaving, written directly: park level SET, resume flag
    # CLEAR, status left at "ready" -- exactly what the park exit leaves behind
    # when a pause re-sets the level before the hold re-tests its condition.
    # The planted "ready" is deliberately NOT asserted: the worker is free to
    # heal it at any instant after this line, and asserting it would race.
    thread.status = "ready"
    thread._park_event.set()
    thread._resume_event.clear()
    assert thread._park_event.is_set(), "the planted park level did not stick"

    # The invariant: a worker holding the park converges on "paused" with NO
    # further edge required.
    assert _wait_until(lambda: thread.status == "paused", timeout=5.0), (
        "parked-but-ready divergence: _park_event is set but status stayed "
        f"{thread.status!r} (expected 'paused') with no wake-up marker queued"
    )

    # ... and the mirror the tray reads must agree.
    path = WorkerRegistry.worker_dir(tmp_path, "sess-park", "w1") / "status.json"

    def _mirror_status():
        return json.loads(path.read_text(encoding="utf-8"))["runtime_status"]

    assert _wait_until(lambda: _mirror_status() == "paused", timeout=5.0), (
        f"status.json still reports {_mirror_status()!r} while the worker is parked"
    )
    # Nothing resumed it: the worker must still be parked.
    assert thread._park_event.is_set(), "the worker left the park during the repair"

