#!/usr/bin/env python3
"""kb_audit - the four reports the four-tier knowledge base needs, plus one opt-in
agent-friction report, and nothing else.

The KB has one pre-existing check, ``scripts/check_kb_staleness.sh``: sha256
digest drift over a hand-listed set of files. Good idea, narrowly applied - it
notices a file changed but has no link graph, no expiry and no TTL. This script
adds the four reports the tier paradigm requires:

1. **stale (tier 2)** - a tier-2 doc declares ``verified_against``: the files its
   claims were checked against. If any of them changed on or after
   ``last_verified`` the claims may no longer hold. The digest idea generalised:
   instead of hashing the doc, ask git what happened to what it talks about.
2. **expired** - ``expires_when`` is a real date and it has passed. ``never`` and
   an absent key are not expired. Tiers 2-3 only: tier 0 is history and tier 1
   is edited in place, so neither carries an expiry.
3. **orphans** - reachability over the markdown link graph from
   ``project/ORIENTATION.md`` and ``project/LOG.md``. An unreachable doc is an
   unread doc, and it rots unwatched.
4. **old-scratch (tier 3)** - task-scoped files whose ``last_verified`` (else
   ``created``, else mtime) is older than ``--max-t3-age-days``.

A fifth bucket, ``untiered``, lists files with no front-matter. It is NOT an
error - the inherited pile predates the tiers - but it is not silent either: a
file with no tier has no owner, no expiry and no place in the reports above.

This script is the AUDIT layer, not the tool layer. ``tools/knowledge_base.py``
advises an agent in band; this script is the out-of-band gate with exit codes.
Both read the SAME schema: ``tools/kb_schema.py``. Nothing about front matter,
dates, discovery, links or staleness is implemented here - it is imported.

WHAT THIS CANNOT SEE (read before trusting the numbers)
------------------------------------------------------
* **Front matter is not hidden from a raw read.** ``kb_schema`` parses and strips
  it, but readers and naive greps of the file still see those lines as content.
* **Orphan analysis is link-based only.** A file named in prose is still an
  orphan; a link from a tier-0 log keeps a dead doc "reachable" forever.
* **Discovery is ``kb_schema.discover``**: ``.md`` files only, and directories
  named ``PRIVATE`` / ``_archive`` / ``__pycache__`` (and any dot-directory) are
  never descended into - they are not part of the audited KB.
* **The stale check needs git, and says so when it has none.** Without git, or
  with a kb-root outside a work tree, the section line and the verdict say NOT
  EVALUATED IN WORDS, plus the reason and the cost: staleness is UNMEASURED. The
  candidates it could not measure are listed as unverified - one path per line,
  with their byte size and whether the size ratchet holds a ceiling for them -
  and they are never counted as stale. That run exits 2, not 0 and not 1, and the
  message printed with it names the opt-out flag (``--accept-unmeasured-staleness``)
  and a one-line command that gets a real answer. It never passes silently and
  never crashes: an unrun check is not a clean check.
* **Link targets outside the kb-root** are followed for reachability but are
  never orphans themselves - they are not part of the KB.
* **Duplicate basenames are rot, not a style question.** Two files called
  ``README.md`` are two docs one name refers to, and a reader following a link
  cannot tell which copy is current. Every duplicate is a finding: there is no
  allowlist to declare one as debt, because the last declared pair
  (``project/DISPATCH/README.md`` / ``project/TRASH/README.md``) was resolved by
  deleting a copy, and a permit that outlives its reason is how this check gets
  switched off one line at a time.

EXIT CODES
----------
0  the audit RAN and found nothing. Findings without ``--strict`` are a report,
   not a verdict, and still exit 0 - a check that fails the build over an orphan
   gets disabled.
1  ``--strict`` was given, the audit RAN, and found rot.
2  the audit did NOT complete, so no verdict can be issued: the stale check could
   not run and was not accepted as unmeasured. (2 is also what a missing
   ``--kb-root`` returns - the same failure, one stage earlier.) 2 beats 1 on
   purpose: a run that never measured staleness must not hand back its other
   findings as if they were the whole answer.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Sequence

# Run as ``python3 scripts/kb_audit.py`` from a checkout: the repo root must be
# importable without installing anything, and it is derived from ``__file__`` so
# the cwd cannot change which schema we read.
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import git_read  # noqa: E402 - the sys.path shim above runs first

try:  # the one schema. There is deliberately no private fallback parser.
    from tools import kb_schema
except Exception as exc:  # pragma: no cover - blunt by design
    if __name__ == "__main__":
        sys.exit(f"kb_audit: cannot import tools/kb_schema.py from {REPO_ROOT} ({exc})")
    raise

# The ratchet policy lives in tools/ beside the schema: pure functions, no argparse,
# no I/O beyond the tree and the baseline, so its rules are testable without a KB.
from tools import kb_size_ratchet  # noqa: E402 - the sys.path shim above runs first

#: KB location, relative to a checkout's root. WHICH checkout is not a detail in a
#: linked worktree: ``resolve_kb_root`` below anchors the default to the MAIN
#: working tree, because that copy is the one the runtime reads and writes.
DEFAULT_KB_ROOT = ".thoughtmachine/knowledge"
DEFAULT_MAX_T3_AGE_DAYS = 14
DEFAULT_HANDOFF_NAME = "HANDOFF.md"
LIST_LIMIT = 40  # report caps: enough to act on, short enough to read

# Exit codes. 0 and 1 are older than the "incomplete" status; 2 already meant
# "this run produced no verdict" for a missing kb-root, so an unmeasured stale
# check joins it instead of inventing another number.
EXIT_CLEAN = 0
EXIT_ROT = 1
EXIT_INCOMPLETE = 2

# --- size ratchet ---------------------------------------------------------
#
# A threshold would fail on day one: every current file is already too big. A
# ratchet freezes the size each file has TODAY as a ceiling and only ever
# complains about growth. Raising a ceiling is a reviewed act, printed to the
# terminal so a reviewer sees it; lowering one is a deliberate act of its own
# (``--ratchet-down``, or ``--ratchet-bless`` under ``--ratchet-record``), never a
# side effect of a routine re-record.
DEFAULT_BASELINE_PATH = Path(__file__).resolve().parent / "kb_size_baseline.json"
DEFAULT_FREE_BYTES = 16384
BASELINE_VERSION = 1


# --- duplicate basenames ---------------------------------------------------
#
# Two KB docs with the same basename are rot: every relative link resolves inside
# the directory it is written in, so two ``README.md`` copies are two different
# docs that one name refers to, and a reader cannot tell which copy is current.
# A duplicate is therefore a FINDING, full stop.
#
# There used to be an allowance beside this check: ``project/DISPATCH/README.md``
# and ``project/TRASH/README.md``, two placeholder READMEs in directories that
# were empty on purpose, declared as dated debt. The TRASH copy is gone, so the
# pair is resolved - and the constant and its expiry went with it, exactly as the
# rule on that constant said they must: an empty allowlist still standing is an
# invitation to re-fill, and re-filling it is how a check gets switched off one
# line at a time. A future duplicate is fixed by deleting or renaming a copy,
# never by declaring it here.


# --- documents -------------------------------------------------------------


def _text(value: Any) -> str:
    """Present one front-matter value as text (lists keep their first item)."""
    if isinstance(value, list):
        return _text(value[0]) if value else ""
    return "" if value is None else str(value).strip()


def _paths(value: Any) -> list[str]:
    """The watched-file list, whatever shape the front matter gave us."""
    if isinstance(value, list):
        return [item for item in (_text(entry) for entry in value) if item]
    text = _text(value)
    return [text] if text else []


@dataclass
class Doc:
    path: Path
    meta: dict[str, Any]
    tier: str
    owner: str
    created: dt.date | None
    last_verified: dt.date | None
    verified_against: list[str] = field(default_factory=list)
    expires_when: dt.date | None = None


def load_doc(path: Path) -> Doc:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    meta, _body = kb_schema.parse_front_matter(text)
    # A tier that does not survive ``kb_schema.validate`` is not a tier: an
    # unreadable tier means the doc is unowned, so it lands in ``untiered``
    # instead of vanishing between the tier-2 and tier-3 reports.
    declared = meta.get("tier")
    tier = "unknown"
    if declared is not None and not kb_schema.validate({"tier": declared}):
        tier = _text(declared) or "unknown"
    return Doc(
        path=path,
        meta=meta,
        tier=tier,
        owner=_text(meta.get("owner")),
        created=kb_schema.parse_date(meta.get("created")),
        last_verified=kb_schema.parse_date(meta.get("last_verified")),
        verified_against=_paths(meta.get("verified_against")),
        expires_when=kb_schema.parse_date(meta.get("expires_when")),
    )


# --- git ------------------------------------------------------------------


def git_usable(repo: Path) -> tuple[bool, str]:
    """Whether git can answer the stale question at all, and if not, why."""
    if shutil.which("git") is None:
        return False, "git not found on PATH"
    try:
        # ``-C <repo>`` is a DENIED_FLAG in scripts.git_read (it redirects git
        # away from the caller's declared directory), so the repo IS the cwd.
        proc = git_read.run(("rev-parse", "--is-inside-work-tree"),
                            cwd=str(repo), timeout=30)
    except git_read.GitArgRefused:
        # A refused argv is OUR bug, never a degraded measurement: GitArgRefused
        # is a PermissionError, hence an OSError, so the clause below would turn
        # the loud refusal of scripts.git_read into the quiet word "unverified".
        raise
    except (OSError, git_read.GitUnavailableError) as exc:
        return False, f"git could not be executed ({exc})"
    if proc.returncode != 0 or proc.stdout.strip() != "true":
        detail = (proc.stderr or proc.stdout).strip().splitlines()
        return False, f"kb-root is not inside a git work tree ({detail[0] if detail else 'rev-parse failed'})"
    return True, ""


def _rel_to(path: Path, root: Path) -> str:
    """``path`` relative to ``root`` as POSIX, or the absolute path when outside."""
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _size_of(path: Path) -> Optional[int]:
    """Bytes on disk, or ``None`` when the file cannot be stat'ed - never a fake 0."""
    try:
        return path.stat().st_size
    except OSError:
        return None


def _git_runner(args: list[str], cwd: str) -> tuple[int, str]:
    """``kb_schema``'s git runner, with this script's hardening and timeout.

    ``safe_directory=True`` keeps a CI checkout owned by another uid readable and
    is prepended INSIDE ``scripts.git_read`` (a raw ``-c`` is refused there); the
    long timeout is for a cold, large history.  ``args[0]`` is the git executable
    and is dropped: the module owns that token, the caller owns only the argv.
    """
    try:
        proc = git_read.run(args[1:], cwd=cwd, timeout=120, safe_directory=True)
    except git_read.GitArgRefused:
        # Never degrade a refusal into "git unavailable" (the return below): a
        # refused argv means a denied token reached the spawner, which is a bug
        # and must be loud. GitArgRefused is a PermissionError, so the OSError
        # clause would otherwise swallow it here too.
        raise
    except (OSError, git_read.GitUnavailableError):
        return 1, ""
    return proc.returncode, proc.stdout


def _one_path_verdict(doc: Doc, rel: str, repo: Path) -> str:
    """Ask ``kb_schema.staleness`` about ONE watched path: stale/fresh/unknown."""
    probe = {key: value for key, value in doc.meta.items() if key != "expires_when"}
    probe["last_verified"] = doc.last_verified.isoformat() if doc.last_verified else None
    probe["verified_against"] = [rel]
    status, _reason = kb_schema.staleness(probe, repo, runner=_git_runner)
    return status


# --- kb-root resolution ----------------------------------------------------
#
# THE TWO ROOTS PROBLEM. The KB is only half tracked: .gitignore negates a few
# KB paths back in and leaves the rest ignored, so a linked worktree holds the
# TRACKED half of the KB and none of the gitignored files. An ignored KB file
# therefore does not exist in a worktree AT ALL, and a number measured in a
# worktree is a tracked-subset measurement - never a measurement of the KB.
# ``<worktree>/.thoughtmachine/knowledge`` holds only the TRACKED half of the
# KB, while the runtime (``tools/knowledge_base.py``) reads and writes the
# MAIN checkout's vault. Auditing the worktree's copy therefore measures a KB
# nobody reads - every "baselined but not on disk" advisory it emits is an
# artefact of which root was picked, not a fact about the KB. So the DEFAULT root
# is the main working tree's, found through ``git rev-parse --git-common-dir``
# (in a linked worktree the common dir IS ``<main>/.git``), and when that question
# cannot be answered the report says so in words instead of quietly auditing the
# wrong tree.
#
# An EXPLICIT ``--kb-root`` is never re-anchored: the caller named a directory,
# and a flag that means "somewhere near what I typed" is a flag nobody can reason
# about. It wins verbatim, and ``kb_root_source`` records that it did.

#: What git is asked, exactly. ``--path-format=absolute`` matters: without it a
#: relative answer would have to be resolved against a cwd, and that is one more
#: root the answer could be anchored to by accident.
COMMON_DIR_ARGV = ("rev-parse", "--path-format=absolute", "--git-common-dir")


def _git_common_dir(argv: Sequence[str], cwd: str) -> Optional[str]:
    """The default git runner: the common dir as git printed it, or ``None``.

    ``None`` means git ran and failed. A missing binary raises
    ``git_read.GitUnavailableError`` and a refused argv raises
    ``git_read.GitArgRefused``: the resolver keeps those three cases apart, because
    "git is not installed", "this is not a repository" and "our argv was denied"
    have three different fixes. The runner is injectable so the resolution rules are
    testable with no git on PATH - the real condition in the container, and not
    something a fake executable on ``PATH`` can fix (an ``noexec`` temp mount makes
    the fake invisible to ``shutil.which``).
    """
    return git_read.text(argv, cwd=cwd, timeout=30)


def _main_worktree_of(common: Path) -> Optional[Path]:
    """The working tree that owns ``common``, or ``None`` when the shape is unknown.

    Two shapes are accepted, and both are git's own answer for the SAME main
    checkout: ``<main>/.git`` (what ``--git-common-dir`` prints) and the
    per-worktree admin dir ``<main>/.git/worktrees/<name>`` (what ``--git-dir``
    prints inside a linked worktree). Anything else - a bare repo's ``<name>.git``,
    a directory that is not a git dir at all - is not guessed at: ``None`` sends
    the caller to the honest repo-root fallback.
    """
    if common.parent.name == "worktrees" and common.parent.parent.name == ".git":
        common = common.parent.parent
    if common.name == ".git":
        return common.parent
    return None


def _resolve_kb_root(
    explicit: Optional[str], repo_root: Path, *, git_runner=None
) -> tuple[Path, str, Optional[Path], str]:
    """``resolve_kb_root`` plus the reason the main working tree was not used."""
    if explicit:
        # The caller named a directory. Verbatim, always - see the section note.
        return Path(os.path.abspath(explicit)), "explicit", None, ""

    runner = git_runner if git_runner is not None else _git_common_dir
    reason = f"git named no common directory for {repo_root.as_posix()}"
    try:
        answer = (runner(COMMON_DIR_ARGV, str(repo_root)) or "").strip()
    except git_read.GitArgRefused:
        # A refused argv is OUR bug, never a degraded measurement: GitArgRefused is
        # a PermissionError, so the clause below would turn the loud refusal of
        # scripts.git_read into the quiet word "not anchored".
        raise
    except (OSError, RuntimeError) as exc:
        # GitUnavailableError and GitCwdError are RuntimeErrors, a spawn failure is
        # an OSError. Nothing else is caught: a runner that raises something
        # unforeseen is a bug, and it must stay loud.
        answer, reason = "", f"git could not be asked ({exc})"
    if answer:
        common = Path(answer)
        if not common.is_absolute():  # git answered relative to the cwd it was given
            common = repo_root / common
        if not common.is_dir():
            reason = f"git named {common.as_posix()}, which is not a directory"
        else:
            main_worktree = _main_worktree_of(common)
            if main_worktree is not None:
                return main_worktree / DEFAULT_KB_ROOT, "main-worktree", main_worktree, ""
            reason = f"{common.as_posix()} is not shaped like a git dir (<main>/.git)"

    # Degrade, never raise: auditing THIS checkout's KB is still a real audit, it is
    # just answering a different - and in a linked worktree, usually emptier -
    # question. The reason is how the report says which question was answered.
    return repo_root / DEFAULT_KB_ROOT, "repo-root", None, reason


def resolve_kb_root(
    explicit: Optional[str], repo_root: Path, *, git_runner=None
) -> tuple[Path, str, Optional[Path]]:
    """Where the KB is, which rule picked it, and the main working tree (or ``None``).

    Rules, in order: an explicit ``--kb-root`` (verbatim); else the MAIN working
    tree's ``.thoughtmachine/knowledge``; else this checkout's own, with
    ``'repo-root'`` saying the anchoring failed. One pure function, so all three
    are testable without a repository, a KB, or git.
    """
    kb_root, source, main_worktree, _reason = _resolve_kb_root(
        explicit, repo_root, git_runner=git_runner)
    return kb_root, source, main_worktree


def linked_worktree_of(repo_root: Path) -> Optional[Path]:
    """The MAIN working tree when ``repo_root`` is a LINKED worktree, else ``None``.

    Read off the ``.git`` FILE a linked worktree carries
    (``gitdir: <main>/.git/worktrees/<name>``) - deliberately without git, because
    this answer is needed exactly when git is what failed. A normal checkout has a
    ``.git`` DIRECTORY and answers ``None``: no shape, no guess, no notice.
    """
    marker = repo_root / ".git"
    try:
        if not marker.is_file():
            return None
        text = marker.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        if not line.startswith("gitdir:"):
            continue
        target = Path(line[len("gitdir:"):].strip())
        if not target.is_absolute():
            target = repo_root / target
        if target.parent.name == "worktrees" and target.parent.parent.name == ".git":
            return target.parent.parent.parent
    return None


def refuse_linked_worktree_write(path: Path, action: str) -> Optional[str]:
    """The refusal owed to a baseline WRITE started from a LINKED worktree, else ``None``.

    The baseline is ONE file shared by every checkout of this repository, and only the
    PRIMARY checkout's copy is the one the runtime and CI read. A linked worktree's
    copy disagrees with it the moment a lane records anything: a new-file adoption
    from the lane's tree, a ``--ratchet-down``, a ``--ratchet-bless`` - each writes a
    file whose ceilings the primary never measured, and nothing afterwards says which
    of the two is real.

    The shape is read off the FILESYSTEM (``linked_worktree_of``), never off git: a
    linked worktree's ``.git`` is a FILE naming ``<main>/.git/worktrees/<name>``,
    while the primary's is a DIRECTORY - and a worktree is exactly where a git binary
    is most likely to be missing.

    The anchor is the repository that OWNS the baseline file, which is the shape rule
    ``_baseline_owner_kb_root`` already fixes (``<repo>/scripts/`` holds the file, so
    the repository root is two levels up). The write TARGET decides where a write
    lands: a ``--baseline`` naming the PRIMARY checkout's file from a lane is writing
    the primary's baseline, and stays allowed.

    No ``.git`` at all - an exported tree, a temp dir - answers ``None``: that is not
    a worktree, so it behaves exactly as it did before this guard existed.
    """
    owner_repo_root = _baseline_owner_kb_root(path).parent.parent
    main_worktree = linked_worktree_of(owner_repo_root)
    if main_worktree is None:
        return None
    return (f"kb_audit: REFUSED - {owner_repo_root.as_posix()} is a LINKED WORKTREE, so "
            f"{action} will not write {Path(path).as_posix()} from it: the baseline is one "
            f"file shared by every checkout, and a lane's copy would hold ceilings the "
            f"primary never measured (a new-file adoption, --ratchet-down, --ratchet-bless). "
            f"NOTHING was written. Re-run the same command from the PRIMARY checkout, "
            f"{main_worktree.as_posix()}.")


def kb_root_notice(kb_root: Path, source: str, reason: str, repo_root: Path) -> Optional[str]:
    """The line owed to a reader whose linked-worktree root could not be anchored.

    Only for a REAL linked worktree: a plain checkout's own root IS the main working
    tree, so a notice there would be noise about nothing. In a worktree the fallback
    names a KB the runtime never reads, so the reason is printed here and ``main``
    stops the run (NOT EVALUATED, exit 2) rather than measuring a tree nobody asked
    about - the notice is the explanation, the refusal is the behaviour.
    """
    if source != "repo-root":
        return None
    main_worktree = linked_worktree_of(repo_root)
    if main_worktree is None:
        return None
    return (f"kb_audit: NOTICE: kb root was NOT anchored to the main working tree "
            f"({main_worktree.as_posix()}): {reason}. This checkout is a linked worktree, so "
            f"the only root it can name without git is {kb_root.as_posix()} - this worktree's "
            f"own KB, not the copy the runtime reads and writes.")


# --- reports --------------------------------------------------------------


def report_stale(docs: Sequence[Doc], repo: Path,
                 baseline_files: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """The tier-2 freshness report.

    ``repo`` is both the directory git is asked about and the root the size-ratchet
    keys are relative to, so ``baseline_files`` (``load_baseline``'s map) can say
    whether an unverified doc is invisible to the ratchet as well as to staleness -
    a doc no check can see is the one that rots unwatched.
    """
    candidates = [d for d in docs if d.tier == "2" and d.verified_against]

    def record(doc: Doc, reason: str) -> dict[str, Any]:
        rel = _rel_to(doc.path, repo)
        return {"path": doc.path.as_posix(), "bytes": _size_of(doc.path),
                "baselined": rel in (baseline_files or {}), "reason": reason}

    usable, why = git_usable(repo)
    if not usable:
        # No candidate was measured, so none of them is known to be stale: a count
        # that was never taken must not be printed as a measurement. The candidates
        # go to ``unverified`` WITH the reason, so an unrun check stays visible
        # without reading as a finding.
        return {"status": "unknown", "reason": why, "count": 0, "files": [],
                "unverified": [record(d, why) for d in candidates]}
    files: list[dict[str, Any]] = []
    unverified: list[dict[str, Any]] = []
    cache: dict[tuple[str, str], str] = {}
    for doc in candidates:
        if doc.last_verified is None:
            unverified.append(record(doc, "no parseable last_verified"))
            continue
        changed: list[str] = []
        unrun = ""
        for rel in doc.verified_against:
            key = (doc.last_verified.isoformat(), rel)
            if key not in cache:
                cache[key] = _one_path_verdict(doc, rel, repo)
            verdict = cache[key]
            if verdict == "stale":
                changed.append(rel)
            elif verdict == "unknown":
                unrun = "stale check could not run (git unavailable)"
        if changed:
            files.append({"path": doc.path.as_posix(), "changed": changed})
        elif unrun:
            unverified.append(record(doc, unrun))
    return {"status": "ok", "reason": "", "count": len(files), "files": files, "unverified": unverified}


def report_expired(docs: Sequence[Doc], today: dt.date) -> dict[str, Any]:
    files = [{"path": d.path.as_posix(), "expires_when": d.expires_when.isoformat()}
             for d in docs
             if d.tier in ("2", "3") and d.expires_when is not None and d.expires_when < today]
    return {"count": len(files), "files": files}


def report_orphans(kb: dict[str, Path],
                   baseline_files: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Reachability over the shared link graph, reported as paths.

    Classification is deliberately untouched: ``kb_schema.link_graph`` decides what
    is unreachable and this function only adds the two facts a reader needs to act -
    how big the file is, and whether the size ratchet holds a ceiling for it. An
    orphan with no ceiling is invisible to two reports at once, so it can grow
    unwatched; printing the pair as ``size unknown`` is never allowed either.
    """
    roots = [key for key in kb_schema.DEFAULT_ROOTS if key in kb]
    graph = kb_schema.link_graph(kb, roots=roots)
    orphans = []
    for key in graph["unreachable"]:  # already sorted by key: stable order
        path = kb[key]
        orphans.append({"path": path.as_posix(), "bytes": _size_of(path),
                        "baselined": f"{key}.md" in (baseline_files or {})})
    return {
        "count": len(orphans),
        "roots": [kb[key].as_posix() for key in roots],
        "files": orphans[:LIST_LIMIT],
        "truncated": len(orphans) > LIST_LIMIT,
    }


def report_duplicates(kb: dict[str, Path]) -> dict[str, Any]:
    """KB files that share a basename: rot, unless a dated allowance names the pair.

    Discovery keys are unique, so a duplicate never collides inside ``kb`` - it
    collides for a READER. Two files called ``lessons_learned.md`` are two docs one
    name refers to, and a link that lands on whichever copy is nearer is not a
    pointer to a document anymore.

    Every such pair is a FINDING, and there is no allowance list beside the check:
    a duplicate is fixed by deleting or renaming a copy, never by declaring it.
    """
    by_name: dict[str, list[str]] = {}
    for key in kb:
        rel = f"{key}.md"
        by_name.setdefault(rel.rsplit("/", 1)[-1], []).append(rel)

    files: list[dict[str, Any]] = []
    for name in sorted(by_name):
        rels = sorted(by_name[name])
        if len(rels) < 2:
            continue
        files.append({"basename": name, "rel": rels,
                      "paths": [kb[rel[: -len(".md")]].as_posix() for rel in rels],
                      "bytes": [_size_of(kb[rel[: -len(".md")]]) for rel in rels],
                      "reason": "two KB files share this basename"})
    return {"count": len(files), "files": files}


def report_old_scratch(docs: Sequence[Doc], today: dt.date, max_age_days: int) -> dict[str, Any]:
    files = []
    for doc in docs:
        if doc.tier != "3":
            continue
        if doc.last_verified is not None:
            dated, source = doc.last_verified, "last_verified"
        elif doc.created is not None:
            dated, source = doc.created, "created"
        else:
            dated, source = dt.date.fromtimestamp(doc.path.stat().st_mtime), "mtime"
        age = (today - dated).days
        if age > max_age_days:
            files.append({"path": doc.path.as_posix(), "age_days": age, "dated_by": source})
    return {"count": len(files), "max_age_days": max_age_days, "files": files}


def report_untiered(docs: Sequence[Doc]) -> dict[str, Any]:
    files = [d.path.as_posix() for d in docs if d.tier == "unknown"]
    return {"count": len(files), "files": files[:LIST_LIMIT], "truncated": len(files) > LIST_LIMIT}


def report_friction(kb_root: Path, top_n: Optional[int] = None) -> dict[str, Any]:
    """The agent friction ledger, in exactly the shape ``kb_schema`` returns.

    Deliberately NOT counted as a finding: a friction entry records that
    something got in an agent's way (a missing tool, a silent failure, a
    timeout), and those are EXPECTED OBSERVATIONS, not defects in the KB.  If a
    recorded friction event failed the build, the ledger would be the first
    thing switched off - and an unknown ``error_type`` is only a warning, for
    the same reason: the taxonomy has to be able to grow without a red build.
    """
    return kb_schema.friction_report(kb_root, top_n)


# --- output ---------------------------------------------------------------


def measure_kb_files(kb_root: Path) -> dict[str, dict[str, int]]:
    """Bytes and lines for every measured file under the kb root, keys POSIX-relative.

    Discovery is deliberately NOT ``kb_schema.discover``: that skips PRIVATE,
    ``_archive`` and dot-directories, and an archive that grows is still growth.
    ``.md`` and ``.jsonl`` are both measured (``kb_size_ratchet.MEASURED_SUFFIXES``):
    a ledger's bytes are context paid on every read, and a 5 MB screenshot is still
    not a KB size problem.
    """
    measured, _warnings = kb_size_ratchet.scan(kb_root)
    return measured


def load_baseline(path: Path) -> dict[str, Any]:
    """The frozen ceilings, or an empty baseline if the file is absent/unreadable."""
    payload, _warnings = kb_size_ratchet.load_baseline(path)
    if payload is None:
        # Uninitialised is not an error: no ratchet has been recorded yet. The report
        # says so in one line instead of pretending the KB is clean.
        return {"version": BASELINE_VERSION, "free_bytes": DEFAULT_FREE_BYTES, "files": {},
                "uninitialised": True}
    limit = payload.get("free_bytes")
    if not isinstance(limit, int) or isinstance(limit, bool):
        limit = kb_size_ratchet.KB_MAX_NEW_FILE_BYTES
    return {"version": payload.get("version", BASELINE_VERSION),
            "recorded_at": payload.get("recorded_at"),
            "free_bytes": limit,
            "files": {rel: {"bytes": size} for rel, size in payload["files"].items()}}


def report_size_ratchet(kb_root: Path, baseline: dict[str, Any],
                        free_bytes: Optional[int] = None) -> dict[str, Any]:
    """Growth past a frozen ceiling is a finding; shrink and absence are advisories.

    ``baseline`` is the one baseline, handed to ``kb_size_ratchet.evaluate`` as the
    ceilings it is measured against.
    """
    limit = free_bytes if free_bytes is not None else baseline.get("free_bytes")
    if not isinstance(limit, int) or isinstance(limit, bool):
        limit = kb_size_ratchet.KB_MAX_NEW_FILE_BYTES
    if baseline.get("uninitialised"):
        verdict = kb_size_ratchet.evaluate(kb_root, None, limit)
    else:
        ceilings: dict[str, int] = {}
        for rel, entry in (baseline.get("files") or {}).items():
            size = entry.get("bytes") if isinstance(entry, dict) else entry
            if isinstance(size, int) and not isinstance(size, bool):
                ceilings[str(rel)] = size
        verdict = kb_size_ratchet.evaluate(kb_root, {"version": BASELINE_VERSION, "files": ceilings},
                                           limit)

    # The module returns findings as data; this is the one place they are shaped for
    # the text/JSON report, keeping the keys every existing reader already expects.
    files: list[dict[str, Any]] = []
    for finding in verdict["findings"]:
        record = {"path": finding["path"], "bytes": finding["bytes"], "lines": finding["lines"],
                  "ceiling": finding["ceiling"], "delta": finding["delta"],
                  "message": finding["message"],
                  # The archival remedy the module computed for this finding: carried as
                  # data so the text report prints the same command the write seam does.
                  "remedy": finding.get("remedy")}
        if finding["kind"] == "oversized-new":
            record["unbaselined"] = True
        files.append(record)
    # ``evaluate`` reports the baselined-but-absent class as ONE counted advisory row
    # (``{"kind": "absent", "count": n, "entries": [{"path", "ceiling"}, ...]}``): the baseline
    # is tracked and the documents it names are not, so a worktree or a clone measures the
    # whole class absent and N rows would be one fact repeated. Expanded back into per-path
    # entries HERE, where the measured count (``absent_count`` below) and the per-path detail
    # that --verbose prints are owed; the guidance text stays in the one aggregate message
    # instead of being repeated once per path.
    advisories: list[dict[str, Any]] = []
    for item in verdict["advisories"]:
        if item["kind"] == "absent":
            advisories += [{"path": entry["path"], "kind": "obsolete", "message": (
                f"{entry['path']}: baselined at {entry['ceiling']} bytes but not on disk here")}
                for entry in item["entries"]]
            continue
        advisories.append({"path": item["path"],
                           "kind": {"shrunk": "slack"}.get(item["kind"], item["kind"]),
                           "message": item["message"]})
    # The absent class is ONE problem repeated: the baseline is tracked, the documents it
    # names are not, so a worktree or a clone measures every one of them absent.
    # Partitioned here, before any cap, for two reasons: the report prints the class as ONE
    # line (so the number it names must be the measured total, never a truncated list's
    # length), and its per-path detail is owed only to a reader who asks for it, so it must
    # not crowd the classes that ARE printed one per line out of the detail cap.
    # ``advisories`` itself keeps the shape and the cap it always had: how a report is laid
    # out must not become a change in what is reported.
    absent = [item for item in advisories if item["kind"] == "obsolete"]
    other = [item for item in advisories if item["kind"] != "obsolete"]

    return {
        "status": verdict["status"],
        "count": len(files),
        "files": files[:LIST_LIMIT],
        "truncated": len(files) > LIST_LIMIT,
        "advisory_count": len(advisories),
        # Its own flag, distinct from "truncated" (findings only): the two lists are capped
        # independently, so one marker cannot answer for both.
        "advisories_truncated": len(advisories) > LIST_LIMIT,
        "advisories": advisories[:LIST_LIMIT],
        # The measured size of the absent class, uncapped, and its per-path detail (capped
        # like every other list here) for the flag that asks for it.
        "absent_count": len(absent),
        "absent_entries": absent[:LIST_LIMIT],
        # Everything that is NOT that one repeated problem: printed one line per advisory.
        "other_advisories": other[:LIST_LIMIT],
        "other_advisories_truncated": len(other) > LIST_LIMIT,
        "free_bytes": limit,
        "baseline_entries": verdict["baseline_entries"],
        "warnings": verdict["warnings"],
    }


def write_baseline(path: Path, kb_root: Path, free_bytes: Optional[int] = None,
                   bless: Sequence[str] = (), force: bool = False,
                   drop_absent: bool = False) -> int:
    """Record the live tree as the new ceilings, atomically, and report refusals.

    NARROW on purpose: adopting a NEW file is always allowed, but an EXISTING ceiling
    is never changed by this command - a raise (the one thing the ratchet exists to
    prevent) needs ``--ratchet-bless <path>`` or ``--ratchet-force``, and a slack
    ceiling is lowered deliberately with ``--ratchet-down <path>``, not as a side
    effect of a re-record. Every raise, refusal and HELD ceiling is printed rather
    than left to be found in the diff.

    The exit code is 0 only when nothing was refused AND nothing was held. A refusal
    means the file kept its old ceiling (or got none at all), so the baseline is
    incomplete; a HELD ceiling means an entry went un-remeasured. Either way a green
    exit would read as "the tree is recorded" when it is not.

    ``free_bytes`` is accepted for call compatibility and not used: the admission
    limit is ``tools/kb_size_ratchet:KB_MAX_NEW_FILE_BYTES``. A baseline that already
    pins ``free_bytes`` keeps that pin across re-records.

    ``drop_absent`` is OFF by default and that default is the point: a baseline entry
    whose file is not visible under ``kb_root`` is CARRIED into the written file at its
    frozen ceiling, because "absent from this checkout" is not "deleted" (a linked
    worktree sees only the TRACKED KB files - the gitignored half exists only
    in the primary checkout). Carried entries are persisted like any
    other - ``dump`` writes ``payload['files']`` wholesale and never asks the disk - and
    the run says how many it carried, as an ordinary note rather than a failure.

    A RE-RECORD IS NARROW about what is already recorded: it ADOPTS new files and
    never touches an EXISTING ceiling - not to lower it either, which is what makes
    it safe to re-run. A raise needs ``--ratchet-bless``/
    ``--ratchet-force``, and a slack ceiling is lowered deliberately with
    ``--ratchet-down <path>``; every ceiling this run declined to lower is printed as
    HELD and moves the exit code off 0, so a narrow record is never silent about what
    it left alone.

    REFUSES, writing nothing and exiting ``EXIT_INCOMPLETE``, when ``path`` belongs to
    a LINKED worktree (``refuse_linked_worktree_write``): only the PRIMARY checkout
    writes the baseline.
    """
    refusal = refuse_linked_worktree_write(path, "--ratchet-record")
    if refusal:
        print(refusal, file=sys.stderr)
        return EXIT_INCOMPLETE
    _ = free_bytes
    previous, _warnings = kb_size_ratchet.load_baseline(path)
    outcome = kb_size_ratchet.record(kb_root, previous, bless=bless, force=force,
                                     drop_absent=drop_absent, hold_existing=True)
    for item in outcome["added"]:
        print(f"kb_audit: NEW {item['path']} {item['bytes']} bytes")
    for item in outcome["lowered"]:
        print(f"kb_audit: LOWER {item['path']} {item['ceiling']} -> {item['bytes']} bytes (-{item['delta']})")
    for item in outcome["held"]:
        # NARROW by default: the file SHRANK and the ceiling stayed where it was signed
        # off. Printed as loudly as a refusal, because the run's exit code moves - a
        # re-record must never leave a reviewer believing it re-baselined the tree.
        print(f"kb_audit: HELD {item['path']} at {item['ceiling']} bytes - the file is "
              f"{item['bytes']} bytes on disk (-{item['delta']}) - --ratchet-record never "
              f"changes an existing ceiling; lower it deliberately with --ratchet-down "
              f"{item['path']} (or re-run with --ratchet-bless {item['path']} to accept "
              f"{item['bytes']} bytes)")
    for item in outcome["raised"]:
        print(f"kb_audit: RAISE {item['path']} {item['ceiling']} -> {item['bytes']} bytes (+{item['delta']})")
    for item in outcome["refused"]:
        print(f"kb_audit: REFUSED {item['path']} {item['ceiling']} -> {item['bytes']} bytes (+{item['delta']}) "
              f"- re-run with --ratchet-bless {item['path']} or --ratchet-force")
        if item.get("remedy"):
            # Blessing the growth is one answer; making the file fit is the other, and it
            # needs a command with the budget in it, not an adjective.
            print(f"kb_audit:   archival remedy: {item['remedy']}")
    if outcome["carried"]:
        # ONE line, phrased as work done rather than a problem: carrying is the default
        # and correct outcome, and every named entry is still in the baseline doing its
        # job. It is deliberately neither an error nor a finding, so it moves no exit
        # code - a re-record that carries 96 entries is a green, faithful record.
        carried = outcome["carried"]
        shown = ", ".join(carried[:5])
        if len(carried) > 5:
            shown += f" (+{len(carried) - 5} more)"
        print(f"kb_audit: CARRIED {len(carried)} baseline entr"
              f"{'y' if len(carried) == 1 else 'ies'} not on disk under this kb-root, "
              f"kept at their ceilings: {shown} - carried over, not deleted "
              f"(--drop-absent deletes them)")
    for warning in outcome["warnings"]:
        print(f"kb_audit: warning: {warning['message']}")
    payload = outcome["payload"]
    tmp = path.with_name(path.name + ".tmp")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(kb_size_ratchet.dump(payload), encoding="utf-8")
    os.replace(tmp, path)
    print(f"kb_audit: wrote {path.as_posix()} ({len(payload['files'])} entries, "
          f"{sum(payload['files'].values())} bytes)")
    if outcome["held"]:
        # Not an error, but not a green run either: the tree was recorded, and the
        # existing ceilings it declined to lower are the one thing a reader must not
        # assume were re-measured. Lowering them is a deliberate, named act. Printed
        # BEFORE the refusal summary, which stays the last word when there is one.
        print(f"kb_audit: {len(outcome['held'])} existing ceiling(s) held unchanged - "
              f"--ratchet-record never changes a recorded ceiling; lower one with "
              f"--ratchet-down <path> (or --ratchet-bless <path> to accept it)")
    if outcome["refused"]:
        print(f"kb_audit: {len(outcome['refused'])} path(s) refused - the baseline was written "
              f"WITHOUT them; re-run with --ratchet-bless <path> or --ratchet-force to accept "
              f"that growth")
        return 1
    if outcome["held"]:
        return 1
    return 0


def lower_baseline(path: Path, kb_root: Path, paths: Sequence[str]) -> int:
    """Lower the ceilings of exactly the named paths, atomically, and report refusals.

    ``--ratchet-record`` holds every EXISTING ceiling, but it still rebuilds the
    whole baseline from the live tree, so after an operation that touched ONE file
    it re-stamps the run's timestamp and re-lists absent entries and new files.
    This writes only the entries named on the command line and copies every other
    key and value through untouched, so the baseline diff is the list of files
    that shrank. The payload handed to ``ratchet_down`` is ``load_baseline``'s
    normalised one - integer ceilings, not ``{"bytes": N}`` wrappers.

    The exit code is 0 only when every named ceiling actually came down: a refusal
    leaves that ceiling where it was, so the baseline is not what was asked for and
    a green exit would read as "the ceilings were re-recorded" when they were not.

    REFUSES, writing nothing and exiting ``EXIT_INCOMPLETE``, when ``path`` belongs to
    a LINKED worktree (``refuse_linked_worktree_write``): only the PRIMARY checkout
    writes the baseline.
    """
    refusal = refuse_linked_worktree_write(path, "--ratchet-down")
    if refusal:
        print(refusal, file=sys.stderr)
        return EXIT_INCOMPLETE
    previous, _warnings = kb_size_ratchet.load_baseline(path)
    outcome = kb_size_ratchet.ratchet_down(kb_root, previous, paths, path)
    for item in outcome["lowered"]:
        print(f"LOWERED {item['path']}: {item['ceiling']} -> {item['bytes']}")
    for item in outcome["refused"]:
        # A refused entry does not always carry both numbers: an unbaselined path has
        # no ceiling to show and an absent one has no measurement. Printed as '-' rather
        # than omitted, so the column keeps its shape and no number is invented.
        print(f"REFUSED {item['path']}: {item['reason']} "
              f"(ceiling={item.get('ceiling', '-')} bytes={item.get('bytes', '-')})")
    if outcome["refused"]:
        return 1
    return 0


def _baseline_owner_kb_root(baseline_path: Path) -> Path:
    """The KB root of the repository that OWNS ``baseline_path``: the tree to ask git.

    Ownership has to be measured in the SAME work tree the baseline file is recorded
    for, and that is the tree the baseline file itself lives in.
    ``DEFAULT_BASELINE_PATH`` fixes the layout - ``<repo>/scripts/kb_size_baseline.json``
    - so the repository root is two levels above the file and the KB root under it is
    ``DEFAULT_KB_ROOT``. Nothing here consults the process cwd or a host path: the
    baseline's own location is the anchor for the listing ``tracked_paths`` asks for.

    Deliberately NOT ``resolve_kb_root``'s answer, even though that is the root the
    rest of this command holds. It answers a DIFFERENT question - where the runtime
    READS KB content - and it is anchored to the MAIN working tree, which in a linked
    worktree is another checkout's document set. Answering the ownership question with
    it produces a plausible-looking WRONG answer: measured against a vestigial
    main-tree KB, a non-empty listing of 7 tracked files kept 6 entries and dropped
    the other 47 - and because the listing was not EMPTY, the fail-closed guard in
    ``tracked_paths`` never fired.
    """
    return Path(baseline_path).parent.parent / DEFAULT_KB_ROOT


def _verdict(result: dict[str, Any]) -> str:
    stale = result["stale"]
    # A count of stale docs is only printed as a measurement when the check ran; a
    # check that did not run says NOT EVALUATED and what that costs, never "0 stale".
    if stale["status"] == "ok":
        measured = f"{stale['count']} stale"
    elif stale["unverified"]:
        measured = f"stale: NOT EVALUATED ({stale['reason']}) - staleness unmeasured"
    else:
        measured = f"stale: NOT EVALUATED ({stale['reason']}) - no tier-2 candidate to measure"
    duplicates = result["duplicates"]
    return (f"kb_audit: {measured}, {len(stale['unverified'])} unverified, {result['expired']['count']} expired, "
            f"{result['orphans']['count']} orphans, {duplicates['count']} duplicates, "
            f"{result['old_scratch']['count']} old-scratch, "
            f"{result['untiered']['count']} untiered")


def _path_facts(record: dict[str, Any]) -> str:
    """The two facts printed beside a path: its size, and whether a ceiling pins it."""
    size = record.get("bytes")
    size_text = f"{size} bytes" if isinstance(size, int) else "size unknown"
    return f"{size_text}, {'baselined' if record.get('baselined') else 'no baseline key'}"


def _duplicate_line(record: dict[str, Any], cwd: Path) -> str:
    """One duplicate pair per line: both paths and both sizes, so a reviewer can judge."""
    pairs = [f"{_display(path, cwd)} ({size} bytes)" if isinstance(size, int)
             else f"{_display(path, cwd)} (size unknown)"
             for path, size in zip(record["paths"], record["bytes"])]
    return f"{record['basename']}: " + ", ".join(pairs)


def _staleness_count_line(stale: dict[str, Any]) -> str:
    """The one line a reader trusts: a number only when a number was taken."""
    if stale["status"] == "ok":
        return f"count: {stale['count']}"
    if stale["unverified"]:
        return (f"count: NOT EVALUATED - {stale['reason']}; staleness is UNMEASURED "
                f"({len(stale['unverified'])} candidate(s) below were not checked)")
    return (f"count: NOT EVALUATED - {stale['reason']}; no tier-2 candidate exists, so nothing "
            f"was left unmeasured")


def _display(path: str, cwd: Path) -> str:
    try:
        rel = os.path.relpath(path, cwd)
    except ValueError:
        return path
    return path if rel.startswith("..") else rel


def absent_elsewhere(result: dict[str, Any]) -> Optional[Path]:
    """The main working tree, when this run genuinely knows where the absent files are.

    Two facts are required and neither is guessed. ``main_worktree`` is filled in only by
    the anchoring rule (git named a common dir shaped like ``<main>/.git``), so it is
    ``None`` for an explicit ``--kb-root`` and for a run whose anchor failed.
    ``linked_worktree`` says this checkout is NOT that tree: in a primary checkout the main
    working tree IS the checkout being audited, so entries absent from it are absent from
    the only place they could be, and naming it would invent a second location.
    """
    if not result.get("linked_worktree"):
        return None
    main_worktree = result.get("main_worktree")
    return Path(main_worktree) if main_worktree else None


def absent_entries_line(count: int, elsewhere: Optional[Path], cwd: Path,
                        *, verbose: bool = False) -> str:
    """ONE line for the whole baselined-but-absent class: count, class, and the fix.

    One line per file is one fact repeated, and a wall of it is how the advisories beside
    it get ignored. ``elsewhere`` is named only when :func:`absent_elsewhere` resolved it;
    otherwise the line states the measurement (absent from this checkout) and no location.
    """
    plural = "" if count == 1 else "s"
    line = f"  (advisory) {count} path{plural} baselined-but-absent from this checkout"
    if elsewhere is not None:
        line += (f" - they are in the main working tree {_display(elsewhere.as_posix(), cwd)};"
                 f" re-record there, or pass --drop-absent with --ratchet-record here to "
                 f"delete the entries")
    else:
        line += (" - re-recording CARRIES them at their ceilings ('absent from this checkout'"
                 " is not 'deleted'); --drop-absent with --ratchet-record deletes them")
    if not verbose:
        line += "; --verbose lists every path"
    return line


def render_text(result: dict[str, Any], cwd: Path, *, verbose: bool = False) -> str:
    kb_root_line = f"kb_audit: kb-root={_display(result['kb_root'], cwd)}"
    # ``.get``: a result built by a caller that predates the resolution rules (the
    # size-ratchet tests do exactly that) still renders - the source is unknown, not
    # fatal, and the root itself is still printed.
    if result.get("kb_root_source"):
        kb_root_line += f" ({result['kb_root_source']})"
    if result.get("main_worktree"):
        kb_root_line += f" - main working tree {_display(result['main_worktree'], cwd)}"
    out = [kb_root_line, ""]

    stale = result["stale"]
    out.append("== stale (tier 2: verified_against changed since last_verified) ==")
    out.append(_staleness_count_line(stale))
    out += [f"  {_display(i['path'], cwd)} <- changed: {', '.join(i['changed'])}" for i in stale["files"]]
    out += [f"  (unverified) {_display(i['path'], cwd)} - {_path_facts(i)} - {i['reason']}"
            for i in stale["unverified"]]
    out.append("")

    expired = result["expired"]
    out.append("== expired (expires_when is a date, and it has passed) ==")
    out.append(f"count: {expired['count']}")
    out += [f"  {_display(i['path'], cwd)} - expired {i['expires_when']}" for i in expired["files"]]
    out.append("")

    orphans = result["orphans"]
    out.append("== orphans (not reachable from ORIENTATION.md / LOG.md by link) ==")
    out.append(f"count: {orphans['count']}")
    out += [f"  {_display(i['path'], cwd)} - {_path_facts(i)}" for i in orphans["files"]]
    if orphans["truncated"]:
        out.append(f"  ... first {LIST_LIMIT} shown")
    out.append("")

    duplicates = result["duplicates"]
    out.append("== duplicates (two KB files with the same basename) ==")
    out.append(f"count: {duplicates['count']}")
    out += [f"  {_duplicate_line(i, cwd)} - {i['reason']}" for i in duplicates["files"]]
    out.append("")

    scratch = result["old_scratch"]
    out.append(f"== old-scratch (tier 3 older than {scratch['max_age_days']} days) ==")
    out.append(f"count: {scratch['count']}")
    out += [f"  {_display(i['path'], cwd)} - {i['age_days']}d old (by {i['dated_by']})" for i in scratch["files"]]
    out.append("")

    ratchet = result["size_ratchet"]
    out.append(f"== size ratchet (frozen ceilings; unbaselined files free up to {ratchet['free_bytes']} bytes) ==")
    out.append(f"count: {ratchet['count']}")
    if ratchet.get("status") == "uninitialised":
        out.append("  (uninitialised) no baseline yet - nothing is frozen; create one with --ratchet-record")
    for i in ratchet["files"]:
        out.append(f"  {_display(i['path'], cwd)} - {i['message']}")
        # A finding says the file is too big; only a command says what makes it fit.
        # The number is the ratchet's own derivation (split_target_bytes), never the
        # renderer's, and a ceiling with no derivable budget says so instead of naming
        # a number nothing can honour.
        remedy = i.get("remedy")
        out.append(f"    remedy: {remedy}" if remedy else
                   "    remedy: no --target-bytes is derivable from this ceiling - raise the "
                   "ceiling deliberately instead")
    if ratchet["truncated"]:
        out.append(f"  ... first {LIST_LIMIT} shown")
    # Advisories are capped at LIST_LIMIT too, and the findings marker above says nothing
    # about them: without their own total, 55 hidden advisories read as a complete list.
    out.append(f"  advisories: {ratchet['advisory_count']}")
    # The absent class prints as ONE line whatever its size (see absent_entries_line), so
    # its 40-path detail neither prints by default nor takes the detail cap from the
    # advisories that still print one per line.
    if ratchet["absent_count"]:
        elsewhere = absent_elsewhere(result)
        out.append(absent_entries_line(ratchet["absent_count"], elsewhere, cwd, verbose=verbose))
        if verbose:
            out += [f"  (advisory) {_display(i['path'], cwd)} - {i['message']}"
                    for i in ratchet["absent_entries"]]
            if ratchet["absent_count"] > len(ratchet["absent_entries"]):
                out.append(f"  ... first {LIST_LIMIT} absent paths shown")
    out += [f"  (advisory) {_display(i['path'], cwd)} - {i['message']}"
            for i in ratchet["other_advisories"]]
    if ratchet["other_advisories_truncated"]:
        out.append(f"  ... first {LIST_LIMIT} advisories shown")
    out.append("")

    untiered = result["untiered"]
    out.append("== untiered (no front-matter; not an error, but not owned either) ==")
    out.append(f"count: {untiered['count']}")
    out += [f"  {_display(p, cwd)}" for p in untiered["files"]]
    if untiered["truncated"]:
        out.append(f"  ... first {LIST_LIMIT} shown")
    out.append("")

    friction = result.get("friction")
    if friction is not None:
        out.append("== friction (top agent-reported friction points; opt-in, never a finding) ==")
        out.append(f"count: {friction['count']}")
        out += [f"  {e['count']}x {e['error_type']} - {e['description']}"
                f" (last seen {e['last_seen'] or 'never'}; seats: {', '.join(e['seats']) or 'none'})"
                for e in friction["entries"]]
        if friction["truncated"]:
            out.append(f"  ... first {len(friction['entries'])} shown")
        if friction["unknown_error_types"]:
            out.append(f"  warning: unknown error_type(s): {', '.join(friction['unknown_error_types'])}")
        if friction["malformed_lines"]:
            out.append(f"  warning: {friction['malformed_lines']} malformed line(s) skipped")
        out.append("")

    out.append(_verdict(result))
    return "\n".join(out)


# --- main -----------------------------------------------------------------


EXIT_EPILOG = """exit codes:
  0  the audit ran and found nothing (findings without --strict still exit 0)
  1  --strict, the audit ran, and it found rot
  2  INCOMPLETE: the audit did not finish, so no verdict can be issued - the stale
     check could not run and was not accepted as unmeasured (or --kb-root does
     not exist, or this checkout is a linked worktree and its kb root could not be
     a run that never measured staleness must not present its other findings as
     the whole answer."""


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="kb_audit.py",
                                description="stale / expired / orphans / old-scratch reports for the KB",
                                epilog=EXIT_EPILOG,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--kb-root", default=None,
                   help=f"knowledge base root (default: {DEFAULT_KB_ROOT} in the MAIN working tree, so a "
                        "linked worktree audits the KB the runtime reads). Given, it is used verbatim "
                        "and never re-anchored. When git cannot name the main work tree, a primary "
                        "checkout audits its own root and says so, while a linked worktree exits 2 "
                        "with NOT EVALUATED rather than audit a KB the runtime never reads")
    p.add_argument("--handoff", default=None,
                   help=f"handoff doc to check (default <kb-root>/project/{DEFAULT_HANDOFF_NAME})")
    p.add_argument("--json", action="store_true", help="emit one JSON object instead of the text report")
    p.add_argument("--strict", action="store_true",
                   help="exit 1 if there is any finding (exit 2 if the audit did not complete)")
    p.add_argument("--verbose", action="store_true",
                   help="with the text report: print every baselined-but-absent path individually "
                        "instead of the one collapsed advisory line that names their count (the "
                        "collapsed line always prints; this adds the paths under it)")
    p.add_argument("--accept-unmeasured-staleness", action="store_true",
                   dest="accept_unmeasured_staleness",
                   help="do not exit 2 when the stale check could not run (no git on PATH, or a "
                        "kb-root outside a work tree): the report still says NOT EVALUATED, but the "
                        "exit code then covers only the checks that did run")
    p.add_argument("--max-t3-age-days", type=int, default=DEFAULT_MAX_T3_AGE_DAYS,
                   help=f"age at which tier-3 is old scratch (default {DEFAULT_MAX_T3_AGE_DAYS})")
    p.add_argument("--baseline", default=None,
                   help=f"size-ratchet baseline file (default {DEFAULT_BASELINE_PATH.name} beside this script)")
    p.add_argument("--update-baseline", "--ratchet-record", action="store_true", dest="update_baseline",
                   help="record the live sizes: NEW files are adopted, and an EXISTING ceiling is "
                        "never changed - neither raised (that needs --ratchet-bless or "
                        "--ratchet-force) nor lowered (lower one deliberately with --ratchet-down "
                        "<path>); every ceiling left unchanged is printed and exits 1")
    p.add_argument("--ratchet-bless", action="append", default=None, metavar="PATH",
                   help="with --ratchet-record: permit this baselined path's existing ceiling to "
                        "CHANGE - to rise when the file grew, or to be lowered when it shrank "
                        "(repeatable; every change is printed)")
    p.add_argument("--ratchet-force", action="store_true",
                   help="with --ratchet-record: permit every existing ceiling to change, up or "
                        "down (every change is printed)")
    p.add_argument("--drop-absent", action="store_true", dest="drop_absent",
                   help="with --ratchet-record: DELETE the baseline entry of every baselined file that "
                        "is not on disk under this kb-root. OFF by default, and the default is the "
                        "protection: 'absent from this checkout' is not 'deleted' (a linked "
                        "worktree sees only the TRACKED KB files - the gitignored half "
                        "exists only in the primary checkout), so without this flag those "
                        "entries are "
                        "carried over at their frozen ceilings instead of being shredded")
    p.add_argument("--ratchet-down", action="append", default=None, metavar="PATH",
                   help="lower the ceiling of exactly this baselined path to its measured size; every "
                        "other entry is left untouched (repeatable). A grown, absent or unbaselined "
                        "path is refused, and any refusal exits 1")
    p.add_argument("--free-bytes", type=int, default=None,
                   help=f"size a measured file may reach without a baseline entry (default {DEFAULT_FREE_BYTES})")
    p.add_argument("--friction", action="store_true",
                   help="report the top friction points recorded by agents in <kb-root>/friction.jsonl "
                        "(opt-in; never affects --strict)")
    p.add_argument("--friction-top", type=int, default=kb_schema.FRICTION_TOP_N,
                   help=f"friction entries to show with --friction (default {kb_schema.FRICTION_TOP_N})")
    return p


def staleness_gap(result: dict[str, Any]) -> bool:
    """Whether the stale check was left UNMEASURED with something to measure.

    Zero candidates is NOT a gap: with nothing watched, "no tier-2 doc claims a
    dependency" is a complete answer, and calling it incomplete would fail every KB
    that has not adopted tier 2 yet (and would make the exit code depend on the
    absence of git alone, which is not the rot this check is about).
    """
    stale = result["stale"]
    return stale["status"] != "ok" and bool(stale["unverified"])


def staleness_gap_message(result: dict[str, Any], kb_root_arg: str, accepted: bool) -> list[str]:
    """What a reader needs after NOT EVALUATED: the reason, the cost, and two ways out."""
    stale = result["stale"]
    lines = [
        f"kb_audit: the stale check was NOT EVALUATED ({stale['reason']}).",
        f"kb_audit: consequence: staleness is UNMEASURED - {len(stale['unverified'])} tier-2 "
        f"candidate(s) were not checked, so nothing in this report says whether their claims "
        f"still hold.",
        f"kb_audit: to get a real answer, run it where git is on PATH: git --version >/dev/null && "
        f"python3 scripts/kb_audit.py --kb-root {kb_root_arg} --strict",
    ]
    if accepted:
        lines.append("kb_audit: accepted: --accept-unmeasured-staleness was given, so the exit code "
                     "covers only the checks that ran - the gap is printed, not measured.")
    else:
        lines.append("kb_audit: exit 2 = INCOMPLETE (a check could not run). If shipping without it "
                     "is the decision, say so with --accept-unmeasured-staleness; the report still "
                     "says NOT EVALUATED.")
    return lines


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cwd = Path.cwd()
    # KNOWN DEFECT - deliberately unfixed pending a design ruling; do not "tidy" this away.
    # This is the root every scan below READS: ``_resolve_kb_root`` anchors to the MAIN
    # working tree, and when the repo's main clone is bare - as this one's is - that anchor
    # is a vestigial skeleton holding a handful of documents. A --ratchet-record or
    # --ratchet-bless run started from a linked worktree then computes the WHOLE baseline
    # from the wrong KB population, silently, with nothing failing to say so. The fix's
    # shape: the scanned root should derive from the tree that OWNS the baseline, the way
    # _baseline_owner_kb_root already does for trackedness - a deliberate design call.
    # WHICH KB is audited is not a detail: see ``resolve_kb_root``. An explicit
    # --kb-root wins verbatim; otherwise the MAIN working tree's copy, because that is
    # the one the runtime reads - and a linked worktree's own copy is not.
    kb_root, kb_root_source, main_worktree, kb_root_reason = _resolve_kb_root(args.kb_root, REPO_ROOT)
    # The string a reader can retype: the flag as typed, else the root actually used.
    kb_root_arg = args.kb_root or kb_root.as_posix()
    if not kb_root.is_dir():
        print(f"kb_audit: kb-root not found: {kb_root_arg}", file=sys.stderr)
        return EXIT_INCOMPLETE  # nothing could be audited: no verdict, same code as a gap
    # Read once, from the ``.git`` FILE a linked worktree carries, and used for both the
    # refusal below and the report's right to name the main working tree's KB.
    this_checkout_is_linked = linked_worktree_of(REPO_ROOT) is not None
    notice = kb_root_notice(kb_root, kb_root_source, kb_root_reason, REPO_ROOT)
    if notice:
        # stderr, and BEFORE the report: the audit below cannot answer the question
        # the reader asked, and stdout stays a whole report (and valid JSON).
        print(notice, file=sys.stderr)
    if kb_root_source == "repo-root" and this_checkout_is_linked:
        # ...and that is the END of the run. The notice above alone would have let the
        # audit measure this worktree's copy of the KB - a linked worktree sees
        # only the TRACKED KB files (the gitignored half exists only in the
        # primary checkout) - the copy the runtime never reads - and a
        # --ratchet-record would then have frozen ceilings for it and carried
        # every absent entry (see write_baseline). The anchor is the one
        # question here that cannot be answered by guessing, so its failure is NOT
        # EVALUATED and exits 2, the same code as a staleness gap: nothing was measured,
        # so nothing is claimed, and nothing is written. A primary checkout never lands
        # here - its own root IS the main working tree, so its fallback is the right
        # answer and it keeps auditing.
        print(f"kb_audit: NOT EVALUATED - the kb root could not be anchored to the main "
              f"working tree ({kb_root_reason}), so no check ran and no baseline was written.",
              file=sys.stderr)
        print(f"kb_audit: a linked worktree's own {kb_root.as_posix()} is not the KB the "
              f"runtime reads, so auditing it answers a question nobody asked. Re-run where "
              f"git is on PATH, or name the root meant with --kb-root.", file=sys.stderr)
        return EXIT_INCOMPLETE
    handoff = Path(os.path.abspath(args.handoff)) if args.handoff else kb_root / "project" / DEFAULT_HANDOFF_NAME
    baseline_path = Path(os.path.abspath(args.baseline)) if args.baseline else DEFAULT_BASELINE_PATH
    if args.update_baseline:
        if kb_root_source == "main-worktree":
            # ONE line, and only when the root is not the obvious one: --ratchet-record
            # freezes ceilings for the KB it MEASURED, and in a linked worktree that is
            # the main tree's, not this checkout's. Every other source is self-evident
            # (explicit = as typed, repo-root in a plain checkout = this directory), so
            # it stays silent rather than narrating the obvious.
            print(f"kb_audit: kb-root={kb_root.as_posix()} (main-worktree) - recording "
                  f"ceilings for the MAIN working tree's KB, not this checkout's")
        return write_baseline(baseline_path, kb_root, args.free_bytes,
                              args.ratchet_bless or (), args.ratchet_force, args.drop_absent)
    if args.ratchet_down:
        return lower_baseline(baseline_path, kb_root, args.ratchet_down)
    baseline = load_baseline(baseline_path)

    kb = kb_schema.discover(kb_root)
    docs = [load_doc(path) for path in kb.values()]
    today = dt.date.today()
    result: dict[str, Any] = {
        "kb_root": kb_root.as_posix(),
        "kb_root_source": kb_root_source,
        "main_worktree": main_worktree.as_posix() if main_worktree is not None else None,
        # Whether the main working tree resolved above is a DIFFERENT checkout from this one
        # (see absent_elsewhere): the report may name it only when it is.
        "linked_worktree": this_checkout_is_linked,
        "doc_count": len(docs),
        "handoff": {"path": handoff.as_posix(), "exists": handoff.is_file()},
        "stale": report_stale(docs, kb_root, baseline["files"]),
        "expired": report_expired(docs, today),
        "orphans": report_orphans(kb, baseline["files"]),
        "duplicates": report_duplicates(kb),
        "old_scratch": report_old_scratch(docs, today, args.max_t3_age_days),
        "untiered": report_untiered(docs),
        "size_ratchet": report_size_ratchet(kb_root, baseline, args.free_bytes),
    }
    if args.friction:
        # Opt-in and read-only: absent unless asked for, so the default report is
        # byte-identical to what it was before the ledger existed.
        result["friction"] = report_friction(kb_root, args.friction_top)
    result["verdict"] = _verdict(result)

    if args.json:
        print(json.dumps(result, indent=2))
    else:
        if not handoff.is_file():
            print(f"kb_audit: handoff not found at {_display(handoff.as_posix(), cwd)} - skipping that check")
        print(render_text(result, cwd, verbose=args.verbose))

    # A freshness count that was never taken is not a zero, and it is not "rot"
    # either: it is an audit that did not complete. That is reported as its own
    # exit code (2) BEFORE the rot check, because today's tree exits 1 on size
    # drift alone - which is exactly how the missing git stayed invisible.
    unmeasured = staleness_gap(result)
    if unmeasured:
        for line in staleness_gap_message(result, kb_root_arg, args.accept_unmeasured_staleness):
            # stderr: the report on stdout stays a whole report (and valid JSON).
            print(line, file=sys.stderr)

    # Friction is deliberately absent from this sum: recorded friction events are
    # observations, not defects, so they never move the exit code.
    # A freshness count that was never taken is not a zero: when candidates exist
    # but the check could not run, the check is UNCOUNTABLE and --strict must go
    # red rather than read as clean. With no candidate at all there is nothing to
    # count, so nothing is hiding.
    stale = result["stale"]
    stale_findings = (stale["count"] if stale["status"] == "ok"
                      else (1 if stale["unverified"] else 0))
    findings = stale_findings \
        + result["expired"]["count"] + result["orphans"]["count"] + result["old_scratch"]["count"] \
        + result["duplicates"]["count"] + result["size_ratchet"]["count"]
    if unmeasured and not args.accept_unmeasured_staleness:
        return EXIT_INCOMPLETE
    return EXIT_ROT if (args.strict and findings) else EXIT_CLEAN


if __name__ == "__main__":
    raise SystemExit(main())
