"""Event-fed terminal transitions must be VISIBLE as completions.

The WORKER_* feed used to reach ``worker_completed`` / ``worker_timeout`` /
``worker_error`` through ``update()``, which is a plain field write: the record
went terminal while ``completions_unread()`` stayed where it was and
``completions_since()`` returned nothing.

That mattered most for the two endings that have NO ``complete()`` /
``terminalize()`` call of their own -- a timed-out query and a failed one -- so
every completion reader (the notice cursor, the unread badge) was blind to
exactly the endings a user most needs to be told about.

Hermetic: no LLM, no Docker, no vault, no threads of its own.  The events go in
through the registry's REAL subscription (bus.publish -> _on_event), and only
the public read surface is asserted on.

Run:  python3 -m pytest tests/test_job_registry_event_completions.py -q
"""

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent.events import EventType, create_event  # noqa: E402
from tools.workspace.job_registry import WorkerJobRegistry  # noqa: E402


class _DispatchBus:
    """Minimal bus: records subscriptions and dispatches publishes to them."""

    def __init__(self):
        self._subs = {}

    def subscribe(self, event_type, callback):
        self._subs.setdefault(event_type, []).append(callback)

    def publish(self, event):
        for callback in list(self._subs.get(event.type, [])):
            callback(event)


def _registry():
    bus = _DispatchBus()
    reg = WorkerJobRegistry(event_bus=bus)
    assert reg.ensure_subscribed(), "registry did not subscribe to the fake bus"
    return reg, bus


def _publish(bus, type_name, **data):
    bus.publish(create_event(EventType(type_name), data=data))


class TestEventFedCompletionsAreRecorded(unittest.TestCase):
    """WHY: an event-only ending is still an ending the user must be told about."""

    def test_a_timeout_through_the_event_feed_is_one_visible_completion(self):
        reg, bus = _registry()
        reg.register("job-t", "w1", session_id="s1", instance_id=1)

        _publish(bus, "worker_timeout", query_id="job-t", worker_name="w1",
                 session_id="s1", reason="query_timeout")

        record = reg.job("job-t")
        self.assertEqual(record["status"], "timeout")
        self.assertIsNotNone(record["completed_at"])
        # ...and the completion readers can see it, which is the defect.
        self.assertEqual(reg.completions_unread(), 1)
        entries = reg.completions_since(0)
        self.assertEqual([e["job_id"] for e in entries], ["job-t"])
        self.assertEqual(entries[0]["status"], "timeout")
        self.assertEqual(entries[0]["session_id"], "s1")

    def test_an_error_through_the_event_feed_is_one_visible_completion(self):
        reg, bus = _registry()
        reg.register("job-e", "w1", session_id="s1", instance_id=1)

        _publish(bus, "worker_error", query_id="job-e", worker_name="w1",
                 session_id="s1", error="boom: provider exploded")

        record = reg.job("job-e")
        self.assertEqual(record["status"], "error")
        self.assertTrue(record["preview"].startswith("boom"))
        self.assertEqual(reg.completions_unread(), 1)
        self.assertEqual(
            [e["status"] for e in reg.completions_since(0)], ["error"]
        )

    def test_a_completion_event_after_complete_is_not_counted_twice(self):
        """The normal path already counted it: complete() runs, the event echoes."""
        reg, bus = _registry()
        reg.register("job-c", "w1", session_id="s1", instance_id=1)
        reg.complete("job-c", {"content": "final answer"},
                     worker_name="w1", session_id="s1")
        self.assertEqual(reg.completions_unread(), 1)

        _publish(bus, "worker_completed", query_id="job-c", worker_name="w1",
                 session_id="s1", status="completed", content="final answer")

        self.assertEqual(reg.completions_unread(), 1, "one job, one completion")
        self.assertEqual(reg.completion_seq(), 1)
        self.assertEqual(reg.job("job-c")["result"]["content"], "final answer")

    def test_running_and_partial_events_record_no_completion(self):
        """Only TERMINAL transitions count -- progress is not a completion."""
        reg, bus = _registry()
        reg.register("job-p", "w1", session_id="s1", instance_id=1)

        _publish(bus, "worker_running", query_id="job-p", worker_name="w1",
                 session_id="s1")
        # WorkerPartialResultEvent's own validator requires 'reason', so the
        # event cannot be constructed without it (it is schema, not behaviour).
        _publish(bus, "worker_partial_result", query_id="job-p", worker_name="w1",
                 session_id="s1", content="half an answer", reason="stopped")

        self.assertEqual(reg.job("job-p")["status"], "partial")
        self.assertEqual(reg.completions_unread(), 0)
        self.assertEqual(reg.completion_seq(), 0)
        self.assertEqual(reg.completions_since(0), [])

    def test_an_event_for_an_unknown_job_still_creates_nothing(self):
        """update()'s contract survives: events never mint a record.

        complete() is the only writer allowed to create one on demand, and
        letting a bare event do it would pre-empt the authoritative result
        envelope that a later complete() would then refuse to store.
        """
        reg, bus = _registry()

        _publish(bus, "worker_timeout", query_id="job-never-registered",
                 worker_name="w1", session_id="s1", reason="query_timeout")

        self.assertIsNone(reg.job("job-never-registered"))
        self.assertEqual(reg.completions_unread(), 0)


if __name__ == "__main__":
    unittest.main()
