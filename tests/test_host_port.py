"""Contract tests for ``host_run()`` — one of the tree's host-execution doors.

The tree's door inventory is normative in the ``thoughtmachine/host_port.py``
module docstring and is pinned by ``tests/test_host_execution_door_inventory.py``;
``host_run()`` is *a* door, not the only one.  These tests pin that
port's *contract* (the fixed check order, the refusal messages that matter, the
audit JSONL shape and the timeout/kill semantics), not its implementation.

The authoritative contract is the design-contract section of the Gen 49
working document ``.thoughtmachine/working_docs/192b086357c9.json``.

THIS FILE IS DELIBERATELY RED.  ``thoughtmachine.host_port`` does not exist
yet, so the module-level import below makes collection fail with
``ModuleNotFoundError: No module named 'thoughtmachine.host_port'``.  That
failure is the deliverable of the RED step; the GREEN step adds the module.

Isolation: every filesystem write goes under ``tmp_path`` and the vault is
redirected with ``THOUGHTMACHINE_VAULT_ROOT`` (the idiom used by
``tests/test_host_resource_policy.py`` and ``tests/test_host_bash_tool.py``);
``SessionRegistry.get_default`` is patched so no real registry state is read.
No network, no real vault access.
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import sys
import time

import pytest

from thoughtmachine.host_port import (
    AUTHORIZED_ENTRIES,
    AUTHORIZED_VALUES,
    CREDENTIAL_SHAPED,
    HostRunHandle,
    HostRunResult,
    host_run,
    host_run_async,
)

from security.resource_catalog import RESOURCE_CATALOG
from session.session_registry import SessionRegistry
from tools.host_resource_policy import workspace_allows_host_resources


# ---------------------------------------------------------------------------
# Contract constants
# ---------------------------------------------------------------------------

AUDIT_FILENAME = "host_port_audit.jsonl"

#: PRE line fields, exactly as the contract lists them (no extras, no omissions).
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
    # W3a: the credential boundary is auditable from the PRE line alone.
    "credential_inject",
    "stripped_env_keys",
    # §6: the credential_ref declaration is auditable from the PRE line alone,
    # by entry NAME only -- the value never reaches the audit trail.
    "credential_ref",
    # R1-2: the declared credential NAMES, beside credential_ref, names only.
    "credential_names",
    "credential_key_names",
}

#: POST line fields, exactly as the contract lists them.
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

WS_ID = "ws-a"
SESSION_ID = "session-of-a"
OTHER_WS_ID = "ws-b"
OTHER_SESSION_ID = "session-of-b"

#: Grain names the contract explicitly says must NOT exist anywhere.
FORBIDDEN_GRAIN_NAMES = (
    "execution",
    "system",
    "execution_full",
    "mcp_connect",
    "network_outbound",
    "filesystem_read",
    "allow_session",
    "deny",
)

#: Env keys that match the contract's CREDENTIAL_SHAPED regex.
CREDENTIAL_ENV_KEYS = (
    "GITHUB_TOKEN",
    "AWS_SECRET_ACCESS_KEY",
    "DB_PASSWORD",
    "SSH_KEY",
    "GITHUB_PAT",
    "GOOGLE_APPLICATION_CREDENTIALS",
)

_DEFAULT_CONFIG = object()


# ---------------------------------------------------------------------------
# Shared sandbox helper / fixture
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
    """Hermetic vault + workspace + session registry for one host_run call.

    Everything the port consults is redirected into ``tmp_path``:

    * ``THOUGHTMACHINE_VAULT_ROOT`` -> ``<tmp>/vault`` (read by
      ``thoughtmachine.vault.vault_root`` on every call),
    * ``<tmp>/vault/workspaces/<id>/config.json`` -> the operator kill switch
      plus the workspace root used for cwd containment,
    * ``SessionRegistry.get_default`` -> :class:`_StubRegistry`,
    * ``audit_dir`` -> ``<tmp>/audit`` so audit assertions are deterministic.

    A test therefore overrides only the axis it is about.
    """

    def __init__(
        self,
        tmp_path,
        monkeypatch,
        *,
        workspace_id=WS_ID,
        config=_DEFAULT_CONFIG,
        entries=None,
    ):
        self.tmp_path = pathlib.Path(tmp_path)
        self.vault = self.tmp_path / "vault"
        self.ws_root = self.tmp_path / "ws_root"
        self.audit_dir = self.tmp_path / "audit"
        self.workspace_id = workspace_id
        self.session_id = SESSION_ID
        self._monkeypatch = monkeypatch
        self._entries = {}

        self.ws_root.mkdir(parents=True, exist_ok=True)
        self.audit_dir.mkdir(parents=True, exist_ok=True)

        monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(self.vault))

        self.config_path = self.vault / "workspaces" / workspace_id / "config.json"
        self.config_path.parent.mkdir(parents=True, exist_ok=True)

        if config is _DEFAULT_CONFIG:
            config = {"allow_host_resources": True, "root": str(self.ws_root)}
        self.set_config(config)

        if entries is None:
            entries = {
                SESSION_ID: {"session_id": SESSION_ID, "workspace_id": workspace_id},
                OTHER_SESSION_ID: {
                    "session_id": OTHER_SESSION_ID,
                    "workspace_id": OTHER_WS_ID,
                },
            }
        self.set_registry(entries)

    # -- state ------------------------------------------------------------

    def set_config(self, payload):
        """Rewrite ``config.json``; *payload* may be a dict, a raw str or None.

        ``None`` means "no config file at all" (the fail-closed case).
        """
        if payload is None:
            if self.config_path.exists():
                self.config_path.unlink()
            return self.config_path
        raw = payload if isinstance(payload, str) else json.dumps(payload)
        self.config_path.write_text(raw, encoding="utf-8")
        return self.config_path

    def set_registry(self, entries):
        """Patch ``SessionRegistry.get_default`` to serve *entries*."""
        self._entries = dict(entries)
        entries_ref = self._entries
        self._monkeypatch.setattr(
            SessionRegistry,
            "get_default",
            classmethod(lambda cls: _StubRegistry(entries_ref)),
            raising=True,
        )

    # -- calls ------------------------------------------------------------

    def kwargs(self, **overrides):
        """Baseline, fully-permitted ``host_run`` keyword arguments."""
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

    def run(self, command, **overrides):
        return host_run(command, **self.kwargs(**overrides))

    # -- audit ------------------------------------------------------------

    @property
    def audit_path(self):
        return self.audit_dir / AUDIT_FILENAME

    def audit_lines(self):
        """Return the audit JSONL file parsed into a list of dicts."""
        if not self.audit_path.exists():
            return []
        text = self.audit_path.read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines() if line.strip()]


@pytest.fixture
def permitted(tmp_path, monkeypatch):
    """A workspace in which ``host_run`` is fully permitted."""
    return Sandbox(tmp_path, monkeypatch)


def _noop():
    """A command that does nothing and exits 0 (no shell features needed)."""
    return [sys.executable or "python3", "-c", "pass"]


def _expect_refusal(sandbox, command=None, **overrides):
    """Call ``host_run`` expecting a refusal; return the message text."""
    with pytest.raises(PermissionError) as excinfo:
        sandbox.run(command if command is not None else _noop(), **overrides)
    return str(excinfo.value)


# ---------------------------------------------------------------------------
# 1-3: grain vocabulary
# ---------------------------------------------------------------------------


def test_host_run_refuses_when_grain_not_authorized(permitted):
    """``host_bash`` at ``ask`` is below the port's authorized value (``allow``)."""
    message = _expect_refusal(permitted, effective_permissions={"host_bash": "ask"})
    assert "host_bash" in message


def test_host_run_refuses_when_grain_banned(permitted):
    message = _expect_refusal(permitted, effective_permissions={"host_bash": "banned"})
    assert "host_bash" in message


def test_host_run_refuses_unknown_grain(permitted):
    """An unknown grain is refused by name and the allowed names are listed."""
    message = _expect_refusal(permitted, grain="execution_full")
    assert "execution_full" in message
    for grain in AUTHORIZED_VALUES:
        assert grain in message, message


@pytest.mark.parametrize("level", ["write", "write_on_feature_branch"])
def test_host_run_spends_the_git_grain_at_the_write_tier(permitted, level):
    """The port must be able to discharge ``git`` at the write tier.

    Regression pin: ``tools/workspace/worktree_defaults.py`` bootstraps the
    per-session worker worktree with ``git worktree add`` THROUGH this port.
    While ``git`` was absent from ``AUTHORIZED_VALUES`` the call was refused at
    step 1 as an unknown grain, the caller's fail-open ``except`` swallowed the
    raise, and every worker spawn silently ran in the workspace root.
    """
    result = permitted.run(
        _noop(), grain="git", effective_permissions={"git": level}
    )

    assert result.ok is True
    assert result.exit_code == 0
    assert permitted.audit_lines()[0]["grain"] == "git"


@pytest.mark.parametrize("level", ["read", "ask", "banned"])
def test_host_run_refuses_the_git_grain_below_the_write_tier(permitted, level):
    """``git`` is accepted at the write tier only.

    The port cannot see the subcommand, so a ``read`` grant must not be able to
    spend this grain on an arbitrary host git call; ``ask`` has nowhere to go
    (the port cannot prompt) and ``banned`` is never authorized.
    """
    message = _expect_refusal(
        permitted, grain="git", effective_permissions={"git": level}
    )
    assert "git" in message


# ---------------------------------------------------------------------------
# 4: workspace operator kill switch
# ---------------------------------------------------------------------------


def test_host_run_refuses_when_kill_switch_off(permitted):
    permitted.set_config(
        {"allow_host_resources": False, "root": str(permitted.ws_root)}
    )
    message = _expect_refusal(permitted)
    assert "allow_host_resources" in message


# ---------------------------------------------------------------------------
# 5: session/workspace identity
# ---------------------------------------------------------------------------


def test_host_run_identity_mismatch_raises(permitted):
    """A session recorded against workspace B cannot be used to run in A."""
    message = _expect_refusal(
        permitted,
        workspace_id=permitted.workspace_id,  # ws-a
        session_id=OTHER_SESSION_ID,  # registered against ws-b
    )
    assert OTHER_SESSION_ID in message
    assert permitted.workspace_id in message
    assert "does not belong" in message


# ---------------------------------------------------------------------------
# 6: cwd containment
# ---------------------------------------------------------------------------


def test_host_run_refuses_cwd_outside_workspace(permitted):
    outside = permitted.tmp_path / "outside"
    outside.mkdir()

    for cwd in ("/root", str(outside)):
        message = _expect_refusal(permitted, cwd=cwd)
        assert cwd in message or os.path.realpath(cwd) in message, message


def test_host_run_cwd_before_workspace_check_is_symlink_resolved(permitted):
    """A symlink *inside* the workspace that points outside must be refused."""
    outside = permitted.tmp_path / "outside-target"
    outside.mkdir()
    link = permitted.ws_root / "link-outside"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this platform")

    message = _expect_refusal(permitted, cwd=str(link))
    assert str(outside) in message or os.path.realpath(str(outside)) in message, message


# ---------------------------------------------------------------------------
# 7: shell is off by default
# ---------------------------------------------------------------------------


def test_host_run_defaults_to_no_shell(permitted):
    if shutil.which("echo") is None:
        pytest.skip("no echo binary available")

    argv = ["echo", "a;b"]
    result = permitted.run(argv)

    assert isinstance(result, HostRunResult)
    assert result.argv == argv
    assert result.grain == "host_bash"
    assert result.exit_code == 0
    assert result.timed_out is False
    assert result.ok is True
    # Without a shell the semicolon is literal data, never a command separator.
    assert result.stdout.strip() == "a;b"


# ---------------------------------------------------------------------------
# 8-9: audit trail
# ---------------------------------------------------------------------------


def test_host_run_writes_audit_line(permitted):
    argv = _noop()
    permitted.run(argv, timeout=10)

    lines = permitted.audit_lines()
    assert lines, "expected a %s entry" % AUDIT_FILENAME

    pre = lines[0]
    assert set(pre) == PRE_FIELDS
    assert pre["event"] == "pre"
    assert pre["decision"] == "allow"
    assert pre["workspace_id"] == permitted.workspace_id
    assert pre["session_id"] == permitted.session_id
    assert pre["grain"] == "host_bash"
    assert pre["argv"] == argv
    assert pre["shell"] is False
    assert pre["timeout"] == 10
    assert os.path.realpath(pre["cwd"]) == os.path.realpath(str(permitted.ws_root))
    assert isinstance(pre["timestamp"], str) and pre["timestamp"]


def test_host_run_writes_exit_code_to_audit_log(permitted):
    argv = [sys.executable or "python3", "-c", "import sys; sys.exit(3)"]
    result = permitted.run(argv)
    assert result.exit_code == 3

    lines = permitted.audit_lines()
    assert len(lines) == 2, lines
    assert lines[0]["event"] == "pre"

    post = lines[-1]
    assert post["event"] == "post"
    assert set(post) == POST_FIELDS
    assert post["exit_code"] == result.exit_code == 3
    assert isinstance(post["duration_ms"], int)
    assert post["duration_ms"] >= 0
    assert post["workspace_id"] == permitted.workspace_id
    assert post["session_id"] == permitted.session_id
    assert post["grain"] == "host_bash"
    assert post["argv"] == argv


# ---------------------------------------------------------------------------
# 10-11: timeout and process-group kill
# ---------------------------------------------------------------------------


def test_host_run_timeout_sends_sigterm_then_sigkill(permitted, tmp_path):
    """The whole process group dies, not just the direct child."""
    if shutil.which("sh") is None or shutil.which("sleep") is None:
        pytest.skip("sh/sleep unavailable on this platform")

    marker = tmp_path / "survivor.marker"
    script = '( sleep 0.8; touch "%s" ) & wait' % marker

    result = permitted.run(["sh", "-c", script], timeout=0.3)

    assert result.timed_out is True
    assert result.exit_code == -9
    assert result.ok is False

    # The backgrounded subshell lives in the same process group; it would
    # still create the marker if only the direct child had been signalled.
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        assert not marker.exists(), "background process survived the kill"
        time.sleep(0.05)
    assert not marker.exists()


def test_host_run_timeout_writes_exit_code_minus_nine_to_audit(permitted):
    timeout = 0.2
    result = permitted.run(
        [sys.executable or "python3", "-c", "import time; time.sleep(5)"],
        timeout=timeout,
    )
    assert result.timed_out is True
    assert result.exit_code == -9

    lines = permitted.audit_lines()
    assert len(lines) == 2, lines
    post = lines[-1]
    assert post["event"] == "post"
    assert post["exit_code"] == -9
    assert post["duration_ms"] == int(timeout * 1000) == 200


# ---------------------------------------------------------------------------
# 12: caller-supplied credential-shaped env is refused unless W3a opts in
# ---------------------------------------------------------------------------
#
# With ``credential_inject=False`` (the default) this refusal is unchanged,
# message included -- check (7) still stops a caller from smuggling a
# credential-shaped key in by omission.  See section 19 for the opt-in path and
# for the F-A closure (INHERITED credential-shaped keys).


@pytest.mark.parametrize("key", CREDENTIAL_ENV_KEYS)
def test_host_run_refuses_credential_shaped_env(permitted, key):
    message = _expect_refusal(permitted, env={key: "value"})
    assert "looks credential-shaped" in message
    assert "credential_inject=True (W3)" in message


# ---------------------------------------------------------------------------
# 13: mcp grain needs an mcp client
# ---------------------------------------------------------------------------


def test_host_run_requires_client_type_for_mcp_grain(permitted):
    message = _expect_refusal(
        permitted, grain="mcp", effective_permissions={"mcp": "connect"}
    )
    assert "client_type" in message

    result = permitted.run(
        _noop(),
        grain="mcp",
        effective_permissions={"mcp": "connect"},
        client_type="mcp",
    )
    assert result.grain == "mcp"
    assert result.ok is True


# ---------------------------------------------------------------------------
# 14: identity may not be empty
# ---------------------------------------------------------------------------


def test_host_run_rejects_empty_identity(permitted):
    assert "workspace" in _expect_refusal(permitted, workspace_id="").lower()
    assert "session" in _expect_refusal(permitted, session_id="").lower()


# ---------------------------------------------------------------------------
# 15: the async surface is real (host_run_async + HostRunHandle)
# ---------------------------------------------------------------------------
#
# This test used to pin the signature-only stub: ``host_run_async`` raised
# ``NotImplementedError`` and every ``HostRunHandle`` method raised too.  O3
# implements both; the detailed contract (the shared fixed-order checks, the
# stdio streams, kill/timeout semantics, the PRE/POST rows) is pinned in
# ``tests/test_host_port_async.py``.  What stays here is the shape claim: the
# async entry point returns a live handle whose three methods are callable.


def test_host_run_async_returns_a_live_handle(permitted):
    handle = host_run_async(_noop(), **permitted.kwargs())

    assert isinstance(handle, HostRunHandle)
    for method in ("poll", "wait", "kill"):
        assert callable(getattr(handle, method))
    for stream in ("stdin", "stdout", "stderr"):
        assert getattr(handle, stream) is not None

    result = handle.wait(timeout=10)
    assert isinstance(result, HostRunResult)
    assert result.exit_code == 0
    handle.kill()  # idempotent on a finished run


# ---------------------------------------------------------------------------
# 16: AUTHORIZED_VALUES must speak the real resource-catalog vocabulary
# ---------------------------------------------------------------------------


def test_authorized_values_use_real_categories():
    assert set(AUTHORIZED_VALUES) <= set(RESOURCE_CATALOG)
    # ``git`` joined this set with the per-session worktree bootstrap: the
    # runtime's only host git call (``git worktree add``) spends it.
    assert set(AUTHORIZED_VALUES) <= {"host_bash", "mcp", "network", "git"}

    known_levels = {
        level
        for values in RESOURCE_CATALOG.values()
        for level in values
        if isinstance(level, str)
    }

    for grain, values in AUTHORIZED_VALUES.items():
        assert isinstance(values, frozenset), grain
        for level in values:
            assert level in known_levels, (grain, level)
            assert level in RESOURCE_CATALOG[grain], (grain, level)

    for name in FORBIDDEN_GRAIN_NAMES:
        assert name not in AUTHORIZED_VALUES, name


def test_authorized_entries_are_declared_entry_vocabulary():
    """Every entry this port reads a grain's authorization from must be a
    DECLARED entry of that grain in ``security.resource_catalog.ENTRY_VOCAB``,
    and the port must speak one entry set per authorized grain."""
    from security.resource_catalog import ENTRY_VOCAB

    assert set(AUTHORIZED_ENTRIES) == set(AUTHORIZED_VALUES)
    for grain, entries in AUTHORIZED_ENTRIES.items():
        assert isinstance(entries, frozenset), grain
        assert entries, grain
        declared = ENTRY_VOCAB.get(grain, {})
        for entry in entries:
            assert entry in declared, (grain, entry)


def test_host_run_accepts_the_entry_map_spelling_of_allow(permitted):
    """The canonical entry map ``{"use": "allow"}`` authorizes host_bash
    exactly like the legacy scalar ``"allow"``."""
    result = permitted.run(
        _noop(),
        grain="host_bash",
        effective_permissions={"host_bash": {"use": "allow"}},
    )

    assert result.ok is True
    assert result.exit_code == 0
    assert permitted.audit_lines()[0]["grain"] == "host_bash"


@pytest.mark.parametrize("policy", ["ask", "deny"])
def test_host_run_refuses_a_host_bash_entry_policy_other_than_allow(
    permitted, policy
):
    """``ask`` has nowhere to go (this port cannot prompt) and ``deny`` is
    never authorized."""
    message = _expect_refusal(
        permitted,
        grain="host_bash",
        effective_permissions={"host_bash": {"use": policy}},
    )
    assert "host_bash" in message


@pytest.mark.parametrize(
    "grant,allowed",
    [
        ({"commit_on_feature_branches": "allow"}, True),
        ({"commit_all_branches": "allow"}, True),
        ({"read": "allow"}, False),
        ({"push": "allow"}, False),
        ({"commit_on_feature_branches": "ask"}, False),
    ],
)
def test_host_run_reads_the_git_commit_entries(permitted, grant, allowed):
    """The port's one host git call is a WRITE, so only the two commit entries
    authorize it; ``read``/``push`` do not, and ``ask`` cannot be discharged."""
    if allowed:
        result = permitted.run(
            _noop(), grain="git", effective_permissions={"git": grant}
        )
        assert result.ok is True
        assert result.exit_code == 0
    else:
        message = _expect_refusal(
            permitted, grain="git", effective_permissions={"git": grant}
        )
        assert "git" in message


# ---------------------------------------------------------------------------
# 17: the port's kill switch agrees with tools.host_resource_policy
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "case,payload,expected",
    [
        ("json-true", {"allow_host_resources": True}, True),
        ("string-true", {"allow_host_resources": "true"}, False),
        ("int-one", {"allow_host_resources": 1}, False),
        ("absent-key", {}, False),
        ("missing-file", None, False),
        ("malformed-json", "{not json", False),
    ],
)
def test_host_port_kill_switch_agrees_with_host_resource_policy(
    permitted, case, payload, expected
):
    if isinstance(payload, dict) and payload.get("allow_host_resources") is True:
        payload = dict(payload, root=str(permitted.ws_root))
    permitted.set_config(payload)

    policy_verdict = workspace_allows_host_resources(permitted.workspace_id)

    try:
        port_verdict = permitted.run(_noop()).ok
    except PermissionError:
        port_verdict = False

    assert policy_verdict is expected, case
    assert port_verdict is expected, case
    assert port_verdict == policy_verdict, case


# ---------------------------------------------------------------------------
# 17b: the kill switch is honoured at the MOMENT OF USE, not read once
# ---------------------------------------------------------------------------


def test_kill_switch_is_re_read_on_each_call_when_revoked(permitted):
    """Revoking ``allow_host_resources`` must deny the very NEXT call.

    This is the moment-of-use receipt the parametrised agreement test above
    cannot give: that test writes the config once, before the only call it
    makes, so a reader that remembered its answer would still pass it. Here
    two calls go through the same sandbox with the config flipped in between.

    Protects: the operator kill switch is a live control, not a startup
    setting. A memoised ``_workspace_config`` (for example
    ``functools.lru_cache`` on the reader in ``thoughtmachine/host_port.py``)
    would make the second call succeed and this test fail -- that is exactly
    the regression it exists to catch. Each step is also checked against
    ``workspace_allows_host_resources`` so the port and the policy reader
    cannot diverge silently.
    """

    def port_verdict():
        """The port's verdict for one call, in the idiom used above."""
        try:
            return permitted.run(_noop()).ok
        except PermissionError:
            return False

    # Step 1: enabled in config, so the call is permitted.
    permitted.set_config(
        {"allow_host_resources": True, "root": str(permitted.ws_root)}
    )
    policy_verdict = workspace_allows_host_resources(permitted.workspace_id)
    assert policy_verdict is True
    assert port_verdict() is True

    # Step 2: the operator pulls the switch; the same sandbox must now refuse.
    permitted.set_config(
        {"allow_host_resources": False, "root": str(permitted.ws_root)}
    )
    policy_verdict = workspace_allows_host_resources(permitted.workspace_id)
    assert policy_verdict is False
    assert port_verdict() is False
    assert "allow_host_resources" in _expect_refusal(permitted)


def test_kill_switch_is_re_read_on_each_call_when_granted(permitted):
    """Granting ``allow_host_resources`` must permit the very NEXT call.

    The mirror of the revocation case: a reader that had cached the *denial*
    (an ``lru_cache`` populated by the earlier refused call) would be
    invisible to a test that only ever revokes. Same sandbox, two calls,
    config flipped in between, with the port verdict compared against
    ``workspace_allows_host_resources`` at each step.
    """

    def port_verdict():
        """The port's verdict for one call, in the idiom used above."""
        try:
            return permitted.run(_noop()).ok
        except PermissionError:
            return False

    # Step 1: disabled in config, so the call is refused.
    permitted.set_config(
        {"allow_host_resources": False, "root": str(permitted.ws_root)}
    )
    policy_verdict = workspace_allows_host_resources(permitted.workspace_id)
    assert policy_verdict is False
    assert port_verdict() is False

    # Step 2: the operator grants it; the same sandbox must now permit.
    permitted.set_config(
        {"allow_host_resources": True, "root": str(permitted.ws_root)}
    )
    policy_verdict = workspace_allows_host_resources(permitted.workspace_id)
    assert policy_verdict is True
    assert port_verdict() is True


# ---------------------------------------------------------------------------
# 18: a refused call is audited before the PermissionError escapes
# ---------------------------------------------------------------------------


def test_host_run_writes_refusal_to_audit_log(permitted, monkeypatch):
    import subprocess

    def _explode(*args, **kwargs):
        raise AssertionError("Popen must not be called for a refused host_run")

    monkeypatch.setattr(subprocess, "Popen", _explode)

    with pytest.raises(PermissionError):
        permitted.run(_noop(), effective_permissions={"host_bash": "banned"})

    lines = permitted.audit_lines()
    assert len(lines) == 1
    line = lines[0]
    assert line["event"] == "refused"
    assert line["decision"] == "deny"
    assert line["grain"] == "host_bash"
    assert isinstance(line["reason"], str) and line["reason"]


# ---------------------------------------------------------------------------
# 19: W3a -- credential_inject and the F-A closure
# ---------------------------------------------------------------------------
#
# F-A was ``merged_env = os.environ.copy()``: check (7) only ever inspected
# CALLER-supplied keys, so a credential-shaped key inherited from the parent
# environment reached the child unscanned.  ``credential_inject=False`` (the
# default) now strips those keys and audits their NAMES; ``True`` forwards
# them and records the bypass.

#: A deliberately fake, non-functional credential value.  It is never a real
#: secret and it is never printed: the probe child reports KEY NAMES only, so
#: no env value can surface in a test failure message (addendum A4).
FAKE_TOKEN_VALUE = "ghp_this_is_a_fake_value_0000"

#: Child probe: prints the child's env KEY NAMES plus the names of any key
#: whose VALUE looks like a token.  Names only -- no value is ever emitted.
_ENV_PROBE = (
    "import json, os\n"
    "print(json.dumps({\n"
    "    'names': sorted(os.environ),\n"
    "    'tokenish': sorted(k for k, v in os.environ.items() if 'ghp_' in v),\n"
    "}))\n"
)


def _child_env(sandbox, env=None, **overrides):
    """Run the probe child; return ``(env key names, keys holding a token)``."""
    result = sandbox.run(
        [sys.executable or "python3", "-c", _ENV_PROBE], env=env, **overrides
    )
    assert result.exit_code == 0, result.stderr
    probe = json.loads(result.stdout)
    return set(probe["names"]), probe["tokenish"]


#: Names the anchored ``CREDENTIAL_SHAPED`` pattern MUST match.  These are the
#: shapes that actually carry a credential, including the plural
#: ``CREDENTIALS`` form (``GOOGLE_APPLICATION_CREDENTIALS``) that the optional
#: ``S?`` keeps covered.
CREDENTIAL_SHAPED_MUST_MATCH = (
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "GITHUB_PAT",
    "AWS_SECRET_ACCESS_KEY",
    "GPG_KEY",
    "MY_PASSWORD",
    "CREDENTIALS_DIR",
    "X_API_KEY",
)

#: Names it MUST NOT match.  ``PATH`` is the motivating regression: with the
#: first cut -- the unanchored ``(TOKEN|SECRET|PASSWORD|KEY|PAT|CREDENTIAL)`` --
#: the ``PAT`` alternative matched ``PATH``, so the W3a strip deleted ``PATH``
#: from every child environment (``PYTHONPATH``, ``KEYBOARD_LAYOUT``,
#: ``HOMEPATH`` and ``PATHEXT`` fell to the same false positives).  The pattern
#: is now segment-anchored, so an alternative only matches a whole ``_``-or
#: boundary-delimited segment.
CREDENTIAL_SHAPED_MUST_NOT_MATCH = (
    "PATH",
    "PYTHONPATH",
    "HOME",
    "GIT_ASKPASS",
    "GIT_CONFIG_COUNT",
    "TMPDIR",
    "KEYBOARD_LAYOUT",
    "HOMEPATH",
    "PWD",
    "PATHEXT",
)


@pytest.mark.parametrize("key", CREDENTIAL_SHAPED_MUST_MATCH)
def test_credential_shaped_matches_secret_names(key):
    """Segment-anchoring must not lose any real credential name."""
    assert CREDENTIAL_SHAPED.search(key)


@pytest.mark.parametrize("key", CREDENTIAL_SHAPED_MUST_NOT_MATCH)
def test_credential_shaped_does_not_match_path_or_common_vars(key):
    """No false positives on ordinary variables (``PATH`` above all)."""
    assert not CREDENTIAL_SHAPED.search(key)


def test_host_run_strips_inherited_credential_shaped_env(permitted, monkeypatch):
    """F-A closure: an INHERITED credential-shaped key never reaches the child."""
    monkeypatch.setenv("GITHUB_TOKEN", FAKE_TOKEN_VALUE)

    names, tokenish = _child_env(permitted)

    assert "GITHUB_TOKEN" not in names
    assert tokenish == []


def test_host_run_preserves_path_for_the_child(permitted):
    """The F-A strip must not cost the child its ``PATH``.

    Regression: ``PAT`` inside the unanchored pattern matched ``PATH``, so the
    strip removed it and every ``host_run`` child started with an empty ``PATH``.
    """
    probe = (
        "import os, sys\n"
        "sys.stdout.write(os.environ.get('PATH', '<unset>'))\n"
    )

    result = permitted.run(
        [sys.executable or "python3", "-c", probe], credential_inject=False
    )

    assert result.exit_code == 0, result.stderr
    assert result.stdout == os.environ.get("PATH", "<unset>")
    assert result.stdout != "<unset>"


def test_host_run_forwards_inherited_credential_shaped_env_when_injecting(
    permitted, monkeypatch
):
    """The opt-in forwards the inherited key, so git can authenticate."""
    monkeypatch.setenv("GITHUB_TOKEN", FAKE_TOKEN_VALUE)

    names, tokenish = _child_env(permitted, credential_inject=True)

    assert "GITHUB_TOKEN" in names
    assert tokenish == ["GITHUB_TOKEN"]


def test_host_run_forwards_caller_supplied_credential_env_when_injecting(permitted):
    """A caller-supplied key refused under ``False`` is forwarded under ``True``."""
    names, tokenish = _child_env(
        permitted, env={"GITHUB_TOKEN": FAKE_TOKEN_VALUE}, credential_inject=True
    )

    assert "GITHUB_TOKEN" in names
    assert tokenish == ["GITHUB_TOKEN"]


def test_pre_audit_records_stripped_env_keys_and_credential_inject(
    permitted, monkeypatch
):
    """The strip is auditable from the PRE line -- by NAME, never by value."""
    monkeypatch.setenv("GITHUB_TOKEN", FAKE_TOKEN_VALUE)
    expected_names = sorted(k for k in os.environ if CREDENTIAL_SHAPED.search(k))

    permitted.run(_noop())

    pre = permitted.audit_lines()[0]
    assert pre["event"] == "pre"
    assert pre["credential_inject"] is False
    assert pre["stripped_env_keys"] == expected_names
    assert "GITHUB_TOKEN" in pre["stripped_env_keys"]
    assert FAKE_TOKEN_VALUE not in permitted.audit_path.read_text(encoding="utf-8")


def test_pre_audit_records_credential_inject_true_and_no_strip(permitted, monkeypatch):
    """``credential_inject: true`` is what makes the bypass auditable."""
    monkeypatch.setenv("GITHUB_TOKEN", FAKE_TOKEN_VALUE)

    permitted.run(_noop(), credential_inject=True)

    pre = permitted.audit_lines()[0]
    assert pre["credential_inject"] is True
    assert pre["stripped_env_keys"] == []
    assert FAKE_TOKEN_VALUE not in permitted.audit_path.read_text(encoding="utf-8")


def test_secret_is_a_masked_str_subclass():
    """A5's TRAP, pinned: ``Secret`` IS a ``str`` whose ``str()`` is ``***``.

    There is no reveal accessor in ``agent/credentials/injector.py``; the value
    survives only as the underlying ``str`` (``str.__str__(secret)``), which is
    why ``host_run`` must refuse a ``Secret`` instead of coercing it.
    """
    from agent.credentials.injector import Secret

    secret = Secret(FAKE_TOKEN_VALUE)

    assert isinstance(secret, str)
    assert str(secret) == "***"
    assert repr(secret) == "***"
    assert f"{secret}" == "***"
    # The value is still there for programmatic use -- and for str.__str__().
    assert secret == FAKE_TOKEN_VALUE
    assert str.__str__(secret) == FAKE_TOKEN_VALUE


def test_host_run_rejects_secret_env_values_under_credential_inject(permitted):
    """Coercing a ``Secret`` would hand ``***`` to the child; refuse instead."""
    from agent.credentials.injector import Secret

    with pytest.raises(TypeError) as excinfo:
        permitted.run(
            _noop(), env={"GITHUB_TOKEN": Secret(FAKE_TOKEN_VALUE)},
            credential_inject=True,
        )

    message = str(excinfo.value)
    assert "plain str" in message
    assert "GITHUB_TOKEN" in message
    assert FAKE_TOKEN_VALUE not in message
    assert "***" in message

