"""Tests for GET /api/resource-catalog — bare resource catalog array.

Hermetic: the endpoint reads the repo-relative resource catalog JSON
(``agent/config/resource_catalog.json``) and returns it as a bare array;
no vault or runtime state is touched, so the fresh server module (temp HOME
+ prefix purge) is the only hermetic machinery needed.
"""

import sys

import pytest
from starlette.testclient import TestClient

_EXPECTED_NAMES = {
    "git",
    "filesystem",
    "container",
    "host_bash",
    "tty",
    "jtag",
    "network",
    "mcp",
    "ci",
    "credential",
    "visual",
    "ee_solver",
}
_EXPECTED_KEYS = {
    "name",
    "display_name",
    "description",
    "permission_grain_set",
    "execution_mode",
    "container_image",
    "dockerfile_reference",
    "tools",
    "risk_level",
    "ui_category",
    "required_workspace_switch",
    "placement",
    "needs",
}

_DISPLAY_ONLY = {"tty", "jtag"}
_PLACEMENTS = {"container", "host", "sandbox"}


@pytest.fixture(scope="module")
def server_module():
    """Fresh import of web_ui.backend.server (temp HOME + prefix purge)."""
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
    with TestClient(server_module.app) as test_client:
        yield test_client


@pytest.mark.trust_harness
def test_resource_catalog_returns_bare_array(client):
    """The response body IS the array — no {items: [...]} wrapper."""
    resp = client.get("/api/resource-catalog")

    assert resp.status_code == 200
    body = resp.json()
    assert isinstance(body, list)
    assert len(body) == 12


@pytest.mark.trust_harness
def test_resource_catalog_nine_resources_with_exact_keys(client):
    """Each entry carries exactly the 13 declared resource keys."""
    resp = client.get("/api/resource-catalog")

    assert resp.status_code == 200
    body = resp.json()
    assert {entry["name"] for entry in body} == _EXPECTED_NAMES
    for entry in body:
        assert set(entry.keys()) == _EXPECTED_KEYS, entry["name"]
        if entry["name"] in ("tty", "jtag"):
            assert entry["risk_level"] is None
            assert entry["ui_category"] is None
            assert entry["required_workspace_switch"] is None


@pytest.mark.trust_harness
def test_resource_catalog_git_entry_exact_fields(client):
    """The git resource pins the dockerfile reference, tools and defaults."""
    resp = client.get("/api/resource-catalog")

    assert resp.status_code == 200
    git = next(entry for entry in resp.json() if entry["name"] == "git")
    assert git["dockerfile_reference"] == "docker/resource/git_overlay.Dockerfile"
    assert git["tools"] == ["git_read", "git_write"]
    assert git["execution_mode"] == "container"
    assert git["permission_grain_set"] == [
        "banned",
        "ask",
        "read",
        "write",
        "write_on_feature_branch",
    ]


@pytest.mark.trust_harness
def test_every_entry_carries_a_placement_from_the_closed_set(client):
    """A real row's placement is its own execution_mode; a display-only row
    carries none (placement is incompatible with display_only)."""
    body = client.get("/api/resource-catalog").json()

    for entry in body:
        if entry["name"] in _DISPLAY_ONLY:
            assert entry["placement"] is None, entry["name"]
        else:
            assert entry["placement"] in _PLACEMENTS, entry["name"]
            assert entry["placement"] == entry["execution_mode"], entry["name"]


@pytest.mark.trust_harness
def test_every_entry_carries_needs_with_credentials(client):
    """A real row declares needs.credentials (a list, possibly empty); a
    display-only row declares no needs at all."""
    body = client.get("/api/resource-catalog").json()

    for entry in body:
        needs = entry["needs"]
        if entry["name"] in _DISPLAY_ONLY:
            assert needs is None, entry["name"]
            continue
        assert isinstance(needs, dict), entry["name"]
        assert isinstance(needs.get("credentials"), list), entry["name"]
        for name in needs["credentials"]:
            assert isinstance(name, str) and name, (entry["name"], name)
            assert name.upper() == name, (entry["name"], name)


@pytest.mark.trust_harness
def test_needs_credentials_are_the_declared_solver_credential_refs(client):
    """``needs.credentials`` is READ from the solver definitions, never
    invented: exactly the ``needs_credentials`` NAMES the declared solvers need,
    on the resource whose tools drive those solvers, empty everywhere else."""
    from tools.host_solver_tool import SOLVER_DEFINITIONS

    expected = sorted(
        {
            name
            for d in SOLVER_DEFINITIONS.values()
            for name in d.needs_credentials
            if isinstance(name, str) and name
        }
    )
    body = client.get("/api/resource-catalog").json()

    for entry in body:
        needs = entry["needs"]
        if needs is None:
            continue
        if "host_solver" in entry["tools"]:
            assert sorted(needs["credentials"]) == expected, entry["name"]
        else:
            assert needs["credentials"] == [], entry["name"]
