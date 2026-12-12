"""Fail-closed audit tests for ``thoughtmachine.host_port``.

Operator decision D2 -- *no log, no action*: a host call whose audit line
cannot be written must not run, and a POST line that cannot be written after
the command ran must surface as ``HostAuditUnavailable`` instead of being
swallowed (the pre-D2 contract was "auditing never raises").

Three pre-execution cases and the one post-execution case:

(a) no audit destination resolves      -> ``PermissionError``, nothing spawned;
(b) the destination is writable        -> the command runs, one PRE + one POST;
(c) the destination resolves but the
    line cannot be written             -> ``PermissionError``, nothing spawned;
(d) the POST line cannot be written    -> ``HostAuditUnavailable`` naming the
    after the command ran                 fact that the command had run.

Isolation mirrors ``tests/test_host_port.py``: the vault is redirected with
``THOUGHTMACHINE_VAULT_ROOT``, everything is written under ``tmp_path``,
``SessionRegistry.get_default`` is stubbed, and ``$HOST_PORT_AUDIT_DIR`` is
cleared so each test controls the audit destination explicitly.
"""

from __future__ import annotations

import builtins
import json
import pathlib

import pytest

from thoughtmachine.host_port import HostAuditUnavailable, host_run

from session.session_registry import SessionRegistry


AUDIT_FILENAME = "host_port_audit.jsonl"
WS_ID = "ws-audit"
SESSION_ID = "session-audit"


class _StubRegistry:
    """Minimal stand-in for :class:`SessionRegistry` (only ``get`` is used)."""

    def __init__(self, entries):
        self._entries = entries

    def get(self, session_id):
        return self._entries.get(session_id)

    def get_all(self):
        return dict(self._entries)


class Sandbox:
    """Hermetic vault + workspace root + audit dir for one ``host_run`` call."""

    def __init__(self, tmp_path):
        self.tmp_path = pathlib.Path(tmp_path)
        self.ws_root = self.tmp_path / "ws_root"
        self.audit_dir = self.tmp_path / "audit"
        self.ws_root.mkdir(parents=True, exist_ok=True)
        self.audit_dir.mkdir(parents=True, exist_ok=True)

    @property
    def audit_path(self):
        return self.audit_dir / AUDIT_FILENAME

    def audit_lines(self):
        if not self.audit_path.exists():
            return []
        text = self.audit_path.read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    def run(self, **overrides):
        kwargs = {
            "workspace_id": WS_ID,
            "session_id": SESSION_ID,
            "grain": "host_bash",
            "effective_permissions": {"host_bash": "allow"},
            "audit_dir": self.audit_dir,
            "cwd": str(self.ws_root),
            "timeout": 10,
        }
        kwargs.update(overrides)
        import sys

        return host_run(
            [sys.executable or "python3", "-c", "pass"], **kwargs
        )


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """A fully permitted workspace whose audit destination the test controls."""
    box = Sandbox(tmp_path)

    vault = tmp_path / "vault"
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(vault))
    config_path = vault / "workspaces" / WS_ID / "config.json"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(
        json.dumps({"allow_host_resources": True, "root": str(box.ws_root)}),
        encoding="utf-8",
    )

    entries = {SESSION_ID: {"session_id": SESSION_ID, "workspace_id": WS_ID}}
    monkeypatch.setattr(
        SessionRegistry,
        "get_default",
        classmethod(lambda cls: _StubRegistry(entries)),
        raising=True,
    )
    # The env fallback would otherwise decide the "no destination" case.
    monkeypatch.delenv("HOST_PORT_AUDIT_DIR", raising=False)
    return box


def _forbid_spawn(monkeypatch):
    """Replace ``subprocess.Popen`` with a recorder that must stay empty."""
    import subprocess

    calls = []

    def _explode(*args, **kwargs):
        calls.append(args)
        raise AssertionError("Popen must not be called: the call was not auditable")

    monkeypatch.setattr(subprocess, "Popen", _explode)
    return calls


# ---------------------------------------------------------------------------
# (a) no audit destination resolves
# ---------------------------------------------------------------------------


def test_no_audit_destination_refuses_before_spawning(sandbox, monkeypatch):
    """An unresolvable audit location is a refusal, not a silent execution."""
    import agent._log_root as log_root

    monkeypatch.setattr(log_root, "get_log_root", lambda: None, raising=True)
    calls = _forbid_spawn(monkeypatch)

    with pytest.raises(PermissionError) as excinfo:
        sandbox.run(audit_dir=None)

    message = str(excinfo.value)
    assert "audit" in message
    assert "no audit destination resolved" in message
    assert "HOST_PORT_AUDIT_DIR" in message
    assert calls == []
    assert sandbox.audit_lines() == []


# ---------------------------------------------------------------------------
# (b) a writable destination: the command runs, PRE + POST are written
# ---------------------------------------------------------------------------


def test_writable_audit_runs_the_command_and_writes_one_pre_and_one_post(sandbox):
    """The happy path still works: one PRE line, one POST line, in that order."""
    result = sandbox.run()

    assert result.exit_code == 0
    events = [line["event"] for line in sandbox.audit_lines()]
    assert events == ["pre", "post"]
    assert events.count("pre") == 1
    assert events.count("post") == 1


# ---------------------------------------------------------------------------
# (c) the destination resolves but the line cannot be written
# ---------------------------------------------------------------------------


def test_unwritable_audit_destination_refuses_before_spawning(sandbox, monkeypatch):
    """A failed audit write is a refusal too -- and Popen is never reached.

    The file path is occupied by a directory, so ``open(path, "a")`` fails with
    a real ``IsADirectoryError`` instead of a monkeypatched one.
    """
    sandbox.audit_path.mkdir()
    calls = _forbid_spawn(monkeypatch)

    with pytest.raises(PermissionError) as excinfo:
        sandbox.run()

    message = str(excinfo.value)
    assert "cannot write the 'pre' audit line" in message
    assert str(sandbox.audit_path) in message
    assert calls == []


# ---------------------------------------------------------------------------
# (d) the POST line fails after the command already ran
# ---------------------------------------------------------------------------


def test_post_audit_failure_reports_that_the_command_had_already_run(
    sandbox, monkeypatch
):
    """The command ran; the missing POST line must not be swallowed.

    The PRE write goes through, the second write to the same path fails, and
    the caller is told what happened -- including the result that could not be
    recorded -- instead of receiving a silent ``HostRunResult``.
    """
    import thoughtmachine.host_port as host_port

    real_open = builtins.open
    calls = {"writes": 0}

    def _open(path, *args, **kwargs):
        if str(path) == str(sandbox.audit_path):
            calls["writes"] += 1
            if calls["writes"] == 2:
                raise OSError("simulated disk full")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(host_port, "open", _open, raising=False)

    with pytest.raises(HostAuditUnavailable) as excinfo:
        sandbox.run()

    message = str(excinfo.value)
    assert "cannot write the 'post' audit line" in message
    assert "simulated disk full" in message
    assert "HAD ALREADY RUN" in message
    assert "exit_code=0" in message
    # the PRE line landed; the POST line did not.
    assert [line["event"] for line in sandbox.audit_lines()] == ["pre"]
