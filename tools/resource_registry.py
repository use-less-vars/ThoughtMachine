# tools/resource_registry.py
"""The resource scope ladder: global definition -> workspace import.

Authority runs one way only, narrow never widen.  A resource (today: a
``SolverDefinition``) is declared ONCE, in the GLOBAL layer
(``tools.host_solver_tool.SOLVER_DEFINITIONS`` -- the existing table is the
global layer and is never duplicated here), and a workspace reaches it only by
IMPORTING it: a BARE REFERENCE pinned to the definition's revision, held in the
workspace ``config.json`` key ``resources``::

    {"resources": [{"kind": "solver", "name": "python", "revision": "<hash>"}]}

An import is not a copy and carries no override: the definition is always the
global one, and the revision is the whole of the workspace's say over it.

Both layers are read at the MOMENT OF USE, every call, never cached:

* the global definition: the declared table, by reference;
* the workspace import: ``tools.host_resource_policy.load_workspace_config``,
  re-read on every call.

A changed or removed global definition REFUSES at use; it is never re-resolved
silently to a different definition.  Every refusal names the layer that refused
(the same discipline as ``security/security_gate.py:802-814``):

* ``global definition``          -- no such definition is declared;
* ``workspace import``           -- the workspace does not import this resource;
* ``workspace import revision``  -- imported, but the definition has changed
  since the import was pinned.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, is_dataclass
from typing import Any, Dict, List, Optional, Union

#: The layer labels.  Every refusal carries exactly one of these.
LAYER_GLOBAL_DEFINITION = "global definition"
LAYER_WORKSPACE_IMPORT = "workspace import"
LAYER_WORKSPACE_IMPORT_REVISION = "workspace import revision"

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


def workspace_resource_imports(workspace_id: str) -> List[Dict[str, str]]:
    """Return the workspace's resource imports, re-read from config on EVERY call.

    Reads ``<vault_root>/workspaces/<id>/config.json`` through
    ``tools.host_resource_policy.load_workspace_config`` -- one read per call,
    never a cached copy.  Fail-closed: a missing workspace id, a missing key, a
    non-list value or any malformed entry contributes NO import.  Never raises.
    """
    if not workspace_id:
        return []
    try:
        from tools.host_resource_policy import load_workspace_config

        config = load_workspace_config(workspace_id)
    except Exception:
        return []
    if not isinstance(config, dict):
        return []
    raw = config.get(WORKSPACE_CONFIG_KEY)
    if not isinstance(raw, list):
        return []
    imports: List[Dict[str, str]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        kind = entry.get("kind")
        name = entry.get("name")
        revision = entry.get("revision")
        if not (isinstance(kind, str) and kind):
            continue
        if not (isinstance(name, str) and name):
            continue
        if not (isinstance(revision, str) and revision):
            continue
        imports.append({"kind": kind, "name": name, "revision": revision})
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


def resolve_resource(
    workspace_id: str, kind: str, name: str
) -> Union[ResolvedResource, ResourceRefusal]:
    """Walk the ladder for ``(kind, name)`` and return the resource or a refusal.

    Order: global definition, then workspace import, then the pinned revision.
    The refusal is a typed :class:`ResourceRefusal` whose ``layer`` names which
    layer refused; a definition that changed under a live import refuses instead
    of re-resolving.
    """
    definition = global_definition(kind, name)
    if definition is None:
        return ResourceRefusal(
            layer=LAYER_GLOBAL_DEFINITION,
            kind=kind,
            name=name,
            message=(
                f"resource '{kind}/{name}' is refused by the {LAYER_GLOBAL_DEFINITION} "
                "layer: no such definition is declared"
            ),
        )

    pinned = None
    for entry in workspace_resource_imports(workspace_id):
        if entry["kind"] == kind and entry["name"] == name:
            pinned = entry["revision"]
            break
    if pinned is None:
        return ResourceRefusal(
            layer=LAYER_WORKSPACE_IMPORT,
            kind=kind,
            name=name,
            message=(
                f"resource '{kind}/{name}' is refused by the {LAYER_WORKSPACE_IMPORT} "
                f"layer: workspace '{workspace_id}' does not import it"
            ),
        )

    current = definition_revision(definition)
    if current != pinned:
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
