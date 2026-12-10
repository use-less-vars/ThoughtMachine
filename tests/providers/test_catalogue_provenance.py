"""Guards for ``llm_providers/catalogue_provenance.py``.

The pin beside ``data/model_catalogue.json`` is the only thing that makes a
truncated or hand-edited snapshot fail loudly, so these tests are about the
rule the module is written to: **a pin that cannot be read is not a pin that
passes.**  A missing, malformed or half-written provenance block must yield
``None`` (no pin), and ``verify`` must then report ``ok=False`` with its reason
-- never a pass by default.  A *weaker* pin (short hash, uppercase hash, a hash
with no byte count, a boolean byte count) is treated as no pin at all.

``tests/test_model_catalogue.py`` already pins the committed provenance file
against the committed snapshot, so nothing here duplicates that check.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from llm_providers.catalogue_provenance import (
    PROVENANCE_PATH,
    ProvenanceReport,
    SnapshotPin,
    load_pin,
    parse_provenance,
    verify,
)
from llm_providers.model_catalogue import CATALOGUE_PATH

#: A well-formed lowercase SHA-256, reused by the fake documents below.
SHA_A = "a" * 64
SHA_B = "b" * 64


def _document(**overrides: object) -> dict:
    """A minimal, usable provenance document (snapshot pin only)."""
    document: dict = {
        "snapshot": {
            "path": "data/model_catalogue.json",
            "bytes": 1711977,
            "sha256": SHA_A,
            "schema_version": 2,
        }
    }
    document.update(overrides)
    return document


# ---------------------------------------------------------------------------
# parse_provenance: what counts as a pin.
# ---------------------------------------------------------------------------


def test_a_complete_snapshot_block_is_a_pin() -> None:
    pin = parse_provenance(_document())

    assert pin == SnapshotPin(
        path="data/model_catalogue.json",
        sha256=SHA_A,
        bytes=1711977,
        schema_version=2,
        upstream_sha256=None,
        upstream_bytes=None,
    )


def test_an_upstream_payload_block_is_carried_through() -> None:
    pin = parse_provenance(
        _document(upstream_payload={"bytes": 6905277, "sha256": SHA_B})
    )

    assert pin is not None
    assert pin.upstream_sha256 == SHA_B
    assert pin.upstream_bytes == 6905277


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param(None, id="none"),
        pytest.param([], id="list"),
        pytest.param("{}", id="string"),
        pytest.param({}, id="no-snapshot-key"),
        pytest.param({"snapshot": "nope"}, id="snapshot-not-an-object"),
        pytest.param({"snapshot": {"bytes": 1}}, id="hash-missing"),
        pytest.param({"snapshot": {"sha256": SHA_A}}, id="bytes-missing"),
        pytest.param({"snapshot": {"sha256": "abc", "bytes": 1}}, id="hash-too-short"),
        pytest.param({"snapshot": {"sha256": SHA_A.upper(), "bytes": 1}}, id="hash-uppercase"),
        pytest.param({"snapshot": {"sha256": SHA_A + "a", "bytes": 1}}, id="hash-too-long"),
        pytest.param({"snapshot": {"sha256": SHA_A, "bytes": 0}}, id="bytes-zero"),
        pytest.param({"snapshot": {"sha256": SHA_A, "bytes": -5}}, id="bytes-negative"),
        pytest.param({"snapshot": {"sha256": SHA_A, "bytes": True}}, id="bytes-bool"),
        pytest.param({"snapshot": {"sha256": SHA_A, "bytes": "1711977"}}, id="bytes-string"),
        pytest.param({"snapshot": {"sha256": SHA_A, "bytes": 1.5}}, id="bytes-float"),
        pytest.param(
            {"snapshot": {"sha256": SHA_A, "bytes": 1}, "upstream_payload": "nope"},
            id="upstream-not-an-object",
        ),
        pytest.param(
            {"snapshot": {"sha256": SHA_A, "bytes": 1}, "upstream_payload": {"bytes": 5}},
            id="upstream-hash-missing",
        ),
        pytest.param(
            {
                "snapshot": {"sha256": SHA_A, "bytes": 1},
                "upstream_payload": {"bytes": 0, "sha256": SHA_B},
            },
            id="upstream-bytes-zero",
        ),
    ],
)
def test_a_document_without_a_usable_pin_is_no_pin(raw: object) -> None:
    assert parse_provenance(raw) is None


def test_an_unstated_schema_version_is_none_not_a_guess() -> None:
    pin = parse_provenance({"snapshot": {"sha256": SHA_A, "bytes": 7}})

    assert pin is not None
    assert pin.schema_version is None
    assert pin.path is None
    assert pin.upstream_sha256 is None
    assert pin.upstream_bytes is None


def test_load_pin_never_raises_on_a_missing_file(tmp_path) -> None:
    assert load_pin(tmp_path / "does-not-exist.json") is None


def test_load_pin_never_raises_on_invalid_json(tmp_path) -> None:
    broken = tmp_path / "provenance.json"
    broken.write_text("{not json", encoding="utf-8")

    assert load_pin(broken) is None


def test_load_pin_reads_a_written_document(tmp_path) -> None:
    written = tmp_path / "provenance.json"
    written.write_text(json.dumps(_document()), encoding="utf-8")

    pin = load_pin(written)

    assert pin is not None
    assert pin.sha256 == SHA_A


# ---------------------------------------------------------------------------
# verify: ok / drift / no pin.
# ---------------------------------------------------------------------------


def _report_for(payload: bytes, pin: SnapshotPin | None) -> ProvenanceReport:
    return verify(payload, pin)


def test_verify_matches_bytes_against_the_pin() -> None:
    payload = b'{"vendors": {}}'
    pin = SnapshotPin(
        path="data/model_catalogue.json",
        sha256=hashlib.sha256(payload).hexdigest(),
        bytes=len(payload),
        schema_version=2,
        upstream_sha256=SHA_B,
        upstream_bytes=6905277,
    )

    report = _report_for(payload, pin)

    assert report.ok is True
    assert report.problems == ()
    assert report.expected_sha256 == report.actual_sha256
    assert report.expected_bytes == report.actual_bytes == len(payload)
    assert report.upstream_sha256 == SHA_B
    assert "matches its pin" in report.message


def test_verify_reports_drift_and_names_both_hashes() -> None:
    payload = b'{"vendors": {}}'
    actual = hashlib.sha256(payload).hexdigest()
    pin = SnapshotPin(
        path="data/model_catalogue.json",
        sha256=SHA_A,
        bytes=len(payload) + 1,
        schema_version=2,
        upstream_sha256=None,
        upstream_bytes=None,
    )

    report = _report_for(payload, pin)

    assert report.ok is False
    assert len(report.problems) == 2
    assert report.problems[0] == f"sha256 mismatch: pin says {SHA_A}, snapshot is {actual}"
    assert report.problems[1] == (
        f"byte length mismatch: pin says {len(payload) + 1}, snapshot is {len(payload)}"
    )
    assert SHA_A in report.message
    assert actual in report.message
    assert "drift" in report.message


def test_verify_without_a_pin_fails_instead_of_passing() -> None:
    payload = b'{"vendors": {}}'
    actual = hashlib.sha256(payload).hexdigest()

    report = _report_for(payload, None)

    assert report.ok is False
    assert report.expected_sha256 is None
    assert report.expected_bytes is None
    assert report.actual_sha256 == actual
    assert report.actual_bytes == len(payload)
    assert report.problems == (
        "no usable provenance pin (missing, unreadable or malformed)",
    )
    assert "no pin" in report.message
    assert actual in report.message


# ---------------------------------------------------------------------------
# The real repository.
# ---------------------------------------------------------------------------


def test_real_provenance_file_yields_a_pin() -> None:
    pin = load_pin()

    assert pin is not None
    assert PROVENANCE_PATH.is_file()
    assert pin.bytes == CATALOGUE_PATH.stat().st_size
    assert pin.path is None or pin.path.endswith("model_catalogue.json")


def test_real_snapshot_verifies_against_its_pin() -> None:
    pin = load_pin()

    assert pin is not None
    report = verify(CATALOGUE_PATH.read_bytes(), pin)

    assert report.ok is True, report.message
    assert report.problems == ()
