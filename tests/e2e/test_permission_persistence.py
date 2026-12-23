"""End-to-end browser test: workspace permission ceiling persistence.

Requires ``--run-e2e`` (see tests/e2e/README.md).  The test drives the real
UI (Vite dev server + FastAPI backend subprocess) with Playwright:

1. Open the workspace selector, enter the workspace and switch to the
   ``Permissions & Resources`` tab.  That tab renders one BINARY ceiling
   switch per served, editable resource: a ``role="switch"`` button with
   ``data-testid="perm-ceiling-<name>"`` and the real boolean ceiling in
   ``aria-checked``.
2. Flip the ``Filesystem`` ceiling switch, so it shows the OPPOSITE of the
   state the currently saved config produced on load.
3. Apply the change via the UI (PUT /api/workspace/{id}/permissions) and
   cross-check the saved map over REST: the stored value is a real JSON
   boolean under the resource name, not a string level.
4. Restart the backend subprocess (same vault, same port).
5. Reload the UI and assert the persisted boolean is shown again by the
   switch, and that REST still reports the same boolean.
"""

import pytest

pytest.importorskip("playwright.sync_api")

import httpx  # noqa: E402
from playwright.sync_api import expect  # noqa: E402

pytestmark = pytest.mark.e2e

# The served, editable resource this test flips.  ``filesystem`` is not
# display-only, so the tab renders an interactive ceiling switch for it.
RESOURCE = "filesystem"


def _open_permissions_tab(page, base_url, ws_id):
    """Navigate to the workspace's Permissions & Resources tab."""
    page.goto(f"{base_url}/#/workspaces")
    # The project-root workspace is auto-registered on backend boot, so the
    # card list may contain more than our workspace: filter by ws id.
    card = page.locator(
        "article.ws-card",
        has=page.locator(".ws-card-desc", has_text=ws_id),
    )
    card.first.wait_for(state="visible", timeout=15000)
    card.first.click()
    page.get_by_role("tab", name="Permissions & Resources").click()


def _ceiling_switch(page):
    """Return the Filesystem ceiling switch once the tab has rendered it."""
    switch = page.get_by_test_id(f"perm-ceiling-{RESOURCE}")
    switch.wait_for(state="visible", timeout=15000)
    return switch


def _ceiling_state(switch):
    """Read the switch's ``aria-checked`` as a real bool."""
    raw = switch.get_attribute("aria-checked")
    assert raw in ("true", "false"), f"unexpected aria-checked: {raw!r}"
    return raw == "true"


def _expected_attr(flag):
    """Playwright's string form of a boolean ``aria-checked`` value."""
    return "true" if flag else "false"


def _saved_permissions(backend_url, ws_id, headers):
    """GET the workspace's saved permissions map over REST."""
    resp = httpx.get(
        f"{backend_url}/api/workspace/{ws_id}/permissions",
        headers=headers,
        timeout=10,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_permission_persistence_across_restart(
    page, e2e_frontend, e2e_backend, e2e_auth_headers, workspace, restart_backend
):
    base_url = e2e_frontend["base_url"]
    backend_url = e2e_backend["base_url"]
    ws_id = workspace["ws_id"]

    _open_permissions_tab(page, base_url, ws_id)

    switch = _ceiling_switch(page)
    # The ceiling control is a switch button (not a select): assert the ARIA
    # contract before touching it, so a silent surface regression fails here.
    assert switch.get_attribute("role") == "switch"
    initial = _ceiling_state(switch)

    # Flip the binary ceiling: the applied value is the opposite of the one
    # the currently saved config produced, so the apply is a real change.
    want = not initial
    switch.click()
    expect(switch).to_have_attribute(
        "aria-checked", _expected_attr(want), timeout=15000
    )

    apply_btn = page.get_by_role("button", name="Apply Permissions")
    expect(apply_btn).to_be_enabled(timeout=15000)
    apply_btn.click()
    # The success banner is rendered both in the page header and in the
    # permissions tab's apply row (shared page-level applySuccess state);
    # scope to the tab's row to keep the locator unambiguous.
    banner = page.locator(".wdp-perm-apply-row .wdp-apply-success")
    expect(banner).to_be_visible(timeout=15000)
    expect(banner).to_contain_text("Permissions updated")

    # The saved map must hold a REAL JSON boolean under the resource name:
    # the ceiling write is no longer a string level.
    saved = _saved_permissions(backend_url, ws_id, e2e_auth_headers)
    assert saved["permissions"][RESOURCE] is want

    # Restart the backend process on the same port; the vault on disk must
    # retain the ceiling we just applied.
    restart_backend()

    # Fresh navigation simulates the user reloading the page.
    _open_permissions_tab(page, base_url, ws_id)
    persisted_switch = _ceiling_switch(page)
    expect(persisted_switch).to_have_attribute(
        "aria-checked", _expected_attr(want), timeout=15000
    )
    assert _ceiling_state(persisted_switch) is want

    after_restart = _saved_permissions(backend_url, ws_id, e2e_auth_headers)
    assert after_restart["permissions"][RESOURCE] is want
