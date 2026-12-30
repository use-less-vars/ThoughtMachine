# tools/resource_registry.py
"""The resource scope ladder: global definition -> workspace import.

Authority runs one way only, narrow never widen.  A resource (today: a
``SolverDefinition``, or a VAULT-authored user resource of kind
:data:`VAULT_RESOURCE_KIND`) is declared ONCE, in the GLOBAL layer -- for a
solver that is ``tools.host_solver_tool.SOLVER_DEFINITIONS`` (the existing table
is the global layer and is never duplicated here), for a user resource it is the
vault file ``<vault_root>/resources/<name>.json`` read through slice 1's loader
-- and a workspace reaches it only by IMPORTING it: a BARE REFERENCE pinned to
the definition's revision, held in the workspace ``config.json`` key
``resources``::

    {"resources": [{"kind": "solver", "name": "python", "revision": "<hash>"}]}
    {"resources": [{"name": "hello_world", "revision": "<hash>", "enabled": true}]}

An import is not a copy and carries no override: the definition is always the
global one, and the revision (plus ``enabled``) is the whole of the workspace's
say over it.  An entry WITHOUT a ``kind`` is a user-resource import and is
addressed by :data:`VAULT_RESOURCE_KIND`.

Every layer is read at the MOMENT OF USE, every call, never cached:

* the global definition: the declared table, by reference -- or, for a user
  resource, the vault file through ``thoughtmachine.user_resources``;
* the workspace import: ``tools.host_resource_policy.load_workspace_config``,
  re-read on every call.

A changed or removed definition REFUSES at use; it is never re-resolved
silently to a different definition.  Every refusal names the layer that refused
(the same discipline as ``security/security_gate.py:802-814``):

* ``global definition``           -- no such definition is declared;
* ``vault definition``            -- the vault declares no readable definition;
* ``workspace import``            -- the workspace does not import this resource;
* ``workspace import disabled``   -- imported, but ``enabled`` is false;
* ``workspace import revision``   -- imported, but the definition has changed
  since the import was pinned.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, is_dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple, Union

#: The layer labels.  Every refusal carries exactly one of these.
LAYER_GLOBAL_DEFINITION = "global definition"
LAYER_VAULT_DEFINITION = "vault definition"
LAYER_WORKSPACE_IMPORT = "workspace import"
LAYER_WORKSPACE_IMPORT_DISABLED = "workspace import disabled"
LAYER_WORKSPACE_IMPORT_REVISION = "workspace import revision"

#: The ladder ``kind`` a VAULT-authored user resource is addressed by.  A
#: stored import entry without a ``kind`` (the slice-2 shape
#: ``{"name", "revision", "enabled", "imported_at"}``) is one of these.
VAULT_RESOURCE_KIND = "resource"

#: The import report's vocabulary (the credential-reference report's shape).
STATUS_OK = "ok"
STATUS_DANGLING = "dangling"
REASON_REVISION_STALE = "revision_stale"
REASON_DEFINITION_UNAVAILABLE = "definition_unavailable"

#: Length of the revision hash kept on the import reference.
REVISION_LENGTH = 16

#: The workspace config key holding the import references.
WORKSPACE_CONFIG_KEY = "resources"


def definition_revision(definition: Any) -> str:
    """Return the stable content hash of a definition (pure, no I/O).

    The hash is sha256 over the definition's frozen fields serialized in a
    fixed canonical order (``json.dumps(sort_keys=True)``), truncated to
    ``REVISION_LENGTH`` hex characters.  Two definitions with the same fields
    always hash alike; any change to any field changes the hash, which is what
    makes a pinned import detect a changed definition.
    """
    if not is_dataclass(definition):
        raise TypeError("definition_revision needs a dataclass definition")
    canonical = json.dumps(asdict(definition), sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:REVISION_LENGTH]


def global_definition(kind: str, name: str) -> Optional[Any]:
    """Return the GLOBAL definition for ``(kind, name)``, or ``None``.

    The global layer IS the existing ``SOLVER_DEFINITIONS`` table; nothing is
    copied or re-declared here.  The import is lazy so this module and
    ``tools.host_solver_tool`` do not import each other at module load.
    """
    from tools.host_solver_tool import SOLVER_DEFINITIONS

    return SOLVER_DEFINITIONS.get((kind, name))


def vault_definition(name: str) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Return ``(definition, problem)`` for the VAULT user resource *name*.

    The definition IS slice 1's: read from
    ``<vault_root>/resources/<name>.json`` through
    ``thoughtmachine.user_resources.load_user_resources`` on EVERY call -- never
    a copy, never cached -- and its revision is slice 1's computed revision.
    ``problem`` names why the vault could not answer (an absent or unreadable
    directory, an ill-shaped body, or no definition of that name).  Never raises.
    """
    from thoughtmachine.user_resources import (
        UserResourceInvalid,
        load_user_resources,
    )

    try:
        definitions = load_user_resources()
    except (UserResourceInvalid, OSError) as exc:
        return None, str(exc)
    definition = definitions.get(name)
    if definition is None:
        return None, f"the vault defines no resource named {name!r}"
    return definition, None


def _read_imports(
    workspace_id: str,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Return ``(imports, malformed)`` for the stored import references.

    One read of ``<vault_root>/workspaces/<id>/config.json`` per call through
    ``tools.host_resource_policy.load_workspace_config``, never a cached copy.
    Fail-closed: a missing workspace id, a missing key, a non-list value or any
    malformed entry contributes NO import.  An entry WITHOUT a ``kind`` is a
    slice-2 user-resource import and is addressed by
    :data:`VAULT_RESOURCE_KIND`; an entry WITH a ``kind`` keeps the strict
    ``{"kind", "name", "revision"}`` rules.  ``malformed`` NAMES every entry
    that contributed nothing, where it can be named.  Never raises.
    """
    if not workspace_id:
        return [], []
    try:
        from tools.host_resource_policy import load_workspace_config

        config = load_workspace_config(workspace_id)
    except Exception:
        return [], []
    if not isinstance(config, dict):
        return [], []
    raw = config.get(WORKSPACE_CONFIG_KEY)
    if not isinstance(raw, list):
        return [], []

    imports: List[Dict[str, Any]] = []
    malformed: List[str] = []
    for index, entry in enumerate(raw):
        if not isinstance(entry, dict):
            malformed.append(f"entry {index}: not a JSON object")
            continue
        kind = entry["kind"] if "kind" in entry else VAULT_RESOURCE_KIND
        name = entry.get("name")
        revision = entry.get("revision")
        enabled = entry.get("enabled", True)
        imported_at = entry.get("imported_at")
        problem = None
        if not (isinstance(kind, str) and kind):
            problem = "no usable kind"
        elif not (isinstance(name, str) and name):
            problem = "no usable name"
        elif not (isinstance(revision, str) and revision):
            problem = "no usable revision"
        elif not isinstance(enabled, bool):
            problem = "enabled is not a JSON boolean"
        if problem is not None:
            label = f"entry {index}"
            if isinstance(name, str) and name:
                label += f" ({name!r})"
            malformed.append(f"{label}: {problem}")
            continue
        imports.append(
            {
                "kind": kind,
                "name": name,
                "revision": revision,
                "enabled": enabled,
                "imported_at": imported_at if isinstance(imported_at, str) else None,
            }
        )
    return imports, malformed


def workspace_resource_imports(workspace_id: str) -> List[Dict[str, Any]]:
    """Return the workspace's resource imports, re-read from config on EVERY call.

    Reads ``<vault_root>/workspaces/<id>/config.json`` through
    ``tools.host_resource_policy.load_workspace_config`` -- one read per call,
    never a cached copy.  Fail-closed: a missing workspace id, a missing key, a
    non-list value or any malformed entry contributes NO import.  Never raises.
    """
    imports, _malformed = _read_imports(workspace_id)
    return imports


@dataclass(frozen=True)
class ResolvedResource:
    """A resource the ladder resolved: the definition plus the import reference."""

    kind: str
    name: str
    definition: Any
    revision: str
    pinned_revision: str


@dataclass(frozen=True)
class ResourceRefusal:
    """A refusal that NAMES the layer which refused."""

    layer: str
    kind: str
    name: str
    message: str


def _load_definition(
    kind: str, name: str
) -> Tuple[Optional[Any], Optional[str], Optional[str]]:
    """Return ``(definition, revision, problem)`` for ``(kind, name)``.

    The vault kind is read from the vault on EVERY call, through slice 1's
    loader, and its revision is slice 1's computed revision; the solver kind
    keeps the declared ``SOLVER_DEFINITIONS`` table and the dataclass revision.
    """
    if kind == VAULT_RESOURCE_KIND:
        definition, problem = vault_definition(name)
        if definition is None:
            return None, None, problem
        return definition, definition["revision"], None
    definition = global_definition(kind, name)
    if definition is None:
        return None, None, "no such definition is declared"
    return definition, definition_revision(definition), None


def _drift_sentence(name: str, pinned: str, current: str) -> str:
    """The ruling-3 drift sentence (design section 3), emitted verbatim."""
    return (
        f'resource "{name}" is imported at revision {pinned}, but the vault '
        f"definition is now {current} \u2014 re-import the resource in this "
        "workspace before calling it (field: revision)"
    )


def _layered(layer: str, kind: str, name: str, sentence: str) -> ResourceRefusal:
    """A refusal whose message LEADS with *sentence* and NAMES *layer*."""
    return ResourceRefusal(
        layer=layer,
        kind=kind,
        name=name,
        message=f"{sentence} (refused by the {layer} layer)",
    )


def _utc_now() -> str:
    """Return the current UTC time as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


def resolve_resource(
    workspace_id: str, kind: str, name: str
) -> Union[ResolvedResource, ResourceRefusal]:
    """Walk the ladder for ``(kind, name)`` and return the resource or a refusal.

    Order: the definition (global table, or the vault file for
    :data:`VAULT_RESOURCE_KIND`), then the workspace import, then the pinned
    revision.  The refusal is a typed :class:`ResourceRefusal` whose ``layer``
    names which layer refused; a definition that changed under a live import
    refuses instead of re-resolving.
    """
    definition, current, problem = _load_definition(kind, name)
    if definition is None:
        if kind == VAULT_RESOURCE_KIND:
            return ResourceRefusal(
                layer=LAYER_VAULT_DEFINITION,
                kind=kind,
                name=name,
                message=(
                    f"resource '{kind}/{name}' is refused by the "
                    f"{LAYER_VAULT_DEFINITION} layer: {problem}"
                ),
            )
        return ResourceRefusal(
            layer=LAYER_GLOBAL_DEFINITION,
            kind=kind,
            name=name,
            message=(
                f"resource '{kind}/{name}' is refused by the {LAYER_GLOBAL_DEFINITION} "
                "layer: no such definition is declared"
            ),
        )

    match = None
    for entry in workspace_resource_imports(workspace_id):
        if entry["kind"] == kind and entry["name"] == name:
            match = entry
            break
    if match is None:
        if kind == VAULT_RESOURCE_KIND:
            return _layered(
                LAYER_WORKSPACE_IMPORT,
                kind,
                name,
                f'resource "{name}" is not imported in this workspace',
            )
        return ResourceRefusal(
            layer=LAYER_WORKSPACE_IMPORT,
            kind=kind,
            name=name,
            message=(
                f"resource '{kind}/{name}' is refused by the {LAYER_WORKSPACE_IMPORT} "
                f"layer: workspace '{workspace_id}' does not import it"
            ),
        )
    if not match["enabled"]:
        return _layered(
            LAYER_WORKSPACE_IMPORT_DISABLED,
            kind,
            name,
            f'resource "{name}" is disabled in this workspace',
        )

    pinned = match["revision"]
    if current != pinned:
        if kind == VAULT_RESOURCE_KIND:
            return _layered(
                LAYER_WORKSPACE_IMPORT_REVISION,
                kind,
                name,
                _drift_sentence(name, pinned, current),
            )
        return ResourceRefusal(
            layer=LAYER_WORKSPACE_IMPORT_REVISION,
            kind=kind,
            name=name,
            message=(
                f"resource '{kind}/{name}' is refused by the "
                f"{LAYER_WORKSPACE_IMPORT_REVISION} layer: the workspace import pins "
                f"revision {pinned}, but the global definition is now at {current}"
            ),
        )

    return ResolvedResource(
        kind=kind,
        name=name,
        definition=definition,
        revision=current,
        pinned_revision=pinned,
    )


def resource_imports_report(workspace_id: str) -> Dict[str, Any]:
    """Return the pin/drift report for the workspace's stored imports.

    Every stored import is listed whether or not it still resolves: an import
    whose definition changed under it is reported ``status: dangling`` with
    ``reason: revision_stale``, NAMING the pinned and the current revision, and
    is never auto-pruned or silently re-pinned (ruling 3).  ``malformed`` names
    every stored entry that pins nothing.  Read at the moment of use, like every
    other read in this module.
    """
    imports, malformed = _read_imports(workspace_id)
    rows: List[Dict[str, Any]] = []
    for entry in imports:
        kind, name = entry["kind"], entry["name"]
        definition, current, problem = _load_definition(kind, name)
        row: Dict[str, Any] = {
            "kind": kind,
            "name": name,
            "revision": entry["revision"],
            "current_revision": current,
            "enabled": entry["enabled"],
            "imported_at": entry["imported_at"],
            "status": STATUS_OK,
        }
        if definition is None:
            row["status"] = STATUS_DANGLING
            row["reason"] = REASON_DEFINITION_UNAVAILABLE
            row["message"] = (
                f"resource '{kind}/{name}' has no readable definition: {problem}"
            )
        elif current != entry["revision"]:
            row["status"] = STATUS_DANGLING
            row["reason"] = REASON_REVISION_STALE
            row["message"] = _drift_sentence(name, entry["revision"], current)
        rows.append(row)
    return {
        "workspace_id": workspace_id,
        "imports": rows,
        "malformed": malformed,
        "resolved_at": _utc_now(),
    }
