"""The Pause button's answer must be the pause's FATE, not an assumption.

Measured defect at HEAD cab863b6: ``WebAgentBridge.pause()`` -- the path behind
the WS ``pause_session`` command, i.e. the Pause button -- returns ``None``.
It increments ``workers_paused`` for every registry entry it merely *tried*,
even when ``WorkerThread.pause()`` answered ``False`` (dead body, or a stop
already latched) and even when the call raised, and it then records ledger
``outcome="applied"``.  ``server.py`` answers
``{"type": "status_message", "text": "\u23f8 Pausing\u2026"}`` unconditionally.  So an
operator pressing Pause on a worker that cannot be paused is told it happened.

The contract pinned here:

* ``Bridge.pause()`` returns the delivery outcome instead of ``None``;
* a refusing or raising worker is reported REFUSED and is never counted as
  paused;
* a session with nothing live answers ``no-live-instance`` -- not delivered;
* the WS status text is derived from that outcome (and the idle receipt stays
  the pinned ``"\u23f8 Pausing\u2026"``, see
  tests/integration/test_state_transitions.py::test_ws_pause_session_status_only);
* the in-process runtime handle does not answer ``True`` for a worker that
  said ``False``.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

import web_ui.backend.bridge as bridge_mod
from tools.workspace import worker_runtime as runtime_mod
from tools.workspace import worker_thread as thread_mod
from web_ui.backend.bridge import WebAgentBridge

_SESSION = "sess-pause-honest"


class _FakeThread:
    """A registry entry: ``pause(manual_only=...)`` with a chosen verdict."""

    def __init__(self, name, verdict=True):
        self.name = name
        self.verdict = verdict
        self.pause_calls = 0
        self.manual_only = None

    def pause(self, manual_only=False):
        self.pause_calls += 1
        self.manual_only = manual_only
        if isinstance(self.verdict, Exception):
            raise self.verdict
        return self.verdict


class _FakeController:
    def __init__(self):
        self.pause_calls = 0

    def pause(self):
        self.pause_calls += 1


@pytest.fixture
def registry():
    """Add entries to the REAL worker registry and take them out again."""
    added = []

    def _add(name, verdict, instance_id=1):
        thread = _FakeThread(name, verdict)
        key = (_SESSION, name, instance_id)
        with thread_mod._registry_lock:
            thread_mod._worker_registry[key] = thread
        added.append(key)
        return thread

    yield _add
    with thread_mod._registry_lock:
        for key in added:
            thread_mod._worker_registry.pop(key, None)


@pytest.fixture
def ledger(monkeypatch):
    """Capture the audit ledger instead of writing it."""
    records = []

    def _record(verb, **kwargs):
        records.append((verb, kwargs))

    monkeypatch.setattr(bridge_mod, "record", _record, raising=False)
    return records


@pytest.fixture
def bridge(ledger):
    b = WebAgentBridge(event_callback=lambda e: None)
    b._session_id = _SESSION
    b._workspace_id = None
    b._workspace_path = None
    b._controller = _FakeController()
    try:
        yield b
    finally:
        b._controller = None
        b._paused_event.clear()


def test_bridge_pause_reports_the_real_outcome(bridge, registry, ledger):
    """(a) one live worker takes it, one refuses, one raises -> one paused."""
    live = registry("w-live", True)
    dead = registry("w-dead", False)
    boom = registry("w-boom", RuntimeError("worker is gone"))

    outcome = bridge.pause()

    assert outcome is not None, (
        "Bridge.pause() must return the delivery outcome; returning None is "
        "what let server.py answer '\u23f8 Pausing\u2026' unconditionally"
    )
    assert outcome.status == "acknowledged", outcome
    assert outcome.delivered is True
    assert [r.worker_name for r in outcome.workers_paused] == ["w-live"], outcome
    assert sorted(r.worker_name for r in outcome.workers_refused) == ["w-boom", "w-dead"], outcome
    assert live.pause_calls == 1 and live.manual_only is True
    assert dead.pause_calls == 1
    assert boom.pause_calls == 1

    # The ledger must record the fate, not a blanket "applied".
    verb, kwargs = [r for r in ledger if r[0] == "pause"][-1]
    assert kwargs["outcome"] == "applied", kwargs
    assert kwargs["extra"]["workers_paused"] == 1, kwargs


def test_bridge_pause_with_only_refusals_is_refused_not_applied(bridge, registry, ledger):
    """(b) nothing took the verb -> REFUSED, and the ledger must not say applied."""
    registry("w-dead-a", False)
    registry("w-dead-b", RuntimeError("latched"))

    outcome = bridge.pause()

    assert outcome is not None, "Bridge.pause() must return the delivery outcome"
    assert outcome.status == "refused", outcome
    assert outcome.delivered is False
    assert outcome.workers_paused == (), outcome

    verb, kwargs = [r for r in ledger if r[0] == "pause"][-1]
    assert kwargs["outcome"] != "applied", (
        f"a pause that nothing accepted must not be recorded as applied: {kwargs!r}"
    )


def test_bridge_pause_with_no_live_instance_is_not_delivered(bridge, ledger):
    """(c) idle session -> no-live-instance, nothing counted, still a receipt."""
    bridge._controller = None
    bridge._running = False

    outcome = bridge.pause()

    assert outcome is not None, "Bridge.pause() must return the delivery outcome"
    assert outcome.status == "no-live-instance", outcome
    assert outcome.delivered is False
    assert outcome.workers_paused == (), outcome


def test_pause_status_text_is_derived_from_the_outcome():
    """(d) the WS text must follow the outcome; the idle receipt is pinned."""
    from tools.workspace.pause_delivery import (
        ACKNOWLEDGED,
        NO_LIVE_INSTANCE,
        QUEUED,
        REFUSED,
        PauseOutcome,
        PauseReceipt,
        pause_status_text,
    )

    ok = PauseOutcome(
        status=ACKNOWLEDGED,
        in_process=True,
        workers_paused=(PauseReceipt("w1", 1, True),),
    )
    queued = PauseOutcome(status=QUEUED, detail="command channel")
    refused = PauseOutcome(
        status=REFUSED,
        workers_refused=(PauseReceipt("w1", 1, False, "worker is no longer live"),),
    )
    idle = PauseOutcome(status=NO_LIVE_INSTANCE, detail="not_running")

    texts = {
        ACKNOWLEDGED: pause_status_text(ok),
        QUEUED: pause_status_text(queued),
        REFUSED: pause_status_text(refused),
        NO_LIVE_INSTANCE: pause_status_text(idle),
    }
    # Pinned: an idle session's receipt is unchanged.
    assert texts[NO_LIVE_INSTANCE] == "\u23f8 Pausing\u2026", texts
    # Everything else says what actually happened.
    assert texts[ACKNOWLEDGED] != "\u23f8 Pausing\u2026", texts
    assert "1" in texts[ACKNOWLEDGED]
    assert texts[REFUSED] != "\u23f8 Pausing\u2026", texts
    assert "refused" in texts[REFUSED].lower(), texts
    assert texts[QUEUED] != texts[ACKNOWLEDGED], texts


def test_runtime_inproc_pause_returns_the_worker_verdict():
    """(e) in-process runtime must not answer True for a worker that said False."""
    runtime = object.__new__(runtime_mod.WorkerRuntimeHandle)
    runtime._mode = runtime_mod.MODE_THREAD
    runtime._worker = _FakeThread("w1", False)
    runtime._assert_current = lambda: None

    assert runtime.pause() is False, (
        "WorkerRuntime.pause() (in-process) returned True for a worker whose "
        "own pause() answered False -- the verdict must be the worker's"
    )

    runtime._worker = _FakeThread("w1", True)
    assert runtime.pause() is True
