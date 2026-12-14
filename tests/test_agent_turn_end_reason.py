"""A turn records WHY it ended -- once, bounded, and without user content.

Contract pinned here:

  ``Agent.process_query`` publishes exactly ONE ``TURN_ENDED`` event per call to
  the global event bus, whatever path the turn takes out of the generator (a
  normal answer, an exhausted turn budget, a raised provider error, an operator
  stop).  The event carries a ``reason`` string plus counters only -- never a
  prompt, model output or tool argument -- so the record can live in the
  rotating event log without growing with conversation length.

The second test pins the BOUND: the sink this rides (``EventLogger``) rotates at
5 MB and keeps one backup, so the termination trail cannot grow without limit.
"""

from __future__ import annotations


import json

from agent.config.models import AgentConfig
from agent.core.agent import Agent
from agent.core.llm_client import _to_canonical_tool_call
from agent.core.stream_events import Done, TextDelta, ToolCallComplete
from agent.events import EventBus, EventType, global_event_bus
from agent.logging.event_logger import EventLogger


class _ScriptedLLM:
    """Scripted async stream start (``stream_completion`` replacement)."""

    def __init__(self, turns):
        self._turns = [list(turn) for turn in turns]
        self.calls = 0

    async def stream_completion(self, messages, tools=None, **kwargs):
        index = min(self.calls, len(self._turns) - 1)
        self.calls += 1
        for event in self._turns[index]:
            if isinstance(event, BaseException):
                raise event
            yield event


def _make_agent(session_id, **config_kwargs):
    config = AgentConfig(api_key="test-key", enable_logging=False, **config_kwargs)
    return Agent(config=config, session_id=session_id)


def _run_and_collect(agent, query="hello"):
    """Run one turn and return (yielded event types, the TURN_ENDED records)."""
    records = []

    def _capture(event):
        if event.type is EventType.TURN_ENDED:
            records.append(event)

    global_event_bus.subscribe(EventType.TURN_ENDED, _capture)
    try:
        events = list(agent.process_query(query))
    finally:
        global_event_bus.unsubscribe(EventType.TURN_ENDED, _capture)
    return [event["type"] for event in events], records


def test_a_normal_answer_records_exactly_one_turn_end():
    agent = _make_agent("test-turn-end-answer")
    agent.llm_client.stream_completion = _ScriptedLLM(
        [[TextDelta(text="hi"), Done()]]
    ).stream_completion

    types, records = _run_and_collect(agent)

    assert types[-1] == "agent_responded", types
    assert len(records) == 1, [r.data for r in records]
    assert records[0].data["reason"] == "no_tool_calls"
    assert records[0].data["stop_signal"] is None
    assert records[0].metadata.session_id == "test-turn-end-answer"
    # The record is counters only: no user content, no model output.
    assert set(records[0].data) == {"reason", "stop_signal", "tokens", "duration_ms"}


def test_an_exhausted_turn_budget_records_one_turn_end_not_one_per_turn():
    """Two turns run; the turn budget is what ended it -- RECORDED ONCE."""
    agent = _make_agent("test-turn-end-max-turns", max_turns=2)
    wire = {
        "id": "call-1",
        "type": "function",
        "function": {"name": "ListDir", "arguments": json.dumps({})},
    }
    canonical = _to_canonical_tool_call(wire)
    tool_call = ToolCallComplete(tool_call=canonical, parse_error=None)
    agent.llm_client.stream_completion = _ScriptedLLM(
        [[tool_call, Done()], [tool_call, Done()]]
    ).stream_completion
    # The tool executes "successfully" with no result and no terminal, so each
    # turn falls through the loop instead of ending the query.
    agent.tool_executor.execute_tool_calls = lambda *a, **k: ([], False, None, None, None)

    types, records = _run_and_collect(agent)

    assert "stop_reason" in types, types
    assert len(records) == 1, f"one record per turn, not per iteration: {[r.data for r in records]}"
    assert records[0].data["reason"] == "max_turns"


def test_a_raised_error_records_the_reason_it_ended_on():
    agent = _make_agent("test-turn-end-unexpected")
    agent.llm_client.stream_completion = _ScriptedLLM(
        [[RuntimeError("boom")]]
    ).stream_completion

    types, records = _run_and_collect(agent)

    assert "error" in types, types
    assert len(records) == 1, [r.data for r in records]
    assert records[0].data["reason"] == "unexpected_error"


def test_an_operator_stop_records_the_signal_it_honoured():
    agent = _make_agent("test-turn-end-stopped")
    agent.llm_client.stream_completion = _ScriptedLLM(
        [[TextDelta(text="hi"), Done()]]
    ).stream_completion
    agent.stop_check = lambda: "PAUSED"

    types, records = _run_and_collect(agent)

    assert "stopped" in types, types
    assert len(records) == 1, [r.data for r in records]
    assert records[0].data["reason"] == "stopped_at_turn_start"
    assert records[0].data["stop_signal"] == "PAUSED"


def test_the_sink_this_rides_stays_bounded(tmp_path):
    """1000 fat records land in at most 2 files, under the 5 MB + 5 MB ceiling."""
    EventLogger._instance = None
    logger = EventLogger(event_bus=EventBus())
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    logger.log_dir = str(log_dir)
    logger._file_path = log_dir / "event_log.jsonl"
    logger.start()
    try:
        bus = logger.event_bus
        for _ in range(1000):
            bus.publish_dict(
                {"type": "turn_ended", "data": {"reason": "no_tool_calls", "pad": "x" * 6800}}
            )
    finally:
        logger.stop()

    files = sorted(p for p in log_dir.iterdir() if p.is_file())
    assert len(files) <= 2, [p.name for p in files]
    assert sum(p.stat().st_size for p in files) <= 10 * 1024 * 1024
