"""Pin the two-axis permission schema ``security.permission_axis`` (D3).

The schema under test: ONE permission value is a ``(level, policy)`` pair.
The level is the catalog vocabulary owned by
``security.resource_catalog``; the policy is ternary (``allow`` / ``ask`` /
``deny``) and may only ever REDUCE authority.  The workspace ceiling is
BINARY and is the ceiling, not a third policy value.

What is pinned here:

1. legacy scalars round-trip unchanged (no wire-byte change, no migration),
   including the flat-dict shape the session sidecar actually stores;
2. a scalar ``"ask"`` is a LEVEL, never a POLICY (the one ambiguity this
   schema invites);
3. ``policy=deny`` collapses to the grain's deny token (``banned`` /
   ``False``);
4. ``policy=ask`` over a denied level grants nothing;
5. a permitting ceiling PRESERVES ``ask``; a denying ceiling forces ``deny``;
6. unknown level / policy tokens are refused visibly, never coerced;
7. the monotonicity invariant: no policy and no ceiling ever RAISES
   authority above the level it was given.
"""

from __future__ import annotations

import pytest

from security.permission_axis import (
    DENY_LEVEL,
    POLICIES,
    POLICY_ALLOW,
    POLICY_ASK,
    POLICY_DENY,
    PROMPT_LEVEL,
    InvalidPermissionError,
    clamp_to_ceiling,
    effective_level,
    from_wire,
    needs_prompt,
    parse_permission,
    to_wire,
)
from security.resource_catalog import RESOURCE_CATALOG, tier_rank

#: Every ``(grain, level)`` pair the catalog admits -- the enumerated cross
#: product of the nine grains and their levels, so a new grain or level
#: extends these tests automatically instead of escaping them.
ALL_LEVELS = [
    (grain, level) for grain, levels in RESOURCE_CATALOG.items() for level in levels
]

#: No hand-copied rank table lives here any more: permissiveness is compared on
#: the grain's OWN tier ladder (``security.resource_catalog.GRANT_LEVEL_TIERS``
#: via ``tier_rank``), the same ordering every grant decision reads.  The
#: boolean ``container`` grain has no string ladder -- ``True`` is its top
#: level and ``False`` its deny level -- so the two ends of the scale stand in
#: for it.

def _rank(grain, level) -> float:
    """Tier index of *level* on *grain*'s ladder (booleans: True top, False 0)."""
    if isinstance(level, bool):
        return 4.0 if level else 0.0
    rank = tier_rank(grain, level)
    assert rank is not None, (grain, level)
    return float(rank)


# ---------------------------------------------------------------------------
# 1. Legacy scalars: unchanged reading, unchanged wire bytes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("grain,level", ALL_LEVELS)
def test_legacy_scalar_parses_to_allow_and_round_trips_unchanged(grain, level):
    """A legacy scalar is ``(level, allow)`` and serialises back verbatim."""
    parsed_level, policy = parse_permission(level)
    assert parsed_level == level
    assert policy == POLICY_ALLOW

    wire = to_wire(parsed_level, policy)
    assert wire == level
    # The type must survive too: a bool ``container`` grant is not ``1``.
    assert type(wire) is type(level)
    assert from_wire(wire) == (level, POLICY_ALLOW)


def test_flat_permission_dict_is_byte_identical_after_a_wire_round_trip():
    """Whole sidecar dicts survive: every value stays a flat scalar."""
    flat = {
        "git": "write_on_feature_branch",
        "filesystem": "read",
        "container": True,
        "network": "outbound",
        "mcp": "full",
        "host_bash": "allow",
        "ci": "read",
        "credential": "use",
        "visual": "view",
    }
    wired = {}
    for grain, value in flat.items():
        level, policy = parse_permission(value)
        assert policy == POLICY_ALLOW, grain
        wired[grain] = to_wire(level, policy)
    assert wired == flat


def test_only_a_non_allow_policy_needs_the_nested_wire_form():
    """``allow`` serialises flat; ``ask``/``deny`` are the only nested bytes."""
    assert to_wire("write", POLICY_ALLOW) == "write"
    assert to_wire(True, POLICY_ALLOW) is True
    assert to_wire("write", POLICY_ASK) == {"level": "write", "policy": POLICY_ASK}
    assert to_wire("write", POLICY_DENY) == {"level": "write", "policy": POLICY_DENY}


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("grain,level", ALL_LEVELS)
def test_wire_round_trip_is_lossless_for_every_level_and_policy(
    grain, level, policy
):
    wire = to_wire(level, policy)
    assert from_wire(wire) == (level, policy)


# ---------------------------------------------------------------------------
# 2. The ambiguity pin: scalar "ask" is a LEVEL, not a POLICY
# ---------------------------------------------------------------------------


def test_scalar_ask_is_read_as_a_level_not_a_policy():
    """``{"filesystem": "ask"}`` is the legacy prompt-at-write-time LEVEL."""
    level, policy = parse_permission(PROMPT_LEVEL)
    assert (level, policy) == (PROMPT_LEVEL, POLICY_ALLOW)
    # It is NOT reinterpreted as the policy axis ...
    assert policy is not POLICY_ASK
    # ... while the nested form is the ONLY place a policy is read from.
    assert parse_permission({"level": "write", "policy": POLICY_ASK}) == (
        "write",
        POLICY_ASK,
    )
    # The level keeps its own prompting meaning (no silent widening).
    assert needs_prompt(PROMPT_LEVEL, POLICY_ALLOW) is True


def test_nested_form_without_policy_defaults_to_allow():
    """A nested mapping naming only the level carries the legacy reading."""
    assert parse_permission({"level": "read"}) == ("read", POLICY_ALLOW)


# ---------------------------------------------------------------------------
# 3. policy=deny collapses authority, per grain type
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("grain,level", ALL_LEVELS)
def test_deny_collapses_to_the_grain_deny_token(grain, level):
    expected = False if grain == "container" else DENY_LEVEL
    result = effective_level(level, POLICY_DENY)
    assert result == expected
    assert type(result) is type(expected)


def test_deny_on_container_is_false_not_zero():
    """``False`` (not ``0``) -- the grain is boolean, not numeric."""
    assert effective_level(True, POLICY_DENY) is False
    assert effective_level(False, POLICY_DENY) is False


# ---------------------------------------------------------------------------
# 4. policy=ask over a denied level grants nothing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("level", ["banned", False])
def test_ask_over_a_denied_level_grants_nothing_and_offers_no_prompt(level):
    """The prompt is an ADDITIONAL gate: it cannot conjure authority.

    RENAMED from ``test_ask_over_a_denied_level_grants_nothing``, which
    asserted ``needs_prompt(...) is True`` here -- a prompt offered for a call
    the level already forbids, i.e. exactly the false affordance
    ``needs_prompt`` now refuses.  The assertion is INVERTED, not deleted: the
    level stays denied AND no approval is offered.
    """
    assert effective_level(level, POLICY_ASK) == level
    assert needs_prompt(level, POLICY_ASK) is False


def test_allow_never_prompts():
    assert needs_prompt("write", POLICY_ALLOW) is False
    assert needs_prompt(True, POLICY_ALLOW) is False


@pytest.mark.parametrize("grain,level", ALL_LEVELS)
def test_deny_policy_never_offers_a_prompt(grain, level):
    """Case (a): ``deny`` refuses outright, so there is nothing to approve."""
    assert needs_prompt(level, POLICY_DENY) is False


@pytest.mark.parametrize("level", ["banned", False])
def test_ask_never_offers_a_prompt_over_either_spelling_of_deny(level):
    """Case (b): ``banned`` (string grains) and ``False`` (container) alike."""
    assert needs_prompt(level, POLICY_ASK) is False


def test_ask_policy_over_a_permitted_level_offers_a_prompt():
    """Case (c): the ordinary case -- the call proceeds if approved."""
    assert needs_prompt("write", POLICY_ASK) is True


def test_legacy_ask_level_still_offers_a_prompt():
    """Case (d): the ``ask`` LEVEL keeps its own prompting meaning."""
    assert needs_prompt(PROMPT_LEVEL, POLICY_ALLOW) is True


def test_legacy_ask_level_under_a_deny_policy_offers_no_prompt():
    """Case (e): ``ask`` as a level, ``deny`` as the policy -- no affordance."""
    assert needs_prompt(PROMPT_LEVEL, POLICY_DENY) is False


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("grain,level", ALL_LEVELS)
def test_a_prompt_is_only_offered_where_the_call_could_proceed(
    grain, level, policy
):
    """Case (f): the property this function exists to keep.

    Over the full cross-product of grains x levels x policies: a prompt is
    offered only where ``effective_level`` is NOT the grain's deny token.
    A prompt over a denied call would promise an execution that the level
    forbids -- a false affordance, so it must never be offered.
    """
    deny_token = False if grain == "container" else DENY_LEVEL
    denied = effective_level(level, policy) == deny_token
    prompts = needs_prompt(level, policy)
    assert not (prompts and denied), (grain, level, policy)
    if denied:
        assert prompts is False, (grain, level, policy)


def test_the_no_false_affordance_rule_is_not_vacuous():
    """Both sides of case (f) are actually populated."""
    assert needs_prompt("write", POLICY_ASK) is True
    assert needs_prompt("write", POLICY_ALLOW) is False
    assert needs_prompt("banned", POLICY_ASK) is False


# ---------------------------------------------------------------------------
# 5. The binary ceiling: permitting preserves ``ask``, denying forces ``deny``
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("policy", POLICIES)
def test_permitting_ceiling_preserves_the_session_policy(policy):
    entry = {"level": "write", "policy": policy}
    assert clamp_to_ceiling(entry, True) == ("write", policy)
    assert clamp_to_ceiling(entry, "allow") == ("write", policy)


def test_permitting_ceiling_preserves_ask_including_the_feature_branch_tier():
    """``git`` at the branch tier with policy=ask survives a permissive ceiling."""
    assert clamp_to_ceiling({"level": "write", "policy": POLICY_ASK}, True) == (
        "write",
        POLICY_ASK,
    )
    assert clamp_to_ceiling(
        {"level": "write_on_feature_branch", "policy": POLICY_ASK}, "allow"
    ) == ("write_on_feature_branch", POLICY_ASK)


@pytest.mark.parametrize("policy", POLICIES)
def test_denying_ceiling_forces_deny_whatever_the_session_policy(policy):
    entry = {"level": "write", "policy": policy}
    assert clamp_to_ceiling(entry, False) == (DENY_LEVEL, POLICY_DENY)
    assert clamp_to_ceiling(entry, "deny") == (DENY_LEVEL, POLICY_DENY)


def test_denying_ceiling_forces_deny_on_the_boolean_grain():
    assert clamp_to_ceiling({"level": True, "policy": POLICY_ASK}, False) == (
        False,
        POLICY_DENY,
    )
    assert clamp_to_ceiling(True, "banned") == (False, POLICY_DENY)


def test_permitting_ceiling_adds_no_authority():
    """A permissive ceiling declines to reduce; it never raises."""
    assert clamp_to_ceiling("banned", True) == ("banned", POLICY_ALLOW)
    assert clamp_to_ceiling(False, True) == (False, POLICY_ALLOW)


# ---------------------------------------------------------------------------
# 6. Unknown tokens are refused visibly, never coerced
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        {"level": "write", "policy": "prompt"},
        {"level": "write", "policy": "ASK"},  # exact tokens only
        {"level": "write", "policy": "write"},  # a level is not a policy
        {"level": "mega", "policy": "allow"},
        {"level": "write", "policy": "allow", "note": "x"},
        {"policy": "allow"},  # no implicit level
        "mega",
        "",
        1,
        None,
        ["write"],
    ],
)
def test_unknown_or_unreadable_values_are_refused(value):
    with pytest.raises(InvalidPermissionError):
        parse_permission(value)


def test_invalid_permission_error_is_a_value_error():
    """Fail-closed callers can catch ``ValueError`` once and deny the grain."""
    assert issubclass(InvalidPermissionError, ValueError)


@pytest.mark.parametrize(
    "call",
    [
        lambda: effective_level("write", "maybe"),
        lambda: needs_prompt("write", "maybe"),
        lambda: to_wire("write", "maybe"),
        lambda: clamp_to_ceiling({"level": "write", "policy": "maybe"}, True),
        lambda: clamp_to_ceiling("write", "ask"),
    ],
)
def test_unknown_tokens_are_refused_on_every_entry_point(call):
    with pytest.raises(InvalidPermissionError):
        call()


# ---------------------------------------------------------------------------
# 7. The invariant: no policy raises authority
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("grain,level", ALL_LEVELS)
def test_policy_never_raises_authority(grain, level, policy):
    result = effective_level(level, policy)
    assert _rank(grain, result) <= _rank(grain, level), (grain, level, policy, result)
    if policy != POLICY_DENY:
        assert result == level
