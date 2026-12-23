"""
MCP Manager - Integrates Model Context Protocol servers as agent tools.
"""
import json
import os
import sys
import threading
from pathlib import Path
from typing import Dict, List, Optional, Any, Union, Type, Tuple, get_type_hints, Literal
from enum import Enum
from pydantic import BaseModel, Field, create_model, model_validator
from pydantic.json_schema import SkipJsonSchema
import logging

from .mcp_client import create_mcp_client, MCPClientBase, HTTPMCPClient, SSEMCPClient, StdioMCPClient
from .base import ToolBase

logger = logging.getLogger(__name__)

class TransportType(str, Enum):
    STDIO = "stdio"
    HTTP = "http"
    SSE = "sse"

class MCPServerConfig(BaseModel):
    """Configuration for a single MCP server.
    
    Attributes:
        name: Unique identifier for the server
        transport: Transport protocol (stdio, http, sse)
        command: Executable to run (required for stdio)
        args: Command arguments
        env: Environment variables for subprocess
        url: Server URL (required for http/sse)
        api_key_env_var: Environment variable containing API key
        headers: Additional HTTP headers (for http/sse transport)
    """
    name: str = Field(..., description="Unique name for this server")
    transport: TransportType = Field(..., description="Transport type")
    # For stdio transport
    command: Optional[str] = Field(None, description="Command to execute (for stdio)")
    args: Optional[List[str]] = Field(None, description="Arguments for command")
    env: Optional[Dict[str, str]] = Field(None, description="Environment variables")
    # For HTTP/SSE transport
    url: Optional[str] = Field(None, description="URL for HTTP/SSE server")
    # Authentication
    api_key_env_var: Optional[str] = Field(None, description="Environment variable name for API key")
    headers: Optional[Dict[str, str]] = Field(None, description="Additional HTTP headers")
    
    @model_validator(mode='after')
    def validate_transport_params(self) -> "MCPServerConfig":
        """Validate transport-specific required parameters.
        
        Returns:
            Self if validation passes
            
        Raises:
            ValueError: If required parameters are missing
        """
        if self.transport == TransportType.STDIO:
            if not self.command:
                raise ValueError(
                    f"Server '{self.name}': 'command' is required for stdio transport"
                )
        elif self.transport in (TransportType.HTTP, TransportType.SSE):
            if not self.url:
                raise ValueError(
                    f"Server '{self.name}': 'url' is required for {self.transport} transport"
                )
        return self

class MCPConfig(BaseModel):
    """Root configuration for MCP servers."""
    servers: List[MCPServerConfig] = Field(default_factory=list)
    config_path: Optional[str] = Field(None, description="Path to config file (auto-populated)")
    
    @classmethod
    def load(cls, path: Optional[str] = None) -> "MCPConfig":
        """Load configuration from file or environment."""
        config_path = path or os.environ.get("MCP_CONFIG_PATH", "mcp_config.json")
        config_path = Path(config_path)
        if not config_path.exists():
            logger.info(f"MCP config file not found at {config_path}, using empty config")
            return cls(servers=[])
        with open(config_path, "r") as f:
            data = json.load(f)
        config = cls(**data, config_path=str(config_path))
        # Validation is automatically performed during model construction via @model_validator
        return config


def json_schema_to_field(schema: Dict[str, Any], required: bool = False) -> Any:
    """Convert a JSON Schema property to a Pydantic Field.
    
    Supports a subset of JSON Schema draft 7:
    - Basic types: string, integer, number, boolean, array, object
    - Array item types (including nested arrays and objects)
    - Optional: format, minimum, maximum, pattern (for validation)
    
    Args:
        schema: JSON Schema property definition
        required: Whether this field is required
        
    Returns:
        Tuple of (type_annotation, Field instance)
    """
    field_type = Any
    field_kwargs = {}
    
    # Handle type (could be string or list)
    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        # Use first non-null type
        schema_type = [t for t in schema_type if t != "null"]
        schema_type = schema_type[0] if schema_type else "string"
    
    if schema_type == "string":
        field_type = str
        if "format" in schema:
            # Could add format validation here
            pass
        if "pattern" in schema:
            field_kwargs["regex"] = schema["pattern"]
    elif schema_type == "integer":
        field_type = int
        if "minimum" in schema:
            field_kwargs["ge"] = schema["minimum"]
        if "maximum" in schema:
            field_kwargs["le"] = schema["maximum"]
    elif schema_type == "number":
        field_type = float
        if "minimum" in schema:
            field_kwargs["ge"] = schema["minimum"]
        if "maximum" in schema:
            field_kwargs["le"] = schema["maximum"]
    elif schema_type == "boolean":
        field_type = bool
    elif schema_type == "array":
        items = schema.get("items", {})
        if isinstance(items, dict):
            item_field = json_schema_to_field(items, required=False)
            field_type = List[item_field[0]]
        else:
            # Tuple type (array of schemas) - use Any for simplicity
            field_type = List[Any]
    elif schema_type == "object":
        # For objects, we could recursively create a nested model,
        # but for simplicity use Dict[str, Any]
        field_type = Dict[str, Any]
    
    # Handle description
    if "description" in schema:
        field_kwargs["description"] = schema["description"]
    
    # Handle default value
    if "default" in schema:
        field_kwargs["default"] = schema["default"]
    elif not required:
        field_kwargs["default"] = None
    
    return (field_type, Field(**field_kwargs))


def create_tool_class(
    server_name: str,
    tool_def: Dict[str, Any],
    client: MCPClientBase
) -> Type[ToolBase]:
    """Dynamically create a ToolBase subclass from an MCP tool definition.
    
    Args:
        server_name: Name of the MCP server (used for class naming)
        tool_def: MCP tool definition from tools/list response
        client: MCP client instance for making calls
        
    Returns:
        ToolBase subclass with execute() method that calls the MCP tool
    """
    tool_name = tool_def["name"]
    description = tool_def.get("description", f"MCP tool {tool_name} from {server_name}")
    # Support both 'inputSchema' (legacy) and 'parameters' (standard)
    input_schema = tool_def.get("inputSchema") or tool_def.get("parameters", {})
    
    # Build fields from input schema
    fields = {}
    properties = input_schema.get("properties", {})
    required_fields = input_schema.get("required", [])

    for prop_name, prop_schema in properties.items():
        required = prop_name in required_fields
        field_type, field = json_schema_to_field(prop_schema, required)
        fields[prop_name] = (field_type, field)    
    # Always prefix with MCP to avoid conflicts with native tools
    class_name = f"MCP{server_name}_{tool_name}".title().replace("_", "").replace("-", "")
    # Ensure class name is valid Python identifier
    class_name = ''.join(c for c in class_name if c.isalnum())
    
    # Create the model
    # Add tool field for schema compatibility
    # Use class_name as tool identifier for consistency with native tools
    tool_identifier = class_name
    fields["tool"] = (Literal[tool_identifier], Field(default=tool_identifier, description="MCP tool identifier"))
    is_stdio_client = isinstance(client, StdioMCPClient)
    if is_stdio_client and "workspace_id" not in fields:
        # A stdio child is spawned through the host execution port, which gates
        # the spawn on the workspace authority fact.  Declared as a
        # SkipJsonSchema field so ToolExecutor can pin it here (see
        # pinned_workspace_id below) without the model ever seeing it.
        # ``session_id`` needs no declaration here: ToolBase already declares it
        # (SkipJsonSchema, injected by ToolExecutor), so the instance carries
        # the pair the client lookup is keyed on.
        fields["workspace_id"] = (
            SkipJsonSchema[Optional[str]],
            Field(default=None, exclude=True, description="Workspace ID injected by ToolExecutor"),
        )
    
    ToolModel = create_model(class_name, __base__=ToolBase, **fields)
    
    # Add execute method that calls the MCP client
    def execute(self) -> str:
        """Execute the MCP tool by extracting arguments from self."""
        # Extract arguments from self
        arguments = {}
        for field_name in properties.keys():
            if hasattr(self, field_name):
                value = getattr(self, field_name)
                if value is not None:
                    arguments[field_name] = value
        try:
            active_client = client
            if is_stdio_client:
                # The generated class lives in ONE global registry shared by
                # every session, so it must NEVER capture a session's client:
                # the client is resolved at execute() time from the identity
                # THIS tool instance carries (ToolExecutor pins workspace_id
                # and injects session_id), keyed on
                # (workspace_id, session_id, server).  One session's child can
                # therefore never be handed to another session (F4).
                active_client = get_stdio_client(
                    self.workspace_id, self.session_id, server_name
                )
                if active_client is None:
                    return (
                        f"Error calling MCP tool {tool_name}: no workspace/session "
                        "identity to spawn the stdio MCP server under"
                    )
                if active_client.process is None:
                    # Lazy first-use spawn, under this instance's identity.
                    active_client.start()
            result = active_client.call_tool(tool_name, arguments)
            return self._truncate_output(str(result))
        except Exception as e:
            return f"Error calling MCP tool {tool_name}: {str(e)}"
    
    ToolModel.execute = execute

    # Add required_categories — a tool CALL on an MCP server spends the mcp
    # resource's ``call`` entry, and a stdio child additionally spends
    # ``connect``: the spawn is a host process and is gated on it (the same
    # entry MCPServerConnect declares, see tools/mcp_server_connect.py).
    # Both parts are mandatory (resource:entry), evaluated by
    # ``security.security_gate.check_required_categories``.
    if is_stdio_client:
        ToolModel.required_categories = ["mcp:connect", "mcp:call"]
        ToolModel.pinned_workspace_id = True

    # Add get_required_categories — an HTTP/SSE tool call reaches the server
    # over the network, so it spends ``network:use`` alongside ``mcp:call``.
    if isinstance(client, (HTTPMCPClient, SSEMCPClient)):
        @classmethod
        def get_required_categories(cls, params: dict | None = None) -> list[str]:
            return ["mcp:call", "network:use"]
        ToolModel.get_required_categories = get_required_categories

    # Add docstring
    ToolModel.__doc__ = description

    return ToolModel

class MCPServerManager:
    """Manager for MCP server lifecycle and tool registration.
    
    Responsibilities:
        - Load server configurations from MCPConfig
        - Start/stop MCP server subprocesses or connections
        - Dynamically generate ToolBase classes from MCP tool schemas
        - Register generated tools with the global TOOL_CLASSES list
        
    Attributes:
        config: MCPConfig with server definitions
        servers: Active MCP clients keyed by server name
        tool_classes: List of dynamically generated tool classes
    """
    
    def __init__(self, config: MCPConfig, workspace_id: Optional[str] = None,
                 session_id: Optional[str] = None):
        self.config = config
        self.workspace_id = workspace_id
        self.session_id = session_id
        self.servers: Dict[str, MCPClientBase] = {}
        self.tool_classes: List[Type[ToolBase]] = []
        # ``start_all`` is idempotent (a manager starts its servers at most
        # once), and ``servers`` is reachable from the execute-time stdio
        # lookup, so both writers take the same lock.
        self._start_lock = threading.RLock()
        self._started = False
        self._servers_lock = threading.RLock()

    def has_stdio_identity(self) -> bool:
        """True when this manager carries BOTH facts a stdio spawn is gated on."""
        return bool(self.workspace_id and self.session_id)

    def server_config(self, name: str) -> Optional[MCPServerConfig]:
        """The configured server named *name*, or None when it is not configured."""
        for server_config in self.config.servers:
            if server_config.name == name:
                return server_config
        return None

    def _build_client(self, server_config: MCPServerConfig) -> MCPClientBase:
        """Build (but never start) the client for *server_config* under THIS identity."""
        # Get API key from environment if specified
        api_key = None
        if server_config.api_key_env_var:
            api_key = os.environ.get(server_config.api_key_env_var)
            if not api_key:
                logger.warning(
                    f"Server {server_config.name}: API key environment variable "
                    f"'{server_config.api_key_env_var}' not set"
                )
        return create_mcp_client(
            transport=server_config.transport.value,
            command=server_config.command,
            args=server_config.args,
            env=server_config.env,
            url=server_config.url,
            headers=server_config.headers,
            api_key=api_key,
            workspace_id=self.workspace_id,
            session_id=self.session_id,
        )

    def client_for_server(self, name: str) -> Optional[MCPClientBase]:
        """The client for *name* under THIS manager's identity, built on demand.

        Never starts it: ``start_all`` spawns at registration and the generated
        tool class spawns lazily on first execute, and both go through here so
        a server has exactly ONE child per ``(workspace_id, session_id)``.

        Returns None when the server is not configured.
        """
        with self._servers_lock:
            client = self.servers.get(name)
        if client is not None:
            return client
        server_config = self.server_config(name)
        if server_config is None:
            return None
        client = self._build_client(server_config)
        with self._servers_lock:
            return self.servers.setdefault(name, client)

    def start_all(self) -> None:
        """Start every configured server THIS manager has authority for.

        The identity is the manager's own: a manager is keyed on
        ``(workspace_id, session_id)`` when it is created (see
        ``get_mcp_manager``), so a caller cannot hand a different authority to
        a manager that already belongs to a session.

        HTTP/SSE servers carry no session authority and are therefore started
        even by an identity-less manager (discovery-only: their tool classes
        are usable without a session).  A stdio server is a host process whose
        spawn is gated on the workspace/session authority facts, so a manager
        missing EITHER skips it (fail-closed) and generates no tool class for
        it -- the only remaining way such a server can run is a session-scoped
        caller passing its own identity.

        Idempotent: the second call is a no-op, which is what makes the lazy
        execute-time spawn safe (a client is started at most once).
        """
        with self._start_lock:
            if self._started:
                return
            for server_config in self.config.servers:
                try:
                    if (server_config.transport == TransportType.STDIO
                            and not self.has_stdio_identity()):
                        logger.warning(
                            f"Skipping stdio MCP server {server_config.name}: no "
                            "workspace/session identity to spawn the child under "
                            "(the host port gates the spawn on it)"
                        )
                        continue

                    client = self.client_for_server(server_config.name)
                    if getattr(client, 'process', None) is None:
                        client.start()

                    tools = client.list_tools()
                    logger.info(f"Server {server_config.name} ({server_config.transport}) provided {len(tools)} tools")

                    for tool_def in tools:
                        tool_class = create_tool_class(server_config.name, tool_def, client)
                        self.tool_classes.append(tool_class)

                except NotImplementedError as e:
                    logger.warning(f"Skipping server {server_config.name}: {e}")
                except Exception as e:
                    logger.error(f"Failed to start MCP server {server_config.name}: {e}")
                
            # ``_started`` means start_all FINISHED (each server's handshake and
            # tool discovery are done), never that it was entered: a caller
            # waiting on it must not observe a half-started manager.  The lock
            # is held across the loop, so a second caller blocks until then.
            self._started = True

    def stop_all(self) -> None:
        """Stop all running MCP server connections.
        
        graceful shutdown with appropriate transport-specific cleanup.
        """
        with self._servers_lock:
            clients = list(self.servers.items())
            self.servers.clear()
        for name, client in clients:
            try:
                client.stop()
            except Exception as e:
                logger.error(f"Error stopping server {name}: {e}")
        
    def get_tool_classes(self) -> List[Type[ToolBase]]:
        """Return list of dynamically generated tool classes.
        
        Returns:
            List of ToolBase subclasses ready for registration
        """
        return self.tool_classes


# Managers are keyed PER (workspace_id, session_id) -- never one global
# singleton: a manager owns the stdio children spawned under its session's
# authority, so handing one session's manager to another session would hand
# over that authority (F4).  The (None, None) key is the discovery-only
# bucket: such a manager cannot spawn a stdio child at all (see ``start_all``).
_managers: Dict[Tuple[Optional[str], Optional[str]], MCPServerManager] = {}
_managers_lock = threading.RLock()

def _manager_for(workspace_id: Optional[str] = None,
                 session_id: Optional[str] = None) -> MCPServerManager:
    """The manager record for this identity, created on demand (NOT started)."""
    key = (workspace_id or None, session_id or None)
    with _managers_lock:
        manager = _managers.get(key)
        if manager is None:
            manager = MCPServerManager(MCPConfig.load(), workspace_id=key[0],
                                       session_id=key[1])
            _managers[key] = manager
        return manager

def get_mcp_manager(workspace_id: Optional[str] = None,
                    session_id: Optional[str] = None) -> MCPServerManager:
    """Get or create the MCP server manager for ONE (workspace_id, session_id).
    
    Uses lazy initialization: on first call for an identity, loads config and
    starts the servers that identity has authority for. Subsequent calls for the
    SAME identity return the same manager; a DIFFERENT identity gets its own.
    
    Returns:
        MCPServerManager instance
    """
    manager = _manager_for(workspace_id, session_id)
    manager.start_all()
    return manager

def get_stdio_client(workspace_id: Optional[str], session_id: Optional[str],
                     server_name: str) -> Optional[MCPClientBase]:
    """Resolve the stdio client owned by (workspace_id, session_id, server_name).

    Keyed on ALL THREE facts, and the identity is the one the calling tool
    INSTANCE carries (injected by ToolExecutor), never one captured at
    registration: the generated tool classes live in one global registry shared
    by every session, so this lookup is what keeps one session's MCP child out
    of another session's hands (F4).

    Returns None when the identity is incomplete or the server is not
    configured -- the caller must then refuse rather than spawn.
    """
    if not workspace_id or not session_id:
        return None
    manager = _manager_for(workspace_id, session_id)
    client = manager.client_for_server(server_name)
    if not isinstance(client, StdioMCPClient):
        return None
    return client

def release_session(workspace_id: Optional[str], session_id: Optional[str]) -> bool:
    """End-of-session teardown for ONE (workspace_id, session_id): kill its
    stdio MCP children and evict its manager entry.

    This is the O3 lifetime rule: no snapshot of authority outlives the
    session.  A manager is keyed on the session whose authority spawned its
    children, so once that session is over neither the child process nor the
    manager record that owns it may survive -- a later session reusing the
    same ids must get a FRESH manager and a FRESH child, never the dead one.
    The generated tool classes are global and carry no session authority (they
    resolve their client per identity at execute() time), so the tool classes
    stay; the child and its manager do not.

    The manager entry is popped UNDER ``_managers_lock`` and its ``stop_all()``
    runs OUTSIDE that lock: ``_managers_lock`` guards the dict only, and a
    client stop can block on a child process for a non-trivial time.

    Returns True when an entry existed (and was torn down), False when the
    identity had none.  Never raises on an unknown identity.
    """
    key = (workspace_id or None, session_id or None)
    with _managers_lock:
        manager = _managers.pop(key, None)
    if manager is None:
        return False
    try:
        manager.stop_all()
    except Exception as e:
        logger.error(f"Error stopping MCP servers for {key}: {e}")
    return True

def register_mcp_tools(timeout: float = 5.0, workspace_id: Optional[str] = None,
                       session_id: Optional[str] = None) -> None:
    """Register MCP-generated tool classes with the global TOOL_CLASSES.

    NON-BLOCKING: This function returns immediately and runs MCP server
    startup in a background daemon thread. If no MCP config file exists,
    it returns instantly with no thread spawned.

    Called lazily from agent initialization (not during module import)
    to avoid hangs when MCP servers are unavailable.

    The identity is the SESSION's, supplied by the caller (Agent.__init__): a
    stdio MCP server is a host process the port gates on the workspace/session
    authority facts, so without them it is skipped (fail-closed).  An
    identity-less call is therefore discovery-only: HTTP/SSE servers only.

    Args:
        timeout: Ignored in non-blocking mode. Kept for API compatibility.
        workspace_id: Workspace that owns the stdio children (authority fact).
        session_id: Session that owns the stdio children (authority fact).
    """
    # Fast path: check if config file exists before doing anything
    config_path = os.environ.get("MCP_CONFIG_PATH", "mcp_config.json")
    if not Path(config_path).exists():
        logger.debug("No MCP config file found, skipping MCP tool registration")
        return

    logger.info("MCP config found, starting background registration...")

    def _do_register():
        """Perform actual MCP tool registration in background."""
        try:
            manager = get_mcp_manager(workspace_id=workspace_id, session_id=session_id)
            from . import get_tool_class, register_tool_class
            tool_classes = manager.get_tool_classes()
            count = 0
            for cls in tool_classes:
                # The registry is global and a generated class now carries no
                # session authority (its stdio client is resolved per identity
                # at execute() time), so a class already registered -- by an
                # earlier Agent init or another session -- IS this tool:
                # re-registering it would only add a duplicate under the same
                # name.
                if get_tool_class(cls.__name__) is not None:
                    continue
                if register_tool_class(cls):
                    count += 1
            logger.info(f"Registered {count} MCP tool(s) in background")
        except Exception as e:
            logger.warning(f"Background MCP tool registration failed: {e}")

    thread = threading.Thread(target=_do_register, daemon=True)
    thread.start()
    logger.info("MCP registration running in background (app start is not blocked)")