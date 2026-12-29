"""
session_routes.py — REST API for session management.

Provides:
- POST   /api/session/create          — create a new session
- GET    /api/session/list            — list all sessions
- GET    /api/session/{session_id}    — get session details
- DELETE /api/session/{session_id}    — delete a session
- GET    /api/session/{session_id}/permissions  — stored raw + computed effective session permissions
- PUT    /api/session/{session_id}/permissions  — atomically replace the stored raw session permissions
- GET    /api/session/{session_id}/resources    — session-scoped resource list (LIST-ONLY)
- GET    /api/session/{session_id}/image/{image_id}  — bytes of one pasted image this session owns
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ValidationError

from agent.core import image_files
from session.store import FileSystemSessionStore
from session.session_registry import SessionRegistry
from agent.logging import log

# ONE canonical notice path (see tools/workspace/notice_delivery.py): this module
# never decides a notice's fate itself -- it hands the notice to the owner, which
# delivers it, QUEUES it for the session's next turn, or REFUSES it loudly.
from tools.workspace.notice_delivery import (
    NoticeOutcome,
    REFUSAL_MARKER,
    deliver_system_notice,
)
from thoughtmachine.permission_store import (
    PermissionStoreError,
    read_session_permissions,
    seed_session_permissions_if_absent,
    session_grants_path,
    workspace_ceiling,
    write_session_permissions,
)
from thoughtmachine.security import (
    PERMISSION_SCHEMA,
    SessionPermissions,
    coerce_session_permissions,
)
from security import permission_axis
from security.resource_catalog import (
    ENTRY_POLICIES,
    ENTRY_VOCAB,
    RESOURCE_CATALOG,
    _is_entry_map,
    entry_map_label,
    normalize_session_grant,
)
from thoughtmachine.vault import vault_root
from thoughtmachine.workspace_registry import WorkspaceRegistry
# ``WorkspaceCapabilities`` / ``load_workspace_capabilities`` are no longer
# consulted for DISPLAY values (capabilities now come from the fail-closed
# security gate), but they stay importable from this module: they are the
# historical monkeypatch seam used by the permission tests.
from thoughtmachine.workspace_capabilities import (  # noqa: F401
    WorkspaceCapabilities,
    ensure_workspace_dirs,
    load_workspace_capabilities,
)

from web_ui.backend.config_manager import ConfigManager
from web_ui.backend.event_forwarder import EventForwarder, _active_tab_bridges
from web_ui.backend.session_manager import SessionManager

# ── Router ──────────────────────────────────────────────────────────────────

router = APIRouter(prefix="/api/session")


# ── Pydantic models ─────────────────────────────────────────────────────────


class CreateSessionBody(BaseModel):
    name: Optional[str] = None
    workspace_id: Optional[str] = None
    mode: Optional[str] = None
    workspace_path: Optional[str] = None


class CreateSessionResponse(BaseModel):
    session_id: str
    name: str
    created_at: str
    updated_at: str
    workspace_id: str = ""
    mode: str = "agent"


class SessionListItem(BaseModel):
    session_id: str
    name: str
    mode: str = "agent"
    workspace_id: str = ""
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    preview: str = ""
    session_size_bytes: Optional[int] = None


class SessionDetailResponse(BaseModel):
    session_id: str
    name: str
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    message_count: int = 0
    workspace_id: str = ""
    mode: str = "agent"
    session_size_bytes: Optional[int] = None
    host_bash_state: str = "off"


# ── Helpers ──────────────────────────────────────────────────────────────────


def _get_store() -> FileSystemSessionStore:
    """Get the shared FileSystemSessionStore singleton."""
    return FileSystemSessionStore.get_instance()


# ── Endpoints ────────────────────────────────────────────────────────────────


@router.post("/create", response_model=CreateSessionResponse)
async def create_session(request: Request, body: CreateSessionBody) -> Dict[str, Any]:
    """Create a new session and persist it immediately.

    Optionally accepts a ``name`` and ``workspace_id``.
    Returns the created session's metadata.
    """
    try:
        store = _get_store()
        session_manager = SessionManager(store, ConfigManager())
        mode = body.mode or "custom"
        session_id, _frontend_config = session_manager.create_session(
            mode=mode,
            workspace_path=body.workspace_path,
            audit_source='api',
        )

        # Reload the persisted session so we can layer workspace/name metadata
        # on top of the SessionManager-built session (create_session does not
        # handle workspace_id itself).
        session = store.load_session(session_id, workspace_id=None)
        if session is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Session not found after creation: {session_id}",
            )

        if body.name:
            session.metadata['name'] = body.name
        if body.workspace_path:
            # Register the path via WorkspaceRegistry, which returns
            # the existing entry (if already registered) or creates a new one.
            registry = WorkspaceRegistry.get_default()
            entry = registry.register_by_root(body.workspace_path)
            session.workspace_id = entry.id
            ensure_workspace_dirs(entry.id)
        elif body.workspace_id:
            session.workspace_id = body.workspace_id
            # Look up root_path from workspace registry and store in metadata
            # so that when the session is loaded via WebSocket, the bridge can
            # pick it up from agent_config in session metadata.
            try:
                registry = WorkspaceRegistry.get_default()
                entry = registry.get_workspace(body.workspace_id)
                if entry and entry.root_path:
                    if 'agent_config' not in session.metadata:
                        session.metadata['agent_config'] = {}
                    session.metadata['agent_config']['workspace_path'] = entry.root_path
            except Exception:
                pass
        session.ensure_name()

        # Re-save so workspace_id + name + agent_config land on disk.
        # save_session moves the file to the workspace-scoped location.
        store.save_session(session, workspace_id=session.workspace_id)

        # Seed the permission sidecar (ABSENT-ONLY) for the session now bound to
        # a workspace.  The record was just re-saved under the workspace, but no
        # grants sidecar exists there yet, so a disk-mode permission read would
        # fail CLOSED (all-banned).  Seeding an empty sidecar yields the
        # fail-closed DEFAULTS capped by the workspace's ceiling.  Reuses the
        # SessionManager helper so this path shares one absent-only mechanism
        # with the create and workspace-switch paths (switching back to a
        # workspace that already holds grants preserves them).  Best-effort: a
        # seed failure must NOT fail the create request.
        if session.workspace_id:
            try:
                session_manager._seed_permissions_sidecar(
                    session.workspace_id, session.session_id, {},
                )
            except Exception as exc:  # noqa: BLE001
                log('WARNING', 'session_routes',
                    f"permission sidecar seed failed for workspace "
                    f"{session.workspace_id}: {exc}")

        # Register in global session registry
        registry = SessionRegistry.get_default()
        registry.register(
            session_id=session.session_id,
            workspace_id=session.workspace_id or "",
            name=session.metadata.get('name', 'Untitled'),
            mode=session.mode,
        )
        registry.set_open(session.session_id, is_open=True)

        return {
            "session_id": session.session_id,
            "name": session.metadata.get('name', 'Untitled Session'),
            "created_at": session.created_at.isoformat() if hasattr(session.created_at, 'isoformat') else str(session.created_at),
            "updated_at": session.updated_at.isoformat() if hasattr(session.updated_at, 'isoformat') else str(session.updated_at),
            "workspace_id": session.workspace_id or "",
            "mode": session.mode,
        }
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to create session: {exc}",
        )


@router.get("/list", response_model=List[SessionListItem])
async def list_sessions(
    workspace_id: Optional[str] = Query(None, description="Filter by workspace ID"),
) -> List[Dict[str, Any]]:
    """List all saved sessions with basic metadata.

    Uses the global session registry as the primary source, falling back
    to a disk scan if the registry is empty. Optionally filtered by
    ``workspace_id``.
    """
    try:
        registry = SessionRegistry.get_default()
        all_sessions = registry.get_all()
        sessions = list(all_sessions.values())

        # An empty registry is served as-is.  Rebuilding from disk here is
        # intentionally NOT automatic: a broken disk scan must never be able
        # to overwrite a populated registry (see
        # SessionRegistry.rebuild_from_disk, which refuses an empty rebuild).
        if not sessions:
            log('WARNING', 'session_routes',
                'Session registry is empty; serving an empty list '
                '(automatic rebuild from disk is intentionally disabled)')

        # Filter by workspace if specified
        if workspace_id:
            sessions = [s for s in sessions if s.get('workspace_id') == workspace_id]

        # Try to get previews from session store for all sessions
        store = _get_store()
        session_ids = [s.get("session_id", "") for s in sessions if s.get("session_id")]
        metadata_batch = store.load_sessions_metadata_batch(session_ids, workspace_id=workspace_id)

        # Map registry fields to the expected SessionListItem format
        result = []
        for s in sessions:
            sid = s.get("session_id", "")
            meta = metadata_batch.get(sid) if metadata_batch else None
            result.append({
                "session_id": sid,
                "name": s.get("name", "Untitled"),
                "mode": s.get("mode", "agent"),
                "workspace_id": s.get("workspace_id", ""),
                "created_at": s.get("created_at"),
                "updated_at": meta.get("updated_at") if meta else s.get("updated_at"),
                "preview": meta.get("preview", "") if meta else "",
                "session_size_bytes": meta.get("session_size_bytes") if meta else None,
            })

        return result
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to list sessions: {exc}",
        )


@router.get("/{session_id}", response_model=SessionDetailResponse)
async def get_session(session_id: str) -> Dict[str, Any]:
    """Get detailed information about a specific session.

    Returns session metadata including message count.
    """
    try:
        store = _get_store()
        session = store.load_session(session_id)
        if session is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Session not found: {session_id}",
            )

        message_count = len(session.user_history) if session.user_history else 0

        # The host-shell badge state, computed with the SAME call the permission
        # echo (GET /{session_id}/permissions) makes, so the session detail and
        # the echo can never disagree about the badge.  Reused, never
        # re-derived; an unreadable permission source degrades to the neutral
        # "off" instead of taking the metadata down with it.
        try:
            _effective = _compute_effective_session_permissions(
                session.workspace_id or "", session.session_id
            )
            _host_bash_state = _ceiling_provenance(_effective)["host_bash_state"]
        except Exception:
            _host_bash_state = "off"

        return {
            "session_id": session.session_id,
            "name": session.metadata.get('name', 'Untitled Session'),
            "created_at": session.created_at.isoformat() if hasattr(session.created_at, 'isoformat') else str(session.created_at),
            "updated_at": session.updated_at.isoformat() if hasattr(session.updated_at, 'isoformat') else str(session.updated_at),
            "message_count": message_count,
            "workspace_id": session.workspace_id or "",
            "mode": session.mode,
            "session_size_bytes": store.get_session_size_bytes(session_id),
            "host_bash_state": _host_bash_state,
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to get session: {exc}",
        )


@router.delete("/{session_id}")
async def delete_session(
    request: Request,
    session_id: str,
    workspace_id: Optional[str] = Query(None, description="Workspace ID for scoped deletion"),
) -> Dict[str, Any]:
    """Delete a session by ID.

    Optionally accepts ``workspace_id`` for scoped deletion.
    Returns ``{\"success\": true}`` if found and deleted.
    """
    try:
        store = _get_store()
        found = store.delete_session(session_id, workspace_id=workspace_id)
        if not found:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Session not found: {session_id}",
            )
        store.remove_open_session(session_id)
        # Remove from global session registry
        registry = SessionRegistry.get_default()
        registry.remove(session_id)
        return {"success": True}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to delete session: {exc}",
        )


# ── GET/PUT /api/session/{session_id}/permissions ─────────────────────
# Step-5 disk-pure session permission endpoints: raw = stored uncapped grants
# (vault permission-store sidecar first, legacy session-record
# metadata.session_config.session_permissions fallback); effective = raw
# coerced to the full session profile, capped by the workspace ceiling
# (config.json['permissions']) and merged with workspace capabilities in the
# security gate (same computation as GET /api/workspace/{ws_id}/effective_permissions);
# resolved_at = UTC ISO-8601 timestamp of this resolution.


def _session_record_exists(vault_root_path, workspace_id: str, session_id: str) -> bool:
    """True when a legacy session-record JSON under
    <vault>/workspaces/<ws>/sessions carries this session_id.

    Content scan mirroring thoughtmachine.permission_store._session_record_path
    (files named _meta_* are skipped; unparseable / non-matching files are
    skipped silently).  Duplicated here so the 404-vs-500 distinction for a
    missing permission source does not depend on the store's private helpers.
    """
    sessions_dir = (
        Path(vault_root_path) / "workspaces" / workspace_id / "sessions"
    )
    if not sessions_dir.is_dir():
        return False
    for file_path in sorted(sessions_dir.glob("*.json")):
        if file_path.name.startswith("_meta_"):
            continue
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            continue
        if isinstance(data, dict) and data.get("session_id") == session_id:
            return True
    return False


def _load_permission_session(session_id: str):
    """Load a session for the permission endpoints; 404 when unknown
    (mirrors the GET /{session_id} detail handler)."""
    store = _get_store()
    session = store.load_session(session_id)
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session not found: {session_id}",
        )
    return store, session


def _compute_effective_session_permissions(
    workspace_id: str, session_id: str
) -> Dict[str, Any]:
    """Compute effective session permissions enforced at runtime.

    Pipeline (mirrors GET /api/workspace/{ws_id}/effective_permissions):
    the security gate's disk mode is the single source of truth for both the
    session grant profile and the workspace permission ceiling.  Both are read
    from the vault permission store (session sidecar / legacy session record and
    config.json['permissions'] respectively) and then merged with the workspace
    capabilities in the security gate.  Because the store is authoritative, a
    missing or corrupt grant/config source fails CLOSED (the deny-all profile)
    rather than falling back to permissive defaults.  The gate import is lazy
    (import precedent: workspace_routes.py effective_permissions handler).
    """
    from security.security_gate import (
        get_effective_permissions as _gate_effective,
        get_workspace_capabilities,
    )

    # The workspace capability profile is resolved by the gate too: it is
    # fail-closed (a workspace with no/unreadable capabilities.json yields the
    # deny-everything profile), so this display can never advertise more than
    # the runtime gate grants.
    caps = get_workspace_capabilities(workspace_id)

    # Disk mode engages when session_id and workspace_id are supplied and the
    # in-memory ceiling is None (the default); the passed session profile is
    # ignored and replaced by the store read inside the gate.
    return _gate_effective(
        SessionPermissions(), caps, session_id=session_id, workspace_id=workspace_id
    )


def _ceiling_provenance(effective: Dict[str, Any]) -> Dict[str, Any]:
    """Extract the workspace-ceiling provenance for a REST response (additive).

    Returns ``{"workspace_ceiling": {resource: level}, "contradictions": [...]}``
    where ``workspace_ceiling`` is the ceiling level the gate actually enforced
    per restricted resource, and ``contradictions`` flags every resource whose
    SESSION grant sits strictly above its workspace ceiling.  The gate's ceiling
    annotations are only READ here -- never altered.  On ImportError both keys
    degrade to empty/neutral values (no silent fallback of the permissions
    themselves).

    ``host_bash_state`` also rides here -- a TOP-LEVEL sibling of ``effective``,
    never a key inside it -- because the PUT response and the GET echo are how a
    tab learns the host-shell badge state (``live`` / ``armed`` / ``capped`` /
    ``off``).  It
    is decided by the gate (``host_bash_state``) and is NOT derivable from
    ``effective["host_bash"]``, which reads ``banned`` both when the grant never
    allowed the host shell (``off``) and when the workspace host-execution
    switch vetoed an ``allow`` grant (``armed``).  On ImportError the neutral
    value is ``"off"``: no chip is painted for a state that cannot be proven.
    """
    try:
        from security.security_gate import (
            ceiling_contradictions,
            ceiling_levels,
            host_bash_state,
        )

        return {
            "workspace_ceiling": ceiling_levels(effective),
            "contradictions": ceiling_contradictions(effective),
            "host_bash_state": host_bash_state(effective),
        }
    except ImportError:
        return {
            "workspace_ceiling": {},
            "contradictions": [],
            "host_bash_state": "off",
        }


@router.get("/{session_id}/permissions")
async def get_session_permissions(session_id: str) -> Dict[str, Any]:
    """Return the session's stored (raw) and computed (effective) permissions:
    {"raw": <dict>, "effective": <dict>, "resolved_at": <ISO-8601 UTC>}.

    effective is the security gate's effective profile VERBATIM: the entry map
    ``{resource: {entry: policy}}``.  It is NOT re-projected or re-derived
    here -- the served payload is the enforced profile.

    raw is the uncapped grant map read from the vault permission-store sidecar
    <vault>/workspaces/<ws>/sessions/<sid>/permissions.json with legacy
    fallback to metadata.session_config.session_permissions in the session
    record; {} is a valid raw value (record exists but carries no grants).
    404 when the session has no permission source at all (no sidecar and no
    matching legacy record); 500 when a present source is corrupt/unreadable
    (unparseable non-matching legacy records are skipped by the content scan,
    mirroring the permission store, and therefore count as "no source").
    """
    try:
        _store, session = _load_permission_session(session_id)
        ws_id = session.workspace_id or ""
        vault = vault_root()

        sidecar = session_grants_path(vault, ws_id, session_id)
        if not sidecar.exists() and not _session_record_exists(vault, ws_id, session_id):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"no session permissions stored for session {session_id}",
            )
        try:
            raw = read_session_permissions(vault, ws_id, session_id)
        except PermissionStoreError as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"permission store read failed: {exc}",
            )
        effective = _compute_effective_session_permissions(ws_id, session_id)
        return {
            "raw": raw,
            "effective": effective,
            "resolved_at": datetime.now(timezone.utc).isoformat(),
            **_ceiling_provenance(effective),
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to get session permissions: {exc}",
        )


# ── session-scoped resource list (LIST-ONLY) ─────────────────────────────────

#: The layer labels used for a row's ``source``.  These are the EXACT strings of
#: ``security.security_gate._denial_layer_label`` -- the vocabulary the gate's
#: own denial texts use, so an operator reads one vocabulary everywhere:
#: ``[workspace host-resource policy, workspace ceiling (<level>), session grant]``.
_SOURCE_SESSION_GRANT = "session grant"
_SOURCE_HOST_RESOURCE_POLICY = "workspace host-resource policy"


def _ceiling_source_label(level_label: str) -> str:
    """Return the gate's workspace-ceiling layer label for *level_label*."""
    return f"workspace ceiling ({level_label})"


def _session_resource_rows(
    grants: Dict[str, Any],
    ceiling: Dict[str, Any],
    effective: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Build the session-scoped resource rows from the two maps + the profile.

    Row-set rule: the union of (a) the catalog resources present in the session
    grant map -- ``read_session_permissions``, i.e. the vault permission-store
    sidecar, already catalog-coerced -- and (b) the catalog resources present in
    the workspace ceiling map -- ``workspace_ceiling``, i.e.
    ``<vault>/workspaces/<ws>/config.json['permissions']``, with the legacy
    ``docker`` ceiling key folded onto ``container`` by the gate's own
    ``_WORKSPACE_RESOURCE_MAP``.  A key that is not a ``RESOURCE_CATALOG``
    resource -- and any resource present in NEITHER map -- is ABSENT.

    ``session_level`` / ``session_policy`` are the two axes of the STORED grant,
    which is an ENTRY MAP ``{entry: policy}``.  It is read through the ONE owner
    of that shape, ``security.resource_catalog.normalize_session_grant`` --
    never the legacy two-axis ``permission_axis.parse_permission`` parser, which
    cannot read an entry map at all.  ``session_level`` is ``entry_map_label``
    over the entries the grant NAMES, read policy-agnostically (the level whose
    expansion is exactly that entry set, so a stored ``deny`` keeps the level it
    denies instead of collapsing BOTH axes to ``banned``), and ``session_policy``
    is the strictest policy the grant applies to those entries (``deny`` before
    ``ask`` before ``allow``; an empty entry set is ``deny``).  A resource with
    no stored grant reports the ``SessionPermissions`` default the gate fills the
    absent key with, read as a legacy scalar (policy ``allow``).

    ``workspace_ceiling`` is the RAW ceiling value for that resource (``None``
    when the ceiling has no entry for it) and ``effective_level`` is the gate's
    own effective value for that resource, taken VERBATIM from the effective
    profile -- the entry map ``{entry: policy}`` the gate resolved for it --
    with NO second projection applied here, so the row never advertises more
    than the runtime gate grants.  An unusable row (a deny entry map) is
    LISTED, not filtered out.

    ``source`` names the layer that decided ``effective_level``, in the gate's
    refusal vocabulary: the host-resource policy veto (``host_bash`` only),
    the workspace ceiling when the gate's own ceiling annotation attributes the
    change to it (``workspace ceiling (<level>)``), else the session grant.
    """
    # Lazy gate import (precedent: _compute_effective_session_permissions).
    from security.security_gate import (
        _WORKSPACE_RESOURCE_MAP,
        _host_resource_veto_of,
        ceiling_levels,
    )

    # Ceiling values keyed by the SESSION key they cap (the gate's own map).
    ceiling_by_key: Dict[str, Any] = {}
    for resource, value in ceiling.items():
        session_key = _WORKSPACE_RESOURCE_MAP.get(resource)
        if session_key in RESOURCE_CATALOG:
            ceiling_by_key[session_key] = value

    # The gate's own ceiling attribution: {session key: ceiling level label}
    # for the resources the ceiling actually restricted (a capability-driven
    # cap is never attributed to the ceiling).
    ceiling_labels = ceiling_levels(effective)
    vetoed = _host_resource_veto_of(effective)
    defaults = SessionPermissions().model_dump()

    rows: List[Dict[str, Any]] = []
    for name in sorted((set(grants) | set(ceiling_by_key)) & set(RESOURCE_CATALOG)):
        if name in grants:
            # The stored grant is an ENTRY MAP, not the legacy two-axis pair.
            # ``normalize_session_grant`` is its single reader; the LEVEL leg is
            # ``entry_map_label``'s inverse lookup of the expansion table over
            # the entries the grant NAMES (spelled ``allow`` only to name the
            # set -- the policy axis is reported separately), and the POLICY leg
            # is the strictest policy the grant applies to them.
            entries = normalize_session_grant(name, grants[name])
            session_level = entry_map_label(
                name, {entry: permission_axis.POLICY_ALLOW for entry in entries}
            )
            policies = set(entries.values())
            if permission_axis.POLICY_DENY in policies or not policies:
                session_policy = permission_axis.POLICY_DENY
            elif permission_axis.POLICY_ASK in policies:
                session_policy = permission_axis.POLICY_ASK
            else:
                session_policy = permission_axis.POLICY_ALLOW
        else:
            session_level = defaults.get(name)
            session_policy = permission_axis.POLICY_ALLOW

        if name == "host_bash" and vetoed:
            source = _SOURCE_HOST_RESOURCE_POLICY
        elif name in ceiling_labels:
            source = _ceiling_source_label(str(ceiling_labels[name]))
        else:
            source = _SOURCE_SESSION_GRANT

        rows.append(
            {
                "name": name,
                "session_level": session_level,
                "session_policy": session_policy,
                "workspace_ceiling": ceiling_by_key.get(name),
                "effective_level": effective.get(name),
                "source": source,
            }
        )
    return rows


@router.get("/{session_id}/resources")
async def get_session_resources(session_id: str) -> Dict[str, Any]:
    """Return the session-scoped resource list (LIST-ONLY -- no write path).

    One row per resource of the union of the session grant map and the
    workspace ceiling map (see :func:`_session_resource_rows` for the exact
    rule and the field semantics), plus ``resolved_at`` and the gate's
    fail-closed cause (``""`` when the effective profile came from a clean
    read).

    Error contract mirrors GET /{session_id}/permissions: 404 when the session
    is unknown, 404 when it has no stored permission source at all, 500 when a
    present store entry is unreadable.
    """
    try:
        _store, session = _load_permission_session(session_id)
        ws_id = session.workspace_id or ""
        vault = vault_root()

        sidecar = session_grants_path(vault, ws_id, session_id)
        if not sidecar.exists() and not _session_record_exists(vault, ws_id, session_id):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"no session permissions stored for session {session_id}",
            )
        try:
            grants = read_session_permissions(vault, ws_id, session_id)
            ceiling = workspace_ceiling(vault, ws_id)
        except PermissionStoreError as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"permission store read failed: {exc}",
            )
        effective = _compute_effective_session_permissions(ws_id, session_id)
        from security.security_gate import _fail_closed_reason_of

        return {
            "resources": _session_resource_rows(grants, ceiling, effective),
            "resolved_at": datetime.now(timezone.utc).isoformat(),
            "fail_closed_reason": _fail_closed_reason_of(effective),
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to get session resources: {exc}",
        )


# ── live-session permission notice ───────────────────────────────────────────

_PERMISSIONS_CHANGED_KIND = "permissions_changed"


def _permissions_changed_text(effective: Dict[str, Any]) -> str:
    """The notice body shown to a live agent after a permission change."""
    compact = json.dumps(effective, sort_keys=True, separators=(",", ":"))
    return (
        "Your permissions have been updated. Current permissions: "
        f"{compact}. Adjust your plan accordingly."
    )


def _notify_permissions_changed(
    session_id: str,
    effective: Dict[str, Any],
    *,
    workspace_id: Optional[str] = None,
) -> NoticeOutcome:
    """Give the permissions notice a FATE -- delivered, queued, or refused.

    Enforcement without advice is half a control action: the permission write is
    enforced by the tool gate on every call, but the notice is what tells the
    running agent that its capabilities changed.  This function therefore has
    **no silent exits**.  Every path returns a
    :class:`~tools.workspace.notice_delivery.NoticeOutcome`:

    * a live bridge holding *session_id* appends the row -> ``delivered``;
    * no live bridge, a bridge with no loaded session, a bridge that raises, or
      a bridge that answers something that is not an outcome -> the notice is
      handed to
      :func:`~tools.workspace.notice_delivery.deliver_system_notice` with no
      sink, which QUEUES it and the session's next turn drains it;
    * nothing usable to key a queue on -> ``refused``, logged at ERROR with
      :data:`~tools.workspace.notice_delivery.REFUSAL_MARKER`.

    A permission write must never FAIL because of the notice, so this never
    raises -- but "did not fail" is not "gave up quietly".

    ``_live_bridges`` is imported lazily on purpose -- ``addendum_routes``
    imports this module at import time, so a module-level import here would be
    a cycle.  An enumeration failure is not allowed to skip the notice either:
    the queue catches it.
    """
    try:
        text = _permissions_changed_text(effective)
    except Exception as exc:  # noqa: BLE001 - must not fail the write
        log(
            "ERROR",
            "session_routes",
            f"{REFUSAL_MARKER}: permissions_changed notice for {session_id} "
            f"could not be rendered ({exc}) -- the notice cannot be delivered "
            f"or queued",
        )
        text = None

    try:
        from web_ui.backend.addendum_routes import _live_bridges

        live = _live_bridges(session_id)
    except Exception as exc:  # noqa: BLE001 - the queue catches the notice
        log(
            "ERROR",
            "session_routes",
            f"{REFUSAL_MARKER}: could not enumerate live bridges for "
            f"{session_id} ({exc}) -- queueing the notice for the next turn",
        )
        live = []

    if live and text is not None:
        # ``_live_bridges`` is sorted agent-first: ``live[0]`` is the bridge the
        # model actually reads, so notifying any other copy would miss the agent.
        target = live[0][0]
        outcome: Any = None
        try:
            outcome = target.inject_system_notice(
                text, kind=_PERMISSIONS_CHANGED_KIND
            )
        except Exception as exc:  # noqa: BLE001 - the queue catches the notice
            log(
                "ERROR",
                "session_routes",
                f"{REFUSAL_MARKER}: bridge for {session_id} raised {exc!r} on "
                f"the permissions notice -- queueing it for the next turn",
            )
            outcome = None
        # Trust the bridge only if it answered with a real outcome; a bare
        # bool/None/mock is not a fate, so fall through and queue instead.
        if isinstance(outcome, NoticeOutcome):
            return outcome
        log(
            "ERROR",
            "session_routes",
            f"{REFUSAL_MARKER}: bridge for {session_id} answered "
            f"{outcome!r}, which is not a NoticeOutcome -- queueing the "
            f"notice for the next turn",
        )

    return deliver_system_notice(
        session_id=session_id,
        workspace_id=workspace_id,
        text=text,
        kind=_PERMISSIONS_CHANGED_KIND,
        deliver=None,
        actor="operator",
    )


@router.put("/{session_id}/permissions")
async def put_session_permissions(
    request: Request,
    session_id: str,
    body: Dict[str, Any],
) -> Dict[str, Any]:
    """Atomically replace the session's stored raw permission grants.

    The request body IS the raw permissions JSON object (full-replace
    semantics).  Order: (1) object body (FastAPI-enforced by the Dict
    annotation); (2) unknown keys (not in PERMISSION_SCHEMA) -> 422
    {"detail": {"errors": ["unknown session permission key: <k>"]}};
    (3) strict value validation via SessionPermissions(**body) ->
    pydantic.ValidationError -> 422 {"detail": {"errors": ["<loc>: <msg>"]}};
    (4) normalized = coerce_session_permissions(body) (invalid values that
    the wider model accepts but the store schema does not, e.g.
    filesystem:"full" or a legacy network bool, fall back to safe defaults);
    (5) atomic write via permission_store.write_session_permissions (same-dir
    temp file + fsync + os.replace); (6) recompute effective exactly like GET
    and return {"raw": normalized, "effective": ..., "resolved_at": ...},
    publishing the same effective set and resolved_at to every connected tab as
    a permissions_changed frame (an agent-less tab still gets it).
    An empty object {} clears explicit grants (all-defaults profile).
    """
    try:
        _store, session = _load_permission_session(session_id)
        ws_id = session.workspace_id or ""
        vault = vault_root()

        unknown = sorted(set(body.keys()) - set(PERMISSION_SCHEMA.keys()))
        if unknown:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "errors": [
                        f"unknown session permission key: {k}" for k in unknown
                    ]
                },
            )
        # (2a) The ENTRY-MAP spelling (the canonical shape).  A dict that is
        # NOT a legacy two-axis pair is an ENTRY MAP: every entry name and
        # every policy token is validated against ``ENTRY_VOCAB`` /
        # ``ENTRY_POLICIES`` NAMING the layer and the valid values, and the
        # map is then read through ``normalize_session_grant`` -- THE single
        # session-grant reader -- so the stored grant is the canonical entry
        # map and nothing is widened (an entry the caller did not name stays
        # absent, which is deny).
        entry_maps: Dict[str, Dict[str, str]] = {}
        entry_errors: List[str] = []
        for key, raw_value in body.items():
            if not _is_entry_map(key, raw_value):
                continue
            key_errors: List[str] = []
            for entry, policy in raw_value.items():
                if not isinstance(entry, str) or entry not in ENTRY_VOCAB[key]:
                    key_errors.append(
                        f"{key}: unknown entry {entry!r} "
                        f"(valid entries for {key}: {list(ENTRY_VOCAB[key])})"
                    )
                elif policy not in ENTRY_POLICIES:
                    key_errors.append(
                        f"{key}:{entry}: unknown permission policy {policy!r} "
                        f"(valid: {list(ENTRY_POLICIES)})"
                    )
            if key_errors:
                entry_errors.extend(key_errors)
                continue
            entry_maps[key] = normalize_session_grant(key, raw_value)
        if entry_errors:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={"errors": entry_errors},
            )
        # (2b) The two-axis (policy) parse.  A NESTED value is read by
        # ``security.permission_axis`` -- the SINGLE parser: an unknown
        # policy token, an unknown key or an unknown level token fails closed
        # naming the layer, and the policy axis 'ask' is refused BY NAME (no
        # prompt machinery exists, so an 'ask' policy would be an
        # unenforceable grant).  A scalar never enters this branch: it keeps
        # the legacy pydantic path below byte-for-byte.
        parsed: Dict[str, Any] = {}
        policy_errors: List[str] = []
        for key, raw_value in body.items():
            if key in entry_maps or not isinstance(raw_value, dict):
                continue
            try:
                level, policy = permission_axis.parse_permission(raw_value)
                permission_axis.refuse_ask_policy(
                    policy, "the session permission route"
                )
            except permission_axis.InvalidPermissionError as exc:
                policy_errors.append(f"{key}: {exc}")
                continue
            parsed[key] = (level, policy)
        if policy_errors:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={"errors": policy_errors},
            )
        levels_body = {
            key: (
                parsed[key][0]
                if key in parsed
                else entry_maps.get(key, value)
            )
            for key, value in body.items()
        }
        try:
            SessionPermissions(**levels_body)
        except ValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "errors": [
                        f"{'.'.join(str(part) for part in err.get('loc', ()))}: {err.get('msg', '')}"
                        for err in exc.errors()
                    ]
                },
            ) from None
        normalized = dict(coerce_session_permissions(levels_body))
        # Storage: the canonical wire form.  ``to_wire`` keeps a policy of
        # ``allow`` FLAT (byte-identical to a legacy scalar, which is what
        # the coercion above already produced), so ONLY a policy ``deny`` is
        # stored nested as ``{"level": L, "policy": "deny"}``.
        # L is the ORIGINAL level the caller chose, NOT its deny collapse: the
        # stored record must round-trip LOSSLESSLY (``from_wire(to_wire(level,
        # policy)) == (level, policy)``), otherwise "deny off" could not
        # restore the level the user picked.  The collapse belongs to the
        # EFFECTIVE value only -- ``_collapse_policy_axis`` /
        # ``apply_workspace_ceiling`` / ``coerce_session_permissions`` each
        # collapse a ``deny`` to the grain's deny token (``banned``, or
        # ``False`` for ``container``) when they compute it, so a stored
        # ``{"level": "write", "policy": "deny"}`` is still ENFORCED as
        # ``banned``.
        for key, (level, policy) in parsed.items():
            if policy == permission_axis.POLICY_DENY:
                normalized[key] = permission_axis.to_wire(level, policy)
        write_session_permissions(vault, ws_id, session_id, normalized)
        effective = _compute_effective_session_permissions(ws_id, session_id)
        resolved_at = datetime.now(timezone.utc).isoformat()
        _notify_permissions_changed(session_id, effective, workspace_id=ws_id)
        # Published to every connected tab regardless of live agent bridges: the
        # pill is a tab-level widget, and a stale pill is how a revoked grant
        # kept looking available. One timestamp for both the frame and the
        # response, so a tab can tell whether its frame matches this write.
        EventForwarder.broadcast_permissions_changed(
            session_id, effective, normalized, resolved_at
        )
        return {
            "raw": normalized,
            "effective": effective,
            "resolved_at": resolved_at,
            **_ceiling_provenance(effective),
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to save session permissions: {exc}",
        )


# ── GET /api/session/{session_id}/image/{image_id} ────────────────────────────
# The bytes of a pasted screenshot are the one thing the websocket transport does
# NOT carry (see ``web_ui/backend/image_ingest.py``): the envelope ships ids plus
# metadata, and this route is how the browser turns an id back into pixels.
# Because it serves bytes, the two binds below ARE the security contract, and
# both are resolved from server-side state — never from request input:
#
# 1. Workspace.  The session's OWN workspace, through the one authoritative
#    resolver the rest of the backend uses
#    (``FileSystemSessionStore.load_session_workspace_id``).  A ``workspace_id``
#    query parameter is deliberately NOT accepted: cookie auth proves *some*
#    session, and a client-supplied workspace is the client-claim class.
# 2. Reference.  The id must appear in that session's OWN history.  A valid
#    session id plus a borrowed (or guessed) image id is still a 404, so the
#    bytes of another session are unreachable even inside one workspace.
#
# Every miss is the SAME 404 with the same detail — unknown session, unknown id,
# malformed id, unreadable path: the caller is never told which bind failed.


def _held_sessions(bridge: Any, session_id: str) -> List[Any]:
    """Every ``Session`` object *bridge* currently holds for *session_id*.

    Ordered by authority, most authoritative first: the running agent's own
    session (the object its turn loop and model read), then the bridge's
    ``_session``, then ``_loaded_session`` (the object the next ``start()`` will
    run).  De-duplicated by identity, so a bridge that aliases the same Session
    three ways contributes it once.
    """
    candidates = [
        getattr(getattr(bridge, "_agent", None), "session", None),
        getattr(bridge, "_session", None),
        getattr(bridge, "_loaded_session", None),
    ]
    held: List[Any] = []
    for candidate in candidates:
        if candidate is None:
            continue
        if getattr(candidate, "session_id", None) != session_id:
            continue
        if any(candidate is existing for existing in held):
            continue
        held.append(candidate)
    return held


def _live_bridges(session_id: str) -> List[Any]:
    """Live bridges holding *session_id*, the agent-bearing one first.

    Both live registries are consulted, because a session can be live in this
    process without being in either one alone: the tab set
    (``_active_tab_bridges``) knows the bridges a connected tab is driving, and
    the server's warm cache (``web_ui.backend.server._session_bridges``) knows
    the bridges it will hand back to a reconnecting tab — and a bridge can sit in
    the warm cache while absent from the tab set, because the warm-reuse path
    re-attaches the cached bridge without re-registering it.

    The server module is looked up in ``sys.modules`` and NEVER imported here:
    it imports this router, so importing it back would be circular (and it has
    heavy import-time side effects).  When it has not been imported in this
    process there is no warm cache and the tab set is the whole answer.

    Both registries are snapshotted (``list(...)``) and de-duplicated by bridge
    identity, so a tab connecting or disconnecting mid-request cannot change the
    set under the loop.
    """
    server = sys.modules.get("web_ui.backend.server")
    registry = getattr(server, "_session_bridges", None)
    warm: List[Any] = []
    if isinstance(registry, dict):
        cached = registry.get(session_id)
        if cached is not None:
            warm.append(cached)
    candidates: List[Any] = []
    for bridge in warm + list(_active_tab_bridges):
        if any(bridge is known for known in candidates):
            continue
        candidates.append(bridge)
    live = [bridge for bridge in candidates if _held_sessions(bridge, session_id)]
    live.sort(key=lambda bridge: getattr(bridge, "_agent", None) is None)
    return live


#: Module logger for server-side diagnostics.  Nothing logged through it is
#: ever rendered to a client -- see ``_image_not_found``.
logger = logging.getLogger(__name__)


def _image_not_found(reason: str, session_id: str, image_id: str) -> HTTPException:
    """Build THE 404 every image miss returns, and record *why* server-side.

    Every miss -- unknown session, unknown id, malformed id, another
    workspace's id, an id this session never referenced, an id whose file is
    gone -- must be observationally identical: same status, same body
    (``{"detail": "not found"}``), no distinguishing detail string.  Two
    different refusals would turn the route into an oracle for which sessions
    and which ids exist elsewhere.  Hence one constructor, used by every miss
    branch, so they cannot drift apart.

    The real reason is not discarded, only kept server-side: ``reason`` is a
    coarse category (``unknown-session``, ``malformed-image-id``,
    ``id-not-referenced``, ``image-unreadable``), never a message from the
    store, and no filesystem path is ever logged -- an absolute path in a log a
    support bundle might carry is a leak of its own.

    Args:
        reason: Category naming which check failed.
        session_id: The session the caller asked about.
        image_id: The id the caller asked about.
    """
    logger.info(
        "session image miss (%s) session=%r image=%r", reason, session_id, image_id,
    )
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail="not found",
    )


def _session_workspace_id(
    session_id: str, bridges: List[Any], store: FileSystemSessionStore,
) -> Optional[str]:
    """The workspace that owns *session_id*; resolved server-side only.

    The store is the durability authority and answers first.  Its ``None`` is
    not "unknown, guess": it means no persisted record names a workspace yet —
    the window between a brand-new session's first turn and its first save — and
    then the live binding answers, which is process-side state too
    (``WebAgentBridge._workspace_id`` is written by the single binding authority
    ``bind_workspace``, never by a request body).  Request input reaches neither
    branch.
    """
    try:
        workspace_id = store.load_session_workspace_id(session_id)
    except Exception as exc:
        log('WARNING', 'session_routes',
            f'Could not resolve the workspace of session {session_id}: {exc}')
        workspace_id = None
    if workspace_id:
        return workspace_id
    for bridge in bridges:
        candidate = getattr(bridge, "_workspace_id", None)
        if candidate:
            return candidate
    return None


@router.get("/{session_id}/image/{image_id}")
async def get_session_image(session_id: str, image_id: str) -> Response:
    """Serve one pasted image's bytes, double-bound to session and workspace.

    ``200`` with the image's own media type, or ``404`` for any miss — see the
    section comment above for why every miss looks identical.

    The session's history is read live-first: the user message that carries a
    freshly ingested id is appended to the running session object, and only the
    end-of-turn save puts the same id on disk, so the store alone would 404 a
    thumbnail the user is already looking at.
    """
    try:
        store = _get_store()
        # A malformed id names no file by construction (the store's own shape
        # check refuses it), so refuse it here rather than asking the store a
        # question whose answer is already known -- and give it its own reason
        # category in the log.
        if not image_files.IMAGE_ID_RE.match(image_id):
            raise _image_not_found("malformed-image-id", session_id, image_id)
        bridges = _live_bridges(session_id)
        histories: List[Any] = []
        for bridge in bridges:
            for held in _held_sessions(bridge, session_id):
                history = getattr(held, "user_history", None)
                if history:
                    histories.append(history)
        if not histories:
            session = store.load_session(session_id)
            if session is None:
                raise _image_not_found("unknown-session", session_id, image_id)
            histories = [session.user_history]

        referenced: set = set()
        for history in histories:
            referenced |= image_files.referenced_ids_from_history(history)
        if image_id not in referenced:
            raise _image_not_found("id-not-referenced", session_id, image_id)

        workspace_id = _session_workspace_id(session_id, bridges, store)
        media_type = (
            image_files.media_type_of(workspace_id, image_id) if workspace_id else None
        )
        data = image_files.load_image(workspace_id, image_id) if workspace_id else None
        if media_type is None or data is None:
            # One bucket on purpose: the store reports "no file under this
            # workspace" identically for a deleted file and for another
            # workspace's file, and inventing a distinction here would have to
            # come from asking a question the store cannot answer.
            raise _image_not_found("image-unreadable", session_id, image_id)
        # The first binary response in this codebase: state every header rather
        # than inheriting a framework default.  ``immutable`` is earned by the
        # id, not assumed -- ids are minted per ingest and the bytes behind one
        # never change, so a cached copy can never go stale.
        headers = {
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=3600, immutable",
            "Content-Disposition": "inline",
            "Content-Length": str(len(data)),
        }
        return Response(content=data, media_type=media_type, headers=headers)
    except HTTPException:
        raise
    except Exception:
        # Generic body on purpose: the exception text can carry store internals
        # and absolute paths, which are exactly what this route's 404s are
        # careful never to reveal.  The real cause is recorded server-side and
        # never rendered to the client (see ``logger`` above).
        logger.exception(
            "session image read failed session=%r image=%r", session_id, image_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to read image",
        )
