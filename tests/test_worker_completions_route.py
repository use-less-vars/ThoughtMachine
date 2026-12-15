"""``GET /api/workspace/{ws_id}/workers/completions`` — the browser cursor read.

Covers the read-only completion-cursor endpoint that mirrors the agent's own
``drain_completion_notices()`` -> ``completions_since(seq, session_id=...)``
path:

* records come back verbatim and in the registry's order, alongside the
  ``seq`` watermark a client stores as its next cursor and the ``dropped``
  count that makes a gap in the sequence numbers attributable;
* the ``?session_id=`` scope is passed through to
  ``completions_since(..., session_id=...)`` as a keyword and echoed back, and
  is NEVER invented/defaulted to the caller's own session (omitted means
  process-wide, echoed as null);
* a registry that is unavailable or raises yields null numbers and null
  records with HTTP 200 — never 0/[] (which would read as "nothing pending");
* a negative ``since`` is refused with 400 instead of silently clamped;
* the literal ``completions`` path segment is not shadowed by the dynamic
  ``/{ws_id}/workers/{name}`` routes.

The registry is stubbed through ``workspace_routes._resolve_job_registry`` —
the same seam ``?include_completions=true`` uses — except where a test asserts
against the registry's own API, which it then drives through the normal
``complete()`` path.
"""

import asyncio

import pytest
from fastapi import FastAPI, HTTPException
from starlette.testclient import TestClient

from web_ui.backend import workspace_routes

WS = "ws-test"

app = FastAPI()
app.include_router(workspace_routes.router)


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


# ── helpers ──────────────────────────────────────────────────────────────────


def _patch_registry(monkeypatch, registry):
    monkeypatch.setattr(workspace_routes, "_resolve_job_registry", lambda: registry)


def _record(seq, job_id, worker_name="w1", instance_id=1, session_id="s1",
            status="completed", completed_at="2026-12-13T10:00:00+00:00"):
    """One completion record shaped exactly like the registry's own."""
    return {
        "seq": seq,
        "job_id": job_id,
        "worker_name": worker_name,
        "instance_id": instance_id,
        "session_id": session_id,
        "status": status,
        "completed_at": completed_at,
    }


class _StubRegistry:
    """Minimal registry that records how it was called.

    ``completions_since`` takes ``session_id`` KEYWORD-ONLY, exactly like
    ``WorkerJobRegistry.completions_since(self, seq, *, session_id=None)``, so a
    positional call would raise instead of silently passing.
    """

    def __init__(self, records=(), seq=0, dropped=0):
        self._records = list(records)
        self._seq = seq
        self._dropped = dropped
        self.calls = []

    def completions_since(self, seq, *, session_id=None):
        self.calls.append((seq, session_id))
        return [dict(record) for record in self._records]

    def completion_seq(self):
        return self._seq

    def completions_dropped(self):
        return self._dropped


class _BrokenRegistry:
    """A registry that cannot answer the read but could report the watermark."""

    def completions_since(self, seq, *, session_id=None):
        raise RuntimeError("registry unavailable")

    def completion_seq(self):
        return 9

    def completions_dropped(self):
        return 3


# ── (a) records, count and watermark ─────────────────────────────────────────


def test_records_come_back_verbatim_with_count_and_watermark(monkeypatch):
    """``since=0`` returns the retained log as-is, plus the registry watermark."""
    first = _record(1, "job-a")
    second = _record(2, "job-b", worker_name="w2", instance_id=2, session_id="s2")
    registry = _StubRegistry([first, second], seq=2, dropped=0)
    _patch_registry(monkeypatch, registry)

    payload = asyncio.run(workspace_routes.get_worker_completions(WS))

    assert registry.calls == [(0, None)]
    assert payload == {
        "seq": 2,
        "dropped": 0,
        "session_id": None,
        "count": 2,
        "completions": [first, second],
    }
    assert payload["completions"] == [first, second], "records are not rewritten"


def test_dropped_rides_along_so_a_seq_gap_is_attributable(monkeypatch):
    _patch_registry(monkeypatch, _StubRegistry([_record(7, "job-g")], seq=7, dropped=6))

    payload = asyncio.run(workspace_routes.get_worker_completions(WS, since=5))

    assert payload["seq"] == 7
    assert payload["dropped"] == 6
    assert [record["seq"] for record in payload["completions"]] == [7]


def test_a_field_the_record_lacks_is_omitted_not_nulled(monkeypatch):
    """An absent key means "the registry did not say"; a None would be a claim."""
    thin = _record(3, "job-c")
    del thin["completed_at"]
    _patch_registry(monkeypatch, _StubRegistry([thin], seq=3))

    payload = asyncio.run(workspace_routes.get_worker_completions(WS))

    assert payload["completions"] == [thin]
    assert "completed_at" not in payload["completions"][0]


# ── (b) session scope passed through and echoed ──────────────────────────────


def test_session_scope_is_passed_as_a_keyword_and_echoed(monkeypatch):
    registry = _StubRegistry([_record(1, "job-a")], seq=1)
    _patch_registry(monkeypatch, registry)

    payload = asyncio.run(
        workspace_routes.get_worker_completions(WS, since=0, session_id="s1")
    )

    assert registry.calls == [(0, "s1")]
    assert payload["session_id"] == "s1"


# ── (c) omitted scope means process-wide, echoed as null ─────────────────────


def test_omitted_session_means_all_sessions_and_echoes_null(monkeypatch):
    registry = _StubRegistry(records=[], seq=4)
    _patch_registry(monkeypatch, registry)

    payload = asyncio.run(workspace_routes.get_worker_completions(WS, since=4))

    assert registry.calls == [(4, None)], "no session filter may be invented"
    assert payload["session_id"] is None
    assert payload["count"] == 0
    assert payload["completions"] == [], "an answering registry may say empty"


def test_http_without_session_param_serves_the_whole_process(monkeypatch, client):
    registry = _StubRegistry(records=[], seq=0)
    _patch_registry(monkeypatch, registry)

    response = client.get(f"/api/workspace/{WS}/workers/completions")

    assert response.status_code == 200
    assert registry.calls == [(0, None)]
    assert response.json()["session_id"] is None


# ── (d) a registry that cannot answer is null, not 0/[] ──────────────────────


def test_raising_registry_nulls_everything(monkeypatch):
    _patch_registry(monkeypatch, _BrokenRegistry())

    payload = asyncio.run(workspace_routes.get_worker_completions(WS, session_id="s1"))

    assert payload == {
        "seq": None,
        "dropped": None,
        "session_id": "s1",
        "count": None,
        "completions": None,
    }


def test_unavailable_registry_nulls_everything(monkeypatch):
    _patch_registry(monkeypatch, None)

    payload = asyncio.run(workspace_routes.get_worker_completions(WS))

    assert payload == {
        "seq": None,
        "dropped": None,
        "session_id": None,
        "count": None,
        "completions": None,
    }


def test_a_broken_registry_is_200_not_500(monkeypatch, client):
    """A dashboard poll must not turn a broken registry into a server error."""
    _patch_registry(monkeypatch, _BrokenRegistry())

    response = client.get(f"/api/workspace/{WS}/workers/completions")

    assert response.status_code == 200
    body = response.json()
    assert body["seq"] is None
    assert body["dropped"] is None
    assert body["count"] is None
    assert body["completions"] is None


# ── (e) negative cursor is refused, not clamped ──────────────────────────────


def test_negative_since_is_refused_before_the_registry_is_read(monkeypatch):
    registry = _StubRegistry([_record(1, "job-a")], seq=1)
    _patch_registry(monkeypatch, registry)

    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(workspace_routes.get_worker_completions(WS, since=-1))

    assert excinfo.value.status_code == 400
    assert "since" in excinfo.value.detail
    assert registry.calls == [], "a refused cursor never reaches the registry"


def test_negative_since_over_http_is_400(monkeypatch, client):
    registry = _StubRegistry([_record(1, "job-a")], seq=1)
    _patch_registry(monkeypatch, registry)

    response = client.get(
        f"/api/workspace/{WS}/workers/completions", params={"since": -5}
    )

    assert response.status_code == 400
    assert "since" in response.json()["detail"]
    assert registry.calls == []


# ── (f) the literal path segment wins over /{name} ───────────────────────────


def test_literal_completions_path_is_not_shadowed(monkeypatch, client):
    registry = _StubRegistry([_record(1, "job-a")], seq=1)
    _patch_registry(monkeypatch, registry)

    response = client.get(f"/api/workspace/{WS}/workers/completions")

    assert response.status_code == 200, response.text
    assert set(response.json()) == {
        "seq", "dropped", "session_id", "count", "completions",
    }
    assert registry.calls == [(0, None)], "the handler ran, not a worker lookup"

    # And the registration ORDER is what makes that robust, not luck.
    paths = [getattr(route, "path", "") for route in workspace_routes.router.routes]
    literal = paths.index("/api/workspace/{ws_id}/workers/completions")
    dynamic = [
        index for index, path in enumerate(paths)
        if path.startswith("/api/workspace/{ws_id}/workers/{name}")
    ]
    assert dynamic, "expected the dynamic worker-name routes to exist"
    assert literal < min(dynamic)


# ── purity and cursor semantics, against the registry's own API ─────────────


def test_repeating_the_same_cursor_returns_the_same_records(monkeypatch):
    """Read-only: no cursor is stored, nothing is marked as read."""
    from tools.workspace.job_registry import WorkerJobRegistry

    registry = WorkerJobRegistry()
    registry.complete("job-1", {"answer": 1}, worker_name="w1", session_id="s1")
    registry.complete("job-2", {"answer": 2}, worker_name="w2", session_id="s2")
    _patch_registry(monkeypatch, registry)

    first = asyncio.run(workspace_routes.get_worker_completions(WS))
    second = asyncio.run(workspace_routes.get_worker_completions(WS))

    assert first == second, "the same cursor must answer the same thing"
    assert [record["job_id"] for record in first["completions"]] == ["job-1", "job-2"]
    assert set(first["completions"][0]) == {
        "seq", "job_id", "worker_name", "instance_id", "session_id", "status",
        "completed_at",
    }
    # Nothing was consumed by the read.
    assert registry.completions_unread() == 2
    assert registry.completion_seq() == 2


def test_the_watermark_is_a_usable_next_cursor(monkeypatch):
    """Paging on the returned ``seq`` yields only what was not seen yet."""
    from tools.workspace.job_registry import WorkerJobRegistry

    registry = WorkerJobRegistry()
    registry.complete("job-1", {"answer": 1}, worker_name="w1", session_id="s1")
    _patch_registry(monkeypatch, registry)

    page = asyncio.run(workspace_routes.get_worker_completions(WS))
    assert page["count"] == 1

    registry.complete("job-2", {"answer": 2}, worker_name="w1", session_id="s1")
    nxt = asyncio.run(
        workspace_routes.get_worker_completions(WS, since=page["seq"])
    )

    assert [record["job_id"] for record in nxt["completions"]] == ["job-2"]
    assert nxt["count"] == 1
    assert nxt["seq"] > page["seq"]
