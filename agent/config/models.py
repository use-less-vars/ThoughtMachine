"""
Configuration models for the ThoughtMachine agent.
"""
from typing import ClassVar, Optional, Callable, List, Any, Dict, FrozenSet, Literal, Tuple, Iterable
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from pydantic import BaseModel, Field, field_validator, model_validator, model_serializer, ConfigDict
from agent.logging import log
from agent.config.secret import Secret
from agent.config.presets import AGENT_TOOLS, ENGINEER_TOOLS
from agent.models.worker_definition import ignore_permission_footprint
from thoughtmachine.security import SessionPermissions
from thoughtmachine.timeout_constants import SOFT_BUDGET_FALLBACK_SECONDS


# Legacy class names (configs written before the naming cleanup, e.g.
# enabled_tools: ["GitInfoTool"]) map onto the stable tool names so they keep
# working after GitInfoTool -> GitReadTool.
_LEGACY_TOOL_NAMES = {
    "GitInfoTool": "git_read",
    "GitWriteTool": "git_write",
}


def _tool_matches_names(cls, names) -> bool:
    """The ONE tool-name matching rule used for every filter in this module.

    Stable ``tool_name()`` first, then the class ``__name__``, so any registry,
    preset or allowlist holding either identifier matches.  Deliberately not a
    second canonicalisation: a parallel matcher is how the two-universe hazard
    (a tool resolvable at spawn but filtered out at run time) creeps back in.
    """
    return cls.tool_name() in names or cls.__name__ in names


def _default_enabled_tools() -> List[str]:
    """Default ``enabled_tools``: the simplified toolset, read at CALL time.

    ``tools.SIMPLIFIED_TOOL_CLASSES`` is REBOUND (not mutated) by
    ``tools/__init__.py`` on every registration (``register_tool`` /
    ``register_tool_class`` / ``_update_simplified_toolset``), so a
    module-level ``from tools import SIMPLIFIED_TOOL_CLASSES`` is a by-value
    snapshot that goes stale -- and is EMPTY when this module is imported
    while the ``tools`` package is still mid-init
    (``tools/__init__`` -> ``tools.container_control`` ->
    ``agent.config.defaults`` -> ``agent.config/__init__`` -> here), which left
    ``AgentConfig(mode='custom').enabled_tools == []`` and every runtime tool
    list empty.  Read the LIVE registry through the accessor, at call time.
    """
    from tools import simplified_tool_classes
    return [cls.tool_name() for cls in simplified_tool_classes()]


def normalize_base_url(url: Optional[str]) -> Optional[str]:
    """Canonicalise a ``base_url`` for *comparison* purposes only.

    Two spellings of the same endpoint must not look like a config change, so
    the scheme and host are lowercased and trailing ``/`` characters are
    stripped from the path::

        'https://API.DeepSeek.com/v1/'  ->  'https://api.deepseek.com/v1'
        'https://api.deepseek.com'      ->  'https://api.deepseek.com'

    The path is left otherwise untouched (it is case-sensitive on most
    servers), ``None`` and blank strings both become ``None``, and the result
    never ends with ``/``.  Unparseable input falls back to a stripped,
    lowercased, trailing-``/``-free copy of the input.  This function never
    raises.

    WARNING - do NOT add, remove, strip or otherwise canonicalise a ``/v1``
    (or any other) path suffix here.  ``https://api.openai.com/v1`` and
    ``https://api.openai.com`` are *different* endpoints - the bare host
    returns 404 - so they must stay unequal.  Collapsing the version segment
    would silently rewrite the request routing of a live session.
    """
    if url is None:
        return None
    text = url.strip()
    if not text:
        return None
    try:
        parts = urlsplit(text)
    except Exception:
        # Malformed URL (e.g. a broken IPv6 literal): never raise, just apply
        # the crude normalisation the caller can still compare.
        return text.lower().rstrip('/') or None
    normalized = urlunsplit((
        parts.scheme.lower(),
        parts.netloc.lower(),
        parts.path.rstrip('/'),
        parts.query,
        parts.fragment,
    ))
    return normalized.rstrip('/') or None


# Category constants for AgentConfig fields
RESTART_REQUIRED = "restart_required"
HOT_SWAPPABLE = "hot_swappable"
SESSION_IDENTITY = "session_identity"
GLOBAL_STATIC = "global_static"

#: The context budget a session gets when it expresses NO preference: 80,000
#: tokens.
#:
#: This is HOW MUCH THE USER WANTS TO SPEND per call, not what the model can
#: hold, and it is deliberately independent of any model's physical context
#: window.  A small working window is a design choice -- 400k of context
#: cannot be summarised into a good summary, so the machine keeps the window
#: small, lets workers plough through it on noisy tasks and relies on pruning
#: plus a dense knowledge base.  This machine was built on 80k and worked well
#: on it for a long time.  A model's physical window may VALIDATE a number (a
#: user must not ask for more than exists); it must never SET one.
DEFAULT_TOKEN_LIMIT = 80_000

#: Where the warning sits inside a declared ``token_limit``: this many tokens
#: BELOW it.  The critical (prune) point IS the budget itself, so a session
#: declaring 200,000 warns at 185,000 and goes critical at 200,000.
#: An ABSOLUTE offset, never a fraction of the budget: a ratio makes the
#: warning point move whenever the budget moves, which is not what a warning
#: about "15,000 tokens left before pruning" means.
TOKEN_LIMIT_WARNING_OFFSET = 15_000


#: The ONE declaration of which ``AgentConfig`` fields force a process respawn
#: when their value changes.
#:
#: Every consumer derives from this tuple -- ``agent.core.agent
#: .config_requires_respawn`` (the authority ``Agent._can_hot_swap`` delegates
#: to) through :func:`respawn_fields_differ`, and ``agent.config.audit
#: .restart_required_for`` through ``RESTART_BLOCKING_FIELDS`` -- so the three
#: copies that used to live here, in ``agent/core/agent.py`` and in ``audit.py``
#: cannot drift apart.
#:
#: Membership is a BEHAVIOURAL fact (does ``Agent._hot_swap`` /
#: ``Agent.restart`` rebuild the component that owns the field?), and it is
#: deliberately NOT derived from :attr:`AgentConfig.FIELD_CATEGORIES`:
#: ``RESTART_REQUIRED`` there is UI metadata answering a different question
#: (``mode``, the ``rag_*``/``kb_*`` groups, ``provider_id`` ... are marked
#: there for their settings screens while no hot-swap decision reads them).
#: ``auth`` belongs here for the same reason it is ``RESTART_REQUIRED`` in the
#: categories: the auth spec (``mode`` / ``header_name`` / ``env_var``) is an
#: input to the provider client's CONSTRUCTION.  Hot-swapping it would leave
#: the running client authenticating by the old rule while the config claims
#: the new one, so it must respawn.
#:
#: The categories answer a wider question (which settings screens should warn
#: that a change is not live yet), so some ``RESTART_REQUIRED`` fields are
#: deliberately NOT compared here.  Those are not left to chance: every one of
#: them is named in :data:`RESPAWN_REQUIRED_EXCEPTIONS` with its reason, and
#: ``tests/test_config_respawn_single_source.py`` fails if a new
#: ``RESTART_REQUIRED`` field lands outside both tables.
RESPAWN_BLOCKING_FIELDS: Tuple[str, ...] = (
    'provider_type',
    'model',
    'api_key',
    'base_url',
    'vendor',
    'system_prompt',
    'system_prompt_addendum',
    'workspace_path',
    'worktree_root',
    'provider_config',
    'auth',
)

#: ``RESTART_REQUIRED`` fields in :attr:`AgentConfig.FIELD_CATEGORIES` that are
#: deliberately NOT compared by :func:`respawn_fields_differ`, each with the
#: reason the two answers may differ.  This table is the ONLY place such an
#: exception may be recorded -- the consistency test walks it against the
#: categories, so a new field cannot land in the gap unnoticed, and an entry
#: that stops being ``RESTART_REQUIRED`` fails the test as stale.
RESPAWN_REQUIRED_EXCEPTIONS: Dict[str, str] = {
    'stop_check': (
        'A live callable, not configuration: re-bound per run by the controller '
        'and excluded from config diffs too (_config_diff skips it), so '
        'comparing or probing it is meaningless.'
    ),
    'mode': (
        'Folded into enabled_tools when the agent config is seeded; the live '
        'tool set -- which IS hot-swappable -- is what governs a running '
        'session, so nothing reads mode again mid-session.'
    ),
    'provider_id': (
        'Consumed while the session config is resolved into provider fields, '
        'before an Agent exists; nothing in the agent stack consults it '
        'afterwards, so a live session cannot hold a stale copy.'
    ),
    'model_override': (
        'Same lifetime as provider_id: applied during provider-field '
        'resolution, not read by any live component.'
    ),
    'rag_enabled': (
        'Not consulted anywhere in the agent/tool stack today (no reader '
        'outside the AgentConfig helpers), so no live component can go stale; '
        'the category exists for the settings screen.'
    ),
    'rag_embedding_model': 'As rag_enabled: no runtime reader to go stale.',
    'rag_vector_store_path': 'As rag_enabled: no runtime reader to go stale.',
    'rag_chunk_size': 'As rag_enabled: no runtime reader to go stale.',
    'rag_chunk_overlap': 'As rag_enabled: no runtime reader to go stale.',
    'rag_batch_size': 'As rag_enabled: no runtime reader to go stale.',
    'rag_truncate_dim': 'As rag_enabled: no runtime reader to go stale.',
    'kb_enabled': (
        'As rag_enabled: read only by the AgentConfig KB helpers / settings '
        'surface, never by a live turn.'
    ),
    'kb_path': 'As kb_enabled: no runtime reader to go stale.',
}


def respawn_compare_value(field_name: str, value: Any) -> Any:
    """Normalise *value* of *field_name* for the respawn comparison.

    Two fields are compared under a rule rather than with a plain ``!=``:
    ``base_url`` through :func:`normalize_base_url` (a trailing slash or a
    case-folded host is not a configuration change), and
    ``system_prompt_addendum`` treating ``None`` and ``''`` as the same
    "no addendum".  Everything else compares as-is.
    """
    if field_name == 'base_url':
        return normalize_base_url(value)
    if field_name == 'system_prompt_addendum':
        return value or ''
    # ``auth`` deliberately has NO rule: it is a fully materialised dict of the
    # three wire facts (mode / header_name / env_var), written whole by the
    # profile path, so structural ``!=`` is exactly the question to ask.  Any
    # normalisation here would be a second opinion about what "the same auth"
    # means, which is the kind of drift this module exists to prevent.
    return value


def respawn_fields_differ(old_config: Any, new_config: Any) -> bool:
    """True when any :data:`RESPAWN_BLOCKING_FIELDS` value differs.

    The comparison body behind
    :func:`agent.core.agent.config_requires_respawn`, kept next to the field
    list so the list and the rule that compares each member live together.
    """
    for field_name in RESPAWN_BLOCKING_FIELDS:
        if field_name == 'system_prompt_addendum':
            old_value = getattr(old_config, field_name, '')
            new_value = getattr(new_config, field_name, '')
        else:
            old_value = getattr(old_config, field_name)
            new_value = getattr(new_config, field_name)
        if respawn_compare_value(field_name, old_value) != respawn_compare_value(
            field_name, new_value
        ):
            return True
    return False


class AgentConfig(BaseModel):
    """Main configuration model for the ThoughtMachine agent."""

    #: Maps each field name to its category for driving GUI behavior and update logic.
    FIELD_CATEGORIES: ClassVar[Dict[str, str]] = {
        'provider_type': RESTART_REQUIRED,
        'model': RESTART_REQUIRED,
        'api_key': RESTART_REQUIRED,
        'base_url': RESTART_REQUIRED,
        'vendor': RESTART_REQUIRED,
        'temperature': HOT_SWAPPABLE,
        'stop_check': RESTART_REQUIRED,
        'provider_config': RESTART_REQUIRED,
        'auth': RESTART_REQUIRED,
        'max_turns': HOT_SWAPPABLE,
        'system_prompt': RESTART_REQUIRED,
        'system_prompt_addendum': RESTART_REQUIRED,
        'token_limit': HOT_SWAPPABLE,
        'reasoning_effort': HOT_SWAPPABLE,
        'token_monitor_warning_threshold': HOT_SWAPPABLE,
        'token_monitor_critical_threshold': HOT_SWAPPABLE,
        'turn_monitor_enabled': HOT_SWAPPABLE,
        'enable_logging': GLOBAL_STATIC,
        'log_dir': GLOBAL_STATIC,
        'log_level': GLOBAL_STATIC,
        'enable_file_logging': GLOBAL_STATIC,
        'jsonl_format': GLOBAL_STATIC,
        'log_categories': GLOBAL_STATIC,
        'max_file_size_mb': GLOBAL_STATIC,
        'max_backup_files': GLOBAL_STATIC,
        'workspace_path': RESTART_REQUIRED,  # DEPRECATED: tools should resolve via SessionRegistry → WorkspaceRegistry instead
        'worktree_root': RESTART_REQUIRED,
        'detail': HOT_SWAPPABLE,
        'rag_enabled': RESTART_REQUIRED,
        'rag_embedding_model': RESTART_REQUIRED,
        'rag_vector_store_path': RESTART_REQUIRED,
        'rag_chunk_size': RESTART_REQUIRED,
        'rag_chunk_overlap': RESTART_REQUIRED,
        'rag_batch_size': RESTART_REQUIRED,
        'rag_truncate_dim': RESTART_REQUIRED,
        'kb_enabled': RESTART_REQUIRED,
        'kb_path': RESTART_REQUIRED,
        'tool_output_token_limit': HOT_SWAPPABLE,
        'enabled_tools': HOT_SWAPPABLE,
        'provider_id': RESTART_REQUIRED,
        'model_override': RESTART_REQUIRED,
        'session_permissions': HOT_SWAPPABLE,
        'timeout_seconds': HOT_SWAPPABLE,
        'time_monitor_enabled': HOT_SWAPPABLE,
        'time_warning_threshold': HOT_SWAPPABLE,
        'worker_mode': HOT_SWAPPABLE,
        'max_workers_per_session': HOT_SWAPPABLE,
        'worker_timeout_seconds': HOT_SWAPPABLE,
        'worker_max_retries': HOT_SWAPPABLE,
        'use_workspace_lifecycle_manager': HOT_SWAPPABLE,
        'mode': RESTART_REQUIRED,
    }

    api_key: str = Field(default='', exclude=True)

    @field_validator('api_key', mode='after')
    def _wrap_api_key_as_secret(cls, v):
        """Wrap the key in :class:`~agent.config.secret.Secret`.

        The wrapper's ``__str__``/``__repr__``/``__format__`` render
        ``<secret>``, so interpolating ``config.api_key`` into any log line,
        f-string, ``print()`` or container ``repr()`` cannot leak it.

        The field stays annotated as ``str`` (``Secret`` *is* a ``str``) so
        equality, truthiness, membership and every existing ``isinstance(v,
        str)`` check keep working unchanged.  The empty default is left as a
        plain ``""`` so "no key configured" behaves exactly as before.
        """
        if v == '' or isinstance(v, Secret):
            return v
        return Secret(v)
    worker_mode: bool = False
    base_url: str = 'https://api.deepseek.com'
    model: str = 'deepseek-reasoner'
    # NOTE: str (not Literal) so that provider plugins registered via
    # ProviderFactory.register_provider() — e.g. ``mock`` during tests —
    # are accepted by Pydantic validation.  Runtime validation happens
    # inside ProviderFactory.create_provider().
    provider_type: str = 'openai_compatible'
    #: Model-catalogue vendor id this provider's models belong to, carried
    #: from the active provider profile (which infers it, see
    #: ``provider_profile.normalise_protocol_fields``).  ``None`` means the
    #: catalogue does not know it, so capability/pricing lookups fall back to
    #: their own behaviour instead of borrowing another vendor's entry.
    vendor: Optional[str] = None
    provider_config: Dict[str, Any] = Field(default_factory=dict)
    #: How the provider presents its key on the wire (``mode``/``header_name``/
    #: ``env_var``), carried from the active provider profile.  Vocabulary
    #: only -- it never holds the key itself.  Empty means "whatever the
    #: protocol's default is", which is exactly what the factory falls back to.
    auth: Dict[str, str] = Field(default_factory=dict)
    provider_id: Optional[str] = Field(default=None, description='Active provider profile id from providers.json')
    model_override: Optional[str] = Field(default=None, description='Override model from the profile (leaves provider_id intact)')
    temperature: float = 0.2
    max_turns: int = 100
    max_workers_per_session: Optional[int] = Field(
        default=None,
        ge=1,
        description='Maximum number of live worker threads a session may run at once (None = factory default 3)',
    )
    worker_timeout_seconds: Optional[int] = Field(
        default=None,
        ge=1,
        description='Per-worker query timeout in seconds (None = factory default WORKER_TIMEOUT_SECONDS)',
    )
    worker_max_retries: Optional[int] = Field(
        default=None,
        ge=0,
        description='Maximum number of retries for a worker query (None = factory default WORKER_MAX_RETRIES)',
    )
    stop_check: Optional[Callable[[], bool]] = Field(default=None, description='Runtime stop-check callback. Called periodically during agent execution to check if processing should be aborted. Return True to signal stop. Not serialised to/from JSON config.')
    mode: str = Field(default="agent", description='Session mode: "agent", "engineer", or "custom". Determines the default system prompt used when no explicit system prompt is provided.')
    system_prompt: Optional[str] = None
    token_limit: Optional[int] = Field(default=None, gt=0, description='Context budget in tokens: how much the USER wants to spend on context per call (must be a positive integer). None (the default) = no preference expressed, so the session gets DEFAULT_TOKEN_LIMIT (80,000) -- the machine\'s own working window, never the model\'s physical context window. The critical (prune) point is the budget itself and the warning fires TOKEN_LIMIT_WARNING_OFFSET (15,000) below it, unless token_monitor_warning_threshold / token_monitor_critical_threshold are set explicitly.')
    reasoning_effort: Optional[str] = Field(default=None, description='Reasoning effort requested for this agent (e.g. "low"/"medium"/"high"). Declared INTENT, not a capability claim: it is stored even when the model does not advertise effort support, and the mismatch is reported in the effective-config payload rather than guessed at or silently dropped. None (the default) means no effort is requested and nothing is sent on the wire. A per-request parameter, so changing it mid-session does not respawn.')
    token_monitor_warning_threshold: Optional[int] = Field(default=None, description='Token count threshold for warning state. None = derived from token_limit as token_limit - TOKEN_LIMIT_WARNING_OFFSET (15,000); an explicit value always wins.')
    token_monitor_critical_threshold: Optional[int] = Field(default=None, description='Token count threshold for critical warning state. None = derived from token_limit (the budget itself); an explicit value always wins.')
    turn_monitor_enabled: bool = Field(default=True, description='Enable automatic turn limit warnings')

    enable_logging: bool = Field(default=True, description='Enable agent logging')
    log_dir: Optional[str] = Field(default=None, description='Directory for log files (None = canonical vault ~/.thoughtmachine/logs)')
    log_level: str = Field(default='INFO', description='Logging level (DEBUG, INFO, WARNING, ERROR, CRITICAL)')
    enable_file_logging: bool = Field(default=True, description='Write logs to files')
    jsonl_format: bool = Field(default=True, description='Use JSONL format for log files')
    log_categories: List[str] = Field(default_factory=lambda: ['SESSION', 'LLM', 'TOOLS'], description='List of log categories to enable (SESSION, UI, LLM, TOOLS, SECURITY, PERFORMANCE). Can be overridden by AGENT_LOG_CATEGORIES environment variable.')
    max_file_size_mb: int = Field(default=10, description='Maximum log file size in MB before rotation')
    max_backup_files: int = Field(default=5, description='Maximum number of backup log files to keep')
    workspace_path: Optional[str] = Field(default=None, description='[DEPRECATED] Root directory for file operations (None = unrestricted). Tools should resolve workspace path via SessionRegistry → WorkspaceRegistry instead of relying on this field.')
    worktree_root: Optional[str] = Field(default=None, description='Optional narrower root for path-anchored tool operations (e.g. a git worktree inside the registered workspace). None = use the registered workspace root. Must be an existing directory inside the registered workspace; invalid values fail closed with ValueError.')
    rag_enabled: bool = Field(default=False, description='Enable RAG functionality')
    rag_embedding_model: str = Field(default='BAAI/bge-small-en-v1.5', description='Model name for sentence-transformers embeddings')
    rag_vector_store_path: Optional[str] = Field(default=None, description='Path to vector store database (None = default .thoughtmachine/rag/)')
    rag_chunk_size: int = Field(default=1500, description='Size of text chunks for RAG indexing (characters)')
    rag_chunk_overlap: int = Field(default=200, description='Overlap between chunks for RAG indexing (characters)')
    rag_batch_size: int = Field(default=16, description='Batch size for embedding generation in RAG indexing')
    rag_truncate_dim: int = Field(default=256, description='Dimension to truncate embeddings to for memory efficiency')
    kb_enabled: bool = Field(default=True, description="Enable the project knowledge base")
    kb_path: Optional[str] = Field(default=None, description="Path to knowledge base directory (None = default .thoughtmachine/knowledge/)")
    tool_output_token_limit: int = Field(default=10000, description='Maximum token limit for tool outputs (default 10,000 tokens)')
    detail: Literal['minimal', 'normal', 'verbose'] = Field(default='normal', description='Detail level for event display')
    enabled_tools: List[str] = Field(default_factory=_default_enabled_tools, description='List of enabled tool names (stable tool_name(); legacy class names also accepted)')
    # Defence in depth (capability registry phase 2): the tool names a frozen
    # ``CapabilityRegistry`` resolved for THIS instance.  ``None`` (the default)
    # means "no narrowing", so the main agent and every pre-registry path keep
    # exactly the gate-derived behaviour.  When set, the runtime tool list
    # becomes the INTERSECTION of the BASE -- the gate-derived offered set (see
    # ``security_gate.allowed_tool_names``) -- ``enabled_tools`` and this set
    # (see ``get_filtered_tool_classes``).  Neither ``enabled_tools`` nor this
    # set is ever a BASE: both only NARROW, so a bug that widens
    # ``enabled_tools`` cannot widen real tool availability.
    resolved_tool_names: Optional[FrozenSet[str]] = Field(default=None, description='Resolved capability-registry tool names; None means no narrowing beyond enabled_tools')
    timeout_seconds: int = Field(default=SOFT_BUDGET_FALLBACK_SECONDS, description='Maximum runtime in seconds before timeout')
    time_monitor_enabled: bool = Field(default=False, description='Enable time-based execution monitoring')
    time_warning_threshold: int = Field(default=240, description='Elapsed seconds at which a time warning is issued (default 80% of timeout)')
    session_permissions: SessionPermissions = Field(
        default_factory=SessionPermissions,
        description='Session permissions profile controlling tool access categories.',
    )
    use_workspace_lifecycle_manager: bool = Field(
        default=False,
        description='Enable the Workspace Lifecycle Manager for worker queries (feature flag).',
    )
    #: Operator instructions appended to the assembled system prompt in EVERY
    #: mode.  Additive by design: it can neither replace the mode factory prompt
    #: (``agent`` / ``engineer``) nor be replaced by it, and the
    #: ``~/.thoughtmachine/custom_system_prompt.txt`` precedence cannot reach it
    #: (that precedence only rewrites ``system_prompt``).  Rendered by
    #: ``LLMClient.ensure_system_prompt``, so it lands on the next turn after a
    #: config apply.
    system_prompt_addendum: str = Field(
        default='',
        description=(
            'Extra instructions appended to the assembled system prompt in every mode.'
        ),
    )

    @field_validator('system_prompt')
    def load_default_system_prompt(cls, v):
        """Load the system prompt with the following precedence:

        1. ``~/.thoughtmachine/custom_system_prompt.txt`` (if it exists and is non-empty)
        2. Explicit value passed to constructor (if non-empty)

        The mode-specific DEFAULT (``resources/default_system_prompt.txt`` for
        ``"agent"`` mode, ``resources/engineer_system_prompt.txt`` for
        ``"engineer"`` mode) is handled by ``_apply_mode_system_prompt``
        after all fields have been validated -- and it only fills the field
        when this validator left it ``None`` (an empty/absent prompt); a
        prompt returned here is never overwritten.
        """
        from pathlib import Path
        # 1. Check custom_system_prompt.txt first
        custom_path = Path.home() / '.thoughtmachine' / 'custom_system_prompt.txt'
        if custom_path.exists():
            try:
                text = custom_path.read_text(encoding='utf-8').strip()
                if text:
                    return text
            except (FileNotFoundError, IOError) as exc:
                log.warning('Could not read custom system prompt from %s: %s', custom_path, exc)
        # 2. Use the explicit value if non-empty
        if v is not None and (isinstance(v, str) and v.strip() != ''):
            return v
        # 3. Leave as None so the after-validator can apply mode-specific fallback
        return None

    @field_validator('enabled_tools')
    def filter_search_codebase_tool(cls, v, info):
        """Ensure SearchCodebaseTool and KnowledgeBaseTool are only available when their respective features are enabled."""
        rag_enabled = info.data.get('rag_enabled', False)
        kb_enabled = info.data.get('kb_enabled', True)
        filtered = list(v)
        if not rag_enabled:
            filtered = [tool for tool in filtered if tool != 'SearchCodebaseTool']
        if not kb_enabled:
            filtered = [tool for tool in filtered if tool != 'KnowledgeBaseTool']
        if filtered != v:
            return filtered
        return v

    @model_validator(mode='before')
    def map_agent_soft_budget_seconds(cls, values):
        """Map the ``agent_soft_budget_seconds`` config key onto ``timeout_seconds``.

        The shipped factory config (``resources/default_config.json``) carries
        ``agent_soft_budget_seconds`` (300). When that key is present and no
        explicit ``timeout_seconds`` is supplied, it becomes the soft-budget
        value; when the key is absent, the field default
        (``SOFT_BUDGET_FALLBACK_SECONDS`` = 300) applies.
        """
        if isinstance(values, dict):
            budget = values.pop('agent_soft_budget_seconds', None)
            if budget is not None and 'timeout_seconds' not in values:
                values['timeout_seconds'] = budget
        return values

    @model_validator(mode='before')
    def migrate_git_allow_worktree_commits(cls, values):
        """Migrate the removed ``git_allow_worktree_commits`` flag.

        The legacy operator flag is folded into the canonical session git
        permission: ``True`` -> ``session_permissions['git'] = 'write'`` (the
        flag only ever enabled the ``write`` level; the split
        ``git_read``/``git_write`` grains no longer exist).
        ``False`` / absent -> no change (default remains fail-closed).
        Handles ``session_permissions`` already being a
        :class:`~thoughtmachine.security.SessionPermissions` instance by
        round-tripping through ``to_dict()``.
        """
        if isinstance(values, dict):
            legacy = values.pop('git_allow_worktree_commits', None)
            if legacy is True:
                sp = values.get('session_permissions')
                if isinstance(sp, SessionPermissions):
                    sp = sp.to_dict()
                if not isinstance(sp, dict):
                    sp = {}
                sp['git'] = 'write'
                values['session_permissions'] = sp
        return values

    @model_validator(mode='before')
    def _ignore_permission_footprint(cls, values):
        """Warn once and DISCARD the removed worker permission-footprint key.

        Routes through the single helper shared with ``WorkerDefinition``, so
        the deprecation message and the "supplied" rule have exactly one
        definition.  The field is gone from the model, and this model declares
        ``extra='forbid'``, so a legacy payload would be REJECTED outright if
        the key were left in place: the helper removes it (from a copy, never
        the caller's mapping) before field validation runs, which keeps old
        data loadable while every other unknown key is still an error.
        """
        return ignore_permission_footprint(values, 'permission_footprint')

    @model_validator(mode='after')
    def _apply_mode_system_prompt(self):
        """Fill the mode's DEFAULT prompt and tool preset into UNSET fields.

        A mode SUPPLIES DEFAULTS, it does not ENFORCE them.  A field the caller
        supplied is the caller's value and survives untouched; the mode default
        only fills what the caller left out (pydantic v2 ``model_fields_set``
        tells the two apart):

        - ``system_prompt`` -- filled with the mode's prompt resource when the
          field is EMPTY (``None`` / ``''``; the ``load_default_system_prompt``
          field validator maps ``''`` to ``None`` precisely so the default can
          fill it, and a prompt it loaded from
          ``~/.thoughtmachine/custom_system_prompt.txt`` is non-empty and is
          therefore kept):

          * ``"agent"``     -> ``resources/default_system_prompt.txt``
          * ``"engineer"``  -> ``resources/engineer_system_prompt.txt``

        - ``enabled_tools`` -- replaced with the mode preset (``AGENT_TOOLS`` /
          ``ENGINEER_TOOLS``) ONLY when the field was NOT supplied.  The
          ``default_factory`` value is not a supplied value, so a bare
          ``AgentConfig(mode="engineer")`` still gets ``ENGINEER_TOOLS``, while
          an ``enabled_tools=[...]`` from the caller survives verbatim
          (including an explicitly supplied ``[]``).
        - ``"custom"`` -- no mode default at all: both fields stand as given.

        Worker-mode configs (``worker_mode=True``, built by
        ``WorkerThread._build_agent_config``) are exempt: they carry their
        definition-provided system prompt and blocklist-filtered enabled_tools,
        so neither the factory prompt nor the mode preset is applied.
        """
        # Workers carry their definition-provided system prompt + blocklist-filtered
        # enabled_tools (tools/workspace/worker.py). The mode default prompt /
        # tool-preset must NOT apply to them.
        if self.worker_mode:
            return self
        supplied = self.model_fields_set
        resources_dir = Path(__file__).resolve().parent.parent.parent / 'resources'
        # system_prompt: a default only fills an EMPTY field. A prompt the caller
        # supplied -- or one the field validator loaded from the custom prompt
        # file -- is non-empty here and is therefore left untouched.
        if not (self.system_prompt or '').strip():
            if self.mode == 'agent':
                prompt_path = resources_dir / 'default_system_prompt.txt'
            elif self.mode == 'engineer':
                prompt_path = resources_dir / 'engineer_system_prompt.txt'
            else:
                prompt_path = None
            if prompt_path is not None:
                try:
                    text = prompt_path.read_text(encoding='utf-8')
                    if text:
                        object.__setattr__(self, 'system_prompt', text)
                except (FileNotFoundError, IOError) as exc:
                    log.warning('Could not load %s system prompt from %s: %s', self.mode, prompt_path, exc)
        # enabled_tools: the mode preset is a DEFAULT for a field the caller did
        # NOT supply; anything present in model_fields_set is the caller's own
        # list and survives untouched. mode == 'custom' has no mode preset.
        if 'enabled_tools' not in supplied:
            if self.mode == 'agent':
                object.__setattr__(self, 'enabled_tools', list(AGENT_TOOLS))
            elif self.mode == 'engineer':
                object.__setattr__(self, 'enabled_tools', list(ENGINEER_TOOLS))
        return self

    @model_validator(mode='after')
    def filter_default_enabled_tools(self):
        """Filter SearchCodebaseTool and KnowledgeBaseTool from default enabled_tools when their respective features are disabled."""
        if self.enabled_tools:
            filtered = list(self.enabled_tools)
            if not self.rag_enabled:
                filtered = [tool for tool in filtered if tool != 'SearchCodebaseTool']
            if not self.kb_enabled:
                filtered = [tool for tool in filtered if tool != 'KnowledgeBaseTool']
            if filtered != self.enabled_tools:
                object.__setattr__(self, 'enabled_tools', filtered)
        return self

    @model_validator(mode='after')
    def derive_token_monitor_thresholds(self):
        """Give an unset session the default budget and fill its thresholds.

        ``token_limit`` is HOW MUCH THE USER WANTS TO SPEND on context per
        call -- not what the model can physically hold.  A session that
        expresses no preference gets :data:`DEFAULT_TOKEN_LIMIT` (80,000):
        this machine's own working window, deliberately independent of the
        model's physical context window.  Nothing here consults a model's
        window; the catalogue's ``context_window`` may validate a number a
        user asked for, it never sets one.

        The ladder is ABSOLUTE inside the budget: the critical (prune) point
        IS the budget and the warning fires
        :data:`TOKEN_LIMIT_WARNING_OFFSET` (15,000) below it.  A session
        declaring 200,000 therefore warns at 185,000 and goes critical at
        200,000, and an unset session behaves exactly like one declaring
        80,000: critical 80,000, warning 65,000.

        An explicit user/worker/session value always wins -- derivation only
        fills a value nobody set.
        """
        if self.token_limit is None:
            object.__setattr__(self, 'token_limit', DEFAULT_TOKEN_LIMIT)
        limit = self.token_limit
        if self.token_monitor_warning_threshold is None:
            object.__setattr__(
                self, 'token_monitor_warning_threshold',
                max(1, limit - TOKEN_LIMIT_WARNING_OFFSET),
            )
        if self.token_monitor_critical_threshold is None:
            object.__setattr__(
                self, 'token_monitor_critical_threshold',
                max(1, limit),
            )
        return self

    @model_serializer(mode='wrap')
    def _serialize_stop_check(self, handler):
        """Exclude stop_check from serialization — it's a runtime-only callable."""
        d = handler(self)
        d.pop('stop_check', None)
        return d

    def get_filtered_tool_classes(
        self, enabled_tools=None, allowed_names=None, gate_names=None
    ):
        """Get tool classes filtered based on rag_enabled, the gate-derived
        offered set and enabled_tools.

        The BASE of the returned list is the GATE-DERIVED set: the tools the
        security gate would actually offer for this session's effective
        profile (see ``security_gate.allowed_tool_names``).  Every other
        filter here -- ``gate_names``, ``enabled_tools`` and
        ``self.resolved_tool_names`` -- only NARROWS that base: a tool the gate
        refuses is never handed out, whatever a config or preset asks for.

        Args:
            enabled_tools: Optional override list of enabled tool names.
                          If None, uses self.enabled_tools.
            allowed_names: Optional capability-registry allowlist.  ``None``
                          (the default) means NO narrowing: the result is
                          exactly the ``enabled_tools``-only filtering.  When
                          provided, a class must ALSO match one of these names,
                          so the runtime list is an intersection and the
                          allowlist can only withdraw, never grant.
            gate_names: Optional gate-derived offered tool names -- the BASE
                          of the runtime list.  ``None`` (the default) means
                          NO gate narrowing, so the result is exactly what the
                          other filters produce.  When provided, a class must
                          ALSO be in this set, so it can only withdraw, never
                          grant.

        Returns:
            List of tool class objects.
        """
        from tools import SIMPLIFIED_TOOL_CLASSES
        tool_classes = list(SIMPLIFIED_TOOL_CLASSES)
        if not self.rag_enabled:
            tool_classes = [cls for cls in tool_classes if cls.__name__ != 'SearchCodebaseTool']
        if not self.kb_enabled:
            tool_classes = [cls for cls in tool_classes if cls.__name__ != 'KnowledgeBaseTool']
        if gate_names is not None:
            # The gate-derived offered set is the BASE: a tool the security gate
            # would refuse for this session's effective profile is never handed
            # out, whatever enabled_tools / the registry ask for.  Only
            # withdraws -- a class dropped here is not resurrected by appearing
            # in enabled_tools or allowed_names.
            offered = frozenset(_LEGACY_TOOL_NAMES.get(name, name) for name in gate_names)
            dropped = [cls for cls in tool_classes if not _tool_matches_names(cls, offered)]
            tool_classes = [cls for cls in tool_classes if _tool_matches_names(cls, offered)]
            if not tool_classes:
                # A gate wipe-out must never be silent: name the count dropped.
                log(
                    'WARNING',
                    'config.models',
                    'gate-derived offered tool set is EMPTY -- dropping '
                    f'{len(dropped)} tool(s): '
                    f'{sorted({cls.tool_name() for cls in dropped})}',
                )
        active_tools = enabled_tools if enabled_tools is not None else self.enabled_tools
        if active_tools is not None:
            # Legacy class names (configs written before the naming cleanup,
            # e.g. enabled_tools: ["GitInfoTool"]) map onto the stable tool
            # names so they keep working after GitInfoTool -> GitReadTool.
            active_tools = [_LEGACY_TOOL_NAMES.get(name, name) for name in active_tools]
            # Match by stable tool name first, then legacy class name, so
            # presets/configs written with either identifier keep working.
            tool_classes = [cls for cls in tool_classes if _tool_matches_names(cls, active_tools)]
        if allowed_names is not None:
            # Defence in depth: the runtime tool list is the INTERSECTION of
            # enabled_tools and the frozen registry's resolved set, so a
            # widening bug in enabled_tools cannot widen real availability.
            # Only withdraws: a class already dropped by enabled_tools above is
            # not resurrected by appearing in allowed_names.
            allowed = frozenset(_LEGACY_TOOL_NAMES.get(name, name) for name in allowed_names)
            kept = [cls for cls in tool_classes if _tool_matches_names(cls, allowed)]
            if not kept and (enabled_tools is not None or self.enabled_tools):
                log(
                    'WARNING',
                    'config.models',
                    'enabled_tools/registry intersection is EMPTY -- dropping '
                    f'{len(tool_classes)} tool(s): '
                    f'{sorted({cls.tool_name() for cls in tool_classes})}',
                )
            tool_classes = kept
        return tool_classes

    def resolve_from_profile(self, manager) -> 'AgentConfig':
        """Resolve provider fields from the active profile.

        Uses the ``provider_id`` on this config to look up the matching profile
        via *manager* (a :class:`~agent.config.provider_profile.ProviderManager`)
        and fills in ``provider_type``, ``base_url``, ``api_key``, ``vendor``,
        and ``model`` accordingly.

        The ``model_override`` field, if set, takes precedence over the
        profile's ``default_model``.  If ``model`` is explicitly set on this
        config it is preserved; the profile's ``default_model`` is only used
        as a fallback when neither ``model_override`` nor ``model`` is set.

        Returns a *new* ``AgentConfig`` instance (this object is unchanged).
        """
        if not self.provider_id:
            return self.model_copy(deep=True)

        profile = manager.get_profile(self.provider_id)
        if profile is None:
            return self.model_copy(deep=True)

        # Provider fields: overwrite from profile when non-empty.
        # When switching providers, non-empty profile values clear stale
        # values (e.g. base_url, api_key from the previous provider).
        # Empty profile values leave the config's values intact — this
        # prevents blanking out valid config values when the profile
        # has empty optional fields.
        updates = {}
        if profile.provider_type:
            updates['provider_type'] = profile.provider_type
        if profile.base_url:
            updates['base_url'] = profile.base_url
        if profile.api_key:
            updates['api_key'] = profile.api_key
        if profile.vendor:
            updates['vendor'] = profile.vendor

        # Model: model_override > explicit user model > profile.default_model
        if self.model_override:
            updates['model'] = self.model_override
        elif self.model and self.model != 'deepseek-reasoner':
            # User explicitly set a non-default model — preserve it
            pass
        elif profile.default_model:
            updates['model'] = profile.default_model

        return self.model_copy(update=updates)

    model_config = ConfigDict(extra='forbid')
