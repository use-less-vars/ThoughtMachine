"""Per-worker reasoning effort: stored intent, never invented capability.

``reasoning_effort`` is DECLARED INTENT.  It is stored whether or not the
model advertises effort support, it is a per-request parameter (so changing it
must not respawn), and an undeclared definition value is a strict no-op that
leaves the inherited parent value exactly in place.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

import pytest

from agent.config.models import (
    HOT_SWAPPABLE,
    RESPAWN_BLOCKING_FIELDS,
    AgentConfig,
)
from agent.models.worker_definition import WorkerDefinition

REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = REPO_ROOT / "resources" / "worker_definition_schema.json"
TEMPLATE_DIR = REPO_ROOT / "resources" / "worker_templates"

_PARENT_BASE = {
    "provider": "openai",
    "model": "gpt-4o",
}
_PERMISSIONS = {
    "container": False,
    "filesystem": "read",
    "network": "banned",
}
_DEFINITION_BASE = {
    "name": "reasoning-effort",
    "description": "Worker used to exercise per-worker reasoning effort.",
    "system_prompt": "You are a test worker.",
    "tools": [],
    "permission_footprint": {},
}


def _build(tmp_path: Path, definition_extra: Dict[str, Any],
           parent_extra: Dict[str, Any]) -> Any:
    """Return the AgentConfig a worker thread builds for the given inputs."""
    from tools.workspace.worker import WorkerThread

    thread = WorkerThread(
        name="reasoning-effort",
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


# ── The AgentConfig field: exists, hot-swappable, never respawn-blocking ────


def test_agent_config_field_exists_and_defaults_to_none() -> None:
    config = AgentConfig()

    assert config.reasoning_effort is None


def test_reasoning_effort_is_hot_swappable() -> None:
    assert AgentConfig.FIELD_CATEGORIES["reasoning_effort"] == HOT_SWAPPABLE


def test_reasoning_effort_is_not_respawn_blocking() -> None:
    assert "reasoning_effort" not in RESPAWN_BLOCKING_FIELDS


def test_changing_reasoning_effort_does_not_require_a_respawn() -> None:
    """A per-request parameter: a live change must not respawn the agent."""
    from agent.core.agent import config_requires_respawn

    old = AgentConfig(reasoning_effort="low")
    new = AgentConfig(reasoning_effort="high")

    assert config_requires_respawn(old, new) is False


# ── The definition value reaches the worker's AgentConfig ──────────────────


def test_definition_reasoning_effort_reaches_agent_config(tmp_path: Path) -> None:
    cfg = _build(tmp_path, {"reasoning_effort": "high"}, {})

    assert cfg.reasoning_effort == "high"


def test_definition_reasoning_effort_wins_over_the_parent(tmp_path: Path) -> None:
    cfg = _build(
        tmp_path,
        {"reasoning_effort": "low"},
        {"reasoning_effort": "high"},
    )

    assert cfg.reasoning_effort == "low"


# ── Undeclared = inherit EXACTLY (strict no-op) ────────────────────────────


def test_undeclared_reasoning_effort_inherits_the_parent_value(tmp_path: Path) -> None:
    cfg = _build(tmp_path, {}, {"reasoning_effort": "medium"})

    assert cfg.reasoning_effort == "medium"


def test_undeclared_reasoning_effort_with_no_parent_stays_none(
    tmp_path: Path,
) -> None:
    """Nothing is invented anywhere: no effort is requested."""
    cfg = _build(tmp_path, {}, {})

    assert cfg.reasoning_effort is None


# ── The definition model ───────────────────────────────────────────────────


def test_definition_field_defaults_to_none() -> None:
    definition = WorkerDefinition(**dict(_DEFINITION_BASE))

    assert definition.reasoning_effort is None


def test_definition_field_accepts_a_declared_value() -> None:
    definition = WorkerDefinition(
        **dict(_DEFINITION_BASE), reasoning_effort="high"
    )

    assert definition.reasoning_effort == "high"


# ── The published JSON schema mirrors the model ────────────────────────────


def test_schema_file_equals_the_model_schema() -> None:
    published = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))

    assert published == WorkerDefinition.model_json_schema()


def test_schema_file_exposes_reasoning_effort() -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))

    block = schema["properties"]["reasoning_effort"]
    assert block["default"] is None
    assert block["title"] == "Reasoning Effort"
    assert {"type": "string"} in block["anyOf"]
    assert {"type": "null"} in block["anyOf"]
    assert "reasoning_effort" not in schema["required"]


# ── The definition→config fold: map covers it, agreement reports it ────────


def test_definition_config_field_map_covers_reasoning_effort() -> None:
    from agent.core.agent import DEFINITION_CONFIG_FIELD_MAP

    assert DEFINITION_CONFIG_FIELD_MAP["reasoning_effort"] == "reasoning_effort"


def test_config_fields_agreement_reports_effort_as_declared() -> None:
    """A declared effort is 'declared' (agrees True/False), never 'undeclared'."""
    from agent.core.agent import config_fields_agreement

    live = AgentConfig(reasoning_effort="high")

    declared = config_fields_agreement(live, {"reasoning_effort": "high"})
    assert declared["reasoning_effort"]["definition_field"] == "reasoning_effort"
    assert declared["reasoning_effort"]["live"] == "high"
    assert declared["reasoning_effort"]["persisted"] == "high"
    assert declared["reasoning_effort"]["agrees"] is True

    diverged = config_fields_agreement(live, {"reasoning_effort": "low"})
    assert diverged["reasoning_effort"]["agrees"] is False

    undeclared = config_fields_agreement(live, {})
    assert undeclared["reasoning_effort"]["agrees"] is None


# ── Every shipped template still validates ────────────────────────────────


@pytest.mark.parametrize(
    "template_path", sorted(TEMPLATE_DIR.glob("*.json")),
    ids=lambda p: p.name,
)
def test_templates_still_validate_and_declare_no_effort(
    template_path: Path,
) -> None:
    raw = json.loads(template_path.read_text(encoding="utf-8"))
    definition = WorkerDefinition.model_validate(raw)

    assert definition.reasoning_effort is None
