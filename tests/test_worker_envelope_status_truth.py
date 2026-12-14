"""The worker's reply envelope must publish a TERMINAL status, never null.

The no-tool-calls producer used to stamp ``'status': None`` on its
``agent_responded`` event, and the worker copies the producer's claim straight
into the reply envelope. Every downstream reader treats a null status by
degrading toward success:

  * ``JobRegistry`` only advances a job on ``TERMINAL_STATUSES``;
  * ``worker_thread._reply_terminal_status()`` falls back to ``"completed"``;
  * the ``_JOB_TERMINAL`` check skips a null status outright.

A null therefore makes every reader guess, and the guesses only agree by
accident. These tests pin the envelope layer's half of the fix: it refuses to
publish a null, names itself in the warning, and never rewrites a status it was
handed that IS terminal (a genuine ``timeout`` stays ``timeout``).

A non-null claim that is NOT terminal ('progress', 'final', ...) is the other
half of the same invariant: an attempt that has finished must not hand the
caller a still-running verdict. That claim is normalised to ``completed`` and
kept beside it as ``producer_status_claim``, so the rewrite is visible.

Hermetic: mocks only, no real LLM, no Docker, no ~/.thoughtmachine.
"""

import json
import queue
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent.config.defaults import TERMINAL_STATUSES  # noqa: E402
from tools.workspace.worker import WorkerThread  # noqa: E402

_WS = "ws-status"
SYS_PROMPT = "You are a helpful worker assistant."
_WORKER_LOGGER = "tools.workspace.worker"


def make_thread(workspace_dir, name, timeout=60, session_id="s1"):
    return WorkerThread(
        workspace_id=_WS,
        name=name,
        definition={"system_prompt": SYS_PROMPT},
        agent_config={"model": "gpt-4o"},
        workspace_dir=Path(workspace_dir),
        session_id=session_id,
        timeout_seconds=timeout,
    )


class _FakeEventBus:
    def __init__(self, *a, **k):
        pass

    def publish(self, *a, **k):
        return None


class _FakeAgent:
    """Yields exactly one agent_responded carrying the status under test."""

    def __init__(self, status):
        self.status = status

    def process_query(self, query):
        yield {
            "type": "agent_responded",
            "content": "final answer",
            "reasoning": "r",
            "status": self.status,
            "confidence": None,
            "meta": None,
        }


class _EnvelopeCase(unittest.TestCase):
    def setUp(self):
        patchers = [
            mock.patch("tools.workspace.worker.EventBus", new=_FakeEventBus),
            mock.patch("tools.workspace.worker.register_worker_event_bus",
                       new=lambda *a, **k: None),
            mock.patch("tools.workspace.worker.unregister_worker_event_bus",
                       new=lambda *a, **k: None),
            mock.patch("tools.workspace.worker.global_event_bus",
                       new=_FakeEventBus()),
        ]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)
        super().setUp()

    def _envelope_for(self, worker_name, producer_status):
        """Run one real query through the worker loop; return the envelope."""
        emitted = []
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp, name=worker_name)
            thread._agent = _FakeAgent(producer_status)
            thread._emit_reply = lambda payload: emitted.append(payload)
            thread._input_queue.put(("job-" + worker_name, "hello", None))
            thread._input_queue.put(None)
            thread.start()
            thread.join(timeout=15)
            self.assertFalse(thread.is_alive(), "worker thread did not exit")
        self.assertEqual(len(emitted), 1, f"expected one reply, got {emitted!r}")
        return json.loads(emitted[0])


class TestNullProducerStatusIsRefused(_EnvelopeCase):
    def test_null_producer_status_is_published_as_completed(self):
        with self.assertLogs(_WORKER_LOGGER, level="WARNING") as logs:
            envelope = self._envelope_for("w-null", None)
        self.assertIn(envelope["status"], TERMINAL_STATUSES,
                      f"envelope published a non-terminal status {envelope['status']!r}")
        self.assertEqual(envelope["status"], "completed")
        self.assertTrue(
            any("worker.envelope: refusing to publish a null reply status" in line
                for line in logs.output),
            f"the refusal did not name its layer: {logs.output!r}",
        )


class TestTerminalClaimsSurviveTheEnvelope(_EnvelopeCase):
    def test_timeout_is_not_rewritten(self):
        envelope = self._envelope_for("w-timeout", "timeout")
        self.assertEqual(envelope["status"], "timeout")

    def test_non_terminal_producer_claim_is_normalised_and_named(self):
        with self.assertLogs(_WORKER_LOGGER, level="WARNING") as logs:
            envelope = self._envelope_for("w-progress", "progress")
        self.assertIn(envelope["status"], TERMINAL_STATUSES,
                      f"envelope published a non-terminal status {envelope['status']!r}")
        self.assertEqual(envelope["status"], "completed")
        self.assertEqual(envelope["producer_status_claim"], "progress",
                         "the producer's own claim was dropped, not preserved")
        self.assertTrue(
            any("is not terminal for a finished attempt" in line for line in logs.output),
            f"a non-terminal claim was rewritten silently: {logs.output!r}",
        )

    def test_completed_producer_status_is_untouched(self):
        envelope = self._envelope_for("w-completed", "completed")
        self.assertEqual(envelope["status"], "completed")


if __name__ == "__main__":
    unittest.main()
