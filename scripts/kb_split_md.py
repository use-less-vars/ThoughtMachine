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

    ``--target-bytes`` defaults to 65536 because that is the value of
    ``KB_MAX_NEW_FILE_BYTES`` (``tools/kb_size_ratchet.py``), the admission limit
    for a NEW file in the size ratchet, so a split lands inside it. Note the
    provenance: ``tools/kb_size_ratchet.py`` is not on this branch at the time of
    writing (it exists on the ``kb-size-ratchet`` and ``fix-git-read``
    worktrees, where it is 65536). The number is what matters; the import is not
    made, so this CLI does not depend on a module that may be absent.

OUTPUTS
    * Archive: ``<kb_root>/_archive/<rel_dir>/<stem>_<YYYY-MM-DD>.md`` containing
      EXACTLY the moved blocks concatenated in original order and NOTHING else --
      no header, no title, no commentary. That purity is the point: the
      reassembly proof stays a pure concatenation and nothing on this path may
      add a byte that the proof would then have to explain.
    * Manifest: ``<same dir>/<stem>_<YYYY-MM-DD>.manifest.json`` -- the durable
      proof artifact: target path, original bytes + sha256, preamble length +
      sha256, per-block {index, offset, length, sha256, heading, destination},
      plus created_at, tool name/version, splitter origin and the byte budget.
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
    did not actually shrink. Re-recording the whole baseline is NOT an
    acceptable substitute: ``record`` rebuilds every ceiling at once, so it
    re-stamps entries this split never measured and moves the baseline's
    timestamp, and the baseline diff stops being the list of files that changed.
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
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

TOOL_NAME = "kb_split_md"
TOOL_VERSION = "1.0.0"

#: Default byte budget for the post-split live file. See the module docstring for
#: the provenance of 65536 (``KB_MAX_NEW_FILE_BYTES``).
DEFAULT_TARGET_BYTES = 65536

MANIFEST_SUFFIX = ".manifest.json"
FENCE = "```"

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
    def live_text(self) -> str:
        return self.preamble + self.kept_text

    @property
    def live_bytes(self) -> int:
        return byte_len(self.live_text)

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

    # Walk whole blocks BACKWARDS from EOF; stop at the first block that would
    # overflow the budget. Kept blocks stay a contiguous newest suffix, so the
    # original order is preserved exactly.
    split_index = len(blocks)
    accumulated = 0
    for index in range(len(blocks) - 1, -1, -1):
        block_bytes = byte_len(blocks[index][1])
        if preamble_bytes + accumulated + block_bytes <= target_bytes:
            accumulated += block_bytes
            split_index = index
        else:
            break

    archive_path, manifest_path, backup_path = output_paths(
        target, derive_kb_root(target), date_str, suffix
    )
    return Plan(
        target=target,
        kb_root=derive_kb_root(target),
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
    return {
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

    Returns ``(reassembled, problems)``. Empty ``problems`` means the two files
    reassemble byte-exactly to the original the manifest recorded.
    """
    problems: List[str] = []
    preamble_length = int(manifest["preamble_length"])
    if len(live_data) < preamble_length:
        return b"", [
            f"live file is {len(live_data)} B but the manifest records a "
            f"{preamble_length} B preamble"
        ]
    preamble = live_data[:preamble_length]
    if sha256_bytes(preamble) != manifest["preamble_sha256"]:
        problems.append("preamble sha256 does not match the manifest")

    live_index = preamble_length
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
        f"{DEFAULT_TARGET_BYTES}, the KB_MAX_NEW_FILE_BYTES admission limit)",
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
        print(
            f"REFUSED: --target-bytes {plan.target_bytes} is smaller than the "
            f"preamble ({plan.preamble_bytes} B) plus the newest `## ` block "
            f"({byte_len(plan.blocks[-1][1])} B); refusing to split mid-block or "
            "to empty the live file. Nothing written.",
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
