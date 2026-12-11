"""test_level_rank_completeness.py -- GRANT_LEVEL_RANKS must cover the catalog.

Defect pinned here: ``allow`` is a legal session level for the ``host_bash``
grain (``RESOURCE_CATALOG['host_bash'] == banned|ask|allow``, mirrored by
``thoughtmachine.security.PERMISSION_SCHEMA``) but was absent from
``security.resource_catalog.GRANT_LEVEL_RANKS``.  An absent rank falls through
``security_gate._min_permission``'s ``_level`` helper to an undocumented 2.0
default -- exactly the rank of ``ask`` -- so a worker footprint restricting
``host_bash`` from ``allow`` to ``ask`` was silently discarded (2.0 < 2.0 is
False) and the worker executed host commands unprompted.

Three pins:

* (A) a completeness ratchet: every STRING level of every catalog grain has a
  rank, parametrized per (grain, level) so a future vocabulary addition fails
  loudly and names the token.  The boolean ``container`` grain is excluded BY
  DESIGN, and that exclusion is asserted rather than silently skipped.
* (B) the ordering regression: ``allow`` ranks strictly above ``ask`` and
  ``_min_permission`` keeps the more restrictive side.
* (C) the end-to-end receipt through the real ``check_required_categories``:
  an ``allow`` session grain capped by an ``ask`` worker footprint resolves to
  ``ask`` and is DENIED in worker context (an ``ask`` can never be answered
  there).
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

    A missing rank does not fail loudly at runtime: ``_min_permission``'s
    ``_level`` helper returns an undocumented 2.0 for it, silently tying the
    level with ``ask`` and discarding any stricter worker footprint.
    """
    assert level in GRANT_LEVEL_RANKS, (
        f"level {level!r} is a legal session value for grain {grain!r} "
        f"(RESOURCE_CATALOG) but is missing from GRANT_LEVEL_RANKS -- an "
        f"absent rank falls through to the undocumented 2.0 default in "
        f"security.security_gate._min_permission._level"
    )


def test_non_string_catalog_levels_are_booleans_only():
    """The rank ratchet exempts the boolean ``container`` grain BY DESIGN.

    Pinned rather than silently skipped: the only non-string levels in the
    catalog are ``container``'s two booleans, which are ranked by the
    ``isinstance(v, bool)`` branch of ``_level``, not by GRANT_LEVEL_RANKS.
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


def test_footprint_restricting_allow_to_ask_is_honoured():
    """A worker declaring ``ask`` against an ``allow`` session keeps ``ask``."""
    assert _min_permission("allow", "ask") == "ask"


def test_footprint_asking_more_than_the_session_never_escalates():
    """A worker declaring ``allow`` against an ``ask`` session stays ``ask``."""
    assert _min_permission("ask", "allow") == "ask"


def test_footprint_banned_wins_over_allow():
    assert _min_permission("allow", "banned") == "banned"


# ── (C) end-to-end receipt through the real gate ────────────────────────────


def test_worker_footprint_ask_on_host_bash_is_denied_end_to_end():
    """Session ``host_bash: allow`` x worker footprint ``ask`` -> denied.

    ``check_required_categories`` applies the footprint in place, so the capped
    grain must land on ``ask`` (not ``allow``), and because ``host_bash:allow``
    is above the ask tier the gate reaches its prompt branch -- which in worker
    context (``is_worker_context=True``) can never be answered and therefore
    denies instead of executing on the host unprompted.
    """
    effective = {"host_bash": "allow"}
    ok, msg = check_required_categories(
        ["host_bash:allow"],
        effective,
        "HostBashTool",
        {"command": "echo hi"},
        "run a host shell command",
        event_bus=None,
        permission_footprint={"host_bash": "ask"},
        is_worker_context=True,
    )

    assert effective["host_bash"] == "ask"
    assert ok is False
    assert "interactive approval" in msg
