"""Pause must address ONE session: the one the caller named, never a stranger's.

Why this file exists: an operator pressed Pause in one session and a worker
owned by a DIFFERENT session was paused.  ``POST .../workers/{name}/pause``
resolved the worker directory by iterating ``workers/`` and taking the first
match, then signalled with whatever session that directory happened to sit in --
and ``signal_pause(None, ...)`` matches EVERY session.  The route now takes
``session_id``, and resolution honours it exactly:

* ``session_id`` given -> only ``workers/<session_id>/<label>`` is considered;
  a session that does not hold the worker is a 404 naming the session and the
  label, never a fallback to another session.
* ``session_id`` absent -> the legacy single-directory layouts still resolve,
  but a name held by two or more session directories is refused with 409
  listing them instead of silently taking the first one.

Every test drives the ROUTE through ``TestClient``, and delivery is observed on
FAKE worker threads registered in the process registry: ``pause()`` on those
fakes IS the pause signal, so "the foreign session was not paused" is asserted
on the very surface the bug showed up on.  No real worker thread is started.

The bug was ORDER DEPENDENT (first match wins), so the tests that care force the
iteration order deterministically (:func:`_foreign_session_first`) rather than
trusting whatever the filesystem happens to hand back.
"""

from __future__ import annotations

import pathlib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from web_ui.backend import workspace_routes

WS = "ws-pause-scope"
WORKER = "w1"

#: Deliberately not 1: a fence that defaulted or dropped its epoch must fail
#: these assertions instead of passing by accident.
_GENERATION = 13

#: Two sessions that both hold a worker called ``WORKER``.  ``FOREIGN`` sorts
#: first alphabetically and is also the one handed to the iterator first, so
#: "the first directory wins" cannot accidentally pick the caller's session.
MINE = "sess-mine-0001"
FOREIGN = "sess-foreign-0002"


# ── fixtures / helpers ──────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _registry_teardown():
    """Drop registry entries this file seeds, so no fake leaks into later tests."""
    preexisting = set(workspace_routes._worker_registry.keys())
    yield
    with workspace_routes._registry_lock:
        added = [
            key
            for key in list(workspace_routes._worker_registry.keys())
            if key not in preexisting
        ]
        for key in added:
            workspace_routes._worker_registry.pop(key, None)


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """The real router, pointed at a tmp workspace (same harness as the
    instance-UI suite: ``_workspace_dir``/``ensure_workspace_dirs`` patched)."""
    monkeypatch.setattr(workspace_routes, "_workspace_dir", lambda ws_id: tmp_path)
    monkeypatch.setattr(workspace_routes, "ensure_workspace_dirs", lambda ws_id: None)
    app = FastAPI()
    app.include_router(workspace_routes.router)
    with TestClient(app) as test_client:
        yield test_client


class _FakeThread:
    """The only things the routes need from a worker: ``pause()``/``resume()``.

    Recording ``manual_only`` alongside the call keeps the operator-owned
    (REST) semantics pinned: a later query must not silently release it.
    ``resume()`` is recorded the same way: it is the in-memory fast path of
    ``POST .../resume``, so a call on the wrong thread IS the cross-session bug.
    """

    def __init__(self, verdict=True):
        self.verdict = verdict
        self.pause_calls = []
        self.resume_calls = []

    def pause(self, *, manual_only=False):
        self.pause_calls.append(manual_only)
        return self.verdict

    def resume(self):
        self.resume_calls.append(True)
        return self.verdict


def _seed_session_worker(tmp_path, session_id, name=WORKER, generation=_GENERATION):
    """A worker in the ``workers/<session_id>/<name>/`` layout."""
    worker_dir = tmp_path / "workers" / session_id / name
    worker_dir.mkdir(parents=True)
    (worker_dir / "generation").write_text(str(generation), encoding="utf-8")
    return worker_dir


def _seed_legacy_worker(tmp_path, name=WORKER, generation=_GENERATION):
    """A worker in the legacy ``workers/<name>/`` layout (no session layer)."""
    worker_dir = tmp_path / "workers" / name
    worker_dir.mkdir(parents=True)
    (worker_dir / "generation").write_text(str(generation), encoding="utf-8")
    return worker_dir


def _register(session_id, name=WORKER, instance_id=1, verdict=True):
    """Publish a fake live thread under ``(session_id, name, instance_id)``.

    That key shape is the registry's own (``tools/workspace/pause_delivery.py``
    filters on it), so this is what "a worker is alive in that session" means.
    """
    thread = _FakeThread(verdict)
    workspace_routes._worker_registry[(session_id, name, instance_id, WS)] = thread
    return thread


def _foreign_session_first(monkeypatch, tmp_path, first=FOREIGN):
    """Make ``workers/`` yield *first* ahead of the other session directories.

    The resolution bug was order dependent, so a test that left the order to the
    filesystem would be a coin flip.  Only the ``workers/`` listing is touched;
    every other ``Path.iterdir`` call delegates to the original.
    """
    original = pathlib.Path.iterdir
    workers_dir = tmp_path / "workers"

    def iterdir(self):
        entries = list(original(self))
        if str(self) == str(workers_dir):
            entries.sort(key=lambda entry: (entry.name != first, entry.name))
        return iter(entries)

    monkeypatch.setattr(pathlib.Path, "iterdir", iterdir)


def _pause(client, **params):
    return client.post(f"/api/workspace/{WS}/workers/{WORKER}/pause", params=params)


def _resume(client, **params):
    return client.post(f"/api/workspace/{WS}/workers/{WORKER}/resume", params=params)


def _two_sessions(tmp_path):
    """Both sessions hold ``WORKER``; the caller's session is ``MINE``."""
    mine_dir = _seed_session_worker(tmp_path, MINE)
    foreign_dir = _seed_session_worker(tmp_path, FOREIGN)
    mine = _register(MINE)
    foreign = _register(FOREIGN)
    return mine_dir, foreign_dir, mine, foreign


# ── (a) the caller's session is the one that gets the pause ─────────────────


def test_pause_signals_only_the_session_the_caller_named(client, tmp_path, monkeypatch):
    """Foreign session ordered FIRST: the caller's session must still be the
    only one paused, and the foreign worker must see no pause at all."""
    _, foreign_dir, mine, foreign = _two_sessions(tmp_path)
    _foreign_session_first(monkeypatch, tmp_path)

    response = _pause(client, session_id=MINE)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "acknowledged"
    # The receipt names the worker that was actually signalled -- and it is the
    # caller's live instance, not the foreign one.
    assert [entry["worker_name"] for entry in body["workers_paused"]] == [WORKER]
    assert mine.pause_calls == [True], "the caller's worker must be paused"
    assert foreign.pause_calls == [], "a foreign session's worker must not be paused"
    # Nothing was delivered over the command channel into the foreign dir
    # either (cross-process pause is the other way this can leak).
    assert not (foreign_dir / "command.json").exists()


# ── (b) no session named is REFUSED, not guessed ────────────────────────────


def test_pause_without_session_id_refuses_an_ambiguous_name(client, tmp_path, monkeypatch):
    """Two candidate sessions and no ``session_id``: 409 listing both, and NO
    worker paused -- silence is the only honest answer here."""
    _, _, mine, foreign = _two_sessions(tmp_path)
    _foreign_session_first(monkeypatch, tmp_path)

    response = _pause(client)

    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["status"] == "ambiguous_session"
    assert detail["candidate_sessions"] == sorted([MINE, FOREIGN])
    assert detail["name"] == WORKER
    # Neither the first-in-order directory nor any other was paused.
    assert mine.pause_calls == []
    assert foreign.pause_calls == []


# ── (c) the legacy layout keeps working (regression guard) ──────────────────


def test_legacy_single_directory_layout_still_pauses(client, tmp_path):
    """``workers/<name>/`` with no session layer resolves as it always did."""
    _seed_legacy_worker(tmp_path)
    thread = _register(None)

    response = _pause(client)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "acknowledged"
    assert [entry["worker_name"] for entry in body["workers_paused"]] == [WORKER]
    assert thread.pause_calls == [True]


# ── (d) a session that does not hold the worker is a 404, not a fallback ────


def test_unknown_session_is_404_and_pauses_nothing(client, tmp_path, monkeypatch):
    """A ``session_id`` that holds no such worker must NOT fall back to the
    session that does -- 404 naming session + label, and nothing paused."""
    mine_dir = _seed_session_worker(tmp_path, MINE)
    mine = _register(MINE)
    _foreign_session_first(monkeypatch, tmp_path)

    response = _pause(client, session_id="sess-ghost-9999")

    assert response.status_code == 404, response.text
    detail = response.json()["detail"]
    assert detail["status"] == "not_found"
    assert detail["session_id"] == "sess-ghost-9999"
    assert detail["instance_label"] == WORKER
    # No fallback signal, and no command written into the real session's dir.
    assert mine.pause_calls == []
    assert not (mine_dir / "command.json").exists()


# ── (e) Resume's in-memory fast path is session-scoped too ──────────────────


def test_resume_signals_only_the_session_the_caller_named(client, tmp_path, monkeypatch):
    """Resume carried the same defect in its IN-MEMORY fast path: it matched
    registry entries by name (and optional instance) only, so an addressed
    resume revived a same-named thread owned by ANOTHER session.

    The directory is resolved correctly either way -- what leaked was the
    signal, which is exactly what the fake threads record.
    """
    _, foreign_dir, mine, foreign = _two_sessions(tmp_path)
    _foreign_session_first(monkeypatch, tmp_path)

    response = _resume(client, session_id=MINE)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "resumed"
    assert mine.resume_calls == [True], "the caller's worker must be revived"
    assert foreign.resume_calls == [], "a foreign session's worker must not be revived"
    # The command channel must not carry the resume into the foreign dir either.
    assert not (foreign_dir / "command.json").exists()
