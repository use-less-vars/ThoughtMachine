"""Slice N+1 / chunk 2e -- the EFFECTIVE permission profile is ENTRY-MAP NATIVE.

Every test here goes through the REAL
``security.security_gate.get_effective_permissions`` with a REAL
``SessionPermissions`` profile and a REAL ``WorkspaceCapabilities`` -- never a
hand-built effective dict -- so it pins:

* the effective dict has EXACTLY one key per resource of
  ``security.resource_catalog.ENTRY_VOCAB`` (so ``ee_solver`` is present),
  each holding that resource's COMPLETE entry map, explicit ``deny`` included;
* a legacy scalar / bool session value is read through the ONE session-grant
  reader (so ``container=False`` denies ``container:use``);
* a workspace CAPABILITY only ever REMOVES authority, one entry at a time
  (``filesystem_write`` denies ``write`` but leaves ``read`` untouched,
  ``allow_docker`` denies ``container:use``, ``git_available`` denies every
  ``git`` entry);
* an entry name the resource does not declare is DROPPED, its resource key is
  KEPT, and the undeclared name never survives as a grant.
"""

from __future__ import annotations

from security.resource_catalog import ENTRY_VOCAB
from security.security_gate import get_effective_permissions
from thoughtmachine.security import SessionPermissions
from thoughtmachine.workspace_capabilities import WorkspaceCapabilities


def _eff(session=None, caps=None):
    return get_effective_permissions(
        session if session is not None else SessionPermissions(),
        caps if caps is not None else WorkspaceCapabilities(),
    )


# ── 1. the effective dict is complete: one entry map per ENTRY_VOCAB key ─────


def test_effective_keys_are_exactly_the_entry_vocab_resources():
    effective = _eff()
    assert set(effective) == set(ENTRY_VOCAB)
    assert "ee_solver" in effective
    for resource, entries in ENTRY_VOCAB.items():
        assert isinstance(effective[resource], dict), resource
        assert set(effective[resource]) == set(entries), resource
        assert all(v in {"deny", "ask", "allow"} for v in effective[resource].values())


def test_a_default_profile_is_all_explicit_deny_not_an_absent_key():
    # The DEFAULT ``SessionPermissions`` profile stores ``git="read"`` (the
    # pydantic default), so the default effective profile ALLOWS git:read and
    # denies every other git entry -- all of it written out as literals, with
    # no absent entry anywhere: an absent entry would be deny too, so the
    # profile must not depend on absence to mean "no".
    effective = _eff()
    assert effective["ee_solver"] == {"use": "deny"}
    assert effective["container"] == {"use": "deny"}
    assert effective["git"] == {
        "read": "allow",
        "commit_on_feature_branches": "deny",
        "commit_all_branches": "deny",
        "push": "deny",
    }


# ── 2. a legacy session value is read entry-natively ─────────────────────────


def test_legacy_container_false_denies_container_use():
    effective = _eff(
        session=SessionPermissions(container=False),
        caps=WorkspaceCapabilities(allow_docker=True),
    )
    assert effective["container"]["use"] == "deny"


def test_legacy_filesystem_write_scalar_expands_to_its_entries():
    effective = _eff(
        session=SessionPermissions(filesystem="write"),
        caps=WorkspaceCapabilities(filesystem_write=True),
    )
    assert effective["filesystem"] == {"read": "allow", "write": "allow"}


def test_an_unusable_session_value_denies_every_entry_of_its_resource():
    # ``model_construct`` bypasses pydantic's literal validation on purpose: the
    # point is the READER's fail-closed behaviour, not pydantic's.  A value the
    # session-grant reader cannot use must become an explicit deny on every
    # entry of its resource, with the resource key KEPT.
    session = SessionPermissions.model_construct(filesystem="bogus", git="read")
    effective = _eff(
        session=session,
        caps=WorkspaceCapabilities(filesystem_write=True),
    )
    assert "filesystem" in effective
    assert effective["filesystem"] == {"read": "deny", "write": "deny"}


# ── 3. a capability only REMOVES authority ───────────────────────────────────


def test_allow_docker_true_does_not_revive_an_explicit_container_deny():
    effective = _eff(
        session=SessionPermissions(container={"use": "deny"}),
        caps=WorkspaceCapabilities(allow_docker=True),
    )
    assert effective["container"]["use"] == "deny"


def test_allow_docker_false_denies_container_use_despite_an_allow_grant():
    effective = _eff(
        session=SessionPermissions(container={"use": "allow"}),
        caps=WorkspaceCapabilities(allow_docker=False),
    )
    assert effective["container"]["use"] == "deny"


def test_git_available_false_denies_every_git_entry():
    effective = _eff(
        session=SessionPermissions(git={"read": "allow", "push": "allow"}),
        caps=WorkspaceCapabilities(git_available=True),
    )
    assert effective["git"]["read"] == "allow"
    assert effective["git"]["push"] == "allow"
    assert effective["git"]["commit_all_branches"] == "deny"

    denied = _eff(
        session=SessionPermissions(git={"read": "allow", "push": "allow"}),
        caps=WorkspaceCapabilities(git_available=False),
    )
    assert denied["git"] == {
        "read": "deny",
        "commit_on_feature_branches": "deny",
        "commit_all_branches": "deny",
        "push": "deny",
    }


def test_filesystem_write_false_denies_only_the_write_entry():
    effective = _eff(
        session=SessionPermissions(filesystem={"read": "allow", "write": "allow"}),
        caps=WorkspaceCapabilities(filesystem_write=False),
    )
    assert effective["filesystem"]["read"] == "allow"
    assert effective["filesystem"]["write"] == "deny"


def test_allow_network_false_denies_network_use():
    effective = _eff(
        session=SessionPermissions(network={"use": "allow"}),
        caps=WorkspaceCapabilities(allow_network=False),
    )
    assert effective["network"]["use"] == "deny"


# ── 4. an undeclared entry name grants nothing, and is not kept ──────────────


def test_unknown_entry_in_a_session_grant_is_dropped_and_its_resource_key_kept():
    session = SessionPermissions(filesystem={"read": "allow", "teleport": "allow"})
    effective = _eff(session=session, caps=WorkspaceCapabilities(filesystem_write=True))
    assert "filesystem" in effective
    assert "teleport" not in effective["filesystem"]
    assert effective["filesystem"] == {"read": "allow", "write": "deny"}
