#!/usr/bin/env python3
"""kb_reverify - re-verify the MECHANICAL facts of a knowledge document.

A knowledge document goes stale because a path it names in ``verified_against``
changed on or after ``last_verified`` (``tools/kb_schema.py`` says so, and
``scripts/verify_kb_alive.py`` fails the build on it).  Re-verifying it is TWO
different pieces of work, and only one of them can be done by a machine:

* the **mechanical facts** - which paths the document watches, what the git
  BLOB sha of each of those paths is at ``HEAD``, and the day the record was
  taken.  A machine can measure those, and this script does;
* the **prose** - whether the sentences the document makes about that code are
  still true.  No tool can do that, and this one does NOT pretend to.

So this script is deliberately NOT a gate and NOT a rubber stamp: it rewrites
only the three front-matter keys a machine can measure, prints the document's
own claim lines with their FILE line numbers so the author sees exactly what to
re-measure by hand, and APPENDS ONE dated record line saying so.

WHAT IS MEASURED
----------------
* **The current sha is ``git rev-parse HEAD:<path>``** - the git blob sha of the
  path at ``HEAD``, through ``kb_schema.blob_sha`` and the SAME git runner the
  gate uses (``scripts.git_read``, the one sanctioned place repository tooling
  runs git read-only; this module imports no ``subprocess`` of its own).  It is
  therefore the exact value ``kb_schema.staleness`` will later compare the
  recorded sha against, and for a committed, unmodified file it is also what
  ``git hash-object`` would print (``.gitattributes`` normalises ``*.md``,
  ``*.py`` and ``*.sh`` to ``eol=lf``).
  ``git hash-object`` is deliberately NOT used, for a reason that decides the
  whole design: the recorded value has to be the value the GATE can re-measure.
  A hash-object sha for a path that is untracked or gitignored is a sha the gate
  can never resolve, and stamping it would make the document PERMANENTLY stale
  ("watched path missing at HEAD").
* **A watched path with no blob at ``HEAD``** (untracked or gitignored, e.g. a
  ``.thoughtmachine/working_docs/`` note) is reported and left DATE-covered: no
  ``verified_blobs`` entry is written for it.  That is exactly what
  ``tools/knowledge_base.py`` verify mode does, and it is the safe half of the
  same fact - an untracked path never appears in ``git log``, so the date bound
  can never falsely fire on it.
* **A watched path that is MISSING from the worktree** is a loud refusal: the
  document pins something that is not there, the script says so, writes NOTHING
  and exits 2 (could not measure).
* ``verified_blobs`` is rebuilt from ``verified_against`` alone, in that order: a
  recorded blob for a path the document no longer watches is PRUNED (it is
  recorded debt about a path nobody claims to verify any more), and a path that
  only recently started resolving gains an entry.  The list is rebuilt in both
  the INLINE (``verified_blobs: [a=sha, b=sha]``) and the BLOCK
  (``verified_blobs:\\n  - "a=sha"``) shape the document already uses -
  ``kb_schema.render_front_matter`` is NOT used to write anything, because it
  renders every list inline and would silently restyle a block-list document.
* The front matter is edited LINE BY LINE: keys this script does not own are
  preserved byte for byte, including their quoting and their comments.

WHAT IS NOT MEASURED - AND CANNOT BE
------------------------------------
The body.  Not one sentence of it.  The tool prints the claim lines (the lines
carrying an evidence tag from ``kb_schema.EVIDENCE_CLASSES``) and appends one
line that says, in words, that no prose claim was re-measured.  The appended
line carries ``[MEASURED]`` because the mechanical facts in it ARE measured;
read it as the boundary marker it is, not as a claim about the prose.

THE RECORD LINE
---------------
One line, pure ASCII, appended at the end of the document, e.g.::

    [MEASURED] 2026-12-29 kb_reverify: verified_blobs stamped at HEAD for 3
    watched path(s); changed: tools/kb_schema.py 1a2b3c4d5e6f->9f8e7d6c5b4a;
    last_verified 2026-12-27->2026-12-29. No prose claim in this document was
    re-measured by this tool.

(written as ONE line - wrapped here only for this docstring).  It grows the
file by roughly 200 bytes, and the KB has a SIZE RATCHET
(``scripts/kb_size_baseline.json``), so the report prints the document's byte
size before and after and says loudly when the result is past its frozen
ceiling.  ``--no-record`` writes the front matter only.

IDEMPOTENCE
-----------
A document that already measures ``fresh`` is left ALONE: no write, exit 0.  A
document this script has just fixed measures ``fresh`` on the next run, so the
second run rewrites nothing - the record line of the first run is not
duplicated.

EXIT CODES
----------
    0  the document measures ``fresh`` after this run (or already did): nothing
       owes work here.
    1  the document still owes work THIS TOOL CANNOT DO, or still measures
       stale/expired/unknown afterwards: ``expires_when`` has passed (renewing
       an expiry is editorial), or the document declares no ``verified_against``
       to stamp.  Nothing was written.
    2  COULD NOT MEASURE: the document is missing, its front matter cannot be
       read, a pinned path is missing from the worktree, or git could not
       answer.  Nothing was written.  (``argparse`` also exits 2 on a usage
       error, as it does everywhere in this repo.)
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

# Run as ``python3 scripts/kb_reverify.py`` from a checkout: the repo root must
# be importable without installing anything, and it is derived from
# ``__file__`` so the cwd cannot change which schema we read.  Same shape as
# ``scripts/verify_kb_alive.py`` and ``scripts/kb_audit.py``.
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

try:  # the one size ratchet, read-only, for the byte-size line only.
    from tools import kb_size_ratchet  # noqa: E402
except Exception as exc:  # pragma: no cover - blunt by design
    kb_size_ratchet = None  # type: ignore[assignment]
    _RATCHET_IMPORT_ERROR = str(exc)
else:
    _RATCHET_IMPORT_ERROR = ""

#: KB location, relative to a checkout's root (same spelling as
#: ``scripts/verify_kb_alive.py`` and ``scripts/kb_audit.py``).
DEFAULT_KB_ROOT = ".thoughtmachine/knowledge"

#: The frozen per-file size ceilings, relative to the checkout root.
SIZE_BASELINE = "scripts/kb_size_baseline.json"

EXIT_FRESH = 0
EXIT_OWES = 1
EXIT_REFUSED = 2

#: The evidence class of the appended record line.  The line reports facts this
#: script MEASURED (git blob shas, dates); it says so in words when the prose
#: was not looked at.
RECORD_TAG = "[MEASURED]"

#: UTC timestamp shape the KB documents already use for ``last_verified_at``.
VERIFIED_AT_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

#: How many changed paths the record line names before it says "+N more".  The
#: line is appended to a file with a size ceiling, so it is kept bounded.
RECORD_CHANGED_LIMIT = 3


# --------------------------------------------------------------------------
# The named seams.  A test drives these instead of needing a git binary.
# --------------------------------------------------------------------------
def _repo_root() -> Path:
    """The checkout this run is anchored to (rewritten in a test)."""
    return REPO_ROOT


def _today() -> dt.date:
    """Today, as the ``datetime.date`` ``kb_schema.staleness`` compares against."""
    return dt.date.today()


def _now_utc() -> dt.datetime:
    """The instant written into ``last_verified_at`` (rewritten in a test)."""
    return dt.datetime.now(dt.timezone.utc)


def _git_runner(args: list[str], cwd: str) -> tuple[int, str]:
    """``kb_schema``'s git runner, with this script's hardening and timeout.

    ``args[0]`` is the git executable and is dropped: the module owns that
    token, the caller owns only the argv.  The spawn belongs to
    ``scripts.git_read`` - the one place repository tooling is permitted to run
    ``git``, read-only - so this module imports no ``subprocess`` of its own.
    """
    try:
        proc = git_read.run(args[1:], cwd=cwd, timeout=120, safe_directory=True)
    except git_read.GitArgRefused:
        # A refused argv is OUR bug, never a degraded measurement: GitArgRefused
        # is a PermissionError, hence an OSError, so the clause below would turn
        # the loud refusal of scripts.git_read into the quiet word "unmeasurable".
        raise
    except (OSError, RuntimeError):
        return 1, ""
    return proc.returncode, proc.stdout


def _staleness_runner():
    """The runner handed to ``kb_schema`` (rewritten in a test)."""
    return _git_runner


def _blob_sha(repo_root: Path, path: str) -> str | None:
    """The git blob sha of ``path`` at ``HEAD``, or ``None`` if unresolvable."""
    return kb_schema.blob_sha(repo_root, path, runner=_staleness_runner())


def _porcelain(repo_root: Path, path: str) -> str | None:
    """``git status --porcelain -- <path>``: ``None`` if git could not answer.

    Report-only: it exists to tell the author that an UNCOMMITTED edit to a
    pinned path is not covered by the stamp this run just wrote (the sha the
    gate compares is the one at ``HEAD``).
    """
    try:
        proc = git_read.run(("status", "--porcelain", "--", path), cwd=str(repo_root),
                            timeout=120, safe_directory=True)
    except git_read.GitArgRefused:
        raise
    except (OSError, RuntimeError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


# --------------------------------------------------------------------------
# Front-matter line surgery.  Byte-minimal by construction: every key this
# script does not own is left exactly as it was, in the shape it was written.
# --------------------------------------------------------------------------
@dataclass
class ListShape:
    """How one list key is written in THIS document."""

    inline: bool = True
    indent: str = ""
    quote: str = ""


@dataclass
class Row:
    """One ``verified_against`` path and what the measurement found for it."""

    path: str
    recorded: str | None
    current: str | None
    verdict: str
    dirty: bool = False


@dataclass
class Plan:
    """Everything one document's run produced, ready to print or apply."""

    doc: str
    lines: list[str] = field(default_factory=list)
    exit_code: int = EXIT_FRESH
    new_text: str | None = None


def _fm_end(lines: Sequence[str]) -> int | None:
    """Index of the closing ``---`` of the front matter, or ``None``."""
    if not lines or lines[0].strip() != "---":
        return None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            return index
    return None


def _key_index(lines: Sequence[str], end: int, key: str) -> int | None:
    """Index of the top-level front-matter line ``<key>: ...``, or ``None``."""
    prefix = f"{key}:"
    for index in range(1, end):
        if lines[index].startswith(prefix):
            return index
    return None


def _block_end(lines: Sequence[str], end: int, start: int) -> int:
    """Last item line of the block list opened at ``start`` (``start`` if none)."""
    last = start
    index = start + 1
    while index < end:
        text = lines[index]
        if not text[:1].isspace() or not text.strip().startswith("-"):
            break
        last = index
        index += 1
    return last


def _shape_of(lines: Sequence[str], end: int, index: int) -> ListShape:
    """The list shape (inline vs block, indent, quoting) of the key at ``index``."""
    line = lines[index]
    raw = line.split(":", 1)[1] if ":" in line else ""
    if raw.strip():
        quote = '"' if '"' in raw else ("'" if "'" in raw else "")
        return ListShape(inline=True, quote=quote)
    nxt = index + 1
    if nxt < end and lines[nxt].strip().startswith("-"):
        item = lines[nxt]
        indent = item[: len(item) - len(item.lstrip())]
        content = item.strip()[1:].strip()
        quote = content[0] if content[:1] in ('"', "'") else ""
        return ListShape(inline=False, indent=indent, quote=quote)
    return ListShape(inline=False, indent="  ", quote="")


def _render_list(key: str, items: Sequence[str], shape: ListShape) -> list[str]:
    """Render ONE list key in the shape it already has (or inherits)."""
    if shape.inline:
        rendered = ", ".join(f"{shape.quote}{item}{shape.quote}" for item in items)
        return [f"{key}: [{rendered}]"]
    out = [f"{key}:"]
    out.extend(f"{shape.indent}- {shape.quote}{item}{shape.quote}" for item in items)
    return out


def _apply_edits(lines: list[str], edits: Sequence[tuple[int, int, list[str]]]) -> list[str]:
    """Apply ``(start, stop, replacement)`` edits, last-first, indices unshifted."""
    out = list(lines)
    for start, stop, replacement in sorted(edits, key=lambda item: item[0], reverse=True):
        out[start:stop] = list(replacement)
    return out


def _append_record_line(text: str, line: str | None) -> str:
    """Append ``line`` as its own final line (a no-op for ``None``/empty)."""
    if not line:
        return text
    if text and not text.endswith("\n"):
        text += "\n"
    return f"{text}{line}\n"


def _evidence_tag_re():
    """``kb_schema``'s own evidence-tag pattern - never a second opinion.

    The tag list and the pattern that recognises it live in ONE module, so the
    lines this script prints and the lines the evidence gate reads can never
    drift apart.  A missing private name is a loud failure, not a quiet empty
    list: "no claim lines found" and "I cannot recognise claim lines" must not
    look alike.
    """
    pattern = getattr(kb_schema, "_EVIDENCE_TAG_RE", None)
    if pattern is None:
        raise RuntimeError(
            "tools.kb_schema no longer exposes _EVIDENCE_TAG_RE: the claim-line "
            "list cannot be built without a second, drifting tag pattern"
        )
    return pattern


def _claim_lines(lines: Sequence[str], start: int) -> list[tuple[int, str, str]]:
    """``(file_line_number, class, line)`` for each evidence-tagged body line."""
    pattern = _evidence_tag_re()
    found: list[tuple[int, str, str]] = []
    for index in range(start, len(lines)):
        match = pattern.match(lines[index])
        if match:
            found.append((index + 1, match.group(1), lines[index].strip()))
    return found


def _rel_posix(path: Path, repo_root: Path) -> str:
    """``path`` as a repo-root-relative POSIX key when it is inside the checkout."""
    try:
        return path.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _normalise_watched(value: object) -> str:
    """The watched-path spelling ``parse_verified_blobs`` keys its map by."""
    text = str(value).strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text


def _same_blob(recorded: str | None, current: str) -> bool:
    """Is ``recorded`` this same blob?  An abbreviated sha is a prefix."""
    if not recorded:
        return False
    low = recorded.strip().lower()
    return low == current or current.startswith(low)


def _ceiling_of(repo_root: Path, doc_path: Path) -> tuple[int | None, str | None]:
    """``(ceiling_bytes, kb_key)`` for a document under the KB root, else Nones.

    Read-only: ``kb_size_ratchet.load_baseline`` needs no git.  A document
    outside the KB root is not ratcheted and gets no size verdict.
    """
    if kb_size_ratchet is None:
        return None, None
    kb_root = repo_root / DEFAULT_KB_ROOT
    try:
        rel = doc_path.resolve().relative_to(kb_root.resolve()).as_posix()
    except ValueError:
        return None, None
    key = kb_size_ratchet.normalise_key(rel, kb_root)
    payload, _warnings = kb_size_ratchet.load_baseline(repo_root / SIZE_BASELINE)
    if payload is None:
        return None, key
    files = payload.get("files") or {}
    value = files.get(key)
    ceiling: int | None = None
    if isinstance(value, int) and not isinstance(value, bool):
        ceiling = value
    elif isinstance(value, dict) and isinstance(value.get("bytes"), int):
        ceiling = value["bytes"]
    if ceiling is None:
        return kb_size_ratchet.KB_MAX_NEW_FILE_BYTES, key
    return ceiling, key


def _short(sha: str | None) -> str:
    """A sha as the report prints it: 12 hex characters, or a word."""
    if not sha:
        return "none"
    return sha[:12]


def _record_line(*, day: str, pairs: Sequence[str], rows: Sequence[Row],
                 old_verified: str, new_verified: str) -> str:
    """The ONE dated record line appended to the body, pure ASCII.

    It names the mechanical facts this run measured and says in words that the
    prose was NOT looked at, because ``[MEASURED]`` on this line is a statement
    about the shas and the dates, not about the sentences around it.
    """
    changed = [row for row in rows if row.verdict == "CHANGED"]
    added = [row for row in rows if row.verdict == "NEW"]
    head = (f"{RECORD_TAG} {day} kb_reverify: verified_blobs stamped at HEAD "
            f"for {len(pairs)} watched path(s)")
    if changed:
        named = [f"{row.path} {_short(row.recorded)}->{_short(row.current)}"
                 for row in changed[:RECORD_CHANGED_LIMIT]]
        more = len(changed) - len(named)
        detail = "; changed: " + ", ".join(named) + (f" (+{more} more)" if more else "")
    elif added:
        named = [row.path for row in added[:RECORD_CHANGED_LIMIT]]
        more = len(added) - len(named)
        detail = "; newly blob-pinned: " + ", ".join(named) + (f" (+{more} more)" if more else "")
    else:
        detail = "; no recorded blob changed (the stale reason was date-based)"
    tail = (f"; last_verified {old_verified}->{new_verified}. "
            "No prose claim in this document was re-measured by this tool.")
    return head + detail + tail


# --------------------------------------------------------------------------
# The one document's run.
# --------------------------------------------------------------------------
def _resolve_doc(raw: str, repo_root: Path) -> Path:
    """``raw`` as a path: absolute, else checkout-relative, else as given."""
    candidate = Path(raw)
    if candidate.is_absolute():
        return candidate
    anchored = repo_root / raw
    if anchored.exists():
        return anchored
    return candidate


def reverify(raw: str, repo_root: Path, *, today: dt.date, now: dt.datetime,
             dry_run: bool, record: bool) -> Plan:
    """Re-verify ONE document's mechanical facts; never raises for a refusal."""
    doc_path = _resolve_doc(raw, repo_root)
    key = _rel_posix(doc_path, repo_root)
    plan = Plan(doc=key)
    out = plan.lines

    if not doc_path.is_file():
        out.append(f"REFUSED {key}: no such document -- nothing written")
        plan.exit_code = EXIT_REFUSED
        return plan

    try:
        text = doc_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        out.append(f"REFUSED {key}: unreadable ({exc}) -- nothing written")
        plan.exit_code = EXIT_REFUSED
        return plan

    meta, _body = kb_schema.parse_front_matter(text)
    if not meta:
        out.append(f"REFUSED {key}: no front matter (the first line is not '---') "
                   "-- nothing written")
        plan.exit_code = EXIT_REFUSED
        return plan

    lines = text.split("\n")
    end = _fm_end(lines)
    if end is None:  # pragma: no cover - parse_front_matter found a block
        out.append(f"REFUSED {key}: front matter has no closing '---' -- nothing written")
        plan.exit_code = EXIT_REFUSED
        return plan

    status_before, reason_before = kb_schema.staleness(
        meta, repo_root, runner=_staleness_runner(), today=today)
    out.append(f"DOC {key}")
    out.append(f"  before: {status_before}"
               + (f" -- {reason_before}" if reason_before else ""))

    claims = _claim_lines(lines, end + 1)
    if claims:
        out.append(f"  claim lines to re-measure BY HAND ({len(claims)} tagged line(s); a "
                   "wrapped claim continues below its tag line):")
        for number, klass, line in claims:
            out.append(f"    {number:>5}  {klass}  {line}")
    else:
        out.append("  claim lines to re-measure BY HAND: NONE FOUND -- the body carries no "
                   "evidence tag, so this tool prints nothing for you to re-measure and has "
                   "measured nothing in the prose")

    watched_raw = meta.get("verified_against")
    watched = ([str(item).strip() for item in watched_raw
                if str(item).strip()] if isinstance(watched_raw, list) else [])
    if not watched:
        out.append(f"  OWES WORK: no verified_against list to stamp -- nothing written; "
                   f"this document declares nothing this tool can re-measure")
        plan.exit_code = EXIT_OWES
        return plan

    if status_before == "expired":
        out.append("  OWES WORK: expires_when has passed -- renewing an expiry is an editorial "
                   "decision this tool does not make; nothing written")
        plan.exit_code = EXIT_OWES
        return plan

    blobs, blob_errors = kb_schema.parse_verified_blobs(meta)
    for message in blob_errors:
        out.append(f"  note: malformed verified_blobs entry healed by this run: {message}")

    # --- the measurement, one row per watched path -----------------------
    rows: list[Row] = []
    missing: list[str] = []
    for raw_path in watched:
        path = _normalise_watched(raw_path)
        on_disk = (repo_root / path).exists()
        current = _blob_sha(repo_root, path)
        recorded = blobs.get(path)
        if not on_disk:
            missing.append(path)
            rows.append(Row(path=path, recorded=recorded, current=current, verdict="MISSING"))
            continue
        if current is None:
            verdict = "UNTRACKED"
        elif recorded is None:
            verdict = "NEW"
        elif _same_blob(recorded, current):
            verdict = "UNCHANGED"
        else:
            verdict = "CHANGED"
        porcelain = _porcelain(repo_root, path)
        dirty = bool(porcelain and porcelain.strip())
        rows.append(Row(path=path, recorded=recorded, current=current, verdict=verdict,
                        dirty=dirty))

    if missing:
        out.append(f"  REFUSED: {len(missing)} watched path(s) MISSING from the worktree -- "
                   "the document pins something that is not there; nothing written:")
        for path in missing:
            out.append(f"    MISSING {path}")
        plan.exit_code = EXIT_REFUSED
        return plan

    if status_before == "fresh":
        # Measured FIRST so a document that watches a path which is no longer there
        # is refused above rather than waved through as "nothing to do".
        out.append("  nothing to do: the document already measures fresh; nothing written")
        plan.exit_code = EXIT_FRESH
        return plan

    for row in rows:
        detail = f"recorded {_short(row.recorded)} / HEAD {_short(row.current)}"
        if row.verdict == "UNTRACKED":
            detail += " -- no blob at HEAD (untracked or gitignored): left DATE-covered, " \
                      "no verified_blobs entry written"
        elif row.verdict == "NEW":
            detail += " -- no recorded blob: now pinned by content"
        if row.dirty:
            detail += " -- WARNING: uncommitted change in the worktree, NOT covered by the sha " \
                      "recorded here (the gate compares HEAD)"
        out.append(f"  path {row.verdict} {row.path}: {detail}")

    pruned = sorted(set(blobs) - {_normalise_watched(item) for item in watched})
    for path in pruned:
        out.append(f"  path PRUNED {path}: recorded blob for a path no longer in "
                   "verified_against")

    pairs = [f"{row.path}={row.current}" for row in rows if row.current]
    old_verified = str(meta.get("last_verified", "")) or "(absent)"
    new_verified = today.isoformat()
    day = today.isoformat()

    # --- the front-matter rewrite, as index-based line edits ------------
    edits: list[tuple[int, int, list[str]]] = []
    lv_index = _key_index(lines, end, "last_verified")
    va_index = _key_index(lines, end, "verified_against")
    blobs_index = _key_index(lines, end, "verified_blobs")

    if lv_index is None:
        at = va_index if va_index is not None else end
        edits.append((at, at, [f"last_verified: {new_verified}"]))
    elif lines[lv_index].strip() != f"last_verified: {new_verified}":
        edits.append((lv_index, lv_index + 1, [f"last_verified: {new_verified}"]))

    lva_index = _key_index(lines, end, "last_verified_at")
    if lva_index is not None:
        stamped_at = now.strftime(VERIFIED_AT_FORMAT)
        replacement = f"last_verified_at: {stamped_at}"
        if lines[lva_index].strip() != replacement:
            edits.append((lva_index, lva_index + 1, [replacement]))

    if blobs_index is None:
        if pairs:
            shape = (_shape_of(lines, end, va_index) if va_index is not None
                     else ListShape(inline=True))
            at = (_block_end(lines, end, va_index) + 1) if va_index is not None else end
            edits.append((at, at, _render_list("verified_blobs", pairs, shape)))
    else:
        shape = _shape_of(lines, end, blobs_index)
        stop = blobs_index + 1 if shape.inline else _block_end(lines, end, blobs_index) + 1
        rendered = _render_list("verified_blobs", pairs, shape) if pairs else []
        if lines[blobs_index:stop] != rendered:
            edits.append((blobs_index, stop, rendered))

    new_lines = _apply_edits(lines, edits) if edits else list(lines)
    new_text = "\n".join(new_lines)

    changed_meta = any(row.verdict in ("CHANGED", "NEW") for row in rows)
    if record:
        record_text = _record_line(day=day, pairs=pairs, rows=rows,
                                   old_verified=old_verified, new_verified=new_verified)
        new_text = _append_record_line(new_text, record_text)
    else:
        record_text = ""

    new_meta, _new_body = kb_schema.parse_front_matter(new_text)
    status_after, reason_after = kb_schema.staleness(
        new_meta, repo_root, runner=_staleness_runner(), today=today)

    old_bytes = len(text.encode("utf-8"))
    new_bytes = len(new_text.encode("utf-8"))
    ceiling, kb_key = _ceiling_of(repo_root, doc_path)
    out.append(f"  front matter: last_verified {old_verified} -> {new_verified}"
               + (f"; last_verified_at -> {now.strftime(VERIFIED_AT_FORMAT)}"
                  if lva_index is not None else "")
               + f"; verified_blobs {len(pairs)} entr{'y' if len(pairs) == 1 else 'ies'}"
               + (" (dropped: no watched path has a blob at HEAD)" if not pairs else "")
               + ("" if changed_meta else " (no recorded blob changed)"))
    if record_text:
        out.append(f"  record line: {record_text}")
    else:
        out.append("  record line: NONE (--no-record)")

    size_note = f"  size: {old_bytes} -> {new_bytes} bytes"
    if ceiling is not None:
        size_note += f" (frozen ceiling {ceiling} for {kb_key} in {SIZE_BASELINE})"
        if new_bytes > ceiling:
            size_note += (f" -- PAST THE CEILING by {new_bytes - ceiling} bytes: "
                          "kb_audit's size ratchet reports over-ceiling growth unless the "
                          "path is declared exempt; --no-record writes the front matter "
                          "without the record line")
        else:
            size_note += " -- within the ceiling"
    else:
        size_note += " (no size ratchet ceiling: outside the KB root, or no baseline)"
    out.append(size_note)

    out.append(f"  after: {status_after} -- {reason_after}")

    if new_text == text:
        out.append("  wrote: nothing (the document already carries these facts)")
    elif dry_run:
        out.append("  wrote: nothing (--dry-run); the edits above are what this run WOULD write")
    else:
        doc_path.write_text(new_text, encoding="utf-8")
        out.append(f"  wrote: {key}")

    plan.new_text = new_text
    plan.exit_code = EXIT_FRESH if status_after == "fresh" else EXIT_OWES
    if plan.exit_code == EXIT_OWES:
        out.append("  OWES WORK: the document STILL does not measure fresh after this run -- "
                   "the prose (or an expiry) is still somebody's to re-verify")
    return plan


# --------------------------------------------------------------------------
# The command line.
# --------------------------------------------------------------------------
def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="kb_reverify.py",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=__doc__,
        epilog=("EXIT CODES: 0 the document measures fresh after this run (or already did); "
                "1 the document still owes work this tool cannot do (an expired expiry, or "
                "no verified_against to stamp) or still does not measure fresh; "
                "2 could not measure (missing document, unreadable front matter, a pinned "
                "path missing from the worktree, git unusable) -- nothing was written."),
    )
    parser.add_argument("docs", nargs="+", metavar="DOC",
                        help="knowledge document to re-verify (checkout-relative or absolute)")
    parser.add_argument("--repo-root", default=None, metavar="PATH",
                        help="checkout to measure against (default: the one this script is in)")
    parser.add_argument("--today", default=None, metavar="YYYY-MM-DD",
                        help="the day stamped into last_verified (default: today, UTC)")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the measurement and the would-be edits, write nothing")
    parser.add_argument("--no-record", action="store_true",
                        help="rewrite the front matter but append NO record line (for a "
                             "document whose size ceiling leaves no room for one)")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """Re-verify every DOC given; return the exit code (see the module docstring)."""
    args = _parse_args(argv)
    if kb_schema is None:
        print(f"COULD NOT MEASURE: tools.kb_schema is not importable ({_SCHEMA_IMPORT_ERROR})")
        return EXIT_REFUSED

    today = _today()
    if args.today is not None:
        parsed = kb_schema.parse_date(args.today)
        if parsed is None:
            print(f"COULD NOT MEASURE: --today {args.today!r} is not a YYYY-MM-DD date")
            return EXIT_REFUSED
        today = parsed
    repo_root = Path(args.repo_root).resolve() if args.repo_root else _repo_root()
    now = _now_utc()

    worst = EXIT_FRESH
    for raw in args.docs:
        try:
            plan = reverify(raw, repo_root, today=today, now=now,
                            dry_run=args.dry_run, record=not args.no_record)
        except git_read.GitArgRefused as exc:  # our bug, loud
            print(f"COULD NOT MEASURE: scripts.git_read refused this script's own argv: {exc}")
            return EXIT_REFUSED
        except RuntimeError as exc:
            print(f"COULD NOT MEASURE: {exc}")
            return EXIT_REFUSED
        print("\n".join(plan.lines))
        worst = max(worst, plan.exit_code)
    return worst


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
