"""
presets.py — Central tool presets for agent/engineer modes.

Defines which tools are available per session mode.
These presets are applied as the DEFAULT tool list when a session is created
or restored (both PyQt and WebUI paths).  They are defaults, not a lock: the
tool list stays editable afterwards in every mode.

A preset is an ALLOWLIST, never a GRANT.  The BASE of the runtime tool list is
the GATE-DERIVED offered set (``security_gate.allowed_tool_names`` for the
session's effective profile, wired in by
``AgentConfig.get_filtered_tool_classes(gate_names=...)``); a mode's preset can
only NARROW that base -- no mode, ``custom`` included, can hand out a tool the
security gate would refuse.

Single source of truth: ``session/tool_presets.py`` — this module re-exports
from there to avoid duplication.

Usage:
    from agent.config.presets import get_tools_for_mode
    tools = get_tools_for_mode("agent")       # → AGENT_TOOLS
    tools = get_tools_for_mode("engineer")    # → ENGINEER_TOOLS
    tools = get_tools_for_mode("custom")      # → CUSTOM_TOOLS (all tools)
"""

from __future__ import annotations

from typing import Dict, List
from session.tool_presets import ENGINEER_TOOLS, AGENT_TOOLS, _ALL_TOOLS


# ── Preset definitions ──────────────────────────────────────────────────────

# Agent mode and Engineer mode are imported from session/tool_presets.py
# (see import at top of file).

# Custom mode — every tool in the preset vocabulary.  UNRESTRICTED as a
# PRESET only: the gate-derived offered set is still the BASE of the runtime
# list, so "all tools" means "no preset narrowing", never "ignore the gate".
CUSTOM_TOOLS = list(_ALL_TOOLS)


# ── Lookup ──────────────────────────────────────────────────────────────────

PRESETS: Dict[str, List[str]] = {
    "agent": AGENT_TOOLS,
    "engineer": ENGINEER_TOOLS,
    "custom": CUSTOM_TOOLS,
}


def get_tools_for_mode(mode: str) -> List[str]:
    """Return the tool list for a given session mode.

    Falls back to AGENT_TOOLS if the mode is not recognised.

    The returned list is the mode's DEFAULT enabled-tools allowlist; it is
    applied to the gate-derived offered set as a NARROWING filter, so a mode
    can only withdraw tools from it, never grant a tool the gate refuses.
    """
    return PRESETS.get(mode, AGENT_TOOLS)
