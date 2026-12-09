"""Tests for GET /api/global/summary — global dashboard snapshot.

Hermetic: the route handler is exercised through a lightweight FastAPI app
that includes only ``global_routes.router`` (importing the router module is
side-effect-free).  All runtime singletons (WorkspaceRegistry /
SessionRegistry / worker manager / docker listing) are monkeypatched at the
module level — the handler looks them up at call time.  The per-workspace
``allow_host_resources`` lookup stays hermetic because the ``_patch_summary_deps``
fixture sets the ``THOUGHTMACHINE_VAULT_ROOT`` env override, which the shared
``tools.host_resource_policy.workspace_allows_host_resources`` gate resolves via
``thoughtmachine.vault.vault_root()`` at call time.  The module-level
``global_routes.vault_root`` patch is kept because it still redirects other
``global_routes`` paths that use ``vault_root``.
"""

import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

import web_ui.backend.global_routes as global_routes
from agent.config.provider_profile import ProviderProfile


@pytest.fixture
def app():
    application = FastAPI()
    application.include_router(global_routes.router)
    return application


@pytest.fixture
def client(app):
    with TestClient(app) as test_client:
        yield test_client


def _workspace(wid, label="", root_path="/tmp/ws", last_opened="", updated_at=""):
    return SimpleNamespace(
        id=wid,
        label=label or wid,
        root_path=root_path,
        last_opened=last_opened,
        updated_at=updated_at,
    )


def _session(sid, wid, is_open=True, name="s", mode="standard", created_at=""):
    return {
        "session_id": sid,
        "workspace_id": wid,
        "name": name,
        "mode": mode,
        "is_open": is_open,
        "created_at": created_at,
    }


class _FakeRegistry:
    def __init__(self, entries):
        self._entries = entries

    def list_workspaces(self):
        return self._entries


class _FakeSessions:
    def __init__(self, sessions):
        self._sessions = sessions

    def get_all(self):
        return self._sessions


class _FakeWorkerManager:
    def list_workers(self, session_id):
        return ["worker-1"]


class _FakeProviderManager:
    """Minimal stand-in for the profile store.

    ``active_profile_id`` is part of the contract the summary reads (the
    profile list entries carry no active flag, so the default travels beside
    them), so the fake must carry it too -- without it ``_build_summary``
    raises inside its ``try`` and silently degrades to an empty provider list.
    """

    def __init__(self, profiles=(), active_profile_id=None):
        self._profiles = list(profiles)
        self.active_profile_id = active_profile_id

    def list_profiles(self):
        return self._profiles


def _patch_summary_deps(
    monkeypatch,
    tmp_path,
    workspace_entries,
    sessions,
    worker_manager=None,
    containers=(),
    container_warning=None,
    registry_raises=False,
    provider_manager=None,
):
    """Point every summary input at fakes; returns the tmp vault path."""
    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    # Canonical seam: point the vault root (honoured by the SSOT config
    # reader ``tools.host_resource_policy.load_workspace_config``) at *vault*.
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(vault))

    if registry_raises:

        class _BrokenRegistry:
            @staticmethod
            def get_default():
                raise RuntimeError("registry down")

        workspace_factory = _BrokenRegistry
    else:
        workspace_factory = type(
            "_WR",
            (),
            {"get_default": staticmethod(lambda: _FakeRegistry(workspace_entries))},
        )
    monkeypatch.setattr(global_routes, "WorkspaceRegistry", workspace_factory)
    monkeypatch.setattr(
        global_routes,
        "SessionRegistry",
        type(
            "_SR",
            (),
            {"get_default": staticmethod(lambda: _FakeSessions(sessions))},
        ),
    )
    if worker_manager is None:
        monkeypatch.setattr(global_routes, "_get_worker_manager", None)
    else:
        monkeypatch.setattr(
            global_routes, "_get_worker_manager", lambda: worker_manager
        )
    monkeypatch.setattr(global_routes, "vault_root", lambda: vault)
    monkeypatch.setattr(
        global_routes,
        "_collect_containers",
        lambda entries: (list(containers), container_warning),
    )
    monkeypatch.setattr(
        global_routes,
        "_containers_listed_for_workspace",
        lambda entry: 0,
    )
    if provider_manager is not None:
        monkeypatch.setattr(
            global_routes, "ProviderManager", lambda: provider_manager
        )
    return vault


def test_global_summary_working_and_idle_statuses(
    client, monkeypatch, tmp_path
):
    """Open sessions flip status to 'working'; allow_host_resources reads config.json."""
    vault = _patch_summary_deps(
        monkeypatch,
        tmp_path,
        workspace_entries=[
            _workspace("ws-a", root_path="/tmp/ws-a", last_opened="2026-01-01T10:00:00Z", updated_at="2026-01-01T09:00:00Z"),
            _workspace("ws-b", root_path="/tmp/ws-b", updated_at="2026-01-01T09:00:00Z"),
        ],
        sessions={
            "s1": _session("s1", "ws-a", created_at="2026-01-01T10:00:00Z"),
            "s2": _session("s2", "ws-a", is_open=False),
            "s3": _session("s3", "ws-b", is_open=False, created_at="2026-01-01T11:00:00Z"),
        },
        worker_manager=_FakeWorkerManager(),
        containers=[{"id": "c1", "name": "tm-res-x", "type": "resource"}],
        # Pinned (not read from the ambient store): the summary serves the
        # active profile id as a sibling of the provider list, and this test
        # asserts it is None when nothing is active.
        provider_manager=_FakeProviderManager([]),
    )
    # ws-a allows host resources; ws-b has no config.json -> default False.
    ws_a_cfg = vault / "workspaces" / "ws-a"
    ws_a_cfg.mkdir(parents=True)
    (ws_a_cfg / "config.json").write_text(
        json.dumps({"allow_host_resources": True}), encoding="utf-8"
    )

    resp = client.get("/api/global/summary")

    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == {
        "workspaces", "active_sessions", "containers_in_use",
        "containers_listed", "providers", "active_profile_id",
    }
    assert "warning" not in body
    # No provider is active in this pinned store: the key is present and null,
    # never absent (a client reads the key unconditionally).
    assert body["active_profile_id"] is None

    by_id = {w["id"]: w for w in body["workspaces"]}
    assert len(by_id) == 2
    assert by_id["ws-a"]["status"] == "working"
    assert by_id["ws-a"]["active_sessions_count"] == 1
    # s1 (open) + s2 (closed) are registered to ws-a: the total is not open-only.
    assert by_id["ws-a"]["total_sessions_count"] == 2
    assert by_id["ws-a"]["total_workers"] == 1
    assert by_id["ws-a"]["last_active"] == "2026-01-01T10:00:00Z"
    assert by_id["ws-a"]["allow_host_resources"] is True
    assert by_id["ws-b"]["status"] == "idle"
    assert by_id["ws-b"]["active_sessions_count"] == 0
    assert by_id["ws-b"]["total_sessions_count"] == 1
    assert by_id["ws-b"]["allow_host_resources"] is False

    assert [s["session_id"] for s in body["active_sessions"]] == ["s1"]
    assert body["active_sessions"][0]["workspace_id"] == "ws-a"
    assert body["active_sessions"][0]["worker_count"] == 1
    assert len(body["containers_in_use"]) == 1


def test_global_summary_degrades_with_warning(client, monkeypatch, tmp_path):
    """Unavailable components degrade to [] plus a top-level warning."""
    _patch_summary_deps(
        monkeypatch,
        tmp_path,
        workspace_entries=[],
        sessions={},
        worker_manager=None,
        containers=(),
        container_warning="containers unavailable (docker SDK missing or daemon unreachable)",
        registry_raises=True,
    )

    resp = client.get("/api/global/summary")

    assert resp.status_code == 200
    body = resp.json()
    assert body["workspaces"] == []
    assert body["active_sessions"] == []
    assert body["containers_in_use"] == []
    assert body["containers_listed"] == 0
    assert "warning" in body
    assert "workspaces unavailable" in body["warning"]
    assert "workers unavailable" in body["warning"]
    assert "containers unavailable" in body["warning"]


def test_global_summary_build_summary_never_raises(monkeypatch, tmp_path):
    """Direct _build_summary() call with fakes returns the full shape."""
    _patch_summary_deps(
        monkeypatch,
        tmp_path,
        workspace_entries=[_workspace("ws-a", root_path="/tmp/ws-a")],
        sessions={},
        worker_manager=_FakeWorkerManager(),
        provider_manager=_FakeProviderManager([]),
    )

    body = global_routes._build_summary()

    assert set(body.keys()) == {
        "workspaces", "active_sessions", "containers_in_use",
        "containers_listed", "providers", "active_profile_id",
    }
    assert body["active_profile_id"] is None
    assert body["workspaces"][0]["status"] == "idle"
    assert body["workspaces"][0]["active_sessions_count"] == 0
    assert body["workspaces"][0]["total_sessions_count"] == 0
    assert body["active_sessions"] == []
    assert body["containers_in_use"] == []
    assert body["containers_listed"] == 0


def test_build_summary_includes_providers(monkeypatch, tmp_path):
    """_build_summary() exposes provider profiles projected to the WS shape."""
    _patch_summary_deps(
        monkeypatch,
        tmp_path,
        workspace_entries=[],
        sessions={},
        worker_manager=_FakeWorkerManager(),
    )
    profiles = [
        ProviderProfile(
            id="p1",
            label="Local",
            provider_type="openai_compatible",
            base_url="http://localhost:1234/v1",
            api_key="sk-test",
            default_model="m1",
            models=["m1", "m2"],
            timeout=42,
        ),
        ProviderProfile(
            id="p2",
            label="Cloud",
            provider_type="anthropic",
            base_url="https://api.example/v1",
            api_key="",
            default_model="claude",
            models=[],
            timeout=120,
        ),
    ]
    # Patch the module-level import site so the projection is deterministic.
    monkeypatch.setattr(
        global_routes,
        "ProviderManager",
        lambda: _FakeProviderManager(profiles),
        raising=False,
    )

    body = global_routes._build_summary()

    providers = body["providers"]
    assert isinstance(providers, list)
    # The raw api_key is write-only: the projection carries key_set/key_hint.
    assert providers == [
        {
            "id": "p1",
            "label": "Local",
            "provider_type": "openai_compatible",
            "protocol": "openai_compatible",
            # ``openai_compatible`` is a protocol, not a catalogue vendor.
            "vendor": None,
            "auth": {
                "mode": "bearer",
                "header_name": "Authorization",
                "env_var": "OPENAI_API_KEY",
            },
            "base_url": "http://localhost:1234/v1",
            "default_model": "m1",
            "models": ["m1", "m2"],
            "timeout": 42,
            "key_set": True,
            "key_hint": "...",
        },
        {
            "id": "p2",
            "label": "Cloud",
            "provider_type": "anthropic",
            "protocol": "anthropic",
            "vendor": "anthropic",
            "auth": {
                "mode": "api_key_header",
                "header_name": "x-api-key",
                "env_var": "ANTHROPIC_API_KEY",
            },
            "base_url": "https://api.example/v1",
            "default_model": "claude",
            "models": [],
            "timeout": 120,
            "key_set": False,
            "key_hint": "",
        },
    ]
    for entry in providers:
        assert "api_key" not in entry
    # No profile is marked active in this store, so the sibling id is null.
    assert body["active_profile_id"] is None


def test_build_summary_reports_the_active_profile_id(monkeypatch, tmp_path):
    """The active profile id travels BESIDE the provider list, not inside it."""
    _patch_summary_deps(
        monkeypatch,
        tmp_path,
        workspace_entries=[],
        sessions={},
        worker_manager=_FakeWorkerManager(),
        provider_manager=_FakeProviderManager(
            [
                ProviderProfile(
                    id="p1",
                    label="Local",
                    provider_type="openai_compatible",
                    base_url="http://localhost:1234/v1",
                    api_key="sk-test",
                    default_model="m1",
                    models=["m1"],
                    timeout=42,
                ),
                ProviderProfile(
                    id="p2",
                    label="Cloud",
                    provider_type="anthropic",
                    base_url="https://api.example/v1",
                    api_key="",
                    default_model="claude",
                    models=[],
                    timeout=120,
                ),
            ],
            active_profile_id="p2",
        ),
    )

    body = global_routes._build_summary()

    assert body["active_profile_id"] == "p2"
    # Both profiles are listed; neither entry is flagged active itself.
    assert [p["id"] for p in body["providers"]] == ["p1", "p2"]
    for entry in body["providers"]:
        assert "active" not in entry
        assert "active_profile_id" not in entry

