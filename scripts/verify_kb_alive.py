#!/usr/bin/env python3
"""verify_kb_alive - the CI staleness gate over the TRACKED knowledge base.

``tools/kb_schema.py`` can answer, for ONE document's front matter, whether the
claims it makes are still good: ``stale`` (a path it declares in
``verified_against`` changed on or after ``last_verified``), ``expired`` (its
``expires_when`` date has passed), ``fresh`` (neither), or ``unknown`` (it
declares no ``last_verified``/``verified_against`` pair, or git could not
answer).  This script is that one answer turned into ONE gate: it walks the
tracked KB documents and fails the build when one of them has silently stopped
being true.

WHAT IS MEASURED
----------------
* **THE TRACKED SET ONLY**: ``git ls-files .thoughtmachine/knowledge``.  A KB
  document git does not track is invisible here on purpose - CI and a clone can
  both see exactly this set.  The cost is stated rather than hidden: the KB is
  gitignored by policy, so an untracked document is NOT measured by this gate,
  and its staleness is not "checked and passed".
* **``*.md`` only**, and **anything under ``_archive/`` is EXCLUDED**, as is an
  archived SIBLING (a basename ending ``_archive_YYYY-MM-DD.md``): an archived
  document is aged history, not current knowledge, and its expiry is not the
  build's business.
* Classification is ``kb_schema.staleness`` and nothing else.  There is no
  private date parser, no second opinion and no YAML library here, and nothing
  is imported from ``scripts/kb_audit.py`` or ``scripts/verify_doc_citations.py``
  - only the file shape they use is copied.

``unknown`` IS NOT A FINDING, AND IS NOT FRESH
----------------------------------------------
A document that declares no ``last_verified``/``verified_against`` cannot be
measured, and this gate does not pretend otherwise.  ``unknown`` never fails
the run, but it is counted and printed on its OWN line, so a green run can
never be read as "every document was checked and it is fresh".

THE REGISTER (``LEGACY_ALIVE_DOCS``)
------------------------------------
A shrink-only register of KB documents that are ALREADY stale or expired today,
keyed by KB-ROOT-RELATIVE path (``personal/lessons_learned.md``, the spelling
``scripts/kb_size_baseline.json`` uses) - the same ratchet shape
``scripts/verify_doc_citations.py`` applies to ``LEGACY_RED_DOCS``.  Each entry
carries the day it is DUE (``YYYY-MM-DD``, its ``expires_when``):

* stale/expired and NOT registered -> FAIL;
* registered, STILL stale/expired, due date not yet passed -> pass plus one
  advisory line;
* registered but now fresh or ``unknown`` -> FAIL: the debt is paid, so the
  entry must be DELETED;
* registered but its due date has PASSED -> FAIL, whether or not the document is
  tracked by this run: debt with a deadline is debt somebody must re-verify.

An entry that expires TODAY is NOT expired - the date is the last day the debt
is tolerated.  A due date this gate cannot parse counts as expired: an entry
whose deadline cannot be read is not a deadline.  ``--seed`` stamps every entry
it prints with ``today + REGISTER_GRACE_DAYS`` days, so a newly registered debt
names the day it must be re-verified by.

The register is a mapping of key to due date: the reason a document is tolerated
belongs in the pull request, not in a second column nobody reads.

**``LEGACY_ALIVE_DOCS`` IS SEEDED**, from ONE real run of
``python scripts/verify_kb_alive.py --seed`` on 2026-12-22 (which printed a
ready-to-paste literal and exited 0) - never by guessing, because a register
filled by guessing is a register that lies.  ``--seed`` remains the way to
RE-MEASURE the debt: it prints a literal and exits 0, and it never adds an entry
to the register by itself.  The register may only shrink.

THE PR GATE MEASURES GROWTH (``--base REF``)
------------------------------------------
Absolute counts are printed exactly as they always were, but the PR gate fails
on GROWTH, not on history.  ``--base REF`` names the ref the pull request is
cut from: the same measurement is taken AT that ref (``kb_schema.staleness``
with ``rev=rev``, over the base blob, see ``classify_at``), and

* an unregistered stale/expired document that was ALREADY stale/expired at base
  is one ``ADVISORY ...: already stale at base, not growth`` line and NOT a
  finding - so a branch cut from a commit that already carries stale documents
  can still be green;
* a document that was fresh, ``unknown``, absent at base, or has no base entry
  at all is a finding, marked ``NEW since base:``;
* an unregistered document that is fresh at head and was stale at base prints
  one ``debt paid:`` advisory line.

Registered documents, register due dates and the ABSOLUTE ``SUMMARY`` line are
untouched by ``--base``: an expired register entry FAILS whatever the base
says.  If ``--base`` cannot be resolved (bad ref, git unusable) the gate prints
a ``BASE UNRESOLVED`` banner and falls back to the ABSOLUTE check, in which
every unregistered stale document is a finding - a base that cannot be measured
must never quietly weaken the gate.

EXIT CODES
----------
0  measured, and every tracked document is fresh / unknown / registered.
1  FOUND: an unregistered stale or expired document, or a register entry whose
   document is no longer stale or expired, or whose due date has PASSED.
2  COULD NOT MEASURE: no KB root on disk, git unusable, ``git ls-files``
   non-zero, or ``tools/kb_schema.py`` unimportable.  Here 2 means
   could-not-measure - NOT the argument error 2 means in
   ``scripts/verify_doc_citations.py`` (argparse's own usage failure still exits
   2 here too, and that one is a usage error, not a measurement).  CI treats ANY
   nonzero exit as failure, so 2 is never a pass.
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

# Run as ``python3 scripts/verify_kb_alive.py`` from a checkout: the repo root
# must be importable without installing anything, and it is derived from
# ``__file__`` so the cwd cannot change which schema we read.  Same shape as
# ``scripts/kb_audit.py``.
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import git_read  # noqa: E402 - the sys.path shim above runs first

try:  # the one schema. There is deliberately no private fallback parser.
    from tools import kb_schema  # noqa: E402 - the sys.path shim above runs first
except Exception as exc:  # pragma: no cover - blunt by design
    kb_schema = None  # type: ignore[assignment]
    _SCHEMA_IMPORT_ERROR = str(exc)
else:
    _SCHEMA_IMPORT_ERROR = ""

#: KB location, relative to a checkout's root.
DEFAULT_KB_ROOT = ".thoughtmachine/knowledge"

#: Directory name whose contents are aged entries, not current knowledge: never
#: measured by this gate, wherever it appears under the KB root.
ARCHIVE_DIR = "_archive"

#: Basename of an archived document written as a SIBLING of the current one
#: (``personal/lessons_learned_archive_2026-10-29.md``): same exclusion as
#: ``ARCHIVE_DIR``, decided on the basename because there is no ``_archive/``
#: directory component to match.
ARCHIVE_BASENAME_RE = re.compile(r"_archive_\d{4}-\d{2}-\d{2}\.md$")

EXIT_CLEAN = 0
EXIT_FINDINGS = 1
EXIT_UNMEASURED = 2

#: The verdicts that are FINDINGS.  ``fresh`` and ``unknown`` are not: an
#: unmeasurable document is reported, never charged to the build.
FINDING_STATUSES = ("stale", "expired")

#: Every verdict ``kb_schema.staleness`` returns, in the summary's order.
STATUSES = ("fresh", "stale", "expired", "unknown")

# --- the known-stale register -------------------------------------------------
#
# KB documents that are ALREADY stale or expired, keyed by KB-ROOT-RELATIVE path
# (``personal/lessons_learned.md``). These entries are IOUs, not a licence:
#
# * an entry must be DELETED the moment its document measures fresh or unknown:
#   a paid debt that stays declared is how a ratchet turns into advice;
# * adding an entry is a debt you are asked to EXPLAIN in the pull request that
#   adds it -- the gate cannot judge whether a stale document is acceptable, so
#   the register is where a human answer gets written down;
# * it is never filled by guessing: ``--seed`` re-measures the debt and prints a
#   literal that is pasted by hand -- it never adds an entry by itself.
# * every entry carries the day it is DUE (``YYYY-MM-DD``): once that date has
#   PASSED the entry is a FINDING, whether or not the document is tracked, until
#   somebody re-verifies the document, pays the debt or renews the date with a
#   stated reason in the PR.
#
# Seeded from ONE real ``--seed`` run on 2026-12-22; shrink-only: fresh/unknown
# -> DELETE.  EVERY entry ALSO carries the day it is DUE: the date it was seeded
# with, which is the day somebody must re-verify the document and either pay the
# debt or renew the date with a stated reason in the PR.
LEGACY_ALIVE_DOCS: dict[str, str] = {
    "project/CI_PROCESS.md": "2027-01-10",
    "project/MANDATORY_STOP.md": "2027-01-10",
    "project/ORCHESTRATOR_GUIDE.md": "2027-01-10",
    "project/architecture_invariants.md": "2027-01-10",
    "project/contract_kb_link_design_2026-12-16.md": "2027-01-14",
    "project/envelope_truth_tickets_2026-12-16.md": "2027-01-10",
    "project/execution_tooling_limitations.md": "2027-01-10",
    "project/f1_permission_ui_part2_ticket_2026-12-16.md": "2027-01-10",
    "project/long_running_tool_signals_design_2026-12-16.md": "2027-01-10",
    "project/resource_arc_contract.md": "2027-01-10",
    "project/resource_model_design_2026-12-17.md": "2027-01-10",
    "project/security_architecture.md": "2027-01-10",
    "tool_categories.md": "2027-01-10",
}

#: Days a freshly registered document's debt is tolerated: ``--seed`` stamps
#: every entry it prints with ``today + REGISTER_GRACE_DAYS`` as its due date.
REGISTER_GRACE_DAYS = 14

#: Characters of the ``--base`` commit sha the header line prints.
SHORT_SHA = 12


# --- documents ---------------------------------------------------------------


@dataclass(frozen=True)
class DocVerdict:
    """One tracked KB document and what ``kb_schema.staleness`` said about it."""

    key: str      # KB-root-relative, e.g. ``project/status.md``
    status: str   # fresh | stale | expired | unknown
    reason: str   # the schema's own reason; empty for ``fresh``


# --- the filesystem / git touch points ---------------------------------------
#
# Kept as small named helpers so a test can drive ``main`` with no repository,
# no KB on disk and no git: stub ``_ls_files`` for the tracked set and
# ``_staleness_runner`` for the staleness answer.


def _repo_root() -> Path:
    """The checkout this run is anchored to (rewritten in a test)."""
    return REPO_ROOT


def _kb_root_of(repo_root: Path) -> Path:
    """The KB root under ``repo_root``."""
    return repo_root / DEFAULT_KB_ROOT


def _today() -> dt.date:
    """Today, as the ``datetime.date`` ``kb_schema.staleness`` compares against."""
    return dt.date.today()


def _read_text(path: Path) -> str:
    """One document's text; an unreadable file reads as empty, never a crash."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _ls_files(repo_root: Path) -> tuple[int, str] | None:
    """``git ls-files <kb root>`` at ``repo_root``: ``(rc, stdout)`` or ``None``.

    ``None`` means the call never ran: git is not usable here.  ``-C`` is a
    DENIED_FLAG in ``scripts.git_read``, so the repo IS the cwd.

    The spawn belongs to ``scripts.git_read`` - the one place repository tooling
    is permitted to run ``git``, read-only - so this module imports no
    ``subprocess`` of its own (pinned by
    ``tests/test_tool_import_declaration_match.py``).
    """
    try:
        proc = git_read.run(("ls-files", DEFAULT_KB_ROOT), cwd=str(repo_root),
                            timeout=120, safe_directory=True)
    except git_read.GitArgRefused:
        # A refused argv is OUR bug, never a degraded measurement: GitArgRefused
        # is a PermissionError, hence an OSError, so the clause below would turn
        # the loud refusal of scripts.git_read into the quiet word "unmeasurable".
        raise
    except (OSError, RuntimeError):
        return None
    return proc.returncode, proc.stdout


def _git_runner(args: list[str], cwd: str) -> tuple[int, str]:
    """``kb_schema``'s git runner, with this script's hardening and timeout.

    ``args[0]`` is the git executable and is dropped: the module owns that
    token, the caller owns only the argv.  ``safe_directory=True`` keeps a CI
    checkout owned by another uid readable and is prepended INSIDE
    ``scripts.git_read`` (a raw ``-c`` is refused there).
    """
    try:
        proc = git_read.run(args[1:], cwd=cwd, timeout=120, safe_directory=True)
    except git_read.GitArgRefused:
        raise
    except (OSError, RuntimeError):
        return 1, ""
    return proc.returncode, proc.stdout


def _staleness_runner():
    """The runner handed to ``kb_schema.staleness`` (rewritten in a test)."""
    return _git_runner


def _tracked_kb_docs(repo_root: Path) -> list[str] | None:
    """Tracked ``*.md`` KB documents as KB-ROOT-RELATIVE keys, or ``None``.

    ``None`` is "the tracked set could not be measured": git is unusable, or
    ``git ls-files`` answered with a non-zero status.  It is never an empty
    list, because "no tracked documents" and "git said nothing" must not look
    alike to the caller.

    Filtering happens here, on the raw tracked list: only ``*.md``, nothing
    under an ``_archive/`` directory, and no archived SIBLING whose basename
    matches ``ARCHIVE_BASENAME_RE`` (aged entries are not current knowledge).
    """
    answer = _ls_files(repo_root)
    if answer is None:
        return None
    returncode, stdout = answer
    if returncode != 0:
        return None

    prefix = DEFAULT_KB_ROOT + "/"
    keys: list[str] = []
    for line in stdout.splitlines():
        tracked = line.strip()
        if not tracked.startswith(prefix):
            continue
        key = tracked[len(prefix):]
        if not key.endswith(".md"):
            continue
        if ARCHIVE_DIR in key.split("/")[:-1]:
            continue
        if ARCHIVE_BASENAME_RE.search(key.rsplit("/", 1)[-1]):
            continue
        keys.append(key)
    return sorted(set(keys))


# --- measurement -------------------------------------------------------------


def classify(tracked: Iterable[str], kb_root: Path, repo_root: Path, *,
             runner, today: dt.date) -> list[DocVerdict]:
    """One ``DocVerdict`` per tracked document, in the order given."""
    verdicts: list[DocVerdict] = []
    for key in tracked:
        meta, _body = kb_schema.parse_front_matter(_read_text(kb_root / key))
        status, reason = kb_schema.staleness(meta, repo_root, runner=runner, today=today)
        verdicts.append(DocVerdict(key=key, status=status, reason=reason))
    return verdicts


def _resolve_commit(repo_root: Path, ref: str, *, runner=None) -> str | None:
    """The full sha ``ref`` resolves to at ``repo_root``, or ``None``.

    ``git rev-parse --verify <ref>^{commit}`` through the same git runner the
    measurement uses.  NEVER raises: an unresolvable ref, a missing git or a
    refused argv is the caller's ``BASE UNRESOLVED`` fallback, not a crash.
    """
    if not ref:
        return None
    run = _staleness_runner() if runner is None else runner
    try:
        code, output = run(["git", "rev-parse", "--verify", f"{ref}^{{commit}}"],
                           str(repo_root))
    except Exception:  # noqa: BLE001 - an unresolvable base is never a crash
        return None
    if code != 0:
        return None
    for line in (output or "").splitlines():
        sha = line.strip()
        if sha:
            return sha
    return None


def _read_blob(repo_root: Path, rev: str, path: str, *, runner=None) -> str | None:
    """The text of ``path`` AT ``rev`` (``git show <rev>:<path>``), or ``None``.

    ``None`` means the blob could not be read - most often because the document
    does not exist at that revision.  An absence is never silently dropped:
    ``classify_at`` reports it as its own verdict.
    """
    run = _staleness_runner() if runner is None else runner
    try:
        code, output = run(["git", "show", f"{rev}:{path}"], str(repo_root))
    except Exception:  # noqa: BLE001 - an unreadable blob is a reported absence
        return None
    if code != 0:
        return None
    return output or ""


def classify_at(tracked: Iterable[str], kb_root: Path, repo_root: Path, rev: str,
                *, runner, today: dt.date) -> list[DocVerdict]:
    """``classify`` measured AT revision ``rev``: the base of a delta run.

    Same document set, same ``kb_schema.staleness``, but the text comes from the
    base blob and the change bound is taken FROM ``rev``
    (``staleness(..., rev=rev)``) - the head and the base are one measurement on
    two revisions, so they cannot drift apart.

    A document that does not exist at ``rev`` is reported, never dropped: its
    status is ``unknown`` and its reason starts with ``absent at base``.
    """
    verdicts: list[DocVerdict] = []
    for key in tracked:
        try:
            path = (kb_root / key).relative_to(repo_root).as_posix()
        except ValueError:
            path = f"{DEFAULT_KB_ROOT}/{key}"
        text = _read_blob(repo_root, rev, path, runner=runner)
        if text is None:
            verdicts.append(DocVerdict(key=key, status="unknown",
                                       reason=f"absent at base: {path} @ {rev}"))
            continue
        meta, _body = kb_schema.parse_front_matter(text)
        status, reason = kb_schema.staleness(meta, repo_root, runner=runner,
                                             today=today, rev=rev)
        verdicts.append(DocVerdict(key=key, status=status, reason=reason))
    return verdicts


def render_register_literal(keys: Iterable[str], expires_when: str) -> str:
    """A ready-to-paste ``LEGACY_ALIVE_DOCS`` literal for ``keys``.

    Every entry is dated ``expires_when`` (``YYYY-MM-DD``): the register is a
    debt WITH a due date, so the literal a seed prints names the day by which
    each entry must be re-verified.
    """
    ordered = sorted(set(keys))
    if not ordered:
        return "LEGACY_ALIVE_DOCS: dict[str, str] = {}"
    body = "\n".join(f'    "{key}": "{expires_when}",' for key in ordered)
    return f"LEGACY_ALIVE_DOCS: dict[str, str] = {{\n{body}\n}}"


def _register_entry_expired(expires_when: str, today: dt.date) -> bool:
    """True when a register entry's ``YYYY-MM-DD`` due date has PASSED.

    An entry that expires TODAY is NOT expired: the date is the last day the
    debt is tolerated.  A due date this gate cannot parse counts as expired -
    an entry whose deadline cannot be read is not a deadline.
    """
    try:
        return dt.date.fromisoformat(expires_when) < today
    except (TypeError, ValueError):
        return True


def _expired_reason(expires_when: str) -> str:
    """The FAIL message for a register entry the calendar has caught up with."""
    return (f"registered debt EXPIRED on {expires_when} -- re-verify the document "
            f"and delete the entry, or renew the date with a stated reason in the PR")


def _reverify_hint_lines(key: str) -> list[str]:
    """The two remedy lines printed under a newly-stale finding.

    MESSAGE TEXT ONLY: nothing here is measured and nothing here decides the
    verdict - the finding is already a finding.  It exists so the author who
    reads ``FAIL`` is told what to RUN (``scripts/kb_reverify.py`` re-stamps the
    pinned blob shas of one document) instead of only that something is wrong.
    The document is named the way that script resolves it: checkout-relative.
    """
    return [
        f"  Fix: python -m scripts.kb_reverify {DEFAULT_KB_ROOT}/{key}   "
        f"(re-stamps the pinned blob shas, then re-measure the prose claims it prints)",
        f"  Note: a doc already at its frozen size ceiling can be re-stamped with "
        f"--no-record, or the baseline in scripts/kb_size_baseline.json re-frozen",
    ]


# --- the report --------------------------------------------------------------


def report(verdicts: Sequence[DocVerdict], register: Mapping[str, str],
           today: dt.date | None = None,
           base: Mapping[str, DocVerdict] | None = None) -> int:
    """Print the report and return the exit code: 0 clean, 1 findings.

    The register rules are applied in the order the module docstring states them,
    so a registered document that is no longer stale FAILS rather than passing
    quietly, and a register entry this run could not measure is an advisory (it
    names no document in the tracked set, so it is not a document that got
    better).  An entry whose DUE DATE has passed is a finding instead, whether or
    not its document is tracked here, and it is reported ONCE.  ``today`` is
    injectable so a test never depends on the clock.

    ``base`` is the delta mode: a mapping of key to the ``DocVerdict`` the SAME
    measurement returned AT the base revision (``classify_at``), or ``None`` for
    the absolute check.  It ONLY relaxes the unregistered-stale rule: an
    unregistered document that was already stale/expired at base is an advisory
    instead of a finding, one that is fresh at head and was stale at base is a
    ``debt paid`` advisory, and everything else that stale still FAILS as
    ``NEW since base``.  Register entries, their due dates and the absolute
    ``SUMMARY`` line are untouched by it.
    """
    day = _today() if today is None else today
    counts = {name: 0 for name in STATUSES}
    findings: list[str] = []
    advisories: list[str] = []
    unknowns: list[str] = []
    measured: set[str] = set()
    new_stale = 0        # unregistered findings that are NEW versus the base
    already_stale = 0    # unregistered stale documents the base already carried

    for verdict in verdicts:
        counts[verdict.status] = counts.get(verdict.status, 0) + 1
        measured.add(verdict.key)
        registered = verdict.key in register
        at_base = None if base is None else base.get(verdict.key)
        was_stale = at_base is not None and at_base.status in FINDING_STATUSES
        if registered and _register_entry_expired(register[verdict.key], day):
            findings.append(
                f"FAIL {verdict.key}: {_expired_reason(register[verdict.key])}")
        elif verdict.status in FINDING_STATUSES:
            if registered:
                advisories.append(
                    f"ADVISORY {verdict.key}: {verdict.status} and registered in "
                    f"LEGACY_ALIVE_DOCS -- tolerated, not a finding ({verdict.reason})")
            elif was_stale:
                # Debt the base already carried: reported, never charged twice.
                advisories.append(
                    f"ADVISORY {verdict.key}: already stale at base, not growth "
                    f"({verdict.reason})")
                already_stale += 1
            else:
                # No base at all: the absolute message, unchanged.  With a base,
                # fresh/unknown/absent-at-base (or no entry) makes this NEW debt.
                prefix = "" if base is None else "NEW since base: "
                findings.append(
                    f"FAIL {verdict.key}: {verdict.status} -- "
                    f"{prefix}{verdict.reason}. "
                    f"Re-verify the document and update its front matter, or add it "
                    f"to LEGACY_ALIVE_DOCS and explain the debt in the PR")
                findings.extend(_reverify_hint_lines(verdict.key))
                if base is not None:
                    new_stale += 1
        elif registered:
            findings.append(
                f"FAIL {verdict.key}: registered in LEGACY_ALIVE_DOCS but measures "
                f"{verdict.status} now -- DELETE the entry: a paid debt that stays "
                f"declared is how a ratchet turns into advice")
        elif base is not None and verdict.status == "fresh" and was_stale:
            advisories.append(
                f"debt paid: {verdict.key} is fresh now (was stale at base)")
        if verdict.status == "unknown":
            unknowns.append(f"  unknown  {verdict.key}: {verdict.reason}")

    for key in sorted(register):
        if key in measured:
            continue
        if _register_entry_expired(register[key], day):
            findings.append(
                f"FAIL {key}: {_expired_reason(register[key])} -- and no tracked "
                f"*.md KB document here answers to this key")
        else:
            advisories.append(
                f"ADVISORY {key}: registered in LEGACY_ALIVE_DOCS but not measured by "
                f"this run (not a tracked *.md KB document here) -- DELETE the entry "
                f"if the document is gone")

    if base is not None:
        print(f"  delta     : {new_stale} new stale doc(s) versus base, "
              f"{already_stale} already stale at base")
    for line in findings:
        print(line)
    for line in advisories:
        print(line)
    for line in unknowns:
        print(line)
    print(f"UNKNOWN: {counts['unknown']} doc(s) could not be measured -- counted, "
          f"never a finding, and never read as fresh")
    print("SUMMARY: " + " ".join(f"{name}={counts[name]}" for name in STATUSES))
    return EXIT_FINDINGS if findings else EXIT_CLEAN



# --- the gate ----------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    """The gate: exit 0 clean, 1 findings, 2 could-not-measure."""
    parser = argparse.ArgumentParser(
        prog="verify_kb_alive.py",
        description="CI staleness gate over the tracked knowledge base.")
    parser.add_argument(
        "--seed", action="store_true",
        help="print a ready-to-paste LEGACY_ALIVE_DOCS literal for the documents "
             "that are stale or expired right now, each entry dated "
             f"{REGISTER_GRACE_DAYS} days out, and exit 0")
    parser.add_argument(
        "--base", default="", metavar="REF",
        help="measure GROWTH against this ref (the pull request's base): an "
             "unregistered stale document that was already stale there is an "
             "advisory, not a finding; anything newly stale still FAILS")
    args = parser.parse_args(argv)

    repo_root = _repo_root()
    kb_root = _kb_root_of(repo_root)

    if kb_schema is None:
        print(f"verify_kb_alive: COULD NOT MEASURE: tools/kb_schema.py could not be "
              f"imported from {REPO_ROOT} ({_SCHEMA_IMPORT_ERROR})")
        return EXIT_UNMEASURED
    if not kb_root.is_dir():
        print(f"verify_kb_alive: COULD NOT MEASURE: no KB root at {kb_root.as_posix()}")
        return EXIT_UNMEASURED
    tracked = _tracked_kb_docs(repo_root)
    if tracked is None:
        print(f"verify_kb_alive: COULD NOT MEASURE: the tracked set could not be read "
              f"(`git ls-files {DEFAULT_KB_ROOT}` did not answer in "
              f"{repo_root.as_posix()}: git is unusable here, or it failed)")
        return EXIT_UNMEASURED

    runner = _staleness_runner()
    today = _today()
    verdicts = classify(tracked, kb_root, repo_root, runner=runner, today=today)

    if args.seed:
        print(render_register_literal(
            (verdict.key for verdict in verdicts
             if verdict.status in FINDING_STATUSES),
            expires_when=(_today()
                          + dt.timedelta(days=REGISTER_GRACE_DAYS)).isoformat()))
        return EXIT_CLEAN

    base_sha = None
    if args.base:
        base_sha = _resolve_commit(repo_root, args.base, runner=runner)
    base_verdicts: dict[str, DocVerdict] | None = None
    if args.base and base_sha is None:
        print(f"BASE UNRESOLVED: {args.base} -- falling back to the absolute check "
              f"(every unregistered stale document is a finding)")
    elif base_sha is not None:
        base_verdicts = {verdict.key: verdict for verdict in classify_at(
            tracked, kb_root, repo_root, base_sha, runner=runner, today=today)}

    print("verify_kb_alive: KB staleness gate over the TRACKED knowledge base")
    print(f"  repo root : {repo_root.as_posix()}")
    print(f"  kb root   : {kb_root.as_posix()}")
    print(f"  tracked   : {len(verdicts)} *.md document(s) (git ls-files; untracked "
          f"files are invisible here, {ARCHIVE_DIR}/ and *{ARCHIVE_DIR}_<date>.md "
          f"siblings excluded)")
    print(f"  register  : LEGACY_ALIVE_DOCS holds {len(LEGACY_ALIVE_DOCS)} "
          f"entry/entries, each with a due date (YYYY-MM-DD)")
    if base_sha is not None:
        print(f"  base      : {base_sha[:SHORT_SHA]}")
    return report(verdicts, LEGACY_ALIVE_DOCS, today=_today(), base=base_verdicts)


if __name__ == "__main__":
    sys.exit(main())
