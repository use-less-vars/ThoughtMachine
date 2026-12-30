"""Workspace-side user resource IMPORTS (Contract 10, slice 2: receipt 2 "import").

Receipt 1 ("define", ``thoughtmachine/user_resources.py``) made a hand-authored
``<vault>/resources/<name>.json`` a *definition* with a COMPUTED revision.  This
module lands the second step only: a workspace IMPORTS that definition BY
REFERENCE, pinned to the revision it reviewed.

What the import records
-----------------------
``resources`` in ``<vault>/workspaces/<ws_id>/config.json`` -- the key
``tools/resource_registry.py::WORKSPACE_CONFIG_KEY`` already reads -- as a list
of ``{"name": <str>, "revision": <16-hex>, "enabled": <bool>, "imported_at":
<iso timestamp>}``.  NO definition body is copied: the body stays in the vault
and is re-read on every call, so an import can never become a second source of
truth for the definition.

Refusals (fail-closed, and the workspace file is untouched)
----------------------------------------------------------
Every refusal happens BEFORE any write, so a refused import leaves
``config.json`` BYTE-IDENTICAL:

* the name has no definition in the vault ``resources`` directory -> names
  ``name``;
* the pinned revision is absent, or is not the CURRENT computed revision ->
  names ``revision`` and quotes both the pin and the current value (the
  design's stale sentence: "re-import the resource in this workspace before
  calling it");
* a credential named in ``needs.credentials`` does not resolve in the workspace
  or global credential store -> names ``needs.credentials`` (the credentials
  check reuses ``workspace_references.credential_location``, the one probe the
  reference surface already owns);
* the definition itself is ill-shaped (e.g. a verb placeholder naming no
  declared argument) -> the define-time refusal of
  ``thoughtmachine/user_resources.py``, naming file and field.

A prose edit (``title``/``description``) does not change the computed revision,
so it does not make a pin stale (ruling 2).

What this module deliberately does NOT do (later receipts): it does not make a
vault definition into authority in the ladder (receipt 3 -- ``resolve_resource``
has no vault layer yet), does not report drift or offer a verb, does not gate,
does not spawn.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from thoughtmachine.user_resources import (
    UserResourceInvalid,
    load_user_resources,
)
from thoughtmachine.workspace_references import credential_location

#: Key in ``<vault>/workspaces/<id>/config.json`` holding the resource imports.
#: The key ``tools/resource_registry.py::WORKSPACE_CONFIG_KEY`` already reads.
USER_RESOURCE_REFERENCES_KEY = "resources"

#: The fields one stored import entry carries.
ENTRY_KEYS: tuple = ("name", "revision", "enabled", "imported_at")


class UserResourceReferenceInvalid(UserResourceInvalid):
    """A refused user-resource import.

    A subclass of slice 1's :class:`UserResourceInvalid`, so a caller that
    catches the define-time refusal type catches this one too; the message is
    the same ``<file>: <field>: <message>`` shape.
    """

    def __init__(self, source: str, field: str, message: str) -> None:
        self.source = source
        self.field = field
        super().__init__(f"{source}: {field}: {message}")


def _fail(source: str, field: str, message: str) -> UserResourceReferenceInvalid:
    return UserResourceReferenceInvalid(source, field, message)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _config_path(workspace_id: str) -> Path:
    """Return ``<vault>/workspaces/<id>/config.json`` (the ceiling file)."""
    from thoughtmachine.workspace_capabilities import _workspace_dir

    return _workspace_dir(workspace_id) / "config.json"


def resource_entries(raw: Any) -> List[Dict[str, Any]]:
    """Normalise a stored ``resources`` value to entry dicts.

    Accepts the stored ``{"name", "revision", "enabled", "imported_at"}``
    objects and, for a hand-edited file, a bare list of names.  An entry
    without a usable ``name`` is dropped (never silently turned into a
    reference); a bare name carries no pin (``revision: None``) and is treated
    as enabled.
    """
    entries: List[Dict[str, Any]] = []
    if not isinstance(raw, list):
        return entries
    for item in raw:
        if isinstance(item, str):
            entries.append(
                {
                    "name": item,
                    "revision": None,
                    "enabled": True,
                    "imported_at": None,
                }
            )
        elif isinstance(item, Mapping) and isinstance(item.get("name"), str):
            revision = item.get("revision")
            imported_at = item.get("imported_at")
            enabled = item.get("enabled", True)
            entries.append(
                {
                    "name": item["name"],
                    "revision": revision if isinstance(revision, str) else None,
                    "enabled": enabled if isinstance(enabled, bool) else True,
                    "imported_at": imported_at if isinstance(imported_at, str) else None,
                }
            )
    return entries


def load_resource_references(
    workspace_id: str,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Return ``(entries, fail_closed_reason)`` for the stored imports.

    ``fail_closed_reason`` is set when ``config.json`` exists but cannot be
    read: the list is then empty and a caller must NOT read that as "this
    workspace imports nothing".
    """
    path = _config_path(workspace_id)
    if not path.exists():
        return [], None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:  # ValueError: json.JSONDecodeError
        return [], f"{path.name} is not readable JSON: {exc}"
    if not isinstance(raw, dict):
        return [], (
            f"{path.name} root is not a JSON object (got {type(raw).__name__})"
        )
    return resource_entries(raw.get(USER_RESOURCE_REFERENCES_KEY)), None


def _write_json_object(path: Path, data: Dict[str, Any]) -> None:
    """Atomically write *data* to *path* (tmp file in the same dir + replace)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".resources.tmp")
    tmp_path.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    os.replace(str(tmp_path), str(path))


def _check_pin(definition: Mapping[str, Any], revision: Optional[str], source: str) -> str:
    """Refuse a missing or stale revision pin; return the current revision."""
    current = definition["revision"]
    if not isinstance(revision, str) or not revision:
        raise _fail(
            source,
            "revision",
            f"resource {definition['name']!r} must be imported at a pinned "
            f"revision: the vault definition is now {current} -- pass "
            "field: revision (an unpinned import would follow the vault file "
            "silently)",
        )
    if revision != current:
        raise _fail(
            source,
            "revision",
            f"resource {definition['name']!r} is imported at revision "
            f"{revision}, but the vault definition is now {current} -- re-import "
            "the resource in this workspace before calling it (field: revision)",
        )
    return current


def _check_credentials(workspace_id: str, definition: Mapping[str, Any], source: str) -> None:
    """Refuse an import whose declared credential names do not resolve."""
    for name in definition["needs"]["credentials"]:
        resolved_from, reason = credential_location(workspace_id, name)
        if resolved_from is None:
            raise _fail(
                source,
                "needs.credentials",
                f"credential {name!r} declared by resource "
                f"{definition['name']!r} does not resolve: {reason}",
            )


def import_user_resource(
    workspace_id: str,
    name: str,
    revision: Optional[str],
    *,
    enabled: bool = True,
    directory: Optional[Path] = None,
    builtin_names: Optional[Any] = None,
) -> Dict[str, Any]:
    """Record the IMPORT of user resource *name* into *workspace_id*.

    Returns the stored entry.  Raises :class:`UserResourceReferenceInvalid` (a
    :class:`UserResourceInvalid`) on any refusal, and never writes before the
    last check has passed, so a refused import leaves ``config.json``
    byte-identical.  IDEMPOTENT: importing the same ``(name, revision,
    enabled)`` again rewrites nothing.
    """
    path = _config_path(workspace_id)
    source = str(path)

    if not isinstance(enabled, bool):
        raise _fail(source, "enabled", f"{enabled!r} must be a boolean")

    definitions = load_user_resources(directory, builtin_names=builtin_names)
    definition = definitions.get(name)
    if definition is None:
        raise _fail(
            source,
            "name",
            f"no user resource definition named {name!r} in the vault "
            f"resources directory (definitions present: {sorted(definitions)})",
        )

    pinned = _check_pin(definition, revision, source)
    _check_credentials(workspace_id, definition, source)

    try:
        raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError) as exc:
        raise _fail(
            source,
            "<file>",
            f"workspace config is not readable JSON, refusing to import over "
            f"it: {exc}",
        ) from exc
    config = raw if isinstance(raw, dict) else {}
    entries = resource_entries(config.get(USER_RESOURCE_REFERENCES_KEY))

    existing = next((e for e in entries if e["name"] == name), None)
    if (
        existing is not None
        and existing["revision"] == pinned
        and existing["enabled"] is enabled
    ):
        return existing

    entry = {
        "name": name,
        "revision": pinned,
        "enabled": enabled,
        "imported_at": _utc_now(),
    }
    if existing is not None:
        entries = [entry if e["name"] == name else e for e in entries]
    else:
        entries = entries + [entry]
    config[USER_RESOURCE_REFERENCES_KEY] = entries
    try:
        _write_json_object(path, config)
    except OSError as exc:
        raise _fail(source, "<file>", f"cannot write the import: {exc}") from exc
    return entry
