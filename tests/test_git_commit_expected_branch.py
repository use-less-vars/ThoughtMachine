"""The OPTIONAL ``expected_branch`` commit guard.

``GitWriteTool`` reads the CURRENT branch itself and commits whatever is
checked out, so a caller that believes it is on ``feature/x`` can silently
land its commit on ``dev`` -- the mistake is only visible afterwards, in
history. ``commit`` therefore takes an OPTIONAL ``expected_branch``: when the
caller names the branch it thinks it is on, the current branch is read AT
COMMIT TIME and compared.

Pinned here, as behaviour:

* matching branch -> the commit runs exactly as before;
* different branch -> REFUSED before the first write, with the index and HEAD
  left untouched (no ``git add``, no ``git commit``), naming both branches and
  the remedy;
* ``expected_branch`` omitted (or blank) -> the old behaviour, no check, no
  branch probe beyond the pre-existing gates;
* current branch unreadable (non-zero exit, empty output, an error-shaped
  string, a detached ``HEAD``, or a raising execution backend) -> REFUSED.
  Fail closed: never default-to-allow, never fall back to HEAD's branch, never
  warn-and-continue.

The git execution seam (``_run_git`` / ``_run_git_raw``) is faked rather than
driven through a real ``git`` binary: this sandbox image has NO ``git``
executable, so a subprocess-driven setup would fail for a reason unrelated to
the behaviour under test. Faking the seam keeps every case runnable here.
"""

import pytest

from tools.git_write_tool import GitWriteTool

# A full-write session (NOT write_on_feature_branch): the plain commit path.
_WRITE_GRANT = {"git": "write"}


def _tool(**overrides):
    params = {"effective_permissions": _WRITE_GRANT}
    params.update(overrides)
    return GitWriteTool(**params)


def _fake_run_git(recorder, branch):
    """Fake ``_run_git``: the canonical probe reports ``branch``, else "ok"."""

    def fake_run_git(repo_root, args, timeout=30):
        recorder.append(list(args))
        if args[:3] == ["rev-parse", "--abbrev-ref", "HEAD"]:
            return branch + "\n"
        return "ok\n"

    return fake_run_git


def _fake_run_git_raw(recorder, branch_result):
    """Fake ``_run_git_raw`` returning ``branch_result`` for the branch probe."""

    def fake_run_git_raw(repo_root, args, timeout=30):
        recorder.append(list(args))
        if args[:3] == ["rev-parse", "--abbrev-ref", "HEAD"]:
            if isinstance(branch_result, Exception):
                raise branch_result
            return branch_result
        return (0, "ok\n", "")

    return fake_run_git_raw


def _commit_tool(branch, branch_result=None, **overrides):
    """A commit tool whose both git seams are faked; returns (tool, calls)."""
    params = {
        "operation": "commit",
        "message": "agent commit",
        "file_path": ["note.txt"],
    }
    params.update(overrides)
    tool = _tool(**params)
    calls = []
    tool._use_container_mode = lambda: True  # noqa: SLF001
    tool._run_git = _fake_run_git(calls, branch)  # noqa: SLF001
    tool._run_git_raw = _fake_run_git_raw(  # noqa: SLF001
        calls, (0, branch + "\n", "") if branch_result is None else branch_result
    )
    return tool, calls


def _wrote(calls):
    """Every argv that would MUTATE the index or history."""
    return [
        argv
        for argv in calls
        if argv[:1] in (["add"], ["commit"], ["reset"])
    ]


def test_commit_proceeds_when_checked_out_branch_matches_expected_branch(tmp_path):
    """Matching expected_branch: the commit runs exactly as it does today."""
    (tmp_path / "note.txt").write_text("x\n")
    tool, calls = _commit_tool("feature/x", expected_branch="feature/x")

    result = tool._git_commit(tmp_path)

    assert tool.expected_branch == "feature/x"
    assert any(argv[:1] == ["add"] for argv in calls), calls
    assert any(argv[:1] == ["commit"] for argv in calls), calls
    assert "expected_branch" not in result, result


def test_commit_refuses_and_leaves_index_and_head_untouched_when_branch_differs(
    tmp_path,
):
    """A different checked-out branch refuses BEFORE any write, and says so."""
    (tmp_path / "note.txt").write_text("x\n")
    tool, calls = _commit_tool("dev", expected_branch="feature/x")

    result = tool._git_commit(tmp_path)

    # Refused, loudly, naming BOTH branches and the remedy.
    assert "expected_branch mismatch" in result, result
    assert "'feature/x'" in result, result
    assert "'dev'" in result, result
    assert "check out branch 'feature/x'" in result, result

    # Nothing was written: no `git add`, no `git commit` -- so the index and
    # HEAD are exactly as the caller left them and no commit was created.
    assert _wrote(calls) == [], calls


@pytest.mark.parametrize(
    "expected_branch", [None, "   "], ids=["omitted", "blank"]
)
def test_commit_without_expected_branch_keeps_old_behaviour(
    tmp_path, expected_branch
):
    """Omitted (or blank) expected_branch: no comparison, the commit proceeds."""
    (tmp_path / "note.txt").write_text("x\n")
    tool, calls = _commit_tool("dev", expected_branch=expected_branch)

    result = tool._git_commit(tmp_path)

    assert "expected_branch" not in result, result
    assert any(argv[:1] == ["add"] for argv in calls), calls
    assert any(argv[:1] == ["commit"] for argv in calls), calls


@pytest.mark.parametrize(
    "branch_result",
    [
        (1, "", "fatal: not a git repository"),  # non-zero exit
        (0, "", ""),  # empty output
        (0, "Git command not found (git may not be installed)", ""),  # error shape
        (0, "HEAD\n", ""),  # detached HEAD
        RuntimeError("git resource unavailable"),  # raising backend
    ],
    ids=["nonzero-exit", "empty-output", "error-shape", "detached", "raises"],
)
def test_commit_refuses_when_current_branch_cannot_be_read(tmp_path, branch_result):
    """An unreadable current branch FAILS CLOSED -- never defaults to allow."""
    (tmp_path / "note.txt").write_text("x\n")
    tool, calls = _commit_tool(
        "dev", branch_result=branch_result, expected_branch="feature/x"
    )

    result = tool._git_commit(tmp_path)

    assert "expected_branch" in result, result
    assert "could not be read" in result, result
    assert "'feature/x'" in result, result
    assert _wrote(calls) == [], calls
