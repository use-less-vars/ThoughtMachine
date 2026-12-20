"""Fail-closed pins for ``coerce_resource_permissions`` on KNOWN catalog keys.

The defect: for a key IN the catalog whose stored value cannot be used (the
nested two-axis form does not parse, its policy is an unknown token, it uses an
``ask`` policy on a grain whose ladder has no ``ask`` tier, or its level is not
in that grain's vocabulary), the coercion DROPPED the key.  A dropped key is
refilled from the ``SessionPermissions`` pydantic default (``filesystem``/``git``
default to ``'read'``), so a stored ``{"filesystem": {"level": "bogus"}}`` or
``{"filesystem": "bogus"}`` came back as filesystem ``'read'`` -- an unreadable
grant became MORE authority than the stored deny.

A nested ``ask`` POLICY is NOT an unusable value any more: from this slice on
prompting is the policy axis, and a main session may store
``{"level": "write", "policy": "ask"}``.  It is preserved as the two-axis pair
(the pair PROMPTS above its level, it is not unchecked authority).  Only a
grain with no ``ask`` tier on its ladder (the boolean ``container`` grain) still
refuses the policy and lands on its deny token.

The fix: a KNOWN key whose value is unusable keeps its key and is WRITTEN AS
THE GRAIN'S DENY TOKEN (``permission_axis.DENY_LEVEL`` -- ``'banned'`` -- for
string grains, ``permission_axis.DENY_LEVEL_BOOLEAN`` -- ``False`` -- for the
boolean ``container`` grain), matching the gate's own fail-closed collapse.
UNKNOWN keys stay dropped: they name no grain and have no deny token to fall
back to.

Everything here is purely functional (no vault, no app, no disk).
"""

from __future__ import annotations

import logging

import pytest

from security import permission_axis
from security.resource_catalog import coerce_resource_permissions
from thoughtmachine.security import SessionPermissions

_CATALOG_LOGGER = "security.resource_catalog"


# ---------------------------------------------------------------------------
# (a) a nested ``ask`` policy must never survive as authority
# ---------------------------------------------------------------------------


def test_nested_ask_policy_on_filesystem_survives_as_the_policy_axis_pair():
    # Prompting is the policy axis now: a main session may store an ``ask``
    # POLICY, and coercion keeps it as the pair (it prompts above its level;
    # it is never flattened into a silent ``write`` grant).
    clean = coerce_resource_permissions(
        {"filesystem": {"level": "write", "policy": "ask"}}
    )
    assert clean == {"filesystem": {"level": "write", "policy": "ask"}}
    assert clean["filesystem"] != "write"


def test_nested_ask_over_an_already_denied_level_round_trips_unchanged():
    raw = {"filesystem": {"level": "banned", "policy": "ask"}}
    clean = coerce_resource_permissions(raw)
    # The deny LEVEL still denies: an ``ask`` policy never widens a level.
    assert clean == raw
    assert permission_axis.POLICY_ASK not in str(clean["filesystem"]["level"])


def test_ask_policy_on_a_grain_without_an_ask_tier_coerces_to_the_deny_token(caplog):
    # ``ci`` has no ``ask`` tier on its ladder, so the policy names nothing the
    # gate could prompt for -- fail closed on the deny token.
    with caplog.at_level(logging.WARNING, logger=_CATALOG_LOGGER):
        clean = coerce_resource_permissions({"ci": {"level": "read", "policy": "ask"}})
    assert clean == {"ci": permission_axis.DENY_LEVEL}
    text = caplog.text
    assert "ci" in text
    assert "deny token" in text


# ---------------------------------------------------------------------------
# (b)/(c) invalid LEVELS -- nested and scalar -- land on the deny token
# ---------------------------------------------------------------------------


def test_nested_invalid_level_coerces_to_the_deny_token(caplog):
    with caplog.at_level(logging.WARNING, logger=_CATALOG_LOGGER):
        clean = coerce_resource_permissions({"filesystem": {"level": "bogus"}})
    assert clean == {"filesystem": "banned"}


def test_nested_unparseable_mapping_coerces_to_the_deny_token(caplog):
    # No 'level' at all -> ``parse_permission`` refuses; fail closed anyway.
    with caplog.at_level(logging.WARNING, logger=_CATALOG_LOGGER):
        clean = coerce_resource_permissions({"filesystem": {"policy": "deny"}})
    assert clean == {"filesystem": "banned"}


@pytest.mark.parametrize("bogus", ["bogus", "nonsense", "full", 3, None])
def test_scalar_bogus_level_coerces_to_the_deny_token(bogus, caplog):
    with caplog.at_level(logging.WARNING, logger=_CATALOG_LOGGER):
        clean = coerce_resource_permissions({"filesystem": bogus})
    assert clean == {"filesystem": "banned"}


def test_invalid_value_on_a_non_ask_grain_coerces_to_banned(caplog):
    # ``ci`` has no ``ask`` level at all: a stored ``ask`` is an invalid value.
    with caplog.at_level(logging.WARNING, logger=_CATALOG_LOGGER):
        clean = coerce_resource_permissions({"ci": "ask", "credential": "write"})
    assert clean == {"ci": "banned", "credential": "banned"}


# ---------------------------------------------------------------------------
# (d) unknown keys: still dropped, unchanged
# ---------------------------------------------------------------------------


def test_unknown_key_is_still_dropped_with_a_warning(caplog):
    with caplog.at_level(logging.WARNING, logger=_CATALOG_LOGGER):
        clean = coerce_resource_permissions(
            {"system": "read", "execution": "banned", "filesystem": "write"}
        )
    # An unknown key names no grain, so it has no deny token and no entry.
    assert clean == {"filesystem": "write"}
    assert "system" not in clean
    assert "execution" not in clean
    assert "dropping unknown session permission key" in caplog.text


# ---------------------------------------------------------------------------
# (e) valid entries: unchanged, in input order
# ---------------------------------------------------------------------------


def test_valid_entries_are_preserved_in_input_order():
    raw = {
        "git": "write_on_feature_branch",
        "filesystem": "banned",
        "container": True,
        "network": "outbound",
        "mcp": "connect",
        "host_bash": "allow",
        "ci": "read",
        "credential": "use",
        "visual": "view",
    }
    clean = coerce_resource_permissions(raw)
    assert clean == raw
    assert list(clean) == list(raw)


def test_valid_nested_deny_still_round_trips_unchanged():
    raw = {
        "git": {"level": "write", "policy": "deny"},
        "filesystem": "read",
    }
    assert coerce_resource_permissions(raw) == raw


def test_valid_nested_allow_is_still_flattened_unchanged():
    clean = coerce_resource_permissions(
        {"filesystem": {"level": "write", "policy": "allow"}}
    )
    assert clean == {"filesystem": "write"}


def test_mixed_input_keeps_order_and_only_denies_the_bad_entries():
    raw = {
        "system": "read",  # unknown -> dropped
        "git": "write",  # valid -> kept
        "filesystem": {"level": "write", "policy": "ask"},  # ask policy -> pair
        "container": "ask",  # invalid bool grain -> False
        "network": "outbound",  # valid -> kept
    }
    clean = coerce_resource_permissions(raw)
    assert clean == {
        "git": "write",
        "filesystem": {"level": "write", "policy": "ask"},
        "container": False,
        "network": "outbound",
    }
    assert list(clean) == ["git", "filesystem", "container", "network"]


# ---------------------------------------------------------------------------
# (f) the boolean ``container`` grain denies to ``False``
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bogus", ["ask", "bogus", 1, 0, None])
def test_container_invalid_value_coerces_to_the_boolean_deny_token(bogus, caplog):
    with caplog.at_level(logging.WARNING, logger=_CATALOG_LOGGER):
        clean = coerce_resource_permissions({"container": bogus})
    assert clean == {"container": permission_axis.DENY_LEVEL_BOOLEAN}
    assert clean["container"] is False


def test_container_nested_ask_policy_coerces_to_false(caplog):
    with caplog.at_level(logging.WARNING, logger=_CATALOG_LOGGER):
        clean = coerce_resource_permissions(
            {"container": {"level": True, "policy": "ask"}}
        )
    assert clean == {"container": False}
    assert clean["container"] is False


# ---------------------------------------------------------------------------
# legacy folding still runs BEFORE the validity check
# ---------------------------------------------------------------------------


def test_legacy_spelling_folding_to_a_valid_level_keeps_that_level():
    # ``credential: read`` folds onto the deny token, which IS valid here.
    assert coerce_resource_permissions({"credential": "read"}) == {
        "credential": "banned"
    }
    assert coerce_resource_permissions(
        {"credential": {"level": "read", "policy": "allow"}}
    ) == {"credential": "banned"}


# ---------------------------------------------------------------------------
# (g) END-TO-END REGRESSION PIN: the coerced map hydrated into the model
# ---------------------------------------------------------------------------


def test_regression_unparseable_nested_filesystem_grant_hydrates_as_banned_not_read():
    """The regression this fix exists for.

    Before the fix the unusable entry was DROPPED, so
    ``SessionPermissions(**coerced)`` refilled ``filesystem`` from its pydantic
    default -- ``'read'`` -- i.e. an unreadable stored grant came back with
    MORE authority than the deny it asked for.  It must come back ``banned``.
    """
    raw = {"filesystem": {"level": "banned", "policy": "bogus"}}
    coerced = coerce_resource_permissions(raw)

    perms = SessionPermissions(**coerced)
    assert perms.filesystem == "banned"
    assert perms.filesystem != SessionPermissions().filesystem  # not the default
    assert SessionPermissions().filesystem == "read"  # the default it must beat


def test_regression_scalar_bogus_filesystem_grant_hydrates_as_banned():
    perms = SessionPermissions(**coerce_resource_permissions({"filesystem": "bogus"}))
    assert perms.filesystem == "banned"


def test_regression_invalid_container_grant_hydrates_as_false():
    perms = SessionPermissions(**coerce_resource_permissions({"container": "ask"}))
    assert perms.container is False


def test_regression_unusable_git_grant_hydrates_as_banned_not_read():
    # ``git``'s pydantic default is also ``'read'``; an out-of-vocabulary level
    # is what is unusable now (an ``ask`` POLICY is a legal stored value).
    perms = SessionPermissions(
        **coerce_resource_permissions({"git": {"level": "bogus", "policy": "ask"}})
    )
    assert perms.git == "banned"
    assert SessionPermissions().git == "read"
