"""REST provider routes: write path, activation, and the cross-tab announcement.

Hermetic: ``provider_routes.PROVIDERS_STORE`` points at a throwaway file and
``provider_profile.THOUGHTMACHINE_DIR`` at a throwaway directory (the
``web_ui/backend/tests`` conftest also redirects ``HOME``), so no write ever
reaches a real vault.

Covered here (not in ``tests/test_providers_crud.py``): every successful REST
write announces the new provider list to *every* open tab through
``EventForwarder.broadcast_providers_list`` -- the same hub the permission and
logging-config broadcasts use -- and ``POST /api/providers/{id}/activate``
persists the active selection.
"""

import json

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

import agent.config.provider_profile as provider_profile
import web_ui.backend.event_forwarder as event_forwarder
import web_ui.backend.provider_routes as provider_routes


@pytest.fixture
def store(tmp_path, monkeypatch):
    """Point the REST routes at a throwaway provider store."""
    monkeypatch.setattr(provider_profile, "THOUGHTMACHINE_DIR", tmp_path)
    store_file = tmp_path / "providers.json"
    monkeypatch.setattr(provider_routes, "PROVIDERS_STORE", store_file)
    return store_file


@pytest.fixture
def client(store):
    application = FastAPI()
    application.include_router(provider_routes.router)
    with TestClient(application) as test_client:
        yield test_client


class _Announced(list):
    """Recorded ``broadcast_providers_list`` calls.

    Each entry is the announced provider list; the ``active_profile_id`` that
    rode beside each list is kept on ``active_profile_ids``.
    """

    def __init__(self):
        super().__init__()
        self.active_profile_ids = []


@pytest.fixture
def announced(monkeypatch):
    """Record the payload of every ``broadcast_providers_list`` call."""
    calls = _Announced()

    def _record(providers, active_profile_id=None):
        calls.append(providers)
        calls.active_profile_ids.append(active_profile_id)

    monkeypatch.setattr(
        event_forwarder.EventForwarder,
        "broadcast_providers_list",
        staticmethod(_record),
    )
    return calls


class _FakeTab:
    """A bridge-shaped object: the registry only needs ``_forwarder``."""

    def __init__(self, frames):
        self.frames = frames
        self._session_id = "tab"
        self._forwarder = event_forwarder.EventForwarder(owner=self)
        self._forwarder.register_websocket(id(self), frames.append)


class _DeadTab:
    """A tab whose socket is already gone: touching it raises."""

    _session_id = "dead"

    @property
    def _forwarder(self):
        raise RuntimeError("socket is gone")


@pytest.fixture
def tabs(monkeypatch):
    """Two live tabs plus one dead tab registered in the cross-tab registry."""
    first, second = [], []
    live = [_FakeTab(first), _FakeTab(second)]
    monkeypatch.setattr(
        event_forwarder, "_active_tab_bridges", set(live + [_DeadTab()])
    )
    return first, second


def _provider(**overrides):
    data = {
        "id": "openai",
        "label": "OpenAI",
        "provider_type": "openai_compatible",
        "base_url": "https://api.openai.com/v1",
        "api_key": "sk-test-key",
        "default_model": "gpt-4o",
        "models": ["gpt-4o"],
        "timeout": 120,
    }
    data.update(overrides)
    return data


def _post(client, provider):
    return client.post("/api/providers", json={"provider": provider})


# ── the announcement ────────────────────────────────────────────────────────


def test_post_announces_the_new_list_to_every_tab(client, tabs):
    first, second = tabs

    resp = _post(client, _provider())

    assert resp.status_code == 200
    for frames in (first, second):
        assert [e["type"] for e in frames] == ["providers_list"], frames
        assert [p["id"] for p in frames[0]["providers"]] == ["openai"]
        assert "api_key" not in frames[0]["providers"][0]
        # The first save auto-activates, so the default marker ships too.
        assert frames[0]["active_profile_id"] == "openai"


def test_delete_announces_the_emptied_list_to_every_tab(client, tabs):
    first, second = tabs
    assert _post(client, _provider()).status_code == 200
    first.clear()
    second.clear()

    resp = client.delete("/api/providers/openai")

    assert resp.status_code == 200
    for frames in (first, second):
        assert [e["type"] for e in frames] == ["providers_list"], frames
        assert frames[0]["providers"] == []
        assert frames[0]["active_profile_id"] is None


def test_dead_tab_does_not_fail_the_write(client, tabs, store):
    first, second = tabs  # a third, dead tab is registered too

    resp = _post(client, _provider())

    assert resp.status_code == 200
    stored = json.loads(store.read_text(encoding="utf-8"))
    assert [p["id"] for p in stored["profiles"]] == ["openai"]
    assert first and second  # both live tabs were still notified


def test_post_announces_exactly_once_per_write(client, announced):
    _post(client, _provider())

    assert len(announced) == 1
    assert [p["id"] for p in announced[0]] == ["openai"]
    assert announced.active_profile_ids == ["openai"]


def test_delete_of_the_active_profile_announces_the_promoted_id(client, tabs, store):
    first, second = tabs
    assert _post(client, _provider()).status_code == 200
    assert _post(client, _provider(id="second", label="Second")).status_code == 200
    first.clear()
    second.clear()

    resp = client.delete("/api/providers/openai")

    assert resp.status_code == 200
    assert json.loads(store.read_text(encoding="utf-8"))["active_profile_id"] == "second"
    for frames in (first, second):
        assert [p["id"] for p in frames[0]["providers"]] == ["second"]
        # Never a stale default marker: the promoted id rides with the list.
        assert frames[0]["active_profile_id"] == "second"


def test_failed_post_announces_nothing(client, announced):
    resp = _post(client, {"label": "no id"})

    assert resp.status_code == 400
    assert announced == []


def test_unknown_delete_404_announces_nothing(client, announced):
    resp = client.delete("/api/providers/nope")

    assert resp.status_code == 404
    assert announced == []


# ── the update path ─────────────────────────────────────────────────────────


def test_update_keeps_stored_key_and_reannounces(client, store, announced):
    assert _post(client, _provider()).status_code == 200

    resp = _post(client, _provider(api_key="", label="OpenAI (prod)"))

    assert resp.status_code == 200
    assert resp.json()["updated"] is True
    assert resp.json()["provider"]["key_set"] is True
    stored = json.loads(store.read_text(encoding="utf-8"))
    assert stored["profiles"][0]["api_key"] == "sk-test-key"
    assert [p["label"] for p in announced[-1]] == ["OpenAI (prod)"]


# ── activation ──────────────────────────────────────────────────────────────


def test_first_saved_provider_becomes_active(client, store):
    assert _post(client, _provider()).status_code == 200

    stored = json.loads(store.read_text(encoding="utf-8"))
    assert stored["active_profile_id"] == "openai"


def test_activate_switches_and_persists(client, store):
    assert _post(client, _provider()).status_code == 200
    assert _post(client, _provider(id="second", label="Second")).status_code == 200

    resp = client.post("/api/providers/second/activate")

    assert resp.status_code == 200
    body = resp.json()
    assert body["activated"] is True
    assert body["provider"]["id"] == "second"
    assert "api_key" not in body["provider"]
    # The echo names the new default so a tab needs no extra round-trip.
    assert body["active_profile_id"] == "second"
    stored = json.loads(store.read_text(encoding="utf-8"))
    assert stored["active_profile_id"] == "second"


def test_activate_unknown_id_404(client):
    _post(client, _provider())

    resp = client.post("/api/providers/does-not-exist/activate")

    assert resp.status_code == 404
    assert "does-not-exist" in resp.json()["error"]


def test_get_stays_a_bare_array_when_a_stored_profile_is_quarantined(client, store):
    # A profile the load cannot use is dropped (fail-soft) but does NOT change
    # the shape of GET /api/providers: still a bare array, no envelope.
    store.write_text(
        json.dumps(
            {
                "profiles": [_provider(), _provider(id="bad", bogus_field="nope")],
                "active_profile_id": "openai",
            }
        ),
        encoding="utf-8",
    )

    resp = client.get("/api/providers")

    assert resp.status_code == 200
    body = resp.json()
    assert isinstance(body, list)
    assert [p["id"] for p in body] == ["openai"]
    assert "invalid_profiles" not in json.dumps(body)


def test_activate_leaves_the_provider_set_unchanged(client, store):
    _post(client, _provider())

    client.post("/api/providers/openai/activate")

    stored = json.loads(store.read_text(encoding="utf-8"))
    assert [p["id"] for p in stored["profiles"]] == ["openai"]
