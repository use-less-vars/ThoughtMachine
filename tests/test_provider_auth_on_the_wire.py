"""End-to-end: a provider profile's auth actually reaches the wire.

The protocol round taught ``ProviderFactory.create_provider`` to *read*
``auth`` (which header carries the key, which env var it comes from).  This
file is the other half of that pair: the profile's auth must TRAVEL --
profile -> ``ProviderManager.resolve_config`` -> ``AgentConfig`` -> ``LLMClient``
-> the provider instance -- or the factory's capability is dead code.

Every assertion below is made on the provider the client actually BUILT, not
on an intermediate dict alone, so a break anywhere along that chain shows up.
"""
import pytest

from agent.config.models import AgentConfig
from agent.config.provider_profile import ProviderManager, ProviderProfile
from llm_providers.exceptions import InvalidConfigError
from llm_providers.factory import ProviderFactory

_ENV = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "ACME_PROXY_KEY")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    """No ambient key may decide an assertion here."""
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)


def _profile(**overrides):
    data = {
        "id": "p1",
        "label": "Profile",
        "provider_type": "openai_compatible",
        "base_url": "https://proxy.acme.invalid/v1",
        "api_key": "",
        "default_model": "m1",
        "timeout": 30,
        "max_retries": None,
    }
    data.update(overrides)
    return data


_BASE_CONFIG = {
    "provider_id": "p1",
    "provider_type": "openai_compatible",
    "base_url": "",
    "api_key": "",
    "model": "deepseek-reasoner",
    "provider_config": {},
}


def _resolved_and_config(tmp_path, **profile_overrides):
    """Resolve a profile into an ``AgentConfig`` exactly as production does."""
    manager = ProviderManager(file_path=tmp_path / "providers.json")
    manager.add_profile(ProviderProfile(**_profile(**profile_overrides)))
    resolved = manager.resolve_config(dict(_BASE_CONFIG))
    return resolved, AgentConfig(**resolved)


def _client(config):
    from agent.core.llm_client import LLMClient

    return LLMClient(config)


# ── the pinned env var is the key the client uses ────────────────────────────


def test_a_pinned_env_var_is_the_only_key_the_client_uses(tmp_path, monkeypatch):
    monkeypatch.setenv("ACME_PROXY_KEY", "sk-from-acme")
    # A decoy: the protocol's own variable is set too, so a key that came from
    # anywhere but the profile's pin is caught.
    monkeypatch.setenv("OPENAI_API_KEY", "sk-native")

    resolved, config = _resolved_and_config(
        tmp_path,
        auth={"mode": "bearer", "header_name": "Authorization", "env_var": "ACME_PROXY_KEY"},
    )

    assert resolved["auth"]["env_var"] == "ACME_PROXY_KEY"
    assert config.auth["env_var"] == "ACME_PROXY_KEY"
    assert _client(config).provider.config.api_key == "sk-from-acme"


def test_the_profile_base_url_reaches_the_client(tmp_path):
    _resolved, config = _resolved_and_config(tmp_path, api_key="sk-direct")

    assert _client(config).provider.config.base_url == "https://proxy.acme.invalid/v1"


def test_a_declared_header_override_reaches_the_provider_config(tmp_path, monkeypatch):
    monkeypatch.setenv("ACME_PROXY_KEY", "sk-from-acme")

    _resolved, config = _resolved_and_config(
        tmp_path,
        auth={"mode": "bearer", "header_name": "X-Acme-Key", "env_var": "ACME_PROXY_KEY"},
    )

    provider_config = _client(config).provider.config
    # The key travels under the header the profile named, not the native one.
    assert provider_config.extra_headers == {"X-Acme-Key": "sk-from-acme"}


# ── nothing changes for a profile that declares no auth override ─────────────


def test_a_profile_without_an_auth_override_resolves_as_before(tmp_path, monkeypatch):
    """The protocol default must not be copied into every resolved config."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-native")

    resolved, config = _resolved_and_config(tmp_path)

    assert "auth" not in resolved
    assert config.auth == {}
    provider_config = _client(config).provider.config
    assert provider_config.api_key == "sk-native"
    assert provider_config.extra_headers == {}


def test_a_stale_auth_from_a_previous_profile_is_cleared(tmp_path):
    manager = ProviderManager(file_path=tmp_path / "providers.json")
    manager.add_profile(ProviderProfile(**_profile()))

    resolved = manager.resolve_config(
        dict(_BASE_CONFIG, auth={"mode": "bearer", "header_name": "X-Acme-Key",
                                 "env_var": "ACME_PROXY_KEY"})
    )

    assert "auth" not in resolved


# ── the pre-flight check and the factory agree ───────────────────────────────


def test_preflight_and_factory_agree_on_the_pinned_env_var(tmp_path, monkeypatch):
    from agent.core.agent import Agent

    monkeypatch.setenv("ACME_PROXY_KEY", "sk-from-acme")
    _resolved, config = _resolved_and_config(
        tmp_path,
        auth={"mode": "bearer", "header_name": "Authorization", "env_var": "ACME_PROXY_KEY"},
    )

    assert Agent._has_api_key(config) is True
    assert _client(config).provider.config.api_key == "sk-from-acme"


def test_preflight_and_factory_agree_when_only_the_native_var_is_set(tmp_path, monkeypatch):
    from agent.core.agent import Agent

    # The profile pins ACME_PROXY_KEY; the native variable must NOT satisfy it.
    monkeypatch.setenv("OPENAI_API_KEY", "sk-native")
    _resolved, config = _resolved_and_config(
        tmp_path,
        auth={"mode": "bearer", "header_name": "Authorization", "env_var": "ACME_PROXY_KEY"},
    )

    assert Agent._has_api_key(config) is False
    with pytest.raises(InvalidConfigError):
        ProviderFactory.create_provider(
            provider_type=config.provider_type,
            api_key=config.api_key,
            auth=config.auth,
            base_url=config.base_url,
            model=config.model,
        )
