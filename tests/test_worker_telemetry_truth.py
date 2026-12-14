"""Truth tests for worker telemetry: what it MEASURES, and WHERE A WALL CAME FROM.

Three defects, each of which let the runtime misreport its own state:

  1. ``telemetry.token_usage`` is the conversation's CONTEXT LENGTH (a level
     that compaction lowers), but its name reads as cumulative spend. The
     honest name ``context_tokens`` now sits beside it and ``token_usage``
     survives as a documented deprecated alias (the main agent's Worker
     envelope and older UIs still read that key).
  2. ``cut.cut_by == 'agent_turn_restriction'`` was emitted for ANY non-null
     restriction reason, so a reader could not tell a wall this turn HIT from
     a wall it INHERITED. ``restriction_origin`` ('new' | 'carried') is now
     derived from a measurement taken at turn start.
  3. Finding A: the per-query reset cleared ``restrictions_active`` and
     ``restriction_reason`` but left ``token_state``/``last_token_warning_state``
     at CRITICAL, so a re-query of a still-critical worker was re-restricted
     with NO ``token_warning`` event at all. The ladder is now re-derived from
     the level, and says so.

Run:  python3 -m pytest tests/test_worker_telemetry_truth.py -v \
          -p no:cacheprovider --timeout=20
"""

import inspect
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent.core.state import AgentState, TokenState  # noqa: E402
from tools.workspace import worker_thread as worker_thread_mod  # noqa: E402
from tools.workspace.worker import WorkerThread  # noqa: E402

SYS_PROMPT = "You are a helpful worker assistant."

#: Registry keys are workspace-scoped; a started WorkerThread must name its own.
_WS = "ws-test"


@pytest.fixture(autouse=True)
def _pin_thread_mode(monkeypatch):
    # These tests pin the THREAD path: process mode cannot pickle these doubles.
    monkeypatch.setenv("WORKER_RUNTIME_MODE", "thread")


class _FakeEventBus:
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
        ]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)
        super().setUp()

    def _make_thread(self, tmp, agent):
        thread = WorkerThread(
            workspace_id=_WS,
            name="w-telemetry",
            definition={"system_prompt": SYS_PROMPT},
            agent_config={"model": "gpt-4o"},
            workspace_dir=Path(tmp),
            session_id="s1",
            timeout_seconds=60,
        )
        thread._agent = agent
        return thread

    def _run_turns(self, thread, per_turn):
        """Drive ``run()`` over one query per entry in ``per_turn``.

        ``per_turn`` is a list of callables ``turn(thread) -> events``; each is
        invoked as the body of that query's tool loop.  Returns the list of
        decoded envelopes, one per query, plus the per-turn captured events.
        """
        captured = []

        def fake_run_tool_loop(self, query):
            turn = per_turn[len(captured)]
            captured.append(turn(self))
            self._respond_metadata = {"status": "ok"}
            self._last_elapsed_val = 1.0
            return None

        for _ in per_turn:
            thread._input_queue.put("query")
        thread._input_queue.put(None)

        with mock.patch.object(
            thread, "_run_tool_loop",
            new=fake_run_tool_loop.__get__(thread, WorkerThread),
        ):
            thread.run()

        envelopes = []
        while True:
            try:
                envelopes.append(json.loads(thread._output_queue.get_nowait()))
            except Exception:
                break
        return envelopes, captured


def _real_agent_state():
    """A REAL AgentState, so the token ladder is exercised, not simulated."""
    return AgentState(config=SimpleNamespace(
        token_monitor_warning_threshold=100,
        token_monitor_critical_threshold=200,
    ))


# ── 1. CONTEXT LENGTH, not spend ────────────────────────────────────────────


class TestContextTokensNotSpend(_RunSafetyPatches):
    def test_context_tokens_and_token_usage_agree(self):
        with tempfile.TemporaryDirectory() as tmp:
            thread = self._make_thread(tmp, SimpleNamespace(state=_real_agent_state()))

            def turn(th):
                th._final_token_usage = 1234
                return []

            envelopes, _ = self._run_turns(thread, [turn])
            telemetry = envelopes[0]["telemetry"]
            self.assertEqual(telemetry["context_tokens"], 1234)
            self.assertEqual(telemetry["token_usage"], 1234)
            self.assertEqual(telemetry["context_tokens"], telemetry["token_usage"])

    def test_both_names_documented_as_context_length(self):
        # Documentation at the definition site is the deliverable, so it is
        # asserted against the source: the honest name and the alias must be
        # described as CONTEXT LENGTH, and the alias must be marked deprecated.
        src = inspect.getsource(worker_thread_mod)
        self.assertIn('"context_tokens"', src)
        self.assertIn("DEPRECATED ALIAS of ``context_tokens``", src)
        self.assertIn("CONTEXT LENGTH", src)
        self.assertIn("NOT cumulative and NOT spend", src)

    def test_max_token_usage_documented_as_context_cap(self):
        # ``max_token_usage`` is a context-size cap wearing a spend-cap name.
        # It is documented as such (renaming the public kwarg is a bigger
        # change than this fix), and the doc must say it is not spend.
        src = inspect.getsource(worker_thread_mod)
        self.assertIn("A CONTEXT-SIZE cap (max tokens allowed in the conversation), NOT a", src)
        self.assertIn("is not cumulative spend", src)

    def test_envelope_shape_unchanged(self):
        # (d) Nothing else in the envelope changed shape: every key that was
        # there before is still there, at both levels.
        state = _real_agent_state()
        with tempfile.TemporaryDirectory() as tmp:
            thread = self._make_thread(tmp, SimpleNamespace(state=state))

            def turn(th):
                th._final_token_usage = 500
                return th._agent.state.update_token_state(500)

            envelopes, _ = self._run_turns(thread, [turn])
            envelope = envelopes[0]
            for key in ("content", "status", "confidence", "meta", "telemetry"):
                self.assertIn(key, envelope, envelope)
            telemetry = envelope["telemetry"]
            for key in ("elapsed_seconds", "tool_call_count", "timeout_triggered",
                        "token_usage", "restriction_reason", "cut"):
                self.assertIn(key, telemetry, telemetry)
            cut = telemetry["cut"]
            self.assertIsNotNone(cut)
            for key in ("requested_seconds", "effective_seconds", "clamped",
                        "clamped_by", "cut_by"):
                self.assertIn(key, cut, cut)
            self.assertEqual(cut["cut_by"], "agent_turn_restriction")


# ── 2./3. NEW vs CARRIED, and the silence is gone ───────────────────────────


class TestRestrictionOrigin(_RunSafetyPatches):
    def _cross_the_line(self, th):
        """Body of a turn that crosses CRITICAL mid-flight."""
        events = th._agent.state.update_token_state(500)
        th._final_token_usage = 500
        return events

    def test_turn_crossing_the_line_reports_new(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = _real_agent_state()
            thread = self._make_thread(tmp, SimpleNamespace(state=state))

            envelopes, captured = self._run_turns(thread, [self._cross_the_line])
            events = captured[0]
            self.assertTrue(
                any(e.get("type") == "token_warning" for e in events),
                f"the turn that crossed the line must warn: {events}",
            )
            telemetry = envelopes[0]["telemetry"]
            self.assertEqual(telemetry["restriction_reason"], "token")
            self.assertEqual(telemetry["restriction_origin"], "new")
            self.assertEqual(telemetry["cut"]["restriction_origin"], "new")
            self.assertEqual(telemetry["cut"]["cut_by"], "agent_turn_restriction")

    def test_requery_above_critical_is_carried_and_not_silent(self):
        # Finding A: query 1 drives the worker to CRITICAL.  Query 2 starts
        # with the restriction already on (-> 'carried') and, because the
        # ladder is re-derived from the level, it WARNS again instead of
        # silently re-restricting.
        with tempfile.TemporaryDirectory() as tmp:
            state = _real_agent_state()
            thread = self._make_thread(tmp, SimpleNamespace(state=state))

            envelopes, captured = self._run_turns(
                thread, [self._cross_the_line, self._cross_the_line]
            )

            first_events, second_events = captured
            self.assertTrue(
                any(e.get("type") == "token_warning" for e in first_events),
                f"first turn must warn: {first_events}",
            )
            # THE FINDING: the second turn used to emit NOTHING here.
            self.assertTrue(
                any(e.get("type") == "token_warning" for e in second_events),
                f"a re-query of a still-critical worker must not re-restrict "
                f"silently; events were {second_events}",
            )

            first, second = envelopes
            self.assertEqual(first["telemetry"]["restriction_origin"], "new")
            self.assertEqual(second["telemetry"]["restriction_origin"], "carried")
            self.assertEqual(second["telemetry"]["cut"]["restriction_origin"], "carried")
            # ... and the restriction really was re-applied, which is exactly
            # why its silence mattered.
            self.assertEqual(second["telemetry"]["restriction_reason"], "token")

    def test_state_is_rederived_from_level_after_reset(self):
        # The reset must leave the ladder able to report a WARNING-band
        # conversation again, not only one at CRITICAL.
        with tempfile.TemporaryDirectory() as tmp:
            state = _real_agent_state()
            thread = self._make_thread(tmp, SimpleNamespace(state=state))

            envelopes, captured = self._run_turns(
                thread,
                [
                    self._cross_the_line,                       # 500 -> CRITICAL
                    lambda th: th._agent.state.update_token_state(150),  # WARNING band
                ],
            )
            second_events = captured[1]
            self.assertTrue(
                any(e.get("type") == "token_warning" for e in second_events),
                f"a dropped-back-to-WARNING context must warn once: {second_events}",
            )
            # WARNING band is not a restriction, so there is no origin to name
            # -- the null is the report, not a missing value.
            self.assertIsNone(envelopes[1]["telemetry"]["restriction_reason"])
            self.assertIsNone(envelopes[1]["telemetry"]["restriction_origin"])

    def test_free_turn_reports_no_origin(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = _real_agent_state()
            thread = self._make_thread(tmp, SimpleNamespace(state=state))

            def turn(th):
                th._final_token_usage = 10
                return th._agent.state.update_token_state(10)

            envelopes, _ = self._run_turns(thread, [turn])
            telemetry = envelopes[0]["telemetry"]
            self.assertIsNone(telemetry["restriction_reason"])
            self.assertIsNone(telemetry["restriction_origin"])
            self.assertIsNone(telemetry["cut"])

    def test_per_query_reset_clears_the_token_ladder(self):
        # Direct assertion on the reset itself: a worker entering a query with
        # token_state/last_token_warning_state at CRITICAL must leave it able to
        # fire the next warning.
        with tempfile.TemporaryDirectory() as tmp:
            state = _real_agent_state()
            state.update_token_state(500)
            self.assertIs(state.token_state, TokenState.CRITICAL)
            thread = self._make_thread(tmp, SimpleNamespace(state=state))
            seen = {}

            def turn(th):
                seen["token_state"] = state.token_state
                seen["last_token_warning_state"] = state.last_token_warning_state
                seen["has_fired"] = state._token_warning_has_fired
                return []

            self._run_turns(thread, [turn])
            self.assertIs(seen["token_state"], TokenState.LOW)
            self.assertIs(seen["last_token_warning_state"], TokenState.LOW)
            self.assertIs(seen["has_fired"], False)
            # The carried flag was read BEFORE those gauges were cleared.
            self.assertIs(thread._restriction_carried_in, True)
