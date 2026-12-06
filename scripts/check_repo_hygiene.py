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

Collapsing is part of that. ``git status -uall`` lists every file inside an
untracked directory, and a worktree is one decision over thousands of files, so
a line names the shortest path that decides it - the worktree, the scratch
directory - and says how many files sit under it. An unclaimed file is never
folded into a neighbour: each one is its own decision, one line each.

One trap this must not fall into. A top-level ``.tmp-wt-*/`` may be a worktree of
a DIFFERENT clone: its ``.git`` is a file naming an admin dir in that other
clone's ``.git``, so ``git worktree list`` here never mentions it, and stamping it
``dead-scratch`` invites an ``rm -rf`` over somebody's uncommitted work. Such an
entry (and a nested clone, whose ``.git`` is a directory) is reported as
``live-worktree`` with the foreign target carried alongside it.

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
import collections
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

#: One report line: a class, the anchor it was decided on, the files underneath
#: that anchor, and the anchor's age and size.
Record = collections.namedtuple(
    "Record",
    ("cls", "anchor", "rels", "age_days", "total_bytes", "truncated", "foreign_target"),
    defaults=(None,),
)


def _components(rel_posix):
    """Split a repo-relative POSIX path into non-empty components."""
    return [part for part in rel_posix.split("/") if part not in ("", ".")]


def _is_under(parts, prefix):
    """True if ``parts`` is ``prefix`` or lies inside it."""
    return bool(prefix) and parts[: len(prefix)] == prefix


def classify_entry(rel_posix, *, worktree_rels, scratch_patterns):
    """Classify one repo-relative POSIX path and name the path that decides it.

    Returns ``(class, anchor)``. The anchor is the shortest path a human can act
    on: the registered worktree, or the scratch directory, or - for a drop-box
    and for an unclaimed file - the path itself, because each of those is its own
    decision and must not be folded into a neighbour.

    Pure: no git, no filesystem. The rules run in order, so a worktree nested
    inside a scratch directory stays a worktree, and a scratch directory inside
    an allowed path stays scratch. Anything matched by no rule is
    ``UNOWNED_ARTIFACT``: the default is "a human must look", never "fine".
    """
    parts = _components(rel_posix)
    if not parts:
        return (UNOWNED_ARTIFACT, rel_posix)
    for worktree in worktree_rels:
        prefix = _components(worktree)
        if _is_under(parts, prefix):
            return (LIVE_WORKTREE, "/".join(prefix))
    for index, part in enumerate(parts):
        if any(fnmatch.fnmatchcase(part, pattern) for pattern in scratch_patterns):
            return (DEAD_SCRATCH, "/".join(parts[: index + 1]))
    for allowed in ALLOWED_PATHS:
        if _is_under(parts, _components(allowed)):
            return (ALLOWED, rel_posix)
    return (UNOWNED_ARTIFACT, rel_posix)


def classify_path(rel_posix, *, worktree_rels, scratch_patterns):
    """The class alone. ``classify_entry`` is the same rule with the anchor."""
    return classify_entry(
        rel_posix, worktree_rels=worktree_rels, scratch_patterns=scratch_patterns
    )[0]


def foreign_worktree_target(entry_path, repo_git_dir):
    """The outside path owning ``entry_path``'s worktree, or None if it is ours.

    A linked worktree keeps its admin data in ``<entry>/.git`` (a FILE whose first
    line is ``gitdir: <path>``); a nested clone keeps it in ``<entry>/.git/`` (a
    DIRECTORY). Both are somebody's checkout, so neither may be called scratch.
    When the admin dir is not inside THIS repo's ``repo_git_dir``, the entry is a
    FOREIGN worktree: ``rm -rf``-able, but prunable only from the clone that owns
    it. Returns the foreign admin dir, the entry itself for a nested clone, or
    None when the entry is not a worktree or belongs to this repo.

    Pure: reads ``<entry>/.git`` only, so it is testable without a real repo.
    """
    entry = Path(entry_path)
    dot_git = entry / ".git"
    if dot_git.is_dir():
        return entry.as_posix()
    if not dot_git.is_file():
        return None
    try:
        first_line = dot_git.read_text(encoding="utf-8", errors="surrogateescape").splitlines()[0]
    except (OSError, IndexError):
        return None
    line = first_line.strip()
    if not line.startswith("gitdir:"):
        return None
    raw = line[len("gitdir:"):].strip()
    if not raw:
        return None
    target = Path(raw)
    if not target.is_absolute():
        target = entry / target
    target = Path(os.path.realpath(target))
    if target.is_relative_to(Path(os.path.realpath(repo_git_dir))):
        return None
    return target.as_posix()


def find_foreign_worktrees(root, untracked, repo_git_dir):
    """Map each untracked top-level FOREIGN worktree directory to its target."""
    found = {}
    for top in sorted({rel.split("/", 1)[0] for rel in untracked}):
        entry = root / top
        if not entry.is_dir():
            continue
        target = foreign_worktree_target(entry, repo_git_dir)
        if target is not None:
            found[top] = target
    return found


def collapse(entries):
    """Group ``(class, anchor, rel)`` entries onto their anchors.

    Returns ``[(class, anchor, [rel, ...])]`` in first-seen order. The anchor is
    carried in, not re-derived: only ``classify_entry`` knows it, because only it
    is handed the registered worktree set.

    Collapsing is not cosmetic. ``-uall`` lists every file inside an untracked
    directory, and a worktree is thousands of files with one decision between
    them; a line each would bury the few lines that matter.
    """
    order = []
    files = {}
    for cls, anchor, rel in entries:
        key = (cls, anchor)
        if key not in files:
            files[key] = []
            order.append(key)
        files[key].append(rel)
    return [(cls, anchor, files[(cls, anchor)]) for cls, anchor in order]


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


def _repo_git_dir(root):
    """This checkout's git admin dir, shared by any worktree of the same clone.

    ``rev-parse --git-common-dir`` is authoritative: a linked worktree's own
    ``.git`` is a file pointing at ``<common>/worktrees/<name>``, so anchoring the
    comparison there would make every sibling worktree look foreign.
    """
    common = _git(root, ("rev-parse", "--git-common-dir"))
    if common and common.strip():
        path = Path(common.strip())
        return Path(os.path.realpath(path if path.is_absolute() else root / path))
    return Path(os.path.realpath(root / ".git"))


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


def render_text(records, path_counts):
    """One line per anchor, grouped by class, then a summary line.

    The summary counts PATHS, not anchors: "how many untracked files are there"
    is the fact that motivated the guard, and collapsing must not hide it.
    """
    out = []
    for name in CLASSES:
        group = sorted((r for r in records if r.cls == name), key=lambda r: r.anchor)
        if not group:
            continue
        out.append(f"{name} ({len(group)})")
        for record in group:
            mark = "+" if record.truncated else ""
            files = f"  [{len(record.rels)} files]" if len(record.rels) > 1 else ""
            owner = f"  [foreign: {record.foreign_target}]" if record.foreign_target else ""
            out.append(
                f"  {name:<16}  {_human_age(record.age_days):>7}  "
                f"{_human_size(record.total_bytes):>7}{mark}  {record.anchor}{files}{owner}"
            )
    tally = ", ".join(f"{name}={path_counts[name]}" for name in CLASSES)
    out.append(
        f"hygiene: {sum(path_counts.values())} untracked path(s) "
        f"in {len(records)} anchor(s): {tally}"
    )
    foreign = [r for r in records if r.foreign_target]
    if foreign:
        out.append(
            f"hygiene: {len(foreign)} foreign worktree(s) belong to another clone - their "
            "admin dir lives in that clone's .git, so `git worktree prune` must run THERE"
        )
    return "\n".join(out)


def build_payload(root, records, path_counts):
    """``counts`` is per-class PATHS, ``anchor_counts`` per-class report lines."""
    classes = {}
    for name in CLASSES:
        classes[name] = []
        for record in sorted((r for r in records if r.cls == name), key=lambda r: r.anchor):
            item = {
                "path": record.anchor,
                "files": len(record.rels),
                "age_days": round(record.age_days, 3),
                "bytes": record.total_bytes,
            }
            if record.foreign_target:
                item["foreign_target"] = record.foreign_target
            classes[name].append(item)
    return {
        "root": root.as_posix(),
        "classes": classes,
        "counts": path_counts,
        "anchor_counts": summarise(r.cls for r in records),
        "git": "ok",
    }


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
    parser.add_argument(
        "--no-collapse",
        action="store_true",
        help="one line per file instead of one line per worktree or scratch anchor",
    )
    args = parser.parse_args(argv)

    root = resolve_root(args.root)
    collected = collect(root)
    if collected is None:
        print(GIT_UNAVAILABLE)
        return 2
    untracked, worktrees = collected

    foreign = find_foreign_worktrees(root, untracked, _repo_git_dir(root))
    analysed = []
    for rel in untracked:
        top = rel.split("/", 1)[0]
        if top in foreign:
            # Another clone's worktree: `git worktree list` here cannot see it,
            # so the scratch-by-name rule must not be allowed to fire.
            analysed.append((LIVE_WORKTREE, top, rel))
            continue
        cls, anchor = classify_entry(
            rel, worktree_rels=worktrees, scratch_patterns=SCRATCH_PATTERNS
        )
        analysed.append((cls, anchor, rel))
    path_counts = summarise(cls for cls, _anchor, _rel in analysed)

    if args.no_collapse:
        grouped = [(cls, rel, [rel]) for cls, _anchor, rel in analysed]
    else:
        grouped = collapse(analysed)

    records = []
    for cls, anchor, rels in grouped:
        age_days, total_bytes, truncated = age_and_size(root / anchor)
        target = foreign.get(anchor.split("/", 1)[0]) if cls == LIVE_WORKTREE else None
        records.append(
            Record(cls, anchor, rels, age_days, total_bytes, truncated, target)
        )

    if args.json:
        print(json.dumps(build_payload(root, records, path_counts), indent=2, sort_keys=False))
    else:
        print(render_text(records, path_counts))
        merged = merged_worktrees(root, worktrees)
        if merged:
            print("hygiene: worktree HEAD already merged into current HEAD: " + ", ".join(merged))
        if args.strict and path_counts[UNOWNED_ARTIFACT]:
            print(UNOWNED_ADVICE)

    return 1 if (args.strict and path_counts[UNOWNED_ARTIFACT]) else 0


if __name__ == "__main__":
    sys.exit(main())
