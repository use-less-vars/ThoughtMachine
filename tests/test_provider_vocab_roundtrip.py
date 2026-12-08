"""Round-trip contract for the provider token vocabulary.

The frontend used to speak its own provider names ('local', 'openai', ...) and
the backend re-mapped them onto protocols, which is exactly the kind of pair of
dictionaries that drifts. The contract now is IDENTITY: a frontend 'provider'
token IS the backend protocol token, and the only translation left is the
vocabulary lookup that WARNS about tokens the backend cannot use.

These tests pin both directions for every token in the vocabulary, and pin that
an unrecognised token is passed through verbatim (never silently rewritten to a
default) so a stale or future token stays visible instead of being masked.
"""
import pytest

from llm_providers.protocol_specs import (
    ALIASES,
    DEFAULT_PROTOCOL,
    NOT_IMPLEMENTED,
    PROTOCOLS,
)
from web_ui.backend.config_manager import (
    PROVIDER_TOKEN_VOCABULARY,
    backend_to_frontend_config,
    provider_token_reason,
    translate_frontend_config,
)

VOCABULARY = sorted(PROVIDER_TOKEN_VOCABULARY)


def test_vocabulary_is_protocols_plus_aliases():
    assert VOCABULARY == sorted({*PROTOCOLS, *ALIASES})


def test_vocabulary_is_identity_map():
    assert all(token == canonical for token, canonical in PROVIDER_TOKEN_VOCABULARY.items())


@pytest.mark.parametrize("token", VOCABULARY)
def test_frontend_to_backend_is_identity(token):
    backend = translate_frontend_config({"provider": token})
    assert backend["provider_type"] == token
    assert "provider" not in backend


@pytest.mark.parametrize("token", VOCABULARY)
def test_backend_to_frontend_is_identity(token):
    frontend = backend_to_frontend_config({"provider_type": token})
    assert frontend["provider"] == token


@pytest.mark.parametrize("token", VOCABULARY)
def test_round_trip_survives_both_directions(token):
    backend = translate_frontend_config({"provider": token})
    assert backend_to_frontend_config(backend)["provider"] == token


@pytest.mark.parametrize("token", sorted(NOT_IMPLEMENTED))
def test_recognised_but_unimplemented_tokens_are_not_in_the_vocabulary(token):
    assert token not in PROVIDER_TOKEN_VOCABULARY
    assert "not implemented" in (provider_token_reason(token) or "")


@pytest.mark.parametrize("token", ["local", "openai", "deepseek", "openai_compatible", "anthropic"])
def test_supported_tokens_have_no_reason(token):
    assert provider_token_reason(token) is None


def test_unknown_token_is_passed_through_verbatim():
    """A token nobody recognises must not be rewritten to the default."""
    assert "nonsense-provider" not in PROVIDER_TOKEN_VOCABULARY
    backend = translate_frontend_config({"provider": "nonsense-provider"})
    assert backend["provider_type"] == "nonsense-provider"
    assert backend_to_frontend_config({"provider_type": "nonsense-provider"})["provider"] == (
        "nonsense-provider"
    )
    assert "unknown" in (provider_token_reason("nonsense-provider") or "").lower()


def test_missing_provider_falls_back_to_the_default_protocol():
    assert backend_to_frontend_config({"provider_type": ""})["provider"] == DEFAULT_PROTOCOL
    assert backend_to_frontend_config({})["provider"] == DEFAULT_PROTOCOL
