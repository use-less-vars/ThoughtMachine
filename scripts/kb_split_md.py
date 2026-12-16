#!/usr/bin/env python3
"""kb_split_md -- split an oversized KB markdown file at ``## `` block boundaries.

WHY THIS EXISTS
    One file in the personal knowledge base reached 299 KB / 2,125 lines. Every
    touch of such a file pays a full read and a full rewrite, and the failure
    mode of an oversized rewrite is a truncated KB. The remedy is a
    *positional* split: keep the newest suffix of whole ``## `` blocks live and
    move the older prefix into ``.thoughtmachine/knowledge/_archive/``.

    A date-based cut cannot do this job. Measured on the file that motivated the
    tool: 82 of its 153 ``## `` blocks carry no ISO date in the heading, so
    ``mode=archive`` (``tools/knowledge_base._mode_archive``, which only moves
    date-prefixed blocks) can reach 36% of the bytes and no more. The cut here is
    positional and deterministic: block boundaries and a byte budget only.

THE ONE RULE (no second implementation)
    Block boundaries come from ``tools.knowledge_base._kb_split_blocks``,
    imported, never re-implemented. That function guarantees
    ``preamble + "".join(block_texts) == content`` byte-for-byte, and that
    guarantee is what makes the whole operation provable: the reclaim is a pure
    concatenation of whole blocks in original order. There is deliberately no
    local copy of the rule, so the two cannot drift; the module records where the
    rule came from (``SPLITTER_ORIGIN``) in every manifest it writes.

ONE PROOF, ONE WALK
    The claim "preamble + the blocks in original order == the original file"
    exists in exactly one place: ``assemble()``, which walks
    ``manifest["blocks"]`` once and takes each block from the file its
    ``destination`` names (``live`` or ``archive``). ``reprove()`` -- the prover
    used after a write and by ``--verify``, on bytes read from disk today -- and
    ``preflight_problems()`` -- the in-memory guard that runs before anything is
    written -- are both thin callers of that one walk, so the guard and the
    prover cannot reach different verdicts.

    That is a fix, not a flourish. An earlier draft kept two independent walks
    and they drifted: the guard's walk had the order inverted, so it refused
    every real split (budget too small, said the guard) while the prover passed
    the same bytes cleanly. A guard that disagrees with the prover is not a
    guard, it is a second bug with veto power. ``tests/test_kb_split_md.py``
    section (a2) pins the single walk down: the guard's verdict must equal
    ``plan_guards() + reprove()`` across every corpus and budget, neither caller
    may contain a walk of its own, and a corrupted or reversed block order must
    fail BOTH.

THE CUT
    The preamble (front matter + title + any prose before the first ``## ``) is
    kept byte-identically and is never interpreted. Whole blocks are then taken
    BACKWARDS from EOF, accumulating bytes, and kept while
    ``preamble + accumulated`` stays within ``--target-bytes``; the first block
    that would overflow stops the walk. Everything older moves. No block is ever
    split, reordered, edited or re-headed.

    ``--target-bytes`` is the ceiling for the WHOLE new live file, the pointer
    line included. The cut therefore first reserves the span the pointer line
    will occupy and only then fits blocks into what is left. That span cannot be
    known before the cut exists -- the line names the moved block count and the
    moved byte count -- so the two are solved together: reserve for the current
    candidate cut, re-fit, and repeat until the cut stops moving
    (``POINTER_RESERVATION_ROUNDS`` bounds it; a final walk down the cut enforces
    the ceiling unconditionally). The cut only ever moves in the safe direction
    (more moved, less kept), so the iteration cannot oscillate.

    ``--target-bytes`` defaults to 65536 as a deliberate, human-chosen chunk size
    for the LIVE file. It is NOT derived from the size ratchet's admission limit
    and cannot be: the live file already exists, so the limit for a NEW file
    (``KB_MAX_NEW_FILE_BYTES``, ``tools/kb_size_ratchet.py``) does not bound it.
    That limit bounds the ARCHIVE, which IS a new file -- and how many bytes the
    archive takes depends on the input and cannot be known before the cut, so no
    arithmetic turns the admission number into a chunk size. This module keeps a
    local MIRROR of the admission limit (:data:`KB_MAX_NEW_FILE_BYTES`, below) and
    uses it only to WARN when an archive would land above it. The import is
    deliberately not made -- this CLI must not depend on a module that may be
    absent -- so parity with the ratchet is kept by a TEST
    (``tests/test_kb_split_md.py``), not by an import.

THE POINTER LINE (the one foreign byte string)
    A trimmed file that says nothing about what left it is unusable: a reader of
    the live file cannot find the relocated entries. So ``--apply`` writes exactly
    ONE pointer line into the live file -- immediately after the preamble, and
    ABOVE any pointer line an earlier split left behind, so pointers accumulate
    newest-first, one per archive. An existing pointer line is never edited or
    deleted::

        Relocated: <N> older blocks (<B> B) -> `<archive>` [kb-relocated: archive=<archive>; blocks=<N>; bytes=<B>; split=<split>; sha256=<archive sha256>]

    Visible prose first, then one bracketed machine token with a fixed field
    order so a checker parses it with one regex. ``split=`` is the heading date of
    the FIRST moved block when a date appears anywhere in that heading, else
    ``#<zero-based block index>`` -- a heading with no date must never fail a
    split. :func:`parse_pointer_line` is the ONE parser for that token
    (``POINTER_TOKEN``); an audit or gate calls it rather than keeping a copy.

    The pointer is foreign bytes in the live file, so the proof must not pretend
    it is a block. The manifest records it under its own ``pointer`` key (the
    line, its byte offset in the new live file, the sha256 of the line plus its
    trailing newline -- the whole recorded span, the archive, the block count,
    the byte count), the block walk in ``assemble()``
    is untouched, and the original claim stays exactly what it was --
    ``sha256(preamble + the blocks in original order) == original_sha256``. The
    live side is checked exactly::

        live == preamble[:offset] + pointer.line + "\n" + preamble[offset:] + kept

    which for the first split of a file (``offset == len(preamble)``) is
    ``preamble + pointer.line + "\n" + kept blocks``. ``--verify`` fails (exit 2)
    when the recorded pointer is missing from the live file, differs byte-wise, or
    is not at its recorded offset. The pointer is INSIDE ``--target-bytes``, not
    on top of it: the cut reserves the line's own span before fitting blocks, so
    the budget is the ceiling for the whole live file -- preamble + pointer + kept
    blocks. A budget too small for that is refused, and the refusal names the
    smallest ``--target-bytes`` that would split the file.

    Known consequence, by design: a SECOND split of the same live file leaves a
    second pointer line above the first, which changes the live bytes the FIRST
    manifest describes. That older manifest therefore stops verifying (exit 2).
    This is honest rather than a regression -- the bytes it pinned have been
    superseded, and the newest manifest is the one that describes today's file.

OUTPUTS
    * Archive: ``<kb_root>/_archive/<rel_dir>/<stem>_<YYYY-MM-DD>.md`` containing
      EXACTLY the moved blocks concatenated in original order and NOTHING else --
      no header, no title, no commentary. That purity is the point: the
      reassembly proof stays a pure concatenation and nothing on this path may
      add a byte that the proof would then have to explain. When the moved byte
      total exceeds :data:`KB_MAX_NEW_FILE_BYTES`, the report prints ONE advisory
      line saying so: the archive is a new file above the admission limit and
      needs its own split or an explicit exemption. Advisory only -- no exit code
      changes and the split is never blocked.
    * Manifest: ``<same dir>/<stem>_<YYYY-MM-DD>.manifest.json`` -- the durable
      proof artifact: target path, original bytes + sha256, preamble length +
      sha256, per-block {index, offset, length, sha256, heading, destination},
      plus created_at, tool name/version, splitter origin and the byte budget,
      and -- when blocks actually moved -- the ``pointer`` record described
      above (absent when no split happened).
      ``_archive`` is already in ``tools/kb_schema.py`` SKIP_DIRS, so neither
      artifact pollutes the schema or the audits.
    * ``--apply`` also writes a backup of the untouched original to
      ``<repo_root>/.thoughtmachine/working_docs/<stem>.md.bak-<YYYY-MM-DD>``
      (that directory already uses the ``.bak`` convention). The name is derived
      from the target's stem, never hardcoded.

MODES
    (default)            DRY RUN. Print the plan and the SIMULATED proof, write
                         nothing anywhere, create no directory.
    --apply              Pre-flight in memory, then backup -> archive -> live
                         (atomic), then RE-READ BOTH FILES FROM DISK and
                         re-prove the reassembly against the original sha256.
    --verify MANIFEST    Re-prove at any later time from the manifest + the two
                         files on disk. Writes nothing.

EXIT CODES (never 0 for a refusal or a masked skip)
    0  success, or a genuine no-op (file already within --target-bytes)
    1  refused / error (nothing written; the reason is printed)
    2  proof failed (reassembly is not byte-exact; the reason is printed)

AFTER A SPLIT (the last step is not this CLI's)
    A split is not finished when the archive and the trimmed file are on disk.
    The original's ceiling in the size-ratchet baseline still names the OLD,
    larger size, so ``evaluate`` reports the result as slack and nobody is told
    to tighten it. The last step is one scoped call --
    ``tools.kb_size_ratchet.ratchet_down(root, baseline, [rel])`` -- which
    rewrites that entry's ceiling to the bytes measured on disk, and refuses
    with a machine-readable reason a path that has no entry, is not on disk, or
    did not actually shrink. Re-recording the whole baseline is NOT an acceptable
    substitute either: ``record`` holds existing ceilings, but it still rebuilds
    the whole baseline at once, so the run's timestamp moves, absent entries are
    re-listed, new files are adopted, and the baseline diff stops being the list
    of files that changed.
    This CLI deliberately makes no ratchet import of its own (see THE CUT); the
    caller owns that call.

Usage:
    python scripts/kb_split_md.py <file.md>                  # dry run
    python scripts/kb_split_md.py <file.md> --apply          # do it
    python scripts/kb_split_md.py --verify <manifest.json>   # re-prove
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

TOOL_NAME = "kb_split_md"
TOOL_VERSION = "1.0.0"

#: Default byte budget for the post-split LIVE file: a deliberate chunk size, not
#: a derivation. The live file already exists, so the new-file admission limit does
#: not bound it; that limit bounds the ARCHIVE, whose size is unknown before the
#: cut. See the module docstring (THE CUT).
DEFAULT_TARGET_BYTES = 65536

#: Local MIRROR of ``tools/kb_size_ratchet.py::KB_MAX_NEW_FILE_BYTES``, the
#: admission limit for a NEW file. That module is never imported here on purpose
#: (see THE CUT); parity is pinned by ``tests/test_kb_split_md.py``. The only use
#: is the one-line advisory when a split's archive would land above it.
KB_MAX_NEW_FILE_BYTES = 16384

MANIFEST_SUFFIX = ".manifest.json"
FENCE = "```"

#: The machine token in a pointer line. :func:`parse_pointer_line` is its ONLY
#: parser; a gate or audit calls that, never re-spells this.
POINTER_TOKEN = "kb-relocated"

#: Bound on the cut/pointer-span fixpoint in :func:`compute_plan`. Each round can
#: only move the cut towards more-moved, and the span changes by at most a couple
#: of digits per round, so a handful of rounds is plenty; the loop stops as soon as
#: the cut is stable and a final walk enforces the ceiling regardless.
POINTER_RESERVATION_ROUNDS = 6

EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_PROOF_FAILED = 2

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:  # pragma: no cover - import plumbing
    sys.path.insert(0, str(REPO_ROOT))

# The single rule. Imported, never copied -- see "THE ONE RULE" above.
from tools.knowledge_base import _kb_atomic_write, _kb_split_blocks  # noqa: E402

SPLITTER_ORIGIN = f"{_kb_split_blocks.__module__}.{_kb_split_blocks.__name__}"


class KbSplitError(RuntimeError):
    """A refusal or an unusable input. Always maps to EXIT_REFUSED."""


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def split_blocks(content: str) -> Tuple[str, List[Tuple[str, str]]]:
    """The one block rule, by indirection so a test can prove/perturb it."""
    return _kb_split_blocks(content)


def sha256_bytes(data: bytes) -> str:
    """Hex sha256 of *data*."""
    return hashlib.sha256(data).hexdigest()


def byte_len(text: str) -> int:
    """UTF-8 byte length of *text* (all lengths in this tool are bytes)."""
    return len(text.encode("utf-8"))


def today_str() -> str:
    """UTC date stamp used in the output file names (``YYYY-MM-DD``)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def now_iso() -> str:
    """UTC timestamp recorded in the manifest."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def fence_balanced(text: str) -> bool:
    """True when *text* opens and closes the same number of ``` fences."""
    fences = sum(1 for line in text.split("\n") if line.lstrip().startswith(FENCE))
    return fences % 2 == 0


def has_h2(text: str) -> bool:
    """True when *text* contains at least one ``## `` block heading."""
    return any(line.startswith("## ") for line in text.split("\n"))


_DATE_IN_HEADING_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

_POINTER_LINE_RE = re.compile(
    r"\["
    + re.escape(POINTER_TOKEN)
    + r": archive=(?P<archive>[^;\[\]]+)"
    r"; blocks=(?P<blocks>\d+)"
    r"; bytes=(?P<bytes>\d+)"
    r"; split=(?P<split>[^;\[\]]+)"
    r"; sha256=(?P<sha256>[0-9a-f]{64})\]"
)


def heading_split_point(heading: str, index: int) -> str:
    """The ``split=`` token: a date from ANYWHERE in *heading*, else ``#<index>``.

    Date-based extraction is not available on this material (most headings carry
    no ISO date), so a heading that has none falls back to the zero-based index of
    the block the cut falls on. A split must never fail because a heading is
    undated.
    """
    match = _DATE_IN_HEADING_RE.search(heading)
    return match.group(0) if match else f"#{index}"


def build_pointer_line(
    archive_rel: str,
    blocks: int,
    moved_bytes: int,
    split_point: str,
    archive_sha256: str,
) -> str:
    """The one pointer line ``--apply`` leaves in the live file.

    Visible prose first, then ONE bracketed machine token with a fixed field order
    so a checker parses it with one regex (:func:`parse_pointer_line`).
    """
    return (
        f"Relocated: {blocks} older blocks ({moved_bytes} B) -> `{archive_rel}` "
        f"[{POINTER_TOKEN}: archive={archive_rel}; blocks={blocks}; "
        f"bytes={moved_bytes}; split={split_point}; sha256={archive_sha256}]"
    )


def parse_pointer_line(line: str) -> Optional[Dict[str, Any]]:
    """Parse a pointer line; ``None`` when *line* is not one.

    THE one parser for the token -- a future audit, gate or test calls this rather
    than keeping a second copy of the field order.
    """
    match = _POINTER_LINE_RE.search(line)
    if match is None:
        return None
    return {
        "archive": match.group("archive"),
        "blocks": int(match.group("blocks")),
        "bytes": int(match.group("bytes")),
        "split": match.group("split"),
        "sha256": match.group("sha256"),
    }


def _pointer_insert_offset(preamble: str) -> int:
    """Byte offset for a NEW pointer line: immediately above any existing one.

    Pointers therefore accumulate newest-first, one per archive. With no existing
    pointer the offset is the preamble's own length, i.e. the line lands
    immediately after the preamble, before the first surviving ``## `` block.
    """
    offset = 0
    for line in preamble.split("\n"):
        if parse_pointer_line(line) is not None:
            return offset
        offset += byte_len(line) + 1
    return byte_len(preamble)


def derive_kb_root(target: Path) -> Path:
    """Nearest ancestor directory named ``knowledge`` (the KB root)."""
    for parent in target.parents:
        if parent.name == "knowledge":
            return parent
    raise KbSplitError(
        f"{target} is not inside a knowledge base: no ancestor directory named "
        "'knowledge' (expected <repo>/.thoughtmachine/knowledge/<tier>/<file>.md)"
    )


def derive_repo_root(kb_root: Path) -> Path:
    """The checkout that owns *kb_root* (``<repo>/.thoughtmachine/knowledge``)."""
    if kb_root.parent.name == ".thoughtmachine":
        return kb_root.parent.parent
    return kb_root.parent


def output_paths(
    target: Path, kb_root: Path, date_str: str, suffix: Optional[int]
) -> Tuple[Path, Path, Path]:
    """Return ``(archive, manifest, backup)`` paths for a split dated *date_str*."""
    rel = target.resolve().relative_to(kb_root.resolve())
    stem = target.stem
    tail = f"-{suffix}" if suffix is not None else ""
    name = f"{stem}_{date_str}{tail}"
    archive_dir = kb_root / "_archive" / rel.parent
    archive = archive_dir / f"{name}.md"
    manifest = archive_dir / f"{name}{MANIFEST_SUFFIX}"
    backup_dir = derive_repo_root(kb_root) / ".thoughtmachine" / "working_docs"
    backup = backup_dir / f"{stem}.md.bak-{date_str}{tail}"
    return archive, manifest, backup


# ---------------------------------------------------------------------------
# The plan
# ---------------------------------------------------------------------------


@dataclass
class Plan:
    """A computed split. Holds bytes only; writing happens in ``apply_plan``."""

    target: Path
    kb_root: Path
    original: bytes
    preamble: str
    blocks: List[Tuple[str, str]]
    split_index: int
    target_bytes: int
    suffix: Optional[int]
    date_str: str
    archive_path: Path
    manifest_path: Path
    backup_path: Path

    @property
    def original_bytes(self) -> int:
        return len(self.original)

    @property
    def original_sha(self) -> str:
        return sha256_bytes(self.original)

    @property
    def preamble_bytes(self) -> int:
        return byte_len(self.preamble)

    @property
    def preamble_sha(self) -> str:
        return sha256_bytes(self.preamble.encode("utf-8"))

    @property
    def moved_blocks(self) -> List[Tuple[str, str]]:
        return self.blocks[: self.split_index]

    @property
    def kept_blocks(self) -> List[Tuple[str, str]]:
        return self.blocks[self.split_index :]

    @property
    def moved_text(self) -> str:
        return "".join(text for _heading, text in self.moved_blocks)

    @property
    def kept_text(self) -> str:
        return "".join(text for _heading, text in self.kept_blocks)

    @property
    def moved_bytes(self) -> int:
        return byte_len(self.moved_text)

    @property
    def kept_bytes(self) -> int:
        return byte_len(self.kept_text)

    @property
    def pointer_split_point(self) -> str:
        """The ``split=`` field: the date of the first moved heading, else ``#<index>``."""
        if not self.moved_blocks:
            return ""
        return heading_split_point(self.moved_blocks[0][0], self.split_index)

    @property
    def pointer_line(self) -> Optional[str]:
        """The one pointer line this split leaves behind (``None``: no split)."""
        if not self.moved_blocks or not self.kept_blocks:
            return None
        return build_pointer_line(
            archive_rel=self.archive_rel,
            blocks=len(self.moved_blocks),
            moved_bytes=self.moved_bytes,
            split_point=self.pointer_split_point,
            archive_sha256=sha256_bytes(self.moved_text.encode("utf-8")),
        )

    @property
    def pointer_offset(self) -> int:
        """Byte offset of the pointer line in the new live file."""
        return _pointer_insert_offset(self.preamble)

    @property
    def live_data(self) -> bytes:
        """The exact bytes of the new live file: preamble + pointer + kept blocks.

        The pointer is inserted at :attr:`pointer_offset`, which is the preamble's
        own length unless an earlier split already left a pointer line there (in
        which case the new one goes ABOVE it, so pointers read newest-first).
        """
        preamble = self.preamble.encode("utf-8")
        line = self.pointer_line
        if line is None:
            return preamble + self.kept_text.encode("utf-8")
        offset = self.pointer_offset
        return (
            preamble[:offset]
            + line.encode("utf-8")
            + b"\n"
            + preamble[offset:]
            + self.kept_text.encode("utf-8")
        )

    @property
    def live_text(self) -> str:
        return self.live_data.decode("utf-8")

    @property
    def live_bytes(self) -> int:
        return len(self.live_data)

    @property
    def boundary_heading(self) -> str:
        """Heading of the first KEPT block (the line the cut falls on)."""
        return self.kept_blocks[0][0] if self.kept_blocks else ""

    @property
    def last_moved_heading(self) -> str:
        """Heading of the last MOVED block (the last line leaving the file)."""
        return self.moved_blocks[-1][0] if self.moved_blocks else ""

    @property
    def target_rel(self) -> str:
        return str(self.target.resolve().relative_to(self.kb_root.resolve()))

    @property
    def archive_rel(self) -> str:
        return str(self.archive_path.resolve().relative_to(self.kb_root.resolve()))


def _greedy_split_index(
    blocks: List[Tuple[str, str]], preamble_bytes: int, content_budget: int
) -> int:
    """Whole blocks taken BACKWARDS from EOF inside *content_budget*.

    The walk starts at EOF and keeps a block only while
    ``preamble + accumulated`` stays within *content_budget*; the first block that
    would overflow stops it. The kept side is therefore a contiguous NEWEST
    suffix, in original order, and nothing is ever split mid-block.
    """
    split_index = len(blocks)
    accumulated = 0
    for index in range(len(blocks) - 1, -1, -1):
        block_bytes = byte_len(blocks[index][1])
        if preamble_bytes + accumulated + block_bytes <= content_budget:
            accumulated += block_bytes
            split_index = index
        else:
            break
    return split_index


def _moved_text_for(
    blocks: List[Tuple[str, str]], split_index: int
) -> str:
    return "".join(text for _heading, text in blocks[:split_index])


def _pointer_span_for(
    blocks: List[Tuple[str, str]], split_index: int, archive_rel: str
) -> int:
    """Bytes the pointer line would add to the live file for this CANDIDATE cut.

    Zero when the candidate cut needs no pointer (nothing moved, or nothing kept):
    those are the no-op and the refusal, and neither writes a line.
    """
    if split_index <= 0 or split_index >= len(blocks):
        return 0
    moved_text = _moved_text_for(blocks, split_index)
    line = build_pointer_line(
        archive_rel=archive_rel,
        blocks=split_index,
        moved_bytes=byte_len(moved_text),
        split_point=heading_split_point(blocks[0][0], split_index),
        archive_sha256=sha256_bytes(moved_text.encode("utf-8")),
    )
    return byte_len(line) + 1  # the line plus its newline


def minimum_split_target(
    blocks: List[Tuple[str, str]], preamble_bytes: int, archive_rel: str
) -> int:
    """The smallest ``--target-bytes`` that admits a legal split (0: none exists).

    A legal split keeps at least one block and moves at least one, and its live
    file must fit ``preamble + pointer + kept``. Every cut is evaluated, which is
    a single pass over the blocks and gives the exact number a refusal prints
    instead of a guess at "preamble + pointer + newest block".
    """
    smallest = 0
    kept_bytes = 0
    for index in range(len(blocks) - 1, 0, -1):
        kept_bytes += byte_len(blocks[index][1])
        candidate = (
            preamble_bytes + _pointer_span_for(blocks, index, archive_rel) + kept_bytes
        )
        if smallest == 0 or candidate < smallest:
            smallest = candidate
    return smallest


def compute_plan(
    target: Path,
    target_bytes: int = DEFAULT_TARGET_BYTES,
    suffix: Optional[int] = None,
    date_str: Optional[str] = None,
) -> Plan:
    """Read *target* and compute the positional split. Writes nothing."""
    if not target.exists():
        raise KbSplitError(f"{target} does not exist")
    if not target.is_file():
        raise KbSplitError(f"{target} is not a regular file")
    if target_bytes <= 0:
        raise KbSplitError("--target-bytes must be greater than 0")

    original = target.read_bytes()
    try:
        content = original.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise KbSplitError(f"{target} is not valid UTF-8: {exc}") from exc

    preamble, blocks = split_blocks(content)
    preamble_bytes = byte_len(preamble)
    date_str = date_str or today_str()

    kb_root = derive_kb_root(target)
    archive_path, manifest_path, backup_path = output_paths(
        target, kb_root, date_str, suffix
    )
    archive_rel = str(archive_path.resolve().relative_to(kb_root.resolve()))

    # The cut must reserve the pointer line it will leave behind, because the
    # pointer counts INSIDE --target-bytes. The span depends on the cut itself
    # (the line names the moved block count and byte count), so solve both: fit
    # blocks into (budget - span of the current candidate), then re-measure.
    # Every round can only move the cut towards more-moved, so this converges.
    split_index = _greedy_split_index(blocks, preamble_bytes, target_bytes)
    for _round in range(POINTER_RESERVATION_ROUNDS):
        if not 0 < split_index < len(blocks):
            # nothing kept (refusal) or nothing moved (no-op): no pointer, so the
            # span is zero and re-fitting cannot change the answer.
            break
        span = _pointer_span_for(blocks, split_index, archive_rel)
        candidate = _greedy_split_index(
            blocks, preamble_bytes, target_bytes - span
        )
        if candidate == split_index:
            break
        split_index = candidate

    # Hard invariant, independent of the loop above: preamble + pointer + kept
    # must fit the budget. Moving one more block out only shrinks the live file,
    # so walking the cut down always terminates (at the refusal when needed).
    while 0 < split_index < len(blocks):
        span = _pointer_span_for(blocks, split_index, archive_rel)
        kept_bytes = sum(
            byte_len(text) for _heading, text in blocks[split_index:]
        )
        if preamble_bytes + span + kept_bytes <= target_bytes:
            break
        split_index -= 1

    return Plan(
        target=target,
        kb_root=kb_root,
        original=original,
        preamble=preamble,
        blocks=blocks,
        split_index=split_index,
        target_bytes=target_bytes,
        suffix=suffix,
        date_str=date_str,
        archive_path=archive_path,
        manifest_path=manifest_path,
        backup_path=backup_path,
    )


# ---------------------------------------------------------------------------
# Manifest + the single prover
# ---------------------------------------------------------------------------


def build_manifest(plan: Plan) -> Dict[str, Any]:
    """The durable proof artifact for *plan* (JSON-serialisable, no disk I/O)."""
    offset = plan.preamble_bytes
    blocks: List[Dict[str, Any]] = []
    for index, (heading, text) in enumerate(plan.blocks):
        length = byte_len(text)
        blocks.append(
            {
                "index": index,
                "offset": offset,
                "length": length,
                "sha256": sha256_bytes(text.encode("utf-8")),
                "heading": heading,
                "destination": "archive" if index < plan.split_index else "live",
            }
        )
        offset += length
    manifest: Dict[str, Any] = {
        "tool": TOOL_NAME,
        "version": TOOL_VERSION,
        "created_at": now_iso(),
        "splitter": SPLITTER_ORIGIN,
        "target_bytes": plan.target_bytes,
        "kb_root": str(plan.kb_root.resolve()),
        "target": plan.target_rel,
        "archive": plan.archive_rel,
        "backup": str(plan.backup_path),
        "original_bytes": plan.original_bytes,
        "original_sha256": plan.original_sha,
        "preamble_length": plan.preamble_bytes,
        "preamble_sha256": plan.preamble_sha,
        "block_count": len(plan.blocks),
        "split_index": plan.split_index,
        "kept_bytes": plan.kept_bytes,
        "kept_blocks": len(plan.kept_blocks),
        "moved_bytes": plan.moved_bytes,
        "moved_blocks": len(plan.moved_blocks),
        "boundary_heading": plan.boundary_heading,
        "blocks": blocks,
    }
    pointer = plan.pointer_line
    if pointer is not None:
        # The pointer is foreign bytes in the live file, so it gets a key of its
        # own instead of being smuggled into the block walk.
        manifest["pointer"] = {
            "line": pointer,
            "offset": plan.pointer_offset,
            "sha256": sha256_bytes(pointer.encode("utf-8") + b"\n"),
            "archive": plan.archive_rel,
            "blocks": len(plan.moved_blocks),
            "bytes": plan.moved_bytes,
        }
    return manifest


def assemble(
    manifest: Dict[str, Any], live_data: bytes, archive_data: bytes
) -> Tuple[bytes, List[str]]:
    """THE ONE REASSEMBLY: one ordered walk over ``manifest["blocks"]``.

    Each block is taken from the file its ``destination`` names (``live`` or
    ``archive``), in original index order, exactly once. The reassembly order
    exists in this function and nowhere else, which is the point: :func:`reprove`
    (post-write and ``--verify``, on bytes read from disk today) and
    :func:`preflight_problems` (the in-memory guard before any write) both call
    this walk, so the guard and the prover cannot disagree about the order -- a
    guard that disagrees with the prover is not a guard.

    A ``pointer`` record in the manifest (the one line ``--apply`` leaves in the
    live file) is verified against its own byte offset and sha256 and then stepped
    over. It is foreign bytes, never a block, so the walk below is unchanged.

    Returns ``(reassembled, problems)``. Empty ``problems`` means the two files
    reassemble byte-exactly to the original the manifest recorded.
    """
    problems: List[str] = []
    preamble_length = int(manifest["preamble_length"])

    # The pointer line is the one foreign byte string in the live file. It is
    # checked here by its own recorded offset and sha256 and then stepped over;
    # the ordered walk below is unchanged, it just starts after the pointer.
    pointer = manifest.get("pointer")
    pointer_span = 0
    pointer_offset = preamble_length
    if pointer:
        pointer_offset = int(pointer["offset"])
        expected = (str(pointer["line"]) + "\n").encode("utf-8")
        pointer_span = len(expected)
        if pointer_offset < 0 or pointer_offset > preamble_length:
            problems.append(
                f"pointer offset {pointer_offset} is outside the "
                f"{preamble_length} B preamble"
            )
            pointer_span, pointer_offset = 0, preamble_length
        elif len(live_data) < pointer_offset + pointer_span:
            problems.append("pointer line is missing: the live file ends before it")
            pointer_span, pointer_offset = 0, preamble_length
        else:
            found = live_data[pointer_offset : pointer_offset + pointer_span]
            if found != expected:
                problems.append(
                    f"pointer line differs from the manifest at byte offset "
                    f"{pointer_offset} (expected sha256 "
                    f"{sha256_bytes(expected)[:12]}, found "
                    f"{sha256_bytes(found)[:12]})"
                )
            elif sha256_bytes(found) != pointer["sha256"]:
                problems.append("pointer line sha256 does not match the manifest")
    tail_length = preamble_length - pointer_offset
    head_end = pointer_offset + pointer_span + tail_length
    if len(live_data) < head_end:
        return b"", problems + [
            f"live file is {len(live_data)} B but the manifest records a "
            f"{preamble_length} B preamble"
            + (" plus a pointer line" if pointer_span else "")
        ]
    preamble = (
        live_data[:pointer_offset]
        + live_data[pointer_offset + pointer_span : head_end]
    )
    if sha256_bytes(preamble) != manifest["preamble_sha256"]:
        problems.append("preamble sha256 does not match the manifest")

    live_index = head_end
    archive_index = 0
    parts: List[bytes] = [preamble]
    for block in manifest["blocks"]:
        length = int(block["length"])
        index = int(block["index"])
        source = block["destination"]
        if source == "archive":
            chunk = archive_data[archive_index : archive_index + length]
            archive_index += length
        elif source == "live":
            chunk = live_data[live_index : live_index + length]
            live_index += length
        else:
            problems.append(
                f"block {index} has unknown destination {source!r} "
                "(expected 'live' or 'archive')"
            )
            continue
        if len(chunk) != length:
            problems.append(
                f"block {index} ({source}) is short: expected {length} B, "
                f"found {len(chunk)} B"
            )
        if sha256_bytes(chunk) != block["sha256"]:
            problems.append(f"block {index} ({source}) content sha256 mismatch")
        parts.append(chunk)

    if live_index != len(live_data):
        problems.append(
            f"live file has {len(live_data) - live_index} trailing byte(s) "
            "beyond its blocks"
        )
    if archive_index != len(archive_data):
        problems.append(
            f"archive has {len(archive_data) - archive_index} byte(s) beyond the "
            "moved blocks (the archive must be a pure concatenation)"
        )
    reassembled = b"".join(parts)
    if sha256_bytes(reassembled) != manifest["original_sha256"]:
        problems.append(
            "reassembly is not byte-exact: reassembled sha256 "
            f"{sha256_bytes(reassembled)[:12]} "
            f"!= original {manifest['original_sha256'][:12]} "
            f"({len(reassembled)} B vs {manifest['original_bytes']} B)"
        )
    return reassembled, problems


def reprove(manifest: Dict[str, Any], live_data: bytes, archive_data: bytes) -> List[str]:
    """Prove ``live + archive == original`` from the manifest and two byte strings.

    A thin wrapper over :func:`assemble` -- the same walk the preflight guard uses,
    so the verdict here and the verdict there cannot drift apart. ``--apply`` runs
    it on freshly re-read files, the dry run on in-memory bytes, ``--verify`` on
    files read today. Returns a list of problems (empty means byte-exact).
    """
    _reassembled, problems = assemble(manifest, live_data, archive_data)
    return problems


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------


def admission_advisory(moved_bytes: int) -> Optional[str]:
    """One advisory line for an archive above the admission limit, else ``None``.

    The archive is a NEW file, so ``KB_MAX_NEW_FILE_BYTES`` governs it; nothing
    here refuses the split, it only names the number and the remedy.
    """
    if moved_bytes <= KB_MAX_NEW_FILE_BYTES:
        return None
    return (
        f"  ADVISORY        : the archive is a NEW file of {moved_bytes} B, above "
        f"the {KB_MAX_NEW_FILE_BYTES} B KB_MAX_NEW_FILE_BYTES admission limit; it "
        "will need its own split or an explicit exemption"
    )


def print_admission_advisory(plan: Plan) -> None:
    """Print :func:`admission_advisory`'s line once, in either mode."""
    line = admission_advisory(plan.moved_bytes)
    if line is not None:
        print(line)


def print_plan(plan: Plan, manifest: Dict[str, Any], problems: List[str]) -> None:
    """Print the plan and the simulated proof (dry-run output)."""
    print(f"kb_split_md {TOOL_VERSION} -- DRY RUN (nothing will be written)")
    print(f"  splitter        : {SPLITTER_ORIGIN}")
    print(f"  target          : {plan.target} ({plan.original_bytes} B, sha256 "
          f"{plan.original_sha[:16]}...)")
    print(f"  budget          : {plan.target_bytes} B (--target-bytes)")
    print(f"  blocks          : {len(plan.blocks)} `## ` blocks, preamble "
          f"{plan.preamble_bytes} B (sha256 {plan.preamble_sha[:16]}...)")
    print(f"  boundary        : first kept block = block {plan.split_index} "
          f"of {len(plan.blocks)}")
    print(f"  KEEP (live)     : {len(plan.kept_blocks)} block(s), "
          f"{plan.kept_bytes} B -> live file {plan.live_bytes} B")
    print(f"  MOVE (archive)  : {len(plan.moved_blocks)} block(s), "
          f"{plan.moved_bytes} B")
    print(f"  first kept      : {plan.boundary_heading[:88]}")
    if plan.moved_blocks:
        print(f"  last moved      : {plan.last_moved_heading[:88]}")
    print(f"  archive output  : {plan.archive_path}")
    print(f"  manifest output : {plan.manifest_path}")
    print(f"  backup (--apply): {plan.backup_path}")
    if plan.pointer_line:
        print(f"  pointer line    : {plan.pointer_line}")
    else:
        print("  pointer line    : none (no block is being relocated)")
    print(f"  fence balanced  : live={fence_balanced(plan.live_text)} "
          f"archive={fence_balanced(plan.moved_text)}")
    simulated = reprove(
        manifest, plan.live_text.encode("utf-8"), plan.moved_text.encode("utf-8")
    )
    if problems:
        for problem in problems:
            print(f"  GUARD FAIL      : {problem}")
    if simulated:
        for problem in simulated:
            print(f"  PROOF FAIL      : {problem}")
        print("  SIMULATED PROOF : FAIL")
    else:
        print(f"  SIMULATED PROOF : PASS (live + archive reassemble to "
              f"{plan.original_bytes} B, sha256 {plan.original_sha[:16]}...)")
    print_admission_advisory(plan)
    print("  files written   : none (dry run)")


def plan_guards(plan: Plan) -> List[str]:
    """Plan-level guards: properties of the PLAN itself. No bytes are compared."""
    problems: List[str] = []
    if not plan.moved_blocks:
        problems.append("moved == 0 (nothing to move)")
    if not plan.kept_blocks:
        problems.append(
            f"kept == 0 (preamble {plan.preamble_bytes} B + the newest block does "
            f"not fit in --target-bytes {plan.target_bytes}; refusing to split "
            "mid-block and refusing to leave a clobbered live file)"
        )
    if not fence_balanced(plan.live_text):
        problems.append("post-split live file has an unbalanced ``` fence")
    if not has_h2(plan.live_text):
        problems.append("post-split live file contains no `## ` block")
    return problems


def preflight_problems(
    plan: Plan, manifest: Optional[Dict[str, Any]] = None
) -> List[str]:
    """In-memory guards that must all pass before ``--apply`` may write.

    Deliberately NOT a second implementation of the invariant: the reassembly
    check is exactly ``assemble(build_manifest(plan), live, archive)``, the walk
    :func:`reprove` performs on the files once they are on disk. So this function
    is ``plan_guards(plan) + reprove(...)`` by construction and the two can never
    drift apart again (they did once: the guard had the order inverted and refused
    every real split while the prover passed).

    *manifest* is an override so a test can feed a deliberately corrupted manifest
    through the same path the guard uses.
    """
    problems = plan_guards(plan)
    manifest = build_manifest(plan) if manifest is None else manifest
    _reassembled, proof_problems = assemble(
        manifest, plan.live_text.encode("utf-8"), plan.moved_text.encode("utf-8")
    )
    problems.extend(proof_problems)
    return problems


# ---------------------------------------------------------------------------
# Modes
# ---------------------------------------------------------------------------


def apply_plan(plan: Plan) -> int:
    """Backup, write archive, write live, re-read, re-prove, write manifest."""
    problems = preflight_problems(plan)
    if problems:
        for problem in problems:
            print(f"REFUSED: {problem}", file=sys.stderr)
        print("REFUSED: nothing was written.", file=sys.stderr)
        return EXIT_REFUSED

    for path, label in (
        (plan.archive_path, "archive"),
        (plan.manifest_path, "manifest"),
        (plan.backup_path, "backup"),
    ):
        if path.exists():
            print(
                f"REFUSED: the {label} already exists ({path}); refusing to "
                "overwrite. Nothing was written. Use --suffix N to choose a "
                "different name deliberately.",
                file=sys.stderr,
            )
            return EXIT_REFUSED

    manifest = build_manifest(plan)

    plan.backup_path.parent.mkdir(parents=True, exist_ok=True)
    plan.backup_path.write_bytes(plan.original)
    _kb_atomic_write(plan.archive_path, plan.moved_text)
    _kb_atomic_write(plan.target, plan.live_text)

    # Re-read from disk: the proof must be about what is on the filesystem, not
    # about what we believe we wrote.
    live_data = plan.target.read_bytes()
    archive_data = plan.archive_path.read_bytes()
    problems = reprove(manifest, live_data, archive_data)
    if plan.backup_path.read_bytes() != plan.original:
        problems.append("backup on disk does not match the original bytes")
    if problems:
        for problem in problems:
            print(f"PROOF FAIL: {problem}", file=sys.stderr)
        print(
            "PROOF FAILED after writing. The backup at "
            f"{plan.backup_path} holds the untouched original; the manifest was "
            "NOT written, so nothing claims this split succeeded.",
            file=sys.stderr,
        )
        return EXIT_PROOF_FAILED

    _kb_atomic_write(
        plan.manifest_path, json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
    )
    print(f"APPLIED: moved {len(plan.moved_blocks)} block(s) / {plan.moved_bytes} B")
    print(f"  archive  : {plan.archive_path} ({len(archive_data)} B)")
    print(f"  live     : {plan.target} ({len(live_data)} B, budget "
          f"{plan.target_bytes} B)")
    print(f"  backup   : {plan.backup_path}")
    print(f"  manifest : {plan.manifest_path}")
    if plan.pointer_line:
        print(f"  pointer  : {plan.pointer_line}")
        print(f"  pointer at byte offset {plan.pointer_offset} of the live file")
    print_admission_advisory(plan)
    print(f"PROOF: PASS (re-read from disk; live + archive == original "
          f"{manifest['original_bytes']} B, sha256 {plan.original_sha[:16]}...)")
    return EXIT_OK


def verify_manifest(manifest_path: Path) -> int:
    """Re-prove a past split from its manifest. Writes nothing."""
    if not manifest_path.is_file():
        print(f"REFUSED: manifest not found: {manifest_path}", file=sys.stderr)
        return EXIT_REFUSED
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"REFUSED: cannot read manifest {manifest_path}: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    try:
        kb_root = derive_kb_root(manifest_path)
    except KbSplitError:
        kb_root = Path(manifest.get("kb_root", ""))
    target = kb_root / manifest["target"]
    archive = manifest_path.with_name(
        manifest_path.name[: -len(MANIFEST_SUFFIX)] + ".md"
    )
    if not archive.is_file():
        print(f"PROOF FAIL: archive not found: {archive}", file=sys.stderr)
        return EXIT_PROOF_FAILED
    if not target.is_file():
        print(f"PROOF FAIL: target not found: {target}", file=sys.stderr)
        return EXIT_PROOF_FAILED

    problems = reprove(manifest, target.read_bytes(), archive.read_bytes())
    if problems:
        for problem in problems:
            print(f"PROOF FAIL: {problem}", file=sys.stderr)
        return EXIT_PROOF_FAILED
    print(f"PROOF: PASS ({target} + {archive.name} reassemble to "
          f"{manifest['original_bytes']} B, sha256 "
          f"{manifest['original_sha256'][:16]}...)")
    print(f"  split on {manifest.get('created_at', '?')} by "
          f"{manifest.get('tool', '?')} {manifest.get('version', '?')}; "
          f"{manifest.get('moved_blocks', '?')} block(s) / "
          f"{manifest.get('moved_bytes', '?')} B archived")
    pointer = manifest.get("pointer")
    if pointer:
        print(f"  pointer on {pointer.get('archive', '?')}: "
              f"{pointer.get('blocks', '?')} block(s) / "
              f"{pointer.get('bytes', '?')} B, line at byte offset "
              f"{pointer.get('offset', '?')} (sha256 "
              f"{str(pointer.get('sha256', '?'))[:16]}...)")
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kb_split_md.py",
        description=(
            "Split an oversized KB markdown file at `## ` block boundaries: keep "
            "the newest blocks live, move the older prefix into "
            ".thoughtmachine/knowledge/_archive/ with a proof-carrying manifest. "
            "DEFAULT IS A DRY RUN."
        ),
    )
    parser.add_argument(
        "target",
        nargs="?",
        help="markdown file inside <repo>/.thoughtmachine/knowledge/ (e.g. "
        ".thoughtmachine/knowledge/personal/lessons_learned.md)",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="actually write the backup, archive, live file and manifest "
        "(default: dry run, writes nothing)",
    )
    parser.add_argument(
        "--verify",
        metavar="MANIFEST",
        default=None,
        help="re-prove a past split from its manifest; writes nothing",
    )
    parser.add_argument(
        "--target-bytes",
        type=int,
        default=DEFAULT_TARGET_BYTES,
        help=f"byte budget for the post-split live file (default "
        f"{DEFAULT_TARGET_BYTES}: a deliberate chunk size for the live file, "
        "not the new-file admission limit, which bounds the archive)",
    )
    parser.add_argument(
        "--suffix",
        type=int,
        default=None,
        help="deliberate disambiguator for the archive/manifest/backup names "
        "when a same-dated split already exists",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.verify:
        if args.target:
            parser.error("--verify takes no positional target")
        return verify_manifest(Path(args.verify))
    if not args.target:
        parser.error("a target markdown file is required (or --verify MANIFEST)")

    try:
        plan = compute_plan(
            Path(args.target), target_bytes=args.target_bytes, suffix=args.suffix
        )
    except KbSplitError as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return EXIT_REFUSED

    if plan.original_bytes <= plan.target_bytes:
        print(
            f"NO-OP: {plan.target} is {plan.original_bytes} B, already within "
            f"--target-bytes {plan.target_bytes}; nothing to move. Nothing "
            "written."
        )
        return EXIT_OK
    if not plan.blocks:
        print(
            f"REFUSED: {plan.target} is {plan.original_bytes} B but has no `## ` "
            "block boundary; refusing to split mid-block. Nothing written.",
            file=sys.stderr,
        )
        return EXIT_REFUSED
    if not plan.kept_blocks:
        smallest = minimum_split_target(
            plan.blocks, plan.preamble_bytes, plan.archive_rel
        )
        pointer_span = _pointer_span_for(
            plan.blocks, len(plan.blocks) - 1, plan.archive_rel
        )
        print(
            f"REFUSED: target_too_small: --target-bytes {plan.target_bytes} is "
            f"smaller than the preamble ({plan.preamble_bytes} B) plus the "
            f"pointer line ({pointer_span} B) plus the newest `## ` block "
            f"({byte_len(plan.blocks[-1][1])} B); refusing to split mid-block or "
            f"to empty the live file. The smallest --target-bytes that would "
            f"split this file is {smallest} B. Nothing written.",
            file=sys.stderr,
        )
        return EXIT_REFUSED

    if not args.apply:
        manifest = build_manifest(plan)
        problems = preflight_problems(plan)
        print_plan(plan, manifest, problems)
        simulated = reprove(
            manifest, plan.live_text.encode("utf-8"), plan.moved_text.encode("utf-8")
        )
        if simulated:
            return EXIT_PROOF_FAILED
        return EXIT_REFUSED if problems else EXIT_OK

    return apply_plan(plan)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
