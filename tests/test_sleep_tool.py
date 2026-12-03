# tests/test_sleep_tool.py
"""Tests for the interruptible ``sleep`` tool (P0 proof for per-session tools).

The property under test is interruptibility, not sleeping: a tool that blocks
for 300 s must still return within a slice of the cancellation signal.  Every
test keeps real wall time tiny (largest single sleep is 0.3 s).

Cancellation is thread-scoped (``bind_turn_cancel``) as of W7,
so the autouse fixture resets it around each test.
"""

import json
import queue
import threading
import time

import pytest
from pydantic import ValidationError

from tools.sleep_tool import (
    MAX_SECONDS,
    Sleep,
    bind_turn_cancel,
    interrupt,
    is_interrupted,
    reset,
    unbind,
)


@pytest.fixture(autouse=True)
def _clean_interrupt():
    reset()
    yield
    reset()


def _run(**kwargs):
    return json.loads(Sleep(**kwargs).execute())


def test_registered_in_tool_registry():
    from tools import get_tool_class

    assert get_tool_class("Sleep") is Sleep


def test_full_sleep_reports_not_interrupted():
    out = _run(seconds=0.3, reason="waiting for CI")
    assert out["ok"] is True
    assert out["interrupted"] is False
    assert out["requested_seconds"] == 0.3
    assert out["elapsed_seconds"] >= 0.3
    assert out["reason"] == "waiting for CI"
    assert "error" not in out


def test_interrupt_mid_sleep_returns_promptly():
    # Thread-scoped token: the SLEEPER binds its own event and the canceller
    # sets exactly that event -- which is what kill()/detach() now do.
    token = threading.Event()

    def _fire():
        time.sleep(0.2)
        token.set()

    thread = threading.Thread(target=_fire)
    thread.start()
    bind_turn_cancel(token)
    try:
        started = time.monotonic()
        out = _run(seconds=5.0, reason="long wait")
        wall = time.monotonic() - started
    finally:
        unbind()
    thread.join()

    assert out["ok"] is False
    assert out["interrupted"] is True
    assert out["reason"] == "turn_cancelled"
    assert out["requested_reason"] == "long wait"
    assert out["elapsed_seconds"] < 5.0
    assert wall < 2.0, f"interrupt took {wall:.2f}s -- not prompt"


def test_over_cap_is_refused_not_clamped():
    out = _run(seconds=MAX_SECONDS + 1)
    assert out["ok"] is False
    assert out["interrupted"] is False
    assert "300" in out["error"]
    assert out["requested_seconds"] == MAX_SECONDS + 1


@pytest.mark.parametrize("bad", [0, -1, -0.5])
def test_non_positive_seconds_refused(bad):
    out = _run(seconds=bad)
    assert out["ok"] is False
    assert out["interrupted"] is False
    assert "> 0" in out["error"]


def test_non_finite_seconds_refused():
    out = _run(seconds=float("inf"))
    assert out["ok"] is False
    assert out["interrupted"] is False


def test_non_numeric_seconds_rejected_by_schema():
    with pytest.raises(ValidationError):
        Sleep(seconds="soon")


def test_reset_clears_pending_interrupt():
    interrupt("stale")
    assert is_interrupted() is True
    reset()
    assert is_interrupted() is False
    # A stale interrupt must not abort a later, unrelated call.
    out = _run(seconds=0.15)
    assert out["interrupted"] is False


# ── W7: per-worker, turn-scoped cancellation ────────────────────────────────


def _make_stub_worker(tmp_path):
    """A ``WorkerThread`` with only the attributes detach() touches.

    ``detach()`` writes a FENCED stop command, so the stub needs the identity a
    real incarnation has.  ``_fence()`` (worker_thread.py:2771-2792) reads
    ``session_id`` / ``worker_name`` / ``instance_id`` / ``_fence_epoch``, so
    the stub sets the SAME two numbers ``__init__`` sets and keeps them
    DISTINCT:

    * ``_generation`` (worker_thread.py:1564) -- the journal generation, which
      advances per incarnation;
    * ``_fence_epoch`` (worker_thread.py:1572-1574) -- the supervisor-handed
      epoch, fixed for the lifetime of the conversation.

    The values differ (1 vs 3) on purpose: the asserted ``epoch`` below is 3,
    so the test fails if ``_fence()`` ever reverts to reading the moving
    ``_generation`` instead of the fixed ``_fence_epoch``.
    """
    from tools.workspace.worker_thread import WorkerThread

    worker = WorkerThread.__new__(WorkerThread)
    worker.session_id = "sess-stub"
    worker.worker_name = "stub-worker"
    worker.instance_id = 1
    worker._generation = 1
    worker._fence_epoch = 3
    worker._turn_cancel = threading.Event()
    worker._stop_event = threading.Event()
    worker._park_event = threading.Event()
    worker._pause_event = threading.Event()
    worker._resume_event = threading.Event()
    worker._input_queue = queue.Queue()
    worker._worker_dir = tmp_path
    worker._detach_requested = False
    worker._detached_at = None
    worker.status = "running"
    worker._write_status_file = lambda: None
    worker._save_context = lambda: None
    worker._set_detached_registration = lambda flag: None
    worker._publish_global_event = lambda *a, **k: None
    return worker


def _sleep_on_thread(token, seconds=1.0):
    """Run a real ``Sleep.execute()`` on its own thread, bound to *token*."""
    holder = {}

    def _body():
        bind_turn_cancel(token)
        try:
            holder["out"] = _run(seconds=seconds)
        finally:
            unbind()

    thread = threading.Thread(target=_body)
    thread.start()
    return thread, holder


def test_cancelling_one_worker_does_not_cancel_another_worker_sleep():
    """ANTI-BLEED: the old process-global event FAILED this exact test.

    Two "workers" sleep on their own threads with their own tokens; only A's
    is cancelled. A must return early, B must run its full duration.
    """
    token_a, token_b = threading.Event(), threading.Event()
    thread_a, out_a = _sleep_on_thread(token_a)
    thread_b, out_b = _sleep_on_thread(token_b)

    time.sleep(0.2)
    token_a.set()  # cancel A ONLY
    thread_a.join(5.0)
    thread_b.join(5.0)

    assert out_a["out"]["interrupted"] is True
    assert out_a["out"]["elapsed_seconds"] < 0.8
    assert out_b["out"]["interrupted"] is False
    assert out_b["out"]["elapsed_seconds"] >= 1.0


def test_detach_cancels_an_in_flight_sleep(tmp_path):
    """Stop (= detach) must return a sleeping tool promptly, not kill it."""
    worker = _make_stub_worker(tmp_path)
    thread, holder = _sleep_on_thread(worker._turn_cancel, seconds=5.0)

    time.sleep(0.2)
    started = time.monotonic()
    worker.detach()  # exact production code path (WorkerThread.detach)
    thread.join(5.0)
    wall = time.monotonic() - started

    assert holder["out"]["interrupted"] is True
    assert wall < 2.0, f"detach did not cancel the sleep promptly ({wall:.2f}s)"
    # detach() is NOT termination: the terminal kill latch stays clear.
    assert worker._stop_event.is_set() is False
    assert worker._park_event.is_set() is True

    # The cross-process half of the same detach: a fenced stop command.  It must
    # be written, and it must carry THIS incarnation's identity -- an unfenced
    # or mis-fenced payload is quarantined by the consumer, so the fence is the
    # signal rather than bookkeeping.
    command = json.loads((tmp_path / "command.json").read_text())
    # Assert the FENCE, not the exact payload shape.  Command payloads are
    # additive by protocol: an extra key inside a known ``kind`` is ignored by
    # readers and does not bump ``v`` (worker_runtime_protocol.py, additive-keys
    # rule).  ``control_seq`` is the issuer's monotonic stamp and is explicitly
    # NOT part of the fence (command_channel.py), so whole-dict equality here
    # would red on every unrelated additive field while proving nothing about
    # the fence this test actually depends on.
    # ``epoch`` is ``_fence_epoch`` (3), NOT ``_generation`` (1): the stub keeps
    # the two apart so this assertion pins WHICH number the fence carries.
    expected_fence = {
        "action": "stop",
        "session_id": "sess-stub",
        "worker_name": "stub-worker",
        "instance_id": 1,
        "epoch": 3,
    }
    assert {key: command[key] for key in expected_fence} == expected_fence, command
    # The additive stamp must be present and sane, but its VALUE is not pinned:
    # it is monotonic across the process, not restarted per incarnation.
    assert "control_seq" in command, command
    assert isinstance(command["control_seq"], int), command
    assert not isinstance(command["control_seq"], bool), command
    assert command["control_seq"] >= 1, command


def test_new_query_clears_turn_cancel(tmp_path):
    """A cancel from the previous turn must not abort the next query."""
    from tools.workspace.worker_thread import WorkerThread

    worker = _make_stub_worker(tmp_path)
    worker._agent = None  # the per-query clear runs BEFORE this guard
    worker._turn_cancel.set()

    WorkerThread._run_tool_loop(worker, "next query")  # production clear site

    assert worker._turn_cancel.is_set() is False
    # ...and a sleep on the same token now runs to completion.
    thread, holder = _sleep_on_thread(worker._turn_cancel, seconds=1.0)
    thread.join(5.0)
    assert holder["out"]["interrupted"] is False
    assert holder["out"]["elapsed_seconds"] >= 1.0
