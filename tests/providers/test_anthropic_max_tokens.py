"""Catalogue-backed ``max_tokens`` for ``AnthropicProvider.chat_completion``.

The Messages API requires ``max_tokens`` on every request, so the adapter has
to send *something*.  It used to hard-code a single number, which is a
transport floor -- not a fact about any model -- so every model whose real
``max_output`` is larger was silently under-asked.

Precedence pinned here (see ``AnthropicProvider._max_tokens_for_request``):

1. an explicit ``max_tokens`` kwarg passed to ``chat_completion``,
2. ``ModelInfo.max_output`` from the model catalogue for the exact model id,
3. ``ANTHROPIC_TRANSPORT_FLOOR_MAX_TOKENS`` plus a one-shot warning.

Everything runs against the fake SDK client seam used by
``tests/providers/test_anthropic_tool_roundtrip.py``: no network, no API key.
"""

from pathlib import Path

import pytest
from types import SimpleNamespace

from llm_providers import anthropic_provider as ap
from llm_providers.base import ProviderConfig
from llm_providers.model_catalogue import get_model

#: In the catalogue with ``max_output=64000``; the point of the change.
CATALOGUED_MODEL = 'claude-haiku-4-5'
#: Real Anthropic id that the catalogue does not carry -> floor + warning.
UNCATALOGUED_MODEL = 'claude-3-haiku-20240307'
#: Aggregator spelling: right model, wrong key.  Never stripped and guessed at.
NAMESPACED_MODEL = 'anthropic/claude-haiku-4-5'


# ---------------------------------------------------------------------------
# Fake Anthropic SDK surface (same seam as test_anthropic_tool_roundtrip.py)
# ---------------------------------------------------------------------------

def _response():
    return SimpleNamespace(
        content=[SimpleNamespace(type='text', text='ok')],
        stop_reason='end_turn',
        usage=SimpleNamespace(input_tokens=11, output_tokens=7),
        model='claude-3-haiku-20240307',
    )


class _RecordingMessages:
    """``client.messages`` stand-in: records every ``create(**kwargs)`` call."""

    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return _response()


class _FakeClient:
    def __init__(self):
        self.messages = _RecordingMessages()


@pytest.fixture(autouse=True)
def _warnings(monkeypatch):
    """Fresh warn-once state per test, plus the WARNINGs it logged.

    Only WARNING-level calls are kept (the adapter also DEBUG-logs every
    request body); a test asserting ``_warnings == []`` is therefore asserting
    "nothing complained", not "nothing was logged at all".
    """
    ap._warned_unknown_output_limits.clear()
    captured = []

    def _capture(level, component, message, **kwargs):
        if level == 'WARNING':
            captured.append((level, component, message))

    monkeypatch.setattr(ap, 'log', _capture)
    yield captured
    ap._warned_unknown_output_limits.clear()


def _provider(model):
    pytest.importorskip('anthropic')
    provider = ap.AnthropicProvider(
        ProviderConfig(api_key='test-key', model=model, timeout=5)
    )
    provider.client = _FakeClient()
    return provider


def _sent_max_tokens(provider, **kwargs):
    provider.chat_completion(messages=[{'role': 'user', 'content': 'hi'}], **kwargs)
    return provider.client.messages.calls[-1]['max_tokens']


# ---------------------------------------------------------------------------
# 1. catalogue wins over the floor
# ---------------------------------------------------------------------------

def test_catalogued_model_sends_catalogue_max_output(_warnings):
    info = get_model('anthropic', CATALOGUED_MODEL)
    assert info is not None and info.max_output == 64000, 'fixture model moved'
    provider = _provider(CATALOGUED_MODEL)

    assert _sent_max_tokens(provider) == 64000
    assert _warnings == []


def test_larger_catalogued_model_gets_its_own_budget(_warnings):
    provider = _provider('claude-sonnet-5')  # max_output 128000
    assert _sent_max_tokens(provider) == 128000
    provider = _provider('claude-haiku-5-5')  # max_output 128000, different tier
    assert _sent_max_tokens(provider) == 128000
    assert _warnings == []


# ---------------------------------------------------------------------------
# 2. unknown model -> transport floor, said out loud once
# ---------------------------------------------------------------------------

def test_uncatalogued_model_falls_back_to_transport_floor(_warnings):
    assert get_model('anthropic', UNCATALOGUED_MODEL) is None
    provider = _provider(UNCATALOGUED_MODEL)

    assert _sent_max_tokens(provider) == ap.ANTHROPIC_TRANSPORT_FLOOR_MAX_TOKENS
    assert len(_warnings) == 1
    level, component, message = _warnings[0]
    assert level == 'WARNING'
    assert component == 'llm.anthropic'
    assert UNCATALOGUED_MODEL in message
    assert 'max_tokens' in message


def test_unknown_model_warns_once_per_process(_warnings):
    provider = _provider(UNCATALOGUED_MODEL)
    _sent_max_tokens(provider)
    _sent_max_tokens(provider)
    _sent_max_tokens(provider)

    assert len(_warnings) == 1, 'warning must not repeat once per request'


# ---------------------------------------------------------------------------
# 3. aggregator ids are not guessed at
# ---------------------------------------------------------------------------

def test_namespaced_model_is_not_stripped_and_guessed(_warnings):
    assert get_model('anthropic', NAMESPACED_MODEL) is None
    provider = _provider(NAMESPACED_MODEL)

    # Sending 64000 here would be a guess; the bare id is derivable by string
    # surgery but the catalogue was never asked about that id, so we fall back.
    assert _sent_max_tokens(provider) == ap.ANTHROPIC_TRANSPORT_FLOOR_MAX_TOKENS
    assert len(_warnings) == 1
    assert NAMESPACED_MODEL in _warnings[0][2]


# ---------------------------------------------------------------------------
# 4. an explicit caller override beats the catalogue
# ---------------------------------------------------------------------------

def test_explicit_kwarg_wins_over_catalogue(_warnings):
    provider = _provider(CATALOGUED_MODEL)
    assert _sent_max_tokens(provider, max_tokens=12345) == 12345
    assert _warnings == []


def test_explicit_kwarg_wins_for_unknown_model(_warnings):
    provider = _provider(UNCATALOGUED_MODEL)
    assert _sent_max_tokens(provider, max_tokens=777) == 777
    assert _warnings == [], 'an explicit budget needs no fallback warning'


def test_explicit_kwarg_beats_floor_even_when_smaller(_warnings):
    provider = _provider(UNCATALOGUED_MODEL)
    assert _sent_max_tokens(provider, max_tokens=64) == 64


# ---------------------------------------------------------------------------
# 5. exactly one source of the floor in the request path
# ---------------------------------------------------------------------------

def test_request_path_has_a_single_named_floor_literal():
    source = Path(ap.__file__).read_text(encoding='utf-8')
    lines = source.splitlines()
    hits = [number for number, line in enumerate(lines, start=1) if '4096' in line]

    assert ap.ANTHROPIC_TRANSPORT_FLOOR_MAX_TOKENS == 4096
    assert len(hits) == 1, (
        f'the floor must live in one place only; literal found on lines {hits}'
    )
    assert lines[hits[0] - 1].strip() == 'ANTHROPIC_TRANSPORT_FLOOR_MAX_TOKENS = 4096'
    # The comment above the constant says what the number is (and is not).
    assert 'transport' in '\n'.join(lines[hits[0] - 8:hits[0]]).lower()


def test_chat_completion_asks_the_helper_for_the_budget():
    source = Path(ap.__file__).read_text(encoding='utf-8')
    request_line = next(
        line for line in source.splitlines() if 'api_kwargs = {' in line
    )
    assert "'max_tokens': self._max_tokens_for_request(" in request_line
