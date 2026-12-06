#!/usr/bin/env python3
"""kb_audit - four reports the four-tier knowledge base needs, and nothing else.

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
* **The stale check needs git.** Without git, or with a kb-root outside a work
  tree, the report says UNKNOWN and why, and the candidates it could not measure
  are reported as unverified - never counted as stale. It never passes silently
  and never crashes: an unrun check is not a clean check.
* **Link targets outside the kb-root** are followed for reachability but are
  never orphans themselves - they are not part of the KB.

Exit is 0 even with findings unless ``--strict``; findings are a report, not a
verdict, and a check that fails the build over an orphan gets disabled.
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
from typing import Any, Sequence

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

DEFAULT_KB_ROOT = ".thoughtmachine/knowledge"
DEFAULT_MAX_T3_AGE_DAYS = 14
DEFAULT_HANDOFF_NAME = "HANDOFF.md"
LIST_LIMIT = 40  # report caps: enough to act on, short enough to read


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


# --- reports --------------------------------------------------------------


def report_stale(docs: Sequence[Doc], repo: Path) -> dict[str, Any]:
    candidates = [d for d in docs if d.tier == "2" and d.verified_against]
    usable, why = git_usable(repo)
    if not usable:
        # No candidate was measured, so none of them is known to be stale: a count
        # that was never taken must not be printed as a measurement. The candidates
        # go to ``unverified`` WITH the reason, so an unrun check stays visible
        # without reading as a finding.
        return {"status": "unknown", "reason": why, "count": 0, "files": [],
                "unverified": [{"path": d.path.as_posix(), "reason": why} for d in candidates]}
    files: list[dict[str, Any]] = []
    unverified: list[dict[str, str]] = []
    cache: dict[tuple[str, str], str] = {}
    for doc in candidates:
        if doc.last_verified is None:
            unverified.append({"path": doc.path.as_posix(), "reason": "no parseable last_verified"})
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
            unverified.append({"path": doc.path.as_posix(), "reason": unrun})
    return {"status": "ok", "reason": "", "count": len(files), "files": files, "unverified": unverified}


def report_expired(docs: Sequence[Doc], today: dt.date) -> dict[str, Any]:
    files = [{"path": d.path.as_posix(), "expires_when": d.expires_when.isoformat()}
             for d in docs
             if d.tier in ("2", "3") and d.expires_when is not None and d.expires_when < today]
    return {"count": len(files), "files": files}


def report_orphans(kb: dict[str, Path]) -> dict[str, Any]:
    """Reachability over the shared link graph, reported as paths."""
    roots = [key for key in kb_schema.DEFAULT_ROOTS if key in kb]
    graph = kb_schema.link_graph(kb, roots=roots)
    orphans = [kb[key].as_posix() for key in graph["unreachable"]]
    return {
        "count": len(orphans),
        "roots": [kb[key].as_posix() for key in roots],
        "files": orphans[:LIST_LIMIT],
        "truncated": len(orphans) > LIST_LIMIT,
    }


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


# --- output ---------------------------------------------------------------


def _verdict(result: dict[str, Any]) -> str:
    stale = result["stale"]
    # A count of stale docs is only printed as a measurement when the check ran.
    measured = (f"{stale['count']} stale" if stale["status"] == "ok"
                else f"stale: UNKNOWN ({stale['reason']})")
    return (f"kb_audit: {measured}, {len(stale['unverified'])} unverified, {result['expired']['count']} expired, "
            f"{result['orphans']['count']} orphans, {result['old_scratch']['count']} old-scratch, "
            f"{result['untiered']['count']} untiered")


def _display(path: str, cwd: Path) -> str:
    try:
        rel = os.path.relpath(path, cwd)
    except ValueError:
        return path
    return path if rel.startswith("..") else rel


def render_text(result: dict[str, Any], cwd: Path) -> str:
    out = [f"kb_audit: kb-root={_display(result['kb_root'], cwd)}", ""]

    stale = result["stale"]
    out.append("== stale (tier 2: verified_against changed since last_verified) ==")
    out.append(f"count: UNKNOWN - {stale['reason']}" if stale["status"] != "ok" else f"count: {stale['count']}")
    out += [f"  {_display(i['path'], cwd)} <- changed: {', '.join(i['changed'])}" for i in stale["files"]]
    out += [f"  (unverified) {_display(i['path'], cwd)} - {i['reason']}" for i in stale["unverified"]]
    out.append("")

    expired = result["expired"]
    out.append("== expired (expires_when is a date, and it has passed) ==")
    out.append(f"count: {expired['count']}")
    out += [f"  {_display(i['path'], cwd)} - expired {i['expires_when']}" for i in expired["files"]]
    out.append("")

    orphans = result["orphans"]
    out.append("== orphans (not reachable from ORIENTATION.md / LOG.md by link) ==")
    out.append(f"count: {orphans['count']}")
    out += [f"  {_display(p, cwd)}" for p in orphans["files"]]
    if orphans["truncated"]:
        out.append(f"  ... first {LIST_LIMIT} shown")
    out.append("")

    scratch = result["old_scratch"]
    out.append(f"== old-scratch (tier 3 older than {scratch['max_age_days']} days) ==")
    out.append(f"count: {scratch['count']}")
    out += [f"  {_display(i['path'], cwd)} - {i['age_days']}d old (by {i['dated_by']})" for i in scratch["files"]]
    out.append("")

    untiered = result["untiered"]
    out.append("== untiered (no front-matter; not an error, but not owned either) ==")
    out.append(f"count: {untiered['count']}")
    out += [f"  {_display(p, cwd)}" for p in untiered["files"]]
    if untiered["truncated"]:
        out.append(f"  ... first {LIST_LIMIT} shown")
    out += ["", _verdict(result)]
    return "\n".join(out)


# --- main -----------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="kb_audit.py",
                                description="stale / expired / orphans / old-scratch reports for the KB")
    p.add_argument("--kb-root", default=DEFAULT_KB_ROOT, help=f"knowledge base root (default {DEFAULT_KB_ROOT})")
    p.add_argument("--handoff", default=None,
                   help=f"handoff doc to check (default <kb-root>/project/{DEFAULT_HANDOFF_NAME})")
    p.add_argument("--json", action="store_true", help="emit one JSON object instead of the text report")
    p.add_argument("--strict", action="store_true", help="exit 1 if there is any finding")
    p.add_argument("--max-t3-age-days", type=int, default=DEFAULT_MAX_T3_AGE_DAYS,
                   help=f"age at which tier-3 is old scratch (default {DEFAULT_MAX_T3_AGE_DAYS})")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cwd = Path.cwd()
    kb_root = Path(os.path.abspath(args.kb_root))
    if not kb_root.is_dir():
        print(f"kb_audit: kb-root not found: {args.kb_root}", file=sys.stderr)
        return 2
    handoff = Path(os.path.abspath(args.handoff)) if args.handoff else kb_root / "project" / DEFAULT_HANDOFF_NAME

    kb = kb_schema.discover(kb_root)
    docs = [load_doc(path) for path in kb.values()]
    today = dt.date.today()
    result: dict[str, Any] = {
        "kb_root": kb_root.as_posix(),
        "doc_count": len(docs),
        "handoff": {"path": handoff.as_posix(), "exists": handoff.is_file()},
        "stale": report_stale(docs, kb_root),
        "expired": report_expired(docs, today),
        "orphans": report_orphans(kb),
        "old_scratch": report_old_scratch(docs, today, args.max_t3_age_days),
        "untiered": report_untiered(docs),
    }
    result["verdict"] = _verdict(result)

    if args.json:
        print(json.dumps(result, indent=2))
    else:
        if not handoff.is_file():
            print(f"kb_audit: handoff not found at {_display(handoff.as_posix(), cwd)} - skipping that check")
        print(render_text(result, cwd))

    findings = (result["stale"]["count"] if result["stale"]["status"] == "ok" else 0) \
        + result["expired"]["count"] + result["orphans"]["count"] + result["old_scratch"]["count"]
    return 1 if (args.strict and findings) else 0


if __name__ == "__main__":
    raise SystemExit(main())
