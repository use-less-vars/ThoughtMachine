"""Contract 10 receipt 1 (define): a user-declared resource in the vault.

The contract row is ``docs/CONTRACTS.md`` "Contract 10" (:519), verdict GAP.
The design of record is ``docs/design/contract10-user-resources-2026-12-26.md``
and the rulings accepted 2026-12-26 fix the shape asserted here:

* ruling 1 -- ONE FILE PER RESOURCE at ``<vault>/resources/<name>.json``;
* ruling 2 -- the revision hashes the INVOCATION-RELEVANT SUBSET ONLY
  (schema_version, placement, runs, vocab, needs, workspace_switch,
  default_policy), so a prose edit does not force a re-import;
* ruling 5 -- a user resource may not shadow a built-in name;
* design 2.2 -- slice 1 is HOST placement only;
* design 2.5 / 2.6 -- ``needs.env`` NAMES (never values), and a definition
  cannot name a grain the catalog vocabulary does not have.

Every refusal names the definition file AND the offending FIELD, the shape
``thoughtmachine/resource_definitions/loader.py::_fail`` already has.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from thoughtmachine.user_resources import (
    REVISION_LENGTH,
    UserResourceInvalid,
    builtin_resource_names,
    definition_revision,
    load_user_resources,
    user_resources_dir,
    validate_definition,
)

GOOD_NAME = "hello_world"


def _valid_body(name: str = GOOD_NAME) -> dict:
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
        "needs": {"env": ["HELLO_WORLD_MODE"], "credentials": []},
        "workspace_switch": True,
        "default_policy": {},
    }


def _write(directory: Path, body: dict, stem: str | None = None) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{stem or body['name']}.json"
    path.write_text(json.dumps(body, indent=2), encoding="utf-8")
    return path


# ── the happy path (non-vacuity: a loaded definition is a real definition) ──


def test_a_well_formed_definition_loads_with_a_computed_revision(tmp_path):
    _write(tmp_path, _valid_body())
    defs = load_user_resources(tmp_path, builtin_names=())
    assert len(defs) == 1, "the sweep must load exactly the one definition written"
    defn = defs[GOOD_NAME]
    revision = defn["revision"]
    assert isinstance(revision, str)
    assert len(revision) == REVISION_LENGTH == 16
    assert all(c in "0123456789abcdef" for c in revision)


def test_load_returns_definitions_keyed_by_name_and_ordered(tmp_path):
    _write(tmp_path, _valid_body("zulu_resource"))
    _write(tmp_path, _valid_body("alpha_resource"))
    defs = load_user_resources(tmp_path, builtin_names=())
    assert list(defs) == ["alpha_resource", "zulu_resource"]


def test_the_vault_directory_is_the_resources_directory_under_the_vault():
    from thoughtmachine.vault import vault_root

    assert user_resources_dir() == Path(vault_root()) / "resources"


# ── revision: computed, never authored ────────────────────────────────────


def test_an_authored_revision_is_refused_naming_the_field(tmp_path):
    body = _valid_body()
    body["revision"] = "deadbeefdeadbeef"
    _write(tmp_path, body)
    with pytest.raises(UserResourceInvalid) as excinfo:
        load_user_resources(tmp_path, builtin_names=())
    message = str(excinfo.value)
    assert "revision" in message
    assert f"{GOOD_NAME}.json" in message


def test_revision_is_the_hash_of_the_invocation_subset_of_the_normalized_body():
    body = _valid_body()
    normalized = validate_definition(body, source=f"{GOOD_NAME}.json")
    assert definition_revision(normalized) == definition_revision(body)
    assert len(definition_revision(body)) == REVISION_LENGTH


def test_a_prose_edit_does_not_change_the_revision(tmp_path, tmpdir):
    first = tmp_path / "a"
    second = tmp_path / "b"
    _write(first, _valid_body())
    edited = _valid_body()
    edited["title"] = "A Completely Different Title"
    edited["description"] = "Reworded, and reordered, and reformatted."
    _write(second, edited)
    loaded_first = load_user_resources(first, builtin_names=())[GOOD_NAME]["revision"]
    loaded_second = load_user_resources(second, builtin_names=())[GOOD_NAME]["revision"]
    assert loaded_first == loaded_second, (
        "a wording edit must not force a re-import (ruling 2)"
    )


def test_file_formatting_and_key_order_do_not_change_the_revision(tmp_path):
    one = tmp_path / "one"
    two = tmp_path / "two"
    one.mkdir()
    two.mkdir()
    (one / f"{GOOD_NAME}.json").write_text(
        json.dumps(_valid_body(), indent=4, sort_keys=True), encoding="utf-8"
    )
    (two / f"{GOOD_NAME}.json").write_text(
        json.dumps(_valid_body(), separators=(",", ":")), encoding="utf-8"
    )
    assert (
        load_user_resources(one, builtin_names=())[GOOD_NAME]["revision"]
        == load_user_resources(two, builtin_names=())[GOOD_NAME]["revision"]
    )


def test_an_invocation_relevant_edit_changes_the_revision(tmp_path):
    base = tmp_path / "base"
    changed = tmp_path / "changed"
    _write(base, _valid_body())
    body = _valid_body()
    body["needs"] = {"env": ["HELLO_WORLD_MODE", "HELLO_WORLD_EXTRA"], "credentials": []}
    _write(changed, body)
    assert (
        load_user_resources(base, builtin_names=())[GOOD_NAME]["revision"]
        != load_user_resources(changed, builtin_names=())[GOOD_NAME]["revision"]
    )


# ── placement: host only in slice 1 ──────────────────────────────────────


@pytest.mark.parametrize("placement", ["container", "sandbox", "host-ish", "", None])
def test_a_placement_other_than_host_is_refused_naming_the_field(placement):
    body = _valid_body()
    body["placement"] = placement
    with pytest.raises(UserResourceInvalid) as excinfo:
        validate_definition(body, source=f"{GOOD_NAME}.json", builtin_names=())
    assert "placement" in str(excinfo.value)


# ── verb shape ───────────────────────────────────────────────────────────


def test_a_verb_argv_placeholder_naming_no_declared_argument_is_refused():
    body = _valid_body()
    body["vocab"]["greet"]["argv"] = ["{text}", "{missing}"]
    with pytest.raises(UserResourceInvalid) as excinfo:
        validate_definition(body, source=f"{GOOD_NAME}.json", builtin_names=())
    message = str(excinfo.value)
    assert "vocab.greet.argv" in message
    assert "missing" in message


def test_an_unbalanced_placeholder_is_refused_naming_the_field():
    body = _valid_body()
    body["vocab"]["greet"]["argv"] = ["{text"]
    with pytest.raises(UserResourceInvalid) as excinfo:
        validate_definition(body, source=f"{GOOD_NAME}.json", builtin_names=())
    assert "vocab.greet.argv" in str(excinfo.value)


def test_a_bad_argument_pattern_is_refused_naming_the_field():
    body = _valid_body()
    body["vocab"]["greet"]["arguments"][0]["pattern"] = "(unclosed"
    with pytest.raises(UserResourceInvalid) as excinfo:
        validate_definition(body, source=f"{GOOD_NAME}.json", builtin_names=())
    assert "vocab.greet.arguments" in str(excinfo.value)


def test_an_empty_vocab_is_refused_naming_the_field():
    body = _valid_body()
    body["vocab"] = {}
    with pytest.raises(UserResourceInvalid) as excinfo:
        validate_definition(body, source=f"{GOOD_NAME}.json", builtin_names=())
    assert "vocab" in str(excinfo.value)


def test_a_verb_name_that_is_not_a_slug_is_refused_naming_the_field():
    body = _valid_body()
    body["vocab"] = {"Not A Slug": body["vocab"]["greet"]}
    with pytest.raises(UserResourceInvalid) as excinfo:
        validate_definition(body, source=f"{GOOD_NAME}.json", builtin_names=())
    assert "vocab" in str(excinfo.value)


# ── runs ─────────────────────────────────────────────────────────────────


def test_runs_must_carry_a_non_empty_argv_of_strings():
    body = _valid_body()
    body["runs"]["argv"] = []
    with pytest.raises(UserResourceInvalid) as excinfo:
        validate_definition(body, source=f"{GOOD_NAME}.json", builtin_names=())
    assert "runs.argv" in str(excinfo.value)


def test_a_non_positive_timeout_is_refused_naming_the_field():
    body = _valid_body()
    body["runs"]["timeout"] = 0
    with pytest.raises(UserResourceInvalid) as excinfo:
        validate_definition(body, source=f"{GOOD_NAME}.json", builtin_names=())
    assert "runs.timeout" in str(excinfo.value)


# ── needs: names only, shaped like the port's own rule ───────────────────


def test_an_ill_shaped_env_name_is_refused_naming_the_field():
    body = _valid_body()
    body["needs"]["env"] = ["lowercase_name"]
    with pytest.raises(UserResourceInvalid) as excinfo:
        validate_definition(body, source=f"{GOOD_NAME}.json", builtin_names=())
    assert "needs.env" in str(excinfo.value)


def test_the_env_name_cap_is_the_ports_own_cap():
    from thoughtmachine import host_port

    from thoughtmachine.user_resources import ENV_NAME_CAP

    assert ENV_NAME_CAP == host_port.CREDENTIAL_NAME_CAP == 8


def test_more_env_names_than_the_cap_is_refused_naming_the_field():
    body = _valid_body()
    body["needs"]["env"] = [f"HELLO_WORLD_{index}" for index in range(9)]
    with pytest.raises(UserResourceInvalid) as excinfo:
        validate_definition(body, source=f"{GOOD_NAME}.json", builtin_names=())
    assert "needs.env" in str(excinfo.value)


def test_a_duplicate_credential_name_is_refused_naming_the_field():
    body = _valid_body()
    body["needs"]["credentials"] = ["HELLO_CRED", "HELLO_CRED"]
    with pytest.raises(UserResourceInvalid) as excinfo:
        validate_definition(body, source=f"{GOOD_NAME}.json", builtin_names=())
    assert "needs.credentials" in str(excinfo.value)


def test_an_unknown_needs_key_is_refused_naming_the_field():
    body = _valid_body()
    body["needs"]["resources"] = ["other_user_resource"]
    with pytest.raises(UserResourceInvalid) as excinfo:
        validate_definition(body, source=f"{GOOD_NAME}.json", builtin_names=())
    assert "needs.resources" in str(excinfo.value)


# ── closed vocabulary: no widening, no unknown keys, no shadowing ────────


def test_an_unknown_top_level_key_is_refused_naming_the_field():
    body = _valid_body()
    body["runs_tool"] = "HostSolverTool"
    with pytest.raises(UserResourceInvalid) as excinfo:
        validate_definition(body, source=f"{GOOD_NAME}.json", builtin_names=())
    assert "runs_tool" in str(excinfo.value)


def test_workspace_switch_must_be_a_bool_or_absent():
    for value in ("allow_host_resources", 1, "true"):
        body = _valid_body()
        body["workspace_switch"] = value
        with pytest.raises(UserResourceInvalid) as excinfo:
            validate_definition(body, source=f"{GOOD_NAME}.json", builtin_names=())
        assert "workspace_switch" in str(excinfo.value)


def test_default_policy_may_not_name_a_grain_the_catalog_lacks():
    from security.resource_catalog import RESOURCE_CATALOG

    assert len(RESOURCE_CATALOG) > 0, "the catalog must not be empty for this test"
    assert "made_up_grain" not in RESOURCE_CATALOG
    body = _valid_body()
    body["default_policy"] = {"made_up_grain": "allow"}
    with pytest.raises(UserResourceInvalid) as excinfo:
        validate_definition(body, source=f"{GOOD_NAME}.json", builtin_names=())
    assert "default_policy" in str(excinfo.value)


def test_default_policy_value_must_come_from_entry_policies():
    body = _valid_body()
    body["default_policy"] = {"host_bash": "always"}
    with pytest.raises(UserResourceInvalid) as excinfo:
        validate_definition(body, source=f"{GOOD_NAME}.json", builtin_names=())
    assert "default_policy" in str(excinfo.value)


def test_builtin_resource_names_reads_the_shipped_set():
    names = builtin_resource_names()
    assert len(names) >= 12, f"the shipped set is 12+ names, measured {len(names)}"
    assert "host_bash" in names and "ee_solver" in names


def test_a_definition_shadowing_a_builtin_name_is_refused(tmp_path):
    _write(tmp_path, _valid_body("host_bash"))
    with pytest.raises(UserResourceInvalid) as excinfo:
        load_user_resources(tmp_path, builtin_names=("host_bash", "ee_solver"))
    message = str(excinfo.value)
    assert "name" in message
    assert "host_bash" in message


# ── one file per resource: the stem IS the name ──────────────────────────


def test_a_file_stem_that_disagrees_with_the_declared_name_is_refused(tmp_path):
    _write(tmp_path, _valid_body("declared_name"), stem="file_stem")
    with pytest.raises(UserResourceInvalid) as excinfo:
        load_user_resources(tmp_path, builtin_names=())
    message = str(excinfo.value)
    assert "name" in message
    assert "file_stem" in message


def test_a_slug_name_is_enforced():
    body = _valid_body()
    body["name"] = "Not A Slug"
    with pytest.raises(UserResourceInvalid) as excinfo:
        validate_definition(body, source="x.json", builtin_names=())
    assert "name" in str(excinfo.value)


# ── fail closed: never an empty registry ─────────────────────────────────


def test_a_missing_directory_is_refused(tmp_path):
    missing = tmp_path / "nope"
    with pytest.raises(UserResourceInvalid) as excinfo:
        load_user_resources(missing, builtin_names=())
    assert "directory" in str(excinfo.value)


def test_an_empty_directory_is_refused(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(UserResourceInvalid) as excinfo:
        load_user_resources(empty, builtin_names=())
    assert "directory" in str(excinfo.value)


def test_a_file_that_is_not_json_is_refused_naming_the_file(tmp_path):
    bad = tmp_path / f"{GOOD_NAME}.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(UserResourceInvalid) as excinfo:
        load_user_resources(tmp_path, builtin_names=())
    assert f"{GOOD_NAME}.json" in str(excinfo.value)
