"""Hermetic tests for the vendored models.dev catalogue (phase 1).

Two things are pinned here:

* the *snapshot* -- ``data/model_catalogue.json`` must stay a deterministic,
  null-free, size-bounded artefact whose bytes still match
  ``data/MODEL_CATALOGUE_PROVENANCE.json`` (so a stale provenance file or a
  hand edit of the JSON fails loudly rather than silently lying about
  provenance);
* the *loader* -- ``llm_providers/model_catalogue.py`` must expose the
  documented read-only API, must answer real lookups from the committed
  snapshot, must degrade to an empty catalogue instead of raising, and must
  stay network-free (stdlib only, no socket/urllib/requests/httpx).

No network, no Docker, no vault: everything runs against the committed files.
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import json
import re
from pathlib import Path

import pytest

import llm_providers.model_catalogue as mc

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"
SNAPSHOT_PATH = DATA_DIR / "model_catalogue.json"
PROVENANCE_PATH = DATA_DIR / "MODEL_CATALOGUE_PROVENANCE.json"
NOTICE_PATH = DATA_DIR / "MODEL_CATALOGUE_NOTICE.md"
LOADER_PATH = REPO_ROOT / "llm_providers" / "model_catalogue.py"

#: Every model field the loader can expose, mapped to the snapshot key.
LIMIT_FIELDS = ("context_window", "max_output", "input_limit")
COST_FIELDS = (
    "cost_input_per_million",
    "cost_output_per_million",
    "cost_cache_read_per_million",
)
FLAG_FIELDS = (
    "supports_vision",
    "supports_tool_call",
    "supports_reasoning",
    "open_weights",
)


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def snapshot_bytes() -> bytes:
    return SNAPSHOT_PATH.read_bytes()


@pytest.fixture(scope="module")
def snapshot(snapshot_bytes: bytes) -> dict:
    return json.loads(snapshot_bytes.decode("utf-8"))


@pytest.fixture(scope="module")
def provenance() -> dict:
    return json.loads(PROVENANCE_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def all_models() -> list:
    """Every (vendor, ModelInfo) pair the loader can see."""
    pairs = []
    for vendor in mc.vendors():
        pairs.extend((vendor, model) for model in mc.models_for(vendor))
    return pairs


# ---------------------------------------------------------------------------
# provenance <-> snapshot agreement
# ---------------------------------------------------------------------------


def test_provenance_matches_committed_snapshot(provenance: dict, snapshot_bytes: bytes):
    recorded = provenance["snapshot"]
    assert recorded["path"] == "data/model_catalogue.json"
    assert recorded["sha256"] == hashlib.sha256(snapshot_bytes).hexdigest()
    assert recorded["bytes"] == len(snapshot_bytes)
    assert recorded["schema_version"] == mc.SCHEMA_VERSION


def test_provenance_records_upstream_identity(provenance: dict):
    source = provenance["source"]
    assert source["name"] == "models.dev"
    assert source["url"].startswith("https://models.dev")
    assert source["license"] == "MIT"
    assert source["copyright"] == "Copyright (c) 2025 models.dev"
    # The commit is best-effort upstream metadata: either a real sha or None.
    assert source["commit"] is None or re.fullmatch(r"[0-9a-f]{40}", source["commit"])
    assert re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", provenance["retrieval"]["retrieved_at"]
    )


def test_provenance_counts_match_the_snapshot(provenance: dict, snapshot: dict):
    counts = provenance["counts"]
    vendors = snapshot["vendors"]
    assert counts["vendors"] == len(vendors)
    assert counts["models_kept"] == sum(len(v["models"]) for v in vendors.values())
    assert counts["models_upstream"] == counts["models_kept"] + counts["models_dropped"]
    assert counts["vendors_without_endpoint"] == sum(
        1 for v in vendors.values() if "endpoint" not in v
    )


# ---------------------------------------------------------------------------
# snapshot shape and encoding
# ---------------------------------------------------------------------------


def test_snapshot_envelope(snapshot: dict):
    assert snapshot["schema_version"] == mc.SCHEMA_VERSION
    assert snapshot["source"] == "models.dev"
    assert isinstance(snapshot["vendors"], dict)
    assert len(snapshot["vendors"]) > 300


def test_snapshot_is_small_and_null_free(snapshot_bytes: bytes):
    assert len(snapshot_bytes) <= 2_000_000, "vendored snapshot grew past the 2 MB budget"
    assert b":null" not in snapshot_bytes, "nulls must be omitted, not stored"
    assert snapshot_bytes.endswith(b"\n")


def test_snapshot_serialisation_is_deterministic(snapshot: dict, snapshot_bytes: bytes):
    expected = json.dumps(snapshot, sort_keys=True, separators=(",", ":")) + "\n"
    assert snapshot_bytes.decode("utf-8") == expected


def test_vendor_entries_are_self_consistent(snapshot: dict):
    for vendor_id, entry in snapshot["vendors"].items():
        assert entry["id"] == vendor_id
        assert isinstance(entry["name"], str) and entry["name"]
        assert isinstance(entry["models"], dict)
        if "endpoint" in entry:
            endpoint = entry["endpoint"]
            assert isinstance(endpoint, str) and endpoint
            # Upstream ``api`` is a base URL, but a few vendors publish a
            # template that the caller has to expand (e.g. neon).
            assert endpoint.startswith(("http://", "https://", "${")), endpoint
        for env in entry.get("key_env_vars", ()):
            assert isinstance(env, str) and env


def test_loader_honours_the_documented_field_map(snapshot: dict, provenance: dict):
    """Every abbreviated snapshot key is declared in the provenance field map."""
    declared_models = set(provenance["field_map"]["models"])
    declared_vendors = set(provenance["field_map"]["vendors"])
    for entry in snapshot["vendors"].values():
        # ``models`` is the nested container the field map does not list.
        assert set(entry) <= declared_vendors | {"models"}
        for model in entry["models"].values():
            assert set(model) <= declared_models


# ---------------------------------------------------------------------------
# known-good lookups
# ---------------------------------------------------------------------------


def test_known_model_resolves_with_real_values():
    info = mc.get_model("anthropic", "claude-haiku-4-5")
    assert info is not None
    assert info.vendor == "anthropic"
    assert info.model == "claude-haiku-4-5"
    assert info.context_window == 200_000
    assert info.max_output == 64_000
    assert info.cost_input_per_million is not None and info.cost_input_per_million > 0
    assert info.cost_output_per_million is not None and info.cost_output_per_million > 0
    assert info.supports_vision is True
    assert info.supports_tool_call is True
    assert info.open_weights is False
    assert info.deprecated is not True


def test_deprecated_models_are_marked():
    info = mc.get_model("anthropic", "claude-opus-4-5")
    assert info is not None
    assert info.deprecated is True


def test_vendor_without_upstream_api_has_no_endpoint():
    vendor = mc.get_vendor("anthropic")
    assert vendor is not None
    assert vendor.id == "anthropic"
    assert vendor.name == "Anthropic"
    assert vendor.endpoint is None
    assert vendor.key_env_vars == ("ANTHROPIC_API_KEY",)
    assert vendor.protocol_hint == "@ai-sdk/anthropic"
    assert vendor.doc is not None and vendor.doc.startswith("https://")


def test_vendor_with_upstream_api_exposes_endpoint():
    vendor = mc.get_vendor("openrouter")
    assert vendor is not None
    assert vendor.endpoint is not None
    assert vendor.endpoint.startswith("https://")
    assert "OPENROUTER_API_KEY" in vendor.key_env_vars


def test_unknown_vendor_and_model_return_none():
    assert mc.get_vendor("definitely-not-a-vendor") is None
    assert mc.models_for("definitely-not-a-vendor") == ()
    assert mc.get_model("definitely-not-a-vendor", "whatever") is None
    assert mc.get_model("anthropic", "definitely-not-a-model") is None
    # exact match only: ids are upstream keys
    assert mc.get_model("Anthropic", "claude-haiku-4-5") is None


# ---------------------------------------------------------------------------
# full-catalogue invariants
# ---------------------------------------------------------------------------


def test_vendors_are_a_sorted_tuple():
    result = mc.vendors()
    assert isinstance(result, tuple)
    assert len(result) > 300
    assert list(result) == sorted(result)
    assert len(set(result)) == len(result)
    assert all(isinstance(v, str) and v for v in result)
    assert "anthropic" in result and "openrouter" in result


def test_models_for_is_sorted_and_agrees_with_get_model():
    for vendor in mc.vendors():
        models = mc.models_for(vendor)
        assert isinstance(models, tuple)
        ids = [m.model for m in models]
        assert ids == sorted(ids)
        assert len(set(ids)) == len(ids)
        for model in models:
            assert model.vendor == vendor
            assert mc.get_model(vendor, model.model) == model


def test_every_limit_is_a_positive_int_or_unknown(all_models: list):
    assert len(all_models) > 9_000
    for vendor, model in all_models:
        for field in LIMIT_FIELDS:
            value = getattr(model, field)
            if value is None:
                continue
            assert isinstance(value, int) and not isinstance(value, bool), (
                f"{vendor}/{model.model}.{field}={value!r}"
            )
            assert value > 0, f"{vendor}/{model.model}.{field} must be positive, not zero"
        if model.input_limit is not None and model.context_window is not None:
            assert model.input_limit <= model.context_window


def test_every_cost_is_a_non_negative_number_or_unknown(all_models: list):
    for vendor, model in all_models:
        for field in COST_FIELDS:
            value = getattr(model, field)
            if value is None:
                continue
            assert isinstance(value, (int, float)) and not isinstance(value, bool)
            assert value >= 0, f"{vendor}/{model.model}.{field} must not be negative"


def test_flag_fields_are_tri_state_bool(all_models: list):
    seen = {field: set() for field in FLAG_FIELDS}
    for _vendor, model in all_models:
        for field in FLAG_FIELDS:
            value = getattr(model, field)
            assert value is None or isinstance(value, bool), f"{field}={value!r}"
            seen[field].add(value)
    # The catalogue really does say both yes and no, and really does omit it.
    for field in FLAG_FIELDS:
        assert {True, False} <= seen[field], f"{field} never carries a decided value"
    assert True in seen["supports_vision"] and False in seen["supports_vision"]


def test_deprecated_is_tri_state_and_really_used(all_models: list):
    values = [model.deprecated for _vendor, model in all_models]
    assert set(values) <= {True, False, None}
    assert True in set(values), "the catalogue marks deprecated models"
    assert False in set(values)


def test_model_infos_are_immutable():
    info = mc.get_model("anthropic", "claude-haiku-4-5")
    with pytest.raises(dataclasses.FrozenInstanceError):
        info.context_window = 1  # type: ignore[misc]
    assert mc.get_vendor("anthropic").key_env_vars.__class__ is tuple


# ---------------------------------------------------------------------------
# fail-closed degradation
# ---------------------------------------------------------------------------


def test_missing_snapshot_yields_an_empty_catalogue(tmp_path, monkeypatch):
    monkeypatch.setattr(mc, "CATALOGUE_PATH", tmp_path / "nope.json")
    monkeypatch.setattr(mc, "_CATALOGUE", None)
    assert mc.vendors() == ()
    assert mc.get_vendor("anthropic") is None
    assert mc.models_for("anthropic") == ()
    assert mc.get_model("anthropic", "claude-haiku-4-5") is None


def test_corrupt_snapshot_yields_an_empty_catalogue(tmp_path, monkeypatch):
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(mc, "CATALOGUE_PATH", broken)
    monkeypatch.setattr(mc, "_CATALOGUE", None)
    assert mc.vendors() == ()


def test_unknown_schema_version_yields_an_empty_catalogue(tmp_path, monkeypatch):
    future = tmp_path / "future.json"
    future.write_text(
        json.dumps({"schema_version": mc.SCHEMA_VERSION + 1, "vendors": {"x": {}}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(mc, "CATALOGUE_PATH", future)
    monkeypatch.setattr(mc, "_CATALOGUE", None)
    assert mc.vendors() == ()


def test_malformed_entries_are_skipped_not_fatal(tmp_path, monkeypatch):
    mixed = tmp_path / "mixed.json"
    mixed.write_text(
        json.dumps(
            {
                "schema_version": mc.SCHEMA_VERSION,
                "vendors": {
                    "good": {
                        "id": "good",
                        "name": "Good",
                        "models": {
                            "m1": {"context": 1000, "vision": True},
                            "not-a-dict": "nope",
                            "bad-limits": {"context": 0, "max_output": -5},
                        },
                    },
                    "not-a-dict": [],
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(mc, "CATALOGUE_PATH", mixed)
    monkeypatch.setattr(mc, "_CATALOGUE", None)
    assert mc.vendors() == ("good",)
    model = mc.get_model("good", "m1")
    assert model is not None and model.context_window == 1000 and model.supports_vision is True
    # 0 / negative limits mean "not declared", never a stored value
    unknown = mc.get_model("good", "bad-limits")
    assert unknown is not None
    assert unknown.context_window is None and unknown.max_output is None


# ---------------------------------------------------------------------------
# the loader stays offline and the notice ships with the data
# ---------------------------------------------------------------------------


def test_loader_imports_only_the_stdlib_and_no_network():
    tree = ast.parse(LOADER_PATH.read_text(encoding="utf-8"))
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])
    assert roots <= {"__future__", "json", "dataclasses", "pathlib"}, roots

    source = LOADER_PATH.read_text(encoding="utf-8")
    for forbidden in ("urllib", "requests", "httpx", "socket", "aiohttp", "http.client"):
        assert forbidden not in source, f"loader must not reference {forbidden}"


def test_notice_file_covers_the_upstream_licence():
    text = NOTICE_PATH.read_text(encoding="utf-8")
    assert "models.dev" in text
    assert "MIT" in text
    assert "Copyright (c) 2025 models.dev" in text
    assert "https://models.dev/api.json" in text
    assert "https://github.com/anomalyco/models.dev" in text
    # the licence body itself, not just its name
    assert "Permission is hereby granted, free of charge" in text
    assert "THE SOFTWARE IS PROVIDED \"AS IS\"" in text


def test_generator_script_is_the_documented_entry_point():
    script = REPO_ROOT / "scripts" / "update_model_catalogue.py"
    assert script.is_file()
    source = script.read_text(encoding="utf-8")
    assert "models.dev/api.json" in source
    assert "data/model_catalogue.json" in source or "CATALOGUE_PATH" in source


# ---------------------------------------------------------------------------
# reasoning efforts
#
# The rule these tests defend: efforts come from upstream or they are absent.
# A reasoning model that publishes no effort list gets None, never a default
# ladder, and options in a shape we cannot express as efforts are reported as
# such instead of being translated.
# ---------------------------------------------------------------------------


def test_reasoning_efforts_are_the_upstream_list_in_upstream_order():
    opus = mc.get_model("anthropic", "claude-opus-4-6")
    assert opus is not None and opus.supports_reasoning is True
    assert opus.reasoning_efforts == ("low", "medium", "high", "max")

    older = mc.get_model("anthropic", "claude-opus-4-5")
    assert older is not None and older.supports_reasoning is True
    # A shorter ladder is upstream data, not this loader truncating the newer
    # one: the two models really do publish different lists.
    assert older.reasoning_efforts == ("low", "medium", "high")
    assert older.reasoning_efforts != opus.reasoning_efforts


def test_reasoning_model_with_no_published_options_has_no_efforts(tmp_path, monkeypatch):
    """No effort ladder is ever invented for a reasoning model that publishes none."""
    path = tmp_path / "snapshot.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": mc.SCHEMA_VERSION,
                "source": "models.dev",
                "effort_sets": [["low", "high"], ["medium"]],
                "vendors": {
                    "acme": {
                        "id": "acme",
                        "name": "Acme",
                        "models": {
                            "mystery": {"context": 1000, "reasoning": True},
                            "listed": {"context": 1000, "reasoning": True, "ef": 1},
                            "dangling": {"context": 1000, "reasoning": True, "ef": 7},
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(mc, "CATALOGUE_PATH", path)
    monkeypatch.setattr(mc, "_CATALOGUE", None)

    mystery = mc.get_model("acme", "mystery")
    assert mystery is not None and mystery.supports_reasoning is True
    assert mystery.reasoning_efforts is None
    assert mystery.has_unmodelled_reasoning_options is None

    # The legend itself is honoured when a model points at it...
    listed = mc.get_model("acme", "listed")
    assert listed is not None
    assert listed.reasoning_efforts == ("medium",)

    # ...and an index outside it degrades to unknown instead of raising.
    dangling = mc.get_model("acme", "dangling")
    assert dangling is not None
    assert dangling.reasoning_efforts is None


def test_non_reasoning_model_has_no_efforts():
    info = mc.get_model("openai", "gpt-4o-mini")
    assert info is not None
    assert info.supports_reasoning is False
    assert info.reasoning_efforts is None
    assert info.has_unmodelled_reasoning_options is None


def test_unmodelled_options_are_distinguishable_from_no_options():
    """Same capability, different answer: options we cannot express vs none."""
    haiku = mc.get_model("anthropic", "claude-haiku-4-5")
    assert haiku is not None and haiku.supports_reasoning is True
    # Upstream publishes a toggle and a budget-token range, no effort list.
    assert haiku.reasoning_efforts is None
    assert haiku.has_unmodelled_reasoning_options is True

    silent = [
        model
        for vendor in mc.vendors()
        for model in mc.models_for(vendor)
        if model.supports_reasoning is True
        and model.reasoning_efforts is None
        and model.has_unmodelled_reasoning_options is None
    ]
    assert silent, "upstream has reasoning models with no published options"


def test_reasoning_fields_never_appear_on_non_reasoning_models(all_models: list):
    with_efforts = 0
    with_unmodelled = 0
    reasoning_with_nothing = 0
    for vendor, model in all_models:
        efforts = model.reasoning_efforts
        assert efforts is None or isinstance(efforts, tuple)
        if efforts is not None:
            assert efforts, f"{vendor}/{model.model}: empty effort tuple is not a list"
            assert all(isinstance(e, str) and e for e in efforts), f"{vendor}/{model.model}"
            assert model.supports_reasoning is True, (
                f"{vendor}/{model.model} publishes efforts but is not a reasoning model"
            )
            with_efforts += 1
        # True or absent, never a stored False: the snapshot omits the flag.
        assert model.has_unmodelled_reasoning_options in (None, True), (
            f"{vendor}/{model.model}"
        )
        if model.has_unmodelled_reasoning_options is True:
            assert model.supports_reasoning is True, f"{vendor}/{model.model}"
            with_unmodelled += 1
        if model.supports_reasoning is True and efforts is None and (
            model.has_unmodelled_reasoning_options is None
        ):
            reasoning_with_nothing += 1
    assert with_efforts > 5_000
    assert with_unmodelled > 1_000
    assert reasoning_with_nothing > 0


def test_effort_legend_is_deduplicated_sorted_and_in_use(snapshot: dict):
    legend = snapshot["effort_sets"]
    assert isinstance(legend, list) and legend
    for entry in legend:
        assert isinstance(entry, list) and entry
        assert all(isinstance(value, str) and value for value in entry)
    tuples = [tuple(entry) for entry in legend]
    assert tuples == sorted(set(tuples)), "the legend must be unique and sorted"

    indices = [
        model["ef"]
        for vendor in snapshot["vendors"].values()
        for model in vendor["models"].values()
        if "ef" in model
    ]
    assert indices
    assert all(isinstance(i, int) and 0 <= i < len(legend) for i in indices)
    # Every entry earns its place: no dead weight in a size-budgeted snapshot.
    assert set(indices) == set(range(len(legend)))


def test_loader_resolves_every_effort_index_against_the_legend(snapshot: dict):
    legend = [tuple(entry) for entry in snapshot["effort_sets"]]
    checked = 0
    for vendor in mc.vendors():
        snapshot_vendor = snapshot["vendors"][vendor]
        for model in mc.models_for(vendor):
            entry = snapshot_vendor["models"][model.model]
            expected = legend[entry["ef"]] if "ef" in entry else None
            assert model.reasoning_efforts == expected, f"{vendor}/{model.model}"
            expected_flag = True if entry.get("rou") is True else None
            assert model.has_unmodelled_reasoning_options is expected_flag, (
                f"{vendor}/{model.model}"
            )
            checked += 1
    assert checked > 9_000


def test_provenance_counts_the_reasoning_fields(provenance: dict, snapshot: dict):
    counts = provenance["counts"]
    models = [
        model
        for vendor in snapshot["vendors"].values()
        for model in vendor["models"].values()
    ]
    with_efforts = sum(1 for model in models if "ef" in model)
    with_unmodelled = sum(1 for model in models if model.get("rou") is True)
    with_both = sum(1 for model in models if "ef" in model and model.get("rou") is True)

    assert counts["models_with_effort_options"] == with_efforts
    assert counts["models_with_unmodelled_reasoning_options"] == with_unmodelled
    # Every model that publishes a usable option is in exactly one of the two
    # buckets, or in both when it publishes efforts and something else.
    assert counts["models_with_reasoning_options"] == with_efforts + with_unmodelled - with_both
    assert counts["reasoning_effort_sets"] == len(snapshot["effort_sets"])

    shapes = counts["reasoning_option_shapes"]
    assert shapes["effort"] >= with_efforts
    assert sum(shapes.values()) > with_efforts
    assert all(isinstance(n, int) and n > 0 for n in shapes.values())

    field_map = provenance["field_map"]["models"]
    assert "effort" in field_map["ef"]
    assert "reasoning_options" in field_map["rou"]


def test_version_1_snapshot_still_loads(tmp_path, monkeypatch):
    """A v1 snapshot predates these fields; it must load, just without them."""
    assert mc.OLDEST_SUPPORTED_SCHEMA_VERSION <= 1 < mc.SCHEMA_VERSION
    path = tmp_path / "v1.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "source": "models.dev",
                "vendors": {
                    "acme": {
                        "id": "acme",
                        "name": "Acme",
                        "models": {
                            "m1": {"context": 1000, "reasoning": True, "ef": 0},
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(mc, "CATALOGUE_PATH", path)
    monkeypatch.setattr(mc, "_CATALOGUE", None)

    assert mc.vendors() == ("acme",)
    info = mc.get_model("acme", "m1")
    assert info is not None
    assert info.context_window == 1000
    assert info.supports_reasoning is True
    # No legend in a v1 snapshot, so even a stray index resolves to unknown.
    assert info.reasoning_efforts is None
    assert info.has_unmodelled_reasoning_options is None
