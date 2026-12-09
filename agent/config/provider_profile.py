"""
Provider profiles for the ThoughtMachine agent.

Stored in ~/.thoughtmachine/providers.json — never read by the agent or committed to git.
The GUI owns this file exclusively.
"""
import json
import logging
import os
import stat
import tempfile
from pathlib import Path
from typing import Optional, List, Dict, Any
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from llm_providers.model_catalogue import get_vendor
from llm_providers.protocol_specs import (
    DEFAULT_PROTOCOL,
    PROTOCOLS,
    UnknownProtocolError,
    derive_provider_type,
    resolve_protocol,
)


logger = logging.getLogger(__name__)

THOUGHTMACHINE_DIR = Path.home() / '.thoughtmachine'
PROVIDERS_FILE = THOUGHTMACHINE_DIR / 'providers.json'

# Owner-only permissions for the store: it holds raw API keys.
STORE_FILE_MODE = 0o600

# Longest quarantine reason kept.  The store is hand-editable, and a pydantic
# error dump for one broken entry can be long; the tail is dropped so a bad
# profile cannot flood the log or an API response.
QUARANTINE_REASON_LIMIT = 200


def _one_line(text: object, limit: int = QUARANTINE_REASON_LIMIT) -> str:
    """Collapse whitespace and truncate *text* to *limit* characters."""
    collapsed = ' '.join(str(text).split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[:limit - 3] + '...'


def _quarantine_reason(exc: Exception) -> str:
    """Short, human-readable reason for a profile that could not be used.

    A pydantic ``ValidationError`` is rendered as ``field: message`` pairs
    (the same shape a user sees in the GUI), anything else by its own text.
    """
    if isinstance(exc, ValidationError):
        parts = []
        for err in exc.errors():
            loc = '.'.join(str(part) for part in err.get('loc', ())) or '<profile>'
            parts.append(f'{loc}: {err.get("msg", "")}')
        return _one_line('; '.join(parts) or 'invalid profile')
    return _one_line(exc) or type(exc).__name__


class ProfileAuth(BaseModel):
    """How one profile presents its key on the wire.

    Filled from the protocol's
    :class:`~llm_providers.protocol_specs.AuthSpec` unless the profile states
    its own, which is how an unusual endpoint (a proxy in front of an
    OpenAI-compatible API, say) is described without inventing a protocol.
    """
    mode: str
    header_name: str
    env_var: str = ''

    model_config = ConfigDict(extra='forbid')


def normalise_protocol_fields(data: Dict[str, Any]) -> Dict[str, Any]:
    """Return *data* with ``protocol``/``provider_type``/``auth`` reconciled.

    ONE rule, applied by every ``ProviderProfile`` construction, so loading,
    saving and the GUI's API all agree on what a profile speaks:

    * ``protocol`` present -> it is authoritative.  A legacy ``provider_type``
      is resolved too and, when the two disagree, the PROTOCOL WINS: a
      WARNING names both values and ``provider_type`` is rewritten to the
      protocol's adapter.  A disagreement never raises -- a profile that
      names a real protocol stays usable.  When they agree (an alias
      included) the declared spelling stands, so a save/reload round trip
      does not rewrite ``openai`` into ``openai_compatible``.
    * ``protocol`` absent -> inferred from ``provider_type`` (an alias or a
      protocol name), defaulting to ``DEFAULT_PROTOCOL`` when neither is set.
      That declared ``provider_type`` is kept VERBATIM (so an existing
      ``openai``/``local`` profile resolves exactly as it did before this
      field existed); only ``protocol`` is filled in.
    * ``auth`` absent -> the protocol's ``default_auth``; partially present ->
      the missing fields are filled from it, the stated ones are kept.
    * ``vendor`` (the model-catalogue vendor id) is inferred here, once, so
      every construction agrees on it.  An explicitly declared ``vendor`` is
      kept verbatim; otherwise ``provider_type`` (or the resolved ``protocol``
      when no ``provider_type`` is set) is used as a vendor id **only when the
      catalogue already knows it**.  Unknown -> ``None``, never a guess:
      ``openai_compatible`` speaks for dozens of vendors and ``local`` for
      none, and a guessed vendor would attach another vendor's capability
      flags and prices to this model.
    * ``base_url`` is NOT touched.  The endpoint is data, not vocabulary, and
      an alias' ``default_endpoint`` is deliberately not written into a
      profile: doing so would change the config an existing
      ``provider_type: openai`` profile resolves to.

    Raises :class:`UnknownProtocolError` for a not-implemented or unknown
    name; the caller turns that into a quarantine entry (load) or a 400
    (API).
    """
    result = dict(data)
    declared_protocol = result.get('protocol')
    declared_type = result.get('provider_type')

    if declared_protocol:
        protocol, _endpoint = resolve_protocol(declared_protocol)
        adapter_type = derive_provider_type(protocol)
        if declared_type:
            try:
                legacy_type = derive_provider_type(declared_type)
            except UnknownProtocolError:
                legacy_type = None
            if legacy_type != adapter_type:
                logger.warning(
                    'provider profile %r: provider_type %r disagrees with '
                    'protocol %r; the protocol wins (provider_type -> %r)',
                    result.get('id'), declared_type, protocol, adapter_type,
                )
                result['provider_type'] = adapter_type
            # Agreement (an alias included): the declared spelling stands, so
            # a save/reload round trip cannot rewrite ``openai`` into
            # ``openai_compatible`` and change what the factory does with it.
        else:
            result['provider_type'] = adapter_type
    else:
        protocol, _endpoint = resolve_protocol(declared_type or DEFAULT_PROTOCOL)
        # A legacy provider_type is left VERBATIM, alias included: it is the
        # key today's dispatch uses, and rewriting ``openai`` to
        # ``openai_compatible`` would drop the endpoint the factory applies
        # for that alias.
    result['protocol'] = protocol

    # Vendor inference (see the ``vendor`` bullet above).  It lives HERE, in the
    # one normaliser every construction runs, so a profile read from disk, one
    # posted by the GUI and one built by a test all carry the same vendor.  A
    # falsy declared value means "not stated" and is inferred; an unknown
    # candidate resolves to None rather than to a guessed vendor.
    if not result.get('vendor'):
        candidate = result.get('provider_type') or protocol
        result['vendor'] = candidate if get_vendor(candidate) is not None else None

    spec = PROTOCOLS[protocol]
    default_auth = {
        'mode': spec.default_auth.mode,
        'header_name': spec.default_auth.header_name,
        'env_var': spec.default_auth.env_var,
    }
    declared_auth = result.get('auth')
    if declared_auth is None or declared_auth == '':
        result['auth'] = default_auth
    elif isinstance(declared_auth, dict):
        merged = dict(default_auth)
        merged.update(
            {key: value for key, value in declared_auth.items()
             if value not in (None, '')}
        )
        result['auth'] = merged

    # ``auth.mode`` is protocol-native and therefore IMMUTABLE: the mode names
    # the mechanism the adapter's SDK applies, which is chosen by the protocol
    # (``bearer`` = OpenAI SDK, ``api_key_header`` = Anthropic SDK) and is not
    # something a profile can change.  A contradiction (an
    # ``openai_compatible`` profile declared ``api_key_header``, say) is
    # refused outright rather than silently overridden, so the saved profile
    # always describes what the wire will actually carry.  A ValueError here
    # reaches the API as a 400 before anything is written.
    merged_auth = result.get('auth')
    declared_mode = merged_auth.get('mode') if isinstance(merged_auth, dict) else None
    if declared_mode and declared_mode != spec.default_auth.mode:
        raise ValueError(
            f"provider profile {result.get('id')!r}: auth.mode "
            f"{declared_mode!r} contradicts protocol {protocol!r}, which "
            f"authenticates with {spec.default_auth.mode!r}; auth.mode is "
            f"fixed by the protocol"
        )
    return result


def protocol_default_auth(profile: "ProviderProfile") -> Dict[str, str]:
    """Return the auth a *profile*'s protocol supplies on its own.

    Used to decide whether a profile's ``auth`` is an OVERRIDE worth carrying
    into the resolved config: a value identical to the protocol's default
    changes nothing on the wire (the factory applies that same default when
    no ``auth`` is passed), so copying it would alter the resolved shape of
    every existing profile for no behavioural gain.

    Never raises: a profile whose protocol cannot be resolved reports ``{}``,
    so any declared auth counts as an override.
    """
    name = profile.protocol or profile.provider_type or DEFAULT_PROTOCOL
    try:
        protocol, _endpoint = resolve_protocol(name)
    except UnknownProtocolError:
        return {}
    spec = PROTOCOLS[protocol].default_auth
    return {'mode': spec.mode, 'header_name': spec.header_name, 'env_var': spec.env_var}


class ProviderProfile(BaseModel):
    """A single provider profile with connection details."""
    id: str
    label: str
    provider_type: str = 'openai_compatible'
    protocol: Optional[str] = None
    #: Model-catalogue vendor id this profile's models belong to, inferred by
    #: :func:`normalise_protocol_fields` when not stated.  ``None`` means the
    #: catalogue does not know it -- callers must not borrow another vendor's
    #: capabilities or prices.
    vendor: Optional[str] = None
    base_url: str = ''
    api_key: str = ''
    auth: Optional[ProfileAuth] = None
    default_model: str = ''
    models: List[str] = Field(default_factory=list)
    timeout: int = 120
    max_retries: Optional[int] = None

    model_config = ConfigDict(extra='forbid')

    @model_validator(mode='before')
    @classmethod
    def _reconcile_protocol_fields(cls, data: Any) -> Any:
        """Run :func:`normalise_protocol_fields` on inbound profile data.

        A ``before`` validator is what makes the rule unavoidable: it runs for
        a profile read from disk, posted by the GUI, or built by a test, so
        ``protocol``/``provider_type``/``auth`` cannot disagree once a
        :class:`ProviderProfile` exists.  An unusable protocol raises
        ``UnknownProtocolError`` (a ``ValueError``), which pydantic reports as
        a ``ValidationError`` -- the shape the loader quarantines and the API
        rejects.
        """
        if isinstance(data, dict):
            return normalise_protocol_fields(data)
        return data

    def public_dict(self) -> Dict[str, Any]:
        """Return the serialisable view of this profile.

        The raw ``api_key`` is write-only: it is accepted inbound (the GUI
        POSTs it) and persisted to disk, but it never crosses the
        serialisation boundary back to a caller.  Callers get ``key_set``
        (whether a key is configured) and ``key_hint`` (a masked tail) so
        the UI can show state without ever holding the secret.
        """
        key = self.api_key or ''
        if not key:
            key_hint = ''
        elif len(key) >= 8:
            key_hint = '...' + key[-4:]
        else:
            key_hint = '...'
        auth = self.auth
        return {
            'id': self.id,
            'label': self.label,
            'provider_type': self.provider_type,
            # Which wire API the profile speaks, and how it presents its key.
            # Vocabulary only -- ``auth`` never carries the key itself, just
            # the mode/header/env-var names (all non-secret).
            'protocol': self.protocol,
            # The catalogue vendor the profile's models are priced/capability
            # checked under (None when the catalogue does not know it).
            'vendor': self.vendor,
            'auth': (
                {
                    'mode': auth.mode,
                    'header_name': auth.header_name,
                    'env_var': auth.env_var,
                }
                if auth is not None
                else None
            ),
            'base_url': self.base_url,
            'default_model': self.default_model,
            'models': list(self.models),
            'timeout': self.timeout,
            'key_set': bool(key),
            'key_hint': key_hint,
        }


class ProviderManager:
    """Manages provider profiles stored in ~/.thoughtmachine/providers.json."""

    def __init__(self, file_path: Optional[Path] = None):
        self.file_path = file_path or PROVIDERS_FILE
        self._profiles: Dict[str, ProviderProfile] = {}
        self._active_profile_id: Optional[str] = None
        self._invalid_profiles: List[Dict[str, str]] = []
        self._load()

    # ── Persistence ──────────────────────────────────────────────

    def _load(self) -> None:
        """Load profiles from disk. Creates empty store if file is missing.

        Loading is fail-soft.  The store is hand-editable JSON, so one broken
        entry must not cost the agent every other provider: each entry is
        validated on its own and a failure is QUARANTINED -- excluded from
        ``_profiles``, recorded in ``_invalid_profiles`` with an id and a short
        reason, and logged at WARNING -- while the rest of the store loads
        normally.  A store that cannot be parsed at all is quarantined the same
        way, so ``load`` never raises and never leaves the manager with an
        unknown state.

        An entry with no readable ``id`` is recorded under a placeholder that
        names its position in the store (``<profile #0>`` is the first entry)
        and the reason says so; the file-level placeholder is the file name.
        """
        self._profiles = {}
        self._active_profile_id = None
        self._invalid_profiles = []
        if not self.file_path.exists():
            return
        self._tighten_permissions()
        try:
            with open(self.file_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, ValueError) as exc:  # ValueError: json.JSONDecodeError
            self._quarantine(
                self._store_placeholder(),
                _one_line(f'id unknown (whole store): not readable JSON: {exc}'),
            )
            return
        if not isinstance(data, dict):
            self._quarantine(
                self._store_placeholder(),
                'id unknown (whole store): root is not a JSON object '
                f'(got {type(data).__name__})',
            )
            return

        profiles_list = data.get('profiles', [])
        if not isinstance(profiles_list, list):
            self._quarantine(
                self._store_placeholder(),
                'id unknown (whole store): \'profiles\' is not a list '
                f'(got {type(profiles_list).__name__})',
            )
            profiles_list = []

        for index, raw in enumerate(profiles_list):
            try:
                if not isinstance(raw, dict):
                    raise TypeError(
                        f'entry is not a JSON object (got {type(raw).__name__})'
                    )
                profile = ProviderProfile(**raw)
            except (ValidationError, TypeError, KeyError) as exc:
                self._quarantine_entry(raw, index, exc)
                continue
            self._profiles[profile.id] = profile

        self._active_profile_id = data.get('active_profile_id')
        # Validate active profile still exists (a quarantined profile does not)
        if self._active_profile_id and self._active_profile_id not in self._profiles:
            self._active_profile_id = None

    def _quarantine(self, profile_id: str, reason: str) -> None:
        """Record one unusable profile and warn about it.  Never raises."""
        self._invalid_profiles.append({'id': profile_id, 'reason': reason})
        logger.warning('provider profile %r quarantined: %s', profile_id, reason)

    def _quarantine_entry(self, raw: Any, index: int, exc: Exception) -> None:
        """Quarantine one store entry, naming it by id or by store position."""
        entry_id = None
        if isinstance(raw, dict):
            value = raw.get('id')
            if isinstance(value, str) and value.strip():
                entry_id = value.strip()
        reason = _quarantine_reason(exc)
        if entry_id is None:
            entry_id = f'<profile #{index}>'
            # No id to name: say WHERE in the store the bad entry sits.
            reason = _one_line(
                f'id unknown; using store position #{index}: {reason}'
            )
        self._quarantine(entry_id, reason)

    def _store_placeholder(self) -> str:
        """Placeholder id for a store-level quarantine (no entry id exists)."""
        return f'<{self.file_path.name}>'

    def invalid_profiles(self) -> List[Dict[str, str]]:
        """Return the profiles the last load quarantined, as ``{id, reason}``.

        Empty when the whole store loaded.  These profiles are NOT usable:
        they are absent from :meth:`list_profiles` and from the active-profile
        lookup, and a subsequent :meth:`save` drops them from the store.
        """
        return [dict(entry) for entry in self._invalid_profiles]

    def _tighten_permissions(self) -> None:
        """Tighten a legacy group/world-accessible store to owner-only 0600.

        Older builds wrote providers.json with the process umask, which on a
        typical system leaves the raw API keys readable by every local user.
        Tighten once per load and warn so the change is visible.
        """
        try:
            mode = stat.S_IMODE(self.file_path.stat().st_mode)
        except OSError:
            return
        if mode & 0o077:
            logger.warning(
                'providers store %s is group/world accessible (mode %o); '
                'tightening to %o',
                self.file_path, mode, STORE_FILE_MODE,
            )
            try:
                os.chmod(self.file_path, STORE_FILE_MODE)
            except OSError:
                logger.warning(
                    'could not tighten permissions on %s', self.file_path,
                )

    def save(self) -> bool:
        """Persist profiles to disk atomically with owner-only permissions.

        The store holds raw API keys, so it is written to a same-directory
        temporary file created 0600, then atomically renamed over the target.
        A reader never observes a partially written (or briefly missing)
        file, and a failed write leaves the previous store intact.

        A store that holds profiles but no active id would leave the agent
        with nothing selected (``SessionManager`` falls back to
        ``get_active_profile()``), so the first profile is activated
        implicitly on the way to disk.  Deleting the active profile
        (``delete_profile`` clears the id in memory) therefore lands on the
        next remaining profile rather than on "no provider".
        """
        if self._active_profile_id is None and self._profiles:
            self._active_profile_id = next(iter(self._profiles))
        tmp_path = None
        try:
            self.file_path.parent.mkdir(parents=True, exist_ok=True)
            data = {
                'profiles': [p.model_dump() for p in self._profiles.values()],
                'active_profile_id': self._active_profile_id,
            }
            payload = json.dumps(data, indent=2).encode('utf-8')
            fd, tmp_name = tempfile.mkstemp(
                prefix=f'.{self.file_path.name}.',
                suffix='.tmp',
                dir=str(self.file_path.parent),
            )
            tmp_path = Path(tmp_name)
            with os.fdopen(fd, 'wb') as f:  # fdopen owns the fd and closes it
                os.fchmod(f.fileno(), STORE_FILE_MODE)
                f.write(payload)
            os.replace(str(tmp_path), str(self.file_path))
            tmp_path = None
            os.chmod(self.file_path, STORE_FILE_MODE)
            return True
        except OSError:
            return False
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    # ── CRUD ─────────────────────────────────────────────────────

    def add_profile(self, profile: ProviderProfile) -> None:
        """Add or replace a profile (matched by id)."""
        self._profiles[profile.id] = profile

    def update_profile(self, profile_id: str, updates: Dict[str, Any]) -> Optional[ProviderProfile]:
        """Update fields on an existing profile. Returns updated profile or None."""
        if profile_id not in self._profiles:
            return None
        current = self._profiles[profile_id]
        updated = current.model_copy(update=updates)
        self._profiles[profile_id] = updated
        return updated

    def delete_profile(self, profile_id: str) -> bool:
        """Remove a profile. Returns True if it existed.

        When the deleted profile was the active one its id is cleared here
        (no other profile is promoted silently, so an in-memory caller sees
        "nothing active"); the following ``save()`` then auto-activates the
        first remaining profile, so a non-empty store never persists with an
        empty active id.
        """
        if profile_id not in self._profiles:
            return False
        del self._profiles[profile_id]
        if self._active_profile_id == profile_id:
            self._active_profile_id = None
        return True

    def get_profile(self, profile_id: str) -> Optional[ProviderProfile]:
        """Get a profile by id, or None if not found."""
        return self._profiles.get(profile_id)

    def list_profiles(self) -> List[ProviderProfile]:
        """Return all profiles."""
        return list(self._profiles.values())

    # ── Active profile ──────────────────────────────────────────

    @property
    def active_profile_id(self) -> Optional[str]:
        return self._active_profile_id

    @active_profile_id.setter
    def active_profile_id(self, value: Optional[str]) -> None:
        if value is not None and value not in self._profiles:
            raise ValueError(f'Unknown profile id: {value}')
        self._active_profile_id = value

    def set_active_profile(self, profile_id: Optional[str]) -> Optional[ProviderProfile]:
        """Select the active profile and persist the choice.

        Validated through the ``active_profile_id`` setter, which raises
        ``ValueError`` for an unknown id.  The selection is written here, so
        it survives a restart, and the now-active profile (or ``None``) is
        returned.  Raises ``RuntimeError`` when the store cannot be written.

        ``None`` clears the in-memory selection, but a store that still holds
        profiles re-activates its first profile inside ``save()``: an empty
        active id with profiles present is not a state this store persists.
        """
        self.active_profile_id = profile_id
        if not self.save():
            raise RuntimeError('Failed to save provider store')
        return self.get_active_profile()

    def get_active_profile(self) -> Optional[ProviderProfile]:
        """Return the active profile, or None."""
        if self._active_profile_id is None:
            return None
        return self._profiles.get(self._active_profile_id)

    def resolve_config(self, config_dict: Dict[str, Any]) -> Dict[str, Any]:
        """Resolve provider fields from the active profile into a config dict.

        If *config_dict* contains a ``provider_id``, the matching profile is
        the authoritative source for ``provider_type``, ``base_url``, and
        ``api_key`` — they overwrite *config_dict* when non-empty (empty
        profile values leave the config's values intact).  ``vendor`` is
        always taken from the profile, ``None`` included.
        ``timeout`` and ``max_retries`` (when not None) are copied into
        ``provider_config`` so LLMClient applies them.
        For ``model``, ``model_override`` (if set) takes precedence over the
        profile's ``default_model``.  If ``model`` is explicitly provided in
        *config_dict* it is preserved; the profile's ``default_model`` is only
        used as a fallback when no model is specified.

        .. note::

            Before 2025-07 the code used ``setdefault``, which left stale
            values from a previous provider in place, breaking provider
            switching.  See the fix in
            :meth:`ProviderManager.resolve_config`.
        """
        profile_id = config_dict.get('provider_id')

        if not profile_id:
            return config_dict

        profile = self._profiles.get(profile_id)
        if not profile:
            return config_dict  # profile missing -> keep as-is

        result = dict(config_dict)

        # Provider fields: overwrite from profile when non-empty.
        # When switching providers, non-empty profile values clear stale
        # values (e.g. base_url, api_key from the previous provider).
        # Empty profile values leave the config's values intact — this
        # prevents blanking out valid config values when the profile
        # has empty optional fields.
        if profile.provider_type:
            result['provider_type'] = profile.provider_type
        if profile.base_url:
            result['base_url']       = profile.base_url
        if profile.api_key:
            result['api_key']        = profile.api_key
        # Vendor: the profile is authoritative, because it is the only thing
        # that says which catalogue vendor these models belong to.  Written
        # UNCONDITIONALLY -- unlike the fields above, ``None`` is meaningful
        # here ("the catalogue does not know this vendor"), so a stale vendor
        # from a previous profile must be cleared rather than inherited.
        result['vendor'] = profile.vendor

        # Timeout / retry settings: copy from profile into provider_config
        # so LLMClient picks them up.  Only non-None values are copied (no
        # empty keys); LLM_TIMEOUT / LLM_MAX_RETRIES env vars still take
        # precedence inside LLMClient.
        provider_cfg = dict(result.get('provider_config') or {})
        if profile.timeout is not None:
            provider_cfg['timeout'] = profile.timeout
        if profile.max_retries is not None:
            provider_cfg['max_retries'] = profile.max_retries
        if provider_cfg:
            result['provider_config'] = provider_cfg

        # Model: model_override > explicit user model > profile.default_model
        model_override = config_dict.get('model_override')
        if model_override:
            result['model'] = model_override
        elif config_dict.get('model') and config_dict['model'] != 'deepseek-reasoner':
            # User explicitly set a non-default model — preserve it
            pass
        else:
            result['model'] = profile.default_model if profile.default_model else result.get('model', '')

        # Auth: how this profile presents its key on the wire.  Only an
        # OVERRIDE travels -- see :func:`protocol_default_auth` -- and when
        # there is none the key is REMOVED, so switching away from a profile
        # that pinned ``auth.env_var``/``auth.header_name`` cannot leave that
        # override behind on the next provider.
        wire_auth = (
            {
                'mode': profile.auth.mode,
                'header_name': profile.auth.header_name,
                'env_var': profile.auth.env_var,
            }
            if profile.auth is not None
            else {}
        )
        if wire_auth and wire_auth != protocol_default_auth(profile):
            result['auth'] = wire_auth
        else:
            result.pop('auth', None)

        return result
