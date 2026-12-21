# tools/host_bash_tool.py
"""Supervised host-shell execution tool.

``host_bash`` runs a shell command on the host machine (outside the Docker
sandbox) under explicit operator control.  It is disabled by default and
gated on TWO independent layers:

* the workspace operator policy ``allow_host_resources``
  (``workspaces/<id>/config.json``, read in-tool via
  ``tools.host_resource_policy``) must be true -- checked before the
  grain/approval flow and fail-closed when the config is missing or
  unreadable; and
* the effective permission grain for ``host_bash`` must be ``"ask"`` or
  ``"allow"`` (``effective_permissions['host_bash']`` /
  ``session_permissions['host_bash']``).  When unset the grain defaults to
  ``"banned"`` (fail closed).

The workspace top-level ``allow_host_resources`` key is the operator
ceiling, enforced in-tool; it also applies to other host-execution surfaces
via ``tools.host_resource_policy``.  The legacy session-level
``allow_host_resources`` flag is not consulted.  host_bash is never
defaulted open.

Every invocation is written to ``<log_root>/host_bash_audit.jsonl`` as a
JSONL record with exactly six fields: ``timestamp``, ``workspace_id``,
``session_id``, ``command`` (redacted), ``outcome`` and ``reason``.
Secret-looking values from ``os.environ`` (length >= 6) are redacted from the
audit record.

Audit mapping (``outcome``, ``reason``):

* empty command               -> (``"deny"``, ``"empty command"``)
* permission grain not ask/allow
                              -> (``"deny"``, ``"<grain> not allowed ..."``)
* workspace denies host resources
                              -> (``"deny"``, ``"Host execution is disabled for this workspace (allow_host_resources=false)"``)
* approval rejected           -> (``"deny"``, ``"host_bash: command rejected by user"``)
* approval timed out          -> (``"deny"``, ``"host_bash: security approval timed out"``)
* command executed            -> (``"allow"``, ``""``)
* paused mid-wait             -> (``"paused"``, ``"paused"``)
* stopped by request          -> (``"stopped"``, ``"stopped by request"``)
* subprocess timeout          -> (``"timeout"``, ``"subprocess timeout after <n>s"``)
* unexpected execution error  -> (``"allow"``, ``"execution error: <exc>"``)
"""

import json
import os
import queue
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Literal, Optional

from pydantic import Field

from security.resource_catalog import normalize_session_grant
from thoughtmachine.host_port import host_run

from .base import ToolBase
from .cancellation import active_pause_event, active_stop_event

# Localized defaults.  The shared ``agent.config.defaults`` module is not
# present in every deployment, so the values live here (exported under the
# historical names so existing importers keep seeing them on this module).
HOST_BASH_TIMEOUT = 120
HOST_BASH_APPROVAL_TIMEOUT = 120.0

#: Message returned when the port abandoned its wait on a pause request.  It
#: says what actually happened: nothing was killed.
PAUSED_MESSAGE = (
    "the command was paused; it continues on the host and its output is discarded"
)

#: Message returned when the port killed the command on a stop request.  Unlike
#: a pause, the process group WAS terminated.
STOPPED_MESSAGE = "the command was stopped; its process group was terminated"


class HostBashTool(ToolBase):
    """Run a supervised shell command on the host machine."""

    # Stable tool identifier: matches the internal ``tool`` Literal and is
    # used in LLM schemas, preset lists and the /api/tools endpoint.
    name: ClassVar[str] = "host_bash"

    tool: Literal["host_bash"] = "host_bash"
    command: str = Field(description="Shell command to execute on the host machine.")
    audit_log_path: Optional[str] = Field(
        default=None,
        description="Explicit JSONL audit file path (overrides default vault log root; tests inject tmp_path).",
    )

    # Outer-gate categories: the named entry ``host_bash:use`` -- the resource
    # ``host_bash`` carries ONE entry, ``use``, so the requirement IS that
    # entry's own three-way policy (``deny`` / ``ask`` / ``allow``), evaluated
    # by ``security.security_gate.check_required_categories`` through
    # ``thoughtmachine.security.evaluate_entry_policy``.
    #
    # The entry part is mandatory: the gate's vocab layer REFUSES a requirement
    # without ``":"``, so a bare ``["host_bash"]`` would gate nothing.
    # No prompt is ever shown for this entry (``ask_meaningful: false``): a
    # stored ``ask`` refuses at layer ``entry_policy`` naming
    # ``ask_meaningful:false`` (design §10.4 ruling).
    required_categories: ClassVar[List[str]] = ["host_bash:use"]

    # Signal declaration (design §3, long-running tool signals).  ClassVars, not
    # fields: the declaration is a class-level fact and must not change the
    # tool's pydantic schema.  ``pollable`` because the wait this tool makes is
    # now sliced by the host port, which polls the ONE shared pause event.
    # ``interrupt_kills`` is False: a Pause NEVER kills -- the command keeps
    # running on the host (only a Stop/timeout kills, inside the port).
    signal_class: ClassVar[str] = "pollable"
    poll_slice_seconds: ClassVar[float] = 0.5
    interrupt_kills: ClassVar[bool] = False

    # -- helpers -----------------------------------------------------------

    def _audit_dir(self) -> Optional[Path]:
        """Return the directory the host_bash audit trail is written to.

        Shared with the host port, so both trails (this tool's
        ``host_bash_audit.jsonl`` and the port's own
        ``host_port_audit.jsonl``) land in the same operator-visible
        location.  ``None`` means "unresolvable": the port then falls back
        to its own default.  Never raises.
        """
        try:
            if self.audit_log_path:
                return Path(self.audit_log_path).expanduser().parent
            log_dir = (self.agent_config or {}).get("log_dir")
            if log_dir:
                return Path(log_dir).expanduser()
            from agent._log_root import get_log_root

            root = get_log_root()
            return Path(root).expanduser() if root is not None else None
        except (OSError, TypeError, ValueError, ImportError):
            return None

    def _workspace_id(self) -> str:
        """Best-effort workspace id for audit/flag context ('' when unknown).

        Resolution order: injected ``agent_config['workspace_id']``, then the
        session registry for ``session_id``, then ``''``.
        """
        ws_id = (self.agent_config or {}).get("workspace_id")
        if ws_id:
            return str(ws_id)
        if self.session_id:
            try:
                from session.session_registry import SessionRegistry

                session_info = SessionRegistry.get_default().get(self.session_id)
                if session_info and session_info.get("workspace_id"):
                    return str(session_info["workspace_id"])
            except Exception:
                pass
        return ""

    def _redact_command(self, command: str) -> str:
        """Redact environment values (len >= 6) from the command for audit."""
        for value in os.environ.values():
            if isinstance(value, str) and len(value) >= 6 and value and value in command:
                command = command.replace(value, "<redacted>")
        return command.replace("\n", "\\n")

    def _audit_log(self, outcome: str, reason: str, command: str) -> None:
        """Append one JSONL audit record (best-effort, never raises).

        Record fields (exactly): timestamp, workspace_id, session_id,
        command (redacted), outcome, reason.
        """
        try:
            directory = self._audit_dir()
            if directory is None:
                return
            directory.mkdir(parents=True, exist_ok=True)
            if self.audit_log_path:
                path = Path(self.audit_log_path).expanduser()
            else:
                path = directory / "host_bash_audit.jsonl"
            record = {
                "timestamp": datetime.now().isoformat(timespec="seconds"),
                "workspace_id": self._workspace_id(),
                "session_id": self.session_id or "",
                "command": self._redact_command(command),
                "outcome": outcome,
                "reason": reason,
            }
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception as exc:
            try:
                self._log_tool_warning(f"host_bash audit write failed: {exc}")
            except Exception:
                pass

    def _request_approval(self, command: str) -> str:
        """Ask the operator for approval; returns ``approved``/``denied``/``timeout``.

        Registers a one-shot response queue in the shared security registry
        (``thoughtmachine.security._pending_security_requests``), publishes a
        ``SecurityPromptEvent`` on the global event bus, and waits for
        ``resolve_security_prompt(request_id, approved, ...)`` to answer.
        The registry entry is always removed afterwards (one-time per command).
        """
        from agent.events import SecurityPromptEvent, global_event_bus
        from thoughtmachine.security import _pending_requests_lock, _pending_security_requests

        request_id = str(uuid.uuid4())
        response_queue = queue.Queue()
        with _pending_requests_lock:
            _pending_security_requests[request_id] = response_queue
        agent_id = str((self.agent_config or {}).get("agent_id") or "0")
        session_id = self.session_id or ""
        ws_id = self._workspace_id()
        description = (
            f"Run host shell command: {command} "
            f"(workspace: {ws_id or 'unknown'}, session: {session_id or 'unknown'})"
        )
        event = SecurityPromptEvent(
            data={
                "request_id": request_id,
                "agent_id": agent_id,
                "tool_name": "host_bash",
                "capabilities": ["host_bash:execute"],
                "arguments": {"command": command},
                "session_id": session_id,
                "description": description,
            }
        )
        try:
            global_event_bus.publish(event)
        except Exception as exc:
            with _pending_requests_lock:
                _pending_security_requests.pop(request_id, None)
            try:
                self._log_tool_warning(f"host_bash approval publish failed: {exc}")
            except Exception:
                pass
            return "denied"
        try:
            # The approval wait is SLICED so the turn's STOP reaches it: a
            # 120-second prompt wait must never sit behind a Stop press.  Only
            # STOP is observed here -- PAUSE is deliberately NOT, because this
            # approval is a user-facing question and pausing the turn does not
            # answer it.  Slice order is the tree idiom (the host port's slice
            # loop): STOP first, then the deadline, then one bounded wait;
            # ``queue.Empty`` only means "nothing arrived inside this slice",
            # so the loop goes round again.
            timeout = float(
                os.environ.get("HOST_BASH_APPROVAL_TIMEOUT", str(HOST_BASH_APPROVAL_TIMEOUT))
            )
            deadline = time.monotonic() + timeout
            stop = None
            response = None
            while True:
                stop = active_stop_event()
                if stop is not None and stop.is_set():
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    response = response_queue.get(timeout=min(0.5, remaining))
                except queue.Empty:
                    continue
                break
            if stop is not None and stop.is_set():
                # STOP WINS over a pending answer: the turn is gone, so this
                # approval is no longer a live question.  Same one-shot cleanup
                # in the ``finally`` below as the timeout/answer paths.
                return "denied"
            if response is None:
                return "timeout"
            return "approved" if response.get("approved") else "denied"
        finally:
            with _pending_requests_lock:
                _pending_security_requests.pop(request_id, None)

    # -- execute -----------------------------------------------------------

    def execute(self) -> str:
        cmd = (self.command or "").strip()

        def denied_json(
            message: str, permission_level: Optional[str], outcome: str = "denied"
        ) -> str:
            return json.dumps(
                {
                    "success": False,
                    "error": message,
                    "command": cmd,
                    "permission_level": permission_level,
                    "outcome": outcome,
                },
                default=str,
            )

        if not cmd:
            self._audit_log("deny", "empty command", cmd)
            return json.dumps(
                {
                    "success": False,
                    "error": "host_bash: empty command",
                    "permission_level": None,
                    "outcome": "error",
                },
                default=str,
            )

        # host_bash requires BOTH the effective host_bash permission grain
        # (ask/allow; default 'banned') AND the workspace operator's
        # allow_host_resources policy (workspaces/<id>/config.json, read via
        # tools.host_resource_policy).  The workspace check runs first, so a
        # workspace denial precedes the grain/approval flow; when no
        # workspace is resolvable the grain gate alone applies.
        # The grain is read ONLY from the executor-injected
        # ``effective_permissions`` (the per-call disk-authoritative merge);
        # the session-start mirror in ``session_permissions`` is never
        # consulted, so a stale session mirror can never re-open host
        # execution.  Absent / missing ``host_bash`` resolves to "banned".
        grain = (self.effective_permissions or {}).get("host_bash")
        if grain is None:
            grain = "banned"
        # The effective grant is an ENTRY MAP (``{"use": <policy>}``) in the
        # canonical profile and a legacy scalar in an older one.  It is read
        # through THE session-grant reader, so the entry map and the legacy
        # scalar resolve to ONE policy token; ``use_policy`` is the only thing
        # the gate below tests.
        use_policy = normalize_session_grant("host_bash", grain).get("use", "deny")
        # ``permission_level`` is reported as a SCALAR: a legacy value is echoed
        # untouched, an entry map as its ``use`` policy.
        grain_label = grain if isinstance(grain, str) else use_policy
        ws_id = self._workspace_id()
        if ws_id:
            try:
                from tools.host_resource_policy import workspace_allows_host_resources

                ws_ok = workspace_allows_host_resources(ws_id)
            except Exception:
                ws_ok = False
            if not ws_ok:
                msg = "Host execution is disabled for this workspace (allow_host_resources=false)"
                self._audit_log("deny", msg, cmd)
                return denied_json(msg, grain_label)
        if use_policy not in ("ask", "allow"):
            self._audit_log(
                "deny",
                f"host_bash permission level '{grain_label}' not allowed (requires ask or allow)",
                cmd,
            )
            return denied_json(
                f"host_bash permission level '{grain_label}' not allowed (requires ask or allow)",
                grain_label,
            )
        if use_policy == "ask":
            if self.is_worker_context:
                # Worker context: no interactive operator exists to answer a
                # SecurityPromptEvent, so asking would strand the request or
                # leak it to a main-session operator prompt.  Deny in-tool
                # with the same standardized worker-ask message the outer
                # gate uses for category-gated tools.
                msg = "host_bash: ask requires interactive approval; not available in worker context"
                self._audit_log("deny", msg, cmd)
                return denied_json(msg, grain_label)
            decision = self._request_approval(cmd)
            if decision == "denied":
                self._audit_log("deny", "host_bash: command rejected by user", cmd)
                return denied_json("host_bash: command rejected by user", grain_label)
            if decision == "timeout":
                self._audit_log("deny", "host_bash: security approval timed out", cmd)
                return denied_json("host_bash: security approval timed out", grain_label, outcome="approval_timeout")

        timeout = int(os.environ.get("HOST_BASH_TIMEOUT", str(HOST_BASH_TIMEOUT)))
        # Execution is delegated to the shared host port
        # (``thoughtmachine/host_port.py``), which re-checks identity, grain and
        # workspace policy, writes its own PRE/POST ``host_port_audit.jsonl``
        # trail and raises PermissionError for anything it cannot authorize.
        # This tool keeps its own independent six-field audit record on top.
        try:
            result = host_run(
                cmd,
                workspace_id=ws_id,
                session_id=self.session_id or "",
                grain="host_bash",
                shell=True,
                timeout=timeout,
                effective_permissions=self.effective_permissions,
                audit_dir=self._audit_dir(),
                # The ONE pause event, bound to this thread by the controller.
                # The PORT owns the slice loop; this tool only hands it over.
                # ``None`` when unbound -> the wait stays uninterruptible.
                pause_event=active_pause_event(),
                # The STOP event (a request to KILL), bound to this thread by
                # the controller.  A pause abandons the wait; a stop kills the
                # process group, so they are two different events.
                stop_event=active_stop_event(),
            )
            # getattr: the stop receipt is newer than the port's documented
            # field set, so a stand-in result without it still reads as
            # "not stopped" (no behaviour change on the other paths).
            # The STOPPED branch is checked BEFORE the paused one: a stopped
            # run was killed, a paused run was not, and the two must never be
            # reported as each other.
            if getattr(result, "stopped", False):
                self._audit_log("stopped", "stopped by request", cmd)
                return json.dumps(
                    {
                        "success": False,
                        "command": cmd,
                        "stdout": "",
                        "stderr": "",
                        "exit_code": result.exit_code,
                        "permission_level": grain_label,
                        "outcome": "stopped",
                        "message": STOPPED_MESSAGE,
                    },
                    default=str,
                )
            # getattr: the pause receipt is newer than the port's documented
            # field set, so a stand-in result without it still reads as
            # "not paused" (no behaviour change on the timeout/executed path).
            if getattr(result, "paused", False):
                self._audit_log("paused", "paused", cmd)
                return json.dumps(
                    {
                        "success": False,
                        "command": cmd,
                        "stdout": result.stdout or "",
                        "stderr": result.stderr or "",
                        "exit_code": None,
                        "permission_level": grain_label,
                        "outcome": "paused",
                        "message": PAUSED_MESSAGE,
                    },
                    default=str,
                )
            if result.timed_out:
                self._audit_log("timeout", f"subprocess timeout after {timeout}s", cmd)
                return json.dumps(
                    {
                        "success": False,
                        "error": f"host_bash: command timed out after {timeout}s",
                        "command": cmd,
                        "stdout": result.stdout or "",
                        "stderr": result.stderr or "",
                        "exit_code": None,
                        "permission_level": grain_label,
                        "outcome": "error",
                    },
                    default=str,
                )
            self._audit_log("allow", "", cmd)
            return json.dumps(
                {
                    "success": True,
                    "command": cmd,
                    "stdout": result.stdout or "",
                    "stderr": result.stderr or "",
                    "exit_code": result.exit_code,
                    "permission_level": grain_label,
                    "outcome": "executed",
                },
                default=str,
            )
        except PermissionError as exc:
            msg = f"host_bash: host port refused execution: {exc}"
            self._audit_log("deny", msg, cmd)
            return denied_json(msg, grain_label)
        except Exception as exc:
            self._audit_log("allow", f"execution error: {exc}", cmd)
            return json.dumps(
                {
                    "success": False,
                    "error": f"host_bash: execution error: {exc}",
                    "command": cmd,
                    "permission_level": grain_label,
                    "outcome": "error",
                },
                default=str,
            )

