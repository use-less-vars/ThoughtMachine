"""
Worker permission pass-through in WorkerThread._build_agent_config().

The SESSION permission profile IS the worker's permission profile: the worker
carries no permissions of its own (the declared worker footprint layer was
deleted), so the session dict is copied verbatim into the AgentConfig-bound
``session_permissions`` -- nothing is merged on top of it.  A declared
``permission_footprint`` / ``worker_permissions`` in a worker definition is
dead config: it can neither narrow a wider session grant nor widen a narrower
one, and it can never fill in a category the session does not expose (the gate
resolves an absent category fail-closed).

Canonical permission schema (permission-schema unification):
  Exactly the ``security.resource_catalog.RESOURCE_CATALOG`` categories:
  container | network | filesystem | git | mcp | host_bash | ci | credential
  | visual.  The legacy ``system``/``execution`` categories and the split
  ``git_read``/``git_write`` grains no longer exist; any legacy grain is
  stripped at the AgentConfig boundary
  (``_canonicalize_session_permissions``), which still canonicalises the
  SESSION dict.
"""

from __future__ import annotations

_WS = "ws-test"

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from tools.workspace.worker import (
    _WORKER_BLOCKLIST,
    DEFAULT_WORKER_SYSTEM_PROMPT,
    WorkerThread,
)
from tools.workspace.worker_thread import _canonicalize_session_permissions
from tools import SIMPLIFIED_TOOL_CLASSES


class TestCanonicalizeSessionPermissions:
    """Direct tests of the AgentConfig-boundary canonicalization."""

    def test_strips_legacy_grains(self):
        merged = {
            "container": False,
            "filesystem": "read",
            "git_read": "read",
            "git_write": "write",
            "system": "banned",
            "execution": None,
        }
        assert _canonicalize_session_permissions(merged) == {
            "container": False,
            "filesystem": "read",
        }

    def test_keeps_canonical_categories(self):
        merged = {
            "container": False,
            "network": "banned",
            "filesystem": "read",
            "git": "write_on_feature_branch",
            "mcp": "banned",
            "host_bash": "ask",
        }
        assert _canonicalize_session_permissions(merged) == merged

    def test_non_dict_passthrough(self):
        assert _canonicalize_session_permissions(None) is None


@pytest.fixture
def _mock_agent_config():
    """Patch AgentConfig inside worker_thread.py so _build_agent_config returns a mock.

    Injects a stub module into sys.modules so the lazy import inside
    _build_agent_config (``from agent.config.models import AgentConfig``)
    succeeds without triggering the full ``agent`` package import chain
    (which requires optional dependencies like fast_json_repair).
    """
    mock_module = MagicMock()
    mock_cfg = MagicMock()
    mock_cfg.session_permissions = {}
    mock_module.AgentConfig = MagicMock(return_value=mock_cfg)

    old_module = sys.modules.get("agent.config.models")
    sys.modules["agent.config.models"] = mock_module

    yield mock_module.AgentConfig

    # Restore the original module so other tests are not affected
    if old_module is not None:
        sys.modules["agent.config.models"] = old_module
    else:
        del sys.modules["agent.config.models"]


def make_worker_thread(
    workspace_dir: Path,
    definition: dict,
    session_permissions: dict | None = None,
) -> WorkerThread:
    """Create a WorkerThread against a real, per-test worker directory.

    ``WorkerThread.__init__`` allocates the generation sidecar on real disk, so
    the worker dir must be a real path (the test's own ``tmp_path``).  These
    tests only assert on the permission merge built after that point.
    """
    return WorkerThread(workspace_id=_WS, 
        name="test-worker",
        definition=definition,
        agent_config={
            "provider": "test-provider",
            "model": "test-model",
        },
        workspace_dir=workspace_dir,
        session_permissions=session_permissions or {},
        project_root="/tmp",
    )


class TestWorkerPermissionsMergeIntegration:
    """Integration tests via _build_agent_config."""

    def test_session_ceiling_enforced(self, tmp_path, _mock_agent_config):
        """The SESSION profile is passed through verbatim -- nothing is merged in.

        INVERTED, not weakened: the worker's declared ``permission_footprint``
        (container=True, network=write) used to be merged in; it is dead config
        now, so the AgentConfig-bound dict is exactly the session dict.  A
        category the session does not expose is NEVER invented, and the
        worker cannot widen ``container`` to True.
        """
        session_perms = {"container": False, "filesystem": "read"}
        definition = {
            "name": "test-worker",
            "permission_footprint": {
                "container": True,
                "network": "write",
                "execution": "full",
            },
        }
        wt = make_worker_thread(tmp_path, definition, session_perms)

        with patch.object(wt, "_agent_config_dict", {"provider": "test", "model": "test"}):
            wt._build_agent_config()

        call_kwargs = _mock_agent_config.call_args[1]
        merged = call_kwargs.get("session_permissions", {})
        assert merged == {
            "container": False,
            "filesystem": "read",
        }, f"Expected the session profile unchanged, got {merged}"
        # The footprint can neither widen (container) nor fill a gap (network).
        assert "network" not in merged
        assert "execution" not in merged

    def test_worker_can_strengthen(self, tmp_path, _mock_agent_config):
        """A footprint cannot make the worker STRICTER than the session either.

        INVERTED, not weakened: the worker has no permission profile of its
        own, so a ``filesystem: read`` footprint on a ``write`` session leaves
        the SESSION value in place.
        """
        session_perms = {"container": True, "filesystem": "write", "git": "write"}
        definition = {
            "name": "test-worker",
            "permission_footprint": {"filesystem": "read", "execution": "deny"},
        }
        wt = make_worker_thread(tmp_path, definition, session_perms)

        with patch.object(wt, "_agent_config_dict", {"provider": "test", "model": "test"}):
            wt._build_agent_config()

        call_kwargs = _mock_agent_config.call_args[1]
        merged = call_kwargs.get("session_permissions", {})
        assert merged == {
            "container": True,
            "filesystem": "write",
            "git": "write",
        }, f"Expected the session profile unchanged, got {merged}"
        assert "execution" not in merged

    def test_backward_compat_worker_permissions_key(self, tmp_path, _mock_agent_config):
        """The legacy 'worker_permissions' key is accepted but has NO effect.

        INVERTED, not weakened: the alias used to be merged in when
        ``permission_footprint`` was absent; it is dead config now, so the
        SESSION value survives.
        """
        session_perms = {"container": False, "filesystem": "read"}
        definition = {
            "name": "test-worker",
            "worker_permissions": {"filesystem": "none", "execution": "deny"},
        }
        wt = make_worker_thread(tmp_path, definition, session_perms)

        with patch.object(wt, "_agent_config_dict", {"provider": "test", "model": "test"}):
            wt._build_agent_config()

        call_kwargs = _mock_agent_config.call_args[1]
        merged = call_kwargs.get("session_permissions", {})
        assert merged == {
            "container": False,
            "filesystem": "read",
        }, f"Expected the session profile unchanged, got {merged}"
        assert "execution" not in merged

    def test_no_permission_footprint(self, tmp_path, _mock_agent_config):
        """When worker has neither permission_footprint nor worker_permissions, session permissions pass through unchanged."""
        session_perms = {"container": False, "filesystem": "read"}
        definition = {"name": "test-worker"}
        wt = make_worker_thread(tmp_path, definition, session_perms)

        with patch.object(wt, "_agent_config_dict", {"provider": "test", "model": "test"}):
            wt._build_agent_config()

        call_kwargs = _mock_agent_config.call_args[1]
        merged = call_kwargs.get("session_permissions", {})
        assert merged == {
            "container": False,
            "filesystem": "read",
        }, f"Expected unchanged session permissions, got {merged}"

    def test_worker_cannot_fill_gap(self, tmp_path, _mock_agent_config):
        """A category absent from the session is never invented by a footprint.

        INVERTED, not weakened: ``network`` is absent from the session, so the
        worker config carries no ``network`` key at all (the gate resolves it
        fail-closed); the footprint's ``network: write`` is dead config and the
        legacy ``execution`` grain is stripped.
        """
        session_perms = {"filesystem": "read"}
        definition = {
            "name": "test-worker",
            "permission_footprint": {"network": "write", "execution": "allow"},
        }
        wt = make_worker_thread(tmp_path, definition, session_perms)

        with patch.object(wt, "_agent_config_dict", {"provider": "test", "model": "test"}):
            wt._build_agent_config()

        call_kwargs = _mock_agent_config.call_args[1]
        merged = call_kwargs.get("session_permissions", {})
        assert merged == {
            "filesystem": "read",
        }, f"Expected no invented category, got {merged}"
        assert "execution" not in merged

    def test_default_tool_set(self, tmp_path, _mock_agent_config):
        """When definition has no 'tools', enabled_tools = SIMPLIFIED_TOOL_CLASSES minus blocklist."""
        definition = {"name": "test-worker"}
        wt = make_worker_thread(tmp_path, definition)

        with patch.object(wt, "_agent_config_dict", {"provider": "test", "model": "test"}):
            wt._build_agent_config()

        call_kwargs = _mock_agent_config.call_args[1]
        enabled = call_kwargs.get("enabled_tools", [])
        expected = [
            cls.__name__ for cls in SIMPLIFIED_TOOL_CLASSES
            if cls.__name__ not in _WORKER_BLOCKLIST
        ]
        assert enabled == expected, (
            f"Expected enabled_tools to match SIMPLIFIED_TOOL_CLASSES minus blocklist, "
            f"got {set(enabled) ^ set(expected)} difference"
        )

    def test_default_system_prompt(self, tmp_path, _mock_agent_config):
        """When definition has no system_prompt, DEFAULT_WORKER_SYSTEM_PROMPT is used."""
        definition = {"name": "test-worker"}
        wt = make_worker_thread(tmp_path, definition)

        with patch.object(wt, "_agent_config_dict", {"provider": "test", "model": "test"}):
            wt._build_agent_config()

        call_kwargs = _mock_agent_config.call_args[1]
        prompt = call_kwargs.get("system_prompt", "")
        assert prompt == DEFAULT_WORKER_SYSTEM_PROMPT, (
            f"Expected DEFAULT_WORKER_SYSTEM_PROMPT, got {prompt[:80]!r}..."
        )
