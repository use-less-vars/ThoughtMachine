"""Workspace import-surface references: credential names and provider ids.

A workspace "imports" a credential or a provider BY REFERENCE: it records the
NAME of a credential or the ID of a provider profile and copies nothing.  This
module is the pure logic behind the six ``/api/workspace/{ws_id}/...``
reference routes appended to ``web_ui/backend/workspace_routes.py``; it holds no
HTTP, no fastapi and no pydantic, so it can be imported by anything.

Where the references live
-------------------------
``credential_references`` in ``<vault>/workspaces/<ws_id>/config.json``
    A list of ``{"name": <credential name>, "imported_at": <iso timestamp>}``.
    A credential VALUE is never accepted, stored or returned here: the value
    stays in ``<vault>/credentials/<ws_id>/<name>`` or
    ``<vault>/credentials/global/<name>`` and is read per call by the port
    (``thoughtmachine/host_port.py`` via ``agent/credentials/injector.py``).

``allowed_providers`` in ``<vault>/workspaces/<ws_id>/capabilities.json``
    The EXISTING capability list (``thoughtmachine/workspace_capabilities.py``)
    reused as the provider reference list, so there is ONE list and not two.
    It holds provider ids only.

Honest limits (measured, not invented)
-------------------------------------
* ``allowed_providers`` is INERT: no gate, port or spawn path reads it.  Its
  capability docstring says "empty means all configured providers are allowed",
  which is the opposite of what a reference manifest means (empty = nothing
  referenced); because nothing enforces it, this surface is a VISIBILITY record
  and never a grant.  A ``resolved`` status says the target EXISTS, not that
  its use is permitted -- permission stays with the workspace ceiling
  (``config.json['permissions']``, the existing ``PUT /{ws_id}/permissions``
  route) and the session grants.
* ``allowed_providers`` carries ids only, so a provider reference row has no
  honest ``imported_at``: it is ``None`` (a second, timestamped list would be
  the second provider list the operator decision forbids).
* Nothing here invents an at-use gate.  Fail-closed at use already happens
  where it should: ``CredentialInjector.resolve`` raises ``CredentialError``
  when the credential file is absent (``agent/credentials/injector.py:97``) and
  the spawn path raises ``ProviderNotFoundError`` for an unknown provider id
  (``llm_providers/factory.py:108-113``).
* A reference whose target was later deleted still LISTS, with
  ``status: "dangling"`` plus a ``reason``, and is never auto-pruned.  It is
  simply not usable, because the use paths above never consult this file.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from thoughtmachine.validation import validate_single_path_segment
from thoughtmachine.workspace_capabilities import (
    WorkspaceCapabilities,
    _capabilities_path,
    _workspace_dir,
)

# ── Storage keys ─────────────────────────────────────────────────────────────

#: Key in ``<vault>/workspaces/<id>/config.json`` holding the credential refs.
CREDENTIAL_REFERENCES_KEY = "credential_references"

#: Key in ``<vault>/workspaces/<id>/capabilities.json`` holding the provider
#: refs.  It is the EXISTING capability field, reused -- never a second list.
PROVIDER_REFERENCES_KEY = "allowed_providers"

# ── Status vocabulary ────────────────────────────────────────────────────────

#: The referenced target exists (and, for a credential, where it resolves).
STATUS_RESOLVED = "resolved"
#: The referenced target does not exist any more; the row carries a ``reason``.
STATUS_DANGLING = "dangling"

CREDENTIAL_RESOLVED_FROM_WORKSPACE = "workspace"
CREDENTIAL_RESOLVED_FROM_GLOBAL = "global"

# ── Error-code vocabulary (the proposal's four, no more) ─────────────────────
#
# ``*_not_found``: the target of the import probe (credential file / provider
# id) does not exist, and -- on DELETE -- the reference is not declared.
# ``*_missing``: the request does not carry a usable reference name/id.
CODE_CREDENTIAL_NOT_FOUND = "credential_not_found"
CODE_CREDENTIAL_MISSING = "credential_missing"
CODE_PROVIDER_NOT_FOUND = "provider_not_found"
CODE_PROVIDER_MISSING = "provider_missing"


class WorkspaceReferenceError(Exception):
    """A refused reference operation, carrying the proposal's error *code*.

    The HTTP layer renders ``as_error()`` into the neighbours' refusal shape
    ``detail={"errors": [{"code": ..., "message": ...}]}``.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def as_error(self) -> Dict[str, str]:
        return {"code": self.code, "message": self.message}


# ── Filesystem helpers ───────────────────────────────────────────────────────


def _config_path(workspace_id: str) -> Path:
    """Return ``<vault>/workspaces/<id>/config.json`` (the ceiling file)."""
    return _workspace_dir(workspace_id) / "config.json"


def _utc_now() -> str:
    """Return the current UTC time as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _read_json_object(
    path: Path,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Return ``(data, error)`` for a JSON-object file.

    ``(None, None)`` -- the file is ABSENT (an empty store, not a failure).
    ``(data, None)`` -- parsed JSON object.
    ``(None, reason)`` -- the file is present but unreadable, or its root is
    not a JSON object.  Callers choose: the read paths report the reason as
    ``fail_closed_reason``, the write paths fall back to an empty object
    exactly like the existing ``PUT /{ws_id}/permissions`` route does.
    """
    if not path.exists():
        return None, None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:  # ValueError: json.JSONDecodeError
        return None, f"{path.name} is not readable JSON: {exc}"
    if not isinstance(raw, dict):
        return None, (
            f"{path.name} root is not a JSON object (got {type(raw).__name__})"
        )
    return raw, None


def _write_json_object(path: Path, data: Dict[str, Any]) -> None:
    """Atomically write *data* to *path* (tmp file in the same dir + replace)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".refs.tmp")
    tmp_path.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    os.replace(str(tmp_path), str(path))


# ── Credential references ────────────────────────────────────────────────────


def _credential_entries(raw: Any) -> List[Dict[str, Any]]:
    """Normalise a stored ``credential_references`` value to entry dicts.

    Accepts the stored ``{"name": ..., "imported_at": ...}`` objects and, for a
    hand-edited file, a bare list of names.  Anything else in the list is
    ignored (never silently turned into a reference).
    """
    entries: List[Dict[str, Any]] = []
    if not isinstance(raw, list):
        return entries
    for item in raw:
        if isinstance(item, str):
            entries.append({"name": item, "imported_at": None})
        elif isinstance(item, dict) and isinstance(item.get("name"), str):
            imported_at = item.get("imported_at")
            entries.append({
                "name": item["name"],
                "imported_at": imported_at if isinstance(imported_at, str) else None,
            })
    return entries


def load_credential_references(
    workspace_id: str,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Return ``(entries, fail_closed_reason)`` for the stored credential refs.

    ``fail_closed_reason`` is set when ``config.json`` exists but cannot be
    read: the list is then empty and the caller must not read that as "this
    workspace imports nothing".
    """
    data, error = _read_json_object(_config_path(workspace_id))
    if error:
        return [], (
            "workspace config.json is unreadable, so the credential reference "
            f"list cannot be resolved: {error}"
        )
    return _credential_entries((data or {}).get(CREDENTIAL_REFERENCES_KEY)), None


def credential_location(
    workspace_id: str, name: str
) -> Tuple[Optional[str], Optional[str]]:
    """Return ``(resolved_from, reason)`` for credential *name*.

    Exactly one of the two is ``None``.  The two credential stores are probed
    in the injector's own resolution order -- ``credentials/<ws_id>/<name>``
    first, then ``credentials/global/<name>`` -- using the injector's own
    directory attributes, so the two locations cannot drift apart.

    Only file PRESENCE is checked: no credential value is read here (the value
    is the port's business, and a listing route has no reason to touch it).
    """
    problem = validate_single_path_segment(name, kind="credential name")
    if problem:
        return None, problem
    if "\0" in name:
        return None, "credential name must not contain a null byte"

    # Imported lazily: the injector imports the vault layer.
    from agent.credentials.injector import CredentialInjector

    injector = CredentialInjector(workspace_id)
    for scope, directory in (
        (CREDENTIAL_RESOLVED_FROM_WORKSPACE, injector.credentials_dir),
        (CREDENTIAL_RESOLVED_FROM_GLOBAL, injector.global_credentials_dir),
    ):
        if (directory / name).is_file():
            return scope, None
    return None, (
        f"credential '{name}' not found in the workspace or global "
        "credential store"
    )


def credential_references_report(workspace_id: str) -> Dict[str, Any]:
    """Return the ``GET /{ws_id}/credential-references`` payload.

    Every stored reference is listed, resolved or not: a reference whose
    credential file is gone is reported ``dangling`` with a ``reason`` and is
    never auto-pruned.
    """
    entries, fail_closed_reason = load_credential_references(workspace_id)
    rows: List[Dict[str, Any]] = []
    for entry in entries:
        name = entry["name"]
        resolved_from, reason = credential_location(workspace_id, name)
        row: Dict[str, Any] = {
            "name": name,
            "status": STATUS_RESOLVED if resolved_from else STATUS_DANGLING,
            "resolved_from": resolved_from,
            "imported_at": entry.get("imported_at"),
        }
        if resolved_from is None:
            row["reason"] = reason
        rows.append(row)
    return {
        "workspace_id": workspace_id,
        "references": rows,
        "fail_closed_reason": fail_closed_reason,
        "resolved_at": _utc_now(),
    }


def add_credential_reference(workspace_id: str, name: str) -> Dict[str, Any]:
    """Record credential *name* as a reference; return the fresh report.

    Refuses (``credential_not_found``) when no credential of that name exists
    in either store.  IDEMPOTENT: re-importing a name that is already
    referenced changes nothing -- no duplicate row, and the original
    ``imported_at`` is kept.

    A write reads fail-soft, exactly like the existing ``PUT /{ws_id}/permissions``
    route: an absent (or unreadable) ``config.json`` starts as an empty object,
    and every other key of a readable one is preserved.
    """
    resolved_from, reason = credential_location(workspace_id, name)
    if resolved_from is None:
        raise WorkspaceReferenceError(
            CODE_CREDENTIAL_NOT_FOUND, reason or f"credential '{name}' not found"
        )

    path = _config_path(workspace_id)
    config, _error = _read_json_object(path)
    config = config if isinstance(config, dict) else {}
    entries = _credential_entries(config.get(CREDENTIAL_REFERENCES_KEY))
    if name not in {entry["name"] for entry in entries}:
        entries.append({"name": name, "imported_at": _utc_now()})
        config[CREDENTIAL_REFERENCES_KEY] = entries
        _write_json_object(path, config)
    return credential_references_report(workspace_id)


def remove_credential_reference(workspace_id: str, name: str) -> Dict[str, Any]:
    """Drop credential reference *name*; return the DELETE payload.

    Raises ``credential_not_found`` when the name is not referenced by this
    workspace (the reference list is the only thing removed -- the credential
    file itself is untouched).
    """
    path = _config_path(workspace_id)
    config, _error = _read_json_object(path)
    config = config if isinstance(config, dict) else {}
    entries = _credential_entries(config.get(CREDENTIAL_REFERENCES_KEY))
    remaining = [entry for entry in entries if entry["name"] != name]
    if len(remaining) == len(entries):
        raise WorkspaceReferenceError(
            CODE_CREDENTIAL_NOT_FOUND,
            f"credential reference '{name}' is not declared in this workspace",
        )
    config[CREDENTIAL_REFERENCES_KEY] = remaining
    _write_json_object(path, config)
    return {
        "workspace_id": workspace_id,
        "removed": name,
        "references": credential_references_report(workspace_id)["references"],
    }


# ── Provider references ──────────────────────────────────────────────────────


def known_providers() -> Dict[str, Any]:
    """Return the global provider store as ``{provider_id: ProviderProfile}``.

    Read through the module attribute at call time (not bound at import), so a
    test or a runtime that rebinds ``provider_profile.PROVIDERS_FILE`` is
    honoured -- the same seam ``web_ui/backend/provider_ops.py`` uses.  The
    store load is fail-soft by construction (``ProviderManager._load``
    quarantines a broken entry instead of raising).
    """
    from agent.config import provider_profile

    manager = provider_profile.ProviderManager(
        file_path=provider_profile.PROVIDERS_FILE
    )
    return {profile.id: profile for profile in manager.list_profiles()}


def load_provider_references(
    workspace_id: str,
) -> Tuple[List[str], Optional[str]]:
    """Return ``(provider_ids, fail_closed_reason)`` from ``capabilities.json``.

    The list is ``allowed_providers`` -- the existing capability field, reused.
    ``fail_closed_reason`` is set when the file exists but cannot be read.
    """
    data, error = _read_json_object(_capabilities_path(workspace_id))
    if error:
        return [], (
            "workspace capabilities.json is unreadable, so the provider "
            f"reference list cannot be resolved: {error}"
        )
    raw = (data or {}).get(PROVIDER_REFERENCES_KEY)
    if not isinstance(raw, list):
        return [], None
    return [item for item in raw if isinstance(item, str)], None


def provider_references_report(workspace_id: str) -> Dict[str, Any]:
    """Return the ``GET /{ws_id}/provider-references`` payload.

    Rows carry the provider id, its resolution status and the profile's public
    ``label`` -- never any key material.  A reference whose profile is gone is
    reported ``dangling`` with a ``reason`` and is never auto-pruned.
    ``imported_at`` is ``None`` for every row: the reused list holds ids only.
    """
    provider_ids, fail_closed_reason = load_provider_references(workspace_id)
    profiles = known_providers()
    rows: List[Dict[str, Any]] = []
    for provider_id in provider_ids:
        profile = profiles.get(provider_id)
        row: Dict[str, Any] = {
            "provider_id": provider_id,
            "status": STATUS_RESOLVED if profile is not None else STATUS_DANGLING,
            "label": getattr(profile, "label", None) if profile is not None else None,
            "imported_at": None,
        }
        if profile is None:
            row["reason"] = (
                f"provider '{provider_id}' not found in the provider store"
            )
        rows.append(row)
    return {
        "workspace_id": workspace_id,
        "references": rows,
        "fail_closed_reason": fail_closed_reason,
        "resolved_at": _utc_now(),
    }


def _capabilities_for_write(workspace_id: str) -> Dict[str, Any]:
    """Return the raw capabilities object to edit, preserving unknown keys.

    A missing file starts from the full default capability set (the file
    ``ensure_workspace_dirs`` seeds), so the write never leaves a partial
    capabilities file behind; an unreadable one falls back to an empty object,
    matching the fail-soft read of the neighbouring permission routes.
    """
    path = _capabilities_path(workspace_id)
    data, error = _read_json_object(path)
    if error is None and data is None:
        return WorkspaceCapabilities.default().to_dict()
    return data if isinstance(data, dict) else {}


def add_provider_reference(workspace_id: str, provider_id: str) -> Dict[str, Any]:
    """Record *provider_id* in ``allowed_providers``; return the fresh report.

    Refuses (``provider_not_found``) when the provider store has no profile of
    that id.  IDEMPOTENT: an id that is already referenced is not duplicated
    and nothing is rewritten.
    """
    if provider_id not in known_providers():
        raise WorkspaceReferenceError(
            CODE_PROVIDER_NOT_FOUND, f"provider '{provider_id}' not found"
        )

    path = _capabilities_path(workspace_id)
    capabilities = _capabilities_for_write(workspace_id)
    raw = capabilities.get(PROVIDER_REFERENCES_KEY)
    provider_ids = [item for item in raw if isinstance(item, str)] if isinstance(raw, list) else []
    if provider_id not in provider_ids:
        provider_ids.append(provider_id)
        capabilities[PROVIDER_REFERENCES_KEY] = provider_ids
        _write_json_object(path, capabilities)
    return provider_references_report(workspace_id)


def remove_provider_reference(
    workspace_id: str, provider_id: str
) -> Dict[str, Any]:
    """Drop *provider_id* from ``allowed_providers``; return the DELETE payload.

    Raises ``provider_not_found`` when the workspace does not reference it (the
    provider profile itself is untouched).
    """
    path = _capabilities_path(workspace_id)
    capabilities = _capabilities_for_write(workspace_id)
    raw = capabilities.get(PROVIDER_REFERENCES_KEY)
    provider_ids = [item for item in raw if isinstance(item, str)] if isinstance(raw, list) else []
    remaining = [item for item in provider_ids if item != provider_id]
    if len(remaining) == len(provider_ids):
        raise WorkspaceReferenceError(
            CODE_PROVIDER_NOT_FOUND,
            f"provider reference '{provider_id}' is not declared in this workspace",
        )
    capabilities[PROVIDER_REFERENCES_KEY] = remaining
    _write_json_object(path, capabilities)
    return {
        "workspace_id": workspace_id,
        "removed": provider_id,
        "references": provider_references_report(workspace_id)["references"],
    }
