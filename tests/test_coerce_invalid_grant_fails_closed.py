"""Fail-closed pins for ``coerce_resource_permissions`` on KNOWN catalog keys.

The defect this file guards: for a key IN the catalog whose stored value cannot
be used, the coercion DROPPED the key.  A dropped key is refilled from the
``SessionPermissions`` pydantic default (``filesystem``/``git`` default to
``'read'``), so a stored ``{"filesystem": "bogus"}`` came back as filesystem
``'read'`` -- an unreadable grant became MORE authority than the stored deny.

ENTRY-POLICY SHAPE (2d-1 rewrite): the stored shape is the entry map
``{resource: {entry: policy}}`` and every expectation below is a LITERAL of
that shape.  A stored LEGACY value (scalar level, ``{level, policy}`` pair,
container bool) is expanded through ``LEGACY_ENTRY_EXPANSION`` -- never wider
-- and a value that cannot be used keeps its key and becomes an explicit
``deny`` on every entry of the resource (an entry MAP with an ABSENT entry is
deny too: nothing is implied).  UNKNOWN keys stay dropped: they name no grain
and have no entry to deny.

Everything here is purely functional (no vault, no app, no disk).
"""

from __future__ import annotations

import logging

import pytest

from security.resource_catalog import coerce_resource_permissions
from thoughtmachine.security import SessionPermissions, evaluate_entry_policy

_CATALOG_LOGGER = "security.resource_catalog"

_FS_ALLOW = {"filesystem": {"read": "allow", "write": "allow"}}
_FS_DENY = {"filesystem": {"read": "deny", "write": "deny"}}
_CONTAINER_DENY = {"container": {"use": "deny"}}


# ---------------------------------------------------------------------------
# (a) a stored ``ask`` policy on a legacy pair
# ---------------------------------------------------------------------------


def test_nested_ask_policy_on_filesystem_survives_as_the_policy_axis_pair():
    # 2d-1 rewrite: old pin was the two-axis pair
    # ``{"level": "write", "policy": "ask"}`` round-tripping unchanged; the
    # entry-policy form applies ``ask`` to EVERY entry the level granted.
    clean = coerce_resource_permissions(
        {"filesystem": {"level": "write", "policy": "ask"}}
    )
    assert clean == {"filesystem": {"read": "ask", "write": "ask"}}
    assert clean["filesystem"]["write"] != "allow"


def test_nested_ask_over_an_already_denied_level_round_trips_unchanged():
    # 2e rewrite (BUG-1 fixed): the 2d-1 pin kept ``clean == raw`` and flagged
    # the widening as a suspected fail-open code bug.  The policy axis now
    # applies ONLY to the entries the level GRANTED, so an ``ask`` over an
    # already-denied level stays deny on every entry -- and no ``ask`` appears.
    raw = {"filesystem": {"level": "banned", "policy": "ask"}}
    clean = coerce_resource_permissions(raw)
    assert clean == _FS_DENY
    assert "ask" not in clean["filesystem"].values()


def test_bug1_ask_policy_over_a_denied_level_denies_every_entry():
    """BUG-1 (2e): the policy axis never widens a DENIED level."""
    clean = coerce_resource_permissions(
        {"filesystem": {"level": "banned", "policy": "ask"},
         "git": {"level": "banned", "policy": "ask"}}
    )
    assert clean["filesystem"] == {"read": "deny", "write": "deny"}
    assert clean["git"] == {
        "read": "deny",
        "commit_on_feature_branches": "deny",
        "commit_all_branches": "deny",
        "push": "deny",
    }


def test_bug1_ask_policy_on_a_mixed_legacy_row_asks_only_where_granted(monkeypatch):
    """BUG-1 (2e): ``ask`` lands on the GRANTED entries, deny rows stay deny."""
    import security.resource_catalog as catalog

    monkeypatch.setitem(
        catalog.LEGACY_ENTRY_EXPANSION["filesystem"],
        "write",
        {"read": "allow", "write": "deny"},
    )
    clean = coerce_resource_permissions(
        {"filesystem": {"level": "write", "policy": "ask"}}
    )
    assert clean == {"filesystem": {"read": "ask", "write": "deny"}}


def test_ask_policy_on_a_grain_without_an_ask_tier_coerces_to_the_deny_token():
    # 2d-1 rewrite: the old pin said ``ci`` had no ask TIER, so the pair
    # landed on the deny token.  In the entry model ``ci:read`` declares
    # ``ask_meaningful: true``, so the policy is a legal stored value.
    clean = coerce_resource_permissions({"ci": {"level": "read", "policy": "ask"}})
    assert clean == {"ci": {"read": "ask"}}


# ---------------------------------------------------------------------------
# (b)/(c) invalid values -- nested and scalar -- deny EVERY entry
# ---------------------------------------------------------------------------


def test_nested_invalid_level_coerces_to_the_deny_token(caplog):
    # 2d-1 rewrite: old pin was ``{"filesystem": "banned"}`` (the deny token);
    # the entry-policy deny is an explicit ``deny`` on every entry.
    with caplog.at_level(logging.WARNING, logger=_CATALOG_LOGGER):
        clean = coerce_resource_permissions({"filesystem": {"level": "bogus"}})
    assert clean == _FS_DENY
    assert "denying every entry of the resource" in caplog.text


def test_nested_unparseable_mapping_coerces_to_the_deny_token(caplog):
    # 2d-1 rewrite: old pin was ``{"filesystem": "banned"}``.  No ``level``
    # and no declared entry name -> the key survives as an EMPTY entry map,
    # and an absent entry is deny, so the gate still refuses.
    with caplog.at_level(logging.WARNING, logger=_CATALOG_LOGGER):
        clean = coerce_resource_permissions({"filesystem": {"policy": "deny"}})
    assert clean == {"filesystem": {}}
    assert "dropping unknown entry 'policy'" in caplog.text
    decision = evaluate_entry_policy(
        "filesystem", "write", clean, {"filesystem": True}, is_worker=False
    )
    assert decision.allowed is False
    assert decision.prompt is False
    assert decision.layer == "entry_policy"


@pytest.mark.parametrize("bogus", ["bogus", "nonsense", "full", 3, None])
def test_scalar_bogus_level_coerces_to_the_deny_token(bogus, caplog):
    # 2d-1 rewrite: old pin was ``{"filesystem": "banned"}``.
    with caplog.at_level(logging.WARNING, logger=_CATALOG_LOGGER):
        clean = coerce_resource_permissions({"filesystem": bogus})
    assert clean == _FS_DENY


def test_invalid_value_on_a_non_ask_grain_coerces_to_banned(caplog):
    # 2d-1 rewrite: old pin was ``{"ci": "banned", "credential": "banned"}``;
    # both grains declare ONE entry (``ci:read``, ``credential:use``), each
    # written as ``deny``.
    with caplog.at_level(logging.WARNING, logger=_CATALOG_LOGGER):
        clean = coerce_resource_permissions({"ci": "ask", "credential": "write"})
    assert clean == {"ci": {"read": "deny"}, "credential": {"use": "deny"}}


# ---------------------------------------------------------------------------
# (d) unknown keys: still dropped, unchanged
# ---------------------------------------------------------------------------


def test_unknown_key_is_still_dropped_with_a_warning(caplog):
    with caplog.at_level(logging.WARNING, logger=_CATALOG_LOGGER):
        clean = coerce_resource_permissions(
            {"system": "read", "execution": "banned", "filesystem": "write"}
        )
    # An unknown key names no grain, so it has no deny token and no entry.
    # 2d-1 rewrite: the surviving ``filesystem: "write"`` is the entry map
    # ``{"read": "allow", "write": "allow"}``.
    assert clean == _FS_ALLOW
    assert "system" not in clean
    assert "execution" not in clean
    assert "dropping unknown session permission key" in caplog.text


# ---------------------------------------------------------------------------
# (e) valid entries: expanded to the entry map, in input order
# ---------------------------------------------------------------------------


def test_valid_entries_are_preserved_in_input_order():
    # 2d-1 rewrite: every value is now the entry-policy literal of its legacy
    # spelling, in the input order.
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
    assert clean == {
        "git": {"read": "allow", "commit_on_feature_branches": "allow"},
        "filesystem": {"read": "deny", "write": "deny"},
        "container": {"use": "allow"},
        "network": {"use": "allow"},
        "mcp": {"connect": "allow"},
        "host_bash": {"use": "allow"},
        "ci": {"read": "allow"},
        "credential": {"use": "allow"},
        "visual": {"view": "allow"},
    }
    assert list(clean) == list(raw)


def test_valid_nested_deny_still_round_trips_unchanged():
    # 2d-1 rewrite: old pin round-tripped the ``{level, policy}`` pair; the
    # pair is expanded to the entries that level granted, under ``deny``.
    raw = {
        "git": {"level": "write", "policy": "deny"},
        "filesystem": "read",
    }
    assert coerce_resource_permissions(raw) == {
        "git": {
            "read": "deny",
            "commit_on_feature_branches": "deny",
            "commit_all_branches": "deny",
        },
        "filesystem": {"read": "allow"},
    }


def test_valid_nested_allow_is_still_flattened_unchanged():
    # 2d-1 rewrite: old pin was the flattened scalar ``{"filesystem": "write"}``.
    clean = coerce_resource_permissions(
        {"filesystem": {"level": "write", "policy": "allow"}}
    )
    assert clean == _FS_ALLOW


def test_mixed_input_keeps_order_and_only_denies_the_bad_entries():
    raw = {
        "system": "read",  # unknown -> dropped
        "git": "write",  # valid -> kept
        "filesystem": {"level": "write", "policy": "ask"},  # ask -> every entry
        "container": "ask",  # invalid -> deny the one entry
        "network": "outbound",  # valid -> kept
    }
    clean = coerce_resource_permissions(raw)
    assert clean == {
        "git": {
            "read": "allow",
            "commit_on_feature_branches": "allow",
            "commit_all_branches": "allow",
        },
        "filesystem": {"read": "ask", "write": "ask"},
        "container": {"use": "deny"},
        "network": {"use": "allow"},
    }
    assert list(clean) == ["git", "filesystem", "container", "network"]


# ---------------------------------------------------------------------------
# (f) the ``container`` grain denies its one entry
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bogus", ["ask", "bogus", 1, 0, None])
def test_container_invalid_value_coerces_to_the_boolean_deny_token(bogus, caplog):
    # 2d-1 rewrite: old pin was the boolean deny token ``{"container": False}``;
    # the deny is now the explicit ``deny`` on ``container:use``.
    with caplog.at_level(logging.WARNING, logger=_CATALOG_LOGGER):
        clean = coerce_resource_permissions({"container": bogus})
    assert clean == _CONTAINER_DENY


def test_container_nested_ask_policy_coerces_to_false(caplog):
    # 2d-1 rewrite: old pin was ``{"container": False}``.  Design §10.4 rules
    # that ``ask`` stays STORABLE on every entry, and the GATE refuses it where
    # ``ask_meaningful`` is false -- so the fail-closed half of the pin now
    # lives on the decision, not on the stored value.
    with caplog.at_level(logging.WARNING, logger=_CATALOG_LOGGER):
        clean = coerce_resource_permissions(
            {"container": {"level": True, "policy": "ask"}}
        )
    assert clean == {"container": {"use": "ask"}}
    decision = evaluate_entry_policy(
        "container", "use", clean, {"container": True}, is_worker=False
    )
    assert decision.allowed is False
    assert decision.prompt is False
    assert decision.layer == "entry_policy"


# ---------------------------------------------------------------------------
# legacy folding still runs BEFORE the validity check
# ---------------------------------------------------------------------------


def test_legacy_spelling_folding_to_a_valid_level_keeps_that_level():
    # ``credential: read`` is a legacy level folded onto ``use``; the retired
    # credential level denies its one entry.  2d-1 rewrite: old pin was
    # ``{"credential": "banned"}``.
    assert coerce_resource_permissions({"credential": "read"}) == {
        "credential": {"use": "deny"}
    }
    assert coerce_resource_permissions(
        {"credential": {"level": "read", "policy": "allow"}}
    ) == {"credential": {"use": "deny"}}


# ---------------------------------------------------------------------------
# (g) END-TO-END REGRESSION PIN: the coerced map hydrated into the model
# ---------------------------------------------------------------------------


def test_regression_unparseable_nested_filesystem_grant_hydrates_as_banned_not_read():
    """The regression this fix exists for.

    Before the fix the unusable entry was DROPPED, so
    ``SessionPermissions(**coerced)`` refilled ``filesystem`` from its pydantic
    default -- ``'read'`` -- i.e. an unreadable stored grant came back with
    MORE authority than the deny it asked for.  It must come back as the
    explicit deny on every entry (2d-1 rewrite: old pin was ``'banned'``).
    """
    raw = {"filesystem": {"level": "banned", "policy": "bogus"}}
    coerced = coerce_resource_permissions(raw)

    perms = SessionPermissions(**coerced)
    assert perms.filesystem == {"read": "deny", "write": "deny"}
    assert perms.filesystem != SessionPermissions().filesystem  # not the default
    assert SessionPermissions().filesystem == "read"  # the default it must beat


def test_regression_scalar_bogus_filesystem_grant_hydrates_as_banned():
    perms = SessionPermissions(**coerce_resource_permissions({"filesystem": "bogus"}))
    assert perms.filesystem == {"read": "deny", "write": "deny"}


def test_regression_invalid_container_grant_hydrates_as_false():
    # 2d-1 rewrite: old pin was ``perms.container is False``.
    perms = SessionPermissions(**coerce_resource_permissions({"container": "ask"}))
    assert perms.container == {"use": "deny"}


def test_regression_unusable_git_grant_hydrates_as_banned_not_read():
    # ``git``'s pydantic default is also ``'read'``; an out-of-vocabulary level
    # is unusable, so every git entry is denied -- never refilled with 'read'.
    perms = SessionPermissions(
        **coerce_resource_permissions({"git": {"level": "bogus", "policy": "ask"}})
    )
    assert perms.git == {
        "read": "deny",
        "commit_on_feature_branches": "deny",
        "commit_all_branches": "deny",
        "push": "deny",
    }
    assert SessionPermissions().git == "read"
