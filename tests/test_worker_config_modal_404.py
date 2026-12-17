"""The worker config modal's 404: truthful resolution and a truthful answer.

The modal asks for one worker INSTANCE of one SESSION
(``GET .../workers/{name}/config/effective?instance_id=..&session_id=..``).
Two things broke that read, and both are pinned here:

* **The lookup.**  ``_resolve_worker_dir`` scans the layout the WRITER produces
  (``workers/<session_id>/<label>``) with the legacy ``workers/<label>`` only
  as a fallback.  A caller that names a session gets THAT session's directory
  or the legacy one -- never a different session's worker of the same name.  A
  caller that names no session gets the single candidate, and **nothing** when
  two sessions hold the name: an ambiguous lookup is never resolved by guessing.
* **The answer.**  A not-found now says what was looked for (workspace, name,
  instance, session) and every path searched, so the modal can show the reason
  instead of a bare ``HTTP 404``.  The historical ``status`` / ``name`` keys
  are kept: this only ADDS information.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, Optional

import pytest


# ── fixtures / helpers ────────────────────────────────────────────────────────


@pytest.fixture()
def ws_dir(tmp_path):
    """A throwaway workspace root (no workers/ yet: each test lays it out)."""
    directory = tmp_path / "workspaces" / "ws1"
    directory.mkdir(parents=True)
    return directory


@pytest.fixture()
def route_module(ws_dir, monkeypatch):
    """``workspace_routes`` pointed at *ws_dir* (the house test seam)."""
    pytest.importorskip("fastapi")
    module = pytest.importorskip("web_ui.backend.workspace_routes")
    monkeypatch.setattr(module, "ensure_workspace_dirs", lambda ws_id: None)
    monkeypatch.setattr(module, "_workspace_dir", lambda ws_id: ws_dir)
    return module


def _run(coro):
    return asyncio.run(coro)


def _mkdir(ws_dir, *parts: str):
    path = ws_dir.joinpath(*parts)
    path.mkdir(parents=True, exist_ok=True)
    return path


class _RecordingManager:
    """A worker manager that answers nothing and records the session asked."""

    def __init__(self) -> None:
        self.sessions: list = []

    def list_workers(self, session_id: Optional[str] = None):
        self.sessions.append(session_id)
        return []


def _effective(route_module, **overrides: Any):
    kwargs: Dict[str, Any] = dict(
        request=None, ws_id="ws1", name="default", session_id=None, instance_id=1
    )
    kwargs.update(overrides)
    return _run(route_module.get_worker_effective_config(**kwargs))


def _push(route_module, **overrides: Any):
    kwargs: Dict[str, Any] = dict(
        request=None,
        ws_id="ws1",
        name="default",
        body=route_module.WorkerConfigUpdateBody(config={"temperature": 0.3}),
        session_id=None,
        instance_id=1,
        persist=False,
    )
    kwargs.update(overrides)
    return _run(route_module.update_worker_config(**kwargs))


def _payload(response) -> Dict[str, Any]:
    if isinstance(response, dict):
        return response
    return json.loads(response.body)


# ── the lookup ────────────────────────────────────────────────────────────────


class TestWorkerDirResolution:
    def test_named_session_wins_over_a_childless_legacy_dir(self, route_module, ws_dir):
        """The reported layout: BOTH dirs exist, the session dir must answer.

        The legacy ``workers/default`` is childless; it must not be mistaken
        for a session directory nor returned for a caller that named a session.
        """
        scoped = _mkdir(ws_dir, "workers", "sess-a", "default")
        _mkdir(ws_dir, "workers", "default")

        worker_dir, session_id = route_module._resolve_worker_dir(
            ws_dir, "default", 1, session_id="sess-a"
        )

        assert worker_dir == scoped
        assert session_id == "sess-a"

    def test_legacy_dir_still_answers_a_session_claim(self, route_module, ws_dir):
        """A sessionless (legacy) spawn is reachable: it resolves to None."""
        legacy = _mkdir(ws_dir, "workers", "default")

        worker_dir, session_id = route_module._resolve_worker_dir(
            ws_dir, "default", 1, session_id="sess-a"
        )

        assert worker_dir == legacy
        assert session_id is None

    def test_another_sessions_worker_is_never_substituted(self, route_module, ws_dir):
        """Naming a session that holds nothing yields nothing, not a neighbour."""
        _mkdir(ws_dir, "workers", "sess-other", "default")

        assert route_module._resolve_worker_dir(
            ws_dir, "default", 1, session_id="sess-a"
        ) == (None, None)

    def test_single_holder_is_found_without_a_session(self, route_module, ws_dir):
        scoped = _mkdir(ws_dir, "workers", "sess-a", "default")

        worker_dir, session_id = route_module._resolve_worker_dir(ws_dir, "default", 1)

        assert worker_dir == scoped
        assert session_id == "sess-a"

    def test_two_holders_without_a_session_are_ambiguous(self, route_module, ws_dir):
        """Two sessions hold the name and the caller named none: do NOT guess."""
        _mkdir(ws_dir, "workers", "sess-a", "default")
        _mkdir(ws_dir, "workers", "sess-b", "default")

        assert route_module._resolve_worker_dir(ws_dir, "default", 1) == (None, None)

    def test_instance_label_selects_the_numbered_instance(self, route_module, ws_dir):
        second = _mkdir(ws_dir, "workers", "sess-a", "default#2")

        worker_dir, session_id = route_module._resolve_worker_dir(
            ws_dir, "default", 2, session_id="sess-a"
        )

        assert worker_dir == second
        assert session_id == "sess-a"

    def test_looked_in_names_every_path_probed(self, route_module, ws_dir):
        """The report is a probe trace, not a wish list: two holders and no
        session stop the lookup at the candidates -- the legacy dir is never
        read, so it must not be claimed as looked in."""
        _mkdir(ws_dir, "workers", "sess-a", "default")
        _mkdir(ws_dir, "workers", "sess-b", "default")
        _mkdir(ws_dir, "workers", "default")

        paths = route_module._worker_dir_lookups(ws_dir, "default", 1)
        assert paths == [
            str(ws_dir / "workers" / "sess-a" / "default"),
            str(ws_dir / "workers" / "sess-b" / "default"),
        ]

        scoped = route_module._worker_dir_lookups(
            ws_dir, "default", 1, session_id="sess-a"
        )
        assert scoped == [
            str(ws_dir / "workers" / "sess-a" / "default"),
            str(ws_dir / "workers" / "default"),
        ]

    def test_looked_in_reaches_the_legacy_dir_only_without_a_holder(
        self, route_module, ws_dir
    ):
        # A session subdir that does NOT hold the lookup is not a candidate.
        _mkdir(ws_dir, "workers", "sess-empty")
        assert route_module._worker_dir_lookups(ws_dir, "default", 1) == [
            str(ws_dir / "workers" / "default")
        ]

        # One holder answers by itself; the legacy probe never happens even
        # though a legacy dir exists, so it is not listed.
        _mkdir(ws_dir, "workers", "sess-a", "default")
        _mkdir(ws_dir, "workers", "default")
        assert route_module._worker_dir_lookups(ws_dir, "default", 1) == [
            str(ws_dir / "workers" / "sess-a" / "default")
        ]

    def test_empty_session_id_behaves_like_an_absent_one(self, route_module, ws_dir):
        """``?session_id=`` is not a session name: the single holder answers."""
        scoped = _mkdir(ws_dir, "workers", "sess-a", "default")

        worker_dir, session_id = route_module._resolve_worker_dir(
            ws_dir, "default", 1, session_id=""
        )

        assert worker_dir == scoped
        assert session_id == "sess-a"

    def test_empty_session_id_reaches_the_legacy_dir_as_no_session(
        self, route_module, ws_dir
    ):
        legacy = _mkdir(ws_dir, "workers", "default")

        worker_dir, session_id = route_module._resolve_worker_dir(
            ws_dir, "default", 1, session_id=""
        )

        assert worker_dir == legacy
        assert session_id is None

    def test_empty_session_id_is_ambiguous_with_two_holders(
        self, route_module, ws_dir
    ):
        _mkdir(ws_dir, "workers", "sess-a", "default")
        _mkdir(ws_dir, "workers", "sess-b", "default")

        assert route_module._resolve_worker_dir(
            ws_dir, "default", 1, session_id=""
        ) == (None, None)


# ── the routes ────────────────────────────────────────────────────────────────


class TestEffectiveConfigRoute:
    def test_reads_the_named_sessions_worker_not_the_legacy_dir(
        self, route_module, ws_dir, monkeypatch
    ):
        """Both dirs exist and the request names the session: it must succeed."""
        _mkdir(ws_dir, "workers", "sess-a", "default")
        _mkdir(ws_dir, "workers", "default")
        manager = _RecordingManager()
        monkeypatch.setattr(route_module, "_resolve_worker_manager", lambda: manager)

        payload = _effective(
            route_module, name="default", session_id="sess-a", instance_id=1
        )

        assert payload["session_id"] == "sess-a"
        assert payload["instance_id"] == 1
        assert manager.sessions and set(manager.sessions) == {"sess-a"}

    def test_unknown_session_is_a_truthful_404(self, route_module, ws_dir):
        # No legacy dir either: nothing answers the named session, so the
        # route must say so instead of guessing another session's worker.
        _mkdir(ws_dir, "workers", "sess-a", "default")
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as excinfo:
            _effective(
                route_module, name="default", session_id="ghost", instance_id=1
            )

        exc = excinfo.value
        assert exc.status_code == 404
        detail = exc.detail
        assert detail["status"] == "not_found"
        assert detail["name"] == "default"
        assert detail["instance_id"] == 1
        assert detail["session_id"] == "ghost"
        assert detail["looked_in"] == [
            str(ws_dir / "workers" / "ghost" / "default"),
            str(ws_dir / "workers" / "default"),
        ]
        message = detail["message"]
        assert "ws1" in message
        assert "default" in message
        assert "ghost" in message

    def test_ambiguous_name_without_a_session_is_a_truthful_404(
        self, route_module, ws_dir
    ):
        _mkdir(ws_dir, "workers", "sess-a", "default")
        _mkdir(ws_dir, "workers", "sess-b", "default")
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as excinfo:
            _effective(route_module, name="default", session_id=None, instance_id=1)

        detail = excinfo.value.detail
        assert excinfo.value.status_code == 404
        assert detail["status"] == "not_found"
        assert detail["session_id"] is None
        # Every candidate it declined to choose between is named -- and ONLY
        # those: the legacy dir was never probed on this path.
        assert detail["looked_in"] == [
            str(ws_dir / "workers" / "sess-a" / "default"),
            str(ws_dir / "workers" / "sess-b" / "default"),
        ]

    def test_ambiguous_404_does_not_list_the_unprobed_legacy_dir(
        self, route_module, ws_dir
    ):
        """A legacy dir that EXISTS is still not reported: it was not read."""
        _mkdir(ws_dir, "workers", "sess-a", "default")
        _mkdir(ws_dir, "workers", "sess-b", "default")
        _mkdir(ws_dir, "workers", "default")
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as excinfo:
            _effective(route_module, name="default", session_id=None, instance_id=1)

        detail = excinfo.value.detail
        assert detail["looked_in"] == [
            str(ws_dir / "workers" / "sess-a" / "default"),
            str(ws_dir / "workers" / "sess-b" / "default"),
        ]
        assert str(ws_dir / "workers" / "default") not in detail["looked_in"]

    def test_message_without_an_instance_id_never_says_None(
        self, route_module, ws_dir
    ):
        """``instance None`` was a lie about what was looked for."""
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as excinfo:
            _effective(route_module, name="default", session_id=None, instance_id=None)

        detail = excinfo.value.detail
        assert detail["instance_id"] is None
        assert "None" not in detail["message"]
        assert "instance" not in detail["message"]
        assert "worker 'default'" in detail["message"]
        assert "ws1" in detail["message"]

    def test_message_names_the_session_but_not_a_missing_instance(
        self, route_module, ws_dir
    ):
        detail = route_module._worker_not_found_detail(
            "ws1", ws_dir, "default", None, "sess-a"
        )

        assert "None" not in detail["message"]
        assert detail["message"].startswith(
            "No worker directory for worker 'default' of session 'sess-a'"
            " in workspace 'ws1'"
        )

    def test_message_still_names_the_instance_when_it_is_given(
        self, route_module, ws_dir
    ):
        detail = route_module._worker_not_found_detail(
            "ws1", ws_dir, "default", 2, "sess-a"
        )

        assert "worker 'default' instance 2 of session 'sess-a'" in detail["message"]

    def test_empty_session_id_in_the_route_resolves_the_single_holder(
        self, route_module, ws_dir, monkeypatch
    ):
        """``?session_id=`` must behave exactly like an absent parameter."""
        _mkdir(ws_dir, "workers", "sess-a", "default")
        manager = _RecordingManager()
        monkeypatch.setattr(route_module, "_resolve_worker_manager", lambda: manager)

        payload = _effective(route_module, name="default", session_id="", instance_id=1)

        assert payload["session_id"] == "sess-a"
        assert payload["instance_id"] == 1


class TestConfigPushRoute:
    def test_empty_session_id_is_not_a_session_claim(self, route_module, ws_dir):
        """``session_id=''`` is normalized to None, not to a session named ''."""
        from fastapi import HTTPException

        _mkdir(ws_dir, "workers", "sess-a", "default")
        _mkdir(ws_dir, "workers", "sess-b", "default")

        with pytest.raises(HTTPException) as excinfo:
            _push(route_module, name="default", session_id="", instance_id=1)

        detail = excinfo.value.detail
        assert excinfo.value.status_code == 404
        assert detail["session_id"] is None
        assert detail["looked_in"] == [
            str(ws_dir / "workers" / "sess-a" / "default"),
            str(ws_dir / "workers" / "sess-b" / "default"),
        ]
        assert "None" not in detail["message"]

    def test_accepts_the_session_id_and_resolves_that_session(
        self, route_module, ws_dir, monkeypatch
    ):
        """POST config now takes the same session claim as the GET."""
        scoped = _mkdir(ws_dir, "workers", "sess-a", "default")
        _mkdir(ws_dir, "workers", "default")
        seen = []

        def _no_handle(session_id, name, instance_id):
            seen.append((session_id, name, instance_id))
            return None

        monkeypatch.setattr(route_module, "runtime_handle_for", _no_handle)

        response = _push(
            route_module, name="default", session_id="sess-a", instance_id=1
        )

        assert seen == [("sess-a", "default", 1)]
        assert response.status_code == 409
        body = _payload(response)
        assert body["tier"] == "requires_respawn"
        assert scoped.is_dir()

    def test_unknown_worker_is_a_truthful_404(self, route_module, ws_dir):
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as excinfo:
            _push(route_module, name="default", session_id="ghost", instance_id=1)

        detail = excinfo.value.detail
        assert excinfo.value.status_code == 404
        assert detail["status"] == "not_found"
        assert detail["name"] == "default"
        assert detail["instance_id"] == 1
        assert detail["session_id"] == "ghost"
        assert detail["looked_in"] == [
            str(ws_dir / "workers" / "ghost" / "default"),
            str(ws_dir / "workers" / "default"),
        ]
        assert "ghost" in detail["message"] and "ws1" in detail["message"]
