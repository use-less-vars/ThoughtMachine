"""Prompt-cache tokens must reach the token monitor.

Production incident: a long session ran to ~460k context tokens and its tool
restrictions never activated.  Anthropic's ``usage.input_tokens`` EXCLUDES
``cache_read_input_tokens`` / ``cache_creation_input_tokens``, and nothing in
the codebase read those two fields, so a mostly cached 460k context was
reported to the token ladder as a few thousand tokens.  The ladder then
correctly said LOW forever.

A second, independent defect lived in the same branch: a ``UsageUpdate``
carrying no token counts overwrote ``current_conversation_tokens`` with 0,
disarming the monitor and telling the ladder the context was empty.

What must NOT change: cost pricing.  It reads
``LLMResponse.usage['prompt_tokens']`` (``base.track_usage`` ->
``_calculate_cost``), which stays the UNCACHED prompt -- cache reads are billed
at a different rate.  Test 3 pins that contract.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from agent.config.models import AgentConfig
from agent.core.agent import Agent
from agent.core.llm_client import LLMClient
from agent.core.state import TokenState
from agent.core.stream_events import Done, TextDelta, UsageUpdate
from llm_providers import anthropic_provider as ap
from llm_providers.base import LLMResponse, ProviderConfig

#: The incident shape: a small uncached remainder over a huge cached prefix.
UNCACHED_PROMPT = 4_000
CACHE_READ = 450_000
CACHE_CREATION = 1_200


# ---------------------------------------------------------------------------
# Anthropic usage extraction (llm_providers/anthropic_provider.py)
# ---------------------------------------------------------------------------

def _provider() -> ap.AnthropicProvider:
    pytest.importorskip('anthropic')
    return ap.AnthropicProvider(
        ProviderConfig(api_key='test-key', model='claude-haiku-4-5', timeout=5)
    )


def _raw_response(usage):
    return SimpleNamespace(
        content=[SimpleNamespace(type='text', text='ok')],
        stop_reason='end_turn',
        usage=usage,
        model='claude-haiku-4-5',
    )


def _usage_of(usage):
    """Run the real parse path and hand back the wire usage dict."""
    response = _provider().parse_response(_raw_response(usage), time.time())
    return response.usage


def test_anthropic_usage_dict_carries_cache_tokens():
    """(a) The cached prompt is reported, in its own keys."""
    usage = _usage_of(
        SimpleNamespace(
            input_tokens=UNCACHED_PROMPT,
            output_tokens=10,
            cache_read_input_tokens=CACHE_READ,
            cache_creation_input_tokens=CACHE_CREATION,
        )
    )

    assert usage['cache_read_input_tokens'] == CACHE_READ
    assert usage['cache_creation_input_tokens'] == CACHE_CREATION


def test_anthropic_usage_dict_defaults_cache_keys_to_zero():
    """(b) No cache attributes on the SDK object -> zeros, not AttributeError."""
    usage = _usage_of(SimpleNamespace(input_tokens=11, output_tokens=7))

    assert usage['prompt_tokens'] == 11
    assert usage['completion_tokens'] == 7
    assert usage['cache_read_input_tokens'] == 0
    assert usage['cache_creation_input_tokens'] == 0


def test_anthropic_usage_dict_prompt_tokens_stays_uncached():
    """(f) COST CONTRACT: ``prompt_tokens`` must not absorb the cached prompt.

    ``_calculate_cost`` prices ``prompt_tokens`` at the full input rate, so
    folding cache reads into it would mis-price every cached turn.
    """
    usage = _usage_of(
        SimpleNamespace(
            input_tokens=UNCACHED_PROMPT,
            output_tokens=10,
            cache_read_input_tokens=CACHE_READ,
            cache_creation_input_tokens=CACHE_CREATION,
        )
    )

    assert usage['prompt_tokens'] == UNCACHED_PROMPT
    assert usage['total_tokens'] == UNCACHED_PROMPT + 10


# ---------------------------------------------------------------------------
# Synthesis emitter (agent/core/llm_client.py) -- the Anthropic path
# ---------------------------------------------------------------------------

def test_synthesis_emitter_forwards_cache_tokens():
    """Every provider without a native stream reaches UsageUpdate here."""
    config = AgentConfig(api_key='test-key', enable_logging=False)
    client = LLMClient(config=config)
    # Force the synthesis branch: a provider object with no stream_completion.
    client.provider = SimpleNamespace()
    client.chat_completion = lambda **kwargs: LLMResponse(
        content='ok',
        usage={
            'prompt_tokens': UNCACHED_PROMPT,
            'completion_tokens': 10,
            'total_tokens': UNCACHED_PROMPT + 10,
            'cache_read_input_tokens': CACHE_READ,
            'cache_creation_input_tokens': CACHE_CREATION,
        },
    )

    async def _drain():
        return [
            event
            async for event in client.stream_completion(
                messages=[{'role': 'user', 'content': 'hi'}]
            )
        ]

    events = asyncio.run(_drain())
    usage = next(event for event in events if isinstance(event, UsageUpdate))

    assert usage.input_tokens == UNCACHED_PROMPT, 'uncached prompt must stay put'
    assert usage.cache_read_tokens == CACHE_READ
    assert usage.cache_creation_tokens == CACHE_CREATION


# ---------------------------------------------------------------------------
# The token ladder (agent/core/agent.py) -- the incident, end to end
# ---------------------------------------------------------------------------

class _ScriptedLLM:
    def __init__(self, turns):
        self._turns = [list(turn) for turn in turns]
        self.calls = 0

    async def stream_completion(self, messages, tools=None, **kwargs):
        index = min(self.calls, len(self._turns) - 1)
        self.calls += 1
        for event in self._turns[index]:
            yield event


def _agent_with(events):
    config = AgentConfig(
        api_key='test-key',
        enable_logging=False,
        token_monitor_warning_threshold=65_000,
        token_monitor_critical_threshold=80_000,
    )
    agent = Agent(config=config, session_id='test-session')
    llm = _ScriptedLLM([events])
    agent.llm_client.stream_completion = llm.stream_completion
    return agent


def test_cached_prompt_reaches_critical_and_restricts_tools():
    """(c) THE REGRESSION: 4000 uncached + 450k cached is a 454k context."""
    agent = _agent_with(
        [
            UsageUpdate(
                input_tokens=UNCACHED_PROMPT,
                output_tokens=10,
                cache_read_tokens=CACHE_READ,
                cache_creation_tokens=CACHE_CREATION,
            ),
            TextDelta(text='done'),
            Done(),
        ]
    )

    list(agent.process_query('hello'))

    assert agent.state.current_conversation_tokens == (
        UNCACHED_PROMPT + CACHE_READ + CACHE_CREATION
    )
    assert agent.state.token_state is TokenState.CRITICAL
    assert agent.state.restrictions_active is True
    assert agent.state.restriction_reason == 'token'
    assert agent.state.is_tool_allowed('ReadFile') is False
    assert agent.state.is_tool_allowed('SummarizeTool') is True


def test_uncached_same_event_stays_low():
    """(d) Same event, cache fields at 0: LOW.  The fix is what differs."""
    agent = _agent_with(
        [
            UsageUpdate(input_tokens=UNCACHED_PROMPT, output_tokens=10),
            TextDelta(text='done'),
            Done(),
        ]
    )

    list(agent.process_query('hello'))

    assert agent.state.current_conversation_tokens == UNCACHED_PROMPT
    assert agent.state.token_state is TokenState.LOW
    assert agent.state.restrictions_active is False
    assert agent.state.is_tool_allowed('ReadFile') is True


def test_zero_usage_report_does_not_reset_the_counter():
    """(e) An absent usage report must not clobber the estimate with 0."""
    agent = _agent_with(
        [
            UsageUpdate(input_tokens=0, output_tokens=0),
            TextDelta(text='done'),
            Done(),
        ]
    )
    agent.state.current_conversation_tokens = 12_345

    calls = []
    original = agent.state.update_token_state

    def _recording(total_tokens):
        calls.append(total_tokens)
        return original(total_tokens)

    agent.state.update_token_state = _recording

    list(agent.process_query('hello'))

    assert 0 not in calls, f'the counter was reset to zero: {calls}'
    assert agent.state.current_conversation_tokens != 0
