"""Integration tests: Tool preset defaults per session mode.

The mode supplies DEFAULTS at construction time and enforces nothing: a field
the caller SUPPLIED (``enabled_tools`` / ``system_prompt``) is kept verbatim,
and nothing is locked afterwards either.  Verifies that:
1. A bare construction still gets the mode's default preset / prompt
   (agent / engineer), and engineer mode excludes direct-editing tools.
2. A supplied preset / prompt survives both the SessionConfig and the
   AgentConfig mode validator, including across ``to_agent_config()``.
3. ``update_tools`` / ``update_prompt`` take effect in agent AND engineer mode.
4. Custom mode allows full tool mutation that persists through round-trip.
"""

import json
from pathlib import Path

import pytest

from agent.config.session_config import SessionConfig
from session.tool_presets import ENGINEER_TOOLS, AGENT_TOOLS, CUSTOM_TOOLS, PRESETS


class TestPresetEnforcement:
    """Mode-default behaviour of SessionConfig (defaults, not locks)."""

    @pytest.fixture
    def output_dir(self, tmp_path: Path) -> Path:
        d = tmp_path / "presets"
        d.mkdir(parents=True, exist_ok=True)
        return d

    # ── Agent mode ───────────────────────────────────────────────────────

    def test_agent_update_tools_takes_effect(self) -> None:
        """update_tools() replaces the tool list in agent mode."""
        config = SessionConfig(mode="agent")
        # The agent preset is only the DEFAULT applied at construction
        assert set(config.enabled_tools) == set(AGENT_TOOLS)

        config.update_tools(["Worker"])
        assert config.enabled_tools == ["Worker"]

    def test_agent_update_prompt_takes_effect(self) -> None:
        """update_prompt() replaces the prompt in agent mode."""
        config = SessionConfig(mode="agent")
        assert config.system_prompt is not None

        config.update_prompt("This should be applied")
        assert config.system_prompt == "This should be applied"

    # ── Engineer mode ────────────────────────────────────────────────────

    def test_engineer_excludes_file_editor(self) -> None:
        """Engineer mode does NOT include direct file-editing tools."""
        config = SessionConfig(mode="engineer")
        assert "FileEditor" not in config.enabled_tools
        assert set(config.enabled_tools) == set(ENGINEER_TOOLS)

    def test_engineer_includes_worker(self) -> None:
        """Engineer mode includes the Worker tool for orchestration."""
        config = SessionConfig(mode="engineer")
        assert "Worker" in config.enabled_tools

    def test_engineer_update_tools_takes_effect(self) -> None:
        """update_tools() replaces the tool list in engineer mode."""
        config = SessionConfig(mode="engineer")

        config.update_tools(["Respond"])
        assert config.enabled_tools == ["Respond"]

    # ── Custom mode ──────────────────────────────────────────────────────

    def test_custom_add_tool_persists(self, output_dir: Path) -> None:
        """Custom mode: adding a tool persists through round-trip."""
        config = SessionConfig(
            mode="custom",
            enabled_tools=["Respond", "CheckSystem"],
        )

        # Add a tool manually
        config.enabled_tools.append("Worker")

        # Serialize and reload
        data = config.model_dump(exclude={"api_key"})
        (output_dir / "custom_add.json").write_text(json.dumps(data))
        loaded = json.loads((output_dir / "custom_add.json").read_text())
        restored = SessionConfig(**loaded)

        assert "Worker" in restored.enabled_tools

    def test_custom_remove_tool_persists(self, output_dir: Path) -> None:
        """Custom mode: removing a tool persists through round-trip."""
        config = SessionConfig(
            mode="custom",
            enabled_tools=["Respond", "CheckSystem", "git_read"],
        )

        # Remove a tool manually
        config.enabled_tools.remove("CheckSystem")

        data = config.model_dump(exclude={"api_key"})
        (output_dir / "custom_remove.json").write_text(json.dumps(data))
        loaded = json.loads((output_dir / "custom_remove.json").read_text())
        restored = SessionConfig(**loaded)

        assert "CheckSystem" not in restored.enabled_tools
        assert "Respond" in restored.enabled_tools
        assert "git_read" in restored.enabled_tools

    def test_custom_update_tools_works(self) -> None:
        """update_tools() replaces the tool list in custom mode."""
        config = SessionConfig(
            mode="custom",
            enabled_tools=["Respond"],
        )

        new_tools = ["Worker", "CheckSystem", "git_read"]
        config.update_tools(new_tools)
        assert config.enabled_tools == new_tools

    def test_custom_update_prompt_works(self) -> None:
        """update_prompt() replaces the prompt in custom mode."""
        config = SessionConfig(
            mode="custom",
            system_prompt="Original prompt",
        )

        config.update_prompt("New custom prompt")
        assert config.system_prompt == "New custom prompt"

    # ── Mode constructor defaults ──────────────────────────────────────

    def test_supplied_tools_survive_in_non_custom_mode(self) -> None:
        """A supplied enabled_tools is KEPT: the mode preset is a DEFAULT, not a lock."""
        config = SessionConfig(
            mode="engineer",
            enabled_tools=["Respond"],  # supplied → kept verbatim
        )
        assert config.enabled_tools == ["Respond"]

    def test_unset_tools_take_the_mode_preset(self) -> None:
        """A field the caller left UNSET still takes the mode's preset."""
        config = SessionConfig(mode="engineer", system_prompt="x")
        assert set(config.enabled_tools) == set(ENGINEER_TOOLS)
        assert len(config.enabled_tools) == len(ENGINEER_TOOLS)

    def test_supplied_prompt_survives_in_non_custom_mode(self) -> None:
        """A supplied system_prompt is KEPT: the mode resource is a DEFAULT, not a lock."""
        config = SessionConfig(
            mode="engineer",
            system_prompt="MY OWN PROMPT",
        )
        assert config.system_prompt == "MY OWN PROMPT"

    def test_unset_prompt_takes_the_mode_resource(self) -> None:
        """An unset system_prompt still takes the mode's prompt resource."""
        config = SessionConfig(mode="engineer", enabled_tools=["Respond"])
        assert config.system_prompt is not None
        assert "AI software engineer" in config.system_prompt

    def test_supplied_prompt_and_tools_survive_conversion_to_agent_config(self) -> None:
        """End to end: an explicit prompt + tool list reach AgentConfig unchanged.

        ``to_agent_config()`` passes ``system_prompt`` and ``enabled_tools``
        EXPLICITLY, so both the SessionConfig and AgentConfig mode validators
        must treat the mode's prompt resource / tool preset as a default only.
        """
        session = SessionConfig(
            mode="engineer",
            system_prompt="MY OWN PROMPT",
            enabled_tools=["Respond"],
        )

        agent_config = session.to_agent_config()

        assert agent_config.system_prompt == "MY OWN PROMPT"
        assert agent_config.enabled_tools == ["Respond"]

    def test_unset_agent_config_still_takes_the_mode_defaults(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A bare AgentConfig (nothing supplied) still gets the mode's defaults."""
        from agent.config.models import AgentConfig

        # Neutralize ~/.thoughtmachine/custom_system_prompt.txt on any machine.
        monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))

        resources = Path(__file__).resolve().parents[2] / "resources"
        expected = {
            "agent": (
                (resources / "default_system_prompt.txt").read_text(encoding="utf-8"),
                AGENT_TOOLS,
            ),
            "engineer": (
                (resources / "engineer_system_prompt.txt").read_text(encoding="utf-8"),
                ENGINEER_TOOLS,
            ),
        }
        for mode, (prompt, tools) in expected.items():
            agent_config = AgentConfig(mode=mode)
            assert agent_config.system_prompt == prompt
            assert agent_config.enabled_tools == list(tools)
