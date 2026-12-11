# tools/workspace/job_registry.py
"""
Worker job registry (Phase 2B) -- in-memory, thread-safe tracking of
non-blocking worker jobs (action='submit_query').

The registry mirrors WORKER_* global events into a small bounded store so
callers that used ``submit_query`` (which returns immediately with a job_id)
can poll progress and results via ``job_status`` without blocking on the
worker. The full result envelope is stored so callers can inspect the final
answer after the worker completes.

Stdlib + agent.events only. Every public method is safe to call when the
event bus is unavailable; nothing here ever raises for the caller.
"""

from __future__ import annotations

import copy
import logging
import threading
from datetime import datetime, timezone
from typing import Optional

try:
    from agent.events import EventType, global_event_bus
except ImportError:  # pragma: no cover - event stack unavailable
    EventType = None
    global_event_bus = None

# Centralized literal defaults (Phase A consolidation). Re-exported here so
# existing importers/tests keep seeing the same names on this module.
from agent.config.defaults import (
    JOB_REGISTRY_MAX_JOBS,
    PREVIEW_CAP,
    PARTIAL_PREVIEW_CAP,
    TERMINAL_STATUSES,
)

# Module logger: a cross-session job read is recorded here (WARNING) so that
# probing another session's job ids stays visible to operators.
logger = logging.getLogger(__name__)

# Worker event type names the registry mirrors into job status transitions.
_JOB_EVENT_TYPES = (
    "worker_running",
    "worker_partial_result",
    "worker_completed",
    "worker_timeout",
    "worker_error",
)


def _now_iso() -> str:
    """Current UTC time as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


class WorkerJobRegistry:
    """Thread-safe, bounded, event-fed store of non-blocking worker jobs.

    Job records are keyed by ``query_id`` (the job_id returned by
    action='submit_query'). All read accessors return deep copies, so
    callers can never mutate the registry's internal state.
    """

    def __init__(self, event_bus=None):
        self._event_bus = event_bus if event_bus is not None else global_event_bus
        self._lock = threading.RLock()
        self._jobs: dict = {}
        self._subscribed = False
        # Completions recorded by complete() that no reader has consumed yet.
        self._completions_unread = 0

    # -- subscription --------------------------------------------------

    def ensure_subscribed(self) -> bool:
        """Subscribe to WORKER_* events (idempotent). Returns True on success."""
        if self._subscribed:
            return True
        if self._event_bus is None or EventType is None or not hasattr(self._event_bus, "subscribe"):
            return False
        try:
            for type_name in _JOB_EVENT_TYPES:
                self._event_bus.subscribe(EventType(type_name), self._on_event)
            self._subscribed = True
        except Exception:
            self._subscribed = False
        return self._subscribed

    # -- event feed ----------------------------------------------------

    def _on_event(self, event) -> None:
        """Mirror a WORKER_* event into the job store. Never raises."""
        try:
            _raw_type = getattr(event, "type", None)
            type_str = getattr(_raw_type, "value", None)
            if type_str is None and isinstance(_raw_type, str):
                type_str = _raw_type
            data = getattr(event, "data", None) or {}
            job_id = data.get("query_id")
            if not job_id:
                return
            worker_name = data.get("worker_name")
            session_id = data.get("session_id")
            if type_str == "worker_running":
                self.update(job_id, status="running",
                            worker_name=worker_name, session_id=session_id)
            elif type_str == "worker_partial_result":
                self.update(job_id, status="partial",
                            preview=str(data.get("content") or "")[:PARTIAL_PREVIEW_CAP],
                            worker_name=worker_name, session_id=session_id)
            elif type_str == "worker_timeout":
                self.update(job_id, status="timeout", completed_at=_now_iso(),
                            worker_name=worker_name, session_id=session_id)
            elif type_str == "worker_error":
                self.update(job_id, status="error",
                            preview=str(data.get("error") or "")[:PARTIAL_PREVIEW_CAP],
                            completed_at=_now_iso(),
                            worker_name=worker_name, session_id=session_id)
            elif type_str == "worker_completed":
                self.update(job_id, status="completed",
                            preview=str(data.get("content") or data.get("status") or "")[:PARTIAL_PREVIEW_CAP],
                            completed_at=_now_iso(),
                            worker_name=worker_name, session_id=session_id)
        except Exception:
            pass

    # -- mutations -----------------------------------------------------

    def register(self, job_id: str, worker_name: str, session_id=None,
                 instance_id=None) -> Optional[dict]:
        """Register a submitted job. Returns the stored record (deep copy)."""
        if not job_id:
            return None
        with self._lock:
            # Registering a job that already ENDED must not resurrect it. The
            # submission paths enqueue first and register second (all-or-nothing),
            # so a body that answers very quickly -- or a process-mode child whose
            # reply beats the supervisor's next statement -- can complete the
            # record before this line runs. Overwriting "completed" with
            # "submitted" here would leave that job looking forever in flight to
            # every later job_status / join.
            existing = self._jobs.get(job_id)
            if existing is not None and existing.get("status") in TERMINAL_STATUSES:
                # ...but adopt the identity this call brings: a record created
                # on demand by complete()/terminalize() carries no worker
                # attribution, and jobs() filters on worker_name/instance_id.
                for key, value in (
                    ("worker_name", worker_name),
                    ("session_id", session_id or ""),
                    ("instance_id", instance_id),
                ):
                    if not existing.get(key) and value:
                        existing[key] = value
                return copy.deepcopy(existing)
            self._evict_if_needed_locked()
            now = _now_iso()
            record = {
                "job_id": job_id,
                "worker_name": worker_name,
                "session_id": session_id or "",
                "instance_id": instance_id,
                "status": "submitted",
                "created_at": now,
                "updated_at": now,
                "completed_at": None,
                "preview": "",
                "result": None,
            }
            self._jobs[job_id] = record
            return copy.deepcopy(record)

    def update(self, job_id: str, **fields) -> Optional[dict]:
        """Update an existing job record (no-op for unknown jobs)."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            for key, value in fields.items():
                if key in ("worker_name", "session_id", "instance_id", "status", "completed_at", "preview"):
                    job[key] = value
            job["updated_at"] = _now_iso()
            return copy.deepcopy(job)

    def terminalize(self, job_id: str, status: str = "paused",
                    envelope=None, *, worker_name=None, session_id=None,
                    instance_id=None,
                    work_may_still_be_running: bool = False) -> Optional[dict]:
        """Terminate a job with a non-completed terminal status (no-op if already terminal).

        Used when a job is interrupted (e.g. Pause All while the worker is
        mid-query): the in-flight job must not stay 'running' forever and
        must not later be completed or restarted. Creates the record on
        demand (like ``complete``) so synchronous query paths that carry a
        query_id also get a terminal record.

        ``worker_name``/``session_id``/``instance_id`` are RECORDED so a
        later ownership check can attribute the job to the caller that
        created it: a record created on demand takes them verbatim, and an
        existing record only adopts a field that is still empty/None (an
        identity already on the record is never overwritten). Nothing is
        enforced here -- this method does not police ownership. Omitting
        them yields an unattributed record (``session_id == ""``,
        ``worker_name``/``instance_id`` ``None``).

        ``work_may_still_be_running`` writes that key (``True``) onto the
        record; it is written ONLY when True, so every other terminal status
        keeps the record's shape unchanged.
        """
        with self._lock:
            existing = self._jobs.get(job_id)
            if existing is not None and existing.get("status") in TERMINAL_STATUSES:
                self._adopt_identity_locked(existing, worker_name, session_id, instance_id)
                return copy.deepcopy(existing)
            job = existing
            if job is None:
                self._evict_if_needed_locked()
                now = _now_iso()
                job = {
                    "job_id": job_id,
                    "worker_name": worker_name,
                    "session_id": session_id or "",
                    "instance_id": instance_id,
                    "status": "submitted",
                    "created_at": now,
                    "updated_at": now,
                    "completed_at": None,
                    "preview": "",
                    "result": None,
                }
                self._jobs[job_id] = job
            else:
                self._adopt_identity_locked(job, worker_name, session_id, instance_id)
            job["status"] = status
            if work_may_still_be_running:
                job["work_may_still_be_running"] = True
            if envelope is not None:
                job["result"] = copy.deepcopy(envelope) if isinstance(envelope, dict) else envelope
                job["preview"] = (
                    str((envelope or {}).get("content", ""))[:PREVIEW_CAP]
                    if isinstance(envelope, dict)
                    else ""
                )
            job["completed_at"] = _now_iso()
            job["updated_at"] = job["completed_at"]
            return copy.deepcopy(job)

    def complete(self, job_id: str, envelope, *, worker_name=None,
                 session_id=None, instance_id=None) -> Optional[dict]:
        """Store the final result envelope for a job (status -> completed).

        Creates the record on demand so jobs that were never explicitly
        registered (e.g. synchronous query paths that still carry a
        query_id) still end up with a completed record. Jobs that already
        reached a terminal status are left untouched.

        ``worker_name``/``session_id``/``instance_id`` are RECORDED so a
        later ownership check can attribute the job to the caller that
        created it: a record created on demand takes them verbatim, and an
        existing record only adopts a field that is still empty/None (an
        identity already on the record is never overwritten). Nothing is
        enforced here. Omitting them yields an unattributed record
        (``session_id == ""``, ``worker_name``/``instance_id`` ``None``).
        """
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None and job.get("status") in TERMINAL_STATUSES:
                self._adopt_identity_locked(job, worker_name, session_id, instance_id)
                return copy.deepcopy(job)
            if job is None:
                self._evict_if_needed_locked()
                now = _now_iso()
                job = {
                    "job_id": job_id,
                    "worker_name": worker_name,
                    "session_id": session_id or "",
                    "instance_id": instance_id,
                    "status": "submitted",
                    "created_at": now,
                    "updated_at": now,
                    "completed_at": None,
                    "preview": "",
                    "result": None,
                }
                self._jobs[job_id] = job
            else:
                self._adopt_identity_locked(job, worker_name, session_id, instance_id)
            job["status"] = "completed"
            job["result"] = copy.deepcopy(envelope) if isinstance(envelope, dict) else envelope
            job["preview"] = (
                str((envelope or {}).get("content", ""))[:PREVIEW_CAP]
                if isinstance(envelope, dict)
                else ""
            )
            job["completed_at"] = _now_iso()
            job["updated_at"] = job["completed_at"]
            self._completions_unread += 1
            return copy.deepcopy(job)

    # -- reads ---------------------------------------------------------

    def job(self, job_id: str, *, session_id=None) -> Optional[dict]:
        """Deep copy of one job record, or None.

        ``session_id`` scopes the read to the caller's session. A record that
        carries a DIFFERENT non-empty session is denied -- identically to an
        unknown job id -- and the attempt is logged as a session mismatch. A
        record with no session attribution stays readable (fail-safe: never
        deny what cannot be attributed).
        """
        with self._lock:
            job = self._jobs.get(job_id)
            rec_session = (job.get("session_id") or "") if job is not None else ""
            mismatched = bool(
                job is not None
                and session_id is not None
                and rec_session
                and rec_session != session_id
            )
            if job is not None and not mismatched:
                return copy.deepcopy(job)
        if mismatched:
            logger.warning(
                "job read denied: session mismatch for job %s "
                "(caller session=%s, record session=%s)",
                job_id, session_id, rec_session,
            )
        return None

    def jobs(self, worker_name=None, status=None, instance_id=None, *,
             session_id=None) -> list:
        """Deep copies of all job records, optionally filtered.

        ``session_id`` is applied ONLY when supplied: the caller's own records
        plus records with no session attribution are kept, another session's
        records are dropped. With no ``session_id`` there is no session
        filter at all.
        """
        with self._lock:
            out = []
            for job in self._jobs.values():
                if worker_name is not None and job.get("worker_name") != worker_name:
                    continue
                if status is not None and job.get("status") != status:
                    continue
                if instance_id is not None and job.get("instance_id") != instance_id:
                    continue
                if session_id is not None:
                    rec_session = job.get("session_id") or ""
                    if rec_session and rec_session != session_id:
                        continue
                out.append(copy.deepcopy(job))
            return out

    def completions_unread(self) -> int:
        """Completions recorded by ``complete()`` since the last clear."""
        with self._lock:
            return self._completions_unread

    def clear_completions_unread(self) -> int:
        """Reset the unread-completion counter; returns the previous value."""
        with self._lock:
            unread = self._completions_unread
            self._completions_unread = 0
            return unread

    # -- internals -----------------------------------------------------

    def _adopt_identity_locked(self, job: dict, worker_name, session_id,
                               instance_id) -> None:
        """Fill identity fields that are still empty/None; never overwrite.

        Mirrors ``register()``: a record created on demand by
        ``complete()``/``terminalize()`` may carry no worker attribution, and
        ``jobs()`` filters on worker_name/instance_id, so a later caller that
        knows the identity may backfill it -- but a value already present is
        authoritative and is left alone. Caller must hold ``self._lock``.
        """
        for key, value in (
            ("worker_name", worker_name),
            ("session_id", session_id or ""),
            ("instance_id", instance_id),
        ):
            if not job.get(key) and value:
                job[key] = value

    def _evict_if_needed_locked(self) -> None:
        """Evict oldest jobs (by created_at) when the store is at capacity."""
        while len(self._jobs) >= JOB_REGISTRY_MAX_JOBS:
            if not self._jobs:
                return
            oldest = min(self._jobs, key=lambda k: self._jobs[k]["created_at"])
            del self._jobs[oldest]


# Module-level singleton (mirrors the worker_lifecycle observer pattern).
_WORKER_JOB_REGISTRY = None


def _get_worker_job_registry():
    """Return the module-level WorkerJobRegistry singleton (best-effort).

    Creates and subscribes it on first use. Never raises -- callers may
    ignore the result when the registry is unavailable.
    """
    global _WORKER_JOB_REGISTRY
    if _WORKER_JOB_REGISTRY is None:
        _WORKER_JOB_REGISTRY = WorkerJobRegistry()
        try:
            _WORKER_JOB_REGISTRY.ensure_subscribed()
        except Exception:
            pass
    return _WORKER_JOB_REGISTRY
