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

WORKTREE-NESS IS READ OFF THE FILESYSTEM, NOT OFF GIT'S BOOKKEEPING
-------------------------------------------------------------------
A direct child of the root that holds a ``.git`` entry IS a worktree, full stop,
whether or not ``git worktree list`` mentions it. Bookkeeping is a hint; the
directory on disk is the fact. Each worktree is then classified by resolving the
target its ``.git`` names: a target that is gone is ``orphaned-worktree`` (salvage
then archive - never delete it, and never let the scratch patterns claim it), a
target inside this repo's common dir is ``live-worktree``, a target elsewhere is
``live-worktree`` with a ``[foreign: ...]`` annotation, and an entry that cannot
be read at all is ``unknown-worktree`` with the reason attached.

The listing also has to be reconciled with the tree. git names a worktree by
absolute path, and a path minted in another namespace (a container's
``/workspace/...`` against a host checkout) is not textually under the root.
Dropping such a line would leave the worktree out of the worktree set, where the
scratch patterns would take it - the exact misdiagnosis this script exists to
prevent. So every such listing is recovered from its path TAIL and reported as a
namespace mismatch in its own line: a disagreement that is printed cannot be
swallowed.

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
import sys
import time
from pathlib import Path

#: This checkout's root. It also goes on ``sys.path`` so ``scripts.git_read``
#: imports whether this file is run as ``python scripts/check_repo_hygiene.py``
#: (where ``sys.path[0]`` is ``scripts/``, not the root) or loaded by path.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts import git_read  # noqa: E402 - the sys.path shim above runs first

#: Classes, in report order. The order is also the precedence of the rules.
ALLOWED = "allowed"
LIVE_WORKTREE = "live-worktree"
ORPHANED_WORKTREE = "orphaned-worktree"
UNKNOWN_WORKTREE = "unknown-worktree"
DEAD_SCRATCH = "dead-scratch"
UNOWNED_ARTIFACT = "unowned-artifact"

CLASSES = (
    LIVE_WORKTREE,
    ORPHANED_WORKTREE,
    UNKNOWN_WORKTREE,
    DEAD_SCRATCH,
    ALLOWED,
    UNOWNED_ARTIFACT,
)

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
    (
        "cls",
        "anchor",
        "rels",
        "age_days",
        "total_bytes",
        "truncated",
        "foreign_target",
        "note",
    ),
    defaults=(None, None),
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


def _canon(path):
    """The one spelling of ``path`` that comparisons and reports use.

    macOS gives a single directory two names: ``/home`` is a symlink to
    ``/System/Volumes/Data/home``, and pytest's temp root sits under a similar
    alias. The same file therefore has two spellings, and a bare string compare
    calls them different paths. Everything below that compares a ``gitdir:``
    target against this repo's admin dir - and every path the report prints -
    goes through here first, so both sides are spelled the same way.
    """
    return Path(os.path.realpath(path))


def _dot_git_target(entry_path):
    """What ``<entry>/.git`` is, and what it names: ``(kind, target)``.

    ``kind`` is ``"dir"`` (a nested clone - the target is the entry itself),
    ``"file"`` (a linked worktree - the target is the resolved ``gitdir:``),
    ``"missing"`` (no worktree here) or ``"broken"`` (an unreadable ``.git``).
    """
    entry = Path(entry_path)
    dot_git = entry / ".git"
    if dot_git.is_dir():
        return ("dir", entry)
    if not dot_git.exists():  # absent, or a symlink that dangles
        return ("missing", None)
    if not dot_git.is_file():
        return ("broken", None)
    try:
        first_line = dot_git.read_text(encoding="utf-8", errors="surrogateescape").splitlines()[0]
    except (OSError, IndexError):
        return ("broken", None)
    line = first_line.strip()
    if not line.startswith("gitdir:"):
        return ("broken", None)
    raw = line[len("gitdir:"):].strip()
    if not raw:
        return ("broken", None)
    target = Path(raw)
    if not target.is_absolute():
        target = entry / target
    return ("file", _canon(target))


#: One worktree verdict: its class, the foreign target (if any) and the reason.
WorktreeFact = collections.namedtuple("WorktreeFact", ("cls", "foreign_target", "reason"))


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
    kind, target = _dot_git_target(entry_path)
    if kind == "dir":
        return Path(entry_path).as_posix()
    if kind != "file":
        return None
    if target.is_relative_to(_canon(repo_git_dir)):
        return None
    return target.as_posix()


def worktree_fact(entry_path, repo_git_dir):
    """Classify a worktree directory by resolving the target its ``.git`` names.

    ``None`` means "not a worktree at all" (there is no ``.git`` entry).
    Otherwise the verdict is one of:

    * the ``.git`` target is GONE -> ``ORPHANED_WORKTREE``: salvage what is there
      and archive it, never delete it, never let the scratch patterns claim it;
    * the target is inside this repo's common dir -> ``LIVE_WORKTREE``;
    * the target is elsewhere -> ``LIVE_WORKTREE`` with the foreign target
      carried alongside it;
    * the ``.git`` entry itself is unreadable -> ``UNKNOWN_WORKTREE`` with the
      reason, because an unclassifiable worktree is reported, never skipped.
    """
    entry = Path(entry_path)
    kind, target = _dot_git_target(entry)
    if kind == "missing":
        return None
    if kind == "broken":
        return WorktreeFact(
            UNKNOWN_WORKTREE, None, "unreadable .git entry - it names nothing usable"
        )
    if kind == "dir":
        return WorktreeFact(
            LIVE_WORKTREE, entry.as_posix(), "nested clone - its admin dir is its own .git"
        )
    if not target.exists():
        return WorktreeFact(
            ORPHANED_WORKTREE,
            None,
            f".git names a target that no longer exists: {target.as_posix()}",
        )
    if target.is_relative_to(_canon(repo_git_dir)):
        return WorktreeFact(LIVE_WORKTREE, None, None)
    return WorktreeFact(LIVE_WORKTREE, target.as_posix(), "admin dir lives in another clone")


def find_worktrees(root, untracked, repo_git_dir):
    """Map each untracked top-level directory that IS a worktree to its fact.

    The FILESYSTEM decides, not git's bookkeeping: a direct child of ``root``
    holding a ``.git`` entry (file or directory) is a worktree even when the
    listing never mentions it. A bookkeeping miss must never demote a checkout
    into the scratch patterns - that is how somebody's work gets reaped.
    """
    found = {}
    for top in sorted({rel.split("/", 1)[0] for rel in untracked}):
        entry = root / top
        if not entry.is_dir():
            continue
        fact = worktree_fact(entry, repo_git_dir)
        if fact is not None:
            found[top] = fact
    return found


def find_foreign_worktrees(root, untracked, repo_git_dir):
    """Map each untracked top-level FOREIGN worktree directory to its target.

    Defined on ``foreign_worktree_target``, not on ``worktree_fact``: a target
    that is GONE is still the path that says whose clone the directory came from,
    and the worktree verdict would drop it (an orphaned worktree carries no
    foreign target, because no admin dir is left to prune from).
    """
    found = {}
    for top in sorted({rel.split("/", 1)[0] for rel in untracked}):
        target = foreign_worktree_target(root / top, repo_git_dir)
        if target:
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
    """Run git read-only with an argv list (never a shell). stdout text or None.

    Delegated to ``scripts.git_read``: that module owns the audited spawn (no
    shell, a read-only subcommand allowlist, denied flags refused before the
    process starts) and returns exactly the ``str | None`` this helper has always
    promised. It RAISES when the git binary is missing, which this swallows into
    ``None`` so a missing git keeps degrading to "classification skipped"
    instead of crashing the report.
    """
    try:
        return git_read.text(args, cwd=str(root))
    except git_read.GitUnavailableError:
        return None  # git is not installed at all


def resolve_root(explicit):
    """The checkout to report on: ``--root``, else git's toplevel, else this repo."""
    if explicit:
        return Path(explicit).resolve()
    toplevel = _git(Path.cwd(), ("rev-parse", "--show-toplevel"))
    if toplevel:
        return Path(toplevel.strip()).resolve()
    return _REPO_ROOT


def _repo_git_dir(root):
    """This checkout's git admin dir, shared by any worktree of the same clone.

    ``rev-parse --git-common-dir`` is authoritative: a linked worktree's own
    ``.git`` is a file pointing at ``<common>/worktrees/<name>``, so anchoring the
    comparison there would make every sibling worktree look foreign.
    """
    common = _git(root, ("rev-parse", "--git-common-dir"))
    if common and common.strip():
        path = Path(common.strip())
        return _canon(path if path.is_absolute() else root / path)
    return _canon(root / ".git")


#: A ``git worktree list`` line that does not resolve under the root: the path
#: git printed, the root it was compared against, the path this checkout
#: recovered from that listing (None when no tail matches anything here), and why.
NamespaceMismatch = collections.namedtuple(
    "NamespaceMismatch", ("listed", "root", "path", "reason")
)

#: Everything ``collect`` knows: untracked paths, registered worktrees, mismatches.
Collected = collections.namedtuple("Collected", ("untracked", "worktrees", "mismatches"))


def recover_rel_path(root, listed):
    """The repo-relative path ``listed`` names HERE, or None when nothing matches.

    git prints an ABSOLUTE path minted in whatever namespace it ran in, so a
    listing made in a container (``/workspace/.worktrees/foo``) does not resolve
    against a host checkout even when it names a worktree of the very same tree.
    The path TAIL is therefore matched against the root: the longest tail that
    holds a ``.git`` entry wins (that is what makes a directory a worktree), else
    the longest tail that exists at all, else nothing.
    """
    parts = [part for part in Path(listed).as_posix().split("/") if part not in ("", ".")]
    root = Path(root)
    for start in range(1, len(parts)):
        tail = parts[start:]
        if (root.joinpath(*tail) / ".git").exists():
            return "/".join(tail)
    for start in range(1, len(parts)):
        tail = parts[start:]
        if root.joinpath(*tail).exists():
            return "/".join(tail)
    return None


def collect(root):
    """What git says about ``root``, reconciled with the tree, or None if it cannot.

    ``None`` is not "clean": the caller must say so out loud and exit 2.

    A ``worktree list`` line whose path does not resolve under ``root`` used to be
    dropped with a bare ``continue``. That is the data loss this no longer
    commits: the line goes into ``mismatches`` with the path recovered from its
    tail, and a recovered path joins the worktree set so the classifier still sees
    a worktree there. When no tail matches anything in this checkout the mismatch
    is STILL reported - the caller turns it into an ``unknown-worktree`` record,
    never into scratch.
    """
    status = _git(root, ("status", "--porcelain", "-z", "-uall"))
    if status is None:
        return None
    untracked = []
    for entry in status.split("\0"):
        if entry.startswith("?? "):
            untracked.append(entry[3:])

    worktrees = set()
    mismatches = []
    listing = _git(root, ("worktree", "list", "--porcelain")) or ""
    for line in listing.splitlines():
        if not line.startswith("worktree "):
            continue
        listed = line[len("worktree "):]
        try:
            relative = Path(listed).resolve().relative_to(root)
        except ValueError:
            recovered = recover_rel_path(root, listed)
            mismatches.append(
                NamespaceMismatch(
                    listed,
                    root.as_posix(),
                    recovered,
                    "git listed it but it does not resolve under this root",
                )
            )
            if recovered is not None:
                worktrees.add(recovered)
            continue
        posix = relative.as_posix()
        if posix != ".":
            worktrees.add(posix)
    return Collected(sorted(untracked), worktrees, tuple(mismatches))


def merged_worktrees(root, worktrees):
    """Registered worktrees whose HEAD is already an ancestor of this HEAD.

    Diagnostic only: a merged worktree is still someone's tree, so it is still
    ``LIVE_WORKTREE``. It is simply the one that can be pruned without losing work.
    """
    merged = []
    for worktree in sorted(worktrees):
        # ``-C`` is a DENIED_FLAG in scripts.git_read (it redirects git away from
        # the cwd the caller declared), so the cwd IS the worktree here.
        head = _git(root / worktree, ("rev-parse", "HEAD"))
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


def render_text(records, path_counts, mismatches=()):
    """One line per anchor, grouped by class, then a summary line.

    The summary counts PATHS, not anchors: "how many untracked files are there"
    is the fact that motivated the guard, and collapsing must not hide it.

    ``mismatches`` are ``git worktree list`` lines that did not resolve under the
    root, plus whatever this checkout recovered from each: a disagreement that is
    printed cannot be swallowed, so every one of them gets its own line.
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
            note = f"  [reason: {record.note}]" if record.note else ""
            out.append(
                f"  {name:<16}  {_human_age(record.age_days):>7}  "
                f"{_human_size(record.total_bytes):>7}{mark}  {record.anchor}{files}{owner}{note}"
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
    orphaned = [r for r in records if r.cls == ORPHANED_WORKTREE]
    if orphaned:
        out.append(
            f"hygiene: {len(orphaned)} orphaned worktree(s) name admin data that is gone - "
            "salvage what is inside them and archive the directory, and do NOT delete "
            "them as scratch"
        )
    unknown = [r for r in records if r.cls == UNKNOWN_WORKTREE]
    if unknown:
        out.append(
            f"hygiene: {len(unknown)} worktree(s) could not be classified - read the "
            "reason on the line and decide by hand, they are NOT scratch"
        )
    for mismatch in mismatches:
        out.append(
            "hygiene: namespace mismatch: git listed "
            f"{mismatch.listed!r} which does not resolve under {mismatch.root!r} - "
            + (
                f"treated as worktree {mismatch.path!r}"
                if mismatch.path
                else "no path in this checkout matches it: reported as an unknown "
                "worktree, never as scratch"
            )
        )
    return "\n".join(out)


def build_payload(root, records, path_counts, mismatches=()):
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
            if record.note:
                item["reason"] = record.note
            classes[name].append(item)
    return {
        "root": root.as_posix(),
        "classes": classes,
        "counts": path_counts,
        "anchor_counts": summarise(r.cls for r in records),
        "namespace_mismatches": [
            {"listed": m.listed, "root": m.root, "path": m.path, "reason": m.reason}
            for m in mismatches
        ],
        "git": "ok",
    }


def classify_untracked(root, untracked, registered, repo_git_dir):
    """Classify every untracked path, letting the FILESYSTEM settle worktree-ness.

    ``registered`` is what ``git worktree list`` named, already reconciled to
    repo-relative paths. The worktree verdicts come from the tree itself (see
    ``find_worktrees``), so a worktree git never mentions is still a worktree, and
    one that cannot be read is still reported rather than falling through to the
    scratch patterns - the misdiagnosis that silently reaped somebody's work.

    Returns ``(entries, facts)``: the ``(class, anchor, rel)`` triples ``main``
    feeds to ``collapse``, and the verdicts keyed by (top-level) worktree path so
    the report can carry the foreign target and the reason.
    """
    facts = find_worktrees(root, untracked, repo_git_dir)
    for worktree in sorted(registered):
        if worktree in facts:
            continue
        facts[worktree] = worktree_fact(root / worktree, repo_git_dir) or WorktreeFact(
            UNKNOWN_WORKTREE,
            None,
            "listed by git but no .git entry exists at that path - unclassifiable",
        )
    worktree_rels = set(registered) | set(facts)
    entries = []
    for rel in untracked:
        cls, anchor = classify_entry(
            rel, worktree_rels=worktree_rels, scratch_patterns=SCRATCH_PATTERNS
        )
        fact = facts.get(anchor) or facts.get(anchor.split("/", 1)[0])
        if fact is not None:
            cls = fact.cls
        entries.append((cls, anchor, rel))
    return (entries, facts)


def build_records(root, grouped, facts):
    """One ``Record`` per anchor, carrying the worktree verdict when there is one.

    The verdict supplies what the anchor alone cannot say: the foreign admin dir
    (so the report says where to prune) and the reason a worktree is orphaned or
    unclassifiable (so the human knows why it is not scratch).
    """
    records = []
    for cls, anchor, rels in grouped:
        age_days, total_bytes, truncated = age_and_size(root / anchor)
        fact = facts.get(anchor) or facts.get(anchor.split("/", 1)[0])
        records.append(
            Record(
                cls,
                anchor,
                rels,
                age_days,
                total_bytes,
                truncated,
                fact.foreign_target if fact else None,
                fact.reason if fact else None,
            )
        )
    return records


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
    untracked, worktrees, mismatches = collected

    analysed, facts = classify_untracked(root, untracked, worktrees, _repo_git_dir(root))
    path_counts = summarise(cls for cls, _anchor, _rel in analysed)

    if args.no_collapse:
        grouped = [(cls, rel, [rel]) for cls, _anchor, rel in analysed]
    else:
        grouped = collapse(analysed)

    records = build_records(root, grouped, facts)

    if args.json:
        print(
            json.dumps(
                build_payload(root, records, path_counts, mismatches),
                indent=2,
                sort_keys=False,
            )
        )
    else:
        print(render_text(records, path_counts, mismatches))
        merged = merged_worktrees(root, worktrees)
        if merged:
            print("hygiene: worktree HEAD already merged into current HEAD: " + ", ".join(merged))
        if args.strict and path_counts[UNOWNED_ARTIFACT]:
            print(UNOWNED_ADVICE)

    return 1 if (args.strict and path_counts[UNOWNED_ARTIFACT]) else 0


if __name__ == "__main__":
    sys.exit(main())
