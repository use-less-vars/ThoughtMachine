"""Guards for ``llm_providers/vendor_picker.py``.

The picker is the one list a user chooses a vendor from, so the tests here are
about the rules that make that list trustworthy rather than about coverage:

* the hand-checked directory wins over the vendored catalogue for the same id,
  because the directory is what was read at the vendor's own documentation;
* an endpoint class is *derived* (no endpoint -> ``unavailable``, a ``${NAME}``
  in the URL -> ``template``, otherwise ``fixed``) and never guessed;
* a catalogue-derived row never asserts a protocol -- its ``protocol_hint`` is
  an npm package name, not a wire protocol -- so ``protocol`` stays ``None``;
* every ``unavailable`` row says why in ``blocked_reason``, because a picker
  that silently offers nothing is indistinguishable from one that forgot;
* ``as_row`` emits JSON-ready scalars (``.value`` strings, lists, no enums).

The fakes are hand-built ``VendorEndpoint``/``VendorInfo`` values, so the merge
rules are tested without depending on today's contents of either source; the
real-repo assertions then pin what the merged list looks like now.
"""

from __future__ import annotations

import json

from llm_providers import vendor_picker
from llm_providers.model_catalogue import VendorInfo
from llm_providers.vendor_directory import (
    EndpointClass,
    Evidence,
    Protocol,
    VendorEndpoint,
)

#: What the two live sources currently merge to.
TOTAL_ROWS = 329
DIRECTORY_ROWS = 28
CATALOGUE_ROWS = TOTAL_ROWS - DIRECTORY_ROWS

#: Catalogue vendors whose upstream endpoint is a ``${NAME}`` template.
TEMPLATE_CATALOGUE_IDS = (
    "cloudflare-workers-ai",
    "databricks",
    "infomaniak",
    "neon",
    "snowflake-cortex",
)


def _entry(
    vendor: str,
    *,
    endpoint_class: EndpointClass = EndpointClass.FIXED,
    protocol: Protocol | None = None,
    base_url: str | None = None,
    url_template: str | None = None,
    key_env_vars: tuple[str, ...] = ("EXAMPLE_API_KEY",),
    docs_url: str | None = "https://example.test/docs",
    evidence: Evidence = Evidence.VENDOR_DOCS,
    blocked_reason: str | None = None,
) -> VendorEndpoint:
    """A hand-checked directory entry, defaulted to the common ``fixed`` shape."""
    return VendorEndpoint(
        vendor=vendor,
        label=f"{vendor} (directory)",
        protocol=protocol,
        endpoint_class=endpoint_class,
        base_url=base_url,
        key_env_vars=key_env_vars,
        evidence=evidence,
        verification_note="read at the vendor's own documentation",
        docs_url=docs_url,
        url_template=url_template,
        user_supplied=(),
        blocked_reason=blocked_reason,
    )


def _info(
    vendor_id: str,
    *,
    endpoint: str | None = "https://api.example.test/v1",
    key_env_vars: tuple[str, ...] = (),
    protocol_hint: str | None = "@ai-sdk/openai-compatible",
    doc: str | None = "https://example.test/catalogue",
) -> VendorInfo:
    """A catalogue vendor entry."""
    return VendorInfo(
        id=vendor_id,
        name=f"{vendor_id} (catalogue)",
        endpoint=endpoint,
        key_env_vars=key_env_vars,
        protocol_hint=protocol_hint,
        doc=doc,
    )


def _row(rows: tuple, vendor_id: str):
    return next(row for row in rows if row.id == vendor_id)


# ---------------------------------------------------------------------------
# Merging: precedence and order.
# ---------------------------------------------------------------------------


def test_build_sorts_rows_by_vendor_id() -> None:
    rows = vendor_picker.build(
        [_entry("zeta")],
        [_info("alpha"), _info("mike")],
    )

    assert [row.id for row in rows] == ["alpha", "mike", "zeta"]


def test_directory_row_replaces_the_catalogue_row_for_the_same_id() -> None:
    merged = vendor_picker.build(
        [_entry("azure", endpoint_class=EndpointClass.TEMPLATE,
                url_template="https://${AZURE_RESOURCE_NAME}.openai.azure.com")],
        [_info("azure", endpoint="https://stale.example.test/v1")],
    )

    assert len(merged) == 1
    row = merged[0]
    assert row.source == vendor_picker.SOURCE_DIRECTORY
    assert row.label == "azure (directory)"
    assert row.endpoint == "https://${AZURE_RESOURCE_NAME}.openai.azure.com"
    assert row.evidence is Evidence.VENDOR_DOCS


def test_a_directory_only_vendor_is_kept() -> None:
    merged = vendor_picker.build([_entry("solo")], [])

    assert [row.id for row in merged] == ["solo"]
    assert merged[0].source == vendor_picker.SOURCE_DIRECTORY


def test_catalogue_only_vendor_is_kept_and_marked_as_such() -> None:
    merged = vendor_picker.build([], [_info("cat-only")])

    assert [row.id for row in merged] == ["cat-only"]
    assert merged[0].source == vendor_picker.SOURCE_CATALOGUE
    assert merged[0].evidence is Evidence.CATALOGUE


def test_a_directory_row_keeps_the_protocol_it_established() -> None:
    merged = vendor_picker.build(
        [_entry("openai", protocol=Protocol.OPENAI_COMPATIBLE,
                base_url="https://api.openai.com/v1")],
        [_info("openai", protocol_hint="@ai-sdk/openai")],
    )

    assert merged[0].protocol is Protocol.OPENAI_COMPATIBLE


def test_a_catalogue_row_never_asserts_a_protocol() -> None:
    merged = vendor_picker.build([], [_info("someone", protocol_hint="@ai-sdk/anthropic")])

    assert merged[0].protocol is None


# ---------------------------------------------------------------------------
# Endpoint class derivation.
# ---------------------------------------------------------------------------


def test_a_catalogue_row_without_an_endpoint_is_unavailable_with_a_reason() -> None:
    merged = vendor_picker.build([], [_info("no-endpoint", endpoint=None)])

    row = merged[0]
    assert row.endpoint_class is EndpointClass.UNAVAILABLE
    assert row.endpoint is None
    assert row.placeholders == ()
    assert isinstance(row.blocked_reason, str)
    assert "base URL" in row.blocked_reason


def test_a_catalogue_row_with_a_plain_url_is_fixed() -> None:
    merged = vendor_picker.build([], [_info("plain", endpoint="https://api.example.test/v1")])

    assert merged[0].endpoint_class is EndpointClass.FIXED
    assert merged[0].placeholders == ()
    assert merged[0].blocked_reason is None


def test_a_catalogue_row_with_a_placeholder_url_is_a_template() -> None:
    merged = vendor_picker.build(
        [], [_info("tmpl", endpoint="https://${ACCOUNT_ID}.example.test/v1")]
    )

    assert merged[0].endpoint_class is EndpointClass.TEMPLATE
    assert merged[0].placeholders == ("ACCOUNT_ID",)


def test_a_directory_row_keeps_the_class_it_declared() -> None:
    """The directory's class is used as-is rather than re-derived from the URL."""
    merged = vendor_picker.build(
        [
            _entry("fixed", endpoint_class=EndpointClass.FIXED,
                   base_url="https://api.example.test/v1"),
            _entry("tmpl", endpoint_class=EndpointClass.TEMPLATE,
                   url_template="https://${REGION}.example.test/v1"),
            _entry("none", endpoint_class=EndpointClass.UNAVAILABLE,
                   blocked_reason="reached through an SDK, not a base URL"),
        ],
        [],
    )

    fixed, tmpl, none = (_row(merged, vendor_id) for vendor_id in ("fixed", "tmpl", "none"))
    assert fixed.endpoint_class is EndpointClass.FIXED
    assert fixed.endpoint == "https://api.example.test/v1"
    assert fixed.placeholders == ()
    assert tmpl.endpoint_class is EndpointClass.TEMPLATE
    assert tmpl.endpoint == "https://${REGION}.example.test/v1"
    assert tmpl.placeholders == ("REGION",)
    assert none.endpoint_class is EndpointClass.UNAVAILABLE
    assert none.endpoint is None
    assert none.blocked_reason == "reached through an SDK, not a base URL"


def test_a_fixed_directory_row_ignores_a_stray_template() -> None:
    merged = vendor_picker.build(
        [_entry("fixed", base_url="https://api.example.test/v1",
                url_template="https://${IGNORED}.example.test/v1")],
        [],
    )

    assert merged[0].endpoint == "https://api.example.test/v1"
    assert merged[0].placeholders == ()


# ---------------------------------------------------------------------------
# Placeholders.
# ---------------------------------------------------------------------------


def test_placeholders_are_distinct_and_in_the_order_they_appear() -> None:
    merged = vendor_picker.build(
        [],
        [_info("multi", endpoint="https://${B}.example.test/${A}/x/${B}")],
    )

    assert merged[0].placeholders == ("B", "A")


def test_a_catalogue_row_without_placeholders_reports_none() -> None:
    merged = vendor_picker.build([], [_info("plain")])

    assert merged[0].placeholders == ()


# ---------------------------------------------------------------------------
# ``as_row``: the JSON shape.
# ---------------------------------------------------------------------------


def test_as_row_emits_json_ready_scalars() -> None:
    rows = vendor_picker.build(
        [_entry("openai", protocol=Protocol.OPENAI_COMPATIBLE,
                base_url="https://api.openai.com/v1")],
        [_info("no-endpoint", endpoint=None)],
    )

    payload = [vendor_picker.as_row(row) for row in rows]
    encoded = json.dumps(payload)  # no enum, no tuple -> this would raise

    assert json.loads(encoded) == payload
    by_id = {row["id"]: row for row in payload}
    assert set(by_id) == {"no-endpoint", "openai"}
    for row in payload:
        assert set(row) == {
            "id",
            "label",
            "endpoint",
            "placeholders",
            "endpoint_class",
            "protocol",
            "docs_url",
            "key_env_vars",
            "evidence",
            "source",
            "blocked_reason",
        }
        assert isinstance(row["endpoint_class"], str)
        assert isinstance(row["evidence"], str)
        assert isinstance(row["placeholders"], list)
        assert isinstance(row["key_env_vars"], list)
        assert row["protocol"] is None or isinstance(row["protocol"], str)

    assert by_id["openai"]["protocol"] == "openai_compatible"
    assert by_id["openai"]["endpoint_class"] == "fixed"
    assert by_id["openai"]["evidence"] == "vendor_docs"
    assert by_id["openai"]["source"] == "directory"
    assert by_id["no-endpoint"]["endpoint_class"] == "unavailable"
    assert by_id["no-endpoint"]["protocol"] is None
    assert by_id["no-endpoint"]["source"] == "catalogue"
    assert by_id["no-endpoint"]["endpoint"] is None


# ---------------------------------------------------------------------------
# The real repository.
# ---------------------------------------------------------------------------


def test_real_merge_covers_both_sources() -> None:
    rows = vendor_picker.vendors()
    directory_rows = [row for row in rows if row.source == vendor_picker.SOURCE_DIRECTORY]

    assert len(rows) == TOTAL_ROWS
    assert len(directory_rows) == DIRECTORY_ROWS
    assert len(rows) - len(directory_rows) == CATALOGUE_ROWS
    assert len({row.id for row in rows}) == len(rows), "an id must not be listed twice"
    assert [row.id for row in rows] == sorted(row.id for row in rows)


def test_real_catalogue_rows_never_claim_a_protocol() -> None:
    offenders = [
        row.id
        for row in vendor_picker.vendors()
        if row.source == vendor_picker.SOURCE_CATALOGUE and row.protocol is not None
    ]

    assert offenders == []


def test_real_template_catalogue_vendors_are_templates_with_placeholders() -> None:
    rows = vendor_picker.vendors()

    for vendor_id in TEMPLATE_CATALOGUE_IDS:
        row = _row(rows, vendor_id)
        assert row.endpoint_class is EndpointClass.TEMPLATE, vendor_id
        assert row.placeholders, f"{vendor_id} is a template but names no placeholder"


def test_real_unavailable_rows_all_carry_a_reason() -> None:
    unavailable = [
        row for row in vendor_picker.vendors()
        if row.endpoint_class is EndpointClass.UNAVAILABLE
    ]

    assert unavailable, "the catalogue has vendors without an endpoint"
    assert [row.id for row in unavailable if not row.blocked_reason] == []
    assert [row.id for row in unavailable if row.endpoint is not None] == []


def test_real_directory_classes_come_from_the_directory() -> None:
    """Every directory-sourced row agrees with the hand-checked entry it came from."""
    from llm_providers import vendor_directory

    rows = {row.id: row for row in vendor_picker.vendors()}
    for entry in vendor_directory.DIRECTORY:
        row = rows[entry.vendor]
        assert row.source == vendor_picker.SOURCE_DIRECTORY
        assert row.endpoint_class is entry.endpoint_class
        assert row.protocol is entry.protocol
        assert row.evidence is entry.evidence
        assert row.key_env_vars == entry.key_env_vars

