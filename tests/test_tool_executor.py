"""
Tests for tool_executor.py — permission gate integration tests.

Covers:
  - Integration with ToolExecutor._execute_single_tool
  - Empty required_categories passes
  - Denied categories produce the right error message
"""

import json
import logging
import os
from datetime import datetime, timedelta
from typing import ClassVar, List
from unittest.mock import MagicMock

import pytest

from agent.core.state import RESTRICTION_RULES, AgentState, RestrictionRule
from agent.core.tool_executor import (
    DEFAULT_SESSION_PERMISSIONS,
    TOOL_REFUSAL_LOGGER_NAME,
    ToolExecutor,
)
from tools.base import ToolBase
from tools.respond import Respond
from agent.logging import lifecycle


# ---------------------------------------------------------------------------
# Stub tools for testing
# ---------------------------------------------------------------------------

class PermissiveTool(ToolBase):
    """A tool that requires no special permissions."""
    tool: str = "PermissiveTool"
    required_categories: ClassVar[List[str]] = []

    def execute(self) -> str:
        return "OK"


class ContainerTool(ToolBase):
    """A tool that requires container access."""
    tool: str = "ContainerTool"
    required_categories: ClassVar[List[str]] = ["container:use"]

    def execute(self) -> str:
        return "Container OK"


class NetworkAndFilesystemTool(ToolBase):
    """A tool that requires both network:use and filesystem:write."""
    tool: str = "NetworkAndFilesystemTool"
    required_categories: ClassVar[List[str]] = ["network:use", "filesystem:write"]

    def execute(self) -> str:
        return "Network + FS OK"


# ---------------------------------------------------------------------------
# Integration with ToolExecutor._execute_single_tool
# ---------------------------------------------------------------------------

class FakeConfig:
    """Minimal config stub for ToolExecutor."""
    workspace_path = None
    tool_output_token_limit = None

    def __init__(self, permissions=None):
        self.session_permissions = permissions


class FakeState:
    """Minimal state stub."""
    security_config = None


class TestToolExecutorPermissions:
    """Integration tests: ToolExecutor rejects/accepts tools based on categories."""

    def _make_executor(self, tool_classes, permissions=None):
        # The permissions MUST be wired into the executor's config so the
        # gate reads config.session_permissions (tool_executor.py:253-257).
        return ToolExecutor(
            tool_classes=tool_classes,
            config=FakeConfig(permissions),
            state=FakeState(),
            logger=None,
            security_available=False,
            agent=None,
        )

    def test_permissive_tool_runs(self):
        executor = self._make_executor([PermissiveTool])
        result = executor._execute_single_tool(
            PermissiveTool, {}, "PermissiveTool", 0,
            lambda: False, lambda: None, lambda: 0
        )
        assert result["result"] == "OK"
        assert result["tool_type"] == "normal"

    def test_container_tool_denied(self):
        executor = self._make_executor([ContainerTool], permissions=SessionPermissions(container=False))
        result = executor._execute_single_tool(
            ContainerTool, {}, "ContainerTool", 0,
            lambda: False, lambda: None, lambda: 0
        )
        assert "Permission denied" in result["result"]
        assert "container:use" in result["result"]
        assert result["tool_type"] == "normal"

    def test_multiple_requirements(self):
        # Explicit restrictive profile: both network:use and filesystem:write denied
        executor = self._make_executor(
            [NetworkAndFilesystemTool],
            permissions=SessionPermissions(network=False, filesystem="read"),
        )
        result = executor._execute_single_tool(
            NetworkAndFilesystemTool, {}, "NetworkAndFilesystemTool", 0,
            lambda: False, lambda: None, lambda: 0
        )
        # Both network:use and filesystem:write are denied in default profile
        assert "Permission denied" in result["result"]
        assert result["tool_type"] == "normal"

    def test_respects_custom_permissions_via_check_permissions(self):
        """If we monkey-patch _check_permissions, the executor still works.
        This tests the integration point. We use the ToolExecutor with a tool
        that requires nothing and verify it passes through even under a
        restrictive explicit profile."""
        executor = self._make_executor([PermissiveTool], permissions=SessionPermissions(filesystem="read"))
        result = executor._execute_single_tool(
            PermissiveTool, {}, "PermissiveTool", 0,
            lambda: False, lambda: None, lambda: 0
        )
        assert result["result"] == "OK"

    def test_error_returned_as_normal_tool_type(self):
        """Permission errors must be returned with tool_type='normal' so the LLM
        sees them as ordinary tool failures."""
        executor = self._make_executor([ContainerTool], permissions=SessionPermissions(container=False))
        result = executor._execute_single_tool(
            ContainerTool, {}, "ContainerTool", 0,
            lambda: False, lambda: None, lambda: 0
        )
        assert result["tool_type"] == "normal"
        # Actual executor-path message (verified at runtime in the container):
        # 'Permission denied: Tool requires container:use, container:use refused
        #  by the workspace ceiling (container is not allowed in this workspace).'
        assert result["result"].startswith("Permission denied: Tool requires container:use")


# ---------------------------------------------------------------------------
# workspace_path is an infrastructure field: the executor config always wins
# ---------------------------------------------------------------------------

class _WorkspaceEchoTool(ToolBase):
    """Echoes the workspace_path it was instantiated with."""
    tool: str = "WorkspaceEchoTool"
    required_categories: ClassVar[List[str]] = []

    def execute(self) -> str:
        return self.workspace_path or "<none>"


class TestWorkspacePathInjection:
    """A caller-supplied workspace_path must never win over the config."""

    def _make_executor(self, workspace_path):
        config = FakeConfig(None)
        config.workspace_path = workspace_path
        return ToolExecutor(
            tool_classes=[_WorkspaceEchoTool],
            config=config,
            state=FakeState(),
            logger=None,
            security_available=False,
            agent=None,
        )

    @pytest.mark.parametrize(
        "configured, expected",
        [("/tmp/real", "/tmp/real"), (None, "<none>")],
    )
    def test_executor_overwrites_caller_workspace_path(self, configured, expected):
        # The caller (LLM) asks for '/' in both cases; the executor config wins,
        # including when it is unset -- then the tool must see no workspace, not
        # the caller's arbitrary path.
        executor = self._make_executor(configured)
        result = executor._execute_single_tool(
            _WorkspaceEchoTool,
            {"workspace_path": "/"},
            "WorkspaceEchoTool",
            0,
            lambda: False,
            lambda: None,
            lambda: 0,
        )
        assert result["result"] == expected


# ---------------------------------------------------------------------------
# Dynamic category resolution (get_required_categories with params)
# ---------------------------------------------------------------------------

class StubFileEditor(ToolBase):
    """A FileEditor-like tool with operation-level categories."""
    tool: str = "StubFileEditor"
    required_categories: ClassVar[List[str]] = ["filesystem:write"]

    @classmethod
    def get_required_categories(cls, params: dict | None = None) -> list[str]:
        if params and params.get("operation") in ("read", "grep"):
            return ["filesystem:read"]
        return ["filesystem:write"]

    def execute(self) -> str:
        return "OK"


class StubRespondTool(ToolBase):
    """A Respond-like tool with dynamic categories based on report_body."""
    tool: str = "StubRespondTool"
    required_categories: ClassVar[List[str]] = []

    @classmethod
    def get_required_categories(cls, params: dict | None = None) -> list[str]:
        if params and params.get("report_body"):
            return ["filesystem:write"]
        return []

    def execute(self) -> str:
        return "OK"


class TestDynamicCategories:
    """Tests for get_required_categories with parameter-level granularity."""

    def test_file_editor_read_operation(self):
        """Reading a file only requires filesystem:read."""
        cats = StubFileEditor.get_required_categories({"operation": "read"})
        assert cats == ["filesystem:read"]

    def test_file_editor_write_operation(self):
        """Writing a file requires filesystem:write."""
        cats = StubFileEditor.get_required_categories({"operation": "write"})
        assert cats == ["filesystem:write"]

    def test_respond_without_report_body(self):
        """Normal respond doesn't require filesystem access."""
        cats = StubRespondTool.get_required_categories({})
        assert cats == []

    def test_respond_with_report_body(self):
        """Respond with a report body requires filesystem:write."""
        cats = StubRespondTool.get_required_categories({"report_body": "Hello"})
        assert cats == ["filesystem:write"]

    def test_static_fallback(self):
        """A tool without get_required_categories override uses the ClassVar."""
        cats = PermissiveTool.get_required_categories({})
        assert cats == []

    def test_no_params_fallback(self):
        """get_required_categories called without params uses ClassVar."""
        cats = StubFileEditor.get_required_categories()
        assert cats == ["filesystem:write"]


# ---------------------------------------------------------------------------
# Integration: ToolExecutor with custom SessionPermissions via config
# ---------------------------------------------------------------------------

from thoughtmachine.security import SessionPermissions



class FakeConfigWithPermissions:
    """Config stub with a SessionPermissions model."""
    workspace_path = None
    tool_output_token_limit = None

    def __init__(self, permissions: SessionPermissions | None = None):
        self.session_permissions = permissions


class TestToolExecutorCustomPermissions:
    """Integration tests: ToolExecutor respects custom session permissions."""

    def _make_executor(self, tool_classes, permissions=None):
        return ToolExecutor(
            tool_classes=tool_classes,
            config=FakeConfigWithPermissions(permissions),
            state=FakeState(),
            logger=None,
            security_available=False,
            agent=None,
        )

    def test_container_tool_allowed_with_custom_config(self):
        """RISK-3 (new contract): an id-less executor (no session_id /
        workspace_id) MUST NOT grant from the in-memory mirror.  A permissive
        mirror (container=True) is no longer authoritative -> the container
        tool is DENIED.  (Canonical disk-mode grant lives in
        tests/test_worker_disk_mode_inheritance.py.)"""
        perms = SessionPermissions(container=True)
        executor = self._make_executor([ContainerTool], permissions=perms)
        result = executor._execute_single_tool(
            ContainerTool, {}, "ContainerTool", 0,
            lambda: False, lambda: None, lambda: 0
        )
        assert "Permission denied" in result["result"], result
        assert "container:use" in result["result"], result

    def test_container_tool_denied_with_explicit_false(self):
        """Container tool denied when config has container=False."""
        perms = SessionPermissions(container=False)
        executor = self._make_executor([ContainerTool], permissions=perms)
        result = executor._execute_single_tool(
            ContainerTool, {}, "ContainerTool", 0,
            lambda: False, lambda: None, lambda: 0
        )
        assert "Permission denied" in result["result"]
        assert "container:use" in result["result"]

    def test_mixed_allowed_and_denied(self):
        """Multiple requirements: allow container but deny network."""
        perms = SessionPermissions(container=True, network=False)
        executor = self._make_executor([NetworkAndFilesystemTool], permissions=perms)
        result = executor._execute_single_tool(
            NetworkAndFilesystemTool, {}, "NetworkAndFilesystemTool", 0,
            lambda: False, lambda: None, lambda: 0
        )
        # network:use is denied, filesystem:write is denied
        assert "Permission denied" in result["result"]

    def test_all_categories_allowed(self):
        """RISK-3 (new contract): a maximally permissive id-less mirror is
        IGNORED -- the deny-all floor denies the network:use requirement.
        (Disk-mode ceiling/missing-category contract: tests/test_security_gate_disk.py.)"""
        perms = SessionPermissions(
            container=True, network=True,
            filesystem="write", system="full", execution="full"
        )
        executor = self._make_executor([NetworkAndFilesystemTool], permissions=perms)
        result = executor._execute_single_tool(
            NetworkAndFilesystemTool, {}, "NetworkAndFilesystemTool", 0,
            lambda: False, lambda: None, lambda: 0
        )
        assert "Permission denied" in result["result"], result

    def test_permissive_default_profile_allows_tools(self):
        """RISK-3 (new contract): an id-less executor DOES NOT inherit the
        permissive default profile from the in-memory mirror -- both the
        container tool and the network+filesystem tool are DENIED fail-closed.
        (The disk-mode profile grant is pinned in
        tests/test_worker_disk_mode_inheritance.py.)"""
        perms = SessionPermissions(
            container=True,
            network=True,  # coerces to 'write'
            filesystem="write",
            system="read",
            git="read",
            execution="banned",
        )
        executor = self._make_executor([ContainerTool, NetworkAndFilesystemTool], permissions=perms)
        r1 = executor._execute_single_tool(
            ContainerTool, {}, "ContainerTool", 0,
            lambda: False, lambda: None, lambda: 0
        )
        assert "Permission denied" in r1["result"], r1
        r2 = executor._execute_single_tool(
            NetworkAndFilesystemTool, {}, "NetworkAndFilesystemTool", 0,
            lambda: False, lambda: None, lambda: 0
        )
        assert "Permission denied" in r2["result"], r2

    def test_none_permissions_falls_back_to_default(self):
        """When session_permissions is None, the executor falls back to the
        CONSERVATIVE SessionPermissions() model defaults (tool_executor.py:253-255),
        so a container tool is denied. Verified at runtime in the container."""
        executor = self._make_executor([ContainerTool], permissions=None)
        result = executor._execute_single_tool(
            ContainerTool, {}, "ContainerTool", 0,
            lambda: False, lambda: None, lambda: 0
        )
        assert "Permission denied" in result["result"]
        assert "container:use" in result["result"]

    def test_respond_tool_dynamic_category_integration(self):
        """Respond without report_body passes even with restrictive permissions."""
        perms = SessionPermissions(filesystem="read")
        executor = self._make_executor([StubRespondTool], permissions=perms)
        result = executor._execute_single_tool(
            StubRespondTool, {}, "StubRespondTool", 0,
            lambda: False, lambda: None, lambda: 0
        )
        # No report_body → empty required_categories → always passes
        assert result["result"] == "OK"


# ---------------------------------------------------------------------------
# Raw tool-call diagnostic stream (tool_calls_raw_debug.log)
# ---------------------------------------------------------------------------

class _AllowAllState:
    """State stub that allows every tool."""

    security_config = None

    def is_tool_allowed(self, tool_name):
        return True


class TestToolCallRawDiagnosticStream:
    """execute_tool_calls must emit redacted, structured tool-call diagnostics."""

    @pytest.fixture
    def hermetic(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(tmp_path))
        yield tmp_path
        lifecycle.close_streams()

    def test_execute_tool_calls_writes_redacted_structured_diagnostic(self, hermetic):
        secret = "sk-abcdefghijklmnopqrstuvwxyz123456"
        executor = ToolExecutor(
            tool_classes=[],
            config=FakeConfig(None),
            state=_AllowAllState(),
            logger=None,
            security_available=False,
            agent=None,
        )
        collected = []
        executor.execute_tool_calls(
            [{"id": "call_1", "function": {"name": "ReadFile", "arguments": '{"path": "%s"}' % secret}}],
            add_to_conversation_func=collected.append,
            session_id="sess-1",
        )
        path = os.path.join(str(hermetic), "logs", "tool_calls_raw_debug.log")
        assert os.path.isfile(path)
        raw = open(path, encoding="utf-8").read()
        assert secret not in raw
        assert "sk-<REDACTED>" in raw
        records = [json.loads(ln) for ln in raw.splitlines() if ln.strip()]
        assert len(records) == 1
        rec = records[0]
        assert rec["event"] == "tool_call_raw"
        assert rec["tool_name"] == "ReadFile"
        assert rec["tool_call_id"] == "call_1"
        assert rec["json_repair_needed"] is False
        assert rec["session_id"] == "sess-1"
        assert "sk-<REDACTED>" in rec["arguments_preview"]


# ---------------------------------------------------------------------------
# Structural failure signal: refusal / never-executed paths carry success=False
#
# A refused tool call used to be reported upstream as success=True: agent.py
# classified outcomes by sniffing the result PROSE, and the gate's denials say
# "Permission denied: ..." (no '❌' prefix, no marker), so a denial looked
# exactly like a success to the UI.  The executor now states the verdict
# structurally; these tests pin it.
# ---------------------------------------------------------------------------

class _RequiredArgTool(ToolBase):
    """Tool with a mandatory argument, to trip the ValidationError path."""

    tool: str = "_RequiredArgTool"
    required_categories: ClassVar[List[str]] = []
    path: str

    def execute(self) -> str:
        return "unreachable"


class _ExplodingTool(ToolBase):
    """Tool whose execute() raises, to trip the generic exception path."""

    tool: str = "_ExplodingTool"
    required_categories: ClassVar[List[str]] = []

    def execute(self) -> str:
        raise RuntimeError("boom")


class TestToolFailureSuccessFlag:
    """A refused/never-executed tool call must be structurally reported as a
    failure (``success is False``), not left to prose sniffing upstream."""

    def _executor(self, tool_classes, permissions=None):
        return ToolExecutor(
            tool_classes=tool_classes,
            config=FakeConfig(permissions),
            state=FakeState(),
            logger=None,
            security_available=False,
            agent=None,
        )

    @staticmethod
    def _single(executor, tool_cls, arguments=None):
        return executor._execute_single_tool(
            tool_cls, arguments or {}, tool_cls.__name__, 0,
            lambda: False, lambda: None, lambda: 0,
        )

    def test_denied_call_is_flagged_as_failure(self):
        executor = self._executor(
            [ContainerTool], permissions=SessionPermissions(container=False)
        )
        result = self._single(executor, ContainerTool)
        # The prose is untouched -- only the structural flag is new.
        assert result["result"].startswith(
            "Permission denied: Tool requires container:use"
        ), result["result"]
        assert result["tool_type"] == "normal"
        assert result["success"] is False

    def test_validation_error_is_flagged_as_failure(self):
        executor = self._executor([_RequiredArgTool])
        result = self._single(executor, _RequiredArgTool)
        assert result["result"].startswith("Invalid arguments:"), result["result"]
        assert result["success"] is False

    def test_tool_exception_is_flagged_as_failure(self):
        executor = self._executor([_ExplodingTool])
        result = self._single(executor, _ExplodingTool)
        assert result["result"] == "Error executing tool: boom", result["result"]
        assert result["success"] is False

    def test_executed_call_gets_no_success_key(self):
        """Success paths keep their exact shape -- no key is invented."""
        executor = self._executor([PermissiveTool])
        result = self._single(executor, PermissiveTool)
        assert result["result"] == "OK"
        assert "success" not in result

    def test_execute_tool_calls_propagates_failure_flag(self):
        """The public entry point must forward the verdict, otherwise every
        per-call ``success`` flag dies at the executed_tools boundary."""
        executor = ToolExecutor(
            tool_classes=[ContainerTool],
            config=FakeConfig(SessionPermissions(container=False)),
            state=_AllowAllState(),
            logger=None,
            security_available=False,
            agent=None,
        )
        executed, *_ = executor.execute_tool_calls(
            [{"id": "tc-1", "function": {"name": "ContainerTool", "arguments": "{}"}}],
            add_to_conversation_func=lambda _m: None,
        )
        assert executed[0]["result"].startswith("Permission denied:"), executed[0]
        assert executed[0]["success"] is False

    def test_execute_tool_calls_leaves_success_shape_unchanged(self):
        executor = ToolExecutor(
            tool_classes=[PermissiveTool],
            config=FakeConfig(None),
            state=_AllowAllState(),
            logger=None,
            security_available=False,
            agent=None,
        )
        executed, *_ = executor.execute_tool_calls(
            [{"id": "tc-1", "function": {"name": "PermissiveTool", "arguments": "{}"}}],
            add_to_conversation_func=lambda _m: None,
        )
        assert executed[0]["result"] == "OK"
        assert "success" not in executed[0]


# ---------------------------------------------------------------------------
# Workspace-id resolution precedence for the permission gate
#
# The gate must enforce the LIVE workspace identity.  ``config.workspace_path``
# is a DEPRECATED construction-time snapshot that a hot-swap nulls out
# (agent.py:791-797 replaces ``self.config`` wholesale), so resolving from it
# FIRST inverted the precedence: the snapshot beat the explicit
# ``workspace_id`` argument and the persisted session record, and an
# unresolvable snapshot DENIED a call whose live identity resolved fine.
# ---------------------------------------------------------------------------

class _GateSpy:
    """Stand-in for ``get_effective_permissions`` that records the enforcement
    inputs, so the assertions land on the RESOLVED workspace id itself rather
    than on a log string.

    The returned profiles mirror the gate: with a workspace id the on-disk
    grant record backs a permissive profile; with NO workspace id there is no
    on-disk authority, so the id-less fail-closed floor applies (deny-all).
    """

    _DENY_ALL = {
        "filesystem": "banned",
        "network": "banned",
        "container": False,
        "git": "banned",
        "mcp": "banned",
        "host_bash": "banned",
    }
    _ALLOW_ALL = {
        "filesystem": "write",
        "network": True,
        "container": True,
        "git": "write_on_feature_branch",
        "mcp": "full",
        "host_bash": "allow",
    }

    def __init__(self):
        self.calls = []

    def __call__(self, session_perms, caps, workspace_permissions=None, *,
                 session_id=None, workspace_id=None):
        self.calls.append({"session_id": session_id, "workspace_id": workspace_id})
        return dict(self._ALLOW_ALL if workspace_id else self._DENY_ALL)

    @property
    def resolved_workspace_id(self):
        assert len(self.calls) == 1, f"expected exactly one gate merge, got {self.calls}"
        return self.calls[0]["workspace_id"]


class _FakeSessionStore:
    """Stand-in for ``FileSystemSessionStore`` that isolates the RESOLVER.

    ``load_session_workspace_id`` answers (the store's purpose-built
    read-only probe); ``_find_session_path`` answers None, i.e. the shape of a
    session the store knows through its index / ``_meta_<sid>.json`` sidecar
    but whose payload the legacy probe cannot locate.  A resolver that never
    asks the store therefore resolves NOTHING here -- which is how a
    regression in the resolution order becomes observable.
    """

    def __init__(self, records):
        self.records = dict(records)
        self.loader_calls = []

    def load_session_workspace_id(self, session_id):
        self.loader_calls.append(session_id)
        return self.records.get(session_id)

    def _find_session_path(self, session_id):
        return None


class TestWorkspaceIdResolutionPrecedence:
    """Resolution order: explicit id -> session record -> config.workspace_path."""

    def _executor(self, tool_classes, permissions=None):
        return ToolExecutor(
            tool_classes=tool_classes,
            config=FakeConfig(permissions),
            state=FakeState(),
            logger=None,
            security_available=False,
            agent=None,
        )

    @staticmethod
    def _run(executor, tool_cls, session_id="", workspace_id=""):
        return executor._execute_single_tool(
            tool_cls, {}, tool_cls.__name__, 0,
            lambda: False, lambda: None, lambda: 0,
            session_id=session_id,
            workspace_id=workspace_id,
        )

    @staticmethod
    def _patch_gate(monkeypatch, store=None, path_to_ws=None):
        import agent.core.tool_executor as _te

        spy = _GateSpy()
        monkeypatch.setattr(_te, "get_effective_permissions", spy)
        monkeypatch.setattr(_te, "get_workspace_capabilities", lambda ws_id: object())
        if path_to_ws is not None:
            monkeypatch.setattr(
                _te, "resolve_workspace_id",
                lambda path: path_to_ws.get(path) if path else None,
            )
        if store is not None:
            import session.store as _session_store
            monkeypatch.setattr(
                _session_store, "FileSystemSessionStore",
                lambda *a, **k: store,
            )
        return spy

    def test_session_record_resolves_when_config_snapshot_is_none(self, monkeypatch):
        """T1: ``config.workspace_path`` is None (the post-hot-swap shape) while
        the session record names ws-A -> the category-gated call is ALLOWED and
        every category check is made against ws-A."""
        store = _FakeSessionStore({"sess-A": "ws-A"})
        spy = self._patch_gate(monkeypatch, store=store)
        executor = self._executor([ContainerTool], SessionPermissions(container=True))
        assert executor.config.workspace_path is None

        result = self._run(executor, ContainerTool, session_id="sess-A")

        assert result["result"] == "Container OK", result["result"]
        assert spy.resolved_workspace_id == "ws-A", spy.calls
        assert store.loader_calls == ["sess-A"], store.loader_calls

    def test_explicit_workspace_id_beats_config_workspace_path(self, monkeypatch):
        """T2: ``config.workspace_path`` resolves to ws-B while the explicit
        ``workspace_id`` names ws-A -> ws-A is what the gate enforces."""
        spy = self._patch_gate(monkeypatch, path_to_ws={"/ws/B": "ws-B"})
        executor = self._executor([ContainerTool], SessionPermissions(container=True))
        executor.config.workspace_path = "/ws/B"

        result = self._run(executor, ContainerTool, "sess-A", "ws-A")

        assert result["result"] == "Container OK", result["result"]
        assert spy.resolved_workspace_id == "ws-A", spy.calls

    def test_session_record_beats_config_workspace_path(self, monkeypatch):
        """T2 (second leg): with no explicit id, the session record (ws-A) must
        still beat a resolvable ``config.workspace_path`` (ws-B)."""
        store = _FakeSessionStore({"sess-A": "ws-A"})
        spy = self._patch_gate(monkeypatch, store=store, path_to_ws={"/ws/B": "ws-B"})
        executor = self._executor([ContainerTool], SessionPermissions(container=True))
        executor.config.workspace_path = "/ws/B"

        result = self._run(executor, ContainerTool, session_id="sess-A")

        assert result["result"] == "Container OK", result["result"]
        assert spy.resolved_workspace_id == "ws-A", spy.calls

    def test_nothing_resolvable_stays_denied_fail_closed(self, monkeypatch):
        """T3: an unresolvable config path plus no explicit id and no session
        record still DENIES fail-closed -- and the refusal names the reason it
        could not resolve, so it cannot be confused with a category denial."""
        store = _FakeSessionStore({})
        spy = self._patch_gate(monkeypatch, store=store, path_to_ws={})
        executor = self._executor([ContainerTool], SessionPermissions(container=True))
        executor.config.workspace_path = "/ws/unresolvable"

        result = self._run(executor, ContainerTool, session_id="sess-unknown")

        assert result["success"] is False, result
        assert result["result"].startswith(
            "DENIED: could not resolve workspace_id for workspace_path=/ws/unresolvable; "
            "tool execution denied (fail-closed)."
        ), result["result"]
        assert "No workspace id resolved from the explicit workspace_id argument" in result["result"], result["result"]
        assert spy.calls == [], f"gate must not merge with an unresolved id: {spy.calls}"

    def test_hot_swap_to_config_without_workspace_path_keeps_gating(self, monkeypatch):
        """T4 (hot-swap regression): agent.py:791-797 replaces ``self.config``
        with an AgentConfig that carries NO workspace_path; a category-gated
        call must still be enforced against the live session workspace."""
        from agent.config.models import AgentConfig
        from agent.core.state import AgentState

        store = _FakeSessionStore({"sess-A": "ws-A"})
        spy = self._patch_gate(
            monkeypatch, store=store, path_to_ws={"/ws/A": "ws-A"},
        )
        cfg = AgentConfig(
            session_permissions=SessionPermissions(container=True),
            workspace_path="/ws/A",
        )
        executor = ToolExecutor(
            tool_classes=[ContainerTool],
            config=cfg,
            state=AgentState(config=cfg),
            logger=None,
            security_available=False,
            agent=None,
        )

        # The hot-swap: exactly what agent.py:791-797 does (new config assigned
        # to the agent, its state AND the live executor).
        new_config = AgentConfig(session_permissions=SessionPermissions(container=True))
        assert new_config.workspace_path is None, new_config.workspace_path
        executor.config = new_config

        result = self._run(executor, ContainerTool, session_id="sess-A")

        assert result["result"] == "Container OK", result["result"]
        assert spy.resolved_workspace_id == "ws-A", spy.calls


# ---------------------------------------------------------------------------
# D5b: the refusal the model reads, and the ONE structured record of it
# ---------------------------------------------------------------------------

#: Names used to round-trip the advertised allow-list through the GATE. The
#: assertions compare the prose against ``is_tool_allowed()``, never against a
#: hard-coded list, so a state change cannot silently desynchronise the two.
_TOOL_NAME_PROBES = frozenset({
    'Respond', 'SummarizeTool', 'WorkingDocument',
    'ReadFile', 'ReadFileTool', 'FileSearchTool', 'FilePreviewTool',
    'FileSummaryTool', 'GlobTool', 'DirectoryTreeTool', 'CheckSystem',
    'git_read', 'ApplyEdits', 'FileEditor', 'FileMover', 'CodeModifier',
    'DockerCodeRunner', 'ContainerExecTool', 'ContainerStartTool',
    'ProgressReport', 'Worker', 'NonexistentToolOnPurpose', '',
})


def _unrestricted_state() -> AgentState:
    """A REAL, freshly reset AgentState with no restriction in force."""
    config = MagicMock()
    config.turn_monitor_enabled = True
    config.max_turns = 100
    config.token_monitor_warning_threshold = 500
    config.token_monitor_critical_threshold = 1000
    config.time_monitor_enabled = True
    config.timeout_seconds = 300
    config.time_warning_threshold = 240
    state = AgentState(config=config, logger=MagicMock())
    state.reset()
    return state


def _restricted_state(reason: str) -> AgentState:
    """A REAL AgentState restricted on ``reason``.

    Real rather than a stub: D5b's whole point is that the advertised
    allow-list is derived from the SAME state the gate refuses through, and a
    stub would let the refusal prose and the gate drift apart unobserved.
    """
    state = _unrestricted_state()
    state.restrict(reason)
    return state


def _state_with_reason(reason) -> AgentState:
    """A real AgentState whose ``restriction_reason`` is ``reason``.

    Known string reasons go through ``restrict()`` (the production mutator);
    the unattributable ones (unknown, '', None) cannot -- ``restrict()``
    rejects falsy and non-string reasons -- so they are written straight onto
    the attributes, which is exactly the state both readers must fail safe on.
    """
    if isinstance(reason, str) and reason.strip():
        return _restricted_state(reason)
    state = _unrestricted_state()
    state.restrictions_active = True
    state.restriction_reason = reason
    return state


def _refusal_executor(state) -> ToolExecutor:
    return ToolExecutor(
        tool_classes=[],
        config=FakeConfig(None),
        state=state,
        logger=None,
        security_available=False,
        agent=None,
    )


def _refusal_records(caplog):
    """Only the D5b records -- nothing else the logger tree emitted."""
    return [r for r in caplog.records if r.name == TOOL_REFUSAL_LOGGER_NAME]


class TestToolRefusalMessage:
    """D5b: three lines -- what/why, the ENFORCED allow-list, what to do next."""

    def test_token_refusal_is_three_lines_reasoning_from_state(self):
        state = _restricted_state('token')
        message = _refusal_executor(state)._create_tool_rejection_message('ReadFile')
        lines = message.split('\n')
        assert len(lines) == 3, message
        assert lines[0] == "Tool 'ReadFile' not allowed. Reason: token.", message
        # Derived, not hard-coded: the line must be the state's own list.
        assert lines[1] == 'Allowed: %s.' % ', '.join(state.get_allowed_tools()), message
        assert lines[2] == (
            'Save your working memory with WorkingDocument, then yield.'
        ), message
        # The old one-line prose is gone.
        assert 'Available tools:' not in message, message

    @pytest.mark.parametrize(
        'reason',
        [pytest.param(r, id=f'declared-{r}') for r in sorted(RESTRICTION_RULES)]
        + [
            pytest.param('something-unknown', id='unattributable-unknown'),
            pytest.param('', id='unattributable-empty'),
            pytest.param(None, id='unattributable-none'),
        ],
    )
    def test_allowed_line_is_exactly_what_the_gate_permits(self, reason):
        """Every reason in RESTRICTION_RULES, plus the unattributable ones.

        Parametrized off the table itself, so a new row is exercised here the
        day it is declared rather than the day someone remembers this file.
        """
        state = _state_with_reason(reason)
        message = _refusal_executor(state)._create_tool_rejection_message(
            'DockerCodeRunner'
        )
        allowed_line = message.split('\n')[1]
        assert allowed_line.startswith('Allowed: '), message
        assert allowed_line.endswith('.'), message
        advertised = allowed_line[len('Allowed: '):-1].split(', ')
        permitted = {name for name in _TOOL_NAME_PROBES if state.is_tool_allowed(name)}
        assert set(advertised) == permitted, (
            f'[{reason}] advertised {sorted(advertised)} != gate {sorted(permitted)}'
        )
        for name in advertised:
            assert state.is_tool_allowed(name) is True, (
                f'[{reason}] advertised {name} that the gate refuses'
            )

    def test_each_refusal_emits_exactly_one_record(self, caplog):
        state = _restricted_state('token')
        executor = _refusal_executor(state)
        with caplog.at_level(logging.WARNING, logger=TOOL_REFUSAL_LOGGER_NAME):
            executor._create_tool_rejection_message('ReadFile')
            assert len(_refusal_records(caplog)) == 1, (
                f'expected exactly one record per refusal: '
                f'{[r.getMessage() for r in _refusal_records(caplog)]}'
            )
            executor._create_tool_rejection_message('ReadFile')
        assert len(_refusal_records(caplog)) == 2, caplog.records

    def test_record_parses_as_json_with_exactly_the_five_keys(self, caplog):
        state = _restricted_state('token')
        executor = _refusal_executor(state)
        with caplog.at_level(logging.WARNING, logger=TOOL_REFUSAL_LOGGER_NAME):
            executor._create_tool_rejection_message('ReadFile')
        record = json.loads(_refusal_records(caplog)[0].getMessage())
        assert set(record) == {
            'tool', 'reason', 'allowed_set', 'requested_at', 'turn_id',
        }, record
        assert record['tool'] == 'ReadFile', record
        assert record['reason'] == 'token', record
        # Sorted on purpose: two refusals under the same gate compare equal.
        assert record['allowed_set'] == sorted(state.get_allowed_tools()), record

    def test_requested_at_is_utc_iso8601(self, caplog):
        state = _restricted_state('token')
        executor = _refusal_executor(state)
        with caplog.at_level(logging.WARNING, logger=TOOL_REFUSAL_LOGGER_NAME):
            executor._create_tool_rejection_message('ReadFile')
        record = json.loads(_refusal_records(caplog)[0].getMessage())
        stamp = record['requested_at']
        assert isinstance(stamp, str), record
        assert stamp.endswith('+00:00'), record
        parsed = datetime.fromisoformat(stamp)
        assert parsed.utcoffset() == timedelta(0), record

    def test_turn_id_is_none(self, caplog):
        """Nothing in ``agent/`` owns a turn identifier, so it must not be faked."""
        state = _restricted_state('token')
        executor = _refusal_executor(state)
        with caplog.at_level(logging.WARNING, logger=TOOL_REFUSAL_LOGGER_NAME):
            executor._create_tool_rejection_message('ReadFile')
        record = json.loads(_refusal_records(caplog)[0].getMessage())
        assert record['turn_id'] is None, record

    def test_advice_differs_between_token_and_turn(self):
        token_message = _refusal_executor(
            _restricted_state('token')
        )._create_tool_rejection_message('ReadFile')
        turn_message = _refusal_executor(
            _restricted_state('turn')
        )._create_tool_rejection_message('ReadFile')
        token_advice = token_message.split('\n')[2]
        turn_advice = turn_message.split('\n')[2]
        assert token_advice != turn_advice, (token_advice, turn_advice)
        assert 'WorkingDocument' in token_advice, token_advice
        assert turn_advice == 'Finish your turn with Respond.', turn_advice


# ---------------------------------------------------------------------------
# A PAUSE must never be announced as a STOP
#
# ``stop_check`` (``agent.controller.should_stop``) answers with the truthy
# STRING 'PAUSED' while paused, and ``True`` for a real stop.  The executor
# tested only truthiness, so a paused agent was handed
# "Worker stopped before tool execution" -- terminal vocabulary for a state the
# operator can resume.  The paused envelope already existed further down the
# same loop; these three tests pin that a pause reaches it and that the stop text
# is still the stop text, byte for byte.
# ---------------------------------------------------------------------------
class TestPauseIsNotAnnouncedAsAStop:
    """Pause -> the paused envelope; stop -> the stop text, unchanged."""

    @staticmethod
    def _executor(signal, state) -> ToolExecutor:
        config = FakeConfig(None)
        config.stop_check = lambda: signal
        return ToolExecutor(
            tool_classes=[PermissiveTool],
            config=config,
            state=state,
            logger=None,
            security_available=False,
            agent=None,
        )

    @staticmethod
    def _calls():
        return [
            {'id': 'tc-1', 'function': {'name': 'PermissiveTool', 'arguments': '{}'}},
            {'id': 'tc-2', 'function': {'name': 'PermissiveTool', 'arguments': '{}'}},
        ]

    def test_a_paused_signal_is_reported_as_paused(self):
        """'PAUSED' is not a stop: the batch is skipped as paused, not stopped."""
        executor = self._executor('PAUSED', _state_with_reason('pause'))
        collected = []
        executed, *_ = executor.execute_tool_calls(
            self._calls(), add_to_conversation_func=collected.append,
        )
        assert len(executed) == 2, executed
        for entry in executed:
            content = entry['result']
            assert 'Worker stopped before tool execution' not in content, content
            payload = json.loads(content)
            assert payload['status'] == 'interrupted', payload
            assert payload['interrupted'] is True, payload
            assert payload['reason'] == 'paused', payload
            assert payload['skipped'] is True, payload
        # One result per call id: the skipped calls are padded, never dropped.
        assert [m['tool_call_id'] for m in collected] == ['tc-1', 'tc-2'], collected
        assert [m['content'] for m in collected] == [e['result'] for e in executed]

    def test_a_real_stop_is_not_softened_by_a_stale_pause_reason(self):
        """Most-restrictive-wins: True outranks a leftover 'pause' reason.

        Pause then stop: ``should_stop`` inspects stop_event first and answers
        True, while ``restriction_reason`` still reads 'pause'.  The signal is
        the authority -- a reason left over from an earlier pause must never
        relabel a terminal stop as resumable.
        """
        executor = self._executor(True, _state_with_reason('pause'))
        collected = []
        executed, *_ = executor.execute_tool_calls(
            self._calls(), add_to_conversation_func=collected.append,
        )
        expected = json.dumps({
            "status": "stopped",
            "message": "Worker stopped before tool execution",
        })
        assert [e['result'] for e in executed] == [expected, expected], executed
        assert [m['content'] for m in collected] == [expected, expected], collected

    def test_a_real_stop_still_reads_worker_stopped_before_tool_execution(self):
        """The stop phrase has a consumer now -- branching on it cannot drift."""
        executor = self._executor(True, _unrestricted_state())
        collected = []
        executed, *_ = executor.execute_tool_calls(
            self._calls(), add_to_conversation_func=collected.append,
        )
        expected = json.dumps({
            "status": "stopped",
            "message": "Worker stopped before tool execution",
        })
        assert [e['result'] for e in executed] == [expected, expected], executed
        assert [m['content'] for m in collected] == [expected, expected], collected

    # ------------------------------------------------------------------
    # ...but a PAUSE must not refuse the ONE tool the notice promises.
    #
    # AgentState.get_allowed_tools() for the 'pause' reason advertises
    # ['Respond'] (state.py: RESTRICTION_RULES['pause'] at line 64, base set
    # at line 71), i.e. the paused model is TOLD it may answer.  The
    # stop_check gate above refuses the whole batch BEFORE the tool name is
    # even read (tool_executor.py:352 pads, line 383 extracts tool_name), so
    # the promised Respond never runs and the padded early return can never
    # carry a respond_result.  These three cases pin the split: PAUSED lets the
    # allowed-by-pause-rule call through, a REAL stop still refuses all, and a
    # PAUSED turn still sanctions nothing the notice does not promise.
    # ------------------------------------------------------------------
    @staticmethod
    def _respond_executor(signal, state) -> ToolExecutor:
        config = FakeConfig(None)
        config.stop_check = lambda: signal
        return ToolExecutor(
            tool_classes=[Respond],
            config=config,
            state=state,
            logger=None,
            security_available=False,
            agent=None,
        )

    @staticmethod
    def _respond_calls():
        return [{
            'id': 'tc-respond',
            'function': {
                'name': 'Respond',
                'arguments': json.dumps(
                    {'content': 'Winding down.', 'status': 'final'}
                ),
            },
        }]

    def test_paused_signal_still_runs_the_respond_the_notice_promises(self):
        """CASE A: PAUSED + Respond -> the call RUNS, not the paused envelope."""
        executor = self._respond_executor(
            'PAUSED', _state_with_reason('pause')
        )
        _collected = []
        executed, final_detected, respond_result, *_ = (
            executor.execute_tool_calls(
                self._respond_calls(),
                add_to_conversation_func=_collected.append,
            )
        )
        assert len(executed) == 1, executed
        result = executed[0]['result']
        # Not the paused envelope: this call was executed, so its result is the
        # Respond content and carries no 'Not run' prose.
        assert 'Not run: the session was paused' not in result, result
        assert result == 'Winding down.', result
        # An executed Respond reaches the normal end-of-loop return...
        assert final_detected is True, (executed, final_detected)
        # ...carrying the respond_result the padded early return cannot.
        assert respond_result is not None, (
            executed, final_detected, respond_result
        )
        assert respond_result['content'] == 'Winding down.', respond_result

    def test_real_stop_still_refuses_respond(self):
        """CASE B (control): True + Respond -> refusal, unchanged, no exception."""
        executor = self._respond_executor(True, _state_with_reason('pause'))
        collected = []
        executed, final_detected, respond_result, *_ = executor.execute_tool_calls(
            self._respond_calls(), add_to_conversation_func=collected.append,
        )
        expected = json.dumps({
            "status": "stopped",
            "message": "Worker stopped before tool execution",
        })
        assert [e['result'] for e in executed] == [expected], executed
        assert [m['content'] for m in collected] == [expected], collected
        # The kill switch is absolute: nothing terminal ran.
        assert final_detected is False, final_detected
        assert respond_result is None, respond_result

    # CASE C is the mutant killer for the trap in the fix: a bare
    # ``self.state.is_tool_allowed(tool_name)`` exemption would let the WHOLE
    # batch run during a pause whenever ``restrictions_active`` is False -- the
    # live gate then says yes to everything, so the pause would stop nothing.
    # The state below is exactly that configuration: UNRESTRICTED, so
    # is_tool_allowed('PermissiveTool') is True and only the pause rule's own
    # allow-list (BASE_ALLOWED_TOOLS = ('Respond',)) can refuse this call.
    def test_paused_signal_still_refuses_a_tool_the_notice_does_not_promise(self):
        """CASE C: PAUSED + a non-Respond tool -> the paused envelope, unchanged."""
        executor = self._executor('PAUSED', _unrestricted_state())
        collected = []
        executed, final_detected, respond_result, *_ = (
            executor.execute_tool_calls(
                [{
                    'id': 'tc-read',
                    'function': {'name': 'PermissiveTool', 'arguments': '{}'},
                }],
                add_to_conversation_func=collected.append,
            )
        )
        expected = json.dumps({
            "status": "interrupted",
            "interrupted": True,
            "reason": "paused",
            "skipped": True,
            "message": "Not run: the session was paused before this tool could run.",
        })
        # Byte-for-byte, per call id: not a widened batch, not a partial one.
        assert [e['result'] for e in executed] == [expected], executed
        assert [m['content'] for m in collected] == [expected], collected
        assert final_detected is False, final_detected
        assert respond_result is None, respond_result

    # CASE D and CASE E make the remaining two conjuncts of the pause-exemption
    # gate reachable BY CONSTRUCTION.  Today both are unreachable as a
    # difference: every restriction rule is defined against
    # BASE_ALLOWED_TOOLS, so for 'Respond' is_tool_allowed() is always True;
    # and the pause rule grants ONLY Respond, so the one-per-batch flag never
    # gets a second iteration to block.  Widening the pause rule (monkeypatched,
    # always restored -- production is NOT changed) makes each one decisive.
    @staticmethod
    def _widen_pause_rule(monkeypatch):
        """Grant the stub tool from the pause rule, restored by monkeypatch."""
        monkeypatch.setitem(
            RESTRICTION_RULES, 'pause',
            RestrictionRule(('PermissiveTool',), severity=30),
        )

    def test_pause_exemption_is_an_intersection_not_a_bypass(self, monkeypatch):
        """CASE D: the pause rule may not widen what the LIVE GATE refuses."""
        self._widen_pause_rule(monkeypatch)
        # 'turn' is arbitrated narrower than the widened pause rule: the state
        # grants Respond only, so is_tool_allowed('PermissiveTool') is False at
        # the very moment the pause rule advertises it.  Membership alone would
        # let this call through; the intersection must not.
        executor = self._executor('PAUSED', _state_with_reason('turn'))
        collected = []
        executed, final_detected, respond_result, *_ = (
            executor.execute_tool_calls(
                [{
                    'id': 'tc-permissive',
                    'function': {'name': 'PermissiveTool', 'arguments': '{}'},
                }],
                add_to_conversation_func=collected.append,
            )
        )
        expected = json.dumps({
            "status": "interrupted",
            "interrupted": True,
            "reason": "paused",
            "skipped": True,
            "message": "Not run: the session was paused before this tool could run.",
        })
        assert [e['result'] for e in executed] == [expected], executed
        assert [m['content'] for m in collected] == [expected], collected
        assert final_detected is False, final_detected
        assert respond_result is None, respond_result

    def test_at_most_one_call_rides_a_pause(self, monkeypatch):
        """CASE E: the pause exempts ONE call, not the whole batch."""
        self._widen_pause_rule(monkeypatch)
        # UNRESTRICTED state: is_tool_allowed says yes to everything, so only
        # the pause rule's own allow-list (widened above) exempts the first call.
        executor = self._executor('PAUSED', _unrestricted_state())
        collected = []
        executed, *_ = executor.execute_tool_calls(
            self._calls(), add_to_conversation_func=collected.append,
        )
        expected = json.dumps({
            "status": "interrupted",
            "interrupted": True,
            "reason": "paused",
            "skipped": True,
            "message": "Not run: the session was paused before this tool could run.",
        })
        assert len(executed) == 2, executed
        # The first call rides the pause...
        assert executed[0]['result'] == 'OK', executed
        # ...the second does not, and is padded with the paused envelope.
        assert executed[1]['result'] == expected, executed
        assert [e['result'] for e in executed].count(expected) == 1, executed


# ---------------------------------------------------------------------------
# A FINAL ANSWER ENDS THE BATCH
#
# After an executed Respond sets ``final_detected``, the dispatch loop kept
# iterating: a batch [Respond, PermissiveTool] executed the SECOND call AFTER
# the final answer had already been produced (there is no ``break`` in
# ``execute_tool_calls``).  A bare ``break`` is NOT the fix -- the provider
# rejects an assistant ``tool_calls`` message whose ids are not all answered,
# which is exactly why every other early exit in that loop (the ``stop_check``
# gate at :388 and the pause wind-down at :508) PADS the remaining calls with
# one tool message per id instead of dropping them.
#
# The padding envelope must not be mistakable for the PAUSED one:
# ``is_interrupted_tool_entry`` returns True on ``interrupted is True`` or
# ``status == 'interrupted'`` (tool_executor.py:257), and BOTH the in-body
# pause wind-down gate (tool_executor.py:501-502) and the caller's own
# wind-down gate (agent.py:2307-2309) key on that predicate.  So this envelope
# deliberately reports ``status == 'skipped'`` with NO ``interrupted`` key: a
# finished answer is an OBSERVATION, not an interruption, and must never be
# routed into the resumable-pause path.
# ---------------------------------------------------------------------------
class TestAFinalAnswerEndsTheBatch:
    """``stop_check`` -> None: nothing but the final answer ends the batch."""

    #: The padding envelope pinned by these cases.
    NOT_RUN_STATUS = 'skipped'
    NOT_RUN_REASON = 'final_answer'

    @staticmethod
    def _executor() -> ToolExecutor:
        config = FakeConfig(None)
        config.stop_check = lambda: None
        return ToolExecutor(
            tool_classes=[Respond, PermissiveTool],
            config=config,
            state=_unrestricted_state(),
            logger=None,
            security_available=False,
            agent=None,
        )

    @staticmethod
    def _respond_call(call_id='tc-respond', content='The answer.'):
        return {
            'id': call_id,
            'function': {
                'name': 'Respond',
                'arguments': json.dumps({'content': content, 'status': 'final'}),
            },
        }

    @staticmethod
    def _read_call(call_id='tc-read'):
        return {
            'id': call_id,
            'function': {'name': 'PermissiveTool', 'arguments': '{}'},
        }

    def _assert_not_run(self, result, call_id):
        """The padded shape: an observation, never pause/stop vocabulary."""
        assert result != 'OK', (call_id, 'the call after Respond executed', result)
        payload = json.loads(result)
        assert payload['status'] == self.NOT_RUN_STATUS, (call_id, payload)
        assert payload['skipped'] is True, (call_id, payload)
        assert payload['reason'] == self.NOT_RUN_REASON, (call_id, payload)
        assert 'Not run' in payload['message'], (call_id, payload)
        # The design constraint: this must NOT be an interrupted envelope, or
        # is_interrupted_tool_entry() would route it into the pause wind-down.
        assert payload.get('interrupted') is not True, (call_id, payload)
        assert payload['status'] != 'interrupted', (call_id, payload)
        return payload

    def _assert_every_id_answered(self, collected, call_ids):
        """The malformed-request invariant a bare ``break`` would violate."""
        assert [m.get('role') for m in collected] == ['tool'] * len(call_ids), collected
        assert [m.get('tool_call_id') for m in collected] == list(call_ids), collected
        for message in collected:
            assert isinstance(message.get('content'), str), message
            assert message['content'].strip(), message

    def test_case_f_a_call_after_respond_does_not_execute(self):
        """CASE F: [Respond, PermissiveTool] -> the second call never runs."""
        executor = self._executor()
        collected = []
        executed, final_detected, respond_result, *_ = executor.execute_tool_calls(
            [self._respond_call(), self._read_call()],
            add_to_conversation_func=collected.append,
        )
        # The trailing call MUST NOT have executed.
        assert executed[1]['result'] != 'OK', executed
        self._assert_not_run(executed[1]['result'], 'tc-read')
        # One entry per call: the caller emits a tool_result event per entry
        # (agent.py:2187), so a dropped entry leaves a pending row forever.
        assert len(executed) == 2, executed
        assert executed[0]['result'] == 'The answer.', executed
        # The terminal still happened, carrying the Respond payload...
        assert final_detected is True, (executed, final_detected)
        assert respond_result is not None, (executed, final_detected)
        assert respond_result['content'] == 'The answer.', respond_result
        # ...and every id in the batch is answered (padding, not a break).
        self._assert_every_id_answered(collected, ['tc-respond', 'tc-read'])

    def test_case_g_a_second_respond_in_the_batch_is_padded(self):
        """CASE G: [Respond, Respond] -> one terminal, the second padded."""
        executor = self._executor()
        collected = []
        executed, final_detected, respond_result, *_ = executor.execute_tool_calls(
            [
                self._respond_call('tc-respond-1', 'First answer.'),
                self._respond_call('tc-respond-2', 'Second answer.'),
            ],
            add_to_conversation_func=collected.append,
        )
        assert len(executed) == 2, executed
        # Exactly ONE Respond executed: the first one, which is the terminal.
        assert executed[0]['result'] == 'First answer.', executed
        self._assert_not_run(executed[1]['result'], 'tc-respond-2')
        assert 'Second answer.' not in executed[1]['result'], executed
        assert final_detected is True, (executed, final_detected)
        assert respond_result is not None, (executed, final_detected)
        assert respond_result['content'] == 'First answer.', respond_result
        self._assert_every_id_answered(
            collected, ['tc-respond-1', 'tc-respond-2'],
        )



# ---------------------------------------------------------------------------
# C22: A DISPATCH GATE WITH NO STATE REFUSES -- IT NEVER CRASHES AND NEVER PASSES
#
# ``ToolExecutor.state`` is None in two real windows: between construction
# (agent.py builds the executor with ``state=None`` at :693 / :1079) and the
# first re-bind (``self.tool_executor.state = self.state`` at :756 / :1085), and
# forever after ``close()``.  The dispatch gate called
# ``self.state.is_tool_allowed(tool_name)`` unconditionally, so a batch arriving
# in either window raised AttributeError instead of refusing -- a crash, not a
# gate.  The fix makes "cannot decide" a REFUSAL: the call is denied, the prose
# names the layer that could not decide, no tool body runs, and the batch still
# answers every tool_call id.
# ---------------------------------------------------------------------------
class _BodySpyTool(ToolBase):
    """Tool whose body records that it ran -- C22 must never reach it."""

    tool: str = "_BodySpyTool"
    required_categories: ClassVar[List[str]] = []
    body_ran: ClassVar[List[str]] = []

    def execute(self) -> str:
        type(self).body_ran.append('ran')
        return "BODY RAN"


class TestNullStateRefusesEveryCall:
    """C22: ``state is None`` -> refusal (fail-closed), never AttributeError."""

    @staticmethod
    def _calls():
        return [{
            'id': 'tc-spy',
            'function': {'name': '_BodySpyTool', 'arguments': '{}'},
        }]

    @staticmethod
    def _executor(state, signal=None) -> ToolExecutor:
        config = FakeConfig(None)
        config.stop_check = lambda: signal
        return ToolExecutor(
            tool_classes=[_BodySpyTool],
            config=config,
            state=state,
            logger=None,
            security_available=False,
            agent=None,
        )

    def test_a_null_state_refuses_instead_of_raising(self, caplog):
        """Constructed with state=None: refused, named, and the body never ran."""
        _BodySpyTool.body_ran.clear()
        executor = self._executor(None)
        collected = []
        executed, final_detected, respond_result, *_ = (
            executor.execute_tool_calls(
                self._calls(), add_to_conversation_func=collected.append,
            )
        )
        assert len(executed) == 1, executed
        entry = executed[0]
        # The refusal is structurally a failure, not a success with odd prose.
        assert entry['success'] is False, entry
        content = entry['result']
        lines = content.split('\n')
        assert len(lines) == 3, content
        assert lines[0] == (
            "Tool '_BodySpyTool' not allowed. Reason: dispatch gate has no "
            "AgentState bound (ToolExecutor.state is None)."
        ), content
        # Nothing could be established as allowed, so the list is empty -- not
        # a wider advertisement.
        assert lines[1] == 'Allowed: none.', content
        assert lines[2] == 'Finish your turn with Respond.', content
        # One tool result per call id: the batch is answered, never dropped.
        assert [m['content'] for m in collected] == [content], collected
        assert [m['tool_call_id'] for m in collected] == ['tc-spy'], collected
        # THE POINT: the tool body never ran.
        assert _BodySpyTool.body_ran == [], _BodySpyTool.body_ran
        assert final_detected is False, final_detected
        assert respond_result is None, respond_result

    def test_the_null_state_refusal_is_recorded_like_any_other_refusal(self, caplog):
        """Same structured refusal record as a state-level denial (D5b)."""
        _BodySpyTool.body_ran.clear()
        executor = self._executor(None)
        with caplog.at_level(logging.WARNING, logger=TOOL_REFUSAL_LOGGER_NAME):
            executor.execute_tool_calls(
                self._calls(), add_to_conversation_func=lambda m: None,
            )
        records = _refusal_records(caplog)
        assert len(records) == 1, [r.getMessage() for r in records]
        record = json.loads(records[0].getMessage())
        assert record['tool'] == '_BodySpyTool', record
        # The reason names the missing layer, not a restriction the (absent)
        # state never claimed.
        assert 'no AgentState bound' in record['reason'], record
        assert record['allowed_set'] == [], record
        assert record['turn_id'] is None, record

    def test_close_nulls_the_state_and_the_next_batch_refuses(self):
        """The other real window: ``close()`` nulls state, then a batch arrives."""
        _BodySpyTool.body_ran.clear()
        executor = self._executor(_unrestricted_state())
        executor.close()
        assert executor.state is None, executor.state
        collected = []
        executed, *_ = executor.execute_tool_calls(
            self._calls(), add_to_conversation_func=collected.append,
        )
        assert len(executed) == 1, executed
        assert executed[0]['success'] is False, executed
        assert 'dispatch gate has no AgentState bound' in executed[0]['result'], (
            executed[0]['result']
        )
        # Not 'Unknown tool': the gate refuses BEFORE the class lookup, so the
        # closed executor cannot be mistaken for a missing tool.
        assert 'Unknown tool' not in executed[0]['result'], executed[0]['result']
        assert _BodySpyTool.body_ran == [], _BodySpyTool.body_ran

    def test_a_paused_signal_with_no_state_refuses_instead_of_raising(self, monkeypatch):
        """The pause exemption may not be established either: skip, never raise.

        The pause rule is WIDENED here (monkeypatched, restored) so the exemption
        would otherwise be reachable for this tool: with a state bound the first
        call would run.  With state None the exemption's ``self.state is not
        None`` conjunct is unsatisfied, so the batch is padded with the paused
        envelope and the body never runs.
        """
        _BodySpyTool.body_ran.clear()
        monkeypatch.setitem(
            RESTRICTION_RULES, 'pause',
            RestrictionRule(('_BodySpyTool',), severity=30),
        )
        executor = self._executor(None, signal='PAUSED')
        collected = []
        executed, final_detected, respond_result, *_ = (
            executor.execute_tool_calls(
                self._calls(), add_to_conversation_func=collected.append,
            )
        )
        expected = json.dumps({
            "status": "interrupted",
            "interrupted": True,
            "reason": "paused",
            "skipped": True,
            "message": "Not run: the session was paused before this tool could run.",
        })
        assert [e['result'] for e in executed] == [expected], executed
        assert [m['content'] for m in collected] == [expected], collected
        assert _BodySpyTool.body_ran == [], _BodySpyTool.body_ran
        assert final_detected is False, final_detected
        assert respond_result is None, respond_result

    def test_a_bound_state_that_allows_the_tool_still_runs_it(self):
        """CONTROL: the None state is the ONLY reason this tool is refused."""
        _BodySpyTool.body_ran.clear()
        executor = self._executor(_unrestricted_state())
        collected = []
        executed, *_ = executor.execute_tool_calls(
            self._calls(), add_to_conversation_func=collected.append,
        )
        assert len(executed) == 1, executed
        assert executed[0]['result'] == 'BODY RAN', executed
        assert _BodySpyTool.body_ran == ['ran'], _BodySpyTool.body_ran
