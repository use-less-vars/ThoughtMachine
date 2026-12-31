"""THE single resource-placement decision.

A resource may run **where** the operator's workspace says it may run, and
every other authority must ALSO permit.  Four independent authorities, none
substituting for another:

======================================  ==========================================
authority                               what it answers
======================================  ==========================================
``placement``                           ``container`` | ``host`` | ``disabled``
(workspace config ``resource_placement``)
``workspace ceiling``                   is this grain permitted in this workspace
(workspace config ``permissions``)      at all (binary bool)
``session grant``                       is this session granted the grain
                                      (session grants sidecar, entry map)
``host kill switch``                    may this workspace touch the host at all
(``allow_host_resources``, JSON true)
======================================  ==========================================

:func:`placement_decision` is the ONLY place those four are combined.  Every
call site keeps its own plumbing (the refusal is raised / returned there) and
stops computing the decision itself.

Order of the checks, most-static first:

1. **placement** -- the resource's declared placement (read from
   ``thoughtmachine/resource_definitions/*.json`` through the one loader, never
   a second table) NARROWED by the workspace's ``resource_placement`` setting.
   The setting may only narrow: a value that widens the declared placement is
   refused (the resource has no implementation for it), and a hand-edited
   value outside the closed vocabulary refuses instead of falling back to the
   declared placement.  Key absent for a built-in resource -> the declared
   placement, which is exactly today's behaviour.
2. **ceiling** -- ``permissions.<resource>`` must not be an EXPLICIT deny in
   the workspace config.  An absent key is not a refusal here: the workspace
   safe-default ceiling map is the security gate's business, and this
   function never re-litigates a value it cannot read as a deny.
3. **kill switch, host placement only** -- ``allow_host_resources`` must be
   the JSON boolean ``true``.  Never consulted for a ``container`` placement:
   the switch is a host-only layer.
4. **grant** -- the resource's session grant, read through
   ``security/resource_catalog.py::normalize_session_grant``, must resolve to
   ``allow``.  ``ask`` is a grant-layer refusal for a door with no prompt
   machinery (``host_bash`` / ``ee_solver``); for a grain that has a prompt
   path ``ask`` is left to the security gate.  A session with no entry for the
   resource at all is not refused here (unbound/direct callers keep their
   existing behaviour; the gate still caps them).
5. **gate availability** -- a host-placed resource whose host gate cannot be
   resolved (``host_gate_available=False``) refuses at layer ``placement``
   rather than degrading to another path.

Every refusal names the layer that refused (``placement``, ``kill switch``,
``ceiling`` or ``grant``) in its text, so the operator can tell them apart
from the message alone.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional, Tuple

#: Workspace config key holding the per-resource placement map.
PLACEMENT_KEY: str = "resource_placement"

#: Closed vocabulary of the workspace setting (no ``docker``, no ``sandbox``).
PLACEMENT_VALUES: Tuple[str, ...] = ("container", "host", "disabled")

#: Placements that have a runtime implementation on this tree.
_RUNTIME_PLACEMENTS: Tuple[str, ...] = ("container", "host")

#: Refusal-layer labels (printed in every refusal text).
LAYER_PLACEMENT: str = "placement"
LAYER_CEILING: str = "ceiling"
LAYER_KILL_SWITCH: str = "kill switch"
LAYER_GRANT: str = "grant"

#: Where a resolved placement came from.
SOURCE_DECLARED: str = "declared"
SOURCE_WORKSPACE: str = "workspace"
SOURCE_DEFAULT_DISABLED: str = "default-disabled"

#: Grains whose door has no prompt machinery: only ``allow`` is authorised.
_ALLOW_ONLY_GRAINS = frozenset({"host_bash", "ee_solver"})

_NO_DEFINITIONS: Dict[str, Dict[str, Any]] = {}
_DEFINITIONS_CACHE: Optional[Dict[str, Dict[str, Any]]] = None


@dataclass(frozen=True)
class PlacementDecision:
    """The one resolved decision for one resource on one call."""

    resource: str
    declared: Optional[str]
    requested: Optional[str]
    placement: str
    source: str
    allowed: bool
    layer: Optional[str] = None
    reason: Optional[str] = None
    pinned_by_workspace: bool = False


def _definitions() -> Dict[str, Dict[str, Any]]:
    """Return the resource definitions through the ONE loader.

    Cached on success.  A loader failure returns an empty mapping and does
    not cache, so every resource reads as unplaced (fail-closed refusal) while
    the failure lasts.
    """
    global _DEFINITIONS_CACHE
    if _DEFINITIONS_CACHE is not None:
        return _DEFINITIONS_CACHE
    try:
        from thoughtmachine.resource_definitions.loader import load_definitions

        loaded = load_definitions()
    except Exception:
        return _NO_DEFINITIONS
    if not isinstance(loaded, dict):
        return _NO_DEFINITIONS
    _DEFINITIONS_CACHE = loaded
    return _DEFINITIONS_CACHE


def declared_placement(resource: Any) -> Optional[str]:
    """Return the DECLARED placement of *resource*, or ``None``.

    ``None`` means "not a placed resource": an unknown name, or a
    ``display_only`` definition (which carries no placement at all).
    """
    if not isinstance(resource, str):
        return None
    defn = _definitions().get(resource)
    if not isinstance(defn, Mapping):
        return None
    placement = defn.get("placement")
    return placement if isinstance(placement, str) else None


def is_known_resource(resource: Any) -> bool:
    """True when *resource* names any loaded definition (placed or display-only)."""
    return isinstance(resource, str) and resource in _definitions()


_TOOL_RESOURCE_CACHE: Optional[Dict[str, str]] = None


def _tool_resource_index() -> Dict[str, str]:
    """Return ``{tool name: resource}`` from the ONE existing catalogue.

    Read from ``agent/config/resource_catalog.json``'s own ``tools`` lists --
    no second table.  Only a resource with a DECLARED placement is indexed, so
    a tool naming a display-only resource keeps today's path.  An unreadable
    catalogue yields an empty index; the required-category route still
    resolves every tool that declares one.
    """
    global _TOOL_RESOURCE_CACHE
    if _TOOL_RESOURCE_CACHE is not None:
        return _TOOL_RESOURCE_CACHE
    index: Dict[str, str] = {}
    try:
        from agent.config.resource_catalog import _CATALOG_PATH

        with open(_CATALOG_PATH, "r", encoding="utf-8") as fh:
            rows = json.load(fh)
    except Exception:
        return {}
    if not isinstance(rows, list):
        return {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        name = row.get("name")
        if declared_placement(name) is None:
            continue
        for tool in row.get("tools") or ():
            if isinstance(tool, str) and tool not in index:
                index[tool] = name
    _TOOL_RESOURCE_CACHE = index
    return index


def resources_for_tool(tool_name: Any, required: Any = ()) -> Tuple[str, ...]:
    """Return EVERY resource *tool_name* belongs to, in resolution order.

    Two sources, both EXISTING ones (no second table): the tool's own
    ``required_categories`` (``"filesystem:write"`` -> ``filesystem``), then
    the catalogue's ``tools`` lists for the tools that declare none
    (``git_read``, ``ci_read``, ``host_bash``...).

    A tool may belong to SEVERAL resources (``DockerCodeRunner`` requires
    ``filesystem:write`` AND ``container:use``), so a caller must govern the
    call by ALL of them: storing ``resource_placement.container = "disabled"``
    has to stop ``DockerCodeRunner`` even though ``filesystem`` resolves first.

    An empty tuple means "this call belongs to no placed resource" (a
    resource-less tool, or a display-only resource): the caller keeps today's
    path.
    """
    resolved: list = []
    if isinstance(required, (list, tuple)):
        for req in required:
            if not isinstance(req, str):
                continue
            resource, sep, _ = req.partition(":")
            if (
                sep
                and resource not in resolved
                and declared_placement(resource) is not None
            ):
                resolved.append(resource)
    if isinstance(tool_name, str):
        resource = _tool_resource_index().get(tool_name)
        if (
            resource is not None
            and resource not in resolved
            and declared_placement(resource) is not None
        ):
            resolved.append(resource)
    return tuple(resolved)


def resource_for_tool(tool_name: Any, required: Any = ()) -> Optional[str]:
    """Return the FIRST resource *tool_name* belongs to, or ``None``.

    The single-answer form of :func:`resources_for_tool`; ``None`` means "this
    call belongs to no placed resource" (a resource-less tool, or a
    display-only resource), so the caller keeps today's path.
    """
    resources = resources_for_tool(tool_name, required)
    return resources[0] if resources else None


def _load_config(workspace_id: Optional[str]) -> Dict[str, Any]:
    """Read the workspace config through the ONE reader (fail-closed {})."""
    try:
        from tools.host_resource_policy import load_workspace_config

        loaded = load_workspace_config(workspace_id)
    except Exception:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _stored_placement_map(
    config: Any,
) -> Tuple[Dict[str, Any], Optional[str]]:
    """Return ``(stored_map, refusal)`` for the config's placement object.

    A non-mapping value refuses (naming what was found) rather than being
    coerced into an empty map, so a garbled key can never silently re-open the
    declared default.
    """
    if not isinstance(config, Mapping) or PLACEMENT_KEY not in config:
        return {}, None
    raw = config.get(PLACEMENT_KEY)
    if not isinstance(raw, Mapping):
        return {}, (
            f"resource placement refused: '{PLACEMENT_KEY}' in the workspace "
            f"config is {raw!r}, which is not an object mapping resource name "
            f"to placement (layer: {LAYER_PLACEMENT})"
        )
    return dict(raw), None


def _bad_value_reason(resource: str, value: Any) -> str:
    return (
        f"resource placement refused: '{PLACEMENT_KEY}.{resource}' is "
        f"{value!r}, which is not one of {PLACEMENT_VALUES} "
        f"(layer: {LAYER_PLACEMENT})"
    )


def _disabled_reason(resource: str, workspace_id: Optional[str]) -> str:
    return (
        f"resource placement refused: '{resource}' is 'disabled' in "
        f"workspaces/{workspace_id}/config.json {PLACEMENT_KEY} "
        f"(layer: {LAYER_PLACEMENT})"
    )


def _no_implementation_reason(
    resource: str, declared: str, requested: Any
) -> str:
    return (
        f"resource placement refused: '{resource}' has no {requested} "
        f"implementation (declared placement '{declared}', requested "
        f"'{requested}') (layer: {LAYER_PLACEMENT})"
    )


def _no_runtime_reason(resource: str, placement: str) -> str:
    return (
        f"resource placement refused: '{resource}' declares placement "
        f"'{placement}', which has no runtime implementation "
        f"(layer: {LAYER_PLACEMENT})"
    )


def _unknown_resource_reason(resource: Any) -> str:
    return (
        f"resource placement refused: '{resource}' is not a resource with a "
        "declared placement in thoughtmachine/resource_definitions "
        f"(layer: {LAYER_PLACEMENT})"
    )


def _no_host_gate_reason(resource: str) -> str:
    return (
        f"resource placement refused: '{resource}' cannot be placed on the "
        "host from this session (no host gate resolved) "
        f"(layer: {LAYER_PLACEMENT})"
    )


def _ceiling_reason(resource: str, workspace_id: Optional[str]) -> str:
    return (
        f"resource ceiling refused: the workspace ceiling denies '{resource}' "
        f"(permissions.{resource} is false in "
        f"workspaces/{workspace_id}/config.json) "
        f"(layer: {LAYER_CEILING})"
    )


def _kill_switch_reason(workspace_id: Optional[str]) -> str:
    return (
        f"workspace {workspace_id} does not allow host resources: "
        "'allow_host_resources' is not true in "
        f"<vault>/workspaces/{workspace_id}/config.json (operator kill "
        f"switch; fail-closed) (layer: {LAYER_KILL_SWITCH})"
    )


def _grant_reason(resource: str, grant: Any) -> str:
    try:
        from security.resource_catalog import entry_map_label

        label = entry_map_label(resource, grant)
    except Exception:
        label = grant
    return (
        f"resource grant refused: permission level '{label}' not allowed "
        f"(requires allow) (layer: {LAYER_GRANT})"
    )


def _ceiling_denies(resource: str, config: Any) -> bool:
    """True only when the workspace ceiling is an EXPLICIT deny for *resource*.

    An absent key, a non-mapping ceiling block, or a value this cannot read as
    an honest deny is NOT a refusal here (the security gate still caps it).
    """
    if not isinstance(config, Mapping):
        return False
    permissions = config.get("permissions")
    if not isinstance(permissions, Mapping) or resource not in permissions:
        return False
    value = permissions.get(resource)
    if value is False:
        return True
    if not isinstance(value, str):
        return False
    try:
        from security.permission_axis import normalize_ceiling

        permitted, report = normalize_ceiling(resource, value)
    except Exception:
        return True
    return (not permitted) and report is None


def _grant_refuses(resource: str, grant: Any) -> bool:
    """True when the session grant for *resource* does not authorise the call."""
    try:
        from security.resource_catalog import normalize_session_grant

        policies = normalize_session_grant(resource, grant)
    except Exception:
        return True
    values = set(policies.values())
    if "allow" in values:
        return False
    if "ask" in values and resource not in _ALLOW_ONLY_GRAINS:
        return False
    return True


def placement_map_refusals(
    workspace_id: Optional[str],
    config: Optional[Any] = None,
) -> Tuple[Dict[str, Any], list]:
    """Return ``(clean_map, errors)`` for a workspace's placement setting.

    The READ-side twin of ``agent.config.resource_catalog``'s write-path
    validator: a hand-edited ``config.json`` carrying an unknown resource, a
    display-only resource, a value outside the closed vocabulary, or a value
    that widens the declared placement produces an error string naming the
    offending key and its layer -- never a silent fallback.
    """
    if config is None:
        config = _load_config(workspace_id)
    stored, refusal = _stored_placement_map(config)
    if refusal:
        return {}, [refusal]
    errors = []
    clean: Dict[str, Any] = {}
    for name, value in stored.items():
        declared = declared_placement(name)
        if declared is None:
            if is_known_resource(name):
                errors.append(
                    f"resource placement refused: '{name}' is a display-only "
                    "resource and carries no placement "
                    f"(layer: {LAYER_PLACEMENT})"
                )
            else:
                errors.append(
                    f"unknown resource '{name}' in {PLACEMENT_KEY} "
                    f"(layer: {LAYER_PLACEMENT})"
                )
            continue
        if not isinstance(value, str) or value not in PLACEMENT_VALUES:
            errors.append(_bad_value_reason(name, value))
            continue
        if value == "disabled" or value == declared:
            clean[name] = value
            continue
        errors.append(_no_implementation_reason(name, declared, value))
    return clean, errors


def placement_decision(
    resource: str,
    workspace_id: Optional[str],
    effective_permissions: Optional[Mapping[str, Any]] = None,
    *,
    config: Optional[Any] = None,
    host_gate_available: bool = True,
) -> PlacementDecision:
    """THE resource-placement decision (see the module docstring for the order).

    Args:
        resource: the resource name (``git``, ``ee_solver``, ``host_bash``...).
        workspace_id: the workspace whose ``config.json`` supplies placement,
            ceiling and kill switch.
        effective_permissions: the session's effective grant map; ``None``
            skips the grant layer (an unbound/direct caller).
        config: an already-read workspace config, so placement, ceiling and
            kill switch are answered from ONE read.  ``None`` reads it here.
        host_gate_available: ``False`` when the host gate for a host-placed
            resource cannot be constructed from this session.
    """
    declared = declared_placement(resource)
    if config is None:
        config = _load_config(workspace_id)
    stored, map_refusal = _stored_placement_map(config)
    requested = stored.get(resource) if resource in stored else None

    def refuse(
        placement: str,
        source: str,
        layer: str,
        reason: str,
        pinned: bool = False,
    ) -> PlacementDecision:
        return PlacementDecision(
            resource=resource,
            declared=declared,
            requested=requested,
            placement=placement,
            source=source,
            allowed=False,
            layer=layer,
            reason=reason,
            pinned_by_workspace=pinned,
        )

    # (1) placement ------------------------------------------------------
    if map_refusal:
        return refuse(
            "disabled", SOURCE_DEFAULT_DISABLED, LAYER_PLACEMENT, map_refusal
        )
    if declared is None:
        return refuse(
            "disabled",
            SOURCE_DEFAULT_DISABLED,
            LAYER_PLACEMENT,
            _unknown_resource_reason(resource),
        )
    if resource in stored:
        value = stored[resource]
        if not isinstance(value, str) or value not in PLACEMENT_VALUES:
            return refuse(
                "disabled",
                SOURCE_WORKSPACE,
                LAYER_PLACEMENT,
                _bad_value_reason(resource, value),
            )
        if value == "disabled":
            return refuse(
                "disabled",
                SOURCE_WORKSPACE,
                LAYER_PLACEMENT,
                _disabled_reason(resource, workspace_id),
            )
        if value != declared:
            return refuse(
                value,
                SOURCE_WORKSPACE,
                LAYER_PLACEMENT,
                _no_implementation_reason(resource, declared, value),
            )
        placement, source, pinned = value, SOURCE_WORKSPACE, True
    else:
        placement, source, pinned = declared, SOURCE_DECLARED, False
    if placement not in _RUNTIME_PLACEMENTS:
        return refuse(
            "disabled",
            source,
            LAYER_PLACEMENT,
            _no_runtime_reason(resource, placement),
            pinned,
        )

    # (2) workspace ceiling ---------------------------------------------
    if _ceiling_denies(resource, config):
        return refuse(
            placement,
            source,
            LAYER_CEILING,
            _ceiling_reason(resource, workspace_id),
            pinned,
        )

    # (3) kill switch -- host placement only -----------------------------
    if placement == "host":
        if not isinstance(config, Mapping) or (
            config.get("allow_host_resources") is not True
        ):
            return refuse(
                placement,
                source,
                LAYER_KILL_SWITCH,
                _kill_switch_reason(workspace_id),
                pinned,
            )

    # (4) session grant ---------------------------------------------------
    if isinstance(effective_permissions, Mapping) and (
        resource in effective_permissions
    ):
        grant = effective_permissions.get(resource)
        if _grant_refuses(resource, grant):
            return refuse(
                placement,
                source,
                LAYER_GRANT,
                _grant_reason(resource, grant),
                pinned,
            )

    # (5) host gate availability -----------------------------------------
    if placement == "host" and not host_gate_available:
        return refuse(
            placement,
            source,
            LAYER_PLACEMENT,
            _no_host_gate_reason(resource),
            pinned,
        )

    return PlacementDecision(
        resource=resource,
        declared=declared,
        requested=requested,
        placement=placement,
        source=source,
        allowed=True,
        layer=None,
        reason=None,
        pinned_by_workspace=pinned,
    )


def gate_placement_refusal(
    resource: Optional[str],
    workspace_id: Optional[str],
    effective_permissions: Optional[Mapping[str, Any]] = None,
    *,
    config: Optional[Any] = None,
    host_gate_available: bool = True,
) -> Optional[str]:
    """Return the placement refusal for *resource* at the security gate, or ``None``.

    ``None`` means "the gate has nothing new to say", which is exactly the case
    when

    * *resource* is ``None`` -- the call belongs to no placed resource, so the
      gate keeps its existing path; or
    * the workspace's stored ``resource_placement`` map has NO entry for this
      resource -- a setting the operator never made cannot change today's gate
      verdict.

    A malformed placement setting, a value outside the closed vocabulary and a
    value that widens the declared placement all REFUSE, naming what was found.
    Otherwise the verdict is :func:`placement_decision`'s own reason, already
    stamped with the layer that refused.
    """
    if not resource:
        return None
    if config is None:
        config = _load_config(workspace_id)
    stored, map_refusal = _stored_placement_map(config)
    if map_refusal:
        return map_refusal
    if resource not in stored:
        return None
    decision = placement_decision(
        resource,
        workspace_id,
        effective_permissions,
        config=config,
        host_gate_available=host_gate_available,
    )
    return None if decision.allowed else decision.reason


def workspace_placement_payload(
    workspace_id: Optional[str],
    config: Optional[Any] = None,
) -> Dict[str, Dict[str, Any]]:
    """Return ``{resource: {declared, placement, source, allowed, layer, reason}}``.

    The per-workspace answer served by the permissions endpoint: every
    resource with a declared placement, plus any name the workspace setting
    mentions (so a hand-edited unknown name is VISIBLE as a refusal instead of
    being filtered out of the payload).
    """
    if config is None:
        config = _load_config(workspace_id)
    names = [
        name for name in _definitions() if declared_placement(name) is not None
    ]
    stored, _ = _stored_placement_map(config)
    for name in stored:
        if name not in names:
            names.append(name)
    payload: Dict[str, Dict[str, Any]] = {}
    for name in names:
        decision = placement_decision(name, workspace_id, None, config=config)
        payload[name] = {
            "declared": decision.declared,
            "placement": decision.placement,
            "source": decision.source,
            "allowed": decision.allowed,
            "layer": decision.layer,
            "reason": decision.reason,
        }
    return payload
