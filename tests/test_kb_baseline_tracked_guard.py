"""Guard: the COMMITTED size baseline may name only KB documents git TRACKS.

``scripts/kb_size_baseline.json`` ships in every clone, so a ceiling parked in it for
a document that is gitignored guards NOTHING wherever that document is absent - and,
worse, it silently refills the committed file that every clone does receive. The
untracked half belongs in this checkout's LOCAL baseline
(``tools/kb_size_ratchet.local_baseline_path``), which is exactly the custody split
``scripts/kb_audit.py --split-baseline`` performs. Until that split has been run this
guard FAILS, and it is committed in that state: a guard that cannot fail catches
nothing.

The repository root comes from THIS file's location, never from ``os.getcwd()``. The
suite is run from the workspace root by some runners, and a cwd-relative lookup would
then read a DIFFERENT checkout's baseline and pass vacuously in both.

git is asked with a fixed argv and no shell, and its answer is treated as UNKNOWN - a
SKIP, never a pass - when the binary is missing, when it exits non-zero, and when it
lists NOTHING. An empty listing is what a wrong directory or a non-repository
produces; reading it as "nothing is tracked" would either turn every entry into a
mass failure or, worse, be excused as clean. That is the same fail-closed rule
``tools/kb_size_ratchet.tracked_paths`` applies.

Path spelling is not re-derived here: ``normalise_key`` (through ``tracked_paths`` and
once more over the baseline's own keys, where it is idempotent by construction) owns
the single translation between git's repo-root-relative output
(``.thoughtmachine/knowledge/project/status.md``) and the baseline's KB-root-relative
keys (``project/status.md``). A second dialect in the test is how this class of bug
gets written in the first place.

Dependency-free beyond pytest itself: no docker, no network, no vault, no fixtures.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:  # so ``tools``/``scripts`` import without installing
    sys.path.insert(0, str(REPO_ROOT))

from scripts import kb_audit  # noqa: E402 - path shim above runs first
from tools import kb_size_ratchet as RATCHET  # noqa: E402 - path shim above runs first

#: The committed half, resolved from the TEST file's repo root - never from the cwd.
BASELINE_PATH = REPO_ROOT / "scripts" / "kb_size_baseline.json"

#: The KB root's REPO-RELATIVE prefix, taken from the tool layer's own constant so no
#: second spelling can creep in. Deliberately NOT ``kb_audit.resolve_kb_root``: that
#: anchors a linked worktree to the MAIN working tree's KB, a different checkout's
#: document set. Trackedness is asked in git's repo-root-relative dialect, and this
#: prefix is fixed per repository, so the repo root is the right base for it.
KB_ROOT = REPO_ROOT / kb_audit.DEFAULT_KB_ROOT

#: How many offending paths the failure message names before it stops listing.
LIST_LIMIT = 20

#: Fixed argv - no shell, no caller-supplied flags, no second git call.
_GIT_LS_FILES = ("git", "ls-files", "-z")


def _tracked_listing(root: Path) -> list[str]:
    """``git ls-files -z`` in *root*, as git prints it - or SKIP when git cannot answer.

    Every uncertain case skips with its own reason instead of returning a shorter
    list: "nothing is tracked" and "this is not the checkout" are indistinguishable
    from an empty answer, and only one of them is about the baseline.
    """
    if shutil.which("git") is None:
        pytest.skip(
            "git is not installed (shutil.which('git') is None), so the tracked set cannot "
            "be determined - an unanswerable question is UNKNOWN, never a pass"
        )
    completed = subprocess.run(
        list(_GIT_LS_FILES), cwd=str(root), capture_output=True, text=True, timeout=30,
        check=False,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or "").strip()
        pytest.skip(
            f"git ls-files exited {completed.returncode} in {root.as_posix()}"
            f"{f' ({detail})' if detail else ''} - the tracked set cannot be determined, "
            "so this guard has nothing trustworthy to compare against"
        )
    listing = [chunk for chunk in completed.stdout.split("\0") if chunk]
    if not listing:
        pytest.skip(
            f"git ls-files listed NO paths in {root.as_posix()} - an EMPTY listing means this "
            "is not the checkout, not that nothing is tracked, so it is no evidence either way"
        )
    return listing


def test_committed_baseline_names_only_tracked_kb_documents() -> None:
    """No entry in the committed baseline may name a KB document git does not track."""
    assert BASELINE_PATH.is_file(), (
        f"the committed baseline is missing at {BASELINE_PATH.as_posix()}, resolved from this "
        f"test file's repo root {REPO_ROOT.as_posix()} - it is resolved from the file, not the "
        "cwd, so a missing file means the wrong checkout and not a clean tree"
    )

    payload, _warnings = RATCHET.load_baseline(BASELINE_PATH)
    assert payload is not None, (
        f"{BASELINE_PATH.as_posix()} could not be read as a baseline (absent, unreadable, not "
        "UTF-8, or malformed JSON) - an unreadable committed baseline must never read as clean"
    )

    # Both sides go through the module's one normalisation point; over a baseline key
    # that already is KB-root-relative it is idempotent, and it is what makes a key
    # stored in the other spelling comparable instead of silently mismatched.
    entries = sorted(RATCHET.normalise_key(rel, KB_ROOT) for rel in payload["files"])
    assert entries, (
        f"{BASELINE_PATH.as_posix()} holds NO entries - an empty or truncated baseline would "
        "make every comparison below vacuous, so it fails here instead of passing there"
    )

    listing = _tracked_listing(REPO_ROOT)
    try:
        tracked = set(RATCHET.tracked_paths(KB_ROOT, lister=lambda _root: listing))
    except RATCHET.TrackedPathsError as exc:
        pytest.fail(
            f"the tracked set could not be narrowed to the KB root {KB_ROOT.as_posix()}: {exc} "
            f"- git DID list {len(listing)} path(s), so this is not an empty listing: either "
            "nothing under the KB root is tracked, in which case every committed ceiling is "
            "unenforceable in a clone, or this prefix is not the one git tracks"
        )

    untracked = [rel for rel in entries if rel not in tracked]
    if untracked:
        shown = untracked[:LIST_LIMIT]
        pytest.fail(
            f"{len(untracked)} of {len(entries)} entries in {BASELINE_PATH.as_posix()} name a KB "
            f"document git does not track; the first {len(shown)}:\n  "
            + "\n  ".join(shown)
            + "\n\nThe committed baseline holds ceilings for TRACKED files only: an untracked "
            "(gitignored) document's ceiling is unenforceable wherever a clone lacks that "
            "document, and it refills the committed file that every clone does receive. That "
            "ceiling belongs in this checkout's LOCAL baseline "
            "(tools/kb_size_ratchet.local_baseline_path).\n"
            "Fix by running, on a checkout where git is on PATH: python3 scripts/kb_audit.py "
            "--split-baseline --assume-tracked-paths <file listing git ls-files output for the "
            "KB>. Note that --split-baseline has no dry run: it rewrites both halves in place, "
            "so review the diff afterwards."
        )
