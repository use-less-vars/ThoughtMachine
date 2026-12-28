"""P1 step B — the runtime tool list is WIRED to the gate-derived offered set.

Step A made ``AgentConfig.get_filtered_tool_classes`` accept a ``gate_names``
BASE (see ``tests/test_gate_derived_offered_toolset.py``).  Step B wires it at
every call site that builds a runtime tool list, so the list an Agent or a
Worker hands to its ToolExecutor is the gate's offered set narrowed by
``enabled_tools`` / the capability registry — never a tool the security gate
would refuse.

What this file locks down:

S1. Every ``get_filtered_tool_classes(`` call in the runtime sources passes
    ``gate_names=`` — a NEW un-wired call site fails the sweep, and the known
    four are enumerated so one cannot quietly disappear.
S2. The agent's derivation returns EXACTLY ``allowed_tool_names(effective)``
    and asks the gate for the profile in DISK-AUTHORITATIVE mode (the same ids
    a tool call passes), so the two can never disagree.
S3. That derivation FAILS CLOSED: a gate that raises, or an offered-set probe
    that raises, yields an EMPTY set — never the unfiltered list.
S4. Sweep over a matrix of session profiles: the list the call sites build
    equals the gate's offered set, exactly.
S5. The effective profile has ONE derivation in the agent module — the
    credential seam and the offered set read the same map.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# HOSTILE import order on purpose: ``tools`` FIRST, then ``agent.config.models``.
# The tools package imports ``agent.config.models`` while it is still
# initialising, so this is the order that used to leave models holding an EMPTY
# by-value snapshot of ``SIMPLIFIED_TOOL_CLASSES`` (``AgentConfig().enabled_tools
# == []``, every runtime tool list empty).  The ``enabled_tools`` default is now
# a lazy factory (``agent.config.models._default_enabled_tools`` reads the live
# registry at CALL time), so this order and the opposite one agree -- this file
# proves it instead of dodging it.
from tools import SIMPLIFIED_TOOL_CLASSES  # noqa: E402
from agent.config.models import AgentConfig  # noqa: E402
import agent.core.agent as agent_mod  # noqa: E402
import security.security_gate as gate_mod  # noqa: E402
from security.security_gate import allowed_tool_names, get_effective_permissions  # noqa: E402
from thoughtmachine.security import SessionPermissions  # noqa: E402
from thoughtmachine.workspace_capabilities import WorkspaceCapabilities  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent

# The call sites that build a runtime tool list.  Pinned so the sweep notices a
# NEW one (un-wired) as well as a vanished one.
KNOWN_CALL_SITES = {
    "agent/core/agent.py": 3,               # __init__, hot swap, control-plane restart
    "tools/workspace/worker_thread.py": 1,  # WorkerThread._build_agent_config mirror
}

_SKIP_DIRS = {
    "tests", ".git", ".worktrees", ".venv", "venv", "node_modules",
    "__pycache__", "build", "dist", ".tox", ".pytest_cache", ".mypy_cache",
}


def _runtime_python_files():
    """Every non-test Python source in the repo (the runtime surface)."""
    for top in sorted(REPO_ROOT.iterdir()):
        if top.is_dir():
            if top.name in _SKIP_DIRS or top.name.startswith("."):
                continue
            candidates = sorted(top.rglob("*.py"))
        elif top.suffix == ".py":
            candidates = [top]
        else:
            continue
        for path in candidates:
            if any(part in _SKIP_DIRS for part in path.relative_to(REPO_ROOT).parts[:-1]):
                continue
            yield path


def _call_sites():
    """``{relpath: [(lineno, {keyword names})]}`` per get_filtered_tool_classes call."""
    sites = {}
    for path in _runtime_python_files():
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError, OSError):
            continue
        found = []
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get_filtered_tool_classes"
            ):
                found.append((node.lineno, {kw.arg for kw in node.keywords}))
        if found:
            sites[str(path.relative_to(REPO_ROOT))] = found
    return sites


def _cfg(**kwargs):
    kwargs.setdefault("mode", "custom")
    return AgentConfig(**kwargs)


def _profile(**session):
    """The REAL effective dict for a session profile (default workspace caps)."""
    return get_effective_permissions(SessionPermissions(**session), WorkspaceCapabilities())


def _spy_gate(monkeypatch, effective):
    """Make the gate resolve to *effective* and record the ids it was asked with."""
    seen = {}

    def _fake_get_effective(session, workspace, workspace_permissions=None, *,
                            session_id=None, workspace_id=None):
        seen["session_id"] = session_id
        seen["workspace_id"] = workspace_id
        return effective

    monkeypatch.setattr(gate_mod, "get_effective_permissions", _fake_get_effective)
    monkeypatch.setattr(
        gate_mod, "get_workspace_capabilities", lambda ws: WorkspaceCapabilities()
    )
    return seen


def _surviving_names(cfg):
    """Tool names that survive the rag/kb flags (the non-gate filters)."""
    return {
        cls.tool_name()
        for cls in SIMPLIFIED_TOOL_CLASSES
        if not (cls.__name__ == "SearchCodebaseTool" and not cfg.rag_enabled)
        and not (cls.__name__ == "KnowledgeBaseTool" and not cfg.kb_enabled)
    }


# ---------------------------------------------------------------------------
# S1. Every runtime call site is wired to the gate
# ---------------------------------------------------------------------------


def test_every_runtime_call_site_passes_gate_names():
    sites = _call_sites()

    assert set(sites) == set(KNOWN_CALL_SITES), (
        "the set of get_filtered_tool_classes call sites changed: "
        f"{sorted(sites)} -- wire any new site to ``gate_names=``"
    )
    for relpath, expected_count in KNOWN_CALL_SITES.items():
        assert len(sites[relpath]) == expected_count, (
            f"{relpath}: expected {expected_count} call site(s), found {sites[relpath]}"
        )

    unwired = [
        f"{relpath}:{lineno}"
        for relpath, found in sites.items()
        for lineno, keywords in found
        if "gate_names" not in keywords
    ]
    assert unwired == [], f"call site(s) NOT wired to the gate-derived set: {unwired}"


# ---------------------------------------------------------------------------
# S2. The agent derivation IS the gate's answer
# ---------------------------------------------------------------------------


def test_agent_derivation_is_exactly_the_gate_offered_set(monkeypatch):
    effective = _profile(filesystem="write", git="read")
    _spy_gate(monkeypatch, effective)

    names = agent_mod._gate_offered_tool_names(_cfg(), "sess-1", "ws-1")

    assert names == allowed_tool_names(effective, SIMPLIFIED_TOOL_CLASSES)
    assert "FileEditor" in names, "a filesystem:write grant must offer the editor"


def test_agent_derivation_asks_the_gate_in_disk_authoritative_mode(monkeypatch):
    effective = _profile(filesystem="write")
    seen = _spy_gate(monkeypatch, effective)

    agent_mod._gate_offered_tool_names(_cfg(), "sess-1", "ws-1")

    assert seen == {"session_id": "sess-1", "workspace_id": "ws-1"}


def test_deny_all_profile_offers_nothing(monkeypatch):
    deny_all = _profile(
        container=False, network="banned", filesystem="banned", git="banned",
        mcp="banned", host_bash="banned", ci="banned", credential="banned",
        visual="banned",
    )
    _spy_gate(monkeypatch, deny_all)

    names = agent_mod._gate_offered_tool_names(_cfg(), "sess-1", "ws-1")

    # Nothing that REQUIRES a category survives a deny-all profile; the
    # category-free tools (Respond, Thought, ...) stay offered.
    assert names == allowed_tool_names(deny_all, SIMPLIFIED_TOOL_CLASSES)
    assert not names & {
        "FileEditor", "GlobTool", "git_read", "git_write", "ci_read",
        "host_bash", "DockerCodeRunner", "ContainerStartTool", "VisualTool",
    }, f"category-gated tool(s) survived a deny-all profile: {sorted(names)}"
    assert "Respond" in names, "a category-free tool must stay offered"


# ---------------------------------------------------------------------------
# S3. Fail closed: no answer from the gate means NO offered tool
# ---------------------------------------------------------------------------


def test_gate_that_raises_offers_nothing(monkeypatch):
    def _boom(*args, **kwargs):
        raise RuntimeError("vault permission store unreadable")

    monkeypatch.setattr(gate_mod, "get_effective_permissions", _boom)
    monkeypatch.setattr(
        gate_mod, "get_workspace_capabilities", lambda ws: WorkspaceCapabilities()
    )

    assert agent_mod._gate_effective_permissions(
        _cfg(), "sess-1", "ws-1", "the offered tool set"
    ) is None
    assert agent_mod._gate_offered_tool_names(_cfg(), "sess-1", "ws-1") == frozenset()


def test_offered_probe_that_raises_offers_nothing(monkeypatch):
    _spy_gate(monkeypatch, _profile(filesystem="write"))

    def _boom(effective, tool_classes):
        raise RuntimeError("probe exploded")

    monkeypatch.setattr(gate_mod, "allowed_tool_names", _boom)

    assert agent_mod._gate_offered_tool_names(_cfg(), "sess-1", "ws-1") == frozenset()


# ---------------------------------------------------------------------------
# S4. Sweep: offered == gate allowed, for a matrix of session profiles
# ---------------------------------------------------------------------------

_PROFILES = [
    {},                                              # safe defaults (read-only)
    dict(filesystem="write"),
    dict(filesystem="write", git="write"),
    dict(filesystem="write", git="write_on_feature_branch"),
    dict(filesystem="read", git="read", ci="read"),
    dict(container=True, network="write", filesystem="write", git="write",
         mcp="full", host_bash="allow", ci="read", credential="use",
         visual="view"),
    dict(container=False, network="banned", filesystem="banned", git="banned",
         mcp="banned", host_bash="banned", ci="banned", credential="banned",
         visual="banned"),
]


@pytest.mark.parametrize("session", _PROFILES, ids=lambda s: ",".join(sorted(s)) or "defaults")
def test_runtime_list_equals_the_gate_allowed_set(session):
    effective = _profile(**session)
    gate_offered = allowed_tool_names(effective, SIMPLIFIED_TOOL_CLASSES)
    cfg = _cfg()

    # The call sites build the list with exactly this call shape.
    offered = cfg.get_filtered_tool_classes(gate_names=gate_offered)

    got = {cls.tool_name() for cls in offered}
    assert got == (set(gate_offered) & _surviving_names(cfg))
    assert got <= set(gate_offered), "a tool the gate refuses was handed out"


def test_a_wide_enabled_tools_list_cannot_reach_past_the_gate():
    effective = _profile()  # default profile: filesystem read-only
    gate_offered = allowed_tool_names(effective, SIMPLIFIED_TOOL_CLASSES)
    cfg = _cfg(enabled_tools=[cls.tool_name() for cls in SIMPLIFIED_TOOL_CLASSES])

    offered = cfg.get_filtered_tool_classes(gate_names=gate_offered)

    got = {cls.tool_name() for cls in offered}
    assert "FileEditor" not in got, "filesystem:write is denied, the editor must be out"
    assert got == (set(gate_offered) & _surviving_names(cfg))


# ---------------------------------------------------------------------------
# S5. ONE derivation of the effective profile in the agent module
# ---------------------------------------------------------------------------


def test_effective_profile_is_derived_once_in_the_agent_module():
    tree = ast.parse((REPO_ROOT / "agent/core/agent.py").read_text(encoding="utf-8"))
    holders = set()
    for fn in (
        node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ):
        for node in ast.walk(fn):
            if isinstance(node, ast.Call):
                name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
                if name == "get_effective_permissions":
                    holders.add(fn.name)

    assert holders == {"_gate_effective_permissions"}, (
        "the effective profile must have ONE derivation in agent.py so the "
        f"credential seam and the offered set cannot disagree: {sorted(holders)}"
    )
