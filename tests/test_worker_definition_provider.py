"""Per-worker provider: a declared provider protocol that the worker is born with.

``provider`` on a ``WorkerDefinition`` is DECLARED INTENT for the worker's own
LLM provider protocol: the spawn fold uses it as ``provider_type`` in the
worker's ``AgentConfig``, it wins over the provider the spawning session
inherited, and an undeclared value is a strict no-op that leaves the inherited
provider exactly in place.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

import pytest

from agent.config.models import (
    RESTART_REQUIRED,
    RESPAWN_BLOCKING_FIELDS,
    AgentConfig,
)
from agent.models.worker_definition import WorkerDefinition

REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = REPO_ROOT / "resources" / "worker_definition_schema.json"

_PARENT_BASE = {
    "provider": "openai_compatible",
    "model": "gpt-4o",
}
_PERMISSIONS = {
    "container": False,
    "filesystem": "read",
    "network": "banned",
}
_DEFINITION_BASE = {
    "name": "provider",
    "description": "Worker used to exercise a per-worker provider.",
    "system_prompt": "You are a test worker.",
    "tools": [],
    "permission_footprint": {},
}


def _build(tmp_path: Path, definition_extra: Dict[str, Any],
           parent_extra: Dict[str, Any]) -> Any:
    """Return the AgentConfig a worker thread builds for the given inputs."""
    from tools.workspace.worker import WorkerThread

    thread = WorkerThread(
        name="provider",
        definition={**_DEFINITION_BASE, **definition_extra},
        agent_config={**_PARENT_BASE, **parent_extra},
        workspace_dir=tmp_path,
        tool_classes={},
        session_permissions=dict(_PERMISSIONS),
        project_root=None,
        timeout_seconds=30,
    )
    agent_cfg = thread._build_agent_config()
    assert agent_cfg is not None
    return agent_cfg


# ── The AgentConfig field: respawn-blocking, never hot-swappable ────────────


def test_provider_type_is_a_restart_required_field() -> None:
    assert AgentConfig.FIELD_CATEGORIES["provider_type"] == RESTART_REQUIRED


def test_provider_type_is_respawn_blocking() -> None:
    assert "provider_type" in RESPAWN_BLOCKING_FIELDS


def test_changing_provider_type_requires_a_respawn() -> None:
    """A different provider protocol needs a new agent, not a hot swap."""
    from agent.core.agent import config_requires_respawn

    old = AgentConfig(provider_type="openai_compatible")
    new = AgentConfig(provider_type="anthropic")

    assert config_requires_respawn(old, new) is True


# ── The definition value reaches the worker's AgentConfig ──────────────────


def test_definition_provider_reaches_agent_config(tmp_path: Path) -> None:
    cfg = _build(tmp_path, {"provider": "anthropic"}, {})

    assert cfg.provider_type == "anthropic"


def test_definition_provider_wins_over_the_parent(tmp_path: Path) -> None:
    cfg = _build(
        tmp_path,
        {"provider": "anthropic"},
        {"provider": "openai_compatible"},
    )

    assert cfg.provider_type == "anthropic"


# ── Undeclared = inherit EXACTLY (strict no-op) ────────────────────────────


def test_undeclared_provider_inherits_the_parent_value(tmp_path: Path) -> None:
    cfg = _build(tmp_path, {}, {"provider": "anthropic"})

    assert cfg.provider_type == "anthropic"


def test_undeclared_provider_with_no_parent_provider_builds_no_config(
    tmp_path: Path,
) -> None:
    """Nothing is invented: without any provider there is no config to build."""
    from tools.workspace.worker import WorkerThread

    thread = WorkerThread(
        name="provider",
        definition=dict(_DEFINITION_BASE),
        agent_config={"model": "gpt-4o"},
        workspace_dir=tmp_path,
        tool_classes={},
        session_permissions=dict(_PERMISSIONS),
        project_root=None,
        timeout_seconds=30,
    )

    assert thread._build_agent_config() is None


# ── The definition model ────────────────────────────────────────────────────


def test_definition_field_defaults_to_none() -> None:
    definition = WorkerDefinition(**dict(_DEFINITION_BASE))

    assert definition.provider is None


def test_definition_field_accepts_a_declared_value() -> None:
    definition = WorkerDefinition(**dict(_DEFINITION_BASE), provider="anthropic")

    assert definition.provider == "anthropic"


# ── The published JSON schema mirrors the model ─────────────────────────────


def test_schema_file_equals_the_model_schema() -> None:
    published = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))

    assert published == WorkerDefinition.model_json_schema()


def test_schema_file_exposes_provider() -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))

    block = schema["properties"]["provider"]
    assert block["default"] is None
    assert block["title"] == "Provider"
    assert {"type": "string"} in block["anyOf"]
    assert {"type": "null"} in block["anyOf"]
    assert "provider" not in schema["required"]


# ── The definition→config fold: map covers it, agreement reports it ─────────


def test_definition_config_field_map_covers_provider() -> None:
    from agent.core.agent import DEFINITION_CONFIG_FIELD_MAP

    assert DEFINITION_CONFIG_FIELD_MAP["provider"] == "provider_type"


def test_config_fields_agreement_reports_provider_as_declared() -> None:
    """A declared provider is 'declared' (agrees True/False), never 'undeclared'."""
    from agent.core.agent import config_fields_agreement

    live = AgentConfig(provider_type="anthropic")

    declared = config_fields_agreement(live, {"provider": "anthropic"})
    assert declared["provider_type"]["definition_field"] == "provider"
    assert declared["provider_type"]["live"] == "anthropic"
    assert declared["provider_type"]["persisted"] == "anthropic"
    assert declared["provider_type"]["agrees"] is True

    diverged = config_fields_agreement(live, {"provider": "openai_compatible"})
    assert diverged["provider_type"]["agrees"] is False

    undeclared = config_fields_agreement(live, {})
    assert undeclared["provider_type"]["agrees"] is None
