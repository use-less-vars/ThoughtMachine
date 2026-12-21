"""
Permission mapping tests for the tool registration & naming cleanup.

Verifies the canonical security-gate git permission handling (the session's
``git`` grant resolves to the canonical git ENTRY MAP in the
effective-permissions dict) and the
frontend tool-list mapping (backend ``enabled_tools`` -> frontend ``tools``
list keyed by stable tool names) after the ``GitInfoTool`` -> ``GitReadTool``
/ ``git_read`` cleanup.
"""

import pytest

# NOTE (import order, do not reorder): ``web_ui.backend.config_manager`` is
# imported BEFORE ``security.security_gate`` on purpose.  Importing the security
# gate first runs its ``agent.config.defaults`` import while the gate module is
# still half-initialised; that chain reaches ``tools.workspace.worker_thread``,
# whose ``from security.security_gate import check_required_categories`` then
# raises ImportError and freezes ``GATE_AVAILABLE = False`` for the whole
# process, silently disabling the spawn-time worker permission filter for every
# test that runs later in the session (it makes
# tests/test_worker_permission_hardening.py TestSpawnResultVisibility lose
# ``removed_tools``).  Importing the config manager first lets the gate finish
# initialising before the worker modules load.
from web_ui.backend.config_manager import backend_to_frontend_config
from security.security_gate import (
    check_required_categories,
    get_effective_permissions,
    split_git_permission,
)
from thoughtmachine.security import SessionPermissions
from thoughtmachine.workspace_capabilities import WorkspaceCapabilities


def _tools_by_name(cfg):
    """Return ``{tool_name: entry}`` from a frontend config's ``tools`` list."""
    return {t["name"]: t for t in cfg["tools"]}


class TestSplitGitPermission:
    """The merged ``git`` level splits into (git_read, git_write) sub-levels."""

    @pytest.mark.parametrize(
        "level,expected",
        [
            (False, (False, False)),
            (None, (False, False)),
            ("banned", ("banned", "banned")),
            ("ask", ("ask", "ask")),
            ("read", ("read", "banned")),
            ("write", ("write", "write")),
            ("full", ("full", "full")),
            ("BANNED", ("banned", "banned")),  # case-insensitive
            ("unknown_level", (False, False)),  # unknown -> fail closed
        ],
    )
    def test_table(self, level, expected):
        assert split_git_permission(level) == expected


class TestEffectivePermissionsGitSplit:
    """get_effective_permissions carries the canonical ``git`` ENTRY MAP.

    The session's legacy ``git`` LEVEL is an accepted INPUT: it migrates to
    exactly the entries it granted today and never widens (``git: "write"``
    does NOT grant ``push``).  What the effective dict carries is the entry
    map ``{entry: policy}``, naming every git entry (an absent entry is deny).
    """

    def _eff(self, git_level):
        return get_effective_permissions(
            SessionPermissions(git=git_level), WorkspaceCapabilities()
        )

    def test_read_passthrough(self):
        eff = self._eff("read")
        assert eff["git"] == {
            "read": "allow",
            "commit_on_feature_branches": "deny",
            "commit_all_branches": "deny",
            "push": "deny",
        }

    def test_write_passthrough(self):
        eff = self._eff("write")
        assert eff["git"] == {
            "read": "allow",
            "commit_on_feature_branches": "allow",
            "commit_all_branches": "allow",
            "push": "deny",
        }

    def test_banned_passthrough(self):
        eff = self._eff("banned")
        assert eff["git"] == {
            "read": "deny",
            "commit_on_feature_branches": "deny",
            "commit_all_branches": "deny",
            "push": "deny",
        }

    def test_write_on_feature_branch_passthrough(self):
        eff = self._eff("write_on_feature_branch")
        assert eff["git"] == {
            "read": "allow",
            "commit_on_feature_branches": "allow",
            "commit_all_branches": "deny",
            "push": "deny",
        }

    def test_workspace_git_unavailable_fail_closed(self):
        eff = get_effective_permissions(
            SessionPermissions(git="read"),
            WorkspaceCapabilities(git_available=False),
        )
        assert eff["git"] == {
            "read": "deny",
            "commit_on_feature_branches": "deny",
            "commit_all_branches": "deny",
            "push": "deny",
        }

    def test_workspace_defaults_are_permissive(self):
        caps = WorkspaceCapabilities()
        assert caps.git_available is True
        assert caps.allow_network is True
        assert caps.allow_docker is True
        assert caps.filesystem_write is True


class TestCheckRequiredCategories:
    """The gate honours the split sub-categories (no interactive prompts)."""

    def _eff_read(self):
        return get_effective_permissions(
            SessionPermissions(git="read"), WorkspaceCapabilities()
        )

    def test_git_write_denied_on_read_session(self):
        eff = self._eff_read()
        allowed, msg = check_required_categories(
            ["git:commit_on_feature_branches"],
            eff,
            "GitWriteTool",
            {},
            "git write",
            event_bus=None,
        )
        assert allowed is False
        assert "git:commit_on_feature_branches" in msg

    def test_git_read_allowed_on_read_session(self):
        eff = self._eff_read()
        allowed, msg = check_required_categories(
            ["git:read"], eff, "GitReadTool", {}, "git read", event_bus=None
        )
        assert allowed is True
        assert msg == ""

    def test_git_write_allowed_on_write_session(self):
        eff = get_effective_permissions(
            SessionPermissions(git="write"), WorkspaceCapabilities()
        )
        allowed, msg = check_required_categories(
            ["git:commit_on_feature_branches"],
            eff,
            "GitWriteTool",
            {},
            "git write",
            event_bus=None,
        )
        assert allowed is True
        assert msg == ""


class TestFrontendToolMapping:
    """backend_to_frontend_config emits stable tool names for the UI."""

    def test_stable_names_in_custom_mode(self):
        cfg = backend_to_frontend_config(
            {
                "mode": "custom",
                "enabled_tools": ["Respond", "git_read", "host_bash"],
                "session_permissions": {},
            }
        )
        tools = _tools_by_name(cfg)
        assert "git_read" in tools
        assert tools["git_read"]["enabled"] is True
        assert "GitInfoTool" not in tools
        assert "git_write" in tools
        assert tools["git_write"]["enabled"] is False
        assert tools["host_bash"]["enabled"] is True
        assert (
            tools["host_bash"]["disabled_reason"]
            == "requires host_bash permission ask or allow"
        )
        assert tools["host_bash"]["permission_level"] is None

    def test_legacy_class_name_normalized(self):
        cfg = backend_to_frontend_config(
            {"enabled_tools": ["Respond", "GitInfoTool"]}
        )
        tools = _tools_by_name(cfg)
        assert tools["git_read"]["enabled"] is True

    def test_host_bash_disabled_reason_when_no_grain(self):
        """No host_bash grain in session_permissions -> tool listed with a reason."""
        cfg = backend_to_frontend_config(
            {
                "mode": "custom",
                "enabled_tools": ["host_bash"],
                "session_permissions": {},
            }
        )
        tools = _tools_by_name(cfg)
        assert tools["host_bash"]["enabled"] is True
        assert (
            tools["host_bash"]["disabled_reason"]
            == "requires host_bash permission ask or allow"
        )
        assert tools["host_bash"]["permission_level"] is None

    def test_host_bash_enabled_when_grain_allow(self):
        """host_bash grain 'allow' -> no disabled reason and level surfaced."""
        cfg = backend_to_frontend_config(
            {
                "mode": "custom",
                "enabled_tools": ["host_bash"],
                "session_permissions": {"host_bash": "allow"},
            }
        )
        tools = _tools_by_name(cfg)
        assert tools["host_bash"]["disabled_reason"] is None
        assert tools["host_bash"]["permission_level"] == "allow"

    def test_host_bash_grain_full_disabled_and_surfaced(self):
        """'full' is not a valid host_bash grain (ask/allow only): the tool is
        listed with the disabled reason while the configured grain is still
        surfaced as the permission level."""
        cfg = backend_to_frontend_config(
            {
                "mode": "custom",
                "enabled_tools": ["host_bash"],
                "session_permissions": {"host_bash": "full"},
            }
        )
        tools = _tools_by_name(cfg)
        assert (
            tools["host_bash"]["disabled_reason"]
            == "requires host_bash permission ask or allow"
        )
        assert tools["host_bash"]["permission_level"] == "full"
