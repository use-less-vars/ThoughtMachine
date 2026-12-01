"""Pin the PAUSE input at the in-stream ``compose_demand`` call site.

The call site inside the stream loop (``agent/core/agent.py``) composes the
mid-stream demand from three inputs::

    stream_demand = compose_demand(
        stop=self.should_halt(),
        paused=self.should_pause_stream(),
    )

The ``paused=`` input is what makes a pause that lands DURING a turn able to
cut that turn's stream.  It is completely unpinned today: replacing
``self.should_pause_stream()`` with a literal ``False`` reddens nothing in the
whole 44-file band, because no existing test ever holds a pause epoch open
across the stream poll.  This test closes exactly that hole and nothing else.

Determinism: the LLM is a scripted async generator and the "pause" is a plain
epoch bump applied by the script after the first delta -- no threads, sleeps,
timers or threads.  ``halt_check`` is a constant ``False`` so the ``stop``
input can never be the thing that fires: only ``paused`` can cut this stream.

A pause is RESUMABLE, so the terminal event is ``stream_paused`` (with the
partial kept as a ``paused_draft``) and deliberately NOT the halt vocabulary
-- no ``interrupted``, no ``turn``.  Both absences are asserted so a future
change cannot quietly turn a pause into a hard stop.
"""

from __future__ import annotations

import agent.core.agent as agent_module
from agent.config.models import AgentConfig
from agent.core import turn_demand as turn_demand_module
from agent.core.agent import Agent
from agent.core.stream_events import Done, TextDelta


class _PausingLLM:
    """Scripted stream that raises a pause after its first delta."""

    def __init__(self, agent, events):
        self._agent = agent
        self._events = list(events)
        self.closed = False
        self.deltas_yielded = 0

    async def stream_completion(self, messages, tools=None, **kwargs):
        try:
            for event in self._events:
                yield event
                if isinstance(event, TextDelta):
                    self.deltas_yielded += 1
                    if self.deltas_yielded == 1:
                        # The pause lands DURING the turn: bump the epoch after
                        # the per-query baseline was captured (agent.py:1723),
                        # which is precisely what should_pause_stream()
                        # (agent.py:734) compares against.
                        self._agent._pause_epoch += 1
        finally:
            self.closed = True


def test_pause_input_is_supplied_at_the_compose_call_site(monkeypatch):
    """The pause demand at the call site is wired to should_pause_stream()."""
    real_compose = turn_demand_module.compose_demand
    calls = []

    def spy(*args, **kwargs):
        calls.append(dict(kwargs))
        return real_compose(*args, **kwargs)

    monkeypatch.setattr(agent_module, "compose_demand", spy)

    agent = Agent(
        config=AgentConfig(api_key="test-key", enable_logging=False),
        session_id="test-pause-input-wired",
    )
    # stop can never fire here: only the pause input can cut this stream.
    agent.halt_check = lambda: False

    llm = _PausingLLM(agent, [TextDelta(text="Par"), TextDelta(text="tial"), Done()])
    agent.llm_client.stream_completion = llm.stream_completion

    # A pause is already in force before the query: it is part of this turn's
    # baseline, so only a pause landing during the stream may cut it.
    agent._pause_epoch = agent._turn_pause_epoch + 1

    events = list(agent.process_query("tell me a long story"))
    types = [event["type"] for event in events]

    # (a) the compose call site was reached.
    assert calls, f"compose_demand was never called; events={types}"

    # (b) the paused input was SUPPLIED and read True -- not the default False.
    assert "paused" in calls[-1], calls
    assert calls[-1]["paused"] is True, calls

    # (c) stop is a separate input and is False in that same recorded call,
    #     so True above cannot be an artefact of a halt.
    assert calls[-1]["stop"] is False, calls
    assert agent.should_halt() is False

    # (d) behaviour: the turn really ended on the pause demand.
    paused_events = [event for event in events if event["type"] == "stream_paused"]
    assert len(paused_events) == 1, types
    assert paused_events[0]["content"] == "Par"
    assert "turn" not in types, types
    assert "interrupted" not in types, types

    # The abandoned stream was closed and its queued text never consumed.
    assert llm.closed is True
    assert llm.deltas_yielded == 1, llm.deltas_yielded
