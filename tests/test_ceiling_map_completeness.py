"""Pin the COMPLETENESS invariant of ``_WORKSPACE_RESOURCE_MAP``.

Every recognised workspace-ceiling resource must have a session-side mapping.
A resource in ``_WORKSPACE_CEILING_KEYS`` with no entry in
``_WORKSPACE_RESOURCE_MAP`` is a ceiling that silently does nothing: the
operator configures a restriction, the gate skips it and the session value
stands uncapped (the historical ``ci`` hole -- recognised resource, no
mapping, no evidence).

The set is asserted against the REAL key set rather than a hand-written list,
so adding a catalog resource without mapping it fails here instead of
degrading into a no-op ceiling.
"""

from __future__ import annotations

from security import security_gate as sg
from security.resource_catalog import GRANT_LEVEL_TIERS, RESOURCE_CATALOG
from security.security_gate import apply_workspace_ceiling


def test_every_ceiling_resource_has_a_session_mapping():
    """No recognised ceiling resource may be missing from the map."""
    missing = sorted(sg._WORKSPACE_CEILING_KEYS - set(sg._WORKSPACE_RESOURCE_MAP))
    assert missing == [], (
        f"workspace-ceiling resources with no session-side mapping: {missing}; "
        "a configured ceiling for these would be a SILENT no-op"
    )


def test_every_catalog_resource_is_mapped():
    """The map covers every canonical catalog resource (the ceiling surface is
    the catalog plus the legacy ``docker`` alias)."""
    assert set(sg._WORKSPACE_RESOURCE_MAP) >= set(RESOURCE_CATALOG)


def test_every_mapping_target_is_a_real_session_key():
    """Each mapping target must be a session-side catalog key, so a ceiling
    can never be routed onto a grain ``SessionPermissions`` does not carry."""
    targets = set(sg._WORKSPACE_RESOURCE_MAP.values())
    assert targets <= set(RESOURCE_CATALOG), sorted(targets - set(RESOURCE_CATALOG))


def test_every_string_ceiling_grain_has_a_tier_ladder():
    """Every string ceiling grain must have an entry in ``GRANT_LEVEL_TIERS``.

    The per-grain comparator (``security.permission_axis.level_satisfies``)
    reads that ladder; a grain without one denies every pair (fail-CLOSED but
    SILENT -- a ceiling that can never be satisfied is still a broken
    control).  ``container`` is the boolean grain and carries no string
    ladder by design.
    """
    targets = {sg._WORKSPACE_RESOURCE_MAP[key] for key in sg._WORKSPACE_CEILING_KEYS}
    string_ceilings = targets - {"container"}
    assert set(GRANT_LEVEL_TIERS) >= string_ceilings, sorted(
        string_ceilings - set(GRANT_LEVEL_TIERS)
    )
    assert "container" not in GRANT_LEVEL_TIERS


def test_ee_solver_ceiling_false_denies_every_entry():
    """BUG-3: ``ee_solver`` is a catalog resource, so ``_WORKSPACE_CEILING_KEYS``
    accepts it as a ceiling resource.  With no ``_WORKSPACE_RESOURCE_MAP`` entry
    the ceiling was skipped with only a WARNING and the session grant stood
    uncapped; a ``False`` ceiling now denies its entry."""
    assert apply_workspace_ceiling(
        {"ee_solver": False}, {"ee_solver": {"use": "allow"}}
    ) == {"ee_solver": {"use": "deny"}}
    assert apply_workspace_ceiling(
        {"ee_solver": False}, {"ee_solver": {"use": "ask"}}
    ) == {"ee_solver": {"use": "deny"}}


def test_ee_solver_ceiling_true_leaves_the_session_entry_policy_untouched():
    """A permitting ceiling never widens and never rewrites an entry policy."""
    assert apply_workspace_ceiling(
        {"ee_solver": True}, {"ee_solver": {"use": "allow"}}
    ) == {"ee_solver": {"use": "allow"}}
    assert apply_workspace_ceiling(
        {"ee_solver": True}, {"ee_solver": {"use": "ask"}}
    ) == {"ee_solver": {"use": "ask"}}
    assert apply_workspace_ceiling(
        {"ee_solver": True}, {"ee_solver": {"use": "deny"}}
    ) == {"ee_solver": {"use": "deny"}}


def test_ee_solver_ceiling_is_capped_not_skipped(caplog):
    """Behavioural partner: an ``ee_solver`` ceiling is applied, never SKIPPED."""
    assert apply_workspace_ceiling(
        {"ee_solver": False}, {"ee_solver": {"use": "allow"}}
    ) == {"ee_solver": {"use": "deny"}}
    assert not [
        r for r in caplog.records if "SKIPPED" in r.message
    ], [r.message for r in caplog.records]


def test_ci_ceiling_is_capped_not_skipped(caplog):
    """Behavioural partner of the structural test: a configured ``ci`` ceiling
    now CAPS the session grant (``banned`` denies an otherwise-granted read)
    and does not warn about a missing mapping."""
    assert apply_workspace_ceiling({"ci": "banned"}, {"ci": "read"}) == {"ci": "banned"}
    assert apply_workspace_ceiling({"ci": "read"}, {"ci": "read"}) == {"ci": "read"}
    assert not [
        r for r in caplog.records if "SKIPPED" in r.message
    ], [r.message for r in caplog.records]
