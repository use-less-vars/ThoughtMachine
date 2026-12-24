"""test_git_write_filesystem_binding.py -- git:write binds the filesystem grain.

Ruling under test: a git write mutates the working tree, so ``git:write``
requires a write-capable ``filesystem`` grain as well. This is an ADDITIONAL
gate applied ON TOP of the pre-existing ``git:write`` check (no existing check
is weakened).

Coverage:

* (a) a session with ``filesystem:read`` + ``git:write`` is REFUSED, both at
  the outer category gate and at the tool's ``execute()`` entry point.
* (b) a session with ``filesystem:write`` + ``git:write`` is ALLOWED.
* (c) the refusal message names the missing grain (``filesystem:write``) and
  the session's actual grain.
* (d) a ``git:read`` operation is still ALLOWED under ``filesystem:read``
  (reads carry no filesystem:write requirement).
* ``get_required_categories`` advertises ``filesystem:write`` for every write
  op alongside the git ENTRY that op spends (design §1.4: the flat
  ``git:write`` requirement is retired).  The entry is chosen PER OPERATION:
  ``init`` / ``branch_delete`` / ``worktree_remove`` spend the stronger
  ``git:commit_all_branches``; every other write op spends the narrower
  ``git:commit_on_feature_branches`` (its branch restriction is enforced
  tool-side); the params-falsy default is the entry expansion of the old
  ``git:write``: read + commit_on_feature_branches + commit_all_branches.

All git subprocess execution is mocked/absent: no real git binary is required.
"""

from pathlib import Path

import pytest
from unittest import mock

from security.security_gate import check_required_categories
from tools.git_write_tool import GitWriteTool


def _tool(**params):
    """A GitWriteTool pre-wired for a stage op (no git subprocess needed to
    reach the filesystem grain gate)."""
    defaults = {"operation": "stage", "file_path": ["a.txt"]}
    defaults.update(params)
    return GitWriteTool(**defaults)


# --- get_required_categories advertises filesystem:write ------------------

@pytest.mark.parametrize(
    "op",
    [
        "commit", "init", "branch_create", "checkout", "stage", "unstage",
        "worktree_add", "branch_delete", "worktree_remove", "stash_push",
        "stash_pop",
    ],
)
def test_get_required_categories_requires_filesystem_write(op):
    cats = GitWriteTool.get_required_categories({"operation": op})
    # Each requirement names ONE entry of the git grain and the entry is now
    # chosen PER OPERATION (the op-specific gate): the DESTRUCTIVE ops
    # (init / branch_delete / worktree_remove) spend the stronger
    # ``git:commit_all_branches``, every other write op spends the narrower
    # ``git:commit_on_feature_branches`` (whose branch restriction is enforced
    # tool-side at execute() time).
    expected = (
        "git:commit_all_branches"
        if op in ("init", "branch_delete", "worktree_remove")
        else "git:commit_on_feature_branches"
    )
    assert cats == [expected, "filesystem:write"]


def test_get_required_categories_clone_requires_filesystem_and_network():
    assert GitWriteTool.get_required_categories({"operation": "clone"}) == [
        "git:read", "filesystem:write", "network:use",
    ]


def test_get_required_categories_legacy_default_when_params_falsy():
    # Existing behaviour preserved when params are falsy: the requirement is
    # the ENTRY expansion of the retired ``git:write`` (read +
    # commit_on_feature_branches + commit_all_branches, never push).
    assert GitWriteTool.get_required_categories() == [
        "git:read", "git:commit_on_feature_branches", "git:commit_all_branches",
    ]
    assert GitWriteTool.get_required_categories({}) == [
        "git:read", "git:commit_on_feature_branches", "git:commit_all_branches",
    ]


# --- (a)/(b)/(c) tool-level filesystem grain gate ------------------------

def test_tool_refuses_git_write_under_filesystem_read():
    """(a): filesystem:read + git:write -> refused before any git call."""
    tool = _tool(effective_permissions={"git": "write", "filesystem": "read"})
    with mock.patch.object(tool, "_run_git", side_effect=AssertionError("git ran")):
        result = tool.execute()
    assert result.startswith("Error: git:write requires filesystem:write")
    # (c): the message names the missing grain AND the session's actual grain.
    assert "filesystem:write" in result
    assert "this session has filesystem:read" in result


def test_tool_refuses_git_write_when_filesystem_grain_absent():
    """A session with no filesystem key at all fails closed (label 'none')."""
    tool = _tool(effective_permissions={"git": "write"})
    result = tool.execute()
    assert result.startswith("Error: git:write requires filesystem:write")
    assert "this session has filesystem:none" in result


def test_tool_allows_git_write_under_filesystem_write():
    """(b): filesystem:write + git:write -> the filesystem grain gate passes
    and execute() proceeds past it to the operation dispatch."""
    tool = _tool(effective_permissions={"git": "write", "filesystem": "write"})
    assert tool._filesystem_write_allowed() is True
    # execute() must NOT short-circuit with the filesystem grain error; stub
    # the repo/op layer so no real git subprocess is needed.
    with mock.patch.object(tool, "_git_repo_root", return_value=Path("/workspace")), \
            mock.patch.object(tool, "_git_stage", return_value="ok") as stage:
        result = tool.execute()
    assert result == "ok"
    stage.assert_called_once()


def test_full_is_not_a_filesystem_level_and_fails_closed():
    """``full`` is mcp's top tier, NOT a filesystem level.

    Per-grain ordering: a token that is no tier of the ``filesystem`` ladder
    satisfies nothing, so ``git:write`` under ``filesystem: "full"`` is
    REFUSED (fail-closed) instead of being granted by a flat cross-grain rank.
    """
    tool = _tool(effective_permissions={"git": "write", "filesystem": "full"})
    assert tool._filesystem_write_allowed() is False


def test_tool_allows_git_write_under_filesystem_ask():
    # The ``ask`` POLICY rides the ``write`` entry itself: an ask is PROMPT,
    # which this secondary check allows because the outer ToolExecutor gate
    # already prompted and approved the call.  (A legacy two-axis pair
    # ``{"level": "read", "policy": "ask"}`` is NOT this grant: it asks on the
    # ``read`` entry only and leaves ``write`` denied.)
    tool = _tool(
        effective_permissions={"git": "write", "filesystem": {"write": "ask"}}
    )
    assert tool._filesystem_write_allowed() is True


# --- (a)/(b)/(d) outer category gate -------------------------------------

def test_gate_refuses_git_write_under_filesystem_read():
    """(a)+(c): the outer gate refuses and names the missing grain."""
    # SUPERSEDES the legacy ``git:write`` requirement + flat scalar grants:
    # the requirement is the git ENTRY the write spends and the effective
    # profile is the per-entry policy map (design §1.4).
    ok, msg = check_required_categories(
        ["git:commit_all_branches", "filesystem:write"],
        {
            "git": {
                "read": "allow",
                "commit_on_feature_branches": "allow",
                "commit_all_branches": "allow",
                "push": "deny",
            },
            "filesystem": {"read": "allow", "write": "deny"},
        },
        "GitWriteTool", {}, "write git", event_bus=None,
    )
    assert ok is False
    assert "filesystem:write" in msg


def test_gate_allows_git_write_under_filesystem_write():
    """(b): the outer gate allows when both grains are write-capable."""
    ok, msg = check_required_categories(
        ["git:commit_all_branches", "filesystem:write"],
        {
            "git": {
                "read": "allow",
                "commit_on_feature_branches": "allow",
                "commit_all_branches": "allow",
                "push": "deny",
            },
            "filesystem": {"read": "allow", "write": "allow"},
        },
        "GitWriteTool", {}, "write git", event_bus=None,
    )
    assert ok is True and msg == ""


def test_gate_git_read_allowed_under_filesystem_read():
    """(d): a git READ needs no filesystem:write and passes under read-only."""
    ok, msg = check_required_categories(
        ["git:read"],
        {"git": "read", "filesystem": "read"},
        "GitInfoTool", {}, "read git", event_bus=None,
    )
    assert ok is True and msg == ""
