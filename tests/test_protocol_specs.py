"""``llm_providers.protocol_specs`` is the one table of protocol vocabulary.

The profile schema, the GUI payload and (in a later round) the dispatch
factory all resolve protocol names through this module, so its table is
asserted directly here: every legacy ``provider_type`` string the store can
hold must resolve to an implemented protocol, a protocol that no adapter
implements yet must fail with a "not implemented" reason (NOT "unknown"), and
an invented name must fail as unknown -- the two are different answers and the
quarantine reason a user sees names which one it was.
"""

import dataclasses

import pytest

from llm_providers.protocol_specs import (
    ALIASES,
    NOT_IMPLEMENTED,
    PROTOCOLS,
    AuthSpec,
    ProtocolSpec,
    UnknownProtocolError,
    derive_provider_type,
    resolve_protocol,
)

#: provider_type spellings an existing providers.json may already contain.
LEGACY_PROVIDER_TYPES = [
    "openai_compatible",
    "openai",
    "anthropic",
    "local",
    # The vendor name the app itself defaults to; stores and fixtures hold it.
    "deepseek",
]


@pytest.mark.parametrize("name", LEGACY_PROVIDER_TYPES)
def test_every_legacy_provider_type_resolves_to_an_implemented_protocol(name):
    protocol, _endpoint = resolve_protocol(name)

    assert protocol in PROTOCOLS, f"{name!r} resolved to {protocol!r}, not a protocol"
    assert derive_provider_type(name) == protocol


@pytest.mark.parametrize("name", LEGACY_PROVIDER_TYPES)
def test_resolution_is_case_and_whitespace_tolerant(name):
    expected = resolve_protocol(name)

    assert resolve_protocol(f"  {name.upper()}  ") == expected


def test_the_alias_table_and_the_protocol_table_cannot_disagree():
    """Every alias must point at a real protocol, and the tables must agree."""
    for alias, (protocol, _endpoint) in ALIASES.items():
        assert alias not in PROTOCOLS, (
            f"{alias!r} is both an alias and a protocol; one spelling per protocol"
        )
        assert protocol in PROTOCOLS, f"alias {alias!r} points at unknown {protocol!r}"
        assert resolve_protocol(alias)[0] == protocol == derive_provider_type(alias)

    for protocol in PROTOCOLS:
        # A canonical protocol resolves to itself and carries its own default.
        assert resolve_protocol(protocol) == (
            protocol,
            PROTOCOLS[protocol].default_endpoint,
        )
        assert derive_provider_type(protocol) == protocol


def test_aliases_carry_the_endpoint_they_stood_for():
    assert resolve_protocol("openai") == ("openai_compatible", "https://api.openai.com/v1")
    assert resolve_protocol("local") == ("openai_compatible", None)
    assert resolve_protocol("deepseek") == ("openai_compatible", "https://api.deepseek.com")


@pytest.mark.parametrize("name", sorted(NOT_IMPLEMENTED))
def test_a_not_implemented_protocol_is_recognised_but_refused(name):
    assert name not in PROTOCOLS
    assert name not in ALIASES

    with pytest.raises(UnknownProtocolError) as excinfo:
        resolve_protocol(name)

    message = str(excinfo.value)
    assert isinstance(excinfo.value, ValueError), "callers catch it as a ValueError"
    assert "not implemented yet" in message
    assert f"'{name}'" in message
    # The implemented protocols are named, so the message is actionable.
    assert "openai_compatible" in message


@pytest.mark.parametrize("name", ["gemini", "open-ai", "no_such_protocol"])
def test_an_invented_protocol_is_reported_as_unknown(name):
    with pytest.raises(UnknownProtocolError) as excinfo:
        resolve_protocol(name)

    message = str(excinfo.value)
    assert "unknown protocol" in message
    assert "not implemented yet" not in message, (
        "an invented name must not be reported as a known-but-missing protocol"
    )


def test_the_two_failure_messages_are_distinct():
    with pytest.raises(UnknownProtocolError) as not_implemented:
        resolve_protocol("google")
    with pytest.raises(UnknownProtocolError) as unknown:
        resolve_protocol("google_but_misspelled")

    assert str(not_implemented.value) != str(unknown.value)


def test_the_specs_are_immutable():
    bearer = PROTOCOLS["openai_compatible"].default_auth

    for target, field, value in [
        (bearer, "mode", "bearer_replaced"),
        (PROTOCOLS["openai_compatible"], "supports_base_url", False),
    ]:
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(target, field, value)


def test_the_auth_spec_agrees_with_its_protocols_key_env_var():
    for protocol, spec in PROTOCOLS.items():
        assert isinstance(spec.default_auth, AuthSpec), protocol
        assert isinstance(spec, ProtocolSpec), protocol
        assert spec.default_auth.env_var == spec.key_env_var, (
            f"{protocol}: auth and protocol name different env vars"
        )
        assert spec.default_auth.header_name
        assert spec.sdk_class_name


def test_the_two_implemented_protocols_differ_where_the_adapters_differ():
    openai = PROTOCOLS["openai_compatible"]
    anthropic = PROTOCOLS["anthropic"]

    assert openai.default_auth.header_name == "Authorization"
    assert openai.default_auth.mode == "bearer"
    assert openai.supports_base_url is True

    assert anthropic.default_auth.header_name == "x-api-key"
    # AnthropicProvider builds anthropic.Anthropic(api_key=...) with no
    # base_url kwarg, so a profile endpoint is not forwarded today.
    assert anthropic.supports_base_url is False
    assert anthropic.key_env_var == "ANTHROPIC_API_KEY"


def test_the_named_adapters_exist():
    """``sdk_class_name`` is a promise about this package, not a label."""
    openai_compatible = pytest.importorskip("llm_providers.openai_compatible")
    anthropic = pytest.importorskip("llm_providers.anthropic_provider")

    modules = {
        "openai_compatible": openai_compatible,
        "anthropic": anthropic,
    }
    for protocol, spec in PROTOCOLS.items():
        module = modules[protocol]
        assert hasattr(module, spec.sdk_class_name), (
            f"{protocol}: {spec.sdk_class_name} is not in {module.__name__}"
        )
