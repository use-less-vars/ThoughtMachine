# tools/workspace/worker_registry.py
"""WorkerRegistry — singleton encapsulating the in-process worker thread registry
and per-worker EventBus registry.

Extracted from ``tools/workspace/worker.py`` as part of the registry
refactoring (Pillar 2, Step 4).
"""

from __future__ import annotations

import atexit
import logging
import threading
from pathlib import Path
from typing import Any, Dict, Tuple

logger = logging.getLogger(__name__)
from agent.logging.lifecycle import log_worker_event


WORKERS_DIRNAME = "workers"
"""Name of the on-disk directory holding every worker's own directory."""

_UNSAFE_PATH_SEGMENTS = frozenset({".", "..", "/", "\\"})
"""Values that are never usable as a single path segment."""


_SAFE_LABEL_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._#-"
)
"""Characters kept verbatim by :func:`_safe_label` (``#`` binds an instance id)."""

_SAFE_LABEL_MAX_LEN = 64
"""Upper bound on a sanitised label, well under any filesystem's NAME_MAX."""

_SAFE_LABEL_FALLBACK = "worker"
"""Label used when sanitising leaves nothing behind."""


def _safe_label(value: Any) -> str:
    """Sanitise *value* into exactly ONE safe directory name.

    Unlike :func:`_is_safe_path_segment` this never rejects: it deterministically
    rewrites an unusable value into a usable one, so a caller that has no good
    fallback still gets a directory INSIDE ``workers/``.

    The rule, applied in this order:

    1. a non-``str`` (or ``None``) is treated as ``""``;
    2. every character outside ``[A-Za-z0-9._#-]`` becomes ``_`` — this kills
       ``/``, ``\\``, NUL and whitespace, so the result can never add a path
       segment;
    3. leading dots are stripped, so the result is never ``.``/``..`` nor a
       hidden entry;
    4. the result is truncated to 64 characters;
    5. an empty result becomes ``"worker"``.

    The transform is the identity for an already-safe name (``default``,
    ``default#2``), so legacy directories keep their names.
    """
    if not isinstance(value, str):
        value = ""
    sanitised = "".join(ch if ch in _SAFE_LABEL_CHARS else "_" for ch in value)
    sanitised = sanitised.lstrip(".")[:_SAFE_LABEL_MAX_LEN]
    return sanitised or _SAFE_LABEL_FALLBACK


def _is_safe_path_segment(value: Any) -> bool:
    """True when *value* can be used as exactly ONE directory name.

    The checks mirror ``bridge.py``'s ``_validate_workspace_id`` (non-empty
    ``str``, not ``.``/``..``/a bare separator, no NUL) but reject an embedded
    separator as well: a value such as ``a/b`` or ``../etc`` would change the
    depth of the resulting path, which no caller of :meth:`worker_dir` wants.
    """
    if not isinstance(value, str) or not value:
        return False
    if value in _UNSAFE_PATH_SEGMENTS:
        return False
    if "/" in value or "\\" in value or "\x00" in value:
        return False
    return True


class _AllSessionsSentinel:
    """Type of the :data:`ALL_SESSIONS` sentinel (never instantiated by callers)."""

    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "ALL_SESSIONS"


ALL_SESSIONS = _AllSessionsSentinel()
"""Scope marker for :meth:`WorkerRegistry.shutdown_workers`.

Means "every session" and belongs to the process-exit (``atexit``) path only.
Session-scoped callers must pass a session id so that closing one session
cannot stop another session's worker threads.
"""


# ── Epoch fencing (S7a) ────────────────────────────────────────────────────
# ── Registry key shape (S2) ──────────────────────────────────────────────────
# A registry key is stored as the 3-tuple ``(session_id, worker_name,
# instance_id)``.  ``workspace_id`` is added as a FOURTH component -- LAST, so
# ``key[0]``/``key[1]``/``key[2]`` keep meaning exactly what they mean today and
# no positional unpack on any read path has to move.
#
# Keys WITHOUT a workspace component must keep working while the writers are
# still 3-tuple (chunk 1a is additive: no writer changes), which is why every
# narrowing decision goes through :func:`key_matches` instead of ``key[0] == ...``.


def make_key(session_id: Any, worker_name: Any, instance_id: Any = None, *,
             workspace_id: str) -> tuple[str, str, int, str]:
    """THE one place a registry key is built.

    The workspace is the LAST component, so ``key[0]``/``key[1]``/``key[2]``
    keep meaning exactly what they meant in the 3-tuple, and the first three
    components are reproduced byte-identically to the legacy inline literal
    ``(session_id or "", worker_name, instance_id)`` -- nothing is normalised
    here that was not already normalised there.

    ``workspace_id`` is keyword-only and REQUIRED, with deliberately NO
    default.  A ``None`` workspace is wrong in both directions at once: on a
    strict workspace filter the key matches NO workspace, and on a tolerant
    one it matches EVERY workspace.  Either way the entry cannot be addressed
    on the axis it was stored under, so a registry entry that cannot name its
    workspace must not be created -- a missing workspace raises at the call
    site instead of silently minting an unfilterable key.  A falsy value is
    rejected for the same reason: ``""`` is what a leaked
    ``.get("workspace_id")`` produces, i.e. the hole wearing a string.

    Args:
        session_id: Owning session; stored in the normalised ``session_id or ""``
            form ``register_worker`` has always written.
        worker_name: Worker name.
        instance_id: Instance number (stored exactly as given).
        workspace_id: Owning workspace. Keyword-only, required, non-empty.

    Returns:
        ``(session_id, worker_name, instance_id, workspace_id)``.

    Raises:
        ValueError: When *workspace_id* is falsy.
    """
    if not workspace_id:
        raise ValueError("registry key needs a workspace_id")
    return (session_id or "", worker_name, instance_id, workspace_id)


def key_parts(key: Any) -> tuple[Any, Any, Any, Any]:
    """Split a registry key into its four components.

    Accepts the 3-tuple stored today ``(session_id, worker_name, instance_id)``
    -- whose workspace component is ``None``, meaning "this key predates
    workspaces" -- and the 4-tuple
    ``(session_id, worker_name, instance_id, workspace_id)`` that chunk 2 will
    start writing.  A short tuple is tolerated and padded: missing components
    become ``None`` except ``instance_id``, which defaults to ``1`` exactly as
    the legacy readers did (``key[2] if len(key) >= 3 else 1``).

    Defensive, never raises: a non-tuple key answers all-``None`` so a caller
    can fall back to ``str(key)`` instead of crashing on a malformed registry.

    Args:
        key: A registry key of any tolerated arity.

    Returns:
        ``(session_id, worker_name, instance_id, workspace_id_or_None)``.
    """
    if not isinstance(key, tuple):
        return (None, None, None, None)
    head = key[:4]
    session_id, worker_name, instance_id, workspace_id = list(head) + [None] * (4 - len(head))
    if instance_id is None:
        instance_id = 1
    return (session_id, worker_name, instance_id, workspace_id)


def key_matches(key: Any, *, session_id: Any = None, worker_name: Any = None,
                instance_id: Any = None, workspace_id: Any = None) -> bool:
    """True when *key* satisfies every filter that was actually supplied.

    Each non-``None`` filter must equal its component; ``None`` means "do not
    narrow on this axis", so legacy callers keep their exact semantics.  The
    session component is compared in the registry's normalised form
    (``session_id or ""``, the shape ``register_worker`` writes), so a caller
    holding ``None`` still finds a key stored as ``""``.

    STRICT ON THE WORKSPACE AXIS: a key that carries a workspace matches only
    its OWN workspace, and a key that carries no workspace component at all
    (a legacy 3-tuple) matches NO ``workspace_id`` filter.  Strict is the only
    safe reading of a workspace filter: every writer stores a 4-tuple, so a
    filter that also matched workspace-less keys would let the first real
    caller match every workspace — which is precisely the opposite of what it
    asked for.  A key without a workspace is unaddressable on this axis, not
    universal on it.

    Args:
        key: A registry key of any tolerated arity.
        session_id: Narrow to one session.
        worker_name: Narrow to one worker name.
        instance_id: Narrow to one instance.
        workspace_id: Narrow to one workspace.  A key that carries no
            workspace component never satisfies this filter.

    Returns:
        ``True`` when the key matches every supplied filter.
    """
    key_session, key_name, key_instance, key_workspace = key_parts(key)
    if session_id is not None and (key_session or "") != (session_id or ""):
        return False
    if worker_name is not None and key_name != worker_name:
        return False
    if instance_id is not None and key_instance != instance_id:
        return False
    if workspace_id is not None:
        # Strict: the key's own workspace must BE the one asked for.  A key
        # with no workspace component has ``None`` here and therefore matches
        # no named workspace.
        if key_workspace != workspace_id:
            return False
    return True


# Every registry mutation can be tagged with the caller's epoch: the owning
# ``WorkerThread._generation``, a monotonic counter allocated under the
# cross-process spawn lock, so a later incarnation always carries a strictly
# greater epoch than any earlier one -- including across processes.
#
# Why not fold the epoch into the stored value (a record type instead of a
# bare WorkerThread / EventBus)?  Because these dicts' OBJECT IDENTITY is
# aliased by other modules -- ``worker_thread.py`` binds
# ``_worker_registry`` / ``_worker_event_bus_registry`` directly and
# ``check_system.py`` does too -- and a record refactor would force every one
# of those readers to change.  Two parallel epoch maps keep the stored values
# exactly what they are today.
#
# Why keep an epoch record after an unregister succeeds?  Deleting it would
# re-open the very race this closes: a stale late writer (a killed
# incarnation's ``finally:`` block) would find no record, treat the key as
# fresh/unversioned and pop or resurrect the SUCCESSOR's entry.  Retaining the
# newest epoch is precisely what makes every later stale mutation refuse.
#
# Growth is bounded and deliberately unreclaimed: the keys are
# (session id, worker name, instance id), instances per name are few, and the
# payload is one small int, so leaking a handful of ints per worker name per
# process life is cheaper than a sweep that would re-open the race.


def _coerce_epoch(epoch: Any) -> int | None:
    """Return *epoch* only if it is genuinely an int, else ``None``.

    Callers pass ``getattr(thread, '_generation', None)``; duck-typed and
    mocked objects can yield a non-int (a ``MagicMock``, a string), which
    would raise on the int comparison inside the registry.  Treating such a
    value as absent degrades to the legacy unversioned path -- fail open on
    TYPE, never on ORDER: a real int is still compared strictly.
    """
    return epoch if isinstance(epoch, int) and not isinstance(epoch, bool) else None


def worker_body_is_alive(thread: Any) -> bool:
    """True when *thread* still owns a LIVE runtime body (§5.1).

    ``thread.is_alive()`` speaks only for the Python thread. A worker in process
    mode has a second, heavier body — the runtime process — and under
    ``MODE_PROCESS`` the supervisor ``WorkerThread`` is deliberately never
    started, so its ``is_alive()`` is ``False`` for a perfectly healthy child.
    Every stop path must consult both, or the sweep skips exactly the bodies it
    exists to reap.

    The probe itself lives in :mod:`tools.workspace.worker_runtime` and is
    imported lazily to keep that module out of the worker-child import graph.
    This never raises: a thread with no runtime handle owns no body (``False``).
    A thread that HAS a handle but cannot be probed answers ``True``, i.e. FAIL
    CLOSED -- "I cannot see the body" is not evidence of death, and reading it as
    "no body" is what lets a sweep skip the very child it exists to reap and
    lets :meth:`WorkerRegistry.unregister_worker` forget a live process.
    """
    try:
        if getattr(thread, "_runtime_handle", None) is None:
            return False
        from tools.workspace.worker_runtime import (
            worker_body_is_alive as _probe,
        )
        return bool(_probe(thread))
    except Exception:  # noqa: BLE001 - a probe may never break a sweep
        logger.error(
            "WORKER-BODY-PROBE-FAILED for %r: treating the body as ALIVE",
            thread,
            exc_info=True,
        )
        return True


class WorkerRegistry:
    """Thread-safe singleton registry for worker threads and per-worker EventBuses.

    Provides a central point of access for all worker lifecycle operations
    (register, lookup, unregister) and per-worker EventBus discovery used
    by the WebSocket bridge.

    Registry keys are 3-tuples ``(session_id, worker_name, instance_id)`` so
    that multiple live instances of the same worker name can coexist.
    Legacy 2-tuple keys (``(session_id, worker_name)``) are tolerated on
    read paths for backward compatibility.
    """

    _instance: WorkerRegistry | None = None
    _instance_lock: threading.Lock = threading.Lock()

    def __init__(self) -> None:
        if WorkerRegistry._instance is not None:
            raise RuntimeError("Use WorkerRegistry.get_instance() instead")
        # (session_id, worker_name, instance_id, workspace_id) → WorkerThread
        self._worker_registry: dict[tuple[str, str, int, str], Any] = {}
        self._registry_lock = threading.Lock()
        # (session_id, worker_name, instance_id, workspace_id) → last
        # accepted register epoch.
        # Parallel to _worker_registry, guarded by the SAME _registry_lock (see
        # the epoch-fencing comment above the class).
        self._worker_epochs: dict[tuple[str, str, int, str], int] = {}

        # (session_id, worker_name, instance_id, workspace_id) → per-worker
        # EventBus
        self._worker_event_bus_registry: Dict[Tuple[str, str, int, str], Any] = {}
        self._bus_registry_lock = threading.Lock()
        # (session_id, worker_name, instance_id, workspace_id) → last
        # accepted register epoch.
        # Parallel to _worker_event_bus_registry, guarded by _bus_registry_lock.
        self._bus_epochs: dict[tuple[str, str, int, str], int] = {}

        # Register the shutdown handler once. The whole-registry sweep is the
        # process-exit semantics, so the handler passes the ALL_SESSIONS
        # sentinel explicitly instead of relying on the default.
        atexit.register(self.shutdown_workers, session_id=ALL_SESSIONS)

    # -- Singleton -----------------------------------------------------------

    @classmethod
    def get_instance(cls) -> WorkerRegistry:
        """Return the singleton WorkerRegistry instance."""
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    # -- Labels --------------------------------------------------------------

    @staticmethod
    def instance_label(worker_name: str, instance_id: int) -> str:
        """Human-readable label for a worker instance.

        Instance 1 is the legacy/default instance and keeps the bare worker
        name; higher instances are suffixed with ``#N`` (e.g. ``architect#2``).
        """
        if instance_id is None or instance_id == 1:
            return worker_name
        return f"{worker_name}#{instance_id}"

    @staticmethod
    def worker_dir(workspace_dir: str | Path, session_id: str | None,
                   worker_name: str, instance_id: int = 1) -> Path:
        """On-disk directory of ONE worker instance.

        THE single place that builds this path.  The result is
        ``<workspace_dir>/workers/<session_id>/<instance_label>``, so two
        sessions running a worker of the same name never share a transcript
        (``context.json``), journal or attachments directory.

        Degrades instead of raising: when the session id is not usable as a
        single path segment (``None``/empty, ``.``/``..``, a separator, a NUL),
        the LEGACY layout ``<workspace_dir>/workers/<label>`` is returned.  A
        sessionless worker (an operator or test spawn with no session)
        therefore keeps resolving to the directory it has always used.

        The label is ALWAYS passed through :func:`_safe_label`, so neither the
        session segment nor the worker name can make the result leave
        ``<workspace_dir>/workers/``: an unsafe worker name is rewritten rather
        than used verbatim (``a/b`` -> ``a_b``, ``../x`` -> ``_x``,
        ``.``/``""`` -> ``worker``), and it never changes the SHAPE of the path
        - a usable session still namespaces the worker.  Sanitising an
        already-safe name is a no-op, so ``default`` and ``default#2`` keep
        their historical directories.

        Pure path maths: creating the directory is the caller's job.
        """
        root = Path(workspace_dir) / WORKERS_DIRNAME
        label = _safe_label(
            WorkerRegistry.instance_label(worker_name, instance_id)
        )
        if not _is_safe_path_segment(session_id):
            return root / label
        return root / session_id / label

    # -- Worker thread registry ----------------------------------------------

    def register_worker(self, session_id: str, worker_name: str, thread: Any,
                        instance_id: int = 1, *, epoch: int | None = None,
                        workspace_id: str) -> Any:
        """Register a worker thread under (session_id, worker_name, instance_id).

        With an int *epoch* the write is compare-and-set: it is refused
        (returns ``False``, registry untouched) when a strictly greater epoch
        is already recorded for this key, so a stale incarnation can never
        displace its successor.  An equal epoch is an idempotent overwrite;
        on success the epoch is recorded and ``True`` is returned.
        ``epoch=None`` is the legacy unversioned path: it always writes and
        returns ``None`` as before, leaving the epoch map untouched.  A
        non-int *epoch* is treated as absent.
        """
        epoch = _coerce_epoch(epoch)
        key = make_key(session_id, worker_name, instance_id,
                       workspace_id=workspace_id)
        with self._registry_lock:
            if epoch is not None:
                stored = self._worker_epochs.get(key)
                if stored is not None and stored > epoch:
                    return False
                self._worker_epochs[key] = epoch
            self._worker_registry[key] = thread
        log_worker_event(worker_name, 'spawned', session_id=session_id or '')
        return True if epoch is not None else None

    def get_worker(self, session_id: str, worker_name: str,
                   instance_id: int = 1, *, workspace_id: str) -> Any:
        """Get a registered worker thread, or None if not found."""
        key = make_key(session_id, worker_name, instance_id,
                       workspace_id=workspace_id)
        with self._registry_lock:
            return self._worker_registry.get(key)

    def unregister_worker(self, session_id: str, worker_name: str,
                          instance_id: int = 1, default: Any = None,
                          *, epoch: int | None = None,
                          workspace_id: str) -> Any:
        """Unregister and return a worker thread, or *default* if not found.

        With an int *epoch* the pop is compare-and-set on ``stored <= epoch``:
        it happens when the recorded epoch is less than or equal to *epoch* (or
        when no record exists) and then returns ``True`` instead of the popped
        thread; it refuses (``False``, entry left in place) only when the
        recorded epoch is STRICTLY GREATER than *epoch*.  On a successful pop
        the recorded epoch is raised to *epoch* and never lowered.
        ``epoch=None`` is the legacy unversioned path (returns the popped
        value / *default*, epoch map untouched).  A non-int *epoch* is treated
        as absent.

        Refused (``False`` for an int *epoch*, *default* otherwise) while the
        entry's runtime body is still alive: a live body must be stopped, not
        forgotten (§5.1).
        """
        epoch = _coerce_epoch(epoch)
        key = make_key(session_id, worker_name, instance_id,
                       workspace_id=workspace_id)
        with self._registry_lock:
            existing = self._worker_registry.get(key)
        # §5.1: forgetting a worker whose runtime body is still running is not a
        # cleanup, it is a leak -- the body keeps burning CPU with nothing left
        # that can name, stop or wait for it. Refuse and let the caller stop it.
        if worker_body_is_alive(existing):
            logger.error(
                "Refusing to unregister worker '%s': its runtime body is still "
                "alive (§5.1)",
                worker_name,
            )
            return False if epoch is not None else default
        if epoch is None:
            with self._registry_lock:
                existed = key in self._worker_registry
                popped = self._worker_registry.pop(key, default)
            if existed:
                log_worker_event(worker_name, 'stopped', session_id=session_id or '')
            return popped
        with self._registry_lock:
            stored = self._worker_epochs.get(key)
            # The record only ever increases, so ``stored > epoch`` is precisely
            # the case where a newer incarnation owns the key; a missing record
            # means the key was never version-registered, and popping it is the
            # pre-S7a behaviour.
            if stored is not None and stored > epoch:
                return False
            existed = key in self._worker_registry
            self._worker_registry.pop(key, None)
            # Retain AND raise the record to this caller's epoch (we only get
            # here when ``stored is None or stored <= epoch``, so this is
            # ``max(stored, epoch)``): the newest epoch survives the pop, so no
            # later stale register or unregister can touch this key.
            self._worker_epochs[key] = epoch
        if existed:
            log_worker_event(worker_name, 'stopped', session_id=session_id or '')
        return True

    def get_all_workers(self) -> dict[tuple[str, str, int], Any]:
        """Return a snapshot of all registered worker threads."""
        with self._registry_lock:
            return dict(self._worker_registry)

    def find_workers_by_name(self, worker_name: str,
                             session_id: str | None = None) -> list[tuple[str, Any]]:
        """
        Search the registry for all entries matching *worker_name*.

        By default the search spans the entire registry, regardless of
        session_id.  When *session_id* is given, only entries belonging to
        that session are returned (session-scoped lookup).

        Returns a list of ``(session_key, thread)`` tuples.
        """
        results: list[tuple[str, Any]] = []
        with self._registry_lock:
            for key, thread in list(self._worker_registry.items()):
                if not key_matches(key, worker_name=worker_name,
                                   session_id=session_id):
                    continue
                results.append((key[0], thread))
        return results

    # -- Per-worker EventBus registry ----------------------------------------

    def register_event_bus(self, session_id: str, worker_name: str, event_bus: Any,
                           instance_id: int = 1, *, epoch: int | None = None,
                           workspace_id: str) -> Any:
        """Register a worker's per-worker EventBus.

        With an int *epoch* the write is compare-and-set against the bus epoch
        map: refused (``False``, nothing written) when a strictly greater epoch
        is recorded for this key, applied and ``True`` otherwise (equal epoch
        is an idempotent overwrite).  ``epoch=None`` is the legacy unversioned
        path: always writes, returns ``None``, epoch map untouched.  A non-int
        *epoch* is treated as absent.
        """
        epoch = _coerce_epoch(epoch)
        key = make_key(session_id, worker_name, instance_id,
                       workspace_id=workspace_id)
        with self._bus_registry_lock:
            if epoch is not None:
                stored = self._bus_epochs.get(key)
                if stored is not None and stored > epoch:
                    return False
                self._bus_epochs[key] = epoch
            self._worker_event_bus_registry[key] = event_bus
        return True if epoch is not None else None

    def unregister_event_bus(self, session_id: str, worker_name: str,
                             instance_id: int = 1, *,
                             epoch: int | None = None,
                             workspace_id: str) -> Any:
        """Unregister a worker's per-worker EventBus.

        With an int *epoch* the pop is compare-and-set on ``stored <= epoch``:
        performed when the recorded epoch is less than or equal to *epoch* (or
        when no record exists) and then returns ``True``; it refuses (``False``,
        bus left registered) only when the recorded epoch is STRICTLY GREATER
        than *epoch*.  On a successful pop the recorded epoch is raised to
        *epoch* and never lowered.
        ``epoch=None`` is the legacy unversioned path (always
        pops, returns ``None``).  A non-int *epoch* is treated as absent.
        """
        epoch = _coerce_epoch(epoch)
        key = make_key(session_id, worker_name, instance_id,
                       workspace_id=workspace_id)
        with self._bus_registry_lock:
            if epoch is None:
                self._worker_event_bus_registry.pop(key, None)
                return None
            stored = self._bus_epochs.get(key)
            # The record only ever increases, so ``stored > epoch`` is precisely
            # the case where a newer incarnation owns the key; a missing record
            # means the key was never version-registered, and popping it is the
            # pre-S7a behaviour.
            if stored is not None and stored > epoch:
                return False
            self._worker_event_bus_registry.pop(key, None)
            # Retain AND raise the record to this caller's epoch (we only get
            # here when ``stored is None or stored <= epoch``, so this is
            # ``max(stored, epoch)``): the newest epoch survives the pop, so no
            # later stale register or unregister can touch this key.
            self._bus_epochs[key] = epoch
        return True

    def get_event_bus(self, session_id: str, worker_name: str,
                      instance_id: int = 1, *, workspace_id: str) -> Any:
        """Get a worker's per-worker EventBus, or None if not registered."""
        key = make_key(session_id, worker_name, instance_id,
                       workspace_id=workspace_id)
        with self._bus_registry_lock:
            return self._worker_event_bus_registry.get(key)

    def get_event_buses_for_session(self, session_id: str) -> Dict[str, Any]:
        """
        Return dict of ``{instance_label: EventBus}`` for all registered workers
        in a session.

        Keys use the worker instance label (``name`` for instance 1,
        ``name#N`` for higher instances) so multiple instances of the same
        worker name in one session are all discoverable. Used by
        late-arriving bridges to discover already-running workers whose
        WORKER_SPAWNED event was published before the bridge subscribed.
        """
        result: Dict[str, Any] = {}
        with self._bus_registry_lock:
            for key, bus in self._worker_event_bus_registry.items():
                if not key_matches(key, session_id=session_id or ""):
                    continue
                _sid, wname, iid, _ws = key_parts(key)
                result[self.instance_label(wname, iid)] = bus
        return result

    # -- Shutdown ------------------------------------------------------------

    def shutdown_workers(self, timeout: float = 5.0, *, session_id) -> None:
        """
        Gracefully stop registered worker threads and persist their context.

        Session-scoped: only keys whose session component matches *session_id*
        are swept. ``session_id`` is keyword-only and required: per-session
        callers MUST pass their id so one session cannot stop another's worker
        threads. The :data:`ALL_SESSIONS` sentinel sweeps the whole registry
        and is the process-exit path only. ``None`` is rejected.

        Called from an ``atexit`` handler and from the bridge's ``close_session``
        so that partial conversation state is not lost when the process exits or
        a session is closed with active workers.
        """
        if session_id is None:
            # S2: load-bearing guard -- ``key_matches`` reads a ``None`` filter
            # as "do not narrow", i.e. this sweep would become ALL_SESSIONS.
            raise ValueError(
                "shutdown_workers requires an explicit session_id; pass "
                "ALL_SESSIONS only for process-wide shutdown"
            )
        with self._registry_lock:
            if session_id is ALL_SESSIONS:
                keys = list(self._worker_registry.keys())
            else:
                keys = [k for k in self._worker_registry.keys()
                        if isinstance(k, tuple) and k
                        and key_matches(k, session_id=session_id)]
        for key in keys:
            with self._registry_lock:
                thread = self._worker_registry.get(key)
            if thread is None:
                continue
            # PHASE 2.1a: the thread is only ONE of the two bodies. Under
            # MODE_PROCESS the supervisor thread is never started, so
            # ``is_alive()`` is False for a worker whose child is healthy — and a
            # ``continue`` here skipped precisely the bodies this sweep exists to
            # reap. Ask the thread, then ask the runtime body.
            try:
                thread_alive = bool(thread.is_alive())
            except Exception:  # noqa: BLE001 - a bound double may not answer
                thread_alive = False
            if not thread_alive and not worker_body_is_alive(thread):
                continue
            worker_label = self._key_label(key)
            logger.info("Shutting down worker '%s' (status=%s)", worker_label, thread.status)
            try:
                # PHASE 2.1a: session/process shutdown wants the instance GONE,
                # not parked — stop() only detaches now, and a detached thread
                # would never exit the bounded join below. kill() with a stop()
                # fallback for lightweight thread doubles that predate the split.
                _killer = getattr(thread, "kill", None) or thread.stop
                verdict = _killer()
                if verdict is False:
                    logger.error(
                        "WORKER-STOP-UNVERIFIED worker '%s': the body is still "
                        "alive after kill (§5.1)",
                        worker_label,
                    )
                thread.join(timeout=timeout)
            except Exception:
                logger.exception("Error joining worker '%s' during shutdown", worker_label)
            finally:
                try:
                    # F3: compact summarized history before persisting so a
                    # shutdown right after SummarizeTool does not persist ~2x.
                    if thread._worker_ctx is not None:
                        thread._worker_ctx.compact_after_summary()
                    thread._save_context()
                except Exception:
                    logger.exception("Error saving context for worker '%s' during shutdown", worker_label)

    @staticmethod
    def _key_label(key) -> str:
        """Human-readable label for a registry key (2- or 3-tuple tolerant)."""
        if isinstance(key, tuple):
            _sid, wname, iid, _ws = key_parts(key)
            if wname is None:
                return str(key)
            return WorkerRegistry.instance_label(wname, iid)
        return str(key)


def stored_epoch_for(session_id: Any, worker_name: Any) -> int | None:
    """Highest epoch ever recorded for one ``(session_id, worker_name)`` pair.

    The fence is per PAIR, not per exact key. Epochs increase strictly for a
    worker name inside a session, so the newest incarnation of that worker is
    the maximum over every key the pair has used -- the 3-tuple
    ``(session, name, instance)`` of each instance, and the legacy 2-tuple
    ``(session, name)`` if anything ever wrote one. Reading only the exact key
    the caller happens to hold would miss a successor that took a DIFFERENT
    instance id, which is exactly the case this answers: instance ids restart,
    so a successor can reuse instance 1 while the predecessor still holds a
    handle for it.

    Read-only, and never raises: the lock is held for the scan and never
    across a dispatch, an unreadable registry or an entry that cannot even be
    compared is skipped, and ``None`` means "no evidence" -- not "epoch 0".
    The session component is normalized with ``session_id or ""`` to match the
    key form used by ``register_worker`` / ``unregister_worker`` /
    ``register_event_bus`` / ``unregister_event_bus``, so a caller holding
    ``session_id=None`` still finds the evidence.
    """
    try:
        registry = WorkerRegistry.get_instance()
        sid = session_id or ""
        with registry._registry_lock:
            entries = list(registry._worker_epochs.items())
        best: int | None = None
        for key, stored in entries:
            if not isinstance(key, tuple):
                continue
            if not key_matches(key, session_id=sid, worker_name=worker_name):
                continue
            epoch = _coerce_epoch(stored)
            if epoch is None:
                continue
            if best is None or epoch > best:
                best = epoch
        return best
    except Exception as exc:  # noqa: BLE001 - a read may never break the caller
        logger.debug(
            "stored_epoch_for(%r, %r) could not read the epoch map (%s); "
            "treating it as no evidence",
            session_id,
            worker_name,
            exc,
        )
        return None
