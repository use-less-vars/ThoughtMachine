#!/usr/bin/env python3
"""Verify the vendored model catalogue snapshot against its recorded pin.

``data/model_catalogue.json`` is read by ``llm_providers/model_catalogue.py``,
which degrades to "unknown" instead of raising when the snapshot is missing,
unreadable or the wrong shape -- so a truncated, hand-edited or
half-regenerated snapshot would not fail anything by itself.  The companion
file ``data/MODEL_CATALOGUE_PROVENANCE.json`` records the SHA-256 and byte
length the snapshot must have; this script compares the two and says so.

The check is offline: it hashes the committed bytes and compares them with the
pin already in the repository.  It never fetches models.dev.

Usage::

    python scripts/verify_model_catalogue.py
    python scripts/verify_model_catalogue.py --snapshot data/model_catalogue.json \\
        --provenance data/MODEL_CATALOGUE_PROVENANCE.json

Exit codes: 0 the snapshot matches its pin, 1 drift or an unreadable
snapshot/provenance file, 2 usage error (argparse).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

#: Run from a source checkout: make ``llm_providers`` importable without an install.
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from llm_providers.catalogue_provenance import (  # noqa: E402 - after the path fix
    PROVENANCE_PATH,
    load_pin,
    verify,
)
from llm_providers.model_catalogue import CATALOGUE_PATH  # noqa: E402

#: What to do when the two files disagree.  Regenerating rewrites both.
REMEDY = (
    "remedy: regenerate the snapshot and its pin together with "
    "'python scripts/update_model_catalogue.py' and commit both files.  "
    "Do not hand-edit data/model_catalogue.json."
)


def main(argv: list[str] | None = None) -> int:
    """Print the snapshot/pin comparison; return the process exit code."""
    parser = argparse.ArgumentParser(
        description=(
            "Verify data/model_catalogue.json against the SHA-256 pin in "
            "data/MODEL_CATALOGUE_PROVENANCE.json.  No network access."
        )
    )
    parser.add_argument(
        "--snapshot",
        type=Path,
        default=CATALOGUE_PATH,
        help="snapshot to check (default: the committed data/model_catalogue.json)",
    )
    parser.add_argument(
        "--provenance",
        type=Path,
        default=PROVENANCE_PATH,
        help="provenance file carrying the pin (default: the committed one)",
    )
    args = parser.parse_args(argv)

    print(f"snapshot: {args.snapshot}")
    print(f"provenance: {args.provenance}")

    try:
        snapshot_bytes = args.snapshot.read_bytes()
    except OSError as exc:
        print(f"snapshot unreadable: {exc}")
        print("RESULT: FAIL")
        print(REMEDY)
        return 1

    pin = load_pin(args.provenance)
    if pin is None:
        print("pin: none (missing, unreadable or malformed)")
    else:
        print(f"pin: schema_version={pin.schema_version} path={pin.path}")
        print(f"pin snapshot: {pin.bytes} bytes, sha256 {pin.sha256}")
        if pin.upstream_sha256 is not None:
            print(
                f"pin upstream payload: {pin.upstream_bytes} bytes, "
                f"sha256 {pin.upstream_sha256}"
            )

    report = verify(snapshot_bytes, pin)
    print(f"actual: {report.actual_bytes} bytes, sha256 {report.actual_sha256}")
    print(report.message)
    for problem in report.problems:
        print(f"  problem: {problem}")
    if report.ok:
        print("RESULT: OK")
        return 0
    print("RESULT: FAIL")
    print(REMEDY)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
