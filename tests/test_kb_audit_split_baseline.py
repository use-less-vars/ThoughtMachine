"""Guard for the TWO-HALF baseline in scripts/kb_audit.py: read, and split.

The ratchet's baseline used to be one committed file measuring a KB that is mostly
gitignored, so a clone inherited ceilings for documents it never received while the
documents it DOES receive went unguarded. The fix is custody: the TRACKED half holds
ceilings for what ``git ls-files`` reports, this checkout's LOCAL half
(``<kb-root>/../kb_size_baseline.local.json``) holds the rest.

Every rule here was chosen because the naive alternative lies in a specific way:

* an ABSENT local half is silent - a fresh clone has none, and it must report
  exactly what it reported before the split existed;
* an UNREADABLE local half is a named warning, not a crash: corrupt bookkeeping
  must not turn a report into a traceback, and what it costs (those ceilings are
  unmeasured this run) is said out loud;
* READING takes the UNION, so a locally frozen ceiling guards as hard as a
  committed one, and a path frozen in BOTH is a ``conflict`` advisory whose effect
  is ``min()`` - tighter, never lost;
* the SPLIT fails closed with NOTHING written when trackedness cannot be
  determined, because routing a committed document's ceiling into the local half
  ships a baseline that guards nothing in any clone, and there is no undo;
* an EMPTY ``--assume-tracked-paths`` list is refused for the same reason git's
  empty listing is: "nothing is tracked" and "wrong list" look identical;
* RECORDING routes too, and it is the only moment the question is open: a NEW
  path's ceiling joins the half that owns it (``_routed_record``), while an
  existing one is moved by the SPLIT and never re-routed. A re-record that adopts
  nothing must consult no lister at all, and one where GIT cannot answer the
  question DEFERS the split and records the new path in the tracked half, saying
  so - a list a HUMAN supplied and that cannot be used still writes NEITHER half,
  because there the answer exists and this run failed to read it - see the
  recording section at the foot of this file.

Dependency-free beyond pytest itself: no docker, no network, no vault, and no git -
the tracked population is named by a list, never asked of a subprocess.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "kb_audit.py"


def _load_script():
    """Import scripts/kb_audit.py by path ('scripts' is no package)."""
    spec = importlib.util.spec_from_file_location("kb_audit_under_test", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None, f"cannot load {SCRIPT_PATH}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


RATCHET = _load_script()


# --- helpers --------------------------------------------------------------


def _write(kb_root: Path, rel: str, text: str) -> Path:
    path = kb_root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _body(size: int) -> str:
    return "x" * size


def _baseline(files: dict, free_bytes: int = 1024) -> dict:
    """The TRACKED half in the shape ``report_size_ratchet`` receives it."""
    return {"version": 1, "note": "frozen ceilings", "free_bytes": free_bytes, "files": files}


def _baseline_text(files: dict, free_bytes: int = 1024, note: str = "frozen ceilings",
                   recorded_at: str = "2026-01-01T00:00:00+00:00") -> str:
    """The baseline FILE text: spec shape, sorted keys, trailing newline."""
    return json.dumps({"version": 1, "recorded_at": recorded_at, "free_bytes": free_bytes,
                       "note": note, "files": files}, indent=2, sort_keys=True) + "\n"


def _local_path(kb_root: Path) -> Path:
    """The LOCAL half's path, resolved the way the module resolves it."""
    return RATCHET.kb_size_ratchet.local_baseline_path(kb_root)


def _split_argv(kb_root: Path, baseline_path: Path, list_path: Path) -> list[str]:
    return ["--kb-root", str(kb_root), "--baseline", str(baseline_path),
            "--split-baseline", "--assume-tracked-paths", str(list_path)]


# --- reading: the local half ----------------------------------------------


def test_absent_local_half_is_silent_and_changes_nothing(tmp_path):
    kb_root = tmp_path / "kb"
    _write(kb_root, "personal/lessons.md", _body(160))
    tracked = _baseline({"personal/lessons.md": 100})

    # Absent is the ordinary case, and it is not a warning: a fresh clone has none.
    assert RATCHET.load_local_baseline(kb_root) == (None, [])

    # ...and a report with no local half is byte-for-byte the pre-split report.
    without = RATCHET.report_size_ratchet(kb_root, tracked)
    payload, warnings = RATCHET.load_local_baseline(kb_root)
    assert (payload, warnings) == (None, [])
    with_local = RATCHET.report_size_ratchet(kb_root, tracked, None, payload)
    assert with_local == without
    assert without["count"] == 1


def test_report_takes_the_union_and_a_path_in_both_halves_is_a_conflict(tmp_path):
    kb_root = tmp_path / "kb"
    _write(kb_root, "personal/locally-frozen.md", _body(60))
    _write(kb_root, "personal/both.md", _body(50))
    tracked = _baseline({"personal/both.md": 200})
    local = {"version": 1, "files": {"personal/locally-frozen.md": 40, "personal/both.md": 100}}

    # Without the local half the locally frozen file is merely unbaselined and free.
    assert RATCHET.report_size_ratchet(kb_root, tracked)["count"] == 0

    result = RATCHET.report_size_ratchet(kb_root, tracked, None, local)
    assert result["count"] == 1
    assert result["files"][0]["path"] == "personal/locally-frozen.md"
    assert result["files"][0]["ceiling"] == 40

    # Frozen in BOTH halves: an advisory, and the TIGHTER number is the one reported.
    conflicts = [item for item in result["advisories"] if item["kind"] == "conflict"]
    assert [item["path"] for item in conflicts] == ["personal/both.md"]
    assert "tracked says 200 bytes" in conflicts[0]["message"]
    assert "local says 100" in conflicts[0]["message"]
    assert "100-byte ceiling" in conflicts[0]["message"]


def test_local_half_that_is_not_utf8_is_a_named_warning(tmp_path):
    kb_root = tmp_path / "kb"
    kb_root.mkdir()
    _local_path(kb_root).write_bytes(b"\xff\xfe\x00\x00broken")

    payload, warnings = RATCHET.load_local_baseline(kb_root)

    assert payload is None
    assert len(warnings) == 1
    assert "not valid UTF-8" in warnings[0]


def test_a_malformed_local_half_warns_and_the_audit_still_runs(tmp_path, capsys):
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/kept.md", _body(10))
    baseline_path = tmp_path / "kb_size_baseline.json"
    baseline_path.write_text(_baseline_text({"project/kept.md": 10}), encoding="utf-8")
    _local_path(kb_root).write_text("{not json", encoding="utf-8")

    rc = RATCHET.main(["--kb-root", str(kb_root), "--baseline", str(baseline_path)])
    captured = capsys.readouterr()

    # Exit code unchanged by bookkeeping rot, and the loss is stated rather than hidden.
    assert rc == RATCHET.EXIT_CLEAN
    assert "warning:" in captured.err
    assert "malformed JSON" in captured.err


# --- the tracked population: a list, never git ----------------------------


def test_read_tracked_list_strips_skips_and_keeps_both_spellings(tmp_path):
    list_path = tmp_path / "tracked.txt"
    list_path.write_text(
        "# the tracked half, as git prints it\n"
        "\n"
        "  project/a.md  \n"
        "\t.thoughtmachine/knowledge/project/b.md\n"
        "\n",
        encoding="utf-8")

    assert RATCHET.read_tracked_list(list_path) == [
        "project/a.md",
        ".thoughtmachine/knowledge/project/b.md",
    ]


def test_the_listed_lister_normalises_both_spellings(tmp_path):
    kb_root = tmp_path / ".thoughtmachine" / "knowledge"
    items = [".thoughtmachine/knowledge/project/a.md", "project/b.md"]

    keys = RATCHET.kb_size_ratchet.tracked_paths(
        kb_root, lister=RATCHET._listed_paths_lister(items))

    # ONE normalisation point: a repo-root-relative line and a kb-root-relative one
    # describe the same file, so they compare directly with a baseline's keys.
    assert keys == ["project/a.md", "project/b.md"]


def test_an_empty_list_refuses_the_split_and_writes_nothing(tmp_path, capsys):
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/tracked.md", _body(10))
    baseline_path = tmp_path / "kb_size_baseline.json"
    baseline_path.write_text(_baseline_text({"project/tracked.md": 10}), encoding="utf-8")
    list_path = tmp_path / "tracked.txt"
    list_path.write_text("# nothing today\n\n", encoding="utf-8")
    before = baseline_path.read_bytes()

    rc = RATCHET.main(_split_argv(kb_root, baseline_path, list_path))
    captured = capsys.readouterr()

    assert rc != 0
    assert rc == RATCHET.EXIT_INCOMPLETE
    assert baseline_path.read_bytes() == before
    assert not _local_path(kb_root).exists()
    assert "lists no paths" in captured.err


# --- the split ------------------------------------------------------------


def test_split_moves_exactly_the_untracked_entries(tmp_path, capsys):
    kb_root = tmp_path / "kb"
    kb_root.mkdir()
    baseline_path = tmp_path / "kb_size_baseline.json"
    baseline_path.write_text(
        _baseline_text({"project/tracked.md": 10, "personal/private.md": 20}), encoding="utf-8")
    list_path = tmp_path / "tracked.txt"
    list_path.write_text("project/tracked.md\n", encoding="utf-8")

    rc = RATCHET.main(_split_argv(kb_root, baseline_path, list_path))
    captured = capsys.readouterr()

    assert rc == RATCHET.EXIT_CLEAN
    tracked = json.loads(baseline_path.read_text(encoding="utf-8"))
    local = json.loads(_local_path(kb_root).read_text(encoding="utf-8"))
    assert tracked["files"] == {"project/tracked.md": 10}
    assert local["files"] == {"personal/private.md": 20}
    # A split moves ceilings; it does not stamp or restyle the record it was handed.
    assert tracked["note"] == "frozen ceilings"
    assert tracked["recorded_at"] == "2026-01-01T00:00:00+00:00"
    assert tracked["free_bytes"] == 1024
    assert local["version"] == 1

    out = captured.out
    assert "MOVED personal/private.md 20 bytes" in out
    assert "kept 1 entry / 10 bytes" in out
    assert "moved 1 entry / 20 bytes" in out
    assert "2 entries / 30 bytes total" in out
    # The source is named, because a list is not git.
    assert f"the list {list_path.as_posix()}" in out


def test_the_split_measures_trackedness_in_the_tree_that_owns_the_baseline(tmp_path, capsys,
                                                                         monkeypatch):
    """Trackedness is decided in the tree that COMMITS the baseline, never at ``kb_root``.

    ``resolve_kb_root`` anchors ``kb_root`` to the MAIN working tree, so in a linked
    worktree it names a DIFFERENT checkout with its own - in the real repository,
    vestigial - tracked set. Measured there, a baseline of genuinely tracked documents
    keeps a handful and demotes the rest into the gitignored local half, and because
    that wrong listing is not EMPTY the fail-closed guard never fires: a silent wrong
    answer rather than a crash. So the fake ``git ls-files`` answers per TREE, as git
    does, and the split must ask the tree that holds the baseline file.
    """
    repo = tmp_path / "checkbox"                        # owns + commits the baseline
    repo_kb = repo / ".thoughtmachine" / "knowledge"
    repo_kb.mkdir(parents=True)
    baseline_path = repo / "scripts" / "kb_size_baseline.json"
    baseline_path.parent.mkdir(parents=True)
    baseline_path.write_text(
        _baseline_text({"project/kept.md": 10, "project/also-kept.md": 20}), encoding="utf-8")
    other_kb = tmp_path / "main-clone" / ".thoughtmachine" / "knowledge"  # another tree
    other_kb.mkdir(parents=True)

    # One tracked set per work TREE, spelled the way ``git ls-files`` prints it.
    tracked_in_tree = {
        repo: [".thoughtmachine/knowledge/project/kept.md",
               ".thoughtmachine/knowledge/project/also-kept.md"],
        tmp_path / "main-clone": [".thoughtmachine/knowledge/project/unrelated.md"],
    }
    asked: list[Path] = []

    def _ls_files_in_that_tree(cwd):
        """``git ls-files -z --full-name`` in *cwd*: the tree cwd sits in answers."""
        asked.append(Path(cwd))
        return tracked_in_tree[Path(cwd).parent.parent]

    monkeypatch.setattr(RATCHET.kb_size_ratchet, "_run_git_ls_files", _ls_files_in_that_tree)

    rc = RATCHET.main(["--kb-root", str(other_kb), "--baseline", str(baseline_path),
                       "--split-baseline"])
    capsys.readouterr()

    # BOTH documents are tracked where the baseline is committed, so BOTH stay: the
    # other tree's smaller, unrelated set must demote neither of them.
    assert rc == RATCHET.EXIT_CLEAN
    assert json.loads(baseline_path.read_text(encoding="utf-8"))["files"] == {
        "project/kept.md": 10, "project/also-kept.md": 20}
    assert not _local_path(other_kb).exists(), (
        "no ceiling may be demoted on the strength of a different tree's tracked set")
    # ...and the question was asked in the baseline's own tree, not at kb_root.
    assert asked == [repo / RATCHET.DEFAULT_KB_ROOT]


def test_a_second_split_run_has_nothing_to_move_and_writes_nothing(tmp_path, capsys):
    kb_root = tmp_path / "kb"
    kb_root.mkdir()
    baseline_path = tmp_path / "kb_size_baseline.json"
    baseline_path.write_text(
        _baseline_text({"project/tracked.md": 10, "personal/private.md": 20}), encoding="utf-8")
    list_path = tmp_path / "tracked.txt"
    list_path.write_text("project/tracked.md\n", encoding="utf-8")
    argv = _split_argv(kb_root, baseline_path, list_path)

    assert RATCHET.main(argv) == RATCHET.EXIT_CLEAN
    capsys.readouterr()
    tracked_before = baseline_path.read_bytes()
    local_before = _local_path(kb_root).read_bytes()

    assert RATCHET.main(argv) == RATCHET.EXIT_CLEAN
    captured = capsys.readouterr()

    assert "nothing to move" in captured.out
    assert baseline_path.read_bytes() == tracked_before
    assert _local_path(kb_root).read_bytes() == local_before


def test_undeterminable_tracked_population_fails_closed(tmp_path, capsys, monkeypatch):
    kb_root = tmp_path / "kb"
    kb_root.mkdir()
    baseline_path = tmp_path / "kb_size_baseline.json"
    baseline_path.write_text(
        _baseline_text({"project/tracked.md": 10, "personal/private.md": 20}), encoding="utf-8")
    list_path = tmp_path / "tracked.txt"
    list_path.write_text("project/tracked.md\n", encoding="utf-8")
    before = baseline_path.read_bytes()

    def _boom(*args, **kwargs):
        raise RATCHET.kb_size_ratchet.TrackedPathsError("no tracked population here")

    monkeypatch.setattr(RATCHET.kb_size_ratchet, "tracked_paths", _boom)

    rc = RATCHET.main(_split_argv(kb_root, baseline_path, list_path))
    captured = capsys.readouterr()

    # The one wrong answer with no undo: nothing is written, and the run says why.
    assert rc == RATCHET.EXIT_INCOMPLETE
    assert baseline_path.read_bytes() == before
    assert not _local_path(kb_root).exists()
    assert "NOTHING was written" in captured.err


def test_an_unreadable_local_half_fails_closed(tmp_path, capsys):
    kb_root = tmp_path / "kb"
    kb_root.mkdir()
    baseline_path = tmp_path / "kb_size_baseline.json"
    baseline_path.write_text(
        _baseline_text({"project/tracked.md": 10, "personal/private.md": 20}), encoding="utf-8")
    _local_path(kb_root).write_text("{not json", encoding="utf-8")
    list_path = tmp_path / "tracked.txt"
    list_path.write_text("project/tracked.md\n", encoding="utf-8")
    before = baseline_path.read_bytes()
    local_before = _local_path(kb_root).read_bytes()

    rc = RATCHET.main(_split_argv(kb_root, baseline_path, list_path))
    captured = capsys.readouterr()

    # Merging blind could write over a locally tightened ceiling - the one thing the
    # split can do that LOOSENS a guard - so it stops instead.
    assert rc == RATCHET.EXIT_INCOMPLETE
    assert baseline_path.read_bytes() == before
    assert _local_path(kb_root).read_bytes() == local_before
    assert "could not be read" in captured.err


def test_a_path_already_in_the_local_half_keeps_the_tighter_ceiling(tmp_path):
    kb_root = tmp_path / "kb"
    kb_root.mkdir()
    baseline_path = tmp_path / "kb_size_baseline.json"
    baseline_path.write_text(_baseline_text({"project/both.md": 20}), encoding="utf-8")
    _local_path(kb_root).write_text(
        _baseline_text({"project/both.md": 5}, recorded_at="2025-12-01T00:00:00+00:00"),
        encoding="utf-8")
    list_path = tmp_path / "tracked.txt"
    list_path.write_text("project/tracked.md\n", encoding="utf-8")
    local_before = _local_path(kb_root).read_bytes()

    rc = RATCHET.main(_split_argv(kb_root, baseline_path, list_path))

    assert rc == RATCHET.EXIT_CLEAN
    # Bookkeeping may tighten a guard but never loosen one, and an unchanged local
    # file is the only diff a reviewer can trust.
    assert json.loads(_local_path(kb_root).read_text(encoding="utf-8"))["files"] == {
        "project/both.md": 5}
    assert _local_path(kb_root).read_bytes() == local_before
    assert json.loads(baseline_path.read_text(encoding="utf-8"))["files"] == {}


# --- recording: routing a NEW ceiling to the half that owns it ------------
#
# ``record`` refuses to decide WHICH HALF a newly-seen path belongs to, so the
# caller does (``_routed_record``). These are the cases that decision has to get
# right, and the one it must refuse.


def _record_argv(kb_root: Path, baseline_path: Path, list_path: Path | None = None) -> list[str]:
    argv = ["--kb-root", str(kb_root), "--baseline", str(baseline_path),
            "--update-baseline"]
    if list_path is not None:
        argv += ["--assume-tracked-paths", str(list_path)]
    return argv


def test_a_new_untracked_path_is_recorded_in_the_local_half(tmp_path, capsys):
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/tracked.md", _body(10))
    _write(kb_root, "personal/private.md", _body(20))
    baseline_path = tmp_path / "kb_size_baseline.json"
    baseline_path.write_text(_baseline_text({"project/tracked.md": 10}), encoding="utf-8")
    list_path = tmp_path / "tracked.txt"
    list_path.write_text("project/tracked.md\n", encoding="utf-8")

    rc = RATCHET.main(_record_argv(kb_root, baseline_path, list_path))
    captured = capsys.readouterr()

    assert rc == RATCHET.EXIT_CLEAN
    tracked = json.loads(baseline_path.read_text(encoding="utf-8"))
    local = json.loads(_local_path(kb_root).read_text(encoding="utf-8"))
    # A clone never receives personal/private.md, so its ceiling is not committed.
    assert tracked["files"] == {"project/tracked.md": 10}
    assert local["files"] == {"personal/private.md": 20}
    assert "personal/private.md 20 bytes ->" in captured.out
    assert "not tracked by the list" in captured.out
    assert f"wrote {_local_path(kb_root).as_posix()}" in captured.out


def test_a_new_tracked_path_stays_in_the_tracked_half_alone(tmp_path, capsys):
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/tracked.md", _body(10))
    _write(kb_root, "project/newer.md", _body(15))
    baseline_path = tmp_path / "kb_size_baseline.json"
    baseline_path.write_text(_baseline_text({"project/tracked.md": 10}), encoding="utf-8")
    list_path = tmp_path / "tracked.txt"
    list_path.write_text("project/tracked.md\nproject/newer.md\n", encoding="utf-8")

    rc = RATCHET.main(_record_argv(kb_root, baseline_path, list_path))
    captured = capsys.readouterr()

    assert rc == RATCHET.EXIT_CLEAN
    tracked = json.loads(baseline_path.read_text(encoding="utf-8"))
    assert tracked["files"] == {"project/tracked.md": 10, "project/newer.md": 15}
    # Nothing was routed, so the per-checkout file is never even created.
    assert not _local_path(kb_root).exists()
    assert "not tracked by" not in captured.out


def test_a_re_record_with_no_new_path_never_asks_who_is_tracked(tmp_path, capsys, monkeypatch):
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/tracked.md", _body(10))
    baseline_path = tmp_path / "kb_size_baseline.json"
    baseline_path.write_text(_baseline_text({"project/tracked.md": 10}), encoding="utf-8")

    def _boom(*args, **kwargs):
        raise AssertionError("a re-record that adopts nothing must not consult a lister")

    monkeypatch.setattr(RATCHET.kb_size_ratchet, "tracked_paths", _boom)

    rc = RATCHET.main(_record_argv(kb_root, baseline_path))
    captured = capsys.readouterr()

    assert rc == RATCHET.EXIT_CLEAN
    assert json.loads(baseline_path.read_text(encoding="utf-8"))["files"] == {
        "project/tracked.md": 10}
    assert not _local_path(kb_root).exists()
    assert "Traceback" not in captured.err


def test_a_new_path_with_git_unable_to_answer_defers_and_records_it(tmp_path, capsys,
                                                                   monkeypatch):
    """GIT failing DEFERS the split: the new ceiling is recorded, in the tracked half.

    The population is undetermined, so no ceiling can be routed with confidence -
    but unlike a ``--split-baseline`` run (which MOVES existing ceilings and so
    still fails closed), a re-record is NARROW: it was only adding a new file, and
    refusing to do that would make a machine without a usable git unable to record
    anything at all. So the new path goes where new paths have always gone, the
    deferral is printed with what it costs and the check that catches it, and
    NOTHING is routed into the local half on a guess.
    """
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/tracked.md", _body(10))
    _write(kb_root, "personal/private.md", _body(20))
    baseline_path = tmp_path / "kb_size_baseline.json"
    baseline_path.write_text(_baseline_text({"project/tracked.md": 10}), encoding="utf-8")

    def _boom(*args, **kwargs):
        raise RATCHET.kb_size_ratchet.TrackedPathsError("no tracked population here")

    monkeypatch.setattr(RATCHET.kb_size_ratchet, "tracked_paths", _boom)

    rc = RATCHET.main(_record_argv(kb_root, baseline_path))
    captured = capsys.readouterr()

    assert rc == RATCHET.EXIT_CLEAN
    written = json.loads(baseline_path.read_text(encoding="utf-8"))["files"]
    assert written == {"project/tracked.md": 10, "personal/private.md": 20}
    assert not _local_path(kb_root).exists(), (
        "an UNKNOWN population must not route anything into the local half")
    assert "DEFERRED" in captured.err
    assert "personal/private.md" in captured.err
    assert "NOTHING was written" not in captured.err
    assert "test_kb_baseline_tracked_guard.py" in captured.err


def test_a_new_untracked_path_over_the_admission_limit_gains_no_local_entry(tmp_path, capsys):
    kb_root = tmp_path / "kb"
    too_big = RATCHET.kb_size_ratchet.KB_MAX_NEW_FILE_BYTES + 1
    _write(kb_root, "project/tracked.md", _body(10))
    _write(kb_root, "personal/huge.md", _body(too_big))
    baseline_path = tmp_path / "kb_size_baseline.json"
    baseline_path.write_text(_baseline_text({"project/tracked.md": 10}), encoding="utf-8")
    list_path = tmp_path / "tracked.txt"
    list_path.write_text("project/tracked.md\n", encoding="utf-8")

    rc = RATCHET.main(_record_argv(kb_root, baseline_path, list_path))
    captured = capsys.readouterr()

    # A file that gets no ceiling anywhere must not be held unmeasured in the local
    # half either - the refusal is the whole record's, not the tracked half's.
    assert rc == 1
    assert "REFUSED personal/huge.md" in captured.out
    assert not _local_path(kb_root).exists()
    assert json.loads(baseline_path.read_text(encoding="utf-8"))["files"] == {
        "project/tracked.md": 10}


def test_an_existing_local_ceiling_is_never_adopted_into_the_tracked_half(tmp_path, capsys):
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/tracked.md", _body(10))
    _write(kb_root, "personal/private.md", _body(20))
    _write(kb_root, "personal/other.md", _body(30))
    baseline_path = tmp_path / "kb_size_baseline.json"
    baseline_path.write_text(_baseline_text({"project/tracked.md": 10}), encoding="utf-8")
    local_path = _local_path(kb_root)
    local_path.parent.mkdir(parents=True, exist_ok=True)
    local_path.write_text(_baseline_text({"personal/private.md": 20}), encoding="utf-8")
    list_path = tmp_path / "tracked.txt"
    list_path.write_text("project/tracked.md\n", encoding="utf-8")

    rc = RATCHET.main(_record_argv(kb_root, baseline_path, list_path))
    capsys.readouterr()

    assert rc == RATCHET.EXIT_CLEAN
    tracked = json.loads(baseline_path.read_text(encoding="utf-8"))
    local = json.loads(local_path.read_text(encoding="utf-8"))
    # One ceiling, in the half that owns it: the known local entry is kept where it
    # is and only the genuinely new one joins it.
    assert tracked["files"] == {"project/tracked.md": 10}
    assert local["files"] == {"personal/private.md": 20, "personal/other.md": 30}
