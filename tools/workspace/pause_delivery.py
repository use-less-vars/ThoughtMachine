"""ONE canonical pause delivery path, and an honest vocabulary for its fate.

Why this module exists
----------------------
Pause used to be written by four unrelated levers, and only the
subprocess one waited for an answer:

* ``WebAgentBridge.pause()``           -- the Pause button (WS ``pause_session``)
* ``workspace_routes.pause_worker``    -- REST ``/workers/{name}/pause``
* ``WorkerRuntimeHandle.pause()``      -- the supervisor's handle
* ``WorkerThread.pause()``             -- the worker body itself

Three of them reported success *before* anything was delivered, and one of
them (the bridge) also counted a worker that had already refused -- so the
operator's receipt described an intent, not a fact.

THE ONE PATH
------------
:func:`signal_pause` is the only code that walks the in-process worker
registry and calls ``WorkerThread.pause()``.  Every operator surface goes
through it: the REST route for one named worker (``name=``), the bridge for a
whole session (``session_id=``).  Anything that needs to pause a worker adds a
call here rather than a fifth lever.

THE VOCABULARY (one polarity, one meaning each)
-----------------------------------------------
``acknowledged``      a LIVE instance took the verb -- its own ``pause()``
                      answered ``True``, i.e. the body latched the pause.
``queued``            handed to the fenced command channel for a body in
                      another OS process: DELIVERY, not a confirmed pause.
``refused``           every matching instance declined (a stop or kill is
                      already latched): nothing can receive the command.
``no-live-instance``  nothing matched and nothing can receive the command.

``"accepted"`` is deliberately NOT in this vocabulary: accepting a request is
not delivering one (design doc §2.3), and the wire used to say "accepted" for
pauses that no instance ever saw.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

# S2: the one arity normaliser / narrowing predicate for registry keys.
from tools.workspace.worker_registry import key_matches, key_parts as _registry_key_parts

#: A live in-process instance took the verb (``pause()`` answered ``True``).
ACKNOWLEDGED = "acknowledged"
#: Handed to the fenced command channel for a body in another OS process.
QUEUED = "queued"
#: Every matching instance declined (stop/kill already latched).
REFUSED = "refused"
#: Nothing matched and nothing can receive the command.
NO_LIVE_INSTANCE = "no-live-instance"

#: The four fates a pause can have, most-delivered first.  Exhaustive: a new
#: status must be added here, so the text mapping below cannot fall behind.
PAUSE_STATUSES = (ACKNOWLEDGED, QUEUED, REFUSED, NO_LIVE_INSTANCE)

#: The phrase that starts every pause receipt the operator sees.
_PAUSE_PREFIX = "\u23f8"


@dataclass(frozen=True)
class PauseReceipt:
    """What one worker instance did with the verb."""

    worker_name: str
    instance_id: int
    accepted: bool
    reason: str = ""

    def as_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "worker_name": self.worker_name,
            "instance_id": self.instance_id,
        }
        if not self.accepted and self.reason:
            out["reason"] = self.reason
        return out


@dataclass(frozen=True)
class PauseOutcome:
    """The fate of one pause request, as the operator must be told it."""

    status: str
    in_process: bool = False
    workers_paused: Tuple[PauseReceipt, ...] = ()
    workers_refused: Tuple[PauseReceipt, ...] = ()
    #: How the verb left this process: "in-process", "runtime", "channel",
    #: "none".
    delivery: str = "none"
    detail: str = ""

    @property
    def delivered(self) -> bool:
        """True only when a receiver actually took (or can still take) it."""
        return self.status in (ACKNOWLEDGED, QUEUED)

    def as_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "status": self.status,
            "delivered": self.delivered,
            "in_process": self.in_process,
            "delivery": self.delivery,
            "workers_paused": [r.as_dict() for r in self.workers_paused],
            "workers_refused": [r.as_dict() for r in self.workers_refused],
        }
        if self.detail:
            out["detail"] = self.detail
        return out


def _registry():
    """The live in-process worker registry (the ONE source of live bodies).

    This is the DEFAULT of the injection seam on :func:`signal_pause`, so the
    behaviour without an explicit registry is unchanged.  A caller that holds
    its own module-global registry (``web_ui/backend/bridge.py``,
    ``web_ui/backend/workspace_routes.py``) passes it explicitly: those globals
    can be rebound (tests, alternative wiring), and a pause must see the
    registry its own caller would have iterated.
    """
    from tools.workspace.worker_thread import _registry_lock, _worker_registry

    return _worker_registry, _registry_lock


def signal_pause(
    session_id: Optional[str] = None,
    *,
    name: Optional[str] = None,
    instance_id: Optional[int] = None,
    manual_only: bool = True,
    registry: Optional[Dict[Any, Any]] = None,
    lock: Optional[Any] = None,
) -> Tuple[List[PauseReceipt], List[PauseReceipt]]:
    """Signal every matching in-process worker; classify by its OWN verdict.

    ``session_id=None`` matches every session (the REST route resolves the
    worker by name); ``name=None`` matches every worker of the session (the
    bridge's session-wide pause).

    The registry snapshot is taken under the lock and the workers are signalled
    OUTSIDE it: ``pause()`` touches the worker's status file, so signalling
    while holding the registry lock can self-block against a status writer in
    this same process.  Snapshot order is preserved, so the reported order is
    deterministic.

    ``registry``/``lock`` are an explicit injection seam: ``None`` (the
    default) means the thread module's own registry and lock, which is what
    every caller got before the seam existed.  A caller with a module global of
    its own passes it here.

    Returns ``(accepted, refused)`` receipts.  A worker whose ``pause()``
    raises is REFUSED, not skipped: the exception is the reason.
    """
    if registry is None or lock is None:
        default_registry, default_lock = _registry()
        if registry is None:
            registry = default_registry
        if lock is None:
            lock = default_lock
    matched: List[Tuple[Any, Any, Any]] = []
    if registry is not None and lock is not None:
        with lock:
            for key, thread in list(registry.items()):
                if not isinstance(key, tuple):  # pragma: no cover - defensive
                    continue
                # S2: key_parts() owns the arity normalisation, key_matches()
                # the name/instance narrowing.
                sid, wname, tid, _key_workspace_id = _registry_key_parts(key)
                # The session axis stays a RAW compare on purpose: key_matches()
                # normalises it (``session_id or ""``), so an explicitly EMPTY
                # scope would start matching None-session keys, which the bare
                # compare never did.  ``None`` still means "do not narrow".
                if session_id is not None and sid != session_id:
                    continue
                if not key_matches(key, worker_name=name, instance_id=instance_id):
                    continue
                matched.append((wname, tid, thread))

    accepted: List[PauseReceipt] = []
    refused: List[PauseReceipt] = []
    for wname, tid, thread in matched:
        reason = ""
        try:
            # Operator-owned pause: a later query must not silently release it.
            verdict = thread.pause(manual_only=manual_only)
        except Exception as exc:  # noqa: BLE001 - the exception IS the refusal
            verdict = False
            reason = f"worker raised on pause: {exc}"
        if verdict is False:
            refused.append(
                PauseReceipt(wname, tid, False, reason or "worker is no longer live")
            )
        else:
            accepted.append(PauseReceipt(wname, tid, True))
    return accepted, refused


def pause_session_workers(
    session_id: Optional[str],
    *,
    manual_only: bool = True,
    registry: Optional[Dict[Any, Any]] = None,
    lock: Optional[Any] = None,
) -> PauseOutcome:
    """Session-wide pause: the Pause button's path (``pause_session``)."""
    accepted, refused = signal_pause(
        session_id, manual_only=manual_only, registry=registry, lock=lock
    )
    if accepted:
        return PauseOutcome(
            status=ACKNOWLEDGED,
            in_process=True,
            workers_paused=tuple(accepted),
            workers_refused=tuple(refused),
            delivery="in-process",
        )
    if refused:
        return PauseOutcome(
            status=REFUSED,
            in_process=True,
            workers_refused=tuple(refused),
            delivery="in-process",
            detail="every matching worker instance refused the pause",
        )
    return PauseOutcome(
        status=NO_LIVE_INSTANCE,
        delivery="none",
        detail="no registered worker instance",
    )


def pause_status_text(outcome: Optional[PauseOutcome]) -> str:
    """The operator-facing receipt for ``outcome`` (WS ``status_message.text``).

    One fate, one sentence; the text never claims a pause that was not
    delivered.  The ``no-live-instance`` receipt is the pinned idle string
    (``tests/integration/test_state_transitions.py::
    test_ws_pause_session_status_only``): an idle session has nothing to pause,
    so the press is a receipt and the machine-readable ``status`` field on the
    frame carries the fact that nothing was running.
    """
    if outcome is None:
        return f"{_PAUSE_PREFIX} Pausing\u2026"
    if outcome.status == ACKNOWLEDGED:
        paused = len(outcome.workers_paused)
        if paused:
            noun = "worker" if paused == 1 else "workers"
            text = f"{_PAUSE_PREFIX} Paused {paused} {noun}."
        else:
            text = f"{_PAUSE_PREFIX} Paused."
        extra = len(outcome.workers_refused)
        if extra:
            text += f" {extra} refused (already stopping)."
        return text
    if outcome.status == QUEUED:
        return f"{_PAUSE_PREFIX} Pause queued for delivery\u2026"
    if outcome.status == REFUSED:
        return (
            f"{_PAUSE_PREFIX} Pause refused \u2014 the worker is shutting down; "
            "nothing was paused."
        )
    if outcome.status == NO_LIVE_INSTANCE:
        return f"{_PAUSE_PREFIX} Pausing\u2026"
    raise ValueError(f"unknown pause status: {outcome.status!r}")
