"""
ConfigManager — extracted config-related functions from server.py + bridge.py.

Centralises all config format conversion, global defaults loading, and
atomic file writing so that both server.py and bridge.py can import them
from a single location.

Exported names (all public — no leading underscore):
    FALLBACK_FRONTEND_CONFIG
    GLOBAL_DEFAULT_KEYS
    load_global_defaults
    translate_frontend_config
    frontend_config_from_bridge
    backend_to_frontend_config
    default_frontend_config
    config_to_dict
    atomic_replace
    resolve_full_config
    resolve_provider_fields
    session_config_from_merged
    agent_config_from_merged
    CONFIG_LAYER_ORDER
    CONFIG_LAYER_OWNERSHIP
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from agent.config.presets import get_tools_for_mode
from agent.logging import log

from agent.config.config_manager import (
    _factory_defaults_path as _get_factory_defaults_path,
    _user_defaults_path as _get_user_defaults_path,
    _workspace_defaults_path as _get_workspace_defaults_path,
)
from agent.config.deep_merge import deep_merge
from agent.config.service import create_agent_config_service
from llm_providers.protocol_specs import (
    ALIASES as _PROVIDER_ALIASES,
    DEFAULT_PROTOCOL as _DEFAULT_PROVIDER_TOKEN,
    NOT_IMPLEMENTED as _PROVIDER_NOT_IMPLEMENTED,
    PROTOCOLS as _PROVIDER_PROTOCOLS,
)

logger = logging.getLogger(__name__)

# ═══════════════════════════════════════════════════════════════════════════
#  PROVIDER_TOKEN_VOCABULARY — ONE table, BOTH directions
# ═══════════════════════════════════════════════════════════════════════════

#: The frontend ``provider`` token and the backend ``provider_type`` are THE
#: SAME WORD, so this table maps every supported token onto ITSELF and both
#: translation directions (:func:`translate_frontend_config` and
#: :func:`backend_to_frontend_config`) read it.  It used to be two separate,
#: non-inverse maps (frontend ``local`` -> backend ``openai_compatible``,
#: backend ``openai_compatible`` -> frontend ``local``) with a silent
#: ``-> local`` fallback, so a config could not round-trip and a typo was
#: rewritten into a working provider instead of being reported.
#:
#: The vocabulary is the protocol vocabulary of ``llm_providers.protocol_specs``:
#: the implemented protocols plus the legacy alias strings that a store or an
#: API client may still send (aliases are resolved to a protocol further down,
#: in the provider factory).
PROVIDER_TOKEN_VOCABULARY: Dict[str, str] = {
    token: token for token in (*_PROVIDER_PROTOCOLS, *_PROVIDER_ALIASES)
}


def provider_token_reason(token: Any) -> Optional[str]:
    """Return ``None`` when *token* is a supported provider token.

    Otherwise return the human-readable reason it cannot be used, so callers
    can REPORT it instead of silently collapsing it onto ``local``.
    """
    key = token.strip().lower() if isinstance(token, str) else None
    if key in PROVIDER_TOKEN_VOCABULARY:
        return None
    supported = ', '.join(sorted(PROVIDER_TOKEN_VOCABULARY))
    if key in _PROVIDER_NOT_IMPLEMENTED:
        return (
            f"provider {key!r} is recognised but not implemented yet; "
            f"supported providers: {supported}"
        )
    return f"unknown provider {token!r}; supported providers: {supported}"


# ── Project-root discovery (same logic as server.py) ──────────────────────
_project_root: str = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)


# ═══════════════════════════════════════════════════════════════════════════
#  FALLBACK_FRONTEND_CONFIG
# ═══════════════════════════════════════════════════════════════════════════

FALLBACK_FRONTEND_CONFIG: Dict[str, Any] = {
    "base_url": "https://api.deepseek.com/v1/",
    "model": "deepseek-v4-flash",
    "provider_type": "openai_compatible",
    "provider_config": {},
    "provider_id": "v4_flash",
    "model_override": None,
    "temperature": 1.0,
    "max_turns": 200,
    "timeout_seconds": None,
    "stop_check": None,
    "system_prompt": None,
    "system_prompt_addendum": "",
    "api_key_configured": False,
    # The ladder an unconfigured session ACTUALLY runs with: AgentConfig applies
    # DEFAULT_TOKEN_LIMIT (80,000) and derives from it -- critical = the budget
    # itself (80,000), warning = 15,000 below it (65,000).  None here would
    # claim monitoring is off when it is on.
    "token_monitor_warning_threshold": 65000,
    "token_monitor_critical_threshold": 80000,
    "turn_monitor_enabled": True,
    "enable_logging": True,
    "log_dir": os.path.join(os.path.expanduser("~"), ".thoughtmachine", "logs"),
    "log_level": "INFO",
    "enable_file_logging": True,
    "jsonl_format": True,
    "log_categories": ["SESSION", "LLM", "TOOLS"],
    "max_file_size_mb": 10,
    "max_backup_files": 5,
    # An unbound session has NO workspace.  The UI renders an explicit unbound
    # state for None; this in-code fallback must never invent the project root.
    "workspace_path": None,
    "rag_enabled": False,
    "rag_embedding_model": "BAAI/bge-small-en-v1.5",
    "rag_vector_store_path": None,
    "rag_chunk_size": 1500,
    "rag_chunk_overlap": 200,
    "rag_batch_size": 16,
    "rag_truncate_dim": 256,
    "kb_enabled": True,
    "kb_path": None,
    "tool_output_token_limit": 10000,
    "mode": "agent",
    "detail": "normal",
    "session_permissions": {
        "container": False,
        "network": "banned",
        "filesystem": "read",
        "git": "read",
        "mcp": "banned",
        "host_bash": "banned",
    },
    "enabled_tools": get_tools_for_mode("agent"),
    "tools": [],
}


# ═══════════════════════════════════════════════════════════════════════════
#  GLOBAL_DEFAULT_KEYS
# ═══════════════════════════════════════════════════════════════════════════
# The only keys the Web UI may persist into the global-default layer
# (``~/.thoughtmachine/user/defaults.json``) when the user saves a config as
# the global default (``set_default_config``).  Every other key in a
# frontend/backend config payload is session-local or workspace-scoped and
# must NOT be written into the global defaults file.  See
# ``docs/architecture/config_ownership.md`` for the full ownership model.

GLOBAL_DEFAULT_KEYS = frozenset({
    "provider_id",
    "model",
    "base_url",
    "temperature",
    "max_turns",
    "system_prompt",
})


# Full layer precedence for ``resolve_full_config`` (lowest → highest).
# Each layer owns a documented key set (see CONFIG_LAYER_OWNERSHIP).
CONFIG_LAYER_ORDER = (
    "fallback",
    "factory",
    "global_defaults",
    "agent_config",
    "provider_profile",
    "workspace_config",
    "session_config",
    "worker_overrides",
)

# Per-key ownership for the merge chain.  Layers may only contribute the
# keys they own; ``resolve_full_config`` filters the global-defaults layer
# to GLOBAL_DEFAULT_KEYS and passes every other layer through as-is.
CONFIG_LAYER_OWNERSHIP: Dict[str, str] = {
    "fallback": "all keys (frontend shape base)",
    "factory": "all keys (base overrides)",
    "global_defaults": "provider_id, model, base_url, temperature, max_turns, system_prompt (GLOBAL_DEFAULT_KEYS only)",
    "agent_config": "legacy AgentConfig keys (read-compat only)",
    "provider_profile": "provider_type, api_key, base_url, provider_config {timeout, max_retries}, default_model → model",
    "workspace_config": "any flat config keys (vault workspaces/<id>/defaults.json)",
    "session_config": "mode, enabled_tools, session_permissions, workspace_path, provider_id, model, api_key, base_url, temperature, max_turns, timeout_seconds, feature flags",
    "worker_overrides": "model, temperature, max_turns, system_prompt, enabled_tools, timeout_seconds, token thresholds, session_permissions, workspace_path",
}


# ═══════════════════════════════════════════════════════════════════════════
#  load_global_defaults
# ═══════════════════════════════════════════════════════════════════════════

def load_global_defaults() -> Dict[str, Any]:
    """Load global defaults from ``~/.thoughtmachine/user/defaults.json``.

    Read-only: on-disk creation is owned by the manifest seeder
    (ensure_user_defaults / drift backfill), so the 39-key fallback never lands on disk.
    """
    from thoughtmachine.vault import vault_root

    config_dir = vault_root()
    config_path = config_dir / "user" / "defaults.json"

    if config_path.exists():
        try:
            with open(config_path) as f:
                return json.load(f)
        except Exception:
            log("ERROR", "server.config",
                f"Could not parse {config_path}, using fallback")
            return dict(FALLBACK_FRONTEND_CONFIG)
    return dict(FALLBACK_FRONTEND_CONFIG)


# ═══════════════════════════════════════════════════════════════════════════
#  translate_frontend_config (was _translate_frontend_config in server.py)
# ═══════════════════════════════════════════════════════════════════════════

def translate_frontend_config(fe_config: Dict[str, Any]) -> Dict[str, Any]:
    """Translate frontend config format to ``AgentConfig`` format.

    This is purely format conversion — no mode-based presets or
    permissions coercion (``SessionConfig`` handles those centrally).

    Frontend sends::

        provider: <any PROVIDER_TOKEN_VOCABULARY token>
        tools: [{name, enabled}, ...]
        temperature, max_turns, etc.

    ``AgentConfig`` expects::

        provider_type: the same token (identity mapping)
        enabled_tools: ['name1', 'name2', ...]

    An unrecognised ``provider`` is carried over VERBATIM (an unknown token
    must stay unknown); it is logged here and rejected downstream by
    ``ProviderProfile`` validation rather than being rewritten into a working
    provider.
    """
    cfg = dict(fe_config)

    # Identity map through the ONE shared table (see PROVIDER_TOKEN_VOCABULARY).
    provider = cfg.pop("provider", None)
    if provider:
        reason = provider_token_reason(provider)
        if reason:
            log("WARNING", "server.config",
                f"[TRANSLATE] invalid frontend provider token kept verbatim: {reason}")
        cfg["provider_type"] = PROVIDER_TOKEN_VOCABULARY.get(provider, provider)

    # Translate frontend tools list → backend enabled_tools
    tools_list = cfg.pop("tools", None)
    if isinstance(tools_list, list):
        enabled = [
            t["name"]
            for t in tools_list
            if isinstance(t, dict) and t.get("enabled")
        ]
        if enabled is not None:
            cfg["enabled_tools"] = enabled

    # Remove any keys that start with _
    cfg = {k: v for k, v in cfg.items() if not k.startswith("_")}

    # Diagnostic log
    log("INFO", "server.config",
        f"[TRANSLATE] frontend config: provider={fe_config.get('provider')}, "
        f"model={fe_config.get('model')}, keys={list(fe_config.keys())}")
    log("DEBUG", "server.config",
        f"[TRANSLATE] full dump: tools_field={fe_config.get('tools')}, "
        f"enabled_tools_after={cfg.get('enabled_tools')}")

    return cfg


# ═══════════════════════════════════════════════════════════════════════════
#  frontend_config_from_bridge (was _frontend_config_from_bridge in server.py)
# ═══════════════════════════════════════════════════════════════════════════

def _canonical_session_permissions(bridge) -> Dict[str, Any]:
    """Best-effort CEILED CANONICAL session permissions for *bridge* (D5/V3).

    ``frontend_config_from_bridge`` is a *display* projection and the nested
    ``session_permissions`` it emits is NOT an enforcement input and NOT a grant
    carrier.  Rather than echo the stale-able in-memory
    ``SessionConfig.session_permissions`` session *mirror*, resolve the bridge's
    session id + workspace id and ask the disk-authoritative gate
    (``ConfigManager.resolve_effective_permissions``) for the ceiled effective
    profile.

    Fail-SOFT and fail-CLOSED-to-empty: returns ``{}`` when either identifier is
    missing or any resolution error occurs.  ``{}`` signals "not resolvable in
    this projection — consult the authoritative REST endpoint
    ``GET /api/session/{id}/permissions``" (the gate itself still fails closed
    to the all-banned 6-key shape when it *is* invoked without an id).
    """
    try:
        sid = getattr(bridge, "_session_id", None)
        loaded = getattr(bridge, "_loaded_session", None)
        if not sid and loaded is not None:
            sid = getattr(loaded, "session_id", None)
        session_config = getattr(bridge, "_session_config", None)
        wid = (
            getattr(session_config, "workspace_id", None)
            if session_config is not None
            else None
        ) or getattr(bridge, "_workspace_id", None)
        if not sid or not wid:
            return {}
        return ConfigManager.resolve_effective_permissions(session_config, sid, wid)
    except Exception:
        return {}


def frontend_config_from_bridge(bridge) -> Dict[str, Any]:
    """Convert bridge's ``SessionConfig`` back to frontend config format.

    ``session_permissions`` honesty (D5/V3)
    --------------------------------------
    This projection is DISPLAY-ONLY.  The nested ``session_permissions`` key was
    historically echoed from the in-memory ``SessionConfig.session_permissions``
    (via ``backend_to_frontend_config``) — a stale-able session *mirror*.  The
    ceiled canonical grant truth lives in the vault permission SIDECAR (P1) and
    is served authoritatively by REST
    (``GET``/``PUT /api/session/{id}/permissions``); consumers such as
    ``ConfigPanel.jsx`` treat this nested value only as a fallback (``permsRaw``).

    When this layer can resolve BOTH the session id and the workspace id the
    emitted ``session_permissions`` is overwritten with the CEILED CANONICAL
    profile computed by ``ConfigManager.resolve_effective_permissions``
    (disk-authoritative, fail-closed).  Otherwise it is emitted as ``{}`` to
    signal "unknown here, consult the REST endpoint".  This is best-effort:
    any resolution error degrades to ``{}`` and never breaks the projection.
    ``backend_to_frontend_config`` keeps its own ``{}`` guarantee for id-less
    callers (``session_config_to_frontend``).
    """
    if bridge is None:
        return default_frontend_config()

    cfg = bridge.get_config()
    if cfg is None:
        result = default_frontend_config()
        # The bridge may still provide workspace_path even without a config
        if bridge is not None and bridge._workspace_path:
            result['workspace_path'] = bridge._workspace_path
        result['api_key_configured'] = bool(
            os.getenv("OPENAI_API_KEY")
            or os.getenv("DEEPSEEK_API_KEY")
            or os.getenv("OPENAI_COMPATIBLE_API_KEY")
            or ""
        ) or result.get('api_key_configured', False)
        # Canonical (ceiled) permissions or {} when unresolvable.
        result['session_permissions'] = _canonical_session_permissions(bridge)
        return result

    # Check if API key is configured before stripping it
    api_key = cfg.get("api_key", "") or ""
    if not api_key:
        api_key = (
            os.getenv("OPENAI_API_KEY")
            or os.getenv("DEEPSEEK_API_KEY")
            or os.getenv("OPENAI_COMPATIBLE_API_KEY")
            or ""
        )
    api_key_configured = bool(api_key)

    # Ensure mode is explicitly set
    if cfg.get("mode") is None:
        cfg["mode"] = "custom"

    result = backend_to_frontend_config(cfg)
    result["api_key_configured"] = api_key_configured
    if bridge._workspace_path:
        result["workspace_path"] = bridge._workspace_path
    # Overwrite the nested mirror with the CEILED CANONICAL profile (or {} when
    # this layer cannot resolve session_id + workspace_id).  Display-only.
    result["session_permissions"] = _canonical_session_permissions(bridge)
    return result


# ═══════════════════════════════════════════════════════════════════════════
#  backend_to_frontend_config (was _backend_to_frontend_config in server.py)
# ═══════════════════════════════════════════════════════════════════════════

def backend_to_frontend_config(backend: Dict[str, Any]) -> Dict[str, Any]:
    """Convert backend ``AgentConfig`` format to frontend format for WS messages."""
    cfg = dict(backend)

    # Identity map through the ONE shared table (see PROVIDER_TOKEN_VOCABULARY).
    # An unrecognised provider_type is echoed VERBATIM (never "local") so the
    # GUI can report it instead of showing a working provider that is not the
    # one configured.
    provider_type = cfg.pop("provider_type", None)
    if not provider_type:
        # UNSET is not UNKNOWN: an absent provider_type falls back to the
        # model's own default protocol (never to a guessed "local").
        cfg["provider"] = _DEFAULT_PROVIDER_TOKEN
    else:
        reason = provider_token_reason(provider_type)
        if reason:
            log("WARNING", "server.config",
                f"[BACKEND→FRONTEND] invalid provider_type kept verbatim: {reason}")
        cfg["provider"] = PROVIDER_TOKEN_VOCABULARY.get(provider_type, provider_type)

    # Map enabled_tools → tools list (bidirectional with translate_frontend_config)
    if "enabled_tools" in cfg:
        # Legacy class names → stable tool names: configs written before the
        # naming cleanup (e.g. enabled_tools: ["GitInfoTool"]) keep working.
        _LEGACY_TOOL_NAMES = {
            "GitInfoTool": "git_read",
            "GitWriteTool": "git_write",
        }

        def _normalize(name: str) -> str:
            return _LEGACY_TOOL_NAMES.get(name, name)

        enabled_set = set(_normalize(n) for n in cfg.pop("enabled_tools"))
        mode = cfg.get("mode", "custom")
        from tools import SIMPLIFIED_TOOL_CLASSES

        if mode != "custom":
            mode_tool_names = set(_normalize(n) for n in get_tools_for_mode(mode))
        else:
            mode_tool_names = None

        session_perms = cfg.get("session_permissions") or {}
        if hasattr(session_perms, "model_dump"):
            session_perms = session_perms.model_dump()
        elif not isinstance(session_perms, dict):
            session_perms = {}

        cfg["tools"] = [
            {
                "name": cls.tool_name(),
                "enabled": cls.tool_name() in enabled_set
                or cls.__name__ in enabled_set,
                # Keep tool descriptions so the frontend can show them without
                # a separate /api/tools round-trip (session_loaded tools fix).
                "description": (cls.__doc__ or "").strip(),
                # host_bash permission checks are in-tool (no outer-gate
                # category); expose the grain-dependent reason so the UI can
                # explain when the tool is off.
                "disabled_reason": (
                    "requires host_bash permission ask or allow"
                    if cls.tool_name() == "host_bash"
                    and session_perms.get("host_bash") not in ("ask", "allow")
                    else None
                ),
                # host_bash has no outer-gate category (permission checks are
                # in-tool); surface the configured grain for the UI.
                "permission_level": (
                    session_perms.get("host_bash")
                    if cls.tool_name() == "host_bash"
                    else None
                ),
            }
            for cls in SIMPLIFIED_TOOL_CLASSES
            if mode_tool_names is None
            or cls.tool_name() in mode_tool_names
            or cls.__name__ in mode_tool_names
        ]

    # The canonical six-resource permission set is ALWAYS exposed in the
    # frontend config (the on-disk sidecar, not the payload, is the grants
    # source). Guarantee the key is present even when the backend config
    # carries no grants, so the frontend config shape is stable (the
    # presence-only contract the session_loaded / config_changed consumers
    # rely on). An EMPTY dict is emitted when no grants are known.
    if not isinstance(cfg.get("session_permissions"), dict):
        cfg["session_permissions"] = {}

    # Ensure workspace_path is always present
    cfg.setdefault("workspace_path", None)
    return cfg


# ═══════════════════════════════════════════════════════════════════════════
#  default_frontend_config (was _default_frontend_config in server.py)
# ═══════════════════════════════════════════════════════════════════════════

def default_frontend_config() -> Dict[str, Any]:
    """Return config in frontend format, resolved through the full layer chain."""
    merged = resolve_full_config()
    api_key = merged.pop("api_key", None) or ""
    if not api_key:
        api_key = (
            os.getenv("OPENAI_API_KEY")
            or os.getenv("DEEPSEEK_API_KEY")
            or os.getenv("OPENAI_COMPATIBLE_API_KEY")
            or ""
        )
    result = backend_to_frontend_config(merged)
    result["api_key_configured"] = bool(api_key)
    return result


# ═══════════════════════════════════════════════════════════════════════════
#  config_to_dict (was _config_to_dict in server.py)
# ═══════════════════════════════════════════════════════════════════════════

def config_to_dict(cfg) -> Dict[str, Any]:
    """Convert an ``AgentConfig`` to a plain dict for JSON serialization."""
    if hasattr(cfg, "model_dump"):
        return cfg.model_dump(exclude={"api_key", "stop_check"}, exclude_none=True)
    if hasattr(cfg, "dict"):
        return cfg.dict()
    return {k: str(v) for k, v in vars(cfg).items() if not k.startswith("_")}


def get_effective_config(
    bridge_or_config,
    workspace_id: Optional[str] = None,
    workspace_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Return the COMPLETE effective agent config as a plain dict (api_key redacted).

    Accepts either a bridge (``_session_config`` attribute) or a config object
    (``SessionConfig`` / ``AgentConfig`` / plain dict).  The api_key is never
    included (``AgentConfig.api_key`` is ``exclude=True`` on dump); any other
    sensitive key is redacted via ``redact_config``.

    ``workspace_id`` / ``workspace_path`` arguments override the values derived
    from the bridge/config so callers can reflect the authoritative source.
    """
    from agent.config.audit import redact_config

    sc = None
    if bridge_or_config is None:
        return {}
    if hasattr(bridge_or_config, "_session_config"):
        sc = bridge_or_config._session_config
        if sc is None:
            return {}
    elif hasattr(bridge_or_config, "to_agent_config"):
        sc = bridge_or_config
    elif hasattr(bridge_or_config, "model_dump"):
        sc = bridge_or_config
    elif isinstance(bridge_or_config, dict):
        return redact_config(bridge_or_config)
    else:
        return {}

    try:
        if hasattr(sc, "to_agent_config"):
            agent_cfg = sc.to_agent_config()
        else:
            agent_cfg = sc
        if hasattr(agent_cfg, "model_dump"):
            data = agent_cfg.model_dump()
        elif isinstance(agent_cfg, dict):
            data = dict(agent_cfg)
        else:
            data = {k: str(v) for k, v in vars(agent_cfg).items()
                    if not k.startswith("_")}
    except Exception:
        return {}

    # workspace_path: explicit arg > bridge attribute > config value
    if workspace_path is None and bridge_or_config is not None:
        workspace_path = getattr(bridge_or_config, "_workspace_path", None)
    if workspace_path is None:
        workspace_path = getattr(sc, "workspace_path", None)
    if workspace_path is not None:
        data["workspace_path"] = workspace_path

    # workspace_id: explicit arg > bridge attribute > config value
    if workspace_id is None and bridge_or_config is not None:
        workspace_id = getattr(bridge_or_config, "_workspace_id", None)
    if workspace_id is None:
        workspace_id = getattr(sc, "workspace_id", None)
    if workspace_id is not None:
        data["workspace_id"] = workspace_id

    return redact_config(data)


# ═══════════════════════════════════════════════════════════════════════════
#  atomic_replace (was _atomic_replace in server.py)
# ═══════════════════════════════════════════════════════════════════════════

def atomic_replace(data: dict, dst: str, work_dir: str, retries: int = 3) -> None:
    """Atomically write *data* as JSON to *dst*, with Windows-safe retries.

    Writes to a temporary file in *work_dir*, then replaces the destination.
    Retries up to *retries* times on ``OSError`` (covers Windows sharing
    violations from antivirus / file locks).  Falls back to ``shutil.move``
    if ``os.replace`` fails after all retries.
    """
    for attempt in range(1, retries + 2):
        with tempfile.NamedTemporaryFile(
            mode="w",
            delete=False,
            dir=work_dir,
            suffix=".tmp",
            prefix="agent_config_",
        ) as tmp:
            json.dump(data, tmp, indent=2, default=str)
            tmp.flush()
            tmp_path = tmp.name

        try:
            os.replace(tmp_path, dst)
            return  # success
        except OSError:
            # Clean up orphaned temp file
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

            if attempt > retries:
                # Final fallback: try shutil.move (more resilient on Windows)
                try:
                    shutil.move(tmp_path, dst)
                    log("WARNING", "server.config",
                        f"atomic_replace: os.replace failed after {retries} retries, "
                        f"used shutil.move as fallback")
                    return
                except OSError as exc:
                    raise exc

            # Back off before retrying
            time.sleep(0.2 * attempt)


# ── Full-config merger (single entry point) ─────────────────────────────────


def _load_factory_defaults() -> Dict[str, Any]:
    """Layer base: FALLBACK_FRONTEND_CONFIG + factory_defaults.json (if present)."""
    merged = deep_merge({}, dict(FALLBACK_FRONTEND_CONFIG))
    try:
        path = Path(_get_factory_defaults_path())
        if path.exists():
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("config"), dict):
                raw = raw["config"]
            if isinstance(raw, dict):
                merged = deep_merge(merged, raw)
    except (OSError, json.JSONDecodeError) as exc:
        log("WARNING", "server.config", f"Could not load factory defaults: {exc}")
    return merged


def _load_global_defaults_layer() -> Dict[str, Any]:
    """Global-defaults layer — GLOBAL_DEFAULT_KEYS only, no auto-create side effect."""
    try:
        path = Path(_get_user_defaults_path())
        if path.exists():
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return {k: v for k, v in raw.items() if k in GLOBAL_DEFAULT_KEYS}
    except (OSError, json.JSONDecodeError) as exc:
        log("WARNING", "server.config", f"Could not load global defaults: {exc}")
    return {}


def _load_agent_config_layer() -> Dict[str, Any]:
    """agent_config.json layer — legacy AgentConfig keys, read-compat only.

    Contributes only when the agent_config.json file actually exists:
    ``ConfigService.get_all()`` returns the full AgentConfig DEFAULTS dict
    when the file is missing, and those defaults must not override the
    factory/global layers.  Injected fakes without a ``config_path``
    attribute are treated as present (their ``get_all`` is authoritative).
    """
    try:
        service = create_agent_config_service()
        config_path = getattr(service, "config_path", None)
        if config_path is not None and not os.path.exists(config_path):
            return {}
        cfg = service.get_all()
        if isinstance(cfg, dict):
            return cfg
    except Exception as exc:
        log("WARNING", "server.config", f"Could not load agent_config.json: {exc}")
    return {}


def _resolve_provider_layer(
    merged: Dict[str, Any],
    provider_id: Optional[str] = None,
    fallback_any: bool = True,
) -> Dict[str, Any]:
    """Provider-profile layer: api_key/base_url/provider_config/model from profile."""
    from agent.config.provider_profile import ProviderManager

    pid = provider_id or merged.get("provider_id")
    try:
        manager = ProviderManager()
        resolved = manager.resolve_config(
            {**merged, "provider_id": pid} if pid else dict(merged)
        )
        if fallback_any and not resolved.get("api_key"):
            for profile in manager.list_profiles():
                if profile.api_key:
                    resolved["api_key"] = profile.api_key
                    resolved["provider_id"] = profile.id
                    break
        return resolved
    except Exception as exc:
        log("WARNING", "server.config",
            f"Provider resolution failed in resolve_full_config: {exc}")
        return merged


def _load_workspace_permission_ceiling(workspace_id: str) -> Dict[str, Any]:
    """Load the workspace permission ceiling for *workspace_id*.

    Mirrors ``workspace_routes._resolve_workspace_permissions`` without
    importing that module (which pulls in the worker registry at import
    time): the saved ``permissions`` map in the vault workspace
    ``config.json`` is the ceiling, returned verbatim.  A workspace with no
    saved permissions has NO ceiling.  Returns ``{}`` when no config or on
    any failure.
    """
    from thoughtmachine.workspace_capabilities import _workspace_dir

    cfg: Dict[str, Any] = {}
    cfg_path = _workspace_dir(workspace_id) / "config.json"
    try:
        if cfg_path.exists():
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cfg = data
    except (OSError, json.JSONDecodeError):
        pass

    saved = cfg.get("permissions")
    if isinstance(saved, dict) and saved:
        return saved
    return {}

def resolve_full_config(
    workspace_id: Optional[str] = None,
    session_id: Optional[str] = None,
    provider_id: Optional[str] = None,
    worker_overrides: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Resolve the full config by merging every layer (lowest → highest).

    Precedence (see CONFIG_LAYER_ORDER):
        fallback < factory < global defaults < agent_config.json
        < provider profile < workspace config < session config
        < worker overrides

    Never raises: every layer is guarded; missing files/layers are skipped.
    Returns a plain dict (not a model).
    """
    merged = _load_factory_defaults()
    merged = deep_merge(merged, _load_global_defaults_layer())
    merged = deep_merge(merged, _load_agent_config_layer())
    merged = _resolve_provider_layer(merged, provider_id=provider_id)

    if workspace_id:
        try:
            path = Path(_get_workspace_defaults_path(workspace_id))
            if path.exists():
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    merged = deep_merge(merged, raw)
        except (OSError, json.JSONDecodeError) as exc:
            log("WARNING", "server.config", f"Could not load workspace config: {exc}")

        # ── Workspace permission ceiling ────────────────────────────────
        # The workspace's saved permission map (config.json "permissions")
        # is a hard ceiling on session permission
        # levels.  Loaded after the workspace layer so it reflects the
        # workspace's own config; applied to the final merged
        # session_permissions at the end of this function so no later layer
        # (session config / worker overrides) can exceed it.
        try:
            _workspace_ceiling = _load_workspace_permission_ceiling(workspace_id)
        except Exception as exc:
            log("WARNING", "server.config",
                f"Could not load workspace permission ceiling: {exc}")
            # D2 clamp: an unreadable workspace ceiling must not silently
            # disappear from the restriction dimension.  Clamp with the
            # deny-all ceiling instead of {} (a legitimately absent ceiling
            # -- the else branch -- stays {}, so the two states remain
            # distinguishable by content).
            from security.security_gate import _DISK_FAIL_CLOSED_CEILING

            _workspace_ceiling = dict(_DISK_FAIL_CLOSED_CEILING)
    else:
        _workspace_ceiling = {}

    if session_id:
        try:
            from session.store import FileSystemSessionStore
            session = FileSystemSessionStore().load_session(
                session_id, workspace_id=workspace_id
            )
            if session is not None:
                raw = session.metadata.get("session_config") or session.metadata.get("agent_config")
                if isinstance(raw, dict):
                    raw = dict(raw)
                    # session_permissions is NOT a session-metadata grant source:
                    # the canonical store is the permission sidecar (P1).  Drop
                    # any legacy carrier key so it can never shadow P1.
                    raw.pop("session_permissions", None)
                    if "mode" not in raw:
                        raw["mode"] = "agent"  # mirror repair_session legacy default
                    merged = deep_merge(merged, raw)
        except Exception as exc:
            log("WARNING", "server.config", f"Could not load session config: {exc}")

    # ── Canonical session permission grants (P1 sidecar) ────────────────
    # The session's raw grants live in the permission sidecar, not in the
    # session record.  Read them so only the workspace ceiling below can
    # further restrict them.  Fail-closed: an unreadable sidecar leaves the
    # merged value untouched (defaults); never substitute a permissive set.
    if session_id:
        # Ruled semantics (D1=A narrow): an unreadable workspace-scoped store
        # (BOTH ids present, read fails) -> the deny-all sentinel; a missing id
        # -> the designed Pydantic default, because id-less is not the same as
        # unreadable (see the no-workspace ticket).  Only the workspace ceiling
        # below (guarded by ``workspace_id``) may further restrict it.
        from thoughtmachine.permission_store import read_grants_or_deny_all

        merged["session_permissions"] = read_grants_or_deny_all(
            session_id, workspace_id
        )

    if worker_overrides and isinstance(worker_overrides, dict):
        merged = deep_merge(merged, worker_overrides)

    # ── Apply the workspace permission ceiling last ─────────────────────
    # The workspace is the hard ceiling for its sessions: whatever the
    # session layer / worker overrides asked for, the effective level is the
    # more restrictive of the two.
    if _workspace_ceiling:
        session_perms = merged.get("session_permissions")
        if isinstance(session_perms, dict):
            try:
                from security.security_gate import cap

                merged["session_permissions"] = cap(
                    session_perms, _workspace_ceiling
                )
            except Exception as exc:
                log("WARNING", "server.config",
                    f"Could not apply workspace permission ceiling: {exc}")

    return merged


def resolve_provider_fields(
    session_config,
    *,
    workspace_id: Optional[str] = None,
    session_id: Optional[str] = None,
    provider_id: Optional[str] = None,
    overwrite: bool = False,
    preserve: Iterable[str] = (),
):
    """Fill ``api_key`` / ``base_url`` / ``provider_config`` on *session_config*.

    Single owner for the credential derivation used by BOTH entry points —
    ``Bridge.start()`` (first turn) and ``ConfigManager.apply_config()``
    (later turns) — so the two paths cannot drift apart again.  Resolution
    goes through the FULL chain (workspace defaults + session metadata +
    provider profile), and values already present are only overwritten when
    *overwrite* is set.

    Args:
        session_config: ``SessionConfig`` to fill in place (also returned).
        workspace_id / session_id / provider_id: Chain selectors forwarded to
            ``resolve_full_config``.
        overwrite: Replace already-set ``api_key`` / ``base_url`` (used when
            the provider genuinely changed).
        preserve: Field names that must NOT be touched — the payload carried
            an explicit user override for them.

    Returns:
        The same *session_config* instance.
    """
    resolved = resolve_full_config(
        workspace_id=workspace_id,
        session_id=session_id,
        provider_id=provider_id,
    )

    if resolved.get("api_key") and "api_key" not in preserve:
        if overwrite or not session_config.api_key:
            session_config.api_key = resolved["api_key"]

    if resolved.get("base_url") and "base_url" not in preserve:
        if overwrite or not session_config.base_url:
            session_config.base_url = resolved["base_url"]

    # Merge provider-specific config (timeout/max_retries) into session
    resolved_pc = resolved.get("provider_config") or {}
    if resolved_pc:
        merged_pc = dict(getattr(session_config, "provider_config", None) or {})
        merged_pc.update(resolved_pc)
        session_config.provider_config = merged_pc

    return session_config


def _filter_model_fields(data: Dict[str, Any], model) -> Dict[str, Any]:
    """Filter *data* to fields declared by *model* (strict-schema safe)."""
    return {k: v for k, v in data.items() if k in model.model_fields and v is not None}


def session_config_from_merged(merged: Dict[str, Any]):
    """Build a ``SessionConfig`` from a merged dict (extra keys filtered)."""
    from agent.config.session_config import SessionConfig
    return SessionConfig(**_filter_model_fields(merged, SessionConfig))


def agent_config_from_merged(merged: Dict[str, Any]):
    """Build an ``AgentConfig`` from a merged dict (extra keys filtered)."""
    from agent.config.models import AgentConfig
    return AgentConfig(**_filter_model_fields(merged, AgentConfig))


# ═══════════════════════════════════════════════════════════════════════════
#  ConfigManager class
# ═══════════════════════════════════════════════════════════════════════════


class ConfigManager:
    """
    Central config management facade.

    Wraps all standalone config-translation functions as ``@staticmethod``
    methods so callers (server.py, bridge.py) can use a single import
    and instance.  Also adds higher-level convenience methods
    (``get_frontend_config``, ``apply_config``, ``validate``) that
    reduce boilerplate in WebSocket handlers.

    Typical usage::

        config_manager = ConfigManager()
        backend = config_manager.translate_frontend_config(fe_config)
        fe_config = config_manager.get_frontend_config(bridge)
        errors = config_manager.validate(fe_config)
    """

    # ── Class-level references to module constants ──────────────────────
    FALLBACK_FRONTEND_CONFIG: Dict[str, Any] = FALLBACK_FRONTEND_CONFIG

    @staticmethod
    def load_global_defaults() -> Dict[str, Any]:
        """Load global defaults from ``~/.thoughtmachine/user/defaults.json``."""
        return load_global_defaults()

    @staticmethod
    def translate_frontend_config(fe_config: Dict[str, Any]) -> Dict[str, Any]:
        """Translate frontend config format to ``AgentConfig`` format."""
        return translate_frontend_config(fe_config)

    @staticmethod
    def frontend_config_from_bridge(bridge) -> Dict[str, Any]:
        """Convert bridge's ``SessionConfig`` back to frontend config format."""
        return frontend_config_from_bridge(bridge)

    @staticmethod
    def backend_to_frontend_config(backend: Dict[str, Any]) -> Dict[str, Any]:
        """Convert backend ``AgentConfig`` format to frontend format."""
        return backend_to_frontend_config(backend)

    @staticmethod
    def default_frontend_config() -> Dict[str, Any]:
        """Return config in frontend format, merged with global defaults."""
        return default_frontend_config()

    @staticmethod
    def resolve_full_config(
        workspace_id: Optional[str] = None,
        session_id: Optional[str] = None,
        provider_id: Optional[str] = None,
        worker_overrides: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Resolve the full config by merging all layers (module-level)."""
        return resolve_full_config(
            workspace_id=workspace_id,
            session_id=session_id,
            provider_id=provider_id,
            worker_overrides=worker_overrides,
        )

    @staticmethod
    def resolve_provider_fields(
        session_config,
        *,
        workspace_id: Optional[str] = None,
        session_id: Optional[str] = None,
        provider_id: Optional[str] = None,
        overwrite: bool = False,
        preserve: Iterable[str] = (),
    ):
        """Fill provider credentials on a ``SessionConfig`` (module-level)."""
        return resolve_provider_fields(
            session_config,
            workspace_id=workspace_id,
            session_id=session_id,
            provider_id=provider_id,
            overwrite=overwrite,
            preserve=preserve,
        )

    @staticmethod
    def session_config_from_merged(merged: Dict[str, Any]):
        """Build a ``SessionConfig`` from a merged dict (extra keys filtered)."""
        return session_config_from_merged(merged)

    @staticmethod
    def agent_config_from_merged(merged: Dict[str, Any]):
        """Build an ``AgentConfig`` from a merged dict (extra keys filtered)."""
        return agent_config_from_merged(merged)

    @staticmethod
    def config_to_dict(cfg) -> Dict[str, Any]:
        """Convert an ``AgentConfig`` to a plain dict for JSON serialization."""
        return config_to_dict(cfg)

    @staticmethod
    def atomic_replace(data: dict, dst: str, work_dir: str, retries: int = 3) -> None:
        """Atomically write *data* as JSON to *dst*, with Windows-safe retries."""
        return atomic_replace(data, dst, work_dir, retries)

    # ── Higher-level convenience methods ─────────────────────────────

    @staticmethod
    def get_frontend_config(bridge) -> Dict[str, Any]:
        """
        Get the frontend-format config for a bridge.

        Thin wrapper around ``frontend_config_from_bridge`` with a cleaner
        name for callers that want a read-only snapshot of the current
        bridge configuration.
        """
        return frontend_config_from_bridge(bridge)

    @staticmethod
    def get_effective_config(
        bridge_or_config,
        workspace_id: Optional[str] = None,
        workspace_path: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Get the COMPLETE effective agent config (api_key redacted).

        Wrapper around the module-level ``get_effective_config``.
        """
        return get_effective_config(
            bridge_or_config,
            workspace_id=workspace_id,
            workspace_path=workspace_path,
        )

    @staticmethod
    def session_config_to_frontend(
        session_config,
        workspace_path: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Convert a ``SessionConfig`` directly to frontend format (no bridge needed)."""
        cfg_dict = config_to_dict(session_config)
        result = backend_to_frontend_config(cfg_dict)
        # Check if API key is configured
        api_key = getattr(session_config, "api_key", "") or ""
        if not api_key:
            api_key = (
                os.getenv("OPENAI_API_KEY")
                or os.getenv("DEEPSEEK_API_KEY")
                or os.getenv("OPENAI_COMPATIBLE_API_KEY")
                or ""
            )
        result["api_key_configured"] = bool(api_key)
        if workspace_path:
            result["workspace_path"] = workspace_path
        return result

    @staticmethod
    def resolve_effective_permissions(
        session_config,
        session_id: Optional[str] = None,
        workspace_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Resolve the EFFECTIVE session permissions — ALWAYS gate-computed.

        The vault permission store is the single source of truth (Edge 2): the
        profile is computed by the security gate
        (``security.security_gate.get_effective_permissions``) in every case.
        There is NO in-memory projection of
        ``session_config.session_permissions`` any more.

        * When a ``session_id`` AND a ``workspace_id`` are both available the
          gate runs in disk-authoritative mode — it re-reads the session grants
          (``read_session_permissions``) and the workspace ceiling
          (``workspace_ceiling``) from the vault, merges them with the
          workspace capabilities, and fails CLOSED to a deny-all profile if the
          store cannot be read;
        * when *either* identifier is missing the vault store cannot be
          consulted and there is NO in-memory projection to fall back to, so
          the profile ALSO fails CLOSED — the gate's canonical deny-all session
          plus deny-all ceiling are merged and yield the all-banned 6-key shape.

        ``session_config`` is accepted for call-site compatibility only; it is
        deliberately NOT consulted (neither its ``session_permissions`` nor its
        ``workspace_id``), because the vault store — never the in-memory dict —
        decides the profile, and the two identifiers must be supplied by the
        caller.

        Returns a flat dict keyed by the six canonical permission categories
        (``container`` / ``filesystem`` / ``git`` / ``host_bash`` / ``mcp`` /
        ``network``); each value is a string level or a bool.

        The gate's profile carries the two-axis PAIR ``{"level": L, "policy":
        P}`` for every grain whose policy is not ``allow``.  That pair is a
        STORAGE / ENFORCEMENT shape; this method's contract is the FLAT map, so
        the profile is projected through the SAME shared projection the REST
        ``effective_permissions`` route uses (``session_routes._project_effective``)
        -- the pair never reaches a WS config payload.  The policy axis is not
        carried by this return shape (its callers embed the value verbatim as
        the flat ``permissions`` map).
        """
        from security.security_gate import (
            get_effective_permissions as _gate_effective,
        )
        from thoughtmachine.security import SessionPermissions
        from thoughtmachine.workspace_capabilities import (
            WorkspaceCapabilities,
            load_workspace_capabilities,
        )

        # Disk-authoritative resolution (mirrors the session REST effective
        # computation): grants + ceiling come from the vault permission store;
        # any store error fails closed to a deny-all profile inside the gate.
        if session_id and workspace_id:
            caps = load_workspace_capabilities(workspace_id)
            if caps is None:
                caps = WorkspaceCapabilities.default()
            profile = _gate_effective(
                SessionPermissions(),
                caps,
                session_id=session_id,
                workspace_id=workspace_id,
            )
        else:
            # No (or only a partial) identifier: the vault store is unreachable
            # and there is no in-memory projection to fall back to -> FAIL
            # CLOSED.  Reuse the gate's canonical deny-all sentinels so the
            # fail-closed shape cannot drift from the gate's own disk-failure
            # profile.
            from security.security_gate import (
                _DISK_FAIL_CLOSED_CEILING as _deny_all_ceiling,
                _DISK_FAIL_CLOSED_SESSION as _deny_all_session,
            )

            profile = _gate_effective(
                _deny_all_session,
                WorkspaceCapabilities.default(),
                _deny_all_ceiling,
            )

        # Lazy import (import precedent: workspace_routes.py effective_permissions
        # handler): ONE projection for every wire surface, never a second copy.
        from web_ui.backend.session_routes import _project_effective

        flat, _policies = _project_effective(profile)
        return flat

    @staticmethod
    def extract_settings(frontend_config: Dict[str, Any]) -> Dict[str, Any]:
        """
        Extract core operational settings from a frontend-format config dict.

        Returns a subset containing only the operational knobs that control
        agent behaviour (provider, model, temperature, mode, etc.), excluding
        tools, permissions, and workspace metadata.
        """
        keys = (
            "mode",
            "provider",
            "provider_id",
            "model",
            "base_url",
            "temperature",
            "top_p",
            "max_tokens",
            "max_turns",
            "timeout_seconds",
            "system_prompt",
            "system_prompt_addendum",
            "api_key_configured",
        )
        return {k: frontend_config.get(k) for k in keys if k in frontend_config}

    @staticmethod
    def apply_config(
        config_dict: Dict[str, Any],
        current_config,
        is_running: bool = False,
        has_session: bool = False,
        workspace_path: Optional[str] = None,
        workspace_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> tuple[Dict[str, Any], Optional[Any]]:
        """
        Validate + translate the frontend config dict and apply it to the session.

        Moves the validation logic from ``bridge.apply_config()`` into here.
        Does **not** do controller update, container sync, or persistence.

        Args:
            config_dict: Raw frontend config dict.
            current_config: The current ``SessionConfig`` instance.
            is_running: Whether the bridge is currently running.
            has_session: Whether a session has been started.
            workspace_path: Workspace root path (echoed into the frontend dict).
            workspace_id: Workspace whose config layers to resolve credentials from.
            session_id: Session whose metadata layer to resolve credentials from.

        Returns:
            ``(frontend_format_dict, updated_SessionConfig_or_None)``
        """
        import copy
        from agent.config.session_config import SessionConfig, normalize_system_prompt
        from agent.config.provider_profile import ProviderManager

        # Work on a copy to avoid mutating caller's object on failure
        session_config = copy.deepcopy(current_config)

        # Mode field — only mutable before session starts
        if "mode" in config_dict:
            new_mode = config_dict["mode"]
            valid_modes = {"agent", "engineer", "custom"}
            if new_mode not in valid_modes:
                log("WARNING", "server.bridge",
                    f"apply_config: invalid mode '{new_mode}'")
            elif has_session or is_running:
                log("WARNING", "server.bridge",
                    f"apply_config: mode change to '{new_mode}' rejected — "
                    f"mode is immutable after session start")
            elif new_mode != session_config.mode:
                log("INFO", "server.bridge",
                    f"apply_config: changing mode from '{session_config.mode}' to '{new_mode}'")
                old_cfg = session_config.model_dump(exclude={'api_key'}, exclude_none=True)
                old_cfg['mode'] = new_mode
                try:
                    session_config = SessionConfig(**old_cfg)
                except Exception as e:
                    log("WARNING", "server.bridge",
                        f"apply_config: failed to apply mode '{new_mode}': {e}")

        # Tool changes (apply in EVERY mode: the mode preset is a default, not a lock)
        if "enabled_tools" in config_dict:
            session_config.update_tools(config_dict["enabled_tools"])

        # Prompt changes (apply in EVERY mode: the mode's prompt resource is a
        # default, not a lock)
        # Defense-in-depth: normalize the raw client value BEFORE update_prompt
        # (SessionConfig.update_prompt also normalizes) so a file-object dict
        # {"name", "content", ...} can never be stored raw and later
        # str()/json.dumps-ed into the LLM system message.
        if "system_prompt" in config_dict:
            session_config.update_prompt(
                normalize_system_prompt(config_dict["system_prompt"])
            )

        # Additive prompt channel — behaves like the base prompt: accepted in
        # EVERY mode.  The addendum only ever APPENDS to the assembled prompt
        # (LLMClient.ensure_system_prompt), so it composes with a mode's
        # default prompt instead of replacing it.
        if "system_prompt_addendum" in config_dict:
            session_config.update_prompt_addendum(
                normalize_system_prompt(config_dict["system_prompt_addendum"])
            )

        # Mutable fields (always allowed regardless of mode)
        for field in ("provider_id", "model", "base_url", "temperature", "top_p", "max_turns",
                      "timeout_seconds",
                      "token_monitor_warning_threshold", "token_monitor_critical_threshold"):
            if field in config_dict:
                setattr(session_config, field, config_dict[field])

        # Session permissions — the apply_config payload is NOT a grant carrier.
        #
        # The vault permission SIDECAR (P1) is the single canonical grant store;
        # grants are written ONLY through the canonical REST writer
        # ``PUT /api/session/{id}/permissions``.  A ``session_permissions`` key
        # arriving on the config payload is therefore IGNORED (stripped) so no
        # config carrier can resurrect a grant — the shipped frontend already
        # strips the key before sending (ConfigPanel.jsx).  A WARNING names the
        # dropped field so a misdirected write is visible rather than silent.
        if "session_permissions" in config_dict:
            config_dict = {
                k: v for k, v in config_dict.items() if k != "session_permissions"
            }
            logger.warning(
                "apply_config: ignoring %r in config payload — the canonical "
                "grant store is the session permission sidecar; use "
                "PUT /api/session/{id}/permissions to change grants",
                "session_permissions",
            )

        # Resolve provider credentials through the FULL config chain — the
        # start path (Bridge.start) uses the same helper, so the derived
        # api_key/base_url can no longer differ between turn 1 and turn N.
        #
        # Two guards keep a genuine user edit authoritative:
        #   * ``overwrite`` — a real provider switch (payload provider_id !=
        #     live provider_id) replaces stale credentials from the old
        #     provider profile.
        #   * ``preserve`` — a non-empty payload value that DIFFERS from the
        #     live config is an explicit user override and must win.  A pure
        #     echo of the snapshot (the frontend re-sends the resolved
        #     config on every continue_session) equals the live value, so it
        #     does not block re-resolution on a provider switch.
        if "provider_id" in config_dict and config_dict["provider_id"]:
            try:
                provider_changed = (
                    getattr(current_config, "provider_id", None)
                    != config_dict["provider_id"]
                )
                preserve = {
                    field for field in ("api_key", "base_url")
                    if config_dict.get(field)
                    and config_dict[field] != getattr(current_config, field, None)
                }
                resolve_provider_fields(
                    session_config,
                    workspace_id=workspace_id,
                    session_id=session_id,
                    provider_id=config_dict["provider_id"],
                    overwrite=provider_changed,
                    preserve=preserve,
                )
            except Exception as e:
                log("WARNING", "server.bridge",
                    f"Provider resolution failed during apply_config: {e}")

        # Convert updated session_config to frontend format for broadcasting
        frontend_result = ConfigManager.session_config_to_frontend(
            session_config, workspace_path=workspace_path
        )

        return frontend_result, session_config

    @staticmethod
    def validate(config: Dict[str, Any]) -> Dict[str, Any]:
        """
        Validate a frontend-format config dict.

        Checks for common configuration issues and returns a dict with:

        - ``valid`` (bool): ``True`` if no blocking errors found.
        - ``errors`` (list): blocking issues (e.g., missing provider).
        - ``warnings`` (list): non-blocking suggestions.
        - ``field_errors`` (dict): field-level error messages.
        """
        errors: list = []
        warnings: list = []
        field_errors: Dict[str, str] = {}

        if not config:
            errors.append("Config is empty")
            return {"valid": False, "errors": errors, "warnings": [], "field_errors": {}}

        # Check required fields
        if not config.get("provider"):
            field_errors["provider"] = "Provider is required"
            errors.append("No provider selected")

        if not config.get("model"):
            field_errors["model"] = "Model is required"
            errors.append("No model specified")

        # Check for potentially unsafe API key exposure
        api_key = config.get("api_key", "")
        if api_key and len(api_key) > 0:
            warnings.append("API key included in config; will be stripped before persistence")

        # Check temperature range
        temp = config.get("temperature", 1.0)
        if temp is not None:
            try:
                t = float(temp)
                if t < 0.0 or t > 2.0:
                    warnings.append(f"Temperature {t} is outside recommended range [0.0, 2.0]")
            except (ValueError, TypeError):
                field_errors["temperature"] = "Temperature must be a number"
                errors.append("Invalid temperature value")

        # Check max_turns
        max_turns = config.get("max_turns", 200)
        if max_turns is not None:
            try:
                mt = int(max_turns)
                if mt < 1:
                    field_errors["max_turns"] = "Must be at least 1"
                    errors.append("max_turns must be at least 1")
            except (ValueError, TypeError):
                field_errors["max_turns"] = "Must be an integer"
                errors.append("Invalid max_turns value")

        # Check timeout_seconds
        timeout_seconds = config.get("timeout_seconds")
        if timeout_seconds is not None:
            try:
                ts = int(timeout_seconds)
                if ts < 1:
                    field_errors["timeout_seconds"] = "Must be at least 1"
                    errors.append("timeout_seconds must be at least 1")
            except (ValueError, TypeError):
                field_errors["timeout_seconds"] = "Must be an integer"
                errors.append("Invalid timeout_seconds value")

        # Check token monitor thresholds — warning must stay below critical
        warn_thr = config.get("token_monitor_warning_threshold")
        crit_thr = config.get("token_monitor_critical_threshold")
        if warn_thr is not None and crit_thr is not None:
            try:
                if int(warn_thr) >= int(crit_thr):
                    field_errors["token_monitor_warning_threshold"] = (
                        "Warning threshold must be below critical threshold")
                    warnings.append("Warning threshold should be below critical threshold")
            except (ValueError, TypeError):
                pass

        # Check workspace_path
        workspace = config.get("workspace_path", "")
        if workspace and not os.path.isdir(workspace):
            warnings.append(f"Workspace path '{workspace}' does not exist on disk")

        return {
            "valid": len(errors) == 0,
            "errors": errors,
            "warnings": warnings,
            "field_errors": field_errors,
        }

        return {
            "valid": len(errors) == 0,
            "errors": errors,
            "warnings": warnings,
            "field_errors": field_errors,
        }
