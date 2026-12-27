# tools/workspace/inflight_journal.py
"""Fenced ``inflight.json`` journal: the in-flight turn, made recoverable.

One journal file per worker instance, next to ``command.json`` and
``status.json`` in the worker's directory
(``<workspace>/workers/<instance_label>/inflight.json``). It records the turn
that is currently running -- query id, query text, attempt count, the last tool
call seen -- so that a turn abandoned by ``stop``/``detach`` can be replayed
instead of silently lost.

This module is the PRIMITIVES ONLY (read / write / clear + the record shape).
It has no callers in the worker yet: the write points, the park flip and the
replay live in later slices. Nothing here changes the behaviour of any existing
path.

Identity fence
--------------
The journal reuses :class:`tools.workspace.command_channel.CommandFence` and
:func:`tools.workspace.command_channel.fence_rejection_reason` rather than
inventing a second fencing scheme. The same four axes
(``session_id`` / ``worker_name`` / ``instance_id`` / ``epoch``) that address a
command address a journal record, and ``epoch`` has exactly ONE source: the
fence epoch the supervisor hands down.

Two numbers, never one (C63-4). ``epoch`` is the CONVERSATION's identity: it is
fixed for the life of the conversation and inherited verbatim by every
incarnation of it, so it can never tell one incarnation from another. The
INCARNATION's identity is the record's own ``generation`` -- a fifth,
payload-level number (not a fence axis) that ADVANCES on every spawn, so a
successor always writes a strictly higher one than the record it inherits.
OWNERSHIP of an in-flight turn is decided by ``generation`` (see
:func:`record_incarnation`); ``epoch`` remains the AUTHORIZATION/FRAMING axis
and nothing more.

That reuse is the whole argument against a new high-water map: **a record
written by a dead incarnation is quarantined by ``fence_rejection_reason``
exactly like a stale command**, so the fence already covers the failure mode a
high-water map would be added for. Read reports the reason and leaves the
record on disk; clear refuses to remove a record it does not own. Nothing is
silently deleted.

Exactly two readers follow from that, and the difference between them is the
point:

* :func:`read_inflight` (FENCED) is the SAME-INCARNATION reader. The write
  points, the park flip and the terminal clear all use it, and a foreign fence
  there is a quarantine.
* :func:`read_inflight_unfenced` is the ADOPTION reader. Adoption is
  CROSS-INCARNATION BY DEFINITION -- a successor instance 1 (new generation,
  same fence epoch) must take over the record a killed incarnation (lower
  generation) left behind -- so that one
  path needs a reader that does not consult the fence at all. It is a
  SEPARATE, explicitly named function rather than a bypass flag on the fenced
  reader, because the name is the safety property: a same-incarnation caller
  of it is a bug, and a call site that reads "unfenced" is a review flag.

Single writer (Option K)
------------------------
Under Option K a ``stop``/``detach`` journals the turn and then KILLS the
instance, while ``pause`` keeps a parked, resumable instance and never
journals. So at most ONE live incarnation per ``(session, worker)`` writes this
file at a time: the writer is the thread that owns the directory.

The directory is per instance (``_WorkerRegistry.instance_label``:
``architect`` for instance 1, ``architect#2`` for instance 2), so two instances
of one name do not share a journal. Instance 1 keeps the bare name, so a
SUCCESSOR instance 1 does reuse the directory -- with a new ``generation`` (a
new incarnation), while the fence ``epoch`` it writes stays the conversation's.

Displacement is therefore a POLICY, never an accident:

* :func:`write_inflight` FAILS CLOSED. A foreign-fenced record on disk is
  displaced only when it is dead -- a ``cancelled`` husk (the job must never be
  resurrected, but its leftover must not wedge a legitimate new turn) -- or
  unusable (a corrupt payload carries no fence, so it defends no rights;
  sweeping those belongs to the session-close sweep, and the interim liability
  is accepted). A foreign record that is WORK IN PROGRESS (``inflight``,
  ``recoverable``, ``adopted``) is refused with a reason and left
  byte-identical: overwriting it would destroy the only evidence that a turn
  can still be recovered. ``inflight`` counts, because a HARD-KILLED
  incarnation leaves exactly that behind -- it never reached the park flip.
* :func:`adopt_inflight` is the ONE displacing writer: the explicit, named,
  auditable way for a successor to take a work-in-progress record over. Keeping
  it separate is what lets ordinary writes have no bypass at all.

The destructive reads follow the same rule: read quarantines, clear refuses.

Record statuses
---------------
``inflight``    -- written before the turn runs.
``recoverable`` -- flipped at the park; the turn can be replayed.
``cancelled``   -- the operator killed it; must never be resurrected.
``adopted``     -- a successor instance took it over (later slice).

These are the JOURNAL's statuses. ``interrupted`` is NOT one of them: it is the
JOB's terminal status (``WorkerJobRegistry.terminalize``), which a later slice
sets alongside a ``reason``. R3 caps ``attempts`` at
:data:`MAX_ATTEMPTS`; there is deliberately no ``abandoned`` status anywhere.

Atomicity and failure policy
----------------------------
The write is temp-file + ``os.replace`` in the same directory (so the replace
cannot cross a filesystem boundary), ``flush`` + ``fsync`` before the replace,
and the temp file is removed on every failure path -- a reader polling at any
instant sees either the old record or the new one, never a half-written file.

Like :mod:`tools.workspace.command_channel`, nothing here raises for the
caller: write and clear return ``None`` on success or a short reason string on
refusal/failure, and read returns ``(record, reason)``. A missing file, an
unparseable file and a foreign-fenced file all read as ``None`` -- they are
indistinguishable in behaviour, and distinguishable only in the log, which is
the cheapest honest split. A failed write must be treated as "carry on without
journaling" by the caller, never as "refuse the query".

Imports: this module adds no import-time dependency beyond
:mod:`tools.workspace.command_channel`, and the ``agent.logging`` handle is
imported lazily inside :func:`_warn` -- so a logging failure can never
propagate into a journal operation, and the primitives stay usable from a test
or a script that has not stood the logging stack up.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from tools.workspace.command_channel import CommandFence, fence_rejection_reason

#: Name of the live journal file inside a worker directory.
INFLIGHT_FILENAME = "inflight.json"

#: Shape version of the payload below. A record carrying a version this module
#: does not know is refused (fail closed) rather than half-interpreted.
SCHEMA_VERSION = 1

#: R3: a recovered turn is replayed at most this many times, then the job is
#: terminalized as ``interrupted`` with a ``reason``. Not an ``abandoned``.
MAX_ATTEMPTS = 3

#: Record lifecycle statuses (see the module docstring). ``interrupted`` is the
#: JOB's terminal status and must never appear here.
STATUS_INFLIGHT = "inflight"
STATUS_RECOVERABLE = "recoverable"
STATUS_CANCELLED = "cancelled"
STATUS_ADOPTED = "adopted"
JOURNAL_STATUSES: Tuple[str, ...] = (
    STATUS_INFLIGHT,
    STATUS_RECOVERABLE,
    STATUS_CANCELLED,
    STATUS_ADOPTED,
)

#: Reason strings this module reports for a record it cannot use. A fence
#: disagreement is reported in ``fence_rejection_reason``'s own vocabulary
#: (``"epoch 3 != 4"``, ``"no fence in payload"``), never re-worded here.
_CORRUPT_JSON_REASON = "corrupt-json in inflight journal"
_MALFORMED_REASON = "malformed inflight record"

#: Prefix of the reason :func:`write_inflight` reports when it refuses to
#: displace a foreign record that is still work in progress. The status and the
#: ``fence_rejection_reason`` vocabulary are appended after it, verbatim, so a
#: log grep matches either the policy or the axes.
_REFUSAL_PREFIX = "refused: record for another incarnation is work in progress"

#: Reason :func:`write_inflight` reports when the record on disk is addressed to
#: the SAME fence but a DIFFERENT INDEPENDENT incarnation (C63-4). Distinct from
#: :data:`_REFUSAL_PREFIX` on purpose: the log then says which case fired -- a
#: work-in-progress record named by the fence, or a generation mismatch that the
#: (now conversation-wide, hence non-discriminating) fence can no longer see.
#:
#: The PUBLIC token of that refusal: the substring the reason below is built
#: from, exported so a caller that must TELL THIS CLASS APART from the
#: work-in-progress one (``_REFUSAL_PREFIX``) matches one constant instead of
#: re-typing prose it does not own (``WorkerThread._journal_write`` gates its
#: F2b reclaim attempt on it). The reason is built FROM it, so the two cannot
#: drift.
REFUSAL_OTHER_INCARNATION_MARKER = "record belongs to another incarnation"
_REFUSAL_OTHER_INCARNATION_REASON = (
    "refused: " + REFUSAL_OTHER_INCARNATION_MARKER + " (generation %r != %r)"
)

#: Reason :func:`clear_inflight` reports when the record on disk belongs to a
#: DIFFERENT incarnation (C120). Distinct from the write refusal above on
#: purpose: the log then says WHICH OPERATION declined -- a write that keeps a
#: dead predecessor's record, or a clear that refuses to delete it -- and the
#: status is carried because the gate never fires for a ``cancelled`` husk
#: (anyone may clear that one: it is terminal and never resurrected).
_REFUSAL_CLEAR_OTHER_INCARNATION_REASON = (
    "refused: cannot clear a record belonging to another incarnation "
    "(generation %r != %r, status=%r)"
)

#: Reasons :func:`adopt_inflight` reports. Stable, greppable strings: the caller
#: logs them and moves on, and dropping a job because of one is a bug.
_ADOPT_NOTHING_REASON = "refused: nothing to adopt (no inflight record)"
_ADOPT_CANCELLED_REASON = (
    "refused: cannot adopt a cancelled record (a killed job is never resurrected)"
)
_ADOPT_ALREADY_REASON = "refused: record is already adopted (a successor took it over)"
_ADOPT_OWN_REASON = "refused: record already belongs to this incarnation"
_ADOPT_FUTURE_REASON = "refused: record belongs to a newer incarnation"
_ADOPT_UNUSABLE_REASON = "refused: cannot adopt an unusable inflight journal: %s"
_ADOPT_ATTEMPTS_REASON = "refused: attempts %r does not follow on from %r"

#: Reasons :func:`reclaim_inflight` reports: the SEVEN refusal classes the F2b
#: ruling names, as constants rather than prose, so a test asserts on the
#: constant and re-wording a message can never silently change the contract.
#: Only ``recoverable`` is archivable -- every other status has an owner or a
#: consumer, and a third consumer racing them is how a live turn gets eaten.
_RECLAIM_REFUSAL_UNUSABLE = "refused: unusable record"
_RECLAIM_REFUSAL_NO_INCARNATION = (
    "refused: no incarnation on the record: the author cannot be established"
)
_RECLAIM_REFUSAL_AUTHOR_CHANGED = "refused: the on-disk author changed"
_RECLAIM_REFUSAL_NOT_OLDER = (
    "refused: the record's incarnation is not older than this one"
)
_RECLAIM_REFUSAL_CANCELLED = (
    "refused: terminal husk: clear_inflight owns this, not reclaim "
    "(status='cancelled')"
)
_RECLAIM_REFUSAL_INFLIGHT = (
    "refused: inflight has consumers (adoption below the cap, the capped close "
    "at it); reclaim does not race them (status='inflight')"
)
_RECLAIM_REFUSAL_ADOPTED = (
    "refused: a live incarnation already took that turn over; archiving it "
    "would erase a takeover someone is relying on (status='adopted')"
)

#: NOT one of the seven: the fail-closed TAIL of the status gate. Unreachable
#: today -- :meth:`InflightRecord.from_payload` rejects any status outside
#: :data:`JOURNAL_STATUSES`, so an unknown one already died above as unusable --
#: but if that tuple grows a new member it lands HERE and is refused. Refusing
#: by default is the correct posture for a control of this shape: whoever adds a
#: status must come here and decide whether it is archivable, rather than
#: inheriting an archive nobody reasoned about.
_RECLAIM_REFUSAL_UNKNOWN_STATUS = (
    "refused: status is not archivable and this control has no ruling for it"
)

#: NOT one of the seven either: the amendment-3 collision bound. Two archives of
#: the same author inside the same UTC second share a fixed name, so the second
#: is suffixed ``.2``, ``.3``, ...; a bounded search that runs out REFUSES rather
#: than overwriting, because an overwritten archive is evidence destroyed
#: silently by ``os.replace``.
_RECLAIM_ARCHIVE_COLLISION = (
    "refused: no free archive name after %d attempts; refusing rather than "
    "overwriting an archive"
)

#: How many collision suffixes to try before giving up. Bounded on purpose.
_RECLAIM_ARCHIVE_ATTEMPTS = 64

#: Prefix of the archive file name: ``inflight.reclaimed.<author>.<stamp>.json``.
#: Nothing in the codebase reads this name (``journal_path`` is fixed), which is
#: what makes the archive inert evidence rather than a second live journal.
_RECLAIM_ARCHIVE_PREFIX = "inflight.reclaimed."

#: Log channel used by the worker for the same bookkeeping warnings.
_LOG_CHANNEL = "tools.worker"


def _warn(message: str) -> None:
    """Emit a worker-channel warning of the repo's usual shape.

    The ``agent.logging`` handle is imported HERE, not at module scope, so this
    module stays importable without the logging stack (same "stdlib only"
    property :mod:`tools.workspace.command_channel` keeps) and a logging
    failure can never propagate into a journal operation.
    """
    try:
        from agent.logging import log as _log
    except Exception:
        return
    try:
        _log("WARNING", _LOG_CHANNEL, message)
    except Exception:
        pass


def utcnow_iso() -> str:
    """UTC timestamp in the form the rest of the worker records use."""
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class InflightRecord:
    """One in-flight turn, as journalled.

    The four fence axes are NOT fields: :meth:`to_payload` merges them in from
    the :class:`CommandFence` the caller passes, so identity has exactly one
    source and a record can never be stamped with a fence that disagrees with
    the writer's.

    Construction validates (a ``ValueError`` here is a caller bug, not a data
    condition -- the data-driven path is :meth:`from_payload`, which returns
    ``None`` instead of raising):

    * ``status`` must be one of :data:`JOURNAL_STATUSES`;
    * ``attempts`` must be ``0 <= attempts <= MAX_ATTEMPTS`` (R3);
    * ``last_tool``, when present, is ``{"name": <tool>, "args_hash": <hex>}``
      -- R2's replacement for a per-tool idempotency ledger.
    """

    query_id: str
    query: str
    status: str
    attempts: int
    requested_by: str
    created_at: str
    updated_at: str
    last_tool: Optional[Dict[str, str]] = None
    reason: Optional[str] = None
    #: The INCARNATION that wrote this record (C63-4). Advances on every spawn
    #: and is how ownership is decided (:func:`record_incarnation`); ``None``
    #: means "written before the epoch/generation split", which is answered by
    #: the legacy rule there. Deliberately NOT a fence axis: the fence's
    #: ``epoch`` is the conversation's identity, inherited by every incarnation,
    #: so it cannot carry this number.
    generation: Optional[int] = None
    schema: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.status not in JOURNAL_STATUSES:
            raise ValueError(
                "invalid journal status %r (expected one of %s; 'interrupted' "
                "is the JOB's terminal status, not a journal status)"
                % (self.status, ", ".join(JOURNAL_STATUSES))
            )
        if type(self.attempts) is not int or not 0 <= self.attempts <= MAX_ATTEMPTS:
            raise ValueError(
                "invalid attempts %r (expected an int in 0..%d)"
                % (self.attempts, MAX_ATTEMPTS)
            )
        if self.schema != SCHEMA_VERSION:
            raise ValueError(
                "unsupported journal schema %r (this module writes %d)"
                % (self.schema, SCHEMA_VERSION)
            )
        for name in ("query_id", "query", "requested_by", "created_at", "updated_at"):
            if not isinstance(getattr(self, name), str):
                raise ValueError("%s must be a str" % name)
        if self.reason is not None and not isinstance(self.reason, str):
            raise ValueError("reason must be a str or None")
        if self.generation is not None and type(self.generation) is not int:
            raise ValueError("generation must be an int or None")
        if self.last_tool is not None:
            last_tool = self.last_tool
            if not isinstance(last_tool, dict):
                raise ValueError("last_tool must be a dict or None")
            if not isinstance(last_tool.get("name"), str) or not isinstance(
                last_tool.get("args_hash"), str
            ):
                raise ValueError(
                    "last_tool needs a str 'name' and a str 'args_hash'"
                )

    def to_payload(self, fence: CommandFence) -> Dict[str, Any]:
        """The on-disk payload: record fields plus the four fence axes."""
        payload: Dict[str, Any] = {
            "schema": self.schema,
            "query_id": self.query_id,
            "query": self.query,
            "status": self.status,
            "attempts": self.attempts,
            "requested_by": self.requested_by,
            "last_tool": dict(self.last_tool) if self.last_tool is not None else None,
            "reason": self.reason,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
        if self.generation is not None:
            # Only when this incarnation stamped one, so a record with no number
            # stays BYTE-LEGACY and ``from_payload``'s "absent" branch keeps
            # meaning exactly what it says.
            payload["generation"] = self.generation
        payload.update(fence.to_payload())
        return payload

    @classmethod
    def from_payload(cls, data: object) -> Optional["InflightRecord"]:
        """Parse a record out of *data*, or return ``None``.

        STRICT and never raises: a record that is "close enough" would be
        replayed as a turn, which is worse than not replaying at all. Every
        field is required except ``last_tool`` and ``reason``; types are
        checked with ``type(v) is int`` where a bool must not pass (``True`` IS
        an int, and ``attempts=True`` must not become attempt 1); an unknown
        ``schema`` -- including a NEWER one -- is refused rather than guessed
        at.
        """
        if not isinstance(data, dict):
            return None
        if type(data.get("schema")) is not int or data.get("schema") != SCHEMA_VERSION:
            return None
        for name in ("query_id", "query", "requested_by", "created_at", "updated_at"):
            if not isinstance(data.get(name), str):
                return None
        if data.get("status") not in JOURNAL_STATUSES:
            return None
        attempts = data.get("attempts")
        if type(attempts) is not int or not 0 <= attempts <= MAX_ATTEMPTS:
            return None
        reason = data.get("reason")
        if reason is not None and not isinstance(reason, str):
            return None
        # Absent is LEGACY, not malformed: that record was written pre-split, so
        # the incarnation lives in its ``epoch`` axis and is resolved by
        # :func:`record_incarnation`. Present but not an int (a bool is not one)
        # is malformed, and a record whose owner cannot be established must not
        # be adopted.
        generation = data.get("generation")
        if generation is not None and type(generation) is not int:
            return None
        last_tool = data.get("last_tool")
        if last_tool is not None:
            if not isinstance(last_tool, dict):
                return None
            if not isinstance(last_tool.get("name"), str) or not isinstance(
                last_tool.get("args_hash"), str
            ):
                return None
            last_tool = {
                "name": last_tool["name"],
                "args_hash": last_tool["args_hash"],
            }
        try:
            return cls(
                query_id=data["query_id"],
                query=data["query"],
                status=data["status"],
                attempts=attempts,
                requested_by=data["requested_by"],
                created_at=data["created_at"],
                updated_at=data["updated_at"],
                last_tool=last_tool,
                reason=reason,
                generation=generation,
            )
        except (ValueError, TypeError):
            return None


def record_incarnation(
    record: Optional[InflightRecord],
    axes: Optional[Dict[str, Any]],
) -> Optional[int]:
    """Which INCARNATION wrote *record*, or ``None`` when that cannot be known.

    The record's own ``generation`` when it carries one. LEGACY RULE for a
    payload that has none: it was written BEFORE the epoch/generation split, and
    pre-split code stored the author's generation IN THE ``epoch`` AXIS -- so for
    such a record the recorded ``epoch`` IS its incarnation,
    ``generation = <record epoch>``. Never "unknown", never 0: a 0 would read
    as "older than everything" and make every pre-split record adoptable by
    anybody, and an unknown would make them all unadoptable (and a live
    predecessor's record silently overwritten by the next write instead).

    *axes* is the RAW fence-axes mapping an unfenced read returned
    (:func:`read_inflight_unfenced`), because ``epoch`` lives on the payload's
    fence rather than on the record object. ``None`` comes back when no number
    can be established at all -- no record, no axes, or a non-int axis -- and
    the caller must then decide ownership the pre-split way (by the fence) and
    say so.
    """
    if record is not None and record.generation is not None:
        return record.generation
    epoch = (axes or {}).get("epoch")
    return epoch if type(epoch) is int else None


def journal_path(worker_dir: Path) -> Path:
    """The journal file for *worker_dir* (same directory as ``command.json``)."""
    return Path(worker_dir) / INFLIGHT_FILENAME


def _read_payload(path: Path) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Read the raw JSON object at *path*, or ``(None, reason)``.

    ``(None, None)`` means "no journal", which is the common case and must stay
    as cheap as an ``is_file()`` check. A corrupt or non-object payload reports
    its own reason and leaves the file ALONE: it is the only evidence of a
    record that could not be used.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, None
    except OSError as exc:
        return None, "cannot read inflight journal: %s" % exc
    except UnicodeDecodeError:
        return None, _CORRUPT_JSON_REASON
    try:
        data = json.loads(text)
    except ValueError:
        return None, _CORRUPT_JSON_REASON
    if not isinstance(data, dict):
        return None, _CORRUPT_JSON_REASON
    return data, None


def _raw_fence_axes(data: object) -> Optional[Dict[str, Any]]:
    """The fence axes present in *data*, RAW and unvalidated, or ``None``.

    Used only by :func:`read_inflight_unfenced`, whose caller needs to know
    whose record it found rather than whether it may act on it: nothing here is
    type-checked or compared, and an axis missing from *data* is missing from
    the result instead of being filled in -- the gap is the diagnosis. ``None``
    means "no fence axes at all", which only a non-dict payload produces.
    """
    if not isinstance(data, dict):
        return None
    axes = {
        name: data[name]
        for name in ("session_id", "worker_name", "instance_id", "epoch")
        if name in data
    }
    return axes or None


def _atomic_write_json(
    worker_dir: Path,
    target: Path,
    payload: Dict[str, Any],
) -> Optional[str]:
    """Put *payload* at *target* atomically: ``None`` or a short reason.

    This is the ONLY place the journal's bytes are written, shared by
    :func:`write_inflight` and :func:`adopt_inflight` so two writers cannot
    drift apart on atomicity. A temp file in the SAME directory as *target*
    (so ``os.replace`` cannot cross a filesystem boundary), ``flush`` +
    ``fsync`` before the replace, and the temp file unlinked on every failure
    path -- a reader polling at any instant sees the old record or the new one,
    never a half-written file.

    Policy is the CALLER's: this function decides nothing about what may be
    displaced, only that whatever it writes lands whole or not at all.
    """
    tmp_path: Optional[str] = None
    try:
        fd, tmp_path = tempfile.mkstemp(
            dir=str(worker_dir),
            prefix=".%s." % INFLIGHT_FILENAME,
            suffix=".tmp",
        )
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, str(target))
        tmp_path = None  # the replace consumed it
        return None
    except OSError as exc:
        return "cannot write inflight journal: %s" % exc
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _refusal_for_existing(
    target: Path,
    fence: CommandFence,
    record: Optional[InflightRecord] = None,
) -> Optional[str]:
    """Why the record at *target* must not be written over, or ``None``.

    The displacement policy lives in ONE place so both writers read it the same
    way. Allowed (``None``), with the warning the old unconditional write
    already emitted: no file, an unusable file, a record of THIS incarnation, and
    a foreign ``cancelled`` husk. Refused: a record of ANOTHER incarnation of
    this conversation, reported as
    ``<other-incarnation prefix> (generation A != B)``; otherwise a foreign
    record that is work in progress, reported as
    ``<prefix>, status=<status> (<fence reason>)`` -- so a log grep matches the
    prefix or the fence vocabulary, and the two cases never look alike.

    ``inflight`` counts as work in progress even though the ruling named only
    ``recoverable`` and ``adopted``: a HARD-KILLED incarnation never reached
    the park flip, so ``inflight`` is exactly what a crash leaves on disk.
    Displacing that silently is the same work loss, so the refusal covers every
    status except ``cancelled`` -- including an unknown one, which cannot be
    shown to be safe to overwrite.

    WHOSE RECORD IS IT comes FIRST, and on the GENERATION axis (C63-4). The
    fence epoch is the CONVERSATION's identity: it is identical on a
    predecessor's record and on ours, so ``fence_rejection_reason`` alone now
    reads a dead predecessor's record as "my own record, an ordinary update"
    and would let a fresh incarnation silently overwrite the turn a crash left
    behind -- precisely the evidence ``adopt_inflight`` exists to recover. So a
    stored record whose incarnation (``record_incarnation``: its own
    ``generation``, or its ``epoch`` axis for a pre-split record) differs from
    the WRITER's ``generation`` is FOREIGN and is refused, whatever the refusal
    reason elsewhere: a successor never writes over an older incarnation's
    record, and an older incarnation never writes over a newer one's. The fence
    keeps its own job -- whether this worker may touch this directory and
    whether the stored bytes are addressed to it at all.
    """
    existing, existing_reason = _read_payload(target)
    if existing is None:
        if existing_reason is not None:
            # Unusable, so displaceable: no fence means no rights to defend.
            _warn(
                "Replacing an unusable inflight journal for worker '%s' "
                "(instance_id=%s, epoch=%s): %s"
                % (fence.worker_name, fence.instance_id, fence.epoch, existing_reason)
            )
        return None

    mine = record.generation if record is not None else None
    stored = InflightRecord.from_payload(existing)
    if mine is not None and stored is not None:
        author = record_incarnation(stored, _raw_fence_axes(existing))
        if author is not None and author != mine:
            _warn(
                "Refused to replace an inflight journal record belonging to "
                "another incarnation (worker '%s', instance_id=%s, "
                "generation %s != %s, status=%r)"
                % (
                    fence.worker_name,
                    fence.instance_id,
                    author,
                    mine,
                    existing.get("status"),
                )
            )
            return _REFUSAL_OTHER_INCARNATION_REASON % (author, mine)

    displaced = fence_rejection_reason(fence, existing)
    if displaced is None:
        return None  # this incarnation's own record: an ordinary update

    status = existing.get("status")
    if status == STATUS_CANCELLED:
        # A killed job must never be resurrected, but its husk must not wedge a
        # legitimate new turn either: the one live-looking status we displace.
        _warn(
            "Replacing a cancelled inflight journal record addressed to another "
            "incarnation (worker '%s', instance_id=%s, epoch=%s): %s"
            % (fence.worker_name, fence.instance_id, fence.epoch, displaced)
        )
        return None

    _warn(
        "Refused to replace an inflight journal record addressed to another "
        "incarnation (worker '%s', instance_id=%s, epoch=%s, status=%r): %s"
        % (fence.worker_name, fence.instance_id, fence.epoch, status, displaced)
    )
    return "%s, status=%r (%s)" % (_REFUSAL_PREFIX, status, displaced)


def write_inflight(
    worker_dir: Path,
    record: InflightRecord,
    fence: CommandFence,
) -> Optional[str]:
    """Atomically write *record* (stamped with *fence*) into *worker_dir*.

    Returns ``None`` on success, or a short reason on failure. Never raises,
    and never leaves a partial ``inflight.json``: the payload goes to a temp
    file in the SAME directory, is flushed and fsynced, and is then
    ``os.replace``-d over the live name; the temp file is unlinked on every
    failure path.

    The write is fenced in the sense that matters most here: the record is
    STAMPED with the caller's four fence axes, so a dead incarnation cannot
    write a record that claims to belong to a live one -- and, on top of that,
    the record carries the WRITER's incarnation ``generation``, because the
    fence epoch is the conversation's and is shared by every incarnation of it
    (see :func:`record_incarnation` and :func:`_refusal_for_existing`).

    FAIL CLOSED on displacement. A record already on disk that is
    foreign-fenced (per :func:`fence_rejection_reason`) and still WORK IN
    PROGRESS is REFUSED: the caller gets a reason that keeps the fence's own
    vocabulary verbatim, and the file is left BYTE-IDENTICAL -- nothing is
    written and no temp file is created. Only two kinds of leftover are
    displaceable: a ``cancelled`` husk (the job is dead and must never be
    resurrected, but its record must not wedge a legitimate new turn) and an
    unusable file (a corrupt payload carries no fence, so it defends no
    rights; sweeping those is the session-close sweep's job, and the interim
    liability is accepted rather than papered over). A record fenced to
    *fence* itself is an ordinary update and is always allowed -- that is the
    write-point/park-flip path.

    A refusal is a NORMAL outcome, not a failure: it means "something
    recoverable is still here". The caller must not read it as "the turn
    cannot start"; it must adopt (S7b-4) or wait. Refusing to displace live
    work is the whole reason :func:`adopt_inflight` exists.

    Never raises for a data condition.
    """
    worker_dir = Path(worker_dir)
    target = journal_path(worker_dir)
    try:
        worker_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return "cannot create worker dir: %s" % exc

    refusal = _refusal_for_existing(target, fence, record)
    if refusal is not None:
        return refusal

    return _atomic_write_json(worker_dir, target, record.to_payload(fence))


def adopt_inflight(
    worker_dir: Path,
    fence: CommandFence,
    record: InflightRecord,
    *,
    generation: Optional[int] = None,
) -> Tuple[Optional[InflightRecord], Optional[str]]:
    """Take over a foreign-fenced record: the ONE displacing writer.

    WARNING: ADOPTION WRITER ONLY. The single legitimate caller is the S7b-4
    adoption path at resume/spawn, which takes over the turn a DEAD
    incarnation left in a directory the successor now owns. A
    same-incarnation caller is a bug -- :func:`write_inflight` already updates
    this incarnation's own record and FAILS CLOSED on everything else. That
    asymmetry is the point: ordinary writes never displace live work, and the
    single exception is named, explicit and auditable here.

    The existing record is DISCOVERED here, through
    :func:`read_inflight_unfenced` -- the fenced reader cannot see a
    cross-epoch record by definition, and a caller that has already read the
    file is not trusted to hand it back.

    WHOSE RECORD IS IT: decided by GENERATION, not by the fence (C63-4).
    *generation* is the ADOPTER's incarnation number, defaulting to
    ``record.generation`` (the bumped record the caller built is stamped with
    its own). A stored record at the SAME generation is this incarnation's own
    (a same-incarnation adoption is a caller bug), one at a HIGHER generation
    belongs to a later incarnation and is never displaced; only a LOWER one is
    a dead predecessor's, which is the one case this writer exists for. The
    stored number comes from :func:`record_incarnation`, whose legacy rule
    reads a pre-split record's ``epoch`` axis. When neither side carries a
    number at all, ownership falls back to the fence, exactly as pre-split code
    judged it.

    Refuses, writing nothing and leaving the file byte-identical, when: there
    is nothing to adopt; the file is unusable; the record is ``cancelled``
    (R3/R6 -- a killed job is never resurrected); the record is already
    ``adopted`` (somebody else took it; do not double-adopt); the record
    already belongs to this incarnation; the record belongs to a NEWER one; or
    the ATTEMPT COUNT does not follow on from the stored one.

    ATTEMPTS: the CALLER counts -- it owns the R3 policy -- so *record* must
    arrive with the count already bumped. This primitive only VERIFIES
    ``record.attempts == existing.attempts + 1`` and refuses otherwise, naming
    both numbers: a stale count is a lost update, and silently accepting it
    would replay a turn an unknown number of times.

    Returns ``(adopted_record, None)`` on success: *record* restamped with
    *fence*, status ``adopted``, ``updated_at`` refreshed, written through the
    same temp+fsync+``os.replace`` path as :func:`write_inflight`. Otherwise
    ``(None, reason)``. Never raises for a data condition; a caller-bug type
    error still raises, as everywhere else in this module.

    R3: past :data:`MAX_ATTEMPTS` the caller must NOT build the bumped record
    and adopt it -- it must terminalize the job as ``interrupted`` with a
    ``reason`` instead.
    """
    worker_dir = Path(worker_dir)
    target = journal_path(worker_dir)

    existing, axes, read_reason = read_inflight_unfenced(worker_dir)
    if existing is None:
        if read_reason is not None:
            _warn(
                "Refused to adopt an unusable inflight journal at '%s': %s"
                % (target, read_reason)
            )
            return None, _ADOPT_UNUSABLE_REASON % (read_reason,)
        return None, _ADOPT_NOTHING_REASON

    if existing.status == STATUS_CANCELLED:
        _warn(
            "Refused to adopt a cancelled inflight journal record at '%s' "
            "(instance_id=%s, epoch=%s)"
            % (target, fence.instance_id, fence.epoch)
        )
        return None, _ADOPT_CANCELLED_REASON

    if existing.status == STATUS_ADOPTED:
        _warn(
            "Refused to adopt an already-adopted inflight journal record at "
            "'%s' (instance_id=%s, epoch=%s)"
            % (target, fence.instance_id, fence.epoch)
        )
        return None, _ADOPT_ALREADY_REASON

    # WHO WROTE THIS RECORD? -- and the INVARIANT that makes the answer usable:
    # ``epoch`` is the CONVERSATION's identity (fixed for the conversation's
    # life, inherited verbatim by every incarnation, so two incarnations carry
    # the SAME epoch and comparing epochs can never separate them); ``generation``
    # is the INCARNATION's identity (advanced on every spawn). OWNERSHIP is
    # decided by GENERATION alone; ``epoch`` keeps its job as the AUTHORIZATION
    # axis -- the fence reason above and the roster decide whether this worker
    # may touch this directory at all, never whose turn it is.
    mine = generation if generation is not None else record.generation
    if mine is not None:
        author = record_incarnation(existing, axes)
        if author is not None and author == mine:
            # MINE: a same-incarnation adoption is a caller bug, and
            # ``write_inflight`` already updates our own record.
            _warn(
                "Refused to adopt an inflight journal record this incarnation "
                "already owns at '%s' (instance_id=%s, generation=%s)"
                % (target, fence.instance_id, mine)
            )
            return None, _ADOPT_OWN_REASON
        if author is not None and author > mine:
            # A LATER incarnation's record: not ours to displace.
            _warn(
                "Refused to adopt an inflight journal record belonging to a "
                "newer incarnation at '%s' (instance_id=%s, generation=%s < %s)"
                % (target, fence.instance_id, mine, author)
            )
            return None, _ADOPT_FUTURE_REASON
        # ``author`` is None or LOWER: a dead predecessor's record, which is the
        # one case this writer exists for. Fall through and adopt.
    elif axes is not None and fence_rejection_reason(fence, axes) is None:
        # No incarnation number on EITHER side (a pre-split caller handing an
        # unstamped record): ownership can only be judged by the fence, which IS
        # how pre-split code judged it -- same four axes, same function.
        _warn(
            "Refused to adopt an inflight journal record this incarnation "
            "already owns at '%s' (instance_id=%s, epoch=%s)"
            % (target, fence.instance_id, fence.epoch)
        )
        return None, _ADOPT_OWN_REASON

    if record.attempts != existing.attempts + 1:
        _warn(
            "Refused to adopt an inflight journal record at '%s': attempts %r "
            "does not follow on from the stored %r"
            % (target, record.attempts, existing.attempts)
        )
        return None, _ADOPT_ATTEMPTS_REASON % (record.attempts, existing.attempts)

    adopted = replace(
        record,
        status=STATUS_ADOPTED,
        updated_at=utcnow_iso(),
    )
    write_reason = _atomic_write_json(worker_dir, target, adopted.to_payload(fence))
    if write_reason is not None:
        return None, write_reason

    _warn(
        "Adopted an inflight journal record from another incarnation at '%s' "
        "(worker '%s', instance_id=%s, epoch=%s -> %s, attempts %r -> %r)"
        % (
            target,
            fence.worker_name,
            fence.instance_id,
            (axes or {}).get("epoch"),
            fence.epoch,
            existing.attempts,
            adopted.attempts,
        )
    )
    return adopted, None


def read_inflight(
    worker_dir: Path,
    fence: CommandFence,
) -> Tuple[Optional[InflightRecord], Optional[str]]:
    """Read the journal record for *fence*, as ``(record, reason)``.

    ``(None, None)``      -- nothing journalled for this worker. Normal.
    ``(record, None)``    -- a usable record.
    ``(None, <reason>)``  -- unusable, and the reason says why: a corrupt file,
                            a malformed record, or a fence disagreement named
                            in ``fence_rejection_reason``'s vocabulary.

    A fenced-away record is QUARANTINED, not deleted: it is reported and left
    on disk exactly like a stale command, which is why this path needs no
    high-water map. Never raises -- a journal must not be able to fail a turn.
    """
    target = journal_path(worker_dir)
    data, read_reason = _read_payload(target)
    if data is None:
        if read_reason is not None:
            _warn(
                "Unusable inflight journal for worker '%s' "
                "(instance_id=%s, epoch=%s): %s"
                % (fence.worker_name, fence.instance_id, fence.epoch, read_reason)
            )
        return None, read_reason

    reason = fence_rejection_reason(fence, data)
    if reason is not None:
        # Same rule as a stale command: report, do not obey, do not delete.
        _warn(
            "Quarantined an inflight journal record for worker '%s' "
            "(instance_id=%s, epoch=%s): %s"
            % (fence.worker_name, fence.instance_id, fence.epoch, reason)
        )
        return None, reason

    record = InflightRecord.from_payload(data)
    if record is None:
        _warn(
            "Ignored a malformed inflight journal record for worker '%s' "
            "(instance_id=%s, epoch=%s): %s"
            % (fence.worker_name, fence.instance_id, fence.epoch, _MALFORMED_REASON)
        )
        return None, _MALFORMED_REASON
    return record, None


def read_inflight_unfenced(
    worker_dir: Path,
) -> Tuple[Optional[InflightRecord], Optional[Dict[str, Any]], Optional[str]]:
    """Read the journal record REGARDLESS of which incarnation wrote it.

    WARNING: ADOPTION READER ONLY. There is exactly ONE legitimate caller --
    the S7b-4 adoption path at resume/spawn, which takes over the record a DEAD
    incarnation left in a directory the successor now owns (instance 1 keeps the
    bare name, so a successor instance 1 at a new epoch reuses it). With the
    fenced reader that record is quarantined -- "epoch 10 != 11" -- which is
    correct for every same-incarnation caller and fatal for the adopter, which
    is why this second reader exists.

    Every SAME-INCARNATION path -- the S7b-2 write points, the park flip, the
    terminal clear -- MUST use :func:`read_inflight` / :func:`clear_inflight`.
    A same-incarnation caller of THIS function is a bug: it would let a live
    incarnation act on a record it does not own. Do not add a bypass flag to
    the fenced reader instead of calling this -- the separate name is the
    safety property, not an inconvenience.

    Returns ``(record, fence_axes, reason)``:

    ``(None, None, None)``       -- nothing journalled. Normal.
    ``(record, axes, None)``     -- a usable record, whoever wrote it.
    ``(None, axes, <reason>)``   -- unusable, and the reason says why: a
                                   corrupt file or a malformed record.

    *fence_axes* is the raw on-disk mapping of ``session_id`` /
    ``worker_name`` / ``instance_id`` / ``epoch`` as FOUND -- deliberately not
    validated and not compared against any caller's fence, because its purpose
    is to tell the adopter whose record this is. It is ``None`` when no journal
    exists or the payload is unreadable, and an incomplete mapping is returned
    as-is rather than completed: the missing axis is the diagnosis. On the
    malformed-record path the axes are returned too, so the adopter can name
    the dead incarnation it declined to adopt.

    Never raises, and never deletes: a corrupt or malformed record is reported
    and left on disk, exactly as the fenced reader leaves it. Reading is not
    taking over -- the adoption WRITE (S7b-4) restamps the record, and only
    that write changes ownership.
    """
    # Reviewers: an "unfenced" read in a same-incarnation path is the bug this
    # function is named to make visible. See the WARNING above.
    target = journal_path(worker_dir)
    data, read_reason = _read_payload(target)
    if data is None:
        if read_reason is not None:
            _warn(
                "Unusable inflight journal in '%s' (unfenced adoption read): %s"
                % (target, read_reason)
            )
        return None, None, read_reason

    axes = _raw_fence_axes(data)
    record = InflightRecord.from_payload(data)
    if record is None:
        _warn(
            "Ignored a malformed inflight journal record in '%s' "
            "(unfenced adoption read, fence axes found: %s): %s"
            % (target, axes, _MALFORMED_REASON)
        )
        return None, axes, _MALFORMED_REASON
    return record, axes, None


def clear_inflight(
    worker_dir: Path,
    fence: CommandFence,
    *,
    generation: int,
) -> Optional[str]:
    """Delete the journal record iff *fence* AND *generation* own it.

    Returns ``None`` when the record was removed OR when there was nothing to
    remove (idempotent), otherwise a short reason. Never raises.

    A record that is not this incarnation's is LEFT INTACT -- a dead
    incarnation must not be able to clear a live record -- and a corrupt one is
    left intact too: with no fence to compare there is nothing to authorise the
    delete, and the file is the evidence. That is the same "report, do not
    delete" rule the read path follows.

    *generation* is the CALLER's OWN incarnation number -- the number this
    worker stamps into ``InflightRecord.generation`` when it writes a record
    (``WorkerThread._generation``). It is REQUIRED and defaulted to nothing on
    purpose: the fence alone cannot decide ownership, because ``epoch`` is the
    CONVERSATION's number and is inherited VERBATIM by every incarnation of it
    (module docstring; :func:`record_incarnation`). In PROCESS mode a
    successor's fence therefore MATCHES its dead predecessor's record, and a
    clear that authorised on the fence alone would unlink the only on-disk
    evidence of a turn that can still be replayed. A default would let a caller
    silently skip the check, and a control that cannot do its job must refuse.

    WHO MAY BE CLEARED. A record that is WORK IN PROGRESS -- ``inflight``,
    ``recoverable``, ``adopted``, or a status this module does not know -- is
    cleared only by the incarnation that wrote it: when the author incarnation
    can be established and differs from *generation*, the clear is REFUSED in
    the same shape as the write refusal (both numbers and the status are
    named) and the file stays BYTE-IDENTICAL. A ``cancelled`` husk is cleared
    by whoever is here now: it is terminal, never resurrected, and removing it
    destroys no evidence. A record that names no incarnation at all -- a LEGACY
    payload with no ``generation`` field and no int ``epoch`` axis, so
    :func:`record_incarnation` returns ``None`` -- falls back to the fence
    rule, which is the pre-split behaviour and the only honest reading of a
    record that claims no owner.
    """
    target = journal_path(worker_dir)
    data, read_reason = _read_payload(target)
    if data is None:
        if read_reason is None:
            return None  # nothing journalled: already clear
        _warn(
            "Refused to clear an unusable inflight journal for worker '%s' "
            "(instance_id=%s, epoch=%s): %s"
            % (fence.worker_name, fence.instance_id, fence.epoch, read_reason)
        )
        return read_reason

    reason = fence_rejection_reason(fence, data)
    if reason is not None:
        _warn(
            "Refused to clear an inflight journal record addressed to another "
            "incarnation (worker '%s', instance_id=%s, epoch=%s): %s"
            % (fence.worker_name, fence.instance_id, fence.epoch, reason)
        )
        return reason

    # -- the INCARNATION gate (C120) --------------------------------------
    # Checked AFTER the fence, so a record addressed elsewhere keeps reporting
    # the fence vocabulary it always did; this gate fires exactly where the
    # fence is silent -- two incarnations of the SAME conversation.
    status = data.get("status")
    if status != STATUS_CANCELLED:
        stored = InflightRecord.from_payload(data)
        if stored is not None:
            author = record_incarnation(stored, _raw_fence_axes(data))
        else:
            # Unusable record (unknown/invalid status, bad field): its own
            # recorded ``generation`` still names an author when it is there,
            # otherwise the legacy epoch rule does -- an unreadable record is
            # the strongest case for NOT deleting evidence we cannot read.
            raw_generation = data.get("generation")
            author = (
                raw_generation
                if type(raw_generation) is int
                else record_incarnation(None, _raw_fence_axes(data))
            )
        if author is not None and author != generation:
            _warn(
                "Refused to clear an inflight journal record belonging to "
                "another incarnation (worker '%s', instance_id=%s, "
                "generation %r != %r, status=%r)"
                % (
                    fence.worker_name,
                    fence.instance_id,
                    author,
                    generation,
                    status,
                )
            )
            return _REFUSAL_CLEAR_OTHER_INCARNATION_REASON % (
                author,
                generation,
                status,
            )

    try:
        target.unlink(missing_ok=True)
    except OSError as exc:
        return "cannot clear inflight journal: %s" % exc
    return None


def _reclaim_archive_stamp() -> str:
    """UTC archive stamp ``YYYYMMDDTHHMMSSZ``, derived from :func:`utcnow_iso`.

    One helper, so the archive name has exactly one source of time and a test
    can freeze it. Second resolution is deliberate: it is what makes two
    archives of the same author inside one second collide at all, which is the
    hazard amendment 3 fixes BELOW this function rather than here.
    """
    return datetime.fromisoformat(utcnow_iso()).strftime("%Y%m%dT%H%M%SZ")


def _reclaim_archive_target(worker_dir: Path, author: int) -> Optional[Path]:
    """A FREE archive path for *author* in this second, or ``None``.

    ``inflight.reclaimed.<author>.<stamp>.json``, in the SAME directory as the
    journal so the ``os.replace`` that lands it cannot cross a filesystem
    boundary. If that name is taken -- two archives of one author in one UTC
    second -- the suffix ``.2``, ``.3``, ... goes BEFORE ``.json``, because a
    second ``os.replace`` onto the same name would destroy the first archive
    silently. The search is bounded; ``None`` means the caller must refuse.
    """
    stamp = _reclaim_archive_stamp()
    base = Path(worker_dir)
    for attempt in range(1, _RECLAIM_ARCHIVE_ATTEMPTS + 1):
        suffix = "" if attempt == 1 else ".%d" % attempt
        candidate = base / (
            "%s%d.%s%s.json" % (_RECLAIM_ARCHIVE_PREFIX, author, stamp, suffix)
        )
        if not candidate.exists():
            return candidate
    return None


def reclaim_inflight(
    worker_dir: Path,
    fence: CommandFence,
    *,
    generation: int,
    expected_author: Optional[int] = None,
    reason: str,
) -> Tuple[Optional[str], Optional[str]]:
    """Archive a record this directory's living incarnation cannot own (F2b).

    THE PROBLEM THIS CURES. A worker detached mid-turn leaves a ``recoverable``
    record behind. Nothing ever reads that status as a decision input again, so
    the row sits in the slot directory for the life of the slot, and
    :func:`_refusal_for_existing` refuses every later write against it: the
    worker then runs permanently unjournalled. Until now the only cure was
    deleting a file by hand.

    WHAT IT DOES, AND WHY IT IS THIS SMALL. The record is ARCHIVED (renamed to
    ``inflight.reclaimed.<author>.<YYYYMMDDTHHMMSSZ>.json`` in the same
    directory), never deleted and never re-stamped. Nothing reads that name --
    ``journal_path`` is fixed -- so the archive is inert evidence, and a wrong
    reclaim is recoverable by hand: that is the difference between a control and
    a hazard. It is NOT re-stamped ``adopted``, because ``adopted`` claims a live
    incarnation took the turn over, which would be a lie on disk.

    Returns ``(archive_path, refusal_reason)``. Exactly one is non-None, except
    the "nothing journalled" case where both are None (already clean, idempotent
    -- the same shape :func:`clear_inflight` uses for "already clear"). NEVER
    raises: a journal operation must never fail the caller.

    THE PREDICATE IS THE GENERATION AXIS ONLY. Ownership is decided by
    :func:`record_incarnation` against the CALLER's own *generation*, which is
    the same authority adoption already trusts. Live-ness is deliberately NOT
    asked of a liveness probe (``worker_is_live`` cannot answer for a
    thread-mode predecessor and fails OPEN) nor of heartbeat age (also fails
    OPEN): a predicate that fails open must never gate an archive. If the author
    cannot be established, this REFUSES and names it.

    Refusals, in the order they are checked -- the SEVEN classes, each a
    constant so a test asserts on the vocabulary rather than on prose:
    unusable/corrupt payload (never archive evidence you cannot read); no
    incarnation on the record; the on-disk author changed between inspection and
    reclaim; the author is not strictly older than *generation*; status
    ``cancelled`` (:func:`clear_inflight` owns it); status ``inflight`` (it has
    consumers); status ``adopted`` (a live incarnation already took it over).
    ONLY ``recoverable`` is archivable -- the one class with no consumer at all.

    *expected_author* is the incumbent the CALLER inspected. When given, the
    on-disk author must equal it both before and after the double read: the
    caller archives what it inspected, never what happens to be there now.

    *reason* is the operator's own note and is only reported in the log: this
    function invents no vocabulary for why a human asked.

    TOCTOU BOUND, stated honestly. There is no lock here and none is added: the
    module's invariant is that at most ONE live incarnation writes this file at
    a time, and a lock invented in this one function would be a different
    control. The payload is therefore read TWICE -- once to decide, once inside
    the window immediately before the ``os.replace`` -- and the author must
    agree on both reads. That NARROWS the window; it does not close it. An
    honest bound beats a false claim.
    """
    worker_dir = Path(worker_dir)
    target = journal_path(worker_dir)

    # 1. Nothing journalled: already clean, and idempotent.
    data, read_reason = _read_payload(target)
    if data is None:
        if read_reason is None:
            return None, None
        # 2. Never archive evidence we cannot read -- the same rule the read
        #    path follows.
        return None, "%s (%s): %s" % (_RECLAIM_REFUSAL_UNUSABLE, target, read_reason)

    record = InflightRecord.from_payload(data)
    if record is None:
        # 2 (continued): readable JSON, unusable record. Still evidence.
        return None, "%s (%s): %s" % (
            _RECLAIM_REFUSAL_UNUSABLE,
            target,
            _MALFORMED_REASON,
        )

    # 3. Establish the author. No predicate, no archive.
    author = record_incarnation(record, _raw_fence_axes(data))
    if not isinstance(author, int):
        _warn(
            "Refused to reclaim an inflight journal record with no incarnation "
            "for worker '%s' (instance_id=%s, epoch=%s, status=%r): the author "
            "cannot be established"
            % (fence.worker_name, fence.instance_id, fence.epoch, record.status)
        )
        return None, "%s (status=%r)" % (
            _RECLAIM_REFUSAL_NO_INCARNATION,
            record.status,
        )

    # 4. TOCTOU: the caller archives what it INSPECTED.
    if expected_author is not None and author != expected_author:
        _warn(
            "Refused to reclaim an inflight journal record for worker '%s' "
            "(instance_id=%s, epoch=%s): the on-disk author changed (observed "
            "%r, found %r, status=%r)"
            % (
                fence.worker_name,
                fence.instance_id,
                fence.epoch,
                expected_author,
                author,
                record.status,
            )
        )
        return None, "%s: observed %r, found %r (status=%r)" % (
            _RECLAIM_REFUSAL_AUTHOR_CHANGED,
            expected_author,
            author,
            record.status,
        )

    # 5. The spine of the control: only a STRICTLY OLDER incarnation's record
    #    may be reclaimed. A control that cannot prove death must refuse.
    if author >= generation:
        _warn(
            "Refused to reclaim an inflight journal record for worker '%s' "
            "(instance_id=%s, epoch=%s): the record's incarnation is not older "
            "than this one (author=%r, generation=%r, status=%r)"
            % (
                fence.worker_name,
                fence.instance_id,
                fence.epoch,
                author,
                generation,
                record.status,
            )
        )
        return None, (
            "%s (author=%r, generation=%r, status=%r); a live or newer "
            "incarnation's record is never reclaimed"
            % (_RECLAIM_REFUSAL_NOT_OLDER, author, generation, record.status)
        )

    # 6. Status gate. ``recoverable`` is the ONLY archivable status; every other
    #    member of JOURNAL_STATUSES is refused above or below by name.
    status = record.status
    if status == STATUS_CANCELLED:
        return None, _RECLAIM_REFUSAL_CANCELLED
    if status == STATUS_INFLIGHT:
        return None, _RECLAIM_REFUSAL_INFLIGHT
    if status == STATUS_ADOPTED:
        return None, _RECLAIM_REFUSAL_ADOPTED
    if status != STATUS_RECOVERABLE:
        # Fail closed. Unreachable while JOURNAL_STATUSES is what it is today
        # (from_payload already rejected anything else), but a status added
        # there must be DECIDED, not inherited -- see the constant's note.
        return None, "%s (status=%r)" % (_RECLAIM_REFUSAL_UNKNOWN_STATUS, status)

    # 7. The double read: re-establish the author in the window immediately
    #    before the replace, and require it to agree with BOTH observations.
    again, again_reason = _read_payload(target)
    if again is None:
        if again_reason is None:
            # The row went away between the two reads: already clean.
            return None, None
        return None, "%s (%s): %s" % (
            _RECLAIM_REFUSAL_UNUSABLE,
            target,
            again_reason,
        )
    again_record = InflightRecord.from_payload(again)
    if again_record is None:
        return None, "%s (%s): %s" % (
            _RECLAIM_REFUSAL_UNUSABLE,
            target,
            _MALFORMED_REASON,
        )
    again_author = record_incarnation(again_record, _raw_fence_axes(again))
    if again_author != author or (
        expected_author is not None and again_author != expected_author
    ):
        _warn(
            "Refused to reclaim an inflight journal record for worker '%s' "
            "(instance_id=%s, epoch=%s): the on-disk author changed during the "
            "reclaim (observed %r, found %r, status=%r)"
            % (
                fence.worker_name,
                fence.instance_id,
                fence.epoch,
                author,
                again_author,
                again_record.status,
            )
        )
        return None, "%s: observed %r, found %r (status=%r)" % (
            _RECLAIM_REFUSAL_AUTHOR_CHANGED,
            author,
            again_author,
            again_record.status,
        )

    archive_target = _reclaim_archive_target(worker_dir, author)
    if archive_target is None:
        _warn(
            "Refused to reclaim an inflight journal record for worker '%s' "
            "(instance_id=%s, epoch=%s, author=%r): no free archive name"
            % (fence.worker_name, fence.instance_id, fence.epoch, author)
        )
        return None, _RECLAIM_ARCHIVE_COLLISION % _RECLAIM_ARCHIVE_ATTEMPTS

    try:
        os.replace(target, archive_target)
    except OSError as exc:
        return None, "cannot archive inflight journal: %s" % exc

    _warn(
        "Archived an unownable inflight journal record for worker '%s' "
        "(instance_id=%s, epoch=%s, author=%r, generation=%r, status=%r) as "
        "'%s' (%s)"
        % (
            fence.worker_name,
            fence.instance_id,
            fence.epoch,
            author,
            generation,
            status,
            archive_target.name,
            reason,
        )
    )
    return str(archive_target), None

