"""Which KB was audited, driven through the ONE injectable anchor seam.

``scripts/kb_audit.py`` reads a KB from one root, and which root that is comes
from git - so without an injection point the interesting half of the rule cannot
be tested here at all: the sandbox's temp mount is ``noexec``, so a fake ``git``
on ``PATH`` is never exec'able and reads as "no git" whatever it contains. The
resolver therefore takes its only git answer through one module-level seam,
``_git_common_dir``, and every test below replaces that function object: no
executable, no subprocess, no repository, no network.

The rules pinned here:

* a LINKED worktree audits the MAIN working tree's KB - the copy the runtime
  reads and writes - and the report says which root that was;
* when that anchor cannot be answered, a linked worktree is NOT EVALUATED and
  exits 2: measuring its own copy answers a question nobody asked, and a
  ``--ratchet-record`` would freeze ceilings for a tree nobody reads;
* a PRIMARY checkout is never re-anchored - its own root IS the main tree's, so
  the same failure there stays a degraded-but-real audit that keeps running;
* ``--kb-root`` wins VERBATIM and costs no git call at all;
* ``--ratchet-record`` writes ceilings for the ANCHORED root it measured (not
  ``args.kb_root``), and names that root in one line when it is not the obvious
  one.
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
    spec = importlib.util.spec_from_file_location("kb_audit_kb_root_seam", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None, f"cannot load {SCRIPT_PATH}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


AUDIT = _load_script()


# --- hermetic fixtures ----------------------------------------------------


@pytest.fixture(autouse=True)
def _no_git_for_the_staleness_check(monkeypatch):
    """git is not installed, so staleness is honestly UNMEASURED (no candidates).

    The tests below are about the ROOT, and a staleness verdict taken from
    whatever git this machine happens to have would make them depend on it. With
    ``which`` answering ``None`` the stale check reports "could not run" and, with
    no tier-2 doc in any fixture, there is nothing it left unmeasured - so it
    never decides an exit code here.
    """
    monkeypatch.setattr(AUDIT.shutil, "which", lambda name: None)


def _note(kb_root: Path, rel: str) -> Path:
    """A plain KB file: no front matter, so it lands in ``untiered`` (no findings)."""
    path = kb_root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# {rel}\n\nx\n", encoding="utf-8")
    return path


def _baseline(tmp_path: Path) -> Path:
    """An empty, generous baseline: size drift never decides an exit code here."""
    path = tmp_path / "baseline.json"
    path.write_text(
        '{"version": 1, "note": "hermetic", "free_bytes": 100000, "files": {}}\n',
        encoding="utf-8",
    )
    return path


def _git_answering(answer: str | None):
    """The anchor seam's shape (``callable(argv, cwd) -> str | None``), with a log."""

    calls: list[tuple[tuple[str, ...], str]] = []

    def runner(argv, cwd):
        calls.append((tuple(argv), cwd))
        return answer

    return runner, calls


def _git_unavailable():
    """The anchor seam failing the way the real one does with no git installed."""
    exc = AUDIT.git_read.GitUnavailableError("git")

    def runner(argv, cwd):
        raise exc

    return runner


def _linked_worktree(tmp_path: Path) -> tuple[Path, Path]:
    """``(<main>/.git dir, a linked worktree carrying the .git FILE git writes>)``."""
    main_worktree = tmp_path / "main"
    (main_worktree / ".git").mkdir(parents=True)
    repo_root = tmp_path / ".worktrees" / "w1"
    repo_root.mkdir(parents=True)
    (repo_root / ".git").write_text(
        f"gitdir: {(main_worktree / '.git' / 'worktrees' / 'w1').as_posix()}\n",
        encoding="utf-8",
    )
    return main_worktree, repo_root


def _caption(text: str) -> str:
    """The ``kb-root=`` line: which root was read, and by which rule."""
    for line in text.splitlines():
        if "kb-root=" in line:
            return line
    raise AssertionError(f"no kb-root caption in:\n{text}")


# --- (a) linked worktree + injected anchor --------------------------------


def test_linked_worktree_audits_the_main_trees_kb_through_the_injected_seam(
    tmp_path, monkeypatch, capsys
):
    """The MAIN tree's KB is what gets read, and the report says it was anchored.

    Both trees hold a doc, and they are named differently, so "which one was
    read" is decided by the report's own text rather than by a count that would
    match either. The seam is asked exactly once, with ``--path-format=absolute``
    so no relative answer can be re-anchored to a second cwd.
    """

    main_worktree, repo_root = _linked_worktree(tmp_path)
    main_kb = main_worktree / AUDIT.DEFAULT_KB_ROOT
    _note(main_kb, "project/LOG.md")
    _note(repo_root / AUDIT.DEFAULT_KB_ROOT, "project/HERE.md")
    baseline = _baseline(tmp_path)

    runner, calls = _git_answering((main_worktree / ".git").as_posix())
    monkeypatch.setattr(AUDIT, "_git_common_dir", runner)
    monkeypatch.setattr(AUDIT, "REPO_ROOT", repo_root)

    assert AUDIT.main(["--baseline", str(baseline)]) == AUDIT.EXIT_CLEAN
    printed = capsys.readouterr()

    caption = _caption(printed.out)
    assert "(main-worktree)" in caption, caption
    assert main_kb.as_posix() in caption, caption
    assert "project/LOG.md" in printed.out and "project/HERE.md" not in printed.out, printed.out
    assert calls == [(AUDIT.COMMON_DIR_ARGV, str(repo_root))], calls
    assert "--path-format=absolute" in AUDIT.COMMON_DIR_ARGV
    assert "NOTICE" not in printed.err, printed.err

    AUDIT.main(["--baseline", str(baseline), "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert payload["kb_root"] == main_kb.as_posix()
    assert payload["kb_root_source"] == "main-worktree"
    assert payload["main_worktree"] == main_worktree.as_posix()
    assert payload["doc_count"] == 1, "the main tree's copy is the one that was read"


# --- (b) anchor unavailable, injected -------------------------------------


def test_unanchorable_root_in_a_linked_worktree_is_not_evaluated_and_exits_2(
    tmp_path, monkeypatch, capsys
):
    """No anchor, no audit: NOT EVALUATED, the reason named, and nothing written.

    The worktree has its own KB with a doc in it, so the reverted behaviour (audit
    this checkout's copy and exit on its findings) would be a GREEN run: that is
    the failure this test exists to catch. ``--ratchet-record`` is checked too,
    because freezing ceilings for a tree the runtime never reads is the same
    mistake with a file on disk to remember it by.
    """

    _main_worktree, repo_root = _linked_worktree(tmp_path)
    _note(repo_root / AUDIT.DEFAULT_KB_ROOT, "project/HERE.md")
    baseline = _baseline(tmp_path)

    monkeypatch.setattr(AUDIT, "_git_common_dir", _git_unavailable())
    monkeypatch.setattr(AUDIT, "REPO_ROOT", repo_root)

    code = AUDIT.main(["--baseline", str(baseline)])
    printed = capsys.readouterr()

    assert code == AUDIT.EXIT_INCOMPLETE, printed.out + printed.err
    assert code == 2, "INCOMPLETE is 2: a run that measured nothing is not rot"
    assert "NOT EVALUATED" in printed.err, printed.err
    assert "could not be asked" in printed.err, "the reason must be named"
    assert "NOTICE" in printed.err, printed.err
    assert "not found" not in printed.err, "the root exists; the ANCHOR is what failed"
    assert printed.out == "", f"no verdict may be presented: {printed.out}"

    never = tmp_path / "unwritten.json"
    assert AUDIT.main(["--ratchet-record", "--baseline", str(never)]) == AUDIT.EXIT_INCOMPLETE
    assert not never.exists(), "a refused run must not write a baseline"
    assert "NOT EVALUATED" in capsys.readouterr().err


# --- (c) primary checkout -------------------------------------------------


def test_primary_checkout_is_not_re_anchored_and_survives_a_failed_anchor(
    tmp_path, monkeypatch, capsys
):
    """A primary checkout's own root IS the main tree's: same root, and no refusal.

    Anchoring answers ``<checkout>/.git`` here, which names the checkout itself -
    so the resolved root must be exactly the root that was already implied. And
    when that same question FAILS, a primary checkout keeps auditing: the
    fallback is the right tree there, and refusing would turn every no-git run
    outside a worktree red for a question it already answered correctly.
    """

    repo_root = tmp_path / "checkout"
    (repo_root / ".git").mkdir(parents=True)
    kb_root = repo_root / AUDIT.DEFAULT_KB_ROOT
    _note(kb_root, "project/LOG.md")
    baseline = _baseline(tmp_path)

    runner, _calls = _git_answering((repo_root / ".git").as_posix())
    monkeypatch.setattr(AUDIT, "_git_common_dir", runner)
    monkeypatch.setattr(AUDIT, "REPO_ROOT", repo_root)

    assert AUDIT.main(["--baseline", str(baseline)]) == AUDIT.EXIT_CLEAN
    printed = capsys.readouterr()

    assert kb_root.as_posix() in _caption(printed.out), printed.out
    assert "main working tree" not in printed.err and "NOTICE" not in printed.err, printed.err

    AUDIT.main(["--baseline", str(baseline), "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert payload["kb_root"] == kb_root.as_posix(), "as given, not re-anchored"
    assert payload["main_worktree"] == repo_root.as_posix()

    monkeypatch.setattr(AUDIT, "_git_common_dir", _git_unavailable())
    assert AUDIT.main(["--baseline", str(baseline)]) == AUDIT.EXIT_CLEAN
    printed = capsys.readouterr()
    assert "NOT EVALUATED" not in printed.err, printed.err
    assert "NOTICE" not in printed.err, "a plain checkout owes no notice"
    assert "kb-root=" in printed.out, "a degraded primary checkout still reports"


# --- (d) explicit --kb-root ----------------------------------------------


def test_explicit_kb_root_wins_verbatim_even_when_an_anchor_is_available(
    tmp_path, monkeypatch, capsys
):
    """``--kb-root`` is used as typed, and the anchor is not even asked.

    A flag that means "somewhere near what I typed" is a flag nobody can reason
    about, so an available anchor must not move it - and the seam's call log is
    how "not asked" is proved rather than assumed.
    """

    main_worktree, repo_root = _linked_worktree(tmp_path)
    _note(main_worktree / AUDIT.DEFAULT_KB_ROOT, "project/LOG.md")
    chosen = tmp_path / "somewhere" / "kb"
    _note(chosen, "project/CHOSEN.md")
    baseline = _baseline(tmp_path)

    runner, calls = _git_answering((main_worktree / ".git").as_posix())
    monkeypatch.setattr(AUDIT, "_git_common_dir", runner)
    monkeypatch.setattr(AUDIT, "REPO_ROOT", repo_root)

    assert AUDIT.main(["--kb-root", str(chosen), "--baseline", str(baseline),
                       "--json"]) == AUDIT.EXIT_CLEAN
    payload = json.loads(capsys.readouterr().out)

    assert payload["kb_root"] == chosen.as_posix()
    assert payload["kb_root_source"] == "explicit"
    assert payload["main_worktree"] is None
    assert calls == [], "an explicit root must cost no git call"
    assert "project/LOG.md" not in payload["untiered"]["files"]


# --- (e) re-record uses the anchored root --------------------------------


def test_re_record_writes_ceilings_for_the_anchored_root_and_names_it(
    tmp_path, monkeypatch, capsys
):
    """``--ratchet-record`` measures the ANCHORED root, and says so in ONE line.

    Recording against ``args.kb_root`` would freeze this worktree's nearly empty
    copy into the baseline and then treat every real entry as absent - the
    "carried over, not deleted" pile. So the written file must key the MAIN
    tree's path, and the run must name the root it wrote for, because that root
    is not the directory the command was run in.
    """

    main_worktree, repo_root = _linked_worktree(tmp_path)
    main_kb = main_worktree / AUDIT.DEFAULT_KB_ROOT
    (main_kb / "project").mkdir(parents=True, exist_ok=True)
    (main_kb / "project" / "one.md").write_text("x" * 100, encoding="utf-8")
    _note(repo_root / AUDIT.DEFAULT_KB_ROOT, "project/HERE.md")
    baseline = _baseline(tmp_path)
    # ``project/one.md`` is NEW, so the record must decide which half owns it, and the
    # tracked population cannot be asked of git here. The list answers it: tracked, so
    # the ceiling belongs in the committed baseline this test is asserting on.
    tracked = tmp_path / "tracked-path-list.txt"
    tracked.write_text("project/one.md\n", encoding="utf-8")

    runner, _calls = _git_answering((main_worktree / ".git").as_posix())
    monkeypatch.setattr(AUDIT, "_git_common_dir", runner)
    monkeypatch.setattr(AUDIT, "REPO_ROOT", repo_root)

    assert AUDIT.main(["--ratchet-record", "--baseline", str(baseline),
                       "--assume-tracked-paths", str(tracked)]) == AUDIT.EXIT_CLEAN
    printed = capsys.readouterr()

    assert json.loads(baseline.read_text(encoding="utf-8"))["files"] == {"project/one.md": 100}
    named = [line for line in printed.out.splitlines() if "recording ceilings" in line]
    assert len(named) == 1, printed.out
    assert "(main-worktree)" in named[0] and main_kb.as_posix() in named[0], named[0]
