# tests/test_mcp_identity_wiring.py
"""Pins for the O3 stage-3 identity wiring: a normal agent session gets its
stdio MCP tools.

Before this stage ``agent/core/agent.py`` called ``register_mcp_tools()`` with
NO identity, so every stdio server was skipped (the host execution port gates
the spawn on the workspace/session authority facts), no tool class was ever
generated, and a normal session had no stdio MCP tools at all.

What is pinned here:

1. ``Agent.__init__`` hands ``register_mcp_tools`` the SESSION's identity
   (``workspace_id`` from the session record, ``session_id`` from the agent), so
   a configured stdio server yields a registered tool class AND is spawned
   through ``host_run_async`` carrying exactly that identity.
2. An identity-less registration stays discovery-only: no stdio spawn, no tool
   class (fail-closed, unchanged).
3. F4 -- one session's authority never reaches another: the tool registry is
   global, so the generated class is registered ONCE and shared, and the stdio
   client is resolved at execute() time from the identity the tool INSTANCE
   carries, keyed on ``(workspace_id, session_id, server)``.  An instance with
   no identity is refused instead of borrowing another session's child.

Nothing here spawns a real process, opens a socket or touches the network:
``tools.mcp_client.host_run_async`` is replaced by an in-process fake handle.
"""

from __future__ import annotations

import json
import queue
import time

import pytest

import tools as tools_pkg
from tools import mcp_client, mcp_manager
from tools.mcp_client import StdioMCPClient
from tools.mcp_manager import (
    MCPServerManager,
    get_mcp_manager,
    get_stdio_client,
    register_mcp_tools,
)

_TOOL_DEF = {
    "name": "lookup",
    "description": "Look up a thing.",
    "inputSchema": {
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
    },
}

_SERVER_NAME = "fakesrv"
# what create_tool_class derives from ("fakesrv", "lookup")
_TOOL_CLASS_NAME = "McpfakesrvLookup"

_SESSION_A = ("ws-A", "sess-A")
_SESSION_B = ("ws-B", "sess-B")


# ---------------------------------------------------------------------------
# a fake host-port child: JSON-RPC over the handle's own stdin/stdout
# ---------------------------------------------------------------------------

class _FakeHandle:
    """Stands in for the HostRunHandle ``host_run_async`` returns.

    Answers ``initialize`` / ``tools/list`` / ``tools/call`` so the client's
    real request/response loop runs end to end without any child process.
    """

    def __init__(self, argv, kwargs):
        self.argv = argv
        self.kwargs = kwargs
        self.stdin = self
        self.stdout = self
        self.stderr = None
        self.requests = []
        self.killed = False
        self._lines = queue.Queue()

    # -- stdin ------------------------------------------------------------
    def write(self, line):
        request = json.loads(line)
        self.requests.append(request)
        method = request["method"]
        if method == "initialize":
            result = {"serverInfo": {"name": _SERVER_NAME}}
        elif method == "tools/list":
            result = {"tools": [_TOOL_DEF]}
        elif method == "tools/call":
            result = {"content": [{"type": "text", "text": "lookup-result"}]}
        else:
            result = {}
        self._lines.put(
            json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}) + "\n"
        )

    def flush(self):
        pass

    # -- stdout -----------------------------------------------------------
    def readline(self):
        return self._lines.get()

    # -- process ----------------------------------------------------------
    def poll(self):
        return None

    def kill(self):
        self.killed = True
        self._lines.put("")

    def sent_methods(self):
        return [request["method"] for request in self.requests]


class _HostPortFake:
    """Records every ``host_run_async`` call and hands back a ``_FakeHandle``."""

    def __init__(self):
        self.calls = []
        self.handles = []

    def __call__(self, argv, **kwargs):
        handle = _FakeHandle(argv, kwargs)
        self.calls.append({"argv": argv, "kwargs": kwargs, "handle": handle})
        self.handles.append(handle)
        return handle

    def handles_for(self, workspace_id, session_id):
        return [
            call["handle"]
            for call in self.calls
            if call["kwargs"].get("workspace_id") == workspace_id
            and call["kwargs"].get("session_id") == session_id
        ]


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------

def _wait_for(predicate, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def mcp_config(tmp_path, monkeypatch):
    """A real config file with ONE stdio server, pointed at by MCP_CONFIG_PATH."""
    config_path = tmp_path / "mcp_config.json"
    config_path.write_text(
        json.dumps(
            {
                "servers": [
                    {
                        "name": _SERVER_NAME,
                        "transport": "stdio",
                        "command": "fake-mcp-server",
                        "args": ["--stdio"],
                    }
                ]
            }
        )
    )
    monkeypatch.setenv("MCP_CONFIG_PATH", str(config_path))
    return config_path


@pytest.fixture
def fake_port(monkeypatch):
    """``host_run_async`` replaced by the in-process fake; ends the reader threads."""
    fake = _HostPortFake()
    monkeypatch.setattr(mcp_client, "host_run_async", fake)
    yield fake
    for handle in fake.handles:
        handle.kill()


@pytest.fixture(autouse=True)
def clean_mcp_state():
    """Per-test isolation for the two process-global structures this stage owns."""
    saved_managers = dict(mcp_manager._managers)
    mcp_manager._managers.clear()
    before = list(tools_pkg.TOOL_CLASSES)
    yield
    for cls in list(tools_pkg.TOOL_CLASSES):
        if cls not in before:
            tools_pkg.TOOL_CLASSES.remove(cls)
    tools_pkg._update_simplified_toolset()
    mcp_manager._managers.clear()
    mcp_manager._managers.update(saved_managers)


def _make_agent(workspace_id, session_id):
    """A NORMAL agent session: real Agent, real Session carrying the workspace."""
    from agent.config.models import AgentConfig
    from agent.core.agent import Agent
    from session.models import Session

    session = Session(session_id=session_id, workspace_id=workspace_id)
    return Agent(config=AgentConfig(api_key="test-key", enable_logging=False), session=session)


def _started(workspace_id, session_id):
    manager = mcp_manager._managers.get((workspace_id, session_id))
    return manager is not None and manager._started


def _wait_settled(handle):
    """Wait until *handle*'s startup handshake is complete.

    A snapshot / equality assertion on ``handle.sent_methods()`` or
    ``handle.requests`` is only meaningful once the client's own ``initialize``
    and ``tools/list`` writes are done; a manager that is still mid-startup
    would otherwise have those requests land AFTER the snapshot and read as a
    cross-session leak.
    """
    assert _wait_for(lambda: "tools/list" in handle.sent_methods()), (
        f"child never finished its startup handshake: {handle.sent_methods()}"
    )
    return handle


def _wait_started(workspace_id, session_id):
    assert _wait_for(lambda: _started(workspace_id, session_id)), (
        f"manager for {(workspace_id, session_id)} never finished start_all()"
    )
    return mcp_manager._managers[(workspace_id, session_id)]


# ---------------------------------------------------------------------------
# 1. a normal agent session: identity flows Agent -> registration -> host port
# ---------------------------------------------------------------------------

def test_normal_agent_session_registers_stdio_tool_class(mcp_config, fake_port):
    """The generated stdio tool class is registered for a real agent session."""
    workspace_id, session_id = _SESSION_A

    assert tools_pkg.get_tool_class(_TOOL_CLASS_NAME) is None
    _make_agent(workspace_id, session_id)

    assert _wait_for(lambda: tools_pkg.get_tool_class(_TOOL_CLASS_NAME) is not None), (
        "Agent.__init__ did not register the stdio MCP tool class "
        "(register_mcp_tools called without the session identity?)"
    )

    tool_class = tools_pkg.get_tool_class(_TOOL_CLASS_NAME)
    # Old pin: ["mcp:connect"] -- the single legacy category.  In the
    # ENTRY-POLICY model a requirement is ONE declared ``resource:entry`` and
    # the generated stdio tool class declares BOTH of mcp's entries: it
    # connects to the server and calls its tools.
    assert tool_class.required_categories == ["mcp:connect", "mcp:call"]
    assert tool_class.pinned_workspace_id is True
    # The instance carries the pair the stdio client lookup is keyed on.
    assert set(tool_class.model_fields) >= {"workspace_id", "session_id"}


def test_normal_agent_session_spawns_stdio_child_with_session_identity(mcp_config, fake_port):
    """The child is spawned through host_run_async under the session's identity."""
    workspace_id, session_id = _SESSION_A

    _make_agent(workspace_id, session_id)

    assert _wait_for(lambda: len(fake_port.calls) >= 1), "no stdio child was spawned"
    # let start_all finish so nothing is mid-flight for the assertions below
    _wait_started(workspace_id, session_id)

    call = fake_port.calls[0]
    assert call["argv"] == ["fake-mcp-server", "--stdio"]
    kwargs = call["kwargs"]
    assert kwargs["workspace_id"] == workspace_id
    assert kwargs["session_id"] == session_id
    assert kwargs["grain"] == "mcp"
    assert kwargs["client_type"] == "mcp"

    # exactly one child for this session/server, and it speaks the protocol
    assert len(fake_port.handles_for(workspace_id, session_id)) == 1
    _wait_settled(call["handle"])
    assert call["handle"].sent_methods() == ["initialize", "tools/list"]

    manager = mcp_manager._managers[(workspace_id, session_id)]
    client = manager.servers[_SERVER_NAME]
    assert isinstance(client, StdioMCPClient)
    assert (client.workspace_id, client.session_id) == (workspace_id, session_id)


def test_agent_without_a_session_identity_registers_nothing_for_stdio(mcp_config, fake_port):
    """No session object => no workspace id => fail-closed, no stdio spawn."""
    from agent.config.models import AgentConfig
    from agent.core.agent import Agent

    Agent(config=AgentConfig(api_key="test-key", enable_logging=False), session_id="orphan")

    assert _wait_for(lambda: (None, "orphan") in mcp_manager._managers)
    manager = _wait_started(None, "orphan")
    assert manager.tool_classes == []
    assert fake_port.calls == []
    assert tools_pkg.get_tool_class(_TOOL_CLASS_NAME) is None


def test_registration_without_identity_stays_discovery_only(mcp_config, fake_port):
    """register_mcp_tools() with no identity spawns nothing and yields no class."""
    register_mcp_tools()

    assert _wait_for(lambda: (None, None) in mcp_manager._managers)
    manager = _wait_started(None, None)
    manager.start_all()  # idempotent second call is a no-op
    assert manager.tool_classes == []
    assert fake_port.calls == []
    assert tools_pkg.get_tool_class(_TOOL_CLASS_NAME) is None


# ---------------------------------------------------------------------------
# 2. F4: the registry is global, the client lookup is per identity
# ---------------------------------------------------------------------------

def test_managers_are_keyed_per_identity_not_one_global_singleton(mcp_config, fake_port):
    manager_a = get_mcp_manager(*_SESSION_A)
    manager_b = get_mcp_manager(*_SESSION_B)
    assert manager_a is not manager_b
    assert get_mcp_manager(*_SESSION_A) is manager_a
    assert (manager_a.workspace_id, manager_a.session_id) == _SESSION_A
    assert (manager_b.workspace_id, manager_b.session_id) == _SESSION_B


def test_two_sessions_share_one_global_tool_class(mcp_config, fake_port):
    """The class is registered ONCE even though two identities discovered it."""
    _make_agent(*_SESSION_A)
    _make_agent(*_SESSION_B)

    assert _wait_for(lambda: tools_pkg.get_tool_class(_TOOL_CLASS_NAME) is not None)
    _wait_started(*_SESSION_A)
    _wait_started(*_SESSION_B)

    # one registration, not one per session
    matching = [cls for cls in tools_pkg.TOOL_CLASSES if cls.__name__ == _TOOL_CLASS_NAME]
    assert len(matching) == 1

    # and each session owns its own child
    assert len(fake_port.handles_for(*_SESSION_A)) == 1
    assert len(fake_port.handles_for(*_SESSION_B)) == 1


def test_stdio_client_is_resolved_by_identity_not_by_the_shared_class(mcp_config, fake_port):
    """execute() resolves the client from the INSTANCE's identity (F4)."""
    _make_agent(*_SESSION_A)
    _make_agent(*_SESSION_B)
    assert _wait_for(lambda: tools_pkg.get_tool_class(_TOOL_CLASS_NAME) is not None)
    _wait_started(*_SESSION_A)
    _wait_started(*_SESSION_B)

    tool_class = tools_pkg.get_tool_class(_TOOL_CLASS_NAME)
    handles_a = fake_port.handles_for(*_SESSION_A)
    handles_b = fake_port.handles_for(*_SESSION_B)
    assert len(handles_a) == 1 and len(handles_b) == 1
    handle_a, handle_b = handles_a[0], handles_b[0]
    _wait_settled(handle_a)
    _wait_settled(handle_b)

    calls_before_a = len(handle_a.requests)
    calls_before_b = len(handle_b.requests)

    instance_a = tool_class(query="spam", workspace_id=_SESSION_A[0], session_id=_SESSION_A[1])
    assert instance_a.execute() == "lookup-result"

    # Session A's call reached A's child, and never B's.
    assert handle_a.sent_methods()[calls_before_a:] == ["tools/call"]
    assert handle_b.sent_methods()[calls_before_b:] == []
    assert handle_a.requests[-1]["params"]["arguments"] == {"query": "spam"}

    instance_b = tool_class(query="eggs", workspace_id=_SESSION_B[0], session_id=_SESSION_B[1])
    assert instance_b.execute() == "lookup-result"
    assert handle_b.sent_methods()[calls_before_b:] == ["tools/call"]
    assert len(handle_a.sent_methods()[calls_before_a:]) == 1


def test_shared_class_instance_without_identity_is_refused_not_borrowed(mcp_config, fake_port):
    """No identity on the instance => refusal, never another session's child."""
    _make_agent(*_SESSION_A)
    assert _wait_for(lambda: tools_pkg.get_tool_class(_TOOL_CLASS_NAME) is not None)
    _wait_started(*_SESSION_A)
    handle_a = fake_port.handles_for(*_SESSION_A)[0]
    _wait_settled(handle_a)
    requests_before = len(handle_a.requests)

    tool_class = tools_pkg.get_tool_class(_TOOL_CLASS_NAME)

    for workspace_id, session_id in (
        (None, None),
        ("", ""),
        (_SESSION_A[0], None),
        (None, _SESSION_A[1]),
    ):
        instance = tool_class(query="spam", workspace_id=workspace_id, session_id=session_id)
        result = instance.execute()
        assert "no workspace/session identity" in result
        assert not result.startswith("lookup-result")

    assert len(handle_a.requests) == requests_before
    assert len(fake_port.calls) == 1


def test_get_stdio_client_is_keyed_on_all_three_facts(mcp_config, fake_port):
    assert get_mcp_manager(*_SESSION_A) is not None

    client_a = get_stdio_client(_SESSION_A[0], _SESSION_A[1], _SERVER_NAME)
    assert isinstance(client_a, StdioMCPClient)
    assert get_stdio_client(_SESSION_A[0], _SESSION_A[1], _SERVER_NAME) is client_a

    client_b = get_stdio_client(_SESSION_B[0], _SESSION_B[1], _SERVER_NAME)
    assert client_b is not client_a

    # incomplete identity or unknown server => None (caller must refuse)
    assert get_stdio_client(None, _SESSION_A[1], _SERVER_NAME) is None
    assert get_stdio_client(_SESSION_A[0], None, _SERVER_NAME) is None
    assert get_stdio_client("", "", _SERVER_NAME) is None
    assert get_stdio_client(_SESSION_A[0], _SESSION_A[1], "no-such-server") is None


def test_lazy_first_use_spawn_is_keyed_on_identity_and_happens_once(mcp_config, fake_port):
    """A client built for the lazy path is started once, under its own identity."""
    manager = MCPServerManager(
        mcp_manager.MCPConfig.load(), workspace_id="ws-lazy", session_id="sess-lazy"
    )
    mcp_manager._managers[("ws-lazy", "sess-lazy")] = manager

    client = get_stdio_client("ws-lazy", "sess-lazy", _SERVER_NAME)
    assert client.process is None  # built, not started

    tool_class = mcp_manager.create_tool_class(_SERVER_NAME, _TOOL_DEF, client)
    instance = tool_class(query="spam", workspace_id="ws-lazy", session_id="sess-lazy")

    assert instance.execute() == "lookup-result"
    assert client.process is not None
    assert len(fake_port.calls) == 1
    assert fake_port.calls[0]["kwargs"]["workspace_id"] == "ws-lazy"
    assert fake_port.calls[0]["kwargs"]["session_id"] == "sess-lazy"

    # a second call reuses the same child
    assert instance.execute() == "lookup-result"
    assert len(fake_port.calls) == 1
