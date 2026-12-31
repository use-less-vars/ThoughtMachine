"""
workspace_routes.py — REST API for per-workspace file read/write.

Provides GET/PUT endpoints for workspace files (Dockerfile, domain_allowlist,
workers, mcp_servers) as well as GET effective_permissions.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

logger = logging.getLogger(__name__)

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel

from thoughtmachine.workspace_registry import WorkspaceRegistry

# ``WorkspaceCapabilities`` / ``load_workspace_capabilities`` are no longer
# consulted for DISPLAY values (capabilities now come from the fail-closed
# security gate), but they stay importable from this module: they are the
# historical monkeypatch seam used by the permission tests.
from thoughtmachine.workspace_capabilities import (  # noqa: F401
    DEFAULT_GIT_IDENTITY,
    WorkspaceCapabilities,
    _workspace_dir,
    ensure_workspace_dirs,
    load_workspace_capabilities,
)

from thoughtmachine.permission_store import (
    PermissionStoreError,
    read_session_permissions,
)
from thoughtmachine.vault import vault_root

from tools.workspace.command_channel import (
    COMMAND_FILENAME,
    CommandFence,
    write_command,
)
from tools.workspace.worker_registry import WorkerRegistry as _WorkerRegistry, key_parts
from tools.workspace.worker_runtime import StaleWorkerFence, runtime_handle_for
from tools.workspace.pause_delivery import signal_pause
_worker_registry = _WorkerRegistry.get_instance()._worker_registry
_registry_lock = _WorkerRegistry.get_instance()._registry_lock

from tools.host_resource_policy import load_workspace_config

from agent.models.worker_definition import WorkerDefinition


# Module-level reference for monkeypatchability in tests; the import is
# guarded so a failing worker module can never break router import.
try:
    from tools.workspace.worker_manager import get_manager as _get_worker_manager
except Exception:  # pragma: no cover - defensive
    _get_worker_manager = None

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_RESOURCE_CATALOG_PATH = _PROJECT_ROOT / "agent" / "config" / "resource_catalog.json"

# ── Router ───────────────────────────────────────────────────────────────────

router = APIRouter(prefix="/api/workspace")

# ── POST /api/workspace/resolve ─────────────────────────────────────────────────


class ResolvePathBody(BaseModel):
    path: str


# ── Path confinement helpers (mirror of web_ui/backend/server.py) ───────────────────────────────────────────────────────────────────
# The vault trust anchor is resolved through the canonical
# ``thoughtmachine.vault.vault_root`` (imported at module top); the former
# local ``_vault_root_path`` helper has been removed.


def _path_is_within(path: str, prefix: str) -> bool:
    """Return True if *path* equals *prefix* or is nested under it."""
    norm = os.path.normpath(path)
    base = os.path.normpath(prefix)
    return norm == base or norm.startswith(base + os.sep)


def _confine_to_home(path: str) -> str:
    """Resolve *path* to an absolute path outside the vault root.

    TRUST ANCHOR: ``~/.thoughtmachine`` is the trust anchor for this server —
    it holds the workspace registry, credentials, configuration and session
    state.  User-reachable endpoints (browse, create, workspace registration)
    must never resolve into it: a workspace rooted there would hand the agent
    the trust anchor and everything inside it.  Paths OUTSIDE $HOME are fine
    (e.g. ``D:\\Coding`` on Windows) — the legacy $HOME-only confinement
    blocked legitimate workspaces on other drives.

    Raises ``ValueError`` when the resolved path is not absolute (including
    drive-relative forms such as ``C:``) or resolves inside the vault root.
    The function name is retained for backwards compatibility (tests patch it
    by name); the $HOME-only confinement has been removed.
    """
    resolved = os.path.realpath(os.path.abspath(os.path.expanduser(path)))
    if not os.path.isabs(resolved):
        raise ValueError(
            f"Path '{path}' resolves to '{resolved}', which is not an "
            f"absolute path"
        )
    vault = os.path.realpath(str(vault_root()))
    if _path_is_within(resolved, vault):
        raise ValueError(
            f"Path '{path}' resolves into the protected vault directory '{vault}'"
        )
    return resolved


@router.post("/resolve")
async def resolve_workspace_path(
    request: Request, body: ResolvePathBody
) -> Dict[str, Any]:
    """Resolve a filesystem path to a workspace ID.

    If the path is already registered, returns the existing workspace ID.
    Otherwise, registers it as a new workspace and returns the new ID.

    TRUST ANCHOR: ``~/.thoughtmachine`` is the trust anchor for this server.
    New registrations may be any ABSOLUTE path that does not resolve into
    ``~/.thoughtmachine`` (workspaces on other drives, e.g. ``D:\\Coding``
    on Windows, are legitimate); vault paths are rejected with HTTP 403
    Forbidden, and a non-existent path with HTTP 400. Already-registered
    paths are returned as-is — their entries were written only by trusted
    code (bootstrap, server startup, or this same confined endpoint), so they
    are trusted.
    """
    try:
        if not body.path or not body.path.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="path is required",
            )

        registry = WorkspaceRegistry.get_default()

        # Already registered → return the existing (trusted) entry untouched.
        existing = registry.resolve_by_root(body.path)
        if existing is not None:
            return {"workspace_id": existing.id, "root": existing.root_path}

        # New registration: must be absolute and outside the vault root.
        try:
            confined = _confine_to_home(body.path)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=str(exc),
            )
        if not os.path.isdir(confined):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Path '{confined}' is not an existing directory",
            )

        entry = registry.register_by_root(confined)
        if entry:
            # Best-effort provisioning of the hidden git resource container.
            # NEVER fatal: a missing docker daemon or a failed provision must
            # not break the resolve endpoint.
            try:
                from infra.resource_container_manager import (
                    provision_workspace_resource,
                )

                provision_workspace_resource(entry.id, entry.root_path)
            except Exception as exc:
                logger.warning(
                    "resolve_workspace_path: resource provisioning failed for "
                    "workspace %s: %s",
                    entry.id,
                    exc,
                )
            return {"workspace_id": entry.id, "root": entry.root_path}
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to register workspace path",
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to resolve workspace path: {exc}",
        )


# ── GET /api/workspace/list ─────────────────────────────────────────────────────

@router.get("/list")
async def list_workspaces() -> List[Dict[str, Any]]:
    """List all registered workspaces."""
    try:
        registry = WorkspaceRegistry.get_default()
        entries = registry.list_workspaces()
        return [
            {
                "id": entry.id,
                "root": entry.root_path,
                "label": entry.label or entry.id,
            }
            for entry in entries
        ]
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to list workspaces: {exc}",
        )


# ── GET /api/workspace/templates ────────────────────────────────────────────────

@router.get("/templates")
async def get_worker_templates() -> List[Dict[str, Any]]:
    """Return validated worker templates as a JSON array.

    Reads from ``~/.thoughtmachine/worker_templates/`` first (the user's
    deployed templates, set up by ``bootstrap.py`` on first run).  Falls
    back to ``resources/worker_templates/`` in the repo if the user directory
    doesn't exist or contains no ``.json`` files — this ensures the endpoint
    works on a fresh install before the first bootstrap completes.

    Invalid or unparseable ``.json`` files are skipped with a warning log
    message; remaining valid templates are still returned.
    """
    # Resolve template directories
    user_dir = vault_root() / "worker_templates"
    repo_dir = (
        Path(__file__).resolve().parents[2]
        / "resources"
        / "worker_templates"
    )

    # Prefer deployed user templates; fall back to repo source templates
    if user_dir.is_dir() and list(user_dir.glob("*.json")):
        template_dir = user_dir
    else:
        template_dir = repo_dir

    results: List[Dict[str, Any]] = []

    if template_dir.is_dir():
        for json_file in sorted(template_dir.glob("*.json")):
            try:
                data = json.loads(json_file.read_text(encoding="utf-8"))
                wd = WorkerDefinition.model_validate(data)
                results.append(wd.model_dump())
            except Exception as exc:
                logger.warning(
                    "Skipping invalid template %s: %s",
                    json_file.name,
                    exc,
                )

    return results

# ── Pydantic models ──────────────────────────────────────────────────────────

class DomainAllowlistBody(BaseModel):
    domains: List[str]

# ── Helpers ──────────────────────────────────────────────────────────────────

def _atomic_write_json(data: Any, file_path: Path, retries: int = 3) -> None:
    """Atomically write *data* as JSON to *file_path*, with Windows-safe retries.

    Writes to a temporary file in the same directory, then replaces the
    destination via ``os.replace`` (falling back to ``shutil.move``).
    """
    for attempt in range(1, retries + 2):
        tmp = tempfile.NamedTemporaryFile(
            mode="w",
            delete=False,
            dir=str(file_path.parent),
            suffix=".tmp",
            prefix="workspace_",
            encoding="utf-8",
        )
        try:
            json.dump(data, tmp, indent=2, default=str)
            tmp.flush()
            tmp_path = tmp.name
        finally:
            tmp.close()

        try:
            os.replace(tmp_path, str(file_path))
            return  # success
        except OSError:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

            if attempt > retries:
                # Final fallback: try shutil.move (more resilient on Windows)
                try:
                    shutil.move(tmp_path, str(file_path))
                    return
                except OSError as exc:
                    raise exc

            time.sleep(0.2 * attempt)


def _read_worker_generation(worker_dir: Path) -> Optional[int]:
    """Read a worker's incarnation counter (``_generation``) off disk.

    The authority is the ``generation`` sidecar that ``WorkerThread`` writes
    when it allocates a generation; ``context.json`` carries the same value
    and is the fallback for directories written before that sidecar existed.
    Returns ``None`` when neither file holds a positive integer -- the caller
    then has no epoch to fence a command with.
    """
    try:
        value = int((worker_dir / "generation").read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        pass
    else:
        if value > 0:
            return value

    try:
        data = json.loads((worker_dir / "context.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None

    value = data.get("generation") if isinstance(data, dict) else None
    # ``True`` IS an ``int`` in Python and would otherwise read as epoch 1.
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


#: Command-file action -> the ``WorkerRuntimeHandle`` verb that carries it out.
#: The same four actions ``WorkerThread._poll_command`` obeys, with the same
#: meanings (``stop`` parks/revives, ``kill`` is the only terminating verb), so
#: a command routed through a handle and one polled off disk cannot disagree.
_RUNTIME_COMMAND_VERBS = {
    "stop": "stop",
    "kill": "kill",
    "pause": "pause",
    "resume": "resume",
}


def _dispatch_via_runtime(handle: Any, action: str) -> Any:
    """Deliver one command verb straight to a live runtime *handle*.

    Reached only when :func:`tools.workspace.worker_runtime.runtime_handle_for`
    found a handle for this worker.  Since S7a-3 that is the ordinary case for a
    worker spawned by this process (the spawn path registers its handle); it is
    still not the only one, so the caller keeps the ``command.json`` path below
    as its fallback.  With a handle the supervisor reaches the runtime
    in-process, so the direct call is the transport and no command file is
    written: one command, one transport.

    Returns the handle's own verdict (``True``/``False`` for the verbs that
    answer one -- in process mode these are ACKNOWLEDGED, waited on under
    ``ACK_TIMEOUT_SECONDS``), so the caller can report what actually happened
    instead of answering ``accepted`` on no evidence at all.

    An action with no handle equivalent raises :class:`ValueError` rather than
    being silently swallowed -- a verb this seam cannot honour has to be
    visible, and every current caller passes one of the four mapped verbs.
    """
    verb = _RUNTIME_COMMAND_VERBS.get(action)
    if verb is None:
        raise ValueError(
            f"no WorkerRuntimeHandle verb for worker command {action!r}; "
            f"mapped actions: {sorted(_RUNTIME_COMMAND_VERBS)}"
        )
    result = getattr(handle, verb)()
    logger.debug(
        "Worker command %r delivered to the runtime handle (%s -> %r)",
        action,
        verb,
        result,
    )
    return result


#: Worker statuses that mean the body is gone (or going) -- nothing can receive
#: a command written for it.  Consulted only when NO in-memory instance matched.
#: Deliberately NOT the same set as tools/workspace/worker_thread.py:110
#: ({"killed", "error", "completed"}): this one also calls "stopped"/"stopping"/
#: "failed" terminal, which is what the command-channel fan-out needs.
#: Reconciling the two would change terminal semantics -- out of scope here.
_TERMINAL_WORKER_STATUSES = frozenset({"killed", "stopped", "stopping", "failed"})


def _worker_status_is_terminal(worker_dir: Path) -> bool:
    """True when the worker's on-disk status says nothing is left to receive a command.

    Deliberately narrow and fail-open: a missing or unreadable ``status.json``
    answers ``False`` ("not known to be dead"), because the honest verb for an
    unknown worker is ``queued`` -- delivery to a process that may still be
    polling -- not ``no-live-instance``.  Only statuses that mean the body is
    gone or going qualify.
    """
    try:
        payload = json.loads((worker_dir / "status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(payload, dict):
        return False
    for key in ("runtime_status", "status"):
        value = payload.get(key)
        if isinstance(value, str) and value in _TERMINAL_WORKER_STATUSES:
            return True
    return False


def _write_worker_command(
    worker_dir: Path,
    action: str,
    *,
    session_id: Optional[str],
    worker_name: str,
    instance_id: int,
) -> str:
    """Write a fenced ``command.json`` into *worker_dir* and say HOW it was delivered.

    If the supervisor holds a live ``WorkerRuntimeHandle`` for this worker the
    command goes straight to it (:func:`_dispatch_via_runtime`) and nothing is
    written to disk.  Since S7a-3 that registry is populated by the spawn path,
    so a worker spawned by this process is normally reached in process -- and
    when the handle is absent, fenced or the dispatch itself fails, the command
    is written to ``command.json`` exactly as it was before the seam existed,
    which is what keeps a failed dispatch a degraded path and not a lost verb.

    The fence (session / worker name / instance / epoch) is what lets the
    polling worker reject a command addressed to a different incarnation --
    a stale command from a previous spawn, or one meant for another worker
    sharing the directory.  The epoch is the worker's own ``_generation`` as
    persisted in *worker_dir*; when it cannot be read (a directory laid down
    without a thread, e.g. a pre-seeded fixture) the command is written
    UNFENCED with a warning rather than dropped, so the caller's request is
    never silently ignored.

    Returns the DELIVERY token the caller reports to the operator:

    ``"runtime"``
        a live runtime handle took it and ACKNOWLEDGED (process mode waits for
        the ack), so the command reached a body.
    ``"runtime_refused"``
        the handle was reachable and declined (a stop is already in flight).
    ``"channel"``
        written to ``command.json`` for a worker polling it in another process.
    ``"channel_failed"``
        neither transport delivered: no handle, and the durable write failed.

    Only ``"runtime"`` is an acknowledgement; everything else is delivery
    without confirmation, which is why the routes must not report success for
    it.  Callers that ignore the token keep their old behaviour exactly.
    """
    handle = runtime_handle_for(session_id, worker_name, instance_id)
    if handle is not None:
        try:
            acknowledged = _dispatch_via_runtime(handle, action)
        except Exception:
            logger.warning(
                "Worker %s (instance %s, session %s): runtime dispatch of %s "
                "failed -- falling back to the fenced command channel",
                worker_name,
                instance_id,
                session_id,
                action,
                exc_info=True,
            )
        else:
            return "runtime" if acknowledged is not False else "runtime_refused"

    generation = _read_worker_generation(worker_dir)
    if generation is None:
        logger.warning(
            "Worker %s (instance %s, session %s): no generation on disk in %s "
            "-- writing an UNFENCED %s command, so it cannot be told apart "
            "from a stale one",
            worker_name,
            instance_id,
            session_id,
            worker_dir,
            action,
        )
        _atomic_write_json({"action": action}, worker_dir / COMMAND_FILENAME)
        return "channel"

    fence = CommandFence(
        session_id=session_id or "",
        worker_name=worker_name,
        instance_id=instance_id,
        epoch=generation,
    )
    if not write_command(worker_dir, action, fence):
        logger.warning(
            "Worker %s (instance %s, session %s): could not write the %s "
            "command to %s",
            worker_name,
            instance_id,
            session_id,
            action,
            worker_dir,
        )
        return "channel_failed"
    return "channel"


def _atomic_write_text(data: str, file_path: Path, retries: int = 3) -> None:
    """Atomically write a plain-text string to *file_path*, with Windows-safe retries.

    Same pattern as ``_atomic_write_json`` but writes raw text instead of JSON.
    """
    for attempt in range(1, retries + 2):
        tmp = tempfile.NamedTemporaryFile(
            mode="w",
            delete=False,
            dir=str(file_path.parent),
            suffix=".tmp",
            prefix="workspace_",
            encoding="utf-8",
        )
        try:
            tmp.write(data)
            tmp.flush()
            tmp_path = tmp.name
        finally:
            tmp.close()

        try:
            os.replace(tmp_path, str(file_path))
            return  # success
        except OSError:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

            if attempt > retries:
                try:
                    shutil.move(tmp_path, str(file_path))
                    return
                except OSError as exc:
                    raise exc

            time.sleep(0.2 * attempt)

def _load_session_permissions(
    session_id: str, workspace_id: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """Load a session's raw permission grants from the canonical sidecar (P1).

    Returns ``None`` when the grant store has no entry for the session.  The
    retired ``metadata.session_config`` / ``metadata.agent_config`` lookup
    loops are no longer consulted: ``read_session_permissions`` is the sole
    grants source.
    """
    try:
        return read_session_permissions(vault_root(), workspace_id, session_id)
    except Exception:
        return None

# ── GET /api/workspace/{ws_id}/dockerfile ────────────────────────────────────

@router.get("/{ws_id}/dockerfile", response_class=PlainTextResponse)
async def get_dockerfile(ws_id: str):
    """Return the workspace's Dockerfile as plain text."""
    ensure_workspace_dirs(ws_id)
    path = _workspace_dir(ws_id) / "Dockerfile"
    if not path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Dockerfile not found for workspace '{ws_id}'",
        )
    return PlainTextResponse(path.read_text(encoding="utf-8"))

# ── GET /api/workspace/{ws_id}/domain_allowlist ──────────────────────────────

@router.get("/{ws_id}/domain_allowlist")
async def get_domain_allowlist(ws_id: str):
    """Return the workspace's domain allowlist as a JSON array."""
    ensure_workspace_dirs(ws_id)
    path = _workspace_dir(ws_id) / "domain_allowlist.json"
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data
    except (json.JSONDecodeError, OSError):
        return []

# ── PUT /api/workspace/{ws_id}/domain_allowlist ──────────────────────────────

@router.put("/{ws_id}/domain_allowlist")
async def put_domain_allowlist(request: Request, ws_id: str, body: DomainAllowlistBody):
    """Atomically replace the workspace's domain allowlist."""
    ensure_workspace_dirs(ws_id)
    path = _workspace_dir(ws_id) / "domain_allowlist.json"
    _atomic_write_json(body.domains, path)
    return {"domains": body.domains}

# ── GET /api/workspace/{ws_id}/workers ───────────────────────────────────────


def _worker_instance_key(label: str):
    """Split a worker directory label into (base_name, instance_id).

    Instance dirs are named with ``instance_label``: the bare worker name for
    instance 1 and ``<name>#<N>`` for N>1.  A label whose final ``#`` suffix is
    an integer belongs to that instance; anything else is treated as its own
    base name at instance 1.
    """
    if "#" in label:
        base, _, suffix = label.rpartition("#")
        if suffix.isdigit():
            return base, int(suffix)
    return label, 1


def _query_default(value):
    """Normalize a FastAPI ``Query`` sentinel to its declared default.

    FastAPI substitutes ``Query(...)`` defaults for their value only while
    binding HTTP requests; direct calls (e.g. tests invoking the endpoint
    function) receive the ``Query`` object itself.  Treating that sentinel as
    ``None`` keeps both paths identical for these optional params.
    """
    from fastapi.params import Query as QueryParam

    return None if isinstance(value, QueryParam) else value


@router.get("/{ws_id}/workers")
async def get_workers(
    ws_id: str,
    name: Optional[str] = Query(None, description="Filter to a single worker by name"),
):
    """Return the worker config templates defined for this workspace.

    This endpoint is intentionally configuration-only: each entry is a raw
    template from ``workers.json`` (name, system_prompt, tool_classes, ...).
    Live runtime state is exposed separately via
    ``GET /api/workspace/{ws_id}/workers/active``, so the frontend can render
    template CRUD and runtime monitoring independently.
    """
    name = _query_default(name)
    ensure_workspace_dirs(ws_id)
    ws_dir = _workspace_dir(ws_id)

    # Load worker configurations from workers.json
    config_path = ws_dir / "workers.json"
    if config_path.exists():
        try:
            configs = json.loads(config_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            configs = []
    else:
        configs = []

    result: List[Dict[str, Any]] = []
    for cfg in configs:
        if isinstance(cfg, str):
            # Legacy shorthand: a bare name with no config fields.
            result.append({"name": cfg})
        elif isinstance(cfg, dict):
            result.append(cfg)

    if name is not None:
        match = [cfg for cfg in result if cfg.get("name") == name]
        if not match:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Worker '{name}' not found",
            )
        return match[0]

    return result


# ── GET /api/workspace/{ws_id}/workers/active ─────────────────────────────────


def _resolve_worker_manager():
    """Return the live WorkerManager singleton, or None if unavailable."""
    if _get_worker_manager is None:
        return None
    try:
        return _get_worker_manager()
    except Exception:
        return None


def _worker_elapsed_seconds(started_at: Optional[str]) -> Optional[float]:
    """Seconds since *started_at* (ISO-8601), rounded to 1 decimal place.

    Returns ``None`` when the timestamp is missing or unparseable, and never
    returns a negative value (a clock skew between the worker thread and this
    process is clamped to zero).
    """
    if not started_at:
        return None
    try:
        parsed = started_at.replace("Z", "+00:00")
        started = datetime.fromisoformat(parsed)
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        delta = (datetime.now(timezone.utc) - started).total_seconds()
        return round(max(0.0, delta), 1)
    except (ValueError, TypeError):
        return None


def _worker_queued_queries(thread) -> Dict[str, Any]:
    """Report the queries *thread* has accepted but not yet dequeued.

    The single source of truth is ``WorkerThread.pending_query_jobs()``, which
    returns a copy of the thread's in-memory deque of accepted job ids; entries
    leave that deque as the worker loop dequeues them, so the reported count is
    a live snapshot rather than a ledger.  Reading it is purely observational:
    no enqueue, resume, registry or audit side effects and no EventBus traffic.
    ``pending_query_jobs()`` copies the deque under the thread's
    ``_queued_lock``, a plain ``threading.Lock`` that no holder keeps across I/O
    or an LLM call, so this cannot stall the route.

    Deliberately defensive: duck-typed thread doubles without a callable
    ``pending_query_jobs``, a getter that raises, a non-sequence result, and
    inactive/stopped threads (whose queue is cleared when pending queries are
    rejected) all report an empty queue instead of failing the request.
    """
    getter = getattr(thread, "pending_query_jobs", None)
    if not callable(getter):
        # Genuinely no queue to read (duck-typed double, inactive entry):
        # reporting 0 is correct here, so this path stays silent.
        return {"queued_query_count": 0, "queued_query_ids": []}
    worker_name = getattr(thread, "worker_name", "") or ""
    try:
        job_ids = getter()
    except Exception:
        # The queue state is UNKNOWN but the response says 0 — never let that
        # silently read as an idle worker.
        logger.warning(
            "Worker %r: could not read its queued queries — "
            "pending_query_jobs() raised, so queued_query_count is reported "
            "as 0 and any queries it holds are not shown",
            worker_name,
            exc_info=True,
        )
        return {"queued_query_count": 0, "queued_query_ids": []}
    if not isinstance(job_ids, (list, tuple)):
        # Same unknown-state case, without an exception to attach.
        logger.warning(
            "Worker %r: could not read its queued queries — "
            "pending_query_jobs() returned %s instead of a list/tuple, so "
            "queued_query_count is reported as 0 and any queries it holds "
            "are not shown",
            worker_name,
            type(job_ids).__name__,
        )
        return {"queued_query_count": 0, "queued_query_ids": []}
    ids = [str(job_id) for job_id in job_ids]
    return {"queued_query_count": len(ids), "queued_query_ids": ids}


def _worker_current_query_id(thread) -> Optional[str]:
    """The job id *thread* is running RIGHT NOW, or ``None`` when it is idle.

    ``WorkerThread._current_query_id`` is set when the worker loop picks a
    query up and reset to ``None`` when it drains, so it is exactly "the
    in-flight job".  It is read defensively (getattr) because duck-typed
    doubles have no such attribute, and an empty/absent value reports ``None``
    -- never ``""``, which would read as a job id that exists.
    """
    job_id = getattr(thread, "_current_query_id", None)
    return str(job_id) if job_id else None


def _worker_active_entry(thread) -> Dict[str, Any]:
    """Map a live WorkerThread to its compact runtime handle.

    Carries the instance identity (``name``/``worker_name``, ``instance_id``),
    its owning session, runtime status and heartbeat freshness.  ``elapsed``
    is seconds since start (None when the start timestamp is missing);
    ``container_id`` is the thread's provisioned container when attributable
    (None otherwise).  ``queued_query_count``/``queued_query_ids`` expose the
    queries the thread has accepted but not yet dequeued (see
    ``_worker_queued_queries``); ``worker_name``/``instance_id``/``status``/
    ``elapsed`` are kept for backward compatibility with existing consumers.
    """
    return {
        "worker_name": getattr(thread, "worker_name", ""),
        "instance_id": getattr(thread, "instance_id", 1),
        "status": getattr(thread, "status", "unknown"),
        "elapsed": _worker_elapsed_seconds(getattr(thread, "started_at", None)),
        "name": getattr(thread, "worker_name", ""),
        "session_id": getattr(thread, "session_id", "") or "",
        "last_heartbeat": getattr(thread, "last_heartbeat", None),
        "container_id": getattr(thread, "container_id", None),
        "current_query_id": _worker_current_query_id(thread),
        **_worker_queued_queries(thread),
    }


def _collect_active_workers(ws_id: str) -> List[Dict[str, Any]]:
    """Collect live worker threads belonging to *ws_id*.

    Resolution order:
      1. Sessions registered for this workspace (``SessionRegistry``); worker
         threads are looked up per session via the WorkerManager.
      2. Fallback when no open session maps to the workspace: scan the entire
         worker registry and keep only threads attributable to this workspace.
         Threads with no session id, or whose session maps to a different
         workspace, are not listed here. See design/unattributed-worker-surface
         for where unattributed workers should surface.
    """
    manager = _resolve_worker_manager()
    if manager is None:
        return []

    entries: List[Dict[str, Any]] = []
    seen = set()

    session_ids: List[str] = []
    try:
        from session.session_registry import SessionRegistry

        sessions = SessionRegistry.get_default().get_all()
        if isinstance(sessions, dict):
            for s in sessions.values():
                if not isinstance(s, dict):
                    continue
                if s.get("workspace_id") == ws_id and s.get("is_open"):
                    sid = str(s.get("session_id") or "")
                    if sid:
                        session_ids.append(sid)
    except Exception:
        session_ids = []

    def _append(thread) -> None:
        key = (
            getattr(thread, "session_id", "") or "",
            getattr(thread, "worker_name", "") or "",
            getattr(thread, "instance_id", 1),
        )
        if key in seen:
            return
        seen.add(key)
        entries.append(_worker_active_entry(thread))

    if session_ids:
        for sid in session_ids:
            try:
                threads = manager.list_workers(sid) or []
            except Exception:
                threads = []
            for thread in threads:
                _append(thread)
    else:
        # keep only threads attributable to this workspace. Empty-session and other-workspace threads are excluded; see design/unattributed-worker-surface.
        try:
            registry = getattr(manager, "_registry", None)
            all_workers = getattr(registry, "get_all_workers", lambda: {})() or {}
        except Exception:
            all_workers = {}
        for key, thread in all_workers.items():
            # S2: the key is a 3- or 4-tuple; ``key_parts()`` normalises the
            # arity in one place and the session is always the FIRST component.
            sid = key_parts(key)[0]
            try:
                from session.session_registry import SessionRegistry

                sessions = SessionRegistry.get_default().get_all()
                owner_ws = None
                if isinstance(sessions, dict):
                    s = sessions.get(str(sid))
                    if isinstance(s, dict):
                        owner_ws = s.get("workspace_id")
                if not sid or owner_ws != ws_id:
                    continue
            except Exception:
                pass
            _append(thread)

    entries.sort(key=lambda e: (e["worker_name"], e["instance_id"]))
    return entries


def _resolve_job_registry():
    """Return the module-level ``WorkerJobRegistry`` singleton, or None.

    Same shape as ``_resolve_worker_manager``: the registry is a best-effort
    singleton (``_get_worker_job_registry`` creates and subscribes it on first
    use), and a route read must degrade rather than 500.
    """
    try:
        from tools.workspace.job_registry import _get_worker_job_registry

        return _get_worker_job_registry()
    except Exception:
        logger.warning(
            "workers/active: could not resolve the WorkerJobRegistry — the "
            "completions block reports null (never 0) for its numbers",
            exc_info=True,
        )
        return None


#: Name of the unread counter.  ``WorkerJobRegistry.completions_unread`` counts
#: completions recorded by the WHOLE process, not by the requesting session, so
#: the field says so; a session-scoped ``unread`` is deliberately NOT emitted
#: (the registry exposes no such read, and re-deriving one here would invent a
#: counter).
COMPLETIONS_UNREAD_FIELD = "unread_all_sessions"


def _workers_completions_block(session_id: Optional[str]) -> Dict[str, Any]:
    """The completion watermark the agent's own notice reads, read-only.

    Every number is a call to a ``WorkerJobRegistry`` public read method --
    ``completion_seq()`` (head sequence, a WATERMARK and not a count: two
    readers paging from the same cursor agree), ``completions_unread()`` and
    ``completions_dropped()``.  Nothing here increments, resets or caches
    anything, and no cursor is stored: the block is a pure snapshot.

    Failure is reported as ``None`` per number, independently: a number the
    registry cannot answer is UNKNOWN, and 0 would read as "nothing pending",
    a false assurance.
    """
    block: Dict[str, Any] = {
        "seq": None,
        COMPLETIONS_UNREAD_FIELD: None,
        "dropped": None,
    }
    registry = _resolve_job_registry()
    if registry is None:
        return block
    for key, reader in (
        ("seq", "completion_seq"),
        (COMPLETIONS_UNREAD_FIELD, "completions_unread"),
        ("dropped", "completions_dropped"),
    ):
        try:
            block[key] = getattr(registry, reader)()
        except Exception:
            logger.warning(
                "workers/active: WorkerJobRegistry.%s() raised — %r is "
                "reported as null (unknown), not 0",
                reader,
                key,
                exc_info=True,
            )
    return block


def _completions_requested(value) -> bool:
    """Interpret the ``include_completions`` query param (None/absent -> False)."""
    value = _query_default(value)
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


@router.get("/{ws_id}/workers/active")
async def get_active_workers(
    ws_id: str,
    session_id: Optional[str] = Query(None, description="Filter to a single session id"),
    include_completions: Optional[bool] = Query(
        None,
        description=(
            "Wrap the handles in {workers, count, completions} and add the "
            "registry's completion watermark; without it the response stays "
            "the bare JSON array existing consumers read"
        ),
    ),
) -> Union[List[Dict[str, Any]], Dict[str, Any]]:
    """Return live worker threads for the workspace (runtime handles only).

    Each handle carries ``{worker_name, instance_id, status, elapsed, name,
    session_id, last_heartbeat, container_id, current_query_id,
    queued_query_count, queued_query_ids}`` where ``elapsed`` is the seconds
    since the thread started (None when the start timestamp is missing),
    ``last_heartbeat`` is the thread's last heartbeat ISO timestamp (None when
    the thread has not heartbeated yet), ``container_id`` is the thread's
    provisioned container (None when not attributable) and
    ``current_query_id`` is the id of the query the thread is executing right
    now (None when idle, and never an empty string).
    ``queued_query_count``/``queued_query_ids`` report the queries the thread
    has accepted but not yet picked up, with the ids in FIFO order (both empty
    when nothing is pending or the thread cannot report a queue).  The optional
    ``?session_id=`` query param narrows the result to the threads of a single
    session.  Template definitions are served by
    ``GET /api/workspace/{ws_id}/workers`` instead.

    The response is the bare JSON array of handles by default, so existing
    consumers are untouched.  With ``?include_completions=true`` it becomes
    ``{workers, count, completions}``, where ``completions`` reports the job
    registry's completion watermark (``seq``, ``unread_all_sessions``,
    ``dropped``) so a polling client can tell what it has already seen.
    Unread is a process-wide counter in the registry (there is no per-session
    counterpart), hence the explicit ``_all_sessions`` name; every value is
    None when the registry is unavailable.
    """
    session_id = _query_default(session_id)
    entries = _collect_active_workers(ws_id)
    if session_id is not None:
        entries = [e for e in entries if e.get("session_id") == session_id]
    if not _completions_requested(include_completions):
        # Unchanged default shape: a bare array. Every existing consumer
        # (WorkerManagementPanel, SessionSidebar) and every existing test reads
        # exactly this, so the new fields arrive additively.
        return entries
    return {
        "workers": entries,
        "count": len(entries),
        "completions": _workers_completions_block(session_id),
    }


# ── GET /api/workspace/{ws_id}/workers/completions ────────────────────────────
#
# Read-only cursor read over the job registry's completion log: the browser
# counterpart of the agent's own ``drain_completion_notices()`` ->
# ``completions_since(seq, session_id=...)`` path, using that same primitive
# rather than an approximation of it.  No counter, no cache, no server-side
# cursor: the client sends the cursor it stored and gets a snapshot back.
#
# Registered BEFORE the ``/{ws_id}/workers/{name}`` routes, for the same reason
# the blueprints section below is: a literal path segment must win over the
# ``{name}`` path parameter.

#: The keys a completion record is projected to, in the order the registry's
#: ``_record_completion_locked`` writes them.  This is a projection only --
#: every value is the record's own.
_COMPLETION_FIELDS = (
    "seq",
    "job_id",
    "worker_name",
    "instance_id",
    "session_id",
    "status",
    "completed_at",
)


def _completion_entry(entry) -> Dict[str, Any]:
    """Project one registry completion record to its wire form.

    ``_COMPLETION_FIELDS`` are read off the record itself (the registry writes
    all of them into the log).  A field the record genuinely does not carry is
    OMITTED for that record instead of being emitted as a fabricated ``None``:
    an absent key says "the registry did not say", a ``None`` would say "the
    registry said null", and those are different facts.

    A record that is not a mapping cannot be projected without inventing its
    contents, so it raises and the caller reports the whole read as unknown.
    """
    if not isinstance(entry, dict):
        raise TypeError(
            f"completion record is {type(entry).__name__}, not a mapping"
        )
    return {key: entry[key] for key in _COMPLETION_FIELDS if key in entry}


@router.get("/{ws_id}/workers/completions")
async def get_worker_completions(
    ws_id: str,
    since: int = Query(
        0,
        description=(
            "Cursor: return completion records whose sequence number is "
            "greater than this value (default 0 = the whole retained log)"
        ),
    ),
    session_id: Optional[str] = Query(
        None, description="Scope the read to a single session id"
    ),
) -> Dict[str, Any]:
    """Return the worker completions recorded after the ``since`` cursor.

    ``seq`` is the registry's completion watermark read AFTER the records, so a
    client stores it as its next cursor; ``dropped`` counts records evicted
    from the bounded log, so a gap in the sequence numbers is attributable to
    a declared eviction instead of looking like a lost write.  ``session_id``
    echoes the scope actually served -- null means process-wide, and a client
    must be able to see that rather than assume its own session was applied.
    ``completions`` is the records in the registry's own order (seq-ascending),
    each ``{seq, job_id, worker_name, instance_id, session_id, status,
    completed_at}``.

    The ``?session_id=`` param is passed straight to the registry and is NEVER
    defaulted to the requesting session: the registry already applies its own
    rule (my records plus unattributed ones), and a filter invented here would
    be a second, different policy.  Omitted means no filter at all.

    Honesty: when the registry is unavailable or raises, ``seq``, ``dropped``,
    ``count`` and ``completions`` are all null (never 0 and never ``[]`` --
    those read as "nothing pending", which is a false assurance) and the
    response is still 200, because a dashboard poll must not turn a broken
    registry into a 500.  ``since`` is rejected with 400 when negative rather
    than clamped: a clamp would answer a question the caller did not ask.

    Read-only: repeating the call with the same ``since`` returns the same
    records.  ``status`` is passed through verbatim, so the known flattening
    where ``killed`` and ``completed`` both surface as ``completed`` is
    visible here too and is deliberately NOT corrected at this layer.
    """
    since = _query_default(since)
    if since is None:
        since = 0
    session_id = _query_default(session_id)
    if since < 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"since must be >= 0 (got {since}); a negative cursor is "
                "rejected rather than clamped, because clamping would answer "
                "a different question than the one asked"
            ),
        )

    unknown = {
        "seq": None,
        "dropped": None,
        "session_id": session_id,
        "count": None,
        "completions": None,
    }
    registry = _resolve_job_registry()
    if registry is None:
        return unknown
    try:
        # Read order matters: the records first, then the watermark, so a
        # completion recorded in between is re-offered under the new cursor
        # instead of being skipped by it.
        completions = [
            _completion_entry(entry)
            for entry in registry.completions_since(since, session_id=session_id)
        ]
        seq = registry.completion_seq()
        dropped = registry.completions_dropped()
    except Exception:
        logger.warning(
            "workers/completions: the WorkerJobRegistry could not answer "
            "since=%r session_id=%r -- seq/dropped/count/completions are "
            "reported as null (unknown), not 0",
            since,
            session_id,
            exc_info=True,
        )
        return unknown
    return {
        "seq": seq,
        "dropped": dropped,
        "session_id": session_id,
        "count": len(completions),
        "completions": completions,
    }


# ── Worker blueprints /api/workspace/{ws_id}/workers/blueprints ───────────────
#
# Blueprint endpoints expose the workspace's worker definitions as validated,
# fully-normalised ``WorkerDefinition`` payloads and support in-place field
# edits.  They are registered BEFORE the ``/{ws_id}/workers/{name}``
# PUT/DELETE routes so the literal ``blueprints`` path segment wins over the
# ``{name}`` path parameter.


def _load_worker_blueprints(ws_id: str, *, required: bool = True) -> List[Any]:
    """Read the raw ``workers.json`` list for *ws_id*.

    When *required* is True (the default) an absent file raises 404.  When it
    is False an absent file yields an empty list instead, so read/projection
    callers can fall back to template workers without synthesising the file.
    Raises 422 when the file is unreadable or not a JSON array.
    """
    path = _workspace_dir(ws_id) / "workers.json"
    if not path.exists():
        if not required:
            return []
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Workers file not found",
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid workers.json: {exc}",
        )
    if not isinstance(data, list):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="workers.json is not a JSON array",
        )
    return data


def _blueprint_name(entry: Any) -> Optional[str]:
    """Return the worker name of a raw ``workers.json`` entry (else None)."""
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        name = entry.get("name")
        return name if isinstance(name, str) else None
    return None


def _normalise_blueprint(entry: Any) -> Dict[str, Any]:
    """Validate a raw entry through ``WorkerDefinition`` and dump every field.

    Legacy string entries are treated as a bare worker name.  Invalid entries
    raise 422 (naming the offending worker when known).
    """
    candidate = {"name": entry} if isinstance(entry, str) else entry
    try:
        return WorkerDefinition.model_validate(candidate).model_dump()
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(f"Invalid worker blueprint '{_blueprint_name(entry)}': {exc}"),
        )


def _merged_worker_blueprints(ws_id: str) -> list:
    """Return *ws_id*'s ``workers.json`` entries plus projected templates.

    Reuses ``Worker._merge_template_workers`` — the exact merge the worker-spawn
    path applies — so the blueprint routes and the runtime agree on the
    effective worker set.  The import is lazy (function body) so importing the
    web backend never pays the worker module's import cost.
    """
    from tools.workspace.worker_thread import Worker

    raw = _load_worker_blueprints(ws_id, required=False)

    return Worker._merge_template_workers(raw, include_bundled=False)


@router.get("/{ws_id}/workers/blueprints")
async def list_worker_blueprints(ws_id: str) -> List[Dict[str, Any]]:
    """Return the workspace's worker blueprints as normalised definitions."""
    raw = _merged_worker_blueprints(ws_id)
    return [_normalise_blueprint(entry) for entry in raw]


@router.get("/{ws_id}/workers/blueprints/{name}")
async def get_worker_blueprint(ws_id: str, name: str) -> Dict[str, Any]:
    """Return a single normalised worker blueprint by name (404 when absent)."""
    raw = _merged_worker_blueprints(ws_id)
    for entry in raw:
        if _blueprint_name(entry) == name:
            return _normalise_blueprint(entry)
    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"Worker '{name}' not found",
    )


@router.patch("/{ws_id}/workers/blueprints/{name}")
async def patch_worker_blueprint(
    ws_id: str, name: str, request: Request
) -> Dict[str, Any]:
    """Apply a partial update to a worker blueprint in place.

    Only the fields present in the request body are changed; the merged result
    is validated against ``WorkerDefinition`` and ``workers.json`` is rewritten
    atomically.  Every other entry is preserved verbatim and the file is never
    created when it is missing.
    """
    try:
        body = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Invalid JSON: {exc}")
    if not isinstance(body, dict):
        raise HTTPException(
            status_code=422,
            detail="Request body must be a JSON object",
        )

    raw = _load_worker_blueprints(ws_id, required=False)
    index = next(
        (i for i, entry in enumerate(raw) if _blueprint_name(entry) == name),
        None,
    )
    if index is None:
        # Not in workers.json — a same-named template may be projected in.
        # Materialise it by appending the template entry, then patch that entry.
        template = next(
            (
                entry
                for entry in _merged_worker_blueprints(ws_id)
                if _blueprint_name(entry) == name
            ),
            None,
        )
        if template is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Worker '{name}' not found",
            )
        raw.append(template)
        index = len(raw) - 1

    existing = raw[index]
    merged = dict(existing) if isinstance(existing, dict) else {"name": existing}
    merged.update(body)
    try:
        updated = WorkerDefinition.model_validate(merged)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    raw[index] = updated.model_dump()
    path = _workspace_dir(ws_id) / "workers.json"
    if not path.parent.exists():
        ensure_workspace_dirs(ws_id)
    _atomic_write_json(raw, path)
    return updated.model_dump()


# ── POST /api/workspace/{ws_id}/workers ───────────────────────────────────────

@router.post("/{ws_id}/workers", status_code=status.HTTP_201_CREATED)
async def create_worker(ws_id: str, request: Request):
    """Create a new worker definition in the workspace.

    Validates the request body against ``WorkerDefinition``, checks for
    duplicate names, and appends to ``workers.json`` atomically.
    """
    # 1. Parse and validate request body
    try:
        body = await request.json()
    except Exception as e:
        raise HTTPException(status_code=422, detail=f"Invalid JSON: {e}")
    # 2. Validate with Pydantic
    try:
        worker = WorkerDefinition.model_validate(body)
    except Exception as e:
        raise HTTPException(status_code=422, detail=str(e))
    # 2. Load existing workers.json
    ensure_workspace_dirs(ws_id)
    path = _workspace_dir(ws_id) / "workers.json"
    existing = []
    if path.exists():
        existing = json.loads(path.read_text())
    # 3. Duplicate check
    if any(w["name"] == worker.name for w in existing):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Worker '{worker.name}' already exists",
        )
    # 4. Append & write
    existing.append(worker.model_dump())
    _atomic_write_json(existing, path)
    return JSONResponse(status_code=status.HTTP_201_CREATED, content=worker.model_dump())

# ── PUT /api/workspace/{ws_id}/workers/{name} ──────────────────────────────

@router.put("/{ws_id}/workers/{name}")
async def update_worker(ws_id: str, name: str, request: Request):
    """Update an existing worker definition by name.

    Validates the request body, finds the matching worker, replaces it
    in ``workers.json`` atomically, and returns the updated definition.
    """
    # 1. Parse and validate request body
    try:
        body = await request.json()
    except Exception as e:
        raise HTTPException(status_code=422, detail=f"Invalid JSON: {e}")
    # 2. Validate
    try:
        updated_worker = WorkerDefinition.model_validate(body)
    except Exception as e:
        raise HTTPException(status_code=422, detail=str(e))
    # 2. Load existing
    ws_dir = _workspace_dir(ws_id)
    path = ws_dir / "workers.json"
    if not path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Workers file not found",
        )
    existing = json.loads(path.read_text())
    # 3. Find index
    index = next((i for i, w in enumerate(existing) if w["name"] == name), None)
    if index is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Worker '{name}' not found",
        )
    # 4. Replace & write
    existing[index] = updated_worker.model_dump()
    _atomic_write_json(existing, path)
    return updated_worker.model_dump()

# ── DELETE /api/workspace/{ws_id}/workers/{name} ───────────────────────────

@router.delete("/{ws_id}/workers/{name}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_worker(request: Request, ws_id: str, name: str):
    """Delete a worker definition by name from ``workers.json``.

    Removes the matching worker and writes the remaining list atomically.
    Returns 204 with no content on success.
    """
    ws_dir = _workspace_dir(ws_id)
    path = ws_dir / "workers.json"
    if not path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Workers file not found",
        )
    existing = json.loads(path.read_text())
    filtered = [w for w in existing if w["name"] != name]
    if len(filtered) == len(existing):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Worker '{name}' not found",
        )
    _atomic_write_json(filtered, path)
    return Response(status_code=status.HTTP_204_NO_CONTENT)

# ── PUT /api/workspace/{ws_id}/dockerfile ──────────────────────────────────

@router.put("/{ws_id}/dockerfile")
async def put_dockerfile(ws_id: str, request: Request):
    """Atomically replace the workspace's ``Dockerfile`` with raw text.

    Reads the request body as UTF-8 text and writes it to the workspace's
    ``Dockerfile`` using the same atomic-write pattern as other endpoints.
    """
    body = await request.body()
    text = body.decode("utf-8")
    ensure_workspace_dirs(ws_id)
    path = _workspace_dir(ws_id) / "Dockerfile"
    _atomic_write_text(text, path)
    return {"status": "ok", "workspace_id": ws_id}

# ── GET /api/workspace/{ws_id}/mcp_servers ───────────────────────────────────

@router.get("/{ws_id}/mcp_servers")
async def get_mcp_servers(ws_id: str):
    """Return the workspace's MCP server configurations as a JSON array."""
    ensure_workspace_dirs(ws_id)
    path = _workspace_dir(ws_id) / "mcp_servers.json"
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data
    except (json.JSONDecodeError, OSError):
        return []

# ── GET /api/workspace/{ws_id}/effective_permissions ─────────────────────────

@router.get("/{ws_id}/effective_permissions")
async def get_effective_permissions(
    ws_id: str,
    session_id: Optional[str] = Query(None, description="Active session ID for permission context"),
):
    """Return the effective (merged) permissions for this workspace.

    Merges the session-level permissions with workspace-level capabilities.
    If *session_id* is provided, session permissions are resolved from the
    session grants sidecar (``permission_store.read_session_permissions``) --
    the sidecar is the SOLE grants source.  A missing or unreadable grants
    source fail-closes to the deny-all sentinel
    (``permission_store.read_grants_or_deny_all``); it never falls back to a
    saved session's embedded ``session_permissions`` metadata.  With no
    *session_id* there is no grants path to read, so a read-only, no-network
    default is assumed.

    ``effective_permissions`` is the gate's effective profile VERBATIM -- the
    entry-map form ``{resource: {entry: policy}}`` (escalatable resources:
    ``git``, ``filesystem``).  There is no second derivation of the payload in
    this route: what the gate enforces is what the response carries, and the
    same map is echoed as ``raw``.
    """
    ensure_workspace_dirs(ws_id)

    # ── Load workspace capabilities ──────────────────────────────────────
    # The capabilities reported here are the ones the gate actually enforces.
    # ``security.security_gate.get_workspace_capabilities`` is fail-closed: a
    # workspace with no (or an unreadable) capabilities.json resolves to the
    # deny-everything profile.  Re-deriving the value locally with a
    # ``WorkspaceCapabilities.default()`` fallback used to advertise
    # network/git/docker/write that the gate then refused, so the display
    # out-claimed the gate.  A missing gate is an error, never a permissive
    # stand-in.
    try:
        from security.security_gate import get_workspace_capabilities
    except ImportError:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "security gate unavailable: cannot resolve workspace "
                "capabilities (security.security_gate failed to import)"
            ),
        )

    caps = get_workspace_capabilities(ws_id)

    # ── Build SessionPermissions ─────────────────────────────────────────
    # Fail-closed: the shared helper returns the readable session grants or,
    # on any failure (unreadable/missing sidecar, wrong shape) the deny-all
    # sentinel -- never the permissive read-only default.  A call with no
    # session id has no grants path to read, so it returns the designed
    # default (D1=A).  "An unreadable grants path must not produce a
    # permissive value."
    from thoughtmachine.permission_store import (
        deny_all_grants,
        read_grants_or_deny_all,
    )
    from thoughtmachine.security import SessionPermissions

    raw_perms = read_grants_or_deny_all(session_id, ws_id)
    try:
        session_perms = SessionPermissions(**raw_perms)
    except Exception:
        # A malformed grants payload must DENY, not fall back to the
        # permissive default.  ``read_grants_or_deny_all(None, None)`` now
        # returns the designed default under D1=A, so use the sentinel
        # explicitly here instead.
        session_perms = SessionPermissions(**deny_all_grants())

    # ── Load the workspace permission ceiling. The ceiling is the explicitly
    # saved workspace permissions (config.json "permissions"). A workspace
    # with no saved permissions is bootstrapped by ensure_workspace_dirs(),
    # which seeds config.json with the safe-default permission map; so a fresh
    # workspace's ceiling is that safe-default map (session grants above it
    # are capped), rather than "no ceiling". The purpose-preset fallback is
    # intentionally NOT applied here (it remains /summary-only).
    try:
        raw_cfg = _load_workspace_config(ws_id)
        ceiling = raw_cfg.get("permissions") if isinstance(raw_cfg, dict) else None
    except Exception:
        ceiling = None
    if not isinstance(ceiling, dict):
        ceiling = {}

    # ── Merge via security gate (lazy import, with fallback) ──────────────
    try:
        from security.security_gate import get_effective_permissions as _gate_effective

        # Supplying both ids engages the gate's DISK branch: the vault grants
        # sidecar and the config.json ceiling become the authoritative sources,
        # and any unreadable/empty source fails CLOSED to the deny-all
        # sentinels (the supplied session_perms/ceiling are then ignored).
        # With no session_id there is no grants path to read, so the gate keeps
        # the legacy in-memory merge of session_perms against this ceiling.
        effective = _gate_effective(
            session_perms, caps, ceiling, session_id=session_id, workspace_id=ws_id
        )
    except ImportError:
        # No un-narrowed fallback: an approximate merge computed here would
        # report grants the gate never issued (it is the sole authority for
        # ``effective_permissions``).  An unavailable gate is an error.
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "security gate unavailable: cannot compute effective "
                "permissions (security.security_gate failed to import)"
            ),
        )
    # ── Ceiling provenance (additive; existing keys unchanged) ───────────
    # The gate records, on the returned dict, the workspace-ceiling bools it
    # actually enforced (BINARY: true = grain allowed, false = denied) and
    # flags any session grant a `false` ceiling denied (the "session exceeds
    # workspace ceiling" contradiction).
    # Exposed read-only so the GUI can warn inline; the gate's annotation
    # contract itself is unchanged.  A missing gate degrades to empty/neutral
    # values (never a silent fallback of the permissions themselves).
    try:
        from security.security_gate import ceiling_contradictions, ceiling_levels

        workspace_ceiling = ceiling_levels(effective)
        contradictions = ceiling_contradictions(effective)
    except ImportError:
        workspace_ceiling = {}
        contradictions = []

    # ── Serve the gate's profile VERBATIM (no second derivation) ──────────
    # ``effective_permissions`` IS the gate's entry-map profile
    # ``{resource: {entry: policy}}``: the served payload and the enforced
    # profile are one object, so the response can never report a permission
    # the runtime gate does not grant.  The ceiling provenance above reads the
    # gate's annotations off this same annotated dict.
    return {
        "workspace_id": ws_id,
        "effective_permissions": effective,
        "raw": effective,
        "workspace_ceiling": workspace_ceiling,
        "contradictions": contradictions,
    }

# ── GET /api/workspace/{ws_id}/workers/{name}/events ─────────────────────

# ── POST /api/workspace/{ws_id}/workers/stop_all ───────────────────────────


class StopAllWorkersBody(BaseModel):
    """Optional request body for ``POST .../workers/stop_all``.

    ``session_id`` restricts the stop to the workers of one session
    (``workers/<session_id>/...``).  An absent body (or ``session_id: null``)
    stops every worker instance in the workspace.
    """

    session_id: Optional[str] = None


def _stop_worker_instance(
    ws_dir: Path,
    name: str,
    instance_id: Optional[int] = None,
    session_id: Optional[str] = None,
    terminate: bool = False,
) -> Dict[str, Any]:
    """Stop (DETACH) — or with ``terminate``, KILL — one worker instance.

    Shared by the per-worker ``stop``/``kill`` routes and the ``stop_all``
    route so all of them use the exact same directory resolution and error
    handling:

    * resolve the worker directory from the same on-disk layout
      (``workers/<session_id>/<name>[/<name>#<N>]`` session-scoped or legacy
      ``workers/<name>``/``workers/<name>#<N>``),
    * write ``command.json`` with ``{"action": "stop"}`` (detach) or
      ``{"action": "kill"}`` (terminate) so the polling worker thread picks
      the signal up (within its poll interval),
    * fast-path the in-memory registry thread, optionally narrowed by
      ``session_id`` and ``instance_id``: ``thread.stop()`` (which detaches,
      PHASE 2.1a) or, when ``terminate`` is set, ``thread.kill()``.

    PHASE 2.1a: ``stop`` no longer terminates anything — it parks the worker
    (detached); termination is ``kill`` and only ``kill``.

    Returns the per-worker response dict used by both routes
    (``{"status": "ok", "name": name}``, plus ``instance_id`` /
    ``instance_label`` when ``instance_id`` is not None).
    """
    workers_dir = ws_dir / "workers"

    # Optional instance targeting: with instance_id, resolve the instance
    # directory "<name>" (instance 1) or "<name>#<N>" (N>1).  Without it,
    # keep the legacy by-name lookup (first matching directory).
    target_label = (
        _WorkerRegistry.instance_label(name, instance_id)
        if instance_id is not None else None
    )

    # ── Find the worker directory (session-scoped first, then legacy) ──
    worker_dir: Optional[Path] = None
    # The session the command is addressed to: ``session_id`` as passed, or the
    # session directory the worker directory was resolved under. The registry
    # fast-path narrows on THIS, not on the raw parameter — a signal addressed
    # to a resolved directory must not be delivered to another session's worker
    # of the same name. None (legacy ``workers/<name>``) matches every session
    # on purpose, mirroring the pause path.
    resolved_session_id: Optional[str] = session_id

    if workers_dir.is_dir():
        for subdir in workers_dir.iterdir():
            if not subdir.is_dir():
                continue
            # Check if this is a session directory (contains sub-worker dirs)
            first_child = next(subdir.iterdir(), None) if subdir.is_dir() else None
            if first_child is not None and first_child.is_dir():
                # An explicit session is a directory constraint, not a hint:
                # a session-scoped scan must never resolve another session's
                # same-named worker directory.
                if session_id is not None and subdir.name != session_id:
                    continue
                # Session-scoped: workers/<session_id>/<name>/ or <name#N>/
                candidate = subdir / (target_label if target_label is not None else name)
                if candidate.is_dir():
                    worker_dir = candidate
                    resolved_session_id = subdir.name
                    break
            else:
                # Legacy: workers/<name>/ or workers/<name#N>/
                if subdir.name == (target_label if target_label is not None else name):
                    worker_dir = subdir
                    break

    if worker_dir is None or not worker_dir.is_dir():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"status": "not_found", "name": name},
        )

    # Instance the resolved directory belongs to: the caller's when given,
    # else the one the label encodes (``<name>`` is instance 1).
    resolved_instance_id = (
        instance_id
        if instance_id is not None
        else _worker_instance_key(worker_dir.name)[1]
    )

    # Write the command file — the worker thread polls for this.
    # PHASE 2.1a: "stop" only DETACHES the worker; "kill" terminates it.
    # The command carries an identity fence (session / worker name / instance
    # / epoch) so a worker that reuses this directory can reject a command
    # meant for a different incarnation.
    _write_worker_command(
        worker_dir,
        "kill" if terminate else "stop",
        session_id=resolved_session_id,
        worker_name=name,
        instance_id=resolved_instance_id,
    )

    # Fast-path: if the thread is in-memory (same process), signal directly.
    # Registry keys are tuples (session_id, worker_name[, instance_id]), so
    # iterate all entries matching the worker name — optionally narrowed to
    # the requested session and/or instance.
    matched: List[Any] = []
    with _registry_lock:
        for key, thread in list(_worker_registry.items()):
            # S2: split the key through ``worker_registry.key_parts()`` so the
            # 2-/3-tuple arity is normalised in one place instead of by hand.
            key_session_id, wname, key_instance_id, _key_workspace_id = key_parts(key)
            if wname != name:
                continue
            # ``resolved_session_id is not None`` keeps the legacy meaning: an
            # unaddressed call must not narrow, and an addressed one must never
            # match a key whose session component is None.
            if resolved_session_id is not None and key_session_id != resolved_session_id:
                continue
            if instance_id is not None and key_instance_id != instance_id:
                continue
            matched.append(thread)

    # Signal OUTSIDE the registry lock: ``stop()``/``kill()`` touch the worker's
    # status file, so holding the registry lock across them can self-block
    # against a status writer in this same process.
    for thread in matched:
        try:
            if terminate:
                thread.kill()
            else:
                thread.stop()
        except Exception:
            pass  # The file-based command will still work

    resp = {"status": "ok", "name": name}
    if target_label is not None:
        resp["instance_id"] = instance_id
        resp["instance_label"] = target_label
    return resp


def _enumerate_worker_instances(
    ws_dir: Path,
    session_id: Optional[str] = None,
) -> List[tuple]:
    """Enumerate ``(session_id, worker_name, instance_id)`` triples from the
    same on-disk layout the per-worker routes use.

    Session-scoped directories (``workers/<session_id>/<name>/`` or
    ``<name>#<N>/``) yield one entry per instance, carrying the session the
    directory sits under -- that is the session a command for it must be
    fenced with.  When ``session_id`` is given only that session's directory
    is considered.  Legacy directories (``workers/<name>/``,
    ``workers/<name>#<N>/``) yield ``session_id=None`` and are included only
    when no ``session_id`` filter is active.  Non-directory entries are
    skipped.
    """
    workers_dir = ws_dir / "workers"
    if not workers_dir.is_dir():
        return []
    targets: List[tuple] = []
    for subdir in workers_dir.iterdir():
        if not subdir.is_dir():
            continue
        first_child = next(subdir.iterdir(), None) if subdir.is_dir() else None
        if first_child is not None and first_child.is_dir():
            # Session-scoped: workers/<session_id>/<name>[/<name>#<N>]/
            if session_id is not None and subdir.name != session_id:
                continue
            for worker_subdir in subdir.iterdir():
                if not worker_subdir.is_dir():
                    continue
                name, instance_id = _worker_instance_key(worker_subdir.name)
                targets.append((subdir.name, name, instance_id))
        else:
            # Legacy: workers/<name>/ or workers/<name#N>/
            if session_id is not None:
                continue
            name, instance_id = _worker_instance_key(subdir.name)
            targets.append((None, name, instance_id))
    return targets


@router.post("/{ws_id}/workers/stop_all")
async def stop_all_workers(
    request: Request, ws_id: str, body: Optional[StopAllWorkersBody] = None
):
    """Detach every worker instance in the workspace.

    Enumerates instances from the same on-disk layout the per-worker ``stop``
    route uses (``workers/<session_id>/<name>[/<name>#<N>]`` and legacy
    ``workers/<name>``/``workers/<name>#<N>``) and stops each one through the
    shared per-worker helper: a file-based ``command.json`` signal plus the
    in-memory registry fast-path.  PHASE 2.1a: ``stop`` DETACHES — no
    ``Thread.kill``, the workers park and can be resumed; terminate with the
    per-worker ``kill`` route.  No job_registry or container changes.

    An optional JSON body ``{"session_id": "<id>"}`` restricts the stop to
    that session's workers; an absent or empty body stops all instances.
    If one worker fails, the remaining workers are still processed.

    Returns:
        200 with a JSON list of per-worker results::

            [{"worker_name": ..., "instance_id": ...,
              "status": "ok" | "not_found" | "error", "error": ...|None}, ...]
    """
    ensure_workspace_dirs(ws_id)
    ws_dir = _workspace_dir(ws_id)
    session_filter = body.session_id if body is not None else None
    targets = _enumerate_worker_instances(ws_dir, session_id=session_filter)
    results = []
    for target_session_id, name, instance_id in targets:
        try:
            resp = _stop_worker_instance(
                ws_dir, name, instance_id, session_id=target_session_id
            )
            results.append({
                "worker_name": name,
                "instance_id": resp.get("instance_id", instance_id),
                "status": resp.get("status", "ok"),
                "error": None,
            })
        except HTTPException as exc:
            results.append({
                "worker_name": name,
                "instance_id": instance_id,
                "status": "not_found",
                "error": exc.detail if isinstance(exc.detail, str) else json.dumps(exc.detail, default=str),
            })
        except Exception as exc:  # pragma: no cover - defensive
            results.append({
                "worker_name": name,
                "instance_id": instance_id,
                "status": "error",
                "error": str(exc),
            })
    return results


# ── POST /api/workspace/{ws_id}/workers/{name}/stop ────────────────────────

@router.post("/{ws_id}/workers/{name}/stop")
async def stop_worker(
    request: Request,
    ws_id: str,
    name: str,
    instance_id: Optional[int] = Query(
        None,
        description="Target a specific worker instance (default: legacy by-name behavior)",
    ),
):
    """Detach a running worker via a file-based command signal.

    PHASE 2.1a: ``stop`` means DETACH.  The worker is parked, not killed: its
    thread, containers and registry entry survive and it can be resumed later.
    Termination is the sibling ``kill`` route.

    Supports both directory layouts:
      - ``workers/<session_id>/<name>/`` (session-scoped)
      - ``workers/<name>/`` (legacy, no session)

    When ``instance_id`` is provided the command targets that specific
    instance: the directory is resolved as ``<name>`` (instance 1) or
    ``<name>#<N>`` (N>1) and only the matching in-memory thread is signalled.
    Without it, the legacy by-name behavior is kept (first matching directory,
    all matching threads).

    Writes ``{"action": "stop"}`` to the worker's ``command.json`` so that
    the worker thread (which polls for this file) picks it up within 2 seconds.
    Also attempts an in-memory detach as a fast path if the thread is in the
    registry.  Returns immediately — the worker will transition to
    ``detached`` asynchronously.

    Returns:
        200 with ``{"status": "ok", "name": name}`` on success.
        404 if the worker directory does not exist.
    """
    ensure_workspace_dirs(ws_id)
    ws_dir = _workspace_dir(ws_id)
    instance_id = _query_default(instance_id)
    return _stop_worker_instance(ws_dir, name, instance_id)

# ── POST /api/workspace/{ws_id}/workers/{name}/kill ─────────────────────

@router.post("/{ws_id}/workers/{name}/kill")
async def kill_worker(
    request: Request,
    ws_id: str,
    name: str,
    instance_id: Optional[int] = Query(
        None,
        description="Target a specific worker instance (default: legacy by-name behavior)",
    ),
):
    """Kill a running worker via a file-based command signal.

    PHASE 2.1a: ``kill`` is the ONLY terminating route — ``stop`` merely
    detaches.  The worker's run loop exits, its containers are reclaimed by
    the normal cleanup path and it is never revived.

    Supports both directory layouts:
      - ``workers/<session_id>/<name>/`` (session-scoped)
      - ``workers/<name>/`` (legacy, no session)

    When ``instance_id`` is provided the command targets that specific
    instance: the directory is resolved as ``<name>`` (instance 1) or
    ``<name>#<N>`` (N>1) and only the matching in-memory thread is signalled.
    Without it, the legacy by-name behavior is kept (first matching directory,
    all matching threads).

    Writes ``{"action": "kill"}`` to the worker's ``command.json`` so that
    the worker thread (which polls for this file) picks it up within 2 seconds.
    Also attempts an in-memory kill as a fast path if the thread is in the
    registry.  Returns immediately — the worker will transition to ``killed``
    asynchronously.

    Returns:
        200 with ``{"status": "ok", "name": name}`` on success.
        404 if the worker directory does not exist.
    """
    ensure_workspace_dirs(ws_id)
    ws_dir = _workspace_dir(ws_id)
    instance_id = _query_default(instance_id)
    return _stop_worker_instance(ws_dir, name, instance_id, terminate=True)


# ── POST /api/workspace/{ws_id}/workers/{name}/config ───────────────────────


class WorkerConfigUpdateBody(BaseModel):
    """Request body for ``POST .../workers/{name}/config``.

    ``config`` is an ``AgentConfig`` *patch* -- the same shape a worker is
    spawned with -- because that is what a ``config_update`` frame carries: a
    runtime merges it onto the config it was born with, so a caller that does
    not know every field cannot silently erase one.

    The worker PANEL is not an authority for every field this body accepts: it
    sends only what a ``WorkerDefinition`` carries (``system_prompt``,
    ``temperature``, ``max_turns``, ``provider``, ...).  ``model`` has no
    definition field at all, so it is set in the SESSION ``ConfigPanel`` and
    nowhere else; a worker inherits it at spawn.
    """

    config: Dict[str, Any] = {}
    persist: bool = False


def _worker_lookup_label(name: str, instance_id: Optional[int]) -> str:
    """The on-disk directory name a worker instance is written under."""
    return (
        _WorkerRegistry.instance_label(name, instance_id)
        if instance_id is not None
        else name
    )


def _worker_dir_holders(workers_dir: Path, lookup: str) -> List[Path]:
    """The session subdirs of *workers_dir* that actually hold *lookup*.

    Sorted by directory name so the candidate order is stable -- the same
    order ``_worker_dir_lookups`` reports.
    """
    if not workers_dir.is_dir():
        return []
    return sorted(
        (
            subdir
            for subdir in workers_dir.iterdir()
            if subdir.is_dir() and (subdir / lookup).is_dir()
        ),
        key=lambda path: path.name,
    )


def _resolve_worker_dir(
    ws_dir: Path,
    name: str,
    instance_id: Optional[int],
    session_id: Optional[str] = None,
) -> tuple:
    """Resolve ``(worker_dir, session_id)`` for one worker instance.

    Same layout and same precedence as ``_stop_worker_instance``: the
    session-scoped ``workers/<session_id>/<name>[#N]`` first, then the legacy
    ``workers/<name>[#N]`` (which yields ``session_id=None``, the key a legacy
    spawn registers its runtime handle under).  Returns ``(None, None)`` when
    nothing matches, so the caller can answer 404 exactly as ``stop`` does.

    ``session_id`` is an IDENTITY CLAIM, not a filter: when the caller names a
    session, only THAT session's directory (or the legacy by-name dir a
    sessionless spawn writes) may answer it -- another session's worker of the
    same name is never substituted.  When no session is named, the candidates
    are every ``workers/<subdir>/<lookup>``: exactly one is an answer, two or
    more is AMBIGUOUS and nothing is returned rather than guessing one.

    An empty-string ``session_id`` (``?session_id=``) is not a session name:
    it is normalized to ``None`` and behaves exactly as an absent one.
    """
    session_id = session_id or None
    lookup = _worker_lookup_label(name, instance_id)
    workers_dir = ws_dir / "workers"
    if not workers_dir.is_dir():
        return None, None
    if session_id is not None:
        candidate = workers_dir / session_id / lookup
        if candidate.is_dir():
            return candidate, session_id
    else:
        holders = _worker_dir_holders(workers_dir, lookup)
        if len(holders) == 1:
            return holders[0] / lookup, holders[0].name
        if len(holders) > 1:
            return None, None
    legacy = workers_dir / lookup
    if legacy.is_dir():
        return legacy, None
    return None, None


def _worker_dir_lookups(
    ws_dir: Path,
    name: str,
    instance_id: Optional[int],
    session_id: Optional[str] = None,
) -> List[str]:
    """The EXACT paths ``_resolve_worker_dir`` probes, in probe order.

    Reported in the 404 detail so a caller is told where the lookup went
    instead of having to guess the on-disk layout.  Every entry is a path the
    resolver really reads, so the list never claims a probe it never made:

    * a named session -> ``workers/<session_id>/<lookup>``, then the legacy
      ``workers/<lookup>``;
    * no session -> the holder candidates ``workers/<subdir>/<lookup>``
      (sorted) when any exist -- one holder is returned without probing the
      legacy dir, and two or more is AMBIGUOUS (``None``) with the legacy dir
      never reached, so it is NOT listed;
    * no session and NO holder -> the legacy ``workers/<lookup>`` alone.
    """
    session_id = session_id or None
    lookup = _worker_lookup_label(name, instance_id)
    workers_dir = ws_dir / "workers"
    if session_id is not None:
        return [
            str(workers_dir / session_id / lookup),
            str(workers_dir / lookup),
        ]
    holders = _worker_dir_holders(workers_dir, lookup)
    if holders:
        return [str(holder / lookup) for holder in holders]
    return [str(workers_dir / lookup)]


def _worker_not_found_detail(
    ws_id: str,
    ws_dir: Path,
    name: str,
    instance_id: Optional[int],
    session_id: Optional[str],
) -> Dict[str, Any]:
    """A 404 detail that says WHAT was looked for and WHERE.

    Keeps the historical ``status`` / ``name`` keys and adds the instance, the
    session that was asked for, every path searched and a human ``message`` so
    the caller (and the panel's modal) can show why, not just ``404``.
    """
    looked_in = _worker_dir_lookups(ws_dir, name, instance_id, session_id)
    target = f"worker '{name}'"
    if instance_id is not None:
        target = f"{target} instance {instance_id}"
    if session_id is not None:
        target = f"{target} of session '{session_id}'"
    return {
        "status": "not_found",
        "name": name,
        "instance_id": instance_id,
        "session_id": session_id,
        "looked_in": looked_in,
        "message": (
            f"No worker directory for {target} in workspace '{ws_id}': "
            f"looked in {len(looked_in)} location(s): {', '.join(looked_in)}"
        ),
    }


def _persist_config_patch(
    ws_id: str, name: str, config: Dict[str, Any], *, persist: bool
) -> Dict[str, Any]:
    """Write the definition-comparable part of a config *patch* to ``workers.json``.

    A config patch and a worker definition are not the same vocabulary: the
    definition carries only the fields ``DEFINITION_CONFIG_FIELD_MAP`` folds
    into a spawned agent (``system_prompt``, ``temperature``, ``max_turns``,
    ``provider``/``provider_type``, ...).  ``model``/``api_key`` have no
    definition field at all, so they CANNOT be persisted here -- they are
    session-owned -- and the report says so instead of implying a durability
    the store did not get.

    Returns the ``persist_report`` the push response carries:

    * ``persisted`` -- whether ``workers.json`` now holds the change;
    * ``persisted_fields`` -- the patch fields written (in the patch's own
      vocabulary, so ``persisted_fields`` + ``unpersisted_fields`` is exactly
      the set the caller sent);
    * ``unpersisted_fields`` -- patch fields this request did NOT write (all of
      them when *persist* is False, which is the truth of a live-only push);
    * ``durability`` -- ``persisted`` / ``partial`` / ``live_only``;
    * ``persist_error`` -- why nothing was written, when something went wrong.

    Never raises: a store that cannot take the change must not stop the live
    push, it must be reported.
    """
    from agent.core.agent import DEFINITION_CONFIG_FIELD_MAP

    patch_fields = dict(config or {})
    report: Dict[str, Any] = {
        "persisted": False,
        "persisted_fields": [],
        "unpersisted_fields": sorted(patch_fields),
        "durability": "live_only",
        "persist_error": None,
    }
    if not persist:
        return report

    definition_field_for = {
        config_field: definition_field
        for definition_field, config_field in DEFINITION_CONFIG_FIELD_MAP.items()
    }
    patch: Dict[str, Any] = {}
    written_config_fields: List[str] = []
    for config_field, value in patch_fields.items():
        definition_field = definition_field_for.get(config_field)
        if definition_field is None:
            continue
        patch[definition_field] = value
        written_config_fields.append(config_field)

    if not patch:
        # Nothing in this patch has a durable home.  Say that; do not rewrite
        # workers.json with no change and call it a persist.
        return report

    try:
        raw = _load_worker_blueprints(ws_id, required=False)
    except HTTPException as exc:
        report["persist_error"] = f"workers.json unreadable: {exc.detail}"[:200]
        return report

    index = next(
        (i for i, entry in enumerate(raw) if _blueprint_name(entry) == name), None
    )
    if index is None:
        report["persist_error"] = (
            f"worker '{name}' is not in workers.json, so there is no durable "
            "copy of it to edit; create it with POST "
            f"/workers first (persist=False, durability=live_only)"
        )
        return report

    existing = raw[index]
    merged = dict(existing) if isinstance(existing, dict) else {"name": existing}
    merged.update(patch)
    try:
        updated = WorkerDefinition.model_validate(merged)
    except Exception as exc:  # noqa: BLE001 - a rejected patch is reported
        report["persist_error"] = f"{type(exc).__name__}: {exc}"[:200]
        return report

    raw[index] = updated.model_dump()
    try:
        path = _workspace_dir(ws_id) / "workers.json"
        if not path.parent.exists():
            ensure_workspace_dirs(ws_id)
        _atomic_write_json(raw, path)
    except Exception as exc:  # noqa: BLE001 - a failed write is reported
        logger.warning(
            "Worker %s: could not persist the config patch", name, exc_info=True
        )
        report["persist_error"] = f"write failed: {type(exc).__name__}: {exc}"[:200]
        return report

    report["persisted"] = True
    report["persisted_fields"] = sorted(written_config_fields)
    report["unpersisted_fields"] = sorted(
        field for field in patch_fields if field not in written_config_fields
    )
    report["durability"] = (
        "partial" if report["unpersisted_fields"] else "persisted"
    )
    return report


@router.post("/{ws_id}/workers/{name}/config")
async def update_worker_config(
    request: Request,
    ws_id: str,
    name: str,
    body: WorkerConfigUpdateBody,
    session_id: Optional[str] = Query(
        None,
        description=(
            "Owning session of the worker instance (default: resolved by "
            "scanning every session dir, ambiguous when more than one holds "
            "the name)"
        ),
    ),
    instance_id: Optional[int] = Query(
        None,
        description="Target a specific worker instance (default: legacy by-name behavior)",
    ),
    persist: Optional[bool] = Query(
        None,
        description=(
            "Also write the definition-comparable part of the patch to "
            "workers.json (default: the body's ``persist`` flag, itself "
            "default False)"
        ),
    ),
):
    """Push a new agent config at a LIVE worker and report the runtime's verdict.

    W9: the answer is the runtime's ``config_ack`` -- ``ok`` plus ``tier`` --
    never an optimistic "applied".  ``tier: hot_swap`` means the running agent
    will take the change at its next turn boundary; ``tier:
    requires_respawn`` means it will not, and the caller has to respawn.  The
    route therefore does not pretend: ``applied_live`` is true only when the
    ack says ``ok`` **and** ``hot_swap``.

    No live runtime handle is a real answer, not an error to hide: a worker
    spawned by another process, or one with no handle registered, cannot be
    reached in-process, so the honest reply is ``409`` with a
    ``requires_respawn`` tier -- the same information a caller would get from a
    capability-gapped runtime.

    Durability is REPORTED, never assumed.  ``workers.json`` is what a respawn
    reads, so a push that only mutated memory silently reverted on the next
    respawn.  ``persist`` (query, else the body's ``persist`` flag) makes this
    call write the definition-comparable part of the patch BEFORE pushing it
    live -- store first, then runtime -- and every response carries the
    ``persist_report``: ``persisted``, ``persisted_fields``,
    ``unpersisted_fields``, ``durability`` (``persisted`` / ``partial`` /
    ``live_only``) and ``persist_error``.  A patch field with no definition
    counterpart (``model``, ``provider_type``, ``api_key``) cannot be stored
    here and is listed as unpersisted rather than implied to be durable.
    """
    ensure_workspace_dirs(ws_id)
    ws_dir = _workspace_dir(ws_id)
    instance_id = _query_default(instance_id)
    persist = _query_default(persist)
    requested_session_id = _query_default(session_id) or None

    worker_dir, resolved_session_id = _resolve_worker_dir(
        ws_dir, name, instance_id, session_id=requested_session_id
    )
    if worker_dir is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=_worker_not_found_detail(
                ws_id, ws_dir, name, instance_id, requested_session_id
            ),
        )

    resolved_instance_id = (
        instance_id
        if instance_id is not None
        else _worker_instance_key(worker_dir.name)[1]
    )
    config = dict(body.config or {})

    # Store first, then push: a respawn racing this call must find the new
    # definition, not the old one.  The report is merged into EVERY response
    # below, including the failures -- a persist that succeeded before a push
    # that did not is exactly the case a caller must not be left guessing about.
    should_persist = body.persist if persist is None else persist
    persist_report = _persist_config_patch(
        ws_id, name, config, persist=should_persist
    )

    handle = runtime_handle_for(resolved_session_id, name, resolved_instance_id)
    if handle is None:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "ok": False,
                "tier": "requires_respawn",
                "status": (
                    "no live runtime handle for this worker: the config cannot "
                    "be pushed in-process, so persist the definition and "
                    "respawn the worker"
                )[:200],
                "request_id": None,
                "applied_live": False,
                "name": name,
                "instance_id": resolved_instance_id,
                **persist_report,
            },
        )

    try:
        ack = handle.update_config(config)
    except StaleWorkerFence as exc:
        # A successor occupies the slot: pushing the config at it would be a
        # change nobody asked for, so the fence wins and the caller respawns.
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "ok": False,
                "tier": "requires_respawn",
                "status": str(exc)[:200],
                "request_id": None,
                "applied_live": False,
                "name": name,
                "instance_id": resolved_instance_id,
                **persist_report,
            },
        )
    except Exception as exc:  # noqa: BLE001 - answered, never a 500
        logger.warning(
            "Worker %s (instance %s): config update failed",
            name,
            resolved_instance_id,
            exc_info=True,
        )
        return JSONResponse(
            status_code=status.HTTP_502_BAD_GATEWAY,
            content={
                "ok": False,
                "tier": "requires_respawn",
                "status": f"{type(exc).__name__}: {exc}"[:200],
                "request_id": None,
                "applied_live": False,
                "name": name,
                "instance_id": resolved_instance_id,
                **persist_report,
            },
        )

    ok = bool(getattr(ack, "ok", False))
    tier = str(getattr(ack, "tier", "") or "requires_respawn")
    return {
        "ok": ok,
        "tier": tier,
        "status": str(getattr(ack, "status", ""))[:200],
        "request_id": getattr(ack, "request_id", None),
        "applied_live": bool(ok and tier == "hot_swap"),
        "name": name,
        "instance_id": resolved_instance_id,
        "session_id": resolved_session_id,
        **persist_report,
    }


# ── GET /api/workspace/{ws_id}/workers/{name}/config/effective ──────────────


def _key_hint(key: Any) -> str:
    """Mask a secret down to a tail hint, using the profile layer's rule.

    Deliberately identical to ``ProviderProfile.public_dict``: one masking rule
    for the whole system, so a hint shown by the worker panel and a hint shown
    by the provider panel cannot describe the same key differently.  The raw
    key never leaves this function.
    """
    text = key or ''
    if not text:
        return ''
    return '...' + text[-4:] if len(text) >= 8 else '...'


def _find_live_worker_thread(
    session_id: Optional[str], name: str, instance_id: Optional[int]
):
    """The live WorkerThread for one worker instance, or None.

    Looks the thread up by the identity a config push targets
    (``session_id``/``name``/``instance_id``), so the thread answered about is
    the thread a push would reach.  Falls back to a registry scan for workers
    registered without a manager.  Never raises: an unreachable thread is
    reported as None (the caller says "no live config"), not as a 500.
    """
    manager = _resolve_worker_manager()
    if manager is None:
        return None

    try:
        threads = manager.list_workers(session_id) or []
    except Exception:
        threads = []
    for thread in threads:
        if getattr(thread, "worker_name", None) != name:
            continue
        if getattr(thread, "instance_id", 1) != instance_id:
            continue
        return thread

    try:
        registry = getattr(manager, "_registry", None)
        all_workers = getattr(registry, "get_all_workers", lambda: {})() or {}
    except Exception:
        all_workers = {}
    for key, thread in all_workers.items():
        parts = key_parts(key)
        key_session, key_name, key_instance = parts[0], parts[1], parts[2]
        if key_session != (session_id or "") or key_name != name:
            continue
        if (key_instance if key_instance is not None else 1) != instance_id:
            continue
        return thread
    return None


def _definition_differences(left: Any, right: Any) -> List[str]:
    """Definition fields whose two copies differ (empty when incomparable).

    Compares only the fields the spawn fold actually carries
    (``DEFINITION_CONFIG_FIELD_MAP``) -- a difference in ``description`` is not
    a worker running stale behaviour.  Both sides must be dicts: the raw
    ``workers.json`` entry and the thread's in-memory ``definition`` are
    compared raw-to-raw, because normalising one side would fill defaults the
    other never had and invent divergence.
    """
    from agent.core.agent import DEFINITION_CONFIG_FIELD_MAP

    if not isinstance(left, dict) or not isinstance(right, dict):
        return []
    return [
        field_name
        for field_name in DEFINITION_CONFIG_FIELD_MAP
        if left.get(field_name) != right.get(field_name)
    ]


def _reasoning_effort_applicability(live_config: Any) -> Optional[Dict[str, Any]]:
    """Whether the live ``reasoning_effort`` can be sent to the live model.

    The question only has an answer under a live config: ``WorkerDefinition``
    carries the effort but not the model, so without a running agent there is
    no (effort, model) pair to judge.  ``None`` says exactly that, rather than
    inventing a model and answering about the wrong one.

    Never raises: an unplaceable vendor/model is a verdict, and a broken lookup
    must not turn a report route into a 500.
    """
    if live_config is None:
        return None
    try:
        from llm_providers.base import reasoning_effort_applicability

        return reasoning_effort_applicability(
            getattr(live_config, "reasoning_effort", None),
            getattr(live_config, "model", None),
            vendor=getattr(live_config, "vendor", None),
            provider_type=getattr(live_config, "provider_type", None),
        ).as_dict()
    except Exception as exc:  # noqa: BLE001 - report, never 500
        logger.warning(
            "Could not classify reasoning_effort applicability: %s",
            exc,
            exc_info=True,
        )
        return None


@router.get("/{ws_id}/workers/{name}/config/effective")
async def get_worker_effective_config(
    request: Request,
    ws_id: str,
    name: str,
    session_id: Optional[str] = Query(
        None,
        description=(
            "Require this owning session (404 when the worker resolves to "
            "another one)"
        ),
    ),
    instance_id: Optional[int] = Query(
        None,
        description="Target a specific worker instance (default: legacy by-name behavior)",
    ),
) -> Dict[str, Any]:
    """What a worker is ACTUALLY running, next to what is written down.

    Three sources are reported separately and never blended, because they
    diverge independently:

    * ``live`` -- the ``AgentConfig`` of the agent running right now (absent
      when no agent exists yet), redacted: ``api_key`` is ``exclude=True`` on
      the model and every remaining structure goes through
      ``agent.config.audit.redact_config``, so no key, token or password can
      leave through this route.  ``secret_fields`` is what replaces them.
    * ``persisted`` -- the ``workers.json`` entry a respawn would read
      (``persisted_source`` says whether it came from the file, a projected
      template, or not at all).
    * ``definition.in_memory`` -- the copy the live thread was BUILT from.
      ``definition.in_memory_agrees`` false is the stale-definition signal:
      the file was edited and this worker is still running the old one.

    ``fields`` puts the per-field verdict next to the tier
    ``config_field_tiers`` gives that field, so a divergence that only a
    respawn can fix is visible as such instead of looking like a live change
    the caller failed to apply.  ``agrees: null`` means the definition does not
    declare the field: nothing to agree with, not a divergence.
    """
    from agent.config.audit import redact_config
    from agent.core.agent import config_field_tiers, config_fields_agreement

    ensure_workspace_dirs(ws_id)
    ws_dir = _workspace_dir(ws_id)
    instance_id = _query_default(instance_id)
    requested_session_id = _query_default(session_id) or None

    worker_dir, resolved_session_id = _resolve_worker_dir(
        ws_dir, name, instance_id, session_id=requested_session_id
    )
    # Only a worker that ACTUALLY resolves to another session is a mismatch.
    # A legacy worker resolves to ``session_id=None``; a caller that names its
    # own session (the panel always does) must not 404 on a dir that exists.
    if worker_dir is None or (
        requested_session_id is not None
        and resolved_session_id is not None
        and requested_session_id != resolved_session_id
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=_worker_not_found_detail(
                ws_id, ws_dir, name, instance_id, requested_session_id
            ),
        )

    resolved_instance_id = (
        instance_id
        if instance_id is not None
        else _worker_instance_key(worker_dir.name)[1]
    )

    thread = _find_live_worker_thread(resolved_session_id, name, resolved_instance_id)
    live_config = getattr(getattr(thread, "_agent", None), "config", None)

    live_payload: Optional[Dict[str, Any]] = None
    live_error: Optional[str] = None
    if live_config is not None:
        try:
            dump = live_config.model_dump(mode="json", exclude={"stop_check"})
            live_payload = redact_config(dump)
        except Exception as exc:  # noqa: BLE001 - report, never 500
            logger.warning(
                "Worker %s (instance %s): could not serialise the live config",
                name,
                resolved_instance_id,
                exc_info=True,
            )
            live_error = f"{type(exc).__name__}: {exc}"[:200]

    raw_key = getattr(live_config, "api_key", "") if live_config is not None else ""

    # The persisted side: ``workers.json`` first (what an edit and a respawn
    # act on), then the template projection, then nothing.
    raw_definitions = _load_worker_blueprints(ws_id, required=False)
    raw_entry = next(
        (entry for entry in raw_definitions if _blueprint_name(entry) == name), None
    )
    persisted_source = "workers.json"
    if raw_entry is None:
        raw_entry = next(
            (
                entry
                for entry in _merged_worker_blueprints(ws_id)
                if _blueprint_name(entry) == name
            ),
            None,
        )
        persisted_source = "template" if raw_entry is not None else "absent"
    persisted = _normalise_blueprint(raw_entry) if raw_entry is not None else {}

    in_memory = getattr(thread, "definition", None)
    comparable_definition = persisted_source == "workers.json" and in_memory is not None
    stale_fields = (
        _definition_differences(raw_entry, in_memory) if comparable_definition else []
    )
    in_memory_agrees = (not stale_fields) if comparable_definition else None

    try:
        tiers = config_field_tiers()
    except Exception as exc:  # noqa: BLE001 - never a bare 500 with no detail
        logger.warning("Could not classify config fields: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"status": "error", "error": f"{type(exc).__name__}: {exc}"},
        )

    fields = config_fields_agreement(live_config, persisted)
    for config_field, info in fields.items():
        info["tier"] = tiers.get(config_field)

    # ``reasoning_effort`` is the one config field whose EFFECT depends on
    # another value (the model), so it carries one extra key: the verdict on
    # whether the effort is doing anything.  Inert-with-a-reason is the point --
    # a model that does not reason would otherwise accept the setting silently.
    if "reasoning_effort" in fields:
        fields["reasoning_effort"]["applicability"] = (
            _reasoning_effort_applicability(live_config)
        )

    return {
        "workspace_id": ws_id,
        "name": name,
        "instance_id": resolved_instance_id,
        "session_id": resolved_session_id,
        "live": live_payload,
        "live_available": live_config is not None,
        "live_error": live_error,
        "persisted": persisted,
        "persisted_source": persisted_source,
        "definition": {
            "in_memory": dict(in_memory) if isinstance(in_memory, dict) else None,
            "in_memory_agrees": in_memory_agrees,
            "stale_fields": stale_fields,
        },
        "fields": fields,
        "diverged_fields": sorted(
            field for field, info in fields.items() if info["agrees"] is False
        ),
        "matching_fields": sorted(
            field for field, info in fields.items() if info["agrees"] is True
        ),
        "undeclared_fields": sorted(
            field for field, info in fields.items() if info["agrees"] is None
        ),
        "secret_fields": {
            "api_key": {"key_set": bool(raw_key), "key_hint": _key_hint(raw_key)},
        },
    }


# ── GET /api/workspace/{ws_id}/config_tiers ─────────────────────────────────


@router.get("/{ws_id}/config_tiers")
async def get_config_tiers(request: Request, ws_id: str):
    """The config tier of every ``AgentConfig`` field, as the agent decides it.

    ``agent.core.agent.config_field_tiers`` derives each entry by asking
    ``config_requires_respawn`` -- the single authority ``Agent._can_hot_swap``
    also delegates to -- so a UI badge built from this map cannot drift from
    the verdict the running process acts on.  The field list is whatever
    ``AgentConfig`` declares; neither this route nor the caller hardcodes it.
    """
    from agent.core.agent import config_field_tiers
    from tools.workspace.worker_runtime_protocol import CONFIG_TIERS

    ensure_workspace_dirs(ws_id)
    try:
        tiers = config_field_tiers()
    except Exception as exc:  # noqa: BLE001 - never a bare 500 with no detail
        logger.warning("Could not classify config fields: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"status": "error", "error": f"{type(exc).__name__}: {exc}"},
        )
    return {
        "workspace_id": ws_id,
        "tiers": tiers,
        "tier_values": list(CONFIG_TIERS),
    }


# ── GET /api/workspace/{ws_id}/vendors ─────────────────────────────────────────


@router.get("/{ws_id}/vendors")
async def get_vendors(request: Request, ws_id: str):
    """Merged directory + catalogue vendor list for the picker.

    A directory row wins over a catalogue row carrying the same id.  This is
    read-only: ``ensure_workspace_dirs`` is deliberately not called, so listing
    vendors cannot create a workspace directory as a side effect.
    """
    from llm_providers.vendor_picker import as_row, vendors

    rows = [as_row(row) for row in vendors()]
    return {"workspace_id": ws_id, "vendors": rows, "count": len(rows)}

# ── Worker directory resolution for the pause / resume verbs ───────────────


def _resolve_worker_dir_for_verb(
    workers_dir: Path,
    *,
    name: str,
    target_label: Optional[str],
    session_id: Optional[str],
) -> Tuple[Path, Optional[str]]:
    """Resolve the ONE worker directory a pause or resume verb is addressed to.

    Both layouts are supported -- ``workers/<session_id>/<label>/`` and the
    legacy ``workers/<label>/`` -- but the SESSION is never guessed:

    * ``session_id`` given: only ``workers/<session_id>/<label>`` may be
      considered.  If that directory does not exist this raises 404 naming the
      session and the label, and it NEVER falls back to another session -- the
      bug this helper exists to close, where a Pause pressed in one session
      signalled a same-named worker owned by a different session.
    * ``session_id`` omitted: the legacy layouts resolve as they always have,
      EXCEPT that a label found in two or more session directories is refused
      with 409 listing those sessions.  Silently taking whichever
      ``iterdir()`` yielded first is the same bug wearing a different hat.

    Returns ``(worker_dir, resolved_session_id)``.  ``resolved_session_id`` is
    ``None`` only for the legacy layout, which carries no session at all; when a
    ``session_id`` was requested it is always echoed back unchanged.
    """
    label = target_label if target_label is not None else name

    if session_id is not None:
        addressed = workers_dir / session_id / label
        if addressed.is_dir():
            return addressed, session_id
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "status": "not_found",
                "name": name,
                "instance_label": label,
                "session_id": session_id,
                "error": (
                    f"No worker '{label}' in session '{session_id}'; the verb "
                    "is never applied to another session's worker"
                ),
            },
        )

    session_hits: List[Tuple[Path, str]] = []
    legacy_hits: List[Path] = []
    if workers_dir.is_dir():
        for subdir in workers_dir.iterdir():
            if not subdir.is_dir():
                continue
            # A session directory holds worker directories; a worker directory
            # holds its own files (status.json, command.json, ...).
            first_child = next(subdir.iterdir(), None)
            if first_child is not None and first_child.is_dir():
                # Session-scoped: workers/<session_id>/<label>/
                candidate = subdir / label
                if candidate.is_dir():
                    session_hits.append((candidate, subdir.name))
            elif subdir.name == label:
                # Legacy: workers/<label>/
                legacy_hits.append(subdir)

    if len(session_hits) > 1:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "status": "ambiguous_session",
                "name": name,
                "instance_label": label,
                "candidate_sessions": sorted(sid for _, sid in session_hits),
                "error": (
                    f"Worker '{label}' exists in more than one session; pass "
                    "session_id to say which one this verb is for"
                ),
            },
        )
    if session_hits:
        # Session-scoped wins over legacy -- the precedence the old first-match
        # loop documented, minus its dependence on iterdir() order.
        return session_hits[0]
    if legacy_hits:
        return legacy_hits[0], None
    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail={"status": "not_found", "name": name},
    )


# ── POST /api/workspace/{ws_id}/workers/{name}/pause ───────────────────────

@router.post("/{ws_id}/workers/{name}/pause")
async def pause_worker(
    request: Request,
    ws_id: str,
    name: str,
    instance_id: Optional[int] = Query(
        None,
        description="Target a specific worker instance (default: legacy by-name behavior)",
    ),
    session_id: Optional[str] = Query(
        None,
        description=(
            "Address the worker in this session only. Without it, a worker name "
            "held by several sessions is refused with 409 rather than guessed."
        ),
    ),
):
    """Pause a running worker after it completes its current turn.

    Supports both directory layouts:
      - ``workers/<session_id>/<name>/`` (session-scoped)
      - ``workers/<name>/`` (legacy, no session)

    When ``instance_id`` is provided the command targets that specific
    instance: the directory is resolved as ``<name>`` (instance 1) or
    ``<name>#<N>`` (N>1) and only the matching in-memory thread is signalled.
    Without it, the legacy by-name behavior is kept (all matching threads).

    ``session_id`` names the session this verb is for, and resolution honours it
    exactly: only ``workers/<session_id>/<label>`` may be considered, so a Pause
    pressed in one session can never signal another session's worker of the
    same name.  A ``session_id`` with no such directory is a 404 naming the
    session and the label -- never a fallback to another session.  Without
    ``session_id`` the legacy layouts still resolve as before, except that a
    worker name held by MORE THAN ONE session directory is refused with 409
    listing the candidate sessions, instead of silently taking the first one.

    Pauses in process when a live thread for this worker is in the registry:
    that thread's own ``pause(manual_only=True)`` is then the ONE write path
    (it stamps the identity fence and the in-process ``control_seq``), and no
    ``command.json`` is written.  Only when no in-memory instance matches is
    the pause delivered over the fenced command channel
    (``tools/workspace/command_channel.py``), which a worker running in a
    separate OS process polls within ~2 seconds.  Returns immediately either
    way — the worker transitions to ``paused`` asynchronously.

    Returns:
        200 with ``{"status": "acknowledged", "workers_paused": [...],
            "in_process": true}`` when the matching live instance(s) took the
            pause (``workers_refused`` is added if some also refused).
        200 with ``{"status": "acknowledged", "in_process": false,
            "delivery": "runtime"}`` when a live runtime handle took the verb
            in process (no in-memory thread matched).
        200 with ``{"status": "queued", "pause_command_written": true,
            "in_process": false}`` when nothing matched in memory and the pause
            travelled over the command channel — DELIVERY, not a confirmed
            pause.
        200 with ``{"status": "refused", "workers_refused": [...]}`` when
            every matching live instance refused (a stop is already in
            flight), or the runtime handle declined.
        200 with ``{"status": "no-live-instance", ...}`` when nothing matched
            in memory and nothing can receive the command: either the worker's
            on-disk status says it is gone (``pause_command_written: true``,
            nothing left to read it) or the durable write itself failed
            (``pause_command_written: false``).
        404 only if the worker directory does not exist — the body is
            ``{"status": "not_found", "name": name}`` under ``detail`` (plus
            ``session_id``/``instance_label`` when a ``session_id`` was named
            and that session holds no such worker).
        409 with ``{"status": "ambiguous_session", "candidate_sessions":
            [...]}`` when no ``session_id`` was given and more than one session
            directory holds a worker of this name: the caller must say which
            session, and nothing is paused.
    """
    ensure_workspace_dirs(ws_id)
    ws_dir = _workspace_dir(ws_id)
    workers_dir = ws_dir / "workers"
    instance_id = _query_default(instance_id)

    # Optional instance targeting: with instance_id, resolve the instance
    # directory "<name>" (instance 1) or "<name>#<N>" (N>1).  Without it,
    # keep the legacy by-name lookup (first matching directory).
    target_label = (
        _WorkerRegistry.instance_label(name, instance_id)
        if instance_id is not None else None
    )

    # Same normalization for the session: a direct (non-HTTP) caller hands in
    # the ``Query`` sentinel rather than ``None``.
    session_id = _query_default(session_id)

    # ── Resolve THE worker this verb is for, and the session it lives in ──
    # Not "the first directory that matches": the session is either the one the
    # caller named or (for the legacy layout) absent -- see
    # ``_resolve_worker_dir_for_verb`` for the 404/409 rules.
    worker_dir, resolved_session_id = _resolve_worker_dir_for_verb(
        workers_dir,
        name=name,
        target_label=target_label,
        session_id=session_id,
    )

    # Instance the resolved directory belongs to: the caller's when given,
    # else the one the label encodes (``<name>`` is instance 1).
    resolved_instance_id = (
        instance_id
        if instance_id is not None
        else _worker_instance_key(worker_dir.name)[1]
    )

    # ── In-process fast path ────────────────────────────────────────────────
    # Registry keys are tuples (session_id, worker_name[, instance_id]), so
    # iterate all entries matching the worker name — optionally narrowed to
    # the requested instance.
    #
    # A live in-memory thread is the ONLY authority on whether the pause was
    # received, and its ``pause()`` is the canonical write path: it stamps the
    # identity fence AND the in-process ``control_seq`` (see
    # ``tools/workspace/worker_thread.py``).  A second, sequence-less write from
    # this route would add nothing and could only be ignored — or, once a
    # poller compares sequences, supersede a newer in-process control command.
    # So the command file is written below only when NO in-memory instance
    # matched (cross-process delivery).
    # ── ONE canonical pause path ───────────────────────────────────────────
    # ``signal_pause`` (tools/workspace/pause_delivery.py) is the same function
    # the session-wide Pause button uses: it takes the registry snapshot, then
    # signals OUTSIDE the registry lock (``pause()`` touches the worker's
    # status file, so holding the lock can self-block against a status writer
    # in this process), then classifies each worker by ITS OWN verdict --
    # ``pause()`` returns False when the body is no longer live (a stop or kill
    # is already latched), which is a REFUSAL, not an acknowledgement.
    #
    # Operator (REST) pause is operator-OWNED -- a later query must not
    # silently release it -- hence ``manual_only=True``.  The receipts are the
    # response's own shape: ``{"worker_name", "instance_id"[, "reason"]}``.
    # The route passes this module's own registry globals (the seam's default
    # is the thread module's): a rebound global must be what the pause sees.
    # The pause is addressed to the SINGLE worker this route resolved: the
    # session whose directory it found (``None`` only for the legacy layout,
    # which carries no session and must stay pausable from anywhere) and the
    # instance that directory belongs to.  ``signal_pause`` matches EVERY
    # session when its first argument is ``None``, so ``None`` here would
    # signal -- and report in ``workers_paused`` -- same-named workers owned
    # by OTHER sessions, i.e. by other workspaces.
    accepted, refused = signal_pause(
        resolved_session_id, name=name, instance_id=resolved_instance_id,
        manual_only=True,
        registry=_worker_registry, lock=_registry_lock,
    )
    paused_threads: List[Dict[str, Any]] = [r.as_dict() for r in accepted]
    refused_threads: List[Dict[str, Any]] = [r.as_dict() for r in refused]

    if paused_threads or refused_threads:
        resp: Dict[str, Any]
        if paused_threads:
            resp = {
                "status": "acknowledged",
                "name": name,
                "workers_paused": paused_threads,
                "in_process": True,
            }
            if refused_threads:
                resp["workers_refused"] = refused_threads
        else:
            # Every in-memory thread found refused: the worker is dying, so the
            # pause was NOT applied and no command file was written for it.
            resp = {
                "status": "refused",
                "name": name,
                "workers_refused": refused_threads,
                "note": (
                    "Stop or kill already in flight for the matching worker "
                    "instance; the pause was not applied. Spawn a fresh "
                    "instance instead."
                ),
            }
        if target_label is not None:
            resp["instance_id"] = instance_id
            resp["instance_label"] = target_label
        return resp

    # ── No in-memory instance: deliver over the fenced command channel ──────
    # A worker running in another OS process polls ``command.json`` within ~2s,
    # so this is DELIVERY, not a confirmed pause and not an acknowledgement.
    # Only claim "queued" when something can still receive it; a worker whose
    # on-disk status says the body is gone gets "no-live-instance".
    delivery = _write_worker_command(
        worker_dir,
        "pause",
        session_id=resolved_session_id,
        worker_name=name,
        instance_id=resolved_instance_id,
    )

    if delivery in ("runtime", "runtime_refused"):
        # The runtime handle took the verb in process and answered for itself.
        resp = {
            "status": "acknowledged" if delivery == "runtime" else "refused",
            "name": name,
            "in_process": False,
            "delivery": "runtime",
        }
    elif delivery == "channel":
        terminal = _worker_status_is_terminal(worker_dir)
        resp = {
            "status": "no-live-instance" if terminal else "queued",
            "name": name,
            "pause_command_written": True,
            "in_process": False,
        }
        if terminal:
            resp["note"] = (
                "No in-memory instance matched and the worker's on-disk status "
                "says it is no longer running, so nothing can receive the "
                "pause command that was written."
            )
    else:
        # "channel_failed": no handle, and the durable write did not land.
        resp = {
            "status": "no-live-instance",
            "name": name,
            "pause_command_written": False,
            "in_process": False,
            "note": (
                "No in-memory instance matched and the pause command could not "
                "be written to the worker's command channel, so the pause was "
                "not delivered to anything."
            ),
        }
    if target_label is not None:
        resp["instance_id"] = instance_id
        resp["instance_label"] = target_label
    return resp


# ── POST /api/workspace/{ws_id}/workers/{name}/resume ──────────────────────

@router.post("/{ws_id}/workers/{name}/resume")
async def resume_worker(
    request: Request,
    ws_id: str,
    name: str,
    instance_id: Optional[int] = Query(
        None,
        description="Target a specific worker instance (default: legacy by-name behavior)",
    ),
    session_id: Optional[str] = Query(
        None,
        description=(
            "Address the worker in this session only. Without it, a worker name "
            "held by several sessions is refused with 409 rather than guessed."
        ),
    ),
):
    """Resume a paused worker.

    Supports both directory layouts:
      - ``workers/<session_id>/<name>/`` (session-scoped)
      - ``workers/<name>/`` (legacy, no session)

    When ``instance_id`` is provided the command targets that specific
    instance: the directory is resolved as ``<name>`` (instance 1) or
    ``<name>#<N>`` (N>1) and only the matching in-memory thread is signalled.
    Without it, the legacy by-name behavior is kept (all matching threads).

    ``session_id`` names the session this verb is for, and resolution honours it
    exactly: only ``workers/<session_id>/<label>`` may be considered, so a
    Resume pressed in one session can never revive another session's worker of
    the same name.  A ``session_id`` with no such directory is a 404 naming the
    session and the label -- never a fallback to another session.  Without
    ``session_id`` the legacy layouts still resolve as before, except that a
    worker name held by MORE THAN ONE session directory is refused with 409
    listing the candidate sessions, instead of silently taking the first one.

    Writes ``{"action": "resume"}`` to the worker's ``command.json`` so that
    the worker thread (which polls for this file) picks it up within 2 seconds.
    Also attempts an in-memory resume as a fast path if the thread is in the
    registry.  Returns immediately — the worker will transition back to
    ``ready``/``busy`` asynchronously.

    Returns:
        200 with ``{"status": "resumed", "name": name}`` when an in-memory
            thread for this worker was genuinely revived (the fast path).
        200 with ``{"status": "queued", "resumed_command_written": true,
            "in_process": false}`` when no in-memory thread matched: the
            resume travels over the fenced command channel
            (``tools/workspace/command_channel.py``, "for cross-process worker
            control"), which a worker running in a separate OS process polls
            within ~2 seconds.  That is delivery, not a confirmed revive, so
            the body does not claim "resumed".
        404 only if the worker directory does not exist -- the body is
            ``{"status": "not_found", "name": name}`` under ``detail`` (plus
            ``session_id``/``instance_label`` when a ``session_id`` was named
            and that session holds no such worker).
        409 with ``{"status": "ambiguous_session", "candidate_sessions":
            [...]}`` when no ``session_id`` was given and more than one session
            directory holds a worker of this name: the caller must say which
            session, and nothing is resumed.
        200 with ``{"status": "refused", "workers_refused": [...]}`` when the
            matching live instance refused because a stop is already in
            flight.
    """
    ensure_workspace_dirs(ws_id)
    ws_dir = _workspace_dir(ws_id)
    workers_dir = ws_dir / "workers"
    instance_id = _query_default(instance_id)

    # Optional instance targeting: with instance_id, resolve the instance
    # directory "<name>" (instance 1) or "<name>#<N>" (N>1).  Without it,
    # keep the legacy by-name lookup (first matching directory).
    target_label = (
        _WorkerRegistry.instance_label(name, instance_id)
        if instance_id is not None else None
    )

    # Same normalization for the session: a direct (non-HTTP) caller hands in
    # the ``Query`` sentinel rather than ``None``.
    session_id = _query_default(session_id)

    # ── Resolve THE worker this verb is for, and the session it lives in ──
    # Not "the first directory that matches": the session is either the one the
    # caller named or (for the legacy layout) absent -- see
    # ``_resolve_worker_dir_for_verb`` for the 404/409 rules.
    worker_dir, resolved_session_id = _resolve_worker_dir_for_verb(
        workers_dir,
        name=name,
        target_label=target_label,
        session_id=session_id,
    )

    # Instance the resolved directory belongs to: the caller's when given,
    # else the one the label encodes (``<name>`` is instance 1).
    resolved_instance_id = (
        instance_id
        if instance_id is not None
        else _worker_instance_key(worker_dir.name)[1]
    )

    # Write the resume command file — the worker thread polls for this.  It
    # carries the worker's identity fence so a stale command (or one meant
    # for a previous incarnation of this directory) is rejected.
    _write_worker_command(
        worker_dir,
        "resume",
        session_id=resolved_session_id,
        worker_name=name,
        instance_id=resolved_instance_id,
    )

    # Fast-path: if the thread is in-memory (same process), signal directly.
    # Registry keys are tuples (session_id, worker_name[, instance_id]), so
    # iterate all entries matching the worker name — optionally narrowed to
    # the requested session and/or instance.
    # ``resume()`` returns False when the worker has a stop already in flight
    # (a stop signalled out-of-process sets the stop event without touching
    # ``status``, so a "paused"-looking thread may still be dying). Report that
    # truthfully instead of unconditionally claiming "resumed".
    resumed_threads: List[Dict[str, Any]] = []
    refused_threads: List[Dict[str, Any]] = []
    matched: List[Any] = []
    with _registry_lock:
        for key, thread in list(_worker_registry.items()):
            key_session_id, wname, key_instance_id, _key_workspace_id = key_parts(key)
            if wname != name:
                continue
            # The session is the FIRST key component in BOTH arities --
            # ``(session_id, worker_name, instance_id)`` and the legacy
            # ``(session_id, worker_name)`` (tools/workspace/worker_registry.py)
            # -- so an addressed resume must skip every entry owned by another
            # session: reviving it would resume a same-named thread this verb
            # was never addressed to.  ``resolved_session_id`` is ``None`` only
            # for the legacy directory layout, which keeps the old behaviour.
            if (
                resolved_session_id is not None
                and key_session_id != resolved_session_id
            ):
                continue
            tid = key_instance_id
            if instance_id is not None and tid != instance_id:
                continue
            matched.append((wname, tid, thread))

    # Revive OUTSIDE the registry lock: ``resume()`` touches the worker's
    # status file, so holding the registry lock across it can self-block
    # against a status writer in this same process.  Iteration order (and so
    # the order of the reported outcomes) is preserved by the snapshot.
    for wname, tid, thread in matched:
        try:
            outcome = thread.resume()
        except Exception as exc:
            outcome = False
            logger.warning(
                "Resume: worker '%s' instance %s raised on resume: %s",
                wname, tid, exc,
            )
        if outcome is False:
            refused_threads.append({
                "worker_name": wname,
                "instance_id": tid,
                "reason": "stop already in flight",
            })
        else:
            resumed_threads.append({
                "worker_name": wname,
                "instance_id": tid,
            })

    if not resumed_threads and not refused_threads:
        # Zero in-memory matches.  That is EXPECTED for a worker running in
        # another process: the resume command travels over the fenced
        # command.json channel (tools/workspace/command_channel.py), which the
        # worker polls within ~2s, and the in-memory revive above is only a
        # fast path.  So this is not a failure -- but it is also not a
        # confirmed revive, so do not claim "resumed".
        resp: Dict[str, Any] = {
            "status": "queued",
            "name": name,
            "resumed_command_written": True,
            "in_process": False,
        }
        if target_label is not None:
            resp["instance_id"] = instance_id
            resp["instance_label"] = target_label
        return resp

    if refused_threads and not resumed_threads:
        # Every in-memory thread we found refused: the resume command file was
        # written, but this live instance will ignore it (its stop wins), so do
        # not answer "resumed".
        resp: Dict[str, Any] = {
            "status": "refused",
            "name": name,
            "workers_refused": refused_threads,
            "note": (
                "Stop already in flight for the matching worker instance; the "
                "resume command was written but the live instance will not "
                "honour it. Spawn a fresh instance instead."
            ),
        }
    else:
        resp = {"status": "resumed", "name": name}
        if refused_threads:
            resp["workers_refused"] = refused_threads
    if target_label is not None:
        resp["instance_id"] = instance_id
        resp["instance_label"] = target_label
    return resp






# ══════════════════════════════════════════════════════════════════════════════
#  Workspace config backbone: purpose / permissions / risk (Phase 1)
#  New routes: POST /api/workspace (create with purpose preset),
#  GET/PUT /api/workspace/{ws_id}/permissions, GET /api/workspace/{ws_id}.
#  Persisted in vault workspaces/<id>/config.json alongside the existing
#  capabilities / domain_allowlist keys (see agent/config/schema_manifest.json).
#  Registered last so the more specific /list, /templates, /{ws_id}/... routes
#  keep route-matching precedence.
# ══════════════════════════════════════════════════════════════════════════════


class WorkspacePermissionsBody(BaseModel):
    """Body for PUT /api/workspace/{ws_id}/permissions.

    The workspace ceiling is BINARY (design §4): every value is a real
    boolean (True = the grain is allowed, False = denied) - no level strings,
    no ``ask`` at the ceiling.  A legacy level string is still accepted by the
    TYPE (so pydantic does not 422 first) and is resolved by the validator:
    the grain's top/unrestricted token or an honest deny token normalises to a
    bool, while a level BOUND / ``ask`` / unknown token 422s with the named
    report line.  The nested two-axis form (``{"level": ..., "policy": ...}``)
    is refused by name ("the workspace ceiling is binary; the policy axis is
    session-level").
    """

    permissions: Dict[str, Union[str, bool, Dict[str, Any]]]
    allow_host_resources: Optional[bool] = None
    resource_placement: Optional[Dict[str, Any]] = None


class WorkspaceCreateBody(BaseModel):
    """Body for POST /api/workspace (create workspace with a purpose preset)."""

    path: str
    purpose: Optional[str] = "general"
    settings: Optional[Dict[str, Any]] = {}


class WorkspaceLabelBody(BaseModel):
    """Body for PUT /api/workspace/{ws_id}/label (rename the display label)."""

    label: str


def _load_workspace_config(ws_id: str) -> Dict[str, Any]:
    """Load vault ``workspaces/<id>/config.json`` (``{}`` if missing/unparsable)."""
    return load_workspace_config(ws_id)


def _save_workspace_config(ws_id: str, data: Dict[str, Any]) -> None:
    """Atomically write vault ``workspaces/<id>/config.json``."""
    _atomic_write_json(data, _workspace_dir(ws_id) / "config.json")


_GIT_IDENTITY_FORBIDDEN_CHARS = "\r\n\x00<>"


def _validated_git_identity(raw: Any) -> Optional[Dict[str, str]]:
    """Validate a caller-supplied ``git_identity`` for the workspace config.

    Returns ``None`` when *raw* is ``None`` (no identity supplied), and a
    ``{"name": str, "email": str}`` dict when it is valid; raises
    ``ValueError`` with a human-readable message otherwise.

    The key is ALWAYS persisted (the caller substitutes a blank pair for
    ``None``) so the UI has something to edit.  A blank pair is a legal stored
    value: the git writer reads a blank or incomplete identity exactly like an
    absent key, so it means "not configured" -- git's own repo-local/global
    resolution applies -- and never "commit with an empty ident".  What is
    still refused is a value the writer cannot make sense of at all: a
    non-string half, and the forbidden characters, which would be injected
    verbatim into ``user.name`` / ``user.email``.
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("git_identity must be an object with 'name' and 'email'")
    identity: Dict[str, str] = {}
    for label in ("name", "email"):
        value = raw.get(label)
        if not isinstance(value, str):
            raise ValueError(f"git_identity.{label} must be a string")
        if any(ch in value for ch in _GIT_IDENTITY_FORBIDDEN_CHARS):
            raise ValueError(
                f"git_identity.{label} contains a character that is not allowed "
                "in a git identity (newline, NUL, '<' or '>')"
            )
        identity[label] = value
    return identity


def _resolve_workspace_permissions(cfg: Dict[str, Any], purpose: str) -> Dict[str, Any]:
    """Return the saved permission map, or ``{}`` when none is stored.

    Real booleans are preserved verbatim: ``container`` is stored as a real
    boolean (True == write-level enabled) once validated, and stringifying it
    to 'True'/'False' would break the round trip (the PUT validator rejects
    the string forms) and would be misread as an unknown level downstream.
    """
    saved = cfg.get("permissions")
    if isinstance(saved, dict) and saved:
        return saved
    return {}


# ── GET /api/workspace/{ws_id}/permissions ─────────────────────────────────────


@router.get("/{ws_id}/permissions")
async def get_workspace_permissions(ws_id: str) -> Dict[str, Any]:
    """Return the workspace's resource permission map, purpose and host flag.

    Returns exactly the saved permission map; a workspace with no saved map
    returns an empty map.
    """
    ensure_workspace_dirs(ws_id)
    cfg = _load_workspace_config(ws_id)
    purpose = cfg.get("purpose", "general")
    allow_host_resources = bool(cfg.get("allow_host_resources", False))
    permissions = _resolve_workspace_permissions(cfg, purpose)
    raw_cfg_permissions = cfg.get("permissions")
    raw = (
        dict(raw_cfg_permissions)
        if isinstance(raw_cfg_permissions, dict) and raw_cfg_permissions
        else {}
    )
    from security.resource_placement import workspace_placement_payload

    return {
        "workspace_id": ws_id,
        "purpose": purpose,
        "permissions": permissions,
        "allow_host_resources": allow_host_resources,
        "raw": raw,
        "declared_ceiling": permissions,
        "resource_placement": workspace_placement_payload(ws_id, cfg),
        "resolved_at": datetime.now(timezone.utc).isoformat(),
    }


# ── PUT /api/workspace/{ws_id}/permissions ─────────────────────────────────────


def _notify_workspace_permissions_changed(ws_id: str) -> None:
    """Best-effort: notify every live session of *ws_id* of the new ceiling.

    A workspace permission write must never fail because a notice could not be
    delivered, so the whole sweep is wrapped in ``try``/``except`` and logged
    as a WARNING.  Only bridges reporting this workspace and currently holding
    a session take part, so the cost is bounded by the number of open tabs;
    each session gets its own effective profile (its grants merged with the new
    ceiling) computed by the session routes' own pipeline.
    """
    try:
        from web_ui.backend import session_routes
        from web_ui.backend.event_forwarder import _active_tab_bridges

        session_ids: List[str] = []
        for bridge in list(_active_tab_bridges):
            if getattr(bridge, "workspace_id", None) != ws_id:
                continue
            holders = [
                getattr(getattr(bridge, "_agent", None), "session", None),
                getattr(bridge, "_session", None),
                getattr(bridge, "_loaded_session", None),
            ]
            for holder in holders:
                sid = getattr(holder, "session_id", None)
                if sid and sid not in session_ids:
                    session_ids.append(sid)

        for sid in session_ids:
            try:
                effective = session_routes._compute_effective_session_permissions(
                    ws_id, sid
                )
            except Exception as exc:  # noqa: BLE001 - one session cannot block
                logger.warning(
                    "effective permissions for %s/%s unavailable: %s", ws_id, sid, exc
                )
                continue
            session_routes._notify_permissions_changed(
                sid, effective, workspace_id=ws_id
            )
    except Exception as exc:  # noqa: BLE001 - best-effort by contract
        logger.warning(
            "permissions_changed notice for workspace %s failed: %s", ws_id, exc
        )


@router.put("/{ws_id}/permissions")
async def put_workspace_permissions(
    request: Request,
    ws_id: str,
    body: WorkspacePermissionsBody,
) -> Dict[str, Any]:
    """Persist a workspace resource permission map (validated against the catalog).

    422 on unknown resource names or invalid permission levels; otherwise
    merges into ``config.json`` (preserving purpose / capabilities /
    domain_allowlist) and returns the updated map with its runtime risk
    assessment. ``allow_host_resources`` is updated only when explicitly
    provided in the body (None leaves the saved value untouched).
    """
    from agent.config.resource_catalog import (
        validate_workspace_permissions,
        validate_workspace_resource_placement,
    )
    from agent.config.risk_model import compute_workspace_risk
    from security.resource_placement import workspace_placement_payload

    ensure_workspace_dirs(ws_id)
    normalized, errors = validate_workspace_permissions(body.permissions)
    if errors:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"errors": errors},
        )
    placement_errors: List[str] = []
    normalized_placement: Dict[str, str] = {}
    if body.resource_placement is not None:
        normalized_placement, placement_errors = (
            validate_workspace_resource_placement(body.resource_placement)
        )
        if placement_errors:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={"errors": placement_errors},
            )

    cfg = _load_workspace_config(ws_id)
    if body.allow_host_resources is not None:
        cfg["allow_host_resources"] = bool(body.allow_host_resources)
    cfg["permissions"] = normalized
    if body.resource_placement is not None:
        cfg["resource_placement"] = normalized_placement
    _save_workspace_config(ws_id, cfg)
    _notify_workspace_permissions_changed(ws_id)

    purpose = cfg.get("purpose", "general")
    allow_host_resources = bool(cfg.get("allow_host_resources", False))
    risk = compute_workspace_risk(
        permissions=normalized,
        allow_host_resources=allow_host_resources,
        purpose=purpose,
    )
    return {
        "workspace_id": ws_id,
        "purpose": purpose,
        "permissions": normalized,
        "allow_host_resources": allow_host_resources,
        "resource_placement": workspace_placement_payload(ws_id, cfg),
        "risk": risk,
        "raw": normalized,
        "effective": normalized,
        "resolved_at": datetime.now(timezone.utc).isoformat(),
    }


# ── POST /api/workspace (create) ───────────────────────────────────────────────


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_workspace(
    request: Request, body: WorkspaceCreateBody
) -> Dict[str, Any]:
    """Register a new workspace rooted at *path* with a purpose preset.

    Validates the purpose (422), confines the path to $HOME minus the vault
    root (403), registers the workspace, creates the vault workspace dirs
    and writes ``config.json`` with ``{root, purpose, permissions,
    allow_host_resources}``.  ``settings.permissions`` (dict of
    resource→level overrides) and ``settings.allow_host_resources`` (bool)
    are layered on top of the purpose preset.  ``settings.git_identity``
    (``{"name", "email"}``) is validated (422 when malformed) and is ALWAYS
    written: a supplied identity is stored verbatim, and an unsupplied one is
    seeded with ``DEFAULT_GIT_IDENTITY`` (the fictional default author, D1) so
    a fresh workspace can commit out of the box.  A blank pair the operator
    supplies is stored verbatim too, and reads as "not configured" (git's own
    resolution stands).
    """
    from agent.config.workspace_purpose import WORKSPACE_PURPOSES, apply_purpose_preset
    from agent.config.risk_model import compute_workspace_risk

    if body.purpose not in WORKSPACE_PURPOSES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "errors": [
                    f"unknown purpose '{body.purpose}' "
                    f"(expected one of {WORKSPACE_PURPOSES})"
                ]
            },
        )

    try:
        confined = _confine_to_home(body.path)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        )
    if not os.path.isdir(confined):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Path '{body.path}' does not exist or is not a directory",
        )

    # Validate the optional git identity *before* registering, so a rejected
    # identity never leaves a half-created workspace behind.
    try:
        git_identity = _validated_git_identity((body.settings or {}).get("git_identity"))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"errors": [str(exc)]},
        )

    registry = WorkspaceRegistry.get_default()
    entry = registry.register_by_root(confined)
    ensure_workspace_dirs(entry.id)

    settings = body.settings or {}
    custom_permissions = settings.get("permissions")
    if not isinstance(custom_permissions, dict):
        custom_permissions = None
    permissions = apply_purpose_preset(body.purpose, custom_permissions)
    allow_host_resources = bool(settings.get("allow_host_resources", False))

    cfg = _load_workspace_config(entry.id)
    # ``root`` is the host directory this workspace owns: host execution
    # (host_bash cwd anchoring) reads it live from config.json and refuses
    # without it.  The registry owns the value, so persist a copy here.
    cfg["root"] = entry.root_path
    cfg["purpose"] = body.purpose
    cfg["permissions"] = permissions
    cfg["allow_host_resources"] = allow_host_resources
    # The key is ALWAYS present so the UI has something to edit.  A supplied
    # identity wins; an unsupplied one is the seeded fictional default author
    # (D1) so a fresh workspace commits out of the box.  A blank pair still
    # means "not configured" -- git's own resolution applies, never an empty
    # ident (``git_write_tool._workspace_git_identity`` reads it as absent).
    cfg["git_identity"] = (
        git_identity
        if git_identity is not None
        else dict(DEFAULT_GIT_IDENTITY)
    )
    _save_workspace_config(entry.id, cfg)

    risk = compute_workspace_risk(
        permissions=permissions,
        allow_host_resources=allow_host_resources,
        purpose=body.purpose,
    )
    return {
        "workspace_id": entry.id,
        "root": entry.root_path,
        "purpose": body.purpose,
        "permissions": permissions,
        "allow_host_resources": allow_host_resources,
        "risk": risk,
    }


# ── PUT /api/workspace/{ws_id}/label (rename the LABEL) ───────────────────────────


@router.put("/{ws_id}/label")
async def put_workspace_label(
    request: Request,
    ws_id: str,
    body: WorkspaceLabelBody,
) -> Dict[str, Any]:
    """Rename a workspace's display LABEL through the registry.

    LABEL ONLY: the workspace's ``root_path`` is never rewritten, so a rename
    can never relocate (or orphan) the directory the workspace's sessions,
    containers and host execution are anchored on.  The write goes through the
    registry's own ``update_workspace(ws_id, label=...)`` primitive.

    A blank or whitespace-only label is refused (422, the module's
    ``{"errors": [...]}`` shape); an unregistered workspace is the module's
    standard 404 wording.
    """
    label = (body.label or "").strip()
    if not label:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"errors": ["label must not be empty"]},
        )

    registry = WorkspaceRegistry.get_default()
    # ``update_workspace`` returns None when the workspace is not registered;
    # the label is the ONLY field passed, so root_path is untouched.
    entry = registry.update_workspace(ws_id, label=label)
    if entry is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workspace '{ws_id}' not found",
        )
    return {
        "workspace_id": ws_id,
        "label": entry.label,
        "root_path": entry.root_path,
    }


# ── GET /api/workspace/{ws_id}/summary ────────────────────────────────────────


def _workspace_root_mountable(entry) -> bool:
    """True when the workspace root exists and is outside the vault.

    The vault root (~/.thoughtmachine) is the trust anchor and must never be
    mounted into a container; the registry should never contain it, but a
    defensive check keeps this invariant cheap to enforce.
    """
    try:
        root = os.path.abspath(os.path.expanduser(entry.root_path))
        vault = str(vault_root())
        if root == vault or root.startswith(vault + os.sep):
            return False
        return bool(root)
    except Exception:
        return False


def _containers_for_workspace(entry) -> Optional[List[Dict[str, Any]]]:
    """List the docker containers provisioned for this workspace.

    Returns ``None`` when the workspace root is not mountable or the container
    manager cannot be reached (e.g. no docker daemon) - callers treat None as
    "unknown" and fall back to an empty list. Mirrors global_routes.py.
    """
    if not _workspace_root_mountable(entry):
        return None
    try:
        from infra.container_manager import ContainerManager

        manager = ContainerManager(
            workspace_path=entry.root_path,
            workspace_id=entry.id,
            session_id=None,
            session_permissions=None,
        )
        raw = manager.list_containers() or []
        handles = []
        for c in raw:
            name = c.get("name") or ""
            handles.append(
                {
                    "id": c.get("container_id") or "",
                    "name": name,
                    "type": "resource" if name.startswith("tm-res-") else "free_use",
                    "workspace_id": c.get("workspace_id") or entry.id,
                    "status": c.get("status") or "unknown",
                }
            )
        handles.sort(key=lambda h: h["name"])
        return handles
    except Exception:
        return None


def _containers_listed_for_workspace(entry) -> int:
    """Count of the workspace's UI container enumeration (the FULL live set).

    This is the count the Containers panel renders: every live container for
    the workspace, *including* resource containers, which the agent-facing
    ``_containers_for_workspace()`` deliberately hides.  It reuses the single
    owner of the "workspace live set" fact
    (``server._list_workspace_live_containers``) rather than inventing a second
    enumeration.  Returns 0 when enumeration is unavailable (no docker client /
    daemon), matching the summary's degrade-to-empty contract.
    """
    if not _workspace_root_mountable(entry):
        return 0
    try:
        from infra.container_manager import ContainerManager

        manager = ContainerManager(
            workspace_path=entry.root_path,
            workspace_id=entry.id,
            session_id=None,
            session_permissions=None,
        )
    except Exception as exc:
        logger.warning(
            "_containers_listed_for_workspace: ContainerManager construction "
            "failed for workspace %s: %s",
            entry.id,
            exc,
        )
        return 0
    try:
        from web_ui.backend.server import _list_workspace_live_containers

        live = _list_workspace_live_containers(manager, entry.id)
    except Exception as exc:
        logger.warning(
            "_containers_listed_for_workspace: live container enumeration "
            "failed for workspace %s: %s",
            entry.id,
            exc,
        )
        return 0
    return len(live or [])


# ── Workspace file statistics (bounded, fail-soft) ────────────────────────────────

# The overview's file tile walks the workspace ROOT.  Both bounds are checked
# per entry and either one ends the walk: this is a dashboard statistic, so a
# huge tree must cost a bounded amount of work instead of stalling the request.
_FILE_STATS_MAX_ENTRIES = 10000
_FILE_STATS_MAX_SECONDS = 1.0
# Vendor/state directories pruned whole: never descended into, never counted.
_FILE_STATS_PRUNED_DIRS = frozenset({".git", ".venv", "node_modules"})


def _workspace_file_stats(root_path: Optional[str]) -> Dict[str, Any]:
    """Count files and their bytes under *root_path* (bounded, fail-soft).

    ``_FILE_STATS_PRUNED_DIRS`` are PRUNED — the walk never descends into
    them, so ``.git``/``.venv``/``node_modules`` contribute nothing and cost
    nothing.  Symlinks are never followed (a link loop or a link into a huge
    tree is neither counted nor traversed).  The walk stops at
    ``_FILE_STATS_MAX_ENTRIES`` entries or ``_FILE_STATS_MAX_SECONDS``
    seconds; a missing root or an unreadable path ends it too.  Any of those
    sets ``partial=True`` and returns what was counted so far — it never
    raises, because the overview must not 500 over a statistic.  ``limit``
    is the entry cap that applied.
    """
    stats: Dict[str, Any] = {
        "count": 0,
        "bytes": 0,
        "partial": False,
        "limit": _FILE_STATS_MAX_ENTRIES,
    }
    if not root_path:
        stats["partial"] = True
        return stats
    deadline = time.monotonic() + _FILE_STATS_MAX_SECONDS
    visited = 0
    try:
        stack = [Path(root_path)]
        while stack:
            current = stack.pop()
            try:
                with os.scandir(current) as it:
                    entries = list(it)
            except OSError:
                stats["partial"] = True
                continue
            for item in entries:
                visited += 1
                if visited > _FILE_STATS_MAX_ENTRIES or time.monotonic() > deadline:
                    stats["partial"] = True
                    return stats
                try:
                    if item.is_dir(follow_symlinks=False):
                        if item.name in _FILE_STATS_PRUNED_DIRS:
                            continue
                        stack.append(Path(item.path))
                    elif item.is_file(follow_symlinks=False):
                        stats["count"] += 1
                        stats["bytes"] += item.stat(follow_symlinks=False).st_size
                except OSError:
                    stats["partial"] = True
    except Exception as exc:  # noqa: BLE001 - a statistic never 500s the overview
        logger.warning("_workspace_file_stats failed for %s: %s", root_path, exc)
        stats["partial"] = True
    return stats


def _workspace_kb_status(ws_id: str) -> Dict[str, Any]:
    """Existence check for the workspace knowledge dir (no size walk).

    The path is ``<vault_root>/workspaces/<ws_id>/knowledge`` — the
    per-workspace config directory's ``knowledge`` folder.  A missing or
    unreadable path reports ``present=False`` with a note, never an exception.
    """
    try:
        path = _workspace_dir(ws_id) / "knowledge"
    except Exception:  # noqa: BLE001 - an invalid id has no knowledge dir
        return {
            "present": False,
            "path": None,
            "note": "workspace config dir unavailable; knowledge not checked",
        }
    try:
        present = path.is_dir()
    except OSError:
        present = False
    return {
        "present": present,
        "path": str(path),
        "note": (
            "knowledge directory present"
            if present
            else "no knowledge directory in the workspace config dir"
        ),
    }


@router.get("/{ws_id}/summary")
async def get_workspace_overview(ws_id: str) -> Dict[str, Any]:
    """Return a full read-only overview of a workspace for the UI dashboard.

    Combines configuration (permissions ceiling, capabilities, dockerfile,
    worker templates) with live state (active worker threads, open sessions,
    provisioned containers) and global registries (tool list, resource
    catalog). No secrets are included: file contents are limited to the
    workspace Dockerfile.
    """
    registry = WorkspaceRegistry.get_default()
    entry = registry.get_workspace(ws_id)
    if entry is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workspace '{ws_id}' not found",
        )

    # Permissions ceiling (saved config wins, else purpose preset, else {}).
    try:
        from web_ui.backend.config_manager import _load_workspace_permission_ceiling

        permissions = _load_workspace_permission_ceiling(ws_id)
    except Exception:
        permissions = {}
    if not isinstance(permissions, dict):
        permissions = {}

    # Capability flags: the gate's fail-closed resolution (a workspace with
    # no/unreadable capabilities.json reports the deny-everything profile), so
    # the summary can never advertise more than the gate would grant.  No
    # permissive default, no broad ``except Exception`` fallback.
    try:
        from security.security_gate import get_workspace_capabilities
    except ImportError:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "security gate unavailable: cannot resolve workspace "
                "capabilities (security.security_gate failed to import)"
            ),
        )

    capabilities = get_workspace_capabilities(ws_id)

    # Workspace Dockerfile (content is safe - it is user-authored build config).
    dockerfile_path = _workspace_dir(ws_id) / "Dockerfile"
    try:
        dockerfile = {
            "path": str(dockerfile_path),
            "content": dockerfile_path.read_text(encoding="utf-8"),
        }
    except OSError:
        dockerfile = {"path": str(dockerfile_path), "content": None}

    # Worker templates (config only) + live worker threads.
    try:
        worker_templates = await get_workers(ws_id)
    except Exception:
        worker_templates = []
    try:
        active_workers = _collect_active_workers(ws_id)
    except Exception:
        active_workers = []

    # Sessions for this workspace: ``active_sessions`` is the open-only view,
    # ``total_sessions_count`` counts every registered session (open or closed).
    active_sessions: List[Dict[str, Any]] = []
    # Every session of this workspace (open AND closed), each carrying the live
    # workers that name it — populated below once ``active_workers`` is known.
    sessions_overview: List[Dict[str, Any]] = []
    total_sessions_count = 0
    try:
        from session.session_registry import SessionRegistry

        sessions = SessionRegistry.get_default().get_all()
        if isinstance(sessions, dict):
            for s in sessions.values():
                if not isinstance(s, dict):
                    continue
                if s.get("workspace_id") != ws_id:
                    continue
                total_sessions_count += 1
                sid = str(s.get("session_id") or "")
                sessions_overview.append(
                    {
                        "session_id": sid,
                        "workspace_id": ws_id,
                        "name": s.get("name") or "",
                        "mode": s.get("mode") or "",
                        "is_open": bool(s.get("is_open")),
                        "started_at": s.get("created_at") or "",
                        "workers": [],
                    }
                )
                if not s.get("is_open"):
                    continue
                active_sessions.append(
                    {
                        "session_id": sid,
                        "workspace_id": ws_id,
                        "name": s.get("name") or "",
                        "mode": s.get("mode") or "",
                        "started_at": s.get("created_at") or "",
                    }
                )
            active_sessions.sort(key=lambda s: s["session_id"])
            sessions_overview.sort(key=lambda s: s["session_id"])
    except Exception:
        active_sessions = []
        sessions_overview = []
        total_sessions_count = 0

    # Attach each session's live workers.  The link lives on the WORKER side: a
    # worker thread carries ``session_id`` (surfaced as
    # ``active_workers[i]["session_id"]``), while the session registry record
    # stores no worker reference at all.  So the join is worker→session on
    # ``session_id`` and nothing is invented: a session with no live worker
    # reports ``workers: []``, and a worker that names no session attaches to
    # none.
    workers_by_session: Dict[str, List[Dict[str, Any]]] = {}
    for worker in active_workers or []:
        worker_sid = str(worker.get("session_id") or "")
        if worker_sid:
            workers_by_session.setdefault(worker_sid, []).append(worker)
    for session_row in sessions_overview:
        session_row["workers"] = workers_by_session.get(
            session_row["session_id"], []
        )

    # Provisioned (agent-facing) containers for this workspace.  The agent
    # enumeration excludes resource containers (list_containers hides them).
    try:
        containers_in_use = _containers_for_workspace(entry) or []
    except Exception:
        containers_in_use = []

    # UI enumeration count: the full live set, resource containers included.
    # Derived from the single owner of that fact, never a second list.
    containers_listed = _containers_listed_for_workspace(entry)

    # Tool registry + resource catalog.
    try:
        from session.tool_presets import _ALL_TOOLS
    except ImportError:
        try:
            from agent.config.presets import _ALL_TOOLS
        except ImportError:
            _ALL_TOOLS = []
    tools = sorted(_ALL_TOOLS) if isinstance(_ALL_TOOLS, (list, tuple)) else []

    resource_catalog: List[Any] = []
    try:
        if _RESOURCE_CATALOG_PATH.is_file():
            data = json.loads(_RESOURCE_CATALOG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, list):
                resource_catalog = data
    except (OSError, ValueError):
        resource_catalog = []

    return {
        "workspace_id": ws_id,
        "label": entry.label or entry.id,
        "root_path": entry.root_path,
        "allow_host_resources": bool(
            _load_workspace_config(ws_id).get("allow_host_resources", False)
        ),
        "permissions": permissions,
        "capabilities": capabilities.to_dict(),
        "dockerfile": dockerfile,
        "worker_templates": worker_templates,
        "active_workers": active_workers,
        "active_sessions": active_sessions,
        "total_sessions_count": total_sessions_count,
        "containers_in_use": containers_in_use,
        "containers_listed": containers_listed,
        "tools": tools,
        "resource_catalog": resource_catalog,
        # Additive dashboard statistics.  Every key above is unchanged; these
        # are the new ones, each fail-soft (never a 500).
        "files": _workspace_file_stats(entry.root_path),
        "containers_count": containers_listed,
        "sessions": sessions_overview,
        "kb": _workspace_kb_status(ws_id),
    }


# ── GET /api/workspace/{ws_id} (summary) ───────────────────────────────────────


@router.get("/{ws_id}")
async def get_workspace_summary(ws_id: str) -> Dict[str, Any]:
    """Return the workspace summary: root, purpose, permissions, risk.

    Registered after the more specific ``/{ws_id}/...`` routes so they keep
    precedence.  404 when the workspace ID is not in the registry.
    """
    from agent.config.risk_model import compute_workspace_risk

    registry = WorkspaceRegistry.get_default()
    entry = registry.get_workspace(ws_id)
    if entry is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workspace '{ws_id}' not found",
        )

    cfg = _load_workspace_config(ws_id)
    purpose = cfg.get("purpose", "general")
    allow_host_resources = bool(cfg.get("allow_host_resources", False))
    permissions = _resolve_workspace_permissions(cfg, purpose)

    risk = compute_workspace_risk(
        permissions=permissions,
        allow_host_resources=allow_host_resources,
        purpose=purpose,
    )
    return {
        "workspace_id": ws_id,
        "root": entry.root_path,
        "purpose": purpose,
        "permissions": permissions,
        "allow_host_resources": allow_host_resources,
        "risk": risk,
    }



# ══════════════════════════════════════════════════════════════════════════════
#  Workspace import-surface references: credential names + provider ids
#    GET    /api/workspace/{ws_id}/credential-references
#    POST   /api/workspace/{ws_id}/credential-references
#    DELETE /api/workspace/{ws_id}/credential-references/{name}
#    GET    /api/workspace/{ws_id}/provider-references
#    POST   /api/workspace/{ws_id}/provider-references
#    DELETE /api/workspace/{ws_id}/provider-references/{provider_id}
#  A workspace records REFERENCES (a credential NAME in config.json
#  'credential_references', a provider ID in capabilities.json
#  'allowed_providers') and copies nothing: no credential value, no api_key, no
#  new catalog row, no new grain.  All logic lives in
#  thoughtmachine/workspace_references.py; this block is only the HTTP shell,
#  appended last so the more specific routes keep precedence.
#
#  Status vocabulary: "resolved" (the target exists) or "dangling" (the target
#  is gone -- listed with a reason, never auto-pruned, never usable).  A
#  resolved reference is NOT a grant: the workspace ceiling
#  (PUT /{ws_id}/permissions, validated against the closed catalog) and the
#  session grants decide usability.
# ══════════════════════════════════════════════════════════════════════════════


def _reference_http_error(
    code: str, message: str, status_code: int
) -> HTTPException:
    """Build a reference refusal in the neighbours' shape.

    ``detail={"errors": [...]}`` mirrors the permission routes' 422 payload;
    the codes are the proposal's four (credential/provider + not_found/missing).
    """
    return HTTPException(
        status_code=status_code,
        detail={"errors": [{"code": code, "message": message}]},
    )


async def _reference_body_value(
    request: Request, allowed_key: str, missing_code: str
) -> str:
    """Read a body that must be EXACTLY ``{allowed_key: <non-empty str>}``.

    Any other key -- a credential ``value`` above all -- is a 422 and never
    silently dropped: this surface records a reference NAME/ID only, so a
    credential value is not accepted here at all.
    """
    try:
        body = await request.json()
    except Exception as exc:  # noqa: BLE001 - a malformed body is a 422, not a 500
        raise _reference_http_error(
            missing_code,
            f"body is not valid JSON: {exc}",
            status.HTTP_422_UNPROCESSABLE_ENTITY,
        ) from exc
    if not isinstance(body, dict):
        raise _reference_http_error(
            missing_code,
            "body must be a JSON object",
            status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
    unexpected = sorted(key for key in body if key != allowed_key)
    if unexpected:
        raise _reference_http_error(
            missing_code,
            f"body must carry '{allowed_key}' and nothing else; unexpected "
            f"key(s): {', '.join(unexpected)}",
            status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
    value = body.get(allowed_key)
    if not isinstance(value, str) or not value.strip():
        raise _reference_http_error(
            missing_code,
            f"body must carry a non-empty string '{allowed_key}'",
            status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
    return value


# ── GET /api/workspace/{ws_id}/credential-references ─────────────────────────


@router.get("/{ws_id}/credential-references")
async def get_workspace_credential_references(ws_id: str) -> Dict[str, Any]:
    """List the workspace's credential references with their resolution status.

    Rows are ``{name, status, resolved_from, imported_at}`` plus a ``reason``
    when dangling.  No credential value is accepted, stored or returned by this
    surface; ``fail_closed_reason`` is set when ``config.json`` is unreadable.
    """
    from thoughtmachine import workspace_references as refs

    ensure_workspace_dirs(ws_id)
    return refs.credential_references_report(ws_id)


# ── POST /api/workspace/{ws_id}/credential-references ────────────────────────


@router.post("/{ws_id}/credential-references")
async def post_workspace_credential_reference(
    request: Request, ws_id: str
) -> Dict[str, Any]:
    """Import a credential reference by NAME (body ``{"name": ...}`` only).

    422 ``credential_missing`` when the body is not exactly ``{"name": <str>}``
    (a ``value`` field included), 422 ``credential_not_found`` when neither the
    workspace nor the global credential store holds that name.  Idempotent: a
    name already referenced keeps its original ``imported_at`` and is not
    duplicated.  Returns the same payload as the GET.
    """
    from thoughtmachine import workspace_references as refs

    ensure_workspace_dirs(ws_id)
    name = await _reference_body_value(request, "name", refs.CODE_CREDENTIAL_MISSING)
    try:
        return refs.add_credential_reference(ws_id, name)
    except refs.WorkspaceReferenceError as exc:
        raise _reference_http_error(
            exc.code, exc.message, status.HTTP_422_UNPROCESSABLE_ENTITY
        ) from exc


# ── DELETE /api/workspace/{ws_id}/credential-references/{name} ───────────────


@router.delete("/{ws_id}/credential-references/{name}")
async def delete_workspace_credential_reference(
    ws_id: str, name: str
) -> Dict[str, Any]:
    """Remove one credential reference (the credential itself is untouched).

    404 ``credential_not_found`` when the workspace does not reference *name*.
    Returns ``{"workspace_id", "removed", "references"}``.
    """
    from thoughtmachine import workspace_references as refs

    ensure_workspace_dirs(ws_id)
    try:
        return refs.remove_credential_reference(ws_id, name)
    except refs.WorkspaceReferenceError as exc:
        raise _reference_http_error(
            exc.code, exc.message, status.HTTP_404_NOT_FOUND
        ) from exc


# ── GET /api/workspace/{ws_id}/provider-references ───────────────────────────


@router.get("/{ws_id}/provider-references")
async def get_workspace_provider_references(ws_id: str) -> Dict[str, Any]:
    """List the workspace's provider references (``capabilities.json``
    ``allowed_providers`` -- the one provider list, reused).

    Rows are ``{provider_id, status, label, imported_at}`` plus a ``reason``
    when dangling; ``label`` is the profile's public label and no key material
    ever appears.  ``imported_at`` is ``None`` because the reused list holds
    ids only.  ``fail_closed_reason`` is set when ``capabilities.json`` is
    unreadable.
    """
    from thoughtmachine import workspace_references as refs

    ensure_workspace_dirs(ws_id)
    return refs.provider_references_report(ws_id)


# ── POST /api/workspace/{ws_id}/provider-references ──────────────────────────


@router.post("/{ws_id}/provider-references")
async def post_workspace_provider_reference(
    request: Request, ws_id: str
) -> Dict[str, Any]:
    """Import a provider reference by ID (body ``{"provider_id": ...}`` only).

    422 ``provider_missing`` when the body is not exactly
    ``{"provider_id": <str>}``, 422 ``provider_not_found`` when the provider
    store has no profile of that id.  Idempotent: an id already referenced is
    not duplicated.  Returns the same payload as the GET.
    """
    from thoughtmachine import workspace_references as refs

    ensure_workspace_dirs(ws_id)
    provider_id = await _reference_body_value(
        request, "provider_id", refs.CODE_PROVIDER_MISSING
    )
    try:
        return refs.add_provider_reference(ws_id, provider_id)
    except refs.WorkspaceReferenceError as exc:
        raise _reference_http_error(
            exc.code, exc.message, status.HTTP_422_UNPROCESSABLE_ENTITY
        ) from exc


# ── DELETE /api/workspace/{ws_id}/provider-references/{provider_id} ──────────


@router.delete("/{ws_id}/provider-references/{provider_id}")
async def delete_workspace_provider_reference(
    ws_id: str, provider_id: str
) -> Dict[str, Any]:
    """Remove one provider reference (the provider profile is untouched).

    404 ``provider_not_found`` when the workspace does not reference that id.
    Returns ``{"workspace_id", "removed", "references"}``.
    """
    from thoughtmachine import workspace_references as refs

    ensure_workspace_dirs(ws_id)
    try:
        return refs.remove_provider_reference(ws_id, provider_id)
    except refs.WorkspaceReferenceError as exc:
        raise _reference_http_error(
            exc.code, exc.message, status.HTTP_404_NOT_FOUND
        ) from exc

