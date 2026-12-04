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

WHAT THIS CANNOT SEE (read before trusting the numbers)
------------------------------------------------------
* **Front-matter is parsed here, not stripped by the KB tool.** The KB has not
  been taught about front-matter, so readers and naive greps still see those
  lines as content. Parsing them does not change that.
* **Orphan analysis is link-based only.** A file named in prose is still an
  orphan; a link from a tier-0 log keeps a dead doc "reachable" forever.
* **The parser is deliberately small**: ``key: scalar``, ``key:`` + ``  - item``
  lists, inline ``[]``, and a trailing ``#`` comment on a scalar. No nested
  maps, multi-line scalars, quoting or anchors; a ``#`` inside a quoted scalar
  reads as a comment. What it cannot parse is ignored, never guessed at.
* **The stale check needs git.** Without git, or with a kb-root outside a work
  tree, the report says UNKNOWN and why. It never passes silently and never
  crashes: an unrun check is not a clean check.
* **Only ``.md`` files** are audited for tier, expiry and orphanage.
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
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

DEFAULT_KB_ROOT = ".thoughtmachine/knowledge"
DEFAULT_MAX_T3_AGE_DAYS = 14
DEFAULT_HANDOFF_NAME = "HANDOFF.md"
_FM_DELIM = "---"
_COMMENT_RE = re.compile(r"\s+#.*$")
_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
_SKIP_PREFIXES = ("#", "mailto:")
_LIST_LIMIT = 40  # report caps: enough to act on, short enough to read


# --- front-matter ----------------------------------------------------------


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _scalar(raw: str) -> str:
    """Strip a trailing ``#`` comment from a scalar, then unquote it."""
    return _unquote(_COMMENT_RE.sub("", raw).strip())


def parse_front_matter(text: str) -> tuple[dict[str, Any], bool]:
    """Parse a leading ``---`` block into ``(meta, has_front_matter)``.

    Values are ``str`` or ``list[str]``. No closing delimiter means the file is
    untiered rather than swallowed as one giant scalar.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != _FM_DELIM:
        return {}, False
    meta: dict[str, Any] = {}
    current: str | None = None
    for line in lines[1:]:
        if line.strip() == _FM_DELIM:
            return meta, True
        stripped = line.strip()
        if not stripped:
            current = None
            continue
        if stripped.startswith("- ") and current is not None:
            item = _scalar(stripped[2:])
            if not isinstance(meta.get(current), list):
                meta[current] = []
            meta[current].append(item)
            continue
        if ":" in stripped:
            key, _, rest = stripped.partition(":")
            current = key.strip()
            rest = rest.strip()
            meta[current] = [] if rest in ("", "[]") else _scalar(rest)
            continue
        current = None
    return {}, False


def as_date(value: Any) -> dt.date | None:
    """Accept ``YYYY-MM-DD`` only; anything else is 'not a date'."""
    if not isinstance(value, str):
        return None
    try:
        return dt.date.fromisoformat(value.strip())
    except ValueError:
        return None


def as_str(value: Any) -> str:
    if isinstance(value, list):
        return as_str(value[0]) if value else ""
    return _unquote(str(value)).strip() if value is not None else ""


def as_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [v for v in (as_str(item) for item in value) if v]
    text = as_str(value)
    if not text or text == "[]":
        return []
    return [part.strip() for part in text.split(",") if part.strip()]


# --- documents -------------------------------------------------------------


@dataclass
class Doc:
    path: Path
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
    meta, has_fm = parse_front_matter(text)
    return Doc(
        path=path,
        tier=(as_str(meta.get("tier")) if has_fm else "") or "unknown",
        owner=as_str(meta.get("owner")),
        created=as_date(meta.get("created")),
        last_verified=as_date(meta.get("last_verified")),
        verified_against=as_list(meta.get("verified_against")),
        expires_when=as_date(meta.get("expires_when")),
    )


def markdown_files(root: Path) -> list[Path]:
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if name.lower().endswith(".md"):
                found.append(Path(os.path.abspath(os.path.join(dirpath, name))))
    return found


# --- git ------------------------------------------------------------------


def git_usable(repo: Path) -> tuple[bool, str]:
    """Whether git can answer the stale question at all, and if not, why."""
    if shutil.which("git") is None:
        return False, "git not found on PATH"
    try:
        proc = subprocess.run(["git", "-C", str(repo), "rev-parse", "--is-inside-work-tree"],
                              capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"git could not be executed ({exc})"
    if proc.returncode != 0 or proc.stdout.strip() != "true":
        detail = (proc.stderr or proc.stdout).strip().splitlines()
        return False, f"kb-root is not inside a git work tree ({detail[0] if detail else 'rev-parse failed'})"
    return True, ""


def git_touched_since(repo: Path, since: dt.date, rel_path: str) -> bool:
    """True if ``rel_path`` appears in any commit dated on or after ``since``."""
    cmd = ["git", "-C", str(repo), "-c", "safe.directory=*", "log",
           f"--since={since.isoformat()}", "--name-only", "--pretty=format:", "--", rel_path]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0 and bool(proc.stdout.strip())


# --- reports --------------------------------------------------------------


def report_stale(docs: Sequence[Doc], repo: Path) -> dict[str, Any]:
    candidates = [d for d in docs if d.tier == "2" and d.verified_against]
    usable, why = git_usable(repo)
    if not usable:
        return {"status": "unknown", "reason": why, "count": len(candidates), "files": [], "skipped": []}
    files: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    cache: dict[tuple[str, str], bool] = {}
    for doc in candidates:
        if doc.last_verified is None:
            skipped.append({"path": doc.path.as_posix(), "reason": "no parseable last_verified"})
            continue
        changed = []
        for rel in doc.verified_against:
            key = (doc.last_verified.isoformat(), rel)
            if key not in cache:
                cache[key] = git_touched_since(repo, doc.last_verified, rel)
            if cache[key]:
                changed.append(rel)
        if changed:
            files.append({"path": doc.path.as_posix(), "changed": changed})
    return {"status": "ok", "reason": "", "count": len(files), "files": files, "skipped": skipped}


def report_expired(docs: Sequence[Doc], today: dt.date) -> dict[str, Any]:
    files = [{"path": d.path.as_posix(), "expires_when": d.expires_when.isoformat()}
             for d in docs
             if d.tier in ("2", "3") and d.expires_when is not None and d.expires_when < today]
    return {"count": len(files), "files": files}


def link_targets(doc_path: Path) -> list[Path]:
    """Every link in ``doc_path`` that resolves to a real markdown file."""
    try:
        text = doc_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out: list[Path] = []
    for match in _LINK_RE.finditer(text):
        target = match.group(1).strip()
        if target.startswith("<") and target.endswith(">"):
            target = target[1:-1].strip()
        if not target or "://" in target or target.startswith(_SKIP_PREFIXES):
            continue
        target = target.split("#", 1)[0].split("?", 1)[0].strip()
        if not target:
            continue
        candidate = Path(target) if target.startswith("/") else doc_path.parent / target
        candidate = Path(os.path.abspath(os.path.normpath(str(candidate))))
        if candidate.is_file() and candidate.suffix.lower() == ".md":
            out.append(candidate)
    return out


def report_orphans(docs: Sequence[Doc], kb_root: Path) -> dict[str, Any]:
    known = {d.path for d in docs}
    roots = [Path(os.path.abspath(p)) for p in
             (kb_root / "project" / "ORIENTATION.md", kb_root / "project" / "LOG.md") if p.is_file()]
    seen: set[Path] = set()
    queue = list(roots)
    while queue:
        current = queue.pop()
        if current in seen or current not in known:
            continue
        seen.add(current)
        queue.extend(t for t in link_targets(current) if t not in seen)
    orphans = sorted(p for p in known if p not in seen)
    return {
        "count": len(orphans),
        "roots": [p.as_posix() for p in roots],
        "files": [p.as_posix() for p in orphans[:_LIST_LIMIT]],
        "truncated": len(orphans) > _LIST_LIMIT,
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
    return {"count": len(files), "files": files[:_LIST_LIMIT], "truncated": len(files) > _LIST_LIMIT}


# --- output ---------------------------------------------------------------


def _verdict(result: dict[str, Any]) -> str:
    return (f"kb_audit: {result['stale']['count']} stale, {result['expired']['count']} expired, "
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
    out += [f"  (skipped) {_display(i['path'], cwd)} - {i['reason']}" for i in stale["skipped"]]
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
        out.append(f"  ... first {_LIST_LIMIT} shown")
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
        out.append(f"  ... first {_LIST_LIMIT} shown")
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

    docs = [load_doc(p) for p in markdown_files(kb_root)]
    today = dt.date.today()
    result: dict[str, Any] = {
        "kb_root": kb_root.as_posix(),
        "doc_count": len(docs),
        "handoff": {"path": handoff.as_posix(), "exists": handoff.is_file()},
        "stale": report_stale(docs, kb_root),
        "expired": report_expired(docs, today),
        "orphans": report_orphans(docs, kb_root),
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
