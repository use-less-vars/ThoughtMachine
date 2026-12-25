"""Contract tests for ``host_run_async()`` / ``HostRunHandle`` (the O3 door).

``host_run_async`` is ``host_run``'s twin for a child that must outlive the
call: it runs the SAME fixed-order pre-spawn checks (grain vocabulary, identity
present, identity consistency, the operator kill switch, the effective grant,
the ``client_type`` gate for the ``mcp`` grain, credential-shaped caller env,
cwd containment, argv typing), writes the PRE audit row first and refuses when
that row cannot be written, spawns with ``start_new_session=True``, and hands
back a :class:`HostRunHandle` exposing the child's live stdio streams so a
stdio MCP client can drive its JSON lines over them.

Isolation mirrors ``tests/test_host_port.py``: every filesystem write goes
under ``tmp_path``, the vault is redirected with ``THOUGHTMACHINE_VAULT_ROOT``
and ``SessionRegistry.get_default`` is stubbed, so no real registry or vault
state is read.
"""

from __future__ import annotations

import json
import pathlib
import shutil
import sys
import time

import pytest

from thoughtmachine.host_port import (
    AUTHORIZED_VALUES,
    TIMEOUT_EXIT_CODE,
    HostRunHandle,
    HostRunResult,
    host_run_async,
)

from session.session_registry import SessionRegistry

AUDIT_FILENAME = "host_port_audit.jsonl"
WS_ID = "ws-async"
SESSION_ID = "session-of-async"
OTHER_WS_ID = "ws-other"
OTHER_SESSION_ID = "session-of-other"

#: PRE line fields, exactly as the sync contract lists them.
PRE_FIELDS = {
    "timestamp",
    "event",
    "workspace_id",
    "session_id",
    "grain",
    "argv",
    "shell",
    "timeout",
    "cwd",
    "decision",
    "credential_inject",
    "stripped_env_keys",
    "credential_ref",
    # R1-2: the declared credential NAMES, beside credential_ref, names only.
    "credential_names",
    "credential_key_names",
}

#: POST line fields, exactly as the sync contract lists them.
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

_DEFAULT_CONFIG = object()


class _StubRegistry:
    """Minimal stand-in for :class:`SessionRegistry` (only ``get`` is used)."""

    def __init__(self, entries):
        self._entries = entries

    def get(self, session_id):
        return self._entries.get(session_id)

    def get_all(self):
        return dict(self._entries)


class Sandbox:
    """Hermetic vault + workspace + session registry for one async call."""

    def __init__(
        self,
        tmp_path,
        monkeypatch,
        *,
        workspace_id=WS_ID,
        config=_DEFAULT_CONFIG,
    ):
        self.tmp_path = pathlib.Path(tmp_path)
        self.vault = self.tmp_path / "vault"
        self.ws_root = self.tmp_path / "ws_root"
        self.audit_dir = self.tmp_path / "audit"
        self.workspace_id = workspace_id
        self.session_id = SESSION_ID
        self._monkeypatch = monkeypatch

        self.ws_root.mkdir(parents=True, exist_ok=True)
        self.audit_dir.mkdir(parents=True, exist_ok=True)

        monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(self.vault))
        monkeypatch.delenv("HOST_PORT_AUDIT_DIR", raising=False)

        self.config_path = self.vault / "workspaces" / workspace_id / "config.json"
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        if config is _DEFAULT_CONFIG:
            config = {"allow_host_resources": True, "root": str(self.ws_root)}
        self.set_config(config)

        entries = {
            SESSION_ID: {"session_id": SESSION_ID, "workspace_id": workspace_id},
            OTHER_SESSION_ID: {
                "session_id": OTHER_SESSION_ID,
                "workspace_id": OTHER_WS_ID,
            },
        }
        entries_ref = dict(entries)
        monkeypatch.setattr(
            SessionRegistry,
            "get_default",
            classmethod(lambda cls: _StubRegistry(entries_ref)),
            raising=True,
        )

    def set_config(self, payload):
        """Rewrite ``config.json``; ``None`` means no config file at all."""
        if payload is None:
            if self.config_path.exists():
                self.config_path.unlink()
            return self.config_path
        raw = payload if isinstance(payload, str) else json.dumps(payload)
        self.config_path.write_text(raw, encoding="utf-8")
        return self.config_path

    def kwargs(self, **overrides):
        """Baseline, fully-permitted ``host_run_async`` keyword arguments."""
        base = {
            "workspace_id": self.workspace_id,
            "session_id": self.session_id,
            "grain": "host_bash",
            "effective_permissions": {"host_bash": "allow"},
            "audit_dir": self.audit_dir,
            "cwd": str(self.ws_root),
            "timeout": 10,
        }
        base.update(overrides)
        return base

    def spawn(self, command, **overrides):
        return host_run_async(command, **self.kwargs(**overrides))

    @property
    def audit_path(self):
        return self.audit_dir / AUDIT_FILENAME

    def audit_lines(self):
        if not self.audit_path.exists():
            return []
        text = self.audit_path.read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines() if line.strip()]


@pytest.fixture
def permitted(tmp_path, monkeypatch):
    """A workspace in which ``host_run_async`` is fully permitted."""
    return Sandbox(tmp_path, monkeypatch)


def _noop():
    """A command that does nothing and exits 0."""
    return [sys.executable or "python3", "-c", "pass"]


def _sleeper(seconds=30):
    return [sys.executable or "python3", "-c", f"import time; time.sleep({seconds})"]


def _forbid_spawn(monkeypatch):
    """Replace ``subprocess.Popen`` with a recorder that must stay empty."""
    import subprocess

    calls = []

    def _explode(*args, **kwargs):
        calls.append(args)
        raise AssertionError("Popen must not be called: the call was refused")

    monkeypatch.setattr(subprocess, "Popen", _explode)
    return calls


def _expect_refusal(sandbox, command=None, **overrides):
    with pytest.raises(PermissionError) as excinfo:
        sandbox.spawn(command if command is not None else _noop(), **overrides)
    return str(excinfo.value)


# ---------------------------------------------------------------------------
# The fixed-order pre-spawn checks: nothing is spawned when one of them refuses
# ---------------------------------------------------------------------------


def test_refuses_unknown_grain_before_spawning(permitted, monkeypatch):
    calls = _forbid_spawn(monkeypatch)
    message = _expect_refusal(permitted, grain="execution_full")
    assert "execution_full" in message
    for grain in AUTHORIZED_VALUES:
        assert grain in message, message
    assert calls == []


def test_refuses_unauthorized_grant_before_spawning(permitted, monkeypatch):
    calls = _forbid_spawn(monkeypatch)
    message = _expect_refusal(permitted, effective_permissions={"host_bash": "ask"})
    assert "host_bash" in message
    assert calls == []


@pytest.mark.parametrize("bad", ["", "   ", None])
def test_refuses_empty_workspace_id_before_spawning(permitted, monkeypatch, bad):
    calls = _forbid_spawn(monkeypatch)
    message = _expect_refusal(permitted, workspace_id=bad)
    assert "workspace_id" in message
    assert calls == []


@pytest.mark.parametrize("bad", ["", "   ", None])
def test_refuses_empty_session_id_before_spawning(permitted, monkeypatch, bad):
    calls = _forbid_spawn(monkeypatch)
    message = _expect_refusal(permitted, session_id=bad)
    assert "session_id" in message
    assert calls == []


def test_refuses_a_session_registered_against_another_workspace(permitted, monkeypatch):
    calls = _forbid_spawn(monkeypatch)
    message = _expect_refusal(permitted, session_id=OTHER_SESSION_ID)
    assert "does not belong to workspace" in message
    assert calls == []


def test_refuses_when_the_operator_kill_switch_is_not_true(permitted, monkeypatch):
    permitted.set_config({"allow_host_resources": False, "root": str(permitted.ws_root)})
    calls = _forbid_spawn(monkeypatch)
    message = _expect_refusal(permitted)
    assert "does not allow host resources" in message
    assert calls == []


def test_refuses_when_the_config_is_missing(permitted, monkeypatch):
    """Fail-closed: no config at all is not "allow"."""
    permitted.set_config(None)
    calls = _forbid_spawn(monkeypatch)
    message = _expect_refusal(permitted)
    assert "allow_host_resources" in message
    assert calls == []


def test_refuses_cwd_outside_the_workspace_root(permitted, monkeypatch):
    outside = permitted.tmp_path / "outside"
    outside.mkdir()
    calls = _forbid_spawn(monkeypatch)
    message = _expect_refusal(permitted, cwd=str(outside))
    assert "outside the workspace root" in message
    assert calls == []


def test_refuses_a_shell_string_when_shell_is_false(permitted, monkeypatch):
    """Check (9) is a TypeError, not a refusal -- and it is still pre-spawn."""
    calls = _forbid_spawn(monkeypatch)
    with pytest.raises(TypeError):
        permitted.spawn("echo hi")
    assert calls == []


# ---------------------------------------------------------------------------
# The ``client_type`` gate for the ``mcp`` grain
# ---------------------------------------------------------------------------


def test_mcp_grain_without_client_type_is_refused_before_spawning(permitted, monkeypatch):
    calls = _forbid_spawn(monkeypatch)
    message = _expect_refusal(
        permitted, grain="mcp", effective_permissions={"mcp": "connect"}
    )
    assert "client_type='mcp'" in message
    assert "None" in message
    assert calls == []


def test_mcp_grain_with_a_non_mcp_client_type_is_refused(permitted, monkeypatch):
    calls = _forbid_spawn(monkeypatch)
    message = _expect_refusal(
        permitted,
        grain="mcp",
        client_type="stdio",
        effective_permissions={"mcp": "connect"},
    )
    assert "client_type='mcp'" in message
    assert calls == []


def test_mcp_grain_with_client_type_mcp_is_permitted(permitted):
    handle = permitted.spawn(
        _noop(),
        grain="mcp",
        client_type="mcp",
        effective_permissions={"mcp": "connect"},
    )
    result = handle.wait()
    assert result.exit_code == 0
    assert result.grain == "mcp"


# ---------------------------------------------------------------------------
# The PRE audit row: written first, and a failure refuses the run
# ---------------------------------------------------------------------------


def test_pre_audit_row_is_written_before_the_child_starts(permitted):
    handle = permitted.spawn(_sleeper(5))
    try:
        lines = permitted.audit_lines()
        assert [line["event"] for line in lines] == ["pre"], lines
        pre = lines[0]
        assert set(pre) == PRE_FIELDS
        assert pre["decision"] == "allow"
        assert pre["workspace_id"] == WS_ID
        assert pre["session_id"] == SESSION_ID
        assert pre["grain"] == "host_bash"
        assert pre["timeout"] == 10
        assert pre["credential_inject"] is False
        assert isinstance(pre["stripped_env_keys"], list)
    finally:
        handle.kill()


def test_refuses_when_no_audit_destination_resolves(permitted, monkeypatch):
    import agent._log_root as log_root

    monkeypatch.setattr(log_root, "get_log_root", lambda: None, raising=True)
    calls = _forbid_spawn(monkeypatch)
    message = _expect_refusal(permitted, audit_dir=None)
    assert "no audit destination resolved" in message
    assert calls == []


def test_refuses_when_the_pre_audit_row_cannot_be_written(permitted, monkeypatch):
    permitted.audit_path.mkdir()  # the path is a directory -> open() fails
    calls = _forbid_spawn(monkeypatch)
    message = _expect_refusal(permitted)
    assert "cannot write the 'pre' audit line" in message
    assert str(permitted.audit_path) in message
    assert calls == []


# ---------------------------------------------------------------------------
# A real spawn: the handle drives a child over its stdio streams
# ---------------------------------------------------------------------------


def test_real_spawn_echoes_over_stdio_and_exits_zero(permitted):
    """The stdio surface a longer-lived MCP client needs, end to end."""
    child = [
        sys.executable or "python3",
        "-u",
        "-c",
        "import sys\n"
        "for line in sys.stdin:\n"
        "    sys.stdout.write('echo:' + line)\n"
        "    sys.stdout.flush()\n"
        "    sys.stderr.write('saw:' + line)\n"
        "    sys.stderr.flush()\n",
    ]
    handle = permitted.spawn(child, timeout=10)

    assert isinstance(handle, HostRunHandle)
    assert handle.stdin is not None and handle.stdout is not None
    assert handle.stderr is not None

    handle.stdin.write("ping\n")
    handle.stdin.flush()
    assert handle.stdout.readline() == "echo:ping\n"
    assert handle.stderr.readline() == "saw:ping\n"

    handle.stdin.close()  # EOF -> the child's loop ends and it exits 0
    result = handle.wait(timeout=10)

    assert isinstance(result, HostRunResult)
    assert result.exit_code == 0
    assert result.timed_out is False
    assert result.ok is True
    assert result.argv == child
    assert result.grain == "host_bash"
    # The streams are the pipes, never a captured buffer.
    assert result.stdout == "" and result.stderr == ""


def test_poll_is_none_while_running_then_returns_the_result(permitted):
    handle = permitted.spawn(_sleeper(30))
    try:
        assert handle.poll() is None
        assert permitted.audit_lines()[-1]["event"] == "pre"
    finally:
        handle.kill()

    result = handle.poll()
    assert isinstance(result, HostRunResult)
    assert result.exit_code != 0
    assert handle.poll() is result  # cached: the POST row is written once
    assert [line["event"] for line in permitted.audit_lines()] == ["pre", "post"]


# ---------------------------------------------------------------------------
# kill(): the whole process group dies
# ---------------------------------------------------------------------------


def test_kill_terminates_the_child_and_writes_the_post_row(permitted):
    child = _sleeper(30)
    handle = permitted.spawn(child, timeout=30)
    time.sleep(0.2)
    handle.kill()

    result = handle.wait(timeout=10)
    assert result.exit_code != 0
    assert result.timed_out is False
    assert handle.poll() is result

    lines = permitted.audit_lines()
    assert [line["event"] for line in lines] == ["pre", "post"]
    post = lines[-1]
    assert set(post) == POST_FIELDS
    assert post["exit_code"] == result.exit_code
    assert isinstance(post["duration_ms"], int) and post["duration_ms"] >= 0
    assert post["argv"] == child


def test_kill_reaches_the_whole_process_group(permitted, tmp_path):
    """start_new_session=True: a backgrounded grandchild dies too."""
    if shutil.which("sh") is None or shutil.which("sleep") is None:
        pytest.skip("sh/sleep unavailable on this platform")

    marker = tmp_path / "survivor.marker"
    script = '( sleep 0.8; touch "%s" ) & wait' % marker
    handle = permitted.spawn(["sh", "-c", script], timeout=30)
    time.sleep(0.2)
    handle.kill()

    assert handle.wait(timeout=10).exit_code != 0
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        assert not marker.exists(), "background process survived the kill"
        time.sleep(0.05)
    assert not marker.exists()


def test_kill_is_idempotent_on_a_finished_run(permitted):
    handle = permitted.spawn(_noop())
    result = handle.wait(timeout=10)
    assert result.exit_code == 0

    handle.kill()
    handle.kill()

    assert handle.wait(timeout=10) is result
    assert [line["event"] for line in permitted.audit_lines()] == ["pre", "post"]


# ---------------------------------------------------------------------------
# wait() timeout -> TIMEOUT_EXIT_CODE
# ---------------------------------------------------------------------------


def test_wait_timeout_kills_the_group_and_reports_timeout_exit_code(permitted):
    timeout = 0.2
    handle = permitted.spawn(_sleeper(30), timeout=timeout)

    result = handle.wait()
    assert result.timed_out is True
    assert result.exit_code == TIMEOUT_EXIT_CODE == -9
    assert result.ok is False

    lines = permitted.audit_lines()
    assert [line["event"] for line in lines] == ["pre", "post"]
    post = lines[-1]
    assert post["exit_code"] == -9
    assert post["duration_ms"] == int(timeout * 1000) == 200


def test_wait_timeout_argument_overrides_the_run_timeout(permitted):
    handle = permitted.spawn(_sleeper(30), timeout=60)

    started = time.monotonic()
    result = handle.wait(timeout=0.2)
    assert result.timed_out is True
    assert result.exit_code == TIMEOUT_EXIT_CODE
    assert time.monotonic() - started < 10


def test_a_killed_timeout_group_leaves_no_survivor(permitted, tmp_path):
    if shutil.which("sh") is None or shutil.which("sleep") is None:
        pytest.skip("sh/sleep unavailable on this platform")

    marker = tmp_path / "survivor.marker"
    script = '( sleep 0.8; touch "%s" ) & wait' % marker
    handle = permitted.spawn(["sh", "-c", script], timeout=0.2)

    assert handle.wait().timed_out is True
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        assert not marker.exists(), "background process survived the timeout kill"
        time.sleep(0.05)
    assert not marker.exists()


# ---------------------------------------------------------------------------
# credential_inject / the credential boundary, exactly as host_run applies it
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "key", ["GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY", "DB_PASSWORD", "SSH_KEY", "GITHUB_PAT"]
)
def test_credential_shaped_caller_env_is_refused_by_default(permitted, monkeypatch, key):
    calls = _forbid_spawn(monkeypatch)
    message = _expect_refusal(permitted, env={key: "value"})
    assert key in message
    assert "credential-shaped" in message
    assert calls == []


def test_credential_inject_forwards_the_caller_env_value(permitted):
    child = [
        sys.executable or "python3",
        "-c",
        "import os; print(os.environ.get('GITHUB_TOKEN'))",
    ]
    handle = permitted.spawn(
        child,
        env={"GITHUB_TOKEN": "injected-value"},
        credential_inject=True,
    )
    assert handle.stdout.readline().strip() == "injected-value"
    assert handle.wait(timeout=10).exit_code == 0

    pre = permitted.audit_lines()[0]
    assert pre["credential_inject"] is True
    assert pre["stripped_env_keys"] == []


def test_inherited_credential_shaped_env_is_stripped_and_audited(permitted, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "leaked-from-parent")
    child = [
        sys.executable or "python3",
        "-c",
        "import os; print(os.environ.get('GITHUB_TOKEN'))",
    ]
    handle = permitted.spawn(child)
    assert handle.stdout.readline().strip() == "None"
    assert handle.wait(timeout=10).exit_code == 0

    pre = permitted.audit_lines()[0]
    assert pre["credential_inject"] is False
    assert "GITHUB_TOKEN" in pre["stripped_env_keys"]


def test_credential_inject_requires_plain_str_values(permitted):
    class _Secret(str):
        def __str__(self):
            return "***"

    with pytest.raises(TypeError) as excinfo:
        permitted.spawn(
            _noop(), env={"GITHUB_TOKEN": _Secret("real")}, credential_inject=True
        )
    assert "plain str" in str(excinfo.value)
    assert permitted.audit_lines() == []


# ---------------------------------------------------------------------------
# The POST row is written once and its failure is never swallowed
# ---------------------------------------------------------------------------


def test_post_audit_failure_reports_that_the_command_had_already_run(
    permitted, monkeypatch
):
    import builtins

    import thoughtmachine.host_port as host_port

    real_open = builtins.open
    calls = {"writes": 0}

    def _open(path, *args, **kwargs):
        if str(path) == str(permitted.audit_path):
            calls["writes"] += 1
            if calls["writes"] == 2:
                raise OSError("simulated disk full")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(host_port, "open", _open, raising=False)

    handle = permitted.spawn(_noop())
    from thoughtmachine.host_port import HostAuditUnavailable

    with pytest.raises(HostAuditUnavailable) as excinfo:
        handle.wait(timeout=10)
    message = str(excinfo.value)
    assert "cannot write the 'post' audit line" in message
    assert "HAD ALREADY RUN" in message
    assert "exit_code=0" in message
    assert [line["event"] for line in permitted.audit_lines()] == ["pre"]



# ---------------------------------------------------------------------------
# ``stdio=``: which of the child's streams are piped (and which are DEVNULL)
#
# A pipe NOBODY reads fills at ~64 KiB and the CHILD blocks in ``write()``
# forever, so the run hangs to its deadline.  The sizes below exceed even a
# 1 MiB pipe-max-size, so the ``discard`` test fails (child blocks, wait()
# times out) on a build that still pipes every stream.
# ---------------------------------------------------------------------------

#: Well above any Linux pipe buffer (64 KiB default, 1 MiB pipe-max-size).
_CHATTY_BYTES = 2 * 1024 * 1024


def _chatty_child():
    """A child that floods BOTH output streams, then exits 0."""
    return [
        sys.executable or "python3",
        "-c",
        "import sys\n"
        "chunk = 'x' * 65536\n"
        "for _ in range(32):\n"
        "    sys.stdout.write(chunk)\n"
        "    sys.stderr.write(chunk)\n"
        "sys.stdout.write('done')\n"
        "sys.stderr.write('done')\n",
    ]


def test_discard_lets_a_chatty_child_finish_instead_of_blocking(permitted):
    """Both streams DEVNULL: 2 MiB to each cannot fill a pipe that isn't there."""
    assert _CHATTY_BYTES > 1024 * 1024  # the child below writes 32 x 64 KiB
    started = time.monotonic()
    handle = permitted.spawn(_chatty_child(), timeout=5, stdio="discard")
    result = handle.wait(timeout=5)
    elapsed = time.monotonic() - started

    assert result.exit_code == 0
    assert result.timed_out is False
    assert elapsed < 5, "the child blocked on a full pipe instead of exiting"
    # Nothing to capture on this door, exactly as before.
    assert result.stdout == "" and result.stderr == ""
    # The audit trail is untouched by the stream plumbing.
    assert [line["event"] for line in permitted.audit_lines()] == ["pre", "post"]


def test_a_chatty_child_blocks_when_every_stream_is_piped(permitted):
    """Negative control: the same child on the default ``stdio="pipe"`` hangs.

    Cheap on purpose: 1 second of "still running" then the group is killed --
    no test waits for a deadline.
    """
    handle = permitted.spawn(_chatty_child(), timeout=30)
    try:
        for _ in range(50):
            if handle.poll() is not None:
                break
            time.sleep(0.02)
        assert handle.poll() is None, (
            "an UNREAD pipe must fill and block the child -- if this passes, "
            "the discard test above proves nothing"
        )
    finally:
        handle.kill()
    assert handle.wait().exit_code is not None


def test_discard_pipes_no_stream_at_all(permitted):
    """``discard``: stdin, stdout and stderr are all absent (``None``)."""
    handle = permitted.spawn(_sleeper(30), stdio="discard")
    try:
        assert handle.stdin is None
        assert handle.stdout is None
        assert handle.stderr is None
    finally:
        handle.kill()


def test_stdout_only_pipes_stdout_and_discards_stderr(permitted):
    """The MCP shape: stdout is the protocol, stderr is a pipe nobody reads."""
    child = [
        sys.executable or "python3",
        "-u",
        "-c",
        "import sys\n"
        "for line in sys.stdin:\n"
        "    sys.stdout.write('echo:' + line)\n"
        "    sys.stdout.flush()\n"
        "    sys.stderr.write('saw:' + line)\n"
        "    sys.stderr.flush()\n",
    ]
    handle = permitted.spawn(child, timeout=10, stdio="stdout_only")

    assert handle.stdin is not None and handle.stdout is not None
    assert handle.stderr is None

    handle.stdin.write("ping\n")
    handle.stdin.flush()
    assert handle.stdout.readline() == "echo:ping\n"

    handle.stdin.close()  # EOF -> the child's loop ends and it exits 0
    result = handle.wait(timeout=10)
    assert result.exit_code == 0
    assert result.timed_out is False
    assert result.stdout == "" and result.stderr == ""


@pytest.mark.parametrize("bad", ["", "none", "PIPE", "stdout", "devnull", None, 0])
def test_unknown_stdio_value_is_a_value_error_and_spawns_nothing(
    permitted, monkeypatch, bad
):
    calls = _forbid_spawn(monkeypatch)
    with pytest.raises(ValueError) as excinfo:
        permitted.spawn(_noop(), stdio=bad)
    message = str(excinfo.value)
    # The error names the argument and the offending value.
    assert "stdio" in message
    assert repr(bad) in message
    assert calls == []
    assert permitted.audit_lines() == []

