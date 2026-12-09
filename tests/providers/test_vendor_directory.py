"""Guards for ``llm_providers/vendor_directory.py``.

The directory exists because a wrong base URL sends a user's API key to the
wrong host and a wrong env var name is an unexplained authentication failure,
so the tests here are deliberately about *discipline* rather than about
coverage:

* no entry may be ``fixed`` without a docs URL and a verification note,
* vendors that cannot be a single URL (azure, bedrock, vertex, cloudflare AI
  gateway) must not be ``fixed``,
* every protocol named must be one the factory implements, and a vendor whose
  protocol was not established must say ``None`` rather than being handed the
  nearest adapter -- a stand-in protocol is the same mistake as a stand-in
  base URL, so the note has to say "protocol not established" out loud,
* ``deepseek`` must resolve to ``DEEPSEEK_API_KEY`` (the factory's
  ``f"{TYPE}_API_KEY"`` formula currently looks for ``OPENAI_COMPATIBLE_API_KEY``),
* every overlapping vendor must agree with the merged catalogue, and
* an entry cannot exist without an evidence class.

Nothing here touches the network or reads the catalogue snapshot beyond what
``model_catalogue`` already does for the cross-check.
"""

from __future__ import annotations

import re

import pytest

from llm_providers import model_catalogue
from llm_providers.vendor_directory import (
    DIRECTORY,
    GENERIC_PROVIDER_TYPES,
    PROVIDER_TYPE_ALIASES,
    EndpointClass,
    Evidence,
    Protocol,
    VendorEndpoint,
    get_vendor,
    key_env_vars_for,
    resolve_provider_type,
    vendors,
)

#: Vendors that are reached by signing, or through a resource/account/project
#: scoped host.  None of them may ever claim a single canonical URL.
NOT_FIXED_BY_NATURE = (
    "azure",
    "amazon-bedrock",
    "google-vertex",
    "google-vertex-anthropic",
    "cloudflare-ai-gateway",
    "azure-cognitive-services",
)

#: The only vendors allowed to assert the Anthropic protocol.  Every other
#: entry that once carried it (Bedrock's Claude models, Vertex's Claude partner
#: models, a self-hosted GitLab) inferred it from the model family instead of
#: reading a request format, and now says ``None``.
ASSERTED_ANTHROPIC = frozenset({"anthropic"})

_ENV_VAR_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
_PLACEHOLDER_RE = re.compile(r"\$\{([A-Z0-9_]+)\}")


# ---------------------------------------------------------------------------
# Shape of an entry.
# ---------------------------------------------------------------------------


def test_directory_is_not_empty_and_ids_are_unique():
    assert len(DIRECTORY) >= 20
    ids = [entry.vendor for entry in DIRECTORY]
    assert len(ids) == len(set(ids)), "duplicate vendor ids in DIRECTORY"


def test_every_entry_carries_an_evidence_class():
    for entry in DIRECTORY:
        assert isinstance(entry.evidence, Evidence), entry.vendor
        assert entry.verification_note.strip(), (
            f"{entry.vendor}: a value without a note saying how it was "
            f"established is exactly what this module must not contain"
        )
        assert entry.docs_url, f"{entry.vendor}: no docs URL"


def test_an_entry_cannot_be_built_without_an_evidence_class():
    """``evidence`` is required by the dataclass -- omitting it is a TypeError.

    This is the structural half of "an entry without an evidence class fails":
    a new entry that forgets ``evidence=`` cannot even be constructed.
    """
    with pytest.raises(TypeError):
        VendorEndpoint(  # type: ignore[call-arg]
            vendor="made-up",
            label="Made Up",
            protocol=Protocol.OPENAI_COMPATIBLE,
            endpoint_class=EndpointClass.FIXED,
            base_url="https://example.invalid/v1",
            key_env_vars=("MADE_UP_API_KEY",),
            verification_note="nothing",
        )


def test_unverified_entries_claim_nothing():
    """An unconfirmed vendor stays unavailable, with a stated reason."""
    unverified = [e for e in DIRECTORY if e.evidence is Evidence.UNVERIFIED]
    assert unverified, "expected the honestly-unverified tail to be non-empty"
    for entry in unverified:
        assert entry.endpoint_class is EndpointClass.UNAVAILABLE, entry.vendor
        assert entry.base_url is None, entry.vendor
        assert entry.url_template is None, entry.vendor
        assert entry.blocked_reason and entry.blocked_reason.strip(), entry.vendor


def test_endpoint_class_decides_which_fields_are_populated():
    for entry in DIRECTORY:
        if entry.endpoint_class is EndpointClass.FIXED:
            assert entry.base_url, f"{entry.vendor}: fixed entry without a base URL"
            assert entry.base_url.startswith("https://"), entry.vendor
            assert entry.url_template is None, entry.vendor
            assert entry.blocked_reason is None, entry.vendor
        elif entry.endpoint_class is EndpointClass.TEMPLATE:
            assert entry.base_url is None, (
                f"{entry.vendor}: a template must not also hand out a "
                f"usable-looking default URL"
            )
            assert entry.url_template, entry.vendor
            assert entry.blocked_reason is None, entry.vendor
        elif entry.endpoint_class is EndpointClass.UNAVAILABLE:
            assert entry.base_url is None, entry.vendor
            assert entry.url_template is None, entry.vendor
            assert entry.blocked_reason, entry.vendor


def test_fixed_urls_contain_no_placeholders():
    for entry in DIRECTORY:
        if entry.base_url is None:
            continue
        assert "{" not in entry.base_url and "$" not in entry.base_url, (
            f"{entry.vendor}: {entry.base_url!r} is a template masquerading as "
            f"a fixed URL"
        )


def test_template_placeholders_are_all_declared():
    for entry in DIRECTORY:
        if entry.url_template is None:
            continue
        placeholders = set(_PLACEHOLDER_RE.findall(entry.url_template))
        assert placeholders, f"{entry.vendor}: template without a placeholder"
        assert placeholders == set(entry.user_supplied), (
            f"{entry.vendor}: placeholders {sorted(placeholders)} != declared "
            f"user inputs {sorted(entry.user_supplied)}"
        )


def test_key_env_vars_are_tuples_of_env_var_shaped_names():
    for entry in DIRECTORY:
        assert isinstance(entry.key_env_vars, tuple), entry.vendor
        assert entry.key_env_vars, f"{entry.vendor}: no key env vars at all"
        for name in entry.key_env_vars:
            assert isinstance(name, str) and _ENV_VAR_RE.match(name), (
                f"{entry.vendor}: {name!r} is not shaped like an env var name"
            )


# ---------------------------------------------------------------------------
# Protocols.
# ---------------------------------------------------------------------------


def test_protocols_are_only_the_ones_that_exist():
    #: The two adapter classes ``ProviderFactory`` registers.
    implemented = {"openai_compatible", "anthropic"}
    assert {p.value for p in Protocol} == implemented
    for entry in DIRECTORY:
        if entry.protocol is None:
            # None is a claim too: "not established".  It must be stated in the
            # note, not left for a consumer to mistake for an oversight.
            assert "protocol not established" in entry.verification_note.lower(), (
                f"{entry.vendor}: protocol is None, so its note must say the "
                f"protocol was not established"
            )
            continue
        assert isinstance(entry.protocol, Protocol), entry.vendor
        assert entry.protocol.value in implemented, entry.vendor


def test_anthropic_is_never_a_stand_in_protocol():
    """Exactly one vendor speaks Anthropic's own protocol.

    ``anthropic`` is the only entry whose surface was read at the vendor.  Any
    other entry claiming it is guessing from the model family, which is the
    same failure as inventing a base URL: it tells a consumer which adapter to
    use on evidence nobody gathered.
    """
    claimed = {
        entry.vendor for entry in DIRECTORY if entry.protocol is Protocol.ANTHROPIC
    }
    unexpected = sorted(claimed - set(ASSERTED_ANTHROPIC))
    missing = sorted(set(ASSERTED_ANTHROPIC) - claimed)
    assert not unexpected, (
        f"these vendors assert the Anthropic protocol without having read it: "
        f"{unexpected}"
    )
    assert not missing, f"these vendors must assert the Anthropic protocol: {missing}"


# ---------------------------------------------------------------------------
# Vendors that cannot be a single base URL.
# ---------------------------------------------------------------------------


def test_not_fixed_by_nature_vendors_are_never_fixed():
    for vendor_id in NOT_FIXED_BY_NATURE:
        entry = get_vendor(vendor_id)
        assert entry is not None, f"{vendor_id} missing from the directory"
        assert entry.endpoint_class is not EndpointClass.FIXED, (
            f"{vendor_id} cannot be expressed as one base URL; it must be "
            f"template or unavailable"
        )


# ---------------------------------------------------------------------------
# Resolver: legacy provider_type -> vendor -> env vars.
# ---------------------------------------------------------------------------


def test_deepseek_resolves_to_deepseek_api_key():
    """The bug this module targets.

    ``ProviderFactory`` derives ``f"{provider_type.upper()}_API_KEY"``, so a
    ``deepseek`` profile looks for ``OPENAI_COMPATIBLE_API_KEY``.  Resolved
    through the directory it looks for ``DEEPSEEK_API_KEY``.
    """
    assert resolve_provider_type("deepseek") == "deepseek"
    assert key_env_vars_for("deepseek") == ("DEEPSEEK_API_KEY",)
    assert "OPENAI_COMPATIBLE_API_KEY" not in key_env_vars_for("deepseek")

    entry = get_vendor("deepseek")
    assert entry is not None
    assert entry.key_env_vars == ("DEEPSEEK_API_KEY",)


def test_resolver_ignores_case_and_surrounding_space():
    assert resolve_provider_type("DeepSeek") == "deepseek"
    assert resolve_provider_type("  GROQ ") == "groq"


def test_resolver_maps_hand_typed_aliases_to_directory_ids():
    assert resolve_provider_type("together") == "togetherai"
    assert resolve_provider_type("fireworks") == "fireworks-ai"
    assert resolve_provider_type("gemini") == "google"
    assert resolve_provider_type("claude") == "anthropic"
    assert resolve_provider_type("bedrock") == "amazon-bedrock"
    assert resolve_provider_type("vertex") == "google-vertex"
    assert key_env_vars_for("together") == ("TOGETHER_API_KEY",)
    assert key_env_vars_for("fireworks") == ("FIREWORKS_API_KEY",)


def test_resolver_refuses_to_answer_for_generic_or_unknown_types():
    assert GENERIC_PROVIDER_TYPES == frozenset({"openai_compatible"})
    assert resolve_provider_type("openai_compatible") is None
    assert key_env_vars_for("openai_compatible") == ()
    assert resolve_provider_type("not-a-vendor") is None
    assert key_env_vars_for("not-a-vendor") == ()
    assert resolve_provider_type(None) is None
    assert resolve_provider_type("") is None


def test_every_alias_targets_a_real_vendor():
    covered = set(vendors())
    for alias, vendor_id in PROVIDER_TYPE_ALIASES.items():
        assert alias == alias.lower(), f"alias {alias!r} is not lowercase"
        assert vendor_id in covered, f"alias {alias!r} -> unknown {vendor_id!r}"


# ---------------------------------------------------------------------------
# Coverage of the catalogue's endpoint-less vendors, and agreement with it.
# ---------------------------------------------------------------------------


def test_catalogue_snapshot_is_present():
    """Guard: an empty/unreadable snapshot would make the tests below vacuous."""
    assert len(model_catalogue.vendors()) > 300


def test_every_catalogue_vendor_without_an_endpoint_is_covered():
    """The 25 first-party vendors the snapshot omits are this module's reason."""
    gaps = [
        vendor_id
        for vendor_id in model_catalogue.vendors()
        if getattr(model_catalogue.get_vendor(vendor_id), "endpoint", None) is None
    ]
    assert gaps, "expected the snapshot to omit some vendors"
    missing = sorted(vendor_id for vendor_id in gaps if get_vendor(vendor_id) is None)
    assert not missing, f"directory does not cover catalogue gaps: {missing}"


def test_catalogue_and_directory_agree_wherever_both_have_an_endpoint():
    """The cheapest correctness check available.

    Every vendor that appears on both sides is compared.  A mismatch means one
    of the two is wrong -- reconcile it (and update this test's comment)
    rather than letting the disagreement sit silently.  Known state on
    2026-12-09: no disagreements; ``fireworks-ai`` matches including its
    trailing slash because the value was copied from the catalogue verbatim.
    """
    checked: list[str] = []
    disagreements: list[tuple[str, str, str]] = []
    for vendor_id in vendors():
        catalogue_entry = model_catalogue.get_vendor(vendor_id)
        if catalogue_entry is None or not catalogue_entry.endpoint:
            continue
        entry = get_vendor(vendor_id)
        assert entry is not None
        checked.append(vendor_id)
        if entry.base_url != catalogue_entry.endpoint:
            disagreements.append(
                (vendor_id, entry.base_url or "(none)", catalogue_entry.endpoint)
            )
    assert {"deepseek", "openrouter", "fireworks-ai"} <= set(checked), (
        "the overlap between the directory and the catalogue shrank -- the "
        "cross-check has gone vacuous"
    )
    assert not disagreements, (
        "directory and catalogue disagree (vendor, directory, catalogue): "
        f"{disagreements}"
    )


def test_key_env_vars_agree_with_the_catalogue_wherever_both_say():
    disagreements: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = []
    for vendor_id in vendors():
        catalogue_entry = model_catalogue.get_vendor(vendor_id)
        if catalogue_entry is None or not catalogue_entry.key_env_vars:
            continue
        entry = get_vendor(vendor_id)
        assert entry is not None
        if set(entry.key_env_vars) != set(catalogue_entry.key_env_vars):
            disagreements.append(
                (vendor_id, entry.key_env_vars, catalogue_entry.key_env_vars)
            )
    assert not disagreements, (
        "directory and catalogue name different env vars "
        f"(vendor, directory, catalogue): {disagreements}"
    )
