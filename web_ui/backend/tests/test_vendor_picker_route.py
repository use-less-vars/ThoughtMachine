"""Route guard for ``GET /api/workspace/{ws_id}/vendors``.

The picker's backend surface is one read-only route.  What matters for it:

* it answers 200 for an arbitrary workspace id -- it is a list of *vendors*,
  not of workspace state, so it must not require an existing workspace;
* it echoes the workspace id it was asked about, so a UI cannot mix two
  workspaces up;
* ``count`` agrees with the list it describes, and the list is the merged
  directory + catalogue list (hundreds of rows), not one source only;
* each row carries the keys the picker renders, and a known row still says
  what the sources say (azure is a template needing ``AZURE_RESOURCE_NAME``).

Every test carries ``@pytest.mark.trust_harness``: ``TestClient`` arrives from
the peer name ``testclient``, which the auth boundary honours only while the
suite's harness-trust flag is on for that test.  No network either way -- the
route reads the committed sources only.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from llm_providers.vendor_picker import vendors
from web_ui.backend.server import app

pytestmark = pytest.mark.trust_harness

WORKSPACE_ID = "ws-1"
VENDORS_URL = f"/api/workspace/{WORKSPACE_ID}/vendors"

client = TestClient(app)

#: Keys every row must carry for the picker to render it.
ROW_KEYS = {
    "id",
    "label",
    "endpoint",
    "placeholders",
    "endpoint_class",
    "protocol",
    "docs_url",
    "key_env_vars",
    "evidence",
    "source",
    "blocked_reason",
}


def _payload() -> dict:
    response = client.get(VENDORS_URL)
    assert response.status_code == 200, response.text
    return response.json()


def test_the_route_lists_every_merged_vendor() -> None:
    payload = _payload()

    assert payload["workspace_id"] == WORKSPACE_ID
    assert payload["count"] == len(payload["vendors"])
    assert payload["count"] == len(vendors())
    assert payload["count"] > 300


def test_every_row_carries_the_picker_keys() -> None:
    for row in _payload()["vendors"]:
        assert set(row) == ROW_KEYS, row["id"]
        assert isinstance(row["id"], str) and row["id"]
        assert isinstance(row["label"], str) and row["label"]
        assert isinstance(row["endpoint_class"], str)
        assert isinstance(row["source"], str)


def test_the_route_does_not_need_an_existing_workspace() -> None:
    response = client.get("/api/workspace/never-created-by-this-test/vendors")

    assert response.status_code == 200, response.text
    assert response.json()["workspace_id"] == "never-created-by-this-test"


def test_a_known_row_still_says_what_the_sources_say() -> None:
    by_id = {row["id"]: row for row in _payload()["vendors"]}

    azure = by_id["azure"]
    assert azure["endpoint_class"] == "template"
    assert azure["placeholders"] == ["AZURE_RESOURCE_NAME"]
    assert azure["source"] == "directory"
    # The directory established what the Azure endpoint speaks; a catalogue row
    # could never say this, which is why the directory wins on an overlap.
    assert azure["protocol"] == "openai_compatible"
