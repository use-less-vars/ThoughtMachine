"""
security_gate.py — Unified permission gate for the ThoughtMachine agent.

Replaces the ad-hoc ``_check_permissions`` / ``is_allowed`` flow with a single
entry point that merges **session permissions** (what the user chose for this
session) with **workspace capabilities** (what the workspace operator has
declared the workspace may do).

Design
------
1. ``get_effective_permissions()`` merges the two sources into one flat dict.
2. ``check_required_categories()`` compares a tool's declared requirements
   against that merged dict and, if needed, fires a ``SecurityPromptEvent``
   and waits for the user to approve or deny.

This module is always active — there is no fallback path.
"""

from __future__ import annotations

import dataclasses
import logging
import queue
import time
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from thoughtmachine.workspace_capabilities import (
    WorkspaceCapabilities,
    load_workspace_capabilities,
)
from thoughtmachine.security import SessionPermissions, _pending_security_requests, _pending_requests_lock, resolve_security_prompt
from agent.config.defaults import PROMPT_TIMEOUT, RESOURCE_REGISTRY
from agent.events import SecurityPromptEvent, EventType, NullEventBus
from thoughtmachine.container_record.models import LIFECYCLE_CLASSES
from security.gate_helpers import resolve_network_mode
from security.permission_axis import level_satisfies
from security.resource_catalog import (
    RESOURCE_CATALOG,
    coerce_resource_permissions,
    WORKSPACE_CEILING_LEVELS_RANKS,
    WORKSPACE_CEILING_VOCAB,
)
from security import permission_axis

logger = logging.getLogger(__name__)

# ── Pending-prompt registry ──────────────────────────────────────────────

# Uses shared _pending_security_requests from thoughtmachine.security




# ══════════════════════════════════════════════════════════════════════════
#  Loader
# ══════════════════════════════════════════════════════════════════════════


# ── Fail-closed capabilities constant ──
# When a workspace has no capabilities file (or it cannot be parsed), the
# loader returns None. Instead of falling back to a fully-permissive
# default, we return RESTRICTIVE capabilities: filesystem read-only, no
# docker, no network, no git. Session permissions can still be more
# restrictive; this constant only lowers the ceiling, never raises it.
_FAIL_CLOSED_CAPABILITIES = WorkspaceCapabilities(
    filesystem_write=False,
    allow_docker=False,
    allow_network=False,
    git_available=False,
)

# ── Fail-closed disk-mode constants ──────────────────────────────────────────────────────────────────────
# Used when ``get_effective_permissions()`` runs in disk mode (both
# ``session_id`` and ``workspace_id`` supplied, no in-memory
# ``workspace_permissions``) and the vault permission store cannot be read
# (missing/corrupt sidecar or config, I/O error, unexpected exception).  The
# deny-all session plus deny-all ceiling flow through the SAME merge below
# and yield the all-banned 6-key result shape — a disk-mode caller never
# receives default grants because the store was unreadable.
_DISK_FAIL_CLOSED_SESSION = SessionPermissions(
    container=False,
    network="banned",
    filesystem="banned",
    git="banned",
    mcp="banned",
    host_bash="banned",
)
_DISK_FAIL_CLOSED_CEILING: Dict[str, Any] = {
    "filesystem": "banned",
    "container": False,
    "host_bash": "banned",
    "git": "banned",
    "network": "banned",
    "mcp": "banned",
    "ci": "banned",
    "credential": "banned",
    "visual": "banned",
}


def get_workspace_capabilities(workspace_id: str) -> WorkspaceCapabilities:
    """
    Load workspace capabilities via the canonical loader.

    Returns a fail-closed (restrictive) ``WorkspaceCapabilities`` when the
    file does not exist or cannot be parsed.

    Fail-policy: this is the unknown-*I/O* direction — a missing or unparsable
    config is treated as the most restrictive profile (fail-closed).  The
    unknown ceiling-*value* direction fails CLOSED too, at grain scope: the
    offending grain is DENIED, and an unknown ceiling *resource* key denies the
    whole effective set (see :func:`apply_workspace_ceiling`).
    """
    caps = load_workspace_capabilities(workspace_id)
    if caps is None:
        return _FAIL_CLOSED_CAPABILITIES
    return caps


# ══════════════════════════════════════════════════════════════════════════
#  Merge (session × workspace)
# ══════════════════════════════════════════════════════════════════════════


#: Level emitted when a permission is HARD DENIED on a level-string axis.
#:
#: ``SessionPermissions`` types each axis: ``container`` is the one boolean
#: axis, every other axis carries a level token.  A boolean ``False`` is
#: therefore not a legal value on a level axis (the model rejects it), and the
#: pre-merge value tells us which spelling the deny must use.  ``banned`` is
#: the deny-all level (``GRANT_LEVEL_RANKS['banned'] == 0``), ranks exactly like
#: ``False`` on the shared level scale (where ``False`` is rank 0) and is
#: recognised as a refusal everywhere a refusal is checked
#: (``level_satisfies``, ``_is_refusal_grant``), so the two spellings are
#: equivalent to every consumer -- only the spelling is axis-typed.
_DENIED_LEVEL = "banned"


def _denied_value(sample: Any) -> Any:
    """Return "denied", spelled in the vocabulary of *sample*'s axis.

    *sample* is the pre-merge value of the same axis: boolean ``False`` for the
    boolean axis (``container``), the denied level token otherwise.
    """
    return False if isinstance(sample, bool) else _DENIED_LEVEL


def _min_permission(
    effective_val: Any,
    override_val: Any,
) -> Any:
    """
    Apply a workspace capability flag on top of a session permission value.

    **Session × workspace** (the only purpose):
    *override_val* is ``Optional[bool]``.
    * ``None`` → *effective_val* unchanged.
    * ``False`` → hard deny, spelled in *effective_val*'s own
      vocabulary: ``False`` on the boolean ``container`` axis,
      ``"banned"`` on a level-string axis (a bare ``False`` there is
      not a legal ``SessionPermissions`` value).
    * ``True`` → *effective_val* unchanged.

    A worker declares no permissions of its own (it inherits the session
    grant), so there is no effective × worker merge here.
    """
    if override_val is None:
        return effective_val
    if isinstance(override_val, bool):
        if not override_val:
            # Hard deny, in the effective value's own vocabulary: the denied
            # capability caps a LEVEL axis (allow_network / git_available are
            # booleans while network / git are level tokens).
            return _denied_value(effective_val)
        return effective_val  # True → passthrough

    # Not part of this merge's contract (the workspace capability flags are
    # booleans): fail closed rather than let an unexpected value widen the
    # grant.
    return _denied_value(effective_val)


# ── Workspace permission ceiling ──────────────────────────────────────────
# The workspace's saved permission map (vault ``workspaces/<id>/config.json``
# ``permissions`` key, with the purpose preset as fallback) declares the
# maximum each resource may be used at inside that workspace.  The ceiling
# ordering is the shared rank table in security/resource_catalog.py
# (WORKSPACE_CEILING_LEVELS_RANKS):
#     banned(0) < read(1) == connect(1) == none(1) < ask(2)
#         < write_on_feature_branch(2.5) < write(3)
#         < outbound(4) == full(4)
# Ceilings at rank 4.0 (``outbound``/``full``) are unlimited.  As a *ceiling*
# value ``write_on_feature_branch`` ranks between ask and write (2.5): it
# caps a session ``write`` grant down to branch-restricted write -- never
# unlimited.  Note this ordering is NOT the same as a grain's session-grant
# tier list (``security.permission_axis.level_satisfies``, built on
# ``resource_catalog.GRANT_LEVEL_TIERS``); ceiling
# comparisons follow the workspace contract above.  Which ceiling levels may
# apply to which session key is additionally whitelisted by
# WORKSPACE_CEILING_VOCAB.
_WORKSPACE_CEILING_LEVELS = WORKSPACE_CEILING_LEVELS_RANKS

# Workspace permission-map resource names -> session-permissions keys they cap.
# The canonical workspace resource for sandboxed execution is ``container``
# (boolean ceiling); the legacy alias ``docker`` maps onto it here, so a
# docker ceiling of write-rank allows the container session grant while
# anything stricter (banned/read/ask) denies it.  Also accepts the
# session-catalog resources (filesystem, git, network, mcp -- capped on
# their own scales) plus the canonical ``host_bash`` key.
#
# INVARIANT: this map MUST carry an entry for EVERY capped grain.
# ``_WORKSPACE_CEILING_KEYS`` is derived from ``RESOURCE_CATALOG``, so a
# catalog key is ACCEPTED as a ceiling name even when it is missing here --
# and a missing entry would make that grain's workspace ceiling a NO-OP.
# That was exactly the ``ci`` hole (``ci`` is a real ``SessionPermissions``
# field and a ``WORKSPACE_CEILING_VOCAB`` key, but had no mapping here, so a
# configured ``ci`` ceiling was dropped without a trace).  It is now mapped,
# the :func:`apply_workspace_ceiling` skip branch is LOUD for an unmapped
# grain (WARNING, never silent), and
# ``tests/test_ceiling_map_completeness.py`` locks the invariant.
_WORKSPACE_RESOURCE_MAP: Dict[str, str] = {
    "filesystem": "filesystem",
    "docker": "container",
    "container": "container",
    "host_bash": "host_bash",
    "git": "git",
    "network": "network",
    "mcp": "mcp",
    "ci": "ci",
    "credential": "credential",
    "visual": "visual",
}

#: Recognised workspace-ceiling resource names: the canonical catalog
#: resources (session-grant keys git/filesystem/container/network/mcp/
#: host_bash -- see security/resource_catalog.py) plus the legacy alias
#: ``docker`` (kept recognised -- normalised onto ``container`` by
#: _WORKSPACE_RESOURCE_MAP so legacy disk ceilings never fail open).
#: A ceiling key outside this set is an unknown resource: the ceiling cannot
#: be evaluated, so the key is logged at ERROR and EVERY grain of the
#: effective set is denied (fail-closed).  Silently dropping such a ceiling
#: would leave the session value standing unclamped -- a control that cannot
#: do its job must refuse, never degrade into a weaker one.
_WORKSPACE_CEILING_KEYS = frozenset(RESOURCE_CATALOG) | {
    "docker",
}

#: Legacy ceiling-VALUE spellings -> their canonical level.
#:
#: Derived from the vocabularies rather than guessed.  An entry only ever takes
#: effect when BOTH halves of the legality guard hold for the resource being
#: capped (see ``WORKSPACE_CEILING_VOCAB``):
#:
#:   1. the raw token is NOT itself a legal ceiling level for that resource,
#:      and
#:   2. the canonical target IS a legal ceiling level for that resource.
#:
#: ``write_feature_branches`` is the retired pre-rename spelling of
#: ``write_on_feature_branch``, legal on the ``git`` grain only -- elsewhere
#: the translation does not apply and the token is an unknown value
#: (fail-closed below).
#:
#: ``full`` is the legacy generic top level.  It is a legal mcp level, so
#: guard (1) keeps it INTACT there (an mcp ``full`` ceiling stays unlimited);
#: on ``git``/``filesystem`` the loader normalises legacy stored ``full``
#: ceilings to ``write``, and a stray runtime ``full`` used to rank 4.0
#: (unlimited).  Translating it to ``write`` where that is legal restores the
#: loader's reading and keeps the intent -- CAP the grain -- instead of
#: bricking it to ``banned``, which is far too sharp an edge for a security
#: change.  It never widens: ``write`` (3.0) is the strictest tier the alias
#: can produce for these grains.  Grains with no ``write`` level (host_bash,
#: ci, credential, visual) get no translation and fail closed as before.
_CEILING_VALUE_ALIASES: Dict[str, str] = {
    "write_feature_branches": "write_on_feature_branch",
    "full": "write",
}

#: Level emitted when a KNOWN resource carries an unknown ceiling VALUE.
_CEILING_FAIL_CLOSED_LEVEL = "banned"


def _ceiling_fail_closed_value(key: str) -> Any:
    """Most-restrictive legal permission value for session grain *key*.

    ``container`` is the boolean-typed grain, so its deny-all spelling is
    ``False``; every other grain denies with ``banned``.
    """
    return False if key == "container" else _CEILING_FAIL_CLOSED_LEVEL


def apply_workspace_ceiling(
    workspace_permissions: Dict[str, Any],
    session_permissions: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Cap session permission levels at the workspace permission ceiling.

    Fail-policy: an unknown ceiling *value* for a KNOWN resource (a level
    token not valid for that resource, or a value of the wrong type for it) is
    fail-CLOSED — it is logged and the resource is denied outright (``banned``,
    or ``False`` for the boolean ``container`` grain), so a typo in a security
    ceiling can never silently mean "no restriction".  An unknown *resource*
    key is fail-CLOSED at a BROADER scope: the ceiling cannot be evaluated
    for that key, so no grain can be shown to be within the ceiling and the
    WHOLE effective set is denied (``banned`` on every level axis, ``False``
    for ``container``), logged at ERROR naming the key.  An unreadable
    or missing on-disk configuration is fail-CLOSED — it resolves to the most
    restrictive profile (handled by the disk read in
    :func:`get_effective_permissions`).

    Returns a NEW dict; ``session_permissions`` is not mutated.  For every
    resource present in ``workspace_permissions`` the result is the more
    restrictive of the workspace ceiling and the session value, following the
    workspace ceiling ordering::

        banned(0) < read(1) == connect(1) == none(1) < ask(2)
            < write_on_feature_branch(2.5) < write(3)
            < outbound(4) == full(4)

    Rules:
        * A resource missing from ``workspace_permissions`` has no ceiling —
          the session value stands.
        * A ``write_on_feature_branch`` ceiling (rank 2.5) caps a session
          ``write`` grant down to branch-restricted write — never unlimited.
          Ceilings at rank 4.0 (``outbound``/``full``) are unlimited — the
          session value stands.
        * An unknown ceiling *value* for a known resource -- a level not in
          that resource's vocabulary, or a value of the wrong type for it --
          is logged and fails CLOSED: the resource is denied (``banned``, or
          ``False`` for ``container``).
        * A legacy ceiling-value spelling (``write_feature_branches``) is
          translated onto its canonical level (``write_on_feature_branch``)
          where that level is legal for the resource, and treated as an
          unknown value (fail-closed) where it is not.
        * An unknown ceiling *resource* -- a key outside ``RESOURCE_CATALOG``
          and the legacy workspace alias ``docker`` -- makes the ceiling
          uninterpretable: the WHOLE effective set is denied (``banned`` on
          every level axis, ``False`` for ``container``) and the refusal is
          logged at ERROR naming the key.  A ceiling that cannot be evaluated
          must refuse; it may never leave session values standing unclamped.
          This is the *resource-key* direction: it denies MORE than the
          level-vocabulary direction above (which denies one grain).
        * ``docker`` is a legacy alias for ``container``: it is normalised
          onto ``container`` by ``_WORKSPACE_RESOURCE_MAP`` before ranking,
          so a docker ceiling of ``write`` (or ``full``/``True``) allows the
          container session grant, while ``banned``/``read``/``ask`` (or
          ``False``) deny it.
        * Boolean session values (``container``) survive only when the
          ceiling is write-level or unlimited; any stricter ceiling forces
          ``False``.  The ``container`` key is always emitted as a boolean.
        * A workspace ceiling of ``ask`` caps a more-permissive session
          value to the ceiling level itself -- ``ask``.  Genuine
          session-level ``ask``/``read`` grants that already rank at or
          below the ceiling pass through unchanged, so an ask ceiling
          yields an effective ``ask`` grant for any session value above it.
        * ``host_bash`` is capped on its own scale -- ``banned < ask <
          allow`` -- so a workspace ceiling of ``banned``/``ask``/``allow``
          (or a boolean, ``True`` ~ ``allow``, ``False`` ~ ``banned``) caps
          the session value accordingly.  The ``host_bash`` key is always
          emitted as one of ``banned``/``ask``/``allow``.
        * ``mcp`` is capped on its own session scale -- ``banned < connect
          < full`` (``connect`` ranks 1.0, between ``read`` and ``ask``) --
          so a workspace ceiling of ``banned``/``connect``/``full`` caps a
          more permissive session mcp grant to the ceiling level.
        * Unknown session keys are passed through untouched.
        * The workspace ceiling is BINARY: the policy axis is session-level
          only.  A nested (policy-bearing) ceiling value is REFUSED BY NAME
          (``the workspace ceiling is binary; the policy axis is
          session-level``) and fails closed -- the grain is denied.  A nested
          SESSION value is read through :mod:`security.permission_axis` and
          collapsed to the level that actually applies (a stored ``deny``
          collapses to the grain's deny token) before it is capped; a nested
          ``ask`` POLICY SURVIVES the cap (the ceiling clamps the LEVEL only
          and never rewrites the session's own policy axis) and re-serialises
          nested through ``to_wire``.  A ceiling that caps a session value TO
          the prompt level ``ask`` emits ``(ask, POLICY_ASK)``: the ceiling
          says "usable only behind a prompt", and the ask policy carries
          that prompt without widening the capped level.
    """
    if not workspace_permissions:
        return dict(session_permissions)

    result = dict(session_permissions)
    for resource, ceiling in workspace_permissions.items():
        if resource not in _WORKSPACE_CEILING_KEYS:
            # A ceiling key we cannot interpret means the ceiling itself cannot
            # be EVALUATED, so no grain can be shown to be within it: REFUSE
            # the whole permission set for this workspace instead of leaving
            # session values standing unclamped.  Same move as
            # ``_DISK_FAIL_CLOSED_SESSION`` -- an unreadable source yields a
            # deny-everything floor, never an open one.  The deny is spelled
            # per axis (``banned`` / ``False``) by ``_denied_value``.
            logger.error(
                "workspace ceiling key %r is not a recognised ceiling "
                "resource (not a catalog resource or legacy workspace "
                "grain); the ceiling cannot be evaluated, so EVERY grain is "
                "DENIED (fail-closed)",
                resource,
            )
            return {name: _denied_value(value) for name, value in result.items()}
        key = _WORKSPACE_RESOURCE_MAP.get(resource)
        if key is None:
            # A recognised ceiling resource with no session-side mapping: the
            # ceiling is a NO-OP for this grain.  That must never be silent --
            # a silent skip here is a fail-open ceiling with no evidence trail
            # (the historical ``ci`` hole).
            logger.warning(
                "workspace ceiling for resource %r SKIPPED: it has no "
                "session-side mapping in _WORKSPACE_RESOURCE_MAP, so the "
                "session value stands uncapped.  Add the mapping (and a "
                "completeness test) -- a configured ceiling must never be "
                "a silent NO-OP.",
                resource,
            )
            continue
        if key not in result:
            continue  # session carries no grant for this grain: nothing to cap
        session_val = result[key]

        # The workspace ceiling is BINARY: the policy axis is session-level
        # only.  A nested (policy-bearing) ceiling value is refused BY NAME and
        # fails CLOSED (the grain is denied) -- never silently ignored.
        if isinstance(ceiling, dict):
            logger.warning(
                "workspace ceiling for resource %r: %s; failing closed: %r",
                resource,
                permission_axis.CEILING_BINARY_REFUSAL.format(value=ceiling),
                _ceiling_fail_closed_value(key),
            )
            result[key] = _ceiling_fail_closed_value(key)
            continue

        # A stored SESSION value may arrive in the nested two-axis form.  Read
        # it through :mod:`security.permission_axis` -- the SINGLE parser --
        # and collapse it to the level that ACTUALLY applies, so the cap below
        # ranks a flat scalar.  The ceiling is BINARY: it clamps the LEVEL
        # only and never rewrites the session's own policy axis, so a stored
        # ``ask`` policy SURVIVES the cap (an unreadable nested value fails
        # CLOSED).  A stored ``deny`` policy collapses onto the grain's deny
        # token below and needs no policy of its own afterwards.
        session_policy = permission_axis.POLICY_ALLOW
        if isinstance(session_val, dict):
            try:
                stored_level, session_policy = permission_axis.parse_permission(
                    session_val
                )
            except permission_axis.InvalidPermissionError as exc:
                logger.warning(
                    "session permission %r for resource %r: %s; failing "
                    "closed: %r",
                    session_val,
                    resource,
                    exc,
                    _ceiling_fail_closed_value(key),
                )
                result[key] = _ceiling_fail_closed_value(key)
                continue
            session_val = permission_axis.effective_level(
                stored_level, session_policy
            )
            if session_policy == permission_axis.POLICY_DENY:
                session_policy = permission_axis.POLICY_ALLOW
            if session_val == permission_axis.DENY_LEVEL:
                # No authority at all: a policy on top of the deny token
                # carries no meaning, so the value stays a flat deny scalar.
                session_policy = permission_axis.POLICY_ALLOW
            result[key] = permission_axis.to_wire(session_val, session_policy)

        # host_bash ranks on its own scale -- banned < ask < allow -- which
        # is NOT part of _WORKSPACE_CEILING_LEVELS ('allow' is not a generic
        # ceiling level there, and 'ask' means something else).  It must be
        # intercepted before the generic rank normalisation below, or a
        # host_bash 'allow' ceiling would hit the unknown-level fail-CLOSED
        # path and be DENIED ('banned') instead of capping the session value.
        # Legacy ceiling values like 'read'/'write' are not part of the
        # host_bash vocabulary and are treated as unknown (warn + deny the
        # grain).
        if key == "host_bash":
            _HOST_BASH_RANKS = {"banned": 0.0, "ask": 1.0, "allow": 2.0}
            if isinstance(ceiling, bool):
                # Boolean host_bash ceiling: True ~ allow-level (2.0),
                # False ~ banned (0.0, caps any session grant to banned).
                ceiling_rank = 2.0 if ceiling else 0.0
            elif isinstance(ceiling, str):
                ceiling_rank = _HOST_BASH_RANKS.get(ceiling.lower())
            else:
                ceiling_rank = None
            if ceiling_rank is None:
                # Unknown host_bash ceiling VALUE: fail closed.  host_bash is
                # string-typed, so the deny-all spelling is 'banned' (the only
                # tier below 'ask'); a 'read'/'write' ceiling that drifted in
                # from the legacy generic scale is likewise unknown here.
                logger.warning(
                    "invalid workspace ceiling level %r for host_bash "
                    "(not a host_bash level: banned/ask/allow); "
                    "failing closed: %r",
                    ceiling,
                    _ceiling_fail_closed_value(key),
                )
                result[key] = _ceiling_fail_closed_value(key)
                continue
            if isinstance(session_val, bool):
                # Boolean session host_bash: True ~ allow (2.0).
                session_rank = 2.0 if session_val else 0.0
            else:
                session_rank = _HOST_BASH_RANKS.get(
                    str(session_val).lower()
                )
            if session_rank is None:
                continue  # unknown session value: leave untouched
            if ceiling_rank < session_rank:
                # Only ever emit host_bash vocabulary values; a boolean
                # ceiling caps to 'banned' (never a bare bool/"true").
                # host_bash has no tier between 'banned' and 'ask', so any
                # ceiling-fabricated cap falls to the below-ask tier:
                # 'banned' -- an 'ask' ceiling over an 'allow' grant must
                # never emit 'ask' (prompts come only from genuine
                # session-level 'ask' grants, which pass through at equal
                # rank in the branch above).
                # Capped to the deny token: no policy on top of "no authority"
                # (``POLICY_ALLOW`` serialises it flat).
                result[key] = permission_axis.to_wire(
                    "banned", permission_axis.POLICY_ALLOW
                )
            continue

        # Normalise the ceiling to a rank.  A KNOWN resource carrying an
        # unknown ceiling VALUE is fail-CLOSED: the resource is denied, so a
        # typo in a security ceiling can never silently mean "no restriction".
        ceiling_lower = None
        if isinstance(ceiling, bool):
            # ``container`` is the boolean-typed grain, where a bool is the
            # native spelling.  Every other grain takes a level token, so a
            # bool there is a wrong-typed (hence unknown) value -> fail closed
            # rather than letting it reach SessionPermissions and kill the
            # whole session in validation.
            if key == "container":
                ceiling_rank = 3.0 if ceiling else 0.0
            else:
                logger.warning(
                    "invalid workspace ceiling value %r for resource %r "
                    "(boolean value, but %s takes a level token); "
                    "failing closed: %r",
                    ceiling,
                    resource,
                    key,
                    _ceiling_fail_closed_value(key),
                )
                result[key] = _ceiling_fail_closed_value(key)
                continue
        elif isinstance(ceiling, str):
            ceiling_lower = ceiling.lower()
            # Per-key vocab unification: only levels on this session key's
            # own scale may cap it (e.g. an mcp 'read' ceiling or a docker
            # 'write_on_feature_branch' ceiling are NOT valid for these keys).
            # A legacy spelling is translated FIRST, subject to the two-way
            # legality guard documented on _CEILING_VALUE_ALIASES: it fires
            # only when the raw token is not already legal for this key AND
            # the canonical target is.  So a legal 'full' on mcp is left
            # alone, while a stray 'full' on git/filesystem becomes 'write'
            # (capped, not bricked); anything with no legal target stays an
            # unknown value like any other and fails closed.
            ceiling_vocab = WORKSPACE_CEILING_VOCAB.get(key)
            alias = _CEILING_VALUE_ALIASES.get(ceiling_lower)
            if (
                alias is not None
                and ceiling_vocab is not None
                and ceiling_lower not in ceiling_vocab
                and alias in ceiling_vocab
            ):
                ceiling_lower = alias
            if ceiling_vocab is not None and ceiling_lower not in ceiling_vocab:
                logger.warning(
                    "invalid workspace ceiling level %r for resource %r "
                    "(not a valid ceiling level for %s; allowed: %s); "
                    "failing closed: %r",
                    ceiling,
                    resource,
                    key,
                    sorted(ceiling_vocab),
                    _ceiling_fail_closed_value(key),
                )
                result[key] = _ceiling_fail_closed_value(key)
                continue
            ceiling_rank = _WORKSPACE_CEILING_LEVELS.get(ceiling_lower)
        else:
            ceiling_rank = None
        if ceiling_rank is None:
            logger.warning(
                "invalid workspace ceiling level %r for resource %r "
                "(not a known ceiling level); failing closed: %r",
                ceiling,
                resource,
                _ceiling_fail_closed_value(key),
            )
            result[key] = _ceiling_fail_closed_value(key)
            continue
        if ceiling_rank >= 4.0:
            continue  # outbound/full ceilings -> unlimited

        # Container is a boolean in SessionPermissions; always emit a bool.
        if key == "container":
            if isinstance(session_val, bool):
                result[key] = session_val and ceiling_rank >= 3.0
            else:
                session_rank = _WORKSPACE_CEILING_LEVELS.get(str(session_val).lower())
                session_rank = session_rank if session_rank is not None else 0.0
                result[key] = min(session_rank, ceiling_rank) >= 3.0
            continue

        if isinstance(session_val, bool):
            # Non-container boolean — hard allow survives only write-level
            # ceilings.
            if session_val and ceiling_rank < 3.0:
                result[key] = False
            continue

        # String session values: the more restrictive (lower) rank wins.
        session_rank = _WORKSPACE_CEILING_LEVELS.get(str(session_val).lower())
        if session_rank is None:
            continue
        if ceiling_rank < session_rank:
            # Emit the CANONICAL level token: an aliased legacy ceiling
            # ('write_feature_branches') must never reach the session profile
            # under its retired spelling, which SessionPermissions would
            # reject (killing the whole session).
            #
            # A ceiling AT the prompt level (``ask``) means "usable, but only
            # behind a prompt": the cap therefore carries the ask POLICY with
            # the capped level, so the grain keeps its legacy prompt behaviour
            # (silent at or below the ask tier, PROMPT above it) instead of
            # collapsing to a bare level that an ``allow`` policy hard-denies.
            # The policy only ever ADDS a gate -- the level is still clamped to
            # the ceiling, so authority is never widened.
            cap_policy = session_policy
            if (
                cap_policy == permission_axis.POLICY_ALLOW
                and ceiling_lower == permission_axis.PROMPT_LEVEL
            ):
                cap_policy = permission_axis.POLICY_ASK
            if ceiling_lower == permission_axis.DENY_LEVEL:
                # Capped to the grain's DENY token: a policy on top of "no
                # authority at all" carries no meaning, so the value collapses
                # to the flat deny scalar instead of a nested pair.
                cap_policy = permission_axis.POLICY_ALLOW
            result[key] = permission_axis.to_wire(ceiling_lower, cap_policy)
    return result


def cap(
    session_grants: Dict[str, Any],
    ceiling_map: Dict[str, Any],
) -> Dict[str, Any]:
    """Single public cap funnel: cap session grants at a workspace ceiling.

    Pure function -- NO file reads, NO normalisation/folding, NO preset
    fallback; the caller is responsible for producing the (already-read,
    already-folded) ``session_grants`` and ``ceiling_map``.  The canonical
    argument order is ``(session_grants, ceiling_map)``.

    This is a thin delegator onto the single cap primitive
    :func:`apply_workspace_ceiling` -- which remains the composed inner step
    (its own ``workspace_permissions, session_permissions`` order is the swap
    of this public signature).  Delegating through the module-global keeps
    the ceiling-application seam patchable.

    Returns a NEW dict; neither argument is mutated.
    """
    return apply_workspace_ceiling(ceiling_map, session_grants)


def split_git_permission(level: Any) -> tuple:
    """Derive legacy ``(read, write)`` git sub-levels from a merged ``git`` level.

    Internal helper (kept for direct callers/tests).  The canonical
    effective-permission dict exposes a single ``git`` value --
    ``git_read``/``git_write`` are no longer emitted as effective keys -- but
    the legacy two-grain view is still useful where a read-only git path must
    run on a ``read`` session while the write path stays denied:

    ===================  ===================  ====================
    merged ``git``       read sub-level       write sub-level
    ===================  ===================  ====================
    ``False``/``None``   ``False``            ``False``
    ``banned``           ``banned``           ``banned``
    ``ask``              ``ask``              ``ask``
    ``read``             ``read``             ``banned``
    ``write``            ``write``            ``write``
    ``full``             ``full``             ``full``
    ===================  ===================  ====================

    ``write_on_feature_branch`` (a session ``git`` level, branch-restricted
    writes) splits into read ``read`` + write ``write_on_feature_branch``:
    reads are allowed on any branch, while the write side keeps the verbatim
    branch-aware level so a branch-aware consumer can admit feature-branch
    commits and deny plain ``git:write`` requests.

    ``ask`` maps to ``ask`` on both sub-levels so the interactive prompt
    flow for a write request is preserved (an ``ask`` write is prompted
    exactly as before).
    """
    if level is False or level is None:
        return (False, False)
    s = str(level).lower()
    if s in ("banned", "ask"):
        return (s, s)
    if s == "read":
        return ("read", "banned")
    if s in ("write", "full"):
        return (s, s)
    if s == "write_on_feature_branch":
        # Feature-branch write grant: reads are allowed everywhere; the
        # write grain keeps the verbatim level so the branch-aware git
        # write tool (Phase 3) can allow feature-branch commits while the
        # gate denies plain git:write requests (fail closed until then).
        return ("read", "write_on_feature_branch")
    # Unknown level: fail closed on both sub-levels.
    return (False, False)


class _CeilingAnnotatedDict(dict):
    """Plain ``dict`` carrying workspace-ceiling provenance annotations.

    Identical to a normal dict for equality, iteration, indexing, ``len``,
    membership and JSON serialisation; it additionally carries a
    ``_ceiling_annotations`` attribute mapping each effective-permission
    category the workspace ceiling actually restricted to
    ``{"pre": <pre-ceiling value>, "level": <ceiling level label>}``.
    The attribute survives injection into tool arguments, so a denial can be
    attributed to the workspace ceiling without any signature changes
    anywhere.
    """

    __slots__ = ("_ceiling_annotations",)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._ceiling_annotations: Dict[str, Dict[str, Any]] = {}


class _FailClosedReasonDict(dict):
    """Plain ``dict`` carrying the fail-closed CAUSE that produced it.

    Identical to a normal dict for equality, iteration, indexing, ``len``,
    membership and JSON serialisation; it additionally carries a
    ``_fail_closed_reason`` string naming WHY the effective permissions were
    forced onto the deny-all fail-closed profile (e.g. the vault
    permission-store read error, rendered ``"<ExcType>: <message>"`` -- the
    same cause the gate already ``logger.warning``-s internally).

    The attribute is read by the denial composers
    (:func:`check_required_categories`, :func:`check_requires_resource`) so an
    operator-facing denial can NAME the cause instead of only the internal
    warning, and can distinguish "no sidecar / not found" from "corrupt
    (invalid JSON)" from "unreadable".

    A FRESH instance is built per resolution: the reason is NEVER written onto
    the shared module-level sentinels (``_DISK_FAIL_CLOSED_SESSION`` /
    ``_DISK_FAIL_CLOSED_CEILING``), which are shared across threads and
    sessions, so one session's fail-closed cause can never leak into another's
    denial text.
    """

    __slots__ = ("_fail_closed_reason",)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._fail_closed_reason: str = ""


def _fail_closed_reason_of(effective: Dict[str, Any]) -> str:
    """Return the fail-closed cause carried by *effective*, or ``""``."""
    return getattr(effective, "_fail_closed_reason", "") or ""


class _HostResourceVetoDict(dict):
    """Plain ``dict`` recording that the WORKSPACE host-resource policy
    (``allow_host_resources``) is what forced ``host_bash`` to ``banned``.

    Identical to a normal dict for equality, iteration, indexing, ``len``,
    membership and JSON serialisation; it additionally carries
    ``_host_resource_veto`` (always ``True``), the PRE-veto ``host_bash``
    grant the policy overrode (``_host_resource_veto_grant``) and -- when the
    pre-veto mapping was a :class:`_CeilingAnnotatedDict` -- a copy of that
    mapping's ``_ceiling_annotations``, so wrapping never loses ceiling
    provenance.

    ``_host_resource_veto_grant`` is the ONLY record of what the session had
    been granted before the veto overwrote ``host_bash`` with ``banned``: a
    ``banned`` value on a veto carrier therefore means "granted, then refused
    by the operator's switch" (an ARMED host shell) or "never allowed in the
    first place" depending entirely on this slot.

    Only built when the veto actually CHANGED ``host_bash`` (a session grant
    that was already ``banned`` refuses the category on its own and keeps the
    blame), so the ordinary resolution path stays a plain ``dict``.
    """

    __slots__ = (
        "_host_resource_veto",
        "_host_resource_veto_grant",
        "_ceiling_annotations",
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._host_resource_veto = True
        self._host_resource_veto_grant: Any = None
        self._ceiling_annotations: Dict[str, Dict[str, Any]] = {}


def _mark_host_resource_veto(result: Dict[str, Any]) -> Dict[str, Any]:
    """Return *result* carrying the host-resource-policy veto provenance.

    The caller overwrites ``host_bash`` with ``banned`` immediately after this
    call, so the PRE-veto grant is recorded here -- as it was on *result* --
    before that overwrite happens.  No signature change: the pre-veto grant is
    read off the mapping being wrapped.
    """
    wrapped = _HostResourceVetoDict(result)
    wrapped._host_resource_veto_grant = result.get("host_bash")
    annotations = getattr(result, "_ceiling_annotations", None)
    if annotations:
        wrapped._ceiling_annotations = dict(annotations)
    return wrapped


def _host_resource_veto_of(effective: Dict[str, Any]) -> bool:
    """True when the workspace host-resource policy is what refuses the call."""
    return bool(getattr(effective, "_host_resource_veto", False))


#: Grant values that refuse a category OUTRIGHT (no usable access at all) --
#: as opposed to a lower-but-usable level (``read`` when ``write`` is asked
#: for), which still lets the session use the category.
_REFUSAL_GRANT_VALUES = frozenset({"banned", "none", "deny", "denied"})


def _is_refusal_grant(value: Any) -> bool:
    """True when *value* refuses the category outright.

    ``False`` (boolean categories such as ``container``), ``None`` and the
    ``banned``/``none``/``deny`` grant strings are refusals; ``ask``, ``read``,
    ``write``, ``allow``, ``connect`` etc. are usable grants.
    """
    if value is False or value is None:
        return True
    if isinstance(value, str):
        return value.strip().lower() in _REFUSAL_GRANT_VALUES
    return False


def host_bash_grant_enabled(value: Any) -> bool:
    """True when *value* GRANTS the host shell (``host_bash`` == ``allow``).

    The single owner of "is this host_bash grant ENABLED", shared by
    :func:`host_bash_state` so the caller (and therefore the UI badge) never
    re-derives it.  ``allow`` is the only enabled level in the host_bash
    vocabulary (``banned`` refuses, ``ask`` would only prompt -- neither grants
    the host shell); a bare ``True`` (boolean spelling) is accepted as
    ``allow``.  Everything else, including ``None``, is NOT enabled.
    """
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().lower() == "allow"
    return False


def host_bash_state(effective: Dict[str, Any]) -> str:
    """Return the host-shell state of *effective*: ``live`` / ``armed`` / ``off``.

    ``live``   -- the grant enables the host shell and the workspace
                  host-resource policy does not veto it (the RED chip).
    ``armed``  -- the grant enables the host shell but the workspace
                  host-execution switch is OFF, so the veto forced ``host_bash``
                  to ``banned`` anyway (the AMBER chip: permitted by the grant,
                  refused today).
    ``off``    -- the grant does not enable the host shell, so there is nothing
                  to badge -- whether or not the policy veto fired.

    Server-authoritative on purpose.  ``effective["host_bash"]`` alone cannot
    tell ``armed`` from ``off`` -- the veto overwrites it with ``banned`` in
    BOTH cases -- so the pre-veto grant recorded on the veto carrier is the
    only distinction, and it lives here, not in the client.
    """
    if _host_resource_veto_of(effective):
        grant = getattr(effective, "_host_resource_veto_grant", None)
        return "armed" if host_bash_grant_enabled(grant) else "off"
    if host_bash_grant_enabled(effective.get("host_bash")):
        return "live"
    return "off"


def _denial_layer_label(effective: Dict[str, Any], ceiling_level: str) -> str:
    """Name the layer whose grant actually denies the call.

    Precedence follows the resolution order: the workspace host-resource policy
    veto is recorded only when it is the value that refuses ``host_bash``; the
    workspace ceiling is named only when it is what lowered the grant below the
    requirement; everything else is the session's own grant.
    """
    if _host_resource_veto_of(effective):
        return "workspace host-resource policy"
    if ceiling_level:
        return f"workspace ceiling ({ceiling_level})"
    return "session grant"


def _denial_clause(
    category: str,
    allowed: Any,
    effective: Dict[str, Any],
    ceiling_level: str,
) -> str:
    """Return the ``but ...`` clause of a category denial, naming the denier.

    A REFUSAL grant (``banned`` / ``none`` / ``False``) means the effective
    permissions do not allow the category at all: the historical
    ``but session allows host_bash:banned`` clause contradicted itself, and it
    blamed the session grant even when a workspace layer (the host-resource
    policy veto) had forced the value.  Such a denial names the layer that
    actually denies the call instead.  Every non-refusal grant keeps the
    historical clause byte-identical.

    When the whole profile was forced onto the deny-all fail-closed shape, the
    caller's trailing ``(fail-closed: <cause>)`` note already names the layer,
    so no ``(denied by: ...)`` is appended here.
    """
    if not _is_refusal_grant(allowed):
        return f"but session allows {category}:{allowed}"
    clause = f"but the effective grant is {category}:{allowed}"
    if not _fail_closed_reason_of(effective):
        clause += f" (denied by: {_denial_layer_label(effective, ceiling_level)})"
    return clause


def _ceiling_level_label(value: Any) -> str:
    """Render a raw workspace ceiling value as a stable message label."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value).lower()


def _merge_with_capabilities(
    session: SessionPermissions, workspace: WorkspaceCapabilities
) -> Dict[str, Any]:
    """Merge a session profile with workspace capabilities (no ceiling).

    This is the capability-merge tail of :func:`get_effective_permissions`:
    the filesystem_write / allow_network / allow_docker / git_available caps
    applied on top of a session profile.  Kept as a helper so the same merge
    can be run over the pre-ceiling and post-ceiling session profiles; the
    diff between the two results isolates the categories the workspace
    ceiling actually restricted.
    """

    # ── Filesystem ──────────────────────────────────────────────────────
    # Workspace filesystem_write caps write access; if False, downgrade the
    # LEVEL to read (the capability never touches the policy axis).
    fs: Any = session.filesystem
    fs_policy = permission_axis.POLICY_ALLOW
    if isinstance(fs, dict):
        try:
            fs_level, fs_policy = permission_axis.parse_permission(fs)
        except permission_axis.InvalidPermissionError:
            fs_level, fs_policy = (
                permission_axis.DENY_LEVEL,
                permission_axis.POLICY_ALLOW,
            )
        else:
            fs_level = permission_axis.effective_level(fs_level, fs_policy)
            if fs_policy == permission_axis.POLICY_DENY:
                fs_policy = permission_axis.POLICY_ALLOW
        if not workspace.filesystem_write and fs_level == "write":
            fs_level = "read"
        fs = permission_axis.to_wire(fs_level, fs_policy)
    elif not workspace.filesystem_write and fs == "write":
        fs = "read"  # downgrade write → read
    # (read / none / banned / ask pass through unchanged)

    # ── Network ─────────────────────────────────────────────────────────
    net: Any = _min_permission(session.network, workspace.allow_network)

    # ── Container ───────────────────────────────────────────────────────
    container: Any = session.container and workspace.allow_docker

    # ── Git ─────────────────────────────────────────────────────────────
    # The single ``git`` level is capped by the workspace capability.
    git: Any = _min_permission(session.git, workspace.git_available)

    return {
        "filesystem": fs,
        "network": net,
        "container": container,
        "git": git,
        "mcp": session.mcp,
        "host_bash": session.host_bash,
        "ci": getattr(session, "ci", "banned"),
        "credential": getattr(session, "credential", "banned"),
        "visual": getattr(session, "visual", "banned"),
    }


def _annotate_ceiling_changes(
    base_eff: Dict[str, Any],
    capped_eff: Dict[str, Any],
    workspace_permissions: Dict[str, Any],
) -> Optional["_CeilingAnnotatedDict"]:
    """Return an annotated copy of *capped_eff*, or ``None`` if no category
    changed (or none is attributable to a ceiling resource).

    Every category whose merged value differs between the pre-ceiling
    (*base_eff*) and post-ceiling (*capped_eff*) capability merges was
    restricted by the workspace ceiling — the merge is identical for both
    profiles, so capability-driven caps (filesystem_write / allow_docker /
    allow_network / git_available) affect both equally and never show up in
    the diff.  Each annotation records the pre-ceiling value (``pre``) and
    the responsible ceiling's level label.
    """

    changed = [key for key in base_eff if base_eff[key] != capped_eff.get(key)]
    if not changed:
        return None

    # Raw ceiling level per session key it caps (later entries win, matching
    # apply_workspace_ceiling's iteration order).
    level_by_session_key: Dict[str, str] = {}
    for resource, value in workspace_permissions.items():
        session_key = _WORKSPACE_RESOURCE_MAP.get(resource)
        if session_key is None:
            continue  # unknown resource: apply_workspace_ceiling ignores it
        level_by_session_key[session_key] = _ceiling_level_label(value)

    annotated = _CeilingAnnotatedDict(capped_eff)
    for key in changed:
        label = level_by_session_key.get(key)
        if label is None:
            continue  # no attributable ceiling: leave unannotated
        annotated._ceiling_annotations[key] = {
            "pre": base_eff[key],
            "level": label,
        }
    if not annotated._ceiling_annotations:
        return None
    return annotated


def _ceiling_denial_note(
    category: str,
    required_value: str,
    effective: Dict[str, Any],
) -> str:
    """Return the ceiling level label when *this* denial is caused by the
    workspace ceiling, else an empty string.

    The denial is attributed to the workspace ceiling only when the
    pre-ceiling session value (annotation ``pre``) satisfies
    *required_value* — i.e. removing the ceiling would flip the denial into
    an allow.  In every other case the caller returns its current message
    byte-identical.
    """
    annotations = getattr(effective, "_ceiling_annotations", None)
    if not annotations:
        return ""
    annotation = annotations.get(category)
    if annotation is None:
        return ""
    if level_satisfies(category, required_value, annotation["pre"]) is not True:
        # The session grant alone was already insufficient — the denial is
        # not caused by the workspace ceiling.
        return ""
    return str(annotation["level"])


# ── Session-exceeds-workspace-ceiling contradiction ───────────────────────────────────
# A first-class classification for the case where the SESSION grant sits
# strictly ABOVE the workspace ceiling for a resource: the ceiling (not the
# session grant) is what denies the call, yet the session profile itself is
# the inconsistency -- it was granted more than the workspace permits, so one
# of the two sides must be corrected.  The human denial text and the REST/GUI
# contract both derive from this value rather than a string match on the
# message, so the reason is machine-readable.
REASON_SESSION_EXCEEDS_WORKSPACE_CEILING = "session_exceeds_workspace_ceiling"

#: Operator-facing corrective guidance emitted with every
#: :data:`REASON_SESSION_EXCEEDS_WORKSPACE_CEILING` contradiction.
SESSION_EXCEEDS_WORKSPACE_CEILING_GUIDANCE = (
    "Correct either the workspace ceiling or the session grant."
)

#: ``host_bash`` ranks on its own scale -- ``banned < ask < allow`` -- which is
#: NOT the shared ``WORKSPACE_CEILING_LEVELS_RANKS`` table (``allow`` is absent
#: there and ``ask`` means something else).  Mirrors the private map used
#: inside :func:`apply_workspace_ceiling` so the strict-above test agrees with
#: the capping the gate actually performed.
_HOST_BASH_CEILING_RANKS: Dict[str, float] = {
    "banned": 0.0,
    "ask": 1.0,
    "allow": 2.0,
}


def _ceiling_scale_rank(session_key: str, value: Any) -> Optional[float]:
    """Rank a session *or* ceiling *value* on *session_key*'s ceiling scale.

    Uses the SAME rank table the ceiling machinery uses
    (``WORKSPACE_CEILING_LEVELS_RANKS`` for the generic scale; the private
    ``banned < ask < allow`` scale for ``host_bash``; the boolean scale for
    ``container``) so a "session is strictly above the ceiling" test agrees
    with :func:`apply_workspace_ceiling`.  Returns ``None`` when the value is
    not on the key's scale (rank undecidable).
    """
    if session_key == "host_bash":
        if isinstance(value, bool):
            return 2.0 if value else 0.0
        label = str(value).lower()
        if label == "true":
            return 2.0
        if label == "false":
            return 0.0
        return _HOST_BASH_CEILING_RANKS.get(label)
    if isinstance(value, bool):
        return 3.0 if value else 0.0
    label = str(value).lower()
    if label == "true":
        return 3.0
    if label == "false":
        return 0.0
    return _WORKSPACE_CEILING_LEVELS.get(label)


def _ceiling_contradiction_for(
    session_key: str, annotation: Optional[Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    """Classify one ceiling annotation as a session-exceeds-ceiling case.

    Returns the structured reason dict when the annotation's pre-ceiling
    SESSION value ranks strictly ABOVE the annotation's ceiling level, else
    ``None`` (equal / below / undecidable ranks are not a contradiction).
    """
    if not annotation:
        return None
    pre = annotation.get("pre")
    level = annotation.get("level")
    session_rank = _ceiling_scale_rank(session_key, pre)
    ceiling_rank = _ceiling_scale_rank(session_key, level)
    if session_rank is None or ceiling_rank is None:
        return None
    if session_rank <= ceiling_rank:
        return None
    return {
        "resource": session_key,
        "session_value": pre,
        "workspace_value": level,
        "reason": REASON_SESSION_EXCEEDS_WORKSPACE_CEILING,
        "guidance": SESSION_EXCEEDS_WORKSPACE_CEILING_GUIDANCE,
    }


def _ceiling_annotations_of(effective: Dict[str, Any]) -> Dict[str, Any]:
    """Return the ceiling-annotation map carried by *effective*, or ``{}``."""
    return getattr(effective, "_ceiling_annotations", None) or {}


def ceiling_levels(effective: Dict[str, Any]) -> Dict[str, Any]:
    """Return ``{resource: ceiling_level}`` for every resource the workspace
    ceiling actually restricted (derived from the gate's ceiling provenance),
    or ``{}`` when no ceiling applied.

    Read-only: this only reads ``_ceiling_annotations``; it never changes how
    the gate writes or interprets them.
    """
    return {
        key: annotation.get("level")
        for key, annotation in _ceiling_annotations_of(effective).items()
        if isinstance(annotation, dict)
    }


def ceiling_contradictions(effective: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Return one structured reason dict per resource whose session grant sits
    strictly above its workspace ceiling (see
    :data:`REASON_SESSION_EXCEEDS_WORKSPACE_CEILING`).

    Each entry carries ``resource``, ``session_value`` (the pre-ceiling SESSION
    grant), ``workspace_value`` (the ceiling level), ``reason`` (the canonical
    code) and ``guidance`` (operator-facing corrective text).  Dependency-free
    and first-class -- it reads the gate's ceiling provenance, not the human
    message.  Empty list when there is no contradiction.
    """
    result: List[Dict[str, Any]] = []
    for session_key, annotation in _ceiling_annotations_of(effective).items():
        contradiction = _ceiling_contradiction_for(session_key, annotation)
        if contradiction is not None:
            result.append(contradiction)
    return result


def _session_exceeds_ceiling_message(
    session_key: str, effective: Dict[str, Any]
) -> str:
    """Return the operator-approved contradiction sentence for *session_key*
    when its SESSION grant sits strictly above the workspace ceiling, else ``""``.

    The sentence names the SESSION's pre-ceiling value and the CEILING value --
    never the capped/effective value -- so the denial no longer mislabels the
    post-cap value as the session's own grant.
    """
    annotation = _ceiling_annotations_of(effective).get(session_key)
    contradiction = _ceiling_contradiction_for(session_key, annotation)
    if contradiction is None:
        return ""
    return (
        f"Session permission for {contradiction['resource']} is "
        f"{contradiction['session_value']}, but workspace ceiling is "
        f"{contradiction['workspace_value']}. The session exceeds the ceiling. "
        f"{contradiction['guidance']}"
    )


def _read_disk_permission_sources(
    workspace_id: Any,
    session_id: Any,
) -> tuple:
    """Read ``(session_grants, workspace_ceiling)`` from the vault permission store.

    RAISES on ANY failure (missing/corrupt sidecar or config, I/O error,
    unexpected exception) — it never swallows.  This is the unknown-*I/O*
    direction of the module fail-policy: callers choose a fail-CLOSED response
    (most restrictive) that suits them:

    * :func:`get_effective_permissions` (disk mode) substitutes the deny-all
      session + deny-all ceiling so a disk-mode caller never receives default
      grants.
    * :func:`resolve_container_config` (``use_disk=True``) substitutes the same
      deny-all session + deny-all ceiling (fail closed): the caller-supplied
      in-memory session is never used as a fallback.

    When ``session_id`` is ``None`` there is no session sidecar to read: the
    workspace-only envelope uses the designed-default :class:`SessionPermissions`
    (NOT an unreadable-store sentinel).  The workspace CEILING is still required
    from disk and still raises on failure.

    Imports are lazy so the in-memory path never depends on
    ``thoughtmachine.permission_store`` / ``thoughtmachine.vault``.
    """
    import thoughtmachine.vault as _vault_module
    from thoughtmachine.permission_store import (
        PermissionStoreError,
        read_session_permissions,
        workspace_ceiling,
    )

    _vault_root = _vault_module.vault_root()
    if session_id is None:
        # Workspace-only envelope: there is no session sidecar to read, so use
        # the designed-default SessionPermissions (NOT an unreadable-store
        # sentinel).  The workspace CEILING below is still read from disk and
        # still raises on failure.
        grants = SessionPermissions().model_dump()
    else:
        grants = read_session_permissions(_vault_root, workspace_id, session_id)
    ceiling = workspace_ceiling(_vault_root, workspace_id)
    if not ceiling:
        # A PRESENT workspace config.json whose ceiling is EMPTY (no
        # ``permissions`` key at all -- the store's documented ``{}`` -- or an
        # explicitly empty map) must fail CLOSED exactly like an UNREADABLE
        # config, never resolve to "no ceiling".  An empty ceiling applied by
        # ``apply_workspace_ceiling`` is a NO-OP, so returning it here would
        # leave the session grants uncapped (fail-OPEN).  RAISING routes both
        # disk-mode callers through their EXISTING fail-closed substitution
        # (``_DISK_FAIL_CLOSED_SESSION`` + ``_DISK_FAIL_CLOSED_CEILING``)
        # rather than inventing a new sentinel.
        raise PermissionStoreError(
            "workspace ceiling config present but empty for workspace "
            f"{workspace_id!r}: no 'permissions' ceiling to apply; "
            "failing closed"
        )
    return grants, ceiling


def _collapse_policy_axis(grants: Dict[str, Any], *, layer: str) -> Dict[str, Any]:
    """Collapse the session-policy axis of *grants* onto FLAT LEVELS.

    Every NESTED (two-axis) stored value is read through
    :mod:`security.permission_axis` -- the SINGLE parser -- and replaced by the
    level that actually applies: a ``policy: deny`` collapses to the grain's
    deny token (``banned``, or ``False`` for ``container``) and therefore
    carries no policy of its own afterwards.

    A nested ``ask`` policy SURVIVES here, serialised back by ``to_wire`` as
    the nested pair it arrived as: flattening it to a bare level would turn a
    prompted grant into a silent one.  A nested value that cannot be read at
    all fails CLOSED to the grain's deny token (and says so at *layer*).

    LEGACY SCALARS ARE PASSED THROUGH UNTOUCHED (byte-identical): they carry
    no policy, and every existing coercion/drop path downstream still governs
    them exactly as before.
    """
    collapsed: Dict[str, Any] = {}
    for key, value in grants.items():
        if not isinstance(value, dict):
            collapsed[key] = value
            continue
        try:
            level, policy = permission_axis.parse_permission(value)
        except permission_axis.InvalidPermissionError as exc:
            logger.warning(
                "%s: session permission %r for %r: %s; failing CLOSED to the "
                "deny token",
                layer,
                value,
                key,
                exc,
            )
            collapsed[key] = (
                permission_axis.DENY_LEVEL_BOOLEAN
                if key == "container"
                else permission_axis.DENY_LEVEL
            )
            continue
        level = permission_axis.effective_level(level, policy)
        if policy == permission_axis.POLICY_DENY:
            policy = permission_axis.POLICY_ALLOW
        collapsed[key] = permission_axis.to_wire(level, policy)
    return collapsed


def get_effective_permissions(
    session: SessionPermissions,
    workspace: WorkspaceCapabilities,
    workspace_permissions: Optional[Dict[str, Any]] = None,
    *,
    session_id: Optional[str] = None,
    workspace_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Merge the session's permission profile with the workspace's capabilities.

    Returns a flat dict with the six canonical permission category keys::

        {"filesystem": ..., "network": ..., "container": ...,
         "git": ..., "mcp": ..., "host_bash": ...}

    ``host_bash`` is capped by the workspace ceiling inside
    :func:`apply_workspace_ceiling` (its own ``banned < ask < allow``
    scale) and is otherwise the session value directly.

    Each value is either a boolean (``True`` / ``False``) for hard allow/deny,
    a string level (``"write"``, ``"read"``, ``"none"``, ``"banned"``, ``"ask"``, ``"outbound"``),
    or ``False`` if the workspace forbids the operation.  ``git`` is merged
    with ``workspace.git_available`` via ``_min_permission``.

    Args:
        workspace_permissions:
            Optional workspace-level permission ceilings — a dict mapping
            workspace resource names (``filesystem``, ``container``,
            ``host_bash``, ``git``, ``network``, ``mcp``) to their maximum
            allowed level (e.g.
            ``{"filesystem": "read", "container": False}``).  ``container``
            is the canonical boolean ceiling; the legacy alias ``docker`` is
            also accepted and normalised onto ``container`` (write-level
            allows the container session grant, anything stricter denies it).
            Applied to the session profile BEFORE the workspace-capability
            merge via :func:`apply_workspace_ceiling`, so a session can never
            exceed the workspace's declared ceiling for this workspace.
        session_id / workspace_id:
            Keyword-only arguments enabling **disk mode**.  When BOTH are
            supplied, the session grant profile and the workspace permission
            ceiling are loaded from the vault permission store
            (``thoughtmachine.permission_store``)
            under ``<vault>/workspaces/<workspace_id>/sessions/<session_id>``
            and ``<vault>/workspaces/<workspace_id>/config.json``
            respectively, instead of being taken from the *session* and
            *workspace_permissions* arguments.  The stored grants replace the
            *session* argument; the stored ceiling replaces
            *workspace_permissions* (any supplied ``workspace_permissions`` is
            ignored); the *workspace* capabilities argument
            is still merged below.

    Precedence rule:
        When both ``session_id`` and ``workspace_id`` are supplied the disk
        read is authoritative: the stored grant profile and ceiling are used
        and any supplied ``workspace_permissions`` is ignored.  When the ids
        are not both supplied, a supplied ``workspace_permissions`` governs
        as before (legacy behaviour unchanged).

    Fail-closed contract (unknown *I/O*):
        Disk mode never fabricates permissive defaults.  If the store is
        missing, corrupt, or raises for any reason -- the unknown-*I/O*
        direction of the module fail-policy -- the session resolves to a
        deny-all profile (every category ``banned`` / ``False``) and the
        ceiling to a deny-all ceiling, so the merged result is the all-denied
        shape rather than an accidental grant.  (An unknown ceiling *value*
        fails CLOSED as well — the offending grain is DENIED — and an unknown
        ceiling *resource* key denies the whole effective set; see
        :func:`apply_workspace_ceiling`.)

    Absent-grant rule:
        ``SessionPermissions`` carries safe pydantic defaults (filesystem
        ``read``, git ``read``; network / mcp / host_bash ``banned``;
        container ``False``).  A grant set that is missing a
        key resolves to that key's default -- never an accidental denial of
        a default.  Ceilings and workspace capabilities only ever lower
        those values further; a ceiling-only passthrough that would lift a
        default-banned key (e.g. ``network``) into a grant would be a
        regression, which is why the full default-filled profile is kept.
    """
    # ── Disk-mode dispatch ──────────────────────────────────────────────────────────────────────────────────────────────────
    # Both ids supplied (the disk read is authoritative): the grant profile
    # and the ceiling come from the vault permission store.  Imports are
    # lazy so the legacy in-memory path never depends on permission_store /
    # vault.  Any store error fails CLOSED (deny-all session + deny-all
    # ceiling); the merged result below can then only be restrictive.
    fail_closed_reason: str = ""
    if session_id is not None and workspace_id is not None:
        try:
            disk_grants, disk_ceiling = _read_disk_permission_sources(
                workspace_id, session_id
            )
        except Exception as exc:
            # Fail CLOSED, but never silently: an unreadable vault store
            # (missing/corrupt sidecar or config, I/O error, unexpected
            # exception) must be observable rather than indistinguishable
            # from an honest all-banned grant set.
            logger.warning(
                "get_effective_permissions: vault permission read failed "
                "(workspace_id=%s session_id=%s): %s; failing CLOSED",
                workspace_id,
                session_id,
                type(exc).__name__,
            )
            # Capture the SAME cause for the operator-facing denial below:
            # the exception type plus its message (the message carries the
            # "not found" / "corrupt (invalid JSON)" / "unreadable"
            # distinction the bare type name cannot).
            fail_closed_reason = f"{type(exc).__name__}: {exc}"
            session = _DISK_FAIL_CLOSED_SESSION
            workspace_permissions = _DISK_FAIL_CLOSED_CEILING
        else:
            try:
                # Belt-and-braces: read_session_permissions already returns
                # catalog-clean grants (the store coerces on every read and
                # write), but re-coercing at the gate boundary keeps a
                # non-catalog key from ever reaching SessionPermissions.
                # coerce_resource_permissions never raises; the except below
                # still guards the constructor.
                session = SessionPermissions(
                    **coerce_resource_permissions(
                        _collapse_policy_axis(
                            disk_grants, layer="the permission gate (disk read)"
                        )
                    )
                )
            except Exception as exc:
                # Unreadable grant record -> deny-all session; the disk
                # ceiling still applies on top of it.  Never SILENT: name the
                # cause on the log AND carry the SAME cause to the
                # operator-facing denial below via ``fail_closed_reason``.
                # This handler runs in the ``else`` of the disk read, so the
                # outer handler did NOT fire and no reason is recorded yet.
                logger.warning(
                    "get_effective_permissions: session grant record "
                    "unreadable (workspace_id=%s session_id=%s): %s: %s; "
                    "failing CLOSED",
                    workspace_id,
                    session_id,
                    type(exc).__name__,
                    exc,
                )
                fail_closed_reason = f"{type(exc).__name__}: {exc}"
                session = _DISK_FAIL_CLOSED_SESSION
            workspace_permissions = disk_ceiling

    # ── Workspace permission ceiling ────────────────────────────────────
    # The workspace's permission map is a hard ceiling on the session's
    # permission levels; apply it to the raw session profile first.  The
    # workspace-capability merge below can then only make the result more
    # restrictive, never raise the session back above the ceiling.
    # ``base_session`` is kept so the ceiling's effect can be isolated: the
    # same capability merge over the pre-ceiling profile reveals exactly
    # which categories the workspace ceiling restricted (see
    # _annotate_ceiling_changes).
    base_session = session
    if workspace_permissions:
        raw = session.model_dump() if hasattr(session, "model_dump") else dict(session.__dict__)
        capped = cap(raw, workspace_permissions)
        try:
            session = SessionPermissions(**capped)
        except Exception:
            # The ceiling produced a profile SessionPermissions rejects.
            # Retry ONCE through the resource catalog -- the SAME boundary
            # coercion/validation idiom used for the disk-grant read above
            # (``SessionPermissions(**coerce_resource_permissions(...))``).
            # coerce_resource_permissions drops any entry that is not a valid
            # catalog level, so a clamp that CHANGES the mapping proves the
            # ceiling emitted data the schema cannot represent: the ceiling is
            # unusable, so fail CLOSED to the deny-all session rather than
            # silently keeping the un-capped, fail-open session.
            try:
                coerced = coerce_resource_permissions(capped)
                if coerced != capped:
                    raise ValueError(
                        "workspace ceiling produced non-catalog session entries"
                    )
                session = SessionPermissions(**coerced)
            except Exception as exc:
                # The workspace ceiling is UNUSABLE (its clamp produced a
                # profile the schema rejects AND the catalog retry could not
                # reconcile) -> deny-all session, observable rather than
                # silent.  Preserve an ALREADY-recorded cause (the unreadable
                # record from the re-coercion above): that root cause must not
                # be clobbered by this downstream ceiling failure.
                logger.warning(
                    "get_effective_permissions: workspace ceiling unusable "
                    "(workspace_id=%s session_id=%s): %s: %s; failing CLOSED",
                    workspace_id,
                    session_id,
                    type(exc).__name__,
                    exc,
                )
                if not fail_closed_reason:
                    fail_closed_reason = f"{type(exc).__name__}: {exc}"
                session = _DISK_FAIL_CLOSED_SESSION

    # ── Capability merge over the (possibly ceiling-capped) session ───────
    effective = _merge_with_capabilities(session, workspace)

    # When the workspace ceiling actually lowered the session profile, run
    # the SAME capability merge over the pre-ceiling profile: the diff then
    # isolates exactly which categories the ceiling restricted (capability
    # caps — filesystem_write / allow_docker / allow_network / git_available
    # — hit both merges equally and are never attributed to the ceiling).
    # The annotated result is a plain-dict subclass whose content is
    # identical; when nothing changed (or there is no ceiling) the plain
    # dict is returned, so the common path is byte-for-byte unchanged.
    # A deny-all session produced by an UNUSABLE ceiling (or an unreadable
    # grant store) carries no ceiling-change annotation: the all-banned
    # profile was not caused by a legitimate ceiling reduction, so attributing
    # categories to the workspace ceiling would be misleading.  Suppress the
    # annotation whenever the effective session is the fail-closed sentinel.
    result: Dict[str, Any] = effective
    if (
        workspace_permissions
        and session is not base_session
        and session is not _DISK_FAIL_CLOSED_SESSION
    ):
        base_eff = _merge_with_capabilities(base_session, workspace)
        annotated = _annotate_ceiling_changes(
            base_eff, effective, workspace_permissions
        )
        if annotated is not None:
            result = annotated

    # ── Workspace host-resource ceiling (allow_host_resources) ───────────
    # The workspace operator's top-level ``allow_host_resources`` policy is a
    # hard, absolute gate on the ``host_bash`` resource: a missing key, an
    # absent / null / false value, or a missing/unreadable workspace config
    # denies host execution regardless of what the session grant says, while
    # ONLY the JSON boolean ``true`` enables it -- the
    # reader is strict (``.get("allow_host_resources") is True``), so e.g.
    # the string "yes" or the number 1 do NOT enable host resources.  See
    # tools.host_resource_policy.workspace_allows_host_resources, the single
    # source of truth for the exact type semantics.  It is enforced HERE, in
    # the resolution layer, so every consumer of the effective dict sees the
    # denial -- the in-tool check in tools/host_bash_tool.py is skipped
    # whenever no workspace id is attached, and resolving it here closes that
    # gap without duplicating policy.  The reader is fail-closed and never
    # raises for any id; the import failing (the policy module unavailable)
    # denies, and an unresolvable vault root can also raise ``RuntimeError``
    # out of the reader (``load_workspace_config`` calls ``vault_root()``
    # outside its fail-closed guard), which the handlers below deny too.  The
    # override is applied AFTER the ceiling annotation so a host_bash ban is
    # never misattributed to the workspace *permissions* ceiling.
    try:
        from tools.host_resource_policy import workspace_allows_host_resources

        _workspace_allows_host_resources = workspace_allows_host_resources(
            workspace_id
        )
    except ImportError:
        _workspace_allows_host_resources = False
    except RuntimeError as e:
        logger.warning("host-resource policy: vault_root unresolvable: %s", e)
        _workspace_allows_host_resources = False
    if not _workspace_allows_host_resources:
        # Record the veto when -- and only when -- the policy is what actually
        # refuses host_bash: a grant that was already ``banned`` refuses on its
        # own and keeps the blame, so the ordinary path stays a plain dict and
        # a denial never charges the session grant for the operator's policy.
        if not _is_refusal_grant(result.get("host_bash")):
            result = _mark_host_resource_veto(result)
        result["host_bash"] = "banned"

    # Surface the fail-closed cause on the RETURNED mapping so an
    # operator-facing denial can name it (the warning above is internal-only).
    # A FRESH carrier is built per call and the shared sentinels are never
    # written to, so a fail-closed cause can never leak into another
    # session/thread's resolution.  Wrapping the plain merged dict is lossless:
    # a fail-closed store read never produces a ``_CeilingAnnotatedDict``.  Its
    # ``workspace_permissions`` is the deny-all ``_DISK_FAIL_CLOSED_CEILING``,
    # which cannot lower the already-maximally-restrictive
    # ``_DISK_FAIL_CLOSED_SESSION``, so ``_annotate_ceiling_changes`` finds no
    # category the ceiling restricted and returns None.  (The annotation block
    # may still be entered -- the ceiling clamp reassigns ``session`` to a
    # fresh, value-identical ``SessionPermissions``, defeating the
    # ``session is not _DISK_FAIL_CLOSED_SESSION`` guard -- but it yields no
    # annotation, leaving ``result`` the plain merged dict wrapped below.)
    if fail_closed_reason:
        fc_result = _FailClosedReasonDict(result)
        fc_result._fail_closed_reason = fail_closed_reason
        result = fc_result

    return result


# ══════════════════════════════════════════════════════════════════════════
#  Container config resolver
# ══════════════════════════════════════════════════════════════════════════


@dataclasses.dataclass(frozen=True)
class ContainerConfig:
    """Resolved, immutable container configuration for a single container.

    Produced by :func:`resolve_container_config`. All fields are derived purely
    from the supplied permissions + capabilities; nothing here performs IO.
    """

    network_mode: str
    workspace_mode: str
    effective: dict
    lifecycle_class: str


@dataclasses.dataclass(frozen=True)
class ContainerConfigError:
    """Fail-closed error result for :func:`resolve_container_config`.

    A plain frozen dataclass — it deliberately implements *no* mapping
    protocol (no ``__getitem__``/``__contains__``/``get``) so that callers
    cannot accidentally treat an error as a successful config.
    """

    code: str
    message: str = ""


def resolve_container_config(
    permissions: Any,
    capabilities: Optional[WorkspaceCapabilities],
    lifecycle_class: str,
    *,
    session_id: Optional[str] = None,
    workspace_id: Optional[str] = None,
    use_disk: bool = False,
) -> ContainerConfig | ContainerConfigError:
    """Resolve the container configuration from permissions + capabilities.

    This is a **total** and **fail-closed** replacement for the old
    ``get_expected_container_config`` helper:

    * **Pure by default** — it performs no filesystem, vault, environment or
      network IO unless explicitly opted in with ``use_disk=True``; otherwise
      everything is derived from the three positional arguments.  With
      ``use_disk=True`` a non-``None`` ``workspace_id`` is REQUIRED: the
      workspace ceiling (and, when ``session_id`` is supplied, the session
      grants) are read from the vault permission store
      (``thoughtmachine.permission_store``) and the disk is the source of truth
      — the in-memory ``permissions`` argument is ignored.  A ``None``
      ``session_id`` is a legitimate workspace-only request: there is no session
      sidecar to read, so the designed-default session grants are used and the
      workspace ceiling still comes from disk.  ``use_disk=True`` with a
      ``None`` ``workspace_id`` yields
      ``ContainerConfigError("workspace_id_required")`` — a workspace-only
      envelope cannot be resolved without a workspace id.  A store read failure
      is observable (a WARNING naming the ids) and fails closed (the deny-all
      session + deny-all ceiling) rather than using the caller-supplied
      in-memory session.
    * **Total** — it never raises; every input maps to exactly one
      :class:`ContainerConfig` or :class:`ContainerConfigError` value.
    * **Fail-closed** — any ambiguity (unknown lifecycle class, missing
      capabilities, malformed permissions) yields a
      :class:`ContainerConfigError` rather than a permissive default. In
      particular ``capabilities`` is *required* and is **never** silently
      replaced by a permissive ``WorkspaceCapabilities()`` default.

    Args:
        permissions: Either an existing ``SessionPermissions`` instance or a
            mapping of ``SessionPermissions`` field values (e.g. ``"network"``,
            ``"filesystem"``, ``"container"``).
        capabilities: A ``WorkspaceCapabilities`` instance. ``None`` is rejected
            with ``ContainerConfigError("capabilities_required")``.
        lifecycle_class: One of :data:`LIFECYCLE_CLASSES`.
        session_id: Optional session id.  With ``use_disk=True`` a ``None``
            session id requests the workspace-only envelope (designed-default
            session grants capped by the on-disk workspace ceiling); a
            non-``None`` id additionally reads the session sidecar from the
            vault store.
        workspace_id: Optional workspace id.  REQUIRED when ``use_disk=True``;
            ``use_disk=True`` with ``None`` yields
            ``ContainerConfigError("workspace_id_required")``.
        use_disk: Opt-in (default ``False``) to consult the vault permission
            store.  The disk read engages when ``use_disk`` is ``True`` — a
            non-``None`` ``workspace_id`` is then mandatory (else
            ``workspace_id_required``) and ``session_id`` may be ``None``
            (workspace-only).  On a store read failure the resolver logs a
            WARNING and fails closed (the deny-all session + deny-all
            ceiling).

    Returns:
        A :class:`ContainerConfig` on success, otherwise a
        :class:`ContainerConfigError`.
    """
    # 1. Validate lifecycle class first — cheap, deterministic, no IO.
    if not isinstance(lifecycle_class, str) or lifecycle_class not in LIFECYCLE_CLASSES:
        return ContainerConfigError(
            "unknown_lifecycle_class",
            f"lifecycle_class must be one of {LIFECYCLE_CLASSES}, got {lifecycle_class!r}",
        )

    # 2. Capabilities are required — reject rather than defaulting permissively.
    if capabilities is None:
        return ContainerConfigError(
            "capabilities_required",
            "capabilities must not be None; callers must supply WorkspaceCapabilities",
        )

    try:
        # 3. Normalise permissions into a SessionPermissions instance.
        if isinstance(permissions, SessionPermissions):
            session = permissions
        elif isinstance(permissions, Mapping):
            try:
                session = SessionPermissions(**permissions)
            except Exception as exc:
                return ContainerConfigError("bad_permissions", str(exc))
        else:
            return ContainerConfigError(
                "bad_permissions",
                "permissions must be a Mapping or SessionPermissions, "
                f"got {type(permissions).__name__}",
            )

        # 4. Merge permissions with capabilities.
        # Disk-mode (opt-in): when ``use_disk`` is True the vault permission
        # store is the source of truth and the in-memory ``session`` normalised
        # above is ignored.  A ``None`` ``workspace_id`` cannot resolve a
        # workspace-only envelope, so it is REFUSED with
        # ``workspace_id_required`` rather than fabricated.  A ``None``
        # ``session_id`` is legitimate: the workspace-only envelope uses the
        # designed-default session grants capped by the on-disk workspace
        # ceiling (there is no session sidecar to read).  A store read failure
        # is observable (WARNING naming the ids) and FAILS CLOSED: the deny-all
        # session + deny-all ceiling are substituted, so the caller's in-memory
        # ``session`` mirror can never override a store that cannot express its
        # ids.  When ``use_disk`` is False the legacy 2-arg in-memory merge is
        # used BYTE-FOR-BYTE.
        if use_disk:
            if workspace_id is None:
                return ContainerConfigError(
                    "workspace_id_required",
                    "workspace_id must not be None when use_disk=True: a "
                    "workspace-only permission envelope cannot be resolved "
                    "from disk without a workspace id",
                )
            try:
                disk_grants, disk_ceiling = _read_disk_permission_sources(
                    workspace_id, session_id
                )
                loaded = SessionPermissions(
                    **coerce_resource_permissions(
                        _collapse_policy_axis(
                            disk_grants,
                            layer="the permission gate (container config)",
                        )
                    )
                )
            except Exception as exc:
                logger.warning(
                    "resolve_container_config: vault permission read failed "
                    "(workspace_id=%s session_id=%s): %s; failing closed to "
                    "the deny-all profile",
                    workspace_id,
                    session_id,
                    type(exc).__name__,
                )
                eff = get_effective_permissions(
                    _DISK_FAIL_CLOSED_SESSION,
                    capabilities,
                    _DISK_FAIL_CLOSED_CEILING,
                )
                # Carry the SAME store-failure cause onto a FRESH per-call
                # carrier so the deny-all profile that flows onward NAMES the
                # cause -- not only the internal WARNING above.  The
                # conditional return below stores this SAME carrier object
                # (``effective=eff`` with NO copy) when a fail-closed cause is
                # present, so a downstream check_required_categories /
                # check_requires_resource call over ``cfg.effective`` renders
                # the ``(fail-closed: <ExcType>: <message>)`` suffix; a health
                # path (no cause) still returns the plain ``dict(eff)`` copy.
                eff = _FailClosedReasonDict(eff)
                eff._fail_closed_reason = f"{type(exc).__name__}: {exc}"
            else:
                eff = get_effective_permissions(
                    loaded, capabilities, disk_ceiling
                )
        else:
            eff = get_effective_permissions(session, capabilities)

        # 5. Network mode.
        network_mode = resolve_network_mode(eff.get("network"))

        # 6. Workspace mount mode.
        fs = eff.get("filesystem", "read")
        workspace_mode = "rw" if fs in ("write", "full") else "ro"

        # 7. Success.
        return ContainerConfig(
            network_mode=network_mode,
            workspace_mode=workspace_mode,
            effective=(eff if _fail_closed_reason_of(eff) else dict(eff)),
            lifecycle_class=lifecycle_class,
        )
    except Exception as exc:  # 8. Any unexpected failure is fail-closed.
        return ContainerConfigError("resolution_failed", str(exc))


# ══════════════════════════════════════════════════════════════════════════
#  Internal helpers
# ══════════════════════════════════════════════════════════════════════════


# The grant-versus-request comparison now lives in
# ``security.permission_axis.level_satisfies``: a required level is satisfied
# only by an allowed level of the SAME grain, on that grain's own ordered tier
# list (``resource_catalog.GRANT_LEVEL_TIERS``).  ``security_gate`` imports it
# at module level above, so both ``security_gate.level_satisfies`` and
# ``security.permission_axis.level_satisfies`` name the same function.


def check_atomic_operation(
    operation_required: str,
    effective_permissions: dict,
    tool_name: str,
    description: str = "",
) -> bool:
    """
    Synchronous in-tool re-check of an operation.
    Returns True if allowed, False if denied.
    A prompt-requiring disposition (a policy of 'ask' above the granted
    level) is treated as DENIED: no escalation is pre-approved here.
    """
    parts = operation_required.split(":", 1)
    if len(parts) != 2:
        logger.warning(
            "check_atomic_operation: malformed required '%s' for %s",
            operation_required, tool_name
        )
        return False

    category, required_value = parts
    allowed = effective_permissions.get(category)
    if allowed is None:
        logger.warning(
            "check_atomic_operation: unknown category '%s' for %s",
            category, tool_name
        )
        return False

    try:
        level, policy = permission_axis.parse_permission(allowed)
    except permission_axis.InvalidPermissionError as exc:
        logger.warning(
            "check_atomic_operation: unreadable permission %r for category "
            "'%s' (%s) for %s — denying by policy",
            allowed, category, exc, tool_name
        )
        return False
    disposition = permission_axis.needs_prompt(
        operation_required,
        permission_axis.effective_level(level, policy),
        policy,
    )
    if disposition == permission_axis.DISPOSITION_PROMPT:
        logger.warning(
            "check_atomic_operation: '%s' for %s would require user prompt (ASK) — denying by policy",
            operation_required, tool_name
        )
        return False
    return disposition == permission_axis.DISPOSITION_ALLOW


def check_requires_resource(
    requires_resource: str,
    effective_permissions: dict,
    tool_name: str,
    description: str = "",
) -> tuple:
    """Check that the session is allowed to use the resource a tool is bound to.

    Tools bound to a hidden resource (``requires_resource`` set, e.g. git)
    may only execute when the effective session permissions grant the
    resource's read grain (``RESOURCE_REGISTRY[resource]["permission"]:read``).
    Unknown resources fail closed.

    Returns:
        (bool, str): (True, "") when allowed; (False, denial message) otherwise.
    """
    entry = RESOURCE_REGISTRY.get(requires_resource)
    if entry is None:
        logger.warning(
            "check_requires_resource: unknown resource '%s' required by %s",
            requires_resource, tool_name,
        )
        return (
            False,
            f"Permission denied: unknown resource '{requires_resource}' required by tool '{tool_name}'.",
        )
    permission = entry["permission"]
    allowed = check_atomic_operation(
        f"{permission}:read",
        effective_permissions,
        tool_name,
        description=description,
    )
    if not allowed:
        ceiling_level = _ceiling_denial_note(permission, "read", effective_permissions)
        contradiction = (
            _session_exceeds_ceiling_message(permission, effective_permissions)
            if ceiling_level
            else ""
        )
        if contradiction:
            # The session grant sits ABOVE the workspace ceiling: the ceiling
            # (not the capped session value) denies the call, and the session
            # profile itself is the inconsistency -- name both sides truthfully.
            return (False, f"Permission denied: {contradiction}")
        message = (
            f"Permission denied: Tool requires resource '{requires_resource}' "
            f"(permission {permission}:read), but session does not allow it."
        )
        if ceiling_level:
            # The workspace permission ceiling is what blocks this call (the
            # session grant alone would allow it) — name it so the denial
            # explains why a permissive-looking session profile still refuses.
            message += f" (workspace ceiling: {ceiling_level})"
        fail_closed_reason = _fail_closed_reason_of(effective_permissions)
        if fail_closed_reason:
            # The effective profile was forced onto the deny-all fail-closed
            # shape by a gate-internal error (e.g. an unreadable vault
            # permission store): name that cause so the operator can tell it
            # apart from an honest all-banned grant set.
            message += f" (fail-closed: {fail_closed_reason})"
        return (False, message)
    return (True, "")


# ══════════════════════════════════════════════════════════════════════════
#  Main gate
# ══════════════════════════════════════════════════════════════════════════


def check_required_categories(
    required: List[str],
    effective: Dict[str, Any],
    tool_name: str,
    tool_args: Dict[str, Any],
    description: str,
    event_bus: Any = None,
    agent_id: str = "0",
    session_id: str = "",
    is_worker_context: bool = False,
) -> Tuple[bool, str]:
    """
    Check a tool's required categories against the effective permission dict.

    Args:
        required:
            List of ``"category:value"`` strings (e.g. ``["filesystem:write"]``).
        effective:
            Output of ``get_effective_permissions()``.
        tool_name:
            Name of the tool being checked (for prompt context).
        tool_args:
            The tool call arguments (for prompt context).
        description:
            Human-readable description of what the tool is about to do
            (obtained from ``tool_class.describe_action()``).
        event_bus:
            An ``EventBus`` instance used to publish ``SecurityPromptEvent``.
            Pass ``agent.events.global_event_bus`` in production.
        agent_id:
            Agent identifier string (for prompt context).
        session_id:
            Session identifier (for prompt context).
        is_worker_context:
            If True, the call originates from a worker where no interactive
            user is available — deny immediately without prompting.

    Returns:
        ``(True, "")`` if all checks pass.
        ``(False, error_message)`` if any check fails or the user denies.
    """

    ask_categories: List[str] = []
    prompts_needed = False

    for req in required:
        if ":" not in req:
            continue  # malformed, skip

        category, required_value = req.split(":", 1)
        allowed = effective.get(category)

        if allowed is None:
            return False, f"Permission denied: Unknown category '{category}' required by tool."

        try:
            level, policy = permission_axis.parse_permission(allowed)
        except permission_axis.InvalidPermissionError as exc:
            logger.warning(
                "check_required_categories: unreadable permission %r for "
                "category '%s' (%s); failing CLOSED",
                allowed, category, exc,
            )
            level, policy = (
                permission_axis.DENY_LEVEL,
                permission_axis.POLICY_ALLOW,
            )
        else:
            level = permission_axis.effective_level(level, policy)

        disposition = permission_axis.needs_prompt(req, level, policy)
        if required_value != required_value.strip():
            # A requirement value carrying whitespace (``"ci: read"``) is a
            # MALFORMED requirement, not another spelling of the tier. The
            # axis's token normalisation would fold it onto the trimmed
            # spelling and silently GRANT it; a requirement no tool declares
            # names no tier of the grain, so it fails CLOSED here.
            disposition = permission_axis.DISPOSITION_DENY

        if disposition == permission_axis.DISPOSITION_DENY:
            ceiling_level = _ceiling_denial_note(
                category, required_value, effective
            )
            contradiction = (
                _session_exceeds_ceiling_message(category, effective)
                if ceiling_level
                else ""
            )
            if contradiction:
                # The session grant sits ABOVE the workspace ceiling: name the
                # SESSION's pre-ceiling value and the CEILING value instead of
                # mislabelling the capped value as the session's own grant.
                return False, f"Permission denied: {contradiction}"
            # A refusal grant ("banned"/"none"/False) is never rendered as
            # "session allows ...": the clause names the layer that actually
            # denies the call (see ``_denial_clause``).
            clause = _denial_clause(category, level, effective, ceiling_level)
            if ceiling_level and not _is_refusal_grant(level):
                # The workspace permission ceiling is what blocks this call
                # (the session grant alone would allow it) — name it so the
                # denial explains why a permissive-looking session profile
                # still refuses.
                clause = f"{clause} (workspace ceiling: {ceiling_level})"
            message = (
                f"Permission denied: Tool requires {category}:{required_value}, "
                f"{clause}"
            )
            fail_closed_reason = _fail_closed_reason_of(effective)
            if fail_closed_reason:
                # The effective profile was forced onto the deny-all
                # fail-closed shape by a gate-internal error (e.g. an
                # unreadable vault permission store): name that cause so the
                # operator can tell it apart from an honest all-banned grant
                # set.
                message = f"{message} (fail-closed: {fail_closed_reason})"
            return False, message

        if disposition == permission_axis.DISPOSITION_PROMPT:
            prompts_needed = True
            ask_categories.append(req)

    if not prompts_needed:
        return True, ""

    # ── Worker context (no interactive user): deny immediately without blocking ──
    if event_bus is None or is_worker_context or isinstance(event_bus, NullEventBus):
        return False, (
            f"Permission denied: {', '.join(ask_categories)} required by "
            f"'{tool_name}' — ask requires interactive approval; not available in worker context."
        )

    # ── Prompt the user for approval ────────────────────────────────────
    request_id = str(uuid.uuid4())
    response_queue: queue.Queue = queue.Queue()
    if _pending_requests_lock is not None:
        with _pending_requests_lock:
            _pending_security_requests[request_id] = response_queue

    # Publish SecurityPromptEvent
    event = SecurityPromptEvent(
        data={
            "request_id": request_id,
            "agent_id": agent_id,
            "tool_name": tool_name,
            "capabilities": ask_categories,
            "arguments": tool_args,
            "session_id": session_id,
            "description": description,
        }
    )
    if event_bus is not None:
        event_bus.publish(event)

    # Wait for response
    # The wait is SLICED so the turn's STOP reaches this prompt: a 120-second
    # prompt wait must never sit behind a Stop press.  Only STOP is observed
    # here -- PAUSE is deliberately NOT, because a security prompt is a
    # user-facing question and pausing the turn does not answer it.
    # Slice order is the tree idiom (the host port's slice loop): STOP first,
    # then the deadline, then one bounded wait; ``queue.Empty`` only means
    # "nothing arrived inside this slice", so the loop goes round again.
    # Imported lazily: ``tools`` -> ``tools.git_info_tool`` ->
    # ``security.sandboxed_execution`` reaches this module, so a module-level
    # import here would re-open that cycle.
    from tools.cancellation import active_stop_event

    stop = None
    response = None
    deadline = time.monotonic() + PROMPT_TIMEOUT
    try:
        while True:
            stop = active_stop_event()
            if stop is not None and stop.is_set():
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                response = response_queue.get(timeout=min(0.5, remaining))
            except queue.Empty:
                continue
            break
        if stop is not None and stop.is_set():
            # STOP WINS over a pending answer: the turn is gone, so this
            # prompt is no longer a live question.  Same DENY shape -- and the
            # same pending-registry cleanup in the ``finally`` below -- as the
            # timeout path; only the named cause differs.
            return False, (
                f"Permission denied: {', '.join(ask_categories)} required by "
                f"'{tool_name}' — cancelled (turn stopped)."
            )
        if response is None:
            return False, (
                f"Permission denied: {', '.join(ask_categories)} required by "
                f"'{tool_name}' — security prompt timed out."
            )
        approved = response.get("approved", False)
        if approved:
            return True, ""
        else:
            reason = response.get("reason", "User denied the request")
            return False, (
                f"Permission denied: {', '.join(ask_categories)} required by "
                f"'{tool_name}' — {reason}"
            )
    finally:
        if _pending_requests_lock is not None:
            with _pending_requests_lock:
                _pending_security_requests.pop(request_id, None)


def resolve_prompt(request_id: str, approved: bool, remember: bool = False) -> bool:
    """
    Resolve a pending security prompt.

    Delegates to ``resolve_security_prompt`` from ``thoughtmachine.security``
    which uses the shared ``_pending_security_requests`` registry.

    Returns ``True`` if the prompt was found and resolved, ``False`` otherwise.
    """
    # Check if the request exists before delegating
    found = False
    if _pending_requests_lock is not None:
        with _pending_requests_lock:
            found = request_id in _pending_security_requests
    else:
        found = request_id in _pending_security_requests

    if found:
        resolve_security_prompt(request_id, approved, remember)
    return found
