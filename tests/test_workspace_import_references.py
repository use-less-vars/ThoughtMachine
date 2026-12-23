"""Workspace import-surface references: credential names + provider ids.

The six routes appended to ``web_ui/backend/workspace_routes.py``
(``/api/workspace/{ws_id}/credential-references[...]`` and
``/api/workspace/{ws_id}/provider-references[...]``) record a REFERENCE -- a
credential NAME or a provider ID -- and copy nothing: no credential value, no
api_key, no new catalog row, no new grain.  The pure logic lives in
``thoughtmachine/workspace_references.py``.

Storage it writes, and nothing else:

* ``<vault>/workspaces/<ws_id>/config.json`` -> ``credential_references``
  (a list of ``{"name", "imported_at"}``);
* ``<vault>/workspaces/<ws_id>/capabilities.json`` -> ``allowed_providers``
  (the EXISTING capability field, reused as the provider reference list, so
  there is ONE provider list and not two).

Status vocabulary: ``"resolved"`` (the target exists) or ``"dangling"`` (the
target is gone -- listed with a ``reason``, never auto-pruned, never usable).
A resolved reference is a visibility record, NOT a grant.

The eight receipts below are the acceptance evidence for this slice; each test
name states what it receipts.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from thoughtmachine import workspace_capabilities
from web_ui.backend import workspace_routes
from web_ui.backend.workspace_routes import router

#: Repository root, derived from this file (``<root>/tests/<this file>``).
REPO_ROOT = Path(__file__).resolve().parents[1]

WS_ID = "ws-import-references"

#: The stored credential NAME and the VALUE that is never accepted or stored.
CRED_NAME = "deploy-token"
CRED_SECRET = "sk-this-value-must-never-be-stored-0123456789"

PROVIDER_ID = "p-import-references"
PROVIDER_LABEL = "Import Refs Provider"
SECOND_PROVIDER_ID = "p-second"


# ── harness ───────────────────────────────────────────────────────────────────


@pytest.fixture()
def vault(tmp_path, monkeypatch):
    """Redirect the vault AND the provider store at the pytest tmp_path.

    ``THOUGHTMACHINE_VAULT_ROOT`` is the one authority both the routes'
    ``_workspace_dir`` and ``CredentialInjector`` resolve through
    (``thoughtmachine/vault.py``), so seed files created here are the files the
    code reads.  ``provider_profile.PROVIDERS_FILE`` is rebound on the module
    (read at call time by ``workspace_references.known_providers``), and
    ``ensure_workspace_dirs`` is a no-op so nothing writes outside tmp_path.
    """
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(tmp_path))
    monkeypatch.setattr(
        workspace_routes, "ensure_workspace_dirs", lambda ws_id: None
    )

    from agent.config import provider_profile

    store = tmp_path / "providers.json"
    store.write_text(
        json.dumps(
            {
                "profiles": [
                    {"id": PROVIDER_ID, "label": PROVIDER_LABEL},
                    {"id": SECOND_PROVIDER_ID, "label": "Second Provider"},
                ],
                "active_profile_id": PROVIDER_ID,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(provider_profile, "PROVIDERS_FILE", store)
    return tmp_path


@pytest.fixture()
def client(vault):
    """A TestClient over the REAL workspace router (no other app wiring)."""
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as test_client:
        yield test_client


def _ws_dir(vault: Path) -> Path:
    return vault / "workspaces" / WS_ID


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _seed_workspace(vault: Path, config=None, with_capabilities: bool = False) -> None:
    """Seed the workspace directory the routes resolve."""
    ws_dir = _ws_dir(vault)
    ws_dir.mkdir(parents=True, exist_ok=True)
    if config is not None:
        _write_json(ws_dir / "config.json", config)
    if with_capabilities:
        _write_json(
            ws_dir / "capabilities.json",
            workspace_capabilities.WorkspaceCapabilities.default().to_dict(),
        )


def _write_credential(vault: Path, name: str, scope: str = "global") -> Path:
    """Create a credential FILE (plain text value) in one of the two stores."""
    directory = vault / "credentials" / (WS_ID if scope == "workspace" else "global")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(CRED_SECRET, encoding="utf-8")
    return path


def _credential_references_path(vault: Path) -> Path:
    return _ws_dir(vault) / "config.json"


def _capabilities_path(vault: Path) -> Path:
    return _ws_dir(vault) / "capabilities.json"


# ── receipt 1 ─────────────────────────────────────────────────────────────────


def test_receipt_1_routes_import_list_remove_and_a_value_field_is_422(
    vault, client
) -> None:
    """The six routes' happy path, plus the refusal of any body carrying a value.

    import (POST) -> listed (GET) -> idempotent re-import -> remove (DELETE)
    -> remove again is a 404.  A body that carries a credential ``value`` next
    to the name is refused with 422 ``credential_missing`` and changes nothing.
    """
    _seed_workspace(vault, config={"purpose": "import-references"})
    credential_path = _write_credential(vault, CRED_NAME, scope="workspace")

    imported = client.post(
        f"/api/workspace/{WS_ID}/credential-references", json={"name": CRED_NAME}
    )
    assert imported.status_code == 200, imported.text
    rows = imported.json()["references"]
    assert [row["name"] for row in rows] == [CRED_NAME]
    imported_at = rows[0]["imported_at"]
    assert rows[0] == {
        "name": CRED_NAME,
        "status": "resolved",
        "resolved_from": "workspace",
        "imported_at": imported_at,
    }

    listed = client.get(f"/api/workspace/{WS_ID}/credential-references")
    assert listed.status_code == 200, listed.text
    assert listed.json()["references"] == rows
    assert listed.json()["workspace_id"] == WS_ID
    assert listed.json()["fail_closed_reason"] is None

    # IDEMPOTENT: a re-import keeps the original imported_at and adds no row.
    again = client.post(
        f"/api/workspace/{WS_ID}/credential-references", json={"name": CRED_NAME}
    )
    assert again.status_code == 200, again.text
    assert again.json()["references"] == rows

    # A body carrying a VALUE is a 422 and is never quietly stripped.
    refused = client.post(
        f"/api/workspace/{WS_ID}/credential-references",
        json={"name": CRED_NAME, "value": CRED_SECRET},
    )
    assert refused.status_code == 422, refused.text
    error = refused.json()["detail"]["errors"][0]
    assert error["code"] == "credential_missing"
    assert "value" in error["message"]
    assert len(client.get(f"/api/workspace/{WS_ID}/credential-references").json()["references"]) == 1

    removed = client.delete(
        f"/api/workspace/{WS_ID}/credential-references/{CRED_NAME}"
    )
    assert removed.status_code == 200, removed.text
    assert removed.json() == {
        "workspace_id": WS_ID,
        "removed": CRED_NAME,
        "references": [],
    }
    # Only the REFERENCE went away: the credential file is untouched.
    assert credential_path.is_file()

    # Removing a reference the workspace does not declare is a 404.
    assert (
        client.delete(
            f"/api/workspace/{WS_ID}/credential-references/{CRED_NAME}"
        ).status_code
        == 404
    )


# ── receipt 2 ─────────────────────────────────────────────────────────────────


def test_receipt_2_a_credential_value_is_never_stored_or_returned(
    vault, client
) -> None:
    """``config.json`` gets the NAME only, and no response carries the value."""
    _seed_workspace(vault, config={"purpose": "import-references"})
    _write_credential(vault, CRED_NAME, scope="global")

    imported = client.post(
        f"/api/workspace/{WS_ID}/credential-references", json={"name": CRED_NAME}
    )
    assert imported.status_code == 200, imported.text
    assert imported.json()["references"][0]["resolved_from"] == "global"

    raw_text = _credential_references_path(vault).read_text(encoding="utf-8")
    assert CRED_NAME in raw_text
    assert CRED_SECRET not in raw_text

    stored = _read_json(_credential_references_path(vault))["credential_references"]
    assert len(stored) == 1
    assert set(stored[0]) == {"name", "imported_at"}
    assert stored[0]["name"] == CRED_NAME

    # Neither payload carries the value, and no row grows a value/secret field.
    assert CRED_SECRET not in imported.text
    assert CRED_SECRET not in client.get(
        f"/api/workspace/{WS_ID}/credential-references"
    ).text
    for row in imported.json()["references"]:
        assert "value" not in row
        assert "secret" not in row

    # The value is still where it always lived, and only there.
    assert (vault / "credentials" / "global" / CRED_NAME).read_text(
        encoding="utf-8"
    ) == CRED_SECRET


# ── receipt 3 ─────────────────────────────────────────────────────────────────


def test_receipt_3_a_deleted_credential_is_listed_dangling_and_never_pruned(
    vault, client
) -> None:
    """The reference outlives its credential: ``dangling`` + reason, never pruned."""
    _seed_workspace(vault, config={"purpose": "import-references"})
    credential_path = _write_credential(vault, CRED_NAME, scope="global")

    assert (
        client.post(
            f"/api/workspace/{WS_ID}/credential-references", json={"name": CRED_NAME}
        ).status_code
        == 200
    )

    credential_path.unlink()

    listed = client.get(f"/api/workspace/{WS_ID}/credential-references")
    assert listed.status_code == 200, listed.text
    rows = listed.json()["references"]
    assert [row["name"] for row in rows] == [CRED_NAME]
    assert rows[0]["status"] == "dangling"
    assert rows[0]["resolved_from"] is None
    assert CRED_NAME in rows[0]["reason"]
    # NOTHING was auto-pruned: the reference is still in config.json, and the
    # GET did not rewrite the file.
    stored = _read_json(_credential_references_path(vault))["credential_references"]
    assert [entry["name"] for entry in stored] == [CRED_NAME]


# ── receipt 4 ─────────────────────────────────────────────────────────────────


def test_receipt_4_a_deleted_provider_is_listed_dangling_and_never_pruned(
    vault, client
) -> None:
    """Same for a provider reference: ``dangling`` + reason, never pruned."""
    _seed_workspace(vault, with_capabilities=True)

    assert (
        client.post(
            f"/api/workspace/{WS_ID}/provider-references",
            json={"provider_id": PROVIDER_ID},
        ).status_code
        == 200
    )

    # The provider profile disappears from the store.
    _write_json(
        vault / "providers.json",
        {
            "profiles": [{"id": SECOND_PROVIDER_ID, "label": "Second Provider"}],
            "active_profile_id": SECOND_PROVIDER_ID,
        },
    )

    listed = client.get(f"/api/workspace/{WS_ID}/provider-references")
    assert listed.status_code == 200, listed.text
    rows = listed.json()["references"]
    assert [row["provider_id"] for row in rows] == [PROVIDER_ID]
    assert rows[0]["status"] == "dangling"
    assert rows[0]["label"] is None
    assert PROVIDER_ID in rows[0]["reason"]
    # NOTHING was auto-pruned: allowed_providers still carries the id.
    stored = _read_json(_capabilities_path(vault))["allowed_providers"]
    assert stored == [PROVIDER_ID]


# ── receipt 5 ─────────────────────────────────────────────────────────────────


def test_receipt_5_unknown_targets_are_422_and_store_nothing(vault, client) -> None:
    """Importing a target that does not exist is a 422 and writes nothing."""
    _seed_workspace(
        vault,
        config={"purpose": "import-references", "permissions": {"git": "read"}},
        with_capabilities=True,
    )
    before_config = _read_json(_credential_references_path(vault))
    before_capabilities = _read_json(_capabilities_path(vault))

    unknown_credential = client.post(
        f"/api/workspace/{WS_ID}/credential-references",
        json={"name": "no-such-credential"},
    )
    assert unknown_credential.status_code == 422, unknown_credential.text
    error = unknown_credential.json()["detail"]["errors"][0]
    assert error["code"] == "credential_not_found"
    assert "no-such-credential" in error["message"]
    assert _read_json(_credential_references_path(vault)) == before_config

    unknown_provider = client.post(
        f"/api/workspace/{WS_ID}/provider-references",
        json={"provider_id": "p-does-not-exist"},
    )
    assert unknown_provider.status_code == 422, unknown_provider.text
    error = unknown_provider.json()["detail"]["errors"][0]
    assert error["code"] == "provider_not_found"
    assert "p-does-not-exist" in error["message"]
    assert _read_json(_capabilities_path(vault)) == before_capabilities


# ── receipt 6 ─────────────────────────────────────────────────────────────────


def test_receipt_6_provider_references_reuse_the_one_allowed_providers_list(
    vault, client
) -> None:
    """There is ONE provider list: the existing ``allowed_providers`` capability."""
    _seed_workspace(vault, with_capabilities=True)

    imported = client.post(
        f"/api/workspace/{WS_ID}/provider-references",
        json={"provider_id": PROVIDER_ID},
    )
    assert imported.status_code == 200, imported.text
    rows = imported.json()["references"]
    assert rows[0]["provider_id"] == PROVIDER_ID
    assert rows[0]["status"] == "resolved"
    assert rows[0]["label"] == PROVIDER_LABEL
    # The reused list holds ids only, so there is no honest imported_at.
    assert rows[0]["imported_at"] is None

    # Read back through the capability loader: the ONE list, no second one.
    capabilities = workspace_capabilities.load_workspace_capabilities(WS_ID)
    assert capabilities is not None
    assert capabilities.allowed_providers == [PROVIDER_ID]

    raw = _read_json(_capabilities_path(vault))
    assert set(raw) == set(
        workspace_capabilities.WorkspaceCapabilities.default().to_dict()
    )
    assert [key for key in raw if "provider" in key] == ["allowed_providers"]

    # Idempotent: no duplicate id.
    assert (
        client.post(
            f"/api/workspace/{WS_ID}/provider-references",
            json={"provider_id": PROVIDER_ID},
        ).status_code
        == 200
    )
    assert workspace_capabilities.load_workspace_capabilities(
        WS_ID
    ).allowed_providers == [PROVIDER_ID]

    removed = client.delete(
        f"/api/workspace/{WS_ID}/provider-references/{PROVIDER_ID}"
    )
    assert removed.status_code == 200, removed.text
    assert removed.json() == {
        "workspace_id": WS_ID,
        "removed": PROVIDER_ID,
        "references": [],
    }
    assert workspace_capabilities.load_workspace_capabilities(
        WS_ID
    ).allowed_providers == []

    # Deleting a provider reference the workspace does not declare is a 404.
    assert (
        client.delete(
            f"/api/workspace/{WS_ID}/provider-references/{PROVIDER_ID}"
        ).status_code
        == 404
    )
    # The provider profile itself is untouched by the reference routes.
    assert [
        profile["id"] for profile in _read_json(vault / "providers.json")["profiles"]
    ] == [PROVIDER_ID, SECOND_PROVIDER_ID]


# ── receipt 7 ─────────────────────────────────────────────────────────────────


def test_receipt_7_the_resource_catalog_stays_closed_world_and_permission_put_validation_is_unchanged(
    vault, client
) -> None:
    """No new resource grain, and the permission ceiling's 422s are the same."""
    from agent.config.resource_catalog import validate_workspace_permissions
    from security.resource_catalog import RESOURCE_CATALOG

    assert len(RESOURCE_CATALOG) == 10
    assert set(RESOURCE_CATALOG) == {
        "git",
        "filesystem",
        "container",
        "network",
        "mcp",
        "host_bash",
        "ci",
        "credential",
        "visual",
        "ee_solver",
    }
    # The import surface adds no grain for either reference kind.
    assert not [key for key in RESOURCE_CATALOG if "reference" in key]

    _normalized, errors = validate_workspace_permissions(
        {"credential_references": "read"}
    )
    assert any(
        "unknown resource 'credential_references'" in error for error in errors
    ), errors

    _seed_workspace(vault, config={"purpose": "import-references"})
    refused = client.put(
        f"/api/workspace/{WS_ID}/permissions",
        json={"permissions": {"nonexistent_resource": "read"}},
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"]["errors"] == [
        "unknown resource 'nonexistent_resource'"
    ]
    # ... and nothing was persisted over the seeded config.
    assert _read_json(_credential_references_path(vault)) == {
        "purpose": "import-references"
    }


# ── receipt 8 ─────────────────────────────────────────────────────────────────


def test_receipt_8_the_host_execution_door_inventory_and_kill_switch_pass_unchanged() -> None:
    """The two host-surface guards pass on the tree this slice changed.

    They are the census of every host-process spawn in the scanned trees and
    the per-file site pins.  This slice adds no host-process surface at all, so
    both suites must pass with their pinned constants untouched -- run against
    the repository root, in a child interpreter, with no cache writes.
    """
    for name in (
        "tests/test_host_execution_door_inventory.py",
        "tests/test_host_port_kill_switch.py",
    ):
        assert (REPO_ROOT / name).is_file(), name

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "tests/test_host_execution_door_inventory.py",
            "tests/test_host_port_kill_switch.py",
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, (
        f"{result.stdout[-4000:]}\n--- stderr ---\n{result.stderr[-4000:]}"
    )
