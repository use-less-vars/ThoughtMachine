"""Provider api_key is write-only: it must never cross a serialisation boundary.

Background
----------
``~/.thoughtmachine/providers.json`` holds raw provider API keys.  The GUI
POSTs a key (that direction is required — it is how a key is configured), but
nothing may ever *return* it: no REST body, no WebSocket frame, no global
dashboard summary.  The only thing a caller may learn back is *whether* a key
is set plus a masked tail (``ProviderProfile.public_dict()`` → ``key_set`` /
``key_hint``).

Why each boundary is checked here
---------------------------------
A single assertion on one endpoint would pass against the unfixed code, because
the key leaked from **eight** hand-built dicts across three modules:

* ``web_ui/backend/provider_routes.py`` — ``_safe_profile()`` (GET + POST echo);
* ``web_ui/backend/server.py`` — the ``get_providers`` / ``save_provider`` /
  ``delete_provider`` WebSocket commands (``providers_list`` payloads and the
  ``provider_saved`` echo, which used to be the *verbatim* inbound dict);
* ``web_ui/backend/global_routes.py`` — ``_build_summary()``'s provider block
  feeding ``GET /api/global/summary``.

So every one of those surfaces is exercised against a canary, and a source scan
guards the shape that made the leak possible in the first place: a hand-built
``"api_key": ...`` entry in a response-construction module.

The negative assertions are two-sided like the other security tests: the canary
(and a fragment of it that the masked hint cannot contain) must be absent, and a
positive marker must be present — so a test that silently stopped inspecting the
payload fails instead of passing vacuously.
"""

from __future__ import annotations

import json
import os
import re
import stat
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

import agent.config.provider_profile as provider_profile
import web_ui.backend.global_routes as global_routes
import web_ui.backend.provider_routes as provider_routes


#: Canary key.  ``sk-`` shaped so it also looks like a real OpenAI key.
CANARY = "sk-canary-DO-NOT-USE-1234567890"

#: Fragment the masked hint can never contain: everything except the last four
#: characters (which ``key_hint`` is *allowed* to reveal, by contract).
CANARY_BODY = CANARY[:-4]

BACKEND_DIR = Path(provider_routes.__file__).resolve().parent


# ── store plumbing ───────────────────────────────────────────────────────────


def _seed_provider(api_key: str | None = CANARY, provider_id: str = "canary") -> dict:
    profile = {
        "id": provider_id,
        "label": "Canary Provider",
        "provider_type": "openai_compatible",
        "base_url": "https://example.invalid/v1",
        "default_model": "canary-model",
        "models": ["canary-model"],
        "timeout": 30,
    }
    if api_key is not None:
        profile["api_key"] = api_key
    return profile


@pytest.fixture
def store(tmp_path, monkeypatch):
    """Point every provider-store reader at a throwaway file."""
    store_dir = tmp_path / ".thoughtmachine"
    store_dir.mkdir(parents=True, exist_ok=True)
    store_file = store_dir / "providers.json"
    monkeypatch.setattr(provider_profile, "THOUGHTMACHINE_DIR", store_dir)
    monkeypatch.setattr(provider_profile, "PROVIDERS_FILE", store_file)
    monkeypatch.setattr(provider_routes, "PROVIDERS_STORE", store_file)
    return store_file


@pytest.fixture
def client(store):
    """Real provider routes on a bare FastAPI app (mirrors test_providers_crud)."""
    application = FastAPI()
    application.include_router(provider_routes.router)
    with TestClient(application) as test_client:
        yield test_client


# ── REST: GET / POST echo ────────────────────────────────────────────────────


def test_providers_get_never_serves_the_key(client):
    resp = client.post("/api/providers", json={"provider": _seed_provider()})
    assert resp.status_code == 200, resp.text

    listing = client.get("/api/providers")

    assert listing.status_code == 200
    assert CANARY not in listing.text, "GET /api/providers leaked the raw api_key"
    assert CANARY_BODY not in listing.text
    entry = listing.json()[0]
    assert "api_key" not in entry, f"api_key key present in served payload: {sorted(entry)}"
    assert entry["key_set"] is True, "key_set must report the stored key"
    assert entry["key_hint"] == "..." + CANARY[-4:]


def test_providers_post_echo_never_serves_the_key(client):
    resp = client.post("/api/providers", json={"provider": _seed_provider()})

    assert resp.status_code == 200
    assert CANARY not in resp.text, "POST /api/providers echoed the raw api_key"
    body = resp.json()
    assert body["created"] is True
    assert "api_key" not in body["provider"]
    assert body["provider"]["key_set"] is True


def test_providers_post_blank_key_keeps_stored_key_but_serves_no_value(client):
    assert client.post(
        "/api/providers", json={"provider": _seed_provider()}
    ).status_code == 200

    resp = client.post(
        "/api/providers", json={"provider": _seed_provider(api_key="")}
    )

    assert resp.status_code == 200
    assert resp.json()["updated"] is True
    assert CANARY not in resp.text
    assert resp.json()["provider"]["key_set"] is True


def test_profile_without_key_reports_key_set_false_and_empty_hint(client):
    resp = client.post(
        "/api/providers", json={"provider": _seed_provider(api_key=None)}
    )

    assert resp.status_code == 200
    body = resp.json()["provider"]
    assert "api_key" not in body
    assert body["key_set"] is False
    assert body["key_hint"] == ""


# ── on-disk: the key must still PERSIST, 0600, atomically ────────────────────


def test_stored_key_survives_on_disk_with_owner_only_mode(client, store):
    assert client.post(
        "/api/providers", json={"provider": _seed_provider()}
    ).status_code == 200

    # Positive control: the key IS persisted (that is the point of the store),
    # it just never travels back out.
    stored = json.loads(store.read_text(encoding="utf-8"))
    assert stored["profiles"][0]["api_key"] == CANARY

    mode = stat.S_IMODE(store.stat().st_mode)
    assert mode == 0o600, f"providers.json mode is {mode:o}, expected 600"

    leftovers = [p.name for p in store.parent.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == [], f"atomic write left temp files behind: {leftovers}"


def test_legacy_group_readable_store_is_tightened_on_load(tmp_path, monkeypatch, caplog):
    store_dir = tmp_path / ".thoughtmachine"
    store_dir.mkdir(parents=True, exist_ok=True)
    legacy = store_dir / "providers.json"
    legacy.write_text(
        json.dumps(
            {
                "profiles": [_seed_provider()],
                "active_profile_id": None,
            }
        ),
        encoding="utf-8",
    )
    os.chmod(legacy, 0o644)

    with caplog.at_level("WARNING", logger=provider_profile.__name__):
        provider_profile.ProviderManager(file_path=legacy)

    mode = stat.S_IMODE(legacy.stat().st_mode)
    assert mode == 0o600, f"legacy store left at mode {mode:o}"
    assert any("group/world accessible" in rec.message for rec in caplog.records), (
        "tightening a legacy store must be logged, not silent"
    )


# ── REST: GET /api/global/summary ────────────────────────────────────────────


def test_global_summary_never_serves_the_key(store):
    application = FastAPI()
    application.include_router(global_routes.router)
    application.include_router(provider_routes.router)
    with TestClient(application) as test_client:
        assert test_client.post(
            "/api/providers", json={"provider": _seed_provider()}
        ).status_code == 200

        resp = test_client.get("/api/global/summary")

    assert resp.status_code == 200, resp.text
    assert CANARY not in resp.text, "GET /api/global/summary leaked the raw api_key"
    assert CANARY_BODY not in resp.text
    providers = resp.json()["providers"]
    assert [p["id"] for p in providers] == ["canary"], "summary lost the provider"
    assert "api_key" not in providers[0]
    assert providers[0]["key_set"] is True


# ── WebSocket: the three provider commands on the real app ───────────────────


@pytest.fixture(scope="module")
def server_app(tmp_path_factory):
    """Import the real ``web_ui.backend.server`` app against a throwaway HOME.

    The provider store global is rebound for the duration of the module so the
    WebSocket commands read/write a temp file, never the developer's real
    ``~/.thoughtmachine/providers.json``.
    """
    tmp_home = tmp_path_factory.mktemp("canary_home")
    tmp_vault = tmp_path_factory.mktemp("canary_vault")
    store_dir = tmp_home / ".thoughtmachine"
    store_dir.mkdir(parents=True, exist_ok=True)

    env_keys = ("HOME", "USERPROFILE", "THOUGHTMACHINE_VAULT_ROOT")
    saved_env = {key: os.environ.get(key) for key in env_keys}
    saved_paths = (provider_profile.PROVIDERS_FILE, provider_profile.THOUGHTMACHINE_DIR)
    os.environ["HOME"] = str(tmp_home)
    os.environ["USERPROFILE"] = str(tmp_home)
    os.environ["THOUGHTMACHINE_VAULT_ROOT"] = str(tmp_vault)
    provider_profile.THOUGHTMACHINE_DIR = store_dir
    provider_profile.PROVIDERS_FILE = store_dir / "providers.json"
    try:
        import web_ui.backend.server as server_module

        # The auth boundary trusts the in-process TestClient peer only behind an
        # explicit flag (never by default, never from the environment).
        boundary = sys.modules["web_ui.backend.auth_boundary"]
        previous_trust = boundary.TRUST_TEST_HARNESS
        boundary.enable_test_harness_trust(True)

        yield server_module.app, store_dir / "providers.json"
    finally:
        if "boundary" in locals():
            boundary.enable_test_harness_trust(previous_trust)
        provider_profile.PROVIDERS_FILE, provider_profile.THOUGHTMACHINE_DIR = saved_paths
        for key, value in saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _send(ws, command: dict, want_types: set[str], limit: int = 40) -> list[tuple[str, dict]]:
    """Send one command; collect raw frames until every wanted type arrived."""
    ws.send_json(command)
    frames: list[tuple[str, dict]] = []
    seen: set[str] = set()
    for _ in range(limit):
        text = ws.receive_text()
        event = json.loads(text)
        frames.append((text, event))
        seen.add(event.get("type"))
        if want_types <= seen:
            return frames
    raise AssertionError(f"command {command} never produced {sorted(want_types)}")


def test_websocket_provider_commands_never_serve_the_key(server_app):
    app, store_file = server_app

    with TestClient(app) as test_client:
        with test_client.websocket_connect("/ws") as ws:
            saved = _send(
                ws,
                {"command": "save_provider", "provider": _seed_provider()},
                {"provider_saved", "providers_list"},
            )
            listed = _send(ws, {"command": "get_providers"}, {"providers_list"})
            deleted = _send(
                ws,
                {"command": "delete_provider", "provider_id": "canary"},
                {"provider_deleted", "providers_list"},
            )

    for label, frames in (
        ("save_provider", saved),
        ("get_providers", listed),
        ("delete_provider", deleted),
    ):
        for text, _event in frames:
            assert CANARY not in text, f"{label} frame leaked the raw api_key: {text}"
            assert CANARY_BODY not in text, f"{label} frame leaked the key body"

    # provider_saved is the echo of the STORED profile, not the inbound dict.
    saved_event = next(e for _t, e in saved if e.get("type") == "provider_saved")
    assert "api_key" not in saved_event["provider"]
    assert saved_event["provider"]["key_set"] is True
    assert saved_event["provider"]["key_hint"] == "..." + CANARY[-4:]

    # providers_list in both directions: no key, presence reported instead.
    for _text, event in listed + saved + deleted:
        for entry in event.get("providers") or []:
            assert "api_key" not in entry, sorted(entry)
            assert "key_set" in entry and "key_hint" in entry

    assert any(
        e.get("providers") == []
        for _t, e in deleted
        if e.get("type") == "providers_list"
    ), "delete_provider did not broadcast an emptied providers_list"

    stored = json.loads(store_file.read_text(encoding="utf-8"))
    assert stored["profiles"] == [], "delete_provider did not persist"


# ── source guard: the leak shape must not come back ──────────────────────────

_RESPONSE_MODULES = ("provider_routes.py", "global_routes.py", "server.py")
_RAW_KEY_ENTRY = re.compile(r"""["']api_key["']\s*:""")


def test_no_response_module_builds_a_raw_api_key_entry():
    offenders = []
    for name in _RESPONSE_MODULES:
        source = (BACKEND_DIR / name).read_text(encoding="utf-8")
        for lineno, line in enumerate(source.splitlines(), start=1):
            if _RAW_KEY_ENTRY.search(line):
                offenders.append(f"{name}:{lineno}: {line.strip()}")
    assert offenders == [], (
        "response module(s) hand-build an api_key entry again; serve "
        "ProviderProfile.public_dict() instead:\n" + "\n".join(offenders)
    )


def test_response_modules_serve_the_public_view():
    for name in _RESPONSE_MODULES:
        source = (BACKEND_DIR / name).read_text(encoding="utf-8")
        assert "public_dict()" in source, (
            f"{name} no longer references ProviderProfile.public_dict(); the "
            "provider key would have to be re-serialised by hand"
        )
