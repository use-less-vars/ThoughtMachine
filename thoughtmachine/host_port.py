"""host_port.py — an audited host-execution port for ThoughtMachine.

``host_run()`` is *a* door to the host process surface, **not the only one**.
The tree has seven doors, in three kinds, and they do not carry the same
guarantees.  Each caller of this port names the permission *grain* (a
resource-catalog category) it is spending, and the port re-checks identity,
the workspace operator kill switch, the effective grant, credential-shaped
env, cwd containment and argv typing -- in that fixed order -- before
anything is spawned.

The inventory below is normative.  ``tests/test_host_execution_door_inventory.py``
parses it (``INVENTORY | <kind> | <module path> | <reason>``, one line each) and
fails if it drifts from the code in EITHER direction -- a new door that is not
listed here, or a line here that no longer describes a door.

    INVENTORY | gated chokepoint | thoughtmachine/host_port.py | host_run(): identity, kill switch, effective grant, credential-shaped env strip, cwd containment, argv typing, fail-closed PRE/POST host_port_audit.jsonl
    INVENTORY | gated chokepoint | security/sandboxed_execution.py | SandboxedExecution.run(): its own permission / argument-metacharacter / timeout policy; it does NOT call host_run(), so the kill switch, cwd containment and host_port audit trail do not apply on that path
    INVENTORY | fixed argv internal | tools/ci_read_tool.py | git remote get-url, fixed argv, behind workspace_allows_host_resources (fail-closed)
    INVENTORY | fixed argv internal | tools/crash_forensics.py | sysctl -n kern.boottime probe, fixed argv, timeout, failure means unmeasurable
    INVENTORY | fixed argv internal | tools/workspace/worker_execution.py | docker exec <container> kill <pid>, fixed argv, ungated, exceptions swallowed to a warning
    INVENTORY | fixed argv internal | thoughtmachine/doctor.py | `thoughtmachine doctor` self-check probes (python3 / docker) through a local _run() helper
    INVENTORY | fixed argv internal | infra/containers/executor.py | git show HEAD:requirements.txt while staging a build context, cwd set, no timeout

Spawn surface deliberately OUTSIDE that inventory, named rather than papered
over: the top-level launch scripts (``start_windows.py``), ``web_ui/backend/server.py``
and the hand-run ``mcp_examples/test_client.py``.  ``tools/host_bash_tool.py``,
``tools/workspace/worktree_defaults.py``, ``tools/kb_schema.py`` and
``tools/mcp_client.py`` are CALLERS of this port, not doors: their
``shell=True`` / ``grain=`` / ``client_type=`` keywords are arguments to
``host_run()`` / ``host_run_async()``, which is the only place that reaches the
spawn.  ``tools/mcp_client.py`` migrated here: its MCP stdio child is spent
through ``host_run_async(grain='mcp', client_type='mcp')``.  ``host_run_async()``
takes the SAME optional ``pause_event`` / ``stop_event`` pause/stop hooks as
``host_run()``.

Why this port refuses ``host_bash`` levels other than ``allow``
---------------------------------------------------------------
``tools.host_bash_tool`` may prompt: it has an event bus, a pending-request
queue and an interactive user, so it can honour a session ``host_bash`` grant of
``ask`` by asking for approval (and it keeps its own approval flow and its own
``_audit_log`` -- a separate trail that this port must not merge into).  This
port has none of that machinery, so an ``ask`` grant is *not* something it can
discharge: the only value it can accept for ``host_bash`` is ``allow``.  That is
why ``AUTHORIZED_VALUES["host_bash"] == {"allow"}`` and why an ``ask`` or
``banned`` grant is refused by name instead of silently downgraded.

Layering
--------
This module imports ``subprocess`` -- one of several modules that do (see the
inventory above) -- and imports **nothing** from ``tools/``.  Its collaborating
imports are:

* vault root seam: ``thoughtmachine.vault.vault_root`` (honours
  ``THOUGHTMACHINE_VAULT_ROOT``),
* identity: ``session.session_registry.SessionRegistry.get_default()``,
* permission resolution: ``thoughtmachine.security.SessionPermissions`` +
  ``security.security_gate.get_workspace_capabilities`` and
  ``security.security_gate.get_effective_permissions``,
* log-root seam for the audit trail: ``agent._log_root.get_log_root``.

The last three are imported lazily (inside their helpers) so that importing this
module never drags the security stack into a process that merely wants the
``HostRunResult`` shape.

Audit trail
-----------
One JSONL file, ``host_port_audit.jsonl``, written under the first of: the
explicit ``audit_dir`` argument, ``$HOST_PORT_AUDIT_DIR``, the vault log root.
Auditing **fails closed** -- *no log, no action*: an unresolvable or unwritable
audit location refuses the call (``PermissionError``) and nothing is executed.
If the POST line cannot be written after the command ran, the call raises
:class:`HostAuditUnavailable` saying so rather than returning a silent result.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional, Tuple, Union

from thoughtmachine.validation import CREDENTIAL_NAME_RE
from thoughtmachine.vault import vault_root

__all__ = [
    "AUTHORIZED_VALUES",
    "CREDENTIAL_SHAPED",
    "HostAuditUnavailable",
    "HostRunHandle",
    "HostRunResult",
    "host_run",
    "host_run_async",
    "register_user_resource_grain",
    "unregister_user_resource_grain",
]


#: Permission grains this port can discharge, mapped to the effective-grant
#: values that authorize them.  ``grain`` is a CATEGORY NAME (a key of this
#: mapping, i.e. a ``security/resource_catalog.py`` resource) -- never a
#: ``"category:value"`` pair.  ``network`` deliberately has no ``full`` level
#: (``full`` is mcp vocabulary); ``RESOURCE_CATALOG["network"]`` is
#: ``banned|ask|write|outbound``.
AUTHORIZED_VALUES: Dict[str, frozenset] = {
    # The port cannot prompt (no event bus, no pending-request queue, no
    # interactive user), so a session ``ask`` grant has nowhere to go: only an
    # outright ``allow`` authorizes a host_bash call here.
    "host_bash": frozenset({"allow"}),
    "mcp": frozenset({"connect", "full"}),
    "network": frozenset({"outbound", "write"}),
    # ``git`` is the one host git call the runtime itself makes: the
    # per-session bootstrap ``git worktree add --detach`` in
    # ``tools/workspace/worktree_defaults.py``.  Without this row that call was
    # refused at step 1 as an UNKNOWN grain, so every worker spawn fell back to
    # the workspace root and the whole per-session worktree feature was dead
    # while logging an "unknown permission grain" warning each time.
    #
    # Only the WRITE tier is accepted, deliberately.  The port cannot see the
    # subcommand, so accepting ``read`` here would let a read-only git session
    # spend this grain on an arbitrary host git subcommand -- the exact
    # careless-caller hole step 1 exists to close.  ``write_on_feature_branch``
    # ranks at the write tier (its restriction is enforced tool-side at commit
    # time), and ``ask`` is excluded for the same reason as ``host_bash``: the
    # port cannot prompt.
    "git": frozenset({"write", "write_on_feature_branch"}),
}

#: The canonical ENTRY each grain's authorization is READ FROM (design §4:
#: entries are independent -- no entry implies another).  A grain authorizes
#: only when one of its listed entries carries the ``allow`` policy, read
#: through the ONE session-grant reader
#: (:func:`security.resource_catalog.normalize_session_grant`), so the entry
#: map (``{"use": "allow"}``), the legacy scalar (``"allow"``) and the boolean
#: spelling agree BY CONSTRUCTION.  ``ask`` never authorizes here (this port
#: cannot prompt); ``deny`` / an absent entry / an unreadable value refuses.
AUTHORIZED_ENTRIES: Dict[str, frozenset] = {
    "host_bash": frozenset({"use"}),
    # ``connect`` is the entry both legacy tiers (``connect`` / ``full``)
    # granted; ``call`` alone never authorized the port.
    "mcp": frozenset({"connect"}),
    "network": frozenset({"use"}),
    # The port's one host git call is a WRITE: the write-tier entries are the
    # feature-branch commit and the any-branch commit.
    "git": frozenset({"commit_on_feature_branches", "commit_all_branches"}),
}


def register_user_resource_grain(name: str, entries) -> None:
    """Register a USER-RESOURCE grain with every table the port reads.

    Every table that must agree before a ``grain`` can be admitted here is
    written in this one place:

    * ``security.resource_catalog`` gains the grain's VERB vocabulary
      (``ENTRY_VOCAB`` / ``_DENY_ENTRIES`` / ``USER_RESOURCE_GRAINS``), so its
      grant can be stored and read back as an entry map;
    * :data:`AUTHORIZED_VALUES` gains the grain -- ``{"allow"}``, for the same
      reason ``host_bash`` has that row: this port cannot prompt, so only an
      outright ``allow`` on one of the grain's entries authorizes it;
    * :data:`AUTHORIZED_ENTRIES` gains the grain's verbs, the entries whose
      ``allow`` policy is READ at check (5);
    * ``security.security_gate._WORKSPACE_RESOURCE_MAP`` gains the identity
      row, so a workspace ceiling naming the grain can be evaluated instead of
      denying every grain (the gate's ``_ceiling_keys()`` reads the map).

    Every table is populated only AFTER the catalog call has accepted the name
    and vocabulary, so a refused registration leaves nothing behind.  The
    security stack is imported lazily inside the function, as everywhere else
    in this module, to keep the import graph acyclic.
    """
    from security import resource_catalog

    resource_catalog.register_user_resource_grain(name, entries)
    AUTHORIZED_VALUES[name] = frozenset({"allow"})
    AUTHORIZED_ENTRIES[name] = frozenset(
        resource_catalog.USER_RESOURCE_GRAINS[name]
    )
    from security import security_gate

    security_gate._WORKSPACE_RESOURCE_MAP[name] = name


def unregister_user_resource_grain(name: str) -> None:
    """Undo :func:`register_user_resource_grain` in every table (idempotent)."""
    AUTHORIZED_VALUES.pop(name, None)
    AUTHORIZED_ENTRIES.pop(name, None)
    from security import resource_catalog

    resource_catalog.unregister_user_resource_grain(name)
    from security import security_gate

    security_gate._WORKSPACE_RESOURCE_MAP.pop(name, None)

#: Env keys that look credential-shaped.  Check (7) refuses a CALLER-SUPPLIED
#: key matching this pattern unless ``credential_inject=True``; inherited keys
#: are stripped from the child environment under the same flag (W3a, the F-A
#: closure: ``os.environ.copy()`` used to forward them unscanned).
#:
#: The alternatives are SEGMENT-anchored (``(?:^|_)`` ... ``(?:_|$)``) on
#: purpose.  The first cut was the unanchored
#: ``(TOKEN|SECRET|PASSWORD|KEY|PAT|CREDENTIAL)``: its substring semantics made
#: ``PAT`` match ``PATH`` (also ``PYTHONPATH``, ``HOMEPATH``, ``PATHEXT``) and
#: ``KEY`` match any ``*KEY*`` word (``KEYBOARD_LAYOUT``), so the strip
#: silently deleted ``PATH`` from every child environment.  Anchoring to the
#: ``_``/string boundary keeps the real shapes (``GITHUB_TOKEN``,
#: ``X_API_KEY``, ``GITHUB_PAT``) without those false positives.  The trailing
#: ``S?`` is load-bearing as well: it keeps the plural ``CREDENTIALS`` matching
#: (``GOOGLE_APPLICATION_CREDENTIALS``, ``CREDENTIALS_DIR``).
CREDENTIAL_SHAPED = re.compile(
    r"(?:^|_)(?:TOKEN|SECRET|PASSWORD|KEY|PAT|CREDENTIAL)S?(?:_|$)", re.I
)

#: Audit trail filename (documented contract; the tests pin it).
AUDIT_FILENAME = "host_port_audit.jsonl"

#: Env var naming an audit directory when no explicit ``audit_dir`` is passed.
AUDIT_DIR_ENV = "HOST_PORT_AUDIT_DIR"

#: Grace period between SIGTERM and SIGKILL of a timed-out process group.
_KILL_GRACE_SECONDS = 5.0

#: Exit code reported for a timed-out call.
TIMEOUT_EXIT_CODE = -9

#: Slice length of the pause-aware wait of BOTH doors -- :func:`host_run`'s
#: ``communicate`` slice loop and :meth:`HostRunHandle.wait`'s ``proc.wait``
#: slice loop (0.5 s, matching ``infra/container_manager.py``'s
#: ``_WAIT_SLICE_SECONDS``).  A pause request raised while the port is waiting
#: is therefore observed within one slice.  Only used when the caller supplies
#: a ``pause_event`` or a ``stop_event``; without either the wait stays the
#: single uninterruptible ``communicate(timeout=timeout)`` /
#: ``proc.wait(timeout=budget)``.
PAUSE_SLICE_SECONDS = 0.5


# ═══════════════════════════════════════════════════════════════════════════
#  Result / handle types
# ═══════════════════════════════════════════════════════════════════════════


@dataclass
class HostRunResult:
    """Outcome of one :func:`host_run` call.

    ``grain`` records which permission grain was spent.  ``ok`` is the single
    success predicate: a clean exit AND no timeout AND no pause (a timed-out
    call reports ``exit_code == -9``, which must never be mistaken for success).

    ``paused`` is ``True`` only for the pause receipt: the wait was abandoned
    because the caller's ``pause_event`` was set.  A paused run has NO exit
    status to report -- the child was NOT killed and is still running -- so
    ``exit_code`` is ``None``.  It is typed ``Optional[int]`` for exactly that
    case: ``None`` is not a success and must never be read as one.

    ``stopped`` is ``True`` only for the stop receipt: the wait was abandoned
    because the CALLER asked to stop (``stop_event`` was set), and the child's
    process group WAS terminated -- SIGTERM, then SIGKILL after
    :data:`_KILL_GRACE_SECONDS` -- at the requester's command.  It is NOT a
    timeout and NOT a pause: ``timed_out`` stays ``False``, ``paused`` stays
    ``False``, and ``exit_code`` is the child's real exit status.
    """

    exit_code: Optional[int]
    stdout: str
    stderr: str
    duration_ms: int
    timed_out: bool
    argv: List[str]
    grain: str
    #: ``True`` when the wait was abandoned on a pause request (never a kill).
    paused: bool = False
    #: ``True`` when the caller's stop request killed the child's process group.
    stopped: bool = False

    @property
    def ok(self) -> bool:
        """``True`` only for a completed run whose exit status was 0."""
        return (
            self.exit_code == 0
            and not self.timed_out
            and not self.paused
            and not self.stopped
        )


class HostRunHandle:
    """Handle for a LIVE host run started by :func:`host_run_async`.

    The child is spawned with ``start_new_session=True``, so its process group
    id equals its pid and :meth:`kill` reaches grandchildren the child
    backgrounded -- the same guarantee :func:`host_run` gets.

    ``stdin`` / ``stdout`` / ``stderr`` are the child's own live text streams
    (``stdin`` writable, ``stdout`` / ``stderr`` readable).  They are surfaced
    for a long-lived child whose protocol runs over them -- a stdio MCP client
    drives its JSON lines there -- and this handle NEVER reads or closes them,
    so ``HostRunResult.stdout`` / ``.stderr`` on an async result are empty
    strings: the streams are the pipes, not a captured buffer.

    A stream the caller asked NOT to be piped (``stdio=`` on
    :func:`host_run_async`) is ``None`` here, exactly as ``subprocess.Popen``
    leaves it when that stream was pointed at ``DEVNULL``.  This is how a
    chatty child is kept from blocking: a pipe nobody reads fills at ~64 KiB
    and the CHILD blocks in ``write()`` forever, so a stream the caller will
    not read is not piped at all.

    :meth:`poll`, :meth:`wait` and :meth:`kill` all converge on one
    finalisation: whichever of them first observes the child finished writes
    the POST audit row (exactly once) and caches the result, and
    ``duration_ms`` is measured from the PRE audit row.

    :meth:`wait` takes the same optional ``pause_event`` / ``stop_event``
    pause/stop hooks :func:`host_run` takes, supplied to :func:`host_run_async`
    at start, and observes them in a slice loop of at most
    :data:`PAUSE_SLICE_SECONDS`.  A STOP kills the process group; a PAUSE NEVER
    does -- the child is left running on the host and the result reports
    ``paused=True`` / ``exit_code=None``, and it is :meth:`kill` that actually
    kills a paused child afterwards.
    """

    def __init__(
        self,
        proc: "subprocess.Popen[str]",
        *,
        argv: List[str],
        grain: str,
        workspace_id: str,
        session_id: str,
        timeout: Optional[float],
        audit_dir: Any,
        started: float,
        pause_event: Optional[threading.Event] = None,
        stop_event: Optional[threading.Event] = None,
        resource_call: Optional[Mapping[str, str]] = None,
    ) -> None:
        self._proc = proc
        self._argv = argv
        self._grain = grain
        self._workspace_id = workspace_id
        self._session_id = session_id
        self._timeout = timeout
        self._audit_dir = audit_dir
        self._started = started
        #: The caller's pause / stop hooks (normal polarity: cleared = running,
        #: set = requested).  This handle never sets or clears either of them.
        self._pause_event = pause_event
        self._stop_event = stop_event
        #: The resource-call audit fields, stamped onto this run's POST row.
        self._resource_call = resource_call
        self._result: Optional[HostRunResult] = None
        #: The child's live text streams; the caller owns them.  Each is
        #: ``None`` when that stream was not piped (``stdio=`` on
        #: :func:`host_run_async`).
        self.stdin = proc.stdin
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    def poll(self) -> Optional["HostRunResult"]:
        """Return the result if the child has exited, else ``None``.

        Non-blocking, following the ``Popen.poll()`` convention: a long-lived
        child is normally still running, and a caller's reader loop asks this
        to decide whether the child is alive.
        """
        if self._result is not None:
            return self._result
        if self._proc.poll() is None:
            return None
        return self._finalise(self._proc.returncode, timed_out=False)

    def wait(self, timeout: Optional[float] = None) -> "HostRunResult":
        """Block until the child exits; kill the group if the deadline passes.

        ``timeout=None`` uses the ``timeout`` this run was started with.  When
        the deadline expires the whole process group gets SIGTERM, then SIGKILL
        after :data:`_KILL_GRACE_SECONDS`, and the result reports
        ``exit_code == TIMEOUT_EXIT_CODE`` / ``timed_out=True`` -- exactly what
        the synchronous :func:`host_run` reports.

        When the run was started with a ``pause_event`` or a ``stop_event`` the
        wait is the SAME slice loop :func:`host_run` runs -- the same deadline,
        sliced so a request is observed within at most
        :data:`PAUSE_SLICE_SECONDS`, checked between slices in this order:

        1. ``stop_event`` set -- the caller asked to stop: the process group
           gets SIGTERM, then SIGKILL after :data:`_KILL_GRACE_SECONDS`, and the
           result reports ``stopped=True`` / ``timed_out=False`` with the
           child's real exit status (ONE POST row carrying ``"stopped": true``).
        2. ``pause_event`` set -- the wait is abandoned and the result reports
           ``paused=True`` / ``timed_out=False`` / ``exit_code=None`` (ONE POST
           row carrying ``"paused": true``).  **Pause NEVER kills**: the child
           is NOT signalled and keeps running on the host, and its live pipes
           are NOT drained here (they are the caller's, unlike the sync path's
           background reaper).
        3. deadline passed -- the unchanged timeout path (``timed_out=True``,
           ``exit_code == TIMEOUT_EXIT_CODE``).

        A stop is checked BEFORE a pause, so a stop wins when both are set.
        With NEITHER event supplied the wait is the historical single
        ``self._proc.wait(timeout=budget)``.
        """
        if self._result is not None:
            return self._result
        budget = self._timeout if timeout is None else timeout
        if self._pause_event is None and self._stop_event is None:
            # No pause/stop hook: the historical wait, unchanged.
            try:
                returncode = self._proc.wait(timeout=budget)
            except subprocess.TimeoutExpired:
                self._kill_group()
                return self._finalise(
                    TIMEOUT_EXIT_CODE,
                    timed_out=True,
                    duration_ms=int(budget * 1000),
                )
            return self._finalise(returncode, timed_out=False)
        # The handle owns the slice loop, exactly like host_run's: STOP first,
        # then PAUSE (which never kills), then the deadline.
        deadline = None if budget is None else time.monotonic() + budget
        while True:
            if self._stop_event is not None and self._stop_event.is_set():
                # STOP WINS: the caller asked for the child to be killed.
                self._kill_group()
                return self._finalise(
                    self._proc.returncode, timed_out=False, stopped=True
                )
            if self._pause_event is not None and self._pause_event.is_set():
                # PAUSE NEVER KILLS: the child is left running on the host.
                return self._finalise(None, timed_out=False, paused=True)
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                self._kill_group()
                return self._finalise(
                    TIMEOUT_EXIT_CODE,
                    timed_out=True,
                    duration_ms=int(budget * 1000),
                )
            slice_seconds = (
                PAUSE_SLICE_SECONDS
                if remaining is None
                else min(PAUSE_SLICE_SECONDS, remaining)
            )
            try:
                returncode = self._proc.wait(timeout=slice_seconds)
            except subprocess.TimeoutExpired:
                continue
            return self._finalise(returncode, timed_out=False)

    def kill(self) -> None:
        """Kill the whole process group now (SIGTERM, then SIGKILL after grace).

        Idempotent: a run that already finished is left alone -- its result and
        its POST audit row are already recorded.  The child's death is finalised
        here, so a caller that kills and never waits still gets its POST row.

        ONE exception: a handle whose cached result is a PAUSE receipt
        (``paused=True``) -- a pause left that child ALIVE -- still signals its
        process group and reaps it, because killing the paused child is the
        whole point of calling ``kill()`` there.  NO second POST row is written:
        the paused row already stands as this run's ONE POST line.
        """
        if self._result is not None:
            if not self._result.paused:
                return
            # A pause left the child running: kill and reap it, but write NO
            # second POST row (the paused row stands).
            self._kill_group()
            return
        self._kill_group()
        self._finalise(self._proc.returncode, timed_out=False)

    def _kill_group(self) -> None:
        """SIGTERM the process group, then SIGKILL after grace, and reap."""
        _signal_group(self._proc, signal.SIGTERM)
        try:
            self._proc.wait(timeout=_KILL_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            _signal_group(self._proc, signal.SIGKILL)
            self._proc.wait()

    def _finalise(
        self,
        exit_code: Optional[int],
        *,
        timed_out: bool,
        duration_ms: Optional[int] = None,
        paused: bool = False,
        stopped: bool = False,
    ) -> "HostRunResult":
        """Write the POST audit row once and cache the result."""
        if self._result is not None:
            return self._result
        if duration_ms is None:
            duration_ms = int((time.monotonic() - self._started) * 1000)
        post_record: Dict[str, Any] = {
            "timestamp": _timestamp(),
            "event": "post",
            "workspace_id": self._workspace_id,
            "session_id": self._session_id,
            "grain": self._grain,
            "argv": list(self._argv),
            "exit_code": exit_code,
            "duration_ms": duration_ms,
        }
        _stamp_resource_call(post_record, self._resource_call)
        if paused:
            # Explicit marker: this row records an ABANDONED wait, not a
            # finished command.  Only the pause path adds it, so the historical
            # POST field set is unchanged for every other outcome.
            post_record["paused"] = True
        if stopped:
            # A different marker from ``paused``: a stopped row never carries
            # ``paused``, and a paused row never carries ``stopped``.
            post_record["stopped"] = True
        _write_audit_after_run(self._audit_dir, post_record)
        self._result = HostRunResult(
            exit_code=exit_code,
            stdout="",
            stderr="",
            duration_ms=duration_ms,
            timed_out=timed_out,
            argv=list(self._argv),
            grain=self._grain,
            paused=paused,
            stopped=stopped,
        )
        return self._result


# ═══════════════════════════════════════════════════════════════════════════
#  Small helpers: time, workspace config, audit
# ═══════════════════════════════════════════════════════════════════════════


def _timestamp() -> str:
    """Return the current UTC time as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _workspace_config(workspace_id: str) -> dict:
    """Return ``<vault>/workspaces/<id>/config.json`` as a dict, else ``{}``.

    One read serves two keys (the ``allow_host_resources`` kill switch and the
    ``root`` used for cwd containment), so the two can never disagree.  Never
    raises: a missing/undecodable/non-dict config is an empty dict, i.e. the
    fail-closed answer for both keys.
    """
    try:
        path = Path(vault_root()) / "workspaces" / str(workspace_id) / "config.json"
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _workspace_root(config: Mapping) -> Optional[str]:
    """Return the real path of the workspace ``root`` key, or ``None``."""
    raw = config.get("root")
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return os.path.realpath(raw)
    except (OSError, ValueError):
        return None


class HostAuditUnavailable(RuntimeError):
    """A host call that cannot be audited must not run unnoticed.

    Raised by :func:`_write_audit` when no audit destination resolves or the
    line cannot be written.  Before the command runs it is converted to
    ``PermissionError`` (the call is refused); after the command ran it is
    re-raised with the fact that the command had already run.
    """


def _audit_path(audit_dir: Any) -> Optional[Path]:
    """Resolve the audit file path, or ``None`` when auditing is unavailable."""
    directory: Optional[Path] = None
    if audit_dir is not None:
        try:
            directory = Path(os.fspath(audit_dir))
        except (TypeError, ValueError):
            directory = None
    if directory is None:
        env_dir = os.environ.get(AUDIT_DIR_ENV)
        if env_dir:
            directory = Path(env_dir)
    if directory is None:
        try:
            from agent._log_root import get_log_root

            root = get_log_root()
            if root is not None:
                directory = Path(os.fspath(root))
        except Exception:  # pragma: no cover - import/environment dependent
            directory = None
    if directory is None:
        return None
    return directory / AUDIT_FILENAME


def _write_audit(audit_dir: Any, record: Dict[str, Any]) -> None:
    """Append one JSON line to the audit trail.  Raises :class:`HostAuditUnavailable`.

    Fail-closed contract ("no log, no action"): both failure modes raise
    instead of being swallowed --

    * no audit destination resolves at all, or
    * the destination resolves but the line cannot be written.

    What that means is the caller's decision: before the command runs the
    failure refuses the call (:func:`_write_audit_or_refuse`); after the
    command ran it is re-raised naming the result that could not be recorded
    (:func:`_write_audit_after_run`).
    """
    event = record.get("event")
    subject = record.get("argv", record.get("reason", ""))
    path = _audit_path(audit_dir)
    if path is None:
        raise HostAuditUnavailable(
            f"cannot audit the {event!r} host call for {subject!r}: no audit "
            "destination resolved (pass audit_dir, set "
            f"${AUDIT_DIR_ENV}, or configure a vault log root)"
        )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, default=str) + "\n")
    except Exception as exc:
        raise HostAuditUnavailable(
            f"cannot write the {event!r} audit line for {subject!r} to "
            f"{str(path)!r}: {type(exc).__name__}: {exc}"
        ) from exc


def _write_audit_or_refuse(audit_dir: Any, record: Dict[str, Any]) -> None:
    """PRE-spawn audit write: nothing has run yet, so no log means no action."""
    try:
        _write_audit(audit_dir, record)
    except HostAuditUnavailable as exc:
        raise PermissionError(str(exc)) from exc


def _write_audit_after_run(audit_dir: Any, record: Dict[str, Any]) -> None:
    """POST-run audit write: the command ran, so the failure has to say so."""
    try:
        _write_audit(audit_dir, record)
    except HostAuditUnavailable as exc:
        raise HostAuditUnavailable(
            f"{exc} -- but the command HAD ALREADY RUN "
            f"(exit_code={record.get('exit_code')!r}, "
            f"duration_ms={record.get('duration_ms')!r}, "
            f"argv={record.get('argv')!r})"
        ) from exc


def _argv_preview(command: Any, shell: bool) -> Optional[List[str]]:
    """Best-effort argv for a refusal audit line (validation has not run yet)."""
    try:
        if isinstance(command, str):
            return [command]
        if isinstance(command, Sequence):
            return [item if isinstance(item, str) else str(item) for item in command]
    except Exception:  # pragma: no cover - exotic sequence
        return None
    return None


#: The three audit fields a host call carries when it is made ON BEHALF OF a
#: user resource.  They are the ONLY keys accepted in ``resource_call``: the
#: row must be attributable from the audit trail alone (which resource, which
#: revision pin, which verb), and nothing else is invented here.
RESOURCE_CALL_KEYS = ("resource", "revision", "verb")


def _resource_call_fields(
    resource_call: Optional[Mapping[str, str]],
) -> Dict[str, str]:
    """Validate *resource_call* into its three audit fields.

    ``None`` is the historical call: no fields, no change to the row.  A
    mapping must carry EXACTLY :data:`RESOURCE_CALL_KEYS`, each a non-empty
    string; anything else is a malformed caller argument and raises
    ``ValueError`` (the :func:`host_run_async` ``stdio`` precedent: a caller
    bug, never a refused host call, so nothing is audited and nothing is
    spawned).
    """
    if resource_call is None:
        return {}
    if not isinstance(resource_call, Mapping):
        raise ValueError(
            "resource_call must be a mapping with exactly the keys "
            f"{list(RESOURCE_CALL_KEYS)}; got {type(resource_call).__name__}"
        )
    keys = set(resource_call)
    missing = [key for key in RESOURCE_CALL_KEYS if key not in keys]
    unexpected = sorted(key for key in keys if key not in RESOURCE_CALL_KEYS)
    if missing or unexpected:
        raise ValueError(
            "resource_call must carry exactly the keys "
            f"{list(RESOURCE_CALL_KEYS)}"
            + (f"; missing {missing}" if missing else "")
            + (f"; unexpected {unexpected}" if unexpected else "")
        )
    fields: Dict[str, str] = {}
    for key in RESOURCE_CALL_KEYS:
        value = resource_call[key]
        if not isinstance(value, str) or not value.strip():
            raise ValueError(
                f"resource_call[{key!r}] must be a non-empty string; "
                f"got {type(value).__name__}"
            )
        fields[key] = value
    return fields


def _stamp_resource_call(
    record: Dict[str, Any], resource_call: Optional[Mapping[str, str]]
) -> Dict[str, Any]:
    """Add the resource-call fields to *record* when a resource_call was given.

    ``None`` leaves *record* untouched, so a ``host_bash`` / ``mcp`` caller
    keeps today's audit row shape exactly.
    """
    fields = _resource_call_fields(resource_call)
    if fields:
        record.update(fields)
    return record


def _refuse(
    reason: str,
    *,
    workspace_id: Any,
    session_id: Any,
    grain: Any,
    argv: Optional[List[str]],
    audit_dir: Any,
    resource_call: Optional[Mapping[str, str]] = None,
) -> None:
    """Write one ``refused`` audit line, then raise ``PermissionError``."""
    record: Dict[str, Any] = {
        "timestamp": _timestamp(),
        "event": "refused",
        "workspace_id": workspace_id,
        "session_id": session_id,
        "grain": grain,
        "decision": "deny",
        "reason": reason,
    }
    if argv is not None:
        record["argv"] = argv
    _stamp_resource_call(record, resource_call)
    try:
        _write_audit(audit_dir, record)
    except HostAuditUnavailable as exc:
        raise PermissionError(
            f"{reason} (refusal could not be audited: {exc})"
        ) from exc
    raise PermissionError(reason)


# ═══════════════════════════════════════════════════════════════════════════
#  Check steps (fixed order — see host_run)
# ═══════════════════════════════════════════════════════════════════════════


def _check_identity(
    workspace_id: str,
    session_id: str,
    effective_permissions: Optional[Mapping],
    *,
    grain: str,
    argv: Optional[List[str]],
    audit_dir: Any,
    resource_call: Optional[Mapping[str, str]] = None,
) -> None:
    """Refuse a session recorded against a different workspace.

    An unknown session is acceptable ONLY when the caller injected the
    effective permissions (an id-less/test caller with its own authority);
    otherwise the call fails closed, because the port has nothing to resolve
    grants from.
    """
    record: Any = None
    try:
        from session.session_registry import SessionRegistry

        record = SessionRegistry.get_default().get(session_id)
    except Exception:
        record = None

    if record is None:
        if effective_permissions is None:
            _refuse(
                f"session {session_id} is not registered and no "
                "effective_permissions were supplied; cannot resolve grants "
                "for workspace "
                f"{workspace_id} -- failing closed",
                workspace_id=workspace_id,
                session_id=session_id,
                grain=grain,
                argv=argv,
                audit_dir=audit_dir,
                resource_call=resource_call,
            )
        return

    if isinstance(record, Mapping):
        recorded_workspace = record.get("workspace_id")
    else:  # pragma: no cover - defensive: registry rows are dicts
        recorded_workspace = getattr(record, "workspace_id", None)

    if recorded_workspace != workspace_id:
        _refuse(
            f"session {session_id} does not belong to workspace "
            f"{workspace_id}: it is registered against workspace "
            f"{recorded_workspace}",
            workspace_id=workspace_id,
            session_id=session_id,
            grain=grain,
            argv=argv,
            audit_dir=audit_dir,
            resource_call=resource_call,
        )


def _resolve_permissions(
    workspace_id: str,
    session_id: str,
    effective_permissions: Optional[Mapping],
    *,
    grain: str,
    argv: Optional[List[str]],
    audit_dir: Any,
    resource_call: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """Return the effective permission map, or refuse (fail-closed).

    Injected ``effective_permissions`` win; otherwise the grants are resolved
    from the vault for ``(workspace_id, session_id)`` through the security
    gate's disk mode.  ANY failure there is a refusal, never a default grant.
    """
    if effective_permissions is not None:
        try:
            return dict(effective_permissions)
        except (TypeError, ValueError) as exc:
            _refuse(
                f"effective_permissions could not be read as a mapping: {exc}",
                workspace_id=workspace_id,
                session_id=session_id,
                grain=grain,
                argv=argv,
                audit_dir=audit_dir,
                resource_call=resource_call,
            )

    try:
        from security.security_gate import (
            get_effective_permissions,
            get_workspace_capabilities,
        )
        from thoughtmachine.security import SessionPermissions

        return dict(
            get_effective_permissions(
                SessionPermissions(),
                get_workspace_capabilities(workspace_id),
                session_id=session_id,
                workspace_id=workspace_id,
            )
        )
    except Exception as exc:
        _refuse(
            "could not resolve effective permissions for workspace "
            f"{workspace_id} / session {session_id} ({type(exc).__name__}: "
            f"{exc}); failing closed",
            workspace_id=workspace_id,
            session_id=session_id,
            grain=grain,
            argv=argv,
            audit_dir=audit_dir,
            resource_call=resource_call,
        )
    raise AssertionError("unreachable")  # pragma: no cover


def _resolve_cwd(
    cwd: Any,
    workspace_root: Optional[str],
    *,
    workspace_id: str,
    session_id: str,
    grain: str,
    argv: Optional[List[str]],
    audit_dir: Any,
    resource_call: Optional[Mapping[str, str]] = None,
) -> str:
    """Return the real cwd, refusing anything outside the workspace root."""
    if workspace_root is None:
        _refuse(
            f"workspace {workspace_id} has no usable 'root' in its config.json; "
            "cannot contain cwd -- failing closed",
            workspace_id=workspace_id,
            session_id=session_id,
            grain=grain,
            argv=argv,
            audit_dir=audit_dir,
            resource_call=resource_call,
        )

    if cwd is None:
        return workspace_root

    try:
        resolved = os.path.realpath(os.fspath(cwd))
    except (TypeError, ValueError) as exc:
        _refuse(
            f"cwd {cwd!r} is not a usable path ({exc})",
            workspace_id=workspace_id,
            session_id=session_id,
            grain=grain,
            argv=argv,
            audit_dir=audit_dir,
            resource_call=resource_call,
        )

    if resolved == workspace_root or resolved.startswith(
        workspace_root + os.sep
    ):
        return resolved

    _refuse(
        f"cwd {cwd!r} resolves to {resolved!r}, which is outside the workspace "
        f"root {workspace_root!r}",
        workspace_id=workspace_id,
        session_id=session_id,
        grain=grain,
        argv=argv,
        audit_dir=audit_dir,
        resource_call=resource_call,
    )
    raise AssertionError("unreachable")  # pragma: no cover


def _build_argv(command: Any, shell: bool) -> List[str]:
    """Validate/normalise *command* into an argv list (``TypeError`` on misuse).

    ``shell=False`` (the default) is list form only: a string is a bug, not a
    convenience -- ``"echo a;b"`` silently splitting on the shell metacharacter
    is exactly the injection this port exists to prevent.  ``shell=True``
    accepts a command string or an all-string sequence (``Popen`` reads the
    first element as the command line).
    """
    if shell:
        if isinstance(command, str):
            return [command]
        if isinstance(command, Sequence):
            argv = list(command)
            if not all(isinstance(item, str) for item in argv):
                raise TypeError(
                    "shell=True requires every element of the command "
                    f"sequence to be a str; got {command!r}"
                )
            return argv
        raise TypeError(
            "shell=True requires a command string or a sequence of strings; "
            f"got {type(command).__name__}"
        )

    if isinstance(command, str):
        raise TypeError(
            "shell=False requires a sequence of arguments (argv list), not a "
            f"command string; got {command!r}. Split it explicitly."
        )
    if not isinstance(command, Sequence):
        raise TypeError(
            "shell=False requires a sequence of arguments (argv list); got "
            f"{type(command).__name__}"
        )
    argv = list(command)
    if not all(isinstance(item, str) for item in argv):
        raise TypeError(
            f"shell=False requires every argv element to be a str; got {command!r}"
        )
    return argv


# ═══════════════════════════════════════════════════════════════════════════
#  Process-group termination
# ═══════════════════════════════════════════════════════════════════════════


def _reap_in_background(proc: "subprocess.Popen[str]") -> None:
    """Drain and reap *proc* on a daemon thread; the caller does NOT wait.

    The pause path abandons the wait WITHOUT killing the child (Pause never
    kills), so the child keeps writing into its stdout/stderr pipes.  A child
    whose pipe fills would block forever, and a child that exits with nobody
    waiting would stay a zombie until this process ends.  This helper starts
    one daemon thread that calls ``proc.communicate()`` -- which reads both
    pipes to EOF and reaps the child -- and DISCARDS the output.

    Daemon on purpose: a paused command must never hold this process open.
    The thread is never joined and its output is never returned to anyone.
    """

    def _drain_and_reap() -> None:
        try:
            proc.communicate()
        except Exception:  # pragma: no cover - reaper is best-effort
            pass

    threading.Thread(
        target=_drain_and_reap,
        name="host-port-pause-reaper",
        daemon=True,
    ).start()


def _signal_group(proc: "subprocess.Popen[str]", sig: int) -> None:
    """Send *sig* to the whole process group of *proc* (never raises).

    The child is started with ``start_new_session=True``, so its process group
    id equals its pid; signalling the group kills grandchildren the child
    backgrounded, which is what a timeout must guarantee (no survivors).
    """
    try:
        pgid: Optional[int] = os.getpgid(proc.pid)
    except OSError:  # pragma: no cover - already reaped
        pgid = None

    if pgid is None:
        try:
            proc.kill()
        except OSError:  # pragma: no cover
            pass
        return

    try:
        os.killpg(pgid, sig)
    except OSError:  # pragma: no cover - group already gone
        pass


# ═══════════════════════════════════════════════════════════════════════════
#  The port
# ═══════════════════════════════════════════════════════════════════════════


#: A vault credential entry is used as the child env KEY name itself, so the
#: name has to be a usable env key -- the port never invents one (see
#: :func:`_credential_env`).  The pattern is NOT defined here: it is the one
#: authority in ``thoughtmachine.validation.CREDENTIAL_NAME_RE``, which the
#: credential CREATOR (``web_ui/backend/global_routes.py``) matches against too,
#: so what can be stored and what can be consumed are the same shape.
_CREDENTIAL_ENV_KEY = CREDENTIAL_NAME_RE

#: How many vault entries ONE call may name.  ``credential_ref`` is the list of
#: credentials a child actually needs, not a bulk env loader: a longer list is
#: refused rather than silently truncated.
CREDENTIAL_NAME_CAP = 8


def _declares_credential(credential_ref: Any) -> bool:
    """True when *credential_ref* asks the port to inject at least one entry.

    ``None`` and an EMPTY sequence mean the same thing (no credential needed), so
    a definition that declares ``needs.credentials: []`` spends no grant and
    reaches no vault reader.  Anything malformed answers ``True`` so it is handed
    to the credential path, which is where the refusal for it lives.
    """
    if credential_ref is None:
        return False
    if isinstance(credential_ref, str) or isinstance(credential_ref, (bytes, bytearray)):
        return True
    if isinstance(credential_ref, Sequence):
        return len(credential_ref) > 0
    return True


def _credential_names(
    credential_ref: Any,
    *,
    workspace_id: str,
    session_id: Any,
    grain: Any,
    argv: Optional[List[str]],
    audit_dir: Any,
    resource_call: Optional[Mapping[str, str]] = None,
) -> Tuple[str, ...]:
    """Normalize *credential_ref* into validated, duplicate-free env KEY names.

    The port takes ONE name (the historical bare ``str``) or a SEQUENCE of
    names: both spellings describe the same boundary -- the credential NAMES a
    child needs -- and the sequence is what ``needs.credentials`` declares.

    Refused here, with no PRE row and no child: a value that is neither a name
    nor a sequence of names; a list longer than :data:`CREDENTIAL_NAME_CAP`; a
    name that is not a usable child env KEY (``^[A-Z][A-Z0-9_]*$`` -- the port
    does not guess a variable name); and a REPEATED name (each entry resolves to
    ONE env key, so a repeat would silently collapse).
    """
    if isinstance(credential_ref, str):
        candidates: Tuple[Any, ...] = (credential_ref,)
    elif isinstance(credential_ref, Sequence) and not isinstance(
        credential_ref, (bytes, bytearray)
    ):
        candidates = tuple(credential_ref)
    else:
        _refuse(
            f"credential_ref {credential_ref!r} must be a credential NAME or a "
            "sequence of credential NAMES",
            workspace_id=workspace_id,
            session_id=session_id,
            grain=grain,
            argv=argv,
            audit_dir=audit_dir,
            resource_call=resource_call,
        )

    if len(candidates) > CREDENTIAL_NAME_CAP:
        _refuse(
            f"credential_ref names {len(candidates)} vault entries, over the cap "
            f"of {CREDENTIAL_NAME_CAP}: declare only the credentials this child "
            "actually needs",
            workspace_id=workspace_id,
            session_id=session_id,
            grain=grain,
            argv=argv,
            audit_dir=audit_dir,
            resource_call=resource_call,
        )

    names: List[str] = []
    for name in candidates:
        if not isinstance(name, str) or not _CREDENTIAL_ENV_KEY.fullmatch(name):
            _refuse(
                f"credential_ref {name!r} is not a usable child env key "
                "name (must match ^[A-Z][A-Z0-9_]*$): the port does not guess a "
                "variable name",
                workspace_id=workspace_id,
                session_id=session_id,
                grain=grain,
                argv=argv,
                audit_dir=audit_dir,
                resource_call=resource_call,
            )
        if name in names:
            _refuse(
                f"credential_ref {name!r} is declared more than once: each vault "
                "entry becomes ONE child env key, so a repeated name would "
                "collapse silently",
                workspace_id=workspace_id,
                session_id=session_id,
                grain=grain,
                argv=argv,
                audit_dir=audit_dir,
                resource_call=resource_call,
            )
        names.append(name)
    return tuple(names)


def _credential_env(
    workspace_id: str,
    credential_ref: Union[str, Sequence[str]],
    *,
    session_id: Any,
    grain: Any,
    argv: Optional[List[str]],
    audit_dir: Any,
    resource_call: Optional[Mapping[str, str]] = None,
) -> Dict[str, str]:
    """Resolve the declared credential NAMES into their child env entries.

    The vault entry's NAME is the child env KEY: the port does not guess a
    variable name, so a name that is not a usable env key name
    (``^[A-Z][A-Z0-9_]*$``) is refused rather than renamed (see
    :func:`_credential_names`, which also refuses duplicates and a list over
    :data:`CREDENTIAL_NAME_CAP`).

    Resolution goes through
    :class:`agent.credentials.injector.CredentialInjector` -- workspace scope
    first, then global, read per call (never cached).  A missing entry (or any
    other ``CredentialError``) refuses.  The VALUE reaches the child
    environment and nowhere else: it is never audited, never returned and
    never put in a refusal message.

    ALL OR NOTHING: every declared name is resolved before anything is
    returned, so ONE missing entry refuses the WHOLE call and the child is
    handed no partial environment.  The returned mapping is in the declared
    order.

    ``Secret`` is a ``str`` subclass whose ``__str__`` returns ``***``, so the
    value is unwrapped with ``str.__str__`` (an exact ``str``) and anything
    that is still not an exact ``str`` refuses rather than handing the mask --
    or an unvalidated object -- to the child.
    """
    names = _credential_names(
        credential_ref,
        workspace_id=workspace_id,
        session_id=session_id,
        grain=grain,
        argv=argv,
        audit_dir=audit_dir,
        resource_call=resource_call,
    )

    from agent.credentials.injector import CredentialError, CredentialInjector

    injector = CredentialInjector(workspace_id)
    resolved_env: Dict[str, str] = {}
    for name in names:
        try:
            resolved = injector.resolve(name)
        except CredentialError as exc:
            _refuse(
                f"credential_ref {name!r} could not be resolved from the "
                f"vault: {exc}",
                workspace_id=workspace_id,
                session_id=session_id,
                grain=grain,
                argv=argv,
                audit_dir=audit_dir,
                resource_call=resource_call,
            )

        value = str.__str__(resolved) if isinstance(resolved, str) else resolved
        if type(value) is not str:
            _refuse(
                f"credential_ref {name!r} resolved to a "
                f"{type(value).__name__}, not a plain str: the port will not hand "
                "an unwrapped value (a Secret stringifies to '***') to the child",
                workspace_id=workspace_id,
                session_id=session_id,
                grain=grain,
                argv=argv,
                audit_dir=audit_dir,
                resource_call=resource_call,
            )
        resolved_env[name] = value
    return resolved_env


class _Prepared(NamedTuple):
    """What the fixed-order pre-spawn checks hand to the spawn itself.

    ``argv`` / ``cwd`` / ``env`` are exactly what ``subprocess.Popen`` needs;
    ``started`` is the monotonic stamp taken just before the PRE audit row, so
    the synchronous and the asynchronous path measure ``duration_ms`` from the
    same point.
    """

    argv: List[str]
    cwd: str
    env: Dict[str, str]
    started: float


def _preflight(
    command: Any,
    *,
    workspace_id: str,
    session_id: str,
    grain: str,
    shell: bool,
    timeout: float,
    cwd: Any,
    env: Optional[Mapping],
    credential_inject: bool,
    client_type: Optional[str],
    effective_permissions: Optional[Mapping],
    audit_dir: Any,
    credential_ref: Optional[Union[str, Sequence[str]]] = None,
    network_allowlist: Sequence[str] = (),
    resource_call: Optional[Mapping[str, str]] = None,
) -> _Prepared:
    """Checks (1)-(10) in the fixed order, then the PRE audit row.

    Shared by :func:`host_run` and :func:`host_run_async` so the two doors can
    never drift; :func:`host_run`'s docstring is the normative description of
    the order.  Everything here happens BEFORE any process exists: a refusal,
    or an audit row that cannot be written, means nothing was spawned.
    """
    preview = _argv_preview(command, shell)

    # (1) grain vocabulary -------------------------------------------------
    if grain not in AUTHORIZED_VALUES:
        _refuse(
            f"unknown permission grain {grain!r}; this port only accepts the "
            f"resource-catalog grains {sorted(AUTHORIZED_VALUES)} (a grain is a "
            "category name, never 'category:value')",
            workspace_id=workspace_id,
            session_id=session_id,
            grain=grain,
            argv=preview,
            audit_dir=audit_dir,
            resource_call=resource_call,
        )

    # (2) identity present -------------------------------------------------
    if not isinstance(workspace_id, str) or not workspace_id.strip():
        _refuse(
            "workspace_id must be a non-empty workspace id string; host "
            "execution has no authority without a workspace",
            workspace_id=workspace_id,
            session_id=session_id,
            grain=grain,
            argv=preview,
            audit_dir=audit_dir,
            resource_call=resource_call,
        )
    if not isinstance(session_id, str) or not session_id.strip():
        _refuse(
            "session_id must be a non-empty session id string; host execution "
            "has no authority without a session",
            workspace_id=workspace_id,
            session_id=session_id,
            grain=grain,
            argv=preview,
            audit_dir=audit_dir,
            resource_call=resource_call,
        )

    # (3) identity consistency --------------------------------------------
    _check_identity(
        workspace_id,
        session_id,
        effective_permissions,
        grain=grain,
        argv=preview,
        audit_dir=audit_dir,
        resource_call=resource_call,
    )

    # (4) operator kill switch (fail-closed: only JSON true enables) ------
    config = _workspace_config(workspace_id)
    if config.get("allow_host_resources") is not True:
        _refuse(
            f"workspace {workspace_id} does not allow host resources: "
            "'allow_host_resources' is not true in "
            f"<vault>/workspaces/{workspace_id}/config.json (operator kill "
            "switch; fail-closed)",
            workspace_id=workspace_id,
            session_id=session_id,
            grain=grain,
            argv=preview,
            audit_dir=audit_dir,
            resource_call=resource_call,
        )

    # (5) effective grant for this grain ----------------------------------
    permissions = _resolve_permissions(
        workspace_id,
        session_id,
        effective_permissions,
        grain=grain,
        argv=preview,
        audit_dir=audit_dir,
        resource_call=resource_call,
    )
    granted = permissions.get(grain)
    # The grant is read through the ONE session-grant reader, so the entry map
    # (``{"use": "allow"}``), the legacy scalar (``"allow"``) and the boolean
    # spelling all normalize to the same entry policies.  Authorization is
    # then the ENTRY's own policy: ``allow`` on one of the entries this port
    # can spend (``AUTHORIZED_ENTRIES[grain]``).  ``ask`` NEVER authorizes --
    # there is no event bus, pending-request queue or interactive user here --
    # and ``deny`` / an absent entry / an unreadable value refuses.
    from security.resource_catalog import entry_map_label, normalize_session_grant

    granted_entries = normalize_session_grant(grain, granted)
    policy_view = {
        entry: granted_entries.get(entry, "deny")
        for entry in sorted(AUTHORIZED_ENTRIES[grain])
    }
    if not any(policy == "allow" for policy in policy_view.values()):
        detail = (
            " this port cannot prompt (no event bus, queue or interactive "
            "user), so an 'ask' grant has nowhere to go"
            if grain == "host_bash"
            else ""
        )
        _refuse(
            f"permission grain {grain!r} is not authorized for host execution: "
            f"the effective grant is {granted!r} (entry policies {policy_view}) "
            f"but this port requires one of "
            f"{sorted(AUTHORIZED_ENTRIES[grain])} to be 'allow'.{detail}",
            workspace_id=workspace_id,
            session_id=session_id,
            grain=grain,
            argv=preview,
            audit_dir=audit_dir,
            resource_call=resource_call,
        )

    # (6) mcp grain needs an mcp client -----------------------------------
    if grain == "mcp" and client_type != "mcp":
        _refuse(
            "grain 'mcp' requires client_type='mcp' so the call is attributable "
            f"to an MCP client; got client_type={client_type!r}",
            workspace_id=workspace_id,
            session_id=session_id,
            grain=grain,
            argv=preview,
            audit_dir=audit_dir,
            resource_call=resource_call,
        )

    # (7) no credential-shaped env ---------------------------------------
    # ``credential_inject=True`` is the credential path's explicit opt-in: the
    # caller has resolved the value from the vault (``CredentialInjector``)
    # and passes it as a plain ``str``.  With the default ``False`` this
    # refusal keeps its historical behaviour and message -- a caller cannot
    # smuggle a credential-shaped key in by omission.
    if env and not credential_inject:
        for key in env:
            if CREDENTIAL_SHAPED.search(str(key)):
                _refuse(
                    f"env key {key} looks credential-shaped; use "
                    "credential_inject=True (W3)",
                    workspace_id=workspace_id,
                    session_id=session_id,
                    grain=grain,
                    argv=preview,
                    audit_dir=audit_dir,
                    resource_call=resource_call,
                )

    # (7b) credential_inject demands plain-str env values ----------------
    # ``Secret`` is a ``str`` SUBCLASS whose ``__str__`` returns ``***``, so a
    # bare ``isinstance(value, str)`` check would pass and the ``str(value)``
    # coercion below would hand the mask to the child.  Reject anything that is
    # not an exact ``str`` so the caller must unwrap deliberately.
    if credential_inject and env:
        for key, value in env.items():
            if type(value) is not str:
                raise TypeError(
                    f"env value for key {key!r} must be a plain str when "
                    f"credential_inject=True; got {type(value).__name__}. A "
                    "Secret (a str subclass) stringifies to '***', so coercing "
                    "it would send the mask instead of the credential -- "
                    "unwrap it at the call site first."
                )

    # (7c) a credential_ref needs the credential grain's 'use' level ----
    # ``credential_ref`` (one NAME, or the sequence of NAMES a definition
    # declares) makes the port read vault entries and hand them to the child:
    # that is the ``credential`` grain's ``use`` tier and nothing else.
    # anything else refuses (the retired ``read`` level folds to ``banned``
    # on load) and an ``ask`` policy has nowhere to go -- this port cannot
    # prompt.  ``credential`` is deliberately NOT a row of AUTHORIZED_VALUES:
    # it is spent through a port PARAMETER, never through a caller-named
    # ``grain``.
    if _declares_credential(credential_ref):
        # The grant is read through the ONE session-grant reader, so the entry
        # map (``{"use": "allow"}``), the legacy scalar (``"use"``) and an
        # absent key all normalize to the same entry policy; only 'allow' on
        # the ``use`` entry spends the credential.  The refusal renders the
        # grant's readable LABEL (a legacy scalar unchanged, an entry map as
        # the level it spells) -- never a raw mapping.
        credential_grant = permissions.get("credential", "banned")
        if normalize_session_grant("credential", credential_grant).get("use", "deny") != "allow":
            credential_level = entry_map_label("credential", credential_grant)
            _refuse(
                f"credential_ref {credential_ref!r} is refused: the effective "
                f"grant for grain 'credential' is {credential_level!r} but "
                "this port requires 'use' (an 'ask' policy has nowhere to go: "
                "the port cannot prompt)",
                workspace_id=workspace_id,
                session_id=session_id,
                grain=grain,
                argv=preview,
                audit_dir=audit_dir,
                resource_call=resource_call,
            )

    # (8) cwd containment -------------------------------------------------
    cwd_resolved = _resolve_cwd(
        cwd,
        _workspace_root(config),
        workspace_id=workspace_id,
        session_id=session_id,
        grain=grain,
        argv=preview,
        audit_dir=audit_dir,
        resource_call=resource_call,
    )

    # (9) argv typing -----------------------------------------------------
    argv = _build_argv(command, shell)

    # (10) network_allowlist ----------------------------------------------
    # A host child inherits the HOST's network.  This placement has no
    # per-destination control, so a non-empty allowlist is refused by name
    # rather than silently ignored; the empty allowlist (the default) is the
    # only value this port admits.
    if network_allowlist:
        _refuse(
            f"network_allowlist {list(network_allowlist)!r} is refused by the "
            "host-trusted placement layer: a host child's network is the "
            "host's and this placement has no per-destination control",
            workspace_id=workspace_id,
            session_id=session_id,
            grain=grain,
            argv=argv,
            audit_dir=audit_dir,
            resource_call=resource_call,
        )

    # ── environment: the F-A closure (W3a) ───────────────────────────────
    # ``os.environ.copy()`` forwards every INHERITED key to the child.  Check
    # (7) only ever inspected CALLER-supplied keys, so a credential-shaped
    # variable already present in the parent environment (an exported API
    # token, a CI job token, a cloud secret key) reached the child unscanned.
    # With ``credential_inject=False`` those keys are now removed from the
    # copy and only their NAMES are audited; ``True`` forwards them and
    # records the bypass in the PRE line.
    merged_env = os.environ.copy()
    stripped_env_keys: List[str] = []
    if not credential_inject:
        for inherited_key in [k for k in merged_env if CREDENTIAL_SHAPED.search(k)]:
            del merged_env[inherited_key]
            stripped_env_keys.append(inherited_key)
        stripped_env_keys.sort()

    # ── credential_ref: resolve the declared child env entries (before PRE) ──
    # The vault entries' VALUES are fetched here and merged into the child env
    # only.  They are resolved BEFORE the PRE row so a missing entry refuses with
    # no "allow" line standing for a call that never ran; the row records the
    # entry NAMES (``credential_names`` in declared order, ``credential_key_names``
    # sorted), never a value.
    credential_env: Dict[str, str] = {}
    credential_names: List[str] = []
    credential_key_names: List[str] = []
    if _declares_credential(credential_ref):
        credential_env = _credential_env(
            workspace_id,
            credential_ref,
            session_id=session_id,
            grain=grain,
            argv=preview,
            audit_dir=audit_dir,
            resource_call=resource_call,
        )
        credential_names = list(credential_env)
        credential_key_names = sorted(credential_env)

    # ── permitted: audit PRE, execute, audit POST ─────────────────────────
    started = time.monotonic()
    _write_audit_or_refuse(
        audit_dir,
        _stamp_resource_call(
            {
                "timestamp": _timestamp(),
                "event": "pre",
                "workspace_id": workspace_id,
                "session_id": session_id,
                "grain": grain,
                "argv": argv,
                "shell": shell,
                "timeout": timeout,
                "cwd": cwd_resolved,
                "decision": "allow",
                "credential_inject": credential_inject,
                "credential_ref": credential_ref,
                "credential_names": credential_names,
                "credential_key_names": credential_key_names,
                "stripped_env_keys": stripped_env_keys,
            },
            resource_call,
        ),
    )

    if credential_env:
        merged_env.update(credential_env)

    if env:
        merged_env.update({str(key): str(value) for key, value in env.items()})

    return _Prepared(
        argv=argv,
        cwd=cwd_resolved,
        env=merged_env,
        started=started,
    )


def host_run(
    command: Any,
    *,
    workspace_id: str,
    session_id: str,
    grain: str,
    shell: bool = False,
    timeout: float = 60,
    cwd: Any = None,
    env: Optional[Mapping] = None,
    credential_inject: bool = False,
    credential_ref: Optional[Union[str, Sequence[str]]] = None,
    network_allowlist: Sequence[str] = (),
    client_type: Optional[str] = None,
    effective_permissions: Optional[Mapping] = None,
    resource_call: Optional[Mapping[str, str]] = None,
    audit_dir: Any = None,
    pause_event: Optional[threading.Event] = None,
    stop_event: Optional[threading.Event] = None,
) -> HostRunResult:
    """Run *command* on the host, subject to the full permission contract.

    The checks below run in a FIXED order; each one can only refuse:

    1. ``grain`` is a known grain (a key of :data:`AUTHORIZED_VALUES`);
    2. ``workspace_id`` and ``session_id`` are non-empty strings;
    3. the session registry does not put ``session_id`` in another workspace;
    4. the workspace operator kill switch ``allow_host_resources`` is JSON ``true``;
    5. the effective grant for ``grain`` is one of its authorized values;
    6. ``grain == "mcp"`` requires ``client_type == "mcp"``;
    7. no supplied ``env`` key looks credential-shaped, unless
       ``credential_inject=True``;
    7b. every supplied ``env`` value is a plain ``str`` when
       ``credential_inject=True`` (``TypeError``, not a refusal);
    7c. a supplied ``credential_ref`` (one NAME, or a non-empty SEQUENCE of
       names -- an empty sequence needs no credential) requires the effective
       grant for the ``credential`` grain to be ``use`` (anything else refuses;
       the retired ``read`` level folds to ``banned`` -- this port cannot prompt
       ``ask``);
    8. ``cwd`` (default: the workspace root) resolves inside the workspace root;
    9. ``shell``/``command`` are a sane pair (``TypeError``, not a refusal);
    10. ``network_allowlist`` is empty -- a host child's network is the host's
       and this placement has no per-destination control.

    ``credential_ref`` names the vault credential entr(y/ies) whose NAME is also
    the child's env KEY (the port never invents a variable name; a name that is
    not ``^[A-Z][A-Z0-9_]*$`` refuses).  It is ONE name (a bare ``str``, the
    historical spelling) or a SEQUENCE of names (``needs.credentials``): an
    empty sequence means "no credential"; a duplicate name or more than
    :data:`CREDENTIAL_NAME_CAP` names refuses; and one unresolvable name refuses
    the WHOLE call (no partial env, no child).  Each entry is resolved per call
    from the workspace scope, then the global one, and the VALUEs are merged
    into the child environment and nowhere else: the PRE audit line records the
    entry NAMES (``credential_ref``, ``credential_names`` in declared order,
    ``credential_key_names`` sorted) and never a value.

    ``credential_inject`` is the credential path's explicit opt-in, and it
    gates BOTH sides of the credential boundary:

    * caller-supplied credential-shaped keys are refused by check (7) when it
      is ``False`` (unchanged behaviour, unchanged reason) and forwarded when
      it is ``True``;
    * INHERITED credential-shaped keys -- the ones check (7) never looked at --
      are stripped from the child environment when it is ``False`` and their
      NAMES are recorded in the PRE audit line under ``stripped_env_keys``;
      when it is ``True`` they are forwarded and the PRE line records
      ``credential_inject: true`` so the bypass is auditable.

    Env VALUES are never written to the audit trail, a log, or an exception
    message -- key NAMES only.

    ``resource_call`` (optional) marks the call as made ON BEHALF OF a user
    resource: a mapping carrying EXACTLY ``resource``, ``revision`` and
    ``verb``, each a non-empty string.  Anything else is a malformed caller
    argument and raises ``ValueError`` BEFORE any check, audit row or child.
    When given, the PRE, POST and ``refused`` audit rows each gain those three
    keys (and nothing else); when ``None`` -- the default -- every row keeps
    its historical shape exactly.

    Permitted calls are audited PRE/POST around the execution.  ``shell`` is
    off by default; a timed-out call kills the whole process group (SIGTERM,
    then SIGKILL after :data:`_KILL_GRACE_SECONDS`) and reports
    ``exit_code == -9`` / ``timed_out=True``.

    ``pause_event`` (optional) is the ONE pause primitive -- the event the
    controller owns and binds (``tools.cancellation.bind_pause_event``), normal
    polarity: cleared = running, set = pause requested.  This port never sets
    or clears it.

    * ``None`` (the default) keeps the historical wait EXACTLY: one
      uninterruptible ``communicate(timeout=timeout)``, so the call returns
      only at the boundary (command exit or timeout).
    * Given: the port OWNS the slice loop and waits the SAME deadline in
      slices of at most :data:`PAUSE_SLICE_SECONDS`, checking ``is_set()``
      between slices.  A pause WINS and the wait is abandoned early, returning
      ``paused=True`` / ``timed_out=False`` / ``exit_code=None``, with ONE POST
      audit row carrying ``"paused": true``.

    **Pause NEVER kills.**  The child is NOT signalled: after a pause the
    command CONTINUES running on the host, and the caller must NOT assume it
    stopped.  A daemon reaper thread is started to drain both pipes and reap
    the child, and the output it reads is DISCARDED -- a paused result's
    ``stdout`` / ``stderr`` are EMPTY, and no partial text read before the
    pause is returned either (``communicate`` buffers its output internally and
    that buffer is dropped with the reaper).  The ``duration_ms`` of a paused
    result is the elapsed wait, not a run time.  An expired deadline with an
    unset ``pause_event`` takes the unchanged timeout path: SIGTERM, then
    SIGKILL after :data:`_KILL_GRACE_SECONDS`.

    ``stop_event`` (optional) is the STOP signal: the same normal polarity
    (cleared = running, set = stop requested), and this port never sets or
    clears it either.  Unlike a pause, a stop is a REQUEST TO KILL: the child's
    process group is signalled (SIGTERM, then SIGKILL after
    :data:`_KILL_GRACE_SECONDS` -- the timeout path's kill shape), and the call
    returns ``stopped=True`` / ``timed_out=False`` with the child's real
    ``exit_code`` and ONE POST audit row carrying ``"stopped": true`` (never
    ``"paused"``).  ``duration_ms`` is the elapsed wait since the call started.
    A stop is checked BEFORE a pause inside the slice loop, so when both are set
    the stop wins.  Supplying EITHER ``pause_event`` or ``stop_event`` puts the
    wait in the slice loop; supplying neither keeps the historical
    uninterruptible ``communicate(timeout=timeout)``.
    """
    # A malformed ``resource_call`` is a CALLER BUG, not a refused host call:
    # it raises ``ValueError`` before any check, any audit row or any child
    # (the same shape ``host_run_async`` uses for ``stdio``).
    _resource_call_fields(resource_call)

    prepared = _preflight(
        command,
        workspace_id=workspace_id,
        session_id=session_id,
        grain=grain,
        shell=shell,
        timeout=timeout,
        cwd=cwd,
        env=env,
        credential_inject=credential_inject,
        client_type=client_type,
        effective_permissions=effective_permissions,
        audit_dir=audit_dir,
        credential_ref=credential_ref,
        network_allowlist=network_allowlist,
        resource_call=resource_call,
    )

    proc: "subprocess.Popen[str]" = subprocess.Popen(
        prepared.argv,
        shell=shell,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=prepared.cwd,
        env=prepared.env,
        start_new_session=True,
    )

    timed_out = False
    paused = False
    stopped = False
    stdout = ""
    stderr = ""
    if pause_event is None and stop_event is None:
        # No poll hook: the historical wait, unchanged.
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _signal_group(proc, signal.SIGTERM)
            try:
                stdout, stderr = proc.communicate(timeout=_KILL_GRACE_SECONDS)
            except subprocess.TimeoutExpired:
                _signal_group(proc, signal.SIGKILL)
                stdout, stderr = proc.communicate()
    else:
        # The PORT owns the slice loop: the same deadline, sliced so a pause
        # request is observed within one slice.  Pause never kills; a stop DOES
        # kill (the timeout path's SIGTERM/SIGKILL shape).
        deadline = time.monotonic() + timeout
        while True:
            if stop_event is not None and stop_event.is_set():
                # STOP WINS: the caller asked for the child to be killed.
                stopped = True
                _signal_group(proc, signal.SIGTERM)
                try:
                    stdout, stderr = proc.communicate(timeout=_KILL_GRACE_SECONDS)
                except subprocess.TimeoutExpired:
                    _signal_group(proc, signal.SIGKILL)
                    stdout, stderr = proc.communicate()
                break
            if pause_event is not None and pause_event.is_set():
                paused = True
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                _signal_group(proc, signal.SIGTERM)
                try:
                    stdout, stderr = proc.communicate(timeout=_KILL_GRACE_SECONDS)
                except subprocess.TimeoutExpired:
                    _signal_group(proc, signal.SIGKILL)
                    stdout, stderr = proc.communicate()
                break
            try:
                stdout, stderr = proc.communicate(
                    timeout=min(PAUSE_SLICE_SECONDS, remaining)
                )
            except subprocess.TimeoutExpired:
                continue
            break

    if paused:
        # Pause NEVER kills: hand the still-running child to a daemon reaper so
        # its pipes are drained and it is reaped, and DISCARD the output.
        _reap_in_background(proc)
        exit_code: Optional[int] = None
        stdout = ""
        stderr = ""
        duration_ms = int((time.monotonic() - prepared.started) * 1000)
    elif stopped:
        # The caller's stop killed the process group; the exit status is the
        # child's own (NOT the timeout sentinel) and the wait is over.
        exit_code = proc.returncode
        duration_ms = int((time.monotonic() - prepared.started) * 1000)
    elif timed_out:
        exit_code = TIMEOUT_EXIT_CODE
        duration_ms = int(timeout * 1000)
    else:
        exit_code = proc.returncode
        duration_ms = int((time.monotonic() - prepared.started) * 1000)

    post_record: Dict[str, Any] = {
        "timestamp": _timestamp(),
        "event": "post",
        "workspace_id": workspace_id,
        "session_id": session_id,
        "grain": grain,
        "argv": prepared.argv,
        "exit_code": exit_code,
        "duration_ms": duration_ms,
    }
    _stamp_resource_call(post_record, resource_call)
    if paused:
        # Explicit marker: this row records an ABANDONED wait, not a finished
        # command.  Only the pause path adds it, so the historical POST field
        # set is unchanged for every other outcome.
        post_record["paused"] = True
    if stopped:
        # A different marker from ``paused``: a stopped row never carries
        # ``paused``, and a paused row never carries ``stopped``.
        post_record["stopped"] = True

    _write_audit_after_run(audit_dir, post_record)

    return HostRunResult(
        exit_code=exit_code,
        stdout=stdout or "",
        stderr=stderr or "",
        duration_ms=duration_ms,
        timed_out=timed_out,
        argv=prepared.argv,
        grain=grain,
        paused=paused,
        stopped=stopped,
    )




#: Legal values of :func:`host_run_async`'s ``stdio`` keyword, i.e. WHICH of the
#: child's streams are piped back to the caller.  ``"pipe"`` is the historical
#: behaviour; ``"stdout_only"`` and ``"discard"`` point the streams nobody
#: reads at ``DEVNULL`` so a chatty child cannot block on a full pipe.
_ASYNC_STDIO_MODES = ("pipe", "stdout_only", "discard")


def host_run_async(
    command: Any,
    *,
    workspace_id: str,
    session_id: str,
    grain: str,
    shell: bool = False,
    timeout: float = 60,
    cwd: Any = None,
    env: Optional[Mapping] = None,
    credential_inject: bool = False,
    credential_ref: Optional[Union[str, Sequence[str]]] = None,
    network_allowlist: Sequence[str] = (),
    client_type: Optional[str] = None,
    effective_permissions: Optional[Mapping] = None,
    pause_event: Optional[threading.Event] = None,
    stop_event: Optional[threading.Event] = None,
    stdio: str = "pipe",
    resource_call: Optional[Mapping[str, str]] = None,
    audit_dir: Any = None,
) -> HostRunHandle:
    """Start *command* on the host and return a live :class:`HostRunHandle`.

    This is :func:`host_run`'s twin for a child that must outlive the call --
    an MCP stdio server, whose stdin/stdout stay open for a whole session.  It
    runs the SAME fixed-order checks as :func:`host_run` (see its docstring for
    the order: grain vocabulary, identity present, identity consistency, the
    operator kill switch, the effective grant, the ``client_type`` gate for the
    ``mcp`` grain, credential-shaped caller env, the ``credential`` grant for a
    ``credential_ref`` (one NAME or a non-empty SEQUENCE of names), cwd
    containment, argv typing, an empty
    ``network_allowlist``)
    BEFORE any process exists, and it applies ``credential_inject`` exactly as
    :func:`host_run` does -- both the caller-supplied keys check (7) and the
    inherited-env strip behind the PRE audit row, whose ``stripped_env_keys``
    and ``credential_inject`` fields are the same ones the sync path writes.

    ``resource_call`` (optional) is the SAME keyword :func:`host_run` takes: a
    mapping of exactly ``resource`` / ``revision`` / ``verb`` (non-empty
    strings, ``ValueError`` on anything else, raised before any check, audit
    row or child) whose three keys are stamped onto the PRE, POST and
    ``refused`` rows -- and absent from them when it is ``None``.

    The PRE audit row is written first and the run is refused when it cannot be
    written ("no log, no action"); the POST row is written with ``exit_code`` /
    ``duration_ms`` by whichever of ``poll()`` / ``wait()`` / ``kill()`` first
    observes the child finish.  The child is spawned with
    ``start_new_session=True`` so a kill reaches its whole process group.

    ``timeout`` is the run's default deadline: ``wait(timeout=None)`` uses it,
    and an expired deadline kills the group and reports
    ``TIMEOUT_EXIT_CODE``.

    ``pause_event`` / ``stop_event`` (optional) are the SAME pause/stop hooks
    :func:`host_run` takes, with the same normal polarity (cleared = running,
    set = requested) -- this port never sets or clears either of them.  They are
    carried on the returned handle, whose ``wait()`` observes them in a slice
    loop of at most :data:`PAUSE_SLICE_SECONDS`: a STOP kills the process group
    (SIGTERM, then SIGKILL after :data:`_KILL_GRACE_SECONDS`) and reports
    ``stopped=True`` with the child's real exit status, and a PAUSE abandons the
    wait WITHOUT signalling the child (it keeps running on the host) and reports
    ``paused=True`` / ``exit_code=None``.  A stop is checked before a pause, so
    a stop wins when both are set.  With NEITHER event supplied ``wait()`` is the
    historical single ``self._proc.wait(timeout=budget)``.

    ``stdio`` says WHICH of the child's streams are piped back to the caller,
    and it exists because an UNREAD pipe is a deadlock: the pipe buffer is
    ~64 KiB, so a chatty child that fills it blocks in ``write()`` forever and
    the run hangs to its deadline.  Three values, anything else is a
    ``ValueError`` raised BEFORE any check, audit row or process:

    * ``"pipe"`` (default) -- ``stdin`` / ``stdout`` / ``stderr`` all PIPEs,
      the caller owns the streams (a stdio MCP client drives them);
    * ``"stdout_only"`` -- ``stdin`` / ``stdout`` PIPEs, ``stderr`` DEVNULL
      for a caller that speaks over stdout and never reads stderr;
    * ``"discard"`` -- all three DEVNULL: no stream is piped, so nothing can
      fill, and the child's output goes nowhere (a bare solver whose output is
      never read -- ``HostRunResult.stdout`` / ``.stderr`` are ``""`` either
      way on this door).

    Only the spawn's stream arguments change; the checks, the PRE/POST audit
    rows and ``credential_inject`` are identical for every value.
    """
    if stdio not in _ASYNC_STDIO_MODES:
        raise ValueError(
            f"host_run_async: unknown stdio={stdio!r}; expected one of "
            + ", ".join(repr(mode) for mode in _ASYNC_STDIO_MODES)
        )

    # A malformed ``resource_call`` is a CALLER BUG, not a refused host call:
    # it raises ``ValueError`` before any check, any audit row or any child.
    _resource_call_fields(resource_call)

    prepared = _preflight(
        command,
        workspace_id=workspace_id,
        session_id=session_id,
        grain=grain,
        shell=shell,
        timeout=timeout,
        cwd=cwd,
        env=env,
        credential_inject=credential_inject,
        client_type=client_type,
        effective_permissions=effective_permissions,
        audit_dir=audit_dir,
        credential_ref=credential_ref,
        network_allowlist=network_allowlist,
        resource_call=resource_call,
    )

    # A stream the caller will not read is NOT piped (``stdio``): a pipe with
    # no reader fills at ~64 KiB and blocks the child in ``write()`` forever.
    stdin_target = subprocess.DEVNULL if stdio == "discard" else subprocess.PIPE
    stdout_target = subprocess.DEVNULL if stdio == "discard" else subprocess.PIPE
    stderr_target = subprocess.PIPE if stdio == "pipe" else subprocess.DEVNULL

    proc: "subprocess.Popen[str]" = subprocess.Popen(
        prepared.argv,
        shell=shell,
        stdin=stdin_target,
        stdout=stdout_target,
        stderr=stderr_target,
        text=True,
        bufsize=1,
        cwd=prepared.cwd,
        env=prepared.env,
        start_new_session=True,
    )

    return HostRunHandle(
        proc,
        argv=prepared.argv,
        grain=grain,
        workspace_id=workspace_id,
        session_id=session_id,
        timeout=timeout,
        audit_dir=audit_dir,
        started=prepared.started,
        pause_event=pause_event,
        stop_event=stop_event,
        resource_call=resource_call,
    )
