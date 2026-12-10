"""Per-worker token limits: ``token_limit`` / ``tool_output_token_limit``.

A worker definition may declare its own context budget and its own tool-output
cap.  Both fields are ``None`` by default, which means "inherit from the
spawning session" -- and inheritance must be an exact pass-through, not a
re-derivation and not a new number.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional

import pytest

from agent.models.worker_definition import WorkerDefinition

REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = REPO_ROOT / "resources" / "worker_definition_schema.json"
TEMPLATE_DIR = REPO_ROOT / "resources" / "worker_templates"

# A parent (session) config as the ToolExecutor hands it to a worker tool:
# provider/model are required by ``_build_agent_config``; the token keys are
# the ones that may or may not be present.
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
    "name": "token-limits",
    "description": "Worker used to exercise per-worker token limits.",
    "system_prompt": "You are a test worker.",
    "tools": [],
    "permission_footprint": {},
}


def _build(tmp_path: Path, definition_extra: Dict[str, Any],
           parent_extra: Dict[str, Any]) -> Any:
    """Return the AgentConfig a worker thread builds for the given inputs."""
    from tools.workspace.worker import WorkerThread

    thread = WorkerThread(
        name="token-limits",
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


# ── The definition value reaches the worker's AgentConfig ────────────────────


def test_definition_token_limit_reaches_agent_config(tmp_path: Path) -> None:
    cfg = _build(tmp_path, {"token_limit": 20000}, {})

    assert cfg.token_limit == 20000


def test_definition_token_limit_drives_the_monitor_thresholds(
    tmp_path: Path,
) -> None:
    """A declared budget derives the ladder: 15,000 below, and the budget."""
    cfg = _build(tmp_path, {"token_limit": 20000}, {})

    assert cfg.token_monitor_warning_threshold == 5000
    assert cfg.token_monitor_critical_threshold == 20000


def test_definition_tool_output_token_limit_reaches_agent_config(
    tmp_path: Path,
) -> None:
    cfg = _build(tmp_path, {"tool_output_token_limit": 777}, {})

    assert cfg.tool_output_token_limit == 777


def test_definition_budget_rederives_thresholds_inherited_from_the_parent(
    tmp_path: Path,
) -> None:
    """The parent's thresholds belong to the parent's budget.

    The ToolExecutor forwards the parent's ``token_monitor_*`` values, which
    were derived from the PARENT's context window.  When the worker declares a
    different budget those numbers must not be carried over: they would fire
    the warning against a window the worker is not using.
    """
    cfg = _build(
        tmp_path,
        {"token_limit": 200000},
        {
            "token_limit": 100000,
            "token_monitor_warning_threshold": 60000,
            "token_monitor_critical_threshold": 80000,
        },
    )

    assert cfg.token_limit == 200000
    assert cfg.token_monitor_warning_threshold == 185000
    assert cfg.token_monitor_critical_threshold == 200000


def test_definition_explicit_thresholds_still_win_over_derivation(
    tmp_path: Path,
) -> None:
    cfg = _build(
        tmp_path,
        {
            "token_limit": 200000,
            "warning_threshold_tokens": 1000,
            "critical_threshold_tokens": 2000,
        },
        {
            "token_limit": 100000,
            "token_monitor_warning_threshold": 60000,
            "token_monitor_critical_threshold": 80000,
        },
    )

    assert cfg.token_limit == 200000
    assert cfg.token_monitor_warning_threshold == 1000
    assert cfg.token_monitor_critical_threshold == 2000


# ── Undeclared = inherit the current value EXACTLY ───────────────────────────


def test_undeclared_token_limit_inherits_the_parent_budget_exactly(
    tmp_path: Path,
) -> None:
    cfg = _build(tmp_path, {}, {"token_limit": 100000})

    assert cfg.token_limit == 100000
    assert cfg.token_monitor_warning_threshold == 85000
    assert cfg.token_monitor_critical_threshold == 100000


def test_undeclared_token_limit_keeps_the_parent_thresholds_exactly(
    tmp_path: Path,
) -> None:
    cfg = _build(
        tmp_path,
        {},
        {
            "token_limit": 100000,
            "token_monitor_warning_threshold": 61000,
            "token_monitor_critical_threshold": 81000,
        },
    )

    assert cfg.token_limit == 100000
    assert cfg.token_monitor_warning_threshold == 61000
    assert cfg.token_monitor_critical_threshold == 81000


def test_undeclared_token_limit_with_no_parent_budget_gets_the_default(
    tmp_path: Path,
) -> None:
    """No budget anywhere: the machine's own 80,000 / 65,000 ladder applies."""
    cfg = _build(tmp_path, {}, {})

    assert cfg.token_limit == 80000
    assert cfg.token_monitor_warning_threshold == 65000
    assert cfg.token_monitor_critical_threshold == 80000


def test_undeclared_tool_output_token_limit_inherits_the_parent_cap(
    tmp_path: Path,
) -> None:
    cfg = _build(tmp_path, {}, {"tool_output_token_limit": 4096})

    assert cfg.tool_output_token_limit == 4096


def test_undeclared_tool_output_token_limit_falls_back_to_the_agent_default(
    tmp_path: Path,
) -> None:
    """With no worker value and no parent value the AgentConfig default is it."""
    cfg = _build(tmp_path, {}, {})

    assert cfg.tool_output_token_limit == 10000


# ── The definition model ─────────────────────────────────────────────────────


def test_new_fields_default_to_none() -> None:
    definition = WorkerDefinition(**dict(_DEFINITION_BASE))

    assert definition.token_limit is None
    assert definition.tool_output_token_limit is None


def test_new_fields_accept_declared_values() -> None:
    definition = WorkerDefinition(
        **dict(_DEFINITION_BASE),
        token_limit=1234,
        tool_output_token_limit=5678,
    )

    assert definition.token_limit == 1234
    assert definition.tool_output_token_limit == 5678


# ── The published JSON schema mirrors the model ─────────────────────────────


def test_schema_file_exposes_both_token_limit_fields() -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))

    for field_name, title in (
        ("token_limit", "Token Limit"),
        ("tool_output_token_limit", "Tool Output Token Limit"),
    ):
        block = schema["properties"][field_name]
        assert block["default"] is None
        assert block["title"] == title
        assert {"type": "integer"} in block["anyOf"]
        assert {"type": "null"} in block["anyOf"]
        # Optional: declaring them must not make them required.
        assert field_name not in schema["required"]


def test_schema_displacement_is_declaration_order() -> None:
    """Both fields sit between ``truncation_limit`` and the thresholds."""
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    order = list(schema["properties"])

    assert order.index("truncation_limit") < order.index("token_limit")
    assert order.index("token_limit") < order.index("tool_output_token_limit")
    assert order.index("tool_output_token_limit") < order.index(
        "warning_threshold_tokens"
    )


# ── The shipped template still validates and declares no budget ─────────────


@pytest.mark.parametrize(
    "template_path", sorted(TEMPLATE_DIR.glob("*.json")),
    ids=lambda p: p.name,
)
def test_templates_still_validate_and_declare_no_token_limits(
    template_path: Path,
) -> None:
    raw = json.loads(template_path.read_text(encoding="utf-8"))
    definition = WorkerDefinition.model_validate(raw)

    assert definition.token_limit is None
    assert definition.tool_output_token_limit is None


# ── Chunk 1 seam: the definition→config field map ───────────────────────────
# ``DEFINITION_CONFIG_FIELD_MAP`` lives in ``agent/core/agent.py`` and is NOT
# part of this change: it is delivered by chunk 1, which has not landed in this
# worktree yet.  Adding the two entries here would collide with that chunk on
# merge, so this test states the requirement and skips until the map exists.


def _definition_config_field_map() -> Optional[Dict[str, str]]:
    try:
        import agent.core.agent as agent_module
    except Exception as exc:  # pragma: no cover - environment guard
        pytest.skip(f"agent.core.agent is not importable here: {exc}")

    return getattr(agent_module, "DEFINITION_CONFIG_FIELD_MAP", None)


def test_definition_config_field_map_covers_the_token_limits() -> None:
    field_map = _definition_config_field_map()
    if field_map is None:
        pytest.skip(
            "DEFINITION_CONFIG_FIELD_MAP is absent from agent/core/agent.py in "
            "this worktree: the map is chunk 1 and has not merged here yet. "
            "After chunk 1 lands, add 'token_limit': 'token_limit' and "
            "'tool_output_token_limit': 'tool_output_token_limit' to it; this "
            "test then requires both keys (see the chunk-2 hand-off notes)."
        )

    assert field_map["token_limit"] == "token_limit"
    assert field_map["tool_output_token_limit"] == "tool_output_token_limit"
