"""The ``ee_solver`` workspace ceiling: boolean-only, with ONE legacy permit.

R0 regression: ``ee_solver`` is a resource in its own right (design \u00a71) whose
ceiling is BOOLEAN-ONLY -- it has no row in ``WORKSPACE_CEILING_VOCAB``.  An
older stored ceiling for it was written as the legacy ALLOW spelling ``"use"``
(the entry token), and every ceiling string was read through
:func:`security.permission_axis.normalize_ceiling`.  With no entry in
``WORKSPACE_CEILING_ALLOW_TOKENS`` that legacy ``"use"`` fell through to the
unknown-token branch and the workspace DENIED a grain the operator had
permitted.

What this file pins:

1. ``WORKSPACE_CEILING_ALLOW_TOKENS["ee_solver"]`` carries the legacy ``use``
   spelling, while ``WORKSPACE_CEILING_VOCAB`` keeps NO ``ee_solver`` row (the
   boolean ceiling has no level ladder);
2. ``normalize_ceiling("ee_solver", \u2026)``: ``"use"``/``True`` permit silently,
   ``False``/``"banned"`` deny silently, and EVERY other token -- ``"ask"``
   included -- still fails CLOSED with a named report line;
3. the ``apply_workspace_ceiling`` matrix for the grain: a permitting ceiling
   passes the session grant through unchanged (scalar AND entry-map), a denying
   ceiling denies it, and neither argument is mutated.
"""

from __future__ import annotations

import pytest

from security import permission_axis as pa
from security.resource_catalog import (
    WORKSPACE_CEILING_ALLOW_TOKENS,
    WORKSPACE_CEILING_VOCAB,
)
from security.security_gate import apply_workspace_ceiling

GRAIN = "ee_solver"


# ---------------------------------------------------------------------------
# 1. the tables
# ---------------------------------------------------------------------------


def test_the_legacy_use_token_is_the_grains_only_allow_spelling():
    assert WORKSPACE_CEILING_ALLOW_TOKENS[GRAIN] == ("use",)


def test_the_ceiling_has_no_level_ladder_for_the_grain():
    """Boolean-only: no vocab row, so no token can become a level BOUND."""
    assert GRAIN not in WORKSPACE_CEILING_VOCAB


def test_the_grain_is_a_canonical_catalog_resource():
    from security.resource_catalog import RESOURCE_CATALOG

    assert list(RESOURCE_CATALOG[GRAIN]) == ["banned", "use"]


# ---------------------------------------------------------------------------
# 2. normalize_ceiling -- the single binary-ceiling reader
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["use", "USE", " use ", True])
def test_honest_permits_are_silent_permits(value):
    assert pa.normalize_ceiling(GRAIN, value) == (True, None)


@pytest.mark.parametrize("value", [False, "banned", "deny", "none", "false"])
def test_honest_denials_are_silent_denials(value):
    assert pa.normalize_ceiling(GRAIN, value) == (False, None)


@pytest.mark.parametrize("value", ["ask", "read", "allow", "write", {"use": "allow"}, 1])
def test_every_other_value_fails_closed_with_a_named_report(value):
    permitted, report = pa.normalize_ceiling(GRAIN, value)
    assert permitted is False
    assert isinstance(report, str)
    assert GRAIN in report


def test_the_legacy_use_ceiling_is_not_read_as_an_unknown_token():
    """The regression itself: an older stored ``"use"`` ceiling PERMITS."""
    permitted, report = pa.normalize_ceiling(GRAIN, "use")
    assert (permitted, report) == (True, None)


# ---------------------------------------------------------------------------
# 3. apply_workspace_ceiling over the grain
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("ceiling", [True, "use"])
def test_permitting_ceiling_passes_a_scalar_grant_through_unchanged(ceiling):
    session = {GRAIN: "use"}
    workspace = {GRAIN: ceiling}
    assert apply_workspace_ceiling(workspace, session) == {GRAIN: "use"}
    assert session == {GRAIN: "use"}
    assert workspace == {GRAIN: ceiling}


@pytest.mark.parametrize("ceiling", [True, "use"])
def test_permitting_ceiling_passes_an_entry_map_grant_through_unchanged(ceiling):
    session = {GRAIN: {"use": "allow"}}
    assert apply_workspace_ceiling({GRAIN: ceiling}, session) == {
        GRAIN: {"use": "allow"}
    }


@pytest.mark.parametrize("ceiling", [False, "banned"])
def test_denying_ceiling_forces_the_deny_token(ceiling):
    assert apply_workspace_ceiling({GRAIN: ceiling}, {GRAIN: "use"}) == {
        GRAIN: "banned"
    }


@pytest.mark.parametrize("ceiling", [False, "banned", "ask"])
def test_denying_ceiling_denies_every_entry_of_an_entry_map(ceiling):
    assert apply_workspace_ceiling({GRAIN: ceiling}, {GRAIN: {"use": "allow"}}) == {
        GRAIN: {"use": "deny"}
    }
