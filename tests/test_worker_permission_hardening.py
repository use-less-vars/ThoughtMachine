"""
Worker config + permission hardening (2C) contracts.

The session permission profile is the CEILING for any worker spawned by that
session.  This suite pins the hardening contracts:

A. The worker carries NO permission profile of its own: the declared
   ``permission_footprint`` layer was deleted, so ``Worker._action_spawn``
   copies the SESSION profile verbatim into the worker config.
B. Spawn-time TOOL filtering (``Worker._action_spawn``): a declared tool whose
   required categories the session does not expose is removed from THIS
   worker's tool set and reported in ``removed_tools`` -- never silently.
C. Temperature is worker-scoped: the definition's ``temperature`` wins, else
   ``WORKER_DEFAULT_TEMPERATURE`` (0.7); the parent agent's temperature is
   never inherited.
D. Worker ``AgentConfig.session_permissions`` = the session profile passed
   through untouched (``WorkerThread._build_agent_config``): a declared
   footprint can no longer narrow it.
E. SessionPermission model round-trip (model_dump / JSON file / factory
   defaults backfill), network='banned' default, default policy 'deny'.
F. ToolExecutor enforces session permissions (deny / hot-swap).
G. 'ask' permission flow defers to the outer gate (approve / deny / cancel).
H. GitInfoTool routing: 'ask' defers, 'banned' denies (fail-closed), for both
   host and container paths.
I. Bridge apply_config IGNORES a session_permissions payload (the sidecar is
   the canonical grants holder); save / load never persists that payload into
   session metadata, yet the round-trip PRESERVES the canonical sidecar grant.
J. Global-defaults worker config allowlist (only the six known keys persist;
   absent keys fall back to constructor defaults).
K. Per-session worker spawn cap (``max_workers``) safe default 3.

Harnesses mirror the existing suites: tests/test_worker_max_workers.py
(registry snapshot + patched workspace plumbing), tests/test_ask_permission.py
(ask flow), tests/test_permission_routing_fix.py (FakeSandboxExecution),
tests/test_permissions_roundtrip.py (cancel prompts), tests/test_global_defaults.py
(hermetic_vault), tests/test_bridge_permissions_sync.py (WebAgentBridge).
"""

from __future__ import annotations

_WS = "ws-test"

import json
import logging
import os
import queue
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar, Dict, List
from unittest import mock
from unittest.mock import MagicMock

import pytest

import thoughtmachine.security as _security_module
from agent.events import EventBus, create_event as _create_event
from thoughtmachine.security import (
    SessionPermissions,
    cancel_pending_prompts,
    get_default_security_config,
    is_allowed,
    merge_security_config,
    resolve_security_prompt,
    _pending_security_requests,
    _pending_requests_lock,
    _prompt_cancelled,
)

from tools.workspace.worker import (
    WORKER_DEFAULT_TEMPERATURE,
    Worker,
    WorkerThread,
)

from tools.workspace.worker_registry import key_parts
from agent.config.loader import load_config, save_config
from agent.config.models import AgentConfig
from agent.core.tool_executor import ToolExecutor
from agent.core.state import AgentState
from agent.models.worker_definition import WorkerDefinition
from tools.base import ToolBase
from tools.file_preview_tool import FilePreviewTool
from tools.git_info_tool import GitInfoTool
from tools.git_write_tool import GitWriteTool as _ProductionGitWriteTool
from web_ui.backend.bridge import WebAgentBridge
from session.store import FileSystemSessionStore


# =========================================================================
# Stub tools (mirror tests/test_permissions_roundtrip.py / test_ask_permission.py)
# =========================================================================

class FileWriteTool(ToolBase):
    """A tool that requires filesystem:write."""
    tool: str = "FileWriteTool"
    required_categories: ClassVar[List[str]] = ["filesystem:write"]

    def execute(self) -> str:
        return "Write OK"


class GitReadTool(ToolBase):
    """A tool that requires git:read."""
    tool: str = "GitReadTool"
    required_categories: ClassVar[List[str]] = ["git:read"]

    def execute(self) -> str:
        return "Git read OK"


class GitWriteTool(ToolBase):
    """A tool that requires git:write."""
    tool: str = "GitWriteTool"
    required_categories: ClassVar[List[str]] = ["git:write"]

    def execute(self) -> str:
        return "Git write OK"


class MultiRequirementTool(ToolBase):
    """A tool that requires multiple categories."""
    tool: str = "MultiRequirementTool"
    required_categories: ClassVar[List[str]] = [
        "container:true", "filesystem:write", "network:true",
    ]

    def execute(self) -> str:
        return "Multi OK"


# =========================================================================
# D/C. WorkerThread._build_agent_config -- perms pass-through + worker-scoped temp
# =========================================================================

def _build_worker_config(
    tmp_path,
    *,
    definition=None,
    session_permissions=None,
    agent_config=None,
):
    """Construct a WorkerThread and build its AgentConfig (transplant harness)."""
    thread = WorkerThread(workspace_id=_WS, 
        name="hw-worker",
        definition=definition or {},
        agent_config=agent_config
        or {"provider": "openai", "model": "gpt-4o"},
        workspace_dir=tmp_path,
        session_permissions=session_permissions or {},
    )
    cfg = thread._build_agent_config()
    assert cfg is not None, "AgentConfig unavailable"
    return cfg


class TestWorkerThreadPermissionPassthrough:
    """Worker AgentConfig.session_permissions = the session profile, UNMERGED."""

    def test_footprint_does_not_narrow_session(self, tmp_path):
        """A declared worker footprint is dead config: it cannot narrow the session."""
        cfg = _build_worker_config(
            tmp_path,
            definition={
                "system_prompt": "x", "tools": [],
                "permission_footprint": {"filesystem": "read"},
            },
            session_permissions={"filesystem": "write"},
        )
        assert cfg.session_permissions.filesystem == "write"

    def test_worker_permissions_alias_key_ignored(self, tmp_path):
        """The legacy 'worker_permissions' definition key is ignored as well."""
        cfg = _build_worker_config(
            tmp_path,
            definition={
                "system_prompt": "x", "tools": [],
                "worker_permissions": {"filesystem": "read"},
            },
            session_permissions={"filesystem": "write"},
        )
        assert cfg.session_permissions.filesystem == "write"

    def test_unexposed_category_stays_safe_default(self, tmp_path):
        """A footprint cannot fill in a category the session never exposed."""
        cfg = _build_worker_config(
            tmp_path,
            definition={
                "system_prompt": "x", "tools": [],
                "permission_footprint": {"network": "write"},
            },
            session_permissions={"filesystem": "read"},
        )
        assert cfg.session_permissions.network == "banned"
        assert cfg.session_permissions.filesystem == "read"


class TestTemperatureContract:
    """Worker temperature: definition wins, else 0.7; parent temp never inherited."""

    def test_definition_temperature_used(self, tmp_path):
        cfg = _build_worker_config(
            tmp_path,
            definition={"system_prompt": "x", "tools": [], "temperature": 0.3},
            agent_config={"provider": "openai", "model": "gpt-4o", "temperature": 1.0},
        )
        assert cfg.temperature == 0.3

    def test_default_temperature_when_definition_silent(self, tmp_path):
        cfg = _build_worker_config(
            tmp_path,
            definition={"system_prompt": "x", "tools": []},
            agent_config={"provider": "openai", "model": "gpt-4o", "temperature": 0.3},
        )
        assert cfg.temperature == WORKER_DEFAULT_TEMPERATURE == 0.7

    def test_never_inherits_parent_temperature(self, tmp_path):
        """Parent temp 0.3 + silent definition -> 0.7, never 0.3."""
        cfg = _build_worker_config(
            tmp_path,
            definition={"system_prompt": "x", "tools": []},
            agent_config={"provider": "openai", "model": "gpt-4o", "temperature": 0.3},
        )
        assert cfg.temperature == 0.7
        assert cfg.temperature != 0.3


# =========================================================================
# B/K. Spawn-time tool filter + per-session spawn cap (Worker tool)
# =========================================================================

SESSION_H = "sess-hardening"


@pytest.fixture
def spawn_harness(monkeypatch):
    """Registry snapshot + patched workspace plumbing (max-workers harness)."""
    from tools.workspace.worker_registry import WorkerRegistry

    registry = WorkerRegistry.get_instance()
    with registry._registry_lock:
        old_registry = dict(registry._worker_registry)
        registry._worker_registry.clear()

    monkeypatch.setattr(
        "tools.workspace.worker.resolve_workspace_id",
        lambda ws: "ws_hardening",
    )
    mock_dir = MagicMock()
    mock_file = MagicMock()
    mock_file.exists.return_value = True
    mock_dir.__truediv__.return_value = mock_file
    monkeypatch.setattr("tools.workspace.worker._workspace_dir", lambda ws: mock_dir)
    thread_cls = MagicMock()
    monkeypatch.setattr("tools.workspace.worker.WorkerThread", thread_cls)

    harness = SimpleNamespace(
        registry=registry,
        mock_dir=mock_dir,
        mock_file=mock_file,
        thread_cls=thread_cls,
    )

    def set_definitions(defs):
        mock_file.read_text.return_value = json.dumps(defs)

    harness.set_definitions = set_definitions
    harness.set_definitions([{"name": "hw1", "status": "ready", "tools": []}])

    yield harness

    with registry._registry_lock:
        registry._worker_registry.clear()
        registry._worker_registry.update(old_registry)


def _spawn_worker(
    harness,
    name="hw1",
    session=SESSION_H,
    agent_config=None,
    session_permissions=None,
    force=False,
) -> dict:
    tool = Worker(
        action="spawn",
        worker_name=name,
        session_id=session,
        workspace_path="/tmp/test_ws",
        agent_config=agent_config or {"provider": "openai", "model": "gpt-4o"},
        session_permissions=session_permissions,
        force=force,
    )
    return json.loads(tool.execute())


class TestSpawnResultVisibility:
    """Tools the session cannot support are filtered AND reported, never silent."""

    def test_unavailable_tool_filtered_and_reported(self, spawn_harness):
        spawn_harness.set_definitions([
            {
                "name": "hw1", "status": "ready",
                "tools": ["ReadFile", "DockerCodeRunner"],
            }
        ])
        result = _spawn_worker(
            spawn_harness, session_permissions={"filesystem": "read"}
        )
        assert result["spawned"] is True
        removed = result["removed_tools"]
        assert [r["tool"] for r in removed] == ["DockerCodeRunner"]
        assert "filesystem:write" in removed[0]["required"]
        assert "container:use" in removed[0]["required"]
        assert "not available in this session" in removed[0]["reason"]
        tool_classes = spawn_harness.thread_cls.call_args.kwargs["tool_classes"]
        assert "ReadFile" in tool_classes
        assert "DockerCodeRunner" not in tool_classes


class TestSpawnFilterParamsDependentTool:
    """A params-dependent tool survives while ANY of its operations is grantable.

    ``GitWriteTool.get_required_categories({})`` answers a params-less probe
    with the UNION of the three non-push git entries, and
    ``check_required_categories`` ANDs it -- so the spawn filter used to strip
    GitWriteTool from a ``write_on_feature_branch`` worker whose
    ``commit_all_branches`` entry is denied, including the feature-branch
    commit that session WAS granted.  The filter now asks
    ``get_required_category_variants()`` and removes a tool only when NO
    variant is grantable.  The per-call gate is untouched (the refusal in (c)
    is the SAME ``check_required_categories`` call the worker's ToolExecutor
    makes with the ACTUAL arguments, ``agent/core/tool_executor.py:817``).
    """

    @staticmethod
    def _effective(git, filesystem):
        """The gate-shaped effective profile (what a worker's session carries)."""
        from security.security_gate import get_effective_permissions
        from thoughtmachine.security import SessionPermissions
        from thoughtmachine.workspace_capabilities import WorkspaceCapabilities

        return get_effective_permissions(
            SessionPermissions(git=git, filesystem=filesystem),
            WorkspaceCapabilities(),
        )

    def _spawn_with_tools(self, harness, git, filesystem):
        harness.set_definitions([
            {"name": "hw1", "status": "ready", "tools": ["GitWriteTool"]}
        ])
        result = _spawn_worker(
            harness,
            session_permissions=dict(self._effective(git, filesystem)),
        )
        assert result.get("spawned") is True, result
        return result, harness.thread_cls.call_args.kwargs["tool_classes"]

    def test_wofb_session_keeps_git_write_tool(self, spawn_harness):
        """(a) write_on_feature_branch: commit_all_branches DENY, tool KEPT."""
        result, tool_classes = self._spawn_with_tools(
            spawn_harness, "write_on_feature_branch", "write"
        )
        assert "GitWriteTool" in tool_classes
        assert "GitWriteTool" not in [
            r["tool"] for r in result.get("removed_tools", [])
        ]

    def test_read_only_git_session_still_removes_git_write_tool(self, spawn_harness):
        """(b) git:read only (no write grain at all): STILL removed (fail-closed)."""
        result, tool_classes = self._spawn_with_tools(spawn_harness, "read", "read")
        # An EMPTIED map reaches the thread as ``None`` (worker_thread.py:10269),
        # so "no tool classes at all" and "GitWriteTool absent" are one fact.
        assert "GitWriteTool" not in (tool_classes or {})
        removed = result["removed_tools"]
        assert [r["tool"] for r in removed] == ["GitWriteTool"]
        assert "no operation is grantable" in removed[0]["reason"]
        assert removed[0]["required"] == [
            "git:commit_on_feature_branches", "filesystem:write",
            "git:commit_all_branches", "git:read", "network:use", "git:push",
        ]
        assert removed[0]["detail"]

    def test_wofb_session_per_call_gate_still_refuses_the_stronger_ops(self):
        """(c) the per-call gate is NOT weakened: commit allowed, push/branch_delete refused."""
        from security.security_gate import check_required_categories

        eff = dict(self._effective("write_on_feature_branch", "write"))

        def _gate(operation):
            return check_required_categories(
                required=_ProductionGitWriteTool.get_required_categories(
                    {"operation": operation}
                ),
                effective=dict(eff),
                tool_name="GitWriteTool",
                tool_args={"operation": operation},
                description="git write",
                is_worker_context=True,
            )

        ok, msg = _gate("commit")
        assert ok is True and msg == ""
        ok, msg = _gate("push")
        assert ok is False and "Tool requires git:push" in msg
        ok, msg = _gate("branch_delete")
        assert ok is False and "Tool requires git:commit_all_branches" in msg
        # ... and the in-tool re-check agrees, op by op.
        for operation, expected in (
            ("commit", True), ("stage", True), ("push", False),
            ("branch_delete", False), ("worktree_remove", False),
        ):
            tool = _ProductionGitWriteTool(
                operation=operation,
                file_path=["note.txt"],
                message="agent commit",
                effective_permissions=dict(eff),
            )
            assert tool._git_write_allowed() is expected, operation


class TestMaxWorkersCap:
    """Per-session live-worker cap: safe default 3, config key lowers/raises."""

    def _seed(self, harness, names, session=SESSION_H, alive=True):
        with harness.registry._registry_lock:
            for name in names:
                t = MagicMock()
                t.is_alive.return_value = alive
                t.status = "ready" if alive else "stopped"
                t._timeout_seconds = 30
                t._stop_event = threading.Event()

                # PHASE 2.1a: model BOTH verbs.  stop() DETACHES (thread parks:
                # alive, stop event clear, slot NOT freed); kill() TERMINATES
                # (is_alive() False).  is_alive() is what both the force path
                # and the cap counter consult, so the two MUST differ.
                def _detach(*_a, _t=t, **_k):
                    _t.status = "detached"
                    _t.is_alive.return_value = True

                def _kill(*_a, _t=t, **_k):
                    _t.status = "killed"
                    _t._stop_event.set()
                    _t.is_alive.return_value = False

                t.stop.side_effect = _detach
                t.kill.side_effect = _kill
                harness.registry._worker_registry[(session, name, 1, _WS)] = t

    def test_default_cap_refuses_sixth(self, spawn_harness):
        # The default cap is now 3, so the "sixth" spawn is really the 4th.
        spawn_harness.set_definitions([
            {"name": f"w{i}", "status": "ready", "tools": []} for i in range(1, 5)
        ])
        for i in range(1, 4):
            result = _spawn_worker(spawn_harness, f"w{i}")
            assert result.get("spawned"), f"spawn w{i} should succeed below cap: {result}"
        result = _spawn_worker(spawn_harness, "w4")
        assert "error" in result
        assert "limit" in result["error"].lower()
        assert result.get("max_workers") == 3
        assert result.get("live_workers") == 3
        # w1..w3 created threads; the refused w4 must NOT create a 4th.
        assert spawn_harness.thread_cls.call_count == 3

    def test_dead_workers_do_not_count_toward_cap(self, spawn_harness):
        spawn_harness.set_definitions([
            {"name": f"w{i}", "status": "ready", "tools": []} for i in range(1, 5)
        ])
        self._seed(spawn_harness, ["w1", "w2"], alive=True)
        self._seed(spawn_harness, ["w3"], alive=False)
        result = _spawn_worker(spawn_harness, "w4")
        assert result.get("spawned"), f"2 live < cap 3: {result}"

    def test_session_config_key_lowers_cap(self, spawn_harness):
        cfg = {
            "provider": "openai",
            "model": "gpt-4o",
            "session_config": {"max_workers": 2},
        }
        spawn_harness.set_definitions([
            {"name": f"w{i}", "status": "ready", "tools": []} for i in range(1, 4)
        ])
        assert _spawn_worker(spawn_harness, "w1", agent_config=cfg).get("spawned")
        assert _spawn_worker(spawn_harness, "w2", agent_config=cfg).get("spawned")
        result = _spawn_worker(spawn_harness, "w3", agent_config=cfg)
        assert "error" in result
        assert result.get("max_workers") == 2

    def test_force_replace_does_not_count_as_new_spawn(self, spawn_harness):
        spawn_harness.set_definitions([
            {"name": f"w{i}", "status": "ready", "tools": []} for i in range(1, 5)
        ])
        self._seed(spawn_harness, ["w1", "w2", "w3"])
        result = _spawn_worker(spawn_harness, "w3", force=True)
        assert result.get("spawned"), f"force-replace at cap: {result}"
        with spawn_harness.registry._registry_lock:
            live = []
            for key, t in spawn_harness.registry._worker_registry.items():
                # S2: keys are 4-tuples; ``key_parts`` is the one splitter.
                sid, name, _iid, _workspace_id = key_parts(key)
                if sid == SESSION_H and t.is_alive():
                    live.append((sid, name))
        assert len(live) == 3


# =========================================================================
# L. WorkerDefinition schema (worker config model)
# =========================================================================

class TestWorkerDefinitionSchema:
    """WorkerDefinition required fields, defaults and schema-file sync."""

    @pytest.fixture
    def valid_kwargs(self) -> dict:
        return {
            "name": "code-reviewer",
            "description": "Reviews pull requests for style and correctness.",
            "system_prompt": "You are a code reviewer. Be concise.\n",
            "tools": ["FileEditor", "GlobTool", "Respond"],
        }

    def test_worker_permissions_is_gone_from_the_schema(self, valid_kwargs):
        """``worker_permissions`` is GONE from the schema, not merely optional.

        INVERTED, not weakened: this test used to assert that the field was
        optional-but-present.  The fourth permission layer is DELETED, so
        workers inherit the session grant and a worker definition declares no
        permissions of its own: the property is gone from the model and from
        the schema, while legacy payloads still load and are discarded.
        """
        schema = WorkerDefinition.model_json_schema()
        required = set(schema.get("required", []))
        props = schema.get("properties", {})
        assert {"name", "description", "system_prompt", "tools"} <= required
        assert "worker_permissions" not in props
        assert "permission_footprint" not in props
        assert "timeout_seconds" not in required
        assert "temperature" not in required

    def test_critical_threshold_default(self, valid_kwargs):
        wd = WorkerDefinition(**valid_kwargs)
        assert wd.critical_threshold_tokens is None
        props = WorkerDefinition.model_json_schema()["properties"]["critical_threshold_tokens"]
        assert props.get("default") is None
        assert props.get("title") == "Critical Threshold Tokens"

    def test_temperature_defaults_none(self, valid_kwargs):
        assert WorkerDefinition(**valid_kwargs).temperature is None

    def test_schema_file_matches(self):
        schema_path = Path("resources/worker_definition_schema.json")
        assert schema_path.exists()
        on_disk = json.loads(schema_path.read_text())
        assert on_disk == WorkerDefinition.model_json_schema()

    def test_json_round_trip(self, valid_kwargs):
        kwargs = dict(valid_kwargs)
        kwargs["temperature"] = 0.7
        wd = WorkerDefinition(**kwargs)
        assert WorkerDefinition(**wd.model_dump()) == wd


# =========================================================================
# E. Permission defaults and round-trip (security model)
# =========================================================================

class TestPermissionDefaultsAndRoundTrip:
    """network defaults to 'banned'; default policy 'deny'; round-trips intact."""

    def test_default_network_is_banned(self):
        assert SessionPermissions().network == "banned"

    def test_explicit_network_write_overrides(self):
        assert SessionPermissions(network="write").network == "write"

    def test_default_policy_is_deny(self):
        assert get_default_security_config()["session_policy"]["default_policy"] == "deny"

    def test_merge_explicit_allow_survives(self):
        merged = merge_security_config({"session_policy": {"default_policy": "allow"}})
        assert merged["session_policy"]["default_policy"] == "allow"

    def test_custom_permissions_round_trip(self):
        cfg = AgentConfig()
        cfg.session_permissions = SessionPermissions(
            container=True, network=True, filesystem="write",
            mcp="connect", git="read", host_bash="ask",
        )
        sp2 = AgentConfig(**cfg.model_dump()).session_permissions
        # container is stored as its ENTRY MAP {use: policy}; the legacy bool
        # input above is still accepted (True -> {use: allow}).
        assert sp2.container == {"use": "allow"}
        assert sp2.network == "write"  # True coerces to 'write'
        assert sp2.filesystem == "write"
        assert sp2.mcp == "connect"
        assert sp2.git == "read"
        assert sp2.host_bash == {"level": "ask", "policy": "ask"}

    def test_restrictive_permissions_round_trip(self):
        cfg = AgentConfig()
        cfg.session_permissions = SessionPermissions(
            container=False, network=False, filesystem="read",
            mcp="banned", git="banned", host_bash="banned",
        )
        sp2 = AgentConfig(**cfg.model_dump()).session_permissions
        assert sp2.container == {"use": "deny"}
        assert sp2.network == "banned"  # False coerces to 'banned'
        assert sp2.filesystem == "read"

    def test_model_dump_json_serializable(self):
        cfg = AgentConfig()
        cfg.session_permissions = SessionPermissions(
            container=True, network=False, filesystem="write"
        )
        parsed = json.loads(json.dumps(cfg.model_dump()))
        assert parsed["session_permissions"]["container"] == {"use": "allow"}
        assert parsed["session_permissions"]["network"] == "banned"
        assert parsed["session_permissions"]["filesystem"] == "write"

    def test_exclude_api_key_keeps_permissions(self):
        cfg = AgentConfig()
        cfg.session_permissions = SessionPermissions(filesystem="write")
        d = cfg.model_dump(exclude={"api_key"})
        assert d["session_permissions"]["filesystem"] == "write"

    def test_file_io_round_trip(self, tmp_path):
        cfg = AgentConfig()
        cfg.session_permissions = SessionPermissions(
            container=True, network=True, filesystem="write",
            mcp="connect", git="read", host_bash="ask",
        )
        path = str(tmp_path / "config.json")
        save_config(cfg.model_dump(exclude={"api_key"}, exclude_none=True), path)
        cfg2 = AgentConfig(**load_config(path))
        sp = cfg2.session_permissions
        assert sp.container == {"use": "allow"}
        assert sp.network == "write"
        assert sp.filesystem == "write"
        assert sp.mcp == "connect"
        assert sp.git == "read"
        assert sp.host_bash == {"level": "ask", "policy": "ask"}

    def test_missing_permissions_backfilled_from_factory_defaults(self, tmp_path):
        cfg = AgentConfig()
        path = str(tmp_path / "config2.json")
        save_config(
            cfg.model_dump(exclude={"api_key", "session_permissions"}, exclude_none=True),
            path,
        )
        sp = AgentConfig(**load_config(path)).session_permissions
        assert sp.container == {"use": "allow"}
        assert sp.network == "write"
        assert sp.filesystem == "write"
        assert sp.git == "read"
        # The removed system/execution channels no longer exist; the canonical
        # mcp/host_bash channels are backfilled fail-closed from model defaults.
        assert sp.mcp == "banned"
        assert sp.host_bash == "banned"


# =========================================================================
# F. ToolExecutor enforcement (permission gate)
# =========================================================================

class TestToolExecutorEnforcement:
    """The ToolExecutor outer gate enforces session permissions."""

    def _executor(self, tool_classes, permissions):
        cfg = AgentConfig(session_permissions=permissions)
        return ToolExecutor(
            tool_classes=tool_classes,
            config=cfg,
            state=AgentState(config=cfg),
            logger=None,
            security_available=False,
            agent=None,
        )

    @staticmethod
    def _run(executor, tool_cls, args=None):
        # pydantic v2 models do not expose fields as class attributes, so use
        # the class name as the tool name (matches the stubs' `tool` values).
        return executor._execute_single_tool(
            tool_cls, args or {}, tool_cls.__name__, 0,
            lambda: False, lambda: None, lambda: 0,
        )

    def test_permissive_allows_write(self):
        """RISK-3 (new contract): an id-less executor MUST NOT grant from the
        in-memory ``session_permissions`` mirror.  A permissive mirror
        (filesystem='write') is no longer authoritative -> the write is DENIED.
        (Canonical disk-mode grant: tests/test_worker_disk_mode_inheritance.py.)"""
        executor = self._executor([FileWriteTool], SessionPermissions(filesystem="write"))
        result = self._run(executor, FileWriteTool)["result"]
        assert "Permission denied" in result, result
        assert "filesystem:write" in result, result

    def test_restrictive_denies_write(self):
        executor = self._executor([FileWriteTool], SessionPermissions(filesystem="read"))
        result = self._run(executor, FileWriteTool)["result"]
        assert "Permission denied" in result
        assert "filesystem:write" in result

    def test_multi_requirement_denied_if_one_missing(self):
        """RISK-3 (new contract): id-less -> fail-closed session, so the
        multi-requirement tool is denied on the FIRST category (container:true)
        rather than the mirror's missing 'network'.  (Disk-mode
        ceiling/missing-category contract: tests/test_security_gate_disk.py.)"""
        executor = self._executor(
            [MultiRequirementTool],
            SessionPermissions(container=True, network=False, filesystem="write"),
        )
        result = self._run(executor, MultiRequirementTool)["result"]
        assert "Permission denied" in result
        assert "container:true" in result

    def test_hot_swap_banned_to_read(self):
        """RISK-3 (new contract): an id-less executor reads NO canonical grant
        source, so hot-swapping ``config.session_permissions`` ('banned' ->
        'read') can never change the outcome -- the fail-closed denial holds
        before AND after the swap.  (The disk-mode revocation/hot-swap contract
        is pinned in tests/test_worker_disk_mode_inheritance.py.)"""
        cfg = AgentConfig(session_permissions=SessionPermissions(filesystem="banned"))
        executor = ToolExecutor(
            tool_classes=[FilePreviewTool], config=cfg, state=AgentState(config=cfg)
        )
        r1 = executor._execute_single_tool(
            FilePreviewTool, {"filename": "x.txt"}, "FilePreviewTool", 0,
            lambda: False, lambda: "", lambda: 0,
        )
        assert "Permission denied" in r1.get("result", "")

        cfg.session_permissions = SessionPermissions(filesystem="read")
        r2 = executor._execute_single_tool(
            FilePreviewTool, {"filename": "/nonexistent/file.txt"}, "FilePreviewTool", 0,
            lambda: False, lambda: "", lambda: 0,
        )
        # id-less: the widened mirror is NOT honoured -- still denied.
        assert "Permission denied" in r2.get("result", "")
        assert "filesystem:read" in r2.get("result", "")


class TestIdlessFailClosed:
    """RISK-3 pin: an id-less executor MUST NOT grant from the in-memory mirror.

    ``_execute_single_tool`` called WITHOUT a session_id/workspace_id has no
    on-disk authority to read, so the effective profile is the deny-all
    ``_DISK_FAIL_CLOSED_SESSION`` merged with the workspace capabilities.  An
    over-broad ``config.session_permissions`` mirror (container/network/full
    filesystem/git/mcp + host_bash allow) can therefore NEVER widen access.

    Reverting the id-less branch to the historical 2-arg merge
    ``get_effective_permissions(session_perms_obj, caps)`` makes this test RED:
    the mirror's ``container=True`` / ``filesystem='write'`` / ``git='write_on_feature_branch'``
    would grant both tools again.
    """

    def _executor(self, tool_classes, permissions):
        cfg = AgentConfig(session_permissions=permissions)
        return ToolExecutor(
            tool_classes=tool_classes,
            config=cfg,
            state=AgentState(config=cfg),
            logger=None,
            security_available=False,
            agent=None,
        )

    @staticmethod
    def _run(executor, tool_cls):
        return executor._execute_single_tool(
            tool_cls, {}, tool_cls.__name__, 0,
            lambda: False, lambda: None, lambda: 0,
        )

    def test_idless_overbroad_mirror_cannot_grant(self):
        """An all-permissive mirror is IGNORED: both tools are denied."""
        executor = self._executor(
            [FileWriteTool, GitReadTool],
            SessionPermissions(
                container=True, network=True, filesystem="write",
                mcp="full", git="write_on_feature_branch", host_bash="allow",
            ),
        )
        r_write = self._run(executor, FileWriteTool)["result"]
        assert "Permission denied" in r_write, r_write
        assert "filesystem:write" in r_write, r_write
        r_git = self._run(executor, GitReadTool)["result"]
        assert "Permission denied" in r_git, r_git
        assert "git:read" in r_git, r_git

    def test_idless_deny_is_fail_closed_all_banned(self):
        """Diagnostic: the id-less floor is the all-banned deny-all profile."""
        import agent.core.tool_executor as _te

        fc = _te._DISK_FAIL_CLOSED_SESSION
        assert fc is not None, "_DISK_FAIL_CLOSED_SESSION not imported"
        assert fc.container == {"use": "deny"}
        assert fc.network == "banned"
        assert fc.filesystem == "banned"
        assert fc.git == "banned"
        assert fc.mcp == "banned"
        assert fc.host_bash == "banned"

    def test_unresolved_workspace_id_message_names_fail_closed(self, monkeypatch):
        """A configured-but-unresolvable workspace_path is NAMED fail-closed.

        With a workspace_path set but no resolvable workspace id, a tool that
        declares required categories is DENIED -- and the message the caller
        receives NAMES the fail-closed outcome ("could not resolve
        workspace_id" + "fail-closed") rather than silently falling back to
        (permissive) default capabilities.  Dropping the wording -> RED.
        """
        import agent.core.tool_executor as _te

        monkeypatch.setattr(_te, "resolve_workspace_id", lambda p: None)
        executor = self._executor(
            [FileWriteTool], SessionPermissions(filesystem="write")
        )
        executor.config.workspace_path = "/tmp/unresolvable-ws"
        result = self._run(executor, FileWriteTool)["result"]
        # Explicit: the message NAMES its OWN cause (the unresolvable
        # workspace_id) -- an exact-match pin so a generic or mis-attributed
        # fail-closed reason cannot satisfy it.
        assert "could not resolve workspace_id" in result, result
        assert "fail-closed" in result, result
        assert result == (
            "DENIED: could not resolve workspace_id for workspace_path=/tmp/"
            "unresolvable-ws; tool execution denied (fail-closed). No workspace "
            "id resolved from the explicit workspace_id argument, the persisted "
            "session record, or the configured workspace_path."
        ), result

    @staticmethod
    def _run_calls(executor, tool_cls, session_id="", workspace_id=""):
        """Drive the PUBLIC entry point ``execute_tool_calls`` (where the
        id-less entry observation lives) and return the first tool result."""
        tool_calls = [
            {"id": "tc-1", "function": {"name": tool_cls.__name__, "arguments": "{}"}}
        ]
        executed, _final, _respond, _summary, _keep = executor.execute_tool_calls(
            tool_calls,
            add_to_conversation_func=lambda _m: None,
            session_id=session_id,
            workspace_id=workspace_id,
        )
        return executed[0]["result"]

    def test_idless_entry_trips_observation_and_stays_denied(self, caplog):
        """Entering ``execute_tool_calls`` with NO session/workspace id emits a
        WARNING (identity-missing + fail-closed consequence) AND the
        category-gated call is still DENIED.  Removing the observation -> RED."""
        executor = self._executor([FileWriteTool], SessionPermissions(filesystem="write"))
        with caplog.at_level(logging.WARNING, logger="agent.core.tool_executor"):
            result = self._run_calls(executor, FileWriteTool)
        warnings = [
            r for r in caplog.records
            if r.name == "agent.core.tool_executor" and r.levelno == logging.WARNING
        ]
        # (a) the observation fired, naming the missing-identity fact ...
        assert warnings, caplog.text
        assert any("NO session identity" in r.getMessage() for r in warnings), caplog.text
        assert any("NO workspace identity" in r.getMessage() for r in warnings), caplog.text
        # ... AND the fail-closed consequence.
        assert any("fail-closed" in r.getMessage() for r in warnings), caplog.text
        assert any("DENIED" in r.getMessage() for r in warnings), caplog.text
        # (b) behaviour unchanged: the call is still denied fail-closed.
        assert "Permission denied" in result, result
        assert "filesystem:write" in result, result

    def test_identified_entry_does_not_trip_observation(self, caplog):
        """Entering with BOTH a session id and a workspace id does NOT warn.
        Broadening the guard to fire always -> RED."""
        executor = self._executor([FileWriteTool], SessionPermissions(filesystem="write"))
        with caplog.at_level(logging.WARNING, logger="agent.core.tool_executor"):
            self._run_calls(
                executor, FileWriteTool, session_id="sess-1", workspace_id="ws-1"
            )
        assert not [
            r for r in caplog.records
            if r.name == "agent.core.tool_executor" and r.levelno == logging.WARNING
        ], caplog.text


# =========================================================================
# G. Ask permission flow (defer to the outer gate / cancel = deny)
# =========================================================================

class FakeConfigWithPermissions:
    workspace_path = None
    tool_output_token_limit = None

    def __init__(self, permissions):
        self.session_permissions = permissions


class FakeState:
    security_config = None


@pytest.fixture
def clean_prompts():
    """Reset the prompt machinery so ask-flow tests never leak pending state."""
    yield
    _prompt_cancelled.clear()
    with _pending_requests_lock:
        _pending_security_requests.clear()


class TestAskPermissionFlow:
    """'ask' git + git:write tool -> prompt flow; approve/deny/cancel contracts."""

    def _make_executor(self, tool_classes, permissions=None):
        return ToolExecutor(
            tool_classes=tool_classes,
            config=FakeConfigWithPermissions(permissions),
            state=FakeState(),
            logger=None,
            security_available=False,
            agent=None,
        )

    def test_ask_approve_runs(self, clean_prompts):
        """RISK-3 (new contract): an id-less executor has no on-disk
        authority to read, so it never reaches the interactive ask flow --
        the deny-all floor denies the git:write tool synchronously and leaves
        NO pending prompt to approve.  (Canonical disk-mode ask coverage now
        lives in tests/test_worker_disk_mode_inheritance.py
        ::test_main_agent_ask_prompts_via_event_bus.)"""
        perms = SessionPermissions(git="ask")
        executor = self._make_executor([GitWriteTool], permissions=perms)
        result = executor._execute_single_tool(
            GitWriteTool, {}, "GitWriteTool", 0,
            lambda: False, lambda: None, lambda: 0,
        )
        assert "Permission denied" in result["result"], result
        with _pending_requests_lock:
            assert len(_pending_security_requests) == 0

    def test_ask_deny_blocks(self, clean_prompts):
        """RISK-3 (new contract): id-less -> fail-closed denial, synchronously;
        no prompt is ever registered (nothing to deny)."""
        perms = SessionPermissions(git="ask")
        executor = self._make_executor([GitWriteTool], permissions=perms)
        result = executor._execute_single_tool(
            GitWriteTool, {}, "GitWriteTool", 0,
            lambda: False, lambda: None, lambda: 0,
        )
        assert "Permission denied" in result["result"], result
        with _pending_requests_lock:
            assert len(_pending_security_requests) == 0

    def test_ask_read_bypasses_prompt(self, clean_prompts):
        """RISK-3 (new contract): id-less -> fail-closed denial even for a
        git:read tool under a git='ask' mirror; no prompt is registered."""
        perms = SessionPermissions(git="ask")
        executor = self._make_executor([GitReadTool], permissions=perms)
        result = executor._execute_single_tool(
            GitReadTool, {}, "GitReadTool", 0,
            lambda: False, lambda: None, lambda: 0,
        )
        assert "Permission denied" in result["result"], result
        assert "git:read" in result["result"], result
        with _pending_requests_lock:
            assert len(_pending_security_requests) == 0

    def test_resolve_places_response_on_queue(self, clean_prompts):
        q = queue.Queue()
        request_id = "hardening-req-1"
        with _pending_requests_lock:
            _pending_security_requests[request_id] = q
        resolve_security_prompt(request_id, approved=True)
        assert q.get(timeout=1) == {"approved": True, "remember": False}
        with _pending_requests_lock:
            assert request_id not in _pending_security_requests

    def test_resolve_with_remember(self, clean_prompts):
        q = queue.Queue()
        request_id = "hardening-req-2"
        with _pending_requests_lock:
            _pending_security_requests[request_id] = q
        resolve_security_prompt(request_id, approved=False, remember=True)
        assert q.get(timeout=1) == {"approved": False, "remember": True}

    def test_resolve_unknown_id_no_raise(self):
        resolve_security_prompt("hardening-nonexistent", approved=True)

    def test_cancel_sets_event_and_clears_pending(self, clean_prompts):
        _prompt_cancelled.clear()
        q1 = queue.Queue()
        with _pending_requests_lock:
            _pending_security_requests["hardening-req-3"] = q1
        cancel_pending_prompts()
        assert _prompt_cancelled.is_set()
        with _pending_requests_lock:
            assert len(_pending_security_requests) == 0

    def test_cancel_twice_is_idempotent(self, clean_prompts):
        _prompt_cancelled.clear()
        cancel_pending_prompts()
        cancel_pending_prompts()
        assert _prompt_cancelled.is_set()

    def test_thread_exits_with_denial_on_cancel(self, monkeypatch, clean_prompts):
        """Cancel means deny, through the REAL prompt-resolution flow."""
        monkeypatch.setattr(_security_module, "global_event_bus", EventBus())
        monkeypatch.setattr(_security_module, "EVENT_SYSTEM_AVAILABLE", True)
        monkeypatch.setattr(_security_module, "create_event", _create_event)

        _prompt_cancelled.clear()
        result = {"approved": None}

        def waiter():
            config = get_default_security_config()
            config["session_policy"]["tool_overrides"] = {"TestTool": "ask"}
            try:
                result["approved"] = is_allowed(
                    agent_id="test-agent",
                    tool_name="TestTool",
                    security_config=config,
                )
            except Exception as e:  # pragma: no cover - diagnostic only
                result["exception"] = e

        t = threading.Thread(target=waiter, daemon=True)
        t.start()

        deadline = time.monotonic() + 5.0
        pending = 0
        while time.monotonic() < deadline:
            with _pending_requests_lock:
                pending = len(_pending_security_requests)
            if pending:
                break
            time.sleep(0.02)
        assert pending > 0, "Security prompt was never registered as pending"

        cancel_pending_prompts()
        t.join(timeout=5.0)
        assert not t.is_alive(), "Waiter thread did not exit"
        assert result.get("approved") is False, f"Expected denial on cancel, got {result}"


# =========================================================================
# H. Permission routing: 'ask' defers, 'banned' denies (fail-closed)
# =========================================================================

class FakeSandboxExecution:
    """Drop-in SandboxedExecution: non-None required_category raises PermissionError."""

    instances = []

    def __init__(self, *args, **kwargs):
        self.init_kwargs = kwargs
        self.calls = []
        FakeSandboxExecution.instances.append(self)

    def run(self, command, **kwargs):
        self.calls.append((command, kwargs))
        if kwargs.get("required_category") is not None:
            raise PermissionError(
                f"Permission denied: requires {kwargs['required_category']}, "
                f"but session allows git:read"
            )
        return SimpleNamespace(returncode=0, stdout="ok", stderr="")


class FakeManager:
    """Resource-container stand-in recording exec() invocations."""

    def __init__(self):
        self.calls = []

    def exec(self, command, **kwargs):
        self.calls.append((command, kwargs))
        return {"exit_code": 0, "stdout": "ok", "stderr": ""}


@pytest.fixture
def fake_sandbox(monkeypatch):
    FakeSandboxExecution.instances = []
    monkeypatch.setattr(
        "tools.git_info_tool.SandboxedExecution", FakeSandboxExecution
    )
    return FakeSandboxExecution


# Workspace the execute()-path helper binds so the workspace ceiling admits
# host git; its ``allow_host_resources`` config is provisioned by the autouse
# ``_allow_host_resources_gate`` fixture below (mirrors
# tests/security/test_git_info_tool_operations.py).
HOST_TEST_WS = "host-test-ws"


@pytest.fixture(autouse=True)
def _allow_host_resources_gate(tmp_path, monkeypatch):
    """Provision an ``allow_host_resources`` config for ``HOST_TEST_WS``.

    Host-side git is fail-CLOSED on an unbound workspace id: with no workspace
    id there is no ``allow_host_resources`` ceiling to resolve, so the host path
    is denied.  The execute()-path helper (``_git_tool``) binds ``HOST_TEST_WS``
    so the network/git 'ask' defers-gate routing stays exercisable; this fixture
    gives that workspace an ``allow_host_resources: true`` config.
    """
    vault = tmp_path / "_host_gate_vault"
    cfg_dir = vault / "workspaces" / HOST_TEST_WS
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.json").write_text(
        json.dumps({"allow_host_resources": True}), encoding="utf-8"
    )
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(vault))


def _git_tool(operation, session_perms=None, effective_perms=None, **kwargs):
    tool_cls = (
        _ProductionGitWriteTool
        if operation in ("commit", "init", "clone", "branch_create", "checkout", "stage", "unstage")
        else GitInfoTool
    )
    tool = tool_cls(
        operation=operation,
        session_permissions=session_perms,
        effective_permissions=effective_perms,
        **kwargs,
    )
    # Bind an allowing workspace so the ``execute()`` host path (which now
    # fail-CLOSES on an unbound workspace id) admits git; the autouse
    # ``_allow_host_resources_gate`` fixture provisions its config.
    object.__setattr__(tool, "_resolved_workspace_id", HOST_TEST_WS)
    return tool


class TestPermissionRouting:
    """'ask' defers to the outer gate; 'banned' denies inside the tool."""

    def test_host_ask_commit_defers_gate(self, tmp_path, fake_sandbox):
        tool = _git_tool("commit", {"git": "ask"}, {"git": "ask"})
        result = tool._exec_host_raw(tmp_path, ["commit", "-m", "x"])
        assert result == (0, "ok", "")
        inst = fake_sandbox.instances[0]
        command, kwargs = inst.calls[0]
        assert command[0] == "git"
        assert "commit" in command
        assert "--no-verify" in command
        assert kwargs["required_category"] is None

    def test_host_banned_commit_denied(self, tmp_path, fake_sandbox):
        tool = _git_tool("commit", {"git": "banned"}, {"git": "banned"})
        with pytest.raises(PermissionError):
            tool._exec_host_raw(tmp_path, ["commit", "-m", "x"])
        inst = fake_sandbox.instances[0]
        assert inst.calls[0][1]["required_category"] == "git:write"

    def _container_tool(self, session_perms, effective_perms, tmp_path, manager):
        tool = _git_tool("commit", session_perms, effective_perms)
        object.__setattr__(tool, "_resolved_workspace_path", str(tmp_path))
        object.__setattr__(tool, "_resolved_workspace_id", "test-ws")
        object.__setattr__(tool, "_ensure_resource_container", lambda: manager)
        return tool

    def test_container_ask_commit_defers_gate(self, tmp_path):
        manager = FakeManager()
        tool = self._container_tool({"git": "ask"}, {"git": "ask"}, tmp_path, manager)
        result = tool._exec_container_raw(tmp_path, ["commit", "-m", "x"])
        assert result == (0, "ok", "")
        assert len(manager.calls) == 1
        command, _kwargs = manager.calls[0]
        assert command == [
            "git", "-c", "core.autocrlf=input", "-c", "core.eol=lf", "-c", "core.hooksPath=/workspace/.githooks", "commit", "-m", "x",
        ]

    def test_container_banned_commit_denied(self, tmp_path):
        manager = FakeManager()
        tool = self._container_tool({"git": "banned"}, {"git": "banned"}, tmp_path, manager)
        with pytest.raises(PermissionError):
            tool._exec_container_raw(tmp_path, ["commit", "-m", "x"])
        assert manager.calls == []

    def test_network_ask_defers_gate(self):
        tool = _git_tool(
            "remote",
            {"network": "ask", "git": "ask"},
            {"network": "ask", "git": "ask"},
        )
        result = tool.execute()
        assert "Atomic permission check failed" not in result

    def test_network_banned_still_served(self):
        # ``remote`` needs only git:read; the network:outbound atomic re-check
        # was removed, so a banned network grain must NOT block the read.
        tool = _git_tool(
            "remote",
            {"network": "banned", "git": "read"},
            {"network": "banned", "git": "read"},
        )
        result = tool.execute()
        assert "Atomic permission check failed" not in result

    def test_network_missing_still_served(self):
        tool = _git_tool("remote", {"git": "read"}, None)
        result = tool.execute()
        assert "Atomic permission check failed" not in result

    def test_clone_ask_network_defers_gate(self):
        tool = _git_tool(
            "clone",
            {"network": "ask", "git": "ask"},
            {"network": "ask", "git": "ask"},
            clone_url="https://example.com/repo.git",
        )
        result = tool.execute()
        assert "Atomic permission check failed" not in result


# =========================================================================
# I. Bridge apply_config / save / load round-trip
# =========================================================================

class TestBridgePermissionSync:
    """Bridge ignores payload grants; canonical sidecar grants survive save/load."""

    @pytest.fixture
    def temp_store(self, tmp_path):
        return FileSystemSessionStore(
            sessions_dir=str(tmp_path / "sessions"),
            state_dir=str(tmp_path / "state"),
        )

    def test_apply_config_ignores_custom_permissions(self, temp_store, caplog):
        bridge = WebAgentBridge(event_callback=lambda e: None, session_store=temp_store)
        with caplog.at_level(logging.WARNING, logger="web_ui.backend.config_manager"):
            result = bridge.apply_config({"session_permissions": {"filesystem": "banned"}})
        assert "config" in result and "merged_config" in result
        # P1: the payload grant is IGNORED — the canonical grant store is the
        # session permission sidecar, so 'banned' never lands on the bridge.
        config = bridge.get_config()
        assert config is not None
        assert (config.get("session_permissions") or {}).get("filesystem") != "banned", config
        assert any(
            "session_permissions" in r.getMessage() for r in caplog.records
        ), caplog.records

    def test_payload_grant_is_not_persisted_into_session_metadata(self, temp_store):
        bridge = WebAgentBridge(event_callback=lambda e: None, session_store=temp_store)
        bridge.apply_config({"session_permissions": {"filesystem": "banned"}})
        saved = bridge.save_session()
        assert saved is not None
        session_id = saved.session_id

        path = temp_store._find_session_path(session_id)
        assert path is not None, "session file not found on disk"
        with open(path, "r") as f:
            raw = json.load(f)
        cfg_disk = raw.get("metadata", {}).get("session_config", {})
        # P2: the session record is not a grants holder — the payload grant was
        # STRIPPED before persisting, so it never lands in the session metadata.
        assert "session_permissions" not in cfg_disk, cfg_disk
        assert cfg_disk.get("session_permissions") != {"filesystem": "banned"}

        bridge2 = WebAgentBridge(event_callback=lambda e: None, session_store=temp_store)
        assert bridge2.load_session(session_id)
        config = bridge2.get_config()
        assert config is not None
        # The reloaded bridge must not resurrect the ignored grant from metadata.
        assert (config.get("session_permissions") or {}).get("filesystem") != "banned", config

    def test_roundtrip_preserves_canonical_grant(self, temp_store, tmp_path, monkeypatch):
        from web_ui.backend.config_manager import frontend_config_from_bridge
        from thoughtmachine.permission_store import write_session_permissions
        from thoughtmachine.vault import vault_root

        # Explicit hermetic binding: pin the vault root to a per-test tmp dir so
        # this round-trip never touches the real ~/.thoughtmachine vault and does
        # not depend on an unrelated autouse fixture for isolation.
        monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(tmp_path / "_d3_roundtrip_vault"))

        ws = "ws-d3-roundtrip"
        vroot = vault_root()
        cfg_dir = vroot / "workspaces" / ws
        cfg_dir.mkdir(parents=True, exist_ok=True)
        (cfg_dir / "config.json").write_text(
            json.dumps({"permissions": {"filesystem": "write"}}), encoding="utf-8"
        )

        bridge = WebAgentBridge(event_callback=lambda e: None, session_store=temp_store)
        bridge._workspace_id = ws
        saved = bridge.save_session()
        assert saved is not None
        session_id = saved.session_id

        # The CANONICAL grants writer: the session permission sidecar (P1).
        write_session_permissions(vroot, ws, session_id, {"filesystem": "write"})

        bridge2 = WebAgentBridge(event_callback=lambda e: None, session_store=temp_store)
        bridge2._workspace_id = ws
        assert bridge2.load_session(session_id)
        # The reloaded bridge's CANONICAL config projection (gate disk mode:
        # sidecar grants capped by the workspace ceiling) reports the grant --
        # the round-trip PRESERVES the canonical sidecar grant.
        proj = frontend_config_from_bridge(bridge2)
        perms = proj.get("session_permissions") or {}
        # The canonical projection is the COMPLETE entry map, capped by the
        # workspace ceiling (config.json filesystem='write' allows the entry).
        assert perms.get("filesystem") == {"read": "allow", "write": "allow"}, proj


# =========================================================================
# J. Global-defaults worker config (allowlist persistence + fallbacks)
# =========================================================================

class TestGlobalDefaultsWorkerConfig:
    """Only the six allowlist keys persist; absent keys fall back."""

    def test_allowlist_only_keys_persisted(self, hermetic_vault):
        import web_ui.backend.server as server_mod

        sentinel = {"sentinel": True}
        agent_cfg = hermetic_vault / "agent_config.json"
        agent_cfg.write_text(json.dumps(sentinel))

        payload = {
            "provider_id": "p1",
            "model": "m1",
            "base_url": "http://localhost:11434/v1",
            "temperature": 0.4,
            "max_turns": 5,
            "system_prompt": "sys prompt",
            "workspace_path": "/some/workspace",
            "workspace_id": "ws_1",
            "mode": "agent",
        }
        saved_path = server_mod.save_global_defaults(payload)

        assert json.loads(agent_cfg.read_text()) == sentinel
        assert saved_path == hermetic_vault / "user" / "defaults.json"

        defaults = json.loads((hermetic_vault / "user" / "defaults.json").read_text())
        assert defaults["provider_id"] == "p1"
        assert defaults["model"] == "m1"
        assert defaults["base_url"] == "http://localhost:11434/v1"
        assert defaults["temperature"] == 0.4
        assert defaults["max_turns"] == 5
        assert defaults["system_prompt"] == "sys prompt"
        assert "workspace_path" not in defaults
        assert "workspace_id" not in defaults
        assert "mode" not in defaults

    def test_absent_keys_fall_back(self, hermetic_vault):
        """Empty defaults.json -> constructor fallbacks, no system_prompt key."""
        from web_ui.backend.config_manager import ConfigManager
        from web_ui.backend.session_manager import SessionManager

        store = FileSystemSessionStore(
            sessions_dir=tempfile.mkdtemp(prefix="test_worker_hardening_")
        )
        manager = SessionManager(session_store=store, config_manager=ConfigManager())
        session_id, _ = manager.create_session(mode="custom")
        loaded = store.load_session(session_id)
        assert loaded is not None
        cfg = loaded.metadata["session_config"]
        assert cfg["max_turns"] == 100
        assert cfg["temperature"] == 0.7
        # provider/model always resolve to a usable pair (hardcoded fallback
        # when the saved defaults are empty).
        assert cfg["provider_id"] == "v4_flash"
        assert cfg["model"] == "deepseek-v4-flash"
        assert cfg["base_url"] == ""
        assert "system_prompt" not in cfg
