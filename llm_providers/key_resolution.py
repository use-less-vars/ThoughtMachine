"""Where a provider's API key comes from -- the ONE copy of that rule.

The factory (which builds a provider) and ``Agent._has_api_key`` (which
decides whether a config is usable at all) must answer the same question the
same way, or a config can pass the pre-flight check and then fail to build (or
vice versa).  Both therefore call the functions here instead of each spelling
out the environment-variable convention.

The convention is: the protocol decides the default environment variable
(:attr:`llm_providers.protocol_specs.ProtocolSpec.key_env_var`), a name that is
not a protocol -- a provider registered at runtime by a test, e.g. ``mock`` --
falls back to the legacy ``<NAME>_API_KEY`` spelling, and a profile's
``auth.env_var`` OVERRIDES either of them completely: it is the only variable
consulted, so a profile can pin a key to, say, ``ACME_PROXY_KEY``.
"""
import os
from typing import Mapping, Optional

from .protocol_specs import PROTOCOLS, UnknownProtocolError, resolve_protocol


def protocol_key_env_var(name: str) -> str:
    """Return the env var consulted for *name* when nothing overrides it.

    *name* may be a protocol, a legacy alias, or a plain provider name (see
    the module docstring).  Never raises: an unresolvable name gets the legacy
    ``<NAME>_API_KEY`` spelling, which is what the factory used before
    protocols existed.
    """
    key = name.strip().lower() if isinstance(name, str) else ''
    try:
        protocol, _endpoint = resolve_protocol(key)
    except UnknownProtocolError:
        return f'{key.upper()}_API_KEY'
    return PROTOCOLS[protocol].key_env_var


def resolve_api_key(
    name: str,
    api_key: Optional[str] = None,
    env_var: str = '',
    environ: Optional[Mapping[str, str]] = None,
) -> Optional[str]:
    """Return the API key for *name*, or ``None`` when there is none.

    Precedence: an explicit *api_key*, then *env_var* (the profile's
    ``auth.env_var`` override, when set) read from the environment, otherwise
    the protocol's default variable.  *environ* exists for tests; it defaults
    to ``os.environ``.
    """
    if api_key:
        return api_key
    env = os.environ if environ is None else environ
    return env.get(env_var or protocol_key_env_var(name)) or None


def has_api_key(
    name: str,
    api_key: Optional[str] = None,
    env_var: str = '',
    environ: Optional[Mapping[str, str]] = None,
) -> bool:
    """``True`` when :func:`resolve_api_key` would find a key for *name*."""
    return bool(resolve_api_key(name, api_key=api_key, env_var=env_var, environ=environ))
