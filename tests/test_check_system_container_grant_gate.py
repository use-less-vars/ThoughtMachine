"""LITERAL regression test: CheckSystem `containers` container-grant gate.

``effective_permissions['container']`` is an ENTRY MAP (``{"use": <policy>}``)
in the canonical profile.  A non-empty dict is TRUTHY even when its only entry
is ``deny``, so the historical ``if not sp.get("container"):`` early return was
bypassed and a policy-denied session enumerated the workspace's containers.
The gate now reads the grant through ``evaluate_entry_policy`` (the same
ordered layers the security gate uses), and fails closed on any error.

These tests are literal: the real ``_query_containers`` is called with an
injected ``effective_permissions`` and a FAKE ContainerManager, so they assert
both the refusal value AND that no manager was ever constructed.
"""

import pytest

from tools.workspace import check_system as cs_module
from tools.workspace.check_system import CheckSystem, _container_grant_allowed

_REFUSAL = {
    "containers": [],
    "count": 0,
    "reason": "no container permission",
    "status": "unavailable",
}


class _FakeManager:
    calls = []

    def __init__(self, **kwargs):
        type(self).calls.append(kwargs)

    def list_containers(self):
        return []

    def container_summary(self, container_id):
        return {}


@pytest.fixture
def fake_manager(monkeypatch):
    _FakeManager.calls = []
    monkeypatch.setattr(cs_module, "_ContainerManager", _FakeManager)
    return _FakeManager


def _query(effective_permissions):
    tool = CheckSystem(query="containers", effective_permissions=effective_permissions)
    return tool._query_containers("/tmp/ws")


# ── the gate itself ────────────────────────────────────────────────────────
def test_entry_map_deny_refuses_and_never_builds_a_manager(fake_manager):
    out = _query({"container": {"use": "deny"}})
    assert out == _REFUSAL
    assert fake_manager.calls == []


def test_entry_map_ask_refuses(fake_manager):
    """CheckSystem cannot prompt: an `ask` policy refuses."""
    out = _query({"container": {"use": "ask"}})
    assert out == _REFUSAL
    assert fake_manager.calls == []


def test_entry_map_allow_proceeds(fake_manager):
    out = _query({"container": {"use": "allow"}})
    assert out["status"] == "ok"
    assert out["containers"] == []
    assert len(fake_manager.calls) == 1


def test_legacy_scalar_false_refuses(fake_manager):
    out = _query({"container": False})
    assert out == _REFUSAL
    assert fake_manager.calls == []


def test_legacy_scalar_true_proceeds(fake_manager):
    out = _query({"container": True})
    assert out["status"] == "ok"
    assert len(fake_manager.calls) == 1


def test_missing_container_key_refuses(fake_manager):
    out = _query({"git": {"read": "allow"}})
    assert out == _REFUSAL
    assert fake_manager.calls == []


# ── helper unit assertions ─────────────────────────────────────────────────
@pytest.mark.parametrize(
    "effective,expected",
    [
        ({"container": {"use": "deny"}}, False),
        ({"container": {"use": "ask"}}, False),
        ({"container": {"use": "bogus"}}, False),
        ({"container": {"use": "allow"}}, True),
        ({"container": False}, False),
        ({"container": True}, True),
        ({}, False),
        (None, False),
    ],
)
def test_container_grant_allowed_literal(effective, expected):
    assert _container_grant_allowed(effective) is expected
