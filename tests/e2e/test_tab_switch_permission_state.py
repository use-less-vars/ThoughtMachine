"""
E2E regression test: tab switching and the per-ENTRY network policy control.

Contract under test
-------------------
The security gate serves every session grain as an ENTRY MAP (one policy per
entry, e.g. ``network: {"use": "deny"}``), and the Permissions tab renders ONE
policy <select> per ENTRY the SERVED vocabulary names (GET
/api/permission-vocab).  For ``network`` that is exactly one native select,
identified by ``data-testid="perm-entry-network-use"``, and its value is the
policy the panel holds for that entry.

The regression this pins: a <select value={undefined}> (or one FED the
entry-map OBJECT, or one whose value matches no <option>) is UNCONTROLLED /
unrepresentable, and the browser paints its FIRST option -- the most permissive
one -- which is a grant the operator never chose.  A fresh session whose stored
sidecar is ``{}`` therefore used to be displayed as if it had been granted that
permissive option.  An entry the stored sidecar does NOT name is DENY at the
gate (absent = deny), so its select must read ``deny``, never the browser's
first option.

The RETIRED read-only summary surface (``perm-entry-map-network`` /
``perm-entry-map-note-network``, and the "zero <select> in the Network block"
assertion that went with it) is GONE: the entry control is now EDITABLE, so
this test asserts the entry select's VALUE instead.

Tab-switch state contract (unchanged, and still exercised here)
---------------------------------------------------------------
* The session deck keeps every session pane MOUNTED and merely hides the
  inactive ones (App.jsx renders ``.session-tab-pane-hidden`` and only
  toggles the ``isActive`` prop; styles.css sets ``display:none``), so
  switching tabs does NOT unmount ConfigPanel.  On the ``isActive``
  false -> true edge ConfigPanel re-reads
  ``GET /api/session/{id}/permissions``, so a change persisted OUT OF BAND
  is reflected after an A -> B -> A tab round-trip.
* Permission edits are TAB-LOCAL, never store drafts; nothing is written by
  the UI here.

Scenario
--------
Phase 1 - a fresh custom session shows the DENY it did not name:
  1. Open session A, open the Permissions tab.
  2. The session permissions GET has landed (``permissions-resolved-at`` is
     visible).
  3. ``perm-entry-network-use`` is visible, ENABLED, and reads ``deny``.  For
     a fresh session the stored sidecar is ``{}``, so the panel completes the
     map over the served entry list and absent reads ``deny`` -- fail-closed,
     never the permissive first <option>.

Phase 2 - a change persisted OUT OF BAND appears after a tab round-trip:
  4. ``PUT /api/session/{id}/permissions`` with
     ``{"network": {"use": "ask"}}`` (the research-workspace ceiling caps
     ``filesystem`` at ``read`` and ``container`` at ``banned``, but allows
     ``network`` up to ``ask``; the PUT is a FULL REPLACE of the canonical
     grant map, so omitted grains re-fill from the safe defaults).
  5. Switch to session tab B and back to A (the Permissions tab stays
     active; the panel is not remounted, it re-reads on becoming active).
  6. ``perm-entry-network-use`` now reads ``ask``.

Phase 3 - persistence back to the default:
  7. ``PUT {"network": {"use": "deny"}}``, round-trip again, the select reads
     ``deny``.

Evidence capture: the test prints (1) the UI select value, (2) REST
snapshots (workspace permissions / summary / effective-permissions) and
(3) WebSocket ``config_changed`` / ``session_loaded`` frames for the
affected session, so a failure can be classified as frontend-only loss,
backend session loss, or apply-never-persisted.
"""

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect

pytestmark = pytest.mark.e2e

SESSION_A_NAME = "perm-switch-a"
SESSION_B_NAME = "perm-switch-b"

#: The per-ENTRY policy select EntryPolicyControl renders for network/use:
#: ``data-testid={`perm-entry-${resource}-${entry.name}`}``.
NETWORK_ENTRY_SELECT_ID = "perm-entry-network-use"

#: Policy values the served vocabulary offers (ENTRY_POLICIES).
#: The framework SAFE_DEFAULTS entry map for ``network`` is ``{"use": "deny"}``
#: (thoughtmachine/security.py SAFE_DEFAULTS via RESOURCE_CATALOG).  A fresh
#: session's stored sidecar is ``{}``, and an entry the sidecar does not name is
#: DENY at the gate, so the select must read ``deny`` -- fail-closed, never the
#: permissive first <option>.
NETWORK_DENY = "deny"
NETWORK_ASK = "ask"


def _wait_config_panel_ready(page, timeout=20000):
    """Wait until the session ConfigPanel is rendered and Apply is enabled."""
    apply_btn = page.get_by_role("button", name="Apply", exact=True)
    expect(apply_btn).to_be_enabled(timeout=timeout)


def _switch_tab(page, name):
    """Click the session tab whose label span matches *name*."""
    tab = page.locator(".tab-item", has=page.locator(".tab-label", has_text=name)).first
    expect(tab).to_be_visible(timeout=10000)
    tab.click()


def _active_pane(page):
    """The VISIBLE session pane.

    The keep-mounted deck leaves every visited session's pane in the DOM and
    hides the inactive ones with ``.session-tab-pane-hidden`` (display:none).
    ``get_by_test_id`` does NOT skip hidden elements the way ``get_by_role``
    does, so every permission locator is scoped to this pane: otherwise a
    second visited session's hidden pane makes the locator ambiguous.
    """
    return page.locator(".session-tab-pane:not(.session-tab-pane-hidden)").first


def _network_entry_select(page):
    """The per-ENTRY policy <select> for network/use in the active pane."""
    return _active_pane(page).get_by_test_id(NETWORK_ENTRY_SELECT_ID)


def _wait_permissions_loaded(page, timeout=20000):
    """Wait until the session permissions GET has landed.

    ConfigPanel renders ``permissions-resolved-at`` only once the tab-local
    permissions payload (stored raw map + resolved_at) is in place.  Permission
    edits are a no-op until then, so every assertion below is only meaningful
    after this line appears.
    """
    resolved = _active_pane(page).get_by_test_id("permissions-resolved-at")
    expect(resolved).to_be_visible(timeout=timeout)


def _round_trip_a_b_a(page, sid_a, timeout=20000):
    """Tab round-trip A -> B -> A, synchronized on the permissions re-read.

    ConfigPanel is never unmounted by the deck; on the ``isActive`` false -> true
    edge it re-reads ``GET /api/session/{id}/permissions`` for the session it
    just re-activated.  Wrapping the switch back to A in ``expect_response``
    makes that re-read a HARD synchronization point (no sleep) and proves the
    re-read happened at all -- which is the tab-switch contract itself.
    """
    _switch_tab(page, SESSION_B_NAME)
    _wait_config_panel_ready(page)
    with page.expect_response(
        lambda resp: f"/api/session/{sid_a}/permissions" in resp.url
        and resp.request.method == "GET",
        timeout=timeout,
    ):
        _switch_tab(page, SESSION_A_NAME)
    _wait_config_panel_ready(page)


def test_tab_switch_permission_state(
    page, e2e_frontend, e2e_backend, workspace, e2e_auth_headers
):
    import httpx

    base_url = e2e_frontend["base_url"]
    ws_id = workspace["ws_id"]
    backend_url = e2e_backend["base_url"]

    # -- Create two sessions via the backend REST API ------------------------
    with httpx.Client(timeout=30, headers=e2e_auth_headers) as client:
        resp_a = client.post(
            f"{backend_url}/api/session/create",
            json={"name": SESSION_A_NAME, "workspace_id": ws_id, "mode": "custom"},
        )
        resp_a.raise_for_status()
        sid_a = resp_a.json()["session_id"]

        resp_b = client.post(
            f"{backend_url}/api/session/create",
            json={"name": SESSION_B_NAME, "workspace_id": ws_id, "mode": "custom"},
        )
        resp_b.raise_for_status()
        sid_b = resp_b.json()["session_id"]

    # -- WebSocket frame capture (config_changed / session_loaded) -----------
    ws_frames = []

    def _on_ws(ws):
        def _on_frame(payload):
            try:
                txt = payload if isinstance(payload, str) else payload.decode("utf-8", "replace")
            except Exception:
                return
            if any(k in txt for k in ("config_changed", "session_loaded", "load_session")):
                ws_frames.append((ws.url, txt[:1500]))
        ws.on("framereceived", _on_frame)

    page.on("websocket", _on_ws)

    # -- REST snapshots for evidence classification --------------------------
    def _rest_snapshot(tag):
        lines = [f"--- REST snapshot [{tag}] ---"]
        for label, path, params in (
            ("permissions", f"/api/workspace/{ws_id}/permissions", None),
            ("summary", f"/api/workspace/{ws_id}/summary", None),
            ("effective_underscore", f"/api/workspace/{ws_id}/effective_permissions",
             {"session_id": sid_a}),
            ("effective-hyphen", f"/api/workspace/{ws_id}/effective-permissions",
             {"session_id": sid_a}),
        ):
            try:
                r = httpx.get(
                    backend_url + path,
                    params=params,
                    headers=e2e_auth_headers,
                    timeout=10,
                )
                lines.append(f"{label}: {r.status_code} {r.text[:400]}")
            except Exception as exc:
                lines.append(f"{label}: ERR {exc}")
        print("\n".join(lines), flush=True)

    def _put_network_permissions(client, body, tag):
        """Out-of-band write of the session's raw grant map (full replace)."""
        r = client.put(
            f"{backend_url}/api/session/{sid_a}/permissions",
            json=body,
        )
        print(
            f"PUT /api/session/{sid_a}/permissions [{tag}] -> "
            f"{r.status_code} {r.text[:400]}",
            flush=True,
        )
        assert r.status_code == 200, (
            f"PUT /api/session/{sid_a}/permissions [{tag}] failed: "
            f"{r.status_code} {r.text[:400]}"
        )
        return r.json()

    def _network_value(tag):
        """Print (and return) the network entry select's value as evidence."""
        try:
            value = _network_entry_select(page).input_value()
        except Exception as exc:
            print(f"UI network entry select [{tag}]: ERR {exc}", flush=True)
            raise
        print(f"UI network entry select [{tag}]: {value!r}", flush=True)
        return value

    # -- Open session A, Permissions tab ------------------------------------
    page.goto(f"{base_url}/#/workspace/{ws_id}/session/{sid_a}")
    _wait_config_panel_ready(page)

    page.get_by_role("button", name="Permissions", exact=True).click()

    # The per-entry select renders from the SERVED vocabulary and the served
    # defaults mirror; both land after the panel mounts.
    expect(_network_entry_select(page)).to_be_visible(timeout=15000)

    # Wait for the permissions GET to resolve before trusting the value.
    _wait_permissions_loaded(page)

    # == Phase 1: a fresh session shows DENY for the entry it did not name ==
    # Fresh custom session: stored sidecar {} -> absent = deny at the gate.
    expect(_network_entry_select(page)).to_be_enabled(timeout=15000)
    expect(_network_entry_select(page)).to_have_value(NETWORK_DENY, timeout=15000)
    assert _network_value("phase1-initial") == NETWORK_DENY

    _rest_snapshot("phase1-initial")

    # == Phase 2: an out-of-band change appears after a tab round-trip ======
    with httpx.Client(timeout=30, headers=e2e_auth_headers) as client:
        written = _put_network_permissions(
            client, {"network": {"use": "ask"}}, "phase2-set-ask"
        )
        written_raw = written.get("raw") or {}
        assert (written_raw.get("network") or {}).get("use") == "ask", (
            "backend stored the network grant as "
            f"{written_raw.get('network')!r}, expected {{'use': 'ask'}}"
        )

    _rest_snapshot("phase2-after-put")

    _round_trip_a_b_a(page, sid_a)

    # The re-read on the isActive edge brought the out-of-band 'ask' in.
    expect(_network_entry_select(page)).to_have_value(NETWORK_ASK, timeout=15000)
    assert _network_value("phase2-after-roundtrip") == NETWORK_ASK
    _rest_snapshot("phase2-after-roundtrip")

    # == Phase 3: persist the default again and round-trip back =============
    with httpx.Client(timeout=30, headers=e2e_auth_headers) as client:
        restored = _put_network_permissions(
            client, {"network": {"use": "deny"}}, "phase3-restore-deny"
        )
        restored_raw = restored.get("raw") or {}
        assert (restored_raw.get("network") or {}).get("use") == "deny", (
            "backend stored the network grant as "
            f"{restored_raw.get('network')!r}, expected {{'use': 'deny'}}"
        )

    _round_trip_a_b_a(page, sid_a)

    expect(_network_entry_select(page)).to_have_value(NETWORK_DENY, timeout=15000)
    assert _network_value("phase3-after-roundtrip") == NETWORK_DENY
    _rest_snapshot("phase3-after-roundtrip")

    # -- Dump captured WS frames (config_changed / session_loaded) ----------
    print(f"--- WS frames captured: {len(ws_frames)} ---", flush=True)
    for url, txt in ws_frames:
        if sid_a in txt or "load_session" in txt:
            print(f"[WS {url}] {txt[:1200]}", flush=True)
