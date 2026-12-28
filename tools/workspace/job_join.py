# tools/workspace/job_join.py
"""The ONE job-keyed wait: block on ``job:<id>:done`` until the record is terminal.

Design: ``docs/signal-wait-design-2026-12-18.md`` sections 4-5.

Every job-keyed wait in this tree is the SAME three-step shape the signal bus
names: read the record, block on the channel the watcher publishes once the
record is terminal, then RE-READ the record -- a timeout slice, a wake and an
unrelated job's advance are indistinguishable on purpose, so the predicate
decides, never the wake (invariant I1).  :func:`join_job` is that loop ONCE, so
a second copy cannot drift from it: ``tools.host_solver_tool``'s
``wait_for_solver_job`` is a thin naming of this function, not a loop of its
own.

Two rules the loop exists to keep:

* **the wake is named, never a poll** -- there is NO ``time.sleep`` anywhere in
  this module: the wait is ``signal_bus.wait`` on ``job:<id>:done``;
* **no lost wake** -- the channel's cursor is read BEFORE the first record
  read, so a completion between that read and the block still advances the
  channel past the cursor and wakes the waiter at once.

The interruption vocabulary is the wait family's own, in its fixed precedence
(:func:`wait_interrupt_reason`): STOP, then PAUSE, then only a BOUND turn token
-- the same order ``signal_bus.wait``, ``Sleep.execute`` and the worker's join
report.
"""

from __future__ import annotations

import math
import numbers
import time
from typing import Any, Dict, Optional

from tools.signal_bus import SIGNAL_BUS as signal_bus


def wait_interrupt_reason() -> Optional[str]:
    """``reason`` when the CALLER's turn was stopped/paused/cancelled, else ``None``.

    Read from the bindings of the thread that is blocked in the wait (the
    turn-running thread the controller/agent binds), exactly as
    ``Sleep.execute`` and ``Worker._join_cancel_check`` do:

      * **stop** (``tools.cancellation.active_stop_event``): the kill switch
        the session bus binds to the turn-running thread.  Checked FIRST, the
        same precedence as ``signal_bus.wait`` and the host port: a stop
        preempts everything, so it is reported as ``stop`` even when a pause or
        a turn cancel is also set.
      * **pause** (``tools.cancellation.pause_requested``): the SHARED event the
        controller owns.  It is the only pause signal that can cross into a
        thread blocked inside a tool, which is why the controller binds it to
        the turn-running thread for the turn.
      * **turn cancel**: the turn token (``detach()``/``kill()``/a cross-process
        'stop').  Only a BOUND token counts, so an unbound thread keeps the
        legacy full-deadline wait -- a leftover fallback interrupt must never
        abort an unrelated wait.

    Stop is checked first, then pause: pause is a request to wind down, not a
    cancel, and the reasons are distinguished by ``reason`` (see ``Sleep``).

    The imports are LAZY (inside the function): this predicate is called from
    the worker's own wait helpers, so importing the cancellation/sleep stack at
    module import time would close a cycle back into ``tools.workspace``.
    """
    try:
        from tools.cancellation import active_stop_event

        stop_token = active_stop_event()
        if stop_token is not None and stop_token.is_set():
            return "stop"
    except Exception:  # pragma: no cover - defensive
        pass
    from tools.sleep_tool import _tls, cancel_reason, is_interrupted, pause_requested
    try:
        if pause_requested():
            return "paused"
        if getattr(_tls, "event", None) is not None and is_interrupted():
            return cancel_reason() or "turn_cancelled"
    except Exception:  # pragma: no cover - defensive
        return None
    return None


def _verdict(
    outcome: str,
    record: Optional[Dict[str, Any]] = None,
    reason: Optional[str] = None,
    waited: float = 0.0,
) -> Dict[str, Any]:
    """The ONE verdict shape every :func:`join_job` return carries."""
    return {
        "outcome": outcome,
        "record": record,
        "reason": reason,
        "denied_by": None,
        "waited_seconds": waited,
    }


def _denial(why: str) -> Dict[str, Any]:
    """A job wait that could not start: the handle is not pollable, named."""
    return {
        "outcome": "denied",
        "denied_by": "job_handle_nonpollable",
        "why": why,
        "record": None,
        "reason": None,
        "waited_seconds": 0.0,
    }


def _usable_slice(slice_seconds: Any) -> bool:
    """True only when *slice_seconds* is a finite, positive real number.

    The guard fails CLOSED: ``None``, a string, a NaN and an inf are not slices
    at all, so they take the SAME denial a non-positive slice takes.  A wait
    that never raises (see :func:`join_job`) must not raise ``TypeError`` out
    of its own prologue either.
    """
    if not isinstance(slice_seconds, numbers.Real):
        return False
    value = float(slice_seconds)
    return math.isfinite(value) and value > 0


def join_job(
    job_id: str,
    *,
    registry: Any = None,
    session_id: Optional[str] = None,
    timeout: Optional[float] = None,
    slice_seconds: float = 0.5,
) -> Dict[str, Any]:
    """Wait for the job *job_id*; return ONE verdict dict (never raises).

    The verdict keys are the same on every return::

        outcome         'terminal' | 'timeout' | 'interrupted' | 'denied'
        record          the last record read (``None`` when unknown / denied)
        reason          the interruption reason, else ``None``
        denied_by       the denial name for ``outcome='denied'``, else ``None``
        waited_seconds  wall time spent in the wait (0.0 for a denial)

    A denial carries one extra key, ``why``: the short clause naming what made
    the handle non-pollable.  A denial is decided in the PROLOGUE, before any
    wait: no job id, a registry with no callable ``job`` read, or a slice that
    is not a finite number > 0 (a non-number, NaN and inf included).

    The loop reads the record FIRST, then the interrupt predicate, then the
    deadline, and only then blocks -- so an already-terminal record, a raised
    stop and an expired budget each end the wait without a block.  Every block
    is ``signal_bus.wait`` on ``job:<id>:done``; a wake (or a slice) always goes
    back to the top and RE-READS the record, because the wake says something
    happened, never what.
    """
    if not isinstance(job_id, str) or not job_id.strip():
        return _denial("job id is empty")
    if registry is not None and not callable(getattr(registry, "job", None)):
        return _denial("registry has no readable job record")
    if not _usable_slice(slice_seconds):
        return _denial("slice_seconds must be > 0")

    from tools.cancellation import active_pause_event, active_stop_event
    from tools.workspace.job_registry import (
        TERMINAL_STATUSES,
        _get_worker_job_registry,
    )

    reg = registry if registry is not None else _get_worker_job_registry()
    channel = f"job:{job_id}:done"
    # The cursor is read BEFORE the first record read: a completion landing
    # between that read and the block still advances the channel past this
    # cursor, so the wake is not lost.
    cursor = signal_bus.cursor(channel)
    pause_event = active_pause_event()
    stop_event = active_stop_event()
    started = time.monotonic()
    deadline = None if timeout is None else started + float(timeout)
    while True:
        record = reg.job(job_id, session_id=session_id)
        if record is not None and record.get("status") in TERMINAL_STATUSES:
            return _verdict("terminal", record, waited=time.monotonic() - started)
        reason = wait_interrupt_reason()
        if reason is not None:
            return _verdict(
                "interrupted", record, reason, waited=time.monotonic() - started
            )
        wait = float(slice_seconds)
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return _verdict("timeout", record, waited=time.monotonic() - started)
            wait = min(wait, remaining)
        woke = signal_bus.wait(
            [channel],
            {channel: cursor},
            wait,
            pause_event=pause_event,
            stop_event=stop_event,
        )
        if woke.get("seq") is not None:
            cursor = max(cursor, int(woke["seq"]))
        if woke.get("interrupted"):
            return _verdict(
                "interrupted",
                record,
                wait_interrupt_reason() or "interrupted",
                waited=time.monotonic() - started,
            )
