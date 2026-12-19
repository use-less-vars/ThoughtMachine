"""``sleep`` is a thin view of the signal bus: its SLICE is a bus wait.

Slice 2 of the signal-wait design (``docs/signal-wait-design-2026-12-18.md``).
``sleep`` owns no channel to await -- its deadline IS the timer, and ``timer``
is "nothing" in the design's channel table -- so it calls the bus with NO
channels and the slice as its timeout::

    signal_bus.wait([], {}, min(SLICE_SECONDS, remaining),
                    pause_event=..., stop_event=...)

and turns the bus's ``interrupted`` verdict into the sleep's ``reason``:
``"paused"`` stays ``paused``; a BOUND stop event reports ``stop``, which
outranks a simultaneous pause and the turn-cancel token; the turn-cancel
token alone reports ``turn_cancelled`` exactly as the private
``Event.wait()`` slice did before.

The wait with no channels and a timeout is legal (a deadline, D-b4); a wait
with no channels and NO timeout raises.  Hermetic: no worker thread, no LLM.

Run:  python3 -m pytest tests/test_sleep_tool.py -q
"""

import json
import sys
import threading
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools import signal_bus  # noqa: E402
from tools.cancellation import (  # noqa: E402
    bind_pause_event,
    bind_stop_event,
    unbind,
)
from tools.sleep_tool import SLICE_SECONDS, Sleep, bind_turn_cancel  # noqa: E402


def _payload(seconds, **kwargs):
    return json.loads(Sleep(seconds=seconds, **kwargs).execute())


def test_an_uninterrupted_sleep_completes_and_echoes_its_reason():
    started = time.monotonic()
    payload = _payload(0.2, reason="waiting for the build")
    elapsed = time.monotonic() - started

    assert payload["tool"] == "sleep"
    assert payload["ok"] is True
    assert payload["interrupted"] is False
    assert payload["reason"] == "waiting for the build"
    assert payload["requested_reason"] == "waiting for the build"
    assert payload["requested_seconds"] == 0.2
    assert elapsed >= 0.15, f"sleep(0.2) returned after {elapsed:.3f}s"


def test_a_pause_ends_a_30s_sleep_as_paused_within_one_slice():
    pause_event = threading.Event()
    bind_pause_event(pause_event)
    timer = threading.Timer(0.05, pause_event.set)
    try:
        timer.start()
        started = time.monotonic()
        payload = _payload(30)
        elapsed = time.monotonic() - started
    finally:
        timer.cancel()
        unbind()

    assert payload["interrupted"] is True
    assert payload["reason"] == "paused"
    assert elapsed < 0.5, f"pause took {elapsed:.3f}s to interrupt a sleep"


def test_the_stop_hook_ends_the_sleep_within_one_slice():
    stop_event = threading.Event()
    bind_stop_event(stop_event)
    timer = threading.Timer(0.05, stop_event.set)
    try:
        timer.start()
        started = time.monotonic()
        payload = _payload(30)
        elapsed = time.monotonic() - started
    finally:
        timer.cancel()
        unbind()

    assert payload["interrupted"] is True
    assert payload["reason"] == "stop"
    assert elapsed < 0.5, f"stop took {elapsed:.3f}s to interrupt a sleep"


def test_a_bound_turn_cancel_still_reports_turn_cancelled():
    """The token the worker binds is the sleep's stop: one signal, one name."""
    token = threading.Event()
    bind_turn_cancel(token)
    timer = threading.Timer(0.05, token.set)
    try:
        timer.start()
        payload = _payload(30)
    finally:
        timer.cancel()
        unbind()

    assert payload["interrupted"] is True
    assert payload["reason"] == "turn_cancelled"


def test_the_slice_is_a_channelless_bus_wait(monkeypatch):
    """PIN: the slice goes THROUGH the bus, with no channel and a deadline."""
    seen = []
    real_wait = signal_bus.SIGNAL_BUS.wait

    def _spy(channels, cursors, timeout=None, **kwargs):
        seen.append({"channels": list(channels), "timeout": timeout, **kwargs})
        return real_wait(channels, cursors, timeout, **kwargs)

    monkeypatch.setattr(signal_bus.SIGNAL_BUS, "wait", _spy)
    payload = _payload(0.25)

    assert payload["ok"] is True
    assert seen, "sleep never waited on the bus"
    for call in seen:
        assert call["channels"] == [], "sleep has no channel to await"
        assert call["timeout"] is not None, "a channelless wait MUST carry a deadline"
        assert call["timeout"] <= SLICE_SECONDS


def test_an_over_cap_sleep_is_still_refused_before_any_wait(monkeypatch):
    def _boom(*args, **kwargs):  # pragma: no cover - must not be reached
        raise AssertionError("the bus was waited on for a refused sleep")

    monkeypatch.setattr(signal_bus.SIGNAL_BUS, "wait", _boom)
    payload = _payload(10_000)

    assert payload["ok"] is False
    assert payload["interrupted"] is False
    assert "exceeds" in payload["error"]


def test_a_stop_outranks_a_simultaneous_pause_and_the_turn_token():
    """One precedence, everywhere: a stop is never reported as ``paused``.

    All three signals are bound AND set BEFORE the sleep starts, so the verdict
    is deterministic -- no timers, no race with the slice.
    """
    pause_event = threading.Event()
    stop_event = threading.Event()
    token = threading.Event()
    pause_event.set()
    stop_event.set()
    token.set()
    bind_pause_event(pause_event)
    bind_stop_event(stop_event)
    bind_turn_cancel(token)
    try:
        payload = _payload(30)
    finally:
        unbind()

    assert payload["interrupted"] is True
    assert payload["reason"] == "stop"


def test_the_worker_shaped_binding_reports_stop():
    """On a worker tool thread the turn token IS bound as the stop event."""
    token = threading.Event()
    bind_turn_cancel(token)
    bind_stop_event(token)
    timer = threading.Timer(0.05, token.set)
    try:
        timer.start()
        payload = _payload(30)
    finally:
        timer.cancel()
        unbind()

    assert payload["interrupted"] is True
    assert payload["reason"] == "stop"


def test_an_unset_stop_binding_does_not_rename_a_turn_cancel():
    """A stand-in stop token keeps the legacy ``turn_cancelled`` name."""
    token = threading.Event()
    bind_stop_event(threading.Event())
    bind_turn_cancel(token)
    timer = threading.Timer(0.05, token.set)
    try:
        timer.start()
        payload = _payload(30)
    finally:
        timer.cancel()
        unbind()

    assert payload["interrupted"] is True
    assert payload["reason"] == "turn_cancelled"
