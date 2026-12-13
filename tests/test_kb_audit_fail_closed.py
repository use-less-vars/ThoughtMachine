"""Guard the FAIL-CLOSED behaviour of scripts/kb_audit.py.

The audit is a gate, and a gate that cannot see has to say so. Every rule
below exists because the silent alternative cost something real:

* a missing ``git`` used to make the tier-2 staleness report quietly empty, so
  the run exited on the *other* findings (size drift) and nobody learned that
  staleness was never measured. It now prints ``NOT EVALUATED`` with the reason
  and the UNMEASURED cost, and exits ``2`` - a code distinct from rot (``1``) so
  "I could not check" is never mistaken for "I checked and it is fine";
* the consequence is spelled out in words and paired with a copy-pasteable
  one-liner, because a finding a reader cannot act on is just noise;
* the opt-out (``--accept-unmeasured-staleness``) is PRINTED, and even when it
  is used the report still says ``NOT EVALUATED``: accepting a blind spot must
  not look like covering it up;
* every unverified doc and every orphan is printed one per line with its byte
  size and whether the size baseline knows it, so a reader can tell an
  inherited 27 KB monster from a 200-byte stray without opening anything;
* two KB files with the same basename are rot: a link or a muscle-memory path
  reaches the wrong one. The pre-existing pairs are recorded as DATED debt so
  the audit is honest today and red once the allowance expires - the list may be
  emptied, never extended;
* therefore the deadline is pinned in every test that touches it, on BOTH sides
  (``_pin_clock``): the permit date AND ``kb_audit``'s 'today'. A test that read
  the real calendar would change colour at midnight on the deadline without a
  line of code changing, which convicts whoever happens to be on duty that day -
  the deadline's lapse is a decision for the KB owner, not for the suite.

Hermetic: ``tmp_path`` only. No network, no real git, no real KB. A fake ``git``
executable on ``PATH`` does NOT work for this: the sandbox's temp filesystem is
mounted ``noexec``, so the file is never exec'able and ``shutil.which`` skips it -
which reads as "no git" no matter what the test meant. The two seams this module
actually reads are pinned in Python instead: ``shutil.which`` inside it for the
"git not found" case, and ``scripts.git_read.run`` for every other one.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import sys
import types
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "kb_audit.py"


def _load_script():
    """Import scripts/kb_audit.py by path ('scripts' is not a package)."""
    spec = importlib.util.spec_from_file_location("kb_audit_fail_closed", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None, f"cannot load {SCRIPT_PATH}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


AUDIT = _load_script()


# --- hermetic fixtures ----------------------------------------------------


def _write(kb_root: Path, rel: str, text: str) -> Path:
    path = kb_root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _doc(kb_root: Path, rel: str, *, tier: str = "1", verified=None, body: str = "x") -> Path:
    """Write a KB doc with real front matter (``kb_schema`` parses this).

    ``verified_against`` is an inline list, the form ``kb_schema.parse_front_matter``
    turns into paths; only a tier-2 doc with one is a staleness candidate.
    """
    lines = [
        "---",
        f"tier: {tier}",
        "owner: personal",
        "created: 2026-01-01",
        "last_verified: 2026-01-01",
    ]
    if verified:
        lines.append("verified_against: [" + ", ".join(verified) + "]")
    lines += ["---", "", f"# {rel}", "", body, ""]
    return _write(kb_root, rel, "\n".join(lines))


def _untiered(kb_root: Path, rel: str, body: str = "x") -> Path:
    """A legacy doc with no front matter: it lands in ``untiered``, no candidates."""
    return _write(kb_root, rel, f"# {rel}\n\n{body}\n")


def _baseline(tmp_path: Path) -> Path:
    """A frozen-ceiling baseline that knows nothing, with a generous free limit.

    Nothing is baselined, so every file the tests create shows up as
    ``no baseline key``; the free limit is raised so that size drift - a
    different report, pinned elsewhere - never decides an exit code here.
    """
    path = tmp_path / "baseline.json"
    path.write_text(
        '{"version": 1, "note": "hermetic", "free_bytes": 100000, "files": {}}\n',
        encoding="utf-8",
    )
    return path


def _git_present(monkeypatch) -> None:
    """Make git look installed and answering, without spawning a process.

    A fake executable on ``PATH`` does not work here: the sandbox's temp
    filesystem is mounted ``noexec``, so ``os.access(path, os.X_OK)`` is False
    and ``shutil.which`` skips the file it was just handed. The two seams the
    audit actually uses are pinned instead - ``shutil.which`` in ``git_usable``
    and ``git_read.run`` in both - so ``rev-parse --is-inside-work-tree``
    answers ``true`` (git is usable) and ``log --since=... --name-only`` answers
    nothing, i.e. "no watched file changed": a MEASURED, fresh answer.
    """

    def fake_run(args, *, cwd=None, timeout=None, safe_directory=False):
        out = "true\n" if "rev-parse" in args else ""
        return AUDIT.git_read.GitResult(0, out, "", tuple(args))

    monkeypatch.setattr(AUDIT.shutil, "which", lambda name: "/usr/bin/git")
    monkeypatch.setattr(AUDIT.git_read, "run", fake_run)


def _git_absent(monkeypatch) -> None:
    """git is not installed: the first question ``git_usable`` asks fails."""
    monkeypatch.setattr(AUDIT.shutil, "which", lambda name: None)


#: The two frozen clocks the duplicate-deadline tests use. Neither is "now"; that
#: is the point - a pinned day before the pinned permit, and one after it.
EARLIER = dt.date(2026, 6, 1)
LATER = dt.date(2027, 6, 1)


def _pin_clock(monkeypatch, *, today: dt.date, permit_until: dt.date) -> None:
    """Freeze BOTH sides of the duplicate deadline: the calendar and the permit.

    ``KNOWN_DUPLICATE_UNTIL`` is a plain module global, so pinning it is one
    attribute swap. 'today' is read as ``dt.date.today()`` inside ``main`` and
    ``report_duplicates``; ``datetime.date`` is a C type whose ``today`` cannot be
    monkeypatched, and patching the real ``datetime`` module would leak into every
    other test, so ``kb_audit``'s OWN ``dt`` binding is replaced with a stand-in
    carrying a frozen ``date`` subclass. ``date`` is the only ``dt`` attribute the
    module reads at run time (its annotations are strings - ``from __future__
    import annotations``); the rest of ``datetime`` is copied through so a future
    ``dt.timedelta`` in the product does not explode on the stand-in.
    """

    class _FrozenDate(dt.date):
        @classmethod
        def today(cls) -> dt.date:
            return dt.date(today.year, today.month, today.day)

    shim = types.SimpleNamespace(
        **{name: getattr(dt, name) for name in dir(dt) if not name.startswith("_")}
    )
    shim.date = _FrozenDate

    monkeypatch.setattr(AUDIT, "dt", shim)
    monkeypatch.setattr(AUDIT, "KNOWN_DUPLICATE_UNTIL", permit_until)


def _run(kb_root: Path, baseline: Path, *extra: str) -> int:
    return AUDIT.main(["--kb-root", str(kb_root), "--baseline", str(baseline), *extra])


def _line_with(text: str, needle: str) -> str:
    """The first printed line naming ``needle``; fails loudly when it is absent."""
    for line in text.splitlines():
        if needle in line:
            return line
    raise AssertionError(f"no line mentions {needle!r} in:\n{text}")


def _verdict_line(text: str) -> str:
    """The one-line verdict: it counts every section, so it is the place to read a
    number from. It is the LAST ``kb_audit:`` line (the earlier ones are the
    kb-root/handoff captions), and its shape depends on whether the stale check
    ran - ``0 stale, 0 unverified, ...`` when it did, ``stale: NOT EVALUATED ...``
    when it did not - so a test must not assume one of the two.
    """
    lines = [line for line in text.splitlines() if line.startswith("kb_audit: ")]
    assert lines, f"no verdict line in:\n{text}"
    return lines[-1]


def _two_tier2_candidates(kb_root: Path) -> None:
    """A tiny KB whose only staleness candidates are two tier-2 docs.

    Both roots are real tier-1 docs and both link the candidates, so nothing here
    is an orphan: a strict run that went red on reachability would tell us nothing
    about the staleness report these tests are actually about.
    """
    _doc(kb_root, "project/ORIENTATION.md", tier="1",
         body="- start here\n\n- [notes](notes.md)\n- [rules](../personal/rules.md)")
    _doc(kb_root, "project/LOG.md", tier="1", body="- nothing yet")
    _doc(kb_root, "project/notes.md", tier="2", verified=["project/ORIENTATION.md"])
    _doc(kb_root, "personal/rules.md", tier="2", verified=["project/LOG.md"])


# --- a working git is MEASURED, and says nothing about being unmeasured ----


def test_git_present_measures_staleness_and_exits_clean(tmp_path, monkeypatch, capsys):
    kb_root = tmp_path / "kb"
    _two_tier2_candidates(kb_root)
    _git_present(monkeypatch)

    code = _run(kb_root, _baseline(tmp_path), "--strict")
    out = capsys.readouterr().out

    assert code == AUDIT.EXIT_CLEAN, out
    assert "NOT EVALUATED" not in out, "a working git must not be reported as a blind spot"
    verdict = _verdict_line(out)
    assert "0 unverified" in verdict, verdict
    assert "UNMEASURED" not in out


# --- a missing git is an INCOMPLETE audit, not a clean one -----------------


def test_missing_git_is_incomplete_naming_reason_consequence_and_optout(
    tmp_path, monkeypatch, capsys
):
    kb_root = tmp_path / "kb"
    _two_tier2_candidates(kb_root)
    _git_absent(monkeypatch)

    code = _run(kb_root, _baseline(tmp_path), "--strict")
    captured = capsys.readouterr()
    out, err = captured.out, captured.err

    # A distinct exit code: "could not check" must never be read as "fine".
    assert code == AUDIT.EXIT_INCOMPLETE, out + err
    assert code != AUDIT.EXIT_ROT

    # 1. the reason, in the report itself and in the one-line verdict;
    assert "NOT EVALUATED" in out
    assert "git not found on PATH" in out
    assert "NOT EVALUATED (git not found on PATH)" in _line_with(out, "kb_audit: stale:")

    # 2. the consequence: how much was NOT checked, in words and as a count;
    assert "UNMEASURED" in out
    assert "2 candidate(s)" in out

    # 3. the remedy, as a single copy-pasteable command;
    assert "one-line" in err.lower() or "git --version" in err
    assert "--kb-root" in err and "--strict" in err

    # 4. the opt-out is printed, so nobody has to read the source to find it;
    assert "--accept-unmeasured-staleness" in err


def test_unmeasured_staleness_can_be_accepted_but_stays_visible(
    tmp_path, monkeypatch, capsys
):
    kb_root = tmp_path / "kb"
    _two_tier2_candidates(kb_root)
    _git_absent(monkeypatch)

    code = _run(kb_root, _baseline(tmp_path), "--strict", "--accept-unmeasured-staleness")
    captured = capsys.readouterr()
    out, err = captured.out, captured.err

    # Opting out of the exit code is NOT opting out of the disclosure: the run
    # is no longer "incomplete", but the report still says the check never ran.
    assert code != AUDIT.EXIT_INCOMPLETE, out + err
    assert "NOT EVALUATED" in out and "git not found on PATH" in out
    assert "accept" in err.lower()


# --- git that is present but cannot answer is the SAME gap ----------------


def test_git_that_cannot_be_executed_is_incomplete_not_clean(tmp_path, monkeypatch, capsys):
    """git is on PATH but every spawn fails: the check did not run, so neither did the gate."""

    kb_root = tmp_path / "kb"
    _two_tier2_candidates(kb_root)

    def boom(args, *, cwd=None, timeout=None, safe_directory=False):
        raise AUDIT.git_read.GitUnavailableError("no such file or directory")

    monkeypatch.setattr(AUDIT.shutil, "which", lambda name: "/usr/bin/git")
    monkeypatch.setattr(AUDIT.git_read, "run", boom)

    code = _run(kb_root, _baseline(tmp_path), "--strict")
    out = capsys.readouterr().out

    # A second failure mode, the same verdict: a git that cannot be spawned is not
    # a git that answered "nothing changed".
    assert code == AUDIT.EXIT_INCOMPLETE, out
    assert "git could not be executed" in out
    assert "NOT EVALUATED" in out
    assert "2 candidate(s)" in out


def test_kb_root_outside_a_work_tree_is_incomplete_not_clean(tmp_path, monkeypatch, capsys):
    """git answers, but refuses the kb-root: rev-parse fails, so nothing was measured."""

    kb_root = tmp_path / "kb"
    _two_tier2_candidates(kb_root)

    def fake_run(args, *, cwd=None, timeout=None, safe_directory=False):
        return AUDIT.git_read.GitResult(
            128, "", "fatal: not a git repository (or any parent)", tuple(args)
        )

    monkeypatch.setattr(AUDIT.shutil, "which", lambda name: "/usr/bin/git")
    monkeypatch.setattr(AUDIT.git_read, "run", fake_run)

    code = _run(kb_root, _baseline(tmp_path), "--strict")
    out = capsys.readouterr().out

    assert code == AUDIT.EXIT_INCOMPLETE, out
    assert "kb-root is not inside a git work tree" in out
    assert "fatal: not a git repository" in out
    assert "2 candidate(s)" in out


# --- byte size + baseline-key presence on every printed path --------------


def test_unverified_and_orphans_print_path_size_and_baseline_presence(
    tmp_path, monkeypatch, capsys
):
    kb_root = tmp_path / "kb"
    # Reachable from nothing: ORIENTATION and LOG link nowhere, so the doc and
    # the tier-2 note below are orphans as well as (the note) unverified.
    _write(kb_root, "project/ORIENTATION.md", "# ORIENTATION\n\n- start here\n")
    _write(kb_root, "project/LOG.md", "# LOG\n\n- nothing yet\n")
    note = _doc(kb_root, "project/lost-note.md", tier="2", verified=["project/LOG.md"],
                body="y" * 40)
    orphan = _untiered(kb_root, "project/stray.md", body="z" * 25)
    _git_absent(monkeypatch)

    code = _run(kb_root, _baseline(tmp_path))
    out = capsys.readouterr().out

    assert code == AUDIT.EXIT_INCOMPLETE  # no --strict: rot would be 0, git is 2
    for path, size in ((note, len(note.read_bytes())), (orphan, len(orphan.read_bytes()))):
        rel = path.relative_to(kb_root).as_posix()
        line = _line_with(out, rel)
        assert f"{size} bytes" in line, line
        assert "no baseline key" in line, line

    # Classification is untouched by the extra facts: the tier-2 note is
    # unverified (git is absent), and every file without front matter is untiered -
    # ORIENTATION.md and LOG.md are written without it here too, so the count is
    # three, not the stray alone. (It was asserted as 1: the assertion was wrong,
    # not the product - the audit counts all three and prints them.)
    assert "project/lost-note.md" in _line_with(out, "project/lost-note.md")
    assert "3 untiered" in _line_with(out, "kb_audit: stale:")


# --- duplicate basenames are rot, with dated known debt -------------------


def test_new_duplicate_basename_pair_is_a_finding(tmp_path, monkeypatch, capsys):
    kb_root = tmp_path / "kb"
    _untiered(kb_root, "project/one/plan.md")
    _untiered(kb_root, "project/two/plan.md")
    # Reached by link from the LOG root: the report prints the orphan section BEFORE
    # duplicates, so an unreachable pair would be read out of the wrong section and
    # the duplicate line this test is about would never be the first match.
    _write(kb_root, "project/LOG.md",
           "# LOG\n\n- [one](one/plan.md)\n- [two](two/plan.md)\n")
    _git_present(monkeypatch)

    baseline = _baseline(tmp_path)
    assert _run(kb_root, baseline) == AUDIT.EXIT_CLEAN  # findings alone are not red
    code = _run(kb_root, baseline, "--strict")
    out = capsys.readouterr().out

    assert code == AUDIT.EXIT_ROT, out
    line = _line_with(out, "project/one/plan.md")
    assert "project/two/plan.md" in line, "both copies must be named on one line"
    assert "known" not in line.lower(), "an unlisted pair is not allowed debt"


#: The pair THIS test declares, injected into ``KNOWN_DUPLICATES`` below. It is
#: deliberately not the repository's recorded pair: a test that took its fixture
#: from the live table went red the moment the KB was reshuffled (the duplicate
#: ``project/lessons_learned.md`` was folded into ``personal/``), which measured
#: the KB's contents instead of the mechanism. What is under test here is the
#: MECHANISM - a declared pair is debt until its date and rot after it - so the
#: test brings its own declaration and survives any future reshuffle.
DECLARED_PAIR = (
    (
        "lessons_learned.md",
        ("personal/lessons_learned.md", "project/lessons_learned.md"),
    ),
)


def test_recorded_duplicate_pair_is_known_debt_with_an_expiry(
    tmp_path, monkeypatch, capsys
):
    kb_root = tmp_path / "kb"
    # The exact path set the declaration above names.
    _untiered(kb_root, "personal/lessons_learned.md")
    _untiered(kb_root, "project/lessons_learned.md")
    # Both copies reached from the LOG root, for the same reason as above: an
    # orphan line would be printed first and judged as the duplicate verdict.
    _write(kb_root, "project/LOG.md",
           "# LOG\n\n- [personal](../personal/lessons_learned.md)\n"
           "- [project](lessons_learned.md)\n")
    _git_present(monkeypatch)
    # Injected, never read from the live KB: the repository's own table may name a
    # different pair, or none at all, without changing what this test proves.
    monkeypatch.setattr(AUDIT, "KNOWN_DUPLICATES", DECLARED_PAIR)
    baseline = _baseline(tmp_path)

    # Both halves pin the clock, so neither verdict depends on the real date:
    # before the permit lapses the pair is debt, after it lapses it is rot.
    _pin_clock(monkeypatch, today=EARLIER, permit_until=LATER)
    assert _run(kb_root, baseline, "--strict") == AUDIT.EXIT_CLEAN
    out = capsys.readouterr().out
    assert "0 duplicates (1 known debt)" in _verdict_line(out)
    assert "allowed until" in _line_with(out, "personal/lessons_learned.md")

    # The allowance is ENFORCED, not decorative: a past date makes the very
    # same pair a finding, so the debt cannot be renewed by forgetting it.
    _pin_clock(monkeypatch, today=LATER, permit_until=EARLIER)
    code = _run(kb_root, baseline, "--strict")
    out = capsys.readouterr().out

    assert code == AUDIT.EXIT_ROT, out
    assert "1 duplicate" in _verdict_line(out)
    assert "known debt)" not in _line_with(out, "personal/lessons_learned.md")


# --- both sides of the deadline, on a pinned clock ------------------------


def _declared_readme_pair(kb_root: Path) -> None:
    """The other pair recorded in ``KNOWN_DUPLICATES``, owned and reachable.

    Real front matter (tier 1) and a link from the LOG root keep this KB free of
    the OTHER findings - an orphan or an unbaselined growth line is printed first
    and would be read as the duplicate verdict this pair is here to produce.
    """
    _doc(kb_root, "project/DISPATCH/README.md", tier="1")
    _doc(kb_root, "project/TRASH/README.md", tier="1")
    _doc(kb_root, "project/LOG.md", tier="1",
         body="- [dispatch](DISPATCH/README.md)\n- [trash](TRASH/README.md)")


def test_declared_pair_before_the_deadline_is_debt_and_not_a_finding(
    tmp_path, monkeypatch, capsys
):
    """Pinned clock BEFORE the deadline: the declared pair is debt, the run is clean.

    Nothing here reads the real date, so this verdict is the same on any day - 
    including the day the repository's own allowance lapses, which is the KB
    owner's event, not this suite's.
    """

    kb_root = tmp_path / "kb"
    _declared_readme_pair(kb_root)
    _git_present(monkeypatch)
    _pin_clock(monkeypatch, today=EARLIER, permit_until=LATER)

    code = _run(kb_root, _baseline(tmp_path), "--strict")
    out = capsys.readouterr().out

    # The product's own count: the pair is known debt, so nothing was found.
    assert code == AUDIT.EXIT_CLEAN, out
    assert "0 duplicates (1 known debt)" in _verdict_line(out)
    line = _line_with(out, "project/DISPATCH/README.md")
    assert "(known debt)" in line, line
    assert f"allowed until {LATER.isoformat()}" in line, line
    assert "allowance expired" not in line, line


def test_declared_pair_after_the_deadline_is_a_real_duplicate_finding(
    tmp_path, monkeypatch, capsys
):
    """Pinned clock AFTER the deadline: the very same KB is real rot.

    Same files, same code, only the clock moved, so the deadline is what decides -
    and the suite proves both sides without ever asking for today's date.
    """

    kb_root = tmp_path / "kb"
    _declared_readme_pair(kb_root)
    _git_present(monkeypatch)
    _pin_clock(monkeypatch, today=LATER, permit_until=EARLIER)

    code = _run(kb_root, _baseline(tmp_path), "--strict")
    out = capsys.readouterr().out

    assert code == AUDIT.EXIT_ROT, out
    assert "1 duplicates (0 known debt)" in _verdict_line(out)
    line = _line_with(out, "project/DISPATCH/README.md")
    assert "(known debt)" not in line, line
    assert f"allowance expired on {EARLIER.isoformat()}" in line, line
    assert "project/TRASH/README.md" in line, "both copies must be named on one line"


# --- WHICH checkout's KB is audited --------------------------------------
#
# The KB is gitignored by policy, so its files are untracked, and untracked
# files do not exist in a linked worktree at all: ``<worktree>/.thoughtmachine/
# knowledge`` holds only what that worktree happened to create, while the
# runtime reads and writes the MAIN checkout's copy. Auditing the worktree's
# copy measures a KB nobody reads, and its "baselined but not on disk"
# advisories are artefacts of the root that was picked. So the default root is
# the main working tree's, an explicit ``--kb-root`` is never re-anchored, and a
# root that cannot be anchored is used anyway WITH the reason printed - a
# degraded measurement, said out loud.


def _git_answering(answer: str | None):
    """A ``git_runner`` (``callable(argv, cwd) -> str | None``) with its call log.

    The resolver takes its git seam as an argument, so the rules below are pinned
    without a repository and without git - which is the only way to test them
    here: the sandbox has no git on PATH and its temp mount is ``noexec``, so a
    fake executable is never exec'able and reads as "no git" whatever it contains.
    """

    calls: list[tuple[tuple[str, ...], str]] = []

    def runner(argv, cwd):
        calls.append((tuple(argv), cwd))
        return answer

    return runner, calls


def _git_failing(exc: BaseException):
    """A ``git_runner`` that raises ``exc``, the way the real seam fails."""

    def runner(argv, cwd):
        raise exc

    return runner


def test_explicit_kb_root_wins_verbatim(tmp_path):
    """``--kb-root`` is never re-anchored: the caller named a directory.

    A flag that means "somewhere near what I typed" is a flag nobody can reason
    about, so the explicit answer is used as given and no git question is asked.
    """

    kb_root = tmp_path / "somewhere" / "kb"
    kb_root.mkdir(parents=True)

    runner, calls = _git_answering((tmp_path / "other" / ".git").as_posix())
    resolved, source, main_worktree = AUDIT.resolve_kb_root(
        str(kb_root), tmp_path / "repo", git_runner=runner
    )

    assert resolved == kb_root
    assert source == "explicit"
    assert main_worktree is None
    assert calls == [], "an explicit root must not cost a git call"


def test_default_root_is_the_main_worktree_not_this_checkout(tmp_path):
    """In a linked worktree the default root is the MAIN tree's KB, and it is named.

    ``git rev-parse --git-common-dir`` answers ``<main>/.git`` inside a linked
    worktree - that dir's parent is the checkout the runtime reads.
    """

    main_worktree = tmp_path / "main"
    (main_worktree / ".git").mkdir(parents=True)
    runner, calls = _git_answering((main_worktree / ".git").as_posix())
    repo_root = tmp_path / ".worktrees" / "w1"
    repo_root.mkdir(parents=True)

    kb_root, source, resolved_main = AUDIT.resolve_kb_root(None, repo_root, git_runner=runner)

    assert kb_root == main_worktree / ".thoughtmachine" / "knowledge"
    assert source == "main-worktree"
    assert resolved_main == main_worktree
    assert calls == [(AUDIT.COMMON_DIR_ARGV, str(repo_root))], calls
    assert "--path-format=absolute" in AUDIT.COMMON_DIR_ARGV, (
        "a relative answer would have to be anchored to yet another cwd"
    )


def test_per_worktree_git_dir_is_read_as_the_main_tree_too(tmp_path):
    """``<main>/.git/worktrees/<name>`` (what ``--git-dir`` prints) resolves the same.

    Two git answers for the SAME main checkout must not disagree about which KB
    is the runtime's, so both shapes are accepted.
    """

    admin_dir = tmp_path / "main" / ".git" / "worktrees" / "w1"
    admin_dir.mkdir(parents=True)
    runner, _calls = _git_answering(admin_dir.as_posix())
    repo_root = tmp_path / ".worktrees" / "w1"
    repo_root.mkdir(parents=True)

    kb_root, source, resolved_main = AUDIT.resolve_kb_root(None, repo_root, git_runner=runner)

    assert kb_root == tmp_path / "main" / ".thoughtmachine" / "knowledge"
    assert source == "main-worktree"
    assert resolved_main == tmp_path / "main"


def test_unanchorable_root_degrades_to_this_checkout_and_says_why(tmp_path):
    """No git / no answer / an answer that is no git dir: audit here, print the cost.

    Degrading is the honest failure - this checkout's KB is still a real KB - but
    only if the report says the anchor failed, and says why.
    """

    repo_root = tmp_path / ".worktrees" / "w1"
    repo_root.mkdir(parents=True)
    unavailable = AUDIT.git_read.GitUnavailableError("git")
    not_a_dir = (tmp_path / "gone" / ".git").as_posix()

    cases = (
        (_git_failing(unavailable), "could not be asked"),
        (_git_answering(None)[0], "named no common directory"),
        (_git_answering(not_a_dir)[0], "is not a directory"),
    )
    for runner, expected in cases:
        kb_root, source, main_worktree, reason = AUDIT._resolve_kb_root(
            None, repo_root, git_runner=runner
        )
        assert kb_root == repo_root / ".thoughtmachine" / "knowledge", expected
        assert source == "repo-root", expected
        assert main_worktree is None, expected
        assert expected in reason, (expected, reason)

    # The NOTICE is owed to a REAL linked worktree only: a plain checkout's own
    # root IS the main working tree, so a notice there would be noise about
    # nothing.
    kb_root = repo_root / ".thoughtmachine" / "knowledge"
    plain = tmp_path / "plain"
    plain.mkdir()
    assert AUDIT.kb_root_notice(kb_root, "repo-root", "reason text", plain) is None
    assert AUDIT.kb_root_notice(kb_root, "main-worktree", "reason text", repo_root) is None
    assert AUDIT.kb_root_notice(kb_root, "explicit", "reason text", repo_root) is None

    (repo_root / ".git").write_text(
        f"gitdir: {(tmp_path / 'main' / '.git' / 'worktrees' / 'w1').as_posix()}\n",
        encoding="utf-8",
    )
    notice = AUDIT.kb_root_notice(kb_root, "repo-root", "reason text", repo_root)
    assert notice is not None
    assert "NOTICE" in notice and "reason text" in notice, notice
    assert "no truth value" in notice, notice


def test_report_names_the_root_it_used_in_text_and_json(tmp_path, monkeypatch, capsys):
    """The report carries kb_root, kb_root_source and main_worktree in both formats.

    Printed, not just logged: a KB that is silently the wrong one is exactly the
    failure this resolution exists to prevent, so a reader of the text report and a
    caller parsing the JSON must both be able to see which root was read.
    """

    main_worktree = tmp_path / "main"
    (main_worktree / ".git").mkdir(parents=True)
    kb_root = main_worktree / ".thoughtmachine" / "knowledge"
    _doc(kb_root, "project/LOG.md", tier="1")
    baseline = _baseline(tmp_path)

    # Only the resolver's seam (``git_read.text``): the staleness check still goes
    # through ``shutil.which`` / ``git_read.run``, which ``_git_absent`` pins, so
    # the verdict does not depend on whatever git this machine has.
    monkeypatch.setattr(
        AUDIT.git_read,
        "text",
        lambda argv, *, cwd=None, timeout=None, safe_directory=False:
            (main_worktree / ".git").as_posix(),
    )
    monkeypatch.setattr(AUDIT, "REPO_ROOT", tmp_path / ".worktrees" / "w1")
    _git_absent(monkeypatch)

    code = AUDIT.main(["--baseline", str(baseline)])
    printed = capsys.readouterr()

    assert code == AUDIT.EXIT_CLEAN, printed.out + printed.err
    caption = _line_with(printed.out, "kb-root=")
    assert "(main-worktree)" in caption, caption
    assert "main working tree" in caption, caption
    assert "NOTICE" not in printed.err, printed.err

    AUDIT.main(["--baseline", str(baseline), "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert payload["kb_root"] == kb_root.as_posix()
    assert payload["kb_root_source"] == "main-worktree"
    assert payload["main_worktree"] == main_worktree.as_posix()
    assert payload["doc_count"] == 1, "the main tree's KB is what was read"

