"""
E2E regression test: tab switching and the READ-ONLY permission-grant surface.

Contract under test
-------------------
The security gate now serves every grain as an ENTRY MAP (one policy per
entry, e.g. ``network: {"use": "deny"}``) and the Permissions tab renders it
READ-ONLY: the panel shows the grant EXACTLY as it was served
(``use: deny``, ``connect: deny, call: deny``, ...) with a note explaining
why no level control is offered.  There is NO per-grain <select> for an
entry-map grain, so the panel can never paint a fabricated default.

The regression this pins: a <select value={undefined}> (or one fed an
entry-map OBJECT) is UNCONTROLLED / unrepresentable and the browser paints
its FIRST option -- which is the most permissive one on every grain
(``network`` options are listed permissive-first: write, outbound, ask,
banned).  A fresh session whose stored sidecar is ``{}`` therefore used to
be displayed as if it had been granted the permissive option.  The Permissions
tab must instead show the served entry map, never a legacy level string.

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
Phase 1 - a fresh custom session shows its SERVED entry map, read-only:
  1. Open session A, open the Permissions tab.
  2. ``perm-entry-map-network`` is visible and its text has the entry-map
     shape (``entry: policy[, entry: policy]``) -- NEVER a legacy level
     string.  For a fresh session the stored sidecar is ``{}``, so the
     panel falls back to the framework SAFE_DEFAULTS ``{"use": "deny"}``
     and the summary reads ``use: deny`` (fail-closed, never permissive).
  3. ``perm-entry-map-note-network`` says the grant is read-only.
  4. There are ZERO <select> elements in the Network block.

Phase 2 - a change persisted OUT OF BAND appears after a tab round-trip:
  5. ``PUT /api/session/{id}/permissions`` with
     ``{"network": {"use": "ask"}}`` (the research-workspace ceiling caps
     ``filesystem`` at ``read`` and ``container`` at ``banned``, but allows
     ``network`` up to ``ask``; the PUT is a FULL REPLACE of the canonical
     grant map, so omitted grains re-fill from the safe defaults).
  6. Switch to session tab B and back to A (the Permissions tab stays
     active; the panel is not remounted, it re-reads on becoming active).
  7. The Network summary now reads ``use: ask`` -- still a summary, still
     zero <select> elements.

Phase 3 - persistence back to the default:
  8. ``PUT {"network": {"use": "deny"}}``, round-trip again, summary reads
     ``use: deny``.

Evidence capture: the test prints (1) the UI summary text, (2) REST
snapshots (workspace permissions / summary / effective-permissions) and
(3) WebSocket ``config_changed`` / ``session_loaded`` frames for the
affected session, so a failure can be classified as frontend-only loss,
backend session loss, or apply-never-persisted.
"""

import re

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect

pytestmark = pytest.mark.e2e

SESSION_A_NAME = "perm-switch-a"
SESSION_B_NAME = "perm-switch-b"

#: The framework SAFE_DEFAULTS entry map for ``network`` is ``{"use": "deny"}``
#: (thoughtmachine/security.py SAFE_DEFAULTS via RESOURCE_CATALOG).  A fresh
#: session's stored sidecar is ``{}``, so this is what the read-only summary
#: must show -- fail-closed, never the permissive first <option>.
NETWORK_SAFE_SUMMARY = "use: deny"
NETWORK_CHANGED_SUMMARY = "use: ask"

#: The entry-map summary shape produced by permissionVocab.entryMapSummary():
#: ``entry: policy`` pairs joined by ", ".  A legacy level string
#: ("read" / "banned" / "Write") or a bare boolean can never match this.
_ENTRY_MAP_SHAPE = re.compile(r"^[A-Za-z_]+: (allow|ask|deny)(, [A-Za-z_]+: (allow|ask|deny))*$")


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


def _network_summary(page):
    """The read-only Network grant summary in the active pane."""
    return _active_pane(page).get_by_test_id("perm-entry-map-network")


def _network_note(page):
    """The read-only note rendered beside the Network grant summary."""
    return _active_pane(page).get_by_test_id("perm-entry-map-note-network")


def _network_block_selects(page):
    """Any <select> inside the Network block.

    ``label has_text`` matches an ancestor div too, so scope to the label's
    own parent (the per-permission div).  The read-only contract requires
    this count to be ZERO.
    """
    pane = _active_pane(page)
    return pane.locator("label", has_text="Network").first.locator("..").locator("select")


def test_tab_switch_permission_state(
    page, e2e_frontend, e2e_backend, workspace, e2e_auth_headers
):
    import httpx

    base_url = e2e_frontend["base_url"]
    ws_id = workspace["ws_id"]
    backend_url = e2e_backend["base_url"]

    # ── Create two sessions via the backend REST API ──────────────────────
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

    # ── WebSocket frame capture (config_changed / session_loaded) ─────────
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

    # ── REST snapshots for evidence classification ────────────────────────
    def _rest_snapshot(tag):
        lines = [f"--- REST snapshot [{tag}] ---"]
        for label, path, params in (
            ("permissions", f"/api/workspace/{ws_id}/permissions", None),
            ("summary", f"/api/workspace/{ws_id}/summary", None),
            ("effective_underscore", f"/api/workspace/{ws_id}/effective_permissions",
             {"session_id": sid_a}),
            ("effective_hyphen", f"/api/workspace/{ws_id}/effective-permissions",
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

    def _summary_text(tag):
        """Print (and return) the Network summary text as evidence."""
        try:
            text = _network_summary(page).inner_text().strip()
        except Exception as exc:
            print(f"UI network summary [{tag}]: ERR {exc}", flush=True)
            return ""
        print(f"UI network summary [{tag}]: {text!r}", flush=True)
        assert _ENTRY_MAP_SHAPE.match(text), (
            f"Network grant summary [{tag}] is not an entry-map summary: {text!r}. "
            "A legacy level string (or an empty/boolean value) here means the "
            "read-only entry-map contract regressed."
        )
        return text

    # ── Open session A, Permissions tab ───────────────────────────────────
    page.goto(f"{base_url}/#/workspace/{ws_id}/session/{sid_a}")
    _wait_config_panel_ready(page)

    page.get_by_role("button", name="Permissions", exact=True).click()

    summary = _network_summary(page)
    expect(summary).to_be_visible(timeout=15000)
    # Wait for the permissions GET to resolve and the summary to render.
    expect(summary).not_to_have_text("", timeout=15000)

    # ══ Phase 1: a fresh session shows its SERVED entry map, read-only ═════
    initial = _summary_text("phase1-initial")
    if initial == NETWORK_CHANGED_SUMMARY:
        pytest.fail(
            f"network summary is already {NETWORK_CHANGED_SUMMARY!r}; "
            "cannot exercise a change"
        )
    # Fresh custom session: stored sidecar {} -> SAFE_DEFAULTS {"use": "deny"}.
    expect(summary).to_have_text(NETWORK_SAFE_SUMMARY, timeout=15000)

    note = _network_note(page)
    expect(note).to_be_visible(timeout=10000)
    expect(note).to_contain_text("read-only", timeout=10000)

    # No level control is offered for an entry-map grain.
    expect(_network_block_selects(page)).to_have_count(0)

    _rest_snapshot("phase1-initial")

    # ══ Phase 2: an out-of-band change appears after a tab round-trip ══════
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

    # Tab round-trip: A → B → A.  ConfigPanel is never unmounted; on becoming
    # active again it re-reads GET /api/session/{id}/permissions.  The
    # Permissions tab stays selected (activeTab persists), so it is NOT
    # clicked again.
    _switch_tab(page, SESSION_B_NAME)
    _wait_config_panel_ready(page)

    _switch_tab(page, SESSION_A_NAME)
    _wait_config_panel_ready(page)

    expect(_network_summary(page)).to_be_visible(timeout=15000)
    expect(_network_summary(page)).to_have_text(NETWORK_CHANGED_SUMMARY, timeout=15000)
    expect(_network_block_selects(page)).to_have_count(0)
    _summary_text("phase2-after-roundtrip")
    _rest_snapshot("phase2-after-roundtrip")

    # ══ Phase 3: persist the default again and round-trip back ═════════════
    with httpx.Client(timeout=30, headers=e2e_auth_headers) as client:
        restored = _put_network_permissions(
            client, {"network": {"use": "deny"}}, "phase3-restore-deny"
        )
        restored_raw = restored.get("raw") or {}
        assert (restored_raw.get("network") or {}).get("use") == "deny", (
            "backend stored the network grant as "
            f"{restored_raw.get('network')!r}, expected {{'use': 'deny'}}"
        )

    _switch_tab(page, SESSION_B_NAME)
    _wait_config_panel_ready(page)

    _switch_tab(page, SESSION_A_NAME)
    _wait_config_panel_ready(page)

    expect(_network_summary(page)).to_be_visible(timeout=15000)
    expect(_network_summary(page)).to_have_text(NETWORK_SAFE_SUMMARY, timeout=15000)
    expect(_network_block_selects(page)).to_have_count(0)
    _summary_text("phase3-after-roundtrip")
    _rest_snapshot("phase3-after-roundtrip")

    # ── Dump captured WS frames (config_changed / session_loaded) ─────────
    print(f"--- WS frames captured: {len(ws_frames)} ---", flush=True)
    for url, txt in ws_frames:
        if sid_a in txt or "load_session" in txt:
            print(f"[WS {url}] {txt[:1200]}", flush=True)
