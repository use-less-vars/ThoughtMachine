"""Contract 10 receipt 2 (import): a workspace imports a user resource BY REFERENCE.

The contract row is ``docs/CONTRACTS.md`` "Contract 10" (:519), verdict GAP/PARTIAL;
receipt 1 (define) landed in ``thoughtmachine/user_resources.py``.  This module is
the receipt for the SECOND step of the ladder, and it asserts the plan's own
acceptance list (.thoughtmachine/working_docs/contract10-slice1-plan-2026-12-30.md,
section 5, row 2):

* the import RECORDS ``{"name", "revision", "enabled"}`` under the workspace
  ``config.json`` key ``resources`` -- the key ``tools/resource_registry.py``
  already reads (``WORKSPACE_CONFIG_KEY``) -- and copies NO definition body;
* an unknown definition, a stale (or missing) revision pin, an unresolvable
  credential name and a badly shaped verb each REFUSE, naming the offending
  field, and leave the workspace ``config.json`` BYTE-IDENTICAL;
* a prose edit (title/description) changes nothing that the pin compares, so it
  does not force a re-import (ruling 2, asserted against the real hash).

Every refusal names file and field, the shape slice 1's
``UserResourceInvalid`` already has.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from thoughtmachine.user_resources import (
    REVISION_LENGTH,
    UserResourceInvalid,
    definition_revision,
    load_user_resources,
)
from thoughtmachine.user_resource_references import (
    USER_RESOURCE_REFERENCES_KEY,
    UserResourceReferenceInvalid,
    import_user_resource,
    load_resource_references,
    resource_entries,
)

GOOD_NAME = "hello_world"
CREDENTIAL_NAME = "DEPLOY_TOKEN"


def _body(name: str = GOOD_NAME) -> dict:
    """A minimal well-formed user resource: one host command, one verb."""
    return {
        "schema_version": 1,
        "name": name,
        "title": "Hello World",
        "description": "A hand-authored test resource.",
        "placement": "host",
        "runs": {"argv": ["/bin/echo"], "cwd": "", "timeout": 30},
        "vocab": {
            "greet": {
                "arguments": [
                    {"name": "text", "required": True, "pattern": r"[\w ]{1,64}"}
                ],
                "argv": ["{text}"],
            }
        },
        "needs": {"env": ["HELLO_WORLD_MODE"], "credentials": [CREDENTIAL_NAME]},
        "workspace_switch": True,
        "default_policy": {},
    }


def _write_defs(directory: Path, body: dict) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{body['name']}.json"
    path.write_text(json.dumps(body, indent=2), encoding="utf-8")
    return path


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """A vault ``resources`` dir plus a workspace ``config.json`` with neighbours.

    The config carries unrelated keys (``permissions``, ``credential_references``)
    so "the import preserved the rest of the file" is a real assertion, not a
    tautology on a file the import itself created.
    """
    defs = tmp_path / "vault" / "resources"
    _write_defs(defs, _body())
    config_dir = tmp_path / "vault" / "workspaces" / "ws1"
    config_dir.mkdir(parents=True)
    config_path = config_dir / "config.json"
    config_path.write_text(
        json.dumps(
            {
                "permissions": {"host": "ask"},
                "credential_references": [
                    {"name": CREDENTIAL_NAME, "imported_at": "2026-12-30T00:00:00+00:00"}
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    from thoughtmachine import user_resource_references as module

    monkeypatch.setattr(module, "_config_path", lambda workspace_id: config_path)
    monkeypatch.setattr(
        module,
        "credential_location",
        lambda workspace_id, name: (
            ("workspace", None) if name == CREDENTIAL_NAME else (None, f"credential '{name}' not found")
        ),
    )
    return {
        "defs": defs,
        "config_path": config_path,
        "bytes": config_path.read_bytes(),
        "revision": load_user_resources(defs, builtin_names=())[GOOD_NAME]["revision"],
    }


def _import(workspace, **kwargs):
    return import_user_resource(
        "ws1",
        kwargs.pop("name", GOOD_NAME),
        kwargs.pop("revision", workspace["revision"]),
        directory=workspace["defs"],
        builtin_names=(),
        **kwargs,
    )


# ── the happy path: the reference is recorded, nothing is copied ──────────────


def test_import_stores_name_revision_and_enabled_under_the_resources_key(workspace):
    entry = _import(workspace)
    assert entry["name"] == GOOD_NAME
    assert entry["revision"] == workspace["revision"]
    assert len(entry["revision"]) == REVISION_LENGTH
    assert entry["enabled"] is True

    stored = json.loads(workspace["config_path"].read_text(encoding="utf-8"))
    entries = stored[USER_RESOURCE_REFERENCES_KEY]
    assert len(entries) == 1, "the import must record exactly one reference"
    assert entries[0]["name"] == GOOD_NAME
    assert entries[0]["revision"] == workspace["revision"]
    assert entries[0]["enabled"] is True
    # No definition body is copied: an import is a REFERENCE.
    assert "vocab" not in json.dumps(stored), "an import must not copy the body"


def test_import_preserves_every_other_key_of_the_workspace_config(workspace):
    _import(workspace)
    stored = json.loads(workspace["config_path"].read_text(encoding="utf-8"))
    assert stored["permissions"] == {"host": "ask"}
    assert [row["name"] for row in stored["credential_references"]] == [CREDENTIAL_NAME]


def test_import_with_enabled_false_stores_the_disabled_reference(workspace):
    entry = _import(workspace, enabled=False)
    assert entry["enabled"] is False
    stored = json.loads(workspace["config_path"].read_text(encoding="utf-8"))
    assert stored[USER_RESOURCE_REFERENCES_KEY][0]["enabled"] is False


def test_re_importing_the_same_revision_rewrites_nothing(workspace):
    _import(workspace)
    after_first = workspace["config_path"].read_bytes()
    _import(workspace)
    assert workspace["config_path"].read_bytes() == after_first, (
        "a repeated import of the same pin must not rewrite the file"
    )
    stored = json.loads(after_first.decode("utf-8"))
    assert len(stored[USER_RESOURCE_REFERENCES_KEY]) == 1


def test_a_prose_edit_does_not_make_the_pin_stale(workspace, tmp_path):
    _import(workspace)
    edited = _body()
    edited["title"] = "A Completely Different Title"
    edited["description"] = "Reworded."
    other = tmp_path / "vault2" / "resources"
    _write_defs(other, edited)
    current = load_user_resources(other, builtin_names=())[GOOD_NAME]["revision"]
    assert current == workspace["revision"]
    assert definition_revision(edited) == workspace["revision"]


# ── refusals: each names the field, each leaves config.json byte-identical ────


def test_an_unknown_definition_is_refused_naming_name(workspace):
    with pytest.raises(UserResourceReferenceInvalid) as excinfo:
        _import(workspace, name="not_defined")
    message = str(excinfo.value)
    assert "name" in message
    assert "not_defined" in message
    assert workspace["config_path"].read_bytes() == workspace["bytes"]


def test_a_stale_revision_pin_is_refused_naming_revision(workspace):
    with pytest.raises(UserResourceInvalid) as excinfo:
        _import(workspace, revision="0" * REVISION_LENGTH)
    message = str(excinfo.value)
    assert "revision" in message
    assert workspace["revision"] in message, "the refusal names the CURRENT revision"
    assert "re-import" in message
    assert workspace["config_path"].read_bytes() == workspace["bytes"]


def test_a_missing_revision_pin_is_refused_naming_revision(workspace):
    with pytest.raises(UserResourceInvalid) as excinfo:
        _import(workspace, revision=None)
    message = str(excinfo.value)
    assert "revision" in message
    assert workspace["config_path"].read_bytes() == workspace["bytes"]


def test_an_unresolvable_credential_name_is_refused_naming_the_field(workspace):
    _write_defs(
        workspace["defs"],
        {**_body(), "needs": {"env": [], "credentials": ["NO_SUCH_CREDENTIAL"]}},
    )
    # The rewrite changes ``needs``, so it changes the computed revision: pin the
    # CURRENT one, so the refusal under test is the credential check and not the
    # revision pin.
    current = load_user_resources(workspace["defs"], builtin_names=())[GOOD_NAME]["revision"]
    with pytest.raises(UserResourceInvalid) as excinfo:
        _import(workspace, revision=current)
    message = str(excinfo.value)
    assert "needs.credentials" in message
    assert "NO_SUCH_CREDENTIAL" in message
    assert workspace["config_path"].read_bytes() == workspace["bytes"]


def test_a_bad_verb_shape_is_refused_naming_the_field(workspace):
    bad = _body()
    bad["vocab"]["greet"]["argv"] = ["{not_declared}"]
    _write_defs(workspace["defs"], bad)
    with pytest.raises(UserResourceInvalid) as excinfo:
        _import(workspace, revision="1" * REVISION_LENGTH)
    message = str(excinfo.value)
    assert "vocab.greet.argv" in message
    assert workspace["config_path"].read_bytes() == workspace["bytes"]


def test_an_unwritable_config_directory_is_refused_and_names_the_path(workspace, tmp_path):
    from thoughtmachine import user_resource_references as module

    blocker = tmp_path / "not_a_dir"
    blocker.write_text("x", encoding="utf-8")
    module._config_path = lambda workspace_id: blocker / "config.json"
    with pytest.raises(UserResourceReferenceInvalid) as excinfo:
        _import(workspace)
    assert "config.json" in str(excinfo.value)


# ── the reader: what the ladder will read, fail-closed ───────────────────────


def test_load_resource_references_returns_the_stored_entries(workspace):
    _import(workspace)
    entries, reason = load_resource_references("ws1")
    assert reason is None
    assert len(entries) == 1
    assert entries[0]["name"] == GOOD_NAME
    assert entries[0]["revision"] == workspace["revision"]
    assert entries[0]["enabled"] is True


def test_an_unreadable_config_is_reported_fail_closed(workspace):
    workspace["config_path"].write_text("{ this is not json", encoding="utf-8")
    entries, reason = load_resource_references("ws1")
    assert entries == []
    assert reason and "not readable JSON" in reason


def test_resource_entries_normalises_bare_names_and_drops_junk():
    entries = resource_entries(
        ["bare_name", {"name": "pinned", "revision": "abc", "enabled": False}, 7]
    )
    assert [entry["name"] for entry in entries] == ["bare_name", "pinned"]
    assert entries[0]["revision"] is None
    assert entries[0]["enabled"] is True
    assert entries[1]["enabled"] is False
