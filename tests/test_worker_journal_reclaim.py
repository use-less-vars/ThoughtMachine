"""F2b: the EXPLICIT reclaim of an unownable ``inflight.json`` record.

What is pinned here
-------------------
A worker detached mid-turn leaves a ``recoverable`` record behind. Nothing in
the codebase ever reads that status as a decision input again, so the row sits
in the slot directory for the life of the slot and ``_refusal_for_existing``
refuses every later write against it. Today the only cure is deleting a file by
hand; F2b is the named, evidence-preserving cure -- ARCHIVE it, never delete it,
and REFUSE whenever death cannot be proven.

The control has one job, so the tests are about the two ways it can be wrong:

* it must NOT archive a record whose author cannot be proven dead (tests 2-6)
  -- an archive that fires when it should not is as bad as one that does not
  fire, so every test counts the archives in the directory;
* it MUST archive the one class with no consumer at all, and doing so must
  actually unblock the write gate (tests 1, 7) -- otherwise the fix is unproven;
* two archives of the same author in the same frozen UTC second must not
  collide on the fixed name (test 8, amendment 3).

The predicate is the GENERATION axis only (ruling Q1): the fence ``epoch`` is
the conversation's and is inherited by every incarnation, so it cannot tell a
live incarnation from a dead one. These tests therefore build records with an
explicit ``generation`` and never lean on the fence to prove death.

Pure filesystem tests against ``tmp_path``: no worker thread, no container, no
second process, no sleeps.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

import tools.workspace.inflight_journal as journal
from tools.workspace.command_channel import CommandFence
from tools.workspace.inflight_journal import (
    STATUS_ADOPTED,
    STATUS_CANCELLED,
    STATUS_INFLIGHT,
    STATUS_RECOVERABLE,
    InflightRecord,
    clear_inflight,
    journal_path,
    reclaim_inflight,
    write_inflight,
)

FENCE = CommandFence(session_id="sess-a", worker_name="w1", instance_id=1, epoch=3)

STAMP = "2026-01-01T00:00:00+00:00"

#: The caller's own incarnation: the successor standing here now.
GENERATION = 8

#: The dead incarnation that left the row behind.
DEAD = 7


def _record(**overrides) -> InflightRecord:
    fields = dict(
        query_id="q-1",
        query="the turn the detach threw away",
        status=STATUS_RECOVERABLE,
        attempts=0,
        requested_by="send_query",
        created_at=STAMP,
        updated_at=STAMP,
        generation=DEAD,
    )
    fields.update(overrides)
    return InflightRecord(**fields)


def _plant(tmp_path: Path, **overrides) -> bytes:
    """Write a journal record into *tmp_path* and return its bytes."""
    assert write_inflight(tmp_path, _record(**overrides), FENCE) is None
    return journal_path(tmp_path).read_bytes()


def _archives(tmp_path: Path):
    """Every archived record in the directory -- the count under test."""
    return sorted(Path(tmp_path).glob("inflight.reclaimed.*"))


def _refusal(reason, constant) -> bool:
    """*reason* says what *constant* says (the vocabulary, not the prose)."""
    return reason is not None and str(reason).startswith(constant)


# -- 1. the one that must be RED today ---------------------------------------


def test_recoverable_row_from_a_dead_incarnation_is_archived_on_request(tmp_path: Path) -> None:
    """A ``recoverable`` row from generation 7 is archived, byte for byte."""
    original = _plant(tmp_path, status=STATUS_RECOVERABLE, generation=DEAD)

    archive_path, refusal = reclaim_inflight(
        tmp_path,
        FENCE,
        generation=GENERATION,
        expected_author=DEAD,
        reason="operator reclaiming the turn a detach left behind",
    )

    assert refusal is None, refusal
    assert archive_path is not None, "no archive path returned for a dead incarnation's row"
    assert Path(archive_path).exists(), "archive_path was returned but no archive file exists"
    assert Path(archive_path).read_bytes() == original, "the archive is not a byte copy of the row"
    assert not journal_path(tmp_path).exists(), "inflight.json is still there: nothing was reclaimed"
    assert len(_archives(tmp_path)) == 1, "expected exactly one archive"


# -- 2-3. a live or newer incarnation is never reclaimed ---------------------


def test_live_record_is_never_reclaimed(tmp_path: Path) -> None:
    """Record at the caller's own generation: refused, untouched, no archive."""
    original = _plant(tmp_path, status=STATUS_RECOVERABLE, generation=GENERATION)

    archive_path, refusal = reclaim_inflight(
        tmp_path, FENCE, generation=GENERATION, reason="reclaim a live row"
    )

    assert archive_path is None, "a live incarnation's row was archived"
    assert _refusal(refusal, journal._RECLAIM_REFUSAL_NOT_OLDER), refusal
    assert journal_path(tmp_path).read_bytes() == original
    assert _archives(tmp_path) == []


def test_newer_incarnation_record_is_never_reclaimed(tmp_path: Path) -> None:
    """A NEWER incarnation's row is refused too: not-older is not only equal."""
    original = _plant(tmp_path, status=STATUS_RECOVERABLE, generation=GENERATION + 1)

    archive_path, refusal = reclaim_inflight(
        tmp_path, FENCE, generation=GENERATION, reason="reclaim a newer row"
    )

    assert archive_path is None, "a newer incarnation's row was archived"
    assert _refusal(refusal, journal._RECLAIM_REFUSAL_NOT_OLDER), refusal
    assert journal_path(tmp_path).read_bytes() == original
    assert _archives(tmp_path) == []


# -- 4. cancelled belongs to clear_inflight ---------------------------------


def test_cancelled_husk_is_refused_in_favour_of_clear(tmp_path: Path) -> None:
    """A killed job's husk is clear_inflight's business, and clear still works."""
    original = _plant(tmp_path, status=STATUS_CANCELLED, generation=DEAD)

    archive_path, refusal = reclaim_inflight(
        tmp_path, FENCE, generation=GENERATION, reason="reclaim a cancelled husk"
    )

    assert archive_path is None, "a cancelled husk was archived as evidence"
    assert _refusal(refusal, journal._RECLAIM_REFUSAL_CANCELLED), refusal
    assert "clear_inflight" in refusal, "the refusal does not name the cheaper path"
    assert journal_path(tmp_path).read_bytes() == original
    assert _archives(tmp_path) == []

    # ... and the cheaper path still works: anyone may clear a terminal husk.
    assert clear_inflight(tmp_path, FENCE, generation=GENERATION) is None
    assert not journal_path(tmp_path).exists()
    assert _archives(tmp_path) == []


# -- 5. evidence that cannot be read is never archived ----------------------


def test_unreadable_record_is_left_intact_and_named(tmp_path: Path) -> None:
    """A corrupt payload is reported and left alone: never archive it."""
    journal_path(tmp_path).write_text("{not json at all", encoding="utf-8")
    original = journal_path(tmp_path).read_bytes()

    archive_path, refusal = reclaim_inflight(
        tmp_path, FENCE, generation=GENERATION, reason="reclaim a corrupt row"
    )

    assert archive_path is None, "an unreadable row was archived"
    assert _refusal(refusal, journal._RECLAIM_REFUSAL_UNUSABLE), refusal
    assert journal_path(tmp_path).read_bytes() == original
    assert _archives(tmp_path) == []


# -- 6. TOCTOU: archive what was inspected, not what is there now -----------


def test_author_changed_between_inspection_and_reclaim_is_refused(tmp_path: Path) -> None:
    """The caller inspected generation 7; disk now says 8. Refuse."""
    original = _plant(tmp_path, status=STATUS_RECOVERABLE, generation=GENERATION)

    archive_path, refusal = reclaim_inflight(
        tmp_path,
        FENCE,
        generation=GENERATION + 1,
        expected_author=DEAD,
        reason="reclaim the row I inspected",
    )

    assert archive_path is None, "archived a row other than the one the caller inspected"
    assert _refusal(refusal, journal._RECLAIM_REFUSAL_AUTHOR_CHANGED), refusal
    assert journal_path(tmp_path).read_bytes() == original
    assert _archives(tmp_path) == []


# -- 7. the whole point: the write gate opens -------------------------------


def test_reclaim_unblocks_the_write_gate(tmp_path: Path) -> None:
    """The wedge, end to end: refused write -> reclaim -> the same write lands."""
    _plant(tmp_path, status=STATUS_RECOVERABLE, generation=DEAD)

    # TODAY'S BUG: the dead incarnation's row refuses the successor's write.
    refused = write_inflight(tmp_path, _record(status=STATUS_INFLIGHT, generation=GENERATION), FENCE)
    assert refused is not None, "the stale row did not wedge the write gate (fixture is wrong)"
    assert journal_path(tmp_path).exists(), "the refused write removed the row it refused"

    archive_path, refusal = reclaim_inflight(
        tmp_path,
        FENCE,
        generation=GENERATION,
        expected_author=DEAD,
        reason="unwedge the slot",
    )
    assert refusal is None, refusal
    assert archive_path is not None

    # ... and now the SAME write succeeds.
    accepted = write_inflight(tmp_path, _record(status=STATUS_INFLIGHT, generation=GENERATION), FENCE)
    assert accepted is None, "the write is STILL refused after the reclaim: %s" % (accepted,)
    assert journal_path(tmp_path).exists()
    assert len(_archives(tmp_path)) == 1


# -- 8. amendment 3: two archives in one frozen second must not collide -----


def test_two_archives_in_one_frozen_second_do_not_collide(tmp_path: Path, monkeypatch) -> None:
    """The name is per-author-per-second, so the second archive is suffixed."""
    monkeypatch.setattr(journal, "_reclaim_archive_stamp", lambda: "20260101T000000Z")

    first_bytes = _plant(tmp_path, status=STATUS_RECOVERABLE, generation=DEAD)
    first_path, first_refusal = reclaim_inflight(
        tmp_path, FENCE, generation=GENERATION, expected_author=DEAD, reason="first"
    )
    assert first_refusal is None, first_refusal

    second_bytes = _plant(tmp_path, status=STATUS_RECOVERABLE, generation=DEAD, query_id="q-2")
    second_path, second_refusal = reclaim_inflight(
        tmp_path, FENCE, generation=GENERATION, expected_author=DEAD, reason="second"
    )
    assert second_refusal is None, second_refusal

    assert first_path != second_path, "the second archive reused the first one's name"
    assert Path(first_path).read_bytes() == first_bytes, "the first archive was overwritten"
    assert Path(second_path).read_bytes() == second_bytes
    assert Path(second_path).name.endswith(".2.json"), Path(second_path).name
    assert len(_archives(tmp_path)) == 2, "exactly two archives must exist"
