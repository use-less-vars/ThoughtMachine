"""CONTRACT: ``operation="worktree_list"`` lists every worktree of the repo.

Hermetic: this sandbox image has NO ``git`` executable, so every test fakes the
tool's git seam (``_run_git`` / ``_run_git_raw``) exactly the way
``tests/test_git_read_check_ignore.py`` does and records the argv that would
have run.

What is pinned here:

* the argv is the fixed PORCELAIN form ``worktree list --porcelain`` -- the
  aligned human table is padded to the longest path and cannot be parsed
  reliably, and no agent-supplied flag ever reaches git;
* every parsed block is rendered with LABELLED lines (path / head / branch /
  locked / prunable) plus a ``worktrees: N`` count, so a caller never has to
  count fields to find one;
* a detached worktree reports ``none (detached)`` rather than a branch, and
  ``refs/heads/`` is stripped from the branch name the way ``branch_list``
  reports it;
* a non-zero exit is an ERROR carrying git's stderr, never a silent empty
  list, and an exit 0 naming NO worktree is also an error (an empty listing
  would look exactly like a repository that does not exist).
"""

from pathlib import Path
from unittest import mock

from tools.git_info_tool import GitReadTool

#: Every git tool result ends with these two diagnostics lines (see the
#: ``GitReadTool`` docstring); the helper below strips them before comparing
#: BODY content -- it does not weaken any assertion.
_TRAILER_PREFIXES = ("execution_mode:", "failure_reason:")

_SHA_A = "1111111111111111111111111111111111111111"
_SHA_B = "2222222222222222222222222222222222222222"


def _body(out: str) -> str:
    return "\n".join(
        line for line in out.splitlines()
        if not line.startswith(_TRAILER_PREFIXES)
    )


def _tool(tmp_path: Path, argv: list, raw=(0, "", ""), **overrides):
    """Build a ``GitReadTool`` whose faked git seam records argv."""
    params = {
        "session_id": "s-worktree-list",
        "workspace_id": "ws-worktree-list",
        "session_permissions": {},
    }
    params.update(overrides)
    tool = GitReadTool(**params)

    object.__setattr__(tool, "_resolved_workspace_path", str(tmp_path))
    object.__setattr__(tool, "_resolved_workspace_id", "ws-worktree-list")
    object.__setattr__(tool, "_use_container_mode", lambda: False)
    object.__setattr__(tool, "_validate_path", lambda p: str(p))

    def fake_run_git(repo_root, args, timeout=30):
        argv.append(list(args))
        return raw[1]

    def fake_run_git_raw(repo_root, args, timeout=30):
        argv.append(list(args))
        return raw

    object.__setattr__(tool, "_run_git", fake_run_git)
    object.__setattr__(tool, "_run_git_raw", fake_run_git_raw)
    return tool


def _run(tool, tmp_path: Path) -> str:
    """Drive the real ``execute()`` entry point (dispatch included)."""
    with mock.patch.object(tool, "_git_repo_root", return_value=tmp_path):
        return tool.execute()


# Porcelain output exactly as git prints it: blank lines BETWEEN blocks, a
# ``locked <reason>`` line and a ``prunable <reason>`` line on the second one.
_PORCELAIN = (
    f"worktree /repo/main\n"
    f"HEAD {_SHA_A}\n"
    f"branch refs/heads/dev\n"
    f"\n"
    f"worktree /wt/x\n"
    f"HEAD {_SHA_B}\n"
    f"detached\n"
    f"locked in use\n"
    f"prunable gone\n"
    f"\n"
)


def test_two_worktrees_are_parsed_and_rendered_with_labelled_lines(tmp_path):
    """Both blocks are reported, in order, with every field labelled."""
    argv: list = []
    tool = _tool(
        tmp_path, argv, raw=(0, _PORCELAIN, ""), operation="worktree_list",
    )
    body = _body(_run(tool, tmp_path))

    assert argv == [["worktree", "list", "--porcelain"]], (
        "worktree_list must run the fixed PORCELAIN form and nothing else: "
        f"{argv!r}"
    )
    assert body == (
        "worktrees: 2\n"
        "- path: /repo/main\n"
        f"  head: {_SHA_A}\n"
        "  branch: dev\n"
        "  locked: false\n"
        "  prunable: none\n"
        "- path: /wt/x\n"
        f"  head: {_SHA_B}\n"
        "  branch: none (detached)\n"
        "  locked: true (in use)\n"
        "  prunable: gone"
    ), f"unexpected worktree listing body: {body!r}"


def test_detached_worktree_never_reads_as_a_branch(tmp_path):
    """A detached worktree is named as detached, never as a branch called 'none'."""
    argv: list = []
    tool = _tool(
        tmp_path, argv, raw=(0, _PORCELAIN, ""), operation="worktree_list",
    )
    body = _body(_run(tool, tmp_path))

    assert "  branch: none (detached)" in body, (
        f"the detached worktree must be named as detached: {body!r}"
    )
    assert "refs/heads/" not in body, (
        f"the branch name must be SHORT (refs/heads/ stripped): {body!r}"
    )


def test_bare_locked_and_prunable_markers_without_a_reason(tmp_path):
    """Bare ``locked``/``prunable`` (no reason text) still read as present."""
    argv: list = []
    porcelain = (
        f"worktree /repo/main\n"
        f"HEAD {_SHA_A}\n"
        f"branch refs/heads/dev\n"
        f"locked\n"
        f"prunable\n"
    )
    tool = _tool(
        tmp_path, argv, raw=(0, porcelain, ""), operation="worktree_list",
    )
    body = _body(_run(tool, tmp_path))

    assert "  locked: true" in body, f"bare 'locked' must read as locked: {body!r}"
    assert "  locked: false" not in body, f"bare 'locked' read as unlocked: {body!r}"
    assert "  prunable: yes" in body, (
        f"bare 'prunable' must read as prunable: {body!r}"
    )


def test_non_zero_exit_is_an_error_carrying_stderr(tmp_path):
    """A failed ``worktree list`` is git's error, never an empty listing."""
    argv: list = []
    tool = _tool(
        tmp_path, argv,
        raw=(128, "", "fatal: not a git repository\n"),
        operation="worktree_list",
    )
    body = _body(_run(tool, tmp_path))

    assert body.startswith("Git command failed (exit code 128):"), (
        f"a non-zero exit must surface as a git error: {body!r}"
    )
    assert "fatal: not a git repository" in body, (
        f"git's stderr must be carried into the result: {body!r}"
    )
    assert "worktrees:" not in body, (
        f"a failed call must not report an empty worktree list: {body!r}"
    )


def test_exit_0_with_no_worktrees_is_an_error_not_an_empty_list(tmp_path):
    """Exit 0 + no block is an ERROR: it must not read as \"no worktrees\"."""
    argv: list = []
    tool = _tool(
        tmp_path, argv, raw=(0, "", ""), operation="worktree_list",
    )
    body = _body(_run(tool, tmp_path))

    assert body.startswith("Error: "), (
        f"an empty porcelain listing must be an error: {body!r}"
    )
    assert "worktrees: 0" not in body, (
        f"an empty listing must not be rendered as a count: {body!r}"
    )
