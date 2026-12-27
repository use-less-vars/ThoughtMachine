"""SessionConfig: Session-level configuration model.

SessionConfig holds the per-session configuration that the frontend can
modify.  It serves as the single source of truth for session-level settings
and enforces mode-based constraints via pydantic validators.

``workspace_path`` is stored separately on :class:`~web_ui.backend.bridge.WebAgentBridge`
as ``self._workspace_path`` because it is a bridge-level concern, not a session-level one.
The ``to_agent_config()`` method injects it back when constructing the full
:class:`~agent.config.models.AgentConfig`.
"""

from __future__ import annotations
import logging
from typing import Optional, Dict, Any, List
from pydantic import BaseModel, Field, model_validator, ConfigDict

logger = logging.getLogger(__name__)


def _load_file_or_fallback(path: str, fallback: str = '') -> str:
    """Read a file if it exists, otherwise return the fallback."""
    try:
        from pathlib import Path
        p = Path(path)
        if p.exists():
            return p.read_text(encoding='utf-8')
    except Exception:
        pass
    return fallback


def normalize_system_prompt(value: Any) -> str:
    """Coerce a raw ``system_prompt`` value from the client to a plain string.

    Some clients send a file-object dict instead of text::

        {"name": "test_1.txt", "content": "...", "size_bytes": 11,
         "modified_at": "2026-01-01T00:00:00"}

    Without normalization that dict would be stored as-is and later
    ``str()``/``json.dumps``-serialized into the LLM system message
    (system-prompt injection).  Rules:

    * ``str`` -> unchanged
    * ``dict`` with a ``'content'`` key -> ``str(value['content'])``
    * anything else (``None``, ``''``, numbers, dicts without ``'content'``,
      lists) -> ``''`` (falsy == "use factory default" downstream)
    """
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        content = value.get('content')
        if content is not None:
            return str(content)
    return ''


def _drop_legacy_use_container_registry(model_fields, values):
    """Legacy-data shim for the retired ``use_container_registry`` flag.

    While the field is still declared the caller's value is honoured untouched (no-op);
    once the declaration is removed (M1 step 5b) the raw key would trip ``extra="forbid"``,
    so the pop becomes load-bearing. Keeping the shim inert until then means step 5b can be
    reverted on its own without silently discarding a restored field's value.
    """
    if isinstance(values, dict) and 'use_container_registry' not in model_fields:
        values.pop('use_container_registry', None)
    return values


class SessionConfig(BaseModel):
    """Session-level configuration model.

    This is the subset of configuration that varies per session and can be
    modified by the frontend at runtime.  Fields that are global/infrastructure
    (e.g. RAG settings, logging, workspace path) live elsewhere.

    Mode defaults (NOT enforcement):
        ``mode`` supplies a DEFAULT tool preset and prompt resource, loaded
        once at construction / mode switch (see :meth:`enforce_mode_presets`)
        and written ONLY into fields the caller left UNSET: a supplied
        ``enabled_tools`` / ``system_prompt`` is the caller's own value and
        survives untouched.  Nothing is locked afterwards either:
        :meth:`update_tools` and :meth:`update_prompt` take effect in EVERY
        mode, so a user edit made in ``agent``/``engineer`` mode is stored
        rather than dropped.
    """

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode='before')
    def migrate_legacy_git_fields(cls, values):
        """Migrate removed legacy git fields to the canonical session permissions.

        The resource model is the canonical six
        (``git | filesystem | container | network | mcp | host_bash``) — the
        split ``git_read``/``git_write`` grains no longer exist.  ``extra='forbid'``
        would otherwise reject the legacy keys, so old persisted ``SessionConfig``
        JSON stays loadable (fail-closed):

        * top-level ``git_read`` (legacy read-grain override) is dropped;
        * top-level ``git_write == 'write'`` (legacy write-grain override) is
          folded into ``session_permissions['git'] = 'write'`` (a full
          git-write grant is the session git permission level ``'write'``);
          other ``git_write`` values are dropped;
        * the removed ``git_allow_worktree_commits`` flag: ``True`` folds the
          same way; ``False`` / absent is dropped.
        """
        if isinstance(values, dict):
            values.pop('git_read', None)
            grant_write = False
            if values.pop('git_write', None) == 'write':
                grant_write = True
            if values.pop('git_allow_worktree_commits', None) is True:
                grant_write = True
            if grant_write:
                perms = values.get('session_permissions')
                if not isinstance(perms, dict):
                    perms = {}
                    values['session_permissions'] = perms
                perms['git'] = 'write'
        return values

    @model_validator(mode='before')
    def drop_legacy_allow_host_resources(cls, values):
        """Drop the removed session-level ``allow_host_resources`` flag (host_bash now gates on the host_bash permission grain only)."""
        if isinstance(values, dict):
            values.pop('allow_host_resources', None)
        return values

    @model_validator(mode='before')
    def drop_legacy_use_container_registry(cls, values):
        """Retire-tolerant load of legacy session JSON; see _drop_legacy_use_container_registry."""
        return _drop_legacy_use_container_registry(cls.model_fields, values)

    # ── Fields ──────────────────────────────────────────────────────────

    enabled_tools: List[str] = Field(
        default_factory=list,
        description='List of enabled tool names for this session.',
    )
    workspace_path: Optional[str] = Field(
        default=None,
        description='Workspace/project directory path for this session',
    )
    workspace_id: Optional[str] = Field(
        default=None,
        description='Workspace/project identifier for this session',
    )
    system_prompt: Optional[str] = Field(
        default=None,
        description='Custom system prompt for this session.  When None, the factory default is used.',
    )
    system_prompt_addendum: Optional[str] = Field(
        default=None,
        description=(
            'Extra instructions APPENDED to the assembled system prompt, in every '
            'mode.  Distinct from ``system_prompt``: that one replaces the base '
            'prompt (in every mode), this one only ever adds and is therefore '
            'safe alongside a mode\'s own default prompt too.'
        ),
    )
    mode: Optional[str] = Field(
        default=None,
        description='Session mode — "agent", "engineer", or "custom".  Selects the DEFAULT tool preset and prompt resource loaded at construction / mode switch; it locks neither — update_tools()/update_prompt() still apply in every mode.',
    )
    max_turns: Optional[int] = Field(
        default=None,
        ge=1,
        description='Maximum conversation turns for this session.',
    )
    timeout_seconds: Optional[int] = Field(
        default=None,
        ge=1,
        description='Agent soft budget in seconds (None = AgentConfig default 300). '
                    'Distinct from provider_config.timeout (provider request timeout).',
    )
    token_limit: Optional[int] = Field(
        default=None,
        gt=0,
        description='Token budget for this session: how much the USER wants to spend '
                    'on context per call -- NOT the model\'s physical context window. '
                    'The critical (prune) threshold is the budget itself and the '
                    'warning fires 15,000 tokens below it. None = no preference '
                    'expressed, so AgentConfig applies DEFAULT_TOKEN_LIMIT (80,000).',
    )
    token_monitor_warning_threshold: Optional[int] = Field(
        default=None,
        ge=0,
        description='Token count threshold for warning state (None = derived from '
                    'token_limit as token_limit - 15,000).',
    )
    token_monitor_critical_threshold: Optional[int] = Field(
        default=None,
        ge=0,
        description='Token count threshold for critical state (None = derived from '
                    'token_limit: the budget itself).',
    )
    provider_id: Optional[str] = Field(
        default=None,
        description='Provider identifier for the LLM (e.g. "v4_flash").',
    )
    model: Optional[str] = Field(
        default=None,
        description='Model name for this session (e.g. "deepseek-v4-flash").',
    )
    api_key: Optional[str] = Field(
        default=None,
        description='API key for the provider.  Excluded from serialization.',
    )
    base_url: Optional[str] = Field(
        default=None,
        description='Base URL override for the LLM provider.',
    )
    model_override: Optional[str] = Field(
        default=None,
        description='Model name override (e.g. "deepseek-v4-flash").',
    )
    provider_config: Dict[str, Any] = Field(
        default_factory=dict,
        description='Extra provider-specific config (e.g. timeout, max_retries) forwarded to the LLM client.',
    )
    temperature: float = Field(
        default=0.7,
        description='Temperature for LLM sampling.',
    )
    session_permissions: Optional[Dict[str, Any]] = Field(
        default=None,
        description='Session-level permission overrides.',
    )
    use_workspace_lifecycle_manager: bool = Field(
        default=False,
        description='Enable the Workspace Lifecycle Manager for worker queries in this session (feature flag).',
    )
    worker_timeout_seconds: Optional[int] = Field(
        default=None,
        ge=1,
        description='Per-worker query timeout in seconds for sessions spawned from this session (None = factory default 600).',
    )
    worker_max_retries: Optional[int] = Field(
        default=None,
        ge=0,
        description='Per-worker retry limit for sessions spawned from this session (None = factory default 3).',
    )
    max_workers_per_session: Optional[int] = Field(
        default=None,
        ge=1,
        description='Maximum number of live worker threads this session may run at once (None = factory default 3).',
    )

    # ── Validators ──────────────────────────────────────────────────────

    @model_validator(mode='after')
    def enforce_mode_presets(self) -> 'SessionConfig':
        """Fill the mode's DEFAULT tool preset and prompt resource into UNSET fields.

        A mode SUPPLIES DEFAULTS, it does not ENFORCE them: the preset and the
        prompt resource are written only to a field the caller did NOT supply
        (pydantic v2 ``model_fields_set``).  A value the caller supplied --
        ``enabled_tools=[...]``, ``system_prompt="..."`` -- survives untouched,
        and a later :meth:`update_tools` / :meth:`update_prompt` replaces those
        values in every mode.

        The preset is an ALLOWLIST over the GATE-DERIVED offered set, never a
        grant: the BASE of the runtime tool list is what the security gate
        would offer for this session's effective profile
        (``security_gate.allowed_tool_names``), so a mode -- ``custom``
        included -- can only narrow that base and can never hand out a tool the
        gate refuses.
        """
        if not self.mode:
            return self
        supplied = self.model_fields_set
        if self.mode == 'custom':
            # Custom mode with no tools specified → populate default agent tools
            if self.enabled_tools is None:
                from agent.config.presets import get_tools_for_mode
                preset_tools = get_tools_for_mode('agent')
                if preset_tools:
                    object.__setattr__(self, 'enabled_tools', list(preset_tools))
            return self

        # ── tools ────────────────────────────────────
        # ONLY a field the caller did NOT supply takes the mode preset; a
        # supplied enabled_tools list (even an empty one) is the caller's own.
        if 'enabled_tools' not in supplied:
            from agent.config.presets import get_tools_for_mode
            preset_tools = get_tools_for_mode(self.mode)
            if preset_tools:
                object.__setattr__(self, 'enabled_tools', list(preset_tools))

        # ── system prompt ───────────────────────────────────
        # ONLY an EMPTY prompt (None / '') takes the mode's prompt resource; a
        # prompt the caller supplied is theirs and is left alone.
        if not (self.system_prompt or '').strip():
            from pathlib import Path
            resources_dir = Path(__file__).resolve().parent.parent.parent / 'resources'
            prompt_map = {
                'agent':     resources_dir / 'default_system_prompt.txt',
                'engineer':  resources_dir / 'engineer_system_prompt.txt',
            }
            prompt_path = prompt_map.get(self.mode)
            if prompt_path:
                try:
                    text = prompt_path.read_text(encoding='utf-8')
                    if text:
                        object.__setattr__(self, 'system_prompt', text)
                except (FileNotFoundError, IOError):
                    pass  # keep whatever prompt was already set

        return self

    # ── Mutators ────────────────────────────────────────────────────────

    def update_tools(self, new_tools: List[str]) -> None:
        """Update the enabled tools list.

        Replaces the tool list in EVERY mode (``agent``, ``engineer``,
        ``custom``): the mode supplies a default preset at construction time,
        it does not lock the list afterwards.  The list stays a NARROWING of the
        gate-derived offered set -- tools the security gate refuses for this
        session remain unavailable whatever is written here.
        """
        self.enabled_tools = list(new_tools)

    def update_prompt(self, new_prompt: Any) -> None:
        """Update the system prompt.

        Normalizes and assigns the prompt in EVERY mode (``agent``,
        ``engineer``, ``custom``): the mode's factory prompt is a default
        offered at construction time, not a lock on the field.

        ``new_prompt`` is normalized via :func:`normalize_system_prompt` before
        assignment, so a client-sent file-object dict
        (``{"name", "content", ...}``) can never be stored raw and later
        ``str()``/``json.dumps``-serialized into the LLM system message.
        ``SessionConfig.system_prompt`` is therefore always ``str`` after this
        method returns (``''`` == factory default, matching ``None`` semantics
        downstream).
        """
        self.system_prompt = normalize_system_prompt(new_prompt)

    def update_prompt_addendum(self, new_addendum: Any) -> None:
        """Update the system-prompt ADDENDUM.

        Accepted in EVERY mode like :meth:`update_prompt`: the addendum only
        ever appends to the assembled prompt, so it composes with a mode's
        default prompt instead of replacing it.  ``new_addendum`` is
        normalized through :func:`normalize_system_prompt` (same file-object
        dict defence), so the field is always ``str`` after this returns.
        """
        self.system_prompt_addendum = normalize_system_prompt(new_addendum)

    # ── Conversions ─────────────────────────────────────────────────────

    def to_agent_config(self, workspace_path: Optional[str] = None) -> 'AgentConfig':
        """Convert this ``SessionConfig`` to a full :class:`~agent.config.models.AgentConfig`.

        Lazy-imports ``AgentConfig`` at runtime to avoid circular imports.

        Args:
            workspace_path: Optional workspace path to inject into the AgentConfig.
                When omitted, ``self.workspace_path`` is used — the field is
                declared on this model, so a caller that already put the path
                on the session config must not have it silently dropped.

        Returns:
            An ``AgentConfig`` instance populated from session-level fields.
        """
        from agent.config.models import AgentConfig

        kwargs: Dict[str, Any] = {
            'enabled_tools': list(self.enabled_tools),
            'max_turns': self.max_turns or 100,
            'system_prompt': self.system_prompt or '',
            'system_prompt_addendum': self.system_prompt_addendum or '',
            'provider_id': self.provider_id or '',
            'api_key': self.api_key or '',
            'base_url': self.base_url or '',
            'model': self.model or '',
            'model_override': self.model_override or '',
            'temperature': self.temperature,
        }

        # Token budget + thresholds: the session's own ``token_limit`` is carried
        # through as the budget AgentConfig ladders from -- critical = the budget
        # itself, warning = the budget - 15,000; an explicit session threshold
        # always wins over that derivation.  When the session sets neither, both
        # keys are left ABSENT so nothing is invented here: AgentConfig then
        # applies DEFAULT_TOKEN_LIMIT (80,000), this machine's own working window
        # -- never the model's physical context window.
        # (The old ``or 65000`` here meant every session silently carried an
        # absolute number unrelated to the model it was talking to.)
        if self.token_limit is not None:
            kwargs['token_limit'] = self.token_limit
        if self.token_monitor_warning_threshold is not None:
            kwargs['token_monitor_warning_threshold'] = (
                self.token_monitor_warning_threshold
            )
        if self.token_monitor_critical_threshold is not None:
            kwargs['token_monitor_critical_threshold'] = (
                self.token_monitor_critical_threshold
            )

        if self.mode:
            kwargs['mode'] = self.mode

        # The explicit argument wins; otherwise fall back to the path carried
        # by the session config itself.  Dropping it here is what left
        # ``AgentConfig.workspace_path`` at None, which cascaded into
        # ``resolve_workspace_id(None)`` and the whole tool-permission chain
        # collapsing to a stale workspace.
        ws_path = workspace_path or self.workspace_path
        if ws_path:
            kwargs['workspace_path'] = ws_path

        if self.session_permissions is not None:
            sp_copy = dict(self.session_permissions)
        else:
            sp_copy = {}
        if sp_copy:
            kwargs['session_permissions'] = sp_copy

        if self.provider_config:
            kwargs['provider_config'] = dict(self.provider_config)

        kwargs['use_workspace_lifecycle_manager'] = bool(self.use_workspace_lifecycle_manager)
        if self.max_workers_per_session is not None:
            kwargs['max_workers_per_session'] = self.max_workers_per_session
        if self.worker_timeout_seconds is not None:
            kwargs['worker_timeout_seconds'] = self.worker_timeout_seconds
        if self.worker_max_retries is not None:
            kwargs['worker_max_retries'] = self.worker_max_retries

        if self.timeout_seconds is not None:
            kwargs['timeout_seconds'] = self.timeout_seconds

        return AgentConfig(**kwargs)

    @classmethod
    def from_factory(cls, mode: str = 'custom', workspace_path: str = '', **kwargs) -> 'SessionConfig':
        """Create a default SessionConfig."""
        return cls(
            mode=mode,
            workspace_path=workspace_path or None,
            **kwargs
        )

    @classmethod
    def from_agent_config(cls, cfg: Any, **overrides: Any) -> 'SessionConfig':
        """Build a ``SessionConfig`` from a full :class:`~agent.config.models.AgentConfig`.

        The inverse of :meth:`to_agent_config`: keeps only the fields this model
        declares (``AgentConfig`` is a superset), drops ``None`` values so the
        model defaults apply, and lets *overrides* supply bridge-known values
        that the ``AgentConfig`` does not carry (``workspace_id``, for one —
        ``AgentConfig`` has no such field, only the deprecated
        ``workspace_path``).

        This method was missing while :mod:`web_ui.backend.bridge` and
        :mod:`agent.presenter.session_lifecycle` both already called it, so
        every call raised ``AttributeError`` at runtime; the bridge swallowed
        it and continued with ``_session_config = None``.

        Args:
            cfg: An ``AgentConfig``, a pydantic model, or a plain mapping.
            **overrides: Extra ``SessionConfig`` field values (highest priority).

        Returns:
            A ``SessionConfig`` populated from *cfg* plus *overrides*.
        """
        if cfg is None:
            payload: Dict[str, Any] = {}
        elif hasattr(cfg, 'model_dump'):
            payload = cfg.model_dump()
        elif isinstance(cfg, dict):
            payload = dict(cfg)
        else:
            raise TypeError(
                f"from_agent_config() expects an AgentConfig or mapping, got {type(cfg)!r}"
            )

        data = {
            k: v for k, v in payload.items()
            if k in cls.model_fields and v is not None
        }
        data.update({
            k: v for k, v in overrides.items()
            if k in cls.model_fields and v is not None
        })
        return cls(**data)
