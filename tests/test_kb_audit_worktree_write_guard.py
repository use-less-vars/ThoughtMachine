"""A KB size-ratchet baseline WRITE never happens from a LINKED worktree.

The baseline is ONE file shared by every checkout of the repository, and only the
PRIMARY checkout's copy is the one the runtime and CI read. A lane that records
anything - adopts a new file, lowers a ceiling with ``--ratchet-down``, blesses growth
- writes a second copy that disagrees with the primary's, and nothing afterwards says
which of the two is real.

The refusal is read off the FILESYSTEM (a linked worktree's ``.git`` is a FILE, the
primary checkout's is a DIRECTORY), because it must hold where the container has no
git binary at all - which is exactly where this bug bites. Three directions are pinned
here: the lane is REFUSED and writes nothing, the PRIMARY records normally, and a tree
with no ``.git`` anywhere is not a worktree and keeps behaving as it always did.

Nothing here touches the real repository tree: every fixture is a ``tmp_path``.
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
    """Import scripts/kb_audit.py by path ('scripts' is not a package)."""
    spec = importlib.util.spec_from_file_location("kb_audit_worktree_write_guard", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None, f"cannot load {SCRIPT_PATH}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


AUDIT = _load_script()


@pytest.fixture(autouse=True)
def _no_git(monkeypatch):
    """git is not installed here either: the guard must never need it.

    Same seam the kb-root tests use, and for the same reason: with ``which`` answering
    ``None`` the staleness check reports honestly that it could not run, so whatever
    git a developer's machine happens to carry can never decide an exit code below.
    """
    monkeypatch.setattr(AUDIT.shutil, "which", lambda name: None)


# --- fixtures -------------------------------------------------------------


def _kb_file(kb_root: Path, rel: str, size: int = 100) -> Path:
    """A plain KB file: no front matter, so it lands in ``untiered`` (no findings)."""
    path = kb_root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x" * size, encoding="utf-8")
    return path


def _checkout(root: Path, rel: str = "project/one.md", size: int = 100,
              files: dict | None = None) -> tuple[Path, Path]:
    """One checkout at the REAL layout: ``<root>/.thoughtmachine/knowledge`` + baseline.

    The layout matters: the guard anchors on the repository that OWNS the baseline
    file (``scripts/kb_size_baseline.json``, the shape ``_baseline_owner_kb_root``
    fixes), so a baseline parked anywhere else would be testing a different question.
    """
    kb_root = root / ".thoughtmachine" / "knowledge"
    _kb_file(kb_root, rel, size)
    baseline = root / "scripts" / "kb_size_baseline.json"
    baseline.parent.mkdir(parents=True, exist_ok=True)
    baseline.write_text(
        json.dumps({"version": 1, "note": "hermetic", "free_bytes": 100000,
                    "files": files or {}}) + "\n",
        encoding="utf-8")
    return kb_root, baseline


def _tree(tmp_path: Path, lane_files: dict | None = None,
          lane_size: int = 100, primary_files: dict | None = None) -> dict[str, Path]:
    """``<tmp>/repo`` (primary) plus ``<tmp>/repo/.worktrees/lane`` (linked worktree).

    The ``.git`` shapes are git's own: a DIRECTORY in the primary, a FILE naming
    ``<main>/.git/worktrees/<name>`` in the lane.
    """
    primary = tmp_path / "repo"
    (primary / ".git").mkdir(parents=True)
    (primary / ".git" / "worktrees" / "lane").mkdir(parents=True)
    lane = primary / ".worktrees" / "lane"
    lane.mkdir(parents=True)
    (lane / ".git").write_text(
        f"gitdir: {(primary / '.git' / 'worktrees' / 'lane').as_posix()}\n",
        encoding="utf-8")
    primary_kb, primary_baseline = _checkout(primary, files=primary_files)
    lane_kb, lane_baseline = _checkout(lane, size=lane_size, files=lane_files)
    return {"primary": primary, "lane": lane,
            "primary_kb": primary_kb, "primary_baseline": primary_baseline,
            "lane_kb": lane_kb, "lane_baseline": lane_baseline}


def _tracked(tmp_path: Path, name: str, rels: list[str]) -> Path:
    """A tracked-population list, so no git is needed to route a NEW path."""
    path = tmp_path / name
    path.write_text("".join(f"{rel}\n" for rel in rels), encoding="utf-8")
    return path


def _assert_refused(code: int, err: str, baseline: Path, before: bytes,
                    primary: Path, action: str) -> None:
    """The three things a refusal owes: non-zero, nothing written, the way out."""
    assert code == AUDIT.EXIT_INCOMPLETE, err
    assert baseline.read_bytes() == before, "a refused write must not touch the baseline"
    assert not baseline.with_name(baseline.name + ".tmp").exists(), "no temp file left"
    assert "LINKED WORKTREE" in err, err
    assert "NOTHING was written" in err, err
    assert primary.as_posix() in err, err
    assert action in err, err
    assert "PRIMARY checkout" in err, err


# --- (a) the lane is refused, in every write verb -------------------------


def test_record_from_a_linked_worktree_is_refused_and_writes_nothing(
    tmp_path, capsys
):
    """``--ratchet-record`` in a lane: refused BEFORE anything is written.

    The lane holds a NEW file, so this record had real work to do (adopt a ceiling)
    and would have written it; the refusal has to come first, byte for byte.
    """
    tree = _tree(tmp_path)
    before = tree["lane_baseline"].read_bytes()
    tracked = _tracked(tmp_path, "tracked.txt", ["project/one.md"])

    code = AUDIT.main(["--kb-root", str(tree["lane_kb"]),
                       "--baseline", str(tree["lane_baseline"]),
                       "--ratchet-record", "--assume-tracked-paths", str(tracked)])
    printed = capsys.readouterr()

    _assert_refused(code, printed.err, tree["lane_baseline"], before,
                    tree["primary"], "--ratchet-record")
    assert json.loads(tree["lane_baseline"].read_text(encoding="utf-8"))["files"] == {}
    # Neither half of the pair was created: the guard is before the first write.
    local_half = AUDIT.kb_size_ratchet.local_baseline_path(tree["lane_kb"])
    assert not local_half.exists(), "the lane's local half must not be created either"
    assert "wrote " not in printed.out, printed.out


def test_ratchet_down_from_a_linked_worktree_is_refused_and_writes_nothing(
    tmp_path, capsys
):
    """``--ratchet-down`` is a baseline write too, so it is refused the same way."""
    tree = _tree(tmp_path, lane_files={"project/one.md": 500}, lane_size=100)
    before = tree["lane_baseline"].read_bytes()

    code = AUDIT.main(["--kb-root", str(tree["lane_kb"]),
                       "--baseline", str(tree["lane_baseline"]),
                       "--ratchet-down", "project/one.md"])
    printed = capsys.readouterr()

    _assert_refused(code, printed.err, tree["lane_baseline"], before,
                    tree["primary"], "--ratchet-down")
    assert json.loads(tree["lane_baseline"].read_text(encoding="utf-8"))["files"] == {
        "project/one.md": 500}
    assert "LOWERED" not in printed.out, printed.out


def test_ratchet_bless_with_record_from_a_linked_worktree_is_refused(
    tmp_path, capsys
):
    """A blessing names the path it wants to RAISE - the write is still a lane write."""
    tree = _tree(tmp_path, lane_files={"project/one.md": 50}, lane_size=100)
    before = tree["lane_baseline"].read_bytes()

    code = AUDIT.main(["--kb-root", str(tree["lane_kb"]),
                       "--baseline", str(tree["lane_baseline"]),
                       "--ratchet-record", "--ratchet-bless", "project/one.md"])
    printed = capsys.readouterr()

    _assert_refused(code, printed.err, tree["lane_baseline"], before,
                    tree["primary"], "--ratchet-record")
    assert "RAISE" not in printed.out, printed.out


def test_split_baseline_from_a_linked_worktree_is_refused_and_writes_neither_half(
    tmp_path, capsys
):
    """``--split-baseline`` writes BOTH halves, so a lane must not reach either one.

    The lane's committed half holds an untracked ceiling, so this split had a real
    move to make; the refusal has to land before the first write.
    """
    tree = _tree(tmp_path, lane_files={"project/one.md": 100})
    before = tree["lane_baseline"].read_bytes()
    tracked = _tracked(tmp_path, "tracked.txt", ["some/other.md"])
    local_half = AUDIT.kb_size_ratchet.local_baseline_path(tree["lane_kb"])
    assert not local_half.exists()

    code = AUDIT.main(["--kb-root", str(tree["lane_kb"]),
                       "--baseline", str(tree["lane_baseline"]),
                       "--split-baseline", "--assume-tracked-paths", str(tracked)])
    printed = capsys.readouterr()

    _assert_refused(code, printed.err, tree["lane_baseline"], before,
                    tree["primary"], "--split-baseline")
    # Neither half: the committed file is byte-identical and the local one never appears.
    assert json.loads(tree["lane_baseline"].read_text(encoding="utf-8"))["files"] == {
        "project/one.md": 100}
    assert not local_half.exists(), "the lane's local half must not be created either"
    assert "MOVED" not in printed.out, printed.out


# --- (b) the primary checkout records normally ----------------------------


def test_the_primary_checkout_records_normally(tmp_path, capsys):
    """Same command, same tree, PRIMARY root: allowed, and the ceiling is written.

    The one difference is the ``.git`` shape - a DIRECTORY, not a file - so the write
    is permitted and the baseline ends up keyed with the adopted ceiling.
    """
    tree = _tree(tmp_path)
    _kb_file(tree["primary_kb"], "project/two.md", 100)
    tracked = _tracked(tmp_path, "tracked.txt", ["project/two.md"])

    code = AUDIT.main(["--kb-root", str(tree["primary_kb"]),
                       "--baseline", str(tree["primary_baseline"]),
                       "--ratchet-record", "--assume-tracked-paths", str(tracked)])
    printed = capsys.readouterr()

    assert code == AUDIT.EXIT_CLEAN, printed.out + printed.err
    assert "REFUSED" not in printed.err, printed.err
    payload = json.loads(tree["primary_baseline"].read_text(encoding="utf-8"))
    assert payload["files"] == {"project/two.md": 100}
    assert tree["primary_baseline"].as_posix() in printed.out, printed.out


def test_the_primary_checkout_can_still_lower_a_ceiling(tmp_path, capsys):
    """``--ratchet-down`` from the PRIMARY root keeps working - the guard is not a ban."""
    tree = _tree(tmp_path, primary_files={"project/one.md": 500})

    code = AUDIT.main(["--kb-root", str(tree["primary_kb"]),
                       "--baseline", str(tree["primary_baseline"]),
                       "--ratchet-down", "project/one.md"])
    printed = capsys.readouterr()

    assert code == AUDIT.EXIT_CLEAN, printed.out + printed.err
    assert "LOWERED project/one.md: 500 -> 100" in printed.out, printed.out
    assert json.loads(tree["primary_baseline"].read_text(encoding="utf-8"))["files"] == {
        "project/one.md": 100}


def test_the_primary_checkout_can_still_split_the_baseline(tmp_path, capsys):
    """The same ``--split-baseline`` from the PRIMARY root moves the ceiling as before."""
    tree = _tree(tmp_path, primary_files={"project/one.md": 100})
    tracked = _tracked(tmp_path, "tracked.txt", ["some/other.md"])
    local_half = AUDIT.kb_size_ratchet.local_baseline_path(tree["primary_kb"])
    assert not local_half.exists()

    code = AUDIT.main(["--kb-root", str(tree["primary_kb"]),
                       "--baseline", str(tree["primary_baseline"]),
                       "--split-baseline", "--assume-tracked-paths", str(tracked)])
    printed = capsys.readouterr()

    assert code == AUDIT.EXIT_CLEAN, printed.out + printed.err
    assert "REFUSED" not in printed.err, printed.err
    assert "MOVED project/one.md 100 bytes" in printed.out, printed.out
    committed = json.loads(tree["primary_baseline"].read_text(encoding="utf-8"))
    assert committed["files"] == {}
    assert json.loads(local_half.read_text(encoding="utf-8"))["files"] == {
        "project/one.md": 100}


# --- (c) no ``.git`` anywhere is NOT a worktree ---------------------------


def test_a_tree_with_no_git_at_all_still_records(tmp_path, capsys):
    """No ``.git`` anywhere (an exported tree, a temp dir) behaves exactly as before."""
    plain = tmp_path / "plain"
    plain.mkdir()
    kb_root, baseline = _checkout(plain)
    assert not (plain / ".git").exists() and not (tmp_path / ".git").exists()
    tracked = _tracked(tmp_path, "tracked.txt", ["project/one.md"])

    code = AUDIT.main(["--kb-root", str(kb_root), "--baseline", str(baseline),
                       "--ratchet-record", "--assume-tracked-paths", str(tracked)])
    printed = capsys.readouterr()

    assert code == AUDIT.EXIT_CLEAN, printed.out + printed.err
    assert "REFUSED" not in printed.err, printed.err
    assert json.loads(baseline.read_text(encoding="utf-8"))["files"] == {
        "project/one.md": 100}


# --- the guard itself, and the read path it must not disturb ---------------


def test_the_guard_answers_only_for_a_linked_worktree_baseline(tmp_path):
    """Unit: the helper is what ``write_baseline``/``lower_baseline`` ask, nothing more."""
    tree = _tree(tmp_path)
    plain = tmp_path / "plain"
    plain.mkdir()
    _plain_kb, plain_baseline = _checkout(plain)

    refusal = AUDIT.refuse_linked_worktree_write(tree["lane_baseline"], "--ratchet-record")
    assert refusal is not None
    assert tree["primary"].as_posix() in refusal, refusal
    assert "NOTHING was written" in refusal, refusal

    assert AUDIT.refuse_linked_worktree_write(tree["primary_baseline"], "X") is None
    assert AUDIT.refuse_linked_worktree_write(plain_baseline, "X") is None
    # A baseline parked outside any repository (the shape a tmp fixture takes) has no
    # ``.git`` to read at all - that is "not a worktree", never a refusal.
    loose = tmp_path / "loose_baseline.json"
    loose.write_text("{}", encoding="utf-8")
    assert AUDIT.refuse_linked_worktree_write(loose, "X") is None


def test_a_read_from_a_linked_worktree_still_works(tmp_path, capsys):
    """READS stay legal in a lane: only a WRITE is refused, and nothing is written."""
    tree = _tree(tmp_path, lane_files={"project/one.md": 100}, lane_size=100)
    before = tree["lane_baseline"].read_bytes()

    code = AUDIT.main(["--kb-root", str(tree["lane_kb"]),
                       "--baseline", str(tree["lane_baseline"]), "--json"])
    printed = capsys.readouterr()

    assert code == AUDIT.EXIT_CLEAN, printed.out + printed.err
    payload = json.loads(printed.out)
    assert payload["kb_root"] == tree["lane_kb"].as_posix()
    assert payload["size_ratchet"]["baseline_entries"] == 1
    assert "REFUSED" not in printed.err, printed.err
    assert tree["lane_baseline"].read_bytes() == before
