"""The one-file-per-resource definitions reproduce today's constants EXACTLY.

``thoughtmachine/resource_definitions/*.json`` is the single source of truth for
the resource/permission vocabulary (design §1.2/§1.6).  Until
``security/resource_catalog.py`` is rewired to READ the generated views
(slice 1b) both statements exist, so this file pins them against each other:
the loader's views must equal the literal constants in
``security.resource_catalog`` -- same keys, same values, same Python types
(``container``'s values are REAL booleans, the ceiling views are tuples, the
session-value lists are lists), same order inside a value, and the resource-key
order the definitions declare in their ``order`` field.

The second half pins the fail-closed rules: every refusal is tried on a COPY of
the definitions directory in ``tmp_path`` -- the real directory is never
mutated -- and each refusal must name the offending FIELD.
"""

import json
import shutil
import sys
from pathlib import Path

# Add project root so that imports work (same pattern as sibling tests).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

from thoughtmachine.resource_definitions import loader
from security import resource_catalog as rc


#: The RULED display order of the permission resources, transcribed LITERALLY
#: (the same list as ``tests/test_entry_policy_vocab_n1.py::RESOURCE_ORDER``).
RESOURCE_ORDER = [
    "git",
    "filesystem",
    "container",
    "network",
    "host_bash",
    "ee_solver",
    "mcp",
    "ci",
    "credential",
    "visual",
]

#: Display-only catalog rows: no grant vocabulary, so they appear in NONE of the
#: four permission views.  Their ``order`` only keeps the registry total-ordered.
DISPLAY_ONLY = ["tty", "jtag"]


@pytest.fixture(scope="module")
def defs():
    """The real definitions, loaded ONCE (no tool declarations: rule 4 skipped)."""
    return loader.load_definitions()


# ── ORDER ────────────────────────────────────────────────────────────────────


def test_registry_order_is_the_declared_order_not_alphabetical(defs):
    assert list(defs) == RESOURCE_ORDER + DISPLAY_ONLY
    assert list(defs) != sorted(defs), "a definition order must be declared, not alphabetical"
    orders = [defn["order"] for defn in defs.values()]
    assert orders == sorted(orders)
    assert len(set(orders)) == len(orders), "two definitions share an order"
    assert all(type(o) is int for o in orders)


# ── PARITY: the views equal today's constants ────────────────────────────────


def test_resource_catalog_view_equals_resource_catalog(defs):
    view = loader.resource_catalog_view(defs)
    assert view == rc.RESOURCE_CATALOG
    assert list(view) == RESOURCE_ORDER
    # NOTE: ``security.resource_catalog.RESOURCE_CATALOG`` is written in its own
    # historical insertion order (``mcp`` before ``host_bash``, ``ee_solver``
    # last); no consumer orders on it, so only the KEY SET is pinned here.  The
    # DEFINITIONS carry the ruled display order, and this view (like every
    # other view) reports THAT order.
    assert sorted(view) == sorted(rc.RESOURCE_CATALOG)
    # ``container`` is the boolean grain: real bools, in order, never strings.
    assert [type(v) for v in view["container"]] == [bool, bool]
    assert [type(v) for v in view["container"]] == [type(v) for v in rc.RESOURCE_CATALOG["container"]]
    for name, values in view.items():
        assert isinstance(values, list), name
        assert values == list(values), name


def test_entry_vocab_view_equals_entry_vocab_including_key_order(defs):
    view = loader.entry_vocab_view(defs)
    assert view == rc.ENTRY_VOCAB
    assert list(view) == list(rc.ENTRY_VOCAB) == RESOURCE_ORDER
    for name, entries in view.items():
        assert list(entries) == list(rc.ENTRY_VOCAB[name]), name
        for entry, meta in entries.items():
            assert set(meta) == {"label", "ask_meaningful"}, f"{name}:{entry}"
            assert type(meta["ask_meaningful"]) is bool, f"{name}:{entry}"


def test_workspace_ceiling_vocab_view_equals_ceiling_vocab(defs):
    view = loader.workspace_ceiling_vocab_view(defs)
    assert view == rc.WORKSPACE_CEILING_VOCAB
    assert list(view) == [name for name in RESOURCE_ORDER if name in view]
    for name, vocab in view.items():
        assert isinstance(vocab, tuple), name
        assert vocab == rc.WORKSPACE_CEILING_VOCAB[name], name


def test_workspace_ceiling_allow_tokens_view_equals_allow_tokens(defs):
    view = loader.workspace_ceiling_allow_tokens_view(defs)
    assert view == rc.WORKSPACE_CEILING_ALLOW_TOKENS
    assert list(view) == [name for name in RESOURCE_ORDER if name in view]
    for name, tokens in view.items():
        assert isinstance(tokens, tuple), name
        assert tokens == rc.WORKSPACE_CEILING_ALLOW_TOKENS[name], name


def test_deny_entries_view_equals_deny_entries(defs):
    view = loader.deny_entries_view(defs)
    assert view == {resource: rc._deny_entries(resource) for resource in rc.ENTRY_VOCAB}
    assert list(view) == list(rc.ENTRY_VOCAB)
    for resource, entries in view.items():
        assert list(entries) == list(rc.ENTRY_VOCAB[resource]), resource


def test_entry_policies_match(defs):
    assert loader.ENTRY_POLICIES == rc.ENTRY_POLICIES
    assert loader.ENTRY_POLICIES == ("deny", "ask", "allow")


def test_no_display_only_resource_reaches_any_view(defs):
    for view in (
        loader.resource_catalog_view(defs),
        loader.entry_vocab_view(defs),
        loader.workspace_ceiling_vocab_view(defs),
        loader.workspace_ceiling_allow_tokens_view(defs),
        loader.deny_entries_view(defs),
    ):
        for name in DISPLAY_ONLY:
            assert name not in view


# ── FAIL-CLOSED (always on a COPY of the definitions directory) ──────────────


def _copy_defs(tmp_path) -> Path:
    """Copy the real definitions directory; returns the copy's path."""
    dst = tmp_path / "resource_definitions"
    dst.mkdir()
    for src in sorted(loader.DEFINITIONS_DIR.glob("*.json")):
        shutil.copy2(src, dst / src.name)
    return dst


def _mutate(directory: Path, name: str, mutate) -> None:
    path = directory / f"{name}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    mutate(data)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def test_missing_definitions_directory_refuses(tmp_path):
    with pytest.raises(loader.DefinitionInvalid, match="directory"):
        loader.load_definitions(tmp_path / "does_not_exist")


def test_empty_definitions_directory_refuses(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(loader.DefinitionInvalid, match="no \\*\\.json"):
        loader.load_definitions(empty)


def test_missing_definition_file_never_fabricates_a_resource(tmp_path):
    """A deleted file drops the resource from EVERY view -- no default is invented."""
    copy = _copy_defs(tmp_path)
    (copy / "host_bash.json").unlink()
    partial = loader.load_definitions(copy)
    assert "host_bash" not in partial
    assert list(partial) == [n for n in RESOURCE_ORDER if n != "host_bash"] + DISPLAY_ONLY
    assert "host_bash" not in loader.resource_catalog_view(partial)
    assert "host_bash" not in loader.entry_vocab_view(partial)
    assert "host_bash" not in loader.workspace_ceiling_vocab_view(partial)
    assert "host_bash" not in loader.workspace_ceiling_allow_tokens_view(partial)
    assert "host_bash" not in loader.deny_entries_view(partial)


def test_definition_missing_a_required_field_refuses(tmp_path):
    copy = _copy_defs(tmp_path)
    _mutate(copy, "git", lambda d: d.pop("entries"))
    with pytest.raises(loader.DefinitionInvalid, match=r"git\.json: entries:"):
        loader.load_definitions(copy)


def test_unknown_schema_version_refuses(tmp_path):
    copy = _copy_defs(tmp_path)
    _mutate(copy, "visual", lambda d: d.update(schema_version=2))
    with pytest.raises(loader.DefinitionInvalid, match=r"visual\.json: schema_version:"):
        loader.load_definitions(copy)


def test_bad_needs_credentials_name_refuses(tmp_path):
    copy = _copy_defs(tmp_path)
    _mutate(copy, "git", lambda d: d.update(needs={"credentials": ["not-an-env-name"]}))
    with pytest.raises(loader.DefinitionInvalid, match=r"git\.json: needs\.credentials:"):
        loader.load_definitions(copy)


def test_the_credential_name_regex_is_the_ports_regex():
    """R1-2 ruling 3: import is a REGEX rule -- the same one the port uses."""
    import thoughtmachine.host_port as host_port

    assert loader.CREDENTIAL_NAME_RE.pattern == host_port._CREDENTIAL_ENV_KEY.pattern


def test_credential_existence_is_never_checked_at_import(tmp_path):
    """A name matching the regex is admitted whether or not the vault has it.

    Existence is a CALL-TIME refusal (the port's ``CredentialError``): this
    loader reads no vault, so ``load_definitions`` takes no vault data at all.
    """
    assert "vault_credential_names" not in loader.load_definitions.__code__.co_varnames
    copy = _copy_defs(tmp_path)
    _mutate(copy, "git", lambda d: d.update(needs={"credentials": ["SOME_TOKEN"]}))
    assert loader.load_definitions(copy)["git"]["needs"]["credentials"] == ["SOME_TOKEN"]


def test_shipped_ee_solver_declares_an_empty_credential_list():
    defs = loader.load_definitions()
    assert defs["ee_solver"]["needs"] == {"credentials": []}


def test_unknown_needs_key_refuses(tmp_path):
    copy = _copy_defs(tmp_path)
    _mutate(copy, "git", lambda d: d.update(needs={"credentials": [], "tokens": []}))
    with pytest.raises(loader.DefinitionInvalid, match=r"git\.json: needs: unknown key\(s\)"):
        loader.load_definitions(copy)


def test_duplicate_credential_name_refuses(tmp_path):
    copy = _copy_defs(tmp_path)
    _mutate(
        copy, "git",
        lambda d: d.update(needs={"credentials": ["SOME_TOKEN", "SOME_TOKEN"]}),
    )
    with pytest.raises(loader.DefinitionInvalid, match="duplicate credential name 'SOME_TOKEN'"):
        loader.load_definitions(copy)


@pytest.mark.parametrize("bad", [{}, "", 0])
def test_a_non_list_needs_credentials_refuses(tmp_path, bad):
    copy = _copy_defs(tmp_path)
    _mutate(copy, "git", lambda d: d.update(needs={"credentials": bad}))
    with pytest.raises(loader.DefinitionInvalid, match=r"git\.json: needs\.credentials:"):
        loader.load_definitions(copy)


def test_display_only_definition_carrying_entries_refuses(tmp_path):
    copy = _copy_defs(tmp_path)
    _mutate(copy, "tty", lambda d: d.update(entries=[{"name": "use", "label": "use a tty"}]))
    with pytest.raises(loader.DefinitionInvalid, match=r"tty\.json: entries:"):
        loader.load_definitions(copy)


def test_ask_on_an_ask_meaningful_false_entry_refuses(tmp_path):
    copy = _copy_defs(tmp_path)
    _mutate(copy, "container", lambda d: d.update(default_policy={"use": "ask"}))
    with pytest.raises(loader.DefinitionInvalid, match=r"container\.json: default_policy\.use:"):
        loader.load_definitions(copy)


def test_duplicate_order_refuses(tmp_path):
    copy = _copy_defs(tmp_path)
    _mutate(copy, "ci", lambda d: d.update(order=0))  # collides with git.json
    with pytest.raises(loader.DefinitionInvalid, match=r"\.json: order: duplicate order 0"):
        loader.load_definitions(copy)


def test_missing_order_refuses(tmp_path):
    copy = _copy_defs(tmp_path)
    _mutate(copy, "ci", lambda d: d.pop("order"))
    with pytest.raises(loader.DefinitionInvalid, match=r"ci\.json: order:"):
        loader.load_definitions(copy)


@pytest.mark.parametrize("bad", ["3", 3.5, True, None])
def test_non_integer_order_refuses(tmp_path, bad):
    copy = _copy_defs(tmp_path)
    _mutate(copy, "ci", lambda d: d.update(order=bad))
    with pytest.raises(loader.DefinitionInvalid, match=r"ci\.json: order:"):
        loader.load_definitions(copy)


def test_deny_map_ignores_a_declared_default_policy(tmp_path):
    """``deny_entries_view`` is a PURE deny map -- never merged with ``default_policy``.

    It is the explicit fail-closed fallback (``_deny_entries``), reached when a
    grant is unreadable; folding a declared ``default_policy`` of ``allow`` (or
    ``ask``) into it would turn that fallback into a WIDENING table.
    """
    copy = _copy_defs(tmp_path)
    _mutate(copy, "git", lambda d: d.update(default_policy={"read": "allow"}))
    view = loader.deny_entries_view(loader.load_definitions(copy))
    expected = rc._deny_entries("git")
    assert view["git"] == expected
    assert set(expected.values()) == {"deny"}
    assert list(view["git"]) == list(rc.ENTRY_VOCAB["git"])


# ── FAIL-CLOSED: the ``legacy`` block the generated views read ────────────────
#
# ``resource_catalog_view``, ``workspace_ceiling_vocab_view`` and
# ``workspace_ceiling_allow_tokens_view`` index ``defn["legacy"]`` directly, so
# a malformed block must be a NAMED refusal at load time, never a KeyError (or
# a silently dropped row) at import.


def test_missing_legacy_block_refuses(tmp_path):
    copy = _copy_defs(tmp_path)
    _mutate(copy, "git", lambda d: d.pop("legacy"))
    with pytest.raises(loader.DefinitionInvalid, match=r"git\.json: legacy:"):
        loader.load_definitions(copy)


@pytest.mark.parametrize("bad", [None, "banned", [], 3, True])
def test_non_object_legacy_block_refuses(tmp_path, bad):
    copy = _copy_defs(tmp_path)
    _mutate(copy, "git", lambda d: d.update(legacy=bad))
    with pytest.raises(loader.DefinitionInvalid, match=r"git\.json: legacy:"):
        loader.load_definitions(copy)


def test_unknown_key_in_legacy_block_refuses(tmp_path):
    copy = _copy_defs(tmp_path)
    _mutate(copy, "git", lambda d: d["legacy"].update(levels={"read": "read"}))
    with pytest.raises(loader.DefinitionInvalid, match=r"git\.json: legacy: unknown key"):
        loader.load_definitions(copy)


def test_legacy_block_without_session_values_refuses(tmp_path):
    copy = _copy_defs(tmp_path)
    _mutate(copy, "git", lambda d: d["legacy"].pop("session_values"))
    with pytest.raises(loader.DefinitionInvalid, match=r"git\.json: legacy\.session_values:"):
        loader.load_definitions(copy)


@pytest.mark.parametrize("bad", [[], "banned", {"read": "read"}, 3, None])
def test_legacy_session_values_must_be_a_non_empty_list(tmp_path, bad):
    copy = _copy_defs(tmp_path)
    _mutate(copy, "git", lambda d: d["legacy"].update(session_values=bad))
    with pytest.raises(loader.DefinitionInvalid, match=r"git\.json: legacy\.session_values:"):
        loader.load_definitions(copy)


def test_legacy_session_values_blank_string_refuses(tmp_path):
    copy = _copy_defs(tmp_path)
    _mutate(copy, "git", lambda d: d["legacy"].update(session_values=["read", "  "]))
    with pytest.raises(loader.DefinitionInvalid, match=r"git\.json: legacy\.session_values\[1\]:"):
        loader.load_definitions(copy)


@pytest.mark.parametrize("bad", [1, 0, 3.5, None, {}, []])
def test_legacy_session_value_that_is_neither_string_nor_bool_refuses(tmp_path, bad):
    """``1``/``0`` are REFUSED: the boolean grain wants REAL booleans."""
    copy = _copy_defs(tmp_path)
    _mutate(copy, "git", lambda d: d["legacy"].update(session_values=["read", bad]))
    with pytest.raises(
        loader.DefinitionInvalid,
        match=r"git\.json: legacy\.session_values\[1\]: .*must be a string or a real boolean",
    ):
        loader.load_definitions(copy)


def test_duplicate_legacy_session_value_refuses(tmp_path):
    copy = _copy_defs(tmp_path)
    _mutate(copy, "git", lambda d: d["legacy"].update(session_values=["read", "write", "read"]))
    with pytest.raises(
        loader.DefinitionInvalid,
        match=r"git\.json: legacy\.session_values\[2\]: duplicate legacy level value",
    ):
        loader.load_definitions(copy)


def test_duplicate_boolean_legacy_session_value_refuses(tmp_path):
    copy = _copy_defs(tmp_path)
    _mutate(copy, "container", lambda d: d["legacy"].update(session_values=[True, False, True]))
    with pytest.raises(
        loader.DefinitionInvalid,
        match=r"container\.json: legacy\.session_values\[2\]: duplicate legacy level value",
    ):
        loader.load_definitions(copy)


def test_legacy_block_without_ceiling_refuses(tmp_path):
    copy = _copy_defs(tmp_path)
    _mutate(copy, "git", lambda d: d["legacy"].pop("ceiling"))
    with pytest.raises(loader.DefinitionInvalid, match=r"git\.json: legacy\.ceiling:"):
        loader.load_definitions(copy)


@pytest.mark.parametrize("bad", [None, "write", [], True])
def test_non_object_legacy_ceiling_refuses(tmp_path, bad):
    copy = _copy_defs(tmp_path)
    _mutate(copy, "git", lambda d: d["legacy"].update(ceiling=bad))
    with pytest.raises(loader.DefinitionInvalid, match=r"git\.json: legacy\.ceiling:"):
        loader.load_definitions(copy)


def test_unknown_key_in_legacy_ceiling_refuses(tmp_path):
    copy = _copy_defs(tmp_path)
    _mutate(copy, "git", lambda d: d["legacy"]["ceiling"].update(tokens=["write"]))
    with pytest.raises(loader.DefinitionInvalid, match=r"git\.json: legacy\.ceiling: unknown key"):
        loader.load_definitions(copy)


def test_legacy_ceiling_without_a_vocab_key_refuses(tmp_path):
    """``vocab`` may be ``null`` but the key must be DECLARED, never defaulted."""
    copy = _copy_defs(tmp_path)
    _mutate(copy, "git", lambda d: d["legacy"]["ceiling"].pop("vocab"))
    with pytest.raises(loader.DefinitionInvalid, match=r"git\.json: legacy\.ceiling\.vocab:"):
        loader.load_definitions(copy)


def test_legacy_ceiling_null_vocab_is_legal(tmp_path):
    """A boolean-only ceiling (``container``) declares ``vocab: null``."""
    copy = _copy_defs(tmp_path)
    _mutate(copy, "container", lambda d: d["legacy"]["ceiling"].update(vocab=None))
    defs = loader.load_definitions(copy)
    assert "container" not in loader.workspace_ceiling_vocab_view(defs)
    assert defs["container"]["legacy"]["ceiling"]["allow_tokens"]


@pytest.mark.parametrize("bad", [[], "write", {"write": True}, 3])
def test_legacy_ceiling_vocab_must_be_a_non_empty_list(tmp_path, bad):
    copy = _copy_defs(tmp_path)
    _mutate(copy, "git", lambda d: d["legacy"]["ceiling"].update(vocab=bad))
    with pytest.raises(loader.DefinitionInvalid, match=r"git\.json: legacy\.ceiling\.vocab:"):
        loader.load_definitions(copy)


@pytest.mark.parametrize("bad", [["   "], [3], ["write", "write"], ["write", None]])
def test_legacy_ceiling_vocab_bad_token_refuses(tmp_path, bad):
    copy = _copy_defs(tmp_path)
    _mutate(copy, "git", lambda d: d["legacy"]["ceiling"].update(vocab=bad))
    with pytest.raises(loader.DefinitionInvalid, match=r"git\.json: legacy\.ceiling\.vocab\["):
        loader.load_definitions(copy)


def test_legacy_ceiling_without_allow_tokens_refuses(tmp_path):
    copy = _copy_defs(tmp_path)
    _mutate(copy, "git", lambda d: d["legacy"]["ceiling"].pop("allow_tokens"))
    with pytest.raises(
        loader.DefinitionInvalid, match=r"git\.json: legacy\.ceiling\.allow_tokens:"
    ):
        loader.load_definitions(copy)


@pytest.mark.parametrize("bad", [[], "write", {k: True for k in ("write",)}, [""], ["write", "write"]])
def test_legacy_ceiling_allow_tokens_bad_value_refuses(tmp_path, bad):
    copy = _copy_defs(tmp_path)
    _mutate(copy, "git", lambda d: d["legacy"]["ceiling"].update(allow_tokens=bad))
    with pytest.raises(loader.DefinitionInvalid, match=r"git\.json: legacy\.ceiling\.allow_tokens"):
        loader.load_definitions(copy)
