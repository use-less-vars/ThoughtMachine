"""Unread-completion counter on the worker job registry.

A finished background worker writes its result into the registry and notifies
nobody.  The counter exists so that completion cannot be lost: the registry
keeps a count of completions nobody has consumed yet, and a reader can ask how
many are outstanding without having been listening at the moment each one
landed.

This module pins the counter arithmetic AND the semantics ``complete()``
already had for a job id that is unknown or already terminal -- the
expectations below were read out of tools/workspace/job_registry.py, not
invented.

Hermetic: no LLM, no Docker, no ~/.thoughtmachine, no sleeps, no threads of its
own.  Only the public registry surface is used.

Run:  python3 -m pytest tests/test_job_registry_completions_unread.py -q
"""

import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import tools.workspace.job_registry as jr  # noqa: E402
from tools.workspace.job_registry import WorkerJobRegistry  # noqa: E402


class _SilentBus:
    """Minimal event bus stand-in: accepts subscriptions, never publishes."""

    def __init__(self, *a, **k):
        self._callbacks = []

    def subscribe(self, event_type, callback):
        self._callbacks.append(callback)

    def publish(self, *a, **k):
        return None


def _registry():
    """A fresh, subscribed registry no global singleton shares."""
    reg = WorkerJobRegistry(event_bus=_SilentBus())
    reg.ensure_subscribed()
    return reg


class TestUnreadCompletions(unittest.TestCase):
    """Count completions, then hand them to a reader exactly once."""

    def test_fresh_registry_reports_zero_unread(self):
        self.assertEqual(_registry().completions_unread(), 0)

    def test_one_completion_is_one_unread(self):
        reg = _registry()
        reg.complete("job-1", {"content": "one"})
        self.assertEqual(reg.completions_unread(), 1)

    def test_two_completions_are_two_unread(self):
        reg = _registry()
        reg.complete("job-1", {"content": "one"})
        reg.complete("job-2", {"content": "two"})
        self.assertEqual(reg.completions_unread(), 2)

    def test_clear_returns_two_then_reports_zero(self):
        reg = _registry()
        reg.complete("job-1", {"content": "one"})
        reg.complete("job-2", {"content": "two"})
        self.assertEqual(reg.clear_completions_unread(), 2)
        self.assertEqual(reg.completions_unread(), 0)
        # Nothing left to return on a second clear.
        self.assertEqual(reg.clear_completions_unread(), 0)

    def test_unknown_job_id_still_records_a_completion(self):
        """Observed behaviour: an unknown job id IS counted.

        ``complete()`` only skips the write when the record EXISTS and is
        already terminal; an unknown id falls into the create-on-demand branch
        and returns a completed record, so the completion is genuinely
        recorded and the counter moves by one.
        """
        reg = _registry()
        rec = reg.complete("job-never-registered", {"content": "one"})
        self.assertIsNotNone(rec)
        self.assertEqual(rec["status"], "completed")
        self.assertEqual(reg.completions_unread(), 1)

    def test_completing_an_already_terminal_job_is_not_counted(self):
        """Observed behaviour: a repeat completion is a no-op.

        ``complete()`` returns early with a deep copy of the existing record
        (only backfilling identity that is still empty) when the job is
        already terminal: the stored result is NOT overwritten, so no
        completion is recorded and the counter stays where it was.
        """
        reg = _registry()
        reg.complete("job-1", {"content": "first"})
        reg.clear_completions_unread()
        again = reg.complete("job-1", {"content": "second"})
        self.assertEqual(again["result"], {"content": "first"})
        self.assertEqual(reg.completions_unread(), 0)


class TestCompletionLogSequence(unittest.TestCase):
    """The log is a gap-free, monotonically sequenced record of completions."""

    def test_a_fresh_registry_has_no_completions(self):
        reg = _registry()
        self.assertEqual(reg.completion_seq(), 0)
        self.assertEqual(reg.completions_since(0), [])
        self.assertEqual(reg.completions_dropped(), 0)

    def test_sequence_numbers_start_at_one_and_are_gap_free(self):
        reg = _registry()
        for name in ("job-1", "job-2", "job-3"):
            reg.complete(name, {"content": name})
        self.assertEqual(reg.completion_seq(), 3)
        self.assertEqual(
            [entry["seq"] for entry in reg.completions_since(0)], [1, 2, 3]
        )

    def test_cursor_returns_only_records_after_it(self):
        reg = _registry()
        for name in ("job-1", "job-2", "job-3"):
            reg.complete(name, {"content": name})
        self.assertEqual(
            [entry["job_id"] for entry in reg.completions_since(2)], ["job-3"]
        )
        self.assertEqual(reg.completions_since(3), [])

    def test_reading_does_not_advance_a_cursor(self):
        reg = _registry()
        reg.complete("job-1", {"content": "one"})
        first = reg.completions_since(0)
        second = reg.completions_since(0)
        self.assertEqual(first, second)
        self.assertEqual(reg.completion_seq(), 1)

    def test_returned_entries_are_copies(self):
        reg = _registry()
        reg.complete("job-1", {"content": "one"})
        entries = reg.completions_since(0)
        entries[0]["status"] = "tampered"
        entries[0]["job_id"] = "tampered"
        entries.append({"seq": 99})
        fresh = reg.completions_since(0)
        self.assertEqual(len(fresh), 1)
        self.assertEqual(fresh[0]["status"], "completed")
        self.assertEqual(fresh[0]["job_id"], "job-1")

    def test_entry_carries_the_job_identity_and_status(self):
        reg = _registry()
        record = reg.complete(
            "job-1",
            {"content": "one"},
            worker_name="worker-a",
            session_id="mine",
            instance_id="instance-1",
        )
        entries = reg.completions_since(0)
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(
            sorted(entry),
            [
                "completed_at",
                "instance_id",
                "job_id",
                "seq",
                "session_id",
                "status",
                "worker_name",
            ],
        )
        self.assertEqual(entry["job_id"], "job-1")
        self.assertEqual(entry["worker_name"], "worker-a")
        self.assertEqual(entry["session_id"], "mine")
        self.assertEqual(entry["instance_id"], "instance-1")
        self.assertEqual(entry["status"], "completed")
        self.assertEqual(entry["completed_at"], record["completed_at"])

    def test_session_filter_matches_the_jobs_rule(self):
        reg = _registry()
        reg.complete("job-mine", {"content": "a"}, session_id="mine")
        reg.complete("job-other", {"content": "b"}, session_id="other")
        reg.complete("job-anon", {"content": "c"})
        mine = reg.completions_since(0, session_id="mine")
        self.assertEqual([entry["job_id"] for entry in mine], ["job-mine", "job-anon"])
        # An unattributed record normalises to "" and stays readable.
        self.assertEqual(mine[1]["session_id"], "")
        # No session_id means no session filter at all.
        self.assertEqual(len(reg.completions_since(0)), 3)


class TestEveryTerminalizerRecordsOneCompletion(unittest.TestCase):
    """Each terminal transition records exactly one entry -- never zero, never two."""

    def test_repeat_complete_records_exactly_one_entry(self):
        reg = _registry()
        reg.complete("job-1", {"content": "first"})
        reg.complete("job-1", {"content": "second"})
        self.assertEqual(len(reg.completions_since(0)), 1)
        self.assertEqual(reg.completion_seq(), 1)

    def test_terminalize_records_one_entry_with_its_own_status(self):
        reg = _registry()
        reg.terminalize("job-1", "timeout")
        entries = reg.completions_since(0)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["status"], "timeout")
        self.assertEqual(entries[0]["job_id"], "job-1")
        self.assertEqual(reg.completions_unread(), 1)

    def test_second_terminalize_records_nothing(self):
        reg = _registry()
        reg.terminalize("job-1", "timeout")
        reg.terminalize("job-1", "paused")
        self.assertEqual(len(reg.completions_since(0)), 1)
        self.assertEqual(reg.completion_seq(), 1)
        self.assertEqual(reg.completions_unread(), 1)


class TestUnreadCounterAndLogStayInLockstep(unittest.TestCase):
    """One fact, two readers: clearing the counter must not disturb the log."""

    def test_clear_moves_the_counter_and_not_the_log(self):
        reg = _registry()
        for name in ("job-1", "job-2", "job-3"):
            reg.complete(name, {"content": name})
        self.assertEqual(reg.completions_unread(), 3)
        self.assertEqual(reg.clear_completions_unread(), 3)
        self.assertEqual(reg.completions_unread(), 0)
        self.assertEqual(reg.completion_seq(), 3)
        self.assertEqual(len(reg.completions_since(0)), 3)


class TestCompletionLogIsBounded(unittest.TestCase):
    """Eviction is declared loss: counted, and visible as a sequence gap."""

    def test_oldest_entry_is_evicted_and_counted(self):
        """The cap is patched on the MODULE SYMBOL, before the deque exists.

        ``job_registry`` imports the cap by value, so patching
        ``agent.config.defaults`` would change nothing the registry sees.
        """
        with mock.patch.object(jr, "COMPLETION_LOG_CAP", 2):
            reg = _registry()
        for name in ("job-1", "job-2", "job-3"):
            reg.complete(name, {"content": name})
        kept = reg.completions_since(0)
        self.assertEqual([entry["seq"] for entry in kept], [2, 3])
        self.assertEqual([entry["job_id"] for entry in kept], ["job-2", "job-3"])
        self.assertEqual(reg.completion_seq(), 3)
        self.assertEqual(reg.completions_dropped(), 1)
        # The LOG entry was lost, but every completion was still counted.
        self.assertEqual(reg.completions_unread(), 3)


if __name__ == "__main__":
    unittest.main()
