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
from pydantic import BaseModel, ConfigDict, Field


logger = logging.getLogger(__name__)

THOUGHTMACHINE_DIR = Path.home() / '.thoughtmachine'
PROVIDERS_FILE = THOUGHTMACHINE_DIR / 'providers.json'

# Owner-only permissions for the store: it holds raw API keys.
STORE_FILE_MODE = 0o600


class ProviderProfile(BaseModel):
    """A single provider profile with connection details."""
    id: str
    label: str
    provider_type: str = 'openai_compatible'
    base_url: str = ''
    api_key: str = ''
    default_model: str = ''
    models: List[str] = Field(default_factory=list)
    timeout: int = 120
    max_retries: Optional[int] = None

    model_config = ConfigDict(extra='forbid')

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
        return {
            'id': self.id,
            'label': self.label,
            'provider_type': self.provider_type,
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
        self._load()

    # ── Persistence ──────────────────────────────────────────────

    def _load(self) -> None:
        """Load profiles from disk. Creates empty store if file is missing."""
        if not self.file_path.exists():
            self._profiles = {}
            self._active_profile_id = None
            return
        self._tighten_permissions()
        try:
            with open(self.file_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            profiles_list = data.get('profiles', [])
            self._profiles = {p['id']: ProviderProfile(**p) for p in profiles_list}
            self._active_profile_id = data.get('active_profile_id')
            # Validate active profile still exists
            if self._active_profile_id and self._active_profile_id not in self._profiles:
                self._active_profile_id = None
        except (json.JSONDecodeError, KeyError, TypeError) as e:
            self._profiles = {}
            self._active_profile_id = None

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
        profile values leave the config's values intact).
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

        return result
