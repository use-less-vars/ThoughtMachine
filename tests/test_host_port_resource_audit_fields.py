# tests/test_host_port_resource_audit_fields.py
"""Resource-call audit fields on the host-execution port.

A host call made ON BEHALF OF a user resource must be attributable from the
audit trail alone: the ``pre`` / ``post`` / ``refused`` rows each gain the
three keys the design contract names -- ``resource``, ``revision``, ``verb``
-- when the caller passes ``resource_call={"resource","revision","verb"}``.

The negative half matters just as much: a call WITHOUT ``resource_call`` keeps
today's row shape EXACTLY (no new keys for ``host_bash`` / ``mcp`` callers),
so nothing that reads the audit trail today changes shape.

Isolation: every filesystem write goes under ``tmp_path``; the vault is
redirected with ``THOUGHTMACHINE_VAULT_ROOT`` and
``SessionRegistry.get_default`` is patched -- the idiom used by
``tests/test_host_port.py``.  Real short-lived children are spawned; no
network and no real vault access.
"""

from __future__ import annotations

import json
import pathlib
import sys

import pytest

from thoughtmachine.host_port import host_run, host_run_async
from session.session_registry import SessionRegistry

WS_ID = "ws-resslice"
SESSION_ID = "session-of-resslice"
OTHER_WS_ID = "ws-other"

#: PRE line fields, exactly as the contract lists them today.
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
    "credential_names",
    "credential_key_names",
}

#: POST line fields, exactly as the contract lists them today.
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

#: The three keys a resource-bound host call stamps onto its audit rows.
RESOURCE_CALL = {
    "resource": "gh",
    "revision": "0123456789abcdef",
    "verb": "pr_status",
}
RESOURCE_KEYS = set(RESOURCE_CALL)

#: A deliberately fake, non-functional credential value; it must never reach
#: the audit trail (asserted by absence, never printed on failure).
FAKE_TOKEN_VALUE = "ghp_this_is_a_fake_value_0000"

AUDIT_FILENAME = "host_port_audit.jsonl"


class _StubRegistry:
    """Minimal stand-in for :class:`SessionRegistry` (only ``get`` is used)."""

    def __init__(self, entries):
        self._entries = entries

    def get(self, session_id):
        return self._entries.get(session_id)

    def get_all(self):
        return dict(self._entries)


class Sandbox:
    """Hermetic vault + workspace + session registry for one host call."""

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

    def kwargs(self, **overrides):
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
        return base

    def run(self, command, **overrides):
        return host_run(command, **self.kwargs(**overrides))

    def run_async(self, command, **overrides):
        return host_run_async(command, **self.kwargs(**overrides))

    @property
    def audit_path(self):
        return self.audit_dir / AUDIT_FILENAME

    def audit_lines(self):
        if not self.audit_path.exists():
            return []
        text = self.audit_path.read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    def audit_text(self):
        if not self.audit_path.exists():
            return ""
        return self.audit_path.read_text(encoding="utf-8")


@pytest.fixture
def permitted(tmp_path, monkeypatch):
    """A workspace in which the port is fully permitted."""
    return Sandbox(tmp_path, monkeypatch)


def _noop():
    """A command that does nothing and exits 0 (no shell features needed)."""
    return [sys.executable or "python3", "-c", "pass"]


def _explode(*args, **kwargs):
    raise AssertionError("Popen must not be called for a refused host call")


# ---------------------------------------------------------------------------
# T8: the three keys are stamped onto pre + post, and only when asked for
# ---------------------------------------------------------------------------


def test_audit_row_carries_resource_verb_revision(permitted):
    permitted.run(_noop(), resource_call=dict(RESOURCE_CALL))

    lines = permitted.audit_lines()
    assert [row["event"] for row in lines] == ["pre", "post"]
    pre, post = lines

    assert set(pre) == PRE_FIELDS | RESOURCE_KEYS
    assert set(post) == POST_FIELDS | RESOURCE_KEYS
    for row in (pre, post):
        assert row["resource"] == "gh"
        assert row["revision"] == "0123456789abcdef"
        assert row["verb"] == "pr_status"

    # The stamping adds the three keys and changes nothing else.
    assert pre["event"] == "pre" and pre["decision"] == "allow"
    assert pre["grain"] == "host_bash"
    assert post["exit_code"] == 0


def test_without_resource_call_the_rows_keep_todays_shape(permitted):
    permitted.run(_noop())

    lines = permitted.audit_lines()
    assert [row["event"] for row in lines] == ["pre", "post"]
    pre, post = lines

    assert set(pre) == PRE_FIELDS
    assert set(post) == POST_FIELDS
    for row in lines:
        assert not (RESOURCE_KEYS & set(row)), row


def test_refused_row_carries_resource_verb_revision(permitted, monkeypatch):
    monkeypatch.setattr("subprocess.Popen", _explode)

    with pytest.raises(PermissionError):
        permitted.run(
            _noop(),
            effective_permissions={"host_bash": "banned"},
            resource_call=dict(RESOURCE_CALL),
        )

    lines = permitted.audit_lines()
    assert len(lines) == 1
    refused = lines[0]
    assert refused["event"] == "refused"
    assert refused["decision"] == "deny"
    for key, value in RESOURCE_CALL.items():
        assert refused[key] == value


def test_async_audit_rows_carry_resource_verb_revision(permitted):
    handle = permitted.run_async(_noop(), resource_call=dict(RESOURCE_CALL))
    handle.wait(timeout=20)

    lines = permitted.audit_lines()
    assert [row["event"] for row in lines] == ["pre", "post"]
    pre, post = lines
    assert set(pre) == PRE_FIELDS | RESOURCE_KEYS
    assert set(post) == POST_FIELDS | RESOURCE_KEYS
    for row in (pre, post):
        for key, value in RESOURCE_CALL.items():
            assert row[key] == value


# ---------------------------------------------------------------------------
# a malformed resource_call is a caller bug: no audit row, no child
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        {"resource": "gh", "revision": "0123456789abcdef"},  # verb missing
        {"resource": "gh", "verb": "pr_status"},  # revision missing
        {"revision": "0123456789abcdef", "verb": "pr_status"},  # resource missing
        dict(RESOURCE_CALL, extra="nope"),  # unknown key
        {"resource": "gh", "revision": "", "verb": "pr_status"},  # empty value
        {"resource": "gh", "revision": None, "verb": "pr_status"},  # non-str value
        "gh:pr_status",  # not a mapping at all
    ],
)
def test_malformed_resource_call_raises_valueerror_and_audits_nothing(
    permitted, monkeypatch, bad
):
    monkeypatch.setattr("subprocess.Popen", _explode)

    with pytest.raises(ValueError):
        permitted.run(_noop(), resource_call=bad)

    assert permitted.audit_lines() == []

    with pytest.raises(ValueError):
        permitted.run_async(_noop(), resource_call=bad)

    assert permitted.audit_lines() == []


# ---------------------------------------------------------------------------
# T9: the credential boundary is untouched by the new keyword
# ---------------------------------------------------------------------------


def test_credential_shaped_env_without_inject_still_refuses(permitted, monkeypatch):
    monkeypatch.setattr("subprocess.Popen", _explode)

    with pytest.raises(PermissionError) as excinfo:
        permitted.run(
            _noop(),
            env={"GH_TOKEN": FAKE_TOKEN_VALUE},
            credential_inject=False,
            resource_call=dict(RESOURCE_CALL),
        )

    assert "GH_TOKEN" in str(excinfo.value)

    lines = permitted.audit_lines()
    assert len(lines) == 1
    refused = lines[0]
    assert refused["event"] == "refused"
    assert refused["decision"] == "deny"
    for key, value in RESOURCE_CALL.items():
        assert refused[key] == value
    # names only: the credential VALUE never reaches the audit trail.
    assert FAKE_TOKEN_VALUE not in permitted.audit_text()
