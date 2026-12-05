#!/usr/bin/env python3
"""check_repo_hygiene - classify every untracked path in a checkout.

WHY THIS EXISTS
---------------
``git status`` reports an untracked path with one bit: untracked. That single bit
cannot tell three very different things apart:

  a) a **live worker worktree** under ``.worktrees/`` - another seat's checkout,
      untracked here because nothing records it as a submodule, and not ours to
      touch;
  b) **dead scratch** - ``.tmp-pytest/``, ``.tmp-wt-jsr/``, ``.tm-kb536/``: what a
      finished seat left behind, safe to reap;
  c) a **real unclaimed artifact** - a doc, a script, a fixture somebody wrote and
      never committed. This is the only class that needs a human to decide.

So this script classifies every untracked path into one of those classes, and
prints the smallest facts that decide the human case: how old and how big.

WHAT THIS IS NOT
----------------
This CANNOT be a CI working-tree check. CI checks out a branch and never sees the
agent's untracked files, so a CI job running this would inspect a clean checkout
and pass every time - a green light that proves nothing. The enforcement point is
local or dispatch-time, in the tree where the untracked files actually are. What
CI can test is the classifier itself: ``tests/test_repo_hygiene_allowlist.py``.

This script only reads: it writes nothing, deletes nothing, and never stages,
commits, moves or removes a path. ``--strict`` changes the exit code, not the
tree - deciding what to do with an unowned artifact is the human's call.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import subprocess
import sys
import time
from pathlib import Path

#: Classes, in report order. The order is also the precedence of the rules.
ALLOWED = "allowed"
LIVE_WORKTREE = "live-worktree"
DEAD_SCRATCH = "dead-scratch"
UNOWNED_ARTIFACT = "unowned-artifact"

CLASSES = (LIVE_WORKTREE, DEAD_SCRATCH, ALLOWED, UNOWNED_ARTIFACT)

#: Directory (or file) names that are scratch by construction, matched with
#: fnmatch against every component of a path. Deliberately a closed list: an
#: open "looks like scratch" heuristic is how a real artifact gets reaped.
SCRATCH_PATTERNS = (
    ".tmp-*",
    ".tmp-wt-*",
    ".tm-kb*",
    ".tm-node*",
    ".scratch",
    "*.tmp",
    ".pytest_cache",
    "node_modules",
    "__pycache__",
    ".venv",
    "dist",
    "build",
    ".coverage",
    "*.orig",
    "*.rej",
    "*~",
)

#: Paths an agent is allowed to write into without committing. Small and
#: explicit on purpose: every entry here is a place untracked files may live
#: forever, so each one needs an owner. ``.github/`` is not here, because a
#: workflow file is a deliverable, not scratch.
ALLOWED_PATHS = (".thoughtmachine/working_docs", ".thoughtmachine/pr")

GIT_UNAVAILABLE = "hygiene: git unavailable, classification skipped"
UNOWNED_ADVICE = "unowned: commit it, move it under .thoughtmachine/, or delete it"

#: Bound on the age/size walk, so one runaway directory cannot hang a dispatch.
WALK_CAP = 20_000


def _components(rel_posix):
    """Split a repo-relative POSIX path into non-empty components."""
    return [part for part in rel_posix.split("/") if part not in ("", ".")]


def _is_under(parts, prefix):
    """True if ``parts`` is ``prefix`` or lies inside it."""
    return bool(prefix) and parts[: len(prefix)] == prefix


def classify_path(rel_posix, *, worktree_rels, scratch_patterns):
    """Classify one repo-relative POSIX path. Pure: no git, no filesystem.

    The rules run in order, so a worktree nested inside a scratch directory
    stays a worktree, and a scratch directory inside an allowed path stays
    scratch. Anything matched by no rule is ``UNOWNED_ARTIFACT``: the default is
    "a human must look", never "fine".
    """
    parts = _components(rel_posix)
    if not parts:
        return UNOWNED_ARTIFACT
    for worktree in worktree_rels:
        if _is_under(parts, _components(worktree)):
            return LIVE_WORKTREE
    for part in parts:
        if any(fnmatch.fnmatchcase(part, pattern) for pattern in scratch_patterns):
            return DEAD_SCRATCH
    for allowed in ALLOWED_PATHS:
        if _is_under(parts, _components(allowed)):
            return ALLOWED
    return UNOWNED_ARTIFACT


def summarise(class_names):
    """Count class names. Every class is present in the result, zeros included."""
    counts = {name: 0 for name in CLASSES}
    for name in class_names:
        counts[name] = counts.get(name, 0) + 1
    return counts


def age_and_size(path, *, now=None, cap=WALK_CAP):
    """Newest mtime and total size under ``path``.

    Returns ``(age_days, total_bytes, truncated)``. ``truncated`` is True when the
    walk hit ``cap`` files, i.e. the size is a floor and not a measurement.
    """
    now = time.time() if now is None else now
    try:
        info = path.stat()
    except OSError:
        return (0.0, 0, False)
    newest = info.st_mtime
    if not path.is_dir():
        return (max(0.0, (now - newest) / 86400.0), info.st_size, False)

    total = 0
    seen = 0
    truncated = False
    for dirpath, _dirnames, filenames in os.walk(path, onerror=lambda _err: None):
        for name in filenames:
            seen += 1
            if seen > cap:
                truncated = True
                break
            try:
                child = os.stat(os.path.join(dirpath, name))
            except OSError:
                continue
            total += child.st_size
            newest = max(newest, child.st_mtime)
        if truncated:
            break
    return (max(0.0, (now - newest) / 86400.0), total, truncated)


def _git(root, args):
    """Run git with an argv list (never a shell). Returns stdout text or None."""
    try:
        done = subprocess.run(
            ["git", *args],
            cwd=str(root),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except OSError:
        return None  # git is not installed at all
    if done.returncode != 0:
        return None
    return done.stdout.decode("utf-8", "surrogateescape")


def resolve_root(explicit):
    """The checkout to report on: ``--root``, else git's toplevel, else this repo."""
    if explicit:
        return Path(explicit).resolve()
    toplevel = _git(Path.cwd(), ("rev-parse", "--show-toplevel"))
    if toplevel:
        return Path(toplevel.strip()).resolve()
    return Path(__file__).resolve().parent.parent


def collect(root):
    """Return ``(untracked_rels, worktree_rels)``, or None when git cannot answer.

    ``None`` is not "clean": the caller must say so out loud and exit 2.
    """
    status = _git(root, ("status", "--porcelain", "-z", "-uall"))
    if status is None:
        return None
    untracked = []
    for entry in status.split("\0"):
        if entry.startswith("?? "):
            untracked.append(entry[3:])

    worktrees = set()
    listing = _git(root, ("worktree", "list", "--porcelain")) or ""
    for line in listing.splitlines():
        if not line.startswith("worktree "):
            continue
        try:
            relative = Path(line[len("worktree "):]).resolve().relative_to(root)
        except ValueError:
            continue  # a worktree outside this checkout cannot collide with a relative path
        posix = relative.as_posix()
        if posix != ".":
            worktrees.add(posix)
    return (sorted(untracked), worktrees)


def merged_worktrees(root, worktrees):
    """Registered worktrees whose HEAD is already an ancestor of this HEAD.

    Diagnostic only: a merged worktree is still someone's tree, so it is still
    ``LIVE_WORKTREE``. It is simply the one that can be pruned without losing work.
    """
    merged = []
    for worktree in sorted(worktrees):
        head = _git(root, ("-C", worktree, "rev-parse", "HEAD"))
        if head is None:
            continue
        if _git(root, ("merge-base", "--is-ancestor", head.strip(), "HEAD")) is not None:
            merged.append(worktree)
    return merged


def _human_age(days):
    return f"{days * 24.0:.1f}h" if days < 1.0 else f"{days:.1f}d"


def _human_size(total):
    if total < 1024:
        return str(total) + "B"
    if total < 1024 ** 2:
        return f"{total / 1024:.1f}K"
    return f"{total / 1024 ** 2:.1f}M"


def render_text(records):
    """One line per path, grouped by class, then a summary line."""
    out = []
    for name in CLASSES:
        group = sorted((r for r in records if r[0] == name), key=lambda r: r[1])
        if not group:
            continue
        out.append(f"{name} ({len(group)})")
        for _cls, rel, age_days, total_bytes, truncated in group:
            mark = "+" if truncated else ""
            out.append(
                f"  {name:<16}  {_human_age(age_days):>7}  "
                f"{_human_size(total_bytes):>7}{mark}  {rel}"
            )
    counts = summarise(r[0] for r in records)
    tally = ", ".join(f"{name}={counts[name]}" for name in CLASSES)
    out.append(f"hygiene: {len(records)} untracked path(s): {tally}")
    return "\n".join(out)


def build_payload(root, records):
    counts = summarise(r[0] for r in records)
    classes = {}
    for name in CLASSES:
        classes[name] = [
            {"path": rel, "age_days": round(age_days, 3), "bytes": total_bytes}
            for _cls, rel, age_days, total_bytes, _truncated in sorted(
                (r for r in records if r[0] == name), key=lambda r: r[1]
            )
        ]
    return {"root": root.as_posix(), "classes": classes, "counts": counts, "git": "ok"}


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="check_repo_hygiene.py",
        description=(
            "Classify every untracked path as live worktree, dead scratch, allowed "
            "or unowned artifact. Reads only; writes and deletes nothing."
        ),
    )
    parser.add_argument("--root", metavar="PATH", help="checkout to inspect (default: git toplevel)")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="exit 1 if any path is an unowned artifact (for dispatch-time gates)",
    )
    parser.add_argument("--json", action="store_true", help="machine-readable report")
    args = parser.parse_args(argv)

    root = resolve_root(args.root)
    collected = collect(root)
    if collected is None:
        print(GIT_UNAVAILABLE)
        return 2
    untracked, worktrees = collected

    records = []
    for rel in untracked:
        cls = classify_path(rel, worktree_rels=worktrees, scratch_patterns=SCRATCH_PATTERNS)
        age_days, total_bytes, truncated = age_and_size(root / rel)
        records.append((cls, rel, age_days, total_bytes, truncated))

    counts = summarise(r[0] for r in records)
    if args.json:
        print(json.dumps(build_payload(root, records), indent=2, sort_keys=False))
    else:
        print(render_text(records))
        merged = merged_worktrees(root, worktrees)
        if merged:
            print("hygiene: worktree HEAD already merged into current HEAD: " + ", ".join(merged))
        if args.strict and counts[UNOWNED_ARTIFACT]:
            print(UNOWNED_ADVICE)

    return 1 if (args.strict and counts[UNOWNED_ARTIFACT]) else 0


if __name__ == "__main__":
    sys.exit(main())
