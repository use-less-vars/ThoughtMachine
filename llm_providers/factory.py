"""
Factory pattern for creating provider instances.
Centralizes provider creation logic and handles configuration.

Protocol resolution lives in :mod:`llm_providers.protocol_specs` and key
lookup in :mod:`llm_providers.key_resolution`, so this module only wires them
together: which class speaks a protocol (``ProtocolSpec.sdk_class_name``),
which endpoint an alias implies (``ALIASES``), and which environment variable
the key comes from (``ProtocolSpec.key_env_var``).
"""
from typing import Dict, Any, Optional
from .base import ProviderConfig, LLMProvider
from .exceptions import ProviderNotFoundError, InvalidConfigError
from .key_resolution import resolve_api_key
from .protocol_specs import PROTOCOLS, UnknownProtocolError, resolve_protocol


class ProviderFactory:
    """
    Factory for creating LLM provider instances.
    Implements the Factory pattern.

    Provider classes are imported lazily to avoid circular imports
    (agent -> llm_providers -> agent.logging).

    The registry is keyed by PROTOCOL name for every protocol in
    :data:`llm_providers.protocol_specs.PROTOCOLS`.  It may also hold entries
    that are not protocols at all -- tests register ``mock``/``scripted``
    providers with :meth:`register_provider` -- so a name missing from
    ``PROTOCOLS`` is still dispatchable when it is registered, and only then.
    """

    _providers = None  # Lazily initialized

    @classmethod
    def _get_providers(cls) -> Dict[str, type]:
        """Lazy-load provider classes to avoid circular imports."""
        if cls._providers is not None:
            return cls._providers

        from .openai_compatible import OpenAICompatibleProvider

        # ``ProtocolSpec.sdk_class_name`` -> the adapter class implementing
        # it.  A protocol whose adapter cannot be imported (no anthropic SDK
        # installed) is skipped, exactly as before.
        adapters: Dict[str, type] = {'OpenAICompatibleProvider': OpenAICompatibleProvider}

        try:
            from .anthropic_provider import AnthropicProvider
            adapters['AnthropicProvider'] = AnthropicProvider
        except ImportError as e:
            # Lazy import to avoid circular dependency
            from agent.logging import log
            log('WARNING', 'llm.factory', f'Anthropic provider not available: {e}')

        providers = {
            protocol: adapters[spec.sdk_class_name]
            for protocol, spec in PROTOCOLS.items()
            if spec.sdk_class_name in adapters
        }

        cls._providers = providers
        return cls._providers

    @classmethod
    def register_provider(cls, name: str, provider_class):
        """Register a new provider type"""
        providers = cls._get_providers()
        providers[name.lower()] = provider_class

    @classmethod
    def create_provider(
        cls,
        provider_type: str,
        api_key: Optional[str] = None,
        auth: Optional[Dict[str, Any]] = None,
        **config
    ) -> LLMProvider:
        """
        Create a provider instance from configuration.

        Args:
            provider_type: Protocol name or legacy alias (e.g.
                ``"openai_compatible"``, ``"anthropic"``, ``"openai"``)
            api_key: API key (can also be in config or env var)
            auth: Optional ``auth`` block from a provider profile
                (``{"mode", "header_name", "env_var"}``).  ``env_var``
                overrides which environment variable the key is read from;
                a ``header_name`` that differs from the protocol's native one
                is sent as an ADDITIONAL header (see below).
            **config: Additional configuration parameters

        Returns:
            LLMProvider instance

        Raises:
            ProviderNotFoundError: If provider_type is unknown/not implemented
                and not registered
            InvalidConfigError: If required configuration missing
        """
        providers = cls._get_providers()
        name = provider_type.strip().lower() if isinstance(provider_type, str) else ''

        protocol: Optional[str] = None
        default_endpoint: Optional[str] = None
        try:
            protocol, default_endpoint = resolve_protocol(name)
        except UnknownProtocolError as exc:
            if name not in providers:
                # Distinguishes "recognised but not implemented yet"
                # (google/custom) from "never heard of it" via exc's message.
                raise ProviderNotFoundError(
                    f"Provider '{name}' not found: {exc}. "
                    f"Available: {list(providers.keys())}"
                ) from None
            # A registered non-protocol provider (tests register ``mock``):
            # dispatchable, with no endpoint implied for it.

        adapter_key = protocol if protocol is not None else name

        # An alias implies an endpoint (``openai`` -> api.openai.com); the
        # caller's own base_url always wins, and an absent key is the only
        # case that gets filled in.
        if default_endpoint and "base_url" not in config:
            config["base_url"] = default_endpoint

        auth = dict(auth or {})
        env_var = auth.get("env_var") or ""

        # Handle API key from multiple sources
        api_key = resolve_api_key(
            adapter_key,
            api_key=api_key or config.get("api_key"),
            env_var=env_var,
        )

        if not api_key:
            # The legacy spelling of the adapter's env var name is kept in the
            # message: it is pinned by tests and it is what an operator who
            # exported OPENAI_COMPATIBLE_API_KEY would look for.
            named_env_var = env_var or f'{adapter_key.upper()}_API_KEY'
            raise InvalidConfigError(
                f"No API key found for provider '{name}'. "
                f"Provide api_key parameter or set {named_env_var} environment variable."
            )

        # ``auth.header_name`` is ADDITIVE, never a replacement: the SDK keeps
        # presenting the key in its own native header (``Authorization:
        # Bearer`` / ``x-api-key``), and the override is sent as one extra
        # header carrying the same key.  That is enough for a proxy that wants
        # the key under a custom name without losing the native one; it
        # deliberately cannot make an SDK stop sending its own header, so an
        # override does not change how the protocol authenticates.
        extra_headers = dict(config.get("extra_headers") or {})
        override_header = auth.get("header_name") or ""
        native_header = (
            PROTOCOLS[protocol].default_auth.header_name if protocol is not None else ""
        )
        if override_header and override_header != native_header:
            extra_headers[override_header] = api_key

        # Create provider config
        provider_config = ProviderConfig(
            api_key=api_key,
            base_url=config.get("base_url"),
            model=config.get("model", ""),
            temperature=config.get("temperature", 0.7),
            timeout=config.get("timeout", 120),
            max_retries=config.get("max_retries", 3),
            extra_headers=extra_headers,
            # None => ask the model catalogue, then the model name (see
            # base.model_supports_images).
            supports_images=config.get("supports_images"),
            # The provider_type the caller named, verbatim (alias included): it
            # is the only vendor hint the catalogue lookups get, and they use
            # it only when it IS a catalogue vendor id
            # (base.catalogue_vendor).
            provider_type=name,
            # The profile's inferred catalogue vendor, carried through verbatim:
            # when set it WINS over the provider_type probe above, because it is
            # the only hint that can name the vendor behind
            # ``openai_compatible``.  None => probe provider_type as before.
            vendor=config.get("vendor"),
            # Optional payload sink built by LLMClient from
            # provider_config['dump_payload']; None => disabled sink.
            payload_dump=config.get("payload_dump")
        )

        # Instantiate provider
        provider_class = providers[adapter_key]
        return provider_class(provider_config)

    @classmethod
    def create_from_dict(cls, config_dict: Dict[str, Any]) -> LLMProvider:
        """
        Create provider from dictionary (useful for JSON configs).

        Example:
            {
                "provider_type": "openai_compatible",
                "api_key": "sk-...",
                "base_url": "https://api.opencode.com/v1",
                "model": "opencode/big-pickle",
                "temperature": 0.2
            }
        """
        if "provider_type" not in config_dict:
            raise InvalidConfigError("Config dict must contain 'provider_type'")

        provider_type = config_dict.pop("provider_type")
        return cls.create_provider(provider_type, **config_dict)
