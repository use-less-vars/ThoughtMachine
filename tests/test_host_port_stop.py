# tests/test_host_port_stop.py
"""Stop-signal pin for the host-execution port (``host_run``).

A STOP is a REQUEST TO KILL: ``host_run(..., stop_event=<set event>)`` abandons
its wait AND terminates the child's process group (SIGTERM, then SIGKILL after
:data:`_KILL_GRACE_SECONDS`).  That is the opposite of a PAUSE, which never
kills.  This file pins that difference with real short-lived shell children:

* a set ``stop_event`` returns a STOP receipt -- ``stopped=True`` /
  ``paused=False`` / ``timed_out=False`` / ``ok=False`` -- with the child's real
  exit status, and the killed child is actually gone;
* a set ``pause_event`` still NEVER kills (its child is alive afterwards);
* STOP wins over PAUSE when both are set, and a child that ignores SIGTERM is
  SIGKILLed after ``_KILL_GRACE_SECONDS``;
* neither hook supplied keeps the historical wait (``echo hi`` exits 0);
* the stop path's POST audit row carries ``"stopped": true``, a non-null
  ``exit_code``, and NO ``"paused"`` key.

Isolation: the tmp workspace/vault sandbox (``Sandbox``) is copied from
``tests/test_host_port_pause_signal.py``, which itself follows the
``tests/test_host_port.py`` idiom (``THOUGHTMACHINE_VAULT_ROOT`` +
``SessionRegistry.get_default`` patched, ``effective_permissions={"host_bash":
"allow"}``).  No network, no real vault access.
"""

from __future__ import annotations

import json
import os
import pathlib
import signal
import threading
import time

import pytest

from thoughtmachine.host_port import host_run
from session.session_registry import SessionRegistry

WS_ID = "ws-stop"
SESSION_ID = "session-of-stop"
OTHER_WS_ID = "ws-other"


# ---------------------------------------------------------------------------
# shared sandbox (copied from tests/test_host_port_pause_signal.py)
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


def _timed_event(delay=0.3):
    """Return ``(event, timer)``: *event* is set after *delay* seconds."""
    event = threading.Event()
    timer = threading.Timer(delay, event.set)
    timer.start()
    return event, timer


def _read_pid(pid_file, timeout=2.0):
    """Wait for *pid_file* to hold a pid; return it (or ``None``)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pid_file.exists():
            text = pid_file.read_text(encoding="utf-8").strip()
            if text.isdigit():
                return int(text)
        time.sleep(0.05)
    return None


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # pragma: no cover - defensive
        return True
    return True


def _kill_group(pid):
    """Best-effort SIGKILL of a leftover child's process group."""
    for killer in (lambda: os.killpg(pid, signal.SIGKILL), lambda: os.kill(pid, signal.SIGKILL)):
        try:
            killer()
            return
        except (ProcessLookupError, PermissionError):
            continue


# ---------------------------------------------------------------------------
# the stop receipt
# ---------------------------------------------------------------------------


def test_stop_kills_the_child_and_returns_the_stop_receipt(tmp_path, monkeypatch):
    """A set ``stop_event`` ends the wait early and kills the process group."""
    sandbox = Sandbox(tmp_path, monkeypatch)
    event, timer = _timed_event()
    started = time.monotonic()
    try:
        result = sandbox.run("sleep 30", shell=True, timeout=30, stop_event=event)
    finally:
        timer.cancel()
    elapsed = time.monotonic() - started

    assert elapsed < 5.0, f"stop should return early, took {elapsed:.2f}s"
    assert result.stopped is True
    assert result.paused is False
    assert result.timed_out is False
    assert result.ok is False
    assert result.exit_code is not None
    assert result.exit_code != 0
    assert result.duration_ms << 30000


def test_stopped_child_is_actually_gone(tmp_path, monkeypatch):
    """The stopped child's process group was terminated, not merely abandoned."""
    sandbox = Sandbox(tmp_path, monkeypatch)
    pid_file = tmp_path / "stop-pid"
    event, timer = _timed_event()
    started = time.monotonic()
    try:
        result = sandbox.run(
            f"echo $$ > {pid_file}; exec sleep 30",
            shell=True,
            timeout=30,
            stop_event=event,
        )
    finally:
        timer.cancel()
    elapsed = time.monotonic() - started

    assert elapsed < 5.0, f"stop should return early, took {elapsed:.2f}s"
    assert result.stopped is True

    pid = _read_pid(pid_file)
    assert pid is not None, "the child never wrote its pid"
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and _alive(pid):
        time.sleep(0.05)
    if _alive(pid):  # pragma: no cover - failure path cleanup
        _kill_group(pid)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


# ---------------------------------------------------------------------------
# pause still never kills
# ---------------------------------------------------------------------------


def test_pause_still_never_kills_the_child(tmp_path, monkeypatch):
    """``pause_event`` keeps its contract: abandoned wait, child still alive."""
    sandbox = Sandbox(tmp_path, monkeypatch)
    pid_file = tmp_path / "pause-pid"
    event, timer = _timed_event()
    started = time.monotonic()
    try:
        result = sandbox.run(
            f"echo $$ > {pid_file}; exec sleep 30",
            shell=True,
            timeout=30,
            pause_event=event,
        )
    finally:
        timer.cancel()
    elapsed = time.monotonic() - started

    assert elapsed < 5.0, f"pause should return early, took {elapsed:.2f}s"
    assert result.paused is True
    assert result.stopped is False
    assert result.timed_out is False
    assert result.exit_code is None

    pid = _read_pid(pid_file)
    assert pid is not None, "the child never wrote its pid"
    try:
        assert _alive(pid), "pause killed the child"
    finally:
        _kill_group(pid)


# ---------------------------------------------------------------------------
# SIGKILL escalation for a SIGTERM-ignoring child
# ---------------------------------------------------------------------------


def test_stop_escalates_to_sigkill_for_a_sigterm_ignoring_child(tmp_path, monkeypatch):
    """SIGTERM is ignored -> SIGKILL after _KILL_GRACE_SECONDS; child gone."""
    from thoughtmachine import host_port

    sandbox = Sandbox(tmp_path, monkeypatch)
    monkeypatch.setattr(host_port, "_KILL_GRACE_SECONDS", 0.2)

    pid_file = tmp_path / "stubborn-pid"
    event, timer = _timed_event()
    started = time.monotonic()
    try:
        result = sandbox.run(
            f"trap '' TERM; echo $$ > {pid_file}; exec sleep 30",
            shell=True,
            timeout=30,
            stop_event=event,
        )
    finally:
        timer.cancel()
    elapsed = time.monotonic() - started

    assert elapsed < 5.0, f"SIGKILL escalation should be quick, took {elapsed:.2f}s"
    assert result.stopped is True
    assert result.paused is False
    assert result.timed_out is False
    assert result.ok is False
    assert result.exit_code is not None

    pid = _read_pid(pid_file)
    assert pid is not None, "the child never wrote its pid"
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and _alive(pid):
        time.sleep(0.05)
    if _alive(pid):  # pragma: no cover - failure path cleanup
        _kill_group(pid)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


# ---------------------------------------------------------------------------
# stop wins over pause
# ---------------------------------------------------------------------------


def test_stop_wins_over_pause(tmp_path, monkeypatch):
    """Both signals raised: the STOP branch wins -- kill, not pause."""
    sandbox = Sandbox(tmp_path, monkeypatch)

    # (1) BOTH events already set BEFORE the call: the first slice check sees
    #     the stop first and takes the kill branch.
    pause_event = threading.Event()
    stop_event = threading.Event()
    pause_event.set()
    stop_event.set()
    started = time.monotonic()
    result = sandbox.run(
        "sleep 30",
        shell=True,
        timeout=30,
        pause_event=pause_event,
        stop_event=stop_event,
    )
    elapsed = time.monotonic() - started

    assert elapsed < 5.0, f"stop should win and return early, took {elapsed:.2f}s"
    assert result.stopped is True
    assert result.paused is False
    assert result.timed_out is False
    assert result.ok is False
    assert result.exit_code is not None

    # (2) both raised at the SAME moment once the child is up: the pid is real,
    #     and a STOP (unlike a pause) must leave it dead.
    pid_file = tmp_path / "stop-wins-pid"
    pause_late = threading.Event()
    stop_late = threading.Event()
    timers = [
        threading.Timer(0.3, pause_late.set),
        threading.Timer(0.3, stop_late.set),
    ]
    for timer in timers:
        timer.start()
    started = time.monotonic()
    try:
        result2 = sandbox.run(
            f"echo $$ > {pid_file}; exec sleep 30",
            shell=True,
            timeout=30,
            pause_event=pause_late,
            stop_event=stop_late,
        )
    finally:
        for timer in timers:
            timer.cancel()
    elapsed2 = time.monotonic() - started

    assert elapsed2 < 5.0, f"stop should win and return early, took {elapsed2:.2f}s"
    assert result2.stopped is True
    assert result2.paused is False
    assert result2.timed_out is False

    pid = _read_pid(pid_file)
    assert pid is not None, "the child never wrote its pid"
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and _alive(pid):
        time.sleep(0.05)
    if _alive(pid):  # pragma: no cover - failure path cleanup
        _kill_group(pid)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


# ---------------------------------------------------------------------------
# the mirror: no hook at all
# ---------------------------------------------------------------------------


def test_no_hook_keeps_the_historical_wait(tmp_path, monkeypatch):
    """Both hooks omitted: a plain run, no stop marker, exit 0."""
    sandbox = Sandbox(tmp_path, monkeypatch)
    result = sandbox.run("echo hi", shell=True, timeout=30)

    assert result.exit_code == 0
    assert "hi" in result.stdout
    assert result.stopped is False
    assert result.paused is False
    assert result.timed_out is False
    assert result.ok is True


# ---------------------------------------------------------------------------
# audit marker
# ---------------------------------------------------------------------------


def test_stopped_post_audit_row_carries_the_stopped_marker(tmp_path, monkeypatch):
    """The stop POST row says ``"stopped": true`` and never ``"paused"``."""
    sandbox = Sandbox(tmp_path, monkeypatch)
    event, timer = _timed_event()
    try:
        result = sandbox.run("sleep 30", shell=True, timeout=30, stop_event=event)
    finally:
        timer.cancel()

    assert result.stopped is True
    posts = sandbox.post_rows()
    assert len(posts) == 1
    row = posts[0]
    assert row["stopped"] is True
    assert "paused" not in row
    assert row["exit_code"] is not None
    assert row["exit_code"] == result.exit_code


# ---------------------------------------------------------------------------
# through host_bash: the STOP signal reaches the port
# ---------------------------------------------------------------------------


def _make_tool(tmp_path, monkeypatch, *, command, ws_id=WS_ID, session_id=SESSION_ID):
    """HostBashTool wired to the tmp vault fixtures + tmp audit log.

    Same wiring as ``_make_tool`` in ``tests/test_host_port_pause_signal.py``.
    """
    from tools.host_bash_tool import HostBashTool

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


@pytest.fixture
def unbound_signals_thread():
    """Guarantee this thread has NO stop/pause binding after every test."""
    from tools import cancellation

    cancellation.bind_stop_event(None)
    cancellation.bind_pause_event(None)
    try:
        yield
    finally:
        cancellation.bind_stop_event(None)
        cancellation.bind_pause_event(None)
        cancellation.unbind()


def test_host_bash_stop_kills_the_command_and_returns_the_stopped_envelope(
    tmp_path, monkeypatch, unbound_signals_thread
):
    """Bound+set stop event -> the command is KILLED and reported 'stopped'."""
    from tools import cancellation
    from tools.host_bash_tool import STOPPED_MESSAGE

    sandbox, tool = _make_tool(tmp_path, monkeypatch, command="sleep 30")
    event, timer = _timed_event()
    cancellation.bind_stop_event(event)
    started = time.monotonic()
    try:
        payload = json.loads(tool.execute())
    finally:
        timer.cancel()
    elapsed = time.monotonic() - started

    assert elapsed < 5.0, f"host_bash should return on stop, took {elapsed:.2f}s"
    assert payload["success"] is False
    assert payload["outcome"] == "stopped"
    assert payload["command"] == "sleep 30"
    assert payload["stdout"] == ""
    assert payload["stderr"] == ""
    assert payload["exit_code"] is not None
    assert payload["permission_level"] == "allow"
    assert payload["message"] == STOPPED_MESSAGE

    records = _tool_audit(sandbox)
    assert len(records) == 1
    assert records[0]["outcome"] == "stopped"
    assert records[0]["reason"] == "stopped by request"
    assert records[0]["command"] == "sleep 30"

    # The port's own POST row for the same run carries the stop marker.
    posts = sandbox.post_rows()
    assert len(posts) == 1
    assert posts[0]["stopped"] is True
    assert "paused" not in posts[0]


def test_host_bash_paused_outcome_is_unchanged(
    tmp_path, monkeypatch, unbound_signals_thread
):
    """A pause still reports 'paused' + PAUSED_MESSAGE and never kills."""
    from tools import cancellation
    from tools.host_bash_tool import PAUSED_MESSAGE

    pid_file = tmp_path / "tool-pause-pid"
    sandbox, tool = _make_tool(
        tmp_path, monkeypatch, command=f"echo $$ > {pid_file}; exec sleep 30"
    )
    event, timer = _timed_event()
    cancellation.bind_pause_event(event)
    started = time.monotonic()
    try:
        payload = json.loads(tool.execute())
    finally:
        timer.cancel()
    elapsed = time.monotonic() - started

    assert elapsed < 5.0, f"host_bash should return on pause, took {elapsed:.2f}s"
    assert payload["outcome"] == "paused"
    assert payload["message"] == PAUSED_MESSAGE
    assert payload["exit_code"] is None
    assert payload["success"] is False

    records = _tool_audit(sandbox)
    assert records[0]["outcome"] == "paused"
    assert records[0]["reason"] == "paused"

    pid = _read_pid(pid_file)
    assert pid is not None, "the child never wrote its pid"
    try:
        assert _alive(pid), "the paused command was killed"
    finally:
        _kill_group(pid)


def test_host_bash_without_any_signal_hook_is_unchanged(
    tmp_path, monkeypatch, unbound_signals_thread
):
    """No stop hook bound: the plain executed path, untouched."""
    sandbox, tool = _make_tool(tmp_path, monkeypatch, command="echo hi")
    payload = json.loads(tool.execute())

    assert payload["success"] is True
    assert payload["outcome"] == "executed"
    assert payload["exit_code"] == 0
    assert "hi" in payload["stdout"]
    assert "message" not in payload
    assert _tool_audit(sandbox)[0]["outcome"] == "allow"


# ---------------------------------------------------------------------------
# the stop binding itself: round-trip, thread-locality, unbind()
# ---------------------------------------------------------------------------


def test_stop_event_binding_round_trips_and_is_thread_local(unbound_signals_thread):
    """bind_stop_event/active_stop_event round-trip, per-thread, dropped by unbind()."""
    from tools import cancellation

    main_event = threading.Event()
    cancellation.bind_stop_event(main_event)
    assert cancellation.active_stop_event() is main_event

    # A binding on ANOTHER thread neither sees nor disturbs this one's.
    seen = {}

    def _probe():
        seen["before"] = cancellation.active_stop_event()
        own = threading.Event()
        cancellation.bind_stop_event(own)
        seen["own"] = cancellation.active_stop_event() is own
        cancellation.bind_stop_event(None)
        seen["after"] = cancellation.active_stop_event()

    thread = threading.Thread(target=_probe, name="stop-binding-probe")
    thread.start()
    thread.join(5.0)
    assert not thread.is_alive(), "the probe thread never finished"
    assert seen == {"before": None, "own": True, "after": None}
    assert cancellation.active_stop_event() is main_event

    # Passing None clears the binding; unbind() drops it as well.
    cancellation.bind_stop_event(None)
    assert cancellation.active_stop_event() is None
    cancellation.bind_stop_event(main_event)
    assert cancellation.active_stop_event() is main_event
    cancellation.unbind()
    assert cancellation.active_stop_event() is None

