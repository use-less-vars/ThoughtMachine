"""Regression tests: a STALE frontend dist must not serve a silent blank page.

Under ``--serve-frontend``, ``GET /`` used to return ``dist/index.html``
verbatim whenever that file existed.  If it referenced a content-hashed asset
that a later build had already deleted, the browser loaded the empty shell,
failed to fetch the entry bundle, and rendered a BLANK page with nothing in the
UI to explain it.  ``root()`` now refuses such a dist with the build-error page
(503) and marks a good ``index.html`` ``Cache-Control: no-cache`` so a cached
shell cannot resurrect a dead asset name either.

Hermetic: the module is imported once with a temporary ``HOME`` (the same
harness ``tests/test_health_endpoint_robustness.py`` uses), then
``_FRONTEND_DIST`` / ``_SERVE_FRONTEND`` are monkeypatched per test.  Those are
module-level globals with no injection seam -- selecting the served directory
is only possible by rewriting module state, which is a design smell of
``root()`` rather than of these tests.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from tests.integration.harness import purged_sys_modules

#: The exact string the pre-existing (no-dist) 503 path served.  Pinned so the
#: additive stale-build paragraph can never alter the original page.
PRE_EXISTING_BUILD_ERROR_HTML = (
    "<html><body><h1>Frontend not built</h1>"
    "<p>Run <code>cd web_ui/frontend && npm run build</code> first, "
    "or use <code>--serve-frontend</code> to auto-build.</p></body></html>"
)

#: A realistic ``vite build`` index.html: hashed entry chunk, a modulepreload
#: chunk, a stylesheet and the ``public/`` favicon.
VITE_INDEX_HTML = """<!doctype html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <link rel="icon" type="image/svg+xml" href="/vite.svg" />
    <link rel="stylesheet" crossorigin href="/assets/index-D1E2F3.css">
    <link rel="modulepreload" crossorigin href="/assets/vendor-AAA.js">
    <title>ThoughtMachine</title>
  </head>
  <body>
    <div id="root"></div>
    <script type="module" crossorigin src="/assets/index-ABC.js"></script>
  </body>
</html>
"""

#: Every file the fixture index.html above references.
_DIST_FILES = (
    "assets/index-ABC.js",
    "assets/vendor-AAA.js",
    "assets/index-D1E2F3.css",
    "vite.svg",
)


@pytest.fixture(scope="module")
def server_module():
    """Fresh import of web_ui.backend.server (temp HOME + prefix purge)."""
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


@pytest.fixture()
def served_dist(server_module, monkeypatch, tmp_path):
    """A ``--serve-frontend`` server whose dist is ``tmp_path/"dist"``."""
    dist = tmp_path / "dist"
    monkeypatch.setattr(server_module, "_FRONTEND_DIST", dist)
    monkeypatch.setattr(server_module, "_SERVE_FRONTEND", True)
    return dist


def _write_dist(dist: Path, html: str = VITE_INDEX_HTML) -> Path:
    """Materialise a complete, self-consistent dist (index.html + all assets)."""
    (dist / "assets").mkdir(parents=True, exist_ok=True)
    (dist / "index.html").write_text(html, encoding="utf-8")
    for rel in _DIST_FILES:
        (dist / rel).write_text("/* built */", encoding="utf-8")
    return dist


# ── case (a) a complete dist still serves normally ───────────────────────────


def test_fresh_dist_is_served_verbatim_and_is_not_cacheable(client, served_dist):
    _write_dist(served_dist)

    response = client.get("/")

    assert response.status_code == 200
    assert response.text == VITE_INDEX_HTML
    # A cached index.html points at asset names the next build deletes, so the
    # shell must be revalidated on every load.
    assert response.headers["cache-control"] == "no-cache"


# ── case (b) a stale dist is refused instead of served ───────────────────────


def test_stale_dist_returns_build_error_page_not_the_dead_shell(client, served_dist):
    _write_dist(served_dist)
    # A later build replaced the hashed chunk; the old name is gone.
    (served_dist / "assets" / "vendor-AAA.js").unlink()

    response = client.get("/")

    assert response.status_code == 503
    assert "Frontend build is stale" in response.text
    assert "/assets/vendor-AAA.js" in response.text
    assert "1 file" in response.text
    # The blank-page cause itself (an index.html whose bundle 404s) is never
    # handed to the browser.
    assert '<div id="root"></div>' not in response.text
    assert 'src="/assets/index-ABC.js"' not in response.text


def test_stale_dist_reports_every_missing_asset_sorted(client, served_dist):
    _write_dist(served_dist)
    (served_dist / "assets" / "vendor-AAA.js").unlink()
    (served_dist / "assets" / "index-D1E2F3.css").unlink()

    response = client.get("/")

    assert response.status_code == 503
    assert "2 files" in response.text
    # Sorted, de-duplicated and complete: no silent "first one only".
    assert (
        "(/assets/index-D1E2F3.css, /assets/vendor-AAA.js)" in response.text
    )


# ── case (c) the pre-existing no-dist page is unchanged ─────────────────────


def test_missing_dist_keeps_the_pre_existing_error_page_byte_for_byte(
    client, served_dist
):
    assert not served_dist.exists()

    response = client.get("/")

    assert response.status_code == 503
    assert response.text == PRE_EXISTING_BUILD_ERROR_HTML


# ── case (d) the detector fails OPEN ────────────────────────────────────────


def test_missing_index_html_is_not_a_stale_build(server_module, tmp_path):
    assert server_module._dist_missing_assets(tmp_path / "nowhere") == []


def test_unparseable_index_html_is_not_a_stale_build(server_module, tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_bytes(b"\xff\xfe not utf-8 \x00")

    assert server_module._dist_missing_assets(dist) == []


def test_non_local_template_and_escaping_refs_are_ignored(server_module, tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text(
        '<script src="https://cdn.example/x.js"></script>'
        '<script src="//cdn.example/y.js"></script>'
        '<img src="data:image/png;base64,AA">'
        '<a href="mailto:someone@example.com"></a>'
        '<a href="#top"></a>'
        '<a href="{{BASE_URL}}app.js"></a>'
        '<script src="../../../etc/passwd"></script>'
        '<a href="/"></a>'
        '<script src="?tab=2"></script>',
        encoding="utf-8",
    )

    assert server_module._dist_missing_assets(dist) == []


def test_query_and_fragment_are_stripped_before_the_existence_check(
    server_module, tmp_path
):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(
        '<script src="/assets/index-ABC.js?v=1#frag"></script>', encoding="utf-8"
    )

    assert server_module._dist_missing_assets(dist) == ["/assets/index-ABC.js"]

    (dist / "assets" / "index-ABC.js").write_text("/* built */", encoding="utf-8")
    assert server_module._dist_missing_assets(dist) == []
