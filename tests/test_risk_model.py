"""
Tests for the workspace risk model (agent/config/risk_model.py).
"""

from __future__ import annotations

from agent.config.resource_catalog import catalog_resource_names
from agent.config.risk_model import compute_workspace_risk, risk_level_for_permissions
from agent.config.workspace_purpose import apply_purpose_preset


def test_risk_model_returns_expected_levels():
    """Risk scoring maps permission/feature combinations to low/medium/high."""
    all_banned = {name: "banned" for name in catalog_resource_names()}
    low = compute_workspace_risk(permissions=all_banned)
    assert low["level"] == "low"
    assert low["score"] == 0
    assert low["granted_count"] == 0

    general = compute_workspace_risk(permissions=apply_purpose_preset("general"))
    assert general["level"] == "low"
    # The binary general ceiling grants exactly git + filesystem (both
    # low-risk): +1 each, nothing for the denied (False) resources.
    assert general["score"] == 2
    assert general["granted_count"] == 2

    risky = compute_workspace_risk(
        permissions={"host_bash": "allow", "git_write": "write"},
        allow_host_resources=True,
    )
    assert risky["level"] == "high"
    assert risky["score"] >= 45

    # The single-level helper agrees with the full model.
    assert risk_level_for_permissions(
        permissions={"host_bash": "allow", "git_write": "write"},
        allow_host_resources=True,
    ) == risky["level"]
    assert risk_level_for_permissions(permissions=all_banned) == "low"


def test_risk_model_reads_git_entry_map():
    """A git ENTRY MAP is read through the canonical session-grant reader.

    The ``git`` grain is entry-scoped (``read`` / ``commit_on_feature_branches``
    / ``commit_all_branches`` / ``push``): the resource counts as granted when
    ANY entry is ``allow`` (here the branch-write pair, with ``push`` and
    ``commit_all_branches`` denied), and an all-deny entry map counts as
    nothing at all -- the same reading a retired git scalar gets.

    ``commit_on_feature_branches`` at ``allow`` IS repository-mutation
    authority, so this map also carries the +10 repo-mutation bonus:
    1 (granted) + 10 = 11.
    """
    branch_write = compute_workspace_risk(
        permissions={
            "git": {
                "read": "allow",
                "commit_on_feature_branches": "allow",
                "commit_all_branches": "deny",
                "push": "deny",
            }
        }
    )
    assert branch_write["granted_count"] == 1
    assert branch_write["score"] == 11
    assert branch_write["level"] == "low"

    all_denied = compute_workspace_risk(
        permissions={
            "git": {
                "read": "deny",
                "commit_on_feature_branches": "deny",
                "commit_all_branches": "deny",
                "push": "deny",
            }
        }
    )
    assert all_denied["granted_count"] == 0
    assert all_denied["score"] == 0
    assert all_denied["level"] == "low"


def test_risk_model_git_mutation_bonus_follows_entry_policies():
    """The +10 repo-mutation bonus follows the git ENTRY POLICIES.

    Commit authority is ``commit_on_feature_branches`` or
    ``commit_all_branches`` at ``allow``; ``push``/``read`` alone is NOT a
    repository mutation, and ``ask`` is not an authority.  The retired scalars
    score exactly as the entry map they expand to.
    """
    read_only = compute_workspace_risk(
        permissions={
            "git": {
                "read": "allow",
                "commit_on_feature_branches": "deny",
                "commit_all_branches": "deny",
                "push": "deny",
            }
        }
    )
    assert read_only["granted_count"] == 1
    assert read_only["score"] == 1

    push_only = compute_workspace_risk(
        permissions={
            "git": {
                "read": "deny",
                "commit_on_feature_branches": "deny",
                "commit_all_branches": "deny",
                "push": "allow",
            }
        }
    )
    assert push_only["granted_count"] == 1
    assert push_only["score"] == 1

    commit_all = compute_workspace_risk(
        permissions={
            "git": {
                "read": "allow",
                "commit_on_feature_branches": "deny",
                "commit_all_branches": "allow",
                "push": "deny",
            }
        }
    )
    assert commit_all["granted_count"] == 1
    assert commit_all["score"] == 11

    commit_asked = compute_workspace_risk(
        permissions={
            "git": {
                "read": "allow",
                "commit_on_feature_branches": "ask",
                "commit_all_branches": "deny",
                "push": "deny",
            }
        }
    )
    assert commit_asked["granted_count"] == 1
    assert commit_asked["score"] == 1

    # Retired scalars expand through the same reader: ``write`` grants both
    # commit entries (but NOT ``push``) and ``write_on_feature_branch`` grants
    # ``commit_on_feature_branches``; both carry the +10, ``read`` does not.
    legacy_write = compute_workspace_risk(permissions={"git": "write"})
    assert legacy_write["granted_count"] == 1
    assert legacy_write["score"] == 11

    legacy_branch = compute_workspace_risk(
        permissions={"git": "write_on_feature_branch"}
    )
    assert legacy_branch["granted_count"] == 1
    assert legacy_branch["score"] == 11

    legacy_read = compute_workspace_risk(permissions={"git": "read"})
    assert legacy_read["granted_count"] == 1
    assert legacy_read["score"] == 1
