"""The producers of the ``agent_responded`` terminal must name a terminal status.

PR 638 (branch ``fix/null-status-envelope``) fixed two producer sites in
``agent/core/agent.py`` that emitted a terminal event with no status:

  * the direct-answer branch (no tool calls)      -- ``'status': 'completed'``
  * the deferred ``if final_pending:`` max-turns branch -- ``'status': 'completed'``

A null status there is what the worker backstop
(tools/workspace/worker_thread.py:7071-7079) has to rewrite, so each site is
pinned here to keep the producer honest and the backstop unreachable.

The first site is pinned behaviourally: ``test_direct_answer_names_completed_status``
runs a real ``Agent.process_query`` turn whose scripted stream carries no tool
call and asserts the one terminal event says ``completed``.  Revert the literal
and it fails with ``status: None``.

The second site is pinned at the source level, and deliberately so: the
max-turns ``if final_pending:`` block cannot be reached from any driver I could
construct (traced with ``sys.settrace`` over plain-text, Respond-on-last-turn,
Respond+SummarizeTool and Respond-then-exhaustion turns).  ``final_pending`` is
only set while a ``Respond`` tool call is being parsed (agent.py:2138) and is
reset at the top of every turn (agent.py:2053); whenever it survives to the end
of a turn with tool calls the deferred terminal at agent.py:2479-2507 emits and
``return``s, and every other path either ``continue``s into the reset or
``return``s without a terminal.  The max-turns block is therefore a defensive
last resort -- still a producer of a terminal event, so still pinned, but the
pin has to be on the literal rather than on an observation of it.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import agent.core.agent as agent_module  # noqa: E402
from agent.config.models import AgentConfig  # noqa: E402
from agent.core.agent import Agent  # noqa: E402
from agent.core.stream_events import Done, TextDelta  # noqa: E402


class _ScriptedLLM:
    """Minimal streaming LLM stand-in: one scripted event list per call."""

    def __init__(self, turns):
        self._turns = [list(turn) for turn in turns]
        self.calls = 0

    async def stream_completion(self, messages, tools=None, **kwargs):
        index = min(self.calls, len(self._turns) - 1)
        self.calls += 1
        for event in self._turns[index]:
            yield event


def _direct_answer_agent(turns, max_turns=2):
    config = AgentConfig(api_key="test-key", enable_logging=False, max_turns=max_turns)
    agent = Agent(config=config, session_id="test-session")
    agent.llm_client.stream_completion = _ScriptedLLM(turns).stream_completion
    return agent


def _max_turns_final_pending_status_literal():
    """Value of the ``status`` key in the max-turns ``final_pending`` terminal.

    Located structurally: the ``if final_pending:`` statement whose first
    statement assigns ``final_pending_event`` (agent.py:2584-2594).  Returns
    ``("missing", None)`` when the key or the statement is not found.
    """
    tree = ast.parse(Path(agent_module.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.If)
            and isinstance(node.test, ast.Name)
            and node.test.id == "final_pending"
            and node.body
            and isinstance(node.body[0], ast.Assign)
            and isinstance(node.body[0].targets[0], ast.Name)
            and node.body[0].targets[0].id == "final_pending_event"
        ):
            continue
        literal = node.body[0].value
        assert isinstance(literal, ast.Dict), ast.dump(literal)[:200]
        for key, value in zip(literal.keys, literal.values):
            if isinstance(key, ast.Constant) and key.value == "status":
                return "found", (value.value if isinstance(value, ast.Constant) else ast.dump(value))
        return "missing", None
    return "no-statement", None


class TestDirectAnswerProducer:
    def test_direct_answer_names_completed_status(self):
        """A tool-less turn terminates with an explicit terminal status."""
        agent = _direct_answer_agent([[TextDelta(text="plain answer"), Done()]])

        events = list(agent.process_query("just answer"))

        terminals = [event for event in events if event.get("type") == "agent_responded"]
        assert len(terminals) == 1, [event["type"] for event in events]
        terminal = terminals[0]
        assert terminal.get("content") == "plain answer", terminal
        assert terminal.get("status") == "completed", terminal


class TestMaxTurnsFinalPendingProducer:
    def test_max_turns_final_pending_names_completed_status(self):
        """agent.py:2588 -- the deferred max-turns terminal names ``completed``."""
        found, status = _max_turns_final_pending_status_literal()
        assert found == "found", (
            "the max-turns `if final_pending:` terminal is gone or no longer "
            f"carries a literal status key (search result: {found})"
        )
        assert status == "completed", (
            f"the max-turns final_pending terminal emits status {status!r}; "
            "it must name the status the attempt evidences ('completed')"
        )
