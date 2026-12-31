"""
Resource catalog loader.

Loads ``agent/config/resource_catalog.json`` — the canonical list of
controllable resource grains (``git``, ``filesystem``, ``container``,
``network``, ``mcp``, ``host_bash``), their permission levels
(``banned|ask|read|write``), defaults, required workspace feature
switches, and risk ratings.

NOTE: the catalog FILE now carries the new resource-level array shape
(``git`` / ``filesystem`` / ``container`` / ``host_bash`` / ``tty`` /
``jtag`` / ``network`` / ``mcp``) and is the source of truth for the
``/api/resource-catalog`` endpoint.  This loader exposes the
workspace-permission view (the
permission resources in ``_LEGACY_RESOURCES`` — the six canonical
workspace resources; the removed legacy grains ``git_read``/
``git_write``/``system``/``execution`` no longer appear) for the
permission machinery (workspace permission validation, purpose presets,
risk model) so their behavior stays unchanged.

Consumers: workspace permission endpoints (``web_ui/backend/workspace_routes.py``),
the workspace purpose presets (``agent/config/workspace_purpose.py``) and the
risk model (``agent/config/risk_model.py``).
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from security import permission_axis

_CATALOG_PATH = Path(__file__).resolve().parent / "resource_catalog.json"

#: Canonical display order of the DERIVED legacy workspace-permission
#: view (emitted in this order for a stable sequence): ``git``,
#: ``filesystem``, ``container``, ``network``, ``mcp``, ``host_bash``.
#: Kept EXPLICIT rather than derived from B's array order: B interleaves the
#: display-only resources (``tty``/``jtag``) and appends ``network``/``mcp``
#: last, so B order minus display-only entries would be
#: ``git``/``filesystem``/``container``/``host_bash``/``network``/``mcp`` --
#: not this legacy display order.  Deriving it would require reordering B's
#: SERVED array, which is avoided to keep the endpoint's served order stable.
_LEGACY_RESOURCE_ORDER: Tuple[str, ...] = (
    "git",
    "filesystem",
    "container",
    "network",
    "mcp",
    "host_bash",
)

#: Display-only array-catalog resources EXCLUDED from the legacy
#: workspace-permission view (R6).  ``tty``/``jtag`` carry no session grant,
#: so they are not permission resources and must not appear here.
_DISPLAY_ONLY_RESOURCES: Tuple[str, ...] = ("tty", "jtag")

#: Per-resource ``default_permission`` literals for the legacy view (R1).
#: ``default_permission`` is intentionally NOT moved into the array-catalog
#: file (B); it stays a test-pinned literal here.
#: RECONCILED (R13 step 4): these literals are now OWNED by
#: ``thoughtmachine.security.SAFE_DEFAULTS`` (the single owner).  The former
#: ``network`` divergence (``"ask"``) is resolved fail-closed to ``"banned"``
#: so outbound access is never granted by default;
#: ``tests/test_safe_defaults_single_owner.py`` pins this dict EQUAL to
#: ``SAFE_DEFAULTS`` so the two can never drift again.
_RESIDUAL_DEFAULT_PERMISSIONS: Dict[str, Any] = {
    "git": "read",
    "filesystem": "read",
    "container": False,
    "network": "banned",
    "mcp": "banned",
    "host_bash": "banned",
    "ci": "banned",
    "credential": "banned",
    "visual": "banned",
}

#: R13 step 6: the former ``_RESIDUAL_RESOURCES`` block (R2) is RETIRED.
#: ``network``/``mcp`` appear in A (``security.resource_catalog``) and were
#: previously absent from B, leaving D1's invariant ("A's session vocabulary
#: is a subset of B's catalog") FALSE.  They are now full array-catalog (B)
#: entries, so the legacy view derives them from B like every other resource
#: and no residual literals remain here.

#: NOTE (binary ceiling): the per-resource ceiling vocabularies now live in
#: ONE table, ``security.resource_catalog.WORKSPACE_CEILING_ALLOW_TOKENS`` /
#: ``CEILING_DENY_TOKENS`` / ``WORKSPACE_CEILING_LEGACY_VALUE_ALIASES``, read
#: through ``security.permission_axis.normalize_ceiling``.  No per-resource
#: table is kept here: the ceiling has no levels, so validation accepts a bool
#: and a legacy string only when the single parser resolves it honestly.

#: Legacy permission resources removed from the workspace-ceiling surface.
#: ``git_read`` / ``git_write`` folded onto the canonical ``git`` ceiling;
#: ``system`` / ``execution`` ceilings no longer exist (system inspection
#: is unconditionally available; execution is not user-configurable).
_REMOVED_LEGACY_RESOURCES: Tuple[str, ...] = (
    "git_read",
    "git_write",
    "system",
    "execution",
)

#: Valid per-resource ``execution_mode`` vocabulary (renamed from the retired
#: ``default_execution_context``).  ``"container"`` runs a resource's work
#: inside its resource container; ``"host"`` runs it on the host.
_EXECUTION_MODES: Tuple[str, ...] = ("container", "host")


def _validate_execution_mode(entries: Any) -> None:
    """Reject any array-catalog entry whose ``execution_mode`` is invalid.

    Raises ``ValueError`` naming the offending entry and value so a malformed
    catalog fails loudly at load time instead of silently defaulting.  Non-list
    inputs are ignored (the legacy dict shape carries no ``execution_mode``).
    """
    if not isinstance(entries, list):
        return
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        mode = entry.get("execution_mode")
        if mode not in _EXECUTION_MODES:
            raise ValueError(
                "resource catalog entry "
                f"{entry.get('name', '<unnamed>')!r} has invalid "
                f"execution_mode {mode!r}; expected one of {list(_EXECUTION_MODES)}"
            )


def _build_legacy_resources(
    catalog_entries: List[Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    """DERIVE the legacy workspace-permission view from B (+ residuals).

    For every array-catalog (B) entry that is not display-only
    (``tty``/``jtag``) the metadata is read straight from B:
    ``name`` <- B ``display_name``; ``description``, ``execution_mode``,
    ``risk_level``, ``ui_category`` and ``required_workspace_switch`` <- the
    matching B fields (R3/R4/E.1).  ``default_permission`` stays a residual
    literal (R1).  ``network``/``mcp`` are ordinary B entries (R13 step 6),
    so every non-display-only resource -- including them -- is derived from
    B here.  A FRESH dict is returned -- never a live reference to a module
    global.
    """
    by_key: Dict[str, Dict[str, Any]] = {}
    for entry in catalog_entries:
        key = entry.get("name")
        if key in _DISPLAY_ONLY_RESOURCES:
            continue
        derived: Dict[str, Any] = {
            "name": entry.get("display_name"),
            "description": entry.get("description"),
            "default_permission": _RESIDUAL_DEFAULT_PERMISSIONS.get(key, "banned"),
            "risk_level": entry.get("risk_level"),
            "ui_category": entry.get("ui_category"),
            "required_workspace_switch": entry.get("required_workspace_switch"),
        }
        mode = entry.get("execution_mode")
        if mode is not None:
            derived["execution_mode"] = mode
        by_key[key] = derived
    ordered: Dict[str, Dict[str, Any]] = {
        key: by_key[key] for key in _LEGACY_RESOURCE_ORDER if key in by_key
    }
    for key, value in by_key.items():
        if key not in ordered:
            ordered[key] = value
    return ordered


def load_resource_catalog() -> Dict[str, Any]:
    """Load the resource catalog JSON (uncached, always re-read).

    Shim: if the file still carries the legacy dict shape it is returned
    as-is; if it carries the NEW array shape, the legacy dict view
    ``{"schema_version": 1, "permission_levels": ["banned", "ask", "read",
    "write"], "resources": <derived from B + residuals>}`` is DERIVED (see
    ``_build_legacy_resources``) so the permission machinery keeps its legacy
    tool-level semantics while B stays the single metadata store.

    Every array entry's ``execution_mode`` is validated against
    ``_EXECUTION_MODES`` (``container`` | ``host``); an invalid value raises
    ``ValueError`` rather than being silently defaulted.
    """
    with open(_CATALOG_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict):
        return data
    _validate_execution_mode(data)
    # Wrapper literals (R5): the legacy historical shape contract.  Kept
    # EXACTLY as-is and deliberately NOT derived from A, whose ``git``
    # vocabulary is a 5-item list including ``write_on_feature_branch``.
    return {
        "schema_version": 1,
        "permission_levels": ["banned", "ask", "read", "write"],
        "resources": _build_legacy_resources(data),
    }


@lru_cache(maxsize=1)
def get_resource_catalog() -> Dict[str, Any]:
    """Return the resource catalog (cached for the process lifetime)."""
    return load_resource_catalog()


def catalog_permission_levels() -> List[str]:
    """Return the valid permission levels in canonical order."""
    return list(get_resource_catalog().get("permission_levels", []))


def catalog_resource_names() -> List[str]:
    """Return the canonical resource names (legacy tool-level grains)."""
    return list(get_resource_catalog().get("resources", {}).keys())


def catalog_entry(name: str) -> Optional[Dict[str, Any]]:
    """Return the catalog entry dict for *name*, or None if unknown."""
    return get_resource_catalog().get("resources", {}).get(name)


def catalog_default_permissions() -> Dict[str, Any]:
    """Return ``{resource_name: default_permission}`` for every resource.

    Values are the per-resource defaults: strings for level-based resources
    and a boolean for the ``container`` ceiling.
    """
    defaults: Dict[str, Any] = {}
    for name, entry in get_resource_catalog().get("resources", {}).items():
        defaults[name] = entry.get("default_permission", "banned")
    return defaults


def validate_workspace_permissions(
    permissions: Dict[str, Any],
) -> Tuple[Dict[str, Any], List[str]]:
    """Validate and normalise a workspace-permission mapping.

    ``permissions`` maps a resource name to its requested ceiling.  The
    workspace ceiling is BINARY (design §4): every accepted value is a real
    boolean -- ``True`` allows the grain, ``False`` denies it.  A legacy
    STRING ceiling is accepted only when it resolves honestly to a bool
    through ``permission_axis.normalize_ceiling`` (the grain's top /
    unrestricted token -> ``True``; an honest deny token such as ``banned``
    -> ``False``).  Anything else -- a level BOUND the binary ceiling cannot
    express (e.g. ``git``'s ``read``), ``ask`` (a session level, never a
    ceiling), an unknown token or a nested (policy-bearing) value -- is
    REJECTED with the named report line, so a bound is never silently turned
    into a permit.

    - the removed legacy grains ``git_read`` / ``git_write`` / ``system`` /
      ``execution`` are rejected with a legacy-removed hint (``git_read``/
      ``git_write`` point at ``git``; ``system``/``execution`` have no
      ceiling anymore);
    - ``container`` is a boolean-only ceiling: real booleans pass through;
      any string level is rejected by name;
    - ``docker`` is a legacy alias of ``container``: its value is read
      through the SAME ceiling parser and stored as ``container``.

    Returns ``(normalized, errors)`` where *normalized* holds the boolean
    ceilings and *errors* lists every rejected one.  Unknown resource names
    and invalid levels are reported, never silently dropped.
    """
    errors: List[str] = []
    normalized: Dict[str, Any] = {}
    if not isinstance(permissions, dict):
        return {}, ["permissions must be an object mapping resource name to level"]
    known = set(catalog_resource_names())
    for name, level in permissions.items():
        if isinstance(level, dict):
            # The workspace ceiling is BINARY: the policy axis is session-level
            # only.  A nested (policy-bearing) ceiling value is refused BY NAME
            # -- ``to_wire`` keeps a policy of ``allow`` flat, so a nested
            # value can only be carrying a policy the ceiling cannot honour.
            errors.append(
                f"resource '{name}': "
                + permission_axis.CEILING_BINARY_REFUSAL.format(value=level)
            )
            continue
        if name == "docker":
            # Legacy alias of the boolean ``container`` ceiling: the value is
            # read through the SAME ceiling parser, so ``write``/``full`` ->
            # True, ``banned``/``deny``/``none``/``false`` -> False and a
            # level bound (``read``/``ask``) is refused BY NAME -- never
            # silently turned into a permit.
            permitted, report = permission_axis.normalize_ceiling("container", level)
            if report is not None:
                errors.append(
                    f"resource 'docker' (legacy alias of 'container'): {report}"
                )
                continue
            normalized["container"] = permitted
            continue
        if name in _REMOVED_LEGACY_RESOURCES:
            # Removed ceiling grains: always rejected with a hint naming the
            # canonical replacement so stale configs/UI payloads get a
            # precise 422 instead of a generic 'unknown resource'.
            hint = "; use 'git'" if name in ("git_read", "git_write") else ""
            errors.append(
                f"legacy permission resource '{name}' is no longer supported"
                f"{hint}"
            )
            continue
        if name not in known:
            errors.append(f"unknown resource '{name}'")
            continue
        if name == "container":
            if isinstance(level, bool):
                normalized[name] = level
                continue
            # String ceilings are rejected (fail closed) rather than
            # normalised: ``container`` is boolean-only.  Legacy string
            # configs must use the ``docker`` alias (or the stored boolean
            # form) to be accepted.
            errors.append(
                f"invalid level '{level}' for resource 'container' (expected a boolean)"
            )
            continue
        # Every other grain: the stored value is read as a BINARY ceiling by
        # the single ceiling parser.  A bool passes through; a legacy string
        # is accepted only when it resolves honestly (its top/unrestricted
        # token -> True, an honest deny token -> False); a bound, an ``ask``
        # ceiling or an unknown token is refused with the named report line.
        permitted, report = permission_axis.normalize_ceiling(name, level)
        if report is not None:
            errors.append(f"resource '{name}': {report}")
            continue
        normalized[name] = permitted
    return normalized, errors



def validate_workspace_resource_placement(
    raw: Any,
) -> Tuple[Dict[str, str], List[str]]:
    """Validate and normalise a workspace ``resource_placement`` mapping.

    ``raw`` is the ``resource_placement`` value from a workspace config (the
    PUT body's field or the stored ``config.json`` key).  The setting is a
    workspace ceiling on WHERE a resource may run, orthogonal to the ceiling,
    the grant and the kill switch (design: ``.thoughtmachine/working_docs/
    resource-placement-design-2026-12-31.md``); the closed vocabulary is
    ``container`` | ``host`` | ``disabled``.

    Fail-closed on every axis, and nothing is silently dropped:

    - a non-object value is refused, never coerced to an empty map;
    - an unknown resource name is refused BY NAME;
    - a ``display_only`` resource (which carries no declared placement) is
      refused BY NAME;
    - a value outside the closed vocabulary is refused with the closed set
      printed;
    - a value that WIDENS the resource's declared placement (``host`` for a
      resource declared ``container``, or the reverse) is refused with both
      placements printed -- the workspace setting may only narrow.

    Returns ``(normalised, errors)``, the same shape as
    :func:`validate_workspace_permissions`.
    """
    errors: List[str] = []
    normalized: Dict[str, str] = {}
    if not isinstance(raw, dict):
        return {}, [
            "resource_placement must be an object mapping resource name to "
            "placement"
        ]
    from security.resource_placement import (
        PLACEMENT_VALUES,
        declared_placement,
        is_known_resource,
    )

    for name, value in raw.items():
        declared = declared_placement(name)
        if declared is None:
            if is_known_resource(name):
                errors.append(
                    f"resource '{name}': display-only resource carries no "
                    "placement"
                )
            else:
                errors.append(
                    f"unknown resource '{name}' in resource_placement"
                )
            continue
        if not isinstance(value, str) or value not in PLACEMENT_VALUES:
            errors.append(
                f"resource '{name}': invalid placement '{value}' "
                f"(expected one of {PLACEMENT_VALUES})"
            )
            continue
        if value == "disabled" or value == declared:
            normalized[name] = value
            continue
        errors.append(
            f"resource '{name}': placement '{value}' is not available -- "
            f"declared placement is '{declared}'"
        )
    return normalized, errors
