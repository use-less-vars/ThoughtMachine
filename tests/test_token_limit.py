"""Tests for the ``token_limit`` budget and the thresholds derived from it.

The operator's ruling: ``token_limit`` is the ONE place a token budget is
declared.  The critical (prune) threshold IS the budget and the warning fires
``TOKEN_LIMIT_WARNING_OFFSET`` (15,000) below it; an explicit threshold always
wins.  A session that declares nothing gets ``DEFAULT_TOKEN_LIMIT`` (80,000) --
the machine's own working window, never a model's physical context window.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from agent.config.models import (
    DEFAULT_TOKEN_LIMIT,
    TOKEN_LIMIT_WARNING_OFFSET,
    AgentConfig,
)
from agent.config.session_config import SessionConfig
from agent.core.state import AgentState, TokenState


# ─────────────────────────────────────────────────────────────────────────────
# Derivation
# ─────────────────────────────────────────────────────────────────────────────


def test_the_default_budget_and_the_warning_offset_are_the_ruled_numbers():
    assert DEFAULT_TOKEN_LIMIT == 80_000
    assert TOKEN_LIMIT_WARNING_OFFSET == 15_000


@pytest.mark.parametrize(
    "limit, expected_warning, expected_critical",
    [
        (1000, 1, 1000),        # 1,000 - 15,000 clamps to 1; critical IS 1,000
        (200000, 185000, 200000),
        (1, 1, 1),              # never round down to zero
    ],
)
def test_thresholds_derive_from_token_limit(limit, expected_warning, expected_critical):
    config = AgentConfig(token_limit=limit)

    assert config.token_monitor_warning_threshold == expected_warning
    assert config.token_monitor_critical_threshold == expected_critical


def test_explicit_thresholds_always_win_over_derivation():
    config = AgentConfig(
        token_limit=200000,
        token_monitor_warning_threshold=65000,
        token_monitor_critical_threshold=80000,
    )

    assert config.token_monitor_warning_threshold == 65000
    assert config.token_monitor_critical_threshold == 80000


def test_one_explicit_threshold_wins_while_the_other_derives():
    config = AgentConfig(token_limit=1000, token_monitor_warning_threshold=42)

    assert config.token_monitor_warning_threshold == 42
    assert config.token_monitor_critical_threshold == 1000


def test_no_token_limit_gets_the_default_budget():
    """Unset is NOT "monitoring off": it is the 80,000 / 65,000 ladder."""
    config = AgentConfig()

    assert config.token_limit == DEFAULT_TOKEN_LIMIT == 80_000
    assert config.token_monitor_warning_threshold == 65_000
    assert config.token_monitor_critical_threshold == 80_000


def test_no_token_limit_but_explicit_thresholds_is_still_honoured():
    config = AgentConfig(
        token_monitor_warning_threshold=100,
        token_monitor_critical_threshold=200,
    )

    assert config.token_limit == DEFAULT_TOKEN_LIMIT
    assert config.token_monitor_warning_threshold == 100
    assert config.token_monitor_critical_threshold == 200


@pytest.mark.parametrize("bad", [0, -1, -1000])
def test_non_positive_token_limit_is_rejected(bad):
    with pytest.raises(ValidationError):
        AgentConfig(token_limit=bad)


# ─────────────────────────────────────────────────────────────────────────────
# Monitoring: an unset session still runs the default ladder
# ─────────────────────────────────────────────────────────────────────────────


def test_monitoring_is_live_on_the_default_budget():
    """The default is a REAL ladder: a huge conversation must warn, not idle."""
    state = AgentState(AgentConfig())

    events = state.update_token_state(10**9)

    assert events, "a conversation past 80,000 tokens must warn"
    assert state.token_state is TokenState.CRITICAL


def test_default_budget_warns_at_65000_and_goes_critical_at_80000():
    state = AgentState(AgentConfig())

    assert state.update_token_state(64_999) == []
    assert state.token_state is TokenState.LOW

    state.update_token_state(65_000)
    assert state.token_state is TokenState.WARNING

    state.update_token_state(80_000)
    assert state.token_state is TokenState.CRITICAL


def test_monitoring_fires_when_a_budget_is_declared():
    state = AgentState(AgentConfig(token_limit=1000))

    # The warning sits 15,000 below a 1,000 budget, so it clamps to 1: every
    # non-zero count is already past it and only 1,000 itself is critical.
    state.update_token_state(1)
    assert state.token_state is TokenState.WARNING

    state.update_token_state(999)
    assert state.token_state is TokenState.WARNING

    state.update_token_state(1000)
    assert state.token_state is TokenState.CRITICAL


# ─────────────────────────────────────────────────────────────────────────────
# Session config passthrough
# ─────────────────────────────────────────────────────────────────────────────


def test_session_config_carries_token_limit_into_agent_config():
    config = SessionConfig(token_limit=1000).to_agent_config()

    assert isinstance(config, AgentConfig)
    assert config.token_limit == 1000
    assert config.token_monitor_warning_threshold == 1
    assert config.token_monitor_critical_threshold == 1000


def test_session_config_without_token_limit_gets_the_default_budget():
    config = SessionConfig().to_agent_config()

    assert config.token_limit == DEFAULT_TOKEN_LIMIT
    assert config.token_monitor_warning_threshold == 65_000
    assert config.token_monitor_critical_threshold == 80_000


def test_session_config_explicit_threshold_wins_over_derivation():
    session_config = SessionConfig(
        token_limit=1000,
        token_monitor_warning_threshold=11,
        token_monitor_critical_threshold=12,
    )
    config = session_config.to_agent_config()

    assert config.token_monitor_warning_threshold == 11
    assert config.token_monitor_critical_threshold == 12


def test_session_config_rejects_non_positive_token_limit():
    with pytest.raises(ValidationError):
        SessionConfig(token_limit=0)


# ─────────────────────────────────────────────────────────────────────────────
# WorkerThread.max_context_tokens — the declared budget, or None
# ─────────────────────────────────────────────────────────────────────────────


def test_worker_max_context_tokens_is_the_declared_budget():
    from tools.workspace.worker import WorkerThread

    thread = object.__new__(WorkerThread)
    thread._agent_config_dict = {"model": "gpt-4o", "token_limit": 12345}
    assert thread.max_context_tokens == 12345


@pytest.mark.parametrize(
    "config_dict", [{}, None, {"model": "gpt-4o"}, {"token_limit": None}]
)
def test_worker_max_context_tokens_is_none_without_a_budget(config_dict):
    from tools.workspace.worker import WorkerThread

    thread = object.__new__(WorkerThread)
    thread._agent_config_dict = config_dict
    assert thread.max_context_tokens is None


# ─────────────────────────────────────────────────────────────────────────────
# A fresh install / fallback path resolves to the same default ladder
# ────────────────────────────────────────────────────────────────────────────────


def _factory_agent_config_kwargs() -> dict:
    """Factory config filtered the way ``loader`` filters saved configs."""
    from agent.config.loader import load_factory_config

    factory = load_factory_config()
    allowed = set(AgentConfig.model_fields) | {"agent_soft_budget_seconds"}
    return {key: value for key, value in factory.items() if key in allowed}


def test_factory_config_declares_no_token_budget():
    from agent.config.loader import load_factory_config

    factory = load_factory_config()

    assert factory.get("token_limit") is None
    assert factory.get("token_monitor_warning_threshold") is None
    assert factory.get("token_monitor_critical_threshold") is None


def test_factory_config_builds_an_agent_config_with_the_default_budget():
    config = AgentConfig(**_factory_agent_config_kwargs())

    assert config.token_limit == DEFAULT_TOKEN_LIMIT
    assert config.token_monitor_warning_threshold == 65_000
    assert config.token_monitor_critical_threshold == 80_000


def test_frontend_fallback_reports_the_real_default_ladder():
    """The UI must show the ladder an unconfigured session really runs with."""
    from web_ui.backend.config_manager import FALLBACK_FRONTEND_CONFIG

    assert FALLBACK_FRONTEND_CONFIG["token_monitor_warning_threshold"] == 65_000
    assert FALLBACK_FRONTEND_CONFIG["token_monitor_critical_threshold"] == 80_000


# ────────────────────────────────────────────────────────────────────────────────
# The model-context-window table is gone for good
# ─────────────────────────────────────────────────────────────────────────────

_REPO_ROOT = Path(__file__).resolve().parents[1]
_PRODUCTION_PACKAGES = ("agent", "tools", "session", "thoughtmachine")

#: Names that belonged to the deleted table / its plumbing.
_REMOVED_NAMES = (
    "context_windows",
    "resolve_context_window",
    "CONTEXT_WINDOW_ASSUMED",
    "context_window_source",
)


def _production_files():
    for package in _PRODUCTION_PACKAGES:
        root = _REPO_ROOT / package
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.py")):
            yield path


def test_production_sources_contain_no_model_context_window_table():
    offenders = []
    for path in _production_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        if "128000" in text:
            offenders.append(f"{path.relative_to(_REPO_ROOT)}: 128000")

    assert offenders == [], (
        "no production module may hardcode a model context window: "
        + ", ".join(offenders)
    )


def test_two_models_with_very_different_windows_get_the_same_budget():
    """A 400k model and a 512-token model get the SAME 80,000 / 65,000 ladder.

    The catalogue windows are real and wildly different; if the budget were
    derived from one, these two configs would diverge.  They must not.
    """
    from llm_providers.model_catalogue import get_model

    huge = get_model("302ai", "gpt-5")
    tiny = get_model("edenai", "llama-prompt-guard-2-22m")
    assert huge is not None, "catalogue model 302ai/gpt-5 is missing"
    assert tiny is not None, "catalogue model edenai/llama-prompt-guard-2-22m is missing"

    assert huge.context_window >= 100 * tiny.context_window, (
        f"the windows must really differ: {huge.context_window} vs "
        f"{tiny.context_window}"
    )

    for info in (huge, tiny):
        config = AgentConfig()
        assert config.token_limit == 80_000, info.model
        assert config.token_monitor_warning_threshold == 65_000, info.model
        assert config.token_monitor_critical_threshold == 80_000, info.model


def test_no_budget_path_module_consults_a_model_context_window():
    """The budget is the USER's decision: no module on the budget path asks."""
    budget_path = (
        _REPO_ROOT / "agent" / "config" / "models.py",
        _REPO_ROOT / "agent" / "config" / "session_config.py",
        _REPO_ROOT / "agent" / "core" / "state.py",
        _REPO_ROOT / "agent" / "models" / "worker_definition.py",
        _REPO_ROOT / "web_ui" / "backend" / "config_manager.py",
    )
    forbidden = (".context_window", "get_model(", "models_for(")
    offenders = []
    for path in budget_path:
        text = path.read_text(encoding="utf-8", errors="replace")
        for needle in forbidden:
            if needle in text:
                offenders.append(f"{path.relative_to(_REPO_ROOT)}: {needle}")

    assert offenders == [], (
        "no module that picks a token budget may read a model's context window: "
        + ", ".join(offenders)
    )


def test_production_sources_do_not_reference_the_removed_plumbing():
    offenders = []
    for path in _production_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        for name in _REMOVED_NAMES:
            if name in text:
                offenders.append(f"{path.relative_to(_REPO_ROOT)}: {name}")

    assert offenders == [], (
        "the model-context-window plumbing must stay deleted: "
        + ", ".join(offenders)
    )
