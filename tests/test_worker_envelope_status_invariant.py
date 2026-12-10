"""Envelope status invariant -- a finished attempt never publishes a null status.

Load-bearing pin for the backstop in ``WorkerThread.run()``
(tools/workspace/worker_thread.py:7071-7079).  A producer that answers a
query and then terminates with ``status=None`` must not have that null
forwarded into the reply envelope, because the envelope status is a terminal
claim and every reader downstream degrades a missing one toward success:
JobRegistry only advances on ``TERMINAL_STATUSES``, the ``_JOB_TERMINAL``
check skips a null status, and ``_reply_terminal_status()`` falls back to
"completed".  Each reader then guesses, and the guesses disagree.

``test_null_producer_status_is_published_as_terminal`` drives a real
``WorkerThread.run()`` with such a producer and drains the window the
envelope is actually published into.  Remove the backstop and it fails with
``status: None`` on the published envelope; keep the producer honest (as
agent.py now is) and the backstop is never reached.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent.config.defaults import TERMINAL_STATUSES  # noqa: E402
from tools.workspace.job_registry import WorkerJobRegistry  # noqa: E402
from tools.workspace.worker import WorkerThread  # noqa: E402

_WS = "ws-envelope-status"
SYS_PROMPT = "You are a helpful worker assistant."
# worker_thread.py:911 -- logger = logging.getLogger("tools.workspace.worker")
WORKER_LOGGER = "tools.workspace.worker"

NULL_STATUS_WARNING = "refusing to publish a null reply status"
NULL_STATUS_REMEDY = "publishing 'completed', the status this attempt evidences"


class _FakeEventBus:
    """Callable stand-in for agent.events.EventBus (no real subscription)."""

    def __init__(self, *a, **k):
        pass

    def publish(self, *a, **k):
        return None


class _RecordingBus:
    """Records published events and dispatches them to subscribers."""

    def __init__(self):
        self.events = []
        self._callbacks = []

    def subscribe(self, event_type, callback):
        self._callbacks.append(callback)

    def publish(self, evt):
        self.events.append(evt)
        for cb in list(self._callbacks):
            try:
                cb(evt)
            except Exception:
                pass


class _FinishedProducer:
    """Agent stand-in for a FINISHED attempt with a controllable status claim.

    Same shape as the fake in tests/test_worker_jobs.py: ``process_query``
    yields one ``agent_responded`` terminal and stops.  Deliberately has NO
    ``state`` attribute: worker.py gates the per-query state reset on
    ``hasattr(self._agent, 'state')``.
    """

    def __init__(self, status=None):
        self._status = status

    def process_query(self, query):
        yield {
            "type": "agent_responded",
            "content": "final answer",
            "reasoning": "r",
            "status": self._status,
            "confidence": None,
            "meta": None,
        }


def make_thread(workspace_dir, name="w-envelope", timeout=60, session_id="s1"):
    return WorkerThread(
        workspace_id=_WS,
        name=name,
        definition={"system_prompt": SYS_PROMPT},
        agent_config={"model": "gpt-4o"},
        workspace_dir=Path(workspace_dir),
        session_id=session_id,
        timeout_seconds=timeout,
    )


class _WorkerRunBase(unittest.TestCase):
    """Runs a real WorkerThread with an injected producer; event plumbing faked."""

    def setUp(self):
        self.fake_bus = _RecordingBus()
        patchers = [
            mock.patch("tools.workspace.worker.EventBus", new=_FakeEventBus),
            mock.patch("tools.workspace.worker.register_worker_event_bus",
                       new=lambda *a, **k: None),
            mock.patch("tools.workspace.worker.unregister_worker_event_bus",
                       new=lambda *a, **k: None),
            mock.patch("tools.workspace.worker.global_event_bus", new=self.fake_bus),
        ]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)
        registry = WorkerJobRegistry(event_bus=self.fake_bus)
        registry.ensure_subscribed()
        reg_patcher = mock.patch("tools.workspace.worker._WORKER_JOB_REGISTRY",
                                 new=registry)
        reg_patcher.start()
        self.addCleanup(reg_patcher.stop)
        super().setUp()

    def _published_envelope(self, producer):
        """Run one query through the real run() loop; return the envelope it published."""
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp)
            thread._agent = producer
            thread._input_queue.put(("job-env", "hello", None))
            thread._input_queue.put(None)
            thread.start()
            thread.join(timeout=15)
            self.assertFalse(thread.is_alive(), "worker thread did not exit")
            payloads = []
            while not thread._output_queue.empty():
                payloads.append(thread._output_queue.get_nowait())
        self.assertTrue(payloads, "worker published no reply on the output queue")
        envelopes = [
            json.loads(p) for p in payloads
            if isinstance(p, str) and p.lstrip().startswith("{")
        ]
        envelopes = [e for e in envelopes if isinstance(e, dict) and "content" in e]
        self.assertTrue(envelopes, f"no envelope among published payloads: {payloads!r}")
        return envelopes[-1]


class TestEnvelopeStatusInvariant(_WorkerRunBase):
    def test_null_producer_status_is_published_as_terminal(self):
        """A null claim from a finished attempt must not survive to the envelope."""
        with self.assertLogs(WORKER_LOGGER, level="WARNING") as captured:
            envelope = self._published_envelope(_FinishedProducer(status=None))

        self.assertIn(
            envelope.get("status"), TERMINAL_STATUSES,
            f"published envelope status {envelope.get('status')!r} is not terminal; "
            f"TERMINAL_STATUSES={TERMINAL_STATUSES}",
        )
        self.assertEqual(envelope.get("status"), "completed", envelope)

        logged = "\n".join(captured.output)
        self.assertIn(NULL_STATUS_WARNING, logged, logged)
        self.assertIn(NULL_STATUS_REMEDY, logged, logged)

    def test_producer_claim_is_forwarded_unchanged(self):
        """A real (non-null) producer claim is forwarded, never rewritten."""
        envelope = self._published_envelope(_FinishedProducer(status="timeout"))
        self.assertEqual(envelope.get("status"), "timeout", envelope)


if __name__ == "__main__":
    unittest.main()
