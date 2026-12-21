"""Tests for container-record *permission* drift + schema/permission migration.

These tests cover the (proposed) v4 -> v5 record-schema evolution that records
the container's create-time permission grants on the record itself and reports
drift when those recorded grants differ from the current effective grants:

* ``models.SCHEMA_VERSION_CURRENT`` is bumped to ``5``.
* ``Record`` carries a ``permissions`` snapshot (raw create-time grants dict,
  default ``None`` == UNKNOWN: "this record predates the field").  An empty
  dict is NOT the unknown marker.  It round-trips through ``to_dict`` /
  ``from_dict`` and is a member of ``SCHEMA_FIELD_NAMES`` (so ``update_record``
  accepts it).  ``from_dict`` is lenient: absent / blank / empty-dict on disk
  all normalise to ``None`` (UNKNOWN).
* ``migration.migrate_records`` upgrades existing on-disk v4 records to v5
  (schema_version 4 -> 5, ``permissions`` left UNKNOWN == ``None``), idempotently.
* ``drift`` gains a ``CLASS_PERMISSION`` axis / ``EVENT_PERMISSION_CHANGED``
  event: the *expected* value is the record's stored ``permissions`` snapshot,
  the *actual* value is the CURRENT effective eight-grain grants resolved by
  the SSOT (``security.security_gate.resolve_container_config`` provides
  ``ContainerConfig.effective``).  The axis is quiet when the two agree on
  every grain the record actually recorded, and is compared ONLY when BOTH
  sides are known: the recorded snapshot is not ``None`` AND the current
  resolved profile is not the framework-default ("unknown") profile.
* The permission axis tolerates a recorded profile that PREDATES a grain:
  comparison is over ``set(recorded) & set(effective)``, so a grain the record
  never recorded cannot report drift (and is never read as ``banned``).  See
  the tolerant-read trio at the end of section 4.

NOTE: the charter for this feature was unavailable when these tests were
authored; the API names above (``permissions`` field, ``migration.migrate_records``,
``drift.CLASS_PERMISSION`` / ``drift.EVENT_PERMISSION_CHANGED``) are the assumed
contract.
"""

from __future__ import annotations

from contextlib import contextmanager
import os
from types import SimpleNamespace

import pytest

from agent.config.defaults import CONTAINER_NAME_LABEL, CONTAINER_TYPE_LABEL
from infra.container_manager import ContainerManager
import security.security_gate as security_gate
from security.security_gate import resolve_container_config
from thoughtmachine.security import (
    FRESH_WORKSPACE_DEFAULT_PERMISSIONS,
    SAFE_DEFAULTS,
)
from thoughtmachine.container_record import (
    LIFECYCLE_EPHEMERAL,
    LIFECYCLE_PERSISTENT,
    RECORD_LABEL_KEY,
    api,
    drift,
    migration,
    models,
    storage,
)
from thoughtmachine.container_record.hook import CREATED_BY_LABEL
from thoughtmachine.workspace_capabilities import WorkspaceCapabilities

WS = "ws-1"

#: Ten-resource effective-permission grants (``security.get_effective_permissions``
#: and ``resolve_container_config(...).effective``): every resource of the entry
#: vocabulary (``security.resource_catalog.ENTRY_VOCAB``).
_PERMISSION_KEYS = (
    "filesystem",
    "network",
    "container",
    "git",
    "mcp",
    "host_bash",
    "ci",
    "visual",
    "credential",
    "ee_solver",
)

#: Framework-default profile == "current side UNKNOWN" (what ``permissions={}``
#: resolves to).  Written as the literal COMPLETE entry map the resolver emits:
#: every entry of every resource is named, and an entry the framework default
#: does not grant is spelled out as an explicit ``deny`` (an absent entry is a
#: deny, so the two spellings mean the same thing).  filesystem/git read-only;
#: container, network, mcp, host_bash, ci, credential, visual and ee_solver
#: denied outright (network defaults to deny: outbound access is opt-in).
UNKNOWN_PERMS = {
    "filesystem": {"read": "allow", "write": "deny"},
    "network": {"use": "deny"},
    "container": {"use": "deny"},
    "git": {
        "read": "allow",
        "commit_on_feature_branches": "deny",
        "commit_all_branches": "deny",
        "push": "deny",
    },
    "mcp": {"connect": "deny", "call": "deny"},
    "host_bash": {"use": "deny"},
    "ci": {"read": "deny"},
    "visual": {"view": "deny"},
    "credential": {"use": "deny"},
    "ee_solver": {"use": "deny"},
}

#: The WIDER profile, written as the literal COMPLETE entry map a record stores
#: at create time: filesystem read+write, network/container use, git read +
#: the TWO commit entries a legacy ``write`` level expanded to (NEVER ``push``),
#: mcp connect, credential use; host_bash, ci, visual and ee_solver denied.  It
#: is a FIXED POINT of the resolver under ``permissive_caps``, so a stored
#: snapshot and a session resolving to the same grants agree grain-for-grain
#: (``host_bash`` is force-denied by the resolver, so a stored snapshot must be
#: in canonical, already-resolved form to compare byte-for-byte against
#: ``config.effective``).
STORED_PERMS = {
    "filesystem": {"read": "allow", "write": "allow"},
    "network": {"use": "allow"},
    "container": {"use": "allow"},
    "git": {
        "read": "allow",
        "commit_on_feature_branches": "allow",
        "commit_all_branches": "allow",
        "push": "deny",
    },
    "mcp": {"connect": "allow", "call": "deny"},
    "host_bash": {"use": "deny"},
    "ci": {"read": "deny"},
    "visual": {"view": "deny"},
    "credential": {"use": "allow"},
    "ee_solver": {"use": "deny"},
}

#: The same ten resources, later NARROWED (still not the all-default unknown
#: profile): filesystem write, the two git commit entries, mcp connect and
#: credential use are denied; network/container use and git read survive.
CURRENT_PERMS = {
    "filesystem": {"read": "allow", "write": "deny"},
    "network": {"use": "allow"},
    "container": {"use": "allow"},
    "git": {
        "read": "allow",
        "commit_on_feature_branches": "deny",
        "commit_all_branches": "deny",
        "push": "deny",
    },
    "mcp": {"connect": "deny", "call": "deny"},
    "host_bash": {"use": "deny"},
    "ci": {"read": "deny"},
    "visual": {"view": "deny"},
    "credential": {"use": "deny"},
    "ee_solver": {"use": "deny"},
}


# -- Fixtures -----------------------------------------------------------------


@pytest.fixture
def vault(tmp_path, monkeypatch):
    root = tmp_path / "vault"
    root.mkdir()
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(root))
    return root


@pytest.fixture
def caps():
    return WorkspaceCapabilities()


@pytest.fixture
def permissive_caps():
    """Fully-permissive caps so the resolved effective dict == the input grants."""
    return WorkspaceCapabilities(
        filesystem_write=True,
        allow_docker=True,
        allow_network=True,
        git_available=True,
    )


# -- Fakes / helpers (mirrors tests/test_container_record_drift.py) ------------


class FakeContainer:
    """Duck-typed Docker container (read-only surface only)."""

    def __init__(self, cid, attrs, labels=None):
        self.id = cid
        self.attrs = attrs
        self.labels = labels or {}


class FakeContainers:
    """Duck-typed Docker client exposing ``list(all=...)``."""

    def __init__(self, items=None, list_error=None):
        self._items = list(items or [])
        self._list_error = list_error

    def list(self, all=False):
        if self._list_error is not None:
            raise self._list_error
        return list(self._items)


def _record(**overrides):
    """Build a minimal record-like object for the pure classifier."""
    base = {
        "id": "rec-1",
        "docker_id": "",
        "intent_snapshot": {},
        "inferred": False,
        "lifecycle_class": "ephemeral",
        "permissions": None,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _attrs(*, image="python:3.12", image_hash="sha256:deadbeef", memory=536870912, network="none"):
    """Build a Docker inspect ``attrs`` payload (shape consumed by snapshot.py)."""
    return {
        "HostConfig": {"NetworkMode": network, "Memory": memory, "OomScoreAdj": 0},
        "Config": {"Image": image},
        "Image": image_hash,
        "Mounts": [{"Destination": "/workspace", "RW": True}],
    }


def _live(container_id="d1"):
    return FakeContainers([FakeContainer(container_id, _attrs(network="none"))])


def _perm_findings(findings):
    return [f for f in findings if f.drift_class == drift.CLASS_PERMISSION]


def _assert_axis_engaged(caps):
    """Positive control: a genuinely-different pair MUST fire the axis.

    Guards every 'silent' test against passing vacuously (feature absent).
    """
    findings = drift.detect_record_drift(
        _record(docker_id="d1", permissions=dict(STORED_PERMS)),
        _live(),
        permissions=dict(CURRENT_PERMS),
        capabilities=caps,
    )
    assert [f.drift_class for f in findings] == [drift.CLASS_PERMISSION]
    assert findings[0].event_type == drift.EVENT_PERMISSION_CHANGED


# -- 0. Category set ----------------------------------------------------------


def test_permission_categories_match_resolver_output(caps):
    config = resolve_container_config({}, caps, "ephemeral")
    assert set(config.effective) == set(_PERMISSION_KEYS)


# -- 1. Schema version --------------------------------------------------------


def test_schema_version_current_is_six():
    assert models.SCHEMA_VERSION_CURRENT == 6


# -- 2. Record carries the permissions snapshot -------------------------------


def test_record_carries_permissions_snapshot_roundtrip():
    rec = models.Record(
        id="r1",
        lifecycle_class="ephemeral",
        owner="workspace-owned",
        permissions=dict(STORED_PERMS),
    )
    assert hasattr(rec, "permissions")
    assert rec.permissions == STORED_PERMS

    data = rec.to_dict()
    assert "permissions" in data
    assert data["permissions"] == STORED_PERMS
    # Appended to the field-order list (stable key order); the retention
    # charter keys of schema v6 are appended after it.
    assert list(data.keys()).index("permissions") == len(data) - 4

    back = models.Record.from_dict(data)
    assert back.permissions == STORED_PERMS
    assert back.to_dict()["permissions"] == STORED_PERMS

    # Default (a record that predates the field) is UNKNOWN == None, NOT {}.
    plain = models.Record(id="r2", lifecycle_class="ephemeral", owner="workspace-owned")
    assert plain.permissions is None
    assert plain.to_dict()["permissions"] is None
    assert models.Record.from_dict(
        {"id": "r3", "lifecycle_class": "ephemeral", "owner": "workspace-owned"}
    ).permissions is None
    # from_dict leniency: absent / blank / empty-dict on disk all normalise to
    # None (UNKNOWN), never to an empty grants dict.
    assert models.Record.from_dict(
        {"id": "r4", "lifecycle_class": "ephemeral", "owner": "workspace-owned",
         "permissions": {}}
    ).permissions is None
    assert models.Record.from_dict(
        {"id": "r5", "lifecycle_class": "ephemeral", "owner": "workspace-owned",
         "permissions": ""}
    ).permissions is None


# -- 3. v4 -> v5 migration ----------------------------------------------------


def _v4_record_dict(record_id):
    """Return a v4 on-disk record dict (17 keys, no ``permissions``)."""
    return {
        "id": record_id,
        "docker_id": "d-legacy",
        "lifecycle_class": "ephemeral",
        "owner": "workspace-owned",
        "purpose": "",
        "intent_snapshot": {},
        "notes": "",
        "event_log": [],
        "schema_version": 4,
        "inferred": False,
        "state": "",
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
        "restart_policy": None,
        "name": "",
        "retention_days": None,
        "user": "",
    }


def test_v4_record_migrates_to_v5_with_unknown_permissions_and_is_idempotent(vault):
    record_id = "legacy-rec"
    storage.write_record_file(
        storage.record_path(WS, record_id, vault), _v4_record_dict(record_id)
    )
    assert "permissions" not in storage.read_record_file(
        storage.record_path(WS, record_id, vault)
    )

    result = migration.upgrade_record_schema(WS, vault_root=vault)
    assert isinstance(result, dict)

    loaded = api.load_record(WS, record_id, vault)
    assert loaded.schema_version == models.SCHEMA_VERSION_CURRENT
    # A migrated legacy record is UNKNOWN (None), never empty, never defaults.
    assert loaded.permissions is None
    # Migration is additive: the pre-existing fields survive untouched.
    assert loaded.docker_id == "d-legacy"
    assert loaded.lifecycle_class == "ephemeral"

    # Idempotent: a second pass leaves the (now current) record unchanged.
    second = migration.upgrade_record_schema(WS, vault_root=vault)
    assert isinstance(second, dict)
    reloaded = api.load_record(WS, record_id, vault)
    assert reloaded.schema_version == models.SCHEMA_VERSION_CURRENT
    assert reloaded.permissions is None


# -- 4/5. Permission drift axis ----------------------------------------------


def test_detect_record_drift_narrowing_fires(permissive_caps):
    """``finding.actual == CURRENT_PERMS`` is byte-exact only under the
    fully-permissive-cap fixture with no forced values (``host_bash`` is
    force-``banned``)."""
    record = _record(docker_id="d1", permissions=dict(STORED_PERMS))
    findings = drift.detect_record_drift(
        record, _live(), permissions=dict(CURRENT_PERMS), capabilities=permissive_caps
    )
    assert [f.drift_class for f in findings] == [drift.CLASS_PERMISSION]
    finding = findings[0]
    assert finding.event_type == drift.EVENT_PERMISSION_CHANGED
    assert finding.expected == STORED_PERMS
    assert finding.actual == CURRENT_PERMS
    assert finding.signature == drift.signature_for(
        drift.EVENT_PERMISSION_CHANGED, STORED_PERMS, CURRENT_PERMS
    )


def test_detect_record_drift_widening_fires(permissive_caps):
    """``finding.actual == STORED_PERMS`` is byte-exact only under the
    fully-permissive-cap fixture with no forced values (``host_bash`` is
    force-``banned``)."""
    record = _record(docker_id="d1", permissions=dict(CURRENT_PERMS))
    findings = drift.detect_record_drift(
        record, _live(), permissions=dict(STORED_PERMS), capabilities=permissive_caps
    )
    assert [f.drift_class for f in findings] == [drift.CLASS_PERMISSION]
    assert findings[0].event_type == drift.EVENT_PERMISSION_CHANGED
    assert findings[0].expected == CURRENT_PERMS
    assert findings[0].actual == STORED_PERMS


def test_detect_record_drift_quiet_when_match(permissive_caps):
    _assert_axis_engaged(permissive_caps)  # non-vacuous: axis exists and CAN fire
    record = _record(docker_id="d1", permissions=dict(STORED_PERMS))
    findings = drift.detect_record_drift(
        record, _live(), permissions=dict(STORED_PERMS), capabilities=permissive_caps
    )
    assert findings == []


def test_detect_record_drift_quiet_when_current_unknown(caps, permissive_caps):
    _assert_axis_engaged(permissive_caps)
    # CURRENT side == framework-default ("unknown", e.g. permissions={} at boot).
    record = _record(docker_id="d1", permissions=dict(STORED_PERMS))
    findings = drift.detect_record_drift(
        record, _live(), permissions={}, capabilities=caps
    )
    assert findings == []


def test_sentinel_is_the_session_default_never_the_ceiling_base(caps, permissive_caps):
    """S3 regression: the "current side UNKNOWN" sentinel is ``SAFE_DEFAULTS``.

    Both sides of the comparison are SESSION profiles.  The workspace CEILING
    base ``FRESH_WORKSPACE_DEFAULT_PERMISSIONS`` is BINARY
    (``{key: key in ("git", "filesystem")}``), so it can never equal a resolved
    effective profile (and is not even a legal session grant map).  A sentinel
    that had drifted onto it would silently stop matching the boot call shape
    and fire ``drift.permission_changed`` on ``permissions={}``.
    """
    # (a) The sentinel IS the session default, and the boot call shape
    #     (permissions={}) resolves to it under BOTH cap fixtures -> quiet.
    assert drift._SESSION_DEFAULT_PERMISSIONS == UNKNOWN_PERMS
    # The sparse framework default (SAFE_DEFAULTS) and the sentinel are the SAME
    # GRANT in two spellings: a grant IS the set of entries it ALLOWS, so the two
    # must agree on that set whatever the denies are spelled as.  Pinning both
    # keeps the sentinel from drifting off SAFE_DEFAULTS.
    assert {
        resource: {e: p for e, p in value.items() if p == "allow"}
        for resource, value in drift._SESSION_DEFAULT_PERMISSIONS.items()
    } == {
        resource: {e: p for e, p in value.items() if p == "allow"}
        for resource, value in dict(SAFE_DEFAULTS).items()
    }
    for cap_fixture in (caps, permissive_caps):
        assert (
            resolve_container_config({}, cap_fixture, "ephemeral").effective
            == drift._SESSION_DEFAULT_PERMISSIONS
        )
        assert (
            drift.detect_record_drift(
                _record(docker_id="d1", permissions=dict(STORED_PERMS)),
                _live(),
                permissions={},
                capabilities=cap_fixture,
            )
            == []
        )

    # (b) The binary ceiling base is NOT the sentinel, and it never silences a
    #     genuinely drifted record.
    assert FRESH_WORKSPACE_DEFAULT_PERMISSIONS != drift._SESSION_DEFAULT_PERMISSIONS
    assert set(FRESH_WORKSPACE_DEFAULT_PERMISSIONS.values()) == {True, False}
    _assert_axis_engaged(permissive_caps)
    findings = drift.detect_record_drift(
        _record(
            docker_id="d1", permissions=dict(FRESH_WORKSPACE_DEFAULT_PERMISSIONS)
        ),
        _live(),
        permissions=dict(CURRENT_PERMS),
        capabilities=permissive_caps,
    )
    assert [f.drift_class for f in findings] == [drift.CLASS_PERMISSION]
    assert findings[0].event_type == drift.EVENT_PERMISSION_CHANGED


def test_detect_record_drift_quiet_when_recorded_unknown(permissive_caps):
    _assert_axis_engaged(permissive_caps)
    # RECORDED side UNKNOWN (None): a record that predates the field.
    record = _record(docker_id="d1", permissions=None)
    findings = drift.detect_record_drift(
        record, _live(), permissions=dict(CURRENT_PERMS), capabilities=permissive_caps
    )
    assert findings == []


# -- 4b. Tolerant read: a profile that PREDATES a grain -----------------------
#
# ``Record.permissions`` is a SNAPSHOT of the permission grains that existed
# when the record was written.  ``credential`` was added after the seven-grain
# profile, so a record written before that release stores seven keys against
# today's eight.  ``drift`` compares the INTERSECTION of the two key sets: an
# absent key means "this profile predates the grain", NOT "banned", and is
# never padded from the defaults (padding would fabricate a finding on every
# legacy record whose current level for that grain is above the assumed one).
# The three tests below pin the whole contract: quiet on the upgrade, no signal
# lost on recorded grains, and coverage restored once the record is re-written.

#: The pre-``credential``/pre-``ee_solver`` shape: what a record written before
#: those two resources entered the vocabulary stores.  Entry maps are unchanged
#: -- the profile is simply MISSING the two resources it predates.
_LEGACY_PERMS = {
    k: v for k, v in STORED_PERMS.items() if k not in ("credential", "ee_solver")
}

#: The effective profile ``_LEGACY_PERMS`` narrowed on ``filesystem`` (write
#: denied) and ``mcp`` (connect denied) resolves to: the eight recorded
#: resources at their resolved value plus the two the record predates, both
#: denied (the framework default for a resource nobody granted).
_LEGACY_NARROWED_EFFECTIVE = {
    "filesystem": {"read": "allow", "write": "deny"},
    "network": {"use": "allow"},
    "container": {"use": "allow"},
    "git": {
        "read": "allow",
        "commit_on_feature_branches": "allow",
        "commit_all_branches": "allow",
        "push": "deny",
    },
    "mcp": {"connect": "deny", "call": "deny"},
    "host_bash": {"use": "deny"},
    "ci": {"read": "deny"},
    "visual": {"view": "deny"},
    "credential": {"use": "deny"},
    "ee_solver": {"use": "deny"},
}

#: ``STORED_PERMS`` with ONLY the ``credential`` grain narrowed (the self-heal
#: case): every other grain of the re-written profile is untouched.
_STORED_WITHOUT_CREDENTIAL = {
    **STORED_PERMS,
    "credential": {"use": "deny"},
}


def test_legacy_profile_quiet_against_effective_that_gained_a_grain(permissive_caps):
    """(a) The UPGRADE case: a seven-key record reports NO phantom drift.

    Covers both directions of the new grain: an effective level of ``banned``
    (the default) and an effective level ABOVE it.  The second is the case that
    padding the absent key would have turned into a permanent, unclearable
    finding on every legacy record.
    """
    assert "credential" not in _LEGACY_PERMS
    assert "ee_solver" not in _LEGACY_PERMS

    # GUARD: the effective profile really does carry the grains the record
    # lacks, else this test cannot fail for the reason it claims to cover.
    default_effective = resolve_container_config(
        dict(_LEGACY_PERMS), permissive_caps, "ephemeral"
    ).effective
    assert set(default_effective) - set(_LEGACY_PERMS) == {
        "credential",
        "ee_solver",
    }

    # (a1) the new grain resolves to its default on the current side.
    findings = drift.detect_record_drift(
        _record(docker_id="d1", permissions=dict(_LEGACY_PERMS)),
        _live(),
        permissions=dict(_LEGACY_PERMS),
        capabilities=permissive_caps,
    )
    assert findings == []

    # (a2) the new grain resolves ABOVE its default on the current side: still
    # quiet, because the record never recorded it (NOT "it was banned").
    elevated = {**dict(_LEGACY_PERMS), "credential": {"use": "allow"}}
    elevated_effective = resolve_container_config(
        elevated, permissive_caps, "ephemeral"
    ).effective
    assert elevated_effective["credential"] != default_effective["credential"]
    findings = drift.detect_record_drift(
        _record(docker_id="d1", permissions=dict(_LEGACY_PERMS)),
        _live(),
        permissions=elevated,
        capabilities=permissive_caps,
    )
    assert findings == []


def test_legacy_profile_still_fires_on_a_recorded_grain(permissive_caps):
    """(b) No signal lost: narrowing a grain the legacy profile DID record fires."""
    assert "credential" not in _LEGACY_PERMS
    narrowed = {
        **dict(_LEGACY_PERMS),
        "filesystem": {"read": "allow", "write": "deny"},
        "mcp": {"connect": "deny", "call": "deny"},
    }

    findings = drift.detect_record_drift(
        _record(docker_id="d1", permissions=dict(_LEGACY_PERMS)),
        _live(),
        permissions=narrowed,
        capabilities=permissive_caps,
    )

    assert [f.drift_class for f in findings] == [drift.CLASS_PERMISSION]
    finding = findings[0]
    assert finding.event_type == drift.EVENT_PERMISSION_CHANGED
    assert finding.expected == _LEGACY_PERMS
    assert finding.actual == _LEGACY_NARROWED_EFFECTIVE


def test_rewritten_record_restores_coverage_of_the_new_grain(permissive_caps):
    """(c) The blind spot SELF-HEALS: after a re-write, the new grain fires.

    This is the test that stops the tolerant read from becoming a silent
    coverage hole: once the record is re-written with the current full profile
    (as the create/update paths do), narrowing the new grain IS reported.
    """
    rewritten = dict(STORED_PERMS)
    assert set(rewritten) == set(_PERMISSION_KEYS)
    assert "credential" in rewritten

    narrowed = {**rewritten, "credential": {"use": "deny"}}
    expected_actual = _STORED_WITHOUT_CREDENTIAL
    # GUARD: ONLY the new grain differs, so the finding can come from it alone.
    assert {k for k in rewritten if rewritten[k] != expected_actual[k]} == {
        "credential"
    }

    findings = drift.detect_record_drift(
        _record(docker_id="d1", permissions=dict(rewritten)),
        _live(),
        permissions=narrowed,
        capabilities=permissive_caps,
    )

    assert [f.drift_class for f in findings] == [drift.CLASS_PERMISSION]
    assert findings[0].event_type == drift.EVENT_PERMISSION_CHANGED
    assert findings[0].expected == rewritten
    assert findings[0].actual == expected_actual


# -- 6. End-to-end scan emits the permission-drift event ----------------------


def test_scan_record_emits_permission_drift_event(vault, permissive_caps):
    rec = api.create_record(WS, "ephemeral", "workspace-owned", vault_root=vault)
    api.update_record(
        WS, rec.id, vault_root=vault, docker_id="d1", permissions=dict(STORED_PERMS)
    )
    rec = api.load_record(WS, rec.id, vault)
    assert rec.permissions == STORED_PERMS

    out = drift.scan_record(
        rec,
        _live(),
        workspace_id=WS,
        permissions=dict(CURRENT_PERMS),
        capabilities=permissive_caps,
        vault_root=vault,
    )

    assert any(f.drift_class == drift.CLASS_PERMISSION for f in out)
    assert any(f.event_type == drift.EVENT_PERMISSION_CHANGED for f in out)

    log = api.read_event_log(WS, rec.id, vault_root=vault)
    permission_events = [
        e for e in log if e.get("event_type") == drift.EVENT_PERMISSION_CHANGED
    ]
    assert len(permission_events) == 1
    assert permission_events[0]["payload"]["expected"] == STORED_PERMS
    assert permission_events[0]["payload"]["actual"] == CURRENT_PERMS


# ============================================================================
# 7. ContainerManager.start records the EFFECTIVE (merged) grants
# ============================================================================
#
# These tests pin the value written to ``record.permissions`` by the live
# create path: it must be the SSOT-resolved EFFECTIVE entry-map profile
# (``resolve_container_config(...).effective``: all ten resources, every entry
# named), NOT the raw caller grants.
# The discriminating pair below differs ONLY on ``host_bash``: the caller grants
# ``"allow"`` but the resolver force-collapses it to ``"banned"``, so a test
# that merely echoed the raw grants would still look "wired" while a test that
# checks the effective profile can tell them apart.

#: Raw caller grants (LEGACY SCALAR SPELLINGS -- still accepted as INPUT and
#: migrated never-widening) that DISCRIMINATE from their effective profile: the
#: resolver force-collapses ``host_bash`` from ``"allow"`` -> deny, and the
#: legacy ``git``/``filesystem``/``mcp`` levels expand to a narrower entry map.
_GRANTS = {
    "filesystem": "write",
    "network": "write",
    "container": True,
    "git": "write",
    "mcp": "connect",
    "host_bash": "allow",
}

#: The literal EFFECTIVE entry-map profile ``_GRANTS`` resolves to under
#: ``permissive_caps``: git write grants read + the two commit entries (NEVER
#: push), mcp connect grants connect only (never call), host_bash is
#: force-denied, and every resource the grants left unmentioned is denied.
_GRANTS_EFFECTIVE = {
    "filesystem": {"read": "allow", "write": "allow"},
    "network": {"use": "allow"},
    "container": {"use": "allow"},
    "git": {
        "read": "allow",
        "commit_on_feature_branches": "allow",
        "commit_all_branches": "allow",
        "push": "deny",
    },
    "mcp": {"connect": "allow", "call": "deny"},
    "host_bash": {"use": "deny"},
    "ci": {"read": "deny"},
    "visual": {"view": "deny"},
    "credential": {"use": "deny"},
    "ee_solver": {"use": "deny"},
}


class _RunCtr:
    """Minimal live container returned by ``containers.run``."""

    def __init__(self, container_id, *, name="ctr", labels=None, attrs=None):
        self.id = container_id
        self.name = name
        self.status = "created"
        self.labels = dict(labels or {})
        self.attrs = {"State": {"Status": "created"}} if attrs is None else attrs

    def start(self):
        self.status = "running"

    def stop(self, timeout=None):
        self.status = "exited"

    def remove(self, **kwargs):
        self.status = "removed"

    def reload(self):
        pass

    def exec_run(self, *args, **kwargs):
        return (0, (b"", b""))


class _RunContainers:
    """Duck-typed ``client.containers`` capturing ``run`` kwargs."""

    def __init__(self):
        self.containers = []
        self.run_calls = []

    def list(self, all=False, filters=None):
        return list(self.containers)

    def get(self, container_id):
        for ctr in self.containers:
            if ctr.id == container_id or ctr.name == container_id:
                return ctr
        raise KeyError(container_id)

    def run(self, *args, **kwargs):
        self.run_calls.append({"args": args, "kwargs": kwargs})
        ctr = _RunCtr(
            "c-run-1",
            name=kwargs.get("name") or "run-ctr",
            labels=kwargs.get("labels") or {},
        )
        self.containers.append(ctr)
        return ctr


class _RunDockerClient:
    """Duck-typed docker client whose ``containers`` captures ``run``."""

    def __init__(self):
        self.containers = _RunContainers()

    def ping(self):
        return True


def _binary_ceiling_for(grants):
    """The workspace CEILING for *grants*: ONE ``True`` per grain they enable.

    The workspace ceiling is BINARY (design §4): it permits or denies a whole
    grain and can express no level bound, so the raw session levels cannot be
    reused as the ceiling -- ``network: "write"`` / ``mcp: "connect"`` are
    legacy BOUNDS, which the single ceiling reader DENIES.  A grain the grants
    leave denied gets ``False``.
    """
    _DENY = (False, "banned", "deny", "none", "false")
    return {k: bool(v) and v not in _DENY for k, v in grants.items()}


def _write_disk_grant(vault, workspace_id, session_id, grants):
    """Seed the on-disk permission store so disk-mode resolution is positive.

    ``cm.start`` resolves the profile through the security gate with BOTH the
    session and workspace ids, so the vault permission store is the source of
    truth; without a seeded grant the gate fail-closes to ``("none", "ro")``
    and the create arguments (``ReadOnly`` mounts, ``network_mode``) drift.

    The session sidecar carries the raw LEVEL grants; the workspace ceiling
    written alongside it is a BINARY permit for every grain those grants
    enable (see ``_binary_ceiling_for``).
    """
    import json as _json

    from thoughtmachine.permission_store import write_session_permissions

    write_session_permissions(vault, workspace_id, session_id, grants)
    cfg_dir = vault / "workspaces" / workspace_id
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.json").write_text(
        _json.dumps({"permissions": _binary_ceiling_for(grants)})
    )


def _make_start_manager(
    monkeypatch, permissive_caps, *, workspace_id=WS, session_id="s1", grants=None
):
    """Build a ``ContainerManager`` wired to a capture-only docker client.

    The REAL ``_compute_config`` path runs (nothing is stubbed); only the SSOT
    capability lookup is pinned to *permissive_caps* so the resolved profile is
    deterministic regardless of on-disk workspace state.
    """
    monkeypatch.setattr(
        security_gate, "get_workspace_capabilities", lambda ws: permissive_caps
    )
    client = _RunDockerClient()
    cm = ContainerManager.__new__(ContainerManager)
    cm.workspace_path = "/tmp/ws-test"
    cm.session_id = session_id
    cm.workspace_id = workspace_id
    cm.session_permissions = dict(grants or {})
    cm._session_config = {"use_container_registry": False}
    cm.image = "agent-executor"
    cm.mem_limit = "1g"
    cm.cpu_quota = 100000
    cm._containers = {}
    cm.client = client
    cm.vault_root = None
    cm.container_notes = {}
    cm.max_containers = 4
    cm.workspace_config = {"max_containers": 4}
    cm.dockerfile_path = None
    return cm, client


def test_start_records_effective_merge_not_raw_grants(
    vault, monkeypatch, permissive_caps
):
    """``record.permissions`` must be the resolved EFFECTIVE profile.

    RED against the pre-change tree: ``record.permissions`` is ``None``
    (nothing is recorded yet), so the canonical-key assertions below fail with
    an AssertionError -- NOT a TypeError / collection error.
    """
    expected = _GRANTS_EFFECTIVE

    # GUARD: the fixture pair MUST discriminate, else this test is vacuous.
    assert expected != _GRANTS, (
        "discriminating grants do not discriminate: "
        f"effective == raw ({_GRANTS!r})"
    )

    _write_disk_grant(vault, WS, "s1", _GRANTS)
    cm, client = _make_start_manager(monkeypatch, permissive_caps, grants=_GRANTS)
    result = cm.start(image="agent-executor", name="agent-perm-t1")
    assert "error" not in result, result

    run_kwargs = client.containers.run_calls[-1]["kwargs"]
    record_id = run_kwargs["labels"][api.RECORD_LABEL_KEY]
    record = api.load_record(WS, record_id, vault)

    assert record.permissions is not None, (
        "record.permissions was not populated by the live create path; "
        f"expected the effective profile {expected!r}"
    )
    assert set(record.permissions) == set(_PERMISSION_KEYS)
    for key in _PERMISSION_KEYS:
        assert record.permissions[key] == expected[key], (
            key,
            record.permissions[key],
            expected[key],
        )


def test_record_created_without_permissions_has_none(vault):
    """PIN (green before + after): an omitted / explicit-None ``permissions``
    kwarg leaves the record field UNKNOWN (``None``) -- an empty dict is NOT
    the unknown marker, so ``None`` must survive the round-trip."""
    rec = api.create_record(WS, "ephemeral", "workspace-owned", vault_root=vault)
    rec2 = api.create_record(
        WS, "ephemeral", "workspace-owned", vault_root=vault, permissions=None
    )

    assert api.load_record(WS, rec.id, vault).permissions is None
    assert api.load_record(WS, rec2.id, vault).permissions is None


def test_boot_shape_empty_permissions_is_silent_on_the_axis(vault, permissive_caps):
    """PIN (green before + after): the boot call shape (``permissions={}`` +
    loaded caps) resolves to the framework-default profile, which reads as
    "current side UNKNOWN" -> the permission axis is silent.  A positive
    control confirms the axis really fires for a genuine difference."""
    from thoughtmachine.workspace_capabilities import load_workspace_capabilities

    rec = api.create_record(WS, "ephemeral", "workspace-owned", vault_root=vault)
    api.update_record(
        WS, rec.id, vault_root=vault, docker_id="d1", permissions=dict(STORED_PERMS)
    )
    record = api.load_record(WS, rec.id, vault)

    boot_caps = load_workspace_capabilities(WS) or WorkspaceCapabilities.default()
    silent = drift.scan_record(
        record,
        _live(),
        workspace_id=WS,
        permissions={},
        capabilities=boot_caps,
        vault_root=vault,
    )
    assert [f for f in silent if f.drift_class == drift.CLASS_PERMISSION] == []

    control = drift.scan_record(
        record,
        _live(),
        workspace_id=WS,
        permissions=dict(CURRENT_PERMS),
        capabilities=permissive_caps,
        vault_root=vault,
    )
    assert [
        f.drift_class for f in control if f.drift_class == drift.CLASS_PERMISSION
    ] == [drift.CLASS_PERMISSION]


def test_start_create_arguments_unchanged(vault, monkeypatch, permissive_caps):
    """PIN: recording the effective profile must not perturb any OTHER create
    argument.  Every value except ``labels`` is byte-identical to the observed
    call; the label delta is exactly the record-id + creator labels."""
    # Pin the host uid/gid so the byte-exact create-args assertion is env-independent.
    monkeypatch.setattr(os, "getuid", lambda: 1000)
    monkeypatch.setattr(os, "getgid", lambda: 1000)
    name = "agent-perm-t4"
    expected = {
        "cap_drop": ["ALL"],
        "cpu_quota": 100000,
        "detach": True,
        "environment": {
            "PYTHONUSERBASE": "/home/agent/.local",
            "THOUGHTMACHINE_SESSION_ID": "s1",
            "THOUGHTMACHINE_WORKSPACE_ID": WS,
        },
        "extra_hosts": {},
        "mem_limit": "1g",
        "memswap_limit": "1g",
        "mounts": [
            {
                "Target": "/workspace",
                "Source": "/tmp/ws-test",
                "Type": "bind",
                "ReadOnly": False,
            },
            {
                "Target": "/home/agent/.local",
                "Source": f"tm-packages-{WS}",
                "Type": "volume",
                "ReadOnly": False,
            },
        ],
        "name": name,
        "network_mode": "bridge",
        "oom_score_adj": 1000,
        "pids_limit": 512,
        "read_only": True,
        "restart_policy": {"Name": "unless-stopped", "MaximumRetryCount": 0},
        "security_opt": ["no-new-privileges:true"],
        "stdin_open": True,
        "tmpfs": {
            "/tmp": "rw,noexec,nosuid,size=512m",
            "/home/agent": "rw,exec,size=256M,uid=1000,gid=1000",
        },
        "tty": True,
        "user": "1000:1000",
    }

    _write_disk_grant(vault, WS, "s1", _GRANTS)
    cm, client = _make_start_manager(monkeypatch, permissive_caps, grants=_GRANTS)
    cm.start(image="agent-executor", name=name)

    run_kwargs = client.containers.run_calls[-1]["kwargs"]
    assert set(run_kwargs) == set(expected) | {"labels"}

    labels = run_kwargs["labels"]
    assert set(labels) == {
        CONTAINER_NAME_LABEL,
        "thoughtmachine.workspace_id",
        CONTAINER_TYPE_LABEL,
        api.RECORD_LABEL_KEY,
        CREATED_BY_LABEL,
    }
    pre_record = {
        CONTAINER_NAME_LABEL: name,
        "thoughtmachine.workspace_id": WS,
        CONTAINER_TYPE_LABEL: "free_use",
    }
    for key, value in pre_record.items():
        assert labels[key] == value
    assert set(labels) - set(pre_record) == {api.RECORD_LABEL_KEY,
                                             CREATED_BY_LABEL}
    # Creator attribution: a session-driven create names the session.
    assert labels[CREATED_BY_LABEL] == "agent:session:s1"

    for key, value in expected.items():
        assert run_kwargs[key] == value, (key, run_kwargs[key], value)
