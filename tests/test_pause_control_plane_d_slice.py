"""D slice: a PAUSED worker's query timeout must abandon, never stop.

Two receipts, one defect.

``Worker._action_query`` answers a ``TimeoutError`` from ``send_query`` by
killing the worker, reclaiming its containers and waiting for its exit.  That
reflex is right for a HUNG worker and wrong for a PARKED one: a paused worker
cannot answer by design, so the deadline elapsing says nothing about its
health, and stopping it destroys exactly the state the operator asked for
(the park, the manual-only latch, the reading-mode restriction).

* ``test_d1_*`` -- the parked worker is ABANDONED: no kill, no container
  reclaim, no exit wait, still registered and still alive.
* ``test_d3_*`` -- permanent record of the bug the first draft of that guard
  carried.  ``_action_query`` lives on the ``Worker`` TOOL (a ``ToolBase``),
  while ``_park_event`` exists only on ``WorkerThread``, so a guard written as
  ``self._park_event`` raised ``AttributeError`` from inside the
  ``except TimeoutError`` handler and swallowed the verdict it was added to
  produce.  The signal must be read off the RESOLVED thread, and its absence
  must degrade to the status check instead of raising.

Docker-free: containers are stubbed at the thread seam, nothing is executed.
"""

_WS = "ws-test"

import threading
import time

import pytest

from tools.workspace import worker as worker_module
from tools.workspace.worker import Worker, WorkerThread

_SESSION = "sess-d-slice"
_WORKER = "w-d-slice"


class _FakeContext:
    """Minimal WorkerContext stand-in: ``run()`` reads ``user_history``,
    calls ``compact_after_summary()`` and ``estimated_context_tokens()``."""

    def __init__(self):
        self.user_history = [{"role": "system", "content": "test worker"}]

    def compact_after_summary(self):
        pass

    def estimated_context_tokens(self):
        return 10

    def to_persistable_dict(self):
        return {"user_history": self.user_history}


def _wait_until(predicate, timeout=10.0, interval=0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


def _spawn_worker(tmp_path, monkeypatch, name):
    monkeypatch.setattr(WorkerThread, "_load_context", lambda self: _FakeContext())
    monkeypatch.setattr(WorkerThread, "_save_context", lambda self: None)
    monkeypatch.setattr(WorkerThread, "_heartbeat_tick", lambda self: None)
    thread = WorkerThread(workspace_id=_WS, 
        name=name,
        definition={"name": name, "system_prompt": "You are a test worker."},
        agent_config={},
        workspace_dir=tmp_path,
        session_id=_SESSION,
        container_manager=None,
        max_container_count=4,
        max_token_usage=None,
        max_runtime_s=None,
    )
    with worker_module._registry_lock:
        worker_module._worker_registry[(_SESSION, name, 1, _WS)] = thread
    thread.start()
    assert _wait_until(lambda: thread.status == "ready"), (
        f"worker {name!r} did not reach ready "
        f"(status={thread.status}, error={thread.error})"
    )
    return thread


@pytest.fixture(autouse=True)
def _registry_teardown():
    """``run()`` does not unregister the thread: pop what this module added,
    then kill() (NOT ``stop()``, which only parks) and join the stragglers."""
    with worker_module._registry_lock:
        preexisting = set(worker_module._worker_registry.keys())
    yield
    with worker_module._registry_lock:
        added = [k for k in worker_module._worker_registry.keys() if k not in preexisting]
        threads = [worker_module._worker_registry.pop(k, None) for k in added]
    for t in [t for t in threads if t is not None]:
        try:
            t.kill()
        except Exception:
            pass
        t.join(timeout=10.0)


def _raise_timeout(query, timeout=300.0):
    raise TimeoutError(f"Worker '{_WORKER}' did not respond within {timeout}s")


def test_d1_paused_query_timeout_abandons_and_never_stops(tmp_path, monkeypatch):
    """A parked worker that misses the deadline is ABANDONED, not stopped."""
    thread = _spawn_worker(tmp_path, monkeypatch, _WORKER)

    kills = []
    reclaims = []
    exit_waits = []

    real_kill = thread.kill

    def _spy_kill():
        kills.append(True)
        return real_kill()

    thread.kill = _spy_kill
    thread._cleanup_worker_containers = lambda: reclaims.append(True)
    thread.send_query = _raise_timeout

    # PAUSED MID-TOOL -- the only shape that can reach the deadline while parked:
    # ``pause()`` sets the signal synchronously and the run loop only flips the
    # STATUS at its next boundary, so a query already in flight keeps running
    # here.  The two settled shapes never get this far: a manual-only pause
    # refuses the query up front ("Worker is manually paused") and a settled
    # plain pause is auto-resumed by the query itself.
    thread._pause_event.set()
    assert thread.status == "ready"

    tool = Worker(
        action="query", worker_name=_WORKER, worker_query="hi", session_id=_SESSION
    )
    tool._wait_for_worker_exit = lambda t: exit_waits.append(True) or True

    envelope = tool._action_query([])

    assert isinstance(envelope, dict), envelope
    assert envelope.get("dispatch") == "abandoned", envelope
    assert "not stopped" in envelope.get("note", ""), envelope
    # The whole stop reflex is skipped -- kill, reclaim and the bounded exit wait.
    assert kills == [], "a paused worker must never be killed on a query timeout"
    assert reclaims == [], "a paused worker's containers must not be reclaimed"
    assert exit_waits == [], "a paused worker must not be waited on for exit"
    # Still parked, still live, still dispatchable once resumed.
    assert not thread._stop_event.is_set()
    assert thread.is_alive()
    with worker_module._registry_lock:
        assert worker_module._worker_registry.get((_SESSION, _WORKER, 1, _WS)) is thread


def test_d3_timeout_guard_reads_the_resolved_thread(tmp_path, monkeypatch):
    """The guard must never read ``self._pause_event`` off the Worker TOOL."""
    # The trap, recorded: ``Worker`` is the tool.  It has no park event, so the
    # original ``self._park_event`` draft raised AttributeError inside
    # ``except TimeoutError`` -- exactly where a verdict was needed.
    assert not hasattr(Worker, "_pause_event"), (
        "Worker is the TOOL (ToolBase); _pause_event lives on WorkerThread only, "
        "so the query-timeout guard must read it from the resolved thread"
    )

    # The trap, deterministically: the draft's expression, evaluated on the
    # tool, raises -- so a guard written that way can never return a verdict.
    tool = Worker(
        action="query", worker_name=_WORKER, worker_query="hi", session_id=_SESSION
    )
    assert not hasattr(tool, "_pause_event")
    with pytest.raises(AttributeError):
        tool._pause_event

    # The only object that DOES carry the signal is the resolved thread, so the
    # verdict must come from there. Status stays "ready" (the pause landed at
    # the event, the run loop has not reached a boundary): the abandonment can
    # only be explained by the thread's park signal, never by the tool.
    thread = _spawn_worker(tmp_path, monkeypatch, _WORKER)
    assert isinstance(thread._pause_event, type(threading.Event()))
    thread._pause_event.set()
    thread.send_query = _raise_timeout

    envelope = tool._action_query([])

    assert isinstance(envelope, dict), envelope
    assert envelope.get("dispatch") == "abandoned", envelope
    assert not thread._stop_event.is_set()
    assert thread.is_alive()
