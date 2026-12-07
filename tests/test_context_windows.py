"""P0: model context windows are facts when known and LABELLED guesses when not.

These tests pin the single source of truth (``agent/config/context_windows``)
and the two things the P0 slice removed: the duplicated window tables with
their silent ``128000`` fallbacks (``WorkerThread.max_context_tokens`` and
``TokenCounter.get_model_context_window``) and the made-up prices an unknown
model used to be billed at.
"""

from __future__ import annotations

import ast
import types
from pathlib import Path

import pytest

from agent.config import context_windows as cw
from agent.config.context_windows import (
    CONTEXT_WINDOW_ASSUMED,
    CONTEXT_WINDOW_ASSUMED_ENV,
    CRITICAL_RATIO,
    MODEL_CONTEXT_WINDOWS,
    SOURCE_ASSUMED,
    SOURCE_TABLE,
    WARNING_RATIO,
    resolve_context_window,
    thresholds_for,
)
from agent.config.models import AgentConfig
from agent.core.token_counter import TokenCounter
from tools.workspace.worker_thread import WorkerThread

REPO_ROOT = Path(__file__).resolve().parent.parent

ASSUMED_WARNING_FRAGMENT = "No context window is known"


@pytest.fixture(autouse=True)
def clean_assumed_state(monkeypatch):
    """Each test starts with no warned models and no environment override."""
    monkeypatch.delenv(CONTEXT_WINDOW_ASSUMED_ENV, raising=False)
    cw.reset_assumed_warnings()
    yield
    cw.reset_assumed_warnings()


def make_worker(tmp_path, model: str) -> WorkerThread:
    """Build a hermetic WorkerThread (no Agent is constructed)."""
    return WorkerThread(
        name="ctx-w",
        definition={},
        agent_config={"provider": "openai", "model": model},
        workspace_dir=tmp_path,
        session_permissions={},
    )


# ---------------------------------------------------------------------------
# Known models: the table answers, and nothing is announced as a guess
# ---------------------------------------------------------------------------

class TestKnownModels:
    @pytest.mark.parametrize(
        ("model", "expected"),
        [
            ("gpt-4o", 128_000),
            # Longest fragment wins: "gpt-4-turbo" must not be swallowed by
            # "gpt-4" (which is 8192).
            ("gpt-4-turbo", 128_000),
            ("gpt-4-turbo-2024-04-09", 128_000),
            ("gpt-4o-2024-08-06", 128_000),
            ("gpt-4", 8_192),
            ("gpt-4-32k", 32_768),
            ("gpt-3.5-turbo-16k", 16_385),
            ("deepseek-reasoner", 128_000),
            ("deepseek-chat", 128_000),
            ("claude-3-opus-20240229", 200_000),
            ("claude-3-5-sonnet-20241022", 200_000),
            ("step-3.5", 128_000),
            # Name as configured may differ in case / carry whitespace.
            ("  GPT-4O  ", 128_000),
        ],
    )
    def test_table_hit_reports_the_table_value(self, model, expected, caplog):
        with caplog.at_level("WARNING", logger=cw.__name__):
            tokens, source = resolve_context_window(model)
        assert (tokens, source) == (expected, SOURCE_TABLE)
        assert ASSUMED_WARNING_FRAGMENT not in caplog.text

    def test_table_values_are_positive_ints(self):
        for model, window in MODEL_CONTEXT_WINDOWS.items():
            assert isinstance(window, int) and window > 0, model


# ---------------------------------------------------------------------------
# Unknown models: an explicitly labelled assumption, announced once
# ---------------------------------------------------------------------------

class TestAssumedModels:
    def test_unknown_model_is_labelled_assumed(self, caplog):
        with caplog.at_level("WARNING", logger=cw.__name__):
            tokens, source = resolve_context_window("mystery-model-v1")
        assert tokens == CONTEXT_WINDOW_ASSUMED == 32_000
        assert source == SOURCE_ASSUMED

    def test_unknown_model_is_announced_exactly_once(self, caplog):
        with caplog.at_level("WARNING", logger=cw.__name__):
            resolve_context_window("mystery-model-v1")
            resolve_context_window("mystery-model-v1")
            resolve_context_window("mystery-model-v1")
        warnings = [
            r for r in caplog.records
            if r.levelno == 30 and ASSUMED_WARNING_FRAGMENT in r.getMessage()
        ]
        assert len(warnings) == 1
        assert "mystery-model-v1" in warnings[0].getMessage()

    def test_each_unknown_model_is_announced_separately(self, caplog):
        with caplog.at_level("WARNING", logger=cw.__name__):
            resolve_context_window("mystery-model-v1")
            resolve_context_window("mystery-model-v2")
        warnings = [
            r for r in caplog.records
            if r.levelno == 30 and ASSUMED_WARNING_FRAGMENT in r.getMessage()
        ]
        assert len(warnings) == 2

    def test_reset_makes_the_warning_fire_again(self, caplog):
        resolve_context_window("mystery-model-v1")
        cw.reset_assumed_warnings()
        with caplog.at_level("WARNING", logger=cw.__name__):
            resolve_context_window("mystery-model-v1")
        assert any(ASSUMED_WARNING_FRAGMENT in r.getMessage() for r in caplog.records)

    @pytest.mark.parametrize("model", [None, "", "   "])
    def test_no_model_name_means_no_warning(self, model, caplog):
        """'No model configured yet' is not the same signal as 'unknown model'."""
        with caplog.at_level("WARNING", logger=cw.__name__):
            tokens, source = resolve_context_window(model)
        assert (tokens, source) == (CONTEXT_WINDOW_ASSUMED, SOURCE_ASSUMED)
        assert caplog.text == ""


# ---------------------------------------------------------------------------
# Environment override of the assumed floor
# ---------------------------------------------------------------------------

class TestAssumedEnvOverride:
    def test_override_applies_to_unknown_models(self, monkeypatch):
        monkeypatch.setenv(CONTEXT_WINDOW_ASSUMED_ENV, "64000")
        assert cw.assumed_context_window() == 64_000
        assert resolve_context_window("mystery-model-v1") == (64_000, SOURCE_ASSUMED)

    def test_override_does_not_touch_known_models(self, monkeypatch):
        monkeypatch.setenv(CONTEXT_WINDOW_ASSUMED_ENV, "64000")
        assert resolve_context_window("gpt-4o") == (128_000, SOURCE_TABLE)

    @pytest.mark.parametrize("raw", ["not-a-number", "64000.5", "0", "-5", ""])
    def test_garbage_override_is_ignored(self, monkeypatch, raw):
        """A typo in an environment variable must never take the agent down."""
        monkeypatch.setenv(CONTEXT_WINDOW_ASSUMED_ENV, raw)
        assert cw.assumed_context_window() == CONTEXT_WINDOW_ASSUMED


# ---------------------------------------------------------------------------
# The two old callers now delegate and expose WHERE the number came from
# ---------------------------------------------------------------------------

class TestWorkerThreadDelegates:
    def test_unknown_model_is_assumed_not_128k(self, tmp_path):
        worker = make_worker(tmp_path, "mystery-model-v1")
        assert worker.max_context_tokens == CONTEXT_WINDOW_ASSUMED
        assert worker.max_context_tokens != 128_000
        assert worker.context_window_source == SOURCE_ASSUMED

    def test_known_model_is_labelled_table(self, tmp_path):
        worker = make_worker(tmp_path, "gpt-4o")
        assert worker.max_context_tokens == 128_000
        assert worker.context_window_source == SOURCE_TABLE

    def test_worker_agrees_with_the_resolver(self, tmp_path):
        for model in ("gpt-4", "gpt-4o", "mystery-model-v1"):
            worker = make_worker(tmp_path, model)
            assert (worker.max_context_tokens, worker.context_window_source) == (
                resolve_context_window(model)
            )


class TestTokenCounterDelegates:
    def _counter(self, model: str) -> TokenCounter:
        return TokenCounter(types.SimpleNamespace(model=model))

    def test_unknown_model_is_assumed_not_128k(self):
        assert self._counter("mystery-model-v1").get_model_context_window() == (
            CONTEXT_WINDOW_ASSUMED
        )

    def test_agrees_with_the_resolver(self):
        for model in ("gpt-4", "gpt-4o", "mystery-model-v1"):
            assert self._counter(model).get_model_context_window() == (
                resolve_context_window(model)[0]
            )


# ---------------------------------------------------------------------------
# Source scans: the fabrication is gone, not merely overridden
# ---------------------------------------------------------------------------

class TestNoFabricatedFallbacks:
    @pytest.mark.parametrize(
        "relative",
        ["tools/workspace/worker_thread.py", "agent/core/token_counter.py"],
    )
    def test_no_hardcoded_128k_window_in_the_old_callers(self, relative):
        """Scanned as code (AST), not as text: the docstrings explain the removal."""
        tree = ast.parse((REPO_ROOT / relative).read_text())
        literals = {
            node.value for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, int)
        }
        assert 128_000 not in literals

    def test_no_provider_falls_back_to_another_models_price(self):
        """``PRICING.get(model, <some other model>)`` is a made-up price."""
        for path in sorted((REPO_ROOT / "llm_providers").glob("*.py")):
            text = path.read_text()
            if "PRICING" not in text:
                continue
            assert "PRICING.get(model," not in text, path.name
            assert "PRICING.get(model, " not in text, path.name


# ---------------------------------------------------------------------------
# Cost reporting for an unpriced model: 0.0, announced once
# ---------------------------------------------------------------------------

class TestUnpricedModelCostIsZero:
    @staticmethod
    def _response():
        return types.SimpleNamespace(
            usage={"prompt_tokens": 1000, "completion_tokens": 1000}
        )

    @staticmethod
    def _provider(cls, model):
        provider = cls.__new__(cls)
        provider.config = types.SimpleNamespace(model=model)
        return provider

    @pytest.mark.parametrize(
        ("module_path", "class_name"),
        [
            ("llm_providers.openai_compatible", "OpenAICompatibleProvider"),
            ("llm_providers.anthropic_provider", "AnthropicProvider"),
        ],
    )
    def test_cost_is_zero_and_warned_once(self, module_path, class_name, caplog):
        import importlib

        module = importlib.import_module(module_path)
        module._warned_unpriced_models.clear()
        provider = self._provider(getattr(module, class_name), "mystery-model-v1")

        try:
            with caplog.at_level("WARNING", logger=module_path):
                assert provider._calculate_cost(self._response()) == 0.0
                assert provider._calculate_cost(self._response()) == 0.0
            announced = [
                r for r in caplog.records
                if r.levelno == 30 and "no pricing entry" in r.getMessage()
            ]
            assert len(announced) == 1
            assert "mystery-model-v1" in announced[0].getMessage()
        finally:
            module._warned_unpriced_models.clear()

    def test_priced_model_still_prices(self):
        import llm_providers.openai_compatible as oc

        provider = self._provider(oc.OpenAICompatibleProvider, "gpt-4o")
        assert provider._calculate_cost(self._response()) == 0.0  # gpt-4o is unpriced here too
        provider = self._provider(oc.OpenAICompatibleProvider, "gpt-4")
        assert provider._calculate_cost(self._response()) > 0.0
        oc._warned_unpriced_models.clear()


# ---------------------------------------------------------------------------
# Thresholds are DERIVED from the window, and are never None
# ---------------------------------------------------------------------------

class TestDerivedThresholds:
    @pytest.mark.parametrize(
        ("model", "expected_window"),
        [
            ("gpt-4o", 128_000),
            ("gpt-4", 8_192),
            ("claude-3-opus-20240229", 200_000),
            ("mystery-model-v1", CONTEXT_WINDOW_ASSUMED),
        ],
    )
    def test_thresholds_follow_the_window(self, model, expected_window):
        cfg = AgentConfig(api_key="test-key", enable_logging=False, model=model)
        assert cfg.token_monitor_warning_threshold == int(expected_window * WARNING_RATIO)
        assert cfg.token_monitor_critical_threshold == int(expected_window * CRITICAL_RATIO)
        assert thresholds_for(expected_window) == (
            cfg.token_monitor_warning_threshold,
            cfg.token_monitor_critical_threshold,
        )

    def test_derived_thresholds_are_ints_and_ordered(self):
        """The token-state ladder in agent/core/state.py compares these directly."""
        for model in ("gpt-4", "gpt-4o", "claude-3-opus-20240229", "mystery-model-v1"):
            cfg = AgentConfig(api_key="test-key", enable_logging=False, model=model)
            warning = cfg.token_monitor_warning_threshold
            critical = cfg.token_monitor_critical_threshold
            assert isinstance(warning, int) and isinstance(critical, int)
            assert 0 < warning < critical

    def test_no_model_at_all_still_yields_ints(self):
        cfg = AgentConfig(api_key="test-key", enable_logging=False, model="")
        assert isinstance(cfg.token_monitor_warning_threshold, int)
        assert isinstance(cfg.token_monitor_critical_threshold, int)

    def test_explicit_thresholds_win(self):
        cfg = AgentConfig(
            api_key="test-key",
            enable_logging=False,
            model="gpt-4o",
            token_monitor_warning_threshold=1_000,
            token_monitor_critical_threshold=2_000,
        )
        assert cfg.token_monitor_warning_threshold == 1_000
        assert cfg.token_monitor_critical_threshold == 2_000

    def test_explicit_warning_alone_leaves_critical_derived(self):
        cfg = AgentConfig(
            api_key="test-key",
            enable_logging=False,
            model="gpt-4o",
            token_monitor_warning_threshold=1_000,
        )
        assert cfg.token_monitor_warning_threshold == 1_000
        assert cfg.token_monitor_critical_threshold == int(128_000 * CRITICAL_RATIO)

    def test_model_override_drives_the_derivation(self):
        cfg = AgentConfig(
            api_key="test-key",
            enable_logging=False,
            model="gpt-4",
            model_override="gpt-4o",
        )
        assert cfg.token_monitor_warning_threshold == int(128_000 * WARNING_RATIO)
        assert cfg.token_monitor_critical_threshold == int(128_000 * CRITICAL_RATIO)
