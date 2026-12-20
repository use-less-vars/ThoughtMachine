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
write-level docker ceiling allows the container grant, banned/read/ask
denies it).  The ceiling surface is exactly the keys of
:data:`WORKSPACE_CEILING_VOCAB` (``container`` boolean; ``git``,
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

One canonical per-resource vocabulary backs both the session-grant
catalog (:data:`RESOURCE_CATALOG` below) and the workspace-ceiling
whitelist (:data:`WORKSPACE_CEILING_VOCAB`); the same level string means
the same thing in either place.  Session-grant values per canonical key::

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
(``agent/config/resource_catalog.py``) against the same level strings::

    git          banned | ask | read | write_on_feature_branch | write
    filesystem   banned | ask | read | write
    network      banned | ask | write | outbound
    mcp          banned | connect | full
    host_bash    banned | ask | allow
    ci           banned | read
    credential   banned | use
    visual       banned | ask | view
    container    True | False   (boolean ceiling; no string vocabulary)

Grant-versus-request comparison is PER GRAIN: :data:`GRANT_LEVEL_TIERS`
below gives each grain its own ordered tier ladder (the order IS the
ladder; the tier index is the priority) and
``security.permission_axis.level_satisfies`` compares a required level
against an allowed level of the SAME grain on it -- a token that is no
level of that grain fails closed.

Two DERIVED flat rank projections survive for the workspace-ceiling and
host_bash comparison paths, which this slice does not touch; both project
the vocabulary above onto numbers with DIFFERENT orderings because each
answers a different question:

* :data:`GRANT_LEVEL_RANKS` -- legacy flat session-grant rank table, now a
  SHIM: no grant-versus-request decision reads it any more (the flat
  ``_value_satisfies`` and its ``_ASK_SILENT_MAX_RANK`` boundary were
  removed in favour of ``security.permission_axis.level_satisfies``).  It
  remains only for the out-of-scope flat consumers (the security gate's
  host_bash ladders and the ceiling helpers):

      banned(0) < read(1) < ask(2) < write(3) == write_on_feature_branch(3)
          < outbound(3.5) < full(4) == allow(4)

  ``read`` ranks strictly BELOW ``ask`` because read is a strict subset of
  ask: a read grant performs read-only work silently, while ask additionally
  authorises interactive approval for the write tier.
  ``write_on_feature_branch`` is a session git level ranking AT the write
  tier (the branch-only restriction is enforced tool-side at commit time);
  ``outbound`` (network outbound-only connectivity) ranks above plain
  ``write`` as a strict superset grant on network's scale.

* :data:`WORKSPACE_CEILING_LEVELS_RANKS` -- workspace-ceiling-vs-grant
  comparison used by ``apply_workspace_ceiling`` ("does the workspace
  ceiling allow this session grant?"):

      banned(0) < read(1) == connect(1) == none(1) < ask(2)
          < write_on_feature_branch(2.5) < write(3)
          < outbound(4) == full(4)

  The ask inversion: a session ``read`` grant ranks 1.0, so an ``ask``
  ceiling (2.0) does NOT cap it -- read-only sessions are never forced
  into an interactive ask loop.  A session ``write`` grant ranks 3.0, so
  an ``ask`` ceiling caps it DOWN TO ``ask``, not to the read tier, on
  every grain where ``ask`` is a legal level (``filesystem``, ``git``,
  ``network``, ``visual``).  ``host_bash`` has its own scale and never
  fabricates a prompt level, so an ``ask`` ceiling over an ``allow``
  grant caps to ``banned``.  The grains with no ``ask`` level (``mcp``,
  ``ci``, ``credential``) and the boolean ``container`` grain treat
  ``ask`` as an unknown value and fail closed (``banned`` / ``False``).
  A ``write_on_feature_branch`` *ceiling* (2.5, strictly between ask and
  write) caps ``write`` down to branch-restricted write -- never
  unlimited.  Ceilings at rank 4.0 (``outbound``/``full``) are unlimited
  and leave the session grant standing.
  :data:`WORKSPACE_CEILING_VOCAB` additionally whitelists, per session
  key, which ceiling levels may ever apply; a ceiling level outside the
  key's vocabulary FAILS CLOSED -- the grain is denied, never silently
  ignored -- except for the legacy spellings translated by
  ``apply_workspace_ceiling``'s alias table before that check.

Legacy-load-normalisation policy: the workspace-permission loader
normalises legacy stored ceilings onto the canonical vocabularies --
legacy ``full`` ceilings for ``git``/``filesystem`` are stored as
``write``, legacy container string ceilings are stored as booleans, and
the removed legacy grains are folded or dropped (``git_read`` +
``git_write`` fold onto the single ``git`` ceiling; ``system`` and
``execution`` are dropped).  A legacy value that still reaches the gate
at runtime is resolved by ``apply_workspace_ceiling``'s alias table and
vocabulary check: a stray ``full`` ceiling becomes ``write`` where that
level is legal for the grain (so it CAPS the grant instead of bricking
it), and is left alone (rank 4.0, unlimited) only where ``full`` is
itself legal -- ``mcp``; a ``write_feature_branches`` ceiling becomes
``write_on_feature_branch`` on ``git`` only.  A boolean ceiling keeps a
meaning only on the boolean ``container`` grain and fails closed on every
other grain.  A container *string* ceiling resolves on the generic rank
scale -- write-level strings (``write``) and rank-4.0 strings (``full``)
allow the container grant, anything below the write tier denies it
(``False``) -- and a string that is no level at all is an unknown value
that fails CLOSED.  An unknown value on a known resource is therefore
always logged and always denies, never a silent no-op.

"""

import logging
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

#: Canonical resource name -> allowed values (validated verbatim).
RESOURCE_CATALOG = {
    "git": ["banned", "ask", "read", "write", "write_on_feature_branch"],
    "filesystem": ["banned", "ask", "read", "write"],
    "container": [True, False],
    "network": ["banned", "ask", "write", "outbound"],
    "mcp": ["banned", "connect", "full"],
    "host_bash": ["banned", "ask", "allow"],
    "ci": ["banned", "read"],
    "credential": ["banned", "use"],
    "visual": ["banned", "ask", "view"],
}

#: Set of canonical resource keys (for membership checks / introspection).
canonical_resource_keys = set(RESOURCE_CATALOG)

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

#: Workspace-ceiling level ranks (``apply_workspace_ceiling`` ordering).
#:
#:     banned(0) < read(1) == connect(1) == none(1) < ask(2)
#:         < view(2.5) == write_on_feature_branch(2.5) < write(3)
#:         < outbound(4) == full(4)
#:
#: Ceilings at rank 4.0 (``outbound``/``full``) are unlimited.
#: ``write_on_feature_branch`` as a *ceiling* ranks between ask and write
#: (2.5): it caps a session ``write`` grant down to branch-restricted write,
#: never unlimited.  Session-side values are ranked on this same table when
#: a ceiling comparison needs them (``full``/``outbound`` session values
#: rank 4.0 and survive any stricter ceiling).
WORKSPACE_CEILING_LEVELS_RANKS: Dict[str, float] = {
    "banned": 0.0,
    "read": 1.0,
    "view": 2.5,  # visual view grant: mirror of its grant rank (above ask)
    "connect": 1.0,  # session-side mcp level (below ask/2.0)
    "none": 1.0,  # alias used by some purpose presets
    "ask": 2.0,
    "write_on_feature_branch": 2.5,  # ceiling value: caps write -> branch-write
    "write": 3.0,
    "use": 3.0,  # credential value-injection grant: the write tier
    "outbound": 4.0,  # ceiling value: unlimited (above plain write)
    "full": 4.0,  # ceiling value: unlimited
}

#: Per-session-key whitelist of workspace-ceiling levels that may ever be
#: applied to that key (validation vocab used by ``apply_workspace_ceiling``;
#: a ceiling level outside the key's vocabulary FAILS CLOSED -- the grain is
#: denied, never silently ignored.  The
#: ceiling surface is exactly the canonical session-grant resources listed
#: below (every catalog key except the boolean-only ``container``); the
#: legacy ceiling grains ``git_read``/``git_write``/``system``/``execution``
#: were removed (legacy stored values are folded/dropped by the loader and
#: PUT validation rejects the names with a legacy hint).  ``container`` is
#: NOT a string vocabulary key: its ceiling is boolean-only (dedicated gate
#: branch), and legacy string ceilings are normalised to booleans by the
#: workspace-permission loader; a stray string that still reaches the gate is
#: ranked on the generic scale, or -- when it is no level at all -- DENIED
#: (fail-closed), never ignored.  ``full`` is likewise not a ceiling
#: level for ``git``/``filesystem`` -- legacy stored ``full`` ceilings are
#: loader-normalised to ``write``; a stray runtime ``full`` ceiling is
#: translated onto ``write`` where that level is legal (so it CAPS the grain),
#: left intact where ``full`` itself is legal (``mcp``: unlimited) and fails
#: CLOSED on the grains that have no ``write`` level.  This whitelist governs
#: LEVELS on a recognised ceiling resource; an unrecognised ceiling RESOURCE
#: KEY is a broader refusal -- the whole effective set is denied (see
#: ``apply_workspace_ceiling``).
WORKSPACE_CEILING_VOCAB: Dict[str, tuple] = {
    "git": ("banned", "ask", "read", "write_on_feature_branch", "write"),
    "filesystem": ("banned", "ask", "read", "write"),
    "network": ("banned", "ask", "write", "outbound"),
    "mcp": ("banned", "connect", "full"),
    "host_bash": ("banned", "ask", "allow"),
    "ci": ("banned", "read"),
    "credential": ("banned", "use"),
    "visual": ("banned", "ask", "view"),
}

#: Git-grain *breadth* ranks (broader grant = SMALLER number), consumed by
#: ``thoughtmachine.vault_repair`` to fold the legacy ``git_read`` /
#: ``git_write`` grains onto the canonical ``git`` grain:
#:
#:     write(0) < write_on_feature_branch(1) < ask(2) < read(3) < banned(4)
#:
#: DERIVED tie-break ordering -- NOT independent truth.  It is the git level
#: vocabulary sorted by ``WORKSPACE_CEILING_LEVELS_RANKS`` descending (strict
#: across the git vocab), re-expressed as integer breadth ranks.  The flat
#: ``GRANT_LEVEL_RANKS`` cannot order these (it ties ``write`` ==
#: ``write_on_feature_branch``), so this import-backed view exists purely so the
#: fold order can never drift from the ceiling scale.
GIT_BREADTH_RANKS: Dict[str, int] = {
    level: idx
    for idx, level in enumerate(
        sorted(
            WORKSPACE_CEILING_VOCAB["git"],
            key=lambda lvl: WORKSPACE_CEILING_LEVELS_RANKS[lvl],
            reverse=True,
        )
    )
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


def coerce_resource_permissions(raw: dict) -> dict:
    """Return a clean copy of *raw* holding one usable value per catalog key.

    Unknown keys are dropped (one warning each) -- they name no grain.  A
    LEGACY stored scalar ``"ask"`` is migrated FIRST, per grain, to the
    two-axis pair ``{"level": <grain's lowest non-banned tier>,
    "policy": "ask"}`` (:func:`security.permission_axis.migrate_legacy_ask`),
    so the prompt policy survives storage without widening the old level.  A
    KNOWN catalog key whose value is unusable (the nested form does not
    parse, or the level is not in that
    grain's vocabulary, ``container`` accepting only real booleans) KEEPS its
    key and is written as the grain's deny token (:func:`_deny_token`) with a
    warning: dropping the key would let ``SessionPermissions`` refill it from
    its pydantic default (``filesystem``/``git`` default to ``'read'``), i.e.
    an unreadable grant would come back MORE permissive than the stored deny.
    A retired grant spelling listed in ``_LEGACY_GRANT_ALIASES`` is folded
    onto its canonical level first, so a fold onto a valid level survives and
    a fold onto nothing valid lands on the deny token.  Valid entries are
    preserved in input order.
    """
    clean: Dict[str, Any] = {}
    # Lazy import: ``security.permission_axis`` imports this module's
    # ``RESOURCE_CATALOG`` at module level, so a top-level import here would
    # be an import cycle.
    from security import permission_axis

    for key, value in raw.items():
        if key not in canonical_resource_keys:
            logger.warning(
                "dropping unknown session permission key %r (not in "
                "RESOURCE_CATALOG)",
                key,
            )
            continue
        # A legacy stored scalar ``"ask"`` is a LEVEL, not a policy: migrate
        # it to the (lowest non-banned tier, policy=ask) pair BEFORE the
        # validity check, so the prompt survives and the level never widens.
        value = permission_axis.migrate_legacy_ask(key, value)
        if isinstance(value, dict):
            # The nested two-axis form: read by ``security.permission_axis``
            # (the SINGLE parser).  ``to_wire`` keeps a policy of ``allow``
            # FLAT, so the only values that stay nested are the non-default
            # policies -- ``ask`` (prompted above its level) and ``deny``
            # (collapsed to the grain's deny token by ``effective_level``).
            try:
                level, policy = permission_axis.parse_permission(value)
            except permission_axis.InvalidPermissionError as exc:
                deny = _deny_token(key)
                logger.warning(
                    "invalid session permission %r for key %r: %s -- "
                    "writing the deny token %r instead of dropping the key",
                    value,
                    key,
                    exc,
                    deny,
                )
                clean[key] = deny
                continue
            level = _fold_legacy_grant_level(key, level)
            if not _value_is_valid(key, level):
                deny = _deny_token(key)
                logger.warning(
                    "invalid value %r for session permission key %r "
                    "(allowed: %s) -- writing the deny token %r instead of "
                    "dropping the key",
                    level,
                    key,
                    RESOURCE_CATALOG[key],
                    deny,
                )
                clean[key] = deny
                continue
            # An ``ask`` POLICY is only expressible on a grain whose ladder
            # carries an ``ask`` tier.  On a grain with no such tier (the
            # boolean ``container`` grain, ``mcp``/``ci``/``credential``) the
            # policy names nothing the gate could prompt for -- and a nested
            # mapping is not even a value the model accepts there -- so it
            # fails closed onto the grain's deny token instead of surviving
            # as authority that ``SessionPermissions`` would reject outright.
            if (
                policy == permission_axis.POLICY_ASK
                and tier_rank(key, permission_axis.PROMPT_LEVEL) is None
            ):
                deny = _deny_token(key)
                logger.warning(
                    "invalid session permission %r for key %r: an 'ask' "
                    "policy needs an 'ask' tier on the grain's ladder, and "
                    "this grain has none -- writing the deny token %r "
                    "instead of dropping the key",
                    value,
                    key,
                    deny,
                )
                clean[key] = deny
                continue
            clean[key] = permission_axis.to_wire(level, policy)
            continue
        value = _fold_legacy_grant_level(key, value)
        if not _value_is_valid(key, value):
            deny = _deny_token(key)
            logger.warning(
                "invalid value %r for session permission key %r "
                "(allowed: %s) -- writing the deny token %r instead of "
                "dropping the key",
                value,
                key,
                RESOURCE_CATALOG[key],
                deny,
            )
            clean[key] = deny
            continue
        clean[key] = value
    return clean
