# tools/container_control.py
"""Per-session container control tools wrapping ContainerManager.

These tools expose a persistent, composable container lifecycle to the agent:

- ``ContainerStartTool``   - start (or reuse) a container for the session
- ``ContainerExecTool``    - run a shell command inside an existing container
- ``ContainerStopTool``    - stop a container (idempotent)
- ``ContainerRestartTool`` - restart a container (stop + start composition)
- ``ContainerRemoveTool``  - remove a container (stop + delete; idempotent)
- ``ContainerStatusTool``  - report a container's status
- ``ContainerListTool``    - list this session's containers
- ``ContainerBuildTool``   - build a Docker image from the host workspace
- ``ContainerLogsTool``    - fetch a container's stdout/stderr logs

Unlike ``DockerCodeRunner`` (start -> exec -> stop in a single call), these
tools *compose across calls*: ``ContainerStartTool`` leaves the container
running so the agent can ``ContainerExecTool`` into it repeatedly, then
``ContainerStopTool`` shuts it down. Each tool call constructs a fresh
``ContainerManager``, so cross-call reuse is achieved through the
``thoughtmachine.container_name`` / ``thoughtmachine.workspace_id`` docker
labels (same workspace/name) rather than the manager's in-memory registry.

``cleanup_workspace()`` in ``container_manager`` remains available as a
belt-and-braces sweep that stops and removes every container carrying a
workspace label (used when a workspace is decommissioned).

Security posture is identical to ``DockerCodeRunner``: Docker isolation with a
read-only root filesystem, dropped capabilities, no-new-privileges, non-root
user (1000:1000), memory + CPU quotas, and network disabled unless session
permissions allow a bridge network.
"""

import json
import logging
import os
import time
from datetime import datetime
from typing import Any, ClassVar, Dict, List, Literal, Optional, Tuple

from pydantic import Field
from pydantic.json_schema import SkipJsonSchema

from .base import ToolBase

from agent.config.defaults import (
    DEFAULT_CPU_QUOTA,
    DEFAULT_IMAGE,
    DEFAULT_MEM_LIMIT,
    WORKSPACE_ID_LABEL,
)

# The removal fence is the SHARED lifecycle-policy constant, not a local copy:
# one definition is what keeps the tool, the manager funnel and the HTTP route
# from drifting into three subtly different allow-lists.
from thoughtmachine.container_record.lifecycle_policy import (
    REMOVABLE_LIFECYCLE_CLASSES as _REMOVABLE_LIFECYCLE_CLASSES,
    RESOURCE_IMAGE as _RESOURCE_IMAGE,
    is_resource_like as _is_resource_like,
)

logger = logging.getLogger(__name__)


def _runtime_commit() -> str:
    """Return the runtime revision (git HEAD) the web UI ``/health`` exposes.

    Sourced from ``web_ui.backend.server._SERVER_REVISION``; lazily imported so
    this module has no hard dependency on the web UI package. Degrades to
    ``"unknown"`` when the import (or the revision) is unavailable.
    """
    try:
        from web_ui.backend.server import _SERVER_REVISION
        return _SERVER_REVISION
    except Exception:
        return "unknown"


# Worker-name context var (stdlib-only leaf module — no circular import).
# Falls back to None so the container tools keep working outside a worker turn.
try:
    from agent.core.worker_context import current_worker_name
except ImportError:

    def current_worker_name():  # type: ignore
        return None

# Guarded Docker SDK import (mirrors container_manager): keeps this module
# importable when the docker package is missing so the rest of the agent loads.
try:
    import docker
    from docker.errors import APIError, DockerException, NotFound
    DOCKER_AVAILABLE = True
except ImportError:
    DOCKER_AVAILABLE = False
    docker = None
    APIError = Exception
    DockerException = Exception
    NotFound = Exception

try:
    from infra.container_manager import ContainerManager
except ImportError:
    ContainerManager = None

# The honest interruption sentence lives with the build-stream handling; it is
# imported (never re-typed here) so the tool and the executor can never drift.
# Guarded because ``infra.containers.executor`` imports the docker SDK eagerly:
# without the SDK the build path raises long before this ever needs a value.
try:
    from infra.containers.executor import BUILD_INTERRUPTED_NOTE
except ImportError:  # pragma: no cover - docker SDK missing
    BUILD_INTERRUPTED_NOTE = ""

# Guarded security import for the DockerSetupError fallback (mirrors
# docker_code_runner). Container control tools report failures as JSON via
# RuntimeError, so this is kept for import parity with the runner.
try:
    from thoughtmachine.security import DockerSetupError  # noqa: F401
    SECURITY_AVAILABLE = True
except ImportError:
    SECURITY_AVAILABLE = False

    class DockerSetupError(RuntimeError):  # noqa: F401
        """Raised when Docker sandbox setup fails (fallback if thoughtmachine.security is unavailable)."""
        pass


def _json_response(success: bool, **fields) -> str:
    """Build a compact JSON response for the container control tools."""
    response = {"success": success, **fields}
    # Drop the optional error key when it is empty/falsy.
    if not response.get("error"):
        response.pop("error", None)
    return json.dumps(response, indent=2)


class _ContainerControlBase(ToolBase):
    """Shared plumbing for the per-session container control tools."""

    required_categories: ClassVar[List[str]] = ["container:use"]

    def _make_manager(self, workspace_id: Optional[str] = None):
        """Build a ContainerManager bound to the current session/workspace.

        Raises RuntimeError when Docker is unavailable, ContainerManager cannot
        be imported, or the workspace path cannot be resolved (never falls back
        to cwd, which may be outside the workspace).
        """
        if not DOCKER_AVAILABLE:
            raise RuntimeError(
                "Docker Python SDK not installed. Install with 'pip install docker'."
            )
        if ContainerManager is None:
            raise RuntimeError(
                "Could not import ContainerManager. Make sure docker package is "
                "installed and infra.container_manager.py exists."
            )
        # Bind-mount source: narrowed to the worktree when one is configured.
        ws = self._resolve_workspace_root()
        if ws is None:
            # Never fall back to cwd: the current directory may be outside the
            # workspace, and mounting it would leak host files into the container.
            raise RuntimeError(
                "workspace path could not be resolved; refusing to fall back to cwd"
            )
        # The workspace ID is a property of the REGISTERED workspace, not of the
        # (possibly narrower) mount source: resolve_workspace_id() matches the
        # registered root by exact path, so a worktree path never resolves.
        registered_ws = self._resolve_registry_workspace() or ws
        resolved_workspace_id = workspace_id
        if not resolved_workspace_id:
            try:
                from thoughtmachine.workspace_capabilities import resolve_workspace_id
                resolved_workspace_id = resolve_workspace_id(registered_ws)
            except Exception:
                pass
        return ContainerManager(
            workspace_path=ws,
            session_id=getattr(self, "session_id", None),
            workspace_id=resolved_workspace_id,
            session_permissions=getattr(self, "session_permissions", None),
            image=getattr(self, "image", None) or DEFAULT_IMAGE,
            mem_limit=getattr(self, "mem_limit", DEFAULT_MEM_LIMIT),
            cpu_quota=getattr(self, "cpu_quota", DEFAULT_CPU_QUOTA),
        )

    def _respond(self, success: bool, **fields) -> str:
        """Serialize a JSON response through the standard truncation path."""
        return self._truncate_output(_json_response(success, **fields))


class ContainerStartTool(_ContainerControlBase):
    """Start (or reuse) a persistent container for the current session.

    Unlike DockerCodeRunner, this tool does NOT stop the container afterwards:
    it leaves the container running so subsequent ContainerExecTool calls can
    run commands against it. Stop it explicitly with ContainerStopTool (or rely
    on the session cleanup sweep).

    Container reuse: if a container with the same name already exists for this
    session (auto-generated from the workspace + session, or the provided
    ``name``), it is reused instead of creating a fresh one. Reuse works across
    tool calls and manager instances via the ``thoughtmachine.*`` docker labels.

    Security features:
    - Docker isolation with read-only root filesystem
    - Dropped Linux capabilities + no-new-privileges
    - No network access by default (permission-gated)
    - Non-root user execution (uid 1000:1000)
    - Memory and CPU quotas (mem_limit / cpu_quota)

    Sticky notes: the optional ``note`` field attaches a note to the container.
    Notes live on a per-workspace vault bulletin board
    (``<vault_root>/workspaces/<workspace_id>/container_notes.json``), never in
    Docker labels (docker has no label-update API, so labels are immutable
    after create on a stock engine). On a fresh create the note is written to
    the bulletin board; on reuse a new note overwrites the stored entry, and
    the RESPONSE carries the new note value regardless.

    Returns JSON with structure:
    {
      "success": bool,
      "container_id": str,
      "name": str,
      "status": "created" | "reused",
      "note": str,
      "duration": float,
      "error": str (optional)
    }
    """
    tool: Literal["ContainerStartTool"] = "ContainerStartTool"

    image: str = Field(
        default=DEFAULT_IMAGE,
        description=f"Docker image name (default: {DEFAULT_IMAGE})"
    )
    name: Optional[str] = Field(
        default=None,
        description="Optional container name. If omitted, an auto-generated per-session name is used (agent-exec-<workspace-hash>-<session-tag>)."
    )
    note: Optional[str] = Field(
        default=None,
        description="Optional sticky note attached to the container. Stored in the per-workspace vault bulletin board (container_notes.json), not in Docker labels. On reuse, overwrites the stored note and returns the new value."
    )
    heal: bool = Field(
        default=False,
        description=(
            "Request an EXPLICIT heal/recreate of an unbound container record: "
            "when True, a record whose named container no longer exists is "
            "rebuilt once for the SAME record (only for lifecycle classes that "
            "permit it; a resource/service record is refused with code "
            "'container_record_not_healable'). Operator-style fresh-create "
            "('allow_fresh') is NOT exposed here and stays operator-only."
        ),
    )
    mem_limit: str = Field(
        default=DEFAULT_MEM_LIMIT,
        description=f"Memory limit (e.g., '2g', '4g') (default: {DEFAULT_MEM_LIMIT})"
    )
    cpu_quota: int = Field(
        default=DEFAULT_CPU_QUOTA,
        description=(
            f"CPU quota in microseconds (default {DEFAULT_CPU_QUOTA} = 100ms per "
            "100ms period = one full core)"
        )
    )
    worker_name: Optional[str] = Field(
        default=None,
        description=(
            "[internal] Owner identity of the worker sub-agent that created this "
            "container (injected by ToolExecutor from the worker context var as "
            "'<session_id or unknown>:<worker_name>'). The "
            "``thoughtmachine.worker`` docker label is stamped only for EPHEMERAL "
            "creates; this tool starts a persistent agent container (default "
            "lifecycle class), which is never labelled and therefore never reaped "
            "by worker teardown."
        ),
    )

    def execute(self) -> str:
        start_time = time.time()
        try:
            # RESOURCE-class requests are refused BEFORE any manager call: a
            # resource container owns its own lifecycle (policy
            # ``agent_reachable=False``), so an agent session/worker must not
            # create one -- it could neither exec into nor remove what it made.
            _refusal = _resource_start_refusal(self.image, self.name)
            if _refusal is not None:
                return self._respond(
                    False,
                    duration=time.time() - start_time,
                    error=_refusal,
                    code=START_BLOCKED_RESOURCE_CLASS,
                )
            manager = self._make_manager()
            start_kwargs = dict(
                image=self.image,
                name=self.name,
                note=self.note,
                worker_name=getattr(self, "worker_name", None) or current_worker_name(),
            )
            # Explicit heal: the ONLY way an agent requests a recreate of an
            # unbound record. When ``heal`` is False the call is byte-for-byte
            # identical to before (no extra kwarg); operator-style fresh-create
            # (``allow_fresh``) is deliberately NOT exposed here.
            if self.heal:
                start_kwargs["heal_missing"] = True
            info = manager.start(**start_kwargs)
            if "error" in info:
                error_fields = {"error": info["error"]}
                # Additive, optional: surface the machine-readable refusal code
                # when start() supplied one (never invented when it did not).
                if info.get("code"):
                    error_fields["code"] = info["code"]
                # Additive, optional: surface start-path drift refusal detail.
                if info.get("drift") is not None:
                    error_fields["drift"] = info["drift"]
                return self._respond(
                    False,
                    duration=time.time() - start_time,
                    **error_fields,
                )
            start_fields = {
                "container_id": info["id"],
                "name": info["name"],
                "status": info["status"],
                "note": info.get("note"),
            }
            # Additive, optional: surface start-path drift info when present.
            if info.get("drift") is not None:
                start_fields["drift"] = info["drift"]
            return self._respond(
                True,
                duration=time.time() - start_time,
                **start_fields,
            )
        except RuntimeError as e:
            return self._respond(False, status="error", error=str(e), duration=time.time() - start_time)
        except Exception as e:
            return self._respond(
                False,
                error=f"Unexpected error: {e}",
                duration=time.time() - start_time,
            )


class ContainerExecTool(_ContainerControlBase):
    """Run a shell command inside an existing container.

    Executes ``command`` inside the container identified by ``container_id``
    (previously returned by ContainerStartTool). The command is passed to
    /bin/sh -c with a timeout; on timeout the container is killed and the tool
    returns exit_code -2 with timed_out=True.

    This tool does NOT stop the container: the caller owns the container
    lifecycle (start -> exec... -> stop).

    Workspace access:
    - Container workspace mounted at /workspace (session volume)
    - Working directory defaults to /workspace (other directories are created if missing)
    - Optional environment variables

    Returns JSON with structure:
    {
      "success": bool,
      "exit_code": int,
      "stdout": str,
      "stderr": str,
      "command": str,
      "duration": float,
      "timed_out": bool,
      "error": str (optional)
    }
    """
    required_categories: ClassVar[List[str]] = ["container:use", "filesystem:write"]
    tool: Literal["ContainerExecTool"] = "ContainerExecTool"

    container_id: str = Field(
        ...,
        min_length=1,
        description="ID or name of the container to execute the command in (returned by ContainerStartTool)."
    )
    command: str = Field(
        ...,
        min_length=1,
        description="Shell command to execute inside the container (passed to /bin/sh -c)"
    )
    timeout: int = Field(
        default=30,
        description="Maximum execution time in seconds (default 30)"
    )
    workdir: str = Field(
        default="/workspace",
        description="Working directory inside the container (default: /workspace)"
    )
    environment: Optional[Dict[str, str]] = Field(
        default=None,
        description="Environment variables to set inside container (key=value)"
    )

    def execute(self) -> str:
        start_time = time.time()
        try:
            manager = self._make_manager()
            result = manager.exec(
                self.container_id,
                command=self.command,
                timeout=self.timeout,
                workdir=self.workdir,
                environment=self.environment,
            )
            # A cancelled turn or a pause comes back from exec as an INTERRUPTED
            # payload that already carries the manager's own verdict in ``note``
            # and, when a kill was attempted, the ``kill`` receipt. Surface both
            # instead of substituting a fixed sentence: a constant saying "NOT
            # killed" would contradict the receipt printed beside it.
            if isinstance(result, dict) and result.get("status") == "interrupted":
                fields = dict(
                    status="interrupted",
                    interrupted=True,
                    # Whatever the manager recovered before the kill: the
                    # partial result's exit code when it drained one, else None.
                    exit_code=result.get("exit_code"),
                    reason=result.get("reason"),
                    stdout=result.get("stdout", "") or "",
                    stderr=result.get("stderr", "") or "",
                    command=self.command,
                    duration=time.time() - start_time,
                    timed_out=False,
                    # The manager's verdict verbatim; the constant below is the
                    # fallback for a payload that carries no verdict at all.
                    error=(
                        result.get("note")
                        or "Turn was cancelled while waiting for the command. The "
                        "process inside the container was NOT killed and may "
                        "still be running."
                    ),
                )
                # Copied UNFILTERED under the same key name: every field the
                # manager put there (killed, method, pid, survivors, token...)
                # travels with the verdict it supports.
                if result.get("kill") is not None:
                    fields["kill"] = result["kill"]
                return self._respond(False, **fields)
            timed_out = result["exit_code"] == -2
            fields = dict(
                exit_code=result["exit_code"],
                stdout=result["stdout"],
                stderr=result["stderr"],
                command=self.command,
                duration=time.time() - start_time,
                timed_out=timed_out,
            )
            # Additive, optional: surface exec-path drift info when present.
            drift = result.get("drift")
            if drift is not None:
                fields["drift"] = drift
            return self._respond(result["exit_code"] == 0, **fields)
        except TimeoutError:
            return self._respond(
                False,
                exit_code=-2,
                timed_out=True,
                error=f"Command timed out after {self.timeout} seconds",
                duration=time.time() - start_time,
            )
        except RuntimeError as e:
            return self._respond(
                False,
                exit_code=-1,
                error=str(e),
                duration=time.time() - start_time,
            )
        except Exception as e:
            return self._respond(
                False,
                exit_code=-1,
                error=f"Unexpected error: {e}",
                duration=time.time() - start_time,
            )


class ContainerStopTool(_ContainerControlBase):
    """Stop a container started by ContainerStartTool.

    Idempotent: stopping an already-stopped container reports status "stopped";
    a container that no longer exists reports "missing". This tool never
    raises — failures are returned in the JSON response.

    Returns JSON with structure:
    {
      "success": bool,
      "container_id": str,
      "status": "stopped" | "missing" | "error",
      "name": str (optional),
      "error": str (optional),
      "duration": float
    }
    """
    tool: Literal["ContainerStopTool"] = "ContainerStopTool"

    container_id: str = Field(
        ...,
        min_length=1,
        description="ID or name of the container to stop (returned by ContainerStartTool)."
    )

    def execute(self) -> str:
        start_time = time.time()
        try:
            manager = self._make_manager()
            result = manager.stop(self.container_id)
            return self._respond(
                result.get("status") == "stopped",
                container_id=self.container_id,
                status=result.get("status"),
                name=result.get("name"),
                error=result.get("error"),
                duration=time.time() - start_time,
            )
        except RuntimeError as e:
            return self._respond(False, status="error", error=str(e), duration=time.time() - start_time)
        except Exception as e:
            return self._respond(
                False,
                error=f"Unexpected error: {e}",
                duration=time.time() - start_time,
            )


class ContainerRestartTool(_ContainerControlBase):
    """Restart a container started by ContainerStartTool.

    Restart delegates to ``ContainerManager.restart``, a native lifecycle
    action in its own right: the manager evaluates the destruction gate
    silently, records a single ``action="restart"`` lifecycle event, then
    stops and restarts the very same container/record in place. Like the other
    lifecycle tools this one never raises — failures are returned in the JSON
    response.

    Returns JSON with structure:
    {
      "success": bool,
      "container_id": str,
      "status": "restarted" | "missing" | "refused" | "error",
      "name": str (optional),
      "reason": str (optional),
      "error": str (optional),
      "duration": float
    }
    """
    tool: Literal["ContainerRestartTool"] = "ContainerRestartTool"

    container_id: str = Field(
        ...,
        min_length=1,
        description="ID or name of the container to restart."
    )

    def execute(self) -> str:
        start_time = time.time()
        try:
            manager = self._make_manager()
        except RuntimeError as e:
            return self._respond(False, status="error", error=str(e), duration=time.time() - start_time)
        except Exception as e:
            return self._respond(
                False,
                error=f"Unexpected error: {e}",
                duration=time.time() - start_time,
            )

        try:
            result = manager.restart(self.container_id)
        except RuntimeError as e:
            return self._respond(
                False,
                container_id=self.container_id,
                status="error",
                error=str(e),
                duration=time.time() - start_time,
            )
        except Exception as e:
            return self._respond(
                False,
                container_id=self.container_id,
                status="error",
                error=f"Unexpected error: {e}",
                duration=time.time() - start_time,
            )

        if not isinstance(result, dict):
            result = {}
        if result.get("status") == "restarted":
            return self._respond(
                True,
                container_id=result.get("container_id") or self.container_id,
                status="restarted",
                name=result.get("name"),
                duration=time.time() - start_time,
            )
        return self._respond(
            False,
            container_id=result.get("container_id") or self.container_id,
            status=result.get("status") or "error",
            name=result.get("name"),
            reason=result.get("reason"),
            error=result.get("error"),
            duration=time.time() - start_time,
        )


# ── Slot-usage visibility ────────────────────────────────────────────────────
# The per-workspace container ceiling is enforced in exactly one place:
# ``ContainerManager.start()`` refuses once
# ``len(_active_containers(...)) >= _get_max_containers()``.  The helpers below
# ASK that enforcement code instead of re-deriving its rule, so the usage this
# tool publishes can never disagree with the refusal an agent meets.


def _slot_usage(manager) -> Dict[str, Any]:
    """Aggregate workspace slot usage, measured by the enforcement code.

    The unit is the one ``ContainerManager.start()`` refuses on: a
    PERSISTENT-class container that is not in a terminal state
    (``_active_containers`` -> ``_counts_toward_limit`` -> the shared
    ``consumes_workspace_slot`` predicate).  ``ephemeral`` and ``resource``
    containers never hold one of these slots, so they only ever appear in
    ``containers_not_consuming_slots``.

    Every number is ``None`` -- never a default -- when it cannot be measured,
    and ``slot_usage_unavailable_reason`` then names what was missing.  A row
    whose status or class is unreadable still COUNTS: under-counting would
    understate the ceiling.
    """
    usage: Dict[str, Any] = {
        "slots_consumed": None,
        "slot_limit": None,
        "slots_available": None,
        "containers_not_consuming_slots": None,
        "slot_usage": None,
        "slot_usage_unavailable_reason": None,
    }
    reasons: List[str] = []
    limit = None
    consumed = None
    total = None
    try:
        raw_limit = manager._get_max_containers()
    except Exception as e:
        reasons.append(f"container limit unreadable: {e}")
    else:
        if isinstance(raw_limit, int) and not isinstance(raw_limit, bool):
            limit = raw_limit
        else:
            reasons.append(
                f"container limit unreadable: {raw_limit!r} is not an integer"
            )
    try:
        entries = manager.list_containers()
        consumed = len(manager._active_containers(entries))
        total = len(entries)
    except Exception as e:
        reasons.append(f"workspace container listing unreadable: {e}")
        consumed = None
        total = None
    usage["slots_consumed"] = consumed
    usage["slot_limit"] = limit
    if consumed is not None and total is not None:
        usage["containers_not_consuming_slots"] = total - consumed
    if consumed is not None and limit is not None:
        usage["slots_available"] = limit - consumed
        usage["slot_usage"] = f"{consumed}/{limit}"
    if reasons:
        usage["slot_usage_unavailable_reason"] = "; ".join(reasons)
    return usage


def _counts_toward_slot_limit(manager, entry, status) -> Optional[bool]:
    """Whether THIS container occupies one of the workspace's slots.

    The unit is the ceiling's (see :func:`_slot_usage`): a persistent-class,
    non-terminal container.  The verdict is ASKED of
    ``ContainerManager._counts_toward_limit`` -- the predicate ``start()``
    refuses with -- so this answer, the aggregate and the refusal are one rule.

    ``False`` for a container reported ``missing`` (a gone container holds no
    slot); ``None`` when the container cannot be re-resolved or the predicate
    cannot be asked -- never a permissive guess.
    """
    if status == "missing":
        return False
    if entry is None:
        return None
    try:
        return bool(manager._counts_toward_limit(entry))
    except Exception:
        return None


class ContainerStatusTool(_ContainerControlBase):
    """Report the status of a container.

    Returns the current state of the container identified by ``container_id``
    (running/exited/created/missing), including uptime and memory usage when
    available, plus the lifecycle/ownership description of the container: its
    lifecycle class, owning scope, creator (the live container's
    ``thoughtmachine.created_by`` label, falling back to a session reference
    from the record's intent snapshot, then ``"unknown"``), remaining
    retention TTL, and whether THIS session may remove it. This tool never
    raises — failures are returned in the JSON response.

    Removability is a VERDICT, not a per-class guess: ``removable_by_session``
    is ``true`` (removable now), ``false`` (refused — ``removal_blocked_by``
    then names the layer) or ``null`` (not verifiable from here: the container
    is gone, its state is unreadable, no session id was injected, or it is live
    and its owner cannot be established). ``null`` is never a pass: the remove
    tool refuses those. ``removable_by_session`` is the AUTHORITATIVE field;
    every other removability key here is derived from it.

    ``grain_required_for_remove`` is ``"container:true"`` only when this
    session may remove the container, and ``null`` otherwise. ``null`` means
    NO SESSION GRAIN CAN AUTHORISE THIS REMOVAL — it does NOT mean "no
    permission needed". Either the container is refused for a reason no
    envelope lifts (its lifecycle class is not on the ``ephemeral`` /
    ``persistent`` allow-list, or it is live and this session cannot be shown
    to be its creator), or removability could not be established from here.
    There is no per-class grain table: ``persistent`` is removable by a session
    in the owning workspace like ``ephemeral`` is (a RUNNING one only by the
    session that created it), and ``resource`` / ``service`` / unclassified
    containers are refused for a class no grant changes. Read
    ``removable_by_session`` (and ``removal_blocked_by`` for the reason).

    The verdict comes from the SAME predicate ``ContainerRemoveTool`` refuses
    with, so this description cannot promise a removal the remover would
    reject.

    Returns JSON with structure:
    {
      "success": bool,
      "container_id": str,
      "name": str,
      "status": str,
      "uptime_seconds": int | null,
      "memory_usage_bytes": int | null,
      "owner": str | null,
      "lifecycle_class": str | null,
      "created_by": str | null,
      "ttl_remaining_s": int | null,
      "removable_by_session": bool | null,
      "removal_blocked_by": str | null,
      "grain_required_for_remove": str | null,
      "runtime_commit": str | null,
      "unavailable_reason": str | null,
      "counts_toward_slot_limit": bool | null,
      "slots_consumed": int | null,
      "slot_limit": int | null,
      "slots_available": int | null,
      "containers_not_consuming_slots": int | null,
      "slot_usage": str | null,
      "slot_usage_unavailable_reason": str | null,
      "error": str (optional),
      "duration": float
    }

    The slot-usage fields answer "how close is this workspace to its container
    ceiling". ``counts_toward_slot_limit`` is this container's verdict; the
    aggregates cover the whole workspace. Both are measured by the code
    ``ContainerStartTool`` refuses with, and both use the ceiling's own unit: a
    ``persistent``-class container that is NOT in a terminal state
    (``exited``/``dead``/``removing``). ``ephemeral`` and ``resource``
    containers never hold a slot, so they show up only in
    ``containers_not_consuming_slots``. Every number is ``null`` -- never a
    default -- when it cannot be measured, and
    ``slot_usage_unavailable_reason`` then names the missing measurement.

    A container reported as "missing" carries ``null`` for the nine
    description fields (there is nothing attached to describe), and it holds no
    slot: ``counts_toward_slot_limit`` is ``false``.
    """
    tool: Literal["ContainerStatusTool"] = "ContainerStatusTool"

    container_id: str = Field(
        ...,
        min_length=1,
        description="ID or name of the container to inspect."
    )

    def _describe_container(self, manager) -> Dict[str, Any]:
        """Derive the nine lifecycle/ownership description fields.

        Fail-safe: any resolution error degrades to a neutral value rather
        than raising, and a container that cannot be re-resolved reports an
        UNKNOWN removability (``None``) rather than a permissive one.

        The verdicts come from ``_removal_refusal`` -- the same predicate
        ``ContainerRemoveTool`` refuses with -- so "can this session remove it"
        has exactly one answer in this codebase.
        """
        lifecycle_class = None
        container = None
        try:
            container = manager.client.containers.get(self.container_id)
        except Exception:
            container = None
        if container is not None:
            try:
                lifecycle_class = manager.class_of(container)
            except Exception:
                lifecycle_class = None

        record = None
        if container is not None:
            try:
                from thoughtmachine.container_record import (
                    RECORD_LABEL_KEY,
                    find_by_docker_label,
                )
                labels = getattr(container, "labels", None) or {}
                record_id = labels.get(RECORD_LABEL_KEY) if hasattr(labels, "get") else None
                if record_id:
                    record = find_by_docker_label(record_id)
            except Exception:
                record = None

        if lifecycle_class == "resource":
            owner = "operator"
        elif lifecycle_class == "ephemeral":
            owner = getattr(self, "session_id", None) or "workspace"
        else:
            owner = "workspace"

        # Creator: the live container's ``thoughtmachine.created_by`` label is
        # authoritative (the record-creation path stamps it).  Records written
        # before that label existed fall back to a session reference in
        # ``intent_snapshot``; a container with neither reports "unknown".
        created_by = "unknown"
        if container is not None:
            try:
                from thoughtmachine.container_record.hook import CREATED_BY_LABEL
                labels = getattr(container, "labels", None) or {}
                created_by = labels.get(CREATED_BY_LABEL) or "unknown"
            except Exception:
                created_by = "unknown"
        if created_by == "unknown" and record is not None:
            snapshot = getattr(record, "intent_snapshot", None) or {}
            if isinstance(snapshot, dict) and snapshot.get("session_id"):
                created_by = "session-{}".format(snapshot["session_id"])

        ttl_remaining_s = None
        retention_days = (
            getattr(record, "retention_days", None) if record is not None else None
        )
        if retention_days:
            try:
                created_at = str(getattr(record, "created_at", "") or "")
                if created_at:
                    created_ts = datetime.fromisoformat(
                        created_at.replace("Z", "+00:00")
                    ).timestamp()
                    ttl_remaining_s = max(
                        0, int(retention_days * 86400 - (time.time() - created_ts))
                    )
            except Exception:
                ttl_remaining_s = None

        # Removability is ASKED, never guessed: ``_removal_refusal`` is the very
        # predicate ContainerRemoveTool refuses with, so this description cannot
        # promise a removal the remover would reject.  It is also why the old
        # per-class grain table is gone -- it claimed an operator-only grain for
        # ``persistent`` long after the remove path had started allowing it.
        removable_by_session = None
        removal_blocked_by = None
        if container is not None:
            removal_blocked_by, _reason = _removal_refusal(
                lifecycle_class, container, getattr(self, "session_id", None)
            )
            if removal_blocked_by is None:
                removable_by_session = True
            elif removal_blocked_by != REMOVAL_BLOCKED_UNVERIFIABLE_OCCUPANCY:
                removable_by_session = False
            # else: stays None.  A live container whose owner cannot be
            # established is NOT a pass (the remove tool refuses it);
            # ``removal_blocked_by`` still names what stopped it.

        # The grain is DERIVED from that verdict, never from the class: only a
        # container this session may actually remove advertises the boolean
        # ``container`` grant.  Nothing lifts a class block, so a blocked or
        # unverifiable container advertises no grain at all.
        grain_required_for_remove = "container:true" if removable_by_session else None

        # The unmet-session-requirement reason only applies to persistent
        # containers (they may outlive a session whose grant narrowed).
        # Recomputed live on each call; fail-safe to None.
        unavailable_reason = None
        if lifecycle_class == "persistent":
            try:
                unavailable_reason = manager.unavailable_reason(container) or None
            except Exception:
                unavailable_reason = None

        return {
            "owner": owner,
            "lifecycle_class": lifecycle_class,
            "created_by": created_by,
            "ttl_remaining_s": ttl_remaining_s,
            "removable_by_session": removable_by_session,
            "removal_blocked_by": removal_blocked_by,
            "grain_required_for_remove": grain_required_for_remove,
            "runtime_commit": _runtime_commit(),
            "unavailable_reason": unavailable_reason,
        }

    def _slot_entry(self, manager) -> Optional[Dict[str, Any]]:
        """The ``list_containers``-shaped entry for THIS container, or ``None``.

        ``ContainerManager._counts_toward_limit`` reads exactly these keys, so
        the per-container verdict is computed from the same row shape the
        ceiling counts. ``None`` when the container cannot be re-resolved.
        """
        try:
            container = manager.client.containers.get(self.container_id)
            labels = getattr(container, "labels", None) or {}
            tags = getattr(getattr(container, "image", None), "tags", None) or []
            return {
                "container_id": getattr(container, "id", None),
                "name": getattr(container, "name", None),
                "image": tags[0] if tags else None,
                "status": getattr(container, "status", None),
                "labels": dict(labels),
            }
        except Exception:
            return None

    def _workspace_ownership_refusal(self, manager) -> Optional[str]:
        """Return a refusal message when the container is not owned by this workspace.

        The container's ``thoughtmachine.workspace_id`` label must match the
        caller's workspace; a mismatch (or an unresolvable caller workspace)
        fails closed so a session can never inspect another workspace's
        container. Returns None when ownership is confirmed or the container
        cannot be resolved (a missing container has nothing to compare).
        """
        try:
            container = manager.client.containers.get(self.container_id)
        except Exception:
            return None
        labels = getattr(container, "labels", None) or {}
        owner_ws = labels.get(WORKSPACE_ID_LABEL) if hasattr(labels, "get") else None
        caller_ws = getattr(manager, "workspace_id", None)
        if not caller_ws or str(caller_ws) in ("", "default"):
            return "cannot verify container ownership: this session's workspace is unknown"
        if owner_ws and str(owner_ws) != str(caller_ws):
            return (f"container belongs to workspace `{owner_ws}`; "
                    f"this session is `{caller_ws}`.")
        if not owner_ws:
            logger.warning(
                "container %s has no workspace_id label; caller workspace "
                "unknown, allowing query (legacy container).",
                self.container_id,
            )
        return None

    def execute(self) -> str:
        start_time = time.time()
        try:
            manager = self._make_manager()
            # This is the agent's EXPLICIT, on-demand status query (never a
            # poll): it keeps the deep, exec-derived fields its documented
            # contract promises (installed_packages / disk_usage /
            # recent_commands). The 5 s dashboard poll uses the cheap default.
            result = manager.status(self.container_id, deep=True)
            _refusal = self._workspace_ownership_refusal(manager)
            if _refusal is not None:
                return self._respond(False, status="error", error=_refusal,
                                     container_id=self.container_id,
                                     duration=time.time() - start_time)
            described = dict(result)
            if described.get("status") == "missing":
                described.update(
                    owner=None,
                    lifecycle_class=None,
                    created_by=None,
                    ttl_remaining_s=None,
                    removable_by_session=None,
                    removal_blocked_by=None,
                    grain_required_for_remove=None,
                    runtime_commit=None,
                    unavailable_reason=None,
                )
            else:
                described.update(self._describe_container(manager))
            described.update(_slot_usage(manager))
            described["counts_toward_slot_limit"] = _counts_toward_slot_limit(
                manager, self._slot_entry(manager), described.get("status")
            )
            return self._respond(True, **described, duration=time.time() - start_time)
        except RuntimeError as e:
            return self._respond(False, status="error", error=str(e), duration=time.time() - start_time)
        except Exception as e:
            return self._respond(False, status="error", error=f"Unexpected error: {e}", duration=time.time() - start_time)


class ContainerListTool(_ContainerControlBase):
    """List the containers currently tracked for this workspace.

    Queries the Docker daemon for every container (running or not) carrying
    this workspace's ``thoughtmachine.workspace_id`` label — the exact label
    source ``ContainerStartTool`` applies — so containers started by other
    workspaces, or unlabeled ones, never appear. This tool never raises —
    failures are returned in the JSON response.

    Every row carries ``envelope_status``: ``"within"`` when the live container
    is inside THIS session's grant, ``"outside"`` when it is more permissive
    (``unavailable_reason`` then names what it needs), and ``"unknown"`` when
    the verdict cannot be computed (no session, unresolvable policy, or
    unreadable isolation attrs) — ``"unknown"`` is not a pass. The rows are
    passed through verbatim: a row that does not carry a key is never defaulted
    here.

    Returns JSON with structure:
    {
      "success": bool,
      "containers": [
        {
          "container_id": str,
          "name": str,
          "image": str | null,
          "status": str,
          "uptime_seconds": int | null,
          "workspace_id": str,
          "note": str,
          "envelope_status": "within" | "outside" | "unknown",
          "unavailable_reason": str (present ONLY when envelope_status == "outside")
        }
      ],
      "count": int,
      "duration": float,
      "error": str (optional)
    }
    """
    tool: Literal["ContainerListTool"] = "ContainerListTool"

    def execute(self) -> str:
        start_time = time.time()
        try:
            manager = self._make_manager()
            containers = manager.list_containers()
            return self._respond(
                True,
                containers=containers,
                count=len(containers),
                duration=time.time() - start_time,
            )
        except RuntimeError as e:
            return self._respond(False, status="error", error=str(e), duration=time.time() - start_time)
        except Exception as e:
            return self._respond(
                False,
                error=f"Unexpected error: {e}",
                duration=time.time() - start_time,
            )


class ContainerBuildTool(_ContainerControlBase):
    """Build a Docker image from the vault-managed Dockerfile.

    Vault-gated: always builds from the vault-managed ``<workspace>/Dockerfile``
    (the resolved registry workspace root — no ``dockerfile_path`` override).
    The build context contains ONLY that Dockerfile: it is copied into a
    temporary build directory, so workspace files are NOT available during
    builds (``COPY .`` cannot see the local tree). When ``tag`` is omitted it
    is auto-generated from the workspace path (the same
    ``agent-executor-<hash>`` convention ``docker_executor`` uses). This tool
    never raises — failures are returned in the JSON response.

    Returns JSON with structure:
    {
      "success": bool,
      "status": "ok" | "error" | "interrupted",
      "image_tag": str,
      "build_log": str,
      "duration": float,
      "interrupted": bool,        (only when status == "interrupted")
      "reason": str,              (only when status == "interrupted")
      "note": str,                (only when status == "interrupted")
      "error": str (optional)
    }

    ``build_log`` is present on the failure path too: the daemon's build
    failure text and the tail of the collected build log explain WHY a build
    failed, so it must not be dropped with the success fields.

    An INTERRUPTED build (``status == "interrupted"``) means the client
    stopped READING the build stream because the turn was stopped/paused/
    cancelled.
    There is no kill handle for a build in flight: the daemon was never told to
    stop and may still be building that image. ``build_log`` then carries the
    partial log tail and ``note`` says exactly that.
    """
    tool: Literal["ContainerBuildTool"] = "ContainerBuildTool"

    tag: Optional[str] = Field(
        None,
        description="Image tag to build (auto-generated from the workspace path when absent).",
    )

    nocache: bool = Field(
        False,
        description=(
            "If True, force the build to bypass the Docker layer cache. "
            "Default False preserves the cached/drift-gated behaviour."
        ),
    )

    def _build_interrupt_reason(self):
        """Reason this turn must stop reading a build stream (else ``None``).

        Mirrors ``WorkerThread._wait_interrupt_reason``: the STOP is checked
        first, then the PAUSE, then only a BOUND turn token (an unbound fallback
        token is not a reason to abandon work). A stop preempts everything, so
        it is reported as ``stop`` even when a pause or a turn cancel is also
        set -- the same precedence as ``signal_bus.wait`` and the host port.
        Built here, at the tool boundary, and threaded down as a predicate --
        ``infra/`` never imports ``tools/``.
        """
        try:
            from tools.cancellation import active_stop_event

            stop_token = active_stop_event()
            if stop_token is not None and stop_token.is_set():
                return "stop"
        except Exception:  # pragma: no cover - cancellation plumbing absent
            pass
        try:
            from tools.sleep_tool import (
                _tls, cancel_reason, is_interrupted, pause_requested,
            )
        except Exception:  # pragma: no cover - cancellation plumbing absent
            return None
        try:
            if pause_requested():
                return "paused"
            if getattr(_tls, "event", None) is not None and is_interrupted():
                return cancel_reason() or "turn_cancelled"
        except Exception:  # pragma: no cover - never break a build over this
            return None
        return None

    def execute(self) -> str:
        start_time = time.time()
        try:
            manager = self._make_manager()
            # Thread the interruption predicate through the SEAM, not through
            # the call: build_image's call signature is pinned by existing
            # expectations (``assert_called_once_with(tag=None, nocache=False)``).
            _set_predicate = getattr(
                manager, "set_build_interrupt_predicate", None
            )
            if _set_predicate is not None:
                _set_predicate(self._build_interrupt_reason)
            result = manager.build_image(tag=self.tag, nocache=self.nocache)
            # A paused turn stops the build READ: nothing was built and the
            # daemon was never told to stop. Surface it instead of reporting a
            # successful build of an image that may not exist yet.
            if isinstance(result, dict) and result.get("status") == "interrupted":
                return self._respond(
                    False,
                    status="interrupted",
                    interrupted=True,
                    reason=result.get("reason"),
                    build_log=result.get("build_log", "") or "",
                    note=result.get("note") or BUILD_INTERRUPTED_NOTE,
                    duration=time.time() - start_time,
                    error=(
                        "The build was interrupted while its log stream was "
                        "being read. The Docker daemon was NOT told to stop: "
                        "the image may still be building."
                    ),
                )
            return self._respond(
                True,
                status="ok",
                **result,
                duration=time.time() - start_time,
            )
        except RuntimeError as e:
            build_log = getattr(e, "build_log", "") or ""
            if not isinstance(build_log, str):
                build_log = "\n".join(str(line) for line in build_log)
            return self._respond(
                False,
                status="error",
                error=str(e),
                build_log=build_log,
                duration=time.time() - start_time,
            )
        except Exception as e:
            return self._respond(
                False,
                error=f"Unexpected error: {e}",
                duration=time.time() - start_time,
            )


class ContainerLogsTool(_ContainerControlBase):
    """Fetch the stdout/stderr logs of a running (or exited) container.

    Returns the last ``tail`` lines of the container's log output as separate
    ``stdout`` and ``stderr`` strings (each truncated to 100KB). ``since`` is
    passed through to Docker unmodified — it accepts a duration such as
    ``'10m'``, an RFC3339 timestamp, or a Unix timestamp. This tool never
    raises — failures are returned in the JSON response.

    Returns JSON with structure:
    {
      "success": bool,
      "stdout": str,
      "stderr": str,
      "duration": float,
      "error": str (optional)
    }
    """
    tool: Literal["ContainerLogsTool"] = "ContainerLogsTool"

    container_id: str = Field(
        ...,
        min_length=1,
        description="Container ID or name to fetch logs for.",
    )
    tail: int = Field(
        100,
        description="Number of log lines to fetch from the end (default: 100).",
    )
    since: Optional[str] = Field(
        None,
        description=(
            "Fetch logs emitted after this time — a duration (e.g. '10m'), "
            "RFC3339 timestamp, or Unix timestamp; passed through to Docker."
        ),
    )

    def execute(self) -> str:
        start_time = time.time()
        try:
            manager = self._make_manager()
            result = manager.get_logs(
                container_id=self.container_id,
                tail=self.tail,
                since=self.since,
            )
            return self._respond(
                True,
                **result,
                duration=time.time() - start_time,
            )
        except RuntimeError as e:
            return self._respond(False, status="error", error=str(e), duration=time.time() - start_time)
        except Exception as e:
            return self._respond(
                False,
                error=f"Unexpected error: {e}",
                duration=time.time() - start_time,
            )




#: Docker states in which the container has a live process somebody may be using
#: right now (``paused`` included: the process exists, frozen).
_LIVE_CONTAINER_STATES = frozenset({"running", "restarting", "paused"})


def _container_live_state(container) -> Optional[bool]:
    """Whether ``container`` is LIVE: True, False, or None when unreadable.

    ``status`` is what the Docker SDK exposes on a real ``Container``; the
    ``attrs["State"]["Running"]`` fallback covers objects that only carry an
    inspect payload.
    """
    status = getattr(container, "status", None)
    if isinstance(status, str) and status:
        return status in _LIVE_CONTAINER_STATES
    attrs = getattr(container, "attrs", None)
    state = attrs.get("State") if isinstance(attrs, dict) else None
    running = state.get("Running") if isinstance(state, dict) else None
    if isinstance(running, bool):
        return running
    return None


#: Prefix of an agent/session create stamp: the ``CREATED_BY_LABEL`` value is
#: ``agent:session:<session_id>`` (SSOT ``thoughtmachine/container_record/hook.py``,
#: ``_AGENT_PREFIX``).  Parsed here only to NAME the occupant in a refusal
#: message -- never to decide one.
AGENT_STAMP_PREFIX = "agent:session:"

#: Docker label carrying a worker sub-agent's identity, ``<session>:<worker>``
#: (stamped by ``ContainerManager.start(worker_name=...)``; SSOT
#: ``infra/container_manager.py``'s ``_WORKER_LABEL``).  Read only to name the
#: occupant; it is not a removability input.
OCCUPANT_WORKER_LABEL = "thoughtmachine.worker"


def _container_state_label(container) -> Optional[str]:
    """The container's Docker state string (``running``/``paused``/...), or None.

    ``status`` is what the Docker SDK exposes on a real ``Container``;
    ``attrs["State"]["Status"]`` covers objects that only carry an inspect
    payload.  Type-guarded: a partial or mocked object must not put a non-string
    into a refusal message.
    """
    status = getattr(container, "status", None)
    if isinstance(status, str) and status:
        return status
    attrs = getattr(container, "attrs", None)
    state = attrs.get("State") if isinstance(attrs, dict) else None
    label = state.get("Status") if isinstance(state, dict) else None
    if isinstance(label, str) and label:
        return label
    return None


def _occupant_identity(
    container,
) -> Tuple[Optional[str], Optional[int], Optional[str]]:
    """``(session_id, pid, worker)`` of the live occupant -- each best-effort.

    NAMING only: the refusal was already decided from the
    ``thoughtmachine.created_by`` stamp, so an unreadable element here costs
    detail, never the refusal.  ``session_id`` is the stamp's ``agent:session:``
    suffix (absent for an operator/system stamp), ``pid`` comes from the inspect
    payload, ``worker`` from the worker label.

    Every element is type-guarded: inspect payloads are external data, and a
    mocked or partial object must not leak a non-string or a non-int into a
    message.
    """
    labels = getattr(container, "labels", None)
    stamp = None
    try:
        from thoughtmachine.container_record.hook import CREATED_BY_LABEL
    except Exception:
        CREATED_BY_LABEL = None
    if CREATED_BY_LABEL and hasattr(labels, "get"):
        stamp = labels.get(CREATED_BY_LABEL)

    session = None
    if isinstance(stamp, str) and stamp.startswith(AGENT_STAMP_PREFIX):
        session = stamp[len(AGENT_STAMP_PREFIX):].strip() or None

    pid = None
    attrs = getattr(container, "attrs", None)
    state = attrs.get("State") if isinstance(attrs, dict) else None
    raw_pid = state.get("Pid") if isinstance(state, dict) else None
    # ``bool`` is an ``int`` subclass: a True/False payload is not a pid.
    if isinstance(raw_pid, int) and not isinstance(raw_pid, bool) and raw_pid > 0:
        pid = raw_pid

    worker = labels.get(OCCUPANT_WORKER_LABEL) if hasattr(labels, "get") else None
    if not (isinstance(worker, str) and worker.strip()):
        worker = None

    return (session, pid, worker)


def _occupant_fields(container) -> dict:
    """Response fields naming the live occupant of a refused container.

    Additive to the refusal envelope: ``reason`` already says the container is
    taken, and these let a caller act on (or quote) that without parsing
    English.  Only readable elements are published -- an unknown one is omitted
    rather than sent as ``null``, which would read as "there is none".
    """
    session, pid, worker = _occupant_identity(container)
    fields = {}
    if session is not None:
        fields["occupant_session_id"] = session
    if pid is not None:
        fields["occupant_pid"] = pid
    if worker is not None:
        fields["occupant_worker"] = worker
    return fields


#: Stable, machine-readable refusal code returned by ``ContainerStartTool``
#: when the requested start is RESOURCE-class (the ``tm-resource-git`` image,
#: or a ``tm-res-`` container name).  Resource containers own their own
#: lifecycle (``agent_reachable=False``), so an agent session or worker may
#: not create one; the refusal is reported in the tool's JSON ``code`` field.
START_BLOCKED_RESOURCE_CLASS = "resource_class_not_startable"


def _resource_start_refusal(image, name) -> Optional[str]:
    """Refusal message when a START request names a RESOURCE-class container.

    Delegates identity to the shared, pure probe
    :func:`thoughtmachine.container_record.lifecycle_policy.is_resource_like`
    -- the SAME single source of truth the manager and the removal fence use --
    so the tool cannot drift into a slightly different idea of "resource"
    than the lifecycle policy that declares the class ``agent_reachable=False``.
    Returns ``None`` for every ordinary workspace request.
    """
    if not _is_resource_like({}, name=name, image_tags=image):
        return None
    return (
        "refused: this request is resource-class "
        f"(image {_RESOURCE_IMAGE!r} or a name beginning with 'tm-res-'), and a "
        "resource container owns its own lifecycle -- it cannot be started "
        "from an agent session or worker. Start an ordinary workspace "
        f"container instead (e.g. image {DEFAULT_IMAGE!r})"
    )


#: Stable, machine-readable codes for "why this session may NOT remove the
#: container" (see :func:`_removal_refusal`).  ``ContainerStatusTool`` publishes
#: them verbatim in ``removal_blocked_by``, so they are part of the response
#: contract: never reword one without re-wording the description with it.
REMOVAL_BLOCKED_LIVE_OCCUPANT = "live_occupant"
REMOVAL_BLOCKED_UNVERIFIABLE_OCCUPANCY = "unverifiable_occupancy"
REMOVAL_BLOCKED_LIFECYCLE_CLASS_PREFIX = "lifecycle_class:"


def _occupancy_refusal(container, session_id) -> Tuple[Optional[str], Optional[str]]:
    """Return ``(code, message)`` when the container is LIVE but not OURS.

    ``_workspace_ownership_refusal`` proves the container belongs to this
    WORKSPACE; it says nothing about whether another session is USING it
    right now.  Sessions share a workspace, so ownership alone would let one
    session delete another session's running container -- and a running
    container can be another agent's in-flight work, where the delete has no
    undo and no review afterwards.

    So a LIVE container is only removable by the session that created it:
    the ``thoughtmachine.created_by`` label stamps ``agent:session:<id>`` at
    creation.  Two cases deliberately stay permissive/closed:

    - a STOPPED container is occupied by nobody, so it stays removable --
      that is what lets one session clean up what another left behind;
    - an absent/unreadable stamp on a LIVE container FAILS CLOSED: "I cannot
      prove this is not somebody's running work" must not authorise a kill
      (the same asymmetry the ownership layer applies to an unlabelled
      container).

    ``(None, None)`` is the only permissive answer: not live, or provably
    ours.  ``REMOVAL_BLOCKED_LIVE_OCCUPANT`` is a PROVEN foreign occupant;
    ``REMOVAL_BLOCKED_UNVERIFIABLE_OCCUPANCY`` is a live container whose owner
    cannot be established from here (the caller refuses it).
    """
    live = _container_live_state(container)
    if live is None:
        return (
            REMOVAL_BLOCKED_UNVERIFIABLE_OCCUPANCY,
            "cannot verify whether the container is running: its state is "
            "unreadable, and a running container may be another session's "
            "live work (removal cannot be undone)",
        )
    if not live:
        return (None, None)

    if not session_id:
        return (
            REMOVAL_BLOCKED_UNVERIFIABLE_OCCUPANCY,
            "cannot verify container occupancy: this session's id is "
            "unknown, so the running container may belong to another session",
        )
    try:
        from thoughtmachine.container_record.hook import (
            CREATED_BY_LABEL,
            agent_created_by,
        )
    except Exception:  # importable in every shipped layout; fail closed anyway
        return (
            REMOVAL_BLOCKED_UNVERIFIABLE_OCCUPANCY,
            "cannot verify container occupancy: the creator stamp "
            "(thoughtmachine.created_by) is unreadable in this process",
        )

    labels = getattr(container, "labels", None) or {}
    stamp = labels.get(CREATED_BY_LABEL) if hasattr(labels, "get") else None
    mine = agent_created_by(session_id, caller="ContainerRemoveTool")
    if not stamp:
        return (
            REMOVAL_BLOCKED_UNVERIFIABLE_OCCUPANCY,
            "container is running and carries no creator stamp "
            f"(`{CREATED_BY_LABEL}`), so this session (`{mine}`) cannot be "
            "shown to be its owner; a running container may be another "
            "session's live work and removal cannot be undone",
        )
    if str(stamp) != mine:
        # The refusal states four facts the caller needs to ACT: it is REFUSED,
        # the container is OCCUPIED BY A LIVE JOB, WHO owns that job, and that
        # the removal cannot happen NOW.  It must never say "operator": nothing
        # in this path waits for one (the pre-#668 class refusal did, and that
        # is precisely what made it a lie about a ``persistent`` container an
        # agent session can remove).  What unblocks this is the OWNER session
        # stopping it, or the container reaching a stopped state -- both named,
        # so the message points at an action that exists.
        details = [_container_state_label(container) or "live"]
        session, pid, worker = _occupant_identity(container)
        if session:
            details.append(f"session `{session}`")
        if pid:
            details.append(f"pid {pid}")
        if worker:
            details.append(f"worker `{worker}`")
        return (
            REMOVAL_BLOCKED_LIVE_OCCUPANT,
            "refused: the container is occupied by a live job "
            f"({'; '.join(details)}), so it cannot be removed now. It was "
            f"created by `{stamp}`, not by this session (`{mine}`); stop it "
            "from the session that created it, or remove it once it is stopped",
        )
    return (None, None)


def _removal_refusal(
    lifecycle_class, container, session_id
) -> Tuple[Optional[str], Optional[str]]:
    """The ONE removability predicate: ``(code, message)``, or ``(None, None)``.

    ``ContainerRemoveTool`` refuses with it and ``ContainerStatusTool``
    describes with it, so the status response cannot advertise a removal the
    remover would reject, and the two cannot drift into two subtly different
    rules.

    Layers, in this order:

    1. the lifecycle-class ALLOW-list: ``ephemeral`` and ``persistent`` only.
       The code names the class (``lifecycle_class:<class>``); an
       unclassifiable one -- ``None``, blank, non-string -- is reported as
       ``lifecycle_class:unclassified``.  It is an ALLOW-list, not a deny-list
       of the operator-only classes, so a new or blank class never inherits
       permission by omission;
    2. the live-occupant guard (:func:`_occupancy_refusal`).

    Workspace OWNERSHIP is deliberately NOT part of this predicate: the remove
    path checks it FIRST, on its own, so a container in another workspace
    never even learns why it would be refused.  Ownership is a fact about the
    CALLER's workspace, not about the container's own removability.
    """
    if lifecycle_class not in _REMOVABLE_LIFECYCLE_CLASSES:
        label = lifecycle_class
        if not isinstance(label, str) or not label.strip():
            label = "unclassified"
        return (
            "{}{}".format(REMOVAL_BLOCKED_LIFECYCLE_CLASS_PREFIX, label),
            f"container lifecycle class {lifecycle_class!r} cannot be "
            "removed from an agent session (only 'ephemeral' and "
            "'persistent' workspace containers can)",
        )
    return _occupancy_refusal(container, session_id)


class ContainerRemoveTool(_ContainerControlBase):
    """Remove a container started by ContainerStartTool.

    Stops the container (best-effort) and then deletes it with ``force=True``.
    Idempotent: removing an already-removed (or never-created) container reports
    status "removed". This tool never raises — failures are returned in the JSON
    response.

    Removal is gated in four layers, in this order:

    1. the permission envelope: the security gate refuses any session without
       the boolean ``container`` grant before this tool runs;
    2. workspace ownership: the container's ``thoughtmachine.workspace_id``
       label must match the caller's workspace, and an unlabelled or
       unverifiable container fails closed;
    3. the lifecycle-class ALLOW-list: ``ephemeral`` and ``persistent``
       containers may be removed. ``persistent`` is included on the operator's
       ruling -- it is ``ContainerManager.start``'s DEFAULT class, so refusing
       it left a session unable to clean up what it had started. ``resource``,
       ``service`` and any unclassifiable container are refused HERE, before any
       Docker verb, because they are not this workspace's property;
    4. the live-occupant guard: a RUNNING container may only be removed by the
       session that created it (``thoughtmachine.created_by`` stamps
       ``agent:session:<id>``). Workspace ownership proves WHICH WORKSPACE the
       container belongs to, never that no other session is using it right
       now -- sessions share a workspace, and killing a live container has no
       undo. A stopped container stays removable (so one session can clean up
       what another left behind); an absent or unreadable stamp on a live
       container fails closed.

    The manager's lifecycle funnel re-checks the class afterwards; that is a
    second opinion on the same fact, not the reason this tool is safe.

    Returns JSON with structure:
    {
      "success": bool,
      "container_id": str,
      "status": "removed" | "refused" | "error",
      "name": str (optional),
      "reason": str (optional),
      "removal_blocked_by": str (optional; the stable block code -- one of
                           "live_occupant", "unverifiable_occupancy" or
                           "lifecycle_class:<class>"),
      "occupant_session_id": str (optional; live_occupant only -- the session
                           whose live job occupies the container),
      "occupant_pid": int (optional; live_occupant only),
      "occupant_worker": str (optional; live_occupant only),
      "error": str (optional),
      "duration": float
    }

    A ``live_occupant`` refusal names the live job that blocks the removal and
    states that the container cannot be removed NOW; it never defers the caller
    to an operator, because no operator step exists on this path.  The unblock
    is: the owning session stops it, or the container reaches a stopped state.
    """
    tool: Literal["ContainerRemoveTool"] = "ContainerRemoveTool"

    # SECURITY (F4): removal is scoped to ONE workspace, exactly like the read
    # path (ContainerStatusTool/ContainerListTool). ToolExecutor pops any
    # caller-supplied ``workspace_id`` and injects its own resolved id, so the
    # workspace that authorises the delete can never be chosen by the model.
    pinned_workspace_id: ClassVar[bool] = True

    container_id_or_name: str = Field(
        ...,
        min_length=1,
        description="ID or name of the container to remove (returned by ContainerStartTool)."
    )
    workspace_id: SkipJsonSchema[Optional[str]] = Field(
        default=None,
        exclude=True,
        description="Workspace id injected by ToolExecutor; never a caller argument.",
    )

    def _workspace_ownership_refusal(self, manager, container) -> Optional[str]:
        """Return a refusal message when the container is not owned by this workspace.

        The delete path must be scoped exactly like the read path: the
        container's ``thoughtmachine.workspace_id`` label must match the
        caller's workspace; a mismatch (or an unresolvable caller workspace)
        fails closed so a session can never DELETE another workspace's
        container. Returns None only when ownership is CONFIRMED (matching
        label); an unlabelled container is refused, not allowed through.
        """
        labels = getattr(container, "labels", None) or {}
        owner_ws = labels.get(WORKSPACE_ID_LABEL) if hasattr(labels, "get") else None
        caller_ws = getattr(manager, "workspace_id", None)
        if not caller_ws or str(caller_ws) in ("", "default"):
            return "cannot verify container ownership: this session's workspace is unknown"
        if owner_ws and str(owner_ws) != str(caller_ws):
            return (f"container belongs to workspace `{owner_ws}`; "
                    f"this session is `{caller_ws}`.")
        if not owner_ws:
            # ASYMMETRY (deliberate): the READ path (ContainerStatusTool)
            # warns and proceeds on an unlabelled legacy container, because
            # inspecting one is harmless.  DELETE must not: an unlabelled
            # container is indistinguishable from another workspace's, and a
            # delete cannot be undone or reviewed afterwards.  So this layer
            # fails CLOSED here where the read layer fails open.
            return (
                "cannot verify container ownership: container carries no "
                "workspace label"
            )
        return None

    def execute(self) -> str:
        start_time = time.time()
        try:
            manager = self._make_manager(self.workspace_id)
        except RuntimeError as e:
            return self._respond(False, status="error", error=str(e), duration=time.time() - start_time)
        except Exception as e:
            return self._respond(
                False,
                error=f"Unexpected error: {e}",
                duration=time.time() - start_time,
            )

        try:
            container = manager.client.containers.get(self.container_id_or_name)
        except NotFound:
            # Idempotent: an absent container is already "removed".
            return self._respond(
                True,
                container_id=self.container_id_or_name,
                status="removed",
                duration=time.time() - start_time,
            )
        except Exception as e:
            return self._respond(
                False,
                container_id=self.container_id_or_name,
                status="error",
                error=str(e),
                duration=time.time() - start_time,
            )

        # Ownership is checked BEFORE the class allowance and the live-occupant
        # guard (both inside _removal_refusal): a container in another workspace
        # must not even learn why it would be refused.
        _refusal = self._workspace_ownership_refusal(manager, container)
        if _refusal is not None:
            return self._respond(
                False,
                container_id=self.container_id_or_name,
                status="refused",
                reason=_refusal,
                duration=time.time() - start_time,
            )

        try:
            lifecycle_class = manager.class_of(container)
        except Exception:
            # An unclassifiable container cannot be shown to be removable.
            lifecycle_class = None

        # ONE predicate answers "may this session remove it?" -- the same one
        # ContainerStatusTool publishes in ``removable_by_session`` /
        # ``removal_blocked_by``, so a description can never promise a removal
        # this tool would refuse.  The class ALLOW-list and the live-occupant
        # guard live in it, in that order.
        _refusal_code, _refusal_reason = _removal_refusal(
            lifecycle_class, container, getattr(self, "session_id", None)
        )
        if _refusal_code is not None:
            # ``removal_blocked_by`` is the stable code (the same one
            # ContainerStatusTool publishes), so a caller can branch on the
            # block without parsing ``reason``; the occupant fields name the
            # live job when it is reachable, and are ABSENT otherwise.
            return self._respond(
                False,
                container_id=self.container_id_or_name,
                status="refused",
                reason=_refusal_reason,
                removal_blocked_by=_refusal_code,
                **(
                    _occupant_fields(container)
                    if _refusal_code == REMOVAL_BLOCKED_LIVE_OCCUPANT
                    else {}
                ),
                duration=time.time() - start_time,
            )

        try:
            result = manager.remove(self.container_id_or_name, keep_record=False)
        except RuntimeError as e:
            return self._respond(False, status="error", error=str(e), duration=time.time() - start_time)
        except Exception as e:
            return self._respond(
                False,
                container_id=self.container_id_or_name,
                status="error",
                error=f"Unexpected error: {e}",
                duration=time.time() - start_time,
            )

        return self._respond(
            result.get("status") == "removed",
            container_id=self.container_id_or_name,
            status=result.get("status"),
            name=result.get("name"),
            reason=result.get("reason"),
            error=result.get("error"),
            duration=time.time() - start_time,
        )

