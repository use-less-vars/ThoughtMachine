"""READ verb contracts: ``show_file`` source, ``log`` ref scope, ``diff`` lists.

Hermetic by necessity: this sandbox image has NO ``git`` executable, so every
test fakes the tool's git seam (``_run_git`` / ``_run_git_raw``) and records the
argv that would have been executed.  That is the SAME scaffolding the pinned
modules ``tests/test_git_show_double_selector.py`` and
``tests/test_git_show_range_double_selector.py`` use (``GitReadTool`` is a
pydantic model, so the seam is installed with ``object.__setattr__`` rather
than a plain assignment).

What is pinned here:

* ``show_file(source="working")`` returns the bytes ON DISK, not the blob at
  HEAD -- a stale-blob read that reads like a working-tree read is how
  unreviewed lines get committed;
* the result NAMES the source it used, and the ref when it read history;
* ``source="committed"`` returns exactly the HEAD blob;
* the line window is identical for both sources;
* ``diff`` with a LIST of paths asks git once for the union (every path after a
  single ``--``) and surfaces hunks for both;
* ``log`` scopes to ``ref=``/``commit=`` (both used to be ignored there),
  takes exactly ONE revision selector, and asks for a date + diffstat instead
  of the lossy ``--oneline`` alias;
* ``branch(pattern=...)`` actually filters the listing (it used to be dropped);
* ``reflog`` names its per-entry format instead of letting git pick a default;
* ``blame`` honours ``ref=`` (it used to always blame HEAD);
* ``show(file_path=...)`` returns the file's CONTENT at the commit -- it used
  to return a DIFF of that path and say nothing about it;
* an EMPTY diff says WHY it is empty instead of returning a silent blank.
"""

from pathlib import Path
from unittest import mock

import pytest

from tools.git_info_tool import GitReadTool, _derive_source_label
from tools.git_write_tool import GitWriteTool

#: Every git tool result ends with these two diagnostics lines (see the
#: ``GitReadTool`` docstring).  They are real output; the helpers below strip
#: them before comparing BODY content, they do not weaken any assertion.
_TRAILER_PREFIXES = ("execution_mode:", "failure_reason:")


def _body(out: str) -> str:
    return "\n".join(
        line for line in out.splitlines()
        if not line.startswith(_TRAILER_PREFIXES)
    )


def _tool(tmp_path: Path, argv: list, raw=(0, "", ""), git_out: str = "", **overrides):
    """Build a ``GitReadTool`` whose faked git seam records argv.

    ``argv`` collects every argument list handed to ``_run_git`` (string
    return) or ``_run_git_raw`` (``(exit_code, stdout, stderr)`` return), so a
    test can assert exactly what would have reached git.
    """
    params = {
        "session_id": "s-verbs",
        "workspace_id": "ws-verbs",
        "session_permissions": {},
    }
    params.update(overrides)
    tool = GitReadTool(**params)

    object.__setattr__(tool, "_resolved_workspace_path", str(tmp_path))
    object.__setattr__(tool, "_resolved_workspace_id", "ws-verbs")
    object.__setattr__(tool, "_use_container_mode", lambda: False)
    # Keep the tool's own path validation in play, minus the workspace registry
    # lookup: the contract under test is that paths resolve RELATIVE TO THE
    # REPO ROOT for both sources.
    object.__setattr__(tool, "_validate_path", lambda p: str(p))

    def fake_run_git(repo_root, args, timeout=30):
        argv.append(list(args))
        return git_out

    def fake_run_git_raw(repo_root, args, timeout=30):
        argv.append(list(args))
        if list(args)[:2] == ["worktree", "list"]:
            # Gate 2 worktree probe: answer as a LINKED lane worktree so
            # the verb under test runs.  Gate 2 itself is covered by
            # tests/test_git_write_lane_isolation_gates.py.
            return (0, "worktree /tmp/fake-primary-lane\n", "")
        return raw

    object.__setattr__(tool, "_run_git", fake_run_git)
    object.__setattr__(tool, "_run_git_raw", fake_run_git_raw)
    return tool


# ---------------------------------------------------------------------------
# WRITE verbs (branch_create base, checkout state, stash scope, stash_drop).
# Same fake-seam style as above; ``GitWriteTool`` additionally needs the
# effective git/filesystem grant, otherwise every verb returns FLAG_ERROR.
# ---------------------------------------------------------------------------


def _write_tool(tmp_path: Path, argv: list, raw=(0, "", ""), git_out: str = "", **overrides):
    """Build a ``GitWriteTool`` whose faked git seam records argv."""
    params = {
        "session_id": "s-verbs",
        "workspace_id": "ws-verbs",
        "session_permissions": {},
    }
    params.update(overrides)
    tool = GitWriteTool(**params)

    object.__setattr__(tool, "effective_permissions", {"git": "write", "filesystem": "write"})
    object.__setattr__(tool, "_resolved_workspace_path", str(tmp_path))
    object.__setattr__(tool, "_resolved_workspace_id", "ws-verbs")
    object.__setattr__(tool, "_use_container_mode", lambda: False)
    object.__setattr__(tool, "_validate_path", lambda p: str(p))

    def fake_run_git(repo_root, args, timeout=30):
        argv.append(list(args))
        return git_out

    def fake_run_git_raw(repo_root, args, timeout=30):
        argv.append(list(args))
        if list(args)[:2] == ["worktree", "list"]:
            # Gate 2 worktree probe: answer as a LINKED lane worktree so
            # the verb under test runs.  Gate 2 itself is covered by
            # tests/test_git_write_lane_isolation_gates.py.
            return (0, "worktree /tmp/fake-primary-lane\n", "")
        return raw

    object.__setattr__(tool, "_run_git", fake_run_git)
    object.__setattr__(tool, "_run_git_raw", fake_run_git_raw)
    return tool


def test_branch_create_base_dev_is_resolved_not_head(tmp_path):
    """``base="dev"`` resolves DEV -- no HEAD probe, no fallback to HEAD."""
    argv: list = []
    tool = _write_tool(
        tmp_path, argv, raw=(0, "deadbeef\n", ""),
        operation="branch_create", branch="feat/x", base="dev",
    )

    tool._git_branch_create(tmp_path)

    assert ["rev-parse", "--verify", "dev^{commit}"] in argv, argv
    flat = [item for call in argv for item in call]
    assert "HEAD" not in flat, f"an explicit base must never probe HEAD: {argv}"
    assert "HEAD^{commit}" not in flat, argv
    assert argv[-1] == ["branch", "feat/x", "deadbeef"], argv


def test_branch_create_never_emits_checkout_or_switch(tmp_path):
    """Create-only: no checkout/switch verb may appear anywhere in the argv."""
    argv: list = []
    tool = _write_tool(
        tmp_path, argv, raw=(0, "cafe1234\n", ""),
        operation="branch_create", branch="feat/x", base="dev",
    )

    tool._git_branch_create(tmp_path)

    verbs = [call[0] for call in argv if call]
    assert "checkout" not in verbs and "switch" not in verbs, argv
    # The lane-isolation probe runs FIRST (read-only `worktree list`), then the
    # base resolves, then the branch is created. Still create-only.
    assert verbs == ["worktree", "rev-parse", "branch"], argv


def test_branch_create_reports_base_sha_and_untouched_tree(tmp_path):
    """The body names the resolved base SHA and says the tree was not moved."""
    body = _body(
        _write_tool(
            tmp_path, [], raw=(0, "cafe1234\n", ""),
            operation="branch_create", branch="feat/x", base="dev",
        )._git_branch_create(tmp_path)
    )

    assert "feat/x" in body and "dev" in body and "cafe1234" in body, body
    assert "HEAD not moved" in body, body


def test_branch_create_unresolvable_base_names_the_ref(tmp_path):
    """A base that does not resolve fails LOUDLY and names it (no fallback)."""
    result = _write_tool(
        tmp_path, [], raw=(128, "", "fatal: Needed a single revision\n"),
        operation="branch_create", branch="feat/x", base="nope",
    )._git_branch_create(tmp_path)

    assert result.startswith("Git command failed (exit code 128):"), result
    assert "'nope'" in result, result
    assert "no fallback" in result, result


def test_checkout_reports_previous_ref_new_branch_and_sha(tmp_path):
    """A clean switch prints nothing in git -- the body must still say what moved."""
    argv: list = []
    tool = _write_tool(tmp_path, argv, operation="checkout", branch="feature/x")

    def fake_run_git_raw(repo_root, args, timeout=30):
        argv.append(list(args))
        if list(args)[:2] == ["worktree", "list"]:
            # Gate 2 worktree probe: answer as a LINKED lane worktree so
            # the verb under test runs.  Gate 2 itself is covered by
            # tests/test_git_write_lane_isolation_gates.py.
            return (0, "worktree /tmp/fake-primary-lane\n", "")
        if args[:2] == ["rev-parse", "--abbrev-ref"]:
            return (0, "main\n", "")
        if args[:2] == ["rev-parse", "--verify"]:
            return (0, "cafe1234\n", "")
        return (0, "", "")

    object.__setattr__(tool, "_run_git_raw", fake_run_git_raw)
    out = tool._git_checkout(tmp_path)
    body = _body(out)

    assert body.strip(), f"checkout must never return an empty body: {out!r}"
    assert "feature/x" in body and "cafe1234" in body, body
    assert "main" in body, body
    # the switch is the LAST git command issued, and it is the only checkout
    assert argv[-1] == ["checkout", "feature/x"], argv
    assert [c for c in argv if c[:1] == ["checkout"]] == [["checkout", "feature/x"]]


def test_checkout_says_so_when_new_state_is_unknown(tmp_path):
    """If the target SHA cannot be resolved the body says so, not a bare name."""
    def fake_run_git_raw(repo_root, args, timeout=30):
        if list(args)[:2] == ["worktree", "list"]:
            # Gate 2 worktree probe: answer as a LINKED lane worktree so the
            # verb under test runs (Gate 2 itself is covered by
            # tests/test_git_write_lane_isolation_gates.py).
            return (0, "worktree /tmp/fake-primary-lane\n", "")
        if args[:2] == ["rev-parse", "--abbrev-ref"]:
            return (0, "main\n", "")
        return (128, "", "fatal: not a valid object name\n")

    tool = _write_tool(tmp_path, [], operation="checkout", branch="feature/x")
    object.__setattr__(tool, "_run_git_raw", fake_run_git_raw)
    body = _body(tool._git_checkout(tmp_path))

    assert "could not be determined" in body, body
    assert "feature/x" in body, body


def test_stash_push_file_path_scopes_the_argv(tmp_path):
    """``file_path`` is honoured as the stash path scope (it used to be IGNORED)."""
    argv: list = []
    tool = _write_tool(
        tmp_path, argv, raw=(0, "Saved working directory\n", ""),
        operation="stash_push", message="wip", file_path=["a.py", "b.py"],
    )

    tool._git_stash_push(tmp_path)

    assert argv == [["stash", "push", "-m", "wip", "--", "a.py", "b.py"]], argv
    flat = [item for call in argv for item in call]
    assert "-a" not in flat and "-u" not in flat, argv


def test_stash_push_paths_still_win_over_file_path(tmp_path):
    """When both are given, the stash-specific ``paths`` list is the scope."""
    argv: list = []
    tool = _write_tool(
        tmp_path, argv, raw=(0, "", ""),
        operation="stash_push", message="wip", paths=["p.py"], file_path=["f.py"],
    )

    tool._git_stash_push(tmp_path)

    assert argv == [["stash", "push", "-m", "wip", "--", "p.py"]], argv


def test_stash_drop_validates_index(tmp_path):
    """Same index contract as stash_pop; a valid index drops stash@{N}."""
    argv: list = []
    tool = _write_tool(tmp_path, argv, operation="stash_drop", index=-1)

    assert tool._git_stash_drop(tmp_path) == (
        "Error: index must be a non-negative integer for stash_drop"
    )
    assert argv == []

    object.__setattr__(tool, "index", True)
    assert tool._git_stash_drop(tmp_path) == (
        "Error: index must be a non-negative integer for stash_drop"
    )
    assert argv == []

    valid = _write_tool(
        tmp_path, argv, raw=(0, "Dropped refs/stash@{2}\n", ""),
        operation="stash_drop", index=2,
    )
    out = valid._git_stash_drop(tmp_path)

    assert argv == [["stash", "drop", "stash@{2}"]], argv
    assert out.startswith("Dropped refs/stash@{2}"), out
    assert "execution_mode" in out, out


def test_stash_drop_missing_index_names_the_valid_range(tmp_path):
    """An absent stash index explains the range instead of a bare git error."""
    def fake_run_git_raw(repo_root, args, timeout=30):
        if args[:2] == ["stash", "list"]:
            return (0, "stash@{0}: WIP on main\nstash@{1}: other\n", "")
        return (1, "", "error: stash@{5} is not a valid reference\n")

    tool = _write_tool(tmp_path, [], operation="stash_drop", index=5)
    object.__setattr__(tool, "_run_git_raw", fake_run_git_raw)
    body = _body(tool._git_stash_drop(tmp_path))

    assert "5" in body and "does not exist" in body, body
    assert "0..1" in body, body


# ---------------------------------------------------------------------------
# show_file: the source is no longer a lie
# ---------------------------------------------------------------------------

def test_show_file_working_returns_disk_bytes_not_head_blob(tmp_path):
    """``source="working"`` reads the file as it is NOW, never the blob."""
    (tmp_path / "a.txt").write_text("WORKING-EDIT\nsecond line\n")
    argv: list = []
    tool = _tool(
        tmp_path,
        argv,
        raw=(0, "HEAD-BLOB\nold line\n", ""),
        operation="show_file",
        path="a.txt",
        source="working",
    )

    out = tool._git_show_file(tmp_path)

    assert "WORKING-EDIT" in out, f"the uncommitted edit must be visible: {out!r}"
    assert "HEAD-BLOB" not in out, (
        f"source='working' must not return the committed blob: {out!r}"
    )
    assert argv == [], f"a working-tree read must not consult git at all: {argv!r}"


def test_show_file_names_the_source_it_used(tmp_path):
    """A reader must never have to guess whether it saw disk or history."""
    (tmp_path / "a.txt").write_text("disk\n")
    argv: list = []

    working = _tool(
        tmp_path, argv, operation="show_file", path="a.txt", source="working"
    )._git_show_file(tmp_path)
    assert working.splitlines()[0].startswith("source: working"), (
        f"the working read must name its source on the first line: {working!r}"
    )

    committed = _tool(
        tmp_path,
        argv,
        raw=(0, "blob\n", ""),
        operation="show_file",
        path="a.txt",
        source="committed",
    )._git_show_file(tmp_path)
    first = committed.splitlines()[0]
    assert first.startswith("source: HEAD:a.txt"), (
        f"the committed read must name its source on the first line: {committed!r}"
    )
    assert "from history not the working tree" in first, (
        f"the committed read must say it read history, not disk: {first!r}"
    )


def test_show_file_committed_matches_head_blob(tmp_path):
    """``source="committed"`` is exactly ``git show <ref>:<path>``."""
    (tmp_path / "a.txt").write_text("UNCOMMITTED\n")
    argv: list = []
    tool = _tool(
        tmp_path,
        argv,
        raw=(0, "AT-HEAD\n", ""),
        operation="show_file",
        path="a.txt",
        source="committed",
    )

    out = tool._git_show_file(tmp_path)

    assert argv == [["show", "--no-ext-diff", "--no-textconv", "HEAD:a.txt"]], (
        f"the committed read must be a single <ref>:<path> show: {argv!r}"
    )
    assert "AT-HEAD" in out, f"the HEAD blob must be returned: {out!r}"
    assert "UNCOMMITTED" not in out, (
        f"the committed read must not leak working-tree bytes: {out!r}"
    )


def test_show_file_line_window_is_identical_for_both_sources(tmp_path):
    """``line_start``/``line_end`` must mean the same thing for both sources."""
    content = "\n".join(f"l{i}" for i in range(1, 11)) + "\n"
    (tmp_path / "a.txt").write_text(content)
    argv: list = []
    window = {"operation": "show_file", "path": "a.txt", "line_start": 3, "line_end": 5}

    working = _body(
        _tool(tmp_path, argv, source="working", **window)._git_show_file(tmp_path)
    )
    committed = _body(
        _tool(tmp_path, argv, raw=(0, content, ""), source="committed", **window)
        ._git_show_file(tmp_path)
    )

    # The only permitted difference is the naming line.
    def _sans_source(body: str) -> list:
        return [line for line in body.splitlines() if not line.startswith("source: ")]

    assert _sans_source(working) == ["l3", "l4", "l5"], working
    assert _sans_source(committed) == ["l3", "l4", "l5"], committed


# ---------------------------------------------------------------------------
# diff: a LIST of paths is the union, and an empty result explains itself
# ---------------------------------------------------------------------------

def test_diff_path_list_returns_hunks_for_every_named_path(tmp_path):
    """A list must be ONE ``diff -- p1 p2`` call that returns both hunks."""
    for name in ("a.txt", "b.txt"):
        (tmp_path / name).write_text("x\n")
    argv: list = []
    hunks = {
        "a.txt": "--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-old-a\n+new-a\n",
        "b.txt": "--- a/b.txt\n+++ b/b.txt\n@@ -1 +1 @@\n-old-b\n+new-b\n",
    }

    def fake_raw(repo_root, args, timeout=30):
        argv.append(list(args))
        # git renders ONE stream carrying a hunk per changed path, and the
        # diff verdict is derived from the EXIT CODE, so the seam under test is
        # the ``(rc, stdout, stderr)`` one, not the string one.
        return 0, "".join(hunk for path, hunk in hunks.items() if path in args), ""

    tool = _tool(tmp_path, argv, operation="diff", file_path=["a.txt", "b.txt"])
    object.__setattr__(tool, "_run_git_raw", fake_raw)

    out = tool._git_diff(tmp_path)

    assert argv == [
        ["diff", "--no-ext-diff", "--no-textconv", "--", "a.txt", "b.txt"]
    ], f"a path list must be a single union invocation: {argv!r}"
    assert "new-a" in out and "new-b" in out, (
        f"hunks for BOTH named paths must be returned: {out!r}"
    )


@pytest.mark.parametrize("paths", [None, ["a.txt"]])
def test_empty_diff_says_why(tmp_path, paths):
    """Silent empty output is the failure mode; the two cases must differ."""
    (tmp_path / "a.txt").write_text("x\n")
    argv: list = []
    kwargs = {"operation": "diff"}
    if paths is not None:
        kwargs["file_path"] = paths

    tool = _tool(tmp_path, argv, git_out="", **kwargs)
    out = tool._git_diff(tmp_path)

    assert "no diff output" in out, f"an empty diff must explain itself: {out!r}"
    if paths is None:
        assert "No changes" in out, f"whole-tree empty means nothing changed: {out!r}"
    else:
        assert "Nothing matched" in out and "a.txt" in out, (
            f"a scoped empty diff must say nothing matched the named path: {out!r}"
        )


# ---------------------------------------------------------------------------
# log: ref=/commit= must scope the log, and the format must not be lossy
# ---------------------------------------------------------------------------

#: What ``git log`` must be asked for when no revision is selected.  It USED to
#: end in ``--oneline``, which drops the date and the diffstat: a caller asking
#: "what happened" got neither WHEN it happened nor how big it was.  The argv
#: now names the date and the per-commit format it wants instead of accepting a
#: lossy alias -- and this constant is what the other pinning modules use too.
LOG_BASE = [
    "log",
    "--no-ext-diff",
    "--no-textconv",
    "--max-count=50",
    "--date=iso",
    "--format=%H %ad %s",
    "--shortstat",
]


def test_log_ref_scopes_the_log(tmp_path):
    """``ref=`` used to be ignored here; it now selects the revision."""
    argv: list = []
    _tool(tmp_path, argv, operation="log", ref="release-1.0")._git_log(tmp_path)

    assert argv and argv[0][0] == "log", argv
    assert argv[0][-1] == "release-1.0", (
        f"ref= must reach git as the log revision: {argv!r}"
    )


def test_log_commit_scopes_the_log(tmp_path):
    """``commit=`` used to be ignored here too; it now selects the revision."""
    argv: list = []
    _tool(tmp_path, argv, operation="log", commit="release-1.0")._git_log(tmp_path)

    assert argv == [LOG_BASE + ["release-1.0"]], (
        f"commit= must reach git as the log revision: {argv!r}"
    )


def test_log_without_ref_stays_head(tmp_path):
    """An omitted revision must NOT be added (HEAD is git's own default)."""
    argv: list = []
    _tool(tmp_path, argv, operation="log")._git_log(tmp_path)

    assert argv == [list(LOG_BASE)], (
        f"an omitted revision must leave the log argv without one: {argv!r}"
    )


def test_log_asks_for_dates_and_a_diffstat(tmp_path):
    """``--oneline`` is lossy: no date, no diffstat.  The argv must not use it.

    ``--oneline`` renders ``<sha> <subject>`` and nothing else, so a caller
    could not tell WHEN a commit landed -- nor how large it was -- from a log
    it explicitly asked to inspect.  Naming ``--date``/``--format``/``--shortstat``
    says out loud what the tool wants instead of inheriting a terse preset.
    """
    argv: list = []
    _tool(tmp_path, argv, operation="log")._git_log(tmp_path)

    assert "--oneline" not in argv[0], (
        f"--oneline drops the date and the diffstat: {argv[0]!r}"
    )
    assert "--date=iso" in argv[0], argv[0]
    assert "--format=%H %ad %s" in argv[0], argv[0]
    assert "--shortstat" in argv[0], argv[0]


@pytest.mark.parametrize("field", ["branch", "ref", "commit"])
def test_log_takes_one_revision_selector(tmp_path, field):
    """``branch``/``ref``/``commit`` are ONE selector: two values are refused.

    The old code tested them in a fixed order and silently dropped the rest,
    so ``log(branch="main", commit="dev")`` returned HEAD's history while
    looking scoped.  A contradictory request is now a loud error naming both.
    """
    other = {"branch": "commit", "ref": "branch", "commit": "ref"}[field]
    argv: list = []
    out = _tool(
        tmp_path, argv, operation="log", **{field: "main", other: "dev"}
    )._git_log(tmp_path)

    assert argv == [], f"a contradictory revision must not reach git: {argv!r}"
    assert out.startswith("Error:"), out
    assert "main" in out and "dev" in out, (
        f"the refusal must name both selector values it was given: {out!r}"
    )


def test_log_equal_selectors_are_one_revision(tmp_path):
    """The SAME revision given twice is not a conflict: one argv element."""
    argv: list = []
    _tool(tmp_path, argv, operation="log", branch="main", ref="main")._git_log(tmp_path)

    assert argv == [LOG_BASE + ["main"]], argv


# ---------------------------------------------------------------------------
# branch: pattern= must filter the listing it is documented for
# ---------------------------------------------------------------------------

def test_branch_pattern_scopes_the_listing(tmp_path):
    """``pattern`` was documented for show_ref and silently DROPPED here.

    ``branch(pattern="fix/*")`` therefore listed EVERY branch, and a caller
    reading the output had no way to tell the filter had not been applied.
    """
    argv: list = []
    _tool(tmp_path, argv, operation="branch", pattern="fix/*")._git_branch(tmp_path)

    assert argv == [["branch", "--list", "fix/*"]], (
        f"pattern= must reach git as a --list filter: {argv!r}"
    )


def test_branch_pattern_keeps_all_branches_flag(tmp_path):
    """``-a`` still comes first; the filter is added after it."""
    argv: list = []
    _tool(
        tmp_path, argv, operation="branch", pattern="fix/*", all_branches=True
    )._git_branch(tmp_path)

    assert argv == [["branch", "-a", "--list", "fix/*"]], argv


def test_branch_without_pattern_stays_plain(tmp_path):
    """An omitted pattern must not add ``--list`` (argv stays byte-identical)."""
    argv: list = []
    _tool(tmp_path, argv, operation="branch")._git_branch(tmp_path)

    assert argv == [["branch"]], argv


def test_branch_pattern_is_validated_before_git(tmp_path):
    """A metacharacter-bearing pattern is refused before any git call."""
    argv: list = []
    out = _tool(tmp_path, argv, operation="branch", pattern="fix;rm")._git_branch(
        tmp_path
    )

    assert argv == [], f"a refused pattern must not reach git: {argv!r}"
    assert out.startswith("Error:"), out


# ---------------------------------------------------------------------------
# reflog: the per-entry format must be named, not inherited
# ---------------------------------------------------------------------------

def test_reflog_argv_names_its_date_and_format(tmp_path):
    """``git reflog``'s default rendering is not a contract we can rely on.

    The argv used to be ``reflog -n<limit> <ref>``: whatever git decided to
    print was passed through, so the date was whatever the user's
    ``log.date`` config said and there was no stable per-entry field list.
    """
    argv: list = []
    _tool(tmp_path, argv, operation="reflog")._git_reflog(tmp_path)

    assert argv == [
        ["reflog", "-n20", "--date=iso", "--format=%h %gd %cd %gs", "HEAD"]
    ], f"reflog must name the date and fields it asks for: {argv!r}"


# ---------------------------------------------------------------------------
# blame: ref= must select the revision that is blamed
# ---------------------------------------------------------------------------

def test_blame_honours_ref(tmp_path):
    """``ref=`` used to be ignored by blame: it always blamed HEAD."""
    (tmp_path / "a.txt").write_text("x\n", encoding="utf-8")
    argv: list = []
    _tool(
        tmp_path, argv, operation="blame", file_path="a.txt", ref="HEAD~2"
    )._git_blame(tmp_path)

    assert argv == [["blame", "HEAD~2", "--", "a.txt"]], (
        f"ref= must reach git before the '--' path separator: {argv!r}"
    )


def test_blame_default_ref_argv_unchanged(tmp_path):
    """The default ``ref=HEAD`` must not add an argv element."""
    (tmp_path / "a.txt").write_text("x\n", encoding="utf-8")
    argv: list = []
    _tool(tmp_path, argv, operation="blame", file_path="a.txt")._git_blame(tmp_path)

    assert argv == [["blame", "--", "a.txt"]], argv


# ---------------------------------------------------------------------------
# show: file_path= is a CONTENT read, not a diff of the path
# ---------------------------------------------------------------------------

def test_show_file_path_returns_content_not_a_diff(tmp_path):
    """``show(file_path=...)`` must return the file's CONTENT at the commit.

    ``git show <commit> -- <path>`` prints a DIFF of that path; the tool passed
    the paths through and returned whatever came back, so a caller asking to
    see a file at a commit got a patch it was never told about.
    """
    (tmp_path / "a.txt").write_text("disk\n", encoding="utf-8")
    argv: list = []
    out = _body(
        _tool(
            tmp_path,
            argv,
            raw=(0, "line1\nline2\n", ""),
            operation="show",
            commit="HEAD",
            file_path="a.txt",
        )._git_show(tmp_path)
    )

    assert argv == [
        ["show", "--no-ext-diff", "--no-textconv", "HEAD:a.txt"]
    ], f"a scoped show must read <commit>:<path> CONTENT: {argv!r}"
    assert "line1" in out and "line2" in out, out
    assert "a.txt" in out, f"the result must name the path it printed: {out!r}"
    assert "diff --git" not in out, f"a scoped show must not return a diff: {out!r}"


def test_show_path_list_is_one_read_per_path(tmp_path):
    """A path LIST is one content read per path, each block naming its path."""
    argv: list = []
    tool = _tool(
        tmp_path,
        argv,
        raw=(0, "content\n", ""),
        operation="show",
        commit="HEAD",
        file_path=["a.txt", "b.txt"],
    )

    out = _body(tool._git_show(tmp_path))

    assert argv == [
        ["show", "--no-ext-diff", "--no-textconv", "HEAD:a.txt"],
        ["show", "--no-ext-diff", "--no-textconv", "HEAD:b.txt"],
    ], f"each named path must be read on its own: {argv!r}"
    assert "a.txt" in out and "b.txt" in out, out


def test_show_missing_path_at_commit_names_the_path(tmp_path):
    """An untracked path is an ERROR naming the path, never a silent blank."""
    argv: list = []
    out = _tool(
        tmp_path,
        argv,
        raw=(128, "", "fatal: path 'nope.txt' does not exist in 'HEAD'\n"),
        operation="show",
        commit="HEAD",
        file_path="nope.txt",
    )._git_show(tmp_path)

    assert out.startswith("Git command failed"), out
    assert "nope.txt" in out, f"the failure must name the path it could not read: {out!r}"


def test_show_refuses_format_with_a_scoped_read(tmp_path):
    """``format`` is a COMMIT formatter; a content read cannot honour it."""
    argv: list = []
    out = _tool(
        tmp_path,
        argv,
        operation="show",
        commit="HEAD",
        file_path="a.txt",
        format="%H %s",
    )._git_show(tmp_path)

    assert argv == [], f"an unhonourable format must not reach git: {argv!r}"
    assert out.startswith("Error:"), out
    assert "format" in out, out


def test_show_line_range_with_several_paths_does_not_drop_any(tmp_path):
    """A line range applies to ONE file: several paths are refused, all named.

    The range is honoured by slicing a single ``<commit>:<path>`` blob read, so
    a range combined with several paths can only ever slice the FIRST one and
    drop the rest -- an argument that was accepted and then ignored. The
    combination is refused loudly instead, and the refusal names EVERY path it
    refused (so a caller can see that none of them was silently skipped) as
    well as the range fields and ``file_path``.
    """
    argv: list = []
    out = _tool(
        tmp_path,
        argv,
        raw=(0, "L1\nL2\nL3\n", ""),
        operation="show",
        commit="HEAD",
        file_path=["a.txt", "b.txt"],
        line_start=1,
        line_end=2,
    )._git_show(tmp_path)

    body = _body(out)
    assert body.startswith("Error:"), body
    assert "line_start" in body and "line_end" in body, body
    assert "file_path" in body, body
    assert "a.txt" in body and "b.txt" in body, (
        f"the refusal must name EVERY refused path: {body!r}"
    )
    assert argv == [], f"an unhonourable combination must not reach git: {argv!r}"


# ---------------------------------------------------------------------------
# show_file: the DEFAULT is the working tree, and a missing file tells the truth
# ---------------------------------------------------------------------------

def test_show_file_omitted_source_reads_the_working_tree(tmp_path):
    """An OMITTED ``source`` must read the file as it is now, and say so.

    The default used to be the committed blob, silently -- so a caller could be
    handed history while believing it had read the working tree.  It is now the
    working tree, named on the first line, and no git call is made at all.
    """
    (tmp_path / "a.txt").write_text("UNCOMMITTED\n", encoding="utf-8")
    argv: list = []
    tool = _tool(
        tmp_path,
        argv,
        raw=(0, "AT-HEAD\n", ""),
        operation="show_file",
        path="a.txt",
    )

    out = tool._git_show_file(tmp_path)

    assert argv == [], f"the default read must not consult git: {argv!r}"
    assert out.splitlines()[0].startswith("source: working"), (
        f"the default read must name its source on the first line: {out!r}"
    )
    assert "UNCOMMITTED" in out, f"the uncommitted edit must be visible: {out!r}"
    assert "AT-HEAD" not in out, (
        f"the default must not return the committed blob: {out!r}"
    )


def _probe_tool(tmp_path, argv: list, probe_exit: int):
    """A ``show_file`` tool whose single ``cat-file -e`` probe reports ``exit``.

    ``_run_git_raw`` is the tool's EXISTING backend seam, so the existence probe
    is exercised through the same plumbing (and the same validation) as a real
    read -- nothing new is introduced for it.
    """
    tool = _tool(tmp_path, argv, operation="show_file", path="gone.txt")

    def fake_run_git_raw(repo_root, args, timeout=30):
        argv.append(list(args))
        if list(args)[:2] == ["worktree", "list"]:
            # Gate 2 worktree probe: answer as a LINKED lane worktree so
            # the verb under test runs.  Gate 2 itself is covered by
            # tests/test_git_write_lane_isolation_gates.py.
            return (0, "worktree /tmp/fake-primary-lane\n", "")
        assert args[:2] == ["cat-file", "-e"], args
        return (probe_exit, "", "")

    object.__setattr__(tool, "_run_git_raw", fake_run_git_raw)
    return tool


def test_show_file_missing_on_disk_but_present_at_head_says_so(tmp_path):
    """A missing working-tree file must NOT hide a committed version.

    The old failure said only "does not exist on disk"; the caller had no way
    to learn that the very same path IS committed.  It now probes once and says
    exactly what to pass next.
    """
    argv: list = []
    out = _probe_tool(tmp_path, argv, 0)._git_show_file(tmp_path)

    assert argv == [["cat-file", "-e", "HEAD:gone.txt"]], (
        f"one existence probe, against the default ref: {argv!r}"
    )
    assert out.startswith("Error:"), out
    assert "absent from the working tree" in out, out
    assert "DOES exist in HEAD" in out, (
        f"a present committed version must be named: {out!r}"
    )
    assert "source='committed'" in out, (
        f"the caller must be told which source to ask for: {out!r}"
    )


def test_show_file_missing_everywhere_says_there_is_no_fallback(tmp_path):
    """A miss in BOTH trees must say there is nothing to fall back to."""
    argv: list = []
    out = _probe_tool(tmp_path, argv, 1)._git_show_file(tmp_path)

    assert argv == [["cat-file", "-e", "HEAD:gone.txt"]], (
        f"one existence probe, against the default ref: {argv!r}"
    )
    assert out.startswith("Error:"), out
    assert "absent from the working tree" in out, out
    assert "does NOT exist in HEAD either" in out, (
        f"an absent committed version must be stated, not guessed: {out!r}"
    )


# ---------------------------------------------------------------------------
# show_file: a binary / non-UTF-8 file is REFUSED, not shown as mojibake
# ---------------------------------------------------------------------------

def test_show_file_working_refuses_a_binary_file(tmp_path):
    """A NUL byte means this is not a text file: refuse, do not show it."""
    (tmp_path / "bin.dat").write_bytes(b"PK\x03\x04\x00\x00payload")
    argv: list = []

    out = _tool(tmp_path, argv, operation="show_file", path="bin.dat")._git_show_file(
        tmp_path
    )

    assert argv == [], f"a refused read must not consult git: {argv!r}"
    assert out.startswith("Error:"), out
    assert "contains a NUL byte at offset 4" in out, out
    assert "text reader" in out, (
        f"the refusal must say show_file is a text reader: {out!r}"
    )
    assert "payload" not in out, f"the bytes must not be leaked: {out!r}"


def test_show_file_working_refuses_non_utf8_text(tmp_path):
    """Replacement characters used to turn latin-1 into plausible-looking text."""
    (tmp_path / "latin1.txt").write_bytes(b"caf\xe9 au lait\n")
    argv: list = []

    out = _tool(
        tmp_path, argv, operation="show_file", path="latin1.txt"
    )._git_show_file(tmp_path)

    assert out.startswith("Error:"), out
    assert "not UTF-8 text" in out, out
    assert "0xe9 at offset 3" in out, out
    assert "caf" not in out, f"no bytes may be echoed back: {out!r}"


def test_show_file_working_keeps_valid_multibyte_utf8(tmp_path):
    """Strict decoding must not refuse ordinary UTF-8."""
    (tmp_path / "u.txt").write_text("caf\u00e9 \u2615\n", encoding="utf-8")
    argv: list = []

    out = _tool(tmp_path, argv, operation="show_file", path="u.txt")._git_show_file(
        tmp_path
    )

    assert "caf\u00e9 \u2615" in out, out
    assert "Error:" not in out, out


def test_show_file_working_bound_tolerates_a_char_cut_by_the_bound(
    tmp_path, monkeypatch
):
    """The read bound may slice a multi-byte character in half; that is NOT a
    non-UTF-8 file, and the header must say the read was a prefix."""
    import tools.git_info_tool as git_info_tool

    monkeypatch.setattr(git_info_tool, "_SHOW_FILE_MAX_READ_BYTES", 8)
    (tmp_path / "cut.txt").write_bytes(b"abcdefg\xc3\xa9")
    argv: list = []

    out = _tool(tmp_path, argv, operation="show_file", path="cut.txt")._git_show_file(
        tmp_path
    )

    assert "abcdefg" in out, out
    assert "not UTF-8" not in out, (
        f"a character cut by the bound is not a decoding failure: {out!r}"
    )
    assert "first 8 bytes only" in out, (
        f"a bounded read must declare itself: {out!r}"
    )


# ---------------------------------------------------------------------------
# WRITE verb: restore_path -- `git checkout <sha> -- <paths>`
#
# The verb exists because the only way to put a path back was a WHOLE-TREE
# `checkout <ref>`, which moves HEAD and can discard unrelated work.  Every
# contract below is about that difference: the revision is resolved to an
# immutable SHA, the checkout is PATH-SCOPED, exactly one git invocation runs,
# and an unresolvable revision or a whole-tree path list is REFUSED rather than
# degraded into a bare checkout.
# ---------------------------------------------------------------------------


def test_restore_path_issues_path_scoped_checkout(tmp_path):
    """One `checkout <resolved sha> -- a.txt`; never the raw ref, never bare."""
    argv: list = []
    sha = "c0ffee1"
    tool = _write_tool(
        tmp_path, argv, raw=(0, f"{sha}\n", ""),
        operation="restore_path", commit="v1.2.3", file_path="a.txt",
    )

    body = _body(tool._git_restore_path(tmp_path))

    checkouts = [call for call in argv if call[:1] == ["checkout"]]
    assert checkouts == [["checkout", sha, "--", "a.txt"]], (
        f"the revision must be resolved to a SHA and the checkout must be "
        f"path-scoped: {argv!r}"
    )
    assert "Error:" not in body, body


def test_restore_path_accepts_a_path_list(tmp_path):
    """A path LIST is one invocation: a single `--`, then every named path."""
    argv: list = []
    sha = "c0ffee2"
    tool = _write_tool(
        tmp_path, argv, raw=(0, f"{sha}\n", ""),
        operation="checkout", commit="HEAD~2", file_path=["a.txt", "dir/b.txt"],
    )
    object.__setattr__(tool, "operation", "restore_path")

    body = _body(tool._git_restore_path(tmp_path))

    checkouts = [call for call in argv if call[:1] == ["checkout"]]
    assert checkouts == [["checkout", sha, "--", "a.txt", "dir/b.txt"]], (
        f"one checkout for the whole list, one '--' marker: {argv!r}"
    )
    assert checkouts[0].count("--") == 1, (
        f"the '--' separator must not repeat per path: {checkouts[0]!r}"
    )
    assert "Error:" not in body, body


def test_restore_path_refuses_unresolvable_rev(tmp_path):
    """An unresolvable revision must NOT fall back to HEAD or to a bare ref."""
    argv: list = []
    tool = _write_tool(
        tmp_path, argv, raw=(128, "", "error: unknown thing\n"),
        operation="checkout", commit="no-such-rev", file_path="a.txt",
    )
    object.__setattr__(tool, "operation", "restore_path")

    body = _body(tool._git_restore_path(tmp_path))

    assert [call for call in argv if call[:1] == ["checkout"]] == [], (
        f"nothing may be checked out when the revision is unknown: {argv!r}"
    )
    assert "revision" in body.lower(), (
        f"the refusal must name the REVISION as the failing input: {body!r}"
    )
    assert "no-such-rev" in body, (
        f"the refusal must name the revision that failed: {body!r}"
    )
    assert "path is required" not in body.lower(), (
        f"the paths were fine; the revision was not: {body!r}"
    )


def test_restore_path_never_issues_bare_checkout(tmp_path):
    """EVERY checkout this verb runs is path-scoped; HEAD is never moved."""
    argv: list = []
    sha = "c0ffee4"
    tool = _write_tool(
        tmp_path, argv, raw=(0, f"{sha}\n", ""),
        operation="checkout", file_path="a.txt",
    )
    object.__setattr__(tool, "operation", "restore_path")

    tool._git_restore_path(tmp_path)

    checkouts = [call for call in argv if call[:1] == ["checkout"]]
    assert checkouts, f"a restore must actually run a checkout: {argv!r}"
    for call in checkouts:
        assert "--" in call, (
            f"a checkout without '--' would move HEAD: {call!r}"
        )
        assert call != ["checkout", sha], (
            f"a whole-tree checkout discards unrelated work: {call!r}"
        )
        assert call[1] == sha, (
            f"the checkout target must be the resolved SHA: {call!r}"
        )


def test_restore_path_refuses_whole_tree_path_list(tmp_path):
    """``file_path=["."]`` is a whole-tree sweep: refuse it, do not run git."""
    argv: list = []
    sha = "c0ffee5"
    tool = _write_tool(
        tmp_path, argv, raw=(0, f"{sha}\n", ""),
        operation="checkout", commit="HEAD", file_path=["."],
    )
    object.__setattr__(tool, "operation", "restore_path")

    body = _body(tool._git_restore_path(tmp_path))

    assert [call for call in argv if call[:1] == ["checkout"]] == [], (
        f"a whole-tree path list must not reach git: {argv!r}"
    )
    assert "whole-tree" in body, (
        f"the refusal must name the whole-tree path: {body!r}"
    )


def test_restore_path_is_write_level():
    """Restoring over the working tree mutates the workspace: git:write."""
    tool = GitReadTool(
        session_id="s-verbs",
        workspace_id="ws-verbs",
        session_permissions={},
        operation="status",
    )
    object.__setattr__(tool, "operation", "restore_path")

    assert tool._get_operation_level([]) == "write", (
        "restore_path overwrites working-tree content and must be write-level"
    )


def test_restore_path_is_reachable_through_run(tmp_path):
    """``execute()`` DISPATCHES to restore_path: the verb is reachable, not
    merely implemented.

    Every other restore_path test above calls ``_git_restore_path`` directly,
    so a dispatch branch routed to the WRONG ``_git_*`` method would still
    leave them green (only the structural registration test looks at the
    dispatch table, and only for its presence).  This test drives the real
    entry point -- ``GitWriteTool.execute()``, the same entry
    ``tests/test_git_write_filesystem_binding.py`` uses -- and pins the argv
    dispatch actually produces.
    """
    argv: list = []
    sha = "c0ffee6"
    tool = _write_tool(
        tmp_path, argv, raw=(0, f"{sha}\n", ""),
        operation="restore_path", commit="HEAD", file_path=["a.txt"],
    )
    # execute() resolves the repo root itself; stub only the probe that would
    # need a real git binary, so the dispatch under test is untouched.
    with mock.patch.object(tool, "_git_repo_root", return_value=tmp_path):
        out = tool.execute()

    body = _body(out)
    checkouts = [call for call in argv if call[:1] == ["checkout"]]
    assert checkouts == [["checkout", sha, "--", "a.txt"]], (
        f"execute() must dispatch to restore_path's path-scoped checkout: {argv!r}"
    )
    assert "Unknown operation" not in body, (
        f"the dispatch table does not route restore_path: {body!r}"
    )
    for gate in ("Error: git:write denied", "Error: git:write requires"):
        assert gate not in body, (
            f"a write-capable session must be PERMITTED to restore a path: {body!r}"
        )



# ---------------------------------------------------------------------------
# diff / diff_cached: a MACHINE-READABLE verdict line FIRST
#
# Before this, a caller had to read English prose to learn whether the diff was
# empty ("(no diff output) No changes: ...") and could not tell a genuinely
# clean tree from a git that never ran: both used to be a string.  The first
# line of a patch-mode ``diff`` / ``diff_cached`` result is now a fixed
# key/value verdict; the human body follows UNCHANGED, and the
# ``execution_mode:``/``failure_reason:`` trailer stays last.
# ---------------------------------------------------------------------------

_VERDICT_KEYS = ("identical:", "scope: ", "source: ", "rc: ", "stderr: ")


def _first(out: str) -> str:
    return out.splitlines()[0]


def test_diff_patch_mode_first_line_is_identical_false(tmp_path):
    """Hunks => ``identical: false``, with the scope/source named on line 1."""
    (tmp_path / "a.txt").write_text("x\n")
    argv: list = []
    hunks = "--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-old\n+new\n"

    tool = _tool(tmp_path, argv, raw=(0, hunks, ""), operation="diff")
    out = tool._git_diff(tmp_path)
    lines = out.splitlines()

    assert lines[0] == (
        "identical: false | scope: whole-repo | source: working-tree-vs-index"
    ), f"line 1 must be the machine-readable verdict: {out!r}"
    # The human body is untouched, and starts on line 2.
    assert _body(out).splitlines()[1:] == hunks.splitlines(), (
        f"the hint/hunks body must be unchanged after the verdict: {out!r}"
    )
    # The diagnostics trailer is still LAST.
    assert lines[-2].startswith("execution_mode:"), out
    assert lines[-1].startswith("failure_reason:"), out


def test_diff_empty_patch_mode_first_line_is_identical_true(tmp_path):
    """An empty patch-mode diff is ``identical: true`` -- not a silent blank."""
    argv: list = []
    tool = _tool(tmp_path, argv, raw=(0, "", ""), operation="diff")

    out = tool._git_diff(tmp_path)

    assert _first(out) == (
        "identical: true | scope: whole-repo | source: working-tree-vs-index"
    ), f"line 1 must be the machine-readable verdict: {out!r}"
    assert "no diff output" in out and "No changes" in out, (
        f"the whole-tree empty hint must survive verbatim after the verdict: {out!r}"
    )


def test_diff_empty_patch_mode_scope_names_the_paths(tmp_path):
    """Scoped + empty => ``identical: true`` with the comma-joined path scope."""
    (tmp_path / "a.txt").write_text("x\n")
    (tmp_path / "b.txt").write_text("x\n")
    argv: list = []
    tool = _tool(
        tmp_path, argv, raw=(0, "", ""), operation="diff",
        file_path=["a.txt", "b.txt"],
    )

    out = tool._git_diff(tmp_path)

    assert _first(out) == (
        "identical: true | scope: a.txt,b.txt | source: working-tree-vs-index"
    ), f"scoped verdict must name the paths it was scoped to: {out!r}"
    assert "Nothing matched" in out and "a.txt" in out, (
        f"the scoped empty hint must survive verbatim after the verdict: {out!r}"
    )


def test_diff_cached_empty_scoped_first_line_is_identical_true(tmp_path):
    """``diff_cached`` names its OWN source: index-vs-HEAD, not working tree."""
    (tmp_path / "a.txt").write_text("x\n")
    argv: list = []
    tool = _tool(
        tmp_path, argv, raw=(0, "", ""), operation="diff_cached",
        file_path=["a.txt"],
    )

    out = tool._git_diff_cached(tmp_path)

    assert _first(out) == (
        "identical: true | scope: a.txt | source: index-vs-HEAD"
    ), f"line 1 must be the machine-readable verdict: {out!r}"
    assert argv == [
        ["diff", "--cached", "--no-ext-diff", "--no-textconv", "--", "a.txt"]
    ], f"the argv must not change: {argv!r}"
    assert "Nothing staged" in out and "git reset" in out, (
        f"an empty --cached diff must say nothing is STAGED and how to undo: {out!r}"
    )


def test_diff_cached_patch_mode_first_line_is_identical_false(tmp_path):
    """Staged hunks => ``identical: false`` + the hunks, unchanged."""
    argv: list = []
    hunks = "--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-old\n+new\n"
    tool = _tool(tmp_path, argv, raw=(0, hunks, ""), operation="diff_cached")

    out = tool._git_diff_cached(tmp_path)

    assert _first(out) == (
        "identical: false | scope: whole-repo | source: index-vs-HEAD"
    ), f"line 1 must be the machine-readable verdict: {out!r}"
    assert _body(out).splitlines()[1:] == hunks.splitlines(), (
        f"the staged hunks must be unchanged after the verdict: {out!r}"
    )


def test_diff_failure_first_line_is_identical_unknown_with_rc_and_stderr(tmp_path):
    """A git failure is ``unknown`` (NOT ``false``): it names rc and stderr.

    Domain boundary of this test: the failure is injected at the tool's git
    SEAM (``_run_git_raw``) -- this image has no git binary, so no real
    non-zero-exit git run is involved.  What is pinned is the tool's
    rendering of a bad exit code it received from git.
    """
    argv: list = []
    stderr = "fatal: bad revision 'nope'\nsecond line\n"
    tool = _tool(
        tmp_path, argv, raw=(128, "", stderr), operation="diff", commit1="nope",
    )

    out = tool._git_diff(tmp_path)
    lines = out.splitlines()

    # The source label names the range the ARGV attempted (commit1 -> the
    # working tree). It used to print the constant ``working-tree-vs-index``
    # even here, which named a layer that was never compared.
    assert lines[0] == (
        "identical: unknown | scope: whole-repo | source: nope..working-tree"
        " | rc: 128 | stderr: fatal: bad revision 'nope' second line"
    ), f"a failed git must never read as identical: {out!r}"
    # Diagnostics stay last, and today's error body is kept.
    assert lines[-2].startswith("execution_mode:"), out
    assert lines[-1].startswith("failure_reason:"), out
    assert "Git command failed (exit code 128)" in out, (
        f"the existing failure body must survive after the verdict: {out!r}"
    )


def test_diff_failure_stderr_is_collapsed_and_capped_at_200(tmp_path):
    """The stderr field is ONE line: newlines -> spaces, first 200 chars."""
    argv: list = []
    tool = _tool(
        tmp_path, argv, raw=(1, "", "x" * 300 + "\n"), operation="diff",
    )

    out = tool._git_diff(tmp_path)
    first = _first(out)
    field = first.split(" | stderr: ", 1)[1]

    assert "\n" not in first, f"the verdict must stay on ONE line: {first!r}"
    assert len(field) == 200, f"the stderr field must be capped at 200: {first!r}"
    assert first.startswith(
        "identical: unknown | scope: whole-repo | source: working-tree-vs-index"
        " | rc: 1 | stderr: x"
    ), first


def test_diff_failure_without_stderr_omits_the_stderr_field(tmp_path):
    """No stderr from git => no empty ``| stderr:`` field (rc still reported)."""
    argv: list = []
    tool = _tool(tmp_path, argv, raw=(1, "", ""), operation="diff")

    first = _first(tool._git_diff(tmp_path))

    assert first == (
        "identical: unknown | scope: whole-repo | source: working-tree-vs-index"
        " | rc: 1"
    ), f"an empty stderr must not produce an empty field: {first!r}"


@pytest.mark.parametrize(
    "operation, path, needle",
    [
        # ``diff`` validates inline (a wildcard is passed through to git there),
        # so the escape that refuses before git is an out-of-workspace path.
        ("diff", "../outside.txt", "outside.txt"),
        # ``diff_cached`` goes through ``_validated_rel_paths``: wildcards and
        # whole-tree paths are refused there.
        ("diff_cached", "*.txt", "'*.txt'"),
        ("diff_cached", "../outside.txt", "outside.txt"),
        ("diff_cached", ".", "whole-tree"),
    ],
)
def test_diff_refusals_emit_no_verdict_line(tmp_path, operation, path, needle):
    """A REFUSED diff never ran git, so it must not carry a verdict at all.

    ``identical:`` means "git told us"; a rejected path never reached git.

    Note: a NON-STR path cannot be exercised here -- ``GitReadTool`` declares
    ``file_path: str | list[str]``, so pydantic rejects it before the tool code
    runs (the ``Invalid file path type`` branches are unreachable defence).
    """
    (tmp_path / "a.txt").write_text("x\n")
    argv: list = []
    tool = _tool(tmp_path, argv, operation=operation, file_path=path)

    out = getattr(tool, f"_git_{operation}")(tmp_path)

    assert "identical:" not in out, (
        f"a refusal is not a diff result and must not fake a verdict: {out!r}"
    )
    assert needle in out, f"the refusal must name what was rejected: {out!r}"
    assert argv == [], f"a refused path must never reach git: {argv!r}"


def test_name_only_diff_keeps_its_header_and_gains_no_verdict(tmp_path):
    """DELIBERATE DEVIATION, pinned so it cannot drift silently.

    ``--name-only`` already emits a machine-readable header
    (``changed_paths:`` / ``complete:``), and the pinned contract in
    ``tests/tools/test_git_name_only.py`` reads every non-header line as a
    PATH -- a verdict line in front would be reported as a changed path.  So
    the verdict is emitted for PATCH-mode ``diff`` and for ``diff_cached``
    only; ``name_only`` keeps today's header and today's failure string.
    """
    argv: list = []
    tool = _tool(
        tmp_path, argv, raw=(0, "a.txt\nb.txt\n", ""), operation="diff",
        name_only=True,
    )

    out = tool._git_diff(tmp_path)

    assert "identical:" not in out, (
        f"name_only already has a machine-readable header: {out!r}"
    )
    assert _body(out).splitlines()[0] == "changed_paths: 2", out

    argv2: list = []
    failed = _tool(
        tmp_path, argv2, raw=(128, "", "fatal: boom\n"), operation="diff",
        name_only=True,
    )._git_diff(tmp_path)

    assert "identical:" not in failed, failed
    assert "Git command failed (exit code 128)" in failed, (
        f"name_only keeps today's failure rendering: {failed!r}"
    )



# ---------------------------------------------------------------------------
# THE SOURCE LABEL MUST NAME THE LAYER ACTUALLY COMPARED.
# The verdict/header line used to carry ONE constant label for every ``diff``,
# so a commit RANGE that compared two trees still claimed
# ``working-tree-vs-index``: a measurement whose root is a rumour.  These two
# tests pin the DERIVATION, and the matrix test is built so that a constant
# label cannot pass (six cases, six DIFFERENT expected strings, three of them
# in the same assertion as different values).
# ---------------------------------------------------------------------------


def _source_label(out: str) -> str:
    """The ``source:`` VALUE of a result: verdict field, or header label."""
    line = _first(out)
    if line.startswith("identical:"):
        fields = dict(
            part.split(": ", 1) for part in line.split(" | ") if ": " in part
        )
        return fields["source"]
    assert line.startswith("source: "), f"no source label on line 1: {out!r}"
    return line[len("source: "):].split(" ")[0]


def test_source_label_names_the_layer_actually_compared(tmp_path):
    """Six call shapes => six DIFFERENT labels; the range names the range."""
    (tmp_path / "a.txt").write_text("x\n")
    hunks = "--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-old\n+new\n"
    got = {}

    argv: list = []
    got["diff:no-commits"] = _source_label(
        _tool(tmp_path, argv, raw=(0, hunks, ""), operation="diff")
        ._git_diff(tmp_path)
    )

    argv = []
    got["diff:commit1+commit2"] = _source_label(
        _tool(
            tmp_path, argv, raw=(0, hunks, ""), operation="diff",
            commit1="a1b2c3", commit2="d4e5f6",
        )._git_diff(tmp_path)
    )

    argv = []
    got["diff:commit1-only"] = _source_label(
        _tool(
            tmp_path, argv, raw=(0, hunks, ""), operation="diff",
            commit1="a1b2c3",
        )._git_diff(tmp_path)
    )

    argv = []
    got["diff_cached"] = _source_label(
        _tool(tmp_path, argv, raw=(0, hunks, ""), operation="diff_cached")
        ._git_diff_cached(tmp_path)
    )

    argv = []
    got["show_file:committed"] = _source_label(
        _tool(
            tmp_path, argv, raw=(0, "blob\n", ""), operation="show_file",
            path="a.txt", source="committed", ref="HEAD",
        )._git_show_file(tmp_path)
    )

    argv = []
    got["show_file:working"] = _source_label(
        _tool(
            tmp_path, argv, operation="show_file", path="a.txt",
            source="working",
        )._git_show_file(tmp_path)
    )

    assert got == {
        "diff:no-commits": "working-tree-vs-index",
        "diff:commit1+commit2": "a1b2c3..d4e5f6",
        "diff:commit1-only": "a1b2c3..working-tree",
        "diff_cached": "index-vs-HEAD",
        "show_file:committed": "HEAD:a.txt",
        "show_file:working": "working:a.txt",
    }, f"each call shape must name its OWN compared layer: {got!r}"

    # A CONSTANT label cannot pass: the six labels are all distinct, and the
    # range in particular must never wear the working-tree label again.
    assert len(set(got.values())) == 6, f"labels collapsed onto a constant: {got!r}"
    assert got["diff:commit1+commit2"] != got["diff:no-commits"], got

    # The full first line, not just the extracted field: order is pinned.
    argv = []
    out = _tool(
        tmp_path, argv, raw=(0, hunks, ""), operation="diff",
        commit1="a1b2c3", commit2="d4e5f6",
    )._git_diff(tmp_path)
    assert _first(out) == (
        "identical: false | scope: whole-repo | source: a1b2c3..d4e5f6"
    ), f"a commit-range diff must name the range it compared: {out!r}"
    # The argv really did compare the range (the label is not decoration).
    assert argv == [["diff", "--no-ext-diff", "--no-textconv", "a1b2c3", "d4e5f6"]], (
        f"the label must describe the argv that ran: {argv!r}"
    )
    # The diagnostics trailer is still last (label did not eat it).
    assert out.splitlines()[-2].startswith("execution_mode:"), out
    assert out.splitlines()[-1].startswith("failure_reason:"), out


def test_source_label_derivation_is_pure_and_never_guesses():
    """The derivation itself: no git binary, no subprocess, no filesystem.

    ``tools.git_info_tool._derive_source_label`` is a pure function, so it is
    testable even where ``git`` is absent (as it is in this sandbox image).
    """
    assert _derive_source_label("diff") == "working-tree-vs-index"
    assert _derive_source_label(
        "diff", commit1="main", commit2="dev"
    ) == "main..dev"
    assert _derive_source_label("diff", commit1="main") == "main..working-tree"
    assert _derive_source_label("diff_cached") == "index-vs-HEAD"
    assert _derive_source_label(
        "show_file", source="committed", ref="v1.2", path="a.txt"
    ) == "v1.2:a.txt"
    assert _derive_source_label(
        "show_file", source="committed", path="a.txt"
    ) == "HEAD:a.txt", "an unset ref must name HEAD, the ref git reads"
    assert _derive_source_label(
        "show_file", source="working", path="a.txt"
    ) == "working:a.txt"

    # NEVER a plausible default: an unnamed layer says so, on one line.
    for kwargs in (
        {"operation": "show"},
        {"operation": "show_file", "source": "committed"},
        {"operation": "status"},
        {"operation": None},
    ):
        op = kwargs.pop("operation")
        label = _derive_source_label(op, **kwargs)
        assert label.startswith("unknown ("), f"{op!r} must not guess: {label!r}"
        assert label.endswith(")") and "\n" not in label, label
        assert label not in ("working-tree-vs-index", "index-vs-HEAD"), label

