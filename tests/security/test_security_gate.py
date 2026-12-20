"""
Tests for the unified security gate (``security/security_gate.py``).

**Docker note:** Pytest injects the ``tests/`` directory at the front of
``sys.path``, which shadows the real ``security/`` package. The module-level
hook in ``tests/security/conftest.py`` fixes ``sys.path`` before any project
imports so the real package is found first.
"""

from __future__ import annotations

# sys.path is prepared by tests/security/conftest.py: it derives the repo root
# from its own __file__, drops the pytest-injected ``tests/`` directory and puts
# the sandbox /tmp/stubs fake agent package first when that directory exists.
# Never insert a literal container path here: "/workspace" resolves to the
# PARENT checkout when the suite runs from a git worktree, so the module
# imported another tree's security/tools/agent and still went green.
# Pinned by tests/test_import_provenance.py.

import json
import queue
from pathlib import Path
from unittest.mock import MagicMock, PropertyMock, patch

import pytest

from security.security_gate import (
    apply_workspace_ceiling,
    check_required_categories,
    get_effective_permissions,
    get_workspace_capabilities,
    resolve_prompt,
)
from thoughtmachine.workspace_capabilities import WorkspaceCapabilities
from thoughtmachine.security import SessionPermissions





# ══════════════════════════════════════════════════════════════════════════
#  WorkspaceCapabilities (model)
# ══════════════════════════════════════════════════════════════════════════


class TestWorkspaceCapabilitiesModel:
    def test_defaults(self):
        caps = WorkspaceCapabilities()
        assert caps.allow_network is True
        assert caps.allow_docker is True
        assert caps.filesystem_write is True
        assert caps.git_available is True

    def test_custom_values(self):
        caps = WorkspaceCapabilities(
            allow_network=True,
            allow_docker=False,
            filesystem_write=False,
            git_available=False,
        )
        assert caps.allow_network is True
        assert caps.allow_docker is False
        assert caps.filesystem_write is False
        assert caps.git_available is False


# ══════════════════════════════════════════════════════════════════════════
#  get_workspace_capabilities
# ══════════════════════════════════════════════════════════════════════════


class TestGetWorkspaceCapabilities:
    def test_default_when_file_missing(self):
        """When the capabilities file does not exist, fail closed (all denied)."""
        # NOTE: get_workspace_capabilities is fail-closed — a missing
        # capabilities file yields all-False capabilities, never permissive
        # defaults, so an unregistered workspace gets no capabilities.
        caps = get_workspace_capabilities("nonexistent_workspace")
        assert caps.allow_network is False
        assert caps.allow_docker is False
        assert caps.filesystem_write is False
        assert caps.git_available is False

    def test_loads_real_values(self):
        """Read values from a well-formed capabilities JSON."""
        from pathlib import Path
        from unittest.mock import patch
        fake_json = json.dumps(
            {
                "allow_network": False,
                "filesystem_write": False,
                "git_available": False,
                "allow_docker": False,
            }
        )
        with patch.object(Path, "exists", return_value=True):
            with patch.object(Path, "read_text", return_value=fake_json):
                caps = get_workspace_capabilities("restricted")
                assert caps.allow_network is False
                assert caps.filesystem_write is False
                assert caps.git_available is False
                assert caps.allow_docker is False

    def test_missing_keys_use_defaults(self):
        """Missing keys in the JSON fall back to the canonical default."""
        from pathlib import Path
        from unittest.mock import patch
        fake_json = json.dumps({"allow_network": True})  # only one key
        with patch.object(Path, "exists", return_value=True):
            with patch.object(Path, "read_text", return_value=fake_json):
                caps = get_workspace_capabilities("partial")
                assert caps.allow_network is True
                # defaults for the rest
                assert caps.filesystem_write is True
                assert caps.git_available is True
                assert caps.allow_docker is True


# ══════════════════════════════════════════════════════════════════════════
#  get_effective_permissions
# ══════════════════════════════════════════════════════════════════════════


class TestEffectivePermissionsMerge:
    def test_all_max(self):
        """All-session-max with all-workspace-true yields maximum effective permissions.

        The effective dict carries exactly the canonical category keys
        (filesystem | network | container | git | mcp | host_bash | ci |
        credential | visual); the
        legacy ``system`` grain was removed in the permission-schema
        unification and is never emitted.
        """
        session = SessionPermissions(
            filesystem="write",
            network="write",
            container=True,
            git="write",
        )
        workspace = WorkspaceCapabilities(
            allow_network=True,
            allow_docker=True,
            filesystem_write=True,
            git_available=True,
        )
        eff = get_effective_permissions(session, workspace)
        assert eff["filesystem"] == "write"
        assert eff["network"] == "write"  # "write" + workspace=True → "write" (pass-through)
        assert eff["container"] is True
        assert eff["git"] == "write"
        assert eff["mcp"] == "banned"  # session default
        assert eff["host_bash"] == "banned"  # session default
        assert set(eff) == {
            "filesystem", "network", "container", "git", "mcp", "host_bash",
            "ci", "credential", "visual",
        }

    def test_network_workspace_denied(self):
        """Workspace allow_network=False → effective network=banned."""
        session = SessionPermissions(network="write")
        workspace = WorkspaceCapabilities(allow_network=False)
        eff = get_effective_permissions(session, workspace)
        assert eff["network"] == "banned"

    def test_filesystem_write_downgraded(self):
        """Workspace filesystem_write=False downgrades session write to read."""
        session = SessionPermissions(filesystem="write")
        workspace = WorkspaceCapabilities(filesystem_write=False)
        eff = get_effective_permissions(session, workspace)
        assert eff["filesystem"] == "read"

    def test_filesystem_read_unchanged(self):
        """Workspace filesystem_write=False does NOT downgrade read."""
        session = SessionPermissions(filesystem="read")
        workspace = WorkspaceCapabilities(filesystem_write=False)
        eff = get_effective_permissions(session, workspace)
        assert eff["filesystem"] == "read"

    def test_filesystem_banned_unchanged(self):
        """Workspace filesystem_write=False leaves banned unchanged."""
        session = SessionPermissions(filesystem="banned")
        workspace = WorkspaceCapabilities(filesystem_write=False)
        eff = get_effective_permissions(session, workspace)
        assert eff["filesystem"] == "banned"

    def test_filesystem_ask_unchanged(self):
        """Workspace filesystem_write=False leaves ask unchanged.

        A stored flat ``"ask"`` grant migrates to the policy-axis pair
        (level ``ask``, policy ``ask``); the ceiling leaves it at that.
        """
        session = SessionPermissions(filesystem="ask")
        workspace = WorkspaceCapabilities(filesystem_write=False)
        eff = get_effective_permissions(session, workspace)
        assert eff["filesystem"] == {"level": "read", "policy": "ask"}

    def test_git_ask_workspace_available(self):
        """Session git='ask', workspace git_available=True → effective ask pair."""
        session = SessionPermissions(git="ask")
        workspace = WorkspaceCapabilities(git_available=True)
        eff = get_effective_permissions(session, workspace)
        assert eff["git"] == {"level": "read", "policy": "ask"}

    def test_git_workspace_denied(self):
        """Workspace git_available=False → effective banned."""
        session = SessionPermissions(git="write")
        workspace = WorkspaceCapabilities(git_available=False)
        eff = get_effective_permissions(session, workspace)
        assert eff["git"] == "banned"

    def test_container_workspace_denied(self):
        """Workspace allow_docker=False + session container=True → False."""
        session = SessionPermissions(container=True)
        workspace = WorkspaceCapabilities(allow_docker=False)
        eff = get_effective_permissions(session, workspace)
        assert eff["container"] is False

    def test_container_both_true(self):
        """Both session and workspace allow container → True."""
        session = SessionPermissions(container=True)
        workspace = WorkspaceCapabilities(allow_docker=True)
        eff = get_effective_permissions(session, workspace)
        assert eff["container"] is True

    def test_system_grain_not_emitted(self):
        """Legacy system/execution grains never reach the effective dict.

        SessionPermissions no longer declares ``system``/``execution``
        fields (permission-schema unification); the effective dict exposes
        only the seven canonical category keys, so no ``system``-keyed gate
        look-up can ever succeed.
        """
        session = SessionPermissions()
        workspace = WorkspaceCapabilities()
        eff = get_effective_permissions(session, workspace)
        assert "system" not in eff
        assert "execution" not in eff
        assert set(eff) == {
            "filesystem", "network", "container", "git", "mcp", "host_bash",
            "ci", "credential", "visual",
        }


# ══════════════════════════════════════════════════════════════════════════
#  check_required_categories — direct allow / deny
# ══════════════════════════════════════════════════════════════════════════


class TestCheckRequiredCategoriesAllow:
    def test_empty_requirements(self):
        eff = {"filesystem": "write", "network": True, "container": True, "git": "write", "system": "full"}
        ok, msg = check_required_categories([], eff, "TestTool", {}, "", None)
        assert ok is True
        assert msg == ""

    def test_single_write_allowed(self):
        eff = {"filesystem": "write"}
        ok, msg = check_required_categories(["filesystem:write"], eff, "TestTool", {}, "", None)
        assert ok is True

    def test_network_true_allowed(self):
        eff = {"network": True}
        ok, msg = check_required_categories(["network:true"], eff, "TestTool", {}, "", None)
        assert ok is True

    def test_container_true_allowed(self):
        eff = {"container": True}
        ok, msg = check_required_categories(["container:true"], eff, "TestTool", {}, "", None)
        assert ok is True

    def test_multiple_all_allowed(self):
        eff = {"filesystem": "write", "network": True, "container": True, "git": "write", "system": "full"}
        ok, msg = check_required_categories(
            ["filesystem:write", "network:true", "container:true"],
            eff,
            "TestTool",
            {},
            "",
            None,
        )
        assert ok is True


class TestCheckRequiredCategoriesDeny:
    def test_banned_filesystem(self):
        eff = {"filesystem": "banned"}
        ok, msg = check_required_categories(["filesystem:write"], eff, "TestTool", {}, "", None)
        assert ok is False
        assert "banned" in msg

    def test_false_network(self):
        eff = {"network": False}
        ok, msg = check_required_categories(["network:true"], eff, "TestTool", {}, "", None)
        assert ok is False
        assert "False" in msg or "false" in msg.lower()

    def test_false_container(self):
        eff = {"container": False}
        ok, msg = check_required_categories(["container:true"], eff, "TestTool", {}, "", None)
        assert ok is False

    def test_read_not_enough_for_write(self):
        eff = {"filesystem": "read"}
        ok, msg = check_required_categories(["filesystem:write"], eff, "TestTool", {}, "", None)
        assert ok is False

    def test_unknown_category(self):
        eff = {"filesystem": "write"}
        ok, msg = check_required_categories(["unknown:true"], eff, "TestTool", {}, "", None)
        assert ok is False
        assert "Unknown category" in msg


# ══════════════════════════════════════════════════════════════════════════
#  check_required_categories — ask / prompt
# ══════════════════════════════════════════════════════════════════════════


class TestCheckRequiredCategoriesAsk:
    def test_ask_approved(self):
        """When effective is 'ask' and user approves, gate returns True."""
        eff = {"network": {"level": "ask", "policy": "ask"}}
        mock_event_bus = MagicMock()

        with patch("security.security_gate.queue.Queue") as mock_queue_cls:
            mock_q = MagicMock()
            mock_q.get.return_value = {"approved": True, "remember": False}
            mock_queue_cls.return_value = mock_q

            ok, msg = check_required_categories(
                ["network:true"],
                eff,
                "NetworkTool",
                {"url": "http://example.com"},
                "Makes an outbound request",
                mock_event_bus,
                agent_id="1",
                session_id="sess_1",
            )

        assert ok is True
        # Verify event was published
        assert mock_event_bus.publish.called
        published_event = mock_event_bus.publish.call_args[0][0]
        assert published_event.data["tool_name"] == "NetworkTool"
        assert published_event.data["request_id"] is not None
        assert "network:true" in published_event.data["capabilities"]

    def test_ask_denied(self):
        """When effective is 'ask' and user denies, gate returns False."""
        eff = {"network": {"level": "ask", "policy": "ask"}}

        with patch("security.security_gate.queue.Queue") as mock_queue_cls:
            mock_q = MagicMock()
            mock_q.get.return_value = {"approved": False, "remember": False}
            mock_queue_cls.return_value = mock_q

            ok, msg = check_required_categories(
                ["network:true"],
                eff,
                "NetworkTool",
                {},
                "Test",
                MagicMock(),
            )

        assert ok is False
        assert "denied" in msg.lower()

    def test_ask_timeout(self, monkeypatch):
        """When queue.get raises queue.Empty, gate returns timeout denial."""
        eff = {"network": {"level": "ask", "policy": "ask"}}

        # A sliced wait treats queue.Empty as "nothing in this slice", not as a
        # timeout, so the deadline must be small to reach the timeout path.
        monkeypatch.setattr("security.security_gate.PROMPT_TIMEOUT", 0.05)

        with patch("security.security_gate.queue.Queue") as mock_queue_cls:
            mock_q = MagicMock()
            mock_q.get.side_effect = queue.Empty
            mock_queue_cls.return_value = mock_q

            ok, msg = check_required_categories(
                ["network:true"],
                eff,
                "NetworkTool",
                {},
                "Test",
                MagicMock(),
            )

        assert ok is False
        assert "timed out" in msg.lower()

    def test_ask_multiple_categories(self):
        """Multiple 'ask' categories produce a single prompt with both."""
        eff = {
            "filesystem": {"level": "ask", "policy": "ask"},
            "network": {"level": "ask", "policy": "ask"},
        }

        with patch("security.security_gate.queue.Queue") as mock_queue_cls:
            mock_q = MagicMock()
            mock_q.get.return_value = {"approved": True, "remember": False}
            mock_queue_cls.return_value = mock_q

            mock_bus = MagicMock()
            ok, msg = check_required_categories(
                ["filesystem:write", "network:true"],
                eff,
                "MultiTool",
                {},
                "Needs both",
                mock_bus,
            )

        assert ok is True
        published = mock_bus.publish.call_args[0][0]
        assert len(published.data["capabilities"]) == 2
        assert "filesystem:write" in published.data["capabilities"]
        assert "network:true" in published.data["capabilities"]

    def test_prompt_cleanup_after_approval(self):
        """_pending_security_requests entry is removed after the prompt resolves."""
        eff = {"network": {"level": "ask", "policy": "ask"}}

        from security.security_gate import _pending_security_requests

        with patch("queue.Queue") as mock_queue_cls:
            mock_q = MagicMock()
            mock_q.get.return_value = {"approved": True, "remember": False}
            mock_queue_cls.return_value = mock_q

            check_required_categories(
                ["network:true"],
                eff,
                "NetTool",
                {},
                "",
                MagicMock(),
            )

        # The entry should have been popped in the finally block
        assert len(_pending_security_requests) == 0

    def test_ask_publishes_event_with_description(self):
        """The SecurityPromptEvent includes the description string."""
        eff = {"network": {"level": "ask", "policy": "ask"}}

        with patch("security.security_gate.queue.Queue") as mock_queue_cls:
            mock_q = MagicMock()
            mock_q.get.return_value = {"approved": True, "remember": False}
            mock_queue_cls.return_value = mock_q

            mock_bus = MagicMock()
            check_required_categories(
                ["network:true"],
                eff,
                "NetTool",
                {"param": "val"},
                "Performs network request to fetch data",
                mock_bus,
            )

        event = mock_bus.publish.call_args[0][0]
        assert event.data["description"] == "Performs network request to fetch data"


# ══════════════════════════════════════════════════════════════════════════
#  resolve_prompt
# ══════════════════════════════════════════════════════════════════════════


class TestResolvePrompt:
    def test_resolve_existing(self):
        from security.security_gate import _pending_security_requests

        q = queue.Queue()
        _pending_security_requests["req-1"] = q
        assert resolve_prompt("req-1", True, remember=True) is True
        result = q.get_nowait()
        assert result == {"approved": True, "remember": True}

    def test_resolve_nonexistent(self):
        assert resolve_prompt("no-such-request", True) is False

    def test_resolve_cleans_up(self):
        from security.security_gate import _pending_security_requests

        q = queue.Queue()
        _pending_security_requests["req-2"] = q
        resolve_prompt("req-2", True)
        # The check_required_categories function pops in its finally;
        # resolve_prompt itself does not remove from the dict because
        # check_required_categories owns the cleanup.
        # But we can test that the value was placed on the queue.
        assert not q.empty()


# ===========================================================================
#  apply_workspace_ceiling -- host_bash seam
# ===========================================================================


class TestApplyWorkspaceCeilingHostBash:
    """The host_bash ceiling branch caps allow/ask/banned on its own scale.

    host_bash ranks ``banned < ask < allow``, which is NOT the shared
    ``WORKSPACE_CEILING_LEVELS`` table, so ``apply_workspace_ceiling``
    intercepts it before the generic rank normalisation (else an 'allow'
    ceiling would hit the unknown-level fail-open path).  The rule under
    test: whenever the ceiling ranks strictly below the session grant the
    result is forced to the below-ask tier ``banned`` -- an 'ask' ceiling
    over an 'allow' grant must never emit 'ask' (prompts come only from
    genuine session-level 'ask' grants).
    """

    def test_ask_ceiling_caps_allow_to_banned(self):
        result = apply_workspace_ceiling(
            {"host_bash": "ask"}, {"host_bash": "allow"}
        )
        assert result == {"host_bash": "banned"}

    def test_banned_ceiling_caps_allow_to_banned(self):
        result = apply_workspace_ceiling(
            {"host_bash": "banned"}, {"host_bash": "allow"}
        )
        assert result == {"host_bash": "banned"}

    def test_bool_false_ceiling_caps_allow_to_banned(self):
        result = apply_workspace_ceiling(
            {"host_bash": False}, {"host_bash": "allow"}
        )
        assert result == {"host_bash": "banned"}

    def test_allow_ceiling_keeps_allow_grant(self):
        result = apply_workspace_ceiling(
            {"host_bash": "allow"}, {"host_bash": "allow"}
        )
        assert result == {"host_bash": "allow"}


# ===========================================================================
#  check_required_categories -- host_bash category gate
# ===========================================================================


class TestCheckRequiredCategoriesHostBash:
    """The outer gate resolves a ``host_bash:allow`` requirement against the
    effective host_bash grain.

    The tool declares the VALUE form ``["host_bash:allow"]``
    (tools/host_bash_tool.py) precisely because the gate's requirement loop
    SKIPS any entry lacking ``":"`` (security_gate.py:1884-1886): a bare
    ``["host_bash"]`` would gate nothing.  These pins exercise the value form
    the gate actually evaluates, i.e. the per-grain level comparison
    (``security.permission_axis.level_satisfies``) for the host_bash category.
    """

    def test_allow_grain_satisfies_allow_requirement(self):
        eff = {"host_bash": "allow"}
        ok, msg = check_required_categories(
            ["host_bash:allow"], eff, "TestTool", {}, "", None
        )
        assert ok is True

    def test_banned_grain_denies_allow_requirement(self):
        eff = {"host_bash": "banned"}
        ok, msg = check_required_categories(
            ["host_bash:allow"], eff, "TestTool", {}, "", None
        )
        assert ok is False

    def test_ask_grain_without_event_bus_denies_with_approval_hint(self):
        eff = {"host_bash": {"level": "ask", "policy": "ask"}}
        ok, msg = check_required_categories(
            ["host_bash:allow"], eff, "TestTool", {}, "", None
        )
        assert ok is False
        assert "interactive approval" in msg

    def test_bare_category_without_value_is_silently_skipped(self):
        """A colon-less requirement entry is SKIPPED (no footprint): a bare ``["host_bash"]`` gates nothing."""
        ok, msg = check_required_categories(["host_bash"], {"host_bash": "banned"}, "TestTool", {}, "", None)
        assert ok is True
        assert msg == ""

