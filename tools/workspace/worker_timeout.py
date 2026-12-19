"""Worker timeout math and soft-timeout detection.

A worker's agent soft-times-out at ``timeout_seconds`` and then replies with
its timeout envelope. A caller waiting for that reply must therefore wait at
least ``timeout_seconds + QUERY_WAIT_GRACE_SECONDS`` so the worker's OWN
timeout envelope arrives before the caller force-stops it. Without the grace
the caller would preempt the worker's cooperative timeout with a destructive
stop and would surface a raw TimeoutError instead of the worker's timeout
envelope.

Extracted from ``tools.workspace.worker`` so the timeout-detection predicate,
the wait-time math and the bounded join helper can be reused without
importing the full worker runtime.
"""

from __future__ import annotations

import logging
import numbers
import time
from typing import Any, Dict, Optional

from agent.config.defaults import EXEC_KILL_GRACE, QUERY_WAIT_GRACE_SECONDS, WORKER_TIMEOUT_SECONDS
# Module-level and cycle-free: ``tools.cancellation`` imports only the stdlib
# (``threading`` + ``typing``), and importing this module has already imported
# the ``tools`` package, so nothing here re-opens a cycle.  (The security gate
# had to import it LAZILY for the opposite reason -- ``tools`` reaches the gate
# through ``tools.git_info_tool`` -- which does not apply in this direction.)
from tools.cancellation import active_stop_event
from thoughtmachine.timebudget import (
    DECLARED_CEILING,
    DEFAULT_REQUEST_SECONDS,
    TimeBudget,
)

logger = logging.getLogger(__name__)

#: Legacy default wait of ``join`` / ``wait_for_job`` when the caller requests
#: nothing.  Named so the one clock has one fallback instead of a literal.
JOIN_DEFAULT_WAIT_SECONDS = 60

#: Slice length of the ``join`` / ``wait_for_job`` wait.  The loop does NOT
#: sleep-poll the job registry -- it blocks on the registry's condition
#: variable (``WorkerJobRegistry.wait_for_change``).  This slice only bounds how
#: often the NON-registry wake conditions (turn cancel, pause, thread death,
#: deadline) are re-checked.
JOIN_POLL_SLICE_SECONDS = 0.25


def _worker_timeout_detected(agent_state: Any, last_elapsed_val: Any, timeout_seconds: Any) -> bool:
    """Return True when the agent state indicates a soft timeout (D3).

    The production TimeState enum values are LOWERCASE ('critical' — see
    agent/core/state.py), so the legacy uppercase-only comparison never
    matched and soft timeouts were missed. Detection is robust via any of:
      * restriction_reason == 'timeout' (state.py sets this when the agent's
        time monitor crosses the timeout threshold), or
      * time_state.value case-insensitively equal to 'CRITICAL', or
      * the loop actually ran >= timeout_seconds (belt-and-braces fallback
        for when the time monitor is disabled but the budget was exceeded).
    """
    if agent_state is None:
        return False
    reason = getattr(agent_state, "restriction_reason", None)
    time_value = None
    if hasattr(agent_state, "time_state") and hasattr(agent_state.time_state, "value"):
        time_value = getattr(agent_state.time_state, "value", None)
    if reason == "timeout":
        return True
    if time_value is not None and str(time_value).upper() == "CRITICAL":
        return True
    elapsed_over_budget = False
    if isinstance(last_elapsed_val, (int, float)) and not isinstance(last_elapsed_val, bool):
        try:
            budget = float(timeout_seconds)
        except (TypeError, ValueError):
            budget = None
        if budget is not None and budget > 0:
            elapsed_over_budget = last_elapsed_val >= budget
    return elapsed_over_budget


def _worker_query_wait_timeout(
    timeout_seconds: Any, fallback: float = DEFAULT_REQUEST_SECONDS
) -> float:
    """Return the wall-clock wait a caller should allow for a worker reply.

    Built on ONE resolved :class:`~thoughtmachine.timebudget.TimeBudget`, not on
    an independent ``t + QUERY_WAIT_GRACE_SECONDS`` with an opaque 300 s
    fallback: a worker whose agent soft-times-out at ``budget.effective``
    replies with its own timeout envelope at roughly that deadline, so the
    caller waits ``budget.effective + QUERY_WAIT_GRACE_SECONDS``.

    Non-numeric or non-positive values (e.g. ``None``, a mock's
    auto-attribute) are treated as ABSENT by the resolver and yield ``fallback``
    unchanged (the legacy fixed wait, no grace); ``fallback`` itself is the one
    named default (:data:`DEFAULT_REQUEST_SECONDS`).  A request above
    :data:`DECLARED_CEILING` is clamped *and reported* here rather than hidden.
    """
    budget = TimeBudget.resolve(
        timeout_seconds,
        default=fallback,
        cap=DECLARED_CEILING,
        source="worker_query_wait",
    )
    if budget.requested is None:
        # Carried through UNCHANGED (no float()): a whole-second default must not
        # acquire a '.0' in the user-visible "did not respond within Ns" message.
        return budget.effective
    if budget.clamped:
        logger.warning("query wait: %s", budget.clamp_reason())
    return float(budget.effective) + QUERY_WAIT_GRACE_SECONDS


def clamped_wait_for_job_timeout(
    requested_timeout: Any, cap: float = DECLARED_CEILING
) -> int:
    """Resolve a ``wait_for_job`` wait through the one clock.

    Delegates to :meth:`thoughtmachine.timebudget.TimeBudget.resolve` with the
    declared ceiling, so a 420 s request is honoured as 420 s instead of being
    silently reduced to the old hardcoded 300 s.  The name is kept for existing
    callers and the return value stays an ``int`` (deadline math with
    ``time.monotonic() + total``).

    A request above ``cap`` (default :data:`DECLARED_CEILING`) is still clamped,
    but the log now names the layer that clamped it and the ceiling it clamped
    against -- a clamp is reported, never hidden.
    """
    budget = TimeBudget.resolve(
        requested_timeout,
        default=JOIN_DEFAULT_WAIT_SECONDS,
        cap=cap,
        source="wait_for_job",
    )
    if budget.clamped:
        logger.warning(
            "wait_for_job: %s",
            budget.clamp_reason(),
        )
    return int(budget.effective)


def budget_for_thread(
    thread: Any,
    requested: Any = None,
    default: Any = DEFAULT_REQUEST_SECONDS,
    source: str = "worker_query_wait",
    strict: bool = False,
) -> TimeBudget:
    """Return the ONE clock for a later hop (query / join) on ``thread``.

    The budget resolved at dispatch is stored on the thread
    (``_time_budget``), so a later hop reuses that exact object instead of
    re-resolving a different number.  An explicit per-call ``requested`` always
    wins (that is the caller's request, not a thread attribute); otherwise the
    thread's own effective ``_timeout_seconds`` is the request, which is the
    number the worker's agent loop is already running against.
    """
    if requested is None:
        stored = getattr(thread, "_time_budget", None)
        # Duck-typed/duplicated thread doubles: only a real budget is reused
        # (a MagicMock auto-attribute would otherwise pass as truthy).
        if isinstance(stored, TimeBudget):
            return stored
    req = requested
    if req is None:
        req = getattr(thread, "_timeout_seconds", None)
        if isinstance(req, bool) or not isinstance(req, numbers.Real):
            req = None
    return TimeBudget.resolve(
        req,
        default=default,
        cap=DECLARED_CEILING,
        strict=strict,
        source=source,
    )


def store_budget_on_thread(thread: Any, budget: TimeBudget) -> None:
    """Remember the dispatch-time budget on the thread (best effort)."""
    try:
        thread._time_budget = budget
    except Exception:  # pragma: no cover - immutable/duck-typed doubles
        pass


def wait_for_worker_exit(thread: Any, worker_name: str) -> bool:
    """Wait (bounded) for a cooperatively-stopped worker thread to exit.

    Same join-retry pattern as ``Worker._wait_for_worker_exit`` (budget =
    max(30, thread timeout)); never ``Thread.kill``. Returns True when the
    thread exited within the budget, False when the budget elapsed with the
    daemon thread still alive (the envelope then reports the degraded outcome
    and the thread is left to terminate on its own).

    The wait OBSERVES THE TURN'S STOP (``tools.cancellation.active_stop_event``)
    at the top of every slice: a stop ends THIS WAIT promptly and returns False
    -- the thread is not confirmed exited -- with the cause named in the log,
    instead of parking the caller behind a wedged worker body for the whole
    budget.  A ``None`` event (nothing bound: direct/test use) leaves the wait
    exactly as it was.  PAUSE is deliberately NOT observed: this is a bounded
    wait being abandoned, not a turn being paused -- a pause never ends a stop
    wait.
    """
    # The thread may be a test double (or otherwise lack a numeric
    # ``_timeout_seconds``); fall back to the module default so the join
    # budget stays a bounded number.
    _timeout_seconds = getattr(thread, "_timeout_seconds", WORKER_TIMEOUT_SECONDS)
    if not isinstance(_timeout_seconds, (int, float)):
        _timeout_seconds = WORKER_TIMEOUT_SECONDS
    _join_budget = max(30, int(_timeout_seconds or WORKER_TIMEOUT_SECONDS))
    # The turn's kill switch, bound to the thread RUNNING the turn (this one).
    stop_event = active_stop_event()
    # Slice order is the tree idiom (the gate's prompt wait, the host port):
    # STOP first, then the budget, then one bounded join.  The slice is <= 0.5 s
    # (NOT the old 2 s step) so a stop is seen within half a second instead of
    # up to two.  Elapsed is accounted per slice, as it always was here: a real
    # ``Thread.join`` blocks for the slice it was given, so the accounted budget
    # is the same wall-clock budget the old 2 s loop spent -- and a test double
    # whose ``join`` returns at once still walks the budget instead of spinning
    # against a clock that never advances.
    _join_step = 0.5
    _join_elapsed = 0.0
    while _join_elapsed < _join_budget:
        if stop_event is not None and stop_event.is_set():
            logger.info(
                "Leaving the worker-exit wait for '%s' — the turn was "
                "stopped; the daemon thread is left to terminate on its own",
                worker_name,
            )
            return False
        _join_slice = min(_join_step, _join_budget - _join_elapsed)
        thread.join(timeout=_join_slice)
        _join_elapsed += _join_slice
        if not thread.is_alive():
            return True
        logger.debug(
            "Still waiting for worker '%s' to stop "
            "(%.0f/%ds elapsed)",
            worker_name, _join_elapsed, _join_budget,
        )
    if thread.is_alive():
        logger.warning(
            "Worker '%s' did not stop within %ds budget after query "
            "timeout; returning envelope with thread still running "
            "(daemon thread)",
            worker_name, _join_budget,
        )
        return False
    return True


def _hard_deadline_fallback(
    thread: Any,
    deadline: float,
    join_bound: float = EXEC_KILL_GRACE,
    worker_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Stop a worker that passed its hard deadline (last-resort fallback).

    Applies ONLY after the soft timeout has expired and cooperative
    execution interruption failed: the caller has already tried
    ``_terminate_tracked_executions()`` / ``ExecutionTracker.terminate_all``
    and the in-flight blocking call is still wedged. This fallback calls the
    thread's own ``stop()`` (never ``Thread.kill``), then ``join(join_bound)``
    so the wait is BOUNDED - a wedged daemon thread is reported, not hung
    on. Returns a terminal envelope:

    ``{'status': 'stopped'|'timeout', 'content': ..., 'meta':
    {'hard_deadline': True, 'elapsed_seconds': ...}, 'cleanup':
    {'stop_called': bool, 'join_bounded': float}}``

    Dependency-light (duck-typed thread: ``stop()`` / ``join(timeout)`` /
    ``is_alive()``), so it is unit-testable with fakes.
    """
    name = worker_name or getattr(thread, "worker_name", None) or "worker"
    stop_called = False
    stop_method = getattr(thread, "stop", None)
    if callable(stop_method):
        try:
            stop_method()
            stop_called = True
        except Exception as exc:
            logger.warning(
                "Hard-deadline stop() failed for worker '%s': %s", name, exc
            )
    try:
        thread.join(timeout=join_bound)
    except Exception as exc:
        logger.warning(
            "Hard-deadline join failed for worker '%s': %s", name, exc
        )

    alive = True
    is_alive = getattr(thread, "is_alive", None)
    if callable(is_alive):
        try:
            alive = bool(is_alive())
        except Exception:
            alive = True
    status = "timeout" if alive else "stopped"
    if status == "stopped":
        content = (
            f"Worker '{name}' reached its hard deadline after cooperative "
            "interruption failed; the worker was force-stopped."
        )
    else:
        content = (
            f"Worker '{name}' reached its hard deadline and did not exit "
            "within the bounded join; it is left as a daemon thread."
        )
    return {
        "status": status,
        "content": content,
        "meta": {
            "hard_deadline": True,
            "elapsed_seconds": round(max(0.0, time.monotonic() - deadline), 3),
        },
        "cleanup": {
            "stop_called": stop_called,
            "join_bounded": float(join_bound),
            "exited": not alive,
        },
    }
