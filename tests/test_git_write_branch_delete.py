"""CONTRACT: ``operation="branch_delete"`` deletes a branch SAFELY or refuses.

Hermetic: this sandbox image has NO ``git`` executable, so every test fakes the
tool's git seam (``_run_git`` / ``_run_git_raw``) and records the argv that
would have run -- no subprocess is ever reached.

What is pinned here:

* every refusal happens BEFORE any deleting argv runs (argv stays free of
  ``branch -d/-D``);
* without ``force`` the branch must be MERGED into ``dev`` (``merge-base
  --is-ancestor <sha> dev``): exit 1 is "not merged" and the refusal names the
  ``force=true`` remedy; any other non-zero exit is "could not verify", also a
  refusal -- never read as merged;
* the safe form is ``branch -d <name>``; ONLY ``force=True`` maps to
  ``branch -D <name>`` and skips the merge check;
* protected names (dev, main), the branch checked out in this workspace, and a
  branch that does not exist are refused outright;
* the write permission gate is checked first (fail closed).
"""

from tools.git_write_tool import GitWriteTool

_TRAILER_PREFIXES = ("execution_mode:", "failure_reason:")
_SHA = "0123456789abcdef0123456789abcdef01234567"


def _body(out: str) -> str:
    return "\n".join(
        line for line in out.splitlines()
        if not line.startswith(_TRAILER_PREFIXES)
    )


class _Raw:
    """Fake ``_run_git_raw`` replaying queued (exit, stdout, stderr) tuples."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls = []

    def __call__(self, repo_root, args, timeout=30):
        self.calls.append(list(args))
        if self.results:
            return self.results.pop(0)
        return (0, "", "")


class _Git:
    """Fake ``_run_git`` recording argv and returning a canned output string."""

    def __init__(self, output="ok\n"):
        self.output = output
        self.calls = []

    def __call__(self, repo_root, args, timeout=30):
        self.calls.append(list(args))
        return self.output


def _tool(**overrides):
    """GitWriteTool with a write-capable effective session git permission."""
    overrides.setdefault("effective_permissions", {"git": "write"})
    params = {"operation": "branch_delete", "branch": "feat/x"}
    params.update(overrides)
    return GitWriteTool(**params)


def _wire(tool, raw, git):
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = git  # noqa: SLF001


# The three probes a non-forced delete issues, in order: the current branch,
# the branch's commit SHA, and the merge-into-dev check.
_HEAD_FEAT = (0, "feat/x\n", "")
_HEAD_OTHER = (0, "dev\n", "")
_SHA_OK = (0, f"{_SHA}\n", "")


def test_unmerged_branch_without_force_is_refused_naming_the_remedy(tmp_path):
    """merge-base exit 1 = NOT merged: refuse, leave the branch, name force."""
    raw = _Raw(_HEAD_OTHER, _SHA_OK, (1, "", ""))
    git = _Git()
    tool = _tool()
    _wire(tool, raw, git)

    body = _body(tool._git_branch_delete(tmp_path))  # noqa: SLF001

    assert body.startswith("Error: refusing to delete branch 'feat/x'"), (
        f"an unmerged branch must be refused: {body!r}"
    )
    assert "not merged into dev" in body, f"the reason must be named: {body!r}"
    assert "force=true" in body, (
        f"the refusal must name the force=true remedy: {body!r}"
    )
    assert git.calls == [], (
        f"nothing may be deleted after the refusal; git ran {git.calls!r}"
    )
    assert raw.calls == [
        ["rev-parse", "--abbrev-ref", "HEAD"],
        ["rev-parse", "--verify", f"refs/heads/feat/x^{{commit}}"],
        ["merge-base", "--is-ancestor", _SHA, "dev"],
    ], f"unexpected probe argv: {raw.calls!r}"


def test_merge_check_that_cannot_run_is_a_refusal_not_a_pass(tmp_path):
    """A non-1 non-zero merge-base exit is fail-closed: nothing is deleted."""
    raw = _Raw(_HEAD_OTHER, _SHA_OK, (128, "", "fatal: bad revision 'dev'\n"))
    git = _Git()
    tool = _tool()
    _wire(tool, raw, git)

    body = _body(tool._git_branch_delete(tmp_path))  # noqa: SLF001

    assert "could not verify" in body, (
        f"an unverifiable merge state must be reported as such: {body!r}"
    )
    assert "force=true" in body, f"the remedy must be named: {body!r}"
    assert "Deleted branch" not in body, (
        f"nothing may be reported as deleted: {body!r}"
    )
    assert git.calls == [], f"git ran a delete after a failed check: {git.calls!r}"


def test_merged_branch_runs_the_safe_branch_d_form(tmp_path):
    """merge-base exit 0 = merged: the SAFE lower-case ``branch -d`` runs."""
    raw = _Raw(_HEAD_OTHER, _SHA_OK, (0, "", ""))
    git = _Git()
    tool = _tool()
    _wire(tool, raw, git)

    body = _body(tool._git_branch_delete(tmp_path))  # noqa: SLF001

    assert git.calls == [["branch", "-d", "feat/x"]], (
        f"a merged, unforced delete must use the SAFE -d form: {git.calls!r}"
    )
    assert body == f"Deleted branch 'feat/x' ({_SHA})", (
        f"the result must name the branch and the SHA it pointed at: {body!r}"
    )


def test_force_maps_to_capital_d_and_skips_the_merge_check(tmp_path):
    """``force=True`` is the ONLY path to ``branch -D``, and it is explicit."""
    raw = _Raw(_HEAD_OTHER, _SHA_OK)
    git = _Git()
    tool = _tool(force=True)
    _wire(tool, raw, git)

    body = _body(tool._git_branch_delete(tmp_path))  # noqa: SLF001

    assert git.calls == [["branch", "-D", "feat/x"]], (
        f"force=True must map to git branch -D exactly: {git.calls!r}"
    )
    assert not any(
        args[:1] == ["merge-base"] for args in raw.calls
    ), f"force=True must skip the merge check entirely: {raw.calls!r}"
    assert body == f"Deleted branch 'feat/x' ({_SHA})", (
        f"unexpected result body: {body!r}"
    )


def test_refuses_the_branch_checked_out_in_this_workspace(tmp_path):
    """The current branch is refused BEFORE any delete argv runs."""
    raw = _Raw(_HEAD_FEAT)
    git = _Git()
    tool = _tool()
    _wire(tool, raw, git)

    body = _body(tool._git_branch_delete(tmp_path))  # noqa: SLF001

    assert body.startswith("Error: refusing to delete branch 'feat/x'"), (
        f"the checked-out branch must be refused: {body!r}"
    )
    assert "currently checked out" in body, f"the reason must be named: {body!r}"
    assert git.calls == [], f"git ran a delete: {git.calls!r}"
    assert raw.calls == [["rev-parse", "--abbrev-ref", "HEAD"]], (
        f"the refusal must not probe any further: {raw.calls!r}"
    )


def test_refuses_protected_branches_before_any_git_call(tmp_path):
    """``dev``/``main`` are never deleted, force or not, with zero git calls."""
    for name in ("dev", "main"):
        raw = _Raw()
        git = _Git()
        tool = _tool(branch=name)
        _wire(tool, raw, git)

        body = _body(tool._git_branch_delete(tmp_path))  # noqa: SLF001

        assert body.startswith(
            f"Error: refusing to delete protected branch '{name}'"
        ), f"{name} must be refused as protected: {body!r}"
        assert raw.calls == [] and git.calls == [], (
            f"a protected branch must not reach git at all: {raw.calls!r}"
        )


def test_refuses_a_branch_that_does_not_exist(tmp_path):
    """An unresolvable ref is an explicit 'does not exist', not a raw git error."""
    raw = _Raw(_HEAD_OTHER, (128, "", "fatal: Needed a single revision\n"))
    git = _Git()
    tool = _tool()
    _wire(tool, raw, git)

    body = _body(tool._git_branch_delete(tmp_path))  # noqa: SLF001

    assert body.startswith("Error: branch 'feat/x' does not exist"), (
        f"a missing branch must be named as missing: {body!r}"
    )
    assert "nothing was deleted" in body, f"the outcome must be stated: {body!r}"
    assert git.calls == [], f"git ran a delete for a missing branch: {git.calls!r}"


def test_requires_the_write_permission(tmp_path):
    """No write grant -> the fail-closed gate denial, with git untouched."""
    raw = _Raw()
    git = _Git()
    tool = _tool(effective_permissions={})
    _wire(tool, raw, git)

    body = _body(tool._git_branch_delete(tmp_path))  # noqa: SLF001

    assert body.startswith("Error: git:write denied"), (
        f"the write gate must deny first: {body!r}"
    )
    assert raw.calls == [] and git.calls == [], (
        f"a denied call must run nothing: {raw.calls!r}"
    )
