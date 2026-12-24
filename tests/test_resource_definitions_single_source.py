"""The one-file-per-resource definitions reproduce today's constants EXACTLY.

``agent/config/resource_definitions/*.json`` is the single source of truth for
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

from agent.config.resource_definitions import loader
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
        loader.load_definitions(copy, vault_credential_names=["SOME_TOKEN"])


def test_credential_name_absent_from_the_vault_refuses(tmp_path):
    copy = _copy_defs(tmp_path)
    _mutate(copy, "git", lambda d: d.update(needs={"credentials": ["SOME_TOKEN"]}))
    with pytest.raises(loader.DefinitionInvalid, match="not present in the vault"):
        loader.load_definitions(copy, vault_credential_names=["OTHER_TOKEN"])
    # ... and an unverifiable name (no vault list supplied) is refused too.
    with pytest.raises(loader.DefinitionInvalid, match="cannot be verified"):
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


def test_default_policy_overrides_the_deny_map(tmp_path):
    """``deny_entries_view`` is the deny map MERGED with the declared policy."""
    copy = _copy_defs(tmp_path)
    _mutate(copy, "git", lambda d: d.update(default_policy={"read": "ask"}))
    view = loader.deny_entries_view(loader.load_definitions(copy))
    expected = rc._deny_entries("git")
    expected["read"] = "ask"
    assert view["git"] == expected
    assert list(view["git"]) == list(rc.ENTRY_VOCAB["git"])
