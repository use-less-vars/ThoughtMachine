"""Slice-2 policy-axis negative controls (plan section 6).

The slice moves PROMPTING off the level axis and onto the policy axis:
a stored grant is ``(level, policy)``, and the gate's disposition is

    required <= level                -> ALLOW   (policy allow and ask alike)
    required  > level, policy ask    -> PROMPT in a main session,
                                        DENY   in a worker context
    required  > level, policy allow  -> DENY    (never a prompt)

Six negative controls pin the corners of that rule:

1. a stored flat ``filesystem: "ask"`` migrates to ``(read, ask)`` -- so
   ``filesystem:write`` PROMPTS and ``filesystem:read`` is silent; the write
   is never silently allowed;
2. an ``allow`` policy above its level HARD-DENIES with no prompt ever
   published;
3. a ``deny`` policy never prompts at ANY level, including the grain's top
   tier;
4. a worker context asks above its level -> denial and NO
   ``SecurityPromptEvent`` is published;
5. an ``ask`` policy at the grain's TOP tier adds nothing (it behaves as
   ``allow``: nothing can reach above it);
6. an unreadable nested value lands on the DENY token, never dropped.
"""

from __future__ import annotations

import contextlib

import pytest
from unittest.mock import MagicMock, patch

from agent.events import NullEventBus
from security import permission_axis
from security.resource_catalog import coerce_resource_permissions
from security.security_gate import get_effective_permissions
from security.security_gate import check_required_categories
from thoughtmachine.security import SessionPermissions
from thoughtmachine.workspace_capabilities import WorkspaceCapabilities

_PERMISSIVE_CAPS = WorkspaceCapabilities()


def _gate(required, eff, bus=None, **kwargs):
    return check_required_categories(
        required, eff, "ProbeTool", {}, "probe action", bus, **kwargs
    )


@contextlib.contextmanager
def _queue(answer):
    """Patch the prompt queue so a prompt RESOLVES to *answer* (never blocks)."""
    with patch("security.security_gate.queue.Queue") as queue_cls:
        mock_q = MagicMock()
        mock_q.get.return_value = answer
        queue_cls.return_value = mock_q
        yield queue_cls


def _stored(grain, raw_value):
    """Hydrate a stored scalar through the SESSION model + ceiling merge."""
    return get_effective_permissions(
        SessionPermissions(**{grain: raw_value}), _PERMISSIVE_CAPS
    )


# ---------------------------------------------------------------------------
# (1) stored filesystem: "ask" -> write PROMPTS, read is SILENT
# ---------------------------------------------------------------------------


class TestStoredFlatAskPromptsAboveItsLevel:
    def test_stored_flat_ask_migrates_to_the_read_level_ask_policy(self):
        eff = _stored("filesystem", "ask")
        assert eff["filesystem"] == {"level": "read", "policy": "ask"}
        # The migration must never WIDEN the old value: the flat ``ask`` was
        # NOT a silent write grant.
        assert eff["filesystem"] != "write"
        assert eff["filesystem"] != {"level": "write", "policy": "ask"}

    def test_filesystem_write_prompts(self):
        eff = _stored("filesystem", "ask")
        bus = MagicMock()
        with _queue({"approved": True, "remember": False}):
            ok, msg = _gate(["filesystem:write"], eff, bus)
        assert ok is True, msg
        # A prompt WAS published and it named the write requirement: the
        # write did not happen unprompted.
        assert bus.publish.called, "filesystem:write must prompt, not run silently"
        event = bus.publish.call_args[0][0]
        assert "filesystem:write" in event.data["capabilities"]

    def test_filesystem_write_is_denied_when_the_prompt_is_denied(self):
        eff = _stored("filesystem", "ask")
        bus = MagicMock()
        with _queue({"approved": False, "remember": False}):
            ok, msg = _gate(["filesystem:write"], eff, bus)
        assert ok is False
        assert "denied" in msg.lower()
        assert bus.publish.called

    def test_filesystem_read_is_silent(self):
        eff = _stored("filesystem", "ask")
        bus = MagicMock()
        with _queue({"approved": True, "remember": False}) as queue_cls:
            ok, msg = _gate(["filesystem:read"], eff, bus)
        assert ok is True, msg
        assert msg == ""
        assert not bus.publish.called, "a read at the granted level must not prompt"
        queue_cls.assert_not_called()


# ---------------------------------------------------------------------------
# (2) (L, allow) above L hard-denies, NEVER prompts
# ---------------------------------------------------------------------------


class TestAllowPolicyAboveItsLevelHardDenies:
    @pytest.mark.parametrize(
        "grain,level,requirement",
        [
            ("filesystem", "read", "filesystem:write"),
            ("network", "write", "network:outbound"),
            ("host_bash", "ask", "host_bash:allow"),
        ],
    )
    def test_no_prompt_is_published_and_no_queue_is_created(
        self, grain, level, requirement
    ):
        eff = {grain: {"level": level, "policy": "allow"}}
        bus = MagicMock()
        with _queue({"approved": True, "remember": False}) as queue_cls:
            ok, msg = _gate([requirement], eff, bus)
        assert ok is False, msg
        assert "denied" in msg.lower()
        assert not bus.publish.called, "an allow policy must never publish a prompt"
        queue_cls.assert_not_called()

    def test_the_disposition_itself_is_deny_not_prompt(self):
        assert (
            permission_axis.needs_prompt("filesystem:write", "read", "allow")
            == permission_axis.DISPOSITION_DENY
        )


# ---------------------------------------------------------------------------
# (3) deny never prompts, at ANY level including the top tier
# ---------------------------------------------------------------------------


class TestDenyPolicyNeverPrompts:
    @pytest.mark.parametrize(
        "grain,level,requirement",
        [
            ("filesystem", "write", "filesystem:write"),  # top tier
            ("network", "outbound", "network:outbound"),  # top tier
            ("host_bash", "allow", "host_bash:allow"),  # top tier
            ("filesystem", "read", "filesystem:write"),
            ("git", "write_on_feature_branch", "git:write"),
        ],
    )
    def test_deny_policy_never_prompts(self, grain, level, requirement):
        eff = {grain: {"level": level, "policy": "deny"}}
        bus = MagicMock()
        with _queue({"approved": True, "remember": False}) as queue_cls:
            ok, msg = _gate([requirement], eff, bus)
        assert ok is False, msg
        assert not bus.publish.called
        queue_cls.assert_not_called()

    def test_unknown_policy_token_fails_closed_without_prompt(self):
        eff = {"filesystem": {"level": "write", "policy": "maybe"}}
        bus = MagicMock()
        with _queue({"approved": True, "remember": False}) as queue_cls:
            ok, msg = _gate(["filesystem:write"], eff, bus)
        assert ok is False
        assert not bus.publish.called
        queue_cls.assert_not_called()

    def test_deny_policy_on_the_top_tier_behaves_as_deny_not_allow(self):
        assert (
            permission_axis.needs_prompt("network:outbound", "outbound", "deny")
            == permission_axis.DISPOSITION_DENY
        )


# ---------------------------------------------------------------------------
# (4) worker context: (L, ask) above L denies and publishes NO prompt event
# ---------------------------------------------------------------------------


class TestWorkerContextAskDeniesWithoutPublishing:
    def test_worker_ask_above_level_denies_and_publishes_nothing(self):
        eff = {"filesystem": {"level": "read", "policy": "ask"}}
        bus = MagicMock()
        with _queue({"approved": True, "remember": False}) as queue_cls:
            ok, msg = _gate(["filesystem:write"], eff, bus, is_worker_context=True)
        assert ok is False
        assert "ask requires interactive approval" in msg
        assert not bus.publish.called, "a worker context must publish no prompt"
        queue_cls.assert_not_called()

    def test_null_event_bus_denies_and_publishes_nothing(self):
        eff = {"network": {"level": "write", "policy": "ask"}}
        bus = NullEventBus()
        with _queue({"approved": True, "remember": False}) as queue_cls:
            ok, msg = _gate(["network:outbound"], eff, bus)
        assert ok is False
        assert "ask requires interactive approval; not available in worker context" in msg
        queue_cls.assert_not_called()

    def test_worker_ask_at_or_below_its_level_still_allows(self):
        eff = {"filesystem": {"level": "read", "policy": "ask"}}
        bus = MagicMock()
        with _queue({"approved": True, "remember": False}) as queue_cls:
            ok, msg = _gate(["filesystem:read"], eff, bus, is_worker_context=True)
        assert ok is True, msg
        assert not bus.publish.called
        queue_cls.assert_not_called()


# ---------------------------------------------------------------------------
# (5) ask at the grain's TOP tier adds nothing
# ---------------------------------------------------------------------------


class TestAskAtTopTierBehavesAsAllow:
    @pytest.mark.parametrize(
        "grain,requirement",
        [
            ("network", "network:outbound"),
            ("filesystem", "filesystem:write"),
            ("host_bash", "host_bash:allow"),
            ("visual", "visual:view"),
        ],
    )
    def test_top_tier_ask_runs_silently_like_allow(self, grain, requirement):
        top = permission_axis.GRANT_LEVEL_TIERS[grain][-1][-1]
        eff_ask = {grain: {"level": top, "policy": "ask"}}
        eff_allow = {grain: {"level": top, "policy": "allow"}}
        bus = MagicMock()
        with _queue({"approved": True, "remember": False}) as queue_cls:
            ok_ask, msg_ask = _gate([requirement], eff_ask, bus)
            ok_allow, msg_allow = _gate([requirement], eff_allow, bus)
        assert (ok_ask, msg_ask) == (True, "")
        assert (ok_allow, msg_allow) == (True, "")
        assert not bus.publish.called
        queue_cls.assert_not_called()

    def test_ask_at_top_tier_is_allow_in_the_tri_state(self):
        assert (
            permission_axis.needs_prompt("network:outbound", "outbound", "ask")
            == permission_axis.DISPOSITION_ALLOW
        )


# ---------------------------------------------------------------------------
# (6) an unreadable nested value lands on the DENY token, never dropped
# ---------------------------------------------------------------------------


class TestUnreadableNestedValueLandsOnDeny:
    @pytest.mark.parametrize(
        "raw_grant",
        [
            {"level": "write", "policy": "bogus"},
            {"nope": 1},
            {"level": 3, "policy": "ask"},
            "not-a-level",
        ],
    )
    def test_unreadable_grant_coerces_to_the_deny_token(self, raw_grant):
        clean = coerce_resource_permissions({"filesystem": raw_grant})
        # The key survives (never dropped -- dropping would let the model
        # refill it with its permissive pydantic default).
        assert clean == {"filesystem": permission_axis.DENY_LEVEL}
        assert SessionPermissions(**clean).filesystem == "banned"

    @pytest.mark.parametrize(
        "eff_value",
        [
            {"level": "write", "policy": "bogus"},
            {"nope": 1},
            {"level": 3, "policy": "ask"},
            {"level": "read", "policy": "ask", "extra": "junk"},
        ],
    )
    def test_the_gate_fails_closed_on_an_unreadable_effective_value(self, eff_value):
        eff = {"filesystem": eff_value}
        bus = MagicMock()
        with _queue({"approved": True, "remember": False}) as queue_cls:
            ok, msg = _gate(["filesystem:write"], eff, bus)
        assert ok is False, f"unreadable {eff_value!r} must not allow or prompt"
        assert "denied" in msg.lower()
        assert not bus.publish.called
        queue_cls.assert_not_called()

    def test_an_ask_policy_without_an_ask_tier_coerces_to_the_deny_token(self):
        # ``container`` is a boolean grain: an ``ask`` POLICY is not
        # expressible there, so it fails closed rather than surviving as a
        # value ``SessionPermissions`` would reject.
        clean = coerce_resource_permissions({"container": {"level": True, "policy": "ask"}})
        assert clean == {"container": permission_axis.DENY_LEVEL_BOOLEAN}
        assert SessionPermissions(**clean).container is False


# ---------------------------------------------------------------------------
# (7) the REST wire form of the effective profile is FLAT
# ---------------------------------------------------------------------------


@pytest.fixture
def rest_vault(tmp_path, monkeypatch):
    """Point the whole vault-backed permission chain at a temp vault."""
    root = tmp_path / "vault"
    root.mkdir()
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(root))
    return root


class TestRestEffectivePermissionsProjectsThePair:
    """GET ``/api/workspace/{ws}/effective_permissions`` must not leak the pair.

    The gate's profile carries the two-axis PAIR (``{"level": "ask",
    "policy": "ask"}`` for a network grant whose policy is not ``allow``).  The
    REST ``effective_permissions`` map is the FLAT projection -- one token per
    grain, which is what every consumer's select reads -- the policy axis
    rides alongside in ``policies`` and ``raw`` echoes the pair verbatim.
    """

    WS = "ws-policy-axis-rest"
    SID = "sess-policy-axis-rest"

    @pytest.mark.trust_harness
    def test_effective_permissions_is_flat_and_the_policy_rides_alongside(
        self, rest_vault
    ):
        import json

        from fastapi.testclient import TestClient

        from thoughtmachine.permission_store import session_grants_path
        from web_ui.backend.server import app

        ws, sid = self.WS, self.SID
        ws_dir = rest_vault / "workspaces" / ws
        ws_dir.mkdir(parents=True, exist_ok=True)
        # Capabilities MUST be permissive: a workspace with no capabilities.json
        # fails CLOSED and the gate would deny network outright.
        (ws_dir / "capabilities.json").write_text(
            json.dumps(
                {
                    "allow_docker": True,
                    "allow_network": True,
                    "filesystem_write": True,
                    "git_available": True,
                }
            ),
            encoding="utf-8",
        )
        (ws_dir / "config.json").write_text(
            json.dumps({"permissions": {"network": True}}), encoding="utf-8"
        )
        # The stored pair: a legacy flat ``network: "ask"`` migrates to
        # ``{"level": "ask", "policy": "ask"}`` (network's lowest non-banned
        # tier carries the legacy prompt policy).
        sidecar = session_grants_path(rest_vault, ws, sid)
        sidecar.parent.mkdir(parents=True, exist_ok=True)
        sidecar.write_text(
            json.dumps({"network": {"level": "ask", "policy": "ask"}}),
            encoding="utf-8",
        )

        resp = TestClient(app).get(
            f"/api/workspace/{ws}/effective_permissions",
            params={"session_id": sid},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        # The FLAT projection: one token per grain, never the nested pair.
        assert data["effective_permissions"]["network"] == "ask"
        for grain, value in data["effective_permissions"].items():
            assert not isinstance(value, dict), f"{grain} leaked a pair: {value!r}"
        # The policy axis rides alongside ...
        assert data["policies"]["network"] == "ask"
        # ... and the unprojected pair is still echoed verbatim in ``raw``.
        assert data["raw"]["network"] == {"level": "ask", "policy": "ask"}


# ---------------------------------------------------------------------------
# (7b) the payload the Permissions tab ACTUALLY reads
# ---------------------------------------------------------------------------


class TestSessionPermissionsPayloadThePanelReads:
    """GET ``/api/session/{sid}/permissions`` -- the payload the tab reads/echoes.

    This is the request the e2e tab-switch round-trip broke on.  After Apply,
    leaving the Permissions tab and coming back re-reads ``raw`` from disk
    (ConfigPanel.jsx loadSessionPermissions), and the store holds the two-axis
    PAIR for any grain whose policy is not ``allow`` --
    ``{"level": "ask", "policy": "ask"}``, the mirror of
    ``security.permission_axis.to_wire``, which serialises ONLY
    ``policy='allow'`` flat.  So:

    * ``effective`` must stay FLAT (one token per grain, never a dict): it is
      the map every ``<select>`` value/option compare reads, and a nested
      value stringifies to ``"[object Object]"``, which matches no option;
    * ``raw`` must keep the pair VERBATIM: it is the storage shape the panel
      PUTs back, and flattening it here would write the bare ``level`` back
      with an implied ``policy='allow'`` -- silently dropping the prompt.

    The pair that does reach the tab through ``raw`` is unwrapped on the read
    path by ``grainLevel`` (web_ui/frontend/src/data/permissionVocab.js).
    """

    WS = "ws-policy-axis-panel"
    SID = "sess-policy-axis-panel"

    @pytest.mark.trust_harness
    def test_effective_is_flat_and_raw_keeps_the_pair(self, rest_vault, monkeypatch):
        import json

        from fastapi.testclient import TestClient

        from thoughtmachine.permission_store import session_grants_path
        from web_ui.backend import session_routes
        from web_ui.backend.server import app

        ws, sid = self.WS, self.SID
        ws_dir = rest_vault / "workspaces" / ws
        ws_dir.mkdir(parents=True, exist_ok=True)
        # Capabilities MUST be permissive: a workspace with no capabilities.json
        # fails CLOSED and the gate would deny network outright.
        (ws_dir / "capabilities.json").write_text(
            json.dumps(
                {
                    "allow_docker": True,
                    "allow_network": True,
                    "filesystem_write": True,
                    "git_available": True,
                }
            ),
            encoding="utf-8",
        )
        (ws_dir / "config.json").write_text(
            json.dumps({"permissions": {"network": True}}), encoding="utf-8"
        )
        # The stored pair: a legacy flat ``network: "ask"`` migrates to
        # ``{"level": "ask", "policy": "ask"}``.  This is what is ON DISK when
        # the tab is entered a second time.
        sidecar = session_grants_path(rest_vault, ws, sid)
        sidecar.parent.mkdir(parents=True, exist_ok=True)
        sidecar.write_text(
            json.dumps({"network": {"level": "ask", "policy": "ask"}}),
            encoding="utf-8",
        )

        class _FakeSession:
            session_id = sid
            workspace_id = ws

        class _StubStore:
            def load_session(self, session_id, workspace_id=None):
                return _FakeSession() if session_id == sid else None

        # Only the session LOOKUP is stubbed (isolation, as in
        # tests/test_two_axis_policy_deny_wire.py); the payload builder itself
        # -- sidecar read, gate computation, projection -- is the real code.
        monkeypatch.setattr(session_routes, "_get_store", lambda: _StubStore())

        resp = TestClient(app).get(f"/api/session/{sid}/permissions")
        assert resp.status_code == 200, resp.text
        data = resp.json()
        # The map the <select> reads: FLAT, one token per grain, never a pair.
        assert data["effective"]["network"] == "ask"
        for grain, value in data["effective"].items():
            assert not isinstance(value, dict), f"{grain} leaked a pair: {value!r}"
        # The policy axis rides alongside in its own map ...
        assert data["policies"]["network"] == "ask"
        # ... and the pair is confined to the STORAGE key the panel PUTs back.
        assert data["raw"]["network"] == {"level": "ask", "policy": "ask"}


# ---------------------------------------------------------------------------
# (8) the WS push form of the effective profile is FLAT too
# ---------------------------------------------------------------------------


class TestResolveEffectivePermissionsProjectsThePair:
    """``ConfigManager.resolve_effective_permissions`` must not leak the pair.

    Its return value is embedded VERBATIM as the ``permissions`` key of every
    WS ``config_changed`` / ``session_loaded`` payload, so it has no place to
    carry a ``policies`` sidecar and MUST be the flat map -- the same shared
    projection the REST route uses.
    """

    WS = "ws-policy-axis-ws"
    SID = "sess-policy-axis-ws"

    @pytest.mark.trust_harness
    def test_effective_map_is_flat_for_a_stored_ask_pair(self, rest_vault):
        import json

        from thoughtmachine.permission_store import session_grants_path
        from web_ui.backend.config_manager import ConfigManager

        ws, sid = self.WS, self.SID
        ws_dir = rest_vault / "workspaces" / ws
        ws_dir.mkdir(parents=True, exist_ok=True)
        # Capabilities MUST be permissive: a workspace with no capabilities.json
        # fails CLOSED and the gate would deny network outright.
        (ws_dir / "capabilities.json").write_text(
            json.dumps(
                {
                    "allow_docker": True,
                    "allow_network": True,
                    "filesystem_write": True,
                    "git_available": True,
                }
            ),
            encoding="utf-8",
        )
        (ws_dir / "config.json").write_text(
            json.dumps({"permissions": {"network": True}}), encoding="utf-8"
        )
        sidecar = session_grants_path(rest_vault, ws, sid)
        sidecar.parent.mkdir(parents=True, exist_ok=True)
        sidecar.write_text(
            json.dumps({"network": {"level": "ask", "policy": "ask"}}),
            encoding="utf-8",
        )

        eff = ConfigManager.resolve_effective_permissions(None, sid, ws)
        # The FLAT projection: one token per grain, never the nested pair.
        assert eff["network"] == "ask"
        assert eff["network"] != {"level": "ask", "policy": "ask"}
        for grain, value in eff.items():
            assert not isinstance(value, dict), f"{grain} leaked a pair: {value!r}"

    def test_the_fail_closed_profile_is_flat_as_well(self, rest_vault):
        from web_ui.backend.config_manager import ConfigManager

        # No identifiers -> the vault store is unreachable -> deny-all, and the
        # deny-all profile is projected FLAT too (never a nested pair).
        eff = ConfigManager.resolve_effective_permissions(None, None, None)
        assert eff
        for grain, value in eff.items():
            assert not isinstance(value, dict), f"{grain} leaked a pair: {value!r}"
        assert eff["network"] == "banned"
        assert eff["git"] == "banned"
        assert eff["container"] is False

