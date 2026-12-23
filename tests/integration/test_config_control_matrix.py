"""Configuration control matrix: persistence across restarts + propagation.

Five tests verify that workspace permission ceilings, session permission
grants, session worker timeouts, provider settings and host-resource flags
survive a simulated process restart (fresh backend import against the same
fake HOME).  Three tests verify config propagation: provider timeout into the
LLM client, session worker timeout into WorkerManager/WorkerThread, and the
workspace permission ceiling capping a session's effective permissions.

Restart flow used throughout: ``stop_fn(rmtree=False, restore_env=False)``
keeps the fake HOME, then ``harness.restart(tmp_home)`` purges ``sys.modules``
and imports a fresh backend - a cold start against the persisted state.
"""
import importlib
from pathlib import Path

import pytest

from thoughtmachine.permission_store import read_session_permissions
from thoughtmachine.vault import vault_root
from tools.workspace.worker_registry import make_key

try:
    from tests.integration import harness
except ImportError:  # non-package layout: tests/integration on sys.path
    import harness

pytestmark = pytest.mark.integration

# S2: registry keys are
# ``(session_id, worker_name, instance_id, workspace_id)`` -- the workspace is
# the fourth component and every registry write must name it.
_WS = "ws_config_matrix_test"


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


class _FakeRegistry:
    """Dict-backed stand-in for the worker registry."""

    # S7a: the registry API is epoch-fenced; these doubles model presence only.

    def __init__(self):
        self._workers = {}

    def register_worker(self, session_id, worker_name, thread, instance_id=1, *, epoch=None, workspace_id):
        self._workers[make_key(session_id, worker_name, instance_id, workspace_id=workspace_id)] = thread

    def unregister_worker(self, session_id, worker_name, instance_id=1, default=None, *, epoch=None, workspace_id):
        return self._workers.pop(
            make_key(session_id, worker_name, instance_id, workspace_id=workspace_id),
            default,
        )

    def get_worker(self, session_id, worker_name, instance_id=1, default=None, *, workspace_id):
        return self._workers.get(
            make_key(session_id, worker_name, instance_id, workspace_id=workspace_id),
            default,
        )

    def get_all_workers(self):
        # The real registry returns a mapping key -> thread (WorkerManager
        # iterates ``.items()`` in ``alive_workers``).
        return dict(self._workers)

    def find_workers_by_name(self, worker_name):
        # S2: keys are 4-tuples; the production method splays the session out
        # of the key and returns ``(session_key, thread)``.
        return [
            (key[0], thread)
            for key, thread in self._workers.items()
            if key[1] == worker_name
        ]


# ---------------------------------------------------------------------------
# 1-5. Persistence across restart
# ---------------------------------------------------------------------------

@pytest.mark.trust_harness
def test_persistence_workspace_permission_ceiling_survives_restart(env):
    client, tmp_home, stop_fn = env
    ws = harness.create_workspace(client, tmp_home, name="t1")
    # The ceiling is BINARY (design §4): True permits the whole grain, False
    # denies it.  A fresh workspace defaults to git/filesystem permitted, so
    # flipping ``git`` OFF is the change that must survive the restart.
    harness.put_permissions(
        client, ws["workspace_id"], {"git": False, "filesystem": True}
    )

    client2 = _restart(tmp_home, stop_fn)
    summary = harness.get_summary(client2, ws["workspace_id"])
    perms = summary["permissions"]
    assert perms["git"] is False, perms
    assert perms["filesystem"] is True, perms


@pytest.mark.trust_harness
def test_persistence_session_permission_grants_survive_restart_capped_by_ceiling(env):
    """Session permission grants persist across restart at the store level, but
    the effective permissions served by ``load_session`` are capped by the
    workspace permission ceiling: the ceiling denies ``git``, so a stored
    ``git: write`` grant is collapsed to ``banned``, while a ceiling-permitted
    grain (``filesystem``) keeps its stored ``write``.
    """
    client, tmp_home, stop_fn = env
    ws = harness.create_workspace(client, tmp_home, name="t2")
    harness.put_permissions(
        client, ws["workspace_id"], {"git": False, "filesystem": True}
    )
    sid = harness.create_session(client, workspace_path=ws["root"])
    harness.put_session_permissions(
        client, sid, {"git": "write", "filesystem": "write"}
    )

    with harness.ws_connect(client) as wsock:
        evt = _load_session(wsock, sid)
        assert evt["config"]["workspace_path"] == ws["root"], evt
        wsock.send_json(
            {
                "command": "apply_config",
                "config": _apply_config_dict(ws["root"]),
            }
        )
        evt, _ = harness.receive_until_type(wsock, "config_changed")

    # (i) Persistence: the grant survives restart in the canonical permission
    # sidecar (P1), not in the session record's metadata carrier.
    stored_perms = read_session_permissions(vault_root(), ws["workspace_id"], sid)
    # The canonical grant shape is an ENTRY MAP: the legacy ``git: write``
    # scalar resolves to the three git entries it names (push stays absent,
    # i.e. denied); ``filesystem: write`` resolves to its two entries.
    assert stored_perms["git"] == {
        "read": "allow",
        "commit_on_feature_branches": "allow",
        "commit_all_branches": "allow",
    }, stored_perms
    assert stored_perms["filesystem"] == {
        "read": "allow",
        "write": "allow",
    }, stored_perms

    # Restart and reload over the wire.
    client2 = _restart(tmp_home, stop_fn)

    # The sidecar still carries the original write/write grant.
    stored2 = read_session_permissions(vault_root(), ws["workspace_id"], sid)
    assert stored2["git"] == {
        "read": "allow",
        "commit_on_feature_branches": "allow",
        "commit_all_branches": "allow",
    }, stored2
    assert stored2["filesystem"] == {
        "read": "allow",
        "write": "allow",
    }, stored2

    # (ii) Precedence: load_session re-applies the workspace ceiling.  A
    # denying ceiling collapses the grain to its deny token whatever the
    # session asked for; a permitting ceiling never narrows a grant.
    with harness.ws_connect(client2) as wsock:
        evt = _load_session(wsock, sid)
        perms = evt["config"]["session_permissions"]
        # A denying ceiling denies EVERY entry of the grain (all four git
        # entries, including push); a permitting ceiling never narrows.
        assert perms["git"] == {
            "read": "deny",
            "commit_on_feature_branches": "deny",
            "commit_all_branches": "deny",
            "push": "deny",
        }, perms
        assert perms["filesystem"] == {
            "read": "allow",
            "write": "allow",
        }, perms


@pytest.mark.trust_harness
def test_persistence_session_worker_timeout_survives_restart(env):
    client, tmp_home, stop_fn = env
    ws = harness.create_workspace(client, tmp_home, name="t3")
    sid = harness.create_session(client, workspace_path=ws["root"])

    # NOTE: WS apply_config does NOT persist worker_timeout_seconds - it is
    # absent from ConfigManager.apply_config's mutable-field list
    # (provider_id, model, base_url, temperature, top_p, max_turns,
    # timeout_seconds, token_monitor_warning_threshold,
    # token_monitor_critical_threshold).  We therefore inject the value
    # directly through the session store (the documented workaround) and
    # verify it survives a restart.
    server_mod = importlib.import_module("web_ui.backend.server")
    store = server_mod._get_session_store()
    session = store.load_session(sid, workspace_id=ws["workspace_id"])
    assert session is not None, "session missing from store"
    session.metadata.setdefault("session_config", {})["worker_timeout_seconds"] = 120
    store.save_session(session, workspace_id=ws["workspace_id"])

    # Restart: the value must be readable back from the store...
    client2 = _restart(tmp_home, stop_fn)
    server_mod2 = importlib.import_module("web_ui.backend.server")
    session2 = server_mod2._get_session_store().load_session(
        sid, workspace_id=ws["workspace_id"]
    )
    assert session2 is not None, "session missing from store after restart"
    assert (
        session2.metadata["session_config"]["worker_timeout_seconds"] == 120
    ), session2.metadata["session_config"]

    # ...and flow through to the loaded frontend config.
    with harness.ws_connect(client2) as wsock:
        evt = _load_session(wsock, sid)
        assert evt["config"]["worker_timeout_seconds"] == 120, evt["config"]


@pytest.mark.trust_harness
def test_persistence_provider_settings_survive_restart(env):
    client, tmp_home, stop_fn = env
    provider = {
        "id": "p1",
        "label": "P1",
        "provider_type": "openai_compatible",
        "base_url": "http://127.0.0.1:9",
        "api_key": "test-key",
        "default_model": "m1",
        "models": ["m1"],
        "timeout": 45,
        "max_retries": 7,
    }
    resp = harness.post_provider(client, **provider)
    assert resp.get("created") is True, resp

    client2 = _restart(tmp_home, stop_fn)
    providers = harness.get_providers(client2)
    by_id = {p["id"]: p for p in providers}
    assert "p1" in by_id, providers
    assert by_id["p1"]["timeout"] == 45, by_id["p1"]
    assert by_id["p1"]["default_model"] == "m1", by_id["p1"]


@pytest.mark.trust_harness
def test_persistence_allow_host_resources_survives_restart(env):
    client, tmp_home, stop_fn = env
    ws = harness.create_workspace(client, tmp_home, name="t5")
    harness.put_permissions(
        client, ws["workspace_id"], {}, allow_host_resources=True
    )

    client2 = _restart(tmp_home, stop_fn)
    summary = harness.get_summary(client2, ws["workspace_id"])
    assert summary["allow_host_resources"] is True, summary


# ---------------------------------------------------------------------------
# 6-8. Config propagation
# ---------------------------------------------------------------------------

def test_provider_timeout_propagates_to_llm_client(monkeypatch):
    from types import SimpleNamespace

    from agent.core.llm_client import LLMClient
    from llm_providers.factory import ProviderFactory

    captured = {}

    def _fake_create_provider(provider_type, api_key=None, **kwargs):
        captured["call"] = dict(provider_type=provider_type, api_key=api_key, **kwargs)
        return object()

    monkeypatch.setattr(ProviderFactory, "create_provider", _fake_create_provider)

    config = SimpleNamespace(
        provider_type="openai_compatible",
        api_key="test-key",
        base_url=None,
        model="test-model",
        temperature=0.2,
        provider_config={"timeout": 45, "max_retries": 7},
    )
    LLMClient(config)

    assert captured["call"]["timeout"] == 45, captured["call"]
    assert captured["call"]["max_retries"] == 7, captured["call"]


def test_session_worker_timeout_propagates_to_workermanager(tmp_path):
    from unittest import mock

    from tools.workspace.worker_manager import WorkerManager
    from tools.workspace.worker_thread import WorkerThread

    definition = {
        "name": "test-worker",
        "description": "desc",
        "system_prompt": "sys",
        "tools": [],
        "permission_footprint": {},
    }
    agent_config = {"session_config": {"worker_timeout_seconds": 120}}
    thread = WorkerThread(workspace_id=_WS, 
        name="test-worker",
        definition=definition,
        agent_config=agent_config,
        workspace_dir=Path(tmp_path),
    )
    assert thread._timeout_seconds == 120, thread._timeout_seconds

    class _FakeThread:
        worker_name = "w"
        instance_id = 1
        workspace_id = _WS
        context_tag = None
        _timeout_seconds = 123

        def is_alive(self):
            return True

    registry = _FakeRegistry()
    mgr = WorkerManager(registry=registry)
    with mock.patch(
        "tools.workspace.worker_manager.deliver_query_and_block",
        return_value={"ok": True},
    ) as deliver:
        envelope = mgr.request_worker("s1", "query", spawner=lambda: _FakeThread())

    assert deliver.call_args.kwargs["timeout"] == 123, deliver.call_args
    assert envelope["delivery"]["spawned"] is True, envelope


@pytest.mark.trust_harness
def test_workspace_ceiling_caps_session_effective_permission(env):
    """A session permission grant can never exceed the workspace ceiling.

    The test drives the real WS flow to persist a ``git: write`` grant against
    a workspace ceiling that DENIES ``git``, then asserts the cap through the
    exact recap code path ``bridge.load_session``
    uses (bridge.py): ``apply_workspace_ceiling(ceiling, stored_perms)`` with
    the real workspace ceiling loaded by
    ``config_manager._load_workspace_permission_ceiling``.

    Why not assert the cap via a second WS ``load_session``? server.py's
    ``load_session`` handler takes the cached-bridge reuse path when a live
    bridge already exists for the session (same process/connection): it
    streams the live state without re-running ``bridge.load_session``, so the
    recap only fires on the cold/fresh-bridge path (e.g. after a restart).
    """
    client, tmp_home, stop_fn = env
    ws = harness.create_workspace(client, tmp_home, name="t8")
    harness.put_permissions(
        client, ws["workspace_id"], {"git": False, "filesystem": True}
    )
    sid = harness.create_session(client, workspace_path=ws["root"])
    harness.put_session_permissions(client, sid, {"git": "write"})

    with harness.ws_connect(client) as wsock:
        evt = _load_session(wsock, sid)
        assert evt["config"]["workspace_path"] == ws["root"], evt

    # Real stored grant (persisted by the WS flow above) lives in the
    # canonical permission sidecar (P1).  The stored grant is the ENTRY MAP
    # the legacy ``git: write`` scalar resolves to (push stays absent/denied).
    stored_perms = read_session_permissions(vault_root(), ws["workspace_id"], sid)
    assert stored_perms["git"] == {
        "read": "allow",
        "commit_on_feature_branches": "allow",
        "commit_all_branches": "allow",
    }, stored_perms

    # The same recap code path bridge.load_session uses:
    #   ceiling = _load_workspace_permission_ceiling(workspace_id)
    #   sc.session_permissions = apply_workspace_ceiling(ceiling, stored_perms)
    from security.security_gate import apply_workspace_ceiling
    from web_ui.backend.config_manager import _load_workspace_permission_ceiling

    ceiling = _load_workspace_permission_ceiling(ws["workspace_id"])
    assert ceiling.get("git") is False, ceiling
    effective = apply_workspace_ceiling(ceiling, dict(stored_perms))
    assert effective["git"] == {
        "read": "deny",
        "commit_on_feature_branches": "deny",
        "commit_all_branches": "deny",
        "push": "deny",
    }, effective
    assert effective["git"] != stored_perms["git"], (
        "session grant must be capped by the workspace ceiling"
    )
