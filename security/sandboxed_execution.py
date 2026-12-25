"""
sandboxed_execution.py -- Hardened subprocess runner for the ThoughtMachine agent.

Runs an external command with a minimal, predictable environment and optional
permission gating, so callers never have to trust shell metacharacters or
ambient environment variables.

Design goals
------------
1. **Fail closed**: any ``required_category`` that the session permissions do
   not explicitly satisfy raises ``PermissionError`` *before* anything runs.
2. **No shell**: commands are executed as argument lists via
   ``subprocess.run(..., shell=False)``; shell metacharacters in arguments are
   rejected up front unless the caller explicitly opts in (``allow_shell=True``
   -- note that ``shell=True`` is NEVER used regardless).
3. **Hermetic environment**: by default the child sees only ``HOME=/dev/null``
   and a fixed ``PATH`` (plus git hardening for git commands), blocking
   ambient config/alias/credential injection.
"""

from __future__ import annotations

import getpass
import os
import subprocess
from collections.abc import Mapping
from typing import Any, Dict, List, Optional

from security import permission_axis
from thoughtmachine.git_auth_env import ASKPASS_SECRET_ENV
from thoughtmachine.host_port import CREDENTIAL_SHAPED

# Shell metacharacters rejected when allow_shell=False.
# '&&'/'||' are matched before their single-character components so an
# argument containing '&&' is flagged as a single unit.
_SHELL_METACHARS = ("&&", "||", ";", "|", "`", "$(")

# Minimal, predictable environment for stripped execution.
_STRIPPED_ENV = {
    "HOME": "/dev/null",
    "PATH": "/usr/local/bin:/usr/bin:/bin",
}

# Extra hardening for git subprocesses (mirrors tools/git_info_tool.py).
_GIT_ENV = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
}


class SandboxedExecution:
    """
    Permission-gated, shell-free subprocess runner.

    Args:
        session_permissions:
            Dict of permission category -> allowed value (e.g. the output of
            ``SessionPermissions.to_dict()`` or ``get_effective_permissions``).
        workspace_id:
            Optional workspace identifier (informational; reserved for future
            workspace-capability merging).
        logger:
            Optional ``logging.Logger`` used to emit an audit line (command
            name and cwd only -- never the full argument list).
    """

    def __init__(
        self,
        session_permissions: Optional[Dict[str, Any]],
        workspace_id: Optional[str] = None,
        logger: Any = None,
    ):
        self.session_permissions = session_permissions
        self.workspace_id = workspace_id
        self.logger = logger

    def run(
        self,
        command: List[str],
        *,
        cwd: Optional[str] = None,
        timeout: float = 30,
        allow_shell: bool = False,
        required_category: Optional[str] = None,
        extra_env: Optional[Dict[str, str]] = None,
        strip_env: bool = True,
        input: Optional[str] = None,
    ) -> subprocess.CompletedProcess:
        """
        Execute ``command`` under the sandbox policy.

        Args:
            command: The argv list to execute (never interpreted by a shell).
            cwd: Working directory for the child process.
            timeout: Seconds before the process is killed and
                ``subprocess.TimeoutExpired`` is raised.
            allow_shell: When False (default), any argument containing a shell
                metacharacter raises ``ValueError``. When True, the metachar
                scan is skipped -- but execution is STILL shell-free.
            required_category: ``'<category>:<level>'`` requirement. If set and
                not satisfied by ``session_permissions``, raises
                ``PermissionError`` before anything runs.
            extra_env: Environment variables merged on top of the computed
                environment (overrides stripped defaults).
            strip_env: When True (default), the child inherits only a minimal
                environment (``HOME=/dev/null`` + fixed ``PATH``, plus git
                hardening for ``git`` commands). When False, the child inherits
                ``os.environ``.
            input: Optional string written to the child's stdin (text mode --
                ``subprocess.run(..., text=True)``). ``None`` (default) leaves
                stdin unconnected, preserving existing caller behaviour.

        Returns:
            ``subprocess.CompletedProcess`` from ``subprocess.run``.

        Raises:
            PermissionError: if ``required_category`` is set and not satisfied.
            ValueError: if ``command`` is empty/non-list, or if
                ``allow_shell`` is False and an argument contains a shell
                metacharacter.
            subprocess.TimeoutExpired: if the process exceeds ``timeout``
                (propagated from ``subprocess.run``).
        """
        if not command or not isinstance(command, list):
            raise ValueError("command must be a non-empty list of strings")

        # ---- 1. Permission check (fail closed) ----
        if required_category is not None:
            self._check_permission(required_category)

        # ---- 2. Shell metacharacter rejection ----
        if not allow_shell:
            self._reject_shell_metachars(command)

        # ---- 3. Environment ----
        env = self._build_env(command, strip_env=strip_env, extra_env=extra_env)

        # ---- 4. Audit log (command name only -- never args) ----
        if self.logger is not None:
            self.logger.info(
                "SandboxedExecution: %s in %s (user=%s)",
                command[0],
                cwd or os.getcwd(),
                getpass.getuser(),
            )

        # ---- 5. Execute (never shell=True) ----
        return subprocess.run(
            command,
            cwd=cwd,
            timeout=timeout,
            env=env,
            capture_output=True,
            text=True,
            input=input,
        )

    # -- internal helpers ------------------------------------------------

    def _check_permission(self, required_category: str) -> None:
        """Enforce a ``'category:level'`` requirement against session perms."""
        if not isinstance(required_category, str) or ":" not in required_category:
            raise PermissionError(
                f"Malformed required category: {required_category!r}"
            )
        category, required_level = required_category.split(":", 1)
        if not self.session_permissions or category not in self.session_permissions:
            raise PermissionError(
                f"Permission denied: unknown or missing category {category!r}"
            )
        allowed = self.session_permissions.get(category)
        if isinstance(allowed, Mapping):
            # ── ENTRY MAP (the canonical shape) ─────────────────────────
            # Decided by the SAME ordered entry-policy layers the outer gate
            # uses (``evaluate_entry_policy``: vocabulary -> workspace
            # ceiling -> host switch -> session entry policy): the
            # requirement is resolved to the ONE entry it names -- through
            # the gate's own retired-scalar table (``_atomic_entry_of``) --
            # and asked of that entry with ``is_worker=True``, so an ``ask``
            # policy is never pre-approved here either.  Function-level
            # import for the same circular-dependency reason as below:
            # security_gate imports tools, which import this module.
            from security.security_gate import (
                _atomic_entry_of,
                _ceiling_denial_note,
                _entry_ceiling_map,
                _host_switch_for,
                _session_exceeds_ceiling_message,
                evaluate_entry_policy,
            )

            entry = _atomic_entry_of(category, required_level)
            if entry is None:
                # A requirement that names no declared entry of its resource
                # has NO entry to decide on -- refuse, never guess one.
                from security.resource_catalog import ENTRY_VOCAB

                valid = ", ".join(ENTRY_VOCAB.get(category) or ())
                raise PermissionError(
                    f"Permission denied: requires {required_category}, "
                    f"{required_category} names no declared {category} entry "
                    f"(vocab layer; valid entries: {valid})"
                )
            decision = evaluate_entry_policy(
                category,
                entry,
                self.session_permissions,
                _entry_ceiling_map(self.session_permissions),
                is_worker=True,
                host_switch_ok=_host_switch_for(
                    self.workspace_id, self.session_permissions
                ),
                host_gate_required=(category == "ee_solver"),
            )
            if decision.allowed:
                return
            note = _ceiling_denial_note(
                category, required_level, self.session_permissions
            )
            if note:
                # Same rule as the scalar branch below: when the session grant
                # sits ABOVE the workspace ceiling, the ceiling -- not the
                # session entry policy -- denies the call, and the session
                # profile itself is the inconsistency.  Name both sides
                # truthfully instead of mislabelling the capped entries as the
                # session's own policy.
                contradiction = _session_exceeds_ceiling_message(
                    category, self.session_permissions
                )
                if contradiction:
                    raise PermissionError(f"Permission denied: {contradiction}")
            raise PermissionError(
                f"Permission denied: requires {required_category}, "
                f"{decision.layer} layer: {decision.reason}"
            )
        try:
            level, policy = permission_axis.parse_permission(allowed)
        except permission_axis.InvalidPermissionError:
            level, policy = (
                permission_axis.DENY_LEVEL,
                permission_axis.POLICY_ALLOW,
            )
        else:
            level = permission_axis.effective_level(level, policy)
        disposition = permission_axis.needs_prompt(
            required_category, level, policy
        )
        # Only an unconditional ALLOW passes; a prompt (policy 'ask' above
        # the granted level) has no user here, so it is denied like a refusal.
        if disposition != permission_axis.DISPOSITION_ALLOW:
            # Function-level import: security_gate imports tools, which in
            # turn import this module -- a top-level import would be a
            # circular dependency.
            from security.security_gate import (
                _ceiling_denial_note,
                _denial_clause,
                _is_refusal_grant,
                _session_exceeds_ceiling_message,
            )

            note = _ceiling_denial_note(
                category, required_level, self.session_permissions
            )
            if note:
                # The session grant sits ABOVE the workspace ceiling: the
                # ceiling -- not the session grant -- denies the call, and the
                # session profile itself is the inconsistency.  Name both sides
                # truthfully instead of mislabelling the capped value as the
                # session's own grant.
                contradiction = _session_exceeds_ceiling_message(
                    category, self.session_permissions
                )
                if contradiction:
                    raise PermissionError(f"Permission denied: {contradiction}")
            # A refusal grant ("banned"/"none"/False) is never rendered as
            # "session allows ...": the clause names the layer that actually
            # denies the call (see ``security_gate._denial_clause``).
            clause = _denial_clause(
                category, level, self.session_permissions, note
            )
            if note and not _is_refusal_grant(level):
                clause += f" (workspace ceiling: {note})"
            raise PermissionError(
                f"Permission denied: requires {required_category}, {clause}"
            )

    def _reject_shell_metachars(self, command: List[str]) -> None:
        """Raise ``ValueError`` if any command string contains metacharacters."""
        offending = []
        for arg in command:
            for token in _SHELL_METACHARS:
                if token in arg:
                    offending.append(arg)
                    break
        if offending:
            raise ValueError(
                "Shell metacharacters are not allowed in arguments: "
                + ", ".join(repr(a) for a in offending)
            )

    def _build_env(
        self,
        command: List[str],
        *,
        strip_env: bool,
        extra_env: Optional[Dict[str, str]],
    ) -> Dict[str, str]:
        """Compute the child environment, then merge ``extra_env`` on top.

        Credential-shaped keys are governed by the host-port credential rule 7
        (the same ``CREDENTIAL_SHAPED`` pattern ``thoughtmachine.host_port``
        enforces):

        (a) every INHERITED key matching the pattern is removed from the base
            environment -- both the ``os.environ.copy()`` branch and the
            stripped one -- so an exported API token / CI job secret already in
            the parent environment cannot reach the child;
        (b) a CALLER-supplied ``extra_env`` key matching the pattern is REFUSED
            (``ValueError``), except the single audited askpass carrier
            ``ASKPASS_SECRET_ENV``, which stays allowed;
        (c) every other key -- and the askpass carrier -- behaves as before.
        """
        if strip_env:
            env: Dict[str, str] = dict(_STRIPPED_ENV)
            if command[0] == "git":
                env.update(_GIT_ENV)
        else:
            env = os.environ.copy()
        # (a) the F-A closure: a credential-shaped variable already present in
        # the parent environment must not be inherited by the child.  Only the
        # key is dropped; the value is never inspected or logged.
        for inherited_key in [k for k in env if CREDENTIAL_SHAPED.search(str(k))]:
            del env[inherited_key]
        if extra_env:
            # (b) rule 7: a caller may not hand the child a credential-shaped
            # key.  ``ASKPASS_SECRET_ENV`` is the one audited carrier.
            for key in extra_env:
                if key == ASKPASS_SECRET_ENV:
                    continue
                if CREDENTIAL_SHAPED.search(str(key)):
                    raise ValueError(
                        f"Refused credential-shaped extra_env key {key!r}: the "
                        "credential contract (host-port rule 7) forbids "
                        "caller-supplied credential-shaped env keys; only the "
                        f"audited askpass carrier {ASKPASS_SECRET_ENV} may be "
                        "passed."
                    )
            env.update(extra_env)
        return env
