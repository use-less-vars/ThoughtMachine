"""A pause that lands while a tool batch completes NORMALLY still gets a turn.

The pause wind-down gate at PAUSE CHECKPOINT [3]
(``agent/core/agent.py``, after the tool branch) used to arm the wind-down ONLY
when the executed batch contained an *interrupted* tool entry
(``any(is_interrupted_tool_entry(...))``).  That covered exactly one shape of
pause: the one the ToolExecutor itself reports (it consults ``stop_check``
before every call and pads the remaining calls with paused envelopes).

The other shape is just as real: the user presses Pause while a single tool is
running, that tool returns a perfectly ordinary result, the batch therefore
contains NOTHING interrupted, and the nudge ("you were paused -- reply with
Respond") is flushed into the conversation at [3].  The gate then saw zero
interrupted entries, did not arm, and the loop spun once more -- into
CHECKPOINT [1], where ``stop_check()`` is now truthy and ``_pause_winddown`` is
False, so the run took the hard PAUSING path and yielded a terminal ``stopped``
event with NO content.  The model had been told to answer and was never given
the turn to do it: an empty turn (F1).

These tests pin the delivery contract:

* the pause lands mid-tool, nothing is interrupted -> the model gets exactly
  ONE wind-down turn, reads the notice, and answers via ``Respond``;
* that granted turn's stream is not CUT mid-flight: the pause that bought it
  cannot end the turn as a non-terminal ``stream_paused``;
* a NEW pause during the wind-down turn still cuts that stream -- the grant
  buys one turn, it does not disarm pause;
* the grant is bounded -- a wind-down turn that does not answer stops cleanly
  with the existing terminal vocabulary instead of looping.

Determinism: the "Pause button" is a call the real ``DateTimeTool.execute``
makes as its last act (``Agent.enter_reading_mode`` only sets flags, so this is
the same cross-thread-safe entry point the UI uses), the LLM is a scripted
async generator, and ``stop_check`` is a pure predicate over the live agent
state.  No threads, no sleeps.
"""

from __future__ import annotations

import json

import pytest

from agent.config.models import AgentConfig
from agent.core.agent import Agent
from agent.core.stream_events import Done, TextDelta
from tests.test_agent_stop_midstream import _ScriptedLLM
from tests.test_respond_and_summarize_same_batch import _tool_call_event
from tools.datetime_tool import DateTimeTool

PAUSE_ANSWER = "Paused -- here is where I got to: the date was read."


class _RecordingLLM(_ScriptedLLM):
    """Scripted stream that also keeps the messages of every call."""

    def __init__(self, turns):
        super().__init__(turns)
        self.messages = []

    async def stream_completion(self, messages, tools=None, **kwargs):
        self.messages.append(list(messages))
        async for event in super().stream_completion(messages, tools=tools, **kwargs):
            yield event


def _make_pausable_agent(session_id, monkeypatch, after_tool=None):
    """An agent whose Pause button lands last-thing inside ``DateTimeTool``.

    ``stop_check`` is the real predicate shape: truthy exactly while the
    'pause' reading mode is owned by the state (the app's controller returns
    'PAUSED' there).  It is consulted at CHECKPOINT [1] and, per tool call,
    inside the ToolExecutor.
    """
    agent_holder = {}

    def stop_check():
        state = agent_holder["agent"].state
        return "PAUSED" if getattr(state, "restriction_reason", None) == "pause" else None

    config = AgentConfig(api_key="test-key", enable_logging=False, stop_check=stop_check)
    agent = Agent(config=config, session_id=session_id)
    agent_holder["agent"] = agent

    if after_tool is not None:
        original_execute = DateTimeTool.execute

        def execute(self):
            result = original_execute(self)
            # The user pressed Pause while the tool was running: the tool still
            # returns a normal result, so nothing in this batch is interrupted.
            after_tool(agent)
            return result

        monkeypatch.setattr(DateTimeTool, "execute", execute)
    return agent


def _types(events):
    return [event["type"] for event in events]


def _assert_pause_notice_reached_the_model(llm, call_index):
    assert llm.calls > call_index, llm.calls
    transcript = json.dumps(llm.messages[call_index]).lower()
    assert "paused" in transcript, transcript[-2000:]


def test_pause_landing_on_a_normal_tool_batch_still_delivers_a_reply(monkeypatch):
    """RED before the fix: the turn died with an empty ``stopped`` terminal."""
    agent = _make_pausable_agent(
        "test-pause-winddown-delivers",
        monkeypatch,
        after_tool=lambda a: a.enter_reading_mode("pause"),
    )
    llm = _RecordingLLM(
        [
            # Turn 0: one ordinary tool call; the pause lands inside it.
            [
                TextDelta(text="Checking the date."),
                _tool_call_event("DateTimeTool", {"operation": "current_date"}, "call_dt"),
                Done(),
            ],
            # Turn 1: the wind-down turn the model is owed.
            [
                TextDelta(text=PAUSE_ANSWER),
                _tool_call_event(
                    "Respond",
                    {"response_type": "answer", "content": PAUSE_ANSWER},
                    "call_respond",
                ),
                Done(),
            ],
        ]
    )
    agent.llm_client.stream_completion = llm.stream_completion

    events = list(agent.process_query("what is today's date?"))
    types = _types(events)

    # The batch really did complete normally -- the premise of this test.
    tool_messages = [
        message for message in agent.conversation if message.get("role") == "tool"
    ]
    assert tool_messages, agent.conversation
    # The FIRST tool message is the turn-0 DateTimeTool result: that call ran
    # for real and was NOT padded with a paused/skipped envelope, so the batch
    # is genuinely uninterrupted.  (Later tool messages may legitimately be
    # pause refusals -- the restriction is live by then, which is not the
    # premise being pinned here.)
    assert "paused" not in json.dumps(tool_messages[0]).lower(), tool_messages[0]

    # No error, and no empty hard-stop terminal: the user gets an answer.
    assert "error" not in types, types
    assert "stopped" not in types, types
    # Nor a mid-stream cut: a pause that cuts the stream ends the turn as a
    # non-terminal stream_paused (which is the regression pinned here).
    assert "stream_paused" not in types, types
    terminals = [event for event in events if event["type"] == "agent_responded"]
    assert len(terminals) == 1, types
    assert terminals[0]["content"] == PAUSE_ANSWER

    # Exactly one wind-down turn: turn 0 executed the tool, turn 1 answered.
    assert llm.calls == 2, llm.calls
    # ...and the model could only answer because it was told, on that turn.
    _assert_pause_notice_reached_the_model(llm, 1)


def test_a_second_pause_during_the_winddown_turn_still_cuts_its_stream(monkeypatch):
    """The grant survives the pause that earned it -- a NEW pause still cuts."""
    agent = _make_pausable_agent(
        "test-pause-winddown-second-pause-cuts",
        monkeypatch,
        after_tool=lambda a: a.enter_reading_mode("pause"),
    )
    llm = _RecordingLLM(
        [
            # Turn 0: one ordinary tool call; the FIRST pause lands inside it.
            [
                TextDelta(text="Checking the date."),
                _tool_call_event("DateTimeTool", {"operation": "current_date"}, "call_dt"),
                Done(),
            ],
            # Turn 1 (the wind-down turn): the model starts to write its answer.
            [
                TextDelta(text=PAUSE_ANSWER),
                _tool_call_event(
                    "Respond",
                    {"response_type": "answer", "content": PAUSE_ANSWER},
                    "call_respond",
                ),
                Done(),
            ],
        ]
    )
    original_stream = llm.stream_completion
    stream_calls = {"count": 0}

    async def stream_with_second_pause(messages, tools=None, **kwargs):
        index = stream_calls["count"]
        stream_calls["count"] += 1
        if index == 1:
            # The user presses Pause a SECOND time just as the wind-down turn's
            # stream begins: that is a new pause, not the one already paid for.
            agent.enter_reading_mode("pause")
        async for event in original_stream(messages, tools=tools, **kwargs):
            yield event

    agent.llm_client.stream_completion = stream_with_second_pause

    events = list(agent.process_query("what is today's date?"))
    types = _types(events)

    # The wind-down turn really was granted: its stream was opened at all.
    assert stream_calls["count"] == 2, stream_calls["count"]
    assert "error" not in types, types
    # ...and the second pause cut it, as it must: still non-terminal, no answer.
    assert "stream_paused" in types, types
    assert not [event for event in events if event["type"] == "agent_responded"], types
    assert not [event for event in events if event["type"] == "stopped"], types


def test_winddown_is_granted_once_then_stops_cleanly(monkeypatch):
    """The grant is bounded: a wind-down turn that does not answer stops."""
    agent = _make_pausable_agent(
        "test-pause-winddown-bounded",
        monkeypatch,
        after_tool=lambda a: a.enter_reading_mode("pause"),
    )
    llm = _RecordingLLM(
        [
            # Turn 0: ordinary tool call, pause lands inside it.
            [
                TextDelta(text="Checking the date."),
                _tool_call_event("DateTimeTool", {"operation": "current_date"}, "call_dt"),
                Done(),
            ],
            # Turn 1 (the wind-down turn): calls another tool, never Responds.
            [
                TextDelta(text="Checking the time too."),
                _tool_call_event("DateTimeTool", {"operation": "current_time"}, "call_dt2"),
                Done(),
            ],
        ]
    )
    agent.llm_client.stream_completion = llm.stream_completion

    events = list(agent.process_query("what is today's date?"))
    types = _types(events)

    assert "error" not in types, types
    # The wind-down was spent on turn 1 and is NOT re-armed at the next [3];
    # the run then stops through the existing terminal path instead of looping.
    stopped = [event for event in events if event["type"] == "stopped"]
    assert len(stopped) == 1, types
    # The reason is the PAUSE, not a stop: stop_check returned 'PAUSED' (this
    # agent's pause really is still in force), and the terminal event reports
    # what ended the turn.  It used to say 'stopped', which the settling map
    # then painted IDLE -- a parked, resumable session shown as finished.
    assert stopped[0]["stop_reason"] == "paused"
    assert not [event for event in events if event["type"] == "agent_responded"], types
    assert llm.calls == 2, llm.calls
    # The model was still given its chance to answer: the nudge was delivered.
    _assert_pause_notice_reached_the_model(llm, 1)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
