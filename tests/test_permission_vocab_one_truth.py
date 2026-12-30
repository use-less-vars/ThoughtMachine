"""One-truth receipt: the client must not own a second permission vocabulary.

Ranked defect #2 of ``.thoughtmachine/working_docs/one-truth-survey-2026-12-30.md``:
the server owns the permission fact (``security/resource_catalog.py``
``GRANT_LEVEL_RANKS`` / ``ENTRY_VOCAB`` / ``ENTRY_POLICIES``, served by
``GET /api/permission-vocab``), but the client carried a SECOND computation of
it -- a hand-copied ``PERMISSION_RANK_ORDER`` table in
``web_ui/frontend/src/data/permissionVocab.js`` that was missing the server's
``allow: 4.0``.

Guards (the shape #929 used):
  1. the server payload must CARRY the rank fact, as a SIBLING of the
     resource map (``{"resources": {...}, "ranks": {...}}``) so a non-resource
     key never enters the resource-keyed map a session PUT is built from;
  2. an AST sweep must find NO converted client module that computes it;
  3. the sweep states its own size (``scanned > 0``) so a silent zero is
     impossible.

SCOPE OF THE SWEEP IS DECLARED, NOT IMPLIED: the converted modules are
``web_ui/frontend/src/data`` + ``web_ui/frontend/src/store`` (the one
normalisation point and the store that consumes it).  The client-side
FALLBACK ORDER/ENTRY lists in ``components/ConfigPanel.jsx``
(``PERMISSION_ENTRY_RESOURCES``, ``LEGACY_SESSION_PERMISSION_KEYS``),
``components/SessionWorkspaceTab.jsx`` and
``components/chat/PermissionsNotice.jsx`` are NOT converted by this slice and
are therefore NOT in the sweep -- a guard must not be red on a site the fix
did not touch.  They are named as Residuals in the PR body.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONVERTED_SRC_DIRS = (
    ROOT / "web_ui" / "frontend" / "src" / "data",
    ROOT / "web_ui" / "frontend" / "src" / "store",
)


def _converted_client_sources():
    """Non-test client modules of the converted directories."""
    out = []
    for base in CONVERTED_SRC_DIRS:
        for path in sorted(base.rglob("*")):
            if path.suffix not in (".js", ".jsx"):
                continue
            if "__tests__" in path.parts or path.name.endswith(".test.js") or path.name.endswith(".test.jsx"):
                continue
            out.append((path, path.read_text(encoding="utf-8", errors="replace")))
    return out


def test_sweep_scanned_something():
    """A sweep that found no files would 'pass' for the wrong reason."""
    sources = _converted_client_sources()
    assert len(sources) > 0, f"no converted client modules found under {CONVERTED_SRC_DIRS}"


def test_no_client_module_declares_a_rank_table():
    """Only the server computes permission ranks; no converted client literal."""
    sources = _converted_client_sources()
    offenders = [
        str(path.relative_to(ROOT))
        for path, text in sources
        if re.search(r"PERMISSION_RANK_ORDER\s*=\s*\{", text)
    ]
    assert offenders == [], (
        "client modules declaring a permission rank table (the server's "
        f"GRANT_LEVEL_RANKS is the ONE computation): {offenders}"
    )


def test_served_vocab_payload_carries_the_rank_fact():
    """GET /api/permission-vocab must CARRY ranks as a SIBLING of resources."""
    from security.resource_catalog import GRANT_LEVEL_RANKS

    from web_ui.backend.server import permission_vocab_endpoint

    payload = permission_vocab_endpoint()
    assert isinstance(payload, dict) and payload, "endpoint must serve a mapping"
    assert "ranks" in payload, (
        "the served vocabulary carries entries + policies but NOT the rank "
        "order, so every client has to keep a hand-copied mirror"
    )
    assert payload["ranks"] == dict(GRANT_LEVEL_RANKS), (
        "the served ranks must BE the owner's table, not a second copy"
    )
    assert isinstance(payload.get("resources"), dict) and payload["resources"], (
        "the resource map must be served under 'resources' (nested), not flat, "
        "so 'ranks' can never be iterated as a resource by a client"
    )
    assert "ranks" not in payload["resources"], (
        "'ranks' must NOT be a key INSIDE the resource-keyed map: every client "
        "iterates those keys as resources and a session PUT is a full replace"
    )
    assert len(payload["ranks"]) > 0, "the served rank table must be non-empty"
