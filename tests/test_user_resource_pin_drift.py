"""Contract 10 slice 3 -- the VAULT LAYER in the resource scope ladder (pin/drift).

Receipt 3 of the slice plan (``pin / drift``, red-first):

* a definition authored in ``<vault>/resources/<name>.json`` is read through
  slice 1's loader AT THE MOMENT OF USE, and its revision is slice 1's computed
  revision (never a copy, never cached);
* the workspace reaches it only by an import pin held in ``config.json`` key
  ``resources`` -- the pin is the whole of the workspace's say over it;
* the definition changes under a live import: the call REFUSES with the design
  section 3 sentence, and the report marks ``status: dangling`` with
  ``reason: revision_stale`` naming pinned and current; after a re-import the
  call resolves again;
* ``enabled: false`` and "not imported" are DISTINCT states with DISTINCT
  messages (ruling 4).
"""

from __future__ import annotations

import json

import pytest

from thoughtmachine.user_resources import (
    definition_revision as vault_revision,
)
from tools.resource_registry import (
    LAYER_VAULT_DEFINITION,
    LAYER_WORKSPACE_IMPORT,
    LAYER_WORKSPACE_IMPORT_DISABLED,
    LAYER_WORKSPACE_IMPORT_REVISION,
    REASON_REVISION_STALE,
    STATUS_DANGLING,
    STATUS_OK,
    VAULT_RESOURCE_KIND,
    ResourceRefusal,
    ResolvedResource,
    resolve_resource,
    resource_imports_report,
)

WS_ID = "ws-drift"
NAME = "hello_world"

NOT_IMPORTED = f'resource "{NAME}" is not imported in this workspace'
DISABLED = f'resource "{NAME}" is disabled in this workspace'


def _body(**overrides):
    body = {
        "schema_version": 1,
        "name": NAME,
        "title": "Hello World",
        "description": "says hello",
        "placement": "host",
        "runs": {"argv": ["/bin/echo", "hi"], "cwd": "", "timeout": 30},
        "vocab": {
            "greet": {
                "arguments": [
                    {"name": "text", "required": True, "pattern": "^[a-z]+$"}
                ],
                "argv": ["{text}"],
            }
        },
        "needs": {"env": ["HELLO_WORLD_MODE"], "credentials": []},
        "workspace_switch": True,
        "default_policy": {},
    }
    body.update(overrides)
    return body


def _drift_sentence(pinned: str, current: str) -> str:
    return (
        f'resource "{NAME}" is imported at revision {pinned}, but the vault '
        f"definition is now {current} \u2014 re-import the resource in this "
        "workspace before calling it (field: revision)"
    )


class _Vault:
    """A vault holding ONE user resource definition plus one workspace config."""

    def __init__(self, tmp_path, monkeypatch):
        self.root = tmp_path / "vault"
        self.resources = self.root / "resources"
        self.resources.mkdir(parents=True)
        self.config_path = self.root / "workspaces" / WS_ID / "config.json"
        self.config_path.parent.mkdir(parents=True)
        monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(self.root))
        self.revision = self.write_definition(_body())

    @property
    def definition_path(self):
        return self.resources / f"{NAME}.json"

    def write_definition(self, body):
        """Write the definition and return its slice-1 computed revision."""
        self.definition_path.write_text(json.dumps(body, indent=2), encoding="utf-8")
        return vault_revision(body)

    def write_imports(self, entries):
        self.config_path.write_text(
            json.dumps({"allow_host_resources": True, "resources": entries}),
            encoding="utf-8",
        )

    def import_at(self, revision, *, enabled=True):
        self.write_imports(
            [
                {
                    "name": NAME,
                    "revision": revision,
                    "enabled": enabled,
                    "imported_at": "2026-12-30T00:00:00+00:00",
                }
            ]
        )


@pytest.fixture
def vault(tmp_path, monkeypatch):
    return _Vault(tmp_path, monkeypatch)


class TestTheVaultLayerSuppliesTheDefinition:
    def test_an_import_pinned_to_the_computed_revision_resolves(self, vault):
        vault.import_at(vault.revision)
        result = resolve_resource(WS_ID, VAULT_RESOURCE_KIND, NAME)
        assert isinstance(result, ResolvedResource), result
        assert result.kind == VAULT_RESOURCE_KIND
        assert result.name == NAME
        assert result.definition["name"] == NAME
        assert result.revision == result.pinned_revision == vault.revision

    def test_the_vault_definition_is_read_on_every_call_never_copied(self, vault):
        vault.import_at(vault.revision)
        assert isinstance(resolve_resource(WS_ID, VAULT_RESOURCE_KIND, NAME), ResolvedResource)

        vault.write_definition(_body(runs={"argv": ["/bin/echo", "bye"], "cwd": "", "timeout": 30}))

        result = resolve_resource(WS_ID, VAULT_RESOURCE_KIND, NAME)
        assert isinstance(result, ResourceRefusal), "the definition is re-read, not copied"
        assert result.layer == LAYER_WORKSPACE_IMPORT_REVISION

    def test_a_definition_the_vault_does_not_hold_is_refused_at_the_vault_layer(self, vault):
        vault.import_at(vault.revision)
        vault.definition_path.unlink()
        result = resolve_resource(WS_ID, VAULT_RESOURCE_KIND, NAME)
        assert isinstance(result, ResourceRefusal)
        assert result.layer == LAYER_VAULT_DEFINITION

    def test_a_missing_vault_resources_directory_is_refused_at_the_vault_layer(self, vault):
        vault.import_at(vault.revision)
        vault.definition_path.unlink()
        vault.resources.rmdir()
        result = resolve_resource(WS_ID, VAULT_RESOURCE_KIND, NAME)
        assert isinstance(result, ResourceRefusal)
        assert result.layer == LAYER_VAULT_DEFINITION

    def test_an_ill_shaped_vault_definition_is_refused_at_the_vault_layer(self, vault):
        vault.import_at(vault.revision)
        vault.write_definition(_body(placement="container"))
        result = resolve_resource(WS_ID, VAULT_RESOURCE_KIND, NAME)
        assert isinstance(result, ResourceRefusal)
        assert result.layer == LAYER_VAULT_DEFINITION
        assert "placement" in result.message


class TestDriftRefusesWithTheDesignSentence:
    def test_a_changed_vault_body_refuses_the_pinned_import(self, vault):
        pinned = vault.revision
        vault.import_at(pinned)
        current = vault.write_definition(
            _body(runs={"argv": ["/bin/echo", "bye"], "cwd": "", "timeout": 30})
        )
        assert current != pinned

        result = resolve_resource(WS_ID, VAULT_RESOURCE_KIND, NAME)
        assert isinstance(result, ResourceRefusal)
        assert result.layer == LAYER_WORKSPACE_IMPORT_REVISION
        assert _drift_sentence(pinned, current) in result.message, result.message
        assert "field: revision" in result.message

    def test_a_prose_only_edit_does_not_break_the_pin(self, vault):
        pinned = vault.revision
        vault.import_at(pinned)
        same = vault.write_definition(
            _body(title="Hello, World!", description="reworded, reordered, reformatted")
        )
        assert same == pinned, "a wording edit must not force a re-import (ruling 2)"

        result = resolve_resource(WS_ID, VAULT_RESOURCE_KIND, NAME)
        assert isinstance(result, ResolvedResource), result
        assert result.revision == pinned

    def test_re_importing_clears_the_drift(self, vault):
        vault.import_at(vault.revision)
        current = vault.write_definition(
            _body(vocab={"greet": {"arguments": [], "argv": ["hi"]}})
        )
        assert isinstance(resolve_resource(WS_ID, VAULT_RESOURCE_KIND, NAME), ResourceRefusal)

        vault.import_at(current)
        result = resolve_resource(WS_ID, VAULT_RESOURCE_KIND, NAME)
        assert isinstance(result, ResolvedResource), result
        assert result.pinned_revision == result.revision == current


class TestDisabledAndNotImportedAreDistinct:
    def test_a_disabled_import_is_refused_as_disabled(self, vault):
        vault.import_at(vault.revision, enabled=False)
        result = resolve_resource(WS_ID, VAULT_RESOURCE_KIND, NAME)
        assert isinstance(result, ResourceRefusal)
        assert result.layer == LAYER_WORKSPACE_IMPORT_DISABLED
        assert DISABLED in result.message, result.message

    def test_an_absent_import_is_refused_as_not_imported(self, vault):
        vault.write_imports([])
        result = resolve_resource(WS_ID, VAULT_RESOURCE_KIND, NAME)
        assert isinstance(result, ResourceRefusal)
        assert result.layer == LAYER_WORKSPACE_IMPORT
        assert NOT_IMPORTED in result.message, result.message

    def test_the_two_messages_are_not_collapsed(self, vault):
        vault.import_at(vault.revision, enabled=False)
        disabled = resolve_resource(WS_ID, VAULT_RESOURCE_KIND, NAME)
        vault.write_imports([])
        not_imported = resolve_resource(WS_ID, VAULT_RESOURCE_KIND, NAME)
        assert disabled.layer != not_imported.layer
        assert NOT_IMPORTED not in disabled.message
        assert DISABLED not in not_imported.message


class TestTheImportReportMarksDrift:
    def test_a_matching_pin_is_reported_ok(self, vault):
        vault.import_at(vault.revision)
        report = resource_imports_report(WS_ID)
        assert len(report["imports"]) == 1, "the sweep must report exactly one import"
        row = report["imports"][0]
        assert row["status"] == STATUS_OK
        assert row["name"] == NAME
        assert row["kind"] == VAULT_RESOURCE_KIND
        assert row["revision"] == row["current_revision"] == vault.revision
        assert "reason" not in row

    def test_a_changed_definition_is_reported_dangling_revision_stale(self, vault):
        pinned = vault.revision
        vault.import_at(pinned)
        current = vault.write_definition(
            _body(runs={"argv": ["/bin/echo", "bye"], "cwd": "", "timeout": 30})
        )

        report = resource_imports_report(WS_ID)
        assert len(report["imports"]) == 1
        row = report["imports"][0]
        assert row["status"] == STATUS_DANGLING
        assert row["reason"] == REASON_REVISION_STALE
        assert row["revision"] == pinned
        assert row["current_revision"] == current
        assert _drift_sentence(pinned, current) in row["message"], row["message"]

    def test_re_importing_returns_the_row_to_ok(self, vault):
        vault.import_at(vault.revision)
        current = vault.write_definition(
            _body(needs={"env": [], "credentials": []})
        )
        assert resource_imports_report(WS_ID)["imports"][0]["status"] == STATUS_DANGLING

        vault.import_at(current)
        report = resource_imports_report(WS_ID)
        assert len(report["imports"]) == 1
        assert report["imports"][0]["status"] == STATUS_OK

    def test_a_malformed_entry_is_named_not_silently_skipped(self, vault):
        vault.write_imports(
            [{"name": NAME, "revision": None}, {"name": NAME, "revision": vault.revision}]
        )
        report = resource_imports_report(WS_ID)
        assert len(report["imports"]) == 1, "only the well-shaped import resolves"
        assert report["imports"][0]["status"] == STATUS_OK
        assert len(report["malformed"]) == 1, "the ill-shaped entry is named, not skipped"
        assert NAME in report["malformed"][0]
