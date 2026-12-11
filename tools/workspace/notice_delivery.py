"""ONE canonical delivery path for system notices, and an honest vocabulary.

Why this module exists
----------------------
A "system notice" is the ADVISORY half of a control action: a permission write
is *enforced* by the tool gate on every call, but the notice is what tells the
running agent that its capabilities changed.  It used to be delivered only by
``WebAgentBridge.inject_system_notice``, and whenever the bridge could not
append right then the notice was simply DROPPED.  There were three silent
exits, each a place that decided "not right now" and returned:

* ``web_ui/backend/session_routes.py`` -- no live bridge for the session:
  ``return``.  No queue, no record, no trace.
* ``web_ui/backend/bridge.py`` -- a bridge holding no live session:
  ``log(DEBUG); return False``.  A bare ``False`` nobody reads.
* ``web_ui/backend/session_routes.py`` -- a broken bridge:
  ``except Exception: log(WARNING)``.  One warning line, then nothing.

Enforcement that binds plus advice that vanishes is worse than neither: the
agent keeps planning against the old picture while every call is judged by the
new one.

THE ONE PATH
------------
:func:`deliver_system_notice` is the only code that decides a notice's fate.
A caller answers exactly ONE question -- "do I have something that can append
this right now?" -- by passing a ``deliver`` callable or ``None``.  Callers
never queue, never log-and-return, and never answer a bare boolean.

``deliver(text, kind)`` is a *sink*: append the row and return
:data:`DELIVERED`.  A sink that cannot append right now raises
:class:`NoticeUndeliverable` (or anything else); that is its answer to the
question, not an error to be swallowed.

THE VOCABULARY
--------------
``delivered``  a live session holds the row: the agent's next turn reads it.
``queued``     it could not be appended now, so it WAITS in this module's queue
               (:func:`pending_notices`) and the runtime DRAINS it on the
               session's next turn (:func:`drain_notices`) -- a stored row, not
               a promise.
``refused``    it can be neither delivered nor queued (no session id to key the
               queue on, a non-string notice, an unusable sink): logged at
               ERROR with :data:`REFUSAL_MARKER` and RETURNED as ``refused``.

There is deliberately no ``acknowledged`` here -- the pause path's word for "a
live instance latched the verb".  A notice has no instance to latch it, so the
two success fates are exactly "in the transcript now" and "waiting to be".

STRICTNESS
----------
Every guard is a real-type guard: :func:`_real_str` accepts only a real,
non-blank ``str``.  Deliberately not truthiness -- a ``MagicMock`` is truthy
and would sail through ``if text:``, which is how the pause path once accepted
test doubles as real deliveries.  A sink verdict is trusted ONLY when it is a
real ``str`` equal to :data:`DELIVERED`; anything else is "not a fate" and the
notice is queued instead of being counted delivered.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from agent.control_ledger import record, root_here

# The worker job registry is where finished jobs leave their result; the
# projection at the bottom of this module reads it.  Top-level import: the
# registry imports nothing from here, so there is no cycle.
from tools.workspace.job_registry import _get_worker_job_registry

logger = logging.getLogger(__name__)

#: A live session holds the row; the agent's next turn reads it.
DELIVERED = "delivered"
#: Waiting in this module's queue for the session's next turn.
QUEUED = "queued"
#: Neither deliverable nor queueable -- and said so, loudly.
REFUSED = "refused"

#: The three fates a notice can have.  Exhaustive: a new status must be added
#: here, so the ledger and the refusal path cannot fall behind the vocabulary.
NOTICE_STATUSES = (DELIVERED, QUEUED, REFUSED)

#: Ledger ``kind`` for a notice receipt (``agent/control_ledger.py``).
LEDGER_KIND = "system_notice"

#: The greppable marker every refusal carries.  ``grep SYSTEM\\ NOTICE\\ REFUSED``
#: finds every notice that reached nobody.
REFUSAL_MARKER = "SYSTEM NOTICE REFUSED"

#: A queued notice is retried on this many turns before it is dropped with an
#: ERROR naming the loss.  A queue that retries forever is a memory leak; a
#: queue that drops quietly is the silent loss this module exists to remove.
MAX_DRAIN_ATTEMPTS = 3


class NoticeUndeliverable(RuntimeError):
    """A delivery sink cannot append the notice right now.

    Raised by the sink, caught by :func:`deliver_system_notice`, turned into
    ``queued``.  It is the sink's *answer*, not a failure of the control.
    """


@dataclass(frozen=True)
class QueuedNotice:
    """One notice waiting for the session's next turn."""

    session_id: str
    kind: str
    text: str
    #: How many delivery attempts have already failed.  Starts at 0.
    attempts: int = 0


@dataclass(frozen=True)
class NoticeOutcome:
    """The fate of one notice, as the operator must be told it."""

    status: str
    session_id: Optional[str] = None
    kind: str = ""
    detail: str = ""
    #: How many notices are waiting for this session AFTER this call.
    queued: int = 0

    @property
    def delivered(self) -> bool:
        """True only when a live session actually holds the row now."""
        return self.status == DELIVERED

    @property
    def pending(self) -> bool:
        """True only when the notice is waiting for the next turn."""
        return self.status == QUEUED

    def as_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "status": self.status,
            "delivered": self.delivered,
            "pending": self.pending,
            "queued": self.queued,
        }
        if self.session_id:
            out["session_id"] = self.session_id
        if self.kind:
            out["kind"] = self.kind
        if self.detail:
            out["detail"] = self.detail
        return out


# Notices waiting for their session's next turn, keyed by session id.  Process
# wide on purpose: the notice must outlive the call that produced it (usually a
# REST route in another thread) and be picked up by whichever bridge next holds
# that session.
_pending: Dict[str, List[QueuedNotice]] = {}
_pending_lock = threading.RLock()


def _real_str(value: Any) -> bool:
    """True only for a REAL, non-blank ``str`` -- never for a truthy double.

    See the STRICTNESS note in the module docstring: ``bool`` truthiness is
    exactly the guard a ``MagicMock`` satisfies, so it is not used here.
    """
    return isinstance(value, str) and value.strip() != ""


def _depth(session_id: str) -> int:
    """How many notices are waiting for *session_id* right now."""
    with _pending_lock:
        return len(_pending.get(session_id) or ())


def enqueue_notice(session_id: Any, text: Any, kind: Any) -> bool:
    """Queue one notice for *session_id*'s next turn.

    Returns ``True`` when the notice is stored, ``False`` when it cannot be --
    there is no session id to key the queue on, or the notice is not a real
    string.  A ``False`` here is what makes the caller REFUSE.
    """
    if not _real_str(session_id) or not _real_str(text) or not _real_str(kind):
        logger.error(
            "%s: cannot queue notice (session_id=%r kind=%r text=%s) -- no real "
            "session to key the queue on; the agent will NOT be told",
            REFUSAL_MARKER,
            session_id,
            kind,
            type(text).__name__,
        )
        return False
    queued = QueuedNotice(str(session_id), str(kind), str(text))
    with _pending_lock:
        _pending.setdefault(queued.session_id, []).append(queued)
        depth = len(_pending[queued.session_id])
    logger.warning(
        "system notice QUEUED for session=%s kind=%s (waiting=%d) -- it is "
        "delivered on that session's next turn",
        queued.session_id,
        queued.kind,
        depth,
    )
    return True


def pending_notices(session_id: Any) -> Tuple[QueuedNotice, ...]:
    """Snapshot of the notices waiting for *session_id* (oldest first)."""
    if not _real_str(session_id):
        return ()
    with _pending_lock:
        return tuple(_pending.get(str(session_id)) or ())


def pending_notice_count(session_id: Any = None) -> int:
    """How many notices are waiting -- for one session, or for the process."""
    with _pending_lock:
        if session_id is None:
            return sum(len(items) for items in _pending.values())
        if not _real_str(session_id):
            return 0
        return len(_pending.get(str(session_id)) or ())


def clear_pending_notices(session_id: Any = None) -> None:
    """Drop queued notices.  TESTS ONLY -- production drains, never discards."""
    with _pending_lock:
        if session_id is None:
            _pending.clear()
        elif _real_str(session_id):
            _pending.pop(str(session_id), None)


def _record(
    status: str,
    *,
    notice_kind: Any,
    session_id: Any,
    workspace_id: Any,
    detail: str,
    actor: Any,
) -> None:
    """Write the fate to the control ledger (never raises -- see its contract)."""
    record(
        LEDGER_KIND,
        actor=actor,
        target=str(session_id) if _real_str(session_id) else None,
        reason=detail or None,
        root=root_here(),
        outcome=status,
        session_id=str(session_id) if _real_str(session_id) else None,
        workspace_id=str(workspace_id) if _real_str(workspace_id) else None,
        extra={
            "notice_kind": notice_kind if _real_str(notice_kind) else None,
            "status": status,
        },
    )


def _refuse(
    *,
    session_id: Any,
    kind: Any,
    workspace_id: Any,
    actor: Any,
    detail: str,
) -> NoticeOutcome:
    """REFUSE: log an ERROR nobody can miss, record it, and say so."""
    logger.error(
        "%s: %s (session_id=%r kind=%r) -- nothing was delivered and nothing "
        "was queued, so the agent will NOT be told",
        REFUSAL_MARKER,
        detail,
        session_id,
        kind,
    )
    _record(
        REFUSED,
        notice_kind=kind,
        session_id=session_id,
        workspace_id=workspace_id,
        detail=detail,
        actor=actor,
    )
    return NoticeOutcome(
        status=REFUSED,
        session_id=str(session_id) if _real_str(session_id) else None,
        kind=str(kind) if _real_str(kind) else "",
        detail=detail,
    )


def deliver_system_notice(
    *,
    session_id: Any,
    text: Any,
    kind: Any,
    workspace_id: Any = None,
    deliver: Optional[Callable[[str, str], Any]] = None,
    actor: Any = "operator",
) -> NoticeOutcome:
    """Deliver ONE system notice, or queue it, or refuse it -- never drop it.

    Args:
        session_id: The session the notice belongs to.  It keys the queue, so a
            real ``str`` is required to queue: without one a notice could be
            stored but never drained, which is the silent loss again.
        text: The notice body.
        kind: The notice kind (``"permissions_changed"``, ...).
        workspace_id: Owning workspace, for the ledger line (and the ledger's
            own fail-closed scope rule reuses it).
        deliver: The sink -- ``deliver(text, kind) -> `` a real ``str`` status.
            ``None`` when the caller has nothing that can append right now, in
            which case the notice is queued for the next turn.
        actor: Who triggered the notice, for the ledger.

    Returns:
        A :class:`NoticeOutcome` whose ``status`` is one of
        :data:`NOTICE_STATUSES`.  Never raises: a notice must not fail the
        control action that produced it.
    """
    if not _real_str(session_id):
        return _refuse(
            session_id=session_id,
            kind=kind,
            workspace_id=workspace_id,
            actor=actor,
            detail=(
                "no usable session id to key a queue on (got "
                f"{type(session_id).__name__}: {session_id!r})"
            ),
        )
    if not _real_str(text):
        return _refuse(
            session_id=session_id,
            kind=kind,
            workspace_id=workspace_id,
            actor=actor,
            detail=f"notice text is not a non-empty str (got {type(text).__name__})",
        )
    if not _real_str(kind):
        return _refuse(
            session_id=session_id,
            kind=kind,
            workspace_id=workspace_id,
            actor=actor,
            detail=f"notice kind is not a non-empty str (got {type(kind).__name__})",
        )

    detail = ""
    if deliver is not None and callable(deliver):
        verdict: Any = None
        try:
            verdict = deliver(text, kind)
        except NoticeUndeliverable as exc:
            detail = f"cannot be delivered now: {exc}"
        except Exception as exc:  # noqa: BLE001 - the sink's failure IS the answer
            detail = f"delivery sink raised {type(exc).__name__}: {exc}"
            logger.warning(
                "system notice: sink failed for session=%s kind=%s (%s) -- "
                "queueing it for the next turn instead",
                session_id,
                kind,
                detail,
            )
        else:
            # STRICT: only a real str in the vocabulary counts.  A MagicMock
            # verdict (or a bare True/None from an old bridge) is "not a fate".
            if _real_str(verdict) and verdict == DELIVERED:
                _record(
                    DELIVERED,
                    notice_kind=kind,
                    session_id=session_id,
                    workspace_id=workspace_id,
                    detail="",
                    actor=actor,
                )
                return NoticeOutcome(
                    status=DELIVERED,
                    session_id=str(session_id),
                    kind=str(kind),
                    queued=_depth(str(session_id)),
                )
            detail = f"delivery sink answered {verdict!r}, which is not a fate"
    else:
        detail = "no live session to append to"

    if enqueue_notice(session_id, text, kind):
        _record(
            QUEUED,
            notice_kind=kind,
            session_id=session_id,
            workspace_id=workspace_id,
            detail=detail,
            actor=actor,
        )
        return NoticeOutcome(
            status=QUEUED,
            session_id=str(session_id),
            kind=str(kind),
            detail=detail,
            queued=_depth(str(session_id)),
        )

    return _refuse(
        session_id=session_id,
        kind=kind,
        workspace_id=workspace_id,
        actor=actor,
        detail=f"cannot be delivered ({detail}) and cannot be queued",
    )


def drain_notices(
    session_id: Any,
    *,
    workspace_id: Any = None,
    deliver: Optional[Callable[[str, str], Any]] = None,
    actor: Any = "operator",
) -> List[NoticeOutcome]:
    """Deliver every notice queued for *session_id* -- the NEXT TURN's step.

    Call this where a turn begins (the bridge does, on bind and before it
    submits the next query).  Each notice is offered to *deliver*; a notice that
    still cannot be delivered is put BACK in the queue with its attempt count
    raised, and dropped (with an ERROR naming the loss) only after
    :data:`MAX_DRAIN_ATTEMPTS`.

    Returns:
        One outcome per notice that was waiting -- in queue order.  ``[]`` when
        nothing was queued, or when there is no sink to drain into (the queue is
        then left intact and the ERROR says so: a drain that empties a queue it
        could not deliver from would BE the silent loss).
    """
    if not _real_str(session_id):
        logger.error(
            "%s: drain asked for session_id=%r -- no session to drain",
            REFUSAL_MARKER,
            session_id,
        )
        return []
    session_key = str(session_id)

    if deliver is None or not callable(deliver):
        depth = _depth(session_key)
        if depth:
            logger.error(
                "%s: %d notice(s) are queued for session=%s but there is no "
                "delivery sink -- they stay queued",
                REFUSAL_MARKER,
                depth,
                session_key,
            )
        return []

    with _pending_lock:
        waiting = _pending.pop(session_key, [])

    outcomes: List[NoticeOutcome] = []
    for notice in waiting:
        verdict: Any = None
        try:
            verdict = deliver(notice.text, notice.kind)
        except Exception as exc:  # noqa: BLE001 - one notice must not block the rest
            verdict = exc
        if _real_str(verdict) and verdict == DELIVERED:
            _record(
                DELIVERED,
                notice_kind=notice.kind,
                session_id=session_key,
                workspace_id=workspace_id,
                detail="drained from the queue",
                actor=actor,
            )
            outcomes.append(
                NoticeOutcome(
                    status=DELIVERED,
                    session_id=session_key,
                    kind=notice.kind,
                    detail="drained from the queue",
                    queued=_depth(session_key),
                )
            )
            continue

        attempts = notice.attempts + 1
        if attempts >= MAX_DRAIN_ATTEMPTS:
            logger.error(
                "%s: dropping 1 queued notice for session=%s after %d "
                "delivery attempt(s) (last answer: %r) -- the agent was never "
                "told",
                REFUSAL_MARKER,
                session_key,
                attempts,
                verdict,
            )
            _record(
                REFUSED,
                notice_kind=notice.kind,
                session_id=session_key,
                workspace_id=workspace_id,
                detail=(
                    f"dropped after {attempts} failed delivery attempt(s): "
                    f"{verdict!r}"
                ),
                actor=actor,
            )
            outcomes.append(
                NoticeOutcome(
                    status=REFUSED,
                    session_id=session_key,
                    kind=notice.kind,
                    detail=(
                        f"dropped after {attempts} failed delivery attempt(s): "
                        f"{verdict!r}"
                    ),
                    queued=_depth(session_key),
                )
            )
            continue

        with _pending_lock:
            _pending.setdefault(session_key, []).append(
                QueuedNotice(notice.session_id, notice.kind, notice.text, attempts)
            )
        logger.error(
            "%s: delivery attempt %d failed for session=%s kind=%s (%r) -- the "
            "notice is still queued",
            REFUSAL_MARKER,
            attempts,
            session_key,
            notice.kind,
            verdict,
        )
        _record(
            QUEUED,
            notice_kind=notice.kind,
            session_id=session_key,
            workspace_id=workspace_id,
            detail=f"delivery attempt {attempts} failed: {verdict!r}",
            actor=actor,
        )
        outcomes.append(
            NoticeOutcome(
                status=QUEUED,
                session_id=session_key,
                kind=notice.kind,
                detail=f"delivery attempt {attempts} failed: {verdict!r}",
                queued=_depth(session_key),
            )
        )
    return outcomes


# ---------------------------------------------------------------------------
# SLICE 3: worker completions projected into ONE notice per turn
# ---------------------------------------------------------------------------
# The registry (``tools/workspace/job_registry.py``) records every finish, but
# nobody reads it: a background worker that ends while the user is away writes
# its result into a log the agent never looks at.  The projection below is what
# turns "N unreported completions" into ONE advisory row in the transcript, at
# the turn boundary, alongside the queued notices the bridge already drains.
#
# Exactly-once at the NOTICE level: a per-session cursor remembers the highest
# completion ``seq`` already projected, and it moves only when the notice
# reached a fate that keeps it (``delivered`` or ``queued``).  A refused
# projection leaves the cursor where it was, so the same completions are
# offered again on the next turn instead of vanishing.

#: The notice kind for a projected set of worker-job completions.
COMPLETION_NOTICE_KIND = "worker_completed"

#: How many completions one notice names before it summarises the rest.
COMPLETION_MAX_LISTED = 10

#: Highest completion ``seq`` already projected, per session key.  Guarded by
#: :data:`_pending_lock` -- the same lock the notice queue uses, so a cursor
#: read/modify/write cannot interleave with a drain.
_completion_cursors: Dict[str, int] = {}

#: Highest UNATTRIBUTED completion ``seq`` already reported in each session's
#: log, per session key.  LOG-ONLY STATE, NEVER DELIVERY STATE: it exists so
#: the "N job(s) carry no session id" line is written once per completion
#: instead of once per turn forever (an unattributed entry sits above every
#: session's cursor permanently, so a plain ``if unattributed:`` would repeat).
#: Nothing here may influence the projection, the notice body or
#: :data:`_completion_cursors` -- it decides whether a log line is written and
#: nothing else.  Guarded by :data:`_pending_lock`.
_unattributed_reported: Dict[str, int] = {}


def _compose_completion_text(entries: List[dict], max_listed: Any) -> str:
    """Render the completion entries as the body of ONE system notice.

    Plain prose, one line per completion, followed by where to read the actual
    results.  The notice is ADVISORY: it names what finished, never the result
    itself -- the result stays in the registry, which is the only place it can
    be read without loss.
    """
    try:
        limit = int(max_listed)
    except (TypeError, ValueError):
        limit = COMPLETION_MAX_LISTED
    listed = entries[: limit] if limit >= 0 else []
    lines = [
        f"{len(entries)} worker job(s) reached a terminal state since your "
        f"last turn:"
    ]
    for entry in listed:
        worker = entry.get("worker_name") or "worker"
        status = entry.get("status") or "terminal"
        completed_at = entry.get("completed_at") or "unknown time"
        line = f"- {worker} ({status}) at {completed_at}"
        instance_id = entry.get("instance_id")
        if _real_str(instance_id):
            line += f", instance {instance_id}"
        lines.append(line)
    hidden = len(entries) - len(listed)
    if hidden > 0:
        lines.append(f"- and {hidden} more")
    lines.append(
        "Read their results with the Worker tool (job_status / check) before "
        "planning -- the job ids are in the worker job registry."
    )
    return "\n".join(lines)


def completions_cursor(session_id: Any) -> int:
    """Return the highest completion ``seq`` already projected for a session.

    ``0`` means "nothing projected yet", which is also what an unusable
    ``session_id`` answers -- a non-string session has no cursor to read.
    """
    if not _real_str(session_id):
        return 0
    with _pending_lock:
        return _completion_cursors.get(str(session_id), 0)


def reset_completions_cursor(session_id: Any) -> None:
    """Forget a session's completion cursor, and its log watermark with it.

    TESTS ONLY: production code must never rewind a cursor, because that is
    exactly the duplicate-notice it exists to prevent.  The watermark is
    cleared alongside it so a test starts from a silent log as well as from
    an unprojected registry; clearing it cannot change a delivery decision.
    """
    if not _real_str(session_id):
        return
    with _pending_lock:
        _completion_cursors.pop(str(session_id), None)
        _unattributed_reported.pop(str(session_id), None)


def reset_unattributed_report(session_id: Any) -> None:
    """Forget which unattributed completions a session has already been told about.

    TESTS ONLY, LOG-ONLY: this map never feeds a delivery decision, so
    clearing it changes what is written to the log and nothing else.
    """
    if not _real_str(session_id):
        return
    with _pending_lock:
        _unattributed_reported.pop(str(session_id), None)


def deliver_completion_notices(
    session_id: Any,
    *,
    workspace_id: Any = None,
    registry: Any = None,
    deliver: Optional[Callable[[str, str], Any]] = None,
    actor: Any = "worker",
    max_listed: Any = COMPLETION_MAX_LISTED,
) -> List[NoticeOutcome]:
    """Project this session's unreported worker completions into ONE notice.

    The turn boundary's second job: :func:`drain_notices` empties the notice
    queue, this reads the worker job registry and announces what finished
    while nobody was listening.  One call, at most one notice.

    THE ATTRIBUTION RULE (a contract, not a heuristic)
    --------------------------------------------------
    A notice announces ONLY the completions that carry THIS session's id.  A
    completion with no session id, or with another session's id, is never
    projected -- not into this session's transcript and not into any other's.
    The registry's own per-session read is fail-safe ("never deny what cannot
    be attributed") and keeps unattributed entries: that rule is right for a
    READ and wrong for a PUSH.  A notice actively interrupts somebody's
    conversation, so one session's work must never be announced in another
    session's turn, and an unattributed job must not be announced to whoever
    happens to take the next turn.

    Tightening it loses nothing: the unattributed records come from the
    synchronous/blocking paths, where the result was already returned inline to
    the caller that awaited it, and every completion -- attributed or not --
    stays readable through the ``job_status`` surface and the slice-1 unread
    counter.

    Args:
        session_id: The session whose turn is starting.  Unusable (non-string,
            blank) answers ``[]``: there is no cursor to key on.
        workspace_id: Owning workspace, for the ledger line.
        registry: The worker job registry to read.  Defaults to the process
            singleton (``job_registry._get_worker_job_registry``).
        deliver: The sink, exactly as :func:`deliver_system_notice` takes it.
            ``None`` means "nothing can append now" and the notice is queued
            for a later turn.
        actor: Who triggered the notice, for the ledger.
        max_listed: How many completions the body names before "and N more".

    Returns:
        ``[]`` when there was nothing to say (no side effect at all), else a
        one-element list holding the :class:`NoticeOutcome` of the projection.

    Exactly-once: the cursor advances to the highest projected ``seq`` ONLY
    when the outcome is :data:`DELIVERED` or :data:`QUEUED` -- both keep the
    text (in the transcript, or in the queue that the next drain empties), so
    the same completions are never announced twice.  A :data:`REFUSED`
    projection, or an exception escaping the delivery path, leaves the cursor
    untouched and the completions stay pending for the next turn.

    Residual gap (unchanged by this slice): :func:`drain_notices` pops the
    queue BEFORE calling the sink, so a crash in that window loses a QUEUED
    notice.  This projection does not widen that window and does not fix it.

    The registry log is in-process memory only: a backend restart forgets the
    completions AND the cursors together, so this cannot promise durability.
    That is slice 4's problem, not this function's.
    """
    if not _real_str(session_id):
        return []
    session_key = str(session_id)

    if registry is None:
        try:
            registry = _get_worker_job_registry()
        except Exception as exc:  # noqa: BLE001 - a missing registry must not break the turn
            logger.error(
                "%s: no worker job registry to read completions from for "
                "session=%s (%s: %s) -- the agent will NOT be told what "
                "finished",
                REFUSAL_MARKER,
                session_key,
                type(exc).__name__,
                exc,
            )
            return []

    cursor = completions_cursor(session_key)
    try:
        # The WHOLE log, then an explicit partition here.  ``session_id=...``
        # would hand the choice to the registry's fail-safe read rule, which
        # keeps unattributed entries -- see THE ATTRIBUTION RULE above.
        all_entries = registry.completions_since(cursor, session_id=None)
    except Exception as exc:  # noqa: BLE001 - reading the log is advisory
        logger.error(
            "%s: cannot read worker completions for session=%s (%s: %s) -- the "
            "agent will NOT be told what finished this turn",
            REFUSAL_MARKER,
            session_key,
            type(exc).__name__,
            exc,
        )
        return []

    all_entries = [entry for entry in (all_entries or []) if isinstance(entry, dict)]
    mine = [
        entry
        for entry in all_entries
        if (entry.get("session_id") or "") == session_key
    ]
    unattributed = [
        entry for entry in all_entries if not (entry.get("session_id") or "")
    ]
    foreign = len(all_entries) - len(mine) - len(unattributed)

    # LOG GUARD ONLY -- not delivery state.  An unattributed entry is never
    # covered by any session's cursor, so it sits above the cursor forever and
    # this line would repeat on every turn.  Report each one once per session,
    # then stay quiet; the projection below does not read this watermark.
    with _pending_lock:
        reported_seq = _unattributed_reported.get(session_key, 0)
    unreported = [
        entry for entry in unattributed if int(entry.get("seq") or 0) > reported_seq
    ]
    if unreported:
        logger.info(
            "worker completions: %d NEW terminal job(s) carry no session id, so "
            "they are NOT projected into any session's transcript -- they stay "
            "readable through job_status",
            len(unreported),
        )
        with _pending_lock:
            _unattributed_reported[session_key] = max(
                _unattributed_reported.get(session_key, 0),
                max(int(entry.get("seq") or 0) for entry in unreported),
            )
    if foreign:
        logger.debug(
            "worker completions: %d terminal job(s) after cursor=%d belong to "
            "another session -- not announced here",
            foreign,
            cursor,
        )

    if not mine:
        logger.debug(
            "worker completions: nothing attributable to session=%s "
            "(cursor=%d, mine=0, unattributed=%d, foreign=%d)",
            session_key,
            cursor,
            len(unattributed),
            foreign,
        )
        return []

    entries = mine

    text = _compose_completion_text(entries, max_listed)
    try:
        outcome = deliver_system_notice(
            session_id=session_key,
            text=text,
            kind=COMPLETION_NOTICE_KIND,
            workspace_id=workspace_id,
            deliver=deliver,
            actor=actor,
        )
    except Exception as exc:  # noqa: BLE001 - the turn must survive a broken sink
        logger.error(
            "%s: completion projection for session=%s raised %s: %s -- the "
            "cursor stays at %d, so the %d completion(s) are offered again on "
            "the next turn",
            REFUSAL_MARKER,
            session_key,
            type(exc).__name__,
            exc,
            cursor,
            len(entries),
        )
        return []

    if outcome.status in (DELIVERED, QUEUED):
        highest = max(int(entry.get("seq") or 0) for entry in entries)
        with _pending_lock:
            _completion_cursors[session_key] = max(
                _completion_cursors.get(session_key, 0), highest
            )
        logger.info(
            "worker completions: projected %d terminal job(s) for session=%s "
            "as ONE %s notice (%s, cursor %d -> %d)",
            len(entries),
            session_key,
            COMPLETION_NOTICE_KIND,
            outcome.status,
            cursor,
            _completion_cursors[session_key],
        )
        return [outcome]

    logger.error(
        "%s: completion notice for session=%s was REFUSED (%s) -- the cursor "
        "stays at %d, so the %d completion(s) are offered again on the next "
        "turn",
        REFUSAL_MARKER,
        session_key,
        outcome.detail,
        cursor,
        len(entries),
    )
    return [outcome]
