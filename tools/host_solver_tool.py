# tools/host_solver_tool.py
"""Host solver adapter: run ONE declared external solver on the host, addressed
by ``job_id`` (design: ``resource_model_design_2026-12-17.md`` section 4).

A **solver** is the smallest resource the machine can host: an executable on
the host machine, declared once as a frozen :class:`SolverDefinition`, started
through the ONE sanctioned host door -- ``host_run_async`` in
``thoughtmachine/host_port.py`` -- and afterwards addressed by a ``job_id`` in
``WorkerJobRegistry`` until it completes.

What this module deliberately is NOT:

* it has NO subprocess of its own: the argv is built here, the spawn is the
  port's (``host_run_async``), so the port's fixed-order preflight, its
  ``allow_host_resources`` kill switch and its PRE/POST
  ``host_port_audit.jsonl`` trail apply unchanged;
* it has NO shell: ``shell=False`` and every argument is a declared,
  pattern-checked value, so nothing the caller sends can become a shell word;
* it has NO pause machine of its own: the pause and stop events are the
  controller's, bound to the calling thread (``active_pause_event()`` /
  ``active_stop_event()``) and threaded straight into the port's
  ``host_run_async`` pause/stop hooks.  The PORT owns the slice loop, so a
  pause ABANDONS this wait without killing the child (the job record is
  terminalised ``paused`` and flagged as possibly still running on the host)
  and a stop KILLS its process group.  The waiter's wake is the signal bus
  channel ``job:<id>:done``, published by the watcher once the record is
  terminal, never a ``time.sleep`` poll of the store.

Gating: a bare host child spends the ``host_bash`` grain, and BOTH layers are
checked here in the same order ``host_bash`` uses -- the workspace operator
policy ``allow_host_resources`` first (fail-closed), then the effective
``host_bash`` grant.  The grant must be the outright ``allow`` tier: ``ask``
is refused BY NAME by the port, which has no prompt machinery
(``thoughtmachine/host_port.py:34-43``), so there is nothing for this tool to
prompt about.

Session lifetime (the O3 rule): a solver holds no grant of its own -- the
attachment does, and :func:`release_session` kills every job attached to a
session that is over, so no host child outlives the authority that spawned it.
"""

import json
import logging
import re
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Literal, Mapping, Optional, Tuple

from pydantic import Field

from thoughtmachine.host_port import host_run_async

from .base import ToolBase
from .signal_bus import SIGNAL_BUS as signal_bus

logger = logging.getLogger(__name__)

#: The ONE placement this adapter can run.  A solver is a bare host child; the
#: containerized and host-sandboxed placements have no adapter in this module
#: and a definition declaring one is REFUSED rather than silently downgraded.
SOLVER_PLACEMENT = "host-trusted"

#: The permission grain a solver run spends.  ``host_bash`` is the only grain
#: the host port authorizes for a bare host child
#: (``thoughtmachine/host_port.py:107-129``), and it is the top tier: the port
#: refuses ``ask`` by name, so the grant must be ``allow``.
SOLVER_GRAIN = "host_bash"

#: Default deadline for one solver run, in seconds (the port's ``wait()``
#: deadline: an expired run is killed and reports ``TIMED_OUT``).
SOLVER_TIMEOUT = 300

#: Worker attribution recorded on every solver job record, so ``jobs()`` can
#: enumerate solver jobs without knowing a definition.
SOLVER_WORKER_NAME = "host_solver"

#: Slice length of the waiter's ``wait_for_change`` loop.  The registry's
#: condition variable is the wake; the slice only bounds a wake whose predicate
#: does not yet accept.  The waiter never ``time.sleep``-polls the store.
SOLVER_WAIT_SLICE_SECONDS = 0.5


class SolverArgumentError(ValueError):
    """A solver call's arguments do not satisfy its declared schema."""


@dataclass(frozen=True)
class SolverArgument:
    """One declared argument of a solver.

    ``flag`` is the argv word emitted before the value (``None`` = positional).
    ``pattern`` is a regular expression the value must FULLY match; the empty
    string means "any non-empty value".  ``required`` arguments must be
    supplied on every call.
    """

    name: str
    flag: Optional[str] = None
    pattern: str = ""
    required: bool = False


@dataclass(frozen=True)
class SolverDefinition:
    """A frozen, declared solver: the whole of what the machine may spawn.

    Nothing here is per-call except :meth:`build_argv`'s arguments: the
    executable, the placement and the grain are fixed at definition time, so a
    call can choose VALUES but never the program, the door or the authority.
    """

    kind: str
    name: str
    executable: Tuple[str, ...]
    argument_schema: Tuple[SolverArgument, ...] = ()
    placement: str = SOLVER_PLACEMENT
    grain: str = SOLVER_GRAIN
    timeout: int = SOLVER_TIMEOUT
    #: Vault credential NAMES this solver needs (the port's child env KEYS,
    #: never values).  DECLARED here -- read from the shipped ``ee_solver``
    #: resource definition -- and never resolved here: the declaration is
    #: inert, and the host port is the one that checks the ``credential``
    #: grant (``use``) and reads each entry.
    needs_credentials: Tuple[str, ...] = ()
    #: Destinations this solver may reach.  DECLARED here and never enforced
    #: here: the host-trusted placement refuses any non-empty list in the port
    #: (a host child's network is the host's).
    network_allowlist: Tuple[str, ...] = ()
    #: Channel the watcher publishes the completion wake on, for a waiter that
    #: never reads the registry.  ``None`` means the job's own
    #: ``job:<id>:done`` channel, resolved at spawn.  A declared channel is
    #: checked against the bus's scope rule BEFORE the spawn and is ADDITIVE to
    #: the ``job:<id>:done`` wake, never a replacement (D-c3).
    wake_channel: Optional[str] = None

    def build_argv(self, arguments: Optional[Mapping[str, Any]] = None) -> List[str]:
        """Return the exact argv for one call, or raise :class:`SolverArgumentError`.

        Undeclared arguments are REFUSED (no free-form pass-through), required
        ones must be present, and every supplied value must match its declared
        pattern.  The executable is always the first element; nothing here is
        ever handed to a shell.
        """
        argv: List[str] = list(self.executable)
        if not argv:
            raise SolverArgumentError("solver definition declares no executable")

        declared = {arg.name: arg for arg in self.argument_schema}
        supplied = dict(arguments or {})
        for key in supplied:
            if key not in declared:
                raise SolverArgumentError(
                    f"solver argument '{key}' is not declared by {self.kind}/{self.name}"
                )

        for arg in self.argument_schema:
            if arg.name not in supplied:
                if arg.required:
                    raise SolverArgumentError(
                        f"solver {self.kind}/{self.name} requires argument '{arg.name}'"
                    )
                continue
            text = _argument_text(arg.name, supplied[arg.name])
            if arg.pattern and re.fullmatch(arg.pattern, text) is None:
                raise SolverArgumentError(
                    f"solver argument '{arg.name}' does not match its declared "
                    f"pattern {arg.pattern!r}"
                )
            if arg.flag:
                argv.append(arg.flag)
            argv.append(text)
        return argv


def _argument_text(arg_name: str, value: Any) -> str:
    """Coerce one argument value to an argv word, refusing everything else."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise SolverArgumentError(
            f"solver argument '{arg_name}' must be a string or a number, got "
            f"{type(value).__name__}"
        )
    text = value if isinstance(value, str) else str(value)
    if "\x00" in text:
        raise SolverArgumentError(f"solver argument '{arg_name}' contains a NUL byte")
    if text == "":
        raise SolverArgumentError(f"solver argument '{arg_name}' is empty")
    return text


#: The resource definition this adapter's ONE solver is declared by.  Its
#: ``needs.credentials`` list is the solver's credential declaration (ruling
#: R1-2): it lives in the data file, not in this module.
SOLVER_RESOURCE = "ee_solver"


def _declared_needs_credentials(resource: str) -> Tuple[str, ...]:
    """The ``needs.credentials`` NAMES the shipped definition declares.

    Read through the ONE definition loader (``load_definitions``), so the
    declaration is data: a malformed ``needs`` block raises here, at IMPORT,
    rather than silently declaring nothing.  NAMES only -- nothing here reads
    the vault; whether a declared name exists is the port's CALL-TIME refusal.
    """
    from thoughtmachine.resource_definitions.loader import load_definitions

    defn = load_definitions().get(resource)
    if defn is None:
        raise ValueError(
            f"solver resource definition {resource!r} is missing from "
            "thoughtmachine/resource_definitions"
        )
    names = (defn.get("needs") or {}).get("credentials", ())
    return tuple(names)


#: The default solver: the interpreter this process already runs under, pinned
#: so a definition names an ABSOLUTE executable rather than a PATH lookup.
SOLVER_DEFINITION = SolverDefinition(
    kind="solver",
    name="python",
    executable=(sys.executable or "python3",),
    argument_schema=(
        SolverArgument(name="script", flag="-c", pattern=r"[\s\S]{1,4096}", required=True),
    ),
    timeout=SOLVER_TIMEOUT,
    needs_credentials=_declared_needs_credentials(SOLVER_RESOURCE),
)

#: The declared definitions, keyed by ``(kind, name)``.  A call names one of
#: these; there is no way to run an undeclared executable.
SOLVER_DEFINITIONS: Dict[Tuple[str, str], SolverDefinition] = {
    (SOLVER_DEFINITION.kind, SOLVER_DEFINITION.name): SOLVER_DEFINITION,
}


# ─────────────────────────────────────────────────────────────────────────────
#  Live solver jobs
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class _SolverJob:
    """One live run: the port handle plus the identity that owns it."""

    job_id: str
    kind: str
    name: str
    workspace_id: str
    session_id: str
    handle: Any
    thread: Optional[threading.Thread] = None


#: job_id -> _SolverJob for runs that have not finished yet.  An entry leaves
#: this map when the watcher sees ``handle.wait()`` return, or when
#: :func:`release_session` kills it -- whichever happens first.
_SOLVER_JOBS: Dict[str, _SolverJob] = {}
_SOLVER_JOBS_LOCK = threading.Lock()


def solver_job_registry():
    """Return the ONE job registry solver jobs are registered with (test seam)."""
    from tools.workspace.job_registry import _get_worker_job_registry

    return _get_worker_job_registry()


def _solver_envelope(definition: SolverDefinition, job_id: str, **fields: Any) -> Dict[str, Any]:
    """Build the envelope a solver job carries (both live and terminal)."""
    envelope: Dict[str, Any] = {
        "job_id": job_id,
        "kind": definition.kind,
        "name": definition.name,
        "placement": definition.placement,
        "grain": definition.grain,
    }
    envelope.update(fields)
    return envelope


def _wake_channels(definition: SolverDefinition, job_id: str) -> Tuple[str, ...]:
    """The channels the watcher publishes a job's completion wake on.

    ``job:<id>:done`` ALWAYS -- that is the wake the registry-shaped waiter
    reads -- plus the definition's declared ``wake_channel`` when it names a
    DIFFERENT one: the declared channel is additive, never a replacement
    (D-c3).
    """
    channels: List[str] = [f"job:{job_id}:done"]
    if definition.wake_channel and definition.wake_channel not in channels:
        channels.append(definition.wake_channel)
    return tuple(channels)


def _watch_solver_job(
    job_id: str,
    handle: Any,
    registry: Any,
    definition: SolverDefinition,
    workspace_id: str,
    session_id: str,
) -> None:
    """Wait for the live run, then publish the terminal envelope.

    One watcher thread per job: ``handle.wait()`` blocks on the child and
    enforces the definition's deadline (killing the process group on expiry)
    or honours the caller's pause/stop events.  A normal result is published
    through ``registry.complete()`` (outcome ``completed`` / ``stopped`` /
    ``timeout`` / ``error``); a PAUSED result is published through
    ``registry.terminalize(status="paused", work_may_still_be_running=True)``
    because the abandoned child may still be alive on the host.  The bus wake
    on ``job:<id>:done`` (and on the definition's ``wake_channel``, when it
    declares one) is published AFTER that, so a waiter it wakes can never
    read a non-terminal record for a job that has in fact finished.  The
    map entry is dropped BEFORE completion is published, so a release that
    races this moment finds the record already finished rather than killing a
    handle whose result is cached.
    """
    paused = False
    try:
        result = handle.wait()
    except Exception as exc:  # pragma: no cover - defensive
        envelope = _solver_envelope(
            definition,
            job_id,
            success=False,
            outcome="error",
            error=f"host_solver: watcher error: {exc}",
        )
    else:
        paused = bool(getattr(result, "paused", False))
        if paused:
            # A pause ABANDONS the wait without killing the child: the record
            # is terminalised ``paused`` and flagged as possibly still running
            # rather than reported as a completion.
            envelope = _solver_envelope(
                definition,
                job_id,
                success=False,
                outcome="paused",
                exit_code=None,
                timed_out=False,
                duration_ms=result.duration_ms,
                stdout="",
                stderr="",
            )
        else:
            stopped = bool(getattr(result, "stopped", False))
            envelope = _solver_envelope(
                definition,
                job_id,
                success=bool(result.ok),
                outcome=(
                    "completed"
                    if result.ok
                    else (
                        "stopped"
                        if stopped
                        else ("timeout" if result.timed_out else "error")
                    )
                ),
                exit_code=result.exit_code,
                timed_out=bool(result.timed_out),
                duration_ms=result.duration_ms,
                stdout=result.stdout or "",
                stderr=result.stderr or "",
            )
    with _SOLVER_JOBS_LOCK:
        _SOLVER_JOBS.pop(job_id, None)
    try:
        if paused:
            registry.terminalize(
                job_id,
                status="paused",
                envelope=envelope,
                work_may_still_be_running=True,
                worker_name=SOLVER_WORKER_NAME,
                session_id=session_id,
                instance_id=None,
            )
        else:
            registry.complete(
                job_id,
                envelope,
                worker_name=SOLVER_WORKER_NAME,
                session_id=session_id,
                instance_id=None,
            )
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("host_solver: could not publish completion for job %s: %s", job_id, exc)
    for channel in _wake_channels(definition, job_id):
        try:
            signal_bus.publish(
                channel,
                {"job_id": job_id, "outcome": envelope.get("outcome")},
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning(
                "host_solver: could not publish wake on %s for job %s: %s",
                channel,
                job_id,
                exc,
            )


def wait_for_solver_job(
    job_id: str,
    registry: Any = None,
    session_id: Optional[str] = None,
    timeout: Optional[float] = None,
    slice_seconds: float = SOLVER_WAIT_SLICE_SECONDS,
) -> Optional[Dict[str, Any]]:
    """Block until *job_id* reaches a terminal status; return its record.

    Waits on the signal bus channel ``job:<id>:done`` -- the wake the watcher
    publishes once the record is terminal -- and RE-READS the record after
    every wake: a timeout slice and a wake are indistinguishable on purpose,
    so the predicate decides, never the wake.  The cursor is read BEFORE the
    first record read, so a completion between the read and the block is not
    lost.  There is no ``time.sleep`` here.

    Returns the terminal record, or (on ``timeout`` or a pause) the last record
    seen (``None`` when the job is unknown) -- the caller checks ``status``.
    """
    reg = registry if registry is not None else solver_job_registry()
    from tools.cancellation import active_pause_event, active_stop_event
    from tools.workspace.job_registry import TERMINAL_STATUSES

    channel = f"job:{job_id}:done"
    cursor = signal_bus.cursor(channel)
    pause_event = active_pause_event()
    stop_event = active_stop_event()
    deadline = None if timeout is None else time.monotonic() + float(timeout)
    while True:
        record = reg.job(job_id, session_id=session_id)
        if record is not None and record.get("status") in TERMINAL_STATUSES:
            return record
        wait = float(slice_seconds)
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return record
            wait = min(wait, remaining)
        woke = signal_bus.wait(
            [channel],
            {channel: cursor},
            wait,
            pause_event=pause_event,
            stop_event=stop_event,
        )
        if woke.get("seq") is not None:
            cursor = max(cursor, int(woke["seq"]))
        if woke.get("interrupted"):
            return record


def release_session(workspace_id: Optional[str], session_id: Optional[str]) -> int:
    """Kill every live solver job attached to ONE ``(workspace_id, session_id)``.

    End-of-session teardown, the O3 lifetime rule: a solver holds no grant of
    its own, the attachment does, so when the session is over neither the host
    child nor the live-handle record may survive.  Each job is killed through
    the port handle (which kills its whole process group and writes the POST
    audit row) and its registry record is terminalised as ``stopped``.

    Returns the number of jobs released.  Never raises on an unknown identity.
    """
    if not session_id:
        return 0
    ws = workspace_id or ""
    with _SOLVER_JOBS_LOCK:
        targets = [
            entry
            for entry in _SOLVER_JOBS.values()
            if entry.session_id == session_id and (not ws or entry.workspace_id == ws)
        ]
        for entry in targets:
            _SOLVER_JOBS.pop(entry.job_id, None)
    if not targets:
        return 0

    registry = solver_job_registry()
    for entry in targets:
        try:
            entry.handle.kill()
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("host_solver: kill failed for job %s: %s", entry.job_id, exc)
        try:
            registry.terminalize(
                entry.job_id,
                status="stopped",
                envelope={
                    "success": False,
                    "job_id": entry.job_id,
                    "kind": entry.kind,
                    "name": entry.name,
                    "outcome": "stopped",
                    "message": "the solver was killed when its session was released",
                },
                worker_name=SOLVER_WORKER_NAME,
                session_id=entry.session_id,
                instance_id=None,
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("host_solver: could not terminalise job %s: %s", entry.job_id, exc)
    return len(targets)


# ─────────────────────────────────────────────────────────────────────────────
#  The tool
# ─────────────────────────────────────────────────────────────────────────────


class HostSolverTool(ToolBase):
    """Start one declared host solver and answer with its ``job_id``."""

    # Stable tool identifier: matches the internal ``tool`` Literal and is used
    # in LLM schemas, preset lists and the /api/tools endpoint.
    name: ClassVar[str] = "host_solver"

    tool: Literal["host_solver"] = "host_solver"
    kind: str = Field(
        default=SOLVER_DEFINITION.kind,
        description="Resource kind of the solver to run (must match a declared definition).",
    )
    solver_name: str = Field(
        default=SOLVER_DEFINITION.name,
        description="Resource name of the solver within its kind (must match a declared definition).",
    )
    arguments: Dict[str, Any] = Field(
        default_factory=dict,
        description="Argument values for the solver's declared argument schema.",
    )

    # Outer-gate categories: a solver run spends the ``ee_solver`` resource's
    # OWN entry ``use`` (it no longer borrows ``host_bash``).  The entry part is
    # mandatory: the gate's vocab layer refuses any requirement lacking ``":"``.
    required_categories: ClassVar[List[str]] = ["ee_solver:use"]

    # -- helpers -----------------------------------------------------------

    def _audit_dir(self) -> Optional[Path]:
        """Return the directory the host port's own audit trail is written to.

        ``None`` means "unresolvable": the port then falls back to its own
        default.  Never raises.
        """
        try:
            log_dir = (self.agent_config or {}).get("log_dir")
            if log_dir:
                return Path(log_dir).expanduser()
            from agent._log_root import get_log_root

            root = get_log_root()
            return Path(root).expanduser() if root is not None else None
        except (OSError, TypeError, ValueError, ImportError):
            return None

    def _workspace_id(self) -> str:
        """Best-effort workspace id for the policy gate and audit ('' when unknown).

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

    def _resolve(self, workspace_id: str):
        """Resolve this call's definition through the resource scope ladder.

        The ladder is global definition -> workspace import -> pinned revision
        (``tools.resource_registry``); it returns the definition plus the import
        reference, or a typed refusal naming the layer that refused.
        """
        from tools.resource_registry import resolve_resource

        return resolve_resource(workspace_id, self.kind, self.solver_name)

    # -- execute -----------------------------------------------------------

    def execute(self) -> str:
        def refused(message: str, grain: Optional[str], outcome: str = "denied") -> str:
            return json.dumps(
                {
                    "success": False,
                    "error": message,
                    "kind": self.kind,
                    "name": self.solver_name,
                    "placement": SOLVER_PLACEMENT,
                    "permission_level": grain,
                    "outcome": outcome,
                },
                default=str,
            )

        from tools.resource_registry import LAYER_GLOBAL_DEFINITION, ResourceRefusal

        # The scope ladder, read at the moment of use: the global definition,
        # then this workspace's import of it, then the revision the import
        # pinned.  Every refusal lands here, BEFORE any spawn.
        ws_id = self._workspace_id()
        resolved = self._resolve(ws_id)
        if isinstance(resolved, ResourceRefusal):
            if resolved.layer == LAYER_GLOBAL_DEFINITION:
                message = (
                    f"host_solver: unknown solver '{self.kind}/{self.solver_name}' "
                    f"(refused by the {resolved.layer} layer)"
                )
            else:
                message = f"host_solver: {resolved.message}"
            return refused(message, None, outcome="error")
        definition = resolved.definition
        if definition.placement != SOLVER_PLACEMENT:
            return refused(
                f"host_solver: solver '{definition.kind}/{definition.name}' declares placement "
                f"'{definition.placement}'; this adapter runs only '{SOLVER_PLACEMENT}'",
                None,
                outcome="error",
            )
        if definition.network_allowlist:
            # Mirror of the host port's own check (10): the placement layer is
            # where a host child has the host's network, so a per-destination
            # list is refused by name here too rather than being dropped.
            return refused(
                f"network_allowlist {list(definition.network_allowlist)!r} is refused by the "
                "host-trusted placement layer: a host child's network is the host's and this "
                "placement has no per-destination control",
                None,
                outcome="error",
            )
        if definition.wake_channel:
            # The wake channel is a channel this bus can order, or it is
            # refused BY NAME before any spawn: a channel the caller invented
            # is not a scope (D-b3), a controller-owned session channel may
            # not be published by a tool, and a job's own ``job:<id>:done``
            # wake belongs to its watcher rather than to a declaration.
            from tools.signal_bus import channel_scope_refusal

            wake_refusal = channel_scope_refusal(
                definition.wake_channel,
                session_id=self.session_id,
                publish=True,
            )
            if wake_refusal is not None:
                return refused(wake_refusal, None, outcome="error")
        if definition.grain != SOLVER_GRAIN:
            return refused(
                f"host_solver: solver '{definition.kind}/{definition.name}' declares grain "
                f"'{definition.grain}'; this adapter spends only '{SOLVER_GRAIN}'",
                None,
                outcome="error",
            )

        # Both gate layers, in host_bash's order: the workspace operator
        # policy first (fail-closed), then the effective host_bash grant --
        # read ONLY from the executor-injected ``effective_permissions`` (the
        # per-call disk-authoritative merge), never from the session-start
        # mirror in ``session_permissions``.  Absent resolves to "banned".
        grain = (self.effective_permissions or {}).get(SOLVER_GRAIN)
        if grain is None:
            grain = "banned"
        # The stored grant is an ENTRY MAP (``{"use": <policy>}``) in the
        # canonical profile and a legacy scalar in an older one.  The ONE
        # session-grant reader folds BOTH onto the entry map, and the policy it
        # decides is what gates -- never a truthiness test on the raw value (a
        # non-empty entry map is truthy even when its only entry is ``deny``).
        try:
            from security.resource_catalog import normalize_session_grant

            use_policy = normalize_session_grant(SOLVER_GRAIN, grain).get("use", "deny")
        except Exception:
            use_policy = "deny"
        # A refusal reports a READABLE LEVEL LABEL, never a mapping: a legacy
        # scalar is echoed as it was stored, an entry map reports its policy.
        grain_label = grain if isinstance(grain, str) else use_policy
        if ws_id:
            try:
                from tools.host_resource_policy import workspace_allows_host_resources

                ws_ok = workspace_allows_host_resources(ws_id)
            except Exception:
                ws_ok = False
            if not ws_ok:
                return refused(
                    "Host execution is disabled for this workspace (allow_host_resources=false)",
                    grain_label,
                )
        if use_policy != "allow":
            return refused(
                f"host_solver permission level '{grain_label}' not allowed (requires allow)",
                grain_label,
            )

        try:
            argv = definition.build_argv(self.arguments)
        except SolverArgumentError as exc:
            return refused(f"host_solver: {exc}", grain_label, outcome="error")

        session_id = self.session_id or ""
        job_id = str(uuid.uuid4())
        try:
            # The ONE host door.  The pause and stop events are the
            # controller's (bound to this thread) and are threaded straight
            # into the port's hooks: the PORT owns the slice loop, the kill
            # switch, the cwd/argv checks and the PRE/POST audit trail.  None
            # is invented here.
            from tools.cancellation import active_pause_event, active_stop_event

            handle = host_run_async(
                argv,
                workspace_id=ws_id,
                session_id=session_id,
                grain=definition.grain,
                shell=False,
                timeout=definition.timeout,
                effective_permissions=self.effective_permissions,
                # NO stream is piped: nobody reads a solver's output (the
                # async result's stdout/stderr are "" either way), and a
                # chatty solver would block on a full ~64 KiB pipe forever.
                stdio="discard",
                audit_dir=self._audit_dir(),
                credential_ref=definition.needs_credentials,
                network_allowlist=definition.network_allowlist,
                pause_event=active_pause_event(),
                stop_event=active_stop_event(),
            )
        except PermissionError as exc:
            return refused(f"host_solver: host port refused execution: {exc}", grain_label)
        except Exception as exc:
            return refused(f"host_solver: execution error: {exc}", grain_label, outcome="error")

        registry = solver_job_registry()
        registry.register(job_id, SOLVER_WORKER_NAME, session_id=session_id)
        entry = _SolverJob(
            job_id=job_id,
            kind=definition.kind,
            name=definition.name,
            workspace_id=ws_id,
            session_id=session_id,
            handle=handle,
        )
        watcher = threading.Thread(
            target=_watch_solver_job,
            args=(job_id, handle, registry, definition, ws_id, session_id),
            name=f"host-solver-{job_id[:8]}",
            daemon=True,
        )
        entry.thread = watcher
        with _SOLVER_JOBS_LOCK:
            _SOLVER_JOBS[job_id] = entry
        watcher.start()

        return json.dumps(
            {
                "success": True,
                "job_id": job_id,
                "kind": definition.kind,
                "name": definition.name,
                "placement": definition.placement,
                "grain": definition.grain,
                "argv": argv,
                "timeout": definition.timeout,
                "permission_level": grain_label,
                "wake_channel": definition.wake_channel or f"job:{job_id}:done",
                "outcome": "started",
                # The handle verbs this run is driven by.  The caller does not
                # hold the handle: it addresses the run by ``job_id`` (the
                # watcher polls/waits on its behalf) and a session close kills
                # it through ``release_session``.
                "handle_verbs": ["poll", "wait", "kill"],
                "message": "the solver is running on the host; address it by job_id",
            },
            default=str,
        )
