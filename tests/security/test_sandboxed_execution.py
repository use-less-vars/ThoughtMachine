"""
SandboxedExecution contract tests.

Verifies the hardened subprocess runner:
1. Rejects shell metacharacters in arguments (no shell injection).
2. Denies commands whose required permission category is not satisfied.
3. Strips the ambient environment (HOME/PATH) by default.
4. Allows safe commands through with a clean return code.
5. Enforces the caller-supplied timeout.
6. Passes through extra environment variables.

Each test builds the runner with a fully-populated 6-key session permission
dict and no logger (audit logging is a separate concern).
"""

import os
import subprocess

import pytest

from security.sandboxed_execution import SandboxedExecution

# Fully-populated session permission dict (6 categories).
FULL_PERMISSIONS = {
    "git": "read",
    "container": False,
    "network": "banned",
    "filesystem": "read",
    "system": "read",
    "execution": "banned",
}


@pytest.mark.parametrize("arg", ["a;b", "a|b", "a&&b", "a||b", "$(id)", "`id`"])
def test_rejects_shell_metacharacters(arg):
    """Shell metacharacters in a single argument must raise ValueError."""
    runner = SandboxedExecution(session_permissions=FULL_PERMISSIONS, logger=None)
    with pytest.raises(ValueError):
        runner.run(["echo", arg])


def test_rejects_missing_permission():
    """A git:write requirement with only git:read allowed must be denied."""
    runner = SandboxedExecution(session_permissions=FULL_PERMISSIONS, logger=None)
    with pytest.raises(PermissionError):
        runner.run(["echo", "hi"], required_category="git:write")


def test_strips_environment():
    """Default execution must not leak the ambient HOME or PATH."""
    runner = SandboxedExecution(session_permissions=FULL_PERMISSIONS, logger=None)
    result = runner.run(["env"])
    assert "HOME=/dev/null" in result.stdout
    assert os.environ["PATH"] not in result.stdout


def test_allows_safe_command():
    """A plain safe command must run and produce its output."""
    runner = SandboxedExecution(session_permissions=FULL_PERMISSIONS, logger=None)
    result = runner.run(["echo", "hello"])
    assert result.returncode == 0
    assert result.stdout == "hello\n"


def test_respects_timeout():
    """A command exceeding the timeout must raise TimeoutExpired."""
    runner = SandboxedExecution(session_permissions=FULL_PERMISSIONS, logger=None)
    with pytest.raises(subprocess.TimeoutExpired):
        runner.run(["sleep", "60"], timeout=1)


def test_passes_extra_env():
    """extra_env must be visible to the child process."""
    runner = SandboxedExecution(session_permissions=FULL_PERMISSIONS, logger=None)
    result = runner.run(
        ["sh", "-c", "echo $REG_TEST_VAR"],
        extra_env={"REG_TEST_VAR": "hello"},
    )
    assert "hello" in result.stdout


# ── ENTRY-MAP grants (the canonical session-grant shape) ───────────────────────
#
# A session grant map is an ENTRY map: ``{resource: {entry: policy}}``.  The
# legacy tier parser read that whole mapping as one level token and refused, so
# a session that DID grant the entry was denied.  The decision now belongs to
# ``evaluate_entry_policy`` -- on the ONE entry the requirement names, through
# the gate's own retired-scalar table (``git:write`` ->
# ``commit_on_feature_branches``).  Every expectation below is a LITERAL.

ENTRY_MAP_PERMISSIONS = {
    "git": {"read": "allow", "commit_on_feature_branches": "allow"},
    "mcp": {"connect": "allow"},
    "filesystem": {"read": "allow", "write": "deny"},
    "container": {"use": "deny"},
    "network": {"use": "deny"},
    "host_bash": {"use": "deny"},
}


def test_entry_map_grant_passes_the_entry_it_grants():
    """A granted entry-map entry must PASS (the old code refused it)."""
    runner = SandboxedExecution(
        session_permissions=ENTRY_MAP_PERMISSIONS, logger=None
    )
    result = runner.run(["echo", "hi"], required_category="git:read")
    assert result.returncode == 0
    assert result.stdout == "hi\n"


def test_entry_map_grant_passes_the_legacy_git_write_requirement():
    """``git:write`` names the ``commit_on_feature_branches`` entry."""
    runner = SandboxedExecution(
        session_permissions=ENTRY_MAP_PERMISSIONS, logger=None
    )
    result = runner.run(["echo", "hi"], required_category="git:write")
    assert result.returncode == 0


def test_entry_map_grants_no_entry_it_did_not_name():
    """One entry never implies another: unnamed ``git:push`` is denied."""
    runner = SandboxedExecution(
        session_permissions=ENTRY_MAP_PERMISSIONS, logger=None
    )
    with pytest.raises(PermissionError) as excinfo:
        runner.run(["echo", "hi"], required_category="git:push")
    assert str(excinfo.value) == (
        "Permission denied: requires git:push, entry_policy layer: "
        "git:push is denied by the session entry policy."
    )


def test_entry_map_deny_policy_refuses():
    """An explicit ``deny`` on the required entry refuses, naming the layer."""
    perms = dict(ENTRY_MAP_PERMISSIONS, git={"read": "deny"})
    runner = SandboxedExecution(session_permissions=perms, logger=None)
    with pytest.raises(PermissionError) as excinfo:
        runner.run(["echo", "hi"], required_category="git:read")
    assert str(excinfo.value) == (
        "Permission denied: requires git:read, entry_policy layer: "
        "git:read is denied by the session entry policy."
    )


def test_entry_map_ask_policy_refuses_without_a_prompt():
    """A worker has no user to ask: ``ask`` refuses like a refusal."""
    perms = dict(ENTRY_MAP_PERMISSIONS, git={"read": "ask"})
    runner = SandboxedExecution(session_permissions=perms, logger=None)
    with pytest.raises(PermissionError) as excinfo:
        runner.run(["echo", "hi"], required_category="git:read")
    assert str(excinfo.value) == (
        "Permission denied: requires git:read, entry_policy layer: "
        "git:read is set to 'ask' \u2014 requires interactive approval; not "
        "available in worker context."
    )


def test_entry_map_unknown_entry_name_grants_nothing():
    """A policy for a name nothing declares grants nothing (fail closed)."""
    perms = dict(ENTRY_MAP_PERMISSIONS, git={"red": "allow"})
    runner = SandboxedExecution(session_permissions=perms, logger=None)
    with pytest.raises(PermissionError) as excinfo:
        runner.run(["echo", "hi"], required_category="git:read")
    assert str(excinfo.value) == (
        "Permission denied: requires git:read, entry_policy layer: "
        "git:read is denied by the session entry policy."
    )


def test_entry_map_malformed_policy_fails_closed():
    """A policy token outside ENTRY_POLICIES denies that entry."""
    perms = dict(ENTRY_MAP_PERMISSIONS, git={"read": ["allow"]})
    runner = SandboxedExecution(session_permissions=perms, logger=None)
    with pytest.raises(PermissionError) as excinfo:
        runner.run(["echo", "hi"], required_category="git:read")
    assert str(excinfo.value) == (
        "Permission denied: requires git:read, entry_policy layer: "
        "git:read is denied by the session entry policy."
    )


def test_entry_map_empty_map_fails_closed():
    """An entry map that grants nothing denies (absent entry = deny)."""
    perms = dict(ENTRY_MAP_PERMISSIONS, git={})
    runner = SandboxedExecution(session_permissions=perms, logger=None)
    with pytest.raises(PermissionError):
        runner.run(["echo", "hi"], required_category="git:read")


def test_entry_map_requirement_naming_no_declared_entry_is_refused():
    """A requirement with no entry to decide on refuses in the vocab layer."""
    runner = SandboxedExecution(
        session_permissions=ENTRY_MAP_PERMISSIONS, logger=None
    )
    with pytest.raises(PermissionError) as excinfo:
        runner.run(["echo", "hi"], required_category="git:frobnicate")
    assert str(excinfo.value) == (
        "Permission denied: requires git:frobnicate, git:frobnicate names no "
        "declared git entry (vocab layer; valid entries: read, "
        "commit_on_feature_branches, commit_all_branches, push)"
    )


def test_entry_map_grant_passes_mcp_connect():
    """The MCP path (``mcp:connect`` is itself a declared entry) passes."""
    runner = SandboxedExecution(
        session_permissions=ENTRY_MAP_PERMISSIONS, logger=None
    )
    result = runner.run(["echo", "hi"], required_category="mcp:connect")
    assert result.returncode == 0


def test_legacy_scalar_grant_path_is_unchanged():
    """A retired scalar grant keeps the legacy tier decision."""
    runner = SandboxedExecution(session_permissions={"git": "write"}, logger=None)
    result = runner.run(["echo", "hi"], required_category="git:write")
    assert result.returncode == 0
