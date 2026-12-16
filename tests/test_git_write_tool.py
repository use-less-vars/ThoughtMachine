"""Tests for the GitWriteTool._git_commit permission and safety gates.

Policy: ``_git_commit`` applies the following gates, in order:

1. the effective session ``git`` permission gate -- the effective ``git``
   grain injected by the ToolExecutor (the legacy
   ``agent_config["session_permissions"]`` field is never consulted); a
   ``"write"``/``"full"``/``"ask"`` grant is required.
2. the write-on-feature-branch (``wofb``) branch gate: a grant restricted to
   feature branches refuses a protected branch (``dev``, ``master``,
   ``main``).  A plain ``"write"`` grant is NOT branch-restricted; feature
   branches (``feat/*``, ``fix/*``, ``refactor/*``, ``chore/*``, ``docs/*``,
   ``release/*``, others) and a bare ``feat/`` prefix (including
   whitespace-only suffixes) are allowed.
3. explicit ``file_path``(s) are required -- ``git add -A`` is never issued.
4. a detached-HEAD gate: on every checkout, ``rev-parse --abbrev-ref HEAD``
   reporting the literal ``"HEAD"`` refuses the commit with the named
   ``_DETACHED_HEAD_ERROR`` message (for every grant, including
   ``write``/``ask``).

An operator-managed worktree (``.git`` is a gitfile) is NO LONGER
special-cased: none of the gates above consults the worktree check or the
execution mode, so a write commit behaves identically on a plain checkout and
inside a worktree.  An execution-mode outage/denial is no longer converted
into a worktree refusal -- it surfaces loudly from the execution layer.

These tests exercise ``GitWriteTool._git_commit`` directly (bypassing the
``execute()`` validation layer) to lock down the internal policy gates.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tools.git_write_tool import GitWriteTool

FLAG_ERROR = 'Error: git:write denied: session git_write permission is not "write"'
OPERATOR_ERROR = "Error: commits in this workspace are performed host-side by the operator (workspace is an operator-managed git worktree)"


def _tool(**overrides):
    params = {"operation": "commit", "message": "agent commit"}
    params.update(overrides)
    return GitWriteTool(**params)


class _RecordingManager:
    """Records every manager.exec() call; always succeeds."""

    def __init__(self):
        self.calls = []

    def exec(self, cmd, **kwargs):
        self.calls.append((list(cmd), kwargs))
        return {"exit_code": 0, "stdout": "ok\n", "stderr": ""}


class _RecordingExec:
    """Stand-in for _exec_container_raw/_exec_host_raw that records calls."""

    def __init__(self, stdout="ok\n", branch="feat/x\n"):
        self.calls = []
        self.stdout = stdout
        self.branch = branch

    def __call__(self, repo_root, args, **kwargs):
        self.calls.append((repo_root, list(args), kwargs))
        manager = kwargs.get("manager")
        if manager is not None:
            manager.exec(
                ["git"] + list(args),
                workdir=str(repo_root),
                timeout=kwargs.get("timeout", 30),
            )
        if args[:2] == ["rev-parse", "--abbrev-ref"]:
            return (0, self.branch, "")
        return (0, self.stdout, "")


def _branch_fake(recorder, branch):
    """Fake _run_git that records each call's argv."""

    def fake_run_git(repo_root, args, timeout=30):
        recorder.append(list(args))
        if args[:2] == ["rev-parse", "--abbrev-ref"]:
            return branch + "\n"
        return "ok\n"

    return fake_run_git


def _assert_no_commit_subprocess(exec_container, exec_host):
    assert exec_container.calls == []
    assert exec_host.calls == []


def _point_container_dispatch(tool):
    """Aim the git resource dispatch at the FAKE container seam.

    Gate 1's residual-dirty probe runs through ``_run_git_raw``, which resolves
    the git resource BEFORE dispatching. A unit test has no registry, so that
    resolution reports the resource unavailable and raises. Told
    "containerized" with a recording manager, the probe reaches the fake
    ``_exec_container_raw`` and stays observable.
    """
    # A test that scripts the resource dispatch itself keeps it
    # (unavailable / host_fallback / its own manager).
    if "_resolve_resource_execution" in vars(tool):
        return
    tool._resolve_resource_execution = lambda: (  # noqa: SLF001
        {"mode": "containerized", "detail": "test fake", "failure_reason": None},
        _RecordingManager(),
    )


def _assert_only_residual_status_probe(exec_container, exec_host):
    """Gate 1 adds exactly ONE read-only probe after a successful commit.

    The residual dirty set is read with ``git status --porcelain
    --untracked-files=all`` in the commit's own working_dir. Nothing else
    reaches the execution layer, and the host backend is never called.
    """
    assert [args for (_r, args, _kw) in exec_container.calls] == [
        ["status", "--porcelain", "--untracked-files=all"]
    ]
    assert exec_host.calls == []


def test_worktree_commit_blocked_on_dev_by_default():
    """No operator flag -> blocked before any git call, even on dev."""
    tool = _tool()
    calls = []
    exec_container = _RecordingExec()
    exec_host = _RecordingExec()
    tool._use_container_mode = lambda: True  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "dev")  # noqa: SLF001
    tool._exec_container_raw = exec_container  # noqa: SLF001
    tool._exec_host_raw = exec_host  # noqa: SLF001
    _point_container_dispatch(tool)

    result = tool._git_commit("/tmp/repo")

    assert FLAG_ERROR in result
    assert calls == []
    _assert_no_commit_subprocess(exec_container, exec_host)


def test_worktree_commit_not_refused_on_main_with_write_grant(tmp_path):
    """A write grant in an operator-managed worktree is NOT worktree-blocked.

    The operator-managed-worktree gate is removed: a plain ``write`` grant is
    not branch-restricted, so even on the protected branch ``main`` the commit
    runs (it is only the ``write_on_feature_branch`` grant that is restricted).
    """
    (tmp_path / "agent_change.py").write_text("print('x')\n")
    tool = _tool(
        file_path="agent_change.py",
        effective_permissions={"git": "write"},
    )
    calls = []
    exec_container = _RecordingExec()
    exec_host = _RecordingExec()
    tool._use_container_mode = lambda: True  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "main")  # noqa: SLF001
    tool._exec_container_raw = exec_container  # noqa: SLF001
    tool._exec_host_raw = exec_host  # noqa: SLF001
    _point_container_dispatch(tool)

    result = tool._git_commit(tmp_path)

    assert "ok\n" in result
    assert OPERATOR_ERROR not in result
    assert calls == [
        ["rev-parse", "--abbrev-ref", "HEAD"],
        ["add", "--", "agent_change.py"],
        ["commit", "-m", "agent commit", "--", "agent_change.py"],
    ]
    _assert_only_residual_status_probe(exec_container, exec_host)


def test_feature_branch_commit_allowed_with_flag_container_mode(tmp_path):
    """Flag + unprotected branch + container mode -> commit runs in container."""
    (tmp_path / "agent_change.py").write_text("print('x')\n")
    tool = _tool(
        file_path="agent_change.py",
        effective_permissions={"git": "write"},
    )
    manager = _RecordingManager()
    exec_container = _RecordingExec()
    exec_host = _RecordingExec()
    tool._use_container_mode = lambda: True  # noqa: SLF001
    tool._resolve_resource_execution = lambda *a, **k: (  # noqa: SLF001
        {"mode": "containerized", "detail": "test"},
        manager,
    )
    tool._exec_container_raw = exec_container  # noqa: SLF001
    tool._exec_host_raw = exec_host  # noqa: SLF001
    _point_container_dispatch(tool)

    result = tool._git_commit(tmp_path)

    assert "ok\n" in result
    assert OPERATOR_ERROR not in result
    container_args = [args for (_r, args, _kw) in exec_container.calls]
    # Gate 1 adds one read-only residual-dirty status probe after the commit.
    assert [a[0] for a in container_args] == [
        "rev-parse",
        "add",
        "commit",
        "status",
    ]
    assert ["rev-parse", "--abbrev-ref", "HEAD"] in container_args
    assert ["add", "--", "agent_change.py"] in container_args
    assert all("-A" not in a for a in container_args)
    assert ["commit", "-m", "agent commit", "--", "agent_change.py"] in container_args
    assert all("--no-verify" not in a for a in container_args)
    assert exec_host.calls == []
    assert [cmd[1] for cmd, _kw in manager.calls] == [
        "rev-parse",
        "add",
        "commit",
        "status",
    ]


def test_feature_branch_commit_denied_without_flag():
    """No effective grant -> flag gate fires before any git call."""
    tool = _tool(agent_config={})
    calls = []
    exec_container = _RecordingExec()
    exec_host = _RecordingExec()
    tool._use_container_mode = lambda: True  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "feat/x")  # noqa: SLF001
    tool._exec_container_raw = exec_container  # noqa: SLF001
    tool._exec_host_raw = exec_host  # noqa: SLF001
    _point_container_dispatch(tool)

    result = tool._git_commit("/tmp/repo")

    assert FLAG_ERROR in result
    assert calls == []
    _assert_no_commit_subprocess(exec_container, exec_host)


def test_feature_branch_commit_allowed_on_non_protected_branch(tmp_path):
    """Unprotected branch (release/1.0) -> full add+commit with no fallback."""
    (tmp_path / "agent_change.py").write_text("print('x')\n")
    tool = _tool(
        file_path="agent_change.py",
        effective_permissions={"git": "write"},
    )
    calls = []
    exec_container = _RecordingExec()
    exec_host = _RecordingExec()
    tool._use_container_mode = lambda: True  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "release/1.0")  # noqa: SLF001
    tool._exec_container_raw = exec_container  # noqa: SLF001
    tool._exec_host_raw = exec_host  # noqa: SLF001
    _point_container_dispatch(tool)

    result = tool._git_commit(tmp_path)

    assert "ok\n" in result
    assert OPERATOR_ERROR not in result
    assert calls == [
        ["rev-parse", "--abbrev-ref", "HEAD"],
        ["add", "--", "agent_change.py"],
        ["commit", "-m", "agent commit", "--", "agent_change.py"],
    ]
    assert all("-A" not in c for c in calls)
    _assert_only_residual_status_probe(exec_container, exec_host)


def test_write_commit_in_worktree_host_mode_fails_loud(tmp_path):
    """A host-mode worktree commit no longer yields a worktree refusal.

    Guard B (the operator-managed-worktree exemption) is gone, so execution
    mode is not consulted by the commit gate.  The execution layer's fail-loud
    denial (here: host git with no workspace id bound) propagates as a
    ``RuntimeError`` -- exactly what a plain checkout gets -- instead of being
    masked behind the removed operator-worktree error string.
    """
    (tmp_path / "agent_change.py").write_text("print('x')\n")
    tool = _tool(
        file_path="agent_change.py",
        effective_permissions={"git": "write"},
    )
    exec_container = _RecordingExec()
    exec_host = _RecordingExec()
    tool._use_container_mode = lambda: False  # noqa: SLF001
    tool._exec_container_raw = exec_container  # noqa: SLF001
    tool._exec_host_raw = exec_host  # noqa: SLF001
    _point_container_dispatch(tool)

    with pytest.raises(RuntimeError) as excinfo:
        tool._git_commit(tmp_path)

    assert OPERATOR_ERROR not in str(excinfo.value)
    _assert_no_commit_subprocess(exec_container, exec_host)


def test_write_commit_in_worktree_container_unavailable_fails_loud(tmp_path):
    """An unavailable container resource is no longer a worktree refusal.

    Guard B used to turn this into a clean operator error; with it removed the
    execution layer's fail-loud ``RuntimeError`` ("containerized git execution
    unavailable") propagates -- no silent host fallback, no worktree-specific
    refusal -- matching a plain checkout.
    """
    (tmp_path / "agent_change.py").write_text("print('x')\n")
    tool = _tool(
        file_path="agent_change.py",
        effective_permissions={"git": "write"},
    )
    exec_container = _RecordingExec()
    exec_host = _RecordingExec()
    tool._use_container_mode = lambda: True  # noqa: SLF001
    tool._resolve_resource_execution = lambda *a, **k: (  # noqa: SLF001
        {"mode": "unavailable", "detail": "docker daemon unreachable", "failure_reason": "policy denial"},
        None,
    )
    tool._exec_container_raw = exec_container  # noqa: SLF001
    tool._exec_host_raw = exec_host  # noqa: SLF001
    _point_container_dispatch(tool)

    with pytest.raises(RuntimeError, match="containerized git execution unavailable"):
        tool._git_commit(tmp_path)

    _assert_no_commit_subprocess(exec_container, exec_host)


def test_write_commit_in_worktree_host_fallback_fails_loud(tmp_path):
    """A degraded (host_fallback) resource is no longer a worktree refusal.

    Guard B used to turn this into a clean operator error; with it removed the
    execution layer fails loud instead of silently host-running, matching a
    plain checkout (no host or container subprocess runs).
    """
    (tmp_path / "agent_change.py").write_text("print('x')\n")
    tool = _tool(
        file_path="agent_change.py",
        effective_permissions={"git": "write"},
    )
    exec_container = _RecordingExec()
    exec_host = _RecordingExec()
    tool._use_container_mode = lambda: True  # noqa: SLF001
    tool._resolve_resource_execution = lambda *a, **k: (  # noqa: SLF001
        {"mode": "host_fallback", "detail": "image build failed"},
        None,
    )
    tool._exec_container_raw = exec_container  # noqa: SLF001
    tool._exec_host_raw = exec_host  # noqa: SLF001
    _point_container_dispatch(tool)

    with pytest.raises(RuntimeError, match="containerized git execution unavailable"):
        tool._git_commit(tmp_path)

    assert exec_host.calls == []
    assert exec_container.calls == []


def test_write_commit_allows_merge_looking_message(tmp_path):
    """A merge-looking message is passed through verbatim (never re-parsed).

    A plain ``write`` grant is not branch-restricted, so the same message is
    accepted on an unprotected branch and on the protected branch ``main``.
    """
    (tmp_path / "agent_change.py").write_text("print('x')\n")
    tool = _tool(
        file_path="agent_change.py",
        message="Merge branch 'main' into feat/x",
        effective_permissions={"git": "write"},
    )
    calls = []
    exec_container = _RecordingExec()
    exec_host = _RecordingExec()
    tool._use_container_mode = lambda: True  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "feat/x")  # noqa: SLF001
    tool._exec_container_raw = exec_container  # noqa: SLF001
    tool._exec_host_raw = exec_host  # noqa: SLF001
    _point_container_dispatch(tool)

    result = tool._git_commit(tmp_path)

    assert "ok\n" in result
    assert OPERATOR_ERROR not in result
    assert [c[0] for c in calls] == ["rev-parse", "add", "commit"]
    assert calls[2] == ["commit", "-m", "Merge branch 'main' into feat/x", "--", "agent_change.py"]
    assert all("--no-verify" not in c for c in calls)
    assert exec_host.calls == []

    # Same intent but on the protected branch ``main`` for a plain write grant
    # -> NOT refused (write is not branch-restricted; the worktree gate is gone).
    tool2 = _tool(
        file_path="agent_change.py",
        message="Merge branch 'main' into main",
        effective_permissions={"git": "write"},
    )
    calls2 = []
    exec_container2 = _RecordingExec()
    exec_host2 = _RecordingExec()
    tool2._use_container_mode = lambda: True  # noqa: SLF001
    tool2._run_git = _branch_fake(calls2, "main")  # noqa: SLF001
    tool2._exec_container_raw = exec_container2  # noqa: SLF001
    tool2._exec_host_raw = exec_host2  # noqa: SLF001
    _point_container_dispatch(tool2)

    result2 = tool2._git_commit(tmp_path)

    assert "ok\n" in result2
    assert OPERATOR_ERROR not in result2
    assert calls2 == [
        ["rev-parse", "--abbrev-ref", "HEAD"],
        ["add", "--", "agent_change.py"],
        ["commit", "-m", "Merge branch 'main' into main", "--", "agent_change.py"],
    ]
    _assert_only_residual_status_probe(exec_container2, exec_host2)


def test_commit_requires_file_path():
    """Missing file_path -> explicit error before any git subprocess.

    The file_path guard runs before the detached-HEAD gate, so no branch probe
    is issued at all (``calls`` stays empty).
    """
    tool = _tool(effective_permissions={"git": "write"})
    calls = []
    exec_container = _RecordingExec()
    exec_host = _RecordingExec()
    tool._use_container_mode = lambda: True  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "feat/x")  # noqa: SLF001
    tool._exec_container_raw = exec_container  # noqa: SLF001
    tool._exec_host_raw = exec_host  # noqa: SLF001
    _point_container_dispatch(tool)

    result = tool._git_commit("/tmp/repo")

    assert result == "Error: file_path is required for commit operation (at least one path)"
    assert calls == []
    _assert_no_commit_subprocess(exec_container, exec_host)


def test_feature_branch_commit_stages_only_named_path(tmp_path):
    """Only the named file_path is staged; git add -A is never issued."""
    (tmp_path / "agent_change.py").write_text("print('x')\n")
    (tmp_path / "unrelated.txt").write_text("untracked\n")
    tool = _tool(
        file_path="agent_change.py",
        effective_permissions={"git": "write"},
    )
    calls = []
    exec_container = _RecordingExec()
    exec_host = _RecordingExec()
    tool._use_container_mode = lambda: True  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "feat/x")  # noqa: SLF001
    tool._exec_container_raw = exec_container  # noqa: SLF001
    tool._exec_host_raw = exec_host  # noqa: SLF001
    _point_container_dispatch(tool)

    result = tool._git_commit(tmp_path)

    assert "ok\n" in result
    assert OPERATOR_ERROR not in result
    assert calls == [
        ["rev-parse", "--abbrev-ref", "HEAD"],
        ["add", "--", "agent_change.py"],
        ["commit", "-m", "agent commit", "--", "agent_change.py"],
    ]
    assert all("-A" not in c for c in calls)
    _assert_only_residual_status_probe(exec_container, exec_host)


# --- Timeout fail-open defect (RED stage) -----------------------------------
#
# ``GitReadTool._run_git`` swallows ``subprocess.TimeoutExpired`` and
# ``TimeoutError`` into the literal string ``"Git command timed out"``. Both
# commit gates parse that string as a *branch name*: it is non-empty and not
# in ``_PROTECTED_BRANCHES``, so a branch probe that times out is read as an
# unprotected branch and the commit is PERMITTED (fail open). The tests below
# pin the fail-closed contract: a timed-out branch probe must never result in
# a permitted commit.


class _TimeoutOnBranchProbe:
    """Fake ``_run_git_raw`` that times out on the branch probe only.

    ``rev-parse --abbrev-ref HEAD`` (the branch resolution) raises the supplied
    timeout exception; every other git command reports the ``COMMIT_OK``
    sentinel. The argv of every call is recorded so a test can assert whether
    the ``git commit`` subprocess was ever reached.
    """

    def __init__(self, timeout_exc):
        self.timeout_exc = timeout_exc
        self.calls = []

    def __call__(self, repo_root, args, timeout=30):
        self.calls.append(list(args))
        if list(args)[:2] == ["rev-parse", "--abbrev-ref"]:
            raise self.timeout_exc
        return (0, "COMMIT_OK\n", "")

    @property
    def commit_ran(self):
        return any(args[:1] == ["commit"] for args in self.calls)


def _commit_permitted(tool, repo_root):
    """True iff ``_git_commit`` permitted the commit to run.

    A timeout that propagates (``subprocess.TimeoutExpired`` /
    ``TimeoutError``) is the fail-closed signal -- the error surfaces as a hard
    failure instead of being swallowed into a string -- so nothing is permitted.
    """
    try:
        result = tool._git_commit(repo_root)
    except (subprocess.TimeoutExpired, TimeoutError):
        return False
    return "COMMIT_OK" in result


def _timeout_expired():
    return subprocess.TimeoutExpired(cmd="git", timeout=30)


@pytest.mark.parametrize(
    "timeout_exc_factory",
    [_timeout_expired, lambda: TimeoutError("git timed out")],
    ids=["TimeoutExpired", "TimeoutError"],
)
def test_unprotected_branch_agent_commit_fails_closed_on_branch_timeout(
    timeout_exc_factory,
):
    """A timed-out branch probe aborts the commit (fail closed)."""
    tool = _tool(
        file_path="agent_change.py",
        effective_permissions={"git": "write"},
    )
    tool._use_container_mode = lambda: True  # noqa: SLF001
    tool._validated_rel_paths = lambda root, paths: [  # noqa: SLF001
        "agent_change.py"
    ]
    raw = _TimeoutOnBranchProbe(timeout_exc_factory())
    tool._run_git_raw = raw  # noqa: SLF001

    assert _commit_permitted(tool, "/tmp/repo") is False
    assert raw.commit_ran is False


@pytest.mark.parametrize(
    "timeout_exc_factory",
    [_timeout_expired, lambda: TimeoutError("git timed out")],
    ids=["TimeoutExpired", "TimeoutError"],
)
def test_wofb_feature_branch_gate_fails_closed_on_branch_timeout(
    timeout_exc_factory,
):
    """The write_on_feature_branch commit gate must fail CLOSED on a timeout.

    Same defect, second gate (``_git_commit``): the branch probe returns "Git
    command timed out", the gate reads it as an unprotected branch and lets the
    commit through -- so a wofb session can commit on a protected branch
    whenever the branch probe times out.
    """
    tool = _tool(
        file_path=["note.txt"],
        effective_permissions={"git": "write_on_feature_branch"},
    )
    tool._validated_rel_paths = lambda root, paths: ["note.txt"]  # noqa: SLF001
    raw = _TimeoutOnBranchProbe(timeout_exc_factory())
    tool._run_git_raw = raw  # noqa: SLF001

    assert _commit_permitted(tool, "/tmp/repo") is False
    assert raw.commit_ran is False



# --- Pathspec-scoped commit defect (C3) --------------------------------------
#
# ``_git_commit`` historically had TWO arms: a plain arm that emitted the
# path-scoped argv ``["commit", "-m", msg, "--", *paths]`` and an
# operator-managed-worktree arm that emitted the BARE argv
# ``["commit", "-m", msg]`` -- which commits the WHOLE index, sweeping any
# pre-staged unrelated file into the commit. The unification collapses both
# arms into the single path-scoped flow; these tests pin that contract.


def test_commit_with_pathspec_ignores_pre_staged_unrelated_file(tmp_path):
    """A pre-staged unrelated file must not be swept into a selective commit.

    ``pre_staged.py`` is left in the index; the commit names only
    ``agent_change.py``. The commit argv must therefore carry the pathspec
    (``-- agent_change.py``) so the unrelated staged file is excluded.
    """
    (tmp_path / "agent_change.py").write_text("print('x')\n")
    (tmp_path / "pre_staged.py").write_text("print('y')\n")
    tool = _tool(
        file_path="agent_change.py",
        effective_permissions={"git": "write"},
    )
    calls = []
    exec_container = _RecordingExec()
    exec_host = _RecordingExec()
    tool._use_container_mode = lambda: True  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "feat/x")  # noqa: SLF001
    tool._exec_container_raw = exec_container  # noqa: SLF001
    tool._exec_host_raw = exec_host  # noqa: SLF001
    _point_container_dispatch(tool)

    result = tool._git_commit(tmp_path)

    assert "ok\n" in result
    assert OPERATOR_ERROR not in result
    commit_args = [c for c in calls if c and c[0] == "commit"]
    assert commit_args == [
        ["commit", "-m", "agent commit", "--", "agent_change.py"]
    ]
    # The unrelated pre-staged file must never appear in any argv.
    assert all("pre_staged.py" not in c for c in calls)
    _assert_only_residual_status_probe(exec_container, exec_host)


def test_commit_worktree_arm_uses_pathspec(tmp_path):
    """The operator-managed-worktree path must emit the path-scoped argv.

    The historic worktree arm committed the whole index (bare
    ``git commit -m``); after unification every code path passes the validated
    paths through ``-- <paths>``.
    """
    (tmp_path / "agent_change.py").write_text("print('x')\n")
    tool = _tool(
        file_path="agent_change.py",
        effective_permissions={"git": "write"},
    )
    calls = []
    exec_container = _RecordingExec()
    exec_host = _RecordingExec()
    tool._use_container_mode = lambda: True  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "feat/x")  # noqa: SLF001
    tool._exec_container_raw = exec_container  # noqa: SLF001
    tool._exec_host_raw = exec_host  # noqa: SLF001
    _point_container_dispatch(tool)

    result = tool._git_commit(tmp_path)

    assert "ok\n" in result
    assert OPERATOR_ERROR not in result
    assert calls == [
        ["rev-parse", "--abbrev-ref", "HEAD"],
        ["add", "--", "agent_change.py"],
        ["commit", "-m", "agent commit", "--", "agent_change.py"],
    ]
    assert all("-A" not in c for c in calls)
    _assert_only_residual_status_probe(exec_container, exec_host)


@pytest.mark.parametrize(
    "empty_paths", [None, "", []], ids=["none", "empty_str", "empty_list"]
)
def test_commit_empty_paths_errors_no_subprocess(empty_paths):
    """Empty file_path -> explicit error with NO git subprocess at all.

    The empty-path guard runs before any ``git add``/``git commit``: no write
    subprocess may ever be issued for a commit that names no paths.
    """
    tool = _tool(
        file_path=empty_paths,
        effective_permissions={"git": "write"},
    )
    calls = []
    exec_container = _RecordingExec()
    exec_host = _RecordingExec()
    tool._use_container_mode = lambda: True  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "feat/x")  # noqa: SLF001
    tool._exec_container_raw = exec_container  # noqa: SLF001
    tool._exec_host_raw = exec_host  # noqa: SLF001
    _point_container_dispatch(tool)

    result = tool._git_commit("/tmp/repo")

    assert result == "Error: file_path is required for commit operation (at least one path)"
    assert calls == []
    _assert_no_commit_subprocess(exec_container, exec_host)



# --- Detached-HEAD fail-open defect (A4) -------------------------------------
#
# ``git rev-parse --abbrev-ref HEAD`` reports the literal string "HEAD" when
# HEAD is detached. "HEAD" is a *valid* branch ref and is NOT in
# ``_PROTECTED_BRANCHES``, so both commit gates would otherwise treat a
# detached HEAD as an unprotected branch and PERMIT the commit (fail-OPEN).
# A detached HEAD is not on a branch: both gates must refuse it with a
# distinguishable "not on a branch" message, and no add/commit may run.


def test_detached_head_commit_denied_operator_managed():
    """Operator-managed worktree + detached HEAD -> refused, no subprocess.

    ``_git_commit`` must not fall back to the operator-managed-worktree error
    (which would be misleading) and must not run any add/commit subprocess.
    """
    tool = _tool(
        file_path="agent_change.py",
        effective_permissions={"git": "write"},
    )
    calls = []
    exec_container = _RecordingExec()
    exec_host = _RecordingExec()
    tool._use_container_mode = lambda: True  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "HEAD")  # noqa: SLF001
    tool._exec_container_raw = exec_container  # noqa: SLF001
    tool._exec_host_raw = exec_host  # noqa: SLF001
    _point_container_dispatch(tool)

    result = tool._git_commit("/tmp/repo")

    assert "not on a branch" in result
    assert OPERATOR_ERROR not in result
    assert calls == [["rev-parse", "--abbrev-ref", "HEAD"]]
    _assert_no_commit_subprocess(exec_container, exec_host)


def test_detached_head_denied_by_wofb_commit_gate(tmp_path):
    """write_on_feature_branch grant + detached HEAD -> gate (2) refuses."""
    (tmp_path / "note.txt").write_text("x\n")
    tool = _tool(
        file_path=["note.txt"],
        effective_permissions={"git": "write_on_feature_branch"},
    )
    calls = []
    exec_container = _RecordingExec()
    exec_host = _RecordingExec()
    tool._run_git = _branch_fake(calls, "HEAD")  # noqa: SLF001
    tool._exec_container_raw = exec_container  # noqa: SLF001
    tool._exec_host_raw = exec_host  # noqa: SLF001
    _point_container_dispatch(tool)

    result = tool._git_commit(tmp_path)

    assert "not on a branch" in result
    assert calls == [["rev-parse", "--abbrev-ref", "HEAD"]]
    _assert_no_commit_subprocess(exec_container, exec_host)


def test_normal_branch_commit_still_allowed_regression(tmp_path):
    """Regression: a real unprotected branch is still permitted unchanged."""
    (tmp_path / "agent_change.py").write_text("print('x')\n")
    tool = _tool(
        file_path="agent_change.py",
        effective_permissions={"git": "write"},
    )
    calls = []
    exec_container = _RecordingExec()
    exec_host = _RecordingExec()
    tool._use_container_mode = lambda: True  # noqa: SLF001
    tool._run_git = _branch_fake(calls, "feat/x")  # noqa: SLF001
    tool._exec_container_raw = exec_container  # noqa: SLF001
    tool._exec_host_raw = exec_host  # noqa: SLF001
    _point_container_dispatch(tool)

    result = tool._git_commit(tmp_path)

    assert "ok\n" in result
    assert "not on a branch" not in result
    assert OPERATOR_ERROR not in result
    assert [c[0] for c in calls] == ["rev-parse", "add", "commit"]
    _assert_only_residual_status_probe(exec_container, exec_host)


# ---------------------------------------------------------------------------
# worktree_add / worktree_remove / stash_push / stash_pop write operations.
#
# Exercised directly (bypassing execute()) to pin down argv assembly, the
# fail-closed validation surface and the bare-vs-trailer output convention:
# argument-validation refusals keep the byte-exact bare form (NO execution-mode
# trailer), while every git result (success AND git-error) is wrapped by
# _with_mode().
# ---------------------------------------------------------------------------

_TRAILER = "execution_mode: unavailable\nfailure_reason: none"


class _RawRecorder:
    """Fake _run_git_raw that replays queued (exit, stdout, stderr) tuples."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls = []

    def __call__(self, repo_root, args, timeout=30):
        self.calls.append(list(args))
        if self.results:
            return self.results.pop(0)
        return (0, "", "")


def _write_tool(**overrides):
    """GitWriteTool with a write-capable effective session git permission."""
    overrides.setdefault("effective_permissions", {"git": "write"})
    return _tool(**overrides)


def _run_git_outputting(recorder, output):
    """Fake _run_git that records argv and returns a fixed output string."""

    def fake(repo_root, args, timeout=30):
        recorder.append(list(args))
        return output

    return fake


# --- worktree_add ---------------------------------------------------------


def test_worktree_add_requires_path(tmp_path):
    tool = _write_tool(operation="worktree_add")
    raw = _RawRecorder()
    add_calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(add_calls, "ok")  # noqa: SLF001

    result = tool._git_worktree_add(tmp_path)

    assert result == "Error: path is required for worktree_add operation"
    assert raw.calls == []
    assert add_calls == []


def test_worktree_add_defaults_base_to_head(tmp_path):
    tool = _write_tool(
        operation="worktree_add", path="wt", detached_inspection=True
    )
    # The post-add verification reads the NEW worktree's HEAD back: the
    # reported commit must be the resolved SHA, never the bare "HEAD".
    sha = "0123456789abcdef0123456789abcdef01234567"
    raw = _RawRecorder(
        (0, "", ""),
        (0, f"{sha}\n", ""),
        (0, "HEAD\n", ""),  # -C wt rev-parse --abbrev-ref HEAD (detached)
    )
    add_calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(add_calls, "ok")  # noqa: SLF001

    result = tool._git_worktree_add(tmp_path)

    assert raw.calls == [
        ["worktree", "list", "--porcelain"],
        ["-C", "wt", "rev-parse", "HEAD"],
        ["-C", "wt", "rev-parse", "--abbrev-ref", "HEAD"],
    ]
    assert add_calls == [
        ["rev-parse", "--abbrev-ref", "HEAD"],
        ["worktree", "add", "wt", "HEAD"],
    ]
    assert result == (
        f"Created worktree at 'wt': DETACHED at {sha} (base: HEAD)\n"
        f"head_ref: HEAD\n{_TRAILER}"
    )


def test_worktree_add_explicit_base(tmp_path):
    tool = _write_tool(
        operation="worktree_add", path="wt", base="feat/y",
        detached_inspection=True,
    )
    sha = "89abcdef0123456789abcdef0123456789abcdef"
    raw = _RawRecorder(
        (0, "", ""),
        (0, f"{sha}\n", ""),
        (0, "HEAD\n", ""),  # -C wt rev-parse --abbrev-ref HEAD (detached)
    )
    add_calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(add_calls, "ok")  # noqa: SLF001

    result = tool._git_worktree_add(tmp_path)

    assert add_calls == [["worktree", "add", "wt", "feat/y"]]
    assert raw.calls == [
        ["worktree", "list", "--porcelain"],
        ["-C", "wt", "rev-parse", "HEAD"],
        ["-C", "wt", "rev-parse", "--abbrev-ref", "HEAD"],
    ]
    assert result == (
        f"Created worktree at 'wt': DETACHED at {sha} (base: feat/y)\n"
        f"head_ref: HEAD\n{_TRAILER}"
    )


def test_worktree_add_already_registered_refused(tmp_path):
    target = str((tmp_path / "wt").resolve())
    tool = _write_tool(
        operation="worktree_add", path="wt", detached_inspection=True
    )
    raw = _RawRecorder((0, f"worktree {target}\n", ""))
    add_calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(add_calls, "ok")  # noqa: SLF001

    result = tool._git_worktree_add(tmp_path)

    assert result == (
        "Error: a worktree is already registered at 'wt'; remove it before adding"
    )
    assert raw.calls == [["worktree", "list", "--porcelain"]]
    assert add_calls == [["rev-parse", "--abbrev-ref", "HEAD"]]


def test_worktree_add_invalid_base_ref_refused(tmp_path):
    tool = _write_tool(
        operation="worktree_add", path="wt", base="bad ref",
        detached_inspection=True,
    )
    raw = _RawRecorder()
    add_calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(add_calls, "ok")  # noqa: SLF001

    result = tool._git_worktree_add(tmp_path)

    assert result == "Error: invalid base ref for worktree_add: 'bad ref'"
    assert raw.calls == []
    assert add_calls == []


def test_worktree_add_outside_workspace_refused(tmp_path):
    tool = _write_tool(operation="worktree_add", path="../escape")
    object.__setattr__(tool, "workspace_path", str(tmp_path))
    raw = _RawRecorder()
    add_calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(add_calls, "ok")  # noqa: SLF001

    result = tool._git_worktree_add(tmp_path)

    assert result.startswith("Error: ")
    assert "outside workspace" in result
    assert "execution_mode" not in result
    assert raw.calls == []
    assert add_calls == []


def test_worktree_add_git_error_wrapped(tmp_path):
    tool = _write_tool(
        operation="worktree_add", path="wt", detached_inspection=True
    )
    raw = _RawRecorder((0, "", ""))
    add_calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _run_git_outputting(  # noqa: SLF001
        add_calls, "Git command failed (exit code 128):\nfatal: boom\n"
    )

    result = tool._git_worktree_add(tmp_path)

    assert "Git command failed (exit code 128):" in result
    assert result.endswith(_TRAILER)


# --- worktree_remove ------------------------------------------------------


def test_worktree_remove_requires_path(tmp_path):
    tool = _write_tool(operation="worktree_remove")
    raw = _RawRecorder()
    rm_calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(rm_calls, "ok")  # noqa: SLF001

    result = tool._git_worktree_remove(tmp_path)

    assert result == "Error: path is required for worktree_remove operation"
    assert raw.calls == []
    assert rm_calls == []


def test_worktree_remove_primary_worktree_refused(tmp_path):
    repo = tmp_path.resolve()
    tool = _write_tool(operation="worktree_remove", path=".")
    raw = _RawRecorder()
    rm_calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(rm_calls, "ok")  # noqa: SLF001

    result = tool._git_worktree_remove(repo)

    assert result == (
        f"Error: refusing to remove the primary worktree ({repo}); "
        "worktree_remove only removes linked worktrees"
    )
    assert raw.calls == []
    assert rm_calls == []


def test_worktree_remove_locked_refused_without_force(tmp_path):
    repo = tmp_path.resolve()
    target = str((repo / "wt").resolve())
    tool = _write_tool(operation="worktree_remove", path="wt")
    raw = _RawRecorder((0, f"worktree {target}\nlocked\n", ""))
    rm_calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(rm_calls, "ok")  # noqa: SLF001

    result = tool._git_worktree_remove(repo)

    assert result == (
        "Error: refusing to remove worktree 'wt': it is locked; retry with force=true"
    )
    assert raw.calls == [["worktree", "list", "--porcelain"]]
    assert rm_calls == []


def test_worktree_remove_dirty_refused_without_force(tmp_path):
    repo = tmp_path.resolve()
    target = str((repo / "wt").resolve())
    tool = _write_tool(operation="worktree_remove", path="wt")
    raw = _RawRecorder((0, f"worktree {target}\n", ""), (0, " M a.py\n", ""))
    rm_calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(rm_calls, "ok")  # noqa: SLF001

    result = tool._git_worktree_remove(repo)

    assert result == (
        "Error: refusing to remove worktree 'wt': it is has local changes; "
        "retry with force=true"
    )
    assert raw.calls == [
        ["worktree", "list", "--porcelain"],
        ["-C", "wt", "status", "--porcelain"],
    ]
    assert rm_calls == []


def test_worktree_remove_registered_clean_removes(tmp_path):
    repo = tmp_path.resolve()
    target = str((repo / "wt").resolve())
    tool = _write_tool(operation="worktree_remove", path="wt")
    raw = _RawRecorder((0, f"worktree {target}\n", ""), (0, "", ""))
    rm_calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(rm_calls, "ok")  # noqa: SLF001

    result = tool._git_worktree_remove(repo)

    assert result == f"Removed worktree 'wt'\n{_TRAILER}"
    assert rm_calls == [["worktree", "remove", "wt"]]


def test_worktree_remove_force_flag_appended(tmp_path):
    repo = tmp_path.resolve()
    target = str((repo / "wt").resolve())
    tool = _write_tool(operation="worktree_remove", path="wt", force=True)
    raw = _RawRecorder((0, f"worktree {target}\nlocked\n", ""))
    rm_calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(rm_calls, "ok")  # noqa: SLF001

    result = tool._git_worktree_remove(repo)

    assert result == f"Removed worktree 'wt'\n{_TRAILER}"
    assert rm_calls == [["worktree", "remove", "--force", "wt"]]
    # force skips the dirty-status probe: only the registration probe ran.
    assert raw.calls == [["worktree", "list", "--porcelain"]]


def test_worktree_remove_unregistered_removes(tmp_path):
    repo = tmp_path.resolve()
    tool = _write_tool(operation="worktree_remove", path="wt")
    raw = _RawRecorder((0, "", ""))
    rm_calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(rm_calls, "ok")  # noqa: SLF001

    result = tool._git_worktree_remove(repo)

    assert result == f"Removed worktree 'wt'\n{_TRAILER}"
    assert rm_calls == [["worktree", "remove", "wt"]]
    assert raw.calls == [["worktree", "list", "--porcelain"]]


def test_worktree_remove_git_error_wrapped(tmp_path):
    repo = tmp_path.resolve()
    target = str((repo / "wt").resolve())
    tool = _write_tool(operation="worktree_remove", path="wt")
    raw = _RawRecorder((0, f"worktree {target}\n", ""), (0, "", ""))
    rm_calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _run_git_outputting(  # noqa: SLF001
        rm_calls, "Git command failed (exit code 1):\nnope\n"
    )

    result = tool._git_worktree_remove(repo)

    assert "Git command failed (exit code 1):" in result
    assert result.endswith(_TRAILER)


def test_worktree_remove_outside_workspace_refused(tmp_path):
    tool = _write_tool(operation="worktree_remove", path="../escape")
    object.__setattr__(tool, "workspace_path", str(tmp_path))
    raw = _RawRecorder()
    rm_calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(rm_calls, "ok")  # noqa: SLF001

    result = tool._git_worktree_remove(tmp_path)

    assert result.startswith("Error: ")
    assert "outside workspace" in result
    assert "execution_mode" not in result
    assert raw.calls == []
    assert rm_calls == []


# --- stash_push -----------------------------------------------------------


def test_stash_push_requires_message(tmp_path):
    tool = _write_tool(operation="stash_push", message=None)
    raw = _RawRecorder()
    tool._run_git_raw = raw  # noqa: SLF001

    result = tool._git_stash_push(tmp_path)

    assert result == "Error: message is required for stash_push operation"
    assert raw.calls == []


def test_stash_push_blank_message_refused(tmp_path):
    tool = _write_tool(operation="stash_push", message="   ")
    raw = _RawRecorder()
    tool._run_git_raw = raw  # noqa: SLF001

    result = tool._git_stash_push(tmp_path)

    assert result == "Error: message is required for stash_push operation"
    assert raw.calls == []


def test_stash_push_basic_argv_never_all_or_untracked(tmp_path):
    tool = _write_tool(operation="stash_push", message="wip")
    raw = _RawRecorder((0, "Saved working directory\n", ""))
    tool._run_git_raw = raw  # noqa: SLF001

    result = tool._git_stash_push(tmp_path)

    assert raw.calls == [["stash", "push", "-m", "wip"]]
    argv = raw.calls[0]
    assert "-a" not in argv and "-u" not in argv and "--all" not in argv
    assert result.startswith("Saved working directory")
    assert result.endswith(_TRAILER)


def test_stash_push_with_paths(tmp_path):
    repo = tmp_path.resolve()
    tool = _write_tool(
        operation="stash_push", message="wip", paths=["a.py", "b.py"]
    )
    raw = _RawRecorder((0, "", ""))
    tool._run_git_raw = raw  # noqa: SLF001

    tool._git_stash_push(repo)

    assert raw.calls == [["stash", "push", "-m", "wip", "--", "a.py", "b.py"]]


def test_stash_push_rejects_pathspec_wildcard(tmp_path):
    tool = _write_tool(operation="stash_push", message="wip", paths=["*.py"])
    raw = _RawRecorder()
    tool._run_git_raw = raw  # noqa: SLF001

    result = tool._git_stash_push(tmp_path)

    assert result.startswith("Error: ")
    assert "pathspec wildcards" in result
    assert "execution_mode" not in result
    assert raw.calls == []


def test_stash_push_no_local_changes(tmp_path):
    tool = _write_tool(operation="stash_push", message="wip")
    raw = _RawRecorder((0, "No local changes to save\n", ""))
    tool._run_git_raw = raw  # noqa: SLF001

    result = tool._git_stash_push(tmp_path)

    assert result == f"No local changes to save.\n{_TRAILER}"


def test_stash_push_git_error_uses_stderr(tmp_path):
    tool = _write_tool(operation="stash_push", message="wip")
    raw = _RawRecorder((1, "ignored stdout\n", "fatal: boom\n"))
    tool._run_git_raw = raw  # noqa: SLF001

    result = tool._git_stash_push(tmp_path)

    assert result.startswith("Git command failed (exit code 1):\nfatal: boom")
    assert "ignored stdout" not in result
    assert result.endswith(_TRAILER)


# --- stash_pop ------------------------------------------------------------


def test_stash_pop_default_index(tmp_path):
    tool = _write_tool(operation="stash_pop")
    raw = _RawRecorder((0, "Dropped refs/stash@{0}\n", ""))
    tool._run_git_raw = raw  # noqa: SLF001

    result = tool._git_stash_pop(tmp_path)

    assert raw.calls == [["stash", "pop", "stash@{0}"]]
    assert result.startswith("Dropped refs/stash@{0}")
    assert result.endswith(_TRAILER)


def test_stash_pop_custom_index(tmp_path):
    tool = _write_tool(operation="stash_pop", index=3)
    raw = _RawRecorder((0, "ok\n", ""))
    tool._run_git_raw = raw  # noqa: SLF001

    tool._git_stash_pop(tmp_path)

    assert raw.calls == [["stash", "pop", "stash@{3}"]]


def test_stash_pop_negative_index_rejected(tmp_path):
    tool = _write_tool(operation="stash_pop", index=-1)
    raw = _RawRecorder()
    tool._run_git_raw = raw  # noqa: SLF001

    result = tool._git_stash_pop(tmp_path)

    assert result == "Error: index must be a non-negative integer for stash_pop"
    assert raw.calls == []


def test_stash_pop_bool_index_rejected(tmp_path):
    tool = _write_tool(operation="stash_pop")
    object.__setattr__(tool, "index", True)
    raw = _RawRecorder()
    tool._run_git_raw = raw  # noqa: SLF001

    result = tool._git_stash_pop(tmp_path)

    assert result == "Error: index must be a non-negative integer for stash_pop"
    assert raw.calls == []


def test_stash_pop_non_int_index_rejected(tmp_path):
    tool = _write_tool(operation="stash_pop")
    object.__setattr__(tool, "index", "1")
    raw = _RawRecorder()
    tool._run_git_raw = raw  # noqa: SLF001

    result = tool._git_stash_pop(tmp_path)

    assert result == "Error: index must be a non-negative integer for stash_pop"
    assert raw.calls == []


def test_stash_pop_git_error_concatenates_stdout_stderr(tmp_path):
    tool = _write_tool(operation="stash_pop")
    raw = _RawRecorder((2, "partial\n", "conflict\n"))
    tool._run_git_raw = raw  # noqa: SLF001

    result = tool._git_stash_pop(tmp_path)

    assert result.startswith("Git command failed (exit code 2):\npartial\nconflict")
    assert result.endswith(_TRAILER)


# --- fail-closed git permission gate (defense-in-depth) -------------------


def test_worktree_add_denied_without_write_permission(tmp_path):
    tool = _tool(operation="worktree_add", path="wt")
    raw = _RawRecorder()
    add_calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(add_calls, "ok")  # noqa: SLF001

    result = tool._git_worktree_add(tmp_path)

    assert result == FLAG_ERROR
    assert raw.calls == []
    assert add_calls == []


def test_worktree_remove_denied_without_write_permission(tmp_path):
    tool = _tool(operation="worktree_remove", path="wt")
    raw = _RawRecorder()
    rm_calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _branch_fake(rm_calls, "ok")  # noqa: SLF001

    result = tool._git_worktree_remove(tmp_path)

    assert result == FLAG_ERROR
    assert raw.calls == []
    assert rm_calls == []


def test_stash_push_denied_without_write_permission(tmp_path):
    tool = _tool(operation="stash_push", message="wip")
    raw = _RawRecorder()
    tool._run_git_raw = raw  # noqa: SLF001

    result = tool._git_stash_push(tmp_path)

    assert result == FLAG_ERROR
    assert raw.calls == []


def test_stash_pop_denied_without_write_permission(tmp_path):
    tool = _tool(operation="stash_pop")
    raw = _RawRecorder()
    tool._run_git_raw = raw  # noqa: SLF001

    result = tool._git_stash_pop(tmp_path)

    assert result == FLAG_ERROR
    assert raw.calls == []




# =========================================================================
# §E6 operation-Literal guard + §E3 hook-output capture / host-mode parity
# =========================================================================

import typing  # noqa: E402

from tools.git_info_tool import GitReadTool  # noqa: E402

_C_LIST = {"push", "fetch", "reset", "clean", "config", "cherry-pick", "rebase"}

#: C-list ops that ARE deliberately exposed on the WRITE surface. ``push`` is
#: exposed under credential design Decision 1, in a narrowed form only
#: (``git push origin <branch>``: the remote is fixed, refspecs and force are
#: refused, a protected branch is never pushed, and the credential travels
#: through the environment only). It is excluded from the write-side check
#: below exactly like the pre-existing READ-ONLY ``config`` inspection op is
#: excluded from the read-side check.
_WRITE_EXPOSED_C_LIST = {"push"}


def test_operation_literals_exclude_c_list():
    """§E6: the C-list ops must never appear in the WRITE Literal -- except
    ``push``, deliberately exposed in the narrowed form described above (see
    ``_WRITE_EXPOSED_C_LIST``). They must also stay out of the READ Literal
    EXCEPT ``config``, which is a pre-existing READ-ONLY inspection op
    (``git config --list`` / ``git config --get <key>``). §C prohibits config
    *mutation*, not inspection, so ``config`` is excluded from the read-side
    check.
    """
    read_ops = set(typing.get_args(GitReadTool.model_fields["operation"].annotation))
    write_ops = set(typing.get_args(GitWriteTool.model_fields["operation"].annotation))
    assert (_C_LIST - _WRITE_EXPOSED_C_LIST).isdisjoint(write_ops)
    # ``push`` is a WRITE-level operation, so it must never appear on the READ
    # surface either.
    assert (_C_LIST - {"config"}).isdisjoint(read_ops)
    assert "push" in write_ops


# --- §E3-A: _run_git records hook output on a successful commit ----------


def test_run_git_commit_surfaces_stderr(tmp_path):
    tool = _write_tool()
    tool._run_git_raw = _RawRecorder((0, "OUT\n", "[pre-commit] banner"))
    result = tool._run_git(tmp_path, ["commit", "-m", "x", "--", "f"])
    assert "OUT" in result
    assert "[pre-commit] banner" in result


def test_run_git_non_commit_discards_stderr(tmp_path):
    tool = _write_tool()
    tool._run_git_raw = _RawRecorder((0, "OUT\n", "noise"))
    result = tool._run_git(tmp_path, ["status"])
    assert result == "OUT\n"


def test_run_git_commit_failure_unchanged(tmp_path):
    tool = _write_tool()
    tool._run_git_raw = _RawRecorder((1, "", "boom"))
    result = tool._run_git(tmp_path, ["commit", "-m", "x", "--", "f"])
    assert result == "Git command failed (exit code 1):\nboom"


# --- §E3-B: host-mode parity fails closed when hooks are configured ------


class _FakeExecResult:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class _FakeSandboxExecution:
    def __init__(self, *args, **kwargs):
        self.calls = []

    def run(self, argv, **kwargs):
        self.calls.append(list(argv))
        return _FakeExecResult(returncode=0, stdout="HOSTOUT", stderr="")


def test_exec_host_raw_refuses_commit_when_hooks_configured(tmp_path):
    hooks = tmp_path / ".githooks"
    hooks.mkdir()
    (hooks / "pre-commit").write_text("#!/bin/sh\nexit 0\n")
    tool = _write_tool()
    tool._resolved_workspace_path = str(tmp_path)
    result = tool._exec_host_raw(tmp_path, ["commit", "-m", "m", "--", "f"])
    assert result[0] != 0
    assert "hooks" in result[2]
    assert "host" in result[2]


def test_exec_host_raw_commit_without_hooks_not_short_circuited(tmp_path, monkeypatch):
    tool = _write_tool()
    tool.session_permissions = {"git": "write"}
    tool.effective_permissions = {"git": "write"}
    tool._resolved_workspace_path = str(tmp_path)
    monkeypatch.setattr("tools.git_info_tool.SandboxedExecution", _FakeSandboxExecution)
    result = tool._exec_host_raw(tmp_path, ["commit", "-m", "m", "--", "f"])
    assert result[0] == 0
    assert result[1] == "HOSTOUT"



def test_run_git_surfaces_commit_stderr(monkeypatch):
    """§E3-A: commit stderr (hook output) must reach the returned text; other
    ops and the failure branch must be unchanged."""
    tool = _write_tool()
    tool._resolved_workspace_path = "/workspace"

    # (a) successful commit with hook output on stderr -> append it
    monkeypatch.setattr(
        tool,
        "_run_git_raw",
        lambda *a, **k: (
            0,
            "[main abc1234] msg\n 1 file changed\n",
            "[pre-commit] 1/4 import gate\n",
        ),
    )
    out = tool._run_git(Path("/workspace"), ["commit", "-m", "msg", "--", "f.txt"])
    assert "[pre-commit] 1/4 import gate" in out  # banner surfaced
    assert "[main abc1234] msg" in out  # stdout preserved
    assert out.index("[main abc1234] msg") < out.index("[pre-commit] 1/4")  # stdout first

    # (b) successful non-commit op with stderr -> stderr must NOT be appended
    monkeypatch.setattr(tool, "_run_git_raw", lambda *a, **k: (0, "clean\n", "some-noise\n"))
    out2 = tool._run_git(Path("/workspace"), ["status", "--porcelain"])
    assert out2 == "clean\n" and "some-noise" not in out2

    # (c) failure branch unchanged (stderr surfaced via the failure message)
    monkeypatch.setattr(tool, "_run_git_raw", lambda *a, **k: (1, "", "boom"))
    out3 = tool._run_git(Path("/workspace"), ["commit", "-m", "msg"])
    assert out3.startswith("Git command failed (exit code 1)")
    assert "boom" in out3



# ---------------------------------------------------------------------------
# worktree_add driven through the REAL git binary.
#
# ``_git_worktree_add`` used to accept ``branch`` and silently IGNORE it (only
# ``base`` reached git), so asking for a branch could hand back a DETACHED
# worktree at the workspace HEAD -- a different commit than requested. These
# tests run the tool's own execution path (no monkeypatched git) over a
# throwaway repository and assert the EXACT commits and paths involved.
# ---------------------------------------------------------------------------

_WT_GRANT = {"git": "write", "filesystem": "write"}
_WT_WORKSPACE_ID = "wstest-worktree"

_SKIP_NO_GIT = pytest.mark.skipif(
    shutil.which("git") is None,
    reason="git binary not available in CI sandbox",
)


def _real_git(repo, *args):
    """Run the REAL git binary directly (test harness, never the tool)."""
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout


@pytest.fixture
def host_git_backend(tmp_path):
    """Throwaway vault that PERMITS host-resource git execution."""
    vault = tmp_path / "vault"
    ws_dir = vault / "workspaces" / _WT_WORKSPACE_ID
    ws_dir.mkdir(parents=True)
    (ws_dir / "config.json").write_text(
        json.dumps({"allow_host_resources": True}), encoding="utf-8"
    )
    prior = os.environ.get("THOUGHTMACHINE_VAULT_ROOT")
    os.environ["THOUGHTMACHINE_VAULT_ROOT"] = str(vault)
    try:
        yield _WT_WORKSPACE_ID
    finally:
        if prior is None:
            os.environ.pop("THOUGHTMACHINE_VAULT_ROOT", None)
        else:
            os.environ["THOUGHTMACHINE_VAULT_ROOT"] = prior


@pytest.fixture
def worktree_repo(tmp_path):
    """Real repo whose branch ``feat/target`` tip differs from HEAD's commit."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _real_git(repo, "init", "-q", "-b", "feat/base")
    _real_git(repo, "config", "user.email", "test@example.com")
    _real_git(repo, "config", "user.name", "Test")
    (repo / "note.txt").write_text("x\n", encoding="utf-8")
    _real_git(repo, "add", "note.txt")
    _real_git(repo, "commit", "-q", "-m", "init")
    _real_git(repo, "checkout", "-q", "-b", "feat/target")
    (repo / "second.txt").write_text("y\n", encoding="utf-8")
    _real_git(repo, "add", "second.txt")
    _real_git(repo, "commit", "-q", "-m", "second")
    _real_git(repo, "checkout", "-q", "feat/base")
    return repo


def _real_git_tool(workspace_id, repo, **overrides):
    """GitWriteTool bound to a throwaway vault workspace + a REAL repository."""
    params = {
        "workspace_id": workspace_id,
        "session_id": "sess-worktree-add",
        "workspace_path": str(repo),
        "session_permissions": _WT_GRANT,
        "effective_permissions": _WT_GRANT,
    }
    params.update(overrides)
    return GitWriteTool(**params)


@_SKIP_NO_GIT
def test_worktree_add_existing_branch_lands_on_that_branch(
    host_git_backend, worktree_repo
):
    """(a) branch='feat/target' -> the worktree is AT feat/target's tip.

    The requested tip is deliberately a DIFFERENT commit from the workspace
    HEAD, so a HEAD-based (detached) worktree can never satisfy this test.
    """
    branch = "feat/target"
    tip = _real_git(worktree_repo, "rev-parse", branch).strip()
    head = _real_git(worktree_repo, "rev-parse", "HEAD").strip()
    assert tip != head, "fixture: the requested commit must differ from HEAD"
    tool = _real_git_tool(
        host_git_backend,
        worktree_repo,
        operation="worktree_add",
        path="wt",
        branch=branch,
    )

    result = tool.execute()

    target = worktree_repo / "wt"
    assert target.is_dir()
    assert _real_git(target, "rev-parse", "HEAD").strip() == tip
    assert _real_git(target, "rev-parse", "--abbrev-ref", "HEAD").strip() == branch
    assert tip in result
    assert head not in result


@_SKIP_NO_GIT
def test_worktree_add_missing_branch_refused_creates_nothing(
    host_git_backend, worktree_repo
):
    """(b) a branch that does not exist refuses and creates NOTHING."""
    tool = _real_git_tool(
        host_git_backend,
        worktree_repo,
        operation="worktree_add",
        path="wt-missing",
        branch="does/not/exist",
    )

    result = tool.execute()

    assert result.startswith("Error:")
    assert "does/not/exist" in result
    target = worktree_repo / "wt-missing"
    assert not target.exists()
    listing = _real_git(worktree_repo, "worktree", "list", "--porcelain")
    assert "wt-missing" not in listing
    assert listing.count("worktree ") == 1  # only the primary is registered


@_SKIP_NO_GIT
def test_worktree_add_no_branch_is_detached_at_reported_sha(
    host_git_backend, worktree_repo
):
    """(d) no branch -> DETACHED worktree, and the message names that sha."""
    head = _real_git(worktree_repo, "rev-parse", "HEAD").strip()
    tool = _real_git_tool(
        host_git_backend,
        worktree_repo,
        operation="worktree_add",
        path="wt-head",
        detached_inspection=True,
    )

    result = tool.execute()

    target = worktree_repo / "wt-head"
    assert target.is_dir()
    assert _real_git(target, "rev-parse", "--abbrev-ref", "HEAD").strip() == "HEAD"
    assert _real_git(target, "rev-parse", "HEAD").strip() == head
    assert head in result
    assert "DETACHED at" in result


@_SKIP_NO_GIT
def test_worktree_add_branch_checked_out_elsewhere_refused(
    host_git_backend, worktree_repo
):
    """(c) a branch held by another worktree refuses, naming that path."""
    branch = "feat/base"  # checked out in the PRIMARY worktree (the repo root)
    holder = str(worktree_repo.resolve())
    tool = _real_git_tool(
        host_git_backend,
        worktree_repo,
        operation="worktree_add",
        path="wt-dup",
        branch=branch,
    )

    result = tool.execute()

    assert result.startswith("Error:")
    assert branch in result
    assert holder in result
    assert not (worktree_repo / "wt-dup").exists()



# ---------------------------------------------------------------------------
# worktree_add: the same four behaviours pinned WITHOUT a git binary.
#
# The twins below drive ``_git_worktree_add`` with scripted git output, so the
# branch-handling contract is provable in a sandbox that has no git binary (the
# real-binary tests above skip there).  Every assertion is an exact string or
# an exact argv list.
# ---------------------------------------------------------------------------

_BRANCH_SHA = "1111111111111111111111111111111111111111"
_HEAD_SHA = "2222222222222222222222222222222222222222"


def test_worktree_add_branch_argv_is_the_branch_not_head(tmp_path):
    """(a) an EXISTING branch is what reaches `git worktree add`."""
    branch = "feat/target"
    tool = _write_tool(operation="worktree_add", path="wt", branch=branch)
    raw = _RawRecorder(
        (0, f"{_BRANCH_SHA}\n", ""),  # refs/heads/feat/target^{commit}
        (0, "", ""),                  # worktree list --porcelain: no entries
        (0, f"{_BRANCH_SHA}\n", ""),  # -C wt rev-parse HEAD (post-add check)
        (0, "feat/target\n", ""),     # -C wt rev-parse --abbrev-ref HEAD
    )
    add_calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _run_git_outputting(add_calls, "")  # noqa: SLF001

    result = tool._git_worktree_add(tmp_path)

    assert raw.calls == [
        ["rev-parse", "--verify", "refs/heads/feat/target^{commit}"],
        ["worktree", "list", "--porcelain"],
        ["-C", "wt", "rev-parse", "HEAD"],
        ["-C", "wt", "rev-parse", "--abbrev-ref", "HEAD"],
    ]
    assert add_calls == [["worktree", "add", "wt", branch]]
    assert ["worktree", "add", "wt", "HEAD"] not in add_calls
    assert result == (
        f"Created worktree at 'wt': branch 'feat/target' checked out at "
        f"{_BRANCH_SHA}\nhead_ref: feat/target\n{_TRAILER}"
    )


def test_worktree_add_missing_branch_fake_refused_without_any_add(tmp_path):
    """(b) a branch that does not resolve refuses and issues NO add argv."""
    tool = _write_tool(
        operation="worktree_add", path="wt-missing", branch="does/not/exist"
    )
    raw = _RawRecorder((1, "", "fatal: Needed a single revision\n"))
    add_calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _run_git_outputting(add_calls, "")  # noqa: SLF001

    result = tool._git_worktree_add(tmp_path)

    assert raw.calls == [
        ["rev-parse", "--verify", "refs/heads/does/not/exist^{commit}"],
    ]
    assert add_calls == []
    assert result.startswith("Error:")
    assert "'does/not/exist'" in result
    assert "does not exist" in result
    assert "no worktree was created and no fallback base (HEAD) was used" in result
    assert result.endswith(_TRAILER)
    assert not (tmp_path / "wt-missing").exists()


def test_worktree_add_branch_held_elsewhere_fake_refused(tmp_path):
    """(c) a branch already checked out elsewhere names the holding path."""
    branch = "feat/target"
    primary = str(tmp_path.resolve())
    holder = str((tmp_path / "holder").resolve())
    porcelain = (
        f"worktree {primary}\n"
        f"HEAD {_HEAD_SHA}\n"
        "branch refs/heads/feat/base\n"
        "\n"
        f"worktree {holder}\n"
        f"HEAD {_BRANCH_SHA}\n"
        f"branch refs/heads/{branch}\n"
        "\n"
    )
    tool = _write_tool(operation="worktree_add", path="wt", branch=branch)
    raw = _RawRecorder(
        (0, f"{_BRANCH_SHA}\n", ""),  # refs/heads/feat/target resolves
        (0, porcelain, ""),           # worktree list --porcelain
    )
    add_calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _run_git_outputting(add_calls, "")  # noqa: SLF001

    result = tool._git_worktree_add(tmp_path)

    assert raw.calls == [
        ["rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}"],
        ["worktree", "list", "--porcelain"],
    ]
    assert add_calls == []
    assert result.startswith("Error:")
    assert f"branch {branch!r} is already checked out" in result
    assert f"worktree at '{holder}'" in result
    assert result.endswith(_TRAILER)


def test_worktree_add_no_branch_fake_message_names_detached_sha(tmp_path):
    """(d) no branch -> HEAD-based argv, and the message names the exact sha."""
    tool = _write_tool(
        operation="worktree_add", path="wt", detached_inspection=True
    )
    raw = _RawRecorder(
        (0, "", ""),                 # worktree list --porcelain: no entries
        (0, f"{_HEAD_SHA}\n", ""),   # -C wt rev-parse HEAD (post-add check)
        (0, "HEAD\n", ""),           # -C wt rev-parse --abbrev-ref HEAD
    )
    add_calls = []
    tool._run_git_raw = raw  # noqa: SLF001
    tool._run_git = _run_git_outputting(add_calls, "")  # noqa: SLF001

    result = tool._git_worktree_add(tmp_path)

    assert raw.calls == [
        ["worktree", "list", "--porcelain"],
        ["-C", "wt", "rev-parse", "HEAD"],
        ["-C", "wt", "rev-parse", "--abbrev-ref", "HEAD"],
    ]
    assert add_calls == [
        ["rev-parse", "--abbrev-ref", "HEAD"],
        ["worktree", "add", "wt", "HEAD"],
    ]
    assert add_calls[-1][-1] == "HEAD"
    assert result == (
        f"Created worktree at 'wt': DETACHED at {_HEAD_SHA} (base: HEAD)\n"
        f"head_ref: HEAD\n{_TRAILER}"
    )


# ---------------------------------------------------------------------------
# _validated_rel_paths: container normalization
#
# A one-element ``file_path`` array is legal input, but some transports hand
# the array over as its ``repr``/JSON text, which used to be refused as git
# pathspec magic (brackets).  The container is now normalized first: ``None``
# names nothing, a bare string is a single path, a list/tuple is taken element
# by element, and a string element that spells a serialized array is expanded
# into the paths it contains.  Every decoded path still passes the individual
# checks, so wildcards and pathspec magic stay refused.
# ---------------------------------------------------------------------------


def _rel_path_tool(**overrides):
    """A tool whose workspace-containment check is inert.

    ``_validated_rel_paths`` resolves each path through ``_validate_path``,
    which is anchored on the *registered* workspace; these tests exercise the
    container normalization against a bare ``tmp_path``, so containment is
    stubbed out here (it is covered by the path-security tests).
    """
    tool = _tool(**overrides)
    tool._validate_path = lambda path: path  # noqa: SLF001
    return tool


def _repo_with(tmp_path, *names):
    """Create each named file under ``tmp_path``; return the resolved root."""
    for name in names:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x\n", encoding="utf-8")
    return tmp_path.resolve()


def test_validated_rel_paths_accepts_single_string(tmp_path):
    root = _repo_with(tmp_path, "a.py")
    tool = _rel_path_tool(file_path="a.py")

    assert tool._validated_rel_paths(root, "a.py") == ["a.py"]  # noqa: SLF001


def test_validated_rel_paths_accepts_single_element_list(tmp_path):
    """The regression: a one-element array means the one file it names."""
    root = _repo_with(tmp_path, "a.py")
    tool = _rel_path_tool(file_path=["a.py"])

    assert tool._validated_rel_paths(root, ["a.py"]) == ["a.py"]  # noqa: SLF001


def test_validated_rel_paths_accepts_multi_element_list(tmp_path):
    root = _repo_with(tmp_path, "a.py", "b.py", "pkg/c.py")
    tool = _rel_path_tool(file_path=["a.py", "b.py", "pkg/c.py"])

    assert tool._validated_rel_paths(  # noqa: SLF001
        root, ["a.py", "b.py", "pkg/c.py"]
    ) == ["a.py", "b.py", "pkg/c.py"]


@pytest.mark.parametrize("spelled", ["['a.py']", '["a.py"]'])
def test_validated_rel_paths_decodes_serialized_single_element_array(
    tmp_path, spelled
):
    """An array that arrives as its repr/JSON text still names its file."""
    root = _repo_with(tmp_path, "a.py")
    tool = _rel_path_tool(file_path=spelled)

    assert tool._validated_rel_paths(root, spelled) == ["a.py"]  # noqa: SLF001


def test_validated_rel_paths_rejects_empty_list(tmp_path):
    root = _repo_with(tmp_path, "a.py")
    tool = _rel_path_tool(file_path=[])

    with pytest.raises(ValueError) as excinfo:
        tool._validated_rel_paths(root, [])  # noqa: SLF001

    assert "at least one named path" in str(excinfo.value)


def test_validated_rel_paths_rejects_none(tmp_path):
    root = _repo_with(tmp_path, "a.py")
    tool = _rel_path_tool(file_path=None)

    with pytest.raises(ValueError) as excinfo:
        tool._validated_rel_paths(root, None)  # noqa: SLF001

    assert "at least one named path" in str(excinfo.value)


def test_validated_rel_paths_rejects_non_string_element(tmp_path):
    root = _repo_with(tmp_path, "a.py")
    tool = _rel_path_tool(file_path="a.py")

    with pytest.raises(ValueError) as excinfo:
        tool._validated_rel_paths(root, [1, 2])  # noqa: SLF001

    assert "Invalid file path type: int" in str(excinfo.value)


def test_validated_rel_paths_still_rejects_wildcard(tmp_path):
    root = _repo_with(tmp_path, "a.py")
    tool = _rel_path_tool(file_path=["*.py"])

    with pytest.raises(ValueError) as excinfo:
        tool._validated_rel_paths(root, ["*.py"])  # noqa: SLF001

    assert "pathspec wildcards" in str(excinfo.value)


def test_validated_rel_paths_still_rejects_bracket_magic(tmp_path):
    """A bracketed non-literal is not an array, so it stays pathspec magic."""
    root = _repo_with(tmp_path, "a.py")
    tool = _rel_path_tool(file_path="[E2E]")

    with pytest.raises(ValueError) as excinfo:
        tool._validated_rel_paths(root, "[E2E]")  # noqa: SLF001

    assert "pathspec wildcards" in str(excinfo.value)

