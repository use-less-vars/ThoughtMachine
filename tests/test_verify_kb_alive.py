"""Pin the KB staleness gate, ``scripts/verify_kb_alive.py``.

The gate's contract is a short one and almost all of it is negative:

* ``unknown`` is COUNTED and PRINTED but is NEVER a finding -- an unmeasurable
  document must not fail a build, and must not be readable as fresh either;
* only the TRACKED set is measured (``git ls-files``), only ``*.md``, and
  nothing under an ``_archive/`` directory;
* the register ``LEGACY_ALIVE_DOCS`` tolerates an ALREADY-stale document, and
  FAILS the moment that document is no longer stale -- a paid debt that stays
  declared is how a ratchet turns into advice;
* the three exit codes are 0 (clean), 1 (findings) and 2 (COULD NOT MEASURE),
  and a run that could not measure prints no SUMMARY at all.

Every case drives ``main()`` through the module's named seams (``_repo_root``,
``_ls_files``, ``_staleness_runner``, ``LEGACY_ALIVE_DOCS``) against a
``tmp_path`` KB, so no test needs a repository, a KB on disk or a ``git``
binary.  Each assertion is written so that the failure mode it guards would
turn it red rather than quietly green: the summary counts are checked by their
own names, and the argv used to invoke the gate is spelled out per case.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
GATE_PATH = REPO_ROOT / "scripts" / "verify_kb_alive.py"


def _load_gate():
    """Import scripts/verify_kb_alive.py by path ('scripts' is no package)."""
    spec = importlib.util.spec_from_file_location("verify_kb_alive_under_test", GATE_PATH)
    assert spec is not None and spec.loader is not None, f"cannot load {GATE_PATH}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module by name
    spec.loader.exec_module(module)
    return module


GATE = _load_gate()

KB = ".thoughtmachine/knowledge"

#: The clock every case runs at, so no test depends on the day it is run.
TODAY = dt.date(2026, 12, 25)

#: A register due date AFTER TODAY, so an ordinary entry is NOT expired.
DUE = "2027-01-10"

#: A document whose declared claim changed after the date it was verified.
STALE_META = {
    "tier": 2,
    "last_verified": "2020-01-01",
    "verified_against": ["tools/x.py"],
}

#: The same document watching a file the fake repository did NOT change.
FRESH_META = {
    "tier": 2,
    "last_verified": "2020-01-01",
    "verified_against": ["tools/untouched.py"],
}

#: A document whose own expiry date has passed.
EXPIRED_META = {"tier": 2, "expires_when": "2020-01-01"}

#: A document that declares no claims at all, so nothing can be measured.
UNKNOWN_META = {"tier": 2, "title": "no claims declared"}

#: The one path the fake repository reports as changed.
CHANGED = ("tools/x.py",)


def _write_kb(tmp_path: Path, docs: dict) -> None:
    """Write ``docs`` as real ``*.md`` files with rendered front matter."""
    root = tmp_path / ".thoughtmachine" / "knowledge"
    for key, meta in docs.items():
        path = root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(GATE.kb_schema.render_front_matter(meta) + "body\n",
                        encoding="utf-8")


def _gate(monkeypatch, tmp_path, *, docs, tracked, changed=CHANGED, register=None,
          ls_files=None, argv=(), today=TODAY, runner=None):
    """Run ``main`` over a tmp_path KB with git and the clock stubbed out."""
    _write_kb(tmp_path, docs)

    def fake_runner(args, cwd):
        return 0, ("\n".join(changed) + "\n" if changed else "")

    def default_ls_files(repo_root):
        return 0, "".join(f"{KB}/{line}\n" for line in tracked)

    monkeypatch.setattr(GATE, "_repo_root", lambda: tmp_path)
    monkeypatch.setattr(GATE, "_ls_files", ls_files or default_ls_files)
    monkeypatch.setattr(GATE, "_staleness_runner",
                      lambda: runner or fake_runner)
    monkeypatch.setattr(GATE, "LEGACY_ALIVE_DOCS", dict(register or {}))
    monkeypatch.setattr(GATE, "_today", lambda: today)
    return GATE.main(list(argv))


def _out(capsys) -> str:
    return capsys.readouterr().out


# --- the clean cases ---------------------------------------------------------


def test_a_fresh_document_passes_and_is_counted_fresh(monkeypatch, tmp_path, capsys):
    rc = _gate(monkeypatch, tmp_path, docs={"project/a.md": FRESH_META},
               tracked=("project/a.md",))
    out = _out(capsys)
    assert rc == 0, out
    assert "fresh=1" in out, out
    assert "unknown=0" in out, out
    assert "FAIL" not in out, out


def test_an_unknown_document_passes_but_is_never_read_as_fresh(monkeypatch, tmp_path,
                                                               capsys):
    rc = _gate(monkeypatch, tmp_path, docs={"project/a.md": UNKNOWN_META},
               tracked=("project/a.md",))
    out = _out(capsys)
    assert rc == 0, out
    assert "unknown=1" in out, out
    assert "fresh=0" in out, out
    assert "UNKNOWN: 1 doc(s)" in out, out
    assert "project/a.md" in out, out


def test_a_registered_stale_document_passes_with_one_advisory(monkeypatch, tmp_path,
                                                              capsys):
    rc = _gate(monkeypatch, tmp_path, docs={"project/a.md": STALE_META},
               tracked=("project/a.md",), register={"project/a.md": DUE})
    out = _out(capsys)
    assert rc == 0, out
    assert "ADVISORY project/a.md" in out, out
    assert "stale=1" in out, out
    assert "FAIL" not in out, out


def test_an_untracked_document_is_never_measured(monkeypatch, tmp_path, capsys):
    rc = _gate(monkeypatch, tmp_path, docs={"project/a.md": STALE_META}, tracked=())
    out = _out(capsys)
    assert rc == 0, out
    assert "project/a.md" not in out, out
    assert "stale=0" in out, out


def test_an_archived_document_is_excluded_from_the_measured_set(monkeypatch, tmp_path,
                                                                capsys):
    rc = _gate(monkeypatch, tmp_path, docs={"project/_archive/old.md": STALE_META},
               tracked=("project/_archive/old.md",))
    out = _out(capsys)
    assert rc == 0, out
    assert "project/_archive/old.md" not in out, out
    assert "stale=0" in out, out


def test_an_archived_sibling_document_is_excluded_from_the_measured_set(monkeypatch,
                                                                        tmp_path,
                                                                        capsys):
    key = "personal/lessons_learned_archive_2026-10-29.md"
    rc = _gate(monkeypatch, tmp_path, docs={key: STALE_META}, tracked=(key,))
    out = _out(capsys)
    assert rc == 0, out
    assert key not in out, out
    assert "stale=0" in out, out


def test_a_register_entry_that_names_no_tracked_document_is_an_advisory(monkeypatch,
                                                                        tmp_path,
                                                                        capsys):
    rc = _gate(monkeypatch, tmp_path, docs={"project/a.md": FRESH_META},
               tracked=("project/a.md",), register={"project/gone.md": DUE})
    out = _out(capsys)
    assert rc == 0, out
    assert "ADVISORY project/gone.md" in out, out


def test_seed_prints_a_ready_to_paste_literal(monkeypatch, tmp_path, capsys):
    rc = _gate(monkeypatch, tmp_path, docs={"project/a.md": STALE_META},
               tracked=("project/a.md",), argv=("--seed",))
    out = _out(capsys)
    assert rc == 0, out
    assert "LEGACY_ALIVE_DOCS" in out, out
    assert '"project/a.md": "' in out, out
    assert "{" in out and "}" in out, out


# --- the findings ------------------------------------------------------------


def test_an_unregistered_stale_document_fails_the_build(monkeypatch, tmp_path, capsys):
    rc = _gate(monkeypatch, tmp_path, docs={"project/a.md": STALE_META},
               tracked=("project/a.md",))
    out = _out(capsys)
    assert rc == 1, out
    assert "FAIL project/a.md" in out, out
    assert "stale=1" in out, out


def test_an_unregistered_expired_document_fails_the_build(monkeypatch, tmp_path,
                                                          capsys):
    rc = _gate(monkeypatch, tmp_path, docs={"project/a.md": EXPIRED_META},
               tracked=("project/a.md",))
    out = _out(capsys)
    assert rc == 1, out
    assert "FAIL project/a.md" in out, out
    assert "expired=1" in out, out


def test_a_finding_tells_the_author_what_to_run(monkeypatch, tmp_path, capsys):
    # The failure message is the one place an author looks: it must still name
    # the stale document AND name the remedy command (scripts/kb_reverify.py),
    # with the --no-record escape hatch for a doc at its frozen size ceiling.
    # The verdict itself is unchanged: still exit 1.
    rc = _gate(monkeypatch, tmp_path, docs={"project/a.md": STALE_META},
               tracked=("project/a.md",))
    out = _out(capsys)
    assert rc == 1, out
    assert "FAIL project/a.md" in out, out
    assert "kb_reverify" in out, out
    assert f"Fix: python -m scripts.kb_reverify {KB}/project/a.md" in out, out
    assert "--no-record" in out, out
    assert "scripts/kb_size_baseline.json" in out, out
    assert out.isascii(), out
    assert "SUMMARY: fresh=0 stale=1 expired=0 unknown=0" in out, out


def test_a_registered_document_that_is_now_fresh_must_lose_its_entry(monkeypatch,
                                                                     tmp_path, capsys):
    rc = _gate(monkeypatch, tmp_path, docs={"project/a.md": FRESH_META},
               tracked=("project/a.md",), register={"project/a.md": DUE})
    out = _out(capsys)
    assert rc == 1, out
    assert "DELETE the entry" in out, out


def test_a_registered_document_that_is_now_unknown_must_lose_its_entry(monkeypatch,
                                                                       tmp_path,
                                                                       capsys):
    rc = _gate(monkeypatch, tmp_path, docs={"project/a.md": UNKNOWN_META},
               tracked=("project/a.md",), register={"project/a.md": DUE})
    out = _out(capsys)
    assert rc == 1, out
    assert "DELETE the entry" in out, out


# --- the register's due date -------------------------------------------------


def test_a_register_entry_past_its_due_date_fails_the_build(monkeypatch, tmp_path,
                                                           capsys):
    # The due date is the point of the register: an entry whose date has passed
    # is a FAILING finding, whatever the document's own staleness says.
    rc = _gate(monkeypatch, tmp_path, docs={"project/a.md": STALE_META},
               tracked=("project/a.md",), register={"project/a.md": "2026-12-01"},
               today=dt.date(2026, 12, 25))
    out = _out(capsys)
    assert rc == 1, out
    assert "FAIL project/a.md" in out, out
    assert "registered debt EXPIRED on 2026-12-01" in out, out


def test_a_register_entry_expiring_today_is_not_expired(monkeypatch, tmp_path, capsys):
    # The due date is the LAST day the debt is tolerated: expiring today is not
    # expired, so the entry is judged by its staleness as usual -- advisory, rc 0.
    rc = _gate(monkeypatch, tmp_path, docs={"project/a.md": STALE_META},
               tracked=("project/a.md",),
               register={"project/a.md": TODAY.isoformat()}, today=TODAY)
    out = _out(capsys)
    assert rc == 0, out
    assert "EXPIRED" not in out, out
    assert "ADVISORY project/a.md" in out, out


def test_a_seed_entry_is_dated_the_register_grace_days_out(monkeypatch, tmp_path,
                                                          capsys):
    # --seed must DATE every entry, or the register becomes advice with no
    # deadline: REGISTER_GRACE_DAYS after the day the seed ran, in the dict form.
    rc = _gate(monkeypatch, tmp_path, docs={"project/a.md": STALE_META},
               tracked=("project/a.md",), argv=("--seed",), today=TODAY)
    out = _out(capsys)
    due = TODAY + dt.timedelta(days=GATE.REGISTER_GRACE_DAYS)
    assert rc == 0, out
    assert GATE.REGISTER_GRACE_DAYS == 14
    assert dt.date.fromisoformat(due.isoformat()) == due
    assert "LEGACY_ALIVE_DOCS: dict[str, str] = {" in out, out
    assert '"project/a.md": "%s",' % due.isoformat() in out, out


def test_an_expired_entry_for_an_untracked_key_still_fails(monkeypatch, tmp_path,
                                                           capsys):
    # A dangling key usually earns only an advisory -- it names no document that
    # got better. An EXPIRED one is a finding all the same: the deadline applies
    # to the declaration, not to a document this run happened to measure.
    rc = _gate(monkeypatch, tmp_path, docs={"project/a.md": FRESH_META},
               tracked=("project/a.md",), register={"project/gone.md": "2026-12-01"},
               today=dt.date(2026, 12, 25))
    out = _out(capsys)
    assert rc == 1, out
    assert "FAIL project/gone.md" in out, out
    assert "registered debt EXPIRED on 2026-12-01" in out, out
    assert "no tracked" in out, out

# --- could-not-measure: exit 2, and no SUMMARY -------------------------------


def test_a_failing_git_ls_files_is_could_not_measure(monkeypatch, tmp_path, capsys):
    rc = _gate(monkeypatch, tmp_path, docs={"project/a.md": FRESH_META},
               tracked=("project/a.md",), ls_files=lambda repo_root: (128, ""))
    out = _out(capsys)
    assert rc == 2, out
    assert "COULD NOT MEASURE" in out, out
    assert "SUMMARY" not in out, out


def test_an_unusable_git_is_could_not_measure(monkeypatch, tmp_path, capsys):
    rc = _gate(monkeypatch, tmp_path, docs={"project/a.md": FRESH_META},
               tracked=("project/a.md",), ls_files=lambda repo_root: None)
    out = _out(capsys)
    assert rc == 2, out
    assert "COULD NOT MEASURE" in out, out
    assert "SUMMARY" not in out, out


def test_a_missing_kb_root_is_could_not_measure(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(GATE, "_repo_root", lambda: tmp_path)
    rc = GATE.main([])
    out = _out(capsys)
    assert rc == 2, out
    assert "no KB root" in out, out
    assert "SUMMARY" not in out, out


# --- the settings this gate is measured by -----------------------------------


def test_the_register_is_seeded_and_keyed_by_kb_relative_paths():
    """The register holds the debt ONE real ``--seed`` run measured on 2026-12-22."""
    register = GATE.LEGACY_ALIVE_DOCS
    assert isinstance(register, dict), type(register)
    assert register, "the register is seeded from a real --seed run, not empty"
    assert all(isinstance(key, str) for key in register), register
    assert all(key.endswith(".md") for key in register), register
    assert not any(key.startswith("/") for key in register), register
    assert not any(KB in key for key in register), register
    assert not any("//" in key or ".." in key for key in register), register
    assert all(isinstance(due, str) for due in register.values()), register
    assert "dict" in str(GATE.__annotations__.get("LEGACY_ALIVE_DOCS")), \
        GATE.__annotations__.get("LEGACY_ALIVE_DOCS")
    literal = GATE.render_register_literal(["project/a.md"], DUE)
    assert '"project/a.md": "%s",' % DUE in literal, literal
    assert KB not in literal, literal


def test_the_three_exit_codes_are_the_documented_ones():
    assert (GATE.EXIT_CLEAN, GATE.EXIT_FINDINGS, GATE.EXIT_UNMEASURED) == (0, 1, 2)
    assert GATE.FINDING_STATUSES == ("stale", "expired")
    assert GATE.DEFAULT_KB_ROOT == KB
    assert GATE.ARCHIVE_DIR == "_archive"


# --- the PR gate measures GROWTH (--base) ------------------------------------


STALE_REASON = "tools/x.py changed since 2020-01-01"
FRESH_REASON = "no change since 2020-01-01"


def _verdict(key, status, reason=STALE_REASON):
    return GATE.DocVerdict(key=key, status=status, reason=reason)


def _base_of(*verdicts):
    return {verdict.key: verdict for verdict in verdicts}


def test_without_a_base_an_unregistered_stale_doc_keeps_the_old_message(capsys):
    # ``base=None`` is the absolute check: no prefix, no delta line, the message
    # byte-identical to what the gate printed before --base existed.
    rc = GATE.report([_verdict("project/a.md", "stale")], {}, today=TODAY)
    out = _out(capsys)
    assert rc == 1, out
    assert "NEW since base" not in out, out
    assert "delta" not in out, out
    assert (
        "FAIL project/a.md: stale -- tools/x.py changed since 2020-01-01. "
        "Re-verify the document and update its front matter, or add it to "
        "LEGACY_ALIVE_DOCS and explain the debt in the PR"
    ) in out, out


def test_a_doc_already_stale_at_base_is_an_advisory_not_growth(capsys):
    base = _base_of(_verdict("project/a.md", "stale"))
    rc = GATE.report([_verdict("project/a.md", "stale")], {}, today=TODAY, base=base)
    out = _out(capsys)
    assert rc == 0, out
    assert "FAIL" not in out, out
    assert "ADVISORY project/a.md: already stale at base, not growth" in out, out
    assert ("  delta     : 0 new stale doc(s) versus base, 1 already stale at base"
            in out), out


def test_a_doc_fresh_at_base_but_stale_at_head_is_new_debt(capsys):
    base = _base_of(_verdict("project/a.md", "fresh", FRESH_REASON))
    rc = GATE.report([_verdict("project/a.md", "stale")], {}, today=TODAY, base=base)
    out = _out(capsys)
    assert rc == 1, out
    assert (
        "FAIL project/a.md: stale -- NEW since base: tools/x.py changed since "
        "2020-01-01."
    ) in out, out


def test_a_new_stale_finding_with_a_base_carries_the_same_remedy(capsys):
    # --base decides WHICH findings fail, never what a failing finding says:
    # the remedy lines ride along on the growth finding too, before the
    # summary, and the exit code is still 1.
    base = _base_of(_verdict("project/a.md", "fresh", FRESH_REASON))
    rc = GATE.report([_verdict("project/a.md", "stale")], {}, today=TODAY, base=base)
    out = _out(capsys)
    assert rc == 1, out
    fails = [line for line in out.splitlines() if line.startswith("FAIL")]
    assert len(fails) == 1, out
    assert "project/a.md" in fails[0], out
    assert "kb_reverify" in out, out
    assert ("  delta     : 1 new stale doc(s) versus base" in out), out
    assert "SUMMARY: fresh=0 stale=1 expired=0 unknown=0" in out, out


def test_a_key_missing_from_the_base_mapping_is_new_debt(capsys):
    # Not measured at base at all is not "was stale at base": absent is new debt.
    base = _base_of(_verdict("project/other.md", "stale"))
    rc = GATE.report([_verdict("project/a.md", "stale")], {}, today=TODAY, base=base)
    out = _out(capsys)
    assert rc == 1, out
    assert "FAIL project/a.md: stale -- NEW since base:" in out, out
    assert ("  delta     : 1 new stale doc(s) versus base, 0 already stale at base"
            in out), out


def test_a_doc_unknown_or_absent_at_base_is_new_debt(capsys):
    absent = "absent at base: .thoughtmachine/knowledge/project/b.md @ deadbeef"
    base = _base_of(
        _verdict("project/a.md", "unknown", "no last_verified/verified_against"),
        _verdict("project/b.md", "unknown", absent),
    )
    verdicts = [_verdict("project/a.md", "stale"), _verdict("project/b.md", "stale")]
    rc = GATE.report(verdicts, {}, today=TODAY, base=base)
    out = _out(capsys)
    assert rc == 1, out
    fails = [line for line in out.splitlines() if line.startswith("FAIL")]
    assert len(fails) == 2, out
    assert all("NEW since base" in line for line in fails), out


def test_a_doc_stale_at_base_and_fresh_now_reports_debt_paid(capsys):
    base = _base_of(_verdict("project/a.md", "stale"))
    rc = GATE.report([_verdict("project/a.md", "fresh", FRESH_REASON)], {},
                     today=TODAY, base=base)
    out = _out(capsys)
    assert rc == 0, out
    assert "FAIL" not in out, out
    assert "debt paid: project/a.md is fresh now (was stale at base)" in out, out


def test_an_expired_register_entry_still_fails_with_a_base_mapping(capsys):
    # The register's due date outranks the base tolerance: an expired entry is a
    # finding whatever the base says.
    base = _base_of(_verdict("project/a.md", "stale"))
    rc = GATE.report([_verdict("project/a.md", "stale")],
                     {"project/a.md": "2026-12-01"}, today=TODAY, base=base)
    out = _out(capsys)
    assert rc == 1, out
    assert "FAIL project/a.md: registered debt EXPIRED on 2026-12-01" in out, out


def test_classify_at_measures_each_document_at_the_base_revision(tmp_path):
    # ONE fake runner dispatching on args[1]: ``show`` serves the base blob and
    # ``log`` reports what changed since the document's own last_verified date.
    repo_root = tmp_path
    kb_root = repo_root / ".thoughtmachine" / "knowledge"
    kb_root.mkdir(parents=True)
    rev = "deadbeef1234"
    calls = []

    def runner(args, cwd):
        calls.append(list(args))
        if args[1] == "show":
            if args[2].endswith("/project/a.md"):
                return 0, GATE.kb_schema.render_front_matter(STALE_META) + "body\n"
            return 128, ""
        if args[1] == "log":
            return 0, "tools/x.py\n"
        raise AssertionError(f"unexpected argv: {args}")

    verdicts = GATE.classify_at(["project/a.md", "project/gone.md"], kb_root,
                                repo_root, rev, runner=runner, today=TODAY)

    shows = [args for args in calls if args[1] == "show"]
    logs = [args for args in calls if args[1] == "log"]
    assert shows == [
        ["git", "show", f"{rev}:.thoughtmachine/knowledge/project/a.md"],
        ["git", "show", f"{rev}:.thoughtmachine/knowledge/project/gone.md"],
    ], shows
    assert logs == [["git", "log", "--since=2020-01-01", rev, "--name-only",
                     "--pretty=format:"]], logs
    assert logs[0].index(rev) == logs[0].index("--since=2020-01-01") + 1, logs

    by_key = {verdict.key: verdict for verdict in verdicts}
    assert by_key["project/a.md"].status == "stale", by_key
    gone = by_key["project/gone.md"]
    assert gone.status == "unknown", gone
    assert gone.reason.startswith("absent at base"), gone.reason


def test_resolve_commit_returns_the_sha_or_none(tmp_path):
    calls = []

    def ok(args, cwd):
        calls.append(list(args))
        return 0, "deadbeef1234\n"

    assert GATE._resolve_commit(tmp_path, "origin/dev", runner=ok) == "deadbeef1234"
    assert calls == [["git", "rev-parse", "--verify", "origin/dev^{commit}"]], calls
    assert GATE._resolve_commit(
        tmp_path, "nope", runner=lambda args, cwd: (128, "")) is None

    def boom(args, cwd):
        raise OSError("git missing")

    assert GATE._resolve_commit(tmp_path, "nope", runner=boom) is None

    calls.clear()
    assert GATE._resolve_commit(tmp_path, "", runner=ok) is None
    assert calls == [], calls


def test_read_blob_returns_the_text_at_that_revision_or_none(tmp_path):
    calls = []
    blob = "---\ntier: 2\n---\nbody\n"

    def ok(args, cwd):
        calls.append(list(args))
        return 0, blob

    assert GATE._read_blob(tmp_path, "abc1234", "docs/x.md", runner=ok) == blob
    assert calls == [["git", "show", "abc1234:docs/x.md"]], calls
    assert GATE._read_blob(
        tmp_path, "abc1234", "docs/x.md",
        runner=lambda args, cwd: (128, "")) is None


def test_an_unresolvable_base_falls_back_to_the_absolute_check(monkeypatch,
                                                               tmp_path, capsys):
    def runner(args, cwd):
        if args[1] == "rev-parse":
            return 128, ""
        return 0, "tools/x.py\n"

    rc = _gate(monkeypatch, tmp_path, docs={"project/a.md": STALE_META},
               tracked=("project/a.md",), argv=("--base", "deadbeef"),
               runner=runner)
    out = _out(capsys)
    assert rc == 1, out
    assert "BASE UNRESOLVED: deadbeef" in out, out
    assert "  base      :" not in out, out
    assert "FAIL project/a.md" in out, out
    assert "NEW since base" not in out, out
