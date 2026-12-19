"""Tests for interrupting a container/code-execution WAIT (Stop button).

``ContainerManager.exec`` used to wait on its daemon exec thread with a SINGLE
``thread.join(timeout)``, so a Stop pressed mid-command could not be honoured
until the timeout expired.  It now waits in 0.5 s slices and polls the current
turn's cancellation token between them.

What these tests pin:
  * an interrupted wait returns an ``interrupted`` payload quickly instead of
    blocking for the whole timeout;
  * it KILLS the in-container payload through the token the launch wrapper
    recorded (mechanism C, ``infra/container_exec_kill.py``) and reports the
    kill receipt, but it still does NOT kill or drop the CONTAINER -- a dead
    command is not a dead container;
  * a payload with no killable handle reports NO ``kill`` key at all, and a
    failed kill is reported (``killed: false`` + named reason) instead of
    raising into the pause path.
  * the timeout path is unchanged (still kills + drops + raises TimeoutError);
  * the normal path is unchanged;
  * the Stop button (``WebAgentBridge._interrupt_agent_turn``) sets the main
    agent's published turn token, and is a no-op when no turn is running.
"""

from __future__ import annotations

_WS = "ws-test"

import json
import re
import threading
import time
from types import SimpleNamespace

import pytest

import infra.container_manager as container_manager
from infra.container_exec_kill import KILL_DEADLINE_SECONDS as _KILL_DEADLINE
from infra.container_exec_kill import TERM_GRACE_SECONDS as _TERM_GRACE
from infra.container_manager import ContainerManager
from tools import cancellation
from web_ui.backend.bridge import WebAgentBridge


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


#: The kill exec is recognised by this argv SHAPE (mechanism C's CLI).  It cannot
#: be recognised by a marker string: the source is shipped as the code argument,
#: so the file's own prose mentions every name the marker could look for.
def _is_kill(cmd):
    return cmd[:2] == ["python", "-c"] and "--token" in cmd


#: The caller-side budget the kill exec must be held to, DERIVED from the killer's
#: own numbers: its worst case is TERM grace (2 s) plus a KILL pass that may spend
#: its whole 5 s deadline, plus the exec round trip.  The kill deadline ALONE
#: would mask the escalation path entirely (2 + 5 = 7 > 5).
_KILL_EXEC_BUDGET = _TERM_GRACE + _KILL_DEADLINE + 2.0


def _token_of(exec_kwargs):
    """The token the launch wrapper exported, read out of its script text."""
    script = exec_kwargs["cmd"][2]
    return re.search(r"TM_EXEC_TOKEN=([A-Za-z0-9_-]+)", script).group(1)


class _BlockingContainer:
    """A container whose PAYLOAD ``exec_run`` blocks until *release* is set.

    The KILL exec is answered immediately from ``kill_receipt`` instead -- in the
    real system it is a second, deadline-bounded exec -- UNLESS
    *kill_never_returns* models a daemon that never answers at all.
    """

    def __init__(self, container_id="c1", block_seconds=30.0, kill_receipt=None,
                 kill_raises=None, kill_never_returns=False,
                 kill_delay_seconds=0.0):
        self.id = container_id
        self.name = container_id
        self.status = "running"
        self.labels = {}
        self.attrs = {"State": {"Status": "running"}}
        self.release = threading.Event()
        self.block_seconds = block_seconds
        self.killed = False
        self.exec_calls = []
        self.kill_calls = []
        self.kill_raises = kill_raises
        self.kill_never_returns = kill_never_returns
        self.kill_delay_seconds = kill_delay_seconds
        self.kill_release = threading.Event()
        self.kill_receipt = dict(kill_receipt or {
            "killed": True,
            "method": "pidfile+tree",
            "pid": 4242,
            "signalled": [4242],
            "final_state": "Z",
            "survivors": [],
            "reaped": False,
        })

    def reload(self):
        return None

    def kill(self):
        self.killed = True
        self.release.set()

    def remove(self, force=False):
        return None

    def exec_run(self, **kwargs):
        cmd = list(kwargs.get("cmd") or [])
        if _is_kill(cmd):
            self.kill_calls.append(kwargs)
            if self.kill_never_returns:
                # A daemon that never answers: the kill is issued and no receipt
                # ever comes back.  Released on teardown so the stranded killer
                # thread does not outlive the test.
                self.kill_release.wait()
                return (0, (b"", b""))
            if self.kill_delay_seconds:
                # A kill that genuinely needs the ESCALATE pass: it answers, but
                # only after the killer's own TERM grace + KILL budget.
                time.sleep(self.kill_delay_seconds)
            if self.kill_raises is not None:
                raise self.kill_raises
            receipt = dict(self.kill_receipt)
            receipt["token"] = cmd[cmd.index("--token") + 1]
            return (0, (json.dumps(receipt).encode(), b""))
        self.exec_calls.append(kwargs)
        self.release.wait(self.block_seconds)
        return (0, (b"out", b"err"))


class _Containers:
    def __init__(self, container):
        self._container = container

    def get(self, container_id):
        return self._container

    def list(self, all=False, filters=None):
        return []


class _Client:
    def __init__(self, container):
        self.containers = _Containers(container)

    def ping(self):
        return True


def _make_manager(container, tmp_path):
    cm = ContainerManager.__new__(ContainerManager)
    cm.workspace_path = str(tmp_path)
    cm.image = "agent-executor"
    cm.network = "none"
    cm.mem_limit = "1g"
    cm.cpu_quota = 100000
    cm.session_id = "s1"
    cm.workspace_id = "ws-1"
    cm.session_permissions = {}
    cm._session_config = {}
    cm._containers = {}
    cm.client = _Client(container)
    cm.vault_root = str(tmp_path)
    cm.container_notes = {}
    cm.max_containers = 10
    cm.workspace_config = {}
    cm.dockerfile_path = None
    # Neutralise the guards that are not under test here.
    cm._agent_access_denial = lambda lifecycle_class: None
    cm.class_of = lambda ctr: "ephemeral"
    cm._check_exec_drift = lambda ctr, cid: ("allow", None)
    cm._exceeds_disk_quota = lambda ctr, mb: False
    cm._append_usage_log = lambda *a, **k: None
    cm.dropped = []
    cm._drop_container = lambda cid: cm.dropped.append(cid)
    return cm


@pytest.fixture(autouse=True)
def _clean_token():
    # ``unbind()`` drops the turn token AND the pause reference; the explicit
    # pause clear is stated anyway so a leak can never survive a refactor.
    cancellation.unbind()
    cancellation.bind_pause_event(None)
    yield
    cancellation.bind_pause_event(None)
    cancellation.unbind()


# ---------------------------------------------------------------------------
# ContainerManager.exec — chunked, interruptible wait
# ---------------------------------------------------------------------------


def _run_with_cancel(ctr, cm, command="sleep 30", timeout=25, delay=0.2):
    """Run an exec that cancels itself *delay* seconds in; return (result, elapsed)."""
    token = threading.Event()
    cancellation.bind_turn_cancel(token)
    threading.Timer(delay, lambda: (setattr(token, "reason", "stopped_by_operator"),
                                    token.set())).start()
    started = time.monotonic()
    result = cm.exec("c1", command=command, timeout=timeout)
    elapsed = time.monotonic() - started
    ctr.release.set()
    return result, elapsed


def test_interrupted_wait_kills_the_payload_and_returns_promptly(tmp_path):
    """F3 PIN, FLIPPED (mechanism C).

    The OLD contract pinned here was: "we stopped waiting, the process was NOT
    killed" -- a pause that only stops listening is a control degrading into a
    different control (charter F3).  The launch wrapper now records the payload's
    pid under a per-exec token, so an interrupt KILLS that pid through a second
    exec and reports the receipt.  What did NOT change: the CONTAINER is not
    killed and not dropped -- one dead command is not a dead container.
    """
    ctr = _BlockingContainer(block_seconds=30.0)
    cm = _make_manager(ctr, tmp_path)

    result, elapsed = _run_with_cancel(ctr, cm)

    assert result["status"] == "interrupted"
    assert result["interrupted"] is True
    assert result["reason"] == "stopped_by_operator"
    assert result["exec"] == "container_exec"
    assert result["container_id"] == "c1"
    assert result["command"] == "sleep 30"
    assert result["exit_code"] is None
    # The note now says what actually happened, and the receipt proves it.
    assert "NOT killed" not in result["note"]
    assert "WAS killed" in result["note"]
    assert result["kill"]["killed"] is True
    # One kill exec, in the SAME container, aimed at the launch wrapper's token.
    assert len(ctr.kill_calls) == 1
    _kill_cmd = ctr.kill_calls[0]["cmd"]
    assert _kill_cmd[:2] == ["python", "-c"]
    assert _kill_cmd[3:] == ["--token", _token_of(ctr.exec_calls[0])]
    # The killer travels as SOURCE (the container has no worktree to import from).
    source = _kill_cmd[2]
    compile(source, "<remote>", "exec")
    assert not re.search(r"^\s*(from|import)\s+infra\b", source, re.MULTILINE)
    # One argv element, not a shell string: the source arrives unquoted.
    assert source.count("\n") > 100
    # Quick: nowhere near the 25 s timeout, and no CONTAINER kill / drop.
    assert elapsed < 5.0
    assert ctr.killed is False
    assert cm.dropped == []


def test_paused_wait_kills_the_payload_and_returns_promptly(tmp_path):
    """A worker PAUSE must abandon the wait, with its own reason string.

    Pause is not a cancel: the turn is meant to CONCLUDE (reading mode).  But a
    tool blocked here would sit out the whole timeout first, so the conclusion
    could never start.  Same payload shape as the cancel path, different
    ``reason`` so callers and tests can tell the two apart.
    """
    ctr = _BlockingContainer(block_seconds=30.0)
    cm = _make_manager(ctr, tmp_path)
    pause_event = threading.Event()
    cancellation.bind_pause_event(pause_event)

    threading.Timer(0.2, pause_event.set).start()
    started = time.monotonic()
    result = cm.exec("c1", command="sleep 30", timeout=25)
    elapsed = time.monotonic() - started
    ctr.release.set()

    assert result["status"] == "interrupted"
    assert result["interrupted"] is True
    assert result["reason"] == "paused"
    assert result["exec"] == "container_exec"
    assert result["container_id"] == "c1"
    assert result["command"] == "sleep 30"
    assert result["exit_code"] is None
    # F3 PIN, FLIPPED (mechanism C): the pause now KILLS the payload instead of
    # reporting that it merely stopped waiting (the old "NOT killed" contract).
    assert "NOT killed" not in result["note"]
    assert "WAS killed" in result["note"]
    assert result["kill"]["killed"] is True
    assert len(ctr.kill_calls) == 1
    _kill_cmd = ctr.kill_calls[0]["cmd"]
    assert _kill_cmd[:2] == ["python", "-c"]
    assert _kill_cmd[3:] == ["--token", _token_of(ctr.exec_calls[0])]
    compile(_kill_cmd[2], "<remote>", "exec")
    # Quick: nowhere near the 25 s timeout, and no CONTAINER kill / drop.
    assert elapsed < 5.0
    assert ctr.killed is False
    assert cm.dropped == []


def test_uninterrupted_wait_returns_normal_result(tmp_path):
    ctr = _BlockingContainer(block_seconds=0.01)
    cm = _make_manager(ctr, tmp_path)

    result = cm.exec("c1", command="echo hi", timeout=5)

    assert result == {"stdout": "out", "stderr": "err", "exit_code": 0}


def test_timeout_path_still_kills_and_drops(tmp_path):
    """The timeout contract is untouched by the chunked wait."""
    ctr = _BlockingContainer(block_seconds=30.0)
    cm = _make_manager(ctr, tmp_path)

    started = time.monotonic()
    with pytest.raises(TimeoutError):
        cm.exec("c1", command="sleep 30", timeout=0.6)
    ctr.release.set()

    assert time.monotonic() - started < 5.0
    assert ctr.killed is True
    assert cm.dropped == ["c1"]


def test_launch_wraps_the_payload_behind_a_token_pidfile(tmp_path):
    """Mechanism C's launch shape: pidfile write, exported token, then ``exec "$@"``.

    The payload must reach the process BYTE-FOR-BYTE (no re-quoting by us), and
    the wrapper must stay plain POSIX sh -- dash runs it as-is.
    """
    ctr = _BlockingContainer(block_seconds=0.01)
    cm = _make_manager(ctr, tmp_path)

    cm.exec("c1", command="echo hi", timeout=5)

    assert len(ctr.exec_calls) == 1
    cmd = ctr.exec_calls[0]["cmd"]
    token = _token_of(ctr.exec_calls[0])
    assert cmd[0] == "/bin/sh" and cmd[1] == "-c"
    assert f"/tmp/.tm-exec-{token}.pid" in cmd[2]
    assert 'exec "$@"' in cmd[2]
    assert cmd[3] == "tm-exec"
    assert cmd[4:] == ["/bin/sh", "-c", "echo hi"]


def test_tokens_are_fresh_per_exec_and_never_retained(tmp_path):
    """The token is a FRAME local: no module global, no manager attribute.

    The authority to kill a pid must not outlive the call that owns it, so a
    second exec gets a second token and nothing outside ``exec`` holds either.
    """
    ctr = _BlockingContainer(block_seconds=0.01)
    cm = _make_manager(ctr, tmp_path)

    cm.exec("c1", command="echo one", timeout=5)
    cm.exec("c1", command="echo two", timeout=5)

    first, second = (_token_of(call) for call in ctr.exec_calls)
    assert first != second
    for token in (first, second):
        assert [n for n, v in vars(cm).items() if isinstance(v, str) and token in v] == []
        assert [n for n, v in vars(container_manager).items()
                if isinstance(v, str) and token in v] == []


def test_kill_failure_does_not_propagate_and_is_reported(tmp_path):
    """A pause must not fail because the kill did: report, never raise."""
    ctr = _BlockingContainer(block_seconds=30.0,
                             kill_raises=RuntimeError("no python in container"))
    cm = _make_manager(ctr, tmp_path)

    result, elapsed = _run_with_cancel(ctr, cm)

    assert result["status"] == "interrupted"
    assert result["kill"]["killed"] is False
    assert result["kill"]["reason"] == (
        "kill_failed: RuntimeError: no python in container"
    )
    assert "death was NOT confirmed" in result["note"]
    assert elapsed < 5.0
    assert cm.dropped == []


def test_escalated_kill_is_observed_not_masked_as_a_deadline(tmp_path):
    """THE PIN FOR THE NUMBER: an escalated kill must be OBSERVED, not timed out.

    The killer's own worst case is TERM grace (2 s) plus a KILL pass that may
    spend its whole deadline (5 s), so a kill that needs the escalate-and-SIGKILL
    pass -- precisely the obstinate child F3 exists for -- answers at up to ~7 s.
    A caller budget of ``KILL_DEADLINE_SECONDS`` alone (5 s) would therefore turn
    EVERY escalated kill into ``deadline exceeded``: a receipt that
    systematically under-reports the kills that matter is a control that cannot
    do its job.  Here the kill exec answers truthfully after ~6 s -- inside the
    killer's own 7 s worst case, outside a 5 s caller budget -- so the budget
    must be the killer's worst case plus the round trip, and this is the test
    that says so.
    """
    ctr = _BlockingContainer(block_seconds=30.0, kill_delay_seconds=6.0)
    cm = _make_manager(ctr, tmp_path)

    result, elapsed = _run_with_cancel(ctr, cm)

    receipt = result["kill"]
    # The REAL receipt, not a deadline: killed, with the evidence that says so.
    assert receipt["killed"] is True, receipt
    assert "reason" not in receipt, receipt
    assert receipt["survivors"] == []
    assert receipt["token"] == _token_of(ctr.exec_calls[0])
    assert "WAS killed" in result["note"]
    assert elapsed < _KILL_EXEC_BUDGET + 1.0, elapsed
    assert ctr.killed is False
    assert cm.dropped == []


def test_kill_exec_deadline_is_a_receipt_not_a_hang(tmp_path):
    """THE PIN: a kill exec that never answers must not become the pause's hang.

    ``_interrupt`` calls ``_kill_exec`` INLINE on the return path, so pause
    latency inherits the killer's budget.  ``exec_run`` has no timeout parameter
    in the SDK, so with the wait unbounded a daemon that never answers makes the
    PAUSE itself unbounded -- the exact failure F3 exists to prevent.  The
    deadline is a RECEIPT, and it makes no claim it cannot support: no
    ``survivors`` key at all, because an empty survivor list would assert that
    nothing survived and a deadline is precisely the case where there is no
    evidence.
    """
    ctr = _BlockingContainer(block_seconds=30.0, kill_never_returns=True)
    cm = _make_manager(ctr, tmp_path)

    try:
        result, elapsed = _run_with_cancel(ctr, cm)
    finally:
        # Release the stranded killer thread; the deadline leaks it by design.
        ctr.kill_release.set()

    receipt = result["kill"]
    assert result["status"] == "interrupted"
    assert result["reason"] == "stopped_by_operator"
    # BOUNDED: the caller budget plus at most one 0.5 s poll slice and slack.
    # Before the deadline existed this line was unreachable -- the exec never
    # returned and neither did the pause.
    assert elapsed < _KILL_EXEC_BUDGET + 1.0, elapsed
    assert receipt["killed"] is False
    assert receipt["reason"].startswith("deadline exceeded")
    # The handle is still reported: we know WHAT we failed to kill.
    assert receipt["method"] == "pidfile+tree"
    assert receipt["token"] == _token_of(ctr.exec_calls[0])
    # THE DISCIPLINE: absence, not ``[]`` and not ``None``.
    assert "survivors" not in receipt
    assert "death was NOT confirmed" in result["note"]
    # A deadline is a receipt, not an escalation: one kill exec, no container kill.
    assert len(ctr.kill_calls) == 1
    assert ctr.killed is False
    assert cm.dropped == []


def test_interrupted_exec_without_a_wrapper_has_no_kill_key(monkeypatch, tmp_path):
    """No handle means NO ``kill`` key -- the absence is the honest signal."""
    def _boom(token, argv):
        raise RuntimeError("wrapper unavailable")

    monkeypatch.setattr(container_manager, "_render_exec_wrapper", _boom)
    ctr = _BlockingContainer(block_seconds=30.0)
    cm = _make_manager(ctr, tmp_path)

    result, elapsed = _run_with_cancel(ctr, cm)

    assert "kill" not in result
    assert "NOT killed" in result["note"]
    assert "no killable handle" in result["note"]
    # Nothing was wrapped on the way in either, and nothing was killed.
    assert ctr.exec_calls[0]["cmd"] == ["/bin/sh", "-c", "sleep 30"]
    assert ctr.kill_calls == []
    assert elapsed < 5.0


# ---------------------------------------------------------------------------
# Stop button — WebAgentBridge._interrupt_agent_turn
# ---------------------------------------------------------------------------


def test_bridge_sets_the_main_agent_turn_token():
    event = threading.Event()
    bridge = WebAgentBridge.__new__(WebAgentBridge)
    bridge._agent = SimpleNamespace(_turn_cancel_event=event)

    assert bridge._interrupt_agent_turn() is True
    assert event.is_set() is True
    assert event.reason == "stopped_by_operator"


def test_bridge_is_noop_when_no_turn_is_running():
    bridge = WebAgentBridge.__new__(WebAgentBridge)
    bridge._agent = SimpleNamespace(_turn_cancel_event=None)
    assert bridge._interrupt_agent_turn() is False

    bridge._agent = None
    assert bridge._interrupt_agent_turn() is False

    bridge_no_agent = WebAgentBridge.__new__(WebAgentBridge)
    assert bridge_no_agent._interrupt_agent_turn() is False


# ---------------------------------------------------------------------------
# DockerCodeRunner surfaces the interrupted payload
# ---------------------------------------------------------------------------


def test_docker_code_runner_surfaces_interrupted_payload(monkeypatch, tmp_path):
    import json

    import tools.docker_code_runner as dcr

    class _Manager:
        def __init__(self, **kwargs):
            pass

        def start(self, **kwargs):
            return {"id": "c9", "status": "created"}

        def exec(self, container_id, **kwargs):
            return {
                "status": "interrupted",
                "interrupted": True,
                "reason": "stopped_by_operator",
                "exec": "container_exec",
                "container_id": container_id,
                "command": kwargs.get("command"),
                "elapsed": 0.5,
                "exit_code": None,
                "stdout": "",
                "stderr": "",
                "note": "Stopped WAITING ... NOT killed",
            }

        def stop(self, container_id):
            return None

        def remove(self, container_id):
            return None

    monkeypatch.setattr(dcr, "DOCKER_AVAILABLE", True)
    monkeypatch.setattr(dcr, "ContainerManager", lambda **kwargs: _Manager())
    monkeypatch.setattr(dcr, "audit_event", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(dcr.DockerCodeRunner, "_resolve_registry_workspace",
                        lambda self: str(tmp_path))

    runner = dcr.DockerCodeRunner(command="echo hi")
    payload = runner.execute()

    assert '"status": "interrupted"' in payload
    assert '"interrupted": true' in payload
    assert '"exit_code": null' in payload
    assert "stopped_by_operator" in payload


# ---------------------------------------------------------------------------
# Worker direction -- the tool loop BINDS the worker's own PAUSE level
# ---------------------------------------------------------------------------


class _NullStateBridge:
    """Keep the loop's presenter lazy-init out of the test (same stand-in as
    ``tests/test_worker_pause_midturn_cooperative.py``)."""

    context_length = 0


def _unstarted_worker(tmp_path):
    """A REAL ``WorkerThread`` that is never ``start()``ed (house pattern)."""
    from tools.workspace.worker_thread import WorkerThread

    return WorkerThread(workspace_id=_WS, 
        name="test-worker-pause-binding",
        definition={"name": "test-worker-pause-binding",
                    "system_prompt": "You are a test worker."},
        agent_config={},
        workspace_dir=tmp_path,
        session_id="sess-pause-binding",
        container_manager=None,
        max_container_count=4,
        max_token_usage=None,
        max_runtime_s=None,
    )


def test_worker_tool_loop_binds_the_pause_event(tmp_path):
    """THE PIN: the tool thread must SEE the worker's PAUSE level.

    Without this binding ``pause_requested()`` is False inside every tool on the
    worker's thread, so an in-flight container exec can never notice a pause --
    it waits out its full timeout instead.
    """
    thread = _unstarted_worker(tmp_path)
    thread._state_bridge = _NullStateBridge()
    thread._publish_event = lambda etype, data: None
    seen = {}

    class _Agent:
        def process_query(self, query):
            seen["start"] = cancellation.pause_requested()
            thread.pause()
            seen["paused"] = cancellation.pause_requested()
            thread.resume()
            seen["resumed"] = cancellation.pause_requested()
            thread.pause()
            seen["paused_again"] = cancellation.pause_requested()
            yield {"type": "assistant_message", "content": "working on it..."}
            yield {"type": "agent_responded", "content": "done",
                   "status": "success", "confidence": "high"}

        def enter_reading_mode(self, reason="pause"):
            return None

        def leave_reading_mode(self, reason="pause"):
            return None

        def request_pause(self):
            return None

    thread._agent = _Agent()

    thread._run_tool_loop("do the thing")

    assert seen["start"] is False, seen
    assert seen["paused"] is True, seen
    assert seen["resumed"] is False, seen
    assert seen["paused_again"] is True, seen

    # Turn end DROPS the reference -- even though the event itself is still set
    # (it belongs to the worker, not to the turn).
    assert thread._pause_event.is_set() is True
    assert cancellation.pause_requested() is False


def test_a_bound_stop_is_reported_as_stop_not_turn_cancelled(tmp_path):
    """A Stop reported here says ``stop``, not ``turn_cancelled``.

    On a worker tool thread the SAME ``_turn_cancel`` event is bound as BOTH the
    turn cancel and the stop (``bind_turn_cancel(token)`` +
    ``bind_stop_event(token)``), so the ``_is_interrupted()`` branch of the poll
    loop carries a Stop.  The ACTION is unchanged -- the wait is abandoned and
    the payload killed -- but the NAME must be the signal that arrived.
    """
    ctr = _BlockingContainer(block_seconds=30.0)
    cm = _make_manager(ctr, tmp_path)
    token = threading.Event()
    cancellation.bind_turn_cancel(token)
    cancellation.bind_stop_event(token)

    threading.Timer(0.2, token.set).start()
    started = time.monotonic()
    result = cm.exec("c1", command="sleep 30", timeout=25)
    elapsed = time.monotonic() - started
    ctr.release.set()

    assert result["status"] == "interrupted"
    assert result["interrupted"] is True
    assert result["reason"] == "stop"
    # Same consequence as any other interrupt: the payload is killed ...
    assert result["kill"]["killed"] is True
    assert len(ctr.kill_calls) == 1
    # ... and the CONTAINER is still not killed and not dropped.
    assert elapsed < 5.0
    assert ctr.killed is False
    assert cm.dropped == []
