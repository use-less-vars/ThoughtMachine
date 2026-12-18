# tests/test_signal_bus.py
"""The in-process signal bus: monotonic seq, last payload, per-waiter cursors.

Every claim the bus makes has one test whose NAME is the claim: the seq is
monotonic per channel, a channel keeps the last payload only, a cursor is a
position held by the waiter (never a consumption), an unknown channel starts
empty at seq 0, a wait with no channels and no timeout is refused, STOP wins
over PAUSE, and the scope guardrail refuses by name every channel that is not
this session's or this job's.

Short timeouts (<= 0.5 s) and fresh :class:`SignalBus` instances keep the suite
fast and isolated: nothing here touches the process singleton except the one
test that pins that singleton's thin functions.
"""

from __future__ import annotations

import threading
import time

import pytest

from tools.signal_bus import (
    MAX_CHANNEL_LEN,
    RESERVED_SESSION_CHANNELS,
    SignalBus,
    channel_scope_refusal,
    cursor,
    publish,
    reset_for_tests,
    wait,
)

#: The five keys every wait returns, whatever ended it.
WAIT_KEYS = {"channel", "seq", "payload", "timed_out", "interrupted"}

SESSION = "sess-1"


def _waiter(bus, channels, cursors, out, key="out", **kwargs):
    """Run one wait on a thread so a publish can land while it is blocked."""

    def run():
        out[key] = bus.wait(channels, cursors, **kwargs)

    thread = threading.Thread(target=run, name="signal-bus-waiter", daemon=True)
    thread.start()
    return thread


class TestSeq:
    def test_first_publish_is_seq_1_and_the_second_is_seq_2(self):
        bus = SignalBus()
        assert bus.publish("session:sess-1:pause") == 1
        assert bus.publish("session:sess-1:pause") == 2

    def test_two_channels_have_independent_seq(self):
        bus = SignalBus()
        assert bus.publish("session:sess-1:pause") == 1
        assert bus.publish("session:sess-1:pause") == 2
        assert bus.publish("session:sess-1:user") == 1
        assert bus.cursor("session:sess-1:pause") == 2
        assert bus.cursor("session:sess-1:user") == 1

    def test_a_channel_keeps_the_last_payload_only(self):
        bus = SignalBus()
        bus.publish("job:j1:done", {"job_id": "j1", "outcome": "running"})
        bus.publish("job:j1:done", {"job_id": "j1", "outcome": "completed"})
        out = bus.wait(["job:j1:done"], {"job:j1:done": 0}, timeout=0.5)
        assert out["payload"] == {"job_id": "j1", "outcome": "completed"}

    def test_cursor_is_zero_for_an_unknown_channel(self):
        bus = SignalBus()
        assert bus.cursor("session:sess-1:pause") == 0
        assert bus.cursor("job:nobody:done") == 0


class TestWait:
    def test_wait_returns_the_advanced_channel_seq_and_payload(self):
        bus = SignalBus()
        bus.publish("session:sess-1:pause", {"by": "ui"})
        out = bus.wait(["session:sess-1:pause"], {"session:sess-1:pause": 0}, timeout=0.5)
        assert set(out) == WAIT_KEYS
        assert out == {
            "channel": "session:sess-1:pause",
            "seq": 1,
            "payload": {"by": "ui"},
            "timed_out": False,
            "interrupted": None,
        }

    def test_the_first_advanced_channel_in_the_callers_order_wins(self):
        bus = SignalBus()
        bus.publish("session:sess-1:stop")
        bus.publish("session:sess-1:pause")
        out = bus.wait(
            ["session:sess-1:pause", "session:sess-1:stop"],
            {"session:sess-1:pause": 0, "session:sess-1:stop": 0},
            timeout=0.5,
        )
        assert out["channel"] == "session:sess-1:pause"
        assert out["seq"] == 1

    def test_a_waiter_at_cursor_zero_sees_the_publish(self):
        bus = SignalBus()
        bus.publish("job:j1:done", {"job_id": "j1"})
        out = bus.wait(["job:j1:done"], {"job:j1:done": 0}, timeout=0.5)
        assert out["seq"] == 1
        assert out["timed_out"] is False

    def test_a_waiter_whose_cursor_equals_the_current_seq_does_not_wake_on_it(self):
        bus = SignalBus()
        bus.publish("job:j1:done")
        assert bus.cursor("job:j1:done") == 1
        out = bus.wait(["job:j1:done"], {"job:j1:done": 1}, timeout=0.05)
        assert out["timed_out"] is True
        assert out["channel"] is None and out["seq"] is None

    def test_two_waiters_at_the_same_cursor_both_see_the_advance(self):
        bus = SignalBus()
        bus.publish("job:j1:done", {"job_id": "j1"})
        first = bus.wait(["job:j1:done"], {"job:j1:done": 0}, timeout=0.5)
        second = bus.wait(["job:j1:done"], {"job:j1:done": 0}, timeout=0.5)
        assert first == second
        assert first["seq"] == 1

    def test_a_blocked_waiter_wakes_when_another_thread_publishes(self):
        bus = SignalBus()
        out = {}
        thread = _waiter(
            bus,
            ["job:j1:done"],
            {"job:j1:done": 0},
            out,
            timeout=2.0,
            slice_seconds=0.02,
        )
        time.sleep(0.05)
        assert thread.is_alive(), "the waiter must still be blocked"
        bus.publish("job:j1:done", {"job_id": "j1"})
        thread.join(2)
        assert not thread.is_alive()
        assert out["out"]["seq"] == 1
        assert out["out"]["channel"] == "job:j1:done"

    def test_a_missing_cursor_key_reads_as_zero(self):
        bus = SignalBus()
        bus.publish("job:j1:done")
        out = bus.wait(["job:j1:done"], {}, timeout=0.5)
        assert out["seq"] == 1

    def test_wait_with_timeout_returns_timed_out_with_the_same_five_keys(self):
        bus = SignalBus()
        out = bus.wait(["job:j1:done"], {"job:j1:done": 0}, timeout=0.05)
        assert set(out) == WAIT_KEYS
        assert out == {
            "channel": None,
            "seq": None,
            "payload": None,
            "timed_out": True,
            "interrupted": None,
        }

    def test_a_wait_on_an_unknown_channel_times_out_cleanly(self):
        bus = SignalBus()
        out = bus.wait(["job:nobody:done"], {}, timeout=0.05)
        assert out["timed_out"] is True
        assert out["interrupted"] is None
        assert bus.cursor("job:nobody:done") == 0

    def test_wait_refuses_empty_channels_with_no_timeout(self):
        bus = SignalBus()
        with pytest.raises(ValueError, match="block forever"):
            bus.wait([], {}, None)

    def test_wait_refuses_a_bare_string_as_channels(self):
        bus = SignalBus()
        with pytest.raises(ValueError, match="sequence of channel names"):
            bus.wait("session:sess-1:pause", {}, 0.05)

    def test_publish_refuses_an_over_long_channel_name(self):
        bus = SignalBus()
        with pytest.raises(ValueError, match=str(MAX_CHANNEL_LEN)):
            bus.publish("x" * (MAX_CHANNEL_LEN + 1))


class TestInterrupts:
    def test_a_pause_event_set_mid_wait_returns_paused_within_a_slice(self):
        bus = SignalBus()
        pause = threading.Event()
        threading.Timer(0.02, pause.set).start()
        started = time.monotonic()
        out = bus.wait(
            ["session:sess-1:pause"],
            {"session:sess-1:pause": 0},
            None,
            pause_event=pause,
            slice_seconds=0.02,
        )
        elapsed = time.monotonic() - started
        assert set(out) == WAIT_KEYS
        assert out == {
            "channel": None,
            "seq": None,
            "payload": None,
            "timed_out": False,
            "interrupted": "paused",
        }
        assert elapsed < 0.5

    def test_a_stop_event_returns_interrupted_stop(self):
        bus = SignalBus()
        stop = threading.Event()
        stop.set()
        out = bus.wait(
            ["session:sess-1:stop"],
            {"session:sess-1:stop": 0},
            0.5,
            stop_event=stop,
            slice_seconds=0.02,
        )
        assert out["interrupted"] == "stop"
        assert out["timed_out"] is False
        assert set(out) == WAIT_KEYS

    def test_stop_wins_when_both_the_stop_and_the_pause_are_set(self):
        bus = SignalBus()
        pause = threading.Event()
        stop = threading.Event()
        pause.set()
        stop.set()
        out = bus.wait(
            ["session:sess-1:pause"],
            {"session:sess-1:pause": 0},
            0.5,
            pause_event=pause,
            stop_event=stop,
            slice_seconds=0.02,
        )
        assert out["interrupted"] == "stop"

    def test_an_advance_outranks_an_interrupt(self):
        bus = SignalBus()
        bus.publish("job:j1:done")
        stop = threading.Event()
        stop.set()
        out = bus.wait(
            ["job:j1:done"], {"job:j1:done": 0}, 0.5, stop_event=stop, slice_seconds=0.02
        )
        assert out["channel"] == "job:j1:done"
        assert out["interrupted"] is None


class TestProcessBus:
    def test_the_module_functions_share_one_bus_and_reset_for_tests_clears_it(self):
        reset_for_tests()
        try:
            assert publish("job:j-single:done", {"job_id": "j-single"}) == 1
            assert cursor("job:j-single:done") == 1
            out = wait(["job:j-single:done"], {"job:j-single:done": 0}, timeout=0.05)
            assert out["seq"] == 1
            assert out["payload"] == {"job_id": "j-single"}
        finally:
            reset_for_tests()
        assert cursor("job:j-single:done") == 0


class TestChannelScopeRefusal:
    def test_a_waiter_may_await_its_own_session_channel(self):
        assert (
            channel_scope_refusal("session:sess-1:pause", session_id=SESSION) is None
        )

    def test_a_tool_may_publish_its_own_non_reserved_session_channel(self):
        assert (
            channel_scope_refusal(
                "session:sess-1:progress", session_id=SESSION, publish=True
            )
            is None
        )

    def test_another_sessions_channel_is_refused_naming_both_sessions(self):
        refusal = channel_scope_refusal("session:sess-2:pause", session_id=SESSION)
        assert refusal is not None
        assert "sess-2" in refusal and SESSION in refusal
        assert "layer: session scope" in refusal

    @pytest.mark.parametrize("name", RESERVED_SESSION_CHANNELS)
    def test_publishing_a_controller_owned_session_channel_is_refused(self, name):
        refusal = channel_scope_refusal(
            f"session:{SESSION}:{name}", session_id=SESSION, publish=True
        )
        assert refusal is not None
        assert "controller-owned" in refusal
        assert "layer: publish authority" in refusal

    def test_publishing_a_job_channel_is_refused_because_the_watcher_owns_it(self):
        refusal = channel_scope_refusal(
            "job:j1:done", session_id=SESSION, publish=True, owns_job=lambda j: True
        )
        assert refusal is not None
        assert "watcher" in refusal
        assert "layer: publish authority" in refusal

    def test_waiting_on_a_job_channel_is_allowed_only_when_owns_job_says_so(self):
        owned = channel_scope_refusal(
            "job:j1:done", session_id=SESSION, owns_job=lambda job_id: job_id == "j1"
        )
        assert owned is None

        not_owned = channel_scope_refusal(
            "job:j1:done", session_id=SESSION, owns_job=lambda job_id: job_id == "other"
        )
        assert not_owned is not None
        assert "j1" in not_owned and SESSION in not_owned
        assert "layer: job ownership" in not_owned

    def test_a_job_channel_wait_with_no_ownership_probe_is_refused(self):
        refusal = channel_scope_refusal("job:j1:done", session_id=SESSION)
        assert refusal is not None
        assert "layer: job ownership" in refusal

    # ── worker:<name>:done -- the join/wait_for_job channel (slice 2) ──────
    def test_publishing_a_worker_channel_is_refused_at_the_publish_authority_layer(self):
        refusal = channel_scope_refusal(
            "worker:w1:done",
            session_id=SESSION,
            publish=True,
            owns_worker=lambda name: True,
        )
        assert refusal is not None
        assert "terminal state" in refusal
        assert "layer: publish authority" in refusal

    def test_waiting_on_a_worker_channel_is_allowed_only_when_owns_worker_says_so(self):
        owned = channel_scope_refusal(
            "worker:w1:done", session_id=SESSION, owns_worker=lambda name: name == "w1"
        )
        assert owned is None

        not_owned = channel_scope_refusal(
            "worker:w1:done", session_id=SESSION, owns_worker=lambda name: False
        )
        assert not_owned is not None
        assert "w1" in not_owned and SESSION in not_owned
        assert "layer: worker ownership" in not_owned

    def test_a_worker_channel_wait_with_no_ownership_probe_is_refused(self):
        refusal = channel_scope_refusal("worker:w1:done", session_id=SESSION)
        assert refusal is not None
        assert "layer: worker ownership" in refusal

    def test_a_worker_channel_that_names_no_worker_is_refused_at_the_worker_scope(self):
        refusal = channel_scope_refusal(
            "worker::done", session_id=SESSION, owns_worker=lambda name: True
        )
        assert refusal is not None
        assert "layer: worker scope" in refusal

    def test_a_worker_channel_of_another_shape_is_still_refused_at_the_scope_layer(self):
        refusal = channel_scope_refusal(
            "worker:w1:failed", session_id=SESSION, owns_worker=lambda name: True
        )
        assert refusal is not None
        assert "layer: channel scope" in refusal

    @pytest.mark.parametrize(
        "channel",
        [
            "wake",
            "timer",
            "worker:w1:done",
            "session:sess-1",
            "session:sess-1:pause:extra",
            "job:j1:failed",
            "",
        ],
    )
    def test_an_unknown_channel_shape_is_refused_naming_the_layer(self, channel):
        refusal = channel_scope_refusal(channel, session_id=SESSION)
        assert refusal is not None
        assert "signal_bus:" in refusal
        assert "layer:" in refusal

    def test_an_over_long_channel_is_refused_at_the_name_layer(self):
        refusal = channel_scope_refusal(
            "session:sess-1:" + "a" * MAX_CHANNEL_LEN, session_id=SESSION
        )
        assert refusal is not None
        assert "layer: channel name" in refusal
