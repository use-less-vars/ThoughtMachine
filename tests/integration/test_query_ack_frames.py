"""Query acknowledgement frames — ``query_accepted`` / ``query_rejected``.

The frontend clears the input box the moment it sends a query, so a query the
server accepts, refuses, or silently drops used to be indistinguishable on the
wire: the only evidence was a human-readable ``status_message`` (or nothing at
all, on the CASE 3 drop path).  These frames are ADDITIVE — every pre-existing
frame is still sent — and carry the ``client_msg_id`` the client put on the
envelope, echoed verbatim, so a client can correlate a turn with what it sent.

Pinned contract (web_ui/backend/server.py, the ``/ws`` command loop):

    command            | outcome                | frame
    -------------------|------------------------|-----------------------------
    start_session      | bridge.start() OK      | query_accepted
    continue_session   | CASE 1: start() OK     | query_accepted
    continue_session   | CASE 1: start() raises | query_rejected {reason:
                       |                        |   "continue_failed"}
    continue_session   | CASE 2: continue OK    | query_accepted
    continue_session   | CASE 2: continue raises| query_rejected {reason:
                       |                        |   "continue_failed"}
    continue_session   | CASE 3: nothing to     | query_rejected {reason:
                       | continue               |   "no_active_session"}

``session_id`` is best-effort: the frame reports an id the bridge already
holds (the live session, else the bridge's own binding).  A freshly started
session therefore reports ``None`` — the controller path of ``start()`` hands
the session to the agent thread and binds its id asynchronously, and this ack
must never wait on (or invent) that.

Harness: hermetic temp HOME + re-imported ``web_ui.backend.server`` (mirrors
``tests/integration/test_state_transitions.py``), and a thread-free
``WebAgentBridge`` stand-in so ``start()`` / ``continue_session()`` never spawn
an agent thread.  No network, no LLM.
"""

from __future__ import annotations

import importlib
import os
import pathlib
import queue
import shutil
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

from tests.integration.harness import SysModulesSnapshot

pytestmark = pytest.mark.integration


# ══════════════════════════════════════════════════════════════════════════
# Hermetic full-server harness (mirror of test_state_transitions.py)
# ══════════════════════════════════════════════════════════════════════════

@pytest.fixture(scope="module")
def contract_server():
    """Temp HOME + purged modules + fresh import of web_ui.backend.server."""
    tmp_home = tempfile.mkdtemp(prefix="test_query_ack_frames_")
    fake_home_path = Path(tmp_home)

    old_home_env = os.environ.get("HOME")
    os.environ["HOME"] = tmp_home

    saved_env = {}
    for key in ("OPENAI_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_COMPATIBLE_API_KEY"):
        saved_env[key] = os.environ.pop(key, None)

    patcher = patch.object(pathlib.Path, "home", return_value=fake_home_path)
    patcher.start()

    # "session" is purged too: FileSystemSessionStore._instance is a process-global
    # class singleton that another test module may have created under ITS temp HOME.
    mod_prefixes = ("web_ui.backend", "agent.config.provider_profile",
                    "thoughtmachine.bootstrap", "session")
    snapshot = SysModulesSnapshot(mod_prefixes)
    snapshot.snapshot()
    snapshot.purge()

    server_mod = importlib.import_module("web_ui.backend.server")
    app = server_mod.app

    yield app, tmp_home

    patcher.stop()
    if old_home_env is not None:
        os.environ["HOME"] = old_home_env
    else:
        os.environ.pop("HOME", None)
    for key, val in saved_env.items():
        if val is not None:
            os.environ[key] = val
    shutil.rmtree(tmp_home, ignore_errors=True)
    snapshot.restore()


# ══════════════════════════════════════════════════════════════════════════
# Thread-free bridge stand-in
# ══════════════════════════════════════════════════════════════════════════

class _FakeSession:
    """Minimal session stand-in — the ack resolver only reads ``session_id``."""

    def __init__(self, session_id: str):
        self.session_id = session_id
        self.workspace_id = None


def _install_fake_bridge(monkeypatch):
    """Replace ``WebAgentBridge`` with a recording, thread-free stand-in.

    The handler imports the name from ``web_ui.backend.bridge`` on every
    connection, so patching the module attribute is enough.  The stand-in
    implements exactly the surface the two query handlers touch and mirrors
    the real ``session`` property (``_session or _loaded_session``).
    """
    from web_ui.backend import bridge as bridge_mod

    created = []

    class _FakeBridge:
        def __init__(self, *args, **kwargs):
            self._workspace_id = None
            self._session_id = None
            self._loaded_session = None
            self._session = None
            self._session_config = None
            self._controller = None
            self.agent_is_running = False
            self.event_callback = None
            self.start_error = None
            self.continue_error = None
            self.start_queries = []
            self.continue_queries = []
            self.stopped = False
            self._cleanly_closed = False
            created.append(self)

        # ── wiring the server performs on a fresh bridge ──
        def set_event_callback(self, callback, key=None):
            self.event_callback = callback

        def register(self):
            pass

        def set_controller(self, controller):
            self._controller = controller

        # ── the two entry points ──
        def start(self, query, config=None, images=None):
            if self.start_error is not None:
                raise self.start_error
            self.start_queries.append(query)
            # Mirror the controller path: a loaded session is consumed into the
            # live one; a brand-new session stays unbound (its id is published
            # later, by the agent thread).
            if self._loaded_session is not None:
                self._session = self._loaded_session
                self._loaded_session = None

        def continue_session(self, query, config_dict=None, images=None):
            if self.continue_error is not None:
                raise self.continue_error
            self.continue_queries.append(query)

        # ── teardown surface the ws endpoint's finally block touches ──
        def remove_event_callback(self, key=None):
            self.event_callback = None

        def save_open_session(self):
            pass

        def unregister(self):
            pass

        def stop(self):
            self.stopped = True

        def request_stop(self):
            pass

        @property
        def session(self):
            return self._session or self._loaded_session

    monkeypatch.setattr(bridge_mod, "WebAgentBridge", _FakeBridge)
    return created


# ══════════════════════════════════════════════════════════════════════════
# Hang-proof receive helpers
# ══════════════════════════════════════════════════════════════════════════

def _receive_next(ws, path_label: str, timeout: float = 15.0):
    """One ``ws.receive_json()`` with a hard timeout — can never hang."""
    _box = queue.Queue(maxsize=1)

    def _receive_one(_box=_box):
        try:
            _box.put(("ok", ws.receive_json()))
        except Exception as exc:  # pragma: no cover — defensive
            _box.put(("exc", exc))

    threading.Thread(target=_receive_one, daemon=True).start()
    try:
        _kind, _val = _box.get(timeout=timeout)
    except queue.Empty:
        pytest.fail(f"{path_label}: timed out after {timeout}s waiting for a frame")
    if _kind == "exc":
        raise _val
    return _val


def _receive_until_type(ws, wanted_type: str, path_label: str,
                        max_events: int = 20, timeout: float = 15.0):
    """Drain frames until one of ``wanted_type`` arrives; returns (frame, frames)."""
    events = []
    for _ in range(max_events):
        evt = _receive_next(ws, path_label, timeout=timeout)
        events.append(evt)
        if evt.get("type") == "error":
            pytest.fail(f"{path_label}: unexpected error frame: {evt!r}")
        if evt.get("type") == wanted_type:
            return evt, events
    pytest.fail(
        f"{path_label}: no {wanted_type!r} within {max_events} frames "
        f"(got types: {[e.get('type') for e in events]})"
    )


def _status_texts(events):
    return [str(e.get("text", "")) for e in events if e.get("type") == "status_message"]


# ══════════════════════════════════════════════════════════════════════════
# 1. start_session → query_accepted
# ══════════════════════════════════════════════════════════════════════════

@pytest.mark.trust_harness
def test_start_session_emits_query_accepted(contract_server, monkeypatch):
    """start_session success → existing status first, then query_accepted."""
    app, _ = contract_server
    created = _install_fake_bridge(monkeypatch)

    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            ws.send_json({
                "command": "start_session",
                "query": "hello",
                "client_msg_id": "cmid-start-1",
            })
            ack, events = _receive_until_type(ws, "query_accepted", "start_session ack")

            # Additive: the pre-existing success status is still sent.
            assert "Session started." in _status_texts(events), (
                f"start_session must still send 'Session started.' (got {events!r})"
            )
            assert ack.get("client_msg_id") == "cmid-start-1", (
                f"query_accepted must echo client_msg_id verbatim (got {ack!r})"
            )
            assert "session_id" in ack, (
                f"query_accepted must carry a session_id key (got {ack!r})"
            )
            # Best-effort by contract: a freshly started session has no id the
            # bridge can name yet — the agent thread binds it asynchronously.
            # Pinning None keeps a future "invent an id" regression visible.
            assert ack["session_id"] is None, (
                f"a fresh start must not report an invented session_id (got {ack!r})"
            )
            assert created and created[0].start_queries == ["hello"], (
                f"bridge.start must still be called exactly once (got {created!r})"
            )


# ══════════════════════════════════════════════════════════════════════════
# 2. continue_session CASE 1 (loaded session) → query_accepted
# ══════════════════════════════════════════════════════════════════════════

@pytest.mark.trust_harness
def test_continue_session_loaded_session_emits_query_accepted(contract_server, monkeypatch):
    """CASE 1 success → query_accepted stamped with the loaded session id."""
    app, _ = contract_server
    created = _install_fake_bridge(monkeypatch)

    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            # A connection only gets a bridge through start_session; that call
            # is acked and the fake keeps its loaded session, so the next
            # continue_session takes CASE 1.
            ws.send_json({"command": "start_session", "query": "first"})
            _receive_until_type(ws, "query_accepted", "CASE 1 setup")
            bridge = created[0]
            bridge._loaded_session = _FakeSession("sess-loaded-c1")
            bridge._session = None

            ws.send_json({
                "command": "continue_session",
                "query": "second",
                "client_msg_id": "cmid-case1",
            })
            ack, _events = _receive_until_type(ws, "query_accepted", "CASE 1 ack")

            assert ack.get("client_msg_id") == "cmid-case1", (
                f"CASE 1 ack must echo client_msg_id (got {ack!r})"
            )
            assert ack.get("session_id") == "sess-loaded-c1", (
                f"CASE 1 ack must carry the loaded session id (got {ack!r})"
            )
            assert bridge.start_queries == ["first", "second"], (
                f"CASE 1 must start the bridge with the continue query "
                f"(got {bridge.start_queries!r})"
            )


# ══════════════════════════════════════════════════════════════════════════
# 3. continue_session CASE 2 (agent running) → query_accepted
# ══════════════════════════════════════════════════════════════════════════

@pytest.mark.trust_harness
def test_continue_session_running_emits_query_accepted(contract_server, monkeypatch):
    """CASE 2 success → query_accepted stamped with the live session id."""
    app, _ = contract_server
    created = _install_fake_bridge(monkeypatch)

    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            ws.send_json({"command": "start_session", "query": "first"})
            _receive_until_type(ws, "query_accepted", "CASE 2 setup")
            bridge = created[0]
            bridge._session = _FakeSession("sess-live-c2")
            bridge.agent_is_running = True

            ws.send_json({
                "command": "continue_session",
                "query": "follow-up",
                "client_msg_id": "cmid-case2",
            })
            ack, _events = _receive_until_type(ws, "query_accepted", "CASE 2 ack")

            assert ack.get("client_msg_id") == "cmid-case2", (
                f"CASE 2 ack must echo client_msg_id (got {ack!r})"
            )
            assert ack.get("session_id") == "sess-live-c2", (
                f"CASE 2 ack must carry the live session id (got {ack!r})"
            )
            assert bridge.continue_queries == ["follow-up"], (
                f"CASE 2 must hand the query to bridge.continue_session "
                f"(got {bridge.continue_queries!r})"
            )


# ══════════════════════════════════════════════════════════════════════════
# 4. continue_session failures → query_rejected {"reason": "continue_failed"}
# ══════════════════════════════════════════════════════════════════════════

@pytest.mark.trust_harness
@pytest.mark.parametrize("case", ["case1_start", "case2_continue"])
def test_continue_session_failure_emits_query_rejected(contract_server, monkeypatch, case):
    """CASE 1 / CASE 2 exceptions → failure status AND query_rejected."""
    app, _ = contract_server
    created = _install_fake_bridge(monkeypatch)

    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            ws.send_json({"command": "start_session", "query": "first"})
            _receive_until_type(ws, "query_accepted", f"{case} setup")
            bridge = created[0]

            if case == "case1_start":
                bridge._loaded_session = _FakeSession("sess-loaded-fail")
                bridge._session = None
                bridge.start_error = RuntimeError("start exploded")
                expected_status = "Failed to start loaded session"
            else:
                bridge._session = _FakeSession("sess-live-fail")
                bridge.agent_is_running = True
                bridge.continue_error = RuntimeError("continue exploded")
                expected_status = "Failed to continue"

            ws.send_json({
                "command": "continue_session",
                "query": "doomed",
                "client_msg_id": f"cmid-{case}",
            })
            ack, events = _receive_until_type(ws, "query_rejected", f"{case} reject")

            # Additive: the human-facing failure status is still sent.
            assert any(expected_status in t for t in _status_texts(events)), (
                f"{case}: the pre-existing failure status must still be sent "
                f"(got {events!r})"
            )
            assert ack.get("client_msg_id") == f"cmid-{case}", (
                f"{case}: query_rejected must echo client_msg_id (got {ack!r})"
            )
            assert ack.get("reason") == "continue_failed", (
                f"{case}: reason must be 'continue_failed' (got {ack!r})"
            )


# ══════════════════════════════════════════════════════════════════════════
# 5. continue_session CASE 3 (no active session) → query_rejected
# ══════════════════════════════════════════════════════════════════════════

@pytest.mark.trust_harness
def test_continue_session_no_active_session_emits_query_rejected(contract_server, monkeypatch):
    """CASE 3 drop → query_rejected {"reason": "no_active_session"}."""
    app, _ = contract_server
    _install_fake_bridge(monkeypatch)

    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            # No start_session on this connection: the handler has no bridge.
            ws.send_json({
                "command": "continue_session",
                "query": "orphan query",
                "client_msg_id": "cmid-case3",
                "session_id": "sess-envelope-c3",
            })
            ack, events = _receive_until_type(ws, "query_rejected", "CASE 3 reject")

            # Additive: the echo-the-query status (the operator's safety net)
            # is still sent.
            assert any("your message was not sent" in t for t in _status_texts(events)), (
                f"CASE 3 must still echo the dropped query in a status (got {events!r})"
            )
            assert ack.get("client_msg_id") == "cmid-case3", (
                f"CASE 3 ack must echo client_msg_id (got {ack!r})"
            )
            assert ack.get("reason") == "no_active_session", (
                f"CASE 3 reason must be 'no_active_session' (got {ack!r})"
            )
            # No bridge holds an id here, so the envelope's own id is reported.
            assert ack.get("session_id") == "sess-envelope-c3", (
                f"CASE 3 must report the id the client named (got {ack!r})"
            )
