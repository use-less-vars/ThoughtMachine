"""An uninterpretable workspace ceiling REFUSES -- it never degrades.

``apply_workspace_ceiling`` used to DROP a ceiling keyed on an unrecognised
resource with a WARNING ("fail-open: no ceiling applied"), so a ceiling
written against a renamed / legacy / hand-edited grain silently left the
session's own value standing, unclamped.  A ceiling is a security control: a
control that cannot do its job must deny, never quietly turn into a weaker
control.

Policy pinned here:

* (A) an unrecognised ceiling RESOURCE key denies EVERY grain of the
  effective set -- ``banned`` on each level-string axis and ``False`` on the
  boolean ``container`` axis.  It is a refusal: not a pass-through, and not
  an exception.
* (B) a ceiling with only recognised keys behaves exactly as before: the
  ceiling is BINARY, so a denying key drops its grain whole (``banned`` /
  ``False``) and a permitting key leaves the session value standing.
* (C) the refusal is OBSERVABLE at ERROR, naming the offending key.
* (D) every recognised ceiling key (``_WORKSPACE_CEILING_KEYS``) still
  affects only its own grain, so a future rename of a legitimate key trips
  (A)/(D) loudly instead of silently widening permissions.

Precedent for (A): ``_DISK_FAIL_CLOSED_SESSION`` (agent/core/tool_executor.py)
-- an unreadable source yields a deny-everything floor, never an open one.
"""

from __future__ import annotations

import logging

import pytest

from security.resource_catalog import RESOURCE_CATALOG
from security.security_gate import (
    _WORKSPACE_CEILING_KEYS,
    _WORKSPACE_RESOURCE_MAP,
    apply_workspace_ceiling,
)

#: A ceiling resource name that is neither a catalog resource nor a legacy
#: workspace grain (no alias exists for it, so it can never be resolved).
_UNKNOWN_RESOURCE = "not_a_grain"

#: A fully-granted session profile over every catalog grain.
_FULL_SESSION = {
    "git": "write",
    "filesystem": "write",
    "container": True,
    "network": "outbound",
    "mcp": "full",
    "host_bash": "allow",
    "ci": "read",
    "credential": "use",
    "visual": "view",
    "ee_solver": "use",
}


def _deny(grain: str):
    """The deny spelling of *grain*'s axis."""
    return False if grain == "container" else "banned"


def _all_denied() -> dict:
    return {grain: _deny(grain) for grain in _FULL_SESSION}


def test_fixture_covers_every_catalog_grain():
    """Guard: the session fixture must exercise all ten catalog grains."""
    assert set(_FULL_SESSION) == set(RESOURCE_CATALOG)
    # Old pin: len(_FULL_SESSION) == 9 -> ee_solver is a canonical catalog
    # resource of its own right, so the fixture carries its grant too.
    assert len(_FULL_SESSION) == 10


# ── (A) unknown ceiling RESOURCE -> deny every grain ────────────────────────

@pytest.mark.parametrize("grain", sorted(RESOURCE_CATALOG))
def test_unknown_ceiling_resource_denies_every_catalog_grain(grain):
    """A ceiling that cannot be evaluated denies EVERY grain, per axis."""
    result = apply_workspace_ceiling({_UNKNOWN_RESOURCE: "banned"}, dict(_FULL_SESSION))
    assert grain in result, f"{grain} vanished from the effective set"
    assert result[grain] == _deny(grain)
    assert result == _all_denied()


@pytest.mark.parametrize(
    "ceiling",
    [
        pytest.param({_UNKNOWN_RESOURCE: "read"}, id="unknown-only"),
        pytest.param(
            {"git": "read", _UNKNOWN_RESOURCE: False}, id="known-then-unknown"
        ),
        pytest.param(
            {_UNKNOWN_RESOURCE: "read", "git": "read"}, id="unknown-then-known"
        ),
        pytest.param(
            {"git": "read", "container": True, _UNKNOWN_RESOURCE: "write"},
            id="permissive-known-plus-unknown",
        ),
    ],
)
def test_unknown_key_denies_whole_set_in_any_position(ceiling):
    """The refusal does not depend on where the unknown key sits, and a
    permissive known ceiling alongside it never rescues a grain."""
    result = apply_workspace_ceiling(ceiling, dict(_FULL_SESSION))
    assert result == _all_denied()
    assert result != dict(_FULL_SESSION)


def test_unknown_key_refusal_is_not_an_exception_and_not_a_widening():
    """The refusal is a returned value; it never raises and never widens."""
    result = apply_workspace_ceiling({"brand_new_grain": "full"}, dict(_FULL_SESSION))
    assert isinstance(result, dict)
    for grain, value in result.items():
        assert value == _deny(grain), (grain, value)


# ── (B) no-regression: recognised ceilings cap exactly as before ────────────

@pytest.mark.parametrize(
    ("ceiling", "session", "expected"),
    [
        ({"git": "read"}, {"git": "write"}, {"git": "banned"}),
        ({"git": "write"}, {"git": "write"}, {"git": "write"}),
        ({"container": False}, {"container": True}, {"container": False}),
        (
            {"filesystem": "read", "container": True},
            {"filesystem": "write", "container": False},
            {"filesystem": "banned", "container": False},
        ),
    ],
)
def test_known_ceilings_still_cap_as_before(ceiling, session, expected):
    """The no-regression pin: recognised ceilings are untouched by (A).

    A denying ceiling drops its grain whole; a permitting ceiling (``write``)
    leaves the session value standing.
    """
    original = dict(session)
    assert apply_workspace_ceiling(ceiling, dict(session)) == expected
    assert session == original, "apply_workspace_ceiling must not mutate input"


def test_no_ceiling_still_passes_session_through():
    assert apply_workspace_ceiling({}, dict(_FULL_SESSION)) == _FULL_SESSION


# ── (C) the refusal is observable at ERROR ─────────────────────────────────

def test_unknown_ceiling_resource_logs_error_naming_the_key(caplog):
    with caplog.at_level(logging.ERROR):
        apply_workspace_ceiling({_UNKNOWN_RESOURCE: "banned"}, dict(_FULL_SESSION))
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert errors, [r.message for r in caplog.records]
    assert any(
        _UNKNOWN_RESOURCE in r.getMessage() for r in errors
    ), [r.getMessage() for r in errors]


# ── (D) every recognised key stays out of the unknown-resource branch ──────

@pytest.mark.parametrize("resource", sorted(_WORKSPACE_CEILING_KEYS))
def test_recognised_ceiling_keys_never_trip_the_unknown_branch(resource, caplog):
    """Each legitimate ceiling key may cap ITS OWN grain only.

    A future rename of a legitimate key drops it out of
    ``_WORKSPACE_CEILING_KEYS``, so this parametrisation fails loudly instead
    of the ceiling silently widening permissions.
    """
    ceiling_value = False if resource == "container" else "banned"
    target = _WORKSPACE_RESOURCE_MAP.get(resource, resource)
    with caplog.at_level(logging.ERROR):
        result = apply_workspace_ceiling({resource: ceiling_value}, dict(_FULL_SESSION))
    for grain, value in _FULL_SESSION.items():
        if grain == target:
            continue
        assert result[grain] == value, (resource, grain, result[grain])
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR], [
        r.getMessage() for r in caplog.records
    ]
