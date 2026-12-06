"""The one place repository tooling scripts are permitted to spawn ``git``.

Only read-only ``git`` subcommands are allowed, and the argv is validated before
every spawn: a denied flag or an unlisted subcommand raises
:class:`GitArgRefused` and no process is started.  There is deliberately no
``shell=True`` path and no way to pass a raw ``-c``, so a caller cannot turn this
module into a general-purpose host-process hole.

This module exists because ``thoughtmachine/host_port.py`` -- the sanctioned
funnel for every host process -- has no read-only git grain (``git`` there
accepts the write tiers only, and the port never sees the subcommand), and a
hand-run/CI script has no registered session to resolve a grain from, so it
cannot call ``host_run`` at all.  This module is the first rung of a migration to
a future ``host_git_read()`` in ``host_port``: when that lands, the callers move
to it and this module is deleted -- it is not the destination.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from typing import Optional, Sequence

__all__ = [
    "DENIED_FLAGS",
    "READ_SUBCOMMANDS",
    "GitArgRefused",
    "GitCwdError",
    "GitResult",
    "GitUnavailableError",
    "run",
    "text",
]

#: The read-only git subcommands this module will spawn.
READ_SUBCOMMANDS = frozenset(
    {
        "blame",
        "cat-file",
        "count-objects",
        "describe",
        "diff",
        "for-each-ref",
        "log",
        "ls-files",
        "ls-tree",
        "merge-base",
        "name-rev",
        "remote",
        "rev-list",
        "rev-parse",
        "shortlog",
        "show",
        "show-ref",
        "status",
        "symbolic-ref",
        "worktree",
    }
)

#: ``worktree`` and ``remote`` are read-only only for some verbs: ``worktree
#: remove|prune`` deletes directories and ``remote add|set-url|remove`` rewrites
#: config, so the verb is pinned here rather than trusted.
_WORKTREE_READ_VERBS = frozenset({"list"})
_REMOTE_READ_VERBS = frozenset({"-v", "--verbose", "get-url", "show"})

#: Tokens refused anywhere in an argv.  ``git diff --output=<path>`` and ``git
#: log --output=<path>`` WRITE files; ``-c`` / ``--config-env`` inject config;
#: ``-C`` / ``--git-dir`` / ``--work-tree`` redirect the subprocess away from the
#: cwd the caller declared; ``--exec`` / ``--upload-pack`` name a foreign program
#: for git to run; ``--no-index`` makes ``diff`` read arbitrary paths off the
#: repository.  A token is refused when it equals one of these or starts with one
#: followed by ``=`` (so ``--output=/tmp/x`` is refused too).
DENIED_FLAGS = frozenset(
    {
        "-C",
        "-c",
        "--config-env",
        "--exec",
        "--git-dir",
        "--no-index",
        "--output",
        "--upload-pack",
        "--work-tree",
    }
)

_DENIED_ORDER = tuple(sorted(DENIED_FLAGS))

#: Subcommands that refresh the index as a side effect; they are given
#: ``--no-optional-locks`` so a read never takes the index lock.
_REFRESHES_INDEX = frozenset({"status", "diff"})

#: Prepended internally for ``safe_directory=True`` -- callers need it for
#: dubious-ownership repos but must not be handed a raw ``-c``.
_SAFE_DIRECTORY_PAIR = ("-c", "safe.directory=*")


class GitArgRefused(PermissionError):
    """An argv token was refused, so no git process was started."""


class GitUnavailableError(RuntimeError):
    """The ``git`` binary is not installed, so nothing could be spawned."""


class GitCwdError(RuntimeError):
    """The declared ``cwd`` does not exist, so nothing could be spawned.

    Kept apart from :class:`GitUnavailableError` because the two failures have
    different fixes: one installs git, the other corrects a path.  Reporting a
    missing directory as "git is not installed" sends the reader after the wrong
    problem entirely.
    """


@dataclass(frozen=True)
class GitResult:
    """One finished read-only git invocation."""

    returncode: int
    stdout: str
    stderr: str
    argv: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return self.returncode == 0


def _refuse(token: str, why: str) -> None:
    raise GitArgRefused(f"refusing to run git: {token!r} {why}")


def _validated(argv: Sequence[str]) -> tuple[str, ...]:
    """Return ``argv`` as a tuple, or raise :class:`GitArgRefused`."""
    tokens = tuple(argv)
    if not tokens:
        _refuse("", "was refused: no subcommand was given")

    for token in tokens:
        if not isinstance(token, str):
            raise GitArgRefused(f"refusing to run git: argv token {token!r} is not a str")
        for denied in _DENIED_ORDER:
            if token == denied or token.startswith(denied + "="):
                _refuse(
                    token,
                    f"was refused: {denied} is a denied git flag (it would write a "
                    "file, inject config, or redirect git away from the declared cwd)",
                )

    subcommand = tokens[0]
    if subcommand not in READ_SUBCOMMANDS:
        _refuse(subcommand, "was refused: not a read-only git subcommand")

    if subcommand == "worktree":
        verb = tokens[1] if len(tokens) > 1 else ""
        if verb not in _WORKTREE_READ_VERBS:
            _refuse(
                verb or "worktree",
                "was refused: only 'git worktree list' is read-only here "
                "('remove'/'prune'/'add' delete or create directories)",
            )
    if subcommand == "remote":
        if len(tokens) > 2:
            _refuse(tokens[2], "was refused: 'git remote' takes at most one verb here")
        if len(tokens) == 2 and tokens[1] not in _REMOTE_READ_VERBS:
            _refuse(
                tokens[1],
                "was refused: only bare 'git remote', -v/--verbose, get-url and show "
                "are read-only ('add'/'set-url'/'remove' rewrite config)",
            )
    return tokens


def run(
    argv: Sequence[str],
    *,
    cwd: str | None = None,
    timeout: Optional[float] = None,
    safe_directory: bool = False,
) -> GitResult:
    """Validate ``argv`` and run ``git`` read-only, never through a shell.

    ``safe_directory=True`` prepends ``-c safe.directory=*`` inside this module;
    a caller-supplied ``-c`` is still refused.  ``status`` and ``diff`` get
    ``--no-optional-locks`` so reading them does not refresh the index.
    """
    tokens = _validated(argv)
    command = ["git"]
    if safe_directory:
        command.extend(_SAFE_DIRECTORY_PAIR)
    if tokens[0] in _REFRESHES_INDEX:
        command.append("--no-optional-locks")
    command.extend(tokens)

    try:
        done = subprocess.run(
            command,
            capture_output=True,
            # NOT ``text=True``: with the locale encoding a non-UTF-8 path in
            # the output (git prints raw bytes for ``-z`` paths) raises
            # UnicodeDecodeError and the read dies.  UTF-8 plus
            # ``surrogateescape`` round-trips arbitrary bytes losslessly.
            encoding="utf-8",
            errors="surrogateescape",
            timeout=timeout,
            cwd=cwd,
            check=False,
        )
    except FileNotFoundError as exc:
        # ``FileNotFoundError`` covers two unrelated failures and
        # ``exc.filename`` is what tells them apart: the executable token means
        # git is missing, any other name is the cwd that does not exist.
        if exc.filename is not None and exc.filename != command[0]:
            raise GitCwdError(
                f"the working directory {exc.filename!r} does not exist, so no "
                "read-only git call could run"
            ) from exc
        raise GitUnavailableError(
            "the git binary is not installed, so no read-only git call can run"
        ) from exc

    return GitResult(
        returncode=done.returncode,
        stdout=done.stdout,
        stderr=done.stderr,
        argv=tuple(command),
    )


def text(
    argv: Sequence[str],
    *,
    cwd: str | None = None,
    timeout: Optional[float] = None,
    safe_directory: bool = False,
) -> Optional[str]:
    """Stdout of a successful call, or ``None`` when git itself failed.

    ``None`` means "git ran and exited non-zero" -- it never means "git is
    missing", which raises :class:`GitUnavailableError` instead so a caller can
    tell the two apart.  Trailing whitespace is stripped; leading whitespace is
    preserved because it is significant in porcelain output.
    """
    result = run(argv, cwd=cwd, timeout=timeout, safe_directory=safe_directory)
    if not result.ok:
        return None
    return result.stdout.rstrip()
