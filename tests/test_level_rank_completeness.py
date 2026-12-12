"""test_level_rank_completeness.py -- GRANT_LEVEL_RANKS must cover the catalog.

Defect pinned here: ``allow`` is a legal session level for the ``host_bash``
grain (``RESOURCE_CATALOG['host_bash'] == banned|ask|allow``, mirrored by
``thoughtmachine.security.PERMISSION_SCHEMA``) but was absent from
``security.resource_catalog.GRANT_LEVEL_RANKS``.  An unranked level makes
``security.gate_helpers._value_satisfies`` fall back to exact string equality
(its ``required_level is None or allowed_level is None`` branch), so a
``host_bash:allow`` grant answered a ``host_bash:ask`` requirement with False --
a real grant read as a refusal, and the ask tier unreachable for the grain.

Three pins:

* (A) a completeness ratchet: every STRING level of every catalog grain has a
  rank, parametrized per (grain, level) so a future vocabulary addition fails
  loudly and names the token.  The boolean ``container`` grain is excluded BY
  DESIGN, and that exclusion is asserted rather than silently skipped.
* (B) the ordering regression: ``allow`` ranks strictly above ``ask``, plus the
  contract of ``_min_permission`` -- the session x workspace CAPABILITY merge,
  the only merge the gate performs now that the worker footprint is gone.
* (C) the end-to-end receipt through the real ``check_required_categories``:
  a session ``host_bash: ask`` reaches the prompt branch (the rank table is
  what makes ``host_bash:allow`` resolve above the ask tier) and is DENIED in
  worker context, where an ``ask`` can never be answered.
"""

import pytest

from security.resource_catalog import GRANT_LEVEL_RANKS, RESOURCE_CATALOG
from security.security_gate import _min_permission, check_required_categories

# ── (A) completeness ratchet ────────────────────────────────────────────────

_STRING_LEVEL_PARAMS = [
    pytest.param(grain, level, id=f"{grain}:{level}")
    for grain, levels in RESOURCE_CATALOG.items()
    for level in levels
    if isinstance(level, str)
]


@pytest.mark.parametrize("grain,level", _STRING_LEVEL_PARAMS)
def test_every_catalog_string_level_has_a_grant_rank(grain, level):
    """Every string level of every grain is ranked in GRANT_LEVEL_RANKS.

    A missing rank does not fail loudly at runtime: ``_value_satisfies`` falls
    back to exact string equality for it, so a grant at that level silently
    refuses every requirement below it (that is how ``host_bash:allow`` used to
    answer ``host_bash:ask`` with False).
    """
    assert level in GRANT_LEVEL_RANKS, (
        f"level {level!r} is a legal session value for grain {grain!r} "
        f"(RESOURCE_CATALOG) but is missing from GRANT_LEVEL_RANKS -- an "
        f"absent rank makes security.gate_helpers._value_satisfies fall back "
        f"to exact string equality, refusing every lower requirement"
    )


def test_non_string_catalog_levels_are_booleans_only():
    """The rank ratchet exempts the boolean ``container`` grain BY DESIGN.

    Pinned rather than silently skipped: the only non-string levels in the
    catalog are ``container``'s two booleans, which are compared by
    ``_value_satisfies``' own ``isinstance(allowed, bool)`` branch, not by
    GRANT_LEVEL_RANKS.
    """
    non_string = {
        (grain, level)
        for grain, levels in RESOURCE_CATALOG.items()
        for level in levels
        if not isinstance(level, str)
    }
    assert non_string == {("container", True), ("container", False)}


# ── (B) the ordering regression ─────────────────────────────────────────────


def test_allow_ranks_strictly_above_ask():
    """host_bash's own scale is banned < ask < allow; the flat table must agree."""
    assert GRANT_LEVEL_RANKS["allow"] > GRANT_LEVEL_RANKS["ask"]


def test_min_permission_fails_closed_on_a_level_token_override():
    """INVERTED, not weakened: ``_min_permission`` merges capability FLAGS only.

    Before, a worker footprint declared as a level token (``{"host_bash":
    "ask"}``) was folded here through the ``_level`` helper and kept the more
    restrictive side.  That merge layer is deleted -- a worker declares no
    permissions of its own and inherits the session grant -- so the only legal
    override is a workspace capability flag (``True``/``False``) or ``None``.
    Anything else is outside the contract and must fail closed rather than be
    read as (or compared against) a grant.
    """
    assert _min_permission("allow", "ask") == "banned"
    assert _min_permission("ask", "allow") == "banned"
    assert _min_permission("allow", "banned") == "banned"


def test_min_permission_fails_closed_on_the_boolean_axis_too():
    """The same fail-closed rule, spelled in ``container``'s own vocabulary."""
    assert _min_permission(True, "ask") is False
    assert _min_permission(False, "ask") is False


def test_min_permission_capability_flag_contract():
    """What remains: ``None``/``True`` pass through, ``False`` hard-denies."""
    assert _min_permission("read", None) == "read"
    assert _min_permission("read", True) == "read"
    assert _min_permission("read", False) == "banned"
    assert _min_permission(True, None) is True
    assert _min_permission(True, True) is True
    assert _min_permission(True, False) is False


# ── (C) end-to-end receipt through the real gate ────────────────────────────


def test_worker_ask_grant_is_denied_end_to_end():
    """A session ``host_bash: ask`` is denied in worker context.

    ``host_bash:allow`` is the top of the grain's scale, so a request for it
    against an ``ask`` grant lands on the ask tier -- which in worker context
    (``is_worker_context=True``) can never be answered and therefore denies
    instead of executing on the host unprompted.  The gate no longer merges a
    worker footprint, so it must also leave the caller's effective dict
    exactly as it received it.
    """
    effective = {"host_bash": "ask"}
    ok, msg = check_required_categories(
        ["host_bash:allow"],
        effective,
        "HostBashTool",
        {"command": "echo hi"},
        "run a host shell command",
        event_bus=None,
        is_worker_context=True,
    )

    assert effective == {"host_bash": "ask"}
    assert ok is False
    assert "interactive approval" in msg
