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
