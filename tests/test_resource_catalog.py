"""
Hermetic unit tests for the canonical resource permission catalog
(security/resource_catalog.py).

The catalog is the single source of truth for the resource keys a session
permission grant may carry.  ``coerce_resource_permissions`` is applied by
``thoughtmachine/permission_store`` on every session-grant write and read;
these tests pin the catalog contents and the coercion rules (unknown-key
dropping, invalid-value denial written as an explicit ``deny`` on every entry
of the resource, the container bool-only rule, and warning logging).

Since the entry-policy model the coercion RETURNS an entry map
``{resource: {entry: policy}}`` per catalog key: the legacy scalar spellings
used as INPUT below are migrated on input and never widen.
"""

import logging
import sys
from pathlib import Path

# Add project root so that imports work (same pattern as sibling tests).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402  (import order forced by the sys.path shim)

from security.resource_catalog import (  # noqa: E402
    RESOURCE_CATALOG,
    canonical_resource_keys,
    coerce_resource_permissions,
)


# ---------------------------------------------------------------------------
# Catalog contents
# ---------------------------------------------------------------------------


def test_canonical_resource_keys_match_catalog():
    assert canonical_resource_keys == set(RESOURCE_CATALOG)
    assert canonical_resource_keys == {
        "git", "filesystem", "container", "network", "mcp", "host_bash",
        "ci", "credential", "visual", "ee_solver",
    }


def test_catalog_expected_shape():
    assert RESOURCE_CATALOG["git"] == [
        "banned", "ask", "read", "write", "write_on_feature_branch",
    ]
    assert RESOURCE_CATALOG["filesystem"] == ["banned", "ask", "read", "write"]
    assert RESOURCE_CATALOG["container"] == [True, False]
    assert RESOURCE_CATALOG["network"] == ["banned", "ask", "write", "outbound"]
    assert RESOURCE_CATALOG["mcp"] == ["banned", "connect", "full"]
    assert RESOURCE_CATALOG["host_bash"] == ["banned", "ask", "allow"]
    assert RESOURCE_CATALOG["ci"] == ["banned", "read"]
    # ``read`` (list credential NAMES) was a dead level -- no tool gated on it,
    # so it was removed from the catalog and folded to ``banned`` on load.
    assert RESOURCE_CATALOG["credential"] == ["banned", "use"]
    assert RESOURCE_CATALOG["visual"] == ["banned", "ask", "view"]


# ---------------------------------------------------------------------------
# Coercion: unknown keys / invalid values
# ---------------------------------------------------------------------------


def test_coerce_drops_unknown_key_and_logs_warning(caplog):
    # network/mcp are now valid session-grant keys; system is not in the catalog.
    raw = {"system": "read", "filesystem": "read"}
    with caplog.at_level(logging.WARNING, logger="security.resource_catalog"):
        clean = coerce_resource_permissions(raw)
    assert clean == {"filesystem": {"read": "allow"}}
    assert any("system" in record.message for record in caplog.records)


def test_coerce_logs_one_warning_per_unknown_key(caplog):
    raw = {"system": "read", "execution": "banned", "git": "read"}
    with caplog.at_level(logging.WARNING, logger="security.resource_catalog"):
        clean = coerce_resource_permissions(raw)
    assert clean == {"git": {"read": "allow"}}
    messages = [record.message for record in caplog.records]
    assert sum("system" in m for m in messages) == 1
    assert sum("execution" in m for m in messages) == 1


def test_coerce_invalid_level_lands_on_the_deny_token(caplog):
    """An unusable stored grant must deny, never be dropped: a dropped key is
    refilled from the SessionPermissions default ('read' for filesystem/git),
    which is WIDER than what the stored deny asked for."""
    raw = {"filesystem": "full", "git": "read"}
    with caplog.at_level(logging.WARNING, logger="security.resource_catalog"):
        clean = coerce_resource_permissions(raw)
    assert clean == {
        "filesystem": {"read": "deny", "write": "deny"},
        "git": {"read": "allow"},
    }
    assert any("full" in record.message for record in caplog.records)
    assert any("denying every entry" in record.message for record in caplog.records)


# ---------------------------------------------------------------------------
# Coercion: container boolean-only rule
# ---------------------------------------------------------------------------


def test_coerce_container_accepts_only_real_bools():
    """Only the two real booleans are accepted; every other value is written
    as an explicit ``deny`` on the container's only entry rather than dropped,
    so an unusable stored grant denies instead of reverting to a model
    default."""
    assert coerce_resource_permissions({"container": True}) == {
        "container": {"use": "allow"}
    }
    assert coerce_resource_permissions({"container": False}) == {
        "container": {"use": "deny"}
    }
    # Non-bool ints are invalid (False == 0 / True == 1 membership pitfall);
    # invalid => an explicit deny on the entry, not an absent key.
    assert coerce_resource_permissions({"container": 1}) == {
        "container": {"use": "deny"}
    }
    assert coerce_resource_permissions({"container": 0}) == {
        "container": {"use": "deny"}
    }
    assert coerce_resource_permissions({"container": "ask"}) == {
        "container": {"use": "deny"}
    }


# ---------------------------------------------------------------------------
# Coercion: valid entries preserved
# ---------------------------------------------------------------------------


def test_coerce_preserves_valid_entries_in_order():
    raw = {
        "git": "write_on_feature_branch",
        "filesystem": "banned",
        "container": True,
        "network": "outbound",
        "mcp": "connect",
        "host_bash": "allow",
    }
    # Each legacy scalar expands to EXACTLY what it granted today (never
    # wider: ``push`` and ``commit_all_branches`` stay absent/deny here) and
    # the resource KEYS keep their input order.
    assert coerce_resource_permissions(raw) == {
        "git": {"read": "allow", "commit_on_feature_branches": "allow"},
        "filesystem": {"read": "deny", "write": "deny"},
        "container": {"use": "allow"},
        "network": {"use": "allow"},
        "mcp": {"connect": "allow"},
        "host_bash": {"use": "allow"},
    }


def test_coerce_empty_dict_returns_empty():
    assert coerce_resource_permissions({}) == {}
