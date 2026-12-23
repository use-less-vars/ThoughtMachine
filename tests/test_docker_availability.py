"""Tests for the cached, quiet Docker availability probe (W8).

Docker is OPTIONAL: there is no daemon in the sandbox, and every probe is
monkeypatched here.
"""

import sys
import types

import pytest

from infra import docker_availability as da


@pytest.fixture(autouse=True)
def _clean_cache():
    da.reset_cache()
    yield
    da.reset_cache()


# -- classifier ------------------------------------------------------------

@pytest.mark.parametrize("message,expected", [
    ("Error while fetching server API version: "
     "[WinError 2] The system cannot find the file specified: "
     "'\\\\\\\\.\\\\pipe\\\\docker_engine' (CreateFile)", "pipe_missing"),
    ("Docker host unreachable: CreateFile \\\\.\\pipe\\docker_engine", "pipe_missing"),
    ("CreateFile failed with error 2", "daemon_missing"),
    ("The system cannot find the file specified", "daemon_missing"),
    ("Docker host unreachable: something odd", "daemon_missing"),
    ("Docker Desktop - Virtualization is disabled in firmware", "virtualization_disabled"),
    ("WSL error: HCS_E_HYPERV_NOT_INSTALLED", "wsl_hyperv"),
    ("the hypervisor is not running", "wsl_hyperv"),
    ("docker: command not found", "not_installed"),
    ("permission denied while connecting to the Docker daemon socket",
     "permission_denied"),
    ("something completely unexpected", "unknown"),
])
def test_classifier_maps_raw_messages(message, expected):
    assert da.classify_docker_error(message) == expected


def test_classifier_maps_file_not_found_exception():
    assert da.classify_docker_error(FileNotFoundError(2, "No such file")) == \
        "not_installed"


def test_classifier_maps_permission_error_exception():
    assert da.classify_docker_error(PermissionError("nope")) == "permission_denied"


def test_legacy_reason_stays_compatible():
    assert da.legacy_reason_for(
        "Cannot connect to the Docker daemon at unix:///var/run/docker.sock"
    ) == "daemon_down"
    assert da.legacy_reason_for(RuntimeError("no docker")) == \
        "docker_host_unreachable"
    assert da.legacy_reason_for(PermissionError("no")) == "permission_denied"


# -- caching ---------------------------------------------------------------

def _fake_probe_unavailable():
    return da._record(False, "pipe_missing", "daemon_down",
                      da._hint_for("daemon_down", "pipe_missing"),
                      None, "CreateFile error 2")


def test_probe_is_cached_second_call_does_not_reprobe(monkeypatch):
    calls = []

    def probe_once():
        calls.append(1)
        return _fake_probe_unavailable()

    monkeypatch.setattr(da, "_probe_once", probe_once)
    first = da.probe(now=1000.0)
    second = da.probe(now=1001.0)
    third = da.probe(now=1002.0)
    assert len(calls) == 1
    assert first["available"] is False
    assert second["reason"] == "pipe_missing"
    assert third["note"].startswith("Docker not available - optional")


def test_probe_available_result_is_ok_and_cached(monkeypatch):
    calls = []

    def probe_once():
        calls.append(1)
        return da._record(True, "ok", None, None, "24.0.0", None)

    monkeypatch.setattr(da, "_probe_once", probe_once)
    first = da.probe(now=10.0)
    da.probe(now=11.0)
    assert len(calls) == 1
    assert first["available"] is True
    assert first["reason"] == "ok"
    assert first["note"] == "Docker available"


# -- backoff schedule ------------------------------------------------------

def test_backoff_schedule_escalates_and_caps():
    assert da.backoff_delay(0) == 0.0
    assert da.backoff_delay(1) == 30.0
    assert da.backoff_delay(2) == 60.0
    assert da.backoff_delay(3) == 300.0
    assert da.backoff_delay(4) == 300.0
    assert da.backoff_delay(99) == 300.0


def test_probe_reprobes_only_after_the_backoff_window(monkeypatch):
    calls = []

    def probe_once():
        calls.append(1)
        return _fake_probe_unavailable()

    monkeypatch.setattr(da, "_probe_once", probe_once)
    da.probe(now=0.0)            # 1st failure -> next allowed after 30s
    da.probe(now=29.9)           # inside window: no re-probe
    assert len(calls) == 1
    da.probe(now=30.0)           # window elapsed: re-probe (2nd failure)
    assert len(calls) == 2
    da.probe(now=60.0)           # 30s after -> 2nd failure delay is now 60s
    assert len(calls) == 2
    da.probe(now=90.0)           # 60s elapsed -> re-probe (3rd failure)
    assert len(calls) == 3
    da.probe(now=389.0)          # 299s: still inside the 300s cap
    assert len(calls) == 3
    da.probe(now=390.0)          # cap elapsed -> re-probe
    assert len(calls) == 4


# -- log once --------------------------------------------------------------

def test_unavailable_logs_one_line_not_one_per_call(monkeypatch):
    lines = []

    def emit(level, component, message):
        lines.append((level, component, message))

    monkeypatch.setattr(da, "_log", emit)
    monkeypatch.setattr(da, "_probe_once", lambda: _fake_probe_unavailable())
    for second in range(20):          # 20 polls, each past the backoff window
        da.probe(now=second * 1000.0)
    assert len(lines) == 1
    level, component, message = lines[0]
    assert component == da.COMPONENT
    assert message == "Docker not available - optional: pipe_missing"
    assert "CreateFile" not in message
    assert "error 2" not in message


def test_log_unavailable_once_returns_false_on_repeat():
    status = _fake_probe_unavailable()
    lines = []
    emit = lambda *a: lines.append(a)
    assert da.log_unavailable_once(status, emit=emit) is True
    assert da.log_unavailable_once(status, emit=emit) is False
    assert len(lines) == 1


# -- status endpoint -------------------------------------------------------

@pytest.fixture(scope="module")
def server_module():
    import os
    import tempfile

    from tests.integration.harness import purged_sys_modules

    prefixes = (
        "web_ui.backend",
        "agent.config.provider_profile",
        "thoughtmachine.bootstrap",
        "session",
    )
    with tempfile.TemporaryDirectory() as tmp_home:
        old_home = os.environ.get("HOME")
        os.environ["HOME"] = tmp_home
        with purged_sys_modules(prefixes):
            try:
                import web_ui.backend.server as server_mod
                yield server_mod
            finally:
                if old_home is None:
                    os.environ.pop("HOME", None)
                else:
                    os.environ["HOME"] = old_home


@pytest.fixture(scope="module")
def client(server_module):
    from starlette.testclient import TestClient

    with TestClient(server_module.app) as test_client:
        yield test_client


def test_status_endpoint_includes_docker_block_when_daemon_missing(
        client, monkeypatch):
    monkeypatch.setattr(da, "_probe_once", _fake_probe_unavailable)
    monkeypatch.setattr(da, "_log", lambda *a, **k: None)
    da.reset_cache()

    resp = client.get("/api/health/containers")

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "degraded"
    block = body["docker_availability"]
    assert block["available"] is False
    assert block["reason"] == "pipe_missing"
    assert block["note"] == "Docker not available - optional: pipe_missing"
    # legacy keys still present, and no raw pipe text in the hint
    assert body["docker"]["available"] is False
    assert body["docker"]["reason"] == "daemon_down"
    assert "CreateFile" not in (body["docker"]["hint"] or "")
    assert "checked_at" in body
