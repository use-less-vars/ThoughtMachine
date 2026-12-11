"""Worker-job completions projected into ONE typed system notice per turn.

A background worker that finishes while nobody is listening writes its result
into the worker job registry (``tools/workspace/job_registry.py``) and tells
nobody.  Slice 3 of the signal hub turns that log into ONE advisory row in the
transcript, at the turn boundary, right after the queued notices are drained
(``tools/workspace/notice_delivery.py::deliver_completion_notices``).

What is pinned here, and why each case is a real loss if it breaks:

* nothing pending  -> no notice, no sink call, no cursor movement;
* N pending        -> exactly ONE notice, however many jobs finished;
* the SAME turn run twice -> the notice is NOT repeated (the cursor);
* a sink that cannot append -> the notice is QUEUED, not lost, and the queued
  text is delivered exactly once on the next drain;
* a REFUSED projection -> the cursor does NOT move, so the completions are
  offered again instead of vanishing;
* a completion for ANOTHER session is not announced here, and neither is
  one that carries NO session id: a notice is an active push into a
  conversation, so it must never cross sessions or land in whoever happens
  to take the next turn;
* nothing ever reaches the bridge's query queue: a completion notice is an
  advisory row, never a turn;
* a long batch is summarised ("and N more") without dropping the cursor past
  the entries it did not name.

Hermetic: fresh ``WorkerJobRegistry`` per test (never the process singleton,
except the one bridge test that must go through the real drain), the control
ledger is stubbed so nothing is written to the vault, no LLM, no Docker, no
threads of this module's own.

Run:  python3 -m pytest tests/test_notice_delivery_completions.py -q
"""

import logging
import queue
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import tools.workspace.notice_delivery as nd  # noqa: E402
from tools.workspace.job_registry import WorkerJobRegistry  # noqa: E402
from tools.workspace.notice_delivery import (  # noqa: E402
    COMPLETION_NOTICE_KIND,
    DELIVERED,
    NOTICE_STATUSES,
    QUEUED,
    REFUSED,
    clear_pending_notices,
    completions_cursor,
    deliver_completion_notices,
    drain_notices,
    pending_notices,
    reset_completions_cursor,
)

SID = "session-completions"
OTHER = "session-other"
WORKSPACE = "ws-completions"


class _SilentBus:
    """Minimal event bus stand-in: accepts subscriptions, never publishes."""

    def __init__(self, *a, **k):
        self._callbacks = []

    def subscribe(self, event_type, callback):
        self._callbacks.append(callback)

    def publish(self, *a, **k):
        return None


def _registry():
    """A fresh registry no global singleton shares."""
    reg = WorkerJobRegistry(event_bus=_SilentBus())
    reg.ensure_subscribed()
    return reg


class _Sink:
    """A delivery sink: records every (text, kind) and answers a verdict."""

    def __init__(self, verdict=DELIVERED):
        self.verdict = verdict
        self.calls = []

    def __call__(self, text, kind):
        self.calls.append((text, kind))
        if isinstance(self.verdict, BaseException):
            raise self.verdict
        return self.verdict

    @property
    def texts(self):
        return [text for text, _kind in self.calls]


def _unattributed_info(captured):
    """The INFO records that report unattributed completions, and nothing else."""
    return [
        record
        for record in captured.records
        if record.levelno == logging.INFO
        and "carry no session id" in record.getMessage()
    ]


class _CompletionCase(unittest.TestCase):
    """Shared hermetic scaffolding: clean queue, clean cursors, no ledger I/O."""

    def setUp(self):
        clear_pending_notices()
        for session in (SID, OTHER):
            reset_completions_cursor(session)
        # The control ledger writes one line per fate under the vault; stubbing
        # it keeps this file from leaving receipts behind (and lets a test
        # assert the fate WAS recorded without touching disk).
        self.ledger = mock.MagicMock(name="record")
        patcher = mock.patch.object(nd, "record", self.ledger)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        clear_pending_notices()
        for session in (SID, OTHER):
            reset_completions_cursor(session)


class TestProjectionContract(_CompletionCase):
    """One call, at most one notice, and the cursor is the whole story."""

    def test_nothing_pending_is_silent_and_moves_nothing(self):
        sink = _Sink()
        outcomes = deliver_completion_notices(
            SID, workspace_id=WORKSPACE, registry=_registry(), deliver=sink
        )
        self.assertEqual(outcomes, [])
        self.assertEqual(sink.calls, [])
        self.assertEqual(completions_cursor(SID), 0)
        self.assertEqual(pending_notices(SID), ())

    def test_one_completion_becomes_one_worker_completed_notice(self):
        reg = _registry()
        reg.complete(
            "job-1",
            {"content": "done"},
            worker_name="worker-alpha",
            session_id=SID,
            instance_id="inst-7",
        )
        sink = _Sink()

        outcomes = deliver_completion_notices(
            SID, workspace_id=WORKSPACE, registry=reg, deliver=sink
        )

        self.assertEqual([o.status for o in outcomes], [DELIVERED])
        self.assertEqual(outcomes[0].kind, COMPLETION_NOTICE_KIND)
        self.assertEqual(len(sink.calls), 1)
        text, kind = sink.calls[0]
        self.assertEqual(kind, COMPLETION_NOTICE_KIND)
        self.assertIn("worker-alpha", text)
        self.assertIn("(completed)", text)
        self.assertIn("inst-7", text)
        # The exact cursor rule: the highest projected ``seq``.
        self.assertEqual(completions_cursor(SID), reg.completion_seq())
        self.assertEqual(completions_cursor(SID), 1)

    def test_the_same_completions_are_never_announced_twice(self):
        reg = _registry()
        reg.complete("job-1", {"content": "done"}, worker_name="w", session_id=SID)
        sink = _Sink()

        first = deliver_completion_notices(
            SID, workspace_id=WORKSPACE, registry=reg, deliver=sink
        )
        second = deliver_completion_notices(
            SID, workspace_id=WORKSPACE, registry=reg, deliver=sink
        )

        self.assertEqual(len(first), 1)
        self.assertEqual(second, [])
        self.assertEqual(len(sink.calls), 1)
        self.assertEqual(completions_cursor(SID), 1)

    def test_two_completions_are_ONE_notice(self):
        reg = _registry()
        reg.complete("job-1", {"content": "one"}, worker_name="w1", session_id=SID)
        reg.complete("job-2", {"content": "two"}, worker_name="w2", session_id=SID)
        sink = _Sink()

        outcomes = deliver_completion_notices(
            SID, workspace_id=WORKSPACE, registry=reg, deliver=sink
        )

        self.assertEqual([o.status for o in outcomes], [DELIVERED])
        self.assertEqual(len(sink.calls), 1, "one notice per turn, not one per job")
        text = sink.calls[0][0]
        self.assertIn("2 worker job(s)", text)
        self.assertIn("w1", text)
        self.assertIn("w2", text)
        self.assertEqual(completions_cursor(SID), 2)

    def test_a_long_batch_is_summarised_and_the_cursor_passes_all_of_it(self):
        reg = _registry()
        for index in range(1, 4):
            reg.complete(
                f"job-{index}",
                {"content": str(index)},
                worker_name=f"w{index}",
                session_id=SID,
            )
        sink = _Sink()

        deliver_completion_notices(
            SID, workspace_id=WORKSPACE, registry=reg, deliver=sink, max_listed=2
        )

        self.assertEqual(len(sink.calls), 1)
        text = sink.calls[0][0]
        self.assertIn("3 worker job(s)", text)
        self.assertIn("w2", text)
        self.assertNotIn("w3", text, "the third job is summarised, not listed")
        self.assertIn("and 1 more", text)
        # The cursor names the whole batch, not just the listed part, so the
        # unnamed entry is not re-announced forever.
        self.assertEqual(completions_cursor(SID), 3)

    def test_only_this_session_completions_are_projected(self):
        reg = _registry()
        reg.complete("job-mine", {"content": "a"}, worker_name="mine", session_id=SID)
        reg.complete("job-theirs", {"content": "b"}, worker_name="theirs", session_id=OTHER)
        sink = _Sink()

        deliver_completion_notices(
            SID, workspace_id=WORKSPACE, registry=reg, deliver=sink
        )

        text = sink.calls[0][0]
        self.assertIn("mine", text)
        self.assertNotIn("theirs", text)
        self.assertEqual(completions_cursor(SID), 1)
        self.assertEqual(completions_cursor(OTHER), 0)
        self.assertLess(
            completions_cursor(SID),
            reg.completion_seq(),
            "the cursor does not jump past another session's completion",
        )
        self.assertEqual(
            [entry["job_id"] for entry in reg.completions_since(0, session_id=OTHER)],
            ["job-theirs"],
            "the other session's completion is still unread, waiting for its turn",
        )

    def test_an_unattributed_completion_is_never_announced(self):
        """No session id -> no transcript.  A notice is a PUSH, not a read.

        The registry's per-session read deliberately keeps unattributed
        entries ("never deny what cannot be attributed").  For a notice that
        rule would announce one session's work in somebody else's turn, so the
        projection partitions instead: nothing is attributable here, so nothing
        is said and nothing moves.
        """
        reg = _registry()
        reg.complete("job-nobody", {"content": "done"}, worker_name="orphan")
        sink = _Sink()

        outcomes = deliver_completion_notices(
            SID, workspace_id=WORKSPACE, registry=reg, deliver=sink
        )

        self.assertEqual(outcomes, [])
        self.assertEqual(sink.calls, [])
        self.assertEqual(completions_cursor(SID), 0)
        self.assertEqual(pending_notices(SID), ())
        self.assertEqual(completions_cursor(OTHER), 0)

    def test_an_unattributed_completion_does_not_ride_along_with_an_attributed_one(self):
        reg = _registry()
        reg.complete("job-mine", {"content": "a"}, worker_name="mine", session_id=SID)
        reg.complete("job-nobody", {"content": "b"}, worker_name="orphan")
        sink = _Sink()

        deliver_completion_notices(
            SID, workspace_id=WORKSPACE, registry=reg, deliver=sink
        )

        self.assertEqual(len(sink.calls), 1)
        text = sink.calls[0][0]
        self.assertIn("mine", text)
        self.assertNotIn("orphan", text, "an unattributed job is not this session's")
        self.assertIn("1 worker job(s)", text)
        # The cursor covers exactly the attributed entry, not the orphan above it.
        self.assertEqual(completions_cursor(SID), 1)
        self.assertEqual(reg.completion_seq(), 2)

    def test_the_unattributed_log_line_is_written_once_not_every_turn(self):
        """The log guard is a watermark: one line per completion, not per turn.

        An unattributed entry is never covered by a session cursor, so it sits
        above the cursor forever.  Reporting it on every turn would be noise,
        and noise is how the real signal gets ignored.
        """
        reg = _registry()
        reg.complete("job-nobody", {"content": "done"}, worker_name="orphan")
        sink = _Sink()

        with self.assertLogs(nd.logger, level="INFO") as captured:
            first = deliver_completion_notices(
                SID, workspace_id=WORKSPACE, registry=reg, deliver=sink
            )
            second = deliver_completion_notices(
                SID, workspace_id=WORKSPACE, registry=reg, deliver=sink
            )

        self.assertEqual(first, [])
        self.assertEqual(second, [])
        self.assertEqual(sink.calls, [])
        self.assertEqual(completions_cursor(SID), 0, "a log guard moves no cursor")
        self.assertEqual(len(_unattributed_info(captured)), 1)

    def test_a_new_unattributed_completion_is_reported_again(self):
        """A watermark, not a mute switch: a later unattributed job logs again."""
        reg = _registry()
        reg.complete("job-nobody-1", {"content": "a"}, worker_name="orphan-1")
        sink = _Sink()

        with self.assertLogs(nd.logger, level="INFO") as first_log:
            deliver_completion_notices(
                SID, workspace_id=WORKSPACE, registry=reg, deliver=sink
            )
        self.assertEqual(len(_unattributed_info(first_log)), 1)

        reg.complete("job-nobody-2", {"content": "b"}, worker_name="orphan-2")
        with self.assertLogs(nd.logger, level="INFO") as second_log:
            deliver_completion_notices(
                SID, workspace_id=WORKSPACE, registry=reg, deliver=sink
            )

        reported = _unattributed_info(second_log)
        self.assertEqual(len(reported), 1, "exactly the new one is reported")
        self.assertIn("1 NEW terminal job", reported[0].getMessage())
        self.assertEqual(sink.calls, [])
        self.assertEqual(completions_cursor(SID), 0)

    def test_a_later_completion_announces_only_the_new_one(self):
        reg = _registry()
        reg.complete("job-1", {"content": "one"}, worker_name="w1", session_id=SID)
        sink = _Sink()
        deliver_completion_notices(
            SID, workspace_id=WORKSPACE, registry=reg, deliver=sink
        )
        self.assertEqual(completions_cursor(SID), 1)

        reg.complete("job-2", {"content": "two"}, worker_name="w2", session_id=SID)
        deliver_completion_notices(
            SID, workspace_id=WORKSPACE, registry=reg, deliver=sink
        )

        self.assertEqual(len(sink.calls), 2)
        second = sink.calls[1][0]
        self.assertIn("w2", second)
        self.assertNotIn("w1", second, "the already-projected completion is not repeated")
        self.assertIn("1 worker job(s)", second)
        self.assertEqual(completions_cursor(SID), 2)

    def test_an_unusable_session_id_is_silent(self):
        sink = _Sink()
        for bad in (None, "", "   ", 17, mock.MagicMock()):
            self.assertEqual(
                deliver_completion_notices(bad, registry=_registry(), deliver=sink), []
            )
        self.assertEqual(sink.calls, [])


class TestQueuedAndRefusedFates(_CompletionCase):
    """QUEUED keeps the text; REFUSED keeps the completions pending."""

    def test_no_sink_queues_the_notice_and_the_next_drain_delivers_it_once(self):
        reg = _registry()
        reg.complete("job-1", {"content": "done"}, worker_name="w", session_id=SID)

        outcomes = deliver_completion_notices(
            SID, workspace_id=WORKSPACE, registry=reg, deliver=None
        )

        self.assertEqual([o.status for o in outcomes], [QUEUED])
        self.assertEqual(completions_cursor(SID), 1)
        queued = pending_notices(SID)
        self.assertEqual(len(queued), 1)
        self.assertEqual(queued[0].kind, COMPLETION_NOTICE_KIND)

        sink = _Sink()
        drained = drain_notices(SID, workspace_id=WORKSPACE, deliver=sink)
        self.assertEqual([o.status for o in drained], [DELIVERED])
        self.assertEqual(len(sink.calls), 1, "the queued notice is delivered once")

        # And the projection does not offer it a second time afterwards.
        self.assertEqual(
            deliver_completion_notices(
                SID, workspace_id=WORKSPACE, registry=reg, deliver=sink
            ),
            [],
        )
        self.assertEqual(len(sink.calls), 1)

    def test_a_raising_sink_queues_the_notice_and_advances_the_cursor(self):
        """A broken sink is an ANSWER ("not now"), not a lost completion.

        ``deliver_system_notice`` catches whatever the sink raises and queues
        the text, so the fate is ``queued`` -- the cursor moves, because the
        queue now holds the notice and the next drain will append it.
        """
        reg = _registry()
        reg.complete("job-1", {"content": "done"}, worker_name="w", session_id=SID)
        broken = _Sink(verdict=RuntimeError("transcript is gone"))

        outcomes = deliver_completion_notices(
            SID, workspace_id=WORKSPACE, registry=reg, deliver=broken
        )

        self.assertEqual([o.status for o in outcomes], [QUEUED])
        self.assertEqual(completions_cursor(SID), 1)
        self.assertEqual(len(pending_notices(SID)), 1)

        sink = _Sink()
        drain_notices(SID, workspace_id=WORKSPACE, deliver=sink)
        self.assertEqual(len(sink.calls), 1)
        self.assertIn("worker job(s)", sink.calls[0][0])

    def test_a_refused_projection_leaves_the_cursor_alone_and_offers_again(self):
        reg = _registry()
        reg.complete("job-1", {"content": "done"}, worker_name="w", session_id=SID)
        refused = nd.NoticeOutcome(
            status=REFUSED, session_id=SID, kind=COMPLETION_NOTICE_KIND, detail="forced"
        )
        sink = _Sink()

        with mock.patch.object(nd, "deliver_system_notice", return_value=refused) as fake:
            outcomes = deliver_completion_notices(
                SID, workspace_id=WORKSPACE, registry=reg, deliver=sink
            )

        fake.assert_called_once()
        self.assertEqual([o.status for o in outcomes], [REFUSED])
        self.assertEqual(completions_cursor(SID), 0, "a refusal must not consume them")
        self.assertEqual(sink.calls, [])
        self.assertEqual(pending_notices(SID), ())

        # Offered again on the next turn, and now it lands.
        again = deliver_completion_notices(
            SID, workspace_id=WORKSPACE, registry=reg, deliver=sink
        )
        self.assertEqual([o.status for o in again], [DELIVERED])
        self.assertEqual(len(sink.calls), 1)
        self.assertEqual(completions_cursor(SID), 1)

    def test_a_registry_that_cannot_be_read_is_not_fatal(self):
        broken = mock.MagicMock(name="registry")
        broken.completions_since.side_effect = RuntimeError("registry gone")
        sink = _Sink()

        outcomes = deliver_completion_notices(
            SID, workspace_id=WORKSPACE, registry=broken, deliver=sink
        )

        self.assertEqual(outcomes, [])
        self.assertEqual(sink.calls, [])
        self.assertEqual(completions_cursor(SID), 0)


class TestTurnBoundaryPin(_CompletionCase):
    """D8: the projection is an advisory row, never a queued query."""

    def test_the_bridge_drain_puts_nothing_on_the_query_queue(self):
        """The REAL ``WebAgentBridge.drain_pending_notices`` body, no query.

        The bridge instance is built with ``__new__`` so nothing but the four
        attributes the drain touches exists: bypassing ``__init__`` keeps this
        hermetic (no forwarder, no config manager, no session store), and the
        method under test is the real one, unbound, not a copy.
        """
        from web_ui.backend.bridge import WebAgentBridge

        reg = _registry()
        reg.complete("job-1", {"content": "done"}, worker_name="w", session_id=SID)
        sink = _Sink()

        bridge = WebAgentBridge.__new__(WebAgentBridge)
        bridge._session_id = SID
        bridge._workspace_id = WORKSPACE
        bridge.append_system_notice = sink
        bridge._query_queue = queue.Queue()
        # The bridge drains the process singleton registry; the completion this
        # test needs is planted in the SHARED singleton -- or absent, in which
        # case the pin below still holds (nothing may be queued either way).
        with mock.patch.object(
            nd, "_get_worker_job_registry", return_value=reg, create=True
        ):
            outcomes = WebAgentBridge.drain_pending_notices(bridge)

        self.assertTrue(bridge._query_queue.empty())
        self.assertEqual(bridge._query_queue.qsize(), 0)
        for outcome in outcomes:
            self.assertIn(outcome.status, NOTICE_STATUSES)
        self.assertEqual(len(sink.calls), 1, "the completion reached the transcript")
        self.assertEqual(sink.calls[0][1], COMPLETION_NOTICE_KIND)
        self.assertEqual(completions_cursor(SID), 1)


if __name__ == "__main__":
    unittest.main()
