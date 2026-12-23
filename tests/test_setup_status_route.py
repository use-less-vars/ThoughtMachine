"""Tests for GET /api/setup/status -- the first-run setup probe.

The route answers the one first-run question ("is this install usable yet?")
as a flat list of checks::

    {"ok": bool, "checks": [{"id": ..., "status": "ok"|"warn"|"fail",
                             "detail": ...}, ...]}

``ok`` is True exactly when NO check reports ``"fail"``.  The required checks
(home, vault_writable, auth_token) may fail; the advisory ones (python, git,
dist, docker, port) report ``ok``/``warn`` only -- Docker in particular is
optional on every platform, so an absent daemon must be a one-line note and
never a failure and never raw SDK/OS text.

Everything here is hermetic: no docker daemon, no real port probe, no git
subprocess, no token file, no network.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from web_ui.backend import setup_routes

#: The eight check ids, in the order the probe reports them.
EXPECTED_IDS = [
    "home",
    "vault_writable",
    "auth_token",
    "python",
    "git",
    "dist",
    "docker",
    "port",
]


class _FakeProc:
    """Stand-in for a completed ``git --version`` subprocess."""

    def __init__(self, stdout: str = "git version 2.43.0", returncode: int = 0):
        self.stdout = stdout
        self.returncode = returncode


def _stub_docker(monkeypatch, block: Dict[str, Any]) -> None:
    """Pin the shared cached docker probe to ``block``."""
    module = pytest.importorskip("infra.docker_availability")
    monkeypatch.setattr(module, "status_block", lambda *a, **k: block)


def _stub_environment(monkeypatch, tmp_path) -> Path:
    """Pin every environment input so all eight checks are deterministic.

    Each check gets a known input: an existing writable vault, a token store
    that answers, a built frontend ``dist``, a git on PATH, a docker probe that
    says available, and a port that is listening.  Returns the vault directory.
    """
    vault = tmp_path / "vault"
    vault.mkdir()
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html></html>", encoding="utf-8")
    token = tmp_path / "state" / "web_ui_token"
    token.parent.mkdir()

    from web_ui.backend import auth_token

    monkeypatch.setattr(setup_routes, "resolve_home_dir", lambda: tmp_path)
    monkeypatch.setattr(setup_routes, "vault_root", lambda: vault)
    monkeypatch.setattr(setup_routes, "_frontend_dist", lambda: dist)
    monkeypatch.setattr(setup_routes.shutil, "which", lambda _name: "/usr/bin/git")
    monkeypatch.setattr(setup_routes.subprocess, "run", lambda *a, **k: _FakeProc())
    monkeypatch.setattr(setup_routes, "_port_listening", lambda _port: True)
    monkeypatch.setattr(setup_routes, "_port_bindable", lambda _port: True)
    monkeypatch.setattr(auth_token, "token_path", lambda: token)
    monkeypatch.setattr(auth_token, "read_token", lambda *a, **k: "a-token")
    monkeypatch.setenv("TM_BACKEND_PORT", "8123")
    _stub_docker(monkeypatch, {"available": True, "version": "27.0.3"})
    return vault


def _by_id(payload: Dict[str, Any]) -> Dict[str, Dict[str, str]]:
    return {check["id"]: check for check in payload["checks"]}


# ── payload shape ────────────────────────────────────────────────────────
def test_payload_reports_all_eight_checks_in_order(monkeypatch, tmp_path):
    _stub_environment(monkeypatch, tmp_path)

    payload = setup_routes.setup_status()

    assert set(payload) == {"ok", "checks"}
    assert payload["ok"] is True
    assert [c["id"] for c in payload["checks"]] == EXPECTED_IDS
    for check in payload["checks"]:
        assert set(check) == {"id", "status", "detail"}
        assert check["status"] in ("ok", "warn", "fail")
        assert isinstance(check["detail"], str) and check["detail"].strip()
        assert "\n" not in check["detail"]


def test_ok_is_true_when_no_check_fails(monkeypatch):
    table = (
        ("home", lambda: ("ok", "fine")),
        ("vault_writable", lambda: ("warn", "advisory grumble")),
        ("auth_token", lambda: ("ok", "fine")),
    )
    monkeypatch.setattr(setup_routes, "_CHECKS", table)

    payload = setup_routes.setup_status()

    assert payload["ok"] is True
    assert [c["status"] for c in payload["checks"]] == ["ok", "warn", "ok"]


def test_ok_is_false_when_any_check_fails(monkeypatch):
    table = (
        ("home", lambda: ("ok", "fine")),
        ("vault_writable", lambda: ("fail", "not writable")),
    )
    monkeypatch.setattr(setup_routes, "_CHECKS", table)

    payload = setup_routes.setup_status()

    assert payload["ok"] is False
    assert _by_id(payload)["vault_writable"]["detail"] == "not writable"


def test_a_raising_check_becomes_a_fail_and_never_escapes(monkeypatch):
    def _boom():
        raise RuntimeError("vault on fire")

    monkeypatch.setattr(setup_routes, "_CHECKS", (("home", _boom),))

    payload = setup_routes.setup_status()

    check = payload["checks"][0]
    assert check["id"] == "home"
    assert check["status"] == "fail"
    assert check["detail"].startswith("RuntimeError:")
    assert "vault on fire" in check["detail"]
    assert payload["ok"] is False


def test_an_unknown_status_token_is_coerced_to_a_fail(monkeypatch):
    monkeypatch.setattr(
        setup_routes, "_CHECKS", (("home", lambda: ("maybe", "not a status")),)
    )

    payload = setup_routes.setup_status()

    assert payload["checks"][0]["status"] == "fail"
    assert payload["ok"] is False


def test_long_multiline_detail_is_one_bounded_line(monkeypatch):
    noisy = "x" * 500 + "\nsecond line"
    monkeypatch.setattr(
        setup_routes, "_CHECKS", (("home", lambda: ("warn", noisy)),)
    )

    detail = setup_routes.setup_status()["checks"][0]["detail"]

    assert "\n" not in detail
    assert len(detail) <= setup_routes._DETAIL_MAX


# ── required checks ──────────────────────────────────────────────────────
def test_missing_vault_root_fails_the_probe(monkeypatch, tmp_path):
    _stub_environment(monkeypatch, tmp_path)
    monkeypatch.setattr(setup_routes, "vault_root", lambda: tmp_path / "nope")

    payload = setup_routes.setup_status()

    assert _by_id(payload)["vault_writable"]["status"] == "fail"
    assert "does not exist" in _by_id(payload)["vault_writable"]["detail"]
    assert payload["ok"] is False


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root ignores directory write permission",
)
def test_unwritable_vault_root_fails_the_probe(monkeypatch, tmp_path):
    vault = _stub_environment(monkeypatch, tmp_path)
    vault.chmod(0o500)
    try:
        payload = setup_routes.setup_status()
    finally:
        vault.chmod(0o700)

    assert _by_id(payload)["vault_writable"]["status"] == "fail"
    assert payload["ok"] is False


def test_missing_auth_token_is_a_warn_and_never_minted(monkeypatch, tmp_path):
    _stub_environment(monkeypatch, tmp_path)
    from web_ui.backend import auth_token

    missing = tmp_path / "state" / "web_ui_token"
    monkeypatch.setattr(auth_token, "token_path", lambda: missing)
    monkeypatch.setattr(auth_token, "read_token", lambda *a, **k: None)

    def _never_mint(*_a, **_k):
        raise AssertionError("the status probe must never mint a token")

    monkeypatch.setattr(auth_token, "ensure_token", _never_mint)

    payload = setup_routes.setup_status()

    check = _by_id(payload)["auth_token"]
    assert check["status"] == "warn"
    assert str(missing) in check["detail"]
    assert payload["ok"] is True


def test_present_auth_token_is_ok(monkeypatch, tmp_path):
    _stub_environment(monkeypatch, tmp_path)

    payload = setup_routes.setup_status()

    assert _by_id(payload)["auth_token"]["status"] == "ok"


# ── advisory checks ──────────────────────────────────────────────────────
def test_python_check_reports_the_interpreter_version():
    status, detail = setup_routes._check_python()

    major, minor = sys.version_info[:2]
    assert f"{major}.{minor}" in detail
    assert status == ("ok" if (major, minor) >= (3, 11) else "warn")
    assert ("venv" if sys.prefix != sys.base_prefix else "system") in detail


def test_git_missing_from_path_is_a_warn(monkeypatch):
    monkeypatch.setattr(setup_routes.shutil, "which", lambda _name: None)

    status, detail = setup_routes._check_git()

    assert status == "warn"
    assert "PATH" in detail


def test_git_version_is_reported_when_available(monkeypatch):
    monkeypatch.setattr(setup_routes.shutil, "which", lambda _name: "/usr/bin/git")
    monkeypatch.setattr(setup_routes.subprocess, "run", lambda *a, **k: _FakeProc())

    status, detail = setup_routes._check_git()

    assert status == "ok"
    assert detail == "git version 2.43.0"


def test_missing_frontend_dist_is_a_warn(monkeypatch, tmp_path):
    monkeypatch.setattr(setup_routes, "_frontend_dist", lambda: tmp_path / "dist")

    status, detail = setup_routes._check_dist()

    assert status == "warn"
    assert "index.html" in detail


def test_built_frontend_dist_is_ok(monkeypatch, tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html></html>", encoding="utf-8")
    monkeypatch.setattr(setup_routes, "_frontend_dist", lambda: dist)

    status, detail = setup_routes._check_dist()

    assert status == "ok"
    assert str(dist) in detail


def test_unavailable_docker_is_a_warn_not_a_fail(monkeypatch, tmp_path):
    _stub_environment(monkeypatch, tmp_path)
    _stub_docker(
        monkeypatch,
        {
            "available": False,
            "reason": "pipe_missing",
            "note": "Docker not available - optional: pipe_missing",
        },
    )

    payload = setup_routes.setup_status()

    check = _by_id(payload)["docker"]
    assert check["status"] == "warn"
    assert "optional" in check["detail"].lower()
    assert payload["ok"] is True


def test_docker_probe_import_failure_is_a_warn(monkeypatch):
    monkeypatch.setitem(sys.modules, "infra.docker_availability", None)

    status, detail = setup_routes._check_docker()

    assert status == "warn"
    assert "optional" in detail.lower()


# ── port probe ───────────────────────────────────────────────────────────
def test_port_listening_is_ok(monkeypatch):
    monkeypatch.setenv("TM_BACKEND_PORT", "8123")
    monkeypatch.setattr(setup_routes, "_port_listening", lambda _port: True)

    status, detail = setup_routes._check_port()

    assert status == "ok"
    assert "8123" in detail
    assert "listening" in detail


def test_port_with_nothing_listening_is_a_warn(monkeypatch):
    monkeypatch.setenv("TM_BACKEND_PORT", "8123")
    monkeypatch.setattr(setup_routes, "_port_listening", lambda _port: False)
    monkeypatch.setattr(setup_routes, "_port_bindable", lambda _port: True)

    status, detail = setup_routes._check_port()

    assert status == "warn"
    assert "8123" in detail
    assert "nothing is listening" in detail


def test_port_held_by_an_unresponsive_process_is_a_warn(monkeypatch):
    monkeypatch.setenv("TM_BACKEND_PORT", "8123")
    monkeypatch.setattr(setup_routes, "_port_listening", lambda _port: False)
    monkeypatch.setattr(setup_routes, "_port_bindable", lambda _port: False)

    status, detail = setup_routes._check_port()

    assert status == "warn"
    assert "8123" in detail
    assert "held by" in detail


def test_port_falls_back_to_the_default_when_the_env_is_unusable(monkeypatch):
    monkeypatch.setenv("TM_BACKEND_PORT", "not-a-port")
    seen: List[int] = []
    monkeypatch.setattr(
        setup_routes, "_port_listening", lambda port: seen.append(port) or True
    )

    status, detail = setup_routes._check_port()

    assert seen == [setup_routes.DEFAULT_BACKEND_PORT]
    assert status == "ok"
    assert str(setup_routes.DEFAULT_BACKEND_PORT) in detail


# ── over HTTP ────────────────────────────────────────────────────────────
def test_the_route_answers_over_http(monkeypatch, tmp_path):
    _stub_environment(monkeypatch, tmp_path)
    app = FastAPI()
    app.include_router(setup_routes.router)

    response = TestClient(app).get("/api/setup/status")

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert [c["id"] for c in payload["checks"]] == EXPECTED_IDS


def _route_paths(routes) -> List[str]:
    """Every path under ``routes``, descending into included routers.

    Recent FastAPI keeps an ``include_router`` as a lazy wrapper exposing
    ``original_router`` rather than flattening the routes into ``app.routes``,
    so a flat ``r.path`` scan silently reports nothing.
    """
    paths: List[str] = []
    for route in routes:
        path = getattr(route, "path", None)
        if isinstance(path, str):
            paths.append(path)
        inner = getattr(route, "original_router", None)
        if inner is not None:
            paths.extend(_route_paths(getattr(inner, "routes", [])))
        elif not isinstance(path, str):
            paths.extend(_route_paths(getattr(route, "routes", [])))
    return paths


def test_the_server_app_registers_the_route():
    from web_ui.backend import server as server_module

    assert "/api/setup/status" in _route_paths(server_module.app.routes)
