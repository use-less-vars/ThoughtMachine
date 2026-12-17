# tests/test_mcp_session_teardown.py
"""Pins for the O3 lifetime rule: a session's stdio MCP children die with the
session and its manager entry is evicted.

Before this stage NOTHING called ``MCPServerManager.stop_all()`` and
``mcp_manager._managers`` entries were never removed: a session's stdio child
outlived the session that spawned it, and a later session reusing the same
``(workspace_id, session_id)`` got the DEAD manager and the DEAD child.

What is pinned here:

1. ``release_session(workspace_id, session_id)`` kills the handle of that
   session's stdio child and removes the ``(workspace_id, session_id)`` entry
   from ``mcp_manager._managers``.
2. A later session with the SAME ids gets a FRESH manager (a different object)
   and a FRESH child (a second ``host_run_async`` call).
3. ``release_session`` on an unknown identity returns False and raises nothing.
4. The real end-of-session hook -- ``WebAgentBridge.close_session`` (the
   session-close sequence driven by the server's ``close_session`` command) --
   performs that teardown for the session it closes.

Nothing here spawns a real process, opens a socket or touches the network: the
in-process fake host port from ``tests.test_mcp_identity_wiring`` is reused.
"""

from __future__ import annotations

import pytest

import tools as tools_pkg
from tools import mcp_manager
from tools.mcp_manager import release_session

from tests.test_mcp_identity_wiring import (  # noqa: F401 - fixtures used by name
    _SESSION_A,
    _SESSION_B,
    _TOOL_CLASS_NAME,
    _make_agent,
    _wait_for,
    _wait_started,
    clean_mcp_state,
    fake_port,
    mcp_config,
)


def _wait_fresh_started(workspace_id, session_id, not_this_one):
    """The new, started manager for this identity (never *not_this_one*)."""
    def _ready():
        current = mcp_manager._managers.get((workspace_id, session_id))
        return (current is not None and current is not not_this_one
                and current._started)

    assert _wait_for(_ready), (
        f"no fresh manager for {(workspace_id, session_id)} after the session ended"
    )
    return mcp_manager._managers[(workspace_id, session_id)]


# ---------------------------------------------------------------------------
# (a) release_session kills the child and evicts the manager entry
# ---------------------------------------------------------------------------

def test_release_session_kills_the_child_and_evicts_the_manager(mcp_config, fake_port):
    workspace_id, session_id = _SESSION_A
    _make_agent(workspace_id, session_id)

    assert _wait_for(lambda: tools_pkg.get_tool_class(_TOOL_CLASS_NAME) is not None)
    _wait_started(workspace_id, session_id)

    handles = fake_port.handles_for(workspace_id, session_id)
    assert len(handles) == 1, "precondition: one stdio child for the session"
    handle = handles[0]
    assert handle.killed is False

    assert release_session(workspace_id, session_id) is True

    assert handle.killed is True, "the session's stdio child outlived its session"
    assert (workspace_id, session_id) not in mcp_manager._managers, (
        "the manager entry for the ended session was not evicted"
    )
    # The global tool class stays: it carries no session authority.
    assert tools_pkg.get_tool_class(_TOOL_CLASS_NAME) is not None

    # A second release of the same identity is a no-op.
    assert release_session(workspace_id, session_id) is False


def test_release_session_leaves_another_sessions_child_alone(mcp_config, fake_port):
    _make_agent(*_SESSION_A)
    _make_agent(*_SESSION_B)
    assert _wait_for(lambda: tools_pkg.get_tool_class(_TOOL_CLASS_NAME) is not None)
    _wait_started(*_SESSION_A)
    _wait_started(*_SESSION_B)
    handle_a = fake_port.handles_for(*_SESSION_A)[0]
    handle_b = fake_port.handles_for(*_SESSION_B)[0]

    assert release_session(*_SESSION_A) is True

    assert handle_a.killed is True
    assert handle_b.killed is False
    assert _SESSION_A not in mcp_manager._managers
    assert _SESSION_B in mcp_manager._managers


# ---------------------------------------------------------------------------
# (b) a new session with the SAME ids gets a fresh manager and a fresh child
# ---------------------------------------------------------------------------

def test_new_session_with_same_ids_gets_fresh_manager_and_fresh_child(
    mcp_config, fake_port
):
    workspace_id, session_id = _SESSION_A
    _make_agent(workspace_id, session_id)
    assert _wait_for(lambda: tools_pkg.get_tool_class(_TOOL_CLASS_NAME) is not None)
    first_manager = _wait_started(workspace_id, session_id)
    first_handle = fake_port.handles_for(workspace_id, session_id)[0]

    assert release_session(workspace_id, session_id) is True
    assert first_handle.killed is True

    # A brand new session, same (workspace_id, session_id).
    _make_agent(workspace_id, session_id)

    second_manager = _wait_fresh_started(workspace_id, session_id, first_manager)

    assert second_manager is not first_manager
    handles = fake_port.handles_for(workspace_id, session_id)
    assert len(handles) == 2, "the new session reused the dead child instead of spawning one"
    assert handles[1] is not first_handle
    assert handles[1].killed is False
    assert first_handle.killed is True


# ---------------------------------------------------------------------------
# (c) unknown identity: False, no raise
# ---------------------------------------------------------------------------

def test_release_session_on_unknown_identity_is_false_and_raises_nothing():
    assert release_session("ws-unknown", "sess-unknown") is False
    assert release_session("ws-unknown", "sess-unknown") is False  # idempotent
    assert release_session(None, None) is False
    assert release_session("", "") is False
    assert release_session("ws-unknown", None) is False
    assert release_session(None, "sess-unknown") is False
    assert mcp_manager._managers == {}


# ---------------------------------------------------------------------------
# (d) end to end through the real end-of-session hook
# ---------------------------------------------------------------------------

def test_bridge_close_session_releases_that_sessions_mcp_children(
    mcp_config, fake_port, tmp_path, monkeypatch
):
    """The session-close sequence is the end-of-session hook.

    ``WebAgentBridge.close_session`` (driven by the server's ``close_session``
    command) is what ends a session, and it must take that session's stdio
    children with it.
    """
    from session.store import FileSystemSessionStore
    from web_ui.backend import bridge as bridge_mod

    workspace_id, session_id = _SESSION_A
    _make_agent(workspace_id, session_id)
    assert _wait_for(lambda: tools_pkg.get_tool_class(_TOOL_CLASS_NAME) is not None)
    _wait_started(workspace_id, session_id)
    handle = fake_port.handles_for(workspace_id, session_id)[0]
    assert handle.killed is False

    store = FileSystemSessionStore(
        sessions_dir=str(tmp_path / "close" / "sessions"),
        state_dir=str(tmp_path / "close" / "state"),
    )
    bridge = bridge_mod.WebAgentBridge(
        event_callback=lambda event: None, session_store=store
    )
    # start() is not driven here, so bind the identity by hand.
    bridge._session_id = session_id
    bridge._workspace_id = workspace_id
    monkeypatch.setattr(bridge_mod, "shutdown_workers", None, raising=False)

    bridge.close_session(session_id)

    assert handle.killed is True, (
        "bridge.close_session did not kill the closed session's stdio MCP child"
    )
    assert (workspace_id, session_id) not in mcp_manager._managers, (
        "bridge.close_session did not evict the closed session's manager entry"
    )
