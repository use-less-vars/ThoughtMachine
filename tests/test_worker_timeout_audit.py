"""
PHASE 2b — worker-timeout audit tests (no real LLM / no Docker / no source changes).

Audits worker timeout & force-respawn behaviour in tools/workspace/worker.py:

  1. Soft-timeout envelope: when _run_tool_loop returns None and the agent's
     state is CRITICAL+timeout, run() emits an envelope with status="timeout"
     and telemetry.timeout_triggered=True.
  2. Spawn auto-query 600s cutoff: when the first auto-query response does not
     arrive within SPAWN_QUEUE_TIMEOUT, _action_spawn returns an error dict
     ("did not respond within 600s", "still alive") instead of raising.
  3. Query action timeout: send_query raising TimeoutError returns an error
     dict with "Worker did not respond in time" + "still alive" note (no raise).
  4. Force-respawn reload: a worker with persisted context.json gets the NEW
     _initial_context appended as the first role='user' message (prefix
     "Initial context: ") — NOT as a second role='system' message, which
     LLMClient.ensure_system_prompt() deletes — and the NEW query
     auto-queued — NOT the old attempt query. If the previous attempt never
     completed (last_query != last_completed_query) and belongs to a different
     query, it is pruned before the merge (F1) so the conversation does not
     double; completed attempts are preserved. Dedupe case: identical initial
     context is NOT re-appended but the query is still re-queued.
  5. Paused-resume drain ordering: the new spawn query is enqueued FIRST (F4);
     a stale queued query is re-put at the TAIL and runs after the new query.
  6. Force-stop persist without compaction: to_persistable_dict() writes the
     full pre-summary conversation (no pruning), compact_after_summary() prunes.
  7. Context doubling prevented on reload (F1): an incomplete attempt for a
     different query is truncated from the last "Initial context" boundary
     before the fresh initial-context message is appended -> conversation
     stays bounded across repeated force-respawns.
  8. Generation guard (F2): every WorkerThread carries a monotonic generation
     token persisted in context.json; a thread whose generation is OLDER than
     the one already on disk has its _save_context() skipped (stale writer
     rejected) so a still-alive thread from a previous spawn cannot overwrite
     the replacement's file. Files without a generation read as 0.
  9. Stop-path compaction (F3): force-spawn finally, _action_stop finally and
     shutdown_workers compact summarized history (compact_after_summary())
     before _save_context() so a stop right after SummarizeTool does not
     persist pre-summary + summary + post-summary messages (~2x).

Run:  python3 -m pytest tests/test_worker_timeout_audit.py -v
      (or) python3 -m unittest tests.test_worker_timeout_audit -v
"""

_WS = "ws-test"

import json
import os
import pytest
import queue
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.workspace.worker import (  # noqa: E402
    Worker,
    WorkerThread,
    SPAWN_QUEUE_TIMEOUT,
    _worker_registry,
    _registry_lock,
)
from tools.workspace.worker_registry import key_matches  # noqa: E402
from agent.core.worker_context import WorkerContext  # noqa: E402
from thoughtmachine.timebudget import (  # noqa: E402
    CEILING_OWNER,
    TimeBudget,
)


@pytest.fixture(autouse=True)
def _pin_thread_mode(monkeypatch):
    # These tests pin the THREAD path: they exercise thread-path timeout logic,
    # not process spawning. Process mode cannot pickle a mock worker.
    monkeypatch.setenv("WORKER_RUNTIME_MODE", "thread")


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
    return WorkerThread(workspace_id=_WS, 
        name=name,
        definition={"system_prompt": SYS_PROMPT},
        agent_config={"model": "gpt-4o"},
        workspace_dir=Path(workspace_dir),
        session_id=session_id,
        timeout_seconds=timeout,
    )


def initial_ctx_msg(initial_context):
    return {
        # The brief must NOT be role='system': LLMClient.ensure_system_prompt()
        # deletes every non-``Summary of previous conversation:`` system message,
        # which silently dropped it before the model ever saw it.
        "role": "user",
        "content": f"Initial context: {json.dumps(initial_context, default=str, ensure_ascii=True)}",
    }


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
        ]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)
        super().setUp()


class TestSoftTimeoutEnvelope(_RunSafetyPatches):
    """Item (f) — envelope status='timeout' when soft timeout triggered."""

    def test_soft_timeout_envelope_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp, name="w-env")
            thread._agent = make_fake_agent("CRITICAL", "timeout")
            # Pre-fill queue: one real query, then None to stop the loop.
            thread._input_queue.put("query-1")
            thread._input_queue.put(None)

            def fake_run_tool_loop(self, query):
                # run()'s per-query reset cleared restriction_reason to None;
                # simulate the agent's own timeout-restriction being applied
                # before the timeout-detection snippet runs (worker.py L1076-1091).
                self._agent.state.restriction_reason = "timeout"
                agent_state = self._agent.state
                if (
                    hasattr(agent_state, "time_state")
                    and hasattr(agent_state.time_state, "value")
                    and agent_state.time_state.value == "CRITICAL"
                    and getattr(agent_state, "restriction_reason", None) == "timeout"
                ):
                    self._timeout_triggered = True
                self._last_elapsed_val = 12.3
                self._final_token_usage = self.get_current_context_tokens()
                return None

            with mock.patch.object(thread, "_run_tool_loop", new=fake_run_tool_loop.__get__(thread, WorkerThread)):
                thread.run()

            raw = thread._output_queue.get_nowait()
            envelope = json.loads(raw)
            self.assertEqual(envelope["status"], "timeout")
            self.assertIs(envelope["telemetry"]["timeout_triggered"], True)
            self.assertEqual(envelope["content"], "Worker finished with no output.")
            self.assertIsNotNone(envelope["telemetry"]["elapsed_seconds"])
            self.assertEqual(envelope["telemetry"]["token_usage"], thread._final_token_usage)


class TestSpawnAutoQueryCutoff(unittest.TestCase):
    """Item (d) — spawn auto-query 600s cutoff returns error dict, no raise."""

    def test_spawn_auto_query_600s_cutoff(self):
        tool = Worker(action="spawn", worker_name="w-spawn",
                      context={"query": "auto task"}, session_id="s1")
        tool._find_worker = mock.Mock(return_value={"name": "w-spawn"})
        tool._build_agent_config = mock.Mock(return_value={})
        with tempfile.TemporaryDirectory() as tmp:
            tool._resolve_ws_dir = mock.Mock(return_value=Path(tmp))
            fake_thread = mock.MagicMock()
            fake_thread._output_queue.get.side_effect = queue.Empty
            fake_thread._last_elapsed.return_value = None
            try:
                with mock.patch("tools.workspace.worker.WorkerThread", return_value=fake_thread):
                    result = tool._action_spawn([], "ws-1")
            finally:
                with _registry_lock:
                    _worker_registry.pop(("s1", "w-spawn", 1, "ws-1"), None)

            self.assertIn("did not respond within 600s", result["error"])
            self.assertIn("still alive", result["note"])
            self.assertIs(result["spawned"], True)
            self.assertEqual(result["worker_name"], "w-spawn")
            fake_thread._output_queue.get.assert_called_once_with(timeout=SPAWN_QUEUE_TIMEOUT)


class TestQueryActionTimeout(unittest.TestCase):
    """Item (e) — query action TimeoutError -> error dict, no raise."""

    def test_query_action_timeout_returns_error(self):
        tool = Worker(action="query", worker_name="w-query",
                      worker_query="hello", session_id="s1")
        fake = mock.MagicMock()
        fake.is_alive.return_value = True
        fake.last_heartbeat = None  # heartbeat falsy -> generic timeout branch
        fake.send_query.side_effect = TimeoutError(
            "Worker 'w-query' did not respond within 300.0s"
        )
        fake._last_elapsed.return_value = None
        fake._manual_only_pause = False  # explicit: bare MagicMock auto-creates truthy attrs
        with _registry_lock:
            _worker_registry[("s1", "w-query", 1, _WS)] = fake
        try:
            result = tool._action_query([])
        finally:
            with _registry_lock:
                _worker_registry.pop(("s1", "w-query", 1, _WS), None)

        self.assertIn("error", result)
        self.assertIn("Worker 'w-query' did not respond within 300.0s", result["error"])
        self.assertIn("stopped cooperatively", result["note"])
        self.assertIn("Re-spawn", result["note"])
        self.assertEqual(result["worker_name"], "w-query")
        fake.send_query.assert_called_once_with("hello", timeout=300.0)
        # PHASE 2.1a: the timeout branch TERMINATES (kill); stop() only detaches.
        fake.kill.assert_called_once()
        fake.stop.assert_not_called()
        fake._cleanup_worker_containers.assert_called_once()


class TestForceRespawnReload(_RunSafetyPatches):
    """Item (a) — loaded-context merge: NEW query queued; an incomplete
    attempt for a different query is pruned (F1)."""

    def _write_context(self, thread, ctx, status="busy",
                       last_query=None, last_completed_query=None):
        thread._worker_dir.mkdir(parents=True, exist_ok=True)
        data = {
            **ctx.to_persistable_dict(),
            "status": status,
            "error": None,
            "last_heartbeat": None,
            "last_query": last_query,
            "last_completed_query": last_completed_query,
        }
        (thread._worker_dir / "context.json").write_text(
            json.dumps(data), encoding="utf-8"
        )

    def _run_and_get_queue(self, thread):
        # Pre-fill None so the loop breaks right after the auto-queued query.
        thread._input_queue.put(None)
        thread.run()
        return list(thread._input_queue.queue)

    def test_force_respawn_queues_new_query_not_old(self):
        # Previous spawn attempt ("OLD QUERY") was cut short by a soft
        # timeout: last_query is set but last_completed_query is None.
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp, name="w-r")
            ctx = WorkerContext(
                session_id="s1",
                worker_name="w-r",
                user_history=[
                    {"role": "system", "content": SYS_PROMPT},
                    initial_ctx_msg({"query": "OLD QUERY", "config": {"v": 1}}),
                    {"role": "user", "content": "old attempt query"},
                    {"role": "assistant", "content": "old attempt partial work"},
                ],
            )
            self._write_context(
                thread, ctx, status="busy",
                last_query="OLD QUERY", last_completed_query=None,
            )
            thread._initial_context = {"query": "NEW QUERY", "config": {"x": 1}}
            thread._agent = make_fake_agent()

            queued = self._run_and_get_queue(thread)

            # Auto-queued item is the NEW query, not the old attempt.
            # (The pre-filled None stop-sentinel is consumed by run()'s loop.)
            self.assertEqual(queued, ["NEW QUERY"])
            # F1: the previous attempt never completed (last_query !=
            # last_completed_query) and belongs to a different query, so it is
            # pruned BEFORE the new initial-context message is merged. The
            # loaded history collapses to just the system prompt + fresh IC.
            history = thread._worker_ctx.user_history
            self.assertEqual(
                [m["content"] for m in history],
                [
                    SYS_PROMPT,
                    initial_ctx_msg({"query": "NEW QUERY", "config": {"x": 1}})["content"],
                ],
            )
            self.assertIn("Initial context", history[-1]["content"])
            self.assertIn("NEW QUERY", history[-1]["content"])
            # Old attempt messages dropped — no context doubling.
            self.assertFalse(any(m["content"] == "old attempt query" for m in history))
            self.assertFalse(any(m["content"] == "old attempt partial work" for m in history))

    def test_force_respawn_dedupe_identical_initial_context(self):
        init1 = {"query": "OLD QUERY", "config": {"v": 1}}
        init1_msg = initial_ctx_msg(init1)
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp, name="w-r2")
            ctx = WorkerContext(
                session_id="s1",
                worker_name="w-r2",
                user_history=[
                    {"role": "system", "content": SYS_PROMPT},
                    init1_msg,
                    {"role": "user", "content": "old attempt query"},
                    {"role": "assistant", "content": "old attempt partial work"},
                ],
            )
            self._write_context(
                thread, ctx, status="busy",
                last_query="OLD QUERY", last_completed_query=None,
            )
            # Same initial context as before -> dedupe must skip re-append...
            thread._initial_context = dict(init1)
            thread._agent = make_fake_agent()

            queued = self._run_and_get_queue(thread)

            # ...but the query is STILL re-queued (unconditional auto-queue).
            self.assertEqual(queued, ["OLD QUERY"])
            # F1: same query as the previous (incomplete) attempt -> no
            # truncation; the history is kept intact for the retry.
            self.assertEqual(len(thread._worker_ctx.user_history), 4)

    def test_two_respawns_bounded_growth(self):
        """F1 regression: repeated force-respawns never accumulate stale attempts."""
        with tempfile.TemporaryDirectory() as tmp:
            # Respawn #1: incomplete Q1 attempt -> run with Q2.
            thread1 = make_thread(tmp, name="w-r2a")
            ctx1 = WorkerContext(
                session_id="s1",
                worker_name="w-r2a",
                user_history=[
                    {"role": "system", "content": SYS_PROMPT},
                    initial_ctx_msg({"query": "Q1", "config": {"v": 1}}),
                    {"role": "user", "content": "attempt-1 query"},
                    {"role": "assistant", "content": "attempt-1 partial work"},
                ],
            )
            self._write_context(
                thread1, ctx1, status="busy",
                last_query="Q1", last_completed_query=None,
            )
            thread1._initial_context = {"query": "Q2", "config": {"v": 2}}
            thread1._agent = make_fake_agent()

            queued1 = self._run_and_get_queue(thread1)
            self.assertEqual(queued1, ["Q2"])
            self.assertEqual(
                [m["content"] for m in thread1._worker_ctx.user_history],
                [SYS_PROMPT, initial_ctx_msg({"query": "Q2", "config": {"v": 2}})["content"]],
            )

            # Respawn #2: Q2 itself was cut short (incomplete attempt persisted)
            # -> run with Q3. History must stay bounded.
            thread2 = make_thread(tmp, name="w-r2b")
            ctx2 = WorkerContext(
                session_id="s1",
                worker_name="w-r2b",
                user_history=[
                    {"role": "system", "content": SYS_PROMPT},
                    initial_ctx_msg({"query": "Q2", "config": {"v": 2}}),
                    {"role": "user", "content": "attempt-2 query"},
                    {"role": "assistant", "content": "attempt-2 partial work"},
                ],
            )
            self._write_context(
                thread2, ctx2, status="busy",
                last_query="Q2", last_completed_query=None,
            )
            thread2._initial_context = {"query": "Q3", "config": {"v": 3}}
            thread2._agent = make_fake_agent()

            queued2 = self._run_and_get_queue(thread2)
            self.assertEqual(queued2, ["Q3"])
            # Bounded: still just [SYS_PROMPT, IC(Q3)] — without F1 every
            # prior attempt would accumulate (~3x growth here).
            self.assertEqual(
                [m["content"] for m in thread2._worker_ctx.user_history],
                [SYS_PROMPT, initial_ctx_msg({"query": "Q3", "config": {"v": 3}})["content"]],
            )


class TestResumeDrainStaleQueryTail(unittest.TestCase):
    """Item (b) — drain re-puts stale query at TAIL; the new query runs FIRST."""

    def test_resume_drain_stale_query_tail(self):
        q = queue.Queue()
        q.put("stale-real-query")
        # Exact drain logic from worker.py _action_spawn resume path (F4):
        # collect the first real (non-None) stale item, then enqueue the NEW
        # query first, then re-queue the stale one at the tail.
        stale_query = None
        try:
            while True:
                item = q.get_nowait()
                if item is not None:
                    stale_query = item
                    break
        except queue.Empty:
            pass
        q.put("new-query")
        if stale_query is not None:
            q.put(stale_query)
        self.assertEqual(list(q.queue), ["new-query", "stale-real-query"])
        # FIFO ordering => the NEW query is consumed FIRST; the stale work is
        # processed after it (previously the stale query ran first, delaying
        # the spawn's fresh query behind unfinished work).


class TestForceStopPersistsUncompactedSummary(unittest.TestCase):
    """Item (h) — persist keeps pre-summary msgs; only compact_after_summary prunes."""

    def test_force_stop_persists_uncompacted_summary(self):
        ctx = WorkerContext(session_id="t6")
        summary_msg = {
            "role": "system",
            "content": "Summary of previous conversation: done.",
            "summary": True,
        }
        ctx.user_history = [
            {"role": "system", "content": SYS_PROMPT},
            {"role": "user", "content": "user turn 1"},
            {"role": "assistant", "content": "assistant turn 1"},
            summary_msg,
        ]
        persisted = ctx.to_persistable_dict()
        # Persistence does NOT prune pre-summary messages.
        self.assertEqual(len(persisted["conversation"]), 4)
        self.assertTrue(any("user turn 1" in m["content"] for m in persisted["conversation"]))

        # compact_after_summary() is the only pruning mechanism.
        self.assertTrue(ctx.compact_after_summary())
        self.assertEqual(
            [m["content"] for m in ctx.user_history],
            [SYS_PROMPT, "Summary of previous conversation: done."],
        )
        persisted2 = ctx.to_persistable_dict()
        self.assertEqual(len(persisted2["conversation"]), 2)


class TestContextDoublingPreventedByTruncation(_RunSafetyPatches):
    """Item (a) extension — F1 truncation prevents ~2x doubling on reload."""

    def test_context_doubling_prevented_by_truncation(self):
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp, name="w-dbl")
            ctx = WorkerContext(
                session_id="s1",
                worker_name="w-dbl",
                user_history=[
                    {"role": "system", "content": SYS_PROMPT},
                    initial_ctx_msg({"query": "OLD", "config": {"v": 1}}),
                    {"role": "user", "content": "attempt-1 query"},
                    {"role": "assistant", "content": "attempt-1 partial work"},
                ],
            )
            thread._worker_dir.mkdir(parents=True, exist_ok=True)
            (thread._worker_dir / "context.json").write_text(
                json.dumps({**ctx.to_persistable_dict(), "status": "busy",
                            "error": None, "last_heartbeat": None,
                            "last_query": "OLD",
                            "last_completed_query": None}),
                encoding="utf-8",
            )
            thread._initial_context = {"query": "NEW", "config": {"v": 2}}
            thread._agent = make_fake_agent()
            thread._input_queue.put(None)
            thread.run()

            history = thread._worker_ctx.user_history
            # F1: incomplete attempt for a different query ("OLD") pruned
            # before the fresh initial-context message was merged -> no
            # doubling (2 msgs, same as a fresh worker).
            self.assertEqual(
                [m["content"] for m in history],
                [
                    SYS_PROMPT,
                    initial_ctx_msg({"query": "NEW", "config": {"v": 2}})["content"],
                ],
            )
            self.assertEqual(list(thread._input_queue.queue), ["NEW"])


class TestGenerationGuard(_RunSafetyPatches):
    """F2 — generation token guards context.json against stale writers."""

    def test_save_context_writes_generation(self):
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp, name="w-gen")
            thread._worker_ctx = WorkerContext(session_id="s1")
            thread._worker_ctx.user_history = [
                {"role": "system", "content": SYS_PROMPT},
                {"role": "user", "content": "hello"},
            ]
            thread._save_context()
            data = json.loads(
                (thread._worker_dir / "context.json").read_text(encoding="utf-8")
            )
            self.assertEqual(data.get("generation"), thread._generation)
            self.assertGreaterEqual(thread._generation, 1)

    def test_stale_thread_save_rejected(self):
        # A thread with an OLDER generation must not overwrite a context.json
        # that already carries a NEWER generation (the replacement's file).
        with tempfile.TemporaryDirectory() as tmp:
            owner = make_thread(tmp, name="w-gen2")
            owner._worker_ctx = WorkerContext(session_id="s1")
            owner._worker_ctx.user_history = [
                {"role": "system", "content": SYS_PROMPT},
                {"role": "user", "content": "owner content"},
            ]
            owner._save_context()
            original = (owner._worker_dir / "context.json").read_text(encoding="utf-8")

            stale = make_thread(tmp, name="w-gen2")
            stale._generation = owner._generation - 1  # simulate older thread
            stale._worker_ctx = WorkerContext(session_id="s1")
            stale._worker_ctx.user_history = [
                {"role": "system", "content": SYS_PROMPT},
                {"role": "user", "content": "stale overwrite attempt"},
            ]
            stale._save_context()
            after = (stale._worker_dir / "context.json").read_text(encoding="utf-8")
            self.assertEqual(after, original)
            self.assertIn("owner content", after)
            self.assertNotIn("stale overwrite attempt", after)

    def test_load_context_restores_generation(self):
        # A thread that loads a context.json written by a newer generation
        # keeps its own (higher) generation so its own saves are not rejected.
        with tempfile.TemporaryDirectory() as tmp:
            first = make_thread(tmp, name="w-gen3")
            first._worker_ctx = WorkerContext(session_id="s1")
            first._worker_ctx.user_history = [
                {"role": "system", "content": SYS_PROMPT},
                {"role": "user", "content": "hello"},
            ]
            first._generation = 7
            first._save_context()

            reloaded = make_thread(tmp, name="w-gen3")
            ctx = reloaded._load_context()
            self.assertIsNotNone(ctx)
            self.assertGreaterEqual(reloaded._generation, 7)

    def test_legacy_context_without_generation_writable(self):
        # Backward compat: context.json without a "generation" key reads as 0,
        # so a thread with generation >= 1 can still write it.
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp, name="w-gen4")
            thread._worker_dir.mkdir(parents=True, exist_ok=True)
            legacy = {
                "session_id": "s1",
                "worker_name": "w-gen4",
                "turn_count": 1,
                "conversation": [{"role": "user", "content": "legacy"}],
                "total_input_tokens": 0,
                "total_output_tokens": 0,
                "status": "busy",
            }
            (thread._worker_dir / "context.json").write_text(
                json.dumps(legacy), encoding="utf-8"
            )
            thread._worker_ctx = WorkerContext(session_id="s1")
            thread._worker_ctx.user_history = [
                {"role": "system", "content": SYS_PROMPT},
                {"role": "user", "content": "new content"},
            ]
            thread._save_context()
            data = json.loads(
                (thread._worker_dir / "context.json").read_text(encoding="utf-8")
            )
            self.assertIn("new content",
                          [m["content"] for m in data["conversation"]])
            self.assertEqual(data.get("generation"), thread._generation)


class TestStopPathCompacts(_RunSafetyPatches):
    """F3 — stop paths compact summarized history before persisting."""

    def test_stop_path_save_compacts(self):
        # A force-stop right after SummarizeTool must NOT persist the
        # pre-summary messages (~2x); the real _action_stop path is exercised.
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp, name="w-stop")
            ctx = WorkerContext(session_id="s1")
            ctx.user_history = [
                {"role": "system", "content": SYS_PROMPT},
                {"role": "user", "content": "pre-summary turn"},
                {"role": "assistant", "content": "pre-summary reply"},
                {"role": "system", "content": "Summary of previous conversation: done.",
                 "summary": True},
                {"role": "user", "content": "post-summary turn"},
            ]
            thread._worker_ctx = ctx
            thread._save_context()  # pre-stop state on disk (uncompacted)

            tool = Worker(action="stop", worker_name="w-stop", session_id="s1")
            with _registry_lock:
                _worker_registry[("s1", "w-stop", 1, thread.workspace_id)] = thread
            try:
                tool._action_stop([])
            finally:
                with _registry_lock:
                    _worker_registry.pop(("s1", "w-stop", 1, thread.workspace_id), None)

            data = json.loads(
                (thread._worker_dir / "context.json").read_text(encoding="utf-8")
            )
            persisted = data["conversation"]
            # Pruned: leading system prompt + last summary + post-summary msgs.
            self.assertEqual(
                [m["content"] for m in persisted],
                [SYS_PROMPT, "Summary of previous conversation: done.",
                 "post-summary turn"],
            )


class _FakeWlmSupervisor:
    """Duck-typed WorkerSupervisor for worker.py delegation tests."""

    def __init__(self, current_query_id=None, abandoned=None, completed=None):
        self.current_query_id = current_query_id
        self.soft_timeout_warning_emitted = False
        self.execution_tracker = SimpleNamespace(register=lambda **kw: None)
        self._abandoned = list(abandoned or [])
        self._completed = list(completed or [])
        self.pause_calls = []
        self.resume_calls = []
        self.stop_calls = []

    def abandoned_query_ids(self):
        return list(self._abandoned)

    def completed_query_ids(self):
        return list(self._completed)

    def pause(self, *, manual_only: bool = False):
        self.pause_calls.append(True)

    def resume(self):
        self.resume_calls.append(True)

    def stop(self):
        self.stop_calls.append(True)


class TestWlmWorkerDelegation(_RunSafetyPatches):
    """WLM flag-on delegation from WorkerThread: envelope query_id,
    pause/resume/stop forwarding, and abandoned-attempt pruning on merge."""

    def _write_context(self, thread, ctx, status="busy",
                       last_query=None, last_completed_query=None):
        thread._worker_dir.mkdir(parents=True, exist_ok=True)
        data = {
            **ctx.to_persistable_dict(),
            "status": status,
            "error": None,
            "last_heartbeat": None,
            "last_query": last_query,
            "last_completed_query": last_completed_query,
        }
        (thread._worker_dir / "context.json").write_text(
            json.dumps(data), encoding="utf-8"
        )

    def _run_and_get_queue(self, thread):
        # Pre-fill None so the loop breaks right after the auto-queued query.
        thread._input_queue.put(None)
        thread.run()
        return list(thread._input_queue.queue)

    def test_wlm_envelope_includes_query_id_flag_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp, name="w-wlm-env")
            thread._agent_config_dict = {
                "model": "gpt-4o",
                "session_config": {"use_workspace_lifecycle_manager": True},
            }
            thread._wlm = _FakeWlmSupervisor(current_query_id="q_test")
            thread._agent = make_fake_agent()

            def fake_run_tool_loop(self, query):
                self._last_elapsed_val = 1.0
                self._final_token_usage = self.get_current_context_tokens()
                return "done"

            thread._input_queue.put("query-1")
            thread._input_queue.put(None)
            with mock.patch.object(thread, "_run_tool_loop",
                                   new=fake_run_tool_loop.__get__(thread, WorkerThread)):
                thread.run()
            env = json.loads(thread._output_queue.get_nowait())
            self.assertEqual(env["query_id"], "q_test")

    def test_wlm_envelope_no_query_id_flag_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp, name="w-wlm-env2")
            thread._agent = make_fake_agent()

            def fake_run_tool_loop(self, query):
                self._last_elapsed_val = 1.0
                self._final_token_usage = self.get_current_context_tokens()
                return "done"

            thread._input_queue.put("query-1")
            thread._input_queue.put(None)
            with mock.patch.object(thread, "_run_tool_loop",
                                   new=fake_run_tool_loop.__get__(thread, WorkerThread)):
                thread.run()
            env = json.loads(thread._output_queue.get_nowait())
            self.assertNotIn("query_id", env)

    def test_wlm_pause_delegation_flag_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp, name="w-wlm-pause")
            thread._agent_config_dict = {
                "model": "gpt-4o",
                "session_config": {"use_workspace_lifecycle_manager": True},
            }
            thread._wlm = _FakeWlmSupervisor()
            thread.pause()
            self.assertEqual(thread._wlm.pause_calls, [True])

    def test_wlm_resume_delegation_flag_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp, name="w-wlm-resume")
            thread._agent_config_dict = {
                "model": "gpt-4o",
                "session_config": {"use_workspace_lifecycle_manager": True},
            }
            thread._wlm = _FakeWlmSupervisor()
            thread.resume()
            self.assertEqual(thread._wlm.resume_calls, [True])

    def test_wlm_kill_delegation_flag_on(self):
        # PHASE 2.1a: WLM stop delegation moved from stop() (now a detach,
        # which must NOT reclaim containers) to kill().
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp, name="w-wlm-stop")
            thread._agent_config_dict = {
                "model": "gpt-4o",
                "session_config": {"use_workspace_lifecycle_manager": True},
            }
            thread._wlm = _FakeWlmSupervisor()
            thread.kill()
            self.assertEqual(thread._wlm.stop_calls, [True])

    def test_wlm_prune_abandoned_attempt_flag_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp, name="w-wlm-prune")
            thread._agent_config_dict = {
                "model": "gpt-4o",
                "session_config": {"use_workspace_lifecycle_manager": True},
            }
            thread._wlm = _FakeWlmSupervisor(abandoned=["q_old1"])
            ctx = WorkerContext(
                session_id="s1",
                worker_name="w-wlm-prune",
                user_history=[
                    {"role": "system", "content": SYS_PROMPT},
                    initial_ctx_msg({"query": "OLD QUERY", "config": {"v": 1}}),
                    {"role": "user", "content": "old attempt query"},
                    {"role": "assistant", "content": "old attempt partial work"},
                ],
            )
            self._write_context(thread, ctx, status="busy",
                                last_query="OLD QUERY", last_completed_query=None)
            data = json.loads((thread._worker_dir / "context.json").read_text(encoding="utf-8"))
            data["last_query_id"] = "q_old1"
            (thread._worker_dir / "context.json").write_text(json.dumps(data), encoding="utf-8")
            thread._initial_context = {"query": "NEW QUERY", "config": {"x": 1}}
            thread._agent = make_fake_agent()
            queued = self._run_and_get_queue(thread)
            self.assertEqual(queued, ["NEW QUERY"])
            self.assertEqual(
                [m["content"] for m in thread._worker_ctx.user_history],
                [SYS_PROMPT,
                 initial_ctx_msg({"query": "NEW QUERY", "config": {"x": 1}})["content"]],
            )

    def test_wlm_prune_falls_back_to_f1_flag_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp, name="w-f1-off")
            ctx = WorkerContext(
                session_id="s1",
                worker_name="w-f1-off",
                user_history=[
                    {"role": "system", "content": SYS_PROMPT},
                    initial_ctx_msg({"query": "OLD QUERY", "config": {"v": 1}}),
                    {"role": "user", "content": "old attempt query"},
                ],
            )
            self._write_context(thread, ctx, status="busy",
                                last_query="OLD QUERY", last_completed_query=None)
            data = json.loads((thread._worker_dir / "context.json").read_text(encoding="utf-8"))
            data["last_query_id"] = "q_old1"
            (thread._worker_dir / "context.json").write_text(json.dumps(data), encoding="utf-8")
            thread._initial_context = {"query": "OLD QUERY", "config": {"v": 1}}
            thread._agent = make_fake_agent()
            queued = self._run_and_get_queue(thread)
            self.assertEqual(queued, ["OLD QUERY"])
            # Same-query reload: F1 keeps the loaded context intact (no
            # duplicate initial-context message, no pruning) -> 3 entries.
            self.assertEqual(len(thread._worker_ctx.user_history), 3)


class TestTimeoutDoesNotPoisonNextQuery(_RunSafetyPatches):
    """A soft timeout on one query must not poison the next query:
    _timeout_triggered is reset per query, the next reply is delivered with
    status None / telemetry.timeout_triggered False, and the next query is
    recorded as last_completed_query."""

    def test_timeout_then_successful_query(self):
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp, name="w-no-poison")
            thread._agent = make_fake_agent("CRITICAL", "timeout")
            thread._input_queue.put("query-1")
            thread._input_queue.put("query-2")
            thread._input_queue.put(None)

            def fake_run_tool_loop(self, query):
                if query == "query-1":
                    # run()'s per-query reset cleared restriction_reason to
                    # None; simulate the agent's own timeout-restriction being
                    # applied before the timeout-detection snippet runs.
                    self._agent.state.restriction_reason = "timeout"
                    agent_state = self._agent.state
                    if (
                        hasattr(agent_state, "time_state")
                        and hasattr(agent_state.time_state, "value")
                        and agent_state.time_state.value == "CRITICAL"
                        and getattr(agent_state, "restriction_reason", None) == "timeout"
                    ):
                        self._timeout_triggered = True
                    self._last_elapsed_val = 12.3
                    self._final_token_usage = self.get_current_context_tokens()
                    return None
                self._last_elapsed_val = 1.0
                self._final_token_usage = self.get_current_context_tokens()
                return "reply-2"

            with mock.patch.object(
                thread, "_run_tool_loop",
                new=fake_run_tool_loop.__get__(thread, WorkerThread),
            ):
                thread.run()

            raw1 = thread._output_queue.get_nowait()
            env1 = json.loads(raw1)
            self.assertEqual(env1["status"], "timeout")
            self.assertIs(env1["telemetry"]["timeout_triggered"], True)
            self.assertEqual(env1["content"], "Worker finished with no output.")

            raw2 = thread._output_queue.get_nowait()
            env2 = json.loads(raw2)
            self.assertEqual(env2["content"], "reply-2")
            # A finished, non-timeout attempt must EVIDENCE its terminal status: a null
            # made the envelope claim nothing while downstream readers degraded it
            # inconsistently (JobRegistry skips a null, _reply_terminal_status invents
            # "completed"), so assert the evidenced status exactly, not null.
            self.assertEqual(env2["status"], "completed")
            self.assertIs(env2["telemetry"]["timeout_triggered"], False)
            self.assertEqual(thread._last_completed_query, "query-2")



class _InitialContextHelpers(_RunSafetyPatches):
    """Shared helpers for the initial-context ('briefing') delivery tests."""

    def _run_fresh_thread(self, workspace_dir, initial_context, name="w-ic"):
        """Run a brand-new WorkerThread with the given _initial_context.

        The stop sentinel is pre-filled so run() builds the fresh
        WorkerContext (system prompt + 'Initial context:' message), auto-queues
        the query, and then breaks out of the loop without running it.
        """
        thread = make_thread(workspace_dir, name=name)
        thread._initial_context = initial_context
        thread._agent = make_fake_agent()
        thread._input_queue.put(None)
        thread.run()
        return thread

    def _spawn_string_context(self, workspace_dir, context,
                              assign_after_construction=False):
        """Drive the real Worker._action_spawn with a string `context`.

        The WorkerThread is replaced by a MagicMock so nothing actually spawns;
        the object under test is the initial-context coercion in _action_spawn.

        ``assign_after_construction`` sets ``.context`` AFTER the pydantic model
        exists, which bypasses the ``coerce_context`` before-validator (pydantic
        v2 does not validate plain assignment). That is the only way to reach
        _action_spawn with a raw string, and it must not be dropped either.
        """
        tool = Worker(action="spawn", worker_name="w-str",
                      context=None if assign_after_construction else context,
                      session_id="s1")
        if assign_after_construction:
            tool.context = context
        tool._find_worker = mock.Mock(return_value={"name": "w-str"})
        tool._build_agent_config = mock.Mock(return_value={})
        tool._resolve_ws_dir = mock.Mock(return_value=Path(workspace_dir))
        fake_thread = mock.MagicMock()
        fake_thread._output_queue.get.side_effect = queue.Empty
        fake_thread._last_elapsed.return_value = None
        try:
            with mock.patch("tools.workspace.worker.WorkerThread",
                            return_value=fake_thread):
                tool._action_spawn([], "ws-1")
        finally:
            # S2: registry keys are 4-tuples -- ``make_key`` appends the
            # ``workspace_id`` LAST -- so the 3-tuple literal that used to be
            # popped here no longer named this helper's entry. The pop became a
            # silent no-op, the MagicMock stayed registered, and the NEXT
            # ``_action_spawn`` in this class found it as a "live" instance and
            # took the reuse path instead of spawning (so ``_initial_context``
            # was never set on the new fake). Sweep on the two components this
            # helper fixes -- session and worker name -- exactly as production's
            # own teardown does when it unregisters by name.
            with _registry_lock:
                for _key in list(_worker_registry.keys()):
                    if key_matches(_key, session_id="s1", worker_name="w-str"):
                        _worker_registry.pop(_key, None)
        return fake_thread


class TestPlainStringContextBecomesQuery(_InitialContextHelpers):
    """A plain-string `context` is the task (per the tool schema), not noise."""

    def test_string_context_becomes_query_dict(self):
        # Constructor path: Worker.coerce_context (before-validator) already
        # wraps strings, so this pins the documented contract end-to-end.
        string_ctx = "Brief the worker about the parser rewrite."
        with tempfile.TemporaryDirectory() as tmp:
            fake_thread = self._spawn_string_context(Path(tmp) / "spawn", string_ctx)

        self.assertEqual(fake_thread._initial_context["query"], string_ctx)
        # An auto-query means spawn blocks for the first response.
        fake_thread._output_queue.get.assert_called_once_with(
            timeout=SPAWN_QUEUE_TIMEOUT
        )

    def test_string_context_set_after_construction_becomes_query(self):
        # No validator runs on plain attribute assignment (pydantic v2), so
        # _action_spawn must coerce a raw string itself instead of dropping it.
        string_ctx = "Brief the worker about the parser rewrite."
        with tempfile.TemporaryDirectory() as tmp:
            fake_thread = self._spawn_string_context(
                Path(tmp) / "spawn", string_ctx, assign_after_construction=True
            )

        self.assertEqual(fake_thread._initial_context["query"], string_ctx)
        fake_thread._output_queue.get.assert_called_once_with(
            timeout=SPAWN_QUEUE_TIMEOUT
        )

    def test_empty_or_none_context_stays_empty(self):
        for empty in (None, ""):
            with self.subTest(context=empty):
                with tempfile.TemporaryDirectory() as tmp:
                    fake_thread = self._spawn_string_context(
                        Path(tmp) / "spawn", empty, assign_after_construction=True
                    )
                # An empty/absent context must not become a query. Assert the
                # TYPE first: a MagicMock answers ``__contains__`` with False,
                # so ``assertNotIn("query", <MagicMock>)`` passed no matter what
                # spawn set -- the assertion below could not fail while the
                # spawn still handed over a mock instead of a mapping.
                initial_context = fake_thread._initial_context
                self.assertIsInstance(
                    initial_context, dict,
                    "spawn must hand the thread a real mapping as "
                    f"_initial_context; got {type(initial_context).__name__}",
                )
                self.assertNotIn("query", initial_context)
                # No auto-query: spawn returns immediately instead of waiting.
                fake_thread._output_queue.get.assert_not_called()

    def test_string_context_reaches_message_history(self):
        string_ctx = "Task: check the BRIEF-STR-7F3A regression."
        with tempfile.TemporaryDirectory() as tmp:
            fake_thread = self._spawn_string_context(Path(tmp) / "spawn", string_ctx)
            # Feed exactly what the spawn produced into a real thread.
            thread = self._run_fresh_thread(
                Path(tmp) / "run", dict(fake_thread._initial_context)
            )

        self.assertEqual(list(thread._input_queue.queue), [string_ctx])
        history = thread._worker_ctx.user_history
        self.assertEqual(history[0], {"role": "system", "content": SYS_PROMPT})
        self.assertEqual(history[1]["role"], "user")
        self.assertTrue(history[1]["content"].startswith("Initial context: "))
        self.assertIn("BRIEF-STR-7F3A", history[1]["content"])


class TestBriefingDeliveredInFull(_InitialContextHelpers):
    """A long briefing arrives whole, after the system prompt, in its own
    separate role='user' message (see initial_ctx_msg for why not 'system')."""

    def test_long_briefing_survives_delivery_whole(self):
        head = "BRIEF-HEAD-7F3A"
        tail = "BRIEF-TAIL-7F3A"
        # ~5,000 words, single line, no punctuation tricks.
        briefing = " ".join([head] + [f"word{i}" for i in range(5000)] + [tail])
        initial_context = {"query": "read the brief", "briefing": briefing}

        with tempfile.TemporaryDirectory() as tmp:
            thread = self._run_fresh_thread(Path(tmp), dict(initial_context))

        history = thread._worker_ctx.user_history
        # Ordering property: prompt first, briefing second (prompt is the only
        # role='system' message; the brief rides as role='user').
        self.assertEqual(len(history), 2)
        self.assertEqual(history[0], {"role": "system", "content": SYS_PROMPT})
        ic = history[1]
        self.assertEqual(ic["role"], "user")
        self.assertNotEqual(ic["content"], SYS_PROMPT)

        # Full-content assertion (not just the first sentence).
        self.assertEqual(ic["content"], initial_ctx_msg(initial_context)["content"])
        payload = json.loads(ic["content"][len("Initial context: "):])
        self.assertEqual(payload["briefing"], briefing)
        self.assertEqual(payload["query"], "read the brief")
        self.assertIn(head, payload["briefing"])
        self.assertIn(tail, payload["briefing"])
        self.assertTrue(payload["briefing"].endswith(tail))
        self.assertGreater(len(payload["briefing"]), 20000)

    def test_non_ascii_briefing_round_trips(self):
        briefing = "Consignes : vérifier les accents — 日本語 — ✓ BRIEF-UTF8-7F3A"
        initial_context = {"query": "read the brief", "briefing": briefing}

        with tempfile.TemporaryDirectory() as tmp:
            thread = self._run_fresh_thread(Path(tmp), dict(initial_context))

        ic = thread._worker_ctx.user_history[1]
        # ensure_ascii=True: the wire form is escaped, the decoded value is not.
        self.assertTrue(ic["content"].isascii())
        payload = json.loads(ic["content"][len("Initial context: "):])
        self.assertEqual(payload["briefing"], briefing)
        self.assertIn("BRIEF-UTF8-7F3A", payload["briefing"])


class TestBriefingSurvivesCompaction(unittest.TestCase):
    """The brief is a leading role='user' message, so summarisation must not eat it."""

    def test_briefing_survives_compact_after_summary(self):
        sentinel = "BRIEF-COMPACT-7F3A"
        briefing = f"{sentinel} " + " ".join(f"rule{i}" for i in range(500))
        ic = initial_ctx_msg({"query": "start", "briefing": briefing})
        old_turns = []
        for i in range(20):
            old_turns.append({"role": "user", "content": f"old question {i}"})
            old_turns.append({"role": "assistant", "content": f"old answer {i}"})
        ctx = WorkerContext(
            session_id="s1",
            worker_name="w-c",
            user_history=[
                {"role": "system", "content": SYS_PROMPT},
                ic,
                *old_turns,
                {"role": "system", "content": "Summary of the above.",
                 "summary": True},
                {"role": "user", "content": "new question after summary"},
            ],
        )

        self.assertTrue(ctx.compact_after_summary())

        contents = [m["content"] for m in ctx.user_history]
        # Old turns pruned ...
        self.assertNotIn("old question 0", contents)
        self.assertNotIn("old answer 19", contents)
        # ... system prompt and the brief are not.
        self.assertEqual(contents[0], SYS_PROMPT)
        self.assertEqual(contents[1], ic["content"])
        self.assertEqual(ctx.user_history[1]["role"], "user")
        self.assertIn(sentinel, ctx.user_history[1]["content"])
        self.assertEqual(contents[-1], "new question after summary")


class TestBriefingSurvivesRealSystemPromptSanitizer(_InitialContextHelpers):
    """THE regression: the brief must survive the REAL
    ``LLMClient.ensure_system_prompt()`` pass, which deletes every
    ``role='system'`` message that is not a compaction summary. When the brief
    was emitted as a second ``role='system'`` message it was silently dropped
    before the model ever saw it."""

    def test_briefing_survives_real_ensure_system_prompt(self):
        sentinel = "BRIEF-SURVIVES-7F3A"
        initial_context = {"query": "read the brief", "briefing": f"rule {sentinel}"}
        with tempfile.TemporaryDirectory() as tmp:
            thread = self._run_fresh_thread(Path(tmp), dict(initial_context))

        ctx = thread._worker_ctx
        history = ctx.user_history
        self.assertIn(sentinel, json.dumps(history, default=str))

        # Run the production sanitizer for real (no mock): this is the exact
        # call Agent.__init__ / process_query make on every turn.
        from agent.core.llm_client import LLMClient

        class _FakeClient:
            config = type("C", (), {"system_prompt": SYS_PROMPT})()
            session = None

        LLMClient.ensure_system_prompt(_FakeClient(), history)

        self.assertIn(sentinel, json.dumps(history, default=str))
        self.assertTrue(
            any(sentinel in (msg.get("content") or "") for msg in history),
            "the briefing was dropped by LLMClient.ensure_system_prompt()",
        )
        # Only the real system prompt may keep role='system'.
        self.assertEqual(
            [msg for msg in history if msg.get("role") == "system"],
            [{"role": "system", "content": SYS_PROMPT}],
        )


class TestTurnCutTelemetry(_RunSafetyPatches):
    """D11: telemetry names the restriction the turn ran under AND the cut.

    Both are NULL when the fact is not knowable: a defaulted value would read
    as evidence. ``cut_by`` is 'agent_turn_restriction' when an agent-state
    restriction stopped the turn and the literal 'unknown' for a plain soft
    timeout -- no distinct owner exists for that, and inventing one would be a
    guess dressed as a fact.
    """

    def _run_once(self, thread, *, restriction_reason, timeout_triggered,
                  budget=None):
        """Run one query and return the envelope's telemetry.

        ``budget`` is installed the way the dispatch hop installs it
        (``tools/workspace/worker_timeout.py`` sets ``thread._time_budget``).
        """
        if budget is not None:
            thread._time_budget = budget
        thread._agent = make_fake_agent(
            "CRITICAL" if timeout_triggered else "LOW", None
        )
        thread._input_queue.put("query-1")
        thread._input_queue.put(None)

        def fake_run_tool_loop(self, query):
            # run()'s per-query reset cleared the reason; re-apply what the
            # agent's own monitors would have set during this turn.
            self._agent.state.restriction_reason = restriction_reason
            self._agent.state.restrictions_active = restriction_reason is not None
            self._timeout_triggered = timeout_triggered
            self._last_elapsed_val = 12.3
            self._final_token_usage = self.get_current_context_tokens()
            return None

        with mock.patch.object(
            thread, "_run_tool_loop",
            new=fake_run_tool_loop.__get__(thread, WorkerThread),
        ):
            thread.run()
        return json.loads(thread._output_queue.get_nowait())["telemetry"]

    def test_restricted_turn_reports_reason_and_agent_cut(self):
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp, name="w-cut")
            budget = TimeBudget.resolve(requested=1200)
            telemetry = self._run_once(
                thread,
                restriction_reason="timeout",
                timeout_triggered=True,
                budget=budget,
            )

        self.assertEqual(telemetry["restriction_reason"], "timeout", telemetry)
        cut = telemetry["cut"]
        self.assertIsNotNone(cut, telemetry)
        self.assertEqual(cut["cut_by"], "agent_turn_restriction", cut)
        self.assertEqual(cut["requested_seconds"], 1200, cut)
        self.assertEqual(cut["effective_seconds"], 600, cut)
        self.assertEqual(cut["effective_seconds"], budget.effective, cut)
        self.assertIs(cut["clamped"], True, cut)
        # The ceiling owner is a FACT carried from the budget, not a literal.
        self.assertEqual(cut["clamped_by"], CEILING_OWNER, cut)
        self.assertTrue(cut["clamped_by"], cut)

    def test_free_uncut_turn_reports_no_reason_and_no_cut(self):
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp, name="w-free")
            telemetry = self._run_once(
                thread,
                restriction_reason=None,
                timeout_triggered=False,
                budget=TimeBudget.resolve(requested=120),
            )

        self.assertIsNone(telemetry["restriction_reason"], telemetry)
        self.assertIsNone(telemetry["cut"], telemetry)
        self.assertIs(telemetry["timeout_triggered"], False, telemetry)

    def test_soft_timeout_without_budget_names_unknown_owner(self):
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp, name="w-nobudget", timeout=60)
            # A bare thread never saw a dispatch hop: no budget object exists.
            self.assertIsNone(getattr(thread, "_time_budget", None))
            telemetry = self._run_once(
                thread,
                restriction_reason=None,
                timeout_triggered=True,
            )
            effective = thread._timeout_seconds

        self.assertIsNone(telemetry["restriction_reason"], telemetry)
        cut = telemetry["cut"]
        self.assertIsNotNone(cut, telemetry)
        self.assertIsNone(cut["requested_seconds"], cut)
        self.assertIsNone(cut["clamped"], cut)
        self.assertIsNone(cut["clamped_by"], cut)
        # The bound the loop actually ran against is still reported.
        self.assertEqual(cut["effective_seconds"], effective, cut)
        self.assertEqual(cut["effective_seconds"], 60, cut)
        self.assertEqual(cut["cut_by"], "unknown", cut)


if __name__ == "__main__":
    unittest.main()
