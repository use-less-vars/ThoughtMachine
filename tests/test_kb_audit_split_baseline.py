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
  empty listing is: "nothing is tracked" and "wrong list" look identical.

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
