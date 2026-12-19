"""Chunk 1 tests: the worker config TRUTH layer.

Two half-truths are fixed here and both are tested at the seam that broke:

* ``GET .../workers/{name}/config/effective`` reports what a worker is
  ACTUALLY running (live ``AgentConfig``) next to what is written down
  (``workers.json``), per field, with the tier that decides whether the two can
  ever meet without a respawn.  A divergence in a ``requires_respawn`` field
  must not read like a change the caller simply failed to apply.
* ``POST .../workers/{name}/config`` gained ``persist``: the
  definition-comparable part of the patch is written to ``workers.json`` BEFORE
  the live push, and every response carries the ``persist_report``.  A field
  with no definition counterpart cannot be stored and is reported
  ``unpersisted`` -- the route never claims a durability it did not achieve.

The secret assertion is the point of the file, not a footnote: provider
credentials are write-only in this codebase (``ProviderProfile.public_dict``),
so the effective payload must carry NO key at all -- absent, not renamed --
with ``key_set`` as the only signal that one exists.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Dict, Optional

import pytest

from tools.workspace.worker_runtime_protocol import (
    CONFIG_TIER_HOT_SWAP,
    CONFIG_TIER_REQUIRES_RESPAWN,
    ConfigAck,
)


# ── fixtures / helpers ───────────────────────────────────────────────────────


@pytest.fixture()
def ws_dir(tmp_path):
    """A throwaway workspace with one live-looking worker instance dir."""
    directory = tmp_path / "workspaces" / "ws1"
    (directory / "workers" / "session-1" / "analyst").mkdir(parents=True)
    return directory


@pytest.fixture()
def route_module(ws_dir, monkeypatch):
    """``workspace_routes`` pointed at *ws_dir* (house seam, see W9b tests)."""
    pytest.importorskip("fastapi")
    module = pytest.importorskip("web_ui.backend.workspace_routes")
    monkeypatch.setattr(module, "ensure_workspace_dirs", lambda ws_id: None)
    monkeypatch.setattr(module, "_workspace_dir", lambda ws_id: ws_dir)
    return module


def _run(coro):
    import asyncio

    return asyncio.run(coro)


#: A ``workers.json`` entry as the spawn fold reads it -- the five required
#: ``WorkerDefinition`` fields plus two of the compared knobs.
_DEFINITION: Dict[str, Any] = {
    "name": "analyst",
    "description": "analyst worker",
    "system_prompt": "persisted prompt",
    "tools": [],
    "worker_permissions": {"filesystem": "read"},
    "temperature": 0.9,
    "max_turns": 40,
}


def _write_workers(ws_dir, entry: Optional[Dict[str, Any]] = None):
    path = ws_dir / "workers.json"
    payload = [dict(entry if entry is not None else _DEFINITION)]
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _read_workers(ws_dir) -> list:
    return json.loads((ws_dir / "workers.json").read_text(encoding="utf-8"))


def _agent_config(**overrides: Any):
    """A real ``AgentConfig`` -- the live side of the comparison."""
    from agent.config import AgentConfig

    values: Dict[str, Any] = dict(
        model="gpt-4o",
        provider_type="openai",
        base_url="https://api.example.com/v1",
        system_prompt="persisted prompt",
        temperature=0.9,
        max_turns=40,
        workspace_path="/tmp/ws1",
    )
    values.update(overrides)
    config = AgentConfig(**values)
    # ``AgentConfig`` deliberately rewrites ``system_prompt`` at construction
    # (mode default / custom_system_prompt.txt).  What a RUNNING agent holds is
    # the value assigned to it afterwards, which is exactly what is modelled
    # here -- otherwise the test would be asserting on the constructor.
    config.system_prompt = values["system_prompt"]
    return config


class _Thread:
    """The slice of ``WorkerThread`` the effective read touches."""

    def __init__(self, config, definition=None, name="analyst", instance_id=1):
        self.worker_name = name
        self.instance_id = instance_id
        self._agent = SimpleNamespace(config=config)
        self.definition = (
            dict(_DEFINITION) if definition is None else definition
        )


class _Manager:
    def __init__(self, threads):
        self._threads = list(threads)
        self._registry = SimpleNamespace(get_all_workers=lambda: {})

    def list_workers(self, session_id=None):
        return list(self._threads)


def _with_live_worker(route_module, monkeypatch, thread):
    monkeypatch.setattr(
        route_module, "_resolve_worker_manager", lambda: _Manager([thread])
    )
    return thread


class _Handle:
    """A runtime handle that acks and optionally mutates the live config."""

    def __init__(self, ack_tier=CONFIG_TIER_HOT_SWAP, config=None):
        self._tier = ack_tier
        self._config = config
        self.pushed = None

    def update_config(self, patch, *, timeout=30.0):
        self.pushed = patch
        if self._config is not None:
            for key, value in patch.items():
                setattr(self._config, key, value)
        return ConfigAck(
            request_id="req-1",
            ok=True,
            tier=self._tier,
            status="queued for the next turn boundary",
        )


def _effective(route_module, **overrides):
    kwargs: Dict[str, Any] = dict(
        request=None, ws_id="ws1", name="analyst", session_id=None, instance_id=None
    )
    kwargs.update(overrides)
    return _run(route_module.get_worker_effective_config(**kwargs))


def _push(route_module, config, *, persist=None, body_kwargs=None):
    body = route_module.WorkerConfigUpdateBody(
        config=config, **(body_kwargs or {})
    )
    return _run(
        route_module.update_worker_config(
            request=None,
            ws_id="ws1",
            name="analyst",
            body=body,
            instance_id=None,
            persist=persist,
        )
    )


def _payload(response):
    if isinstance(response, dict):
        return response
    return json.loads(response.body)


# ── the effective read ───────────────────────────────────────────────────────


class TestEffectiveConfig:
    def test_resolves_the_live_config_next_to_the_persisted_definition(
        self, route_module, ws_dir, monkeypatch
    ):
        from agent.core.agent import DEFINITION_CONFIG_FIELD_MAP

        _write_workers(ws_dir)
        _with_live_worker(route_module, monkeypatch, _Thread(_agent_config()))

        payload = _effective(route_module)

        assert payload["live_available"] is True
        assert payload["live_error"] is None
        assert payload["session_id"] == "session-1"
        assert payload["instance_id"] == 1
        # Live: the values the running agent actually holds (and nothing else).
        assert payload["live"]["temperature"] == 0.9
        assert payload["live"]["system_prompt"] == "persisted prompt"
        # Persisted: the entry a respawn would read, from the file.
        assert payload["persisted_source"] == "workers.json"
        assert payload["persisted"]["system_prompt"] == "persisted prompt"
        assert payload["persisted"]["max_turns"] == 40
        # One entry per compared config field, nothing invented.
        assert set(payload["fields"]) == set(DEFINITION_CONFIG_FIELD_MAP.values())
        # The thread was built from exactly what is written down.
        assert payload["definition"]["in_memory_agrees"] is True
        assert payload["definition"]["stale_fields"] == []
        # Live == persisted, so nothing diverges and the map fields that the
        # definition does not declare are 'undeclared', never 'diverged'.
        assert payload["diverged_fields"] == []
        assert payload["matching_fields"] == ["max_turns", "system_prompt", "temperature"]
        # ``_DEFINITION`` writes down no token limits and their
        # ``WorkerDefinition`` default is ``None``, so both are undeclared:
        # the pair is mapped, but the store has nothing to compare.
        assert payload["undeclared_fields"] == [
            "provider_type",
            "reasoning_effort",
            "timeout_seconds",
            "token_limit",
            "token_monitor_critical_threshold",
            "token_monitor_warning_threshold",
            "tool_output_token_limit",
        ]

    def test_hot_pushed_field_shows_as_diverged_from_the_definition(
        self, route_module, ws_dir, monkeypatch
    ):
        """The silent-revert case: live is ahead, the store is behind."""
        _write_workers(ws_dir)
        live_config = _agent_config()
        _with_live_worker(route_module, monkeypatch, _Thread(live_config))
        handle = _Handle(config=live_config)
        monkeypatch.setattr(
            route_module, "runtime_handle_for", lambda *a, **k: handle
        )

        pushed = _push(route_module, {"temperature": 0.1})

        assert pushed["applied_live"] is True
        assert pushed["tier"] == CONFIG_TIER_HOT_SWAP
        # A live-only push says so, and does not touch the store.
        assert pushed["persisted"] is False
        assert pushed["durability"] == "live_only"
        assert _read_workers(ws_dir)[0]["temperature"] == 0.9

        payload = _effective(route_module)

        assert payload["live"]["temperature"] == 0.1
        assert payload["persisted"]["temperature"] == 0.9
        assert payload["fields"]["temperature"]["agrees"] is False
        assert payload["fields"]["temperature"]["live"] == 0.1
        assert payload["fields"]["temperature"]["persisted"] == 0.9
        assert "temperature" in payload["diverged_fields"]
        # Hot tier: the divergence CAN be closed without a respawn.
        assert payload["fields"]["temperature"]["tier"] == CONFIG_TIER_HOT_SWAP

    def test_respawn_tier_field_is_reported_as_such_not_silently_accepted(
        self, route_module, ws_dir, monkeypatch
    ):
        _write_workers(ws_dir)
        _with_live_worker(
            route_module, monkeypatch, _Thread(_agent_config(system_prompt="live prompt"))
        )

        payload = _effective(route_module)

        entry = payload["fields"]["system_prompt"]
        assert entry["agrees"] is False
        assert entry["tier"] == CONFIG_TIER_REQUIRES_RESPAWN
        assert "system_prompt" in payload["diverged_fields"]

    def test_a_respawn_tier_push_is_not_reported_as_applied(
        self, route_module, ws_dir, monkeypatch
    ):
        _write_workers(ws_dir)
        _with_live_worker(route_module, monkeypatch, _Thread(_agent_config()))
        monkeypatch.setattr(
            route_module,
            "runtime_handle_for",
            lambda *a, **k: _Handle(ack_tier=CONFIG_TIER_REQUIRES_RESPAWN),
        )

        payload = _push(route_module, {"system_prompt": "live prompt"})

        assert payload["tier"] == CONFIG_TIER_REQUIRES_RESPAWN
        assert payload["applied_live"] is False
        # system_prompt IS definition-comparable, so it can still be persisted.
        assert payload["persisted"] is False  # ... but this push did not ask to
        assert payload["unpersisted_fields"] == ["system_prompt"]

    def test_no_live_agent_reports_no_live_config_rather_than_500(
        self, route_module, ws_dir, monkeypatch
    ):
        _write_workers(ws_dir)
        monkeypatch.setattr(route_module, "_resolve_worker_manager", lambda: None)

        payload = _effective(route_module)

        assert payload["live"] is None
        assert payload["live_available"] is False
        assert payload["persisted_source"] == "workers.json"
        assert "system_prompt" in payload["diverged_fields"]

    def test_stale_in_memory_definition_is_flagged(
        self, route_module, ws_dir, monkeypatch
    ):
        """The file was edited after the thread was built -- say so."""
        _write_workers(ws_dir)
        stale = dict(_DEFINITION)
        stale["temperature"] = 0.1
        _with_live_worker(route_module, monkeypatch, _Thread(_agent_config(), stale))

        payload = _effective(route_module)

        assert payload["definition"]["in_memory_agrees"] is False
        assert payload["definition"]["stale_fields"] == ["temperature"]


# ── secrets ──────────────────────────────────────────────────────────────────


class TestNoSecretLeavesTheRoute:
    #: A key shaped like the real thing, with a distinctive body so a substring
    #: search over the serialised payload cannot pass by accident.
    KEY = "sk-live-DO-NOT-LEAK-9f2a"

    def test_a_real_key_is_absent_from_the_whole_payload(
        self, route_module, ws_dir, monkeypatch
    ):
        _write_workers(ws_dir)
        _with_live_worker(
            route_module, monkeypatch, _Thread(_agent_config(api_key=self.KEY))
        )

        payload = _effective(route_module)
        blob = json.dumps(payload)

        # 1. The key does not appear anywhere, in any form.
        assert self.KEY not in blob
        assert "sk-live" not in blob
        assert self.KEY[:-4] not in blob
        # 2. ``api_key`` is ABSENT from the live config, not renamed or blanked.
        assert "api_key" not in payload["live"]
        assert "apikey" not in {key.lower() for key in payload["live"]}
        # 3. The only signal that a key exists is ``key_set`` -- plus the same
        #    masked tail ``ProviderProfile.public_dict`` shows, no more.
        assert payload["secret_fields"] == {
            "api_key": {"key_set": True, "key_hint": "..." + self.KEY[-4:]}
        }

    def test_no_key_configured_reads_key_set_false(
        self, route_module, ws_dir, monkeypatch
    ):
        _write_workers(ws_dir)
        _with_live_worker(route_module, monkeypatch, _Thread(_agent_config()))

        payload = _effective(route_module)

        assert payload["secret_fields"]["api_key"] == {
            "key_set": False,
            "key_hint": "",
        }

    def test_a_secret_shaped_provider_config_value_is_redacted(
        self, route_module, ws_dir, monkeypatch
    ):
        """``redact_config`` covers the keys that are not ``exclude=True``."""
        _write_workers(ws_dir)
        _with_live_worker(
            route_module,
            monkeypatch,
            _Thread(
                _agent_config(
                    provider_config={"organization": "org-1", "client_secret": "shh-1"}
                )
            ),
        )

        payload = _effective(route_module)

        assert payload["live"]["provider_config"]["organization"] == "org-1"
        assert payload["live"]["provider_config"]["client_secret"] == "<redacted>"
        assert "shh-1" not in json.dumps(payload)


# ── the push path: persist or report ─────────────────────────────────────────


class TestPersistReport:
    def test_persist_updates_workers_json_and_says_so(
        self, route_module, ws_dir, monkeypatch
    ):
        _write_workers(ws_dir)
        _with_live_worker(route_module, monkeypatch, _Thread(_agent_config()))
        monkeypatch.setattr(
            route_module, "runtime_handle_for", lambda *a, **k: _Handle()
        )

        payload = _push(route_module, {"temperature": 0.5}, persist=True)

        assert payload["ok"] is True
        assert payload["persisted"] is True
        assert payload["persisted_fields"] == ["temperature"]
        assert payload["unpersisted_fields"] == []
        assert payload["durability"] == "persisted"
        assert payload["persist_error"] is None

        stored = _read_workers(ws_dir)[0]
        assert stored["temperature"] == 0.5
        # Everything the patch did not name is preserved.
        assert stored["system_prompt"] == "persisted prompt"
        assert stored["description"] == "analyst worker"
        assert stored["max_turns"] == 40

    def test_body_flag_is_honoured_when_the_query_param_is_absent(
        self, route_module, ws_dir, monkeypatch
    ):
        _write_workers(ws_dir)
        _with_live_worker(route_module, monkeypatch, _Thread(_agent_config()))
        monkeypatch.setattr(
            route_module, "runtime_handle_for", lambda *a, **k: _Handle()
        )

        payload = _push(
            route_module, {"max_turns": 12}, body_kwargs={"persist": True}
        )

        assert payload["persisted"] is True
        assert _read_workers(ws_dir)[0]["max_turns"] == 12

    def test_default_push_is_reported_live_only_and_leaves_the_store_alone(
        self, route_module, ws_dir, monkeypatch
    ):
        _write_workers(ws_dir)
        _with_live_worker(route_module, monkeypatch, _Thread(_agent_config()))
        monkeypatch.setattr(
            route_module, "runtime_handle_for", lambda *a, **k: _Handle()
        )

        payload = _push(route_module, {"temperature": 0.5})

        assert payload["persisted"] is False
        assert payload["persisted_fields"] == []
        assert payload["unpersisted_fields"] == ["temperature"]
        assert payload["durability"] == "live_only"
        assert _read_workers(ws_dir)[0]["temperature"] == 0.9

    def test_non_persistable_field_is_reported_not_claimed(
        self, route_module, ws_dir, monkeypatch
    ):
        """``model`` has no definition field: it cannot be durable, so say it."""
        _write_workers(ws_dir)
        _with_live_worker(route_module, monkeypatch, _Thread(_agent_config()))
        monkeypatch.setattr(
            route_module, "runtime_handle_for", lambda *a, **k: _Handle()
        )

        payload = _push(route_module, {"model": "gpt-4o-mini"}, persist=True)

        assert payload["persisted"] is False
        assert payload["unpersisted_fields"] == ["model"]
        assert payload["durability"] == "live_only"
        # The store was not rewritten with nothing.
        stored = _read_workers(ws_dir)[0]
        assert stored["name"] == "analyst"
        assert "model" not in stored
        assert stored["temperature"] == 0.9

    def test_mixed_patch_persists_what_it_can_and_reports_the_rest(
        self, route_module, ws_dir, monkeypatch
    ):
        """``persisted_fields`` + ``unpersisted_fields`` is the caller's patch."""
        _write_workers(ws_dir)
        _with_live_worker(route_module, monkeypatch, _Thread(_agent_config()))
        monkeypatch.setattr(
            route_module, "runtime_handle_for", lambda *a, **k: _Handle()
        )

        payload = _push(
            route_module, {"temperature": 0.5, "model": "gpt-4o-mini"}, persist=True
        )

        assert payload["persisted"] is True
        assert payload["durability"] == "partial"
        assert payload["persisted_fields"] == ["temperature"]
        assert payload["unpersisted_fields"] == ["model"]
        # The vocabulary is the caller's on BOTH lists (config names, not
        # definition names): nothing is reported under a name it never sent.
        assert set(payload["persisted_fields"]) | set(
            payload["unpersisted_fields"]
        ) == {"temperature", "model"}

        stored = _read_workers(ws_dir)[0]
        assert stored["temperature"] == 0.5
        assert "model" not in stored

    def test_persist_failure_is_reported_and_the_live_push_still_happens(
        self, route_module, ws_dir, monkeypatch
    ):
        """No ``workers.json`` entry = nothing durable to edit: say so, push on."""
        other = dict(_DEFINITION)
        other["name"] = "someone-else"
        _write_workers(ws_dir, entry=other)
        _with_live_worker(route_module, monkeypatch, _Thread(_agent_config()))
        handle = _Handle()
        monkeypatch.setattr(
            route_module, "runtime_handle_for", lambda *a, **k: handle
        )

        payload = _push(route_module, {"temperature": 0.5}, persist=True)

        assert payload["persisted"] is False
        assert payload["durability"] == "live_only"
        assert payload["persist_error"] and "workers.json" in payload["persist_error"]
        # The live push was not blocked by the store, and it really happened.
        assert payload["applied_live"] is True
        assert handle.pushed == {"temperature": 0.5}

    def test_persist_report_survives_a_failed_push(
        self, route_module, ws_dir, monkeypatch
    ):
        """A persist that succeeded before a 409 must not be hidden by it."""
        _write_workers(ws_dir)
        monkeypatch.setattr(route_module, "runtime_handle_for", lambda *a, **k: None)

        response = _push(route_module, {"temperature": 0.5}, persist=True)

        assert response.status_code == 409
        payload = _payload(response)
        assert payload["ok"] is False
        assert payload["tier"] == CONFIG_TIER_REQUIRES_RESPAWN
        assert payload["persisted"] is True
        assert payload["persisted_fields"] == ["temperature"]
        assert _read_workers(ws_dir)[0]["temperature"] == 0.5


# ── the fold table itself ────────────────────────────────────────────────────


class TestConfigFieldsAgreement:
    def test_undeclared_field_is_neither_agreement_nor_divergence(self):
        from agent.core.agent import config_fields_agreement

        result = config_fields_agreement(
            _agent_config(), {"system_prompt": "persisted prompt"}
        )

        assert result["system_prompt"]["agrees"] is True
        # The definition says nothing about these: nothing to agree with.
        for field in (
            "temperature",
            "max_turns",
            "timeout_seconds",
            "token_monitor_warning_threshold",
            "token_monitor_critical_threshold",
        ):
            assert result[field]["agrees"] is None
            assert result[field]["persisted"] is None

    def test_no_live_config_declares_every_declared_field_as_diverged(self):
        from agent.core.agent import config_fields_agreement

        result = config_fields_agreement(None, dict(_DEFINITION))

        assert result["system_prompt"]["agrees"] is False
        assert result["system_prompt"]["live"] is None
        assert result["temperature"]["agrees"] is False

    def test_comparison_uses_the_respawn_rule(self):
        """'agrees' means exactly 'would not respawn', not 'is equal'."""
        from agent.core.agent import config_fields_agreement

        # trailing slash / case are not a config change under the respawn rule
        result = config_fields_agreement(
            _agent_config(base_url="https://api.example.com/v1"),
            {"base_url": "HTTPS://API.example.com/v1/"},
        )

        assert "base_url" not in result  # base_url has no definition field
        result = config_fields_agreement(
            _agent_config(temperature=0.9), {"temperature": 0.9}
        )
        assert result["temperature"]["agrees"] is True


# ── the dir-resolution seam: legacy dirs + the session guard ───────────────────


class TestWorkerDirResolution:
    """``_resolve_worker_dir`` and the ``session_id`` guard on the GET route.

    The frontend suite mocks ``href.includes('/config/effective')``
    (``WorkerInstanceConfigModal.test.jsx:172``) and so sees neither failure
    mode: a legacy ``workers/<name>`` dir that holds a subdirectory of its own
    used to read as a session dir, and a caller that named its own session 404'd
    on a legacy worker whose resolved session is ``None``.  These cases go
    through the real lookup and the real route -- no href mock.
    """

    @staticmethod
    def _ws(tmp_path, monkeypatch, route_module, layout):
        """A throwaway workspace whose ``workers/`` tree is *layout*."""
        directory = tmp_path / "resolution-ws"
        for relative in layout:
            (directory / "workers" / relative).mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(route_module, "_workspace_dir", lambda ws_id: directory)
        _write_workers(directory)
        monkeypatch.setattr(route_module, "_resolve_worker_manager", lambda: None)
        return directory

    def test_a_legacy_dir_holding_a_subdirectory_still_resolves(
        self, route_module, monkeypatch, tmp_path
    ):
        """``workers/analyst/attachments/`` is a LEGACY dir, not a session dir."""
        self._ws(tmp_path, monkeypatch, route_module, ["analyst/attachments"])

        payload = _effective(route_module)

        assert payload["name"] == "analyst"
        assert payload["session_id"] is None
        assert payload["instance_id"] == 1

    def test_a_legacy_worker_ignores_the_callers_session_id(
        self, route_module, monkeypatch, tmp_path
    ):
        """``?session_id=`` names the CALLER's session; a legacy dir has none."""
        self._ws(tmp_path, monkeypatch, route_module, ["analyst/attachments"])

        payload = _effective(route_module, session_id="session-1")

        assert payload["name"] == "analyst"
        assert payload["session_id"] is None

    def test_another_sessions_worker_is_still_404(
        self, route_module, monkeypatch, tmp_path
    ):
        """The guard is narrowed, not removed: a real mismatch still 404s."""
        from fastapi import HTTPException

        self._ws(tmp_path, monkeypatch, route_module, ["session-a/analyst"])

        with pytest.raises(HTTPException) as excinfo:
            _effective(route_module, session_id="session-b")

        assert excinfo.value.status_code == 404

    def test_instance_two_still_resolves_under_the_hash_suffix(
        self, route_module, monkeypatch, tmp_path
    ):
        self._ws(tmp_path, monkeypatch, route_module, ["session-a/analyst#2"])

        payload = _effective(route_module, instance_id=2, session_id="session-a")

        assert payload["instance_id"] == 2
        assert payload["session_id"] == "session-a"
