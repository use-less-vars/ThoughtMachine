# tools/docker_code_runner.py
import json
import os
import time
import datetime
import uuid
from typing import ClassVar, List, Literal, Optional, Dict, Any
from pydantic import Field, field_validator, model_validator
from .base import ToolBase

from thoughtmachine.audit_logger import audit_event
from thoughtmachine.timeout_constants import IDLE_TIMEOUT_SECONDS

# Worker-name context var (stdlib-only leaf module — no circular import).
# Falls back to None so the runner keeps working outside a worker turn.
try:
    from agent.core.worker_context import current_worker_name
except ImportError:

    def current_worker_name():  # type: ignore
        return None

# Import centralized security
try:
    from thoughtmachine.security import (
        setup_docker_sandbox as security_setup_docker,
        set_logger as security_set_logger,
        DockerSetupError,
    )
    SECURITY_AVAILABLE = True
except ImportError as _security_import_error:
    # thoughtmachine.security is REQUIRED: DockerSetupError must always be
    # the security layer's class (tests enforce that contract), so no local
    # fallback class is ever defined here. Fail the import loudly instead of
    # silently degrading.
    raise ImportError(
        "thoughtmachine.security is required by tools.docker_code_runner: "
        "DockerSetupError must come from thoughtmachine.security"
    ) from _security_import_error

try:
    import docker
    from docker.errors import DockerException, NotFound, APIError
    DOCKER_AVAILABLE = True
except ImportError:
    DOCKER_AVAILABLE = False
    docker = None
    DockerException = Exception
    NotFound = Exception
    APIError = Exception

try:
    from infra.container_manager import ContainerManager
except ImportError:
    ContainerManager = None

from thoughtmachine.container_record import LIFECYCLE_EPHEMERAL


class DockerCodeRunner(ToolBase):
    required_categories: ClassVar[List[str]] = ["filesystem:write", "container:true"]
    """Execute code, scripts, and shell commands in a secure Docker container.
    
    Primary uses:
    - Run Python scripts and code snippets
    - Execute shell commands and programs  
    - Test scripts with full workspace file access
    - Run build tools, linters, or any executables
    
    Security features:
    - Docker isolation with read-only root filesystem
    - Dropped Linux capabilities
    - No network access by default (configurable)
    - Non-root user execution
    - Rebuild capability: set build=True to rebuild from Dockerfile before execution (use to add packages)
    
    Workspace access:
    - Project directory mounted at /workspace
    - Read/write access to all project files
    - Environment variable support
    - Working directory specification
    
    Output format:
    Returns JSON with structure:
    {
      "success": bool,
      "exit_code": int,
      "stdout": str,
      "stderr": str,
      "command": str,
      "duration": float,
      "timed_out": bool,
      "workspace_root": str,
      "working_dir": str | null,
      "error": str (optional)
    }

    Template variables:
    Command supports template variables using {variable_name} syntax.
    Built-in variables:
    - {workspace}: Container workspace directory path (e.g., /workspace)
    - {timestamp}: ISO timestamp
    - {date}: Current date (YYYY-MM-DD)
    - {time}: Current time (HH:MM:SS)
    - {random_id}: Random 8-character hex string

    User variables can be provided via the 'variables' parameter.

    Multi-step scripts:
    - Use the 'script' field to provide multi-step scripts (multiple commands).
    - Script is written to a temporary file and executed with the specified interpreter.
    - The 'interpreter' field determines which interpreter to use (default: 'bash').
    - A NON-BLANK 'script' takes precedence over 'command' (the 'command'
      field is then ignored). A script that is missing, empty or only
      whitespace is treated as ABSENT: 'command' is run instead. With
      neither a non-blank 'command' nor a non-blank 'script' the tool
      refuses at construction time (ValidationError) instead of running an
      empty no-op.

    Container pooling:
    - Containers are pooled and reused across executions for performance.
    - Idle containers are automatically closed after the idle_timeout period (default 600s).
    - This reduces Docker container overhead while maintaining security isolation.

    Dockerfile:
    The executor image is built from the vault-managed workspace Dockerfile
    via `ContainerManager`/`docker_executor` (no repo `docker/` directory is
    involved).
    Set `build=True` to force a rebuild before execution (useful when adding packages).

    Security policy:
    By default, the container has no network and a read-only home directory.
    To enable runtime pip install --user, create a security policy file at
    ~/.thoughtmachine/security_policy.json and set docker_network_allowed and
    writable_home to true for your workspace path. See the project documentation
    for the schema.
    """
    tool: Literal["DockerCodeRunner"] = "DockerCodeRunner"


    # Docker-specific configuration: override base class defaults
    is_docker: bool = Field(default=True)
    container_workspace_path: str = Field(default="/workspace")

    command: Optional[str] = Field(        default=None,
        description="Shell command to execute inside the container (passed to /bin/sh -c). Ignored only when a non-blank script is provided; a missing/empty/whitespace script does not shadow this field."
    )
    timeout: int = Field(
        default=30,
        description="Maximum execution time in seconds (default 30)"
    )
    working_dir: Optional[str] = Field(
        default=None,
        description="Working directory relative to workspace (default: workspace root)"
    )
    environment: Optional[Dict[str, str]] = Field(
        default=None,
        description="Environment variables to set inside container (key=value)"
    )
    build: bool = Field(
        default=False,
        description="Force rebuild of Docker image before execution"
    )
    image: str = Field(
        default="agent-executor",
        description="Docker image name (default: agent-executor)"
    )
    #network: str = Field(
    #    default="none",
    #    description="Container network mode: 'none', 'host', 'bridge', or custom network name"
    #)
    mem_limit: str = Field(
        default="512m",
        description="Memory limit (e.g., '512m', '1g')"
    )
    cpu_quota: int = Field(
        default=50000,
        description="CPU quota in microseconds (default 50000 = 50ms per 100ms period)"
    )
    variables: Optional[Dict[str, str]] = Field(
        default=None,
        description="Template variables to substitute in command. Format: {'name': 'value'}"
    )
    script: Optional[str] = Field(
        default=None,
        description="Multi-step script to execute. Only a NON-BLANK script takes precedence over command; an empty or whitespace-only script is treated as absent and command is run instead. The script is written to a temporary file and executed with the specified interpreter."
    )
    interpreter: str = Field(
        default="bash",
        description="Interpreter to use for executing script (e.g., 'bash', 'python3', 'sh'). Default: 'bash'"
    )
    idle_timeout: int = Field(
        default=IDLE_TIMEOUT_SECONDS,
        description="Idle timeout in seconds for container pooling. Container will be closed after this period of inactivity. Default: 600 seconds (10 minutes)."
    )
    worker_name: Optional[str] = Field(
        default=None,
        description=(
            "[internal] Owner identity of the worker sub-agent that created this "
            "container (injected by ToolExecutor from the worker context var as "
            "'<session_id or unknown>:<worker_name>'; stamped VERBATIM as the "
            "``thoughtmachine.worker`` docker label on fresh creates so worker "
            "teardown can reclaim it by exact label match)."
        ),
    )

    @model_validator(mode='after')
    def validate_command_or_script(self):
        # Ensure at least one of command or script is actually RUNNABLE.
        #
        # A script that is None, empty or whitespace-only is ABSENT (see
        # ``_script_is_present``): an empty script used to SHADOW a perfectly
        # good ``command`` and produce a silent no-op (exit 0, no output) that
        # looked like a passing verification.  With neither field carrying a
        # non-blank value there is nothing to run at all, so the model REFUSES
        # here rather than accepting a no-op.
        if not self._script_is_present() and not (
            self.command is not None and self.command.strip()
        ):
            raise ValueError(
                "Either 'command' or 'script' must be provided with a "
                "non-blank value: both are missing or blank, so there is "
                "nothing to run."
            )
        return self

    def _script_is_present(self) -> bool:
        """True only when ``script`` holds something to execute.

        ``None``, ``''`` and whitespace-only strings are ABSENT: they must
        never shadow ``command`` nor satisfy the command-or-script check.
        """
        return bool(self.script is not None and self.script.strip())

    def _substitute_variables(self, command: str) -> str:
        """Substitute template variables in command string."""
        # Built-in variables
        builtins = {
            "workspace": self.container_workspace_path or "/workspace",
            "timestamp": datetime.datetime.now().isoformat(),
            "date": datetime.datetime.now().strftime("%Y-%m-%d"),
            "time": datetime.datetime.now().strftime("%H:%M:%S"),
            "random_id": uuid.uuid4().hex[:8],
        }

        # Start with builtins
        variables = builtins.copy()

        # Add user variables if provided
        if self.variables:
            variables.update(self.variables)

        # Perform substitution
        result = command
        for var_name, var_value in variables.items():
            placeholder = "{" + var_name + "}"
            result = result.replace(placeholder, str(var_value))

        return result

    def _prepare_script_command(self, script_content: str, interpreter: str) -> str:
        """Convert script content to a shell command that writes and executes the script."""
        # Generate a random delimiter that doesn't appear in script content
        import random
        import string

        # Try up to 10 times to find a unique delimiter
        for _ in range(10):
            delimiter = ''.join(random.choices(string.ascii_uppercase + string.digits, k=16))
            if delimiter not in script_content:
                break
        else:
            # Fallback delimiter
            delimiter = 'SCRIPT_EOF'

        # Write script using heredoc, make executable, run with interpreter
        # Use the exec-capable /home/agent/tmp tmpfs (writable, mode 700, on a
        # mount that is NOT the workspace bind) so scratch scripts never litter
        # the repository. The path is still unique per invocation via the uuid.
        script_dir = "/home/agent/tmp"
        script_path = f"{script_dir}/script_{uuid.uuid4().hex[:8]}.sh"

        # Build command:
        # 0. Ensure script directory exists
        # 1. Write script content to file using heredoc
        # 2. Make executable
        # 3. Execute with specified interpreter
        command = f'''mkdir -p "{script_dir}" && cat > "{script_path}" << '{delimiter}'
{script_content}
{delimiter}
chmod +x "{script_path}"
"{interpreter}" "{script_path}"'''
        # If interpreter is 'bash' or 'sh', we could also directly run the script
        # But using interpreter ensures proper execution.
        return command

    def _build_json_response(        self,
        success: bool,
        exit_code: int = 0,
        stdout: str = "",
        stderr: str = "",
        command: str = "",
        duration: float = 0.0,
        error: str = "",
        timed_out: bool = False,
        workspace_root: str = "/workspace",
        working_dir: Optional[str] = None
    ) -> str:
        """Build structured JSON response for Docker execution."""
        # Tree identity: ``workspace_root`` is the container-side mount target
        # the workspace tree is bind-mounted at, ``working_dir`` is the
        # directory the command actually ran in (``None`` when the invocation
        # refused before an effective workdir existed).  Both keys are ALWAYS
        # present so a caller can tell WHICH tree and WHICH directory a result
        # came from instead of assuming the workspace root.
        response = {
            "success": success,
            "exit_code": exit_code,
            "stdout": stdout,
            "stderr": stderr,
            "command": command,
            "duration": duration,
            "timed_out": timed_out,
            "workspace_root": workspace_root,
            "working_dir": working_dir,
            "error": error
        }
        # Remove empty optional fields
        if not error:
            response.pop("error")
        return json.dumps(response, indent=2)

    def execute(self) -> str:
        start_time = time.time()
        duration = 0.0
        # Tree identity reported in EVERY payload: the container-side mount
        # target of the workspace bind mount (the workspace tree is mounted at
        # the literal "/workspace", infra/container_manager.py).
        workspace_root = "/workspace"

        if not DOCKER_AVAILABLE:
            duration = time.time() - start_time
            return self._truncate_output(self._build_json_response(
                success=False,
                exit_code=-1,
                error="Docker Python SDK not installed. Install with 'pip install docker'.",
                duration=duration,
                workspace_root=workspace_root,
                working_dir=None
            ))

        # Validate workspace path (worktree_root narrows this to the worktree
        # when one is configured; None still refuses rather than mounting cwd)
        ws_path = self._resolve_workspace_root()
        if ws_path is None:
            # Never fall back to cwd: the current directory may be outside the
            # workspace, and mounting it would leak host files into the container.
            raise DockerSetupError(
                "workspace path could not be resolved; refusing to mount cwd"
            )
        workspace = ws_path

        # Build absolute path for working directory
        workdir = "/workspace"
        if self.working_dir:
            # Ensure working_dir is safe (no path traversal)
            rel_path = os.path.normpath(self.working_dir)
            if rel_path.startswith(".."):
                duration = time.time() - start_time
                return self._truncate_output(self._build_json_response(
                    success=False,
                    exit_code=-1,
                    error=f"working_dir '{self.working_dir}' must not traverse upwards.",
                    duration=duration,
                    workspace_root=workspace_root,
                    working_dir=None
                ))
            # Allow absolute paths under /workspace (e.g., /workspace/subdir)
            if os.path.isabs(rel_path):
                if rel_path.startswith("/workspace"):
                    workdir = rel_path
                else:
                    duration = time.time() - start_time
                    return self._truncate_output(self._build_json_response(
                        success=False,
                        exit_code=-1,
                        error=f"working_dir '{self.working_dir}' absolute path must be under /workspace.",
                        duration=duration,
                        workspace_root=workspace_root,
                        working_dir=None
                    ))
            else:
                workdir = os.path.join("/workspace", rel_path)

        if ContainerManager is None:
            duration = time.time() - start_time
            return self._truncate_output(self._build_json_response(
                success=False,
                exit_code=-1,
                error="Could not import ContainerManager. Make sure docker package is installed and infra.container_manager.py exists.",
                duration=duration,
                workspace_root=workspace_root,
                working_dir=workdir
            ))

        # Determine actual command to execute (a NON-BLANK script takes
        # precedence; a blank one is absent and must not shadow `command`)
        actual_command = None
        try:
            if self._script_is_present():
                # Substitute variables in script content
                script_content = self._substitute_variables(self.script)
                # Convert script to executable command
                actual_command = self._prepare_script_command(script_content, self.interpreter)
            else:
                # Use command field
                actual_command = self._substitute_variables(self.command)
        except Exception as e:
            duration = time.time() - start_time
            return self._truncate_output(self._build_json_response(
                success=False,
                exit_code=-1,
                error=f"Failed to prepare command/script: {e}",
                duration=duration,
                workspace_root=workspace_root,
                working_dir=workdir
            ))

        # Resolve workspace ID for the security gate
        workspace_id = None
        try:
            from thoughtmachine.workspace_capabilities import resolve_workspace_id
            workspace_id = resolve_workspace_id(workspace)
        except Exception:
            pass

        # Session permissions injected by ToolExecutor as a dict
        session_permissions = getattr(self, 'session_permissions', None)

        try:
            # Re-route through the per-session ContainerManager:
            # start(manager) -> exec -> stop. Network/mount decisions still
            # come from docker_executor._resolve_container_config_via_gate
            # (single source of truth), and named volumes are populated from
            # the host workspace on first use. No per-execute reload of
            # docker_executor (the old importlib.reload pattern) — the
            # MODULE_LOAD audit fires once per process instead.
            manager = ContainerManager(
                workspace_path=workspace,
                session_id=getattr(self, 'session_id', None),
                workspace_id=workspace_id,
                session_permissions=session_permissions,
                image=self.image,
                mem_limit=self.mem_limit,
                cpu_quota=self.cpu_quota,
            )
            if self.build:
                # Preserve build=True semantics: explicitly run the image
                # build-drift gate before starting. The executor image is built
                # from the vault-managed workspace Dockerfile (vault-gated
                # ContainerManager.build_image -> docker_executor machinery);
                # the legacy docker/executor.Dockerfile no longer exists.
                manager.build_image(tag=self.image)
            audit_event("CODERUNNER_EXECUTE", f"workspace={workspace} via_security={SECURITY_AVAILABLE}")
            info = manager.start(
                image=self.image,
                worker_name=getattr(self, "worker_name", None) or current_worker_name(),
                lifecycle_class=LIFECYCLE_EPHEMERAL,
                heal_missing=True,
                cpu_quota=self.cpu_quota,
            )
            # start() returns {"error": ...} (no "id") when the per-workspace
            # container limit is reached or any pre-create check fails -
            # surface that as a clear RuntimeError instead of a KeyError('id').
            #
            # Drift refusal is the one error start() does NOT resolve on its own:
            # it refuses to hand back a reused container whose live isolation is
            # MORE PERMISSIVE than the resolved policy, WITHOUT mutating it. This
            # ephemeral caller owns the container lifecycle, so it removes the
            # drifted container explicitly and creates a fresh one under the
            # resolved policy (start() never removes on the drift path).
            _drift = info.get("drift")
            if "error" in info and _drift and _drift.get("decision") == "deny":
                # The drifted container id rides INSIDE ``drift`` (the deny
                # payload mirrors exec's exactly: no top-level ``container_id``).
                # A drift deny with no recoverable id is unrecoverable - fail
                # loudly instead of silently skipping the remove/restart.
                _drift_cid = _drift.get("container_id")
                if not _drift_cid:
                    raise RuntimeError(
                        "Container start was denied for isolation drift but the "
                        "drift payload carried no container_id; cannot remove or "
                        "recreate the drifted container."
                    )
                manager.remove(_drift_cid)
                info = manager.start(
                    image=self.image,
                    worker_name=getattr(self, "worker_name", None) or current_worker_name(),
                    lifecycle_class=LIFECYCLE_EPHEMERAL,
                    heal_missing=True,
                    cpu_quota=self.cpu_quota,
                )
            if "error" in info:
                raise RuntimeError(info["error"])
            try:
                result = manager.exec(
                    info["id"],
                    command=actual_command,
                    timeout=self.timeout,
                    workdir=workdir,
                    environment=self.environment,
                )
            finally:
                manager.stop(info["id"])

            # A cancelled turn or a pause comes back from exec as an INTERRUPTED
            # payload that already carries the manager's own verdict in ``note``
            # and, when a kill was attempted, the ``kill`` receipt. Surface it
            # verbatim instead of reading it as a normal exit (the exit code is
            # None on that path, so the checks below would mistake it for a
            # clean run) -- and without substituting a fixed "NOT killed"
            # sentence that can contradict the receipt beside it.
            if isinstance(result, dict) and result.get("status") == "interrupted":
                _interrupted_payload = {
                    "success": False,
                    "status": "interrupted",
                    "interrupted": True,
                    "exit_code": None,
                    "reason": result.get("reason"),
                    "stdout": result.get("stdout", "") or "",
                    "stderr": result.get("stderr", "") or "",
                    "command": actual_command,
                    "duration": time.time() - start_time,
                    "timed_out": False,
                    "workspace_root": workspace_root,
                    "working_dir": workdir,
                    # The manager's verdict verbatim; the constant below is the
                    # fallback for a payload that carries no verdict at all.
                    "error": (
                        result.get("note")
                        or "Turn was cancelled while waiting for the command. The "
                        "process inside the container was NOT killed and may "
                        "still be running."
                    ),
                    "note": result.get("note"),
                }
                # Copied UNFILTERED under the same key name: every field the
                # manager put there (killed, method, pid, survivors, token...)
                # travels with the verdict it supports.
                if result.get("kill") is not None:
                    _interrupted_payload["kill"] = result["kill"]
                return self._truncate_output(json.dumps(_interrupted_payload, indent=2))

            stdout = result["stdout"]
            stderr = result["stderr"]
            exit_code = result["exit_code"]

            duration = time.time() - start_time

            # Check for timeout (docker_executor returns -2 for timeout)
            timed_out = exit_code == -2
            # Also check stderr for timeout message as additional safeguard
            if not timed_out and "timed out" in stderr.lower():
                timed_out = True

            return self._truncate_output(self._build_json_response(
                success=exit_code == 0,
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                command=actual_command,
                duration=duration,
                timed_out=timed_out,
                workspace_root=workspace_root,
                working_dir=workdir
            ))

        except RuntimeError as e:
            duration = time.time() - start_time
            return self._truncate_output(self._build_json_response(
                success=False,
                exit_code=-1,
                error=str(e),
                duration=duration,
                workspace_root=workspace_root,
                working_dir=workdir
            ))
        except TimeoutError as e:
            duration = time.time() - start_time
            return self._truncate_output(self._build_json_response(
                success=False,
                exit_code=-2,
                error=f"Command timed out after {self.timeout} seconds",
                duration=duration,
                timed_out=True,
                workspace_root=workspace_root,
                working_dir=workdir
            ))
        except Exception as e:
            duration = time.time() - start_time
            return self._truncate_output(self._build_json_response(
                success=False,
                exit_code=-1,
                error=f"Unexpected error: {e}",
                duration=duration,
                workspace_root=workspace_root,
                working_dir=workdir
            ))

    def _build_image(self, client, image_name):
        """Legacy build helper — no longer supported.

        The old ``docker/executor.Dockerfile`` does not exist; the executor
        image is built by ``ContainerManager.build_image`` / ``docker_executor``
        from the vault-managed workspace Dockerfile (vault-authoritative).
        """
        raise RuntimeError(
            "Direct image builds from docker/executor.Dockerfile are no longer "
            "supported: the executor image is built from the vault-managed "
            "workspace Dockerfile via ContainerManager/docker_executor "
            "(use build_image(tag=...) or DockerCodeRunner(build=True))."
        )

