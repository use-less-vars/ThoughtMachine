#!/usr/bin/env python3
"""Mechanically verify every file citation in the given spec/doc files.

Extracted citation forms
------------------------
1. FULL   ``path/to/file.py:123`` and ``path/to/file.py:123-456``
2. SHORT  ``:123`` / ``:123-456`` -- a continuation reference that inherits the
          file path from a preceding FULL citation, or from a preceding BARE
          path that sits inside an inline code span. Three rules, in this order:

          (a) THE SAME LINE WINS, PRECEDING ONLY. If the SHORT's own line names
              a file -- a FULL citation, or a BARE path inside a code span --
              BEFORE the SHORT, the nearest such naming binds it. A file named
              AFTER the citation on the same line does NOT bind: a path trailing
              a number that cites several things is an ambiguous suffix, not an
              antecedent. A line such as ``- Files: `infra/container_manager.py`
              (new `sweep_...` beside `:5343`)`` is unambiguous to a reader, so
              it is unambiguous here.

              This is MEASURED, not a matter of taste. A nearest-AFTER fallback
              produced 7 bindings across the two documents this checker guards
              (docs/design-worker-lifecycle.md and docs/CONTRACTS.md): all 7
              failed verification, 0 resolved cleanly. docs/CONTRACTS.md:195 is
              the clearest case -- it writes ``value
              `_ceiling_fail_closed_value` `:272-278`) and pinned by
              `tests/test_ceiling_value_fail_closed.py```, where ``:272-278`` is
              the ``apply_workspace_ceiling`` range in
              ``security/security_gate.py`` (the file that section names at line
              91; 1916 lines; in bounds), yet nearest-after stole the citation
              to the 120-line test file the line merely MENTIONS at its end. The
              section is the authority for a number whose own line only mentions
              a file in passing.

          (b) THEN THE HEADING SECTION. Failing (a), the SHORT inherits the
              nearest preceding such reference in the current SECTION, which
              runs from an ATX heading (``#``..``######`` followed by a space)
              to the next heading. A blank line does NOT end a section: this
              spec names a file once and then cites ``:123`` for several
              paragraphs, and treating a blank line as a boundary made that
              legitimate style unverifiable. Inheritance never crosses a
              heading -- doing so binds a ``:123`` to a file the prose never
              named, which is exactly the false-out-of-bounds noise this checker
              exists to remove.

          (c) TABLE ROWS DO NOT INHERIT. When the SHORT sits in a Markdown table
              row (optional whitespace then ``|``), only rule (a) applies: a row
              that names no file itself is never bound to the file named by an
              earlier row. Rows in this spec routinely cite different files, and
              row-to-row inheritance silently mis-binds them (it reported a
              ``:4660`` against a 303-line file).

          A SHORT citation that none of the three rules binds stays in the
          ``unresolved`` category, which is a FAILURE like any other -- never
          dropped, never guessed.
3. BARE   a file path mentioned with no line number (``infra/container_manager.py``),
          counted as a citation ONLY when it sits inside an inline code span
          (document-level backtick parity, fence-aware: a span may legally
          straddle a line break, which is why parity is tracked across the whole
          document instead of per line). Delimiter runs pair only with a run of
          EQUAL length: docs/design-worker-lifecycle.md:38 contains unbalanced
          ```` ``stopped``` ```` markup, so a naive document-wide parity flips
          on that one row and then misreads the rest of its table. A bare path
          in running prose is NOT a
          citation: docs/CONTRACTS.md fixes the convention that a path mentioned
          as NON-EXISTENT is written WITHOUT backticks precisely so that a
          parser cannot mistake a negative mention for a citation, and this
          parser honours that convention instead of flagging the negative
          mention as a broken citation. A LEADING DOT belongs to a citation
          only when the token is path-like, i.e. carries a ``/``: a dot-DIR
          path (``.github/workflows/ci.yml``) is a citation, whereas a
          dot-prefixed BARE FILENAME inside a code span
          (``.pre-commit-config.yaml``, ``.events.jsonl``) is prose -- not a
          citation, and never the antecedent a following SHORT inherits. The
          narrowing sits in the leading group of every path regex, which
          admits an optional dot only when a ``/`` follows, so a rejected
          dot-prefixed token is a NON-match rather than a filtered-out
          citation. A bare reference containing ``/`` is
          resolved as a worktree-relative path; a bare basename is resolved by
          basename lookup anywhere in the worktree (a spec may say
          ``worker_thread.py`` for ``tools/workspace/worker_thread.py``), and
          only fails when no file of that name exists at all.
4. SYMBOL ``path/to/file.py::symbol`` -- the symbol that OWNS the behaviour,
          because a line number is not a root: it moves whenever somebody inserts
          a line above it, and it says nothing at all when the code under it is
          replaced. A dotted name follows nesting
          (``path/to/file.py::Class.method``), and the citation may PIN a line
          range that must lie inside that symbol
          (``path/to/file.py::Class.method:123-456``) when the prose is about
          those particular lines. The name is looked up in the module's AST:
          ``FunctionDef``/``AsyncFunctionDef``/``ClassDef`` by qualified dotted
          name -- and by bare name only when the module defines that name exactly
          once, so ``::start`` in a file with five ``start`` methods is a miss
          rather than a guess -- plus module-level ``Assign``/``AnnAssign``
          targets, so a constant is citable too. A HIT supplies the citation's
          line span (the symbol's first..last line), which then goes through the
          same in-bounds check as a written range; a MISS is its own failure
          category, ``symbol not defined in <path>``, never a silent pass. A
          SYMBOL citation of a non-``.py`` file is a LOUD failure: there is no AST
          to index, and accepting the name anyway would make the citation
          unfalsifiable. A SYMBOL also names its file for SHORT inheritance (rule
          1a and 1b above) -- the PATH only: a following ``:123`` cites another
          line of the same file, which the symbol's own range constrains not at
          all.

Checks per citation: (a) the file exists, (b) every cited line number lies in
1..len(file lines) -- for a SYMBOL, the line numbers it resolves to -- and (c)
for a SYMBOL, the symbol exists in that file's AST and any pinned range lies
inside it. No sampling -- every match is emitted.

Per-worker runtime artefacts written under the vault worker dir (``command.json``,
``context.json``, ``status.json``, ``heartbeat.json``) are named in the prose but
are never repo files, so the existence check does not apply to them.

A citation whose path sits in checkout-local, gitignored scratch space -- the
vault's ``.thoughtmachine/tmp/`` and ``.thoughtmachine/pr/``, an embedded
container worktree under ``.worktrees/``, or the short ``wt/`` spelling of the
same thing -- is a LOCAL RECEIPT, not a failure. ``.gitignore`` excludes all of
them (the ``tmp/`` rule covers ``.thoughtmachine/tmp/`` at any depth,
``.thoughtmachine/pr/`` is gitignored outright, and ``.worktrees/`` and the
root-anchored ``/wt/`` cover the nested checkouts), so such a file can exist in
the checkout that wrote the document and in NO clone: this gate can neither
confirm nor refute it, and reporting ``file not found in worktree`` would be the
checker blaming an honest document for the tree it happens to run in. A
local-receipt citation is therefore COUNTED and NAMED -- per citation site, in a
``local receipts`` bucket of its own, with a ``LOCAL RECEIPTS`` block in the
report -- and is never a failure and never a silent drop. It is also never a
pass: it is UNVERIFIED BY THIS GATE, and is not counted in ``clean``. Everything
else keeps the semantics above unchanged: a missing TRACKED path is a failure,
and the changed-doc gate still fails on every failure it measures.

Usage:  python3 scripts/verify_doc_citations.py [-v] [--doc PATH]...
        python3 scripts/verify_doc_citations.py --gate-changed BASE
        ``--doc`` is repeatable and accepts both ``--doc PATH`` and
        ``--doc=PATH``; with no ``--doc`` the script checks
        ``docs/design-worker-lifecycle.md``. Every named document is reported
        separately and the exit code is 1 if ANY of them fails, 0 only when all
        of them are clean. A local-receipt citation (see above) is NAMED in its
        own bucket and never changes that exit code -- it is unverified by this
        gate, not verified.

        ``--gate-changed BASE`` is the pull-request gate, not a report. It gates
        ``docs/CONTRACTS.md`` on every run, plus every ``*.md`` under ``docs/``
        that ``git diff --name-only BASE...HEAD -- docs/`` touched, and judges
        each of them against ``LEGACY_RED_DOCS`` -- the register of documents
        that were already red when the gate was turned on and whose recorded
        numbers may only go DOWN. Each entry also carries the date its debt is
        DUE, and an EXPIRED entry FAILS the gate touched or not. A registered
        document that got redder than its recorded number, and a registered
        document that has reached 0 failures (its entry must be DELETED), each
        FAIL. An UNREGISTERED red document obeys a NO-GROWTH rule instead of a
        zero rule: it FAILS when this change added failures to it (or when the
        base count could not be measured), and passes with an advisory when the
        document was already at least as red at BASE -- a pull request is
        charged for the red it created, not for the red it inherited. A
        registered document the diff did not touch is measured for an ADVISORY
        only and never fails the gate for its COUNT. When the diff cannot be
        computed (no git, BASE not in the clone, blank BASE) the gate FAILS
        OPEN: it gates ``docs/CONTRACTS.md`` alone and says so LOUDLY.
        ``--gate-changed`` cannot be combined with ``--doc``.
Exit code 0 when every citation resolves, 1 otherwise, 2 on a usage error.
"""

from __future__ import annotations

import ast
import datetime as dt
import re
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "docs" / "design-worker-lifecycle.md"

#: This checkout's root on ``sys.path`` so ``scripts.git_read`` imports whether this
#: file is run as ``python scripts/verify_doc_citations.py`` (``sys.path[0]`` is
#: ``scripts/``, not the root) or loaded by path from a test.  ``scripts.git_read``
#: is the ONE place a repository tooling script may spawn ``git``, read-only; this
#: file imports no ``subprocess`` of its own.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import git_read  # noqa: E402 - the sys.path shim above runs first

SKIP_DIRS = {".git", "node_modules", ".worktrees", "__pycache__", ".mypy_cache", ".pytest_cache", "venv", ".venv"}

# Per-worker runtime artefacts written under the vault worker dir -- named in the
# prose but never repo files, so a repo-existence check does not apply to them.
RUNTIME_ARTEFACTS = {"command.json", "context.json", "status.json", "heartbeat.json"}

#: Checkout-local, gitignored scratch prefixes -- the vault's tmp dir, the
#: embedded container worktrees, their root-anchored short spelling, and the
#: vault's PR-body scratch dir. Every one of them is excluded by .gitignore
#: (``tmp/`` matches `.thoughtmachine/tmp/` at any depth; ``.worktrees/`` and
#: ``/wt/`` cover the nested checkouts; ``.thoughtmachine/pr/`` is gitignored
#: outright), so a file under one of them can exist in THIS checkout and in no
#: clone. A citation of such a path is a LOCAL RECEIPT: named in its own
#: non-failing bucket, and never verified -- see the module docstring.
LOCAL_RECEIPT_PREFIXES = (
    ".thoughtmachine/tmp/",
    ".thoughtmachine/pr/",
    ".worktrees/",
    "wt/",
)


def is_local_receipt(path: str) -> bool:
    """True when *path* lies in checkout-local, gitignored scratch space.

    A leading ``./`` is stripped before the comparison and NOTHING else: a
    ``lstrip("./")`` would eat the dot of ``.thoughtmachine`` and turn every
    vault-tmp receipt back into a tracked-looking path.
    """
    rel = path.replace("\\", "/")
    while rel.startswith("./"):
        rel = rel[2:]
    return rel.startswith(LOCAL_RECEIPT_PREFIXES)

# --- the known-red register ---------------------------------------------------
#
# Documents under docs/ that are ALREADY red today, with the failure count they
# are red at. These entries are IOUs, not a licence:
#
# * the number recorded here may only go DOWN. A document that gets redder than
#   its own entry fails the gate and the message names both numbers, because
#   growth on borrowed time is still growth;
# * an entry must be DELETED the moment its document reaches 0 failures: a paid
#   debt that stays declared is how a ratchet turns into advice;
# * adding an entry is a debt you are asked to EXPLAIN in the pull request that
#   adds it -- the gate cannot judge whether a new red document is acceptable,
#   so the register is where a human answer gets written down;
# * EVERY ENTRY EXPIRES: beside the count sits the date the debt is DUE. Past
#   that date the entry FAILS the gate, touched or not, because a debt with no
#   deadline is a decision nobody ever revisits. An entry expiring TODAY is not
#   expired -- the date is the last day it is tolerated. Renewing an entry means
#   editing the date and saying why in the pull request.
#
# Only the changed-doc gate (``--gate-changed``) reads this map; a whole-tree run
# reports what it finds and consults nothing. docs/BRANCH_PROTECTION.md is
# deliberately absent: it was clean when the gate was turned on, and an
# unregistered document needs no entry to be gated -- touching it gates it.
# MEASURED ON A TRACKED-ONLY checkout (a worktree of tracked files = what CI
# sees), NOT the local working checkout: a doc's number can move between them.
LEGACY_RED_DOCS: dict[str, tuple[int, str]] = {
    "docs/design-worker-lifecycle.md": (9, "2027-01-10"),
    "docs/MACHINE_INVARIANTS_AND_LORE.md": (31, "2027-01-10"),
    "docs/engineer-plan-2026-12-18-resource-arc.md": (2, "2027-01-10"),
    "docs/design_permission_bins_shape.md": (12, "2027-01-10"),
    "docs/DIRECTION_2026-11-22_GEN67.md": (1, "2027-01-10"),
    "docs/mac-hardening-campaign.md": (7, "2027-01-10"),
    "docs/onboarding/GEN71_MASTER_ONBOARDING.md": (2, "2027-01-10"),
    "docs/UI_PERMISSION_TRUTH_CONTRACT.md": (4, "2027-01-10"),
    # PRE-EXISTING debt, registered 2026-12-25 at 760f1417: these five documents
    # were already red when the gate was turned on and are REGISTERED, not fixed.
    # The counts are what the checker measures now (tracked-only worktree). The
    # register is shrink-only: a count may only go DOWN -- never raise one -- and
    # the entry is deleted the moment its document measures 0.
    "docs/agent-core-spec.md": (21, "2027-01-10"),
    "docs/host-port.md": (5, "2027-01-10"),
    "docs/DESIGN_RESOURCES.md": (24, "2027-01-10"),
    "docs/onboarding/NEW_ENGINEER_HANDBOOK.md": (51, "2027-01-10"),
    "docs/operational_unknowns_2026_08_15.md": (29, "2027-01-10"),
}

#: The document the changed-doc gate checks on EVERY run, touched or not: the
#: ledger of contracts is never allowed to go unchecked.
GATE_ALWAYS = "docs/CONTRACTS.md"

# path.ext:LINE or path.ext:LINE-LINE
FULL_RE = re.compile(r"(?<![\w./-])((?:\.(?=[A-Za-z0-9_.-]*/))?[A-Za-z0-9_][A-Za-z0-9_./-]*\.[A-Za-z0-9]{1,6}):(\d+)(?:-(\d+))?")
# path.py::symbol, dotted for nesting, optionally pinned to LINE / LINE-LINE
SYMBOL_RE = re.compile(
    r"(?<![\w./-])((?:\.(?=[A-Za-z0-9_.-]*/))?[A-Za-z0-9_][A-Za-z0-9_./-]*\.[A-Za-z0-9]{1,6})"
    r"::([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)"
    r"(?::(\d+)(?:-(\d+))?)?"
)
# bare :LINE / :LINE-LINE (not part of a FULL match -- spans are filtered later)
SHORT_RE = re.compile(r"(?<![\w./:]):(\d+)(?:-(\d+))?")
# bare file reference
BARE_RE = re.compile(
    r"(?<![\w./-])((?:\.(?=[A-Za-z0-9_.-]*/))?[A-Za-z0-9_][A-Za-z0-9_./-]*\."
    r"(?:py|pyi|md|json|jsonl|js|jsx|mjs|cjs|ts|tsx|yaml|yml|toml|sh|bat|ps1|txt|cfg|ini|html|css|spec))"
    r"(?![\w/:])"
)
# Inline code spans do not cross a blank line, an ATX heading or a fenced-code
# delimiter; an ATX heading also opens a new SHORT-inheritance section.
ATX_HEADING_RE = re.compile(r"^#{1,6}\s")
FENCE_RE = re.compile(r"^\s{0,3}```")
# A Markdown table row: optional whitespace then a pipe. Rows inherit only from
# their own line -- see rule (c) in the module docstring.
TABLE_ROW_RE = re.compile(r"^\s*\|")


@dataclass
class Citation:
    doc_line: int          # line number in the spec doc
    raw: str               # citation exactly as written
    kind: str              # FULL | SHORT | SYMBOL | BARE
    target: str            # referenced path (as written / resolved for SHORT)
    symbol: str = ""       # SYMBOL only: the dotted name cited inside the file
    lines: tuple = ()      # cited line numbers (resolved span for a SYMBOL)
    resolved: str = ""     # worktree-relative path actually used
    exists: bool = False
    n_matches: int = 0     # basename matches when resolved by basename
    n_lines: int = 0
    in_bounds: bool = True
    note: str = ""
    local_receipt: bool = False   # checkout-local gitignored path: NOT verified


@dataclass
class DocResult:
    """Everything one document's run produced, with the failures pre-bucketed."""

    doc: Path
    label: str                              # display name of the document
    n_lines: int
    doc_lines: list = field(default_factory=list)
    cites: list = field(default_factory=list)
    missing: list = field(default_factory=list)
    symbol_missing: list = field(default_factory=list)
    out_of_bounds: list = field(default_factory=list)
    unresolved: list = field(default_factory=list)
    excluded: list = field(default_factory=list)
    local_receipts: list = field(default_factory=list)
    bare_outside_code: list = field(default_factory=list)

    @property
    def failures(self) -> list:
        return self.missing + self.symbol_missing + self.out_of_bounds + self.unresolved

    @property
    def clean(self) -> int:
        # A local receipt is UNVERIFIED, so it is neither a failure nor clean.
        return (len(self.cites) - len(self.failures) - len(self.excluded)
                - len(self.local_receipts))

    @property
    def ok(self) -> bool:
        return not self.failures


_BASENAME_CACHE: dict = {}


def _basename_index(root: Path = ROOT) -> dict:
    cached = _BASENAME_CACHE.get(root)
    if cached is not None:
        return cached
    index: dict = {}
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        if any(part in SKIP_DIRS for part in p.relative_to(root).parts):
            continue
        index.setdefault(p.name, []).append(p)
    _BASENAME_CACHE[root] = index
    return index


_SYMBOL_CACHE: dict = {}


def _module_symbols(tree) -> dict:
    """Map every citable name in one module's AST to its (first, last) line span.

    Definitions at any depth are keyed by their QUALIFIED dotted name, so
    ``Class.method`` reaches a method and ``Class`` the class itself. A definition
    is additionally reachable by its bare name, but only when the module defines
    that bare name exactly once -- a file with five ``start`` methods must make
    ``::start`` a miss rather than a coin flip. Module-level ``Assign`` and
    ``AnnAssign`` targets are keyed by name and span the whole statement, which is
    what makes a constant like ``DEFAULT_RUNTIME_MODE`` citable at all.
    """
    spans: dict = {}
    bare: dict = {}
    defined: dict = {}

    def walk(node, prefix: str = "") -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = f"{prefix}{child.name}"
                spans[name] = (child.lineno, child.end_lineno)
                bare[child.name] = (child.lineno, child.end_lineno)
                defined[child.name] = defined.get(child.name, 0) + 1
                walk(child, f"{name}.")
            else:
                walk(child, prefix)

    walk(tree)
    for node in tree.body:
        if isinstance(node, ast.Assign):
            names = [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names = [node.target.id]
        else:
            continue
        for name in names:
            spans[name] = (node.lineno, node.end_lineno)
    for name, span in bare.items():
        if defined[name] == 1:
            spans.setdefault(name, span)
    return spans


def _symbol_index(path: Path) -> dict:
    """The symbol spans of one Python file, parsed once and cached per path."""
    cached = _SYMBOL_CACHE.get(path)
    if cached is not None:
        return cached
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except SyntaxError:
        spans: dict = {}
    else:
        spans = _module_symbols(tree)
    _SYMBOL_CACHE[path] = spans
    return spans


def _ends_block(line: str) -> bool:
    """True for the lines an inline code span cannot cross."""
    return not line.strip() or bool(ATX_HEADING_RE.match(line)) or bool(FENCE_RE.match(line))


def _code_spans(doc_lines: list) -> list:
    """Per-line masks marking the characters that sit inside an inline code span.

    Document-level backtick parity: the state is carried across line breaks,
    because a legal code span may straddle them (a quoted multi-line
    ``NOT FOUND ...`` evidence block is one span, and per-line parity would
    misread its middle lines as prose). A run of backticks is ONE delimiter and
    pairs only with a run of the SAME length -- docs/design-worker-lifecycle.md:38
    contains unbalanced ```` ``stopped``` ```` markup, and naive document-wide
    parity (every run toggling one shared flag) flips there and silently misreads
    the rest of that table, so equal-length pairing is what keeps the mask
    honest. A fenced-code delimiter toggles the fenced state -- fence backticks
    are structural, never inline-span delimiters.
    """
    masks = [[False] * len(line) for line in doc_lines]
    open_runs: dict = {}   # run length -> (line index, column just past the opener)
    in_fence = False
    for idx, line in enumerate(doc_lines):
        if FENCE_RE.match(line):
            in_fence = not in_fence
            open_runs.clear()
            continue
        if in_fence:
            open_runs.clear()   # fenced sample code is not prose
            continue
        if _ends_block(line):
            open_runs.clear()   # a span never crosses a blank line or a heading
        i = 0
        n = len(line)
        while i < n:
            if line[i] == "`" and not (i and line[i - 1] == "\\"):
                j = i
                while j < n and line[j] == "`":
                    j += 1
                opener = open_runs.pop(j - i, None)
                if opener is None:
                    open_runs[j - i] = (idx, j)
                else:
                    o_line, o_col = opener
                    for k in range(o_line, idx + 1):
                        lo = o_col if k == o_line else 0
                        hi = i if k == idx else len(masks[k])
                        for p in range(lo, min(hi, len(masks[k]))):
                            masks[k][p] = True
                i = j
                continue
            i += 1
    return masks


def _inside_code(code_spans: list, line_index: int, pos: int) -> bool:
    if line_index >= len(code_spans):
        return False
    row = code_spans[line_index]
    return bool(row[pos]) if 0 <= pos < len(row) else False


def extract(doc_lines: list, code_spans: list) -> tuple:
    """Return (citations, bare references rejected for being outside a code span).

    SHORT binding follows the three rules in the module docstring: a naming that
    PRECEDES the SHORT on its own line wins, then the enclosing heading section,
    and a table row may bind only from its own line. A file named after the SHORT
    on the same line never binds it. A SHORT that none of the rules binds keeps
    an empty ``target``, which ``verify`` turns into an ``unresolved`` failure.
    """
    cites: list = []
    bare_outside: list = []
    section_last: str = ""

    for i, line in enumerate(doc_lines, start=1):
        if ATX_HEADING_RE.match(line):
            section_last = ""   # a heading ends the section -- nothing inherits across
        is_table_row = bool(TABLE_ROW_RE.match(line))

        # Rule (a)'s candidate namings: FULL and SYMBOL citations plus BARE paths
        # that sit inside a code span, in position order so a SHORT can take the
        # nearest PRECEDING one. Nothing after the SHORT on its own line ever
        # binds it. A SYMBOL contributes its PATH only: a following ``:123`` cites
        # another line of the same file, which the symbol's range does not bound.
        full_spans = [m.span() for m in FULL_RE.finditer(line)]
        symbol_hits = list(SYMBOL_RE.finditer(line))
        ref_spans = full_spans + [m.span() for m in symbol_hits]
        line_refs = [(m.start(), m.group(1)) for m in FULL_RE.finditer(line)]
        line_refs += [(m.start(), m.group(1)) for m in symbol_hits]
        bare_in_code = set()
        for m in BARE_RE.finditer(line):
            if any(s <= m.start() < e for s, e in ref_spans):
                continue   # the path half of a FULL citation
            if not _inside_code(code_spans, i - 1, m.start()):
                continue
            bare_in_code.add(m.start())
            if m.group(0).rsplit("/", 1)[-1] in RUNTIME_ARTEFACTS:
                continue   # names no repo file, so it is never a baseline
            line_refs.append((m.start(), m.group(0)))
        line_refs.sort()

        matches = [(m.start(), "FULL", m) for m in FULL_RE.finditer(line)]
        matches += [(m.start(), "SYMBOL", m) for m in symbol_hits]
        for m in SHORT_RE.finditer(line):
            if any(s <= m.start() < e for s, e in ref_spans):
                continue
            matches.append((m.start(), "SHORT", m))
        for m in BARE_RE.finditer(line):
            if any(s <= m.start() < e for s, e in ref_spans):
                continue
            matches.append((m.start(), "BARE", m))

        for pos, kind, m in sorted(matches, key=lambda t: t[0]):
            symbol = ""
            if kind == "FULL":
                target = m.group(1)
                nums = tuple(int(g) for g in (m.group(2), m.group(3)) if g)
                section_last = target
            elif kind == "SYMBOL":
                target = m.group(1)
                symbol = m.group(2)
                nums = tuple(int(g) for g in (m.group(3), m.group(4)) if g)
                section_last = target
            elif kind == "SHORT":
                before = [p for at, p in line_refs if at < pos]
                if before:                      # rule (a), nearest PRECEDING naming
                    target = before[-1]
                elif is_table_row:              # rule (c): rows never inherit
                    target = ""
                else:                           # rule (b): the heading section
                    target = section_last
                nums = tuple(int(g) for g in (m.group(1), m.group(2)) if g)
            else:
                cite = Citation(doc_line=i, raw=m.group(0), kind=kind, target=m.group(0), lines=())
                if m.start() not in bare_in_code:
                    bare_outside.append(cite)
                    continue
                cites.append(cite)
                # A runtime artefact names no repo file, so it never becomes the
                # section baseline a later `:123` would inherit.
                if m.group(0).rsplit("/", 1)[-1] not in RUNTIME_ARTEFACTS:
                    section_last = m.group(0)
                continue
            cites.append(Citation(doc_line=i, raw=m.group(0), kind=kind, target=target,
                                  symbol=symbol, lines=nums))
    return cites, bare_outside


def verify(cites: list, basenames: dict, root: Path = ROOT) -> None:
    cache: dict = {}
    for c in cites:
        if c.kind == "SHORT" and not c.target:
            c.exists = False
            c.in_bounds = False
            c.note = "shorthand citation with no file to inherit in its section"
            continue

        target = c.target.replace("\\", "/")
        if c.kind == "BARE" and target.rsplit("/", 1)[-1] in RUNTIME_ARTEFACTS:
            c.note = "runtime artefact (vault worker dir), not a repo file -- excluded"
            c.exists = True
            c.in_bounds = True
            c.resolved = "(runtime artefact)"
            continue
        if is_local_receipt(target):
            # Gitignored checkout-local scratch: the file may exist in the checkout
            # that wrote the document and in no clone. Neither an existence nor a
            # bounds claim can be made from here, so the citation is NAMED in its
            # own bucket and counted as neither clean nor a failure -- and it is
            # never silently dropped. No ``exists``/``in_bounds`` verdict is set.
            c.local_receipt = True
            c.resolved = target
            c.note = ("local receipt (checkout-local gitignored path) -- "
                      "NOT verified by this gate")
            continue
        candidates = [root / target]
        if "/" not in target:
            candidates = basenames.get(target, [])
            c.n_matches = len(candidates)
        found = [p for p in candidates if p.is_file()]

        if not found:
            c.exists = False
            c.in_bounds = False
            c.note = "file not found in worktree"
            continue

        path = found[0]
        c.exists = True
        c.resolved = str(path.relative_to(root))
        if path not in cache:
            cache[path] = len(path.read_text(encoding="utf-8", errors="replace").splitlines())
        c.n_lines = cache[path]

        if c.kind == "SYMBOL":
            if path.suffix != ".py":
                c.in_bounds = False
                c.note = ("symbol citation on a non-Python file -- symbols are indexed from "
                          "the AST of a *.py file, and this one has none")
                continue
            span = _symbol_index(path).get(c.symbol)
            if span is None:
                c.in_bounds = False
                c.note = f"symbol not defined in {c.resolved}"
                continue
            first, last = span
            if c.lines:
                outside = [n for n in c.lines if not (first <= n <= last)]
                if outside:
                    c.in_bounds = False
                    c.note = (f"pinned line(s) outside symbol {c.symbol} "
                              f"({first}-{last}): " + ", ".join(str(n) for n in outside))
                    continue
            else:
                c.lines = span   # the symbol's own span, checked for bounds below

        if c.lines:
            out = [n for n in c.lines if not (1 <= n <= c.n_lines)]
            c.in_bounds = not out
            if out:
                c.note = "line(s) out of bounds: " + ", ".join(str(n) for n in out)
        else:
            c.in_bounds = True  # bare reference: existence is the whole check


def _display(path: Path, root: Path = ROOT) -> str:
    try:
        return str(path.resolve().relative_to(root))
    except ValueError:
        return str(path)


def check_doc_text(text: str, doc: Path, root: Path = ROOT) -> DocResult:
    """Extract and verify every citation in one document's TEXT.

    Returns a ``DocResult`` carrying the citation list plus the ``missing``,
    ``out_of_bounds``, ``unresolved``, ``excluded`` and ``local_receipts`` buckets,
    and the bare references that were rejected for sitting outside an inline code
    span. A local receipt is a checkout-local gitignored path this gate cannot
    verify: it lands in ``local_receipts``, never in ``missing``.

    *doc* is the path the citations are read AS (the display label, and the base
    of a shorthand citation) and *root* the tree they are resolved AGAINST.  The
    two are separate so a count can be taken over text that is NOT on disk -- the
    BASE version of a document, which is what the no-growth rule of the
    changed-doc gate needs.
    """
    doc_lines = text.splitlines()
    cites, bare_outside = extract(doc_lines, _code_spans(doc_lines))
    verify(cites, _basename_index(root), root)

    unresolved = [c for c in cites if c.kind == "SHORT" and not c.target]
    excluded = [c for c in cites if c.note.startswith("runtime artefact")]
    local_receipts = [c for c in cites if c.local_receipt]
    # The note prefix separates "this symbol does not exist" from a pinned line
    # range that lies outside an existing symbol, which is an ordinary bounds
    # failure and must keep failing as one.
    symbol_missing = [c for c in cites
                      if c.kind == "SYMBOL" and c.exists and c.note.startswith("symbol")]
    missing = [c for c in cites
               if not c.exists and not c.local_receipt
               and c not in unresolved and c not in excluded]
    out_of_bounds = [c for c in cites
                     if c.exists and not c.in_bounds and c not in symbol_missing]

    return DocResult(
        doc=doc,
        label=_display(doc, root),
        n_lines=len(doc_lines),
        doc_lines=doc_lines,
        cites=cites,
        missing=missing,
        symbol_missing=symbol_missing,
        out_of_bounds=out_of_bounds,
        unresolved=unresolved,
        excluded=excluded,
        local_receipts=local_receipts,
        bare_outside_code=bare_outside,
    )


def check_doc(doc: Path, root: Path = ROOT) -> DocResult:
    """Extract and verify every citation in one document on disk."""
    return check_doc_text(doc.read_text(encoding="utf-8"), doc, root)


def _count_failures_in(text: str, rel: str, root: Path = ROOT) -> int:
    """Failure count for one document's TEXT, read as the repo-relative *rel*."""
    return len(check_doc_text(text, root / rel, root).failures)


def _show(c: Citation) -> str:
    lines = ",".join(str(n) for n in c.lines) if c.lines else "-"
    # A local receipt carries NO exists/in_bounds verdict: the gate did not look,
    # and printing "exists=N in_bounds=Y" would be a claim it never made.
    state = ("local-receipt=UNVERIFIED" if c.local_receipt
             else f"exists={'Y' if c.exists else 'N'} "
                  f"in_bounds={'Y' if c.in_bounds else 'N'}")
    return (
        f"[{c.kind:6}] doc:{c.doc_line:<4} {c.raw:<52} -> {c.resolved or c.target:<58} "
        f"lines={lines:<12} file_lines={c.n_lines:<6} "
        + state
        + (f"  # {c.note}" if c.note else "")
    )


def _report_doc(result: DocResult, verbose: bool) -> None:
    print("=" * 160)
    print(f"doc: {result.label}  ({result.n_lines} lines)")
    print(f"citations extracted: {len(result.cites)}  "
          f"(FULL={sum(c.kind == 'FULL' for c in result.cites)}, "
          f"SHORT={sum(c.kind == 'SHORT' for c in result.cites)}, "
          f"SYMBOL={sum(c.kind == 'SYMBOL' for c in result.cites)}, "
          f"BARE={sum(c.kind == 'BARE' for c in result.cites)})")
    print(f"  bare refs in prose (outside backtick spans, not citations): "
          f"{len(result.bare_outside_code)}")
    print("=" * 160)
    for c in result.cites:
        print(_show(c))
    if verbose:
        print("-" * 160)
        print("BARE refs in prose -- outside a backtick span, therefore NOT citations")
        for c in result.bare_outside_code:
            print(f"  doc:{c.doc_line}: {c.raw}")

    print("=" * 160)
    print(f"TOTAL checked: {len(result.cites)}")
    print(f"  files missing      : {len(result.missing)}")
    print(f"  symbols not defined: {len(result.symbol_missing)}")
    print(f"  lines out of bounds: {len(result.out_of_bounds)}")
    print(f"  unresolved shorthand: {len(result.unresolved)}")
    print(f"  excluded (runtime) : {len(result.excluded)}")
    print(f"  local receipts     : {len(result.local_receipts)}")
    print(f"  clean              : {result.clean}")
    if result.local_receipts:
        print("-" * 160)
        print("LOCAL RECEIPTS -- checkout-local gitignored paths, NOT verified by this "
              "gate (not failures, and not clean either)")
        for c in result.local_receipts:
            print(f"  doc:{c.doc_line}: {c.raw}   -- {c.note}")
            print(f"      | {result.doc_lines[c.doc_line - 1].strip()}")
    if result.failures:
        print("-" * 160)
        print("FAILURES (verbatim)")
        for c in result.failures:
            print(f"  doc:{c.doc_line}: {c.raw}   -- {c.note}"
                  + (f" (file has {c.n_lines} lines)" if c.n_lines else "")
                  + f"\n      | {result.doc_lines[c.doc_line - 1].strip()}")
    elif result.local_receipts:
        print(f"RESULT: OK ({result.label}) -- every TRACKED citation resolves to an "
              f"existing file with in-bounds lines, and every SYMBOL to a symbol that "
              f"file defines; {len(result.local_receipts)} local receipt citation(s) are "
              f"named above and NOT verified by this gate")
    else:
        print(f"RESULT: OK ({result.label}) -- every citation resolves to an existing "
              f"file with in-bounds lines, and every SYMBOL to a symbol that file defines")


@dataclass
class GateVerdict:
    """One document's outcome under the changed-doc gate."""

    doc: str               # repo-relative posix path
    measured: int          # failures check_doc finds right now
    recorded: int | None   # the LEGACY_RED_DOCS entry, None when unregistered
    failed: bool = False
    reason: str = ""       # why it failed (empty when it passed)
    advisory: str = ""     # a note that never fails the gate
    gated: bool = True     # False: a register entry the diff did not touch
    expires_when: str = ""  # the register entry's YYYY-MM-DD due date ("" = none)


def _register_entry_expired(expires_when: str, today: dt.date) -> bool:
    """True when a register entry's ``YYYY-MM-DD`` due date has PASSED.

    An entry that expires TODAY is NOT expired: the date is the last day the
    debt is tolerated.  A due date this gate cannot parse counts as expired --
    an entry whose deadline cannot be read is not a deadline.
    """
    try:
        return dt.date.fromisoformat(expires_when) < today
    except (TypeError, ValueError):
        return True


def _expired_reason(expires_when: str) -> str:
    """The FAIL message for a register entry the calendar has caught up with."""
    return (f"registered debt EXPIRED on {expires_when} -- re-verify the document and "
            f"delete the entry, or renew the date with a stated reason in the PR")


def _judge_unregistered_red(
    verdict: GateVerdict,
    measured: int,
    base_measure: Callable[[str], int | None] | None,
) -> None:
    """Decide what an UNREGISTERED red document costs this gate.

    The rule is NO GROWTH, not zero: a document nobody has registered yet is
    somebody's unpaid debt, and a pull request is charged only for the failures
    IT added.  So:

    * the base count could not be measured (no ``base_measure``, or it answered
      ``None``) -> FAIL, and the reason SAYS the base was unmeasurable: an
      unknown base is never silently read as 0, nor as equal to *measured*;
    * the base count was already > 0 and *measured* <= it -> PASS plus an
      advisory naming both numbers: the debt is not this change's, and this
      change did not grow it;
    * the base count was already > 0 and *measured* > it -> FAIL naming how
      many failures this change ADDED and both counts;
    * the base count was 0 (or the document is new) -> FAIL: the document was
      clean at base and this change broke it.
    """
    base = None if base_measure is None else base_measure(verdict.doc)
    verdict.failed = True
    if base is None:
        verdict.reason = (
            f"UNREGISTERED red document: {measured} failing citation(s) -- fix them, "
            f"or add an entry to LEGACY_RED_DOCS and explain the debt in the PR "
            f"(the base count could NOT be measured, so this change is charged all "
            f"{measured})"
        )
    elif base > 0 and measured <= base:
        verdict.failed = False
        verdict.advisory = (
            f"still red: measured {measured}, was {base} at base -- this change added "
            f"no failures (unregistered red debt, unchanged or improved)"
        )
    elif base > 0:
        verdict.reason = (
            f"added {measured - base} failing citation(s) (was {base} at base, now "
            f"{measured}) -- fix them or register the debt"
        )
    else:
        verdict.reason = (
            f"UNREGISTERED red document: {measured} failing citation(s) -- fix them, "
            f"or add an entry to LEGACY_RED_DOCS and explain the debt in the PR"
        )


def gate_verdicts(
    changed: Iterable[str],
    measure: Callable[[str], int],
    register: Mapping[str, tuple[int, str]],
    always: Iterable[str] = (GATE_ALWAYS,),
    today: dt.date | None = None,
    base_measure: Callable[[str], int | None] | None = None,
) -> list[GateVerdict]:
    """Apply the shrinking-register rules to the documents a PR touched.

    Pure: ``changed`` is the list of repo-relative paths the diff touched,
    ``measure`` maps one such path to its failure count, ``register`` is the map
    of tolerated (already red) documents -- each entry is
    ``(recorded_count, expires_when)``.  ``today`` is injectable so a test never
    depends on the wall clock, and ``base_measure`` maps a path to its failure
    count at BASE (``None`` when that cannot be measured).  No git and no
    filesystem -- the caller supplies all three, and ``gate_changed`` is that
    caller.

    The rules, in the order they are tested:

    * the entry has EXPIRED -> FAIL, touched or not: a debt with no deadline is
      a decision nobody ever revisits;
    * measured == 0 and NOT registered -> pass (the ordinary case);
    * measured == 0 and registered -> FAIL: the debt is paid, DELETE the entry;
    * NOT registered and measured > 0 -> the no-growth rule of
      ``_judge_unregistered_red``: FAIL when this change added the failures (or
      when the base cannot be measured), pass with an advisory when the document
      was already at least as red at BASE;
    * registered and measured > recorded -> FAIL: the debt GREW, and the message
      names BOTH numbers;
    * registered and 0 < measured < recorded -> pass plus an advisory naming the
      number to record: the ratchet only turns one way, and re-recording is a
      deliberate act, not something a green run may do silently.

    A register entry the diff did NOT touch is measured too, but cannot fail the
    gate for its COUNT -- only for having EXPIRED.  When the document is now
    clean the advisory says to delete the entry.
    """
    today = dt.date.today() if today is None else today
    gated = sorted(
        set(always) | {d for d in changed if d.startswith("docs/") and d.endswith(".md")}
    )
    verdicts: list[GateVerdict] = []
    for doc in gated:
        measured = measure(doc)
        entry = register.get(doc)
        recorded = None if entry is None else entry[0]
        expires_when = "" if entry is None else entry[1]
        verdict = GateVerdict(doc=doc, measured=measured, recorded=recorded,
                              expires_when=expires_when)
        if entry is not None and _register_entry_expired(expires_when, today):
            verdict.failed = True
            verdict.reason = _expired_reason(expires_when)
        elif measured == 0:
            if recorded is not None:
                verdict.failed = True
                verdict.reason = (
                    f"recorded in LEGACY_RED_DOCS at {recorded} failure(s) but measures 0 "
                    f"now -- DELETE the entry: a paid debt that stays declared is how a "
                    f"ratchet turns into advice"
                )
        elif recorded is None:
            _judge_unregistered_red(verdict, measured, base_measure)
        elif measured > recorded:
            verdict.failed = True
            verdict.reason = (
                f"the debt GREW: recorded {recorded}, measured {measured} failure(s) -- "
                f"LEGACY_RED_DOCS may only go down"
            )
        elif measured < recorded:
            verdict.advisory = (
                f"down from {recorded} to {measured} -- record {measured} in "
                f"LEGACY_RED_DOCS (or delete the entry once it is 0)"
            )
        verdicts.append(verdict)

    for doc in sorted(register):
        if doc in gated:
            continue
        measured = measure(doc)
        recorded, expires_when = register[doc]
        verdict = GateVerdict(doc=doc, measured=measured, recorded=recorded,
                              expires_when=expires_when, gated=False)
        if _register_entry_expired(expires_when, today):
            verdict.failed = True
            verdict.reason = _expired_reason(expires_when)
        elif measured == 0:
            verdict.advisory = ("entry is now clean (0 failures) -- delete it from "
                                "LEGACY_RED_DOCS")
        elif measured < recorded:
            verdict.advisory = (f"down from {recorded} to {measured} -- record {measured} "
                                f"in LEGACY_RED_DOCS")
        elif measured > recorded:
            verdict.advisory = (f"measured {measured} > recorded {recorded} -- the diff did "
                                f"not touch this document, so this is advisory only")
        verdicts.append(verdict)
    return verdicts


def _git_runner(root: Path = ROOT) -> Callable[[tuple], object | None]:
    """A callable running ONE read-only ``git`` argv at *root*.

    The spawn itself belongs to ``scripts.git_read`` -- the one place repository
    tooling is permitted to run ``git``, read-only -- so this module imports no
    ``subprocess`` at all.  ``None`` is the fail-open signal: git is missing,
    *root* is not a repository, or the command failed.  An argv git_read REFUSES
    re-raises: a refused argv is our bug, never a degraded environment.
    """
    def run(argv: tuple):
        try:
            # ``run()`` owns the ``git`` token; only the argv is ours.
            proc = git_read.run(argv, cwd=str(root))
        except git_read.GitArgRefused:
            # A refused argv is OUR bug, never a degraded environment: *base* is
            # the only caller-supplied token here, and a value like
            # ``--output=/x`` must be loud rather than quietly reported as "git
            # is unavailable".
            raise
        except (OSError, RuntimeError):
            # GitUnavailableError (no git binary) and GitCwdError (*root* is
            # gone) are RuntimeErrors; any other spawn failure is an OSError.
            return None
        if proc.returncode != 0:
            return None
        return proc
    return run


def _git_show(base: str, path: str, runner=None) -> str | None:
    """The text of *path* as it was at *base*; ``None`` when it cannot be read."""
    runner = _git_runner() if runner is None else runner
    proc = runner(("show", f"{base}:{path}"))
    return None if proc is None else proc.stdout


def _git_diff_names(base: str, root: Path = ROOT) -> list | None:
    """``git diff --name-only BASE...HEAD -- docs/`` at *root*; ``None`` if unusable.

    THREE dots: the diff against the MERGE BASE, so commits that landed on the
    base branch after the PR opened are not charged to the pull request.

    ``None`` is the fail-open signal: git is missing, *root* is not a repository,
    or the base commit is not in this clone (a shallow checkout does not have it).
    The caller decides what to say about it -- this function never guesses that the
    diff was empty, because an uncomputable diff and an empty diff look nothing
    alike to a reader and must not look alike here.
    """
    proc = _git_runner(root)(("diff", "--name-only", f"{base}...HEAD", "--", "docs/"))
    if proc is None:
        return None
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def _base_resolvable(base: str, root: Path = ROOT) -> bool:
    """True when *base* names a commit this clone actually has."""
    return _git_runner(root)(("rev-parse", "--verify", f"{base}^{{commit}}")) is not None


def _base_measure_factory(
    base: str, root: Path = ROOT,
) -> Callable[[str], int | None] | None:
    """A ``base_measure`` callable reading failure counts at *base*, or ``None``.

    ``None`` means the BASE TREE cannot be read at all (blank BASE, BASE not in
    this clone, no git binary), so there is no per-document base count and the
    caller must SAY so rather than guess one.

    A document that did not EXIST at *base* measures 0 there: a brand-new
    document has no base failures, and charging it the debt of some other
    document would be a fabrication.
    """
    if not base or not base.strip():
        return None
    if not _base_resolvable(base, root):
        return None
    runner = _git_runner(root)

    def base_measure(rel: str) -> int | None:
        text = _git_show(base, rel, runner)
        if text is None:
            return 0
        return _count_failures_in(text, rel, root)

    return base_measure


def _measure_failures(root: Path = ROOT) -> Callable[[str], int]:
    """The ``measure`` callable the gate uses against a real tree."""
    def measure(rel: str) -> int:
        return len(check_doc(root / rel, root).failures)
    return measure


def gate_changed(
    base: str,
    root: Path = ROOT,
    register: Mapping[str, tuple[int, str]] | None = None,
    measure: Callable[[str], int] | None = None,
) -> int:
    """The ``--gate-changed`` mode: 0 when the gate passes, 1 when it fails.

    The changed-document list comes from git; when THAT cannot be computed the
    gate FAILS OPEN and says so in a banner nobody can mistake for normal output.
    ``docs/CONTRACTS.md`` is gated either way, so failing open never turns the
    step into a no-op.

    The base failure counts come from the BASE TREE (``git show BASE:path``); a
    base that cannot be read leaves them unmeasured, which the gate then STATES
    in the reason it prints for an unregistered red document.
    """
    register = LEGACY_RED_DOCS if register is None else register
    measure = _measure_failures(root) if measure is None else measure

    changed: list | None = None
    reason = ""
    if not base or not base.strip():
        reason = "BASE is empty (this event carries no base commit)"
    else:
        try:
            names = _git_diff_names(base, root)
        except git_read.GitArgRefused:
            raise
        except (OSError, RuntimeError, ValueError):
            names = None  # a runner that blows up IS an uncomputable diff
        if names is None:
            reason = (f"`git diff --name-only {base}...HEAD -- docs/` could not be run here "
                      f"(no git binary, BASE is not in this clone, or not a git repo)")
        else:
            changed = [n for n in names
                       if n.startswith("docs/") and n.endswith(".md") and (root / n).is_file()]

    mode = "diff"
    if changed is None:
        mode = "FAIL-OPEN (docs/CONTRACTS.md only)"
        print("!" * 100)
        print("WARNING: the changed-doc gate did NOT apply -- the PR diff could not be computed.")
        print(f"  reason: {reason}")
        print("  FAILING OPEN: only docs/CONTRACTS.md is gated on this run. Any OTHER document")
        print("  this change touches is NOT checked here -- run the checker on it by hand:")
        print("  python3 scripts/verify_doc_citations.py --doc <the doc you changed>")
        print("!" * 100)
        changed = []

    print(f"gate: base={base!r} mode={mode}")
    verdicts = gate_verdicts(changed, measure, register,
                             base_measure=_base_measure_factory(base, root))
    for v in verdicts:
        state = "FAIL" if v.failed else ("PASS" if v.gated else "note")
        recorded = "-" if v.recorded is None else str(v.recorded)
        if v.expires_when:
            recorded = f"{recorded} (expires {v.expires_when})"
        print(f"{state:4}  {v.doc:<48} measured={v.measured:<4} recorded={recorded:<4}"
              + (f"  {v.reason}" if v.reason else ""))
        if v.advisory:
            print(f"      {'':<48} ADVISORY: {v.advisory}")

    failed = [v for v in verdicts if v.failed]
    gated = [v for v in verdicts if v.gated]
    print("-" * 100)
    print(f"AGGREGATE: gated={len(gated)} changed={len(changed)} "
          f"entries_measured={len(verdicts) - len(gated)} failures={len(failed)}")
    if failed:
        print("RESULT: FAIL")
        return 1
    print("RESULT: PASS")
    return 0


def _parse_args(args: list) -> tuple:
    """Hand-rolled parsing: repeatable ``--doc PATH`` / ``--doc=PATH``, ``-v``,
    and ``--gate-changed BASE`` / ``--gate-changed=BASE``."""
    verbose = False
    docs: list = []
    gate_base: str | None = None
    unknown: list = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("-v", "--verbose"):
            verbose = True
        elif arg == "--doc":
            if i + 1 >= len(args):
                unknown.append("--doc requires a PATH argument")
            else:
                docs.append(Path(args[i + 1]))
                i += 1
        elif arg.startswith("--doc="):
            value = arg.split("=", 1)[1]
            if not value:
                unknown.append("--doc= requires a PATH argument")
            else:
                docs.append(Path(value))
        elif arg == "--gate-changed":
            if i + 1 >= len(args):
                unknown.append("--gate-changed requires a BASE commit argument")
            else:
                gate_base = args[i + 1]
                i += 1
        elif arg.startswith("--gate-changed="):
            gate_base = arg.split("=", 1)[1]
        else:
            unknown.append(f"unknown argument: {arg}")
        i += 1
    return verbose, docs, gate_base, unknown


def main(argv: list | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    verbose, docs, gate_base, unknown = _parse_args(args)
    if unknown:
        for message in unknown:
            print(message)
        print("usage: verify_doc_citations.py [-v] [--doc PATH]... [--gate-changed BASE]")
        return 2
    if gate_base is not None:
        if docs:
            print("--gate-changed gates the PR diff and cannot be combined with --doc")
            print("usage: verify_doc_citations.py [-v] [--doc PATH]... [--gate-changed BASE]")
            return 2
        return gate_changed(gate_base)
    if not docs:
        docs = [DOC]

    results: list = []
    for doc in docs:
        if not doc.is_file():
            print("=" * 160)
            print(f"doc: {_display(doc)}  -- FILE NOT FOUND")
            results.append(None)
            continue
        result = check_doc(doc)
        results.append(result)
        _report_doc(result, verbose)

    print("=" * 160)
    total = sum(len(r.cites) for r in results if r is not None)
    failures = sum(len(r.failures) for r in results if r is not None)
    failures += sum(1 for r in results if r is None)
    print(f"AGGREGATE: documents={len(results)} citations={total} failures={failures}")
    receipts = sum(len(r.local_receipts) for r in results if r is not None)
    if receipts:
        print(f"LOCAL RECEIPTS: {receipts} citation(s) of checkout-local gitignored paths -- "
              f"NAMED per document above, NOT verified by this gate, and NOT failures")
    if failures:
        print("RESULT: FAIL")
        return 1
    print("RESULT: OK -- every citation in every document resolves")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
