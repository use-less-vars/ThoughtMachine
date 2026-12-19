# tools/workspace/worker_runtime_process.py
"""Supervisor half of the worker-runtime split -- stage S2 (§3.3, §4.8).

What this is
------------
One :class:`ProcessWorkerRuntime` per worker *instance* (D1): an ``spawn``-ed
OS process running :func:`tools.workspace.worker_runtime_main.worker_runtime_main`,
a portable ``SOCK_STREAM`` socket pair between the two (:func:`make_ipc_channel`,
§4.1), one :class:`FrameEmitter` and
one :class:`FrameDecoder` **per direction** (§4.2), and a ``pending`` map from
``query_id`` to a :class:`concurrent.futures.Future` (§4.8).

Why the return type does not change
-----------------------------------
``dispatch_query`` returns ``str`` in both modes, exactly as the S0 thread-mode
handle does, and a failure is an **exception that carries the terminal
``Reply``** (:class:`WorkerRuntimeLost`, :class:`WorkerQueryTimeout`). The
tempting alternative -- return the envelope when the reply says ``ok=False`` --
would make the return type mode-dependent and let a caller read a failure
envelope as if it were a response; the caller that wanted the details can read
``exc.reply`` and lose nothing, and the caller that did not keeps working
unchanged. That is the same rule the thread path already follows: trouble is
raised, not returned.

What is *not* here
------------------
The supervisor half of the control plane is here (§10): the ``control`` and
``cancel`` verbs, a per-runtime monotonic ``request_id`` source, and the ack
routing that lets a verb wait for its own ``control_ack``/``cancel_ack`` while
the reader keeps draining the socket. There are no ``worker_state``/``heartbeat``
frames (§10, S4),
no container adoption (§3.4: the supervisor owns that, not the socket), and no
retry. A lost runtime is reported once and stays lost until a new
:class:`ProcessWorkerRuntime` is built, because silently re-spawning a worker
would discard the conversation state the old process held.
"""

from __future__ import annotations

import itertools
import json
import logging
import multiprocessing
import os
import queue
import socket
import sys
import threading
import time
import uuid
from concurrent import futures
from typing import Any, Callable, Dict, List, Optional

from tools.workspace.worker_runtime_main import worker_runtime_main
from tools.workspace.worker_runtime_protocol import (
    CAPABILITY_CONFIG_UPDATE,
    DIRECTION_FROM_RUNTIME,
    DIRECTION_TO_RUNTIME,
    Bye,
    Cancel,
    CancelAck,
    ConfigAck,
    ConfigUpdate,
    Control,
    ControlAck,
    DispatchQuery,
    Event,
    Fatal,
    FrameDecoder,
    FrameEmitter,
    Heartbeat,
    Hello,
    Ping,
    Pong,
    QueryAccepted,
    Reply,
    Shutdown,
    WorkerRuntimeProtocolError,
    WorkerState,
    encode_frame,
)

#: One ``recv`` inside the reader thread; the decoder reassembles frames
#: regardless of how the bytes are chunked (§4.2).
RECV_CHUNK_BYTES = 65536

#: How long :meth:`ProcessWorkerRuntime.start` waits for ``hello`` (§4.4). A
#: runtime that cannot greet us is not a runtime, so this is a start failure and
#: not a retryable condition.
HELLO_TIMEOUT_SECONDS = 30.0

#: How long a ``control`` verb waits for its ``control_ack`` (§4.4, §10). A
#: bound rather than an unbounded wait: the caller is a supervisor deciding
#: whether a worker stopped, and "no answer" has to become an exception it can
#: act on instead of a thread parked forever behind a wedged runtime.
ACK_TIMEOUT_SECONDS = 5.0

#: How often a blocking :meth:`ProcessWorkerRuntime.dispatch_query` re-checks
#: whether a pause was requested (§4.3). ``Future.result`` cannot be interrupted,
#: so the wait is sliced into windows of this length: long enough that the slicing
#: costs nothing beside the wait it interrupts, short enough that a pause reaches
#: the caller in about a tenth of a second instead of at the end of the budget.
DISPATCH_PAUSE_POLL_SECONDS = 0.1

#: The two documented values of :data:`PAUSE_WHILE_IN_FLIGHT_QUERY`.
PAUSE_ABANDON = "abandon"
PAUSE_HOLD = "hold"

#: How a pause that lands while THIS side is waiting on an in-flight query is
#: answered, expressed as one policy instead of as a branch buried in the wait.
#: ``PAUSE_ABANDON`` gives up at the next poll slice and reports
#: :class:`WorkerQueryPaused` immediately; ``PAUSE_HOLD`` keeps waiting, bounded
#: by the query's own deadline, and reports the child's reply when it arrives.
#: Neither value can surface a pause as a TIMEOUT -- that verdict's answer is to
#: kill the worker, and a pause means "stop working", not "stop existing" --
#: so under ``PAUSE_HOLD`` a pause that was observed but never answered by the
#: deadline is still reported as :class:`WorkerQueryPaused`. Read at exactly one
#: site, so changing the semantics is a one-line change to the value below;
#: ``tests/test_pause_in_flight_policy.py`` pins the single read site and pins
#: BOTH behaviours.
PAUSE_WHILE_IN_FLIGHT_QUERY = PAUSE_HOLD

#: The two spellings a paused child uses for a reply that is neither an answer
#: nor a failure (§4.3). ``worker_runtime_main.pump_query`` builds a reply's
#: ``ok`` from its status being ``'error'``, so a paused frame arrives
#: ``ok=True`` and, ranked on ``ok`` alone, would be handed back as the
#: answer to a query that produced none. Either spelling is tested BEFORE
#: ``ok`` is consulted, and what it produces is neither an answer nor a
#: verdict: the frame is turned into the INTERMEDIATE report of a parked
#: worker (:func:`_paused_report`).
PAUSE_REPLY_STATUSES = ("pause", "paused")

#: The ``status`` a reply carries when its WAIT was interrupted by the bound
#: STOP kill switch (F3). The same vocabulary thread mode's
#: ``WorkerThread._interrupted_reply`` uses (``status='interrupted'``,
#: ``interrupted=True``, ``reason``), so the tool that dispatched the query
#: cannot tell which transport ended the wait. Tested BEFORE ``ok`` is
#: consulted in :meth:`ProcessWorkerRuntime._result_or_verdict`: the reply is
#: SYNTHESISED on this side with ``ok=False``, and ranked on ``ok`` alone it
#: would become :class:`WorkerRuntimeLost` -- a verdict whose answer is to
#: respawn or kill a worker that is perfectly healthy, and one nobody asked
#: for: a stop is turn-scoped and says nothing about the worker.
INTERRUPTED_REPLY_STATUSES = ("interrupted",)

#: Default bound on :meth:`ProcessWorkerRuntime.ping` (§4.4). Deliberately the
#: same order as :data:`ACK_TIMEOUT_SECONDS`: a probe only waits for a socket
#: round-trip, never for work to be done, and a caller with a watchdog deadline
#: of its own passes a shorter one.
PING_TIMEOUT_SECONDS = 5.0

#: The ``deadline_ms`` a ``cancel`` carries (§4.3). It rides in the frame so the
#: runtime can honour it; the supervisor's own wait is bounded by
#: :data:`ACK_TIMEOUT_SECONDS` regardless, because a deadline the far side owns
#: must never become the near side's timeout.
CANCEL_DEADLINE_MS = 5000

#: Default ``cancel`` attribution (§4.3): a supervisor asking for a kill, as
#: opposed to a budget ceiling noticing one. A reason is a diagnostic string and
#: not control flow -- the runtime acts on the cancel either way.
CANCEL_REASON_OPERATOR_KILL = "operator_kill"

#: Attribute names :func:`spec_from_worker` copies verbatim from the
#: ``WorkerThread`` it is handed. Listed as data so the "which attributes cross
#: the boundary" question has one answer that a reader can audit.
_OPTIONAL_KWARGS = (
    ("tool_classes", "_tool_classes"),
    ("session_permissions", "_session_permissions"),
    ("project_root", "_project_root"),
    ("timeout_seconds", "_timeout_seconds"),
    ("session_id", "session_id"),
    ("workspace_id", "workspace_id"),
    ("max_container_count", "max_container_count"),
    ("max_token_usage", "max_token_usage"),
    ("max_runtime_s", "max_runtime_s"),
    # The initial context ("briefing") and the query that rides in it. Without
    # this line the child interpreter builds a worker with no brief at all.
    ("initial_context", "_initial_context"),
)


class RuntimeSpecError(ValueError):
    """The worker cannot be described as a picklable runtime spec (§3.3)."""


class WorkerRuntimeLost(RuntimeError):
    """The runtime process is gone, or answered ``ok=False`` for a real fault (§4.7).

    Carries the terminal :class:`Reply` so the supervisor can mirror the
    ``status`` it would have got in thread mode without parsing a message.
    """

    def __init__(self, message: str, *, reply: Reply) -> None:
        super().__init__(message)
        #: The ``reply`` frame that ends this query, synthesised when the
        #: process died without one (§4.7).
        self.reply = reply


class WorkerRuntimeUnsupported(RuntimeError):
    """The runtime's ``hello`` did not advertise the capability a verb needs.

    A scope fact, not a fault (§4.5): a runtime built before the frame existed
    ignores it in silence, and silence is indistinguishable from a lost frame.
    Feature-detecting in the handshake turns that ambiguity into an exception
    the caller can act on -- respawn the worker, or degrade -- before anything
    is sent.
    """


class WorkerQueryTimeout(TimeoutError):
    """No ``reply`` arrived inside the timeout (§4.4).

    Both sides bound the same query by the same number, so either can expire
    first (§4.4): this side then synthesises the terminal ``reply``, or the
    runtime answers its own expiry with ``status='timeout'`` and that frame is
    carried here unchanged. The caller sees one exception either way.
    """

    def __init__(self, message: str, *, reply: Reply) -> None:
        super().__init__(message)
        #: The terminal ``reply`` for this query: synthesised here when this side
        #: expired first, else the runtime's own frame; ``ok`` is ``False``.
        self.reply = reply


class WorkerQueryPaused(Exception):
    """A pause was requested while this query was in flight (§4.3).

    Deliberately neither a :class:`WorkerQueryTimeout` nor a ``RuntimeError``,
    because both of those verdicts say something false about what happened and
    lead the caller to the wrong action:

    * a TIMEOUT is answered by killing the worker -- the one thing a pause must
      never do, since the operator asked for the worker to stop *working*, not to
      stop *existing*;
    * a ``RuntimeError`` (``WorkerRuntimeLost`` / ``WorkerQueryTransportMissing``)
      means "the transport is gone", and here it is very much alive: it
      delivered the pause.

    What is true is that the query was **abandoned**: it did not run to
    completion, so its reply -- if the body produces one later -- must not be
    read as an answer (§4.8), and the caller must report a paused worker rather
    than a result.
    """

    def __init__(self, message: str, *, reply: Reply) -> None:
        super().__init__(message)
        #: The terminal ``reply`` for this query, with ``status='pause'`` and
        #: ``ok`` ``False``: nothing will answer it and nothing pretends to.
        self.reply = reply


class WorkerIpcUnavailableError(RuntimeError):
    """No IPC channel could be built between supervisor and runtime (§4.1).

    Raised when every portable way of producing a connected socket pair has
    failed. Loud on purpose: the channel is what process mode *is*, so there is
    nothing left to fall back to that would still be process mode. Quietly
    running the worker in thread mode instead would answer a different question
    with the same handle, and the caller would never learn that the address
    space it asked for was never built.

    The message names every attempt, the environment the attempts ran in, and
    the remedy (``WORKER_RUNTIME_MODE=thread``); the underlying cause travels
    as ``__cause__``.
    """


class WorkerStartMethodUnsupported(RuntimeError):
    """The configured multiprocessing start method does not exist here (§4.1).

    ``get_context`` raises a bare ``ValueError`` naming the method it was given
    but not the ones this platform offers, and the set differs between Windows
    and POSIX (``fork`` does not exist on Windows at all). Naming both is the
    difference between a message an operator can act on and one they have to
    research.
    """


#: Which channel the factory last produced, so :func:`ipc_capability` can report
#: it without re-probing. Process-wide and last-writer-wins: the value answers
#: "what does a channel on this platform look like", not "what did this call
#: use", and every caller in one interpreter gets the same answer.
_IPC_CHANNEL_CHOICE: Dict[str, str] = {
    "chosen_family": "unknown",
    "how": "not_attempted",
}


def _family_name(sock: "socket.socket") -> str:
    """``'AF_INET'``-style name for a socket's family, for readable reports."""
    family = getattr(sock, "family", None)
    return getattr(family, "name", None) or str(family)


def _record_channel_choice(how: str, sock: "socket.socket") -> None:
    """Remember which attempt succeeded and which family it produced."""
    _IPC_CHANNEL_CHOICE["how"] = how
    _IPC_CHANNEL_CHOICE["chosen_family"] = _family_name(sock)


def ipc_capability() -> dict:
    """What this interpreter can do for the worker IPC channel (§4.1).

    Side-effect free: it reports the environment and the LAST channel this
    process built, and builds nothing itself -- a capability probe must never be
    the thing that consumes a socket or a port. ``chosen_family`` is
    ``'unknown'`` until :func:`make_ipc_channel` has run at least once, which is
    the honest answer for a process that has not tried yet.

    Shaped for an error envelope: three facts, no payload.
    """
    return {
        "af_unix_available": hasattr(socket, "AF_UNIX"),
        "chosen_family": _IPC_CHANNEL_CHOICE["chosen_family"],
        "how": _IPC_CHANNEL_CHOICE["how"],
    }


def _ipc_unavailable_message(attempts: "list[str]") -> str:
    """The refusal text: what was tried, where, and what to do about it.

    Every field here is something an operator on a strange platform needs in
    order to be believed; the exception type alone said nothing before.
    """
    return (
        "the process-mode worker IPC channel could not be built: no usable "
        "socket pair exists in this interpreter (tried, in order: "
        + "; ".join(attempts)
        + "). This is a refusal, not a fallback: process mode is not quietly "
        "served as thread mode. Environment: "
        f"sys.version={sys.version!r}, sys.executable={sys.executable!r}, "
        f"socket.__file__={getattr(socket, '__file__', None)!r}, "
        f"sys.platform={sys.platform!r}, "
        f"has socket.AF_UNIX={hasattr(socket, 'AF_UNIX')!r}, "
        f"has socket.socketpair={hasattr(socket, 'socketpair')!r}. "
        "Remedy: set WORKER_RUNTIME_MODE=thread for this workspace (which runs "
        "the worker in this interpreter), or run on an interpreter whose "
        "socket module provides AF_UNIX or socketpair()."
    )


def _loopback_pair() -> "tuple[socket.socket, socket.socket]":
    """A hand-rolled connected pair over ``127.0.0.1`` (attempt 3).

    Self-owned on purpose: a listener bound to port 0, one ``accept``, and the
    listener closed again. No stdlib-internal assumption about how
    ``socketpair`` would have been implemented, and no listening socket left
    behind for the rest of the process's life.

    The listener is closed in ``finally`` on every path -- including the one
    where ``accept`` raises -- because a leaked listener is a port nobody can
    account for, and the failure it accompanies is the one where an operator is
    already reading socket state.
    """
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            client.connect(listener.getsockname())
            server, _ = listener.accept()
        except BaseException:
            client.close()
            raise
    finally:
        listener.close()
    return server, client


def make_ipc_channel() -> "tuple[socket.socket, socket.socket]":
    """Build the supervisor<->runtime IPC channel, portably (§4.1).

    Contract: two CONNECTED ``SOCK_STREAM`` sockets, in any family, one per
    side. Nothing downstream may assume a family: the pair is used only for
    ``sendall``/``recv`` of framed bytes and for ``close``. Portable across
    POSIX and Windows, and it does NOT require ``socket.AF_UNIX`` to exist, nor
    ``socket.socketpair``, nor a particular ``multiprocessing`` start method.

    Attempt order, first success wins:

    1. ``socketpair(AF_UNIX, SOCK_STREAM)`` -- only when ``socket.AF_UNIX``
       exists, which is what stops the old ``AttributeError`` before any process
       is asked for;
    2. ``socketpair()`` with no family -- CPython's own portable form, which
       picks a family this platform supports;
    3. :func:`_loopback_pair` -- a ``127.0.0.1`` listener plus one accepted
       connection, built here rather than borrowed from the stdlib.

    All three failing raises :class:`WorkerIpcUnavailableError` with the cause
    chained. There is no silent substitute for a missing channel.

    The successful attempt is recorded for :func:`ipc_capability`.
    """
    attempts: "list[str]" = []

    if hasattr(socket, "AF_UNIX"):
        try:
            pair = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        except (OSError, AttributeError) as exc:
            attempts.append(
                "socketpair(AF_UNIX, SOCK_STREAM): "
                f"{type(exc).__name__}: {exc}"
            )
        else:
            _record_channel_choice("socketpair_af_unix", pair[0])
            return pair
    else:
        attempts.append(
            "socketpair(AF_UNIX, SOCK_STREAM): skipped, socket.AF_UNIX does not "
            "exist in this interpreter"
        )

    try:
        pair = socket.socketpair()
    except (OSError, AttributeError) as exc:
        attempts.append(f"socketpair() with no family: {type(exc).__name__}: {exc}")
    else:
        _record_channel_choice("socketpair_default", pair[0])
        return pair

    try:
        pair = _loopback_pair()
    except (OSError, AttributeError) as exc:
        attempts.append(
            "AF_INET loopback listener + connect pair: "
            f"{type(exc).__name__}: {exc}"
        )
        raise WorkerIpcUnavailableError(_ipc_unavailable_message(attempts)) from exc

    _record_channel_choice("af_inet_loopback", pair[0])
    return pair


def _available_start_methods() -> Optional[List[str]]:
    """The start methods this ``multiprocessing`` can name, or ``None``.

    A diagnostic must never become a new source of failure: a stubbed or partial
    ``multiprocessing`` (a ``SimpleNamespace`` in a test, an odd embedded build)
    that cannot answer simply has no answer, which is not an error here.
    """
    enumerator = getattr(multiprocessing, "get_all_start_methods", None)
    if not callable(enumerator):
        return None
    try:
        return list(enumerator())
    except Exception:  # noqa: BLE001 - an unanswerable probe is not a failure
        return None


def _validated_start_method(start_method: str) -> str:
    """Return *start_method* if this platform has it, else refuse loudly.

    ``get_context`` raises ``ValueError: cannot find context for 'fork'``, which
    names neither the methods that DO exist here nor the fact that the value
    came from configuration. On Windows ``fork`` is absent entirely, so this is
    the difference between "fix your config" and "something is broken".

    Enumeration unavailable: ``get_context`` is the authority and its refusal is
    re-worded at the call site. This check is a diagnostic and must not become a
    new reason a start fails.

    The method is unchanged: ``spawn`` is already the default
    :class:`ProcessWorkerRuntime` uses, and it is the only one Windows has.
    """
    available = _available_start_methods()
    if available is not None and start_method not in available:
        raise WorkerStartMethodUnsupported(
            f"multiprocessing start method {start_method!r} does not exist on "
            f"this platform (sys.platform={sys.platform!r}); available: "
            f"{available} (§4.1)"
        )
    return start_method


def _briefing_only(
    initial_context: Optional[Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    """``initial_context`` without the spawn query, for the process boundary.

    The spawn query is executed on the *supervisor* side: in thread mode the
    worker's own ``run()`` auto-consumes it, and in process mode the spawn site
    explicitly dispatches it through the runtime handle. Its reply is what the
    spawner reads back at ``worker_thread.py:7032``. A worker rebuilt from this
    spec self-queues ``initial_context["query"]`` in ``run()``
    (``worker_thread.py:4004`` fresh / ``:4047`` loaded context), so letting the
    query travel would pay for the same turn twice and repeat its side
    effects -- and the second copy would run *after* the spawn had already
    returned its answer. The briefing (purpose/style/context) still crosses,
    because the child needs it to serve ``dispatch_query`` coherently.

    The consequence for this side: a process-mode spawn must not read its reply
    off the worker's in-process ``_output_queue``. Nothing in the child writes
    there, so that read can only time out -- it blocked for the full budget and
    reported a healthy worker as unresponsive.
    """
    if not initial_context:
        return initial_context
    briefing = dict(initial_context)
    briefing.pop("query", None)
    return briefing


def _new_incarnation_id() -> str:
    """Mint the nonce that ties one spawn to the hello answering it (§4.7).

    A ``uuid4`` rather than a counter: the value is read back by the child, so
    the only property that makes it evidence of *this* spawn is that it could
    not have been guessed -- and this module already ships a guessable
    sequence (``_generation``) on the very same spec.
    """
    return uuid.uuid4().hex


def _short_incarnation(value: Any) -> str:
    """Render an incarnation nonce short enough for a log line (§4.7).

    A mismatch report has to name both sides to be actionable and must not
    spray unbounded ids into a log; eight hex characters separate two uuids as
    reliably as the full 32 for a human reading one line.
    """
    text = str(value or "")
    if not text:
        return "<missing>"
    return text[:8] + "..."


def _audit_incarnation_mismatch(*, worker: str, expected: str, received: str) -> None:
    """Record a refused replay attempt and never raise (§4.7).

    Observability only: the refusal itself is the exception the caller gets, and
    an audit backend that is unavailable must not turn a protocol violation into
    a different failure.
    """
    try:
        from thoughtmachine.audit_logger import audit_event

        audit_event(
            "WORKER_INCARNATION_MISMATCH",
            f"worker={worker} expected={_short_incarnation(expected)} "
            f"received={_short_incarnation(received)}",
        )
    except Exception:  # pragma: no cover - observability only
        pass


def spec_from_worker(worker: Any, *, epoch: Optional[int] = None) -> Dict[str, Any]:
    """Describe *worker* as the picklable dict the runtime side reconstructs.

    The handle in thread mode wraps a *live* object; the process mode has to
    rebuild that object in a child interpreter from data alone, so this is
    where "which parts of a ``WorkerThread`` are its identity" is decided --
    once, and in public view. The fence axes (``worker`` / ``instance`` /
    ``epoch``) travel as data (§4.2); the configuration travels as
    ``worker_kwargs`` and is passed straight back into ``WorkerThread``.

    *epoch* defaults to the worker's own generation counter, because that is
    the value the command channel already fences this incarnation by; passing it
    explicitly keeps the spec deterministic in tests.

    ``incarnation_id`` is the one axis that is deliberately NOT deterministic:
    it is minted fresh on every call (§4.7). The fence axes are reused across a
    respawn from a stale spec by design, so none of them can prove that the
    greeting the supervisor receives came from the process it just spawned
    rather than from a replayed frame; a per-spawn nonce can, and it is worth
    the one value tests cannot pin.
    """
    for attribute in ("worker_name", "instance_id", "definition", "workspace_dir"):
        if not hasattr(worker, attribute):
            raise RuntimeSpecError(
                f"{type(worker).__name__} has no {attribute!r} attribute: process "
                "mode needs a worker constructed with definition, agent_config "
                "and workspace_dir (§3.3)"
            )
    agent_config = getattr(worker, "_agent_config_dict", None)
    if agent_config is None:
        agent_config = getattr(worker, "agent_config", None)
    if agent_config is None:
        raise RuntimeSpecError(
            f"{type(worker).__name__} has no agent_config: process mode needs a "
            "worker constructed with definition, agent_config and workspace_dir "
            "(§3.3)"
        )
    kwargs: Dict[str, Any] = {
        "name": worker.worker_name,
        "definition": worker.definition,
        "agent_config": agent_config,
        # A str rather than a Path: the spec has to pickle into a spawn child,
        # and the child's working directory is an implementation detail.
        "workspace_dir": str(worker.workspace_dir),
        "instance_id": int(worker.instance_id),
    }
    for target, source in _OPTIONAL_KWARGS:
        if target == "initial_context":
            kwargs[target] = _briefing_only(getattr(worker, source, None))
            continue
        kwargs[target] = getattr(worker, source, None)
    # ``container_manager`` is deliberately NOT carried: it holds live handles,
    # locks and possibly client objects and cannot be pickled. Container
    # adoption after a restart is the supervisor's concern (§3.4), not something
    # a worker thread can pass across a process boundary.
    return {
        "worker": str(worker.worker_name),
        "instance": int(worker.instance_id),
        "epoch": int(epoch if epoch is not None else getattr(worker, "_generation", 0) or 0),
        "incarnation_id": _new_incarnation_id(),
        "worker_factory": getattr(worker, "_runtime_worker_factory", None),
        "worker_kwargs": kwargs,
    }


def _record_spawned_body(spec: Dict[str, Any], pid: Optional[int]) -> None:
    """Write the DURABLE body record for the child just spawned (L3).

    Called from the one spawn site, on the line after ``process.start()`` and
    BEFORE the handshake: a body that fails its ``hello`` is exactly the body
    most likely to be abandoned, so the record has to exist before anything
    that can fail.

    Best-effort by design -- ``write_body_record`` logs its own failures and
    never raises -- because refusing to spawn a worker over an unwritable
    diagnostic side-file would trade a loss of findability for a loss of the
    feature. The caller keeps its reference either way; this only widens the
    net, so a BODY survives losing it.

    ``session_id`` / ``workspace_id`` are read out of ``worker_kwargs``: they
    already cross the process boundary there, and this record is the one place
    that remembers them once the worker object is gone.
    """
    logger = logging.getLogger(__name__)
    if pid is None:
        logger.warning(
            "WORKER-BODY-RECORD-SKIPPED worker=%r: the spawned process reports "
            "no pid, so the body cannot be recorded",
            spec.get("worker"),
        )
        return
    try:
        from tools.workspace.worker_bodies import write_body_record

        kwargs = spec.get("worker_kwargs") or {}
        write_body_record(
            # The record lives INSIDE its workspace, so one workspace cannot
            # even see another's records -- the structural half of the scope
            # rule the reaper enforces (L3-b).
            {
                "pid": int(pid),
                "worker": spec.get("worker"),
                "instance": spec.get("instance"),
                "epoch": spec.get("epoch"),
                "generation": spec.get("epoch"),
                "incarnation_id": spec.get("incarnation_id"),
                "session_id": kwargs.get("session_id"),
                "workspace_id": kwargs.get("workspace_id"),
                "workspace_dir": kwargs.get("workspace_dir"),
                "started_at": time.time(),
            },
            workspace_dir=kwargs.get("workspace_dir"),
        )
    except Exception:  # noqa: BLE001 - findability may never fail a spawn
        logger.warning(
            "WORKER-BODY-RECORD-FAILED worker=%r pid=%r",
            spec.get("worker"),
            pid,
            exc_info=True,
        )


class _Outbox:
    """Single writer for the supervisor -> runtime direction (§4.6).

    One thread, one FIFO, so ``seq`` has exactly one owner. A deliberate local
    copy of the runtime's outbox rather than a shared helper: the two live in
    different processes and each owns a different direction, and a queue shared
    across that boundary is precisely the mutable state §4.6 forbids.
    """

    def __init__(self, sock: Any, emitter: FrameEmitter) -> None:
        self._sock = sock
        self._emitter = emitter
        self._q: "queue.Queue[Any]" = queue.Queue()
        self._closed = False
        self._thread = threading.Thread(
            target=self._run, name="supervisor-outbox", daemon=True
        )
        self._thread.start()

    def put(self, message: Any) -> None:
        """Queue *message* for the writer. Never blocks, never sends."""
        self._q.put(message)

    def _run(self) -> None:
        while True:
            message = self._q.get()
            if message is _SENTINEL:
                return
            if self._closed:
                continue
            try:
                self._sock.sendall(encode_frame(self._emitter.emit(message)))
            except OSError:
                self._closed = True
                self._discard()
                return

    def _discard(self) -> None:
        while True:
            try:
                self._q.get_nowait()
            except queue.Empty:
                return


_SENTINEL = object()


class _AckSlot:
    """One outstanding request waiting for one ``*_ack`` frame (§10).

    The event and the frame slot travel together so the reader can close a
    request with a single ``set()`` and no per-request bookkeeping: whoever is
    waiting owns the object and the reader only has to find it. ``message`` is
    written *before* ``event`` is set, so a waiter that wakes always sees the
    frame that woke it.
    """

    __slots__ = ("event", "message")

    def __init__(self) -> None:
        self.event = threading.Event()
        #: The ack frame, or ``None`` when the stream ended instead (§4.7).
        self.message: Optional[Any] = None


class _RequestIdSource:
    """Monotonic ``request_id`` source for one runtime (§10).

    One counter per runtime, because a request id is only ever correlated
    against acks that came back down *this* socket: a process-wide counter would
    put two runtimes' requests in one namespace for no gain. ``str`` because the
    frame field is a ``str``, and monotonic rather than a uuid because the value
    of a request id is that a log line or a stray ack names its place in this
    runtime's request sequence, not that it is unguessable.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counter = itertools.count(1)

    def next(self) -> str:
        """Return the next id. Verbs are called from any thread (§11.2)."""
        with self._lock:
            return str(next(self._counter))


class ProcessWorkerRuntime:
    """The supervisor's handle on one worker runtime running in its own process.

    Lifecycle: construct -> :meth:`start` (spawn + ``hello``) -> any number of
    :meth:`dispatch_query` calls -> :meth:`close` (``shutdown`` + ``bye``, then
    ``SIGKILL`` if the process will not go). :meth:`start` is not called from
    ``__init__`` because a constructor that spawns a process turns a mode typo
    into an observable side effect; the handle in
    :mod:`tools.workspace.worker_runtime` relies on that when it defers the
    spawn to the first dispatch.
    """

    def __init__(
        self,
        spec: Dict[str, Any],
        *,
        worker_factory: Optional[Callable[..., Any]] = None,
        start_method: str = "spawn",
        on_frame: Optional[Callable[[Any], None]] = None,
    ) -> None:
        self._spec = dict(spec)
        # Replay resistance (§4.7): defaulted here and NOT in ``start``. The
        # child reads the nonce out of this same dict, so a value minted after
        # the spawn could never be echoed back -- it has to exist before the
        # process is created. A hand-built spec (tests, adoption paths) still
        # handshakes; only a hello that fails to echo THIS value is refused.
        if not self._spec.get("incarnation_id"):
            self._spec["incarnation_id"] = _new_incarnation_id()
        self._worker_factory = worker_factory
        self._start_method = start_method
        #: Sink for the frames this stage routes instead of consuming --
        #: ``event`` / ``heartbeat`` / ``worker_state`` (S4b). Bound at
        #: CONSTRUCTION and not at ``start``: the child emits ``hello`` last,
        #: so a frame that arrives ahead of the handshake (``worker_spawned``
        #: is published before it) is already routable and must not be
        #: dropped on the floor (D3).
        self._on_frame = on_frame
        self._process: Optional[Any] = None
        self._sock: Optional[Any] = None
        self._outbox: Optional[_Outbox] = None
        self._emitter: Optional[FrameEmitter] = None
        self._decoder: Optional[FrameDecoder] = None
        self._reader: Optional[threading.Thread] = None
        #: ``query_id -> Future`` for queries whose ``reply`` has not arrived
        #: (§4.8). Written by dispatchers, drained by the reader thread; every
        #: access is a single GIL-atomic dict operation on a key only one side
        #: touches at a time, so no lock is needed to keep it coherent.
        self._pending: Dict[str, "futures.Future[Reply]"] = {}
        #: ``query_id -> pause status`` for a PAUSE frame the reader saw (§4.3).
        #: Such a frame is DELIVERED now (D4: it carries the parked child's text,
        #: which is all the caller will ever get), so this record is the wait's
        #: own bookkeeping -- it lets a wait that raced the frame report the
        #: pause it saw instead of a bare timeout of a perfectly healthy worker.
        self._pause_observations: Dict[str, str] = {}
        #: ``query_id`` values the runtime acknowledged (§4.4): evidence that a
        #: dispatch reached the worker before its reply did.
        self._accepted: set = set()
        self._accepted_events: Dict[str, threading.Event] = {}
        #: ``request_id -> _AckSlot`` for ``control`` / ``cancel`` requests whose
        #: first ack has not arrived (§10). Guarded by a lock rather than by the
        #: GIL-atomic rule ``_pending`` uses, because these entries are *popped*
        #: by whoever gets there first: a check-then-pop race there would let one
        #: ack close two waiters, or close the wrong one.
        self._acks: Dict[str, _AckSlot] = {}
        #: ``nonce -> _AckSlot`` for outstanding liveness probes (§4.4). Keyed by
        #: nonce rather than by request id because the nonce IS the correlation:
        #: a pong for a ping that already timed out must not close a later one.
        #: Shares ``_acks_lock`` -- the same pop-by-first-arrival hazard applies,
        #: and one lock is cheaper than two orders of acquisition to reason about.
        self._pings: Dict[int, _AckSlot] = {}
        #: Last nonce this runtime issued; bumped under ``_acks_lock`` so two
        #: concurrent probes can never share one.
        self._ping_nonce = 0
        self._acks_lock = threading.Lock()
        #: Monotonic request-id source, one per runtime (§10).
        self._request_ids = _RequestIdSource()
        self._hello: Optional[Hello] = None
        #: Capability names the runtime advertised in ``hello`` (§4.5, W9). Empty
        #: until the handshake lands, which is why every capability-gated verb
        #: checks this set rather than assuming a build.
        self._capabilities: frozenset = frozenset()
        self._hello_event = threading.Event()
        self._bye_seen = False
        self._fatal: Optional[Fatal] = None
        self._lost = False
        self._started = False
        #: Set by :meth:`request_pause`, cleared by :meth:`clear_pause`. It is the
        #: WAITER's half of a pause: a dispatch parked in ``future.result`` cannot
        #: be reached by anything the child does, so the caller's own pause has to
        #: be visible in this process (§4.3). Cleared=running, set=paused, the same
        #: polarity as the thread-side ``_park_event``.
        self._pause_requested = threading.Event()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> Hello:
        """Spawn the runtime process and wait for its ``hello`` (§4.4)."""
        if self._started:
            raise RuntimeError("ProcessWorkerRuntime.start() may be called once")
        self._started = True
        method = _validated_start_method(self._start_method)
        try:
            context = multiprocessing.get_context(method)
        except (ValueError, TypeError) as exc:
            # ``get_context`` is the authority on what exists here, and its own
            # refusal ("cannot find context for 'fork'") names neither the
            # methods this platform has nor the configuration that asked. On
            # Windows that must be a named refusal, not a bare ValueError.
            available = _available_start_methods()
            detail = (
                f"available: {available}"
                if available is not None
                else "this multiprocessing module could not enumerate its start "
                "methods"
            )
            raise WorkerStartMethodUnsupported(
                f"multiprocessing start method {method!r} does not exist on "
                f"this platform (sys.platform={sys.platform!r}); {detail} (§4.1)"
            ) from exc
        parent_sock, child_sock = make_ipc_channel()
        process = context.Process(
            target=worker_runtime_main,
            args=(child_sock, self._spec),
            kwargs={"worker_factory": self._worker_factory},
            name=(
                f"worker-runtime-{self._spec['worker']}-{self._spec['instance']}"
            ),
            daemon=False,
        )
        process.start()
        # FIRST, before the handshake that can fail: the durable record that
        # makes this body findable without the object that spawned it (L3).
        _record_spawned_body(self._spec, getattr(process, "pid", None))
        # The child holds its own duplicate now. Keeping this copy open would
        # keep the socket alive after the child dies, so the reader would never
        # see EOF and every pending query would wait out its full timeout
        # instead of failing (§4.7).
        child_sock.close()
        self._process = process
        self._sock = parent_sock
        self._emitter = FrameEmitter(
            DIRECTION_TO_RUNTIME,
            worker=self._spec["worker"],
            instance=int(self._spec["instance"]),
            epoch=int(self._spec["epoch"]),
        )
        self._outbox = _Outbox(parent_sock, self._emitter)
        self._decoder = FrameDecoder(DIRECTION_FROM_RUNTIME)
        self._reader = threading.Thread(
            target=self._read_loop,
            name=f"worker-runtime-reader-{self._spec['worker']}",
            daemon=True,
        )
        self._reader.start()
        if not self._hello_event.wait(HELLO_TIMEOUT_SECONDS):
            self._lost = True
            raise WorkerRuntimeLost(
                f"the runtime for {self._spec['worker']!r} sent no hello within "
                f"{HELLO_TIMEOUT_SECONDS}s (§4.4)",
                reply=_terminal_reply("", "hello_timeout"),
            )
        hello = self._hello
        assert hello is not None  # set together with the event
        if hello.pid != process.pid:
            raise WorkerRuntimeLost(
                f"hello claims pid {hello.pid}, but the process we spawned is "
                f"{process.pid}: frames from another incarnation are refused (§4.7)",
                reply=_terminal_reply("", "pid_mismatch"),
            )
        if hello.epoch_seen != int(self._spec["epoch"]):
            raise WorkerRuntimeLost(
                f"hello reports epoch {hello.epoch_seen}, expected "
                f"{self._spec['epoch']}: the runtime is not the incarnation we "
                "asked for (§4.7)",
                reply=_terminal_reply("", "epoch_mismatch"),
            )
        expected_incarnation = self._spec["incarnation_id"]
        if hello.incarnation_id != expected_incarnation:
            # Loud before raising: a refused replay is a security event, and the
            # caller only sees an exception it may well swallow (§4.7).
            print(
                "worker_runtime_process: REFUSING the runtime for "
                f"{self._spec['worker']!r}: it greeted us as incarnation "
                f"{_short_incarnation(hello.incarnation_id)}, but this spawn was "
                f"issued as {_short_incarnation(expected_incarnation)} (§4.7)",
                file=sys.stderr,
            )
            _audit_incarnation_mismatch(
                worker=str(self._spec["worker"]),
                expected=expected_incarnation,
                received=hello.incarnation_id,
            )
            raise WorkerRuntimeLost(
                f"hello carries incarnation "
                f"{_short_incarnation(hello.incarnation_id)}, expected "
                f"{_short_incarnation(expected_incarnation)}: the runtime is not "
                "the incarnation we asked for (§4.7)",
                reply=_terminal_reply("", "incarnation_mismatch"),
            )
        return hello

    def close(self, grace_ms: int = 5000) -> None:
        """Ask the runtime to stop, then make sure the process is gone (§3.3).

        Best effort on the polite half -- a runtime that is already dead cannot
        receive ``shutdown`` -- and non-negotiable on the forceful half: the
        process is ``SIGKILL``-ed if it outlives the grace period, because a
        supervisor that leaves orphans behind is worse than one that drops a
        few trailing events.
        """
        process = self._process
        if process is None:
            return
        grace_seconds = max(float(grace_ms), 0.0) / 1000.0
        if self._outbox is not None:
            self._outbox.put(Shutdown(grace_ms=int(grace_ms)))
        deadline = time.monotonic() + grace_seconds
        # Stop waiting as soon as the process is gone: waiting the full grace
        # for a ``bye`` that can never arrive would turn every crash into a
        # multi-second shutdown.
        while (
            time.monotonic() < deadline
            and not self._bye_seen
            and process.is_alive()
        ):
            time.sleep(0.01)
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        process.join(timeout=grace_seconds)
        if process.is_alive():
            process.kill()
            process.join(5)
        assert not process.is_alive(), (
            "the runtime process outlived SIGKILL: a supervisor that cannot stop "
            "a runtime has not isolated it (§3.3)"
        )

    def __enter__(self) -> "ProcessWorkerRuntime":
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Dispatch
    # ------------------------------------------------------------------

    def dispatch_query(self, query: str, timeout: float = 120.0) -> str:
        """Send *query* and return the reply's response, exactly as thread mode does.

        The return type is deliberately ``str`` in both modes: the thread path
        returns whatever ``WorkerThread.send_query`` returns, and a caller must
        not have to know which mode it is in to read an answer. Failures are
        raised with the terminal ``Reply`` attached (§4.7), so nothing is lost
        by not returning the envelope.
        """
        if self._lost:
            raise WorkerRuntimeLost(
                f"the runtime for {self._spec['worker']!r} is gone: no process to "
                "dispatch to (§4.7)",
                reply=_terminal_reply("", "runtime_lost"),
            )
        if self._outbox is None:
            raise WorkerRuntimeLost(
                f"the runtime for {self._spec['worker']!r} was never started (§3.3)",
                reply=_terminal_reply("", "not_started"),
            )
        query_id = uuid.uuid4().hex
        future: "futures.Future[Reply]" = futures.Future()
        acceptance = threading.Event()
        self._pending[query_id] = future
        self._accepted_events[query_id] = acceptance
        try:
            self._outbox.put(
                DispatchQuery(
                    query_id=query_id,
                    query=str(query),
                    timeout_seconds=float(timeout),
                )
            )
            reply = self._await_reply_or_pause(future, query_id, timeout)
        except WorkerQueryPaused:
            # The query is abandoned, not failed: forget it so its reply (if the
            # body ever produces one) is dropped rather than handed to the next
            # dispatch (§4.8), and let the caller report a paused worker.
            self._pending.pop(query_id, None)
            raise
        except futures.TimeoutError:
            # Forget the query: a reply that arrives later must not be handed
            # to the next dispatch (§4.8), and nothing else may wait on this id.
            self._pending.pop(query_id, None)
            self._accepted_events.pop(query_id, None)
            raise WorkerQueryTimeout(
                f"query {query_id} got no reply within {timeout}s (§4.4)",
                reply=_terminal_reply(query_id, "timeout"),
            ) from None
        finally:
            self._accepted_events.pop(query_id, None)
        return self._result_or_verdict(query_id, reply, timeout)

    def _result_or_verdict(
        self, query_id: str, reply: "Reply", timeout: float
    ) -> str:
        """Return the child's answer, or raise the verdict its frame carries.

        The ranking is a verdict TABLE, not a coercion: a reply means one of an
        answer, a pause, a query timeout, or a lost runtime, and only the first
        is a ``str`` a caller may act on. ``timeout`` is this side's own budget,
        carried so the timeout verdict can quote the number the wait ran
        against.

        A PAUSE IS TESTED FIRST, before ``ok`` is consulted at all. The child
        builds a reply's ``ok`` from its status being ``'error'``
        (``worker_runtime_main.pump_query``), so a paused frame -- either
        spelling in :data:`PAUSE_REPLY_STATUSES` -- arrives ``ok=True``, and
        ranked on ``ok`` alone it would be returned as a successful answer to a
        query that produced none. Ranked one branch lower it would become
        :class:`WorkerRuntimeLost`, which is worse: that verdict's answer is to
        respawn or kill the worker, and the worker is in perfect health -- it
        answered.

        That row RETURNS, but never as raw text (D4). A paused child has
        replied, and its text is the only report the caller will ever get --
        the body is parked and will write nothing more until an operator
        resumes it -- so raising a verdict would turn a report that exists into
        dead air. What it returns is :func:`_paused_report`: a JSON object that
        carries the text AND names itself an INTERMEDIATE report, so the answer
        channel cannot be read as a finished turn.

        Pure: no socket, no locks, no instance state, so the whole table is
        testable without a runtime, which is what makes each row's expectation
        visible.
        """
        status = (reply.envelope or {}).get("status")
        if status in PAUSE_REPLY_STATUSES:
            return _paused_report(query_id, reply.envelope or {}, str(status))
        envelope = reply.envelope or {}
        if status in INTERRUPTED_REPLY_STATUSES or envelope.get("interrupted") is True:
            # The bound STOP kill switch (F3) ended the WAIT (:meth:`_await_
            # reply_or_pause`), so there is no answer and no fault to report.
            # Handed back as the envelope itself -- the exact vocabulary thread
            # mode's ``_interrupted_reply`` uses -- so the tool that dispatched
            # the query reads ``status='interrupted'`` / ``interrupted=True`` /
            # ``reason`` identically in both modes and the job record lands
            # interrupted with ``work_may_still_be_running=True``
            # (``worker_thread._reply_terminal_status``). Nothing is raised: a
            # stop is not a dead worker, and only a dead worker licenses a kill.
            return json.dumps(envelope)
        if not reply.ok:
            # The child bounds its own wait by the SAME ``timeout_seconds`` it
            # was given (``worker_runtime_main.pump_query``) and answers its own
            # expiry with a terminal ``ok=False``/``status='timeout'`` frame.
            # That is a query timeout, not a dead runtime: the child is alive
            # and the next query is served by the same process. Which of the
            # two clocks fires first is a race -- the frames are milliseconds
            # apart, and ``future.result`` returns a reply that landed just
            # after its own deadline instead of raising -- so both orderings
            # must raise the same exception.
            if reply.envelope.get("status") == "timeout":
                raise WorkerQueryTimeout(
                    f"query {query_id} timed out in the runtime after "
                    f"{timeout}s (§4.4)",
                    reply=reply,
                )
            raise WorkerRuntimeLost(
                f"query {query_id} failed in the runtime: "
                f"{reply.envelope.get('status')!r} (§4.4)",
                reply=reply,
            )
        raw = envelope.get("response")
        if isinstance(raw, str):
            return raw
        return json.dumps(envelope)

    def _await_reply_or_pause(
        self,
        future: "futures.Future[Reply]",
        query_id: str,
        timeout: float,
        *,
        stop_event: Optional["threading.Event"] = None,
    ) -> "Reply":
        """Wait for *future*, answering a pause the way the policy says.

        ``future.result(timeout=...)`` cannot be interrupted, so a plain wait
        turns a pause into a TIMEOUT -- and a timeout is the one verdict answered
        by killing the worker. Slicing the wait keeps both verdicts honest: the
        deadline is still this side's (the last slice ends on it), and a pause is
        observed within one slice of being requested.

        What is DONE with an observed pause is
        :data:`PAUSE_WHILE_IN_FLIGHT_QUERY`, read at exactly one site below.
        Under ``PAUSE_ABANDON`` the wait ends at the next slice and the pause is
        raised at once. Under ``PAUSE_HOLD`` the wait continues -- the child is
        already unwinding the tool in flight -- and its reply is returned
        unchanged when it arrives, so the caller gets what the paused child
        produced instead of a verdict about the wait.

        A pause the child ANSWERS is delivered, not observed (D4): the reader
        resolves the future with it, and a resolved future outranks both
        verdicts above -- otherwise the policy would be deciding what to do
        about a wait that has already ended, and the report the parked child
        produced would be thrown away.

        Either way the pause can never surface as a TIMEOUT: at the deadline, a
        pause that was observed raises :class:`WorkerQueryPaused`, and only a
        query nobody paused ends in ``futures.TimeoutError`` -- unchanged, for
        the caller's existing handler.

        STOP (F3) PREEMPTS ALL OF IT: the kill switch the session bus binds to
        the TURN-RUNNING thread (:func:`tools.cancellation.active_stop_event`)
        is read at the top of every slice, BEFORE the pause frame, the pause
        flag and the deadline, and it is checked with the precedence
        ``signal_bus.wait`` and ``WorkerThread._wait_interrupt_reason`` use. It
        bypasses :data:`PAUSE_WHILE_IN_FLIGHT_QUERY` entirely: the policy is
        about a pause (a wind-down that waits for the child's own reply) and
        says nothing about a stop, which must end the wait at the next slice
        whatever the policy is. What it RETURNS is the INTERRUPTED reply
        (:func:`_interrupted_reply`), not a verdict, so the dispatcher hands
        back the same envelope thread mode produces -- the worker is not
        blamed, not killed and NOT TOLD: a stop is turn-scoped, so no control
        frame, no cancel, nothing is written to the child.

        *stop_event* is that SAME binding reaching a waiter that runs on another
        thread (``dispatch_query_async``'s daemon waiter, where nothing is
        bound because the stop lives on the SUBMITTING thread): the dispatcher
        snapshots the thread's event and the slice check polls that object, so
        both halves read one kill switch instead of the async half reading none.
        """
        started = time.monotonic()
        deadline = started + float(timeout)
        pause_observed = False
        pause_frame_status = ""
        # The ONE read site for the policy constant (tests/test_pause_in_flight_policy.py
        # pins this): resolved once here, compared below.
        _pause_policy = PAUSE_WHILE_IN_FLIGHT_QUERY
        try:
            while True:
                remaining = deadline - time.monotonic()
                if future.done():
                    # An ANSWERED wait outranks every verdict about the wait:
                    # once a frame has resolved the future, what the caller is
                    # owed is that frame -- a verdict here would throw away a
                    # report that already exists and cannot be re-obtained.
                    # The one frame this can lose the race to is a pause the
                    # reader both recorded and delivered (D4), which is why the
                    # answer is checked before the observation below.
                    return future.result()
                _stop_reason = _bound_stop_reason(stop_event=stop_event)
                if _stop_reason is not None:
                    # The kill switch, read FIRST and read HERE ONLY: every
                    # slice passes through this line (the ``continue`` below
                    # goes back to the top), so one read site covers the whole
                    # wait and no second branch can disagree with it.
                    #
                    # Nothing is sent to the child: a stop is turn-scoped and
                    # says nothing about the worker, so the query is abandoned
                    # exactly as a timed-out one is -- forgotten, so a reply
                    # the body may still produce is dropped rather than handed
                    # to the next dispatch (§4.8).
                    self._pending.pop(query_id, None)
                    return _interrupted_reply(
                        query_id,
                        _stop_reason,
                        elapsed_seconds=time.monotonic() - started,
                    )
                _observed = self._pause_observations.get(query_id)
                if _observed is not None:
                    # A pause FRAME is an observation about the wait, never a
                    # verdict about the query: the reader records it while it
                    # hands the frame to the future above, so the wait continues
                    # and the delivered answer still wins.
                    pause_observed = True
                    pause_frame_status = _observed
                    if _pause_policy == PAUSE_ABANDON:
                        raise WorkerQueryPaused(
                            f"query {query_id} was abandoned: the session was "
                            "paused while it was in flight (§4.3)",
                            reply=_terminal_reply(query_id, "pause"),
                        )
                if remaining <= 0:
                    if pause_observed:
                        raise WorkerQueryPaused(
                            (
                                f"query {query_id} was paused in the worker: "
                                f"the reply carries {pause_frame_status!r} "
                                "(§4.3)"
                                if pause_frame_status
                                else f"query {query_id} was abandoned: the "
                                "session was paused while it was in flight "
                                "(§4.3)"
                            ),
                            reply=_terminal_reply(query_id, "pause"),
                        )
                    raise futures.TimeoutError()
                try:
                    return future.result(
                        timeout=min(remaining, DISPATCH_PAUSE_POLL_SECONDS)
                    )
                except futures.TimeoutError:
                    if future.done():
                        # A reply landed inside the slice that just expired: go
                        # back to the top, where the answer is returned before
                        # any verdict about the wait can be (D4).
                        continue
                    if self._pause_requested.is_set():
                        pause_observed = True
                        if _pause_policy == PAUSE_ABANDON:
                            raise WorkerQueryPaused(
                                f"query {query_id} was abandoned: the session "
                                "was paused while it was in flight (§4.3)",
                                reply=_terminal_reply(query_id, "pause"),
                            ) from None
        finally:
            self._pause_observations.pop(query_id, None)

    def dispatch_query_async(
        self,
        query: str,
        *,
        timeout: float = 120.0,
        query_id: Optional[str] = None,
        on_result: Optional[Callable[[str, Optional["Reply"], Optional[BaseException]], None]] = None,
    ) -> str:
        """Send *query* and return its ``query_id`` WITHOUT waiting (§4.8).

        This is the submission half of :meth:`dispatch_query`: same frame, same
        correlation table, same failure surface when the frame cannot be sent --
        it simply does not block the caller for the answer. The answer arrives
        later on *on_result*, and that callback is the ONLY channel a reply can
        take: the reader thread pops ``self._pending`` by ``query_id`` (§4.8), so
        a caller that does not supply *on_result* has thrown the reply away by
        choice, not by accident.

        *query_id*, when given, is used verbatim as the correlation id. The
        supervisor passes the job_id it already registered, so the registry,
        the child's own per-query bookkeeping (``worker_runtime_main`` keys its
        reply pump on the same id) and the frame all name the job the same way.

        *on_result* is called exactly once, from this runtime's daemon waiter
        thread, as ``on_result(query_id, reply, error)``:

        * ``error is None`` -- *reply* is the runtime's own frame; read
          ``reply.ok`` and ``reply.envelope``. An envelope reporting
          ``status="interrupted"`` (``interrupted: true``) means the WAIT was
          ended by the operator's STOP: the query was NOT cancelled and the
          worker may still be running it.
        * ``error`` is a :class:`WorkerQueryTimeout` -- no reply inside
          *timeout*; ``error.reply`` is the synthesised terminal frame.
        * ``error`` is a :class:`WorkerQueryPaused` -- a pause was requested
          while the query was in flight, so the query was ABANDONED: nothing
          will answer it, and the worker is paused rather than stopped.
        * ``error`` is anything else -- the stream ended or the waiter was torn
          down; the runtime is gone.

        Exceptions from *on_result* are logged and swallowed: it runs on a
        daemon thread nobody is waiting on, so letting one escape would kill the
        only consumer of this reply and turn a reporting bug into a leak.
        """
        outbox = self._require_sendable("dispatch_query")
        resolved_id = str(query_id) if query_id else uuid.uuid4().hex
        if resolved_id in self._pending:
            raise ValueError(
                f"query id {resolved_id!r} is already in flight on the runtime "
                f"for {self._spec['worker']!r}; a second dispatch under the same "
                "id would steal the first one's reply (§4.8)"
            )
        future: "futures.Future[Reply]" = futures.Future()
        self._pending[resolved_id] = future
        try:
            outbox.put(
                DispatchQuery(
                    query_id=resolved_id,
                    query=str(query),
                    timeout_seconds=float(timeout),
                )
            )
        except BaseException:
            # Nothing was sent, so nothing may ever answer this id: forget it
            # rather than leave a future no reply can reach (§4.8).
            self._pending.pop(resolved_id, None)
            raise
        # Snapshot the CALLING thread's stop binding HERE: the stop lives on
        # this thread's TLS and the waiter below runs on its own daemon thread,
        # where no stop is bound -- without the snapshot the async half would
        # wait out its whole budget after an operator stop. ``None`` (no stop
        # bound, or no cancellation module) leaves the wait exactly as it was.
        stop_event = _captured_stop_event()
        threading.Thread(
            target=self._await_async_reply,
            args=(resolved_id, future, float(timeout), on_result, stop_event),
            name=f"worker-async-{resolved_id[:8]}",
            daemon=True,
        ).start()
        return resolved_id

    def _await_async_reply(
        self,
        query_id: str,
        future: "futures.Future[Reply]",
        timeout: float,
        on_result: Optional[Callable[[str, Optional["Reply"], Optional[BaseException]], None]],
        stop_event: Optional["threading.Event"] = None,
    ) -> None:
        """Wait for an async query's reply and hand it to *on_result* (§4.8).

        The wait goes through :meth:`_await_reply_or_pause`, exactly like the
        synchronous half. A bare ``future.result`` here turned a pause into a
        TIMEOUT -- the one verdict whose answer is to KILL the worker -- and it
        did so only after the whole budget had run out, long after the operator
        asked the worker to stop *working*. Both halves therefore reach the same
        verdict under the same policy (:data:`PAUSE_WHILE_IN_FLIGHT_QUERY`).

        *stop_event* is the submitting thread's stop binding, snapshotted at
        dispatch time: this thread has none of its own, and handing it to the
        wait is what makes the STOP reach the async half too. It arrives as the
        INTERRUPTED reply (``error is None``), the same envelope the sync half
        returns.
        """
        reply: Optional["Reply"] = None
        error: Optional[BaseException] = None
        try:
            reply = self._await_reply_or_pause(
                future, query_id, timeout, stop_event=stop_event
            )
        except WorkerQueryPaused as exc:
            # PAUSED -- neither completed nor timed out: abandoned either at the
            # next slice (``PAUSE_ABANDON``) or at its own deadline
            # (``PAUSE_HOLD``). The two consequences are the same ones the
            # synchronous path spells out (worker_thread.py ``_action_query``):
            # nothing may be reported as this query's answer, and the worker
            # must NOT be killed (a pause means "stop working",
            # not "stop existing"). Forgotten first, so a reply the body produces
            # later is dropped rather than handed to the next dispatch (§4.8).
            # Then handed to *on_result* as ``error``: that callback is the ONLY
            # channel an async dispatch has, so the job record closes as a pause
            # instead of sitting in flight forever.
            self._pending.pop(query_id, None)
            logging.getLogger(__name__).warning(
                "WORKER-QUERY-ABANDONED-BY-PAUSE query=%r worker=%r: a pause was "
                "requested while this query was in flight, so it was abandoned "
                "rather than completed or timed out; the worker is paused, not "
                "stopped (§4.3)",
                query_id,
                self._spec.get("worker"),
            )
            error = exc
        except futures.TimeoutError:
            # Same rule as the synchronous path: forget the query so a late
            # reply cannot be handed to the next dispatch (§4.8).
            self._pending.pop(query_id, None)
            error = WorkerQueryTimeout(
                f"query {query_id} got no reply within {timeout}s (§4.4)",
                reply=_terminal_reply(query_id, "timeout"),
            )
        except BaseException as exc:  # noqa: BLE001 - cancelled / torn down
            self._pending.pop(query_id, None)
            error = exc
        if on_result is None:
            return
        try:
            on_result(query_id, reply, error)
        except BaseException as exc:  # noqa: BLE001 - a reporter must not leak
            print(
                f"worker_runtime_process: on_result for query {query_id!r} of "
                f"{self._spec['worker']!r} raised {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )

    # ------------------------------------------------------------------
    # Control plane (§10)
    # ------------------------------------------------------------------

    def stop(self, *, timeout: float = ACK_TIMEOUT_SECONDS) -> bool:
        """Detach the worker without terminating it (§4.3).

        Returns the ``control_ack.ok`` the runtime sent. A refusal is an answer
        and not an exception -- it tells the caller the runtime is alive and
        declined -- so ``False`` here is information, not a failure.
        """
        return self._control("stop", timeout=timeout).ok

    def pause(self, *, timeout: float = ACK_TIMEOUT_SECONDS) -> bool:
        """Pause the worker's turn loop (§4.3); see :meth:`stop`."""
        return self._control("pause", timeout=timeout).ok

    def resume(self, *, timeout: float = ACK_TIMEOUT_SECONDS) -> bool:
        """Resume a paused worker (§4.3); see :meth:`stop`."""
        return self._control("resume", timeout=timeout).ok

    def request_pause(self, *, timeout: float = ACK_TIMEOUT_SECONDS) -> bool:
        """Pause a worker that may be BLOCKED inside a dispatched query (§4.3).

        Two halves, and both are needed:

        * ``_pause_requested`` is raised HERE first, in this process, before any
          frame is sent. That is the half the child cannot do for us: the wait a
          pause has to interrupt runs on this side of the socket, in
          :meth:`dispatch_query`.
        * the ``control pause`` frame then tells the live child, whose own
          ``pause`` sets the worker's park event, enters reading mode (every tool
          but ``Respond`` is refused) and unwinds the tool call in flight.

        Order matters: raising the flag first means the waiter in this process
        sees the pause even when the child never answers. What it then does is
        :data:`PAUSE_WHILE_IN_FLIGHT_QUERY`: ``PAUSE_ABANDON`` abandons the
        in-flight query at the next slice, while the ``PAUSE_HOLD`` default
        keeps waiting for the child's own reply and reports it when it arrives.
        A pause is never reported as a TIMEOUT either way -- that verdict's
        answer is to kill the worker -- so a held query whose child never
        answers ends at its deadline as a pause, closed rather than left
        running.

        Returns the ack, like :meth:`pause`. A runtime that never answers is
        ``False`` rather than an exception: the local half has already taken
        effect, so there is nothing left to rescue -- and a pause must not raise
        out of an operator's button.
        """
        self._pause_requested.set()
        try:
            return bool(self.pause(timeout=timeout))
        except (WorkerRuntimeLost, WorkerQueryTimeout):
            return False

    def clear_pause(self, *, timeout: float = ACK_TIMEOUT_SECONDS) -> bool:
        """Undo :meth:`request_pause`: lift the local latch, then tell the child.

        The local flag is cleared first and unconditionally: it exists to stop a
        WAITER in this process, and leaving it set after somebody explicitly
        resumed the worker would abandon every later query of it. The frame is
        what actually lets the body run again, so its ack is still returned.
        """
        self._pause_requested.clear()
        try:
            return bool(self.resume(timeout=timeout))
        except (WorkerRuntimeLost, WorkerQueryTimeout):
            return False

    def kill(self, *, timeout: float = ACK_TIMEOUT_SECONDS) -> bool:
        """Kill the worker, then the runtime process (§4.3, §10).

        Two halves, in this order: ``control kill`` kills the *worker* while the
        process -- and therefore the ack channel -- is still up, and
        :meth:`close` then sends ``shutdown`` and joins the process with the same
        bounded patience it always had (§3.3).

        The return value is the ack, not a guarantee. An ack that never arrives
        is tolerated: a runtime that died while handling ``kill`` has already
        produced the outcome this call exists to produce, and :meth:`close`
        asserts the process really is gone before returning. A runtime that was
        already lost *before* the frame was sent still raises
        :class:`WorkerRuntimeLost` -- nothing was asked of it and the caller
        deserves to know -- but only after ``close`` has made sure nothing is
        left running.
        """
        acknowledged = False
        try:
            acknowledged = bool(self._control("kill", timeout=timeout).ok)
        except (WorkerRuntimeLost, WorkerQueryTimeout):
            # "No usable answer from a runtime we are killing anyway." The
            # forceful half below is what actually makes the promise true, so
            # this is not swallowed unverified: close() asserts.
            acknowledged = False
        finally:
            self.close()
        return acknowledged

    def update_config(
        self,
        config: Dict[str, Any],
        *,
        timeout: float = ACK_TIMEOUT_SECONDS,
    ) -> ConfigAck:
        """Push a config patch to the runtime's agent mailbox (§4.9, W9).

        Returns the runtime's own verdict rather than a bool, because the two
        halves of it are not interchangeable: ``ok`` says the frame was accepted
        and ``tier`` says whether the running agent can apply it in place
        (``hot_swap``) or needs a fresh runtime (``requires_respawn``). A caller
        that reports "applied" on ``ok=True`` alone is reporting something this
        side never promised -- and a worker that must be respawned anyway is a
        decision for the supervisor, not something to guess at here.

        Raises :class:`WorkerRuntimeUnsupported` when the handshake did not
        advertise ``config_update``: an old runtime ignores the frame in silence,
        so sending it would look like success and answer nothing.
        """
        if not self.supports(CAPABILITY_CONFIG_UPDATE):
            raise WorkerRuntimeUnsupported(
                f"the runtime for {self._spec['worker']!r} did not advertise "
                f"{CAPABILITY_CONFIG_UPDATE!r} in its hello: it would ignore a "
                f"config_update frame instead of answering it (§4.5)"
            )
        outbox = self._require_sendable("config_update")
        request_id = self._request_ids.next()
        slot = self._register_ack(request_id)
        outbox.put(ConfigUpdate(request_id=request_id, config=dict(config or {})))
        message = self._await_ack(
            request_id, slot, timeout, what="config_update"
        )
        return message

    def cancel(
        self,
        reason: str = CANCEL_REASON_OPERATOR_KILL,
        deadline_ms: int = CANCEL_DEADLINE_MS,
        *,
        timeout: float = ACK_TIMEOUT_SECONDS,
    ) -> str:
        """Ask the runtime to interrupt the in-flight turn (§4.3, §5.4).

        Returns the first rung of the ack ladder -- ``"accepted"`` or
        ``"refused"`` -- rather than a bool, because refusal is a verdict about
        the worker ("nothing is running") and folding it into ``False`` would
        throw away the half of the answer the caller can act on.

        Later rungs (``observed`` / ``completed``) arrive with nobody waiting and
        are dropped by :meth:`_deliver_ack` by design: cancellation here is
        latest-wins, so making the caller's latency depend on how long the turn
        takes to notice would be a latency bug wearing a thoroughness costume.
        """
        outbox = self._require_sendable("cancel")
        request_id = self._request_ids.next()
        slot = self._register_ack(request_id)
        outbox.put(
            Cancel(
                request_id=request_id,
                reason=str(reason),
                deadline_ms=int(deadline_ms),
            )
        )
        message = self._await_ack(request_id, slot, timeout, what="cancel")
        return str(message.phase)

    def ping(self, *, timeout: float = PING_TIMEOUT_SECONDS) -> bool:
        """Ask the runtime whether it is still there; never raises (§4.4).

        ``True`` only when the ``pong`` carrying *our* nonce came back within
        ``timeout``. Every other outcome -- a stream already gone, a runtime
        that was never started, a peer that stays silent, an outbox that
        refuses the frame -- is ``False``. Raising here would force the caller
        to wrap a liveness probe in the very ``try`` the probe exists to make
        unnecessary, and would dress two different *answers* ("gone", "wedged")
        up as two *errors*.

        The frame is answered by the child's frame pump, not its work loop, so
        a ``True`` means "this process is alive and reading its socket" even
        while a query is still running.
        """
        try:
            outbox = self._require_sendable("ping")
        except WorkerRuntimeLost:
            return False
        with self._acks_lock:
            self._ping_nonce += 1
            nonce = self._ping_nonce
            slot = _AckSlot()
            self._pings[nonce] = slot
        try:
            outbox.put(Ping(nonce=nonce))
        except Exception:  # noqa: BLE001 -- an unwritable outbox is "no answer"
            with self._acks_lock:
                self._pings.pop(nonce, None)
            return False
        woken = slot.event.wait(timeout)
        with self._acks_lock:
            self._pings.pop(nonce, None)
        # Woken is not answered: ``_on_eof`` closes the slot *empty*, which is
        # how a pong is told apart from the end of the stream (§4.7).
        return (
            woken
            and slot.message is not None
            and slot.message.nonce == nonce
        )

    def _control(
        self, action: str, *, timeout: float = ACK_TIMEOUT_SECONDS
    ) -> ControlAck:
        """Send one ``control`` verb and wait for exactly one ``control_ack``.

        The two failures are kept apart on purpose: a dead stream is
        :class:`WorkerRuntimeLost` (respawn, do not retry) and a live-but-silent
        runtime is :class:`WorkerQueryTimeout` (look at the worker, retry, or
        escalate to :meth:`kill`). Collapsing them would leave the caller unable
        to tell "there is nothing there" from "there is something there that is
        not answering".
        """
        outbox = self._require_sendable(f"control {action!r}")
        request_id = self._request_ids.next()
        slot = self._register_ack(request_id)
        outbox.put(Control(request_id=request_id, action=action))
        message = self._await_ack(
            request_id, slot, timeout, what=f"control {action!r}"
        )
        return message

    def _register_ack(self, request_id: str) -> _AckSlot:
        """Open a slot for *request_id* before the frame is sent (§10).

        Registered first, sent second: the ack can come back on the reader
        thread the instant the runtime sees the request, and a slot created
        after the send would miss it and cost the caller a full timeout.
        """
        slot = _AckSlot()
        with self._acks_lock:
            self._acks[request_id] = slot
        return slot

    def _await_ack(
        self,
        request_id: str,
        slot: _AckSlot,
        timeout: float,
        *,
        what: str,
    ) -> Any:
        """Wait for *slot* to close, or fail with the reason it could not (§10).

        Three ways out, and they are not interchangeable: woken with a frame
        (the ack), woken without one (the stream ended --
        :class:`WorkerRuntimeLost` now, not in ``timeout`` seconds), or never
        woken (a live runtime that did not answer --
        :class:`WorkerQueryTimeout`).
        """
        if slot.message is None and self._lost:
            with self._acks_lock:
                self._acks.pop(request_id, None)
            raise WorkerRuntimeLost(
                f"the runtime for {self._spec['worker']!r} is gone: {what} "
                f"{request_id} could not be sent (§4.7)",
                reply=_terminal_reply(request_id, "runtime_lost"),
            )
        if not slot.event.wait(timeout):
            # Forget the request: a late ack must not close a later one, and
            # nothing else may wait on this id (§10).
            with self._acks_lock:
                self._acks.pop(request_id, None)
            if self._lost:
                raise WorkerRuntimeLost(
                    f"the runtime for {self._spec['worker']!r} is gone: stream "
                    f"ended while waiting for {what} {request_id} (§4.7)",
                    reply=_terminal_reply(request_id, "runtime_lost"),
                )
            raise WorkerQueryTimeout(
                f"{what} {request_id} got no ack within {timeout}s (§4.4)",
                reply=_terminal_reply(request_id, "ack_timeout"),
            )
        if slot.message is None:
            # Woken by _on_eof: the end of the stream closed the slot empty.
            raise WorkerRuntimeLost(
                f"the runtime for {self._spec['worker']!r} is gone: stream ended "
                f"while waiting for {what} {request_id} (§4.7)",
                reply=_terminal_reply(request_id, "runtime_lost"),
            )
        return slot.message

    def _require_sendable(self, what: str) -> _Outbox:
        """The outbox, or :class:`WorkerRuntimeLost` if there is nobody to ask."""
        if self._lost:
            raise WorkerRuntimeLost(
                f"the runtime for {self._spec['worker']!r} is gone: cannot send "
                f"{what} (§4.7)",
                reply=_terminal_reply("", "runtime_lost"),
            )
        if self._outbox is None:
            raise WorkerRuntimeLost(
                f"the runtime for {self._spec['worker']!r} was never started "
                "(§3.3)",
                reply=_terminal_reply("", "not_started"),
            )
        return self._outbox

    # ------------------------------------------------------------------
    # Observation
    # ------------------------------------------------------------------

    @property
    def pid(self) -> Optional[int]:
        """OS pid of the runtime process, or ``None`` before :meth:`start`."""
        return None if self._process is None else self._process.pid

    @property
    def alive(self) -> bool:
        """True while the runtime process is running (§4.4 ``hello``/EOF)."""
        return self._process is not None and self._process.is_alive()

    @property
    def child_pid(self) -> Optional[int]:
        """The runtime process pid, for stop diagnostics (§5.1)."""
        return self.pid

    def is_body_alive(self) -> bool:
        """True while the runtime process itself is still running.

        The verification probe of the stop path (§5.1): it answers from the
        process object when there is one and otherwise falls back to a
        signal-0 probe of the pid, so a body that outlived its ``SIGKILL`` is
        never silently forgotten.
        """
        process = self._process
        if process is not None:
            try:
                return bool(process.is_alive())
            except Exception:  # pragma: no cover - defensive
                pass
        pid = self.pid
        if not pid:
            return False
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False
        return True

    @property
    def lost(self) -> bool:
        """True once the stream ended: EOF, a protocol error, or a fatal frame."""
        return self._lost

    @property
    def hello(self) -> Optional[Hello]:
        """The runtime's ``hello`` frame, once received (§4.4)."""
        return self._hello

    @property
    def capabilities(self) -> frozenset:
        """Capability names from ``hello``; empty before the handshake (§4.5)."""
        return self._capabilities

    def supports(self, capability: str) -> bool:
        """True when the runtime advertised *capability* in its ``hello``."""
        return capability in self._capabilities

    @property
    def accepted(self) -> frozenset:
        """``query_id`` values the runtime acknowledged, for correlation checks."""
        return frozenset(self._accepted)

    # ------------------------------------------------------------------
    # Reader
    # ------------------------------------------------------------------

    def _read_loop(self) -> None:
        """Drain the socket on its own thread until it ends (§11.2 rule 1)."""
        sock = self._sock
        decoder = self._decoder
        assert sock is not None and decoder is not None  # start() ran
        try:
            while True:
                chunk = sock.recv(RECV_CHUNK_BYTES)
                if not chunk:
                    break
                for frame in decoder.feed(chunk):
                    self._route(frame)
        except (OSError, WorkerRuntimeProtocolError) as exc:
            # A decoder that refuses the stream has already decided the
            # connection is unusable (§4.5); letting the exception escape this
            # thread would skip _on_eof and leave every pending query waiting
            # out its timeout instead of failing now.
            print(
                f"worker_runtime_process: reader for {self._spec['worker']!r} "
                f"stopped: {exc}",
                file=sys.stderr,
            )
        finally:
            self._on_eof()

    def _route(self, frame: Dict[str, Any]) -> None:
        """Hand one decoded frame to its consumer (§4.4)."""
        kind = frame["kind"]
        if kind == Hello.KIND:
            self._hello = Hello.from_frame(frame)
            # W9: capabilities are read off the handshake itself. An older
            # runtime sends a hello without them, which decodes to an empty
            # tuple (§4.5) -- an empty set here is the feature-detect result,
            # not a parse failure.
            self._capabilities = frozenset(self._hello.capabilities)
            self._hello_event.set()
            return
        if kind == QueryAccepted.KIND:
            message = QueryAccepted.from_frame(frame)
            self._accepted.add(message.query_id)
            accepted = self._accepted_events.get(message.query_id)
            if accepted is not None:
                accepted.set()
            return
        if kind == Reply.KIND:
            message = Reply.from_frame(frame)
            # A pause frame ANSWERS a waiting dispatch (D4): it carries the text
            # the worker had written when it was parked, and that is the only
            # report the caller will ever get from this query -- the body writes
            # nothing more until it is resumed. So it is DELIVERED below like
            # any other reply, instead of being recorded and dropped on the
            # floor, which left the caller waiting out a budget for an answer
            # that could not arrive.
            #
            # It is still recorded as an OBSERVATION (§4.3), for the wait that
            # raced the frame: the waiter reads that record to report a pause
            # rather than a bare timeout of a healthy worker. The record never
            # outranks a delivered reply -- the waiter checks the future first.
            # One frame, one query id.
            _status = (message.envelope or {}).get("status")
            if _status in PAUSE_REPLY_STATUSES and message.query_id in self._pending:
                self._pause_observations[message.query_id] = str(_status)
            future = self._pending.pop(message.query_id, None)
            if future is None or future.done():
                # Nothing is waiting: a reply for a timed-out query, or for one
                # this generation never sent. Dropping it is the whole point of
                # correlating on query_id rather than on arrival order (§4.8).
                print(
                    "worker_runtime_process: dropping a reply nobody is waiting "
                    f"for (query_id={message.query_id!r}) (§4.8)",
                    file=sys.stderr,
                )
                return
            future.set_result(message)
            return
        if kind == Bye.KIND:
            self._bye_seen = True
            return
        if kind == Fatal.KIND:
            self._fatal = Fatal.from_frame(frame)
            return
        if kind == ControlAck.KIND:
            self._deliver_ack(ControlAck.from_frame(frame))
            return
        if kind == CancelAck.KIND:
            self._deliver_ack(CancelAck.from_frame(frame))
            return
        if kind == ConfigAck.KIND:
            self._deliver_ack(ConfigAck.from_frame(frame))
            return
        if kind == Pong.KIND:
            self._deliver_pong(Pong.from_frame(frame))
            return
        # S4b: the supervisory frames are routed, not swallowed. The child
        # publishes ``event`` / ``heartbeat`` / ``worker_state``; each one is
        # decoded here and handed to the sink the handle installed. Decode and
        # delivery share one guard (``_deliver``) because both run on the
        # reader thread with no lock held: a frame the sink chokes on may cost
        # the stream that frame, never the connection (§4.7).
        if kind == Event.KIND:
            self._deliver(Event, frame)
            return
        if kind == Heartbeat.KIND:
            self._deliver(Heartbeat, frame)
            return
        if kind == WorkerState.KIND:
            self._deliver(WorkerState, frame)
            return
        # Every from-runtime kind the protocol declares is routed above, so a
        # *valid* frame that still lands here is one this stage has no consumer
        # for. The decoder already owns the "malformed stream" refusal (§4.5),
        # so an unexpected valid frame is a scope fact, not a protocol error:
        # log it and go on.
        print(
            f"worker_runtime_process: ignoring {kind} frame (no consumer at "
            f"this stage)",
            file=sys.stderr,
        )

    def _deliver(self, message_type: Any, frame: Dict[str, Any]) -> None:
        """Decode one supervisory frame and hand it to ``self._on_frame`` (S4b).

        Runs on the reader thread with no lock held, so the sink is free to
        call back into the runtime. A sink that raises -- or a payload this
        side cannot read -- is reported and dropped: these frames are
        observational (§4.4), and letting the exception escape ``_route`` would
        end ``_read_loop`` and mark the runtime lost over something no caller
        can act on.
        """
        sink = self._on_frame
        if sink is None:
            return
        try:
            sink(message_type.from_frame(frame))
        except Exception as exc:  # noqa: BLE001 -- the stream must survive it
            print(
                "worker_runtime_process: dropping an unreadable or unhandled "
                f"{message_type.KIND} frame: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )

    def _deliver_ack(self, message: Any) -> None:
        """Close the request *message* answers, if anyone is still waiting (§10).

        Runs on the reader thread, so it never blocks and never sleeps: a control
        verb that has not been called yet must not cost the stream a single
        ``recv``. An unknown id is dropped **silently** on purpose -- the later
        rungs of the cancel ladder (``observed`` / ``completed``) arrive after
        their first rung already closed the slot, and a duplicate ack is a
        runtime bug the caller cannot act on, so there is nothing truthful to
        raise and nothing useful to say.
        """
        with self._acks_lock:
            slot = self._acks.pop(message.request_id, None)
        if slot is None:
            return
        slot.message = message
        slot.event.set()

    def _deliver_pong(self, message: Pong) -> None:
        """Close the probe that *message* answers, if anyone is still waiting.

        Runs on the reader thread, so it never blocks and never sleeps. An
        unknown nonce is dropped **silently**: a pong that arrives after its
        ping timed out is the normal race between the two sides' clocks, not a
        runtime bug, and there is nothing truthful to raise about it (§10).
        """
        with self._acks_lock:
            slot = self._pings.pop(message.nonce, None)
        if slot is None:
            return
        slot.message = message
        slot.event.set()

    def _eof_reply(self, query_id: str) -> "Reply":
        """Build the reply that ends a query whose stream just went away (D4b).

        EOF used to resolve EVERY pending future with
        :func:`_terminal_reply` with ``'runtime_lost'``.  That is the
        truth about the STREAM and a lie about a PAUSED query: a pause stops
        the runtime deliberately, the stream ends because the session was
        paused, and the caller was then handed ``WorkerRuntimeLost`` -- a
        verdict whose answer is to respawn or kill a worker that did exactly
        what it was told.  The pause path is already able to report an
        intermediate result (:func:`_paused_report`), so all that is needed
        here is a reply whose ``status`` is one of the two pause spellings,
        which ``_result_or_verdict``'s pause row ranks above ``ok`` and turns
        into that report instead of a verdict.

        A pause is the ONLY thing that changes this: with no pause requested
        and no pause frame seen for this query, the reply is the same
        ``runtime_lost`` terminal frame as before, byte for byte, so a runtime
        that genuinely died still fails its query terminally.  The observation
        is preferred over the request because it names the spelling the child
        actually chose (``pause`` / ``paused``); a request with no observation
        has no frame to quote and uses ``'pause'``, the status the pause path
        itself synthesises (:meth:`_await_reply_or_pause`).
        """
        observed = self._pause_observations.get(query_id)
        if observed is None and not self._pause_requested.is_set():
            return _terminal_reply(query_id, "runtime_lost")
        return Reply(
            query_id=query_id,
            ok=False,
            envelope={"status": observed if observed is not None else "pause", "response": None},
            elapsed_seconds=0.0,
        )

    def _on_eof(self) -> None:
        """Fail every still-pending query with a terminal ``reply`` (§4.7)."""
        self._lost = True
        for query_id, future in list(self._pending.items()):
            if not future.done():
                future.set_result(self._eof_reply(query_id))
        self._pending.clear()
        # A control verb waiting on an ack must fail now rather than wait out
        # its timeout: the ack can never arrive on a dead stream. The slot is
        # closed *empty*, which is how ``_await_ack`` tells "woken with no
        # frame" (lost) from "never woken" (slow).
        # An outstanding ``ping`` must fail just as fast: a probe that waits
        # out its whole timeout on a stream that has already ended would report
        # "wedged" for a runtime that is simply gone (§4.7).
        with self._acks_lock:
            orphans = list(self._acks.values())
            self._acks.clear()
            ping_orphans = list(self._pings.values())
            self._pings.clear()
        for slot in orphans + ping_orphans:
            slot.event.set()


def _paused_report(
    query_id: str, envelope: Dict[str, Any], status: str
) -> str:
    """Turn a paused child's REPLY into the INTERMEDIATE report it is (D4).

    A pause frame is the third thing a reply can be, beside an answer and a
    failure: the child stopped WORKING, but it is healthy, it answered, and what
    it wrote before it parked is the whole of its output -- nothing more will
    arrive until an operator resumes it. Neither of the other two readings is
    honest about that, so this one is made explicit:

    * returned as plain text it is the quietest lie of the three -- the caller
      acts on a half-written turn as if the query had completed;
    * raised as a verdict it becomes dead air for a report that already exists.

    So the frame comes back as a JSON OBJECT (the same string channel every
    reply takes to the caller) that carries the child's text under ``response``
    and marks itself INTERMEDIATE with a boolean a caller can branch on, never
    a word it has to interpret. The tool that dispatched the query reads the
    marker, adds the partial evidence and the instruction to stop, and hands
    that to the caller (``worker_thread._action_query``).

    Pure, like :meth:`_result_or_verdict` whose pause row is the only caller.
    """
    text = envelope.get("response")
    if not isinstance(text, str):
        # The child's own pause envelope spells its text ``content``.
        text = envelope.get("content")
    return json.dumps(
        {
            "status": "paused",
            "pause_status": status,
            "intermediate": True,
            "query_id": query_id,
            "response": text if isinstance(text, str) else "",
        }
    )


def _terminal_reply(query_id: str, status: str) -> Reply:
    """Build the ``Reply`` that ends a query this side had to give up on.

    Synthesised rather than invented at each call site so every failure path
    hands the caller the same shape it would have got from a live runtime: an
    ``ok=False`` frame carrying a ``status`` (§4.4).
    """
    return Reply(
        query_id=query_id,
        ok=False,
        envelope={"status": status, "response": None},
        elapsed_seconds=0.0,
    )


def _captured_stop_event() -> Optional["threading.Event"]:
    """The operator stop event bound to the *calling* thread, or ``None``.

    ``tools.cancellation`` binds the stop on the thread that RUNS the turn, and
    the async reply waiter runs on a daemon thread of its own -- so the waiter's
    own TLS binding is always empty and a read there could never see the stop.
    The submitting thread can see it, so :meth:`dispatch_query_async`
    snapshots the event object here and the waiter polls that same object for
    the life of the wait (:func:`_bound_stop_reason` accepts it as
    ``stop_event``).

    Lazy and failure-silent, exactly like the read it feeds: no cancellation
    module, or no binding, can only ever mean "no stop" -- never a new way for
    a dispatch or a reply wait to raise.
    """
    try:
        from tools.cancellation import active_stop_event
    except Exception:  # pragma: no cover - cancellation module always present
        return None
    try:
        return active_stop_event()
    except Exception:  # pragma: no cover - defensive, mirror of the import
        return None


def _bound_stop_reason(
    stop_event: Optional["threading.Event"] = None,
) -> Optional[str]:
    """The reason the operator stop should end the wait now, or ``None``.

    Two sources, one verdict. The stop flag lives on the WAITING thread's TLS
    binding (``tools.cancellation``): the SYNCHRONOUS reply wait runs on the
    turn thread, the same thread the stop is bound on, so a bound-and-set event
    is proof the operator asked this wait to get out -- and proof it is *this*
    wait, not some other thread's. The ASYNC wait runs on a daemon thread where
    nothing is bound, so it passes the event its dispatcher snapshotted on the
    submitting thread instead. Both are checked: either being set ends the wait.

    Unbound (``None``) or clear means "no stop": the wait keeps its old
    behaviour untouched. The import is lazy and failure-silent so a stubbed or
    partial ``tools.cancellation`` can only ever mean "no stop", never a new
    way for a reply wait to raise.
    """
    for event in (stop_event, _captured_stop_event()):
        if event is not None and event.is_set():
            return "stop"
    return None


def _interrupted_reply(
    query_id: str, reason: str, *, elapsed_seconds: float = 0.0
) -> Reply:
    """Build the ``Reply`` that tells the caller its *wait* was interrupted.

    Same shape the thread mode emits (``WorkerThread._interrupted_reply``): the
    envelope carries ``status="interrupted"`` and ``interrupted=True``, which
    :meth:`_result_or_verdict` hands to the caller as that envelope's JSON text
    -- so the existing terminal-status reader (``_reply_terminal_status``)
    already classifies it as interrupted and the dispatch job records
    ``work_may_still_be_running``.

    Nothing was sent to the child: the query is NOT cancelled and the worker
    may still be running it, which the envelope's ``note`` says in words.
    """
    return Reply(
        query_id=query_id,
        ok=False,
        envelope={
            "status": "interrupted",
            "interrupted": True,
            "reason": reason,
            "query_id": query_id,
            "elapsed_seconds": round(float(elapsed_seconds), 1),
            "note": (
                "Wait interrupted; the query was NOT cancelled and the "
                "worker may still be running it."
            ),
        },
        elapsed_seconds=float(elapsed_seconds),
    )

