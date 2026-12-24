"""Tests for the global credentials CRUD API (GET/POST/DELETE /api/credentials).

A credential name becomes the child env KEY verbatim in the host port
(``thoughtmachine.host_port._credential_env``), so CREATION accepts exactly the
shape the consumer accepts (``^[A-Z][A-Z0-9_]*$``, from the one authority
``thoughtmachine.validation.CREDENTIAL_NAME_RE``).

Hermetic: the routes live in ``global_routes`` (import is side-effect-free);
a lightweight FastAPI app includes only ``global_routes.router`` and
``global_routes.vault_root`` is pointed at a throwaway tmp vault so no real
``~/.thoughtmachine`` state is touched.  Secret values must never appear in
any HTTP response body (only the file names / booleans are returned).
"""

import os
import stat

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

import web_ui.backend.global_routes as global_routes

_SECRET_VALUE = "ghp_super_secret_value_123"


@pytest.fixture
def app():
    application = FastAPI()
    application.include_router(global_routes.router)
    return application


@pytest.fixture
def client(app, monkeypatch, tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    monkeypatch.setattr(global_routes, "vault_root", lambda: vault)
    with TestClient(app) as test_client:
        yield test_client


def _post(client, name, value):
    return client.post("/api/credentials", json={"name": name, "value": value})


def test_credentials_list_empty_initial_no_dummy_seed(client):
    """A fresh vault starts with zero credentials (no hardcoded dummy seeds)."""
    resp = client.get("/api/credentials")

    assert resp.status_code == 200
    assert resp.json() == []


def test_credentials_post_create_writes_file(client, tmp_path):
    resp = _post(client, "ALPHA", "v1")

    assert resp.status_code == 200
    assert resp.json() == {"created": True}
    cred_file = tmp_path / "vault" / "credentials" / "global" / "ALPHA"
    assert cred_file.read_text(encoding="utf-8") == "v1"


def test_credentials_get_returns_sorted_bare_array(client):
    for name in ("GAMMA", "ALPHA", "BETA"):
        _post(client, name, f"value-{name}")

    resp = client.get("/api/credentials")

    assert resp.status_code == 200
    assert resp.json() == ["ALPHA", "BETA", "GAMMA"]


def test_credentials_post_update_overwrites_value(client, tmp_path):
    assert _post(client, "ALPHA", "v1").json() == {"created": True}

    resp = _post(client, "ALPHA", "v2")

    assert resp.status_code == 200
    assert resp.json() == {"updated": True}
    cred_file = tmp_path / "vault" / "credentials" / "global" / "ALPHA"
    assert cred_file.read_text(encoding="utf-8") == "v2"


def test_credentials_secret_never_in_response_bodies(client, tmp_path):
    """The secret is persisted on disk but never echoed by any endpoint."""
    _post(client, "ALPHA", _SECRET_VALUE)
    assert (
        tmp_path / "vault" / "credentials" / "global" / "ALPHA"
    ).read_text(encoding="utf-8") == _SECRET_VALUE

    responses = [
        client.get("/api/credentials"),
        _post(client, "BETA", _SECRET_VALUE),
        client.delete("/api/credentials/ALPHA"),
    ]
    for resp in responses:
        assert resp.status_code == 200
        assert _SECRET_VALUE not in resp.text


def test_credentials_file_and_directory_permissions(client, tmp_path):
    _post(client, "ALPHA", "v1")

    cred_file = tmp_path / "vault" / "credentials" / "global" / "ALPHA"
    cred_dir = cred_file.parent
    assert stat.S_IMODE(os.stat(cred_file).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(cred_dir).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(cred_dir.parent).st_mode) == 0o700


def test_credentials_delete_idempotent_then_empty(client, tmp_path):
    _post(client, "ALPHA", "v1")

    first = client.delete("/api/credentials/ALPHA")
    assert first.status_code == 200
    assert first.json() == {"deleted": True}

    second = client.delete("/api/credentials/ALPHA")
    assert second.status_code == 200
    assert second.json() == {"deleted": True}

    assert client.get("/api/credentials").json() == []


@pytest.mark.parametrize(
    "bad_name",
    ["", ".", "..", "../x", "a/b", "a\\b", "a" * (global_routes._MAX_CREDENTIAL_NAME_LEN + 1)],
)
def test_credentials_invalid_names_rejected(client, bad_name):
    resp = _post(client, bad_name, "v")

    assert resp.status_code == 400
    body = resp.json()
    assert "error" in body
    assert isinstance(body["error"], str) and body["error"]

# ── The credential-name SHAPE: the consumer's rule, enforced at creation ────

@pytest.mark.parametrize(
    "bad_name",
    [
        "alpha",              # lower case
        "Alpha",              # leading upper case, mixed body
        "OPENAI\nAPI",        # internal newline: strip() cannot rescue it
        "OPENAI-API-KEY",     # dash is not an env key character
        "OPENAI API KEY",     # space
        "1_TOKEN",            # leading digit
        "_TOKEN",             # leading underscore
        "TOKEN.NAME",         # dot
        "\u00c9CLAIR",       # non-ASCII letter
    ],
)
def test_credentials_names_outside_the_consumer_shape_rejected(client, bad_name, tmp_path):
    """A name the host port would refuse is refused at CREATION, never stored."""
    resp = _post(client, bad_name, "v")

    assert resp.status_code == 400
    body = resp.json()
    assert "error" in body and isinstance(body["error"], str) and body["error"]
    assert "^[A-Z][A-Z0-9_]*$" in body["error"]
    cred_dir = tmp_path / "vault" / "credentials" / "global"
    assert not cred_dir.exists() or list(cred_dir.iterdir()) == []


@pytest.mark.parametrize("good_name", ["OPENAI_API_KEY", "A", "GITHUB_TOKEN", "KEY_2", "X9_"])
def test_credentials_names_in_the_consumer_shape_accepted(client, good_name, tmp_path):
    resp = _post(client, good_name, "v")

    assert resp.status_code == 200
    assert resp.json() == {"created": True}
    assert (tmp_path / "vault" / "credentials" / "global" / good_name).exists()


def test_credential_name_shape_has_one_authority():
    """The creator and the consumer match the SAME pattern object (Inv.6)."""
    from thoughtmachine.validation import CREDENTIAL_NAME_RE
    import thoughtmachine.host_port as host_port

    assert host_port._CREDENTIAL_ENV_KEY is CREDENTIAL_NAME_RE
    assert global_routes._validate_credential_name("GITHUB_TOKEN") is None
    assert host_port._CREDENTIAL_ENV_KEY.fullmatch("GITHUB_TOKEN")


@pytest.mark.parametrize(
    "name", ["OPENAI_API_KEY", "A", "lower", "Mixed", "DASH-ED", "1LEAD", "TRAIL\n"]
)
def test_creation_accepts_exactly_what_the_consumer_accepts(name):
    """No name can be stored that the host port would then refuse (and vice versa)."""
    import thoughtmachine.host_port as host_port

    creation_ok = global_routes._validate_credential_name(name) is None
    consumer_ok = bool(host_port._CREDENTIAL_ENV_KEY.fullmatch(name))

    assert creation_ok == consumer_ok
