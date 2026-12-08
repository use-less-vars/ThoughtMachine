"""Unit tests for ``web_ui.backend.provider_ops`` and active-profile persistence.

``provider_ops`` is the single write path shared by the REST routes and the
WebSocket commands: persist through ``ProviderManager.save()``, keep a stored
``api_key`` when the incoming one is blank, validate into ``ProviderProfile``,
and announce the new secret-free list to every open tab.  These tests drive it
directly (no app, no sockets) against a throwaway store, plus the
``ProviderManager`` active-profile semantics it builds on.
"""

import json

import pytest

import web_ui.backend.provider_ops as provider_ops
from agent.config.provider_profile import ProviderManager, ProviderProfile


@pytest.fixture
def store(tmp_path):
    return tmp_path / "providers.json"


class _Announced(list):
    """Recorded ``broadcast_providers_list`` calls.

    Each entry is the announced provider list (so ``announced[0][0]`` is one
    provider dict); the ``active_profile_id`` that rode beside each list is
    kept on ``active_profile_ids`` so both halves of the frame are assertable.
    """

    def __init__(self):
        super().__init__()
        self.active_profile_ids = []

    def clear(self):
        """Drop both halves of the recording together."""
        super().clear()
        self.active_profile_ids.clear()


@pytest.fixture
def announced(monkeypatch):
    """Record the payload of every ``broadcast_providers_list`` call."""
    calls = _Announced()

    def _record(providers, active_profile_id=None):
        calls.append(providers)
        calls.active_profile_ids.append(active_profile_id)

    monkeypatch.setattr(
        provider_ops.EventForwarder,
        "broadcast_providers_list",
        staticmethod(_record),
    )
    return calls


def _provider(**overrides):
    data = {
        "id": "p1",
        "label": "P1",
        "provider_type": "openai_compatible",
        "base_url": "https://example.invalid/v1",
        "api_key": "sk-unit-test-key",
        "default_model": "m1",
        "models": ["m1"],
        "timeout": 30,
    }
    data.update(overrides)
    return data


def _stored(store):
    return json.loads(store.read_text(encoding="utf-8"))


# ── save_provider ───────────────────────────────────────────────────────────


def test_save_creates_persists_and_announces(store, announced):
    result = provider_ops.save_provider(_provider(), store_path=store)

    assert result.created is True
    assert result.profile.id == "p1"
    assert [p["id"] for p in result.providers] == ["p1"]
    assert _stored(store)["profiles"][0]["api_key"] == "sk-unit-test-key"
    assert len(announced) == 1
    assert "api_key" not in announced[0][0]
    assert announced[0][0]["key_set"] is True


def test_save_blank_key_keeps_the_stored_one(store, announced):
    provider_ops.save_provider(_provider(), store_path=store)

    result = provider_ops.save_provider(
        _provider(api_key="", label="P1 renamed"), store_path=store
    )

    assert result.created is False
    assert result.profile.label == "P1 renamed"
    stored_key = _stored(store)["profiles"][0]["api_key"]
    assert stored_key == "sk-unit-test-key"
    assert len(announced) == 2


def test_save_partial_payload_keeps_the_stored_base_url_and_key(store, announced):
    provider_ops.save_provider(_provider(), store_path=store)

    # Partial payload: neither api_key nor base_url is sent, only a rename.
    result = provider_ops.save_provider(
        {"id": "p1", "label": "P1 renamed"}, store_path=store
    )

    stored = _stored(store)["profiles"][0]
    assert stored["base_url"] == "https://example.invalid/v1"
    assert stored["api_key"] == "sk-unit-test-key"
    assert stored["label"] == "P1 renamed"
    assert result.profile.base_url == "https://example.invalid/v1"


def test_save_explicitly_empty_base_url_is_kept_like_an_absent_one(store, announced):
    provider_ops.save_provider(_provider(), store_path=store)

    # Same rule as api_key: present-but-empty means "unchanged", so the
    # GUI's blank base_url field cannot blank the stored URL.
    provider_ops.save_provider(_provider(base_url="", label="renamed"), store_path=store)

    assert _stored(store)["profiles"][0]["base_url"] == "https://example.invalid/v1"


def test_save_a_non_empty_base_url_replaces_the_stored_one(store, announced):
    provider_ops.save_provider(_provider(), store_path=store)

    provider_ops.save_provider(
        _provider(base_url="https://other.invalid/v1"), store_path=store
    )

    assert _stored(store)["profiles"][0]["base_url"] == "https://other.invalid/v1"


def test_save_without_id_is_refused_and_writes_nothing(store, announced):
    with pytest.raises(provider_ops.ProviderOpError) as excinfo:
        provider_ops.save_provider({"label": "no id"}, store_path=store)

    assert excinfo.value.status_code == 400
    assert "must have an id" in excinfo.value.message
    assert not store.exists()
    assert announced == []


def test_save_unknown_field_is_refused_and_writes_nothing(store, announced):
    with pytest.raises(provider_ops.ProviderOpError) as excinfo:
        provider_ops.save_provider(_provider(bogus_field="nope"), store_path=store)

    assert excinfo.value.status_code == 400
    assert "Invalid provider" in excinfo.value.message
    assert not store.exists()
    assert announced == []


def test_save_returns_the_stored_profile_not_the_inbound_dict(store, announced):
    result = provider_ops.save_provider(_provider(), store_path=store)

    # The returned profile is re-read from disk and still carries the key
    # server-side, while its public view never does.
    assert result.profile.api_key == "sk-unit-test-key"
    assert "api_key" not in result.profile.public_dict()


# ── delete_provider ─────────────────────────────────────────────────────────


def test_delete_removes_and_announces(store, announced):
    provider_ops.save_provider(_provider(), store_path=store)
    announced.clear()

    payload = provider_ops.delete_provider("p1", store_path=store)

    assert payload == {
        "providers": [],
        "active_profile_id": None,
        "invalid_profiles": [],
    }
    assert _stored(store)["profiles"] == []
    assert announced == [[]]
    assert announced.active_profile_ids == [None]


# ── providers_payload / the active_profile_id envelope ──────────────────────


def test_providers_payload_of_an_empty_store(store):
    assert provider_ops.providers_payload(store) == {
        "providers": [],
        "active_profile_id": None,
        "invalid_profiles": [],
    }


def test_providers_payload_never_carries_the_key(store, announced):
    provider_ops.save_provider(_provider(), store_path=store)

    payload = provider_ops.providers_payload(store)

    assert "api_key" not in payload["providers"][0]
    assert payload["providers"][0]["key_set"] is True
    assert "sk-unit-test-key" not in json.dumps(payload)


def test_save_announces_the_auto_activated_id(store, announced):
    result = provider_ops.save_provider(_provider(), store_path=store)

    # save() promotes the first profile, so the announcement must carry it.
    assert result.active_profile_id == "p1"
    assert announced.active_profile_ids == ["p1"]


def test_save_announces_the_existing_selection(store, announced):
    provider_ops.save_provider(_provider(), store_path=store)
    provider_ops.save_provider(_provider(id="p2", label="P2"), store_path=store)
    provider_ops.activate_provider("p2", store_path=store)
    announced.clear()
    announced.active_profile_ids.clear()

    result = provider_ops.save_provider(
        _provider(id="p2", label="P2 renamed"), store_path=store
    )

    assert result.active_profile_id == "p2"
    assert announced.active_profile_ids == ["p2"]


def test_delete_of_the_active_profile_announces_the_promoted_id(store, announced):
    provider_ops.save_provider(_provider(), store_path=store)
    provider_ops.save_provider(_provider(id="p2", label="P2"), store_path=store)
    assert ProviderManager(file_path=store).active_profile_id == "p1"
    announced.clear()
    announced.active_profile_ids.clear()

    payload = provider_ops.delete_provider("p1", store_path=store)

    # Never a stale id: the store promotes p2 and the announcement says so.
    assert payload["active_profile_id"] == "p2"
    assert [p["id"] for p in payload["providers"]] == ["p2"]
    assert announced.active_profile_ids == ["p2"], (
        "a delete of the active profile must announce the promoted id"
    )


def test_delete_unknown_id_is_404(store):
    with pytest.raises(provider_ops.ProviderOpError) as excinfo:
        provider_ops.delete_provider("ghost", store_path=store)

    assert excinfo.value.status_code == 404
    assert "ghost" in excinfo.value.message


def test_delete_blank_id_is_400(store):
    with pytest.raises(provider_ops.ProviderOpError) as excinfo:
        provider_ops.delete_provider("   ", store_path=store)

    assert excinfo.value.status_code == 400
    assert "required" in excinfo.value.message


# ── activate_provider ───────────────────────────────────────────────────────


def test_activate_persists_the_choice(store, announced):
    provider_ops.save_provider(_provider(), store_path=store)
    provider_ops.save_provider(_provider(id="p2", label="P2"), store_path=store)
    announced.clear()

    profile = provider_ops.activate_provider("p2", store_path=store)

    assert profile is not None and profile.id == "p2"
    assert _stored(store)["active_profile_id"] == "p2"
    # Activation changes no provider data, so it announces nothing.
    assert announced == []


def test_activate_unknown_id_is_404(store):
    provider_ops.save_provider(_provider(), store_path=store)

    with pytest.raises(provider_ops.ProviderOpError) as excinfo:
        provider_ops.activate_provider("ghost", store_path=store)

    assert excinfo.value.status_code == 404
    assert _stored(store)["active_profile_id"] == "p1"


def test_activate_blank_id_is_400(store):
    with pytest.raises(provider_ops.ProviderOpError) as excinfo:
        provider_ops.activate_provider("", store_path=store)

    assert excinfo.value.status_code == 400


# ── ProviderManager active-profile semantics ────────────────────────────────


def test_set_active_profile_persists_and_survives_reload(store):
    manager = ProviderManager(file_path=store)
    manager.add_profile(ProviderProfile(id="p1", label="P1"))
    manager.add_profile(ProviderProfile(id="p2", label="P2"))

    active = manager.set_active_profile("p2")

    assert active is not None and active.id == "p2"
    assert _stored(store)["active_profile_id"] == "p2"
    assert ProviderManager(file_path=store).active_profile_id == "p2"


def test_set_active_profile_rejects_unknown_id(store):
    manager = ProviderManager(file_path=store)
    manager.add_profile(ProviderProfile(id="p1", label="P1"))
    manager.save()

    with pytest.raises(ValueError):
        manager.set_active_profile("ghost")

    assert _stored(store)["active_profile_id"] == "p1"


def test_save_auto_activates_the_first_profile(store):
    manager = ProviderManager(file_path=store)
    manager.add_profile(ProviderProfile(id="p1", label="P1"))
    manager.add_profile(ProviderProfile(id="p2", label="P2"))

    assert manager.save() is True

    assert manager.active_profile_id == "p1"
    assert _stored(store)["active_profile_id"] == "p1"


def test_save_keeps_an_explicit_selection(store):
    manager = ProviderManager(file_path=store)
    manager.add_profile(ProviderProfile(id="p1", label="P1"))
    manager.add_profile(ProviderProfile(id="p2", label="P2"))
    manager.set_active_profile("p2")

    manager.save()
    manager.add_profile(ProviderProfile(id="p3", label="P3"))
    manager.save()

    assert _stored(store)["active_profile_id"] == "p2"


def test_deleting_the_active_profile_promotes_the_next_on_save(store):
    manager = ProviderManager(file_path=store)
    manager.add_profile(ProviderProfile(id="p1", label="P1"))
    manager.add_profile(ProviderProfile(id="p2", label="P2"))
    manager.set_active_profile("p1")

    assert manager.delete_profile("p1") is True
    # In memory the selection is cleared; nothing is promoted silently.
    assert manager.active_profile_id is None

    assert manager.save() is True
    # ...but a non-empty store never persists without an active profile.
    assert _stored(store)["active_profile_id"] == "p2"


def test_empty_store_persists_with_no_active_profile(store):
    manager = ProviderManager(file_path=store)

    assert manager.save() is True

    assert manager.active_profile_id is None
    assert _stored(store) == {"profiles": [], "active_profile_id": None}
