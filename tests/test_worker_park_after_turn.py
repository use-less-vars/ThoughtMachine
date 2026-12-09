"""
"Call Back" / keep-running park — worker park-AFTER-turn.

Contracts under test:

  B1. ``request_park_after_turn()`` is a REQUEST and nothing else: it sets no
      park level, no turn-cancel token and no stop event, so the turn in
      flight keeps running.  It is REFUSED (False, no state change) on a
      killed worker.
  B2. ``_enter_park_after_turn(reply)`` produces detach()'s end state -- park
      event set, status 'detached', detached registration, _detach_requested
      -- with ONE deliberate difference: ``_turn_cancel`` stays CLEAR.  The
      turn concluded; it was not abandoned.  The request flag is consumed.
  B3. Contrast: ``detach()`` (the pre-existing "stop now") DOES set
      ``_turn_cancel``.  The two paths are not the same signal.
  B4. The concluded turn's result is DURABLE at
      ``<workspace>/.thoughtmachine/exchange/<job_id>.md``: front-matter names
      the job/worker/session, status 'detached', reason 'park_after_turn',
      turn_concluded true, body = the reply; the write is atomic (no
      ``*.md.tmp`` leftovers).
  B5. A KILL wins over a pending keep-running park: the report says 'killed',
      turn_concluded false, both flags die with the request, and the job is
      never reported as a clean park.
  B6. ``resume()`` RELEASES a pending request, so it can never park a later,
      unrelated turn.
  B7. End to end through ``run()``: a park requested while a turn is in flight
      does not cancel that turn; the run loop parks once the turn concludes,
      reports the job 'completed' (not 'paused'), and writes the report.

No real LLM, no real Docker, no sleeps > 1s, no production code changes.

Run:  python3 -m pytest tests/test_worker_park_after_turn.py -v
"""

_WS = "ws-test"

import json
import queue
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.workspace.worker import WorkerThread  # noqa: E402
import tools.workspace.worker_container as worker_container  # noqa: E402
from thoughtmachine.container_record import (  # noqa: E402
    LIFECYCLE_EPHEMERAL,
)

SYS_PROMPT = "You are a helpful worker assistant."


def make_fake_agent(time_state_value="LOW", restriction_reason=None):
    """Minimal fake agent whose .state mirrors what run() resets per query."""
    state = SimpleNamespace(
        current_turn=0,
        turn_state=None,
        last_turn_warning_state=None,
        restrictions_active=False,
        restrictions_pending=False,
        restriction_reason=restriction_reason,
        time_start=0.0,
        last_time_warning_state=None,
        time_state=SimpleNamespace(value=time_state_value),
    )
    return SimpleNamespace(state=state)


def make_thread(workspace_dir, name="w-test", timeout=60, session_id="s1"):
    return WorkerThread(
        workspace_id=_WS,
        name=name,
        definition={"system_prompt": SYS_PROMPT},
        agent_config={"model": "gpt-4o"},
        workspace_dir=Path(workspace_dir),
        session_id=session_id,
        timeout_seconds=timeout,
    )


def exchange_dir(workspace_dir):
    return Path(workspace_dir) / ".thoughtmachine" / "exchange"


def read_report(workspace_dir, job_id):
    return (exchange_dir(workspace_dir) / f"{job_id}.md").read_text(encoding="utf-8")


def front_matter_field(text, name):
    """Return the raw front-matter value of ``name`` (still JSON-quoted)."""
    for line in text.splitlines():
        if line.startswith(f"{name}:"):
            return line[len(name) + 1:].strip()
    raise AssertionError(f"{name!r} not found in report:\n{text}")


class _FakeEventBus:
    """Callable stand-in for agent.events.EventBus."""

    def __init__(self, *a, **k):
        pass

    def publish(self, *a, **k):
        return None


class _RunSafetyPatches(unittest.TestCase):
    """Patches event plumbing so WorkerThread.run() can execute headlessly."""

    def setUp(self):
        patchers = [
            mock.patch("tools.workspace.worker.EventBus", new=_FakeEventBus),
            mock.patch("tools.workspace.worker.register_worker_event_bus",
                       new=lambda *a, **k: None),
            mock.patch("tools.workspace.worker.unregister_worker_event_bus",
                       new=lambda *a, **k: None),
            mock.patch("tools.workspace.worker.global_event_bus", new=None),
            mock.patch.object(
                worker_container,
                "find_by_docker_label",
                new=lambda record_id, vault_root=None: SimpleNamespace(
                    lifecycle_class=LIFECYCLE_EPHEMERAL,
                ),
            ),
        ]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)
        super().setUp()


class _Record:
    """Thread-safe marker store: record(key) / contains(key) / wait_for(key, timeout)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._events = {}

    def record(self, key):
        with self._lock:
            ev = self._events.get(key)
            if ev is None:
                ev = threading.Event()
                self._events[key] = ev
            ev.set()

    def contains(self, key):
        with self._lock:
            ev = self._events.get(key)
            return ev is not None and ev.is_set()

    def wait_for(self, key, timeout):
        with self._lock:
            ev = self._events.get(key)
            if ev is None:
                ev = threading.Event()
                self._events[key] = ev
        return ev.wait(timeout)


def wait_for_status(thread, value, timeout):
    """Poll thread.status until it equals value (or the timeout elapses)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if thread.status == value:
            return True
        time.sleep(0.02)
    return thread.status == value


class TestParkAfterTurnRequest(_RunSafetyPatches):
    """B1 — the request is inert by design."""

    def test_request_sets_only_the_request_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp, name="w-callback-req")
            before_status = thread.status
            self.assertTrue(thread.request_park_after_turn())
            self.assertTrue(thread._park_after_turn)
            # The point of the whole mode: NOTHING else moves.
            self.assertFalse(thread._park_event.is_set())
            self.assertFalse(thread._turn_cancel.is_set())
            self.assertFalse(thread._stop_event.is_set())
            self.assertFalse(thread._parked_keeping_turn)
            self.assertFalse(thread._detach_requested)
            self.assertEqual(thread.status, before_status)

    def test_request_is_refused_on_a_killed_worker(self):
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp, name="w-callback-dead")
            thread._stop_event.set()
            self.assertFalse(thread.request_park_after_turn())
            self.assertFalse(thread._park_after_turn)


class TestParkAfterTurnEnter(_RunSafetyPatches):
    """B2/B3 — the parked end state, and how it differs from detach()."""

    def test_enter_parks_without_cancelling_the_turn(self):
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp, name="w-callback-enter")
            thread._current_query_id = "job-enter"
            self.assertTrue(thread.request_park_after_turn())
            thread._enter_park_after_turn("turn result")
            self.assertTrue(thread._park_event.is_set())
            self.assertEqual(thread.status, "detached")
            self.assertTrue(thread._detach_requested)
            self.assertTrue(thread._parked_keeping_turn)
            # CONSUMED: the request fires once.
            self.assertFalse(thread._park_after_turn)
            # THE difference from detach(): a finished turn, not an abandoned one.
            self.assertFalse(
                thread._turn_cancel.is_set(),
                msg="a keep-running park must never set the turn-cancel token",
            )

    def test_detach_does_set_the_turn_cancel_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp, name="w-callback-detach")
            thread.detach()
            self.assertTrue(thread._park_event.is_set())
            self.assertEqual(thread.status, "detached")
            self.assertTrue(
                thread._turn_cancel.is_set(),
                msg="detach() ('stop now') cancels the in-flight turn; "
                    "park-after-turn must not",
            )
            self.assertFalse(thread._parked_keeping_turn)


class TestExchangeReport(_RunSafetyPatches):
    """B4 — the durable result a parked worker leaves behind."""

    def test_report_is_written_atomically_with_front_matter_and_body(self):
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp, name="w-callback-report")
            thread._current_query_id = "job-report"
            thread.request_park_after_turn()
            thread._enter_park_after_turn("the finished answer")

            report = exchange_dir(tmp) / "job-report.md"
            self.assertTrue(report.exists(), msg="no durably recordable result")
            text = report.read_text(encoding="utf-8")

            self.assertEqual(front_matter_field(text, "job_id"), '"job-report"')
            self.assertEqual(front_matter_field(text, "worker_name"),
                             '"w-callback-report"')
            self.assertEqual(front_matter_field(text, "session_id"), '"s1"')
            self.assertEqual(front_matter_field(text, "status"), '"detached"')
            self.assertEqual(front_matter_field(text, "reason"),
                             '"park_after_turn"')
            self.assertEqual(front_matter_field(text, "turn_concluded"), "true")
            self.assertIn("the finished answer", text)
            # ATOMIC: the temp file is renamed onto the target, never left behind.
            leftovers = [
                p.name for p in exchange_dir(tmp).iterdir()
                if p.name.endswith(".md.tmp")
            ]
            self.assertEqual(leftovers, [], msg=f"leftover temp files: {leftovers}")


class TestKillWins(_RunSafetyPatches):
    """B5 — termination is never dressed up as a clean park."""

    def test_kill_after_request_reports_killed(self):
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp, name="w-callback-kill")
            thread._current_query_id = "job-kill"
            self.assertTrue(thread.request_park_after_turn())
            thread.kill()

            self.assertTrue(thread._stop_event.is_set())
            self.assertFalse(thread._park_after_turn)
            self.assertFalse(thread._parked_keeping_turn)

            text = read_report(tmp, "job-kill")
            self.assertEqual(front_matter_field(text, "status"), '"killed"')
            self.assertEqual(front_matter_field(text, "turn_concluded"), "false")

    def test_kill_after_entered_park_rewrites_the_report_as_killed(self):
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp, name="w-callback-kill2")
            thread._current_query_id = "job-kill2"
            thread.request_park_after_turn()
            thread._enter_park_after_turn("finished result")
            thread.kill()

            text = read_report(tmp, "job-kill2")
            self.assertEqual(front_matter_field(text, "status"), '"killed"')
            self.assertEqual(front_matter_field(text, "turn_concluded"), "false")
            self.assertFalse(thread._parked_keeping_turn)


class TestResumeReleases(_RunSafetyPatches):
    """B6 — a stale request must never park an unrelated later turn."""

    def test_resume_clears_a_pending_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp, name="w-callback-resume")
            self.assertTrue(thread.request_park_after_turn())
            self.assertTrue(thread.resume())
            self.assertFalse(thread._park_after_turn)
            self.assertFalse(thread._parked_keeping_turn)


class TestParkAfterTurnThroughRun(_RunSafetyPatches):
    """B7 — the placement that makes the feature: park AFTER the turn."""

    def test_run_parks_after_the_turn_concludes_completed(self):
        with tempfile.TemporaryDirectory() as tmp:
            record = _Record()
            gate = threading.Event()

            def _slow_turn(_self, _query):
                # The turn is IN FLIGHT: this is where detach() would have
                # thrown it away (_turn_cancel) and where "Call Back" must not.
                record.record("turn_started")
                gate.wait(5)
                # The REAL _run_tool_loop stamps the elapsed time before it
                # returns, and the post-turn telemetry reads it unguarded; the
                # stand-in owes the same attribute or it would be testing the
                # fake's gaps instead of the park.
                _self._last_elapsed_val = 0.1
                return "turn result"

            thread = make_thread(tmp, name="w-callback-e2e")
            # Skip StateBridge lazy-init -> fully headless (same as the stop tests).
            thread._state_bridge = SimpleNamespace(context_length=0)
            thread._agent = make_fake_agent()
            reply_q = queue.Queue()

            with mock.patch.object(WorkerThread, "_run_tool_loop", new=_slow_turn):
                thread._input_queue.put(("job-e2e", "query-e2e", reply_q))
                thread.start()
                try:
                    self.assertTrue(
                        record.wait_for("turn_started", 5),
                        msg="worker never started the turn",
                    )
                    self.assertTrue(thread.request_park_after_turn())
                    self.assertFalse(
                        thread._turn_cancel.is_set(),
                        msg="requesting the park must not cancel the turn",
                    )
                    gate.set()
                    self.assertTrue(
                        wait_for_status(thread, "detached", 5),
                        msg=f"never parked; status={thread.status!r}",
                    )
                    # The turn ran to its OWN conclusion: nothing cancelled it.
                    self.assertFalse(thread._turn_cancel.is_set())
                    self.assertTrue(thread._parked_keeping_turn)

                    payload = json.loads(reply_q.get(timeout=5))
                    self.assertEqual(
                        payload["status"], "completed",
                        msg="a concluded turn is 'completed', never 'paused'",
                    )
                    self.assertEqual(payload["content"], "turn result")
                    self.assertEqual(payload["query_id"], "job-e2e")

                    self.assertTrue((exchange_dir(tmp) / "job-e2e.md").exists())
                finally:
                    gate.set()
                    thread.kill()
                    thread.join(5)
                    self.assertFalse(thread.is_alive())


if __name__ == "__main__":
    unittest.main()
