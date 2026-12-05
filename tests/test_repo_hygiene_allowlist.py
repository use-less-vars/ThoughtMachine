"""Guard for scripts/check_repo_hygiene.py.

The script answers one question - may this untracked path be ignored, or does a
human have to decide? - and every rule in it was chosen because the naive answer
was wrong: a registered worktree is not scratch, ``.thoughtmachine/pr/`` is a
drop-box while ``.thoughtmachine/pr-f2a-body.md`` is an unclaimed file, and a
directory that merely *contains* scratch is not itself scratch. A wrong answer
here silently reaps somebody's work, so each rule needs a test that goes red
when the rule breaks.

What is NOT tested here is the report: age, size and grouping are presentation.
What is tested is the classifier, the four class constants, the summary counts,
the git-unavailable exit path, and the ``.gitignore`` families the script relies
on being ignored in the first place.

Dependency-free beyond pytest itself: no docker, no network, no vault, no git.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "check_repo_hygiene.py"


def _load_script():
    """Import scripts/check_repo_hygiene.py by path ('scripts' is no package)."""
    spec = importlib.util.spec_from_file_location("check_repo_hygiene_under_test", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None, f"cannot load {SCRIPT_PATH}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


HYGIENE = _load_script()

#: One registered worker worktree, as ``git worktree list`` would report it.
WORKTREES = {".worktrees/foo"}


def _classify(rel_posix):
    return HYGIENE.classify_path(
        rel_posix,
        worktree_rels=WORKTREES,
        scratch_patterns=HYGIENE.SCRATCH_PATTERNS,
    )


def test_registered_worktree_is_live_not_scratch():
    # Another seat's checkout. Untracked, but nobody's leavings.
    assert _classify(".worktrees/foo") == HYGIENE.LIVE_WORKTREE
    assert _classify(".worktrees/foo/tests/x.py") == HYGIENE.LIVE_WORKTREE


def test_scratch_families_are_dead_scratch():
    assert _classify(".tmp-wt-jsr/tests/x.py") == HYGIENE.DEAD_SCRATCH
    assert _classify(".tmp-pytest/out.txt") == HYGIENE.DEAD_SCRATCH
    assert _classify(".tm-kb536/a.md") == HYGIENE.DEAD_SCRATCH
    assert _classify("node_modules/x/y.js") == HYGIENE.DEAD_SCRATCH


def test_allowed_dropbox_is_allowed():
    assert _classify(".thoughtmachine/pr/foo.md") == HYGIENE.ALLOWED


def test_unclaimed_artifacts_need_a_human():
    # A PR body OUTSIDE the drop-box directory: the file is not in .thoughtmachine/pr/.
    assert _classify(".thoughtmachine/pr-f2a-body.md") == HYGIENE.UNOWNED_ARTIFACT
    assert _classify("docs/new-doc.md") == HYGIENE.UNOWNED_ARTIFACT
    assert _classify("tools/foo.py") == HYGIENE.UNOWNED_ARTIFACT


def test_class_constants_are_distinct():
    names = [HYGIENE.ALLOWED, HYGIENE.LIVE_WORKTREE, HYGIENE.DEAD_SCRATCH, HYGIENE.UNOWNED_ARTIFACT]
    assert len(set(names)) == 4
    assert set(HYGIENE.CLASSES) == set(names)


def test_summarise_counts_every_class():
    counts = HYGIENE.summarise(
        [HYGIENE.DEAD_SCRATCH, HYGIENE.DEAD_SCRATCH, HYGIENE.UNOWNED_ARTIFACT]
    )
    assert counts == {
        HYGIENE.LIVE_WORKTREE: 0,
        HYGIENE.DEAD_SCRATCH: 2,
        HYGIENE.ALLOWED: 0,
        HYGIENE.UNOWNED_ARTIFACT: 1,
    }


def test_gitignore_covers_the_scratch_families():
    """The script can only classify what git reports as untracked.

    If a family is not ignored, every seat's scratch shows up as untracked work
    and the classifier has to re-litigate it on every run.
    """
    lines = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    for entry in (
        ".tmp-pytest/",
        ".tmp-vitest/",
        ".tmp-wt-*/",
        ".tm-kb*/",
        ".thoughtmachine/pr-*.md",
    ):
        assert entry in lines, f"{entry} missing from {REPO_ROOT / '.gitignore'}"


def test_no_git_means_exit_2_and_says_so(tmp_path):
    """A directory git cannot answer for is not clean - it is unknown."""
    done = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--root", str(tmp_path), "--json"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    assert done.returncode == 2
    assert "git unavailable, classification skipped" in done.stdout.decode()


# --- anchors and collapsing --------------------------------------------------
#
# ``git status -uall`` lists every FILE inside an untracked directory, so the raw
# entry list for this repo is one line per file inside ~40 worktrees. The anchor
# is what a human acts on, and it is what these tests pin.


def _entries(paths):
    """``classify_entry`` plus the path itself - exactly what ``main`` feeds to ``collapse``."""
    entries = []
    for rel in paths:
        cls, anchor = HYGIENE.classify_entry(
            rel, worktree_rels=WORKTREES, scratch_patterns=HYGIENE.SCRATCH_PATTERNS
        )
        entries.append((cls, anchor, rel))
    return entries


def test_classify_entry_anchors():
    # A worktree anchors on the worktree itself, never on a file inside it.
    assert _entries([".worktrees/foo/tests/x.py"])[0][:2] == (
        HYGIENE.LIVE_WORKTREE,
        ".worktrees/foo",
    )
    # Scratch anchors on the FIRST component that matched the pattern.
    assert _entries([".tmp-wt-jsr/tests/x.py"])[0][:2] == (
        HYGIENE.DEAD_SCRATCH,
        ".tmp-wt-jsr",
    )
    assert _entries([".tmp-pytest/a/b/out.txt"])[0][:2] == (
        HYGIENE.DEAD_SCRATCH,
        ".tmp-pytest",
    )
    # A drop-box file and an unclaimed file anchor on themselves: each is a decision.
    assert _entries([".thoughtmachine/pr/foo.md"])[0][:2] == (
        HYGIENE.ALLOWED,
        ".thoughtmachine/pr/foo.md",
    )
    assert _entries([".thoughtmachine/pr-f2a-body.md"])[0][:2] == (
        HYGIENE.UNOWNED_ARTIFACT,
        ".thoughtmachine/pr-f2a-body.md",
    )


def test_collapse_folds_a_worktree_to_one_record():
    paths = [".tmp-wt-f1/a.py", ".tmp-wt-f1/tests/b.py", ".tmp-wt-f1/deep/c/d.py"]
    records = HYGIENE.collapse(_entries(paths))
    assert len(records) == 1
    cls, anchor, rels = records[0]
    assert (cls, anchor) == (HYGIENE.DEAD_SCRATCH, ".tmp-wt-f1")
    assert len(rels) == 3


def test_collapse_folds_one_scratch_directory_to_one_record():
    records = HYGIENE.collapse(_entries([".tmp-pytest/a", ".tmp-pytest/b"]))
    assert len(records) == 1
    assert len(records[0][2]) == 2


def test_collapse_never_folds_unowned_files_together():
    # A directory of unclaimed files is N decisions, not one.
    records = HYGIENE.collapse(_entries(["docs/a.md", "docs/b.md"]))
    assert len(records) == 2
    assert [rels for _cls, _anchor, rels in records] == [["docs/a.md"], ["docs/b.md"]]


def test_summary_counts_paths_not_anchors():
    entries = _entries([".tmp-wt-f1/a.py", ".tmp-wt-f1/b.py", ".tmp-wt-f1/c.py"])
    assert len(HYGIENE.collapse(entries)) == 1
    counts = HYGIENE.summarise(cls for cls, _anchor, _rel in entries)
    assert counts[HYGIENE.DEAD_SCRATCH] == 3

