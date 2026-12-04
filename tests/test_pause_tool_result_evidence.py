"""A pause may stop FURTHER tool calls -- it may never hide a result already received.

THE LIVE FAILURE THIS PINS
--------------------------
The operator pressed Pause while the main agent was blocked in a blocking
``Worker`` call.  The Worker call then RETURNED a real result ("PR #558 conflict
RESOLVED and pushed..."), the agent received it, and the pause notice was raised
in the same window.  On the very next generation the agent said "Nothing was
dispatched for the #558 resolution; the last thing I did was measure, not act"
-- while the commit it called non-existent (4944cc1) sat in the repo.  The tool
result was in the window and the generation behaved as if it was not.

TWO ORDERINGS, SAME WINDOW
--------------------------
``agent.py`` commits the assistant message (with its ``tool_calls``) BEFORE the
tools execute (``turn_transaction.commit_assistant_only()``), so a notice raised
while a tool is still running can legitimately land between the assistant
message and the result it belongs to:

  A. assistant(tool_calls) -> tool(result) -> pause notice
     (the turn loop's own order: ``_pending_warnings`` is flushed at
     agent/core/agent.py after ``turn_transaction.commit()``)
  B. assistant(tool_calls) -> pause notice -> tool(result)
     (any writer that lands inside the execution window: the pause press
     itself, ``WebAgentBridge.inject_system_notice``, a monitor warning)

THE SEAM
--------
``SummaryBuilder.build()`` -> ``ContextBuilder._cleanup_orphaned_tool_messages``
(session/context_builder.py) is the seam that decides which tool messages the
model is allowed to see.  In ordering B it treated the notice as the end of the
tool window: the contiguous-tool scan stopped, the assistant's ``tool_calls``
were popped as "incomplete", and the result -- arriving after -- was then
dropped as an orphan.  Evidence deleted, phantom work reported.

THE INVARIANT
-------------
A pause may stop FURTHER tool calls, but it may never hide a result the harness
already handed to the model: the result is evidence, and a model that loses
evidence reports phantom work.

Deterministic throughout: no live LLM, no network, no sleeps.
"""

from __future__ import annotations

from agent.core.message_utils import group_messages_into_turns as _  # noqa: F401
# (imported first: breaks the agent <-> session.context_builder circular import)

from agent.config.models import AgentConfig
from agent.core.agent import Agent
from session.context_builder import ContextBuilder, SummaryBuilder

TOOL_RESULT_TEXT = "PR #558 conflict RESOLVED and pushed as 4944cc1"
TOOL_CALL_ID = "call_558"


# ── helpers ──────────────────────────────────────────────────────────────────

def _system_prompt():
    return {"role": "system", "content": "You are ThoughtMachine."}


def _user_message():
    return {"role": "user", "content": "Resolve the #558 merge conflict."}


def _assistant_worker_call():
    """The assistant message committed BEFORE execution (agent.py does this)."""
    return {
        "role": "assistant",
        "content": "",
        "reasoning_content": "",
        "tool_calls": [{
            "id": TOOL_CALL_ID,
            "type": "function",
            "function": {"name": "Worker", "arguments": '{"action": "wait", "name": "w1"}'},
        }],
    }


def _worker_result():
    return {
        "role": "tool",
        "tool_call_id": TOOL_CALL_ID,
        "name": "Worker",
        "content": TOOL_RESULT_TEXT,
    }


def _make_agent() -> Agent:
    return Agent(
        config=AgentConfig(api_key="test-key", enable_logging=False),
        session_id="test-pause-evidence",
    )


def _pause_nudge_message(agent: Agent):
    """The LIVE pause nudge, through the production path that composes it."""
    agent.enter_reading_mode()
    agent._apply_pause_reading_mode([{"id": TOOL_CALL_ID, "type": "function",
                                      "function": {"name": "Worker", "arguments": "{}"}}])
    nudges = [
        m for m in agent._pending_warnings
        if (m.get("metadata") or {}).get("kind") == "pause_nudge"
    ]
    assert len(nudges) == 1, "the pause checkpoint buffered no nudge"
    return nudges[0]


def _compose(history):
    """The next generation's messages, exactly as the provider would see them."""
    return SummaryBuilder(default_keep_turns=5).build(history)


def _index_containing(messages, needle):
    for i, message in enumerate(messages):
        if needle in str(message.get("content") or ""):
            return i
    return -1


# ── (a) the result survives, (b) the notice lands after it ───────────────────

class TestPauseNoticeNeverErasesToolResult:
    """A completed tool result must survive a same-window pause notice."""

    def test_result_survives_a_notice_raised_after_it(self):
        """Ordering A -- the turn loop's own order."""
        nudge = _pause_nudge_message(_make_agent())
        history = [
            _system_prompt(),
            _user_message(),
            _assistant_worker_call(),
            _worker_result(),
            nudge,
        ]

        composed = _compose(history)

        result_at = _index_containing(composed, TOOL_RESULT_TEXT)
        notice_at = _index_containing(composed, "paused by the user")
        assert result_at != -1, (
            "the tool result the harness handed to the model was erased from the "
            f"composed messages: {[(m.get('role'), str(m.get('content'))[:40]) for m in composed]}"
        )
        assert notice_at != -1, "the pause notice never reached the composed messages"
        assert notice_at > result_at, (
            f"the pause notice (index {notice_at}) must come AFTER the tool result "
            f"(index {result_at}): the model must read the evidence before the instruction"
        )

    def test_result_survives_a_notice_raised_before_it(self):
        """Ordering B -- a notice that landed while the tool was still running."""
        nudge = _pause_nudge_message(_make_agent())
        history = [
            _system_prompt(),
            _user_message(),
            _assistant_worker_call(),
            nudge,
            _worker_result(),
        ]

        composed = _compose(history)

        result_at = _index_containing(composed, TOOL_RESULT_TEXT)
        notice_at = _index_containing(composed, "paused by the user")
        assert result_at != -1, (
            "a pause notice raised while the tool was still running erased the tool "
            f"result from the composed messages: {[(m.get('role'), str(m.get('content'))[:40]) for m in composed]}"
        )
        assert notice_at != -1, "the pause notice never reached the composed messages"
        assert notice_at > result_at, (
            f"the pause notice (index {notice_at}) must be re-ordered AFTER the tool "
            f"result (index {result_at}), not before it"
        )

    def test_pause_press_during_a_blocking_tool_call_keeps_the_result(self):
        """The live reproduction: pause pressed while a blocking Worker call runs.

        At press time the assistant message is already committed and the Worker
        result does not exist yet.  The pause must not touch that durable
        history -- it cannot tell "still running" from "lost".
        """
        from agent.controller import AgentController

        agent = _make_agent()
        agent.conversation = [
            _system_prompt(),
            _user_message(),
            _assistant_worker_call(),
        ]
        controller = AgentController()
        controller.agent = agent

        controller.pause()

        pending = agent.conversation[-1]
        assert pending.get("tool_calls"), (
            "the pause press mutated durable history: the in-flight assistant "
            "message lost its tool_calls, so the result that arrives next can "
            "never be matched and will be erased as an orphan"
        )

        # The Worker call returns its real result, then the nudge is flushed.
        agent.conversation = list(agent.conversation) + [
            _worker_result(),
            _pause_nudge_message(agent),
        ]

        composed = _compose(agent.conversation)
        result_at = _index_containing(composed, TOOL_RESULT_TEXT)
        notice_at = _index_containing(composed, "paused by the user")
        assert result_at != -1, (
            "'PR #558 conflict RESOLVED' never reached the next generation: "
            f"{[(m.get('role'), str(m.get('content'))[:40]) for m in composed]}"
        )
        assert notice_at > result_at


# ── (c) the notice tells the model to report what it already received ────────

class TestPauseNudgeTellsTheModelToReportWhatItHas:
    """The nudge must not license summarising as if no work happened."""

    def test_nudge_requires_reporting_results_already_received(self):
        nudge = _pause_nudge_message(_make_agent())
        text = str(nudge.get("content") or "")
        lowered = text.lower()

        assert "tool result" in lowered, (
            "the pause nudge never mentions tool results, so a model that has one "
            f"in front of it has no instruction to use it: {text!r}"
        )
        assert "already received" in lowered, (
            "the pause nudge must name the results the model ALREADY received "
            f"(including one that arrived after the pause): {text!r}"
        )
        assert "evidence" in lowered, (
            "the pause nudge must state that a tool result is evidence of work "
            f"that happened: {text!r}"
        )
