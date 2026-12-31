"""The ONE generic user-resource invoker: ``resource_call``.

Contract 10 receipt 7 (call), slice 1.  One tool class, three parameters
(``resource``, ``verb``, ``arguments``) and ONE authority reader: the gate's
:func:`security.security_gate.resource_verb_grant` answers "may this verb be
called", and BOTH the offered verb enum (:func:`resource_call_schema`) and this
tool's own re-check read it, so the offered set and the admitted set cannot
drift.

The boundary is the host port: this module NEVER spawns -- there is no
``subprocess`` import here, and a test asserts it.  It resolves the definition
from the vault, validates the payload against the verb's declaration, builds the
argv and stamps ``resource_call`` = ``{resource, revision, verb}`` on the port
call so the port's own audit row names the verb that was spent.  The workspace
switch, the grain check, the cwd rule, the credential rule and the audit row all
stay where they are: in ``thoughtmachine.host_port.host_run``.

FAIL-CLOSED ORDER, and why: the GATE runs FIRST, before any payload work, so an
unregistered resource or an undeclared verb is refused by the gate's vocabulary
layer with the vault never read and the port never reached; the definition, the
verb and its argument patterns are payload errors AFTER that, because a
permission refusal outranks a malformed request.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Literal, Mapping, Optional

from pydantic import Field

from security import resource_catalog
from security import security_gate
from thoughtmachine.host_port import host_run
from thoughtmachine.user_resources import (
    UserResourceInvalid,
    load_user_resources,
)

from .base import ToolBase
from .cancellation import active_pause_event, active_stop_event

#: The requirement asked when a probe names no ``(resource, verb)``.
#:
#: ``resource_call`` is NOT a declared resource of ``ENTRY_VOCAB``, so the
#: gate's vocabulary layer refuses this placeholder: with NO registered
#: user-resource grain the tool is not offered at all (fail closed).
UNRESOLVED_REQUIREMENT = "resource_call:call"

#: ``runs.cwd`` values that mean "the workspace root" (the port's own default).
_WORKSPACE_ROOT_CWDS = ("", "workspace")

_PLACEHOLDER_RE = re.compile(r"\{([^{}]*)\}")


def resource_call_schema(effective: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Return the per-session verb OFFER of this tool.

    ``{"verbs": {resource: [verb, ...]}}`` -- for every REGISTERED user-resource
    grain (``security.resource_catalog.USER_RESOURCE_GRAINS``) exactly the verbs
    whose :func:`security.security_gate.resource_verb_grant` answer is
    ``"allow"``, so a ``deny``-ed (or ``ceiling``/``kill switch``/``ask``-ed)
    verb is not in the enum the model sees.  A grain with no allowed verb is
    omitted; nothing registered at all answers ``{"verbs": {}}``.

    The enum is a SOFT offer: the hard backstop is the re-check in
    :meth:`ResourceCallTool.execute`, which asks the same function.
    """
    profile = effective if isinstance(effective, dict) else {}
    verbs: Dict[str, List[str]] = {}
    for resource, declared in resource_catalog.USER_RESOURCE_GRAINS.items():
        granted = [
            verb
            for verb in declared
            if security_gate.resource_verb_grant(profile, resource, verb) == "allow"
        ]
        if granted:
            verbs[resource] = granted
    return {"verbs": verbs}


def _redact(text: str) -> str:
    """Replace environment values (len >= 6) that appear in *text*.

    The same belt-and-braces the host bash tool wears: a credential must never
    come back in the text the model is handed.  The token value is never in
    argv or the audit row by construction; this covers the port's stdout.
    """
    for value in os.environ.values():
        if isinstance(value, str) and len(value) >= 6 and value in text:
            text = text.replace(value, "<redacted>")
    return text


def _build_argv(
    definition: Mapping[str, Any],
    verb: str,
    arguments: Mapping[str, Any],
) -> List[str]:
    """Validate *arguments* against the verb's declaration and build the argv.

    Every value is checked against its declared ``pattern`` BEFORE it can reach
    argv, so a value can never carry a leading ``-``, a space or a shell
    metacharacter.  An undeclared argument, a missing required argument and a
    non-matching value each raise :class:`ValueError` NAMING the argument.
    """
    spec = definition["vocab"][verb]
    declared = {arg["name"]: arg for arg in spec.get("arguments", [])}
    unknown = sorted(set(arguments) - set(declared))
    if unknown:
        raise ValueError(
            f"Unknown argument(s) {unknown} for verb {verb!r} "
            f"(field: arguments): declared arguments are {sorted(declared)}."
        )
    values: Dict[str, str] = {}
    for name, decl in declared.items():
        value = arguments.get(name)
        if value is None:
            if decl.get("required"):
                raise ValueError(
                    f"Missing required argument {name!r} for verb {verb!r} "
                    "(field: arguments)."
                )
            continue
        if not isinstance(value, str):
            raise ValueError(
                f"Argument {name!r} for verb {verb!r} must be a string "
                f"(field: arguments.{name}); got {type(value).__name__}."
            )
        pattern = decl.get("pattern")
        if pattern is not None and re.fullmatch(pattern, value) is None:
            raise ValueError(
                f"Argument {name!r} = {value!r} does not match its declared "
                f"pattern {pattern!r} for verb {verb!r} "
                f"(field: arguments.{name})."
            )
        values[name] = value
    substituted = [
        _PLACEHOLDER_RE.sub(
            lambda match: values.get(match.group(1), match.group(0)), item
        )
        for item in spec.get("argv", [])
    ]
    return list(definition["runs"]["argv"]) + substituted


class ResourceCallTool(ToolBase):
    """Invoke ONE verb of ONE user-declared resource through the host port."""

    name: ClassVar[str] = "resource_call"

    tool: Literal["resource_call"] = "resource_call"

    resource: str = Field(
        default="",
        description="Name of the user resource to call (e.g. 'gh').",
    )
    verb: str = Field(
        default="",
        description="The verb of that resource's vocab to call (e.g. 'pr_status').",
    )
    arguments: Dict[str, Any] = Field(
        default_factory=dict,
        description="The verb's declared arguments by name (validated by pattern).",
    )

    # A probe that names no (resource, verb) asks the UNRESOLVED placeholder,
    # which no ENTRY_VOCAB resource declares -- so the params-less question is
    # answered "not offered" (fail closed), never by guessing a verb.
    required_categories: ClassVar[List[str]] = [UNRESOLVED_REQUIREMENT]

    @classmethod
    def get_required_categories(cls, params: dict | None = None) -> list[str]:
        """The ONE ``resource:verb`` this call spends (or the placeholder)."""
        payload = params or {}
        resource = payload.get("resource")
        verb = payload.get("verb")
        if (
            isinstance(resource, str)
            and resource
            and isinstance(verb, str)
            and verb
        ):
            return [f"{resource}:{verb}"]
        return [UNRESOLVED_REQUIREMENT]

    @classmethod
    def get_required_category_variants(
        cls, params: dict | None = None
    ) -> list[list[str]]:
        """Every requirement set this tool can demand: one per registered verb.

        The registry read is LIVE (``security.resource_catalog``), so a grain
        registered after this module was imported is offered without a reload,
        and an empty registry answers ``[]`` -- which the gate degrades to the
        params-less probe, i.e. NOT offered.
        """
        return [
            [f"{resource}:{verb}"]
            for resource, declared in resource_catalog.USER_RESOURCE_GRAINS.items()
            for verb in declared
        ]

    # -- wiring ------------------------------------------------------------

    def _workspace_id(self) -> str:
        """The workspace whose config carries the host switch and the audit."""
        workspace_id = (self.agent_config or {}).get("workspace_id")
        if isinstance(workspace_id, str) and workspace_id:
            return workspace_id
        if self.session_id:
            try:
                from session.session_registry import SessionRegistry

                session_info = SessionRegistry.get_default().get(self.session_id)
                if session_info and session_info.get("workspace_id"):
                    return str(session_info["workspace_id"])
            except Exception:
                pass
        return ""

    def _audit_dir(self) -> Optional[Path]:
        """The directory the port writes ``host_port_audit.jsonl`` under."""
        log_dir = (self.agent_config or {}).get("log_dir")
        if isinstance(log_dir, str) and log_dir:
            return Path(log_dir)
        return None

    # -- execute -----------------------------------------------------------

    def execute(self) -> str:
        resource = (self.resource or "").strip()
        verb = (self.verb or "").strip()
        effective = (
            self.effective_permissions
            if isinstance(self.effective_permissions, dict)
            else {}
        )

        def refused(message: str, layer: str = "") -> str:
            return json.dumps(
                {
                    "success": False,
                    "error": message,
                    "resource": resource,
                    "verb": verb,
                    "denied_by": layer,
                },
                default=str,
            )

        # (1) THE GATE FIRST: authority outranks payload.  One reader for the
        # verb's entry policy -- the same one the offered enum read.
        grant = security_gate.resource_verb_grant(effective, resource, verb)
        if grant != "allow":
            return refused(
                f"Permission denied: {resource or '<resource>'}:"
                f"{verb or '<verb>'} refused (denied by: {grant}).",
                layer=grant,
            )

        # (2) the definition, read from the vault at the moment of use.
        try:
            definitions = load_user_resources()
        except UserResourceInvalid as exc:
            return refused(f"User resource definitions unreadable: {exc}")
        definition = definitions.get(resource)
        if definition is None:
            return refused(
                f"Unknown resource {resource!r} (field: resource): no user "
                f"resource definition is named {resource!r} "
                f"(declared: {sorted(definitions)})."
            )

        # (3) the verb, against that definition's own vocab.
        vocab = definition.get("vocab", {})
        if verb not in vocab:
            return refused(
                f"Unknown verb {verb!r} for resource {resource!r} "
                f"(field: verb): declared verbs are {sorted(vocab)}."
            )

        # (4) the arguments, against the verb's declared patterns, then argv.
        try:
            argv = _build_argv(definition, verb, self.arguments or {})
        except ValueError as exc:
            return refused(str(exc))

        # (5) THE PORT: the one door to the host boundary.
        runs = definition["runs"]
        cwd = runs.get("cwd", "")
        try:
            result = host_run(
                argv,
                workspace_id=self._workspace_id(),
                session_id=self.session_id or "",
                grain=resource,
                shell=False,
                timeout=float(runs.get("timeout", 30)),
                cwd=None if cwd in _WORKSPACE_ROOT_CWDS else cwd,
                effective_permissions=effective,
                resource_call={
                    "resource": resource,
                    "revision": definition["revision"],
                    "verb": verb,
                },
                audit_dir=self._audit_dir(),
                pause_event=active_pause_event(),
                stop_event=active_stop_event(),
            )
        except PermissionError as exc:
            return refused(f"Permission denied: {exc}")

        return json.dumps(
            {
                "success": bool(getattr(result, "ok", False)),
                "exit_code": getattr(result, "exit_code", None),
                "stdout": _redact(getattr(result, "stdout", "") or ""),
                "stderr": _redact(getattr(result, "stderr", "") or ""),
                "timed_out": bool(getattr(result, "timed_out", False)),
                "resource": resource,
                "verb": verb,
                "revision": definition["revision"],
            },
            default=str,
        )
