"""The provider profile's ``vendor``: inferred, persisted, and carried to the wire.

``provider_type`` is a PROTOCOL (``openai_compatible`` / ``anthropic`` ...), and
a protocol is not a vendor.  The model catalogue is keyed by ``(vendor, model)``,
so a profile whose ``provider_type`` is ``openai_compatible`` -- the whole
OpenAI-compatible family -- had no way to name the vendor behind it, and every
catalogue lookup (pricing, vision, max output) silently fell through to the
deprecated tables or to a name heuristic.

``vendor`` is that name.  This module pins the four facts that make it real:

* it is INFERRED once, in the single profile normaliser, from
  ``provider_type``/``protocol`` and only when the catalogue already knows the
  string (``get_vendor(...) is not None``).  It is never guessed:
  ``openai_compatible`` names a protocol spoken by dozens of vendors and
  ``local`` names none, so both infer ``None``;
* an explicitly stated ``vendor`` is kept verbatim -- it is the only hint that
  can name the vendor behind ``openai_compatible``;
* it survives a save/reload of ``providers.json``;
* it reaches ``ProviderConfig`` (through the factory) and WINS over the old
  ``provider_type`` probe in every catalogue lookup.
"""

import asyncio
import json
from types import SimpleNamespace

import pytest
from openai.types.chat import ChatCompletion
from openai.types.chat.chat_completion import Choice
from openai.types.chat.chat_completion_message import ChatCompletionMessage
from openai.types.completion_usage import CompletionUsage

from agent.config.models import (
    RESPAWN_BLOCKING_FIELDS,
    RESTART_REQUIRED,
    AgentConfig,
    respawn_fields_differ,
)
from agent.config.provider_profile import ProviderManager, ProviderProfile
from llm_providers import openai_compatible
from llm_providers.base import LLMResponse, ProviderConfig
from llm_providers.factory import ProviderFactory
from llm_providers.model_catalogue import get_vendor
from llm_providers.openai_compatible import OpenAICompatibleProvider

MODEL = 'gpt-4'
BASE_URL = 'https://api.example.com/v1'
MESSAGES = [{'role': 'user', 'content': 'hi'}]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

@pytest.fixture
def store(tmp_path):
    return tmp_path / 'providers.json'


def _completion(content='ok'):
    return ChatCompletion(
        id='resp-1',
        choices=[
            Choice(
                index=0,
                finish_reason='stop',
                message=ChatCompletionMessage(role='assistant', content=content),
            )
        ],
        created=0,
        model=MODEL,
        object='chat.completion',
        usage=CompletionUsage(prompt_tokens=1, completion_tokens=1, total_tokens=2),
    )


class _FakeSyncCompletions:
    def __init__(self, response):
        self._response = response
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self._response


class FakeSyncClient:
    def __init__(self):
        self.chat = SimpleNamespace(completions=_FakeSyncCompletions(_completion()))
        self.base_url = BASE_URL


class FakeStreamEmpty:
    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration

    async def close(self):
        return None


class _FakeAsyncCompletions:
    def __init__(self):
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return FakeStreamEmpty()


class FakeAsyncClient:
    def __init__(self):
        self.chat = SimpleNamespace(completions=_FakeAsyncCompletions())
        self.base_url = BASE_URL


def _provider(**overrides):
    """An OpenAI-compatible provider whose SDK client is never called."""
    return OpenAICompatibleProvider(
        ProviderConfig(api_key='sk-test', model=MODEL, timeout=5, **overrides)
    )


def _record_wire_vendor(monkeypatch):
    """Replace ``build_wire_messages`` and record the ``vendor`` it was given.

    The two call sites (chat + streaming) hand the resolved vendor to
    ``build_wire_messages``; recording it there is the cheapest way to observe
    the resolution without reaching into the catalogue.
    """
    seen = {}

    def fake_wire(messages, **kwargs):
        seen['vendor'] = kwargs.get('vendor')
        return list(messages)

    monkeypatch.setattr(openai_compatible, 'build_wire_messages', fake_wire)
    return seen


def _drain(provider):
    async def _run():
        return [event async for event in provider.stream_completion(messages=MESSAGES)]

    return asyncio.run(_run())


# ---------------------------------------------------------------------------
# 1. inference -- the one rule, applied in the one normaliser
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    'provider_type, expected',
    [
        # The catalogue knows these names as VENDORS: the protocol string and
        # the vendor string happen to be the same word.
        ('openai', 'openai'),
        ('deepseek', 'deepseek'),
        ('anthropic', 'anthropic'),
        # These name a PROTOCOL (or nothing at all), never a vendor: guessing
        # here would attach another vendor's prices and capabilities.
        ('openai_compatible', None),
        ('local', None),
    ],
)
def test_the_vendor_is_inferred_only_when_the_catalogue_knows_the_name(
    provider_type, expected
):
    profile = ProviderProfile(
        id='p1', label='P1', provider_type=provider_type, default_model='m1'
    )

    # The expectation is anchored on the catalogue itself, not on a table in
    # this test: a vendor id that stops existing must fail here.
    if expected is not None:
        assert get_vendor(expected) is not None
    assert profile.vendor == expected


def test_an_explicit_vendor_is_kept_verbatim():
    # ``openai_compatible`` names no vendor, so the profile is the only source.
    stated = ProviderProfile(
        id='p1', label='P1', provider_type='openai_compatible', vendor='deepseek'
    )
    assert stated.vendor == 'deepseek'

    # ...and it also WINS over what the provider_type would have inferred: the
    # profile's word is data, the probe is only a fallback.
    overriding = ProviderProfile(
        id='p2', label='P2', provider_type='openai', vendor='anthropic'
    )
    assert overriding.vendor == 'anthropic'


# ---------------------------------------------------------------------------
# 2. persistence
# ---------------------------------------------------------------------------

def test_the_vendor_survives_a_save_and_reload(store):
    manager = ProviderManager(file_path=store)
    manager.add_profile(
        ProviderProfile(
            id='p1',
            label='P1',
            provider_type='deepseek',
            base_url=BASE_URL,
            api_key='sk-test',
            default_model='deepseek-chat',
        )
    )
    assert manager.save() is True

    stored = json.loads(store.read_text(encoding='utf-8'))['profiles'][0]
    assert stored['vendor'] == 'deepseek', 'the inferred vendor must be persisted'

    reloaded = ProviderManager(file_path=store).get_profile('p1')
    assert reloaded.vendor == 'deepseek'
    # The inferred value round-trips through the normaliser a second time and
    # stays put: inference must be idempotent.
    assert reloaded.public_dict()['vendor'] == 'deepseek'


def test_a_none_vendor_is_persisted_as_none(store):
    manager = ProviderManager(file_path=store)
    manager.add_profile(
        ProviderProfile(id='p1', label='P1', provider_type='openai_compatible')
    )
    assert manager.save() is True

    stored = json.loads(store.read_text(encoding='utf-8'))['profiles'][0]
    assert 'vendor' in stored and stored['vendor'] is None

    assert ProviderManager(file_path=store).get_profile('p1').vendor is None


# ---------------------------------------------------------------------------
# 3. the factory carries it into ProviderConfig
# ---------------------------------------------------------------------------

def test_the_factory_pipes_the_vendor_into_the_provider_config():
    provider = ProviderFactory.create_provider(
        'openai_compatible', api_key='sk-test', model=MODEL, vendor='deepseek'
    )
    assert provider.config.vendor == 'deepseek'
    # The old hint is still carried, unchanged: the vendor wins, it does not
    # replace what the profile said.
    assert provider.config.provider_type == 'openai_compatible'

    silent = ProviderFactory.create_provider(
        'openai_compatible', api_key='sk-test', model=MODEL
    )
    assert silent.config.vendor is None


# ---------------------------------------------------------------------------
# 4. the catalogue lookups prefer config.vendor over the provider_type probe
# ---------------------------------------------------------------------------

def test_chat_completion_prefers_the_profile_vendor(monkeypatch):
    seen = _record_wire_vendor(monkeypatch)

    # vendor set -> wins, even though provider_type names another vendor.
    explicit = _provider(vendor='deepseek', provider_type='openai')
    explicit.client = FakeSyncClient()
    explicit.chat_completion(MESSAGES)
    assert seen['vendor'] == 'deepseek'

    # vendor absent -> the legacy probe still resolves where it can.
    probed = _provider(vendor=None, provider_type='openai')
    probed.client = FakeSyncClient()
    probed.chat_completion(MESSAGES)
    assert seen['vendor'] == 'openai'

    # neither names a vendor -> None (the name heuristic decides downstream).
    unknown = _provider(vendor=None, provider_type='openai_compatible')
    unknown.client = FakeSyncClient()
    unknown.chat_completion(MESSAGES)
    assert seen['vendor'] is None


def test_the_streaming_path_prefers_the_profile_vendor(monkeypatch):
    seen = _record_wire_vendor(monkeypatch)

    explicit = _provider(vendor='deepseek', provider_type='openai')
    explicit._async_client = FakeAsyncClient()
    _drain(explicit)
    assert seen['vendor'] == 'deepseek'

    probed = _provider(vendor=None, provider_type='openai')
    probed._async_client = FakeAsyncClient()
    _drain(probed)
    assert seen['vendor'] == 'openai'

    unknown = _provider(vendor=None, provider_type='openai_compatible')
    unknown._async_client = FakeAsyncClient()
    _drain(unknown)
    assert seen['vendor'] is None


def test_cost_lookup_prefers_the_profile_vendor(monkeypatch):
    calls = []

    def fake_get_model(vendor, model):
        calls.append((vendor, model))
        return None

    monkeypatch.setattr(openai_compatible, 'get_model', fake_get_model)
    response = LLMResponse(content='ok', usage={'prompt_tokens': 1, 'completion_tokens': 1})

    _provider(vendor='deepseek', provider_type='openai')._calculate_cost(response)
    assert calls[-1] == ('deepseek', MODEL)

    _provider(vendor=None, provider_type='openai')._calculate_cost(response)
    assert calls[-1] == ('openai', MODEL)

    # Nothing to look up under: the catalogue tier is skipped entirely rather
    # than queried under a vendor nobody named.
    before = len(calls)
    _provider(vendor=None, provider_type='openai_compatible')._calculate_cost(response)
    assert len(calls) == before


def test_the_anthropic_adapter_uses_the_vendor_and_falls_back_to_anthropic(monkeypatch):
    anthropic_provider = pytest.importorskip('llm_providers.anthropic_provider')
    calls = []

    def fake_get_model(vendor, model):
        calls.append((vendor, model))
        return None

    monkeypatch.setattr(anthropic_provider, 'get_model', fake_get_model)
    response = LLMResponse(content='ok', usage={'prompt_tokens': 1, 'completion_tokens': 1})

    stated = anthropic_provider.AnthropicProvider(
        ProviderConfig(api_key='sk-test', model='claude-3-5-sonnet', vendor='acme-gateway')
    )
    stated._calculate_cost(response)
    assert calls[-1] == ('acme-gateway', 'claude-3-5-sonnet')
    stated._max_tokens_for_request(None)
    assert calls[-1] == ('acme-gateway', 'claude-3-5-sonnet')

    # No vendor on the profile: this adapter has always looked under
    # ``anthropic``, and that fallback is unchanged.
    silent = anthropic_provider.AnthropicProvider(
        ProviderConfig(api_key='sk-test', model='claude-3-5-sonnet')
    )
    silent._calculate_cost(response)
    assert calls[-1] == ('anthropic', 'claude-3-5-sonnet')
    silent._max_tokens_for_request(None)
    assert calls[-1] == ('anthropic', 'claude-3-5-sonnet')


# ---------------------------------------------------------------------------
# 5. AgentConfig -- the setting must respawn, and change is detected
# ---------------------------------------------------------------------------

def test_the_vendor_is_a_respawn_blocking_restart_required_field():
    assert 'vendor' in RESPAWN_BLOCKING_FIELDS
    assert AgentConfig.FIELD_CATEGORIES['vendor'] == RESTART_REQUIRED


def test_a_vendor_change_is_detected_by_the_respawn_diff():
    assert respawn_fields_differ(AgentConfig(), AgentConfig(vendor='deepseek')) is True
    assert respawn_fields_differ(AgentConfig(vendor='deepseek'), AgentConfig()) is True
    assert (
        respawn_fields_differ(AgentConfig(vendor='deepseek'), AgentConfig(vendor='deepseek'))
        is False
    )


def test_resolve_from_profile_carries_the_vendor_onto_the_agent_config(store):
    manager = ProviderManager(file_path=store)
    manager.add_profile(
        ProviderProfile(
            id='p1', label='P1', provider_type='openai_compatible', vendor='deepseek'
        )
    )

    resolved = AgentConfig(provider_id='p1').resolve_from_profile(manager)
    assert resolved.vendor == 'deepseek'

    # A profile that names no vendor leaves the config's own value alone, like
    # every other empty profile field.
    manager.add_profile(
        ProviderProfile(id='p2', label='P2', provider_type='openai_compatible')
    )
    kept = AgentConfig(provider_id='p2', vendor='deepseek').resolve_from_profile(manager)
    assert kept.vendor == 'deepseek'
