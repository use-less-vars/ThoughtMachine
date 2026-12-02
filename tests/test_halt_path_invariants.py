"""Halt-path invariant: a committed assistant tool_calls message is never orphaned.

Invariant under test: **every tool_call id on a committed assistant message is
followed by a matching ``role == 'tool'`` result for that id.**  A hard stop
that lands mid-stream used to violate it in the opposite direction -- the wire
calls the model had already stated were thrown away, so the committed assistant
message was text-only and the model lost its own intent.  ``_finalize_halted_stream``
now keeps them and answers each with the SAME ``_stopped_tool_content()``
envelope the tool loop uses for a stopped batch, committed together.

Harness: mirrored from tests/test_agent_stop_midstream.py -- a scripted async
stream plus ``Agent(config=AgentConfig(...), session_id=...)``, driven with
``list(...)``. No network, no threads, no sleeps.
"""

from __future__ import annotations

import json

from agent.config.models import AgentConfig
from agent.core.agent import Agent
from agent.core.llm_client import _to_canonical_tool_call
from agent.core.stream_events import Done, TextDelta, ToolCallComplete
from agent.core.tool_executor import _stopped_tool_content


def _tool_call_event(name: str, arguments: dict, call_id: str) -> ToolCallComplete:
    wire = {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }
    canonical = _to_canonical_tool_call(wire)
    return ToolCallComplete(tool_call=canonical, parse_error=canonical.parse_error)


class _ScriptedLLM:
    """Scripted async stream that records whether it was closed."""

    def __init__(self, turns):
        self._turns = [list(turn) for turn in turns]
        self.calls = 0
        self.closed = False

    async def stream_completion(self, messages, tools=None, **kwargs):
        index = min(self.calls, len(self._turns) - 1)
        self.calls += 1
        try:
            for event in self._turns[index]:
                yield event
        finally:
            self.closed = True


def _halt_after(events_before_halt: int):
    """halt_check that lets exactly ``events_before_halt`` stream events through."""

    polls = {"n": 0}

    def halt_check():
        polls["n"] += 1
        return polls["n"] > events_before_halt

    return halt_check


def _run_halted_query(session_id, stream_events, events_before_halt):
    agent = Agent(config=AgentConfig(api_key="test-key", enable_logging=False), session_id=session_id)
    llm = _ScriptedLLM([stream_events])
    agent.llm_client.stream_completion = llm.stream_completion
    agent.halt_check = _halt_after(events_before_halt)
    events = list(agent.process_query("do the thing"))
    return agent, llm, events


def _first_index(history, predicate):
    for index, message in enumerate(history):
        if predicate(message):
            return index
    return -1


def test_halt_preserves_complete_tool_calls_and_answers_every_id():
    """Two complete wire calls + content, then a halt: calls AND results commit."""
    agent, llm, events = _run_halted_query(
        session_id="halt-tool-calls",
        stream_events=[
            TextDelta(text="Wor"),
            TextDelta(text="king"),
            _tool_call_event("ReadFile", {"file_path": "a.txt"}, "call_1"),
            _tool_call_event("ReadFile", {"file_path": "b.txt"}, "call_2"),
            Done(),
        ],
        events_before_halt=4,
    )

    # The halt fired: one 'interrupted' terminal, no normal 'turn' terminal.
    types = [event["type"] for event in events]
    assert types.count("interrupted") == 1, types
    assert "turn" not in types, types
    assert llm.closed is True

    history = agent.conversation
    assistants = [message for message in history if message.get("role") == "assistant"]
    assert len(assistants) == 1, assistants
    assistant = assistants[0]
    assert assistant["content"] == "Working"
    assert len(assistant["tool_calls"]) == 2, assistant["tool_calls"]
    assert [call["id"] for call in assistant["tool_calls"]] == ["call_1", "call_2"], assistant["tool_calls"]

    assistant_index = _first_index(history, lambda message: message.get("role") == "assistant")
    results = [message for message in history if message.get("role") == "tool"]
    assert len(results) == 2, results

    # The two results are the very next two messages, in call order.
    assert history[assistant_index + 1] is results[0], history[assistant_index + 1]
    assert history[assistant_index + 2] is results[1], history[assistant_index + 2]
    assert [message["tool_call_id"] for message in results] == ["call_1", "call_2"], results
    assert [message["content"] for message in results] == [
        _stopped_tool_content(),
        _stopped_tool_content(),
    ], results


def test_halt_without_tool_calls_adds_no_result_and_no_key():
    """No tool calls received: no 'tool' message at all, no 'tool_calls' key."""
    agent, _llm, events = _run_halted_query(
        session_id="halt-no-tool-calls",
        stream_events=[TextDelta(text="Par"), TextDelta(text="tial"), Done()],
        events_before_halt=2,
    )

    types = [event["type"] for event in events]
    assert types.count("interrupted") == 1, types

    history = agent.conversation
    assistants = [message for message in history if message.get("role") == "assistant"]
    assert len(assistants) == 1, assistants
    assert assistants[0]["content"] == "Partial"
    assert "tool_calls" not in assistants[0], assistants[0]

    assert [message for message in history if message.get("role") == "tool"] == [], history


def test_every_committed_tool_call_id_is_answered():
    """Sweep the halted history: no assistant tool_call id is left unanswered."""
    agent, _llm, _events = _run_halted_query(
        session_id="halt-tool-calls-sweep",
        stream_events=[
            TextDelta(text="Wor"),
            TextDelta(text="king"),
            _tool_call_event("ReadFile", {"file_path": "a.txt"}, "call_1"),
            _tool_call_event("ReadFile", {"file_path": "b.txt"}, "call_2"),
            Done(),
        ],
        events_before_halt=4,
    )

    history = agent.conversation
    answered = {message.get("tool_call_id") for message in history if message.get("role") == "tool"}
    checked = 0
    for message in history:
        if message.get("role") != "assistant":
            continue
        for call in message.get("tool_calls") or []:
            checked += 1
            assert call["id"] in answered, (call["id"], history)

    # A sweep whose count can be zero proves nothing.
    assert checked == 2, checked
