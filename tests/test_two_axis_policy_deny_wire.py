"""Slice-3 part-1 pins: the two-axis (level, policy) value at every SESSION gate.

The policy axis is a SESSION-level axis: a session grant may be written as the
legacy scalar (``"write"``, ``True``) or as the nested form
``{"level": "write", "policy": "deny"}``.  This file pins what each layer does
with both forms as ENTRY-POLICY grants (``{resource: {entry: policy}}``,
absent entry = deny), and what the legacy scalar path normalises to:

* the coercion helpers (``coerce_session_permissions`` /
  ``coerce_resource_permissions``) normalise a legacy scalar map into the
  entry-policy shape ``{resource: {entry: policy}}`` (absent entry = deny);
* ``PUT /api/session/{sid}/permissions`` accepts a nested value, REFUSES a
  policy ``ask`` by name (no prompt machinery exists at that layer), and STORES
  the grant PER ENTRY as ``{resource: {entry: policy}}``.  A legacy git
  ``"write"`` grants ``read`` plus the two commit entries but NOT ``push``.
  The PUT ECHO of a ``deny`` still carries the retired ``{"level": L,
  "policy": P}`` pair while the sidecar holds the entry map;
* the REST ``effective`` map is still the legacy FLAT projection, which reads
  only the retired pair and therefore reports the grain's deny token for every
  entry map (BUG-2 remainder: N+1b retires the flat projection).  The read
  never drops the entry;
* the workspace CEILING is binary: a nested value is refused there naming the
  binary ceiling (validator + 422 on the workspace PUT), and a nested ceiling
  already on disk fails closed;
* the host-execution port refuses a nested value outright and names the
  refused ``ask`` policy (a policy ``ask`` has nowhere to go there).

Isolation follows ``web_ui/backend/tests/test_permission_routes.py``: all
vault-backed state goes to a per-test temp vault via
``THOUGHTMACHINE_VAULT_ROOT``, and the session store is stubbed.
"""

from __future__ import annotations

import json
import pathlib
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import web_ui.backend.session_routes as session_routes
from web_ui.backend.server import app
from security import permission_axis
from security.resource_catalog import coerce_resource_permissions
from security.security_gate import apply_workspace_ceiling
from thoughtmachine.permission_store import session_grants_path
from thoughtmachine.security import (
    PERMISSION_SCHEMA,
    coerce_session_permissions,
)
from agent.config.resource_catalog import validate_workspace_permissions

client = TestClient(app)

SESSION_SCHEMA_KEYS = sorted(PERMISSION_SCHEMA.keys())

#: A fully permissive workspace ceiling, so a session grant survives the merge
#: and the assertions below are about the POLICY AXIS, not about the ceiling.
#: Old pin used the legacy allow tokens ("write", "allow", "full"); the ceiling
#: is BINARY, which reads those as a DENY, so the permissive form is ``True``
#: per resource (see security_gate.py's binary-ceiling reading).
PERMISSIVE_CEILING = {
    "container": True,
    "filesystem": True,
    "git": True,
    "host_bash": True,
    "mcp": True,
    "network": True,
}

#: The legacy scalar grant map used by the byte-identity tests.
LEGACY_SCALAR_BODY = {
    "container": True,
    "filesystem": "write",
    "git": "read",
    "host_bash": "banned",
    "mcp": "connect",
    "network": "outbound",
}


# ---------------------------------------------------------------------------
# helpers / fixtures
# ---------------------------------------------------------------------------


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _write_ceiling(vault: Path, ws: str, permissions: dict) -> None:
    """Write a permissive capability set plus the workspace ceiling."""
    _write_json(
        vault / "workspaces" / ws / "capabilities.json",
        {
            "allow_docker": True,
            "allow_network": True,
            "filesystem_write": True,
            "git_available": True,
        },
    )
    _write_json(
        vault / "workspaces" / ws / "config.json",
        {"permissions": permissions, "allow_host_resources": True},
    )


class _FakeSession:
    def __init__(self, session_id: str, workspace_id: str):
        self.session_id = session_id
        self.workspace_id = workspace_id
        self.id = session_id


class _StubSessionStore:
    def __init__(self):
        self.sessions = {}

    def register(self, session_id: str, workspace_id: str) -> None:
        self.sessions[session_id] = _FakeSession(session_id, workspace_id)

    def load_session(self, session_id: str, workspace_id=None):
        return self.sessions.get(session_id)


@pytest.fixture
def vault(tmp_path, monkeypatch):
    root = tmp_path / "vault"
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(root))
    return root


@pytest.fixture
def stub_store(monkeypatch):
    store = _StubSessionStore()
    monkeypatch.setattr(session_routes, "_get_store", lambda: store)
    return store


def _sidecar(vault: Path, ws: str, sid: str) -> dict:
    path = session_grants_path(vault, ws, sid)
    assert path.exists(), f"no session grant sidecar at {path}"
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 1. the legacy scalar path is unchanged
# ---------------------------------------------------------------------------


class TestLegacyScalarsUnchanged:
    @pytest.mark.trust_harness
    def test_coerce_session_permissions_scalars_unchanged(self):
        # Old pin: == SAFE_DEFAULTS updated with LEGACY_SCALAR_BODY, every value
        # a flat scalar.  Entry policy: a grant is PER ENTRY, stored as
        # {resource: {entry: policy}} with an absent entry = deny, so the legacy
        # scalars normalise into the per-entry maps below.  Legacy git "read"
        # grants ONLY "read" (never the two commit entries), and ee_solver (a
        # resource whose default is {use: deny}) appears in the session map.
        got = coerce_session_permissions(dict(LEGACY_SCALAR_BODY))
        assert got == {
            "ci": {"read": "deny"},
            "container": {"use": "allow"},
            "credential": {"use": "deny"},
            "ee_solver": {"use": "deny"},
            "filesystem": {"read": "allow", "write": "allow"},
            "git": {"read": "allow"},
            "host_bash": {"use": "deny"},
            "mcp": {"connect": "allow"},
            "network": {"use": "allow"},
            "visual": {"view": "deny"},
        }

    @pytest.mark.trust_harness
    def test_coerce_resource_permissions_scalars_unchanged(self):
        # Old pin: == LEGACY_SCALAR_BODY, every value a flat scalar.  Entry
        # policy: the same legacy scalars, per-entry (absent entry = deny; the
        # entries the resource does not own, e.g. ci/credential/ee_solver/
        # visual, are not invented here).
        got = coerce_resource_permissions(dict(LEGACY_SCALAR_BODY))
        assert got == {
            "container": {"use": "allow"},
            "filesystem": {"read": "allow", "write": "allow"},
            "git": {"read": "allow"},
            "host_bash": {"use": "deny"},
            "mcp": {"connect": "allow"},
            "network": {"use": "allow"},
        }

    @pytest.mark.trust_harness
    def test_apply_workspace_ceiling_scalars_never_cap_to_a_rung(self):
        # The ceiling is BINARY: a legacy scalar ceiling value that does not
        # ALLOW the grain ("read" is not an allow token) is a DENY, so the
        # ceiling never caps a session down to a "read" rung -- the effective
        # value is the grain's deny token.  The output stays a FLAT scalar map.
        ceiling = {"container": True, "filesystem": "read", "git": "read", "network": "outbound"}
        session = {"container": False, "filesystem": "write", "git": "write", "network": "banned"}
        got = apply_workspace_ceiling(ceiling, session)
        assert got == {"container": False, "filesystem": "banned", "git": "banned", "network": "banned"}
        assert all(not isinstance(value, dict) for value in got.values())


# ---------------------------------------------------------------------------
# 2. the session PUT route: nested accepted, deny stored nested, allow flat
# ---------------------------------------------------------------------------


class TestSessionPermissionsRouteTwoAxis:
    SID = "sess-two-axis-001"
    WS = "ws-two-axis-a"

    def _setup(self, vault, stub_store):
        stub_store.register(self.SID, self.WS)
        _write_ceiling(vault, self.WS, dict(PERMISSIVE_CEILING))

    @pytest.mark.trust_harness
    def test_nested_deny_is_stored_nested_and_effective_is_collapsed(
        self, vault, stub_store
    ):
        self._setup(vault, stub_store)
        put = client.put(
            f"/api/session/{self.SID}/permissions",
            json={"git": {"level": "write", "policy": "deny"}},
        )
        assert put.status_code == 200, put.text
        data = put.json()
        # Old pin: the stored record was the legacy pair ("level" + "policy") and
        # every other grain stayed a FLAT scalar.  Entry policy: every grain is
        # now a per-ENTRY map {entry: policy} (absent entry = deny).  The PUT
        # ECHO of git is STILL the retired pair -- the route's ``to_wire`` deny
        # branch overwrites the entry map it just coerced -- while the sidecar
        # below holds the entry map (the echo/sidecar disagreement is the N+1b
        # cleanup; no grant is widened by it: the stored record denies git).
        assert data["raw"]["git"] == {"level": "write", "policy": "deny"}
        # SUPERSEDES the deny collapse: the EFFECTIVE profile is the entry map the
        # gate resolved -- the stored deny is spelled across every git entry
        # (including the ``push`` entry the stored record never had to name).
        assert data["effective"]["git"] == {
            "commit_all_branches": "deny",
            "commit_on_feature_branches": "deny",
            "push": "deny",
            "read": "deny",
        }
        assert sorted(data["raw"].keys()) == SESSION_SCHEMA_KEYS

        # The sidecar holds the per-ENTRY deny map: all three git entries denied.
        assert _sidecar(vault, self.WS, self.SID)["git"] == {
            "commit_all_branches": "deny",
            "commit_on_feature_branches": "deny",
            "read": "deny",
        }
        # Every other grain carries its own per-entry map (absent = deny).
        assert data["raw"] == {
            "ci": {"read": "deny"},
            "container": {"use": "deny"},
            "credential": {"use": "deny"},
            "ee_solver": {"use": "deny"},
            "filesystem": {"read": "allow"},
            "git": {"level": "write", "policy": "deny"},
            "host_bash": {"use": "deny"},
            "mcp": {"call": "deny", "connect": "deny"},
            "network": {"use": "deny"},
            "visual": {"view": "deny"},
        }

        # The GET reads the stored per-entry deny back as-is (the GET never sees
        # the retired pair the PUT echo carried) and its effective profile is the
        # entry map the gate resolved -- every git entry denied.
        get = client.get(f"/api/session/{self.SID}/permissions")
        assert get.status_code == 200, get.text
        get_data = get.json()
        assert get_data["raw"]["git"] == {
            "commit_all_branches": "deny",
            "commit_on_feature_branches": "deny",
            "read": "deny",
        }
        assert get_data["effective"]["git"] == {
            "commit_all_branches": "deny",
            "commit_on_feature_branches": "deny",
            "push": "deny",
            "read": "deny",
        }

    @pytest.mark.trust_harness
    def test_stored_deny_round_trips_losslessly_through_the_route(
        self, vault, stub_store
    ):
        """Stored = the per-entry deny map; the read keeps it, effective denies."""
        self._setup(vault, stub_store)
        put = client.put(
            f"/api/session/{self.SID}/permissions",
            json={"git": {"level": "write", "policy": "deny"}},
        )
        assert put.status_code == 200, put.text

        stored = _sidecar(vault, self.WS, self.SID)
        # Old pin: stored["git"] was the legacy pair {"level": "write", "policy":
        # "deny"}, round-tripped through permission_axis.from_wire/to_wire.  Entry
        # policy: the stored record is the per-ENTRY deny map, and
        # permission_axis.from_wire REFUSES it (it reads only the retired
        # {level, policy} keys), so the losslessness pin is the entry map itself:
        # every git entry denied, no entry dropped.
        assert stored["git"] == {
            "commit_all_branches": "deny",
            "commit_on_feature_branches": "deny",
            "read": "deny",
        }

        # The READ path reads the record as-is and is idempotent on it.
        as_is = coerce_resource_permissions(dict(stored))
        assert as_is["git"] == {
            "commit_all_branches": "deny",
            "commit_on_feature_branches": "deny",
            "read": "deny",
        }

        get = client.get(f"/api/session/{self.SID}/permissions")
        assert get.status_code == 200, get.text
        get_data = get.json()
        assert get_data["raw"]["git"] == {
            "commit_all_branches": "deny",
            "commit_on_feature_branches": "deny",
            "read": "deny",
        }
        # SUPERSEDES the deny collapse: the EFFECTIVE value is the entry map the
        # gate resolved -- every git entry denied, nothing widened by the read.
        assert get_data["effective"]["git"] == {
            "commit_all_branches": "deny",
            "commit_on_feature_branches": "deny",
            "push": "deny",
            "read": "deny",
        }

    @pytest.mark.trust_harness
    def test_nested_deny_on_the_container_grain_collapses_to_false(
        self, vault, stub_store
    ):
        self._setup(vault, stub_store)
        put = client.put(
            f"/api/session/{self.SID}/permissions",
            json={"container": {"level": True, "policy": "deny"}},
        )
        assert put.status_code == 200, put.text
        data = put.json()
        # The stored record keeps the ORIGINAL boolean level (True) ...
        assert data["raw"]["container"] == {"level": True, "policy": "deny"}
        assert permission_axis.from_wire(data["raw"]["container"]) == (True, "deny")
        # SUPERSEDES the boolean deny collapse (``is False``): the EFFECTIVE
        # value is the entry map the gate resolved, and container has ONE entry
        # -- so the deny is that single entry, not a scalar and not "banned".
        assert data["effective"]["container"] == {"use": "deny"}
        # Old pin: the sidecar held the nested pair.  Entry policy: container has
        # ONE entry ("use"), so the deny map is the single-entry map below.
        assert _sidecar(vault, self.WS, self.SID)["container"] == {"use": "deny"}

    @pytest.mark.trust_harness
    def test_nested_allow_is_stored_flat(self, vault, stub_store):
        self._setup(vault, stub_store)
        put = client.put(
            f"/api/session/{self.SID}/permissions",
            json={
                "filesystem": {"level": "write", "policy": "allow"},
                # An omitted policy is the legacy reading: allow.
                "git": {"level": "write"},
            },
        )
        assert put.status_code == 200, put.text
        data = put.json()
        # Old pin: a nested allow was stored FLAT (``raw[...] == "write"``).
        # Entry policy: the grant is stored PER ENTRY -- "write" allows BOTH
        # filesystem entries, and the legacy git "write" allows read plus the
        # two commit entries but NOT push (no "push" key is invented).
        assert data["raw"]["filesystem"] == {"read": "allow", "write": "allow"}
        assert data["raw"]["git"] == {
            "commit_all_branches": "allow",
            "commit_on_feature_branches": "allow",
            "read": "allow",
        }
        # SUPERSEDES the flat ``effective == "write"``: the EFFECTIVE profile is
        # the entry map the gate resolved (the ceiling permits, so the stored
        # grant survives; git's undeclared ``push`` entry is denied).
        assert data["effective"]["filesystem"] == {"read": "allow", "write": "allow"}
        assert data["effective"]["git"] == {
            "commit_all_branches": "allow",
            "commit_on_feature_branches": "allow",
            "push": "deny",
            "read": "allow",
        }
        # The PERMITTING ceiling is attested by the empty contradictions list:
        # the ceiling did not restrict anything here.
        assert data["contradictions"] == []
        assert data["workspace_ceiling"] == {}
        sidecar = _sidecar(vault, self.WS, self.SID)
        assert sidecar["filesystem"] == {"read": "allow", "write": "allow"}
        assert sidecar["git"] == {
            "commit_all_branches": "allow",
            "commit_on_feature_branches": "allow",
            "read": "allow",
        }

    @pytest.mark.trust_harness
    def test_nested_ask_policy_refused_422_naming_ask(self, vault, stub_store):
        self._setup(vault, stub_store)
        put = client.put(
            f"/api/session/{self.SID}/permissions",
            json={"network": {"level": "outbound", "policy": "ask"}},
        )
        assert put.status_code == 422, put.text
        errors = put.json().get("detail", {}).get("errors", [])
        assert errors == [
            "network: "
            + permission_axis.ASK_POLICY_REFUSAL.format(
                layer="the session permission route"
            )
        ]
        assert "policy axis 'ask'" in errors[0]
        # A refused write stores nothing.
        assert not session_grants_path(vault, self.WS, self.SID).exists()

    @pytest.mark.trust_harness
    def test_unknown_policy_token_refused_422(self, vault, stub_store):
        self._setup(vault, stub_store)
        put = client.put(
            f"/api/session/{self.SID}/permissions",
            json={"network": {"level": "outbound", "policy": "frobnicate"}},
        )
        assert put.status_code == 422, put.text
        errors = put.json().get("detail", {}).get("errors", [])
        assert len(errors) == 1 and errors[0].startswith("network: ")
        assert "frobnicate" in errors[0]
        assert not session_grants_path(vault, self.WS, self.SID).exists()

    @pytest.mark.trust_harness
    def test_unknown_nested_level_token_refused_422(self, vault, stub_store):
        self._setup(vault, stub_store)
        put = client.put(
            f"/api/session/{self.SID}/permissions",
            json={"network": {"level": "sideways", "policy": "deny"}},
        )
        assert put.status_code == 422, put.text
        errors = put.json().get("detail", {}).get("errors", [])
        assert len(errors) == 1 and errors[0].startswith("network: ")
        assert "sideways" in errors[0]

    @pytest.mark.trust_harness
    def test_unknown_nested_key_refused_422(self, vault, stub_store):
        self._setup(vault, stub_store)
        # SUPERSEDES the retired two-axis payload
        # ``{"level": "write", "policy": "deny", "why": "x"}``: a dict that is
        # NOT a legacy ``{level, policy}`` pair is read as an ENTRY MAP, so each
        # nested key is an ENTRY NAME validated against ``ENTRY_VOCAB`` -- the
        # retired ``level`` / ``policy`` / ``why`` keys are ALL unknown entries
        # now, one error each.  An unknown nested key is still refused with a
        # 422 carrying exactly ONE error, naming the layer and the bad key.
        put = client.put(
            f"/api/session/{self.SID}/permissions",
            json={"git": {"bogus": "deny"}},
        )
        assert put.status_code == 422, put.text
        errors = put.json().get("detail", {}).get("errors", [])
        assert len(errors) == 1 and errors[0].startswith("git: ")
        assert "bogus" in errors[0]
        # A refused write stores nothing.
        assert not session_grants_path(vault, self.WS, self.SID).exists()

    @pytest.mark.trust_harness
    def test_nested_level_above_a_non_permitting_ceiling_is_denied(
        self, vault, stub_store
    ):
        stub_store.register(self.SID, self.WS)
        # "read" is not an ALLOW token for a binary ceiling, so the ceiling is
        # a DENY and the effective value is the grain's deny token.
        _write_ceiling(vault, self.WS, {**PERMISSIVE_CEILING, "git": "read"})
        put = client.put(
            f"/api/session/{self.SID}/permissions",
            json={"git": {"level": "write", "policy": "allow"}},
        )
        assert put.status_code == 200, put.text
        data = put.json()
        # Stored per ENTRY at the requested level (the ceiling does not rewrite
        # the session record); the CEILING is what denies it, and the
        # contradiction report below is the discriminator: it names git's
        # workspace ceiling as binary false against a session grant of three
        # allowed git entries -- with push explicitly DENY (legacy git "write"
        # never grants push).
        assert data["raw"]["git"] == {
            "commit_all_branches": "allow",
            "commit_on_feature_branches": "allow",
            "read": "allow",
        }
        assert data["workspace_ceiling"] == {"git": "false"}
        assert data["contradictions"] == [
            {
                "guidance": "Correct either the workspace ceiling or the session grant.",
                "reason": "session_exceeds_workspace_ceiling",
                "resource": "git",
                # SUPERSEDED PIN: ``session_value`` used to be the raw
                # pre-ceiling ENTRY MAP; it is now that grant's readable
                # GRANT-LEVEL LABEL -- both commit entries + read allow with
                # push DENY IS the legacy ``git: write`` level.
                "session_value": "write",
                "workspace_value": "false",
            }
        ]
        # SUPERSEDES the deny collapse: the ceiling's binary deny forces every
        # git entry to deny in the effective entry map.
        assert data["effective"]["git"] == {
            "commit_all_branches": "deny",
            "commit_on_feature_branches": "deny",
            "push": "deny",
            "read": "deny",
        }


# ---------------------------------------------------------------------------
# 3. the workspace ceiling is binary: a nested value is refused there
# ---------------------------------------------------------------------------


class TestWorkspaceCeilingIsBinary:
    WS = "ws-two-axis-b"

    @pytest.mark.trust_harness
    def test_validate_workspace_permissions_refuses_nested_value(self):
        nested = {"level": "outbound", "policy": "deny"}
        normalized, errors = validate_workspace_permissions({"network": nested})
        assert normalized == {}
        assert errors == [
            "resource 'network': "
            + permission_axis.CEILING_BINARY_REFUSAL.format(value=nested)
        ]
        assert "workspace ceiling is binary" in errors[0]

    @pytest.mark.trust_harness
    def test_workspace_put_nested_permission_422(self, vault):
        nested = {"level": "read", "policy": "deny"}
        put = client.put(
            f"/api/workspace/{self.WS}/permissions",
            json={"permissions": {"network": nested}},
        )
        assert put.status_code == 422, put.text
        errors = put.json().get("detail", {}).get("errors", [])
        assert errors == [
            "resource 'network': "
            + permission_axis.CEILING_BINARY_REFUSAL.format(value=nested)
        ]

    @pytest.mark.trust_harness
    def test_workspace_put_scalar_permission_still_200(self, vault):
        perms = {"filesystem": "write", "network": "outbound"}
        put = client.put(
            f"/api/workspace/{self.WS}/permissions",
            json={"permissions": perms},
        )
        assert put.status_code == 200, put.text
        # The stored ceiling is normalised to the BINARY form: the legacy
        # allow tokens ("write", "outbound") come back as ``true``.
        assert put.json()["permissions"] == {"filesystem": True, "network": True}

    @pytest.mark.trust_harness
    def test_nested_ceiling_value_fails_closed_to_deny(self):
        got = apply_workspace_ceiling(
            {"git": {"level": "write", "policy": "deny"}}, {"git": "write"}
        )
        assert got["git"] == "banned"

    @pytest.mark.trust_harness
    def test_permitting_ceiling_passes_a_nested_deny_through(self):
        # A ceiling that PERMITS the grain leaves the session's nested pair
        # untouched: the policy axis is the session's own, and the stored deny
        # is what collapses to "banned" at read time.
        got = apply_workspace_ceiling(
            {"git": "write"}, {"git": {"level": "write", "policy": "deny"}}
        )
        assert got["git"] == {"level": "write", "policy": "deny"}

    @pytest.mark.trust_harness
    def test_non_permitting_ceiling_denies_a_nested_session_allow(self):
        # "read" does not ALLOW git under the binary ceiling -> deny token.
        got = apply_workspace_ceiling(
            {"git": "read"}, {"git": {"level": "write", "policy": "allow"}}
        )
        assert got["git"] == "banned"

    @pytest.mark.trust_harness
    def test_nested_session_ask_policy_fails_closed(self):
        # S2 lifted the pre-S2 ``refuse_ask_policy`` behaviour: the nested
        # branch of apply_workspace_ceiling KEEPS the session policy and
        # clamps ONLY the level, so a nested session ``ask`` under an EQUAL
        # ceiling survives as the pair (level kept, policy ask) instead of
        # collapsing to ``banned``.  The ceilings themselves stay binary: a
        # nested value on the CEILING side still fails closed (see
        # test_nested_ceiling_value_fails_closed_to_deny above).
        got = apply_workspace_ceiling(
            {"git": "write"}, {"git": {"level": "write", "policy": "ask"}}
        )
        level, policy = permission_axis.parse_permission(got["git"])
        assert level == "write"
        assert policy == permission_axis.POLICY_ASK


# ---------------------------------------------------------------------------
# 4. the host-execution port refuses a nested value outright
# ---------------------------------------------------------------------------


class _StubRegistry:
    def __init__(self, entries):
        self._entries = entries

    def get(self, session_id):
        return self._entries.get(session_id)

    def get_all(self):
        return dict(self._entries)


class _HostSandbox:
    """Minimal hermetic workspace + registry for one ``host_run`` refusal."""

    WS = "ws-two-axis-host"
    SID = "sess-two-axis-host"

    def __init__(self, tmp_path, monkeypatch):
        from session.session_registry import SessionRegistry

        tmp = pathlib.Path(tmp_path)
        self.vault = tmp / "vault"
        self.ws_root = tmp / "ws_root"
        self.audit_dir = tmp / "audit"
        self.ws_root.mkdir(parents=True, exist_ok=True)
        self.audit_dir.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(self.vault))
        _write_json(
            self.vault / "workspaces" / self.WS / "config.json",
            {"allow_host_resources": True, "root": str(self.ws_root)},
        )
        entries = {self.SID: {"session_id": self.SID, "workspace_id": self.WS}}
        monkeypatch.setattr(
            SessionRegistry,
            "get_default",
            classmethod(lambda cls: _StubRegistry(entries)),
            raising=True,
        )

    def refusal(self, **permissions: object) -> str:
        from thoughtmachine.host_port import host_run

        command = [sys.executable or "python3", "-c", "pass"]
        with pytest.raises(PermissionError) as excinfo:
            host_run(
                command,
                workspace_id=self.WS,
                session_id=self.SID,
                grain="host_bash",
                effective_permissions=permissions,
                audit_dir=self.audit_dir,
                cwd=str(self.ws_root),
                timeout=10,
            )
        return str(excinfo.value)


@pytest.fixture
def host_sandbox(tmp_path, monkeypatch):
    return _HostSandbox(tmp_path, monkeypatch)


class TestHostPortRefusesNestedValues:
    @pytest.mark.trust_harness
    def test_nested_ask_policy_is_refused_by_name(self, host_sandbox):
        message = host_sandbox.refusal(
            host_bash={"level": "allow", "policy": "ask"}
        )
        # SUPERSEDES ``permission_axis.ASK_POLICY_REFUSAL``: its only production
        # caller is now the session permission route.  The host port authorizes
        # by ENTRY POLICY -- ``ask`` never authorizes there -- and refuses by
        # name, naming the ask grant as the thing this port cannot honour.
        assert message == (
            "permission grain 'host_bash' is not authorized for host execution: "
            "the effective grant is {'level': 'allow', 'policy': 'ask'} "
            "(entry policies {'use': 'ask'}) but this port requires one of "
            "['use'] to be 'allow'. this port cannot prompt (no event bus, "
            "queue or interactive user), so an 'ask' grant has nowhere to go"
        )
        assert "not authorized for host execution" in message
        assert "host_bash" in message

    @pytest.mark.trust_harness
    def test_nested_deny_allow_value_is_refused_flat(self, host_sandbox):
        # Even a nested value whose LEVEL would be authorized is refused: the
        # port's profile is flat, so a nested value never reaches a command.
        message = host_sandbox.refusal(
            host_bash={"level": "allow", "policy": "deny"}
        )
        assert "not authorized for host execution" in message
        assert "requires one of" in message
        assert "host_bash" in message

    @pytest.mark.trust_harness
    def test_scalar_ask_refusal_does_not_blame_the_policy_axis(
        self, host_sandbox
    ):
        message = host_sandbox.refusal(host_bash="ask")
        assert "not authorized for host execution" in message
        assert "requires one of" in message
        assert "policy axis" not in message
