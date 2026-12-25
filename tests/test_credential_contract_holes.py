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
