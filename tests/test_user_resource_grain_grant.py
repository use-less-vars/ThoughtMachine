"""A REGISTERED user-resource grain is grantable AND persistable.

A user resource (``thoughtmachine/user_resources.py``) brings its own VERB
vocabulary (``vocab``); that vocabulary is naturally the grain's ENTRY
vocabulary and the resource's own name is the grain it is granted under.
Before this unit such a grain could not enter the grant stack AT ALL -- three
separate gates dropped or refused it:

* ``security.resource_catalog.coerce_resource_permissions`` dropped every key
  outside the import-time snapshot ``canonical_resource_keys``;
* ``thoughtmachine.host_port._preflight`` refused the grain at check (1)
  (``unknown permission grain``) because it was not a key of
  ``AUTHORIZED_VALUES``;
* ``security.security_gate.apply_workspace_ceiling`` DENIED EVERY GRAIN when a
  ceiling named a resource outside ``_WORKSPACE_CEILING_KEYS``.

This module pins the registration contract that opens all three, and pins the
sidecar round-trip through ``thoughtmachine.permission_store`` so a registered
grain is not merely accepted in memory but STORED ON DISK and read back.

Baseline vocabularies are asserted UNCHANGED: registering a user-resource grain
is ADDITIVE.  ``canonical_resource_keys`` / ``RESOURCE_CATALOG`` /
``WORKSPACE_CEILING_VOCAB`` stay the builtin set, so no user-resource
definition can start naming a user grain as its ``default_policy`` grain and no
builtin ceiling grows a row.
"""

from __future__ import annotations

import copy
import json
import logging

import pytest

from security import resource_catalog
from security import security_gate
from thoughtmachine import host_port
from thoughtmachine import permission_store
from thoughtmachine.security import SessionPermissions

#: A grain name that is NOT a builtin catalog resource and NOT in
#: ``tests/test_host_port.py``'s FORBIDDEN_GRAIN_NAMES.
GRAIN = "my_solver"

#: The resource's own VERB vocabulary (its ``vocab``), used as ENTRY names.
ENTRIES = ("run", "solve")


@pytest.fixture
def registered_grain():
    """Register :data:`GRAIN` through the port and restore every table after.

    Every vocabulary the registration touches is snapshotted DEEP (the entry
    vocab rows are nested dicts) and restored IN PLACE, so modules that already
    hold a reference to the table see the builtin state again.
    """
    saved_entry_vocab = copy.deepcopy(resource_catalog.ENTRY_VOCAB)
    saved_deny_entries = copy.deepcopy(resource_catalog._DENY_ENTRIES)
    saved_catalog = copy.deepcopy(resource_catalog.RESOURCE_CATALOG)
    saved_ceiling_vocab = copy.deepcopy(resource_catalog.WORKSPACE_CEILING_VOCAB)
    saved_registry = copy.deepcopy(resource_catalog.USER_RESOURCE_GRAINS)
    saved_map = dict(security_gate._WORKSPACE_RESOURCE_MAP)
    saved_values = dict(host_port.AUTHORIZED_VALUES)
    saved_entries = dict(host_port.AUTHORIZED_ENTRIES)

    host_port.register_user_resource_grain(GRAIN, ENTRIES)
    try:
        yield GRAIN
    finally:
        host_port.unregister_user_resource_grain(GRAIN)
        resource_catalog.ENTRY_VOCAB.clear()
        resource_catalog.ENTRY_VOCAB.update(saved_entry_vocab)
        resource_catalog._DENY_ENTRIES.clear()
        resource_catalog._DENY_ENTRIES.update(saved_deny_entries)
        resource_catalog.RESOURCE_CATALOG.clear()
        resource_catalog.RESOURCE_CATALOG.update(saved_catalog)
        resource_catalog.WORKSPACE_CEILING_VOCAB.clear()
        resource_catalog.WORKSPACE_CEILING_VOCAB.update(saved_ceiling_vocab)
        resource_catalog.USER_RESOURCE_GRAINS.clear()
        resource_catalog.USER_RESOURCE_GRAINS.update(saved_registry)
        security_gate._WORKSPACE_RESOURCE_MAP.clear()
        security_gate._WORKSPACE_RESOURCE_MAP.update(saved_map)
        host_port.AUTHORIZED_VALUES.clear()
        host_port.AUTHORIZED_VALUES.update(saved_values)
        host_port.AUTHORIZED_ENTRIES.clear()
        host_port.AUTHORIZED_ENTRIES.update(saved_entries)


def _port_refusal(tmp_path, grain):
    """Return the port's refusal text for *grain* at the shared check list.

    ``""`` means the port did NOT refuse (it walked past every check), which is
    itself the evidence that check (1)'s grain vocabulary admits the grain.
    """
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir(exist_ok=True)
    try:
        host_port._preflight(
            ["true"],
            workspace_id="ws1",
            session_id="sess1",
            grain=grain,
            shell=False,
            timeout=5.0,
            cwd=None,
            env=None,
            credential_inject=False,
            client_type=None,
            effective_permissions={grain: {entry: "allow" for entry in ENTRIES}},
            audit_dir=audit_dir,
        )
    except Exception as exc:  # refusal, or a later check failing closed
        return f"{type(exc).__name__}: {exc}"
    return ""


def test_registration_widens_the_catalog_and_the_port(registered_grain):
    """Registration makes the grain a real, entry-declared grant target."""
    assert resource_catalog.is_user_resource_grain(GRAIN)
    assert set(resource_catalog.ENTRY_VOCAB[GRAIN]) == set(ENTRIES)
    assert resource_catalog._DENY_ENTRIES[GRAIN] == {e: "deny" for e in ENTRIES}

    assert GRAIN in host_port.AUTHORIZED_VALUES
    assert isinstance(host_port.AUTHORIZED_VALUES[GRAIN], frozenset)
    assert host_port.AUTHORIZED_ENTRIES[GRAIN] == frozenset(ENTRIES)

    # The ceiling map row is what keeps the ceiling from denying everything.
    assert security_gate._WORKSPACE_RESOURCE_MAP[GRAIN] == GRAIN
    assert GRAIN in security_gate._ceiling_keys()


def test_registered_grain_passes_the_ports_grain_vocabulary_gate(tmp_path, registered_grain):
    """Check (1) admits a registered grain and refuses it once unregistered."""
    accepted = _port_refusal(tmp_path, GRAIN)
    assert "unknown permission grain" not in accepted, accepted

    host_port.unregister_user_resource_grain(GRAIN)
    refused = _port_refusal(tmp_path, GRAIN)
    assert "unknown permission grain" in refused, refused


def test_registered_grain_round_trips_through_the_sidecar(tmp_path, registered_grain):
    """Write -> disk -> read keeps the grain's entry map intact."""
    vault_root = tmp_path / "vault"
    grants = {
        "filesystem": "read",
        GRAIN: {"run": "ask", "solve": "deny"},
    }

    sidecar = permission_store.write_session_permissions(
        vault_root, "ws1", "sess1", grants
    )
    assert sidecar == permission_store.session_grants_path(vault_root, "ws1", "sess1")

    on_disk = json.loads(sidecar.read_text(encoding="utf-8"))
    assert on_disk[GRAIN] == {"run": "ask", "solve": "deny"}, on_disk
    assert "filesystem" in on_disk

    read_back = permission_store.read_session_permissions(vault_root, "ws1", "sess1")
    assert read_back[GRAIN] == {"run": "ask", "solve": "deny"}, read_back


def test_unregistered_grain_is_dropped_with_a_warning(caplog):
    """Without registration the key names no resource and is dropped, loudly."""
    with caplog.at_level(logging.WARNING, logger="security.resource_catalog"):
        coerced = resource_catalog.coerce_resource_permissions(
            {"filesystem": "read", GRAIN: {e: "allow" for e in ENTRIES}}
        )

    assert GRAIN not in coerced
    assert "filesystem" in coerced
    assert any(
        "dropping unknown session permission key" in rec.getMessage()
        and GRAIN in rec.getMessage()
        for rec in caplog.records
    ), [rec.getMessage() for rec in caplog.records]


def test_session_permissions_model_silently_drops_an_extra_grain(registered_grain):
    """PINNED FINDING: the model is ``extra='ignore'``, so it DROPS a grain.

    ``SessionPermissions`` declares exactly the builtin grains and sets no
    ``extra`` policy, so pydantic's default ``ignore`` applies: a registered
    grain handed to the model is accepted WITHOUT error and then vanishes from
    ``model_dump()``.  The sidecar round-trip therefore never routes a
    registered grain through the model -- ``write_session_permissions`` writes
    the coerced dict itself (see the test above).  This test pins the observed
    behaviour, not a desired contract: if the model ever gains
    ``extra='forbid'``/``'allow'`` this assertion is what will notice.
    """
    model = SessionPermissions(
        **{"filesystem": "read", GRAIN: {e: "allow" for e in ENTRIES}}
    )
    dumped = model.model_dump()
    assert GRAIN not in dumped
    assert dumped["filesystem"] == "read"


def test_registration_is_additive_to_the_baseline_vocabularies(registered_grain):
    """The builtin catalogue, ceiling vocabulary and snapshot stay put."""
    assert set(resource_catalog.RESOURCE_CATALOG) == {
        "ci",
        "container",
        "credential",
        "ee_solver",
        "filesystem",
        "git",
        "host_bash",
        "mcp",
        "network",
        "visual",
    }
    assert set(resource_catalog.WORKSPACE_CEILING_VOCAB) == {
        "ci",
        "credential",
        "filesystem",
        "git",
        "host_bash",
        "mcp",
        "network",
        "visual",
    }
    # The import-time snapshot is NOT widened by registration: a definition
    # naming a user grain as a default_policy grain stays unrepresentable.
    assert GRAIN not in resource_catalog.canonical_resource_keys
    assert set(resource_catalog.canonical_resource_keys) == (
        set(resource_catalog.RESOURCE_CATALOG)
        | (set(resource_catalog.ENTRY_VOCAB) - {GRAIN})
    )


def test_unregistration_restores_every_table():
    """Register then unregister leaves no trace in any vocabulary."""
    baseline_entry_keys = set(resource_catalog.ENTRY_VOCAB)
    baseline_deny_keys = set(resource_catalog._DENY_ENTRIES)
    baseline_map_keys = set(security_gate._WORKSPACE_RESOURCE_MAP)
    baseline_values = set(host_port.AUTHORIZED_VALUES)
    baseline_entries = set(host_port.AUTHORIZED_ENTRIES)

    host_port.register_user_resource_grain(GRAIN, ENTRIES)
    try:
        assert resource_catalog.is_user_resource_grain(GRAIN)
    finally:
        host_port.unregister_user_resource_grain(GRAIN)

    assert not resource_catalog.is_user_resource_grain(GRAIN)
    assert set(resource_catalog.ENTRY_VOCAB) == baseline_entry_keys
    assert set(resource_catalog._DENY_ENTRIES) == baseline_deny_keys
    assert set(security_gate._WORKSPACE_RESOURCE_MAP) == baseline_map_keys
    assert set(host_port.AUTHORIZED_VALUES) == baseline_values
    assert set(host_port.AUTHORIZED_ENTRIES) == baseline_entries
    assert GRAIN not in security_gate._ceiling_keys()


def test_registration_refuses_a_builtin_or_already_registered_name():
    """A user-resource grain may not shadow a builtin, nor register twice."""
    baseline_entry_keys = set(resource_catalog.ENTRY_VOCAB)
    baseline_values = set(host_port.AUTHORIZED_VALUES)

    with pytest.raises(ValueError):
        host_port.register_user_resource_grain("filesystem", ("use",))

    assert set(resource_catalog.ENTRY_VOCAB) == baseline_entry_keys
    assert set(host_port.AUTHORIZED_VALUES) == baseline_values

    host_port.register_user_resource_grain(GRAIN, ENTRIES)
    try:
        with pytest.raises(ValueError):
            host_port.register_user_resource_grain(GRAIN, ("other",))
        assert host_port.AUTHORIZED_ENTRIES[GRAIN] == frozenset(ENTRIES)
        assert set(resource_catalog.ENTRY_VOCAB[GRAIN]) == set(ENTRIES)
    finally:
        host_port.unregister_user_resource_grain(GRAIN)
