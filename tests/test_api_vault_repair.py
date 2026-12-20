"""API tests for vault repair REST endpoints (web_ui/backend/vault_repair_routes.py).

Covers: the read-only ``GET /api/vault/repair/status`` endpoint, the
origin-guarded ``POST /api/vault/repair/apply`` endpoint, the engine-level
selection semantics (categories like ``missing_field`` /
``unknown_root_file``), the confirmation gate, and error mapping (400/403/500).

Vaults are built on ``tmp_path`` and validated against the REAL manifest
(``agent/config/schema_manifest.json``), mirroring
``tests/test_vault_repair_phase2.py`` helpers byte-for-byte.
"""

import json
from copy import deepcopy
from pathlib import Path

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from web_ui.backend import vault_repair_routes
from web_ui.backend.auth_boundary import AuthBoundaryMiddleware

import thoughtmachine.vault_repair as vr


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _write_vault_files(root, files):
    """Write ``{relpath: json-serializable}`` under *root*."""
    for rel, obj in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(obj), encoding="utf-8")


def _snapshot(root):
    """relpath -> bytes for every regular file under *root*."""
    snap = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            snap[str(path.relative_to(root))] = path.read_bytes()
    return snap


# --- clean vault contents (real-manifest-correct; seed-exact) -------------

_FACTORY_DEFAULTS = {
    "version": "1",
    "description": "System factory defaults \u2014 immutable base configuration for ThoughtMachine vault.",
    "config": {
        "max_turns": 50,
        "temperature": 0.7,
        "provider_id": "",
        "model": "",
        "system_prompt": "",
    },
}

_ALLOWLIST = {
    "version": 1,
    "allowlist": [
        "capabilities",
        "container_status",
        "dockerfile",
        "effective_permissions",
        "event_bus_status",
        "event_log",
        "mcp_servers",
        "my_config",
        "network_diagnostics",
        "running_workers",
        "runtime_state",
        "vault_status",
        "version",
        "workers",
        "workspace_info",
    ],
    "sha256": "988b35402843767eef634a7d1b6fb2057b40dd9ada72190167c689629ba020d6",
}

_USER_DEFAULTS = {
    "provider_id": "",
    "model": "",
    "base_url": "https://api.deepseek.com/v1/",
    "temperature": 1.0,
    "max_turns": 200,
    "system_prompt": "",
    "provider_type": "openai_compatible",
    "provider_config": {},
    "model_override": None,
    "stop_check": None,
}

_CLEAN_FILES = {
    "vault_version.json": {"vault_version": 1},
    "system/providers.json": {"profiles": [], "active_profile_id": None},
    "system/resource_catalog.json": [],
    "system/factory_defaults.json": deepcopy(_FACTORY_DEFAULTS),
    "system/checksystem_allowlist.json": deepcopy(_ALLOWLIST),
    "user/defaults.json": deepcopy(_USER_DEFAULTS),
    "state/session_registry.json": {},
    "state/workspace_registry.json": {},
}


def _clean_vault(root):
    _write_vault_files(root, _CLEAN_FILES)
    return root


def _defaults_without_base_url():
    """user/defaults.json as the clean doc minus base_url (missing_field)."""
    doc = deepcopy(_USER_DEFAULTS)
    del doc["base_url"]
    return doc


# --- fixtures --------------------------------------------------------------

_HEADERS = {"Origin": "http://localhost:5173"}


@pytest.fixture
def app():
    application = FastAPI()
    application.include_router(vault_repair_routes.router)
    return application


@pytest.fixture
def client(app, monkeypatch, tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    monkeypatch.setattr("thoughtmachine.vault.vault_root", lambda: vault)
    with TestClient(app) as test_client:
        yield test_client, vault


@pytest.fixture
def boundary_client(monkeypatch, tmp_path):
    """A client whose app carries the ONE origin/peer gate (AuthBoundaryMiddleware).

    The per-route guard is gone: the boundary is the enforcement point, so a test
    about the origin policy composes the boundary the way ``server.py`` does
    instead of exercising a copy of the decision that no longer exists.
    """
    application = FastAPI()
    application.include_router(vault_repair_routes.router)
    application.add_middleware(AuthBoundaryMiddleware)
    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    monkeypatch.setattr("thoughtmachine.vault.vault_root", lambda: vault)
    with TestClient(application, client=("127.0.0.1", 51234)) as test_client:
        yield test_client, vault


# --- tests -----------------------------------------------------------------


def test_status_endpoint_reports_clean_vault(client):
    test_client, vault = client
    _clean_vault(vault)

    resp = test_client.get("/api/vault/repair/status", headers=_HEADERS)
    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == {
        "run", "summary", "issues", "extra_files", "seeded_files",
        "findings", "repairs_available",
    }
    assert body["issues"] == []
    assert body["findings"] == []
    assert body["repairs_available"] is False
    assert body["summary"]["total_issues"] == 0
    for risk_key in ("security_critical", "permission_integrity",
                     "config_drift", "cosmetic"):
        assert body["summary"][risk_key] == 0
    # Engine passthrough fields are unchanged; only findings/repairs_available
    # are added by the REST layer.
    expected = vr.run_inspection(vault)
    expected["run"]["now"] = body["run"]["now"]
    assert body["run"] == expected["run"]
    assert body["summary"] == expected["summary"]
    assert body["issues"] == expected["issues"]
    assert body["extra_files"] == expected["extra_files"]
    assert body["seeded_files"] == expected["seeded_files"]


def test_status_findings_shape_maps_engine_issues(client):
    # Every engine issue is projected 1:1 onto a UI-shaped finding with the
    # risk_category surfaced as 'category' and the engine category preserved
    # as 'issue_category'; a machine_apply issue flips repairs_available.
    test_client, vault = client
    _clean_vault(vault)
    _write_vault_files(vault,
                       {"user/defaults.json": _defaults_without_base_url()})

    resp = test_client.get("/api/vault/repair/status", headers=_HEADERS)
    assert resp.status_code == 200
    body = resp.json()
    engine = vr.run_inspection(vault)
    engine["run"]["now"] = body["run"]["now"]
    assert body["issues"] == engine["issues"]
    assert body["repairs_available"] is True
    assert body["findings"]
    assert len(body["findings"]) == len(body["issues"])
    for finding, issue in zip(body["findings"], body["issues"]):
        assert set(finding.keys()) == {
            "id", "category", "issue_category", "severity", "file",
            "message", "suggested_fix", "classification", "path_in_file",
        }
        assert finding == {
            "id": issue["id"],
            "category": issue["risk_category"],
            "issue_category": issue["category"],
            "severity": issue["severity"],
            "file": issue["file"],
            "message": issue["message"],
            "suggested_fix": issue["fix"],
            "classification": issue["classification"],
            "path_in_file": issue["path_in_file"],
        }


def test_status_repairs_available_false_for_manual_review_only(client):
    # An unknown root file surfaces as a manual_review extra_file finding:
    # findings exist but no machine_apply repair is available.
    test_client, vault = client
    _clean_vault(vault)
    _write_vault_files(vault, {"stray.json": {"note": "stray"}})

    resp = test_client.get("/api/vault/repair/status", headers=_HEADERS)
    assert resp.status_code == 200
    body = resp.json()
    assert body["findings"]
    assert body["repairs_available"] is False
    assert all(f["classification"] == "manual_review"
               for f in body["findings"])
    assert any(f["issue_category"] == "extra_file" for f in body["findings"])
    assert body["summary"]["by_classification"]["machine_apply"] == 0
    assert body["summary"]["by_classification"]["manual_review"] == len(
        body["findings"])


def test_apply_missing_field_backfills_schema_default(client):
    test_client, vault = client
    _clean_vault(vault)
    _write_vault_files(vault,
                       {"user/defaults.json": _defaults_without_base_url()})

    resp = test_client.post(
        "/api/vault/repair/apply",
        json={"categories": ["missing_field"], "confirmed": True},
        headers=_HEADERS,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["backups_created"] == 1
    assert body["files_changed"] == ["user/defaults.json"]
    assert body["errors"] == []
    assert body["quarantine_moves"] == []
    repair = body["report"]["repair"]
    assert repair["requested_categories"] == ["missing_field"]
    performed = repair["performed"]
    assert len(performed) == 1
    assert performed[0]["category"] == "missing_field"
    assert performed[0]["status"] == "applied"
    assert performed[0]["action"] == "backfilled base_url from schema default"
    assert body["report"]["summary"]["total_issues"] == 0

    doc = json.loads(
        (vault / "user" / "defaults.json").read_text(encoding="utf-8"))
    assert doc == {**_USER_DEFAULTS, "base_url": ""}
    assert doc["base_url"] == ""


def test_apply_quarantines_unknown_root_file(client):
    test_client, vault = client
    _clean_vault(vault)
    _write_vault_files(vault, {"stray.json": {"note": "stray"}})

    resp = test_client.post(
        "/api/vault/repair/apply",
        json={"categories": ["unknown_root_file"], "confirmed": True},
        headers=_HEADERS,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["quarantine_moves"]) >= 1
    assert body["errors"] == []
    assert not (vault / "stray.json").exists()
    quarantined = [
        p for p in (vault / ".quarantine").rglob("*")
        if p.is_file() and (p.name == "stray.json"
                            or p.name.startswith("stray.json-"))
    ]
    assert quarantined
    assert body["report"]["issues"] == []
    assert body["report"]["extra_files"] == []


def test_apply_requires_confirmation(client):
    test_client, vault = client
    _clean_vault(vault)
    _write_vault_files(vault,
                       {"user/defaults.json": _defaults_without_base_url()})
    before = _snapshot(vault)

    resp = test_client.post(
        "/api/vault/repair/apply",
        json={"categories": ["missing_field"], "confirmed": False},
        headers=_HEADERS,
    )
    assert resp.status_code == 400
    error = resp.json()["error"]
    assert isinstance(error, str) and error
    assert _snapshot(vault) == before


def test_apply_requires_exactly_one_selection(client):
    test_client, vault = client
    _clean_vault(vault)
    before = _snapshot(vault)

    resp = test_client.post(
        "/api/vault/repair/apply",
        json={"confirmed": True},
        headers=_HEADERS,
    )
    assert resp.status_code == 400
    assert "exactly one of repair_ids or categories" in resp.json()["error"]

    resp = test_client.post(
        "/api/vault/repair/apply",
        json={"repair_ids": ["VR-001"], "categories": ["missing_field"],
              "confirmed": True},
        headers=_HEADERS,
    )
    assert resp.status_code == 400
    assert "exactly one of repair_ids or categories" in resp.json()["error"]
    assert _snapshot(vault) == before


def test_apply_rejects_disallowed_origins(boundary_client):
    """Both a foreign and an absent Origin are refused before the repair runs.

    ``/api/vault/repair/*`` is listed in ``auth_boundary.STRICT_ORIGIN_PATH_PREFIXES``,
    so the boundary applies ``_origin_allowed`` -- the predicate these routes were
    guarded with before the boundary existed -- instead of the lenient
    ``_origin_check_request`` used everywhere else.  A request carrying neither
    ``Origin`` nor ``Referer`` is therefore refused at the boundary, *before* the
    credential gate: 403, not 401.
    """
    test_client, vault = boundary_client
    _clean_vault(vault)
    before = _snapshot(vault)
    payload = {"categories": ["missing_field"], "confirmed": True}

    resp = test_client.post("/api/vault/repair/apply", json=payload)
    assert resp.status_code == 403
    assert resp.json() == {"error": "untrusted origin"}

    resp = test_client.post(
        "/api/vault/repair/apply", json=payload,
        headers={"Origin": "http://evil.example"},
    )
    assert resp.status_code == 403
    assert resp.json() == {"error": "untrusted origin"}
    assert _snapshot(vault) == before


def test_apply_categories_rejected_when_selection_covers_security_critical(
        client):
    # Engine policy A3b: a categories filter is never an explicit selection,
    # so it must not be able to sweep security_critical findings in -- the
    # whole request is rejected up front (HTTP 400) and the vault stays
    # untouched.
    test_client, vault = client
    _clean_vault(vault)
    _write_vault_files(vault, {
        "workspaces/ws1/config.json": {"permissions": {"git": "read"}},
    })
    before = _snapshot(vault)

    resp = test_client.post(
        "/api/vault/repair/apply",
        json={"categories": ["missing_field"], "confirmed": True},
        headers=_HEADERS,
    )
    assert resp.status_code == 400
    assert resp.json()["error"] == (
        "security_critical findings require explicit repair_ids selection")
    assert _snapshot(vault) == before

    # The finding is unchanged on a follow-up status check.
    status = test_client.get("/api/vault/repair/status", headers=_HEADERS)
    assert status.status_code == 200
    assert any(
        i["risk_category"] == "security_critical"
        and i["path_in_file"] == "allow_host_resources"
        for i in status.json()["issues"])


def test_apply_repair_ids_allows_security_critical_backfill(client):
    # Explicit repair_ids selection is the sanctioned route for
    # security_critical findings: the backfill goes through.
    test_client, vault = client
    _clean_vault(vault)
    # BINARY CEILING (S3): the workspace ceiling is true/false per grain.  A
    # legacy level string ("read") is a `legacy_ceiling_value` manual-review
    # finding that outlives this backfill, so the fixture ceiling is binary --
    # the vault is genuinely issue-free once the backfill lands.
    _write_vault_files(vault, {
        "workspaces/ws1/config.json": {"permissions": {"git": True}},
    })
    pre = vr.run_inspection(vault)
    crit = [i for i in pre["issues"]
            if i["risk_category"] == "security_critical"
            and i["category"] == "missing_field"
            and i["path_in_file"] == "allow_host_resources"]
    assert len(crit) == 1
    rid = crit[0]["id"]

    resp = test_client.post(
        "/api/vault/repair/apply",
        json={"repair_ids": [rid], "confirmed": True},
        headers=_HEADERS,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["errors"] == []
    assert body["backups_created"] == 1
    assert "workspaces/ws1/config.json" in body["files_changed"]
    assert body["report"]["summary"]["total_issues"] == 0
    doc = json.loads((vault / "workspaces" / "ws1" / "config.json")
                     .read_text(encoding="utf-8"))
    assert doc["allow_host_resources"] is False
    assert doc["permissions"] == {"git": True}


def test_apply_maps_engine_errors(client, monkeypatch, tmp_path):
    test_client, vault = client
    payload = {"categories": ["missing_field"], "confirmed": True}

    # (a) vault root missing -> 400 from the handler's root check.
    missing = tmp_path / "missing"
    monkeypatch.setattr("thoughtmachine.vault.vault_root", lambda: missing)
    resp = test_client.post("/api/vault/repair/apply", json=payload,
                            headers=_HEADERS)
    assert resp.status_code == 400
    assert "does not exist" in resp.json()["error"]

    # (b) engine raising -> 500, no crash.
    monkeypatch.setattr("thoughtmachine.vault.vault_root", lambda: vault)
    _clean_vault(vault)

    def _boom(*args, **kwargs):
        raise RuntimeError("engine exploded")

    monkeypatch.setattr(vr, "run_repair", _boom)
    resp = test_client.post("/api/vault/repair/apply", json=payload,
                            headers=_HEADERS)
    assert resp.status_code == 500
    assert resp.json()["error"] == "engine exploded"
