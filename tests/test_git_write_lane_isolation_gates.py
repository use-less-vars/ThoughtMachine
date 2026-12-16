"""Lane-isolation gates for GitWriteTool (gates 1, 2 and 4).

The three gates under test:

Gate 1 -- commit reports the RESIDUAL DIRTY SET.  A successful commit names
the exact count and a capped list of the paths this checkout still has
modified or untracked that the commit itself did NOT name, computed in the
commit's own working_dir (so a sibling lane worktree's changes never appear).
With ``refuse_if_dirty=true`` the commit is refused before anything is staged,
and the refusal names those residual paths.

Gate 2 -- ``checkout`` / ``branch_create`` are REFUSED when they run in the
PRIMARY worktree (the shared checkout).  The refusal names the current branch
and the literal remedy ``worktree_add path=.worktrees/<lane> branch=<branch>``.
A linked (lane) worktree is unaffected.  The gate FAILS CLOSED: a worktree-list
probe that raises, exits non-zero or prints no usable entry is a REFUSAL too,
and the comparison is namespace-aware (container mode reports ``/workspace``
while ``repo_root`` is a HOST path).

Gate 4 -- ``worktree_add`` without ``branch=`` is refused unless the caller
passes ``detached_inspection=true`` (a branchless worktree is created DETACHED
and is not a usable lane).  The response ALWAYS reports
``git rev-parse --abbrev-ref HEAD`` of the new worktree, so "which branch did
I actually get" is checkable.

Hermetic: every git call is faked at the ``_run_git`` / ``_run_git_raw`` seam
(``_run_git`` delegates to ``_run_git_raw`` in production), so no subprocess
and no execution backend is ever reached.
"""

import pytest

from tools.git_write_tool import GitWriteTool

_TRAILER = "execution_mode: unavailable\nfailure_reason: none"
_REMEDY = "worktree_add path=.worktrees/<lane> branch=<branch>"
_SHA = "0123456789abcdef0123456789abcdef01234567"


def _tool(**overrides):
    params = {"operation": "commit", "message": "agent commit"}
    params.update(overrides)
    return GitWriteTool(**params)


def _write_tool(**overrides):
    """GitWriteTool with a write-capable effective session git permission."""
    overrides.setdefault("effective_permissions", {"git": "write"})
    return _tool(**overrides)


class _RawRecorder:
    """Fake _run_git_raw replaying queued (exit, stdout, stderr) tuples."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls = []
        self.repo_roots = []

    def __call__(self, repo_root, args, timeout=30):
        self.calls.append(list(args))
        self.repo_roots.append(repo_root)
        if self.results:
            return self.results.pop(0)
        return (0, "", "")


def _branch_fake(recorder, branch):
    """Fake _run_git that records argv; reports ``branch`` for the HEAD probe."""

    def fake_run_git(repo_root, args, timeout=30):
        recorder.append(list(args))
        if args[:2] == ["rev-parse", "--abbrev-ref"]:
            return branch + "\n"
        return "ok\n"

    return fake_run_git


# ---------------------------------------------------------------------------
# Gate 1: commit reports the residual dirty set.
# ---------------------------------------------------------------------------


def test_commit_reports_exact_residual_count_and_path(tmp_path):
    for name in ("a.py", "b.py", "c.py"):
        (tmp_path / name).write_text("x\n")
    tool = _write_tool(operation="commit", file_path=["a.py", "b.py"])
    raw = _RawRecorder((0, " M a.py\n M b.py\n M c.py\n", ""))
    calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "feat/x")  # noqa: SLF001

    result = tool._git_commit(tmp_path)  # noqa: SLF001

    # Committed paths are excluded: only the path the commit LEFT BEHIND is
    # reported, with an EXACT count and a capped bullet list.
    assert "Residual dirty paths not in this commit: 1" in result
    assert "  - c.py" in result
    assert "  - a.py" not in result
    assert "  - b.py" not in result
    assert result.endswith(_TRAILER)
    assert calls == [
        ["rev-parse", "--abbrev-ref", "HEAD"],
        ["add", "--", "a.py", "b.py"],
        ["commit", "-m", "agent commit", "--", "a.py", "b.py"],
    ]


def test_commit_residual_report_counts_untracked_and_renamed_paths(tmp_path):
    for name in ("a.py", "new.py"):
        (tmp_path / name).write_text("x\n")
    tool = _write_tool(operation="commit", file_path="a.py")
    porcelain = " M a.py\n?? new.py\nR  old.py -> moved.py\n"
    raw = _RawRecorder((0, porcelain, ""))
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake([], "feat/x")  # noqa: SLF001

    result = tool._git_commit(tmp_path)  # noqa: SLF001

    # Untracked and rename (new path) records count as residual; the committed
    # path does not.
    assert "Residual dirty paths not in this commit: 2" in result
    assert "  - new.py" in result
    assert "  - moved.py" in result
    assert "  - old.py" not in result


def test_commit_residual_status_probe_runs_in_the_commits_own_worktree(tmp_path):
    lane = tmp_path / "lane"
    lane.mkdir()
    (lane / "a.py").write_text("x\n")
    tool = _write_tool(operation="commit", file_path="a.py")
    raw = _RawRecorder((0, " M a.py\n", ""))
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake([], "feat/lane")  # noqa: SLF001

    result = tool._git_commit(lane)  # noqa: SLF001

    # The dirty set is scoped to the commit's own working_dir: the status probe
    # runs in the lane, never in the shared checkout.
    assert raw.calls == [["status", "--porcelain", "--untracked-files=all"]]
    assert raw.repo_roots == [lane]
    assert "Residual dirty paths not in this commit: 0" in result


def test_commit_residual_report_is_capped_at_twenty_paths(tmp_path):
    (tmp_path / "committed.py").write_text("x\n")
    tool = _write_tool(operation="commit", file_path="committed.py")
    porcelain = "".join(f" M f{i:02d}.py\n" for i in range(25))
    tool._run_git_raw = _RawRecorder((0, porcelain, ""))  # noqa: SLF001
    tool._run_git = _branch_fake([], "feat/x")  # noqa: SLF001

    result = tool._git_commit(tmp_path)  # noqa: SLF001

    assert "Residual dirty paths not in this commit: 25" in result
    assert result.count("  - f") == 20
    assert "  - ... and 5 more" in result


def test_commit_residual_report_on_clean_tree_is_zero(tmp_path):
    (tmp_path / "a.py").write_text("x\n")
    tool = _write_tool(operation="commit", file_path="a.py")
    tool._run_git_raw = _RawRecorder((0, "", ""))  # noqa: SLF001
    tool._run_git = _branch_fake([], "feat/x")  # noqa: SLF001

    result = tool._git_commit(tmp_path)  # noqa: SLF001

    assert "Residual dirty paths not in this commit: 0" in result
    assert "  - " not in result


def test_commit_residual_report_unknown_when_status_unreadable(tmp_path):
    (tmp_path / "a.py").write_text("x\n")
    tool = _write_tool(operation="commit", file_path="a.py")
    tool._run_git_raw = _RawRecorder((1, "", "fatal: index corrupt"))  # noqa: SLF001
    tool._run_git = _branch_fake([], "feat/x")  # noqa: SLF001

    result = tool._git_commit(tmp_path)  # noqa: SLF001

    # Never claim a clean tree when the state could not be read.
    assert "Residual dirty paths not in this commit: UNKNOWN" in result
    assert "Residual dirty paths not in this commit: 0" not in result


def test_commit_refuse_if_dirty_blocks_before_staging(tmp_path):
    for name in ("a.py", "b.py", "c.py"):
        (tmp_path / name).write_text("x\n")
    tool = _write_tool(
        operation="commit", file_path=["a.py", "b.py"], refuse_if_dirty=True
    )
    raw = _RawRecorder((0, " M a.py\n M b.py\n M c.py\n", ""))
    calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "feat/x")  # noqa: SLF001

    result = tool._git_commit(tmp_path)  # noqa: SLF001

    assert result.startswith("Error: commit refused (refuse_if_dirty=true)")
    assert "  - c.py" in result
    assert "Nothing was staged and no commit was created" in result
    # Bare refusal: no execution-mode trailer, and no write subprocess at all.
    assert "execution_mode" not in result
    assert calls == [["rev-parse", "--abbrev-ref", "HEAD"]]
    assert raw.calls == [["status", "--porcelain", "--untracked-files=all"]]


def test_commit_refuse_if_dirty_allows_when_no_residual_paths(tmp_path):
    (tmp_path / "a.py").write_text("x\n")
    tool = _write_tool(operation="commit", file_path="a.py", refuse_if_dirty=True)
    raw = _RawRecorder((0, " M a.py\n", ""), (0, " M a.py\n", ""))
    calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "feat/x")  # noqa: SLF001

    result = tool._git_commit(tmp_path)  # noqa: SLF001

    # Every dirty path is IN the commit, so the commit proceeds.
    assert "Error: commit refused" not in result
    assert ["commit", "-m", "agent commit", "--", "a.py"] in calls
    assert "Residual dirty paths not in this commit: 0" in result


def test_commit_refuse_if_dirty_fails_closed_when_status_unreadable(tmp_path):
    (tmp_path / "a.py").write_text("x\n")
    tool = _write_tool(operation="commit", file_path="a.py", refuse_if_dirty=True)
    tool._run_git_raw = _RawRecorder((1, "", "fatal: boom"))  # noqa: SLF001
    calls = []
    tool._run_git = _branch_fake(calls, "feat/x")  # noqa: SLF001

    result = tool._git_commit(tmp_path)  # noqa: SLF001

    assert result.startswith("Error: commit refused (refuse_if_dirty=true)")
    assert "could not be read" in result
    assert calls == [["rev-parse", "--abbrev-ref", "HEAD"]]


# ---------------------------------------------------------------------------
# Gate 2: checkout / branch_create refused in the PRIMARY worktree.
# ---------------------------------------------------------------------------


def _worktree_list(primary, lane):
    """``git worktree list --porcelain`` output: primary first, then the lane."""
    return f"worktree {primary}\nbranch refs/heads/main\n\nworktree {lane}\n"


def test_checkout_refused_in_primary_worktree(tmp_path):
    primary = str(tmp_path.resolve())
    lane = str((tmp_path / "lane").resolve())
    tool = _write_tool(operation="checkout", branch="feat/x")
    raw = _RawRecorder(
        (0, _worktree_list(primary, lane), ""),
        (0, "feat/x\n", ""),
    )
    calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "feat/x")  # noqa: SLF001

    result = tool._git_checkout(tmp_path)  # noqa: SLF001

    assert result.startswith("Error: checkout is refused in the PRIMARY worktree")
    assert "branch 'feat/x'" in result
    assert _REMEDY in result
    # Refused BEFORE any git write: no checkout argv, no switch.
    assert calls == []
    assert raw.calls == [
        ["worktree", "list", "--porcelain"],
        ["rev-parse", "--abbrev-ref", "HEAD"],
    ]
    assert "execution_mode" not in result


def test_branch_create_refused_in_primary_worktree(tmp_path):
    primary = str(tmp_path.resolve())
    lane = str((tmp_path / "lane").resolve())
    tool = _write_tool(operation="branch_create", branch="feat/new")
    raw = _RawRecorder(
        (0, _worktree_list(primary, lane), ""),
        (0, "feat/x\n", ""),
    )
    calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "feat/x")  # noqa: SLF001

    result = tool._git_branch_create(tmp_path)  # noqa: SLF001

    assert result.startswith("Error: branch_create is refused in the PRIMARY worktree")
    assert "branch 'feat/x'" in result
    assert _REMEDY in result
    assert calls == []
    assert raw.calls == [
        ["worktree", "list", "--porcelain"],
        ["rev-parse", "--abbrev-ref", "HEAD"],
    ]


def test_checkout_allowed_in_linked_lane_worktree(tmp_path):
    primary = str(tmp_path.resolve())
    lane = tmp_path / "lane"
    lane.mkdir()
    tool = _write_tool(operation="checkout", branch="feat/x")
    raw = _RawRecorder(
        (0, _worktree_list(primary, str(lane.resolve())), ""),
        (0, "feat/lane\n", ""),
        (0, f"{_SHA}\n", ""),
    )
    calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "feat/lane")  # noqa: SLF001

    result = tool._git_checkout(lane)  # noqa: SLF001

    assert "Checked out 'feat/x'." in result
    assert "previous state: branch 'feat/lane'" in result
    assert calls == [["checkout", "feat/x"]]


def test_branch_create_allowed_in_linked_lane_worktree(tmp_path):
    primary = str(tmp_path.resolve())
    lane = tmp_path / "lane"
    lane.mkdir()
    tool = _write_tool(operation="branch_create", branch="feat/new")
    raw = _RawRecorder(
        (0, _worktree_list(primary, str(lane.resolve())), ""),
        (0, f"{_SHA}\n", ""),
    )
    calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "feat/lane")  # noqa: SLF001

    result = tool._git_branch_create(lane)  # noqa: SLF001

    assert f"Created branch 'feat/new' at {_SHA}" in result
    assert calls == [
        ["rev-parse", "--abbrev-ref", "HEAD"],
        ["branch", "feat/new", _SHA],
    ]


def test_gate_2_refuses_when_worktree_list_is_unreadable(tmp_path):
    # Unreadable worktree list (non-zero exit): this checkout cannot be PROVEN
    # to be a lane, so the gate FAILS CLOSED and names the probe failure.
    # (This test used to assert the opposite -- the old fail-open.)
    tool = _write_tool(operation="branch_create", branch="feat/new")
    raw = _RawRecorder((1, "", "fatal: not a worktree"), (0, f"{_SHA}\n", ""))
    calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "feat/x")  # noqa: SLF001

    result = tool._git_branch_create(tmp_path)  # noqa: SLF001

    assert result.startswith(
        "Error: branch_create refused: the worktree state could not be read"
    )
    assert (
        "worktree-list probe failed: git worktree list failed: "
        "fatal: not a worktree" in result
    )
    assert "Nothing was changed" in result
    assert _REMEDY in result
    # Refused before any git write: no branch argv ran.
    assert calls == []


def test_gate_2_refuses_when_worktree_list_output_has_no_entry(tmp_path):
    # Parsable but EMPTY output proves nothing either: refused, naming it.
    tool = _write_tool(operation="checkout", branch="feat/x")
    raw = _RawRecorder((0, "not porcelain at all\n", ""), (0, f"{_SHA}\n", ""))
    calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "feat/x")  # noqa: SLF001

    result = tool._git_checkout(tmp_path)  # noqa: SLF001

    assert result.startswith(
        "Error: checkout refused: the worktree state could not be read"
    )
    assert (
        "worktree-list probe failed: git worktree list printed no worktree "
        "entry" in result
    )
    assert calls == []


def _containerized(tool, workspace_root):
    """Put ``tool`` in CONTAINERIZED mode bound to ``workspace_root`` (HOST path).

    The git backend then reports worktree paths under the container mount
    (``/workspace...``) while every ``repo_root`` the tool holds stays a HOST
    path. That mix is exactly what used to make Gate 2 fail OPEN.
    """
    tool._use_container_mode = lambda: True  # noqa: SLF001
    tool._resolved_workspace_path = str(workspace_root)  # noqa: SLF001
    return tool


def test_gate_2_refuses_container_reported_primary_branch_create(tmp_path):
    # Probe reports the container mount, repo_root is the HOST workspace root:
    # the SAME tree, so branch_create is refused.
    ws = tmp_path / "ws"
    ws.mkdir()
    tool = _containerized(
        _write_tool(operation="branch_create", branch="feat/new"), ws
    )
    raw = _RawRecorder(
        (0, _worktree_list("/workspace", "/workspace/.worktrees/lane"), ""),
        (0, "feat/x\n", ""),
    )
    calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "feat/x")  # noqa: SLF001

    result = tool._git_branch_create(ws)  # noqa: SLF001

    assert result.startswith(
        "Error: branch_create is refused in the PRIMARY worktree ('/workspace')"
    )
    assert "branch 'feat/x'" in result
    assert _REMEDY in result
    assert calls == []


def test_gate_2_refuses_container_reported_primary_checkout(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    tool = _containerized(_write_tool(operation="checkout", branch="feat/x"), ws)
    raw = _RawRecorder(
        (0, _worktree_list("/workspace", "/workspace/.worktrees/lane"), ""),
        (0, "feat/x\n", ""),
    )
    calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "feat/x")  # noqa: SLF001

    result = tool._git_checkout(ws)  # noqa: SLF001

    assert result.startswith(
        "Error: checkout is refused in the PRIMARY worktree ('/workspace')"
    )
    assert _REMEDY in result
    assert calls == []


def test_gate_2_allows_container_reported_lane_worktree(tmp_path):
    # Containerized, but the repo_root is the LINKED worktree (a lane): the
    # shared ``/workspace`` primary the probe reports is a DIFFERENT tree, so
    # the gate stays out of the way.
    ws = tmp_path / "ws"
    lane = ws / ".worktrees" / "foo"
    lane.mkdir(parents=True)
    listing = _worktree_list("/workspace", "/workspace/.worktrees/foo")

    tool = _containerized(
        _write_tool(operation="branch_create", branch="feat/new"), ws
    )
    raw = _RawRecorder((0, listing, ""), (0, f"{_SHA}\n", ""))
    calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "feat/lane")  # noqa: SLF001

    result = tool._git_branch_create(lane)  # noqa: SLF001

    assert f"Created branch 'feat/new' at {_SHA}" in result
    assert ["branch", "feat/new", _SHA] in calls

    tool = _containerized(_write_tool(operation="checkout", branch="feat/x"), ws)
    raw = _RawRecorder(
        (0, listing, ""), (0, "feat/lane\n", ""), (0, f"{_SHA}\n", "")
    )
    calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "feat/lane")  # noqa: SLF001

    result = tool._git_checkout(lane)  # noqa: SLF001

    assert "Checked out 'feat/x'." in result
    assert "previous state: branch 'feat/lane'" in result
    assert calls == [["checkout", "feat/x"]]


# ---------------------------------------------------------------------------
# Gate 4: worktree_add without branch= refused; head_ref always reported.
# ---------------------------------------------------------------------------


def test_worktree_add_without_branch_refused(tmp_path):
    tool = _write_tool(operation="worktree_add", path="wt")
    raw = _RawRecorder()
    calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "ok")  # noqa: SLF001

    result = tool._git_worktree_add(tmp_path)  # noqa: SLF001

    assert result.startswith("Error: worktree_add without branch= is refused")
    assert "DETACHED" in result
    assert "detached_inspection=true" in result
    # Refused before any git call at all: no probe, no worktree add.
    assert raw.calls == []
    assert calls == []


def test_worktree_add_branch_mismatch_path_still_reports_head_ref(tmp_path):
    # The mismatch branch of the success message must carry head_ref too.
    tool = _write_tool(operation="worktree_add", path="wt", branch="feat/t")
    other = "ffffffffffffffffffffffffffffffffffffffff"
    raw = _RawRecorder(
        (0, f"{_SHA}\n", ""),  # branch tip
        (0, "", ""),  # worktree list
        (0, f"{other}\n", ""),  # new worktree HEAD != requested tip
        (0, "feat/t\n", ""),  # head_ref
    )
    calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "feat/t")  # noqa: SLF001

    result = tool._git_worktree_add(tmp_path)  # noqa: SLF001

    assert "WARNING: requested branch 'feat/t' tip was" in result
    assert "head_ref: feat/t" in result
    # head_ref comes AFTER the warning so the mismatch is never buried.
    assert result.index("WARNING") < result.index("head_ref: feat/t")


def test_worktree_add_detached_inspection_creates_detached_and_reports_head_ref(
    tmp_path,
):
    tool = _write_tool(
        operation="worktree_add", path="wt", detached_inspection=True
    )
    raw = _RawRecorder((0, "", ""), (0, f"{_SHA}\n", ""), (0, "HEAD\n", ""))
    calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "ok")  # noqa: SLF001

    result = tool._git_worktree_add(tmp_path)  # noqa: SLF001

    assert ["worktree", "add", "wt", "HEAD"] in calls
    assert f"Created worktree at 'wt': DETACHED at {_SHA} (base: HEAD)" in result
    assert "head_ref: HEAD" in result
    assert result.endswith(_TRAILER)
    assert raw.calls == [
        ["worktree", "list", "--porcelain"],
        ["-C", "wt", "rev-parse", "HEAD"],
        ["-C", "wt", "rev-parse", "--abbrev-ref", "HEAD"],
    ]


def test_worktree_add_with_branch_reports_head_ref(tmp_path):
    tool = _write_tool(operation="worktree_add", path="wt", branch="feat/t")
    raw = _RawRecorder(
        (0, f"{_SHA}\n", ""),  # branch tip resolves
        (0, "", ""),  # worktree list
        (0, f"{_SHA}\n", ""),  # new worktree HEAD
        (0, "feat/t\n", ""),  # head_ref
    )
    calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "feat/t")  # noqa: SLF001

    result = tool._git_worktree_add(tmp_path)  # noqa: SLF001

    assert calls == [["worktree", "add", "wt", "feat/t"]]
    assert f"Created worktree at 'wt': branch 'feat/t' checked out at {_SHA}" in result
    assert "head_ref: feat/t" in result
    assert result.endswith(_TRAILER)


def test_worktree_add_head_ref_unknown_when_probe_fails(tmp_path):
    tool = _write_tool(operation="worktree_add", path="wt", detached_inspection=True)
    raw = _RawRecorder(
        (0, "", ""),
        (0, f"{_SHA}\n", ""),
        (1, "", "fatal: cannot read HEAD"),
    )
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake([], "ok")  # noqa: SLF001

    result = tool._git_worktree_add(tmp_path)  # noqa: SLF001

    # Never silently drop the field: an unreadable HEAD is reported as UNKNOWN
    # with git's own reason.
    assert (
        "head_ref: UNKNOWN (rev-parse --abbrev-ref HEAD failed: "
        "fatal: cannot read HEAD)" in result
    )


def test_worktree_add_container_reported_existing_target_is_refused(tmp_path):
    # The probe reports the ALREADY-REGISTERED target under the container mount
    # while the target path the tool holds is a HOST path: the SAME directory,
    # so the pre-refusal must fire (a bare compare skipped it in container
    # mode and let a re-registered target reach `git worktree add`).
    ws = tmp_path / "ws"
    ws.mkdir()
    tool = _containerized(
        _write_tool(
            operation="worktree_add", path=".worktrees/lane", branch="feat/t"
        ),
        ws,
    )
    raw = _RawRecorder(
        (0, f"{_SHA}\n", ""),  # branch tip resolves
        (0, _worktree_list("/workspace", "/workspace/.worktrees/lane"), ""),
    )
    calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "feat/t")  # noqa: SLF001

    result = tool._git_worktree_add(ws)  # noqa: SLF001

    assert result.startswith(
        "Error: a worktree is already registered at '.worktrees/lane'"
    )
    assert "remove it before adding" in result
    # Refused before any `git worktree add`: no worktree argv ran.
    assert calls == []


def test_worktree_remove_container_reported_registered_target_is_refused(
    tmp_path,
):
    # The probe reports the locked worktree under the container mount while the
    # target path the tool holds is a HOST path: the SAME worktree, so the
    # remove is refused without force (a bare compare skipped the pre-refusal
    # in container mode and let `git worktree remove` run).
    ws = tmp_path / "ws"
    ws.mkdir()
    tool = _containerized(
        _write_tool(operation="worktree_remove", path=".worktrees/lane"), ws
    )
    raw = _RawRecorder(
        (
            0,
            _worktree_list("/workspace", "/workspace/.worktrees/lane") + "locked\n",
            "",
        )
    )
    calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "ok")  # noqa: SLF001

    result = tool._git_worktree_remove(ws)  # noqa: SLF001

    assert result.startswith(
        "Error: refusing to remove worktree '.worktrees/lane': it is locked; "
        "retry with force=true"
    )
    # Refused before any `git worktree remove`: no remove argv ran.
    assert calls == []


# ---------------------------------------------------------------------------
# Hardening: a git backend that cannot RUN must not escape the gates.
#
# Every other test above fakes ``_run_git_raw`` (the probe seam) too, which
# HIDES the defect these gates used to have: when the execution backend is
# unusable the real probe RAISES (``RuntimeError``: no host-side git policy /
# no workspace binding), and that exception used to escape ``checkout``,
# ``branch_create`` and ``worktree_add``. Here the probe seam is left REAL --
# only ``_run_git`` (the subprocess seam) is faked, so no subprocess ever runs.
# ---------------------------------------------------------------------------


def _real_backend_raises(tool, repo_root):
    """True when the REAL execution backend raises for a git probe here."""
    try:
        tool._run_git_raw(  # noqa: SLF001
            repo_root, ["worktree", "list", "--porcelain"], timeout=30
        )
    except Exception:
        return True
    return False


def test_gate_probes_contain_a_raising_backend_and_fail_closed(tmp_path):
    """A backend that raises is contained; branch-moving ops FAIL CLOSED."""
    probe = _write_tool(operation="checkout", branch="feat/new")
    if not _real_backend_raises(probe, tmp_path):
        pytest.skip(
            "the execution backend resolves a git run in this environment, so "
            "the raising-backend path cannot be exercised"
        )

    # checkout / branch_create: the worktree probe never ran, so "this is a
    # lane worktree" cannot be shown either -> REFUSED, nothing run at all.
    for operation in ("checkout", "branch_create"):
        tool = _write_tool(operation=operation, branch="feat/new")
        calls = []
        tool._run_git = _branch_fake(calls, "feat/x")  # noqa: SLF001
        # _run_git_raw is deliberately NOT replaced: it raises for real.

        result = (
            tool._git_checkout(tmp_path)  # noqa: SLF001
            if operation == "checkout"
            else tool._git_branch_create(tmp_path)  # noqa: SLF001
        )

        # (a) no exception escaped, (b) the refusal FAILS CLOSED ...
        assert result.startswith(
            f"Error: {operation} refused: the worktree state could not be read"
        ), result
        assert _REMEDY in result
        assert "Nothing was changed" in result
        # ... (c) and no git verb ran: nothing staged, created or switched.
        assert calls == []

    # worktree_add: the unreadable head_ref is REPORTED as UNKNOWN with the
    # backend's own reason, and the response is still built.
    tool = _write_tool(
        operation="worktree_add", path="wt", detached_inspection=True
    )
    real_raw = tool._run_git_raw  # noqa: SLF001
    canned = [
        (0, "", ""),  # worktree list --porcelain (pre-existing probe)
        (0, f"{_SHA}\n", ""),  # -C wt rev-parse HEAD (pre-existing probe)
    ]

    def raw(repo_root, args, timeout=30):
        if args[:4] == ["-C", "wt", "rev-parse", "--abbrev-ref"]:
            # The probe under test: delegate to the REAL backend, which raises.
            return real_raw(repo_root, args, timeout=timeout)
        return canned.pop(0) if canned else (0, "", "")

    calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "ok")  # noqa: SLF001

    result = tool._git_worktree_add(tmp_path)  # noqa: SLF001

    head_ref_lines = [
        line for line in result.splitlines() if line.startswith("head_ref:")
    ]
    assert len(head_ref_lines) == 1, result
    assert head_ref_lines[0].startswith(
        "head_ref: UNKNOWN (rev-parse --abbrev-ref HEAD failed: "
    )
    # The detail is the exception's own text, not the empty-output fallback:
    # the raising path really was taken.
    assert "no output from git" not in head_ref_lines[0]
    assert f"Created worktree at 'wt': DETACHED at {_SHA} (base: HEAD)" in result
    # Only the detached-HEAD read and the single `worktree add` were issued.
    assert calls == [
        ["rev-parse", "--abbrev-ref", "HEAD"],
        ["worktree", "add", "wt", "HEAD"],
    ]

