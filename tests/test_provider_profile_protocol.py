"""Provider profiles name a PROTOCOL and an ENDPOINT; the two are separate.

A profile answers two questions that used to be fused into one
``provider_type`` string: *which wire API* it speaks (``protocol``) and *which
URL* it talks to (``base_url``, the endpoint axis -- it already existed, no
parallel field was added).  ``auth`` says how the key is presented.

Adding the vocabulary must not disturb existing stores, so this module pins
the compatibility contract:

* a legacy profile that only states ``provider_type`` still loads, still
  reports ``provider_type`` in ``public_dict()`` (the API shape is unchanged
  this round), and resolves to a BYTE-IDENTICAL config;
* a protocol no adapter implements yet (``google``, ``custom``) does not make
  loading raise -- it is quarantined with a "not implemented yet" reason while
  the rest of the store loads;
* when ``protocol`` and ``provider_type`` disagree, ``protocol`` wins and the
  disagreement is logged, never raised.
"""

import json
import logging

import pytest

import web_ui.backend.provider_ops as provider_ops
from agent.config.provider_profile import ProviderManager, ProviderProfile

_PROFILE_LOGGER = "agent.config.provider_profile"


@pytest.fixture
def store(tmp_path):
    return tmp_path / "providers.json"


def _provider(**overrides):
    data = {
        "id": "p1",
        "label": "P1",
        "provider_type": "openai_compatible",
        "base_url": "https://example.invalid/v1",
        "api_key": "sk-protocol-test-key",
        "default_model": "m1",
        "models": ["m1"],
        "timeout": 30,
    }
    data.update(overrides)
    return data


def _write(store, profiles, active=None):
    store.write_text(
        json.dumps({"profiles": profiles, "active_profile_id": active}),
        encoding="utf-8",
    )


# ── the schema split ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "provider_type, expected_protocol",
    [
        ("openai_compatible", "openai_compatible"),
        ("openai", "openai_compatible"),
        ("local", "openai_compatible"),
        ("deepseek", "openai_compatible"),
        ("anthropic", "anthropic"),
    ],
)
def test_a_legacy_profile_gains_a_protocol_without_losing_its_provider_type(
    provider_type, expected_protocol
):
    profile = ProviderProfile(**_provider(provider_type=provider_type))

    assert profile.protocol == expected_protocol
    # Kept VERBATIM (alias included): dispatch keys on this string today.
    assert profile.provider_type == provider_type


def test_the_auth_default_follows_the_protocol():
    openai_profile = ProviderProfile(**_provider(provider_type="openai"))
    anthropic_profile = ProviderProfile(**_provider(provider_type="anthropic"))

    assert openai_profile.auth.mode == "bearer"
    assert openai_profile.auth.header_name == "Authorization"
    assert openai_profile.auth.env_var == "OPENAI_API_KEY"

    assert anthropic_profile.auth.mode == "api_key_header"
    assert anthropic_profile.auth.header_name == "x-api-key"
    assert anthropic_profile.auth.env_var == "ANTHROPIC_API_KEY"


def test_a_profile_can_override_the_auth_of_its_protocol():
    profile = ProviderProfile(
        **_provider(auth={"mode": "bearer", "header_name": "X-Proxy-Key"})
    )

    assert profile.auth.header_name == "X-Proxy-Key"
    # Unstated fields still come from the protocol.
    assert profile.auth.env_var == "OPENAI_API_KEY"


def test_a_profile_with_no_provider_type_at_all_defaults_to_the_openai_protocol():
    profile = ProviderProfile(**{"id": "p1", "label": "P1"})

    assert profile.protocol == "openai_compatible"
    assert profile.provider_type == "openai_compatible"


def test_an_endpoint_is_not_derived_from_the_protocol():
    """``base_url`` is the endpoint axis and stays exactly what was stored."""
    profile = ProviderProfile(**_provider(provider_type="openai", base_url=""))

    assert profile.base_url == ""


# ── protocol wins over a disagreeing provider_type ──────────────────────────


def test_the_protocol_wins_and_the_disagreement_is_logged(caplog):
    with caplog.at_level(logging.WARNING, logger=_PROFILE_LOGGER):
        profile = ProviderProfile(
            **_provider(provider_type="openai_compatible", protocol="anthropic")
        )

    assert profile.protocol == "anthropic"
    assert profile.provider_type == "anthropic"
    assert "disagrees" in caplog.text
    assert "anthropic" in caplog.text
    assert "protocol wins" in caplog.text


def test_an_agreeing_protocol_and_provider_type_do_not_warn(caplog):
    with caplog.at_level(logging.WARNING, logger=_PROFILE_LOGGER):
        profile = ProviderProfile(
            **_provider(provider_type="openai", protocol="openai_compatible")
        )

    assert profile.protocol == "openai_compatible"
    # No disagreement: the alias spelling survives untouched.
    assert profile.provider_type == "openai"
    assert caplog.text == ""


# ── the public shape: protocol and auth travel, the key does not ────────


def test_public_dict_reports_provider_type_protocol_and_auth():
    public = ProviderProfile(**_provider()).public_dict()

    assert public["provider_type"] == "openai_compatible"
    assert "api_key" not in public
    # Protocol/auth are part of the public payload now, as safe vocabulary:
    # the protocol name and HOW the key is presented -- never the key itself.
    assert public["protocol"] == "openai_compatible"
    assert public["auth"] == {
        "mode": "bearer",
        "header_name": "Authorization",
        "env_var": "OPENAI_API_KEY",
    }
    assert "api_key" not in public["auth"]


# ── google / custom: quarantined, never raised ─────────────────────────────


@pytest.mark.parametrize("protocol_name", ["google", "custom"])
def test_a_not_implemented_protocol_is_quarantined_at_load(store, caplog, protocol_name):
    _write(
        store,
        [
            _provider(),
            _provider(id="future", label="Future", provider_type=protocol_name),
            _provider(id="via_protocol", label="Via protocol", protocol=protocol_name),
        ],
        active="p1",
    )

    with caplog.at_level(logging.WARNING, logger=_PROFILE_LOGGER):
        manager = ProviderManager(file_path=store)

    # The good profile still loads; both spellings of the future one are out.
    assert [p.id for p in manager.list_profiles()] == ["p1"]
    invalid = {entry["id"]: entry["reason"] for entry in manager.invalid_profiles()}
    assert sorted(invalid) == ["future", "via_protocol"]
    for reason in invalid.values():
        assert "not implemented yet" in reason
        assert f"'{protocol_name}'" in reason
        assert "Value error" in reason, "the reason is a pydantic validation message"


def test_an_invented_protocol_is_quarantined_as_unknown(store):
    _write(store, [_provider(id="typo", provider_type="openai_compattible")])

    manager = ProviderManager(file_path=store)

    assert manager.list_profiles() == []
    reason = manager.invalid_profiles()[0]["reason"]
    assert "unknown protocol" in reason
    assert "not implemented yet" not in reason


def test_a_quarantined_protocol_profile_is_not_saved_back_as_good(store):
    """A save must not resurrect a profile the load refused to use."""
    _write(store, [_provider(), _provider(id="future", provider_type="google")])
    manager = ProviderManager(file_path=store)

    assert manager.save() is True

    reloaded = ProviderManager(file_path=store)
    assert [p.id for p in reloaded.list_profiles()] == ["p1"]
    assert reloaded.invalid_profiles() == []


def test_the_api_refuses_a_not_implemented_protocol(store):
    with pytest.raises(provider_ops.ProviderOpError) as excinfo:
        provider_ops.save_provider(
            {"id": "g", "label": "G", "provider_type": "google"}, store_path=store
        )

    message = str(excinfo.value)
    assert "not implemented yet" in message
    assert not store.exists(), "a refused profile must not be written"


# ── persistence round trip ─────────────────────────────────────────────────


def test_the_derived_protocol_survives_a_save_and_reload(store):
    manager = ProviderManager(file_path=store)
    manager.add_profile(ProviderProfile(**_provider(provider_type="openai")))
    assert manager.save() is True

    stored = json.loads(store.read_text(encoding="utf-8"))["profiles"][0]
    assert stored["protocol"] == "openai_compatible"
    assert stored["provider_type"] == "openai", "the alias must round-trip"

    reloaded = ProviderManager(file_path=store).get_profile("p1")
    assert reloaded.protocol == "openai_compatible"
    assert reloaded.provider_type == "openai"
    assert reloaded.auth.header_name == "Authorization"


# ── regression: resolve_config output is byte-identical ─────────────────────
#
# The expectations below are hand-written from the pre-round implementation of
# ``ProviderManager.resolve_config`` (profile values overwrite non-empty
# config values; timeout/max_retries are copied into provider_config;
# model_override > explicit non-default model > profile.default_model) and NOT
# read out of the new code, so a drift in the protocol work shows up here.
#
# DELIBERATE, INTENDED CHANGE: the vendor round added ONE key to this output.
# ``resolve_config`` now always writes ``vendor`` (unconditionally, ``None``
# included), because the profile is the only thing that says which catalogue
# vendor its models belong to.  The value is INFERRED by the profile
# normaliser from ``provider_type``/``protocol`` via
# ``model_catalogue.get_vendor`` -- so ``openai``/``anthropic`` infer a real
# vendor while an unknown one (``openai_compatible``) infers ``None``.  The
# comparison below stays an exact ``==`` on purpose: the whole point of this
# regression test is that the resolved dict is pinned key-for-key, so no
# subset check is used and any future key addition must be acknowledged here.
_BASE_CONFIG = {
    "provider_id": "p1",
    "provider_type": "openai_compatible",
    "base_url": "https://stale.invalid/v1",
    "api_key": "sk-stale-key",
    "model": "deepseek-reasoner",
    "provider_config": {},
}


@pytest.mark.parametrize(
    "provider_type, base_url, api_key, expected",
    [
        (
            "openai_compatible",
            "https://example.invalid/v1",
            "sk-protocol-test-key",
            {
                "provider_id": "p1",
                "provider_type": "openai_compatible",
                "base_url": "https://example.invalid/v1",
                "api_key": "sk-protocol-test-key",
                "vendor": None,  # inferred: the catalogue has no such vendor
                "model": "m1",
                "provider_config": {"timeout": 30},
            },
        ),
        (
            # Legacy alias: provider_type is passed through unchanged, so the
            # factory still applies its own default endpoint for it.
            "openai",
            "",
            "sk-protocol-test-key",
            {
                "provider_id": "p1",
                "provider_type": "openai",
                "base_url": "https://stale.invalid/v1",
                "api_key": "sk-protocol-test-key",
                "vendor": "openai",  # inferred from the provider_type alias
                "model": "m1",
                "provider_config": {"timeout": 30},
            },
        ),
        (
            "anthropic",
            "",
            "",
            {
                "provider_id": "p1",
                "provider_type": "anthropic",
                "base_url": "https://stale.invalid/v1",
                "api_key": "sk-stale-key",
                "vendor": "anthropic",  # inferred from provider_type
                "model": "m1",
                "provider_config": {"timeout": 30},
            },
        ),
    ],
)
def test_a_legacy_profile_resolves_a_byte_identical_config(
    store, provider_type, base_url, api_key, expected
):
    manager = ProviderManager(file_path=store)
    manager.add_profile(
        ProviderProfile(
            **_provider(
                provider_type=provider_type,
                base_url=base_url,
                api_key=api_key,
                default_model="m1",
                timeout=30,
                max_retries=None,
            )
        )
    )

    resolved = manager.resolve_config(dict(_BASE_CONFIG))

    assert resolved == expected


def test_an_explicit_model_and_model_override_still_win(store):
    manager = ProviderManager(file_path=store)
    manager.add_profile(ProviderProfile(**_provider(default_model="m1")))
    explicit = dict(_BASE_CONFIG, model="gpt-4")
    override = dict(_BASE_CONFIG, model_override="m2", model="gpt-4")

    assert manager.resolve_config(explicit)["model"] == "gpt-4"
    assert manager.resolve_config(override)["model"] == "m2"
