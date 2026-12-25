"""Contract HOLE 1: the agent ``api_key`` credential seam is gated + audited.

``Agent._resolve_credential_placeholder`` resolved ``{{credential:<name>}}``
straight out of the vault into ``config.api_key`` with NEITHER the
``credential:use`` grant check NOR a ``CREDENTIAL_USE`` audit event -- the same
secret-reading act ``agent/core/tool_executor.py`` gates and audits for a
tool-argument placeholder.  These are regression tests for that seam, driving
the REAL ``Agent._resolve_credential_placeholder``:

1. ``credential:use`` granted   -> resolves, exactly ONE ``CREDENTIAL_USE``
   event (credential NAME only, never the value).
2. ``credential:use`` denied    -> refusal naming ``credential:use``; the
   injector is never constructed and no event fires.
3. no gate function available   -> fail closed (refusal naming the layer).
4. no resolvable permission profile -> fail closed.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

# Pytest prepends the test directory to ``sys.path``; make the repo root win so
# ``import security`` resolves to ``<repo>/security`` (not ``tests/security``).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.core.agent import Agent  # noqa: E402
from agent.events import EventType  # noqa: E402
from security.sandboxed_execution import SandboxedExecution  # noqa: E402
from thoughtmachine.git_auth_env import ASKPASS_SECRET_ENV  # noqa: E402
from thoughtmachine.host_port import CREDENTIAL_SHAPED  # noqa: E402

WORKSPACE_ID = "ws-audit"
SESSION_ID = "sess-audit-1"
CREDENTIAL_NAME = "api_provider_key"
RAW_VALUE = "planted-value-must-not-be-logged"


class _Bus:
    """Collects everything published, so an audit event is observable."""

    def __init__(self) -> None:
        self.events = []

    def publish(self, event) -> None:  # noqa: D401 - test double
        self.events.append(event)


class _SpyInjector:
    """Counts constructions: a refusal must never reach the vault."""

    constructed = 0

    def __init__(self, workspace_id: str) -> None:
        _SpyInjector.constructed += 1
        self.workspace_id = workspace_id

    def resolve(self, key_name: str) -> str:
        return RAW_VALUE


@pytest.fixture
def harness(monkeypatch):
    import agent.credentials as credentials_pkg
    import security.security_gate as gate_mod
    from thoughtmachine.workspace_capabilities import WorkspaceCapabilities

    monkeypatch.setattr(credentials_pkg, "CredentialInjector", _SpyInjector)
    _SpyInjector.constructed = 0
    monkeypatch.setattr(
        gate_mod, "get_workspace_capabilities", lambda ws: WorkspaceCapabilities()
    )
    monkeypatch.setattr(
        gate_mod,
        "get_effective_permissions",
        lambda *a, **k: {"credential": {"use": "allow"}},
    )
    gate_calls = []

    def _allow(required, effective, **kwargs):
        gate_calls.append((required, effective, kwargs))
        return True, ""

    monkeypatch.setattr(gate_mod, "check_required_categories", _allow)

    bus = _Bus()
    config = SimpleNamespace(
        api_key="{{credential:%s}}" % CREDENTIAL_NAME,
        session_permissions=None,
        worker_mode=False,
    )
    stub_agent = SimpleNamespace(
        _session=SimpleNamespace(workspace_id=WORKSPACE_ID),
        session_id=SESSION_ID,
        config=config,
        tool_executor=SimpleNamespace(_event_bus=bus),
    )
    return SimpleNamespace(
        agent=stub_agent, config=config, bus=bus, gate_mod=gate_mod, gate_calls=gate_calls
    )


def test_granted_placeholder_resolves_and_emits_one_audit_event(harness):
    Agent._resolve_credential_placeholder(harness.agent, harness.config)

    assert harness.config.api_key == RAW_VALUE
    assert _SpyInjector.constructed == 1
    assert harness.gate_calls, "the credential:use gate was never consulted"
    assert harness.gate_calls[0][0] == ["credential:use"]

    use_events = [e for e in harness.bus.events if e.type == EventType.CREDENTIAL_USE]
    assert len(use_events) == 1, "expected exactly ONE CREDENTIAL_USE event"
    payload = use_events[0].data
    assert payload["credential_name"] == CREDENTIAL_NAME
    assert payload["session_id"] == SESSION_ID
    assert "tool_name" in payload
    # Names only: the secret value is never placed on the bus.
    assert RAW_VALUE not in json.dumps(payload)


def test_denied_credential_use_refuses_and_never_reads_the_vault(harness, monkeypatch):
    monkeypatch.setattr(
        harness.gate_mod,
        "check_required_categories",
        lambda required, effective, **kw: (
            False,
            "Permission denied: Tool requires credential:use, but 'credential' "
            "is banned for this session.",
        ),
    )

    with pytest.raises(Exception) as excinfo:
        Agent._resolve_credential_placeholder(harness.agent, harness.config)

    assert "credential:use" in str(excinfo.value)
    assert RAW_VALUE not in str(excinfo.value)
    assert harness.config.api_key == "{{credential:%s}}" % CREDENTIAL_NAME
    assert _SpyInjector.constructed == 0, "the injector ran on a refused grant"
    assert harness.bus.events == [], "a refused call must not emit CREDENTIAL_USE"


def test_unavailable_gate_function_fails_closed(harness, monkeypatch):
    monkeypatch.setattr(harness.gate_mod, "check_required_categories", None)

    with pytest.raises(Exception) as excinfo:
        Agent._resolve_credential_placeholder(harness.agent, harness.config)

    message = str(excinfo.value)
    assert "credential:use" in message
    assert "unavailable" in message
    assert _SpyInjector.constructed == 0
    assert harness.bus.events == []


def test_unresolved_permission_profile_fails_closed(harness, monkeypatch):
    monkeypatch.setattr(
        harness.gate_mod, "get_effective_permissions", lambda *a, **k: None
    )

    with pytest.raises(Exception) as excinfo:
        Agent._resolve_credential_placeholder(harness.agent, harness.config)

    message = str(excinfo.value)
    assert "credential:use" in message
    assert "unavailable" in message
    assert _SpyInjector.constructed == 0
    assert harness.bus.events == []


# ── HOLE 2: ``SandboxedExecution._build_env`` credential scan ───────────────
#
# ``_build_env`` merged ``os.environ.copy()`` / ``extra_env`` into the child
# environment with NO credential-shaped scan, so an exported API token, a CI
# job token or a caller-supplied secret key reached the sandboxed child.  The
# rule mirrored here is the audited host-port rule 7 (imported, never copied):
#
# (a) every INHERITED key matching ``CREDENTIAL_SHAPED`` is removed;
# (b) a credential-shaped ``extra_env`` KEY is REFUSED, except the one audited
#     askpass carrier ``ASKPASS_SECRET_ENV``;
# (c) every other key -- and the carrier -- behaves exactly as before.

SANDBOX_FULL_PERMISSIONS = {
    "git": "read",
    "container": False,
    "network": "banned",
    "filesystem": "read",
    "system": "read",
    "execution": "banned",
}


def _sandbox_runner():
    return SandboxedExecution(
        session_permissions=SANDBOX_FULL_PERMISSIONS, logger=None
    )


def test_hole2_pattern_and_carrier_are_the_audited_objects_not_copies():
    """The pattern and the carrier must be the imported, audited ones."""
    import security.sandboxed_execution as sandboxed_execution

    assert sandboxed_execution.CREDENTIAL_SHAPED is CREDENTIAL_SHAPED
    assert sandboxed_execution.ASKPASS_SECRET_ENV == ASKPASS_SECRET_ENV
    assert ASKPASS_SECRET_ENV == "TM_GIT_ASKPASS_SECRET"


def test_hole2_inherited_credential_shaped_keys_are_dropped(monkeypatch):
    """An inherited credential-shaped key must not reach the child (F-A)."""
    monkeypatch.setenv("GITHUB_TOKEN", RAW_VALUE)
    monkeypatch.setenv(ASKPASS_SECRET_ENV, RAW_VALUE)
    monkeypatch.setenv("TM_REG_PLAIN_VAR", "kept")

    env = _sandbox_runner()._build_env(["echo"], strip_env=False, extra_env=None)

    assert "GITHUB_TOKEN" not in env
    assert ASKPASS_SECRET_ENV not in env
    assert RAW_VALUE not in env.values()
    # negative control: a non-credential inherited key still passes through
    assert env["TM_REG_PLAIN_VAR"] == "kept"


def test_hole2_stripped_branch_keeps_its_hardening():
    """Negative control: the stripped base env is untouched by the scan."""
    env = _sandbox_runner()._build_env(["git", "status"], strip_env=True, extra_env=None)

    assert env["HOME"] == "/dev/null"
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["GIT_CONFIG_GLOBAL"] == "/dev/null"


@pytest.mark.parametrize(
    "key", ["GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY", "DB_PASSWORD", "NPM_API_KEY"]
)
def test_hole2_extra_env_credential_shaped_key_is_refused(key):
    """A credential-shaped ``extra_env`` key is REFUSED, naming the rule."""
    with pytest.raises(ValueError) as excinfo:
        _sandbox_runner()._build_env(
            ["echo"], strip_env=True, extra_env={key: RAW_VALUE}
        )

    message = str(excinfo.value)
    assert key in message
    assert "credential" in message
    assert "rule 7" in message
    assert RAW_VALUE not in message, "the refused value must never be echoed"


def test_hole2_askpass_carrier_is_still_allowed_via_extra_env():
    """The one audited askpass carrier still passes in through extra_env."""
    env = _sandbox_runner()._build_env(
        ["git", "status"],
        strip_env=True,
        extra_env={ASKPASS_SECRET_ENV: RAW_VALUE},
    )

    assert env[ASKPASS_SECRET_ENV] == RAW_VALUE


def test_hole2_non_credential_extra_env_key_still_passes():
    """Negative control: a plain key is merged exactly as before."""
    env = _sandbox_runner()._build_env(
        ["echo"], strip_env=True, extra_env={"REG_TEST_VAR": "hello"}
    )

    assert env["REG_TEST_VAR"] == "hello"


# ===================================================================
# HOLE 3: the credential NAME itself is shape-checked, fail closed
# ===================================================================
#
# ``_validate_key`` guarded the filesystem (separators, ``..``, ``~``) but
# never the SHAPE of the name.  The name is handed to a child process verbatim
# as its environment KEY, so the ONE audited authority
# (``thoughtmachine.validation.CREDENTIAL_NAME_RE``) is imported -- never
# copied -- and a non-conforming name is refused with a message that names the
# allowed shape AND the offending name.


def test_hole3_injector_reuses_the_audited_validation_regex():
    """The injector must reuse the ONE audited regex object, not a copy."""
    import agent.credentials.injector as injector_module
    from thoughtmachine.validation import CREDENTIAL_NAME_RE

    assert injector_module.CREDENTIAL_NAME_RE is CREDENTIAL_NAME_RE


@pytest.mark.parametrize(
    "name", ["API_PROVIDER_KEY", "GITHUB_TOKEN", "A", "KEY_1", "A1_B2_C3"]
)
def test_hole3_conforming_name_passes_the_shape_check(name):
    """Positive control: a conforming UPPERCASE name is accepted."""
    from agent.credentials.injector import CredentialInjector

    CredentialInjector(WORKSPACE_ID)._validate_key(name)  # must not raise


@pytest.mark.parametrize(
    "name",
    [
        "github_token",  # lowercase
        "GitHub_Token",  # mixed case
        "aws-key",  # hyphen
        "openai.key",  # dot
        "1PASSWORD",  # leading digit
        "_PRIVATE_KEY",  # leading underscore
        "KEY WITH SPACE",  # space
    ],
)
def test_hole3_non_conforming_name_is_refused_naming_the_shape(name):
    """A non-conforming name raises CredentialError naming shape AND name."""
    from agent.credentials.injector import CredentialError, CredentialInjector
    from thoughtmachine.validation import CREDENTIAL_NAME_PATTERN

    injector = CredentialInjector(WORKSPACE_ID)
    with pytest.raises(CredentialError) as excinfo:
        injector._validate_key(name)

    message = str(excinfo.value)
    assert name in message, "the offending name must be named"
    assert "must match" in message, "the refusal must name the allowed shape"
    assert CREDENTIAL_NAME_PATTERN in message
    assert "uppercase" in message.lower()


@pytest.mark.parametrize("name", ["github_token", "aws-key"])
def test_hole3_shape_refusal_fires_through_resolve_and_inject(name):
    """The shape rule is enforced on the real entry points, not just the helper."""
    from agent.credentials.injector import CredentialError, CredentialInjector

    injector = CredentialInjector(WORKSPACE_ID)
    with pytest.raises(CredentialError, match="must match"):
        injector.resolve(name)
    with pytest.raises(CredentialError, match="must match"):
        injector.inject({"api_key": "{{credential:%s}}" % name})


def test_hole3_empty_name_keeps_its_existing_message():
    """The pre-existing empty-key refusal is unchanged (no message churn)."""
    from agent.credentials.injector import CredentialError, CredentialInjector

    with pytest.raises(CredentialError) as excinfo:
        CredentialInjector(WORKSPACE_ID)._validate_key("")

    assert str(excinfo.value) == "Invalid credential key: empty key"


@pytest.mark.parametrize(
    "key, expected",
    [
        ("a/b", "Invalid credential key: contains path separator"),
        ("a\\b", "Invalid credential key: contains path separator"),
        ("key\0", "Invalid credential key: contains null byte"),
        ("..escape", "Invalid credential key: contains '..'"),
        ("~home", "Invalid credential key: contains '~'"),
    ],
)
def test_hole3_existing_key_hygiene_messages_are_unchanged(key, expected):
    """The older checks still fire first with their exact historical text."""
    from agent.credentials.injector import CredentialError, CredentialInjector

    with pytest.raises(CredentialError) as excinfo:
        CredentialInjector(WORKSPACE_ID)._validate_key(key)

    assert str(excinfo.value) == expected
