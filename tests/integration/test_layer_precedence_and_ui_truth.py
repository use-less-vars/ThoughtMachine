"""Layer precedence and UI truth.

Five tests verify the configuration layer precedence implemented by
``resolve_full_config`` (factory defaults -> global user defaults ->
agent_config.json -> provider profile -> workspace defaults -> session
config -> worker overrides) by driving the resolver directly against the
fake HOME.

Five tests verify the truthfulness of the UI-facing surfaces: the WS
``config_changed`` event carries the permission grant with the workspace
ceiling applied (read-only); a restart + ``load_session`` re-applies the
workspace permission ceiling; the REST
``GET /api/workspace/{ws_id}/effective_permissions`` endpoint serves
read-only defaults without a session id and the ceiling-applied grant
with one; the workspace summary reflects the UI permission state; and
the frontend<->backend config translation round-trips tool toggles.

Two genuine findings locked into assertions below:

* The WS ``config_changed`` event's ``permissions`` and
  ``effective_config`` DO apply the workspace permission ceiling - the raw
  write grant stays in the session store - and the REST
  ``effective_permissions`` endpoint NOW also applies the ceiling: it
  serves read-only defaults without a session id and the ceiling-applied
  grant with one.
* An explicit ``model`` in agent_config.json wins over a provider
  profile's ``default_model``.

Expected log noise (not failures): docker.verify_integrity connection
errors, "apply_config: mode change to custom rejected" (mode is immutable
after session start), Pydantic V1 deprecations, ObservableList auto-wrap
warnings, "Could not backfill workspace_path from registry" and
"load_session: could not resolve workspace root from registry".
"""
import importlib
import json
from pathlib import Path

import pytest

from thoughtmachine.permission_store import read_session_permissions
from thoughtmachine.vault import vault_root

try:
    from tests.integration import harness
except ImportError:  # non-package layout: tests/integration on sys.path
    import harness

pytestmark = pytest.mark.integration

# ---------------------------------------------------------------------------
# Entry-map literals (design §4).  A permission is ``{resource: {entry: policy}}``
# with policy in deny|ask|allow.  The EFFECTIVE map is COMPLETE: every one of the
# ten canonical resources with every entry spelled out.  The workspace ceiling is
# BINARY: ``True`` permits whatever the grant already holds, ``False`` denies
# every entry of that resource.  These are hand-written expectations, never
# derived from the code under test.
# ---------------------------------------------------------------------------

_GIT_DENY_ALL = {
    "read": "deny",
    "commit_on_feature_branches": "deny",
    "commit_all_branches": "deny",
    "push": "deny",
}

_FS_ALLOW_ALL = {"read": "allow", "write": "allow"}

_FS_DEFAULT = {"read": "allow", "write": "deny"}

# Every resource denied on every entry.
_DENY_ALL = {
    "ci": {"read": "deny"},
    "container": {"use": "deny"},
    "credential": {"use": "deny"},
    "ee_solver": {"use": "deny"},
    "filesystem": {"read": "deny", "write": "deny"},
    "git": {
        "read": "deny",
        "commit_on_feature_branches": "deny",
        "commit_all_branches": "deny",
        "push": "deny",
    },
    "host_bash": {"use": "deny"},
    "mcp": {"connect": "deny", "call": "deny"},
    "network": {"use": "deny"},
    "visual": {"view": "deny"},
}

# Ceiling {git: False, filesystem: True} over a raw session grant of
# {git: write, filesystem: write}: the denied git resource collapses to
# all-deny, the permitted filesystem resource keeps read+write.
_EFFECTIVE_GIT_DENIED_FS_RW = {
    **_DENY_ALL,
    "filesystem": {"read": "allow", "write": "allow"},
}

# The same ceiling over the SAFE DEFAULTS (no session grant at all): git is
# denied by the ceiling, filesystem keeps its default read-only shape.
_EFFECTIVE_DEFAULTS_GIT_DENIED = {
    **_DENY_ALL,
    "filesystem": {"read": "allow", "write": "deny"},
}

# What the canonical SESSION sidecar stores for the legacy scalar grant
# {git: write, filesystem: write}: legacy never widens, so git carries its three
# allow entries and no ``push`` key, filesystem carries read+write, and every
# resource the grant did not name is spelled out as an explicit deny map.
_STORED_GIT_WRITE_FS_WRITE = {
    **_DENY_ALL,
    "filesystem": {"read": "allow", "write": "allow"},
    "git": {
        "read": "allow",
        "commit_on_feature_branches": "allow",
        "commit_all_branches": "allow",
    },
}


@pytest.fixture(scope="module")
def env():
    app, tmp_home, stop_fn = harness.start_backend()
    harness.register_mock_provider()
    client = harness.make_client(app)
    yield client, tmp_home, stop_fn
    stop_fn()


def _restart(tmp_home, stop_fn):
    """Keep the fake HOME, purge modules, import a fresh backend."""
    stop_fn(rmtree=False, restore_env=False)
    app2 = harness.restart(tmp_home)
    harness.register_mock_provider()
    return harness.make_client(app2)


def _apply_config_dict(ws_root, session_permissions=None):
    config = {
        "workspace_path": ws_root,
        "mode": "custom",
        "provider": "mock",
        "model": "mock-model",
        "temperature": 0.2,
        "max_turns": 20,
        "enabled_tools": [],
    }
    if session_permissions is not None:
        config["session_permissions"] = session_permissions
    return config


def _load_session(wsock, sid):
    wsock.send_json({"command": "load_session", "session_id": sid})
    evt, _ = harness.receive_until_session_loaded(wsock)
    assert not evt.get("load_error", False), f"session load failed: {evt}"
    return evt


def _post_p1(client):
    resp = harness.post_provider(
        client,
        id="p1",
        label="P1",
        provider_type="openai_compatible",
        base_url="http://127.0.0.1:9",
        api_key="test-key",
        default_model="m1",
        models=["m1"],
        timeout=45,
        max_retries=7,
    )
    assert resp.get("created") is True or resp.get("updated") is True, resp
    return resp


def _delete_p1():
    from agent.config.provider_profile import ProviderManager

    ProviderManager().delete_profile("p1")
    ProviderManager().save()


# ---------------------------------------------------------------------------
# 1-5. Layer precedence (pure resolve_full_config)
# ---------------------------------------------------------------------------

def test_factory_defaults_then_global_layer(env):
    client, tmp_home, stop_fn = env
    vault = Path(tmp_home) / ".thoughtmachine"
    factory = vault / "system" / "factory_defaults.json"
    user_defaults = vault / "user" / "defaults.json"
    factory.parent.mkdir(parents=True, exist_ok=True)
    user_defaults.parent.mkdir(parents=True, exist_ok=True)
    factory.write_text(
        json.dumps({"config": {"temperature": 0.11, "model": "factory-model"}})
    )
    user_defaults.write_text(json.dumps({"temperature": 0.22, "model": "global-model"}))
    try:
        from web_ui.backend.config_manager import resolve_full_config

        cfg = resolve_full_config()
        assert cfg["temperature"] == 0.22, cfg
        assert cfg["model"] == "global-model", cfg
    finally:
        factory.unlink(missing_ok=True)
        user_defaults.unlink(missing_ok=True)


def test_global_layer_then_agent_config(env):
    client, tmp_home, stop_fn = env
    vault = Path(tmp_home) / ".thoughtmachine"
    user_defaults = vault / "user" / "defaults.json"
    agent_config = vault / "agent_config.json"
    user_defaults.parent.mkdir(parents=True, exist_ok=True)
    user_defaults.write_text(json.dumps({"temperature": 0.22}))
    agent_config.write_text(json.dumps({"temperature": 0.33, "max_turns": 7}))
    try:
        from web_ui.backend.config_manager import resolve_full_config

        cfg = resolve_full_config()
        assert cfg["temperature"] == 0.33, cfg
        assert cfg["max_turns"] == 7, cfg
    finally:
        user_defaults.unlink(missing_ok=True)
        agent_config.unlink(missing_ok=True)


@pytest.mark.trust_harness
def test_agent_config_explicit_model_beats_provider_default_model(env):
    client, tmp_home, stop_fn = env
    agent_config = Path(tmp_home) / ".thoughtmachine" / "agent_config.json"
    agent_config.parent.mkdir(parents=True, exist_ok=True)
    agent_config.write_text(
        json.dumps(
            {
                "model": "agent-model",
                "provider_config": {"timeout": 9},
                "temperature": 0.33,
            }
        )
    )
    _post_p1(client)
    try:
        from web_ui.backend.config_manager import resolve_full_config

        cfg = resolve_full_config(provider_id="p1")
        assert cfg["temperature"] == 0.33, cfg
        assert cfg["model"] == "agent-model", cfg
        assert cfg["provider_config"] == {"timeout": 45, "max_retries": 7}, cfg
        assert cfg["base_url"] == "http://127.0.0.1:9", cfg
        assert cfg["api_key"] == "test-key", cfg
    finally:
        agent_config.unlink(missing_ok=True)
        _delete_p1()


@pytest.mark.trust_harness
def test_workspace_defaults_beat_provider_layer(env):
    client, tmp_home, stop_fn = env
    _post_p1(client)
    ws = harness.create_workspace(client, tmp_home, name="t4")
    ws_defaults = (
        Path(tmp_home)
        / ".thoughtmachine"
        / "workspaces"
        / ws["workspace_id"]
        / "defaults.json"
    )
    ws_defaults.parent.mkdir(parents=True, exist_ok=True)
    ws_defaults.write_text(
        json.dumps({"model": "ws-model", "provider_config": {"timeout": 30}})
    )
    try:
        from web_ui.backend.config_manager import resolve_full_config

        cfg = resolve_full_config(provider_id="p1", workspace_id=ws["workspace_id"])
        assert cfg["model"] == "ws-model", cfg
        assert cfg["provider_config"] == {"timeout": 30, "max_retries": 7}, cfg
    finally:
        ws_defaults.unlink(missing_ok=True)
        _delete_p1()


@pytest.mark.trust_harness
def test_session_layer_then_worker_overrides(env):
    client, tmp_home, stop_fn = env
    ws = harness.create_workspace(client, tmp_home, name="t5")
    ws_defaults = (
        Path(tmp_home)
        / ".thoughtmachine"
        / "workspaces"
        / ws["workspace_id"]
        / "defaults.json"
    )
    ws_defaults.parent.mkdir(parents=True, exist_ok=True)
    ws_defaults.write_text(json.dumps({"temperature": 0.44, "max_turns": 44}))
    sid = harness.create_session(client, workspace_path=ws["root"])
    try:
        with harness.ws_connect(client) as wsock:
            _load_session(wsock, sid)
            wsock.send_json(
                {
                    "command": "apply_config",
                    "config": _apply_config_dict(ws["root"]),
                }
            )
            harness.receive_until_type(wsock, "config_changed")

        from web_ui.backend.config_manager import resolve_full_config

        cfg = resolve_full_config(workspace_id=ws["workspace_id"], session_id=sid)
        assert cfg["temperature"] == 0.2, cfg
        assert cfg["max_turns"] == 20, cfg
        cfg2 = resolve_full_config(
            workspace_id=ws["workspace_id"],
            session_id=sid,
            worker_overrides={"temperature": 0.66, "max_turns": 66},
        )
        assert cfg2["temperature"] == 0.66, cfg2
        assert cfg2["max_turns"] == 66, cfg2
    finally:
        ws_defaults.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# 6-10. UI truth
# ---------------------------------------------------------------------------

@pytest.mark.trust_harness
def test_config_changed_event_carries_effective_permission_from_canonical_store(env):
    client, tmp_home, stop_fn = env
    ws = harness.create_workspace(client, tmp_home, name="t6")
    # Binary ceiling: git denied, filesystem permitted, so the reportable
    # "effective" git map is all-deny while the raw session grant still holds
    # its three allow entries.
    harness.put_permissions(
        client, ws["workspace_id"], {"git": False, "filesystem": True}
    )
    sid = harness.create_session(client, workspace_path=ws["root"])
    harness.put_session_permissions(
        client, sid, {"git": "write", "filesystem": "write"}
    )

    with harness.ws_connect(client) as wsock:
        _load_session(wsock, sid)
        wsock.send_json(
            {
                "command": "apply_config",
                "config": _apply_config_dict(ws["root"]),
            }
        )
        evt, _ = harness.receive_until_type(wsock, "config_changed")

    assert evt["permissions"] == _EFFECTIVE_GIT_DENIED_FS_RW, evt["permissions"]
    assert evt["permissions"]["git"] == _GIT_DENY_ALL, evt["permissions"]
    assert evt["permissions"]["filesystem"] == _FS_ALLOW_ALL, evt["permissions"]
    assert (
        evt["effective_config"]["session_permissions"]
        == _EFFECTIVE_GIT_DENIED_FS_RW
    ), evt["effective_config"]
    assert (
        evt["permissions"]["git"] == evt["effective_config"]["session_permissions"]["git"]
    ), evt
    assert "policies" not in evt["permissions"], evt["permissions"]

    # The raw (never-widened legacy expansion of the) write grant must live in
    # the canonical permission sidecar (P1), not in the session record's
    # metadata carrier.
    stored_perms = read_session_permissions(vault_root(), ws["workspace_id"], sid)
    assert stored_perms == _STORED_GIT_WRITE_FS_WRITE, stored_perms


@pytest.mark.trust_harness
def test_restart_reapplies_workspace_permission_ceiling_on_session_load(env):
    client, tmp_home, stop_fn = env
    ws = harness.create_workspace(client, tmp_home, name="t7")
    harness.put_permissions(
        client, ws["workspace_id"], {"git": False, "filesystem": True}
    )
    sid = harness.create_session(client, workspace_path=ws["root"])
    harness.put_session_permissions(
        client, sid, {"git": "write", "filesystem": "write"}
    )

    with harness.ws_connect(client) as wsock:
        evt = _load_session(wsock, sid)
        assert evt["workspace_id"] == ws["workspace_id"], evt
        assert evt["workspace_path"] == ws["root"], evt
        assert evt["config"]["workspace_path"] == ws["root"], evt
        wsock.send_json(
            {
                "command": "apply_config",
                "config": _apply_config_dict(ws["root"]),
            }
        )
        evt, _ = harness.receive_until_type(wsock, "config_changed")

    # The raw (never-widened legacy expansion of the) write grant must live in
    # the canonical permission sidecar (P1), not in the session record's
    # metadata carrier.
    stored_perms = read_session_permissions(vault_root(), ws["workspace_id"], sid)
    assert stored_perms == _STORED_GIT_WRITE_FS_WRITE, stored_perms

    client2 = _restart(tmp_home, stop_fn)
    with harness.ws_connect(client2) as wsock:
        evt = _load_session(wsock, sid)
        perms = evt["config"]["session_permissions"]
        # The ceiling is re-applied on load: git collapses to all-deny,
        # filesystem keeps read+write.
        assert perms == _EFFECTIVE_GIT_DENIED_FS_RW, perms
        assert perms["git"] == _GIT_DENY_ALL, perms
        assert perms["filesystem"] == _FS_ALLOW_ALL, perms


@pytest.mark.trust_harness
def test_rest_effective_permissions_serve_defaults_then_ceiled_grant(env):
    client, tmp_home, stop_fn = env
    ws = harness.create_workspace(client, tmp_home, name="t8")
    harness.put_permissions(
        client, ws["workspace_id"], {"git": False, "filesystem": True}
    )

    ep = harness.get_effective_permissions(client, ws["workspace_id"])
    perms = ep["effective_permissions"]
    # Read-only defaults capped by the binary ceiling: git denied by the
    # ceiling, filesystem keeps its default read-only shape.
    assert perms == _EFFECTIVE_DEFAULTS_GIT_DENIED, ep
    assert perms["git"] == _GIT_DENY_ALL, ep
    assert perms["filesystem"] == _FS_DEFAULT, ep
    assert perms["network"] == {"use": "deny"}, ep
    assert perms["container"] == {"use": "deny"}, ep
    assert "policies" not in ep, ep

    sid = harness.create_session(client, workspace_path=ws["root"])
    with harness.ws_connect(client) as wsock:
        _load_session(wsock, sid)
        wsock.send_json(
            {
                "command": "apply_config",
                "config": _apply_config_dict(
                    ws["root"], {"git": "write", "filesystem": "write"}
                ),
            }
        )
        harness.receive_until_type(wsock, "config_changed")

    # NEW model: an apply_config payload cannot grant.  Write the raw session
    # grant through the canonical session-permissions sidecar endpoint instead
    # (the workspace ceiling above then caps it).
    harness.put_session_permissions(client, sid, {"git": "write", "filesystem": "write"})

    ep2 = harness.get_effective_permissions(client, ws["workspace_id"], session_id=sid)
    # The binary workspace ceiling (git=False, filesystem=True) caps the raw
    # write grant: a denied resource collapses to all-deny; a permitted one
    # keeps every entry the grant holds.
    assert ep2["effective_permissions"] == _EFFECTIVE_GIT_DENIED_FS_RW, ep2
    assert ep2["effective_permissions"]["git"] == _GIT_DENY_ALL, ep2
    assert ep2["effective_permissions"]["filesystem"] == _FS_ALLOW_ALL, ep2


@pytest.mark.trust_harness
def test_workspace_summary_reflects_ui_permission_state(env):
    client, tmp_home, stop_fn = env
    ws = harness.create_workspace(client, tmp_home, name="t9")
    harness.put_permissions(
        client, ws["workspace_id"], {"git": False, "filesystem": True}
    )

    s = harness.get_summary(client, ws["workspace_id"])
    # The summary serves the BINARY workspace ceiling (design §4).
    assert s["permissions"]["git"] is False, s
    assert s["permissions"]["filesystem"] is True, s
    assert s["allow_host_resources"] is False, s
    assert s["workspace_id"] == ws["workspace_id"], s


def test_frontend_backend_config_translation_roundtrip(env):
    client, tmp_home, stop_fn = env
    from web_ui.backend.config_manager import (
        backend_to_frontend_config,
        translate_frontend_config,
    )

    fe = {
        "provider": "openai",
        "model": "m",
        "temperature": 0.5,
        "tools": [
            {"name": "git_read", "enabled": True},
            {"name": "git_write", "enabled": False},
        ],
    }
    backend = translate_frontend_config(fe)
    assert backend["provider_type"] == "openai", backend
    assert backend["enabled_tools"] == ["git_read"], backend

    fe2 = backend_to_frontend_config(
        {**backend, "mode": "custom", "session_permissions": {}, "allow_host_resources": False}
    )
    assert fe2["provider"] == "openai", fe2
    tools = {t["name"]: t for t in fe2["tools"]}
    assert tools["git_read"]["enabled"] is True, fe2
    assert tools["git_write"]["enabled"] is False, fe2

    fe3 = backend_to_frontend_config(
        {"provider_type": "openai_compatible", "mode": "custom", "enabled_tools": []}
    )
    # Identity pass-through: the frontend token IS the backend protocol token.
    assert fe3["provider"] == "openai_compatible", fe3


