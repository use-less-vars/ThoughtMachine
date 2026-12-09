"""``ProviderManager`` loading is fail-soft: a bad profile is quarantined.

The store is hand-editable JSON that the GUI owns, so one broken entry must
not cost the agent every other provider.  A profile that cannot be validated
(unknown field, missing required key, not a JSON object) -- and a store that is
not parseable JSON at all -- is dropped from the usable set and reported as
``{"id": ..., "reason": ...}``; loading continues and never raises.

The report is exposed additively through
``provider_ops.providers_payload()["invalid_profiles"]`` (empty list when the
store is clean).  ``GET /api/providers`` stays a bare array.
"""

import json
import logging

import pytest

import web_ui.backend.provider_ops as provider_ops
from agent.config.provider_profile import ProviderManager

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
        "api_key": "sk-quarantine-test-key",
        "default_model": "m1",
        "models": ["m1"],
        "timeout": 30,
    }
    data.update(overrides)
    return data


def _write(store, profiles, active=None):
    """Write a provider store verbatim (no validation: tests seed bad data)."""
    store.write_text(
        json.dumps({"profiles": profiles, "active_profile_id": active}),
        encoding="utf-8",
    )


def test_a_bad_profile_is_quarantined_and_the_good_one_still_loads(store, caplog):
    _write(store, [_provider(), _provider(id="bad", bogus_field="nope")], active="p1")

    with caplog.at_level(logging.WARNING, logger=_PROFILE_LOGGER):
        manager = ProviderManager(file_path=store)

    assert [p.id for p in manager.list_profiles()] == ["p1"]
    assert manager.get_profile("bad") is None
    invalid = manager.invalid_profiles()
    assert [entry["id"] for entry in invalid] == ["bad"]
    assert invalid[0]["reason"].strip(), "a quarantine must carry a reason"
    assert "bogus_field" in invalid[0]["reason"]
    # Quarantined at WARNING, with both the id and the reason in the message.
    assert "bad" in caplog.text
    assert "bogus_field" in caplog.text


def test_an_unparseable_store_is_quarantined_without_raising(store, caplog):
    store.write_text('{"profiles": [ {"id": "p1",}', encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger=_PROFILE_LOGGER):
        manager = ProviderManager(file_path=store)

    assert manager.list_profiles() == []
    assert manager.active_profile_id is None
    invalid = manager.invalid_profiles()
    assert len(invalid) == 1
    # No id is readable at all: the placeholder names the file and the reason
    # says the id is unknown.
    assert invalid[0]["id"] == "<providers.json>"
    assert invalid[0]["reason"].strip()
    assert "id unknown" in invalid[0]["reason"]
    assert "providers.json" in caplog.text or "<providers.json>" in caplog.text


def test_a_clean_store_quarantines_nothing(store):
    _write(store, [_provider(), _provider(id="p2", label="P2")], active="p2")

    manager = ProviderManager(file_path=store)

    assert [p.id for p in manager.list_profiles()] == ["p1", "p2"]
    assert manager.active_profile_id == "p2"
    assert manager.invalid_profiles() == []


def test_a_store_whose_only_profile_is_invalid_has_no_usable_profiles(store):
    _write(store, [_provider(bogus_field="nope")], active="p1")

    manager = ProviderManager(file_path=store)  # must not raise

    assert manager.list_profiles() == []
    assert manager.active_profile_id is None
    assert manager.get_active_profile() is None
    assert [entry["id"] for entry in manager.invalid_profiles()] == ["p1"]


def test_an_entry_without_an_id_is_reported_by_store_position(store):
    _write(store, [_provider(), {"label": "no id at all"}])

    manager = ProviderManager(file_path=store)

    invalid = manager.invalid_profiles()
    assert [entry["id"] for entry in invalid] == ["<profile #1>"]
    assert "id unknown" in invalid[0]["reason"]
    assert "#1" in invalid[0]["reason"]


# ── exposure through providers_payload ──────────────────────────────────────


def test_providers_payload_exposes_the_quarantined_profiles(store):
    _write(store, [_provider(), _provider(id="bad", bogus_field="nope")])

    payload = provider_ops.providers_payload(store)

    assert [p["id"] for p in payload["providers"]] == ["p1"]
    assert [entry["id"] for entry in payload["invalid_profiles"]] == ["bad"]
    assert payload["invalid_profiles"][0]["reason"].strip()
    # Still secret-free: the quarantined entry's key is not echoed either.
    assert "sk-quarantine-test-key" not in json.dumps(payload)


def test_providers_payload_reports_no_quarantine_for_a_clean_store(store):
    _write(store, [_provider()])

    assert provider_ops.providers_payload(store)["invalid_profiles"] == []
