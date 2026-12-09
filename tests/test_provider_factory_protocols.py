"""The factory dispatches on PROTOCOL, and keys come from one shared rule.

Covers the dispatch rewrite: protocol/alias resolution
(``llm_providers.protocol_specs``), the single environment-variable rule
(``llm_providers.key_resolution``) shared with ``Agent._has_api_key``, and the
auth/endpoint enforcement a provider profile implies.
"""
import pytest
from pydantic import ValidationError

from agent.config.provider_profile import ProviderProfile
from llm_providers.exceptions import InvalidConfigError, ProviderNotFoundError
from llm_providers.factory import ProviderFactory
from llm_providers.key_resolution import has_api_key, protocol_key_env_var, resolve_api_key


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    """No ambient key must decide an assertion here."""
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_COMPATIBLE_API_KEY",
                 "ACME_PROXY_KEY", "MOCK_API_KEY", "LOCAL_API_KEY"):
        monkeypatch.delenv(name, raising=False)


def _provider(**overrides):
    data = {
        "id": "p1",
        "label": "Profile",
        "provider_type": "openai_compatible",
        "base_url": "",
        "api_key": "sk-test",
        "default_model": "m1",
    }
    data.update(overrides)
    return data


# ── dispatch: protocol names and legacy aliases ────────────────────────────

@pytest.mark.parametrize("name", ["openai_compatible", "openai", "local", "deepseek"])
def test_every_openai_flavoured_name_builds_the_openai_adapter(name):
    provider = ProviderFactory.create_provider(name, api_key="sk-test")

    assert type(provider).__name__ == "OpenAICompatibleProvider"
    assert provider.config.api_key == "sk-test"


def test_anthropic_builds_the_anthropic_adapter():
    provider = ProviderFactory.create_provider("anthropic", api_key="sk-ant")

    assert type(provider).__name__ == "AnthropicProvider"


def test_the_openai_alias_still_implies_its_endpoint():
    provider = ProviderFactory.create_provider("openai", api_key="sk-test")

    assert provider.config.base_url == "https://api.openai.com/v1"


def test_an_explicit_base_url_always_wins_over_the_alias_endpoint():
    provider = ProviderFactory.create_provider(
        "openai", api_key="sk-test", base_url="https://proxy.example/v1"
    )

    assert provider.config.base_url == "https://proxy.example/v1"


def test_protocol_matching_is_case_and_space_tolerant():
    provider = ProviderFactory.create_provider("  Anthropic ", api_key="sk-ant")

    assert type(provider).__name__ == "AnthropicProvider"


# ── unknown vs not-implemented ─────────────────────────────────────────────

@pytest.mark.parametrize("name", ["google", "custom"])
def test_a_not_implemented_protocol_names_that_reason(name):
    with pytest.raises(ProviderNotFoundError) as excinfo:
        ProviderFactory.create_provider(name, api_key="k")

    assert "not implemented yet" in str(excinfo.value)


def test_an_invented_protocol_is_told_apart_from_a_not_implemented_one():
    with pytest.raises(ProviderNotFoundError) as excinfo:
        ProviderFactory.create_provider("telepathy", api_key="k")

    message = str(excinfo.value)
    assert "unknown protocol" in message
    assert "not implemented yet" not in message


def test_a_registered_non_protocol_provider_is_still_dispatchable():
    class DummyProvider:
        def __init__(self, config):
            self.config = config

    ProviderFactory.register_provider("dummy_factory_test", DummyProvider)
    try:
        provider = ProviderFactory.create_provider("dummy_factory_test", api_key="k")
        assert isinstance(provider, DummyProvider)
    finally:
        ProviderFactory._get_providers().pop("dummy_factory_test", None)


# ── the env-var rule is one rule ───────────────────────────────────────────

def test_the_env_var_follows_the_protocol(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "from-openai")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-anthropic")

    assert protocol_key_env_var("openai_compatible") == "OPENAI_API_KEY"
    assert protocol_key_env_var("openai") == "OPENAI_API_KEY"
    assert protocol_key_env_var("anthropic") == "ANTHROPIC_API_KEY"
    assert resolve_api_key("openai_compatible") == "from-openai"
    assert resolve_api_key("anthropic") == "from-anthropic"


def test_the_factory_reads_the_protocols_env_var(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-anthropic")

    provider = ProviderFactory.create_provider("anthropic")

    assert provider.config.api_key == "from-anthropic"


def test_no_key_anywhere_is_an_invalid_config(monkeypatch):
    with pytest.raises(InvalidConfigError):
        ProviderFactory.create_provider("anthropic")


def test_agent_has_api_key_delegates_to_the_shared_resolver(monkeypatch):
    """``Agent._has_api_key`` must not keep its own copy of the env-var logic."""
    from agent.core.agent import Agent

    class _Config:
        provider_type = "anthropic"
        api_key = ""

    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    assert Agent._has_api_key(_Config()) is True

    # Proven by substitution: the pre-flight check answers with the shared
    # resolver's verdict, so the two cannot drift apart.
    monkeypatch.setattr("llm_providers.key_resolution.has_api_key", lambda *a, **k: False)
    assert Agent._has_api_key(_Config()) is False


def test_the_profile_auth_env_var_override_is_the_only_variable_read(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "native")
    monkeypatch.setenv("ACME_PROXY_KEY", "override")

    provider = ProviderFactory.create_provider(
        "openai_compatible", auth={"mode": "bearer", "header_name": "Authorization",
                                   "env_var": "ACME_PROXY_KEY"},
    )

    assert provider.config.api_key == "override"
    assert has_api_key("openai_compatible", env_var="ACME_PROXY_KEY") is True


def test_an_env_var_override_is_honoured_even_when_it_is_empty(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "native")

    with pytest.raises(InvalidConfigError) as excinfo:
        ProviderFactory.create_provider(
            "openai_compatible",
            auth={"mode": "bearer", "header_name": "Authorization", "env_var": "ACME_PROXY_KEY"},
        )

    assert "ACME_PROXY_KEY" in str(excinfo.value)


# ── header override: additive, never a replacement ─────────────────────────

def test_a_header_override_adds_a_header_and_keeps_the_native_one():
    provider = ProviderFactory.create_provider(
        "openai_compatible", api_key="sk-test",
        auth={"mode": "bearer", "header_name": "X-Proxy-Key", "env_var": "OPENAI_API_KEY"},
    )

    headers = provider.config.extra_headers
    assert headers["X-Proxy-Key"] == "sk-test"
    # The protocol's own header is applied by the SDK and is never overridden.
    assert "Authorization" not in headers


def test_the_native_header_name_is_not_duplicated_as_an_extra_header():
    provider = ProviderFactory.create_provider(
        "openai_compatible", api_key="sk-test",
        auth={"mode": "bearer", "header_name": "Authorization", "env_var": ""},
    )

    assert provider.config.extra_headers == {}


def test_anthropic_forwards_the_profiles_endpoint_into_the_client():
    provider = ProviderFactory.create_provider(
        "anthropic", api_key="sk-ant", base_url="https://claude-proxy.example"
    )

    assert str(provider.client.base_url).rstrip("/") == "https://claude-proxy.example"


def test_anthropic_without_a_base_url_keeps_the_sdk_default():
    provider = ProviderFactory.create_provider("anthropic", api_key="sk-ant")

    assert "api.anthropic.com" in str(provider.client.base_url)


# ── auth.mode is protocol-native: a contradiction is refused ───────────────

def test_a_contradictory_auth_mode_is_refused_at_construction():
    with pytest.raises(ValidationError) as excinfo:
        ProviderProfile(**_provider(auth={"mode": "api_key_header",
                                          "header_name": "x-api-key"}))

    assert "auth.mode" in str(excinfo.value)


def test_a_contradictory_auth_mode_is_refused_by_the_save_path_and_writes_nothing(tmp_path):
    from web_ui.backend.provider_ops import ProviderOpError, save_provider

    store = tmp_path / "providers.json"
    with pytest.raises(ProviderOpError) as excinfo:
        save_provider(
            _provider(id="bad", auth={"mode": "api_key_header", "header_name": "x-api-key"}),
            store_path=store,
        )

    assert excinfo.value.status_code == 400
    assert not store.exists(), "a refused profile must not be written"


def test_a_matching_auth_mode_is_accepted():
    profile = ProviderProfile(**_provider(auth={"mode": "bearer", "header_name": "Authorization"}))

    assert profile.auth.mode == "bearer"
