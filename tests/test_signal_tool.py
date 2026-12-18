# tests/test_signal_tool.py
"""The two signal-bus tools: ``signal_publish`` and ``wait_signal``.

Design: ``docs/signal-wait-design-2026-12-18.md`` sections 4 and 6 (slice 1,
item 3).  Every test names the claim it pins:

* both tools are REGISTERED (``TOOL_CLASSES`` and the simplified toolset);
* ``signal_publish`` advances one channel it may publish on and reports the
  new ``seq``; a payload over the bound is REFUSED (a signal is a doorbell,
  not a mailbox);
* ``wait_signal`` returns the bus's five keys unchanged plus its cursors, and
  its three verdicts (advanced / timed_out / interrupted) are all
  ``success: True`` -- a pause or a stop is a VERDICT, not a failure;
* every refusal is an ENVELOPE naming its layer, never a raise;
* a channel this session does not own is refused (session scope, publish
  authority, channel scope, channel name, job ownership).

The bus is a process singleton, so every test starts and ends with
``reset_for_tests()`` and binds no pause/stop event (both are thread-local and
would otherwise leak into the next test in this thread).
"""

from __future__ import annotations

import json
import threading
import time

import pytest

import tools
from tools import signal_bus
from tools.cancellation import bind_pause_event, bind_stop_event
from tools.signal_bus import SIGNAL_BUS, reset_for_tests
from tools.signal_tool import (
    MAX_CHANNELS,
    MAX_SECONDS,
    PAYLOAD_BOUND_BYTES,
    SignalPublishTool,
    WaitSignalTool,
)

SESSION = "sess-1"


@pytest.fixture(autouse=True)
def _clean_signal_state():
    """Fresh bus and no bound pause/stop event, before AND after each test."""
    bind_pause_event(None)
    bind_stop_event(None)
    reset_for_tests()
    try:
        yield
    finally:
        bind_pause_event(None)
        bind_stop_event(None)
        reset_for_tests()


def _publish(channel, payload=None, session_id=SESSION):
    """Run one ``signal_publish`` call and return the decoded envelope."""
    tool = SignalPublishTool(session_id=session_id, channel=channel, payload=payload)
    return json.loads(tool.execute())


def _wait(channels, session_id=SESSION, **kwargs):
    """Run one ``wait_signal`` call and return the decoded envelope."""
    tool = WaitSignalTool(session_id=session_id, channels=channels, **kwargs)
    return json.loads(tool.execute())


def _publish_later(channel, payload, delay=0.05):
    """Publish on *channel* from another thread after *delay* seconds."""

    def run():
        time.sleep(delay)
        signal_bus.publish(channel, payload)

    thread = threading.Thread(target=run, name="signal-tool-publisher", daemon=True)
    thread.start()
    return thread


class _FakeJobRegistry:
    """Minimal stand-in for ``WorkerJobRegistry``: one job lookup, by session."""

    def __init__(self, records=None):
        self._records = dict(records or {})

    def job(self, job_id, *, session_id=None):
        record = self._records.get(job_id)
        if record is None:
            return None
        if session_id is not None and record.get("session_id") != session_id:
            return None
        return record

    def jobs(self, worker_name=None, status=None, instance_id=None, *, session_id=None):
        """The worker-ownership probe's read, filtered like the real registry."""
        out = []
        for record in self._records.values():
            if worker_name is not None and record.get("worker_name") != worker_name:
                continue
            if session_id is not None:
                rec_session = record.get("session_id") or ""
                if rec_session and rec_session != session_id:
                    continue
            out.append(record)
        return out


class TestRegistration:
    def test_both_signal_tools_are_in_the_tool_classes(self):
        assert SignalPublishTool in tools.TOOL_CLASSES
        assert WaitSignalTool in tools.TOOL_CLASSES

    def test_both_signal_tools_are_in_the_simplified_toolset(self):
        assert SignalPublishTool in tools.SIMPLIFIED_TOOL_CLASSES
        assert WaitSignalTool in tools.SIMPLIFIED_TOOL_CLASSES

    def test_the_registered_names_are_their_literal_tool_names(self):
        assert SignalPublishTool.name == "signal_publish"
        assert WaitSignalTool.name == "wait_signal"
        publish = SignalPublishTool(channel="session:sess-1:news")
        wait = WaitSignalTool(channels=["session:sess-1:news"])
        assert publish.tool == "signal_publish"
        assert wait.tool == "wait_signal"

    def test_get_tool_class_finds_both_tools_by_name(self):
        assert tools.get_tool_class("SignalPublishTool") is SignalPublishTool
        assert tools.get_tool_class("WaitSignalTool") is WaitSignalTool


class TestPublish:
    def test_publish_advances_the_channel_seq_1_then_2(self):
        channel = "session:sess-1:news"
        first = _publish(channel, {"n": 1})
        assert first == {
            "tool": "signal_publish",
            "success": True,
            "outcome": "published",
            "channel": channel,
            "seq": 1,
        }
        second = _publish(channel, {"n": 2})
        assert second["success"] is True
        assert second["seq"] == 2

    def test_publish_moves_the_bus_cursor_and_stores_the_last_payload(self):
        channel = "session:sess-1:news"
        _publish(channel, {"n": 1})
        _publish(channel, {"n": 2})
        assert SIGNAL_BUS.cursor(channel) == 2
        observed = SIGNAL_BUS.wait([channel], {channel: 1}, timeout=0.2)
        assert observed["seq"] == 2
        assert observed["payload"] == {"n": 2}

    def test_two_channels_are_advanced_independently(self):
        a = "session:sess-1:a"
        b = "session:sess-1:b"
        assert _publish(a)["seq"] == 1
        assert _publish(a)["seq"] == 2
        assert _publish(b)["seq"] == 1
        assert SIGNAL_BUS.cursor(a) == 2
        assert SIGNAL_BUS.cursor(b) == 1

    def test_publish_refuses_another_sessions_channel(self):
        env = _publish("session:sess-2:news")
        assert env["success"] is False
        assert env["outcome"] == "refused"
        assert env["seq"] is None
        assert "layer: session scope" in env["error"]
        assert SIGNAL_BUS.cursor("session:sess-2:news") == 0

    def test_publish_refuses_a_controller_owned_session_channel(self):
        for name in ("pause", "stop", "user"):
            env = _publish(f"session:sess-1:{name}")
            assert env["success"] is False
            assert env["outcome"] == "refused"
            assert "controller-owned" in env["error"]
            assert "layer: publish authority" in env["error"]
            assert SIGNAL_BUS.cursor(f"session:sess-1:{name}") == 0

    def test_publish_refuses_a_job_done_channel(self):
        env = _publish("job:j1:done")
        assert env["success"] is False
        assert env["outcome"] == "refused"
        assert "published by the job's watcher" in env["error"]
        assert "layer: publish authority" in env["error"]
        assert SIGNAL_BUS.cursor("job:j1:done") == 0

    def test_publish_refuses_a_bare_channel_name(self):
        env = _publish("news")
        assert env["success"] is False
        assert env["outcome"] == "refused"
        assert "layer: channel scope" in env["error"]
        assert SIGNAL_BUS.cursor("news") == 0

    def test_publish_refuses_an_over_long_channel_name(self):
        env = _publish("session:sess-1:" + "a" * 128)
        assert env["success"] is False
        assert env["outcome"] == "refused"
        assert "layer: channel name" in env["error"]

    def test_publish_refuses_an_empty_channel_name(self):
        env = _publish("")
        assert env["success"] is False
        assert env["outcome"] == "refused"
        assert "non-empty" in env["error"]
        assert "layer: channel name" in env["error"]

    def test_a_payload_of_exactly_the_bound_is_published(self):
        payload = "x" * (PAYLOAD_BOUND_BYTES - 2)  # + 2 quotes == 2048 bytes
        assert len(json.dumps(payload, default=str).encode("utf-8")) == PAYLOAD_BOUND_BYTES
        env = _publish("session:sess-1:big", payload)
        assert env["success"] is True
        assert env["outcome"] == "published"
        assert env["seq"] == 1

    def test_a_payload_one_byte_over_the_bound_is_refused(self):
        payload = "x" * (PAYLOAD_BOUND_BYTES - 1)  # + 2 quotes == 2049 bytes
        assert len(json.dumps(payload, default=str).encode("utf-8")) == PAYLOAD_BOUND_BYTES + 1
        env = _publish("session:sess-1:big", payload)
        assert env["success"] is False
        assert env["outcome"] == "refused"
        assert env["error"] == (
            f"payload is {PAYLOAD_BOUND_BYTES + 1} bytes, over the "
            f"{PAYLOAD_BOUND_BYTES}-byte signal bound; a signal is a doorbell, "
            "not a mailbox -- the data stays in the record"
        )
        assert SIGNAL_BUS.cursor("session:sess-1:big") == 0


class TestWaitVerdicts:
    def test_wait_returns_the_advanced_channel_seq_and_payload(self):
        channel = "session:sess-1:news"
        thread = _publish_later(channel, {"n": 7})
        try:
            env = _wait([channel], timeout_seconds=2.0)
        finally:
            thread.join(timeout=1.0)
        assert env["success"] is True
        assert env["outcome"] == "advanced"
        assert env["channel"] == channel
        assert env["seq"] == 1
        assert env["payload"] == {"n": 7}
        assert env["timed_out"] is False
        assert env["interrupted"] is None
        assert env["channels"] == [channel]
        assert env["cursors"] == {channel: 0}

    def test_wait_returns_the_first_named_channel_that_advanced(self):
        first = "session:sess-1:first"
        second = "session:sess-1:second"

        def run():
            # Both advance, the SECOND one first: the verdict is the first
            # channel in the caller's ORDER, not the first publish to land.
            time.sleep(0.05)
            signal_bus.publish(second, {"which": "second"})
            signal_bus.publish(first, {"which": "first"})

        thread = threading.Thread(target=run, name="signal-tool-publisher", daemon=True)
        thread.start()
        try:
            env = _wait([first, second], timeout_seconds=2.0)
        finally:
            thread.join(timeout=1.0)
        assert env["success"] is True
        assert env["outcome"] == "advanced"
        assert env["channel"] == first
        assert env["seq"] == 1
        assert env["payload"] == {"which": "first"}
        assert env["cursors"] == {first: 0, second: 0}

    def test_wait_returns_the_channel_that_advanced_when_it_is_not_the_first(self):
        first = "session:sess-1:first"
        second = "session:sess-1:second"
        thread = _publish_later(second, {"which": "second"})
        try:
            env = _wait([first, second], timeout_seconds=2.0)
        finally:
            thread.join(timeout=1.0)
        assert env["success"] is True
        assert env["outcome"] == "advanced"
        assert env["channel"] == second
        assert env["seq"] == 1
        assert env["payload"] == {"which": "second"}

    def test_a_deadline_passes_and_the_wait_reports_timed_out(self):
        channel = "session:sess-1:quiet"
        env = _wait([channel], timeout_seconds=0.2)
        assert env["success"] is True
        assert env["outcome"] == "timed_out"
        assert env["channel"] is None
        assert env["seq"] is None
        assert env["payload"] is None
        assert env["timed_out"] is True
        assert env["interrupted"] is None

    def test_an_explicit_cursor_starts_after_the_seq_it_names(self):
        channel = "session:sess-1:news"
        assert _publish(channel, {"n": 1})["seq"] == 1
        thread = _publish_later(channel, {"n": 2})
        try:
            env = _wait([channel], cursor=1, timeout_seconds=2.0)
        finally:
            thread.join(timeout=1.0)
        assert env["success"] is True
        assert env["outcome"] == "advanced"
        assert env["seq"] == 2
        assert env["payload"] == {"n": 2}
        assert env["cursors"] == {channel: 1}

    def test_an_explicit_cursor_zero_sees_an_advance_that_already_happened(self):
        channel = "session:sess-1:news"
        assert _publish(channel, {"n": 1})["seq"] == 1
        started = time.monotonic()
        env = _wait([channel], cursor=0, timeout_seconds=5.0)
        elapsed = time.monotonic() - started
        assert env["success"] is True
        assert env["outcome"] == "advanced"
        assert env["seq"] == 1
        assert env["payload"] == {"n": 1}
        assert elapsed < 1.0

    def test_the_default_cursor_does_not_see_a_publish_before_the_wait(self):
        channel = "session:sess-1:news"
        assert _publish(channel, {"n": 1})["seq"] == 1
        env = _wait([channel], timeout_seconds=0.2)
        assert env["success"] is True
        assert env["outcome"] == "timed_out"
        assert env["timed_out"] is True
        assert env["channel"] is None
        assert env["cursors"] == {channel: 1}


class TestWaitRefusals:
    def test_empty_channels_is_refused(self):
        env = _wait([])
        assert env["success"] is False
        assert env["outcome"] == "refused"
        assert env["error"] == (
            "channels names no channel; a wait must say what it waits on"
        )

    def test_more_channels_than_the_limit_is_refused(self):
        channels = [f"session:sess-1:c{i}" for i in range(MAX_CHANNELS + 1)]
        env = _wait(channels, timeout_seconds=0.1)
        assert env["success"] is False
        assert env["outcome"] == "refused"
        assert env["error"] == (
            f"channels names {MAX_CHANNELS + 1} channels, over the "
            f"{MAX_CHANNELS}-channel limit for the wait_signal tool"
        )

    def test_a_cursor_with_more_than_one_channel_is_refused(self):
        env = _wait(
            ["session:sess-1:a", "session:sess-1:b"], cursor=0, timeout_seconds=0.1
        )
        assert env["success"] is False
        assert env["outcome"] == "refused"
        assert env["error"] == (
            "cursor is one channel's position; this wait names 2 channels"
        )

    def test_a_zero_timeout_is_refused(self):
        env = _wait(["session:sess-1:news"], timeout_seconds=0)
        assert env["success"] is False
        assert env["outcome"] == "refused"
        assert env["error"] == "timeout_seconds must be > 0, got 0"

    def test_a_negative_timeout_is_refused(self):
        env = _wait(["session:sess-1:news"], timeout_seconds=-1)
        assert env["success"] is False
        assert env["outcome"] == "refused"
        assert env["error"] == "timeout_seconds must be > 0, got -1"

    def test_a_timeout_over_the_cap_is_refused_not_clamped(self):
        env = _wait(["session:sess-1:news"], timeout_seconds=MAX_SECONDS + 1)
        assert env["success"] is False
        assert env["outcome"] == "refused"
        assert env["error"] == (
            f"timeout_seconds={int(MAX_SECONDS) + 1:g} exceeds the "
            f"{int(MAX_SECONDS)}s cap for the wait_signal tool; "
            "issue a shorter wait instead"
        )
        assert env["cursors"] is None

    def test_a_boolean_timeout_is_refused_as_not_a_number(self):
        tool = WaitSignalTool(
            session_id=SESSION, channels=["session:sess-1:news"], timeout_seconds=1.0
        )
        tool.timeout_seconds = True  # a bool is not a deadline
        env = json.loads(tool.execute())
        assert env["success"] is False
        assert env["outcome"] == "refused"
        assert env["error"] == "timeout_seconds must be a number, got bool True"

    def test_waiting_on_another_sessions_channel_is_refused(self):
        env = _wait(["session:sess-2:news"], timeout_seconds=0.1)
        assert env["success"] is False
        assert env["outcome"] == "refused"
        assert "layer: session scope" in env["error"]

    def test_waiting_on_a_bare_channel_name_is_refused(self):
        env = _wait(["news"], timeout_seconds=0.1)
        assert env["success"] is False
        assert env["outcome"] == "refused"
        assert "layer: channel scope" in env["error"]

    def test_waiting_on_an_unowned_job_done_channel_is_refused(self, monkeypatch):
        from tools.workspace import job_registry as registry_mod

        fake = _FakeJobRegistry()
        monkeypatch.setattr(registry_mod, "_get_worker_job_registry", lambda: fake)
        env = _wait(["job:j9:done"], timeout_seconds=0.1)
        assert env["success"] is False
        assert env["outcome"] == "refused"
        assert "layer: job ownership" in env["error"]
        assert "does not own job" in env["error"]

    def test_waiting_on_another_sessions_job_done_channel_is_refused(self, monkeypatch):
        from tools.workspace import job_registry as registry_mod

        fake = _FakeJobRegistry(
            {"j1": {"job_id": "j1", "session_id": "sess-2", "status": "running"}}
        )
        monkeypatch.setattr(registry_mod, "_get_worker_job_registry", lambda: fake)
        env = _wait(["job:j1:done"], timeout_seconds=0.1)
        assert env["success"] is False
        assert env["outcome"] == "refused"
        assert "layer: job ownership" in env["error"]

    def test_waiting_on_an_owned_job_done_channel_is_allowed(self, monkeypatch):
        from tools.workspace import job_registry as registry_mod

        fake = _FakeJobRegistry(
            {"j1": {"job_id": "j1", "session_id": SESSION, "status": "running"}}
        )
        monkeypatch.setattr(registry_mod, "_get_worker_job_registry", lambda: fake)
        thread = _publish_later("job:j1:done", {"job_id": "j1", "outcome": "completed"})
        try:
            env = _wait(["job:j1:done"], timeout_seconds=2.0)
        finally:
            thread.join(timeout=1.0)
        assert env["success"] is True
        assert env["outcome"] == "advanced"
        assert env["channel"] == "job:j1:done"
        assert env["payload"] == {"job_id": "j1", "outcome": "completed"}

    def test_waiting_on_another_sessions_worker_done_channel_is_refused(
        self, monkeypatch
    ):
        """A worker channel is scoped to the session that holds work on it."""
        from tools.workspace import job_registry as registry_mod

        fake = _FakeJobRegistry(
            {
                "j1": {
                    "job_id": "j1",
                    "worker_name": "w1",
                    "session_id": "sess-2",
                    "status": "running",
                }
            }
        )
        monkeypatch.setattr(registry_mod, "_get_worker_job_registry", lambda: fake)
        env = _wait(["worker:w1:done"], timeout_seconds=0.1)
        assert env["success"] is False
        assert env["outcome"] == "refused"
        assert "layer: worker ownership" in env["error"]

    def test_a_refused_channel_names_no_cursor_it_did_not_read(self, monkeypatch):
        from tools.workspace import job_registry as registry_mod

        monkeypatch.setattr(
            registry_mod, "_get_worker_job_registry", lambda: _FakeJobRegistry()
        )
        env = _wait(["job:j9:done"], timeout_seconds=0.1)
        assert env["cursors"] is None


class TestWaitInterruption:
    def test_a_set_pause_event_ends_the_wait_as_interrupted_paused(self):
        pause = threading.Event()
        pause.set()
        bind_pause_event(pause)
        started = time.monotonic()
        env = _wait(["session:sess-1:news"], timeout_seconds=5.0)
        elapsed = time.monotonic() - started
        assert env["success"] is True
        assert env["outcome"] == "interrupted"
        assert env["interrupted"] == "paused"
        assert env["channel"] is None
        assert env["seq"] is None
        assert env["timed_out"] is False
        assert elapsed < 1.0

    def test_a_set_stop_event_ends_the_wait_as_interrupted_stop(self):
        stop = threading.Event()
        stop.set()
        bind_stop_event(stop)
        started = time.monotonic()
        env = _wait(["session:sess-1:news"], timeout_seconds=5.0)
        elapsed = time.monotonic() - started
        assert env["success"] is True
        assert env["outcome"] == "interrupted"
        assert env["interrupted"] == "stop"
        assert env["channel"] is None
        assert env["timed_out"] is False
        assert elapsed < 1.0

    def test_stop_wins_when_both_a_pause_and_a_stop_are_set(self):
        pause = threading.Event()
        stop = threading.Event()
        pause.set()
        stop.set()
        bind_pause_event(pause)
        bind_stop_event(stop)
        env = _wait(["session:sess-1:news"], timeout_seconds=5.0)
        assert env["success"] is True
        assert env["outcome"] == "interrupted"
        assert env["interrupted"] == "stop"

    def test_an_advance_is_reported_before_a_pause(self):
        channel = "session:sess-1:news"
        pause = threading.Event()
        pause.set()
        bind_pause_event(pause)
        signal_bus.publish(channel, {"n": 1})
        env = _wait([channel], cursor=0, timeout_seconds=5.0)
        assert env["success"] is True
        assert env["outcome"] == "advanced"
        assert env["channel"] == channel
        assert env["interrupted"] is None

    def test_an_unbound_pause_and_stop_do_not_interrupt_a_wait(self):
        channel = "session:sess-1:news"
        thread = _publish_later(channel, {"n": 1})
        try:
            env = _wait([channel], timeout_seconds=2.0)
        finally:
            thread.join(timeout=1.0)
        assert env["outcome"] == "advanced"
        assert env["interrupted"] is None
