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
from collections import deque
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
    COMPLETION_LOG_CAP,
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
        # One condition variable on the SAME lock as the store: a join waiter
        # blocks here instead of sleep-polling, and every mutation wakes it.
        self._cond = threading.Condition(self._lock)
        # Threads currently blocked in wait_for_change (introspection only).
        self._waiters = 0
        self._jobs: dict = {}
        self._subscribed = False
        # Completions recorded by complete()/terminalize() that no reader has
        # consumed yet.
        self._completions_unread = 0
        # Bounded, monotonically sequenced log of terminal transitions. The
        # sequence number is the cursor token for completions_since(); an
        # entry evicted from the deque is counted as declared loss.
        self._completion_seq = 0
        self._completion_log = deque(maxlen=COMPLETION_LOG_CAP)
        self._completions_dropped = 0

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
                self._apply_terminal_event(job_id, "timeout",
                                           worker_name=worker_name, session_id=session_id)
            elif type_str == "worker_error":
                self._apply_terminal_event(
                    job_id, "error",
                    preview=str(data.get("error") or "")[:PARTIAL_PREVIEW_CAP],
                    worker_name=worker_name, session_id=session_id)
            elif type_str == "worker_completed":
                self._apply_terminal_event(
                    job_id, "completed",
                    preview=str(data.get("content") or data.get("status") or "")[:PARTIAL_PREVIEW_CAP],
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
                self._cond.notify_all()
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
            self._cond.notify_all()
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
            self._cond.notify_all()
            return copy.deepcopy(job)

    def _apply_terminal_event(self, job_id: str, status: str, *, preview=None,
                              worker_name=None, session_id=None) -> Optional[dict]:
        """Write an event-fed terminal transition AND record its completion.

        The WORKER_* feed used to reach these three statuses through
        ``update()``, which is a plain field write: the record went terminal
        while ``completions_unread()`` stayed where it was and
        ``completions_since()`` returned nothing. Every completion reader (the
        notice cursor, the unread badge) was therefore blind to a job that
        ended by timeout or error -- the two endings that have NO
        ``complete()``/``terminalize()`` call of their own. This is the
        event-fed half of ``complete()``: the same fields, written under one
        lock, plus exactly one ``_record_completion_locked`` for the
        transition.

        Deliberately NOT on-demand: an event for a job id this registry never
        stored still creates nothing (``update()``'s contract). ``complete()``
        is the only writer that mints a record from an event-free path, and
        minting one here would let a bare event pre-empt the authoritative
        result envelope a later ``complete()`` would then refuse to store.

        An already-terminal record is re-stamped exactly as ``update()`` did
        (status/preview/completed_at are overwritten) but is NOT counted a
        second time: that job's completion was recorded when it first went
        terminal.
        """
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            was_terminal = job.get("status") in TERMINAL_STATUSES
            fields = {
                "status": status,
                "completed_at": _now_iso(),
                "worker_name": worker_name,
                "session_id": session_id,
            }
            if preview is not None:
                fields["preview"] = preview
            record = self.update(job_id, **fields)
            if not was_terminal:
                self._record_completion_locked(job, status)
            return record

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
            self._record_completion_locked(job, job["status"])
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
            self._record_completion_locked(job, job["status"])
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
        """Completions recorded by ``complete()``/``terminalize()`` since the
        last clear."""
        with self._lock:
            return self._completions_unread

    def clear_completions_unread(self) -> int:
        """Reset the unread-completion counter; returns the previous value."""
        with self._lock:
            unread = self._completions_unread
            self._completions_unread = 0
            return unread

    def completion_seq(self) -> int:
        """Sequence number of the most recent completion record (0 if none)."""
        with self._lock:
            return self._completion_seq

    def completions_since(self, seq: int, *, session_id=None) -> list:
        """Completion records whose sequence number is greater than ``seq``.

        Returns deep copies in ascending sequence order. The read is PURE: it
        never advances or stores a cursor, so several readers can page
        independently and repeating the same call returns the same answer.

        ``session_id`` is applied ONLY when supplied, with the ``jobs()``
        rule: the caller's own records plus unattributed ones are kept, another
        session's records are dropped.

        Durability is deliberately honest: this log lives in process memory
        only. It does not survive a restart and is not shared between
        registry instances, so a gap in sequence numbers means either a
        declared eviction (see ``completions_dropped()``) or a different
        process -- never that a record was silently lost.
        """
        with self._lock:
            out = []
            for entry in self._completion_log:
                if entry["seq"] <= seq:
                    continue
                if session_id is not None:
                    rec_session = entry.get("session_id") or ""
                    if rec_session and rec_session != session_id:
                        continue
                out.append(copy.deepcopy(entry))
            return out

    def completions_dropped(self) -> int:
        """Completion records evicted from the bounded log (declared loss)."""
        with self._lock:
            return self._completions_dropped

    # -- change notification -------------------------------------------

    def wait_for_change(self, timeout: float) -> bool:
        """Block until the registry mutates, or until ``timeout`` elapses.

        This registry is the ONE notifier for its store.  A waiter blocks here
        and re-reads its own predicate after every wake -- a spurious wake and a
        timeout are indistinguishable on purpose, so the loop must always go
        back and look.  Callers must never ``time.sleep``-poll the store again:
        a poll slice is a latency floor on every terminal transition, and this
        condition variable is the fix for it.

        Returns True when notified, False on timeout.
        """
        with self._cond:
            self._waiters += 1
            try:
                return self._cond.wait(timeout)
            finally:
                self._waiters -= 1

    def waiting(self) -> int:
        """Number of threads currently blocked in ``wait_for_change``."""
        with self._lock:
            return self._waiters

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

    def _record_completion_locked(self, job: dict, status: str) -> int:
        """Record one terminal transition in the bounded completion log.

        Caller must hold ``self._lock``. The sequence number is monotonic and
        never rewinds: it keeps increasing even while the log is full, so a
        cursor that misses an entry can attribute the gap to eviction rather
        than to a lost write. Eviction is therefore DECLARED loss -- the
        oldest entry is dropped, ``_completions_dropped`` moves up, and the
        gap stays visible in the surviving sequence numbers.

        The unread counter is incremented here (and only here) so the counter
        and the log cannot drift apart. Returns the entry sequence number.
        """
        self._completion_seq += 1
        at_capacity = len(self._completion_log) == self._completion_log.maxlen
        self._completion_log.append({
            "seq": self._completion_seq,
            "job_id": job.get("job_id"),
            "worker_name": job.get("worker_name"),
            "instance_id": job.get("instance_id"),
            "session_id": job.get("session_id") or "",
            "status": status,
            "completed_at": job.get("completed_at"),
        })
        if at_capacity:
            self._completions_dropped += 1
        self._completions_unread += 1
        # This is the ONE place a terminal transition is recorded, so it is the
        # one place a completion waiter has to be woken -- complete(),
        # terminalize() and the event-fed terminal path all land here.
        self._cond.notify_all()
        # ...and the BUS doorbell too, so a waiter that waits on the channel (a
        # ``join``) is woken by the same transition.  AFTER the fields are
        # terminal and AFTER notify_all: a waiter the bus wakes re-reads the
        # RECORD, which is already terminal, and the registry record stays the
        # only source of the result.
        self._publish_bus_wake_locked(job, status)
        return self._completion_seq

    def _publish_bus_wake_locked(self, job: dict, status: str) -> None:
        """Publish the bus wake for one terminal transition (best effort).

        ADDITIVE to the registry's own condition variable: ``wait_for_change``
        is still notified above, and this only advances the channel a blocking
        ``join`` waits on (``job:<id>:done``, and ``worker:<name>:done`` when
        the record carries a worker).  A second publish on the same channel
        (the host-solver watcher publishes ``job:<id>:done`` itself) is just
        another ``seq`` -- harmless, a wait never consumes an advance.  A bus
        failure is swallowed: a doorbell must never break a record write.

        Caller must hold ``self._lock``.
        """
        try:
            from tools.signal_bus import SIGNAL_BUS as signal_bus
        except Exception:  # pragma: no cover - defensive
            return
        job_id = job.get("job_id")
        worker_name = job.get("worker_name")
        channels = []
        if job_id:
            channels.append(f"job:{job_id}:done")
        if worker_name:
            channels.append(f"worker:{worker_name}:done")
        if not channels:
            return
        payload = {
            "job_id": job_id,
            "worker_name": worker_name,
            "status": status,
            "session_id": job.get("session_id") or "",
            "completed_at": job.get("completed_at"),
        }
        for channel in channels:
            try:
                signal_bus.publish(channel, dict(payload))
            except Exception:  # pragma: no cover - defensive
                logger.debug("signal_bus publish failed for %s", channel)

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
