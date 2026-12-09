"""
Hand-written directory of first-party vendor endpoints and key env vars.

Why this file exists
--------------------
The vendored ``data/model_catalogue.json`` snapshot (see
``llm_providers/model_catalogue.py``) carries an endpoint for 304 of its 329
vendors.  The 25 it omits are exactly the first-party vendors users reach for
first -- ``openai``, ``anthropic``, ``google``, ``groq``, ``xai``, ``cohere``,
``mistral``, ``cerebras``, ``togetherai``, ``perplexity``, ``azure``,
``amazon-bedrock``, ``google-vertex``, ``cloudflare-ai-gateway`` and friends.
This module fills that gap by hand, because the most-wanted vendors are the
ones it matters most not to get wrong: a wrong base URL sends a user's API key
to the wrong host, and a wrong env var name is an unexplained authentication
failure.

It also targets a concrete bug in ``llm_providers/factory.py``, which derives
the key env var by formula (``f"{provider_type.upper()}_API_KEY"``) so a
profile with ``provider_type='deepseek'`` looks for ``OPENAI_COMPATIBLE_API_KEY``
instead of ``DEEPSEEK_API_KEY``.  :func:`resolve_provider_type` maps that
legacy string onto a vendor id, and :func:`key_env_vars_for` returns the env
vars that vendor actually documents.

The rule this module is written to
----------------------------------
**Never invent an endpoint or an env var.**  Every entry carries an
:class:`Evidence` class saying *how* its values were established:

* :attr:`Evidence.VENDOR_DOCS` -- the URL in ``base_url``/``url_template`` was
  read in the vendor's own documentation; ``verification_note`` records what
  was read and where.
* :attr:`Evidence.CATALOGUE` -- the value is the one the merged catalogue
  already carries (models.dev snapshot, see ``data/MODEL_CATALOGUE_NOTICE.md``);
  it was not re-read at the vendor's docs in this pass.
* :attr:`Evidence.STRUCTURAL` -- no single base URL exists for this vendor at
  all (request signing, project/region-scoped hosts); the reason is recorded.
* :attr:`Evidence.UNVERIFIED` -- could not be confirmed; the entry is
  ``unavailable`` with the reason, rather than filled in with something
  plausible.

Key env vars are taken from the catalogue for every vendor the catalogue knows
(they are part of the same snapshot); nothing here is guessed.

Endpoint classes
----------------
``fixed`` is the only class that yields a usable URL.  ``template`` needs an
input from the user (``${AZURE_RESOURCE_NAME}``, ``${CLOUDFLARE_GATEWAY_ID}``)
-- :attr:`VendorEndpoint.user_supplied` names those inputs.  ``unavailable``
means the vendor cannot be reached through a base URL at all (Bedrock SigV4,
Vertex OAuth + project/region paths); :attr:`VendorEndpoint.blocked_reason`
says what the user has to supply instead.  A consumer must never fall back to
a default URL for the last two classes.

A base URL only means something together with its protocol: where a vendor
offers both a native API and an OpenAI-compatible surface (cohere, google,
anthropic), the entry states which surface its URL belongs to.

A protocol is not an inference.  Where the surface a URL belongs to was not
established, ``protocol`` is ``None``.  ``None`` means NOT ESTABLISHED -- it
never means "whatever adapter is closest", and a consumer must not substitute
one for it.  Same rule as ``base_url``: absent is stated as absent, not filled
in with the most plausible-looking candidate.

Design rules
------------
* Frozen dataclasses, stdlib only.
* No I/O and no network, at import or at call time.  Nothing here reads
  ``data/model_catalogue.json``; the cross-check against the catalogue lives in
  ``tests/providers/test_vendor_directory.py``, so this module stays
  import-clean and side-effect free like ``model_catalogue.py``.
* Absent means unknown: ``base_url`` is ``None`` whenever the class is not
  ``fixed``, and no field is ever defaulted to a plausible value.

Typical use::

    from llm_providers.vendor_directory import (
        get_vendor, key_env_vars_for, resolve_provider_type,
    )

    vendor_id = resolve_provider_type(profile["provider_type"])  # 'deepseek'
    entry = get_vendor(vendor_id) if vendor_id else None
    if entry is not None and entry.endpoint_class is EndpointClass.FIXED:
        base_url = entry.base_url
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

__all__ = [
    "DIRECTORY",
    "GENERIC_PROVIDER_TYPES",
    "PROVIDER_TYPE_ALIASES",
    "EndpointClass",
    "Evidence",
    "Protocol",
    "VendorEndpoint",
    "get_vendor",
    "key_env_vars_for",
    "resolve_provider_type",
    "vendors",
]


class Protocol(str, Enum):
    """Wire protocol a vendor's base URL speaks.

    Only the two protocols the factory implements today; a new value here
    without a provider class behind it would be a lie, so the set is closed.

    Membership here means *asserted*: an entry names a protocol only when it
    was established what its URL speaks.  "Not established" is deliberately
    not a member -- it is ``None`` on the entry, so an absent fact can never be
    mistaken for a stated one.
    """

    OPENAI_COMPATIBLE = "openai_compatible"
    ANTHROPIC = "anthropic"


class EndpointClass(str, Enum):
    """How (and whether) the vendor can be expressed as a base URL."""

    #: One canonical URL, usable as-is.
    FIXED = "fixed"
    #: URL depends on something only the user knows -- see ``user_supplied``.
    TEMPLATE = "template"
    #: No base URL can exist; see ``blocked_reason``.
    UNAVAILABLE = "unavailable"


class Evidence(str, Enum):
    """How the values on an entry were established."""

    #: Read in the vendor's own documentation; ``verification_note`` says where.
    VENDOR_DOCS = "vendor_docs"
    #: Carried over from the merged vendored catalogue, not re-read upstream.
    CATALOGUE = "catalogue"
    #: The vendor is not reachable through a plain base URL by construction.
    STRUCTURAL = "structural"
    #: Not confirmed within the timebox -- so the entry claims nothing.
    UNVERIFIED = "unverified"


@dataclass(frozen=True)
class VendorEndpoint:
    """One vendor's connection facts.

    ``base_url`` is set only for ``EndpointClass.FIXED``; ``url_template`` only
    for ``EndpointClass.TEMPLATE``; ``blocked_reason`` only for
    ``EndpointClass.UNAVAILABLE``.  The class, not the reader's optimism,
    decides which of those is populated.
    """

    #: Stable vendor id, matching the catalogue's id wherever the catalogue
    #: knows the vendor (so the two can be cross-checked by id).
    vendor: str
    #: Human label for a UI.
    label: str
    #: Wire protocol the URL speaks; None means NOT ESTABLISHED (what the URL
    #: speaks was not confirmed), never "the nearest adapter".
    protocol: Protocol | None
    #: Endpoint class.
    endpoint_class: EndpointClass
    #: Canonical base URL; None unless ``endpoint_class is FIXED``.
    base_url: str | None
    #: Env vars the vendor's key may be supplied in.  A tuple because some
    #: vendors accept several names for the same secret.
    key_env_vars: tuple[str, ...]
    #: Evidence class for this entry's values.
    evidence: Evidence
    #: HOW the values were established (or why nothing could be established).
    verification_note: str
    #: Vendor documentation URL; None when no usable page was found.
    docs_url: str | None = None
    #: URL with ``${NAME}`` placeholders; set only for ``TEMPLATE`` entries.
    url_template: str | None = None
    #: Placeholder names the user must supply for ``url_template``.
    user_supplied: tuple[str, ...] = ()
    #: Why no base URL can be offered, and what to supply instead.
    blocked_reason: str | None = None


def _fixed(
    vendor: str,
    label: str,
    protocol: Protocol | None,
    base_url: str,
    key_env_vars: tuple[str, ...],
    evidence: Evidence,
    verification_note: str,
    docs_url: str | None,
) -> VendorEndpoint:
    """Build a ``FIXED`` entry.  No other class can be produced here."""
    return VendorEndpoint(
        vendor=vendor,
        label=label,
        protocol=protocol,
        endpoint_class=EndpointClass.FIXED,
        base_url=base_url,
        key_env_vars=key_env_vars,
        evidence=evidence,
        verification_note=verification_note,
        docs_url=docs_url,
    )


def _template(
    vendor: str,
    label: str,
    protocol: Protocol | None,
    url_template: str,
    user_supplied: tuple[str, ...],
    key_env_vars: tuple[str, ...],
    evidence: Evidence,
    verification_note: str,
    docs_url: str | None,
) -> VendorEndpoint:
    """Build a ``TEMPLATE`` entry: a URL shape, never a usable default."""
    return VendorEndpoint(
        vendor=vendor,
        label=label,
        protocol=protocol,
        endpoint_class=EndpointClass.TEMPLATE,
        base_url=None,
        key_env_vars=key_env_vars,
        evidence=evidence,
        verification_note=verification_note,
        docs_url=docs_url,
        url_template=url_template,
        user_supplied=user_supplied,
    )


def _unavailable(
    vendor: str,
    label: str,
    protocol: Protocol | None,
    key_env_vars: tuple[str, ...],
    evidence: Evidence,
    verification_note: str,
    blocked_reason: str,
    docs_url: str | None,
) -> VendorEndpoint:
    """Build an ``UNAVAILABLE`` entry: a stated absence, with a reason."""
    return VendorEndpoint(
        vendor=vendor,
        label=label,
        protocol=protocol,
        endpoint_class=EndpointClass.UNAVAILABLE,
        base_url=None,
        key_env_vars=key_env_vars,
        evidence=evidence,
        verification_note=verification_note,
        docs_url=docs_url,
        blocked_reason=blocked_reason,
    )


#: Values read on 2026-12-09 during this change.  The note on each entry names
#: the page that was actually read, so the value can be re-checked later.
DIRECTORY: tuple[VendorEndpoint, ...] = (
    # ------------------------------------------------------------------
    # First-party vendors verified against their own documentation.
    # ------------------------------------------------------------------
    _fixed(
        vendor="openai",
        label="OpenAI",
        protocol=Protocol.OPENAI_COMPATIBLE,
        base_url="https://api.openai.com/v1",
        key_env_vars=("OPENAI_API_KEY",),
        evidence=Evidence.VENDOR_DOCS,
        verification_note=(
            "Read on 2026-12-09 as the sole server in OpenAI's own OpenAPI "
            "document (openai/openai-openapi, master/openapi.yaml): "
            "'servers: - url: https://api.openai.com/v1'."
        ),
        docs_url="https://platform.openai.com/docs/api-reference",
    ),
    _fixed(
        vendor="anthropic",
        label="Anthropic",
        protocol=Protocol.ANTHROPIC,
        base_url="https://api.anthropic.com",
        key_env_vars=("ANTHROPIC_API_KEY",),
        evidence=Evidence.VENDOR_DOCS,
        verification_note=(
            "Read on 2026-12-09 as the default in Anthropic's own Python SDK "
            "(anthropics/anthropic-sdk-python, src/anthropic/_client.py): "
            "'base_url = f\"https://api.anthropic.com\"'.  The bare host is the "
            "base URL; the SDK appends the versioned path (/v1/messages)."
        ),
        docs_url="https://docs.anthropic.com/en/api/overview",
    ),
    _fixed(
        vendor="google",
        label="Google Gemini",
        protocol=Protocol.OPENAI_COMPATIBLE,
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        key_env_vars=("GOOGLE_API_KEY", "GOOGLE_GENERATIVE_AI_API_KEY", "GEMINI_API_KEY"),
        evidence=Evidence.VENDOR_DOCS,
        verification_note=(
            "Read on 2026-12-09 in ai.google.dev/gemini-api/docs/openai, which "
            "names https://generativelanguage.googleapis.com/v1beta/openai/ as "
            "the OpenAI-compatible base.  This entry is the compatibility "
            "surface only, not Gemini's native generateContent API."
        ),
        docs_url="https://ai.google.dev/gemini-api/docs/openai",
    ),
    _fixed(
        vendor="groq",
        label="Groq",
        protocol=Protocol.OPENAI_COMPATIBLE,
        base_url="https://api.groq.com/openai/v1",
        key_env_vars=("GROQ_API_KEY",),
        evidence=Evidence.VENDOR_DOCS,
        verification_note=(
            "Read on 2026-12-09 in console.groq.com/docs/openai, which lists "
            "https://api.groq.com/openai/v1 as the base for "
            "/chat/completions, /models, /embeddings and the rest."
        ),
        docs_url="https://console.groq.com/docs/openai",
    ),
    _fixed(
        vendor="xai",
        label="xAI",
        protocol=Protocol.OPENAI_COMPATIBLE,
        base_url="https://api.x.ai/v1",
        key_env_vars=("XAI_API_KEY",),
        evidence=Evidence.VENDOR_DOCS,
        verification_note=(
            "Read on 2026-12-09 in docs.x.ai/docs/api-reference, which uses "
            "https://api.x.ai/v1 as the base for /chat/completions and "
            "/responses."
        ),
        docs_url="https://docs.x.ai/docs/api-reference",
    ),
    _fixed(
        vendor="cohere",
        label="Cohere",
        protocol=Protocol.OPENAI_COMPATIBLE,
        base_url="https://api.cohere.ai/compatibility/v1",
        key_env_vars=("COHERE_API_KEY",),
        evidence=Evidence.VENDOR_DOCS,
        verification_note=(
            "Read on 2026-12-09 in docs.cohere.com/docs/compatibility-api, "
            "which names https://api.cohere.ai/compatibility/v1 and its "
            "/chat/completions child.  This is Cohere's OpenAI-compatibility "
            "surface; the native API (/v2/chat) is a different shape and is "
            "NOT what this base URL speaks."
        ),
        docs_url="https://docs.cohere.com/docs/compatibility-api",
    ),
    _fixed(
        vendor="cerebras",
        label="Cerebras",
        protocol=Protocol.OPENAI_COMPATIBLE,
        base_url="https://api.cerebras.ai/v1",
        key_env_vars=("CEREBRAS_API_KEY",),
        evidence=Evidence.VENDOR_DOCS,
        verification_note=(
            "Read on 2026-12-09 in inference-docs.cerebras.ai/quickstart, "
            "which builds https://api.cerebras.ai/v1/chat/completions."
        ),
        docs_url="https://inference-docs.cerebras.ai/quickstart",
    ),
    _fixed(
        vendor="togetherai",
        label="Together AI",
        protocol=Protocol.OPENAI_COMPATIBLE,
        base_url="https://api.together.ai/v1",
        key_env_vars=("TOGETHER_API_KEY",),
        evidence=Evidence.VENDOR_DOCS,
        verification_note=(
            "Read on 2026-12-09 in docs.together.ai/reference/chat-completions, "
            "which uses https://api.together.ai/v1/chat/completions.  The same "
            "page still shows the older api-inference.together.ai host; the "
            "current one is recorded here."
        ),
        docs_url="https://docs.together.ai/reference/chat-completions",
    ),
    _fixed(
        vendor="perplexity",
        label="Perplexity",
        protocol=Protocol.OPENAI_COMPATIBLE,
        base_url="https://api.perplexity.ai",
        key_env_vars=("PERPLEXITY_API_KEY",),
        evidence=Evidence.VENDOR_DOCS,
        verification_note=(
            "Read on 2026-12-09 in docs.perplexity.ai: the chat endpoint is "
            "https://api.perplexity.ai/chat/completions, i.e. it hangs off the "
            "bare host with no /v1 segment.  Newer endpoints on the same site "
            "use an https://api.perplexity.ai/v1 prefix, so the /v1 form is not "
            "the base URL of chat/completions -- the bare host is."
        ),
        docs_url="https://docs.perplexity.ai/api-reference/chat-completions-post",
    ),
    _fixed(
        vendor="deepseek",
        label="DeepSeek",
        protocol=Protocol.OPENAI_COMPATIBLE,
        base_url="https://api.deepseek.com",
        key_env_vars=("DEEPSEEK_API_KEY",),
        evidence=Evidence.VENDOR_DOCS,
        verification_note=(
            "Read on 2026-12-09 in api-docs.deepseek.com, which gives "
            "https://api.deepseek.com (chat/completions is appended to it) and, "
            "separately, an Anthropic-compatible https://api.deepseek.com/"
            "anthropic surface.  Agrees with the vendored catalogue."
        ),
        docs_url="https://api-docs.deepseek.com/",
    ),
    _fixed(
        vendor="deepinfra",
        label="DeepInfra",
        protocol=Protocol.OPENAI_COMPATIBLE,
        base_url="https://api.deepinfra.com/v1/openai",
        key_env_vars=("DEEPINFRA_API_KEY",),
        evidence=Evidence.VENDOR_DOCS,
        verification_note=(
            "Read on 2026-12-09 in deepinfra.com/docs/openai_api, which names "
            "https://api.deepinfra.com/v1/openai as the OpenAI-compatible base."
        ),
        docs_url="https://deepinfra.com/docs/openai_api",
    ),
    _fixed(
        vendor="venice",
        label="Venice AI",
        protocol=Protocol.OPENAI_COMPATIBLE,
        base_url="https://api.venice.ai/api/v1",
        key_env_vars=("VENICE_API_KEY",),
        evidence=Evidence.VENDOR_DOCS,
        verification_note=(
            "Read on 2026-12-09 in docs.venice.ai/api-reference/api-spec, which "
            "gives the server base https://api.venice.ai/api/v1 (and its "
            "swagger.yaml) for the OpenAI-style /chat/completions."
        ),
        docs_url="https://docs.venice.ai/api-reference/api-spec",
    ),
    _fixed(
        vendor="mistral",
        label="Mistral",
        protocol=Protocol.OPENAI_COMPATIBLE,
        base_url="https://api.mistral.ai/v1",
        key_env_vars=("MISTRAL_API_KEY",),
        evidence=Evidence.VENDOR_DOCS,
        verification_note=(
            "Read on 2026-12-09 in Mistral's own Python SDK "
            "(mistralai/client-python, main branch): "
            "src/mistralai/client/sdkconfiguration.py defines SERVERS as "
            "'https://api.mistral.ai' (global), 'https://api.eu.mistral.ai' "
            "and 'https://api.us.mistral.ai', and get_server_details() falls "
            "back to the global one; src/mistralai/client/chat.py declares "
            "path='/v1/chat/completions'.  Host plus the /v1 prefix is "
            "therefore the OpenAI-compatible base.  Read as raw files at "
            "raw.githubusercontent.com/mistralai/client-python/main/src/"
            "mistralai/client/{sdkconfiguration,chat}.py; the docs site "
            "itself is client-rendered."
        ),
        docs_url="https://github.com/mistralai/client-python",
    ),
    # ------------------------------------------------------------------
    # Vendors the vendored catalogue already knows an endpoint for.  Copied
    # verbatim from ``data/model_catalogue.json`` and pinned by a test that
    # compares the two, so neither side can drift silently.
    #
    # The snapshot records an endpoint (and env vars) but never a wire
    # protocol, so these entries leave ``protocol`` as ``None``: copying the
    # endpoint is evidence, guessing the surface it speaks is not.
    # ------------------------------------------------------------------
    _fixed(
        vendor="openrouter",
        label="OpenRouter",
        protocol=None,
        base_url="https://openrouter.ai/api/v1",
        key_env_vars=("OPENROUTER_API_KEY",),
        evidence=Evidence.CATALOGUE,
        verification_note=(
            "Taken from the vendored catalogue (data/model_catalogue.json, "
            "models.dev snapshot), which carries this endpoint and env var.  "
            "openrouter.ai/docs is client-rendered, so the value was not "
            "re-read at the vendor's own docs in this pass.  Protocol not "
            "established: the snapshot records an endpoint and an env var but "
            "no wire protocol, and an OpenAI-shaped path is not evidence of "
            "one, so none is claimed."
        ),
        docs_url="https://openrouter.ai/docs/api-reference/overview",
    ),
    _fixed(
        vendor="fireworks-ai",
        label="Fireworks AI",
        protocol=None,
        # Trailing slash as published by the catalogue; copied exactly so the
        # cross-check test compares like with like.
        base_url="https://api.fireworks.ai/inference/v1/",
        key_env_vars=("FIREWORKS_API_KEY",),
        evidence=Evidence.CATALOGUE,
        verification_note=(
            "Taken from the vendored catalogue (data/model_catalogue.json), "
            "which carries https://api.fireworks.ai/inference/v1/ for "
            "fireworks-ai.  docs.fireworks.ai/api-reference/introduction "
            "documents the api.fireworks.ai/v1 control plane instead, so the "
            "inference base URL itself was not re-read there.  Protocol not "
            "established: the snapshot carries no wire protocol and the "
            "inference surface was not re-read, so none is claimed."
        ),
        docs_url="https://fireworks.ai/docs/",
    ),
    # ------------------------------------------------------------------
    # Vendors whose URL depends on the user's own resource.  Verified shapes,
    # but NEVER a usable default: the class is not ``fixed`` on purpose.
    # ------------------------------------------------------------------
    _template(
        vendor="azure",
        label="Azure OpenAI",
        protocol=Protocol.OPENAI_COMPATIBLE,
        url_template="https://${AZURE_RESOURCE_NAME}.openai.azure.com",
        user_supplied=("AZURE_RESOURCE_NAME",),
        key_env_vars=("AZURE_RESOURCE_NAME", "AZURE_API_KEY"),
        evidence=Evidence.VENDOR_DOCS,
        verification_note=(
            "Read on 2026-12-09 in learn.microsoft.com/azure/ai-foundry/openai/"
            "reference, whose target URI is "
            "'https://{your-resource-name}.openai.azure.com/...'.  Only the "
            "resource-scoped host is recorded: which path follows it depends on "
            "the API surface the user chose (deployment paths vs /openai/v1/), "
            "so inventing one here would be a guess."
        ),
        docs_url="https://learn.microsoft.com/en-us/azure/ai-foundry/openai/reference",
    ),
    _template(
        vendor="cloudflare-ai-gateway",
        label="Cloudflare AI Gateway",
        protocol=Protocol.OPENAI_COMPATIBLE,
        url_template=(
            "https://gateway.ai.cloudflare.com/v1/"
            "${CLOUDFLARE_ACCOUNT_ID}/${CLOUDFLARE_GATEWAY_ID}/openai"
        ),
        user_supplied=("CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_GATEWAY_ID"),
        key_env_vars=("CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_GATEWAY_ID"),
        evidence=Evidence.VENDOR_DOCS,
        verification_note=(
            "Read on 2026-12-09 in developers.cloudflare.com/ai-gateway/usage/"
            "providers/openai/, which uses "
            "https://gateway.ai.cloudflare.com/v1/{account_id}/{gateway_id}/"
            "openai.  Two user-specific segments, hence a template."
        ),
        docs_url="https://developers.cloudflare.com/ai-gateway/usage/providers/openai/",
    ),
    # ------------------------------------------------------------------
    # Vendors with no base URL by construction.
    # ------------------------------------------------------------------
    _unavailable(
        vendor="amazon-bedrock",
        label="Amazon Bedrock",
        protocol=None,
        key_env_vars=(
            "AWS_ACCESS_KEY_ID",
            "AWS_SECRET_ACCESS_KEY",
            "AWS_REGION",
            "AWS_BEARER_TOKEN_BEDROCK",
        ),
        evidence=Evidence.STRUCTURAL,
        verification_note=(
            "No base URL exists to record.  Bedrock requests are SigV4-signed "
            "against a region-scoped data-plane host and the inference path "
            "encodes the model id (and, for some models, a stream/invoke "
            "variant).  Not read from AWS docs in this pass -- the absence is "
            "structural, not a missing lookup.  Protocol not established: no "
            "Bedrock request format was read in this pass, so no wire protocol "
            "is claimed and Anthropic is not asserted as a stand-in for it."
        ),
        blocked_reason=(
            "Bedrock is called with SigV4-signed requests against a regional "
            "host, not an OpenAI-style base URL.  Supply the AWS region and "
            "credentials (or AWS_BEARER_TOKEN_BEDROCK) and use the Bedrock SDK."
        ),
        docs_url=(
            "https://docs.aws.amazon.com/bedrock/latest/userguide/"
            "models-supported.html"
        ),
    ),
    _unavailable(
        vendor="google-vertex",
        label="Vertex AI",
        protocol=Protocol.OPENAI_COMPATIBLE,
        key_env_vars=(
            "GOOGLE_VERTEX_PROJECT",
            "GOOGLE_VERTEX_LOCATION",
            "GOOGLE_APPLICATION_CREDENTIALS",
        ),
        evidence=Evidence.STRUCTURAL,
        verification_note=(
            "No single base URL.  The Vertex page read on 2026-12-09 "
            "(cloud.google.com/vertex-ai/generative-ai/docs/start/openai) "
            "builds paths as https://aiplatform.googleapis.com/v1/projects/"
            "<project>/..., i.e. the project (and, for regional hosts, the "
            "location) is inside the URL, and auth is an OAuth2 access token "
            "rather than a static API key."
        ),
        blocked_reason=(
            "Vertex hosts embed the project and location, and authenticate with "
            "an OAuth2 access token.  Supply GOOGLE_VERTEX_PROJECT and "
            "GOOGLE_VERTEX_LOCATION plus application-default credentials; there "
            "is no key-and-base-URL profile that can express it."
        ),
        docs_url="https://cloud.google.com/vertex-ai/generative-ai/docs/models",
    ),
    _unavailable(
        vendor="google-vertex-anthropic",
        label="Vertex AI (Anthropic)",
        protocol=None,
        key_env_vars=(
            "GOOGLE_VERTEX_PROJECT",
            "GOOGLE_VERTEX_LOCATION",
            "GOOGLE_APPLICATION_CREDENTIALS",
        ),
        evidence=Evidence.STRUCTURAL,
        verification_note=(
            "Same shape as google-vertex: project- and location-scoped URLs "
            "plus OAuth2.  No URL was read in this pass; the entry claims "
            "nothing beyond that.  Protocol not established: no page "
            "describing Claude's request format on Vertex was read either, so "
            "the Anthropic pairing is not asserted."
        ),
        blocked_reason=(
            "Claude on Vertex is reached through Vertex's project/location-"
            "scoped hosts with OAuth2 credentials, not a base URL plus API key."
        ),
        docs_url=(
            "https://cloud.google.com/vertex-ai/generative-ai/docs/"
            "partner-models/claude"
        ),
    ),
    # ------------------------------------------------------------------
    # Could not be confirmed.  Listed as unavailable WITH the reason so a UI
    # can ask the user for a URL instead of defaulting to a guess.  These are
    # the remainder of the catalogue's 25 endpoint-less vendors.
    # ------------------------------------------------------------------
    _unavailable(
        vendor="aihubmix",
        label="AIHubMix",
        protocol=None,
        key_env_vars=("AIHUBMIX_API_KEY",),
        evidence=Evidence.UNVERIFIED,
        verification_note=(
            "NOT verified: no vendor documentation was read in this pass (the "
            "catalogue omits the endpoint and docs.aihubmix.com was not "
            "fetched).  Protocol not established: with no page read, no wire "
            "protocol is claimed."
        ),
        blocked_reason=(
            "Endpoint unconfirmed.  Ask the user for the base URL; the env var "
            "name comes from the catalogue."
        ),
        docs_url="https://docs.aihubmix.com",
    ),
    _unavailable(
        vendor="azure-cognitive-services",
        label="Azure Cognitive Services",
        protocol=None,
        key_env_vars=(
            "AZURE_COGNITIVE_SERVICES_RESOURCE_NAME",
            "AZURE_COGNITIVE_SERVICES_API_KEY",
        ),
        evidence=Evidence.UNVERIFIED,
        verification_note=(
            "NOT verified.  The endpoint is resource-scoped by nature, but no "
            "Microsoft page describing this exact host was read in this pass, "
            "so even the template shape is left unclaimed.  Protocol not "
            "established: no request format was read, so none is claimed."
        ),
        blocked_reason=(
            "Resource-scoped endpoint that was not confirmed in this pass.  Ask "
            "the user for the full endpoint."
        ),
        docs_url=(
            "https://learn.microsoft.com/en-us/azure/ai-services/openai/concepts/models"
        ),
    ),
    _unavailable(
        vendor="gitlab",
        label="GitLab Duo",
        protocol=None,
        key_env_vars=("GITLAB_TOKEN",),
        evidence=Evidence.UNVERIFIED,
        verification_note=(
            "NOT verified: GitLab Duo is reached through the user's own GitLab "
            "instance, and no vendor page giving a base URL was read in this "
            "pass.  Protocol not established: which surface a self-hosted "
            "instance exposes was not read here, so Anthropic is not "
            "asserted."
        ),
        blocked_reason=(
            "Instance-scoped.  Ask the user for their GitLab host and the API "
            "surface they enabled."
        ),
        docs_url="https://docs.gitlab.com/user/duo_agent_platform/",
    ),
    _unavailable(
        vendor="qvac",
        label="QVAC",
        protocol=None,
        key_env_vars=("QVAC_API_KEY",),
        evidence=Evidence.UNVERIFIED,
        verification_note=(
            "NOT verified: no first-party documentation exists that was read in "
            "this pass; the catalogue only links an npm package page.  Protocol "
            "not established: that package's published defaults were then read "
            "(@qvac/ai-sdk-provider 0.14.0, dist/defaults.js) and give only a "
            "loopback runtime default, http://127.0.0.1:11435/v1 -- a local "
            "host, not a vendor cloud base, and no stated wire protocol, so "
            "nothing is promoted from it."
        ),
        blocked_reason=(
            "No vendor documentation located.  Ask the user for the base URL."
        ),
        docs_url="https://www.npmjs.com/package/@qvac/ai-sdk-provider",
    ),
    _unavailable(
        vendor="salad-cloud",
        label="SaladCloud AI Gateway",
        protocol=None,
        key_env_vars=("SALAD_CLOUD_API_KEY",),
        evidence=Evidence.UNVERIFIED,
        verification_note=(
            "NOT verified: docs.salad.com was not read in this pass, so no "
            "endpoint is claimed even though the gateway is probably "
            "account-scoped.  Protocol not established: no page was read, so "
            "no wire protocol is claimed."
        ),
        blocked_reason=(
            "Endpoint unconfirmed.  Ask the user for the gateway URL."
        ),
        docs_url="https://docs.salad.com/ai-gateway/explanation/overview",
    ),
    _unavailable(
        vendor="sap-ai-core",
        label="SAP AI Core",
        protocol=None,
        key_env_vars=("AICORE_SERVICE_KEY",),
        evidence=Evidence.UNVERIFIED,
        verification_note=(
            "NOT verified: SAP AI Core deployments are tenant- and "
            "deployment-scoped, and no SAP page giving a URL shape was read in "
            "this pass.  Protocol not established: no request format was read "
            "either, so none is claimed."
        ),
        blocked_reason=(
            "Tenant- and deployment-scoped; the URL comes from the user's AI "
            "Core deployment.  Ask for it."
        ),
        docs_url="https://help.sap.com/docs/sap-ai-core",
    ),
    _unavailable(
        vendor="vercel",
        label="Vercel AI Gateway",
        protocol=None,
        key_env_vars=("AI_GATEWAY_API_KEY",),
        evidence=Evidence.UNVERIFIED,
        verification_note=(
            "NOT verified: no Vercel documentation page was read in this pass; "
            "the catalogue links a source file inside the ai package, not a "
            "docs page.  Protocol not established: that source file was then "
            "read (vercel/ai, packages/gateway/src/gateway-provider.ts) and "
            "its default is https://ai-gateway.vercel.sh/v4/ai -- the AI "
            "SDK's own prefix, a different surface from an OpenAI base and "
            "not re-read for a /v1 form, so nothing is promoted from it."
        ),
        blocked_reason=(
            "Endpoint unconfirmed.  Ask the user for the gateway base URL."
        ),
        docs_url="https://vercel.com/docs/ai-gateway",
    ),
    _unavailable(
        vendor="watsonx",
        label="watsonx.ai",
        protocol=None,
        key_env_vars=("WATSONX_AI_APIKEY", "WATSONX_AI_PROJECT_ID"),
        evidence=Evidence.UNVERIFIED,
        verification_note=(
            "NOT verified: watsonx.ai hosts embed the region and the project id, "
            "and no IBM page describing the exact URL was read in this pass.  "
            "Protocol not established: no request format was read, so none is "
            "claimed."
        ),
        blocked_reason=(
            "Region- and project-scoped, and the profile also needs a project "
            "id.  Ask the user for the regional endpoint."
        ),
        docs_url=(
            "https://www.ibm.com/docs/en/watsonx/saas?topic=solutions-"
            "supported-foundation-models"
        ),
    ),
)

#: Lookup by vendor id.  Built once at import from the immutable tuple above.
_BY_ID: dict[str, VendorEndpoint] = {entry.vendor: entry for entry in DIRECTORY}

#: Legacy ``provider_type`` strings -> vendor ids.
#:
#: ``llm_providers/factory.py`` currently turns a ``provider_type`` into an env
#: var by formula (``f"{provider_type.upper()}_API_KEY"``), so ``deepseek``
#: looks for ``OPENAI_COMPATIBLE_API_KEY``.  This table is the mapping that
#: bug needs: the legacy string names a *vendor*, and the vendor knows its own
#: env vars.
PROVIDER_TYPE_ALIASES: dict[str, str] = {
    # first-party
    "openai": "openai",
    "anthropic": "anthropic",
    "claude": "anthropic",
    "google": "google",
    "gemini": "google",
    "google-gemini": "google",
    "groq": "groq",
    "xai": "xai",
    "grok": "xai",
    "cohere": "cohere",
    "mistral": "mistral",
    "mistralai": "mistral",
    "cerebras": "cerebras",
    "togetherai": "togetherai",
    "together": "togetherai",
    "perplexity": "perplexity",
    "azure": "azure",
    "azure-openai": "azure",
    "azure-cognitive-services": "azure-cognitive-services",
    "amazon-bedrock": "amazon-bedrock",
    "bedrock": "amazon-bedrock",
    "aws-bedrock": "amazon-bedrock",
    "google-vertex": "google-vertex",
    "vertex": "google-vertex",
    "vertex-ai": "google-vertex",
    "google-vertex-anthropic": "google-vertex-anthropic",
    "cloudflare-ai-gateway": "cloudflare-ai-gateway",
    "cloudflare": "cloudflare-ai-gateway",
    # direct / aggregator vendors users type by hand
    "deepseek": "deepseek",
    "deepinfra": "deepinfra",
    "fireworks": "fireworks-ai",
    "fireworks-ai": "fireworks-ai",
    "openrouter": "openrouter",
    "venice": "venice",
    # the rest of the catalogue's endpoint-less vendors
    "aihubmix": "aihubmix",
    "gitlab": "gitlab",
    "gitlab-duo": "gitlab",
    "qvac": "qvac",
    "salad-cloud": "salad-cloud",
    "sap-ai-core": "sap-ai-core",
    "vercel": "vercel",
    "vercel-ai-gateway": "vercel",
    "watsonx": "watsonx",
    "watsonx-ai": "watsonx",
}

#: ``provider_type`` values that name a *kind* of provider rather than a
#: vendor.  They resolve to ``None`` on purpose: there is no vendor whose env
#: var a bare ``openai_compatible`` profile should read beyond the caller's own.
GENERIC_PROVIDER_TYPES: frozenset[str] = frozenset({"openai_compatible"})


def vendors() -> tuple[str, ...]:
    """Every vendor id in the directory, sorted."""
    return tuple(sorted(_BY_ID))


def get_vendor(vendor: str) -> VendorEndpoint | None:
    """Directory entry for ``vendor``, or None when it is not covered.

    Exact match on the vendor id, like ``model_catalogue.get_vendor``.
    """
    return _BY_ID.get(vendor)


def resolve_provider_type(provider_type: str | None) -> str | None:
    """Map a legacy ``provider_type`` string to a directory vendor id.

    Returns ``None`` for unknown strings and for generic kinds
    (:data:`GENERIC_PROVIDER_TYPES`) -- an unknown ``provider_type`` must not
    silently acquire some other vendor's env var.  Case and surrounding
    whitespace are ignored, matching the factory's ``provider_type.lower()``.
    """
    if not isinstance(provider_type, str):
        return None
    key = provider_type.strip().lower()
    if not key or key in GENERIC_PROVIDER_TYPES:
        return None
    return PROVIDER_TYPE_ALIASES.get(key)


def key_env_vars_for(provider_type: str | None) -> tuple[str, ...]:
    """Env vars the vendor behind ``provider_type`` documents, or ``()``.

    This is the resolved answer to the factory's ``f"{TYPE}_API_KEY"``
    formula: ``key_env_vars_for("deepseek") == ("DEEPSEEK_API_KEY",)``.
    """
    vendor_id = resolve_provider_type(provider_type)
    entry = _BY_ID.get(vendor_id) if vendor_id is not None else None
    return entry.key_env_vars if entry is not None else ()
