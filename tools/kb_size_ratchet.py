"""kb_size_ratchet - the byte-size ratchet for knowledge-base markdown, as data.

A threshold cannot police KB size: on the day it is introduced every existing file
is already too big, so the check fails on day one and is switched off on day two.
A ratchet instead freezes the size each file has TODAY as a ceiling and only ever
complains about growth. Shrinking is not punished - it makes the ceiling slack, and
slack is reported so a human can lower it deliberately.

Eight outcomes, and exactly two of them are findings (they fail ``--strict``):

* ``grown`` - a baselined path is bigger than its frozen ceiling.
* ``oversized-new`` - a path with no ceiling is bigger than
  ``KB_MAX_NEW_FILE_BYTES``: a new file may not be born huge without a review.
* ``shrunk`` - advisory: the ceiling is lowered deliberately with ``--ratchet-down``.
* ``absent`` - advisory: a baselined path is not on disk here. That is NOT the same
  as deleted, so re-recording CARRIES the entry over at its ceiling by default and
  only ``--drop-absent`` removes it.
* ``unbaselined`` - advisory: free, but only up to the admission limit.
* ``append-only`` - advisory: a path named in ``APPEND_ONLY_JOURNALS`` is past its
  ceiling; a journal cannot be split or shrunk, so its ceiling is reported, never
  enforced.
* ``declared-overage`` - advisory: a path declared in ``DECLARED_KB_OVERAGE`` is past
  its ceiling but still within the size it declared, and ``DECLARED_KB_OVERAGE_UNTIL``
  has not passed yet.
* ``overage-expired`` - advisory: ONE collapsed row for the declared paths still over
  their ceiling after ``DECLARED_KB_OVERAGE_UNTIL``; an expired declaration excuses
  nothing, so those paths are also reported as ``grown``.

``evaluate()`` honours those three exemption constants itself - no caller has to
filter for them.

Recording is the ratchet's one dangerous operation, so it is asymmetric: adding an
entry is always allowed, raising a ceiling requires the caller to name the path
(``bless``) or to force every raise, and LOWERING one is a deliberate act of its
own (``--ratchet-down``). The CLI's re-record HOLDS every existing ceiling
(``hold_existing=True``), so a routine re-record neither raises nor lowers one; a
bare ``record()`` call still defaults to ``hold_existing=False`` and so lowers the
ceilings it finds slack. Refused raises are returned, not applied, and never
silently dropped.

Nothing here reads the clock, prints, or touches argv: every function takes its
inputs and returns plain data, so the whole policy is testable in a tmp dir. The
only I/O is reading the tree and the baseline file - plus ONE ``git ls-files -z``
listing in ``tracked_paths``, which narrows git's listing to the KB root and is the
single place such a listing can be injected instead - plus the ONE rewrite
``ratchet_down`` performs when it is handed a path to persist to, under the same
temp-file + ``os.replace`` discipline the CLI already uses - and neither read can
raise at the caller: a missing, unreadable or non-UTF-8 file becomes a named
warning. The one deliberate exception is ``tracked_paths``, which FAILS CLOSED with
``TrackedPathsError`` rather than guess, because an empty listing is
indistinguishable from nothing being tracked.
"""

from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

BASELINE_VERSION = 1
MARKDOWN_SUFFIX = ".md"
LEDGER_SUFFIX = ".jsonl"
MEASURED_SUFFIXES = (MARKDOWN_SUFFIX, LEDGER_SUFFIX)

# A new .md above this must be reviewed before it enters the KB, and the limit is
# the same 16,384 B the audit admits an unbaselined file at (``DEFAULT_FREE_BYTES``,
# ``scripts/kb_audit.py``), so a file can never be recorded under a limit the audit
# will then report as a finding.
KB_MAX_NEW_FILE_BYTES = 16384

#: The split tool the archival remedy names. ``--apply`` is what performs the split;
#: without it the tool is a dry run and the file does not change at all.
SPLIT_TOOL = "scripts/kb_split_md.py"

# --- the exemption policy --------------------------------------------------
#
# Files that are over their frozen ceiling TODAY, with the size they are over it at.
# These entries are IOUs, not new ceilings:
#
# * a declared file may not grow past the byte count written here - growth on
#   borrowed time is still growth, and catching it is the whole point of the map;
# * an entry must be DELETED the moment its file is back at or under its baseline
#   ceiling: a paid debt that stays declared is how a ratchet turns into advice;
# * the map expires as a whole on DECLARED_KB_OVERAGE_UNTIL, so "we will get to it"
#   cannot outlive the quarter that said it.
#
# PRIORITIES.md is the only declared debt left. The KB split has not reached it: it
# still carries the content the baseline recorded plus the sections added since, and it
# has not been re-recorded because re-recording is a deliberate act, not a way to go
# green.
DECLARED_KB_OVERAGE: dict[str, int] = {
    "project/PRIORITIES.md": 144_173,
}

# Append-only journals are the raw record the KB is distilled from: they only ever
# grow, so they cannot be split or shrunk and a byte ceiling on one is a lie with a
# date on it. They are exempt from the undeclared-finding - and from the debt map
# above, whose rule ("the debt is paid, so its declaration is now a lie: delete the
# entry") is one an append-only file can never satisfy.
APPEND_ONLY_JOURNALS = frozenset({
    "friction.jsonl",
})

# A debt with no deadline is a baseline with extra steps.
DECLARED_KB_OVERAGE_UNTIL = dt.date(2027, 3, 31)


def split_target_bytes(current_bytes: int, ceiling: int) -> Optional[int]:
    """The ``--target-bytes`` that brings *current_bytes* back inside *ceiling*.

    ``None`` when the file is already within its ceiling: there is nothing to fix, so
    there is no number and no command to name.

    The derivation is the identity, and it is the identity because ``--target-bytes``
    is a ceiling for the WHOLE new live file: "``--target-bytes`` is the ceiling for
    the WHOLE new live file, the pointer line included"
    (``scripts/kb_split_md.py:54``). The cut reserves the pointer line's own span and
    only then fits blocks into what is left (``kb_split_md.py:610-641``), and a final
    unconditional walk enforces ``preamble + pointer + kept <= target_bytes``
    (``kb_split_md.py:632``) - which is exactly the live file (``Plan.live_data``,
    ``kb_split_md.py:457``, measured by ``live_bytes``, ``kb_split_md.py:482``). So the
    budget that leaves the live file at or under a *ceiling*-byte ceiling IS the
    ceiling: the pointer is INSIDE the budget, so nothing is subtracted for it.

    The number is a budget, not a promise that a cut exists: whether a block boundary
    fits inside it is a property of the file's own block structure, decided by the
    split tool (``minimum_split_target``, ``kb_split_md.py:553``), which may still
    refuse a budget that small with ``target_too_small``
    (``kb_split_md.py:1134-1138``). Nothing here reads the file, so nothing here
    guesses; a caller that needs the smallest workable budget asks the tool.

    Pure - no I/O, no state - so the write seam and the audit report print the same
    number for the same bytes.
    """
    if current_bytes <= ceiling:
        return None
    if ceiling <= 0:
        # No --target-bytes can satisfy a non-positive ceiling: the split tool refuses
        # a non-positive budget outright (``kb_split_md.py:586-587``). No number is
        # better than a wrong one.
        return None
    return ceiling


def _split_command(root: Path, rel: str, current_bytes: int, ceiling: int) -> str:
    """The one copy-pasteable archival remedy for a file over its ceiling.

    Built in one place so the write seam's message, the refusal record and the audit
    report cannot drift into three slightly different commands. When
    :func:`split_target_bytes` has no number for the ceiling, the line says so rather
    than pasting a budget nothing can honour.
    """
    target = split_target_bytes(current_bytes, ceiling)
    if target is None:
        return (f"no --target-bytes is derivable from this {ceiling}-byte ceiling - raise it "
                f"deliberately with --ratchet-record --ratchet-bless {rel}")
    return f"{SPLIT_TOOL} --apply --target-bytes {target} {(root / rel).as_posix()}"


def _is_archived(rel: str) -> bool:
    """True when ``rel`` sits in the KB's top-level ``_archive/`` directory."""
    return str(rel).startswith("_archive/")


# --- scanning --------------------------------------------------------------


def is_measured(rel: Any) -> bool:
    """Whether the ratchet MEASURES a file of this name - THE scope predicate.

    Membership in the measured population is a property of the name alone, and it is
    decided HERE so that "which files ``scan`` measures" and "which tracked files the
    committed baseline must therefore carry an entry for"
    (tests/test_kb_baseline_tracked_guard.py) cannot drift into two answers. Whether a
    path IS a file is the disk's question, not this one's, so ``scan`` still asks it
    separately.

    Only ``.md`` and ``.jsonl`` are in scope, and that is the whole rule: ``.json`` is
    out on purpose (a ``.manifest.json`` sidecar is machine-generated and byte-verified
    by scripts/kb_split_md.py), and so is every other suffix - ``.gitkeep`` has none at
    all. Being under ``_archive/`` or ``PRIVATE/`` is NOT an exclusion here: an archive
    is still measured, it only escapes the admission limit (see ``_is_archived``).
    """
    return Path(str(rel)).suffix.lower() in MEASURED_SUFFIXES


def scan(root: Path) -> tuple[dict[str, dict[str, int]], list[dict[str, str]]]:
    """Bytes and lines for every measured file under ``root``, keys POSIX-relative.

    Two suffixes are measured (``MEASURED_SUFFIXES``): ``.md``, and ``.jsonl``, because
    an append-only ledger's bytes are context paid on EVERY read - the friction ledger is
    read whole into an agent's context, so its size is a KB size. ``.json`` is
    deliberately NOT measured: the ``_archive/**/*.manifest.json`` files are
    machine-generated split manifests, already byte-verified against the live file by
    scripts/kb_split_md.py, and archived - judging them would newly flag 129,402 bytes
    of generated JSON against an admission limit written for human-authored files.
    Nothing else is measured either: context cost is text, and a 5 MB screenshot is not a
    KB size problem. Archives and PRIVATE are NOT skipped - an archive that grows is
    still growth, and a hidden file is still paid for at read time. The single
    carve-out is admission: an ``_archive/`` file with NO baseline entry is not judged
    against the unbaselined admission limit, because a dated archive is laid down once
    and never edited, so its bytes measure what was retired rather than new live
    content. An archived file that carries a ceiling is still held to it.

    Returns ``(sizes, warnings)``: a file that cannot be read, or that is not valid
    UTF-8, produces a named warning instead of a traceback, and is still measured by
    bytes (the thing the ratchet compares) with ``lines`` counted on replaced text.
    """
    sizes: dict[str, dict[str, int]] = {}
    warnings: list[dict[str, str]] = []
    root = Path(root)
    if not root.is_dir():
        warnings.append({"kind": "missing-root", "path": root.as_posix(),
                         "message": f"{root.as_posix()}: not a directory - nothing measured"})
        return sizes, warnings
    for path in sorted(root.rglob("*")):
        if not path.is_file() or not is_measured(path):
            continue
        rel = path.relative_to(root).as_posix()
        try:
            raw = path.read_bytes()
        except OSError as exc:
            warnings.append({"kind": "unreadable", "path": rel,
                             "message": f"{rel}: unreadable ({exc.__class__.__name__}) - not measured"})
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("utf-8", errors="replace")
            warnings.append({"kind": "not-utf8", "path": rel,
                             "message": f"{rel}: not valid UTF-8 - measured by bytes only"})
        sizes[rel] = {"bytes": len(raw), "lines": len(text.splitlines())}
    return sizes, warnings


# --- baseline --------------------------------------------------------------


def _entry_bytes(value: Any) -> Optional[int]:
    """Bytes from a baseline entry: a bare int, or the legacy ``{"bytes": N}``."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, Mapping):
        inner = value.get("bytes")
        if isinstance(inner, int) and not isinstance(inner, bool) and inner >= 0:
            return inner
    return None


_KNOWN_KEYS = ("version", "recorded_at", "files", "free_bytes")


def _extras(payload: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """The top-level keys this module never interprets, copied through verbatim.

    A baseline may carry keys the ratchet does not read - the committed one carries a
    ``note`` explaining what the numbers are. Shedding them anywhere in the
    load/record/dump cycle would rewrite the operator's record while every check still
    passed, so they are carried instead. ``free_bytes`` is excluded on purpose: it has
    its own conditional rule, emitted only when the baseline already pinned a limit.
    """
    return {str(key): payload[key] for key in sorted(payload or {}, key=str)
            if str(key) not in _KNOWN_KEYS}


def load_baseline(path: Path) -> tuple[Optional[dict[str, Any]], list[dict[str, str]]]:
    """Read the baseline: ``(payload, warnings)``, ``payload is None`` when absent.

    ``None`` means UNINITIALISED, which is different from "the KB is clean": there is
    no ratchet until someone records one. It is not an error and not a finding, so a
    fresh checkout does not fail the audit - but the report says so out loud.

    Tolerant by design: the pre-ratchet-format baseline stored
    ``{"bytes": N, "lines": N}`` per path and a ``free_bytes`` limit, so both entry
    shapes and a missing ``files`` map are accepted. A malformed file is a warning
    plus uninitialised, never a traceback. Keys this module never reads - a ``note``,
    say - are carried through unread, so a later write can put them back.
    """
    warnings: list[dict[str, str]] = []
    path = Path(path)
    label = path.as_posix()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, warnings
    except OSError as exc:
        warnings.append({"kind": "baseline-unreadable", "path": label,
                         "message": f"{label}: unreadable ({exc.__class__.__name__}) - ratchet uninitialised"})
        return None, warnings
    except UnicodeDecodeError:
        warnings.append({"kind": "baseline-unreadable", "path": label,
                         "message": f"{label}: not valid UTF-8 - ratchet uninitialised"})
        return None, warnings
    duplicates: list[str] = []

    def _note_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        # A JSON object may repeat a key and ``json.loads`` keeps the last one silently,
        # so a baseline that grew a second copy of a path would ratchet against whichever
        # number came last with nothing saying so. Record them, warn about them below.
        caught: dict[str, Any] = {}
        for key, value in pairs:
            if key in caught:
                duplicates.append(str(key))
            caught[key] = value
        return caught

    try:
        payload = json.loads(raw, object_pairs_hook=_note_duplicates)
    except ValueError as exc:
        warnings.append({"kind": "baseline-malformed", "path": label,
                         "message": f"{label}: malformed JSON ({exc}) - ratchet uninitialised"})
        return None, warnings
    if not isinstance(payload, dict):
        warnings.append({"kind": "baseline-malformed", "path": label,
                         "message": f"{label}: top level is not an object - ratchet uninitialised"})
        return None, warnings
    for key in duplicates:
        warnings.append({"kind": "baseline-duplicate-key", "path": label,
                         "message": f"{label}: duplicate key {key!r} - the last value wins and "
                                    f"the earlier one is dropped"})

    files: dict[str, int] = {}
    raw_files = payload.get("files")
    if raw_files is not None and not isinstance(raw_files, Mapping):
        warnings.append({"kind": "baseline-malformed", "path": label,
                         "message": f"{label}: 'files' is not an object - no ceilings read"})
    elif isinstance(raw_files, Mapping):
        for rel in sorted(raw_files, key=str):
            size = _entry_bytes(raw_files[rel])
            if size is None:
                warnings.append({"kind": "baseline-entry-malformed", "path": str(rel),
                                 "message": f"{label}: entry {rel!r} has no usable byte count - ignored"})
                continue
            files[str(rel)] = size

    version = payload.get("version")
    recorded_at = payload.get("recorded_at")
    free = payload.get("free_bytes")
    normalised: dict[str, Any] = {
        "version": version if isinstance(version, int) and not isinstance(version, bool) else BASELINE_VERSION,
        "recorded_at": recorded_at if isinstance(recorded_at, str) else None,
        "files": files,
    }
    if isinstance(free, int) and not isinstance(free, bool):
        # Legacy baselines pinned their own free limit; honoured so re-recording is a
        # deliberate act, not an implicit loosening of the admission size.
        normalised["free_bytes"] = free
    # Unread keys ride along: they are not ours to delete, and ``dump`` re-emits them.
    normalised.update(_extras(payload))
    return normalised, warnings


def dump(payload: Mapping[str, Any]) -> str:
    """The baseline file text: spec shape, sorted keys, two-space indent, trailing \\n.

    Deterministic on purpose - ``record`` is run twice on an unchanged tree in the
    test suite and must produce byte-identical output, because a baseline that churns
    on every run makes every diff untrustworthy.

    ``free_bytes`` is emitted ONLY when the payload carries one: a legacy baseline
    pinned its own admission limit and re-recording must not shed that pin, while a
    payload without one must not acquire a limit this module never decided.

    Any OTHER top-level key the payload carries is copied through as it stands,
    never dropped: the baseline file is the operator's record, and a writer that
    silently discards a key it was handed corrupts that record while looking green.
    The copy is sorted by key, and ``sort_keys=True`` orders the emitted text anyway,
    so a payload with no such keys dumps byte-for-byte as it did before.
    """
    ordered = {
        "version": int(payload.get("version", BASELINE_VERSION)),
        "recorded_at": payload.get("recorded_at"),
        "files": {str(rel): int(payload["files"][rel]) for rel in sorted(payload.get("files") or {})},
    }
    free = payload.get("free_bytes")
    if isinstance(free, int) and not isinstance(free, bool):
        ordered["free_bytes"] = free
    # ``free_bytes`` is a known key, so the rule above stays the only way it is emitted;
    # every OTHER unread key rides through here rather than being quietly dropped.
    ordered.update(_extras(payload))
    return json.dumps(ordered, indent=2, sort_keys=True) + "\n"


class TrackedPathsError(RuntimeError):
    """The tracked set could not be determined, so the caller must not record.

    Fail closed on purpose. An empty or unreadable ``git ls-files`` is
    indistinguishable from "nothing is tracked", and recording on that guess would
    freeze ceilings for a listing that is not the tree in front of us. So every
    uncertain case raises this instead of returning a shorter list.
    """


def _posix_key(text: Any) -> str:
    """One spelling of a key everywhere: POSIX, no ``./``, no leading ``/``."""
    out = str(text).replace("\\", "/")
    while out.startswith("./"):
        out = out[2:]
    return out.lstrip("/")


def _kb_prefix_len(text: str, kb_root: Path) -> int:
    """Length of the KB-root prefix *text* carries, or 0 when it carries none.

    ``git ls-files`` speaks repo-root-relative (``.thoughtmachine/knowledge/
    project/status.md``) while a baseline key is KB-root-relative
    (``project/status.md``), so one side must be translated before the two can be
    compared. Rather than hard-code ``.thoughtmachine/knowledge``, match the LONGEST
    tail of the resolved KB root's own path that this text still carries: that works
    for a KB anywhere in a repo and needs no second git call to learn where the repo
    root is. 0 means the text carries no KB prefix, which is also how a repo file
    OUTSIDE the KB is recognised, so :func:`tracked_paths` can drop it.
    """
    parts = tuple(part for part in Path(kb_root).as_posix().split("/") if part not in ("", "."))
    for start in range(len(parts)):
        tail = "/".join(parts[start:])
        # The remainder must be non-empty: a path that IS the KB root is not a key.
        if len(parts) - start < len(text.split("/")) and text.startswith(tail + "/"):
            return len(tail) + 1
    return 0


def normalise_key(rel: Any, kb_root: Path) -> str:
    """THE one normalisation point: a KB-root-relative key from either spelling.

    Both sides go through this function - the tracked listing (repo-root-relative, as
    git speaks) and every key read out of either baseline file (KB-root-relative, as
    the files store them) - so the two are comparable and no third spelling can creep
    in. IDEMPOTENT by construction: the KB-root prefix is stripped at most once, and
    the output cannot still carry a tail of the KB root's own path.
    """
    text = _posix_key(rel)
    cut = _kb_prefix_len(text, kb_root)
    return text[cut:] if cut else text


#: Fixed argv: no shell, no caller-supplied flags. ``--full-name`` is what makes the
#: output repo-root-relative wherever git was invoked from, which is the shape
#: :func:`normalise_key` expects; without it git answers relative to whatever
#: directory happened to be current.
_GIT_LS_FILES = ("git", "ls-files", "-z", "--full-name")


def _run_git_ls_files(cwd: Path) -> list[str]:
    """``git ls-files -z`` in *cwd*: fixed argv, no shell, and no guessing.

    The spawn itself belongs to ``scripts/git_read.py`` -- the one place repository
    tooling is permitted to run ``git`` -- so this module carries no host-process
    surface of its own. The import is FUNCTION-LOCAL on purpose: ``scripts/
    kb_audit.py`` imports this module, so a module-scope import would close that
    cycle, and importing the ratchet must never run anything.
    """
    try:
        from scripts.git_read import GitArgRefused, GitCwdError, GitUnavailableError
        from scripts.git_read import run as _git_read_run
    except ImportError as exc:
        raise TrackedPathsError(
            f"scripts.git_read is unavailable from {Path(cwd).as_posix()} "
            f"({exc.__class__.__name__}: {exc}) - the tracked set cannot be determined, "
            f"so nothing may be recorded") from exc

    # ``run()`` owns the ``git`` token; the caller owns only the argv.
    try:
        completed = _git_read_run(_GIT_LS_FILES[1:], cwd=str(cwd))
    except GitUnavailableError as exc:
        raise TrackedPathsError(
            f"git is unusable from {Path(cwd).as_posix()} ({exc.__class__.__name__}: {exc}) - "
            f"the tracked set cannot be determined, so nothing may be recorded") from exc
    except GitCwdError as exc:
        raise TrackedPathsError(
            f"the tracked cwd {Path(cwd).as_posix()} does not exist "
            f"({exc.__class__.__name__}: {exc}) - the tracked set cannot be determined, "
            f"so nothing may be recorded") from exc
    except GitArgRefused as exc:
        raise TrackedPathsError(
            f"git refused the fixed ls-files argv in {Path(cwd).as_posix()} "
            f"({exc.__class__.__name__}: {exc}) - the tracked set cannot be determined, "
            f"so nothing may be recorded") from exc
    except (OSError, ValueError) as exc:
        raise TrackedPathsError(
            f"git is unusable from {Path(cwd).as_posix()} ({exc.__class__.__name__}: {exc}) - "
            f"the tracked set cannot be determined, so nothing may be recorded") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or "").strip()
        raise TrackedPathsError(
            f"git ls-files exited {completed.returncode} in {Path(cwd).as_posix()}"
            f"{f' ({detail})' if detail else ''} - the tracked set cannot be determined, "
            f"so nothing may be recorded")
    return [chunk for chunk in completed.stdout.split("\0") if chunk]


def tracked_paths(kb_root: Path,
                  lister: Optional[Callable[[Path], Iterable[str]]] = None) -> list[str]:
    """KB-root-relative keys git TRACKS under ``kb_root`` - or fail closed.

    This is the only place in the module that asks git anything: reading
    (``evaluate``) never needs git, so an audit on a machine without git still works.
    It does not spawn anything itself - ``scripts/git_read.py`` owns the ``git``
    process.

    ``lister`` is the seam. It is handed the KB root and returns tracked paths as git
    speaks them (repo-root-relative); given one, NOTHING is spawned, which is how the
    test suite stays free of subprocesses. ``None`` runs the fixed-argv
    ``git ls-files -z`` above through ``scripts/git_read.py``.

    FAIL CLOSED - ``TrackedPathsError``, never a shorter list - when the lister
    raises, git is missing or exits non-zero, the result is a string or is otherwise
    not iterable, or the listing is EMPTY. Empty is the dangerous one: "nothing is
    tracked" and "I am not where I think I am" look identical from here, and the
    second is what a wrong directory or a non-repo produces, so it must not silently
    return a shorter list. Paths outside the KB root are DROPPED - they are not KB
    keys - and the result is sorted, so it compares directly with a baseline's
    ``files`` map.
    """
    root = Path(kb_root)
    listing: Any
    if lister is None:
        listing = _run_git_ls_files(root)
    else:
        try:
            listing = lister(root)
        except Exception as exc:  # noqa: BLE001 - a failing lister must not look empty
            raise TrackedPathsError(
                f"the tracked listing failed ({exc.__class__.__name__}: {exc}) - the tracked "
                f"set cannot be determined, so nothing may be recorded") from exc
    if isinstance(listing, (str, bytes)) or listing is None:
        raise TrackedPathsError(
            f"the tracked listing is {type(listing).__name__}, not an iterable of paths - "
            f"one blob of text cannot be trusted as a file list, so nothing may be recorded")
    try:
        items = list(listing)
    except TypeError as exc:
        raise TrackedPathsError(
            f"the tracked listing is not iterable ({type(listing).__name__}) - the tracked "
            f"set cannot be determined, so nothing may be recorded") from exc
    keys: set[str] = set()
    for item in items:
        text = _posix_key(item)
        if not _kb_prefix_len(text, root):
            continue  # outside the KB root: not a KB key
        keys.add(normalise_key(text, root))
    if not keys:
        raise TrackedPathsError(
            f"no tracked path lies under {root.as_posix()} - an empty tracked set means "
            f"'wrong tree', not 'nothing is tracked', so nothing may be recorded")
    return sorted(keys)


# --- evaluation ------------------------------------------------------------


def _percent(delta: int, base: int) -> str:
    return f"{round(delta * 100.0 / base, 1)}%" if base > 0 else "new"


def evaluate(root: Path, baseline: Optional[Mapping[str, Any]],
             max_new: Optional[int] = None,
             *, today: Optional[dt.date] = None,
             declare_overage: Optional[Mapping[str, int]] = None) -> dict[str, Any]:
    """Compare the live tree to the baseline's ceilings; return findings as data.

    ``baseline`` may be ``None`` (absent == empty), and READING never needs git.
    ``None`` yields ``status == "uninitialised"``: no findings, no advisories, no
    exit-code movement. Everything else is ``status == "measured"``.

    The exemption policy declared in this module is honoured HERE, not only by the test
    layer: a path in ``APPEND_ONLY_JOURNALS`` over its ceiling is an ``append-only``
    ADVISORY (it cannot be split or shrunk, so its ceiling is reported, not enforced); a
    path in ``DECLARED_KB_OVERAGE`` is a ``declared-overage`` ADVISORY while it is at or
    under the byte count declared for it; past that count the finding stays ``grown``,
    now carrying the ``declared`` number it broke; and once ``DECLARED_KB_OVERAGE_UNTIL``
    has passed the declaration excuses nothing - every declared path is an ordinary
    finding again, plus ONE collapsed ``overage-expired`` row counting those still over
    their ceiling. The exemption is scoped to over-ceiling findings only: an unbaselined
    oversized file is an ``oversized-new`` finding whatever its name.

    ``today`` and ``declare_overage`` are keyword-only and default to the module
    constants, so every existing call site keeps its behaviour and still gets the
    shipped policy; a caller that needs another date or another debt map injects it.
    """
    limit = KB_MAX_NEW_FILE_BYTES if max_new is None else int(max_new)
    day = dt.date.today() if today is None else today
    expired = day > DECLARED_KB_OVERAGE_UNTIL
    sizes, warnings = scan(root)
    if baseline is None:
        return {"status": "uninitialised", "findings": [], "advisories": [],
                "finding_count": 0, "advisory_count": 0, "max_new": limit,
                "baseline_entries": 0, "measured": len(sizes), "warnings": warnings}

    # Keyed through the ONE normalisation point so that a repo-root-relative key and
    # a KB-root-relative one cannot describe two files.
    ceilings: dict[str, int] = {}
    for rel, value in (baseline.get("files") or {}).items():
        size = _entry_bytes(value)
        if size is None:
            continue
        key = normalise_key(rel, root)
        if key in ceilings:
            continue
        ceilings[key] = size

    # The declared debt is normalised through the SAME one point as the ceilings, so a
    # repo-root-relative declaration and a KB-root-relative one cannot describe two files.
    declared: dict[str, int] = {}
    for rel, value in (DECLARED_KB_OVERAGE if declare_overage is None else declare_overage).items():
        key = normalise_key(rel, root)
        if key in declared:
            continue
        declared[key] = int(value)

    findings: list[dict[str, Any]] = []
    advisories: list[dict[str, Any]] = []
    # Declared paths still over their ceiling once the deadline has passed: counted, not
    # listed, because the collapse below is one fact and N rows are that fact repeated.
    over_expired: list[str] = []
    # The baselined-but-absent class becomes ONE advisory ROW carrying a count, not one row
    # per key: the baseline is tracked and the documents it names are not, so a worktree or
    # a clone measures the whole class absent every time and N rows are one fact repeated.
    # Nothing is lost - the measurement survives in ``count`` and the per-path detail in
    # ``entries`` - and the class stays ADVISORY, never a finding.
    absent: list[dict[str, Any]] = []
    for rel in sorted(ceilings):
        ceiling = ceilings[rel]
        if rel not in sizes:
            absent.append({"path": rel, "ceiling": ceiling})
            continue
        current = sizes[rel]["bytes"]
        if current > ceiling:
            delta = current - ceiling
            declared_bytes = declared.get(rel)
            if rel in APPEND_ONLY_JOURNALS:
                # Exempt BY CLASS, not by an absent number: the ceiling stays recorded so
                # the size is still measured, but an append-only journal only ever grows,
                # so over-ceiling here is reported and never enforced.
                advisories.append({
                    "kind": "append-only", "path": rel, "bytes": current, "ceiling": ceiling,
                    "delta": delta,
                    "message": (f"{rel}: {current} bytes, past its frozen ceiling of {ceiling} "
                                f"bytes by {delta} bytes (+{_percent(delta, ceiling)}) - exempt by "
                                f"CLASS: an append-only journal cannot be split or shrunk, so its "
                                f"ceiling is reported, never enforced (APPEND_ONLY_JOURNALS)")})
            elif declared_bytes is not None and not expired and current <= declared_bytes:
                # Borrowed time, and the borrowing is on the record: an IOU, not a new
                # ceiling, and it expires with the map.
                advisories.append({
                    "kind": "declared-overage", "path": rel, "bytes": current,
                    "ceiling": ceiling, "declared": declared_bytes,
                    "expires": DECLARED_KB_OVERAGE_UNTIL.isoformat(),
                    "message": (f"{rel}: {current} bytes, past its frozen ceiling of {ceiling} "
                                f"bytes by {delta} bytes (+{_percent(delta, ceiling)}) - declared "
                                f"overage of {declared_bytes} bytes, expired "
                                f"{DECLARED_KB_OVERAGE_UNTIL.isoformat()}")})
            else:
                # Still ``grown``: either a declared file that grew past its DECLARED
                # number (growth on borrowed time is still growth), or a declaration whose
                # deadline has passed and so excuses nothing.
                finding = {"kind": "grown", "path": rel, "bytes": current,
                           "lines": sizes[rel]["lines"],
                           "ceiling": ceiling, "delta": delta, "percent": _percent(delta, ceiling),
                           "remedy": _split_command(root, rel, current, ceiling)}
                if declared_bytes is not None:
                    finding["declared"] = declared_bytes
                    if expired:
                        over_expired.append(rel)
                    finding["message"] = (
                        f"{rel}: {current} bytes exceeds its frozen ceiling of {ceiling} bytes by "
                        f"{delta} bytes (+{_percent(delta, ceiling)}) - "
                        + (f"the declared overage expired on {DECLARED_KB_OVERAGE_UNTIL.isoformat()}"
                           if expired else
                           f"it has passed its declared {declared_bytes} bytes")
                        + f" - split the file, or raise the ceiling deliberately with "
                          f"--ratchet-record --ratchet-bless {rel}")
                else:
                    finding["message"] = (
                        f"{rel}: {current} bytes exceeds its frozen ceiling of {ceiling} bytes "
                        f"by {delta} bytes (+{_percent(delta, ceiling)}) - split the file, or "
                        f"raise the ceiling deliberately with --ratchet-record "
                        f"--ratchet-bless {rel}")
                findings.append(finding)
        elif current < ceiling:
            delta = ceiling - current
            advisories.append({"kind": "shrunk", "path": rel, "bytes": current, "ceiling": ceiling,
                               "delta": delta, "message": (
                                   f"{rel}: ceiling is slack - {current} bytes now, ceiling {ceiling}; it can "
                                   f"be lowered by {delta} bytes (--ratchet-down {rel})")})

    if over_expired:
        # ONE row for the class, like the absent class: the count is the measured fact and
        # the paths are kept beside it. ``path`` is present and empty because the report
        # reader indexes it for every advisory it prints one per line; a collapsed row has
        # no single path, and an empty one says that instead of naming a stranger.
        advisories.append({
            "kind": "overage-expired", "path": "", "count": len(over_expired),
            "entries": over_expired, "expires": DECLARED_KB_OVERAGE_UNTIL.isoformat(),
            "message": (
                f"{len(over_expired)} declared path(s) are still over their ceiling and "
                f"DECLARED_KB_OVERAGE expired on {DECLARED_KB_OVERAGE_UNTIL.isoformat()} "
                f"(first: {over_expired[0]}) - a declaration that outlives its deadline "
                f"excuses nothing: pay the debt, or re-declare with a fresh date and a note "
                f"saying what was tried")})

    if absent:
        advisories.append({"kind": "absent", "count": len(absent), "entries": absent,
                           "message": (
                               f"{len(absent)} baselined path(s) are not on disk here "
                               f"(first: {absent[0]['path']}) - re-recording CARRIES each entry over "
                               f"at its ceiling by default ('absent from this checkout' is not "
                               f"'deleted'); pass --drop-absent with --ratchet-record to delete them")})

    for rel in sorted(sizes):
        if rel in ceilings:
            continue
        current = sizes[rel]["bytes"]
        if current > limit:
            if _is_archived(rel):
                # A dated archive is cold and never edited, so it is not new live
                # content and the admission limit does not judge it. It gains no
                # ceiling here either - the growth loop above still holds any archive
                # that does carry one.
                continue
            delta = current - limit
            remedy = _split_command(root, rel, current, limit)
            findings.append({"kind": "oversized-new", "path": rel, "bytes": current,
                             "lines": sizes[rel]["lines"], "ceiling": limit, "delta": delta,
                             "percent": _percent(delta, limit), "unbaselined": True, "remedy": remedy,
                             "message": (f"{rel}: {current} bytes, not in the baseline and over the "
                                         f"{limit}-byte admission limit by {delta} bytes "
                                         f"(+{_percent(delta, limit)}) - split it, or record it "
                                         f"deliberately with --ratchet-record --ratchet-bless {rel}")})
        else:
            advisories.append({"kind": "unbaselined", "path": rel, "bytes": current,
                               "ceiling": limit, "message": (
                                   f"{rel}: {current} bytes, not in the baseline and within the "
                                   f"{limit}-byte admission limit - record it when convenient")})

    return {"status": "measured", "findings": findings, "advisories": advisories,
            "finding_count": len(findings), "advisory_count": len(advisories),
            "max_new": limit, "baseline_entries": len(ceilings), "measured": len(sizes),
            "warnings": warnings}


# --- recording -------------------------------------------------------------


def _timestamp(now: Optional[str]) -> str:
    if now:
        return str(now)
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def record(root: Path, baseline: Optional[Mapping[str, Any]],
           bless: Sequence[str] = (), force: bool = False,
           now: Optional[str] = None, max_new: Optional[int] = None,
           drop_absent: bool = False,
           hold_existing: bool = False) -> dict[str, Any]:
    """Re-record the live tree: add new files, refuse raises, and hold shrunk
    ceilings unless ``hold_existing`` is False (the CLI passes True).

    The asymmetry is the point. ``record`` can always make the ratchet TIGHTER
    (adopt a new file at its current size, and lower a ceiling unless
    ``hold_existing`` forbids it) and never looser on its own: a raise applies only
    when the caller names the path in ``bless`` or passes
    ``force``. Everything it does and everything it refuses is returned, so the CLI
    can print it - a raise that happens silently is the failure mode the ratchet
    exists to prevent.

    ``hold_existing=True`` makes the call NARROW: an existing ceiling is never
    changed by it at all - not raised (the default anyway) and not lowered either -
    unless the path is named in ``bless`` or ``force`` is passed. Lowering a slack
    ceiling is still a deliberate act, and it is ``ratchet_down``'s act; a
    re-record that only meant to adopt new files must not quietly move a ceiling a
    reviewer already signed off. Every ceiling it declined to lower is returned in
    ``held`` so the caller can say so.

    Admission is the same rule applied to a file that has no ceiling yet: a NEW file
    larger than the admission limit is refused, not adopted, unless it is blessed or
    forced. Otherwise ``record`` would be an unguarded side door around
    ``evaluate``'s ``oversized-new`` finding - one recording run and an oversized new
    file acquires a ceiling with no review, which is the thing the limit is for.

    Absence is not deletion, so this is FAIL-CLOSED about it. A baselined entry whose
    file cannot be seen under ``root`` is CARRIED into the new baseline at its exact
    existing ceiling by default, because "absent from where I am standing" does not
    mean "deleted": in a linked worktree ``.thoughtmachine/knowledge/`` holds only the
    files that worktree happened to create, so a re-record run there would otherwise
    delete every ceiling for the documents it merely cannot see. The visibility test
    is ``scan`` - the SAME one ``evaluate`` uses for its "baselined at N bytes but not
    on disk" advisory, so the audit and the recorder cannot disagree about what
    "absent" means. ``drop_absent=True`` restores the deleting behaviour, and it is
    opt-in precisely because it destroys ratchet memory for files that were never
    deleted. Nothing is dropped silently in either mode: the outcome names every
    carried path in ``carried`` and every dropped one in ``dropped``.

    Idempotent: on an unchanged tree the returned payload is byte-identical to the
    loaded one, ``recorded_at`` included, because the timestamp only moves when the
    set of ceilings actually changes.

    And this function never runs git - ``tracked_paths`` is the only place that asks.
    """
    sizes, warnings = scan(root)
    previous: dict[str, int] = {}
    for rel, value in ((baseline or {}).get("files") or {}).items():
        size = _entry_bytes(value)
        if size is not None:
            previous[str(rel)] = size
    blessed = {str(item).replace("\\", "/") for item in (bless or ())}
    limit = KB_MAX_NEW_FILE_BYTES if max_new is None else int(max_new)
    if max_new is None:
        pinned = (baseline or {}).get("free_bytes")
        if isinstance(pinned, int) and not isinstance(pinned, bool):
            # A legacy baseline pinned its own admission limit; honoured here too, so
            # that re-recording before the new format lands cannot quietly loosen it
            # from the old 16 KiB to KB_MAX_NEW_FILE_BYTES.
            limit = pinned

    files: dict[str, int] = {}
    added: list[dict[str, Any]] = []
    lowered: list[dict[str, Any]] = []
    held: list[dict[str, Any]] = []
    raised: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []
    absent: list[dict[str, Any]] = []
    carried: list[str] = []
    dropped: list[str] = []

    for rel in sorted(previous):
        ceiling = previous[rel]
        if rel not in sizes:
            # Kept, not dropped: deleting a ceiling is a decision for the human who
            # made the split, and the entry is re-reported as an advisory until then.
            # ``absent`` is filled in BOTH modes - it is the list of entries that were
            # baselined and not seen - so only ``carried``/``dropped`` say what
            # actually happened to them.
            absent.append({"path": rel, "ceiling": ceiling})
            if drop_absent:
                dropped.append(rel)
                continue
            files[rel] = ceiling
            carried.append(rel)
            continue
        current = sizes[rel]["bytes"]
        if current > ceiling:
            item = {"path": rel, "ceiling": ceiling, "bytes": current, "delta": current - ceiling}
            if force or rel in blessed:
                files[rel] = current
                raised.append(item)
            else:
                files[rel] = ceiling
                # A raise that was refused leaves the file over its ceiling, so the
                # refusal carries the same archival remedy the finding does.
                refused.append({**item, "remedy": _split_command(root, rel, current, ceiling)})
        elif current < ceiling:
            if hold_existing and not (force or rel in blessed):
                # NARROW: the ceiling stays where the reviewer signed off on it. A
                # slack ceiling is lowered on purpose (``ratchet_down``), never as a
                # side effect of a re-record that meant to adopt new files.
                files[rel] = ceiling
                held.append({"path": rel, "ceiling": ceiling, "bytes": current,
                             "delta": ceiling - current})
            else:
                files[rel] = current
                lowered.append({"path": rel, "ceiling": ceiling, "bytes": current,
                                "delta": ceiling - current})
        else:
            files[rel] = current

    for rel in sorted(sizes):
        if rel in previous:
            continue
        current = sizes[rel]["bytes"]
        if current > limit and not force and rel not in blessed:
            if _is_archived(rel):
                # Exempt for the reason evaluate() gives: not new live content. It gets
                # NO ceiling, so a recording run cannot adopt it silently - an archive
                # acquires a ceiling only when it is blessed by name.
                continue
            # Refused, so the file gets NO ceiling: the next evaluate() keeps reporting
            # it as oversized-new until a human records it deliberately.
            refused.append({"path": rel, "ceiling": limit, "bytes": current,
                            "delta": current - limit, "reason": "admission",
                            "remedy": _split_command(root, rel, current, limit)})
            continue
        files[rel] = current
        added.append({"path": rel, "bytes": current})

    unchanged = bool(baseline) and files == previous
    recorded_at = None
    if unchanged and baseline is not None:
        # The re-record changed nothing, so the stamp must not move either. Read it into
        # its OWN name: ``carried`` below is the list of carried paths, and borrowing it
        # as scratch made ``len(carried)`` a TypeError on an unchanged tree that had no
        # stamp (and a string's length - a silently wrong count - on one that had).
        kept_stamp = baseline.get("recorded_at")
        recorded_at = kept_stamp if isinstance(kept_stamp, str) else None
    payload = {"version": BASELINE_VERSION, "recorded_at": recorded_at or _timestamp(now), "files": files}
    inherited = (baseline or {}).get("free_bytes")
    if isinstance(inherited, int) and not isinstance(inherited, bool):
        # Carried into the new payload so ``dump`` can keep the pin: dropping it here
        # would silently widen the admission limit this baseline already tightened.
        payload["free_bytes"] = inherited
    # Re-record rebuilds the ceilings, not the file: keys this module never reads (the
    # committed baseline's ``note``) survive, so recording the tree cannot erase them.
    payload.update(_extras(baseline))
    return {"payload": payload, "added": added, "lowered": lowered, "held": held,
            "raised": raised, "refused": refused, "absent": absent,
            # Every existing key above is unchanged; these four are the guard's audit
            # trail, so a re-record can never quietly forget a ceiling OR quietly
            # delete one - the caller is told which, in both modes.
            "carried": carried, "carried_count": len(carried),
            "dropped": dropped, "dropped_count": len(dropped),
            "warnings": warnings}


# --- lowering, one path at a time ------------------------------------------


def ratchet_down(root: Path, baseline: Optional[Mapping[str, Any]], paths: Sequence[str],
                 baseline_path: Optional[Path] = None) -> dict[str, Any]:
    """Lower the ceilings of the NAMED paths to their measured bytes, nothing else.

    ``record`` is still the wrong tool after a split: even with
    ``hold_existing=True`` - where every existing ceiling is held, neither raised
    nor lowered - it rebuilds the baseline from the live tree in one pass, so an
    operation that touched ONE file moves the run's timestamp for the whole
    baseline, re-lists absent entries, and adopts new files, and the diff of the
    baseline stops being readable as evidence of what the split actually changed.
    This
    function rewrites exactly the entries it was handed and copies every other key
    and value through untouched, so a baseline diff is the list of files that
    shrank - where "the baseline" is the payload this function holds. The FILE is
    ``dump``'s spec shape, so a legacy baseline whose entries are
    ``{"bytes": N, "lines": N}`` is written back with integer ceilings, and one with
    no ``recorded_at`` gains ``"recorded_at": null``: those two normalisations, not
    this function, are the rest of what such a diff shows.

    The direction is not negotiable: a ceiling may only come DOWN, and only to a
    size measured on disk in this run. Each path is judged on its own and refused
    with a machine-readable ``reason``; a refusal is never partially applied:

    * ``unbaselined`` - no ceiling to lower; adopt the file with ``record`` first.
    * ``absent`` - a baselined path that is not a readable ``.md`` on disk today:
      it may be gone (a successful split) or unreadable, and either way there is
      no measurement to freeze.
    * ``not-lower`` - the file is exactly at its ceiling, so "lowering" it would
      be a no-op that still churns the baseline.
    * ``grown`` - the file is bigger than its ceiling. Writing the larger number
      would be a RAISE wearing a ratchet's clothes; a raise is a reviewed act
      (``record`` with ``bless``/``force``), never a side effect.

    Persistence is opt-in: pass ``baseline_path`` and the payload is written
    atomically - temp file in the SAME directory, then ``os.replace`` - but only
    when at least one ceiling really came down, so a run in which every path was
    refused leaves the file bit-identical. Without a path the caller gets the
    payload and writes it through its own writer, exactly as ``record`` is used.
    """
    sizes, warnings = scan(root)
    previous: dict[str, int] = {}
    for rel, value in ((baseline or {}).get("files") or {}).items():
        size = _entry_bytes(value)
        if size is not None:
            previous[str(rel)] = size

    # Copied, not rebuilt: every key and every other entry's raw value survives
    # verbatim, so this write can only ever be the diff of the paths it lowered.
    payload: dict[str, Any] = dict(baseline or {})
    files: dict[str, Any] = dict(payload.get("files") or {})
    lowered: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []

    for item in paths or ():
        rel = str(item).replace("\\", "/")
        if rel not in previous:
            entry: dict[str, Any] = {"path": rel, "reason": "unbaselined"}
            if rel in sizes:
                entry["bytes"] = sizes[rel]["bytes"]
            refused.append(entry)
            continue
        ceiling = previous[rel]
        if rel not in sizes:
            refused.append({"path": rel, "reason": "absent", "ceiling": ceiling})
            continue
        current = sizes[rel]["bytes"]
        if current == ceiling:
            refused.append({"path": rel, "reason": "not-lower", "ceiling": ceiling, "bytes": current})
            continue
        if current > ceiling:
            refused.append({"path": rel, "reason": "grown", "ceiling": ceiling, "bytes": current,
                            "delta": current - ceiling})
            continue
        files[rel] = current
        lowered.append({"path": rel, "ceiling": ceiling, "bytes": current, "delta": ceiling - current})

    if lowered:
        payload["files"] = files
        if baseline_path is not None:
            target = Path(baseline_path)
            tmp = target.with_name(target.name + ".tmp")
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(dump(payload), encoding="utf-8")
            os.replace(tmp, target)

    return {"payload": payload, "lowered": lowered, "refused": refused, "warnings": warnings}
