# tools/workspace/worker_manager.py
"""WorkerManager - trusted orchestration facade over WorkerRegistry.

Phase: worker lifecycle trust (W2). Introduces a single, testable entry
point for worker lifecycle orchestration that worker.py (and its tests)
can later delegate to without importing the full worker runtime.

Design constraints
------------------
* MUST NOT import ``tools.workspace.worker`` (import cycle: worker.py
  imports worker_registry / worker_timeout / worker_container and will
  import this module later). All thread interactions happen through the
  registry and duck-typed thread objects (``stop()``, ``join()``,
  ``is_alive()``, ``status``).
* Semantics mirror worker.py's existing behaviour exactly:

  - The per-session spawn cap counts only LIVE threads (``is_alive()``);
    dead (completed/stopped/errored) registry entries do not count.
  - Force-replacement (``force_replace`` / ``stop_all_by_name`` and the
    ``force=True`` path of ``request_worker``) stops and REMOVES the stale
    instance from the registry BEFORE any cap check, so a forced
    replacement is never blocked by the cap.
  - Stops TERMINATE: ``thread.kill()`` + bounded join via
    ``wait_for_worker_exit``. (Phase 2.1a split: ``thread.stop()`` now
    DETACHES -- it parks the worker -- so every manager stop path calls
    ``kill()``.)
  - ``stop_worker`` / ``stop_all`` kill threads but leave their registry
    entries in place (terminal state visible, same as worker.py's
    kill-and-keep-the-entry contract); ``cleanup_dead`` sweeps non-alive
    entries.

Orchestration ownership
-----------------------
``request_worker`` is the ONLY entry point for delivering a query to a
session's worker: it owns the reuse/spawn/cap/force decisions. No other
module touches the registry for request/stop/reuse decisions — the main
agent asks ``WorkerManager`` only. Deliveries go through
``deliver_query_and_block`` (tools.workspace.worker_query): the call BLOCKS
until the worker replies or is cleaned up, a busy worker raises
``WorkerBusyError`` (no queueing), and a full cap raises
``WorkerCapExceeded`` loudly (never a silent drop). Control actions
(``pause_worker`` / ``resume_worker`` / ``reset_worker``) are thin wrappers
over zero-arg thread methods; a thread without the method raises
``WorkerControlError`` (current worker.py threads expose ``pause``/``resume``
but NO ``reset`` — that action is unsupported until W3 adds it).
"""

from __future__ import annotations

import inspect
import logging
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from agent.config.defaults import (
    HEARTBEAT_INTERVAL_S,
    HEARTBEAT_STALE_AFTER_S,
    MAX_WORKERS_PER_SESSION,
    WORKER_TIMEOUT_SECONDS,
)
from tools.workspace.worker_query import (
    WorkerBusyError,  # noqa: F401  (re-exported: callers catch one name)
    deliver_query_and_block,
)
from tools.workspace.worker_registry import (
    WorkerRegistry,
    key_matches,
    key_parts,
    worker_body_is_alive as _body_is_alive,
)
from tools.workspace.worker_timeout import wait_for_worker_exit

logger = logging.getLogger(__name__)

#: Reason handed to ``WorkerThread.kill(journal_reason=...)`` on every manager
#: stop (S7b-3).  A manager stop is DELIBERATE, so the turn it ends is recorded
#: as terminal bookkeeping rather than left behind as ``inflight`` work a
#: successor would try to recover: the journal record becomes ``cancelled`` and
#: the job ``stopped``, both carrying this string.
_MANAGER_STOP_JOURNAL_REASON = "stopped-by-manager"


def _accepts_journal_reason(fn: Any) -> bool:
    """True when *fn* can be called with a ``journal_reason`` keyword.

    A SIGNATURE check, deliberately not "call it and catch TypeError": a
    lightweight thread double that counts calls would be counted twice by a
    failed attempt, and a genuine TypeError raised INSIDE ``kill`` would be
    swallowed as "no support" instead of surfacing.  ``**kwargs`` counts,
    since that is how a double declares "I take anything".
    """
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    if "journal_reason" in params:
        return True
    return any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    )


class WorkerCapExceeded(Exception):
    """Raised when a session's live-worker cap blocks a requested spawn.

    W2 refuses loudly instead of silently dropping the request or queueing
    it: the caller must wait for a worker to free up, stop one, or pass
    ``force=True``.
    """

    def __init__(
        self,
        session_id: str,
        cap: int,
        live: int,
        worker_name: Optional[str] = None,
    ) -> None:
        self.session_id = session_id
        self.cap = cap
        self.live = live
        self.worker_name = worker_name
        target = f" for worker {worker_name!r}" if worker_name else ""
        super().__init__(
            f"Worker spawn cap exceeded for session {session_id or ''!r}{target}: "
            f"{live} live worker(s) at cap {cap}; refusing to spawn — W2 does "
            f"not queue queries (retry when a worker frees, or use force=True)."
        )


class WorkerControlError(Exception):
    """Raised when a control action (pause/resume/reset) cannot be performed.

    E.g. a thread without a ``reset()`` method; the manager reports this
    loudly rather than pretending the action ran.
    """


class PeriodicStaleCheck(threading.Thread):
    """periodic stale-check even when no events arrive; stale worker -> interrupt in-flight blocking calls (dispatch task 4)

    Daemon background thread: every ``interval`` seconds it walks the
    registry and compares each live worker's last heartbeat against
    ``stale_after``. A worker whose heartbeat is older than the threshold is
    interrupted through its own ``_terminate_tracked_executions()`` seam
    (falling back to ``_execution_tracker.terminate_all(...)``), so its
    in-flight blocking executions are killed even when no event ever
    arrives. Workers without a readable heartbeat are treated as fresh and
    never interrupted. Not auto-started by ``WorkerManager``; call
    ``start()`` (or ``WorkerManager.start_stale_check``) and ``stop()`` /
    ``join()`` to shut it down.

    DETACHED workers (phase 2.1a: ``stop()`` DETACHES -- it parks a worker in
    status ``"detached"`` instead of terminating it) get a DISTINCT pass that
    runs BEFORE the heartbeat check: a parked worker is not heartbeating, so
    the interrupt path must never see it. Instead, a worker that has been
    detached for longer than ``WORKER_TIMEOUT_SECONDS`` is killed (its
    containers reclaimed and its registry entry dropped) so a parked
    instance cannot outlive its TTL.
    """

    def __init__(
        self,
        registry: Any,
        interval: float = HEARTBEAT_INTERVAL_S,
        stale_after: float = HEARTBEAT_STALE_AFTER_S,
        container_manager: Any = None,
    ) -> None:
        super().__init__(name="periodic-stale-check", daemon=True)
        self._registry = registry
        self._interval = float(interval)
        self._stale_after = float(stale_after)
        self._container_manager = container_manager
        self._stop_event = threading.Event()

    def run(self) -> None:
        while not self._stop_event.wait(self._interval):
            try:
                self._check_once()
            except Exception as exc:
                logger.warning("periodic stale check failed: %s", exc)

    def _check_once(self) -> None:
        for key, thread in list(self._registry.get_all_workers().items()):
            if self._is_detached(thread):
                # PHASE 2.1a: a detached (parked) worker is alive but NOT
                # heartbeating, so it must never reach the staleness/interrupt
                # path below -- it only ever gets the detached TTL.
                if self._is_alive(thread):
                    self._check_detached_ttl(key, thread)
                continue
            if not self._is_alive(thread):
                continue
            age = self._heartbeat_age(thread)
            if age is None or age <= self._stale_after:
                continue
            try:
                self._interrupt(thread)
            except Exception as exc:
                logger.warning(
                    "stale-check interrupt failed for worker '%s': %s",
                    getattr(thread, "worker_name", key),
                    exc,
                )

    @staticmethod
    def _is_detached(thread: Any) -> bool:
        """True when the worker reports the phase-2.1a ``"detached"`` status."""
        return getattr(thread, "status", None) == "detached"

    def _check_detached_ttl(self, key: Any, thread: Any) -> None:
        """Kill a worker that has been detached longer than the TTL.

        The TTL is ``WORKER_TIMEOUT_SECONDS`` (from ``agent.config.defaults``),
        measured from the worker's own ``_detached_at`` epoch stamp. A worker
        without a readable stamp is skipped (treated as fresh: never kill on a
        guess). The kill is announced on the global bus and in the audit log
        BEFORE it happens, then the instance is killed, its containers are
        reclaimed and its registry entry is dropped -- a killed worker is never
        revived, so the entry would only shadow a respawn.
        """
        detached_at = getattr(thread, "_detached_at", None)
        if isinstance(detached_at, bool) or not isinstance(detached_at, (int, float)):
            return
        age = time.time() - float(detached_at)
        if age <= WORKER_TIMEOUT_SECONDS:
            return
        session_id, worker_name, _instance_id = self._key_parts(key, thread)
        logger.info(
            "detached worker '%s' (session %s) exceeded the %ss detach TTL "
            "(detached for %.0fs); killing it",
            worker_name,
            session_id,
            WORKER_TIMEOUT_SECONDS,
            age,
        )
        self._announce_detached_ttl_kill(thread, session_id, worker_name, age)
        # PHASE 2.1b: the queue can never be drained once this instance is
        # killed, so every query queued while it was detached is rejected here
        # -- loudly (runtime channel + audit log), never silently dropped.
        self._reject_queued_queries(thread, worker_name)
        self._kill_detached_worker(thread, worker_name)
        self._forget_worker(key, session_id, worker_name, thread)

    def _announce_detached_ttl_kill(
        self, thread: Any, session_id: str, worker_name: str, age: float
    ) -> None:
        """Publish + audit the detached TTL kill. Best-effort, never raises."""
        payload = {
            "worker_name": worker_name,
            "session_id": session_id,
            "status": "killed",
            "reason": "detached_ttl_exceeded",
            "detached_age_s": round(age, 1),
            "ttl_s": WORKER_TIMEOUT_SECONDS,
        }
        try:
            from agent.events import EventType
            from tools.workspace.worker_thread import _publish_global_worker_event

            _publish_global_worker_event(EventType.WORKER_STOPPING, payload)
        except Exception as exc:  # pragma: no cover - observability only
            logger.warning(
                "detached TTL kill event publish failed for worker '%s': %s",
                worker_name,
                exc,
            )
        try:
            from thoughtmachine.audit_logger import audit_event

            audit_event(
                "WORKER_DETACHED_TTL_KILL",
                f"worker={worker_name} session={session_id} "
                f"detached_age_s={age:.0f} ttl_s={WORKER_TIMEOUT_SECONDS}",
            )
        except Exception as exc:  # pragma: no cover - observability only
            logger.warning(
                "detached TTL kill audit failed for worker '%s': %s",
                worker_name,
                exc,
            )

    @staticmethod
    def _reject_queued_queries(thread: Any, worker_name: str) -> None:
        """Reject the detached worker's queued queries before it is killed.

        Delegates to the thread's own ``reject_queued_queries`` so each job is
        terminalised in the registry AND announced on the runtime channel and
        audit log. Best-effort: never raises, and a thread without the method
        (older/duck-typed) is simply skipped.
        """
        reject = getattr(thread, "reject_queued_queries", None)
        if not callable(reject):
            return
        try:
            reject(
                "detached for longer than WORKER_TIMEOUT_SECONDS "
                f"({WORKER_TIMEOUT_SECONDS} s)",
                audit_event_type="WORKER_DETACHED_TTL_QUEUE_REJECTED",
            )
        except Exception as exc:
            logger.warning(
                "detached TTL queue rejection failed for worker '%s': %s",
                worker_name,
                exc,
            )

    @staticmethod
    def _kill_detached_worker(thread: Any, worker_name: str) -> None:
        """Kill the parked instance and reclaim its containers (never raises)."""
        try:
            thread.kill()
        except Exception as exc:
            logger.warning(
                "detached TTL kill failed for worker '%s': %s", worker_name, exc
            )
        cleanup = getattr(thread, "_cleanup_worker_containers", None)
        if callable(cleanup):
            try:
                cleanup()
            except Exception as exc:
                logger.warning(
                    "detached TTL container cleanup failed for worker '%s': %s",
                    worker_name,
                    exc,
                )

    @staticmethod
    def _key_parts(key: Any, thread: Any) -> Tuple[str, str, Any]:
        """Best-effort ``(session_id, worker_name, instance_id)`` for *key*.

        S2: the split itself is :func:`tools.workspace.worker_registry.key_parts`
        -- ONE definition of the key shape, so a 4-tuple
        ``(session, name, instance, workspace)`` splits here exactly as the
        registry writes it. Only the thread-attribute FALLBACK for a key the
        helper cannot read (non-tuple, hence all-``None``) stays local.
        """
        session_id, worker_name, instance_id, _workspace_id = key_parts(key)
        if worker_name is None:
            session_id = getattr(thread, "session_id", "") or ""
            worker_name = getattr(thread, "worker_name", None) or "worker"
            instance_id = getattr(thread, "instance_id", 1)
        return session_id or "", worker_name, instance_id

    def _forget_worker(
        self, key: Any, session_id: str, worker_name: str, thread: Any = None
    ) -> None:
        """Drop a killed worker's registry entry (never raises)."""
        _, _, instance_id, workspace_id = key_parts(key)
        if instance_id is None:  # non-tuple key: key_parts cannot answer
            instance_id = 1
        unregister = getattr(self._registry, "unregister_worker", None)
        if not callable(unregister):
            return
        kwargs = {"instance_id": instance_id}
        _epoch = getattr(thread, "_generation", None)
        if _epoch is not None:
            kwargs["epoch"] = _epoch
        try:
            unregister(
                session_id, worker_name, workspace_id=workspace_id, **kwargs
            )
        except Exception as exc:
            logger.warning(
                "detached TTL registry cleanup failed for worker '%s': %s",
                worker_name,
                exc,
            )

    @staticmethod
    def _is_alive(thread: Any) -> bool:
        """Defensive liveness check (mirrors ``WorkerManager._is_alive``)."""
        alive = getattr(thread, "is_alive", None)
        if callable(alive):
            try:
                return bool(alive())
            except Exception:
                return False
        return True

    def _heartbeat_age(self, thread: Any) -> Optional[float]:
        """Age (seconds) of the worker's last heartbeat, or None if unknown.

        Reads the ISO-8601 ``last_heartbeat`` attribute (set by WorkerThread
        per event / run() start / idle & pause ticks), falling back to the
        monotonic-float ``_last_heartbeat_monotonic``. Missing or unparseable
        heartbeats yield None - the worker is treated as fresh and never
        interrupted (defensive: fakes without heartbeat attrs are skipped).
        """
        hb = getattr(thread, "last_heartbeat", None)
        if hb:
            try:
                parsed = datetime.fromisoformat(str(hb))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                age = (datetime.now(timezone.utc) - parsed).total_seconds()
                if age >= 0:
                    return age
            except (TypeError, ValueError):
                pass
        mono = getattr(thread, "_last_heartbeat_monotonic", None)
        if isinstance(mono, (int, float)) and not isinstance(mono, bool) and mono > 0:
            return max(0.0, time.monotonic() - float(mono))
        return None

    def _interrupt(self, thread: Any) -> None:
        """Interrupt the worker's in-flight blocking executions.

        Prefers the thread's own ``_terminate_tracked_executions()`` entry
        (the W3b1 interrupt seam; also covers the WLM flag-on path, since the
        flag-on supervisor SHARES the thread's tracker), falling back to
        calling ``_execution_tracker.terminate_all(...)`` directly.
        """
        method = getattr(thread, "_terminate_tracked_executions", None)
        if callable(method):
            method()
            return
        tracker = getattr(thread, "_execution_tracker", None)
        if tracker is not None and hasattr(tracker, "terminate_all"):
            worker_name = getattr(thread, "worker_name", None) or "worker"
            cm = getattr(thread, "_container_manager", None)
            if cm is None:
                cm = self._container_manager
            tracker.terminate_all(
                worker_name,
                cm,
                None,
                session_id=getattr(thread, "session_id", None),
            )

    def stop(self) -> None:
        """Signal the checker loop to exit after the current tick."""
        self._stop_event.set()

    def join(self, timeout: Optional[float] = None) -> None:
        """Join the checker thread (bounded by *timeout* when given)."""
        super().join(timeout=timeout)


class WorkerManager:
    """Thread-safe orchestration facade over a ``WorkerRegistry``-like store.

    The registry may be any object duck-typing the ``WorkerRegistry`` public
    surface (``register_worker`` / ``unregister_worker`` / ``get_worker`` /
    ``get_all_workers`` / ``find_workers_by_name`` / ``instance_label``), so
    tests can inject a dict-backed fake and worker.py keeps using the
    singleton without any coupling here.

    ``request_worker`` is the orchestration entry point: it reuses a live
    context-matching worker (``context_preference``), enforces the spawn cap
    (``WorkerCapExceeded``), spawns+registers new threads via the
    ``spawner`` seam, and delivers every query through
    ``deliver_query_and_block`` (blocking, never early-returning).
    """

    def __init__(
        self,
        registry: Any = None,
        default_max_workers: int = MAX_WORKERS_PER_SESSION,
    ) -> None:
        self._registry: Any = (
            registry if registry is not None else WorkerRegistry.get_instance()
        )
        self._default_max_workers: int = default_max_workers
        # S7c: the checker THIS manager started, so ``start_stale_check`` can be
        # idempotent. ``None`` until a caller asks for one -- the manager still
        # starts nothing by itself (tests inject fake registries, and a thread
        # per construction would leak).
        self._stale_checker: Optional[PeriodicStaleCheck] = None

    # -- registry delegation ------------------------------------------------

    def register_worker(
        self,
        session_id: str,
        worker_name: str,
        thread: Any,
        instance_id: int = 1,
        *,
        workspace_id: str,
    ) -> None:
        """Register a worker thread under ``(session_id, worker_name, instance_id)``."""
        # S7a: tag the registration with the incarnation's epoch, so a stale incarnation cannot displace it later.
        self._registry.register_worker(
            session_id or "",
            worker_name,
            thread,
            instance_id=instance_id,
            epoch=getattr(thread, "_generation", None),
            workspace_id=workspace_id,
        )

    def unregister_worker(
        self,
        session_id: str,
        worker_name: str,
        instance_id: int = 1,
        default: Any = None,
        *,
        epoch: int | None = None,
        workspace_id: str,
    ) -> Any:
        """Unregister and return the thread, or *default* if absent."""
        if epoch is None:
            epoch = getattr(
                self.get_worker(
                    session_id,
                    worker_name,
                    instance_id=instance_id,
                    workspace_id=workspace_id,
                ),
                "_generation",
                None,
            )
        return self._registry.unregister_worker(
            session_id or "",
            worker_name,
            instance_id=instance_id,
            default=default,
            epoch=epoch,
            workspace_id=workspace_id,
        )

    def get_worker(
        self,
        session_id: str,
        worker_name: str,
        instance_id: int = 1,
        *,
        workspace_id: str,
    ) -> Any:
        """Return the registered thread for the key, or None."""
        return self._registry.get_worker(
            session_id or "",
            worker_name,
            instance_id=instance_id,
            workspace_id=workspace_id,
        )

    def find_workers_by_name(self, worker_name: str) -> List[Tuple[str, Any]]:
        """All ``(session_key, thread)`` entries matching *worker_name* across sessions."""
        return list(self._registry.find_workers_by_name(worker_name))

    # -- session views ------------------------------------------------------

    def list_workers(self, session_id: str) -> List[Any]:
        """All registered threads (alive or dead) for a session."""
        session_key = session_id or ""
        return [
            thread
            for key, thread in self._registry.get_all_workers().items()
            if key_matches(key, session_id=session_key)
        ]

    def alive_workers(self, session_id: str) -> List[Any]:
        """Live registered threads for a session (``is_alive()`` True)."""
        session_key = session_id or ""
        return [
            thread
            for key, thread in self._registry.get_all_workers().items()
            if key_matches(key, session_id=session_key) and self._is_alive(thread)
        ]

    def live_count(self, session_id: str) -> int:
        """Number of LIVE registered threads for a session (the cap metric)."""
        return len(self.alive_workers(session_id))

    # -- per-session spawn budget -------------------------------------------

    def effective_max_workers(self, max_workers: Optional[int] = None) -> int:
        """Resolve a session's spawn cap.

        Mirrors ``Worker._effective_max_workers``: non-int or non-positive
        values fall back to the safe default ``MAX_WORKERS_PER_SESSION``.
        """
        cap = self._default_max_workers if max_workers is None else max_workers
        try:
            cap = int(cap)
        except (TypeError, ValueError):
            return MAX_WORKERS_PER_SESSION
        if cap <= 0:
            return MAX_WORKERS_PER_SESSION
        return cap

    def spawn_capacity(
        self, session_id: str, max_workers: Optional[int] = None
    ) -> int:
        """Remaining spawn slots for a session: ``cap - live``, floored at 0."""
        cap = self.effective_max_workers(max_workers)
        live = self.live_count(session_id)
        return max(0, cap - live)

    def can_spawn(self, session_id: str, max_workers: Optional[int] = None) -> bool:
        """True when a new spawn for the session would not exceed the cap."""
        return self.spawn_capacity(session_id, max_workers=max_workers) > 0

    # -- lifecycle operations -----------------------------------------------

    def stop_worker(
        self,
        session_id: str,
        worker_name: str,
        instance_id: int = 1,
        *,
        workspace_id: str,
    ) -> Dict[str, Any]:
        """Cooperate-stop one worker; the registry entry stays (terminal state).

        Returns ``{"found": ..., "stopped": ..., "worker_name": ...,
        "instance_id": ..., "status": ...}``. ``stopped`` is True when the
        thread exited within the join budget.
        """
        thread = self.get_worker(
            session_id, worker_name, instance_id, workspace_id=workspace_id
        )
        if thread is None:
            return {
                "found": False,
                "stopped": False,
                "worker_name": worker_name,
                "instance_id": instance_id,
            }
        exited = self._stop_thread(thread, worker_name)
        return {
            "found": True,
            "stopped": exited,
            "worker_name": worker_name,
            "instance_id": instance_id,
            "status": getattr(thread, "status", None),
        }

    def stop_all(self, session_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Cooperative-stop every LIVE registered thread (session-filtered).

        Dead threads are skipped untouched; registry entries are left in
        place (use ``cleanup_dead`` to sweep them).

        A worker counts as live while EITHER body is: the supervisor thread or
        the runtime process behind it (§5.1). Under process mode the thread is
        deliberately never started, so ``is_alive()`` alone would skip exactly
        the children this sweep exists to reap.
        """
        results: List[Dict[str, Any]] = []
        for key, thread in list(self._registry.get_all_workers().items()):
            # S2: session narrowing goes through key_matches, never ``key[0]``.
            if not key_matches(key, session_id=session_id):
                continue
            if not self._is_alive(thread) and not _body_is_alive(thread):
                continue
            key_session, key_name, key_instance, _key_workspace = key_parts(key)
            exited = self._stop_thread(thread, key_name)
            results.append(
                {
                    "session_id": key_session,
                    "worker_name": key_name,
                    "instance_id": key_instance,
                    "stopped": exited,
                    "status": getattr(thread, "status", None),
                }
            )
        return results

    def cleanup_dead(self, session_id: Optional[str] = None) -> int:
        """Unregister every non-alive entry (session-filtered); keep live ones.

        Returns the number of entries removed.
        """
        removed = 0
        for key, thread in list(self._registry.get_all_workers().items()):
            # S2: session narrowing goes through key_matches, never ``key[0]``.
            if not key_matches(key, session_id=session_id):
                continue
            if self._is_alive(thread):
                continue
            key_session, key_name, key_instance, key_workspace = key_parts(key)
            self._registry.unregister_worker(
                key_session,
                key_name,
                key_instance,
                default=None,
                epoch=getattr(thread, "_generation", None),
                workspace_id=key_workspace,
            )
            removed += 1
        return removed

    def stop_all_by_name(
        self, worker_name: str, session_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Stop AND unregister every instance of *worker_name*.

        This is the force-replacement pre-step: stale instances are removed
        from the registry before any cap check, exactly mirroring the
        ``force=True`` semantics in worker.py, so a subsequent spawn of the
        same name never counts the replaced instances against the cap.
        """
        results: List[Dict[str, Any]] = []
        for key, thread in list(self._registry.get_all_workers().items()):
            # S2: both narrowings go through key_matches, never ``key[0]``/``key[1]``.
            if not key_matches(key, worker_name=worker_name, session_id=session_id):
                continue
            key_session, key_name, key_instance, key_workspace = key_parts(key)
            self._stop_thread(thread, worker_name)
            self._registry.unregister_worker(
                key_session,
                key_name,
                key_instance,
                default=None,
                epoch=getattr(thread, "_generation", None),
                workspace_id=key_workspace,
            )
            results.append(
                {
                    "session_id": key_session,
                    "status": getattr(thread, "status", None),
                }
            )
        return results

    def force_replace(
        self,
        worker_name: str,
        spawner: Optional[Callable[[], Any]] = None,
        session_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Force-replace a worker: stop+unregister stale instances, then spawn.

        *spawner* is a zero-arg callable returning the NEW thread (the same
        seam worker.py's spawn path will use later). The replacement is
        registered under ``(session_id or "", worker_name, iid)`` where *iid*
        comes from ``thread.instance_id`` when present. The spawn cap is
        deliberately NOT consulted: stale entries were removed first.
        """
        stopped = self.stop_all_by_name(worker_name, session_id=session_id)
        spawned_thread = None
        if spawner is not None:
            spawned_thread = spawner()
            iid = int(getattr(spawned_thread, "instance_id", 1) or 1)
            self.register_worker(
                session_id or "",
                worker_name,
                spawned_thread,
                instance_id=iid,
                workspace_id=spawned_thread.workspace_id,
            )
        return {
            "worker_name": worker_name,
            "stopped": stopped,
            "spawned": spawned_thread is not None,
            "thread": spawned_thread,
        }

    def request_worker(
        self,
        session_id: str,
        query: Any,
        context_preference: Optional[Dict[str, Any]] = None,
        force: bool = False,
        spawner: Optional[Callable[[], Any]] = None,
        max_workers: Optional[int] = None,
        timeout: Optional[float] = None,
        grace: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Deliver a query to a session worker, reusing or spawning as needed.

        *force=True* clears the session (stop + unregister every entry)
        before any reuse/cap logic, mirroring the stale-instance semantics
        of ``force_replace``. When *context_preference* names a worker (a
        dict with ``worker_name`` and optionally ``context_tag``), the first
        LIVE registered thread matching the name/tag is reused; otherwise a
        new worker is spawned through the zero-arg *spawner* callable. A
        full live cap raises ``WorkerCapExceeded``; a missing spawner raises
        ``ValueError``. Delivery BLOCKS via ``deliver_query_and_block`` and
        the returned envelope carries a ``delivery`` marker. When *timeout*
        is None the thread's resolved ``_timeout_seconds`` (the session-owned
        worker timeout chain) is propagated as the query wait, so the block
        always matches the worker's own soft-timeout deadline.
        """
        force_replaced = False
        if force:
            self._clear_session(session_id)
            force_replaced = True

        if isinstance(context_preference, dict) and context_preference.get(
            "worker_name"
        ):
            pref_name = context_preference["worker_name"]
            pref_tag = context_preference.get("context_tag")
            for thread in self.alive_workers(session_id):
                if thread.worker_name != pref_name:
                    continue
                if pref_tag is not None and getattr(thread, "context_tag", None) != pref_tag:
                    continue
                # No explicit timeout → propagate the thread's resolved
                # session-owned ``_timeout_seconds`` so the query wait matches
                # the worker's own soft-timeout deadline (+ grace).
                _timeout = (
                    timeout
                    if timeout is not None
                    else getattr(thread, "_timeout_seconds", None)
                )
                envelope = deliver_query_and_block(
                    thread, query, timeout=_timeout, grace=grace, worker_name=pref_name
                )
                envelope["delivery"] = {
                    "reused": True,
                    "spawned": False,
                    "force_replaced": force_replaced,
                }
                return envelope

        cap = self.effective_max_workers(max_workers)
        live = self.live_count(session_id)
        if live >= cap:
            raise WorkerCapExceeded(session_id, cap, live)
        if not callable(spawner):
            raise ValueError("request_worker requires a callable spawner to spawn")
        thread = spawner()
        name = getattr(thread, "worker_name", None) or "worker"
        iid = int(getattr(thread, "instance_id", 1) or 1)
        self.register_worker(
            session_id,
            name,
            thread,
            instance_id=iid,
            workspace_id=thread.workspace_id,
        )
        # No explicit timeout → propagate the thread's resolved
        # session-owned ``_timeout_seconds`` (see reuse branch above).
        _timeout = (
            timeout
            if timeout is not None
            else getattr(thread, "_timeout_seconds", None)
        )
        envelope = deliver_query_and_block(
            thread, query, timeout=_timeout, grace=grace, worker_name=name
        )
        envelope["delivery"] = {
            "reused": False,
            "spawned": True,
            "force_replaced": force_replaced,
        }
        return envelope

    def pause_worker(
        self,
        session_id: str,
        worker_name: str,
        instance_id: int = 1,
        *,
        workspace_id: str,
    ) -> Dict[str, Any]:
        """Pause a session worker (thin wrapper, raises WorkerControlError)."""
        return self._control_worker(
            "pause", session_id, worker_name, instance_id, workspace_id=workspace_id
        )

    def resume_worker(
        self,
        session_id: str,
        worker_name: str,
        instance_id: int = 1,
        *,
        workspace_id: str,
    ) -> Dict[str, Any]:
        """Resume a session worker (thin wrapper, raises WorkerControlError)."""
        return self._control_worker(
            "resume", session_id, worker_name, instance_id, workspace_id=workspace_id
        )

    def reset_worker(
        self,
        session_id: str,
        worker_name: str,
        instance_id: int = 1,
        *,
        workspace_id: str,
    ) -> Dict[str, Any]:
        """Reset a session worker (thin wrapper, raises WorkerControlError)."""
        return self._control_worker(
            "reset", session_id, worker_name, instance_id, workspace_id=workspace_id
        )

    def start_stale_check(
        self,
        interval: Optional[float] = None,
        stale_after: Optional[float] = None,
    ) -> PeriodicStaleCheck:
        """Start a PeriodicStaleCheck over this manager's registry and return it.

        The checker is NOT auto-started by the manager; callers start it
        explicitly (e.g. once per session) and own its ``stop()``/``join()``.
        Defaults come from the ``PeriodicStaleCheck`` constructor
        (``HEARTBEAT_INTERVAL_S`` / ``HEARTBEAT_STALE_AFTER_S``).

        S7c: idempotent. A second call returns the checker already running
        instead of starting a second thread over the same registry -- two
        checkers would interrupt the same worker twice and neither caller would
        own the extra one. A checker that has been stopped is replaced.
        """
        existing = self._stale_checker
        if existing is not None and existing.is_alive():
            return existing
        checker = PeriodicStaleCheck(
            self._registry,
            interval=HEARTBEAT_INTERVAL_S if interval is None else interval,
            stale_after=HEARTBEAT_STALE_AFTER_S if stale_after is None else stale_after,
        )
        checker.start()
        self._stale_checker = checker
        return checker

    def ensure_stale_monitor(self) -> Any:
        """Start the process-wide ANNOUNCE-ONLY stale watchdog (idempotent).

        S7c: this is the seam that gives the never-started stale machinery a
        production caller, and it starts the *announce-only* watchdog, not
        ``start_stale_check`` -- the latter interrupts in-flight executions, and
        phase A of this work must not act on an age reading.

        The import is deferred to call time so ``worker_manager`` keeps its
        acyclic import graph.

        **Correction (measured 2026-12-05, at HEAD):** this paragraph used to
        say "``worker_thread`` imports this module, so this module may not
        import anything above it at module scope." Measured:
        ``grep -c worker_manager tools/workspace/worker_thread.py`` returns
        ``0`` — ``worker_thread`` does not import this module at all. The only
        edge between the two runs the other way: this module imports
        ``tools.workspace.worker_thread`` at function scope (line 259). The
        deferral below is unchanged; only the stated direction was wrong.
        """
        from tools.workspace.worker_stale_watchdog import ensure_watchdog

        return ensure_watchdog()

    def stop_stale_monitor(self, timeout: Optional[float] = None) -> bool:
        """Stop the process-wide stale watchdog; ``True`` when one was running."""
        from tools.workspace.worker_stale_watchdog import stop_watchdog

        return stop_watchdog(timeout=timeout)

    def _control_worker(
        self,
        action: str,
        session_id: str,
        worker_name: str,
        instance_id: int = 1,
        *,
        workspace_id: str,
    ) -> Dict[str, Any]:
        """Run a control method on a registered thread.

        Every action is called zero-arg except ``"pause"``, which is an
        OPERATOR action and is therefore called ``manual_only=True`` so a later
        query cannot silently release it (only ``resume()`` does).
        """
        thread = self.get_worker(
            session_id,
            worker_name,
            instance_id=instance_id,
            workspace_id=workspace_id,
        )
        if thread is None:
            return {
                "found": False,
                "action": action,
                "worker_name": worker_name,
                "instance_id": instance_id,
            }
        method = getattr(thread, action, None)
        if not callable(method):
            raise WorkerControlError(
                "{}({}) has no callable '{}' method (unsupported until W3?)".format(
                    worker_name, instance_id, action
                )
            )
        if action == "pause":
            # Manager-initiated pause is an OPERATOR action: mark it owned, so
            # a later query does not silently release it (only resume does).
            method(manual_only=True)
        else:
            method()
        return {
            "found": True,
            "action": action,
            "worker_name": worker_name,
            "instance_id": instance_id,
            "status": getattr(thread, "status", None),
        }

    def _clear_session(self, session_id: str) -> None:
        """Stop and unregister every registered thread for a session."""
        self.stop_all(session_id)
        key = session_id or ""
        for (sid, _name, _iid, key_workspace), _thread in list(
            self._registry.get_all_workers().items()
        ):
            if sid == key:
                self.unregister_worker(
                    sid,
                    _name,
                    instance_id=_iid,
                    epoch=getattr(_thread, "_generation", None),
                    workspace_id=key_workspace,
                )

    # -- internals ----------------------------------------------------------

    @staticmethod
    def _is_alive(thread: Any) -> bool:
        """Defensive liveness check (same fallback as worker.py: treat an
        object without a working ``is_alive`` as alive so it is never
        spuriously swept as dead)."""
        alive = getattr(thread, "is_alive", None)
        if callable(alive):
            try:
                return bool(alive())
            except Exception:
                return False
        return True

    def _stop_thread(self, thread: Any, worker_name: str) -> bool:
        """Kill + bounded join.

        PHASE 2.1a: ``thread.stop()`` now DETACHES (parks the worker and
        returns), so a manager stop that leaves the instance running must call
        ``kill()`` -- with a ``stop()`` fallback for lightweight thread doubles
        that predate the split.

        S7b-3: when the thread's ``kill`` takes a ``journal_reason``, this
        stop HANDS THE REASON OVER (``_MANAGER_STOP_JOURNAL_REASON``) so the
        inflight journal records the turn as ``cancelled`` and its job as
        ``stopped``.  Threads (and test doubles) that predate the keyword keep
        the plain zero-arg call -- the journal is bookkeeping, never a
        requirement for stopping.
        """
        _kill = getattr(thread, "kill", None)
        if callable(_kill) and _accepts_journal_reason(_kill):
            try:
                _kill(journal_reason=_MANAGER_STOP_JOURNAL_REASON)
            except Exception:
                pass
            return wait_for_worker_exit(thread, worker_name)
        _killer = _kill or getattr(thread, "stop", None)
        if callable(_killer):
            try:
                _killer()
            except Exception:
                pass
        return wait_for_worker_exit(thread, worker_name)


# -- stale-check opt-in flag --------------------------------------------------

_STALE_CHECK_ENV = "WORKER_STALE_CHECK_ENABLED"
_STALE_CHECK_TRUTHY = {"1", "true", "yes", "on"}

# The "reaper is DISABLED" notice used to be emitted on EVERY
# ``get_manager()`` call -- i.e. on every workers-active HTTP poll -- which put
# it in the production log ~23k times. It is an operator notice, not a
# per-request diagnostic, so it is announced at most once per process.
#
# The dedupe key is the IDENTITY of the manager last announced for, not a bare
# bool: production only ever passes the ``_MANAGER_INSTANCE`` singleton (so
# exactly one warning per process), while a test that hands in a fresh stub
# still gets the warning for that stub. ``None`` = nothing announced yet.
_ANNOUNCE_LOCK = threading.Lock()
_STALE_CHECK_ANNOUNCED_FOR: Optional[object] = None
_STALE_MONITOR_ERROR_ANNOUNCED = False


def stale_check_enabled() -> bool:
    """Whether the interrupting stale-worker reaper should be wired.

    OFF by default. The reaper's ``_check_detached_ttl`` is the only thing
    that enforces detached-worker TTL, but its ``_interrupt`` also kills
    in-flight executions of heartbeat-stale workers -- which the
    announce-only watchdog deliberately never does. Opt in explicitly.
    """
    return (os.environ.get(_STALE_CHECK_ENV) or "").strip().lower() in _STALE_CHECK_TRUTHY


def ensure_stale_check(manager) -> bool:
    """Wire the stale-worker reaper if it is enabled, else say so loudly.

    Returns True when the reaper was started.
    """
    if stale_check_enabled():
        manager.start_stale_check()
        return True
    global _STALE_CHECK_ANNOUNCED_FOR
    with _ANNOUNCE_LOCK:
        already_announced = _STALE_CHECK_ANNOUNCED_FOR is manager
        if not already_announced:
            _STALE_CHECK_ANNOUNCED_FOR = manager
    if already_announced:
        logger.debug(
            "%s is not set: stale-worker reaper still DISABLED (already "
            "announced for this manager; not repeating).",
            _STALE_CHECK_ENV,
        )
        return False
    logger.warning(
        "%s is not set: the stale-worker reaper is DISABLED. Detached "
        "workers will NOT be reaped and will stay parked until an operator "
        "resumes or kills them by hand.",
        _STALE_CHECK_ENV,
    )
    return False


# -- module-level singleton accessor ------------------------------------------

_MANAGER_LOCK = threading.Lock()
_MANAGER_INSTANCE: Optional[WorkerManager] = None


def get_manager() -> WorkerManager:
    """Return the process-wide WorkerManager singleton (lazily created).

    S7c: every production user of the manager reaches it here (the workspace and
    global routes), so this is also where the announce-only stale monitor is
    started -- once, idempotently, and only on the singleton path. Best-effort:
    a supervisor endpoint must never fail because a watchdog could not start.
    """
    global _MANAGER_INSTANCE
    if _MANAGER_INSTANCE is None:
        with _MANAGER_LOCK:
            if _MANAGER_INSTANCE is None:
                _MANAGER_INSTANCE = WorkerManager()
    try:
        _MANAGER_INSTANCE.ensure_stale_monitor()
        ensure_stale_check(_MANAGER_INSTANCE)
    except Exception as exc:  # noqa: BLE001 - a monitor must not break the caller
        # Same hot path as the notice above: one emission per process, so a
        # persistent watchdog failure cannot flood the log every poll.
        global _STALE_MONITOR_ERROR_ANNOUNCED
        with _ANNOUNCE_LOCK:
            first_error = not _STALE_MONITOR_ERROR_ANNOUNCED
            _STALE_MONITOR_ERROR_ANNOUNCED = True
        if first_error:
            logger.warning("stale monitor/reaper could not be started: %s", exc)
        else:
            logger.debug("stale monitor/reaper still could not be started: %s", exc)
    return _MANAGER_INSTANCE
