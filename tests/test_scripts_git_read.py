"""Tests for ``scripts/git_read.py`` -- the audited read-only git helper.

The module exists for hand-run / CI scripts, which have no registered session to
resolve a permission grain from and therefore cannot call ``host_run``.  Its whole
value is the validation that runs *before* the spawn, so that is what is pinned
here:

1. **Refusal is total.**  A denied flag (in either the ``--flag`` or the
   ``--flag=value`` spelling), a non-``str`` token, an empty argv, an unlisted
   subcommand, and a ``worktree``/``remote`` verb that writes are all refused --
   and the recorder proves no process was started, because the refusal must not
   be a check that happens to run after the spawn.
2. **The injection is internal.**  ``-c safe.directory=*`` is prepended by the
   module for ``safe_directory=True`` and ``--no-optional-locks`` is prepended for
   the index-refreshing subcommands, so a caller is never handed a raw ``-c``.
3. **Nothing means two different things.**  ``text()`` returns ``None`` only when
   git ran and failed; a missing ``git`` binary raises ``GitUnavailableError``, so
   a caller can tell "no answer" from "git is not installed".

Execution is faked: ``scripts.git_read.subprocess`` is replaced by a recorder, so
no git process is spawned by these tests and the argv is asserted exactly.  The
one real-git test is skip-guarded on ``shutil.which("git")`` because the
agent-executor image ships no git binary.
"""

import dataclasses
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import scripts.git_read as git_read  # noqa: E402  (needs REPO_ROOT on sys.path)

#: The agent-executor image (and other minimal sandboxes) ship no git binary.
NEEDS_GIT = pytest.mark.skipif(
    shutil.which("git") is None, reason="git binary is unavailable in this sandbox"
)


# ---------------------------------------------------------------------------
# the recorder that stands in for subprocess
# ---------------------------------------------------------------------------


class _Recorder:
    """A ``subprocess`` stand-in: records the spawn, returns a canned result."""

    def __init__(self, *, returncode=0, stdout="", stderr="", exc=None):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.exc = exc
        self.calls = []

    def run(self, command, **kwargs):
        self.calls.append((list(command), dict(kwargs)))
        if self.exc is not None:
            raise self.exc
        return SimpleNamespace(
            returncode=self.returncode, stdout=self.stdout, stderr=self.stderr
        )

    @property
    def argvs(self):
        return [argv for argv, _kwargs in self.calls]


@pytest.fixture
def recorder(monkeypatch):
    """Replace ``scripts.git_read.subprocess`` with a recorder; default success."""

    def _install(**kwargs):
        fake = _Recorder(**kwargs)
        monkeypatch.setattr(git_read, "subprocess", fake)
        return fake

    return _install


# ---------------------------------------------------------------------------
# the public surface
# ---------------------------------------------------------------------------


def test_public_names_exist_and_are_exported():
    for name in ("READ_SUBCOMMANDS", "DENIED_FLAGS", "run", "text"):
        assert callable(getattr(git_read, name)) or isinstance(
            getattr(git_read, name), frozenset
        )
    assert git_read.__all__ == [
        "DENIED_FLAGS",
        "READ_SUBCOMMANDS",
        "GitArgRefused",
        "GitCwdError",
        "GitResult",
        "GitUnavailableError",
        "run",
        "text",
    ]


def test_allowlists_are_frozensets_so_a_caller_cannot_widen_them():
    assert isinstance(git_read.READ_SUBCOMMANDS, frozenset)
    assert isinstance(git_read.DENIED_FLAGS, frozenset)


def test_no_writing_subcommand_is_read_only():
    for writes in ("add", "commit", "checkout", "clean", "clone", "fetch", "gc",
                   "init", "merge", "mv", "prune", "pull", "push", "rebase",
                   "reset", "rm", "switch", "tag", "update-ref"):
        assert writes not in git_read.READ_SUBCOMMANDS


def test_the_flagged_denials_are_all_present():
    for flag in ("-C", "-c", "--git-dir", "--work-tree", "--output", "--exec",
                 "--upload-pack", "--no-index", "--config-env"):
        assert flag in git_read.DENIED_FLAGS


def test_git_arg_refused_is_a_permission_error():
    assert issubclass(git_read.GitArgRefused, PermissionError)
    assert issubclass(git_read.GitUnavailableError, RuntimeError)


def test_git_result_is_a_frozen_value_object():
    result = git_read.GitResult(returncode=0, stdout="out\n", stderr="", argv=("git", "log"))
    assert result.ok is True
    assert git_read.GitResult(
        returncode=1, stdout="", stderr="boom\n", argv=("git", "log")
    ).ok is False
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.returncode = 1


# ---------------------------------------------------------------------------
# refusal happens before any spawn
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        ("commit",),
        ("push",),
        ("checkout", "main"),
        ("config", "user.email"),
        ("clone", "https://example.invalid/x.git"),
    ],
)
def test_unlisted_or_writing_subcommand_is_refused(recorder, argv):
    fake = recorder()
    with pytest.raises(git_read.GitArgRefused, match="not a read-only git subcommand"):
        git_read.run(argv)
    assert fake.calls == []


@pytest.mark.parametrize(
    "argv",
    [
        ("-c", "core.pager=cat", "log"),
        ("log", "-c", "core.pager=cat"),
        ("--git-dir", "/elsewhere", "log"),
        ("log", "--git-dir=/elsewhere"),
        ("-C", "/elsewhere", "status"),
        ("log", "--output=/tmp/x.patch"),
        ("log", "--upload-pack=/tmp/evil"),
        ("diff", "--no-index", "a", "b"),
        ("log", "--work-tree=/elsewhere"),
        ("log", "--exec=/tmp/evil"),
        ("log", "--config-env=X=y"),
    ],
)
def test_denied_flag_is_refused_in_both_spellings(recorder, argv):
    fake = recorder()
    with pytest.raises(git_read.GitArgRefused, match="denied git flag"):
        git_read.run(argv)
    assert fake.calls == []


def test_the_refusal_names_the_flag_that_was_denied(recorder):
    recorder()
    with pytest.raises(git_read.GitArgRefused) as raised:
        git_read.run(("log", "--output=/tmp/x.patch"))
    assert "--output" in str(raised.value)
    assert "--output=/tmp/x.patch" in str(raised.value)


def test_an_empty_argv_is_refused(recorder):
    fake = recorder()
    with pytest.raises(git_read.GitArgRefused, match="no subcommand was given"):
        git_read.run(())
    assert fake.calls == []


def test_a_non_str_token_is_refused(recorder):
    fake = recorder()
    with pytest.raises(git_read.GitArgRefused, match="is not a str"):
        git_read.run(("log", 5))
    assert fake.calls == []


@pytest.mark.parametrize("argv", [("worktree",), ("worktree", "remove", "/x"),
                                  ("worktree", "prune"), ("worktree", "add", "/x")])
def test_only_worktree_list_is_read_only(recorder, argv):
    fake = recorder()
    with pytest.raises(git_read.GitArgRefused, match="only 'git worktree list'"):
        git_read.run(argv)
    assert fake.calls == []


@pytest.mark.parametrize(
    "argv", [("remote", "add"), ("remote", "set-url"), ("remote", "remove")]
)
def test_remote_writing_verbs_are_refused(recorder, argv):
    fake = recorder()
    with pytest.raises(git_read.GitArgRefused, match="only bare 'git remote'"):
        git_read.run(argv)
    assert fake.calls == []


def test_remote_takes_at_most_one_verb(recorder):
    fake = recorder()
    with pytest.raises(git_read.GitArgRefused, match="at most one verb"):
        git_read.run(("remote", "add", "origin", "https://example.invalid/x.git"))
    assert fake.calls == []


# ---------------------------------------------------------------------------
# the happy path, and the argv it actually builds
# ---------------------------------------------------------------------------


def test_a_read_runs_git_with_the_caller_argv(recorder):
    fake = recorder(stdout="abc123\n")
    result = git_read.run(("rev-parse", "HEAD"), cwd=str(REPO_ROOT))
    assert fake.argvs == [["git", "rev-parse", "HEAD"]]
    assert fake.calls[0][1]["cwd"] == str(REPO_ROOT)
    assert result.argv == ("git", "rev-parse", "HEAD")
    assert result.stdout == "abc123\n"
    assert result.ok is True


def test_the_spawn_is_never_a_shell(recorder):
    fake = recorder()
    git_read.run(("log", "-1"))
    kwargs = fake.calls[0][1]
    assert "shell" not in kwargs
    assert kwargs["capture_output"] is True
    # ``text=True`` would decode with the LOCALE encoding, which dies on a path
    # git printed as raw bytes; the decoding is pinned explicitly instead.
    assert "text" not in kwargs
    assert kwargs["encoding"] == "utf-8"
    assert kwargs["errors"] == "surrogateescape"
    assert kwargs["check"] is False


def test_a_non_utf8_path_round_trips_instead_of_raising(recorder):
    """``status --porcelain -z`` prints raw path bytes; they must survive.

    ``b"caf\xe9"`` is not valid UTF-8, so the locale-strict decode this module
    used to ask for raises UnicodeDecodeError and the read is lost.  With
    ``errors="surrogateescape"`` the byte becomes a lone surrogate and
    ``os.fsencode`` round-trips it back to the exact original bytes.
    """
    raw = b"?? caf\xe9-latin1.txt\x00"
    decoded = raw.decode("utf-8", "surrogateescape")
    fake = recorder(stdout=decoded)
    assert git_read.text(("status", "--porcelain", "-z")) == decoded
    assert fake.calls[0][0] == ["git", "--no-optional-locks", "status", "--porcelain", "-z"]
    # the round trip is lossless even though the bytes are not UTF-8
    assert os.fsencode(decoded) == raw
    with pytest.raises(UnicodeDecodeError):
        raw.decode("utf-8")  # what text=True used to do to this path


def test_timeout_is_forwarded(recorder):
    fake = recorder()
    git_read.run(("log", "-1"), timeout=7.5)
    assert fake.calls[0][1]["timeout"] == 7.5


@pytest.mark.parametrize("argv", [("status",), ("status", "--porcelain"),
                                  ("diff",), ("diff", "--stat")])
def test_index_refreshing_subcommands_get_no_optional_locks(recorder, argv):
    fake = recorder()
    git_read.run(argv)
    assert fake.argvs == [["git", "--no-optional-locks", *argv]]


def test_a_plain_read_gets_no_optional_locks_only_when_it_needs_it(recorder):
    fake = recorder()
    git_read.run(("log", "-1"))
    assert fake.argvs == [["git", "log", "-1"]]


def test_safe_directory_is_prepended_internally(recorder):
    fake = recorder()
    git_read.run(("rev-parse", "HEAD"), safe_directory=True)
    assert fake.argvs == [["git", "-c", "safe.directory=*", "rev-parse", "HEAD"]]


def test_safe_directory_keeps_the_bare_c_denied_to_callers(recorder):
    fake = recorder()
    git_read.run(("status",), safe_directory=True)
    assert fake.argvs == [["git", "-c", "safe.directory=*", "--no-optional-locks", "status"]]
    with pytest.raises(git_read.GitArgRefused, match="denied git flag"):
        git_read.run(("log", "-c", "x=y"))
    assert fake.argvs == [
        ["git", "-c", "safe.directory=*", "--no-optional-locks", "status"]
    ]


@pytest.mark.parametrize(
    "argv", [("remote",), ("remote", "-v"), ("remote", "get-url"),
             ("remote", "show")],
)
def test_the_read_only_remote_verbs_are_allowed(recorder, argv):
    fake = recorder()
    git_read.run(argv)
    assert fake.argvs == [["git", *argv]]


def test_worktree_list_is_allowed(recorder):
    fake = recorder()
    git_read.run(("worktree", "list"))
    assert fake.argvs == [["git", "worktree", "list"]]


# ---------------------------------------------------------------------------
# text(): None means "git said no", never "git is missing"
# ---------------------------------------------------------------------------


def test_text_strips_trailing_whitespace_only(recorder):
    recorder(stdout="  indented output  \n")
    assert git_read.text(("status", "--porcelain")) == "  indented output"


def test_text_returns_none_when_git_failed(recorder):
    recorder(returncode=128, stdout="ignored\n", stderr="fatal: not a repo\n")
    assert git_read.text(("rev-parse", "HEAD")) is None


def test_text_forwards_timeout_cwd_and_safe_directory(recorder):
    fake = recorder(stdout="ok\n")
    git_read.text(("rev-parse", "HEAD"), cwd="/tmp/x", timeout=3, safe_directory=True)
    argv, kwargs = fake.calls[0]
    assert argv == ["git", "-c", "safe.directory=*", "rev-parse", "HEAD"]
    assert kwargs["cwd"] == "/tmp/x"
    assert kwargs["timeout"] == 3


def test_a_missing_git_binary_is_an_error_not_a_none(recorder):
    recorder(exc=FileNotFoundError("git"))
    with pytest.raises(git_read.GitUnavailableError, match="not installed"):
        git_read.text(("rev-parse", "HEAD"))


def test_a_missing_cwd_is_reported_as_a_directory_not_a_missing_git(recorder):
    """``FileNotFoundError`` means two different things; ``exc.filename`` decides.

    A ``cwd`` that does not exist used to be reported as "the git binary is not
    installed", which sends the reader after the wrong problem.  Both branches
    are pinned here, because the attribute is the whole discriminator.
    """
    recorder(exc=FileNotFoundError(2, "No such file or directory", "git"))
    with pytest.raises(git_read.GitUnavailableError, match="git binary is not installed"):
        git_read.run(("rev-parse", "HEAD"), cwd=str(REPO_ROOT))

    recorder(exc=FileNotFoundError(2, "No such file or directory", "/elsewhere/gone"))
    with pytest.raises(git_read.GitCwdError, match=r"working directory '/elsewhere/gone'") as raised:
        git_read.run(("rev-parse", "HEAD"), cwd="/elsewhere/gone")
    assert "not installed" not in str(raised.value)
    assert isinstance(raised.value, RuntimeError)


# ---------------------------------------------------------------------------
# one real call, where a git binary exists
# ---------------------------------------------------------------------------


@NEEDS_GIT
def test_text_reads_the_real_head_sha():
    sha = git_read.text(("rev-parse", "HEAD"), cwd=str(REPO_ROOT))
    assert sha is not None
    assert len(sha) == 40
    assert all(character in "0123456789abcdef" for character in sha)



# ---------------------------------------------------------------------------
# the callers must not swallow a refusal
# ---------------------------------------------------------------------------


def _refusing_run(*args, **kwargs):
    """Stand in for ``git_read.run`` and refuse, the way a denied token does."""
    raise git_read.GitArgRefused("refusing to run git: '-C' was refused")


def test_kb_audit_git_usable_propagates_a_refusal_instead_of_going_unverified(
    monkeypatch, tmp_path
):
    """``GitArgRefused`` is a ``PermissionError``, so it IS the ``OSError`` that
    ``git_usable`` used to catch: the loud refusal of this module silently became
    the word "unverified" -- in the one report whose whole job is to be loud.  The
    refusal has to reach the caller.
    """
    import scripts.kb_audit as kb_audit

    # The PATH probe runs first and short-circuits on a missing git binary.
    monkeypatch.setattr(kb_audit.shutil, "which", lambda name: "/usr/bin/git")
    monkeypatch.setattr(git_read, "run", _refusing_run)

    with pytest.raises(git_read.GitArgRefused, match="was refused"):
        kb_audit.git_usable(tmp_path)


def test_kb_audit_git_runner_propagates_a_refusal_instead_of_git_unavailable(
    monkeypatch,
):
    """The ``kb_schema`` runner has its own broad clause; a refusal must not
    leave it as ``(1, "")``, which the report reads as "git unavailable".
    """
    import scripts.kb_audit as kb_audit

    monkeypatch.setattr(git_read, "run", _refusing_run)

    with pytest.raises(git_read.GitArgRefused, match="was refused"):
        kb_audit._git_runner(["git", "log", "--name-only"], str(REPO_ROOT))

