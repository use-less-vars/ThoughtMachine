"""Tests for GET /api/permission-vocab — the served entry-policy vocabulary.

The endpoint publishes the entry-policy vocabulary the frontend renders from
the ONE owner, ``security.resource_catalog`` -- so the panel never keeps a
divergent hand-written copy of it.  The body is a JSON object KEYED BY
RESOURCE NAME, each value carrying that resource's ``entries`` (display
order, each with ``label`` / ``ask_meaningful`` / ``display_only``), its
``policies``, a resource-level ``display_only`` and the resource-level
``label`` (the catalog row's ``display_name``).

Every expectation below is a LITERAL (an independent expectation, NOT derived
from the production constant); the last test closes the loop in the other
direction by pinning the SERVED vocabulary against the owner, so a
hand-copied vocabulary cannot pass either way.

Hermetic: the endpoint reads the repo-relative resource catalog JSON
(``agent/config/resource_catalog.json``) for key order and the permission
vocabulary from ``security.resource_catalog``; no vault or runtime state is
touched, so the fresh server module (temp HOME + prefix purge) is the only
hermetic machinery needed.

``TestClient`` arrives through the in-process ASGI allowance the root
``conftest.py`` grants to ``@pytest.mark.trust_harness`` tests.
"""

import pytest
from starlette.testclient import TestClient

# LITERAL key order: the resource catalog order (``/api/resource-catalog``
# serves the same order) -- display-only rows included, ``ee_solver`` last.
_EXPECTED_KEY_ORDER = [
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
]

# LITERAL policy token set (the closed set of legal per-entry policies).
_EXPECTED_POLICIES = ["deny", "ask", "allow"]

# LITERAL entry vocabulary per resource, in DISPLAY order.  ``tty`` and
# ``jtag`` declare NO grain at all -- they are display-only catalog rows.
_EXPECTED_ENTRIES = {
    "git": ["read", "commit_on_feature_branches", "commit_all_branches", "push"],
    "filesystem": ["read", "write"],
    "container": ["use"],
    "host_bash": ["use"],
    "network": ["use"],
    "mcp": ["connect", "call"],
    "ci": ["read"],
    "credential": ["use"],
    "visual": ["view"],
    "ee_solver": ["use"],
    "tty": [],
    "jtag": [],
}
_EXPECTED_DISPLAY_ONLY = ["tty", "jtag"]

# LITERAL ``ask_meaningful`` false set: the entries whose execution path is
# MEASURED unable to prompt (``ask`` stays storable on them, it just cannot
# raise a prompt).  Every OTHER entry is ask_meaningful.
_ASK_NOT_MEANINGFUL = ["container", "host_bash", "ee_solver"]

# LITERAL full git block (the 4-entry resource), pinned field by field.
_GIT_BLOCK = {
    "entries": [
        {
            "name": "read",
            "label": "read the repository (status, diff, log)",
            "ask_meaningful": True,
            "display_only": False,
        },
        {
            "name": "commit_on_feature_branches",
            "label": "commit on a feature branch",
            "ask_meaningful": True,
            "display_only": False,
        },
        {
            "name": "commit_all_branches",
            "label": "commit on any branch, protected ones included",
            "ask_meaningful": True,
            "display_only": False,
        },
        {
            "name": "push",
            "label": "push to a remote",
            "ask_meaningful": True,
            "display_only": False,
        },
    ],
    "policies": ["deny", "ask", "allow"],
    "display_only": False,
    "label": "Git",
}

# LITERAL display-only block: no toggles, no policy, and the resource-level
# flag a reader sees either way.
_TTY_BLOCK = {
    "entries": [],
    "policies": [],
    "display_only": True,
    "label": "TTY",
}
_JTAG_BLOCK = {
    "entries": [],
    "policies": [],
    "display_only": True,
    "label": "JTAG",
}

_RESOURCE_KEYS = {"entries", "policies", "display_only", "label"}
_ENTRY_KEYS = {"name", "label", "ask_meaningful", "display_only"}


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


def _vocab(client):
    """The RESOURCE map of the served body.

    The body is ``{"resources": {...}, "ranks": {...}}``: the rank fact is a
    SIBLING of the resource-keyed map, never a key inside it (every consumer
    iterates those keys as resources and a session PUT is a full replace).
    All the assertions below are about the resource map, so unwrap it here.
    """
    resp = client.get("/api/permission-vocab")
    assert resp.status_code == 200
    body = resp.json()
    assert isinstance(body, dict)
    assert isinstance(body.get("resources"), dict), body
    return body["resources"]


@pytest.mark.trust_harness
def test_body_is_an_object_keyed_by_resource_name_in_catalog_order(client):
    """The body IS the resource->vocabulary mapping, in catalog key order."""
    body = _vocab(client)

    assert list(body.keys()) == _EXPECTED_KEY_ORDER


@pytest.mark.trust_harness
def test_every_resource_block_carries_exact_keys(client):
    """No resource block carries a field beyond the ruled three."""
    body = _vocab(client)

    for name, block in body.items():
        assert set(block.keys()) == _RESOURCE_KEYS, name


@pytest.mark.trust_harness
def test_policies_are_the_closed_deny_ask_allow_set(client):
    """Every real grain carries the closed three-token policy set."""
    body = _vocab(client)

    for name in _EXPECTED_KEY_ORDER:
        if name in _EXPECTED_DISPLAY_ONLY:
            continue
        assert body[name]["policies"] == _EXPECTED_POLICIES, name


@pytest.mark.trust_harness
def test_git_block_is_the_literal_four_entry_block(client):
    """The git block is pinned verbatim: entries, labels, hints, policies."""
    body = _vocab(client)

    assert body["git"] == _GIT_BLOCK


@pytest.mark.trust_harness
def test_every_entry_carries_exact_keys(client):
    """No entry carries a field beyond the ruled four."""
    body = _vocab(client)

    for name, block in body.items():
        for entry in block["entries"]:
            assert set(entry.keys()) == _ENTRY_KEYS, (name, entry)


@pytest.mark.trust_harness
def test_entry_names_per_resource_are_the_declared_vocabulary(client):
    """Each resource serves exactly its declared entries, in display order."""
    body = _vocab(client)

    served = {
        name: [e["name"] for e in block["entries"]] for name, block in body.items()
    }
    assert served == _EXPECTED_ENTRIES


@pytest.mark.trust_harness
def test_every_entry_carries_a_non_empty_label(client):
    """No entry is served without its human label."""
    body = _vocab(client)

    for name, block in body.items():
        for entry in block["entries"]:
            assert isinstance(entry["label"], str), (name, entry["name"])
            assert entry["label"].strip(), (name, entry["name"])
            assert isinstance(entry["ask_meaningful"], bool), (name, entry["name"])


@pytest.mark.trust_harness
def test_ask_meaningful_is_false_only_where_no_prompt_can_be_shown(client):
    """``ask_meaningful`` is false exactly on the three prompt-incapable
    resources, and true on every other entry."""
    body = _vocab(client)

    for name, block in body.items():
        for entry in block["entries"]:
            expected = name not in _ASK_NOT_MEANINGFUL
            assert entry["ask_meaningful"] is expected, (name, entry["name"])


@pytest.mark.trust_harness
def test_every_real_entry_carries_entry_display_only_false(client):
    """A real grain's entries are toggleable: ``display_only`` false on each."""
    body = _vocab(client)

    for name, block in body.items():
        for entry in block["entries"]:
            assert entry["display_only"] is False, (name, entry["name"])


@pytest.mark.trust_harness
def test_tty_is_the_literal_display_only_block(client):
    """``tty`` has no toggles, no policy, and says display_only either way."""
    body = _vocab(client)

    assert body["tty"] == _TTY_BLOCK


@pytest.mark.trust_harness
def test_jtag_is_the_literal_display_only_block(client):
    """``jtag`` is the second display-only catalog row."""
    body = _vocab(client)

    assert body["jtag"] == _JTAG_BLOCK


@pytest.mark.trust_harness
def test_every_resource_block_carries_its_catalog_label(client):
    """The resource-level ``label`` IS the catalog row's ``display_name``, read
    from the same owner -- never Title-Cased out of the resource name (``TTY``
    and ``JTAG`` prove it: Title-Case luck would serve ``Tty`` / ``Jtag``)."""
    import json
    from pathlib import Path

    catalog_path = (
        Path(__file__).resolve().parents[1]
        / "agent"
        / "config"
        / "resource_catalog.json"
    )
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    expected = {row["name"]: row["display_name"] for row in catalog}
    body = _vocab(client)

    assert list(body.keys()) == list(expected.keys())
    for name, block in body.items():
        assert block["label"] == expected[name], name
        assert isinstance(block["label"], str) and block["label"].strip(), name


@pytest.mark.trust_harness
def test_display_only_is_exactly_the_resources_with_no_entries(client):
    """The resource-level flag agrees with the entry list on every resource."""
    body = _vocab(client)

    assert [n for n, b in body.items() if b["display_only"]] == _EXPECTED_DISPLAY_ONLY
    for name, block in body.items():
        assert block["display_only"] is (not block["entries"]), name
        assert (block["policies"] == []) is block["display_only"], name


@pytest.mark.trust_harness
def test_served_vocabulary_equals_the_single_owner(client):
    """Closure against the owner: the SERVED entries, labels, ask hints and
    policy tokens are exactly ``security.resource_catalog``'s, so the payload
    cannot be a hand-typed second copy."""
    from security.resource_catalog import ENTRY_POLICIES, ENTRY_VOCAB

    body = _vocab(client)

    for name, entries in ENTRY_VOCAB.items():
        block = body[name]
        assert block["policies"] == list(ENTRY_POLICIES), name
        served = {e["name"]: e for e in block["entries"]}
        assert list(served) == list(entries), name
        for entry, spec in entries.items():
            assert served[entry]["label"] == spec["label"], (name, entry)
            assert served[entry]["ask_meaningful"] is spec["ask_meaningful"], (
                name,
                entry,
            )
    # ... and the owner declares no grain the served vocabulary calls
    # display-only.
    assert {n for n, b in body.items() if not b["display_only"]} == set(ENTRY_VOCAB)
