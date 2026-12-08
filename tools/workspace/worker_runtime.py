# tools/workspace/worker_runtime.py
"""``WorkerRuntimeHandle`` -- the P3 worker-runtime handle (S2: dispatch_query).

What S0 established (§10)
-------------------------
S0 was the **seam, not the transport**. It introduced the object every later
stage talks to -- ``WorkerRuntimeHandle`` -- and made it stand in front of the
*existing* ``WorkerThread`` without moving a single byte: every method was a
direct in-process call to the thread that was handed in. That is still exactly
what ``MODE_THREAD`` does, and it has to stay byte-identical in observable
behaviour to calling the thread directly (§11.1, "no behaviour change").

S2 fills the seam in (§10): under ``MODE_PROCESS`` the same ``dispatch_query``
call becomes a ``dispatch_query`` / ``query_accepted`` / ``reply`` exchange
over the ``AF_UNIX`` socketpair (§4.1, §4.3, §4.4), with
``ProcessWorkerRuntime`` holding the pending map and the outbox described in
§3.3 while a ``WorkerThread`` runs in another OS process. Nothing in this
module's *signatures* changed for that: a method that cannot survive becoming
a frame does not belong on the handle.

What is deliberately absent
---------------------------
*No separate ``receive_reply``.* In thread mode the reply comes back from the
call that asked for it, so a second method would be a stub with nothing to do;
in process mode ``dispatch_query`` waits on the pending future itself (§4.8),
which is why the socket read loop lives in ``ProcessWorkerRuntime`` and not on
this object.
*No verb the frame cannot carry.* The control verbs (``stop`` / ``pause`` /
``resume`` / ``kill``, plus the ``cancel`` ladder) are on the handle because
S3 built the ``control`` frame to carry them (§10): each one is a frame in
``MODE_PROCESS`` and the ``WorkerThread`` method of the same name in
``MODE_THREAD``, so neither mode is a stub of the other.
*No ``seq`` / framing state.* The handle owns none: the emitter, the decoder
and the sequence tracker live in the runtime objects
(``ProcessWorkerRuntime`` supervisor-side, ``worker_runtime_main``
child-side), where the stream actually is.

Mode selection (§10, D11)
-------------------------
One flag, ``WORKER_RUNTIME_MODE`` ∈ ``{thread, process}``, default
``process`` (:data:`DEFAULT_RUNTIME_MODE`, per C62), read **at
spawn time** so a single worker can be moved between modes without restarting the server (§10). The flag is therefore resolved on
every :meth:`WorkerRuntimeHandle.spawn` call and never cached at import time.

Resolution fails closed: an unrecognised value is refused rather than
silently treated as ``thread``, because "I did not understand the config"
and "run in-process" are very different statements about isolation. Only an
*absent* variable means the default -- an explicitly empty
``WORKER_RUNTIME_MODE=`` is a value, and a wrong one.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional, Tuple, Union

from tools.workspace.worker_runtime_protocol import (
    EVENT_STREAM_GLOBAL,
    EVENT_STREAM_WORKER,
    Event,
    Heartbeat,
    WorkerState,
)

#: The flag that selects the runtime mode (§10, D11).
WORKER_RUNTIME_MODE_ENV = "WORKER_RUNTIME_MODE"

#: Worker body runs in the supervisor's interpreter. Now opt-in only.
MODE_THREAD = "thread"

#: Worker body runs in its own OS process (S2: dispatch_query only).
MODE_PROCESS = "process"

#: Exactly what the flag accepts. Nothing else is a mode.
RUNTIME_MODES = (MODE_THREAD, MODE_PROCESS)

#: What an ABSENT flag resolves to: ``process`` (C62). The production spawn
#: site (``worker_thread._action_spawn``) leaves the mode unset, so a spawned
#: worker is now served by a real child process; the child is started lazily
#: by the handle at its first verb (``_ensure_process_runtime``).
#: ``WORKER_RUNTIME_MODE=thread`` remains the explicit opt-in for the
#: in-process body.
DEFAULT_RUNTIME_MODE = MODE_PROCESS

#: How long a process-mode stop waits for the child to honour the ``shutdown``
#: frame before ``ProcessWorkerRuntime.close`` ``SIGKILL``-s it. Two seconds,
#: because the child returns from its loop on ``Shutdown`` ALONE
#: (``worker_runtime_main``: a ``control`` stop only parks a worker), so a stop
#: really does terminate a body and deserves a real grace. Configurable in
#: milliseconds; an unreadable value falls back to the default rather than to
#: zero, since "I did not understand the config" must never mean "no grace".
WORKER_STOP_GRACE_MS_ENV = "TM_WORKER_STOP_GRACE_MS"
WORKER_STOP_GRACE_MS_DEFAULT = 2000

#: How long the handle then spends VERIFYING the death it just demanded. A
#: separate budget from the grace above: the grace ASKS the body to go, this
#: one CHECKS that it went, and a check that runs out of time is a refusal.
WORKER_STOP_VERIFY_MS_ENV = "TM_WORKER_STOP_VERIFY_MS"
WORKER_STOP_VERIFY_MS_DEFAULT = 2000

#: Poll interval for the verification loop: short enough that a body which does
#: die returns the caller promptly, long enough that waiting is not a spin.
WORKER_STOP_POLL_S = 0.05

#: The worker statuses a cancel is REFUSED for (§5.4) -- and the single source
#: of truth for cancel acceptability across BOTH modes.
#:
#: Two objects consult this constant and neither keeps a copy of the rule: the
#: in-process handle (:meth:`WorkerRuntimeHandle.cancel`) and the runtime child
#: (``worker_runtime_main._handle_cancel``). A cancel is refused iff the worker's
#: status is in this set, and accepted otherwise -- ``ready`` / ``busy`` /
#: ``paused`` all still own a ``_turn_cancel`` event, so there is a turn to
#: interrupt in each of them.
#:
#: ``stopped`` is deliberately absent: ``WorkerThread`` never assigns that
#: status (it survives only in a comment, ``worker_thread.py:1103``), so listing
#: it would describe a state no worker can be in.
CANCEL_TERMINAL_STATUSES: frozenset[str] = frozenset(
    {"killed", "detaching", "detached", "error", "completed"}
)

#: Live :class:`WorkerRuntimeHandle` objects, keyed the way the worker registry
#: keys its threads: ``(session_id, worker_name)`` or
#: ``(session_id, worker_name, instance_id)``.
#:
#: POPULATED IN PRODUCTION since S7a-3: ``worker_thread._action_spawn``
#: registers the handle ``attach_thread_frame_sink`` built for the thread it just
#: started, under the raw ``session_id`` the routes look up with. A miss is still
#: an ordinary answer -- it means "there is no in-process handle for this worker,
#: use the command file" -- so the seam stays behaviour-neutral for every worker
#: that has none (legacy spawns, other processes, name-scoped lookups).
_RUNTIME_HANDLES: Dict[tuple, "WorkerRuntimeHandle"] = {}

#: Guards :data:`_RUNTIME_HANDLES` and nothing else. Held for one dict read, write
#: or pop; never across a dispatch or any call into a handle, and never while
#: holding a registry lock -- the compare-and-set decisions below are a single
#: dict operation, and everything a handle does happens after the lock is
#: released.
_RUNTIME_HANDLES_LOCK = threading.Lock()

_LOGGER = logging.getLogger(__name__)

#: The recovery action a stale-worker refusal names -- the operator's own wording,
#: used verbatim at every fence so the refusal names the one action that works.
#: Deliberately NOT paraphrased per-site: one sentence, one instruction.
_STALE_WORKER_RECOVERY = "Stale worker instance detected. Use force=True to override."


def _stop_quietly(runtime: Any) -> None:
    """Best-effort tear-down of a child we are refusing to own. Never raises."""
    for name in ("kill", "terminate", "stop", "shutdown"):
        action = getattr(runtime, name, None)
        if callable(action):
            try:
                action()
            except Exception:  # noqa: BLE001 - the refusal is what matters
                pass
            return


def _register_live_child(worker: Any, worker_name: str, runtime: Any) -> None:
    """Record the just-started child WITH its handle -- or refuse the spawn.

    The child and its pid are registered in ONE step
    (:meth:`ExecutionTracker.register_live_child`), so the state this whole
    module is guarding against -- a live child the supervisor holds no handle
    for, which shutdown therefore cannot reap -- cannot be constructed here.

    A registration that fails REFUSES the spawn: the child is stopped (never
    left running unowned) and the error propagates out of
    ``_ensure_process_runtime``, which records it and keeps
    ``_process_runtime`` unset.  Fail closed at spawn, not at shutdown.

    A worker with no tracker (a duck-typed double, or thread mode where no
    child exists) has nothing to register: nothing was started, so there is
    no handle to lose.
    """
    tracker = getattr(worker, "_execution_tracker", None)
    register_live_child = getattr(tracker, "register_live_child", None)
    if not callable(register_live_child):
        return
    try:
        register_live_child(worker_name, runtime)
    except Exception:
        _stop_quietly(runtime)
        raise

def _stop_timeout_ms(env_name: str, default: int) -> int:
    """Milliseconds for *env_name*, or *default* when it is unset/unusable.

    Falls back to the DEFAULT and never to zero: a stop path that reads its own
    grace as "no wait at all" because an operator typo'd an environment
    variable would SIGKILL bodies it was about to see leave politely.
    """
    raw = os.environ.get(env_name)
    if raw is None:
        return default
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        _LOGGER.warning(
            "%s=%r is not an integer; using %d ms", env_name, raw, default
        )
        return default
    return max(value, 0)


def _forget_body_record(pid: Any, *, workspace_dir: Any = None) -> None:
    """Drop the durable body record for a body whose DEATH IS VERIFIED (L3).

    Called from :meth:`WorkerRuntimeHandle._reap_body` and nowhere else: a
    record is the only thing that makes a body findable after its reference is
    gone, so deleting one for a body that may still be running would recreate
    the exact leak the records exist to prevent. Never raises -- a stale record
    costs one identity check at the next boot, a failed stop costs a process.

    *workspace_dir* is the workspace whose record directory holds the record --
    the SAME one the spawn site wrote it to; removing it from anywhere else
    would leave the record behind (L3-b).
    """
    if pid is None:
        return
    try:
        from tools.workspace.worker_bodies import remove_body_record

        remove_body_record(pid, workspace_dir=workspace_dir)
    except Exception:  # noqa: BLE001 - bookkeeping may never fail a stop
        _LOGGER.warning(
            "WORKER-BODY-RECORD-UNDELETED pid=%r: the record outlived a verified "
            "death and will be re-checked at the next boot",
            pid,
            exc_info=True,
        )


def _body_is_alive(runtime: Any) -> bool:
    """Whether the OS body behind *runtime* is still running. Never raises.

    An UNANSWERABLE probe answers ``True``: every caller here uses this to
    decide whether it may report a stop as successful, and "I cannot see the
    body" is not evidence of death. ``False`` therefore means positively gone.
    """
    if runtime is None:
        return False
    probe = getattr(runtime, "is_body_alive", None)
    if callable(probe):
        try:
            answer = probe()
        except Exception:  # noqa: BLE001 - an unanswerable probe is no evidence
            return True
    else:
        try:
            answer = getattr(runtime, "alive", False)
        except Exception:  # noqa: BLE001
            return True
    # ONLY a literal ``True`` is evidence of life: a Mock or any other
    # duck-typed stand-in answers with a truthy OBJECT, and reading that as "a
    # live child" would retain a handle for a body that does not exist and burn
    # the whole verification window on it. An unanswerable probe still answers
    # ``True`` above, so ambiguity is never read as death.
    return answer is True


def live_body_runtimes(worker: Any) -> list:
    """Every child body *worker* still owns, as runtime objects. Never raises.

    The body is resolved from the worker's own handle (``_runtime_handle``,
    installed by :func:`attach_thread_frame_sink`) rather than from the worker's
    ``is_alive()``: under ``MODE_PROCESS`` the supervisor ``WorkerThread`` is
    deliberately never started, so its ``is_alive()`` is ``False`` for a worker
    whose child is perfectly healthy. Asking the thread is asking about the
    wrong body -- the inverted predicate that let shutdown skip exactly the
    workers it was there to reap.
    """
    found: list = []
    try:
        runtime = getattr(getattr(worker, "_runtime_handle", None),
                          "_process_runtime", None)
    except Exception:  # noqa: BLE001 - a probe may never break a sweep
        runtime = None
    if runtime is not None:
        found.append(runtime)
    return found


def worker_body_is_alive(worker: Any) -> bool:
    """True when any body *worker* owns is still alive; False when none is.

    A worker with no handle at all -- thread mode, a duck-typed double, a
    process-mode worker whose child was never spawned -- owns no body, and this
    answers ``False``: nothing was started, so nothing is running.
    """
    for runtime in live_body_runtimes(worker):
        if _body_is_alive(runtime):
            return True
    return False


#: The "resolved runtime mode" notice (ITEM: promoting it to WARNING is only
#: useful if it appears ONCE). The mode is resolved on every spawn by design
#: ("read at spawn time", never memoised), so announcing it per resolution
#: would repeat the same sentence for every worker spawned. One emission per
#: process carries the same information.
_MODE_ANNOUNCED = False
_MODE_ANNOUNCE_LOCK = threading.Lock()


def _announce_resolved_mode(mode: str, environ: Optional[Mapping[str, str]] = None) -> None:
    """Log the worker runtime mode actually in force, at most once per process.

    Diagnostics only: nothing is cached, returned or enforced here -- the
    fail-closed refusal for an unusable flag stays in
    :func:`resolve_runtime_mode`, where the spawn needs it. An operator reading
    a production log (which carries WARNING and above) otherwise has no way to
    tell which mode the workers they are inspecting are running in.
    """
    global _MODE_ANNOUNCED
    with _MODE_ANNOUNCE_LOCK:
        if _MODE_ANNOUNCED:
            return
        _MODE_ANNOUNCED = True
    raw = (os.environ if environ is None else environ).get(WORKER_RUNTIME_MODE_ENV)
    if raw is None:
        source = f"{WORKER_RUNTIME_MODE_ENV} unset"
    else:
        source = f"{WORKER_RUNTIME_MODE_ENV}={raw!r}"
    if mode == MODE_PROCESS:
        consequence = (
            "worker bodies run in a child process and WorkerThread.start() "
            "deliberately starts no in-process body"
        )
    else:
        consequence = "worker bodies run in the supervisor's interpreter"
    _LOGGER.warning(
        "worker runtime mode resolved to %r [%s]: %s (announced once per process)",
        mode, source, consequence,
    )


def _runtime_handle_key(
    session_id: Optional[str],
    worker_name: str,
    instance_id: Optional[int] = None,
) -> Tuple:
    """The registry key for one worker instance.

    Identity, not a predicate: an instance-scoped lookup is a three-tuple, a
    name-scoped one is a two-tuple, and nothing is inferred about either.
    """
    if instance_id is None:
        return (session_id, worker_name)
    return (session_id, worker_name, instance_id)


def register_runtime_handle(
    handle: "WorkerRuntimeHandle",
    *,
    session_id: Optional[str],
    worker_name: str,
    instance_id: Optional[int] = None,
    epoch: Optional[int] = None,
) -> Union[Tuple, bool]:
    """Publish *handle* as the live runtime for one worker.

    ``epoch=None`` (the default) is the pre-S7a-3 behaviour byte for byte: the
    handle is written and its key is returned. Called by whoever owns the
    handle's lifetime. Re-registering the same key overwrites: a handle is
    replaced, never accumulated.

    An explicit *epoch* turns the write into a compare-and-set against the
    incumbent's epoch, mirroring ``WorkerRegistry.register_worker``: the write is
    refused whenever the incumbent is strictly newer, so a registration that was
    overtaken while it was being prepared cannot overwrite the handle of a
    worker born after it. The verdict is then ``True`` (registered) or ``False``
    (refused).

    Fail open on unreadable bookkeeping (an epoch that is not an int): a spawn
    must never be blocked by what amounts to a missing number, and a wrongly
    registered handle is still fenced at dispatch.
    """
    key = _runtime_handle_key(session_id, worker_name, instance_id)
    if epoch is None:
        with _RUNTIME_HANDLES_LOCK:
            _RUNTIME_HANDLES[key] = handle
        return key
    caller_epoch = _epoch_or_none(epoch)
    with _RUNTIME_HANDLES_LOCK:
        incumbent = _RUNTIME_HANDLES.get(key)
        incumbent_epoch = _epoch_or_none(getattr(incumbent, "epoch", None))
        if (
            caller_epoch is not None
            and incumbent_epoch is not None
            and incumbent_epoch > caller_epoch
        ):
            return False
        _RUNTIME_HANDLES[key] = handle
    return True


def unregister_runtime_handle(
    session_id: Optional[str],
    worker_name: str,
    instance_id: Optional[int] = None,
    epoch: Optional[int] = None,
) -> Union["WorkerRuntimeHandle", bool, None]:
    """Drop the handle for one worker.

    ``epoch=None`` (the default) is the pre-S7a-3 behaviour byte for byte: the
    entry is popped unconditionally and the handle is returned, or ``None`` when
    there was none. Idempotent on purpose: the owner of a handle may be gone by
    the time its exit path runs, and "already unregistered" is not an error.

    An explicit *epoch* turns the pop into a compare-and-set, and the bug class
    it closes is the one S7a-1 closed for the event bus: a dying predecessor's
    teardown must not unplug its successor's handle. The entry is therefore
    dropped only when the incumbent is not newer than the caller -- ``True``
    means the entry is gone (including when there was none, because the
    post-condition holds either way), ``False`` means the removal was refused
    and the successor's handle is untouched.

    Deliberately asymmetric with S7a-1: this store needs no high-water epoch
    map, because a resurrected stale handle is harmless here -- dispatch fences
    it (a dead body answers ``is_alive() is False``, a live successor shows up
    through the registry epoch leg). The event bus had no such fence to lean on,
    which is why it needed the map and the handle store does not.

    Never raises. A caller that cannot say which incarnation it is (an epoch
    that is not an int) is not trusted to remove an incumbent that can, so the
    comparison only ever fails closed on the removal side.
    """
    key = _runtime_handle_key(session_id, worker_name, instance_id)
    if epoch is None:
        with _RUNTIME_HANDLES_LOCK:
            return _RUNTIME_HANDLES.pop(key, None)
    caller_epoch = _epoch_or_none(epoch)
    with _RUNTIME_HANDLES_LOCK:
        incumbent = _RUNTIME_HANDLES.get(key)
        if incumbent is None:
            return True
        incumbent_epoch = _epoch_or_none(getattr(incumbent, "epoch", None))
        if incumbent_epoch is not None and (
            caller_epoch is None or incumbent_epoch > caller_epoch
        ):
            return False
        _RUNTIME_HANDLES.pop(key, None)
    return True


def runtime_handle_for(
    session_id: Optional[str],
    worker_name: str,
    instance_id: Optional[int] = None,
) -> Optional["WorkerRuntimeHandle"]:
    """The live handle for one worker, or ``None`` when there is none.

    Populated since S7a-3: the spawn path registers the handle it built, so for
    a worker spawned by this process a hit is the ordinary case and the
    in-process handle is the preferred transport for its control verbs.

    A miss is equally ordinary -- a worker spawned before the registration
    existed, one owned by another process, or a name-scoped lookup against an
    instance-scoped key -- and it means "there is no handle, use the command
    file".

    Never raises. A miss is logged at DEBUG and returned as ``None`` -- including
    for a key that cannot even be used as one, because a lookup must never be
    the thing that breaks a supervisor endpoint.
    """
    try:
        key = _runtime_handle_key(session_id, worker_name, instance_id)
        handle = _RUNTIME_HANDLES.get(key)
    except Exception as exc:  # noqa: BLE001 - a lookup may never break the caller
        _LOGGER.debug(
            "runtime handle lookup for worker %r (session %r, instance %r) "
            "failed (%s); treating it as absent",
            worker_name,
            session_id,
            instance_id,
            exc,
        )
        return None
    if handle is None:
        _LOGGER.debug(
            "no runtime handle for worker %r (session %r, instance %r); the "
            "command-file path handles this request",
            worker_name,
            session_id,
            instance_id,
        )
        return None
    return handle


def runtime_mode_report(
    environ: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """Report the runtime mode in force and how full the seam is.

    ``mode`` is whatever :func:`resolve_runtime_mode` resolves for *environ* --
    the same spawn-time rule, never cached -- so this cannot report a mode a
    spawn would not pick. An unusable flag is reported as ``error`` with
    ``mode`` left ``None`` rather than raised: this helper exists for
    diagnostics, and the fail-closed refusal still happens where it belongs, at
    spawn time.
    """
    mode: Optional[str]
    error: Optional[str]
    try:
        mode = resolve_runtime_mode(environ)
        error = None
    except InvalidRuntimeModeError as exc:
        mode = None
        error = str(exc)
    return {
        "mode": mode,
        "error": error,
        "registered_handles": len(_RUNTIME_HANDLES),
    }



class InvalidRuntimeModeError(ValueError):
    """``WORKER_RUNTIME_MODE`` holds a value this build does not implement."""


def resolve_runtime_mode(environ: Optional[Mapping[str, str]] = None) -> str:
    """Return the runtime mode named by *environ* (default: ``os.environ``).

    Called at spawn time (§10) and never memoised, so flipping the flag
    affects the next spawn without a restart. ``environ`` is injectable so the
    resolution rule can be tested without mutating the process environment.

    Absent -> :data:`DEFAULT_RUNTIME_MODE` (``process``, per C62). Anything
    present that is not exactly :data:`MODE_THREAD` or :data:`MODE_PROCESS` ->
    :class:`InvalidRuntimeModeError` (fail closed: no trimming, no case folding,
    no empty-string-as-default).
    """
    source: Mapping[str, str] = os.environ if environ is None else environ
    raw = source.get(WORKER_RUNTIME_MODE_ENV)
    if raw is None:
        return DEFAULT_RUNTIME_MODE
    if raw in RUNTIME_MODES:
        return raw
    raise InvalidRuntimeModeError(
        f"{WORKER_RUNTIME_MODE_ENV}={raw!r} is not one of {RUNTIME_MODES}; "
        "refusing to guess a runtime mode (unset the variable to get the "
        f"{DEFAULT_RUNTIME_MODE!r} default)"
    )


def worker_is_live(worker: Any) -> bool:
    """Whether *worker* has a reachable body right now (best-effort predicate).

    The ONE liveness predicate for both runtime modes, because the two modes
    keep their bodies in different places and ``is_alive()`` answers about only
    the wrong one of them for a process-mode worker:

    1. **Not stamped for process mode** -- the historical reading, byte for byte:
       the worker's own ``is_alive()``. A worker with no ``is_alive`` at all
       (a duck-typed stand-in) reads as LIVE, and a probe that raises reads as
       LIVE, because this branch is the pre-existing behaviour and "I could not
       ask" must stay "nothing has changed" for every caller that used to
       assume a registered worker was alive. Fails OPEN.

    2. **Stamped for process mode with NO handle** -- ``False``. The stamp
       is the supervisor's own record that this worker's body lives in another
       interpreter (:class:`WorkerRuntimeHandle` is the only writer), so a
       stamped worker with no handle is a worker with no transport at all, and
       therefore no reachable body. There is nothing to probe and nothing to
       wait for. Fails CLOSED.

    3. **Stamped for process mode WITH a handle** -- the handle's
       :attr:`WorkerRuntimeHandle.alive`, compared by IDENTITY against
       ``False``: only ``False`` is evidence of death. ``None`` ("no child
       built yet", or a probe that could not be taken) is treated as live, so a
       worker that simply has not been dispatched yet is never reported dead.
       Fails OPEN.

    The two fail-open directions are not slack: mis-reporting a live worker as
    dead makes it unresolvable and unaddressable, which is the bug this
    predicate exists to fix; mis-reporting a dead one as live costs one failed
    dispatch, which the dispatch fence already reports honestly.

    Never raises.
    """
    mode = getattr(worker, "_runtime_mode", None)
    # Only an EXACT ``MODE_PROCESS`` stamp may take the process branch. The one
    # production writer (``WorkerRuntimeHandle.__init__``) refuses every value
    # outside ``RUNTIME_MODES``, so anything else read here -- absent, thread, a
    # duck-typed stand-in, a ``MagicMock`` attribute nobody assigned, a stamp
    # from a build this one does not implement -- is NOT evidence of a child
    # body and must degrade to the historical reading below.
    if mode != MODE_PROCESS:
        # Historical reading: the in-process thread is (or was) the body.
        probe = getattr(worker, "is_alive", None)
        if not callable(probe):
            return True
        try:
            return bool(probe())
        except Exception:  # noqa: BLE001 - "could not ask" is not "it died"
            return True
    handle = getattr(worker, "_runtime_handle", None)
    if handle is None:
        # Stamped process, no transport => no reachable body.
        return False
    alive = getattr(handle, "alive", None)
    # Identity, not truthiness: ``None`` is "child not built yet" and fails
    # OPEN; ``False`` is the only death evidence.
    return alive is not False


#: What :meth:`WorkerRuntimeHandle.state` reports when it has neither a cached
#: frame nor a readable ``status.json`` mirror. A status no worker can be in,
#: so "I cannot see this worker" is never mistaken for a real state -- the same
#: reasoning that keeps ``stopped`` out of :data:`CANCEL_TERMINAL_STATUSES`.
UNKNOWN_WORKER_STATUS = "unknown"


def cached_frame_age_seconds(
    frame_at: Optional[float], *, now: Optional[float] = None
) -> Optional[float]:
    """Age in seconds of the last frame received from a worker runtime.

    The supervisor-side half of D1: ONE function, taking a timestamp rather
    than a worker object. ``worker_thread._heartbeat_summary``,
    ``worker_manager._heartbeat_age`` and ``worker_lifecycle._heartbeat_age``
    all need a ``WorkerThread`` -- which the supervisor does not have for a
    worker whose body runs in another OS process.

    *frame_at* is one of the two epoch timestamps
    :meth:`WorkerRuntimeHandle.on_frame` caches -- ``Heartbeat.at`` parsed to
    UTC epoch seconds (:func:`heartbeat_age_seconds`) or the supervisor's own
    receipt time (:func:`frame_arrival_age_seconds`). ``None`` (nothing cached
    yet) answers ``None``: absence of evidence is not an age, and 0.0 would
    claim we just heard from a worker we have never heard from.

    Pure in its arguments; the only impurity is the clock read supplying
    *now*. Clock skew (or a caller's slightly-behind *now*) clamps to 0.0
    rather than going negative.

    Kept as the one primitive the two wrappers below share: the arithmetic is
    identical and only the QUESTION differs, so the difference belongs in the
    names and their docstrings rather than in two copies of ``max(0.0, ...)``.
    """
    if frame_at is None:
        return None
    try:
        reference = time.time() if now is None else float(now)
        return max(0.0, reference - float(frame_at))
    except (TypeError, ValueError):
        return None


def heartbeat_age_seconds(
    at: Optional[float], *, now: Optional[float] = None
) -> Optional[float]:
    """How long since the worker SAID it ticked (D1, primary reading).

    *at* is ``Heartbeat.at`` parsed to UTC epoch seconds -- the child's own
    statement of when it last ran a tick -- so this answers, for a worker whose
    thread the supervisor cannot see, the question
    ``worker_thread._heartbeat_summary`` / ``worker_manager._heartbeat_age`` /
    ``worker_lifecycle._heartbeat_age`` answer for a ``WorkerThread`` in
    process.

    Why this one is primary, and why the other one is kept rather than
    collapsed into it: the supervisor and the runtime child are two processes
    on the same host, so ``datetime.now(timezone.utc)`` is the same clock on
    both sides to within microseconds and ``at`` can be believed. The one
    failure it has is a clock STEP (NTP) landing between the child writing
    ``at`` and the supervisor comparing it, which makes a live worker read as
    stale or a stale one read as fresh -- and that is precisely the case
    :func:`frame_arrival_age_seconds` cannot get wrong, because receipt time
    never leaves this machine's own clock. One reading, one blind spot; the
    pair covers each other, so both stay.

    ``None`` in, ``None`` out: no heartbeat yet is not an age of zero.
    """
    return cached_frame_age_seconds(at, now=now)


def frame_arrival_age_seconds(
    received_at: Optional[float], *, now: Optional[float] = None
) -> Optional[float]:
    """How long since frames ARRIVED (D1, NTP-jump backstop).

    *received_at* is the supervisor's own receipt time -- the clock no child
    can influence, and the one that keeps ticking when the child's does not.
    It moves for any accepted frame, not only a heartbeat, so it says "the
    transport is delivering" rather than "the worker is ticking"; the two
    agree unless a clock step sits between them, which is the single case
    :func:`heartbeat_age_seconds` cannot see.

    ``None`` in, ``None`` out: no frame yet is not an age of zero.
    """
    return cached_frame_age_seconds(received_at, now=now)


def _epoch_seconds_from_iso8601(value: Any) -> Optional[float]:
    """UTC epoch seconds for an ISO-8601 timestamp, or ``None`` if unreadable.

    The same idiom ``worker_manager._heartbeat_age`` and
    ``worker_lifecycle._heartbeat_age`` already apply to a ``WorkerThread``:
    ``datetime.fromisoformat``, then "naive means UTC". ``Heartbeat.at``
    carries the very string ``WorkerThread.last_heartbeat`` holds -- written
    into ``status.json`` as TEXT -- so whatever parses there parses here,
    including the trailing ``Z`` Python 3.11+ accepts.

    ``None`` instead of an exception: this is called from
    :meth:`WorkerRuntimeHandle.on_frame`, which runs on the socket read loop
    and has to survive a timestamp it cannot read. A caller can tell "no
    heartbeat yet" from "heartbeat we could not date" only by which slot it
    passed in -- both are ``None``, and a guess here would be worse than the
    ignorance.
    """
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _epoch_or_none(value: Any) -> Optional[int]:
    """*value* only if it is genuinely an incarnation epoch, else ``None``.

    The SAME rule the worker registry applies to its own ``epoch=`` arguments
    (``WorkerRegistry._coerce_epoch``), imported rather than copied: an epoch
    this module believes is real while the registry believes it is absent
    would make the fence compare against a number no mutation ever recorded.
    ``bool`` is excluded on purpose -- ``True`` is an ``int`` in Python and
    would silently mean epoch 1.
    """
    from tools.workspace.worker_registry import _coerce_epoch

    return _coerce_epoch(value)


def _parent_global_event_bus() -> Optional[Any]:
    """This process' module-level ``EventBus``, or ``None`` if it has none.

    Resolved through the module on every call (a deferred import, like the rest
    of this module's cross-package imports) so the bus a test or a host swaps
    in is the one forwarded ``global``-stream events land on -- a module-level
    ``from ... import`` here would freeze whatever existed at import time.
    """
    try:
        from agent.events import global_event_bus
    except Exception:  # noqa: BLE001 - no bus, no forwarding, still a handle
        return None
    return global_event_bus


def _revive_event(
    frame: Event, warn: Optional[Callable[[str], None]] = None
) -> Optional[Any]:
    """Rebuild the typed event the child dumped into ``frame.data`` (§4.4).

    ``worker_runtime_main`` frames ``event.model_dump(mode="json")``, i.e. the
    WHOLE event -- ``type`` / ``metadata`` / ``data`` -- because a subscriber on
    this side is registered per ``EventType``: handing it the raw dict would
    make ``event.type`` a string and miss every subscription it has.
    ``create_event`` is the one constructor that maps the type and revalidates
    the payload, so an event it refuses is one this side could not have
    represented anyway and is dropped rather than invented.
    """
    def _drop(reason: str) -> None:
        """Report a refused frame, through the handle's warn-once gate if any."""
        if warn is None:
            _LOGGER.warning("worker event forwarding: %s", reason)
        else:
            warn(reason)

    dumped = frame.data if isinstance(frame.data, dict) else None
    if not dumped:
        _drop(f"dropped event {frame.event_type!r}: the frame carried no event payload")
        return None
    try:
        from agent.events import create_event
    except Exception as exc:  # noqa: BLE001 - no events module, no forwarding
        _drop(
            f"dropped event {frame.event_type!r}: the events module is "
            f"unavailable ({type(exc).__name__}: {exc})"
        )
        return None
    metadata = dumped.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
    payload = dumped.get("data")
    if not isinstance(payload, dict):
        payload = {}
    try:
        return create_event(
            dumped.get("type") or frame.event_type,
            payload,
            source=metadata.get("source") or "worker_runtime",
            session_id=metadata.get("session_id"),
            turn=metadata.get("turn"),
        )
    except Exception as exc:  # noqa: BLE001 - reported, never raised
        _drop(
            f"dropped event {frame.event_type!r}: create_event refused it "
            f"({type(exc).__name__}: {exc})"
        )
        return None


class StaleWorkerFence(RuntimeError):
    """This handle's incarnation is gone; it must not dispatch again.

    The invariant: a handle speaks for exactly ONE incarnation. Once a
    successor owns the worker key -- proven by an epoch that moved, or by a
    dead body, or by a newer epoch in the registry -- the handle is a leftover
    of the past and any query sent through it would reach either a corpse or
    the successor's queue under the predecessor's identity. Neither is a
    dispatch; both are lost work wearing a reply.

    A ``RuntimeError`` and not a ``ValueError``: nothing about the ARGUMENTS
    is wrong, the world moved. ``expected_epoch`` is what the handle was built
    for, ``observed_epoch`` what it found (``None`` when the observation was
    not an int, e.g. a body that cannot say).

    Fail open on absence, closed on evidence: an unreadable or missing epoch
    is NOT staleness, because a build with no incarnation identity at all is
    the shipped state -- so only a positively established successor raises.
    """

    def __init__(
        self,
        message: str,
        *,
        expected_epoch: Optional[int] = None,
        observed_epoch: Optional[int] = None,
    ) -> None:
        super().__init__(message)
        self.expected_epoch = expected_epoch
        self.observed_epoch = observed_epoch


class WorkerBodyNotStopped(RuntimeError):
    """A stop could not VERIFY that the worker's OS body died.

    Raised by verbs that cannot report a verdict of their own -- ``detach``
    returns nothing by contract -- so a body nobody could confirm dead would
    otherwise be a silent success. The runtime reference is retained and the
    incident is logged at ERROR (``WORKER-STOP-UNVERIFIED``) before this is
    raised: a stop that cannot verify death must never report a stop.
    """


def _new_request_id() -> str:
    """A fresh ``request_id`` for a supervisor-originated frame (§4.9)."""
    import uuid

    return uuid.uuid4().hex


class _CollectingOutbox:
    """The ``.put()``-only outbox the child-side config handler expects (§4.9).

    ``worker_runtime_main._handle_config_update`` writes its answer with
    ``outbox.put(...)`` and does not care where it goes. In thread mode there is
    no socket to write to, so this collects the frame(s) for the caller to read
    back -- which is what lets the in-process handle reuse the exact handler the
    child process runs instead of a second copy of the semantics.
    """

    def __init__(self) -> None:
        self._frames: list[Any] = []

    def put(self, frame: Any) -> None:
        self._frames.append(frame)

    def pop_config_ack(self) -> Optional[Any]:
        """The first :class:`ConfigAck` collected, or ``None`` if there was none."""
        from tools.workspace.worker_runtime_protocol import ConfigAck

        for frame in self._frames:
            if isinstance(frame, ConfigAck):
                return frame
        return None


class WorkerRuntimeHandle:
    """The supervisor's view of one worker runtime (S2: thread or process).

    Construct one per worker *instance* (D1) around the ``WorkerThread`` that
    already exists -- the handle never constructs or starts a thread itself,
    so ``run()``, the fence, ``_turn_cancel`` and every other in-process
    invariant stay exactly as they are (§3.3, D7).
    """

    def __init__(
        self,
        worker: Any,
        *,
        mode: str,
        session_id: Optional[str] = None,
        worker_name: Optional[str] = None,
        instance_id: Optional[int] = None,
        workspace_id: Optional[str] = None,
    ) -> None:
        # No default for ``mode``, deliberately: a default does not make
        # the mode *known*, it makes it *guessed*. A caller that forgets must
        # fail here, at construction, instead of having its worker silently
        # declared a thread-mode worker that every reader then believes.
        if mode not in RUNTIME_MODES:
            raise InvalidRuntimeModeError(
                f"mode must be one of {RUNTIME_MODES}, got {mode!r}"
            )
        self._worker = worker
        self._mode = mode
        # C3-1: stamp the mode on the object this handle speaks for. A process
        # mode handle is the supervisor of a body that lives in a child
        # interpreter, so ``WorkerThread.start`` must not run a second body next
        # to it; the child carries ``is_runtime_child`` and starts regardless.
        # Thread mode is stamped too and still starts its one in-process body.
        try:
            worker._runtime_mode = mode
        except (AttributeError, TypeError):  # a read-only stand-in
            pass
        # S7a-2: the incarnation this handle speaks for, captured ONCE here.
        # A handle is the supervisor's memory of one incarnation, so re-reading
        # the live attributes on every dispatch would let it silently become
        # the successor's handle. Explicit arguments win (S7a-3 will pass the
        # identity it already knows); otherwise the worker answers for itself,
        # and anything it cannot answer stays ``None`` -- "unknown", never a
        # guess. The epoch goes through the registry's int-not-bool rule so a
        # duck-typed or mocked ``_generation`` becomes unknown instead of a
        # truthy object that would compare unequal to every real epoch.
        self._session_id = (
            session_id if session_id is not None
            else getattr(worker, "session_id", None)
        )
        self._worker_name = (
            worker_name if worker_name is not None
            else getattr(worker, "worker_name", None) or getattr(worker, "name", None)
        )
        self._instance_id = (
            instance_id if instance_id is not None
            else getattr(worker, "instance_id", None)
        )
        # S2: the workspace axis of the registry key, captured with the rest of
        # the identity and for the same reason -- the handle must be able to
        # name the workspace this incarnation belongs to at registration time.
        # Stored as given: ``None`` means "unknown", never a default and never a
        # path-derived guess, because a wrong workspace is worse than a visible
        # hole (an unfilterable key is exactly what ``make_key`` refuses).
        self._workspace_id = workspace_id
        self._epoch = _epoch_or_none(getattr(worker, "_generation", None))
        # Process mode is built lazily: constructing a handle must not spawn an
        # OS process (§7), so the runtime spec and the runtime itself stay
        # ``None`` until the first ``dispatch_query`` asks for them.
        self._spec: Optional[dict] = None
        self._process_runtime: Optional[Any] = None
        # Whether a start was ever ATTEMPTED, and what it raised. Both are
        # evidence, and their absence is not: a handle that never tried has no
        # body *yet*, while one that tried and failed has no body at all (see
        # ``alive``). Recorded here rather than on the runtime because the
        # runtime may not exist -- the failure is what stopped it existing.
        self._process_start_attempted = False
        self._process_start_error: Optional[str] = None
        # S4: what the last frame from a process-mode worker said, and the two
        # clocks it carried (D1). Filled by ``on_frame``; ``state`` reads the
        # state cache before it falls back to the ``status.json`` mirror.
        self._last_worker_state: Optional[WorkerState] = None
        # S4b: the last ``event`` a process-mode worker published, verbatim.
        # The LAST one only -- a cache is not a queue: no consumer reads a
        # backlog here yet, and an unbounded buffer with no drain would be a
        # leak with a nicer name.
        self._last_event: Optional[Event] = None
        # ``Heartbeat.at`` as UTC epoch seconds -- when the worker says it
        # ticked (``heartbeat_age_seconds``).
        self._last_heartbeat_at: Optional[float] = None
        # Local receipt time of the last accepted frame of EITHER kind -- when
        # the transport last delivered (``frame_arrival_age_seconds``). Two
        # slots because they answer two questions; see ``on_frame``.
        self._last_received_at: Optional[float] = None
        # S8: the parent-side half of the event seam. A process-mode worker
        # publishes on its OWN bus in the CHILD process, which the bridge can
        # never resolve; this is the bus the forwarded ``worker``-stream events
        # are republished onto in the parent, keyed by the very identity the
        # bridge resolves with. Built and REGISTERED here, at construction, and
        # not on the first event: the lookup runs while the forwarded
        # ``worker_spawned`` is being published, so a bus registered any later
        # would lose that worker's whole event stream for its lifetime.
        # ``MODE_THREAD`` is left alone -- the in-process body registers its
        # real bus inside ``WorkerThread.run`` and must keep doing exactly that
        # (§11.1).
        self._event_bus: Optional[Any] = None
        if mode == MODE_PROCESS:
            self._event_bus = self._register_parent_event_bus()
        # S8: a dropped forwarded event is a bug the operator has to see, so the
        # failure paths warn at WARNING -- but a sick event type arrives on
        # every turn, so each KIND warns ONCE per handle. Two booleans, not a
        # counter: the question is "has this been reported for this
        # incarnation", and the answer never needs to change back.
        self._revive_failure_logged = False
        self._republish_failure_logged = False

    @classmethod
    def spawn(
        cls,
        worker: Any,
        *,
        environ: Optional[Mapping[str, str]] = None,
        session_id: Optional[str] = None,
        worker_name: Optional[str] = None,
        instance_id: Optional[int] = None,
    ) -> "WorkerRuntimeHandle":
        """Build a handle using the mode in force *now* (§10, D11).

        This is the spawn-time seam: the flag is read here and nowhere else,
        so "read at spawn time" is a property of the call graph rather than a
        convention. In S2 ``process`` resolves to a handle that spawns its
        runtime on the first ``dispatch_query``, so spawning a handle still
        drives nothing (§7).

        The three identity arguments are passed straight through to
        ``__init__`` and resolved there, once: a caller that knows the worker's
        ``(session, name, instance)`` can hand it over in the same call that
        picks the mode, instead of constructing a handle and correcting it
        afterwards.
        """
        return cls(
            worker,
            mode=resolve_runtime_mode(environ),
            session_id=session_id,
            worker_name=worker_name,
            instance_id=instance_id,
        )

    @property
    def mode(self) -> str:
        """The mode this handle was built in."""
        return self._mode

    @property
    def alive(self) -> Optional[bool]:
        """Whether the body this handle speaks for is still there.

        Three possible answers, and the third one is the point: ``True`` and
        ``False`` are evidence, ``None`` is the ABSENCE of evidence -- "this
        handle cannot see the body" -- and is never to be read as death.

        Thread mode asks the worker's own ``is_alive()``, because in thread
        mode the worker's ``run()`` loop IS the body.

        Process mode asks the child runtime, and only if one has been built.
        ``None`` there means "no child yet" -- the runtime is created lazily by
        :meth:`_ensure_process_runtime` on the first ``dispatch_query`` (§7),
        and a liveness probe must never be the thing that spawns an OS process.
        The same reasoning as :meth:`_assert_current` applies: a handle with no
        runtime yet has not lost anything.

        ``is_alive()`` is meaningless for this handle as a whole, which is why
        the property exists instead of callers reaching through it. Under
        ``MODE_PROCESS`` the supervisor's ``WorkerThread`` is *deliberately
        never started* (C3-1: ``WorkerThread.start`` returns early so no second
        body runs beside the child), so its ``is_alive()`` is ``False`` for a
        worker whose child is perfectly healthy. Asking it would answer a
        question about the wrong body and report every process-mode worker
        dead.

        Never raises: a probe that explodes is indistinguishable, from here,
        from a probe that could not be taken, and ``None`` says exactly that.
        """
        if self._mode == MODE_THREAD:
            probe = getattr(self._worker, "is_alive", None)
            if not callable(probe):
                return None
            try:
                return bool(probe())
            except Exception:  # noqa: BLE001 - an unanswerable probe is no answer
                return None
        runtime = self._process_runtime
        if runtime is None:
            # An ATTEMPTED start that FAILED is not the same as no start: the
            # supervisor went looking for a body and came back with an error,
            # so this handle's child never existed. ``False`` here is what
            # stops a dead process-mode worker from being reported as merely
            # unseen -- and what lets a caller act on the recorded error
            # instead of retrying a dispatch that cannot land.
            if self._process_start_attempted and self._process_start_error:
                return False
            # No child yet is not a dead child: building one here would spawn
            # an OS process from a probe.
            return None
        try:
            return bool(runtime.alive)
        except Exception:  # noqa: BLE001 - an unanswerable probe is no answer
            return None

    @property
    def process_start_error(self) -> Optional[str]:
        """Why the process runtime could not be started, or ``None``.

        ``'<ExceptionType>: <message>'`` from the failed
        :meth:`_ensure_process_runtime`, kept so a dispatch site can put the
        real reason into an envelope instead of the ``AttributeError``-less
        silence the unguarded IPC channel used to produce. ``None`` means no
        start failed -- which includes "no start was tried yet".
        """
        return self._process_start_error

    @property
    def epoch(self) -> Optional[int]:
        """The incarnation epoch this handle was built for; ``None`` if unknown.

        Fixed at construction and never re-derived: it is the identity the
        dispatch fence compares against, so a value that drifted with the live
        worker would make the fence agree with whatever it found.
        """
        return self._epoch

    def _register_parent_event_bus(self) -> Optional[Any]:
        """Create (or reuse) and register this worker's PARENT-side ``EventBus``.

        The bridge resolves a worker's bus with
        ``get_worker_event_bus(session_id, worker_name, instance_id)``; under
        ``MODE_PROCESS`` the worker that would have registered that bus lives in
        another interpreter, so this handle registers one on its behalf -- the
        bus :meth:`_republish_event` publishes the forwarded ``worker``-stream
        events onto.

        Reused BY IDENTITY rather than replaced: a handle built for an
        incarnation the bridge is already subscribed to must not swap the bus
        out from under those subscriptions. The registry's epoch fence keeps
        that honest -- a refusal there means a strictly newer incarnation owns
        the key, and the bus to publish onto is the one it registered.
        """
        if not self._worker_name:
            # No name, no key: a bus nobody could ever look up is a leak with
            # no reader, so a worker that cannot answer for itself gets none.
            return None
        try:
            from agent.events import EventBus
            from tools.workspace.worker_registry import WorkerRegistry
        except Exception as exc:  # noqa: BLE001 - no bus, no seam, still a handle
            _LOGGER.debug("no parent-side event bus for %r: %s", self._worker_name, exc)
            return None
        session_id = self._session_id or ""
        instance_id = 1 if self._instance_id is None else self._instance_id
        registry = WorkerRegistry.get_instance()
        try:
            existing = registry.get_event_bus(
                session_id,
                self._worker_name,
                instance_id,
                workspace_id=self._workspace_id,
            )
            if existing is not None:
                return existing
            bus = EventBus()
            registered = registry.register_event_bus(
                session_id,
                self._worker_name,
                bus,
                instance_id=instance_id,
                epoch=self._epoch,
                workspace_id=self._workspace_id,
            )
        except Exception as exc:  # noqa: BLE001 - reported, never fatal
            _LOGGER.warning(
                "could not register a parent-side event bus for %r: %s",
                self._worker_name,
                exc,
            )
            return None
        if registered is False:
            # Epoch-fenced: a strictly newer incarnation owns the key.
            return registry.get_event_bus(
                session_id,
                self._worker_name,
                instance_id,
                workspace_id=self._workspace_id,
            )
        return bus

    def _republish_event(self, frame: Event) -> None:
        """Put a forwarded event back on the parent-side bus it came from (§4.4).

        The frame's ``stream`` says WHICH bus the child published on, and only
        the frame can say it: the same event reaches the child's two buses and
        has to leave on the matching one here -- ``global`` onto this process'
        module-level bus, ``worker`` onto the per-worker bus registered at
        construction. A frame from a peer that predates the field carries no
        stream and is treated as ``global``, which is what such a peer's events
        were.

        Never raises: it runs inside :meth:`on_frame`, on the socket read loop,
        and a subscriber that blows up must not take the transport with it.
        (``EventBus.publish`` already contains its own subscribers; this
        contains everything else.)
        """
        try:
            stream = getattr(frame, "stream", None) or EVENT_STREAM_GLOBAL
            event = _revive_event(frame, self._warn_revive_failure)
            if event is None:
                return
            if stream == EVENT_STREAM_WORKER:
                bus = self._event_bus
            else:
                bus = _parent_global_event_bus()
            if bus is None:
                return
            bus.publish(event)
        except Exception as exc:  # noqa: BLE001
            self._warn_republish_failure(
                f"dropped event {getattr(frame, 'event_type', '?')!r}: republishing "
                f"it failed ({type(exc).__name__}: {exc})"
            )

    def _warn_revive_failure(self, reason: str) -> None:
        """Report the first revive failure for this handle, once (§4.4)."""
        if self._revive_failure_logged:
            return
        self._revive_failure_logged = True
        _LOGGER.warning(
            "worker event forwarding: %s (worker=%r, session_id=%r, "
            "instance_id=%r; reported once per handle)",
            reason,
            self._worker_name,
            self._session_id,
            self._instance_id,
        )

    def _warn_republish_failure(self, reason: str) -> None:
        """Report the first republish failure for this handle, once (§4.4)."""
        if self._republish_failure_logged:
            return
        self._republish_failure_logged = True
        _LOGGER.warning(
            "worker event forwarding: %s (worker=%r, session_id=%r, "
            "instance_id=%r; reported once per handle)",
            reason,
            self._worker_name,
            self._session_id,
            self._instance_id,
        )

    def _fence_message(
        self,
        reason: str,
        *,
        observed: Optional[int],
        recovery: Optional[str] = None,
    ) -> str:
        """Describe *reason* with this handle's identity and both epochs."""
        message = (
            f"worker runtime handle is stale: {reason} "
            f"(session_id={self._session_id!r}, "
            f"worker_name={self._worker_name!r}, "
            f"instance_id={self._instance_id!r}, "
            f"expected epoch={self._epoch!r}, "
            f"observed epoch={'unknown' if observed is None else observed!r})"
        )
        if recovery is None:
            return message
        return f"{message}; recovery: {recovery}"

    def _assert_current(self) -> None:
        """Raise :class:`StaleWorkerFence` if this handle's incarnation is gone.

        A handle speaks for exactly ONE incarnation, so before it touches the
        worker it checks the three things that can prove that incarnation is
        no longer the live one (S7a-2):

        1. **epoch drift** -- the worker now reports a different
           ``_generation`` than the one latched at construction;
        2. **death** -- the body this handle supervises is gone, so no
           dispatch can ever be answered (see below for what counts);
        3. **a successor in the registry** -- the registry has recorded a
           higher epoch for this ``(session_id, worker_name)`` pair, i.e. the
           replacement was announced even if this object cannot see it.

        Death evidence is *mode dependent*, and getting this wrong is not a
        detail -- it silently disabled process mode. ``WorkerThread.is_alive()``
        reports on the thread's own ``run()`` loop, so it is evidence only in
        **thread** mode, where that loop *is* the worker body. In **process**
        mode the supervisor thread is deliberately never started (``start()``
        returns early: ``WorkerThread.start`` refuses to run a second body next
        to a child interpreter), so ``is_alive()`` answers ``False`` for the
        whole life of a perfectly healthy worker. Treating that as death made
        every handle verb -- ``dispatch_query``, ``_ensure_process_runtime``
        and therefore stop/pause/resume/kill -- raise
        :class:`StaleWorkerFence` against a live child: a fence that fenced out
        the only route to the body. In process mode the body is the child, so
        the evidence is the child: a runtime that was built and is no longer
        alive. A runtime that was never built yet is **not** death (it is
        spawned lazily at the first verb), and a handle that never supervised a
        child never acquires the evidence.

        Absence of evidence is never a fence: a worker that reports no epoch,
        has no ``is_alive``, or matches no registry entry passes. That keeps
        the check fail-open for hand-built doubles and for the window before
        S7a-3 registers anything, and it is why only *positive* evidence
        raises. Any other exception raised while checking is a bug in the
        check rather than evidence about the incarnation, so it is logged at
        DEBUG and the call proceeds.

        A refusal names the recovery action (``force=True`` starts a fresh
        incarnation) because an epoch comparison alone told the operator nothing
        and cost real turns; the fence still refuses, and nothing about it
        recovers automatically.
        """
        try:
            worker = self._worker
            expected = self._epoch
            observed = _epoch_or_none(getattr(worker, "_generation", None))
            if (
                isinstance(expected, int)
                and isinstance(observed, int)
                and expected != observed
            ):
                raise StaleWorkerFence(
                    self._fence_message(
                        "the worker's _generation moved",
                        observed=observed,
                        recovery=_STALE_WORKER_RECOVERY,
                    ),
                    expected_epoch=expected,
                    observed_epoch=observed,
                )
            if self._mode == MODE_THREAD:
                # Thread mode: the worker's own loop is the body.
                is_alive = getattr(worker, "is_alive", None)
                if callable(is_alive) and is_alive() is False:
                    raise StaleWorkerFence(
                        self._fence_message(
                            "the worker is no longer alive",
                            observed=observed,
                            recovery=_STALE_WORKER_RECOVERY,
                        ),
                        expected_epoch=expected,
                        observed_epoch=observed,
                    )
            else:
                # Process mode: the child is the body, so the child is the
                # evidence. The supervisor thread was never started on purpose
                # -- asking it ``is_alive()`` here would report a live worker
                # dead and fence out every route to it.
                runtime = self._process_runtime
                if runtime is not None and not runtime.alive:
                    raise StaleWorkerFence(
                        self._fence_message(
                            "the worker's runtime process is no longer alive",
                            observed=observed,
                            recovery=_STALE_WORKER_RECOVERY,
                        ),
                        expected_epoch=expected,
                        observed_epoch=observed,
                    )
            from tools.workspace.worker_registry import stored_epoch_for

            stored = stored_epoch_for(self._session_id, self._worker_name)
            if isinstance(stored, int) and (expected is None or stored > expected):
                raise StaleWorkerFence(
                    self._fence_message(
                        "the registry has recorded a newer epoch",
                        observed=stored,
                        recovery=_STALE_WORKER_RECOVERY,
                    ),
                    expected_epoch=expected,
                    observed_epoch=stored,
                )
        except StaleWorkerFence:
            raise
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug(
                "runtime handle fence could not be evaluated for (%r, %r): %s; "
                "treating it as no evidence",
                self._session_id,
                self._worker_name,
                exc,
            )

    def dispatch_query(self, query: str, timeout: float = 120.0) -> str:
        """Run *query* and return the reply.

        Thread mode: the reply is the return value of the same in-process
        call, which is also the "receive" half -- ``send_query`` already
        correlates on a fresh ``query_id`` and drains stale replies (D9).

        Process mode: the query becomes a ``dispatch_query`` frame, the reply
        is matched on its ``query_id`` against the ``reply`` frame (§4.8), and
        the wait happens on the pending future inside
        ``ProcessWorkerRuntime``.

        The S7a-2 fence runs first, in both modes: a handle whose incarnation
        has been replaced raises :class:`StaleWorkerFence` instead of
        dispatching into whatever now occupies the worker slot.
        """
        self._assert_current()
        if self._mode == MODE_PROCESS:
            return self._ensure_process_runtime().dispatch_query(
                query, timeout=timeout
            )
        return self._worker.send_query(query, timeout=timeout)

    def dispatch_query_async(
        self,
        query: str,
        *,
        timeout: float = 120.0,
        query_id: Optional[str] = None,
        on_result: Optional[Callable[[str, Any, Any], None]] = None,
    ) -> str:
        """Submit *query* without waiting for the answer; return its id.

        The non-blocking half of :meth:`dispatch_query`, and the transport the
        submission routes need: a caller that queues work and returns a job
        handle must not sit on the reply, but it must still reach the *body*.

        *Process mode*: the query becomes a ``dispatch_query`` frame and the
        reply is matched on *query_id* by ``ProcessWorkerRuntime`` (§4.8).
        *on_result* fires exactly once, on the runtime's daemon waiter thread,
        and is the only channel a reply can take -- the correlation table
        consumes the frame.

        *Thread mode*: the query goes through the same bookkept FIFO appender
        (``enqueue_query``) the submission paths always used, so *on_result*
        never fires -- the report is the in-process event stream the body
        already publishes (WORKER_PARTIAL_RESULT / WORKER_COMPLETED), which
        the job registry consumes directly. Documented rather than emulated:
        inventing a second report path in thread mode would make the same job
        complete twice.

        The S7a-2 fence runs first, in both modes, exactly as in
        :meth:`dispatch_query`: a stale handle raises instead of submitting
        into whatever now occupies the worker slot.
        """
        self._assert_current()
        if self._mode == MODE_PROCESS:
            return self._ensure_process_runtime().dispatch_query_async(
                query,
                timeout=timeout,
                query_id=query_id,
                on_result=on_result,
            )
        resolved_id = str(query_id) if query_id else uuid.uuid4().hex
        enqueue = getattr(self._worker, "enqueue_query", None)
        if callable(enqueue):
            enqueue(resolved_id, str(query))
        else:  # pragma: no cover - duck-typed thread doubles
            self._worker._input_queue.put((resolved_id, str(query), None))
        return resolved_id

    def update_config(self, config: Mapping[str, Any], *, timeout: float = 30.0) -> Any:
        """Push *config* (an ``AgentConfig`` patch) at the live worker (§4.9).

        Returns the runtime's :class:`ConfigAck` -- ``ok`` **and** ``tier``.
        ``tier`` is the answer that cannot be faked: a caller that reports
        "applied" on top of ``requires_respawn`` is reporting something this
        side never promised. This method therefore never upgrades an ack, and
        it never lets a capability gap look like success.

        Both modes go through the code that already owns the semantics, so
        there is exactly one rule for "hot swap vs. respawn":

        *Process mode*: :meth:`ProcessWorkerRuntime.update_config`. A runtime
        that did not advertise ``config_update`` in its hello raises
        :class:`WorkerRuntimeUnsupported` -- that is a capability gap, not an
        error, so it is reported as an ``ok=False`` /
        ``requires_respawn`` ack.
        *Thread mode*: ``worker_runtime_main._handle_config_update`` -- the very
        handler the child process runs -- driving the worker in-process and
        handing back its single ack through a collecting outbox.

        The S7a-2 fence runs first, exactly as in :meth:`dispatch_query`.
        """
        self._assert_current()
        request_id = _new_request_id()
        if self._mode == MODE_PROCESS:
            from tools.workspace.worker_runtime_process import (
                WorkerRuntimeUnsupported,
            )
            from tools.workspace.worker_runtime_protocol import (
                CONFIG_TIER_REQUIRES_RESPAWN,
                ConfigAck,
            )

            try:
                return self._ensure_process_runtime().update_config(
                    dict(config), timeout=timeout
                )
            except WorkerRuntimeUnsupported as exc:
                return ConfigAck(
                    request_id=request_id,
                    ok=False,
                    tier=CONFIG_TIER_REQUIRES_RESPAWN,
                    status=str(exc)[:200],
                )

        from tools.workspace.worker_runtime_main import _handle_config_update
        from tools.workspace.worker_runtime_protocol import (
            CONFIG_TIER_REQUIRES_RESPAWN,
            ConfigAck,
            ConfigUpdate,
        )

        outbox = _CollectingOutbox()
        _handle_config_update(
            self._worker,
            outbox,
            ConfigUpdate(request_id=request_id, config=dict(config)),
        )
        ack = outbox.pop_config_ack()
        if ack is None:
            # A handler that answered nothing is NOT success: say so.
            return ConfigAck(
                request_id=request_id,
                ok=False,
                tier=CONFIG_TIER_REQUIRES_RESPAWN,
                status="worker runtime produced no config_ack",
            )
        return ack

    def _ensure_process_runtime(self) -> Any:
        """Spawn the process runtime on first use, then reuse it (§7).

        Lazy on purpose: a handle is cheap to build and ``spawn`` must not
        drive the worker, so the ``spawn`` plus hello handshake happen here,
        once, at the first call that actually needs a runtime.

        ``epoch`` is taken from the worker's ``_generation`` so the child can
        report which incarnation it believes it is serving in
        ``Hello.epoch_seen`` (§4.4).

        The S7a-2 fence is re-evaluated on *every* call, not only the one that
        builds the runtime: that is what makes the control verbs routing
        through here (:meth:`stop`, :meth:`pause`, :meth:`resume`,
        :meth:`kill`, :meth:`cancel`) raise :class:`StaleWorkerFence` rather
        than act on a successor, and it means a stale handle cannot build a
        *second* :class:`ProcessWorkerRuntime` either.
        """
        self._assert_current()
        if self._process_runtime is None:
            from tools.workspace.worker_runtime_process import (
                ProcessWorkerRuntime,
                spec_from_worker,
            )

            self._spec = spec_from_worker(
                self._worker, epoch=getattr(self._worker, "_generation", 0)
            )
            self._process_start_attempted = True
            try:
                runtime = ProcessWorkerRuntime(self._spec, on_frame=self.on_frame)
                runtime.start()
                # The child exists from here on: it is registered WITH its
                # handle in the same step, or this raises and the spawn is
                # refused (no half-registered instance, no unowned child).
                _register_live_child(self._worker, self._worker_name, runtime)
            except Exception as exc:  # noqa: BLE001 - recorded, then re-raised
                # Recorded BEFORE re-raising: the caller may well swallow the
                # exception (dispatch sites mirror it into an envelope), and a
                # failure nobody remembers is a failure reported as "unknown".
                # Re-raised all the same -- the verdict belongs to this handle,
                # the decision belongs to the caller.
                self._process_start_error = f"{type(exc).__name__}: {exc}"
                raise
            self._process_start_error = None
            self._process_runtime = runtime
        return self._process_runtime

    def state(self) -> WorkerState:
        """The worker's observable state, in the §4.4 ``worker_state`` shape.

        Filled from the thread's live attributes rather than from
        ``status.json``: the file is the supervisor's mirror of this state, and
        reading the mirror back would make a stale file indistinguishable from
        a stale worker. ``paused_manually`` has no attribute of its own -- it
        is derived from ``_manual_only_pause`` by design (see
        ``WorkerThread.__init__``).

        Process mode has no such attributes to read here, so it answers in
        two steps: the frame cache (filled by :meth:`on_frame`) first, then the
        ``status.json`` mirror the worker writes -- the same file
        ``worker_thread.py`` itself falls back to. Cache before file because
        the cache is what the worker actually reported; the file is a mirror
        that may lag. Neither available is not an error: it is
        :data:`UNKNOWN_WORKER_STATUS`, a status no worker can be in, so "I
        cannot see this worker" is never mistaken for a real one.
        """
        if self._mode == MODE_PROCESS:
            cached = self._last_worker_state
            if cached is not None:
                return cached
            return self._mirrored_state()
        worker = self._worker
        return WorkerState(
            status=worker.status,
            current_task=worker.current_task,
            error=worker.error,
            paused_manually=bool(worker._manual_only_pause),
        )

    def substrate(self) -> Dict[str, Any]:
        """What this handle is made of -- read-only, and never forks.

        A self-check, not a control verb: it answers the six substrate
        questions about a live worker WITHOUT driving it -- the mode the handle
        was built in, whether a child runtime object exists, the child's pid,
        whether that child is alive, this process's pid, and whether the child
        turns out to be this very process (``same_process``).

        Deliberately does NOT call :meth:`_ensure_process_runtime`: that forks
        a child simply in order to describe one, and a self-check must never
        change what it is measuring. A process-mode handle that has not been
        dispatched into therefore reports ``child_exists=False`` -- the truthful
        answer, not a missing one.

        ``child_pid``, ``child_alive`` and ``same_process`` are ``None`` when
        there is no child process to speak of (thread mode, always; process
        mode, before the first dispatch): ``same_process`` is a comparison
        against ``parent_pid``, and with no child there is nothing to compare.
        """
        parent_pid = os.getpid()
        runtime = self._process_runtime
        child_pid: Optional[int] = None
        child_alive: Optional[bool] = None
        if runtime is not None:
            try:
                child_pid = runtime.pid
                child_alive = runtime.alive
            except Exception as exc:  # noqa: BLE001 - a self-check never raises
                _LOGGER.debug(
                    "runtime substrate for (%r, %r) could not read the child "
                    "process: %s; reporting it as unknown",
                    self._session_id,
                    self._worker_name,
                    exc,
                )
                child_pid = None
                child_alive = None
        return {
            "runtime_mode": self._mode,
            "child_exists": runtime is not None,
            "child_pid": child_pid,
            "child_alive": child_alive,
            "parent_pid": parent_pid,
            "same_process": None if child_pid is None else child_pid == parent_pid,
        }

    def on_frame(self, frame: Any) -> None:
        """Cache what the last frame told us about the worker (S4, D1).

        The supervisor-side half of the frame seam: whatever arrives from a
        process-mode worker passes through here, and :meth:`state` answers
        from the cache before it falls back to the ``status.json`` mirror.

        Three frame kinds are dispatched -- ``WorkerState`` refreshes the state
        cache, ``Heartbeat`` refreshes the heartbeat timestamp, ``Event``
        refreshes the last-event cache -- and anything else is ignored: a frame
        kind this stage does not know is not an error, it is simply not ours to
        interpret.

        Two clocks are cached, because D1 asks two questions and they do not
        have the same answer on the same frame:

        * ``_last_heartbeat_at`` -- ``Heartbeat.at`` parsed to UTC epoch
          seconds, i.e. when the WORKER says it ticked. The primary liveness
          reading (:func:`heartbeat_age_seconds`): both processes are on the
          same host, so the clocks agree to microseconds.
        * ``_last_received_at`` -- local receipt time, refreshed by BOTH frame
          kinds, i.e. when the TRANSPORT last delivered
          (:func:`frame_arrival_age_seconds`). The backstop for the one case
          ``at`` can lie about, a clock step between the child writing ``at``
          and the supervisor reading it.

        A ``Heartbeat.at`` that will not parse caches ``None`` rather than a
        guess; the arrival time is still recorded, so a malformed timestamp
        costs the ``at`` reading and nothing else.

        Never raises, does no I/O, takes no lock and calls nothing back into
        the worker: this runs on the socket read loop, and a frame that
        surprises us must not be able to take the transport down.
        ``Heartbeat`` has a producer as of S6b: the child side installs an
        outbox-backed sink in ``worker_runtime_main``, so process mode emits one
        on every ``_heartbeat_tick`` and this branch is what keeps
        ``heartbeat_age_seconds`` answerable. ``Event`` is the
        other kind with a producer today (S4b): the child forwards every event it
        publishes, so this branch is where a forwarder reads one without
        touching the socket -- cached as the last event AND republished onto the
        parent bus the frame's ``stream`` names (:meth:`_republish_event`),
        because a cache is not a delivery (§4.4).
        """
        try:
            if isinstance(frame, WorkerState):
                self._last_worker_state = frame
            elif isinstance(frame, Heartbeat):
                self._last_heartbeat_at = _epoch_seconds_from_iso8601(frame.at)
            elif isinstance(frame, Event):
                self._last_event = frame
                self._republish_event(frame)
            else:
                return
            self._last_received_at = time.time()
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("worker runtime frame was not cacheable: %s", exc)

    def _mirrored_state(self) -> WorkerState:
        """Read the worker's ``status.json`` mirror as a ``WorkerState``.

        The fallback for a handle that has received no frame yet: the worker
        writes exactly the file ``worker_thread.py`` writes, so it is the one
        description of the worker both sides already agree on. Used only under
        ``MODE_PROCESS``, and only after the frame cache misses --
        :meth:`state` prefers observed frames to a file that may lag.

        Six of the file's keys are dropped for want of a field in
        ``WorkerState`` (``last_heartbeat``, ``session_id``,
        ``current_context_tokens``, ``max_context_tokens``, ``started_at``,
        ``last_query_at``): the frame shape is the contract, and widening it
        to mirror the file would make the two disagree the other way.
        """
        path = self._status_json_path()
        if path is None:
            return WorkerState(UNKNOWN_WORKER_STATUS, None, None, False)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return WorkerState(UNKNOWN_WORKER_STATUS, None, None, False)
        if not isinstance(data, dict):
            return WorkerState(UNKNOWN_WORKER_STATUS, None, None, False)
        status = data.get("runtime_status")
        if not isinstance(status, str) or not status:
            status = UNKNOWN_WORKER_STATUS
        current_task = data.get("current_task")
        if not isinstance(current_task, str):
            current_task = None
        error = data.get("error")
        if not isinstance(error, str):
            error = None
        return WorkerState(
            status=status,
            current_task=current_task,
            error=error,
            paused_manually=bool(data.get("paused_manually")),
        )

    def _status_json_path(self) -> Optional[Path]:
        """Where this worker's status mirror lives, or ``None`` (S4).

        The same resolution ``worker_thread.py`` uses for its own fallback --
        ``<worker_dir>/status.json`` -- read through the private
        ``_worker_dir`` attribute because that is the only handle either side
        has on the directory. Absent (a stand-in worker, a test double) means
        "no mirror", not an error: the caller degrades to
        :data:`UNKNOWN_WORKER_STATUS`.
        """
        worker_dir = getattr(self._worker, "_worker_dir", None)
        if worker_dir is None:
            return None
        try:
            return Path(worker_dir) / "status.json"
        except TypeError:
            return None

    # ------------------------------------------------------------------
    # Control plane (§10)
    # ------------------------------------------------------------------

    def _reap_body(
        self,
        runtime: Any,
        *,
        grace_ms: Optional[int] = None,
        verify_ms: Optional[int] = None,
    ) -> bool:
        """Make sure the child body is GONE, and keep the reference until it is.

        The one place these verbs decide death. ``ProcessWorkerRuntime.close``
        already asserts the process is gone, so nothing here duplicates that
        check -- this REPEATS it from the outside, afterwards, because a stop
        that cannot prove the child died must not report success.

        The order, and why each step exists:

        1. ``close(grace_ms=...)`` -- the ``shutdown`` frame the child actually
           returns on, a bounded grace, then ``SIGKILL``. That frame is the
           point: ``worker_runtime_main`` leaves its loop on ``Shutdown``
           alone, so a ``control`` stop (which only PARKS a worker) would make
           a grace poll burn the full grace every single time.
        2. Poll the body every :data:`WORKER_STOP_POLL_S` for at most
           *verify_ms*, by pid: ``os.kill(pid, 0)``/``Process.is_alive()``,
           with ``ESRCH`` counting as gone.
        3. ONLY on verified death, drop ``_process_runtime``. On anything else
           the reference is RETAINED and ``WORKER-STOP-UNVERIFIED`` is logged
           at ERROR with the worker name, pid and generation, so the caller can
           refuse (``stop``/``kill`` answer ``False``, ``detach`` raises
           :class:`WorkerBodyNotStopped`).
        """
        if runtime is None:
            return True
        grace = (
            _stop_timeout_ms(WORKER_STOP_GRACE_MS_ENV, WORKER_STOP_GRACE_MS_DEFAULT)
            if grace_ms is None
            else max(int(grace_ms), 0)
        )
        verify = (
            _stop_timeout_ms(WORKER_STOP_VERIFY_MS_ENV, WORKER_STOP_VERIFY_MS_DEFAULT)
            if verify_ms is None
            else max(int(verify_ms), 0)
        )
        if _body_is_alive(runtime):
            try:
                runtime.close(grace_ms=grace)
            except Exception as exc:  # noqa: BLE001 - recorded, then re-checked
                # ``close`` asserts the process is gone, and a failed assert is
                # exactly the evidence this method exists to act on: log it and
                # VERIFY below rather than let it escape a shutdown path.
                _LOGGER.error(
                    "worker %r pid=%r generation=%r: close() raised %s: %s",
                    self._worker_name,
                    getattr(runtime, "child_pid", None),
                    getattr(self._worker, "_generation", None),
                    type(exc).__name__,
                    exc,
                )
        deadline = time.monotonic() + (verify / 1000.0)
        while _body_is_alive(runtime) and time.monotonic() < deadline:
            time.sleep(WORKER_STOP_POLL_S)
        if _body_is_alive(runtime):
            _LOGGER.error(
                "WORKER-STOP-UNVERIFIED worker=%r pid=%r generation=%r: the body "
                "outlived the shutdown frame, the grace and SIGKILL; the runtime "
                "reference is RETAINED and this stop is NOT reported as success",
                self._worker_name,
                getattr(runtime, "child_pid", None),
                getattr(self._worker, "_generation", None),
            )
            return False
        # Verified dead: the durable record goes with it, so the next boot's
        # reaper does not chase a pid that is already gone (L3).
        _forget_body_record(
            getattr(runtime, "child_pid", None),
            workspace_dir=getattr(self._worker, "workspace_dir", None),
        )
        self._process_runtime = None
        return True

    def stop(self) -> bool:
        """Stop the worker; in process mode that ENDS the body (§4.3, §5.1).

        Thread mode: ``WorkerThread.stop`` is an alias for ``detach`` and
        answers ``None``, so the verdict here is ``True`` -- an in-process call
        either returned or raised, and a thread that cannot be parked raises
        rather than declining quietly. Pausing is a different verb and still
        never kills anything.

        Process mode: the body is terminated, not parked: the ``shutdown``
        frame, a bounded grace (:data:`WORKER_STOP_GRACE_MS_DEFAULT`, overridable
        with ``TM_WORKER_STOP_GRACE_MS``), ``SIGKILL`` if it outlives the grace,
        and then a bounded verification that the pid is really gone. ``False``
        therefore means THE BODY MAY STILL BE ALIVE -- never "the runtime
        declined politely" -- and the reference has been kept so the caller can
        still reach it.

        Both modes fence: :meth:`_assert_current` runs before the mode branch, so
        a stale handle raises :class:`StaleWorkerFence` instead of stopping a
        successor.
        """
        self._assert_current()
        if self._mode == MODE_PROCESS:
            # Deliberately NOT ``_ensure_process_runtime``: that builder SPAWNS
            # a child, and a stop must never be the reason a body exists. No
            # runtime means no body, which is already the state being asked for.
            return self._reap_body(self._process_runtime)
        self._worker.stop()
        return True

    def pause(self) -> bool:
        """Pause the worker's turn loop (§4.3); see :meth:`stop`.

        Both modes fence: :meth:`_assert_current` runs before the mode branch, so
        a stale handle raises :class:`StaleWorkerFence` instead of pausing a
        successor, and process mode re-evaluates the same fence on every call
        because the verb goes through :meth:`_ensure_process_runtime`.
        """
        self._assert_current()
        if self._mode == MODE_PROCESS:
            return self._ensure_process_runtime().pause()
        # Thread mode answers the WORKER's verdict, exactly as process mode
        # answers the child's ack (``_control("pause").ok``): ``WorkerThread``
        # returns False when the body is no longer live (a stop or kill is
        # already latched), and a True here would tell the supervisor that a
        # dead worker had paused.  A legacy ``pause()`` answering ``None`` is
        # not a refusal, so it still counts as taken.
        return self._worker.pause() is not False

    def request_pause(self) -> bool:
        """Pause a worker that may be BLOCKED inside a dispatched query (§4.3).

        Deliberately NOT the same verb as :meth:`pause`.  A pause that has to
        interrupt a dispatch parked in ``future.result`` must raise the
        WAITER's latch (``_pause_requested`` on
        :class:`ProcessWorkerRuntime`) BEFORE any frame is sent, and only the
        live control plane can do that (§10); :meth:`pause` is the plain
        ack'd frame with no latch, so it cannot abandon a query in flight.

        This method exists because ``WorkerThread.pause`` asks the handle for
        exactly this name before falling back to the command file.  Without
        it that ``getattr`` found nothing, so the delivery silently degraded
        to the file alone -- which a body blocked inside a tool call never
        reads, so the pause never landed on the worker that needed it.
        """
        self._assert_current()
        if self._mode != MODE_PROCESS:
            # Thread mode has no control plane beside the query stream: the
            # caller's own ``_pause_event`` IS the pause, and there is no
            # parked waiter in this process to abandon.  Nothing to forward.
            return False
        return self._ensure_process_runtime().request_pause()

    def clear_pause(self) -> bool:
        """Release a pause handed over by :meth:`request_pause` (§4.3).

        The counterpart of :meth:`request_pause`, and NOT the same verb as
        :meth:`resume`: it lifts the waiter's latch FIRST and only then tells
        the child, which is the order that stops a later query of this worker
        being abandoned by a latch nobody would ever clear.

        ``WorkerThread.resume`` asks the handle for exactly this name, for the
        same reason ``pause`` asks for ``request_pause``: a child parked
        inside a tool call never reads the command file, so the release has
        to travel the live control plane or that child stays parked forever.
        """
        self._assert_current()
        if self._mode != MODE_PROCESS:
            return False
        return self._ensure_process_runtime().clear_pause()

    def resume(self) -> bool:
        """Resume a paused worker (§4.3).

        Both modes answer ``bool``, and in both it is the worker's own verdict
        rather than the transport's: ``WorkerThread.resume`` refuses a killed
        worker and says so with ``False``, which is exactly what an ``ok=False``
        ack means on the other side.

        Both modes fence: :meth:`_assert_current` runs before the mode branch, so
        a stale handle raises :class:`StaleWorkerFence` instead of resuming a
        successor, and process mode re-evaluates the same fence on every call
        because the verb goes through :meth:`_ensure_process_runtime`.
        """
        self._assert_current()
        if self._mode == MODE_PROCESS:
            return self._ensure_process_runtime().resume()
        return bool(self._worker.resume())

    def kill(self) -> bool:
        """Terminate the worker (§4.3, §5.1) -- the terminating verb.

        Process mode kills the worker first and the runtime process second:
        ``ProcessWorkerRuntime.kill`` sends the frame while the ack channel is
        still up and then closes, so the body is asked to die and then made to.

        The reference is dropped ONLY after the death has been verified
        (:meth:`_reap_body`), never in a ``finally`` that would forget a body
        which outlived its ``SIGKILL``: ``False`` means the stop could not be
        verified and the handle still holds the runtime.

        Both modes fence: :meth:`_assert_current` runs before the mode branch, so
        a stale handle raises :class:`StaleWorkerFence` instead of killing a
        successor.
        """
        self._assert_current()
        if self._mode == MODE_PROCESS:
            runtime = self._process_runtime
            if runtime is None:
                return True  # no body ever spawned: nothing to kill or verify
            acknowledged = False
            try:
                acknowledged = bool(runtime.kill())
            except Exception as exc:  # noqa: BLE001 - the verdict is the reaping
                _LOGGER.error(
                    "kill frame failed for worker %r pid=%r: %s: %s",
                    self._worker_name,
                    getattr(runtime, "child_pid", None),
                    type(exc).__name__,
                    exc,
                )
            verified = self._reap_body(runtime)
            if not verified:
                return False  # the body is really still alive: not a stop
            if not acknowledged:
                # ``ProcessWorkerRuntime.kill`` answers ``False`` whenever no ack
                # arrived -- including when the runtime died WHILE handling the
                # frame, which is the outcome this call exists to produce. The
                # ack is detail; the verified death is the verdict, so an absent
                # ack may never flip a dead body back to "not stopped".
                _LOGGER.warning(
                    "worker %r pid=%r: kill went unacknowledged, but the body is "
                    "verified dead; the stop stands",
                    self._worker_name,
                    getattr(runtime, "child_pid", None),
                )
            return True
        self._worker.kill()
        return True

    def detach(self) -> None:
        """Park the worker, leaving it revivable (§5.1); returns nothing.

        Thread mode calls ``WorkerThread.detach`` directly, which is where the
        in-process cancellation token is set and the park flags are raised.
        Process mode has no ``detach`` frame of its own: ``stop`` *is* the
        detach on both sides (``WorkerThread.stop`` is an alias for it). That
        verb now TERMINATES the body, and this method returns nothing, so a stop
        whose death could not be verified has no verdict of its own to carry it:
        it raises :class:`WorkerBodyNotStopped` instead of returning as if the
        worker had been parked. A silent drop here is exactly how a body
        outlives the registry record that used to point at it.
        """
        if self._mode == MODE_PROCESS:
            if not self.stop():
                raise WorkerBodyNotStopped(
                    f"worker {self._worker_name!r}: the stop could not verify "
                    "that the body died; refusing to report a detach"
                )
            return
        self._worker.detach()

    def cancel(self) -> str:
        """Interrupt the in-flight turn, leaving the worker alive (§5.1, §5.4).

        Answers the first rung of the ack ladder, ``"accepted"`` or
        ``"refused"``, in both modes: refusal is a verdict about the worker
        ("nothing is running"), so folding it into ``False`` would throw away
        the half of the answer a caller can act on.

        Thread mode has no ``cancel`` method to call -- ``_turn_cancel`` is
        already the token every tool consults, so setting it is the whole
        signal. A thread already in one of :data:`CANCEL_TERMINAL_STATUSES` is
        refused, and that set is the *same object* the child refuses on
        (``worker_runtime_main._handle_cancel``): both modes must agree on when
        there is nothing to cancel, so the agreement is one shared constant
        rather than two copies of the rule.

        Both modes fence: :meth:`_assert_current` runs before the mode branch, so
        a stale handle raises :class:`StaleWorkerFence` instead of cancelling a
        successor's turn, and process mode re-evaluates the same fence on every
        call because the verb goes through :meth:`_ensure_process_runtime`.
        """
        self._assert_current()
        if self._mode == MODE_PROCESS:
            return self._ensure_process_runtime().cancel()
        worker = self._worker
        if str(getattr(worker, "status", "") or "") in CANCEL_TERMINAL_STATUSES:
            return "refused"
        worker._turn_cancel.set()
        return "accepted"

    def ping(self, timeout: Optional[float] = None) -> Optional[bool]:
        """Is the runtime still there? Tri-state, and it never raises (§4.4).

        ``True``/``False`` is the runtime's own answer (``"alive"`` /
        ``"no answer within *timeout*"``). ``None`` is a third statement: this
        handle owns NO live process runtime -- thread mode, or process mode
        before its first dispatch -- so there is nothing to ask. Folding that
        into ``False`` would let a monitor read "no process to ping" as "the
        process is wedged", which is the one inference a caller must not make.

        Reads ``_process_runtime`` directly instead of going through
        :meth:`_ensure_process_runtime`: that builder SPAWNS the runtime, so a
        probe routed through it would make asking about a process the reason it
        exists. For the same reason there is no :meth:`_assert_current` fence --
        a fence raises, and a liveness probe that can raise forces every caller
        to guard the one call whose job is to be answerable. A stale handle's
        runtime is closed or dead, so it answers ``None``/``False`` here, which
        is all a probe may say.
        """
        runtime = self._process_runtime
        if not runtime:
            return None
        try:
            if timeout is None:
                return bool(runtime.ping())
            return bool(runtime.ping(timeout=timeout))
        except Exception as exc:  # noqa: BLE001 - a probe may never raise
            _LOGGER.debug("runtime ping failed; treating as unanswered (%s)", exc)
            return False

    def close(self, *, grace_ms: int = 5000) -> None:
        """Stop the process runtime, if one was ever spawned.

        A no-op in thread mode, and for a process-mode handle that never
        dispatched: the handle never owns the ``WorkerThread`` (§3.3), so
        there is nothing of its own to stop.

        The reference is dropped by :meth:`_reap_body` and only after the body
        is verified dead -- not before ``runtime.close`` is even called, which
        is how a body that survived its ``SIGKILL`` became unreachable while the
        registry reported the worker stopped. A failed verification is already
        logged at ERROR (``WORKER-STOP-UNVERIFIED``) and keeps the reference, so
        this stays silent on failure without ever claiming success.
        """
        self._reap_body(self._process_runtime, grace_ms=grace_ms)

    def __enter__(self) -> "WorkerRuntimeHandle":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


def attach_thread_frame_sink(
    worker: Any, *, mode: Optional[str] = None
) -> "WorkerRuntimeHandle":
    """Build a handle around *worker* and install its ``on_frame`` as the sink.

    *mode* is resolved HERE when the caller does not name one: a call site that
    omits ``mode=`` is asking for "the mode in force now", and that is
    ``WORKER_RUNTIME_MODE`` -- not ``thread``. Resolving it on every call (never
    memoised) is what makes §10's "read at spawn time" true for the production
    spawn site (``worker_thread._action_spawn``) as well as for
    :meth:`WorkerRuntimeHandle.spawn`, and it is fail closed for the same
    reason: an unrecognised value raises :class:`InvalidRuntimeModeError` here,
    before any worker starts, instead of silently running in-process. An
    explicit ``mode=`` still wins, and with the flag unset the resolution is
    :data:`DEFAULT_RUNTIME_MODE` -- ``process`` (C62): the production caller
    passes no ``mode=``, so its worker is served by a real child process,
    spawned lazily at the handle's first verb. Setting
    ``WORKER_RUNTIME_MODE=thread`` (or passing ``mode=MODE_THREAD``) keeps the
    in-process body.

    This is the S5 production construction site: the one place a real
    ``WorkerThread`` gets a :class:`WorkerRuntimeHandle` and the runtime ->
    supervisor frame seam is closed in-process. The worker keeps its own
    ``run()`` loop, fence and ``_turn_cancel`` -- the handle receives only what
    the worker chooses to emit through ``_frame_sink`` (S4a ``WorkerState``,
    S5 ``Heartbeat``), so thread mode stays byte-identical in observable
    behaviour to calling the thread directly (§11.1).

    Registration in :data:`_RUNTIME_HANDLES` used to be deferred here, back when
    the supervisor command path (``web_ui.backend.workspace_routes`` ->
    ``runtime_handle_for`` -> ``_dispatch_via_runtime``) would have preferred a
    registered handle and thereby bypassed ``command.json``. S7a-3 replaces that
    deferral with registration at the spawn site itself
    (``worker_thread._action_spawn``), which can key the handle by the instance
    id it just allocated, and that is safe now for two reasons: the in-process
    call is the preferred transport rather than a bypass (a thread-mode verb is a
    direct method call on the very object the command file would steer, so both
    channels reach the same worker), and the fallback is still there -- a fenced
    or failing dispatch degrades to the command file, so one command still has
    exactly one effective transport.

    The handle is also recorded as ``worker._runtime_handle`` so its lifetime
    is tied to the worker's: the worker owns the only reference either side
    needs, and nothing else has to remember to close a handle that owns no
    resource of its own in thread mode (``close`` is a no-op there).
    """
    resolved_mode = resolve_runtime_mode() if mode is None else mode
    _announce_resolved_mode(resolved_mode)
    handle = WorkerRuntimeHandle(
        worker,
        mode=resolved_mode,
        workspace_id=getattr(worker, "workspace_id", None),
    )
    worker._frame_sink = handle.on_frame
    worker._runtime_handle = handle
    return handle
