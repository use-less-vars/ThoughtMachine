"""Guard for scripts/check_repo_hygiene.py.

The script answers one question - may this untracked path be ignored, or does a
human have to decide? - and every rule in it was chosen because the naive answer
was wrong: a registered worktree is not scratch, ``.thoughtmachine/pr/`` is a
drop-box while ``.thoughtmachine/pr-f2a-body.md`` is an unclaimed file, and a
directory that merely *contains* scratch is not itself scratch. A wrong answer
here silently reaps somebody's work, so each rule needs a test that goes red
when the rule breaks.

What is NOT tested here is the report's arithmetic: age, size and grouping are
presentation. What is tested is the classifier, the class constants, the summary
counts, the worktree verdicts the FILESYSTEM decides, the namespace
reconciliation between git's listing and this checkout, the git-unavailable exit
path, and the ``.gitignore`` families the script relies on being ignored in the
first place.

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
    names = [
        HYGIENE.ALLOWED,
        HYGIENE.LIVE_WORKTREE,
        HYGIENE.ORPHANED_WORKTREE,
        HYGIENE.UNKNOWN_WORKTREE,
        HYGIENE.DEAD_SCRATCH,
        HYGIENE.UNOWNED_ARTIFACT,
    ]
    assert len(set(names)) == 6
    assert set(HYGIENE.CLASSES) == set(names)


def test_summarise_counts_every_class():
    counts = HYGIENE.summarise(
        [HYGIENE.DEAD_SCRATCH, HYGIENE.DEAD_SCRATCH, HYGIENE.UNOWNED_ARTIFACT]
    )
    assert counts == {
        HYGIENE.LIVE_WORKTREE: 0,
        HYGIENE.ORPHANED_WORKTREE: 0,
        HYGIENE.UNKNOWN_WORKTREE: 0,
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


# --- foreign worktrees: an admin dir in a DIFFERENT clone --------------------
#
# A top-level ``.tmp-wt-*/`` is scratch by NAME, and ``git worktree list`` here
# cannot correct that for a worktree of another clone - its admin dir lives in
# that clone's .git, so this repo's git never mentions it. Calling it
# dead-scratch is how somebody's uncommitted work gets ``rm -rf``'d.

FOREIGN_GITDIR = "/home/somebody/OtherClone/.git/worktrees/-tmp-wt-f1"


def _canon(posix):
    """The one spelling of a path, via the SAME helper the script compares with.

    macOS names a single directory twice: ``/home`` is a symlink to
    ``/System/Volumes/Data/home``, and pytest's temp root sits under a similar
    alias. The literal above is written the short way; the script reports the
    canonical one. Comparing canonical forms keeps these tests about the verdict
    instead of about which spelling of the same file showed up.
    """
    return HYGIENE._canon(posix).as_posix()


def _linked_worktree(parent, name, gitdir_target):
    """A directory whose ``.git`` is a FILE, as a linked worktree has."""
    entry = parent / name
    entry.mkdir()
    (entry / ".git").write_text(f"gitdir: {gitdir_target}\n", encoding="utf-8")
    return entry


def test_gitdir_outside_this_repo_is_a_foreign_target(tmp_path):
    repo_git = tmp_path / "repo" / ".git"
    repo_git.mkdir(parents=True)
    entry = _linked_worktree(tmp_path, ".tmp-wt-f1", FOREIGN_GITDIR)
    assert HYGIENE.foreign_worktree_target(entry, repo_git) == _canon(FOREIGN_GITDIR)


def test_two_spellings_of_one_path_are_the_same_path(tmp_path):
    """The macOS layout, simulated on Linux: ``alias -> real`` is ONE directory.

    macOS's root is synthetic - ``/home`` is a symlink to
    ``/System/Volumes/Data/home`` - so one file has two legal spellings. This is
    the case that went red on the macOS runner and stayed green on Linux: a bare
    string compare of those spellings calls one file two different paths. The
    comparison must canonicalise, and must still tell two DIFFERENT files apart.
    """
    real = tmp_path / "real"
    real.mkdir()
    (real / "x").write_text("", encoding="utf-8")
    (real / "y").write_text("", encoding="utf-8")
    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)

    # The raw spellings differ: this is the bare-string compare that broke.
    assert (alias / "x").as_posix() != (real / "x").as_posix()
    # Canonicalised through the script's own helper, they are the same path.
    assert _canon(alias / "x") == _canon(real / "x")
    # Discrimination survives: a genuinely different file is still different.
    assert _canon(real / "x") != _canon(real / "y")
    assert _canon(alias / "x") != _canon(real / "y")

    # And the verdict built on it: an admin dir reached through the alias is
    # THIS repo's, so the entry is not foreign - the same trap as above, one
    # level up.
    admin = alias / "repo" / ".git" / "worktrees" / "foo"
    admin.mkdir(parents=True)
    entry = _linked_worktree(tmp_path, ".tmp-wt-aliased", admin)
    assert HYGIENE.foreign_worktree_target(entry, real / "repo" / ".git") is None


def test_gitdir_inside_this_repo_is_ours(tmp_path):
    repo_git = tmp_path / "repo" / ".git"
    ours = repo_git / "worktrees" / "foo"
    ours.mkdir(parents=True)
    entry = _linked_worktree(tmp_path, ".worktrees-foo", ours)
    assert HYGIENE.foreign_worktree_target(entry, repo_git) is None


def test_directory_without_dot_git_is_not_foreign(tmp_path):
    entry = tmp_path / ".tmp-pytest"
    entry.mkdir()
    assert HYGIENE.foreign_worktree_target(entry, tmp_path / "repo" / ".git") is None


def test_nested_clone_is_not_scratch(tmp_path):
    # ``<entry>/.git`` as a DIRECTORY: a nested clone, never dead scratch.
    entry = tmp_path / ".tmp-wt-jsr"
    (entry / ".git").mkdir(parents=True)
    assert HYGIENE.foreign_worktree_target(entry, tmp_path / "repo" / ".git") == entry.as_posix()


def test_foreign_worktree_dirs_are_collected_by_top_level_component(tmp_path):
    repo_git = tmp_path / "repo" / ".git"
    repo_git.mkdir(parents=True)
    _linked_worktree(tmp_path, ".tmp-wt-f1", FOREIGN_GITDIR)
    plain = tmp_path / ".tmp-pytest"
    plain.mkdir()
    found = HYGIENE.find_foreign_worktrees(
        tmp_path, [".tmp-wt-f1/tests/x.py", ".tmp-wt-f1/.git", ".tmp-pytest/a.log"], repo_git
    )
    assert found == {".tmp-wt-f1": _canon(FOREIGN_GITDIR)}


def test_report_says_foreign_worktrees_prune_elsewhere(tmp_path):
    record = HYGIENE.Record(
        HYGIENE.LIVE_WORKTREE, ".tmp-wt-f1", [".tmp-wt-f1/.git"], 0.5, 10, False, FOREIGN_GITDIR
    )
    counts = {name: (1 if name == HYGIENE.LIVE_WORKTREE else 0) for name in HYGIENE.CLASSES}
    text = HYGIENE.render_text([record], counts)
    assert f"[foreign: {FOREIGN_GITDIR}]" in text
    assert "1 foreign worktree(s)" in text
    assert "prune" in text


def test_summary_counts_paths_not_anchors():
    entries = _entries([".tmp-wt-f1/a.py", ".tmp-wt-f1/b.py", ".tmp-wt-f1/c.py"])
    assert len(HYGIENE.collapse(entries)) == 1
    counts = HYGIENE.summarise(cls for cls, _anchor, _rel in entries)
    assert counts[HYGIENE.DEAD_SCRATCH] == 3


# --- worktree-ness is read off the FILESYSTEM --------------------------------
#
# The bug these pin. ``collect`` used to skip (``continue``) a ``git worktree
# list`` line whose path did not resolve under the root, so that worktree never
# entered the worktree set - and the scratch-by-NAME rule then labelled it
# dead-scratch, i.e. "safe to reap". A directory that is a real checkout is never
# scratch, whether the listing never mentions it, names it in another namespace,
# or names admin data that is gone.


def _orphaned_worktree(root, name=".tmp-wt-orphan", target="/gone/admin/wt"):
    """A linked worktree whose ``.git`` names an admin dir that does not exist."""
    (root / ".git").mkdir(exist_ok=True)
    entry = _linked_worktree(root, name, target)
    (entry / "tests").mkdir()
    (entry / "tests" / "x.py").write_text("the only copy\n", encoding="utf-8")
    return entry


def test_orphaned_worktree_is_reported_as_orphaned_not_scratch(tmp_path):
    _orphaned_worktree(tmp_path)
    untracked = [".tmp-wt-orphan/.git", ".tmp-wt-orphan/tests/x.py"]

    entries, facts = HYGIENE.classify_untracked(tmp_path, untracked, set(), tmp_path / ".git")
    counts = HYGIENE.summarise(cls for cls, _anchor, _rel in entries)
    assert counts[HYGIENE.ORPHANED_WORKTREE] == 2
    assert counts[HYGIENE.DEAD_SCRATCH] == 0

    records = HYGIENE.build_records(tmp_path, HYGIENE.collapse(entries), facts)
    assert [record.cls for record in records] == [HYGIENE.ORPHANED_WORKTREE]
    assert records[0].anchor == ".tmp-wt-orphan"
    assert "/gone/admin/wt" in records[0].note

    text = HYGIENE.render_text(records, counts)
    assert "orphaned-worktree (" in text
    assert "dead-scratch (" not in text  # no scratch GROUP; the tally's "=0" is not one
    assert "salvage" in text


def test_filesystem_wins_over_bookkeeping(tmp_path):
    """A worktree git never lists is still a worktree: the directory is the fact."""
    repo_git = tmp_path / ".git"
    admin = repo_git / "worktrees" / "x"
    admin.mkdir(parents=True)
    entry = _linked_worktree(tmp_path, ".tmp-wt-unlisted", admin)
    (entry / "tests").mkdir()
    (entry / "tests" / "x.py").write_text("", encoding="utf-8")

    untracked = [".tmp-wt-unlisted/tests/x.py"]
    entries, facts = HYGIENE.classify_untracked(tmp_path, untracked, set(), repo_git)
    assert entries[0][:2] == (HYGIENE.LIVE_WORKTREE, ".tmp-wt-unlisted")
    # Its admin dir is inside THIS clone's .git, so nobody else owns it.
    assert facts[".tmp-wt-unlisted"].foreign_target is None


def test_collect_records_and_recovers_namespace_mismatches(tmp_path, monkeypatch):
    (tmp_path / ".worktrees").mkdir()
    _linked_worktree(tmp_path / ".worktrees", "foo", FOREIGN_GITDIR)

    def fake_git(root_arg, args):
        if args[0] == "status":
            return "?? .worktrees/foo/a.py\0"
        if args[0] == "worktree":
            return "worktree /workspace/.worktrees/foo\n\nworktree /srv/elsewhere/wt"
        raise AssertionError(f"unexpected git call: {args!r}")

    monkeypatch.setattr(HYGIENE, "_git", fake_git)
    collected = HYGIENE.collect(tmp_path)

    assert collected.untracked == [".worktrees/foo/a.py"]
    assert ".worktrees/foo" in collected.worktrees
    assert [m.listed for m in collected.mismatches] == [
        "/workspace/.worktrees/foo",
        "/srv/elsewhere/wt",
    ]
    # Recovered from its tail: the worktree stays in the worktree set here.
    assert collected.mismatches[0].path == ".worktrees/foo"
    # Nothing in this checkout matches that tail - reported as "no path", never
    # dropped, and never handed to the scratch patterns.
    assert collected.mismatches[1].path is None
    assert collected.mismatches[1].root == tmp_path.as_posix()


def test_report_prints_every_namespace_mismatch(tmp_path):
    recovered = HYGIENE.NamespaceMismatch(
        "/workspace/.worktrees/foo",
        tmp_path.as_posix(),
        ".worktrees/foo",
        "git listed it but it does not resolve under this root",
    )
    nowhere = HYGIENE.NamespaceMismatch(
        "/srv/elsewhere/wt",
        tmp_path.as_posix(),
        None,
        "git listed it but it does not resolve under this root",
    )
    counts = {name: 0 for name in HYGIENE.CLASSES}
    text = HYGIENE.render_text([], counts, [recovered, nowhere])
    assert "/workspace/.worktrees/foo" in text
    assert "/srv/elsewhere/wt" in text
    assert ".worktrees/foo" in text
    assert "unknown worktree" in text
    assert text.count("namespace mismatch") == 2


def test_the_silent_scratch_demotion_is_gone(tmp_path):
    _orphaned_worktree(tmp_path)
    rel = ".tmp-wt-orphan/tests/x.py"

    # The old data path: the unresolvable listing line was dropped, so the worktree
    # set stayed empty and the scratch-by-NAME rule fired. This is the bug.
    assert (
        HYGIENE.classify_path(
            rel, worktree_rels=set(), scratch_patterns=HYGIENE.SCRATCH_PATTERNS
        )
        == HYGIENE.DEAD_SCRATCH
    )
    # The fix: the filesystem says worktree, so no scratch rule may claim it.
    entries, _facts = HYGIENE.classify_untracked(tmp_path, [rel], set(), tmp_path / ".git")
    assert entries[0][0] == HYGIENE.ORPHANED_WORKTREE


def test_unreadable_dot_git_is_unknown_worktree_with_a_reason(tmp_path):
    (tmp_path / ".git").mkdir()
    entry = tmp_path / ".tmp-wt-broken"
    entry.mkdir()
    (entry / ".git").write_text("this names no gitdir\n", encoding="utf-8")
    (entry / "x.py").write_text("", encoding="utf-8")

    untracked = [".tmp-wt-broken/x.py"]
    entries, facts = HYGIENE.classify_untracked(tmp_path, untracked, set(), tmp_path / ".git")
    assert entries[0][0] == HYGIENE.UNKNOWN_WORKTREE

    records = HYGIENE.build_records(tmp_path, HYGIENE.collapse(entries), facts)
    counts = HYGIENE.summarise(cls for cls, _anchor, _rel in entries)
    text = HYGIENE.render_text(records, counts)
    assert "unknown-worktree (" in text
    assert "[reason: " in text


def test_payload_carries_the_reason_and_the_mismatches(tmp_path):
    record = HYGIENE.Record(
        HYGIENE.ORPHANED_WORKTREE,
        ".tmp-wt-orphan",
        [".tmp-wt-orphan/.git"],
        0.5,
        10,
        False,
        None,
        ".git names a target that no longer exists: /gone/admin/wt",
    )
    mismatch = HYGIENE.NamespaceMismatch(
        "/workspace/.worktrees/foo",
        tmp_path.as_posix(),
        ".worktrees/foo",
        "git listed it but it does not resolve under this root",
    )
    counts = {name: 0 for name in HYGIENE.CLASSES}
    counts[HYGIENE.ORPHANED_WORKTREE] = 1

    payload = HYGIENE.build_payload(tmp_path, [record], counts, [mismatch])
    item = payload["classes"][HYGIENE.ORPHANED_WORKTREE][0]
    assert "/gone/admin/wt" in item["reason"]
    assert payload["namespace_mismatches"] == [
        {
            "listed": "/workspace/.worktrees/foo",
            "root": tmp_path.as_posix(),
            "path": ".worktrees/foo",
            "reason": "git listed it but it does not resolve under this root",
        }
    ]
    assert payload["counts"][HYGIENE.DEAD_SCRATCH] == 0

