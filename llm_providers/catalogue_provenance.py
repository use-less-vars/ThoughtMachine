"""
Check the vendored model catalogue snapshot against the pin recorded beside it.

Why this file exists
--------------------
``data/model_catalogue.json`` is committed data: 1.7 MB of models.dev facts
that every price, context-window and capability answer is built from.  The
loader (``llm_providers/model_catalogue.py``) degrades to "unknown" instead of
raising when the snapshot is missing or unreadable, on purpose -- which means
a truncated, hand-edited or half-regenerated snapshot would not fail anything
by itself.

``data/MODEL_CATALOGUE_PROVENANCE.json`` is written by
``scripts/update_model_catalogue.py`` alongside the snapshot and records the
SHA-256 and byte length of the snapshot it produced, plus the identity of the
upstream payload it was generated from.  This module reads that pin and
compares the committed bytes with it, so drift becomes a stated failure
instead of a silent one.  ``scripts/verify_model_catalogue.py`` is the thin
CLI over it (and the CI step).

The rule this module is written to
----------------------------------
**A pin that cannot be read is not a pin that passes.**  A missing, unreadable
or malformed provenance file yields ``None`` from :func:`parse_provenance` /
:func:`load_pin`, and :func:`verify` reports ``ok=False`` with the reason --
never a pass by default.  A partly-filled block (a hash with no byte count, a
byte count that is not a positive integer, an uppercase or short hash) is
treated as *no pin*, not as a weaker one.

Design rules
------------
* Frozen dataclasses, stdlib only.
* No network.  The upstream hash is only ever compared with what the
  provenance file already recorded; nothing here fetches models.dev.
* Nothing raises to the caller: :func:`load_pin` swallows I/O and JSON errors,
  and :func:`verify` works on the bytes it is handed.

Typical use::

    from llm_providers.catalogue_provenance import load_pin, verify
    from llm_providers.model_catalogue import CATALOGUE_PATH

    report = verify(CATALOGUE_PATH.read_bytes(), load_pin())
    if not report.ok:
        raise SystemExit(report.message)
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from llm_providers.model_catalogue import CATALOGUE_PATH

__all__ = [
    "PROVENANCE_PATH",
    "ProvenanceReport",
    "SnapshotPin",
    "load_pin",
    "parse_provenance",
    "verify",
]

#: Provenance file written beside the snapshot by scripts/update_model_catalogue.py.
PROVENANCE_PATH = CATALOGUE_PATH.parent / "MODEL_CATALOGUE_PROVENANCE.json"

#: A SHA-256 as the update script writes it: lowercase hex, exactly 64 chars.
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class SnapshotPin:
    """What the provenance file says the snapshot must be.

    ``upstream_sha256``/``upstream_bytes`` are ``None`` when the provenance
    file carries no ``upstream_payload`` block; they are informational only --
    the payload itself is not vendored, so nothing here can re-hash it.
    """

    #: Snapshot path as recorded upstream (``data/model_catalogue.json``).
    path: str | None
    #: SHA-256 the snapshot must have.
    sha256: str
    #: Byte length the snapshot must have.
    bytes: int
    #: Snapshot schema version the pin was written for; None when unstated.
    schema_version: int | None
    #: SHA-256 of the upstream payload the snapshot was generated from.
    upstream_sha256: str | None
    #: Byte length of that upstream payload.
    upstream_bytes: int | None


@dataclass(frozen=True)
class ProvenanceReport:
    """Verdict of one snapshot-vs-pin comparison."""

    #: True only when a usable pin was compared and both values matched.
    ok: bool
    #: Pinned SHA-256; None when there was no usable pin.
    expected_sha256: str | None
    #: SHA-256 of the bytes that were actually hashed.
    actual_sha256: str
    #: Pinned byte length; None when there was no usable pin.
    expected_bytes: int | None
    #: Byte length of the bytes that were actually hashed.
    actual_bytes: int
    #: Upstream payload SHA-256 carried by the pin, for the report.
    upstream_sha256: str | None
    #: Every reason the comparison failed, in the order they were found.
    problems: tuple[str, ...]

    @property
    def message(self) -> str:
        """One line naming both hashes, so the verdict is checkable by eye."""
        if self.ok:
            return (
                f"snapshot matches its pin: {self.actual_bytes} bytes, "
                f"sha256 {self.actual_sha256}"
            )
        if self.expected_sha256 is None:
            return (
                f"no pin to compare against: snapshot is {self.actual_bytes} "
                f"bytes, sha256 {self.actual_sha256}"
            )
        return (
            f"snapshot drift: pin says sha256 {self.expected_sha256} "
            f"({self.expected_bytes} bytes), snapshot is "
            f"{self.actual_sha256} ({self.actual_bytes} bytes)"
        )


def _hex64(value: object) -> str | None:
    """*value* when it is a lowercase 64-char hex SHA-256, else None."""
    return value if isinstance(value, str) and _HEX64_RE.match(value) else None


def _positive_int(value: object) -> int | None:
    """*value* when it is a positive int (bools excluded), else None."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def parse_provenance(raw: object) -> SnapshotPin | None:
    """The pin carried by a parsed provenance document, or None.

    None means "no usable pin": not an object, no ``snapshot`` block, or a
    block whose ``sha256``/``bytes`` are not a lowercase hex SHA-256 and a
    positive integer.  When the document carries an ``upstream_payload``
    block, that block must be usable too -- a half-written provenance file is
    not a pin.
    """
    if not isinstance(raw, dict):
        return None
    snapshot = raw.get("snapshot")
    if not isinstance(snapshot, dict):
        return None
    sha256 = _hex64(snapshot.get("sha256"))
    size = _positive_int(snapshot.get("bytes"))
    if sha256 is None or size is None:
        return None
    upstream_sha256 = None
    upstream_bytes = None
    if "upstream_payload" in raw:
        upstream = raw.get("upstream_payload")
        if not isinstance(upstream, dict):
            return None
        upstream_sha256 = _hex64(upstream.get("sha256"))
        upstream_bytes = _positive_int(upstream.get("bytes"))
        if upstream_sha256 is None or upstream_bytes is None:
            return None
    path = snapshot.get("path")
    schema_version = snapshot.get("schema_version")
    return SnapshotPin(
        path=path if isinstance(path, str) and path else None,
        sha256=sha256,
        bytes=size,
        schema_version=(
            schema_version
            if isinstance(schema_version, int) and not isinstance(schema_version, bool)
            else None
        ),
        upstream_sha256=upstream_sha256,
        upstream_bytes=upstream_bytes,
    )


def load_pin(path: Path = PROVENANCE_PATH) -> SnapshotPin | None:
    """Read the provenance file at *path*; None when it yields no usable pin."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return parse_provenance(raw)


def verify(snapshot_bytes: bytes, pin: SnapshotPin | None) -> ProvenanceReport:
    """Compare *snapshot_bytes* with *pin* and report honestly.

    No pin at all is a failure with its reason recorded, not a pass: an
    unverifiable snapshot is exactly the state this check exists to surface.
    """
    actual_sha256 = hashlib.sha256(snapshot_bytes).hexdigest()
    actual_bytes = len(snapshot_bytes)
    if pin is None:
        return ProvenanceReport(
            ok=False,
            expected_sha256=None,
            actual_sha256=actual_sha256,
            expected_bytes=None,
            actual_bytes=actual_bytes,
            upstream_sha256=None,
            problems=(
                "no usable provenance pin (missing, unreadable or malformed)",
            ),
        )
    problems: list[str] = []
    if pin.sha256 != actual_sha256:
        problems.append(
            f"sha256 mismatch: pin says {pin.sha256}, snapshot is {actual_sha256}"
        )
    if pin.bytes != actual_bytes:
        problems.append(
            f"byte length mismatch: pin says {pin.bytes}, snapshot is {actual_bytes}"
        )
    return ProvenanceReport(
        ok=not problems,
        expected_sha256=pin.sha256,
        actual_sha256=actual_sha256,
        expected_bytes=pin.bytes,
        actual_bytes=actual_bytes,
        upstream_sha256=pin.upstream_sha256,
        problems=tuple(problems),
    )
