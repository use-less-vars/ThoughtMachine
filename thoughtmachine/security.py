# security.py - Centralized security layer for the ThoughtMachine agent
"""
Provides path validation, Docker sandboxing, and capability checking
with comprehensive logging.
"""

import os
import sys
import logging
import time
import docker
from pathlib import Path
from typing import Optional, Dict, List, Any, Literal, Tuple, Union, Mapping
from datetime import datetime
from dataclasses import dataclass
import threading
import queue
import uuid

from pydantic import BaseModel, Field, ConfigDict, field_validator, ValidationInfo

from security.resource_catalog import (
    ENTRY_VOCAB,
    RESOURCE_CATALOG,
    _deny_entries,
    _is_entry_map,
    normalize_session_grant,
)
from security import permission_axis
from thoughtmachine.audit_logger import audit_event
from thoughtmachine.vault import vault_root

# Try to import the logging facade and types
try:
    from agent.logging import log, LogEventType, LogLevel
    LOGGING_AVAILABLE = True
except ImportError:
    LOGGING_AVAILABLE = False
    log = None
    LogEventType = None
    LogLevel = None

# Try to import event system for interactive security prompts
try:
    from agent.events import global_event_bus, EventType, create_event
    EVENT_SYSTEM_AVAILABLE = True
except ImportError:
    EVENT_SYSTEM_AVAILABLE = False
    global_event_bus = None
    EventType = None
    create_event = None

# Global logger instance (set by agent at startup)
_logger: Optional[Any] = None

# Security prompt management
_pending_security_requests: Dict[str, queue.Queue] = {}
_pending_requests_lock = threading.Lock()
_prompt_cancelled = threading.Event()

# How long _request_security_prompt waits for the user's decision before it
# denies the request.  Mirrors ``agent.config.defaults.PROMPT_TIMEOUT``, the
# timeout ``security/security_gate.py`` uses for the same decision.
#
# The value is duplicated here on purpose instead of imported: importing
# ``agent.config.defaults`` executes ``agent/config/__init__.py`` (models,
# loader, preset, provider_profile), which drags ``tools.*`` into this module's
# import and breaks the conditional import in ``tools.workspace.worker_thread``
# (``_load_template_workers`` becomes an ImportError and
# ``tools.workspace.worker`` fails to import).  Keep this in step with
# PROMPT_TIMEOUT; tests may monkeypatch the module attribute.
_SECURITY_PROMPT_TIMEOUT = 120.0

# Vault directories that are forbidden for file tools to access
VAULT_BLOCKED_SUBDIRS = [
    "credentials",
    "system",
    "global",
    "user",
    "state",
    "sessions",
    "workspaces",
    "logs",
    "worker_templates",
]

VAULT_ROOT = str(vault_root())

# Workspace-internal paths that file tools may never access even when they
# resolve inside the workspace. Matched component-aware against the FIRST
# path components of the workspace-relative path (see
# _match_blocked_workspace_path) — never a naive substring.
#
# Design note: only two .git entries are blocked (.git/config, .git/HEAD)
# rather than all of .git. Normal tooling legitimately reads the repo's own
# refs/objects (e.g. .git/refs/heads/main) and must keep working; the blocked
# entries are precisely the ones that can leak credentials (config/HEAD).
# .git/hooks itself is NOT blocked because git never consults it anymore:
# commits run ONLY the policy-owned workspace .githooks directory (container
# path injects -c core.hooksPath=/workspace/.githooks — the container-mapped
# absolute workspace path) and the host fallback neutralizes
# hooks entirely via core.hooksPath=/dev/null + --no-verify.
WORKSPACE_BLOCKED_PATH_PREFIXES = [
    ".git/config",
    ".git/HEAD",
    ".ssh",
    ".npmrc",
    ".env",
]

# Security exceptions
class SecurityError(Exception):
    """Base security exception."""
    pass

class PathOutsideWorkspaceError(SecurityError):
    """Raised when a path is outside the allowed workspace."""
    pass

class DockerSetupError(SecurityError):
    """Raised when Docker sandbox setup fails."""
    pass

class CapabilityDeniedError(SecurityError):
    """Raised when a capability check fails."""
    pass


class SessionPermissions(BaseModel):
    """
    Session-level permissions profile controlling tool access categories.

    Maps to the permission system used by
    ``tool_executor._check_permissions()``:

    The canonical session permission categories are exactly the keys of
    ``security.resource_catalog.RESOURCE_CATALOG``:
    ``container | network | filesystem | git | mcp | host_bash | ci |
    credential | visual``.

    - **container**:  Boolean — may the tool spawn containers?
    - **network**:    ``'banned' | 'ask' | 'write' | 'outbound'`` (legacy booleans are accepted)
    - **filesystem**: ``'banned' | 'read' | 'write' | 'ask'``
    - **git**:        ``'banned' | 'read' | 'write' | 'ask' | 'write_on_feature_branch'``
    - **mcp**:        ``'banned' | 'connect' | 'full'``
    - **host_bash**:  ``'banned' | 'ask' | 'allow'`` (supervised host shell access level; the security gate caps the session value by the workspace ceiling)
    - **credential**: ``'banned' | 'use'`` (``use`` injects credential values;
      the retired ``'read'`` level is coerced to ``'banned'``)
    - **visual**:     ``'banned' | 'ask' | 'view'`` (``view`` may invoke the
      visual-render tool; the security gate caps the session value by the
      workspace ceiling)

    The legacy ``system``/``execution`` permission categories and the split
    ``git_read``/``git_write`` grains were removed in the permission-schema
    unification: the git tools (named ``git_read``/``git_write``) gate on the
    single ``git`` category instead.

    **Named-entry-policy vocabulary.**  A grant may also be stored as an ENTRY
    MAP ``{entry: policy}`` (``{"read": "allow", "push": "ask"}``), the shape
    this model now ACCEPTS for every field; ``policy`` is one of
    ``deny`` | ``ask`` | ``allow`` and an absent entry is ``deny``.  Every entry
    map is read by ``security.resource_catalog.normalize_session_grant`` -- the
    SAME reader the store uses -- so an entry name the resource does not
    declare is dropped and an unknown policy becomes ``deny``.
    """

    container: Union[bool, Dict[str, Any]] = Field(
        default=False,
        description='May the tool spawn containers?',
    )
    network: Union[Literal['banned', 'ask', 'write', 'outbound'], Dict[str, Any]] = Field(
        default='banned',
        description='Network access level for the session.',
    )
    filesystem: Union[Literal['banned', 'read', 'write', 'ask'], Dict[str, Any]] = Field(
        default='read',
        description='Filesystem access level for the session.',
    )
    git: Union[
        Literal['banned', 'read', 'write', 'ask', 'write_on_feature_branch'],
        Dict[str, Any],
    ] = Field(
        default='read',
        description='Git operations access level for the session.',
    )
    mcp: Union[Literal['banned', 'connect', 'full'], Dict[str, Any]] = Field(
        default='banned',
        description='MCP server connection access level.',
    )
    host_bash: Union[Literal['banned', 'ask', 'allow'], Dict[str, Any]] = Field(
        default='banned',
        description='Supervised host shell access level.',
    )
    ci: Union[Literal['banned', 'read'], Dict[str, Any]] = Field(
        default='banned',
        description='CI monitoring (read-only) access level.',
    )
    credential: Union[Literal['banned', 'use'], Dict[str, Any]] = Field(
        default='banned',
        description='Credential access level (use = inject values).',
    )
    visual: Union[Literal['banned', 'ask', 'view'], Dict[str, Any]] = Field(
        default='banned',
        description='Visual/render artifact access level (view = may render).',
    )
    ee_solver: Union[Literal['banned', 'use'], Dict[str, Any]] = Field(
        # WRITTEN as the explicit ENTRY MAP (design §1.2: an absent entry is
        # deny).  ``ee_solver`` has NO legacy level ROW in RESOURCE_CATALOG, so
        # the scalar legacy deny token ``'banned'`` was read by
        # ``normalize_session_grant`` as an UNREADABLE value: it denied the
        # resource correctly but logged ``unknown session grant value
        # 'banned' for resource 'ee_solver'`` on EVERY read.  The default is
        # now the explicit deny map over the resource's entries.
        default={'use': 'deny'},
        description='EE solver job access level on the host (use = may start).',
    )

    @field_validator('container', mode='before')
    @classmethod
    def normalize_container_entry_map(cls, value: Any) -> Any:
        """Read the container grant as its entry map ``{use: policy}``.

        The container vocabulary has ONE entry today, so the legacy bool form
        has no widening ambiguity: ``True`` -> ``{use: allow}``, ``False`` ->
        ``{use: deny}``.  Every value is read by
        ``security.resource_catalog.normalize_session_grant`` -- the SINGLE
        reader of a session grant -- so an entry map, a legacy bool and an
        unreadable value are all read exactly as the store reads them.
        """
        return normalize_session_grant('container', value)

    @field_validator('network', mode='before')
    @classmethod
    def coerce_legacy_network_permission(cls, value: Any) -> Any:
        """Accept legacy bool configs while storing network as an access level.

        Older sessions/default configs persisted ``network`` as ``true``/``false``.
        The UI now exposes network as ``write``/``ask``/``banned``.  Without this
        migration, loading old configs fails AgentConfig validation.
        """
        if isinstance(value, bool):
            return 'write' if value else 'banned'
        return value

    @field_validator('credential', mode='before')
    @classmethod
    def coerce_retired_credential_read(cls, value: Any) -> Any:
        """Fold the retired ``credential: 'read'`` level onto ``'banned'``.

        ``read`` listed credential NAMES only and no tool ever gated on it, so
        the level was removed from the catalog.  A stored ``'read'`` must load
        as the deny token instead of failing ``SessionPermissions`` validation
        (which would kill the session), and it never widens to ``'use'``.
        """
        if value == 'read':
            return 'banned'
        return value

    @field_validator(
        'network', 'filesystem', 'git', 'mcp', 'host_bash', 'ci',
        'credential', 'visual', 'ee_solver', mode='before',
    )
    @classmethod
    def normalize_policy_axis_pair(cls, value: Any, info: ValidationInfo) -> Any:
        """Tolerate the nested two-axis pair ``{"level": L, "policy": P}``.

        A legacy stored SCALAR ``"ask"`` is migrated here too, on the grain the
        field name names (``security.permission_axis.migrate_legacy_ask``), so a
        ``SessionPermissions`` built DIRECTLY behaves exactly like one built
        through ``coerce_session_permissions``: the prompt survives, the level
        never widens, and a grain whose ladder has no ``ask`` tier (or an
        unknown grain) is left untouched so it fails closed on the grain's deny
        token instead of being read as an implied grant.

        The policy axis is CARRIED, not flattened: a policy of ``allow``
        re-serialises to the flat scalar (``to_wire``), so only ``ask`` stays
        nested -- the prompt the session asked for.  A ``deny`` policy carries
        no authority, so it collapses to the grain's deny token.  An
        unreadable pair fails closed: the ``ValueError`` makes validation
        raise rather than guess a level.
        """
        if _is_entry_map(info.field_name, value):
            # The canonical ENTRY MAP ``{entry: policy}``.  It is read by the
            # SINGLE session-grant reader the store uses, so the model and the
            # store can never disagree about what a stored grant means.
            return normalize_session_grant(info.field_name, value)
        value = permission_axis.migrate_legacy_ask(info.field_name, value)
        if not isinstance(value, dict):
            return value
        try:
            level, policy = permission_axis.parse_permission(value)
        except permission_axis.InvalidPermissionError as exc:
            raise ValueError(str(exc)) from exc
        level = permission_axis.effective_level(level, policy)
        if policy == permission_axis.POLICY_DENY:
            policy = permission_axis.POLICY_ALLOW
        return permission_axis.to_wire(level, policy)

    def to_dict(self) -> Dict[str, Any]:
        """Return permissions as a plain dict (for JSON serialization)."""
        return self.model_dump()

    model_config = ConfigDict()


# ── Permission coercion ─────────────────────────────────────────────────────
# Coerce raw permission dicts into safe values, rejecting invalid keys
# and levels.  Used at session load and config translation boundaries.

# The canonical session-grant vocabulary lives in ``security.resource_catalog``
# (``RESOURCE_CATALOG``); the constants below are thin derived views of it, so
# the session-permission surface can never drift from the catalog.
#
# ``VALID_PERMISSION_LEVELS`` mirrors the ``filesystem`` scale; "full" is
# intentionally excluded — it is not a valid mode for the Docker security gate
# and should not be settable from the UI.  ``write_on_feature_branch`` is a
# git-only level ("commit only on feature branches"; the security gate maps it
# to a write-restricted git grant).  It must NOT leak into the other
# VALID_PERMISSION_LEVELS consumers (filesystem/network), so ``git`` uses the
# full canonical git tuple below.
VALID_PERMISSION_LEVELS = tuple(RESOURCE_CATALOG["filesystem"])
GIT_PERMISSION_LEVELS = tuple(RESOURCE_CATALOG["git"])
# Canonical permission categories: exactly the ``RESOURCE_CATALOG`` keys
# (container, network, filesystem, git, mcp, host_bash, ci, credential,
# visual). The legacy
# ``system``/``execution`` categories and the split ``git_read``/``git_write``
# grains no longer exist as permission resources.
PERMISSION_SCHEMA: Dict[str, tuple] = {
    key: tuple(levels) for key, levels in RESOURCE_CATALOG.items()
}
# Out-of-the-box session grants -- the SINGLE owner of permission defaults,
# published to the JS boundary via ``GET /api/permission-defaults`` (see
# ``web_ui.backend.server``).  ``SAFE_DEFAULTS`` is keyed off
# ``RESOURCE_CATALOG`` so its key set can never drift from the canonical
# resource keys, and each value is a member of that resource's scale.  This
# owner is authoritative: ``agent.config.resource_catalog`` residual literals
# and the JS boot-fallback literal in ``web_ui/frontend/src/store/useStore.js``
# must agree with it (pinned by ``tests/test_safe_defaults_single_owner.py``).
# ``network`` defaults to ``"banned"`` (fail-closed): outbound access is
# opt-in, never granted by default.
_SAFE_DEFAULT_LEVELS: Dict[str, Any] = {
    "container": False,
    "filesystem": "read",
    "git": "read",
    "host_bash": "banned",
    "mcp": "banned",
    "network": "banned",
    "ci": "banned",
    "credential": "banned",
    "visual": "banned",
}


def _safe_default_entry_map(resource: str) -> Dict[str, str]:
    """The EXPLICIT entry map for *resource*'s out-of-the-box session grant.

    The default is WRITTEN as the canonical ``{entry: policy}`` map (design
    §1.2: an absent entry is deny and defaults are written explicitly), read
    through the SAME ``normalize_session_grant`` the store uses, so the
    published default and the enforced grant can never disagree.
    """
    legacy = _SAFE_DEFAULT_LEVELS.get(resource)
    if legacy is None:
        # ``ee_solver`` has no legacy level ROW in ``RESOURCE_CATALOG`` (it
        # never had a level of its own), so its safe default is written as
        # the explicit deny map over its entries.
        return _deny_entries(resource)
    return normalize_session_grant(resource, legacy)


SAFE_DEFAULTS: Dict[str, Dict[str, str]] = {
    key: _safe_default_entry_map(key) for key in ENTRY_VOCAB
}

#: Workspace permission CEILING written EXPLICITLY by the fresh-workspace
#: seeder (``thoughtmachine.workspace_capabilities.ensure_workspace_dirs``)
#: into a new ``config.json['permissions']``.  The ceiling is BINARY (design
#: §4), so this map is NOT :data:`SAFE_DEFAULTS` (whose values are SESSION
#: LEVELS): feeding ``git: "read"`` in here would be read by
#: ``permission_axis.normalize_ceiling`` as an inexpressible BOUND and would
#: DENY the grain for every fresh workspace.  A fresh workspace therefore
#: PERMITS the grains whose read-only default lives on the session axis
#: (git, filesystem) and DENIES every other grain -- the binary ceiling base
#: (``agent.config.workspace_purpose._BINARY_CEILING_DEFAULTS``) -- rather
#: than left with no ``permissions`` key -- an absent key and an explicit
#: ``{}`` are indistinguishable and both fail closed in the gate.
FRESH_WORKSPACE_DEFAULT_PERMISSIONS: Dict[str, Any] = {
    key: key in ("git", "filesystem") for key in RESOURCE_CATALOG
}


def coerce_session_permissions(
    raw_perms: Any,
    schema: Optional[Dict[str, tuple]] = None,
    defaults: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Validate and coerce a raw session permissions dict.

    Any unknown key or invalid value is replaced with its safe default.
    If ``raw_perms`` is not a dict, returns the safe default map.

    Every value is returned as the canonical ENTRY MAP ``{entry: policy}``
    (design §1.2: an absent entry is deny, and defaults are WRITTEN
    explicitly), read through ``normalize_session_grant`` -- the SINGLE
    session-grant reader the store uses.  A legacy scalar level, a legacy
    two-axis pair ``{level, policy}`` and an entry map are all read by that
    one reader, so a coerced grant can never mean two different things.

    Args:
        raw_perms: The raw permissions dict (e.g. from a WebSocket message
                   or a persisted session file).
        schema: Allowed legacy LEVELS per key.  Defaults to ``PERMISSION_SCHEMA``.
        defaults: Fallback values.  Defaults to ``SAFE_DEFAULTS``.

    Returns:
        A cleaned dict safe for use as ``SessionPermissions`` fields.
    """
    if schema is None:
        schema = PERMISSION_SCHEMA
    if defaults is None:
        defaults = SAFE_DEFAULTS

    # Every canonical resource is emitted -- including the entry-only
    # vocabulary (``ee_solver``) that has no legacy level row at all.
    keys: List[str] = list(schema) + [
        key for key in ENTRY_VOCAB if key not in schema
    ]
    default_grants: Dict[str, Dict[str, str]] = {
        key: normalize_session_grant(key, defaults.get(key)) for key in keys
    }

    if not isinstance(raw_perms, dict):
        return {key: dict(grant) for key, grant in default_grants.items()}

    cleaned: Dict[str, Any] = {}
    for key in keys:
        valid_values = schema.get(key, ())
        value = raw_perms.get(key)
        if _is_entry_map(key, value):
            # The canonical ENTRY MAP: per-entry validated by the SINGLE
            # session-grant reader.  A map whose every entry was dropped
            # grants nothing, so it is written as the explicit deny map
            # rather than as an empty mapping.
            grant = normalize_session_grant(key, value)
            cleaned[key] = grant if grant else _deny_entries(key)
            continue
        # A legacy stored scalar ``"ask"`` is a LEVEL, not a policy: migrate it
        # to the (lowest non-banned tier, policy=ask) pair BEFORE the validity
        # check, so the prompt survives storage and the level never widens.
        value = permission_axis.migrate_legacy_ask(key, value)
        if isinstance(value, dict):
            # The nested two-axis form is read by ``security.permission_axis``
            # (the SINGLE parser) and the POLICY SURVIVES into the cleaned
            # value through ``to_wire`` -- ``allow`` re-serialises FLAT (so
            # only ``ask`` stays nested).
            try:
                level, policy = permission_axis.parse_permission(value)
            except permission_axis.InvalidPermissionError:
                cleaned[key] = dict(default_grants[key])
                continue
            level = permission_axis.effective_level(level, policy)
            if level not in valid_values:
                cleaned[key] = dict(default_grants[key])
                continue
            if policy == permission_axis.POLICY_DENY or not isinstance(level, str):
                # A deny policy carries no authority past the deny token, and a
                # boolean grain's level has no string ladder to prompt on.
                cleaned[key] = normalize_session_grant(key, level)
                continue
            cleaned[key] = normalize_session_grant(
                key, permission_axis.to_wire(level, policy)
            )
            continue
        if value in valid_values:
            cleaned[key] = normalize_session_grant(key, value)
        else:
            cleaned[key] = dict(default_grants[key])
    return cleaned


@dataclass(frozen=True)
class EntryPolicyDecision:
    """The verdict of ONE declared ``resource:entry`` check (design §4).

    ``layer`` names the layer that produced the verdict: ``"vocab"``,
    ``"ceiling"``, ``"host_switch"`` or ``"entry_policy"`` (the last one also
    names a PERMIT -- it is the layer that decided).

    ``allowed`` is the verdict for the call WITHOUT any prompt having been
    answered, so an ``ask`` entry policy is ``allowed=False, prompt=True``: a
    caller MUST NOT read ``allowed=False`` as final while ``prompt`` is True --
    it must ask the user first, and only then permit.  Reading ``allowed``
    alone can therefore never turn an ``ask`` into a silent permit.
    """

    allowed: bool
    prompt: bool
    layer: str
    reason: str


def evaluate_entry_policy(
    resource: str,
    entry: str,
    session_grant: Mapping,
    ceiling: Mapping,
    *,
    is_worker: bool,
    host_switch_ok: Optional[bool] = None,
    host_gate_required: bool = False,
) -> EntryPolicyDecision:
    """Decide ONE declared ``resource:entry`` against every authority layer.

    PURE: every authority input arrives as an argument (the session grant map,
    the binary workspace ceiling map, the worker flag, the host switch), so
    nothing global is read, and no layer can consult another resource's -- or
    another entry's -- grant.

    Four layers, evaluated IN ORDER; the FIRST refusal wins and is NAMED in
    ``layer`` (design §4):

    1. ``vocab`` — the resource and the entry must both exist in
       :data:`security.resource_catalog.ENTRY_VOCAB`.  An unknown resource or
       an unknown entry is refused and NEVER prompts.
    2. ``ceiling`` — the workspace ceiling is BINARY per resource: anything
       but ``True`` refuses, with NO prompt (a prompt that can only be
       answered "no" is a false affordance).
    3. ``host_switch`` — evaluated only for ``host_bash`` or when the caller
       marks ``host_gate_required`` (the resource is placed on the host).
       The workspace ``allow_host_resources`` switch is its OWN gate and has
       NO ask path: a false switch refuses, never prompts.  ``host_switch_ok``
       is the caller's READING of that switch, passed in explicitly (this
       function never reads it).  ``None`` means no reading was supplied and
       REFUSES (fail closed): a gate that cannot be shown to be open is shut.
    4. ``entry_policy`` — the entry's own three-way policy, read through
       :func:`security.resource_catalog.normalize_session_grant` (THE single
       session-grant reader): ``allow`` permits, ``deny`` refuses, ``ask``
       sets ``prompt`` and REFUSES in worker context.  An absent entry, and an
       absent resource, are DENY.

    No entry implies another in EITHER direction: ``git:commit_all_branches``
    at ``allow`` does not permit a ``git:commit_on_feature_branches`` call.
    """
    # ── 1. VOCABULARY (fail closed, never prompts) ────────
    entries = ENTRY_VOCAB.get(resource) if isinstance(resource, str) else None
    if entries is None:
        return EntryPolicyDecision(
            allowed=False,
            prompt=False,
            layer="vocab",
            reason=f"Unknown resource '{resource}' (not in ENTRY_VOCAB).",
        )
    if not isinstance(entry, str) or entry not in entries:
        return EntryPolicyDecision(
            allowed=False,
            prompt=False,
            layer="vocab",
            reason=(
                f"Unknown entry '{entry}' for resource '{resource}' "
                f"(valid entries: {', '.join(entries)})."
            ),
        )

    # ── 2. WORKSPACE CEILING (binary per resource; never prompts) ──────
    if ceiling.get(resource) is not True:
        return EntryPolicyDecision(
            allowed=False,
            prompt=False,
            layer="ceiling",
            reason=(
                f"{resource}:{entry} refused by the workspace ceiling "
                f"({resource} is not allowed in this workspace)."
            ),
        )

    # ── 3. HOST-EXECUTION SWITCH (its own gate; no ask path) ────────
    if (resource == "host_bash" or host_gate_required) and host_switch_ok is not True:
        return EntryPolicyDecision(
            allowed=False,
            prompt=False,
            layer="host_switch",
            reason=(
                f"{resource}:{entry} refused: host execution is disabled for "
                f"this workspace (allow_host_resources=false)."
            ),
        )

    # ── 4. SESSION ENTRY POLICY (absent = deny) ────────────────
    grant = normalize_session_grant(resource, session_grant.get(resource))
    policy = grant.get(entry, "deny")
    if policy == "allow":
        return EntryPolicyDecision(
            allowed=True,
            prompt=False,
            layer="entry_policy",
            reason=f"{resource}:{entry} is allowed by the session entry policy.",
        )
    if policy == "ask":
        # ── RULING (design §10.4): a stored 'ask' on an entry whose
        # ask_meaningful is false (host_bash, container, ee_solver) is NOT
        # promptable — no prompt may ever be shown for it, so it REFUSES.
        # Storing 'ask' stays allowed; it simply cannot be honoured.
        if entries[entry].get("ask_meaningful") is False:
            return EntryPolicyDecision(
                allowed=False,
                prompt=False,
                layer="entry_policy",
                reason=(
                    f"{resource}:{entry} is set to 'ask' but ask is not "
                    f"meaningful for this entry (ask_meaningful:false) — no "
                    f"prompt can be shown for it; refused."
                ),
            )
        if is_worker:
            return EntryPolicyDecision(
                allowed=False,
                prompt=False,
                layer="entry_policy",
                reason=(
                    f"{resource}:{entry} is set to 'ask' — requires interactive "
                    f"approval; not available in worker context."
                ),
            )
        return EntryPolicyDecision(
            allowed=False,
            prompt=True,
            layer="entry_policy",
            reason=(
                f"{resource}:{entry} is set to 'ask' — the user must approve "
                f"this call before it may proceed."
            ),
        )
    return EntryPolicyDecision(
        allowed=False,
        prompt=False,
        layer="entry_policy",
        reason=f"{resource}:{entry} is denied by the session entry policy.",
    )


def resolve_security_prompt(request_id: str, approved: bool, remember: bool = False) -> None:
    """Resolve a pending security prompt with the user's decision.

    Args:
        request_id: The request ID returned by the security prompt event.
        approved: Whether the user approved the action.
        remember: Whether to remember this decision for future prompts.
    """
    global _pending_security_requests
    with _pending_requests_lock:
        q = _pending_security_requests.pop(request_id, None)
    if q is not None:
        q.put({'approved': approved, 'remember': remember})


def set_logger(logger: Optional[Any]) -> None:
    """Set the global logger for security module."""
    global _logger
    _logger = logger


def _safe_log(level: str, message: str) -> None:
    """Log *message* via the injected logger, tolerating partial logger interfaces.

    ``set_logger`` accepts any object, and ``agent.core.agent`` injects the
    agent's ``_AgentLogger``, which exposes ``log_*`` helpers but NOT the
    stdlib ``info`` / ``warning`` / ``debug`` / ``error`` interface. Never
    assume that interface here -- a logging statement must never raise.
    """
    if not _logger or not LOGGING_AVAILABLE:
        return
    fn = getattr(_logger, level, None)
    if callable(fn):
        fn(message)


def _redact_sensitive_data(data: Any) -> Any:
    """
    Redact potentially sensitive data from log entries.
    Currently redacts API keys and tokens.
    """
    if isinstance(data, dict):
        redacted = {}
        for key, value in data.items():
            # Redact keys that look like secrets
            key_lower = str(key).lower()
            if any(secret_word in key_lower for secret_word in ['key', 'token', 'secret', 'password', 'auth']):
                redacted[key] = '***REDACTED***'
            else:
                redacted[key] = _redact_sensitive_data(value)
        return redacted
    elif isinstance(data, list):
        return [_redact_sensitive_data(item) for item in data]
    elif isinstance(data, str):
        # Don't redact strings here as they might be part of paths, etc.
        return data
    else:
        return data


def _match_blocked_workspace_path(rel_path: str) -> Optional[str]:
    """Return the deny-list entry matching a workspace-relative path, or None.

    Matching is component-aware against the FIRST path components of the
    relative path (never a naive substring):

    - Multi-component entries (``.git/config``) match the path itself or
      anything beneath it: ``.git/config`` (the file) and
      ``.git/config/anything-below`` (structural prefix match).
    - Single-component entries match the path itself, anything beneath it as
      a directory (``.ssh`` -> ``.ssh/config``), and dotfile variants
      (``.env`` -> ``.env.local``; the separator must be a dot, so ``.env2``
      does NOT match).
    - Everything else stays unblocked: ``not-really-.env``, ``.gitignore``,
      ``.git/refs/heads/main``, ``.git/hooks/pre-commit``, ``src/main.py``.
    """
    if not rel_path:
        return None
    # Normalize separators so matching is platform-independent.
    rel_norm = rel_path.replace(os.sep, "/").lstrip("/")
    for entry in WORKSPACE_BLOCKED_PATH_PREFIXES:
        if "/" in entry:
            # Directory-prefix entry: match the entry or anything below it.
            if rel_norm == entry or rel_norm.startswith(entry + "/"):
                return entry
        else:
            # Single-component entry: exact file, directory beneath it, or
            # dotfile variant (".env" -> ".env.local", but not ".env2").
            if (
                rel_norm == entry
                or rel_norm.startswith(entry + "/")
                or rel_norm.startswith(entry + ".")
            ):
                return entry
    return None


def _vault_contains(path: str) -> bool:
    """Return True when *path* is the vault root or lives BENEATH it.

    Component-aware, not a bare ``str.startswith``: the target is compared with
    ``os.path.relpath`` against both the raw and the resolved ``VAULT_ROOT``,
    exactly as the workspace boundary in :func:`validate_path` is.  A sibling
    directory that merely shares the vault's string prefix
    (``~/.thoughtmachine-evil``) is therefore NOT vault material, while every
    path inside ``~/.thoughtmachine`` still is.
    """
    candidates: List[str] = []
    for candidate in (VAULT_ROOT, ):
        if candidate and candidate not in candidates:
            candidates.append(candidate)
    try:
        vault_root_resolved = os.path.realpath(VAULT_ROOT)
    except Exception:
        vault_root_resolved = None
    if vault_root_resolved and vault_root_resolved not in candidates:
        candidates.append(vault_root_resolved)

    for root in candidates:
        try:
            rel = os.path.relpath(path, root)
        except ValueError:
            # Different drives (Windows): cannot be beneath this root.
            continue
        if rel == os.curdir:
            return True
        if not rel.startswith("..") and not os.path.isabs(rel):
            return True
    return False


def validate_path(path: str, mode: str = 'read', workspace_path: Optional[str] = None) -> str:
    """
    Validate that a given path is within the allowed workspace.

    Args:
        path: The path to validate (can be relative or absolute)
        mode: Access mode ('read', 'write', etc.) for logging
        workspace_path: Root directory for file operations. If None, no restrictions.

    Returns:
        Absolute normalized path if valid.

    Raises:
        PathOutsideWorkspaceError: If path is outside workspace.
        ValueError: For invalid inputs.
    """
    original_path = path

    # ── REJECT NULL BYTES ─────────────────────────────────────────────────
    # Null bytes in paths can cause silent truncation on some OSes, bypassing
    # path validation. Always reject them early.
    if '\x00' in path:
        _log_security_event(
            event_type=LogEventType.SECURITY_VIOLATION if LOGGING_AVAILABLE else None,
            message=f"Rejected path containing null byte: '{original_path}'",
            level=LogLevel.WARNING if LOGGING_AVAILABLE else logging.WARNING,
            data={
                "path": original_path,
                "reason": "null_byte_in_path"
            }
        )
        raise ValueError(f"Path contains null byte: '{original_path}'")

    # If workspace_path is provided, treat relative paths as relative to workspace_path
    if workspace_path and not os.path.isabs(path):
        # Join with workspace_path
        path = os.path.join(workspace_path, path)

    # First, get absolute path of the requested location (without following symlinks)
    try:
        requested_abs = os.path.abspath(path)
    except Exception as e:
        raise ValueError(f"Invalid path '{original_path}': {e}")    
    # Use requested_abs as the path to validate
    target_abs = requested_abs

    # ── BLOCK VAULT COMPARTMENTS ──────────────────────────────────────────
    # Never allow file tools to access ~/.thoughtmachine/ or its subdirectories
    # If the path itself is directly under ~/.thoughtmachine/, block it.
    # Component-aware: a sibling of the vault is not the vault.
    if _vault_contains(requested_abs):
        # Check each blocked subdirectory
        blocked_reason = None
        for subdir in VAULT_BLOCKED_SUBDIRS:
            subdir_path = os.path.join(VAULT_ROOT, subdir)
            try:
                resolved_subdir = os.path.realpath(subdir_path)
            except Exception:
                resolved_subdir = subdir_path
            if requested_abs.startswith(resolved_subdir) or requested_abs.startswith(subdir_path):
                blocked_reason = subdir
                break
        if blocked_reason is None:
            # Path is in ~/.thoughtmachine/ but not in a known blocked subdir — still block
            blocked_reason = "vault_root"
        _log_security_event(
            event_type=LogEventType.SECURITY_VIOLATION if LOGGING_AVAILABLE else None,
            message=f"Blocked vault access attempt: '{original_path}' (compartment: {blocked_reason})",
            level=LogLevel.WARNING if LOGGING_AVAILABLE else logging.WARNING,
            data={
                "path": original_path,
                "resolved_path": requested_abs,
                "reason": f"vault_blocked:{blocked_reason}"
            }
        )
        raise PathOutsideWorkspaceError(f"Access to vault compartment '{blocked_reason}' is blocked: '{original_path}'")

    # If no workspace restriction, return canonical path if possible.
    #
    # NOTE: this branch used to return here, BEFORE the post-resolution vault
    # re-check further down -- so a caller that cannot name a workspace root
    # (``ToolBase._validate_path`` with ``resolved_ws=None``) got a symlink's
    # resolved vault target back unexamined.  EVERY return path now runs the
    # vault re-check, and a target that cannot be resolved is REFUSED (fail
    # closed) rather than handed back unverified.
    if not workspace_path:
        try:
            resolved_no_ws = os.path.realpath(target_abs)
        except Exception as e:
            _log_security_event(
                event_type=LogEventType.SECURITY_VIOLATION if LOGGING_AVAILABLE else None,
                message=f"Refused unresolvable path: '{original_path}' ({e})",
                level=LogLevel.WARNING if LOGGING_AVAILABLE else logging.WARNING,
                data={
                    "path": original_path,
                    "resolved_path": target_abs,
                    "reason": "vault_recheck_unresolved"
                }
            )
            raise PathOutsideWorkspaceError(
                f"Access denied: '{original_path}' could not be resolved, so the "
                f"vault barrier cannot be applied"
            )

        # ── RE-CHECK VAULT AFTER SYMLINK RESOLUTION (no-workspace branch) ──
        # Same rule as the workspace branch below: the resolved target may be
        # a vault file reached through a workspace symlink.
        if _vault_contains(resolved_no_ws):
            _log_security_event(
                event_type=LogEventType.SECURITY_VIOLATION if LOGGING_AVAILABLE else None,
                message=f"Blocked vault access via symlink: '{original_path}' resolves to '{resolved_no_ws}'",
                level=LogLevel.WARNING if LOGGING_AVAILABLE else logging.WARNING,
                data={
                    "path": original_path,
                    "resolved_path": resolved_no_ws,
                    "symlink_target": target_abs,
                    "reason": "vault_blocked_via_symlink"
                }
            )
            raise PathOutsideWorkspaceError(
                f"Access to vault via symlink is blocked: '{original_path}' -> '{resolved_no_ws}'"
            )

        return resolved_no_ws

    workspace_abs = os.path.abspath(workspace_path)
    workspace_abs = os.path.realpath(workspace_abs)
    
    # Ensure target is within workspace
    try:
        target_rel = os.path.relpath(target_abs, workspace_abs)
    except ValueError:
        # Paths are on different drives (Windows)
        _log_security_event(
            event_type=LogEventType.SECURITY_VIOLATION if LOGGING_AVAILABLE else None,
            message=f"Path violation attempt: '{original_path}' is outside workspace '{workspace_abs}' (different drive)",
            level=LogLevel.WARNING if LOGGING_AVAILABLE else logging.WARNING,
            data={
                "path": original_path,
                "resolved_path": target_abs,
                "workspace": workspace_abs,
                "mode": mode,
                "reason": "different_drive"
            }
        )
        raise PathOutsideWorkspaceError(f"Path {original_path} is outside workspace {workspace_abs}")
    
    # Check for directory traversal attempts
    if target_rel.startswith("..") or os.path.isabs(target_rel):
        _log_security_event(
            event_type=LogEventType.SECURITY_VIOLATION if LOGGING_AVAILABLE else None,
            message=f"Path violation attempt: '{original_path}' resolves to outside workspace '{workspace_abs}'",
            level=LogLevel.WARNING if LOGGING_AVAILABLE else logging.WARNING,
            data={
                "path": original_path,
                "resolved_path": target_abs,
                "workspace": workspace_abs,
                "mode": mode,
                "relative_path": target_rel,
                "reason": "traversal"
            }
        )
        raise PathOutsideWorkspaceError(f"Path {original_path} is outside workspace {workspace_abs}")

    # ── BLOCK SENSITIVE WORKSPACE-INTERNAL PATHS ──────────────────────────
    # Even inside the workspace, deny file-tool access to git hook/config
    # files, ssh keys, and env/secret files. Matching is component-aware
    # against the FIRST path components of the workspace-relative path (see
    # _match_blocked_workspace_path) — never a naive substring.
    blocked_entry = _match_blocked_workspace_path(target_rel)
    if blocked_entry:
        _log_security_event(
            event_type=LogEventType.SECURITY_VIOLATION if LOGGING_AVAILABLE else None,
            message=(
                f"Blocked sensitive workspace path: '{original_path}' "
                f"(relative: '{target_rel}', blocked entry: '{blocked_entry}')"
            ),
            level=LogLevel.WARNING if LOGGING_AVAILABLE else logging.WARNING,
            data={
                "path": original_path,
                "resolved_path": target_abs,
                "workspace": workspace_abs,
                "mode": mode,
                "relative_path": target_rel,
                "blocked_entry": blocked_entry,
                "reason": "workspace_blocked_path"
            }
        )
        raise PathOutsideWorkspaceError(
            f"Path '{original_path}' is blocked: workspace-relative path "
            f"'{target_rel}' matches blocked entry '{blocked_entry}'"
        )

    # Try to get canonical path (following symlinks) for return value
    canonical_abs = target_abs
    try:
        canonical_abs = os.path.realpath(target_abs)
    except Exception:
        # Broken symlink or other issue - keep the absolute path
        pass

    # ── RE-CHECK VAULT AFTER SYMLINK RESOLUTION ──────────────────────────
    # A symlink inside the workspace may point to a vault file. Even though
    # the symlink itself passed the vault check, the resolved target must not
    # be in the vault.
    if canonical_abs != target_abs:
        # Symlink was resolved — check if target is in vault
        try:
            canonical_resolved = os.path.realpath(canonical_abs)
        except Exception:
            canonical_resolved = canonical_abs
        if _vault_contains(canonical_resolved):
            _log_security_event(
                event_type=LogEventType.SECURITY_VIOLATION if LOGGING_AVAILABLE else None,
                message=f"Blocked vault access via symlink: '{original_path}' resolves to '{canonical_resolved}'",
                level=LogLevel.WARNING if LOGGING_AVAILABLE else logging.WARNING,
                data={
                    "path": original_path,
                    "resolved_path": canonical_resolved,
                    "symlink_target": canonical_abs,
                    "reason": "vault_blocked_via_symlink"
                }
            )
            raise PathOutsideWorkspaceError(f"Access to vault via symlink is blocked: '{original_path}' -> '{canonical_resolved}'")

        # ── RE-CHECK WORKSPACE BOUNDARY AFTER SYMLINK RESOLUTION ──────────
        # A symlink inside the workspace may resolve to a location OUTSIDE the
        # workspace. The pre-resolution checks only saw the symlink's own
        # location, so re-verify the resolved target against the boundary.
        try:
            canonical_rel = os.path.relpath(canonical_resolved, workspace_abs)
        except ValueError:
            # Paths on different drives (Windows) -> outside the workspace
            canonical_rel = ".."
        if canonical_rel.startswith("..") or os.path.isabs(canonical_rel):
            _log_security_event(
                event_type=LogEventType.SECURITY_VIOLATION if LOGGING_AVAILABLE else None,
                message=(
                    f"Path violation attempt via symlink: '{original_path}' "
                    f"resolves to '{canonical_resolved}' outside workspace '{workspace_abs}'"
                ),
                level=LogLevel.WARNING if LOGGING_AVAILABLE else logging.WARNING,
                data={
                    "path": original_path,
                    "resolved_path": canonical_resolved,
                    "symlink_target": canonical_abs,
                    "workspace": workspace_abs,
                    "mode": mode,
                    "reason": "outside_workspace_via_symlink"
                }
            )
            raise PathOutsideWorkspaceError(
                f"Path {original_path} is outside workspace {workspace_abs} "
                f"(resolved symlink target '{canonical_resolved}')"
            )

        # Also re-check the deny list against the resolved path, so a symlink
        # cannot smuggle access to a blocked file that lives inside the
        # workspace (e.g. a link named 'notes' -> workspace/.env).
        resolved_blocked = _match_blocked_workspace_path(canonical_rel)
        if resolved_blocked:
            _log_security_event(
                event_type=LogEventType.SECURITY_VIOLATION if LOGGING_AVAILABLE else None,
                message=(
                    f"Blocked sensitive workspace path via symlink: '{original_path}' "
                    f"resolves to '{canonical_resolved}' (blocked entry: '{resolved_blocked}')"
                ),
                level=LogLevel.WARNING if LOGGING_AVAILABLE else logging.WARNING,
                data={
                    "path": original_path,
                    "resolved_path": canonical_resolved,
                    "symlink_target": canonical_abs,
                    "workspace": workspace_abs,
                    "mode": mode,
                    "blocked_entry": resolved_blocked,
                    "reason": "workspace_blocked_path_via_symlink"
                }
            )
            raise PathOutsideWorkspaceError(
                f"Path '{original_path}' is blocked: resolved symlink target "
                f"'{canonical_resolved}' matches blocked entry '{resolved_blocked}'"
            )

    # Log successful access
    try:
        file_size = os.path.getsize(canonical_abs) if os.path.exists(canonical_abs) and os.path.isfile(canonical_abs) else None
    except Exception:
        file_size = None
    
    _log_security_event(
        event_type=LogEventType.FILE_ACCESS if LOGGING_AVAILABLE else None,
        message=f"File access allowed: {mode} on '{original_path}'",
        level=LogLevel.INFO if LOGGING_AVAILABLE else logging.INFO,
        data={
            "path": original_path,
            "resolved_path": canonical_abs,
            "workspace": workspace_abs,
            "operation": mode,
            "size_bytes": file_size
        }
    )
    
    return canonical_abs


# Imported here (still module-level, before setup_docker_sandbox's def-time
# default). Imported from thoughtmachine.timeout_constants (a dependency-free
# module; the thoughtmachine package imports nothing) rather than
# agent.config.timeout_constants, because importing agent.config at module
# level used to pull in agent.config.models -> tools ->
# tools.docker_code_runner -> back into this module while it was still
# initializing — a circular import that silently dropped DockerCodeRunner
# from TOOL_CLASSES.
from thoughtmachine.timeout_constants import IDLE_TIMEOUT_SECONDS


def setup_docker_sandbox(
    image: str,
    workspace_path: str,
    network: str = "none",
    mem_limit: str = "512m",
    cpu_quota: int = 50000,
    force_rebuild: bool = False,
    idle_timeout: int = IDLE_TIMEOUT_SECONDS
) -> 'DockerExecutor':
    """
    Set up a Docker sandbox container using the centralized DockerExecutor.
    
    Args:
        image: Docker image name
        workspace_path: Host workspace path to mount
        network: Network mode ('none', 'host', 'bridge', etc.)
        mem_limit: Memory limit (e.g., '512m', '1g')
        cpu_quota: CPU quota in microseconds
        force_rebuild: Force rebuild of the Docker image
        idle_timeout: Seconds of inactivity before container can be stopped
    
    Returns:
        DockerExecutor instance with security constraints applied.
    
    Raises:
        DockerSetupError: If container setup fails.
    """
    try:
        # Import DockerExecutor (lazy import to avoid circular dependencies)
        import sys
        import os
        import importlib
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import infra.containers.executor as docker_executor
        DockerExecutor = importlib.reload(docker_executor).DockerExecutor
    except ImportError as e:
        raise DockerSetupError(f"Could not import DockerExecutor: {e}")
    
    try:
        executor = DockerExecutor(
            workspace_path=workspace_path,
            image=image,
            network=network,
            mem_limit=mem_limit,
            cpu_quota=cpu_quota,
            force_rebuild=force_rebuild,
            idle_timeout=idle_timeout
        )
        audit_event("SECURITY_SETUP_DOCKER", f"workspace={workspace_path} network_passed={network}")
        network_mode, workspace_mode = executor._compute_container_config()
        container_name = docker_executor.build_container_name(
            workspace_path,
            docker_executor.LIFECYCLE_PERSISTENT,
            network_mode=network_mode,
            workspace_mode=workspace_mode,
        )
        _log_docker_sandbox_event(
            container_id="<lazy>",
            container_name=container_name,
            image=image,
            command=[],
            action="setup",
            status="ready"
        )
        return executor
    except Exception as e:
        raise DockerSetupError(f"Failed to create DockerExecutor: {e}")




def _log_security_event(
    event_type: Optional[Any],
    message: str,
    level: Any,
    data: Dict[str, Any]
) -> None:
    """
    Log a security-related event using the global logger if available.
    Redacts sensitive data before logging.
    """
    if log is None or not LOGGING_AVAILABLE:
        # Fallback to standard logging
        # Convert level to integer logging level
        if hasattr(level, 'value'):
            # LogLevel enum with string value
            level_str = level.value
            level_map = {
                "DEBUG": logging.DEBUG,
                "INFO": logging.INFO,
                "WARNING": logging.WARNING,
                "ERROR": logging.ERROR,
                "CRITICAL": logging.CRITICAL
            }
            log_level = level_map.get(level_str, logging.INFO)
        else:
            # Assume level is already an integer (logging constant)
            log_level = level
        logging.getLogger(__name__).log(log_level, message)
        return
    
    # Redact sensitive data
    redacted_data = _redact_sensitive_data(data)

    try:
        # Use unified logging facade
        if log is not None:
            # Convert level to string if needed
            level_str = level.value if hasattr(level, 'value') else str(level)
            # Map to appropriate tag
            tag = "security.operation"
            log(level_str, tag, message, redacted_data, event_type)
        elif _logger is not None and hasattr(_logger, '_log_event'):
            # Fallback to old logger if available
            _logger._log_event(
                event_type=event_type,
                level=level,
                message=message,
                data=redacted_data
            )
    except Exception as e:
        # Don't let logging failures break security operations
        logging.getLogger(__name__).error(f"Failed to log security event: {e}")


def _log_docker_sandbox_event(
    container_id: str,
    container_name: str,
    image: str,
    command: List[str],
    action: str,
    status: str
) -> None:
    """Log Docker sandbox creation/start event."""
    _log_security_event(
        event_type=LogEventType.DOCKER_SANDBOX if LOGGING_AVAILABLE else None,
        message=f"Docker sandbox {action}: container {container_id}",
        level=LogLevel.INFO if LOGGING_AVAILABLE else logging.INFO,
        data={
            "container_id": container_id,
            "container_name": container_name,
            "image": image,
            "command": command,
            "action": action,
            "status": status
        }
    )


# ============================================================================
# Capability Resolution (replaces deprecated CapabilityRegistry)
# ============================================================================


def _get_tool_capabilities(tool_name: str) -> List[str]:
    """
    Resolve required capabilities for a tool by inspecting its class.

    Falls back to an empty list if the tool class cannot be found.
    This function replaces the deprecated ``CapabilityRegistry`` class.
    """
    try:
        from tools import SIMPLIFIED_TOOL_CLASSES
        for tool_cls in SIMPLIFIED_TOOL_CLASSES:
            if tool_cls.__name__ == tool_name:
                return getattr(tool_cls, 'requires_capabilities', [])
    except ImportError:
        pass
    return []

def _log_capability_check(
    agent_id: str,
    tool_name: str,
    required_capabilities: List[str],
    granted: bool,
    reason: str = "",
    data: Optional[Dict[str, Any]] = None
) -> None:
    """
    Log a capability check event.
    """
    log_data = {
        "agent_id": agent_id,
        "tool": tool_name,
        "required_capabilities": required_capabilities,
        "granted": granted,
        "reason": reason
    }
    if data:
        log_data.update(data)
    
    _log_security_event(
        event_type=LogEventType.CAPABILITY_CHECK if LOGGING_AVAILABLE else None,
        message=f"Capability check for {tool_name}: {'granted' if granted else 'denied'} (reason: {reason})",
        level=LogLevel.INFO if LOGGING_AVAILABLE else logging.INFO,
        data=log_data
    )


def _ensure_security_response_handler() -> None:
    """Ensure the security response handler is registered with the event bus."""
    if not EVENT_SYSTEM_AVAILABLE or global_event_bus is None:
        return
    
    # Check if already registered
    if hasattr(_ensure_security_response_handler, '_handler_registered'):
        return
    
    def _handle_security_response(event):
        """Handle security response events from GUI."""
        if event.type != EventType.SECURITY_RESPONSE:
            return
        
        request_id = event.data.get("request_id")
        approved = event.data.get("approved", False)
        remember = event.data.get("remember", False)
        
        with _pending_requests_lock:
            q = _pending_security_requests.pop(request_id, None)
        
        if q is not None:
            q.put((approved, remember))
        else:
            # Log warning about orphaned response
            _safe_log("warning", f"Received security response for unknown request: {request_id}")
    
    # Register handler
    global_event_bus.subscribe(_handle_security_response)
    _ensure_security_response_handler._handler_registered = True


def _parse_security_prompt_response(response: Any) -> Optional[Tuple[bool, bool]]:
    """Read ``(approved, remember)`` out of a security-prompt response.

    Two producers feed the response queue and they disagree on the shape:

    * :func:`resolve_security_prompt` (the live web path) pushes a DICT
      ``{'approved': bool, 'remember': bool}``;
    * ``_handle_security_response`` (the event-bus subscriber) pushes a
      ``(approved, remember)`` TUPLE.

    A dict must never be unpacked by iteration: iterating a dict yields its
    two KEYS (both truthy), which reads a user DENY as an approval.

    Returns ``None`` for anything else — an unknown shape, or a non-bool
    ``approved``/``remember`` such as the string ``"false"`` — so the caller
    denies: an answer that cannot be read is never consent.
    """
    if isinstance(response, dict):
        raw_approved = response.get("approved", False)
        raw_remember = response.get("remember", False)
    elif isinstance(response, tuple) and len(response) == 2:
        raw_approved, raw_remember = response
    else:
        return None

    # Strict bool check: a truthy non-bool ("false", 1, [..]) is NOT consent.
    if not isinstance(raw_approved, bool) or not isinstance(raw_remember, bool):
        return None
    return raw_approved, raw_remember


def _request_security_prompt(
    agent_id: str,
    tool_name: str,
    required_capabilities: List[str],
    arguments: Dict[str, Any],
    security_config: Dict[str, Any],
    policy_type: str,  # "tool_override", "capability", "default", "agent_override"
    policy_target: str,  # tool_name or capability name or "default" or agent_id
    session_id: Optional[str] = None
) -> bool:
    """
    Request user approval via security prompt.
    
    Returns:
        True if approved, False if denied.
    """
    if not EVENT_SYSTEM_AVAILABLE or global_event_bus is None:
        # A control that cannot prompt must REFUSE.  Degrading to allow would
        # grant a tool call the policy explicitly left undecided ("ask").
        _log_capability_check(
            agent_id=agent_id,
            tool_name=tool_name,
            required_capabilities=required_capabilities,
            granted=False,
            reason=f"{policy_type}_ask_no_event_system",
            data=arguments
        )
        return False
    
    # Reset cancellation flag for this new prompt
    _prompt_cancelled.clear()

    # Ensure response handler is registered
    _ensure_security_response_handler()
    
    # Generate unique request ID
    request_id = str(uuid.uuid4())
    
    # Create queue for response
    response_queue = queue.Queue(maxsize=1)
    with _pending_requests_lock:
        _pending_security_requests[request_id] = response_queue
    
    # Emit security prompt event
    try:
        event = create_event(
            event_type=EventType.SECURITY_PROMPT,
            data={
                "request_id": request_id,
                "agent_id": agent_id,
                "tool_name": tool_name,
                "capabilities": required_capabilities,
                "arguments": arguments,
                "session_id": session_id,
                "policy_type": policy_type,
                "policy_target": policy_target
            },
            source="security",
            session_id=session_id
        )
        global_event_bus.publish(event)
    except Exception as e:
        # No prompt reached the user, so there is no approval to honour: deny.
        logging.getLogger(__name__).error(f"Failed to emit security prompt: {e}")
        with _pending_requests_lock:
            _pending_security_requests.pop(request_id, None)
        _log_capability_check(
            agent_id=agent_id,
            tool_name=tool_name,
            required_capabilities=required_capabilities,
            granted=False,
            reason=f"{policy_type}_ask_event_failed",
            data=arguments
        )
        return False
    
    # Wait for the response, bounded to a deadline and still interruptible via
    # _prompt_cancelled.  An unanswered prompt is a deny, never an approval.
    response: Any = None
    denied_reason: Optional[str] = None
    deadline = time.monotonic() + _SECURITY_PROMPT_TIMEOUT
    while True:
        if _prompt_cancelled.is_set():
            # Cancellation requested — treat as deny
            denied_reason = f"{policy_type}_ask_cancelled"
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            # Timeout — treat as deny
            denied_reason = f"{policy_type}_ask_timeout"
            break
        try:
            # Poll at most 1s at a time so a cancellation is noticed promptly.
            response = response_queue.get(timeout=min(remaining, 1.0))
            break
        except queue.Empty:
            continue

    if denied_reason is not None:
        with _pending_requests_lock:
            _pending_security_requests.pop(request_id, None)
        _log_capability_check(
            agent_id=agent_id,
            tool_name=tool_name,
            required_capabilities=required_capabilities,
            granted=False,
            reason=denied_reason,
            data=arguments
        )
        return False

    parsed = _parse_security_prompt_response(response)
    if parsed is None:
        # An answer we cannot read is never consent.
        _log_capability_check(
            agent_id=agent_id,
            tool_name=tool_name,
            required_capabilities=required_capabilities,
            granted=False,
            reason=f"{policy_type}_ask_response_invalid",
            data=arguments
        )
        return False
    approved, remember = parsed
    
    # If remember is True, update security configuration
    if remember and security_config is not None:
        _update_security_config(
            security_config=security_config,
            policy_type=policy_type,
            policy_target=policy_target,
            approved=approved
        )
    
    # Log result
    _log_capability_check(
        agent_id=agent_id,
        tool_name=tool_name,
        required_capabilities=required_capabilities,
        granted=approved,
        reason=f"{policy_type}_ask_user_{'approved' if approved else 'denied'}",
        data=arguments
    )
    
    return approved


def _update_security_config(
    security_config: Dict[str, Any],
    policy_type: str,
    policy_target: str,
    approved: bool
) -> None:
    """Update security configuration based on user's 'remember' choice."""
    policy_value = "allow" if approved else "deny"
    
    session_policy = security_config.setdefault("session_policy", {})
    
    if policy_type == "tool_override":
        tool_overrides = session_policy.setdefault("tool_overrides", {})
        tool_overrides[policy_target] = policy_value
    elif policy_type == "capability":
        capability_requirements = session_policy.setdefault("capability_requirements", {})
        capability_requirements[policy_target] = policy_value
    elif policy_type == "agent_override":
        agent_overrides = security_config.setdefault("agent_overrides", {})
        agent_overrides[policy_target] = policy_value
    # default policy is not stored per-target
    
    # Log the update
    _safe_log("info", f"Security configuration updated: {policy_type} {policy_target} = {policy_value}")


def is_allowed(
    agent_id: str,
    tool_name: str,
    security_config: Optional[Dict[str, Any]] = None,
    **kwargs
) -> bool:
    """
    Determine if a tool is allowed based on security configuration.
    
    Args:
        agent_id: Identifier for the agent
        tool_name: Name of the tool class
        security_config: Security configuration dict (defaults to default config)
        **kwargs: Additional context (e.g., path, operation)
    
    Returns:
        True if allowed, False otherwise.
    """
    # Use default config if none provided
    if security_config is None:
        security_config = get_default_security_config()
    
    # Get required capabilities for the tool
    required_caps = _get_tool_capabilities(tool_name)
    
    # Check session read-only restriction
    session_policy = security_config.get("session_policy", {})
    if session_policy.get("read_only", False):
        # Check if any required capability implies write/modification
        write_capabilities = {"fs:write", "fs:delete", "fs:move", "fs:create", "container:exec", "conversation:modify"}
        for cap in required_caps:
            if cap in write_capabilities:
                _log_capability_check(
                    agent_id=agent_id,
                    tool_name=tool_name,
                    required_capabilities=required_caps,
                    granted=False,
                    reason="read_only_session",
                    data=kwargs
                )
                return False
    
    # Check tool-specific overrides
    tool_overrides = session_policy.get("tool_overrides", {})
    if tool_name in tool_overrides:
        policy = tool_overrides[tool_name]
        if policy == "deny":
            _log_capability_check(
                agent_id=agent_id,
                tool_name=tool_name,
                required_capabilities=required_caps,
                granted=False,
                reason="tool_override_deny",
                data=kwargs
            )
            return False
        elif policy == "allow":
            _log_capability_check(
                agent_id=agent_id,
                tool_name=tool_name,
                required_capabilities=required_caps,
                granted=True,
                reason="tool_override_allow",
                data=kwargs
            )
            return True
        elif policy == "ask":
            # Request user approval via security prompt
            return _request_security_prompt(
                agent_id=agent_id,
                tool_name=tool_name,
                required_capabilities=required_caps,
                arguments=kwargs,
                security_config=security_config,
                policy_type="tool_override",
                policy_target=tool_name,
                session_id=security_config.get("session_id")
            )
        # Unknown policy falls through
    
    # Check capability requirements
    capability_requirements = session_policy.get("capability_requirements", {})
    for cap in required_caps:
        if cap in capability_requirements:
            policy = capability_requirements[cap]
            if policy == "deny":
                _log_capability_check(
                    agent_id=agent_id,
                    tool_name=tool_name,
                    required_capabilities=required_caps,
                    granted=False,
                    reason=f"capability_deny:{cap}",
                    data=kwargs
                )
                return False
            elif policy == "ask":
                # Request user approval for this specific capability
                approved = _request_security_prompt(
                    agent_id=agent_id,
                    tool_name=tool_name,
                    required_capabilities=required_caps,
                    arguments=kwargs,
                    security_config=security_config,
                    policy_type="capability",
                    policy_target=cap,
                    session_id=security_config.get("session_id")
                )
                if not approved:
                    return False
                # If approved, continue checking other capabilities
            # policy == "allow" falls through
    
    # Check agent-specific overrides
    agent_overrides = security_config.get("agent_overrides", {})
    if agent_id in agent_overrides:
        agent_policy = agent_overrides[agent_id]
        # Similar logic as tool_overrides but for agent
        if agent_policy == "deny":
            _log_capability_check(
                agent_id=agent_id,
                tool_name=tool_name,
                required_capabilities=required_caps,
                granted=False,
                reason="agent_override_deny",
                data=kwargs
            )
            return False
        elif agent_policy == "allow":
            _log_capability_check(
                agent_id=agent_id,
                tool_name=tool_name,
                required_capabilities=required_caps,
                granted=True,
                reason="agent_override_allow",
                data=kwargs
            )
            return True
        elif agent_policy == "ask":
            # Request user approval for agent override
            return _request_security_prompt(
                agent_id=agent_id,
                tool_name=tool_name,
                required_capabilities=required_caps,
                arguments=kwargs,
                security_config=security_config,
                policy_type="agent_override",
                policy_target=agent_id,
                session_id=security_config.get("session_id")
            )
    
    # Apply default policy
    default_policy = session_policy.get("default_policy", "ask")
    if default_policy == "deny":
        _log_capability_check(
            agent_id=agent_id,
            tool_name=tool_name,
            required_capabilities=required_caps,
            granted=False,
            reason="default_policy_deny",
            data=kwargs
        )
        return False
    elif default_policy == "ask":
        # Request user approval for default policy
        return _request_security_prompt(
            agent_id=agent_id,
            tool_name=tool_name,
            required_capabilities=required_caps,
            arguments=kwargs,
            security_config=security_config,
            policy_type="default",
            policy_target="default",
            session_id=security_config.get("session_id")
        )
    # default_policy == "allow"
    
    # Allow by default
    _log_capability_check(
        agent_id=agent_id,
        tool_name=tool_name,
        required_capabilities=required_caps,
        granted=True,
        reason="default_allow",
        data=kwargs
    )
    return True


# ============================================================================
# Security Configuration
# ============================================================================

def get_default_security_config() -> Dict[str, Any]:
    """Return the default security configuration for a session."""
    return {
        "version": 1,
        "session_policy": {
            "read_only": False,
            "allowed_networks": [],  # list of domain patterns
            "tool_overrides": {},    # {"FileEditor": "ask", "DockerCodeRunner": "deny"}
            "default_policy": "deny",  # "allow", "ask", "deny"
            "capability_requirements": {}  # {"fs:write": "ask", "container:exec": "deny"}
        },
        "agent_overrides": {}  # for future multi-agent support
    }


def merge_security_config(user_config: Dict[str, Any]) -> Dict[str, Any]:
    """Merge user-provided security config with defaults."""
    default = get_default_security_config()
    # Deep merge: update nested dictionaries
    merged = default.copy()
    # Handle version
    merged["version"] = user_config.get("version", default["version"])
    # Merge session_policy
    if "session_policy" in user_config:
        merged["session_policy"] = default["session_policy"].copy()
        merged["session_policy"].update(user_config["session_policy"])
    # Merge agent_overrides
    if "agent_overrides" in user_config:
        merged["agent_overrides"] = user_config["agent_overrides"]
    return merged


def get_security_profile(profile_name: str) -> Dict[str, Any]:
    """
    Get a predefined security profile configuration.
    
    Available profiles:
    - "default": Default configuration (ask policy)
    - "read_only": Read-only assistant (no write operations)
    - "file_editor": Allows file operations, denies container and network
    - "sandboxed": Allows everything but with strong sandboxing
    - "permissive": Allow all operations (no restrictions)
    - "restricted": Deny all by default, explicit allow list
    """
    profiles = {
        "default": get_default_security_config(),
        
        "read_only": {
            "version": 1,
            "session_policy": {
                "read_only": True,
                "allowed_networks": [],
                "default_policy": "ask",
                "tool_overrides": {
                    "DockerCodeRunner": "deny",
                    "MCPValidator": "deny",
                    "McpechoEcho": "deny",
                    "McpechoAdd": "deny"
                },
                "capability_requirements": {}
            },
            "agent_overrides": {}
        },
        
        "file_editor": {
            "version": 1,
            "session_policy": {
                "read_only": False,
                "allowed_networks": [],
                "default_policy": "ask",
                "tool_overrides": {
                    "DockerCodeRunner": "deny",
                    "MCPValidator": "deny",
                    "McpechoEcho": "deny",
                    "McpechoAdd": "deny"
                },
                "capability_requirements": {
                    "fs:write": "ask",
                    "container:exec": "deny",
                    "mcp:access": "deny"
                }
            },
            "agent_overrides": {}
        },
        
        "sandboxed": {
            "version": 1,
            "session_policy": {
                "read_only": False,
                "allowed_networks": [],
                "default_policy": "ask",
                "tool_overrides": {},
                "capability_requirements": {
                    "container:exec": "ask",
                    "mcp:access": "ask",
                    "git:access": "ask"
                }
            },
            "agent_overrides": {}
        },
        
        "permissive": {
            "version": 1,
            "session_policy": {
                "read_only": False,
                "allowed_networks": [],
                "default_policy": "allow",
                "tool_overrides": {},
                "capability_requirements": {}
            },
            "agent_overrides": {}
        },
        
        "restricted": {
            "version": 1,
            "session_policy": {
                "read_only": False,
                "allowed_networks": [],
                "default_policy": "deny",
                "tool_overrides": {
                    "Final": "allow",
                    "FinalReport": "allow",
                    "RequestUserInteraction": "allow",
                    "SummarizeTool": "allow"
                },
                "capability_requirements": {}
            },
            "agent_overrides": {}
        }
    }
    
    return profiles.get(profile_name, get_default_security_config())


# ============================================================================
# Utility: Sanitize paths for logging (avoid PII if needed)
# ============================================================================

def sanitize_path_for_log(path: str, workspace_path: str) -> str:
    """
    Make a path safe for logging by potentially shortening or anonymizing.
    Currently returns the absolute path; could be enhanced to remove usernames etc.
    """
    # Optionally, replace home directory with ~ or remove username prefixes
    return path


def cancel_pending_prompts() -> None:
    """
    Cancel all pending security prompts immediately.

    Sets the cancellation event (``_prompt_cancelled``) so any thread currently
    waiting in :func:`_request_security_prompt` will bail out (denying the pending
    request). Also drains and removes all entries from the pending-requests
    dictionary so that no stale queues are left behind.
    """
    _prompt_cancelled.set()

    with _pending_requests_lock:
        for request_id, q in _pending_security_requests.items():
            try:
                while True:
                    q.get_nowait()
            except queue.Empty:
                pass
        _pending_security_requests.clear()
