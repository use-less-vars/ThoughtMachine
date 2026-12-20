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
import logging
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
        """All-session-max with all-workspace-true yields maximum entry policies.

        The effective dict carries exactly the canonical resource keys
        (ci | container | credential | ee_solver | filesystem | git |
        host_bash | mcp | network | visual), each mapped to an
        ``{entry: policy}`` dict.  Old pin: effective values were flat
        scalars (``eff["filesystem"] == "write"``); the entry-policy
        equivalent is the entry map asserted here.  The legacy ``system``
        grain was removed in the permission-schema unification and is never
        emitted.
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
        assert type(eff) is dict  # no ceiling restricted anything
        assert eff == {
            "ci": {"read": "deny"},
            "container": {"use": "allow"},
            "credential": {"use": "deny"},
            "ee_solver": {"use": "deny"},
            "filesystem": {"read": "allow", "write": "allow"},
            "git": {
                "commit_all_branches": "allow",
                "commit_on_feature_branches": "allow",
                "push": "deny",
                "read": "allow",
            },
            "host_bash": {"use": "deny"},
            "mcp": {"call": "deny", "connect": "deny"},
            "network": {"use": "allow"},
            "visual": {"view": "deny"},
        }

    def test_network_workspace_denied(self):
        """Workspace allow_network=False → effective network use denied."""
        session = SessionPermissions(network="write")
        workspace = WorkspaceCapabilities(allow_network=False)
        eff = get_effective_permissions(session, workspace)
        assert eff["network"] == {"use": "deny"}

    def test_filesystem_write_downgraded(self):
        """Workspace filesystem_write=False downgrades the write entry to deny."""
        session = SessionPermissions(filesystem="write")
        workspace = WorkspaceCapabilities(filesystem_write=False)
        eff = get_effective_permissions(session, workspace)
        assert eff["filesystem"] == {"read": "allow", "write": "deny"}

    def test_filesystem_read_unchanged(self):
        """Workspace filesystem_write=False does NOT downgrade read."""
        session = SessionPermissions(filesystem="read")
        workspace = WorkspaceCapabilities(filesystem_write=False)
        eff = get_effective_permissions(session, workspace)
        assert eff["filesystem"] == {"read": "allow", "write": "deny"}

    def test_filesystem_banned_unchanged(self):
        """Workspace filesystem_write=False leaves a denied session unchanged."""
        session = SessionPermissions(filesystem="banned")
        workspace = WorkspaceCapabilities(filesystem_write=False)
        eff = get_effective_permissions(session, workspace)
        assert eff["filesystem"] == {"read": "deny", "write": "deny"}

    def test_filesystem_ask_unchanged(self):
        """Workspace filesystem_write=False leaves the read entry at ask.

        Old pin: a stored flat ``"ask"`` grant surfaced as the policy-axis
        pair ``{"level": "read", "policy": "ask"}``.  The entry-policy
        equivalent puts the ask on the ``read`` entry (the only entry the
        legacy flat grant could reach; ``write`` stays denied).
        """
        session = SessionPermissions(filesystem="ask")
        workspace = WorkspaceCapabilities(filesystem_write=False)
        eff = get_effective_permissions(session, workspace)
        assert eff["filesystem"] == {"read": "ask", "write": "deny"}

    def test_git_ask_workspace_available(self):
        """Session git='ask', workspace git_available=True → read entry ask.

        Old pin: ``{"level": "read", "policy": "ask"}``.  The entry-policy
        equivalent asks on the ``read`` entry only; the commit/push entries
        stay denied.
        """
        session = SessionPermissions(git="ask")
        workspace = WorkspaceCapabilities(git_available=True)
        eff = get_effective_permissions(session, workspace)
        assert eff["git"] == {
            "commit_all_branches": "deny",
            "commit_on_feature_branches": "deny",
            "push": "deny",
            "read": "ask",
        }

    def test_git_workspace_denied(self):
        """Workspace git_available=False → every git entry denied."""
        session = SessionPermissions(git="write")
        workspace = WorkspaceCapabilities(git_available=False)
        eff = get_effective_permissions(session, workspace)
        assert eff["git"] == {
            "commit_all_branches": "deny",
            "commit_on_feature_branches": "deny",
            "push": "deny",
            "read": "deny",
        }

    def test_container_workspace_denied(self):
        """Workspace allow_docker=False + session container=True → use denied."""
        session = SessionPermissions(container=True)
        workspace = WorkspaceCapabilities(allow_docker=False)
        eff = get_effective_permissions(session, workspace)
        assert eff["container"] == {"use": "deny"}

    def test_container_both_true(self):
        """Both session and workspace allow container → use allowed."""
        session = SessionPermissions(container=True)
        workspace = WorkspaceCapabilities(allow_docker=True)
        eff = get_effective_permissions(session, workspace)
        assert eff["container"] == {"use": "allow"}

    def test_system_grain_not_emitted(self):
        """Legacy system/execution grains never reach the effective dict.

        SessionPermissions no longer declares ``system``/``execution``
        fields (permission-schema unification); the effective dict exposes
        only the ten canonical resource keys, so no ``system``-keyed gate
        look-up can ever succeed.
        """
        session = SessionPermissions()
        workspace = WorkspaceCapabilities()
        eff = get_effective_permissions(session, workspace)
        assert "system" not in eff
        assert "execution" not in eff
        assert set(eff) == {
            "filesystem", "network", "container", "git", "mcp", "host_bash",
            "ci", "credential", "visual", "ee_solver",
        }

    def test_ee_solver_default_denies_without_unknown_grant_warning(self, caplog):
        """The ee_solver default is the entry policy ``{"use": "deny"}``.

        Old pin: the ``ee_solver`` field default was the flat string
        ``'banned'``, which the entry-policy resolver rejected with a WARNING
        (``unknown session grant value 'banned' for resource 'ee_solver'``).
        The entry-policy equivalent keeps the resource fully denied while
        emitting no such warning.
        """
        caplog.set_level(logging.WARNING)
        eff = get_effective_permissions(SessionPermissions(), WorkspaceCapabilities())
        assert eff["ee_solver"] == {"use": "deny"}
        assert [
            rec.getMessage()
            for rec in caplog.records
            if "unknown session grant value" in rec.getMessage()
        ] == []


# ══════════════════════════════════════════════════════════════════════════
#  check_required_categories — direct allow / deny
# ══════════════════════════════════════════════════════════════════════════


class TestCheckRequiredCategoriesAllow:
    def test_empty_requirements(self):
        eff = {
            "filesystem": {"read": "allow", "write": "allow"},
            "network": {"use": "allow"},
            "container": {"use": "allow"},
            "git": {
                "read": "allow",
                "commit_on_feature_branches": "allow",
                "commit_all_branches": "allow",
                "push": "deny",
            },
            "host_bash": {"use": "deny"},
        }
        ok, msg = check_required_categories([], eff, "TestTool", {}, "", None)
        assert ok is True
        assert msg == ""

    def test_single_write_allowed(self):
        eff = {"filesystem": {"read": "allow", "write": "allow"}}
        ok, msg = check_required_categories(["filesystem:write"], eff, "TestTool", {}, "", None)
        assert ok is True
        assert msg == ""

    def test_network_true_allowed(self):
        # Old pin: ``["network:true"]`` against a bare True scalar.  The
        # entry form is ``["network:use"]`` against the ``{"use": ...}`` map.
        eff = {"network": {"use": "allow"}}
        ok, msg = check_required_categories(["network:use"], eff, "TestTool", {}, "", None)
        assert ok is True
        assert msg == ""

    def test_container_true_allowed(self):
        # Old pin: ``["container:true"]`` against a bare True scalar.  The
        # entry form is ``["container:use"]`` against the ``{"use": ...}`` map.
        eff = {"container": {"use": "allow"}}
        ok, msg = check_required_categories(["container:use"], eff, "TestTool", {}, "", None)
        assert ok is True
        assert msg == ""

    def test_multiple_all_allowed(self):
        eff = {
            "filesystem": {"read": "allow", "write": "allow"},
            "network": {"use": "allow"},
            "container": {"use": "allow"},
        }
        ok, msg = check_required_categories(
            ["filesystem:write", "network:use", "container:use"],
            eff,
            "TestTool",
            {},
            "",
            None,
        )
        assert ok is True
        assert msg == ""


class TestCheckRequiredCategoriesDeny:
    def test_banned_filesystem(self):
        # Old pin: flat ``"banned"`` scalar + ``"banned" in msg``.  The
        # entry-policy equivalent is a denied ``write`` entry and the exact
        # session-entry-policy refusal message.
        eff = {"filesystem": {"read": "deny", "write": "deny"}}
        ok, msg = check_required_categories(["filesystem:write"], eff, "TestTool", {}, "", None)
        assert ok is False
        assert (
            msg
            == "Permission denied: Tool requires filesystem:write, "
            "filesystem:write is denied by the session entry policy."
        )

    def test_false_network(self):
        # Old pin: bare False scalar + ``"false" in msg.lower()``.  The
        # entry-policy equivalent is a denied ``use`` entry.
        eff = {"network": {"use": "deny"}}
        ok, msg = check_required_categories(["network:use"], eff, "TestTool", {}, "", None)
        assert ok is False
        assert (
            msg
            == "Permission denied: Tool requires network:use, "
            "network:use is denied by the session entry policy."
        )

    def test_false_container(self):
        # Old pin: bare False scalar + bare truthy assertion on ``ok``.  The
        # entry-policy equivalent is a denied ``use`` entry.
        eff = {"container": {"use": "deny"}}
        ok, msg = check_required_categories(["container:use"], eff, "TestTool", {}, "", None)
        assert ok is False
        assert (
            msg
            == "Permission denied: Tool requires container:use, "
            "container:use is denied by the session entry policy."
        )

    def test_read_not_enough_for_write(self):
        eff = {"filesystem": {"read": "allow", "write": "deny"}}
        ok, msg = check_required_categories(["filesystem:write"], eff, "TestTool", {}, "", None)
        assert ok is False
        assert (
            msg
            == "Permission denied: Tool requires filesystem:write, "
            "filesystem:write is denied by the session entry policy."
        )

    def test_unknown_category(self):
        eff = {"filesystem": {"read": "allow", "write": "allow"}}
        ok, msg = check_required_categories(["unknown:true"], eff, "TestTool", {}, "", None)
        assert ok is False
        assert msg == "Permission denied: Unknown category 'unknown' required by tool."


# ══════════════════════════════════════════════════════════════════════════
#  check_required_categories — ask / prompt
# ══════════════════════════════════════════════════════════════════════════


class TestCheckRequiredCategoriesAsk:
    def test_ask_approved(self):
        """When the entry policy is 'ask' and user approves, gate returns True.

        Old pin: ``{"network": {"level": "ask", "policy": "ask"}}`` +
        ``["network:true"]``.  The entry-policy equivalent is
        ``{"network": {"use": "ask"}}`` + ``["network:use"]``.
        """
        eff = {"network": {"use": "ask"}}
        mock_event_bus = MagicMock()

        with patch("security.security_gate.queue.Queue") as mock_queue_cls:
            mock_q = MagicMock()
            mock_q.get.return_value = {"approved": True, "remember": False}
            mock_queue_cls.return_value = mock_q

            ok, msg = check_required_categories(
                ["network:use"],
                eff,
                "NetworkTool",
                {"url": "http://example.com"},
                "Makes an outbound request",
                mock_event_bus,
                agent_id="1",
                session_id="sess_1",
            )

        assert ok is True
        assert msg == ""
        # Verify event was published
        assert mock_event_bus.publish.called
        published_event = mock_event_bus.publish.call_args[0][0]
        assert published_event.data["tool_name"] == "NetworkTool"
        assert published_event.data["request_id"] is not None
        assert published_event.data["capabilities"] == ["network:use"]

    def test_ask_denied(self):
        """When the entry policy is 'ask' and user denies, gate returns False."""
        eff = {"network": {"use": "ask"}}

        with patch("security.security_gate.queue.Queue") as mock_queue_cls:
            mock_q = MagicMock()
            mock_q.get.return_value = {"approved": False, "remember": False}
            mock_queue_cls.return_value = mock_q

            ok, msg = check_required_categories(
                ["network:use"],
                eff,
                "NetworkTool",
                {},
                "Test",
                MagicMock(),
            )

        assert ok is False
        assert (
            msg
            == "Permission denied: network:use required by 'NetworkTool' "
            "\u2014 User denied the request"
        )

    def test_ask_timeout(self, monkeypatch):
        """When queue.get raises queue.Empty, gate returns timeout denial."""
        eff = {"network": {"use": "ask"}}

        # A sliced wait treats queue.Empty as "nothing in this slice", not as a
        # timeout, so the deadline must be small to reach the timeout path.
        monkeypatch.setattr("security.security_gate.PROMPT_TIMEOUT", 0.05)

        with patch("security.security_gate.queue.Queue") as mock_queue_cls:
            mock_q = MagicMock()
            mock_q.get.side_effect = queue.Empty
            mock_queue_cls.return_value = mock_q

            ok, msg = check_required_categories(
                ["network:use"],
                eff,
                "NetworkTool",
                {},
                "Test",
                MagicMock(),
            )

        assert ok is False
        assert (
            msg
            == "Permission denied: network:use required by 'NetworkTool' "
            "\u2014 security prompt timed out."
        )

    def test_ask_multiple_categories(self):
        """Multiple 'ask' entries produce a single prompt with both."""
        eff = {
            "filesystem": {"read": "allow", "write": "ask"},
            "network": {"use": "ask"},
        }

        with patch("security.security_gate.queue.Queue") as mock_queue_cls:
            mock_q = MagicMock()
            mock_q.get.return_value = {"approved": True, "remember": False}
            mock_queue_cls.return_value = mock_q

            mock_bus = MagicMock()
            ok, msg = check_required_categories(
                ["filesystem:write", "network:use"],
                eff,
                "MultiTool",
                {},
                "Needs both",
                mock_bus,
            )

        assert ok is True
        published = mock_bus.publish.call_args[0][0]
        assert published.data["capabilities"] == ["filesystem:write", "network:use"]

    def test_prompt_cleanup_after_approval(self):
        """_pending_security_requests entry is removed after the prompt resolves."""
        eff = {"network": {"use": "ask"}}

        from security.security_gate import _pending_security_requests

        with patch("queue.Queue") as mock_queue_cls:
            mock_q = MagicMock()
            mock_q.get.return_value = {"approved": True, "remember": False}
            mock_queue_cls.return_value = mock_q

            check_required_categories(
                ["network:use"],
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
        eff = {"network": {"use": "ask"}}

        with patch("security.security_gate.queue.Queue") as mock_queue_cls:
            mock_q = MagicMock()
            mock_q.get.return_value = {"approved": True, "remember": False}
            mock_queue_cls.return_value = mock_q

            mock_bus = MagicMock()
            check_required_categories(
                ["network:use"],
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
    """The host_bash ceiling branch caps entry policies on its own scale.

    host_bash tiers are entry policies on the single ``use`` entry
    (``allow`` / ``ask`` / ``deny``), NOT the shared
    ``WORKSPACE_CEILING_LEVELS`` table, so ``apply_workspace_ceiling``
    intercepts the resource before the generic rank normalisation (else an
    'allow' ceiling would hit the unknown-level fail-open path).  The rule
    under test: whenever the ceiling ranks strictly below the session entry
    policy the result is forced to the below-ask tier ``deny`` -- an 'ask'
    ceiling over an 'allow' grant must never emit 'ask' (prompts come only
    from genuine session-level 'ask' grants).  Old pin: the session/ceiling
    side was a flat scalar (``{"host_bash": "allow"}``) and the capped
    result was the flat ``"banned"``; the entry-policy equivalent is the
    ``{"use": ...}`` map pinned here.
    """

    def test_ask_ceiling_caps_allow_to_banned(self):
        result = apply_workspace_ceiling(
            {"host_bash": "ask"}, {"host_bash": {"use": "allow"}}
        )
        assert result == {"host_bash": {"use": "deny"}}

    def test_banned_ceiling_caps_allow_to_banned(self):
        result = apply_workspace_ceiling(
            {"host_bash": "banned"}, {"host_bash": {"use": "allow"}}
        )
        assert result == {"host_bash": {"use": "deny"}}

    def test_bool_false_ceiling_caps_allow_to_banned(self):
        result = apply_workspace_ceiling(
            {"host_bash": False}, {"host_bash": {"use": "allow"}}
        )
        assert result == {"host_bash": {"use": "deny"}}

    def test_allow_ceiling_keeps_allow_grant(self):
        result = apply_workspace_ceiling(
            {"host_bash": "allow"}, {"host_bash": {"use": "allow"}}
        )
        assert result == {"host_bash": {"use": "allow"}}


# ===========================================================================
#  check_required_categories -- host_bash category gate
# ===========================================================================


class TestCheckRequiredCategoriesHostBash:
    """The outer gate resolves a ``host_bash:use`` requirement against the
    effective host_bash entry policy.

    Under the entry-policy schema host_bash has a single entry (``use``), so
    the tool declares the entry form ``["host_bash:use"]`` and the gate
    compares the entry policy (allow / ask / deny) on that entry.  A bare
    ``["host_bash"]`` names the EMPTY entry, which does not exist, so it is
    now REFUSED -- previously it was silently skipped, i.e. gated nothing
    (fail-closed stays fail-closed; see the superseded pin below).
    """

    def test_allow_grain_satisfies_allow_requirement(self):
        eff = {"host_bash": {"use": "allow"}}
        ok, msg = check_required_categories(
            ["host_bash:use"], eff, "TestTool", {}, "", None
        )
        assert ok is True
        assert msg == ""

    def test_banned_grain_denies_allow_requirement(self):
        eff = {"host_bash": {"use": "deny"}}
        ok, msg = check_required_categories(
            ["host_bash:use"], eff, "TestTool", {}, "", None
        )
        assert ok is False
        assert (
            msg
            == "Permission denied: Tool requires host_bash:use, "
            "host_bash:use is denied by the session entry policy."
        )

    def test_ask_grain_without_event_bus_denies_with_approval_hint(self):
        # Old pin: the policy-axis pair + ``"interactive approval" in msg``.
        # ``use`` is not an ask-meaningful entry, so an ask entry policy is
        # refused outright with the ask-meaningful message.
        eff = {"host_bash": {"use": "ask"}}
        ok, msg = check_required_categories(
            ["host_bash:use"], eff, "TestTool", {}, "", None
        )
        assert ok is False
        assert (
            msg
            == "Permission denied: Tool requires host_bash:use, host_bash:use is "
            "set to 'ask' but ask is not meaningful for this entry "
            "(ask_meaningful:false) \u2014 no prompt can be shown for it; refused."
        )

    def test_bare_category_without_value_is_silently_skipped(self):
        """SUPERSEDED pin: a bare ``["host_bash"]`` is now REFUSED, not skipped.

        Old pin: a colon-less requirement entry was SKIPPED and returned
        ``(True, "")``.  The entry-policy equivalent of the same requirement
        names the empty entry, which does not exist, so the gate fails CLOSED.
        """
        ok, msg = check_required_categories(
            ["host_bash"], {"host_bash": {"use": "deny"}}, "TestTool", {}, "", None
        )
        assert ok is False
        assert (
            msg
            == "Permission denied: Tool requires host_bash:, Unknown entry '' "
            "for resource 'host_bash' (valid entries: use)."
        )

