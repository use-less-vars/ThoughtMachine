"""test_withheld_tool_refusal.py -- refusal text for a WITHHELD tool call.

The offered tool set IS the gate-allowed set, so a tool the session's
permissions withhold is not in ``executor.tool_classes`` and its call lands
in the not-found branch of ``execute_tool_calls``.  That branch used to
answer ``Unknown tool: X`` -- blaming the wrong layer.  It now re-adjudicates
the call through the SAME gate path an offered call takes
(``_gate_verdict_for_call``) and returns the gate's own wording, so an
offered call and a withheld call cannot disagree about the reason.

``Unknown tool: X`` is kept ONLY for a name that matches no registered tool
class at all.
"""

from __future__ import annotations

from typing import Any, ClassVar, Dict, List

import pytest

from agent.core.tool_executor import ToolExecutor
from tools.base import ToolBase


# ---------------------------------------------------------------------------
# Probe tools
# ---------------------------------------------------------------------------

class WriteProbeTool(ToolBase):
    """Requires filesystem:write -- withheld under the deny-all floor."""

    name: ClassVar[str] = "WriteProbe"
    required_categories: ClassVar[List[str]] = ["filesystem:write"]

    def execute(self) -> str:
        return "WRITE PROBE RAN"


class FreeProbeTool(ToolBase):
    """Requires nothing -- the gate allows it, the allowlist withholds it."""

    name: ClassVar[str] = "FreeProbe"
    required_categories: ClassVar[List[str]] = []

    def execute(self) -> str:
        return "FREE PROBE RAN"


# ---------------------------------------------------------------------------
# Minimal stubs
# ---------------------------------------------------------------------------

class _ProbeConfig:
    workspace_path = None
    tool_output_token_limit = None
    session_permissions = None


class _ProbeState:
    security_config = None
    restrictions_active = False
    restriction_reason = None

    def is_tool_allowed(self, tool_name: str) -> bool:
        return True


def _executor(tool_classes) -> ToolExecutor:
    return ToolExecutor(
        tool_classes=tool_classes,
        config=_ProbeConfig(),
        state=_ProbeState(),
        logger=None,
        security_available=False,
        agent=None,
    )


def _call(executor: ToolExecutor, tool_name: str) -> str:
    executed, _final, _respond, _summary, _keep = executor.execute_tool_calls(
        [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": tool_name, "arguments": "{}"},
            }
        ],
        add_to_conversation_func=lambda m: None,
        agent_id=0,
        session_id="",
        workspace_id="",
    )
    return executed[0]["result"]


@pytest.fixture()
def probe_registry(monkeypatch):
    """Make the two probe tools visible to the withheld-call resolver."""

    import tools as tools_module

    monkeypatch.setattr(
        tools_module,
        "simplified_tool_classes",
        lambda: [WriteProbeTool, FreeProbeTool],
    )
    return [WriteProbeTool, FreeProbeTool]


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

EXPECTED_WRITE_DENIAL = (
    "Permission denied: Tool requires filesystem:write, "
    "filesystem:write is denied by the session entry policy."
)


def test_withheld_category_gated_tool_reports_gate_refusal(probe_registry):
    """A withheld category-gated tool returns the gate's own refusal."""

    executor = _executor([])  # offered set is EMPTY -> call is not found
    result = _call(executor, "WriteProbe")

    assert result == EXPECTED_WRITE_DENIAL
    assert "Unknown tool" not in result


def test_offered_and_withheld_wording_agree(probe_registry):
    """The offered and withheld paths must produce the SAME refusal text."""

    withheld = _call(_executor([]), "WriteProbe")
    offered = _call(_executor([WriteProbeTool]), "WriteProbe")

    assert withheld == offered == EXPECTED_WRITE_DENIAL


def test_withheld_ungated_tool_reports_allowlist(probe_registry):
    """The gate allows FreeProbe, so the allowlist is the reason it is out."""

    executor = _executor([])
    result = _call(executor, "FreeProbe")

    assert result == (
        "Permission denied: FreeProbe is not offered in this session: "
        "withheld by the session's enabled_tools allowlist."
    )


def test_unregistered_name_still_reports_unknown_tool(probe_registry):
    """A name no tool class answers to is still genuinely unknown."""

    executor = _executor([])
    result = _call(executor, "NoSuchToolAnywhere")

    assert result == "Unknown tool: NoSuchToolAnywhere"
