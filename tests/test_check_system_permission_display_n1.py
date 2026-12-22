"""CheckSystem's DISPLAY fold of an effective grant that is an ENTRY MAP.

R0 regression: the canonical profile stores a session grant as an ENTRY MAP
(``git: {"read": "allow", ...}``), and two display readers assumed the legacy
SCALAR shape:

* ``_canonical_git_level`` stringified the raw value, so ``git`` was stripped
  from the reported ``effective_permissions`` entirely (``str(dict)`` is in no
  ladder);
* the ``host_bash`` field of ``workspace_config`` echoed the raw mapping into a
  SCALAR field -- and a non-empty mapping is truthy even when its only entry is
  ``deny``.

Both folds are DISPLAY-ONLY: nothing asserted here feeds authorization.

The module is imported INSIDE each test: security-gate suites in this repo
purge/replace ``sys.modules`` entries for ``tools.workspace.check_system`` while
running, so a collection-time import can point at a stale module object.
"""

from __future__ import annotations

import pytest


def _cs():
    import tools.workspace.check_system as cs_module

    return cs_module


class TestCanonicalGitLevel:
    """``_canonical_git_level`` folds an entry map back onto the git ladder."""

    def test_entry_map_read_folds_to_read(self):
        assert _cs()._canonical_git_level({"git": {"read": "allow"}}) == "read"

    def test_entry_map_write_folds_to_write(self):
        entry_map = {
            "read": "allow",
            "commit_on_feature_branches": "allow",
            "commit_all_branches": "allow",
        }
        assert _cs()._canonical_git_level({"git": entry_map}) == "write"

    def test_entry_map_on_feature_branch_folds_to_that_level(self):
        entry_map = {"read": "allow", "commit_on_feature_branches": "allow"}
        assert _cs()._canonical_git_level({"git": entry_map}) == "write_on_feature_branch"

    def test_entry_map_of_only_denies_folds_to_banned(self):
        assert _cs()._canonical_git_level({"git": {"use": "deny"}}) == "banned"

    def test_entry_map_read_ask_folds_to_ask(self):
        assert _cs()._canonical_git_level({"git": {"read": "ask"}}) == "ask"

    def test_partial_entry_map_is_reported_as_a_readable_label(self):
        """A map no level spells is REPORTED, never dropped from the display."""
        entry_map = {"read": "allow", "commit_all_branches": "allow"}
        level = _cs()._canonical_git_level({"git": entry_map})
        assert isinstance(level, str)
        assert "read:allow" in level
        assert "{" not in level

    @pytest.mark.parametrize(
        "legacy,expected",
        [("read", "read"), ("full", "write"), ("write_feature_branches",
                                              "write_on_feature_branch"), ("banned", "banned")],
    )
    def test_legacy_scalar_levels_are_unchanged(self, legacy, expected):
        assert _cs()._canonical_git_level({"git": legacy}) == expected

    @pytest.mark.parametrize("effective", [{}, {"git": None}, {"git": False}, "nope"])
    def test_absent_or_unreadable_git_stays_none(self, effective):
        assert _cs()._canonical_git_level(effective) is None


class TestCanonicalPermissionDisplay:
    """The displayed effective dict reports the folded LEVEL, never a mapping."""

    def test_git_entry_map_is_reported_as_its_level(self):
        reported = _cs()._canonical_permission_display({"git": {"read": "allow"}})
        assert reported["git"] == "read"

    def test_git_partial_entry_map_is_reported_as_a_string(self):
        entry_map = {"read": "allow", "commit_all_branches": "allow"}
        reported = _cs()._canonical_permission_display({"git": entry_map})
        assert isinstance(reported["git"], str)
        assert "read:allow" in reported["git"]
        assert "{" not in reported["git"]

    def test_git_deny_map_is_reported_as_banned_not_dropped(self):
        reported = _cs()._canonical_permission_display({"git": {"use": "deny"}})
        assert reported["git"] == "banned"

    def test_non_git_resources_are_reported_verbatim(self):
        reported = _cs()._canonical_permission_display(
            {"filesystem": "read", "network": "deny"}
        )
        assert reported == {"filesystem": "read", "network": "deny"}


class TestHostBashGrantLabel:
    """The scalar ``host_bash`` field of ``workspace_config``."""

    @pytest.mark.parametrize(
        "value,expected",
        [
            ({"use": "allow"}, "allow"),
            ({"use": "ask"}, "ask"),
            ({"use": "deny"}, "banned"),
            ({}, "banned"),
            ("allow", "allow"),
            ("banned", "banned"),
            (None, "banned"),
        ],
    )
    def test_value_is_rendered_as_a_level_label(self, value, expected):
        assert _cs()._host_bash_grant_label(value) == expected

    @pytest.mark.parametrize("value", [123, True, ["allow"], {"bogus": "allow"}])
    def test_unreadable_grant_fails_closed_to_banned(self, value):
        assert _cs()._host_bash_grant_label(value) == "banned"
