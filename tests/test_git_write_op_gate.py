"""test_git_write_op_gate.py -- the git_write gate is OP-SPECIFIC.

Contract under test (decision: the tool declares the NARROWER entry when it
applies, and no entry implies another):

* The ``git`` ENTRY a write SPENDS is chosen PER OPERATION
  (``_GIT_OP_STRONG_ENTRY`` / ``_GIT_OP_DEFAULT_ENTRY``):
    - ``push``                                -> ``push``
    - ``clone`` / ``fetch`` / ``pull``         -> ``read``
    - ``branch_delete`` / ``worktree_remove``  -> ``commit_all_branches``
    - every other write op (commit, stage, checkout, ...) ->
      ``commit_on_feature_branches`` (the feature-branch restriction is
      enforced tool-side at execute() time, not at the outer gate).
* ``_git_write_allowed()`` asks the entry THIS op spends plus any entry
  STRONGER than it, and nothing else: a ``write_on_feature_branch`` session
  (``commit_on_feature_branches: allow``) passes for the feature-branch ops and
  is REFUSED for ``push``, ``branch_delete`` and ``worktree_remove``; a
  ``push`` grant authorizes push alone; a ``read`` grant authorizes no write.
* The OUTER gate (``security.security_gate.check_required_categories``) admits
  a session whose git grain is the wofb entry map for
  ``git:commit_on_feature_branches`` and refuses it for
  ``git:commit_all_branches`` / ``git:push``.

All git subprocess execution is mocked/absent: no real git binary is required.
"""

import typing

import pytest

from security.resource_catalog import ENTRY_VOCAB
from security.security_gate import (
    check_required_categories,
    get_effective_permissions,
)
from thoughtmachine.security import SessionPermissions
from thoughtmachine.workspace_capabilities import WorkspaceCapabilities
from tools.git_write_tool import (
    GitWriteTool,
    _GIT_ENTRY_AUTHORIZERS,
    _GIT_OP_DEFAULT_ENTRY,
    _GIT_OP_FEATURE_BRANCH_ENTRY,
    _GIT_OP_STRONG_ENTRY,
)

_FULL_CAPS = WorkspaceCapabilities()

# Every operation the tool's own Literal accepts -- the mutation guard below
# breaks if a NEW op is added without being classified by the table.
_ALL_OPS = list(typing.get_args(GitWriteTool.model_fields["operation"].annotation))

# Ops a ``write_on_feature_branch`` grant MUST be able to reach (they do not
# destroy a ref or a worktree, and their branch restriction is tool-side).
_WOFB_OPS = [
    "commit", "stage", "checkout", "worktree_add", "stash_push", "stash_pop",
    "stash_drop", "restore_path", "branch_create", "unstage",
]

# Ops which require the STRONGER ``commit_all_branches`` grant.
_STRONG_OPS = ["init", "branch_delete", "worktree_remove"]

_WOFB_MAP = {
    "read": "allow",
    "commit_on_feature_branches": "allow",
    "commit_all_branches": "deny",
    "push": "deny",
}
_CAB_MAP = {
    "read": "allow",
    "commit_on_feature_branches": "allow",
    "commit_all_branches": "allow",
    "push": "deny",
}
_PUSH_MAP = {
    "read": "allow",
    "commit_on_feature_branches": "deny",
    "commit_all_branches": "deny",
    "push": "allow",
}
_READ_MAP = {
    "read": "allow",
    "commit_on_feature_branches": "deny",
    "commit_all_branches": "deny",
    "push": "deny",
}


def _tool(git_map, operation, **params):
    """A GitWriteTool with an entry-map git grant and a writable filesystem."""
    return GitWriteTool(
        operation=operation,
        file_path=["note.txt"],
        message="agent commit",
        effective_permissions={
            "git": dict(git_map),
            "filesystem": {"read": "allow", "write": "allow"},
        },
        **params,
    )


def _eff(git, filesystem="write"):
    return get_effective_permissions(
        SessionPermissions(git=git, filesystem=filesystem), _FULL_CAPS
    )


# ── The op -> entry table ──────────────────────────────────────────────────

def test_every_supported_op_is_classified_and_spends_a_real_git_entry():
    """Mutation guard: EVERY op the tool accepts maps to an entry that exists in
    ``ENTRY_VOCAB['git']``, and the declared strong table names no op the tool
    does not support."""
    entries = ENTRY_VOCAB["git"]
    for op in _ALL_OPS:
        entry = GitWriteTool._op_git_entry(op)
        assert entry in entries, f"{op} spends unknown git entry {entry!r}"
        # the category list advertises exactly that one git entry
        cats = GitWriteTool.get_required_categories({"operation": op})
        git_cats = [c for c in cats if c.startswith("git:")]
        assert git_cats == [f"git:{entry}"], (op, cats)
    # no stale op names in the strong table: it may only name ops the tool
    # supports, plus the read-only verbs ``get_required_categories`` still
    # accepts for legacy callers (fetch / pull are not on the write surface).
    assert set(_GIT_OP_STRONG_ENTRY) <= set(_ALL_OPS) | {"fetch", "pull"}
    assert _GIT_OP_DEFAULT_ENTRY in entries
    # and the authorizer map covers every entry the table can produce
    for op in _ALL_OPS:
        assert GitWriteTool._op_git_entry(op) in _GIT_ENTRY_AUTHORIZERS


@pytest.mark.parametrize("op", _STRONG_OPS)
def test_destructive_ops_spend_commit_all_branches(op):
    assert GitWriteTool._op_git_entry(op) == "commit_all_branches"
    assert GitWriteTool.get_required_categories({"operation": op}) == [
        "git:commit_all_branches", "filesystem:write",
    ]


@pytest.mark.parametrize("op", _WOFB_OPS)
def test_ordinary_write_ops_spend_the_feature_branch_entry(op):
    assert GitWriteTool._op_git_entry(op) == "commit_on_feature_branches"
    assert GitWriteTool.get_required_categories({"operation": op}) == [
        "git:commit_on_feature_branches", "filesystem:write",
    ]


def test_push_spends_push_and_clone_and_fetch_spend_read():
    assert GitWriteTool.get_required_categories({"operation": "push"}) == [
        "git:push", "filesystem:write", "network:use",
    ]
    assert GitWriteTool.get_required_categories({"operation": "clone"}) == [
        "git:read", "filesystem:write", "network:use",
    ]
    assert GitWriteTool.get_required_categories({"operation": "fetch"}) == [
        "git:read", "network:use",
    ]
    assert GitWriteTool.get_required_categories({"operation": "pull"}) == [
        "git:read", "network:use",
    ]


def test_unknown_operation_defaults_to_the_narrower_entry_never_push():
    """An unrecognised op name (not reachable through the Literal) falls back to
    the NARROWER commit entry -- never to ``push`` or ``read`` -- so an unknown
    verb cannot be spent by a push/read grant."""
    assert GitWriteTool._op_git_entry("definitely-not-an-op") == (
        "commit_on_feature_branches"
    )
    assert GitWriteTool.get_required_categories(
        {"operation": "definitely-not-an-op"}
    ) == ["git:commit_on_feature_branches", "filesystem:write"]


def test_unknown_operation_is_refused_by_the_model():
    """The Literal refuses an op the table does not know; the fallback entry is
    therefore only ever reachable through a direct ``_op_git_entry`` call."""
    with pytest.raises(Exception):
        GitWriteTool(operation="definitely-not-an-op")


# ── The in-tool gate: op-specific ──────────────────────────────────────────

@pytest.mark.parametrize("op", _WOFB_OPS)
def test_wof_e_session_allows_feature_branch_ops(op):
    """A ``write_on_feature_branch`` session reaches every feature-branch op."""
    tool = _tool(_WOFB_MAP, op)
    assert tool._git_write_allowed() is True


@pytest.mark.parametrize("op", ["push"] + _STRONG_OPS)
def test_wof_b_session_is_refused_the_stronger_ops(op):
    """wofB does NOT authorize push, branch_delete or worktree_remove."""
    tool = _tool(_WOFB_MAP, op)
    assert tool._git_write_allowed() is False


@pytest.mark.parametrize("op", _STRONG_OPS)
def test_commit_all_branches_session_allowed_for_destructive_ops(op):
    tool = _tool(_CAB_MAP, op)
    assert tool._git_write_allowed() is True


def test_commit_all_branches_session_never_authorizes_push():
    tool = _tool(_CAB_MAP, "push")
    assert tool._git_write_allowed() is False


def test_push_session_allowed_for_push_only():
    assert _tool(_PUSH_MAP, "push")._git_write_allowed() is True
    assert _tool(_PUSH_MAP, "commit")._git_write_allowed() is False
    assert _tool(_PUSH_MAP, "branch_delete")._git_write_allowed() is False


def test_read_only_session_authorizes_no_write_op():
    # ``clone`` SPENDS ``read`` (it reads a remote), so a read grant IS the
    # op-specific grant for it; every other write op is refused.
    for op in _ALL_OPS:
        expected = op == "clone"
        assert _tool(_READ_MAP, op)._git_write_allowed() is expected, op


def test_absent_git_grant_refuses_every_op():
    for op in _ALL_OPS:
        tool = GitWriteTool(
            operation=op,
            file_path=["note.txt"],
            message="agent commit",
            effective_permissions={
                "filesystem": {"read": "allow", "write": "allow"}
            },
        )
        assert tool._git_write_allowed() is False, op


def test_ask_on_the_spent_entry_defers_but_ask_on_another_entry_does_not():
    # ask on the entry THIS op spends defers to the outer (already-approved) gate
    ask_spent = {
        "read": "deny",
        "commit_on_feature_branches": "ask",
        "commit_all_branches": "deny",
        "push": "deny",
    }
    assert _tool(ask_spent, "commit")._git_write_allowed() is True
    # ... but it does NOT authorize a branch delete (stronger entry needed)
    assert _tool(ask_spent, "branch_delete")._git_write_allowed() is False
    # ask on an UNRELATED entry settles nothing
    ask_other = {
        "read": "ask",
        "commit_on_feature_branches": "deny",
        "commit_all_branches": "deny",
        "push": "ask",
    }
    assert _tool(ask_other, "commit")._git_write_allowed() is False
    assert _tool(ask_other, "push")._git_write_allowed() is True


# ── The OUTER gate: a wofb entry map is admitted for the narrow entry ──────

def test_outer_gate_admits_wof_b_for_the_feature_branch_entry():
    eff = _eff("write_on_feature_branch")
    assert eff["git"] == _WOFB_MAP
    ok, msg = check_required_categories(
        GitWriteTool.get_required_categories({"operation": "commit"}),
        dict(eff), "GitWriteTool", {}, "write git", event_bus=None,
    )
    assert ok is True and msg == ""


@pytest.mark.parametrize(
    "op, needed",
    [("branch_delete", "git:commit_all_branches"),
     ("worktree_remove", "git:commit_all_branches"),
     ("push", "git:push")],
)
def test_outer_gate_refuses_wof_b_for_the_stronger_entries(op, needed):
    eff = _eff("write_on_feature_branch")
    ok, msg = check_required_categories(
        GitWriteTool.get_required_categories({"operation": op}),
        dict(eff), "GitWriteTool", {}, "write git", event_bus=None,
    )
    assert ok is False
    assert f"Permission denied: Tool requires {needed}" in msg


def test_outer_gate_admits_a_write_grant_for_the_feature_branch_entry():
    eff = _eff("write")
    ok, msg = check_required_categories(
        GitWriteTool.get_required_categories({"operation": "branch_delete"}),
        dict(eff), "GitWriteTool", {}, "write git", event_bus=None,
    )
    assert ok is True and msg == ""


def test_outer_gate_refuses_a_write_grant_for_push():
    """``write`` never grants ``push``: the outer gate refuses it too."""
    eff = _eff("write")
    ok, msg = check_required_categories(
        GitWriteTool.get_required_categories({"operation": "push"}),
        dict(eff), "GitWriteTool", {}, "write git", event_bus=None,
    )
    assert ok is False
    assert "Permission denied: Tool requires git:push" in msg

# ── worktree_add is FEATURE-BRANCH-class, not an all-branches op ────────────


def test_worktree_add_is_pinned_to_the_feature_branch_entry():
    """``worktree_add`` spends the SAME entry a feature-branch commit spends.

    It creates a NEW worktree at its OWN path on a branch nobody else has
    checked out, so it is feature-branch-class: the classification is pinned
    EXPLICITLY (``_GIT_OP_FEATURE_BRANCH_ENTRY``) rather than reached through
    the default fallback, so it can never drift onto the shared grain.
    """
    assert _GIT_OP_FEATURE_BRANCH_ENTRY["worktree_add"] == "commit_on_feature_branches"
    assert "worktree_add" not in _GIT_OP_STRONG_ENTRY
    assert GitWriteTool._op_git_entry("worktree_add") == "commit_on_feature_branches"
    assert GitWriteTool.get_required_categories({"operation": "worktree_add"}) == [
        "git:commit_on_feature_branches", "filesystem:write",
    ]


def test_worktree_add_is_permitted_with_the_feature_branch_grain_alone():
    """(a) A ``write_on_feature_branch`` session reaches ``worktree_add``.

    Both the in-tool gate and the OUTER gate admit it with the narrow entry
    alone -- ``commit_all_branches`` is DENIED in this map.
    """
    assert _WOFB_MAP["commit_all_branches"] == "deny"
    tool = _tool(_WOFB_MAP, "worktree_add", path=".worktrees/lane", branch="feat/x")
    assert tool._git_write_allowed() is True
    eff = _eff("write_on_feature_branch")
    assert eff["git"] == _WOFB_MAP
    ok, msg = check_required_categories(
        GitWriteTool.get_required_categories({"operation": "worktree_add"}),
        dict(eff), "GitWriteTool", {}, "add worktree", event_bus=None,
    )
    assert ok is True and msg == ""


def test_worktree_add_is_denied_when_no_git_write_grain_is_held():
    """(b) No git write grain at all -> ``worktree_add`` is refused."""
    for git_map in (_READ_MAP, {}, {"read": "allow"}):
        tool = _tool(git_map, "worktree_add", path=".worktrees/lane", branch="feat/x")
        assert tool._git_write_allowed() is False
    # ... and the outer gate refuses it too (the entry is denied).
    eff = get_effective_permissions(
        SessionPermissions(git="read", filesystem="write"), _FULL_CAPS
    )
    ok, msg = check_required_categories(
        GitWriteTool.get_required_categories({"operation": "worktree_add"}),
        dict(eff), "GitWriteTool", {}, "add worktree", event_bus=None,
    )
    assert ok is False
    assert "Permission denied: Tool requires git:commit_on_feature_branches" in msg


def test_shared_grain_ops_keep_their_entry_unchanged():
    """(c) ``push`` / ``branch_delete`` / ``worktree_remove`` did NOT move.

    Their mapping is the pre-existing one: ``push`` -> ``push`` and the two
    destructive ops -> ``commit_all_branches``. Only ``worktree_add`` was
    re-pinned, so a feature-branch session is still refused all three.
    """
    assert GitWriteTool._op_git_entry("push") == "push"
    assert GitWriteTool.get_required_categories({"operation": "push"}) == [
        "git:push", "filesystem:write", "network:use",
    ]
    for op in ("branch_delete", "worktree_remove"):
        assert _GIT_OP_STRONG_ENTRY[op] == "commit_all_branches"
        assert GitWriteTool._op_git_entry(op) == "commit_all_branches"
        assert GitWriteTool.get_required_categories({"operation": op}) == [
            "git:commit_all_branches", "filesystem:write",
        ]
        assert _tool(_WOFB_MAP, op)._git_write_allowed() is False
    assert _tool(_WOFB_MAP, "push")._git_write_allowed() is False
