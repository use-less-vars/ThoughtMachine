"""
"Call Back" (``keep_running=True``) at the Worker TOOL boundary.

tests/test_worker_park_after_turn.py proves the MECHANISM on WorkerThread
(``request_park_after_turn`` / ``_enter_park_after_turn``).  This file proves
the three branches in ``Worker._action_stop`` that EXPOSE it to the agent
(``tools/workspace/worker_thread.py``), because a verb that is reachable from
the tool surface but untested is a verb we cannot ship.

  B1. CURRENT-SESSION path -- ``keep_running=True``:
      ``request_park_after_turn()`` IS called, ``t.stop()`` is NOT, the
      thread's ``_turn_cancel`` stays CLEAR, the thread's status is untouched
      (still running, not 'detached') and the envelope says the same:
      ``status`` == the thread's own status, ``park_after_turn`` True.
      Refusal sub-branch: ``request_park_after_turn()`` returns False (killed
      worker) -> ``park_after_turn`` False, ``status`` still the thread's own
      ('killed'), the "cannot be parked" message, ``stop()`` still NOT called,
      nothing written.

  B2. SWEEP path (``_resolve_worker_thread`` raised "is not running", the
      instances come from the same-session sweep): with ``keep_running=True``
      every instance is only ASKED to park -- no ``stop()``, no ``_turn_cancel``
      -- and the envelope reports ``status`` 'running' + ``park_after_turn``
      True, NOT 'detached'.  Refusal sub-branch: an instance whose
      ``request_park_after_turn()`` returns False is recorded as
      ``{"status": <its status>, "message": "killed; not parked"}`` and is
      skipped (no context save, no status write), so the code never claims a
      park it did not get.  The ENVELOPE follows the same rule: ``not_parked``
      counts the entries that were refused (or blew up), the message states
      both numbers as soon as they differ, ``status`` stays 'running' only
      while at least one park was actually booked, and a batch where NOTHING
      could be parked reports ``park_after_turn`` False and a status that is
      not 'running' -- the agent must never wait for a call back that cannot
      arrive.

  C.  CONTRAST (the behaviour that was there before the flag, and must stay):
      ``keep_running=False`` still DETACHES NOW -- ``stop()`` called, body
      parked as 'detached', ``_turn_cancel`` SET.

Hermetic: fake thread objects (recorders), a REAL Worker tool instance, no
LLM, no Docker, no sleeps.  Only the thread RESOLUTION is patched -- per test,
because resolution is what selects the branch.

Run:  python -m pytest tests/test_worker_call_back_tool.py -q
"""

import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.workspace.worker import Worker  # noqa: E402
import tools.workspace.worker_thread as worker_thread  # noqa: E402
from tools.workspace.worker_thread import _WorkerAmbiguityError  # noqa: E402

NAME = "w-callback"
SESSION = "sess-callback"
STATUS_RUNNING = "busy"   # a worker in the middle of its turn
STATUS_KILLED = "killed"


class FakeThread:
    """Recorder fake of the WorkerThread surface ``_action_stop`` touches.

    It models the two production facts the branches turn on:

    * ``stop()`` IS ``detach()``: it parks the body ('detached') and SETS
      ``_turn_cancel`` -- i.e. it throws the in-flight turn away
      (worker_thread.py:3667 docstring; proved by
      tests/test_worker_park_after_turn.py::...detach_does_set_the_turn_cancel_token).
    * ``request_park_after_turn()`` changes nothing but its own request flag
      and is REFUSED (False, no change) on a killed worker
      (worker_thread.py:3681-3686).
    """

    def __init__(self, name=NAME, session_id=SESSION, instance_id=1, killed=False):
        self.worker_name = name
        self.session_id = session_id
        self.instance_id = instance_id
        self.killed = killed
        self.status = STATUS_KILLED if killed else STATUS_RUNNING
        self.alive = True
        self._turn_cancel = threading.Event()
        self._worker_ctx = None
        self._park_after_turn = False
        self.calls = []

    # -- recorder ---------------------------------------------------
    def named(self, name):
        """How many times method *name* was called (0 = never)."""
        return sum(1 for call in self.calls if call == name)

    # -- the surface _action_stop uses -------------------------------
    def is_alive(self):
        self.calls.append("is_alive")
        return self.alive

    def request_park_after_turn(self):
        self.calls.append("request_park_after_turn")
        if self.killed:  # the same predicate production refuses on
            return False
        self._park_after_turn = True
        return True

    def stop(self):
        self.calls.append("stop")
        # detach(): parks AND cancels the turn in flight.
        self._turn_cancel.set()
        self.status = "detached"

    def _save_context(self):
        self.calls.append("_save_context")

    def _write_status_file(self):
        self.calls.append("_write_status_file")


class ExplodingThread(FakeThread):
    """A thread whose park request RAISES (the sweep's ``except`` branch)."""

    def request_park_after_turn(self):
        self.calls.append("request_park_after_turn")
        raise RuntimeError("park request blew up")


def make_tool(**kwargs):
    kwargs.setdefault("worker_name", NAME)
    kwargs.setdefault("session_id", SESSION)
    return Worker(action="stop", **kwargs)


def call_stop(tool, resolve=None, sweep=None, instance_id_expected=None):
    """Drive the REAL ``_action_stop`` with thread resolution patched."""
    patches = []
    if resolve is not None:
        patches.append(
            mock.patch.object(worker_thread, "_resolve_worker_thread", resolve)
        )
    if sweep is not None:
        patches.append(mock.patch.object(tool, "_find_all_worker_threads", sweep))
    for p in patches:
        p.start()
    try:
        return tool._action_stop([])
    finally:
        for p in reversed(patches):
            p.stop()


class TestCurrentSessionKeepRunning(unittest.TestCase):
    """B1 -- the exact-instance path: ASK to park, never detach now."""

    def test_keep_running_asks_for_the_park_and_never_calls_stop(self):
        thread = FakeThread()
        tool = make_tool(keep_running=True)
        resolve = mock.Mock(return_value=(thread, SESSION, 1))

        env = call_stop(tool, resolve=resolve)

        # Resolution was session-scoped and instance-agnostic (no id given).
        resolve.assert_called_once_with(NAME, instance_id=None, session_id=SESSION)
        # ASKED ...
        self.assertEqual(
            thread.named("request_park_after_turn"), 1,
            msg="keep_running=True must request the park-after-turn",
        )
        # ... and NEVER detached.
        self.assertEqual(
            thread.named("stop"), 0,
            msg="keep_running=True must not call stop() (that detaches now)",
        )
        self.assertFalse(
            thread._turn_cancel.is_set(),
            msg="a keep-running stop must not cancel the turn in flight",
        )
        self.assertTrue(thread._park_after_turn)
        self.assertEqual(
            thread.status, STATUS_RUNNING,
            msg="nothing parked the worker yet: it is still running",
        )
        self.assertEqual(thread.named("_write_status_file"), 1)

        # The ENVELOPE tells the same story.
        self.assertNotEqual(
            env["status"], "detached",
            msg="the envelope must not claim a park that has not happened",
        )
        self.assertEqual(env["status"], STATUS_RUNNING)
        self.assertIs(env["park_after_turn"], True)
        self.assertEqual(env["worker_name"], NAME)
        self.assertNotIn("detached_instances", env)

    def test_killed_worker_reports_cannot_be_parked(self):
        """Refusal sub-branch: the request is refused, so nothing is claimed."""
        thread = FakeThread(killed=True)
        tool = make_tool(keep_running=True)

        env = call_stop(
            tool, resolve=mock.Mock(return_value=(thread, SESSION, 1))
        )

        self.assertEqual(thread.named("request_park_after_turn"), 1)
        self.assertEqual(
            thread.named("stop"), 0,
            msg="a refusal must not degrade into an immediate detach",
        )
        self.assertFalse(thread._park_after_turn)
        self.assertFalse(thread._turn_cancel.is_set())
        self.assertEqual(thread.status, STATUS_KILLED)
        self.assertEqual(
            thread.named("_write_status_file"), 0,
            msg="a refused park changes nothing, including the status file",
        )

        self.assertIs(
            env["park_after_turn"], False,
            msg="a killed worker cannot be parked later; the envelope must say so",
        )
        self.assertEqual(env["status"], STATUS_KILLED)
        self.assertNotEqual(env["status"], "detached")
        self.assertIn("cannot be parked", env["message"])
        self.assertIn("killed", env["message"])


class TestSweepKeepRunning(unittest.TestCase):
    """B2 -- the same-session sweep: every instance is only ASKED."""

    def test_every_swept_instance_is_asked_and_none_is_stopped(self):
        inst1 = FakeThread(instance_id=1)
        inst2 = FakeThread(instance_id=2)
        tool = make_tool(keep_running=True)
        resolve = mock.Mock(
            side_effect=_WorkerAmbiguityError(f"Worker '{NAME}' is not running")
        )
        sweep = mock.Mock(return_value=[(SESSION, inst1), (SESSION, inst2)])

        env = call_stop(tool, resolve=resolve, sweep=sweep)

        # The sweep is SESSION-SCOPED: another session's worker is not ours.
        sweep.assert_called_once_with(NAME, session_id=SESSION)
        for inst in (inst1, inst2):
            self.assertEqual(inst.named("request_park_after_turn"), 1)
            self.assertEqual(
                inst.named("stop"), 0,
                msg="keep_running=True must not stop a swept instance",
            )
            self.assertFalse(inst._turn_cancel.is_set())
            self.assertEqual(inst.status, STATUS_RUNNING)

        self.assertEqual(
            env["status"], "running",
            msg="the swept instances keep running; the envelope must not claim 'detached'",
        )
        self.assertNotEqual(env["status"], "detached")
        self.assertIs(env["park_after_turn"], True)
        self.assertEqual(
            env["detached_instances"],
            [
                {"session_id": SESSION, "status": STATUS_RUNNING},
                {"session_id": SESSION, "status": STATUS_RUNNING},
            ],
        )

    def test_killed_instance_is_recorded_as_not_parked(self):
        healthy = FakeThread(instance_id=1)
        dead = FakeThread(instance_id=2, killed=True)
        tool = make_tool(keep_running=True)
        resolve = mock.Mock(
            side_effect=_WorkerAmbiguityError(f"Worker '{NAME}' is not running")
        )
        sweep = mock.Mock(return_value=[(SESSION, healthy), (SESSION, dead)])

        env = call_stop(tool, resolve=resolve, sweep=sweep)

        # Refused: asked once, stopped never, untouched.
        self.assertEqual(dead.named("request_park_after_turn"), 1)
        self.assertEqual(dead.named("stop"), 0)
        self.assertEqual(dead.status, STATUS_KILLED)
        self.assertFalse(dead._park_after_turn)
        self.assertEqual(
            dead.named("_save_context"), 0,
            msg="the refusal must take the early-out, not the park bookkeeping",
        )
        self.assertEqual(dead.named("_write_status_file"), 0)

        # ... and RECORDED as such -- a killed instance is never a clean park.
        self.assertEqual(
            env["detached_instances"][1],
            {
                "session_id": SESSION,
                "status": STATUS_KILLED,
                "message": "killed; not parked",
            },
            msg="the killed instance must be reported as not parked",
        )
        self.assertNotIn("park_after_turn", env["detached_instances"][1])

        # The healthy sibling still gets its park booked normally.
        self.assertEqual(
            env["detached_instances"][0],
            {"session_id": SESSION, "status": STATUS_RUNNING},
        )
        self.assertEqual(healthy.named("request_park_after_turn"), 1)
        self.assertEqual(healthy.named("stop"), 0)
        self.assertEqual(healthy.named("_save_context"), 1)

    def test_mixed_batch_claims_only_the_parks_it_actually_booked(self):
        """The envelope must never claim more instances than it parked.

        One healthy instance + one killed instance: the batch is NOT a clean
        park, so the message has to state both numbers and the ``not_parked``
        count has to name the one that will never call back.
        """
        healthy = FakeThread(instance_id=1)
        dead = FakeThread(instance_id=2, killed=True)
        tool = make_tool(keep_running=True)
        resolve = mock.Mock(
            side_effect=_WorkerAmbiguityError(f"Worker '{NAME}' is not running")
        )
        sweep = mock.Mock(return_value=[(SESSION, healthy), (SESSION, dead)])

        env = call_stop(tool, resolve=resolve, sweep=sweep)

        # One park WAS booked, so the call back is real for that one ...
        self.assertIs(env["park_after_turn"], True)
        self.assertEqual(env["status"], "running")
        # ... and the other one is counted, not swallowed.
        self.assertEqual(
            env["not_parked"], 1,
            msg="the killed instance must be counted as not parked",
        )
        # Both numbers are in the message ...
        self.assertIn("1 instance(s)", env["message"])
        self.assertIn("could NOT be parked", env["message"])
        # ... and the single park is never generalised to the whole batch.
        self.assertNotIn(
            f"2 instance(s) of worker '{NAME}'",
            env["message"],
            msg="the envelope must not claim the killed instance keeps running",
        )
        # The RECORD stays complete and honest (unchanged shape).
        self.assertEqual(
            env["detached_instances"],
            [
                {"session_id": SESSION, "status": STATUS_RUNNING},
                {
                    "session_id": SESSION,
                    "status": STATUS_KILLED,
                    "message": "killed; not parked",
                },
            ],
        )

    def test_batch_where_nothing_can_be_parked_claims_no_running_worker(self):
        """Refusals AND failures both mean "no call back": say so plainly."""
        killed = FakeThread(instance_id=1, killed=True)
        exploding = ExplodingThread(instance_id=2)
        tool = make_tool(keep_running=True)
        resolve = mock.Mock(
            side_effect=_WorkerAmbiguityError(f"Worker '{NAME}' is not running")
        )
        sweep = mock.Mock(return_value=[(SESSION, killed), (SESSION, exploding)])

        env = call_stop(tool, resolve=resolve, sweep=sweep)

        # Neither instance was detached now ...
        self.assertEqual(killed.named("stop"), 0)
        self.assertEqual(exploding.named("stop"), 0)
        self.assertEqual(exploding.named("_save_context"), 0)
        # ... but no park was booked either, so no call back is coming.
        self.assertIs(
            env["park_after_turn"], False,
            msg="nothing was parked: the envelope must not promise a call back",
        )
        self.assertNotEqual(
            env["status"], "running",
            msg="not one instance keeps running for us",
        )
        self.assertEqual(env["status"], "stopped")
        self.assertEqual(env["not_parked"], 2)
        self.assertIn("0 of 2 instance(s)", env["message"])
        self.assertNotIn("will park", env["message"])
        # Both non-parks are still on the record, one of each kind.
        self.assertEqual(len(env["detached_instances"]), 2)
        self.assertEqual(
            env["detached_instances"][0],
            {
                "session_id": SESSION,
                "status": STATUS_KILLED,
                "message": "killed; not parked",
            },
        )
        self.assertIn("error", env["detached_instances"][1])


class TestWithoutKeepRunningStillDetachesNow(unittest.TestCase):
    """C -- the pre-existing behaviour: stop means detach NOW.

    These two tests are the baseline the ``keep_running`` branches are a
    divergence FROM: they pass with or without the flag's branches, which is
    exactly why they prove the divergence is the flag and not some other edit.
    """

    def test_current_session_path_detaches_and_cancels_the_turn(self):
        thread = FakeThread()
        tool = make_tool(keep_running=False)

        env = call_stop(
            tool, resolve=mock.Mock(return_value=(thread, SESSION, 1))
        )

        self.assertEqual(thread.named("stop"), 1)
        self.assertEqual(thread.named("request_park_after_turn"), 0)
        self.assertTrue(
            thread._turn_cancel.is_set(),
            msg="detach() abandons the in-flight turn; that is the 'stop now' contract",
        )
        self.assertEqual(thread.status, "detached")
        self.assertEqual(env["status"], "detached")
        self.assertNotIn("park_after_turn", env)
        self.assertEqual(thread.named("_save_context"), 1)
        self.assertEqual(thread.named("_write_status_file"), 1)

    def test_sweep_path_detaches_each_instance(self):
        inst1 = FakeThread(instance_id=1)
        inst2 = FakeThread(instance_id=2)
        tool = make_tool(keep_running=False)
        resolve = mock.Mock(
            side_effect=_WorkerAmbiguityError(f"Worker '{NAME}' is not running")
        )

        env = call_stop(
            tool,
            resolve=resolve,
            sweep=mock.Mock(return_value=[(SESSION, inst1), (SESSION, inst2)]),
        )

        for inst in (inst1, inst2):
            self.assertEqual(inst.named("stop"), 1)
            self.assertEqual(inst.named("request_park_after_turn"), 0)
            self.assertTrue(inst._turn_cancel.is_set())
            self.assertEqual(inst.status, "detached")
        self.assertEqual(env["status"], "detached")
        self.assertNotIn("park_after_turn", env)
        self.assertEqual(
            env["detached_instances"],
            [
                {"session_id": SESSION, "status": "detached"},
                {"session_id": SESSION, "status": "detached"},
            ],
        )


if __name__ == "__main__":
    unittest.main()
