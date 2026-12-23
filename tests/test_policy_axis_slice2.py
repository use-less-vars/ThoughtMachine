"""Entry-policy negative controls (was: slice-2 policy-axis negative controls).

The slice-2 pins moved PROMPTING off the level axis and onto the policy axis:
a stored grant was ``(level, policy)`` and the gate's disposition was

    required <= level                -> ALLOW   (policy allow and ask alike)
    required  > level, policy ask    -> PROMPT in a main session,
                                        DENY   in a worker context
    required  > level, policy allow  -> DENY    (never a prompt)

SLICE N+1 SUPERSEDES THAT MODEL (design §1.1/§4, rulings Q1/Q2/Q4 and §10.4):
a stored grant is ``{resource: {entry: policy}}`` and the gate's disposition
is a direct per-entry lookup

    absent entry                     -> DENY    (never a prompt)
    entry policy deny                -> DENY    (never a prompt)
    entry policy ask                 -> PROMPT  (allow only on approval),
                                        DENY in a worker context / null bus,
                                        REFUSE on an ``ask_meaningful: false``
                                        entry (§10.4 -- no prompt can be shown)
    entry policy allow               -> ALLOW   (silent)

The SAME six corners are pinned below against that ruled shape:

1. a stored flat ``filesystem: "ask"`` expands to ``{read: ask}`` ONLY (§1.4):
   ``filesystem:read`` PROMPTS and ``filesystem:write`` is DENIED, never
   prompted and never silently allowed;
2. an ``allow`` on one entry grants NO other entry (§10.2: no cross-entry
   implication), and never prompts;
3. a ``deny`` entry never prompts;
4. a worker context asks -> denial and NO ``SecurityPromptEvent`` is
   published; a null event bus denies the same way;
5. an ``ask`` at any entry PROMPTS (it no longer degrades to allow), except
   on an ``ask_meaningful: false`` entry, which REFUSES;
6. an unreadable nested value lands on the DENY token, never dropped.

Every expectation below is a LITERAL ``{resource: {entry: policy}}`` map: none
of it is derived from the code under test.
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
# (1) stored filesystem: "ask" -> read PROMPTS, write is DENIED
# ---------------------------------------------------------------------------


class TestStoredFlatAskExpandsToTheReadEntry:
    def test_stored_flat_ask_migrates_to_the_read_level_ask_policy(self):
        eff = _stored("filesystem", "ask")
        # 2e rewrite: the effective profile is now the ENTRY MAP, so the old
        # name (a flat ``ask`` migrates to the read LEVEL with the ask POLICY)
        # is kept as a comment while the expectation below is the LITERAL entry
        # map: the ruled expansion of a flat ``ask`` grants ``read: ask`` ONLY
        # (design §1.4), and every entry the expansion does NOT grant is an
        # explicit ``deny`` -- a deny row of the expansion is never promoted to
        # ``ask`` (BUG-1, 2e).
        assert eff["filesystem"] == {"read": "ask", "write": "deny"}
        # The migration must never WIDEN the old value: the flat ``ask`` was
        # NOT a silent write grant.
        assert eff["filesystem"]["write"] != "allow"
        assert eff["filesystem"]["write"] != "ask"

    def test_filesystem_read_prompts(self):
        # Old pin: "a flat filesystem: ask migrates to (read, ask), so
        # filesystem:write PROMPTS and filesystem:read is silent".  SUPERSEDED
        # -- the ruled expansion of a flat ``ask`` grants ``read: ask`` ONLY
        # (§1.4), so READ is the entry that prompts and it never runs silently.
        eff = {"filesystem": {"read": "ask"}}
        bus = MagicMock()
        with _queue({"approved": True, "remember": False}) as queue_cls:
            ok, msg = _gate(["filesystem:read"], eff, bus)
        assert (ok, msg) == (True, "")
        assert bus.publish.called, "filesystem:read must prompt, not run silently"
        event = bus.publish.call_args[0][0]
        assert "filesystem:read" in event.data["capabilities"]
        queue_cls.assert_called_once()

    def test_filesystem_write_is_denied_without_a_prompt(self):
        # Old pin: the same flat ``ask`` made filesystem:write PROMPT.
        # SUPERSEDED: the entry map carries no ``write`` row, and an absent
        # entry is DENY (Q2) -- no prompt, no queue.
        eff = {"filesystem": {"read": "ask"}}
        bus = MagicMock()
        with _queue({"approved": True, "remember": False}) as queue_cls:
            ok, msg = _gate(["filesystem:write"], eff, bus)
        assert ok is False
        assert msg == (
            "Permission denied: Tool requires filesystem:write, filesystem:write "
            "is denied by the session entry policy."
        )
        assert not bus.publish.called
        queue_cls.assert_not_called()

    def test_filesystem_read_is_denied_when_the_prompt_is_denied(self):
        # Old pin: the denied-prompt half was pinned on filesystem:WRITE.
        # SUPERSEDED: with the ruled expansion the promptable entry is
        # filesystem:read, so the denial half is pinned there.
        eff = {"filesystem": {"read": "ask"}}
        bus = MagicMock()
        with _queue({"approved": False, "remember": False}):
            ok, msg = _gate(["filesystem:read"], eff, bus)
        assert ok is False
        assert "denied" in msg.lower()
        assert bus.publish.called


# ---------------------------------------------------------------------------
# (2) an allow on ONE entry never leaks to another entry (no cross-entry
#     implication, §10.2), and never prompts
# ---------------------------------------------------------------------------


class TestAllowIsPerEntryAndNeverPrompts:
    # Old pin: "(L, allow) above L hard-denies".  SUPERSEDED -- the level axis
    # is gone, so the surviving fail-closed control is that an ``allow`` on one
    # entry satisfies NO other entry (§10.2, ruling Q7).
    @pytest.mark.parametrize(
        "eff,requirement",
        [
            (
                {"filesystem": {"read": "allow"}},
                "filesystem:write",
            ),
            (
                {"git": {"read": "allow"}},
                "git:push",
            ),
            (
                {"git": {"commit_all_branches": "allow"}},
                "git:commit_on_feature_branches",
            ),
        ],
    )
    def test_an_allow_on_another_entry_hard_denies_without_a_prompt(
        self, eff, requirement
    ):
        bus = MagicMock()
        with _queue({"approved": True, "remember": False}) as queue_cls:
            ok, msg = _gate([requirement], eff, bus)
        assert ok is False, msg
        assert msg == (
            f"Permission denied: Tool requires {requirement}, {requirement} is "
            "denied by the session entry policy."
        )
        assert not bus.publish.called, "an allow policy must never publish a prompt"
        queue_cls.assert_not_called()

    def test_the_disposition_itself_is_deny_not_prompt(self):
        # NOTE (2d): protects ``permission_axis.needs_prompt``/DISPOSITION_DENY,
        # both of which design §5 retires in N+1b.
        assert (
            permission_axis.needs_prompt("filesystem:write", "read", "allow")
            == permission_axis.DISPOSITION_DENY
        )


# ---------------------------------------------------------------------------
# (3) deny never prompts, at ANY entry including the grain's top tier
# ---------------------------------------------------------------------------


class TestDenyPolicyNeverPrompts:
    @pytest.mark.parametrize(
        "eff,requirement",
        [
            ({"filesystem": {"write": "deny"}}, "filesystem:write"),  # top tier
            ({"network": {"use": "deny"}}, "network:use"),  # top tier
            ({"host_bash": {"use": "deny"}}, "host_bash:use"),  # top tier
            ({"git": {"push": "deny"}}, "git:push"),  # top tier
        ],
    )
    def test_deny_policy_never_prompts(self, eff, requirement):
        bus = MagicMock()
        with _queue({"approved": True, "remember": False}) as queue_cls:
            ok, msg = _gate([requirement], eff, bus)
        assert ok is False, msg
        assert msg == (
            f"Permission denied: Tool requires {requirement}, {requirement} is "
            "denied by the session entry policy."
        )
        assert not bus.publish.called
        queue_cls.assert_not_called()

    def test_unknown_policy_token_fails_closed_without_prompt(self):
        eff = {"filesystem": {"write": "maybe"}}
        bus = MagicMock()
        with _queue({"approved": True, "remember": False}) as queue_cls:
            ok, msg = _gate(["filesystem:write"], eff, bus)
        assert ok is False
        assert msg == (
            "Permission denied: Tool requires filesystem:write, filesystem:write "
            "is denied by the session entry policy."
        )
        assert not bus.publish.called
        queue_cls.assert_not_called()

    def test_deny_policy_on_the_top_tier_behaves_as_deny_not_allow(self):
        # NOTE (2d): protects ``permission_axis.needs_prompt``/DISPOSITION_DENY,
        # both of which design §5 retires in N+1b.
        assert (
            permission_axis.needs_prompt("network:outbound", "outbound", "deny")
            == permission_axis.DISPOSITION_DENY
        )


# ---------------------------------------------------------------------------
# (4) worker context: ask denies and publishes NO prompt event
# ---------------------------------------------------------------------------


class TestWorkerContextAskDeniesWithoutPublishing:
    def test_worker_ask_denies_and_publishes_nothing(self):
        eff = {"filesystem": {"write": "ask"}}
        bus = MagicMock()
        with _queue({"approved": True, "remember": False}) as queue_cls:
            ok, msg = _gate(["filesystem:write"], eff, bus, is_worker_context=True)
        assert ok is False
        assert msg == (
            "Permission denied: Tool requires filesystem:write, filesystem:write "
            "is set to 'ask' \u2014 requires interactive approval; not available "
            "in worker context."
        )
        assert not bus.publish.called, "a worker context must publish no prompt"
        queue_cls.assert_not_called()

    def test_null_event_bus_denies_and_publishes_nothing(self):
        eff = {"network": {"use": "ask"}}
        bus = NullEventBus()
        with _queue({"approved": True, "remember": False}) as queue_cls:
            ok, msg = _gate(["network:use"], eff, bus)
        assert ok is False
        assert msg == (
            "Permission denied: network:use required by 'ProbeTool' \u2014 ask "
            "requires interactive approval; not available in worker context."
        )
        queue_cls.assert_not_called()

    def test_worker_ask_on_the_read_entry_still_denies(self):
        # Old pin: "a worker ask AT OR BELOW its level still ALLOWS".
        # SUPERSEDED: an ``ask`` policy never degrades to allow, and a worker
        # context cannot prompt at any entry, so the read entry denies too.
        eff = {"filesystem": {"read": "ask"}}
        bus = MagicMock()
        with _queue({"approved": True, "remember": False}) as queue_cls:
            ok, msg = _gate(["filesystem:read"], eff, bus, is_worker_context=True)
        assert ok is False
        assert msg == (
            "Permission denied: Tool requires filesystem:read, filesystem:read "
            "is set to 'ask' \u2014 requires interactive approval; not available "
            "in worker context."
        )
        assert not bus.publish.called
        queue_cls.assert_not_called()

    def test_worker_allow_entry_still_allows_silently(self):
        # The surviving half of the old "still allows" pin: an explicit allow
        # entry needs no prompt, so a worker context runs it.
        eff = {"filesystem": {"read": "allow"}}
        bus = MagicMock()
        with _queue({"approved": True, "remember": False}) as queue_cls:
            ok, msg = _gate(["filesystem:read"], eff, bus, is_worker_context=True)
        assert (ok, msg) == (True, "")
        assert not bus.publish.called
        queue_cls.assert_not_called()


# ---------------------------------------------------------------------------
# (5) ask PROMPTS at every promptable entry; ask_meaningful:false REFUSES
# ---------------------------------------------------------------------------


class TestAskPolicyAlwaysPrompts:
    # Old pin: "an ask policy at the grain's TOP tier behaves as ALLOW --
    # nothing can reach above it".  SUPERSEDED: the policy is now per entry
    # and an ``ask`` entry always prompts; there is no tier above it to be
    # equivalent to.
    @pytest.mark.parametrize(
        "eff,requirement",
        [
            ({"network": {"use": "ask"}}, "network:use"),
            ({"filesystem": {"write": "ask"}}, "filesystem:write"),
            ({"visual": {"view": "ask"}}, "visual:view"),
            ({"git": {"push": "ask"}}, "git:push"),
        ],
    )
    def test_an_ask_entry_prompts_and_runs_only_on_approval(self, eff, requirement):
        bus = MagicMock()
        with _queue({"approved": True, "remember": False}) as queue_cls:
            ok, msg = _gate([requirement], eff, bus)
        assert (ok, msg) == (True, "")
        assert bus.publish.called, "an ask entry must prompt"
        event = bus.publish.call_args[0][0]
        assert requirement in event.data["capabilities"]
        queue_cls.assert_called_once()

    @pytest.mark.parametrize(
        "eff,requirement",
        [
            ({"host_bash": {"use": "ask"}}, "host_bash:use"),
            ({"container": {"use": "ask"}}, "container:use"),
            ({"ee_solver": {"use": "ask"}}, "ee_solver:use"),
        ],
    )
    def test_an_ask_on_an_ask_meaningful_false_entry_refuses_without_a_prompt(
        self, eff, requirement
    ):
        # Ruling §10.4: a stored ``ask`` on an ``ask_meaningful: false`` entry
        # REFUSES at the entry_policy layer -- no prompt is ever shown for an
        # entry whose underlying layer cannot honour an approval.
        bus = MagicMock()
        with _queue({"approved": True, "remember": False}) as queue_cls:
            ok, msg = _gate([requirement], eff, bus)
        assert ok is False
        assert msg == (
            f"Permission denied: Tool requires {requirement}, {requirement} is "
            "set to 'ask' but ask is not meaningful for this entry "
            "(ask_meaningful:false) \u2014 no prompt can be shown for it; refused."
        )
        assert not bus.publish.called
        queue_cls.assert_not_called()

    def test_ask_at_top_tier_is_allow_in_the_tri_state(self):
        # NOTE (2d): protects ``permission_axis.needs_prompt``/DISPOSITION_ALLOW,
        # both of which design §5 retires in N+1b.
        assert (
            permission_axis.needs_prompt("network:outbound", "outbound", "ask")
            == permission_axis.DISPOSITION_ALLOW
        )


# ---------------------------------------------------------------------------
# (6) an unreadable nested value lands on the DENY token, never dropped
# ---------------------------------------------------------------------------


class TestUnreadableNestedValueLandsOnDeny:
    @pytest.mark.parametrize(
        "raw_grant,expected",
        [
            ({"write": "bogus"}, {"write": "deny"}),
            ({"nope": 1}, {}),
            ({"write": 3}, {"write": "deny"}),
            ("not-a-level", {"read": "deny", "write": "deny"}),
            ({"level": "write", "policy": "bogus"}, {"read": "deny", "write": "deny"}),
            ({"level": 3, "policy": "ask"}, {"read": "deny", "write": "deny"}),
        ],
    )
    def test_unreadable_grant_coerces_to_the_deny_token(self, raw_grant, expected):
        clean = coerce_resource_permissions({"filesystem": raw_grant})
        # The key survives (never dropped -- dropping would let the model
        # refill it with its permissive pydantic default), and every row it
        # carries is a literal DENY.
        assert clean == {"filesystem": expected}
        assert SessionPermissions(**clean).filesystem == expected

    @pytest.mark.parametrize(
        "eff_value",
        [
            {"write": "bogus"},
            {"nope": 1},
            {"write": 3},
            {"read": "ask", "extra": "junk"},
        ],
    )
    def test_the_gate_fails_closed_on_an_unreadable_effective_value(self, eff_value):
        eff = {"filesystem": eff_value}
        bus = MagicMock()
        with _queue({"approved": True, "remember": False}) as queue_cls:
            ok, msg = _gate(["filesystem:write"], eff, bus)
        assert ok is False, f"unreadable {eff_value!r} must not allow or prompt"
        assert msg == (
            "Permission denied: Tool requires filesystem:write, filesystem:write "
            "is denied by the session entry policy."
        )
        assert not bus.publish.called
        queue_cls.assert_not_called()

    def test_an_ask_policy_without_an_ask_tier_is_stored_and_refused(self):
        # Old pin: "a container (boolean) grain cannot express an ask POLICY,
        # so it coerces to the deny token".  SUPERSEDED -- ``ask`` is storable
        # on EVERY resource (Q4); what refuses is the GATE, at the
        # entry_policy layer (§10.4), and no prompt is ever shown.
        clean = coerce_resource_permissions({"container": {"level": True, "policy": "ask"}})
        assert clean == {"container": {"use": "ask"}}
        assert SessionPermissions(**clean).container == {"use": "ask"}

        bus = MagicMock()
        with _queue({"approved": True, "remember": False}) as queue_cls:
            ok, msg = _gate(["container:use"], {"container": {"use": "ask"}}, bus)
        assert ok is False
        assert msg == (
            "Permission denied: Tool requires container:use, container:use is "
            "set to 'ask' but ask is not meaningful for this entry "
            "(ask_meaningful:false) \u2014 no prompt can be shown for it; refused."
        )
        assert not bus.publish.called
        queue_cls.assert_not_called()


# ---------------------------------------------------------------------------
# (7) the REST wire form of the effective profile is the ENTRY MAP
# ---------------------------------------------------------------------------


@pytest.fixture
def rest_vault(tmp_path, monkeypatch):
    """Point the whole vault-backed permission chain at a temp vault."""
    root = tmp_path / "vault"
    root.mkdir()
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(root))
    return root


class TestRestEffectivePermissionsProjectsThePair:
    """GET ``/api/workspace/{ws}/effective_permissions`` serves the ENTRY MAP.

    SUPERSEDED CONTRACT: this class used to pin a FLAT projection -- one token
    per grain (``"ask"``) -- with the policy axis riding alongside in a
    ``policies`` sidecar, and the two-axis pair echoed verbatim in ``raw``.
    Design §4 RETIRES that form: ``effective_permissions`` IS the per-entry
    policy map (``{"network": {"use": "ask"}}``), the flat token no longer
    exists, the ``policies`` sidecar is gone (pinned ABSENT below so the
    retired projection cannot come back), and ``raw`` echoes the same
    per-entry map (a stored legacy pair ``{"level": "ask", "policy":
    "ask"}`` migrates to ``{"use": "ask"}``).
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
        # SUPERSEDED PIN (was: the FLAT token "ask" per grain, with the pair in
        # a ``policies`` sidecar).  The served effective profile IS the
        # per-entry policy map, and the flat token is gone.
        assert data["effective_permissions"]["network"] == {"use": "ask"}
        for grain, value in data["effective_permissions"].items():
            assert isinstance(value, dict), f"{grain} lost its entry map: {value!r}"
            for entry, policy in value.items():
                assert not isinstance(policy, dict), (
                    f"{grain}.{entry} leaked a nested value: {policy!r}"
                )
        # The retired ``policies`` sidecar is GONE, not merely empty.
        assert "policies" not in data
        # ``raw`` echoes the same per-entry map: the stored legacy pair
        # ``{"level": "ask", "policy": "ask"}`` migrated to ``{"use": "ask"}``.
        assert data["raw"]["network"] == {"use": "ask"}


# ---------------------------------------------------------------------------
# (7b) the payload the Permissions tab ACTUALLY reads
# ---------------------------------------------------------------------------


class TestSessionPermissionsPayloadThePanelReads:
    """GET ``/api/session/{sid}/permissions`` -- the payload the tab reads/echoes.

    This is the request the e2e tab-switch round-trip broke on.  After Apply,
    leaving the Permissions tab and coming back re-reads the session grants
    from disk, and the store holds the ruled per-entry map
    ``{resource: {entry: policy}}`` -- a legacy two-axis pair
    ``{"level": "ask", "policy": "ask"}`` migrates to ``{"use": "ask"}``.

    SUPERSEDED CONTRACT: this class used to pin ``effective`` as a FLAT map
    (one token per grain), ``raw`` as the verbatim two-axis pair, and a
    ``policies`` sidecar alongside.  Design §4 RETIRES that form: BOTH
    ``effective`` and ``raw`` are the per-entry policy map, the flat token no
    longer exists, and the ``policies`` sidecar is gone (pinned ABSENT below
    so the retired projection cannot come back).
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
        # SUPERSEDED PIN (was: ``effective`` FLAT with one token per grain,
        # ``raw`` the two-axis pair, and a ``policies`` sidecar).  The ruled
        # shape is the per-entry policy map, and the flat token is gone.
        assert data["effective"]["network"] == {"use": "ask"}
        for grain, value in data["effective"].items():
            assert isinstance(value, dict), f"{grain} lost its entry map: {value!r}"
            for entry, policy in value.items():
                assert not isinstance(policy, dict), (
                    f"{grain}.{entry} leaked a nested value: {policy!r}"
                )
        # The retired ``policies`` sidecar is GONE, not merely empty.
        assert "policies" not in data
        # ``raw`` is the same per-entry map: the stored legacy pair migrated.
        assert data["raw"]["network"] == {"use": "ask"}


# ---------------------------------------------------------------------------
# (8) the WS push form of the effective profile is the ENTRY MAP too
# ---------------------------------------------------------------------------


class TestResolveEffectivePermissionsProjectsThePair:
    """``ConfigManager.resolve_effective_permissions`` returns the ENTRY MAP.

    Its return value is embedded VERBATIM as the ``permissions`` key of every
    WS ``config_changed`` / ``session_loaded`` payload.  Per design §4 that
    value IS the per-entry policy map (``{"network": {"use": "ask"}}``), the
    same shape the REST route serves.

    SUPERSEDED CONTRACT: this class used to pin a FLAT map (one token per
    grain, ``"ask"``/``"banned"``, ``False`` for container).  That projection
    is retired: every grain carries its entry map and no entry may leak a
    nested value; the fail-closed profile is deny-all on every entry.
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
        # SUPERSEDED PIN (was: the FLAT token "ask" per grain).  The resolved
        # profile IS the per-entry policy map, and the flat token is gone.
        assert eff["network"] == {"use": "ask"}
        assert eff["network"] != "ask"
        for grain, value in eff.items():
            assert isinstance(value, dict), f"{grain} lost its entry map: {value!r}"
            for entry, policy in value.items():
                assert not isinstance(policy, dict), (
                    f"{grain}.{entry} leaked a nested value: {policy!r}"
                )

    def test_the_fail_closed_profile_is_flat_as_well(self, rest_vault):
        from web_ui.backend.config_manager import ConfigManager

        # No identifiers -> the vault store is unreachable -> deny-all, and the
        # deny-all profile is the DENY ENTRY MAP on every entry.
        eff = ConfigManager.resolve_effective_permissions(None, None, None)
        assert eff
        # SUPERSEDED PIN (was: FLAT deny tokens -- ``"banned"`` per grain and
        # ``False`` for container).  Every grain is an entry map and no entry
        # leaks a scalar policy.
        for grain, value in eff.items():
            assert isinstance(value, dict), f"{grain} leaked a scalar: {value!r}"
            for entry, policy in value.items():
                assert policy == "deny", f"{grain}.{entry} is not deny: {policy!r}"
        assert eff["network"] == {"use": "deny"}
        assert eff["git"] == {
            "read": "deny",
            "commit_on_feature_branches": "deny",
            "commit_all_branches": "deny",
            "push": "deny",
        }
        assert eff["container"] == {"use": "deny"}
