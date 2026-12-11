#!/usr/bin/env python3
"""Fail closed when git disagrees with `docs/`: a doc that is present but
git-ignored (never committed) or tracked but absent from disk (a committed
ghost) is invisible to every reader, and .gitignore's negations hide both.

git is asked, never imitated: `ls-files` reports the index and the ignored
set, so no .gitignore matcher is re-implemented here.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

#: This checkout's root, on ``sys.path`` so ``scripts.git_read`` imports whether
#: this file is run as ``python scripts/check_docs_tracked.py`` or by a test.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts import git_read  # noqa: E402 - the sys.path shim above runs first

OK = "OK"
FINDINGS = "FINDINGS"
UNKNOWN = "UNKNOWN"
EXIT_CODES = {OK: 0, FINDINGS: 1, UNKNOWN: 2}

DOCS = "docs"


class GitUnavailable(RuntimeError):
    """git could not be asked, so nothing was measured."""


def _git(argv: Sequence[str], root: Path) -> tuple[int, str, str]:
    """One read-only git call -- the ONLY place this script touches git."""
    try:
        result = git_read.run(tuple(argv), cwd=str(root), timeout=120.0, safe_directory=True)
    except git_read.GitUnavailableError as exc:
        raise GitUnavailable(f"git binary unavailable: {exc}") from exc
    except git_read.GitCwdError as exc:
        raise GitUnavailable(f"checkout unusable: {exc}") from exc
    except git_read.GitArgRefused as exc:
        raise GitUnavailable(f"argv refused: {exc}") from exc
    return result.returncode, result.stdout, result.stderr


def _nul_split(stdout: str) -> set[str]:
    return {path for path in stdout.split("\0") if path}


def _docs_on_disk(root: Path) -> set[str]:
    """Repo-relative POSIX paths of every file physically under docs/."""
    docs = root / DOCS
    if not docs.is_dir():
        return set()
    return {p.relative_to(root).as_posix() for p in docs.rglob("*") if p.is_file()}


def _tracked(root: Path) -> set[str]:
    """Paths in the index under docs/ (-- others are NOT here)."""
    code, out, err = _git(("ls-files", "-z", "--", DOCS), root)
    if code != 0:
        raise GitUnavailable(f"git ls-files failed (rc={code}): {err.strip()}")
    return _nul_split(out)


def _ignored_untracked(root: Path) -> set[str]:
    """Untracked paths under docs/ that the ignore rules claim."""
    code, out, err = _git(
        ("ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--", DOCS), root
    )
    if code != 0:
        raise GitUnavailable(f"git ls-files --ignored failed (rc={code}): {err.strip()}")
    return _nul_split(out)


def evaluate(root: Path) -> tuple[str, list[str], int]:
    """Return ``(verdict, finding_lines, checked)`` for the checkout at *root*."""
    on_disk = _docs_on_disk(root)
    tracked = _tracked(root)
    ignored = _ignored_untracked(root)
    checked = len(on_disk | tracked)

    findings: list[str] = []
    for path in sorted((on_disk - tracked) & ignored):
        findings.append(f"{path}: present but ignored (git would never commit it)")
    for path in sorted(tracked - on_disk):
        findings.append(f"{path}: tracked but missing on disk (index holds a ghost)")
    if checked == 0:
        return UNKNOWN, [f"no paths found under {DOCS}/: nothing was measured"], checked
    return (FINDINGS if findings else OK), findings, checked


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Report docs/ paths git would never commit, or holds but cannot find.",
    )
    parser.add_argument(
        "--root",
        default=str(_REPO_ROOT),
        help="checkout root to inspect (default: this file's checkout)",
    )
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()

    try:
        verdict, findings, checked = evaluate(root)
    except GitUnavailable as exc:
        print(f"check_docs_tracked: {UNKNOWN} - git could not be asked, nothing was measured: {exc}")
        return EXIT_CODES[UNKNOWN]

    for line in findings:
        print(line)
    print(f"check_docs_tracked: {verdict} (checked {checked} {DOCS} paths)")
    return EXIT_CODES[verdict]


if __name__ == "__main__":
    sys.exit(main())
