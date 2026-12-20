"""
permission_axis.py -- the two-axis view of ONE permission value: ``(level, policy)``.

A single permission value answers two INDEPENDENT questions:

* the **level** -- *how much* authority the grain carries (``read`` versus
  ``write``, ``True`` versus ``False`` on the boolean ``container`` grain).
  The per-grain level vocabularies are owned by
  :data:`security.resource_catalog.RESOURCE_CATALOG`; this module never
  redefines them, it only validates against them, so a new grain or a new
  level token is added in exactly one place.
* the **policy** -- *how* that authority is exercised: silently
  (:data:`POLICY_ALLOW`), behind an interactive prompt (:data:`POLICY_ASK`),
  or not at all (:data:`POLICY_DENY`).

The two axes are NOT symmetric and must never be treated as one ladder:

* the workspace CEILING is BINARY (allow / deny): it says *whether* a grain
  may carry authority at all.  A denying ceiling forces
  :data:`POLICY_DENY`; a permitting ceiling leaves the session's own policy
  untouched -- including :data:`POLICY_ASK`, because "this workspace allows
  the grain" is not "this workspace allows it without a prompt".
* the session POLICY is TERNARY (``allow`` / ``ask`` / ``deny``) and may
  only ever REDUCE authority, never raise it: a policy can lower a level
  (``deny``) or add a gate in front of it (``ask``), but it can never lift a
  ``banned`` level into something usable.  That is the invariant this module
  exists to make structural: :func:`effective_level` is monotone
  non-increasing in the level, so "policy raises authority" is not
  expressible.

Everything here is a PURE FUNCTION over plain data: no I/O, no store access
and -- for the same reason ``security.gate_helpers`` is import-free -- no
import of ``security.security_gate``.  This module is a LEAF; its single
project import is the level vocabulary in ``security.resource_catalog``
(stdlib-only imports itself), so the vocabulary can never drift from the
grant surface it validates.

LEGACY DATA HAS NO POLICY AXIS.  Every stored permission value in the tree
today is a bare level token (``"write"``, ``"banned"``, ``True`` ...).  A
legacy scalar therefore parses as ``(level, POLICY_ALLOW)``: absence of a
policy means "no decision was recorded, do exactly what the gate did
before" -- no extra gate, no extra prompt.  Nothing is inferred and nothing
is upgraded in place.

SCALAR ``"ask"`` IS A LEVEL, NOT A POLICY -- the single most likely future
misreading of this module.  ``{"filesystem": "ask"}`` means "the ``ask``
LEVEL of the filesystem grain", i.e. the legacy tier that prompts at write
time; it does not mean "filesystem with policy=ask over some implied
level".  The level and the policy happen to share a spelling; they do not
share a meaning, and :func:`parse_permission` must not reinterpret one as
the other.  The policy axis is only ever read from the nested
``{"level": ..., "policy": ...}`` form.

UNKNOWN TOKENS FAIL CLOSED AND VISIBLY.  An unknown level token or an
unknown policy token raises :class:`InvalidPermissionError` (a
``ValueError``); it is never silently coerced to a nearby token and never
silently dropped, because a typo in a permission must deny, not grant.  A
caller that cannot afford to raise must catch ``ValueError`` and treat the
grain as denied.

SERIALISATION (deliberate, and pinned by
``tests/test_permission_axis.py``): a value whose policy is
:data:`POLICY_ALLOW` serialises back to the FLAT SCALAR it came from
(:func:`to_wire`), so introducing this axis changes NO wire bytes and no
stored sidecar has to be migrated.  Only a non-default policy
(``ask``/``deny``) needs the nested form ``{"level": ..., "policy": ...}``.
:func:`from_wire` accepts both forms, so the round trip
``from_wire(to_wire(level, policy)) == (level, policy)`` is lossless.
"""

from __future__ import annotations

from typing import Any, Optional, Tuple

from security.resource_catalog import (
    CEILING_DENY_TOKENS,
    GRANT_LEVEL_TIERS,
    RESOURCE_CATALOG,
    WORKSPACE_CEILING_ALLOW_TOKENS,
    WORKSPACE_CEILING_LEGACY_VALUE_ALIASES,
    WORKSPACE_CEILING_VOCAB,
    tier_rank,
)

#: The authority is exercised exactly as far as the level says: no extra
#: gate, no prompt, no stored intent behind it.
POLICY_ALLOW = "allow"

#: The authority is gated by an ADDITIONAL interactive prompt on top of the
#: level.  ``ask`` never raises the level: ``ask`` over ``banned`` still
#: grants nothing (see :func:`effective_level` / :func:`needs_prompt`).
POLICY_ASK = "ask"

#: No authority at all: the level collapses to the deny token of its grain
#: (``"banned"``, or ``False`` on the boolean ``container`` grain).
POLICY_DENY = "deny"

#: The closed set of legal policy tokens (order is presentation only).
POLICIES: Tuple[str, ...] = (POLICY_ALLOW, POLICY_ASK, POLICY_DENY)

#: The deny token of every STRING grain.
DENY_LEVEL = "banned"

#: The deny token of the boolean grain (``container``).
DENY_LEVEL_BOOLEAN = False

#: The level whose name collides with :data:`POLICY_ASK`.  It is a LEVEL: the
#: legacy prompt-at-write-time tier.  Named here so both readings are visible
#: side by side.
PROMPT_LEVEL = "ask"

#: The only keys a nested permission mapping may carry.
_NESTED_KEYS = frozenset(("level", "policy"))

#: Every level token that exists on ANY grain of
#: :data:`security.resource_catalog.RESOURCE_CATALOG`.  Derived, never
#: hand-copied: an unknown token is exactly a token absent from this set (the
#: boolean ``container`` levels are validated by type instead).
KNOWN_LEVELS: frozenset = frozenset(
    token
    for values in RESOURCE_CATALOG.values()
    for token in values
    if isinstance(token, str)
)


#: Aliases folded onto a canonical REQUIRED token before the tier lookup.
#: ``true``/``yes`` mean "the write tier of this grain" (the boolean-grain
#: spelling), ``false``/``no``/``deny``/``denied`` mean its deny token, and
#: ``all`` means the top tier (spelled ``full`` where that level exists).
_REQUIRED_TOKEN_ALIASES = {
    "false": DENY_LEVEL,
    "no": DENY_LEVEL,
    "deny": DENY_LEVEL,
    "denied": DENY_LEVEL,
    "true": "write",
    "yes": "write",
    "all": "full",
}

#: Aliases folded onto a canonical ALLOWED token before the tier lookup.  Only
#: the spellings the gate has always accepted on that side are folded; an
#: allowed value that is no tier of the grain fails closed.
_ALLOWED_TOKEN_ALIASES = {
    "deny": DENY_LEVEL,
    "denied": DENY_LEVEL,
    "all": "full",
}


def _required_token(required: Any) -> str:
    """Normalise a REQUIRED level token (fold the boolean-grain spellings)."""
    token = str(required).lower()
    return _REQUIRED_TOKEN_ALIASES.get(token, token)


def _allowed_token(allowed: Any) -> str:
    """Normalise an ALLOWED level token (fold the legacy spellings)."""
    token = str(allowed).lower()
    return _ALLOWED_TOKEN_ALIASES.get(token, token)


def level_satisfies(grain: str, required: Any, allowed: Any) -> bool:
    """
    Decide whether the LEVEL *allowed* satisfies *required* on the SAME *grain*.

    PURE LEVEL COMPARISON: it answers "is the granted level at or above the
    required one on this grain's ladder" and nothing else.  The policy axis is
    NOT read here: a call whose granted level is too low may still be
    PROMPTED rather than denied when its policy is ``ask`` -- that question
    belongs to :func:`needs_prompt`, which returns the tri-state disposition.
    There is no ``"ASK"`` sentinel in this function any more.

    The comparison is PER GRAIN on :data:`security.resource_catalog.GRANT_LEVEL_TIERS`:
    the requirement and the grant must both be tiers of *grain*'s own ladder,
    and a tier satisfies a requirement at or below it.  A token of another
    grain is not a level of this grain; the flat cross-grain order this
    replaces compared such pairs and could grant them.

    FAIL-CLOSED: an unknown grain (including the boolean ``container`` grain,
    which has no ladder), an unknown token on either side, and a non-string
    level that is not a bool all return ``False``.  There is no
    exact-string-match fallback: two values that merely share a spelling grant
    nothing.

    WHITESPACE IS NOT NORMALISED: only case is folded.  A value such as
    ``" read"`` is no tier of any grain and therefore fails closed, exactly
    as the flat rank comparison it replaces did (pinned by
    ``tests/test_ci_read_tool.py::test_ci_requirement_splits_on_first_colon_only``
    and ``tests/test_ci_resource_grant.py``).

    A real ``bool`` on the allowed side is the boolean grain's own answer and
    short-circuits (``True`` grants, ``False`` denies) whatever *grain* is
    named, exactly as before.
    """
    if isinstance(allowed, bool):
        return allowed is True

    required_rank = tier_rank(grain, _required_token(required))
    if required_rank is None:
        return False

    allowed_rank = tier_rank(grain, _allowed_token(allowed))
    if allowed_rank is None:
        return False

    return required_rank <= allowed_rank


class InvalidPermissionError(ValueError):
    """
    Raised when a permission value cannot be read on the two axes.

    Subclasses ``ValueError`` so a caller with a fail-closed requirement can
    catch ``ValueError`` once and deny the grain; the message always names
    the offending value and the axis it failed on, so the failure is visible
    rather than a silent downgrade.
    """


def _check_level(level: Any) -> None:
    """
    Raise :class:`InvalidPermissionError` unless *level* is a known level.

    A real ``bool`` is a legal level (the ``container`` grain); any other
    type, and any string outside :data:`KNOWN_LEVELS`, is refused.  ``0`` /
    ``1`` are refused too -- they are not the boolean grain's levels, they
    are integers that would compare equal to them.
    """
    if isinstance(level, bool):
        return
    if isinstance(level, str):
        if level in KNOWN_LEVELS:
            return
        raise InvalidPermissionError(
            f"unknown permission level {level!r} (known levels: "
            f"{sorted(KNOWN_LEVELS)}; a level outside the catalog fails closed)"
        )
    raise InvalidPermissionError(
        f"invalid permission level {level!r} of type {type(level).__name__} "
        "(expected a level token string or a bool for the container grain)"
    )


def _check_policy(policy: Any) -> None:
    """Raise :class:`InvalidPermissionError` unless *policy* is a policy token."""
    if policy in POLICIES:
        return
    raise InvalidPermissionError(
        f"unknown permission policy {policy!r} (valid: {list(POLICIES)}; "
        "the policy axis is ternary -- a scalar level such as 'write' is NOT "
        "a policy)"
    )


def _deny_level(level: Any) -> Any:
    """Return the deny-all token of *level*'s grain (``False`` / ``"banned"``)."""
    if isinstance(level, bool):
        return DENY_LEVEL_BOOLEAN
    return DENY_LEVEL


def parse_permission(value: Any) -> Tuple[Any, str]:
    """
    Read *value* on both axes and return ``(level, policy)``.

    Accepted forms::

        "write"                              -> ("write", "allow")
        "ask"                                -> ("ask", "allow")   # a LEVEL
        True                                 -> (True, "allow")    # container
        {"level": "write", "policy": "ask"}  -> ("write", "ask")
        {"level": "write"}                   -> ("write", "allow")

    A LEGACY SCALAR (a level token, or a bool for the ``container`` grain)
    carries no policy, and legacy data had no policy axis: the absence is
    read as :data:`POLICY_ALLOW` -- "no decision was recorded, so do exactly
    what the gate did before".  It is emphatically NOT read as ``ask`` or as
    ``deny``; adding authority is not this function's business.

    A scalar ``"ask"`` is a LEVEL (the legacy prompt-at-write-time tier) and
    is returned with policy :data:`POLICY_ALLOW`.  It is never reinterpreted
    as :data:`POLICY_ASK`: the policy axis is only read from the nested form.

    The nested form is validated: unknown keys, a missing ``level``, an
    unknown level token or an unknown policy token all raise
    :class:`InvalidPermissionError`, i.e. they fail closed and say so.  A
    nested form that omits ``policy`` defaults to :data:`POLICY_ALLOW`, the
    same legacy reading as the scalar form.
    """
    if isinstance(value, dict):
        unknown = set(value) - _NESTED_KEYS
        if unknown:
            raise InvalidPermissionError(
                f"unknown permission key(s) {sorted(unknown)} in {value!r} "
                f"(a nested permission carries only {sorted(_NESTED_KEYS)})"
            )
        if "level" not in value:
            raise InvalidPermissionError(
                f"permission mapping {value!r} has no 'level' "
                "(there is no implicit level: refusing rather than guessing)"
            )
        level = value["level"]
        policy = value.get("policy", POLICY_ALLOW)
        _check_level(level)
        _check_policy(policy)
        return level, policy
    _check_level(value)
    return value, POLICY_ALLOW


def lowest_non_banned_tier(grain: str) -> Any:
    """
    Return the LOWEST non-banned tier token of *grain*'s ladder, else ``None``.

    DERIVED from :data:`security.resource_catalog.GRANT_LEVEL_TIERS` -- no
    per-grain string is hardcoded here, so adding a grain or reordering a
    ladder needs no change to the migration.  ``None`` covers an unknown grain
    and the boolean ``container`` grain (which has no ladder), i.e. every case
    where no tier can be derived: the caller must then fail closed.
    """
    tiers = GRANT_LEVEL_TIERS.get(grain) if isinstance(grain, str) else None
    if tiers is None:
        return None
    for tier in tiers:
        for token in tier:
            if token != DENY_LEVEL and token != DENY_LEVEL_BOOLEAN:
                return token
    return None


def migrate_legacy_ask(grain: str, value: Any) -> Any:
    """
    Migrate a legacy stored SCALAR ``"ask"`` on *grain* to the two-axis pair.

    A stored scalar ``"ask"`` is the legacy prompt-at-write-time LEVEL.  From
    this slice on, prompting is the POLICY axis's job, so the stored value is
    rewritten to::

        {"level": <grain's lowest non-banned tier>, "policy": "ask"}

    The tier comes from :func:`lowest_non_banned_tier` (the table, never a
    hardcoded per-grain string) and is the LOWEST usable tier on purpose: the
    migration must never WIDEN what the stored value authorises.  Everything
    at or below that tier runs silently, anything above it now PROMPTS (it
    used to be a silent allow below the ``ask`` tier and a prompt above it).

    Any other value -- including a nested mapping, a bool, a level token -- is
    returned UNCHANGED.  A scalar ``"ask"`` on a grain whose ladder carries NO
    ``ask`` tier (``mcp``, ``ci``, ``credential``, the boolean ``container``
    grain, an unknown grain) is NOT a legacy level at all -- it is an unknown
    token, and migrating it to ``(lowest tier, ask)`` would WIDEN what the
    stored value authorises.  It is therefore returned unchanged too, so the
    caller's own validity check lands it on the grain's DENY token: fail
    closed, never dropped.
    """
    if isinstance(value, str) and value.strip().lower() == PROMPT_LEVEL:
        if tier_rank(grain, PROMPT_LEVEL) is None:
            return value
        level = lowest_non_banned_tier(grain)
        if level is None:
            return value
        return to_wire(level, POLICY_ASK)
    return value


def effective_level(level: Any, policy: str) -> Any:
    """
    Return the level that actually applies under *policy*.

    :data:`POLICY_DENY` collapses the level to its grain's deny token
    (``"banned"``, or ``False`` for the boolean ``container`` grain);
    :data:`POLICY_ALLOW` and :data:`POLICY_ASK` leave the level untouched.
    The policy may only REDUCE authority -- the result is never more
    permissive than *level*, which is the structural half of "a session may
    never exceed its workspace ceiling".

    :data:`POLICY_ASK` deliberately does NOT change the level: the prompt is
    an additional gate (see :func:`needs_prompt`), not a level, so ``ask``
    over ``banned`` grants nothing.
    """
    _check_policy(policy)
    if policy == POLICY_DENY:
        return _deny_level(level)
    return level


#: Tri-state dispositions returned by :func:`needs_prompt`.
DISPOSITION_ALLOW = "allow"
DISPOSITION_PROMPT = "prompt"
DISPOSITION_DENY = "deny"


def needs_prompt(required: Any, granted_level: Any, policy: str) -> str:
    """
    Return the tri-state disposition of the requirement *required* against
    ``(granted_level, policy)``: :data:`DISPOSITION_ALLOW`,
    :data:`DISPOSITION_PROMPT` or :data:`DISPOSITION_DENY`.

    *required* is the declared requirement entry ``"grain:level"`` (the gate
    loop's ``req``); the grain is the part before the first ``:``.

    The rule, in order:

    1. policy :data:`POLICY_DENY`, an unknown policy token, a malformed
       requirement, or an unknown grain/level -> :data:`DISPOSITION_DENY`
       (fail closed);
    2. a granted level that already IS the grain's deny token never prompts
       and never allows: a prompt there would be a false affordance;
    3. ``required <= granted`` on the grain's ladder ->
       :data:`DISPOSITION_ALLOW` (policy ``allow`` and ``ask`` alike: an
       ``ask`` policy only gates what reaches ABOVE the granted level);
    4. ``required > granted`` -> :data:`DISPOSITION_PROMPT` when the policy is
       :data:`POLICY_ASK`, :data:`DISPOSITION_DENY` when it is
       :data:`POLICY_ALLOW` (an ``allow`` policy refuses above the level).

    Note the consequence the ruling names: ``ask`` at the grain's TOP tier
    adds nothing, because no requirement reaches above it.
    """
    if policy not in POLICIES:
        return DISPOSITION_DENY
    if policy == POLICY_DENY:
        return DISPOSITION_DENY
    if not isinstance(required, str) or ":" not in required:
        return DISPOSITION_DENY
    grain, required_value = required.split(":", 1)

    granted = granted_level
    if isinstance(granted, dict):
        # Tolerate a passed-through wire pair rather than guessing.
        try:
            granted, nested_policy = parse_permission(granted)
        except InvalidPermissionError:
            return DISPOSITION_DENY
        if nested_policy == POLICY_DENY:
            return DISPOSITION_DENY

    if isinstance(granted, bool):
        return DISPOSITION_ALLOW if granted is True else DISPOSITION_DENY
    if not isinstance(granted, str):
        return DISPOSITION_DENY
    if granted.strip().lower() == DENY_LEVEL:
        return DISPOSITION_DENY

    required_rank = tier_rank(grain, _required_token(required_value))
    granted_rank = tier_rank(grain, _allowed_token(granted))
    if required_rank is None or granted_rank is None:
        return DISPOSITION_DENY
    if required_rank <= granted_rank:
        return DISPOSITION_ALLOW
    return DISPOSITION_PROMPT if policy == POLICY_ASK else DISPOSITION_DENY


def _ceiling_permits(ceiling: Any) -> bool:
    """
    Read the BINARY ceiling and return True when it permits the grain.

    The ceiling is allow/deny only by design; a ternary form (``"ask"``) is
    refused rather than guessed at, since "the workspace asks" is not a
    ceiling meaning this slice defines.
    """
    if isinstance(ceiling, bool):
        return ceiling
    if isinstance(ceiling, str):
        token = ceiling.strip().lower()
        if token in ("allow", "true"):
            return True
        if token in ("deny", "false", "banned"):
            return False
    raise InvalidPermissionError(
        f"invalid workspace ceiling {ceiling!r}: the ceiling is BINARY "
        "(permit/deny) and carries no policy of its own"
    )


def clamp_to_ceiling(entry: Any, ceiling: Any) -> Tuple[Any, str]:
    """
    Apply the binary workspace *ceiling* to *entry* and return ``(level, policy)``.

    *entry* is read with :func:`parse_permission` (scalar or nested form).

    A DENYING ceiling forces :data:`POLICY_DENY` and the grain's deny level,
    whatever the session asked for -- ``ask`` cannot survive a ceiling that
    forbids the grain, and neither can ``allow``.

    A PERMITTING ceiling leaves the session's own policy untouched,
    ``ask`` included: the ceiling only says the grain may carry authority at
    all, so it must not silently flatten a prompt into a silent grant.  A
    permitting ceiling also cannot ADD authority -- it never raises the level
    or the policy, it simply declines to reduce them.

    The asymmetry is the point: the ceiling is binary and the session policy
    is ternary, and the two never mix into a single ladder.
    """
    level, policy = parse_permission(entry)
    if _ceiling_permits(ceiling):
        return level, policy
    return _deny_level(level), POLICY_DENY


def normalize_ceiling(resource: Any, value: Any) -> Tuple[bool, Optional[str]]:
    """
    Read a STORED workspace ceiling *value* for *resource* as a bool + report.

    The ceiling is BINARY (design §4): ``True`` permits the grain, ``False``
    denies it.  This is the ONLY place a stored ceiling -- including the
    legacy level-string spellings still present in older workspaces -- is
    interpreted, so the runtime gate, the write-path validator and vault
    repair can never disagree.

    Returns ``(permitted, report)``.  ``report`` is ``None`` when the stored
    value needed no interpretation (a real bool, an honest deny token, or the
    grain's own top/unrestricted token); otherwise it is a NAMED line
    explaining why the grain is DENIED and naming the remedy, so a merge can
    log it.

    Every non-honest token FAILS CLOSED (denied).  In particular a legacy
    LEVEL BOUND (``git: "read"``, ``git: "write_on_feature_branch"``,
    ``network: "write"``) is DENIED rather than permitted: the binary ceiling
    cannot express a bound, and turning one into a plain permit would WIDEN a
    session the bound was capping.
    """
    if isinstance(value, bool):
        return value, None
    if isinstance(value, dict):
        return False, "workspace ceiling %s = %r: %s" % (
            resource,
            value,
            CEILING_BINARY_REFUSAL.format(value=value),
        )
    if not isinstance(value, str):
        return False, CEILING_UNKNOWN_REFUSAL.format(
            resource=resource, value=value
        )

    token = value.strip().lower()
    if token in CEILING_DENY_TOKENS:
        return False, None
    vocab = WORKSPACE_CEILING_VOCAB.get(resource, ())
    allow_tokens = WORKSPACE_CEILING_ALLOW_TOKENS.get(resource, ())
    if token in allow_tokens:
        return True, None
    resolved = token
    if resolved not in vocab:
        alias = WORKSPACE_CEILING_LEGACY_VALUE_ALIASES.get(resolved)
        if alias is not None and (alias in vocab or alias in allow_tokens):
            resolved = alias
    if resolved in allow_tokens:
        return True, None
    if resolved == PROMPT_LEVEL and PROMPT_LEVEL in vocab:
        return False, CEILING_ASK_REFUSAL.format(resource=resource, value=value)
    if resolved in vocab:
        return False, CEILING_BOUND_REFUSAL.format(resource=resource, value=value)
    return False, CEILING_UNKNOWN_REFUSAL.format(resource=resource, value=value)


def to_wire(level: Any, policy: str) -> Any:
    """
    Serialise the two axes back to their stored form.

    A policy of :data:`POLICY_ALLOW` (the legacy reading) serialises to the
    FLAT SCALAR *level* -- byte-identical to today's stored values, so this
    slice changes no wire format and requires no data migration.  Only a
    non-default policy needs the nested ``{"level": ..., "policy": ...}``
    form.
    """
    _check_policy(policy)
    if policy == POLICY_ALLOW:
        return level
    return {"level": level, "policy": policy}


def from_wire(obj: Any) -> Tuple[Any, str]:
    """
    Read a stored permission back into ``(level, policy)``.

    Accepts both wire forms, so ``from_wire(to_wire(level, policy))`` returns
    the original pair for every level and every policy.  Delegates to
    :func:`parse_permission`: the wire form IS the accepted form, and having
    two different readers would be one reader too many.
    """
    return parse_permission(obj)


#: Refusal message raised wherever the policy axis cannot be honoured.  No
#: prompt machinery exists in the layers below this module, so an ``ask``
#: policy would be an unenforceable grant: it is refused BY NAME rather than
#: stored and silently ignored.  ``{layer}`` names the layer refusing.
ASK_POLICY_REFUSAL = (
    "the policy axis 'ask' is refused at {layer}: no prompt machinery exists "
    "there, so an 'ask' policy cannot be honoured (store 'allow' or 'deny')"
)

#: Refusal message raised when a nested (policy-bearing) value reaches the
#: BINARY workspace ceiling.  The ceiling is permit/deny only and the policy
#: axis is session-level only.
CEILING_BINARY_REFUSAL = (
    "the workspace ceiling is binary; the policy axis is session-level "
    "(a nested permission such as {value!r} is refused at the ceiling)"
)

#: Report line (returned by :func:`normalize_ceiling`, logged by the gate) for
#: a stored ``ask`` ceiling.  ``ask`` is a SESSION level; the ceiling never
#: prompts, so the grain is DENIED and the remedy is named.
CEILING_ASK_REFUSAL = (
    "workspace ceiling {resource} = {value!r}: 'ask' is a session-level level "
    "and never a ceiling -- the ceiling is BINARY, so the grain is DENIED "
    "(set it to true to allow the grain, or false to keep it denied)"
)

#: Report line for a stored legacy LEVEL BOUND (a level of the grain that is
#: not its top/unrestricted token).  The binary ceiling has no level caps and
#: must never widen the session the bound was capping, so the bound DENIES.
CEILING_BOUND_REFUSAL = (
    "workspace ceiling {resource} = {value!r}: the binary ceiling has no level "
    "caps, so this legacy bound is treated as DENIED (never as a permit, "
    "which would widen a session it was capping); set it to true to allow the "
    "whole grain, or false to keep it denied)"
)

#: Report line for a ceiling token that is no level of the grain, or a value
#: of the wrong type.  Unknown tokens fail closed.
CEILING_UNKNOWN_REFUSAL = (
    "workspace ceiling {resource} = {value!r}: unknown ceiling token for this "
    "resource -- the ceiling is BINARY (true/false), so the grain is DENIED"
)


def refuse_ask_policy(policy: Any, layer: str) -> None:
    """Raise :class:`InvalidPermissionError` when *policy* is ``POLICY_ASK``."""
    _check_policy(policy)
    if policy == POLICY_ASK:
        raise InvalidPermissionError(ASK_POLICY_REFUSAL.format(layer=layer))


def to_storable(value: Any, layer: str) -> Any:
    """Read *value* on both axes, refuse ``ask`` at *layer*, return the wire form."""
    level, policy = parse_permission(value)
    refuse_ask_policy(policy, layer)
    return to_wire(level, policy)
