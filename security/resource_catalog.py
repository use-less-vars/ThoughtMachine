"""
Canonical resource-permission catalog.

Single source of truth for the resource keys and allowed values a session
permission grant set may carry (permission-simplification effort, see
``.thoughtmachine/working_docs/impl_plan_permission_simplification.md``).

Session-grant keys are exactly the keys of :data:`RESOURCE_CATALOG` below
(``git``, ``filesystem``, ``container``, ``network``, ``mcp``, ``host_bash``,
``ci``, ``credential``, ``visual``) -- every session-grant write AND read goes
through :func:`coerce_resource_permissions`.  ``host_bash`` is the
supervised host-shell grain: it is storable at the session level like any
catalog key, its ``allow`` level doubles as the workspace-ceiling
vocabulary, and the security gate always caps the session value by the
workspace ceiling at enforcement time.  ``system`` and ``execution`` are
deliberately NOT catalog keys -- no
tool consumer sits above their safe defaults (``system: read``,
``execution: banned`` on ``SessionPermissions``), which the security gate
applies.  The workspace ceiling's canonical key for sandboxed execution is
``container`` (boolean); the legacy alias ``docker`` is accepted by the
security gate and normalised onto ``container`` at enforcement time (a
``docker`` ceiling of ``write`` is read as ``True``; ``banned``/``read``/
``ask`` deny it -- the ceiling is BINARY, see below).  The ceiling surface
is exactly the keys of :data:`WORKSPACE_CEILING_VOCAB` (``container``
boolean; ``git``,
``filesystem``, ``network``, ``mcp``, ``host_bash``, ``ci``, ``credential``,
``visual``); the legacy ceiling grains
``git_read``/``git_write``/``system``/``execution`` were removed from it
-- legacy stored values are folded onto ``git`` or dropped by the
workspace-permission loader, and workspace-permission PUT validation
rejects the names.  A ceiling map keyed on anything outside that surface
cannot be evaluated at all, so ``apply_workspace_ceiling`` denies EVERY
grain for that workspace (fail-closed) instead of applying only the keys it
recognises.  The ceiling is enforced separately by the security
gate; ``thoughtmachine/permission_store.workspace_ceiling`` is therefore
NOT coerced by :func:`coerce_resource_permissions`.

The session-grant catalog (:data:`RESOURCE_CATALOG` below) carries the
per-resource LEVEL vocabulary; the workspace-ceiling whitelist
(:data:`WORKSPACE_CEILING_VOCAB`) reuses the same token STRINGS but reads
them BINARILY -- the grain's top token means ``True`` and a deny token
means ``False``, never a level.  Session-grant values per canonical key::

    git          banned | ask | read | write | write_on_feature_branch
    filesystem   banned | ask | read | write
    container    True | False
    network      banned | ask | write | outbound
    mcp          banned | connect | full
    host_bash    banned | ask | allow     (host shell; ceiling-capped by the gate)
    ci           banned | read
    credential   banned | use
    visual       banned | ask | view      (visual/render artifacts)

Workspace-ceiling values, validated by the workspace-permission loader
(``agent/config/resource_catalog.py``) and read at enforcement time by
``security.permission_axis.normalize_ceiling``: the ceiling is BINARY.

    True    the grain is PERMITTED.  The session's own level AND policy
            (an ``ask`` policy included) are kept exactly as granted --
            the ceiling never widens and never flattens a prompt.
    False   the grain is DENIED (deny token ``banned``, or ``False`` for
            the boolean ``container`` grain).

There are no ceiling LEVELS and no cross-grain rank ladder: the deleted
``WORKSPACE_CEILING_LEVELS_RANKS`` table and its rank ordering are GONE.
Stored legacy spellings are still READ, in that one place, so old
workspaces keep their meaning:

* the grain's own top/unrestricted token (``git: "write"``, ``network:
  "outbound"``, ``mcp: "full"``, ``host_bash: "allow"``, ``ci: "read"``,
  ``credential: "use"``, ``visual: "view"``, ``container: "write"`` -- the
  ``WORKSPACE_CEILING_ALLOW_TOKENS`` tuples) means ``True``;
* the honest deny tokens (``banned``/``deny``/``none``/``false`` --
  ``CEILING_DENY_TOKENS``) mean ``False``;
* EVERYTHING ELSE fails CLOSED (the grain is DENIED) and produces a NAMED
  report line, logged at WARNING: an ``ask`` ceiling (a session-level
  prompt level, never a ceiling), a legacy level BOUND (``git: "read"``,
  ``git: "write_on_feature_branch"``, ``network: "write"``), an unknown
  token, or a nested policy-bearing value.  A bound is NEVER promoted to a
  plain permit -- that would WIDEN a session the bound was capping.

:data:`WORKSPACE_CEILING_VOCAB` still whitelists, per grain, which stored
tokens may appear at all: a token that is in the whitelist but is neither
the top token nor an honest deny is a BOUND (``CEILING_BOUND_REFUSAL``), a
token outside it is unknown (``CEILING_UNKNOWN_REFUSAL``).  Both DENY.

Grant-versus-request comparison is PER GRAIN: :data:`GRANT_LEVEL_TIERS`
below gives each grain its own ordered tier ladder (the order IS the
ladder; the tier index is the priority) and
``security.permission_axis.level_satisfies`` compares a required level
against an allowed level of the SAME grain on it -- a token that is no
level of that grain fails closed.  :data:`GRANT_LEVEL_RANKS` survives ONLY
as a flat session-grant SHIM (no grant-versus-request decision reads it and
no ceiling decision ever did in this slice's world).

Legacy-load-normalisation policy: the workspace-permission loader
normalises legacy stored ceilings onto the canonical vocabulary -- legacy
``full`` ceilings for ``git``/``filesystem`` are stored as ``write``,
legacy container string ceilings are stored as booleans, and the removed
legacy grains are folded or dropped (``git_read`` + ``git_write`` fold onto
the single ``git`` ceiling; ``system`` and ``execution`` are dropped).  A
legacy value that still reaches the gate at runtime is resolved by
``normalize_ceiling``'s alias table (``write_feature_branches`` ->
``write_on_feature_branch``, ``full`` -> ``write``) and vocabulary check
and then read as the binary ceiling above.  An unknown value on a known
resource is therefore always logged and always denies, never a silent
no-op.

"""

import logging
from typing import Any, Dict, Optional

from thoughtmachine.resource_definitions import loader as _definitions_loader

logger = logging.getLogger(__name__)

# ── GENERATED VIEWS (design §1.6) ────────────────────────────────────────────
# ``RESOURCE_CATALOG``, ``ENTRY_VOCAB``, ``WORKSPACE_CEILING_VOCAB``,
# ``WORKSPACE_CEILING_ALLOW_TOKENS`` and the ``_deny_entries`` map below are
# NOT hand-written: they are the GENERATED views of the one-file-per-resource
# definitions in ``thoughtmachine/resource_definitions/*.json``, read (and
# validated FAIL-CLOSED at import) by
# ``thoughtmachine/resource_definitions/loader.py``.  Changing a permission
# vocabulary therefore means editing the DEFINITION FILE, never this module.
#
# The loader is imported NORMALLY: it lives in the ``thoughtmachine`` package,
# whose ``__init__.py`` is EMPTY, while ``agent/config/__init__.py`` eagerly
# imports ``agent.config.models`` -> ``thoughtmachine.security`` -> this
# module, so importing it as ``agent.config.resource_definitions`` would be an
# import cycle here.  ``loader.py`` itself imports only the standard library,
# so the import runs the same fail-closed validation.

#: The definitions, loaded and validated ONCE at import (fail-closed).
_DEFINITIONS = _definitions_loader.load_definitions()

#: Canonical resource name -> allowed values (validated verbatim).
RESOURCE_CATALOG: Dict[str, list] = _definitions_loader.resource_catalog_view(_DEFINITIONS)


#: Canonical ENTRY vocabulary per resource: resource -> ordered
#: ``entry -> {label, ask_meaningful}``.  The ORDER IS DISPLAY ORDER ONLY -- it
#: is NOT a rank, no entry implies another entry in either direction, and
#: every entry carries its OWN three-way policy (see
#: :data:`ENTRY_POLICIES`).  ``ee_solver`` is a resource in its own right (it
#: no longer borrows ``host_bash``) and is listed here ahead of its tool
#: declaration.  ``network`` carries ONE entry today; ``outbound`` is reserved
#: for a later slice and is deliberately NOT added.
#: ``ask_meaningful`` is ``False`` ONLY where the execution path is MEASURED
#: unable to prompt: ``host_bash`` (the host port authorizes on the grant
#: VALUE alone and refuses ``ask`` by name), ``ee_solver`` (same port, and the
#: solver tool refuses any grain but allow) and ``container`` (the grant is
#: read through the boolean short-circuit before any policy is consulted).
#: ``ask`` stays STORABLE on every entry; ``ask_meaningful`` is a UI hint.
ENTRY_VOCAB: Dict[str, Dict[str, Dict[str, Any]]] = (
    _definitions_loader.entry_vocab_view(_DEFINITIONS)
)

#: Set of canonical resource keys (for membership checks / introspection).
#: The ENTRY vocabulary is the wider, authoritative set: ``ee_solver`` is a
#: resource in its own right (it no longer borrows ``host_bash``) and has no
#: legacy LEVEL row in :data:`RESOURCE_CATALOG`, so its grant must still be
#: storable and never dropped by ``coerce_resource_permissions``.
canonical_resource_keys = set(RESOURCE_CATALOG) | set(ENTRY_VOCAB)

#: The closed set of legal per-entry POLICY tokens.  No entry is named
#: ``ask``: the policy axis and the retired level vocabulary never share a
#: spelling again.
ENTRY_POLICIES: tuple = ("deny", "ask", "allow")


#: Generated: resource -> {entry: "deny"} for EVERY entry of the resource.
_DENY_ENTRIES: Dict[str, Dict[str, str]] = _definitions_loader.deny_entries_view(_DEFINITIONS)


def _deny_entries(resource: str) -> Dict[str, str]:
    """Explicit ``deny`` map naming EVERY entry of *resource*."""
    return dict(_DENY_ENTRIES.get(resource, {}))


#: REGISTERED USER-RESOURCE GRAINS: grain name -> its VERB entries.
#:
#: A user resource (``thoughtmachine/user_resources.py``) declares its own
#: ``vocab`` of named verbs; that vocabulary is the natural ENTRY vocabulary of
#: a grain named after the resource.  Such a grain is not a builtin, so it is
#: NOT in ``RESOURCE_CATALOG`` and NOT in the import-time snapshot
#: ``canonical_resource_keys`` -- it enters the grant stack only by
#: REGISTRATION, which is additive: the builtin vocabularies and the snapshot
#: keep their exact builtin membership.
USER_RESOURCE_GRAINS: Dict[str, tuple] = {}


def is_user_resource_grain(resource: Any) -> bool:
    """True iff *resource* names a REGISTERED user-resource grain."""
    return isinstance(resource, str) and resource in USER_RESOURCE_GRAINS


def register_user_resource_grain(resource: str, entries) -> None:
    """Register *resource* as a grain with the VERB vocabulary *entries*.

    Adds the grain to :data:`ENTRY_VOCAB` (one row per verb) and
    :data:`_DENY_ENTRIES` (every verb ``deny``), and remembers it in
    :data:`USER_RESOURCE_GRAINS`.  ``ask_meaningful`` is False on every entry:
    the only port that authorises a registered user-resource grain today is
    ``thoughtmachine.host_port``, which cannot prompt (``ask`` never
    authorises there -- same reasoning as ``host_bash``'s ``use`` entry).

    Refuses a name that is already canonical (a builtin resource may not be
    shadowed) or already registered, and refuses an empty vocabulary.  A name
    this call cannot add is never added, so no partial state escapes: all
    validation happens BEFORE the first mutation.
    """
    if not isinstance(resource, str) or not resource:
        raise ValueError(f"user-resource grain name must be a non-empty str, got {resource!r}")
    if resource in canonical_resource_keys or resource in RESOURCE_CATALOG:
        raise ValueError(
            f"user-resource grain {resource!r} is already a canonical resource key; "
            "a user resource may not shadow a builtin grain"
        )
    if resource in USER_RESOURCE_GRAINS:
        raise ValueError(f"user-resource grain {resource!r} is already registered")
    verbs = tuple(entries) if entries is not None else ()
    if not verbs or any(not isinstance(entry, str) or not entry for entry in verbs):
        raise ValueError(
            f"user-resource grain {resource!r} needs a non-empty vocabulary of "
            f"named verbs, got {entries!r}"
        )
    USER_RESOURCE_GRAINS[resource] = verbs
    ENTRY_VOCAB[resource] = {
        entry: {"label": entry, "ask_meaningful": False} for entry in verbs
    }
    _DENY_ENTRIES[resource] = {entry: "deny" for entry in verbs}


def unregister_user_resource_grain(resource: str) -> None:
    """Undo :func:`register_user_resource_grain` (idempotent)."""
    USER_RESOURCE_GRAINS.pop(resource, None)
    ENTRY_VOCAB.pop(resource, None)
    _DENY_ENTRIES.pop(resource, None)

#: Per-grain ordered TIER ladders: canonical resource key -> tiers, lowest
#: first.  The ORDER IS THE LADDER and the tier index is the priority, so two
#: levels are comparable only when they belong to the SAME grain -- which is
#: the whole point: a level token of an unrelated grain (``connect``, ``full``,
#: ``outbound`` ...) is not a level of this grain and fails closed.
#:
#:     filesystem  banned < read < ask < write
#:     network     banned < ask < write < outbound
#:     mcp         banned < connect < full
#:     host_bash   banned < ask < allow
#:     visual      banned < ask < view
#:     ci          banned < read
#:     credential  banned < use
#:     git         banned < read < ask < write == write_on_feature_branch
#:
#: ``write_on_feature_branch`` shares the ``write`` tier of ``git`` (the
#: branch-only restriction is enforced tool-side at commit time); ``view`` is
#: a tier of its own ABOVE ``ask``; ``read`` ranks strictly BELOW ``ask``
#: (read-only work needs no prompt, ask additionally authorises the write
#: tier interactively).  ``container`` is deliberately ABSENT: its vocabulary
#: is boolean ``[True, False]``, so it is compared by the boolean
#: short-circuit in ``level_satisfies`` and never on a tier ladder.
GRANT_LEVEL_TIERS: Dict[str, tuple] = {
    "filesystem": (("banned",), ("read",), ("ask",), ("write",)),
    "network": (("banned",), ("ask",), ("write",), ("outbound",)),
    "mcp": (("banned",), ("connect",), ("full",)),
    "host_bash": (("banned",), ("ask",), ("allow",)),
    "visual": (("banned",), ("ask",), ("view",)),
    "ci": (("banned",), ("read",)),
    "credential": (("banned",), ("use",)),
    "ee_solver": (("banned",), ("use",)),
    "git": (("banned",), ("read",), ("ask",), ("write", "write_on_feature_branch")),
}


def tier_rank(grain: str, level: Any) -> "int | None":
    """Return the tier index of *level* within *grain*'s ladder, else ``None``.

    ``None`` covers every unusable input: an unknown grain, the boolean
    ``container`` grain (no ladder), a non-string level, or a token that is
    no tier of that grain.  Callers that compare must treat ``None`` as a
    DENY (fail-closed), never as a default rank.

    Only case is folded -- whitespace is NOT: ``" read"`` is no tier of any
    grain and returns ``None``, matching the flat rank comparison this
    replaces (which lower-cased but never stripped).
    """
    tiers = GRANT_LEVEL_TIERS.get(grain) if isinstance(grain, str) else None
    if tiers is None or not isinstance(level, str):
        return None
    token = level.lower()
    for idx, tier in enumerate(tiers):
        if token in tier:
            return idx
    return None


#: Session-grant level ranks -- LEGACY SHIM, not a decision path.  Grant
#: comparison is per grain on :data:`GRANT_LEVEL_TIERS` above; this flat table
#: is kept only for the out-of-scope flat consumers (the security gate's
#: ``host_bash`` ladders, the workspace-ceiling helpers).
#:
#:     banned(0) < read(1) < ask(2) < view(2.5) < write(3)
#:         == write_on_feature_branch(3) < outbound(3.5) < full(4) == allow(4)
#:
#: ``read`` ranks strictly BELOW ``ask`` because read is a strict subset of
#: ask (read-only work needs no prompt; ask additionally authorises the write
#: tier interactively).  ``write_on_feature_branch`` ranks AT the write tier
#: (branch restriction is enforced tool-side at commit time); ``outbound``
#: ranks above plain ``write`` because it is a strict superset grant on
#: network's scale.  ``view`` ranks strictly ABOVE ``ask`` (2.5): a
#: visual ``view`` grant is a *tier of its own*, not the read tier, so that a
#: session ``visual: ask`` is not silently satisfied by the ``view`` rank (see
#: the ``visual`` ladder in :data:`GRANT_LEVEL_TIERS`) and the interactive-ask
#: branch stays reachable for the grain.
GRANT_LEVEL_RANKS: Dict[str, float] = {
    "banned": 0,
    "read": 1,
    "view": 2.5,  # visual view grant: above the ask tier, below write
    "ask": 2,
    "connect": 1,
    "write": 3,
    "write_on_feature_branch": 3,
    "use": 3,
    "outbound": 3.5,
    "full": 4,
    # host_bash's TOP tier (banned < ask < allow) was missing from this table:
    # absent from GRANT_LEVEL_RANKS, `_level('allow')` fell through to the
    # undocumented 2.0 default -- identical to `ask` -- so a worker footprint
    # restricting host_bash from allow to ask was discarded (2.0 < 2.0 is
    # False) and the worker executed on the host unprompted.  4.0 is the top of
    # the scale; no grain carries both `allow` and `full`.
    "allow": 4.0,
}

#: Binary workspace-ceiling migration tables (design §4 / ruling 1).
#:
#: The workspace ceiling is BINARY per resource: ``true`` (allowed) /
#: ``false`` (denied).  A workspace may no longer cap a grain *down a level*;
#: an old level-bound ceiling token becomes ``false`` plus a named report line
#: (see ``permission_axis.normalize_ceiling``), never ``true`` -- turning a
#: bound into a plain permit would widen a session the bound was capping.
#:
#: ``WORKSPACE_CEILING_ALLOW_TOKENS`` is the ONLY legacy string surface that
#: still means ALLOWED: a grain's top/unrestricted token.  It replaces the
#: deleted ``WORKSPACE_CEILING_LEVELS_RANKS`` rank table -- no ceiling rank
#: ladder remains anywhere on the ceiling path.
WORKSPACE_CEILING_ALLOW_TOKENS: Dict[str, tuple] = (
    _definitions_loader.workspace_ceiling_allow_tokens_view(_DEFINITIONS)
)

#: Legacy ceiling spellings that mean DENIED (an honest deny, no report line).
CEILING_DENY_TOKENS: tuple = ("banned", "deny", "none", "false")

#: Retired ceiling spellings folded onto their canonical token BEFORE the
#: allow/deny/vocab decision (moved here from ``security_gate``).
WORKSPACE_CEILING_LEGACY_VALUE_ALIASES: Dict[str, str] = {
    "write_feature_branches": "write_on_feature_branch",
    "full": "write",
}

#: Per-grain LEGACY ceiling token vocabulary (binary-ceiling migration only).
#:
#: Since the binary ceiling (design §4) a stored ceiling is a bool; this table
#: survives as the MIGRATION vocabulary: it tells
#: ``permission_axis.normalize_ceiling`` which tokens of a grain are honest
#: ALLOW / DENY spellings (``WORKSPACE_CEILING_ALLOW_TOKENS`` /
#: ``CEILING_DENY_TOKENS``), which are "intermediate bounds" (anything else in
#: the grain's tuple -> DENIED plus a named report line) and which are outright
#: unknown (-> DENIED plus an unknown-token report).  It is also still
#: imported by ``agent/config/resource_catalog.py`` for its per-resource
#: validation message.  The legacy ceiling grains ``git_read``/``git_write``/
#: ``system``/``execution`` were removed (legacy stored values are folded/
#: dropped by the loader and PUT validation rejects the names with a legacy
#: hint).  ``container`` and ``ee_solver`` are deliberately absent: their
#: ceiling is boolean-only.  ``ee_solver`` keeps its legacy ALLOW spelling
#: ``"use"`` in ``WORKSPACE_CEILING_ALLOW_TOKENS`` above, so an older stored
#: ceiling of ``"use"`` still reads as permitted.
#: This vocabulary governs LEVELS on a recognised ceiling resource; an
#: unrecognised ceiling RESOURCE KEY is a broader refusal -- the whole
#: effective set is denied (see ``apply_workspace_ceiling``).
WORKSPACE_CEILING_VOCAB: Dict[str, tuple] = (
    _definitions_loader.workspace_ceiling_vocab_view(_DEFINITIONS)
)

#: Git-grain *breadth* ranks (broader grant = SMALLER number), consumed by
#: ``thoughtmachine.vault_repair`` to fold the legacy ``git_read`` /
#: ``git_write`` grains onto the canonical ``git`` grain:
#:
#:     write(0) < write_on_feature_branch(1) < ask(2) < read(3) < banned(4)
#:
#: LITERAL since the binary ceiling: it used to be derived from the deleted
#: ``WORKSPACE_CEILING_LEVELS_RANKS`` ceiling rank table, which no longer
#: exists.  The flat ``GRANT_LEVEL_RANKS`` cannot order these (it ties
#: ``write`` == ``write_on_feature_branch``), so the order is spelled out.
GIT_BREADTH_RANKS: Dict[str, int] = {
    "write": 0,
    "write_on_feature_branch": 1,
    "ask": 2,
    "read": 3,
    "banned": 4,
}


def _value_is_valid(key: str, value: Any) -> bool:
    """True when *value* is an allowed level for the canonical *key*.

    ``container`` accepts real booleans ONLY: ``0``/``1`` would pass a bare
    ``value in [True, False]`` membership test through the int/bool equality
    pitfall, so non-bool ints must be rejected explicitly.
    """
    if key == "container":
        return isinstance(value, bool) and value in RESOURCE_CATALOG[key]
    return value in RESOURCE_CATALOG[key]


#: Retired session-grant spellings folded onto their canonical level, per
#: resource key.  ``credential: read`` (list credential NAMES) was a DEAD
#: level: no tool gated on it and it granted strictly less than ``use``, so
#: it was removed from the catalog.  A stored value is folded onto the
#: grain's deny token (``banned``) rather than dropped, so a legacy record
#: keeps its key and fails closed.
_LEGACY_GRANT_ALIASES: Dict[str, Dict[str, str]] = {
    "credential": {"read": "banned"},
}


def _fold_legacy_grant_level(key: str, value: Any) -> Any:
    """Fold a retired session-grant spelling onto its canonical level."""
    aliases = _LEGACY_GRANT_ALIASES.get(key)
    if aliases and isinstance(value, str):
        return aliases.get(value, value)
    return value


def _deny_token(key: str) -> Any:
    """Return the DENY token an unusable value on the KNOWN *key* becomes.

    ``permission_axis.DENY_LEVEL_BOOLEAN`` (``False``) on the boolean
    ``container`` grain, ``permission_axis.DENY_LEVEL`` (``'banned'``) on
    every string grain.  A known key whose value cannot be used is WRITTEN
    AS ITS DENY TOKEN rather than dropped: a dropped key is refilled from the
    ``SessionPermissions`` pydantic default (``filesystem``/``git`` default to
    ``'read'``), so an unreadable grant would come back with MORE authority
    than the deny the stored record asked for.
    """
    # Lazy import: ``security.permission_axis`` imports this module's
    # ``RESOURCE_CATALOG`` at module level, so a top-level import here would
    # be an import cycle.
    from security import permission_axis

    if key == "container":
        return permission_axis.DENY_LEVEL_BOOLEAN
    return permission_axis.DENY_LEVEL


#: LEGACY session-grant value -> entry map, per resource.  THE migration
#: table: a stored value written by the retired LEVEL vocabulary expands to
#: EXACTLY the entries that value granted today, and NEVER WIDENS.
#:
#: * a scalar level maps to the entries it authorised at ``allow``;
#:   ``git: "write"`` grants ``read``, ``commit_on_feature_branches`` and
#:   ``commit_all_branches`` and NOT ``push`` -- today ``push`` needs
#:   ``git:write`` AND ``network:outbound``, so the migration leaves ``git:push``
#:   ABSENT (never widen, ruling Q7) and the migrate report says so
#:   (:data:`GIT_PUSH_NOT_GRANTED_REPORT`).
#: * a legacy DENY token (``banned``, ``container: False``) maps to an
#:   EXPLICIT ``deny`` on every entry of the resource -- a deny never becomes
#:   an allow and never silently disappears.
#: * a legacy bare ``ask`` -- which was a LEVEL, not a policy -- maps to the
#:   ``ask`` POLICY on the entries it could have meant: ``git`` and
#:   ``filesystem`` -> ``{read: ask}``, ``network``/``host_bash`` ->
#:   ``{use: ask}``, ``visual`` -> ``{view: ask}``.  It never becomes ``allow``.
#: * ``mcp: "full"`` -> ``{connect: allow, call: allow}``; ``ci: "read"``,
#:   ``credential: "use"`` and ``visual: "view"`` -> their single entry at
#:   ``allow``.  ``credential: "read"`` is the RETIRED level: it is folded onto
#:   a deny, never onto ``use``.
#: * ``ee_solver`` has NO legacy spelling (nothing was ever stored under that
#:   key and the solver never spent a grant of its own), so its row is EMPTY:
#:   any string reaching the reader for it is unknown and fails closed.
#:
#: A legacy two-axis PAIR ``{"level": L, "policy": P}`` is read through the
#: same rows, and P applies ONLY to the entries L actually GRANTED (the
#: ``allow`` rows of L's expansion): ``ask`` -> ``ask`` on each granted entry,
#: ``deny`` -> ``deny``.  A row L DENIES stays ``deny`` -- the policy axis
#: NEVER promotes a deny row, so ``{level: banned, policy: ask}`` is still an
#: explicit deny on every entry of the resource.
LEGACY_ENTRY_EXPANSION: Dict[str, Dict[Any, Dict[str, str]]] = {
    "git": {
        "banned": _deny_entries("git"),
        "ask": {"read": "ask"},
        "read": {"read": "allow"},
        "write_on_feature_branch": {
            "read": "allow",
            "commit_on_feature_branches": "allow",
        },
        "write_feature_branches": {
            "read": "allow",
            "commit_on_feature_branches": "allow",
        },
        "write": {
            "read": "allow",
            "commit_on_feature_branches": "allow",
            "commit_all_branches": "allow",
        },
    },
    "filesystem": {
        "banned": _deny_entries("filesystem"),
        "ask": {"read": "ask"},
        "read": {"read": "allow"},
        "write": {"read": "allow", "write": "allow"},
    },
    "container": {
        True: {"use": "allow"},
        False: {"use": "deny"},
    },
    "network": {
        "banned": _deny_entries("network"),
        "ask": {"use": "ask"},
        "write": {"use": "allow"},
        "outbound": {"use": "allow"},
    },
    "mcp": {
        "banned": _deny_entries("mcp"),
        "connect": {"connect": "allow"},
        "full": {"connect": "allow", "call": "allow"},
    },
    "host_bash": {
        "banned": _deny_entries("host_bash"),
        "ask": {"use": "ask"},
        "allow": {"use": "allow"},
    },
    "ci": {
        "banned": _deny_entries("ci"),
        "read": {"read": "allow"},
    },
    "credential": {
        "banned": _deny_entries("credential"),
        "read": _deny_entries("credential"),
        "use": {"use": "allow"},
    },
    "visual": {
        "banned": _deny_entries("visual"),
        "ask": {"view": "ask"},
        "view": {"view": "allow"},
    },
    "ee_solver": {},
}

#: The migration report line the ruling requires when a legacy ``git: "write"``
#: is expanded: the expansion must NOT be read as granting ``git:push``.
GIT_PUSH_NOT_GRANTED_REPORT = (
    "git: push not granted \u2014 legacy git:write did not imply it"
)


def _is_legacy_policy_pair(value: Any) -> bool:
    """True when *value* is a legacy two-axis pair ``{level, policy}``."""
    return (
        isinstance(value, dict)
        and "level" in value
        and set(value) <= {"level", "policy"}
    )


def _is_entry_map(resource: Any, value: Any) -> bool:
    """True when *value* must be read as an ENTRY MAP of *resource*.

    A legacy two-axis pair (``{"level": ..., "policy": ...}``) is NOT an entry
    map: no resource has an entry named ``level`` or ``policy``, and the pair is
    read through :data:`LEGACY_ENTRY_EXPANSION` with the policy applied to every
    entry the level granted.  Every OTHER dict is an entry-map candidate and is
    validated PER ENTRY by :func:`normalize_session_grant`: an entry name the
    resource does not declare is DROPPED for that entry alone, so one unknown
    name cannot discard the valid entries stored beside it.
    """
    if not isinstance(resource, str) or resource not in ENTRY_VOCAB:
        return False
    if not isinstance(value, dict):
        return False
    return not _is_legacy_policy_pair(value)


def normalize_session_grant(resource: Any, value: Any) -> Dict[str, str]:
    """THE single reader of a stored SESSION GRANT value for *resource*.

    Returns the canonical entry map ``{entry: policy}``.  Every consumer that
    reads a session grant -- the store's coerce-on-read/write, the pydantic
    session model, the later migrate script -- goes through here, so a stored
    legacy value can never be read two different ways.

    Rules, all fail-closed:

    * an UNKNOWN resource returns ``{}`` (absent resource = deny everywhere)
      with a warning; it grants nothing.
    * an ENTRY MAP (the canonical shape) is validated per entry: an entry that
      is no entry of *resource* is DROPPED with a warning (a policy for a
      name nothing declares grants nothing), and a policy outside
      :data:`ENTRY_POLICIES` becomes ``deny`` for that entry.  An ABSENT entry
      is deny: nothing is implied, and ``allow`` is never inferred.
    * a LEGACY two-axis pair ``{"level": L, "policy": P}`` expands L through
      :data:`LEGACY_ENTRY_EXPANSION` and applies P to the entries L GRANTED.
      An entry L denies stays ``deny``: the policy axis never promotes a deny
      row, so ``{level: banned, policy: ask}`` denies every entry, and
      ``deny`` never becomes ``allow``.
    * a LEGACY SCALAR (a level token, or ``True``/``False`` for ``container``)
      is expanded through :data:`LEGACY_ENTRY_EXPANSION` -- exactly the entries
      it granted today, never wider.
    * any other value (an unknown token, a wrong type, a malformed mapping)
      becomes an EXPLICIT ``deny`` on every entry of *resource*, so the key is
      not dropped and cannot be refilled by a wider default.
    """
    entries = ENTRY_VOCAB.get(resource) if isinstance(resource, str) else None
    if entries is None:
        logger.warning(
            "dropping session grant for unknown resource %r (not in "
            "ENTRY_VOCAB)",
            resource,
        )
        return {}

    if isinstance(value, dict):
        if _is_entry_map(resource, value):
            clean: Dict[str, str] = {}
            for entry, policy in value.items():
                if entry not in entries:
                    logger.warning(
                        "dropping unknown entry %r in session grant %s (valid "
                        "entries: %s) -- a policy for a name nothing declares "
                        "grants nothing",
                        entry,
                        resource,
                        list(entries),
                    )
                    continue
                if policy in ENTRY_POLICIES:
                    clean[entry] = policy
                else:
                    logger.warning(
                        "invalid policy %r for session grant %s:%s (valid: "
                        "%s) -- writing deny for that entry",
                        policy,
                        resource,
                        entry,
                        list(ENTRY_POLICIES),
                    )
                    clean[entry] = "deny"
            return clean

        if _is_legacy_policy_pair(value):
            level = value["level"]
            policy = value.get("policy", "allow")
            if policy not in ENTRY_POLICIES:
                logger.warning(
                    "invalid policy %r in legacy session grant %s = %r -- "
                    "denying every entry of the resource",
                    policy,
                    resource,
                    value,
                )
                return _deny_entries(resource)
            granted = _lookup_expansion(resource, level)
            if granted is None:
                logger.warning(
                    "unknown legacy level %r in session grant %s = %r -- "
                    "denying every entry of the resource",
                    level,
                    resource,
                    value,
                )
                return _deny_entries(resource)
            if policy == "allow":
                # A pair that carries no gate of its own is exactly the level:
                # its own expansion, never wider.
                return dict(granted)
            # The policy axis is applied to the entries the level GRANTED
            # only: a row the level already DENIES stays deny, so the pair
            # can never promote a deny into an allow or an ask.
            return {
                entry: (row if row == "deny" else policy)
                for entry, row in granted.items()
            }

        logger.warning(
            "unreadable session grant %s = %r -- denying every entry of the "
            "resource",
            resource,
            value,
        )
        return _deny_entries(resource)

    granted = _lookup_expansion(resource, value)
    if granted is None:
        logger.warning(
            "unknown session grant value %r for resource %r -- denying every "
            "entry of the resource",
            value,
            resource,
        )
        return _deny_entries(resource)
    return dict(granted)


def _lookup_expansion(resource: str, legacy_value: Any) -> Optional[Dict[str, str]]:
    """Return the expansion row for *legacy_value*, else ``None`` (unknown).

    Booleans are only ever matched against the BOOLEAN keys of the table
    (``container``): an int ``1``/``0`` is not a legacy bool and fails closed
    rather than matching ``True``/``False`` through int/bool equality.
    """
    rows = LEGACY_ENTRY_EXPANSION.get(resource)
    if not rows:
        return None
    if isinstance(legacy_value, bool):
        key: Any = legacy_value
    elif isinstance(legacy_value, str):
        key = legacy_value
    else:
        return None
    return rows.get(key)


def _compact_grant_label(entry_map: Dict[str, str]) -> str:
    """Render an entry map that matches NO legacy row as a readable string.

    The fallback for a profile shape the legacy vocabulary has no level token
    for (``ee_solver``, or a partially granted map): a plain ``entry:policy``
    list -- never the raw mapping, so an operator-facing message or audit
    record can never render a dict.
    """
    return ", ".join(
        f"{entry}:{policy}" for entry, policy in sorted(entry_map.items())
    )


def entry_map_label(resource: Any, value: Any) -> Any:
    """Render a SESSION GRANT value as a readable GRANT-LEVEL LABEL.

    The inverse of :data:`LEGACY_ENTRY_EXPANSION` over *resource*'s declared
    entries: the level token whose expansion is exactly this entry map, with an
    ABSENT entry read as ``deny`` (nothing is implied by silence).  This is the
    vocabulary the operator-facing message and the audit record speak --
    ``{"read": "allow", "write": "deny"}`` is ``read`` and
    ``{"read": "allow", "write": "allow"}`` is ``write`` -- so a grant is
    never rendered as a raw mapping.

    Rules:

    * a value that is not a mapping is ALREADY its own label (a legacy scalar
      ``"write"`` stays ``"write"``, ``True``/``False`` stay booleans).
    * a mapping is matched against every row of its resource's expansion table
      after normalising both sides to the full entry map; the FIRST matching
      row wins, so the canonical ``write`` beats the ``outbound`` alias.
    * a boolean row keeps the boolean label (``container``: ``{use: allow}``
      is ``True``), every other row yields its token.
    * a mapping no row spells (``ee_solver``, a partially granted map) falls
      back to a readable ``entry:policy`` string -- never to the mapping.
    """
    if not isinstance(value, dict):
        return value
    entries = ENTRY_VOCAB.get(resource) if isinstance(resource, str) else None
    if entries is None:
        return _compact_grant_label({str(k): str(v) for k, v in value.items()})

    granted = normalize_session_grant(resource, value)
    full = {entry: granted.get(entry, "deny") for entry in entries}
    for token, expansion in (LEGACY_ENTRY_EXPANSION.get(resource) or {}).items():
        if {entry: expansion.get(entry, "deny") for entry in entries} == full:
            return token if isinstance(token, bool) else str(token)
    return _compact_grant_label(full)


def coerce_resource_permissions(raw: dict) -> dict:
    """Return a clean copy of *raw* holding one ENTRY MAP per catalog key.

    Every session-grant write AND read goes through here, and every value is
    read by :func:`normalize_session_grant` -- the SINGLE reader -- so the disk
    is migrated on first sight and a new write stores the entry map
    ``{resource: {entry: policy}}``.

    Keys outside the catalog are dropped (one warning each): they name no
    resource.  A REGISTERED user-resource grain (see
    :func:`register_user_resource_grain`) is not "outside the catalog": it
    names a real grain with a declared verb vocabulary, so it is kept and
    normalised like any other entry map.  A catalogue key whose stored value
    cannot be used keeps its key
    and is written as an explicit ``deny`` on every entry of the resource,
    never dropped: dropping it would let the ``SessionPermissions`` default
    refill it (``filesystem``/``git`` default to ``'read'``), i.e. an
    unreadable grant would come back WIDER than the stored deny.  Valid
    entries are preserved in input order.
    """
    clean: Dict[str, Any] = {}
    for key, value in raw.items():
        if key not in canonical_resource_keys and not is_user_resource_grain(key):
            logger.warning(
                "dropping unknown session permission key %r (not in "
                "RESOURCE_CATALOG)",
                key,
            )
            continue
        clean[key] = normalize_session_grant(key, value)
    return clean
