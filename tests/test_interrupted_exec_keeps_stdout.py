"""An interrupted exec keeps the output the command had already written (D7).

The bug this file pins
----------------------
``ContainerManager.exec`` returned ``exit_code=None``, ``stdout=""`` and
``stderr=""`` whenever a cancel or a pause ended the wait.  But ``exec_run``
hands its bytes back only when the command ENDS -- and the kill switch (mechanism
C) is what makes it end -- so at exactly that moment the call's buffer holds
everything the command printed before it died.  Reporting ``""`` is not neutral:
it is a CLAIM that the command produced nothing, and it is false for precisely
the command a pause tends to catch (a build in progress, a log tail, a long test
run).  The bytes are the only record of how far it got.

The fix recovers them, bounded by ``_INTERRUPT_OUTPUT_GRACE_SECONDS``, after a
receipt that PROVES death, and the note says the command did not finish -- so
partial output can never be read as the whole run.

What is NOT weakened
--------------------
Absence of evidence stays absence.  With no killable handle, with a kill that
proves nothing, or with an exec thread that RAISED, the payload keeps its empty
strings and says nothing about output: ``None`` is never dressed up as ``""``,
and a failure is never reported as a result with an empty body.  The normal
(non-interrupted) path is byte-for-byte unchanged.

The fakes are modelled on the real thing: a payload exec that BLOCKS and then
returns the bytes it buffered, a kill exec that recognises its own argv shape and
is what releases the payload.  Nothing spawns a process.

Run:  python3 -m pytest tests/test_interrupted_exec_keeps_stdout.py -q
"""

from __future__ import annotations

import json
import re
import threading
import time

import pytest

import infra.container_manager as container_manager
from agent.config.defaults import EXEC_OUTPUT_LIMIT_BYTES
from infra.container_manager import ContainerManager
from tools import cancellation
from tools import container_control

TRUNCATION_NOTICE = "...[output truncated at 100KB]..."
#: What a TERM-killed command reports: 128 + SIGTERM.  The point is that it is a
#: REAL exit code, not the ``None`` the pre-fix path reported.
KILLED_EXIT_CODE = 143


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


def _is_kill(cmd):
    """The kill exec is recognised by argv SHAPE (its source mentions every name)."""

    return cmd[:2] == ["python", "-c"] and "--token" in cmd


def _token_of(exec_kwargs):
    script = exec_kwargs["cmd"][2]
    return re.search(r"TM_EXEC_TOKEN=([A-Za-z0-9_-]+)", script).group(1)


class _Container:
    """A container whose payload BLOCKS until the kill exec ends it.

    ``release_on_kill`` models the truth: the kill is what makes ``exec_run``
    return, and what it returns is the output buffered up to that moment.
    """

    def __init__(
        self,
        stdout=b"step 1: configure\nstep 2: build\n",
        stderr=b"warning: deprecated flag\n",
        exit_code=KILLED_EXIT_CODE,
        kill_receipt=None,
        release_on_kill=True,
        block_seconds=30.0,
        payload_raises=None,
    ):
        self.id = "c1"
        self.name = "c1"
        self.status = "running"
        self.labels = {}
        self.attrs = {"State": {"Status": "running"}}
        self.release = threading.Event()
        self.exec_calls = []
        self.kill_calls = []
        self.stdout = stdout
        self.stderr = stderr
        self.exit_code = exit_code
        self.release_on_kill = release_on_kill
        self.block_seconds = block_seconds
        self.payload_raises = payload_raises
        self.kill_receipt = dict(
            kill_receipt
            if kill_receipt is not None
            else {
                "killed": True,
                "method": "pidfile+tree",
                "pid": 4242,
                "signalled": [4242],
                "final_state": "Z",
                "survivors": [],
                "reaped": False,
                "skipped": [],
            }
        )

    def reload(self):
        return None

    def kill(self):
        self.release.set()

    def remove(self, force=False):
        return None

    def exec_run(self, **kwargs):
        cmd = list(kwargs.get("cmd") or [])
        if _is_kill(cmd):
            self.kill_calls.append(kwargs)
            if self.release_on_kill:
                # A kill that works: the payload's exec returns, carrying what it
                # had already written -- this is the buffer the old code dropped.
                self.release.set()
            receipt = dict(self.kill_receipt)
            receipt["token"] = cmd[cmd.index("--token") + 1]
            return (0, (json.dumps(receipt).encode(), b""))
        self.exec_calls.append(kwargs)
        self.release.wait(self.block_seconds)
        if self.payload_raises is not None:
            raise self.payload_raises
        return (self.exit_code, (self.stdout, self.stderr))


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
    cancellation.unbind()
    cancellation.bind_pause_event(None)
    yield
    cancellation.bind_pause_event(None)
    cancellation.unbind()


def _cancel_after(seconds):
    """A turn token that sets itself *seconds* in, with a named reason."""

    token = threading.Event()

    def _fire():
        token.reason = "stopped_by_operator"
        token.set()

    cancellation.bind_turn_cancel(token)
    threading.Timer(seconds, _fire).start()
    return token


def _pause_after(seconds):
    event = threading.Event()
    cancellation.bind_pause_event(event)
    threading.Timer(seconds, event.set).start()
    return event


def _run(ctr, cm, command="make build", timeout=25):
    started = time.monotonic()
    result = cm.exec("c1", command=command, timeout=timeout)
    elapsed = time.monotonic() - started
    ctr.release.set()
    return result, elapsed


# ---------------------------------------------------------------------------
# (a) the fix: the bytes the command wrote before it died come back
# ---------------------------------------------------------------------------


def test_the_output_the_command_had_already_written_survives_the_interrupt(tmp_path):
    """``stdout=""`` is a claim; the buffer holds the truth, so report it."""

    ctr = _Container()
    cm = _make_manager(ctr, tmp_path)
    _cancel_after(0.2)

    result, elapsed = _run(ctr, cm)

    assert result["status"] == "interrupted"
    assert result["interrupted"] is True
    assert result["stdout"] == "step 1: configure\nstep 2: build\n", (
        "the output the command had already produced was thrown away"
    )
    assert result["stderr"] == "warning: deprecated flag\n"
    assert result["exit_code"] == KILLED_EXIT_CODE, (
        "the kill's exit code is real evidence; ``None`` was the pre-fix value"
    )
    # Still an interrupt, still the same shape, still prompt.
    assert result["kill"]["killed"] is True
    assert result["exec"] == "container_exec"
    assert elapsed < 5.0


def test_a_pause_keeps_the_output_too(tmp_path):
    """Pause and cancel share one payload; the recovered output is in both."""

    ctr = _Container(stdout=b"iteration 1/100\n")
    cm = _make_manager(ctr, tmp_path)
    _pause_after(0.2)

    result, elapsed = _run(ctr, cm)

    assert result["reason"] == "paused"
    assert result["stdout"] == "iteration 1/100\n"
    assert result["exit_code"] == KILLED_EXIT_CODE
    assert elapsed < 5.0


def test_the_note_says_the_command_did_not_finish(tmp_path):
    """Partial output must never be readable as the whole run."""

    ctr = _Container()
    cm = _make_manager(ctr, tmp_path)
    _cancel_after(0.2)

    result, _elapsed = _run(ctr, cm)

    note = result["note"]
    assert "WAS killed" in note
    assert "NOT killed" not in note
    assert "up to the kill is attached" in note
    assert "did NOT finish" in note
    assert f"exit_code={KILLED_EXIT_CODE}" in note


def test_a_huge_partial_output_is_truncated_like_a_normal_result(tmp_path):
    """Recovered bytes go through the same 100KB gate: no unbounded payload."""

    big = "".join(f"line {index}\n" for index in range(20000)).encode()
    assert len(big) > EXEC_OUTPUT_LIMIT_BYTES

    ctr = _Container(stdout=big, stderr=b"")
    cm = _make_manager(ctr, tmp_path)
    _cancel_after(0.2)

    result, _elapsed = _run(ctr, cm)

    assert result["stdout"].startswith("line 0\n")
    assert result["stdout"].endswith(TRUNCATION_NOTICE)
    assert len(result["stdout"].encode()) <= EXEC_OUTPUT_LIMIT_BYTES + len(
        TRUNCATION_NOTICE
    ) + 8
    assert result["stderr"] == ""


# ---------------------------------------------------------------------------
# (b) what must NOT change: no evidence is still reported as no evidence
# ---------------------------------------------------------------------------


def test_a_kill_that_proves_nothing_yields_no_output(tmp_path):
    """Death unproven => no reason to believe the call is coming back.

    The grace is only spent when a receipt says the command is dead; a kill that
    survived its own deadline must not buy the pause path an extra wait.
    """

    ctr = _Container(
        kill_receipt={
            "killed": False,
            "method": "pidfile+tree",
            "reason": "deadline exceeded after 5.0s",
        },
        release_on_kill=True,
    )
    cm = _make_manager(ctr, tmp_path)
    _cancel_after(0.2)

    result, elapsed = _run(ctr, cm)

    assert result["kill"]["killed"] is False
    assert result["stdout"] == ""
    assert result["stderr"] == ""
    assert result["exit_code"] is None
    assert "attached" not in result["note"]
    assert "may still be running" in result["note"]
    assert elapsed < 3.0, "the output grace was spent without proof of death"


def test_no_killable_handle_yields_no_output_and_says_so(tmp_path, monkeypatch):
    """The unwrappable payload keeps the original honest shape: no ``kill`` key."""

    def _boom(_token, _cmd):
        raise RuntimeError("wrapper could not be rendered")

    monkeypatch.setattr(container_manager, "_render_exec_wrapper", _boom)
    ctr = _Container()
    cm = _make_manager(ctr, tmp_path)
    _cancel_after(0.2)

    result, elapsed = _run(ctr, cm)

    assert "kill" not in result
    assert ctr.kill_calls == []
    assert result["stdout"] == ""
    assert result["exit_code"] is None
    assert "NOT killed" in result["note"]
    assert "attached" not in result["note"]
    assert elapsed < 5.0


def test_an_exec_that_raised_is_not_dressed_up_as_output(tmp_path):
    """A dead container is a FAILURE, not a command that happened to print nothing."""

    ctr = _Container(payload_raises=RuntimeError("container is not running"))
    cm = _make_manager(ctr, tmp_path)
    _cancel_after(0.2)

    result, _elapsed = _run(ctr, cm)

    assert result["status"] == "interrupted"
    assert result["kill"]["killed"] is True
    assert result["stdout"] == ""
    assert result["stderr"] == ""
    assert result["exit_code"] is None
    assert "attached" not in result["note"]


# ---------------------------------------------------------------------------
# (c) the normal path is untouched, and the tool surface carries the bytes
# ---------------------------------------------------------------------------


def test_the_normal_path_is_unchanged(tmp_path):
    """No interrupt: the command's own exit code and output, no kill key."""

    ctr = _Container(stdout=b"all good\n", stderr=b"", exit_code=0)
    cm = _make_manager(ctr, tmp_path)
    _run_started = threading.Timer(0.05, ctr.release.set)
    _run_started.start()

    result = cm.exec("c1", command="make build", timeout=25)

    assert result == {"stdout": "all good\n", "stderr": "", "exit_code": 0}
    assert ctr.kill_calls == []


def test_the_container_exec_tool_surfaces_the_partial_output(tmp_path, monkeypatch):
    """The tool must not blank what the manager recovered (it used to be ``""``)."""

    ctr = _Container(stdout=b"half the log\n", stderr=b"", exit_code=KILLED_EXIT_CODE)
    cm = _make_manager(ctr, tmp_path)
    monkeypatch.setattr(
        container_control.ContainerExecTool, "_make_manager", lambda self: cm
    )
    _cancel_after(0.2)

    tool = container_control.ContainerExecTool(container_id="c1", command="make build")
    payload = json.loads(tool.execute())
    ctr.release.set()

    assert payload["status"] == "interrupted"
    assert payload["interrupted"] is True
    assert payload["stdout"] == "half the log\n"
    assert payload["exit_code"] == KILLED_EXIT_CODE
    assert payload["kill"]["killed"] is True
