"""Per-THREAD turn-cancellation primitives (no process-global state).

``WorkerThread`` binds its own ``_turn_cancel`` event for the duration of a
turn, so nothing here is shared between workers or between threads: a cancel
raised by one worker can never reach another worker's tools.

Alongside the turn token, this module carries a per-thread REFERENCE to the
SHARED pause event (``bind_pause_event``).  That reference is deliberately not
a private token: the pause is raised on the owning thread (the bridge / the
controller), while the tool that must wake is blocked on a DIFFERENT thread.
``interrupt()`` is thread-local and can never reach a thread blocked inside a
tool, so the only signal that can cross that boundary is a shared object both
sides already hold.

Consumers import these names from ``tools.sleep_tool`` (which re-exports
them) or from here directly.
"""

from __future__ import annotations

import threading
from typing import Any, Dict, Optional

# Per-THREAD cancellation holder.
_tls = threading.local()


def bind_turn_cancel(event: threading.Event) -> None:
    """Bind *event* as the cancellation token of the CURRENT thread.

    A turn boundary also DROPS this thread's leftover exec-interrupt receipt
    (see :func:`publish_exec_interrupt`): a receipt belongs to the turn that
    produced it, so a kill from an earlier turn can never be read as this
    turn's evidence.
    """
    _tls.event = event
    _tls.reason = None
    clear_exec_interrupts(threading.get_ident())


def unbind() -> None:
    """Drop the current thread's binding (owning worker calls this at turn end).

    The thread's FALLBACK token is cleared as well, so that an ``interrupt()``
    issued while no turn event was bound cannot stay set forever and poison the
    thread's later work (the next turn of the same worker, or any direct
    unbound call).  Only the fallback is cleared: a token the worker actually
    bound belongs to the caller and is never touched here.

    The pause binding is dropped too (the reference, not the event): the
    caller's pause event is never set or cleared here -- it is owned by the
    controller, and this module holds only a reference to it.
    """
    _tls.event = None
    _tls.reason = None
    _tls.pause_event = None
    _tls.stop_event = None
    # C12: a sticky fallback event would leak this turn's cancel into the next
    # one on this thread.  Clear it if it exists -- never create one here, or
    # unbind() would allocate state in threads that never needed it.
    fallback = getattr(_tls, "fallback", None)
    if fallback is not None:
        fallback.clear()


def bind_pause_event(event: Optional[threading.Event]) -> None:
    """Bind *event* as the CURRENT thread's pause-REQUESTED signal.

    ``event`` is OWNED BY THE CALLER (the controller) and uses normal cancel
    polarity: **cleared = running, set = pause requested**.  This module never
    creates it, never sets it and never clears it -- it only keeps a reference
    so a tool blocked on this thread can see the request.  Passing ``None``
    clears the binding.
    """
    _tls.pause_event = event


def active_pause_event() -> Optional[threading.Event]:
    """The pause event bound to this thread, or ``None`` when unbound.

    The PUBLIC accessor for the ONE pause primitive: a wait loop that owns its
    own slicing (the host port's ``host_run``) reads the event from here and
    polls it.  This module never creates, sets or clears it -- it is owned by
    the controller and uses normal cancel polarity (cleared = running, set =
    pause requested).  There is deliberately no setter: a second event or a
    second way to raise a pause would be a second thing to forget to set.
    """
    return getattr(_tls, "pause_event", None)


def _active_pause_event() -> Optional[threading.Event]:
    """The pause event bound to this thread, or ``None`` when unbound.

    Historical private name for :func:`active_pause_event`; kept so existing
    callers keep working.
    """
    return active_pause_event()


def bind_stop_event(event: Optional[threading.Event]) -> None:
    """Bind *event* as the CURRENT thread's STOP-REQUESTED signal.

    STOP is a REQUEST TO KILL the in-flight host command: the wait is abandoned
    AND the child's process group is terminated.  PAUSE merely abandons the
    wait and NEVER kills.  They are two DIFFERENT signals with two different
    consequences, so they are two different events -- never one event wearing
    two hats.

    ``event`` is OWNED BY THE CALLER (the controller) and uses normal cancel
    polarity: **cleared = running, set = stop requested**.  This module never
    creates it, never sets it and never clears it -- it only keeps a reference
    so a wait loop on this thread can see the request.  Passing ``None`` clears
    the binding.
    """
    _tls.stop_event = event


def active_stop_event() -> Optional[threading.Event]:
    """The stop event bound to this thread, or ``None`` when unbound.

    The PUBLIC accessor for the STOP primitive: a wait loop that owns its own
    slicing (the host port's ``host_run``) reads it from here and polls it, and
    a set event means the caller asked for the child to be KILLED.  This module
    never creates, sets or clears it -- it is owned by the controller and uses
    normal cancel polarity (cleared = running, set = stop requested).
    """
    return getattr(_tls, "stop_event", None)


def pause_requested() -> bool:
    """True when this thread has a pause event bound AND it is set."""
    ev = _active_pause_event()
    return ev is not None and ev.is_set()


def _fallback_event() -> threading.Event:
    """Per-thread token used when no turn event is bound (tests, direct use)."""
    ev = getattr(_tls, "fallback", None)
    if ev is None:
        ev = threading.Event()
        _tls.fallback = ev
    return ev


def _active_event() -> threading.Event:
    """The current thread's cancellation token (bound turn event or fallback)."""
    ev = getattr(_tls, "event", None)
    return ev if ev is not None else _fallback_event()


def interrupt(reason: str = "interrupted") -> None:
    """Cancel the CURRENT thread's in-flight tool work (never crosses threads)."""
    _tls.reason = reason or "interrupted"
    _active_event().set()


def reset() -> None:
    """Clear the current thread's cancellation state (tests / direct use)."""
    _tls.reason = None
    _active_event().clear()


def is_interrupted() -> bool:
    """True while the CURRENT thread's cancellation token is set."""
    return _active_event().is_set()


def cancel_reason() -> Optional[str]:
    """Reason recorded by the last interrupt on this thread (else ``None``)."""
    return getattr(_tls, "reason", None)


# ---------------------------------------------------------------------------
# Exec-interrupt receipts: the ONE PROCESS-GLOBAL record in this module
# ---------------------------------------------------------------------------
#
# Everything above is per-THREAD, and that is the point of the module.  This
# section is the deliberate exception, and the reason is structural rather than
# convenient: the WRITER is ``ContainerManager.exec``'s pause path, which runs
# inline on the worker's tool thread (tools run inline --
# ``agent/core/tool_executor.py``), while the READER is the paused envelope's
# ``partial`` block, which is built on the DISPATCH thread (the caller of
# ``send_query``).  Two different threads, so a thread-local cannot carry it;
# a dict is the smallest thing that can.
#
# KEYED BY THE WRITING THREAD'S IDENT, which is what keeps the attribution
# honest: an envelope only ever reads the receipt published by an exec that ran
# on the very thread it is describing.  A cross-process worker publishes into
# the CHILD's memory, so the supervisor reads NOTHING -- an absent receipt, not
# another worker's kill reported as this one's.  A receipt is TAKEN (read and
# removed) at most once, and ``bind_turn_cancel`` drops a thread's leftovers at
# every turn start, so a stale kill cannot outlive its turn.

_exec_interrupts: Dict[int, Dict[str, Any]] = {}
_exec_interrupts_lock = threading.Lock()


def publish_exec_interrupt(
    receipt: Any,
    *,
    reason: Optional[str],
    container_id: Optional[str] = None,
    command: Any = None,
) -> None:
    """Record what an exec interrupt did, for the envelope of the SAME thread.

    Called from the interrupt path with the kill receipt it produced and the
    reason it was interrupted for (``"paused"`` / a cancel reason), so a reader
    can tell a pause's kill from a cancel's.  Never raises: evidence must not
    fail the pause.
    """
    try:
        record = {
            "receipt": receipt,
            "reason": reason,
            "container_id": container_id,
            "command": command if isinstance(command, str) else str(command),
        }
        with _exec_interrupts_lock:
            _exec_interrupts[threading.get_ident()] = record
    except Exception:  # noqa: BLE001 - evidence must not fail the interrupt
        pass


def take_exec_interrupt(thread_ident: Optional[int]) -> Optional[Dict[str, Any]]:
    """The exec interrupt *thread_ident* published, read ONCE and removed.

    ``None`` when that thread published nothing (no kill was attempted, the
    worker is cross-process, or another reader already took it).  Removing on
    read is what makes "at most once" true: a receipt can be reported by one
    envelope, never by the next one too.
    """
    if thread_ident is None:
        return None
    try:
        with _exec_interrupts_lock:
            return _exec_interrupts.pop(thread_ident, None)
    except Exception:  # noqa: BLE001 - evidence must not fail the verdict
        return None


def clear_exec_interrupts(thread_ident: Optional[int] = None) -> None:
    """Drop *thread_ident*'s receipt (default: this thread's).  Never raises."""
    try:
        ident = threading.get_ident() if thread_ident is None else thread_ident
        with _exec_interrupts_lock:
            _exec_interrupts.pop(ident, None)
    except Exception:  # noqa: BLE001 - a turn boundary must not fail here
        pass
