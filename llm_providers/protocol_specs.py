"""Static protocol/auth vocabulary for provider profiles.

A provider profile answers two independent questions:

* **protocol** -- which wire API it speaks (``openai_compatible``,
  ``anthropic``, ...).  That is what this module names.
* **endpoint** -- which URL/base it talks to.  That is the profile's
  ``base_url``; it is data, not vocabulary, and is deliberately NOT modelled
  here (a protocol may or may not accept one -- see
  :attr:`ProtocolSpec.supports_base_url`).

The table below is the ONE place that knows how a protocol authenticates and
what its default endpoint is, so the profile schema, the GUI payload and (in
a later round) the provider factory cannot drift apart.

Note the legacy vocabulary: ``providers.json`` files written before this
module existed carry a ``provider_type`` string only, and some of those
strings are aliases (``openai``, ``local``) rather than protocol names.
:func:`resolve_protocol` maps them onto the canonical protocol name.
Aliases are INPUT-ONLY: they are accepted from a stored file or an API
request, but never emitted, so a store cannot accumulate two spellings of the
same protocol.

This module must stay dependency-free (stdlib only): it is imported by
``agent.config.provider_profile``, which is loaded very early.
"""
from dataclasses import dataclass
from typing import Dict, Optional, Tuple


@dataclass(frozen=True)
class AuthSpec:
    """How a protocol presents its key on the wire.

    ``mode`` is the presentation mechanism, ``header_name`` the header it
    lands in, and ``env_var`` the environment variable the key is read from
    when the profile does not carry one.
    """

    mode: str
    header_name: str
    env_var: str


@dataclass(frozen=True)
class ProtocolSpec:
    """Static description of one implemented provider protocol.

    ``sdk_class_name`` names the adapter class in this package,
    ``default_auth`` the auth wiring a profile inherits unless it overrides
    it, ``supports_base_url`` whether the adapter forwards a custom endpoint,
    ``key_env_var`` the environment variable the factory falls back to, and
    ``default_endpoint`` the endpoint implied by the protocol itself (only
    aliases carry one today -- see ``ALIASES``).
    """

    sdk_class_name: str
    default_auth: AuthSpec
    supports_base_url: bool
    key_env_var: str
    default_endpoint: Optional[str]


#: ``Authorization: Bearer <key>`` -- applied by the OpenAI SDK.
AUTH_BEARER = AuthSpec(mode='bearer', header_name='Authorization', env_var='OPENAI_API_KEY')

#: ``x-api-key: <key>`` -- applied by the Anthropic SDK.
AUTH_X_API_KEY = AuthSpec(
    mode='api_key_header', header_name='x-api-key', env_var='ANTHROPIC_API_KEY'
)


PROTOCOLS: Dict[str, ProtocolSpec] = {
    'openai_compatible': ProtocolSpec(
        sdk_class_name='OpenAICompatibleProvider',
        default_auth=AUTH_BEARER,
        supports_base_url=True,
        key_env_var='OPENAI_API_KEY',
        default_endpoint=None,
    ),
    'anthropic': ProtocolSpec(
        sdk_class_name='AnthropicProvider',
        default_auth=AUTH_X_API_KEY,
        # AnthropicProvider builds ``anthropic.Anthropic(api_key=..., ...)``
        # with no base_url kwarg, so a profile's endpoint is not forwarded
        # today.  This flips to True in the dispatch round, when the adapter
        # starts honouring ``base_url``.
        supports_base_url=False,
        key_env_var='ANTHROPIC_API_KEY',
        default_endpoint=None,
    ),
}

#: Recognised legacy ``provider_type`` strings -> ``(protocol, default_endpoint)``.
#: INPUT-ONLY (see the module docstring).
ALIASES: Dict[str, Tuple[str, Optional[str]]] = {
    'openai': ('openai_compatible', 'https://api.openai.com/v1'),
    'local': ('openai_compatible', None),
    # A store (and the test fixtures) can hold the vendor name the app itself
    # defaults to; it is served by the OpenAI-compatible protocol, and the
    # endpoint matches ``AgentConfig.base_url``'s default.
    'deepseek': ('openai_compatible', 'https://api.deepseek.com'),
}

#: Names in the target vocabulary that no adapter implements yet.  They must
#: stay RECOGNISED (a stored profile naming one gets a "not implemented yet"
#: reason, not "unknown protocol") without ever being dispatchable.
NOT_IMPLEMENTED = frozenset({'google', 'custom'})

#: Protocol assumed when a profile names neither a protocol nor a
#: ``provider_type``.  Matches ``ProviderProfile.provider_type``'s default.
DEFAULT_PROTOCOL = 'openai_compatible'


class UnknownProtocolError(ValueError):
    """A protocol name that does not resolve to an implemented protocol.

    Raised for both flavours, with distinct messages: a recognised name from
    :data:`NOT_IMPLEMENTED` ("not implemented yet") and a name this module has
    never heard of ("unknown protocol").
    """


def resolve_protocol(name: str) -> Tuple[str, Optional[str]]:
    """Resolve *name* to ``(protocol, default_endpoint)``.

    *name* may be a canonical protocol name or a legacy alias; matching is
    case-insensitive and whitespace-tolerant.  Raises
    :class:`UnknownProtocolError` for a not-implemented or unknown name.
    """
    key = name.strip().lower() if isinstance(name, str) else ''
    if key in ALIASES:
        return ALIASES[key]
    if key in PROTOCOLS:
        return key, PROTOCOLS[key].default_endpoint
    if key in NOT_IMPLEMENTED:
        raise UnknownProtocolError(
            f"protocol '{key}' is recognised but not implemented yet; "
            f"implemented protocols: {', '.join(sorted(PROTOCOLS))}"
        )
    raise UnknownProtocolError(
        f"unknown protocol {name!r}; known protocols: "
        f"{', '.join(sorted(list(PROTOCOLS) + list(ALIASES)))}"
    )


def derive_provider_type(protocol: str) -> str:
    """Return the ``provider_type`` (adapter key) that *protocol* runs on.

    The two are the same string for every implemented protocol today; the
    indirection exists so a future protocol can reuse an existing adapter
    without inventing a ``provider_type``.  Accepts aliases as well.
    """
    return resolve_protocol(protocol)[0]
