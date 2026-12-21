"""test_level_rank_completeness.py -- GRANT_LEVEL_TIERS must cover the catalog.

Defect pinned here: ``allow`` is a legal session level for the ``host_bash``
grain (``RESOURCE_CATALOG['host_bash'] == banned|ask|allow``, mirrored by
``thoughtmachine.security.PERMISSION_SCHEMA``) but was absent from the grant
rank table the gate compared with.  An unranked level used to make the
comparison fall back to exact string equality, so a ``host_bash:allow`` grant
answered a ``host_bash:ask`` requirement with False -- a real grant read as a
refusal, and the ask tier unreachable for the grain.

The comparison is now PER GRAIN (``security.permission_axis.level_satisfies``
over ``security.resource_catalog.GRANT_LEVEL_TIERS``) and fails closed for an
unranked token, so the ratchet below pins the tier list of each grain.

Three pins:

* (A) a completeness ratchet: every STRING level of every catalog grain appears
  exactly once on that grain's OWN tier list, parametrized per (grain, level)
  so a future vocabulary addition fails loudly and names the token.  The
  boolean ``container`` grain is excluded BY DESIGN, and that exclusion is
  asserted rather than silently skipped.
* (B) the ordering regression: ``allow`` ranks strictly above ``ask`` on the
  host_bash ladder, plus the contract of ``_min_permission`` -- the session x
  workspace CAPABILITY merge, the only merge the gate performs now that the
  worker footprint is gone.
* (C) the end-to-end receipt through the real ``check_required_categories``:
  the tool declares the ENTRY requirement ``host_bash:use`` and a session
  ``host_bash: ask`` grant is DENIED in worker context.  Under the
  entry-policy model ``use`` is not an ask-meaningful entry
  (``ENTRY_VOCAB['host_bash']['use']['ask_meaningful'] is False``), so the ask
  can never reach a prompt -- it is refused outright, worker or not.
"""

import pytest

from security.resource_catalog import GRANT_LEVEL_TIERS, RESOURCE_CATALOG, tier_rank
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
    """Every string level of every grain sits on that grain's OWN tier list.

    An unranked level no longer falls back to exact string equality: it fails
    closed, so a grant at that level would refuse every requirement of its
    grain (that is how ``host_bash:allow`` used to answer ``host_bash:ask``
    with False).
    """
    assert grain in GRANT_LEVEL_TIERS, (
        f"grain {grain!r} is in RESOURCE_CATALOG but has no GRANT_LEVEL_TIERS "
        f"ladder -- every level of it would fail closed"
    )
    flat = [lv for tier in GRANT_LEVEL_TIERS[grain] for lv in tier]
    assert flat.count(level) == 1, (
        f"level {level!r} is a legal session value for grain {grain!r} "
        f"(RESOURCE_CATALOG) but appears {flat.count(level)} times on that "
        f"grain's tier ladder {GRANT_LEVEL_TIERS[grain]!r} -- it must appear "
        f"exactly once"
    )
    assert tier_rank(grain, level) is not None


def test_non_string_catalog_levels_are_booleans_only():
    """The rank ratchet exempts the boolean ``container`` grain BY DESIGN.

    Pinned rather than silently skipped: the only non-string levels in the
    catalog are ``container``'s two booleans, which are compared by
    ``level_satisfies``' own ``isinstance(allowed, bool)`` branch, not by a
    tier ladder -- ``container`` therefore has NO entry in GRANT_LEVEL_TIERS.
    """
    non_string = {
        (grain, level)
        for grain, levels in RESOURCE_CATALOG.items()
        for level in levels
        if not isinstance(level, str)
    }
    assert non_string == {("container", True), ("container", False)}
    assert "container" not in GRANT_LEVEL_TIERS


# ── (B) the ordering regression ─────────────────────────────────────────────


def test_allow_ranks_strictly_above_ask():
    """host_bash's own scale is banned < ask < allow; its ladder must say so."""
    assert tier_rank("host_bash", "allow") > tier_rank("host_bash", "ask")
    assert GRANT_LEVEL_TIERS["host_bash"] == (("banned",), ("ask",), ("allow",))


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

    ``host_bash`` declares ONE entry (``use``), so the tool's requirement is
    ``host_bash:use`` and the grant is an entry map ``{"use": "ask"}``.  An
    ``ask`` POLICY on that entry refuses outright -- ``use`` is not an
    ask-meaningful entry (``ask_meaningful: False``), so no prompt can ever be
    shown for it -- and it therefore denies instead of executing on the host
    unprompted.  The gate no longer merges a worker footprint, so it must also
    leave the caller's effective dict exactly as it received it.
    """
    # A stored legacy ``ask`` reaches the gate MIGRATED (the session model and
    # every coerce boundary rewrite it) to the entry map below.
    effective = {"host_bash": {"use": "ask"}}
    ok, msg = check_required_categories(
        ["host_bash:use"],
        dict(effective),
        "HostBashTool",
        {"command": "echo hi"},
        "run a host shell command",
        event_bus=None,
        is_worker_context=True,
    )

    assert ok is False
    # Old pin: the legacy LEVEL requirement ``host_bash:allow`` against the
    # policy pair ``{"level": "ask", "policy": "ask"}``, with the message
    # pinned only by the ``"interactive approval" in msg`` substring (that
    # spelling of the requirement is now a VOCAB refusal, not an ask).
    assert msg == (
        "Permission denied: Tool requires host_bash:use, host_bash:use is set "
        "to 'ask' but ask is not meaningful for this entry "
        "(ask_meaningful:false) \u2014 no prompt can be shown for it; refused."
    )
    assert "interactive approval" not in msg

    # The same denial, and an UNMIGRATED scalar ``ask`` is a bare LEVEL with no
    # policy axis: that form hard-denies through the legacy scalar branch
    # WITHOUT ever offering a prompt.
    raw = {"host_bash": "ask"}
    ok_raw, msg_raw = check_required_categories(
        ["host_bash:use"],
        raw,
        "HostBashTool",
        {"command": "echo hi"},
        "run a host shell command",
        event_bus=None,
        is_worker_context=True,
    )
    assert raw == {"host_bash": "ask"}
    assert ok_raw is False
    assert msg_raw == (
        "Permission denied: Tool requires host_bash:use, "
        "but session allows host_bash:ask"
    )
    assert "interactive approval" not in msg_raw
