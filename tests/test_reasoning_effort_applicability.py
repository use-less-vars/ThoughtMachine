"""``reasoning_effort``: declared intent, and whether it reaches the wire.

``AgentConfig.reasoning_effort`` is stored as INTENT -- it is not a capability
claim, and switching it must not respawn a worker -- so nothing about the
setting may depend on the model at write time.  That leaves one question, asked
in one place (``llm_providers.base.reasoning_effort_applicability``): *can the
configured effort be sent to the configured model?*  This module pins the three
consequences:

* the verdict is a lookup in the model catalogue, never a guess, and every kind
  has a user-facing reason (inert-with-a-reason is the point: an unsupported
  value is a 400 from the provider, not a degradation);
* the OpenAI-compatible adapter puts ``reasoning_effort`` on the wire only when
  the verdict allows it, and the Anthropic adapter never sends it at all -- the
  Messages API takes a thinking-token budget, not an effort label, and no
  budget is invented here;
* the effective-config payload carries the verdict, so a setting that is doing
  nothing says so instead of looking applied.

Nothing here touches the network: the SDKs are faked at the same client seam
the rest of ``tests/providers`` uses.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from types import SimpleNamespace
from typing import Any, Dict

import pytest

from llm_providers.base import (
    REASONING_EFFORT_APPLICABLE,
    REASONING_EFFORT_NO_REASONING,
    REASONING_EFFORT_NOT_ADVERTISED,
    REASONING_EFFORT_NOT_REQUESTED,
    REASONING_EFFORT_UNKNOWN,
    REASONING_EFFORT_UNMODELLED,
    ProviderConfig,
    ReasoningEffortApplicability,
    reasoning_effort_applicability,
)

MESSAGES = [{'role': 'user', 'content': 'hi'}]


# ── catalogue fixtures ───────────────────────────────────────────────────────
# Real ids, asserted below so a catalogue refresh that moves them fails here
# instead of silently turning a test into a no-op.
APPLICABLE_MODEL = 'gpt-5'                 # efforts minimal/low/medium/high
NOT_ADVERTISED_MODEL = 'o3'                # efforts low/medium/high only
NO_REASONING_MODEL = 'gpt-4o'              # supports_reasoning False
UNMODELLED_MODEL = 'claude-haiku-4-5'      # reasons, efforts not enumerated
MIXED_MODEL = 'claude-opus-4-5'            # efforts enumerated AND unmodelled
UNKNOWN_MODEL = 'some-model-the-catalogue-never-heard-of'


@pytest.fixture(autouse=True)
def _fixtures_are_real():
    """The ids above must still carry the catalogue shapes they are chosen for."""
    from llm_providers.model_catalogue import get_model

    assert get_model('openai', APPLICABLE_MODEL).reasoning_efforts == (
        'minimal', 'low', 'medium', 'high'
    ), 'catalogue fixture moved'
    assert get_model('openai', NOT_ADVERTISED_MODEL).reasoning_efforts == (
        'low', 'medium', 'high'
    ), 'catalogue fixture moved'
    assert get_model('openai', NO_REASONING_MODEL).supports_reasoning is False, (
        'catalogue fixture moved'
    )
    unmodelled = get_model('anthropic', UNMODELLED_MODEL)
    assert (
        unmodelled.has_unmodelled_reasoning_options is True
        and not unmodelled.reasoning_efforts
    ), 'catalogue fixture moved'
    mixed = get_model('anthropic', MIXED_MODEL)
    assert mixed.reasoning_efforts and mixed.has_unmodelled_reasoning_options, (
        'catalogue fixture moved'
    )
    assert get_model('openai', UNKNOWN_MODEL) is None, 'catalogue fixture moved'


# ── 1. the verdict ───────────────────────────────────────────────────────────

class TestVerdict:
    def test_no_effort_configured_is_not_requested_and_not_inert(self):
        for effort in (None, '', '   '):
            verdict = reasoning_effort_applicability(effort, 'gpt-5', vendor='openai')
            assert verdict.kind == REASONING_EFFORT_NOT_REQUESTED
            assert verdict.send is False
            assert verdict.applicable is False
            # Nothing was asked for, so nothing can be inert.
            assert verdict.inert is False

    def test_advertised_effort_is_sent(self):
        verdict = reasoning_effort_applicability('high', 'gpt-5', vendor='openai')
        assert verdict.kind == REASONING_EFFORT_APPLICABLE
        assert verdict.send is True
        assert verdict.applicable is True
        assert verdict.inert is False
        assert verdict.advertised_efforts == ('minimal', 'low', 'medium', 'high')
        assert 'high' in verdict.reason

    def test_effort_the_model_does_not_advertise_is_inert_and_names_the_ones_it_does(self):
        verdict = reasoning_effort_applicability('minimal', 'o3', vendor='openai')
        assert verdict.kind == REASONING_EFFORT_NOT_ADVERTISED
        assert (verdict.send, verdict.inert, verdict.catalogue_backed) == (
            False, True, True
        )
        for advertised in ('low', 'medium', 'high'):
            assert advertised in verdict.reason

    def test_model_that_does_not_reason_is_inert(self):
        verdict = reasoning_effort_applicability('high', 'gpt-4o', vendor='openai')
        assert verdict.kind == REASONING_EFFORT_NO_REASONING
        assert verdict.inert is True
        assert verdict.send is False

    def test_model_that_reasons_without_modelled_efforts_is_left_alone(self):
        verdict = reasoning_effort_applicability(
            'high', UNMODELLED_MODEL, vendor='anthropic'
        )
        assert verdict.kind == REASONING_EFFORT_UNMODELLED
        assert verdict.inert is True
        assert verdict.send is False

    def test_enumerated_efforts_win_over_the_unmodelled_flag(self):
        """Both flags set: a listed effort is still applicable, an unlisted one is not."""
        quoted = reasoning_effort_applicability('high', MIXED_MODEL, vendor='anthropic')
        assert quoted.kind == REASONING_EFFORT_APPLICABLE
        assert quoted.send is True

        unlisted = reasoning_effort_applicability(
            'minimal', MIXED_MODEL, vendor='anthropic'
        )
        assert unlisted.kind == REASONING_EFFORT_UNMODELLED
        assert unlisted.send is False

    def test_unknown_model_is_withheld_and_says_so_unconfirmed(self):
        verdict = reasoning_effort_applicability(
            'high', UNKNOWN_MODEL, vendor='openai'
        )
        assert verdict.kind == REASONING_EFFORT_UNKNOWN
        # "We do not know" is not "it advertises support": an unsupported
        # parameter is a vendor 400 that fails the whole request, so the
        # unconfirmed case withholds exactly like the refused one.
        assert verdict.send is False
        assert verdict.inert is True
        assert verdict.applicable is False
        assert verdict.catalogue_backed is False
        assert UNKNOWN_MODEL in verdict.reason
        # The reason names the uncertainty, not a refusal by the model.
        assert 'could not be confirmed' in verdict.reason
        assert 'is not sent' in verdict.reason

    def test_unknown_vendor_is_its_own_outcome_and_is_withheld(self):
        verdict = reasoning_effort_applicability('high', 'gpt-5')
        assert verdict.kind == REASONING_EFFORT_UNKNOWN
        assert verdict.vendor is None
        assert verdict.send is False
        assert verdict.inert is True
        # A model name alone is not a vendor: 'gpt-5' must not be borrowed by
        # another vendor's entry.
        assert verdict.catalogue_backed is False
        assert 'cannot tell which vendor' in verdict.reason
        assert 'could not be confirmed' in verdict.reason

    def test_provider_type_resolves_the_vendor_when_none_is_given(self):
        verdict = reasoning_effort_applicability(
            'high', APPLICABLE_MODEL, provider_type='openai'
        )
        assert verdict.kind == REASONING_EFFORT_APPLICABLE
        assert verdict.vendor == 'openai'

    def test_an_explicit_vendor_wins_over_the_provider_type_probe(self):
        verdict = reasoning_effort_applicability(
            'high', APPLICABLE_MODEL, vendor='openai', provider_type='anthropic'
        )
        assert verdict.kind == REASONING_EFFORT_APPLICABLE
        assert verdict.vendor == 'openai'

    def test_a_protocol_is_not_a_vendor(self):
        verdict = reasoning_effort_applicability(
            'high', 'gpt-5', provider_type='openai_compatible'
        )
        assert verdict.vendor is None
        assert verdict.kind == REASONING_EFFORT_UNKNOWN

    def test_the_verdict_is_frozen(self):
        verdict = reasoning_effort_applicability('high', 'gpt-5', vendor='openai')
        with pytest.raises(dataclasses.FrozenInstanceError):
            verdict.kind = REASONING_EFFORT_NO_REASONING

    def test_as_dict_is_json_serialisable_and_carries_the_reason(self):
        verdict = reasoning_effort_applicability('high', 'gpt-4o', vendor='openai')
        payload = verdict.as_dict()
        assert payload['kind'] == REASONING_EFFORT_NO_REASONING
        assert payload['inert'] is True
        assert payload['advertised_efforts'] == []
        assert payload['model'] == 'gpt-4o'
        assert payload['vendor'] == 'openai'
        assert json.loads(json.dumps(payload)) == payload

    def test_every_verdict_carries_a_reason(self):
        verdicts = [
            reasoning_effort_applicability(effort, model, vendor=vendor)
            for effort, model, vendor in [
                (None, 'gpt-5', 'openai'),
                ('high', 'gpt-5', 'openai'),
                ('minimal', 'o3', 'openai'),
                ('high', 'gpt-4o', 'openai'),
                ('high', UNMODELLED_MODEL, 'anthropic'),
                ('high', UNKNOWN_MODEL, 'openai'),
                ('high', 'gpt-5', None),
            ]
        ]
        assert len({verdict.kind for verdict in verdicts}) == 6
        for verdict in verdicts:
            assert verdict.reason, f'{verdict.kind} has no reason'
        assert isinstance(verdicts[0], ReasoningEffortApplicability)


# ── 2. the OpenAI-compatible wire ────────────────────────────────────────────

def _completion():
    """A real SDK ``ChatCompletion`` so the adapter parses it for real."""
    from openai.types.chat import ChatCompletion
    from openai.types.chat.chat_completion import Choice
    from openai.types.chat.chat_completion_message import ChatCompletionMessage
    from openai.types.completion_usage import CompletionUsage

    return ChatCompletion(
        id='resp-1',
        choices=[
            Choice(
                index=0,
                finish_reason='stop',
                message=ChatCompletionMessage(role='assistant', content='ok'),
            )
        ],
        created=0,
        model='gpt-4o',
        object='chat.completion',
        usage=CompletionUsage(prompt_tokens=1, completion_tokens=1, total_tokens=2),
    )


class _RecordingSyncCompletions:
    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return _completion()


class _RecordingAsyncCompletions:
    def __init__(self):
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return _EmptyStream()


class _EmptyStream:
    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration

    async def close(self):
        return None


def _openai_provider(model, **overrides):
    pytest.importorskip('openai')
    from llm_providers.openai_compatible import OpenAICompatibleProvider

    provider = OpenAICompatibleProvider(
        ProviderConfig(api_key='sk-test', model=model, timeout=5, **overrides)
    )
    client = SimpleNamespace(
        chat=SimpleNamespace(completions=_RecordingSyncCompletions()),
        base_url='https://api.example.com/v1',
    )
    provider.client = client
    # Only populated on demand by _ensure_async_client(); pre-seeding it is the
    # supported seam (see tests/providers/test_openai_streaming.py).
    provider._async_client = SimpleNamespace(
        chat=SimpleNamespace(completions=_RecordingAsyncCompletions())
    )
    return provider


def _sent_body(provider, effort='high'):
    """One sync call; returns the kwargs the adapter handed the SDK.

    ``effort`` is what the turn loop would pass (``reasoning_effort`` is a
    per-request parameter, read from the live config each turn), and ``None``
    means the operator configured none.
    """
    extra = {} if effort is None else {'reasoning_effort': effort}
    provider.chat_completion(messages=MESSAGES, **extra)
    return provider.client.chat.completions.calls[-1]


def _sent_stream_body(provider, effort='high'):
    extra = {} if effort is None else {'reasoning_effort': effort}

    async def _drain():
        return [
            event async for event in provider.stream_completion(messages=MESSAGES, **extra)
        ]

    asyncio.run(_drain())
    return provider._async_client.chat.completions.calls[-1]


class TestOpenAIWire:
    def test_applicable_effort_reaches_the_body(self):
        provider = _openai_provider(APPLICABLE_MODEL, vendor='openai')
        body = _sent_body(provider)
        assert body['reasoning_effort'] == 'high'
        # Still an ordinary request: the param is additive, not a rewrite.
        assert body['model'] == APPLICABLE_MODEL
        assert body['messages'] == MESSAGES

    def test_applicable_effort_reaches_the_streamed_body(self):
        provider = _openai_provider(APPLICABLE_MODEL, vendor='openai')
        body = _sent_stream_body(provider)
        assert body['reasoning_effort'] == 'high'
        assert body['stream'] is True

    def test_effort_the_model_does_not_advertise_never_reaches_the_body(self):
        # o3 advertises low/medium/high; 'minimal' is the value it would 400 on.
        provider = _openai_provider(NOT_ADVERTISED_MODEL, vendor='openai')
        assert 'reasoning_effort' not in _sent_body(provider, effort='minimal')
        assert 'reasoning_effort' not in _sent_stream_body(provider, effort='minimal')

    def test_model_without_reasoning_never_receives_the_param(self):
        provider = _openai_provider(NO_REASONING_MODEL, vendor='openai')
        assert 'reasoning_effort' not in _sent_body(provider)

    def test_unmodelled_model_never_receives_the_param(self):
        provider = _openai_provider(UNMODELLED_MODEL, vendor='anthropic')
        assert 'reasoning_effort' not in _sent_body(provider)

    def test_unknown_model_never_reaches_the_body_and_is_logged(self, monkeypatch):
        from llm_providers import openai_compatible

        captured = []
        monkeypatch.setattr(
            openai_compatible,
            'log',
            lambda level, component, message: captured.append((level, component, message)),
        )
        provider = _openai_provider(UNKNOWN_MODEL, vendor='openai')
        assert 'reasoning_effort' not in _sent_body(provider)
        assert 'reasoning_effort' not in _sent_stream_body(provider)
        # Withheld-because-unknown is as visible as withheld-because-unsupported:
        # same component, same line shape, and it says what is missing.
        complaints = [
            message for level, component, message in captured
            if component == 'llm.openai' and 'reasoning_effort' in message
        ]
        assert len(complaints) == 2
        for complaint in complaints:
            assert complaint.startswith('reasoning_effort not sent: ')
            assert UNKNOWN_MODEL in complaint
            assert 'could not be confirmed' in complaint

    def test_vendor_is_resolved_from_the_provider_type_when_absent(self):
        provider = _openai_provider(APPLICABLE_MODEL, provider_type='openai')
        assert _sent_body(provider)['reasoning_effort'] == 'high'

    def test_unknown_vendor_never_reaches_the_body_and_is_logged(self, monkeypatch):
        from llm_providers import openai_compatible

        captured = []
        monkeypatch.setattr(
            openai_compatible,
            'log',
            lambda level, component, message: captured.append((level, component, message)),
        )
        # A protocol ('openai_compatible') is not a vendor, so nothing confirms
        # that this model takes the parameter.
        provider = _openai_provider(
            APPLICABLE_MODEL, provider_type='openai_compatible'
        )
        assert 'reasoning_effort' not in _sent_body(provider)
        complaints = [
            message for level, component, message in captured
            if component == 'llm.openai' and 'reasoning_effort' in message
        ]
        assert len(complaints) == 1
        assert complaints[0].startswith('reasoning_effort not sent: ')
        assert 'which vendor' in complaints[0]

    def test_an_inert_effort_is_logged_with_its_reason(self, monkeypatch):
        from llm_providers import openai_compatible

        captured = []
        monkeypatch.setattr(
            openai_compatible,
            'log',
            lambda level, component, message: captured.append((level, component, message)),
        )
        provider = _openai_provider(NO_REASONING_MODEL, vendor='openai')
        _sent_body(provider)
        complaints = [
            message for level, component, message in captured
            if component == 'llm.openai' and 'reasoning_effort' in message
        ]
        assert len(complaints) == 1
        assert 'gpt-4o' in complaints[0]
        assert 'does not support reasoning' in complaints[0]

    def test_no_effort_configured_sends_nothing_and_says_nothing(self, monkeypatch):
        from llm_providers import openai_compatible

        captured = []
        monkeypatch.setattr(
            openai_compatible,
            'log',
            lambda level, component, message: captured.append(message),
        )
        provider = _openai_provider(APPLICABLE_MODEL, vendor='openai')
        assert 'reasoning_effort' not in _sent_body(provider, effort=None)
        assert not [message for message in captured if 'reasoning_effort' in message]


# ── 3. the Anthropic wire: never sent ────────────────────────────────────────

class _RecordingMessages:
    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            content=[SimpleNamespace(type='text', text='ok')],
            stop_reason='end_turn',
            usage=SimpleNamespace(input_tokens=1, output_tokens=1),
            model=MIXED_MODEL,
        )


def _anthropic_provider(model):
    pytest.importorskip('anthropic')
    from llm_providers import anthropic_provider

    provider = anthropic_provider.AnthropicProvider(
        ProviderConfig(api_key='test-key', model=model, timeout=5, vendor='anthropic')
    )
    provider.client = SimpleNamespace(messages=_RecordingMessages())
    return provider


class TestAnthropicWire:
    def test_effort_is_never_put_in_the_messages_request(self):
        provider = _anthropic_provider(MIXED_MODEL)
        provider.chat_completion(messages=MESSAGES, reasoning_effort='high')
        body = provider.client.messages.calls[-1]
        # The kwarg is popped, not merely ignored: **kwargs spread would
        # otherwise hand the SDK an unknown parameter.
        assert 'reasoning_effort' not in body
        assert body['temperature'] == provider.config.temperature
        assert 'thinking' not in body, 'no token budget may be invented'

    def test_dropping_the_effort_is_logged_with_the_model(self, monkeypatch):
        from llm_providers import anthropic_provider

        captured = []
        monkeypatch.setattr(
            anthropic_provider,
            'log',
            lambda level, component, message: captured.append(
                (level, component, message)
            ),
        )
        provider = _anthropic_provider(MIXED_MODEL)
        provider.chat_completion(messages=MESSAGES, reasoning_effort='high')
        dropped = [
            message for level, component, message in captured
            if component == 'llm.anthropic' and 'reasoning_effort' in message
        ]
        assert len(dropped) == 1
        assert MIXED_MODEL in dropped[0]

    def test_the_synthesised_stream_path_also_drops_it(self):
        """The adapter has no native stream: llm_client replays chat_completion."""
        provider = _anthropic_provider(MIXED_MODEL)
        provider.chat_completion(messages=MESSAGES, reasoning_effort='high')
        assert 'reasoning_effort' not in provider.client.messages.calls[-1]


# ── 4. the effective-config payload ──────────────────────────────────────────

_DEFINITION: Dict[str, Any] = {
    'name': 'analyst',
    'description': 'analyst worker',
    'system_prompt': 'persisted prompt',
    'tools': [],
    'worker_permissions': {'filesystem': 'read'},
    'reasoning_effort': 'high',
}


@pytest.fixture()
def ws_dir(tmp_path):
    directory = tmp_path / 'workspaces' / 'ws1'
    (directory / 'workers' / 'session-1' / 'analyst').mkdir(parents=True)
    (directory / 'workers.json').write_text(
        json.dumps([dict(_DEFINITION)]), encoding='utf-8'
    )
    return directory


@pytest.fixture()
def route_module(ws_dir, monkeypatch):
    module = pytest.importorskip('web_ui.backend.workspace_routes')
    monkeypatch.setattr(module, 'ensure_workspace_dirs', lambda ws_id: None)
    monkeypatch.setattr(module, '_workspace_dir', lambda ws_id: ws_dir)
    return module


def _agent_config(**overrides: Any):
    from agent.config import AgentConfig

    values: Dict[str, Any] = dict(
        model=APPLICABLE_MODEL,
        provider_type='openai',
        base_url='https://api.example.com/v1',
        system_prompt='persisted prompt',
        temperature=0.9,
        max_turns=40,
        workspace_path='/tmp/ws1',
        reasoning_effort='high',
    )
    values.update(overrides)
    config = AgentConfig(**values)
    config.system_prompt = values['system_prompt']
    return config


def _thread(config):
    return SimpleNamespace(
        worker_name='analyst',
        instance_id=1,
        _agent=SimpleNamespace(config=config),
        definition=dict(_DEFINITION),
    )


def _effective(route_module, monkeypatch, config):
    """Run the effective route with *config* live (``None`` = no live agent).

    The manager is installed through ``monkeypatch`` so the module accessor is
    restored at teardown.  A bare ``route_module._resolve_worker_manager = ...``
    outlives this file and makes every later test in the session resolve the
    manager invented here instead of the one it patched in itself.
    """
    threads = [] if config is None else [_thread(config)]
    manager = SimpleNamespace(
        list_workers=lambda session_id=None: list(threads),
        _registry=SimpleNamespace(get_all_workers=lambda: {}),
    )
    monkeypatch.setattr(route_module, '_resolve_worker_manager', lambda: manager)
    return asyncio.run(
        route_module.get_worker_effective_config(
            request=None,
            ws_id='ws1',
            name='analyst',
            session_id=None,
            instance_id=None,
        )
    )


class TestEffectiveConfigPayload:
    def test_an_applicable_effort_is_reported_as_such(self, route_module, monkeypatch):
        payload = _effective(route_module, monkeypatch, _agent_config())
        applicability = payload['fields']['reasoning_effort']['applicability']
        assert applicability['kind'] == REASONING_EFFORT_APPLICABLE
        assert applicability['applicable'] is True
        assert applicability['inert'] is False
        assert applicability['vendor'] == 'openai'
        assert applicability['model'] == APPLICABLE_MODEL

    def test_an_inert_effort_is_reported_inert_with_a_reason(self, route_module, monkeypatch):
        payload = _effective(route_module, monkeypatch, _agent_config(model=NO_REASONING_MODEL))
        applicability = payload['fields']['reasoning_effort']['applicability']
        assert applicability['kind'] == REASONING_EFFORT_NO_REASONING
        assert applicability['inert'] is True
        assert applicability['reason']
        assert NO_REASONING_MODEL in applicability['reason']

    def test_the_rest_of_the_field_report_is_untouched(self, route_module, monkeypatch):
        payload = _effective(route_module, monkeypatch, _agent_config())
        field = payload['fields']['reasoning_effort']
        assert set(field) == {
            'definition_field', 'live', 'persisted', 'agrees', 'tier', 'applicability'
        }
        assert field['live'] == 'high'
        assert field['persisted'] == 'high'
        assert field['agrees'] is True

    def test_no_live_agent_means_no_verdict_rather_than_an_invented_model(
        self, route_module, monkeypatch
    ):
        payload = _effective(route_module, monkeypatch, None)
        field = payload['fields']['reasoning_effort']
        assert payload['live_available'] is False
        # ``WorkerDefinition`` carries the effort but not the model: the
        # question has no answer yet, and ``None`` says so.
        assert field['applicability'] is None

    def test_no_effort_configured_is_reported_as_not_requested(self, route_module, monkeypatch):
        payload = _effective(route_module, monkeypatch, _agent_config(reasoning_effort=None))
        applicability = payload['fields']['reasoning_effort']['applicability']
        assert applicability['kind'] == REASONING_EFFORT_NOT_REQUESTED
        assert applicability['inert'] is False
