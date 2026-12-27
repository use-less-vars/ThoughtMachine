"""Mutation guard for scripts/verify_doc_citations.py.

That checker is the only mechanical proof that every file citation in the spec
and the ledger points at a file that exists and a line that exists. A checker
that fails falsely gets switched off or rubber-stamped, so each rule it
implements needs a test that goes red when the rule is broken -- above all the
rules that are there because the naive implementation got them wrong:

  * a SHORT ``:123`` inherits a file named BEFORE it on its own line, else a file
    named earlier in its heading section. Never a file its own line merely
    mentions afterwards, and never a file an earlier TABLE ROW named (that
    mis-binding reported a ``:4660`` against a 303-line file);
  * a path is a citation only INSIDE an inline code span, so a negative mention
    in running prose is not a citation at all;
  * a code span may straddle a line break, so backtick parity is document-level,
    not per line;
  * a LEADING DOT is part of a citation only when the token is path-like:
    a dot-DIR path (`.github/workflows/ci.yml`) is a citation and sets the
    SHORT baseline, while a dot-prefixed BARE FILENAME (`.pre-commit-config.yaml`)
    is prose and is not a citation at all;
  * a SYMBOL ``path.py::name`` is checked against that file's AST rather than
    against a line number, so refactoring above the definition cannot break it;
    an optional pinned ``:line`` must fall INSIDE the symbol, because the pin is
    there to be narrower than the symbol, and a SYMBOL naming a non-Python file
    is a failure rather than a skip (there is no AST to look the name up in);
  * a citation of a checkout-local GITIGNORED path (``.thoughtmachine/tmp/``,
    ``.worktrees/``, ``wt/``) is a LOCAL RECEIPT: named in its own bucket, never a
    failure -- and never verified either, so it is not counted as clean and
    cannot launder a genuinely missing tracked path.

Fixtures live under ``tmp_path`` and the checker is pointed at that directory as
its ``root``: the real documents change constantly and a test that asserted
their contents would rot instead of guarding the parser.

Dependency-free beyond pytest itself: no docker, no network, no vault.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import sys
import types
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CHECKER_PATH = REPO_ROOT / "scripts" / "verify_doc_citations.py"


def _load_checker():
    """Import scripts/verify_doc_citations.py by path ('scripts' is no package)."""
    spec = importlib.util.spec_from_file_location("verify_doc_citations_under_test", CHECKER_PATH)
    assert spec is not None and spec.loader is not None, f"cannot load {CHECKER_PATH}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module by name
    spec.loader.exec_module(module)
    return module


CHECKER = _load_checker()

#: The whole "repo" every case is checked against: a.py has 5 lines, sub/b.py 3.
FILES = {
    "a.py": "a1\na2\na3\na4\na5\n",
    "sub/b.py": "b1\nb2\nb3\n",
}


#: Definitions to point SYMBOL citations at. Kept out of FILES so the line-number
#: fixtures above keep their exact shapes (a.py is deliberately 5 bare lines).
#: Line numbers matter here: helper 8-9, Widget 12-19, Widget.render 15-16,
#: Widget.Inner 18-19, CONST 4-4, PAIR_A/PAIR_B 5-5, _private 22-23.
SYMBOL_FILES = {
    "mod.py": (
        '"""Fixture module for SYMBOL citations."""\n'   # 1
        "import os\n"                                    # 2
        "\n"                                             # 3
        "CONST = 1\n"                                    # 4
        "PAIR_A, PAIR_B = 1, 2\n"                        # 5
        "\n"                                             # 6
        "\n"                                             # 7
        "def helper(a, b):\n"                            # 8
        "    return a + b\n"                             # 9
        "\n"                                             # 10
        "\n"                                             # 11
        "class Widget:\n"                                # 12
        '    """A widget."""\n'                          # 13
        "\n"                                             # 14
        "    def render(self):\n"                        # 15
        "        return helper(1, 2)\n"                  # 16
        "\n"                                             # 17
        "    class Inner:\n"                             # 18
        "        pass\n"                                 # 19
        "\n"                                             # 20
        "\n"                                             # 21
        "def _private():\n"                              # 22
        "    pass\n"                                     # 23
        "\n"                                             # 24
    ),
    "notes.txt": "plain text, no AST\n",
}


def _write_tree(tmp_path: Path, files: dict) -> None:
    for name, body in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")


def _check(tmp_path: Path, files: dict, doc_text: str):
    _write_tree(tmp_path, files)
    doc = tmp_path / "docs" / "spec.md"
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text(doc_text, encoding="utf-8")
    return CHECKER.check_doc(doc, tmp_path)


def check(tmp_path: Path, doc_text: str):
    """Check ``doc_text`` against a fresh fixture tree and return the DocResult."""
    return _check(tmp_path, FILES, doc_text)


def check_symbols(tmp_path: Path, doc_text: str):
    """As ``check``, plus the Python fixture that SYMBOL citations resolve against."""
    return _check(tmp_path, {**FILES, **SYMBOL_FILES}, doc_text)


#: A hidden-directory tree. `FILES` deliberately has none: the leading-dot rule
#: is about a path whose FIRST component starts with a dot.
DOT_FILES = {
    ".github/workflows/ci.yml": "n1\nn2\nn3\n",
    ".thoughtmachine/notes.md": "t1\nt2\nt3\nt4\n",
}


def check_dots(tmp_path: Path, doc_text: str):
    """As ``check``, plus the hidden-directory tree a dot-DIR citation needs."""
    return _check(tmp_path, {**FILES, **DOT_FILES}, doc_text)


def shorts(result) -> list:
    return [c for c in result.cites if c.kind == "SHORT"]


def symbols(result) -> list:
    return [c for c in result.cites if c.kind == "SYMBOL"]


# --- MUST FAIL ---------------------------------------------------------------


def test_a_full_citation_of_a_missing_file_fails(tmp_path):
    result = check(tmp_path, "# Sec\n\nsee `ghost.py:3` for the detail\n")
    assert len(result.missing) == 1, [c.raw for c in result.missing]
    assert result.missing[0].raw == "ghost.py:3"
    assert not result.ok


def test_a_line_number_beyond_the_file_fails(tmp_path):
    # the off-by-one class: a.py has 5 lines, so :6 is a broken citation
    result = check(tmp_path, "# Sec\n\nsee `a.py:6` for the detail\n")
    assert len(result.out_of_bounds) == 1, [c.raw for c in result.out_of_bounds]
    assert result.out_of_bounds[0].raw == "a.py:6"
    assert result.out_of_bounds[0].n_lines == 5
    assert not result.ok


def test_a_short_with_no_file_in_its_section_is_unresolved(tmp_path):
    result = check(tmp_path, "# Sec\n\nsee `:2` for the detail\n")
    assert len(result.unresolved) == 1, [c.raw for c in result.unresolved]
    assert result.unresolved[0].raw == ":2"
    assert not result.ok


def test_a_table_row_does_not_inherit_from_an_earlier_row(tmp_path):
    doc = (
        "# Sec\n\n"
        "| item | where |\n"
        "| --- | --- |\n"
        "| one | `a.py:2` |\n"
        "| two | `:2` |\n"
    )
    result = check(tmp_path, doc)
    assert len(result.unresolved) == 1, [c.raw for c in result.failures]
    assert result.unresolved[0].raw == ":2"
    assert result.unresolved[0].target == ""


def test_a_prose_path_without_backticks_is_not_a_citation(tmp_path):
    # docs/CONTRACTS.md fixes the convention: a non-existent path is written
    # WITHOUT backticks, so a negative mention must not become a citation.
    result = check(tmp_path, "# Sec\n\nwe deleted missing_file.py from the tree\n")
    assert result.cites == [], [(c.kind, c.raw) for c in result.cites]
    assert not result.failures
    assert [c.raw for c in result.bare_outside_code] == ["missing_file.py"]


def test_a_symbol_the_file_does_not_define_fails(tmp_path):
    # the point of the kind: the name is looked up in the AST, so a name that is
    # not there is a failure even though the file exists and the lines are fine.
    result = check_symbols(tmp_path, "# Sec\n\nsee `mod.py::missing_symbol` for this\n")
    assert [c.raw for c in result.symbol_missing] == ["mod.py::missing_symbol"]
    assert not result.out_of_bounds, [c.raw for c in result.out_of_bounds]
    assert not result.ok


def test_a_symbol_on_a_non_python_file_fails_loudly(tmp_path):
    # there is no AST to look the name up in, so this must fail rather than skip
    result = check_symbols(tmp_path, "# Sec\n\nsee `notes.txt::CONST` for this\n")
    assert [c.raw for c in result.symbol_missing] == ["notes.txt::CONST"]
    assert "non-Python" in result.symbol_missing[0].note
    assert not result.ok


def test_a_pinned_line_outside_the_symbol_fails(tmp_path):
    # helper spans 8-9, so a pin at 1 is inside the FILE but outside the symbol:
    # the pin is there to be narrower than the symbol, never wider than it.
    result = check_symbols(tmp_path, "# Sec\n\nsee `mod.py::helper:1` for this\n")
    assert [c.raw for c in result.out_of_bounds] == ["mod.py::helper:1"]
    assert "outside symbol helper" in result.out_of_bounds[0].note
    assert not result.symbol_missing, [c.raw for c in result.symbol_missing]
    assert not result.ok


def test_a_missing_symbol_makes_the_cli_exit_one(tmp_path, monkeypatch, capsys):
    _write_tree(tmp_path, {**FILES, **SYMBOL_FILES})
    doc = tmp_path / "docs" / "spec.md"
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text("# Sec\n\nsee `mod.py::missing_symbol` for this\n", encoding="utf-8")
    real = CHECKER.check_doc
    # check_doc/main default to root=ROOT (the real repo), so point them at the
    # fixture tree; a switched-off checker would betray itself by exiting 0.
    monkeypatch.setattr(CHECKER, "check_doc", lambda d, root=None: real(d, tmp_path))
    assert CHECKER.main(["--doc", str(doc)]) == 1
    out = capsys.readouterr().out
    assert "symbols not defined: 1" in out
    assert "RESULT: FAIL" in out


# --- MUST PASS ---------------------------------------------------------------


def test_a_short_inherits_the_file_named_earlier_in_the_section(tmp_path):
    doc = "# Sec\n\nnames `a.py:1` here.\n\nlater, `:2` in a plain paragraph.\n"
    result = check(tmp_path, doc)
    assert not result.failures, [(c.raw, c.note) for c in result.failures]
    assert [c.target for c in shorts(result)] == ["a.py"]
    assert shorts(result)[0].in_bounds


def test_a_short_binds_to_a_file_named_earlier_on_its_own_line(tmp_path):
    doc = "# Sec\n\n- Files: `sub/b.py` (new helper beside `:2`)\n"
    result = check(tmp_path, doc)
    assert not result.failures, [(c.raw, c.note) for c in result.failures]
    assert [c.target for c in shorts(result)] == ["sub/b.py"]
    assert shorts(result)[0].in_bounds


def test_a_runtime_artefact_is_excluded_not_missing(tmp_path):
    result = check(tmp_path, "# Sec\n\nThe worker writes `heartbeat.json` every second.\n")
    assert not result.failures, [(c.raw, c.note) for c in result.failures]
    assert [c.raw for c in result.excluded] == ["heartbeat.json"]


def test_a_code_span_may_straddle_a_line_break(tmp_path):
    # The opening `` run is on line 3 and the closing run on line 5; the path on
    # line 4 therefore carries NO backtick of its own. Per-line parity would call
    # it prose and drop the citation -- document-level parity keeps it.
    doc = (
        "# Sec\n\n"
        "The captured evidence reads ``\n"
        "sub/b.py is not there\n"
        "`` and that is the end of it.\n"
    )
    result = check(tmp_path, doc)
    assert not result.failures, [(c.raw, c.note) for c in result.failures]
    assert [c.raw for c in result.cites] == ["sub/b.py"]
    assert result.cites[0].resolved == "sub/b.py"


def test_a_symbol_citation_of_a_module_function_passes(tmp_path):
    result = check_symbols(tmp_path, "# Sec\n\nsee `mod.py::helper` for this\n")
    assert not result.failures, [(c.raw, c.note) for c in result.failures]
    assert [(c.symbol, c.lines) for c in symbols(result)] == [("helper", (8, 9))]
    assert symbols(result)[0].resolved == "mod.py"


def test_a_dotted_symbol_citation_of_a_method_passes(tmp_path):
    doc = "# Sec\n\nsee `mod.py::Widget.render` and `mod.py::Widget.Inner` here\n"
    result = check_symbols(tmp_path, doc)
    assert not result.failures, [(c.raw, c.note) for c in result.failures]
    assert [(c.symbol, c.lines) for c in symbols(result)] == [
        ("Widget.render", (15, 16)),
        ("Widget.Inner", (18, 19)),
    ]


def test_a_symbol_citation_of_a_module_constant_passes(tmp_path):
    # an Assign target is not a def, and this is what makes a constant citable
    result = check_symbols(tmp_path, "# Sec\n\nsee `mod.py::CONST` for this\n")
    assert not result.failures, [(c.raw, c.note) for c in result.failures]
    assert [(c.symbol, c.lines) for c in symbols(result)] == [("CONST", (4, 4))]


def test_a_pinned_line_inside_the_symbol_passes(tmp_path):
    # Widget spans 12-19; the pin keeps its own line instead of taking the span
    result = check_symbols(tmp_path, "# Sec\n\nsee `mod.py::Widget:13` for this\n")
    assert not result.failures, [(c.raw, c.note) for c in result.failures]
    assert [(c.symbol, c.lines) for c in symbols(result)] == [("Widget", (13,))]


def test_the_real_ledger_cites_source_by_symbol():
    # A fixture can only prove the parser; this proves the shipped document uses
    # the kind at all, so the SYMBOL path cannot rot into dead code unnoticed.
    result = CHECKER.check_doc(REPO_ROOT / "docs" / "CONTRACTS.md", REPO_ROOT)
    assert len(result.cites) > 0
    found = symbols(result)
    assert found, "docs/CONTRACTS.md is supposed to cite source by symbol"
    broken = [(c.raw, c.note) for c in found if not (c.exists and c.in_bounds)]
    assert not broken, broken


def test_a_dot_directory_full_citation_passes(tmp_path):
    # `.github/workflows/ci.yml` has a hidden FIRST component; before the
    # leading-dot fix the whole citation was invisible to the parser.
    doc = "# Sec\n\nsee `.github/workflows/ci.yml:2` for the job\n"
    result = check_dots(tmp_path, doc)
    assert not result.failures, [(c.raw, c.note) for c in result.failures]
    assert [(c.kind, c.target, c.resolved, c.lines) for c in result.cites] == [
        ("FULL", ".github/workflows/ci.yml", ".github/workflows/ci.yml", (2,))
    ]


def test_a_dot_directory_bare_citation_passes(tmp_path):
    doc = "# Sec\n\nthe workflow lives in `.github/workflows/ci.yml`.\n"
    result = check_dots(tmp_path, doc)
    assert not result.failures, [(c.raw, c.note) for c in result.failures]
    assert [(c.kind, c.resolved) for c in result.cites] == [
        ("BARE", ".github/workflows/ci.yml")
    ]


def test_a_dot_prefixed_bare_filename_is_not_a_citation(tmp_path):
    # The false-match class the leading-dot narrowing exists to KILL: a
    # dot-prefixed filename with no directory part is prose, not a citation,
    # and resolves to nothing that could fail.
    doc = (
        "# Sec\n\n"
        "the repo has no `.pre-commit-config.yaml`, no `.events.jsonl`, no "
        "`.index_state.json` and no `.test.jsx` anywhere.\n"
    )
    result = check_dots(tmp_path, doc)
    assert result.cites == [], [(c.kind, c.raw) for c in result.cites]
    assert not result.failures, [(c.raw, c.note) for c in result.failures]


def test_a_dot_directory_is_not_matched_as_the_tail_of_a_longer_path(tmp_path):
    # `x.thoughtmachine/notes.md` is ONE token: the lead group takes all of it,
    # so neither the dot-dir tail (`.thoughtmachine/notes.md`) nor the bare tail
    # (`thoughtmachine/notes.md`) may be cited -- both would resolve to a REAL
    # fixture file and pass. The `(?<![\w./-])` lookbehind has to survive.
    doc = "# Sec\n\nsee `x.thoughtmachine/notes.md` and `zm.thoughtmachine/notes.md:2`\n"
    result = check_dots(tmp_path, doc)
    assert [c.raw for c in result.cites] == [
        "x.thoughtmachine/notes.md",
        "zm.thoughtmachine/notes.md:2",
    ]
    assert not any(c.exists for c in result.cites)


def test_a_dot_run_or_a_sentence_final_period_is_not_a_citation(tmp_path):
    doc = "# Sec\n\nsee `..` and `a.` in this sentence, nothing more.\n"
    result = check_dots(tmp_path, doc)
    assert result.cites == [], [(c.kind, c.raw) for c in result.cites]
    assert not result.failures, [(c.raw, c.note) for c in result.failures]


def test_a_dot_directory_full_citation_sets_the_short_baseline(tmp_path):
    # The headline win of the leading-dot fix. Before it the dot-dir path was
    # not extracted at all, so these SHORTs either dangled unresolved or bound
    # to the STALE `a.py` named earlier in the same section -- and passed, on a
    # line number that never meant that file.
    doc = (
        "# Sec\n\n"
        "names `a.py:1` first.\n\n"
        "- Files: `.github/workflows/ci.yml:2` (the job beside `:3`)\n\n"
        "later, `:2` in the same section.\n"
    )
    result = check_dots(tmp_path, doc)
    assert not result.failures, [(c.raw, c.note) for c in result.failures]
    assert [c.target for c in shorts(result)] == [".github/workflows/ci.yml"] * 2
    assert all(c.in_bounds for c in shorts(result))


# --- local receipts -----------------------------------------------------------
#
# A document may honestly cite a receipt that exists only in the checkout that
# wrote it -- the vault's tmp dir, or a sibling container worktree. `.gitignore`
# excludes both (`tmp/` matches `.thoughtmachine/tmp/` at any depth, `.worktrees/`
# and the root-anchored `/wt/` cover the nested checkouts), so the file is in no
# clone. "file not found in worktree" on such a path made the gate red for an
# honest doc, and the escape hatch people used was a LEGACY_RED_DOCS entry, which
# is why the bucket below exists: named and counted, never a failure -- and never
# a pass either.


def test_a_local_receipt_citation_is_named_not_failed(tmp_path):
    # The bug this bucket kills: the receipt is deliberately ABSENT from the
    # fixture tree (it lives in the author's checkout, in no clone).
    doc = "# Sec\n\nsee `.thoughtmachine/tmp/sweep.md:12` for the receipt\n"
    result = check(tmp_path, doc)
    assert not result.failures, [(c.raw, c.note) for c in result.failures]
    assert result.ok
    assert [c.raw for c in result.local_receipts] == [".thoughtmachine/tmp/sweep.md:12"]
    assert not result.missing
    assert "NOT verified" in result.local_receipts[0].note
    assert result.clean == 0, "a citation the gate did not verify is not a clean one"


def test_a_bare_local_receipt_in_a_code_span_is_a_local_receipt(tmp_path):
    doc = "# Sec\n\nwritten to `.thoughtmachine/tmp/gate_log.txt` by the sweep\n"
    result = check(tmp_path, doc)
    assert not result.failures, [(c.raw, c.note) for c in result.failures]
    assert [(c.kind, c.raw) for c in result.local_receipts] == [
        ("BARE", ".thoughtmachine/tmp/gate_log.txt")
    ]


def test_a_worktree_receipt_is_a_local_receipt_not_a_failure(tmp_path):
    # `.worktrees/` is gitignored too, so a doc may cite a sibling checkout's log.
    # The SHORT inherits the receipt path and is a receipt as well -- the bucket
    # follows the inherited target, it is not decided by how the path was written.
    doc = "# Sec\n\n- Files: `.worktrees/kb-doc-lift/log.txt:2` (the line beside `:3`)\n"
    result = check(tmp_path, doc)
    assert not result.failures, [(c.raw, c.note) for c in result.failures]
    assert [c.raw for c in result.local_receipts] == [
        ".worktrees/kb-doc-lift/log.txt:2",
        ":3",
    ]
    assert [c.target for c in shorts(result)] == [".worktrees/kb-doc-lift/log.txt"]


def test_a_missing_tracked_path_still_fails_beside_a_local_receipt(tmp_path):
    # The bucket must not launder an ordinary broken citation that happens to sit
    # on the same line as a receipt.
    doc = (
        "# Sec\n\n"
        "the receipt is `.thoughtmachine/tmp/sweep.md:3` and the source is `ghost.py:2`\n"
    )
    result = check(tmp_path, doc)
    assert [c.raw for c in result.local_receipts] == [".thoughtmachine/tmp/sweep.md:3"]
    assert [c.raw for c in result.missing] == ["ghost.py:2"]
    assert not result.ok


def test_a_local_receipt_that_exists_locally_is_still_not_verified(tmp_path):
    # The receipt IS here in this checkout, with a line the file does not have.
    # The gate makes no claim either way: "exists in MY checkout" is not "exists
    # in a clone", so it is neither a failure nor clean.
    result = _check(
        tmp_path,
        {**FILES, ".thoughtmachine/tmp/x.md": "one\ntwo\n"},
        "# Sec\n\nsee `.thoughtmachine/tmp/x.md:99` for the detail\n",
    )
    assert not result.failures, [(c.raw, c.note) for c in result.failures]
    assert not result.out_of_bounds
    assert [c.raw for c in result.local_receipts] == [".thoughtmachine/tmp/x.md:99"]
    assert result.local_receipts[0].n_lines == 0, "the file was never read"


def test_the_local_receipt_predicate_is_prefix_exact():
    # Prefix-exact, NOT `lstrip("./")`: that would eat the dot of `.thoughtmachine`
    # and turn every vault-tmp receipt back into a tracked-looking path.
    assert CHECKER.is_local_receipt(".thoughtmachine/tmp/x.md")
    assert CHECKER.is_local_receipt("./.thoughtmachine/tmp/x.md")
    assert CHECKER.is_local_receipt(".thoughtmachine/pr/body.md")
    assert CHECKER.is_local_receipt(".worktrees/y/log.txt")
    assert CHECKER.is_local_receipt("wt/y/log.txt")
    assert not CHECKER.is_local_receipt("thoughtmachine/tmp/x.md")
    assert not CHECKER.is_local_receipt(".thoughtmachine/notes.md")
    assert not CHECKER.is_local_receipt("docs/CONTRACTS.md")


def test_the_cli_names_the_local_receipt_bucket_and_exits_zero(tmp_path, monkeypatch, capsys):
    # Never silently dropped: the bucket is counted in the TOTAL block, its
    # citation sites are listed, and the run still exits 0.
    _write_tree(tmp_path, FILES)
    doc = tmp_path / "docs" / "spec.md"
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text(
        "# Sec\n\nsee `.thoughtmachine/tmp/x.md:12` for the receipt\n", encoding="utf-8"
    )
    real = CHECKER.check_doc
    monkeypatch.setattr(CHECKER, "check_doc", lambda d, root=None: real(d, tmp_path))
    assert CHECKER.main(["--doc", str(doc)]) == 0
    out = capsys.readouterr().out
    assert "local receipts     : 1" in out
    assert "LOCAL RECEIPTS" in out
    assert ".thoughtmachine/tmp/x.md:12" in out
    assert "NOT verified by this gate" in out
    assert "RESULT: OK" in out


# --- the changed-doc gate (--gate-changed) ----------------------------------
#
# The gate is a SHRINKING REGISTER, and every rule below is one a softer version
# gets wrong: a register that never shrinks turns into advice, and a gate that
# fails on a document the diff did NOT touch punishes a PR for a debt somebody
# else owes. The rules are exercised through the pure function, so no git is
# needed to test them; the fail-open path is exercised with the git runner
# monkeypatched, which is exactly what a container with no git binary looks
# like.

CONTRACTS = CHECKER.GATE_ALWAYS


def _verdicts(changed, measured_by_doc, register):
    """``gate_verdicts`` over a fixture: measure(doc) looks ``measured_by_doc`` up."""
    def measure(doc):
        return measured_by_doc.get(doc, 0)

    return CHECKER.gate_verdicts(changed, measure, register)


def _by_doc(verdicts):
    return {v.doc: v for v in verdicts}


def test_gate_passes_a_clean_unregistered_changed_doc():
    # Rule 1, the ordinary case: the PR touched a document that is clean and has
    # no register entry. It passes, silently -- no reason, no advisory.
    vs = _by_doc(_verdicts(["docs/new.md"], {"docs/new.md": 0}, {}))
    assert not vs["docs/new.md"].failed
    assert vs["docs/new.md"].reason == ""
    assert vs["docs/new.md"].advisory == ""


def test_gate_fails_an_unregistered_red_changed_doc():
    # Rule 2: a red document with no entry in the register is a FAILURE. The
    # remedy is named: fix the citations, or declare the debt.
    vs = _by_doc(_verdicts(["docs/new.md"], {"docs/new.md": 3}, {}))
    assert vs["docs/new.md"].failed
    assert "UNREGISTERED" in vs["docs/new.md"].reason
    assert "3" in vs["docs/new.md"].reason
    assert "LEGACY_RED_DOCS" in vs["docs/new.md"].reason


def test_gate_fails_a_registered_doc_that_reached_zero():
    # Rule 3: the debt is paid, so the entry is a lie -- it must be DELETED, and
    # the gate says exactly that instead of quietly passing.
    vs = _by_doc(_verdicts(["docs/red.md"], {"docs/red.md": 0}, {"docs/red.md": (4, "2027-01-10")}))
    assert vs["docs/red.md"].failed
    assert "DELETE the entry" in vs["docs/red.md"].reason


def test_gate_fails_a_registered_doc_whose_debt_grew():
    # Rule 4: the register may only go DOWN, and both numbers are named so the
    # reader does not have to open the register to see what happened.
    vs = _by_doc(_verdicts(["docs/red.md"], {"docs/red.md": 6}, {"docs/red.md": (4, "2027-01-10")}))
    assert vs["docs/red.md"].failed
    assert "6" in vs["docs/red.md"].reason and "4" in vs["docs/red.md"].reason
    assert "GREW" in vs["docs/red.md"].reason


def test_gate_passes_a_registered_doc_at_its_recorded_number():
    # Exactly on the recorded number is the tolerated state: no failure, and no
    # advisory either -- there is nothing to record that is not already recorded.
    vs = _by_doc(_verdicts(["docs/red.md"], {"docs/red.md": 4}, {"docs/red.md": (4, "2027-01-10")}))
    assert not vs["docs/red.md"].failed
    assert vs["docs/red.md"].advisory == ""


def test_gate_passes_and_advises_a_registered_doc_that_shrank():
    # Rule 5: the doc got better but is not clean. The gate passes (nobody should
    # be blocked for paying debt down) and the advisory names the number to
    # record -- re-recording stays a deliberate act, never a silent one.
    vs = _by_doc(_verdicts(["docs/red.md"], {"docs/red.md": 2}, {"docs/red.md": (5, "2027-01-10")}))
    assert not vs["docs/red.md"].failed
    assert "2" in vs["docs/red.md"].advisory
    assert "LEGACY_RED_DOCS" in vs["docs/red.md"].advisory


def test_gate_advises_on_a_registered_doc_the_diff_did_not_touch():
    # A register entry the PR did not touch is measured anyway, but it may NEVER
    # fail the gate: an untouched debt is not this PR's debt. At 0 the advisory
    # says the entry is paid and should be deleted.
    clean = _by_doc(_verdicts([], {"docs/red.md": 0}, {"docs/red.md": (4, "2027-01-10")}))
    assert not clean["docs/red.md"].failed
    assert not clean["docs/red.md"].gated
    assert "delete it" in clean["docs/red.md"].advisory

    worse = _by_doc(_verdicts([], {"docs/red.md": 9}, {"docs/red.md": (4, "2027-01-10")}))
    assert not worse["docs/red.md"].failed
    assert "advisory only" in worse["docs/red.md"].advisory


def test_gate_always_gates_contracts_and_ignores_non_docs_paths():
    # docs/CONTRACTS.md is gated on EVERY run -- an empty diff still gates it --
    # and a changed path that is not an `*.md` under docs/ is never gated.
    seen = []

    def measure(doc):
        seen.append(doc)
        return 0

    verdicts = CHECKER.gate_verdicts(
        ["scripts/verify_doc_citations.py", "docs/notes.txt", "other/x.md", "docs/a.md"],
        measure,
        {},
    )
    assert sorted(seen) == [CONTRACTS, "docs/a.md"]
    assert {v.doc for v in verdicts} == {CONTRACTS, "docs/a.md"}
    assert not any(v.failed for v in verdicts)


# --- the no-growth rule for an UNREGISTERED red document ---------------------


def test_gate_passes_an_unregistered_red_doc_that_was_worse_at_base():
    # A document nobody registered is somebody's unpaid debt: the pull request is
    # charged only for the failures IT added, so a document that was MORE red at
    # BASE passes, with an advisory naming both numbers.
    def measure(doc):
        return {"docs/new.md": 3}.get(doc, 0)

    vs = _by_doc(CHECKER.gate_verdicts(
        ["docs/new.md"], measure, {}, base_measure=lambda doc: 5))
    assert not vs["docs/new.md"].failed
    assert vs["docs/new.md"].reason == ""
    assert "still red" in vs["docs/new.md"].advisory
    assert "was 5 at base" in vs["docs/new.md"].advisory
    assert "added no failures" in vs["docs/new.md"].advisory


def test_gate_passes_an_unregistered_red_doc_unchanged_since_base():
    # head == base: this change added no failures, so it is charged none.
    def measure(doc):
        return {"docs/new.md": 3}.get(doc, 0)

    vs = _by_doc(CHECKER.gate_verdicts(
        ["docs/new.md"], measure, {}, base_measure=lambda doc: 3))
    assert not vs["docs/new.md"].failed
    assert vs["docs/new.md"].reason == ""
    assert "measured 3, was 3 at base" in vs["docs/new.md"].advisory


def test_gate_fails_an_unregistered_red_doc_whose_base_was_clean():
    # base == 0: the document was clean at BASE and this change broke it.
    def measure(doc):
        return {"docs/new.md": 2}.get(doc, 0)

    vs = _by_doc(CHECKER.gate_verdicts(
        ["docs/new.md"], measure, {}, base_measure=lambda doc: 0))
    assert vs["docs/new.md"].failed
    assert "UNREGISTERED red document: 2 failing citation(s)" in vs["docs/new.md"].reason
    assert "base" not in vs["docs/new.md"].reason


def test_gate_fails_an_unregistered_red_doc_when_the_base_cannot_be_measured():
    # An unmeasurable base is never silently read as 0 and never as equal to
    # head: the change is charged ALL of the document's failures, and the reason
    # says that the base could not be measured.
    def measure(doc):
        return {"docs/new.md": 2}.get(doc, 0)

    for base_measure in (None, lambda doc: None):
        vs = _by_doc(CHECKER.gate_verdicts(
            ["docs/new.md"], measure, {}, base_measure=base_measure))
        assert vs["docs/new.md"].failed
        assert "UNREGISTERED" in vs["docs/new.md"].reason
        assert "could NOT be measured" in vs["docs/new.md"].reason
        assert "2" in vs["docs/new.md"].reason


def test_gate_fails_a_brand_new_red_document_absent_at_base(monkeypatch):
    # A document that did not exist at BASE measures 0 there (``git show`` has no
    # such path), so a brand-new red document is charged every one of its
    # failures rather than inheriting some other document's debt.
    monkeypatch.setattr(CHECKER, "_base_resolvable", lambda base, root=None: True)
    monkeypatch.setattr(CHECKER, "_git_show", lambda base, path, runner=None: None)
    base_measure = CHECKER._base_measure_factory("deadbeef", Path("."))
    assert base_measure is not None, "a resolvable base must yield a base_measure"
    assert base_measure("docs/brand-new.md") == 0

    def measure(doc):
        return {"docs/brand-new.md": 2}.get(doc, 0)

    vs = _by_doc(CHECKER.gate_verdicts(
        ["docs/brand-new.md"], measure, {}, base_measure=base_measure))
    assert vs["docs/brand-new.md"].failed
    assert ("UNREGISTERED red document: 2 failing citation(s)"
            in vs["docs/brand-new.md"].reason)


# --- the register's DUE DATE -------------------------------------------------


def test_gate_fails_an_expired_entry_the_diff_did_not_touch():
    # The deadline is the point of the register: an entry whose date has passed
    # is a FAILING finding even though the diff never touched the document and
    # its count is exactly the recorded one.
    register = {"docs/red.md": (4, "2027-01-10")}

    def measure(doc):
        return {"docs/red.md": 4}.get(doc, 0)

    vs = _by_doc(CHECKER.gate_verdicts(
        [], measure, register, today=dt.date(2027, 1, 11)))
    assert vs["docs/red.md"].failed
    assert "registered debt EXPIRED on 2027-01-10" in vs["docs/red.md"].reason
    assert not vs["docs/red.md"].gated
    assert not vs[CONTRACTS].failed


def test_gate_does_not_fail_an_entry_that_expires_today():
    # The due date is the LAST day the debt is tolerated: an entry expiring today
    # is NOT expired, so it is judged by its count as usual -- untouched it
    # passes, and touched at its recorded number it passes with no advisory.
    register = {"docs/red.md": (4, "2027-01-10")}
    today = dt.date(2027, 1, 10)

    def measure(doc):
        return {"docs/red.md": 4}.get(doc, 0)

    untouched = _by_doc(CHECKER.gate_verdicts([], measure, register, today=today))
    assert not untouched["docs/red.md"].failed
    assert untouched["docs/red.md"].reason == ""

    touched = _by_doc(CHECKER.gate_verdicts(["docs/red.md"], measure, register,
                                            today=today))
    assert not touched["docs/red.md"].failed
    assert touched["docs/red.md"].reason == ""
    assert touched["docs/red.md"].advisory == ""


def test_git_show_returns_none_when_the_runner_reports_a_failure():
    # No git binary, or a failed command: ``_git_show`` answers None instead of
    # raising, and a caller handed None FAILS the document rather than reading
    # its base count as clean.
    seen = []

    def failing_runner(argv):
        seen.append(argv)
        return None

    assert CHECKER._git_show("deadbeef", "docs/new.md", runner=failing_runner) is None
    assert seen == [("show", "deadbeef:docs/new.md")]

    ok = types.SimpleNamespace(stdout="see `ghost.py:1`\n")
    assert CHECKER._git_show("deadbeef", "docs/new.md",
                             runner=lambda argv: ok) == ok.stdout

    def measure(doc):
        return {"docs/new.md": 1}.get(doc, 0)

    vs = _by_doc(CHECKER.gate_verdicts(
        ["docs/new.md"], measure, {}, base_measure=lambda doc: None))
    assert vs["docs/new.md"].failed


def test_every_register_entry_is_a_count_and_a_due_date():
    # The register's SHAPE is load-bearing: a bare int (the old shape) is a count
    # with no deadline, and a due date this gate cannot parse counts as expired.
    register = CHECKER.LEGACY_RED_DOCS
    assert register, "the register is seeded from a real measurement, not empty"
    for doc, entry in register.items():
        assert isinstance(entry, tuple) and len(entry) == 2, (doc, entry)
        count, expires_when = entry
        assert isinstance(count, int) and not isinstance(count, bool), (doc, count)
        assert count > 0, (doc, count)
        assert isinstance(expires_when, str), (doc, expires_when)
        expiry = dt.date.fromisoformat(expires_when)   # raises if it is not a date
        assert expires_when == expiry.isoformat(), (doc, expires_when)


def test_the_cli_gate_fails_open_when_the_diff_cannot_be_computed(monkeypatch, capsys):
    # No git binary, or a BASE that is not in the clone: the gate must NOT turn
    # into a silent no-op. It gates docs/CONTRACTS.md alone, says so in a banner
    # nobody can mistake for normal output, and still exits 0 when that is clean.
    monkeypatch.setattr(CHECKER, "LEGACY_RED_DOCS", {})
    monkeypatch.setattr(CHECKER, "_git_diff_names", lambda base, root=None: None)
    monkeypatch.setattr(CHECKER, "check_doc", lambda d, root=None: types.SimpleNamespace(failures=[]))
    assert CHECKER.main(["--gate-changed", "deadbeef"]) == 0
    out = capsys.readouterr().out
    assert "the changed-doc gate did NOT apply" in out
    assert "FAIL-OPEN" in out
    assert CONTRACTS in out
    assert "RESULT: PASS" in out


def test_the_cli_gate_fails_open_when_the_git_runner_raises(monkeypatch, capsys):
    # Same path, other cause: a runner that blows up is an uncomputable diff, not
    # a crash of the gate.
    def boom(base, root=None):
        raise OSError("git: not found")

    monkeypatch.setattr(CHECKER, "LEGACY_RED_DOCS", {})
    monkeypatch.setattr(CHECKER, "_git_diff_names", boom)
    monkeypatch.setattr(CHECKER, "check_doc", lambda d, root=None: types.SimpleNamespace(failures=[]))
    assert CHECKER.main(["--gate-changed", "deadbeef"]) == 0
    out = capsys.readouterr().out
    assert "the changed-doc gate did NOT apply" in out
    assert "RESULT: PASS" in out


def test_the_cli_gate_fails_a_touched_doc_that_outgrew_its_entry(monkeypatch, capsys):
    # The end-to-end FAIL: the diff touched a registered doc and it measures one
    # failure MORE than its entry records. Both numbers appear in the output and
    # the exit code is 1.
    touched = "docs/design-worker-lifecycle.md"
    # The entry's DUE DATE is pinned out of reach: this case is about the
    # COUNT, and the calendar must not decide it.
    recorded = CHECKER.LEGACY_RED_DOCS[touched][0]
    monkeypatch.setattr(CHECKER, "LEGACY_RED_DOCS",
                        {touched: (recorded, "2999-01-01")})
    grown = recorded + 1

    def measure_this_doc(d, root=None):
        return types.SimpleNamespace(
            failures=[object()] * (grown if d.name == "design-worker-lifecycle.md" else 0)
        )

    monkeypatch.setattr(CHECKER, "_git_diff_names", lambda base, root=None: [touched])
    monkeypatch.setattr(CHECKER, "check_doc", measure_this_doc)
    assert CHECKER.main(["--gate-changed", "deadbeef"]) == 1
    out = capsys.readouterr().out
    assert "RESULT: FAIL" in out
    assert f"recorded {recorded}" in out
    assert f"measured {grown}" in out


def test_gate_changed_cannot_be_combined_with_doc(capsys):
    # Two modes, two answers: silently ignoring one of them is how a gate gets
    # run in the mode nobody meant.
    assert CHECKER.main(["--doc", "docs/CONTRACTS.md", "--gate-changed", "deadbeef"]) == 2
    assert "cannot be combined" in capsys.readouterr().out

