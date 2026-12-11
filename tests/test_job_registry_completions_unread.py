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

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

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


if __name__ == "__main__":
    unittest.main()
