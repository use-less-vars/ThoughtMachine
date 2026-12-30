"""Unit tests for the git operations added in the GitInfoTool/GitWriteTool split.

Covers the operations added to GitInfoTool: ``diff_cached``, ``branch_list``,
``branch_create``, ``checkout``, ``stage``, ``unstage``, plus selective commit.
Read operations (diff_cached,
branch_list, ...) live in ``GitInfoTool``; write operations (branch_create,
checkout, stage, unstage, commit) live in ``GitWriteTool`` (which subclasses
GitInfoTool) and require the session ``git`` permission to be at least
``'write'`` (``agent_config['session_permissions']['git']``). Mock-based (fake
SandboxedExecution / fake resource manager, mirroring
``tests/security/test_git_execution_mode.py``): no real git binary and no
docker daemon are required.

Security properties asserted per operation:
- argv is assembled from fixed lists; agent input is validated BEFORE it can
  reach git (branch names via ``_validate_branch_name``, paths via
  ``_validated_rel_paths``).
- the agent-visible param surface exposes no raw git flags (``--no-verify``,
  ``-c``/``--config``, ``core.hooksPath``).
- commit messages travel as a single argv element, never re-parsed.
- every operation reports two trailing lines ``execution_mode: <mode>`` and
  ``failure_reason: <reason-or-none>`` (legacy operations included);
  argument-validation errors keep their byte-exact form (no trailer).
"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.git_info_tool import GitInfoTool, GitUnavailableError
from tools.git_write_tool import GitWriteTool

FLAG_ERROR = 'Error: git:write denied: session git_write permission is not "write"'

# Workspace the host-path helpers bind so the workspace ceiling admits host
# git; its ``allow_host_resources`` config is provisioned by the autouse
# ``_allow_host_resources_gate`` fixture below.
HOST_TEST_WS = "host-test-ws"


# ---------------------------------------------------------------------------
# Fakes (mirror tests/security/test_git_execution_mode.py)
# ---------------------------------------------------------------------------
class _FakeSandbox:
    """Stand-in for SandboxedExecution (host execution path)."""

    instances = []

    def __init__(self, **kwargs):
        _FakeSandbox.instances.append(self)
        self.calls = []

    def run(self, command, **kwargs):
        self.calls.append((command, kwargs))
        # Gate 2's read-only `worktree list` probe runs before branch_create /
        # checkout: answer it as a LINKED lane worktree (a primary root that is
        # NOT this checkout) so the verb under test reaches git.  Gate 2's own
        # refusals live in tests/test_git_write_lane_isolation_gates.py.
        flat = command if isinstance(command, str) else " ".join(map(str, command))
        stdout = "ok"
        if "worktree" in flat and "list" in flat:
            stdout = "worktree /tmp/fake-primary-lane"
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")


class _FakeManager:
    """Stand-in for the resource-container manager (containerized path)."""

    def __init__(self, mode="containerized"):
        self.mode = mode
        self.calls = []

    def ensure_resource(self, name, timeout_seconds=None):
        self.calls.append(("ensure_resource", name))
        if self.mode == "containerized":
            return {
                "mode": "containerized",
                "container_id": "c1",
                "status": "running",
                "image": "tm-resource-git",
                "detail": "",
            }
        return {
            "mode": self.mode,
            "container_id": None,
            "status": None,
            "image": None,
            "detail": "resource image unavailable",
        }

    def exec(self, command, **kwargs):
        self.calls.append(("exec", command, kwargs))
        # Gate 2's read-only `worktree list` probe runs first: answer it as a
        # LINKED lane worktree so branch_create / checkout reach git.  Gate 2's
        # own refusals live in tests/test_git_write_lane_isolation_gates.py.
        flat = command if isinstance(command, str) else " ".join(map(str, command))
        stdout = "ok"
        if "worktree" in flat and "list" in flat:
            stdout = "worktree /tmp/fake-primary-lane"
        return {"exit_code": 0, "stdout": stdout, "stderr": ""}


@pytest.fixture
def fake_sandbox(monkeypatch):
    """Host path: replace SandboxedExecution with a recording fake."""
    _FakeSandbox.instances.clear()
    monkeypatch.setattr("tools.git_info_tool.SandboxedExecution", _FakeSandbox)
    return _FakeSandbox


@pytest.fixture
def fake_manager():
    """Containerized path: a recording resource manager."""
    return _FakeManager(mode="containerized")


@pytest.fixture(autouse=True)
def _allow_host_resources_gate(tmp_path, monkeypatch):
    """Provision an ``allow_host_resources`` config for ``HOST_TEST_WS``.

    Host-side git is now fail-CLOSED on an unbound workspace id: with no
    workspace id there is no ``allow_host_resources`` ceiling to resolve, so the
    legacy ``workspace_path``-only host path is denied.  The host-path helpers
    (``_host_tool`` / ``_read_host_tool``) therefore bind ``HOST_TEST_WS``, and
    this fixture gives it an ``allow_host_resources: true`` config so the
    hardened host path stays exercisable.  The no-workspace deny itself is
    covered by ``TestHostFallbackNoWorkspaceIdGate``; the workspace-gate tests
    override ``THOUGHTMACHINE_VAULT_ROOT`` to exercise the deny branches.
    """
    vault = tmp_path / "_host_gate_vault"
    cfg_dir = vault / "workspaces" / HOST_TEST_WS
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.json").write_text(
        json.dumps({"allow_host_resources": True}), encoding="utf-8")
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(vault))


def _tool(tmp_path, **params):
    """Construct a GitWriteTool wired to the workspace for path validation.

    Write operations require the session git permission, so it is set
    by default unless the caller overrides agent_config explicitly. The
    resolved session/effective permission grains are also defaulted to
    git:"write" and filesystem:"write" (satisfying git:read/git:write and the
    filesystem:write grain a git write now additionally requires) unless the
    caller supplies them, reproducing the fully-allowed behaviour.
    """
    params.setdefault("agent_config", {"session_permissions": {"git": "write"}})
    params.setdefault(
        "session_permissions", {"git": "write", "filesystem": "write"}
    )
    params.setdefault(
        "effective_permissions", {"git": "write", "filesystem": "write"}
    )
    tool = GitWriteTool(**params)
    object.__setattr__(tool, "workspace_path", str(tmp_path))
    return tool


def _read_tool(tmp_path, **params):
    """Construct a GitInfoTool (read operations) wired to the workspace.

    Read operations require the session git permission, so the resolved
    session/effective permission grains are defaulted to git:"write"
    (satisfying git:read) unless the caller supplies them.
    """
    params.setdefault("session_permissions", {"git": "write"})
    params.setdefault("effective_permissions", {"git": "write"})
    tool = GitInfoTool(**params)
    object.__setattr__(tool, "workspace_path", str(tmp_path))
    return tool


def _host_tool(tmp_path, **params):
    """Write tool on the hardened host path, bound to an allowing workspace.

    ``HOST_TEST_WS`` is bound so the workspace ceiling admits host git (see the
    autouse ``_allow_host_resources_gate`` fixture); an unbound workspace id now
    denies the host path outright.
    """
    tool = _tool(tmp_path, **params)
    object.__setattr__(tool, "_resolved_workspace_id", HOST_TEST_WS)
    return tool


def _read_host_tool(tmp_path, **params):
    """Read tool on the hardened host path, bound to an allowing workspace."""
    tool = _read_tool(tmp_path, **params)
    object.__setattr__(tool, "_resolved_workspace_id", HOST_TEST_WS)
    return tool


def _container_tool(tmp_path, manager, **params):
    """Write tool wired for containerized git execution via a fake manager."""
    tool = _tool(tmp_path, **params)
    object.__setattr__(tool, "_resolved_workspace_path", str(tmp_path))
    object.__setattr__(tool, "_resolved_workspace_id", "test-ws")
    object.__setattr__(tool, "_resource_manager", manager)
    return tool


def _read_container_tool(tmp_path, manager, **params):
    """Read tool wired for containerized git execution via a fake manager."""
    tool = _read_tool(tmp_path, **params)
    object.__setattr__(tool, "_resolved_workspace_path", str(tmp_path))
    object.__setattr__(tool, "_resolved_workspace_id", "test-ws")
    object.__setattr__(tool, "_resource_manager", manager)
    return tool


def _last_sandbox_command():
    assert _FakeSandbox.instances, "no SandboxedExecution instance was created"
    assert _FakeSandbox.instances[-1].calls, "sandbox.run was never called"
    return _FakeSandbox.instances[-1].calls[-1][0]


def _last_manager_exec(manager):
    execs = [c for c in manager.calls if c[0] == "exec"]
    assert execs, "manager.exec was never called"
    return execs[-1]


# ---------------------------------------------------------------------------
# Branch-name validation (allowlist)
# ---------------------------------------------------------------------------
class TestBranchNameValidation:
    @pytest.mark.parametrize(
        "bad",
        ["-x", ".x", "a..b", "a@{b}", "a b", "", None, 42, "a--no-verify",
         "x\x00y", " a"],
    )
    def test_invalid_branch_names_rejected(self, bad):
        with pytest.raises(ValueError):
            GitWriteTool._validate_branch_name(bad)

    def test_safe_branch_name_accepted(self):
        assert GitWriteTool._validate_branch_name("feature/x-1.2") == "feature/x-1.2"


# ---------------------------------------------------------------------------
# branch_create
# ---------------------------------------------------------------------------
class TestBranchCreate:
    def test_containerized_argv(self, tmp_path, fake_manager):
        tool = _container_tool(
            tmp_path, fake_manager, operation="branch_create", branch="feature/x"
        )
        result = tool._git_branch_create(tmp_path)

        execs = [c for c in fake_manager.calls if c[0] == "exec"]
        # Gate 2 opens with a read-only `git worktree list --porcelain` probe
        # (which worktree am I in?); the detached-HEAD probe follows, then the
        # base is resolved -> immutable SHA and finally the branch is pinned to
        # that SHA (never the bare `git branch <name>` form).
        assert execs[0][1] == [
            "git", "-c", "core.autocrlf=input", "-c", "core.eol=lf",
            "worktree", "list", "--porcelain",
        ]
        assert execs[1][1] == [
            "git", "-c", "core.autocrlf=input", "-c", "core.eol=lf",
            "rev-parse", "--abbrev-ref", "HEAD",
        ]
        assert execs[2][1] == [
            "git", "-c", "core.autocrlf=input", "-c", "core.eol=lf",
            "rev-parse", "--verify", "HEAD^{commit}",
        ]
        assert execs[3][1] == [
            "git", "-c", "core.autocrlf=input", "-c", "core.eol=lf",
            "branch", "feature/x", "ok",
        ]
        assert execs[3][2]["workdir"] == "/workspace"
        assert "execution_mode: containerized" in result
        assert "Created branch 'feature/x' at ok" in result

    def test_host_argv_and_trailer(self, tmp_path, fake_sandbox):
        tool = _host_tool(
            tmp_path, operation="branch_create", branch="feature/x"
        )
        result = tool._git_branch_create(tmp_path)

        # each host git invocation builds its own sandbox instance; flatten
        calls = [c[0] for inst in _FakeSandbox.instances for c in inst.calls]
        # Gate 2 opens with the read-only worktree probe; then the detached-HEAD
        # probe, the base resolution and the branch creation.
        assert calls[0][-3:] == ["worktree", "list", "--porcelain"]
        assert calls[1][-3:] == ["rev-parse", "--abbrev-ref", "HEAD"]
        assert calls[2][-3:] == ["rev-parse", "--verify", "HEAD^{commit}"]
        assert calls[3][-3:] == ["branch", "feature/x", "ok"]
        assert "execution_mode: host" in result
        assert "working tree HEAD not moved" in result

    @pytest.mark.parametrize(
        "bad", ["-x", ".x", "a..b", "a@{b}", "a b", "a--no-verify"]
    )
    def test_invalid_branch_rejected_before_git(self, tmp_path, fake_sandbox, bad):
        tool = _host_tool(tmp_path, operation="branch_create", branch=bad)
        result = tool._git_branch_create(tmp_path)

        assert result.startswith("Error: Invalid branch name")
        assert not _FakeSandbox.instances  # no git was run (no SandboxedExecution created)

    def test_missing_branch_errors(self, tmp_path, fake_sandbox):
        tool = _host_tool(tmp_path, operation="branch_create")
        result = tool._git_branch_create(tmp_path)

        assert result == "Error: branch is required for branch_create operation"
        assert not _FakeSandbox.instances

    # --- defect A3: the branch is pinned to an immutable base SHA ---------
    def test_default_base_resolves_workspace_head(self, tmp_path, fake_sandbox):
        # base=None -> rev-parse HEAD^{commit}; branch argv pins the resolved SHA
        tool = _host_tool(tmp_path, operation="branch_create", branch="feature/x")
        calls = _shadow_run_git_raw(tool, stdout="cafe1234\n")
        result = tool._git_branch_create(tmp_path)

        assert calls[0] == ["worktree", "list", "--porcelain"]
        assert calls[1] == ["rev-parse", "--abbrev-ref", "HEAD"]
        assert calls[2] == ["rev-parse", "--verify", "HEAD^{commit}"]
        assert calls[3] == ["branch", "feature/x", "cafe1234"]
        assert "Created branch 'feature/x' at cafe1234 (base: HEAD)" in result
        assert "HEAD not moved" in result

    def test_explicit_base_resolved_to_sha(self, tmp_path, fake_sandbox):
        # explicit base -> rev-parse <base>^{commit}, branch pinned to the SHA
        tool = _host_tool(
            tmp_path, operation="branch_create", branch="feature/x",
            base="origin/main",
        )
        calls = _shadow_run_git_raw(tool, stdout="deadbeef\n")
        result = tool._git_branch_create(tmp_path)

        assert calls[0] == ["worktree", "list", "--porcelain"]
        assert calls[1] == ["rev-parse", "--verify", "origin/main^{commit}"]
        assert calls[2] == ["branch", "feature/x", "deadbeef"]
        assert "(base: origin/main)" in result

    @pytest.mark.parametrize(
        "bad", ["-x", "--force", ".x", "a..b", "a@{b}", "a b"]
    )
    def test_unsafe_base_rejected_before_git(self, tmp_path, fake_sandbox, bad):
        # a caller base starting with '-' (or otherwise unsafe) must error
        # BEFORE any git call: it can never reach rev-parse as a flag.
        tool = _host_tool(
            tmp_path, operation="branch_create", branch="feature/x", base=bad
        )
        calls = _shadow_run_git_raw(tool)
        result = tool._git_branch_create(tmp_path)

        assert result.startswith("Error: Invalid branch name")
        # The ONLY git call is Gate 2's read-only worktree probe, which runs
        # before the base is validated; no branch can have been created.
        assert calls == [["worktree", "list", "--porcelain"]]
        assert not _FakeSandbox.instances

    def test_unresolvable_base_errors_without_creating_branch(
        self, tmp_path, fake_sandbox
    ):
        tool = _host_tool(tmp_path, operation="branch_create", branch="feature/x")
        calls = _shadow_run_git_raw(
            tool, stdout="", exit_code=128,
            stderr="fatal: Needed a single revision",
        )
        result = tool._git_branch_create(tmp_path)

        assert result.startswith("Git command failed (exit code 128):")
        assert "fatal: Needed a single revision" in result
        # the worktree probe, the detached-HEAD probe and the base rev-parse
        # ran; no branch created
        assert calls == [
            ["worktree", "list", "--porcelain"],
            ["rev-parse", "--abbrev-ref", "HEAD"],
            ["rev-parse", "--verify", "HEAD^{commit}"],
        ]

    def test_branch_create_argv_never_bare_name(self, tmp_path, fake_sandbox):
        tool = _host_tool(tmp_path, operation="branch_create", branch="feature/x")
        tool._git_branch_create(tmp_path)

        calls = [c[0] for inst in _FakeSandbox.instances for c in inst.calls]
        branch_cmds = [c for c in calls if "branch" in c]
        assert branch_cmds, "no branch-create command was run"
        cmd = branch_cmds[-1]
        assert cmd[-2:] == ["feature/x", "ok"]
        assert cmd != ["git", "branch", "feature/x"]

    def test_empty_resolution_errors_without_creating_branch(
        self, tmp_path, fake_sandbox
    ):
        # exit 0 but empty stdout must NEVER create a branch with an empty
        # start point: it is an explicit error instead.
        tool = _host_tool(tmp_path, operation="branch_create", branch="feature/x")
        calls = _shadow_run_git_raw(tool, stdout="", exit_code=0)
        result = tool._git_branch_create(tmp_path)

        assert result.startswith("Error:")
        assert calls == [
            ["worktree", "list", "--porcelain"],
            ["rev-parse", "--abbrev-ref", "HEAD"],
            ["rev-parse", "--verify", "HEAD^{commit}"],
        ]


# ---------------------------------------------------------------------------
# checkout
# ---------------------------------------------------------------------------
class TestCheckout:
    def test_containerized_argv(self, tmp_path, fake_manager):
        tool = _container_tool(
            tmp_path, fake_manager, operation="checkout", branch="feature/x"
        )
        result = tool._git_checkout(tmp_path)

        _kind, command, _kwargs = _last_manager_exec(fake_manager)
        assert command == [
            "git", "-c", "core.autocrlf=input", "-c", "core.eol=lf",
            "checkout", "feature/x",
        ]
        assert "execution_mode: containerized" in result

    def test_no_b_or_double_dash_smuggled(self, tmp_path, fake_sandbox):
        tool = _host_tool(
            tmp_path, operation="checkout", branch="feature/x"
        )
        tool._git_checkout(tmp_path)

        command = _last_sandbox_command()
        assert command[-2:] == ["checkout", "feature/x"]
        assert "-b" not in command
        assert "--" not in command

    def test_invalid_branch_rejected(self, tmp_path, fake_sandbox):
        tool = _host_tool(tmp_path, operation="checkout", branch="-x")
        result = tool._git_checkout(tmp_path)

        assert result.startswith("Error: Invalid branch name")
        assert not _FakeSandbox.instances

    def test_missing_branch_errors(self, tmp_path, fake_sandbox):
        tool = _host_tool(tmp_path, operation="checkout")
        result = tool._git_checkout(tmp_path)

        assert result == "Error: branch is required for checkout operation"
        assert not _FakeSandbox.instances


# ---------------------------------------------------------------------------
# stage
# ---------------------------------------------------------------------------
class TestStage:
    def test_containerized_argv_list_paths(self, tmp_path, fake_manager):
        tool = _container_tool(
            tmp_path, fake_manager, operation="stage",
            file_path=["a.txt", "b.txt"],
        )
        result = tool._git_stage(tmp_path)

        _kind, command, _kwargs = _last_manager_exec(fake_manager)
        assert command == [
            "git", "-c", "core.autocrlf=input", "-c", "core.eol=lf",
            "add", "--", "a.txt", "b.txt",
        ]
        assert "execution_mode: containerized" in result

    def test_single_str_path(self, tmp_path, fake_sandbox):
        tool = _host_tool(tmp_path, operation="stage", file_path="a.txt")
        tool._git_stage(tmp_path)

        command = _last_sandbox_command()
        assert command[-3:] == ["add", "--", "a.txt"]

    def test_missing_paths_errors(self, tmp_path, fake_sandbox):
        tool = _host_tool(tmp_path, operation="stage")
        result = tool._git_stage(tmp_path)

        assert result == (
            "Error: file_path is required for stage operation (at least one path)"
        )
        assert not _FakeSandbox.instances

    def test_path_outside_workspace_rejected(self, tmp_path, fake_sandbox):
        tool = _host_tool(
            tmp_path, operation="stage", file_path="../../etc/passwd"
        )
        result = tool._git_stage(tmp_path)

        assert result.startswith("Error:")
        assert not _FakeSandbox.instances

    # --- whole-tree / sweep-shaped inputs must be rejected up front: the
    # tool's contract is named files only (never `git add -A` or an
    # equivalent sweep via ".", globs, pathspec magic or option smuggling).
    def test_dot_path_rejected(self, tmp_path, fake_sandbox):
        tool = _host_tool(tmp_path, operation="stage", file_path=".")
        result = tool._git_stage(tmp_path)

        assert result.startswith("Error:")
        assert not _FakeSandbox.instances

    def test_dot_slash_resolves_to_whole_tree_rejected(
        self, tmp_path, fake_sandbox
    ):
        tool = _host_tool(tmp_path, operation="stage", file_path="./")
        result = tool._git_stage(tmp_path)

        assert result.startswith("Error:")
        assert not _FakeSandbox.instances

    def test_glob_path_rejected(self, tmp_path, fake_sandbox):
        tool = _host_tool(tmp_path, operation="stage", file_path="*.py")
        result = tool._git_stage(tmp_path)

        assert result.startswith("Error:")
        assert not _FakeSandbox.instances

    def test_recursive_glob_path_rejected(self, tmp_path, fake_sandbox):
        tool = _host_tool(tmp_path, operation="stage", file_path="**/*")
        result = tool._git_stage(tmp_path)

        assert result.startswith("Error:")
        assert not _FakeSandbox.instances

    def test_pathspec_magic_rejected(self, tmp_path, fake_sandbox):
        tool = _host_tool(tmp_path, operation="stage", file_path=":(glob)**")
        result = tool._git_stage(tmp_path)

        assert result.startswith("Error:")
        assert not _FakeSandbox.instances

    def test_option_like_path_rejected(self, tmp_path, fake_sandbox):
        # file_path="-A" must never reach git: `git add -A` would sweep.
        tool = _host_tool(tmp_path, operation="stage", file_path="-A")
        result = tool._git_stage(tmp_path)

        assert result.startswith("Error:")
        assert not _FakeSandbox.instances


# ---------------------------------------------------------------------------
# unstage
# ---------------------------------------------------------------------------
class TestUnstage:
    def test_containerized_argv(self, tmp_path, fake_manager):
        tool = _container_tool(
            tmp_path, fake_manager, operation="unstage", file_path="a.txt"
        )
        result = tool._git_unstage(tmp_path)

        _kind, command, _kwargs = _last_manager_exec(fake_manager)
        assert command == [
            "git", "-c", "core.autocrlf=input", "-c", "core.eol=lf",
            "reset", "HEAD", "--", "a.txt",
        ]
        assert "execution_mode: containerized" in result

    def test_never_bare_reset(self, tmp_path, fake_sandbox):
        # Without paths unstage errors out: no bare `git reset` is possible.
        tool = _host_tool(tmp_path, operation="unstage")
        result = tool._git_unstage(tmp_path)

        assert result.startswith(
            "Error: file_path is required for unstage operation"
        )
        assert not _FakeSandbox.instances

        # With paths, HEAD and '--' are always present.
        tool = _host_tool(tmp_path, operation="unstage", file_path="a.txt")
        tool._git_unstage(tmp_path)
        command = _last_sandbox_command()
        assert command[-4:] == ["reset", "HEAD", "--", "a.txt"]
        assert command[-2] == "--"


# ---------------------------------------------------------------------------
# diff_cached
# ---------------------------------------------------------------------------
class TestDiffCached:
    def test_with_paths(self, tmp_path, fake_manager):
        tool = _read_container_tool(
            tmp_path, fake_manager, operation="diff_cached", file_path="a.txt"
        )
        result = tool._git_diff_cached(tmp_path)

        _kind, command, _kwargs = _last_manager_exec(fake_manager)
        assert command == [
            "git", "-c", "core.autocrlf=input", "-c", "core.eol=lf",
            "diff", "--cached", "--no-ext-diff", "--no-textconv",
            "--", "a.txt",
        ]
        assert "execution_mode: containerized" in result

    def test_without_paths_no_separator(self, tmp_path, fake_sandbox):
        tool = _read_host_tool(tmp_path, operation="diff_cached")
        result = tool._git_diff_cached(tmp_path)

        command = _last_sandbox_command()
        assert command[-4:] == ["diff", "--cached", "--no-ext-diff", "--no-textconv"]
        assert "--" not in command
        assert "execution_mode: host" in result


# ---------------------------------------------------------------------------
# branch_list
# ---------------------------------------------------------------------------
class TestBranchList:
    def test_plain_list(self, tmp_path, fake_manager):
        tool = _read_container_tool(tmp_path, fake_manager, operation="branch_list")
        result = tool._git_branch_list(tmp_path)

        _kind, command, _kwargs = _last_manager_exec(fake_manager)
        assert command == [
            "git", "-c", "core.autocrlf=input", "-c", "core.eol=lf",
            "branch", "--list",
        ]
        assert "execution_mode: containerized" in result

    def test_all_branches_flag(self, tmp_path, fake_sandbox):
        tool = _read_host_tool(
            tmp_path, operation="branch_list", all_branches=True
        )
        tool._git_branch_list(tmp_path)

        command = _last_sandbox_command()
        assert command[-3:] == ["branch", "--list", "--all"]


# ---------------------------------------------------------------------------
# commit (selective)
# ---------------------------------------------------------------------------
class TestCommit:
    def test_containerized_selective_commit_argv(self, tmp_path, fake_manager):
        (tmp_path / ".git").mkdir()  # real repo dir -> not a worktree gitfile
        tool = _container_tool(
            tmp_path, fake_manager, operation="commit",
            message="msg", file_path="a.txt",
        )
        result = tool._git_commit(tmp_path)

        execs = [c for c in fake_manager.calls if c[0] == "exec"]
        # detached-HEAD probe -> explicit stage -> commit -> Gate 1's read-only
        # residual-dirty probe. The commit is NOT the last exec any more, so it
        # is selected explicitly and the trailing probe is pinned too.
        assert len(execs) == 4
        _kind, command, _kwargs = execs[2]
        assert command == [
            "git", "-c", "core.autocrlf=input", "-c", "core.eol=lf",
            "-c", "core.hooksPath=/workspace/.githooks",
            "commit", "-m", "msg", "--", "a.txt",
        ]
        assert "--no-verify" not in command
        assert execs[3][1] == [
            "git", "-c", "core.autocrlf=input", "-c", "core.eol=lf",
            "status", "--porcelain", "--untracked-files=all",
        ]
        assert "execution_mode: containerized" in result
        assert "failure_reason: none" in result

    def test_containerized_commit_without_file_path_rejected(self, tmp_path, fake_manager):
        (tmp_path / ".git").mkdir()
        tool = _container_tool(
            tmp_path, fake_manager, operation="commit", message="msg"
        )
        result = tool._git_commit(tmp_path)

        # Full-commit mode (git add -A) is removed: a commit without an
        # explicit file_path is rejected before any git subprocess runs.
        assert result == (
            "Error: file_path is required for commit operation (at least one path)"
        )
        assert not [c for c in fake_manager.calls if c[0] == "exec"]

    def test_commit_with_explicit_path_stages_untracked_file(self, tmp_path, fake_manager):
        """Regression: a commit naming an untracked file lands it in the repo.

        Mirrors the contract tests (test_post_commit_hook_never_executes,
        test_git_add_status_diff_log_work), which commit an untracked file on
        a fresh repo via the tool with an explicit file_path. The named path
        is staged explicitly first (``git add -- <path>`` -- never -A) because
        ``git commit -- <path>`` only commits files git already knows.
        """
        (tmp_path / ".git").mkdir()
        (tmp_path / "hello.txt").write_text("hi\n", encoding="utf-8")
        tool = _container_tool(
            tmp_path, fake_manager, operation="commit",
            message="add hello", file_path="hello.txt",
        )
        result = tool._git_commit(tmp_path)

        execs = [c for c in fake_manager.calls if c[0] == "exec"]
        # detached-HEAD probe + explicit stage of the named path + commit +
        # Gate 1's read-only residual-dirty status probe
        assert len(execs) == 4
        assert execs[1][1] == [
            "git", "-c", "core.autocrlf=input", "-c", "core.eol=lf",
            "add", "--", "hello.txt",
        ]
        assert "-A" not in execs[1][1]
        _kind, command, _kwargs = execs[2]
        assert command == [
            "git", "-c", "core.autocrlf=input", "-c", "core.eol=lf",
            "-c", "core.hooksPath=/workspace/.githooks",
            "commit", "-m", "add hello", "--", "hello.txt",
        ]
        assert "-A" not in command
        assert "execution_mode: containerized" in result

    def test_missing_message_errors(self, tmp_path, fake_sandbox):
        (tmp_path / ".git").mkdir()
        tool = _host_tool(tmp_path, operation="commit", message=None)
        result = tool._git_commit(tmp_path)

        assert result == "Error: message is required for commit operation"
        assert not _FakeSandbox.instances

    def test_blank_message_errors(self, tmp_path, fake_sandbox):
        (tmp_path / ".git").mkdir()
        tool = _host_tool(tmp_path, operation="commit", message="   ")
        result = tool._git_commit(tmp_path)

        assert result == "Error: message is required for commit operation"
        assert not _FakeSandbox.instances

    def test_message_is_single_argv_element_host_fallback(self, tmp_path, fake_sandbox):
        """HOST fallback path: the message stays one argv element.

        Host hardening legitimately injects exactly ONE ``--no-verify``
        immediately after ``commit``; the message itself must never be
        re-parsed into an option for git.
        """
        (tmp_path / ".git").mkdir()
        tool = _host_tool(
            tmp_path, operation="commit", message="x --no-verify",
            file_path="a.txt",
        )
        # Pin the execution mode: building the commit argv resolves the
        # workspace root, which populates ``_resolved_workspace_path`` as a
        # side effect and would otherwise flip Gate 1's residual-dirty probe
        # onto the container backend halfway through this host-path commit.
        object.__setattr__(tool, "_use_container_mode", lambda: False)
        tool._git_commit(tmp_path)

        # Selective commit = the detached-HEAD probe + explicit stage of the
        # named path (git add -- <path>) + git commit -- <path>, plus Gate 1's
        # read-only residual-dirty status probe; each _run_git creates its own
        # SandboxedExecution instance, so sum calls across all instances. No
        # index reset.
        assert sum(len(i.calls) for i in _FakeSandbox.instances) == 4
        assert all(
            "reset" not in command
            for inst in _FakeSandbox.instances
            for command, _kwargs in inst.calls
        )
        commands = [
            command
            for inst in _FakeSandbox.instances
            for command, _kwargs in inst.calls
        ]
        add_cmd, commit_cmd = commands[1], commands[2]
        assert commands[3][-3:] == [
            "status", "--porcelain", "--untracked-files=all",
        ]
        assert add_cmd[add_cmd.index("add"):] == ["add", "--", "a.txt"]
        assert "-A" not in add_cmd
        command = commit_cmd
        assert "x --no-verify" in command
        idx = command.index("commit")
        assert command[idx + 1] == "--no-verify"  # the ONE injected by hardening
        assert command.count("--no-verify") == 1  # message never re-parsed into an option
        assert command[command.index("-m") + 1] == "x --no-verify"

    def test_message_is_single_argv_element_containerized(self, tmp_path, fake_manager):
        """CONTAINERIZED path: no --no-verify anywhere; message stays one argv element."""
        (tmp_path / ".git").mkdir()
        tool = _container_tool(
            tmp_path, fake_manager, operation="commit",
            message="x --no-verify", file_path="a.txt",
        )
        tool._git_commit(tmp_path)

        execs = [c for c in fake_manager.calls if c[0] == "exec"]
        # detached-HEAD probe + selective commit: explicit stage + commit +
        # Gate 1's read-only residual-dirty status probe
        assert len(execs) == 4
        assert all("reset" not in c[1] for c in execs)  # no index reset
        # The stage subprocess precedes the commit; the message only ever
        # appears in the commit argv, as a single element.
        assert execs[1][1] == [
            "git", "-c", "core.autocrlf=input", "-c", "core.eol=lf",
            "add", "--", "a.txt",
        ]
        assert "-A" not in execs[1][1]
        _kind, command, _kwargs = execs[2]
        assert "x --no-verify" in command
        assert "--no-verify" not in command
        assert command[command.index("-m") + 1] == "x --no-verify"

    def test_host_commit_hooks_neutralized(self, tmp_path, fake_sandbox):
        (tmp_path / ".git").mkdir()
        tool = _host_tool(
            tmp_path, operation="commit", message="x", file_path="a.txt"
        )
        # Pin the host mode (see test_message_is_single_argv_element_host_
        # fallback): the residual-dirty probe must not flip to the container
        # backend mid-commit.
        object.__setattr__(tool, "_use_container_mode", lambda: False)
        tool._git_commit(tmp_path)

        # The LAST host command is now Gate 1's read-only status probe, so the
        # commit command is selected explicitly instead.
        commands = [
            c[0] for inst in _FakeSandbox.instances for c in inst.calls
        ]
        commit_cmds = [c for c in commands if "commit" in c]
        assert len(commit_cmds) == 1
        command = commit_cmds[0]
        assert command.index("core.hooksPath=/dev/null") < command.index("commit")
        assert "--no-verify" in command
        assert ".githooks" not in command



class TestExecutionModeTrailer:
    @pytest.mark.parametrize(
        "op,params",
        [
            ("branch_create", {"branch": "feature/x"}),
            ("checkout", {"branch": "feature/x"}),
            ("stage", {"file_path": "a.txt"}),
            ("unstage", {"file_path": "a.txt"}),
        ],
    )
    def test_host_fallback_trailer(self, tmp_path, fake_sandbox, op, params):
        tool = _host_tool(tmp_path, operation=op, **params)
        result = getattr(tool, f"_git_{op}")(tmp_path)
        assert "execution_mode: host" in result

    @pytest.mark.parametrize(
        "op,params",
        [
            ("diff_cached", {}),
            ("branch_list", {}),
        ],
    )
    def test_host_fallback_read_trailer(self, tmp_path, fake_sandbox, op, params):
        tool = _read_host_tool(tmp_path, operation=op, **params)
        result = getattr(tool, f"_git_{op}")(tmp_path)
        assert "execution_mode: host" in result

    @pytest.mark.parametrize(
        "op,params",
        [
            ("branch_create", {"branch": "feature/x"}),
            ("checkout", {"branch": "feature/x"}),
            ("stage", {"file_path": "a.txt"}),
            ("unstage", {"file_path": "a.txt"}),
        ],
    )
    def test_containerized_trailer(self, tmp_path, fake_manager, op, params):
        tool = _container_tool(tmp_path, fake_manager, operation=op, **params)
        result = getattr(tool, f"_git_{op}")(tmp_path)
        assert "execution_mode: containerized" in result

    @pytest.mark.parametrize(
        "op,params",
        [
            ("diff_cached", {}),
            ("branch_list", {}),
        ],
    )
    def test_containerized_read_trailer(self, tmp_path, fake_manager, op, params):
        tool = _read_container_tool(tmp_path, fake_manager, operation=op, **params)
        result = getattr(tool, f"_git_{op}")(tmp_path)
        assert "execution_mode: containerized" in result


# ---------------------------------------------------------------------------
# no raw git flags on the agent-visible surface
# ---------------------------------------------------------------------------
class TestNoRawFlagsExposed:
    FORBIDDEN_KEYS = {
        "--no-verify", "-c", "--config", "core.hooksPath",
        "no_verify", "hooks_path", "git_config",
    }

    def test_schema_has_no_raw_flag_fields(self):
        # Both halves of the split must keep the agent-visible surface clean:
        # GitInfoTool (read ops) and GitWriteTool (write ops, a subclass).
        for tool_cls in (GitInfoTool, GitWriteTool):
            field_names = set(tool_cls.model_fields)
            assert not (field_names & self.FORBIDDEN_KEYS)
            assert not any(name.startswith("-") for name in field_names)

    def test_unknown_flag_kwargs_rejected(self):
        with pytest.raises(Exception):
            GitWriteTool(operation="commit", message="x", no_verify=True)
        with pytest.raises(Exception):
            GitWriteTool(operation="commit", message="x", **{"--no-verify": True})

    def test_write_categories_required(self):
        # Old pin: the coarse single-grain list ``["git:write", "filesystem:write"]``
        # (and ``network:outbound`` for clone).  Requirements are now per ENTRY,
        # and the ENTRY IS CHOSEN PER OPERATION (the op-specific gate): every
        # ordinary write op names the NARROWER ``git:commit_on_feature_branches``
        # (its branch restriction is enforced tool-side at execute() time), the
        # destructive ref/worktree ops name the stronger
        # ``git:commit_all_branches``, and clone names ``git:read`` +
        # ``network:use``.
        for op in (
            "branch_create", "checkout", "stage", "unstage", "commit",
            "worktree_add", "stash_push", "stash_pop", "stash_drop",
            "restore_path",
        ):
            assert GitWriteTool.get_required_categories({"operation": op}) == [
                "git:commit_on_feature_branches", "filesystem:write",
            ]
        # Initialising a repo / deleting a branch / removing a worktree acts on
        # state a feature-branch commit grant does not cover -> STRONGER entry.
        for op in ("init", "branch_delete", "worktree_remove"):
            assert GitWriteTool.get_required_categories({"operation": op}) == [
                "git:commit_all_branches", "filesystem:write",
            ]
        assert GitWriteTool.get_required_categories(
            {"operation": "clone"}
        ) == ["git:read", "filesystem:write", "network:use"]
        assert GitInfoTool.get_required_categories(
            {"operation": "diff_cached"}
        ) == ["git:read"]
        assert GitInfoTool.get_required_categories(
            {"operation": "branch_list"}
        ) == ["git:read"]
        # ``remote`` is a pure local read (configured remotes): it must NOT
        # require network:outbound.
        assert GitInfoTool.get_required_categories(
            {"operation": "remote"}
        ) == ["git:read"]


# ---------------------------------------------------------------------------
# legacy operations report the execution-mode trailer too
# ---------------------------------------------------------------------------
class TestLegacyOperationsTrailer:
    @pytest.mark.parametrize("op", ["status", "diff", "log", "branch"])
    def test_legacy_operations_report_trailer(self, tmp_path, fake_sandbox, op):
        tool = _read_host_tool(tmp_path, operation=op)
        result = getattr(tool, f"_git_{op}")(tmp_path)

        # Position is not the contract: the diff verbs put a machine-readable
        # verdict line first, so success is pinned as its own line rather than as
        # the first characters.
        assert "ok" in result.splitlines()
        assert "execution_mode: host" in result
        assert "failure_reason: none" in result


# ---------------------------------------------------------------------------
# workspace-config allow_host_resources gate on host-side git fallback
# ---------------------------------------------------------------------------
class TestHostFallbackWorkspaceGate:
    """Host-side git fallback is gated by the workspace vault config
    allow_host_resources flag when a resolved workspace id exists."""

    @staticmethod
    def _write_ws_config(vault, ws_id, allow):
        import json
        cfg_dir = vault / "workspaces" / ws_id
        cfg_dir.mkdir(parents=True, exist_ok=True)
        (cfg_dir / "config.json").write_text(
            json.dumps({"allow_host_resources": allow}), encoding="utf-8")

    def test_allowed_when_workspace_config_allows(
        self, tmp_path, fake_sandbox, monkeypatch
    ):
        vault = tmp_path / "vault"
        self._write_ws_config(vault, "test-ws", True)
        monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(vault))

        tool = _read_host_tool(tmp_path, operation="status")
        object.__setattr__(tool, "_resolved_workspace_id", "test-ws")
        result = tool._git_status(tmp_path)

        assert result.startswith("ok")
        assert "execution_mode: host" in result
        assert tool._last_execution_mode == "host"
        assert _FakeSandbox.instances  # host-side git actually ran

    def test_denied_when_workspace_config_disallows(
        self, tmp_path, fake_sandbox, monkeypatch
    ):
        vault = tmp_path / "vault"
        self._write_ws_config(vault, "test-ws", False)
        monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(vault))

        tool = _read_host_tool(tmp_path, operation="status")
        object.__setattr__(tool, "_resolved_workspace_id", "test-ws")
        with pytest.raises(
            RuntimeError, match="allow_host_resources: true in the workspace config"
        ):
            tool._git_status(tmp_path)
        assert tool._last_execution_mode == "unavailable"
        assert not _FakeSandbox.instances

    def test_denied_when_workspace_config_missing(
        self, tmp_path, fake_sandbox, monkeypatch
    ):
        vault = tmp_path / "vault"
        monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(vault))

        tool = _read_host_tool(tmp_path, operation="status")
        object.__setattr__(tool, "_resolved_workspace_id", "test-ws")
        with pytest.raises(
            RuntimeError, match="allow_host_resources: true in the workspace config"
        ):
            tool._git_status(tmp_path)
        assert tool._last_execution_mode == "unavailable"
        assert not _FakeSandbox.instances

    def test_denied_when_policy_helper_raises(
        self, tmp_path, fake_sandbox, monkeypatch
    ):
        """Fail-closed: a raising host-resource helper must DENY host git.

        The policy lookup is fail-closed everywhere else in this layer (see
        ``tools.host_resource_policy.workspace_allows_host_resources``, whose
        reader returns ``False`` on error, and the
        ``security_gate.get_effective_permissions`` host_bash override, which
        bans on any reader error).  A helper import/read error must therefore
        DENY host execution, never silently allow it.
        """

        def _boom(_ws_id):
            raise RuntimeError("policy helper unavailable")

        monkeypatch.setattr(
            "tools.host_resource_policy.workspace_allows_host_resources", _boom
        )

        tool = _read_host_tool(tmp_path, operation="status")
        object.__setattr__(tool, "_resolved_workspace_id", "test-ws")
        with pytest.raises(RuntimeError, match="could not be resolved"):
            tool._git_status(tmp_path)
        assert tool._last_execution_mode == "unavailable"
        assert not _FakeSandbox.instances


# ---------------------------------------------------------------------------
# host-side git is fail-CLOSED when no workspace id is bound
# ---------------------------------------------------------------------------
class TestHostFallbackNoWorkspaceIdGate:
    """Host-side git DENIES when no workspace id is bound to the session.

    With no workspace id there is no ``allow_host_resources`` ceiling to
    resolve, and this state is production-reachable (the deprecated
    ``workspace_path`` fallback and direct callers), so
    ``_host_execution_denied_reason`` must DENY the legacy host path rather than
    silently allow it.  Driven through the real ``_run_git_raw`` path.
    """

    DENY = (
        "GitReadTool: host-side git execution denied; no workspace id "
        "is bound to this session, so no host-resource policy can be "
        "resolved for host-side git"
    )

    def test_denied_when_no_workspace_id(self, tmp_path, fake_sandbox):
        # The production no-workspace shape: a workspace_path is set but no
        # workspace id is resolvable (no registry session, no executor-bound id).
        tool = _read_tool(tmp_path, operation="status")
        assert not tool._use_container_mode()  # would otherwise run host git

        with pytest.raises(RuntimeError, match="no workspace id") as exc:
            tool._git_status(tmp_path)

        assert str(exc.value) == self.DENY
        assert tool._last_execution_mode == "unavailable"
        assert not _FakeSandbox.instances  # no host-side git actually ran

    def test_denied_when_workspace_id_blank(self, tmp_path, fake_sandbox):
        tool = _read_tool(tmp_path, operation="status")
        object.__setattr__(tool, "_resolved_workspace_id", "")

        with pytest.raises(RuntimeError, match="no workspace id"):
            tool._git_status(tmp_path)
        assert tool._last_execution_mode == "unavailable"
        assert not _FakeSandbox.instances



# ---------------------------------------------------------------------------
# A working_dir that does not exist is refused BY NAME, never as a
# missing git binary and never by running somewhere else
# ---------------------------------------------------------------------------
class TestMissingWorkingDirRefusal:
    """A nonexistent working_dir must be named, not blamed on git.

    Regression: in container mode the spawn fails for a missing cwd (exit 127
    with EMPTY stderr), and ``_git_run_indicates_missing_git`` reads a bare 127
    as "no git binary". A typo'd directory was therefore reported as
    "git executable not available: git command failed (exit code 127): no
    output", which blames the git installation for the caller's bad path and
    reads as though the tool had silently run in another checkout.
    """

    @staticmethod
    def _exit_127(repo_root, args, timeout=30):
        """The shape a container spawn produces for a nonexistent cwd."""
        return (127, "", "")

    def test_nonexistent_working_dir_is_refused_by_name(self, tmp_path, monkeypatch):
        missing = tmp_path / "this-dir-does-not-exist"
        tool = _read_tool(tmp_path, operation="status", working_dir=str(missing))
        calls = []
        monkeypatch.setattr(
            tool, "_run_git_raw",
            lambda repo_root, args, timeout=30: calls.append(args)
            or self._exit_127(repo_root, args, timeout),
        )

        result = tool.execute()

        assert calls == []  # git was never asked to run in a missing cwd
        assert "Working directory does not exist" in result
        assert str(missing) in result
        assert "git executable not available" not in result

    def test_relative_missing_working_dir_is_refused_by_name(self, tmp_path):
        tool = _read_tool(
            tmp_path, operation="status", working_dir="this-dir-does-not-exist"
        )

        result = tool.execute()

        assert "Working directory does not exist" in result
        assert "this-dir-does-not-exist" in result
        assert "git executable not available" not in result

    def test_working_dir_that_is_a_file_is_refused_by_name(self, tmp_path):
        a_file = tmp_path / "not-a-directory"
        a_file.write_text("x", encoding="utf-8")
        tool = _read_tool(tmp_path, operation="status", working_dir=str(a_file))

        result = tool.execute()

        assert "Working directory is not a directory" in result
        assert str(a_file) in result

    def test_genuine_missing_git_still_reports_unavailable(self, tmp_path, monkeypatch):
        """The refusal must not swallow a genuinely unavailable git binary."""
        repo = tmp_path / "repo"
        repo.mkdir()
        tool = _read_tool(tmp_path, operation="status", working_dir=str(repo))
        monkeypatch.setattr(
            tool, "_run_git_raw",
            lambda repo_root, args, timeout=30: (127, "", "git: not found"),
        )

        result = tool.execute()

        assert "git executable not available" in result
        assert "Working directory" not in result

    def test_bare_127_with_empty_stderr_is_not_a_missing_binary(
        self, tmp_path, monkeypatch
    ):
        """A spawn failure names the spawn layer, never the binary.

        Exit 127 with NO output is what an exec that never reached a shell
        reports (an unusable workdir); a shell that cannot find git always says
        so. Treating the bare code as evidence is what produced the original
        "git executable not available: git command failed (exit code 127): no
        output".
        """
        repo = tmp_path / "repo"
        repo.mkdir()
        tool = _read_tool(tmp_path, operation="status", working_dir=str(repo))
        monkeypatch.setattr(tool, "_run_git_raw", self._exit_127)

        result = tool.execute()

        assert "git could not be started" in result
        assert "exit code 127" in result
        assert str(repo) in result
        assert "git executable not available" not in result
        assert "Not a git repository" not in result

    @pytest.mark.parametrize(
        "stderr",
        [
            "git: not found",
            "/bin/sh: 1: git: command not found",
            "No such file or directory",
        ],
    )
    def test_missing_binary_evidence_still_names_the_binary(
        self, tmp_path, monkeypatch, stderr
    ):
        """The hardening must not silence a real missing-binary report."""
        repo = tmp_path / "repo"
        repo.mkdir()
        tool = _read_tool(tmp_path, operation="status", working_dir=str(repo))
        monkeypatch.setattr(
            tool, "_run_git_raw",
            lambda repo_root, args, timeout=30: (127, "", stderr),
        )

        result = tool.execute()

        assert "git executable not available" in result
        assert stderr in result


class TestGitWriteMissingWorkingDirRefusal:
    """The twin refusal in GitWriteTool (it shares ``_git_repo_root``)."""

    def test_missing_working_dir_is_refused_by_name(self, tmp_path, monkeypatch):
        missing = tmp_path / "this-dir-does-not-exist"
        tool = _tool(
            tmp_path, operation="checkout", branch="main",
            working_dir=str(missing),
        )
        calls = []
        monkeypatch.setattr(
            tool, "_run_git_raw",
            lambda repo_root, args, timeout=30: calls.append(args) or (127, "", ""),
        )

        result = tool.execute()

        assert calls == []  # git was never asked to run in a missing cwd
        assert "Working directory does not exist" in result
        assert str(missing) in result
        assert "git executable not available" not in result

    def test_working_dir_that_is_a_file_is_refused_by_name(self, tmp_path):
        a_file = tmp_path / "not-a-directory"
        a_file.write_text("x", encoding="utf-8")
        tool = _tool(
            tmp_path, operation="checkout", branch="main",
            working_dir=str(a_file),
        )

        result = tool.execute()

        assert "Working directory is not a directory" in result
        assert str(a_file) in result

    def test_bare_127_with_empty_stderr_is_not_a_missing_binary(
        self, tmp_path, monkeypatch
    ):
        repo = tmp_path / "repo"
        repo.mkdir()
        tool = _tool(
            tmp_path, operation="checkout", branch="main",
            working_dir=str(repo),
        )
        monkeypatch.setattr(
            tool, "_run_git_raw",
            lambda repo_root, args, timeout=30: (127, "", ""),
        )

        result = tool.execute()

        assert "git could not be started" in result
        assert str(repo) in result
        assert "git executable not available" not in result


# ---------------------------------------------------------------------------
# _git_repo_root: a missing git binary must NEVER read as "not a repository"
# ---------------------------------------------------------------------------
class TestGitRepoRootAvailability:
    """Defect A5: git-unavailable and not-a-repo were conflated."""

    @staticmethod
    def _spawn_failure(repo_root, args, timeout=30):
        raise FileNotFoundError("git")

    def test_t1_spawn_failure_reports_unavailable(self, tmp_path, monkeypatch):
        tool = _read_tool(tmp_path, operation="status")
        monkeypatch.setattr(tool, "_run_git_raw", self._spawn_failure)
        with pytest.raises(GitUnavailableError):
            tool._git_repo_root(tmp_path)
        result = tool.execute()
        assert "git executable not available" in result
        assert "Not a git repository" not in result

    def test_t1b_exit_127_reports_unavailable(self, tmp_path, monkeypatch):
        tool = _read_tool(tmp_path, operation="status")
        monkeypatch.setattr(
            tool, "_run_git_raw",
            lambda repo_root, args, timeout=30: (127, "", "git: not found"),
        )
        result = tool.execute()
        assert "git executable not available" in result
        assert "Not a git repository" not in result

    def test_t2_not_a_repo_message(self, tmp_path, monkeypatch):
        tool = _read_tool(tmp_path, operation="status")
        monkeypatch.setattr(
            tool, "_run_git_raw",
            lambda repo_root, args, timeout=30: (
                128, "",
                "fatal: not a git repository (or any of the parent directories): .git",
            ),
        )
        result = tool.execute()
        assert "Not a git repository" in result
        assert "not available" not in result

    def test_t3_happy_path_still_resolves_root(self, tmp_path, monkeypatch):
        tool = _read_tool(tmp_path, operation="status")
        repo = tmp_path / "repo"
        repo.mkdir()
        monkeypatch.setattr(
            tool, "_run_git_raw",
            lambda repo_root, args, timeout=30: (0, str(repo), ""),
        )
        assert tool._git_repo_root(tmp_path) == repo
        result = tool.execute()
        assert "not available" not in result
        assert "Not a git repository" not in result

    def test_t4_conflated_string_absent_from_sources(self):
        repo_root = Path(__file__).resolve().parents[2]
        for rel in ("tools/git_info_tool.py", "tools/git_write_tool.py"):
            src = (repo_root / rel).read_text(encoding="utf-8")
            assert "not available or not a git repository" not in src, rel



# ---------------------------------------------------------------------------
# A2: the workspace's OWN container mount as ``working_dir`` is accepted
# ---------------------------------------------------------------------------
class TestContainerWorkingDirAccepted:
    """``working_dir`` naming the workspace's own container mount (``/workspace``
    and below) is normalised to the canonical host workspace root, so the
    container path an agent actually speaks is no longer rejected as "outside
    workspace".  Genuine escapes keep the byte-exact rejection.

    Container mode is OFF in this module: no ``session_id``/registry is bound,
    so ``_resolve_registry_workspace_info()`` returns ``(None, None)`` and
    ``_use_container_mode()`` is False.  The mapping is nonetheless observable
    because ``_normalise_working_dir`` resolves the host root through
    ``ToolBase._resolve_registry_workspace``'s deprecated ``workspace_path``
    fallback (the value the module helpers bind).  The assertions therefore pin
    (a) the mapped return value of ``_normalise_working_dir`` and (b) that
    ``execute()`` no longer rejects the alias -- not container-mode plumbing.
    """

    @staticmethod
    def _shadow_git(tool):
        calls = []
        def _raw(repo_root, args, timeout=30):
            calls.append((str(repo_root), list(args)))
            return (0, "ok", "")
        object.__setattr__(tool, "_run_git_raw", _raw)
        return calls

    @staticmethod
    def _ws_abs(tmp_path):
        return str(Path(tmp_path).resolve())

    def test_t1_mount_accepted_by_read_tool(self, tmp_path):
        (tmp_path / ".git").mkdir()
        tool = _read_tool(tmp_path, operation="status", working_dir="/workspace")
        calls = self._shadow_git(tool)
        result = tool.execute()
        assert "outside workspace" not in result
        assert calls

    def test_t2_trailing_slash_and_redundant_separators(self, tmp_path):
        (tmp_path / ".git").mkdir()
        (tmp_path / "sub" / ".git").mkdir(parents=True)
        for rawdir, expect in (
            ("/workspace/", tmp_path),
            ("/workspace//sub", tmp_path / "sub"),
        ):
            tool = _read_tool(tmp_path, operation="status", working_dir=rawdir)
            assert Path(tool._normalise_working_dir(rawdir)).resolve() == expect.resolve(), rawdir
            calls = self._shadow_git(tool)
            result = tool.execute()
            assert "outside workspace" not in result, rawdir
            assert calls, rawdir

    @pytest.mark.parametrize(
        "rawdir", ["/etc", "/tmp", "/workspace/../outside", "/outside/workspace"]
    )
    def test_t3_genuine_violations_rejected_byte_exact(self, tmp_path, rawdir):
        tool = _read_tool(tmp_path, operation="status", working_dir=rawdir)
        result = tool.execute()
        expected = (
            f"Error: Path {rawdir} is outside workspace {self._ws_abs(tmp_path)}"
        )
        assert result == expected

    @pytest.mark.parametrize("kind", ["read", "write"])
    def test_t4_read_and_write_tools_agree_on_accept(self, tmp_path, kind):
        (tmp_path / ".git").mkdir()
        if kind == "read":
            tool = _read_tool(tmp_path, operation="status", working_dir="/workspace")
        else:
            tool = _tool(tmp_path, operation="branch_create", branch="feature/x",
                         working_dir="/workspace")
        calls = self._shadow_git(tool)
        result = tool.execute()
        assert "outside workspace" not in result, kind
        assert calls, kind

    @pytest.mark.parametrize("kind", ["read", "write"])
    def test_t4b_read_and_write_tools_agree_on_reject(self, tmp_path, kind):
        if kind == "read":
            tool = _read_tool(tmp_path, operation="status", working_dir="/etc")
        else:
            tool = _tool(tmp_path, operation="branch_create", branch="feature/x",
                         working_dir="/etc")
        result = tool.execute()
        expected = f"Error: Path /etc is outside workspace {self._ws_abs(tmp_path)}"
        assert result == expected, kind

    def test_t5_host_path_working_dir_unchanged(self, tmp_path):
        (tmp_path / ".git").mkdir()
        raw = str(tmp_path)
        tool = _read_tool(tmp_path, operation="status", working_dir=raw)
        assert tool._normalise_working_dir(raw) == raw
        calls = self._shadow_git(tool)
        result = tool.execute()
        assert "outside workspace" not in result
        assert calls

    def test_t6_normalise_working_dir_matrix(self, tmp_path):
        tool = _read_tool(tmp_path, operation="status")
        root = Path(self._ws_abs(tmp_path))
        sub = (tmp_path / "sub").resolve()
        assert Path(tool._normalise_working_dir("/workspace")).resolve() == root
        assert Path(tool._normalise_working_dir("/workspace/sub")).resolve() == sub
        assert tool._normalise_working_dir("/etc") == "/etc"
        assert tool._normalise_working_dir("/workspaceX") == "/workspaceX"
        assert tool._normalise_working_dir("/workspace/../outside") == "/workspace/../outside"


# ---------------------------------------------------------------------------
# show honours file scope + optional line range (defect A1)
# ---------------------------------------------------------------------------
def _shadow_run_git_raw(tool, stdout="ok", exit_code=0, stderr=""):
    """Shadow the git seam on ``tool``, recording argv per invocation."""
    calls = []

    def fake(repo_root, args, timeout=30):
        calls.append(list(args))
        if list(args)[:2] == ["worktree", "list"]:
            # Gate 2 worktree probe: answer as a LINKED lane worktree so
            # the verb under test runs.  Gate 2 itself is covered by
            # tests/test_git_write_lane_isolation_gates.py.
            return (0, "worktree /tmp/fake-primary-lane\n", "")
        return (exit_code, stdout, stderr)

    object.__setattr__(tool, "_run_git_raw", fake)
    return calls


class TestShowHonoursScope:
    """`show` must honour file_path / line range, never silently drop them."""

    UNSCOPED = ["show", "--no-ext-diff", "--no-textconv", "HEAD"]
    #: A SCOPED show reads ``<commit>:<path>`` CONTENT.  It used to forward
    #: ``<commit> -- <path>``, which is ``git show``'s DIFF form: a caller that
    #: asked to see a file at a commit was handed a patch and never told.
    SCOPED = ["show", "--no-ext-diff", "--no-textconv", "HEAD:a.txt"]

    def test_file_path_scopes_argv(self, tmp_path):
        tool = _read_host_tool(
            tmp_path, operation="show", commit="HEAD", file_path="a.txt"
        )
        calls = _shadow_run_git_raw(tool, stdout="line1\nline2\n")
        out = tool._git_show(tmp_path)
        assert calls == [self.SCOPED], calls
        assert calls[0] != self.UNSCOPED
        # ... and the CONTENT is returned, naming the path/commit it came from
        assert "line1" in out and "line2" in out
        assert "a.txt" in out and "HEAD" in out
        assert "diff --git" not in out

    def test_no_scope_argv_unchanged(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="show")
        calls = _shadow_run_git_raw(tool)
        tool._git_show(tmp_path)
        assert calls == [self.UNSCOPED]

    def test_format_only_argv_unchanged(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="show", format="%H %s")
        calls = _shadow_run_git_raw(tool)
        tool._git_show(tmp_path)
        assert calls == [
            ["show", "--no-ext-diff", "--no-textconv", "--format=%H %s", "HEAD"]
        ]

    def test_range_reads_scoped_blob_and_slices(self, tmp_path):
        blob = "L1\nL2\nL3\nL4\nL5\n"
        tool = _read_host_tool(
            tmp_path, operation="show", commit="HEAD",
            file_path="a.txt", line_start=2, line_end=4,
        )
        calls = _shadow_run_git_raw(tool, stdout=blob)
        out = tool._git_show(tmp_path)
        # the range is honoured via the scoped blob <commit>:<path>
        assert calls == [
            ["show", "--no-ext-diff", "--no-textconv", "HEAD:a.txt"]
        ]
        assert "L2" in out and "L4" in out
        assert "L1" not in out and "L5" not in out
        assert "L1\nL2\nL3\nL4\nL5" not in out  # not the whole blob

    def test_range_without_file_path_errors_before_git(self, tmp_path):
        tool = _read_host_tool(
            tmp_path, operation="show", line_start=1, line_end=2
        )
        calls = _shadow_run_git_raw(tool)
        out = tool._git_show(tmp_path)
        assert out.startswith("Error:")
        assert "line_start" in out or "line_end" in out
        assert calls == []  # no git run -> not a silent success

    def test_invalid_range_errors_before_git(self, tmp_path):
        tool = _read_host_tool(
            tmp_path, operation="show", file_path="a.txt",
            line_start=5, line_end=2,
        )
        calls = _shadow_run_git_raw(tool)
        out = tool._git_show(tmp_path)
        assert out.startswith("Error:")
        assert calls == []

    def test_path_matching_nothing_is_scoped_not_full_patch(self, tmp_path):
        """A path absent at the commit is an ERROR naming it, never a blank.

        The scoped read is ``git show HEAD:nope.txt``; git exits non-zero for a
        path that does not exist in that tree.  The old argv (``HEAD -- path``)
        was a diff form, so the very same untracked path printed NOTHING and the
        caller read an empty string as "the file is empty".
        """
        tool = _read_host_tool(
            tmp_path, operation="show", commit="HEAD", file_path="nope.txt"
        )
        calls = _shadow_run_git_raw(
            tool, stdout="", exit_code=128,
            stderr="fatal: path 'nope.txt' does not exist in 'HEAD'\n",
        )
        out = tool._git_show(tmp_path)
        assert calls == [
            ["show", "--no-ext-diff", "--no-textconv", "HEAD:nope.txt"]
        ], calls
        assert calls[0] != self.UNSCOPED  # never the full unscoped patch
        assert out.startswith("Git command failed"), out
        assert "nope.txt" in out, out


    def test_ranged_show_git_failure_is_error_not_sliced(self, tmp_path):
        tool = _read_host_tool(
            tmp_path, operation="show", commit="HEAD",
            file_path="a.txt", line_start=2, line_end=4,
        )
        calls = _shadow_run_git_raw(
            tool, stdout="SHOULD-NOT-LEAK", exit_code=128,
            stderr="fatal: bad object HEAD:a.txt",
        )
        out = tool._git_show(tmp_path)
        # the ranged invocation did run ...
        assert calls == [
            ["show", "--no-ext-diff", "--no-textconv", "HEAD:a.txt"]
        ]
        # ... and its failure surfaced as an error, never sliced as content
        assert out.startswith("Git command failed")
        assert "fatal: bad object HEAD:a.txt" in out
        assert "SHOULD-NOT-LEAK" not in out




# ---------------------------------------------------------------------------
# Literal acceptance: the 5 new read operation names must be constructible
# ---------------------------------------------------------------------------
class TestNewOperationNamesAccepted:
    @pytest.mark.parametrize(
        "name", ["rev_parse", "show_ref", "for_each_ref", "ls_tree", "cat_file"]
    )
    def test_literal_accepts_new_operation(self, tmp_path, name):
        tool = _read_host_tool(tmp_path, operation=name)
        assert tool.operation == name


# ---------------------------------------------------------------------------
# rev_parse
# ---------------------------------------------------------------------------
class TestRevParse:
    def test_default_argv(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="rev_parse")
        calls = _shadow_run_git_raw(tool, stdout="abc123\n")
        out = tool._git_rev_parse(tmp_path)
        assert calls == [["rev-parse", "HEAD"]]
        assert "abc123" in out

    def test_abbrev_ref_and_explicit_ref(self, tmp_path):
        tool = _read_host_tool(
            tmp_path, operation="rev_parse", abbrev=True, ref="main"
        )
        calls = _shadow_run_git_raw(tool, stdout="main\n")
        tool._git_rev_parse(tmp_path)
        assert calls == [["rev-parse", "--abbrev-ref", "main"]]

    @pytest.mark.parametrize("bad", ["-x", "--abbrev-ref", "a b", "", "x\ny", " a", None])
    def test_invalid_ref_rejected_before_git(self, tmp_path, bad):
        tool = _read_host_tool(tmp_path, operation="rev_parse", ref=bad)
        calls = _shadow_run_git_raw(tool)
        out = tool._git_rev_parse(tmp_path)
        assert out.startswith("Error:")
        assert calls == []

    def test_failure_surfaced(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="rev_parse", ref="deadbeef")
        calls = _shadow_run_git_raw(
            tool, stdout="", exit_code=128,
            stderr="fatal: ambiguous argument 'deadbeef'",
        )
        out = tool._git_rev_parse(tmp_path)
        assert calls == [["rev-parse", "deadbeef"]]
        assert out.startswith("Git command failed")
        assert "ambiguous argument" in out


# ---------------------------------------------------------------------------
# show_ref
# ---------------------------------------------------------------------------
class TestShowRef:
    def test_default_argv(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="show_ref")
        calls = _shadow_run_git_raw(tool, stdout="abc123 refs/heads/main\n")
        out = tool._git_show_ref(tmp_path)
        assert calls == [["show-ref"]]
        assert "refs/heads/main" in out

    def test_pattern_argv(self, tmp_path):
        tool = _read_host_tool(
            tmp_path, operation="show_ref", pattern="refs/heads/*"
        )
        calls = _shadow_run_git_raw(tool)
        tool._git_show_ref(tmp_path)
        assert calls == [["show-ref", "refs/heads/*"]]

    def test_empty_match_is_benign(self, tmp_path):
        tool = _read_host_tool(
            tmp_path, operation="show_ref", pattern="refs/heads/*"
        )
        calls = _shadow_run_git_raw(tool, stdout="", exit_code=1)
        out = tool._git_show_ref(tmp_path)
        assert "No matching refs." in out
        assert "Git command failed" not in out

    def test_real_failure_surfaced(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="show_ref")
        calls = _shadow_run_git_raw(
            tool, stdout="whatever", exit_code=128,
            stderr="fatal: not a git repository",
        )
        out = tool._git_show_ref(tmp_path)
        assert out.startswith("Git command failed")
        assert "fatal: not a git repository" in out
        assert "whatever" not in out

    @pytest.mark.parametrize(
        "bad", ["a b", ";", "|", "&", "$", "`", ">", "<", "x\ny", "-x"]
    )
    def test_invalid_pattern_rejected_before_git(self, tmp_path, bad):
        tool = _read_host_tool(tmp_path, operation="show_ref", pattern=bad)
        calls = _shadow_run_git_raw(tool)
        out = tool._git_show_ref(tmp_path)
        assert out.startswith("Error:")
        assert calls == []


# ---------------------------------------------------------------------------
# for_each_ref
# ---------------------------------------------------------------------------
class TestForEachRef:
    def test_default_argv(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="for_each_ref")
        calls = _shadow_run_git_raw(tool, stdout="abc123 refs/heads/main\n")
        out = tool._git_for_each_ref(tmp_path)
        assert calls == [["for-each-ref"]]
        assert "refs/heads/main" in out

    def test_format_and_prefix_argv(self, tmp_path):
        tool = _read_host_tool(
            tmp_path, operation="for_each_ref",
            format="%(refname:short) %(objectname)", prefix="refs/heads/",
        )
        calls = _shadow_run_git_raw(tool)
        tool._git_for_each_ref(tmp_path)
        assert calls == [
            ["for-each-ref",
             "--format=%(refname:short) %(objectname)", "refs/heads/"]
        ]

    def test_empty_output_benign(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="for_each_ref")
        calls = _shadow_run_git_raw(tool, stdout="", exit_code=0)
        out = tool._git_for_each_ref(tmp_path)
        assert "Git command failed" not in out

    def test_valid_format_accepted(self, tmp_path):
        fmt = "%(refname) %(objectname)"
        assert GitInfoTool._validate_for_each_ref_format(fmt) == fmt

    @pytest.mark.parametrize(
        "bad",
        ["$(bogus)", "no-token-here %(refname", "%x", "%(subject) %(bad)", "a\nb"],
    )
    def test_invalid_format_rejected_before_git(self, tmp_path, bad):
        tool = _read_host_tool(tmp_path, operation="for_each_ref", format=bad)
        calls = _shadow_run_git_raw(tool)
        out = tool._git_for_each_ref(tmp_path)
        assert out.startswith("Error:")
        assert calls == []

    @pytest.mark.parametrize("bad", ["a b", "$(x)", "refs;heads", "-x"])
    def test_invalid_prefix_rejected_before_git(self, tmp_path, bad):
        tool = _read_host_tool(tmp_path, operation="for_each_ref", prefix=bad)
        calls = _shadow_run_git_raw(tool)
        out = tool._git_for_each_ref(tmp_path)
        assert out.startswith("Error:")
        assert calls == []


# ---------------------------------------------------------------------------
# ls_tree
# ---------------------------------------------------------------------------
class TestLsTree:
    def test_default_argv(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="ls_tree")
        calls = _shadow_run_git_raw(tool, stdout="100644 blob abc\tf.txt\n")
        out = tool._git_ls_tree(tmp_path)
        assert calls == [["ls-tree", "HEAD"]]

    def test_recursive_treeish_and_path_argv(self, tmp_path):
        tool = _read_host_tool(
            tmp_path, operation="ls_tree", treeish="main",
            recursive=True, path="src",
        )
        calls = _shadow_run_git_raw(tool)
        tool._git_ls_tree(tmp_path)
        assert calls == [["ls-tree", "-r", "main", "--", "src"]]

    def test_failure_surfaced(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="ls_tree", treeish="nope")
        calls = _shadow_run_git_raw(
            tool, stdout="", exit_code=128,
            stderr="fatal: Not a valid object name nope",
        )
        out = tool._git_ls_tree(tmp_path)
        assert calls == [["ls-tree", "nope"]]
        assert out.startswith("Git command failed")
        assert "Not a valid object name" in out

    @pytest.mark.parametrize("bad", ["-r", "a b", "", "x\ny"])
    def test_invalid_treeish_rejected_before_git(self, tmp_path, bad):
        tool = _read_host_tool(tmp_path, operation="ls_tree", treeish=bad)
        calls = _shadow_run_git_raw(tool)
        out = tool._git_ls_tree(tmp_path)
        assert out.startswith("Error:")
        assert calls == []


# ---------------------------------------------------------------------------
# cat_file
# ---------------------------------------------------------------------------
class TestCatFile:
    def test_default_pretty_print_argv(self, tmp_path):
        tool = _read_host_tool(
            tmp_path, operation="cat_file", object="HEAD:a.txt"
        )
        calls = _shadow_run_git_raw(tool, stdout="hello\n")
        out = tool._git_cat_file(tmp_path)
        assert calls == [["cat-file", "-p", "HEAD:a.txt"]]
        assert "hello" in out

    def test_explicit_type_argv(self, tmp_path):
        tool = _read_host_tool(
            tmp_path, operation="cat_file", object="abc123", type="commit"
        )
        calls = _shadow_run_git_raw(tool)
        tool._git_cat_file(tmp_path)
        assert calls == [["cat-file", "commit", "abc123"]]

    def test_missing_object_errors_before_git(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="cat_file")
        calls = _shadow_run_git_raw(tool)
        out = tool._git_cat_file(tmp_path)
        assert out.startswith("Error:")
        assert calls == []

    @pytest.mark.parametrize("bad", ["nope", "BLOB", "-p", "blobby"])
    def test_invalid_type_rejected_before_git(self, tmp_path, bad):
        tool = _read_host_tool(
            tmp_path, operation="cat_file", object="abc", type=bad
        )
        calls = _shadow_run_git_raw(tool)
        out = tool._git_cat_file(tmp_path)
        assert out.startswith("Error:")
        assert calls == []

    def test_unknown_object_failure_surfaced(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="cat_file", object="nope")
        calls = _shadow_run_git_raw(
            tool, stdout="", exit_code=128,
            stderr="fatal: Not a valid object name nope",
        )
        out = tool._git_cat_file(tmp_path)
        assert calls == [["cat-file", "-p", "nope"]]
        assert out.startswith("Git command failed")
        assert "Not a valid object name" in out


# ---------------------------------------------------------------------------
# merge_base / stash_list / reflog / show_file (B2)
# ---------------------------------------------------------------------------
class TestNewOperationNamesAcceptedB2:
    @pytest.mark.parametrize(
        "name", ["merge_base", "stash_list", "reflog", "show_file"]
    )
    def test_literal_accepts_new_operation(self, tmp_path, name):
        tool = _read_host_tool(tmp_path, operation=name)
        assert tool.operation == name


class TestLogRevisionHonoured:
    #: ``--oneline`` dropped the date and the diffstat; the argv now names the
    #: date and per-commit format it wants, plus ``--shortstat``.
    BASE = [
        "log",
        "--no-ext-diff",
        "--no-textconv",
        "--max-count=50",
        "--date=iso",
        "--format=%H %ad %s",
        "--shortstat",
    ]

    def test_no_branch_argv_unchanged(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="log")
        calls = _shadow_run_git_raw(tool)
        tool._git_log(tmp_path)
        assert calls == [list(self.BASE)]

    def test_branch_inserted_as_revision(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="log", branch="main")
        calls = _shadow_run_git_raw(tool)
        tool._git_log(tmp_path)
        assert calls == [self.BASE + ["main"]]

    def test_branch_precedes_path_separator(self, tmp_path):
        tool = _read_host_tool(
            tmp_path, operation="log", branch="main", file_path="a.txt"
        )
        calls = _shadow_run_git_raw(tool)
        tool._git_log(tmp_path)
        assert calls == [self.BASE + ["main", "--", "a.txt"]]

    def test_unknown_revision_surfaced_as_error(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="log", branch="nope")
        calls = _shadow_run_git_raw(
            tool, stdout="", exit_code=128, stderr="fatal: bad revision 'nope'"
        )
        out = tool._git_log(tmp_path)
        assert calls == [self.BASE + ["nope"]]
        assert out.startswith("Git command failed")
        assert "bad revision" in out

    @pytest.mark.parametrize("bad", ["-x", "a b", "\tx", "x\ny"])
    def test_invalid_branch_rejected_before_git(self, tmp_path, bad):
        tool = _read_host_tool(tmp_path, operation="log", branch=bad)
        calls = _shadow_run_git_raw(tool)
        out = tool._git_log(tmp_path)
        assert out.startswith("Error:")
        assert calls == []

    def test_max_count_clamped_high(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="log", max_count=99999)
        calls = _shadow_run_git_raw(tool)
        tool._git_log(tmp_path)
        assert calls[0][3] == "--max-count=1000"

    def test_max_count_clamped_low(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="log", max_count=0)
        calls = _shadow_run_git_raw(tool)
        tool._git_log(tmp_path)
        assert calls[0][3] == "--max-count=1"

    def test_since_until_still_honoured(self, tmp_path):
        tool = _read_host_tool(
            tmp_path, operation="log", since="2020-01-01", until="2021-01-01"
        )
        calls = _shadow_run_git_raw(tool)
        tool._git_log(tmp_path)
        assert "--since=2020-01-01" in calls[0]
        assert "--until=2021-01-01" in calls[0]


class TestMergeBase:
    def test_default_argv(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="merge_base", a="main", b="dev")
        calls = _shadow_run_git_raw(tool, stdout="abc123\n")
        out = tool._git_merge_base(tmp_path)
        assert calls == [["merge-base", "main", "dev"]]
        assert "abc123" in out

    def test_is_ancestor_argv(self, tmp_path):
        tool = _read_host_tool(
            tmp_path, operation="merge_base", a="main", b="dev", is_ancestor=True
        )
        calls = _shadow_run_git_raw(tool, stdout="")
        tool._git_merge_base(tmp_path)
        assert calls == [["merge-base", "--is-ancestor", "main", "dev"]]

    def test_no_common_ancestor_exit1_meaningful(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="merge_base", a="main", b="dev")
        calls = _shadow_run_git_raw(tool, stdout="", exit_code=1)
        out = tool._git_merge_base(tmp_path)
        assert calls == [["merge-base", "main", "dev"]]
        assert "No common ancestor (no merge base)." in out
        assert out.strip() != ""

    def test_is_ancestor_true_exit0_positive(self, tmp_path):
        tool = _read_host_tool(
            tmp_path, operation="merge_base", a="main", b="dev", is_ancestor=True
        )
        calls = _shadow_run_git_raw(tool, stdout="", exit_code=0)
        out = tool._git_merge_base(tmp_path)
        assert "is an ancestor of" in out

    def test_is_ancestor_false_exit1_negative(self, tmp_path):
        tool = _read_host_tool(
            tmp_path, operation="merge_base", a="main", b="dev", is_ancestor=True
        )
        calls = _shadow_run_git_raw(tool, stdout="", exit_code=1)
        out = tool._git_merge_base(tmp_path)
        assert "is not an ancestor of" in out
        assert out.strip() != ""

    def test_other_nonzero_exit_is_standard_error(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="merge_base", a="main", b="dev")
        calls = _shadow_run_git_raw(
            tool, stdout="", exit_code=128,
            stderr="fatal: Not a valid object name main",
        )
        out = tool._git_merge_base(tmp_path)
        assert out.startswith("Git command failed")
        assert "Not a valid object name" in out

    @pytest.mark.parametrize(
        "a,b",
        [(None, "dev"), ("main", None), ("", "dev"), ("main", "")],
    )
    def test_missing_refs_error_before_git(self, tmp_path, a, b):
        tool = _read_host_tool(tmp_path, operation="merge_base", a=a, b=b)
        calls = _shadow_run_git_raw(tool)
        out = tool._git_merge_base(tmp_path)
        assert out.startswith("Error:")
        assert calls == []

    @pytest.mark.parametrize("bad", ["-x", "a b", "x\ny"])
    def test_invalid_ref_rejected_before_git(self, tmp_path, bad):
        tool = _read_host_tool(tmp_path, operation="merge_base", a=bad, b="dev")
        calls = _shadow_run_git_raw(tool)
        out = tool._git_merge_base(tmp_path)
        assert out.startswith("Error:")
        assert calls == []


class TestStashList:
    def test_argv(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="stash_list")
        calls = _shadow_run_git_raw(tool, stdout="stash@{0}: WIP\n")
        out = tool._git_stash_list(tmp_path)
        assert calls == [["stash", "list"]]
        assert "WIP" in out

    def test_empty_is_benign(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="stash_list")
        calls = _shadow_run_git_raw(tool, stdout="", exit_code=0)
        out = tool._git_stash_list(tmp_path)
        assert calls == [["stash", "list"]]
        assert "No stashes." in out
        assert not out.startswith("Git command failed")

    def test_nonzero_is_standard_error(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="stash_list")
        calls = _shadow_run_git_raw(
            tool, stdout="", exit_code=128, stderr="fatal: not a git repository"
        )
        out = tool._git_stash_list(tmp_path)
        assert out.startswith("Git command failed")
        assert "not a git repository" in out


class TestReflog:
    #: The per-entry rendering is now NAMED instead of inherited: git's default
    #: reflog line honours the user's ``log.date`` config and has no stable
    #: field list, so the tool asked for nothing and promised nothing.
    FMT = ["--date=iso", "--format=%h %gd %cd %gs"]

    def test_default_argv(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="reflog")
        calls = _shadow_run_git_raw(tool, stdout="abc HEAD@{0}: commit\n")
        out = tool._git_reflog(tmp_path)
        assert calls == [["reflog", "-n20"] + self.FMT + ["HEAD"]]
        assert "HEAD@{0}" in out

    def test_custom_ref_and_limit(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="reflog", ref="main", limit=5)
        calls = _shadow_run_git_raw(tool)
        tool._git_reflog(tmp_path)
        assert calls == [["reflog", "-n5"] + self.FMT + ["main"]]

    def test_limit_clamped_high(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="reflog", limit=5000)
        calls = _shadow_run_git_raw(tool)
        tool._git_reflog(tmp_path)
        assert calls == [["reflog", "-n1000"] + self.FMT + ["HEAD"]]

    def test_limit_clamped_low(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="reflog", limit=0)
        calls = _shadow_run_git_raw(tool)
        tool._git_reflog(tmp_path)
        assert calls == [["reflog", "-n1"] + self.FMT + ["HEAD"]]

    def test_empty_is_benign(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="reflog")
        calls = _shadow_run_git_raw(tool, stdout="", exit_code=0)
        out = tool._git_reflog(tmp_path)
        assert "No reflog entries." in out
        assert not out.startswith("Git command failed")

    def test_bad_ref_nonzero_is_standard_error(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="reflog", ref="nope")
        calls = _shadow_run_git_raw(
            tool, stdout="", exit_code=128,
            stderr="fatal: ambiguous argument 'nope'",
        )
        out = tool._git_reflog(tmp_path)
        assert out.startswith("Git command failed")
        assert "ambiguous argument" in out

    @pytest.mark.parametrize("bad", ["-x", "a b", "x\ny"])
    def test_invalid_ref_rejected_before_git(self, tmp_path, bad):
        tool = _read_host_tool(tmp_path, operation="reflog", ref=bad)
        calls = _shadow_run_git_raw(tool)
        out = tool._git_reflog(tmp_path)
        assert out.startswith("Error:")
        assert calls == []


class TestShowFile:
    """``show_file`` argv contracts.

    The tool's ``source`` DEFAULT is now ``"working"`` (a disk read, no git
    call), so a test that asserts on a git argv MUST say
    ``source="committed"``.  That is not a contract change for these tests:
    they have always been about the committed-blob read, they just reached it
    through the default, and the default is now explicit instead of incidental.
    """

    def test_default_source_is_working(self, tmp_path):
        """An omitted ``source`` reads the WORKING TREE -- and never git."""
        (tmp_path / "a.txt").write_text("disk-bytes\n", encoding="utf-8")
        tool = _read_host_tool(tmp_path, operation="show_file", path="a.txt")
        calls = _shadow_run_git_raw(tool, stdout="HEAD-BLOB\n")
        out = tool._git_show_file(tmp_path)

        assert calls == [], f"a working-tree read must not consult git: {calls!r}"
        assert "disk-bytes" in out
        assert "HEAD-BLOB" not in out
        assert out.splitlines()[0].startswith("source: working")

    def test_committed_argv(self, tmp_path):
        """``source="committed"`` keeps the pinned ``HEAD:<path>`` argv."""
        tool = _read_host_tool(
            tmp_path, operation="show_file", path="a.txt", source="committed"
        )
        calls = _shadow_run_git_raw(tool, stdout="hello\n")
        out = tool._git_show_file(tmp_path)
        assert calls == [["show", "--no-ext-diff", "--no-textconv", "HEAD:a.txt"]]
        assert "hello" in out

    def test_custom_ref(self, tmp_path):
        tool = _read_host_tool(
            tmp_path, operation="show_file", ref="main", path="a.txt",
            source="committed",
        )
        calls = _shadow_run_git_raw(tool, stdout="x\n")
        tool._git_show_file(tmp_path)
        assert calls == [
            ["show", "--no-ext-diff", "--no-textconv", "main:a.txt"]
        ]

    def test_missing_ref_error_before_git(self, tmp_path):
        # The committed read is the one that REQUIRES a ref.
        tool = _read_host_tool(
            tmp_path, operation="show_file", ref=None, path="a.txt",
            source="committed",
        )
        calls = _shadow_run_git_raw(tool)
        out = tool._git_show_file(tmp_path)
        assert out.startswith("Error:")
        assert calls == []

    def test_missing_path_error_before_git(self, tmp_path):
        tool = _read_host_tool(tmp_path, operation="show_file")
        calls = _shadow_run_git_raw(tool)
        out = tool._git_show_file(tmp_path)
        assert out.startswith("Error:")
        assert calls == []

    def test_path_escaping_workspace_rejected(self, tmp_path):
        tool = _read_host_tool(
            tmp_path, operation="show_file", path="../outside.txt"
        )
        calls = _shadow_run_git_raw(tool)
        out = tool._git_show_file(tmp_path)
        assert out.startswith("Error:")
        assert calls == []

    def test_not_tracked_at_ref_is_error(self, tmp_path):
        tool = _read_host_tool(
            tmp_path, operation="show_file", path="a.txt", source="committed"
        )
        calls = _shadow_run_git_raw(
            tool, stdout="", exit_code=128,
            stderr="fatal: path 'a.txt' does not exist in 'HEAD'",
        )
        out = tool._git_show_file(tmp_path)
        assert calls == [["show", "--no-ext-diff", "--no-textconv", "HEAD:a.txt"]]
        assert out.startswith("Git command failed")
        assert "does not exist" in out

    def test_empty_file_is_not_error(self, tmp_path):
        tool = _read_host_tool(
            tmp_path, operation="show_file", path="a.txt", source="committed"
        )
        calls = _shadow_run_git_raw(tool, stdout="", exit_code=0)
        out = tool._git_show_file(tmp_path)
        assert calls == [["show", "--no-ext-diff", "--no-textconv", "HEAD:a.txt"]]
        assert not out.startswith("Git command failed")
        assert not out.startswith("Error:")




# ---------------------------------------------------------------------------
# containerized commit round-trip: the container's commit stdout AND the
# git-routed hook stderr (§E3) both surface back through the tool
# ---------------------------------------------------------------------------
class _RoundTripManager(_FakeManager):
    """Container manager returning a commit-style stdout/stderr pair.

    The non-commit invocation (the ``git add`` that precedes the commit)
    returns empty output; the ``git commit`` invocation returns the recorded
    pair so the *round-trip* of container output back to the agent can be
    asserted end-to-end.
    """

    def __init__(self, commit_stdout, commit_stderr):
        super().__init__(mode="containerized")
        self._commit_stdout = commit_stdout
        self._commit_stderr = commit_stderr

    def exec(self, command, **kwargs):
        self.calls.append(("exec", command, kwargs))
        if "commit" in command:
            return {
                "exit_code": 0,
                "stdout": self._commit_stdout,
                "stderr": self._commit_stderr,
            }
        return {"exit_code": 0, "stdout": "", "stderr": ""}


class TestCommitContainerRoundTrip:
    def test_containerized_commit_round_trips_stdout_and_hook_stderr(self, tmp_path):
        """A commit through the CONTAINER path surfaces the container's commit
        stdout plus the git-routed hook stderr (§E3 -- git routes hook stdout
        to its own stderr, so a successful commit would otherwise hide it),
        followed by the execution-mode trailer.
        """
        (tmp_path / ".git").mkdir()  # real repo dir -> not a worktree gitfile
        (tmp_path / "hello.txt").write_text("hi\n", encoding="utf-8")
        manager = _RoundTripManager(
            commit_stdout="[main abc1234] add hello\n",
            commit_stderr="pre-commit: hook passed\n",
        )
        tool = _container_tool(
            tmp_path, manager, operation="commit",
            message="add hello", file_path="hello.txt",
        )

        result = tool._git_commit(tmp_path)

        execs = [c for c in manager.calls if c[0] == "exec"]
        # 1st exec is the detached-HEAD probe; then the named path is staged
        # and finally the hooksPath-pinned commit runs.
        assert execs[0][1] == [
            "git", "-c", "core.autocrlf=input", "-c", "core.eol=lf",
            "rev-parse", "--abbrev-ref", "HEAD",
        ]
        assert execs[1][1] == [
            "git", "-c", "core.autocrlf=input", "-c", "core.eol=lf",
            "add", "--", "hello.txt",
        ]
        assert execs[2][1] == [
            "git", "-c", "core.autocrlf=input", "-c", "core.eol=lf",
            "-c", "core.hooksPath=/workspace/.githooks",
            "commit", "-m", "add hello", "--", "hello.txt",
        ]
        assert "--no-verify" not in execs[2][1]
        # Round-trip: both the container's commit stdout and the hook stderr
        # reach the agent (newline-guarded join), then the mode trailer.
        assert result.startswith(
            "[main abc1234] add hello\npre-commit: hook passed"
        )
        assert "execution_mode: containerized" in result
        assert "failure_reason: none" in result


# ---------------------------------------------------------------------------
# EOL normalization (fix/git-eol-normalization-windows)
#
# Every git invocation, on BOTH execution backends, must pin
# ``core.autocrlf=input`` and ``core.eol=lf`` so a Windows checkout (or a
# git-for-windows git) never rewrites line endings in the workspace tree.
# The pin MUST travel as ``-c key=value`` ARGV pairs placed BEFORE the git
# subcommand (git only honours ``-c`` before the subcommand); it must NOT be
# smuggled through the child environment and must NOT be a bare token.
# ---------------------------------------------------------------------------

# The exact config pins that must appear as ``-c key=value`` argv pairs.
_EOL_CONFIG_PINS = ("core.autocrlf=input", "core.eol=lf")


def _c_pair_index(command, pin):
    """Index of ``pin`` iff it is the value of a ``-c`` flag, else ``-1``.

    A pin that is bare (no ``-c`` immediately before it) is NOT a config pin
    and yields ``-1``.
    """
    if pin not in command:
        return -1
    idx = command.index(pin)
    if idx == 0 or command[idx - 1] != "-c":
        return -1
    return idx


def _git_subcommand_index(command):
    """Index of the git subcommand, skipping the executable + ``-c`` pairs."""
    i = 1  # command[0] is the executable ("git")
    while i < len(command) and command[i] == "-c":
        i += 2
    return i


def _assert_no_eol_in_env(env):
    flat = " ".join(f"{k}={v}" for k, v in env.items())
    assert "core.autocrlf" not in flat, (
        f"EOL pins must be argv, not environment: {env!r}"
    )
    assert "core.eol" not in flat, (
        f"EOL pins must be argv, not environment: {env!r}"
    )


class TestGitEolNormalization:
    """The hardened git argv normalizes line endings on every backend."""

    def test_host_argv_pins_autocrlf_input_and_eol_lf(self, tmp_path, fake_sandbox):
        """T1: the HOST backend's git argv carries both ``-c`` EOL pins."""
        tool = _read_host_tool(tmp_path, operation="status")
        tool._exec_host_raw(tmp_path, ["status", "--porcelain"])

        command = _last_sandbox_command()
        for pin in _EOL_CONFIG_PINS:
            assert _c_pair_index(command, pin) != -1, (
                f"host git argv must pin {pin!r} as '-c {pin}'; got {command!r}"
            )

    def test_container_argv_pins_autocrlf_input_and_eol_lf(
        self, tmp_path, fake_manager
    ):
        """T2: the CONTAINER backend's git argv carries both ``-c`` EOL pins."""
        tool = _read_container_tool(tmp_path, fake_manager, operation="status")
        tool._exec_container_raw(tmp_path, ["status"], manager=fake_manager)

        _kind, command, _kwargs = _last_manager_exec(fake_manager)
        for pin in _EOL_CONFIG_PINS:
            assert _c_pair_index(command, pin) != -1, (
                f"container git argv must pin {pin!r} as '-c {pin}'; "
                f"got {command!r}"
            )

    def test_eol_pins_are_pre_subcommand_argv_not_env(
        self, tmp_path, fake_sandbox, fake_manager
    ):
        """T3: the pins are ``-c key=value`` argv args BEFORE the subcommand --
        never environment variables and never bare tokens -- on both backends."""
        # --- Host backend ---------------------------------------------------
        host_tool = _read_host_tool(tmp_path, operation="status")
        host_tool._exec_host_raw(tmp_path, ["status", "--porcelain"])
        host_command, host_kwargs = _FakeSandbox.instances[-1].calls[-1]

        host_sub = _git_subcommand_index(host_command)
        for pin in _EOL_CONFIG_PINS:
            idx = _c_pair_index(host_command, pin)
            assert idx != -1, (
                f"host argv missing '-c {pin}': {host_command!r}"
            )
            assert idx < host_sub, (
                f"host '-c {pin}' must precede the subcommand "
                f"{host_command[host_sub]!r}; got {host_command!r}"
            )
        _assert_no_eol_in_env(host_kwargs.get("extra_env") or {})

        # --- Container backend ---------------------------------------------
        cont_tool = _read_container_tool(tmp_path, fake_manager, operation="status")
        cont_tool._exec_container_raw(tmp_path, ["status"], manager=fake_manager)
        _kind, cont_command, cont_kwargs = _last_manager_exec(fake_manager)

        cont_sub = _git_subcommand_index(cont_command)
        for pin in _EOL_CONFIG_PINS:
            idx = _c_pair_index(cont_command, pin)
            assert idx != -1, (
                f"container argv missing '-c {pin}': {cont_command!r}"
            )
            assert idx < cont_sub, (
                f"container '-c {pin}' must precede the subcommand "
                f"{cont_command[cont_sub]!r}; got {cont_command!r}"
            )
        _assert_no_eol_in_env(cont_kwargs.get("environment") or {})

