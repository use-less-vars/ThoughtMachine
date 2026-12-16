# tests/test_host_port_pause_signal.py
"""Pause-signal pin for the host-execution port (``host_run``) + ``host_bash``.

The ONE pause primitive is a shared ``threading.Event`` owned by the controller
and BOUND to the tool's thread with ``tools.cancellation.bind_pause_event``
(normal cancel polarity: cleared = running, set = pause requested).  This file
pins the first slice of that contract:

* ``host_run(..., pause_event=<set event>)`` abandons its wait EARLY and returns
  a pause RECEIPT -- ``paused=True`` / ``timed_out=False`` / ``exit_code=None``
  / ``ok=False`` -- with EMPTY ``stdout``/``stderr``;
* **pause NEVER kills**: the child keeps running on the host (proved by a marker
  file the command touches AFTER the pause was requested), and its output is
  discarded through a daemon reaper;
* the pause path's POST audit row carries ``"paused": true``, and NO other POST
  row does;
* ``host_run`` called WITHOUT ``pause_event`` keeps the historical
  uninterruptible wait (it does NOT read the thread's bound event itself);
* ``HostBashTool`` declares the signal (``signal_class="pollable"``,
  ``poll_slice_seconds=0.5``, ``interrupt_kills=False``) and, driven through
  the port with a bound+set pause event, returns the paused envelope and writes
  a ``("paused", "paused")`` audit row.

Isolation: every filesystem write goes under ``tmp_path``; the vault is
redirected with ``THOUGHTMACHINE_VAULT_ROOT`` and ``SessionRegistry.get_default``
is patched, the idiom used by ``tests/test_host_port.py``.  Real short-lived
shell children are spawned (that is the point of the pause receipt), but no
network and no real vault access.  Real timers, no sleeps of more than a second.
"""

from __future__ import annotations

import inspect
import json
import pathlib
import threading
import time

import pytest

from thoughtmachine.host_port import PAUSE_SLICE_SECONDS, host_run
from session.session_registry import SessionRegistry
from tools import cancellation, host_bash_tool
from tools.host_bash_tool import HostBashTool

WS_ID = "ws-pause"
SESSION_ID = "session-of-pause"
OTHER_WS_ID = "ws-other"

POST_FIELDS = {
    "timestamp",
    "event",
    "workspace_id",
    "session_id",
    "grain",
    "argv",
    "exit_code",
    "duration_ms",
}

AUDIT_FIELDS = {
    "timestamp",
    "workspace_id",
    "session_id",
    "command",
    "outcome",
    "reason",
}


# ---------------------------------------------------------------------------
# shared sandbox
# ---------------------------------------------------------------------------


class _StubRegistry:
    """Minimal stand-in for :class:`SessionRegistry` (only ``get`` is used)."""

    def __init__(self, entries):
        self._entries = entries

    def get(self, session_id):
        return self._entries.get(session_id)

    def get_all(self):
        return dict(self._entries)


class Sandbox:
    """Hermetic vault + workspace + session registry for one call."""

    def __init__(self, tmp_path, monkeypatch, *, workspace_id=WS_ID):
        self.tmp_path = pathlib.Path(tmp_path)
        self.vault = self.tmp_path / "vault"
        self.ws_root = self.tmp_path / "ws_root"
        self.audit_dir = self.tmp_path / "audit"
        self.workspace_id = workspace_id
        self.session_id = SESSION_ID

        self.ws_root.mkdir(parents=True, exist_ok=True)
        self.audit_dir.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(self.vault))

        self.config_path = self.vault / "workspaces" / workspace_id / "config.json"
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        self.config_path.write_text(
            json.dumps({"allow_host_resources": True, "root": str(self.ws_root)}),
            encoding="utf-8",
        )

        entries = {
            SESSION_ID: {"session_id": SESSION_ID, "workspace_id": workspace_id},
            "session-of-other": {
                "session_id": "session-of-other",
                "workspace_id": OTHER_WS_ID,
            },
        }
        monkeypatch.setattr(
            SessionRegistry,
            "get_default",
            classmethod(lambda cls: _StubRegistry(entries)),
            raising=True,
        )

    def run(self, command, **overrides):
        base = {
            "workspace_id": self.workspace_id,
            "session_id": self.session_id,
            "grain": "host_bash",
            "effective_permissions": {"host_bash": "allow"},
            "audit_dir": self.audit_dir,
            "cwd": str(self.ws_root),
            "timeout": 30,
        }
        base.update(overrides)
        return host_run(command, **base)

    @property
    def port_audit_path(self):
        return self.audit_dir / "host_port_audit.jsonl"

    def port_audit(self):
        text = self.port_audit_path.read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    def post_rows(self):
        return [row for row in self.port_audit() if row.get("event") == "post"]


def _make_tool(tmp_path, monkeypatch, *, command, ws_id=WS_ID, session_id=SESSION_ID):
    """HostBashTool wired to tmp vault fixtures + tmp audit log."""
    sandbox = Sandbox(tmp_path, monkeypatch, workspace_id=ws_id)
    tool = HostBashTool(
        command=command,
        effective_permissions={"host_bash": "allow"},
        session_permissions=None,
        agent_config={
            "allow_host_resources": True,
            "workspace_id": ws_id,
            "log_dir": str(sandbox.audit_dir),
        },
        session_id=session_id,
        workspace_path=None,
        audit_log_path=None,
        is_worker_context=False,
    )
    return sandbox, tool


def _tool_audit(sandbox):
    path = sandbox.audit_dir / "host_bash_audit.jsonl"
    text = path.read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _wait_for(path, timeout=6.0):
    """Poll for *path* to exist; True when it showed up before *timeout*."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return True
        time.sleep(0.05)
    return path.exists()


@pytest.fixture
def unbound_pause_thread():
    """Guarantee this thread has NO pause binding after every test."""
    cancellation.bind_pause_event(None)
    try:
        yield
    finally:
        cancellation.bind_pause_event(None)
        cancellation.unbind()


# ---------------------------------------------------------------------------
# the port: pause receipt, no kill, audit marker
# ---------------------------------------------------------------------------


def test_host_run_pause_abandons_the_wait_without_killing_the_child(
    tmp_path, monkeypatch, unbound_pause_thread
):
    """A set ``pause_event`` returns early; the child KEEPS RUNNING."""
    sandbox = Sandbox(tmp_path, monkeypatch)
    marker = tmp_path / "marker-after-pause"
    event = threading.Event()
    timer = threading.Timer(0.3, event.set)
    timer.start()
    started = time.monotonic()
    try:
        result = sandbox.run(
            f"sleep 1; touch {marker}", shell=True, timeout=30, pause_event=event
        )
    finally:
        timer.cancel()
    elapsed = time.monotonic() - started

    assert elapsed < 5.0, f"pause should return early, took {elapsed:.2f}s"
    assert result.paused is True
    assert result.timed_out is False
    assert result.exit_code is None
    assert result.ok is False
    # No partial text is handed back: the reaper discards the buffer.
    assert result.stdout == ""
    assert result.stderr == ""

    # Pause NEVER kills: the command finishes its `sleep 1` and touches the
    # marker, which can only happen if the child was still alive.
    assert _wait_for(marker), "the paused child was killed (its marker never appeared)"


def test_paused_post_audit_row_carries_the_paused_marker(
    tmp_path, monkeypatch, unbound_pause_thread
):
    """The POST row of a paused run says ``"paused": true``; a normal one does not."""
    sandbox = Sandbox(tmp_path, monkeypatch)
    sandbox.run(["sh", "-c", "true"], timeout=30)

    event = threading.Event()
    event.set()
    sandbox.run(["sh", "-c", "sleep 1"], timeout=30, pause_event=event)

    posts = sandbox.post_rows()
    assert len(posts) == 2
    normal, paused = posts

    assert set(normal) == POST_FIELDS
    assert "paused" not in normal
    assert normal["exit_code"] == 0

    assert set(paused) == POST_FIELDS | {"paused"}
    assert paused["paused"] is True
    assert paused["exit_code"] is None


# ---------------------------------------------------------------------------
# the mirror: no pause_event -> the historical wait
# ---------------------------------------------------------------------------


def test_host_run_without_pause_event_waits_to_the_boundary(
    tmp_path, monkeypatch, unbound_pause_thread
):
    """``pause_event`` omitted: the historical uninterruptible wait, unchanged."""
    sandbox = Sandbox(tmp_path, monkeypatch)
    started = time.monotonic()
    result = sandbox.run(["sh", "-c", "sleep 1"], timeout=30)
    elapsed = time.monotonic() - started

    assert elapsed >= 0.9, f"the wait returned early ({elapsed:.2f}s) with no pause"
    assert result.paused is False
    assert result.timed_out is False
    assert result.exit_code == 0
    assert result.ok is True


def test_bound_pause_event_does_not_reach_a_call_that_did_not_ask_for_it(
    tmp_path, monkeypatch, unbound_pause_thread
):
    """A BOUND+SET thread event is invisible to a ``host_run`` without ``pause_event``.

    The port takes the event ONLY from its own ``pause_event`` parameter; it
    never reaches into the thread-local binding behind the caller's back.
    """
    sandbox = Sandbox(tmp_path, monkeypatch)
    event = threading.Event()
    event.set()
    cancellation.bind_pause_event(event)

    started = time.monotonic()
    result = sandbox.run(["sh", "-c", "sleep 1"], timeout=30)
    elapsed = time.monotonic() - started

    assert cancellation.active_pause_event() is event
    assert elapsed >= 0.9, f"the wait returned early ({elapsed:.2f}s)"
    assert result.paused is False
    assert result.exit_code == 0


# ---------------------------------------------------------------------------
# through host_bash
# ---------------------------------------------------------------------------


def test_host_bash_returns_the_paused_envelope_and_audits_it(
    tmp_path, monkeypatch, unbound_pause_thread
):
    """Bound+set pause event -> ``outcome="paused"`` envelope + audit rows."""
    sandbox, tool = _make_tool(tmp_path, monkeypatch, command="sleep 30")
    event = threading.Event()
    cancellation.bind_pause_event(event)
    timer = threading.Timer(0.3, event.set)
    timer.start()
    started = time.monotonic()
    try:
        payload = json.loads(tool.execute())
    finally:
        timer.cancel()
    elapsed = time.monotonic() - started

    assert elapsed < 5.0, f"host_bash should return on pause, took {elapsed:.2f}s"
    assert payload["success"] is False
    assert payload["outcome"] == "paused"
    assert payload["command"] == "sleep 30"
    assert payload["exit_code"] is None
    assert payload["stdout"] == ""
    assert payload["stderr"] == ""
    assert payload["message"] == host_bash_tool.PAUSED_MESSAGE

    records = _tool_audit(sandbox)
    assert len(records) == 1
    assert set(records[0]) == AUDIT_FIELDS
    assert records[0]["outcome"] == "paused"
    assert records[0]["reason"] == "paused"
    assert records[0]["command"] == "sleep 30"

    # The port's own POST row for the same run carries the pause marker too.
    posts = sandbox.post_rows()
    assert len(posts) == 1
    assert posts[0]["paused"] is True
    assert posts[0]["exit_code"] is None


# ---------------------------------------------------------------------------
# the declaration
# ---------------------------------------------------------------------------


def test_host_bash_declares_a_pollable_non_killing_signal():
    """The tool declares its signal class as ClassVars (not pydantic fields)."""
    assert HostBashTool.signal_class == "pollable"
    assert HostBashTool.poll_slice_seconds == 0.5
    assert HostBashTool.poll_slice_seconds == PAUSE_SLICE_SECONDS
    assert HostBashTool.interrupt_kills is False

    source = inspect.getsource(host_bash_tool)
    assert "active_pause_event" in source
    assert "pause_event=" in source
