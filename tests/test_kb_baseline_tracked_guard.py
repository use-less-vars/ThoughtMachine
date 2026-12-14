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

The guard runs in BOTH directions, and they fail for different reasons: an entry that
names an untracked document is a ceiling no clone can enforce, while a tracked document
with no entry is a hole the ratchet reads as "nothing to guard". Which tracked files the
second direction demands an entry for is not decided in this file either: the demanded
set is the ratchet's OWN admission policy - in scope by ``is_measured`` (the predicate
``scan`` filters its measured population with) AND not archived by ``_is_archived`` (the
predicate ``record`` gives an oversized ``_archive/`` file no ceiling by) - so the guard
inherits that policy instead of keeping an exemption list of its own.

Dependency-free beyond pytest itself: no docker, no network, no vault, no fixtures.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from typing import Sequence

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



def _committed_entries() -> list[str]:
    """The committed half's keys, normalised - or FAIL, never a shorter list.

    Absent, unreadable and empty all look like "no entries" from a distance, and only one
    of them is about the baseline: each makes every comparison below vacuous, so each
    fails here instead of passing there.
    """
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
    return entries


def _tracked_keys(listing: Sequence[str], listed_by: str) -> set[str]:
    """``tracked_paths`` narrowed to the KB root - or FAIL, never a shorter answer.

    *listed_by* names where *listing* came from, so a failure says WHICH listing could not
    be narrowed: the one git printed, or the one a test injected.
    """
    try:
        return set(RATCHET.tracked_paths(KB_ROOT, lister=lambda _root: listing))
    except RATCHET.TrackedPathsError as exc:
        pytest.fail(
            f"the tracked set could not be narrowed to the KB root {KB_ROOT.as_posix()}: {exc} "
            f"- {listed_by} listed {len(listing)} path(s), so this is not an empty listing: "
            "either nothing under the KB root is tracked, in which case every committed "
            "ceiling is unenforceable in a clone, or this prefix is not the one git tracks"
        )


def _repo_relative(key: str) -> str:
    """A KB-root-relative key in git's repo-root-relative spelling, for INJECTED listings.

    Only the tests that fabricate a listing need this; the real listing is whatever git
    prints. Neither spelling is translated here - ``tracked_paths`` owns that, which is
    exactly what the injections exercise.
    """
    return (Path(kb_audit.DEFAULT_KB_ROOT) / key).as_posix()


def _demanded_missing(entries: Sequence[str], tracked: set[str]) -> list[str]:
    """Demanded paths with no committed entry: tracked, in scope, NOT archived.

    *tracked* arrives already narrowed to the KB root by ``tracked_paths``; two questions
    are left, and neither is answered here. SCOPE is ``RATCHET.is_measured`` - the
    predicate ``scan`` filters its measured population with - and the archive exclusion is
    the ratchet's OWN ``RATCHET._is_archived``, the predicate ``record`` gives an oversized
    ``_archive/`` file no ceiling and no refusal entry by. Demanding an entry for the
    latter would demand something ``--ratchet-record`` structurally cannot produce, so
    archived files are not demanded. No list of excused names lives in this file: an
    exemption the guard invents for itself is one the ratchet does not honour.
    """
    known = set(entries)
    return [
        rel for rel in sorted(tracked)
        if RATCHET.is_measured(rel) and not RATCHET._is_archived(rel) and rel not in known
    ]


def _assert_scoped_tracked_subset_of_entries(entries: Sequence[str], tracked: set[str]) -> None:
    """Fail unless every tracked, in-scope, NON-archived file carries a committed entry."""
    missing = _demanded_missing(entries, tracked)
    if not missing:
        return
    shown = missing[:LIST_LIMIT]
    measured = ", ".join(RATCHET.MEASURED_SUFFIXES)
    pytest.fail(
        f"{len(missing)} of the {len(tracked)} tracked paths under {KB_ROOT.as_posix()} are "
        f"demanded by this guard and have NO entry in {BASELINE_PATH.as_posix()}; the first "
        f"{len(shown)}:\n  "
        + "\n  ".join(shown)
        + "\n\nThe DEMANDED SET is exactly what the ratchet can freeze: a tracked file that is "
        f"in scope ({measured}) AND not archived. Scope is "
        "tools.kb_size_ratchet.is_measured, the same predicate scan filters with, so a "
        ".gitkeep placeholder (no suffix) and a .manifest.json sidecar (.json) are outside "
        "it. ARCHIVES ARE EXCLUDED by tools.kb_size_ratchet._is_archived because the ratchet "
        "admits an archived file only BY NAME: record() gives an oversized _archive/ file NO "
        "ceiling and no refusal entry either, so it acquires a ceiling only when a human "
        "blesses that exact path (--ratchet-bless <path>) after judging it. Demanding an "
        "entry for such a file would demand what --ratchet-record cannot produce, so an "
        "_archive/ file with no entry is not a hole and is not reported here. A tracked "
        "document with no entry that IS demanded is unguarded in every clone, and a guard "
        "that only looks the other way cannot tell a complete baseline from one that "
        "entries were dropped out of.\n"
        "Fix a missing NON-archived scoped document by recording the committed half on a "
        "checkout where git is on PATH: python3 scripts/kb_audit.py --ratchet-record. If a "
        "file listed above genuinely does not belong in the KB, move it under "
        "<kb-root>/_archive/ - that is what takes it out of the demanded set. Do not reach "
        "for --ratchet-bless to silence this guard: blessing freezes a ceiling for an "
        "archived file deliberately and is not how a missing entry is satisfied."
    )


def test_committed_baseline_names_only_tracked_kb_documents() -> None:
    """No entry in the committed baseline may name a KB document git does not track."""
    entries = _committed_entries()
    tracked = _tracked_keys(_tracked_listing(REPO_ROOT), "git")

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


def test_every_scoped_tracked_kb_document_has_a_committed_entry() -> None:
    """The CONVERSE: a tracked document the ratchet measures may not be missing its ceiling.

    The test above asks whether an entry has a tracked document; this asks whether a
    tracked document has an entry. Only both directions together say that the committed
    half IS the measured population.
    """
    entries = _committed_entries()
    _assert_scoped_tracked_subset_of_entries(
        entries, _tracked_keys(_tracked_listing(REPO_ROOT), "git")
    )


def test_a_scoped_tracked_path_missing_from_the_committed_half_fails() -> None:
    """Injection: a listing carrying an extra in-scope tracked path must FAIL, by name.

    The converse direction is only a guard if it can fire, and waiting for the real tree
    to grow a hole would leave that untested. ``pytest.fail`` raises
    ``pytest.fail.Exception`` (``Failed``, a BaseException), which is why it is caught
    explicitly. Nothing below reads git: the listing goes in through the seam
    ``tracked_paths`` already takes.
    """
    entries = _committed_entries()
    injected = [_repo_relative(rel) for rel in entries]
    injected.append(_repo_relative("project/UNRECORDED.md"))
    with pytest.raises(pytest.fail.Exception, match=r"project/UNRECORDED\.md"):
        _assert_scoped_tracked_subset_of_entries(
            entries, _tracked_keys(injected, "the injected list")
        )


def test_a_tracked_in_scope_archived_path_needing_no_entry_is_excluded() -> None:
    """Injection: a tracked, in-scope, ARCHIVED document may be unrecorded - by the rule.

    This is the mirror of the injection above, and the guard needs it: demanding an entry
    for ``_archive/`` would demand something the ratchet cannot produce, because
    ``record`` gives an oversized archived file neither a ceiling nor a refusal entry. The
    path below ends in ``.md``, so it is in scope by suffix - the exclusion can therefore
    only come from ``_is_archived`` - and both predicates are asserted before the pass, so
    a coincidence between two sets cannot be mistaken for the rule.
    """
    archived = "_archive/personal/OLD_2026-01-01.md"
    entries = _committed_entries()
    injected = [_repo_relative(rel) for rel in entries]
    injected.append(_repo_relative(archived))
    tracked = _tracked_keys(injected, "the injected list")

    assert archived in tracked, (
        f"{archived} did not survive ``tracked_paths`` as a KB-root-relative key, so this "
        "test would pass without the archive rule being exercised at all"
    )
    assert RATCHET.is_measured(archived) is True, (
        f"{archived} is not in the ratchet's scope, so its exclusion would prove nothing "
        "about archives - the point of this test is that archives are excluded ON TOP of scope"
    )
    assert RATCHET._is_archived(archived) is True, (
        f"{archived} is not archived according to the ratchet, so the guard could not be "
        "excluding it by that rule"
    )
    assert archived not in set(entries), (
        f"{archived} is already named in {BASELINE_PATH.as_posix()}, so its absence from the "
        "demanded set would say nothing about the archive rule"
    )

    assert archived not in _demanded_missing(entries, tracked), (
        f"{archived} is tracked, in scope and unrecorded, yet the guard demands an entry for "
        "it: the archive exclusion is not reaching the demanded set"
    )
    # ...and the assertion the readers of this file actually rely on: no failure raised.
    _assert_scoped_tracked_subset_of_entries(entries, tracked)


def test_a_listing_that_matches_the_committed_half_passes() -> None:
    """Injection: a listing whose in-scope paths are all covered must PASS.

    It deliberately carries tracked paths the committed half does not name - a ``.gitkeep``
    and a ``.manifest.json`` sidecar - so the pass proves the SCOPE excludes them, rather
    than the two collections happening to be identical.
    """
    entries = _committed_entries()
    injected = [_repo_relative(rel) for rel in entries]
    injected += [
        _repo_relative("project/.gitkeep"),
        _repo_relative("_archive/personal/PLACEHOLDER.manifest.json"),
    ]
    _assert_scoped_tracked_subset_of_entries(
        entries, _tracked_keys(injected, "the injected list")
    )

