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

import pytest

from agent.config.models import AgentConfig
from agent.core.agent import Agent
from agent.core.llm_client import _to_canonical_tool_call
from agent.core.stream_events import Done, TextDelta, ToolCallComplete
from agent.core.tool_executor import _stopped_tool_content
from agent.core.turn_demand import Demand, Disposition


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
        # Per-call request capture, recorded BEFORE a turn is selected: this is
        # what the model was actually handed on call N, which is how the report
        # turn's notice and tool menu are inspected.
        self.message_log = []
        self.tool_log = []

    async def stream_completion(self, messages, tools=None, **kwargs):
        self.message_log.append(list(messages))
        self.tool_log.append(tools)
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


# ── Report turn: a halt that OWES a report is granted exactly one more turn ──
#
# Ceiling: a halt whose composed demand is TERMINAL_WITH_REPORT (or
# TERMINAL_WITH_RECEIPT) is not terminal -- the turn loop re-enters ONCE for a
# fresh report generation, and never more than once per query.  A RESUMABLE
# halt (a user stop) owes nothing and must cost exactly one LLM call.


def _halt_once_after(events_before_halt):
    """halt_check that fires TRUE exactly once, then never again.

    The report turn must not be halted at its own first event, so the guard is
    one-shot by construction: unlike ``_halt_after`` (which fires on every poll
    once its counter passes), this one latches after the single True.
    """

    polls = {"n": 0}

    def halt_check():
        polls["n"] += 1
        return polls["n"] == events_before_halt + 1

    return halt_check


def _timeout_demand_seam(monkeypatch):
    """Compose a TIMEOUT halt where the agent composes a stop.

    The mid-stream seam is driven by a ``halt_check`` here, not by the state, so
    the seam's own ``timeout`` argument is False on every poll.  Spelling the
    halt as ``timeout=(stop or paused)`` -- deliberately NOT also ``stop=True``,
    because stop OUTRANKS the timeout in ``compose_demand`` and would compose as
    RESUMABLE -- turns the same halt into TERMINAL_WITH_RECEIPT, which owes the
    same one report turn, and is the disposition under test.  An incoming
    ``timeout`` is passed straight through, so the stub stays signature-faithful
    to the real ``compose_demand``.

    Returns the list of composed demands, in call order.
    """

    from agent.core import agent as agent_module

    real_compose_demand = agent_module.compose_demand
    seen = []

    def _compose_demand(*, kill=False, stop=False, timeout=False, paused=False):
        demand = real_compose_demand(
            timeout=timeout or stop or paused,
            paused=paused,
        )
        seen.append(demand)
        return demand

    monkeypatch.setattr(agent_module, "compose_demand", _compose_demand)
    return seen


_HALTING_STREAM = [TextDelta(text="Par"), TextDelta(text="tial"), Done()]
_REPORT_STREAM = [TextDelta(text="Report: "), TextDelta(text="done."), Done()]


def _report_notices(agent):
    """Every kind='report_required' notice in history."""
    return [
        message
        for message in agent.conversation
        if (message.get("metadata") or {}).get("kind") == "report_required"
    ]


def _run_report_query(session_id, turns, halt_check, max_turns=None):
    config_kwargs = {"api_key": "test-key", "enable_logging": False}
    if max_turns is not None:
        config_kwargs["max_turns"] = max_turns
    agent = Agent(config=AgentConfig(**config_kwargs), session_id=session_id)
    llm = _ScriptedLLM(turns)
    agent.llm_client.stream_completion = llm.stream_completion
    agent.halt_check = halt_check
    events = list(agent.process_query("do the thing"))
    return agent, llm, events


def test_timeout_halt_is_granted_one_report_turn(monkeypatch):
    """TERMINAL_WITH_RECEIPT: the halt re-enters once, and the report turn reads why."""
    demands = _timeout_demand_seam(monkeypatch)
    agent, llm, events = _run_report_query(
        session_id="timeout-report-turn",
        turns=[_HALTING_STREAM, _REPORT_STREAM],
        halt_check=_halt_once_after(2),
    )

    # compose_demand runs on EVERY stream event, so the RUN compositions are
    # recorded too; the halt is the single STOP it composed.
    halts = [demand for demand in demands if demand.demand is Demand.STOP]
    assert len(halts) == 1, demands
    halt_demand = halts[0]
    assert halt_demand.disposition is Disposition.TERMINAL_WITH_RECEIPT, halt_demand
    assert halt_demand.detail == "turn timeout: not resumable, receipt required", halt_demand

    # Two calls: the halted generation, then the report generation it earned.
    assert llm.calls == 2, llm.calls

    notices = _report_notices(agent)
    assert len(notices) == 1, notices
    notice = notices[0]
    assert notice["role"] == "user", notice
    assert notice["is_system_notification"] is True, notice
    assert notice["content"].startswith("[System Notice:"), notice["content"]
    assert "turn timeout: not resumable, receipt required" in notice["content"], notice["content"]

    # The report turn's REQUEST carries that notice: it is delivered at the top
    # of the iteration, before messages are built.
    second_request = "\n".join(
        str(message.get("content") or "") for message in llm.message_log[1]
    )
    assert "turn timeout: not resumable, receipt required" in second_request, second_request

    assert events[-1]["type"] == "agent_responded", events[-1]

    # No-op invariant only: whether the allow-list is populated belongs to a
    # separate restriction mechanism.  When it is EMPTY (unrestricted) the report
    # turn must be handed the full menu, never an empty one.
    if not agent.state.get_allowed_tools():
        assert llm.tool_log[1] == agent.llm_client.format_tools(agent.tool_definitions)


def test_user_stop_halt_owes_no_report(monkeypatch):
    """RESUMABLE: a user stop is terminal for the query -- no notice, one call."""
    agent, llm, events = _run_report_query(
        session_id="user-stop-no-report",
        turns=[_HALTING_STREAM, _REPORT_STREAM],
        halt_check=_halt_after(2),
    )

    assert llm.calls == 1, llm.calls
    assert _report_notices(agent) == [], agent.conversation
    types = [event["type"] for event in events]
    assert types.count("interrupted") == 1, types
    assert events[-1]["type"] == "interrupted", events[-1]


# ── Timeout wire: the state's own verdict, never a callable and never a clock ──
#
# The mid-stream seam now also asks the STATE whether a turn timeout is in force
# (``should_timeout_stream()``).  These tests deliver that verdict from inside
# the scripted stream -- the only place the monitor can change it mid-turn -- and
# pin both the halt it produces and the fact that it stays silent otherwise.


class _StateDrivenTimeoutLLM(_ScriptedLLM):
    """Scripted stream that moves the agent's state between events.

    ``_ScriptedLLM`` yields a static list, so it cannot arm the 'timeout'
    restriction mid-turn the way ``update_time_state()`` does.  This subclass
    arms it just BEFORE the ``arm_after_events``-th event is handed to the agent
    (so the agent's own poll for that event already sees it) and, when
    ``release_on_call`` is given, releases it at the top of that call exactly as
    ``update_time_state()`` releases it when time returns to LOW.  No clock, no
    threads, no sleeps: the state IS the signal.
    """

    def __init__(self, turns, *, arm_after_events=None, release_on_call=None):
        super().__init__(turns)
        self._arm_after_events = arm_after_events
        self._release_on_call = release_on_call
        self.state = None

    def _arm(self):
        self.state.restriction_reason = "timeout"
        self.state.restrictions_active = True

    def _release(self):
        self.state.restrictions_active = False
        self.state.restrictions_pending = False
        self.state.restriction_reason = None

    async def stream_completion(self, messages, tools=None, **kwargs):
        index = self.calls
        if self._release_on_call is not None and index == self._release_on_call:
            self._release()
        self.message_log.append(list(messages))
        self.tool_log.append(tools)
        self.calls += 1
        try:
            for position, event in enumerate(self._turns[index]):
                if index == 0 and position == self._arm_after_events:
                    self._arm()
                yield event
        finally:
            self.closed = True


def _run_state_driven_query(session_id, turns, **llm_kwargs):
    agent = Agent(
        config=AgentConfig(api_key="test-key", enable_logging=False),
        session_id=session_id,
    )
    llm = _StateDrivenTimeoutLLM(turns, **llm_kwargs)
    llm.state = agent.state
    agent.llm_client.stream_completion = llm.stream_completion
    events = list(agent.process_query("do the thing"))
    return agent, llm, events


_HALTING_WITH_TOOL_CALL = [
    TextDelta(text="Wor"),
    TextDelta(text="king"),
    _tool_call_event("ReadFile", {"file_path": "a.txt"}, "call_1"),
    Done(),
]


def test_wired_timeout_halts_mid_stream_and_grants_one_report_turn():
    """Timeout in force mid-stream: one 'interrupted', two calls, timeout vocabulary."""
    agent, llm, events = _run_state_driven_query(
        session_id="timeout-wired-report-turn",
        turns=[_HALTING_WITH_TOOL_CALL, _REPORT_STREAM],
        # Armed from INSIDE the stream, before the 4th event: both deltas and the
        # wire call land, then the timeout cuts the stream on the next poll.
        arm_after_events=3,
        # The report generation is unrestricted.  A real timer stays critical, so
        # without this release the report turn would be halted on its own first
        # event and never produce a report; the release models the monitor's own
        # clear path (time back to LOW, state.py) so this test pins the HALT-path
        # behaviour -- one interruption, one report turn -- and not the monitor.
        release_on_call=1,
    )

    types = [event["type"] for event in events]
    assert types.count("interrupted") == 1, types

    # Two calls: the halted generation, then the report generation it earned.
    assert llm.calls == 2, llm.calls

    results = [message for message in agent.conversation if message.get("role") == "tool"]
    assert len(results) == 1, results
    content = results[0]["content"]
    assert "timed out" in content, content
    assert "Worker stopped" not in content, content


def test_timeout_predicate_does_not_fire_without_the_state():
    """Same stream, no timeout recorded: it runs to completion and costs one call."""
    _agent, llm, events = _run_state_driven_query(
        session_id="timeout-predicate-silent",
        turns=[_HALTING_STREAM, _REPORT_STREAM],
    )

    assert llm.calls == 1, llm.calls
    types = [event["type"] for event in events]
    assert "interrupted" not in types, types


@pytest.mark.parametrize(
    "reason,active,expected",
    [
        ("timeout", True, True),
        ("turn", True, False),
        ("token", True, False),
        ("stop", True, False),
        (None, True, False),
        # restrict() can set a reason without raising the active flag, so the
        # flag alone gates the halt: an inactive restriction is not a timeout.
        ("timeout", False, False),
    ],
    ids=["timeout", "turn", "token", "stop", "none", "timeout-inactive"],
)
def test_should_timeout_stream_reads_only_the_state(reason, active, expected):
    agent = Agent(
        config=AgentConfig(api_key="test-key", enable_logging=False),
        session_id=f"timeout-predicate-{reason}-{active}",
    )
    agent.state.restriction_reason = reason
    agent.state.restrictions_active = active

    assert agent.should_timeout_stream() is expected, (reason, active)


def test_timeout_halt_synthetic_tool_result_does_not_claim_a_stop(monkeypatch):
    """A TIMEOUT halt must not answer its tool calls in the stop vocabulary.

    Same harness as the stop case above, but the composed halt is a timer's:
    every call id is still answered, and the envelope still parses -- only the
    sentence changes, because "Worker stopped" would be a cause the model
    carries into the next turn and acts on.
    """
    _timeout_demand_seam(monkeypatch)
    agent = Agent(
        config=AgentConfig(api_key="test-key", enable_logging=False),
        session_id="timeout-tool-content",
    )
    llm = _ScriptedLLM([
        [
            TextDelta(text="Wor"),
            TextDelta(text="king"),
            _tool_call_event("ReadFile", {"file_path": "a.txt"}, "call_1"),
            _tool_call_event("ReadFile", {"file_path": "b.txt"}, "call_2"),
            Done(),
        ],
        [TextDelta(text="Report: "), TextDelta(text="done."), Done()],
    ])
    agent.llm_client.stream_completion = llm.stream_completion
    agent.halt_check = _halt_once_after(4)
    list(agent.process_query("do the thing"))

    results = [
        message for message in agent.conversation if message.get("role") == "tool"
    ]
    assert len(results) > 0, agent.conversation
    for result in results:
        content = result["content"]
        assert "timed out" in content, content
        assert "Worker stopped" not in content, content
        payload = json.loads(content)
        assert "message" in payload, payload


def test_report_turn_cannot_loop(monkeypatch):
    """One-shot guard: a halt that keeps firing still buys exactly one report turn."""
    _timeout_demand_seam(monkeypatch)
    agent, llm, events = _run_report_query(
        session_id="report-turn-one-shot",
        turns=[_HALTING_STREAM, _REPORT_STREAM, _REPORT_STREAM],
        halt_check=_halt_after(1),
    )

    # Turn 0 halts and arms the report; turn 1 halts AGAIN, but the grant is
    # already spent, so the halt stays terminal.  Two calls, not three.
    assert llm.calls == 2, llm.calls
    assert len(_report_notices(agent)) == 1, _report_notices(agent)
    assert events[-1]["type"] == "interrupted", events[-1]


def test_report_not_granted_on_last_allowed_turn(monkeypatch):
    """No turn remains: the halt stays terminal instead of promising a report it cannot run."""
    _timeout_demand_seam(monkeypatch)
    agent, llm, events = _run_report_query(
        session_id="report-turn-last-turn",
        turns=[_HALTING_STREAM, _REPORT_STREAM],
        halt_check=_halt_after(1),
        max_turns=1,
    )

    assert llm.calls == 1, llm.calls
    assert _report_notices(agent) == [], agent.conversation
    types = [event["type"] for event in events]
    assert types.count("interrupted") == 1, types
    assert events[-1]["type"] == "interrupted", events[-1]



def test_still_active_timeout_report_turn_is_not_empty():
    """A timer that STAYS critical must not eat the report turn it just earned.

    Arm ``restriction_reason='timeout'`` from inside stream 1 and never release
    it: a real monitor whose timer stays CRITICAL does exactly this.  The report
    turn must still stream its text and answer, and the restriction must still be
    armed afterwards -- proving the turn was exempted, not that the test released
    the timeout.
    """
    report_stream = [
        TextDelta(text="Report: "),
        _tool_call_event("Respond", {"content": "Timed out. Partial work."}, "call_2"),
        Done(),
    ]
    agent, llm, events = _run_state_driven_query(
        session_id="timeout-still-active-report-turn",
        turns=[_HALTING_WITH_TOOL_CALL, report_stream],
        arm_after_events=3,
    )

    types = [event["type"] for event in events]
    assert types.count("interrupted") == 1, types
    assert llm.calls == 2, llm.calls

    finals = [event for event in events if event["type"] == "agent_responded"]
    assert finals, types
    assert finals[-1]["content"], finals[-1]

    # The restriction was never released: the fix, not the test, granted the turn.
    assert agent.state.restriction_reason == "timeout", agent.state.restriction_reason
    assert agent.state.restrictions_active is True, agent.state.restrictions_active

