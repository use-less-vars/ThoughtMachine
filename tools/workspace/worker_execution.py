"""Execution tracking for worker lifecycle management (extracted).

Tracks in-flight executions (docker execs, scoped containers, subprocesses,
container execs) so they can be terminated when a worker times out or is
stopped. Extracted VERBATIM from ``infra.workspace_lifecycle_manager``
(``ExecutionTracker`` plus the module helpers it relies on) so the tracker
can be reused without importing the full workspace lifecycle manager.

ContainerManager real API used here (verified against infra/container_manager.py):
- ``start(image=None, name=None, note=None)`` — request_container delegation
- ``stop(container_id)`` — idempotent, never raises
- ``remove(container_id)`` — idempotent, never raises (stops first)
- ``_session_config`` — private per-session config dict (no public property)
NOTE: ContainerManager has NO ``exec_stop`` method. ``ExecutionTracker`` calls
``exec_stop`` when the manager exposes it (forward-compat / fakes) and falls
back to ``stop(container_id)`` otherwise — stopping the container terminates
any exec running inside it.

ResourceContainerManager naming convention (infra/resource_container_manager.py):
containers are named ``tm-res-<sha256(workspace_path)[:12]>-git`` and the image
tag is ``RESOURCE_IMAGE_TAG = "tm-resource-git"``.
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import threading
import time
import uuid
from typing import Any, Callable, Dict, Optional

try:
    from agent.logging import log as _agent_log
except ImportError:
    _agent_log = None

from agent.config.defaults import EXEC_KILL_GRACE

try:
    from infra.resource_container_manager import RESOURCE_IMAGE_TAG
except ImportError:  # pragma: no cover - defensive
    RESOURCE_IMAGE_TAG = "tm-resource-git"

# Lifecycle-class exclusion for teardown. The ``thoughtmachine.worker`` label
# is a TEARDOWN-OWNERSHIP marker only: worker teardown must SKIP a
# worker-labelled container whose canonical record lifecycle class is not
# ephemeral, so long-lived (persistent/service/resource) containers are never
# reaped. Folded in at the CALL SITES of ``_terminate_container_exec`` (not
# inside ``_is_worker_owned_container``) to leave that predicate's equality
# semantics untouched. FAIL-OPEN on an unresolvable class (recordless
# container) -- see ``tools.workspace.worker_container``.
from tools.workspace.worker_container import (
    is_worker_teardown_excluded_container,
)

# Resource container name convention (see ResourceContainerManager.container_name).
_RESOURCE_NAME_PREFIX = "tm-res-"
_RESOURCE_NAME_SUFFIX = "-git"

# Container ownership labels (same conventions as tools.workspace.worker):
# the ``thoughtmachine.worker`` label carries the owning worker's identity
# ("<session_id or 'unknown'>:<worker_name>") and the
# ``thoughtmachine.resource`` label marks shared workspace infrastructure
# (git checkouts / tooling images) that must NEVER be touched by worker
# teardown.
_WORKER_CONTAINER_LABEL = "thoughtmachine.worker"
_RESOURCE_CONTAINER_LABEL = "thoughtmachine.resource"

logger = logging.getLogger(__name__)


def _log(level: str, component: str, message: str) -> None:
    """Log via the agent logging facade when available, else stdlib logging."""
    if _agent_log is not None:
        _agent_log(level, component, message)
    else:
        getattr(logger, level.lower(), logger.info)(message)


class WorkerHandleError(RuntimeError):
    """A worker child exists but cannot be accounted for (spawn or teardown).

    Raised at the only two points where the invariant "a live child without a
    handle is impossible by construction" is at stake: registering a child
    whose handle cannot be recorded (spawn: refuse), and reaping a live child
    that has no handle (teardown: a bug, not a shutdown condition).  Never a
    warning -- a control that cannot do its job must REFUSE, never degrade
    into a different control.
    """


class WorkerHandleRegistrationError(WorkerHandleError):
    """A child was started but its handle could not be recorded -- spawn refused."""


class UnreapedWorkerChildError(WorkerHandleError):
    """A LIVE child is tracked with no handle -- teardown cannot reap it."""


def _child_pid(child: Any) -> Any:
    """The pid of *child* (a ``Popen``-like handle), or ``None``.

    Never raises: an unreadable handle is ``None``, which is what lets the
    callers tell "no handle at all" apart from "a real pid".
    """
    if child is None:
        return None
    try:
        return getattr(child, "pid", None)
    except Exception:  # noqa: BLE001 - an unreadable handle is no handle
        return None


def _child_alive(child: Any) -> bool:
    """True while *child* is alive; an unanswerable probe counts as alive.

    Optimistic on purpose: assuming "gone" would turn the very defect this
    module refuses on (a live child nobody can name) into a silent skip.
    """
    is_alive = getattr(child, "is_alive", None)
    if callable(is_alive):
        try:
            return bool(is_alive())
        except Exception:  # noqa: BLE001 - unknown is not "gone"
            return True
    poll = getattr(child, "poll", None)
    if callable(poll):
        try:
            return poll() is None
        except Exception:  # noqa: BLE001
            return True
    return True


def _container_info(container_manager: Any, container_id: Optional[str]):
    """Best-effort container lookup (labels/name/image dict or object).

    Tries ``inspect(container_id)`` first (duck-typed; the real
    ContainerManager has no public inspect, fakes may), then matches
    ``list_containers()`` entries by id or name. Returns None when the
    container cannot be found.
    """
    if container_manager is None or not container_id:
        return None
    try:
        inspect = getattr(container_manager, "inspect", None)
        if inspect is not None:
            result = inspect(container_id)
            if result is not None:
                return result
    except Exception:
        pass
    try:
        for entry in container_manager.list_containers() or []:
            if not isinstance(entry, dict):
                continue
            cid = entry.get("id") or entry.get("container_id") or entry.get("name")
            if cid and str(cid) == str(container_id):
                return entry
    except Exception:
        pass
    return None


def _is_worker_owned_container(container: Any, worker_id: str, session_id: Optional[str]) -> bool:
    """True when ``container`` belongs to ``worker_id`` (label ownership).

    Ownership is established by the EXACT value of the
    ``thoughtmachine.worker`` label: it must equal the bare worker id or the
    worker's owner identity ``<session_id>:<worker_id>``. Resource containers
    (``thoughtmachine.resource`` label, ``tm-res-*`` names, the
    ``tm-resource-git`` image) are shared workspace infrastructure and are
    NEVER worker-owned.
    """
    if container is None:
        return False
    labels = getattr(container, "labels", None)
    if labels is None and isinstance(container, dict):
        labels = container.get("labels")
    labels = labels or {}
    # Shared resource containers are never owned by any worker.
    if labels.get(_RESOURCE_CONTAINER_LABEL):
        return False
    owner = labels.get(_WORKER_CONTAINER_LABEL)
    if not owner:
        return False
    if str(owner) == str(worker_id):
        return True
    if session_id and str(owner) == f"{session_id}:{worker_id}":
        return True
    # Belt-and-braces resource-convention checks (dict/object shape).
    name = getattr(container, "name", None)
    if name is None and isinstance(container, dict):
        name = container.get("name")
    if name and str(name).startswith(_RESOURCE_NAME_PREFIX):
        return False
    image = getattr(container, "image", None)
    if image is None and isinstance(container, dict):
        image = container.get("image")
    if image == RESOURCE_IMAGE_TAG:
        return False
    return False


class ExecutionTracker:
    """Tracks in-flight executions so they can be terminated on timeout/stop.

    Execution details dict: ``{query_id, tool_call_id, container_id, exec_id,
    start_time, type}`` where ``type`` is one of ``docker_exec``,
    ``subprocess`` (may also carry ``pid``), ``scoped_container`` or
    ``container_exec`` (a process running inside a container — carries
    ``container_id`` and ``pid``).
    """

    def __init__(self) -> None:
        self._executions: Dict[str, dict] = {}
        self.kill_grace_seconds: float = EXEC_KILL_GRACE

    def register(
        self,
        worker_id: str,
        query_id: Optional[str] = None,
        tool_call_id: Optional[str] = None,
        container_id: Optional[str] = None,
        exec_id: Optional[str] = None,
        pid: Optional[int] = None,
        tool_name: Optional[str] = None,
        type: str = "subprocess",
    ) -> str:
        """Register a new execution and return its id.

        The id is deterministic when a ``tool_call_id`` is available
        (``worker_id:tool_call_id``); otherwise it is generated from the
        worker and query ids. Stores a details dict with the same shape the
        termination paths read.
        """
        execution_id = self._make_execution_id(worker_id, query_id, tool_call_id)
        call_label = tool_call_id or execution_id
        # D1 -- THE SECOND BIRTH PATH, now closed.  A record that names no child
        # (``pid=None``, no ``process``) is not a record: at teardown it is
        # indistinguishable from "nothing was ever started", so a live child
        # registered this way survives shutdown while the sweep reports success.
        # Refuse it here, by name, instead of storing a decoration.
        #
        # CASE (A) ONLY.  This is the BIRTH path: a caller that reaches it is
        # naming the handle that will reap a child.  A call-START event (case
        # (B) -- nothing was ever born) must not come here at all: its caller
        # (``WorkerThread._run_tool_loop``'s ``tool_call`` branch) registers
        # nothing and records the reason at DEBUG, because refusing there would
        # be a false alarm on every normal tool call.
        if type == "subprocess":
            if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
                raise WorkerHandleRegistrationError(
                    f"worker {worker_id!r}: refusing to register a 'subprocess' "
                    f"execution for call {call_label!r} with no usable pid "
                    f"(pid={pid!r}); a record with no handle cannot be reaped -- "
                    f"register the child WITH its handle (register_live_child) "
                    f"or do not register at all"
                )
        elif type in ("docker_exec", "container_exec", "scoped_container"):
            has_container = container_id is not None and str(container_id) != ""
            has_pid = not isinstance(pid, bool) and isinstance(pid, int) and pid > 0
            if not has_container and not has_pid:
                raise WorkerHandleRegistrationError(
                    f"worker {worker_id!r}: refusing to register a {type!r} "
                    f"execution for call {call_label!r} with neither a container "
                    f"handle nor a usable pid (container_id={container_id!r}, "
                    f"pid={pid!r}); nothing could terminate it"
                )
        self._executions[execution_id] = {
            "query_id": query_id,
            "tool_call_id": tool_call_id,
            "container_id": container_id,
            "exec_id": exec_id,
            "start_time": time.monotonic(),
            "type": type,
            "tool_name": tool_name,
            "pid": pid,
        }
        return execution_id

    @staticmethod
    def _make_execution_id(worker_id: str, query_id: Optional[str],
                           tool_call_id: Optional[str]) -> str:
        """The id a record is filed under (deterministic when a call id exists)."""
        if tool_call_id:
            return f"{worker_id}:{tool_call_id}"
        return f"{worker_id}:{query_id}:{uuid.uuid4().hex[:8]}"

    def register_live_child(
        self,
        worker_id: str,
        child: Any,
        query_id: Optional[str] = None,
        tool_call_id: Optional[str] = None,
        exec_id: Optional[str] = None,
        tool_name: Optional[str] = None,
        type: str = "subprocess",
    ) -> str:
        """Register a just-started child TOGETHER WITH its handle, atomically.

        The pid is read from the live child BEFORE anything is stored, and the
        single dict insertion below is the only write, so the record and its
        handle are created in one step.  A registered instance therefore
        either HAS a live handle, or has none because nothing was started: the
        half-registered record -- a child nobody can name, and therefore
        nobody can reap -- cannot be built here at all.

        When the child exists but its handle cannot be read, this raises
        :class:`WorkerHandleRegistrationError` naming the worker, the pid (or
        ``None`` when unreadable) and the missing handle, and leaves the
        registry untouched.  The caller owns the child and must refuse the
        spawn: that is the fail-closed point, not shutdown.
        """
        pid = _child_pid(child)
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
            raise WorkerHandleRegistrationError(
                f"worker {worker_id!r}: the child process was started but its "
                f"pid could not be recorded (pid={pid!r}, missing handle='pid'); "
                f"refusing to register an instance with no handle"
            )
        execution_id = self._make_execution_id(worker_id, query_id, tool_call_id)
        self._executions[execution_id] = {
            "query_id": query_id,
            "tool_call_id": tool_call_id,
            "container_id": None,
            "exec_id": exec_id,
            "start_time": time.monotonic(),
            "type": type,
            "tool_name": tool_name,
            "pid": pid,
            "process": child,
        }
        return execution_id

    def add(self, execution_id: str, details: dict) -> None:
        """Record an execution under ``execution_id``."""
        self._executions[execution_id] = details

    def remove(self, execution_id: str) -> None:
        """Forget an execution (idempotent)."""
        self._executions.pop(execution_id, None)

    def active_count(self) -> int:
        """Number of currently tracked executions."""
        return len(self._executions)

    def clear(self) -> None:
        """Forget all executions (no side effects)."""
        self._executions.clear()

    def terminate_all(
        self,
        worker_id: str,
        container_manager: Any,
        resource_container_manager: Any,
        session_id: Optional[str] = None,
    ) -> None:
        """Terminate every tracked execution; then clear the tracker.

        - ``docker_exec``: ``exec_stop(container_id, exec_id, timeout=EXEC_KILL_GRACE)``
          when the manager exposes it, else ``stop(container_id)`` (real
          ContainerManager API — stopping the container kills its execs). On
          failure the container is force-removed via ``remove(container_id)``.
        - ``scoped_container``: ``stop(container_id)``.
        - ``subprocess``: ``os.killpg(pid, SIGTERM)`` when the pid is a process
          GROUP LEADER, else ``os.kill(pid, SIGTERM)`` -- a non-leader must
          never be handed to ``killpg``, which would signal the group it
          shares with us.  A pid that is already gone is a silent success;
          an unsafe pid (0/1/ours/itself/unresolvable group) is refused.
        - ``container_exec``: minimal ``docker exec <container> kill <pid>``
          (``exec_run`` when the manager exposes it, else the docker CLI).
          Without a pid, the container is stopped ONLY when it is
          worker-owned (label check) — resource/shared containers are never
          touched.

        Every step is guarded: a failure in one execution never prevents the
        others from being terminated. Idempotent — an empty tracker is a safe
        no-op.
        """
        if not self._executions:
            _log("DEBUG", "workspace.lifecycle",
                 f"terminate_all(worker={worker_id}): no active executions")
            return
        _log("INFO", "workspace.lifecycle",
             f"terminate_all(worker={worker_id}): terminating "
             f"{len(self._executions)} execution(s)")
        unreapable = []
        unreapable_ids = []
        for execution_id, details in list(self._executions.items()):
            ex_type = details.get("type")
            try:
                if ex_type == "docker_exec":
                    self._terminate_docker_exec(worker_id, execution_id, details, container_manager)
                elif ex_type == "container_exec":
                    self._terminate_container_exec(
                        worker_id, execution_id, details, container_manager, session_id
                    )
                elif ex_type == "scoped_container":
                    self._terminate_scoped_container(worker_id, execution_id, details, container_manager)
                elif ex_type == "subprocess":
                    self._terminate_subprocess(worker_id, execution_id, details)
                else:
                    _log("WARNING", "workspace.lifecycle",
                         f"terminate_all: execution {execution_id} has unknown "
                         f"type {ex_type!r} — skipping")
            except WorkerHandleError as exc:
                # A child nothing can reap.  Loud, and never a silent skip: the
                # remaining executions are still reaped (an unnameable child
                # must not cost us the ones we CAN name), then this is raised.
                unreapable.append(exc)
                unreapable_ids.append(execution_id)
            except Exception as exc:  # one failure must not block the rest
                _log("WARNING", "workspace.lifecycle",
                     f"terminate_all: failed to terminate {execution_id}: {exc}")
        if unreapable:
            # The tracker is deliberately NOT cleared: forgetting a live child
            # is precisely the defect being raised about.  The unreapable
            # records ride along on the exception so the caller can name the
            # children it must not forget (thread.unreaped_children).
            setattr(
                unreapable[0],
                "unreaped_executions",
                [
                    {
                        "execution_id": eid,
                        "pid": self._executions.get(eid, {}).get("pid"),
                    }
                    for eid in unreapable_ids
                ],
            )
            raise unreapable[0]
        self._executions.clear()
        _log("INFO", "workspace.lifecycle",
             f"terminate_all(worker={worker_id}): tracker cleared")

    def _terminate_docker_exec(self, worker_id, execution_id, details, container_manager) -> None:
        container_id = details.get("container_id")
        exec_id = details.get("exec_id")
        if container_manager is None:
            _log("DEBUG", "workspace.lifecycle",
                 f"terminate_all: no container_manager — cannot terminate "
                 f"docker_exec {execution_id}")
            return
        exec_stop = getattr(container_manager, "exec_stop", None)
        try:
            if exec_stop is not None:
                _log("INFO", "workspace.lifecycle",
                     f"terminate_all: docker_exec {execution_id} — "
                     f"exec_stop(container={container_id}, exec={exec_id}, "
                     f"timeout={EXEC_KILL_GRACE})")
                exec_stop(container_id, exec_id, timeout=EXEC_KILL_GRACE)
            else:
                # Real ContainerManager has no exec_stop; stopping the
                # container terminates any exec running inside it.
                _log("INFO", "workspace.lifecycle",
                     f"terminate_all: docker_exec {execution_id} — no exec_stop "
                     f"API, stopping container {container_id}")
                container_manager.stop(container_id)
        except Exception as exc:
            _log("WARNING", "workspace.lifecycle",
                 f"terminate_all: docker_exec {execution_id} termination failed "
                 f"({exc}) — force-removing container {container_id}")
            try:
                container_manager.remove(container_id)
            except Exception as remove_exc:
                _log("WARNING", "workspace.lifecycle",
                     f"terminate_all: force-remove of {container_id} failed: {remove_exc}")

    def _terminate_container_exec(
        self,
        worker_id: str,
        execution_id: str,
        details: dict,
        container_manager: Any,
        session_id: Optional[str] = None,
    ) -> None:
        """Terminate a process running inside a container (minimal touch).

        With ``container_id`` + ``pid`` the minimal action is a
        ``docker exec <container> kill <pid>`` — the container itself keeps
        running and is never stopped. This is applied ONLY when the container
        is worker-owned (``thoughtmachine.worker`` label matches the worker);
        resource/shared/unresolvable containers are never touched. Without a
        pid the container is stopped ONLY when it is worker-owned; resource/
        shared containers are never touched.
        """
        container_id = details.get("container_id")
        pid = details.get("pid")
        if container_id and pid:
            info = _container_info(container_manager, container_id)
            if not _is_worker_owned_container(info, worker_id, session_id):
                _log("WARNING", "workspace.lifecycle",
                     f"terminate_all: container_exec {execution_id} pid={pid} "
                     f"container {container_id} is not worker-owned — skipping "
                     f"(never touch resource/shared containers)")
                return
            if is_worker_teardown_excluded_container(info):
                _log("WARNING", "workspace.lifecycle",
                     f"terminate_all: container_exec {execution_id} pid={pid} "
                     f"container {container_id} is worker-owned but not "
                     f"ephemeral — skipping (never reap long-lived containers)")
                return
            self._docker_exec_kill(execution_id, container_id, int(pid), container_manager)
            return
        if not container_id:
            _log("WARNING", "workspace.lifecycle",
                 f"terminate_all: container_exec {execution_id} has neither "
                 f"container_id nor pid — skipping")
            return
        if container_manager is None:
            _log("WARNING", "workspace.lifecycle",
                 f"terminate_all: container_exec {execution_id} has no pid and "
                 f"no container_manager — skipping (cannot verify ownership)")
            return
        info = _container_info(container_manager, container_id)
        if _is_worker_owned_container(info, worker_id, session_id) and not is_worker_teardown_excluded_container(info):
            _log("INFO", "workspace.lifecycle",
                 f"terminate_all: container_exec {execution_id} — no pid, "
                 f"worker-owned container {container_id} — stop({container_id})")
            container_manager.stop(container_id)
        else:
            _log("WARNING", "workspace.lifecycle",
                 f"terminate_all: container_exec {execution_id} has no pid and "
                 f"container {container_id} is not worker-owned (or is not "
                 f"ephemeral) — skipping (never touch resource/shared containers)")

    def _docker_exec_kill(self, execution_id, container_id, pid, container_manager) -> None:
        """Minimal in-container kill: ``docker exec <container> kill <pid>``.

        Prefers ``container_manager.exec_run`` when the manager exposes it,
        else shells out to the docker CLI. On failure only a warning is
        logged — the container is deliberately NOT stopped (minimal
        termination semantics).
        """
        exec_run = getattr(container_manager, "exec_run", None)
        try:
            if callable(exec_run):
                _log("INFO", "workspace.lifecycle",
                     f"terminate_all: container_exec {execution_id} — "
                     f"exec_run({container_id}, kill {pid})")
                exec_run(container_id, ["kill", str(pid)])
            else:
                _log("INFO", "workspace.lifecycle",
                     f"terminate_all: container_exec {execution_id} — "
                     f"docker exec {container_id} kill {pid}")
                subprocess.run(
                    ["docker", "exec", str(container_id), "kill", str(pid)],
                    capture_output=True,
                    timeout=EXEC_KILL_GRACE,
                )
        except Exception as exc:
            _log("WARNING", "workspace.lifecycle",
                 f"terminate_all: container_exec {execution_id} docker exec "
                 f"kill failed ({exc}) — container left running (minimal touch)")

    def _terminate_scoped_container(self, worker_id, execution_id, details, container_manager) -> None:
        container_id = details.get("container_id")
        if container_manager is None:
            _log("DEBUG", "workspace.lifecycle",
                 f"terminate_all: no container_manager — cannot stop scoped "
                 f"container for {execution_id}")
            return
        _log("INFO", "workspace.lifecycle",
             f"terminate_all: scoped_container {execution_id} — stop({container_id})")
        container_manager.stop(container_id)

    def _kill_decision(self, pid) -> tuple:
        """Decide HOW ``pid`` may be signalled: ``(mode, reason)``.

        ``os.killpg`` signals a PROCESS GROUP, so a pid that merely LIVES in
        our group must never be handed to it: on the usual shape (a plain
        ``Popen`` child, no ``start_new_session``) the child is a non-leader in
        the group the agent/test-runner itself lives in, and ``killpg`` on it
        would signal us all.  A non-leader is nonetheless a perfectly
        legitimate teardown target, so it must NOT be refused either -- the
        refusal left such children alive and turned ``proc.wait(timeout=5.0)``
        into a ``TimeoutExpired``.

        Modes:

        - ``("refuse", reason)``: signal NOTHING (log only).  ``reason`` is one
          of ``invalid_pid`` (not int-convertible, or a ``bool``, which
          ``int()`` would silently turn into 0/1), ``privileged_pid``
          (``pid <= 1``: 0 means "my process group", 1 is init), ``self_pid``
          (this very process) or ``unknown_process_group`` (``os.getpgid``
          refused for a reason other than the pid being gone, so membership
          cannot be established);
        - ``("gone", "no_such_process")``: the pid no longer exists -- nothing
          to signal and nothing to complain about, a silent SUCCESS;
        - ``("group", "process_group_leader")``: the pid leads its own group,
          so ``killpg(pid, ...)`` addresses exactly that group;
        - ``("single", reason)``: ``os.kill(pid, ...)`` ONLY.  ``reason`` is
          ``shares_own_process_group`` (a non-leader inside OUR group) or
          ``not_group_leader``.
        """
        if isinstance(pid, bool):
            return ("refuse", "invalid_pid")
        try:
            target = int(pid)
        except (TypeError, ValueError):
            return ("refuse", "invalid_pid")
        if target <= 1:
            return ("refuse", "privileged_pid")
        if target == os.getpid():
            return ("refuse", "self_pid")
        try:
            target_group = os.getpgid(target)
        except ProcessLookupError:
            return ("gone", "no_such_process")
        except OSError:
            return ("refuse", "unknown_process_group")
        try:
            own_group = os.getpgid(0)
        except OSError:
            return ("refuse", "unknown_process_group")
        if target_group == own_group:
            return ("single", "shares_own_process_group")
        if target_group == target:
            return ("group", "process_group_leader")
        return ("single", "not_group_leader")

    def _pid_is_alive(self, pid: int) -> bool:
        """True while ``pid`` is a LIVE process (a zombie does not count).

        Signal 0 alone is not enough: it still SUCCEEDS on a zombie, and an
        exited-but-unreaped child is exactly what a ``Popen`` child becomes
        when its parent has not called ``wait()`` yet.  Trusting signal 0 made
        the escalation poll the whole grace period and then SIGKILL a corpse,
        so the ``/proc`` state is consulted too: the state is the first field
        AFTER THE LAST ``)`` of ``/proc/<pid>/stat`` (the comm field may itself
        contain spaces and parentheses), and ``Z`` means dead.
        """
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False  # definitely gone
        except PermissionError:
            return True  # exists, just not ours to signal
        except OSError:
            return True
        try:
            with open(f"/proc/{pid}/stat", "r", encoding="utf-8",
                      errors="replace") as handle:
                data = handle.read()
        except OSError:
            return True  # no /proc (or unreadable): fall back to signal 0
        end = data.rfind(")")
        if end == -1:
            return True
        fields = data[end + 1:].split()
        if not fields:
            return True
        return fields[0] != "Z"

    def _probe_child_liveness(self, pid: int) -> str:
        """Three-valued liveness probe: ``"alive"`` | ``"gone"`` | ``"unknown"``.

        ``_pid_is_alive`` answers the escalation poll's yes/no question, where
        "cannot tell" must not stop the escalation.  The kill-FAILURE decision
        asks a different question -- "is this a leak?" -- and there a yes/no
        answer would be a lie in either direction: a probe that could not be
        completed has NOT shown the child to be alive (so it must not be
        reported as "still ALIVE"), and it has not shown it to be gone either
        (so it must not be silently skipped as reaped).  It therefore has its
        own named outcome and the caller reports it under that name.
        """
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return "gone"  # definitely gone
        except PermissionError:
            return "alive"  # EPERM is an ANSWER: the process exists
        except OSError:
            return "unknown"  # an errno we cannot interpret
        try:
            with open(f"/proc/{pid}/stat", "r", encoding="utf-8",
                      errors="replace") as handle:
                data = handle.read()
        except OSError:
            return "unknown"  # no /proc (or unreadable)
        end = data.rfind(")")
        if end == -1:
            return "unknown"
        fields = data[end + 1:].split()
        if not fields:
            return "unknown"
        return "gone" if fields[0] == "Z" else "alive"

    def _terminate_subprocess(self, worker_id, execution_id, details) -> None:
        """Reap one tracked subprocess -- exactly three behaviours, no more.

        (i)  no live child at all -> skip silently (a normal state, not an
             error: nothing was started; at shutdown such a record is
             indistinguishable from "nothing was ever started", so the
             invariant is enforced where a child is BORN -- see
             :meth:`register_live_child` -- not guessed here where records are
             swept);
        (ii) a handle exists -> reap it (SIGTERM, then SIGKILL if it lingers);
        (iii) a LIVE child with no handle -> RAISE.  Nothing here names the
             child, so no signal channel can be PROVEN to reach it; a control
             that cannot do its job must REFUSE -- a skip reads as "nothing to
             do" while the child keeps running, and a weaker proxy (a container
             stop, a process group) would be a guess dressed up as a kill.
        """
        child = details.get("process")
        pid = details.get("pid", details.get("process_id"))
        if pid is None:
            pid = _child_pid(child)
        if pid is None:
            if child is not None and _child_alive(child):
                raise UnreapedWorkerChildError(
                    f"terminate_all(worker={worker_id!r}): call_id="
                    f"{execution_id!r} is a LIVE child with no handle "
                    f"(pid={pid!r}) — cannot terminate it. A live child "
                    f"without a handle is a bug, not a shutdown condition"
                )
            return
        mode, reason = self._kill_decision(pid)
        if mode == "refuse":
            _log("WARNING", "workspace.lifecycle",
                 f"terminate_all: subprocess {execution_id} — "
                 f"refusing to signal pid {pid!r} ({reason})")
            # D3(b): a refusal on a LIVE child is not a safe no-op -- the child
            # keeps running and nobody is told.  Refuse LOUDLY: the tracker
            # keeps the record, terminate_all reaps the rest, and this
            # propagates to the boundary that can report an orphan.
            raise UnreapedWorkerChildError(
                f"terminate_all(worker={worker_id!r}): call_id={execution_id!r} "
                f"pid={pid!r} is a LIVE child that cannot be signalled "
                f"({reason}); cannot terminate it"
            )
        if mode == "gone":
            _log("DEBUG", "workspace.lifecycle",
                 f"terminate_all: subprocess {execution_id} — "
                 f"pid {pid!r} already gone ({reason})")
            return
        try:
            if mode == "group":
                try:
                    os.killpg(int(pid), signal.SIGTERM)
                    _log("INFO", "workspace.lifecycle",
                         f"terminate_all: subprocess {execution_id} — "
                         f"killpg({pid}, SIGTERM)")
                except PermissionError:
                    # Not permitted to signal that group: we cannot establish
                    # that it is ours, so a single-pid ``os.kill`` would be an
                    # equally blind signal.  Refuse by name instead.
                    _log("WARNING", "workspace.lifecycle",
                         f"terminate_all: subprocess {execution_id} — not "
                         f"permitted to killpg({pid}, SIGTERM) "
                         f"(permission_denied); refusing single-pid fallback")
                    return
                except OSError:
                    # Covers ProcessLookupError (no such group) and every other
                    # killpg failure: keep the historical single-pid fallback.
                    os.kill(int(pid), signal.SIGTERM)
                    _log("INFO", "workspace.lifecycle",
                         f"terminate_all: subprocess {execution_id} — "
                         f"kill({pid}, SIGTERM)")
            else:
                # A non-leader (or a pid whose group is not its own) must
                # never reach ``killpg``: signal that single process only.
                os.kill(int(pid), signal.SIGTERM)
                _log("INFO", "workspace.lifecycle",
                     f"terminate_all: subprocess {execution_id} — "
                     f"kill({pid}, SIGTERM) ({reason})")
            self._escalate_subprocess_kill(int(pid))
        except OSError as exc:
            # D3(c): a kill that FAILED is not a reap.  Ask whether the child
            # is still there: a corpse is not a leak (treated as reaped), a
            # live child is (raise).  Never "warn and hope".
            #
            # "Cannot tell" is its OWN outcome here, never "alive": a probe
            # that could not answer (an EPERM/odd errno from signal 0, an
            # unreadable /proc) proves nothing about the child, and reporting
            # it as "still ALIVE" would fabricate the fact this check exists to
            # establish -- while skipping it would bury a real leak.  So it is
            # named as unknown and still refused, because an unnamed child is
            # exactly what must not pass a shutdown silently.
            liveness = self._probe_child_liveness(int(pid))
            if liveness == "alive":
                raise UnreapedWorkerChildError(
                    f"terminate_all(worker={worker_id!r}): call_id="
                    f"{execution_id!r} pid={pid!r} is still ALIVE after a failed "
                    f"kill ({exc}); cannot terminate it"
                ) from exc
            if liveness == "unknown":
                _log("ERROR", "workspace.lifecycle",
                     f"terminate_all: subprocess {execution_id} kill failed "
                     f"({exc}) and pid {pid!r} could not be probed "
                     f"(unknown_liveness) — refusing to report it as reaped")
                raise UnreapedWorkerChildError(
                    f"terminate_all(worker={worker_id!r}): call_id="
                    f"{execution_id!r} pid={pid!r} — kill failed ({exc}) and its "
                    f"liveness is UNKNOWN (probe could not answer); refusing to "
                    f"report the child as reaped"
                ) from exc
            _log("DEBUG", "workspace.lifecycle",
                 f"terminate_all: subprocess {execution_id} kill failed but "
                 f"pid {pid!r} is already gone ({exc})")
        except Exception as exc:
            _log("WARNING", "workspace.lifecycle",
                 f"terminate_all: subprocess {execution_id} kill failed: {exc}")

    def _escalate_subprocess_kill(self, pid: int) -> None:
        """SIGKILL ``pid`` only if it is still alive after the grace period.

        Liveness is polled with :meth:`_pid_is_alive` every 50ms up to
        ``kill_grace_seconds``; a process that is already dead -- including a
        ZOMBIE child, on which a bare signal-0 probe still succeeds -- returns
        immediately, so a successful SIGTERM never burns the grace period and
        never escalates a SIGKILL onto a corpse.

        The kill *decision* is re-taken before the escalation, for two reasons:
        the pid may have been recycled while we polled (a fresh target must be
        re-judged), and the channel must match the original one -- a non-leader
        is escalated with ``os.kill`` and never with ``killpg``, and a target we
        may not signal is refused by name rather than degraded into a blind
        single-pid SIGKILL.
        """
        mode, reason = self._kill_decision(pid)
        if mode == "refuse":
            _log("WARNING", "workspace.lifecycle",
                 f"subprocess {pid!r}: refusing to escalate to SIGKILL "
                 f"({reason})")
            return
        if mode == "gone":
            return  # already dead
        grace = getattr(self, "kill_grace_seconds", EXEC_KILL_GRACE)
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline:
            if not self._pid_is_alive(pid):
                return  # dead or zombie: nothing to escalate
            time.sleep(0.05)
        mode, reason = self._kill_decision(pid)
        if mode == "refuse":
            _log("WARNING", "workspace.lifecycle",
                 f"subprocess {pid!r}: refusing to escalate to SIGKILL "
                 f"({reason})")
            return
        if mode == "gone":
            return
        try:
            if mode == "group":
                os.killpg(pid, signal.SIGKILL)
                _log("INFO", "workspace.lifecycle",
                     f"subprocess {pid} still alive after {grace}s grace — "
                     f"killpg({pid}, SIGKILL)")
            else:
                os.kill(pid, signal.SIGKILL)
                _log("INFO", "workspace.lifecycle",
                     f"subprocess {pid} still alive after {grace}s grace — "
                     f"kill({pid}, SIGKILL) ({reason})")
        except PermissionError:
            _log("WARNING", "workspace.lifecycle",
                 f"subprocess {pid}: SIGKILL escalation not permitted "
                 f"(permission_denied)")
        except ProcessLookupError:
            return  # died between the decision and the signal
        except OSError as exc:
            _log("WARNING", "workspace.lifecycle",
                 f"subprocess {pid}: SIGKILL escalation failed: {exc}")
