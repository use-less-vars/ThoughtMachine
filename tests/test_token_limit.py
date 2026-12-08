"""Tests for the ``token_limit`` budget and the thresholds derived from it.

The operator's ruling: ``token_limit`` is the ONE place a token budget is
declared.  The warning/critical thresholds derive from it at 60%/80%, an
explicit threshold always wins, and with no ``token_limit`` nothing is derived
at all -- monitoring is disabled rather than compared against a number nobody
declared.  No model context window is ever consulted.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from agent.config.models import (
    TOKEN_LIMIT_CRITICAL_RATIO,
    TOKEN_LIMIT_WARNING_RATIO,
    AgentConfig,
)
from agent.config.session_config import SessionConfig
from agent.core.state import AgentState, TokenState


# ─────────────────────────────────────────────────────────────────────────────
# Derivation
# ─────────────────────────────────────────────────────────────────────────────


def test_ratios_are_the_ruled_sixty_and_eighty_percent():
    assert TOKEN_LIMIT_WARNING_RATIO == 0.60
    assert TOKEN_LIMIT_CRITICAL_RATIO == 0.80


@pytest.mark.parametrize(
    "limit, expected_warning, expected_critical",
    [
        (1000, 600, 800),
        (200000, 120000, 160000),
        (1, 1, 1),          # never rounds down to zero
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
    assert config.token_monitor_critical_threshold == 800


def test_no_token_limit_derives_nothing():
    config = AgentConfig()

    assert config.token_limit is None
    assert config.token_monitor_warning_threshold is None
    assert config.token_monitor_critical_threshold is None


def test_no_token_limit_but_explicit_thresholds_is_still_honoured():
    config = AgentConfig(
        token_monitor_warning_threshold=100,
        token_monitor_critical_threshold=200,
    )

    assert config.token_limit is None
    assert config.token_monitor_warning_threshold == 100
    assert config.token_monitor_critical_threshold == 200


@pytest.mark.parametrize("bad", [0, -1, -1000])
def test_non_positive_token_limit_is_rejected(bad):
    with pytest.raises(ValidationError):
        AgentConfig(token_limit=bad)


# ─────────────────────────────────────────────────────────────────────────────
# Monitoring: disabled when nothing is declared, live when it is
# ─────────────────────────────────────────────────────────────────────────────


def test_monitoring_is_disabled_without_a_budget():
    state = AgentState(AgentConfig())

    events = state.update_token_state(10**9)

    assert events == []
    assert state.token_state is TokenState.LOW
    assert state.last_token_warning_state is TokenState.LOW


def test_monitoring_stays_disabled_even_after_a_huge_conversation():
    state = AgentState(AgentConfig())

    for tokens in (1, 10**6, 10**9):
        assert state.update_token_state(tokens) == []
        assert state.token_state is TokenState.LOW


def test_monitoring_fires_when_a_budget_is_declared():
    state = AgentState(AgentConfig(token_limit=1000))

    assert state.update_token_state(100) == []
    assert state.token_state is TokenState.LOW

    state.update_token_state(700)  # 70% -> past the derived 60% warning
    assert state.token_state is TokenState.WARNING

    state.update_token_state(900)  # 90% -> past the derived 80% critical
    assert state.token_state is TokenState.CRITICAL


# ─────────────────────────────────────────────────────────────────────────────
# Session config passthrough
# ─────────────────────────────────────────────────────────────────────────────


def test_session_config_carries_token_limit_into_agent_config():
    config = SessionConfig(token_limit=1000).to_agent_config()

    assert isinstance(config, AgentConfig)
    assert config.token_limit == 1000
    assert config.token_monitor_warning_threshold == 600
    assert config.token_monitor_critical_threshold == 800


def test_session_config_without_token_limit_declares_nothing():
    config = SessionConfig().to_agent_config()

    assert config.token_limit is None
    assert config.token_monitor_warning_threshold is None
    assert config.token_monitor_critical_threshold is None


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
# A fresh install / fallback path must declare NO budget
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


def test_factory_config_builds_an_agent_config_that_declares_no_budget():
    config = AgentConfig(**_factory_agent_config_kwargs())

    assert config.token_limit is None
    assert config.token_monitor_warning_threshold is None
    assert config.token_monitor_critical_threshold is None


def test_frontend_fallback_invents_no_token_budget():
    from web_ui.backend.config_manager import FALLBACK_FRONTEND_CONFIG

    assert FALLBACK_FRONTEND_CONFIG["token_monitor_warning_threshold"] is None
    assert FALLBACK_FRONTEND_CONFIG["token_monitor_critical_threshold"] is None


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
