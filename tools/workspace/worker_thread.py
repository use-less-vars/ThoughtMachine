# tools/workspace/worker_thread.py
"""Worker thread runtime extracted from tools.workspace.worker (W3a split).

Holds WorkerThread and the worker-side lifecycle helpers (WorkerBusAdapter,
WorkerSessionLifecycle, the global event-bus publishers, the stale-observer /
job-registry accessors, permission-ceiling merging, and the module-level
worker registry aliases).  tools.workspace.worker re-exports every public
name from this module, so existing importers and tests are unaffected.
"""

from __future__ import annotations

import collections
import hashlib
import json
import logging
import os
import queue
import tempfile
import threading
import time
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, ClassVar, Dict, List, Literal, Optional, Union

from pydantic import Field, PrivateAttr, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema

from agent.control_ledger import record, root_here, scope
from tools.base import ToolBase
# Module-level and cycle-free: ``tools.cancellation`` imports only the stdlib
# (``threading`` + ``typing``), so it cannot re-open a cycle the way the
# security gate's LAZY import avoids one (``tools`` reaches the gate through
# ``tools.git_info_tool``).  Verified by importing this module alone and with
# ``tools`` fully loaded, plus the worker suites.
from tools.cancellation import active_stop_event
from tools.workspace.command_channel import (
    CommandFence,
    claim_command,
    discard,
    fence_rejection_reason,
    quarantine,
    write_command,
)
from tools.workspace.inflight_journal import (
    INFLIGHT_FILENAME,
    MAX_ATTEMPTS,
    REFUSAL_OTHER_INCARNATION_MARKER,
    STATUS_CANCELLED,
    STATUS_INFLIGHT,
    STATUS_RECOVERABLE,
    InflightRecord,
    adopt_inflight,
    clear_inflight,
    read_inflight,
    read_inflight_unfenced,
    reclaim_inflight,
    record_incarnation,
    utcnow_iso,
    write_inflight,
)
from tools.workspace.worker_runtime_protocol import Heartbeat, WorkerState

try:
    from agent.logging import log
except ImportError:
    import logging
    log = logging.getLogger(__name__)

# File lock for atomic writes (same pattern as FileSystemSessionStore)
try:
    from session.lock import FileLock
except ImportError:
    FileLock = None  # type: ignore

# Centralized literal defaults (Phase A consolidation) — the subset used by the
# moved worker-thread code. Re-exported from tools.workspace.worker for
# backward compatibility.
from agent.config.defaults import (
    SPAWN_QUEUE_TIMEOUT,
    QUERY_WAIT_GRACE_SECONDS,
    MAX_WORKERS_PER_SESSION,
    HEARTBEAT_INTERVAL_S,
    HEARTBEAT_STALE_AFTER_S,
    WORKER_DEFAULT_MAX_CONTAINERS,
    DEFAULT_WORKER_SYSTEM_PROMPT,
    WORKER_DEFAULT_TEMPERATURE,
    WORKER_TIMEOUT_SECONDS,
    WORKER_MAX_RETRIES,
    TERMINAL_STATUSES,
)

# Control-plane ledger: imported eagerly, at module import time.  It cannot
# close an import cycle with this module -- ``agent/control_ledger.py`` imports
# only the stdlib and resolves its vault root inside its own functions -- which
# was verified by importing the two modules in both orders.
from agent import control_ledger

# Module constants that live in worker.py's import section; duplicated here so
# the moved code binds its own module globals (values identical).
WORKER_DEFAULT_MAX_RUNTIME_S: Optional[float] = None
_NO_SESSION_KEY = "<no-session>"

# Input-queue marker meaning ONLY "wake up and re-read the park flags".
# A bare ``None`` in ``_input_queue`` keeps its unambiguous meaning: STOP.
# The two were historically the same value, which made a leftover sentinel
# consumed after ``resume()`` (which clears the park and pause levels) read as
# STOP and silently drop every query queued behind it.
_PARK_SENTINEL: Any = object()

# Command-channel action name for the COOPERATIVE wind-down of a worker
# (session STOP).  It is deliberately NOT "stop"/"kill": those are the
# abrupt supervisor-only paths.  This one asks the worker's own loop to
# finish the event it is on, abandon the rest of the turn and exit cleanly, so
# the worker can tear down what it owns (containers included) before dying.
_COOPERATIVE_STOP_ACTION = "cooperative_stop"

# Default reason carried into the worker's status and the command envelope.
_COOPERATIVE_STOP_REASON = "session_stopped"

# Irreversible END states of a worker's life.  They outrank the park LEVEL:
# ``_reassert_parked_status`` re-derives the parked status from the park LEVEL
# (pause OR park -- see ``_holding_park``) on every park-hold tick, and a helper
# that exists to restore an invariant must
# never write ``"paused"``/``"detached"`` over one of these (kill() sets
# ``_stop_event`` at :3297 and ``"killed"`` at :3298, so a parked worker that
# has been killed is ``"killed"``, forever).
_TERMINAL_WORKER_STATUSES = frozenset({"killed", "error", "completed"})

# Reply-wait granularity for ``WorkerThread.send_query``.  The wait is taken one
# slice at a time so a pause / turn-cancel raised while the CALLER is blocked in
# it lands within one slice instead of at the deadline (300 s + 60 s grace) --
# unsliced, the pause stayed invisible for minutes and the turn was finally
# reported as "timeout" (audit D16).
QUERY_WAIT_SLICE_SECONDS: float = 0.5

#: Reason stamped on a turn the DETACH park ABANDONED. It rides on the journal
#: record the park flips to ``recoverable`` and on the envelope of the job the
#: same park terminalizes as ``interrupted``, so one grep finds both halves.
_JOURNAL_DETACH_REASON = "detached-midturn-park"

#: Reason stamped on the journal record a RESET kills and then drops. The
#: cancelled record is unlinked a moment later (``_drop_persisted_files``),
#: so no successor ever sees this string on disk -- it exists so the kill that
#: a reset performs is still a DELIBERATE one (the same bookkeeping seam every
#: other kill uses) rather than a silent ``kill()`` that journals nothing.
_JOURNAL_RESET_REASON = "reset-drop"

# Bounded retry for the ``status.json`` publish (C112).  Three attempts of 0.5s
# each, 0.05s apart: worst case ~1.6s, i.e. bounded near the 1.0s budget this
# replaced.  ``status.json`` is a MIRROR -- the only thing the lock buys is that
# an older payload cannot be installed over a newer one -- so a transient holder
# must DELAY the publish by a little, never drop it, and never cost the caller
# the default 10s.
_STATUS_PUBLISH_ATTEMPTS = 3
_STATUS_PUBLISH_TIMEOUT = 0.5
_STATUS_PUBLISH_BACKOFF = 0.05

# Bounded attempts for ``WorkerThread._allocate_generation``. A retry is only
# taken when a concurrent allocator overwrote the sidecar after our rename
# (see the post-rename verification there).
_GENERATION_ALLOCATE_ATTEMPTS = 5
# One-shot latch for the degraded (no ``session.lock``) generation warning.
_UNLOCKED_GENERATION_WARNED = False
# Per-worker-dir in-process locks serialising generation allocation.  See
# ``_generation_thread_lock`` for why ``FileLock`` alone is not enough.
_generation_thread_locks: Dict[str, "threading.Lock"] = {}
_generation_thread_locks_guard = threading.Lock()


def _generation_thread_lock(key: str) -> "threading.Lock":
    """Return the process-wide lock serialising allocations for ``key``.

    ``session.lock.FileLock`` USED to unlink its lock file on release, which let
    a waiter that had opened the *old* inode lock an orphaned inode while a
    third caller locked a freshly created one: two critical sections then ran
    concurrently (measured on this repo: overlapping windows in 14 of 40
    acquisitions under 8-thread contention; 0 once the lock file was never
    unlinked).  That defect is FIXED -- ``session/lock.py`` ``release()``
    leaves the lock file in place, so the lock is inode-stable again and every
    acquirer meets the same rendezvous point.  This in-process lock is kept
    anyway: spawns are threads of one backend process, so serialising them here
    costs one uncontended ``threading.Lock`` instead of a ``flock`` poll loop,
    and the allocation stays correct even if path-level churn ever returns.
    ``FileLock`` is still taken for the cross-process case, and the
    post-rename verification below still covers its leftover exposure.
    """
    with _generation_thread_locks_guard:
        lock = _generation_thread_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _generation_thread_locks[key] = lock
        return lock


def _sha256_args(args: Any) -> str:
    """Stable hex digest of a tool call's arguments (the journal's ``args_hash``).

    ``sort_keys`` so two dicts that differ only in insertion order hash the
    same, ``default=str`` so a non-JSON-serialisable argument degrades to its
    repr instead of raising -- the journal is bookkeeping, never a gate.
    """
    try:
        payload = json.dumps(args, sort_keys=True, default=str)
    except (TypeError, ValueError):
        payload = repr(args)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _stop_already_pending(thread: Any) -> bool:
    """True when *thread* has a stop request in flight.

    Defensive: only a real ``Event.is_set()`` returning ``True`` counts, so
    test doubles with attribute mocks are not mistaken for stopped workers.
    """
    event = getattr(thread, "_stop_event", None)
    try:
        return event is not None and event.is_set() is True
    except Exception:
        return False

# Optional: WorkerContext (imported eagerly — no circular dep)
try:
    from agent.core.worker_context import (
        WorkerContext,
        WORKER_NAME_CONTEXTVAR,
    )
except ImportError:
    WorkerContext = None  # type: ignore
    WORKER_NAME_CONTEXTVAR = None  # type: ignore

# Optional: ContainerManager — used at spawn time to build a per-worker
# manager for worker-scoped container teardown. Imported lazily so this module
# stays importable when the docker stack is unavailable (cleanup then no-ops).
try:
    from infra.container_manager import ContainerManager as _CM
except Exception:
    _CM = None  # type: ignore

# Diagnostic only: recorded when the ExecutionState import fails and surfaced in
# the per-worker presenter lazy-init warning (_run_tool_loop) instead of being
# logged here.  At import time ``log`` is bound either to agent.logging.log (line
# above) or -- when that import failed -- to a bare ``logging.getLogger``, whose
# signature is not ``log(level, tag, message)``; an import-time call would then
# raise and take the whole module down.
_EXECUTION_STATE_IMPORT_ERROR: Optional[str] = None
try:
    from agent.core.state import ExecutionState, TokenState, TurnState, TimeState
except ImportError as _exec_state_exc:
    ExecutionState = None
    TokenState = None
    TurnState = None
    TimeState = None
    _EXECUTION_STATE_IMPORT_ERROR = f"{type(_exec_state_exc).__name__}: {_exec_state_exc}"

# The pause notice body has ONE source (agent/core/message.py) so the notice the
# worker's agent received and the notice the worker panel renders cannot
# diverge.  message.py has no imports beyond logging/uuid, so this is safe to
# import eagerly.
from agent.core.message import PAUSE_NOTICE_TEXT

from tools.workspace.worker_container import (
    _WORKER_CONTAINER_LABEL,
    _RESOURCE_CONTAINER_LABEL,
    cleanup_worker_containers,
    is_resource_container,
    is_worker_owned_container,
    is_worker_teardown_excluded_container,
    worker_owner_label,
)
from tools.workspace.worker_timeout import (
    JOIN_DEFAULT_WAIT_SECONDS,
    JOIN_POLL_SLICE_SECONDS,
    _worker_timeout_detected,
    _worker_query_wait_timeout,
    budget_for_thread,
    clamped_wait_for_job_timeout,
    store_budget_on_thread,
    wait_for_worker_exit,
)
from thoughtmachine.timebudget import (
    CEILING_OWNER,
    DECLARED_CEILING,
    DEFAULT_REQUEST_SECONDS,
    TimeBudget,
    TimeBudgetExceeded,
)
from tools.workspace.worker_execution import (
    ExecutionTracker,
    WorkerHandleError,
    WorkerHandleRegistrationError,
)


try:
    from agent.events import EventBus, create_event, EventType, global_event_bus
except ImportError:
    EventBus = None
    create_event = None
    EventType = None
    global_event_bus = None

# Optional: WorkerLifecycleObserver (Phase 2A) — imported lazily so worker.py
# stays importable without tools.workspace.worker_lifecycle (which only
# depends on agent.events, so there is no import cycle at runtime).
try:
    from tools.workspace.worker_lifecycle import WorkerLifecycleObserver
except ImportError:
    WorkerLifecycleObserver = None  # type: ignore


def _on_worker_stale(worker_name: str, info: dict) -> None:
    """Best-effort callback invoked when the observer flags a hung worker.

    Looks up the worker thread in the module-level registry and terminates its
    in-flight executions so the supervisor can reclaim the worker. Deliberately
    never raises: this is invoked from the lifecycle observer's event path and
    must not break it. Registry globals (``_registry_lock`` / ``_worker_registry``)
    are assigned later in this module, so they are resolved at call time.
    """
    try:
        session_id = info.get("session_id") or ""
        instance_id = info.get("instance_id")
        thread = None
        try:
            thread, _sid, _iid = _resolve_worker_thread(
                worker_name,
                instance_id=instance_id,
                session_id=session_id or None,
            )
        except _WorkerAmbiguityError:
            thread = None
        if thread is None:
            with _registry_lock:
                # One SCAN, not a literal lookup.  A registry key needs a
                # workspace because the key IS the address -- but a scan
                # narrowed by ``session_id`` cannot cross workspaces, because a
                # session id is globally unique (SessionRegistry maps a session
                # to exactly one workspace; ``workspace_routes`` filters by
                # ``workspace_id`` precisely because that mapping is
                # functional).  So where the only scope available is a session
                # id, narrowing the scan by it is sound; inventing a
                # ``workspace_id`` here would be naming an entry we were never
                # given.  Original intent preserved exactly: an instance-scoped
                # match when an instance was supplied, otherwise the first name
                # match is accepted.
                for key, cand in list(_worker_registry.items()):
                    if not key_matches(
                        key, session_id=session_id, worker_name=worker_name
                    ):
                        continue
                    if instance_id is not None and key_parts(key)[2] != instance_id:
                        continue
                    thread = cand
                    break
        if thread is None:
            # Name-only fallback: first matching entry across sessions.
            with _registry_lock:
                for key, cand in _worker_registry.items():
                    if key_matches(key, worker_name=worker_name):
                        thread = cand
                        break
        if thread is None:
            return
        wlm = getattr(thread, "_wlm", None)
        if wlm is not None:
            wlm.terminate_executions()
            return
        # Flag-off path: terminate through the worker's default-on tracker so
        # a blocking tool call on a hung worker can unblock (the same
        # executions the WLM path would have killed).
        tracker = getattr(thread, "_execution_tracker", None)
        if tracker is not None:
            try:
                tracker.terminate_all(
                    thread.worker_name,
                    getattr(thread, "_container_manager", None),
                    None,
                    session_id=thread.session_id,
                )
            except Exception:
                pass
    except Exception:
        pass


_WORKER_LIFECYCLE_OBSERVER = None

# Process-wide ledger of tracked children a worker could NOT release.  A
# worker's _terminate_tracked_executions is best-effort BY DESIGN (it sits on
# kill/stop paths that must never be gated by a tool call), but best-effort
# must not mean silently forgotten: a child nobody reaped outlives its worker
# with no owner left to name it.  Every unreapable child is recorded BOTH on
# the thread (thread.unreaped_children) and here, so the last layer with a
# shutdown hook -- WorkspaceLifecycleManager._terminate_all -- fails the
# shutdown loudly instead of reporting a clean stop over a leaked process.
_UNREAPED_CHILDREN: list = []


def pop_unreaped_children() -> list:
    """Return AND CLEAR the unreaped-child ledger.

    This is the shutdown sweep's view: the ledger feeds exactly ONE loud
    refusal, at the boundary that can still report an orphan. Draining on read
    is deliberate -- a stale entry left behind would fail the NEXT sweep of an
    otherwise healthy worker over a leak that was already reported.
    """
    children = list(_UNREAPED_CHILDREN)
    _UNREAPED_CHILDREN.clear()
    return children


def _get_worker_lifecycle_observer():
    """Return the module-level WorkerLifecycleObserver singleton (best-effort).

    Creates and subscribes it on first use. Returns None when the observer
    module or the event bus is unavailable, so callers can safely ignore the
    result.
    """
    global _WORKER_LIFECYCLE_OBSERVER
    if WorkerLifecycleObserver is None:
        return None
    if _WORKER_LIFECYCLE_OBSERVER is None:
        _WORKER_LIFECYCLE_OBSERVER = WorkerLifecycleObserver(
            stale_callback=_on_worker_stale
        )
        try:
            _WORKER_LIFECYCLE_OBSERVER.ensure_subscribed()
        except Exception:
            pass
    return _WORKER_LIFECYCLE_OBSERVER


# Optional: WorkerJobRegistry (Phase 2B) — imported lazily so worker.py stays
# importable without tools.workspace.job_registry (stdlib + agent.events only).
try:
    from tools.workspace.job_registry import WorkerJobRegistry
except ImportError:
    WorkerJobRegistry = None  # type: ignore

_WORKER_JOB_REGISTRY = None


def _get_worker_job_registry():
    """Return the module-level WorkerJobRegistry singleton (best-effort).

    Creates and subscribes it on first use. Returns None when the registry
    module or the event bus is unavailable, so callers can safely ignore the
    result.

    The singleton is resolved through the tools.workspace.worker facade when
    it is loaded, so ``mock.patch("tools.workspace.worker._WORKER_JOB_REGISTRY",
    new=...)`` (used by tests) is observed by this module's callers too: the
    facade re-export binding is the one tests replace, and it stays in sync
    with this module's global either way. A replaced facade FUNCTION binding
    (``mock.patch("tools.workspace.worker._get_worker_job_registry", ...)``)
    is honored the same way: when the facade's binding is no longer this
    function, the call is delegated to it.
    """
    global _WORKER_JOB_REGISTRY
    if WorkerJobRegistry is None:
        return None
    try:
        import tools.workspace.worker as _worker_facade  # noqa: F401
    except Exception:
        _worker_facade = None
    if _worker_facade is not None:
        _facade_fn = getattr(_worker_facade, "_get_worker_job_registry", None)
        if _facade_fn is not None and _facade_fn is not _get_worker_job_registry:
            # Facade binding was replaced (test patch): delegate so the
            # injected registry is the one callers observe.
            return _facade_fn()
    if (_worker_facade is not None
            and getattr(_worker_facade, "_WORKER_JOB_REGISTRY", None) is not None):
        _WORKER_JOB_REGISTRY = _worker_facade._WORKER_JOB_REGISTRY
        return _WORKER_JOB_REGISTRY
    if _WORKER_JOB_REGISTRY is None:
        _WORKER_JOB_REGISTRY = WorkerJobRegistry()
        try:
            _WORKER_JOB_REGISTRY.ensure_subscribed()
        except Exception:
            pass
    if _worker_facade is not None:
        _worker_facade._WORKER_JOB_REGISTRY = _WORKER_JOB_REGISTRY
    return _WORKER_JOB_REGISTRY


def _publish_global_worker_event(event_type, data: dict) -> None:
    """Publish a worker lifecycle event to the global event bus (best-effort).

    Never raises: worker lifecycle events are observability aids, not control
    plane. ``data`` must include ``worker_name`` and may include ``session_id``.
    """
    # Resolve the bus through the tools.workspace.worker facade so that
    # mock.patch("tools.workspace.worker.global_event_bus", ...) (used by
    # tests) is observed here too; fall back to this module's own binding
    # while the facade is not fully imported yet.
    try:
        from tools.workspace.worker import global_event_bus
    except ImportError:
        pass
    if global_event_bus is None or EventType is None or create_event is None:
        return
    try:
        evt = create_event(
            event_type,
            data=data,
            source=f"worker:{data.get('worker_name', 'unknown')}",
            session_id=data.get("session_id") or "",
        )
        global_event_bus.publish(evt)
    except Exception:
        pass


def _stamp_instance_identity(data: dict, instance_id, instance_label) -> dict:
    """Return ``data`` with a worker instance's identity stamped onto it.

    ``instance_id`` / ``instance_label`` come from the producing
    ``WorkerThread`` (``self.instance_id`` / ``self.instance_label``) and are
    the SINGLE SOURCE OF TRUTH for the identity of a worker-instance event:
    every event published on a worker's own EventBus carries them.

    Consumers (``web_ui.backend.bridge``) must never re-derive the identity by
    parsing the instance label.  That parse is lossy for a worker *name* that
    itself contains ``#``: name ``foo#3`` on instance 1 has the label
    ``foo#3``, which parses back as instance 3 while the REST layer reports
    instance 1 — exactly the panel/event disagreement this stamp prevents.

    A value already present in ``data`` wins, so call sites that publish the
    identity themselves are unaffected.
    """
    missing = {}
    if data.get("instance_id") is None:
        missing["instance_id"] = instance_id
    if data.get("instance_label") is None:
        missing["instance_label"] = instance_label
    return {**data, **missing} if missing else data


class WorkerBusAdapter:
    """Drop-in replacement for GUIIntegration that publishes to per-worker EventBus.

    Provides the same interface as GUIIntegration (state property, emit_* methods)
    but publishes events to the worker's EventBus instead of emitting Qt signals.
    """

    def __init__(self, event_bus, worker_name: str, state_bridge=None,
                 session_id: str | None = None, instance_id: int = 1):
        self._event_bus = event_bus
        self.worker_name = worker_name
        self._state_bridge = state_bridge
        # Session that owns this worker.  Stamped onto published events so the
        # bridge can tell two same-named workers in different sessions apart.
        self.session_id = session_id
        # Worker instance identity — passed in from ``WorkerThread.instance_id``
        # (the owner) rather than re-derived here, and stamped onto every
        # published event (see _stamp_instance_identity).
        self.instance_id = instance_id
        self.instance_label = _WorkerRegistry.instance_label(worker_name, instance_id)
        self._state = ExecutionState.READY if ExecutionState else None

    @property
    def state(self):
        return self._state

    @state.setter
    def state(self, new_state):
        if self._state != new_state:
            old_state = self._state
            self._state = new_state
            if self._event_bus is not None and create_event is not None and EventType is not None:
                try:
                    status_data = {
                        "worker_name": self.worker_name,
                        "execution_state": new_state.value if hasattr(new_state, 'value') else str(new_state),
                        "old_execution_state": old_state.value if hasattr(old_state, 'value') else str(old_state),
                        "instance_id": self.instance_id,
                        "instance_label": self.instance_label,
                    }
                    # Session attribution must also live in the payload, not only in
                    # the metadata (see WorkerBusAdapter._publish).
                    if self.session_id:
                        status_data["session_id"] = self.session_id
                    evt = create_event(
                        EventType.WORKER_STATUS,
                        data=status_data,
                        source="worker",
                        session_id=self.session_id or "",
                    )
                    self._event_bus.publish(evt)
                except Exception:
                    pass

    def emit_tokens_updated(self, total_input: int, total_output: int) -> None:
        log('DEBUG', 'pipeline.worker_bus',
            f"[TOKEN_PIPELINE] WorkerBusAdapter.emit_tokens_updated: "
            f"worker={self.worker_name} total_input={total_input} total_output={total_output}")
        self._publish("tokens_updated", {"total_input": total_input, "total_output": total_output})

    def emit_context_updated(self, context_length: int) -> None:
        log('DEBUG', 'pipeline.worker_bus',
            f"[TOKEN_PIPELINE] WorkerBusAdapter.emit_context_updated: "
            f"worker={self.worker_name} context_length={context_length}")
        self._publish("context_updated", {"context_length": context_length})

    def emit_status_message(self, message: str) -> None:
        log('DEBUG', 'pipeline.worker_bus',
            f"[TOKEN_PIPELINE] WorkerBusAdapter.emit_status_message: "
            f"worker={self.worker_name} message={str(message)[:100]!r}")
        self._publish("status_message", {"message": str(message)[:500]})

    def emit_error_occurred(self, error: str, traceback_str: str) -> None:
        log('DEBUG', 'pipeline.worker_bus',
            f"[TOKEN_PIPELINE] WorkerBusAdapter.emit_error_occurred: "
            f"worker={self.worker_name} error={str(error)[:100]!r}")
        self._publish("error_occurred", {"error": str(error)[:500], "traceback": str(traceback_str)[:2000]})

    def emit_config_changed(self, config: dict) -> None:
        log('DEBUG', 'pipeline.worker_bus',
            f"[TOKEN_PIPELINE] WorkerBusAdapter.emit_config_changed: "
            f"worker={self.worker_name} config_keys={list(config.keys())}")
        # Redact sensitive fields (api keys, tokens, secrets) before the config
        # is broadcast to the event bus / any consumer.
        try:
            from agent.config.audit import redact_config
            if isinstance(config, dict):
                config = redact_config(config)
        except Exception:
            pass
        self._publish("config_changed", {"config": config})

    def emit_conversation_changed(self) -> None:
        log('DEBUG', 'pipeline.worker_bus',
            f"[TOKEN_PIPELINE] WorkerBusAdapter.emit_conversation_changed: "
            f"worker={self.worker_name}")
        self._publish("conversation_changed", {})

    def forward_agent_event(self, event: dict) -> None:
        """Publish an agent event to the per-worker EventBus for frontend consumption."""
        event_type = event.get("type", "")
        log('DEBUG', 'pipeline.worker_bus',
            f"[TOKEN_PIPELINE] WorkerBusAdapter.forward_agent_event: "
            f"worker={self.worker_name} event_type={event_type!r} "
            f"session_id={event.get('session_id', 'N/A')}")

        if event_type == "agent_responded":
            content = event.get("content", "") or event.get("data", {}).get("content", "")
            reasoning = event.get("reasoning_content", "") or event.get("data", {}).get("reasoning_content", "")
            response_type = event.get("response_type", event.get("data", {}).get("response_type", "answer"))
            # FIX C: skip publishing empty placeholder messages. They produce invisible
            # bubbles in the worker panel AND consume the frontend dedup key (canonical
            # type|timestamp), causing the real full-content message (same logical event,
            # same timestamp) to be deduplicated away. Verified: no streaming /
            # update-in-place flow depends on empty-content worker_message publishes.
            if not content and not reasoning:
                log('DEBUG', 'pipeline.worker_bus',
                    f"forward_agent_event: SKIPPED agent_responded (empty content/reasoning) "
                    f"[worker={self.worker_name}]")
                return
            self._publish("worker_message", {
                "content": str(content)[:1000],
                "reasoning_content": str(reasoning)[:2000] if reasoning else None,
                "response_type": response_type,
            })

        elif event_type == "tool_call_start":
            # Pending tool-call notification: emitted by the agent BEFORE the tool
            # executes so the worker panel can render an *in-progress* row. The
            # later "tool_call"/"tool_result" events provide the outcome.
            log('DEBUG', 'pipeline.worker_bus',
                f"[TOKEN_PIPELINE] WorkerBusAdapter.forward_agent_event: tool_call_start "
                f"[worker={self.worker_name}] tool={event.get('tool_name', '?')}")
            self._publish("tool_call_start", {
                "tool_name": event.get("tool_name", ""),
                "arguments": event.get("arguments", ""),
                "tool_call_id": event.get("tool_call_id", ""),
            })

        elif event_type == "tool_call":
            log('DEBUG', 'pipeline.worker_bus',
                f"[TOKEN_PIPELINE] WorkerBusAdapter.forward_agent_event: tool_call "
                f"[worker={self.worker_name}] tool={event.get('tool_name', '?')}")
            self._publish("tool_call", {
                "tool_name": event.get("tool_name", ""),
                "arguments": event.get("arguments", {}),
                "tool_call_id": event.get("tool_call_id", ""),
            })

        elif event_type == "tool_result":
            result = event.get("result", "") or event.get("data", {}).get("result", "")
            log('DEBUG', 'pipeline.worker_bus',
                f"[TOKEN_PIPELINE] WorkerBusAdapter.forward_agent_event: tool_result "
                f"[worker={self.worker_name}] tool={event.get('tool_name', '?')} "
                f"success={event.get('success', True)}")
            result_payload = {
                "tool_name": event.get("tool_name", ""),
                "success": event.get("success", True),
                "error": event.get("error", "") or "",
                "result": str(result)[:1000] if result else "",
                "tool_call_id": event.get("tool_call_id", ""),
            }
            # Image attachment ids (ViewImageTool) ride the SAME ``images`` key
            # the main-turn transcript tool message carries, so the worker
            # panel keeps them.  Never invented: absent unless there are ids.
            _images = event.get("images")
            if _images:
                result_payload["images"] = list(_images)
            self._publish("tool_result", result_payload)

        elif event_type == "token_warning":
            log('DEBUG', 'pipeline.worker_bus',
                f"[TOKEN_PIPELINE] WorkerBusAdapter.forward_agent_event: token_warning "
                f"[worker={self.worker_name}] token_count={event.get('token_count', 0)}")
            self._publish("token_warning", {
                "message": (event.get("message", "") or event.get("data", {}).get("message", ""))[:500],
                "warning_message": (event.get("warning_message", "") or event.get("data", {}).get("warning_message", ""))[:500],
                "token_count": event.get("token_count", 0),
                "old_state": str(event.get("old_state", "")),
                "new_state": str(event.get("new_state", "")),
            })

        elif event_type == "turn_warning":
            message = event.get("message", "") or event.get("data", {}).get("message", "")
            log('DEBUG', 'pipeline.worker_bus',
                f"[TOKEN_PIPELINE] WorkerBusAdapter.forward_agent_event: turn_warning "
                f"[worker={self.worker_name}] turn_count={event.get('turn_count', 0)}")
            self._publish("turn_warning", {
                "old_state": str(event.get("old_state", "")),
                "new_state": str(event.get("new_state", "")),
                "turn_count": event.get("turn_count", 0),
                "warning_message": str(message)[:500],
            })

        elif event_type == "time_warning":
            log('DEBUG', 'pipeline.worker_bus',
                f"[TOKEN_PIPELINE] WorkerBusAdapter.forward_agent_event: time_warning "
                f"[worker={self.worker_name}] elapsed_seconds={event.get('elapsed_seconds', 0)}")
            self._publish("time_warning", {
                "message": (event.get("message", "") or event.get("data", {}).get("message", ""))[:500],
                "elapsed_seconds": event.get("elapsed_seconds", 0),
            })

        elif event_type == "turn":
            content = event.get("content", "") or event.get("data", {}).get("content", "")
            reasoning = event.get("reasoning_content", "") or event.get("data", {}).get("reasoning_content", "")
            log('DEBUG', 'pipeline.worker_bus',
                f"[TOKEN_PIPELINE] WorkerBusAdapter.forward_agent_event: assistant_message "
                f"[worker={self.worker_name}] content_len={len(str(content))} "
                f"reasoning={bool(reasoning)}")
            # FIX C: skip empty placeholder messages (see agent_responded guard above).
            if not content and not reasoning:
                log('DEBUG', 'pipeline.worker_bus',
                    f"forward_agent_event: SKIPPED turn (empty content/reasoning) "
                    f"[worker={self.worker_name}]")
                return
            self._publish("assistant_message", {
                "content": str(content)[:1000],
                "reasoning_content": str(reasoning)[:2000] if reasoning else None,
            })

        elif event_type == "system_notification":
            log('DEBUG', 'pipeline.worker_bus',
                f"[TOKEN_PIPELINE] WorkerBusAdapter.forward_agent_event: system_notification "
                f"[worker={self.worker_name}] "
                f"type_detail={event.get('type_detail', event.get('notification_type', 'N/A'))}")
            self._publish("system_notification", {
                "type": event.get("type_detail", event.get("notification_type", "general")),
                "message": (event.get("message", "") or event.get("data", {}).get("message", ""))[:500],
                "context_length": event.get("context_length", 0),
            })

        elif event_type == "context_summarized":
            log('DEBUG', 'pipeline.worker_bus',
                f"forward_agent_event: context_summarized [worker={self.worker_name}] "
                f"message={event.get('message', '')[:100]}")
            self._publish("context_summarized", {
                "token_count": event.get("token_count", 0),
                "message": str(event.get("message", "") or "")[:500],
                "old_state": str(event.get("old_state", "")),
                "new_state": str(event.get("new_state", "")),
            })

        elif event_type == "token_recovery":
            log('DEBUG', 'pipeline.worker_bus',
                f"forward_agent_event: token_recovery [worker={self.worker_name}] "
                f"token_count={event.get('token_count', 0)}")
            self._publish("token_recovery", {
                "token_count": event.get("token_count", 0),
                "old_state": str(event.get("old_state", "")),
                "new_state": str(event.get("new_state", "")),
                "recovery_message": str(event.get("recovery_message", "") or "")[:500],
            })

        elif event_type == "user_message" or event_type == "user_interaction_requested":
            # DIAG: user_message/user_interaction_requested deliberately NOT forwarded
            # (these come from the old _publish_event path instead)
            log('DEBUG', 'pipeline.worker_bus',
                f"forward_agent_event -> SKIPPED {event_type} [worker={self.worker_name}]")
            pass

    def _publish(self, event_type: str, data: dict) -> None:
        log('DEBUG', 'pipeline.worker_bus',
            f"_publish [worker={self.worker_name}]: event_type={event_type!r}, "
            f"data_keys={list(data.keys())}, event_bus={'SET' if self._event_bus else 'NONE'}, "
            f"EventType={'AVAILABLE' if EventType else 'UNAVAILABLE'}")
        if self._event_bus is None or EventType is None:
            log('DEBUG', 'pipeline.worker_bus',
                f"_publish SKIPPED [worker={self.worker_name}]: "
                f"event_bus={'None' if self._event_bus is None else 'set'}, "
                f"EventType={'None' if EventType is None else 'set'}")
            return
        try:
            from agent.events import BaseEvent, EventMetadata
            evt = EventType(event_type) if isinstance(event_type, str) else event_type
            # Session attribution is stamped on BOTH the envelope data and the
            # metadata.  Metadata alone is not enough: legacy-dict converters
            # (BaseEvent.from_dict) move data["session_id"] into metadata, so a
            # consumer that only inspects data cannot see it; and the web_ui
            # bridge denies by default on data["session_id"].  An explicit
            # session_id already present in the payload wins.
            session_id = data.get("session_id") or self.session_id or ""
            payload = {**data, "worker_name": self.worker_name}
            if session_id:
                payload["session_id"] = session_id
            # Instance identity travels with every event on the per-worker bus,
            # stamped from the owner's instance_id (single source of truth), so
            # the bridge never has to parse it back out of the label.
            payload = _stamp_instance_identity(
                payload, self.instance_id, self.instance_label)
            event = BaseEvent(
                type=evt,
                metadata=EventMetadata(source="worker", session_id=session_id),
                data=payload,
            )
            self._event_bus.publish(event)
            log('DEBUG', 'pipeline.worker_bus',
                f"_publish SUCCESS [worker={self.worker_name}]: event_type={event_type!r}, "
                f"subscribers_count={len(self._event_bus._subscribers.get(evt, [])) if hasattr(self._event_bus, '_subscribers') else 'N/A'}")
        except Exception as exc:
            log('WARNING', 'tools.worker', f"WorkerBusAdapter._publish failed for {event_type}: {exc}")


class WorkerSessionLifecycle:
    """Minimal SessionLifecycle stub for worker event processing.

    Provides the state property and setter that EventProcessor expects,
    without session persistence or GUI callback registration.

    Contract note: ``EventProcessor`` calls ``auto_save_current_session()``
    (unconditionally from ``_process_error_event`` / ``_process_session_stop_event``
    / ``_process_user_interaction_event``, and as a ``finally`` invariant for
    terminal events) and reads ``_restarting`` from the stopped/
    thread_finished branch, so both must exist here even though a worker has
    nothing to persist to a session store.
    """

    def __init__(self):
        self._state = ExecutionState.READY if ExecutionState else None
        # Read by EventProcessor._process_terminal_event for 'stopped' /
        # 'thread_finished'.  A worker never runs the session-restart dance,
        # so this mirrors SessionLifecycle.__init__'s default and stays False.
        self._restarting = False

    @property
    def state(self):
        return self._state

    @state.setter
    def state(self, new_state):
        if self._state != new_state:
            self._state = new_state

    def mark_clean(self) -> None:
        pass

    def has_unsaved_changes(self) -> bool:
        return False

    def auto_save_current_session(self) -> bool:
        """No-op: a worker owns no session store, so there is nothing to save.

        ``EventProcessor`` treats this as a persistence invariant for terminal
        events, but the worker's persistence lives elsewhere and must stay
        there:

        * Worker turn data is persisted by ``WorkerThread._save_context()``
          (``context.json``), which ``_run_tool_loop`` calls *after* it sets
          ``_last_completed_query`` -- deliberately not from here.  A save
          taken mid-turn would store ``last_query != last_completed_query``
          for a query that did complete and make a force-respawn prune the
          finished attempt (see the F1 marker comments in this module).
        * The parent session is saved by the backend's own
          ``SessionLifecycle.auto_save_current_session()``, not by the worker.

        The method exists so the lifecycle handed to ``EventProcessor`` meets
        the processor's contract; returning ``False`` reports honestly that no
        save happened.
        """
        return False


logger = logging.getLogger("tools.workspace.worker")


def _join_would_raise(thread: Any, *, worker_label: Any, context: str) -> bool:
    """Whether ``thread.join()`` would raise ``RuntimeError`` on *thread*.

    In the default ``process`` runtime mode the worker body lives in a child
    process and ``start()`` deliberately returns early, so the supervisor
    ``Thread`` is never started and carries ``ident is None``.  CPython then
    raises ``RuntimeError("cannot join thread before it is started")`` -- which
    must never escape a teardown or timeout path: there the caller owes the
    agent a degraded envelope, not a traceback.

    A skip proves NOTHING about liveness -- it only avoids the raise -- so the
    caller must still decide liveness with ``is_alive()`` (or, for a
    process-mode worker, the runtime probe).  The skip is always logged (DEBUG,
    naming the worker and *context*) so a skipped wait can never be mistaken
    for a completed one.
    """
    if getattr(thread, "ident", None) is not None:
        return False
    logger.debug(
        "%s: worker '%s' was never started in this process (no thread ident); "
        "skipping join -- a skip proves nothing about liveness, is_alive() decides",
        context,
        worker_label,
    )
    return True


def _traceback_tail(limit: int = 5) -> List[str]:
    """The last *limit* traceback lines -- called from inside the handler.

    The TAIL (innermost frames) is what makes a failed dispatch self-describing
    without shipping a whole traceback through a tool envelope.
    """
    try:
        lines = traceback.format_exc().strip().splitlines()
    except Exception:  # noqa: BLE001 - a diagnostic may never raise
        return []
    return lines[-limit:] if lines else []


def build_dispatch_error_envelope(
    exc: BaseException,
    *,
    action: Any,
    runtime_mode: Any = None,
    handle: Any = None,
    stage: Optional[str] = None,
) -> dict:
    """Build the envelope for a FAILED dispatch so the failure names itself.

    ``{'error': ..., 'action': ...}`` alone forced the caller to re-diagnose the
    failure from a message.  ``error_stage`` is DERIVED, never guessed: an
    ``ipc_channel`` / ``start_method`` refusal never reached the handler, a
    ``runtime_start`` one died launching the child, and ``handler`` is the
    honest residue for everything else.  ``refusal`` is OMITTED -- never
    ``False`` -- when the refusal types cannot be imported, because an
    unconfirmed "not a refusal" is worse than no claim.  Pure, never raises.
    """
    ipc_unavailable = False
    start_method_unsupported = False
    refusal: Optional[bool] = None
    try:
        from tools.workspace.worker_runtime_process import (
            WorkerIpcUnavailableError,
            WorkerStartMethodUnsupported,
        )
    except Exception:  # noqa: BLE001 - the envelope must survive a bad import
        pass
    else:
        ipc_unavailable = isinstance(exc, WorkerIpcUnavailableError)
        start_method_unsupported = isinstance(exc, WorkerStartMethodUnsupported)
        refusal = ipc_unavailable or start_method_unsupported

    try:
        start_error = getattr(handle, "process_start_error", None)
    except Exception:  # noqa: BLE001 - a broken handle must not mask the failure
        start_error = None

    if ipc_unavailable:
        error_stage = "ipc_channel"
    elif start_method_unsupported:
        error_stage = "start_method"
    elif start_error:
        error_stage = "runtime_start"
    else:
        error_stage = stage or "handler"

    envelope: dict = {
        "error": str(exc),
        "error_type": type(exc).__name__,
        "action": action,
        "runtime_mode": runtime_mode,
        "error_stage": error_stage,
        "traceback_tail": _traceback_tail(),
    }
    if refusal is not None:
        envelope["refusal"] = refusal
    if start_error:
        envelope["process_start_error"] = str(start_error)
    if error_stage in ("ipc_channel", "start_method", "runtime_start"):
        # Only a stage that is ABOUT the substrate earns the capability report;
        # on a handler bug it would be noise.
        try:
            from tools.workspace.worker_runtime_process import ipc_capability

            envelope["ipc_capability"] = ipc_capability()
        except Exception:  # noqa: BLE001 - a diagnostic may never raise
            pass
    return envelope


def _dispatch_error_context(tool: Any) -> tuple:
    """Best-effort ``(handle, runtime_mode)`` for a dispatch that just failed.

    Never raises and never scans the registry: ONE keyed read, and only when the
    caller named an instance (handles are keyed per session/name/INSTANCE, so a
    name-only read could only miss).  A miss is reported as a miss.  Without a
    handle ``runtime_mode`` falls back to the CONFIGURED mode, so the envelope
    still names the substrate the failure happened under.
    """
    try:
        session_key = getattr(tool, "session_id", None) or _NO_SESSION_KEY
        worker_name = getattr(tool, "worker_name", None)
        instance_id = getattr(tool, "instance_id", None)
    except Exception:  # noqa: BLE001 - the error path may not raise
        return None, None

    handle = None
    if worker_name is not None and instance_id is not None:
        try:
            from tools.workspace.worker_runtime import runtime_handle_for

            handle = runtime_handle_for(session_key, worker_name, instance_id)
        except Exception:  # noqa: BLE001
            handle = None

    try:
        runtime_mode = getattr(handle, "mode", None)
    except Exception:  # noqa: BLE001
        runtime_mode = None
    if runtime_mode is None:
        try:
            from tools.workspace.worker_runtime import resolve_runtime_mode

            runtime_mode = resolve_runtime_mode()
        except Exception:  # noqa: BLE001
            runtime_mode = None
    return handle, runtime_mode


def _record_dispatch_expiry(
    thread: Any,
    *,
    query_id: Any = None,
    action: Any = None,
    stage: Any = None,
    when: Any = None,
) -> dict:
    """Mark *thread* as having had a dispatch EXPIRE, and return what was kept.

    Diagnostic only: the timeout paths keep their hands on teardown (the kill
    still happens); this just records the fact so ``action='list'`` and
    ``action='inspect'`` can report ``runtime_status='orphaned'`` instead of a
    status that reads as if the dispatch were still healthy.

    Never raises -- a thread object that refuses attributes must not break the
    timeout path it is being called from.
    """
    try:
        expired_at = time.time() if when is None else float(when)
        thread._dispatch_expired_at = expired_at
        thread._dispatch_expired_query_id = query_id
        thread._dispatch_expired_action = action
    except Exception:  # noqa: BLE001 - diagnostics must never raise
        return {}
    logger.debug(
        "worker dispatch expired: stage=%s action=%s query_id=%s at=%s",
        stage,
        action,
        query_id,
        expired_at,
    )
    return {
        "dispatch_expired_at": expired_at,
        "dispatch_expired_query_id": query_id,
        "dispatch_expired_action": action,
    }


def _clear_dispatch_expiry(thread: Any) -> None:
    """Forget a previously recorded dispatch expiry on *thread*.

    Called on the paths where a delivery SUCCEEDED, so the expiry marker cannot
    outlive the condition it describes.  Never raises.
    """
    try:
        thread._dispatch_expired_at = None
        thread._dispatch_expired_query_id = None
        thread._dispatch_expired_action = None
    except Exception:  # noqa: BLE001 - diagnostics must never raise
        pass


def _list_entry_for(
    base: dict, instance_id: Any, thread: Any, handle: Any = None
) -> dict:
    """One ``action='list'`` row for one live instance of one worker.

    ``runtime_status`` is ``thread.status`` -- the BODY's own report -- except
    where that report cannot be true: a process-mode instance whose child never
    started is not ``ready``, so it is reported ``failed`` with the start error.
    ``None`` liveness is NOT failure -- it means "not yet probed".  An instance
    whose last dispatch EXPIRED (``_record_dispatch_expiry``) is reported
    ``orphaned``, with when it expired and which query it was.
    """
    entry = dict(base)
    name = base.get("name", "")
    entry["instance_id"] = instance_id
    entry["instance_label"] = (
        thread.instance_label
        if hasattr(thread, "instance_label")
        else _WorkerRegistry.instance_label(name, instance_id)
    )
    entry["runtime_status"] = thread.status
    entry["current_task"] = thread.current_task
    entry["last_heartbeat"] = thread.last_heartbeat
    entry["error"] = thread.error

    start_error = None
    if handle is not None:
        try:
            start_error = getattr(handle, "process_start_error", None)
        except Exception:  # noqa: BLE001 - a broken handle is "unknown", not fatal
            start_error = None
    if start_error:
        entry["process_start_error"] = str(start_error)

    alive = None
    if handle is not None:
        try:
            alive = getattr(handle, "alive", None)
        except Exception:  # noqa: BLE001
            alive = None
    if alive is None:
        # No handle, or a handle that has not probed yet: ask the liveness
        # predicate the rest of the module already trusts.  Imported HERE rather
        # than at module scope because the child process loads this module.
        try:
            from tools.workspace.worker_runtime import worker_is_live

            alive = bool(worker_is_live(thread))
        except Exception:  # noqa: BLE001
            alive = None
    if alive is not None:
        entry["alive"] = alive

    if alive is False and start_error:
        entry["runtime_status"] = "failed"
        entry["error"] = str(start_error)
    else:
        expired_at = getattr(thread, "_dispatch_expired_at", None)
        if expired_at is not None:
            entry["runtime_status"] = "orphaned"
            entry["dispatch_expired_at"] = expired_at
            entry["dispatch_expired_query_id"] = getattr(
                thread, "_dispatch_expired_query_id", None
            )
    return entry


# Hard blocklist: tools that workers must NEVER use, regardless of permissions.
# NOTE: container tools (DockerCodeRunner, ContainerStartTool, ContainerExecTool,
# etc.) ARE allowed for workers — they are permission-gated like any other tool,
# NOT hard-blocked: DockerCodeRunner requires filesystem:write + container:true
# (docker_code_runner.py:56) and the ToolExecutor enforces those categories via
# check_required_categories, so a worker can only reach them when its effective
# session profile allows it. Only the tools below are hard-blocked
# (recursion, MCP server management, system/infrastructure discovery, persistent
# knowledge store). This is defense-in-depth: the blocklist is enforced at two
# separate points (enabled_tools filtering and tool class resolution).
_WORKER_BLOCKLIST: frozenset[str] = frozenset({
    "Worker",           # recursion: worker spawning workers
    "CheckSystem",       # system/network/worker/infrastructure discovery
    "KnowledgeBaseTool", # persistent cross-session knowledge store
})

# ── Worker tool universe (single source of truth) ─────────────────────────────
# Two universes exist in this build: ``SIMPLIFIED_TOOL_CLASSES`` (what
# ``enabled_tools`` is filtered against, agent/config/models.py:379-401) and
# ``iter_tool_classes()`` (what spawn-time class resolution used to walk).  A
# tool present in the latter but not the former resolved at spawn and was then
# silently filtered out at run time — silent narrowing, forbidden by design doc
# §4.2.  ``_worker_tool_universe()`` is therefore the ONE universe: the classes
# the runtime can actually instantiate, addressable by class name AND by the
# stable ``tool_name()`` alias (``GitReadTool`` <-> ``git_read``).


def _worker_tool_universe() -> Dict[str, type]:
    """Return the authoritative worker tool universe: name -> class.

    Keys are the class ``__name__`` (canonical) plus, for every class whose
    stable ``tool_name()`` differs, that alias.  Canonical names win: aliases
    are added with ``setdefault``, so a class can never shadow another class'
    name.  Aliases of blocklisted classes are not added at all, so the
    blocklist cannot be bypassed through a stable name.
    """
    from tools import simplified_tool_classes

    universe: Dict[str, type] = {}
    aliases: Dict[str, type] = {}
    for cls in simplified_tool_classes():
        name = getattr(cls, "__name__", "")
        if not name:
            continue
        universe[name] = cls
        if name in _WORKER_BLOCKLIST:
            continue
        try:
            alias = cls.tool_name()
        except Exception:
            # ``tool_name()`` is optional for third-party tool classes.
            continue
        if alias and alias != name:
            aliases.setdefault(alias, cls)
    for alias, cls in aliases.items():
        universe.setdefault(alias, cls)
    return universe


def _canonical_worker_tool_name(name: str) -> str:
    """Map *name* to its canonical class ``__name__`` (identity when unknown)."""
    cls = _worker_tool_universe().get(name)
    if cls is None:
        return name
    return getattr(cls, "__name__", name)


def _worker_granted_tool_names(registry: Any) -> List[str]:
    """Granted tool names for *registry*, in ``simplified_tool_classes()`` order.

    Deliberately NOT ``registry.names`` (which is sorted): the historical
    ``tools: []`` derivation order is registration order and
    tests/test_ci_read_tool.py mirrors it verbatim.  Values are de-duplicated by
    class, so a tool's alias spelling can never add a second entry.
    """
    from tools import simplified_tool_classes

    granted = set(registry.resolved.values())
    names: List[str] = []
    for cls in simplified_tool_classes():
        name = getattr(cls, "__name__", "")
        if name and name not in _WORKER_BLOCKLIST and cls in granted:
            names.append(name)
    return names


# Default system prompt for worker sub-agents.
# This is a fixed instruction rather than inheriting the main agent's prompt,
# preventing delegation loops in Engineer mode.

# Worker LLM sampling defaults (used when the worker definition does not
# specify a value).  These are worker-scoped: the main agent's sampling
# settings are never inherited.
WORKER_DEFAULT_MAX_TOKENS: Optional[int] = None
WORKER_DEFAULT_TRUNCATION: Optional[int] = None
from tools.workspace.worker_registry import (
    WorkerRegistry as _WorkerRegistry,
    key_matches,
    key_parts,
    make_key,
)

_registry_instance = _WorkerRegistry.get_instance()
_worker_registry = _registry_instance._worker_registry
_registry_lock = _registry_instance._registry_lock
_worker_event_bus_registry = _registry_instance._worker_event_bus_registry
_bus_registry_lock = _registry_instance._bus_registry_lock
def register_worker_event_bus(session_id: str, worker_name: str, event_bus: Any, instance_id: int = 1, *, epoch: int | None = None, workspace_id: str) -> Any:
    """Delegate to WorkerRegistry singleton (backward compat).

    *epoch* is the owning incarnation's ``WorkerThread._generation``, passed
    straight through so the registry can refuse a stale (older) registration.
    """
    return _WorkerRegistry.get_instance().register_event_bus(session_id, worker_name, event_bus, instance_id=instance_id, epoch=epoch, workspace_id=workspace_id)

def unregister_worker_event_bus(session_id: str, worker_name: str, instance_id: int = 1, *, epoch: int | None = None, workspace_id: str) -> Any:
    """Delegate to WorkerRegistry singleton (backward compat).

    *epoch* is the owning incarnation's ``WorkerThread._generation``, passed
    straight through so the registry can refuse a stale (older) teardown.
    """
    return _WorkerRegistry.get_instance().unregister_event_bus(session_id, worker_name, instance_id=instance_id, epoch=epoch, workspace_id=workspace_id)

def _unregister_runtime_handles(entries: Any, *, epoch: int | None = None) -> None:
    """Best-effort, epoch-fenced removal of the runtime handles for *entries*.

    *entries* is an iterable of registry keys -- ``(session_id, worker_name)``
    or ``(session_id, worker_name, instance_id)``, the two shapes
    ``_worker_registry`` itself uses -- so a caller can hand over exactly the
    entries it just removed from the registry.  S7a-3 mirrors handle removal
    onto the paths that already remove the registry entry and invents no
    lifecycle semantics of its own: a parked or cooperatively stopped worker
    keeps its registry entry, and therefore keeps its handle.

    *epoch* is the dying incarnation's ``_generation``, passed straight through
    for the reason ``WorkerRegistry`` fences its own removal: a predecessor's
    teardown must not unplug its successor's handle (the S7a-1 EventBus bug,
    moved to the store that feeds the supervisor's command path).

    Never raises, and never called with ``_registry_lock`` held: the handle
    store takes its own lock and the ordering is registry -> handle, never back.
    Both properties matter because this runs in teardown paths, where
    bookkeeping must never be the thing that breaks the exit.
    """
    try:
        from tools.workspace.worker_runtime import unregister_runtime_handle
    except Exception:
        logger.debug(
            "runtime handle store unavailable; no handle to unregister",
            exc_info=True,
        )
        return
    for entry in entries or ():
        try:
            session_id = entry[0]
            worker_name = entry[1]
            instance_id = entry[2] if len(entry) >= 3 else None
        except Exception:
            logger.debug("unusable runtime handle key %r; skipped", entry)
            continue
        try:
            unregister_runtime_handle(
                session_id, worker_name, instance_id=instance_id, epoch=epoch
            )
        except Exception:
            logger.debug(
                "could not unregister the runtime handle for worker %r "
                "(session %r, instance %r)",
                worker_name,
                session_id,
                instance_id,
                exc_info=True,
            )

class _WorkerAmbiguityError(Exception):
    """Raised when a worker name maps to multiple live instances and no
    ``instance_id`` was given to disambiguate."""


def _resolve_worker_thread(
    worker_name: str,
    instance_id: Optional[int] = None,
    session_id: Optional[str] = None,
):
    """Resolve a worker name (+ optional instance/session) to a live thread.

    Returns ``(thread, session_key, iid)``. With no explicit ``instance_id``,
    exactly one live candidate must exist; multiple live candidates raise
    ``_WorkerAmbiguityError`` (callers must pass ``instance_id``). No live
    candidate raises ``_WorkerAmbiguityError`` with a 'not running' message.

    "Live" is :func:`worker_is_live`, NOT the thread's own ``is_alive()``: a
    process-mode worker's supervisor thread is deliberately never started, so
    its ``is_alive()`` is ``False`` for a worker whose body is a healthy child.
    """
    # Function-local for the same reason every other worker_runtime import in
    # this module is: this module is also loaded inside a worker's own process,
    # and a module-level import would put a supervisor-only module in that
    # graph.
    from tools.workspace.worker_runtime import worker_is_live

    with _registry_lock:
        if instance_id is not None:
            # One SCAN, narrowed by exactly the arguments that were given -- a
            # literal key cannot be built here, because a registry key needs a
            # workspace (the key IS the address) and no workspace is in scope.
            # A scan narrowed by ``session_id`` does not need one: a session id
            # is globally unique (SessionRegistry maps a session to exactly one
            # workspace; ``workspace_routes`` filters by ``workspace_id``
            # precisely because that mapping is functional), so narrowing the
            # scan by it cannot cross workspaces, while inventing a
            # ``workspace_id`` would address an entry we cannot name.
            # ``session_id is None`` still means "any session", exactly as
            # ``key_matches``' ``None`` filter means.
            for key, thread in list(_worker_registry.items()):
                if not key_matches(
                    key,
                    session_id=session_id,
                    worker_name=worker_name,
                    instance_id=instance_id,
                ):
                    continue
                _key_session, _key_name, iid, _key_workspace = key_parts(key)
                return (thread, _key_session, iid)
            raise _WorkerAmbiguityError(
                f"Worker '{worker_name}' instance {instance_id} is not running"
            )
        candidates = []
        for key, thread in list(_worker_registry.items()):
            if not key_matches(key, session_id=session_id, worker_name=worker_name):
                continue
            _key_session, _key_name, iid, _key_workspace = key_parts(key)
            if not worker_is_live(thread):
                continue
            candidates.append((_key_session, iid, thread))
    if not candidates:
        raise _WorkerAmbiguityError(f"Worker '{worker_name}' is not running")
    if len(candidates) == 1:
        sid, iid, thread = candidates[0]
        return (thread, sid, iid)
    labels = sorted(
        _WorkerRegistry.instance_label(worker_name, iid) for _sid, iid, _t in candidates
    )
    raise _WorkerAmbiguityError(
        f"Worker '{worker_name}' is ambiguous: {len(candidates)} live "
        f"instances ({', '.join(labels)}). Specify instance_id."
    )


def _pause_join_target(thread, worker_name: str) -> bool:
    """Proxy the session main-agent pause onto the ONE worker a join waits on.

    Operator ruling (b): "If Main is paused while waiting on a worker, the
    worker must be paused."  The scope is deliberately the single worker the
    caller is ACTIVELY waiting on (the ``join`` / ``wait_for_job`` target, and
    only that thread) -- async workers the caller is not waiting on keep
    running, which is what ``want_all`` already controls and what this helper
    must never touch.

    Idempotent by construction, because ``_action_join`` re-enters this branch
    on every join call while the pause lasts:

    * ``status == 'paused'``: the worker already parked -- do nothing.
    * ``_pause_event`` already set: ``WorkerThread.pause()`` was already issued
      for this pause (the event is set synchronously by ``pause()``, the thread
      status only flips later, at the run loop's next boundary).  Bailing here
      is what stops a re-park, a fresh cross-process ``pause`` command write
      and a repeated log line per call.
    * the worker's own agent already carries a ``'pause'`` restriction:
      leave it alone (never steal or re-own an existing pause restriction).

    Never sets ``_manual_only_pause``: the proxied pause must stay
    auto-resumable by the existing paths (``_action_query``'s paused branch,
    ``_action_spawn``'s sole-paused path, the operator resume route).

    Returns True only when this call actually issued ``thread.pause()``.
    """
    if getattr(thread, "status", None) == "paused":
        return False
    # The USER PAUSE signal only: a park is not a pause (ITEM 3).
    pause_level = getattr(thread, "_pause_event", None)
    if pause_level is not None and bool(
        getattr(pause_level, "is_set", lambda: False)()
    ):
        return False
    agent = getattr(thread, "_agent", None)
    state = getattr(agent, "state", None)
    if state is not None and getattr(state, "restriction_reason", None) == "pause":
        return False
    try:
        thread.pause()
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("Main-pause proxy: pause failed for worker '%s': %s", worker_name, exc)
        return False
    logger.info(
        "Main-pause proxy: paused worker '%s' (the join target of the paused caller)",
        worker_name,
    )
    return True


def _record_proxied_join_target(
    session_id: Optional[str],
    worker_name: str,
    instance_id: int,
) -> None:
    """Remember a worker that ``_pause_join_target`` actually parked for *session_id*.

    This record is the whole safety story for the symmetric unpause (PHASE 2g):
    ``_resume_proxied_join_targets`` can only ever resume a worker this proxy
    itself paused -- never one the operator paused -- because only calls that got
    ``True`` back from :func:`_pause_join_target` are recorded here.

    Idempotent (a set of ``(worker_name, instance_id)`` triples) and defensive:
    bookkeeping must never break the join that triggered it, so failures are
    logged and swallowed.
    """
    if not session_id:
        return
    try:
        with _PROXIED_JOIN_TARGETS_LOCK:
            _PROXIED_JOIN_TARGETS.setdefault(session_id, set()).add(
                (worker_name, int(instance_id))
            )
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning(
            "Main-pause proxy: could not record paused target '%s': %s",
            worker_name,
            exc,
        )


def _resume_proxied_join_targets(session_id: Optional[str]) -> list[str]:
    """Lift the worker pauses that the session main-pause proxy applied.

    Exact symmetry for :func:`_pause_join_target`: when the session-level "main
    agent paused" marker is discarded at the start of a new operator turn
    (``Agent._discard_session_main_pause``), the join targets this process
    parked on its behalf are resumed as well.  This is strictly the RECORDED
    targets -- never a sweep of the session's workers -- so a worker the
    operator paused by hand is not touched here.

    The record is popped before any resume happens (the lock guards the dict
    mutation only and is never held across ``resume()``), so a failing or slow
    resume cannot wedge the bookkeeping and a repeat call is a no-op.

    Every target is independent and defensive: a missing/dead/ambiguous worker
    (``_WorkerAmbiguityError``) is skipped, a killed worker refuses the resume
    itself (``resume() -> False``), a detached worker is an operator stop and is
    left alone, and an already-running worker is a silent no-op.  Never raises;
    returns the worker names actually resumed.
    """
    if not session_id:
        return []
    with _PROXIED_JOIN_TARGETS_LOCK:
        targets = _PROXIED_JOIN_TARGETS.pop(session_id, set())
    resumed: list[str] = []
    for worker_name, instance_id in sorted(targets):
        try:
            thread, _sid, _iid = _resolve_worker_thread(
                worker_name,
                instance_id=instance_id,
                session_id=session_id,
            )
        except _WorkerAmbiguityError as exc:
            logger.info(
                "Main-pause proxy: leaving worker '%s' instance %s alone: %s",
                worker_name,
                instance_id,
                exc,
            )
            continue
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning(
                "Main-pause proxy: could not resolve worker '%s' to resume it: %s",
                worker_name,
                exc,
            )
            continue
        status = getattr(thread, "status", None)
        pause_level = getattr(thread, "_pause_event", None)
        pause_level_set = pause_level is not None and bool(
            getattr(pause_level, "is_set", lambda: False)()
        )
        if getattr(thread, "_detach_requested", False) or status in (
            "detached",
            "detaching",
            "killed",
            "killing",
        ):
            logger.info(
                "Main-pause proxy: not resuming worker '%s' (status=%s)",
                worker_name,
                status,
            )
            continue
        if status != "paused" and not pause_level_set:
            logger.info(
                "Main-pause proxy: worker '%s' is already running; nothing to resume",
                worker_name,
            )
            continue
        try:
            if thread.resume():
                resumed.append(worker_name)
                logger.info(
                    "Main-pause proxy: resumed worker '%s' (symmetric unpause of "
                    "the session main-pause, session '%s')",
                    worker_name,
                    session_id,
                )
            else:
                logger.info(
                    "Main-pause proxy: worker '%s' refused resume (killed); left as is",
                    worker_name,
                )
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning(
                "Main-pause proxy: resume failed for worker '%s': %s",
                worker_name,
                exc,
            )
    return resumed


def _record_manual_only_pause(
    session_id: Optional[str],
    worker_name: str,
    instance_id: int = 1,
) -> None:
    """Remember a worker an OPERATOR latched with ``manual_only`` for *session_id*.

    ``_manual_only_pause`` lives and dies with one thread object, so the latch
    alone cannot answer the question the durability fix depends on: "did the
    operator pause this session's worker?".  This record is that answer, kept
    per session and released only by :func:`_resume_manual_only_paused`.

    Idempotent (a set of ``(worker_name, instance_id)`` triples) and defensive:
    bookkeeping must never break the pause that triggered it.
    """
    if not session_id:
        return
    try:
        with _MANUAL_ONLY_PAUSED_LOCK:
            _MANUAL_ONLY_PAUSED.setdefault(session_id, set()).add(
                (worker_name, int(instance_id))
            )
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning(
            "Manual-only pause: could not record worker '%s': %s",
            worker_name,
            exc,
        )


def _resume_manual_only_paused(session_id: Optional[str]) -> list[str]:
    """Release every OPERATOR ``manual_only`` pause recorded for *session_id*.

    The counterpart of :func:`_record_manual_only_pause`, called at a real
    USER-turn boundary.  A manual pause is deliberately durable across agent
    turns -- that is what "pause until user turn" means -- but the next turn
    the OPERATOR actually types ends it, exactly as it ends the session main
    pause (``Agent._discard_session_main_pause``).  Nothing an agent does can
    reach this function: the agent has no resume action.

    The record is popped under the lock before any resume happens (the lock is
    never held across ``resume()``), so a repeat call is a no-op and a slow or
    failing resume cannot wedge the bookkeeping.

    Every target is independent and defensive: a missing/dead/ambiguous worker
    (``_WorkerAmbiguityError``) is skipped, a killed worker refuses its own
    resume, and a detached worker is an operator stop that is left alone.  A
    worker whose loop has not yet observed the park is still resumed -- the
    latch must be released even while ``status`` has not caught up.  Never
    raises; returns the worker names actually resumed.
    """
    if not session_id:
        return []
    with _MANUAL_ONLY_PAUSED_LOCK:
        targets = _MANUAL_ONLY_PAUSED.pop(session_id, set())
    resumed: list[str] = []
    for worker_name, instance_id in sorted(targets):
        try:
            thread, _sid, _iid = _resolve_worker_thread(
                worker_name,
                instance_id=instance_id,
                session_id=session_id,
            )
        except _WorkerAmbiguityError as exc:
            logger.info(
                "Manual-only pause: leaving worker '%s' instance %s alone: %s",
                worker_name,
                instance_id,
                exc,
            )
            continue
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning(
                "Manual-only pause: could not resolve worker '%s' to resume it: %s",
                worker_name,
                exc,
            )
            continue
        status = getattr(thread, "status", None)
        if getattr(thread, "_detach_requested", False) or status in (
            "detached",
            "detaching",
            "killed",
            "killing",
        ):
            logger.info(
                "Manual-only pause: not resuming worker '%s' (status=%s)",
                worker_name,
                status,
            )
            continue
        try:
            if thread.resume():
                resumed.append(worker_name)
                logger.info(
                    "Manual-only pause: resumed worker '%s' at the user-turn "
                    "boundary (session '%s')",
                    worker_name,
                    session_id,
                )
            else:
                logger.info(
                    "Manual-only pause: worker '%s' refused resume (killed); left as is",
                    worker_name,
                )
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning(
                "Manual-only pause: resume failed for worker '%s': %s",
                worker_name,
                exc,
            )
    return resumed


def _forget_manual_only_pause(
    session_id: Optional[str],
    worker_name: str,
    instance_id: int = 1,
) -> None:
    """Drop ONE worker from *session_id*'s operator-latch record.

    The worker-scoped half of :func:`_resume_manual_only_paused`, which pops the
    WHOLE session at a user-turn boundary.  A channel ``resume`` is addressed to
    one worker, so it must release exactly that worker's entry: the record and
    ``WorkerThread._manual_only_pause`` are two halves of one fact, and
    releasing one without the other is how they drifted apart.

    Idempotent and defensive: releasing a latch that was never set, or a
    bookkeeping failure, must never break the resume that triggered it -- the
    same rule :func:`_record_manual_only_pause` follows.
    """
    if not session_id:
        return
    try:
        with _MANUAL_ONLY_PAUSED_LOCK:
            recorded = _MANUAL_ONLY_PAUSED.get(session_id)
            if not recorded:
                return
            recorded.discard((worker_name, int(instance_id)))
            if not recorded:
                _MANUAL_ONLY_PAUSED.pop(session_id, None)
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning(
            "Manual-only pause: could not release worker '%s': %s",
            worker_name,
            exc,
        )


def _canonicalize_session_permissions(
    permissions: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Strip legacy permission grains at the worker AgentConfig boundary.

    The canonical session-permission schema is exactly six categories
    (``container | network | filesystem | git | mcp | host_bash``), with
    ``write_on_feature_branch`` carried on the ``git`` channel.  The legacy
    ``system``/``execution`` categories and the split ``git_read`` /
    ``git_write`` grains were removed in the permission-schema unification
    (the gate no longer mirrors ``git`` into derived grains).  Any legacy keys
    surviving in the merged dict (stale worker definitions, hand-built test
    configs) are dropped here — ``SessionPermissions`` ignores them anyway,
    but the AgentConfig-bound dict stays canonical and unambiguous.
    """
    if not isinstance(permissions, dict):
        return permissions
    result = dict(permissions)
    for legacy in ("git_read", "git_write", "system", "execution"):
        result.pop(legacy, None)
    return result



# ---------------------------------------------------------------------------
# Worker-scoped container cleanup helpers
# ---------------------------------------------------------------------------

# Worker-scoped container ownership/cleanup helpers live in
# tools.workspace.worker_container (extraction); the constants and functions
# are re-exported at the top of this module.


# ---------------------------------------------------------------------------
# S7b-4a: adoption at spawn
# ---------------------------------------------------------------------------


def _adopt_predecessor_journal(
    worker_dir: Path,
    fence: CommandFence,
    generation: int,
) -> Optional[InflightRecord]:
    """Take over the turn a DEAD predecessor left in *worker_dir*, or ``None``.

    This is the S7b-4 one-and-only adoption path: it runs ONCE per incarnation,
    at turn start, BEFORE WRITE POINT 1, because ``write_inflight`` FAILS CLOSED
    on a foreign record that is still work in progress -- so without this the
    successor's own WP1 write would be refused and its turn would run
    unjournalled (the wedge pinned by
    ``tests/test_worker_adoption_at_spawn.py``).

    MODULE-LEVEL on purpose: the call site references it by bare module global
    name, so a test can neuter adoption with a single
    ``monkeypatch.setattr(worker_thread_module, "_adopt_predecessor_journal",
    ...)`` -- exactly how ``write_inflight`` itself is faked.

    WHOSE DIRECTORY THIS IS (why spawn can adopt at all): the spawn-side
    ``_worker_registry`` iteration (``worker_thread.py:5294-5300``) filters on
    ``is_alive()``, so after a crash ``live_same == []``; with
    ``explicit_iid is None`` and an empty ``live_same`` the chain at
    ``worker_thread.py:5301-5392`` therefore falls through to ``spawn_iid = 1``,
    the instance label stays the BARE worker name
    (``worker_registry.py:129-139``) and ``self._worker_dir`` is
    ``workers/<name>`` -- the very directory the dead incarnation used.  (An
    earlier design note wrongly assumed the successor got a fresh directory and
    would need a label change; it does not, and none was made.)  So the
    predecessor's record is HERE, and it carries a LOWER incarnation number --
    ``_generation`` advances on every spawn (``_next_generation``) -- while the
    fence epoch it was written with is the ONE the whole conversation shares.

    The LOOK is ``read_inflight_unfenced`` because this incarnation's fence can
    never match a predecessor's epoch by definition; the TAKE is
    ``adopt_inflight``, the one deliberate displacing writer. Neither is
    reimplemented here, and neither refusal list is changed.

    Adopts exactly ONE status: ``inflight`` -- the state a HARD-KILLED / crashed
    incarnation leaves behind (it never reached the park flip). The others are
    deliberately NOT this path's:

    * ``recoverable`` -- the DETACH park's record; replaying it is the RESUME
      path's business, not spawn's.
    * ``cancelled`` -- terminal: a killed job is never resurrected (R3/R6).
      ``adopt_inflight`` refuses these too; the check here means we never even
      ask.
    * ``adopted`` -- somebody else already took it; do not double-adopt.

    ...and only when the record's INCARNATION is STRICTLY LOWER than
    *generation* (``record_incarnation``: its own ``generation``, or its
    ``epoch`` axis for a pre-split record). NOT the epoch: the fence epoch is
    the CONVERSATION's identity, identical on our own record and on the
    predecessor's, so ``epoch >= generation`` compared two unrelated numbers and
    let this path adopt its OWN record -- a successor then refused the
    predecessor's turn as "already mine" and the dead turn was lost. The
    generation check is also what makes adoption ONCE: the adoption write
    restamps the record with THIS generation, so every later turn's look sees
    its own number and declines.

    ATTEMPTS: the caller owns R3, and ``adopt_inflight`` only VERIFIES that the
    handed-in count follows on, so the bumped record is built here. A record
    already at :data:`MAX_ATTEMPTS` is NOT adopted (building attempt 4 would
    raise) -- terminalizing that job ``interrupted`` is the resume path's R3
    decision, not spawn's.

    Returns the adopted record (status ``adopted``, stamped with *fence*,
    ``attempts`` bumped by one) or ``None`` for every "nothing to do" case --
    no record, an unusable/corrupt journal, a status this path does not own, an
    epoch that is not older, a refusal from ``adopt_inflight``. NOTHING is
    logged here for those: a predecessor's leftovers are normal, not an
    incident, and a journal must never be able to fail or noisy-fail a turn.
    """
    try:
        existing, axes, _read_reason = read_inflight_unfenced(worker_dir)
        if existing is None:
            # Nothing journalled, or unusable: nothing to adopt, nothing to say.
            return None
        if existing.status != STATUS_INFLIGHT:
            # ``recoverable`` belongs to the RESUME path (the detach park left
            # it for replay), ``cancelled`` is terminal, ``adopted`` is taken.
            return None
        author = record_incarnation(existing, axes)
        if type(author) is not int or author >= generation:
            # Not a DEAD predecessor's record -- either our own (already
            # adopted, or written by this turn) or a NEWER incarnation's. The
            # compared axis is the INCARNATION number, never the epoch: the
            # epoch is constant across incarnations of one conversation (see
            # ``_next_generation``) and cannot separate them.
            return None
        if existing.attempts + 1 > MAX_ATTEMPTS:
            # R3 territory: the caller must terminalize as ``interrupted``.
            return None
        bumped = InflightRecord(
            query_id=existing.query_id,
            query=existing.query,
            status=STATUS_INFLIGHT,
            attempts=existing.attempts + 1,
            requested_by=existing.requested_by,
            created_at=existing.created_at,
            updated_at=utcnow_iso(),
            last_tool=existing.last_tool,
            reason=existing.reason,
            generation=generation,
        )
        adopted, _refusal = adopt_inflight(
            worker_dir, fence, bumped, generation=generation
        )
        return adopted
    except Exception as exc:  # bookkeeping must never fail a turn
        log("WARNING", "tools.worker",
            f"[journal] adoption failed for worker '{fence.worker_name}': {exc}")
        return None


def _capped_predecessor_journal(
    worker_dir: Path,
    generation: int,
) -> Optional[InflightRecord]:
    """The predecessor's record that the ATTEMPT CAP alone kept from adoption.

    ``_adopt_predecessor_journal`` returns ``None`` for many reasons and R3
    belongs to its caller, so the caller needs to tell ONE of them apart: a
    record that was adoptable on every axis EXCEPT the cap (status
    ``inflight``, a STRICTLY older incarnation, ``attempts + 1 > MAX_ATTEMPTS``).
    Only that one names a job that will never be replayed and must therefore be
    closed as ``interrupted``.

    Everything else -- no record, an unusable journal, another status, our own
    or a newer incarnation's record, a record still under the cap -- is ``None``:
    those are normal, not dangling.  Never raises.
    """
    try:
        existing, axes, _read_reason = read_inflight_unfenced(worker_dir)
        if existing is None or existing.status != STATUS_INFLIGHT:
            return None
        author = record_incarnation(existing, axes)
        if type(author) is not int or author >= generation:
            return None
        if existing.attempts + 1 <= MAX_ATTEMPTS:
            return None
        return existing
    except Exception:  # bookkeeping must never fail a turn
        return None


# ---------------------------------------------------------------------------
# Initial-context ("briefing") delivery
# ---------------------------------------------------------------------------

#: Prefix of every initial-context payload. It is the marker the F1/WLM prune
#: boundaries look for, so it must stay stable across the role change below.
INITIAL_CONTEXT_PREFIX = "Initial context: "

#: Prefix of every FOLLOW-UP context payload (``action='query'`` /
#: ``'submit_query'``). Deliberately NOT the initial-context prefix:
#: ``is_initial_context_message()`` and the spawn-side prune/dedupe boundaries
#: key on that exact marker, so reusing it for a follow-up query would make the
#: query look like an initial-context message and corrupt that handling.
FOLLOWUP_CONTEXT_PREFIX = "Follow-up context for this query:"


def initial_context_message(initial_context: Dict[str, Any]) -> Dict[str, Any]:
    """Build the history message that carries a worker's initial context.

    The payload is exactly what workers have always been given; only the ROLE
    changed, from ``system`` to ``user``. It rides on the conversation's first
    ``role='user'`` message so it is ordinary conversational history, because
    ``LLMClient.ensure_system_prompt`` deletes every system message that is not
    a conversation summary (agent/core/llm_client.py:229-234). That is what
    used to happen to a briefing delivered as ``role='system'``: it was
    stripped before the first LLM call, once by ``Agent.__init__``
    (agent/core/agent.py:554) and again at the start of every turn
    (agent/core/agent.py:1562), so the worker never saw its brief.
    """
    return {
        "role": "user",
        "content": (
            f"{INITIAL_CONTEXT_PREFIX}"
            f"{json.dumps(initial_context, default=str, ensure_ascii=True)}"
        ),
    }


def is_initial_context_message(message: Any) -> bool:
    """True when *message* carries an initial-context payload.

    Role-agnostic on purpose: a ``context.json`` written before the delivery
    role changed holds ``role='system'``, a current one holds ``role='user'``,
    and the F1/WLM prune boundaries have to keep finding both.
    """
    if not isinstance(message, dict):
        return False
    content = message.get("content")
    return isinstance(content, str) and content.startswith(INITIAL_CONTEXT_PREFIX)


# ---------------------------------------------------------------------------
# Runtime-mode aware query delivery
# ---------------------------------------------------------------------------


class GenerationStampError(OSError):
    """F2a-b/F2a-c: a derivation that cannot PERSIST its generation refused.

    Fail-closed is half the doctrine; the other half is that the refusal names
    its layer. A raw ``OSError`` out of the temp-file plumbing tells an operator
    nothing about which control refused, so every failed persistence is wrapped
    in this type, which carries the worker, the sidecar path, the layer that
    refused and the cause, and is chained (``raise ... from exc``) so the
    traceback keeps the original.

    BASE IS ``OSError``, NOT ``RuntimeError`` (Engine ruling 69). The allocation
    path publishes ``pytest.raises(OSError)`` -- see
    ``tests/test_worker_generation_allocation.py`` -- and that contract predates
    F2a. Subclassing HONOURS it (a caller written against the old contract still
    catches the refusal) instead of buying compatibility by leaving the
    allocation path unnamed. ``FileLockTimeoutError`` is an ``Exception``, not an
    ``OSError``, so a lock timeout is unaffected by this type.

    ``layer`` says WHICH control refused: ``generation sidecar, spawn
    derivation`` for the stamp, ``generation allocation, spawn derivation`` or
    ``generation allocation, reset derivation`` for the allocator.
    """

    def __init__(self, worker_name: str, sidecar_path, cause: BaseException,
                 layer: str = "generation sidecar, spawn derivation"):
        self.worker_name = worker_name
        self.sidecar_path = Path(sidecar_path)
        self.cause = cause
        self.layer = layer
        super().__init__(
            f"[journal] cannot persist the generation for worker "
            f"'{worker_name}' at {self.sidecar_path} (layer: {layer}): "
            f"{type(cause).__name__}: {cause}"
        )


class WorkerQueryTransportMissing(RuntimeError):
    """A worker is stamped for a non-thread runtime but has no usable handle.

    Not a worker fault and not a timeout: the supervisor built (or inherited) a
    worker whose body lives in a child interpreter and then could not find the
    handle that is the only transport to it. Raising names the bug; the queue
    fallback the callers used to take would have said "did not respond" after
    blocking for the whole query budget.
    """


def declared_runtime_mode(worker: Any) -> Optional[str]:
    """The runtime mode *worker* really declares, or ``None`` if it declares none.

    ``_runtime_mode`` is a STAMP, not a hint: only
    ``WorkerRuntimeHandle.__init__`` writes it, and the only legal values are
    the members of :data:`RUNTIME_MODES`. Anything else is not a stamp and has
    to be read as "unstamped", because the alternative is believing a
    duck-typed double. ``unittest.mock.MagicMock`` answers every attribute
    access, so ``getattr(worker, "_runtime_mode", None)`` hands back a Mock --
    not ``None``, not ``MODE_THREAD`` -- and a caller that only compares
    against those two concludes "some non-thread mode". It then either refuses
    to deliver (``WorkerQueryTransportMissing`` naming ``<MagicMock
    name='mock._runtime_mode'>`` as the mode) or tries to carry the worker's
    spec across a process boundary the worker never had (``PicklingError`` on
    the mock). Both were real regressions, which is why the check below is
    membership in the mode vocabulary rather than uniqueness of ``None``.

    A double -- and a stamp from a future build this one does not implement --
    therefore reads as unstamped, and every caller's unstamped branch is the
    pre-C3-1 behaviour: the queues.
    """
    # Function-local for the same reason every other worker_runtime import in
    # this module is: this module is also loaded inside a worker's own process,
    # and a module-level import would put a supervisor-only module in that
    # graph.
    from tools.workspace.worker_runtime import RUNTIME_MODES

    mode = getattr(worker, "_runtime_mode", None)
    if isinstance(mode, str) and mode in RUNTIME_MODES:
        return mode
    return None


def runtime_dispatch_handle(worker: Any) -> Optional[Any]:
    """The runtime handle that must carry *worker*'s queries, or ``None``.

    A worker's queries reach its body over one of exactly two transports, and
    which one is live is a property of the worker's stamped *runtime mode*, not
    of the caller (C3-1, ``WorkerRuntimeHandle.__init__``):

    * **thread mode** -- the body IS the ``WorkerThread``'s own ``run()`` loop,
      so ``send_query`` / ``_input_queue.put`` is the transport and there is no
      handle to prefer;
    * **process mode** -- the body is a child interpreter. The supervisor's
      thread is *deliberately never started* (``WorkerThread.start`` returns
      early rather than run a second body beside the child), so its queues have
      no consumer: a query put there is accepted, never runs, and the caller
      waits out its full budget for an answer that cannot come.

    ``None`` therefore means "use the queues", and it covers the two cases where
    that is right: thread mode, and an unstamped worker (a hand-built or
    duck-typed double -- see :func:`declared_runtime_mode` for what counts as a
    stamp at all). A mode stamp WITHOUT a matching handle also returns
    ``None`` -- :func:`deliver_query_to_worker` turns that into
    :class:`WorkerQueryTransportMissing` rather than a queue read that can only
    time out.

    The mode match is deliberate: a handle built for a different mode speaks
    for a body this caller cannot see, and dispatching through it would deliver
    the query somewhere else entirely.
    """
    # Function-local for the same reason every other worker_runtime import in
    # this module is: this module is also loaded inside a worker's own process,
    # and a module-level import would put a supervisor-only module in that
    # graph.
    from tools.workspace.worker_runtime import MODE_THREAD

    mode = declared_runtime_mode(worker)
    if mode is None or mode == MODE_THREAD:
        return None
    handle = getattr(worker, "_runtime_handle", None)
    if handle is None or getattr(handle, "mode", None) != mode:
        return None
    return handle


def worker_query_paused_type() -> type:
    """The pause verdict raised by a dispatch a pause interrupted (§4.3).

    Function-local for the same reason every other ``worker_runtime`` import in
    this module is: this module is also loaded inside a worker's own process, and
    a module-level import would put a supervisor-only module in that graph.

    A FUNCTION rather than a name because ``_action_query`` needs it in an
    ``except`` clause: an ``except`` expression is evaluated when an exception is
    being matched, not at import, so this keeps the import lazy without making the
    handler guess at the verdict's identity (a string tag or an attribute probe
    would silently stop matching if the class moved).
    """
    from tools.workspace.worker_runtime_process import WorkerQueryPaused

    return WorkerQueryPaused


def _partial_evidence(thread: Any) -> Dict[str, Any]:
    """What a paused query ACTUALLY got done before the pause abandoned it.

    A pause is not a timeout: the query is abandoned, no reply is reported as
    its answer, and the worker is left parked. But "no answer" is not "nothing
    happened" -- the worker may have run a dozen tool calls before the pause
    reached it, and a bare ``status: "paused"`` cannot be told apart from a
    worker that was parked before its first thought. This is the evidence block
    attached BESIDE ``status`` on the paused envelope (never inside anything
    answer-shaped, because a key under a reply is read as a reply).

    Every field here has a SOURCE, and there are exactly three of them:

    * ``tool_calls`` -- ``thread._tool_call_count``, the counter the run loop
      bumps on each ``tool_call`` event and resets per turn. An int always; a
      missing or non-int attribute reports ``0`` rather than a guess.
    * ``last_tool`` -- the ``name`` of ``last_tool`` on the FENCED in-flight
      journal record (``read_inflight(thread._worker_dir, thread._fence())``),
      i.e. the tool the worker was running when it was parked. ``None`` when
      nothing is journalled. The record's ``args_hash`` is deliberately
      DROPPED: it is idempotency bookkeeping for the journal, not evidence for
      a human reading an envelope.
    * ``kill`` -- the kill receipt the exec that this PAUSE interrupted
      published on this worker's own thread
      (``tools.cancellation.take_exec_interrupt``). Present ONLY when such a
      receipt exists: absent means "no exec was interrupted here" (no
      container exec in flight, no killable handle, or a cross-process worker
      whose receipt lives in the child), never "killed nothing" dressed up as a
      receipt. Subtracting it on read makes the report at-most-once, and the
      turn boundary clears leftovers, so a kill from an earlier turn can never
      be presented as this pause's evidence.

    ``files_touched`` is ABSENT, on purpose and not as an oversight: this
    runtime keeps no files-touched tracker, so there is nothing to report. An
    empty list would be a CLAIM ("touched no files") where the truth is "not
    tracked here".

    ASYMMETRY, named rather than papered over: the async mirror of this
    verdict -- ``_job_registry_reporter._report``'s ``WorkerQueryPaused``
    branch -- builds its envelope from ``(job_id, worker_name, session_id,
    instance_id, error)`` with NO thread handle in scope, so it carries no
    ``partial`` block. Resolving a thread from there would be one hop too far:
    the reporter runs on the runtime's daemon waiter thread, its worker may be
    cross-process (where ``_tool_call_count`` lives in the CHILD and the
    supervisor's copy would honestly read 0 for a worker that ran eleven
    tools), and inventing a zero is exactly the kind of false evidence this
    helper exists to avoid. A caller that needs the evidence can query
    ``job_status``, or use the synchronous path.

    Never raises: this runs inside an ``except`` handler, where a failure would
    replace the verdict it was called to annotate.
    """
    evidence: Dict[str, Any] = {"tool_calls": 0, "last_tool": None}
    try:
        count = getattr(thread, "_tool_call_count", 0)
        if type(count) is int and count >= 0:
            evidence["tool_calls"] = count
    except Exception:  # noqa: BLE001 - evidence must not fail the verdict
        pass
    try:
        record, _reason = read_inflight(thread._worker_dir, thread._fence())
        last_tool = getattr(record, "last_tool", None) if record is not None else None
        if isinstance(last_tool, dict):
            name = last_tool.get("name")
            if isinstance(name, str):
                evidence["last_tool"] = name
    except Exception:  # noqa: BLE001 - evidence must not fail the verdict
        pass
    try:
        # The receipt the PAUSE's own exec interrupt published on THIS worker's
        # thread (tools run inline, so the exec's thread is the worker's).  A
        # cancel's receipt is not this envelope's evidence: a pause is what this
        # block is about.
        from tools.cancellation import take_exec_interrupt
        published = take_exec_interrupt(getattr(thread, "ident", None))
        if isinstance(published, dict) and published.get("reason") == "paused":
            receipt = published.get("receipt")
            if isinstance(receipt, dict):
                evidence["kill"] = receipt
    except Exception:  # noqa: BLE001 - evidence must not fail the verdict
        pass
    return evidence


def deliver_query_to_worker(worker: Any, query: Any, *, timeout: float) -> Any:
    """Deliver *query* to *worker* and return the reply, over the right transport.

    Thread mode delegates to ``worker.send_query`` -- byte-identical to what
    every caller did before this helper existed. Process mode goes through the
    runtime handle, which starts the child on first use and matches the reply on
    its ``query_id``.

    Exceptions are the caller's to interpret, and they are all real answers:
    :class:`TimeoutError` (``WorkerQueryTimeout`` subclasses it) for "no reply
    in the window", ``WorkerQueryPaused`` for "the worker paused while the
    query was in flight, so there is no answer and the worker is NOT lost",
    ``WorkerRuntimeLost`` for "the child died under the query",
    and :class:`WorkerQueryTransportMissing` for "this supervisor forgot to give
    the worker a handle".
    """
    handle = runtime_dispatch_handle(worker)
    if handle is not None:
        return handle.dispatch_query(str(query), timeout=timeout)
    from tools.workspace.worker_runtime import MODE_THREAD

    mode = declared_runtime_mode(worker)
    if mode is not None and mode != MODE_THREAD:
        raise WorkerQueryTransportMissing(
            f"worker {getattr(worker, 'worker_name', '<unknown>')!r} runs in "
            f"{mode} mode but its runtime handle is missing, so there is no "
            "transport for a query. Nothing was delivered and nothing will "
            "answer: the supervisor must keep the handle it built at spawn "
            "(attach_thread_frame_sink)."
        )
    return worker.send_query(query, timeout=timeout)


def worker_is_dispatchable(worker: Any) -> bool:
    """True when a query has somewhere to go -- *not* "the thread is running".

    ``is_alive()`` answers "is the supervisor's ``run()`` loop executing", which
    is the right death test in **thread mode** and the wrong one in process mode:
    ``WorkerThread.start`` returns early there rather than run a second body
    beside the child, so a perfectly healthy process-mode worker reports
    ``is_alive() is False`` forever. Gating a query on it made every
    ``query``/``submit_query`` against a process-mode worker answer
    "is no longer alive" without ever asking the child (the async-enqueue
    hole; same bug class as the S7a-2 fence).

    So the test is mode-first: a stamped non-thread worker is dispatchable as
    long as *a* transport could exist, and if the handle is missing the delivery
    helper names the real fault (:class:`WorkerQueryTransportMissing`) instead of
    this predicate inventing a death that did not happen. An unstamped or
    duck-typed worker keeps the original ``is_alive()`` semantics, and a double
    with no ``is_alive`` at all is treated as dispatchable so the delivery path
    -- which does raise -- decides.
    """
    if runtime_dispatch_handle(worker) is not None:
        return True
    from tools.workspace.worker_runtime import MODE_THREAD

    mode = declared_runtime_mode(worker)
    if mode is not None and mode != MODE_THREAD:
        # Stamped for a child body. Its liveness is the child's, not the
        # supervisor thread's; the runtime handle reports that honestly.
        return True
    is_alive = getattr(worker, "is_alive", None)
    if not callable(is_alive):
        return True
    try:
        return bool(is_alive())
    except Exception:  # noqa: BLE001 - a broken double is not death evidence
        return True


def enqueue_query_to_worker(
    worker: Any,
    job_id: Any,
    query: Any,
    *,
    timeout: float,
    on_result: Optional[Callable[[str, Any, Any], None]] = None,
) -> None:
    """Hand *query* to *worker*'s body for LATER execution, over the right transport.

    The submission half of :func:`deliver_query_to_worker`: the caller keeps its
    ``job_id`` and returns immediately, so this must not wait for a reply.

    *Process mode* -- the body is a child interpreter and the thread's queues
    have no consumer there, so the query becomes a ``dispatch_query`` frame via
    ``handle.dispatch_query_async``, correlated on *job_id* (the same id the
    child's own reply pump and this side's job registry use). *on_result* is
    called once the child answers, which is how a cross-process job reaches a
    terminal registry state -- the child's WORKER_* events stay in its own
    interpreter.

    *Thread mode* -- byte-identical to what every submission site did before
    this helper existed: the bookkept FIFO appender (``enqueue_query``), or the
    raw queue on a duck-typed double.

    Raises :class:`WorkerQueryTransportMissing` for a non-thread worker with no
    usable handle: nothing was enqueued, and the caller must say so rather than
    return a job_id that no body will ever run.
    """
    handle = runtime_dispatch_handle(worker)
    if handle is not None:
        handle.dispatch_query_async(
            str(query),
            timeout=timeout,
            query_id=str(job_id),
            on_result=on_result,
        )
        return
    from tools.workspace.worker_runtime import MODE_THREAD

    mode = declared_runtime_mode(worker)
    if mode is not None and mode != MODE_THREAD:
        raise WorkerQueryTransportMissing(
            f"worker {getattr(worker, 'worker_name', '<unknown>')!r} runs in "
            f"{mode} mode but its runtime handle is missing, so there is no "
            "transport to submit a query to. Nothing was enqueued and no body "
            "will ever run it: the supervisor must keep the handle it built at "
            "spawn (attach_thread_frame_sink)."
        )
    enqueue = getattr(worker, "enqueue_query", None)
    if callable(enqueue):
        enqueue(job_id, query)
        return
    worker._input_queue.put((job_id, query, None))  # pragma: no cover - doubles


def _job_registry_reporter(
    job_id: Any,
    *,
    worker_name: Optional[str] = None,
    session_id: Optional[str] = None,
    instance_id: Optional[int] = None,
) -> Callable[[str, Any, Any], None]:
    """Build the ``on_result`` callback that closes *job_id* in the job registry.

    A process-mode child publishes its WORKER_* events on ITS event bus; they
    never reach the supervisor's (``WorkerRuntimeHandle.on_frame`` caches the
    last ``Event`` frame but republishes nothing), so the registry cannot
    complete a cross-process job by watching events. The reply this side gets
    back is the authoritative signal, and this reporter turns it into the same
    terminal record an in-process job would have got: ``completed`` with the
    envelope, ``timeout``, ``paused``, ``interrupted``, or ``error``.

    Every branch is best-effort and idempotent: the registry creates a record on
    demand and refuses to overwrite a terminal one, a missing registry is a
    no-op, and no failure here may propagate -- this runs on the runtime's
    daemon waiter thread, where an exception would only be logged.

    ``worker_name``/``session_id``/``instance_id`` are RECORDED on the record
    this reporter closes (these terminal writes are all a cross-process job
    gets) and are captured lexically by the closure below, so ``_report`` keeps
    its ``on_result`` signature. Omitted -> the record stays unattributed.
    """

    def _report(query_id: str, reply: Any, error: Any) -> None:
        try:
            registry = _get_worker_job_registry()
            if registry is None:
                return
            envelope = getattr(reply, "envelope", None)
            if not isinstance(envelope, dict):
                envelope = {}
            if error is None and envelope.get("status") in PAUSED_REPLY_STATUSES:
                # D4: the child REPLIED with a pause frame, so this query was
                # ANSWERED -- by a parked worker, with an INTERMEDIATE report.
                # The ``ok=True`` branch below would file it as 'completed' (the
                # child builds ``ok`` from the status not being 'error'), which
                # is the one reading the frame rules out: nothing was completed
                # and nothing more is coming until the worker is resumed.
                registry.terminalize(
                    job_id,
                    status="paused",
                    envelope=envelope,
                    worker_name=worker_name,
                    session_id=session_id or "",
                    instance_id=instance_id,
                )
                return
            if error is None and (
                envelope.get("status") == "interrupted"
                or envelope.get("interrupted") is True
            ):
                # The WAIT was interrupted by the operator's STOP
                # (``_interrupted_reply``). The SYNC half of the same dispatch
                # files exactly this verdict (``_close_sync_dispatch_job``:
                # status ``interrupted`` plus ``work_may_still_be_running``),
                # and the ``error is None`` branch below would file it as an
                # ERROR -- a verdict about the WORKER, which was not blamed,
                # not killed and not even told (a stop is turn-scoped). The
                # reply says only that the WAIT ended, so the record carries
                # the same may-still-be-running marker the sync half sets.
                registry.terminalize(
                    job_id,
                    status="interrupted",
                    envelope=envelope,
                    work_may_still_be_running=True,
                    worker_name=worker_name,
                    session_id=session_id or "",
                    instance_id=instance_id,
                )
                return
            if error is None and bool(getattr(reply, "ok", False)):
                registry.complete(
                    job_id,
                    envelope,
                    worker_name=worker_name,
                    session_id=session_id or "",
                    instance_id=instance_id,
                )
                return
            if error is None:
                # A real reply frame that says the runtime refused or failed
                # the query. Carry ITS status through; do not invent one.
                status = envelope.get("status")
                if status == "timeout":
                    registry.terminalize(
                        job_id,
                        status="timeout",
                        envelope=envelope,
                        worker_name=worker_name,
                        session_id=session_id or "",
                        instance_id=instance_id,
                    )
                else:
                    registry.terminalize(
                        job_id,
                        status="error",
                        envelope={
                            "error": f"worker runtime reported {status!r}",
                            "status": "error",
                            "query_id": job_id,
                        },
                        worker_name=worker_name,
                        session_id=session_id or "",
                        instance_id=instance_id,
                    )
                return
            if isinstance(error, worker_query_paused_type()):
                # A pause abandoned this query (§4.3). The SYNC half of the same
                # dispatch reports exactly this verdict as "paused"
                # (``_action_query``'s handler), and the generic ``else`` below
                # would file a pause as an ERROR -- a verdict the operator never
                # asked for, about a worker that is alive and waiting for a
                # resume. Same envelope shape as the sync half, on purpose: one
                # pause must not read two ways depending on which transport the
                # query took.
                registry.terminalize(
                    job_id,
                    status="paused",
                    envelope={
                        "error": str(error),
                        "status": "paused",
                        "worker_name": worker_name,
                    },
                    worker_name=worker_name,
                    session_id=session_id or "",
                    instance_id=instance_id,
                )
                return
            if isinstance(error, TimeoutError):
                terminal = getattr(error, "reply", None)
                terminal_envelope = getattr(terminal, "envelope", None)
                registry.terminalize(
                    job_id,
                    status="timeout",
                    envelope=(
                        terminal_envelope
                        if isinstance(terminal_envelope, dict) and terminal_envelope
                        else {"error": str(error), "status": "timeout"}
                    ),
                    worker_name=worker_name,
                    session_id=session_id or "",
                    instance_id=instance_id,
                )
                return
            registry.terminalize(
                job_id,
                status="error",
                envelope={
                    "error": str(error) or type(error).__name__,
                    "status": "error",
                    "query_id": job_id,
                },
                worker_name=worker_name,
                session_id=session_id or "",
                instance_id=instance_id,
            )
        except Exception as exc:  # noqa: BLE001 - reporting must never raise
            logger.warning(
                "job registry report for %s failed: %s: %s",
                job_id,
                type(exc).__name__,
                exc,
            )

    return _report


#: What a paused child spells in the ``status`` of the reply it parks on (§4.3).
#: Local rather than imported from ``worker_runtime_process``: this module is also
#: loaded inside a worker's own process, where the supervisor-only runtime module
#: has no business being (same reason ``worker_query_paused_type`` is a function).
PAUSED_REPLY_STATUSES = ("pause", "paused")

#: The instruction handed to the caller beside a paused worker's INTERMEDIATE
#: report (D4). Two jobs, two sentences: say what the envelope IS and that it is
#: all of it, then say what the caller does with it -- report it, and stop.
PAUSED_REPLY_INSTRUCTION = (
    "INTERMEDIATE REPORT, not a final answer: the worker was paused mid-task "
    "and this is all of the output that exists -- nothing more will arrive "
    "until the worker is resumed. Report this text to the user as an "
    "intermediate result and stop; do not wait for, or ask the worker for, a "
    "final answer."
)

#: Producer claims that mean "the work is FINISHED" although the token is not one
#: the reply envelope may PUBLISH: an envelope status must be a value
#: ``JobRegistry`` advances on (``TERMINAL_STATUSES``), while a producer may
#: describe its own attempt in its own vocabulary. ``Respond`` types its claim as
#: ``Optional[Literal["final", "progress", "timeout"]]`` and ``final`` there means
#: "task complete", so a ``final`` claim rewritten to ``completed`` AGREES with the
#: rewrite and is not an incompleteness signal. Every other non-terminal claim
#: (``progress``, ``partial``, ``running``, ``pending``, an unrecognised token) says
#: the producer was still partway; such an envelope carries
#: ``work_complete=False`` so that "the job ended" is never read as "the work
#: finished".
WORK_COMPLETE_CLAIMS: frozenset[str] = frozenset({"final"})


def _paused_reply_payload(response: Any) -> Optional[Dict[str, Any]]:
    """The pause payload inside a dispatch reply, or ``None`` (D4).

    A dispatch hands the caller a JSON STRING (``send_query`` / ``dispatch_query``),
    so the pause vocabulary rides inside the text, and it has two spellings: the
    text is ``content`` in the frame ``WorkerThread`` emits when it parks, and
    ``response`` in the INTERMEDIATE report ``worker_runtime_process._paused_report``
    builds from a child's pause reply. Both name the same event, so one reader
    recognises both -- a pause must not read two ways depending on which
    transport the query took.
    """

    if not isinstance(response, str):
        return None
    try:
        payload = json.loads(response)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("status") not in PAUSED_REPLY_STATUSES:
        return None
    return payload


def _paused_reply_result(
    payload: Dict[str, Any],
    thread: Any,
    *,
    worker_name: str,
    instance_id: Optional[int],
    job_id: str,
    elapsed: Optional[float],
) -> Dict[str, Any]:
    """The INTERMEDIATE report a paused worker's reply becomes (D4).

    The worker was parked mid-task, so it will write nothing more until an
    operator resumes it: what it put in this reply is the whole of its output,
    and the caller must receive it NOW rather than wait out a budget for a final
    answer that cannot arrive. It must also not be mistaken for that final
    answer -- a caller acting on a half-written turn is the quietest failure of
    the three -- so the envelope says what it is in three places: ``status``
    (``paused``), the machine-readable ``intermediate`` flag a caller branches
    on, and an ``instruction`` saying what to do with it.

    ``partial`` is BESIDE the text, never inside anything answer-shaped, for the
    same reason it is on the abandoned envelope: what the query got done before
    the pause reached it (``_partial_evidence``).
    """

    text = payload.get("response")
    if not isinstance(text, str):
        text = payload.get("content")
    return {
        "worker_name": worker_name,
        "instance_id": instance_id,
        "instance_label": _WorkerRegistry.instance_label(worker_name, instance_id),
        "job_id": job_id,
        "status": "paused",
        "intermediate": True,
        "response": text if isinstance(text, str) else "",
        "instruction": PAUSED_REPLY_INSTRUCTION,
        "partial": _partial_evidence(thread),
        "elapsed_seconds": round(elapsed, 1) if elapsed is not None else None,
    }


def _paused_job_report(rec: Any) -> Any:
    """The report a PAUSED job record already HOLDS, or ``None``.

    ``"paused"`` is TERMINAL in the registry's own vocabulary
    (``agent.config.defaults.TERMINAL_STATUSES``), but a worker that is still
    WINDING DOWN also reports ``status == "paused"`` on its thread, so the
    status alone cannot say whether a paused record is final. The EVIDENCE can:
    the pause branch terminalizes the record only once the turn has concluded,
    and ``terminalize`` stores that conclusion as ``result``. A non-``None``
    result therefore means "the report is in" and ``None`` means "nothing has
    been concluded yet" -- the caller must keep the pending wake-up it has
    always had. Shared by ``_action_join`` and ``_action_job_status`` so the two
    cannot disagree about which paused records are readable.
    """

    if not isinstance(rec, dict) or rec.get("status") != "paused":
        return None
    return rec.get("result")


def _reply_terminal_status(reply: Any) -> Optional[str]:
    """The terminal job status a reply ENVELOPE claims, or ``None``.

    ``send_query`` returns a JSON STRING, so the interruption vocabulary rides
    inside the text (``WorkerThread._interrupted_reply``: ``status:
    "interrupted"``, ``interrupted: true``) and never on the tool result. Only
    that marker is read here: anything that is not a string, does not parse as
    a JSON object, or names no interruption is NOT evidence of one, and the
    caller's default (``"completed"``) stands unchanged.
    """
    if not isinstance(reply, str):
        return None
    try:
        payload = json.loads(reply)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("status") == "interrupted" or payload.get("interrupted") is True:
        return "interrupted"
    return None


def _close_sync_dispatch_job(
    registry: Any,
    job_id: str,
    status: str,
    envelope: Optional[dict] = None,
    *,
    worker_name: Optional[str] = None,
    session_id: Optional[str] = None,
    instance_id: Optional[int] = None,
) -> None:
    """Close the record a SYNCHRONOUS query dispatch opened for *job_id*.

    A blocking ``action='query'`` registers its job before it starts waiting, so
    the record MUST be moved out of ``submitted`` when the call ends -- by
    whatever route it ends. ``completed`` goes through ``complete`` (it stores
    the envelope and derives the preview); every other outcome (``timeout``,
    ``error``, ``interrupted``) goes through ``terminalize``, which carries the
    envelope without pretending the query produced a reply. ``interrupted``
    additionally marks the record ``work_may_still_be_running``: the reply says
    only that the WAIT ended.

    Best-effort and idempotent, like :func:`_job_registry_reporter`: a missing
    registry is a no-op, the registry refuses to overwrite a terminal record,
    and no failure here may reach the caller -- the caller is already returning
    the real outcome of the dispatch, and a bookkeeping fault must not shadow
    it. ``worker_name``/``session_id``/``instance_id`` are recorded on the
    record this closes (terminal writes are all a later reader gets).
    """
    if registry is None:
        return
    try:
        if status == "completed":
            registry.complete(
                job_id,
                envelope or {},
                worker_name=worker_name,
                session_id=session_id or "",
                instance_id=instance_id,
            )
            return
        registry.terminalize(
            job_id,
            status=status,
            envelope=envelope,
            work_may_still_be_running=(status == "interrupted"),
            worker_name=worker_name,
            session_id=session_id or "",
            instance_id=instance_id,
        )
    except Exception as exc:  # noqa: BLE001 - bookkeeping must never raise
        logger.warning(
            "job registry close for %s failed: %s: %s",
            job_id,
            type(exc).__name__,
            exc,
        )


# ---------------------------------------------------------------------------
# Worker thread
# ---------------------------------------------------------------------------

class WorkerThread(threading.Thread):
    """
    A worker runs as a daemon thread on the host, reusing the agent's
    LLM provider configuration.  It maintains a conversation context
    persisted to ``<workspace_dir>/workers/<name>/context.json``.

    Lifecycle
    ---------
    ready  ──spawn──▶  ready  ──query──▶  busy  ──done──▶  ready
      ▲                    │            │                   │
      │                    ├──stop──▶  stopping ──▶ stopped │
      │                    ├──pause──▶ paused ──resume──▶  ready
      │                    └──error──▶  error               │
      └───────────────────────────  spawn again  ◄──────────┘
    """

    def __init__(
        self,
        name: str,
        definition: dict,
        agent_config: dict,
        workspace_dir: Path,
        tool_classes: Optional[Dict[str, type[ToolBase]]] = None,
        session_permissions: Optional[Dict[str, Any]] = None,
        project_root: Optional[str] = None,
        timeout_seconds: Optional[int] = None,
        session_id: Optional[str] = None,
        workspace_id: Optional[str] = None,
        instance_id: int = 1,
        container_manager: Optional[Any] = None,
        *,
        max_container_count: Optional[int] = None,
        # A CONTEXT-SIZE cap (max tokens allowed in the conversation), NOT a
        # spend cap: it is compared against ``get_current_context_tokens()``,
        # which falls after compaction. The name is historical; read it as
        # ``max_context_tokens``. It cuts nothing today
        # (``WORKER_DEFAULT_MAX_TOKENS`` is None).
        max_token_usage: Optional[int] = None,
        max_runtime_s: Optional[float] = None,
        frame_sink: Optional[Callable[[Any], None]] = None,
        initial_context: Optional[Dict[str, Any]] = None,
        epoch: Optional[int] = None,
    ) -> None:
        # S4a: assigned before anything else -- every other attribute below can
        # reach a helper that calls _write_status_file, so the sink is set
        # first rather than left to a getattr() default.
        self._frame_sink = frame_sink
        # C3-1: is THIS object the body, or the supervisor's handle for a body
        # that lives in a child interpreter? Default False ("I am only a
        # handle") is the safe answer: ``start()`` refuses to run a body for an
        # object that is not the child, and the spawned child sets it True in
        # ``worker_runtime_main`` -- the one interpreter that IS the body.
        self.is_runtime_child: bool = False
        self.instance_id = instance_id
        instance_label = _WorkerRegistry.instance_label(name, instance_id)
        super().__init__(daemon=True, name=f"worker-{instance_label}")
        self.worker_name = name
        self.definition = definition
        self._agent_config_dict = agent_config
        self.session_id = session_id
        self.workspace_id: Optional[str] = workspace_id
        # Container manager used to stop/remove containers owned by this
        # worker at teardown (see _cleanup_worker_containers).
        self._container_manager: Optional[Any] = container_manager
        # Process mode rebuilds this worker in a child interpreter from a
        # spec whose ``workspace_dir`` crossed the boundary as a ``str``
        # (``worker_runtime_process.py:205``); coerce once, here, so every
        # caller -- thread, child and test -- gets the same Path maths.
        if not isinstance(workspace_dir, Path):
            workspace_dir = Path(workspace_dir)
        # One source of truth for the on-disk layout: the helper also gives a
        # session its own segment, so two sessions running a worker of the same
        # name (and instance) never share a transcript. A sessionless worker
        # keeps the legacy ``workers/<label>`` path (see the helper's docstring).
        self._worker_dir = _WorkerRegistry.worker_dir(
            workspace_dir, session_id, name, instance_id,
        )
        self._worker_dir.mkdir(parents=True, exist_ok=True)
        # The workspace root under its own name (as passed, not re-derived by
        # walking back out of ``workers/<label>/``): process mode rebuilds this
        # worker in a child interpreter from ``spec_from_worker``, which reads
        # ``workspace_dir`` off the object (§3.3).
        self.workspace_dir: Path = workspace_dir

        # F2: generation token — a monotonic per-worker counter that guards
        # context.json against stale-thread overwrites after a force-spawn
        # (a still-alive old thread must not clobber the replacement's file).
        self._generation: int = self._next_generation(epoch)
        # C63-4: the FENCE epoch is a DIFFERENT number from the journal
        # generation. The journal generation advances per incarnation (so a
        # successor never shares the predecessor's journal row); the fence epoch
        # is the supervisor's handed epoch and stays FIXED for the lifetime of
        # the conversation, so the supervisor's own fenced commands keep being
        # accepted by the child it spawned. Thread mode hands nothing and the
        # two coincide, exactly as before.
        self._fence_epoch: int = (
            int(epoch) if epoch is not None else self._generation
        )

        # Tool classes available to this worker (name -> class)
        self._tool_classes: Dict[str, type[ToolBase]] = tool_classes or {}

        # Frozen capability set: resolved lazily from ``definition["tools"]``
        # on first use and cached for the life of this worker (§4.2 / §7.2).
        # Annotated as a string because the registry import is deliberately
        # lazy (it pulls in ``tools``, which imports this module's package).
        self._capability_registry: Optional["CapabilityRegistry"] = None

        # Session permissions for gate-checking tool calls
        self._session_permissions: Dict[str, Any] = session_permissions or {}
        # Project root from the session (resolved from workspace config)
        self._project_root: Optional[str] = project_root

        # Session-scoped configuration (the nested
        # ``agent_config["session_config"]`` dict) is read once here so the
        # timeout, retry and resource-budget chains below all share it.
        _session_cfg = (agent_config or {}).get("session_config") or {}
        if not isinstance(_session_cfg, dict):
            _session_cfg = {}

        # Override timeout (SESSION-owned chain; see docs/param_ownership_map.md):
        # explicit constructor param > worker definition ("timeout_seconds") >
        # agent_config ("worker_timeout_seconds") > session_config
        # ("worker_timeout_seconds") > WORKER_TIMEOUT_SECONDS module default.
        # NOTE: definition.get("timeout_seconds", WORKER_TIMEOUT_SECONDS) would
        # return None if the key exists with a null value, so each hop checks
        # for None explicitly.
        _def_timeout = definition.get("timeout_seconds")
        if _def_timeout is None:
            _def_timeout = (agent_config or {}).get("worker_timeout_seconds")
        if _def_timeout is None:
            _def_timeout = _session_cfg.get("worker_timeout_seconds")
        if _def_timeout is None:
            _def_timeout = WORKER_TIMEOUT_SECONDS
        self._timeout_seconds: int = (
            timeout_seconds
            if timeout_seconds is not None
            else _def_timeout
        )

        # Worker query retry budget (SESSION-owned chain): worker definition
        # ("max_retries") > agent_config ("worker_max_retries") >
        # session_config ("worker_max_retries") > WORKER_MAX_RETRIES default.
        _retries = definition.get("max_retries")
        if _retries is None:
            _retries = (agent_config or {}).get("worker_max_retries")
        if _retries is None:
            _retries = _session_cfg.get("worker_max_retries")
        if _retries is None:
            _retries = WORKER_MAX_RETRIES
        self._worker_max_retries: int = _retries

        # Per-worker resource budgets (Phase 3, item 6).  Resolution order:
        # explicit constructor param → session_config (the nested
        # ``agent_config["session_config"]`` dict) → module defaults
        # (containers=4, tokens/runtime=unlimited).

        self._max_container_count: int = WORKER_DEFAULT_MAX_CONTAINERS
        if max_container_count is not None:
            self._max_container_count = max_container_count
        else:
            _limits = _session_cfg.get("container_limits")
            if isinstance(_limits, dict) and _limits.get("max_containers") is not None:
                try:
                    self._max_container_count = max(1, int(_limits["max_containers"]))
                except (TypeError, ValueError):
                    self._max_container_count = WORKER_DEFAULT_MAX_CONTAINERS

        # CONTEXT-SIZE cap, not a spend cap (see the ``max_token_usage``
        # constructor argument): ``_budget_check`` compares it against the
        # conversation's current length, a level that compaction lowers.
        self._max_token_usage: Optional[int] = WORKER_DEFAULT_MAX_TOKENS
        if max_token_usage is not None:
            self._max_token_usage = max_token_usage
        elif _session_cfg.get("max_token_usage") is not None:
            try:
                self._max_token_usage = int(_session_cfg["max_token_usage"])
            except (TypeError, ValueError):
                self._max_token_usage = WORKER_DEFAULT_MAX_TOKENS

        self._max_runtime_s: Optional[float] = WORKER_DEFAULT_MAX_RUNTIME_S
        if max_runtime_s is not None:
            self._max_runtime_s = max_runtime_s
        elif _session_cfg.get("max_runtime_s") is not None:
            try:
                self._max_runtime_s = float(_session_cfg["max_runtime_s"])
            except (TypeError, ValueError):
                self._max_runtime_s = WORKER_DEFAULT_MAX_RUNTIME_S

        # Monotonic start of this worker's lifetime; the runtime budget is
        # measured against it (per-worker lifetime, not per-query).
        self._budget_started_at: float = time.monotonic()

        # Runtime state
        self.status: str = "ready"      # ready | busy | paused | completed | error | stopping | stopped
        self.current_task: Optional[str] = None
        self.error: Optional[str] = None
        self.last_heartbeat: Optional[str] = None
        self._last_heartbeat_monotonic: float = 0.0
        # Worker tray truth fields — persisted in status.json, exposed via
        # GET /workspace/{ws_id}/workers and published in worker_status WS
        # events. ``paused_manually`` is derived from ``_manual_only_pause``
        # (defined below), never a separate attribute.
        self.started_at: Optional[str] = None
        self.last_query_at: Optional[str] = None
        self._last_reasoning: Optional[str] = None

        # Telemetry tracking
        self._tool_call_count: int = 0
        self._timeout_triggered: bool = False
        # Idempotency guard for worker-scoped container cleanup: cleanup
        # runs at most once per thread, so it is safe to call from both
        # run() teardown and _action_stop finally paths.
        self._containers_cleaned: bool = False
        self._wlm_soft_warning_received: bool = False
        # NOTE ON NAMES: this is the conversation's CONTEXT LENGTH after the
        # turn (a level, re-measured every turn -- it falls after compaction),
        # NOT a cumulative spend figure. It is published in telemetry as
        # ``context_tokens``; ``token_usage`` is kept beside it as a deprecated
        # alias for consumers that already read that key.
        self._final_token_usage: Optional[int] = None
        # Whether the restriction this turn ran under was ALREADY active when
        # the turn started (True = 'carried' in from the previous turn/job,
        # False = the turn hit the wall itself). Captured by run()'s per-query
        # reset, BEFORE that reset clears the restriction it is measuring.
        self._restriction_carried_in: bool = False
        self._respond_metadata: Dict[str, Any] = {}  # captures status/confidence/meta from last Respond call
        # Legacy query id of the in-flight attempt (set by run() when it
        # dequeues a (query_id, query) tuple; None for plain-string producers
        # such as the WLM handler). Stamped into the envelope so send_query
        # can correlate replies even when multiple callers overlap.
        self._current_query_id: Optional[str] = None
        # S7b-3 (Option K): the reason a DELIBERATE kill cancelled this turn
        # with, or None. Set by ``_journal_cancel`` (i.e. only on a kill that
        # opted in) and consulted at WRITE POINT 3: the loop's exit must not
        # erase the ``cancelled`` record that very kill just left, because that
        # record is the terminal evidence the kill exists to produce. Cleared
        # per turn, so it can never leak into a later turn's exit.
        self._journal_cancel_reason: Optional[str] = None
        # S7b-4a: the record a DEAD predecessor left in this worker's
        # directory, once THIS incarnation took it over at turn start. ``None``
        # means nothing has been adopted yet, which is also what makes adoption
        # happen exactly ONCE per incarnation. The stored record is the adopted
        # one (status ``adopted``, attempts bumped), kept for observability.
        self._journal_adopted: Optional[InflightRecord] = None
        # S7b-4b: the attempt count a REPLAYED turn must carry to disk, keyed by
        # the adopted query id. Written at adoption, POPPED by WRITE POINT 1 of
        # the turn that is that replay -- so an ordinary turn writes 0 and the
        # count can never bleed into a later turn.
        self._journal_replay_attempts: Dict[str, int] = {}
        # Per-caller reply channel (set by run() when it dequeues a
        # (query_id, query, reply_q) triple from send_query). Envelopes are
        # routed to this private queue when set, so concurrent send_query
        # callers can never steal each other's replies; the shared
        # _output_queue remains the fallback for plain-string producers
        # (WLM handler, spawn auto-query). None between queries.
        self._current_reply_queue: Optional[queue.Queue] = None

        # Cached authoritative token count from agent's token_update events
        self._cached_context_tokens: Optional[int] = None

        # F1 markers: last query dequeued, and last query that completed.
        # Persisted in context.json so a force-respawn can tell whether the
        # previous attempt finished (last_query == last_completed_query) or
        # was cut short by a soft timeout / force-stop. If it never completed
        # and the new spawn carries a DIFFERENT query, the stale partial
        # attempt is pruned before the new context is merged (no doubling).
        self._last_query: Optional[str] = None
        self._last_completed_query: Optional[str] = None
        # WLM query id of the last attempt — persisted alongside the F1 markers
        # so a WLM-enabled force-respawn can prune abandoned attempts exactly.
        self._last_query_id: Optional[str] = None
        # Cumulative count of stale/abandoned attempt prunes performed by this
        # worker (F1 + WLM prune paths). Persisted in context.json so it
        # survives restarts; exposed via GET /api/workspace/{ws_id}/workers
        # as ``pruned_since_last_query``.
        self._pruned_since_last_query: int = 0

        # Agent instance + WorkerContext (created lazily in run())
        self._agent: Optional[Any] = None
        self._worker_ctx: Optional[Any] = None
        # The initial context ("briefing") can arrive either here, at
        # construction, or be assigned by the spawn action after construction
        # (tools/workspace/worker_thread.py:_action_spawn). Both end up
        # identical; the constructor argument exists because process mode
        # rebuilds this thread in a child interpreter from a picklable spec
        # (worker_runtime_process.spec_from_worker) and cannot assign attributes
        # to an object it has not built yet.
        self._initial_context: Optional[Dict[str, Any]] = (
            dict(initial_context) if initial_context else None
        )

        # Per-worker EventBus (created lazily in run() before Agent)
        self._event_bus: Optional[Any] = None

        # Presenter components (created lazily in _run_tool_loop)
        self._state_bridge: Optional[Any] = None
        self._event_processor: Optional[Any] = None
        self._worker_bus_adapter: Optional[Any] = None

        # Inter-thread communication
        self._input_queue: queue.Queue = queue.Queue()
        self._output_queue: queue.Queue = queue.Queue()
        self._stop_event = threading.Event()
        # COOPERATIVE STOP (session STOP -> worker wind-down).  Deliberately
        # separate from ``_stop_event``: that event is the hard abort that
        # kill() and detach() also raise, so on its own it cannot tell a
        # deliberate wind-down apart from a kill.  These two flags record that
        # the stop was COOPERATIVE and why, which is what lets run() report
        # ``stopped`` (and terminalize the abandoned turn's job as
        # ``interrupted``) instead of ``killed``.
        self._cooperative_stop_requested: bool = False
        self._cooperative_stop_reason: Optional[str] = None
        # ── THE THREE INNER SIGNALS (ITEM 3) ──────────────────────────────
        # Each has exactly ONE owner and exactly ONE polarity.  Nothing here
        # is a synonym of anything else: a reader that needs "this worker must
        # not be running work right now" asks the LEVEL helper
        # ``_holding_park()`` (pause OR park), never one signal by guess.
        #
        # 1. USER PAUSE -- ``_pause_event``: SET == the user paused this
        #    worker; CLEARED == running.  Owner: pause()/resume(), the command
        #    channel's 'pause'/'resume' branches and send_query()'s implicit
        #    unpause.  This is THE pause primitive: same polarity as
        #    tools/cancellation.bind_pause_event and
        #    web_ui.backend.bridge.Bridge._paused_event.  Bound into the
        #    executing tool thread so an in-flight Sleep returns "paused".
        self._pause_event = threading.Event()
        # 2. PARK -- ``_park_event``: SET == an INTERNAL park (detach()) is in
        #    force, i.e. the worker must stop pulling work and release its slot
        #    WITHOUT having been paused by the user.  Owner: detach()/stop()
        #    and the channel 'stop' branch; released only by resume().  This is
        #    what ``_detach_requested`` makes visible as status "detached"
        #    (versus "paused").  NOT the pause level (that was the ITEM 3 bug).
        self._park_event = threading.Event()
        self._resume_event = threading.Event()
        # 3. INTERRUPT -- ``_turn_cancel``: SET == abandon the tool call
        #    currently in flight.  Owner: detach() / kill() / channel 'stop';
        #    CLEARED at the start of every query (``_run_tool_loop``).  Bound to
        #    the executing tool thread (tools.sleep_tool.bind_turn_cancel) so a
        #    tool sees only its own worker's token: one worker's kill can never
        #    cancel another's tool.
        self._turn_cancel = threading.Event()
        # PHASE 2.1b: ordered bookkeeping for the per-instance FIFO query
        # queue. ``_input_queue`` is the queue itself (already a FIFO with a
        # single query in flight, drained head-first); this deque mirrors the
        # job_ids of the queries queued through ``enqueue_query`` in the SAME
        # order, so the pending set is introspectable (panel queue count +
        # job IDs) and can be rejected as a unit on TTL expiry or kill.
        self._queued_job_ids: "collections.deque[str]" = collections.deque()
        self._queued_lock = threading.Lock()
        # Execution tracking (default-on): every in-flight blocking tool call
        # is registered here unconditionally (WLM feature flag on or off) so
        # the interrupt paths (stop(), stale-recovery, WLM timeout/stop) can
        # terminate it. In flag-on mode the WorkerSupervisor SHARES this
        # tracker (see _get_wlm), so its terminate/clear transitions observe
        # the same executions.
        self._execution_tracker = ExecutionTracker()
        # Children this worker could NOT release (mirrors _UNREAPED_CHILDREN).
        self.unreaped_children: list = []
        # UNIT C: True when this worker was paused with the manual-only flag.
        # A later query must NOT auto-resume such a worker (see _action_spawn's
        # sole-paused path); it has to be resumed explicitly via the 'resume'
        # action (which clears the marker).
        self._manual_only_pause: bool = False
        # PHASE 2.1a: 'stop' DETACHES (thread parks; containers and the
        # registry entry survive) and 'kill' terminates.  _detach_requested
        # marks a park entered because of a detach request; _detached_at
        # stamps its start for the detached-worker TTL sweep
        # (PeriodicStaleCheck).
        self._detach_requested: bool = False
        self._detached_at: Optional[float] = None
        # ── PARK AFTER TURN ("Call Back" / keep running) ──
        # A THIRD park flavour, and it is NOT detach(): detach() parks NOW and
        # sets ``_turn_cancel``, so the turn in flight is ABANDONED (WRITE
        # POINT 4).  "Park after turn" asks for the SAME parked end state --
        # ``_park_event`` set, registered detached, status "detached",
        # revivable only by an operator resume -- but DEFERRED to the moment
        # the turn concludes, and it never touches ``_turn_cancel``, so the
        # turn runs to its own conclusion and its result is made durable
        # (``_write_exchange_report``).
        #   ``_park_after_turn``     -- the REQUEST: set by
        #       request_park_after_turn(), consumed when it fires, and cleared
        #       by resume()/kill() so a superseded request can never park a
        #       later, unrelated turn.
        #   ``_parked_keeping_turn`` -- the FACT that the park in force was
        #       entered this way, so run()'s park branch reports the FINISHED
        #       job as 'completed' instead of 'paused'.
        self._park_after_turn: bool = False
        self._parked_keeping_turn: bool = False
        # MONOTONIC IN-PROCESS CONTROL SEQUENCE.  Bumped by every control write
        # (``pause()`` / ``resume()`` / ``detach()``) immediately BEFORE it
        # writes, and stamped into that command's payload.  ``_poll_command``
        # re-checks it after the claim and BEFORE it acts, so a claimed command
        # can never act on state that moved after it was claimed: the claim and
        # the dispatch are not atomic, and a control write landing in that
        # window is YOUNGER than the command being dispatched.
        self._control_seq: int = 0
        self._control_seq_lock = threading.Lock()
        # Digest of the last ``command.json`` payload that was deliberately NOT
        # acted on (an unknown action).  Lets _poll_command ignore a stray
        # command file without unlinking it -- an unlink there would race with
        # an operator writing the next real command.

    # ── public API called from the tool thread ─────────────────────

    @property
    def event_bus(self):
        """Return the per-worker EventBus instance."""
        return self._event_bus

    @property
    def owner_identity(self) -> str:
        """Owner identity stamped on containers this worker creates.

        Format: ``<session_id or 'unknown'>:<worker_name>`` — the single
        source of truth used BOTH when stamping the ``thoughtmachine.worker``
        docker label (via the worker-name context var in ``_run_tool_loop``)
        and when comparing labels at teardown
        (``_is_worker_owned_container``).
        """
        return f"{self.session_id or 'unknown'}:{self.worker_name}"

    @property
    def instance_label(self) -> str:
        """Return this instance's display label (``name`` or ``name#iid``)."""
        return _WorkerRegistry.instance_label(self.worker_name, self.instance_id)

    @property
    def max_context_tokens(self) -> Optional[int]:
        """Return this worker's context budget in tokens, or ``None``.

        The budget is the ``token_limit`` the worker inherited from the
        parent config (a worker never resolves a model window of its own).
        ``None`` means no budget was declared, so the real limit is UNKNOWN
        -- and unknown is reported as ``None`` rather than as a guessed
        number that a reader would take for a fact.

        Returns:
            Maximum context tokens (int) or None when unset.
        """
        value = (self._agent_config_dict or {}).get("token_limit")
        return value if value else None

    def get_current_context_tokens(self) -> int:
        """
        Return the current conversation's token count.

        Prefers the authoritative value from ``StateBridge.context_length``
        (updated by ``EventProcessor`` from ``token_update`` events). Falls
        back to the legacy ``_cached_context_tokens`` (still written by the
        summarization-detection code), then estimation via
        ``WorkerContext.estimated_context_tokens()``.

        Returns:
            Token count (int).
        """
        if self._state_bridge is not None and self._state_bridge.context_length > 0:
            return self._state_bridge.context_length
        if self._cached_context_tokens is not None:
            return self._cached_context_tokens
        if self._worker_ctx is not None:
            return self._worker_ctx.estimated_context_tokens()
        return 0

    def _budget_check(self) -> Optional[Dict[str, str]]:
        """Return a fail-closed error payload when a per-worker budget is exceeded.

        Checks the runtime budget first (monotonic elapsed time vs
        ``_max_runtime_s``), then the current CONTEXT LENGTH vs
        ``_max_token_usage`` (a context-size cap wearing a legacy name -- it
        is not cumulative spend). Returns ``None`` while both budgets are
        within limits (or unset). Never raises.
        """
        if self._max_runtime_s is not None:
            if time.monotonic() - self._budget_started_at > self._max_runtime_s:
                return {
                    "error": f"Worker runtime budget exceeded ({self._max_runtime_s}s)",
                    "reason": "runtime_budget",
                }
        if self._max_token_usage is not None:
            current = self.get_current_context_tokens()
            if current > self._max_token_usage:
                return {
                    "error": f"Worker token budget exceeded ({current} > {self._max_token_usage})",
                    "reason": "token_budget",
                }
        return None

    @staticmethod
    def _drain_queue(q: queue.Queue) -> None:
        """Discard everything currently queued on ``q`` (get_nowait to empty)."""
        while True:
            try:
                q.get_nowait()
            except queue.Empty:
                break

    def _drain_output_queue(self) -> None:
        """Discard any stale replies currently sitting in the output queue.

        A reply produced for a previous (timed-out or superseded) query must
        never satisfy a later send_query call — drain before enqueueing and
        again on timeout so late replies cannot leak into the next call.
        """
        self._drain_queue(self._output_queue)

    def _emit_reply(self, payload: str, nowait: bool = False) -> None:
        """Route a reply to the current caller's private reply queue when one
        is set (legacy send_query correlation), else to the shared output
        queue (plain-string producers: WLM handler, spawn auto-query).
        """
        target = (
            self._current_reply_queue
            if self._current_reply_queue is not None
            else self._output_queue
        )
        if nowait:
            target.put_nowait(payload)
        else:
            target.put(payload)

    def _reply_matches_query(self, response: str, query_id: str) -> bool:
        """Return True when a queue item is the envelope for ``query_id``.

        Envelopes produced by the run() loop carry a ``query_id`` key; plain
        strings (error payloads, legacy replies) and envelopes without a
        matching id cannot satisfy a correlated send_query call.
        """
        try:
            payload = json.loads(response)
        except (json.JSONDecodeError, TypeError):
            return False
        if not isinstance(payload, dict) or "query_id" not in payload:
            return False
        return payload["query_id"] == query_id

    def _wait_interrupt_reason(self) -> Optional[str]:
        """``reason`` when the CALLER's turn was stopped/paused/cancelled, else ``None``.

        Read from the bindings of the thread that is blocked in ``send_query``
        (the turn-running thread the controller/agent binds), exactly as
        ``Sleep.execute`` and ``Worker._join_cancel_check`` do:

          * **stop** (``tools.cancellation.active_stop_event``): the kill switch
            the session bus binds to the turn-running thread.  Checked FIRST,
            the same precedence as ``signal_bus.wait`` and the host port: a stop
            preempts everything, so it is reported as ``stop`` even when a pause
            or a turn cancel is also set.
          * **pause** (``tools.cancellation.pause_requested``): the SHARED event
            the controller owns.  It is the only pause signal that can cross
            into a thread blocked inside a tool, which is why the controller
            binds it to the turn-running thread for the turn.
          * **turn cancel**: the turn token (``detach()``/``kill()``/a
            cross-process 'stop').  Only a BOUND token counts, so an unbound
            thread keeps the legacy full-deadline wait -- a leftover fallback
            interrupt must never abort an unrelated wait.

        Stop is checked first, then pause: pause is a request to wind down, not
        a cancel, and the reasons are distinguished by ``reason`` (see
        ``Sleep``).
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

    def _interrupted_reply(self, query_id: str, reason: str, started: float) -> str:
        """The envelope ``send_query`` returns when its WAIT is interrupted.

        A JSON string, like every reply that method returns, using the same
        interruption vocabulary as ``join``/``sleep`` (``status='interrupted'``,
        ``interrupted=True``, ``reason``).  Only the WAIT is over: the worker may
        still be running the query, so the envelope says so rather than
        implying the turn completed.
        """
        return json.dumps({
            "status": "interrupted",
            "interrupted": True,
            "reason": reason,
            "query_id": query_id,
            "worker_name": self.worker_name,
            "elapsed_seconds": round(time.monotonic() - started, 1),
            "note": (
                "Wait interrupted; the query was NOT cancelled and the worker "
                "may still be running it."
            ),
        }, default=str)

    def send_query(self, query: str, timeout: float = 120.0) -> str:
        """Send a query to this worker and block for a response.

        The wait is interruptible: when the CALLING thread's stop event, pause
        event or turn-cancel token is set, it returns an ``interrupted``
        envelope within ``QUERY_WAIT_SLICE_SECONDS`` instead of blocking out
        ``timeout``.  Only the wait ends -- the query itself is not cancelled.
        """
        # Implicit UNPAUSE: a new query IS the resume.
        #
        # Pause is a wind-down, not a latch -- so a query arriving on a
        # pause-restricted worker must find it RUNNING again *before* the turn
        # is dispatched, otherwise the model is nudged to conclude a turn it
        # has only just been asked to start.  A worker has no controller in its
        # object graph (no pause_event to poke): the signals are this thread's
        # own agent state plus the two park flags.
        #
        # The release is OWNER-SCOPED -- Agent.leave_reading_mode('pause') ->
        # AgentState.clear_restriction('pause') -- so a 'token'/'timeout'/'turn'
        # restriction owned by the agent's monitors survives untouched:
        # clearing it here would let an operator escape a context-window
        # restriction just by asking another question.  The park flags move to
        # the running position ONLY on this path; an ordinary query leaves them
        # exactly as it found them.
        # The ONE exception to "a new query is the resume" is an
        # OPERATOR-OWNED pause (``_manual_only_pause``): only an explicit
        # resume() releases that, so the block below holds instead.
        _qp_agent = getattr(self, "_agent", None)
        _qp_state = getattr(_qp_agent, "state", None)
        if _qp_state is not None and getattr(_qp_state, "restriction_reason", None) == "pause":
            if getattr(self, "_manual_only_pause", False):
                log("INFO", "tools.worker",
                    f"[CONTROL_PLANE_PAUSE_HOLD] event=implicit_unpause_held "
                    f"reason=manual_only worker={self.worker_name} "
                    f"session_id={self.session_id}")
            else:
                try:
                    _qp_agent.leave_reading_mode("pause")
                except Exception as exc:
                    log("WARNING", "tools.worker",
                        f"Implicit unpause failed for worker '{self.worker_name}': {exc}")
                self._pause_event.clear()
                self._resume_event.set()
                log("INFO", "tools.worker",
                    f"[CONTROL_PLANE_PAUSE_RELEASED] event=implicit_unpause "
                    f"reason=new_query worker={self.worker_name} "
                    f"session_id={self.session_id}")
        # Workspace Lifecycle Manager fast path (feature-flagged, default off)
        try:
            used, reply = self._process_query_via_wlm(query, timeout=timeout)
        except TimeoutError:
            self._publish_global_event(EventType.WORKER_TIMEOUT, {
                "status": self.status,
                "reason": "query_timeout",
                "timeout_seconds": timeout,
                "last_heartbeat": self.last_heartbeat,
                **({"query_id": self._current_query_id}
                   if self._current_query_id is not None else {}),
            })
            raise
        if used:
            return reply
        # Correlate this call with a fresh query id and drain any stale
        # replies left over from a previous timed-out query, so a late reply
        # can never satisfy this (or the next) call. The worker run() loop
        # dequeues the (query_id, query) tuple and echoes the id back in the
        # envelope it produces.
        self._drain_output_queue()
        query_id = uuid.uuid4().hex
        # Each call gets its own private reply queue, carried to the run()
        # loop inside the input item. The worker routes its envelope to this
        # queue, so two concurrent send_query callers can never steal each
        # other's replies (the shared _output_queue is only a fallback for
        # plain-string producers). The correlation check below is kept as
        # defense in depth.
        reply_q: queue.Queue = queue.Queue()
        self._input_queue.put((query_id, query, reply_q))
        started = time.monotonic()
        deadline = started + timeout
        while True:
            remaining = deadline - time.monotonic()
            # One SLICE at a time.  A reply still arrives on the private
            # queue, but the wait never blocks longer than
            # QUERY_WAIT_SLICE_SECONDS without re-reading the caller's
            # pause/cancel signals, so an interruption lands within one slice
            # instead of at the deadline.
            slice_timeout = min(QUERY_WAIT_SLICE_SECONDS, remaining)
            try:
                response = reply_q.get(
                    timeout=slice_timeout if slice_timeout > 0 else 0
                )
            except queue.Empty:
                # Interruption BEFORE the deadline: a pause (or a turn cancel)
                # raised while this call is blocked is a request to wind the
                # wait down, not a timeout.  Reporting it as "timeout" is what
                # kept the pause invisible for minutes (audit D16) -- so this
                # check deliberately precedes the deadline check.
                interrupt_reason = self._wait_interrupt_reason()
                if interrupt_reason is not None:
                    return self._interrupted_reply(query_id, interrupt_reason, started)
                if time.monotonic() < deadline:
                    # Slice elapsed, deadline not reached: keep waiting for our
                    # own envelope.
                    continue
                # Drain our private queue AND the shared fallback queue so a
                # late reply (on either channel) cannot leak into the next
                # call. Our queue is dropped anyway (local to this call), but
                # the drain keeps the invariant explicit.
                self._drain_queue(reply_q)
                self._drain_output_queue()
                # Fallback: read heartbeat from status.json if in-memory is None
                hb = self.last_heartbeat
                if hb is None:
                    try:
                        status_path = self._worker_dir / "status.json"
                        if status_path.exists():
                            data = json.loads(status_path.read_text(encoding="utf-8"))
                            hb = data.get("last_heartbeat")
                    except (OSError, json.JSONDecodeError):
                        pass
                if hb:
                    try:
                        hb_dt = datetime.fromisoformat(hb)
                        age = (datetime.now(timezone.utc) - hb_dt).total_seconds()
                        detail = f" (last heartbeat {age:.0f}s ago)"
                    except (ValueError, TypeError):
                        detail = f" (last heartbeat: {hb})"
                else:
                    detail = ""
                self._publish_global_event(EventType.WORKER_TIMEOUT, {
                    "status": self.status,
                    "reason": "query_timeout",
                    "timeout_seconds": timeout,
                    "last_heartbeat": self.last_heartbeat,
                    **({"query_id": self._current_query_id}
                       if self._current_query_id is not None else {}),
                })
                raise TimeoutError(
                    f"Worker '{self.worker_name}' did not respond within {timeout}s{detail}"
                )
            if self._reply_matches_query(response, query_id):
                return response
            # Non-matching item: a stale envelope or another caller's reply.
            # Discard it and keep waiting for our own envelope.
            continue

    # ------------------------------------------------------------------
    # Workspace Lifecycle Manager wiring (feature-flagged, default off).
    # When enabled, send_query delegates to the supervisor; the legacy
    # queue-based path above remains byte-for-byte untouched and is used
    # whenever the flag is off or the supervisor is unavailable.
    # ------------------------------------------------------------------

    def _get_wlm(self):
        """Return the lazily-created WorkerSupervisor, or None when disabled."""
        existing = getattr(self, "_wlm", None)
        if existing is not None:
            return existing
        if not self._wlm_flag_enabled():
            return None
        from infra.workspace_lifecycle_manager import WorkerSupervisor, HARD_TIMEOUT

        supervisor = WorkerSupervisor(
            worker_id=self.worker_name,
            container_manager=getattr(self, "_container_manager", None),
            resource_container_manager=None,
            feature_flag_check=lambda: True,
            session_id=self.session_id,
            permissions_provider=lambda: self._session_permissions,
            max_container_count=getattr(
                self, "_max_container_count", WORKER_DEFAULT_MAX_CONTAINERS
            ),
        )

        def _wlm_handler(query, query_id):
            """Bridge the supervisor to the worker's existing run() loop."""
            self._input_queue.put(query)
            try:
                reply = self._output_queue.get(timeout=HARD_TIMEOUT)
            except queue.Empty:
                reply = json.dumps({"error": "Worker did not respond in time."})
            supervisor._publish_reply(query_id, reply)

        supervisor.query_handler = _wlm_handler
        # Share the worker's default-on execution tracker so the supervisor's
        # terminate/clear transitions see the same executions _run_tool_loop
        # registered (one tracker per worker, flag on or off). Guarded with
        # getattr for duck-typed fakes that lack the attribute (wiring tests).
        _tracker = getattr(self, "_execution_tracker", None)
        if _tracker is not None:
            supervisor.execution_tracker = _tracker
        self._wlm = supervisor
        log("INFO", "tools.worker",
            f"Workspace Lifecycle Manager enabled for worker '{self.worker_name}'")
        return supervisor

    def _wlm_flag_enabled(self) -> bool:
        """True when the workspace lifecycle manager feature flag is set.

        The flag is read from (in priority order):
        1. top-level ``use_workspace_lifecycle_manager`` in the injected
           agent-config dict (production plumbing: SessionConfig →
           AgentConfig → ToolExecutor → Worker tool),
        2. the legacy nested ``session_config`` dict (tests / live smoke),
        3. the worker definition.
        """
        acfg = self._agent_config_dict or {}
        if acfg.get("use_workspace_lifecycle_manager"):
            return True
        cfg = acfg.get("session_config")
        if isinstance(cfg, dict) and cfg.get("use_workspace_lifecycle_manager"):
            return True
        return bool((self.definition or {}).get("use_workspace_lifecycle_manager", False))

    def _process_query_via_wlm(self, query: str, timeout=None):
        """Route a query through the supervisor when enabled.

        Returns (used, reply): used=False means the caller should fall back
        to the legacy queue-based path.

        The supervisor's reply wait runs on THIS thread -- the thread running
        the turn -- so the turn's STOP kill switch is read here, ONCE, at
        entry and handed to the wait: a Stop press ends the wait within one
        slice instead of sitting behind the whole query timeout.  What the
        caller then gets is the SAME interrupted envelope the legacy path
        returns (only the WAIT ended; the query was NOT cancelled).
        """
        supervisor = self._get_wlm()
        if supervisor is None:
            return (False, None)
        from infra.workspace_lifecycle_manager import QueryWaitStopped

        started = time.monotonic()
        try:
            return (True, supervisor.process_query(
                query, timeout=timeout, stop_event=active_stop_event()
            ))
        except QueryWaitStopped:
            return (True, self._interrupted_reply(
                supervisor.current_query_id or "", "stop", started
            ))

    def stop(self) -> None:
        """Detach the worker: park it without terminating it (PHASE 2.1a).

        ``stop`` is an alias for :meth:`detach`.  Termination is
        :meth:`kill`.
        """
        self.detach()

    def detach(self) -> None:
        """Park the worker without terminating it.

        The run loop is unblocked and parks in the detached state, so the
        worker stops pulling queries — but the thread, its containers and its
        registry entry all survive. Only an operator ``resume`` revives it: a
        query submitted while the worker is detached is QUEUED (see
        ``enqueue_query``), never a resume. Context is persisted and the
        worker is registered as detached so the stale-container sweep skips it
        until the detached TTL expires.
        """
        # Synchronous lifecycle transition: 'detaching' must be observable
        # before the run loop acknowledges the park.
        self.status = "detaching"
        self._write_status_file()
        self._detach_requested = True
        self._detached_at = time.time()
        # The PARK signal, NOT the pause level: a detached worker was never
        # paused by the user and must never report as user-paused.
        self._park_event.set()
        self._resume_event.clear()
        # Graceful stop CANCELS the in-flight turn (a long-blocking tool must
        # return instead of holding the park back) -- this is the "Stop now"
        # signal, NOT termination: _stop_event stays clear so the worker can be
        # resumed later.
        self._turn_cancel.set()
        # Persist the context: a detached worker is expected to be revived
        # later, possibly by another process.
        try:
            self._save_context()
        except Exception as exc:
            log("WARNING", "tools.worker",
                f"Context save failed while detaching worker '{self.worker_name}': {exc}")
        # PHASE 2.1a ORDERING INVARIANT: the container manager must already
        # know this worker is detached BEFORE ``status`` reports "detached", so
        # no reader (the REST status poll, the PeriodicStaleCheck sweep) can
        # ever observe a detached worker whose containers are still reapable.
        # ``_set_detached_registration`` never raises and resolves
        # ``owner_identity`` itself (:1551-1572), so hoisting it here cannot
        # introduce a new early return or an exception path.
        self._set_detached_registration(True)
        self.status = "detached"
        self._write_status_file()
        self._publish_global_event(EventType.WORKER_STOPPING, {"status": "detached", "reason": "detach_requested"})
        # Write a STOP command for cross-process signalling.  Fenced: an
        # unfenced payload is UNADDRESSED, and the consumer quarantines
        # anything it cannot prove was meant for this incarnation, so the
        # fence is what makes this signal deliverable at all.  Best effort --
        # ``write_command`` reports failure through its return value and never
        # raises, so a failed write cannot change the control flow of a detach.
        # Bump BEFORE the write, so this stop is stamped strictly older than
        # anything a LATER control write commits.
        control_seq = self._next_control_seq()
        write_command(
            self._worker_dir, "stop", self._fence(), control_seq=control_seq
        )
        # Unblock the input queue wait so the park flags are re-read.
        self._input_queue.put(_PARK_SENTINEL)

    def request_cooperative_stop(self, reason: str = _COOPERATIVE_STOP_REASON) -> bool:
        """Ask this worker to WIND DOWN: session STOP, cooperative not abrupt.

        This is the THIRD stop, and it is a different contract from the other
        two:

        * ``kill()`` is the operator's TERMINATING abort -- status ``killed``,
          the turn's work is dropped without ceremony;
        * ``stop()``/``detach()`` is the recoverable PARK -- status
          ``detached``, the thread and its containers survive so a successor
          can replay the turn;
        * this one is the SESSION's own stop: finish the event the worker is
          on, abandon the rest of the turn, and EXIT -- status ``stopped``.

        Cooperative is the whole point.  It raises the stop latch the loop
        already honours at the event boundary (``_run_tool_loop`` checks
        ``_stop_event`` per event, so the tool in flight finishes and the next
        one never starts) and lets ``run()`` fall out of its main loop
        normally, which means the ``finally`` teardown -- including
        ``_cleanup_worker_containers()`` -- still runs.  Nothing is killed and
        nothing is detached.

        ``reason`` is carried into ``status.json``, the published
        ``worker_stopping`` event and the journal entry terminalizing the
        abandoned turn's job.

        Returns ``True`` when the request was accepted, ``False`` when the
        worker is already past caring (``killed``/``stopped``).  Idempotent: a
        second call on a stopping worker re-stamps the same intent and returns
        ``True`` again, so a repeated session STOP cannot fail on an already
        winding-down worker.
        """
        if self.status in ("killed", "stopped"):
            return False
        self._cooperative_stop_requested = True
        self._cooperative_stop_reason = reason
        self.status = "stopping"
        self._write_status_file()
        self._publish_global_event(
            EventType.WORKER_STOPPING, {"status": "stopping", "reason": reason}
        )
        # The turn in flight is cancelled, the loop's event boundary observes
        # the stop latch, and the input-queue wait wakes to re-read it.
        self._turn_cancel.set()
        self._stop_event.set()
        self._input_queue.put(_PARK_SENTINEL)
        return True

    def request_park_after_turn(self) -> bool:
        """Ask the worker to PARK once the turn in flight concludes ("Call Back").

        Returns ``True`` when the request was accepted and ``False`` when it was
        refused -- a KILLED worker cannot be parked later (the same predicate
        :meth:`resume` refuses on), so nothing is changed.

        What it deliberately does NOT do is the point of the whole mode: it
        sets no park level and no turn-cancel token, so the turn that is
        running keeps running to its own conclusion.  :meth:`detach` parks
        IMMEDIATELY and sets ``_turn_cancel`` (which abandons that turn); this
        is the keep-running spelling of the SAME parked end state, taken by
        :meth:`_enter_park_after_turn` when the turn is over.
        """
        if self._stop_event.is_set() or self.status == "killed":
            log("WARNING", "tools.worker",
                f"Refusing park-after-turn for worker '{self.worker_name}': "
                f"worker has been killed (status={self.status})")
            return False
        self._park_after_turn = True
        log("INFO", "tools.worker",
            f"[CONTROL_PLANE_PARK_AFTER_TURN] event=requested "
            f"worker={self.worker_name} session_id={self.session_id} "
            f"query_id={self._current_query_id}")
        return True

    def _enter_park_after_turn(self, reply: Optional[str] = None) -> None:
        """Park the worker now that its turn has CONCLUDED ("Call Back").

        Called from :meth:`run` the moment ``_run_tool_loop`` returns, i.e.
        after the turn produced its OWN result.  The end state is detach()'s --
        ``_park_event`` set, detached registration on, status ``"detached"``,
        revivable only by an operator resume, containers preserved by the stale
        sweep -- with ONE deliberate difference: nothing here touches
        ``_turn_cancel``.  detach() sets it because a long-blocking tool must
        return instead of holding the park back; this path has no turn left to
        cancel, and setting the token would make a finished turn
        indistinguishable from an abandoned one and leak into the next turn.
        """
        self._park_after_turn = False
        self._parked_keeping_turn = True
        self._detach_requested = True
        self._detached_at = time.time()
        # The PARK signal only -- never the pause level and never the
        # interrupt (see the flag block in __init__).
        self._park_event.set()
        self._resume_event.clear()
        # ORDERING INVARIANT (identical to detach()): the container manager
        # must already know this worker is detached BEFORE ``status`` reports
        # "detached", so no reader can observe a detached worker whose
        # containers are still reapable.
        self._set_detached_registration(True)
        self.status = "detached"
        self._write_status_file()
        self._publish_global_event(
            EventType.WORKER_STOPPING,
            {"status": "detached", "reason": "park_after_turn"},
        )
        try:
            self._save_context()
        except Exception as exc:
            log("WARNING", "tools.worker",
                f"Context save failed while parking worker '{self.worker_name}' "
                f"after its turn: {exc}")
        # DURABLE RESULT: the job registry that would carry this job lives in
        # this process's memory, and a parked worker OUTLIVES its caller's
        # turn -- so the report on disk is the only trace left.
        self._write_exchange_report(
            terminal_status="detached",
            content=reply,
            reason="park_after_turn",
            turn_concluded=True,
        )
        log("INFO", "tools.worker",
            f"[CONTROL_PLANE_PARK_AFTER_TURN] event=applied "
            f"worker={self.worker_name} session_id={self.session_id} "
            f"query_id={self._current_query_id} "
            f"turn_cancel_clear={not self._turn_cancel.is_set()}")

    def _write_exchange_report(
        self,
        *,
        terminal_status: str,
        content: Optional[str] = None,
        reason: Optional[str] = None,
        turn_concluded: bool = False,
    ) -> Optional[Path]:
        """Write the durable job report to ``<workspace>/.thoughtmachine/exchange/<job_id>.md``.

        Front-matter names the job (``job_id`` is the ``submit_query`` job
        handle, i.e. this worker's query id), the worker, the workspace, the
        session, the terminal status and why; the body is the turn's own
        result when there is one.  A killed job is labelled ``killed`` -- a
        reader must never mistake termination for a clean park.

        ATOMIC by construction: the payload is written to a temp file IN THE
        SAME DIRECTORY (so ``os.replace`` is a same-filesystem rename, never a
        copy), fsync'd, and only then replaced onto the final name -- a reader
        never sees a half-written report, and a crash leaves either the old
        file or the complete new one.

        Never raises: a report failure must not turn a park or a kill into an
        exception.  ``None`` is returned when nothing was written.
        """
        try:
            exchange_dir = Path(self.workspace_dir) / ".thoughtmachine" / "exchange"
            exchange_dir.mkdir(parents=True, exist_ok=True)
            job_id = str(
                self._current_query_id
                or f"{self.worker_name}-{int(time.time())}"
            )
            target = exchange_dir / f"{job_id}.md"
            result = content if isinstance(content, str) and content.strip() else (
                "_No result: the turn did not conclude before this worker was "
                "terminated._"
            )
            front_matter = [
                "---",
                f"job_id: {json.dumps(job_id)}",
                f"worker_name: {json.dumps(str(self.worker_name))}",
                f"instance_id: {json.dumps(getattr(self, 'instance_id', None))}",
                f"workspace_id: {json.dumps(getattr(self, 'workspace_id', None))}",
                f"session_id: {json.dumps(str(self.session_id or ''))}",
                f"status: {json.dumps(terminal_status)}",
                f"reason: {json.dumps(reason or '')}",
                f"turn_concluded: {'true' if turn_concluded else 'false'}",
                f"created_at: {json.dumps(datetime.now(timezone.utc).isoformat())}",
                "---",
            ]
            payload = "\n".join(front_matter) + "\n\n" + result.rstrip() + "\n"
            handle_fd, tmp_name = tempfile.mkstemp(
                dir=str(exchange_dir), prefix=f".{job_id}.", suffix=".md.tmp"
            )
            try:
                with os.fdopen(handle_fd, "w", encoding="utf-8") as handle:
                    handle.write(payload)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp_name, target)
            except BaseException:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
            return target
        except Exception as exc:  # noqa: BLE001 - a report never breaks a park
            log("WARNING", "tools.worker",
                f"Exchange report write failed for worker '{self.worker_name}' "
                f"job {self._current_query_id!r}: {exc}")
            return None

    def kill(self, *, journal_reason: Optional[str] = None) -> None:
        """Terminate the worker: signal the run loop to exit and reclaim it.

        PHASE 2.1a: this is the ONLY termination path — ``stop`` detaches.

        S7b-3 (Option K): *journal_reason* opts this kill IN to the inflight
        journal.  It is keyword-only and defaulted to ``None`` on purpose — a
        plain ``kill()`` keeps its exact previous behaviour (no journal read,
        no journal write), which is what a crash-shaped / best-effort kill and
        every existing call site want.  A caller that KNOWS the kill is
        deliberate (a manager stop, a reset) passes a reason, and the turn on
        disk becomes: record ``cancelled`` + job ``stopped``, both carrying
        that reason.

        The bookkeeping is guarded and runs FIRST, before the duties below,
        but never GATES them: a journal failure may not stop a worker from
        dying.
        """
        # Publish order (lifecycle invariant): a terminal status must never be
        # observable before the latch it implies.  An observer that reads
        # ``status == "killed"`` must be able to conclude the stop event is
        # already set, so the latch is set FIRST and the status second.
        self._stop_event.set()
        self.status = "killed"
        self._write_status_file()
        if journal_reason is not None:
            # S7b-3 (Option K): a DELIBERATE kill records itself as terminal
            # bookkeeping before the worker goes away — the record is flipped
            # to ``cancelled`` (never to be resurrected, and the one live-
            # looking status a successor's ordinary write may displace) and the
            # job this turn belonged to is terminalized ``stopped`` with the
            # same reason in its envelope, so one grep finds both halves.  The
            # content is deliberately empty: the loop's own reply envelope
            # (written by run()) carries the human-facing message.
            self._journal_cancel(reason=journal_reason)
            self._journal_interrupt_job("", status="stopped", reason=journal_reason)
        wlm = getattr(self, "_wlm", None)
        if self._wlm_flag_enabled() and wlm is not None:
            try:
                wlm.stop()
            except Exception as exc:
                log("WARNING", "tools.worker",
                    f"WLM stop delegation failed for worker '{self.worker_name}': {exc}")
        # Default-on execution tracking: terminate any in-flight blocking tool
        # call so the run loop can observe the stop event and exit. In flag-on
        # mode wlm.stop() already terminated through the SHARED tracker, so
        # this is an idempotent no-op there; in flag-off mode it is the only
        # path that unblocks a stuck tool call.
        self._terminate_tracked_executions()
        self._publish_global_event(EventType.WORKER_STOPPING, {"status": "killed", "reason": "kill_requested"})
        # PHASE 2.1b: a killed worker never drains its queue, so every query
        # queued for it is rejected (runtime channel + audit log) instead of
        # being silently dropped or started on a dead instance.
        self.reject_queued_queries("killed")
        # The stop latch is already published above, before the status write:
        # ``Event.set()`` is idempotent and nothing in this class clears this
        # latch, so the late call that used to sit here was a pure no-op and
        # the earliest publication is the authoritative one.
        # Cancel THIS worker's in-flight turn so a long-blocking tool (e.g.
        # ``sleep``) returns instead of waiting out the full block.  This is a
        # per-worker token, not a process-global interrupt: killing this worker
        # must never cancel another worker's tool call.
        self._turn_cancel.set()
        # A killed worker is never revived: clear the detach markers so the
        # detached TTL sweep cannot revisit it, and lift the detached
        # registration so stale-container reaping resumes.
        self._detach_requested = False
        self._detached_at = None
        self._set_detached_registration(False)
        # ── "Call Back" bookkeeping: a KILL WINS ──
        # A kill beats a pending OR an already-entered keep-running park: no
        # turn will conclude now, so the durable report says 'killed' (never
        # 'detached') and both flags die with the request.
        if self._park_after_turn or self._parked_keeping_turn:
            self._park_after_turn = False
            self._parked_keeping_turn = False
            self._write_exchange_report(
                terminal_status="killed",
                reason=journal_reason or "kill_requested",
                turn_concluded=False,
            )
        # Unblock the input queue wait
        self._input_queue.put(None)

    def _set_detached_registration(self, detached: bool) -> None:
        """Register/unregister this worker as detached in the container manager.

        The stale-container sweep consults this so a detached worker's
        containers are not reaped while it waits to be resumed.  Never raises.
        """
        try:
            identity = self.owner_identity
        except Exception:
            return
        try:
            from infra.container_manager import (
                register_detached_worker,
                unregister_detached_worker,
            )
            if detached:
                register_detached_worker(identity)
            else:
                unregister_detached_worker(identity)
        except Exception as exc:
            log("WARNING", "tools.worker",
                f"Detached registration update failed for worker '{self.worker_name}': {exc}")

    def _terminate_tracked_executions(self) -> None:
        """Terminate in-flight executions in the default-on tracker.

        In flag-on mode the supervisor terminates through the SAME tracker (see
        _get_wlm), so this is a safe no-op there; in flag-off mode it terminates
        a blocking tool call so the thread can observe the stop event and exit.

        A child the tracker REFUSES to reap (``WorkerHandleError``) does not
        abort the stop -- the thread still has to die so the run loop can exit.
        It is instead recorded (``self.unreaped_children`` plus the process-wide
        ``_UNREAPED_CHILDREN`` ledger) and logged at ERROR, so the missing reap
        surfaces at shutdown instead of vanishing. Any OTHER exception is a bug,
        not a handle refusal, and propagates.
        """
        try:
            self._execution_tracker.terminate_all(
                self.worker_name,
                getattr(self, "_container_manager", None),
                None,
                session_id=self.session_id,
            )
        except WorkerHandleError as exc:
            leftovers = list(getattr(exc, "unreaped_executions", []) or [])
            self.unreaped_children = [
                {"worker": self.worker_name, **item} for item in leftovers
            ]
            _UNREAPED_CHILDREN.extend(self.unreaped_children)
            log("ERROR", "tools.worker",
                f"UNABLE TO REAP child(ren) of worker '{self.worker_name}': {exc}; "
                f"unreaped={self.unreaped_children!r}")

    def _holding_park(self) -> bool:
        """True while the run loop must HOLD the slot -- a LEVEL, not an edge.

        The OR of the two independent ways a worker can be asked to stop
        pulling work, and the ONLY reader the hold loops and
        ``_reassert_parked_status`` may use:

        * ``_pause_event`` SET -- the USER paused it (cooperative: the turn in
          flight winds down, ``_turn_cancel`` stays clear);
        * ``_park_event``  SET -- an INTERNAL park (detach()/stop()), which is
          already interrupting the turn through ``_turn_cancel``.

        Both signals stay single-owner and single-polarity; this helper is the
        one place that composes them, so no caller has to guess which flag a
        given status corresponds to.
        """
        return self._pause_event.is_set() or self._park_event.is_set()

    def pause(self, *, manual_only: bool = False) -> bool:
        """Signal the worker to pause after completing its current task.

        ``manual_only`` marks the pause OPERATOR-OWNED: only an explicit
        :meth:`resume` releases it, not a later query.  The default (``False``)
        keeps every existing caller unchanged -- a proxied / join-target pause
        in particular must stay auto-resumable.

        Returns ``True`` when this live instance took the pause and ``False``
        when it REFUSED it -- the mirror of :meth:`resume`, and the verdict the
        REST route reports instead of claiming an "accepted" pause that no
        instance will honour.  A refusal (death already latched) touches NO
        state: reviving a killed worker into a park would leave a parked corpse
        that a later resume could no longer revive either.

        POLARITY INVARIANT (this is the pause primitive every other layer must
        match): ``_pause_event`` SET == PAUSED, CLEARED == running.  The same
        polarity as ``AgentController.pause_event``
        (``tools/cancellation.bind_pause_event``) and as
        ``web_ui.backend.bridge.Bridge._paused_event``.  Nothing in this module
        may invert it.  This method owns the USER PAUSE signal and touches
        NEITHER of the other two: it never sets ``_park_event`` (PARK, owned by
        detach()) and never sets ``_turn_cancel`` (INTERRUPT) -- a pause is
        cooperative, a park is not.  ``_holding_park()`` is what makes the run
        loop hold for both.
        """
        if self._stop_event.is_set() or self.status in ("killed", "stopped"):
            log("WARNING", "tools.worker",
                f"Refusing to pause worker '{self.worker_name}': worker is no longer "
                f"live (status={self.status})")
            # EXPLICIT ids: this refusal is recorded ABOVE the scope below, so
            # the ambient scope is whatever the CALLER opened -- nothing, on a
            # thread that opened none, and the line was then dropped fail-closed
            # for want of a workspace_id.
            record("worker_pause", target=self.worker_name, outcome="refused",
                   workspace_id=getattr(self, 'workspace_id', None),
                   session_id=getattr(self, 'session_id', None),
                   worker_name=self.worker_name,
                   instance_id=getattr(self, 'instance_id', 1),
                   actor=("operator" if (manual_only or getattr(self, "_manual_only_pause", False))
                         else "system:worker_control"),
                   root=root_here(),
                   extra={"reason": "dead", "status": self.status})
            return False
        was_paused = self._pause_event.is_set()
        _worker_name = self.worker_name
        _session_id = getattr(self, 'session_id', None)
        _instance_id = getattr(self, 'instance_id', 1)
        _actor = ("operator" if (manual_only or getattr(self, "_manual_only_pause", False))
                  else "system:worker_control")
        with scope(workspace_id=getattr(self, 'workspace_id', None),
                   session_id=_session_id, worker_name=_worker_name,
                   instance_id=_instance_id, actor=_actor):
            wlm = getattr(self, "_wlm", None)
            if self._wlm_flag_enabled() and wlm is not None:
                try:
                    wlm.pause()
                except Exception as exc:
                    log("WARNING", "tools.worker",
                        f"WLM pause delegation failed for worker '{self.worker_name}': {exc}")
            self._pause_event.set()
            self._resume_event.clear()
            # Reaching a body that is BLOCKED inside a tool call: the command
            # channel written below is read between events (_poll_command runs on
            # the event loop, the idle loop and the 1s idle wake-up), and a body
            # parked in a long tool emits none of those -- so the file alone is a
            # pause for a worker that is already between turns. A process-mode
            # body has a live control plane beside the query stream (§10), so use
            # it: the child runs its own pause() NOW (park event, reading mode,
            # the tool call in flight) and the supervisor's blocked dispatch stops
            # waiting instead of sitting out its whole budget. Best-effort and
            # additive: thread-mode bodies have no handle here, and a delivery
            # fault must never turn a pause into an exception.
            handle = runtime_dispatch_handle(self)
            if handle is not None:
                request_pause = getattr(handle, "request_pause", None)
                if callable(request_pause):
                    try:
                        request_pause()
                    except Exception as exc:  # noqa: BLE001 - best-effort delivery
                        log("WARNING", "tools.worker",
                            f"runtime pause delivery failed for worker "
                            f"'{self.worker_name}': {exc}")
            # Write a PAUSE command for cross-process signalling (fenced, for the
            # same reason as stop(): an unaddressed payload is quarantined, and a
            # best-effort return value never changes this method's control flow).
            # Bumped immediately before the write -- see _next_control_seq().
            #
            # ORDER IS LOAD-BEARING: this write must happen BEFORE the manual-only
            # latch below becomes visible.  The channel can still hold the
            # "resume" a previous plain-pause cycle wrote, and any _poll_command()
            # that reads it runs the channel "resume" branch ->
            # _release_manual_only_pause(), which clears the latch.  Publishing
            # the pause first means no poll can ever observe a stale resume
            # against a freshly-set latch.
            control_seq = self._next_control_seq()
            write_command(
                self._worker_dir, "pause", self._fence(), control_seq=control_seq
            )
            if manual_only or getattr(self, "_manual_only_pause", False):
                # Recorded here, not at the caller: every reader of the marker (query
                # routing, status files, spawn dedupe) must see an operator pause.
                try:
                    self._manual_only_pause = True
                except Exception:
                    pass
                # ... and recorded SESSION-scoped too, so the latch has a release
                # path that survives this thread object (``_manual_only_pause``
                # alone would otherwise live and die with it).  The attribute test
                # above is load-bearing, not belt-and-braces: ``_action_pause``
                # stamps the marker directly for a thread whose loop is not
                # running, and a caller may have set it before calling pause().
                _record_manual_only_pause(
                    getattr(self, "session_id", None) or _NO_SESSION_KEY,
                    self.worker_name,
                    getattr(self, "instance_id", 1) or 1,
                )
                # THE DURABLE HALF OF THE SAME FACT (F3): the latch above lives
                # and dies with this process, while the record a restart reads
                # is ``status.json``.  ``_write_status_file`` is the ONE producer
                # of that payload and derives ``paused_manually`` from the latch
                # -- so the ORDER is load-bearing: the latch is set FIRST (above),
                # the payload SECOND, and the publish is synchronous, so a restart
                # arriving the instant ``pause()`` returns cannot read a stale
                # "running, not paused" record and resume the worker.
                # The status is derived from the park LEVEL exactly as
                # ``_reassert_parked_status`` derives it (same terminal-status
                # precedence, same detached/paused choice): the run loop's park
                # tick is not guaranteed to run before the process dies, so this
                # call cannot defer to it.
                if self.status not in _TERMINAL_WORKER_STATUSES:
                    self.status = ("detached" if self._detach_requested
                                   else "paused")
                try:
                    self._write_status_file()
                except Exception as exc:
                    # NON-RAISING by contract (a pause must not crash on a
                    # read-only or full filesystem) but never SILENT: a manual
                    # pause that did not reach disk is a pause that a restart
                    # will silently resume, so the failure has to be auditable.
                    # ``logger`` is this module's own logger (:910) and
                    # ``logger.error`` is exactly how ``_write_status_file``
                    # already reports the same defect -- a stale status mirror.
                    logger.error(
                        "F3: MANUAL PAUSE NOT PERSISTED for worker '%s' "
                        "(session=%s, dir=%s): status.json still describes the "
                        "worker as NOT manually paused, so a restart / boot "
                        "sweep may RESUME a worker the operator paused. "
                        "cause: %s: %s",
                        self.worker_name,
                        getattr(self, "session_id", None),
                        self._worker_dir,
                        type(exc).__name__,
                        exc,
                    )
            # Reading mode: a paused worker's agent must stop calling tools and
            # conclude with a Respond, exactly like the main agent's Pause button.
            # Guarded -- _agent is None before spawn and after teardown.
            agent = getattr(self, "_agent", None)
            if agent is not None:
                try:
                    agent.enter_reading_mode("pause")
                except Exception as exc:
                    log("WARNING", "tools.worker",
                        f"enter_reading_mode failed for worker '{self.worker_name}': {exc}")
            # Unblock the input queue wait so it can check the pause event
            self._input_queue.put(_PARK_SENTINEL)
            record("worker_pause", target=_worker_name,
                   outcome="noop" if was_paused else "applied",
                   root=root_here(),
                   extra={"manual_only": bool(manual_only)})
        return True

    def resume(self) -> bool:
        """Resume a paused worker.

        Returns ``False`` — without touching any state — when the worker was
        KILLED (``_stop_event`` set, or status ``"killed"``).  Reviving such a
        thread would resurrect a worker that has already been shut down: it
        would re-enter the main loop with the stop flag set and immediately
        report ``{"status": "killed"}`` to the caller instead of running the
        query.  Callers that need a query to run after a kill must spawn a
        fresh instance instead.

        A DETACHED worker (status ``"detached"``) IS revivable: PHASE 2.1a
        makes ``stop`` a detach, so resume() is the supported way back.
        """
        _worker_name = self.worker_name
        _session_id = getattr(self, 'session_id', None)
        _instance_id = getattr(self, 'instance_id', 1)
        _actor = ("operator" if getattr(self, "_manual_only_pause", False)
                  else "system:worker_control")
        with scope(workspace_id=getattr(self, 'workspace_id', None),
                   session_id=_session_id, worker_name=_worker_name,
                   instance_id=_instance_id, actor=_actor):
            if self._stop_event.is_set() or self.status == "killed":
                log("WARNING", "tools.worker",
                    f"Refusing to resume worker '{self.worker_name}': worker has been "
                    f"killed (status={self.status})")
                record("worker_resume", target=_worker_name,
                       outcome="refused", root=root_here(),
                       extra={"reason": "killed_or_stop_in_flight",
                              "status": self.status})
                return False
            wlm = getattr(self, "_wlm", None)
            if self._wlm_flag_enabled() and wlm is not None:
                try:
                    wlm.resume()
                except Exception as exc:
                    log("WARNING", "tools.worker",
                        f"WLM resume delegation failed for worker '{self.worker_name}': {exc}")
            # Cancel any stale pause command left by pause() while the worker was
            # busy (it would re-pause the worker on the next poll).  This MUST
            # happen before _pause_event.clear(): the pause park loop exits as soon
            # as the event is cleared, so the channel must already be settled
            # before the worker can wake and poll it again.  Symmetric with the
            # stop()/pause() command writes.
            #
            # The old code UNLINKED the live command.json here.  That is now
            # forbidden (the producer must never delete the live path -- it is
            # exactly the read/unlink race), and claim-then-discard would be
            # CONTENT-BLIND deletion: it would just as happily eat a pending
            # 'kill' an operator wrote while this worker was busy.  So the stale
            # pause is cancelled by the channel's own means instead: a fenced
            # 'resume' command, which atomically REPLACES the pause (no window in
            # which the channel is empty) and is idempotent -- the poller's
            # 'resume' branch mirrors this method.  It is also fenced to THIS
            # incarnation, so a leftover one is quarantined, never obeyed, by a
            # future incarnation with a different epoch.
            # Bumped immediately before the write -- see _next_control_seq().
            control_seq = self._next_control_seq()
            write_command(
                self._worker_dir, "resume", self._fence(), control_seq=control_seq
            )
            # BOTH releases are required -- neither is a superset of the other.
            #   * self._pause_event is the LOCAL level (USER PAUSE, from #563):
            #     dropping it would leave the supervisor reporting a paused worker
            #     that is in fact running.
            #   * handle.clear_pause() is the CHILD latch: a body blocked inside a
            #     tool emits no _poll_command tick, so its pause arrived over the
            #     live control plane and the release must travel back that way --
            #     dropping it would leave that child latched and blocked forever.
            # Do not simplify one of these away: each covers half the state.
            self._pause_event.clear()
            # Symmetric with pause(): the child's pause may have arrived over the
            # live control plane (a body blocked in a tool never reads the file
            # above), so the release has to travel the same way or a worker paused
            # mid-tool could never run again. Best-effort, like the pause half.
            handle = runtime_dispatch_handle(self)
            if handle is not None:
                clear_pause = getattr(handle, "clear_pause", None)
                if callable(clear_pause):
                    try:
                        clear_pause()
                    except Exception as exc:  # noqa: BLE001 - best-effort delivery
                        log("WARNING", "tools.worker",
                            f"runtime resume delivery failed for worker "
                            f"'{self.worker_name}': {exc}")
            self._park_event.clear()
            self._resume_event.set()
            # UNIT C: the worker is now actually running again, so the manual-only
            # marker is stale.  Clear it so later queries/spawns do not treat this
            # worker as manually paused (the REST fast-path resume reaches this
            # method directly; the agent-facing ``resume`` action that used to be
            # the only other place clearing the marker no longer exists).
            self._manual_only_pause = False
            # PHASE 2.1a: a resumed worker is no longer detached — clear the
            # detach markers and lift the detached registration.
            self._detach_requested = False
            self._detached_at = None
            self._set_detached_registration(False)
            # "Call Back": a resume RELEASES a pending keep-running park as
            # well.  A request that outlived its turn would park some later,
            # unrelated turn the caller never asked to park.
            self._park_after_turn = False
            self._parked_keeping_turn = False
            # Reading mode: release the 'pause'-owned restriction (owner-scoped, so a
            # 'token'/'timeout'/'turn' restriction survives).  Only reached after the
            # kill guard above, so a refused resume never lifts the restriction.
            agent = getattr(self, "_agent", None)
            if agent is not None:
                try:
                    agent.leave_reading_mode("pause")
                except Exception as exc:
                    log("WARNING", "tools.worker",
                        f"leave_reading_mode failed for worker '{self.worker_name}': {exc}")
            self.status = "ready"
            self._write_status_file()
            record("worker_resume", target=_worker_name,
                   outcome="applied", root=root_here(),
                   extra={"status": self.status})
            return True

    # ── PHASE 2.1b: detached-worker FIFO query queue ──────────────────

    def enqueue_query(self, job_id: str, query: str) -> None:
        """Append a query to this instance's FIFO queue (PHASE 2.1b).

        Appending NEVER sets ``_resume_event``: a detached worker keeps
        parking in its wait loop, so a queued query burns no tokens until
        an operator resumes the worker. The ``job_id`` is mirrored in
        ``_queued_job_ids`` (same order) so the pending set can be
        introspected and rejected as a unit on TTL expiry or kill.

        Callers own job registration; this only appends.
        """
        with self._queued_lock:
            self._queued_job_ids.append(job_id)
        self._input_queue.put((job_id, query, None))

    def pending_query_jobs(self) -> List[str]:
        """Ordered snapshot of the job_ids queued but not yet in flight."""
        with self._queued_lock:
            return list(self._queued_job_ids)

    def _discard_pending_job(self, job_id: Any) -> None:
        """Drop *job_id* from the pending-queue bookkeeping. Never raises."""
        if job_id is None:
            return
        with self._queued_lock:
            try:
                self._queued_job_ids.remove(job_id)
            except ValueError:
                pass

    def withdraw_queued_query(self, job_id: Any) -> None:
        """Remove a still-queued job from BOTH the queue and its bookkeeping.

        Used when a submission cannot be completed after it was enqueued (the
        job registry refused the record), so the query is neither left behind
        as an orphan nor reported as accepted. Surviving entries \u2014 including
        ``None``/park markers \u2014 keep their original order. Never raises.
        """
        if job_id is None:
            return
        try:
            self._discard_pending_job(job_id)
            leftover = []
            try:
                while True:
                    item = self._input_queue.get_nowait()
                    if (
                        isinstance(item, tuple)
                        and len(item) >= 2
                        and item[0] == job_id
                    ):
                        continue
                    leftover.append(item)
            except queue.Empty:
                pass
            for item in leftover:
                self._input_queue.put(item)
        except Exception:  # pragma: no cover - defensive: rollback never raises
            pass

    def reject_queued_queries(
        self,
        reason: str,
        audit_event_type: str = "WORKER_QUEUED_QUERY_REJECTED",
    ) -> List[str]:
        """Reject every queued-but-not-started query (PHASE 2.1b).

        Called when the queue can never be drained: the detached TTL expired
        or the worker is being killed. Each rejected job is terminalised in
        the job registry as ``error``, announced on the global runtime
        channel as a ``worker_error`` event carrying its ``query_id`` (the
        bridge forwards it to the WebSocket, so the rejection is loud rather
        than a silently polled job status), and recorded in the audit log.

        ``reason`` is interpolated into the operator-facing message
        ``worker '<name>' <reason> — queued query discarded``.

        Returns the rejected job_ids in queue order. Never raises.
        """
        with self._queued_lock:
            job_ids = list(self._queued_job_ids)
            self._queued_job_ids.clear()
        if not job_ids:
            return []
        message = f"worker '{self.worker_name}' {reason} — queued query discarded"
        try:
            registry = _get_worker_job_registry()
        except Exception:
            registry = None
        for job_id in job_ids:
            if registry is not None:
                try:
                    registry.terminalize(
                        job_id,
                        status="error",
                        envelope={
                            "error": message,
                            "status": "error",
                            "query_id": job_id,
                        },
                        worker_name=self.worker_name,
                        session_id=self.session_id or "",
                        instance_id=self.instance_id,
                    )
                except Exception:
                    pass
            if EventType is not None:
                try:
                    _publish_global_worker_event(EventType.WORKER_ERROR, {
                        "worker_name": self.worker_name,
                        "session_id": self.session_id or "",
                        "query_id": job_id,
                        "error": message,
                    })
                except Exception:
                    pass
        try:
            from thoughtmachine.audit_logger import audit_event

            audit_event(
                audit_event_type,
                f"worker={self.worker_name} session={self.session_id or ''} "
                f"reason={reason} count={len(job_ids)} "
                f"job_ids={','.join(job_ids)}",
            )
        except Exception:
            pass
        return job_ids

    # ── C3: who owns the body, and who owns command.json ─────────────

    def _next_generation(self, epoch: Optional[int] = None) -> int:
        """The JOURNAL generation this incarnation owns (C63-4).

        INVARIANT (two numbers, never one):

        * a dir never runs BEHIND the generation it records -- no rollback; and
        * each incarnation ADVANCES the journal -- two incarnations never share
          a journal row, which is what lets a successor tell a crashed
          predecessor's record from its own and adopt it;
        * while the FENCE epoch (``self._fence_epoch``) stays fixed for the
          lifetime of the conversation.

        A supervisor allocates its own generation. A spawned child is HANDED
        the supervisor's epoch and runs its JOURNAL at ``max(epoch, recorded +
        1)``: on a fresh directory that is the handed epoch, and on a directory
        an earlier incarnation already stamped it is one past what is on disk,
        so a respawn always advances. The naive "adopt the handed epoch
        verbatim" pinned every incarnation to the spec value, which is why a
        successor could not out-rank its predecessor's journal record.
        """
        recorded = 0
        try:
            raw = (self._worker_dir / "generation").read_text(encoding="utf-8").strip()
            recorded = int(raw or 0)
        except (OSError, ValueError):
            # Absent or unreadable sidecar is 0: a fresh dir has nothing to
            # out-rank, and an unreadable one must not block a spawn (the fence
            # floor in ``worker_runtime_main`` is the check that fails closed).
            recorded = 0
        # F2a: the journal record in THIS directory is a THIRD axis. Deriving
        # from the sidecar alone let a stale sidecar hand the successor the
        # very generation the record carries (measured: sidecar 7, record 8,
        # derived 8), and the adoption fence -- which requires the record to be
        # STRICTLY OLDER -- then refused the predecessor's row forever.
        journal_gen = self._read_journal_generation()
        if epoch is None:
            return self._allocate_generation(floor=journal_gen)
        # F2a(b): STAMP what we derived. A derivation that only reads leaves the
        # lag on disk for the next incarnation to re-derive.
        return self._stamp_generation(
            max(int(epoch), recorded + 1, journal_gen + 1)
        )

    def _read_journal_generation(self) -> int:
        """``generation`` of the inflight record in this dir, or 0 (F2a).

        The record a successor must ADOPT is an axis of derivation in its own
        right: it can sit ABOVE the sidecar (the predecessor wrote the record
        and died before the sidecar caught up). Anything unreadable contributes
        0 -- this may only RAISE the derived generation, never lower it, and it
        must never make a spawn fail.
        """
        try:
            from tools.workspace.inflight_journal import read_inflight_unfenced

            record = read_inflight_unfenced(self._worker_dir)[0]
        except Exception:
            return 0
        if record is None:
            return 0
        try:
            return int(getattr(record, "generation", 0) or 0)
        except (TypeError, ValueError):
            return 0

    def _stamp_generation(self, new_gen: int) -> int:
        """Persist ``new_gen`` as the sidecar and return it (F2a-b).

        Same single-lock discipline as ``_allocate_generation``: one
        ``FileLock`` on the sidecar, nested in the per-worker thread lock, and a
        failed write propagates -- a spawn that cannot stamp must not proceed.
        """
        gen_file = self._worker_dir / "generation"
        try:
            with _generation_thread_lock(str(gen_file)):
                if FileLock is None:
                    return self._write_generation_exact(gen_file, new_gen)
                with FileLock(str(gen_file)):
                    return self._write_generation_exact(gen_file, new_gen)
        except Exception as exc:
            # FAIL-CLOSED, AND NAMED: the spawn refuses, and the refusal says
            # which layer refused instead of leaking a temp-file OSError.
            raise GenerationStampError(self.worker_name, gen_file, exc) from exc

    @staticmethod
    def _write_generation_exact(gen_file: Path, new_gen: int) -> int:
        """Atomically write ``new_gen`` verbatim (no read-modify-write)."""
        fd, tmp_path_str = tempfile.mkstemp(
            dir=str(gen_file.parent), prefix=".generation_", suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(str(new_gen))
            os.replace(tmp_path_str, str(gen_file))
        except BaseException:
            try:
                os.unlink(tmp_path_str)
            except OSError:
                pass
            raise
        return new_gen

    def polls_command(self) -> bool:
        """Does THIS body read ``command.json``? (C3-2)

        Exactly one body may claim a command from the channel. Under the
        process substrate the child is the only body that runs, so it claims
        and the supervisor-side handle must not race it for the same file.
        Thread mode keeps its single in-process body, polling as it always has.
        """
        from tools.workspace.worker_runtime import MODE_THREAD

        if getattr(self, "is_runtime_child", False):
            return True
        return getattr(self, "_runtime_mode", MODE_THREAD) == MODE_THREAD

    def start(self) -> None:
        """Start the body -- unless this object is only a supervisor's handle.

        C3-1: under the process substrate the body lives in a child
        interpreter, so an object whose ``runtime_mode`` is ``process`` must not
        run a second turn loop beside it: the handle registered at spawn wraps a
        body that is never started here. The child itself does start -- it IS the
        body -- and says so with ``is_runtime_child``, which
        ``worker_runtime_main`` sets before it calls this. The mode is read from
        the marker the runtime handle stamps, never inferred from a pid, and an
        unmarked worker keeps the legacy in-process behaviour.
        """
        from tools.workspace.worker_runtime import MODE_THREAD

        runtime_mode = getattr(self, "_runtime_mode", MODE_THREAD)
        if runtime_mode != MODE_THREAD and not getattr(
            self, "is_runtime_child", False
        ):
            logger.debug(
                "Worker '%s' instance %r: %s runtime mode -- not starting an "
                "in-process body; the body lives in the child process",
                getattr(self, "worker_name", self.name),
                getattr(self, "instance_id", None),
                runtime_mode,
            )
            return
        super().start()

    def reset(self) -> Dict[str, Any]:
        """Reset per-query and persisted context state; the thread stays alive.

        W3 minimal reset semantics: bump the generation token via
        ``_allocate_generation`` (so any context.json written by an older
        instance is superseded), clear the persisted WorkerContext
        (context.json is removed; the next query reloads fresh through
        ``_load_context``), and zero every ephemeral per-query field.
        Cooperative stop/pause/resume semantics are untouched - this only
        clears state; the thread remains alive and ready for a fresh query.
        Returns a status dict (``reset: False`` with ``reason: 'busy'`` when
        the worker has an in-flight query, since resetting mid-query would
        corrupt the reply path).
        """
        if self.status == "busy":
            return {
                "reset": False,
                "worker_name": self.worker_name,
                "instance_id": self.instance_id,
                "status": self.status,
                "reason": "busy",
            }
        self._generation = self._allocate_generation(derivation="reset")
        try:
            self._context_path().unlink(missing_ok=True)
        except OSError:
            pass
        self._worker_ctx = None
        self._agent = None
        self._initial_context = None
        # Ephemeral per-query state (F1 markers, telemetry, reply routing).
        self._last_query = None
        self._last_completed_query = None
        self._last_query_id = None
        self._last_reasoning = None
        self._respond_metadata = {}
        self._final_token_usage = None
        self._restriction_carried_in = False
        self._cached_context_tokens = None
        self._tool_call_count = 0
        self._timeout_triggered = False
        self._pruned_since_last_query = 0
        self._current_query_id = None
        self._journal_cancel_reason = None
        # A reset is a NEW incarnation at a NEW epoch: whatever the previous
        # incarnation adopted is no longer this one's business, and the record
        # it might adopt afresh is a genuinely dead predecessor's.
        self._journal_adopted = None
        self._journal_replay_attempts.clear()
        self._current_reply_queue = None
        self.current_task = None
        self.error = None
        self.last_query_at = None
        try:
            self._execution_tracker.clear()
        except Exception:
            pass
        self._write_status_file()
        return {
            "reset": True,
            "worker_name": self.worker_name,
            "instance_id": self.instance_id,
            "status": self.status,
            "generation": self._generation,
        }

    def _next_control_seq(self) -> int:
        """Bump and return this worker's monotonic in-process control sequence.

        Called immediately BEFORE a control command is written, so the value
        stamped into that payload is strictly older than the state the writer
        then commits (``pause()`` parks, ``resume()`` unparks, ``detach()``
        detaches).  A poller that claimed the payload and afterwards finds a
        GREATER ``_control_seq`` therefore knows a later control write has
        already landed and must not overwrite it.

        The counter belongs to the thread object because only an in-process
        writer can be ordered against it: a command written by another process
        carries no stamp, and is compared against nothing (see
        ``_poll_command``).
        """
        lock = getattr(self, "_control_seq_lock", None)
        if lock is None:  # pragma: no cover - partially built / legacy object
            self._control_seq = self._current_control_seq() + 1
            return self._control_seq
        with lock:
            self._control_seq += 1
            return self._control_seq

    def _current_control_seq(self) -> int:
        """The newest control sequence this worker has issued (``0`` if none)."""
        try:
            return int(self._control_seq)
        except (AttributeError, TypeError, ValueError):  # pragma: no cover
            return 0

    def _release_manual_only_pause(self) -> None:
        """Release the OPERATOR latch for THIS worker -- both halves at once.

        The latch lives in two places: the ``_manual_only_pause`` attribute
        (tray truth, spawn dedupe, query routing) and the session-scoped
        ``_MANUAL_ONLY_PAUSED`` record that :func:`_resume_manual_only_paused`
        consumes.  Clearing one alone leaves them disagreeing, which is what the
        channel ``resume`` branch used to do: it cleared the attribute and left
        the record claiming a running worker was operator-paused.

        Deliberately NOT a call to :func:`_resume_manual_only_paused`: that is
        the SESSION-scoped release and the wrong tool inside a single-command
        dispatch.  It pops every target recorded for the session (resuming
        sibling workers no command addressed) and it SKIPS a worker whose
        ``_detach_requested``/``status`` still reads detached -- exactly the
        state this branch is in when a channel resume follows a cross-process
        'stop' -- so it would clear the record and leave the attribute set: the
        same divergence, mirrored.  :func:`_forget_manual_only_pause` is that
        function's worker-scoped half.
        """
        _forget_manual_only_pause(
            getattr(self, "session_id", None) or _NO_SESSION_KEY,
            self.worker_name,
            getattr(self, "instance_id", 1) or 1,
        )
        self._manual_only_pause = False

    def _fence(self) -> CommandFence:
        """The identity fence every command addressed to THIS incarnation carries.

        Built FRESH on every call and never cached in ``__init__``:
        ``_generation`` is re-allocated on each spawn
        (``_reset_for_new_generation``), so a cached fence would reject this
        worker's own commands after the first reset.

        ``epoch`` is ``_fence_epoch``, NOT ``_generation`` (C63-4). The two are
        deliberately separate numbers: the journal generation advances on every
        incarnation, while the fence epoch stays FIXED for the lifetime of the
        conversation. Using the moving number here would make a respawn reject
        the commands of the supervisor that spawned it; using the fixed number
        here and the moving one for the journal is what lets a successor adopt a
        dead predecessor's turn AND still obey its own supervisor.
        """
        return CommandFence(
            session_id=self.session_id or "",
            worker_name=self.worker_name,
            instance_id=self.instance_id,
            epoch=self._fence_epoch,
        )

    # ── inflight journal write points (S7b-2b) ──────────────────────────────
    # The journal is BOOKKEEPING for a successor incarnation, never a gate:
    # every call below is fenced through ``_fence()`` (the same fresh, live
    # ``_generation``-derived identity the command channel uses, so a record
    # can never be stamped with a fence that disagrees with this incarnation's)
    # and a write that raises or is REFUSED is only logged -- no journal
    # failure may fail, delay or alter a turn.

    def _journal_write(
        self,
        *,
        query_id: str,
        query: str,
        status: str,
        created_at: str,
        last_tool: Optional[Dict[str, str]] = None,
        reason: Optional[str] = None,
        attempts: int = 0,
        write_point: str = "write",
    ) -> bool:
        """Journal this turn as *status*; True when the record reached disk.

        WRITE POINT 1 (turn start) and WRITE POINT 2 (each tool call) call
        this with ``STATUS_INFLIGHT``; WRITE POINT 4 (the DETACH park) with
        ``STATUS_RECOVERABLE`` and a ``reason``.  ``created_at`` is threaded
        in by the caller so an update is an UPDATE -- identity (``query_id``,
        ``created_at``) is set once per turn, never re-stamped.

        ``attempts`` defaults to 0: a fresh turn is not a replay.  The ONE
        caller that passes otherwise is WRITE POINT 1 of a turn adopted from a
        dead predecessor (S7b-4b), which must carry the adoption's bumped count
        to disk -- re-stamping 0 there would wipe the pre-crash count and
        ``MAX_ATTEMPTS`` could never fire, so a poison query would replay
        forever.  ``requested_by`` is a heuristic, not
        an identity claim: a turn that arrived through
        ``send_query``/``submit_query`` carries a query id (the registry job
        id), while one ``run()`` drained off the input queue in WLM mode does
        not -- in that case the journal's ``query_id`` is synthetic and no job
        exists to terminalize.

        A write REFUSED because the record on disk belongs to an OTHER
        INCARNATION gets one F2b retry: :meth:`_journal_archive_foreign`
        archives that unownable ``recoverable`` record (only when no other
        incarnation of this slot is live), and the write is then attempted a
        second and final time.
        """
        # The record carries THIS incarnation's journal generation (C63-4). It
        # is the only thing that lets a successor tell this record from its own
        # -- the fence epoch is the conversation's and is identical on both. A
        # duck-typed/mocked ``_generation`` degrades to unstamped rather than
        # failing the write, the same tolerance the rest of the class keeps for
        # its generation.
        generation = getattr(self, "_generation", None)
        record = InflightRecord(
            query_id=query_id,
            query=query,
            status=status,
            attempts=attempts,
            generation=generation if type(generation) is int else None,
            requested_by=(
                "send_query" if self._current_query_id is not None
                else "worker_queue"
            ),
            created_at=created_at,
            updated_at=utcnow_iso(),
            last_tool=last_tool,
            reason=reason,
        )
        # TWO attempts at most: the first is the ordinary write; the second is
        # F2b's retry, and it happens only when the first was refused by an
        # OTHER INCARNATION's ``recoverable`` record that was just ARCHIVED.  A
        # refusal of any other class, and a reclaim that declined, break out of
        # the loop on the spot -- the turn never gets a third try.
        for attempt in (1, 2):
            try:
                refusal = write_inflight(self._worker_dir, record, self._fence())
            except Exception as exc:
                # Construction validates too (an invalid status/last_tool is a
                # caller bug), so the whole call is inside the guard: the turn
                # is what matters, not the bookkeeping.
                log("WARNING", "tools.worker",
                    f"[journal] write failed for worker '{self.worker_name}' "
                    f"(query_id={query_id}, status={status}): {exc}")
                self._journal_note_refusal(write_point, exc)
                return False
            if refusal is None:
                return True
            if attempt == 1 and self._journal_archive_foreign(
                refusal, write_point=write_point
            ):
                continue
            break
        # A refusal is NOT an error to act on here: the only recorded
        # reason to refuse is another incarnation's non-cancelled record,
        # and displacing that is a deliberate adoption (S7b-4), not
        # something a turn may do implicitly.  So: log, and run on.
        log("WARNING", "tools.worker",
            f"[journal] write refused for worker '{self.worker_name}' "
            f"(query_id={query_id}, status={status}): {refusal}")
        self._journal_note_refusal(write_point, refusal)
        return False

    def _journal_archive_foreign(self, refusal: Any, *, write_point: str) -> bool:
        """Archive the foreign record an OTHER-INCARNATION refusal named (F2b).

        True only when this call left the slot free for the caller's retry: an
        archive landed, or there was nothing on disk to archive.  Nothing else
        here is a success, and a False leaves the caller's own refusal log.

        WHOSE RECORD IT IS is not re-decided here: ``reclaim_inflight`` does
        that on the GENERATION axis (only a STRICTLY OLDER ``recoverable``
        record is archivable; a live or newer one, and every status with a
        consumer, is refused by name).  What this method adds is the one thing
        that function deliberately does NOT ask -- LIVENESS -- checked in
        :meth:`_journal_foreign_incarnation_is_live` BEFORE the archive, so a
        live foreign incarnation's record is never taken from under it.

        OBSERVATIONAL ONLY (contract 4): never raises, never touches the turn.
        """
        try:
            if not isinstance(refusal, str):
                return False
            if REFUSAL_OTHER_INCARNATION_MARKER not in refusal:
                return False
            generation = getattr(self, "_generation", None)
            if type(generation) is not int:
                # Same tolerance as the record stamp: a duck-typed/mocked
                # generation cannot name an incarnation, so it cannot prove
                # one dead.  No reclaim.
                return False
            if self._journal_foreign_incarnation_is_live():
                log("WARNING", "tools.worker",
                    f"[journal] not reclaiming the inflight record for worker "
                    f"'{self.worker_name}': another incarnation of it is live")
                return False
            archive_path, reclaim_refusal = reclaim_inflight(
                self._worker_dir,
                self._fence(),
                generation=generation,
                expected_author=self._journal_refusal_author(refusal),
                reason=(
                    "journal write refused by an older incarnation's record "
                    f"({write_point})"
                ),
            )
            if archive_path is not None:
                log("WARNING", "tools.worker",
                    f"[journal] archived an unownable inflight record for worker "
                    f"'{self.worker_name}' as '{os.path.basename(archive_path)}'")
                return True
            if reclaim_refusal is None:
                # Nothing on disk to archive (the row went away): the slot is
                # free, so the caller's single retry is owed.
                return True
            log("WARNING", "tools.worker",
                f"[journal] could not reclaim the inflight record for worker "
                f"'{self.worker_name}': {reclaim_refusal}")
            return False
        except Exception:
            return False

    @staticmethod
    def _journal_refusal_author(refusal: str) -> Optional[int]:
        """The AUTHOR generation named by an other-incarnation refusal, or ``None``.

        The refusal carries it as ``(generation <author> != <writer>)``
        (``_REFUSAL_OTHER_INCARNATION_REASON``).  Unparseable -> ``None``:
        ``reclaim_inflight`` then re-establishes the author itself, and its own
        TOCTOU double read still applies.
        """
        try:
            _head, tail = refusal.rsplit("(generation ", 1)
            return int(tail.split(" ", 1)[0])
        except (AttributeError, IndexError, ValueError):
            return None

    def _journal_foreign_incarnation_is_live(self) -> bool:
        """Whether ANOTHER incarnation of this worker slot is live right now.

        A REGISTRY scan asking :func:`worker_is_live` -- the module's one
        liveness predicate, the same question every other registry reader asks
        -- narrowed to this worker's own slot (session + name + instance),
        because an unrelated live worker says nothing about whose record this
        is.  A retained-but-finished registry entry is NOT liveness (the
        registry keeps entries after terminal exit).

        FAILS CLOSED (True = "do not reclaim"), unlike the predicate it asks:
        ``worker_is_live`` fails OPEN, so only its False is read as death, and
        an import or scan that cannot run at all answers "live".  A skipped
        archive only leaves the record where it was; an archive that fired on a
        guess is the hazard this gate exists to stop.
        """
        try:
            from tools.workspace.worker_runtime import worker_is_live
        except Exception:
            return True
        try:
            with _registry_lock:
                entries = list(_worker_registry.items())
        except Exception:
            return True
        for key, thread in entries:
            if thread is self:
                continue
            if not key_matches(
                key,
                session_id=self.session_id or "",
                worker_name=self.worker_name,
                instance_id=self.instance_id,
            ):
                continue
            try:
                if worker_is_live(thread):
                    return True
            except Exception:
                return True
        return False

    def _journal_note_refusal(self, write_point: str, detail: Any) -> None:
        """Make a REFUSED/FAILED journal write AUDIBLE, and never raise (C111 F3a).

        A refusal is a NORMAL outcome -- ``write_inflight`` fails closed on
        foreign work in progress -- but the consequence was invisible: every
        call site discarded the verdict, so the turn ran UNJOURNALLED and
        nobody could tell.  So the refusal is recorded on the thread:

        * ``_journal_degraded`` -- the latest ``{write_point, reason}``;
        * ``_journal_write_failures`` -- a MONOTONE counter of refusals;
        * ONE ``journal_degraded`` event per DISTINCT refusal.  WP2 fires on
          every tool call, so a repeating refusal must not spam: the
          ``(write_point, reason)`` pair is published once and merely counted
          afterwards.

        OBSERVATIONAL ONLY (contract 4): nothing here may fail, delay or alter
        the turn.  A journal that cannot be written is never a turn that
        cannot run -- the whole body is guarded and swallows.
        """
        try:
            reason = str(detail) if detail is not None else "unknown"
            previous = getattr(self, "_journal_write_failures", 0)
            count = previous + 1 if isinstance(previous, int) else 1
            self._journal_write_failures = count
            self._journal_degraded = {
                "write_point": write_point,
                "reason": reason,
            }
            notified = getattr(self, "_journal_degraded_notified", None)
            if notified is None:
                notified = set()
                self._journal_degraded_notified = notified
            key = (write_point, reason)
            if key in notified:
                return
            notified.add(key)
            publish = getattr(self, "_publish_event", None)
            if publish is None:
                return
            publish("journal_degraded", {
                "journal_degraded": True,
                "write_point": write_point,
                "reason": reason,
                "worker_name": self.worker_name,
                "session_id": self.session_id or "",
                "instance_id": self.instance_id,
                "failure_count": count,
            })
        except Exception:
            # Contract 4: bookkeeping must never fail, delay or alter a turn.
            pass

    def _journal_clear(self) -> None:
        """Drop THIS incarnation's journal record (WRITE POINT 3).

        Called on every terminal exit of the loop that did NOT park, so a
        completed turn leaves nothing for a successor to replay.  Idempotent
        (nothing to remove is success) and fenced: a record belonging to
        another incarnation is left alone -- that is the successor's evidence,
        not ours to erase.  Never raises.

        The incarnation number handed over is ``self._generation`` -- the same
        number ``_journal_write`` stamps into ``record.generation`` (C63-4),
        re-allocated per spawn -- because that, not the fence epoch, is what
        separates this incarnation from a dead predecessor of the SAME
        conversation (C120).  ``getattr`` degrades to ``None`` for a
        duck-typed/mocked worker exactly as the write path does; the gate then
        refuses rather than guessing, which is the fail-closed direction.
        """
        try:
            reason = clear_inflight(
                self._worker_dir,
                self._fence(),
                generation=getattr(self, "_generation", None),
            )
        except Exception as exc:
            log("WARNING", "tools.worker",
                f"[journal] clear failed for worker '{self.worker_name}': {exc}")
            return
        if reason is not None:
            log("WARNING", "tools.worker",
                f"[journal] clear refused for worker '{self.worker_name}': "
                f"{reason}")
            self._journal_note_refusal("wp3:clear", reason)

    def _journal_cancel(self, *, reason: str) -> None:
        """Flip THIS incarnation's journal record to ``cancelled`` (S7b-3).

        A DELIBERATE kill (``kill(journal_reason=...)``) is not a crash: the
        turn will never be resumed by anyone, so its record must say that
        instead of being left ``inflight`` for a successor to mistake for
        recoverable work.  ``cancelled`` is exactly that statement -- and it is
        also the one live-looking status ``write_inflight`` lets an ordinary
        write displace, so the husk a kill leaves behind cannot wedge the next
        legitimate turn.

        Read-modify-write over the record on disk, never a fresh one: identity
        (``query_id``, ``created_at``, ``query``) and ``last_tool`` are carried
        over, so a cancel is an UPDATE of the turn that exists.  NO record on
        disk means nothing to cancel -- a kill on an idle worker must not
        conjure a phantom turn for a successor to find.  ``attempts`` is
        re-stamped 0 by ``_journal_write`` (which owns that field: the journal
        records the turn, not a replay count).

        Idempotent: a repetition for the same reason finds the record already
        ``cancelled`` and writes nothing, so the first cancel's bytes -- and its
        ``updated_at`` -- survive a repeated request unchanged.

        Fenced like every other write point: a record belonging to another
        incarnation reads as absent here and is left byte-identical.

        Never raises: it is bookkeeping for a worker that is dying.
        """
        try:
            existing, _why = read_inflight(self._worker_dir, self._fence())
            if existing is None:
                return
            if existing.status == STATUS_CANCELLED and existing.reason == reason:
                return
            cancelled = self._journal_write(
                query_id=existing.query_id,
                query=existing.query,
                status=STATUS_CANCELLED,
                created_at=existing.created_at,
                last_tool=existing.last_tool,
                reason=reason,
            )
        except Exception as exc:
            log("WARNING", "tools.worker",
                f"[journal] cancel failed for worker '{self.worker_name}': {exc}")
            return
        if cancelled:
            # Only a record that really reached disk may hold WRITE POINT 3
            # back: if the cancel was refused or failed there is nothing on
            # disk worth keeping, and the exit must clear as usual.
            self._journal_cancel_reason = reason

    def _journal_interrupt_job(
        self,
        content: str,
        *,
        status: str = "interrupted",
        reason: str = _JOURNAL_DETACH_REASON,
    ) -> None:
        """Terminalize the job whose turn was ABANDONED mid-flight.

        Two abandoners use this, and only the status/reason differ:

        * the DETACH park (defaults: ``interrupted`` +
          ``_JOURNAL_DETACH_REASON``) -- the turn's work is thrown away, so
          the job it belonged to must never be completed or restarted by a
          later join;
        * a DELIBERATE kill (``stopped`` + the kill's own ``journal_reason``)
          -- S7b-3.  ``stopped`` is the JOB's vocabulary for "a user/operator
          ended this", which is exactly what the kill's reason says.

        ``WorkerJobRegistry.terminalize`` takes no ``reason`` parameter, so the
        reason rides in the ENVELOPE instead (stored verbatim as the job's
        result) -- one string, one grep, both halves.

        No ``_current_query_id`` (a turn drained off the input queue) means no
        job to terminalize; that is the normal WLM-mode case, not a failure.
        """
        job_id = self._current_query_id
        if job_id is None:
            return
        try:
            registry = _get_worker_job_registry()
        except Exception as exc:
            log("WARNING", "tools.worker",
                f"[journal] job registry unavailable for worker "
                f"'{self.worker_name}' (query_id={job_id}): {exc}")
            return
        if registry is None:
            return
        try:
            registry.terminalize(
                job_id,
                status=status,
                envelope={
                    "content": content,
                    "status": status,
                    "reason": reason,
                },
                worker_name=self.worker_name,
                session_id=self.session_id or "",
                instance_id=self.instance_id,
            )
        except Exception as exc:
            log("WARNING", "tools.worker",
                f"[journal] terminalize failed for worker '{self.worker_name}' "
                f"(query_id={job_id}): {exc}")

    def _journal_close_capped_job(self, record: Any) -> None:
        """Terminalize the job a CAP-blocked record NAMES, as ``interrupted`` (R3).

        ``_adopt_predecessor_journal`` declines a record already at
        :data:`MAX_ATTEMPTS` and delegates R3 to its caller (:1963-1966), but
        the call site had no ``else``: the job the record names stayed
        ``inflight`` forever while its record stayed on disk, so a caller
        blocked in ``wait_for_job`` could never learn that the turn will not be
        replayed.

        The id is the RECORD's ``query_id``, never ``self._current_query_id``:
        this turn belongs to the successor, the abandoned turn belongs to the
        record.  Only a CAP refusal reaches here -- ``recoverable`` /
        ``cancelled`` / ``adopted`` records are not dangling, and their jobs are
        not this incarnation's to close.

        Best effort and OBSERVATIONAL (contract 4): never raises, never blocks
        the turn; an unavailable registry is logged and the turn runs on.
        """
        job_id = getattr(record, "query_id", None)
        if not job_id:
            return
        reason = (
            "attempt cap reached: the dead predecessor's turn for query %r was "
            "not adopted (attempts=%r, MAX_ATTEMPTS=%r), so it will never be "
            "replayed" % (job_id, getattr(record, "attempts", None), MAX_ATTEMPTS)
        )
        try:
            registry = _get_worker_job_registry()
        except Exception as exc:
            log("WARNING", "tools.worker",
                f"[journal] job registry unavailable for worker "
                f"'{self.worker_name}' (capped query_id={job_id}): {exc}")
            return
        if registry is None:
            return
        try:
            closed = registry.terminalize(
                job_id,
                status="interrupted",
                envelope={
                    "content": reason,
                    "status": "interrupted",
                    "reason": reason,
                },
                worker_name=self.worker_name,
                session_id=self.session_id or "",
                instance_id=self.instance_id,
            )
        except Exception as exc:
            log("WARNING", "tools.worker",
                f"[journal] terminalize failed for capped query_id={job_id}: "
                f"{exc}")
            return

        # VERIFY before claiming: ``terminalize`` no-ops on an already-terminal
        # record and a stub/broken registry may return ``None``, so the FACT of
        # the call is not evidence that the close happened.  Read the record
        # back and believe only what it says.
        try:
            stored = closed if isinstance(closed, dict) else registry.job(job_id)
        except Exception as exc:
            log("WARNING", "tools.worker",
                f"[journal] could not read back capped query_id={job_id} after "
                f"terminalize ({exc}); NOT claiming a close: {reason}")
            return
        if not isinstance(stored, dict):
            log("WARNING", "tools.worker",
                f"[journal] could not close the dangling job '{job_id}' "
                f"(unknown job: the registry holds no such record after "
                f"terminalize); the turn runs on: {reason}")
            return
        stored_status = stored.get("status")
        if stored_status != "interrupted":
            log("WARNING", "tools.worker",
                f"[journal] could not close the dangling job '{job_id}' as "
                f"interrupted (registry reports status={stored_status!r}, so "
                f"the terminalize was a NO-OP); the turn runs on: {reason}")
            return
        log("WARNING", "tools.worker",
            f"[journal] closed the dangling job '{job_id}' as interrupted "
            f"(verified: status={stored_status!r}): {reason}")

    def _poll_command(self) -> None:
        """Consume one command from this worker's fenced cross-process channel.

        The channel is ``<workspace>/workers/<label>/command.json``. Every
        payload written by ``command_channel.write_command`` carries a FENCE
        (``session_id`` / ``worker_name`` / ``instance_id`` / ``epoch``) and the
        worker obeys a command only when all four match :meth:`_fence` -- which
        is re-derived from the live ``_generation`` on every poll, so a command
        addressed to an older incarnation is refused rather than obeyed.

        Two rules, and both of them are the point of ``command_channel``:

        * NEVER read or unlink the LIVE path. The file is claimed first
          (``claim_command`` ``os.replace``-s it to a private name), so a
          command written the instant after a claim survives, untouched, for
          the next poll: the read/unlink race that used to destroy commands is
          gone by construction, and two consumers cannot both claim one command.
        * NEVER DELETE a command this worker refuses. Every refusal path -- a
          disagreeing fence, no fence, a malformed fence, corrupt JSON, an
          unknown action -- quarantines the claimed file to
          ``command.json.rejected-*`` and logs a WARNING. A refused command is
          the only evidence that something addressed this worker and was not
          obeyed, so it stays on disk for post-mortem.

        A handled action is discarded and signalled. PHASE 2.1a: ``"stop"``
        DETACHES, ``"kill"`` is the only terminating action, and
        ``"cooperative_stop"`` is the SESSION stop -- it winds the worker
        down through :meth:`request_cooperative_stop` (finish the event in
        flight, abandon the turn, exit as ``stopped``) instead of killing it.

        The old ``_ignored_command_digest`` memo is GONE. It existed only
        because this loop used to unlink the live path, which made any deletion
        capable of destroying a command written in the read/unlink window --
        hence "leave the stray file where it is and remember its digest so
        re-polls are cheap". Claiming removes that threat entirely: the claimed
        file is exclusively ours, so quarantining it can never destroy someone
        else's write. A memo justified by a race that no longer exists is
        misleading residue, and the channel now DRAINS instead of re-reading an
        unactionable payload on every poll.
        """
        claim = claim_command(self._worker_dir)
        if claim is None:
            return
        claimed, payload = claim

        try:
            data = json.loads(payload)
        except json.JSONDecodeError:
            # Corrupt payload: keep the evidence, obey nothing.
            quarantine(claimed, "corrupt-json")
            log("WARNING", "tools.worker",
                f"Quarantined a corrupt (invalid JSON) command for worker "
                f"'{self.worker_name}'")
            return

        reason = fence_rejection_reason(self._fence(), data)
        if reason is not None:
            # Unaddressed or wrongly-addressed payload. Obeying it is exactly
            # the cross-talk bug this fence exists to prevent.
            quarantine(claimed, reason)
            # D9: the reason keeps the fence's own vocabulary (which axes
            # disagree -- observed != expected), because that same string
            # names the quarantined file (``quarantine``'s ``_slugify`` +
            # ``_MAX_SLUG_LEN``) and is re-used verbatim by the journal.
            # Lengthening it would truncate the evidence, so the recovery
            # hint is appended to the MESSAGE instead. Enforcement is
            # untouched: the command is still quarantined, never obeyed.
            log("WARNING", "tools.worker",
                f"Rejected command for worker '{self.worker_name}' "
                f"(instance_id={self.instance_id}): {reason}. "
                f"Recovery: force=True on spawn replaces this session's "
                f"instances and is the supported way out.")
            return

        # ── REVALIDATE, THEN DISPATCH ─────────────────────────────────
        # The claim and the action are two separate steps: between them any
        # in-process control write (pause / resume / detach) can land and
        # commit NEWER state.  Dispatching the claim regardless lets a
        # superseded command overwrite a younger decision -- a 'resume' claimed
        # a moment before an operator's manual-only pause cleared the latch and
        # lifted the park, and a 'stop' claimed a moment before a resume
        # re-detached a worker that had just been resumed.
        #
        # NO stamp means another process wrote it (the REST routes build their
        # own fence and cannot see this counter) or an older writer did: there
        # is no local ordering to compare against, so it behaves exactly as it
        # always has.  A cross-process 'stop' therefore cannot regress -- it was
        # never stamped, hence never superseded by anything this process knows.
        issued_seq = data.get("control_seq")
        if type(issued_seq) is int and issued_seq < self._current_control_seq():  # noqa: E721
            # DISCARD the claim: the state it was issued against is gone, so
            # none of its branches may run -- no stop, no resume, no latch
            # change.
            discard(claimed)
            log("INFO", "tools.worker",
                f"Discarded a superseded command {data.get('action')!r} for worker "
                f"'{self.worker_name}': issued at control seq {issued_seq}, "
                f"superseded at {self._current_control_seq()}")
            return

        action = data.get("action")
        if action == "stop":
            # PHASE 2.1a: a cross-process 'stop' DETACHES.  It must not
            # set _stop_event — the thread parks and stays revivable.
            discard(claimed)
            self._detach_requested = True
            self._detached_at = time.time()
            # PARK signal only (see detach()): a cross-process 'stop' parks.
            self._park_event.set()
            self._resume_event.clear()
            # Cross-process graceful stop: same turn-cancel signal as
            # detach(), since this branch parks the worker inline.
            self._turn_cancel.set()
            try:
                self._save_context()
            except Exception:
                pass
            # Same ORDERING INVARIANT as detach(): register first, then
            # make "detached" observable.
            self._set_detached_registration(True)
            self.status = "detached"
            self._write_status_file()
            self._input_queue.put(_PARK_SENTINEL)
        elif action == "kill":
            # PHASE 2.1a: a cross-process 'kill' TERMINATES.  'stop' only
            # detaches, so this is the sole terminating signal.  Delegate
            # to WorkerThread.kill() so the stop event, the global
            # WORKER_STOPPING publish, the tracked-execution teardown and
            # the detach-registration cleanup all stay in one place.
            discard(claimed)
            self.kill()
        elif action == "pause":
            discard(claimed)
            self._pause_event.set()
            # Mirror WorkerThread.pause(): the parked worker's agent enters
            # reading mode.  Deliberately duplicated instead of calling
            # self.pause() -- that would rewrite command.json (re-pausing on
            # the next poll) and re-delegate to the WLM.
            p_agent = getattr(self, "_agent", None)
            if p_agent is not None:
                try:
                    p_agent.enter_reading_mode("pause")
                except Exception as exc:
                    log("WARNING", "tools.worker",
                        f"enter_reading_mode failed for worker '{self.worker_name}': {exc}")
            self._input_queue.put(_PARK_SENTINEL)
        elif action == "resume":
            # Resume while a pause is pending (or a leftover from an
            # earlier REST resume): cancel the pause so the worker keeps
            # running.  Mirrors WorkerThread.resume() semantics; without
            # this the command.json would linger forever (no-op on every
            # poll).  Events are thread-safe, so this is safe even if the
            # blocked pause loop is waiting on _resume_event.
            if self._stop_event.is_set() or self.status == "killed":
                # Mirror WorkerThread.resume(): a killed worker is terminal and
                # must not be revived by a channel 'resume'.
                quarantine(claimed, "resume-on-killed")
                log("WARNING", "tools.worker",
                    f"Refusing channel resume for worker '{self.worker_name}': "
                    f"worker has been killed (status={self.status})")
                return
            discard(claimed)
            self._pause_event.clear()
            self._park_event.clear()
            self._resume_event.set()
            # Mirrors WorkerThread.resume(): the worker keeps running, so the
            # operator latch is stale and must be released -- through the
            # session record as well as the attribute, so the two cannot
            # diverge (see _release_manual_only_pause).
            self._release_manual_only_pause()
            # PHASE 2.1a: mirror WorkerThread.resume() (:1657-1663) -- a
            # resumed worker is no longer detached, so the markers go and
            # the registration is lifted BEFORE the park loop above
            # reports "ready".  Clearing only the pause level (as this branch
            # used to) left a "ready" worker that the stale-container sweep
            # still skipped as detached, forever.
            self._detach_requested = False
            self._detached_at = None
            self._set_detached_registration(False)
            # "Call Back": symmetric with resume() — a channel 'resume' also
            # releases a keep-running park request that never fired.
            self._park_after_turn = False
            self._parked_keeping_turn = False
            # Mirror WorkerThread.resume(): release the 'pause'-owned
            # reading-mode restriction (owner-scoped).  Duplicated rather
            # than calling self.resume() -- that returns a bool, delegates
            # to the WLM and would re-log a refusal path.
            r_agent = getattr(self, "_agent", None)
            if r_agent is not None:
                try:
                    r_agent.leave_reading_mode("pause")
                except Exception as exc:
                    log("WARNING", "tools.worker",
                        f"leave_reading_mode failed for worker '{self.worker_name}': {exc}")
            self.status = "ready"
            self._write_status_file()
        elif action == "cooperative_stop":
            # THE SESSION STOP, across processes.  The supervisor cannot reach
            # this WorkerThread object when the body lives in a child
            # interpreter, so the request arrives as this fenced command and
            # is applied by the SAME method the in-process path calls:
            # cooperative, never a kill, never a detach.
            discard(claimed)
            self.request_cooperative_stop(
                reason=str(data.get("reason") or _COOPERATIVE_STOP_REASON)
            )
        else:
            # Not a command this worker understands.  Unchanged POLICY (do not
            # obey it, do not delete it) but the mechanism changed with the
            # claim: the payload has already been moved out of the live name,
            # so "leave it there and memoise its digest" no longer describes
            # anything real.  Quarantined like every other refusal, which both
            # preserves the evidence and lets the channel drain.
            quarantine(claimed, "unknown-action-%s" % (action,))
            log("WARNING", "tools.worker",
                f"Ignoring unknown command action {action!r} for worker "
                f"'{self.worker_name}'")

    def _last_elapsed(self) -> Optional[float]:
        """Return elapsed seconds from the most recent query execution."""
        return getattr(self, '_last_elapsed_val', None)

    def _resolve_capability_registry(self) -> "CapabilityRegistry":
        """Resolve this worker's declared tool set once; cache the frozen result.

        One resolution per worker: the registry is built from the definition,
        so a later edit to the template affects only the next spawn.  Declared
        names are canonicalised first, so a template that uses a tool's stable
        name (``git_read``) resolves to the class instead of being reported as
        "not shippable by this build".

        ``permission_veto=None`` is deliberate: the registry says which tools
        EXIST, the category filter in ``Worker._action_spawn`` says which of them
        may RUN (design doc §7.2).
        """
        if self._capability_registry is not None:
            return self._capability_registry
        from tools.capability_registry import CapabilityRegistry

        universe = _worker_tool_universe()
        declared = [
            _canonical_worker_tool_name(name)
            for name in (self.definition.get("tools") or [])
        ]
        self._capability_registry = CapabilityRegistry.resolve(
            declared,
            available_names=tuple(universe),
            lookup=universe,
            blocklist=_WORKER_BLOCKLIST,
            parent_enabled_tools=(self._agent_config_dict or {}).get(
                "enabled_tools"
            ),
            permission_veto=None,
        )
        return self._capability_registry

    def _build_agent_config(self) -> Any:
        """
        Build an AgentConfig from the worker definition and parent agent config.

        Imports ``AgentConfig`` lazily to avoid circular imports with
        ``agent.core.agent`` which pulls in ``tools.TOOL_CLASSES``.

        The worker inherits all fields from the parent (ToolExecutor-injected)
        config dict, then overrides only worker-specific settings
        (system_prompt, temperature, enabled_tools, max_turns,
        timeout_seconds, stop_check).

        Also injects ``session_permissions`` so that tools running inside
        the worker use the same security policy as the parent agent.

        Returns None if AgentConfig is not importable, or if provider/model
        are missing.
        """
        try:
            from agent.config.models import AgentConfig
        except ImportError:
            logger.warning("AgentConfig not available — cannot create worker agent")
            return None

        cfg = self._agent_config_dict or {}
        # A provider declared on the worker definition is this worker's own
        # provider: it satisfies the requirement below and overrides the
        # inherited one.
        _def_provider = self.definition.get("provider")
        provider_type = _def_provider or cfg.get("provider", "")
        model = cfg.get("model", "")
        if not provider_type or not model:
            logger.warning(
                "agent_config missing provider (%s) or model (%s)",
                provider_type, model,
            )
            return None

        # ── Forward the full parent config dict ────────────────────────
        worker_cfg = dict(cfg)
        # The ToolExecutor injects the key as ``provider``, but AgentConfig
        # expects the Pydantic field name ``provider_type``.
        worker_cfg["provider_type"] = worker_cfg.pop("provider", None)
        # The definition's provider wins over the inherited one; an undeclared
        # provider is a strict no-op, so inheritance stays an exact
        # pass-through.
        if _def_provider is not None:
            worker_cfg["provider_type"] = _def_provider

        # ── Worker-specific overrides ──────────────────────────────────
        # The worker NEVER inherits the main agent's system_prompt or sampling
        # settings: every sampling-relevant field below is resolved from the
        # worker definition (or its own worker defaults), so spawning cannot
        # leak main-agent settings into a worker agent.
        worker_cfg["system_prompt"] = self.definition.get(
            "system_prompt",
            DEFAULT_WORKER_SYSTEM_PROMPT,
        )
        # Temperature is worker-scoped: the worker definition wins, else the
        # worker default (0.7) — the main agent's temperature is never
        # inherited.  max_tokens / truncation_limit live on the worker
        # definition schema only (None = worker default); AgentConfig has no
        # such fields, so they are intentionally NOT injected into the cfg
        # (Pydantic's extra='ignore' would silently drop them anyway).
        worker_cfg["temperature"] = (
            self.definition.get("temperature")
            if self.definition.get("temperature") is not None
            else WORKER_DEFAULT_TEMPERATURE
        )
        # Tool set: resolved once through the capability registry.  The
        # registry owns the blocklist, the parent clamp (narrowing recorded in
        # ``.parent_denied``) and the implicit "all simplified tools" default,
        # so ``enabled_tools`` can never be a silently narrowed subset.
        resolved_tool_names: Optional[frozenset] = None
        try:
            _registry = self._resolve_capability_registry()
            enabled_tools = _worker_granted_tool_names(_registry)
            # The SAME frozen registry object that fed enabled_tools -- never a
            # re-resolution and never a set rebuilt from enabled_tools, so the
            # two cannot drift.  AgentConfig intersects this with enabled_tools
            # at run time (defence in depth: widening enabled_tools cannot
            # widen real tool availability).
            resolved_tool_names = frozenset(_registry.names)
        except Exception as exc:
            # Never raise from here: the spawn boundary (Worker._action_spawn)
            # is what fails loudly.  Fall back to the legacy derivation
            # verbatim so config building stays total.
            logger.debug(
                "Worker '%s' could not resolve a capability registry (%s); "
                "using the legacy enabled_tools derivation",
                self.worker_name, exc,
            )
            worker_tools = self.definition.get("tools", [])
            parent_enabled_tools = cfg.get("enabled_tools")
            if worker_tools:
                enabled_tools = [t for t in worker_tools if t not in _WORKER_BLOCKLIST]
            else:
                from tools import simplified_tool_classes
                enabled_tools = [cls.__name__ for cls in simplified_tool_classes()
                                 if cls.__name__ not in _WORKER_BLOCKLIST]
            # Intersect with parent's enabled_tools — worker cannot exceed parent
            if parent_enabled_tools is not None:
                enabled_tools = [t for t in enabled_tools if t in parent_enabled_tools]
        worker_cfg["enabled_tools"] = enabled_tools
        # None when the registry could not be resolved (legacy behaviour).
        worker_cfg["resolved_tool_names"] = resolved_tool_names
        # Resolve max_turns: prefer definition, then parent config (treating
        # None as absent), then default 100.
        _inherit_max_turns = cfg.get("max_turns")
        if _inherit_max_turns is None:
            _inherit_max_turns = 100
        _def_max_turns = self.definition.get("max_turns")
        if _def_max_turns is None:
            _def_max_turns = _inherit_max_turns
        worker_cfg["max_turns"] = _def_max_turns
        # Resolve the context budget: the worker definition wins, else the
        # inherited value stands (the ToolExecutor forwards the parent's
        # ``token_limit`` into this dict).  An undeclared token_limit is a
        # strict no-op: nothing is written and nothing is dropped.
        _def_token_limit = self.definition.get("token_limit")
        if _def_token_limit is not None:
            worker_cfg["token_limit"] = _def_token_limit
            # The inherited monitor thresholds were DERIVED from the PARENT's
            # budget (60%/80%).  Drop any the definition does not declare so
            # AgentConfig derives them from THIS worker's budget instead:
            # keeping them would compare the worker against numbers that
            # belong to a different context window.
            if self.definition.get("warning_threshold_tokens") is None:
                worker_cfg.pop("token_monitor_warning_threshold", None)
            if self.definition.get("critical_threshold_tokens") is None:
                worker_cfg.pop("token_monitor_critical_threshold", None)
        # Resolve the tool-output cap the same way: the definition wins, else
        # the inherited value stands (the parent's cap, or AgentConfig's own
        # default of 10000 when the parent never set one).
        _def_tool_output_token_limit = self.definition.get(
            "tool_output_token_limit"
        )
        if _def_tool_output_token_limit is not None:
            worker_cfg["tool_output_token_limit"] = (
                _def_tool_output_token_limit
            )
        # Resolve the reasoning effort: the definition wins, else the
        # inherited value stands (the parent's ``reasoning_effort``, already
        # forwarded in this dict).  An undeclared reasoning_effort is a strict
        # no-op -- nothing is written, so inheritance is an exact pass-through
        # and no capability is invented for a model that has none.
        _def_reasoning_effort = self.definition.get("reasoning_effort")
        if _def_reasoning_effort is not None:
            worker_cfg["reasoning_effort"] = _def_reasoning_effort
        # Override token monitor warning threshold from worker definition
        warning_threshold = self.definition.get("warning_threshold_tokens", None)
        if warning_threshold is not None:
            worker_cfg["token_monitor_warning_threshold"] = warning_threshold

        # Override token monitor critical threshold from worker definition
        critical_threshold = self.definition.get("critical_threshold_tokens", None)
        if critical_threshold is not None:
            worker_cfg["token_monitor_critical_threshold"] = critical_threshold
        worker_cfg["timeout_seconds"] = self._timeout_seconds
        # Warn at 80% of timeout (minimum 5s) so CRITICAL triggers before
        # the hard cutoff when using the worker tool's timeout window.
        _timeout_for_warning = (
            self._timeout_seconds
            if self._timeout_seconds is not None
            else WORKER_TIMEOUT_SECONDS
        )
        worker_cfg["time_warning_threshold"] = max(
            5, int(_timeout_for_warning * 0.8)
        )
        worker_cfg["time_monitor_enabled"] = True
        worker_cfg["stop_check"] = self._stop_event.is_set

        # ── Inject session permissions ──────────────────────────────────
        # The session profile IS the worker's permission profile: a worker
        # carries no permissions of its own (the declared worker footprint was
        # deleted), so nothing is merged on top of the session dict here.  It
        # is COPIED into the config (``_canonicalize_session_permissions``
        # returns a new dict) so a later mutation of the session's own dict
        # cannot silently re-permission a live worker.
        # Canonicalize: drop any legacy permission grains that survived (stale
        # session dicts).  The AgentConfig-bound dict uses the canonical
        # six-category schema, with write_on_feature_branch carried on the
        # ``git`` channel.
        worker_cfg["session_permissions"] = _canonicalize_session_permissions(
            self._session_permissions
        )

        # ── Safety net: inject workspace_path if missing ────────────────
        # Worker._build_agent_config (the Tool-class method) now injects
        # workspace_path from the parent, but in case that fails (e.g., the
        # path was not available at the tool level), fall back to the
        # project_root that was resolved from workspace_dir/config.json.
        if "workspace_path" not in worker_cfg and self._project_root:
            worker_cfg["workspace_path"] = self._project_root

        # ── worktree_root is OPT-IN: no per-session checkout by default ──
        # A worker's file tools operate on the tree bound to its
        # ``worktree_root``; that same tree is what the git tools inspect and
        # what the docker container mounts (infra/container_manager.py mounts
        # ``self.workspace_path``, and both docker callers resolve the
        # registered workspace root).  Auto-creating
        # ``<workspace>/.worktrees/<session>`` here therefore put every worker
        # edit in a tree no diff, commit, CI run or container could see.
        # Default to the registered workspace root instead: an explicitly
        # configured root still always wins, and ``worktree_root`` stays
        # validated fail-closed downstream.  A caller that wants isolation asks
        # for it by setting ``worktree_root``.
        if not worker_cfg.get("worktree_root"):
            logger.info(
                "Worker file root: registered workspace root %s (no per-session "
                "worktree; set worktree_root to isolate).",
                worker_cfg.get("workspace_path") or self._project_root,
            )

        # Safety net: ensure max_turns is a valid int (fall back to 100)
        if "max_turns" not in worker_cfg or worker_cfg.get("max_turns") is None:
            worker_cfg["max_turns"] = 100

        # Mark config as running inside a worker for security context
        worker_cfg["worker_mode"] = True

        log('DEBUG', 'core.token', f"Worker agent config: token_monitor_warning_threshold={worker_cfg.get('token_monitor_warning_threshold', 'NOT SET')} token_monitor_critical_threshold={worker_cfg.get('token_monitor_critical_threshold', 'NOT SET')} max_turns={worker_cfg.get('max_turns', 'NOT SET')} timeout_seconds={worker_cfg.get('timeout_seconds', 'NOT SET')}")

        _config = AgentConfig(**worker_cfg)
        # ``_tool_classes`` used to be spawn-time data nothing ever read.  Feed it
        # from the runtime authority instead: exactly the list the agent will
        # hand to its ToolExecutor (enabled_tools intersected with
        # resolved_tool_names).  The dict-keyed-by-class-name shape is kept for
        # the process-mode kwarg map (worker_runtime_process._OPTIONAL_KWARGS).
        try:
            # The BASE of that list is the GATE-DERIVED offered set: a tool the
            # security gate would refuse for this worker's effective profile is
            # never handed out.  One derivation -- the agent's own -- fed the
            # SAME session/workspace ids, so this mirror and the list the
            # worker's Agent builds cannot disagree (and it FAILS CLOSED).
            from agent.core.agent import _gate_offered_tool_names
            gate_names = _gate_offered_tool_names(
                _config, self.session_id, self.workspace_id
            )
            self._tool_classes = {
                cls.__name__: cls
                for cls in _config.get_filtered_tool_classes(
                    allowed_names=resolved_tool_names,
                    gate_names=gate_names,
                )
            }
        except Exception as exc:
            logger.debug(
                "Worker '%s' could not mirror the runtime tool classes (%s)",
                self.worker_name, exc,
            )
        return _config

    def _run_tool_loop(
        self,
        query: str,
    ) -> str:
        """
        Run the agent conversation loop for a single query using Agent.process_query().

        Iterates over all events yielded by the agent, logging heartbeats
        and checking the stop event. Returns the final response text.
        """
        # One CLEAR per query: a cancel from a previous turn must never abort
        # this one.  ``_stop_event`` is the terminal kill latch and is NOT
        # touched here (a killed worker stays killed).
        self._turn_cancel.clear()

        if self._agent is None:
            return json.dumps({"error": "Agent not initialized"})

        self.current_task = query[:200]
        final_content = ""
        _start = time.monotonic()

        # Lazy-init presenter components for event processing
        if self._state_bridge is None:
            try:
                from agent.presenter.state_bridge import StateBridge
            except ImportError:
                log('WARNING', 'tools.worker', 'Failed to lazy-import StateBridge')
                StateBridge = None
            try:
                from agent.presenter.event_processor import EventProcessor
            except ImportError:
                log('WARNING', 'tools.worker', 'Failed to lazy-import EventProcessor')
                EventProcessor = None
            if StateBridge is not None and ExecutionState is not None:
                log('DEBUG', 'pipeline.worker',
                    f"Lazy-init presenter [worker={self.worker_name}]: creating WorkerBusAdapter "
                    f"with event_bus={'SET' if self._event_bus else 'NONE'}")
                self._state_bridge = StateBridge(config_path=None)
                bus_adapter = WorkerBusAdapter(
                    self._event_bus, self.worker_name,
                    state_bridge=self._state_bridge,
                    session_id=self.session_id,
                    instance_id=self.instance_id,
                )
                self._worker_bus_adapter = bus_adapter
                session_lifecycle = WorkerSessionLifecycle()
                self._event_processor = EventProcessor(
                    state_bridge=self._state_bridge,
                    session_lifecycle=session_lifecycle,
                    gui_integration=bus_adapter,
                )
                log('DEBUG', 'pipeline.worker',
                    f"Lazy-init complete [worker={self.worker_name}]: "
                    f"worker_bus_adapter={'SET' if self._worker_bus_adapter else 'NONE'}, "
                    f"event_processor={'SET' if self._event_processor else 'NONE'}")
            else:
                # Diagnostic only: the adapter was silently left as None, so every
                # agent event below is dropped without a trace.  Once per worker
                # instance -- this block is re-entered on every query for as long
                # as ``_state_bridge`` stays None.
                if not getattr(self, "_bus_adapter_missing_warned", False):
                    self._bus_adapter_missing_warned = True
                    log("WARNING", "pipeline.worker",
                        f"Presenter lazy-init DISABLED [worker={self.worker_name}]: "
                        f"StateBridge={'NONE' if StateBridge is None else 'SET'}, "
                        f"ExecutionState={'NONE' if ExecutionState is None else 'SET'}, "
                        f"import_error={_EXECUTION_STATE_IMPORT_ERROR or 'none'}"
                        f" -- no WorkerBusAdapter: agent events will not reach the frontend")
                    self._log_stream_diag(
                        f"Presenter lazy-init DISABLED [worker={self.worker_name}]: "
                        f"StateBridge={'NONE' if StateBridge is None else 'SET'}, "
                        f"ExecutionState={'NONE' if ExecutionState is None else 'SET'}, "
                        f"import_error={_EXECUTION_STATE_IMPORT_ERROR or 'none'}"
                        f" -- no WorkerBusAdapter: agent events will not reach the frontend")

        # Log the user query as a user_message event
        self._publish_event("user_message", {"query": query})

        # Check stop before starting tool loop
        if self._stop_event.is_set():
            return json.dumps({
                "status": "stopped",
                "message": "Worker stopped before processing query",
            })

        # Stamp the worker-name context var for the duration of this turn:
        # tool calls executed by the agent read it via
        # agent.core.worker_context.current_worker_name() and stamp the
        # ``thoughtmachine.worker`` docker label on containers they create,
        # so teardown can reclaim them (see module docstring). The stamp
        # carries the worker's OWNER IDENTITY (``<session_id or
        # 'unknown'>:<worker_name>``), not the bare name, so teardown can
        # match labels exactly. Reset in the finally block below so the var
        # never leaks across queries.
        _worker_ctx_token = None
        if WORKER_NAME_CONTEXTVAR is not None:
            _worker_ctx_token = WORKER_NAME_CONTEXTVAR.set(self.owner_identity)

        # Bind THIS worker's turn token to the executing thread.  Tools run
        # inline on this thread (agent/core/tool_executor.py:689), so binding at
        # the turn boundary is the narrowest point that covers every tool call
        # without touching the executor.
        from tools.sleep_tool import bind_pause_event as _bind_pause_event
        from tools.sleep_tool import bind_stop_event as _bind_stop_event
        from tools.sleep_tool import bind_turn_cancel as _bind_turn_cancel
        from tools.sleep_tool import unbind as _unbind_turn_cancel
        _bind_turn_cancel(self._turn_cancel)
        # PAUSE PLUMBING: pause has no thread-local token of its own.  It is
        # raised by the bridge/controller on ANOTHER thread, so the only way a
        # tool blocked on THIS (the turn-running) thread can see it is a shared
        # reference.  Bind this worker's own ``_pause_event`` (the USER PAUSE
        # signal) -- cleared = running, set = pause requested, exactly the
        # polarity ``bind_pause_event`` documents -- so a tool that waits
        # (``ContainerManager.exec``, ``Sleep``) wakes on a pause instead of
        # blocking until its own timeout.  A PARK does not need this binding:
        # it interrupts the turn through ``_turn_cancel`` above.  The event is
        # never set or cleared here: it belongs to the worker, and
        # ``pause()``/``resume()`` own it.
        _bind_pause_event(self._pause_event)
        # STOP PLUMBING: this worker's OWN turn token (``_turn_cancel``) is also
        # the STOP signal, so a ``host_bash`` running inside a worker turn can
        # be killed by detach()/kill().  It is the SAME event bound as the turn
        # cancel above -- cleared at every turn start (``_run_tool_loop``), so a
        # previous turn's cancel can never be read as this turn's stop.
        _bind_stop_event(self._turn_cancel)

        # ── S7b-4a: ADOPT the dead predecessor's turn, ONCE, before WP1 ─────
        # A crashed incarnation leaves an ``inflight`` record in THIS directory
        # (instance 1 keeps the bare worker name, so the successor reuses it --
        # see ``_adopt_predecessor_journal``), and WRITE POINT 1 below would be
        # REFUSED by it: ``write_inflight`` fails closed on foreign work in
        # progress. Adoption is the one deliberate takeover, so it happens here,
        # at turn start, before the write, and at most once per incarnation
        # (``_journal_adopted``); every later turn finds its own GENERATION on
        # disk and adopts nothing. A journal that is absent, corrupt or somebody
        # else's business is a silent no-op -- a predecessor's leftovers must
        # never fail or noise up this turn.
        if self._journal_adopted is None:
            _adopted_record = _adopt_predecessor_journal(
                self._worker_dir, self._fence(), self._generation
            )
            if _adopted_record is not None:
                self._journal_adopted = _adopted_record
                log("INFO", "tools.worker",
                    f"[journal] adopted query '{_adopted_record.query_id}' from "
                    f"a dead predecessor "
                    f"(attempt {_adopted_record.attempts})")
                # The adopted turn must RUN, not merely be recorded: queue it
                # the way ``send_query`` does -- a ``(query_id, query,
                # reply_q)`` TRIPLE, NOT the bare string the spawn auto-query
                # and the WLM handler use.
                #
                # The ID is the whole reason for the triple. ``run()`` unpacks
                # the item at worker_thread.py:3607-3618, and a bare string
                # takes the ``query_id, query, reply_q = None, raw, None``
                # branch: ``self._current_query_id`` would be ``None``, so the
                # crashed caller's job-registry entry could never be finished
                # -- run() only completes it when the id is set
                # (``if self._current_query_id is not None: _registry.complete(
                # self._current_query_id, envelope)``, :3996-4002) and only
                # stamps ``envelope['query_id']`` in that same case
                # (:3957-3958). The caller sitting in ``wait_for_job`` on that
                # job would hang on a job nobody can terminalize. With the
                # triple the replay IS attributed to the dead job and its
                # envelope closes that entry.
                #
                # ``reply_q=None`` is accepted and safe: the envelope simply
                # falls back to the shared output queue (``_emit_reply``,
                # :1569-1575) -- the dead caller's private reply queue died
                # with it.
                #
                # It runs on the NEXT loop iteration, exactly once: the queue
                # item is consumed, and this block cannot fire again. Nothing is
                # lost (the record's query text is carried, not dropped) and
                # nothing runs twice (the adopted record is not replayed from
                # disk, it is queued).
                self._journal_replay_attempts[_adopted_record.query_id] = (
                    _adopted_record.attempts
                )
                self._input_queue.put(
                    (_adopted_record.query_id, _adopted_record.query, None)
                )
            else:
                # NOTHING TO ADOPT IS THE NORMAL CASE; ONE REASON IS NOT.
                # ``_adopt_predecessor_journal`` declines a record already at
                # ``MAX_ATTEMPTS`` and delegates R3 to its caller (:1963-1966),
                # so the job that record NAMES must be closed here as
                # ``interrupted`` -- otherwise it stays ``inflight`` forever and
                # a caller blocked in ``wait_for_job`` waits on a turn nobody
                # can ever replay.  A record declined for any OTHER reason
                # (``recoverable``/``cancelled``/``adopted``, our own, or a
                # newer incarnation's) is not dangling: those jobs are not this
                # incarnation's to close.
                _capped_record = _capped_predecessor_journal(
                    self._worker_dir, self._generation
                )
                if _capped_record is not None:
                    self._journal_close_capped_job(_capped_record)

        # ── WRITE POINT 1: journal the turn BEFORE it runs ──────────────────
        # Placed here, not earlier, so the two early returns above (no agent,
        # stop already signalled) leave NO stale record behind: nothing is
        # journalled that this loop does not then either finish or park.  The
        # query id is the registry job id when this turn has one; otherwise
        # (a turn drained off the input queue in WLM mode) a synthetic one, so
        # a successor can still name the work it is recovering.
        _journal_query_id = self._current_query_id or uuid.uuid4().hex
        _journal_created_at = utcnow_iso()
        _journal_last_tool: Optional[Dict[str, str]] = None
        # Set by the DETACH park, which is the ONE exit that must leave the
        # record behind; every other terminal exit clears it (WRITE POINT 3).
        _journal_parked = False
        # S7b-3: cleared HERE, at the start of the turn and before the write,
        # because a kill sets it MID-turn (after this line) and the value must
        # then survive to WRITE POINT 3.  A later turn must not inherit it --
        # that turn has its own record to clear.
        self._journal_cancel_reason = None
        # S7b-4b: a REPLAYED turn carries the adoption's attempt count to disk
        # instead of re-stamping 0 -- re-stamping would wipe the pre-crash count
        # on this very write, MAX_ATTEMPTS could never fire and a poison query
        # would replay forever. ``pop`` makes it apply to exactly ONE turn: an
        # ordinary turn finds no entry and writes 0.
        self._journal_write(
            query_id=_journal_query_id,
            query=query,
            status=STATUS_INFLIGHT,
            created_at=_journal_created_at,
            attempts=self._journal_replay_attempts.pop(
                self._current_query_id, 0
            ),
            write_point="wp1:turn_start",
        )

        # A pause is reported to the bus/status file ONCE per turn, even though
        # every remaining event of the draining turn observes the park flag.
        _pause_reported = False

        try:
            for event in self._agent.process_query(query):
                                # Fix 1.1B: Poll for stop command on every event
                self._poll_command()

                # Per-worker resource budgets (Phase 3, item 6): fail closed.
                budget_payload = self._budget_check()
                if budget_payload is not None:
                    self.error = budget_payload["error"]
                    final_content = json.dumps(budget_payload)
                    self._publish_event("worker_error", {
                        "error": budget_payload["error"],
                        "reason": budget_payload["reason"],
                    })
                    self._publish_global_event(
                        EventType.WORKER_ERROR if EventType is not None else "worker_error",
                        {
                            "error": budget_payload["error"],
                            "reason": budget_payload["reason"],
                        },
                    )
                    break

                # Log heartbeat for liveliness checks and flush to disk
                self.last_heartbeat = datetime.now(timezone.utc).isoformat()
                self._write_status_file()
                # Tick too, or a busy turn emits no Heartbeat frame and no WORKER_HEARTBEAT.
                self._heartbeat_tick()

                # Check stop signal
                if self._stop_event.is_set():
                    self._agent.request_pause()
                    final_content = json.dumps({
                        "status": "stopped",
                        "message": "Worker stopped by user",
                    })
                    if self._cooperative_stop_requested:
                        # A COOPERATIVE stop ABANDONED this turn -- the tool
                        # in flight finished, the rest of the turn will
                        # never run -- so the job it belonged to must be
                        # terminalized ``interrupted`` (never left inflight
                        # for a join to wait on, and never completed).  Same
                        # write as the detach park's WRITE POINT 4, one
                        # status over: the turn is lost, but nothing is
                        # recoverable here (the worker is exiting, not
                        # parking), so the inflight record is still cleared
                        # by WRITE POINT 3 below.
                        self._journal_interrupt_job(
                            final_content,
                            status="interrupted",
                            reason=self._cooperative_stop_reason
                            or _COOPERATIVE_STOP_REASON,
                        )
                    break

                # Check pause signal.
                #
                # A PAUSE IS COOPERATIVE.  pause() has already put the agent
                # into reading mode, whose whole point is to make it CONCLUDE
                # this turn with a Respond instead of being cut off.  Replacing
                # the turn with a synthetic "paused" envelope here threw that
                # conclusion away -- work the user had already paid for -- and
                # contradicted the reading-mode contract (pinned by
                # tests/test_worker_pause_mid_turn_cooperative.py).  So: tell
                # the agent to wind down, report the pause ONCE, and keep
                # draining events until the agent's own conclusion arrives;
                # run() parks the worker (and returns this loop's reply) once
                # the turn is over.
                #
                # DETACH is deliberately NOT cooperative: it is the explicit
                # "park now" signal (it also cancels the in-flight turn via
                # _turn_cancel), so it keeps the terminal envelope and parks
                # without waiting for the turn to wind down.
                if self._holding_park():
                    if not _pause_reported:
                        _pause_reported = True
                        self._agent.request_pause()
                        self.status = "paused"
                        self._write_status_file()
                        self._publish_event('worker_paused', {
                            'status': 'paused',
                            'worker_name': self.worker_name,
                            'session_id': self.session_id or "",
                            'current_context_tokens': self.get_current_context_tokens(),
                            'max_context_tokens': self.max_context_tokens,
                            'notice': PAUSE_NOTICE_TEXT,
                        })
                    if self._detach_requested:
                        final_content = json.dumps({
                            "status": "paused",
                            "message": "Worker paused by user",
                        })
                        # ── WRITE POINT 4: DETACH abandons the turn ────────
                        # The work under way is DISCARDED (unlike a pause,
                        # which concludes the turn), so the record flips to
                        # ``recoverable`` -- it is the successor's to replay --
                        # and the job this turn belonged to is terminalized
                        # ``interrupted`` so a join can never complete or
                        # restart it.  The envelope stays the production stub
                        # (run() stamps ``query_id`` into the reply); only the
                        # JOB's envelope carries the reason.
                        _journal_parked = True
                        self._journal_write(
                            query_id=_journal_query_id,
                            query=query,
                            status=STATUS_RECOVERABLE,
                            created_at=_journal_created_at,
                            last_tool=_journal_last_tool,
                            reason=_JOURNAL_DETACH_REASON,
                        )
                        self._journal_interrupt_job(final_content)
                        break
                else:
                    # A resume that lands inside this same turn clears the park
                    # flag; a later pause must report itself again.
                    _pause_reported = False

                # WLM: surface the supervisor's soft-timeout warning to the
                # worker log exactly once per query (the worker loop keeps
                # running; the supervisor enforces the hard deadline).
                wlm = getattr(self, "_wlm", None)
                if (
                    self._wlm_flag_enabled()
                    and wlm is not None
                    and getattr(wlm, "soft_timeout_warning_emitted", False)
                    and not self._wlm_soft_warning_received
                ):
                    self._wlm_soft_warning_received = True
                    log("WARNING", "tools.worker",
                        f"[WLM] soft timeout warning received "
                        f"query_id={getattr(wlm, 'current_query_id', None)} "
                        f"worker={self.worker_name}")

                event_type = event.get("type", "")

                # Feed each event through the EventProcessor BEFORE the existing chain
                if self._event_processor is not None:
                    try:
                        self._event_processor.process_event(event)
                    except Exception as exc:
                        log('WARNING', 'tools.worker', f"EventProcessor failed for {event_type}: {exc}")

                # Forward event to the per-worker EventBus via the bus adapter
                # (replaces the old manual self._publish_event() calls for
                #  tool_call, tool_result, token_warning, turn_warning,
                if self._worker_bus_adapter is not None:
                    log('TRACE', '[WORKER_EVENT_OBSERVE]', f"event: type={event.get('type')}, yielding to presenter")
                    try:
                        self._worker_bus_adapter.forward_agent_event(event)
                    except Exception as exc:
                        log('WARNING', 'tools.worker', f"forward_agent_event failed for {event_type}: {exc}")
                else:
                    # Diagnostic only: the adapter is absent, so this event -- and
                    # every later one -- is dropped here.  Once per worker lifetime:
                    # this is the per-event hot path.
                    if not getattr(self, "_bus_event_drop_warned", False):
                        self._bus_event_drop_warned = True
                        log("WARNING", "tools.worker",
                            f"agent event DROPPED [worker={self.worker_name}]: "
                            f"no WorkerBusAdapter, first dropped type={event_type!r} "
                            f"-- worker events will not reach the frontend "
                            f"(see the 'Presenter lazy-init DISABLED' warning)")
                        self._log_stream_diag(
                            f"agent event DROPPED [worker={self.worker_name}]: "
                            f"no WorkerBusAdapter, first dropped type={event_type!r} "
                            f"-- worker events will not reach the frontend "
                            f"(see the 'Presenter lazy-init DISABLED' warning)")

                # Capture final response content and reasoning
                if event_type == "agent_responded":
                    final_content = event.get("content", "")
                    self._last_reasoning = event.get("reasoning")
                    # Capture Respond metadata
                    self._respond_metadata = {
                        "status": event.get("status"),
                        "confidence": event.get("confidence"),
                        "meta": event.get("meta"),
                    }

                # Phase 2B: emit WORKER_PARTIAL_RESULT while work is running so
                # non-blocking callers (submit_query) can stream progress. The
                # terminal PARTIAL_RESULT publish below covers failed/stopped
                # attempts; this covers the success path mid-flight. Turn-level
                # only (agent_responded / partial events with content) — no
                # per-token spam.
                if (
                    self._current_query_id is not None
                    and event_type in ("agent_responded", "partial", "agent_partial",
                                       "agent_message", "assistant_message")
                ):
                    _partial_content = event.get("content", "")
                    if _partial_content:
                        _publish_global_worker_event(EventType.WORKER_PARTIAL_RESULT, {
                            "worker_name": self.worker_name,
                            "session_id": self.session_id or "",
                            "instance_id": self.instance_id,
                            "instance_label": self.instance_label,
                            "query_id": self._current_query_id,
                            "status": "running",
                            "reason": "partial",
                            "content": str(_partial_content)[:2000],
                        })

                # Track tool call count
                if event_type == "tool_call":
                    self._tool_call_count += 1
                    # Execution tracking (default-on): register the in-flight
                    # execution so the interrupt paths (stop(), stale-recovery,
                    # WLM timeout/stop transitions) can terminate it — feature
                    # flag on or off. In flag-on mode the supervisor SHARES
                    # this tracker (see _get_wlm); in flag-off mode stop() and
                    # the stale observer terminate through it directly. The
                    # tracker is cleared when the tool loop returns (run()).
                    try:
                        _container_id = event.get("container_id")
                        _exec_id = event.get("exec_id")
                        _pid = event.get("pid")
                        _exec_type = (
                            "container_exec" if (_container_id and _pid) else "subprocess"
                        )
                        _wlm_now = getattr(self, "_wlm", None)
                        if _exec_type == "subprocess" and (
                            isinstance(_pid, bool)
                            or not isinstance(_pid, int)
                            or _pid <= 0
                        ):
                            # CASE (B) -- a call-START event, not a birth.  This
                            # event is emitted when the agent DECIDES to call a
                            # tool: it precedes (and is independent of) any
                            # child existing, and this loop never learns a child
                            # pid from it.  Nothing was born, so there is no
                            # kill target to record and no leak to refuse:
                            # storing a pid-less decoration would be useless at
                            # teardown, and refusing here would be a FALSE ALARM
                            # on every normal call.  DEBUG once, so a real
                            # absence is still traceable; the call's own
                            # identity (query_id/tool_call_id) is left
                            # untouched on the event and in the journal write
                            # below.
                            if not getattr(self, "_no_pid_call_debugged", False):
                                self._no_pid_call_debugged = True
                                log("DEBUG", "tools.worker",
                                    f"Execution tracking [worker={self.worker_name}]: "
                                    f"tool_call {event.get('tool_call_id')!r} carried "
                                    f"no top-level pid -- a call-start event starts "
                                    f"no child, so no kill target is registered")
                        else:
                            self._execution_tracker.register(
                                worker_id=self.worker_name,
                                query_id=(
                                    getattr(_wlm_now, "current_query_id", None)
                                    or self._current_query_id
                                ),
                                tool_call_id=event.get("tool_call_id"),
                                tool_name=event.get("name") or event.get("tool_name"),
                                container_id=_container_id,
                                exec_id=_exec_id,
                                pid=_pid,
                                type=_exec_type,
                            )
                    except WorkerHandleRegistrationError as exc:
                        # A refusal from the BIRTH path is not a nuisance log
                        # line: a child exists that nobody can name, so nothing
                        # can reap it.  Downgrading it to WARNING is exactly the
                        # swallow this invariant exists to kill -- name it and
                        # let it out.
                        log("ERROR", "tools.worker",
                            f"Execution registration REFUSED for worker "
                            f"'{self.worker_name}', tool "
                            f"{(event.get('name') or event.get('tool_name'))!r}: {exc}")
                        raise
                    except Exception as exc:
                        log("WARNING", "tools.worker",
                            f"Execution registration failed for worker "
                            f"'{self.worker_name}': {exc}")

                    # ── WRITE POINT 2: the tool now in flight ─────────────
                    # R2's replacement for a per-tool idempotency ledger: the
                    # successor gets ``{name, args_hash}`` of the LAST tool this
                    # abandoned turn called, so a post-crash replay can tell a
                    # side-effecting call from a pure one.  An UPDATE: same
                    # query id, same ``created_at``, status still ``inflight``.
                    _journal_tool = event.get("name") or event.get("tool_name")
                    if isinstance(_journal_tool, str) and _journal_tool:
                        _journal_last_tool = {
                            "name": _journal_tool,
                            "args_hash": _sha256_args(event.get("arguments")),
                        }
                        self._journal_write(
                            query_id=_journal_query_id,
                            query=query,
                            status=STATUS_INFLIGHT,
                            created_at=_journal_created_at,
                            last_tool=_journal_last_tool,
                            write_point="wp2:tool_call",
                        )

                elif event_type == "stopped":
                    stop_reason = event.get("stop_reason", "unknown")
                    final_content = json.dumps({
                        "error": f"Worker stopped: {stop_reason}",
                        "content": f"Worker stopped before producing a final response. Reason: {stop_reason}."
                    })
                    break

                elif event_type == "stop_reason":
                    reason = event.get("stop_reason", "unknown")
                    if reason == "max_turns_reached":
                        final_content = json.dumps({
                            "error": "Worker reached maximum turns",
                        })
                    break

                elif event_type == "error":
                    error_msg = event.get("error", "Unknown error")
                    final_content = json.dumps({"error": error_msg})
                    break

                # [PIPELINE:HOPS] Cache the agent's authoritative post-prune token count
                if event_type == "token_update":
                    log('DEBUG', 'pipeline.hops',
                        f"[PIPELINE:HOPS] Received token_update event: "
                        f"worker={self.worker_name} "
                        f"context_length={event.get('context_length', '?')} "
                        f"total_input={event.get('total_input', '?')} "
                        f"total_output={event.get('total_output', '?')}")
                    context_length = event.get("context_length")
                    if context_length is not None:
                        self._cached_context_tokens = int(context_length)

                        # Emit to per-worker bus so the bridge forwards to frontend
                        if self._worker_bus_adapter is not None:
                            self._worker_bus_adapter.emit_context_updated(int(context_length))

                # Keep legacy tool_execution handler for backward compatibility
                if event_type == "tool_execution":
                    tool_name = event.get("tool_name", "")
                    tool_args = event.get("tool_args", {})
                    result = event.get("result", "")

        except Exception as exc:
            logger.exception("Worker _run_tool_loop failed")
            final_content = json.dumps({"error": f"Worker execution failed: {exc}"})
        finally:
            # Drop THIS thread's pause reference (``_unbind_turn_cancel`` below
            # would clear it too, but the pairing is stated here so the turn
            # boundary stays readable).  The event itself is untouched: it is
            # the worker's, not this module's.
            _bind_pause_event(None)
            _bind_stop_event(None)
            _unbind_turn_cancel()
            if _worker_ctx_token is not None and WORKER_NAME_CONTEXTVAR is not None:
                WORKER_NAME_CONTEXTVAR.reset(_worker_ctx_token)

        self.current_task = None
        # Store elapsed time for inclusion in query result
        self._last_elapsed_val = time.monotonic() - _start

        # Detect timeout (D3). The production TimeState enum values are
        # LOWERCASE ('critical' — see agent/core/state.py), so the legacy
        # uppercase comparison never matched and soft timeouts were missed.
        # Detect robustly via any of:
        #   * restriction_reason == 'timeout' (state.py sets this when the
        #     agent's time monitor crosses the timeout threshold), or
        #   * time_state.value case-insensitively equal to 'CRITICAL', or
        #   * the loop actually ran >= timeout_seconds (belt-and-braces
        #     fallback for when the time monitor is disabled but the budget
        #     was exceeded).
        if hasattr(self, '_agent') and self._agent is not None:
            try:
                if _worker_timeout_detected(
                    self._agent.state,
                    getattr(self, '_last_elapsed_val', None),
                    getattr(self, '_timeout_seconds', None),
                ):
                    self._timeout_triggered = True
            except Exception:
                pass

        # Capture final token usage
        self._final_token_usage = self.get_current_context_tokens()

        # ── WRITE POINT 3: nothing is left to recover ───────────────────────
        # Every exit that reaches here DELIVERED (or explicitly reported) this
        # turn's work: success, a budget refusal, stop, an agent error, a stop
        # reason, an exception.  So the record goes, unconditionally -- with
        # TWO exceptions.  The DETACH park threw the turn away and has already
        # flipped the record to ``recoverable`` for its successor: clearing
        # that here would erase exactly the evidence the park exists to leave.
        # A DELIBERATE kill is the second: it cancelled the record (``cancelled``
        # + its reason), which is the TERMINAL EVIDENCE the kill exists to
        # produce -- the same principle, one status over.  ``clear_inflight``
        # deletes any record fenced to this incarnation regardless of status,
        # so without this guard the loop's own exit would erase the cancel a
        # moment after writing it.  A PAUSE needs no special case: it falls
        # through to this clear like any other completed turn (the turn was
        # drained, not lost).
        if not _journal_parked and self._journal_cancel_reason is None:
            self._journal_clear()

        return final_content

    # ── worker-scoped container cleanup ───────────────────────────────────────────────

    def _is_worker_owned_container(self, container: Any) -> bool:
        """Return True when ``container`` belongs to this worker.

        Ownership is established by an EXACT match: the
        ``thoughtmachine.worker`` label value must equal this worker's owner
        identity (``<session_id or 'unknown'>:<worker_name>`` — see module
        docstring). Stale/mismatched values (sibling workers, bare names,
        previous sessions) are ignored.

        The lifecycle-class exclusion is folded into this predicate (rather
        than living in the teardown loop) so the ownership gate and the
        teardown sweep share ONE seam: ownership is True only when the
        container is worker-labelled AND resolves to an ephemeral class.
        FAIL-OPEN on an unresolvable class (recordless container).
        """
        labels = getattr(container, "labels", None)
        if labels is None and isinstance(container, dict):
            labels = container.get("labels")
        if not labels:
            return False
        if labels.get(_WORKER_CONTAINER_LABEL) != self.owner_identity:
            return False
        return not is_worker_teardown_excluded_container(container)

    def _cleanup_worker_containers(self) -> None:
        """Stop and remove containers owned by this worker.

        Idempotent (runs at most once per thread, guarded by
        ``_containers_cleaned``) and never raises, so it is safe to call
        from every teardown path — ``run()``'s finally block and
        ``_action_stop``'s finally paths — without masking the worker's
        own terminal status. Only containers carrying the
        worker-ownership label are touched; resource containers are always
        excluded (see ``is_resource_container``).
        """
        if getattr(self, "_containers_cleaned", False):
            return
        self._containers_cleaned = True
        cm = getattr(self, "_container_manager", None)
        if cm is None:
            return
        try:
            listed = cm.list_containers()
        except Exception:
            return
        if listed is None:
            return
        if not isinstance(listed, (list, tuple)):
            try:
                listed = list(listed)
            except TypeError:
                return
        for container in listed:
            try:
                if is_resource_container(container):
                    continue
                if not self._is_worker_owned_container(container):
                    continue
                if isinstance(container, dict):
                    target = container.get("container_id") or container.get("name")
                else:
                    target = container
                if target is None:
                    continue
                try:
                    cm.stop(target)
                except Exception:
                    pass
                try:
                    cm.remove(target)
                except Exception:
                    pass
            except Exception:
                continue

    # ── thread run loop ────────────────────────────────────────────

    def run(self) -> None:
        """Main worker loop — processes queries until stop is signalled.

        Creates the Agent and WorkerContext lazily on first query,
        reusing them for subsequent queries to maintain conversation state.
        """
        # Resolve shared event-bus state through the tools.workspace.worker
        # facade so that mock.patch("tools.workspace.worker.EventBus" /
        # "register_worker_event_bus" / "unregister_worker_event_bus" /
        # "global_event_bus", ...) (used by tests) is observed here too; the
        # facade re-export bindings are the ones tests replace. Falls back to
        # this module's own bindings while the facade is not fully imported.
        try:
            from tools.workspace.worker import (
                EventBus,
                register_worker_event_bus,
                unregister_worker_event_bus,
                global_event_bus,
            )
        except ImportError:
            pass
        self.last_heartbeat = datetime.now(timezone.utc).isoformat()
        # Worker tray truth: run() executes exactly once per thread, so this
        # is the worker's birth timestamp.
        self.started_at = datetime.now(timezone.utc).isoformat()

        try:
            # ── Load persisted context or create fresh ────────────────
            self._worker_ctx = self._load_context()

            # The live thread ids (real parent session/workspace resolved at
            # spawn) are authoritative over any ids persisted in context.json
            # (an older run may have stored a phantom worker-<uuid> session id
            # or no workspace id at all).
            if self._worker_ctx is not None:
                if self.session_id:
                    self._worker_ctx.session_id = self.session_id
                if self.workspace_id:
                    self._worker_ctx.workspace_id = self.workspace_id

            # Override persisted status/error with live thread state
            self.status = "ready"
            self.error = None
            self._write_status_file()
            # ── Observe-only: a stop request set before run() ─────────
            # _stop_event is created in __init__ (see the inter-thread
            # communication block) and is never assigned outside this file, so
            # it cannot be inherited from a previous life of this instance id —
            # the only way it is already set here is that something really did
            # request this instance to stop (stop() itself, a command-file
            # poll, or the WLM) after it was constructed. Clearing it would
            # discard a genuine stop, so this path deliberately only reports.
            # The main loop below honours the flag and exits; the caller sees a
            # bounded failure, not a hang (see the spawn-side read).
            if self._stop_event.is_set():
                log("WARNING", "tools.worker",
                    f"Worker '{self.worker_name}' instance {self.instance_id} "
                    "was stopped before it started running; observed an "
                    "already-set stop request (not cleared: it is a real "
                    "stop for this instance)")
            # Create per-worker EventBus early so _publish_event below works
            self._event_bus = EventBus()
            register_worker_event_bus(
                self.session_id or "",
                self.worker_name,
                self._event_bus,
                instance_id=self.instance_id,
                epoch=self._generation,
                workspace_id=self.workspace_id,
            )
            # Attach EventLogger to this worker's per-worker bus
            try:
                from agent.logging.event_logger import EventLogger
                EventLogger.instance().attach_worker_bus(self.worker_name, self._event_bus)
            except Exception:
                pass
            # Publish WORKER_SPAWNED to the global bus so the bridge can
            # discover and subscribe to this worker's per-worker EventBus
            # immediately, rather than waiting for the first query.
            if global_event_bus is not None and EventType is not None and create_event is not None:
                try:
                    evt = create_event(
                        EventType.WORKER_SPAWNED,
                        source=f"worker:{self.worker_name}",
                        session_id=self.session_id or "",
                        data={
                            "session_id": self.session_id or "",
                            "worker_name": self.worker_name,
                            "instance_id": self.instance_id,
                            "instance_label": self.instance_label,
                            "current_context_tokens": self.get_current_context_tokens(),
                            "max_context_tokens": self.max_context_tokens,
                            "status": "ready",
                        },
                    )
                    global_event_bus.publish(evt)
                    # WARNING, not DEBUG: the runtime threshold is WARNING in both the parent and the worker child, so anything lower is invisible in logs/backend_startup.log.
                    logger.warning(
                        "Published WORKER_SPAWNED for worker '%s' instance %s",
                        self.worker_name, self.instance_id,
                    )
                except Exception as exc:
                    logger.warning(
                        "WORKER_SPAWNED publish FAILED for worker '%s' "
                        "instance %s: %s",
                        self.worker_name, self.instance_id, exc,
                    )
            # Also publish to the per-worker bus for local subscribers
            self._publish_event('worker_spawned', {'status': 'ready'})
            if self._worker_ctx is None:
                # Load system prompt from definition
                system_prompt = self.definition.get(
                    "system_prompt",
                    DEFAULT_WORKER_SYSTEM_PROMPT,
                )
                user_history = [
                    {"role": "system", "content": system_prompt}
                ]
                if self._initial_context:
                    ic_message = initial_context_message(self._initial_context)
                    ic_payload = ic_message["content"]
                    # Auditability without leaking the brief: record only the
                    # payload length and a short digest of the exact string
                    # appended. Briefings can carry secrets, so no preview.
                    logger.debug(
                        "Initial context payload for worker '%s': %d chars, sha256=%s",
                        self.worker_name,
                        len(ic_payload),
                        hashlib.sha256(ic_payload.encode("utf-8")).hexdigest()[:12],
                    )
                    user_history.append(ic_message)
                # Reset cached token count for a fresh run
                self._cached_context_tokens = None
                self._worker_ctx = WorkerContext(
                    session_id=self.session_id,
                    workspace_id=self.workspace_id,
                    worker_name=self.worker_name,
                    user_history=user_history,
                )

                # ── Fix 2: Auto-process initial context query ──
                # When spawn provides context with a "query" key, the worker
                # should start working immediately without requiring a
                # separate query action. We push the query into the input
                # queue so the existing loop (agent creation + _run_tool_loop)
                # handles it naturally.
                if self._initial_context:
                    initial_query = self._initial_context.get("query")
                    if initial_query:
                        logger.debug(
                            "Auto-queueing initial query for worker '%s'",
                            self.worker_name,
                        )
                        self._input_queue.put(initial_query)

            else:
                # ── Context loaded from disk: merge initial_context if provided ──
                # When context.json exists, we preserve the loaded conversation and
                # merge _initial_context into it rather than replacing it.
                if self._initial_context:
                    # F1: prune an incomplete attempt for a DIFFERENT query
                    # before merging the new context. Prevents context doubling
                    # on force-respawn after a soft timeout: the loaded
                    # history's last attempt belongs to a previous task
                    # (last_query != new query) and never completed
                    # (last_query != last_completed_query). Completed attempts
                    # are preserved.
                    initial_query = self._initial_context.get("query")
                    if initial_query:
                        if self._wlm_flag_enabled() and getattr(self, "_wlm", None) is not None:
                            self._prune_abandoned_attempt_via_wlm(initial_query)
                        else:
                            self._prune_stale_attempt_before_merge(initial_query)
                    # Add the initial context as the conversation's first user
                    # message for continuity -- NOT as a system message, which
                    # ensure_system_prompt would delete (see
                    # initial_context_message).
                    ctx_msg = initial_context_message(self._initial_context)
                    # Check if this initial_context was already injected (avoid duplicates
                    # on repeated spawn calls)
                    already_present = any(
                        msg.get("content", "") == ctx_msg["content"]
                        for msg in self._worker_ctx.user_history
                    )
                    if not already_present:
                        self._worker_ctx.user_history.append(ctx_msg)
                        logger.debug(
                            "Merged initial_context into loaded context for worker '%s'",
                            self.worker_name,
                        )
                    # Auto-queue the query if present
                    if initial_query:
                        logger.debug(
                            "Auto-queueing initial query for worker '%s' (loaded context)",
                            self.worker_name,
                        )
                        self._input_queue.put(initial_query)

            self._save_context()

            while not self._stop_event.is_set():
                # Check for command.json before blocking on input queue
                self._poll_command()
                if self._stop_event.is_set():
                    break
                # Wait for the next query with a 2-second timeout
                # so we can also poll for command.json periodically
                try:
                    raw = self._input_queue.get(timeout=2.0)
                except queue.Empty:
                    self._heartbeat_tick()
                    # LEVEL, not edge: a pause that lands after the park exit
                    # overwrote the status -- or whose wake-up sentinel the
                    # park-exit drain ate -- has no entry edge left to write
                    # "paused", so re-derive it from the level on every tick.
                    self._reassert_parked_status()
                    continue
                if self._stop_event.is_set():
                    break
                if raw is _PARK_SENTINEL or raw is None:
                    # ``_PARK_SENTINEL`` means "wake and re-read the flags" and
                    # nothing else; a bare ``None`` keeps its unambiguous
                    # meaning: STOP.  Both used to be a bare ``None``, so a
                    # leftover wake-up marker consumed after ``resume()`` had
                    # already cleared the park/pause levels read as STOP and
                    # broke the loop with work still queued (BUG 1).
                    if self._holding_park():
                        # PHASE 2.1a: a park entered because of a detach
                        # reports 'detached', not 'paused'.
                        self.status = "detached" if self._detach_requested else "paused"
                        self._write_status_file()
                        self._publish_event('worker_paused', {
                            'status': 'paused',
                            'worker_name': self.worker_name,
                            'session_id': self.session_id or "",
                            'current_context_tokens': self.get_current_context_tokens(),
                            'max_context_tokens': self.max_context_tokens,
                            'notice': PAUSE_NOTICE_TEXT,
                        })
                        if global_event_bus is not None and EventType is not None and create_event is not None:
                            try:
                                evt = create_event(
                                    EventType.WORKER_STATUS,
                                    data={
                                        "session_id": self.session_id or "",
                                        "worker_name": self.worker_name,
                                        "instance_id": self.instance_id,
                                        "instance_label": self.instance_label,
                                        "status": "paused",
                                        "current_context_tokens": self.get_current_context_tokens(),
                                        "max_context_tokens": self.max_context_tokens,
                                        "started_at": self.started_at,
                                        "last_query_at": self.last_query_at,
                                        "paused_manually": bool(self._manual_only_pause),
                                    },
                                    source=f"worker:{self.worker_name}",
                                    session_id=self.session_id or "",
                                )
                                global_event_bus.publish(evt)
                            except Exception:
                                pass
                        self.current_task = None
                        self.last_heartbeat = datetime.now(timezone.utc).isoformat()
                        # Block until resumed (or stopped)
                        while self._holding_park() and not self._stop_event.is_set():
                            # LEVEL, not edge: re-derive "paused" HERE, so a
                            # pause() that re-set the level while this hold was
                            # unwinding cannot leave a parked worker "ready".
                            self._reassert_parked_status()
                            # DEAF-PARK FIX: a parked worker must still notice
                            # cross-process control.  Without this poll a
                            # command.json 'kill' (the ONLY terminating action,
                            # PHASE 2.1a) was invisible while parked, so the
                            # worker could not be terminated at all until the
                            # detached TTL swept it -- and a 'stop' could not
                            # convert a pause-park into a detach.  Costs one
                            # stat/parse per wake-up (1 s cadence, no
                            # busy-spin).
                            self._poll_command()
                            # The poll can KILL this worker (a command.json
                            # 'kill' sets _stop_event): leave the wake-up at
                            # once instead of sleeping out the remaining wait.
                            if self._stop_event.is_set():
                                break
                            self._heartbeat_tick()
                            self._resume_event.wait(1.0)
                        if self._stop_event.is_set():
                            break
                        # Resume — transition back to ready
                        self.status = "ready"
                        self._resume_event.clear()
                        self._write_status_file()
                        self._publish_event('worker_resumed', {
                            'status': 'ready',
                            'worker_name': self.worker_name,
                            'session_id': self.session_id or "",
                            'current_context_tokens': self.get_current_context_tokens(),
                            'max_context_tokens': self.max_context_tokens,
                        })
                        if global_event_bus is not None and EventType is not None and create_event is not None:
                            try:
                                evt = create_event(
                                    EventType.WORKER_STATUS,
                                    data={
                                        "session_id": self.session_id or "",
                                        "worker_name": self.worker_name,
                                        "instance_id": self.instance_id,
                                        "instance_label": self.instance_label,
                                        "status": "ready",
                                        "current_context_tokens": self.get_current_context_tokens(),
                                        "max_context_tokens": self.max_context_tokens,
                                        "started_at": self.started_at,
                                        "last_query_at": self.last_query_at,
                                        "paused_manually": bool(self._manual_only_pause),
                                    },
                                    source=f"worker:{self.worker_name}",
                                    session_id=self.session_id or "",
                                )
                                global_event_bus.publish(evt)
                            except Exception:
                                pass
                        # Drain stale park markers / None unblock signals left
                        # by pause() so they are not mistaken for a stop.
                        # PHASE 2.1b: the surviving (real) items are re-appended
                        # in their ORIGINAL order.  Re-putting only the first
                        # one would send it to the TAIL and break the strict
                        # FIFO drain order of the queue.
                        leftover = []
                        try:
                            while True:
                                item = self._input_queue.get_nowait()
                                if item is not None and item is not _PARK_SENTINEL:
                                    leftover.append(item)
                        except queue.Empty:
                            pass
                        for item in leftover:
                            self._input_queue.put(item)
                        continue
                    if raw is _PARK_SENTINEL:
                        # A stale wake-up marker: ``resume()`` already cleared
                        # ``_park_event``, so this is a no-op -- NOT a stop
                        # and NOT an immediate re-park.  Discard and continue.
                        continue
                    # Bare None with no pause and no stop event is the legacy
                    # stop sentinel. Preserve that contract.
                    break
                # send_query enqueues (query_id, query[, reply_q]) tuples so
                # replies can be correlated and routed to the caller's private
                # queue; plain-string producers (WLM handler, initial
                # auto-query, stop/pause markers) carry no id and keep the
                # shared _output_queue fallback.
                if isinstance(raw, tuple) and len(raw) == 3:
                    query_id, query, reply_q = raw
                elif isinstance(raw, tuple) and len(raw) == 2:
                    query_id, query = raw
                    reply_q = None
                else:
                    query_id, query, reply_q = None, raw, None
                # PHASE 2.1b: the job has left the queue and is now the single
                # in-flight query, so it is no longer rejectable as queued.
                self._discard_pending_job(query_id)
                self._current_query_id = query_id
                self._current_reply_queue = reply_q

                # F1: record the most recent query dequeued (even if it times
                # out mid-attempt) so a later force-respawn can tell whether
                # the last attempt completed.
                self._last_query = query
                # Worker tray truth: record when this worker accepted a query.
                self.last_query_at = datetime.now(timezone.utc).isoformat()

                # ── Create Agent lazily (first query only) ────────────
                if self._agent is None:
                    agent_cfg = self._build_agent_config()
                    if agent_cfg is None:
                        reply = json.dumps({
                            "error": "Cannot create Agent: invalid agent_config",
                            **({"query_id": self._current_query_id}
                               if self._current_query_id is not None else {}),
                        })
                        self._emit_reply(reply)
                        break
                    # Lazy import to avoid circular dep: agent.core.agent ↔ tools
                    try:
                        from agent.core.agent import Agent
                    except ImportError:
                        reply = json.dumps({
                            "error": "Cannot create Agent: module not importable",
                            **({"query_id": self._current_query_id}
                               if self._current_query_id is not None else {}),
                        })
                        self._emit_reply(reply)
                        break

                    # Publish WORKER_SPAWNED is now handled earlier in run() —
                    # no need for a duplicate lazy publish here.
                    #
                    # An exception escaping Agent construction would kill this
                    # worker thread with a stack trace and leave the caller
                    # waiting until its spawn timeout, so every failure here
                    # becomes a clean error reply for the current query.
                    # ``InvalidConfigError`` (missing provider key, raised by
                    # ProviderFactory) is matched by class NAME to avoid
                    # importing the LLM layer into this module.
                    try:
                        self._agent = Agent(
                            config=agent_cfg,
                            session=self._worker_ctx,
                            event_bus=self._event_bus,
                        )
                    except Exception as exc:
                        _type_name = type(exc).__name__
                        _exc_text = str(exc)
                        if _type_name == 'InvalidConfigError' or 'No API key' in _exc_text:
                            # ``_build_agent_config`` returns an AgentConfig
                            # instance (not a dict), so read the provider off
                            # the model instead of mapping-style access.
                            _provider = getattr(agent_cfg, 'provider_type', None) or 'unknown'
                            _error = (
                                f"Cannot create Agent: no API key available for "
                                f"provider '{_provider}'. The parent agent did not "
                                f"inherit its provider key to this worker; an "
                                f"operator can make one available by setting "
                                f"{str(_provider).upper()}_API_KEY in the "
                                f"environment."
                            )
                        else:
                            _error = f"Cannot create Agent: {_type_name}: {_exc_text}"
                        reply = json.dumps({
                            "error": _error,
                            **({"query_id": self._current_query_id}
                               if self._current_query_id is not None else {}),
                        })
                        self._emit_reply(reply)
                        break

                # ── Fix 1.2: Set busy before processing query ───────────
                self.status = "busy"
                self._write_status_file()
                self._publish_event('worker_status', {'status': 'busy', 'current_task': self.current_task})
                # Also publish to global_event_bus so the bridge receives it
                if global_event_bus is not None and EventType is not None and create_event is not None:
                    try:
                        evt = create_event(
                            EventType.WORKER_STATUS,
                            data={
                                "session_id": self.session_id or "",
                                "worker_name": self.worker_name,
                                "instance_id": self.instance_id,
                                "instance_label": self.instance_label,
                                "status": "busy",
                                "current_task": self.current_task,
                                "current_context_tokens": self.get_current_context_tokens(),
                                "max_context_tokens": self.max_context_tokens,
                                "started_at": self.started_at,
                                "last_query_at": self.last_query_at,
                                "paused_manually": bool(self._manual_only_pause),
                            },
                            source=f"worker:{self.worker_name}",
                            session_id=self.session_id or "",
                        )
                        global_event_bus.publish(evt)
                    except Exception:
                        pass
                self._publish_global_event(EventType.WORKER_RUNNING, {
                    "status": "busy",
                    "current_task": self.current_task,
                    "current_context_tokens": self.get_current_context_tokens(),
                    "max_context_tokens": self.max_context_tokens,
                    **({"query_id": self._current_query_id}
                       if self._current_query_id is not None else {}),
                })
                # ── Reset turn/time state per query ────────────────────────
                # Each query is an isolated unit — reset turn counter and
                # time tracking so the restriction pipeline starts fresh.
                if self._agent is not None and hasattr(self._agent, 'state'):
                    self._agent.state.current_turn = 0
                    if TurnState is not None:
                        self._agent.state.turn_state = TurnState.LOW
                        self._agent.state.last_turn_warning_state = TurnState.LOW
                    _cp_before_restrictions_active = getattr(self._agent.state, 'restrictions_active', None)
                    _cp_before_restriction_reason = getattr(self._agent.state, 'restriction_reason', None)
                    # RESTRICTION ORIGIN -- measured, not guessed. Was the
                    # restriction ALREADY on when this turn began? Read here,
                    # before the clearing below destroys the evidence, and
                    # published as ``telemetry.restriction_origin`` so a reader
                    # can tell 'new' (this turn hit the wall) from 'carried'
                    # (the turn inherited a wall it never touched).
                    self._restriction_carried_in = bool(
                        _cp_before_restrictions_active
                        or _cp_before_restriction_reason is not None
                    )
                    self._agent.state.restrictions_active = False
                    self._agent.state.restrictions_pending = False
                    self._agent.state.restriction_reason = None
                    log('INFO', '[CONTROL_PLANE_WORKER_CLEAR]', f'state_id={id(self._agent.state)} before_restrictions_active={_cp_before_restrictions_active} before_restriction_reason={_cp_before_restriction_reason} after_restrictions_active={getattr(self._agent.state, "restrictions_active", None)} after_restriction_reason={getattr(self._agent.state, "restriction_reason", None)} session_id={self.session_id or "unknown"}')
                    # wall-clock time; agent.py uses time.time() for consistency
                    self._agent.state.time_start = time.time()
                    if TimeState is not None:
                        self._agent.state.last_time_warning_state = TimeState.LOW
                    # TOKEN LADDER, refreshed from the LEVEL (Finding A). The
                    # clearing above resets ``restrictions_active`` and
                    # ``restriction_reason`` but left ``token_state`` and
                    # ``last_token_warning_state`` at CRITICAL from the previous
                    # query. The next ``update_token_state`` then saw
                    # CRITICAL -> CRITICAL: no upward transition, so NO
                    # ``token_warning`` event was emitted, while the immediate-
                    # activation branch re-armed the restriction anyway. A
                    # re-query of a still-critical worker was therefore
                    # re-restricted in TOTAL SILENCE. Reset the two gauges and
                    # the fired flag so the ladder re-derives from the
                    # conversation's real size on the next update -- and says
                    # so when it does.
                    if TokenState is not None:
                        self._agent.state.token_state = TokenState.LOW
                        self._agent.state.last_token_warning_state = TokenState.LOW
                    self._agent.state._token_warning_has_fired = False
                # A soft timeout is per-query: clear the sticky flag so the
                # next query starts fresh (same per-query reset semantics as
                # the turn/time state above, but independent of the agent).
                self._timeout_triggered = False

                try:
                    # Control-plane scope for this turn.  worker_name /
                    # session_id / instance_id / workspace_id / query_id are
                    # all in hand here and nowhere else in one place, so the
                    # turn opens the scope ONCE and every control action taken
                    # inside it inherits the actor without threading five
                    # arguments down the stack.  A new thread does NOT inherit
                    # this scope (see agent/control_ledger.py); a turn run
                    # elsewhere must open its own.
                    with control_ledger.scope(
                        workspace_id=self.workspace_id,
                        session_id=self.session_id,
                        worker_name=self.worker_name,
                        instance_id=self.instance_id,
                        query_id=self._current_query_id,
                    ):
                        reply = self._run_tool_loop(query)
                finally:
                    # Execution tracking (default-on): the in-flight tool
                    # calls have completed (or the loop was interrupted) —
                    # forget them so a later stop() never kills stale pids.
                    # Flag-on mode clears the same tracker via the
                    # supervisor's transition_idle; clearing here is an
                    # idempotent no-op in that window.
                    try:
                        self._execution_tracker.clear()
                    except Exception:
                        pass

                # ── PARK AFTER TURN ("Call Back"/keep running) ──
                # The turn above produced its OWN result, so the deferred park
                # may land now.  This placement IS the feature: entering it
                # after _run_tool_loop returns means the work is finished, not
                # begun -- detach() would have set _turn_cancel and thrown the
                # turn away.  A kill that landed during the turn wins
                # absolutely (_stop_event set -> no park; the report is
                # written 'killed' by kill()).
                if self._park_after_turn and not self._stop_event.is_set():
                    self._enter_park_after_turn(reply)

                # Check if worker was paused during the tool loop
                if self._holding_park():
                    # A keep-running park ("Call Back") CONCLUDED its turn: the
                    # work is FINISHED, so the job and its envelope are
                    # 'completed' -- never 'paused', which would report an
                    # interruption that did not happen.
                    _parked_job_status = (
                        "completed" if self._parked_keeping_turn else "paused"
                    )
                    # Preserve paused status — don't overwrite with "ready"
                    # PHASE 2.1a: a detach-requested park reports 'detached'.
                    self.status = "detached" if self._detach_requested else "paused"
                    self._write_status_file()
                    self._publish_event('worker_paused', {
                        'status': 'paused',
                        'worker_name': self.worker_name,
                        'session_id': self.session_id or "",
                        'current_context_tokens': self.get_current_context_tokens(),
                        'max_context_tokens': self.max_context_tokens,
                        'notice': PAUSE_NOTICE_TEXT,
                    })
                    # Also publish to global_event_bus so the bridge receives it
                    if global_event_bus is not None and EventType is not None and create_event is not None:
                        try:
                            evt = create_event(
                                EventType.WORKER_STATUS,
                                data={
                                    "session_id": self.session_id or "",
                                    "worker_name": self.worker_name,
                                    "instance_id": self.instance_id,
                                    "instance_label": self.instance_label,
                                    "status": "paused",
                                    "current_context_tokens": self.get_current_context_tokens(),
                                    "max_context_tokens": self.max_context_tokens,
                                    "started_at": self.started_at,
                                    "last_query_at": self.last_query_at,
                                    "paused_manually": bool(self._manual_only_pause),
                                },
                                source=f"worker:{self.worker_name}",
                                session_id=self.session_id or "",
                            )
                            global_event_bus.publish(evt)
                        except Exception:
                            pass

                    self.current_task = None
                    self.last_heartbeat = datetime.now(timezone.utc).isoformat()

                    # Persist context before blocking
                    if self._worker_ctx is not None:
                        self._worker_ctx.compact_after_summary()
                    self._save_context()

                    # Terminalize any in-flight job: a Pause All during an
                    # async job must not strand it as 'running' forever, and a
                    # later resume must not complete or restart it (BUG 2).
                    if self._current_query_id is not None:
                        try:
                            _registry = _get_worker_job_registry()
                            if _registry is not None:
                                _registry.terminalize(
                                    self._current_query_id,
                                    status=_parked_job_status,
                                    envelope={"content": reply, "status": _parked_job_status},
                                    worker_name=self.worker_name,
                                    session_id=self.session_id or "",
                                    instance_id=self.instance_id,
                                )
                        except Exception:
                            pass

                    # Send the pause response back to the waiting tool call.
                    # A correlated (legacy send_query) caller needs the query id
                    # echoed so it can accept the reply; plain-string producers
                    # (WLM handler, spawn auto-query) keep the raw reply.
                    if self._current_query_id is not None:
                        self._emit_reply(json.dumps({
                            "content": reply,
                            "status": _parked_job_status,
                            "query_id": self._current_query_id,
                        }))
                    else:
                        self._emit_reply(reply)

                    # Block until resumed (or stopped)
                    while self._holding_park() and not self._stop_event.is_set():
                        # LEVEL, not edge (same as the park loop above): a pause
                        # that lands mid-exit must not leave this hold -- and the
                        # status it publishes -- saying "ready".
                        self._reassert_parked_status()
                        # DEAF-PARK FIX (same as the park loop above): poll for
                        # a cross-process command while parked, so 'kill'
                        # terminates and 'stop' detaches instead of both being
                        # swallowed until the detached TTL expires.
                        self._poll_command()
                        # A 'kill' poll sets _stop_event -- do not sleep out the
                        # rest of this wake-up before leaving the park loop.
                        if self._stop_event.is_set():
                            break
                        self._heartbeat_tick()
                        self._resume_event.wait(1.0)

                    if self._stop_event.is_set():
                        break

                    # Resume — transition back to ready
                    self.status = "ready"
                    self._resume_event.clear()
                    self._write_status_file()
                    self._publish_event('worker_resumed', {
                        'status': 'ready',
                        'worker_name': self.worker_name,
                        'session_id': self.session_id or "",
                        'current_context_tokens': self.get_current_context_tokens(),
                        'max_context_tokens': self.max_context_tokens,
                    })
                    if global_event_bus is not None and EventType is not None and create_event is not None:
                        try:
                            evt = create_event(
                                EventType.WORKER_STATUS,
                                data={
                                    "session_id": self.session_id or "",
                                    "worker_name": self.worker_name,
                                    "instance_id": self.instance_id,
                                    "instance_label": self.instance_label,
                                    "status": "ready",
                                    "current_context_tokens": self.get_current_context_tokens(),
                                    "max_context_tokens": self.max_context_tokens,
                                    "started_at": self.started_at,
                                    "last_query_at": self.last_query_at,
                                    "paused_manually": bool(self._manual_only_pause),
                                },
                                source=f"worker:{self.worker_name}",
                                session_id=self.session_id or "",
                            )
                            global_event_bus.publish(evt)
                        except Exception:
                            pass

                    # Drain stale park markers / None unblock signals from the
                    # input queue.  These are left behind by pause() or _poll_command()
                    # when the worker was busy in _run_tool_loop.  Without
                    # this drain, the main loop interprets them as stop
                    # signals (line 1172) and exits immediately after resume.
                    # PHASE 2.1b: the surviving (real) items are re-appended in
                    # their ORIGINAL order — re-putting only the first one
                    # would send it to the TAIL and break strict FIFO order.
                    leftover = []
                    try:
                        while True:
                            item = self._input_queue.get_nowait()
                            if item is not None and item is not _PARK_SENTINEL:
                                leftover.append(item)
                    except queue.Empty:
                        pass
                    for item in leftover:
                        self._input_queue.put(item)

                    # Continue the outer loop to wait for next query
                    continue

                # Back to ready after query completes (not paused)
                self.status = "ready"
                self._write_status_file()
                self._publish_event('worker_status', {'status': 'ready'})
                # Also publish to global_event_bus so the bridge receives it
                if global_event_bus is not None and EventType is not None and create_event is not None:
                    try:
                        evt = create_event(
                            EventType.WORKER_STATUS,
                            data={
                                "session_id": self.session_id or "",
                                "worker_name": self.worker_name,
                                "instance_id": self.instance_id,
                                "instance_label": self.instance_label,
                                "status": "ready",
                                "current_context_tokens": self.get_current_context_tokens(),
                                "max_context_tokens": self.max_context_tokens,
                                "started_at": self.started_at,
                                "last_query_at": self.last_query_at,
                                "paused_manually": bool(self._manual_only_pause),
                            },
                            source=f"worker:{self.worker_name}",
                            session_id=self.session_id or "",
                        )
                        global_event_bus.publish(evt)
                    except Exception:
                        pass

                self.current_task = None
                self.last_heartbeat = datetime.now(timezone.utc).isoformat()

                # F1: mark this query as completed — unless a soft timeout cut
                # it short, in which case the attempt is left incomplete so a
                # later force-respawn can prune it.
                if not self._timeout_triggered:
                    self._last_completed_query = query

                # Compact conversation history after summarization
                # (Agent inserts summary messages but doesn't remove old ones)
                if self._worker_ctx is not None:
                    self._worker_ctx.compact_after_summary()

                # Persist and log
                if self._wlm_flag_enabled() and getattr(self, "_wlm", None) is not None:
                    try:
                        self._last_query_id = self._wlm.current_query_id
                    except Exception:
                        pass
                self._save_context()

                # Send the response back to the waiting tool call

                # Build telemetry (D11). Two additions, each NULL when the fact
                # is not knowable -- a defaulted value would read as evidence:
                #   * ``restriction_reason``: the agent-state reason this turn
                #     ended restricted under (None when the turn was free);
                #   * ``cut``: the cut this turn suffered, if any. D3: a
                #     recorded cut always NAMES its owner, 'unknown' when the
                #     owner cannot be determined -- never a guess.
                # ``restriction_reason`` is cleared by run()'s per-query reset,
                # so a value here IS this turn's restriction -- no extra
                # "was it active?" guess is needed (and a duck-typed state that
                # only carries the reason still reports it).
                #
                # ``restriction_origin`` is the DISCRIMINATOR that a bare
                # reason cannot give: 'new' when this turn crossed the line
                # itself, 'carried' when the restriction was already on when
                # the turn started (run()'s per-query reset captured that before
                # clearing the state), None when there was no restriction at
                # all. It is derived from a measurement, never inferred from
                # the reason's value.
                _turn_state = getattr(getattr(self, "_agent", None), "state", None)
                _restriction_reason = getattr(_turn_state, "restriction_reason", None)
                _restriction_origin = None
                if _restriction_reason is not None:
                    _restriction_origin = (
                        "carried"
                        if getattr(self, "_restriction_carried_in", False)
                        else "new"
                    )
                _cut = None
                if self._timeout_triggered or _restriction_reason is not None:
                    # The ONE clock: the budget resolved at dispatch and stored
                    # on this thread (``_time_budget``). Absent it (a bare
                    # thread, a duck-typed double) the requested/clamped facts
                    # are unknown -> None, while the effective bound the loop
                    # actually ran against is still ``_timeout_seconds``.
                    _budget = getattr(self, "_time_budget", None)
                    if not isinstance(_budget, TimeBudget):
                        _budget = None
                    _cut = {
                        "requested_seconds": (
                            _budget.requested if _budget is not None else None
                        ),
                        "effective_seconds": (
                            _budget.effective
                            if _budget is not None
                            else getattr(self, "_timeout_seconds", None)
                        ),
                        "clamped": _budget.clamped if _budget is not None else None,
                        "clamped_by": (
                            _budget.clamped_by if _budget is not None else None
                        ),
                        # An agent-state restriction IS the agent's own turn
                        # limit: the loop stops issuing tool calls. It is never
                        # the spawner, which only sets bounds and never cuts a
                        # running turn.
                        "cut_by": (
                            "agent_turn_restriction"
                            if _restriction_reason is not None
                            else "unknown"
                        ),
                        # Same discriminator as the envelope's telemetry, put
                        # WHERE THE READER LOOKS: consumers of a cut read the
                        # cut block, and 'cut_by: agent_turn_restriction' alone
                        # cannot say whether the wall was hit here or inherited.
                        "restriction_origin": _restriction_origin,
                    }
                telemetry = {
                    "elapsed_seconds": round(self._last_elapsed_val, 1) if self._last_elapsed_val else None,
                    "tool_call_count": self._tool_call_count,
                    "timeout_triggered": self._timeout_triggered,
                    # CONTEXT LENGTH: how big the conversation was when this
                    # turn ended. A LEVEL, re-measured every turn and lowered by
                    # compaction -- NOT cumulative and NOT spend. It can (and
                    # does) go DOWN between turns of one session.
                    "context_tokens": self._final_token_usage,
                    # DEPRECATED ALIAS of ``context_tokens``, kept populated for
                    # consumers that already read ``token_usage`` (the main
                    # agent's Worker envelope, older UIs). Same number, same
                    # meaning: CONTEXT LENGTH, not spend. Do not add a second
                    # meaning to it.
                    "token_usage": self._final_token_usage,
                    "restriction_reason": _restriction_reason,
                    "restriction_origin": _restriction_origin,
                    "cut": _cut,
                }

                # Determine status for force-stop cases. A soft timeout is
                # terminal for the attempt even when the agent emitted a
                # 'progress' status: the envelope must report 'timeout' so the
                # caller surfaces the worker's own timeout instead of a
                # still-running impression (D3).
                status = self._respond_metadata.get("status")
                if self._timeout_triggered:
                    status = "timeout"

                # Build envelope
                envelope = {
                    "content": reply if reply else "Worker finished with no output.",
                    "status": status,
                    "confidence": self._respond_metadata.get("confidence"),
                    "meta": self._respond_metadata.get("meta"),
                    "telemetry": telemetry,
                }

                # Legacy path: expose this attempt's query id in the envelope
                # so send_query can correlate replies even when multiple
                # callers overlap. The WLM block below keeps precedence when
                # the supervisor is active (plain-string producer, so this
                # legacy stamp stays None in that case anyway).
                if self._current_query_id is not None:
                    envelope["query_id"] = self._current_query_id

                # WLM: expose the supervisor's query id in the envelope so the
                # caller can correlate the reply with the lifecycle manager.
                if self._wlm_flag_enabled() and getattr(self, "_wlm", None) is not None:
                    try:
                        envelope["query_id"] = self._wlm.current_query_id
                    except Exception:
                        pass

                # If reply is already JSON (error case), parse and merge
                if reply:
                    try:
                        parsed_reply = json.loads(reply)
                        if isinstance(parsed_reply, dict):
                            if "error" in parsed_reply:
                                envelope["content"] = parsed_reply.get("error", reply)
                                envelope["status"] = envelope["status"] or ("timeout" if self._timeout_triggered else "error")
                            else:
                                envelope["content"] = reply
                    except (json.JSONDecodeError, TypeError):
                        envelope["content"] = reply

                # The envelope status is a terminal claim, and every reader
                # downstream treats a missing one by degrading toward success:
                # JobRegistry only advances on TERMINAL_STATUSES, the
                # _JOB_TERMINAL check skips a null status, and
                # _reply_terminal_status() falls back to "completed". So a null
                # here makes each reader guess, and the guesses disagree with
                # each other. Refuse at THIS layer rather than forward a claim
                # the producer never made: the attempt has already ended (the
                # timeout override above and the error merge just above are the
                # only two ways it can end abnormally), so "completed" is the
                # status this path can evidence.
                if envelope.get("status") is None:
                    logger.warning(
                        "worker.envelope: refusing to publish a null reply status "
                        "for a finished attempt (worker=%s, timeout_triggered=%s); "
                        "publishing 'completed', the status this attempt evidences",
                        self.worker_name,
                        self._timeout_triggered,
                    )
                    envelope["status"] = "completed"
                elif envelope.get("status") not in TERMINAL_STATUSES:
                    # A real producer claim that is not terminal ('progress',
                    # 'partial', ...) for an attempt that has already finished.
                    # Forwarding it unchanged hands the caller a still-running
                    # verdict for a reply that will never be followed by
                    # another: the job never advances past it, so the caller
                    # waits on an attempt that is over. Normalise to the status
                    # this path can evidence -- the timeout override above has
                    # already forced 'timeout' wherever it applied, so reaching
                    # here means the reply ran to its own end -- and keep the
                    # producer's claim beside it so the rewrite is visible
                    # instead of silent.
                    #
                    # The rewrite answers ONE question and must not be read as
                    # answering the other: a terminal envelope says "the job
                    # ENDED", never "the work FINISHED". A caller that takes
                    # 'completed' for the second claim is told the task is done
                    # by the very claim that says it was partway -- the mirror
                    # image of the confusion this guard exists to remove. So
                    # state the distinction outright in a field a machine reads,
                    # rather than leaving it to be inferred from
                    # producer_status_claim.
                    _claim = envelope.get("status")
                    envelope["producer_status_claim"] = _claim
                    envelope["status"] = "completed"
                    envelope["work_complete"] = str(_claim) in WORK_COMPLETE_CLAIMS
                    logger.warning(
                        "worker.envelope: reply status %r is not terminal for a "
                        "finished attempt (worker=%s); publishing 'completed', "
                        "marking work_complete=%s, and preserving the claim as "
                        "producer_status_claim",
                        _claim,
                        self.worker_name,
                        envelope["work_complete"],
                    )

                if envelope.get("status") in ("stopped", "paused", "error", "timeout", "max_turns", "max_turns_reached"):
                    self._publish_global_event(EventType.WORKER_PARTIAL_RESULT, {
                        "status": envelope.get("status"),
                        "reason": envelope.get("status"),
                        "content": str(envelope.get("content", ""))[:2000],
                        "current_context_tokens": self.get_current_context_tokens(),
                        "max_context_tokens": self.max_context_tokens,
                        **({"query_id": self._current_query_id}
                           if self._current_query_id is not None else {}),
                    })

                # Phase 2B: record the completed job (best-effort — never
                # breaks the worker). The registry stores the full envelope so
                # non-blocking callers (submit_query) can retrieve results via
                # job_status.
                if self._current_query_id is not None:
                    try:
                        _registry = _get_worker_job_registry()
                        if _registry is not None:
                            _registry.complete(
                                self._current_query_id,
                                envelope,
                                worker_name=self.worker_name,
                                session_id=self.session_id or "",
                                instance_id=self.instance_id,
                            )
                    except Exception:
                        pass

                self._emit_reply(json.dumps(envelope, default=str))

        except Exception as exc:
            logger.exception("Worker thread %s failed", self.worker_name)
            self.status = "error"
            self.error = str(exc)
            self._write_status_file()
            # Put the error into the output queue so any waiting query call gets it
            error_json = json.dumps({
                "error": str(exc),
                **({"query_id": self._current_query_id}
                   if self._current_query_id is not None else {}),
            })
            try:
                self._emit_reply(error_json, nowait=True)
            except queue.Full:
                pass
            self._publish_event('worker_error', {'error': str(exc)})
            # Also publish to global_event_bus so the bridge receives it
            if global_event_bus is not None and EventType is not None and create_event is not None:
                try:
                    evt = create_event(
                        EventType.WORKER_ERROR,
                        data={
                            "session_id": self.session_id or "",
                            "worker_name": self.worker_name,
                            "instance_id": self.instance_id,
                            "instance_label": self.instance_label,
                            "error": str(exc),
                            "current_context_tokens": self.get_current_context_tokens(),
                            "max_context_tokens": self.max_context_tokens,
                            **({"query_id": self._current_query_id}
                               if self._current_query_id is not None else {}),
                        },
                        source=f"worker:{self.worker_name}",
                        session_id=self.session_id or "",
                    )
                    global_event_bus.publish(evt)
                except Exception:
                    pass
        else:
            # Terminal status on the KILL path is 'killed' (not 'completed');
            # a clean drain with no kill request ends as 'completed'.
            #
            # The COOPERATIVE stop is the third case and is checked FIRST
            # after the kill: it also latches ``_stop_event`` (that is what
            # makes the loop wind down at the event boundary), so without
            # this branch a session STOP would be reported as a kill.  A
            # ``kill()`` landing during the wind-down still wins -- the
            # operator's abort outranks the session's request -- and it is
            # recognisable by the status ``kill()`` writes.
            if self.status == "killed":
                final_status = "killed"
            elif self._cooperative_stop_requested:
                final_status = "stopped"
            elif self._stop_event.is_set():
                final_status = "killed"
            else:
                final_status = "completed"
            self.status = final_status
            self._write_status_file()
            self._publish_event('worker_completed', {'status': final_status, 'worker_name': self.worker_name})
            # Also publish to global_event_bus so the bridge receives it
            if global_event_bus is not None and EventType is not None and create_event is not None:
                try:
                    evt = create_event(
                        EventType.WORKER_COMPLETED,
                        data={
                            "session_id": self.session_id or "",
                            "worker_name": self.worker_name,
                            "instance_id": self.instance_id,
                            "instance_label": self.instance_label,
                            "status": final_status,
                            "current_context_tokens": self.get_current_context_tokens(),
                            "max_context_tokens": self.max_context_tokens,
                            **({"query_id": self._current_query_id}
                               if self._current_query_id is not None else {}),
                        },
                        source=f"worker:{self.worker_name}",
                        session_id=self.session_id or "",
                    )
                    global_event_bus.publish(evt)
                except Exception:
                    pass
        finally:
            # D2: a worker that TERMINATED VIA ITS OWN TIMEOUT MECHANISM is
            # removed from the live registry so it never leaves a stale
            # (ghost) entry behind. Cooperatively-stopped or completed workers
            # KEEP their entry (callers observe the final status via
            # action='check'; spawn only reuses live threads). Best-effort:
            # the force-stop path may already have popped it.
            if self._timeout_triggered:
                try:
                    _WorkerRegistry.get_instance().unregister_worker(
                        self.session_id or "", self.worker_name,
                        instance_id=self.instance_id,
                        epoch=getattr(self, "_generation", None),
                        workspace_id=self.workspace_id,
                    )
                except Exception:
                    pass
                # S7a-3: mirror that removal onto the handle store, with the
                # same epoch -- a dying predecessor's finally must not unplug
                # its successor's handle.  Keyed by the RAW session id, the
                # value spawn registered under and the routes look up with.
                _unregister_runtime_handles(
                    [(self.session_id, self.worker_name, self.instance_id)],
                    epoch=getattr(self, "_generation", None),
                )
            try:
                unregister_worker_event_bus(
                    self.session_id or "",
                    self.worker_name,
                    instance_id=self.instance_id,
                    epoch=getattr(self, "_generation", None),
                    workspace_id=self.workspace_id,
                )
            except Exception:
                pass
            if self._worker_ctx is not None:
                self._save_context()
            # Stop/remove containers this worker created (idempotent).
            self._cleanup_worker_containers()

    # ── persistence ────────────────────────────────────────────────

    def _context_path(self) -> Path:
        return self._worker_dir / "context.json"

    def _allocate_generation(self, floor: int = 0, derivation: str = "spawn") -> int:
        """F2: allocate a monotonic per-worker generation token.

        Every new WorkerThread instance holds a strictly higher generation than
        any thread it replaces, so a still-alive stale thread's
        ``_save_context()`` is rejected by the guard once the replacement has
        persisted.  The counter is the ``worker_dir/generation`` sidecar folded
        together with any ``generation`` already persisted in context.json (so
        a lost sidecar does not restart the counter at 1).

        SINGLE-LOCK INVARIANT: the entire read-modify-write -- sidecar read,
        context.json read, ``base + 1``, temp-file write, ``os.replace`` -- runs
        inside ONE ``FileLock`` on the sidecar, itself nested in a per-worker
        ``threading.Lock`` (see ``_generation_thread_lock``: the in-process lock
        is the cheap serialiser for spawns, which are threads of one backend
        process).  A read taken before the lock
        is worthless: two concurrent spawners would see the same base and both
        persist the same epoch, which is precisely the race this guard closes.

        FAIL-CLOSED: nothing here swallows a persistence error.  A lock timeout
        (``FileLockTimeoutError``), a write failure or a rename failure
        propagates.  Both call sites propagate: ``__init__`` (spawn) and
        ``reset()``.  A worker that cannot be given a strictly greater epoch
        must not be spawned, and a reset that could not raise the epoch must
        not be reported as done.

        NAMED (F2a-c, Engine ruling 69): a write/rename failure out of the
        persist step propagates as ``GenerationStampError`` naming THIS layer.
        Only the persist step is renamed: ``FileLockTimeoutError`` is an
        ``Exception``, not an ``OSError``, so a lock timeout keeps propagating
        untouched, and the lock's own ``OSError`` keeps naming the lock rather
        than claiming the allocation refused.

        BELT-AND-BRACES: ``FileLock.release()`` USED to unlink the lock file, so
        a third acquirer could lock a fresh inode the previous holder's waiter
        still had open.  That defect is fixed in ``session/lock.py``: release no
        longer unlinks, so the inode -- and therefore the mutual exclusion -- is
        stable for every acquirer, in this process or another.  The guard below
        is kept regardless, because it costs one stat: the rename is verified
        afterwards (value AND inode) and the whole allocation retried under a
        fresh lock, bounded by ``_GENERATION_ALLOCATE_ATTEMPTS``.  An epoch is
        only ever returned after it has been observed persisted, so whatever
        exposure is left over (a cross-process holder, a filesystem where
        locking is advisory) surfaces as a retry rather than as a duplicate
        epoch.

        DEGRADED: when ``session.lock`` is unavailable the counter is still
        allocated unlocked, and a one-shot warning records that monotonicity is
        not guaranteed.
        """
        global _UNLOCKED_GENERATION_WARNED

        gen_file = self._worker_dir / "generation"
        ctx_path = self._context_path()
        # The layer a failure here names. ``derivation`` separates the two
        # callers -- ``__init__`` (spawn) and ``reset()`` -- because a refused
        # reset that reports "spawn" sends the operator to the wrong control.
        layer = f"generation allocation, {derivation} derivation"

        if FileLock is None:
            if not _UNLOCKED_GENERATION_WARNED:
                _UNLOCKED_GENERATION_WARNED = True
                log(
                    "WARNING", "tools.worker",
                    f"session.lock unavailable: generation allocation for "
                    f"{self._worker_dir} is unlocked, so generation "
                    f"monotonicity is NOT guaranteed across concurrent spawns",
                )
            with _generation_thread_lock(str(gen_file)):
                try:
                    new_gen, _ino = self._write_generation(gen_file, ctx_path, floor)
                except OSError as exc:
                    raise GenerationStampError(
                        self.worker_name, gen_file, exc, layer=layer
                    ) from exc
            return new_gen

        with _generation_thread_lock(str(gen_file)):
            for _attempt in range(_GENERATION_ALLOCATE_ATTEMPTS):
                with FileLock(str(gen_file)):
                    # F2a-c: this path NAMES its layer too. That is only
                    # possible because GenerationStampError subclasses OSError:
                    # tests/test_worker_generation_allocation.py pins
                    # pytest.raises(OSError) here, so naming by SUBCLASSING
                    # keeps the published contract while removing the
                    # asymmetry F2a-b had to ship. The FileLockTimeoutError
                    # from the lock above is an Exception, not an OSError, and
                    # is deliberately NOT caught here.
                    try:
                        new_gen, ino = self._write_generation(gen_file, ctx_path, floor)
                    except OSError as exc:
                        raise GenerationStampError(
                            self.worker_name, gen_file, exc, layer=layer
                        ) from exc
                    if self._generation_persisted(gen_file, new_gen, ino):
                        return new_gen
        raise RuntimeError(
            f"could not allocate a generation for {self._worker_dir}: "
            f"{_GENERATION_ALLOCATE_ATTEMPTS} consecutive attempts were each "
            f"overwritten by a concurrent allocator (two holders raced the same "
            f"read-modify-write); refusing to return an epoch that was never "
            f"observed persisted"
        )

    def _write_generation(self, gen_file: Path, ctx_path: Path, floor: int = 0) -> tuple:
        """Read-modify-write the sidecar; return ``(epoch, renamed_inode)``.

        The caller MUST already hold the ``FileLock`` on ``gen_file`` -- that is
        the single-lock invariant.  On any failure the temp file is removed and
        the exception is re-raised: a partially applied increment must never be
        reported as an allocated epoch.
        """
        base = self._read_generation_sidecar(gen_file)
        # context.json is only a fallback for a LOST sidecar, so no shape of it
        # may brick a spawn: anything unreadable just means "no counter here".
        if ctx_path.exists():
            try:
                base = max(base, int(json.loads(ctx_path.read_text(encoding="utf-8")).get("generation") or 0))
            except (json.JSONDecodeError, OSError, TypeError, ValueError):
                pass
        # F2a: ``floor`` carries an axis this counter does not own (the journal
        # record's own generation), so the allocation can only go ABOVE it.
        new_gen = max(base, floor) + 1
        fd, tmp_path_str = tempfile.mkstemp(
            dir=str(self._worker_dir), prefix=".generation_", suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(str(new_gen))
            # os.replace preserves the source inode, so this identifies OUR
            # write later (see _generation_persisted).
            ino = os.stat(tmp_path_str).st_ino
            os.replace(tmp_path_str, str(gen_file))
        except BaseException:
            try:
                os.unlink(tmp_path_str)
            except OSError:
                pass
            raise
        return new_gen, ino

    @staticmethod
    def _read_generation_sidecar(gen_file: Path) -> int:
        """Current sidecar value, or 0 when the sidecar is absent/unparsable.

        The sidecar is authoritative, so a real OSError (permissions, I/O)
        propagates instead of silently resetting the counter -- that reset is
        exactly what would let a stale thread keep saving.
        """
        try:
            return int(gen_file.read_text(encoding="utf-8").strip() or 0)
        except (FileNotFoundError, ValueError):
            return 0

    @staticmethod
    def _generation_persisted(gen_file: Path, new_gen: int, ino: int) -> bool:
        """True iff the sidecar now holds exactly the epoch WE renamed in.

        The inode half is what makes this meaningful: a sidecar carrying our
        value on a different inode means a concurrent allocator won the rename
        (possibly writing the same value), so the allocation must be retried.
        """
        try:
            value = int(gen_file.read_text(encoding="utf-8").strip() or 0)
            return value == new_gen and os.stat(gen_file).st_ino == ino
        except (OSError, ValueError):
            return False

    def _load_context(self) -> Optional[WorkerContext]:
        """Load WorkerContext from disk, if present. Returns None if not found."""
        path = self._context_path()
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                ctx = WorkerContext.from_persistable_dict(data)
                self.status = data.get("status", "ready")
                self.error = data.get("error")
                self.last_heartbeat = data.get("last_heartbeat")
                self._last_query = data.get("last_query")
                self._last_completed_query = data.get("last_completed_query")
                self._last_query_id = data.get("last_query_id")
                try:
                    self._pruned_since_last_query = int(
                        data.get("pruned_since_last_query") or 0
                    )
                except (TypeError, ValueError):
                    self._pruned_since_last_query = 0
                # F2: restore generation; keep the max so this thread's saves
                # are never rejected against a file it just loaded.
                try:
                    file_gen = int(data.get("generation") or 0)
                except (TypeError, ValueError):
                    file_gen = 0
                self._generation = max(self._generation, file_gen)
                return ctx
            except (json.JSONDecodeError, OSError) as exc:
                logger.warning(
                    "Failed to load worker context %s: %s", path, exc
                )
        return None

    def _prune_stale_attempt_before_merge(self, new_query: str) -> None:
        """F1: drop an incomplete attempt for a DIFFERENT query before merging new context.

        Prevents context doubling on force-respawn after a soft timeout: the loaded
        history's last attempt belongs to a previous task (last_query != new_query)
        and never completed (last_query != last_completed_query). Truncate from the
        last "Initial context" boundary so the new query does not execute against
        (and double) the stale partial attempt. Completed attempts are preserved.
        """
        last_query = self._last_query
        last_completed = self._last_completed_query
        if not last_query or last_query == new_query:
            return  # same-task retry (or legacy context w/o marker) — keep history
        if last_query == last_completed:
            return  # last attempt completed — completed work is kept
        history = self._worker_ctx.user_history
        ic_indices = [
            i for i, msg in enumerate(history) if is_initial_context_message(msg)
        ]
        if not ic_indices:
            return
        boundary = ic_indices[-1]
        del history[boundary:]
        self._pruned_since_last_query += 1
        logger.debug(
            "Pruned incomplete attempt for query %r before merging new context (worker '%s')",
            last_query,
            self.worker_name,
        )

    def _prune_abandoned_attempt_via_wlm(self, new_query: str) -> None:
        """WLM variant of F1: prune an attempt the supervisor marked abandoned.

        Uses the supervisor's query outcome log: when the last attempt's query
        id is recorded as abandoned (timed out / stopped mid-query), truncate
        the loaded history from the last "Initial context" boundary before the
        new context is merged. Falls back to the legacy F1 heuristic whenever
        the WLM signal is unavailable (no supervisor, no query id, or the id
        is not in the log).
        """
        wlm = getattr(self, "_wlm", None)
        if wlm is None:
            self._prune_stale_attempt_before_merge(new_query)
            return
        try:
            abandoned = set(wlm.abandoned_query_ids())
            completed = set(wlm.completed_query_ids())
        except Exception as exc:
            log("WARNING", "tools.worker",
                f"WLM query-log read failed for worker '{self.worker_name}' "
                f"(falling back to F1): {exc}")
            self._prune_stale_attempt_before_merge(new_query)
            return
        last_qid = getattr(self, "_last_query_id", None)
        if not last_qid:
            self._prune_stale_attempt_before_merge(new_query)
            return
        if last_qid in completed:
            return  # last attempt completed — completed work is kept
        if last_qid not in abandoned:
            # WLM has no verdict for this id (e.g. pre-WLM context) — fall back.
            self._prune_stale_attempt_before_merge(new_query)
            return
        history = self._worker_ctx.user_history
        ic_indices = [
            i for i, msg in enumerate(history) if is_initial_context_message(msg)
        ]
        if not ic_indices:
            return
        boundary = ic_indices[-1]
        del history[boundary:]
        self._pruned_since_last_query += 1
        logger.debug(
            "Pruned WLM-abandoned attempt (query_id=%s) before merging new context (worker '%s')",
            last_qid,
            self.worker_name,
        )

    def _emit_frame(self, frame: Any) -> None:
        """Hand *frame* to the supervisor sink, when one is installed.

        ``frame_sink`` is the runtime -> supervisor seam (S4a): the in-process
        worker thread publishes ``worker_state`` frames through the same
        callable a process runtime will write to its socket, so the supervisor
        consumes one code path in both modes. ``None`` (the production default
        until the supervisor wires a sink) makes this a no-op.

        It never raises: a broken sink must not take the worker down, so the
        failure is logged and swallowed. That guarantee covers *this* call
        only. The sink runs on the worker's own thread, so a sink that blocks
        delays the status write that triggered it, and a sink that calls back
        into ``_write_status_file`` re-enters here -- there is deliberately no
        re-entrancy guard, because a guard would silently drop the inner frame
        instead of making the recursion visible.
        """
        sink = self._frame_sink
        if sink is None:
            return
        try:
            sink(frame)
        except Exception as exc:
            log("WARNING", "tools.worker", f"frame_sink failed: {exc}")

    def _log_stream_diag(self, message: str) -> None:
        """
        Append one line to ``<worker_dir>/stream_diagnostics.log``.

        A diagnostic issued from the event pipeline cannot rely on the worker
        logger reaching a file: the web API backend registers it with
        ``enable_file_logging=False``, so ``log()`` only reaches stderr, and a
        process-mode child has no unified logger at all until its Agent is
        built.  A line written here is produced by the worker itself, so it
        survives both gaps.

        The directory is resolved exactly as ``_write_status_file`` resolves
        its own target -- ``self._worker_dir / <name>``, the attribute set
        unconditionally in ``__init__``.  That writer has no fallback for an
        unset attribute either, so neither does this one; the guard below is
        what keeps such a case from escaping.

        UTC-timestamped.  Never raises: a diagnostic that could fail the turn
        it describes would be worse than no diagnostic.  Once the file passes
        64 KiB, further lines are skipped -- this is called from hot paths.
        """
        try:
            target = self._worker_dir / "stream_diagnostics.log"
            if target.exists() and target.stat().st_size > 64 * 1024:
                return
            target.parent.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            with open(target, "a", encoding="utf-8") as f:
                f.write(f"{stamp} {message}\n")
        except Exception:
            pass

    def _reassert_parked_status(self) -> None:
        """Re-derive the parked status from the park LEVEL, not from an edge.

        ``status == "paused"`` is written when a park is ENTERED -- the outer
        loop's ``_PARK_SENTINEL`` branch and its after-turn twin.  The park
        itself is a level (pause OR park -- ``_holding_park``), so a ``pause()``
        that re-sets the
        level while an EXITING park hold is still unwinding produces no entry
        edge at all, and a worker that IS parked keeps reporting ``"ready"``
        (in memory and in ``status.json``) for as long as the park lasts.
        The run loop calls this on every park-hold iteration and on every idle
        tick, so the level wins and no divergence outlives one tick.

        Idempotent by construction: it returns unless the recorded status
        disagrees with the published level.  It publishes no event -- the park
        transition was already announced at entry, and a second ``worker_paused``
        would duplicate it.

        Invariant: **terminal statuses outrank the park level: a parked worker
        is ``"paused"``, but a parked worker that has been killed is
        ``"killed"``, forever.**  ``"killed"``, ``"error"`` and
        ``"completed"`` are irreversible end states (``kill()`` sets
        ``_stop_event`` before it writes ``"killed"``), so this helper -- whose
        only job is to restore an invariant -- must never rewrite them.  It is a
        check-then-act with no lock shared with ``kill()``/``detach()``, so the
        stop latch is re-read IMMEDIATELY before the assignment: that shrinks
        the losing window to the assignment itself, and a ``kill()`` that has
        already latched is always observed.
        """
        if self._stop_event.is_set() or not self._holding_park():
            return
        if self.status in _TERMINAL_WORKER_STATUSES:
            return
        parked = "detached" if self._detach_requested else "paused"
        if self.status == parked:
            return
        # Re-read the latch IMMEDIATELY before the assignment: ``kill()`` sets
        # ``_stop_event`` (:3297) before it writes ``"killed"`` (:3298), so a
        # kill that has latched must win even if this call passed both guards.
        if self._stop_event.is_set():
            return
        self.status = parked
        try:
            self._write_status_file()
        except Exception:
            pass

    def _journal_health(self) -> Dict[str, Any]:
        """The journal's health, in the shape the STATUS PAYLOAD speaks.

        C111 F3 made a refused journal write visible to a log reader
        (``_journal_degraded``, the monotone ``_journal_write_failures``
        counter, the ``journal_degraded`` event).  An operator watching the
        worker tray reads none of those: they read the status payload.  This
        is the ONE helper that translates, so the payload cannot disagree with
        the attributes it is derived from.

        ``journal_degraded`` is a BOOL that is always present (False when the
        journal is healthy) -- an absent field and a false one must not look
        the same to a reader that has to act on it.  ``getattr`` degrades to
        healthy/0 for a duck-typed/mocked worker, which is the safe direction
        for a MIRROR: a missing attribute is not evidence of a refusal, and
        the counter is monotone so a real refusal is never un-reported.
        """
        degraded = getattr(self, "_journal_degraded", None)
        reason = degraded.get("reason") if isinstance(degraded, dict) else None
        return {
            "journal_degraded": bool(isinstance(degraded, dict) and degraded),
            "journal_write_failures": int(
                getattr(self, "_journal_write_failures", 0) or 0
            ),
            "journal_degraded_reason": reason if isinstance(reason, str) else None,
        }

    def _write_status_file(self) -> None:
        """
        Write runtime status to ``status.json`` so the web API backend
        (which runs in a separate process) can read it.

        This file is read by ``GET /api/workspace/{ws_id}/workers``
        to populate ``runtime_status``, ``current_task``,
        ``last_heartbeat``, ``error``, ``started_at``,
        ``last_query_at`` and ``paused_manually`` for each worker.
        """
        data = {
            "runtime_status": self.status,
            "current_task": self.current_task,
            "last_heartbeat": self.last_heartbeat,
            "error": self.error,
            "session_id": self.session_id,
            "current_context_tokens": self.get_current_context_tokens(),
            "max_context_tokens": self.max_context_tokens,
            "started_at": self.started_at,
            "last_query_at": self.last_query_at,
            "paused_manually": bool(self._manual_only_pause),
            # C111 F3 health, in the payload the tray and the cross-process
            # mirror actually carry. The six inline ``worker_status`` event
            # payloads are deliberately NOT touched here: their duplication is
            # the real seam problem and gets its own receipt.
            **self._journal_health(),
        }
        target = self._worker_dir / "status.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path_str = tempfile.mkstemp(
            dir=str(target.parent),
            prefix=".status_",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, default=str)
            # Cross-process exclusion is kept on EVERY publish and is bounded:
            # this file is a non-essential mirror, so a contended disk must not
            # cost the caller the default 10s -- but a transient holder must not
            # cost the publish either, so the rename is RETRIED rather than
            # dropped.  The payload is already on disk in the temp file, so a
            # failed attempt has nothing to redo but the rename; ordering is
            # never traded away and there is no unguarded fallback.
            if FileLock is not None:
                from session.lock import FileLockTimeoutError

                last_exc: Optional[BaseException] = None
                attempt = 0
                for attempt in range(1, _STATUS_PUBLISH_ATTEMPTS + 1):
                    try:
                        with FileLock(str(target), timeout=_STATUS_PUBLISH_TIMEOUT):
                            os.replace(tmp_path_str, str(target))
                        break
                    except FileLockTimeoutError as exc:
                        last_exc = exc
                        if attempt < _STATUS_PUBLISH_ATTEMPTS:
                            time.sleep(_STATUS_PUBLISH_BACKOFF)
                else:
                    # The control must name itself when it cannot do its job:
                    # the file on disk is now the PREVIOUS payload, and nothing
                    # will correct it until the next status write.
                    logger.error(
                        "Worker status mirror is STALE until the next turn: "
                        "could not take the status.json lock in %d attempt(s) of "
                        "%.2fs (last error: %s)",
                        _STATUS_PUBLISH_ATTEMPTS,
                        _STATUS_PUBLISH_TIMEOUT,
                        last_exc,
                    )
                    try:
                        if os.path.exists(tmp_path_str):
                            os.unlink(tmp_path_str)
                    except OSError:
                        pass
                    return
                if attempt > 1:
                    logger.warning(
                        "Worker status file published on attempt %d of %d after a "
                        "lock timeout (%.2fs budget per attempt): %s",
                        attempt,
                        _STATUS_PUBLISH_ATTEMPTS,
                        _STATUS_PUBLISH_TIMEOUT,
                        last_exc,
                    )
            else:
                os.replace(tmp_path_str, str(target))
            # S4a: publish the state frame only after status.json is durably
            # in place and the FileLock is released (see _emit_frame for why
            # the lock must not be held across the sink). The except branch
            # deliberately emits nothing: a status write that failed has no
            # state worth announcing, and its logger.error is the evidence.
            if self._frame_sink is not None:
                self._emit_frame(
                    WorkerState(
                        status=data["runtime_status"],
                        current_task=data["current_task"],
                        error=data["error"],
                        paused_manually=data["paused_manually"],
                    )
                )
        except (OSError, Exception) as exc:
            logger.error("Failed to write worker status file: %s", exc)
            try:
                if os.path.exists(tmp_path_str):
                    os.unlink(tmp_path_str)
            except OSError:
                pass

    def _save_context(self) -> None:
        """
        Persist WorkerContext + runtime status to disk atomically.

        Uses WorkerContext.to_persistable_dict() for the conversation
        data, augmented with runtime fields (status, error, heartbeat).
        Also writes a lightweight ``status.json`` consumed by the
        web API backend.
        """
        if self._worker_ctx is None:
            self._write_status_file()
            return
        target = self._context_path()
        # F2: generation guard — a stale writer (an older WorkerThread instance
        # still alive after a force-spawn) must not overwrite the replacement
        # thread's context.json.  Skip the save if the file already carries a
        # NEWER generation than this thread's.
        if target.exists():
            try:
                existing = json.loads(target.read_text(encoding="utf-8"))
                existing_gen = int(existing.get("generation") or 0)
                if existing_gen > self._generation:
                    logger.debug(
                        "Stale worker '%s' (generation %d) skipped context save: "
                        "file already has generation %d",
                        self.worker_name, self._generation, existing_gen,
                    )
                    return
            except (json.JSONDecodeError, OSError, TypeError, ValueError):
                pass
        ctx_data = self._worker_ctx.to_persistable_dict()
        data = {
            **ctx_data,
            "status": self.status,
            "error": self.error,
            "current_task": self.current_task,
            "last_heartbeat": self.last_heartbeat,
            "last_query": self._last_query,
            "last_completed_query": self._last_completed_query,
            "last_query_id": getattr(self, "_last_query_id", None),
            "pruned_since_last_query": getattr(self, "_pruned_since_last_query", 0),
            "generation": self._generation,
        }
        target.parent.mkdir(parents=True, exist_ok=True)
        # Write to a temp file in the same directory (atomic on same filesystem)
        fd, tmp_path_str = tempfile.mkstemp(
            dir=str(target.parent),
            prefix=".context_",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, default=str)
            # Cross-process exclusion is kept, but bounded to 1.0s: this file
            # is a non-essential mirror and the except below already logs and
            # continues, so a contended disk must not cost the caller 10s.
            if FileLock is not None:
                with FileLock(str(target), timeout=1.0):
                    os.replace(tmp_path_str, str(target))
            else:
                os.replace(tmp_path_str, str(target))
        except (OSError, Exception) as exc:
            logger.error("Failed to save worker context: %s", exc)
            # Clean up the temp file if the write failed
            try:
                if os.path.exists(tmp_path_str):
                    os.unlink(tmp_path_str)
            except OSError:
                pass
        self._write_status_file()

    def _publish_event(self, event_type: str, data: dict) -> None:
        """
        Publish a typed event to the worker's own EventBus for real-time forwarding
        to WebSocket clients via the bridge subscriber.

        Auto-injects ``worker_name`` from ``self.worker_name`` so that call sites
        don't need to include it — many events (WorkerSpawnedEvent,
        WorkerMessageEvent, AssistantMessageEvent, etc.) validate that
        ``worker_name`` is present in the data dict.
        """
        if "worker_name" not in data:
            data = {**data, "worker_name": self.worker_name}
        # Same single-source-of-truth stamp as WorkerBusAdapter._publish: every
        # event on the worker's own EventBus carries this instance's identity.
        data = _stamp_instance_identity(data, self.instance_id, self.instance_label)
        if self._event_bus is None or create_event is None or EventType is None:
            # Diagnostic only: this early return silently drops the event.  Once
            # per worker lifetime -- _publish_event is a hot path.
            if not getattr(self, "_publish_event_disabled_warned", False):
                self._publish_event_disabled_warned = True
                log("WARNING", "tools.worker",
                    f"_publish_event DISABLED [worker={self.worker_name}]: "
                    f"event_bus={'NONE' if self._event_bus is None else 'SET'}, "
                    f"create_event={'NONE' if create_event is None else 'SET'}, "
                    f"EventType={'NONE' if EventType is None else 'SET'}"
                    f" -- dropping {event_type!r} and every later event")
                self._log_stream_diag(
                    f"_publish_event DISABLED [worker={self.worker_name}]: "
                    f"event_bus={'NONE' if self._event_bus is None else 'SET'}, "
                    f"create_event={'NONE' if create_event is None else 'SET'}, "
                    f"EventType={'NONE' if EventType is None else 'SET'}"
                    f" -- dropping {event_type!r} and every later event")
            return

        try:
            if isinstance(event_type, str):
                try:
                    resolved_type = EventType(event_type)
                except ValueError:
                    log('WARNING', 'tools.worker', f"Unknown event type: {event_type}")
                    return

            event = create_event(
                event_type=resolved_type,
                data=data,
                source="worker",
                session_id=self.session_id or self.worker_name,
            )
            self._event_bus.publish(event)
        except Exception as e:
            log('ERROR', 'tools.worker', f"Failed to publish event {event_type}: {e}")

    def _publish_global_event(self, event_type, data: dict) -> None:
        """Publish a lifecycle event to the *global* event bus (best-effort).

        Auto-injects ``session_id`` and ``worker_name`` so call sites can stay
        minimal. Never raises — failures are swallowed by the module helper.
        """
        _publish_global_worker_event(event_type, {
            "session_id": self.session_id or "",
            "worker_name": self.worker_name,
            "instance_id": self.instance_id,
            "instance_label": self.instance_label,
            **data,
        })

    def _heartbeat_tick(self) -> None:
        """Publish a WORKER_HEARTBEAT if the interval has elapsed (no-op otherwise).

        Updates ``last_heartbeat`` in memory (status.json writes remain the
        responsibility of the existing status-file machinery). Called from the
        idle loop, both park loops (paused and detached), and the busy
        per-agent-event site in ``_run_tool_loop``.
        """
        now = time.monotonic()
        if now - self._last_heartbeat_monotonic < HEARTBEAT_INTERVAL_S:
            return
        self._last_heartbeat_monotonic = now
        self.last_heartbeat = datetime.now(timezone.utc).isoformat()
        current_context_tokens = self.get_current_context_tokens()
        self._publish_global_event(EventType.WORKER_HEARTBEAT, {
            "status": self.status,
            "current_task": self.current_task,
            "last_heartbeat": self.last_heartbeat,
            "current_context_tokens": current_context_tokens,
            "max_context_tokens": self.max_context_tokens,
        })
        # S5: the same tick also crosses the frame seam, so a supervisor that
        # cannot see this thread (process mode) learns the worker is alive.
        # ``last_heartbeat`` is the ISO-8601 string the protocol field carries
        # (``Heartbeat.at``); the token counts are the same two sources the
        # global-bus event above already reports.
        self._emit_frame(
            Heartbeat(
                at=self.last_heartbeat,
                status=self.status,
                current_context_tokens=current_context_tokens,
                max_context_tokens=self.max_context_tokens,
            )
        )



# ============================================================================
# _SESSION_MAIN_PAUSED (session-level main-agent pause set)  (moved verbatim from tools.workspace.worker; W4 facade extraction)
# ============================================================================
# Session-level main-agent pause set (UNIT C, pause/resume v2). A session id
# present here means the session's MAIN agent is paused ("Pause Main"); its
# async workers keep running unless they were paused too ("Pause All"). While
# the main agent is paused, join/wait_for_job return {"status": "paused"}
# promptly instead of blocking. Pausing is cooperative only: workers pause at
# their next safe loop boundary via WorkerThread.pause(); no thread is killed.
_SESSION_MAIN_PAUSED: set[str] = set()

# PHASE 2g: the join targets THIS process's proxy actually parked, per session
# id: ``{session_id: {(worker_name, instance_id), ...}}``.  Written only where
# ``_pause_join_target`` returned True and popped (never swept) by
# ``_resume_proxied_join_targets`` when the session main-pause is discarded, so
# the symmetric unpause can only ever touch a worker this proxy paused.  The
# lock guards the dict mutation only -- never held across ``resume()``.
_PROXIED_JOIN_TARGETS: dict[str, set[tuple[str, int]]] = {}
_PROXIED_JOIN_TARGETS_LOCK = threading.Lock()

# The OPERATOR ``manual_only`` pauses this process applied, per session id:
# ``{session_id: {(worker_name, instance_id), ...}}``.  ``_manual_only_pause``
# is a latch on one live thread object, so it is lost with that object and
# says nothing to a caller that only holds the session id; this record is the
# session-scoped side of the same fact.  Written by ``WorkerThread.pause`` (and
# so by every manual-only pause path, including the ``pause`` TOOL action) and
# popped -- never swept -- by ``_resume_manual_only_paused`` at a real user-turn
# boundary.  The lock guards the dict mutation only, never held across
# ``resume()``.
_MANUAL_ONLY_PAUSED: dict[str, set[tuple[str, int]]] = {}
_MANUAL_ONLY_PAUSED_LOCK = threading.Lock()


# ============================================================================
# workspace capabilities (CAPABILITIES_AVAILABLE, resolve_workspace_id, _load_template_workers, _workspace_dir)  (moved verbatim from tools.workspace.worker; W4 facade extraction)
# ============================================================================
# Optional dependencies
# ---------------------------------------------------------------------------
try:
    from thoughtmachine.workspace_capabilities import (
        resolve_workspace_id,
        _load_template_workers,
        _workspace_dir,
    )
    CAPABILITIES_AVAILABLE = True
except ImportError:
    CAPABILITIES_AVAILABLE = False
    resolve_workspace_id = None
    _workspace_dir = None


def _same_workspace_root(left: Any, right: Any) -> bool:
    """True when two workspace-root values name the same directory.

    Used to decide whether a registry-resolved workspace root and this tool's
    injected ``workspace_path`` agree.  Values that are not path-like (test
    doubles, MagicMocks) are reported as "same", so callers keep their
    previous behaviour instead of being dragged into a comparison they never
    opted into.
    """
    if not isinstance(left, (str, os.PathLike)) or not isinstance(
        right, (str, os.PathLike)
    ):
        return True
    try:
        def _norm(value: Any) -> str:
            return (
                os.path.normcase(os.path.abspath(os.path.expanduser(os.fspath(value))))
                .replace("\\", "/")
                .rstrip("/")
            )

        return _norm(left) == _norm(right)
    except Exception:
        return True


# ============================================================================
# StateBridge / EventProcessor placeholders  (moved verbatim from tools.workspace.worker; W4 facade extraction)
# ============================================================================
# Presenter components for per-worker event processing
StateBridge = None  # lazy-imported in _run_tool_loop

EventProcessor = None  # lazy-imported in _run_tool_loop


# ============================================================================
# security gate (GATE_AVAILABLE, check_required_categories)  (moved verbatim from tools.workspace.worker; W4 facade extraction)
# ============================================================================
# Optional: security gate for worker permission checks
try:
    from security.security_gate import check_required_categories
    GATE_AVAILABLE = True
except ImportError:
    # A CIRCULAR import can reach this module while ``security.security_gate``
    # is still HALF-INITIALISED (security_gate -> agent.config.defaults -> ...
    # -> tools.workspace.worker -> worker_thread), so the NAME is missing even
    # though the gate exists.  Freezing ``GATE_AVAILABLE = False`` here fails
    # OPEN for the rest of the process: the spawn-time category filter in
    # ``_action_spawn`` silently drops out (a tool the session cannot support
    # stays in the worker's tool set and ``removed_tools`` is never reported).
    # Resolve the gate LAZILY when the module exists, and report the gate as
    # unavailable only when ``security.security_gate`` is genuinely absent.
    import importlib.util as _importlib_util

    if _importlib_util.find_spec("security.security_gate") is None:
        GATE_AVAILABLE = False
        check_required_categories = None  # type: ignore
    else:

        def check_required_categories(*args, **kwargs):  # type: ignore[misc]
            """Resolve the gate on first use (it was mid-import at load)."""
            from security.security_gate import (
                check_required_categories as _check_required_categories,
            )

            return _check_required_categories(*args, **kwargs)

        GATE_AVAILABLE = True


# ============================================================================
# NullEventBus / _NULL_EVENT_BUS  (moved verbatim from tools.workspace.worker; W4 facade extraction)
# ============================================================================
# NullEventBus — used for worker security prompts where no interactive
# user is available to respond (returns "deny" instantly).
try:
    from agent.events import NullEventBus
    _NULL_EVENT_BUS = NullEventBus()
except ImportError:
    NullEventBus = None  # type: ignore
    _NULL_EVENT_BUS = None


# ============================================================================
# tool registry + shutdown_workers / get_worker_event_bus / get_worker_event_buses_for_session  (moved verbatim from tools.workspace.worker; W4 facade extraction)
# ============================================================================
# Global tool name → class registry (built lazily to avoid circular import
# with tools.__init__ — that module imports this file (Worker) before
# TOOL_CLASSES is fully populated, so we resolve on first use).
def _build_tool_registry() -> dict[str, type["ToolBase"]]:
    from tools import iter_tool_classes
    return {cls.__name__: cls for cls in iter_tool_classes()}

_TOOL_REGISTRY: dict[str, type["ToolBase"]] = {}
def _get_tool_registry() -> dict[str, type["ToolBase"]]:
    if not _TOOL_REGISTRY:
        _TOOL_REGISTRY.update(_build_tool_registry())
    return _TOOL_REGISTRY

# ---------------------------------------------------------------------------
# Module-level worker registry (delegates to WorkerRegistry singleton)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Shutdown helper  (exposed for bridge integration)
# ---------------------------------------------------------------------------

def shutdown_workers(timeout: float = 5.0, *, session_id) -> None:
    """Delegate to WorkerRegistry singleton (backward compat).
    *session_id* is keyword-only and required: the caller must state whose
    workers it is stopping. ``ALL_SESSIONS`` is the process-exit path only.
    """
    _WorkerRegistry.get_instance().shutdown_workers(timeout=timeout, session_id=session_id)

def request_worker_cooperative_stop(
    worker: Any, *, reason: str = _COOPERATIVE_STOP_REASON
) -> bool:
    """Ask *worker* to wind down cooperatively (the session STOP -> worker edge).

    Works for BOTH shapes of worker, and for duck-typed test doubles:

    * a live ``WorkerThread`` whose body runs in THIS interpreter -- the local
      ``request_cooperative_stop`` call is the whole signal;
    * a ``WorkerThread`` that is only the SUPERVISOR handle for a body running
      in a child interpreter -- the object here is inert (``run()`` never
      executes in this process), so the request is also written to the fenced
      command channel the child polls, which applies the very same method.

    ``polls_command()`` is what tells the two apart.  An object that does not
    expose it cannot be reached across a process boundary, so only the local
    call is attempted.

    Never raises and never kills: an error in the local call must not stop the
    command write (and vice versa) -- a session STOP that failed to reach one
    worker must still reach the others.  Returns ``True`` when at least one of
    the two signals was delivered.
    """
    signalled = False
    local = getattr(worker, "request_cooperative_stop", None)
    if callable(local):
        try:
            signalled = bool(local(reason=reason)) or signalled
        except Exception as exc:  # pragma: no cover - defensive
            log("WARNING", "tools.worker",
                f"Cooperative stop failed locally for worker "
                f"{getattr(worker, 'worker_name', '<unknown>')!r}: {exc}")
    polls = getattr(worker, "polls_command", None)
    if callable(polls):
        try:
            remote_body = not polls()
        except Exception:
            remote_body = False
        if remote_body:
            try:
                # No ``control_seq``: an unstamped command is the CROSS-PROCESS
                # writer's mark, which is never superseded locally.  Stamping a
                # sequence this process never issued would let a later local
                # control write discard the stop.
                delivered = write_command(
                    worker._worker_dir,
                    _COOPERATIVE_STOP_ACTION,
                    worker._fence(),
                    reason=reason,
                )
                if delivered is not None and delivered is not False:
                    signalled = True
            except Exception as exc:  # pragma: no cover - defensive
                log("WARNING", "tools.worker",
                    f"Cooperative stop command write failed for worker "
                    f"{getattr(worker, 'worker_name', '<unknown>')!r}: {exc}")
    return signalled


def get_worker_event_bus(session_id: str, worker_name: str, instance_id: int = 1, *, workspace_id: str) -> Any:
    """Delegate to WorkerRegistry singleton (backward compat)."""
    return _WorkerRegistry.get_instance().get_event_bus(session_id, worker_name, instance_id=instance_id, workspace_id=workspace_id)


def get_worker_event_buses_for_session(session_id: str) -> Dict[str, Any]:
    """Delegate to WorkerRegistry singleton (backward compat)."""
    return _WorkerRegistry.get_instance().get_event_buses_for_session(session_id)


# ============================================================================
# class Worker (the Worker tool)  (moved verbatim from tools.workspace.worker; W4 facade extraction)
# ============================================================================
# ---------------------------------------------------------------------------
# Tool
# ---------------------------------------------------------------------------

#: The worker an action lands on when the caller omits ``worker_name``.
#: ``resources/worker_templates/default.json`` ships a template of this name, so
#: "omitted" always names a worker that exists rather than demanding a name the
#: agent was never told to supply (the schema said ``worker_name`` was optional
#: while ``execute()`` rejected None -- that contradiction cost a turn).
DEFAULT_WORKER_NAME = "default"


class Worker(ToolBase):
    """Manage background or child worker processes.

    When spawning a worker, set ``force=True`` to automatically stop the
    existing instance(s) of the same worker belonging to the **current
    session** before creating a fresh one.  This is useful for recovering
    from a stale or hanging worker of your own.  Force is deliberately
    session-scoped: a worker of the same name owned by another session (and
    therefore by another workspace) is left running untouched.

    Lifecycle authority: ``action='stop'`` DETACHES a worker (recoverable park
    — the thread, its containers and its registration all survive, and queued
    queries are kept); it never terminates anything.  Terminating (``kill``)
    and reviving (``resume``) a worker are operator-only operations exposed in
    the workspace UI, not actions this tool offers the agent.

    ``worker_name`` is genuinely optional: omit it (or leave it blank) and every
    action that needs a worker uses the ``default`` worker.  A spawn task may be
    given as ``query``, as ``context['query']`` or as ``worker_query`` — three
    spellings of the same task, run on the same blocking dispatch path.  Give
    one, or several that are identical: disagreeing spellings are rejected as
    ambiguous rather than silently dropping one of them.
    """

    tool: str = "Worker"
    # Workers are not gated by session permissions: spawning/running a worker
    # is decoupled from the 'execution' session permission (2026-08-03).
    required_categories: ClassVar[List[str]] = []

    # SECURITY (C68): every Worker action reaches a SESSION-SCOPED resource (a
    # spawn parks a thread, a query drives one, the journal is filed under the
    # owning session).  ToolExecutor therefore REFUSES the call outright when
    # it has no authenticated session id, rather than injecting ``''`` -- which
    # this module degrades to the shared '<no-session>' scope (_NO_SESSION_KEY,
    # :85), i.e. a worker that belongs to nobody.
    requires_authenticated_session: ClassVar[bool] = True

    # The Worker builds a child Agent in this session's trust domain, so it is
    # the one tool that receives the parent's live provider api key.
    inherits_parent_api_key: ClassVar[bool] = True

    action: str = Field(
        description="Action: list, spawn, check, query, stop, submit_query, job_status, "
        "join, wait_for_job, pause, reset, inspect. "
        "action='inspect' is a READ-ONLY substrate self-check: it reports, per "
        "worker instance, the runtime mode, whether a child process exists, its "
        "pid, whether it is alive, this process's pid and whether the child is "
        "this very process. It never starts, drives or forks anything. "
        "action='stop' DETACHES the worker: it parks (status 'detached', context "
        "saved, containers and registration kept, queued work preserved) and an "
        "operator can revive it — a stop is therefore never a termination. "
        "Killing and resuming a worker are operator-only (workspace UI), not "
        "agent actions. "
        "When action='spawn' and a task is given -- as the top-level 'query' "
        "argument or as context['query'] -- the spawn call BLOCKS until the "
        "worker finishes the task and returns the full result. The two "
        "spellings are the same task: give both and they must agree, or the "
        "call is rejected as ambiguous. With no task, spawn returns "
        "immediately; use action='query' later. "
        "action='submit_query' enqueues a query and returns immediately with a job_id "
        "(non-blocking); poll progress with action='job_status' (worker_query = job id, "
        "or empty to list this worker's jobs)."
    )

    worker_name: Optional[str] = Field(
        default=None,
        description=(
            "Name of the worker, as listed in workers.json. Optional: when "
            f"omitted (or blank) every action that needs a worker uses the "
            f"'{DEFAULT_WORKER_NAME}' worker. "
            "Use action='list' to see the available names."
        ),
    )

    worker_query: Optional[str] = Field(
        default=None,
        description="Query string to send to an already-spawned worker. "
        "Valid with action='query' (the call BLOCKS until the worker responds), "
        "action='spawn' (there it is a spelling of the TASK, the same task as "
        "the top-level 'query' and context['query']: give one spelling, or "
        "several that are identical -- disagreeing spellings are rejected as "
        "ambiguous), "
        "action='submit_query' (non-blocking; returns a job handle immediately), "
        "or action='job_status' (job id to look up; empty lists jobs for the worker). "
        "On 'query'/'submit_query' any 'context' you also pass is prepended to "
        "this string; worker_query stays authoritative.",
    )

    query: Optional[str] = Field(
        default=None,
        description="The task for action='spawn' (e.g. query='Review src/'). "
        "The spawn call BLOCKS until the worker finishes and returns the "
        "worker's result. This is the same task as context['query'] -- "
        "passing both is only accepted when they are identical, otherwise the "
        "call is rejected as ambiguous. Only valid with action='spawn'; for "
        "an already-spawned worker use worker_query.",
    )

    context: Optional[Union[Dict, str]] = Field(
        default=None,
        description="Optional context dict or briefing string. "
        "Valid on action='spawn', 'query' and 'submit_query'; on any other "
        "action it is ignored (and the response says so via 'context_ignored'). "
        "On 'spawn': if this dict includes a 'query' key (e.g., {'query': "
        "'Review src/'}), the worker executes that task immediately and the "
        "spawn call BLOCKS until the worker finishes. The 'query' value becomes "
        "the worker's first instruction. Other keys (e.g., config) are passed "
        "as metadata. You may also pass a plain string, which will be treated "
        "as the query; a plain string that is a JSON OBJECT (e.g. a "
        "context dict that reached you as text) is parsed and used as that "
        "dict instead, so a JSON-encoded briefing is delivered as a briefing. "
        "On 'query'/'submit_query' the context is PREPENDED to worker_query as a "
        "labelled 'Follow-up context for this query:' block, so a follow-up "
        "keeps the briefing channel. worker_query is authoritative there: a "
        "'query' key inside the context is dropped (the response notes it via "
        "'context_note'), and a plain string is used verbatim as briefing text.",
    )

    timeout_seconds: Optional[int] = Field(
        default=None,
        description="Override the worker's default timeout in seconds. "
                      "If not set, the worker definition's timeout is used.",
    )

    # SECURITY (C68): an AUTHORITY FACT, not an argument. ``SkipJsonSchema``
    # keeps it out of every generated JSON schema (the model must not be told
    # it may supply a session id); ToolExecutor pops any caller-supplied value
    # before validation and injects its own authenticated id.
    session_id: SkipJsonSchema[Optional[str]] = Field(
        default=None,
        exclude=True,
        description="Session ID that spawned this worker (injected by ToolExecutor)",
    )

    worktree_root: Optional[str] = Field(
        default=None,
        description="Optional narrower workspace root for path-anchored tool "
        "operations (injected by ToolExecutor when the session is bound to one).",
    )

    instance_id: Optional[int] = Field(
        default=None,
        description="Worker instance ID to address. When omitted, actions that "
        "target a worker by name operate on the single live instance and error "
        "with an ambiguity message if the name maps to multiple live instances. "
        "Spawn with an explicit instance_id to create/replace that instance; "
        "without it a fresh instance id is allocated (1, 2, ...).",
    )

    force: bool = Field(
        default=False,
        description=(
            "If True, stop this session's existing instance(s) of the worker "
            "before spawning a fresh one. Workers of the same name in other "
            "sessions/workspaces are not touched."
        ),
    )

    keep_running: bool = Field(
        default=False,
        description=(
            "With action='stop': keep the worker running to the end of its "
            "CURRENT turn instead of detaching it immediately. Default False "
            "detaches now, and detaching CANCELS the in-flight turn. With True "
            "the worker finishes that turn and only then parks (status "
            "'detached', revivable by an operator resume), with its result "
            "written to <workspace>/.thoughtmachine/exchange/<job_id>.md. "
            "Ignored by every other action."
        ),
    )

    purpose: Optional[str] = Field(
        default=None,
        description="Purpose hint for the worker: 'coding', 'reviewing', 'researching', 'opinion', etc."
    )
    style: Optional[Literal["precise", "exploratory"]] = Field(
        default="precise",
        description="Worker behaviour: 'precise' = focused, minimal output; 'exploratory' = thorough, may digress"
    )
    meta: Optional[dict] = Field(
        default=None,
        description="General-purpose metadata dict forwarded to worker context"
    )

    skip_output_truncation: ClassVar[bool] = True

    # Termination ("kill") and revival ("resume") are deliberately NOT here:
    # both are operator-only operations (web UI / workspace HTTP routes), never
    # agent actions.  The agent's "stop" DETACHES (recoverable park).
    VALID_ACTIONS: ClassVar[list[str]] = ["list", "spawn", "check", "query", "stop", "submit_query", "job_status", "join", "wait_for_job", "pause", "reset", "inspect"]

    #: Actions that cannot do anything without naming a worker.  Every other
    #: action keeps ``worker_name=None``: for pause/stop that None is
    #: MEANINGFUL (session/main scope), not a missing argument -- defaulting
    #: them to a worker name would silently redirect a main-agent pause onto
    #: one worker.
    ACTIONS_REQUIRING_WORKER: ClassVar[tuple[str, ...]] = (
        "spawn", "check", "query", "submit_query", "join", "wait_for_job", "reset",
    )

    #: Actions that DO carry a ``context`` payload.  Every other action ignores
    #: one (reported as ``context_ignored``), because the field used to accept a
    #: context on every action and silently drop it on all but spawn.
    CONTEXT_ACTIONS: ClassVar[tuple[str, ...]] = ("spawn", "query", "submit_query")

    #: ``context`` exactly as the caller supplied it.  ``coerce_context`` below
    #: rewrites a plain string to ``{"query": <str>}`` (or PARSES it when it is
    #: a JSON object), which erases the difference between "raw briefing text"
    #: and a genuine dict carrying a 'query' key; the follow-up renderer needs
    #: that difference, so a string that does not parse as an object is kept.
    _raw_context: Any = PrivateAttr(default=None)

    @model_validator(mode='wrap')
    @classmethod
    def _capture_raw_context(cls, data: Any, handler: Any) -> Any:
        """Keep the pre-coercion ``context`` so a string stays distinguishable."""
        raw = data.get('context') if isinstance(data, dict) else None
        obj = handler(data)
        if isinstance(raw, str):
            obj._raw_context = raw
        return obj

    # ── Pydantic v2 validator: coerce plain string context to {"query": ...} ──
    @field_validator('context', mode='before')
    @classmethod
    def coerce_context(cls, v: Any) -> Any:
        """If the LLM passes a plain string as context, wrap it as a query dict.

        EXCEPT when that string IS a JSON object: then it is that context.  A
        dict-valued ``context`` arrives as TEXT whenever the transport
        stringifies the tool arguments, and wrapping the whole document as
        ``{"query": <json text>}`` made ``_fold_query_into_context`` see a
        second, DIFFERENT task -- so ``worker_query`` plus a JSON-encoded
        briefing was refused as "Ambiguous task", naming a competing task that
        never existed, and the briefing was dropped.  Parsing here fixes the
        diagnosis at its source: the ambiguity check stays exactly as it is,
        it is simply given the context the caller meant.

        A string that does NOT parse stays RAW TEXT (``{"query": <string>}``):
        that is the documented 'this string is the task' spelling, and a
        follow-up uses it verbatim as briefing text.  Refusing it instead would
        trade one silent drop for a hard break of a working spelling.
        """
        if isinstance(v, str):
            try:
                parsed = json.loads(v)
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, dict):
                return parsed
            return {"query": v}
        return v

    @field_validator('worker_name', mode='before')
    @classmethod
    def blank_worker_name_means_omitted(cls, v: Any) -> Any:
        """A blank/whitespace name is OMITTED, never a worker called ``''``."""
        if isinstance(v, str) and not v.strip():
            return None
        return v

    # ------------------------------------------------------------------
    def execute(self) -> str:
        try:
            if self.action not in self.VALID_ACTIONS:
                if self.action in ("kill", "resume"):
                    # These exist, but only for an operator.  Teach the agent
                    # instead of reporting a bare "unknown action".
                    return json.dumps({
                        "error": (
                            f"Action '{self.action}' is operator-only: agents "
                            f"cannot {self.action} workers, and nothing was "
                            f"{('killed' if self.action == 'kill' else 'resumed')}. "
                            "Operators do this from the workspace UI. "
                            "To park a worker, use action='stop': it DETACHES "
                            "(status 'detached', context saved, containers and "
                            "registration kept, queued work preserved) and an "
                            "operator can revive it later, so nothing is lost."
                        ),
                        "available_actions": self.VALID_ACTIONS,
                    })
                return json.dumps({
                    "error": f"Unknown action: {self.action}",
                    "available_actions": self.VALID_ACTIONS,
                })

            # An omitted worker_name is not an error: every action that NEEDS a
            # worker lands on DEFAULT_WORKER_NAME.  pause/resume/stop (and
            # 'list', 'job_status') keep None, because there None means
            # session/main scope rather than a missing argument.
            if self.action in self.ACTIONS_REQUIRING_WORKER and self.worker_name is None:
                self.worker_name = DEFAULT_WORKER_NAME

            # A top-level 'query' is the spawn task, folded into the context so
            # both spellings run the ONE blocking dispatch path below.
            try:
                self._fold_query_into_context()
            except ValueError as exc:
                return json.dumps({"error": str(exc), "action": self.action})

            # === Resolve the workspace id the worker must inherit ===
            # The parent's own workspace_path wins over SessionRegistry; see
            # _resolve_worker_workspace_id() for why (a stale registry entry
            # cross-wires the worker onto another, possibly dead, workspace).
            ws_id = self._resolve_worker_workspace_id()

            workers = self._load_workers(ws_id)

            # ── ONE CLOCK (defect #5): resolve the caller's budget here ──
            # This is the earliest dispatch point.  ``strict=True`` means a
            # request above DECLARED_CEILING FAILS AT DISPATCH: no spawn, no
            # queue, no sleep -- a refusal envelope naming the request, the
            # ceiling and the layer that owns it.  Nothing on this path is
            # silently clamped any more.
            self._dispatch_budget = None
            if self.action in ("spawn", "query", "join", "wait_for_job"):
                try:
                    self._dispatch_budget = TimeBudget.resolve(
                        self.timeout_seconds,
                        # The default is the THREAD's own timeout, not the
                        # 300 s request default: the worker's agent loop runs
                        # against WORKER_TIMEOUT_SECONDS, so that is the number
                        # that governs.  The spawn re-resolve below
                        # (default=WORKER_TIMEOUT_SECONDS) already said so; a
                        # hop that returns before its handler re-resolves the
                        # budget (an early query envelope) must report the SAME
                        # clock instead of a contradicting 300.
                        default=WORKER_TIMEOUT_SECONDS,
                        cap=DECLARED_CEILING,
                        strict=True,
                        source=f"worker_thread.{self.action}",
                    )
                except TimeBudgetExceeded as exc:
                    return json.dumps(
                        {
                            "error": str(exc),
                            "message": str(exc),
                            "status": "rejected",
                            "action": self.action,
                            "worker_name": self.worker_name,
                            "requested_timeout_seconds": exc.requested,
                            "declared_ceiling_seconds": exc.ceiling,
                            "timeout_ceiling_owner": exc.owner,
                            "timeout_clamped": False,
                            "timeout_source": exc.source,
                        },
                        indent=2,
                        default=str,
                    )

            handler = {
                "list": lambda: self._action_list(workers),
                "spawn": lambda: self._action_spawn(workers, ws_id),
                "check": lambda: self._action_check(workers),
                "query": lambda: self._action_query(workers),
                "stop": lambda: self._action_stop(workers),
                "submit_query": lambda: self._action_submit_query(workers),
                "job_status": lambda: self._action_job_status(workers),
                "join": lambda: self._action_join(workers),
                "wait_for_job": lambda: self._action_join(workers),
                "pause": lambda: self._action_pause(workers),
                "reset": lambda: self._action_reset(workers),
                "inspect": lambda: self._action_inspect(workers),
            }[self.action]

            result = handler()
            # Every envelope a timed action returns carries the ONE clock it
            # was given (requested / effective / clamped / clamped_by /
            # source) as flat keys -- never buried in a string.
            if isinstance(result, dict) and self._dispatch_budget is not None:
                result = {**result, **self._dispatch_budget.as_envelope_fields()}
            if self.action not in self.CONTEXT_ACTIONS and self.context is not None:
                # A context this action cannot carry must be dropped VISIBLY.
                result["context_ignored"] = (
                    "context is only used by spawn/query/submit_query"
                )
            return json.dumps(result, indent=2, default=str)
        except Exception as exc:
            logger.exception("Worker failed")
            handle, runtime_mode = _dispatch_error_context(self)
            error_envelope = build_dispatch_error_envelope(
                exc,
                action=self.action,
                runtime_mode=runtime_mode,
                handle=handle,
            )
            if self.action not in self.CONTEXT_ACTIONS and self.context is not None:
                # Even a failed action must not drop a context invisibly.
                error_envelope["context_ignored"] = (
                    "context is only used by spawn/query/submit_query"
                )
            return json.dumps(error_envelope, indent=2)

    # -- helpers -----------------------------------------------------

    def _fold_query_into_context(self) -> None:
        """Fold the spawn task argument into ``context['query']``.

        ``context={'query': ...}`` is the long-standing spelling and the only
        one with a dispatch behind it (``_action_spawn`` copies ``context`` into
        ``thread._initial_context`` and then BLOCKS on the worker's first reply
        because that dict has a 'query' key).  ``query=`` -- and, on 'spawn',
        ``worker_query=`` -- exist because they are the shapes an agent reaches
        for, so both are merged INTO the context instead of growing a second
        dispatch path that could drift from the first.

        Precedence rules, all explicit:

        * one spelling given -> it becomes the task;
        * two present and DIFFERENT -> ``ValueError`` naming both, because
          silently picking one drops work the caller asked for;
        * all present and equal -> accepted once (the context already carries
          exactly that task, so nothing is duplicated or dispatched twice).

        ``worker_query`` is folded ONLY on ``action='spawn'``: on
        'query'/'submit_query' it is already the task and stays authoritative
        (a 'query' key in the context is dropped there and reported).
        """
        task = self.query
        if (
            self.action == "spawn"
            and self.worker_query is not None
            and self.worker_query.strip()
        ):
            # A non-empty worker_query on a spawn IS a spelling of the task.
            if task is not None and task.strip():
                other_field, other_task = "query", task
            elif (
                isinstance(self.context, dict)
                and str(self.context.get("query") or "").strip()
            ):
                other_field, other_task = "context['query']", str(self.context["query"])
            else:
                other_field, other_task = None, None
            if other_field is not None and other_task != self.worker_query:
                raise ValueError(
                    f"Ambiguous task: worker_query={self.worker_query[:40]!r} "
                    f"but {other_field}={other_task[:40]!r}. They differ, so "
                    "this call was rejected rather than dispatching one of "
                    "them silently -- pass the task once, as query=, "
                    "worker_query= or context={'query': ...}."
                )
            task = self.worker_query
        if task is None or not task.strip():
            return
        if self.action != "spawn":
            raise ValueError(
                f"'query' is only valid with action='spawn'; for "
                f"action='{self.action}' the task belongs in 'worker_query'. "
                "Nothing was dispatched."
            )
        if not isinstance(self.context, dict):
            self.context = {"query": task}
            return
        existing = self.context.get("query")
        if existing is None or (isinstance(existing, str) and not existing.strip()):
            merged = dict(self.context)
            merged["query"] = task
            self.context = merged
            return
        if str(existing) != task:
            raise ValueError(
                f"Conflicting tasks: query={task!r} but "
                f"context['query']={existing!r}. They differ, so this call was "
                "rejected rather than dispatching one of them silently -- pass "
                "the task once, either as query= or as context={'query': ...}."
            )

    def _followup_context_block(self) -> tuple[Optional[str], Optional[str]]:
        """Render ``context`` for a FOLLOW-UP query (``query``/``submit_query``).

        Returns ``(block, note)``.  ``block`` is the labelled text to PREPEND to
        ``worker_query`` -- ``None`` when the caller supplied no usable context.
        ``note`` is what the envelope should say about anything that was
        dropped.

        ``worker_query`` is authoritative on a follow-up, so a ``query`` key
        inside a context dict is DROPPED here and reported in ``note``; it is
        never merged and can never override the query being sent.

        A plain string is raw BRIEFING text, not a task.  ``coerce_context``
        turned it into ``{"query": <str>}``, which looks exactly like a genuine
        dict, so the pre-coercion value (``_raw_context``) is used instead.
        """
        raw = self._raw_context
        if isinstance(raw, str):
            text = raw.strip()
            return (
                f"{FOLLOWUP_CONTEXT_PREFIX}\n{text}" if text else None
            ), None

        context = self.context
        if context is None:
            return None, None
        if isinstance(context, str):
            text = context.strip()
            return (
                f"{FOLLOWUP_CONTEXT_PREFIX}\n{text}" if text else None
            ), None
        if not isinstance(context, dict):
            text = str(context).strip()
            return (
                f"{FOLLOWUP_CONTEXT_PREFIX}\n{text}" if text else None
            ), None

        payload = dict(context)
        note = None
        if "query" in payload:
            dropped = payload.pop("query")
            note = (
                "context['query'] ignored; worker_query wins "
                f"(context['query']={dropped!r})"
            )
        if not payload:
            return None, note
        rendered = json.dumps(
            payload, default=str, ensure_ascii=True, sort_keys=True
        )
        return f"{FOLLOWUP_CONTEXT_PREFIX}\n{rendered}", note

    def _compose_followup_query(self) -> tuple[str, Optional[str]]:
        """``worker_query`` with any follow-up context PREPENDED to it.

        One string, on purpose: every delivery path (direct ``send_query``, the
        detached FIFO ``enqueue_query``, the paused-resume dispatch) carries a
        single string, so one composition serves all three.  With no context
        supplied the result is ``worker_query`` byte-for-byte.
        """
        block, note = self._followup_context_block()
        if not block:
            return self.worker_query, note
        return f"{block}\n\n{self.worker_query}", note

    def _load_workers(self, ws_id: Optional[str]) -> list:
        """
        Load workers list from workers.json in workspace dir.

        Falls back to scanning workspace directories or ``_load_template_workers()``
        when the file is missing, empty, fails to parse, or when the workspace ID
        cannot be resolved.

        Template workers are **merged** into the result — any worker template found
        on disk (in ``resources/worker_templates/``) that is not already present in
        the workspace's ``workers.json`` is appended automatically.  This ensures
        newly added templates (e.g. ``default.json``) are always
        available without requiring workspace re-initialisation.
        """
        from tools.workspace.worker import _workspace_dir
        if not CAPABILITIES_AVAILABLE or not _workspace_dir:
            return []

        if not ws_id:
            scanned = self._scan_workspace_dirs_for_workers()
            if scanned:
                return self._merge_template_workers(scanned)
            logger.info("No workspace ID resolved and no workers.json found in any workspace, falling back to template workers")
            return _load_template_workers()

        workers_path = _workspace_dir(ws_id) / "workers.json"
        if not workers_path.exists():
            logger.info(f"workers.json not found at {workers_path}, falling back to templates")
            return _load_template_workers()

        try:
            data = json.loads(workers_path.read_text(encoding="utf-8"))
            if not data:  # empty array
                logger.info(f"workers.json is empty, falling back to templates")
                return _load_template_workers()
            return self._merge_template_workers(data)
        except (json.JSONDecodeError, OSError) as e:
            logger.warning(f"Failed to load workers.json: {e}, falling back to templates")
            return _load_template_workers()

    @staticmethod
    def _merge_template_workers(workers: list, *, include_bundled: bool = True) -> list:
        """
        Merge template workers from disk into *workers* (in-place of the list
        object, but returned for chaining).

        Any worker definition found in ``_load_template_workers()`` whose
        ``name`` is not already present in *workers* is appended.  This lets
        newly added template files (e.g. ``default.json``)
        become available without requiring workspace re-initialisation.

        Workers from the workspace file take precedence — existing names are
        never overwritten.
        """
        existing_names: set[str] = {
            w["name"] for w in workers
            if isinstance(w, dict) and w.get("name")
        }
        for template in _load_template_workers(include_bundled=include_bundled):
            name = template.get("name")
            if name and name not in existing_names:
                workers.append(template)
                existing_names.add(name)
                logger.info("Merged template worker '%s' into workspace workers", name)
        return workers

    def _scan_workspace_dirs_for_workers(self) -> list:
        """
        Scan ``~/.thoughtmachine/workspaces/<id>/workers.json`` for all workspace
        directories and return the first valid workers list found.

        This is a fallback when ``ws_id`` cannot be resolved (e.g. when the
        session's ``workspace_path`` config is not set).
        """
        import os

        base = Path(os.path.expanduser("~/.thoughtmachine/workspaces"))
        if not base.is_dir():
            return []

        for entry in sorted(base.iterdir()):
            if not entry.is_dir():
                continue
            workers_path = entry / "workers.json"
            if not workers_path.is_file():
                continue
            try:
                data = json.loads(workers_path.read_text(encoding="utf-8"))
                if data and isinstance(data, list):
                    logger.info(
                        "Loaded %d workers from %s (workspace fallback scan)",
                        len(data), workers_path,
                    )
                    return data
            except (json.JSONDecodeError, OSError):
                continue

        return []

    def _find_worker(self, workers: list, name: str) -> Optional[dict]:
        """Find a worker by name in the workers list."""
        for w in workers:
            if isinstance(w, dict) and w.get("name") == name:
                return w
        return None

    # ── workspace identity resolution ──────────────────────────────────
    #
    # A spawned worker is gated by ITS OWN ToolExecutor, against ITS OWN
    # workspace id.  If that id names a different (e.g. deleted) workspace than
    # the one this tool is running in, every permission category fails closed
    # and the worker can do nothing at all — the field symptom is
    # ``filesystem:banned`` inside a worker whose parent session has full
    # filesystem permission.
    #
    # Two independent sources can disagree:
    #
    #   1. ``self.workspace_path`` — the path ToolExecutor injected into this
    #      call, which is exactly the path the PARENT's permission gate
    #      resolved its own workspace id from.  Authoritative by construction.
    #   2. ``SessionRegistry`` — the ``workspace_id`` recorded against
    #      ``self.session_id``.  This is the source that goes stale: the
    #      registry is rebuilt from disk by scanning the legacy ``sessions/``
    #      dir *and* every ``workspaces/*/sessions/`` dir, and a session file
    #      found under more than one workspace dir is read "first found wins",
    #      stamped with whichever ``workspaces/<id>`` directory the scan
    #      reached first.  A moved/duplicated workspace, or a rebind that left
    #      the old record behind, therefore resolves a session to the wrong
    #      (possibly deleted) workspace.
    #
    # ``resolve_workspace_id()`` carries a second, milder aliasing hazard:
    # several workspace ``config.json`` files can normalise to the same root
    # and it then returns the alphabetically first match.  Both hazards are why
    # the path-derived id wins below and why a divergence is logged loudly
    # instead of being papered over.

    def _workspace_id_from_parent_path(self) -> Optional[str]:
        """Resolve the workspace id from this tool's injected ``workspace_path``.

        Uses the *facade* binding (``tools.workspace.worker``) rather than this
        module's own, so that tests patching
        ``tools.workspace.worker.resolve_workspace_id`` stay effective.
        """
        workspace_path = getattr(self, "workspace_path", None)
        if not isinstance(workspace_path, str) or not workspace_path:
            return None
        if not CAPABILITIES_AVAILABLE:
            return None
        try:
            from tools.workspace.worker import resolve_workspace_id

            return resolve_workspace_id(workspace_path) or None
        except Exception:
            logger.debug(
                "Worker tool could not resolve a workspace id from its injected "
                "workspace_path",
                exc_info=True,
            )
            return None

    def _workspace_id_from_registry(self) -> Optional[str]:
        """Return the ``workspace_id`` SessionRegistry records for this session.

        Best-effort: any registry failure (missing vault, unreadable state,
        unknown session) yields ``None`` so the path-derived id can decide.
        """
        if not self.session_id:
            return None
        try:
            from session.session_registry import SessionRegistry

            session_info = SessionRegistry.get_default().get(self.session_id)
        except Exception:
            return None
        if not session_info:
            return None
        return session_info.get("workspace_id") or None

    def _resolve_worker_workspace_id(self) -> Optional[str]:
        """Return the workspace id a spawned worker must inherit.

        Precedence: the id derived from this tool's own injected
        ``workspace_path`` (the workspace the parent session was actually gated
        against) beats the id recorded in ``SessionRegistry``.  The registry
        remains the source when no path is injected, and the last resort when
        the path cannot be mapped to a workspace at all.

        A divergence is logged as a WARNING naming both ids: it means one of
        the two sources is stale (see the block comment above
        ``_workspace_id_from_parent_path``).  The worker deliberately inherits
        the PARENT's id — inheriting the registry's id instead is what produced
        workers that resolve against a dead workspace and fail every permission
        category closed (``filesystem:banned``).
        """
        path_id = self._workspace_id_from_parent_path()
        registry_id = self._workspace_id_from_registry()

        # Prefer the workspace whose on-disk sidecar matches this session.
        # Reason: _workspace_id_from_parent_path() is a reverse-map from a
        # persisted workspace_path; after a project rename (EE ->
        # ThoughtMachine-dev) that cached path can be stale. Registry can be
        # stale too (older sessions pre-date it). Sidecar presence is the only
        # ground truth that says "this session is actually provisioned here".
        # The path is built from ``_workspace_dir`` -- the one authority for
        # ``<vault>/workspaces/<id>`` -- so the probe honours
        # ``THOUGHTMACHINE_VAULT_ROOT`` like every other vault path.
        chosen: Optional[str] = None
        try:
            _sid = self.session_id or ""

            def _has_sidecar(wid: str) -> bool:
                if not wid or not _sid or _workspace_dir is None:
                    return False
                return (
                    _workspace_dir(wid) / "sessions" / _sid / "permissions.json"
                ).exists()

            _path_ok = _has_sidecar(path_id)
            _reg_ok = _has_sidecar(registry_id)
            if _path_ok and not _reg_ok:
                chosen = path_id
            elif _reg_ok and not _path_ok:
                chosen = registry_id
        except Exception:
            # Never let a sidecar probe break resolution — fall through.
            logger.debug(
                "worker workspace sidecar probe failed; falling back to the "
                "path-derived id",
                exc_info=True,
            )
            chosen = None

        if chosen is None:
            # Inconclusive (both candidates provisioned, or neither, or the
            # probe failed): the path-derived id is the directory this session
            # is ACTUALLY running in, while the registry record is a persisted
            # mapping that can point at a workspace that has since been
            # moved/deleted -- that is the exact cross-wiring this method
            # exists to prevent. `path_id` falls back to the registry only
            # when the path-derived id is unavailable.
            chosen = path_id or registry_id

        if path_id and registry_id and path_id != registry_id:
            logger.warning(
                "Worker tool workspace cross-wiring: session %s is recorded in "
                "SessionRegistry under workspace %r, but the workspace_path it "
                "is actually running in resolves to %r; choosing %r. The worker "
                "inherits THIS session's workspace, so a stale registry entry "
                "(duplicate session records across workspace dirs resolve "
                "'first found wins') cannot point it at a dead workspace.",
                self.session_id,
                registry_id,
                path_id,
                chosen,
            )

        return chosen


    def _resolve_ws_dir(self, ws_id: str) -> Optional[Path]:
        """Resolve workspace directory from workspace ID."""
        from tools.workspace.worker import _workspace_dir
        if not CAPABILITIES_AVAILABLE or not _workspace_dir:
            return None
        return _workspace_dir(ws_id)

    def _build_agent_config(self) -> dict:
        """
        Build an agent config dict from the tool's injected agent_config.

        Returns a dict with provider, model, base_url, temperature and every
        other field present in ``self.agent_config`` (injected by ToolExecutor).
        This dict is passed to WorkerThread so it can create an ``AgentConfig``
        at runtime.

        ``api_key`` is present ONLY when the parent agent inherited its provider
        key to this tool (``Worker.inherits_parent_api_key``); every other field
        is injected unconditionally.  When the key is absent, the worker's
        ``Agent`` construction fails with a clean error reply that names the
        provider and the ``<PROVIDER>_API_KEY`` environment variable an operator
        can set.

        Also injects ``workspace_path`` from the parent tool's workspace_path
        so that the worker's AgentConfig has it set, which in turn lets the
        worker's ToolExecutor propagate it to tool calls.
        """
        cfg = self.agent_config or {}
        result = dict(cfg)

        # The worker's own ToolExecutor gates EVERY tool call against whatever
        # workspace this path resolves to, so it must be THIS session's
        # workspace and never a stale registry entry (see the workspace-identity
        # block above).  ``_resolve_registry_workspace()`` prefers
        # SessionRegistry -> WorkspaceRegistry and only falls back to the
        # injected ``workspace_path``; here the injected path wins instead,
        # because that is the value the parent's own gate already resolved
        # against.  Passing the registry's answer unconditionally is its own
        # cross-wiring path: the worker would re-gate against a foreign (or
        # deleted) workspace and fail every category closed.
        parent_ws = getattr(self, 'workspace_path', None)
        registry_ws = self._resolve_registry_workspace()
        ws_path = registry_ws or parent_ws
        if (
            isinstance(parent_ws, (str, os.PathLike))
            and isinstance(registry_ws, (str, os.PathLike))
            and not _same_workspace_root(parent_ws, registry_ws)
        ):
            logger.warning(
                "Worker tool building a worker config: the registry workspace "
                "root %r differs from this session's workspace_path %r. "
                "Passing the parent's path so the worker is not gated against "
                "a foreign workspace.",
                registry_ws,
                parent_ws,
            )
            ws_path = parent_ws
        if ws_path:
            result["workspace_path"] = ws_path

        # Inheritance is deliberately ABSENT: worktree_root is forwarded only
        # when THIS tool instance was itself given one, never copied from the
        # parent agent's config.  A sub-worker must therefore be opted in
        # explicitly, so it can never be silently dragged into a worktree
        # (writing to a checkout its caller is not looking at) merely because
        # the worker that spawned it happens to be bound there.
        _wt = getattr(self, 'worktree_root', None)
        if _wt:
            result['worktree_root'] = _wt

        # Propagate the workspace-lifecycle-manager feature flag so the
        # WorkerThread's _wlm_flag_enabled() sees it at the top level.
        # ToolExecutor normally injects it already; the nested fallback
        # covers direct callers that pass the legacy ``session_config``
        # shape.
        if "use_workspace_lifecycle_manager" not in result:
            nested_cfg = cfg.get("session_config") or {}
            result["use_workspace_lifecycle_manager"] = bool(
                nested_cfg.get("use_workspace_lifecycle_manager")
            )

        return result

    def _resolve_tool_class(self, tool_name: str) -> Optional[type[ToolBase]]:
        """Resolve a tool name string to its class via _TOOL_REGISTRY.

        Uses ``_get_tool_registry()`` which builds the registry lazily
        on first access to avoid the circular import with ``tools.__init__``.
        """
        cls = _get_tool_registry().get(tool_name)
        if cls is None:
            logger.warning("No known tool class for '%s'", tool_name)
            return None
        return cls

    def _find_all_worker_threads(self, worker_name: str,
                                 session_id: str | None = None) -> list[tuple[str, Any]]:
        """
        Search the ``_worker_registry`` for all entries matching *worker_name*.

        By default the search spans the entire registry, regardless of
        session_id.  When *session_id* is given the lookup is session-scoped.

        LIVENESS-BLIND BY CONTRACT: no ``is_alive()`` filter is applied. A dead
        predecessor must still be returned to force-replace, because its
        ``_execution_tracker`` is reachable through the thread OBJECT even when
        the thread can no longer run -- its tracked child, if any, is still out
        there. Filtering on liveness here would make exactly those leaked
        children unreachable.

        Returns a list of ``(session_key, thread)`` tuples.
        """
        registry = _WorkerRegistry.get_instance()
        if session_id is None:
            # Historical call shape (name only) — kept so wrappers and test
            # doubles that replace find_workers_by_name with a one-argument
            # callable keep working on the unscoped path.
            return registry.find_workers_by_name(worker_name)
        return registry.find_workers_by_name(worker_name, session_id=session_id)

    def _effective_max_workers(self) -> int:
        """
        Return this session's worker spawn cap.

        Reads the ``max_workers`` key from the injected ``agent_config``
        (top level first, then nested under ``session_config`` for the legacy
        shape). Invalid values (non-int, unparseable, or <= 0) fall back to
        the safe default ``MAX_WORKERS_PER_SESSION``.
        """
        cfg = self.agent_config or {}
        # Preferred key: ``max_workers_per_session`` (top-level, then nested
        # under ``session_config``), then the legacy ``max_workers`` key.
        raw = cfg.get("max_workers_per_session")
        if raw is None:
            nested_cfg = cfg.get("session_config")
            if isinstance(nested_cfg, dict):
                raw = nested_cfg.get("max_workers_per_session")
        if raw is None:
            raw = cfg.get("max_workers")
        if raw is None:
            nested_cfg = cfg.get("session_config")
            if isinstance(nested_cfg, dict):
                raw = nested_cfg.get("max_workers")
        if raw is None:
            return MAX_WORKERS_PER_SESSION
        try:
            cap = int(raw)
        except (TypeError, ValueError):
            return MAX_WORKERS_PER_SESSION
        if cap <= 0:
            return MAX_WORKERS_PER_SESSION
        return cap

    def _live_workers_in_session(self, session_key: str) -> int:
        """Count LIVE workers currently registered for ``session_key``.

        Liveness is runtime-mode dependent, so this cannot ask the thread
        question: under the process substrate the body lives in a child
        interpreter and the supervisor-side object's ``is_alive()`` is ``False``
        even while that child is healthy and answering. ``worker_is_live`` is
        the predicate that knows the difference, and it reproduces
        ``is_alive()`` exactly for an unstamped/thread-mode worker.

        Registry entries are RETAINED after terminal exit by design, so "it is
        in the registry" is not "it counts": a retained-but-finished entry
        must not hold a spawn slot open, and a live one must be counted.
        """
        # Function-local like every other worker_runtime import in this module
        # (this module is also loaded inside the child interpreter).
        from tools.workspace.worker import _registry_lock, _worker_registry
        from tools.workspace.worker_runtime import worker_is_live
        count = 0
        # A None scope matches NOTHING: the pre-conversion bare
        # ``sid == session_key`` matched no key, while ``key_matches`` reads a
        # None filter as "do not narrow" -- i.e. every session. Fail closed
        # rather than relying on a caller never passing None.
        if session_key is None:
            return 0
        with _registry_lock:
            for key, thread in _worker_registry.items():
                if key_matches(key, session_id=session_key) and worker_is_live(thread):
                    count += 1
        return count

    # -- action implementations --------------------------------------

    def _action_list(self, workers: list) -> dict:
        """Return all known worker definitions plus runtime status.

        Each live instance carries its plain liveness (``alive``) next to the
        status the body reports, so a row can no longer claim ``ready`` for an
        instance that nothing is running (see ``_list_entry_for``).
        """
        from tools.workspace.worker import _registry_lock, _worker_registry
        session_key = self.session_id or _NO_SESSION_KEY
        augmented = []
        for w in workers:
            name = w.get("name", "")
            base = dict(w)
            # Merge runtime status from registry — one entry per live instance.
            with _registry_lock:
                # A None scope matches NOTHING (the bare ``key[0] ==
                # session_key`` matched no key either); ``key_matches`` would
                # read None as "do not narrow" and merge every session.
                instances = [] if session_key is None else [
                    (key_parts(key)[2], thread)
                    for key, thread in _worker_registry.items()
                    if key_matches(key, session_id=session_key, worker_name=name)
                ]
            if instances:
                from tools.workspace.worker_runtime import runtime_handle_for

                for iid, thread in sorted(instances, key=lambda item: item[0]):
                    handle = runtime_handle_for(session_key, name, iid)
                    augmented.append(_list_entry_for(base, iid, thread, handle))
            else:
                entry = dict(base)
                entry["instance_id"] = None
                entry["instance_label"] = name
                entry["runtime_status"] = "stopped"
                augmented.append(entry)

        return {"workers": augmented, "count": len(augmented)}

    def _action_inspect(self, workers: list) -> dict:
        """Report each worker instance's RUNTIME SUBSTRATE -- read-only.

        A self-check, not a control verb: for every live instance of every
        worker defined here it answers "what is actually running this worker?"
        -- the mode its runtime handle was built in, whether a child process
        exists, that child's pid and liveness, the pid of THIS process, and
        whether the child turns out to be this very process.

        Nothing here starts, drives or forks anything: the per-instance
        answers come from ``WorkerRuntimeHandle.substrate()``, which never
        calls ``_ensure_process_runtime``. A worker with no live handle is
        reported (``has_runtime_handle=False``, no substrate) rather than
        hidden, because "there is no handle here" is itself the finding.
        """
        from tools.workspace.worker import _registry_lock, _worker_registry
        from tools.workspace.worker_runtime import runtime_handle_for

        session_key = self.session_id or _NO_SESSION_KEY
        parent_pid = os.getpid()
        entries = []
        for w in workers:
            name = w.get("name", "")
            with _registry_lock:
                # A None scope matches NOTHING (see ``_action_list``): fail
                # closed instead of letting ``key_matches`` widen to all.
                instances = [] if session_key is None else sorted(
                    (key_parts(key)[2], thread)
                    for key, thread in _worker_registry.items()
                    if key_matches(key, session_id=session_key, worker_name=name)
                )
            if not instances:
                entries.append({
                    "worker_name": name,
                    "instance_id": None,
                    "has_runtime_handle": False,
                    "runtime_mode": None,
                    "child_exists": None,
                    "child_pid": None,
                    "child_alive": None,
                    "parent_pid": parent_pid,
                    "same_process": None,
                })
                continue
            for iid, thread in instances:
                handle = runtime_handle_for(session_key, name, iid)
                entry = {
                    "worker_name": name,
                    "instance_id": iid,
                    "has_runtime_handle": handle is not None,
                }
                if handle is None:
                    entry.update({
                        "runtime_mode": None,
                        "child_exists": None,
                        "child_pid": None,
                        "child_alive": None,
                        "parent_pid": parent_pid,
                        "same_process": None,
                    })
                else:
                    entry.update(handle.substrate())
                expired_at = getattr(thread, "_dispatch_expired_at", None)
                entry["orphaned"] = expired_at is not None
                if expired_at is not None:
                    entry["dispatch_expired_at"] = expired_at
                    entry["dispatch_expired_query_id"] = getattr(
                        thread, "_dispatch_expired_query_id", None
                    )
                entries.append(entry)

        return {
            "workers": entries,
            "count": len(entries),
            "parent_pid": parent_pid,
        }

    def _spawn_context_payload(self) -> dict:
        """Build the initial-context payload for THIS spawn.

        ONE briefing channel: the fresh path stores this on the thread and
        ``run()`` renders it via ``initial_context_message``; the
        continue-existing and paused-resume paths (which have no fresh thread
        to hand it to) render the very same payload and prepend it to the
        query.  Anything added to the briefing must be added HERE, or the two
        routings diverge again.
        """
        if self.context is not None and isinstance(self.context, dict):
            # A COPY, not an alias: the caller may reuse one context dict
            # across several spawns.
            payload = dict(self.context)
        elif isinstance(self.context, str) and self.context:
            # A plain-string context means "the task" per the tool schema; it
            # must become the query, not be silently dropped.
            payload = {"query": self.context}
        else:
            payload = {}
        if self.purpose is not None:
            payload["purpose"] = self.purpose
        if self.style is not None:
            payload["style"] = self.style
        if self.meta is not None:
            payload["meta"] = self.meta
        return payload

    def _reuse_dispatch_context(self, query: str) -> tuple:
        """Compose the text delivered to an ALREADY-EXISTING instance.

        Returns ``(text, context_keys, error)``.  ``error`` is a reason string
        when a supplied briefing cannot be rendered (an unserializable or
        self-referencing context): the caller must then REFUSE the dispatch
        instead of dropping the briefing, which is what used to happen here.
        """
        extras = self._spawn_context_payload()
        # The query travels as the message body itself, so it is not repeated
        # inside the payload.
        extras.pop("query", None)
        if "style" not in (self.model_fields_set or set()):
            # ``style`` has a MODEL default ("precise"): a default is not a
            # supplied briefing, so it must neither appear as a phantom context
            # block nor turn a context-less spawn into a dispatch.
            extras.pop("style", None)
        context_keys = list(extras)
        if not extras:
            return query, context_keys, None
        try:
            rendered = initial_context_message(extras)["content"]
        except (TypeError, ValueError) as exc:
            return "", context_keys, (
                f"supplied initial context ({', '.join(context_keys)}) cannot "
                f"be rendered: {type(exc).__name__}: {exc}"
            )
        return (f"{rendered}\n\n{query}" if query else rendered), context_keys, None

    def _release_failed_spawn_registration(
        self,
        session_key: str,
        spawn_iid: Any,
        epoch: Optional[int],
        workspace_id: str,
    ) -> None:
        """Undo the registration a spawn made before the fence refused it.

        ``_action_spawn`` registers the thread, seeds its epoch record and
        publishes its runtime handle *before* the runtime handle is asked to
        dispatch. When that dispatch is refused by a stale fence -- the one
        failure that proves nothing was started, and the only one undone here;
        every other failure (a timeout, a transport error) deliberately keeps
        its registration, because it cannot prove no child started -- the
        worker never took: leaving those writes in place would outlive the
        failed spawn as a phantom instance -- drawn by the UI, counted by
        nothing, stoppable by nobody, and there until restart.

        Each leg is best-effort and separately guarded: this runs on a failure
        path that is already reporting an error, and cleanup must never mask
        the failure that brought us here.
        """
        try:
            _WorkerRegistry.get_instance().unregister_worker(
                session_key,
                self.worker_name,
                instance_id=spawn_iid,
                epoch=epoch,
                workspace_id=workspace_id,
            )
        except Exception:
            logger.debug(
                "Spawn: could not unregister worker '%s' instance %r after a "
                "failed spawn",
                self.worker_name,
                spawn_iid,
                exc_info=True,
            )
        try:
            # Function-local, like every other worker_runtime import in this
            # module: worker_thread is also loaded inside the child interpreter.
            from tools.workspace.worker_runtime import unregister_runtime_handle

            unregister_runtime_handle(
                self.session_id,
                self.worker_name,
                instance_id=spawn_iid,
                epoch=epoch,
            )
        except Exception:
            logger.debug(
                "Spawn: could not unregister the runtime handle for worker "
                "'%s' instance %r after a failed spawn",
                self.worker_name,
                spawn_iid,
                exc_info=True,
            )

    def _reap_predecessor_executions(self, thread: Any, worker_label: str) -> None:
        """Terminate a REPLACED instance's tracked executions before its successor.

        THE CHOICE (and why it is this layer): the reap happens HERE, on the
        predecessor's own ``_execution_tracker``, from the force-replace path,
        immediately BEFORE ``thread.kill()`` -- not later, in
        ``WorkerRuntimeHandle._ensure_process_runtime``, when the successor
        forks its own child. ``_ensure_process_runtime`` holds only its own
        worker object and has no route back to the instance it replaced, so
        this force loop is the last layer that still has the predecessor in
        hand. ``thread.kill()`` does call ``_terminate_tracked_executions()``
        as well, but that call is deliberately best-effort (it swallows every
        failure) and sits after the status write and the journal bookkeeping --
        neither of which may gate it. Reaping FIRST and without a guard is what
        turns "the predecessor's child is gone" into a precondition of the
        replacement instead of a hope.

        A refusal PROPAGATES (``WorkerHandleError``): no successor is created
        while the instance it replaces still owns a child nobody can name --
        such a child outlives its worker with no owner left to reap it, which
        is exactly the leak this closes.

        A predecessor with no tracker (a duck-typed double, a thread-mode
        instance) tracked nothing, so there is no child to release.

        LIVENESS: this layer is deliberately blind to whether the predecessor
        thread is still alive. A DEAD predecessor is still returned by
        ``_find_all_worker_threads`` because a dead thread object still owns the
        ``_execution_tracker`` its child was registered in, and a child
        outliving a dead parent is precisely the leak being closed.
        """
        tracker = getattr(thread, "_execution_tracker", None)
        terminate_all = getattr(tracker, "terminate_all", None)
        if not callable(terminate_all):
            logger.debug(
                "Force-spawn: stale worker '%s' has no execution tracker; "
                "nothing was tracked to reap",
                worker_label,
            )
            return
        terminate_all(
            getattr(thread, "worker_name", self.worker_name),
            getattr(thread, "_container_manager", None),
            None,
            session_id=getattr(thread, "session_id", None),
        )

    def _action_spawn(self, workers: list, ws_id: Optional[str]) -> dict:
        """Spawn a worker thread from its definition in workers.json."""
        # ── Commit 8: dispatcher-side duration instrumentation ──
        # Definition of the "dispatch wall" window: it measures the PARENT
        # session's own wall-clock time spent handling THIS spawn action —
        # from the moment _action_spawn begins (spawn_started_at, taken before
        # any worker lookup, creation, or registry lock) to the moment the
        # response envelope is returned to the caller (dispatch_finished_at).
        # dispatch_started_at marks the actual point at which the worker is
        # started/queried.  These numbers are DISPATCHER-side (this parent
        # process) and are deliberately independent of the worker's own clock
        # (see worker_self_reported) — anti-pattern member 4.
        spawn_started_at = time.time()
        from tools.workspace.worker import GATE_AVAILABLE, WorkerThread, _registry_lock, _worker_registry, check_required_categories, resolve_workspace_id
        # Liveness for EVERY registry read below (dedupe, double-check, cap):
        # ``worker_is_live`` asks the runtime-mode-correct question, and is
        # byte-for-byte ``is_alive()`` for an unstamped/thread-mode worker.
        # Function-local like every other worker_runtime import in this module
        # (this module is also loaded inside the child interpreter).
        from tools.workspace.worker_runtime import worker_is_live
        definition = self._find_worker(workers, self.worker_name)
        if definition is None:
            return {
                "error": f"Worker '{self.worker_name}' not found in workers.json",
            }

        # ── Force-respawn: restart THIS session's instances only ──
        # Force is a restart of *my* worker, never a global name sweep: a
        # worker of the same name owned by another session (and therefore by
        # another workspace) is not this caller's property and must survive
        # untouched.  Session scoping is what makes force workspace-safe.
        session_key = self.session_id or _NO_SESSION_KEY
        if self.force:
            stale_instances = self._find_all_worker_threads(
                self.worker_name, session_id=session_key
            )
            stopped_info = []
            # ── D5: reap EVERY predecessor BEFORE any of them is killed ──
            # The reap is a precondition of the WHOLE replacement, not of one
            # iteration. Killing instance A and only then discovering that
            # instance B cannot release its child would leave a half-replaced
            # worker behind (A dead and unregistered, B alive) with no way
            # back. So pass 1 only REAPS and collects failures: nothing is
            # killed, joined or unregistered until every instance has answered.
            reap_failures = []
            for sid, thread in stale_instances:
                worker_label = f"{self.worker_name} (session={sid})"
                # The instance this spawn REPLACES must have released its
                # tracked child before the successor can fork one: a child
                # left behind here has no owner once this loop unregisters the
                # thread. Refusal propagates -- the replacement does not happen
                # (see _reap_predecessor_executions for why this layer).
                try:
                    self._reap_predecessor_executions(thread, worker_label)
                except WorkerHandleError as exc:
                    reap_failures.append((sid, exc))
            if reap_failures:
                _detail = "; ".join(f"{sid}: {exc}" for sid, exc in reap_failures)
                logger.error(
                    "Force-spawn: refusing to replace worker '%s' -- %d "
                    "predecessor instance(s) could not release their tracked "
                    "child(ren); NOTHING was killed or unregistered: %s",
                    self.worker_name,
                    len(reap_failures),
                    _detail,
                )
                return {
                    "error": (
                        f"Cannot force-replace worker '{self.worker_name}': "
                        f"{len(reap_failures)} predecessor instance(s) could "
                        f"not release their tracked child: {_detail}"
                    ),
                }
            # Pass 2: every predecessor released its child, so the replacement
            # may proceed -- kill, join and unregister them.
            for sid, thread in stale_instances:
                worker_label = f"{self.worker_name} (session={sid})"
                logger.info("Force-spawn: killing stale worker '%s'", worker_label)

                # Only a thread that is genuinely gone may be unregistered below:
                # popping the entry of a live thread would orphan it (alive, but
                # invisible to every registry lookup, so it can never be stopped,
                # checked or reaped).
                survived_force_stop = False
                try:
                    # PHASE 2.1a: force-respawn REPLACES this instance — it must
                    # terminate. stop() only detaches now (and would leave the
                    # stale thread parked and alive forever).
                    thread.kill()
                    # Robust join with retry (same pattern as the termination
                    # paths in _action_reset / the session cascade)
                    # A thread that was never started in THIS process has no
                    # ``ident``, and ``Thread.join()`` then raises RuntimeError
                    # ("cannot join thread before it is started"). In the
                    # default process runtime mode that is the NORMAL shape:
                    # ``start()`` deliberately returns early because the body
                    # lives in the child process. So there is nothing here to
                    # wait for -- skip the wait instead of raising. Skipping
                    # proves nothing about liveness, so ``survived_force_stop``
                    # is still decided by the ``is_alive()`` probe alone.
                    if getattr(thread, "ident", None) is None:
                        logger.debug(
                            "Force-spawn: stale worker '%s' was never started in "
                            "this process (no thread ident); skipping join",
                            worker_label,
                        )
                        if thread.is_alive():
                            survived_force_stop = True
                    else:
                        _budget = max(30, thread._timeout_seconds)
                        _elapsed = 0.0
                        while _elapsed < _budget:
                            thread.join(timeout=2.0)
                            _elapsed += 2.0
                            if not thread.is_alive():
                                break
                        if thread.is_alive():
                            survived_force_stop = True
                except Exception as exc:
                    logger.exception("Error killing stale worker '%s': %s", worker_label, exc)
                    # stop() raised: the thread is only recycled if it actually died.
                    survived_force_stop = bool(
                        getattr(thread, "is_alive", lambda: False)()
                    )
                finally:
                    # F3: compact summarized history before persisting so a
                    # force-stop right after SummarizeTool does not persist ~2x.
                    if thread._worker_ctx is not None:
                        thread._worker_ctx.compact_after_summary()
                    thread._save_context()
                    if survived_force_stop:
                        # Leave the entry in place: the instance is NOT recycled
                        # and callers must still be able to see and stop it.
                        logger.error(
                            "Force-spawn: worker '%s' instance %s survived "
                            "force-stop (still alive); its registry entry is "
                            "kept so the instance is not orphaned",
                            self.worker_name,
                            getattr(thread, "instance_id", None),
                        )
                    else:
                        _replaced_handle_keys = []
                        with _registry_lock:
                            for key, t in list(_worker_registry.items()):
                                # ``sid is not None`` reproduces the bare
                                # ``key[0] == sid`` comparison, which matched
                                # NOTHING for a None scope.
                                if (
                                    sid is not None
                                    and key_matches(
                                        key,
                                        session_id=sid,
                                        worker_name=self.worker_name,
                                    )
                                    and t is thread
                                ):
                                    _worker_registry.pop(key, None)
                                    _replaced_handle_keys.append(key)
                        # S7a-3: drop the replaced incarnation's handle too,
                        # outside the registry lock and fenced with ITS epoch, so
                        # this teardown can never unplug the handle of the
                        # instance this spawn is about to create.
                        _unregister_runtime_handles(
                            _replaced_handle_keys,
                            epoch=getattr(thread, "_generation", None),
                        )
                stopped_info.append({"session_id": sid, "status": thread.status})
            if stopped_info:
                logger.info(
                    "Force-spawn: stopped %d stale instance(s) of worker '%s'",
                    len(stopped_info), self.worker_name,
                )

        # Prevent duplicate spawns (session-scoped key, instance-aware).
        # Name-only spawns allocate a fresh instance id (1, 2, ...); the sole
        # exception is a single PAUSED instance, which is resumed so the main
        # agent can seamlessly re-query it without manual stop/resume steps.
        resume_paused_worker = None
        spawn_iid = None
        explicit_iid = self.instance_id
        reuse_target = None  # (thread, instance_id, legacy_message); set when a
                             # live non-paused instance is reused (D2).
        with _registry_lock:
            live_same = []
            for key, t in list(_worker_registry.items()):
                # ``session_key is not None`` reproduces the bare
                # ``key[0] == session_key`` filter, which matched NOTHING for a
                # None scope; ``key_matches`` alone would widen to every session.
                if session_key is not None and key_matches(
                    key, session_id=session_key, worker_name=self.worker_name
                ):
                    iid = key_parts(key)[2]
                    if worker_is_live(t):
                        live_same.append((iid, t))
            if explicit_iid is not None:
                match = [t for iid, t in live_same if iid == explicit_iid]
                if match:
                    existing = match[0]
                    # A paused instance is auto-resumed ONLY when it is a
                    # legitimate continue-existing target: force means
                    # "restart", and a thread with a stop already in flight
                    # is dead — resuming either one resurrects a stopped
                    # worker that then reports {"status": "stopped"}.
                    if (
                        existing.status == "paused"
                        and not self.force
                        and not _stop_already_pending(existing)
                    ):
                        if getattr(existing, "_manual_only_pause", False):
                            return {
                                "error": (
                                    f"Worker '{self.worker_name}' instance "
                                    f"{explicit_iid} is paused (manual-only) "
                                    "and will not be auto-resumed by a query; "
                                    "resume it explicitly with the 'resume' action."
                                ),
                                "status": "paused",
                            }
                        # Paused worker — auto-resume and re-route the new query.
                        resume_paused_worker = existing
                    elif self.force or _stop_already_pending(existing):
                        # Force (or a stop already in flight): never reuse or
                        # resume. Route to the double-checked spawn at the SAME
                        # explicit id, which re-checks the registry under the
                        # lock and either spawns there (the old instance is
                        # gone by then) or refuses with an explicit error (it
                        # is still registered and alive).
                        spawn_iid = explicit_iid
                    else:
                        # Continue-existing routing: an explicit instance that
                        # is live and not paused is reused, not rejected. Any
                        # spawn query is delivered to it AFTER the lock (D2).
                        reuse_target = (
                            existing,
                            explicit_iid,
                            (
                                f"Worker '{self.worker_name}' instance "
                                f"{explicit_iid} is already running; reusing "
                                "the existing instance."
                            ),
                        )
                else:
                    spawn_iid = explicit_iid
            else:
                only_live = live_same[0][1] if len(live_same) == 1 else None
                if (
                    only_live is not None
                    and only_live.status == "paused"
                    and not self.force
                    and not _stop_already_pending(only_live)
                ):
                    if getattr(live_same[0][1], "_manual_only_pause", False):
                        return {
                            "error": (
                                f"Worker '{self.worker_name}' is paused "
                                "(manual-only) and will not be auto-resumed by "
                                "a query; resume it explicitly with the "
                                "'resume' action."
                            ),
                            "status": "paused",
                        }
                    resume_paused_worker = live_same[0][1]
                elif only_live is not None and _stop_already_pending(only_live):
                    # A live thread whose stop is already in flight is dead: it
                    # must not be reused (the query would hang or come back as
                    # the stale {"status": "stopped"} envelope). Allocate a
                    # NEW id for the replacement instead of colliding with the
                    # dying entry, which is still registered until it exits.
                    spawn_iid = max([iid for iid, _ in live_same], default=0) + 1
                elif len(live_same) == 1 and not self.force:
                    # Continue-existing routing: a single live (non-paused)
                    # instance is reused instead of spawning a duplicate. Any
                    # spawn query is delivered to it AFTER the lock (D2).
                    reuse_target = (
                        live_same[0][1],
                        live_same[0][0],
                        (
                            f"Worker '{self.worker_name}' is already running; "
                            "reusing the existing instance."
                        ),
                    )
                else:
                    spawn_iid = max([iid for iid, _ in live_same], default=0) + 1

        # ── Reuse deliver-and-block (D2) ──
        # A spawn request colliding with a live, non-paused instance used to
        # silently DROP its query. Now the query is delivered to the existing
        # instance via send_query (private reply queue) and the caller blocks
        # for the reply — same semantics as a query action, without spawning a
        # duplicate. The existing worker is NEVER stopped on timeout: it is a
        # pre-existing live instance, not one we spawned, and it can be
        # queried again later.
        if reuse_target is not None:
            reuse_thread, reuse_iid, reuse_message = reuse_target
            query = (
                self.context.get("query", "")
                if isinstance(self.context, dict)
                else str(self.context or "")
            )
            # ── D2 (reuse): the briefing rides WITH the query ──
            # This instance already exists, so there is no run() to hand an
            # ``_initial_context`` to.  The payload the fresh path renders is
            # composed here and PREPENDED to the query, in the same
            # ``initial_context_message`` channel.  A briefing that cannot be
            # rendered REFUSES the dispatch: dropping it is exactly the silent
            # loss this branch used to cause.
            dispatch_text, context_keys, context_error = self._reuse_dispatch_context(
                query
            )
            if context_error is not None:
                return {
                    "error": (
                        f"Worker '{self.worker_name}' instance {reuse_iid} was "
                        f"NOT dispatched: {context_error}. Nothing was sent to "
                        "the existing instance; re-send the spawn with a "
                        "serializable context."
                    ),
                    "note": (
                        "The existing instance is untouched and can still be "
                        "queried via action='query'."
                    ),
                    "worker_name": self.worker_name,
                    "instance_id": reuse_iid,
                    "instance_label": getattr(reuse_thread, "instance_label", None),
                    "spawned": False,
                    "status": reuse_thread.status,
                    "**context_ignored**": (
                        "context was NOT delivered: "
                        f"{', '.join(context_keys) or 'context'}"
                    ),
                }
            if not dispatch_text:
                # No query AND no supplied context — nothing was dropped; keep
                # the legacy reuse message.
                return {
                    "worker_name": self.worker_name,
                    "instance_id": reuse_iid,
                    "instance_label": getattr(reuse_thread, "instance_label", None),
                    "spawned": False,
                    "status": reuse_thread.status,
                    "message": reuse_message,
                }
            wait = _worker_query_wait_timeout(
                getattr(reuse_thread, "_timeout_seconds", None),
                fallback=300.0,
            )
            # ── Commit 8: dispatch window opens — query about to be delivered ──
            dispatch_started_at = time.time()
            try:
                # Runtime-mode aware: in process mode the existing instance's
                # queues have no consumer (its thread was never started), so a
                # direct send_query would be dropped on the floor and answered
                # by nothing.
                response = deliver_query_to_worker(
                    reuse_thread, dispatch_text, timeout=wait
                )
                _clear_dispatch_expiry(reuse_thread)
            except TimeoutError as exc:
                return {
                    "error": str(exc),
                    "note": (
                        f"Worker '{self.worker_name}' instance {reuse_iid} did "
                        "not respond within the query window; the existing "
                        "instance is still alive and can be queried again via "
                        "action='query'."
                    ),
                    "worker_name": self.worker_name,
                    "instance_id": reuse_iid,
                    "instance_label": getattr(reuse_thread, "instance_label", None),
                    "spawned": False,
                    "status": reuse_thread.status,
                }
            except RuntimeError as exc:
                # WorkerQueryTransportMissing / WorkerRuntimeLost: no transport,
                # or the child died under the query. Both are answers about this
                # instance, and neither may escape a spawn call as a raise.
                transport_envelope = {
                    "error": f"{type(exc).__name__}: {exc}",
                    "note": (
                        f"Worker '{self.worker_name}' instance {reuse_iid} "
                        "could not be delivered the query; it was not "
                        "restarted. Check it with action='check', then query "
                        "it again or stop it."
                    ),
                    "worker_name": self.worker_name,
                    "instance_id": reuse_iid,
                    "instance_label": getattr(reuse_thread, "instance_label", None),
                    "spawned": False,
                    "status": reuse_thread.status,
                }
                if context_keys:
                    # Nothing reached the instance, so the briefing went with
                    # the query: say so instead of dropping it quietly.
                    transport_envelope["**context_ignored**"] = (
                        "context was NOT delivered with the query: "
                        f"{', '.join(context_keys)}"
                    )
                return transport_envelope
            elapsed = reuse_thread._last_elapsed()
            # ── Commit 8: dispatch window closes — envelope about to return ──
            dispatch_finished_at = time.time()
            return {
                "worker_name": self.worker_name,
                "instance_id": reuse_iid,
                "instance_label": getattr(reuse_thread, "instance_label", None),
                "spawned": False,
                "status": reuse_thread.status,
                "response": response,
                "elapsed_seconds": round(elapsed, 1) if elapsed is not None else None,
                # Commit 8: worker's self-measured value, never trusted as the
                # dispatch duration (anti-pattern member 4).  Always present;
                # null when the worker self-reported nothing.
                "worker_self_reported": (
                    {"elapsed_seconds": round(elapsed, 1)}
                    if elapsed is not None else None
                ),
                # Commit 8: dispatcher-side timing (this parent process).
                "spawn_started_at": spawn_started_at,
                "dispatch_started_at": dispatch_started_at,
                "dispatch_finished_at": dispatch_finished_at,
                "dispatch_duration_wall": dispatch_finished_at - dispatch_started_at,
            }

        # Resume first, outside the registry lock (holding it while waiting on
        # the output queue can take minutes).  A thread that refuses to resume
        # has a stop already in flight: it is DEAD, so its output queue must
        # not be replayed — that is exactly how the stale
        # {"status": "stopped"} envelope got handed back to the caller.  Fall
        # through to a fresh spawn instead.
        if (
            resume_paused_worker is not None
            and resume_paused_worker.resume() is False
        ):
            logger.warning(
                "Spawn: paused worker '%s' (session=%s) refused to resume "
                "(stop already in flight); spawning a fresh instance instead",
                self.worker_name, session_key,
            )
            resume_paused_worker = None
            if explicit_iid is not None:
                spawn_iid = explicit_iid
            else:
                spawn_iid = max([iid for iid, _ in live_same], default=0) + 1

        if resume_paused_worker is not None:
            # Send the new query to the worker we just resumed.
            query = (
                self.context.get("query", "")
                if isinstance(self.context, dict)
                else str(self.context or "")
            )
            # ── D2 (paused resume): the briefing rides WITH the query ──
            # Same routing class as continue-existing — an ALREADY-EXISTING
            # instance, with no run() to hand ``_initial_context`` to — so it
            # gets the very same composed text, and refuses for the very same
            # reason when the briefing cannot be rendered.
            dispatch_text, context_keys, context_error = self._reuse_dispatch_context(
                query
            )
            if context_error is not None:
                return {
                    "error": (
                        f"Worker '{self.worker_name}' instance "
                        f"{resume_paused_worker.instance_id} was NOT "
                        f"dispatched: {context_error}. The paused instance was "
                        "left untouched; resume it explicitly with the "
                        "'resume' action and re-send a serializable context."
                    ),
                    "worker_name": self.worker_name,
                    "instance_id": resume_paused_worker.instance_id,
                    "instance_label": resume_paused_worker.instance_label,
                    "spawned": False,
                    "status": resume_paused_worker.status,
                    "**context_ignored**": (
                        "context was NOT delivered: "
                        f"{', '.join(context_keys) or 'context'}"
                    ),
                }
            query = dispatch_text
            # Drain stale park markers / None signals left by pause() in the
            # input queue.  If a real query was queued by someone else, keep it — but the
            # NEW spawn query runs FIRST (F4 FIFO): it is enqueued before the
            # stale item, which is re-queued at the tail and processed after.
            # ── Commit 8: dispatch window opens — query about to be delivered ──
            dispatch_started_at = time.time()
            resume_wait = _worker_query_wait_timeout(
                getattr(resume_paused_worker, "_timeout_seconds", None),
                fallback=SPAWN_QUEUE_TIMEOUT,
            )
            _resume_handle = runtime_dispatch_handle(resume_paused_worker)
            if _resume_handle is not None:
                # Process mode: the resumed body is a child. The input queue
                # below belongs to a thread that was never started, so draining
                # stale park markers and reading _output_queue would be theatre
                # — nothing consumes either. The handle is the transport, and
                # the stale-marker drain is a thread-mode concern only.
                try:
                    final_result = _resume_handle.dispatch_query(
                        str(query), timeout=resume_wait
                    )
                except Exception as exc:  # noqa: BLE001 - a spawn reports, never raises
                    logger.debug(
                        "Spawn: resume-path dispatch failed for worker '%s'",
                        self.worker_name, exc_info=True,
                    )
                    final_result = json.dumps({
                        "error": (
                            f"Worker '{self.worker_name}' did not answer the "
                            f"resumed query: {type(exc).__name__}: {exc}"
                        ),
                        "note": (
                            "The paused worker was resumed but its runtime "
                            "did not produce a response."
                        ),
                    })
            else:
                stale_query = None
                try:
                    while True:
                        item = resume_paused_worker._input_queue.get_nowait()
                        if item is not None and item is not _PARK_SENTINEL:
                            stale_query = item
                            break
                except queue.Empty:
                    pass

                resume_paused_worker._input_queue.put(query)
                if stale_query is not None:
                    resume_paused_worker._input_queue.put(stale_query)
                try:
                    final_result = resume_paused_worker._output_queue.get(
                        timeout=resume_wait
                    )
                except queue.Empty:
                    final_result = json.dumps({
                        "error": f"Worker '{self.worker_name}' did not respond within {resume_wait}s",
                        "note": "Worker timed out. The paused worker was resumed but did not produce a response.",
                    })
            try:
                parsed = json.loads(final_result) if final_result else {}
            except (json.JSONDecodeError, TypeError):
                parsed = {"response": final_result}
            if not isinstance(parsed, dict):
                parsed = {"response": str(parsed)}
            parsed.setdefault("worker_name", self.worker_name)
            parsed.setdefault("spawned", True)
            parsed.setdefault("instance_id", resume_paused_worker.instance_id)
            parsed.setdefault("instance_label", resume_paused_worker.instance_label)
            elapsed = resume_paused_worker._last_elapsed()
            if elapsed is not None:
                parsed["elapsed_seconds"] = round(elapsed, 1)
            # ── Commit 8: dispatch window closes — envelope about to return ──
            dispatch_finished_at = time.time()
            # Commit 8: self-reported value (never trusted as dispatch duration).
            parsed["worker_self_reported"] = (
                {"elapsed_seconds": round(elapsed, 1)}
                if elapsed is not None else None
            )
            parsed["spawn_started_at"] = spawn_started_at
            parsed["dispatch_started_at"] = dispatch_started_at
            parsed["dispatch_finished_at"] = dispatch_finished_at
            parsed["dispatch_duration_wall"] = dispatch_finished_at - dispatch_started_at
            return parsed

        # ── Session-level spawn cap ──
        # Count LIVE workers already running for this session and refuse the
        # spawn at/above the cap. Force-replacements never reach this point:
        # the force block above already stopped and popped the stale entry.
        max_workers = self._effective_max_workers()
        live_workers = self._live_workers_in_session(session_key)
        if live_workers >= max_workers:
            return {
                "error": (
                    f"Worker spawn limit reached: {live_workers}/{max_workers} "
                    f"workers already running for this session. Stop an existing "
                    f"worker before spawning '{self.worker_name}'."
                ),
                "max_workers": max_workers,
                "live_workers": live_workers,
            }

        # Build agent config for this worker
        agent_config = self._build_agent_config()
        if agent_config is None:
            return {
                "error": "Cannot create worker: AgentConfig unavailable. "
                          "Check that agent_config has provider and model.",
                "worker_name": self.worker_name,
            }

        # Resolve workspace directory for persistence
        ws_dir: Optional[Path] = None
        if ws_id:
            ws_dir = self._resolve_ws_dir(ws_id)
        if ws_dir is None:
            return {
                "error": "Cannot create worker: no workspace directory resolved.",
                "worker_name": self.worker_name,
            }

        # Declared tool names.  An empty list is the implicit "all simplified
        # tools" default; the capability registry below owns that meaning.
        tool_names = list(definition.get("tools") or [])
        # ── Spawn-time profile ─────────────────────────────────────────
        # The SESSION profile is the ONE authority for spawn-time category
        # validation: a worker carries no permissions of its own (its declared
        # footprint was deleted), so there is nothing to intersect into it.
        # Copied, because the check below must not alias a live session dict.
        spawn_session_permissions = dict(
            self.effective_permissions or self.session_permissions or {}
        )
        # ── Capability resolution (fail loud, before the thread is built) ──
        # The registry says which tools EXIST for this build; the category
        # below says which of them may RUN (§7.2).  A name this build cannot
        # ship aborts the spawn here, before any worker object is constructed,
        # so no half-capable worker can ever start.
        from tools.capability_registry import (
            CapabilityRegistry,
            CapabilityResolveError,
        )

        universe = _worker_tool_universe()
        try:
            capability_registry = CapabilityRegistry.resolve(
                [_canonical_worker_tool_name(name) for name in tool_names],
                available_names=tuple(universe),
                lookup=universe,
                blocklist=_WORKER_BLOCKLIST,
                parent_enabled_tools=(self.agent_config or {}).get("enabled_tools"),
                permission_veto=None,
            )
        except CapabilityResolveError as err:
            return {
                "error": (
                    f"Worker '{self.worker_name}' requires tool(s) not "
                    "shippable by this build: "
                    f"{', '.join(err.missing_names)}"
                ),
                "worker_name": self.worker_name,
                "missing_tools": list(err.missing_names),
            }

        # Canonical class map: keyed by class name, so a tool's alias spelling
        # cannot create a second entry for the same class.
        tool_classes: Dict[str, type[ToolBase]] = {
            cls.__name__: cls for cls in capability_registry.resolved.values()
        }
        missing_tools: list[str] = []
        # The same removals in structured form, for the spawn RESULT envelope.
        removed_tools: list[dict] = []

        if not tool_names:
            # Implicit "all simplified tools" default: report the privilege,
            # never grant it silently (§4.2).  The spawn envelope is unchanged.
            implicit_granted = _worker_granted_tool_names(capability_registry)
            if implicit_granted:
                logger.warning(
                    "Worker '%s' has an empty tool list (implicit / "
                    "unrestricted): resolved to %d tool(s) from the default "
                    "universe",
                    self.worker_name, len(implicit_granted),
                )

        if tool_names:
            # Blocklist exclusions stay SOFT (the worker spawns without them)
            # and are reported to the operator, never silently dropped.
            for excluded_name in capability_registry.excluded:
                logger.warning(
                    "Worker '%s': tool %s (excluded for worker safety)",
                    self.worker_name, excluded_name,
                )
            for tool_name, cls in capability_registry.resolved.items():
                # Spawn-time category filter (FAIL CLOSED): a tool is removed
                # from THIS worker's tool set only when it can do NOTHING under
                # the session -- when NO variant of its requirement set is
                # grantable.  A params-dependent tool declares one variant per
                # legal call shape (``ToolBase.get_required_category_variants``),
                # so the params-less UNION no longer strips the operations the
                # session WAS granted (GitWriteTool under a
                # ``write_on_feature_branch`` grant).  Removals are never
                # silent -- each one is carried into the spawn result
                # (``removed_tools``) and into the warning logged once the
                # thread has been started.
                #
                # An EMPTY variant list degrades to the params-less probe, so an
                # override that enumerates nothing stays FAIL-CLOSED.
                tool_variants: list[list[str]] = [
                    list(_cats) for _cats in cls.get_required_category_variants()
                ] or [list(cls.get_required_categories({}))]
                if GATE_AVAILABLE and check_required_categories is not None:
                    # A variant with NO requirement is grantable by definition:
                    # the tool has a call shape that asks the gate for nothing.
                    _grantable = any(not _cats for _cats in tool_variants)
                    _variant_errors: list[str] = []
                    if not _grantable:
                        for _cats in tool_variants:
                            _ok, _err = check_required_categories(
                                required=_cats,
                                effective=spawn_session_permissions,
                                tool_name=tool_name,
                                tool_args={},
                                description=(
                                    f"Worker '{self.worker_name}' spawn-time"
                                    f" category check for {tool_name}"
                                ),
                                is_worker_context=True,
                            )
                            if _ok:
                                _grantable = True
                                break
                            if _err and _err not in _variant_errors:
                                _variant_errors.append(_err)
                    if not _grantable:
                        # The UNION of every variant -- what the tool could
                        # need across all its legal call shapes, i.e. exactly
                        # the list the params-less probe reported before.
                        _required: list[str] = list(
                            dict.fromkeys(
                                _cat for _cats in tool_variants for _cat in _cats
                            )
                        )
                        if len(tool_variants) == 1:
                            _reason = (
                                f"requires {', '.join(_required)}, not available "
                                "in this session"
                            )
                        else:
                            _reason = (
                                "no operation is grantable: requires any one of "
                                f"{'; '.join(', '.join(_c) for _c in tool_variants)},"
                                " not available in this session"
                            )
                        removed_tools.append({
                            "tool": tool_name,
                            "reason": _reason,
                            "required": _required,
                            "detail": "; ".join(_variant_errors),
                        })
                        missing_tools.append(f"{tool_name} ({_reason})")
                        tool_classes.pop(tool_name, None)

        # Resolve project root from workspace config so tools get the right
        # workspace_path (the project root, not the worker's internal dir).
        project_root: Optional[str] = None
        if ws_dir:
            config_path = ws_dir / "config.json"
            try:
                config_data = json.loads(config_path.read_text(encoding="utf-8"))
                if isinstance(config_data, dict):
                    project_root = config_data.get("root")
            except (FileNotFoundError, json.JSONDecodeError, OSError):
                project_root = None

        # Compute effective timeout: explicit tool override, otherwise None so
        # WorkerThread.__init__ applies its SESSION-owned resolution chain
        # (definition > agent_config > session_config > WORKER_TIMEOUT_SECONDS).
        # ── ONE CLOCK (defect #5) ──────────────────────────────────────
        # The SESSION-owned chain the thread would apply (definition >
        # agent_config > session_config > WORKER_TIMEOUT_SECONDS) is evaluated
        # here, exactly once, through the declared ceiling -- and the resolved
        # ``effective`` is what the thread is given, so the worker's own agent
        # loop (worker_thread.py:2985 -> AgentConfig.timeout_seconds) times out
        # on the same number the caller waits for.
        _chain_timeout = definition.get("timeout_seconds")
        if _chain_timeout is None:
            _chain_timeout = (agent_config or {}).get("worker_timeout_seconds")
        if _chain_timeout is None:
            _chain_timeout = (
                (agent_config or {}).get("session_config") or {}
            ).get("worker_timeout_seconds")
        _requested_timeout = (
            self.timeout_seconds
            if self.timeout_seconds is not None
            else _chain_timeout
        )
        budget = TimeBudget.resolve(
            _requested_timeout,
            default=WORKER_TIMEOUT_SECONDS,
            cap=DECLARED_CEILING,
            strict=True,
            source="worker_thread.spawn",
        )
        self._dispatch_budget = budget
        effective_timeout = budget.effective

        # Build a ContainerManager bound to this session/workspace so the
        # worker can stop/remove the containers it owns at teardown. Falls
        # back to None when Docker/ContainerManager is unavailable — worker
        # teardown then skips container cleanup instead of crashing (mirrors
        # tools/container_control._make_manager).
        container_manager = None
        if _CM is not None:
            try:
                workspace_id = None
                try:
                    from thoughtmachine.workspace_capabilities import resolve_workspace_id
                    workspace_id = resolve_workspace_id(ws_dir)
                except Exception:
                    pass
                container_manager = _CM(
                    workspace_path=ws_dir,
                    session_id=self.session_id,
                    workspace_id=workspace_id or ws_id or "default",
                    session_permissions=self.effective_permissions or self.session_permissions,
                )
            except Exception:
                container_manager = None

        # Spawn-time snapshot semantics must be enforced by COPY: passing the
        # supervisor's object by reference would leave every worker of a
        # session sharing ONE mutable permissions dict.
        _spawn_permissions = self.effective_permissions or self.session_permissions
        if _spawn_permissions is not None:
            _spawn_permissions = dict(_spawn_permissions)

        # ── Forced spawn starts from a clean slate ──
        # A forced spawn REPLACES the previous incarnation, so it must not
        # rehydrate that incarnation's conversation.  The persisted transcript
        # is removed here, BEFORE the constructor allocates the new generation,
        # so ``_load_context()`` in run() finds nothing and the worker builds a
        # fresh WorkerContext.  (Before this, a forced spawn restored the old
        # transcript, so a freshly spawned worker came up already consuming
        # ~92k of its own token budget.)  The path comes from
        # ``WorkerRegistry.worker_dir`` -- the same helper that builds
        # ``self._worker_dir`` -- so the two cannot drift apart.  A NON-forced
        # spawn never reaches this block: conversation continuity across
        # spawn/query boundaries stays the default for it.
        # No resolved workspace dir ⇒ nothing to unlink, and building the path
        # must not raise TypeError (only OSError is caught below).
        if self.force and ws_dir is not None:
            _stale_context = _WorkerRegistry.worker_dir(
                ws_dir, self.session_id, self.worker_name, spawn_iid,
            ) / "context.json"
            try:
                _stale_context.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning(
                    "Force-spawn: could not remove the previous conversation "
                    "at %s (%s); the new instance may restore it",
                    _stale_context, exc,
                )

        # Create and start the worker thread
        thread = WorkerThread(
            name=self.worker_name,
            definition=definition,
            agent_config=agent_config,
            workspace_dir=ws_dir,
            tool_classes=tool_classes if tool_classes else None,
            session_permissions=_spawn_permissions,
            project_root=project_root,
            timeout_seconds=effective_timeout,
            session_id=self.session_id,
            workspace_id=ws_id,
            instance_id=spawn_iid,
            container_manager=container_manager,
        )
        # Pin the dispatch-time budget on the thread so later hops (query /
        # join) reuse THIS number instead of re-resolving a different one.
        store_budget_on_thread(thread, budget)

        # S5: close the runtime -> supervisor frame seam for this worker. The
        # handle is built here and never started, so nothing about the thread's
        # own run() changes; it only receives the frames the thread emits
        # (WorkerState / Heartbeat) from this point on -- before thread.start(),
        # because a status write or heartbeat in the first turn is exactly the
        # window where a late sink loses frames. The import is function-local
        # to match this method's existing local-import block (worker_runtime is
        # a supervisor-side module; importing it at module level would put it in
        # the worker body's import graph, which the child process also loads),
        # not because of an import cycle -- worker_runtime imports only the
        # protocol module.
        from tools.workspace.worker_runtime import (
            attach_thread_frame_sink,
            register_runtime_handle,
        )

        _runtime_handle = attach_thread_frame_sink(thread)

        # Store initial context for the thread to pick up in run().  This is a
        # COPY, not an alias: the caller may reuse one context dict across
        # several spawns, so aliasing it and then mutating it in place would
        # cross-contaminate workers and mutate caller-owned state.
        # ONE briefing channel: the payload (copy of the caller's context plus
        # purpose/style/meta) is built by ``_spawn_context_payload``, which the
        # continue-existing and paused-resume paths reuse so a briefing reaches
        # an EXISTING instance in the same shape.
        thread._initial_context = self._spawn_context_payload()

        # Context persistence on spawn is now conditional:
        #   * NON-forced spawn — context.json is preserved. If it exists from a
        #     previous run it is loaded in run() and _initial_context is merged
        #     into the loaded context rather than replacing it, so worker
        #     conversation state persists across spawn/query boundaries.
        #   * FORCED spawn — the previous conversation was already unlinked
        #     above (before the constructor), so run() loads nothing and the
        #     worker starts from an empty conversation plus _initial_context.
        #     force means a genuine clean slate, not a restore.

        # -- Command channel: a stale command.json is left IN PLACE --
        # There is deliberately no spawn-time cleanup here any more.  The
        # TODO that used to sit at this spot ("command.json carries no
        # instance/id fence") described the race the CommandFence closes:
        # ``_generation`` is re-allocated for every spawn, so a command a
        # PREVIOUS incarnation (or another session sharing the directory)
        # wrote can never match the new epoch and is QUARANTINED by
        # ``_poll_command`` on the first poll.  Unlinking it here would
        # destroy the only evidence that a foreign writer addressed this
        # worker -- and could delete a command that is mid-claim.

        # ── Fix 1 (P0.1): Double-checked locking for spawn concurrency ──
        # Re-check under lock before registering to prevent TOCTOU race:
        # another thread may have spawned the same worker between the early
        # check (above) and this registration point.
        with _registry_lock:
            # S2: the ONE 4-tuple key this spawn registers, seeds and releases
            # under. ``ws_id`` is the workspace the thread was built for, so
            # every leg below addresses the same registry entry instead of
            # re-deriving a key that could drift.
            _spawn_key = make_key(
                session_key, self.worker_name, spawn_iid, workspace_id=ws_id
            )
            existing = _worker_registry.get(_spawn_key)
            # RETAINED entries are normal here (a finished worker keeps its
            # entry so it stays reportable), so ``is_alive()`` would call a
            # live process-mode predecessor dead and let the write below
            # overwrite its key -- orphaning a running child.
            if existing is not None and worker_is_live(existing):
                # Another thread won the race — don't overwrite.
                # With force this is not a lost race but a failed stop: the
                # instance we asked to replace is still registered and alive
                # (it may also have a stop already in flight, which is what
                # routed us here from the early availability check). Say so
                # instead of the generic "already running".
                if self.force:
                    _why = (
                        "a stop already in flight"
                        if _stop_already_pending(existing)
                        else "could not be stopped"
                    )
                    return {
                        "error": (
                            f"Worker '{self.worker_name}' instance {spawn_iid} "
                            f"could not be replaced: the existing instance is "
                            f"still running ({_why}) and survived force-stop; "
                            "it was left registered so it is not orphaned. "
                            "Wait for it to exit before spawning this id again."
                        ),
                        "status": existing.status,
                        "worker_name": self.worker_name,
                        "instance_id": spawn_iid,
                        "stop_pending": _stop_already_pending(existing),
                    }
                return {
                    "error": (
                        f"Worker '{self.worker_name}' instance {spawn_iid} "
                        f"is already running"
                    ),
                    "status": existing.status,
                }
            # Re-check the spawn cap under the lock (TOCTOU guard): another
            # spawn may have registered between the early cap check and here.
            live_now = sum(
                1
                for key, t in _worker_registry.items()
                # ``session_key is not None`` keeps the old bare-comparison
                # meaning: a None scope counts NOTHING (key_matches would count
                # every session's workers).
                if session_key is not None
                and key_matches(key, session_id=session_key)
                and worker_is_live(t)
            )
            if live_now >= max_workers:
                return {
                    "error": (
                        f"Worker spawn limit reached: {live_now}/{max_workers} "
                        f"workers already running for this session. Stop an existing "
                        f"worker before spawning '{self.worker_name}'."
                    ),
                    "max_workers": max_workers,
                    "live_workers": live_now,
                }
            _worker_registry[_spawn_key] = thread
            # S7a: seed the epoch record in THIS SAME critical section. Without
            # it the raw write above registers a thread with no epoch, so the
            # fenced run() teardown (CAS on the thread's own _generation) can
            # never match and the entry would leak in _worker_registry forever.
            # register_worker() cannot be used here: it takes this very
            # (non-reentrant) _registry_lock, and moving the registration
            # outside the block would re-open the capped-spawn TOCTOU race this
            # block exists to close.
            _spawn_epoch = getattr(thread, "_generation", None)
            # S7a: mirror WorkerRegistry._coerce_epoch — only a real int may become
            # an epoch; a duck-typed/mocked _generation must degrade to unversioned
            # rather than poisoning the map with a value that breaks later int
            # comparisons on this key.
            if not isinstance(_spawn_epoch, int) or isinstance(_spawn_epoch, bool):
                _spawn_epoch = None
            if _spawn_epoch is not None:
                _stored_epoch = _registry_instance._worker_epochs.get(_spawn_key)
                if _stored_epoch is None or _stored_epoch <= _spawn_epoch:
                    _registry_instance._worker_epochs[_spawn_key] = _spawn_epoch

        # S7a-3: publish the handle the frame-sink attachment just built, so the
        # supervisor's command path can reach this worker in process instead of
        # only through ``command.json``.
        #
        # Placement is AFTER the critical section above, never inside it: the
        # handle store takes its own lock, and the ordering every caller
        # respects is registry -> handle, never the other way round.  The
        # section itself is not restructured for this -- moving the registry
        # write out of it would re-open the capped-spawn TOCTOU race the block
        # exists to close.
        #
        # The key's session id is the RAW ``self.session_id``, not
        # ``session_key``: the routes look a handle up with exactly the value
        # they address the worker with, and ``_NO_SESSION_KEY`` is a
        # registry-only sentinel -- keying handles with it would make every
        # legacy worker's handle unreachable, a silent miss instead of a
        # visible failure.
        #
        # Fail open, like the other spawn-side bookkeeping here: an instance id
        # that is not an int cannot key a handle, and a spawn must never break
        # over it (nor invent a default).  ``epoch`` is the same coerced value
        # seeded into ``_worker_epochs`` above, so the store's compare-and-set
        # speaks the registry's language; ``None`` means "unversioned" and
        # registers exactly as it did before this change.
        try:
            if isinstance(spawn_iid, int) and not isinstance(spawn_iid, bool):
                register_runtime_handle(
                    _runtime_handle,
                    session_id=self.session_id,
                    worker_name=self.worker_name,
                    instance_id=spawn_iid,
                    epoch=_spawn_epoch,
                )
            else:
                logger.debug(
                    "Spawn: not registering a runtime handle for worker '%s' "
                    "instance %r: the instance id is not an int",
                    self.worker_name,
                    spawn_iid,
                )
        except Exception:
            logger.debug(
                "Spawn: could not register a runtime handle for worker '%s' "
                "instance %r",
                self.worker_name,
                spawn_iid,
                exc_info=True,
            )

        # ── Commit 8: dispatch window opens — the worker thread starts here ──
        dispatch_started_at = time.time()
        thread.start()

        if missing_tools:
            # Kept as a log line (operators watch it) AND surfaced in the
            # result envelope below as ``removed_tools``.
            logger.warning(
                "Worker '%s' spawned but tool(s) removed at spawn: %s",
                self.worker_name, missing_tools,
            )

        # ── Wait for first response if auto-query was queued ──
        # If initial context has a "query" key, the worker auto-processes it
        # and puts the result in _output_queue.  We wait for that first
        # response, then return it while the thread stays alive for future
        # queries.  If no auto-query was queued, return immediately.
        #
        # Which body runs that query, though, depends on the runtime mode, and
        # only ONE of the two answers to that question has a producer:
        #
        # * thread mode -- the worker's own run() auto-consumes
        #   ``_initial_context["query"]`` and puts the reply on
        #   ``_output_queue``. Reading the queue is correct.
        # * process mode -- the supervisor thread is deliberately never
        #   started (``WorkerThread.start`` refuses to run a second body beside
        #   the child), and the briefing that crosses the process boundary has
        #   the query stripped (``_briefing_only``), precisely so the child does
        #   not run it a second time. Nothing in the child writes to this
        #   queue. The spawn therefore has to drive the child itself, through
        #   the handle, and read the answer from the dispatch.
        #
        # Getting this wrong is silent: the queue read cannot fail, it can only
        # wait, so a healthy process-mode worker was reported as "did not
        # respond within 63.0s" after blocking the spawn for 63s.
        has_auto_query = (
            thread._initial_context is not None
            and isinstance(thread._initial_context, dict)
            and "query" in thread._initial_context
        )
        if has_auto_query:
            auto_wait = _worker_query_wait_timeout(
                getattr(thread, "_timeout_seconds", None),
                fallback=SPAWN_QUEUE_TIMEOUT,
            )
            from tools.workspace.worker_runtime import MODE_THREAD, StaleWorkerFence

            _spawn_mode = declared_runtime_mode(thread)
            _spawn_handle = getattr(thread, "_runtime_handle", None)
            # The handle is only usable if it speaks for the mode the thread is
            # actually stamped with: a stale handle from an earlier incarnation
            # would dispatch into a body this spawn did not create.
            if (
                _spawn_mode is not None
                and _spawn_mode != MODE_THREAD
                and _spawn_handle is not None
                and getattr(_spawn_handle, "mode", None) == _spawn_mode
            ):
                try:
                    final_result = _spawn_handle.dispatch_query(
                        str(thread._initial_context["query"]),
                        timeout=auto_wait,
                    )
                except Exception as exc:  # noqa: BLE001 - a spawn reports, never raises
                    # The registration, its epoch record and its runtime handle
                    # were all written BEFORE this dispatch, so a refusal here
                    # would leave a worker that never ran behind in the
                    # registry. Undo them -- but ONLY for a fence refusal, the
                    # one failure that proves nothing was running: the fence
                    # fires before the request is delivered, so there is no
                    # body whose registration we could be tearing out from
                    # under the caller.
                    #
                    # Deny-by-default for every other failure (a timeout, a
                    # transport error after the dispatch was entered): those
                    # leave us unable to prove no child started, and popping
                    # the entry of a live worker is strictly worse than a
                    # phantom -- alive, invisible, unstoppable except by an
                    # operator. A registration we cannot disprove therefore
                    # stays, and stays visible and stoppable by 'reset'.
                    if isinstance(exc, StaleWorkerFence):
                        self._release_failed_spawn_registration(
                            session_key,
                            spawn_iid,
                            _spawn_epoch,
                            workspace_id=ws_id,
                        )
                    # A fence, a lost runtime or a per-query timeout: each is a
                    # real answer about this worker, and none of them may
                    # escape as an exception from a spawn call.
                    logger.debug(
                        "Worker '%s': %s-mode spawn dispatch failed",
                        self.worker_name, _spawn_mode, exc_info=True,
                    )
                    # The same self-describing envelope the generic dispatch
                    # path returns: error_type, error_stage, traceback_tail and
                    # the substrate diagnostics (refusal, ipc_capability,
                    # process_start_error) arrive via this merge, so a failed
                    # spawn query names the substrate instead of only quoting
                    # str(exc).  'error' is OVERWRITTEN after the merge: the
                    # spawn wording predates the envelope and is kept
                    # byte-identical for callers that already match on it.
                    _spawn_error = build_dispatch_error_envelope(
                        exc,
                        action="spawn",
                        runtime_mode=_spawn_mode,
                        handle=_spawn_handle,
                        stage="spawn_dispatch",
                    )
                    _spawn_error["error"] = (
                        f"Worker '{self.worker_name}' spawn query failed "
                        f"in {_spawn_mode} mode: "
                        f"{type(exc).__name__}: {exc}"
                    )
                    _spawn_error["note"] = (
                        "The worker's runtime did not answer the spawn "
                        "query. It is registered and can be retried via "
                        "action='query'."
                    )
                    _spawn_error["runtime_mode"] = _spawn_mode
                    _spawn_error.setdefault("instance_id", thread.instance_id)
                    _spawn_error.setdefault(
                        "instance_label", thread.instance_label
                    )
                    final_result = json.dumps(_spawn_error)
            elif _spawn_mode is not None and _spawn_mode != MODE_THREAD:
                # Fail fast instead of burning the budget: in a non-thread mode
                # there is no producer for _output_queue, so the fallback below
                # would block for the whole timeout and lie about the cause.
                final_result = json.dumps({
                    "error": (
                        f"Worker '{self.worker_name}' spawned in "
                        f"{_spawn_mode} mode but has no runtime handle, so "
                        "its spawn query cannot be dispatched. This is a "
                        "supervisor bug, not a worker failure."
                    ),
                    "runtime_mode": _spawn_mode,
                })
            else:
                try:
                    final_result = thread._output_queue.get(timeout=auto_wait)
                except queue.Empty:
                    final_result = json.dumps({
                        "error": f"Worker '{self.worker_name}' did not respond "
                                 f"within {auto_wait}s",
                        "note": "Worker timed out. The result above is partial work "
                                 "completed before timeout. The worker thread is still "
                                 "alive — you can query it again via action='query' to "
                                 "request continuation.",
                    })
            try:
                parsed = json.loads(final_result) if final_result else {}
            except (json.JSONDecodeError, TypeError):
                parsed = {"response": final_result}
            if not isinstance(parsed, dict):
                parsed = {"response": str(parsed)}
            parsed.setdefault("worker_name", self.worker_name)
            parsed.setdefault("spawned", True)
            parsed.setdefault("instance_id", thread.instance_id)
            parsed.setdefault("instance_label", thread.instance_label)
            # Declared tools this session could not support are reported in the
            # RESULT, not only in the log: the envelope the caller reads must
            # say which tool was dropped and why.
            if removed_tools:
                parsed.setdefault("removed_tools", removed_tools)
            elapsed = thread._last_elapsed()
            if elapsed is not None:
                parsed["elapsed_seconds"] = round(elapsed, 1)
            # ── Commit 8: dispatch window closes — envelope about to return ──
            dispatch_finished_at = time.time()
            # Commit 8: self-reported value (never trusted as dispatch duration).
            parsed["worker_self_reported"] = (
                {"elapsed_seconds": round(elapsed, 1)}
                if elapsed is not None else None
            )
            parsed["spawn_started_at"] = spawn_started_at
            parsed["dispatch_started_at"] = dispatch_started_at
            parsed["dispatch_finished_at"] = dispatch_finished_at
            parsed["dispatch_duration_wall"] = dispatch_finished_at - dispatch_started_at
            return parsed
        else:
            # No auto-query — return immediately; worker stays alive
            # ── Commit 8: dispatch window closes — envelope about to return ──
            dispatch_finished_at = time.time()
            return {
                "worker_name": self.worker_name,
                "instance_id": thread.instance_id,
                "instance_label": thread.instance_label,
                "spawned": True,
                "status": "ready",
                # Declared tools the session profile could not support travel
                # in the RESULT too: the caller must see WHY a tool is absent.
                **({"removed_tools": removed_tools} if removed_tools else {}),
                # Commit 8: worker reported nothing yet (no query ran).
                "worker_self_reported": None,
                "spawn_started_at": spawn_started_at,
                "dispatch_started_at": dispatch_started_at,
                "dispatch_finished_at": dispatch_finished_at,
                "dispatch_duration_wall": dispatch_finished_at - dispatch_started_at,
            }

    def _heartbeat_summary(self, hb_iso: Optional[str]):
        """Summarize a worker's heartbeat age for the check payload.

        Returns ``(age_seconds, stale)`` where ``age_seconds`` is rounded to
        one decimal (None when there is no/invalid heartbeat) and ``stale`` is
        True when the heartbeat is older than HEARTBEAT_STALE_AFTER_S.
        """
        if not hb_iso:
            return (None, False)
        try:
            hb_dt = datetime.fromisoformat(hb_iso)
            if hb_dt.tzinfo is None:
                hb_dt = hb_dt.replace(tzinfo=timezone.utc)
            age = round((datetime.now(timezone.utc) - hb_dt).total_seconds(), 1)
            return (age, age > HEARTBEAT_STALE_AFTER_S)
        except (ValueError, TypeError):
            return (None, False)

    def _action_check(self, workers: list) -> dict:
        """Check on a specific worker by name (+ optional instance_id).

        Resolves live instances for the current session first; when no
        instance_id is given and none are live here, falls back to counting
        any foreign-session instances found -- COUNTED, never DESCRIBED: a
        worker owned by another session (and therefore another workspace) is
        not this caller's property, so its status, in-flight query text,
        heartbeat and error never leave this method.
        Name-only lookups against multiple live instances require an explicit
        instance_id.
        """
        session_key = self.session_id or _NO_SESSION_KEY
        # Liveness for EVERY ``alive`` field below: ``worker_is_live`` asks the
        # runtime-mode-correct question. A process-mode worker's supervisor
        # thread is deliberately never started, so ``is_alive()`` reports such a
        # worker dead even while its child is healthy and answering. Function-
        # local like every other worker_runtime import in this module (this
        # module is also loaded inside the child interpreter).
        from tools.workspace.worker_runtime import worker_is_live
        _get_worker_lifecycle_observer()  # best-effort: ensure observer subscription
        try:
            thread, sid, iid = _resolve_worker_thread(
                self.worker_name,
                instance_id=self.instance_id,
                session_id=session_key,
            )
        except _WorkerAmbiguityError as exc:
            msg = str(exc)
            all_instances = []
            if self.instance_id is None and "is not running" in msg:
                # Not found in current session → search across all sessions
                all_instances = self._find_all_worker_threads(self.worker_name)
            if all_instances:
                # COUNTED, never DESCRIBED.  These instances belong to ANOTHER
                # session (and therefore another workspace): they are not this
                # caller's property, and the same doctrine governs them as the
                # reset path (``_find_all_worker_threads`` scoped by
                # ``self.session_id``) and CheckSystem's "another workspace's
                # records are counted, never described".  So the answer says
                # the name exists elsewhere -- and NOTHING about what it is
                # doing: no ``status``, no ``current_task`` (a foreign worker's
                # in-flight query text), no ``last_heartbeat``, no ``error``,
                # no liveness.  The session keys stay: an identifier used for
                # count-only attribution, not a description of the work.
                if len(all_instances) == 1:
                    sid, _ = all_instances[0]
                    return {
                        "worker_name": self.worker_name,
                        "session_id": sid,
                        "note": "Worker is from a different session",
                    }
                # Multiple instances across sessions
                instances = [{"session_id": sid} for sid, _ in all_instances]
                return {
                    "worker_name": self.worker_name,
                    "note": "Worker instances found across multiple sessions",
                    "instances": instances,
                    "count": len(instances),
                }

            if "ambiguous" in msg:
                # Name maps to multiple live instances in this session — the
                # caller must pass an explicit instance_id.
                return {
                    "error": msg,
                    "worker_name": self.worker_name,
                }

            # No instances found anywhere — report as stopped
            entry = self._find_worker(workers, self.worker_name)
            if entry:
                return {
                    "worker_name": self.worker_name,
                    "status": "stopped",
                    "current_task": None,
                    "last_heartbeat": None,
                    "error": None,
                }
            return {
                "error": f"Worker '{self.worker_name}' not found",
            }

        age, stale = self._heartbeat_summary(thread.last_heartbeat)
        return {
            "worker_name": self.worker_name,
            "instance_id": iid,
            "instance_label": _WorkerRegistry.instance_label(self.worker_name, iid),
            "status": thread.status,
            "current_task": thread.current_task,
            "last_heartbeat": thread.last_heartbeat,
            "error": thread.error,
            "session_id": sid,
            "current_context_tokens": thread.get_current_context_tokens(),
            "max_context_tokens": thread.max_context_tokens,
            "alive": worker_is_live(thread),
            "conversation_length": len(thread._worker_ctx.user_history) if thread._worker_ctx else 0,
            "last_heartbeat_age_s": age,
            "stale": stale,
        }

    def _wait_for_worker_exit(self, thread) -> bool:
        """Wait (bounded) for a cooperatively-stopped worker thread to exit.

        Used by the sync-query timeout path so ``_action_query`` never returns
        while the worker thread is still alive (e.g. stuck inside a
        DockerCodeRunner call): the caller must observe a terminal state, not
        an in-flight thread. Same join-retry pattern as ``_action_stop``
        (budget = max(30, thread timeout)); never Thread.kill. Returns True
        when the thread exited within the budget, False when the budget
        elapsed with the daemon thread still alive (the envelope then reports
        the degraded outcome and the thread is left to terminate on its own).

        The wait OBSERVES THE TURN'S STOP (``tools.cancellation.active_stop_event``)
        at the top of every slice: a stop ends THIS WAIT promptly and returns
        False -- the thread is not confirmed exited -- with the cause named in
        the log, instead of parking the caller behind a wedged worker body for
        the whole budget.  A ``None`` event (nothing bound: direct/test use)
        leaves the wait exactly as it was.  PAUSE is deliberately NOT observed:
        this is a bounded wait being abandoned, not a turn being paused -- a
        pause never ends a stop wait.
        """
        # The thread may be a test double (or otherwise lack a numeric
        # ``_timeout_seconds``); fall back to the module default so the join
        # budget stays a bounded number.
        _timeout_seconds = getattr(thread, "_timeout_seconds", WORKER_TIMEOUT_SECONDS)
        if not isinstance(_timeout_seconds, (int, float)):
            _timeout_seconds = WORKER_TIMEOUT_SECONDS
        _join_budget = max(30, int(_timeout_seconds or WORKER_TIMEOUT_SECONDS))
        # Process runtime mode: the body is in the child process and the
        # supervisor Thread was never started, so there is nothing to join and
        # Thread.join() would raise.  Skipping the wait is NOT a liveness verdict
        # -- the is_alive() probes below still decide -- and the return contract
        # (True = gone, False = still alive) is unchanged.
        _can_join = not _join_would_raise(
            thread, worker_label=self.worker_name, context="query-timeout-wait"
        )
        # The turn's kill switch, bound to the thread RUNNING the turn (this
        # one).  With no slice to wait (``_can_join`` False) there is no wait to
        # leave, so the stop check has nothing to preempt and the is_alive()
        # verdict below stays in charge.
        stop_event = active_stop_event()
        # Slice order is the tree idiom (the gate's prompt wait, the host port):
        # STOP first, then the budget, then one bounded join.  The slice is
        # <= 0.5 s (NOT the old 2 s step) so a stop is seen within half a second
        # instead of up to two.  Elapsed is accounted per slice, as it always was
        # here: a real ``Thread.join`` blocks for the slice it was given, so the
        # accounted budget is the same wall-clock budget the old 2 s loop spent
        # -- and a test double whose ``join`` returns at once still walks the
        # budget instead of spinning against a clock that never advances.
        _join_step = 0.5
        _join_elapsed = 0.0
        while _can_join and _join_elapsed < _join_budget:
            if stop_event is not None and stop_event.is_set():
                logger.info(
                    "Leaving the worker-exit wait for '%s' — the turn was "
                    "stopped; the daemon thread is left to terminate on its own",
                    self.worker_name,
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
                self.worker_name, _join_elapsed, _join_budget,
            )
        if thread.is_alive():
            logger.warning(
                "Worker '%s' did not stop within %ds budget after query "
                "timeout; returning envelope with thread still running "
                "(daemon thread)",
                self.worker_name, _join_budget,
            )
            return False
        return True

    def _action_query(self, workers: list) -> dict:
        """Query a worker and wait for a response (synchronous, blocking)."""
        try:
            thread, _sid, iid = _resolve_worker_thread(
                self.worker_name,
                instance_id=self.instance_id,
                session_id=self.session_id or _NO_SESSION_KEY,
            )
        except _WorkerAmbiguityError as exc:
            return {
                "error": str(exc),
                "worker_name": self.worker_name,
            }

        # "Can this query reach a body?" -- NOT "is the supervisor's run() loop
        # running?" (worker_is_dispatchable): in process mode the loop is
        # deliberately never started, so the bare is_alive() test answered every
        # query with "no longer alive" while the child was healthy and idle.
        if not worker_is_dispatchable(thread):
            return {
                "error": f"Worker '{self.worker_name}' is no longer alive "
                          f"(status: {thread.status}).",
                "status": thread.status,
                "error_detail": thread.error,
            }

        if not self.worker_query:
            return {
                "error": "worker_query is required for action 'query'",
            }

        # A follow-up carries its context INSIDE the query string: one code
        # path then serves the direct, detached-queue and paused-resume
        # deliveries alike.  No context -> delivered_query IS worker_query.
        delivered_query, context_note = self._compose_followup_query()

        # ONE CLOCK: the budget the asynchronous branch below must carry into the
        # runtime frame (and the synchronous branch's wait, computed once here so
        # both deliveries use the same number).
        wait = _worker_query_wait_timeout(
            getattr(thread, "_timeout_seconds", None),
            fallback=DEFAULT_REQUEST_SECONDS,
        )

        # OPERATOR PAUSE IS NOT A STATUS. ``thread.pause()`` sets the park event
        # and ``_manual_only_pause`` *immediately*, but the thread's run loop
        # only writes ``status = "paused"`` when it next reaches its safe
        # boundary -- possibly one model turn later. Testing the latch inside the
        # ``status == "paused"`` branch below therefore left a window in which
        # the operator's pause was invisible: the query was DELIVERED, the
        # implicit unpause cleared the latch, and the pause "did nothing". The
        # latch is tested here, on its own, ABOVE every status branch, so it
        # refuses delivery whatever ``status`` currently says.
        if getattr(thread, "_manual_only_pause", False):
            paused_envelope = {
                "status": "paused",
                "message": "Worker is manually paused",
                "worker_name": self.worker_name,
                "session_id": self.session_id or "",
            }
            if self.context is not None:
                # The query was NOT sent, so the context was not delivered
                # either -- say so instead of dropping it silently.
                paused_envelope["context_note"] = (
                    "context was NOT delivered: the worker is manually paused "
                    "and the query was not sent. Re-send it with the query "
                    "once the worker is resumed."
                )
            return paused_envelope

        # PHASE 2.1b: a submission against a DETACHED worker is QUEUED and
        # returns immediately -- it does NOT resume the worker. Resuming is
        # operator-initiated only (docs/design-worker-lifecycle.md, "Queries
        # submitted while the worker is detached"), so the caller keeps the
        # submit_query contract and gets its job_id back at enqueue time. Only
        # the paused branch below stays a resume.
        if thread.status == "detached":
            job_id = uuid.uuid4().hex
            try:
                # Runtime-mode aware (enqueue_query_to_worker): in process mode
                # the thread's queues have NO consumer, so this submission must
                # become a runtime frame or it silently never runs. The reporter
                # closes the job record when the child answers -- its WORKER_*
                # events stay in the child's interpreter.
                enqueue_query_to_worker(
                    thread,
                    job_id,
                    delivered_query,
                    timeout=wait,
                    on_result=_job_registry_reporter(
                        job_id,
                        worker_name=self.worker_name,
                        session_id=self.session_id or "",
                        instance_id=self.instance_id,
                    ),
                )
            except WorkerQueryTransportMissing as exc:
                # Nothing was queued, so no body will ever run this job. Say
                # that instead of handing back a job_id that can only expire.
                return {
                    "error": f"{type(exc).__name__}: {exc}",
                    "note": "The query was NOT queued: the worker is stamped for a "
                            "non-thread runtime mode but has no usable runtime "
                            "handle. This is a supervisor bug, not a worker "
                            "failure. Re-spawn the worker before submitting again.",
                    "worker_name": self.worker_name,
                    "instance_id": iid,
                    "status": thread.status,
                }
            except Exception as exc:
                return {
                    "error": f"Failed to enqueue query: {exc}",
                    "worker_name": self.worker_name,
                }
            registry = _get_worker_job_registry()
            if registry is not None:
                try:
                    registry.register(
                        job_id,
                        self.worker_name,
                        self.session_id or "",
                        instance_id=iid,
                    )
                except Exception:
                    # All-or-nothing: a query is accepted only when it is BOTH
                    # queued and registered. Swallowing a registration failure
                    # would hand back a job_id no later job_status / audit /
                    # resume path can resolve, so roll the queue entry back and
                    # let the failure surface (Worker.execute turns it into a
                    # JSON error envelope; nothing success-shaped is returned).
                    try:
                        withdraw = getattr(thread, "withdraw_queued_query", None)
                        if callable(withdraw):
                            withdraw(job_id)
                        else:  # pragma: no cover - duck-typed thread doubles
                            discard = getattr(thread, "_discard_pending_job", None)
                            if callable(discard):
                                discard(job_id)
                    except Exception:
                        pass
                    raise
            detached_envelope = {
                "worker_name": self.worker_name,
                "instance_id": iid,
                "instance_label": _WorkerRegistry.instance_label(self.worker_name, iid),
                "job_id": job_id,
                "status": "submitted",
                "note": "Worker is detached: the query was queued (strict FIFO) and "
                        "runs only once an operator resumes the worker. Poll with "
                        "action='job_status' / action='join'.",
            }
            if context_note is not None:
                detached_envelope["context_note"] = context_note
            return detached_envelope
        if thread.status == "paused":
            # A paused worker must never be queried destructively (BUG 3):
            # the old behavior blocked up to 300s, then stopped the worker
            # and reclaimed its containers. Manual-only pauses were already
            # rejected ABOVE (the latch is not a status, so it cannot be
            # tested here); a NORMAL pause is auto-resumed and the query
            # proceeds normally below.
            try:
                _resume_outcome = thread.resume()
            except Exception as exc:
                _resume_outcome = False
                logger.warning(
                    "Query: worker '%s' raised on resume: %s", self.worker_name, exc
                )
            if _resume_outcome is False or _stop_already_pending(thread):
                # A stop is already in flight: this thread is dead. Blocking in
                # send_query() below would wait out the full query timeout and
                # still return nothing useful, so refuse up front.
                return {
                    "error": (
                        f"Worker '{self.worker_name}' has a stop in flight "
                        f"(status: {getattr(thread, 'status', None)}) and "
                        "refused to resume; the query was not sent."
                    ),
                    "status": getattr(thread, "status", None),
                    "worker_name": self.worker_name,
                    "instance_id": iid,
                }

        # ONE CLOCK: record the budget this hop actually uses (the thread's
        # dispatch-time budget, or a per-call request) for the envelope.
        self._dispatch_budget = budget_for_thread(
            thread,
            requested=self.timeout_seconds,
            default=DEFAULT_REQUEST_SECONDS,
            source="worker_thread.query",
        )
        # ``wait`` was computed above (the async branch carries it too).
        if wait != DEFAULT_REQUEST_SECONDS:
            logger.info(
                "query wait %.0fs (effective timeout %.0fs + grace); "
                "no cap applied -- bounded only by the declared ceiling",
                wait,
                wait - QUERY_WAIT_GRACE_SECONDS,
            )
        # RECORDABLE DISPATCH: open the job record BEFORE the blocking delivery.
        # A synchronous query holds this tool thread for its whole budget, so
        # registering afterwards made the job invisible for exactly the window
        # in which a caller most wants to see it (a second tool call asking
        # "what is this worker doing?") -- job_status reported nothing, and a
        # timeout left no trace at all. The record is closed below on EVERY
        # exit path (completed / timeout / error), so it never stays
        # "submitted".
        sync_job_id = uuid.uuid4().hex
        registry = _get_worker_job_registry()
        try:
            if registry is not None:
                registry.register(
                    sync_job_id,
                    self.worker_name,
                    self.session_id or "",
                    instance_id=iid,
                )
        except Exception as exc:  # noqa: BLE001 - registration is best-effort
            # The query still runs: a registry fault must not turn a healthy
            # dispatch into an error. Only the record is lost, so drop the
            # registry reference and let the close helper no-op.
            logger.warning(
                "could not register synchronous query job for '%s': %s: %s",
                self.worker_name,
                type(exc).__name__,
                exc,
            )
            registry = None
        try:
            # Block until the worker responds. Runtime-mode aware: in process
            # mode the body is a child interpreter, so this must go through the
            # runtime handle -- the thread's queues have no consumer there and a
            # direct send_query would block for the full budget and then report
            # a healthy worker as dead.
            response = deliver_query_to_worker(
                thread, delivered_query, timeout=wait
            )
            _clear_dispatch_expiry(thread)
            elapsed = thread._last_elapsed()
            # ── D4: a pause the worker REPLIED to is an INTERMEDIATE report ─────
            # The worker was parked mid-task, so its body will write nothing more
            # until an operator resumes it -- but it HAS answered, with all of
            # the output there is. Waiting for a final answer that cannot arrive
            # is dead air; handing this text over as the final answer is a lie.
            # So it is delivered at once, marked INTERMEDIATE, with the evidence
            # block beside it and an instruction to report it as such and stop.
            paused_payload = _paused_reply_payload(response)
            if paused_payload is not None:
                paused_result = _paused_reply_result(
                    paused_payload,
                    thread,
                    worker_name=self.worker_name,
                    instance_id=iid,
                    job_id=sync_job_id,
                    elapsed=elapsed,
                )
                if context_note is not None:
                    paused_result["context_note"] = context_note
                # Terminal, and never "completed": a parked worker's report is
                # not a finished query, and no record may say it is.
                _close_sync_dispatch_job(
                    registry,
                    sync_job_id,
                    "paused",
                    paused_result,
                    worker_name=self.worker_name,
                    session_id=self.session_id or "",
                    instance_id=iid,
                )
                return paused_result
            result = {
                "worker_name": self.worker_name,
                "instance_id": iid,
                "instance_label": _WorkerRegistry.instance_label(self.worker_name, iid),
                "job_id": sync_job_id,
                "response": response,
                "elapsed_seconds": round(elapsed, 1) if elapsed is not None else None,
            }
            if thread._last_reasoning is not None:
                result["reasoning"] = thread._last_reasoning
            if context_note is not None:
                result["context_note"] = context_note
            # The reply IS this job's terminal state: close the record with the
            # same envelope the caller is handed back. A reply that says its
            # WAIT was interrupted is NOT a completed query -- record what the
            # reply itself claims, and let the close helper mark it.
            _close_sync_dispatch_job(
                registry,
                sync_job_id,
                _reply_terminal_status(result.get("response")) or "completed",
                result,
                worker_name=self.worker_name,
                session_id=self.session_id or "",
                instance_id=iid,
            )
            return result
        except worker_query_paused_type() as exc:
            # A pause landed while this query was in flight, so the query was
            # ABANDONED -- not completed and not timed out. Two things follow, and
            # both are the point of this handler existing at all:
            #
            # * nothing may be reported as its answer: an envelope that carried a
            #   response here would tell the caller a paused worker's half-finished
            #   turn had succeeded;
            # * the worker must NOT be killed, which is exactly what the timeout
            #   handler below does. A pause means "stop working", not "stop
            #   existing": the body is parked with its containers and status
            #   intact, waiting for the resume that releases it.
            #
            # This handler is for the pause the worker did NOT answer: no reply
            # arrived, or the wait was abandoned before one did. A pause the
            # worker REPLIED to carries the parked child's text, and that one is
            # handled ABOVE (D4) -- so a report that exists is never thrown away
            # here in favour of a bare verdict.
            _close_sync_dispatch_job(
                registry,
                sync_job_id,
                "paused",
                {
                    "error": str(exc),
                    "status": "paused",
                    "worker_name": self.worker_name,
                },
                worker_name=self.worker_name,
                session_id=self.session_id or "",
                instance_id=iid,
            )
            return {
                "error": f"{type(exc).__name__}: {exc}",
                "note": (
                    "The session was paused while this query was in flight, so the "
                    "query was abandoned rather than completed: no reply is "
                    "reported as its answer. The worker was NOT stopped -- it is "
                    "paused, still alive, and waiting for a resume; query it again "
                    "once the session resumes."
                ),
                "worker_name": self.worker_name,
                "job_id": sync_job_id,
                "instance_id": iid,
                "instance_label": _WorkerRegistry.instance_label(
                    self.worker_name, iid
                ),
                "status": "paused",
                # BESIDE ``status``, never inside anything answer-shaped: what
                # the abandoned query got done before the pause reached it. A
                # caller that only saw "paused" could not tell a worker parked
                # before its first thought from one parked on its twelfth tool
                # call (see _partial_evidence).
                "partial": _partial_evidence(thread),
            }
        except TimeoutError as exc:
            # Cooperative stop: the query deadline elapsed with no reply. Stop
            # the worker thread so its run() loop drains, its terminal path
            # runs, and its containers are reclaimed. Never Thread.kill — the
            # thread always terminates via its own run() teardown (which calls
            # _cleanup_worker_containers).
            # PHASE 2.1a: this path must TERMINATE — stop() only detaches now
            # (it would leave the thread parked, alive and un-drained), so the
            # query timeout calls kill(). Still not Thread.kill (the OS verb):
            # the thread exits via its own run() teardown. Best-effort: if it
            # raises, run() teardown remains authoritative.
            # Close the job FIRST: everything below (kill, container reclaim,
            # the bounded exit wait) can take its own sweet time, and a record
            # still saying "submitted" during that window says the wrong thing
            # about a query that already failed.
            _close_sync_dispatch_job(
                registry,
                sync_job_id,
                "timeout",
                {
                    "error": str(exc),
                    "status": "timeout",
                    "worker_name": self.worker_name,
                },
                worker_name=self.worker_name,
                session_id=self.session_id or "",
                instance_id=iid,
            )
            _record_dispatch_expiry(
                thread,
                query_id=getattr(thread, "_current_query_id", None),
                action="query",
                stage="query_timeout",
            )
            # ── D1: a PAUSED worker is not a hung worker ──────────────────────
            # A parked worker will not answer until it is resumed, so the
            # deadline elapsing says nothing about its health. Killing it would
            # destroy exactly the state the operator asked for (the park, the
            # manual-only latch, the reading-mode restriction) and would report
            # a deliberate pause as a cooperative stop. The dispatch is
            # ABANDONED instead: the job is already closed as 'timeout' above,
            # containers keep running, and the worker stays parked and alive.
            # Both tests below are deliberately STRICT.  A bare duck-typed /
            # MagicMock stand-in answers every attribute, and the loose forms
            # misfire on it: ``getattr(mock, "_pause_event")`` is a truthy mock
            # (so a mock thread looked parked) and ``mock_status in
            # ("paused", "pausing")`` is TRUE, because the tuple comparison
            # falls through to ``MagicMock.__eq__``, whose result is truthy.
            # So: only a REAL Event-like object may answer ``is_set() is True``,
            # and only a real STRING status may name a pause.
            _pause_level = getattr(thread, "_pause_event", None)
            _pause_is_set = getattr(_pause_level, "is_set", None)
            _paused = callable(_pause_is_set) and _pause_is_set() is True
            _status = getattr(thread, "status", None)
            if _paused or (
                isinstance(_status, str) and _status in ("paused", "pausing")
            ):
                logger.warning(
                    "Worker '%s' did not reply within the query timeout because it "
                    "is paused (status=%s); abandoning the dispatch instead of "
                    "stopping the worker",
                    self.worker_name,
                    thread.status,
                )
                return {
                    "error": str(exc),
                    "status": thread.status,
                    "worker_name": self.worker_name,
                    "job_id": sync_job_id,
                    "dispatch": "abandoned",
                    "note": (
                        "Worker did not reply in time because it is PAUSED. The "
                        "dispatch was ABANDONED, not stopped: the worker is still "
                        "alive and still parked and its containers were not "
                        "reclaimed. Resume it to run work again; this query will "
                        "never be answered."
                    ),
                }
            try:
                thread.kill()
            except Exception:
                pass
            # Synchronous reclaim: the worker may be stuck inside a DockerCodeRunner
            # call, so run()'s finally (the safety net) may not run until that call
            # returns. Reclaim worker-owned containers NOW from the timeout path.
            # If the worker is mid-tool-call using the container, the stop/remove
            # will make that call fail and return — acceptable. No join() here; no
            # Thread.kill; never touches resource containers.
            try:
                thread._cleanup_worker_containers()
            except Exception:
                pass
            # ── Stop guarantee: bounded wait for actual thread exit ──
            # The sync call must not return while the worker thread is still
            # alive (it may be stuck inside a DockerCodeRunner call): the
            # caller would observe a terminal envelope while the thread is
            # still in flight. join() in retry steps (same pattern as
            # _action_stop), bounded by max(30, timeout_seconds). Never
            # Thread.kill — if the budget elapses the daemon thread is left to
            # terminate on its own and the envelope reports the degraded
            # outcome.
            clean_exit = self._wait_for_worker_exit(thread)
            stopped_note = (
                "Worker did not respond in time and was stopped cooperatively "
                "(its containers were reclaimed). Re-spawn the worker before "
                "querying it again."
            )
            degraded_note = (
                "Worker did not respond in time and was stopped cooperatively, "
                "but it did not exit within the stop budget and may still be "
                "terminating in the background. Re-spawn the worker before "
                "querying it again."
            )
            if not clean_exit:
                logger.warning(
                    "Worker '%s' still alive after query-timeout stop budget; "
                    "returning envelope with thread running",
                    self.worker_name,
                )
            # Heartbeat classification now only shapes the message content —
            # both branches terminate the worker, because a timed-out query is
            # final (the worker was stopped and its containers reclaimed).
            if thread.last_heartbeat:
                try:
                    hb_dt = datetime.fromisoformat(thread.last_heartbeat)
                    age_seconds = (datetime.now(timezone.utc) - hb_dt).total_seconds()
                    if age_seconds > 600.0:  # 2× the 300s query timeout
                        _publish_global_worker_event(EventType.WORKER_TIMEOUT, {
                            "session_id": self.session_id or "",
                            "worker_name": self.worker_name,
                            "status": thread.status,
                            "reason": "hung",
                            "last_heartbeat": thread.last_heartbeat,
                            "heartbeat_age_s": round(age_seconds, 1),
                            "current_context_tokens": thread.get_current_context_tokens(),
                            "max_context_tokens": thread.max_context_tokens,
                            **({"query_id": getattr(thread, "_current_query_id", None)}
                               if getattr(thread, "_current_query_id", None) is not None else {}),
                        })
                        return {
                            "error": f"Worker appears hung (last heartbeat: {thread.last_heartbeat}, {age_seconds:.0f}s ago)",
                            "worker_name": self.worker_name,
                            "job_id": sync_job_id,
                            "status": thread.status,
                            "current_task": thread.current_task,
                            "note": degraded_note if not clean_exit else stopped_note,
                        }
                except (ValueError, TypeError):
                    pass  # Malformed heartbeat — fall through to generic timeout
            return {
                "error": str(exc),
                "note": degraded_note if not clean_exit else stopped_note,
                "worker_name": self.worker_name,
                "job_id": sync_job_id,
                "status": thread.status,
            }
        except RuntimeError as exc:
            # Transport failure, NOT a worker failure -- and therefore the one
            # failure mode this method must never answer with the timeout
            # path's kill/reclaim reflex. A WorkerQueryTransportMissing means
            # the worker is stamped with a non-thread runtime mode but has no
            # usable handle (a supervisor bug: nothing can ever reach the
            # body), and a WorkerRuntimeLost means the child runtime went away
            # underneath the handle. In both cases there is no live body left
            # to stop, and calling kill() here would destroy the evidence of
            # the real fault while reporting the wrong cause to the caller.
            # The registry entry is deliberately left intact so the caller can
            # re-spawn explicitly.
            transport_missing = isinstance(exc, WorkerQueryTransportMissing)
            logger.error(
                "query delivery to worker '%s' failed (%s): %s: %s",
                self.worker_name,
                "no transport" if transport_missing else "runtime error",
                type(exc).__name__,
                exc,
            )
            # The delivery never happened, so the record must not keep claiming
            # the query is in flight: close it as an error, with the same
            # message the caller is about to receive.
            _close_sync_dispatch_job(
                registry,
                sync_job_id,
                "error",
                {
                    "error": f"{type(exc).__name__}: {exc}",
                    "status": "error",
                    "worker_name": self.worker_name,
                },
                worker_name=self.worker_name,
                session_id=self.session_id or "",
                instance_id=iid,
            )
            if transport_missing:
                note = (
                    "The query could not be delivered: the worker is stamped "
                    "for a non-thread runtime mode but has no usable runtime "
                    "handle. This is a supervisor bug, not a worker failure. "
                    "The worker was not restarted; re-spawn it before "
                    "querying again."
                )
            else:
                note = (
                    "The query could not be delivered to the worker's "
                    "runtime and no reply was produced. The worker was not "
                    "restarted; re-spawn it before querying again."
                )
            return {
                "error": f"{type(exc).__name__}: {exc}",
                "note": note,
                "worker_name": self.worker_name,
                "job_id": sync_job_id,
                "instance_id": iid,
                "instance_label": _WorkerRegistry.instance_label(
                    self.worker_name, iid
                ),
                "status": thread.status,
            }
        except Exception as exc:
            # Anything else the transport raises leaves the record exactly the
            # same way the two handlers above would: a job that stays
            # "submitted" forever is a phantom the caller can never resolve.
            # Re-raised unchanged -- this clause records, it does not handle.
            _close_sync_dispatch_job(
                registry,
                sync_job_id,
                "error",
                {
                    "error": f"{type(exc).__name__}: {exc}",
                    "status": "error",
                    "worker_name": self.worker_name,
                },
                worker_name=self.worker_name,
                session_id=self.session_id or "",
                instance_id=iid,
            )
            raise

    def _action_submit_query(self, workers: list) -> dict:
        """Submit a query without blocking (Phase 2B).

        Enqueues a (job_id, query, None) tuple: replies are NOT routed to a
        private queue, so they land on the shared _output_queue and are drained
        as stale by any later synchronous send_query call. Returns immediately
        with a job handle; progress/completion arrive via WORKER_* events and
        the job registry.
        """
        session_key = self.session_id or _NO_SESSION_KEY
        try:
            thread, _sid, iid = _resolve_worker_thread(
                self.worker_name,
                instance_id=self.instance_id,
                session_id=session_key,
            )
        except _WorkerAmbiguityError as exc:
            return {"error": str(exc), "worker_name": self.worker_name}
        # Same mode-aware gate as action='query': a process-mode worker has no
        # supervisor run() loop, so is_alive() is not a death test there.
        if not worker_is_dispatchable(thread):
            return {
                "error": f"Worker '{self.worker_name}' is no longer alive (status: {thread.status}).",
                "status": thread.status,
                "error_detail": thread.error,
            }
        if not self.worker_query:
            return {"error": "worker_query is required for action 'submit_query'"}
        # Same single-string composition as action='query': the queued item is
        # what the worker later reads, so the context must ride inside it.
        delivered_query, context_note = self._compose_followup_query()
        job_id = uuid.uuid4().hex
        wait = _worker_query_wait_timeout(
            getattr(thread, "_timeout_seconds", None),
            fallback=DEFAULT_REQUEST_SECONDS,
        )
        try:
            # PHASE 2.1b: append through the bookkept FIFO appender. This only
            # ever appends (a busy worker's later submissions queue behind the
            # running turn; a detached worker stays parked and burns nothing).
            # Runtime-mode aware: in process mode that appender has no consumer,
            # so the submission becomes a runtime frame instead and the reporter
            # closes the job record when the child answers.
            enqueue_query_to_worker(
                thread,
                job_id,
                delivered_query,
                timeout=wait,
                on_result=_job_registry_reporter(
                    job_id,
                    worker_name=self.worker_name,
                    session_id=self.session_id or "",
                    instance_id=self.instance_id,
                ),
            )
        except WorkerQueryTransportMissing as exc:
            return {
                "error": f"{type(exc).__name__}: {exc}",
                "note": "The query was NOT submitted: the worker is stamped for a "
                        "non-thread runtime mode but has no usable runtime "
                        "handle. This is a supervisor bug, not a worker failure. "
                        "Re-spawn the worker before submitting again.",
                "worker_name": self.worker_name,
                "instance_id": iid,
                "status": thread.status,
            }
        except Exception as exc:
            return {"error": f"Failed to enqueue query: {exc}", "worker_name": self.worker_name}
        registry = _get_worker_job_registry()
        if registry is not None:
            try:
                registry.register(
                    job_id,
                    self.worker_name,
                    self.session_id or "",
                    instance_id=iid,
                )
            except Exception:
                # All-or-nothing, same contract as the detached ``query`` path:
                # a submission is accepted only when it is BOTH queued and
                # registered. Withdraw the queue entry and re-raise so
                # Worker.execute surfaces the failure instead of returning a
                # job_id the registry never stored (which the queue would then
                # run with no id the job_status / audit / resume path resolves).
                try:
                    withdraw = getattr(thread, "withdraw_queued_query", None)
                    if callable(withdraw):
                        withdraw(job_id)
                    else:  # pragma: no cover - duck-typed thread doubles
                        discard = getattr(thread, "_discard_pending_job", None)
                        if callable(discard):
                            discard(job_id)
                except Exception:
                    pass
                raise
        submitted_envelope = {
            "worker_name": self.worker_name,
            "instance_id": iid,
            "instance_label": _WorkerRegistry.instance_label(self.worker_name, iid),
            "job_id": job_id,
            "status": "submitted",
            "note": "Query submitted (non-blocking). Progress/completion arrive via "
                    "WORKER_PARTIAL_RESULT / WORKER_COMPLETED events; poll with "
                    "action='job_status'.",
        }
        if context_note is not None:
            submitted_envelope["context_note"] = context_note
        return submitted_envelope

    def _action_job_status(self, workers: list) -> dict:
        """Read job records from the registry (non-blocking, Phase 2B).

        A record whose status is terminal ``paused`` AND whose ``result`` is
        already stored (``_paused_job_report``) exposes that report as
        ``result``, the same discrimination ``_action_join`` applies: the report
        a paused worker wrote must be retrievable here too. A paused record with
        no result yet is still winding down and exposes nothing extra.
        """
        registry = _get_worker_job_registry()
        if registry is None:
            return {"error": "Worker job registry unavailable", "worker_name": self.worker_name}
        job_id = (self.worker_query or "").strip() or None
        if job_id:
            rec = registry.job(job_id, session_id=self.session_id)
            if rec is None:
                return {"worker_name": self.worker_name, "job_id": job_id, "error": "Job not found"}
            out = {
                "worker_name": self.worker_name,
                "job_id": rec.get("job_id"),
                "status": rec.get("status"),
                "created_at": rec.get("created_at"),
                "updated_at": rec.get("updated_at"),
                "completed_at": rec.get("completed_at"),
                "has_result": rec.get("result") is not None,
                "preview": rec.get("preview", ""),
                "unread_completions": registry.completions_unread(),
            }
            paused_report = _paused_job_report(rec)
            if paused_report is not None:
                out["result"] = paused_report
            return out
        # NO INSTANCE FILTER. ``self.instance_id`` on this tool addresses the
        # WORKER INSTANCE the call talks to (a spawn generation), not a property
        # of the jobs asked about: filtering the enumeration by it silently
        # dropped every job recorded against another generation, so a caller
        # asking "what work does this worker have?" was answered with an empty
        # list instead of the truth. ``instance_id=None`` means "no filter"
        # (job_registry.jobs only filters when the argument is not None), and
        # the filters are echoed back so the answer states its own scope.
        filters = {
            "worker_name": self.worker_name or None,
            "instance_id": None,
            "session_id": self.session_id,
        }
        jobs = []
        for r in registry.jobs(**filters):
            row = {
                "job_id": r.get("job_id"),
                "status": r.get("status"),
                "created_at": r.get("created_at"),
                "updated_at": r.get("updated_at"),
                "completed_at": r.get("completed_at"),
                "has_result": r.get("result") is not None,
                "preview": r.get("preview", ""),
            }
            paused_report = _paused_job_report(r)
            if paused_report is not None:
                row["result"] = paused_report
            jobs.append(row)
        return {
            "worker_name": self.worker_name,
            "jobs": jobs,
            "count": len(jobs),
            "unread_completions": registry.completions_unread(),
            "filters": filters,
        }

    def _action_join(self, workers: list) -> dict:
        """Block until a submitted job reaches a terminal state (Phase 2B).

        Shared handler for both the ``join`` and ``wait_for_job`` actions.
        ``worker_query`` carries the job_id (same convention as ``job_status``).
        WAITS on the signal bus channel the registry publishes when a job
        reaches a terminal state (``job:<id>:done`` / ``worker:<name>:done``;
        the registry's own ``wait_for_change`` is the fallback) for a total of
        the RESOLVED
        budget -- the per-call request if given, else the budget pinned on the
        thread at spawn (default 60, bounded only by DECLARED_CEILING). The
        wait is taken one ``JOIN_POLL_SLICE_SECONDS`` slice at a time, and that
        slice only bounds how often the NON-registry wake conditions (turn
        cancel, pause, thread death, deadline) are re-checked -- it is NOT a
        poll of the store. There
        is no 300 s cap. Returns early on: job terminal state
        (completed / timeout / error / a ``paused`` record that already HOLDS the
        worker's concluded report -- carried back as ``status='paused'``, a
        ``note`` and the ``result`` itself), a partial result (status ``partial_result``
        + preview), the worker thread pausing (``status == 'paused'``) or being
        detached (``status == 'detached'``), a kill signal (stop_event set /
        status ``killed``), or thread death. Also returns early -- WITHOUT
        cancelling the job -- when the caller's turn is cancelled: the token
        bound to this tool thread is set, so the WAIT stops but the job stays
        in the registry (``status == 'interrupted'``, ``interrupted == True``).
        """
        _JOB_TERMINAL = ("completed", "timeout", "error")
        # NOTE: "paused" is deliberately NOT in the tuple above. It is terminal
        # in the registry's vocabulary (``agent.config.defaults.
        # TERMINAL_STATUSES``) but the THREAD is also ``status == "paused"`` while
        # it is still WINDING DOWN, so a pause is read as final on EVIDENCE, not
        # on status (see the ``paused_report`` check in the poll loop).
        job_id = (self.worker_query or "").strip()
        if not job_id:
            return {
                "error": "worker_query is required for action 'join' (pass the job_id)",
                "worker_name": self.worker_name,
            }
        try:
            thread, _sid, iid = _resolve_worker_thread(
                self.worker_name,
                instance_id=self.instance_id,
                session_id=self.session_id or _NO_SESSION_KEY,
            )
        except _WorkerAmbiguityError as exc:
            return {"error": str(exc), "worker_name": self.worker_name}
        registry = _get_worker_job_registry()
        if registry is None:
            return {"error": "Worker job registry unavailable", "worker_name": self.worker_name}
        rec = registry.job(job_id, session_id=self.session_id)
        if rec is None:
            return {
                "error": "Job not found",
                "job_id": job_id,
                "worker_name": self.worker_name,
            }
        # ── ONE CLOCK (defect #5): no more hardcoded 300 ───────────────
        # The wait is the RESOLVED budget for this worker (the per-call request
        # if given, else the budget resolved at dispatch), and the return value
        # below is the effective number -- a 420 s request waits 420 s.
        budget = budget_for_thread(
            thread,
            requested=self.timeout_seconds,
            default=JOIN_DEFAULT_WAIT_SECONDS,
            source="worker_thread.join",
        )
        self._dispatch_budget = budget
        if budget.clamped:
            logger.warning("wait_for_job: %s", budget.clamp_reason())
        total = int(budget.effective)
        deadline = time.monotonic() + total
        last_status = rec.get("status")
        # The BUS's pause hook -- the mid-call face of ``session:<sid>:pause``
        # (design section 5: the mid-call hook does not change; a loop that
        # owns its slicing reads the pause Event).  Resolved ONCE for this
        # thread; ``None`` when nothing bound one (direct/test use), so the
        # whole branch is inert there.
        from tools.cancellation import active_pause_event, active_stop_event

        join_pause_event = active_pause_event()
        join_stop_event = active_stop_event()

        def _interrupted_wait(reason: str) -> dict:
            """The interrupted-return envelope, shared by the STOP-first branch
            below and the poll loop's own cancel branch (``_join_cancel_check``)
            -- one construction, so the two can never drift."""
            return {
                "worker_name": self.worker_name,
                "instance_id": iid,
                "instance_label": _WorkerRegistry.instance_label(self.worker_name, iid),
                "job_id": job_id,
                "status": "interrupted",
                "interrupted": True,
                "reason": reason,
                "last_status": last_status,
                "completed_jobs": self._join_completed_jobs(registry),
                "note": (
                    "Wait interrupted; the job was NOT cancelled and remains in "
                    f"the registry (last known status: {last_status})."
                ),
            }

        # The BUS channel this join WAITS on.  The cursors are read BEFORE the
        # first record read of the loop below, so a terminal transition landing
        # between that read and the block is not lost -- its advance is still
        # ahead of these cursors.  ``job:<id>:done`` is the channel the registry
        # publishes for EVERY terminal transition (the record's worker, when it
        # has one, publishes ``worker:<name>:done`` as well); the registry's own
        # record stays the ONLY source of the result -- the payload is a
        # doorbell, never read as the answer.
        try:
            from tools.signal_bus import SIGNAL_BUS as signal_bus
        except Exception:  # pragma: no cover - defensive
            signal_bus = None
        join_channels = [f"job:{job_id}:done"]
        if self.worker_name:
            join_channels.append(f"worker:{self.worker_name}:done")
        join_cursors = {}
        if signal_bus is not None:
            try:
                join_cursors = {ch: signal_bus.cursor(ch) for ch in join_channels}
            except Exception:  # pragma: no cover - defensive
                signal_bus = None
        while True:
            rec = registry.job(job_id, session_id=self.session_id)
            status = rec.get("status") if rec is not None else None
            if status is not None:
                last_status = status
            # A paused record counts as terminal ONLY when it already HOLDS the
            # worker's conclusion (``_paused_job_report``). A paused record with
            # no result yet is a worker still winding down: it falls through to
            # the wake-up below, unchanged.
            paused_report = _paused_job_report(rec)
            if rec is not None and (status in _JOB_TERMINAL or paused_report is not None):
                out = {
                    "worker_name": self.worker_name,
                    "instance_id": iid,
                    "instance_label": _WorkerRegistry.instance_label(self.worker_name, iid),
                    "job_id": job_id,
                    "status": status,
                    "preview": rec.get("preview", ""),
                    "has_result": rec.get("result") is not None,
                    "completed_at": rec.get("completed_at"),
                }
                if rec.get("result") is not None:
                    out["result"] = rec.get("result")
                if paused_report is not None:
                    # Concluded AT the pause, not at completion: say so with the
                    # field the paused envelope already carries, so the caller
                    # cannot mistake a partial at-pause report for a final answer.
                    out["note"] = (
                        "Worker is paused and this is the report it concluded with "
                        "at the pause (not a final completion); resume to continue."
                    )
                return out
            if rec is not None and status == "partial" and rec.get("preview"):
                return {
                    "worker_name": self.worker_name,
                    "instance_id": iid,
                    "instance_label": _WorkerRegistry.instance_label(self.worker_name, iid),
                    "job_id": job_id,
                    "status": "partial_result",
                    "preview": rec.get("preview"),
                }
            # Session main-pause (UNIT C): the main agent is paused, so a
            # blocking wait is pointless — return paused promptly. Pause
            # propagates INTO join waits this way.
            if self.session_id and self.session_id in _SESSION_MAIN_PAUSED:
                # PHASE 2f (operator ruling (b)): Main is paused while waiting
                # on THIS worker, so this worker is paused too.  Scoped to the
                # join target only -- async workers the caller is not waiting
                # on are untouched (that is the ``want_all`` axis, not this
                # one).  Idempotent; see _pause_join_target.
                if _pause_join_target(thread, self.worker_name):
                    _record_proxied_join_target(self.session_id, self.worker_name, iid)
                return {
                    "worker_name": self.worker_name,
                    "instance_id": iid,
                    "instance_label": _WorkerRegistry.instance_label(self.worker_name, iid),
                    "job_id": job_id,
                    "status": "paused",
                    "note": "Session main agent is paused; job remains pending.",
                }
            # STOP-FIRST: the wait family's precedence (``signal_bus.wait``,
            # ``_wait_interrupt_reason``, ``Sleep.execute``, both infra
            # ``_interrupt_reason`` closures).  A STOP preempts everything, so
            # a join with BOTH pause and stop bound-and-set is named ``stop``
            # -- never the pause hook's ``paused``.  ONLY stop moves ahead of
            # the pause hook below; the session main-pause / pause hook /
            # turn-cancel ordering is otherwise unchanged.
            cancelled, reason = self._join_cancel_check()
            if cancelled and reason == "stop":
                return _interrupted_wait(reason)
            # The bus pause hook: a pause ENDS this wait and nothing else --
            # the job is NOT cancelled and stays in the registry (I3: pause
            # never kills).  It is the same verdict the session main-pause
            # above reports, for the per-thread face of the same signal.
            if join_pause_event is not None and join_pause_event.is_set():
                return {
                    "worker_name": self.worker_name,
                    "instance_id": iid,
                    "instance_label": _WorkerRegistry.instance_label(self.worker_name, iid),
                    "job_id": job_id,
                    "status": "paused",
                    "interrupted": True,
                    "reason": "paused",
                    "last_status": last_status,
                    "note": (
                        "Wait paused; the job was NOT cancelled and remains in "
                        f"the registry (last known status: {last_status})."
                    ),
                }
            # Worker-side wake conditions.
            if getattr(thread, "status", None) in ("paused", "detached"):
                return {
                    "worker_name": self.worker_name,
                    "instance_id": iid,
                    "instance_label": _WorkerRegistry.instance_label(self.worker_name, iid),
                    "job_id": job_id,
                    "status": "paused",
                    "note": "Worker is paused/detached; job remains pending.",
                }
            stop_event = getattr(thread, "_stop_event", None)
            if (stop_event is not None and stop_event.is_set()) or \
                    getattr(thread, "status", None) in ("killed",):
                return {
                    "worker_name": self.worker_name,
                    "instance_id": iid,
                    "instance_label": _WorkerRegistry.instance_label(self.worker_name, iid),
                    "job_id": job_id,
                    "status": "stopped",
                    "note": "Worker was killed; job did not reach a terminal state.",
                }
            if not thread.is_alive():
                return {
                    "worker_name": self.worker_name,
                    "instance_id": iid,
                    "instance_label": _WorkerRegistry.instance_label(self.worker_name, iid),
                    "job_id": job_id,
                    "status": "stopped",
                    "note": "Worker thread is no longer alive; job did not reach a terminal state.",
                }
            if time.monotonic() >= deadline:
                return {
                    "worker_name": self.worker_name,
                    "instance_id": iid,
                    "instance_label": _WorkerRegistry.instance_label(self.worker_name, iid),
                    "job_id": job_id,
                    "status": "timeout",
                    "note": f"Timed out after {total}s waiting for job; last known status: {last_status}.",
                }
            # Interruptible WAIT.  A cancel (detach()/kill()/cross-process
            # 'stop') stops the WAIT only: the job keeps running and STAYS in
            # the registry -- nothing here cancels or removes it.  With no
            # token bound (tests, direct use) this never fires, so the
            # full-timeout wait is unchanged.
            cancelled, reason = self._join_cancel_check()
            if cancelled:
                return _interrupted_wait(reason)
            # Not a sleep-poll: the WAIT is the BUS channel doorbell, so a
            # terminal transition wakes this loop at once, whatever the slice is
            # (invariant I2; pinned by ``tests/test_job_registry_wake.py``, which
            # sets the slice to 30 s and still demands the wake).  The slice only
            # bounds the re-check of the non-channel wake conditions above
            # (turn cancel, pause, thread death, deadline).
            #
            # The one place that records a terminal transition
            # (``WorkerJobRegistry._record_completion_locked``) publishes the
            # advance on ``job:<id>:done`` / ``worker:<name>:done`` (see
            # ``signal_bus.channel_scope_refusal``), so the bus is the doorbell
            # and the registry RECORD remains the only source of the result.
            # The registry's own condition variable stays as the fallback: no
            # bus, or a bus call that fails, still wakes on any registry
            # mutation rather than sleeping out the slice.
            if signal_bus is None:
                registry.wait_for_change(timeout=JOIN_POLL_SLICE_SECONDS)
                continue
            try:
                signal_bus.wait(
                    join_channels,
                    join_cursors,
                    JOIN_POLL_SLICE_SECONDS,
                    pause_event=join_pause_event,
                    stop_event=join_stop_event,
                )
            except Exception:  # pragma: no cover - defensive
                registry.wait_for_change(timeout=JOIN_POLL_SLICE_SECONDS)

    def _join_cancel_check(self) -> tuple:
        """``(cancelled, reason)`` for the join poll loop.

        PRIMARY signal: the BUS's stop hook (``session:<sid>:stop``'s mid-call
        face, ``active_stop_event()``).  Checked FIRST, the same precedence as
        ``signal_bus.wait``, ``WorkerThread._wait_interrupt_reason`` and
        ``ContainerBuildTool._build_interrupt_reason``: a STOP preempts
        everything, so it is reported as ``stop`` even when a turn cancel is
        also set.  At turn start the worker binds its OWN ``_turn_cancel`` as
        both turn cancel and stop (``_bind_stop_event(self._turn_cancel)``), so
        a join on a worker tool thread interrupted by a Stop/detach/kill is a
        STOP and must be named one -- the turn-token branch below reads the
        SAME event, and naming it ``turn_cancelled`` is what kept a Stop
        indistinguishable from a turn cancel.

        Then the thread-local turn-cancel token bound by the executing worker
        (``tools.sleep_tool.bind_turn_cancel``) -- the very token that
        interrupts ``sleep``; an UNBOUND thread (no stop binding, no turn
        token) keeps the full-timeout wait.  Last: an injected
        ``agent_config['stop_check']`` probe, mirroring
        ``Sleep._external_stop`` (normally absent: ``AgentConfig`` strips it).
        """
        try:
            from tools.cancellation import active_stop_event

            stop_token = active_stop_event()
            if stop_token is not None and stop_token.is_set():
                return True, "stop"
        except Exception:  # pragma: no cover - defensive
            pass
        from tools.sleep_tool import cancel_reason, is_interrupted
        try:
            if is_interrupted():
                return True, cancel_reason() or "turn_cancelled"
        except Exception:  # pragma: no cover - defensive
            pass
        cfg = self.agent_config or {}
        probe = cfg.get("stop_check") if isinstance(cfg, dict) else None
        if callable(probe):
            try:
                if probe():
                    return True, "stop_check"
            except Exception:  # pragma: no cover - defensive
                pass
        return False, None

    def _join_completed_jobs(self, registry) -> list:
        """Jobs of this worker/instance already terminal when a join is interrupted."""
        try:
            jobs = registry.jobs(
                worker_name=self.worker_name or None,
                instance_id=self.instance_id,
                session_id=self.session_id,
            )
        except Exception:  # pragma: no cover - defensive
            return []
        return [
            {
                "job_id": r.get("job_id"),
                "status": r.get("status"),
                "completed_at": r.get("completed_at"),
            }
            for r in jobs
            if r.get("status") in ("completed", "timeout", "error")
        ]

    def _action_pause(self, workers: list) -> dict:
        """Pause the session's main agent and/or its workers (UNIT C, v2).

        Cooperative only: workers pause at their next safe loop boundary
        (``WorkerThread.pause()`` sets the pause event; the thread flips its own
        ``status`` to ``'paused'``). No thread is killed; a paused idle worker
        stays alive until explicitly stopped or resumed.

        ``worker_query`` is a comma/space-separated mode string:
          - (empty) or ``main`` \u2192 pause the main agent only. Async workers
            keep running; ``join``/``wait_for_job`` return
            ``{"status": "paused"}`` while the main agent is paused.
          - ``all`` \u2192 also cooperatively pause every live worker of this
            session (Pause All).
          - ``manual_only`` \u2192 the workers paused by this call are marked
            manual-only: a later query will NOT auto-resume them; an OPERATOR
            must resume them (workspace UI / the HTTP resume route).  The
            agent has no resume action.
        When ``worker_name`` is set, only that worker is paused (the session
        main agent is not paused unless ``main`` is also present).
        """
        from tools.workspace.worker import _registry_lock, _worker_registry
        session_key = self.session_id or _NO_SESSION_KEY
        spec = (self.worker_query or "").strip().lower()
        tokens = {t for t in spec.replace(",", " ").split() if t}
        want_all = "all" in tokens
        want_main = (not tokens) or ("main" in tokens)
        manual_only = "manual_only" in tokens
        if self.worker_name:
            want_all = True
            want_main = False
        if want_main:
            _SESSION_MAIN_PAUSED.add(session_key)
        paused_workers = []
        with _registry_lock:
            for key, thread in list(_worker_registry.items()):
                # A None scope pauses NOTHING: the pre-conversion bare
                # ``key[0] != session_key`` skipped every key, whereas
                # ``key_matches`` reads None as "do not narrow" and would pause
                # every session's workers (the F4 breach). Fail closed.
                if session_key is None:
                    continue
                if not key_matches(
                    key, session_id=session_key, worker_name=self.worker_name
                ):
                    continue
                _key_session, key_worker_name, key_iid, _key_workspace = key_parts(key)
                if not want_all:
                    continue
                alive = bool(getattr(thread, "is_alive", lambda: True)())
                if not alive:
                    if manual_only:
                        # Stamp the latch HERE, and only here: no loop will run
                        # pause() for this thread, so this is the only chance --
                        # and with no loop there is also no poll that could
                        # consume a stale resume and clear it again.  A LIVE
                        # thread gets the latch from pause(), which publishes the
                        # "pause" command BEFORE making the latch visible.
                        try:
                            thread._manual_only_pause = True
                        except Exception:
                            pass
                    log("WARNING", "tools.worker",
                        f"pause requested for worker '{key_worker_name}' but its loop is not "
                        f"alive \u2014 operator intent recorded, loop not running")
                    continue
                try:
                    thread.pause(manual_only=manual_only)
                except Exception:
                    pass
                paused_workers.append({
                    "worker_name": key_worker_name,
                    "instance_id": key_iid,
                })
        if want_main and not want_all:
            note = "Main agent paused; async workers continue."
        elif want_all:
            note = "Main agent and session workers paused (cooperative)."
        else:
            note = "Requested worker(s) paused."
        return {
            "status": "paused",
            "session_id": self.session_id,
            "scope": "all" if want_all else "main",
            "main_agent_paused": want_main,
            "manual_only": manual_only,
            "workers_paused": paused_workers,
            "note": note,
        }

    def _action_stop(self, workers: list) -> dict:
        """DETACH a running worker and persist its context (PHASE 2.1a).

        ``stop`` never terminates anything: the worker parks with status
        ``"detached"``, its thread, containers and registry entry all survive.
        Only an OPERATOR revives it (UI resume / HTTP resume route); a query
        submitted while it is detached is QUEUED in strict FIFO order and runs
        after that resume — it is never itself a resume.  Termination is
        operator-only as well (the UI kill route); this tool offers the agent
        neither ``kill`` nor ``resume``.

        ``keep_running=True`` asks for the SAME parked end state WITHOUT
        cancelling the turn in flight ("Call Back"): the worker keeps working,
        parks itself the moment its current turn concludes, and its result is
        written to ``.thoughtmachine/exchange/<job_id>.md``.  The envelope then
        says the worker is still RUNNING, because it is -- nothing is detached
        yet.

        First tries the current session; if not found, falls back to a
        same-session sweep for any remaining instances of the name.  A live
        worker of the same name owned by ANOTHER session is never detached:
        session scoping is what makes stop workspace-safe.
        """
        session_key = self.session_id or _NO_SESSION_KEY
        try:
            thread, sid, iid = _resolve_worker_thread(
                self.worker_name,
                instance_id=self.instance_id,
                session_id=session_key,
            )
        except _WorkerAmbiguityError as exc:
            msg = str(exc)
            all_instances = []
            if self.instance_id is None and "is not running" in msg:
                # ── Not found in current session → sweep THIS session only ──
                # Never sweep the whole registry: a worker of the same name
                # owned by another session (and therefore another workspace)
                # is not this caller's property and must survive untouched.
                all_instances = self._find_all_worker_threads(
                    self.worker_name, session_id=self.session_id or None
                )
            if "ambiguous" in msg:
                return {
                    "error": msg,
                    "worker_name": self.worker_name,
                }
            if not all_instances:
                entry = self._find_worker(workers, self.worker_name)
                if entry:
                    return {
                        "worker_name": self.worker_name,
                        "status": "detached",
                        "message": f"Worker '{self.worker_name}' was not running.",
                    }
                return {
                    "error": f"Worker '{self.worker_name}' not found",
                }

            # Found in this session (non-live leftovers) — detach them all.
            detached_info = []
            for sid, t in all_instances:
                worker_label = f"{self.worker_name} (session={sid})"
                logger.info("Same-session stop: detaching worker '%s'", worker_label)
                try:
                    if self.keep_running:
                        # "Call Back": park when the turn concludes, do not
                        # cancel it (see request_park_after_turn()).
                        if not t.request_park_after_turn():
                            detached_info.append({
                                "session_id": sid,
                                "status": t.status,
                                "message": "killed; not parked",
                            })
                            continue
                    else:
                        t.stop()
                except Exception as exc:
                    logger.exception("Error detaching worker '%s'", worker_label)
                    detached_info.append({"session_id": sid, "error": str(exc)})
                    continue
                # A DETACH reclaims nothing: no join, no container cleanup and
                # no registry pop — the thread is parked, not terminated.
                if t._worker_ctx is not None:
                    t._worker_ctx.compact_after_summary()
                t._save_context()
                t._write_status_file()
                detached_info.append({"session_id": sid, "status": t.status})

            if self.keep_running:
                # "Call Back" over the sweep: every instance above was only ASKED
                # to park after its turn, so the envelope must NOT claim they are
                # detached already -- and it must not claim a park it never got.
                # In this mode an entry is a BOOKED park only when it took the
                # bookkeeping tail below; a refusal carries "message" and a
                # failure carries "error", so those two keys are exactly the
                # not-parked markers.  "detached_instances" keeps one entry per
                # instance either way: the envelope shrinks its CLAIM, not the
                # record.
                not_parked = [
                    info
                    for info in detached_info
                    if "error" in info or "message" in info
                ]
                parked = len(detached_info) - len(not_parked)
                if not parked:
                    # Nothing is coming back: do not report a running worker and
                    # do not ask the agent to wait for a call back that will
                    # never arrive.
                    return {
                        "worker_name": self.worker_name,
                        "status": "stopped",
                        "park_after_turn": False,
                        "not_parked": len(not_parked),
                        "message": (
                            f"0 of {len(detached_info)} instance(s) of worker "
                            f"'{self.worker_name}' could be parked; none of them "
                            f"keep running."
                        ),
                        "detached_instances": detached_info,
                    }
                message = (
                    f"{parked} instance(s) of worker '{self.worker_name}' keep "
                    f"running and will park when their current turn concludes."
                )
                if not_parked:
                    message += (
                        f" {len(not_parked)} instance(s) could NOT be parked and "
                        f"will never call back (see detached_instances)."
                    )
                return {
                    "worker_name": self.worker_name,
                    "status": "running",
                    "park_after_turn": True,
                    "not_parked": len(not_parked),
                    "message": message,
                    "detached_instances": detached_info,
                }

            return {
                "worker_name": self.worker_name,
                "status": "detached",
                "message": (
                    f"Detached {len(detached_info)} instance(s) of worker "
                    f"'{self.worker_name}' in this session."
                ),
                "detached_instances": detached_info,
            }

        # ── Found in current session ──
        if not thread.is_alive():
            return {
                "worker_name": self.worker_name,
                "status": thread.status,
                "message": f"Worker '{self.worker_name}' was not running.",
            }

        if self.keep_running:
            # "Call Back" / keep running: the END STATE is the same park, but it
            # is DEFERRED to the conclusion of the turn in flight instead of
            # cancelling it (detach() sets _turn_cancel; this does not).
            if not thread.request_park_after_turn():
                return {
                    "worker_name": self.worker_name,
                    "status": thread.status,
                    "park_after_turn": False,
                    "message": (
                        f"Worker '{self.worker_name}' cannot be parked after its "
                        f"turn: it has been killed (status '{thread.status}')."
                    ),
                }
            thread._write_status_file()
            return {
                "worker_name": self.worker_name,
                "status": thread.status,
                "park_after_turn": True,
                "message": (
                    f"Worker '{self.worker_name}' keeps running: it parks "
                    f"('detached') the moment its current turn concludes, and its "
                    f"result is written to "
                    f".thoughtmachine/exchange/<job_id>.md."
                ),
            }

        thread.stop()
        if thread._worker_ctx is not None:
            thread._worker_ctx.compact_after_summary()
        thread._save_context()
        thread._write_status_file()
        return {
            "worker_name": self.worker_name,
            "status": "detached",
            "message": f"Worker '{self.worker_name}' detached successfully.",
        }

    def _action_reset(self, workers: list) -> dict:
        """Stop a worker, DROP its persisted context, and free its spawn slot.

        Mirrors ``_action_stop`` resolution (current session first, then a
        same-session fallback — another session's worker is never touched),
        but instead of persisting the final context
        the worker's state files (context.json / status.json / command.json)
        are DELETED so the next spawn starts completely fresh.  Other
        workers and resource containers are never touched.
        """

        from tools.workspace.worker import _registry_lock, _worker_registry
        def _drop_persisted_files(t: Any) -> None:
            wdir = getattr(t, "_worker_dir", None)
            if wdir is None:
                return
            # S7b-3: the inflight journal goes too.  A reset's promise is that
            # the next spawn starts COMPLETELY fresh, and a surviving record --
            # whatever its status -- would either owe a successor a replay or
            # hold a new turn's write up as a foreign leftover.  ``unlink``
            # never parses the file, so a corrupt journal is dropped by this
            # same entry without a decode step that could raise.
            for fname in (
                "context.json",
                "status.json",
                "command.json",
                INFLIGHT_FILENAME,
            ):
                try:
                    (wdir / fname).unlink(missing_ok=True)
                except OSError:
                    pass

        def _reset_one(t: Any, sid: str) -> dict:
            try:
                # TRAP T1: reset must TERMINATE (kill), never detach — a
                # detached thread's run() finally-block would re-save the
                # context we are about to drop from disk.
                # S7b-3: the kill is DELIBERATE, so it opts into the journal --
                # the record is cancelled (and the job stopped) before the
                # files below are dropped, so a successor can never adopt a
                # turn this reset ended by hand.  ``_drop_persisted_files``
                # then unlinks the record: a reset leaves nothing behind at
                # all.
                t.kill(journal_reason=_JOURNAL_RESET_REASON)
                # Robust join with retry (same pattern as the force-respawn
                # termination path): the worker may be blocked inside a slow
                # LLM call.
                _budget = max(30, t._timeout_seconds)
                # Never join a Thread that was never started (process runtime
                # mode never starts it): join() would raise and turn a reset into
                # an error result.  A skip says nothing about liveness -- the
                # is_alive() probe below still decides.
                _can_join = not _join_would_raise(
                    t, worker_label=self.worker_name, context="reset"
                )
                _elapsed = 0.0
                while _can_join and _elapsed < _budget:
                    t.join(timeout=2.0)
                    _elapsed += 2.0
                    if not t.is_alive():
                        break
                if t.is_alive():
                    logger.warning(
                        "Reset: worker '%s' did not stop within %ds budget; "
                        "dropping its context anyway.",
                        self.worker_name, _budget,
                    )
            except Exception as exc:
                logger.exception("Error stopping worker '%s' during reset", self.worker_name)
                return {"session_id": sid, "error": str(exc)}
            finally:
                t._cleanup_worker_containers()
                _reset_handle_keys = []
                with _registry_lock:
                    for key, existing_t in list(_worker_registry.items()):
                        # ``sid is not None`` reproduces the bare
                        # ``key[0] == sid`` comparison: a None scope matches
                        # NOTHING, while key_matches would widen to every session.
                        if (
                            sid is not None
                            and key_matches(
                                key,
                                session_id=sid,
                                worker_name=self.worker_name,
                            )
                            and existing_t is t
                        ):
                            _worker_registry.pop(key, None)
                            _reset_handle_keys.append(key)
                # S7a-3: the reset just killed this incarnation, so its handle
                # goes with the registry entry -- fenced with its own epoch, out
                # side the registry lock.
                _unregister_runtime_handles(
                    _reset_handle_keys, epoch=getattr(t, "_generation", None)
                )
                # Delete AFTER the join completes so the thread's run()
                # finally-block (which re-saves the context) cannot resurrect it.
                _drop_persisted_files(t)
            return {"session_id": sid, "status": "reset"}

        session_key = self.session_id or _NO_SESSION_KEY
        try:
            thread, sid, iid = _resolve_worker_thread(
                self.worker_name,
                instance_id=self.instance_id,
                session_id=session_key,
            )
        except _WorkerAmbiguityError as exc:
            msg = str(exc)
            all_instances = []
            if self.instance_id is None and "is not running" in msg:
                # Not found in current session → sweep THIS session only.
                # Never sweep the whole registry: a worker of the same name
                # owned by another session (and therefore another workspace)
                # is not this caller's property and must survive untouched.
                # ``self.session_id or None`` keeps the historical unscoped
                # lookup for a falsy session_id.
                all_instances = self._find_all_worker_threads(
                    self.worker_name, session_id=self.session_id or None
                )
            if "ambiguous" in msg:
                return {
                    "error": msg,
                    "worker_name": self.worker_name,
                }
            if not all_instances:
                entry = self._find_worker(workers, self.worker_name)
                if entry:
                    return {
                        "worker_name": self.worker_name,
                        "status": "reset",
                        "message": (
                            f"Worker '{self.worker_name}' was not running; "
                            "nothing to reset."
                        ),
                        "freed_slot": False,
                    }
                return {
                    "error": f"Worker '{self.worker_name}' not found",
                }

            # Found in this session (non-live leftovers) — reset all of them.
            reset_info = []
            for sid, t in all_instances:
                logger.info("Same-session reset: resetting worker '%s'", self.worker_name)
                info = _reset_one(t, sid)
                if info not in reset_info:
                    reset_info.append(info)
            return {
                "worker_name": self.worker_name,
                "status": "reset",
                "message": (
                    f"Reset {len(reset_info)} instance(s) of worker "
                    f"'{self.worker_name}' in this session."
                ),
                "reset_instances": reset_info,
                "freed_slot": True,
            }

        # ── Found in current session ──
        if not thread.is_alive():
            _reset_dropped_keys = []
            with _registry_lock:
                _reset_key = make_key(
                    sid, self.worker_name, iid, workspace_id=thread.workspace_id
                )
                if _worker_registry.get(_reset_key) is thread:
                    _worker_registry.pop(_reset_key, None)
                    _reset_dropped_keys.append(_reset_key)
            # S7a-3: same identity guard for the handle store -- only the
            # incarnation that was actually still registered loses its handle,
            # and the removal is fenced with that incarnation's epoch.
            _unregister_runtime_handles(
                _reset_dropped_keys, epoch=getattr(thread, "_generation", None)
            )
            thread._cleanup_worker_containers()
            _drop_persisted_files(thread)
            return {
                "worker_name": self.worker_name,
                "instance_id": iid,
                "status": "reset",
                "message": (
                    f"Worker '{self.worker_name}' was already stopped; "
                    "state files removed."
                ),
                "freed_slot": True,
            }

        info = _reset_one(thread, sid)
        max_workers = self._effective_max_workers()
        live_workers = self._live_workers_in_session(session_key)
        return {
            "worker_name": self.worker_name,
            "instance_id": iid,
            "status": "reset",
            "message": (
                f"Worker '{self.worker_name}' stopped and its context was "
                "reset (state files dropped)."
            ),
            "freed_slot": True,
            "max_workers": max_workers,
            "live_workers": live_workers,
            "reset_instance": info,
        }


