"""
tool_presets.py — Tool presets for agent/engineer modes.

Defines which tools are available per session mode.
These presets are applied as the DEFAULT tool list when a session is created
or restored.  They are defaults, not a lock: the tool list stays editable
afterwards in every mode.

This is the single source of truth for the canonical tool list (``_ALL_TOOLS``)
and the per-mode subsets.  ``agent/config/presets.py`` re-exports from here.
"""

from __future__ import annotations

from typing import Dict, List


# ═══════════════════════════════════════════════════════════════════════════
# ALL available tool names (canonical set)
# ═══════════════════════════════════════════════════════════════════════════
# These are the names used by SIMPLIFIED_TOOL_CLASSES in tools/__init__.py.

_ALL_TOOLS = [
    # Core communication
    "Respond",
    "CheckSystem",
    # File operations
    "FileEditor",
    "ReadFile",
    "ReadFileTool",
    "ApplyEdits",
    "CodeModifier",
    "RefactorTool",
    "FileMover",
    "FilePreviewTool",
    "FileSummaryTool",
    "DirectoryCreator",
    # Search & navigation
    "GlobTool",
    "DirectoryTreeTool",
    "FileSearchTool",
    "SearchCodebaseTool",
    # Git
    "git_read",
    "git_write",
    # CI (read-only GitHub Actions monitor; gated by the ci:read permission)
    "ci_read",
    # Host execution (gated by the host_bash permission grain)
    "host_bash",
    # Execution
    "DockerCodeRunner",
    "VisualTool",
    "ViewImageTool",
    "ContainerStartTool",
    "ContainerExecTool",
    "ContainerStopTool",
    "ContainerRestartTool",
    "ContainerRemoveTool",
    "ContainerStatusTool",
    "ContainerListTool",
    "ContainerBuildTool",
    "ContainerLogsTool",
    # Date/time
    "DateTimeTool",
    # Blocking wait (interruptible; P0 proof for per-session tool execution)
    "Sleep",
    # Session & agent utilities
    "SummarizeTool",
    "KnowledgeBaseTool",
    # Worker & advanced
    "Worker",
    "FieldViewer",
    "WorkingDocument",
]

# ── Tool Lists ────────────────────────────────────────────────────────────

# Agent mode — 30 tools focused on code editing, research, and user interaction
AGENT_TOOLS = [
    "ApplyEdits",
    "CheckSystem",
    "CodeModifier",
    "DateTimeTool",
    "DirectoryCreator",
    "DirectoryTreeTool",
    "DockerCodeRunner",
    "VisualTool",
    "ViewImageTool",
    "ContainerStartTool",
    "ContainerExecTool",
    "ContainerStopTool",
    "ContainerRestartTool",
    "ContainerRemoveTool",
    "ContainerStatusTool",
    "ContainerListTool",
    "ContainerBuildTool",
    "ContainerLogsTool",
    "FieldViewer",
    "FileEditor",
    "FileMover",
    "FilePreviewTool",
    "FileSearchTool",
    "FileSummaryTool",
    "git_read",
    "git_write",
    "GlobTool",
    "host_bash",
    "KnowledgeBaseTool",
    "ReadFileTool",
    "Respond",
    "SummarizeTool",
]

# Engineer mode — 8 tools focused on worker orchestration and agent introspection
ENGINEER_TOOLS = [
    "Worker",
    "CheckSystem",
    "Respond",
    "SummarizeTool",
    "KnowledgeBaseTool",
    "git_read",
    "git_write",
    "WorkingDocument",
]

# Custom mode — all 33 tools (unrestricted)
CUSTOM_TOOLS = list(_ALL_TOOLS)


# ── Lookup ──────────────────────────────────────────────────────────────────

PRESETS: Dict[str, List[str]] = {
    "agent": AGENT_TOOLS,
    "engineer": ENGINEER_TOOLS,
    "custom": CUSTOM_TOOLS,
}


def get_tools_for_mode(mode: str) -> List[str]:
    """Return the tool list for a given session mode."""
    return PRESETS.get(mode, AGENT_TOOLS)


def validate_mode_tools(mode: str, tools: List[str]) -> bool:
    """Check if a tool list matches the preset for a given mode."""
    expected = get_tools_for_mode(mode)
    return set(tools) == set(expected)
