"""N+1 chunk 1: the named-entry-policy vocabulary, pinned LITERALLY.

Every expected value below is a LITERAL transcription of the ruling.  Nothing
in this file is derived from :data:`security.resource_catalog.LEGACY_ENTRY_EXPANSION`
or from any migration helper: the table under test and the expectation are two
independent statements, so a change to the table cannot silently change the
expectation with it.

Pins:

V1  The vocabulary: exactly ten resources IN DISPLAY ORDER, their entries IN
    DISPLAY ORDER, and the ``ask_meaningful`` flag.  ``ask_meaningful`` is
    ``false`` for exactly ``container``, ``host_bash`` and ``ee_solver`` (the
    execution layers that cannot prompt) and ``true`` everywhere else.  Every
    entry carries a non-empty display label.
V2  The legacy expansion: one row per (resource, legacy value) -> the entry map
    that value migrates to.
V3  Never widen: every expansion names only entries of its own resource with a
    policy from ``deny`` | ``ask`` | ``allow``; a token that granted nothing is
    not turned into ``allow``; ``git: write`` does NOT grant ``git: push``.
V4  A legacy two-axis pair ``{level, policy}`` applies its policy to EVERY entry
    the level granted.  ``deny`` and ``ask`` never become ``allow``.
V5  A legacy bare ``"ask"`` is a LEVEL, not a policy: it becomes the ``ask``
    POLICY on the entries it could have meant, never ``allow``.
V6  Absent entry = deny, absent resource = deny; an unknown entry, an unknown
    resource, an unknown token and a wrong type all fail closed.
V7  ``SessionPermissions`` accepts an entry map and reads it through the SAME
    reader (``normalize_session_grant``) the store uses.
V8  Round trip: migrate -> write -> read through ``permission_store``.
"""

import json
import sys
from pathlib import Path

# Add project root so that imports work (same pattern as sibling tests).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

from security import resource_catalog as rc
from security.resource_catalog import (
    ENTRY_POLICIES,
    ENTRY_VOCAB,
    GIT_PUSH_NOT_GRANTED_REPORT,
    coerce_resource_permissions,
    normalize_session_grant,
)
from thoughtmachine import permission_store as ps
from thoughtmachine.security import SessionPermissions


# ── V1: the vocabulary, IN DISPLAY ORDER ────────────────────────────────────
# (resource, [entry, ...]) -- the ruled display order.  A reordering is a
# contract change, so this is a list, not a set.
VOCAB_ORDER = [
    ("git", ["read", "commit_on_feature_branches", "commit_all_branches", "push"]),
    ("filesystem", ["read", "write"]),
    ("container", ["use"]),
    ("network", ["use"]),
    ("host_bash", ["use"]),
    ("ee_solver", ["use"]),
    ("mcp", ["connect", "call"]),
    ("ci", ["read"]),
    ("credential", ["use"]),
    ("visual", ["view"]),
]

# The resources whose execution layer cannot prompt.
ASK_MEANINGFUL_FALSE = {"container", "host_bash", "ee_solver"}

# The ruled display order of the resource keys themselves.
RESOURCE_ORDER = [name for name, _entries in VOCAB_ORDER]

# ── V2: the legacy expansion table, literal ─────────────────────────────────
#: (resource, legacy stored value, expected entry map)
EXPANSIONS = [
    (
        "git",
        "banned",
        {
            "read": "deny",
            "commit_on_feature_branches": "deny",
            "commit_all_branches": "deny",
            "push": "deny",
        },
    ),
    ("git", "ask", {"read": "ask"}),
    ("git", "read", {"read": "allow"}),
    (
        "git",
        "write_on_feature_branch",
        {"read": "allow", "commit_on_feature_branches": "allow"},
    ),
    (
        "git",
        "write_feature_branches",
        {"read": "allow", "commit_on_feature_branches": "allow"},
    ),
    (
        "git",
        "write",
        {
            "read": "allow",
            "commit_on_feature_branches": "allow",
            "commit_all_branches": "allow",
        },
    ),
    ("filesystem", "banned", {"read": "deny", "write": "deny"}),
    ("filesystem", "ask", {"read": "ask"}),
    ("filesystem", "read", {"read": "allow"}),
    ("filesystem", "write", {"read": "allow", "write": "allow"}),
    ("container", True, {"use": "allow"}),
    ("container", False, {"use": "deny"}),
    ("network", "banned", {"use": "deny"}),
    ("network", "ask", {"use": "ask"}),
    ("network", "write", {"use": "allow"}),
    ("network", "outbound", {"use": "allow"}),
    ("mcp", "banned", {"connect": "deny", "call": "deny"}),
    ("mcp", "connect", {"connect": "allow"}),
    ("mcp", "full", {"connect": "allow", "call": "allow"}),
    ("host_bash", "banned", {"use": "deny"}),
    ("host_bash", "ask", {"use": "ask"}),
    ("host_bash", "allow", {"use": "allow"}),
    ("ci", "banned", {"read": "deny"}),
    ("ci", "read", {"read": "allow"}),
    ("credential", "banned", {"use": "deny"}),
    ("credential", "read", {"use": "deny"}),
    ("credential", "use", {"use": "allow"}),
    ("visual", "banned", {"view": "deny"}),
    ("visual", "ask", {"view": "ask"}),
    ("visual", "view", {"view": "allow"}),
]

# ── V4: a legacy two-axis pair applies its policy to EVERY granted entry ─────
#: (resource, level, policy, expected entry map)
PAIRS = [
    (
        "git",
        "write",
        "ask",
        {
            "read": "ask",
            "commit_on_feature_branches": "ask",
            "commit_all_branches": "ask",
        },
    ),
    (
        "git",
        "write",
        "deny",
        {
            "read": "deny",
            "commit_on_feature_branches": "deny",
            "commit_all_branches": "deny",
        },
    ),
    (
        "git",
        "write",
        "allow",
        {
            "read": "allow",
            "commit_on_feature_branches": "allow",
            "commit_all_branches": "allow",
        },
    ),
    ("git", "read", "deny", {"read": "deny"}),
    ("git", "read", "ask", {"read": "ask"}),
    ("filesystem", "write", "ask", {"read": "ask", "write": "ask"}),
    ("filesystem", "write", "deny", {"read": "deny", "write": "deny"}),
    ("network", "write", "ask", {"use": "ask"}),
    ("network", "outbound", "deny", {"use": "deny"}),
    ("mcp", "full", "deny", {"connect": "deny", "call": "deny"}),
    ("mcp", "connect", "ask", {"connect": "ask"}),
    ("host_bash", "allow", "ask", {"use": "ask"}),
    ("visual", "view", "deny", {"view": "deny"}),
    ("ci", "read", "ask", {"read": "ask"}),
    ("credential", "use", "ask", {"use": "ask"}),
]

# ── V1 pins ─────────────────────────────────────────────────────────────────


def test_v1_resource_keys_and_display_order():
    assert list(ENTRY_VOCAB) == RESOURCE_ORDER
    assert len(ENTRY_VOCAB) == 10


@pytest.mark.parametrize("resource,entries", VOCAB_ORDER)
def test_v1_entries_and_display_order(resource, entries):
    assert list(ENTRY_VOCAB[resource]) == entries


def test_v1_ask_meaningful_flag():
    for resource, entries in ENTRY_VOCAB.items():
        for entry, meta in entries.items():
            expected = resource not in ASK_MEANINGFUL_FALSE
            assert meta["ask_meaningful"] is expected, f"{resource}:{entry}"


def test_v1_every_entry_has_a_display_label():
    for resource, entries in ENTRY_VOCAB.items():
        for entry, meta in entries.items():
            assert set(meta) == {"label", "ask_meaningful"}, f"{resource}:{entry}"
            assert isinstance(meta["label"], str)
            assert meta["label"].strip(), f"{resource}:{entry} has an empty label"


def test_v1_policies():
    assert ENTRY_POLICIES == ("deny", "ask", "allow")


# ── V2 pins ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("resource,legacy,expected", EXPANSIONS)
def test_v2_legacy_value_expands_to_the_literal_entry_map(resource, legacy, expected):
    assert normalize_session_grant(resource, legacy) == expected


@pytest.mark.parametrize("resource,legacy,expected", EXPANSIONS)
def test_v2_expansion_is_idempotent(resource, legacy, expected):
    """Reading an already-migrated entry map must not move it again."""
    assert normalize_session_grant(resource, expected) == expected


# ── V3: never widen ────────────────────────────────────────────────────────


@pytest.mark.parametrize("resource,legacy,expected", EXPANSIONS)
def test_v3_expansion_names_only_own_entries_and_valid_policies(
    resource, legacy, expected
):
    assert set(expected) <= set(ENTRY_VOCAB[resource])
    assert set(expected.values()) <= set(ENTRY_POLICIES)


def test_v3_git_write_does_not_grant_push():
    expanded = normalize_session_grant("git", "write")
    assert "push" not in expanded
    assert expanded["commit_all_branches"] == "allow"
    # No legacy git value at all PERMITS push (a deny token may name it: an
    # explicit deny is not a grant).
    for legacy in ("read", "ask", "banned", "write_on_feature_branch",
                   "write_feature_branches", "write"):
        assert normalize_session_grant("git", legacy).get("push") != "allow"


def test_v3_report_line_is_verbatim():
    assert GIT_PUSH_NOT_GRANTED_REPORT == (
        "git: push not granted \u2014 legacy git:write did not imply it"
    )


def test_v3_legacy_deny_never_becomes_allow():
    for resource, legacy, expected in EXPANSIONS:
        if legacy in ("banned", False):
            assert set(expected.values()) == {"deny"}, (resource, legacy)
    # The retired credential:read level folds onto a deny, never onto use.
    assert normalize_session_grant("credential", "read") == {"use": "deny"}


def test_v3_network_has_no_outbound_entry():
    """``outbound`` was a legacy VALUE, not an entry: network has one entry."""
    assert list(ENTRY_VOCAB["network"]) == ["use"]
    assert normalize_session_grant("network", "outbound") == {"use": "allow"}


# ── V4: pairs ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("resource,level,policy,expected", PAIRS)
def test_v4_pair_applies_its_policy_to_every_granted_entry(
    resource, level, policy, expected
):
    assert normalize_session_grant(
        resource, {"level": level, "policy": policy}
    ) == expected


@pytest.mark.parametrize("resource,level,policy,expected", PAIRS)
def test_v4_pair_never_widens_to_allow(resource, level, policy, expected):
    if policy != "allow":
        assert "allow" not in set(expected.values()), (resource, level, policy)


def test_v4_pair_level_without_policy_is_the_level():
    assert normalize_session_grant("git", {"level": "read"}) == {"read": "allow"}


def test_v4_pair_with_unknown_level_fails_closed():
    assert normalize_session_grant(
        "git", {"level": "wrtie", "policy": "allow"}
    ) == {
        "read": "deny",
        "commit_on_feature_branches": "deny",
        "commit_all_branches": "deny",
        "push": "deny",
    }


def test_v4_pair_with_unknown_policy_fails_closed():
    assert normalize_session_grant("git", {"level": "write", "policy": "yes"}) == {
        "read": "deny",
        "commit_on_feature_branches": "deny",
        "commit_all_branches": "deny",
        "push": "deny",
    }


# ── V5: the legacy bare "ask" ───────────────────────────────────────────────


@pytest.mark.parametrize(
    "resource,expected",
    [
        ("git", {"read": "ask"}),
        ("filesystem", {"read": "ask"}),
        ("network", {"use": "ask"}),
        ("host_bash", {"use": "ask"}),
        ("visual", {"view": "ask"}),
    ],
)
def test_v5_bare_ask_becomes_the_ask_policy(resource, expected):
    assert normalize_session_grant(resource, "ask") == expected
    assert "allow" not in set(expected.values())


# ── V6: absent = deny, everything unknown fails closed ──────────────────────


def test_v6_absent_entry_is_deny():
    granted = normalize_session_grant("git", {"read": "allow"})
    assert granted == {"read": "allow"}
    assert "push" not in granted  # absent entry -> deny
    assert "commit_all_branches" not in granted


def test_v6_absent_resource_is_deny_and_grants_nothing():
    assert normalize_session_grant("tty", "read") == {}
    assert normalize_session_grant(None, "read") == {}
    assert normalize_session_grant("git", {}) == {}


def test_v6_empty_ee_solver_row_fails_closed():
    """``ee_solver`` has NO legacy spelling: any old string denies."""
    assert normalize_session_grant("ee_solver", "use") == {"use": "deny"}
    assert normalize_session_grant("ee_solver", "allow") == {"use": "deny"}


def test_v6_unknown_entry_is_dropped_per_entry():
    # The valid entry stored beside the unknown one survives.
    assert normalize_session_grant(
        "git", {"read": "allow", "force_push": "allow"}
    ) == {"read": "allow"}
    # An unknown entry alone grants nothing (absent = deny).
    assert normalize_session_grant("git", {"force_push": "allow"}) == {}


def test_v6_unknown_policy_becomes_deny_for_that_entry():
    assert normalize_session_grant("git", {"read": "allowed"}) == {"read": "deny"}


@pytest.mark.parametrize("value", ["wrtie", "yes", 5, 1, 0, None, ["read"]])
def test_v6_unreadable_value_denies_every_entry(value):
    assert normalize_session_grant("filesystem", value) == {
        "read": "deny",
        "write": "deny",
    }


@pytest.mark.parametrize("value", [1, 0, "true", "yes", None])
def test_v6_container_bool_is_only_a_bool(value):
    assert normalize_session_grant("container", value) == {"use": "deny"}


def test_v6_coerce_keeps_keys_and_drops_unknown_resources():
    clean = coerce_resource_permissions(
        {"git": "write", "tty": "read", "container": True}
    )
    assert clean == {
        "git": {
            "read": "allow",
            "commit_on_feature_branches": "allow",
            "commit_all_branches": "allow",
        },
        "container": {"use": "allow"},
    }


# ── V7: the SessionPermissions model ────────────────────────────────────────


def test_v7_model_accepts_an_entry_map():
    perms = SessionPermissions(git={"read": "allow", "push": "ask"})
    assert perms.git == {"read": "allow", "push": "ask"}
    assert perms.model_dump()["git"] == {"read": "allow", "push": "ask"}


def test_v7_model_reads_the_entry_map_through_the_store_reader():
    for value in (
        {"read": "allow", "force_push": "allow"},
        {"read": "allowed"},
        {"force_push": "allow"},
    ):
        assert SessionPermissions(git=value).git == normalize_session_grant(
            "git", value
        )


def test_v7_model_container_grants_become_entry_maps():
    assert SessionPermissions(container=True).container == {"use": "allow"}
    assert SessionPermissions(container=False).container == {"use": "deny"}
    assert SessionPermissions(container={"use": "ask"}).container == {"use": "ask"}


@pytest.mark.parametrize(
    "resource,value",
    [
        ("network", {"use": "allow"}),
        ("filesystem", {"read": "allow", "write": "ask"}),
        ("mcp", {"connect": "allow", "call": "deny"}),
        ("host_bash", {"use": "allow"}),
        ("ci", {"read": "attend"}),
        ("credential", {"use": "allow"}),
        ("visual", {"view": "ask"}),
    ],
)
def test_v7_every_field_accepts_an_entry_map(resource, value):
    perms = SessionPermissions(**{resource: value})
    assert getattr(perms, resource) == normalize_session_grant(resource, value)


# ── V8: round trip through the store ────────────────────────────────────────

LEGACY_GRANTS = {
    "git": "write",
    "filesystem": "write",
    "container": True,
    "network": "outbound",
    "mcp": "full",
    "host_bash": "ask",
    "ci": "read",
    "credential": "use",
    "visual": "ask",
}

EXPECTED_ON_DISK = {
    "git": {
        "read": "allow",
        "commit_on_feature_branches": "allow",
        "commit_all_branches": "allow",
    },
    "filesystem": {"read": "allow", "write": "allow"},
    "container": {"use": "allow"},
    "network": {"use": "allow"},
    "mcp": {"connect": "allow", "call": "allow"},
    "host_bash": {"use": "ask"},
    "ci": {"read": "allow"},
    "credential": {"use": "allow"},
    "visual": {"view": "ask"},
}


def test_v8_legacy_grants_migrate_write_and_read_back_as_entry_maps(tmp_path):
    ps.write_session_permissions(tmp_path, "ws", "sid", LEGACY_GRANTS)

    once = ps.read_session_permissions(tmp_path, "ws", "sid")
    assert once == EXPECTED_ON_DISK
    assert "push" not in once["git"]

    # The DISK itself holds entry maps (migrated on write), not legacy tokens.
    on_disk = json.loads(ps.session_grants_path(tmp_path, "ws", "sid").read_text())
    assert on_disk == EXPECTED_ON_DISK

    # A second write of the migrated shape is a no-op: migrate -> write -> read
    # is a fixed point.
    ps.write_session_permissions(tmp_path, "ws", "sid", once)
    assert ps.read_session_permissions(tmp_path, "ws", "sid") == EXPECTED_ON_DISK


def test_v8_legacy_sidecar_on_disk_is_migrated_on_read(tmp_path):
    """A sidecar still carrying legacy scalars reads as the entry maps."""
    path = ps.session_grants_path(tmp_path, "ws", "sid")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(LEGACY_GRANTS), encoding="utf-8")

    assert ps.read_session_permissions(tmp_path, "ws", "sid") == EXPECTED_ON_DISK
