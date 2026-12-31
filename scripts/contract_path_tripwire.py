#!/usr/bin/env python3
"""The contract path tripwire: a changed fulfilment path must be ANSWERED for.

WHAT THIS IS
------------
``docs/CONTRACTS.md`` is a ledger of invariants. Each row names the code that
enforces the invariant (its ``**Enforcement site:**`` / ``**Enforcement sites:**``
block) and the tests that prove the enforcement is load-bearing (its
``**Mutation-proof test:**`` / ``**Mutation-proof tests:**`` block). Together
those blocks are the contract's PATH SET: the files whose change can silently
falsify the claim printed above them.

This tool turns the ledger into a machine-readable CENSUS (the path sets, the
cited symbols, the cited receipts, plus two hand-declared INDICATORS whose paths
are COMPUTED by scanning the tree) and gates a pull-request diff against it.
It does not re-measure whether the ledger is true. It answers one narrower
question: if this diff changed a file a contract names as a fulfilment path,
does the diff also carry a RECEIPT (an evidence file it touched) or an explicit
UNAFFECTED DECLARATION?

MODES
-----
``--census [--ref REF] [--out PATH]``
    Emit the census JSON (schema 1) on stdout, or to ``--out``. With ``--ref``
    the LEDGER TEXT is read from that commit (``git show REF:docs/CONTRACTS.md``)
    while the path probes still run against the working tree, so a ref census
    is a text comparison, not a tree comparison. Never gates: exit 0, or 2 when
    the ledger cannot be read at all.

``--check --base REF [--head HEAD] [--pr-body FILE] [--pr-body-env VAR]
[--declarations FILE] [--receipt PATH] [--json]``
    Gate the diff ``REF...HEAD`` against the census. ``--pr-body`` and
    ``--pr-body-env`` read the pull-request body (from a file, or from the named
    environment variable) for declaration blocks; ``--declarations`` reads the
    same declarations in JSON form. ``--json`` prints the machine report on
    stdout instead of the human one.

WHERE THE DECLARATIONS COME FROM, PER CI EVENT
---------------------------------------------
A ``pull_request`` run carries the body on the event itself, so ``--pr-body`` /
``--pr-body-env`` hand it over and NO network call is made. A ``push`` run has
no ``github.event.pull_request`` at all: that body is empty, so the declaration
blocks the merged pull request carried would simply be lost -- a push over a
mapped path its PR had answered would read as ``FAIL-unaccounted``. When
``GITHUB_EVENT_NAME`` is ``push`` this tool therefore RESOLVES the merged pull
request behind ``GITHUB_SHA`` with
``GET /repos/{GITHUB_REPOSITORY}/commits/{sha}/pulls`` (one ``urllib`` request,
read-only, token from ``GH_TOKEN``) and reads the declaration blocks out of
THAT body. No merged PR resolved, a blank sha, no token or a non-200 answer is
COULD NOT MEASURE -- exit 2, never a pass and never a silent fallback to "no
declarations". Any other event, and an unset ``GITHUB_EVENT_NAME`` (a local
run), never touches the network.

EXIT CODES (this gate FAILS CLOSED: 2 is NEVER a pass)
------------------------------------------------------
0   PASS -- every changed mapped file is accounted for.
1   FAIL -- a changed mapped file has no valid declaration, or a declaration is
           malformed, or an ``affected`` receipt is not in the diff, or an
           ``unaffected`` declaration has no ``file:`` scope on an entry that
           maps more than one changed mapped path.
2   COULD NOT MEASURE, or a usage error -- the diff, the base sha, the head sha,
           the ledger, or (on a push event) the merged pull request behind the
           pushed sha could not be read. ``scripts/verify_doc_citations.py``
           fails OPEN to ``docs/CONTRACTS.md`` when its diff is uncomputable
           because it always has that one document to fall back on. This gate
           has nothing to fall back to: with no diff there is nothing to gate,
           and "measured nothing" must never be reportable as "nothing to
           declare". The workflow therefore treats 2 as a failure.

RECEIPT PATH CONVENTION
-----------------------
A check writes a deterministic JSON receipt (sorted keys, NO timestamps) to
``--receipt``, default ``.thoughtmachine/pr/contract-path-tripwire-receipt.json``
-- a GITIGNORED, checkout-local path (``.gitignore`` excludes
``.thoughtmachine/pr/`` outright), so the receipt is a CI ARTIFACT and never a
tracked file: a tracked receipt left behind by an earlier run could answer for a
later diff. The fields are ``tool``, ``schema``, ``mode``, ``base``, ``head``,
``diff_digest`` (sha256 of the newline-joined sorted changed paths, so a receipt
can be matched to the diff it describes without the diff), ``changed_paths``,
``changed_mapped_files`` (``path``/``entries``/``verdict``/``detail``),
``declarations``, ``unmeasured_reason`` and ``result``
(``pass`` | ``fail`` | ``unmeasured``).

DECLARATION GRAMMAR (PR body)
-----------------------------
An HTML comment, so it is invisible where the review is read, repeatable, one
block per declaration, anywhere in the pull-request body::

    <!-- contract-path-tripwire-begin
    contract: C9
    status: unaffected
    reason: docstring-only edit; no behaviour change
    contract-path-tripwire-end -->

Keys, one ``key: value`` per line:

``contract``  REQUIRED. The entry id the declaration answers: ``C1``..``C10``
              (the ledger rows) or ``B1``/``B2`` (the indicators).
``status``    REQUIRED. ``affected`` or ``unaffected``.
``receipt``   REQUIRED for ``affected``: a path that is IN THIS DIFF (the test
              or evidence file the change came with). A receipt outside the
              diff proves nothing about this change and FAILS as one.
``reason``    REQUIRED, non-empty, for ``unaffected``.
``file``      OPTIONAL, but REQUIRED on an ``unaffected`` declaration when the
              entry it names maps MORE THAN ONE changed mapped path: a file-less
              ``unaffected`` declaration matches EVERY changed file of that
              entry, so the reason written for one file would be printed for
              another and the gate refuses it as ``FAIL-unscoped-declaration``.
              Otherwise it scopes the declaration to ONE changed path. An
              ``affected`` declaration answers for the whole entry (it names a
              receipt) and needs no ``file:``.

The same declarations may be given as JSON via ``--declarations FILE``::

    {"declarations": [{"contract": "C9", "status": "unaffected",
                       "reason": "docstring-only edit"}]}

VERDICT RULES, per changed mapped file (FIRST MATCH WINS)
--------------------------------------------------------
* any matching declaration failed validation      -> ``FAIL-malformed-declaration``
* ``affected`` whose receipt IS in the diff       -> ``PASS-receipt``
* ``affected`` whose receipt is NOT in the diff    -> ``FAIL-receipt-not-in-diff``
* ``unaffected`` with NO ``file:`` scope, on an entry that maps MORE THAN ONE
  CHANGED mapped path                             -> ``FAIL-unscoped-declaration``
* ``unaffected`` with a non-empty reason          -> ``PASS-unaffected``
* nothing matching                                 -> ``FAIL-unaccounted``

A malformed declaration fails the gate even when it matches no changed file:
the author's declaration block is broken, and a broken block must not be
readable as a pass by accident of scope.

An ``unaffected`` declaration without a ``file:`` key matches EVERY changed path
whose entry list names that contract. When the entry maps only ONE changed
mapped path the scope is unambiguous and one declaration is enough. When it
maps MORE THAN ONE, that blanket match would print a reason written about one
file as the justification for another, so the gate refuses it
(``FAIL-unscoped-declaration``) and asks for a ``file: <path>`` scope, or one
declaration per changed file. The count is over THIS run's changed mapped
paths, not over the census: an entry with twelve census paths and one changed
path is a single-file case.

WHAT THIS TOOL DOES NOT POLICE
------------------------------
* It does not verify the ledger's citations, line numbers or symbols.
  ``scripts/verify_doc_citations.py`` is that checker; this one only reuses its
  extractor to read paths out of the two blocks.
* It does not run, or judge, a receipt. A receipt is a CLAIM a reviewer checks;
  this gate only refuses silence.
* It does not gate coverage receipts' own paths. ``mapped_files`` is built from
  the PATH SETS only, so changing a cited test file is not a fulfilment-code
  change -- the tripwire fires on the code the contract names, not on its
  evidence.
* It ignores SHORT citations (``:123``) -- they name no new file -- and
  checkout-local gitignored paths (``.thoughtmachine/pr/``, ``.worktrees/``,
  ``wt/``), which can exist in no clone and therefore in no diff.
* Indicator paths come from a LEXICAL token scan over ``.py``/``.js``/``.jsx``/
  ``.ts``/``.tsx``, not from a parser: the stdlib has no JavaScript parser, so a
  name inside a comment or a string counts. A scan is a SUPERSET on purpose --
  over-inclusion costs one declaration, under-inclusion would cost the gate.
* It does not judge whether an ``unaffected`` reason is TRUE. It requires one.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

#: This checkout's root on ``sys.path`` so ``scripts.git_read`` imports whether
#: this file is run as ``python scripts/contract_path_tripwire.py``
#: (``sys.path[0]`` is ``scripts/``, not the root) or loaded by path from a
#: test.  ``scripts.git_read`` is the ONE place repository tooling may spawn
#: ``git``, read-only; this file imports no ``subprocess`` of its own, and the
#: one network call it makes (push-event PR-body resolution) is one read-only
#: ``urllib`` GET -- see ``declaration_texts_for_event``.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import git_read  # noqa: E402 - the sys.path shim above runs first
from scripts.verify_doc_citations import (  # noqa: E402
    _basename_index,
    _code_spans,
    _symbol_index,
    extract,
    verify,
)

TOOL = "contract_path_tripwire"
SCHEMA = 1

#: The ledger this census is read out of.
LEDGER_REL = "docs/CONTRACTS.md"
#: Where a check writes its receipt. GITIGNORED on purpose -- see the docstring.
RECEIPT_REL = ".thoughtmachine/pr/contract-path-tripwire-receipt.json"
#: The conventional path for declarations carried as JSON rather than in the PR
#: body. Also gitignored, for the same reason.
DECLARATIONS_REL = ".thoughtmachine/pr/contract-path-declarations.json"

# --- ledger grammar -----------------------------------------------------------

#: A ledger row: ``## Contract 9: ...``
ROW_RE = re.compile(r"^##\s+Contract\s+(\d+)\s*:\s*(.+?)\s*$")
#: A block that carries paths: the enforcement block or the mutation-proof block.
BLOCK_RE = re.compile(r"^\*\*(Enforcement sites?|Mutation-proof tests?):\*\*\s*(.*)$")
#: A block ends at the next bold-led line or the next ATX heading.
BLOCK_END_RE = re.compile(r"^\*\*")
HEADING_RE = re.compile(r"^##\s")

# --- verdicts -----------------------------------------------------------------

PASS_RECEIPT = "PASS-receipt"
PASS_UNAFFECTED = "PASS-unaffected"
FAIL_UNACCOUNTED = "FAIL-unaccounted"
FAIL_RECEIPT_NOT_IN_DIFF = "FAIL-receipt-not-in-diff"
FAIL_MALFORMED = "FAIL-malformed-declaration"
FAIL_UNSCOPED_DECLARATION = "FAIL-unscoped-declaration"

#: ``<!-- contract-path-tripwire-begin ... contract-path-tripwire-end -->``
BLOCK_HTML_RE = re.compile(
    r"<!--\s*contract-path-tripwire-begin(.*?)contract-path-tripwire-end\s*-->",
    re.DOTALL,
)

#: File suffixes an indicator scan reads.  No parser exists for the JavaScript
#: ones, so this is a token scan -- see the module docstring.
SCAN_EXTENSIONS = {".py", ".js", ".jsx", ".ts", ".tsx"}
SCAN_SKIP_DIRS = {
    ".git", "node_modules", "__pycache__", ".worktrees", ".pytest_cache",
    ".mypy_cache", "venv", ".venv", "dist", "build", "coverage",
}


def _norm(path: str) -> str:
    """A repo-relative path with forward slashes and no leading ``./``."""
    out = (path or "").replace("\\", "/").strip()
    while out.startswith("./"):
        out = out[2:]
    return out


def _looks_like_test(path: str) -> bool:
    """True when *path* is a TEST path -- the shape that makes it a receipt.

    Four spellings, because the tree uses four: a path under ``tests/`` at any
    depth (``tests/...``, ``web_ui/backend/tests/...``), a ``*.test.jsx``-style
    sibling, a ``test_*.py`` and a ``*_test.py``.  The same predicate decides
    which cited paths are COVERAGE RECEIPTS and which files an indicator scan
    skips: an indicator asks where a symbol is USED by the product, and a test
    file using it is evidence, not a fulfilment site.
    """
    p = _norm(path)
    base = p.rsplit("/", 1)[-1]
    return (p.startswith("tests/") or "/tests/" in p or ".test." in base
            or base.startswith("test_") or base.endswith("_test.py"))


# --- the census: ledger rows --------------------------------------------------


@dataclass(frozen=True)
class Indicator:
    """A hand-declared seam whose paths are COMPUTED, not copied from the ledger.

    ``chokepoints`` are (path, symbol) anchors that must exist and resolve: they
    are what makes the indicator non-vacuous.  ``scans`` are (root, symbols)
    pairs whose matching files become the rest of the path set.  The declared
    symbols are the whole specification -- a path list would rot silently, a
    symbol scan reports what the tree NOW contains.
    """

    id: str
    title: str
    chokepoints: tuple
    scans: tuple
    coverage_receipts: tuple


INDICATORS: tuple = (
    Indicator(
        id="B1",
        title="host_bash badge: one gate decides host_bash_state, every payload carries it",
        chokepoints=(
            ("security/security_gate.py", "host_bash_state"),
            ("security/security_gate.py", "host_bash_grant_enabled"),
        ),
        scans=(
            ("web_ui/backend", ("host_bash_state",)),
            ("web_ui/frontend/src", ("hostBashState",)),
        ),
        coverage_receipts=(
            "web_ui/backend/tests/test_permission_routes.py",
            "tests/test_bridge_permissions_sync.py",
            "tests/test_host_bash_state_payload_completeness.py",
        ),
    ),
    Indicator(
        id="B2",
        title="permissions control vs effective: the ceiling/provenance seam",
        chokepoints=(
            ("web_ui/backend/session_routes.py", "_ceiling_provenance"),
            ("security/security_gate.py", "get_effective_permissions"),
        ),
        scans=(
            ("web_ui/backend", ("_ceiling_provenance", "permissions_changed")),
            ("web_ui/frontend/src", ("storeEnforcedPermissions", "permissionPills")),
        ),
        coverage_receipts=(
            "web_ui/backend/tests/test_permission_routes.py",
            "web_ui/frontend/src/components/__tests__/PermissionPillLive.test.jsx",
            "web_ui/frontend/src/components/__tests__/SessionSidebar.test.jsx",
        ),
    ),
)


def _contract_rows(lines: list) -> list:
    """``(start_index, end_index, entry_id, title)`` per ``## Contract N:`` row."""
    heads = []
    for i, line in enumerate(lines):
        m = ROW_RE.match(line)
        if m:
            heads.append((i, f"C{int(m.group(1))}", m.group(2)))
    rows = []
    for k, (start, cid, title) in enumerate(heads):
        end = heads[k + 1][0] if k + 1 < len(heads) else len(lines)
        rows.append((start, end, cid, title))
    return rows


def _row_blocks(lines: list, start: int, end: int) -> list:
    """``(kind, chunk_lines)`` for every enforcement / mutation-proof block."""
    out = []
    i = start + 1
    while i < end:
        m = BLOCK_RE.match(lines[i])
        if not m:
            i += 1
            continue
        kind = "enforcement" if m.group(1).lower().startswith("enforcement") else "coverage"
        chunk = [m.group(2)]
        j = i + 1
        while j < end and not BLOCK_END_RE.match(lines[j]) and not HEADING_RE.match(lines[j]):
            chunk.append(lines[j])
            j += 1
        out.append((kind, chunk))
        i = j
    return out


def _probe_symbol(root: Path, rel: str, symbol: str) -> dict:
    """One ``{"path", "symbol", "resolved", "lines"}`` record from the AST."""
    path = root / rel
    resolved = False
    lines: list = []
    if path.is_file() and path.suffix == ".py":
        span = _symbol_index(path).get(symbol)
        if span is not None:
            resolved = True
            lines = [span[0], span[1]]
    return {"path": _norm(rel), "symbol": symbol, "resolved": resolved, "lines": lines}


def _contract_entry(lines: list, start: int, end: int, cid: str, title: str,
                    root: Path, basenames: dict) -> dict:
    """One ledger row's census entry, read out of its two path-bearing blocks."""
    path_set: set = set()
    coverage: set = set()
    symbols: list = []
    unresolved: list = []
    for _kind, chunk in _row_blocks(lines, start, end):
        cites, _bare_outside = extract(chunk, _code_spans(chunk))
        verify(cites, basenames, root)
        for c in cites:
            if c.kind == "SHORT":
                continue        # inherits its antecedent's file; names no new one
            if c.local_receipt:
                continue        # gitignored scratch: in no clone, in no diff
            path = _norm(c.resolved or c.target)
            if not path:
                continue
            if _looks_like_test(path):
                coverage.add(path)
            else:
                path_set.add(path)
            if c.kind == "SYMBOL":
                resolved = bool(c.exists) and not c.note.startswith("symbol")
                symbols.append({
                    "path": path,
                    "symbol": c.symbol,
                    "resolved": resolved,
                    "lines": list(c.lines),
                })
                if not resolved:
                    unresolved.append(f"{path}::{c.symbol}")
    missing = sorted(p for p in (path_set | coverage) if not (root / p).is_file())
    return {
        "id": cid,
        "kind": "contract",
        "title": title,
        "ledger_line": start + 1,
        "path_set": sorted(path_set),
        "symbols": symbols,
        "coverage_receipt": sorted(coverage),
        "missing_paths": missing,
        "unresolved_symbols": sorted(unresolved),
    }


def _scan_for_symbols(root: Path, scan_root: str, symbols: tuple) -> list:
    """Repo-relative paths under *scan_root* naming any of *symbols*, sorted."""
    base = root / scan_root
    if not base.is_dir():
        return []
    patterns = [
        re.compile(r"(?<![A-Za-z0-9_])" + re.escape(name) + r"(?![A-Za-z0-9_])")
        for name in symbols
    ]
    hits = set()
    for path in sorted(base.rglob("*")):
        if not path.is_file() or path.suffix not in SCAN_EXTENSIONS:
            continue
        rel = path.relative_to(root).as_posix()
        if any(part in SCAN_SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        if _looks_like_test(rel):
            continue          # a test using the symbol is evidence, not a site
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if any(p.search(text) for p in patterns):
            hits.add(rel)
    return sorted(hits)


def _indicator_entry(ind: Indicator, root: Path) -> dict:
    """One indicator's census entry: anchors probed, paths COMPUTED by scanning."""
    path_set: set = set()
    symbols: list = []
    unresolved: list = []
    for rel, symbol in ind.chokepoints:
        rec = _probe_symbol(root, rel, symbol)
        symbols.append(rec)
        if rec["resolved"]:
            path_set.add(rec["path"])
        else:
            unresolved.append(f"{rec['path']}::{symbol}")
    for scan_root, names in ind.scans:
        path_set.update(_scan_for_symbols(root, scan_root, names))
    coverage = {_norm(p) for p in ind.coverage_receipts}
    missing = sorted(p for p in (path_set | coverage) if not (root / p).is_file())
    return {
        "id": ind.id,
        "kind": "indicator",
        "title": ind.title,
        "ledger_line": None,
        "path_set": sorted(path_set),
        "symbols": symbols,
        "coverage_receipt": sorted(coverage),
        "missing_paths": missing,
        "unresolved_symbols": sorted(unresolved),
    }


def build_census(root: Path = ROOT, ledger_text: str | None = None,
                 ref: str | None = None) -> dict:
    """The census over *root*, with the ledger read from disk or from *ledger_text*.

    *root* is a parameter (not the module ``ROOT``) so a test can census a
    synthetic tree.  An indicator scan whose directory *root* does not have
    returns nothing rather than raising: a tree without ``web_ui/`` is a real
    tree, just not this one.
    """
    if ledger_text is None:
        ledger_text = (root / LEDGER_REL).read_text(encoding="utf-8")
    lines = ledger_text.splitlines()
    basenames = _basename_index(root)
    entries = [_contract_entry(lines, start, end, cid, title, root, basenames)
               for start, end, cid, title in _contract_rows(lines)]
    entries += [_indicator_entry(ind, root) for ind in INDICATORS]
    mapped: dict = {}
    for entry in entries:
        for path in entry["path_set"]:
            mapped.setdefault(path, [])
            if entry["id"] not in mapped[path]:
                mapped[path].append(entry["id"])
    #: The blast radius of the scoped-``unaffected`` rule
    #: (``FAIL-unscoped-declaration``) in one number: entries whose PATH SET
    #: names more than one file, and so could have one reason mis-printed for
    #: another file.
    multi_path_entries = sum(1 for entry in entries if len(entry["path_set"]) > 1)
    return {
        "tool": TOOL,
        "schema": SCHEMA,
        "mode": "census",
        "ref": ref,
        "ledger": {
            "path": LEDGER_REL,
            "lines": len(lines),
            "sha256": hashlib.sha256(ledger_text.encode("utf-8")).hexdigest(),
        },
        "entries": entries,
        "multi_path_entries": multi_path_entries,
        "mapped_files": {k: sorted(v) for k, v in sorted(mapped.items())},
    }


# --- declarations -------------------------------------------------------------


@dataclass
class Declaration:
    """One declaration block, parsed and (in)validated.

    ``malformed`` is empty when the declaration is usable; otherwise it is the
    reason it is not.  A malformed declaration is never dropped and never
    silently ignored -- it FAILS the gate.
    """

    entry: str = ""
    status: str = ""
    receipt: str = ""
    file: str = ""
    reason: str = ""
    source: str = ""
    malformed: str = ""


def _validate(decl: Declaration) -> Declaration:
    if not decl.entry:
        decl.malformed = "names no contract (key 'contract')"
    elif decl.status not in ("affected", "unaffected"):
        decl.malformed = (f"status {decl.status!r} is neither 'affected' nor 'unaffected'")
    elif decl.status == "affected" and not decl.receipt:
        decl.malformed = ("status 'affected' requires a 'receipt:' path -- a test or "
                          "evidence file THIS diff changed")
    elif decl.status == "unaffected" and not decl.reason:
        decl.malformed = "status 'unaffected' requires a non-empty 'reason:'"
    return decl


def _decl_from_fields(fields: dict, source: str, problems: tuple = ()) -> Declaration:
    decl = Declaration(
        entry=str(fields.get("contract", "")).strip(),
        status=str(fields.get("status", "")).strip().lower(),
        receipt=_norm(str(fields.get("receipt", ""))),
        file=_norm(str(fields.get("file", ""))),
        reason=str(fields.get("reason", "")).strip(),
        source=source,
    )
    _validate(decl)
    if problems and not decl.malformed:
        decl.malformed = "; ".join(problems)
    return decl


def parse_pr_body_declarations(text: str, source: str = "pr-body") -> list:
    """Every declaration block in one pull-request body, in document order."""
    out = []
    for m in BLOCK_HTML_RE.finditer(text or ""):
        fields: dict = {}
        problems = []
        for raw_line in m.group(1).splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if ":" not in line:
                problems.append(f"line without a 'key: value' separator: {line!r}")
                continue
            key, _, value = line.partition(":")
            fields[key.strip().lower()] = value.strip()
        out.append(_decl_from_fields(fields, source, tuple(problems)))
    return out


def parse_json_declarations(text: str, source: str = "declarations-json") -> list:
    """Declarations carried as ``{"declarations": [...]}`` (a bare list also OK)."""
    try:
        data = json.loads(text or "")
    except ValueError as exc:
        return [Declaration(source=source, malformed=f"not valid JSON: {exc}")]
    items = data.get("declarations") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return [Declaration(source=source,
                            malformed='expected {"declarations": [...]} or a list')]
    out = []
    for item in items:
        if not isinstance(item, dict):
            out.append(Declaration(source=source,
                                   malformed=f"declaration is not an object: {item!r}"))
            continue
        out.append(_decl_from_fields(item, source))
    return out


# --- the diff seam ------------------------------------------------------------


def changed_paths_between(base: str, root: Path = ROOT, head: str = "HEAD") -> list | None:
    """``git diff --name-only BASE...HEAD`` at *root*; ``None`` if unmeasurable.

    THREE dots: the diff against the MERGE BASE, so commits that landed on the
    base branch after the pull request opened are not charged to it.

    ``None`` is the COULD-NOT-MEASURE signal: git is missing, *root* is not a
    repository, *base* is blank, or *base*/*head* cannot be resolved in this
    clone (a shallow checkout lacks the base commit).  The caller decides what
    to say about it -- this function never guesses that the diff was empty,
    because an uncomputable diff and an empty diff look nothing alike to a
    reader and must not look alike here.  An argv ``git_read`` REFUSES re-raises:
    a refused argv is our bug, or a caller passing a flag-shaped ref, never a
    degraded environment.
    """
    if not str(base or "").strip():
        return None
    try:
        proc = git_read.run(("diff", "--name-only", f"{base}...{head}"), cwd=str(root))
    except (git_read.GitUnavailableError, git_read.GitCwdError):
        # No git binary, or no such directory -- both are the same fact to the
        # caller as an unresolvable ref: nothing was measured.
        return None
    if proc.returncode != 0:
        return None
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


# --- the check ----------------------------------------------------------------


def _verdict_for(path: str, entries: list, declarations: list, changed_set: set,
                 entry_changed_paths: dict) -> tuple:
    """``(verdict, detail, entry_id)`` for ONE changed mapped file.

    First match wins, in the order the module docstring states.  *entries* are
    the entry ids mapped to *path*; a declaration applies when it names one of
    them and either scopes to no file or scopes to this one.

    *entry_changed_paths* maps an entry id to THIS run's changed mapped paths of
    that entry.  It is what tells a harmless blanket ``unaffected`` declaration
    (one changed path in scope) from a mis-attributing one (several): a
    ``file:``-less ``unaffected`` declaration matches every changed path of its
    entry, so on an entry covering more than one it is refused as
    ``FAIL-unscoped-declaration``.  An ``affected`` declaration is deliberately
    NOT scoped this way: it answers for the whole entry with a receipt, which is
    the same claim whatever the number of changed files.
    """
    matching = [d for d in declarations
                if d.entry in entries and (not d.file or d.file == path)]
    malformed = [d for d in matching if d.malformed]
    affected_ok = [d for d in matching
                   if not d.malformed and d.status == "affected" and d.receipt in changed_set]
    affected_bad = [d for d in matching
                    if not d.malformed and d.status == "affected" and d.receipt not in changed_set]
    unaffected = [d for d in matching if not d.malformed and d.status == "unaffected"]
    if malformed:
        first = malformed[0]
        return (FAIL_MALFORMED,
                f"declaration for {first.entry} is malformed: {first.malformed}", first.entry)
    if affected_ok:
        first = affected_ok[0]
        return (PASS_RECEIPT,
                f"receipt {first.receipt} is in this diff (declared for {first.entry})",
                first.entry)
    if affected_bad:
        first = affected_bad[0]
        return (FAIL_RECEIPT_NOT_IN_DIFF,
                f"declared receipt {first.receipt} is NOT in this diff", first.entry)
    if unaffected:
        first = unaffected[0]
        if not first.file:
            covers = sorted(entry_changed_paths.get(first.entry, []))
            if len(covers) > 1:
                return (FAIL_UNSCOPED_DECLARATION,
                        f"declaration for {first.entry} has no 'file:' scope, so the one "
                        f"reason would answer for all {len(covers)} changed mapped paths "
                        f"of {first.entry} ({', '.join(covers)}); judging {path} -- add "
                        f"'file: {path}' to this declaration, or write one declaration "
                        f"per changed file", first.entry)
        return (PASS_UNAFFECTED, f"declared unaffected: {first.reason}", first.entry)
    return (FAIL_UNACCOUNTED,
            "no receipt and no unaffected declaration for " + "/".join(entries), "")


def _receipt_payload(report: dict, result: str) -> dict:
    return {
        "tool": TOOL,
        "schema": SCHEMA,
        "mode": "check",
        "base": report["base"],
        "head": report["head"],
        "diff_digest": report["diff_digest"],
        "changed_paths": report["changed_paths"],
        "changed_mapped_files": report["changed_mapped_files"],
        "declarations": report["declarations"],
        "unmeasured_reason": report["unmeasured_reason"],
        "result": result,
    }


def _write_receipt(payload: dict, receipt_path: Path) -> None:
    try:
        receipt_path.parent.mkdir(parents=True, exist_ok=True)
        receipt_path.write_text(json.dumps(payload, sort_keys=True, indent=2) + "\n",
                                encoding="utf-8")
    except OSError as exc:
        # A receipt this tool cannot write is worth saying out loud, but it is
        # not a verdict: the verdict has already been measured.
        print(f"WARNING: the receipt could not be written to {receipt_path}: {exc}")


def run_check(base: str, head: str = "HEAD", root: Path = ROOT, changed=None,
              declarations_texts=(), receipt_path=None, declarations_json=(),
              json_out: bool = False) -> int:
    """Gate the diff against the census.  Returns 0 / 1 / 2 (never a silent pass).

    *changed* is the injectable seam: pass the changed-path list and no git call
    is made, pass ``None`` and the real diff is measured (``None`` from the
    measurement itself is the exit-2 path).  *declarations_texts* are
    pull-request bodies, *declarations_json* are JSON declaration documents.
    """
    banner = "=" * 78
    print(banner)
    print("CONTRACT PATH TRIPWIRE -- check mode (FAILS CLOSED: exit 2 is NOT a pass)")

    if not str(base or "").strip():
        print("  base:   (blank)")
        print("  COULD NOT MEASURE: no base commit was given, so there is no diff to gate.")
        print("  A blank base means 'nothing was measured', which is never a pass.")
        print("RESULT: UNMEASURED (exit 2)")
        print(banner)
        return 2

    head = str(head or "HEAD")
    if changed is None:
        try:
            changed = changed_paths_between(base, root, head)
        except git_read.GitArgRefused as exc:
            print(f"  base:   {base}")
            print(f"  COULD NOT MEASURE: the ref was refused by the git wrapper: {exc}")
            print("RESULT: UNMEASURED (exit 2)")
            print(banner)
            return 2
        if changed is None:
            reason = (f"git diff --name-only {base}...{head} could not be computed at {root} "
                      "(no git, not a repository, or an unresolvable ref)")
            print(f"  base:   {base}")
            print(f"  head:   {head}")
            print(f"  COULD NOT MEASURE: {reason}")
            print("  An uncomputable diff is never an empty diff: this gate cannot fall back")
            print("  to an always-on document, so it reports UNMEASURED and exits 2.")
            print("RESULT: UNMEASURED (exit 2)")
            print(banner)
            if receipt_path is not None:
                _write_receipt(
                    _receipt_payload({"base": base, "head": head, "diff_digest": "",
                                      "changed_paths": [], "changed_mapped_files": [],
                                      "declarations": [], "unmeasured_reason": reason},
                                     "unmeasured"),
                    Path(receipt_path))
            return 2

    try:
        census = build_census(root)
    except OSError as exc:
        print(f"  COULD NOT MEASURE: the ledger {LEDGER_REL} could not be read at {root}: {exc}")
        print("RESULT: UNMEASURED (exit 2)")
        print(banner)
        return 2

    mapped = census["mapped_files"]
    changed_sorted = sorted(set(changed))
    changed_set = set(changed_sorted)
    hits = sorted(p for p in changed_sorted if p in mapped)

    declarations: list = []
    for text in declarations_texts:
        declarations.extend(parse_pr_body_declarations(text, "pr-body"))
    for text in declarations_json:
        declarations.extend(parse_json_declarations(text, "declarations-json"))

    # Which changed mapped paths each entry actually covers THIS run: the whole
    # input to the ``FAIL-unscoped-declaration`` rule, counted over this diff and
    # never over the census.
    entry_changed_paths: dict = {}
    for path in hits:
        for eid in mapped[path]:
            entry_changed_paths.setdefault(eid, []).append(path)

    rows = []
    for path in hits:
        verdict, detail, entry_id = _verdict_for(path, mapped[path], declarations,
                                                 changed_set, entry_changed_paths)
        rows.append({
            "path": path,
            "entries": mapped[path],
            "verdict": verdict,
            "detail": detail,
            "declaration": entry_id,
        })

    malformed = [d for d in declarations if d.malformed]
    failed = [r for r in rows if r["verdict"].startswith("FAIL")]
    result = "fail" if (failed or malformed) else "pass"

    report = {
        "base": str(base),
        "head": head,
        "diff_digest": hashlib.sha256("\n".join(changed_sorted).encode("utf-8")).hexdigest(),
        "changed_paths": changed_sorted,
        "changed_mapped_files": rows,
        "declarations": [d.__dict__ for d in declarations],
        "unmeasured_reason": None,
        "result": result,
    }

    if receipt_path is not None:
        _write_receipt(_receipt_payload(report, result), Path(receipt_path))

    if json_out:
        print(json.dumps(_receipt_payload(report, result), sort_keys=True, indent=2))
    else:
        print(f"  base:    {base}")
        print(f"  head:    {head}")
        print(f"  ledger:  {LEDGER_REL} ({census['ledger']['lines']} lines, "
              f"sha256 {census['ledger']['sha256'][:12]})")
        print(f"  changed paths: {len(changed_sorted)}")
        print(f"  mapped files among them: {len(hits)}")
        for r in rows:
            print(f"  [{'/'.join(r['entries'])}] {r['verdict']}  {r['path']} -- {r['detail']}")
        print(f"  declarations: {len(declarations)} parsed, {len(malformed)} malformed")
        for d in malformed:
            print(f"    malformed ({d.source}): {d.entry or '(no contract)'}: {d.malformed}")
        if receipt_path is not None:
            print(f"  receipt: {receipt_path}")
        if result == "pass":
            print(f"RESULT: PASS -- {len(hits)} changed mapped file(s), every one accounted for")
        else:
            print(f"RESULT: FAIL -- {len(failed)} of {len(hits)} changed mapped file(s) "
                  f"unaccounted for, {len(malformed)} malformed declaration(s)")
        print("  Declare one of these on the mapped file: an `affected` receipt that IS in")
        print("  this diff, or an `unaffected` reason -- see the module docstring grammar.")
    print(banner)
    return 0 if result == "pass" else 1


# --- declarations on a push event ---------------------------------------------

#: The ONE event whose declarations have to be RESOLVED instead of handed over.
PUSH_EVENT = "push"

#: The named layer every refusal below is reported under: a failure to obtain
#: declarations is not a verdict about the diff, so it may never read as one.
PUSH_DECLARATIONS_LAYER = "push-event PR-body resolution"

#: The event context the workflow hands over in the environment.
EVENT_ENV = "GITHUB_EVENT_NAME"
SHA_ENV = "GITHUB_SHA"
REPOSITORY_ENV = "GITHUB_REPOSITORY"
TOKEN_ENV = "GH_TOKEN"

#: Where the read-only pull-request lookup goes, and how long it may take.
GITHUB_API = "https://api.github.com"
GITHUB_TIMEOUT_S = 20.0


class DeclarationsUnavailable(Exception):
    """Declarations could not be obtained for this event at all.

    A REFUSAL, not a verdict. It is what makes a push run exit 2 instead of
    gating the diff against an empty body: an empty body parses to zero
    declarations, so a diff whose mapped files nobody answered for would PASS.
    """

    def __init__(self, layer: str, detail: str) -> None:
        super().__init__(f"{layer}: {detail}")
        self.layer = layer
        self.detail = detail


def _pr_is_merged(pull: dict) -> bool:
    """True when this pull-request object says it was merged."""
    if pull.get("merged") is True:
        return True
    return bool(str(pull.get("merged_at") or "").strip())


def _merged_pr_for_sha(pulls, sha: str):
    """The merged pull request whose merge produced *sha*, or ``None``.

    Deterministic: a PR whose ``merge_commit_sha`` IS the pushed commit first,
    then the most recently merged, then the highest number -- a squash or
    rebase merge matches no sha, so recency is what decides there.
    """
    candidates = [p for p in (pulls or []) if isinstance(p, dict) and _pr_is_merged(p)]
    exact = [p for p in candidates
             if str(p.get("merge_commit_sha") or "") == str(sha or "")]
    pool = exact or candidates
    if not pool:
        return None
    return max(pool, key=lambda p: (str(p.get("merged_at") or ""),
                                    int(p.get("number") or 0)))


def _github_commit_pulls(repository: str, token: str, sha: str,
                         timeout: float = GITHUB_TIMEOUT_S) -> list:
    """``GET /repos/{repository}/commits/{sha}/pulls``: the PRs for a commit.

    Read-only, one attempt, no retries: a lookup that cannot answer raises
    ``DeclarationsUnavailable`` and is NEVER returned as an empty list.
    """
    repo = str(repository or "").strip()
    if not repo or repo.count("/") != 1:
        raise DeclarationsUnavailable(
            PUSH_DECLARATIONS_LAYER,
            f"GITHUB_REPOSITORY ({repo or '(blank)'}) is not 'owner/repo', so the "
            "merged pull request behind this push cannot be looked up")
    if not str(token or "").strip():
        raise DeclarationsUnavailable(
            PUSH_DECLARATIONS_LAYER,
            "no API token was supplied in GH_TOKEN, and reading a merged pull "
            "request's body on a push event needs one")
    url = f"{GITHUB_API}/repos/{repo}/commits/{sha}/pulls"
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": TOOL,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 200) or 200)
            body = response.read()
    except urllib.error.HTTPError as exc:
        raise DeclarationsUnavailable(
            PUSH_DECLARATIONS_LAYER,
            f"GET {url} failed: HTTP {exc.code} {exc.reason}") from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise DeclarationsUnavailable(
            PUSH_DECLARATIONS_LAYER, f"GET {url} failed: {exc}") from exc
    if status != 200:
        raise DeclarationsUnavailable(
            PUSH_DECLARATIONS_LAYER, f"GET {url} failed: HTTP {status}")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise DeclarationsUnavailable(
            PUSH_DECLARATIONS_LAYER, f"GET {url} did not return JSON: {exc}") from exc
    if not isinstance(payload, list):
        raise DeclarationsUnavailable(
            PUSH_DECLARATIONS_LAYER,
            f"GET {url} did not return a list of pull requests "
            f"(got {type(payload).__name__})")
    return payload


def _github_pulls_fetch(sha: str) -> list:
    """The real lookup, wired to the CI environment (the seam ``main`` passes)."""
    return _github_commit_pulls(os.environ.get(REPOSITORY_ENV, ""),
                               os.environ.get(TOKEN_ENV, ""), sha)


def declaration_texts_for_event(event_name: str, sha: str, pr_body, fetch,
                                repository: str = "") -> tuple:
    """The declaration TEXTS this CI event carries. Pure: *fetch* is injected.

    ``pull_request`` / ``pull_request_target`` -- and an unset event, i.e. a
    local run -- carry their own body: the returned tuple IS that body and
    *fetch* is NEVER called, so the pull-request path makes no network call and
    behaves exactly as it did before this resolution existed. ``push`` has no
    body of its own, so the merged pull request behind *sha* is resolved and
    ITS body is returned. Every way that resolution can fail is a
    ``DeclarationsUnavailable`` refusal (exit 2): never "no declarations".
    """
    event = str(event_name or "").strip()
    if event != PUSH_EVENT:
        body = str(pr_body or "")
        return (body,) if body else ()
    head_sha = str(sha or "").strip()
    if not head_sha:
        raise DeclarationsUnavailable(
            PUSH_DECLARATIONS_LAYER,
            f"the {PUSH_EVENT} event carried no head sha (GITHUB_SHA is blank), so no "
            "merged pull request can be resolved for it")
    try:
        pulls = fetch(head_sha)
    except DeclarationsUnavailable:
        raise
    except Exception as exc:  # the seam's OWN failure is the same refusal
        raise DeclarationsUnavailable(
            PUSH_DECLARATIONS_LAYER,
            f"the pull-request lookup for commit {head_sha} failed: {exc}") from exc
    pull = _merged_pr_for_sha(pulls, head_sha)
    if pull is None:
        where = f" in {repository}" if repository else ""
        raise DeclarationsUnavailable(
            PUSH_DECLARATIONS_LAYER,
            f"no merged pull request is associated with commit {head_sha}{where}, so "
            "this push carries no declaration body to gate the diff against")
    return (str(pull.get("body") or ""),)


# --- CLI ----------------------------------------------------------------------

USAGE = (
    "usage: contract_path_tripwire.py --census [--ref REF] [--out PATH]\n"
    "       contract_path_tripwire.py --check --base REF [--head HEAD] "
    "[--pr-body FILE] [--pr-body-env VAR]\n"
    "                                  [--declarations FILE] [--receipt PATH] [--json]"
)


def _parse_args(args: list) -> tuple:
    opts = {
        "census": False, "check": False, "ref": None, "out": None, "base": None,
        "head": "HEAD", "pr_body": None, "pr_body_env": None, "declarations": None,
        "receipt": None, "json": False,
    }
    unknown: list = []
    valued = {"--ref": "ref", "--out": "out", "--base": "base", "--head": "head",
              "--pr-body": "pr_body", "--pr-body-env": "pr_body_env",
              "--declarations": "declarations", "--receipt": "receipt"}
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--census":
            opts["census"] = True
        elif arg == "--check":
            opts["check"] = True
        elif arg == "--json":
            opts["json"] = True
        elif arg in valued:
            if i + 1 >= len(args):
                unknown.append(f"{arg} requires an argument")
            else:
                opts[valued[arg]] = args[i + 1]
                i += 1
        elif "=" in arg and arg.split("=", 1)[0] in valued:
            flag, value = arg.split("=", 1)
            if not value:
                unknown.append(f"{flag}= requires an argument")
            else:
                opts[valued[flag]] = value
        else:
            unknown.append(f"unknown argument: {arg}")
        i += 1
    return opts, unknown


def _run_census(opts: dict) -> int:
    ref = opts["ref"]
    root = ROOT
    if ref:
        try:
            proc = git_read.run(("show", f"{ref}:{LEDGER_REL}"), cwd=str(root))
        except git_read.GitArgRefused as exc:
            print(f"the ref was refused by the git wrapper: {exc}")
            return 2
        except (OSError, RuntimeError) as exc:
            print(f"could not read {LEDGER_REL} at {ref}: {exc}")
            return 2
        if proc.returncode != 0:
            print(f"could not read {LEDGER_REL} at {ref}: {proc.stderr.strip()}")
            return 2
        ledger_text = proc.stdout
    else:
        ledger_path = root / LEDGER_REL
        if not ledger_path.is_file():
            print(f"the ledger is missing: {ledger_path}")
            return 2
        ledger_text = ledger_path.read_text(encoding="utf-8")

    try:
        census = build_census(root, ledger_text=ledger_text, ref=ref)
    except OSError as exc:
        print(f"the ledger could not be read: {exc}")
        return 2
    payload = json.dumps(census, sort_keys=True, indent=2)
    if opts["out"]:
        Path(opts["out"]).write_text(payload + "\n", encoding="utf-8")
        print(f"census written to {opts['out']} "
              f"({len(census['entries'])} entries, {len(census['mapped_files'])} mapped files)")
    else:
        print(payload)
    return 0


def main(argv: list | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    opts, unknown = _parse_args(args)
    if unknown:
        for message in unknown:
            print(message)
        print(USAGE)
        return 2
    if opts["census"] and opts["check"]:
        print("--census and --check are two modes; give one")
        print(USAGE)
        return 2
    if not opts["census"] and not opts["check"]:
        print("give --census (emit the census) or --check (gate a diff)")
        print(USAGE)
        return 2
    if opts["census"]:
        return _run_census(opts)

    if opts["base"] is None:
        print("--check requires --base REF (the pull-request base sha)")
        print(USAGE)
        return 2

    pr_bodies: list = []
    if opts["pr_body"]:
        try:
            pr_bodies.append(Path(opts["pr_body"]).read_text(encoding="utf-8"))
        except OSError as exc:
            print(f"the PR body could not be read from {opts['pr_body']}: {exc}")
            return 2
    env_text = os.environ.get(opts["pr_body_env"], "") if opts["pr_body_env"] else ""
    # An EMPTY PR body is not an error: a declaration is required only for a
    # changed mapped file. But a PUSH-triggered run has no body at all, so the
    # merged pull request behind GITHUB_SHA is resolved for its declarations --
    # and a push whose PR cannot be resolved is exit 2, never "nothing declared".
    try:
        pr_bodies.extend(
            declaration_texts_for_event(
                os.environ.get(EVENT_ENV, ""),
                os.environ.get(SHA_ENV, ""),
                env_text,
                _github_pulls_fetch,
                os.environ.get(REPOSITORY_ENV, ""),
            )
        )
    except DeclarationsUnavailable as exc:
        print(f"  COULD NOT MEASURE: {exc}")
        print("  An unresolved push carries no declarations, and an empty declaration set is")
        print("  never a pass: this gate reports UNMEASURED and exits 2.")
        return 2

    json_docs: list = []
    if opts["declarations"]:
        try:
            json_docs.append(Path(opts["declarations"]).read_text(encoding="utf-8"))
        except OSError as exc:
            print(f"the declarations file could not be read from {opts['declarations']}: {exc}")
            return 2

    receipt = Path(opts["receipt"]) if opts["receipt"] else ROOT / RECEIPT_REL
    return run_check(
        opts["base"],
        opts["head"],
        ROOT,
        changed=None,
        declarations_texts=tuple(pr_bodies),
        receipt_path=receipt,
        declarations_json=tuple(json_docs),
        json_out=bool(opts["json"]),
    )


if __name__ == "__main__":
    raise SystemExit(main())
