"""
test_null_event_bus.py — NullEventBus contract tests.

Verifies that:

1. ``NullEventBus.ask()`` returns ``"deny"`` instantly (no blocking).
2. ``check_required_categories`` with ``event_bus=NullEventBus()`` and
   an ``"ask"`` permission level returns denied immediately (no 120s timeout).
3. ``NullEventBus`` as ``event_bus=None`` still works for callers that
   do not need the prompt path (allow/deny-only checks).
"""

from __future__ import annotations

import time

import pytest

# sys.path is prepared by tests/security/conftest.py: it derives the repo root
# from its own __file__, drops the pytest-injected ``tests/`` directory and puts
# the sandbox /tmp/stubs fake agent package first when that directory exists.
# Never insert a literal container path here: "/workspace" resolves to the
# PARENT checkout when the suite runs from a git worktree, so the module
# imported another tree's security/tools/agent and still went green.
# Pinned by tests/test_import_provenance.py.


from agent.events import NullEventBus
from security.security_gate import (
    check_required_categories,
)


# ══════════════════════════════════════════════════════════════════════════
#  NullEventBus unit tests
# ══════════════════════════════════════════════════════════════════════════


class TestNullEventBusUnit:
    """Direct unit tests on NullEventBus itself."""

    def test_ask_returns_deny(self):
        """NullEventBus.ask() returns 'deny'."""
        bus = NullEventBus()
        result = bus.ask(("title", "message"))
        assert result == "deny"

    def test_ask_is_instant(self):
        """NullEventBus.ask() completes in under 0.1 seconds (no blocking)."""
        bus = NullEventBus()
        start = time.perf_counter()
        bus.ask(("some request", "details"))
        elapsed = time.perf_counter() - start
        assert elapsed < 0.1, (
            f"NullEventBus.ask() took {elapsed:.3f}s — should be instant"
        )

    def test_publish_does_not_raise(self):
        """NullEventBus.publish() silently discards without error."""
        bus = NullEventBus()
        bus.publish(None)
        bus.publish("anything")
        bus.publish(42)

    def test_publish_dict_does_not_raise(self):
        """NullEventBus.publish_dict() silently discards without error."""
        bus = NullEventBus()
        bus.publish_dict({})
        bus.publish_dict({"type": "test", "data": "value"})

    def test_subscribe_does_not_raise(self):
        """NullEventBus.subscribe() silently accepts without error."""
        bus = NullEventBus()
        bus.subscribe(None, lambda e: None)
        bus.subscribe()

    def test_unsubscribe_does_not_raise(self):
        """NullEventBus.unsubscribe() silently accepts without error."""
        bus = NullEventBus()
        bus.unsubscribe(None, lambda e: None)


# ══════════════════════════════════════════════════════════════════════════
#  Integration: check_required_categories × NullEventBus
# ══════════════════════════════════════════════════════════════════════════


class TestNullEventBusIntegration:
    """
    Integration tests that pass a real ``NullEventBus`` to the gate.

    The critical behaviour: when the effective permission is ``"ask"``,
    the gate would normally block on ``response_queue.get(timeout=120.0)``
    waiting for a human.  With ``NullEventBus`` (or ``None``) it must
    return ``(False, ...)`` immediately instead.
    """

    def test_ask_with_null_event_bus_returns_denied_instantly(self):
        """
        effective=``{"network": {"level": "ask", "policy": "ask"}}`` +
        ``event_bus=NullEventBus()`` → denied in under 1 second (no 120s wait).

        The stored flat ``"ask"`` grant migrates to the policy-axis pair
        (level ``ask``, policy ``ask``); the gate requires BOTH axes.
        """
        # Old pin: ``{"network": {"level": "ask", "policy": "ask"}}`` with the
        # requirement ``network:true``.  The effective profile is an ENTRY-POLICY
        # map now: ``network`` has the single entry ``use``, set to ``ask``.
        eff = {"network": {"use": "ask"}}
        bus = NullEventBus()

        start = time.perf_counter()
        ok, msg = check_required_categories(
            ["network:use"],
            eff,
            "NetworkTool",
            {},
            "Test tool requiring approval",
            bus,
        )
        elapsed = time.perf_counter() - start

        assert ok is False, "Should be denied with NullEventBus"
        assert elapsed < 1.0, (
            f"NullEventBus prompt path took {elapsed:.3f}s "
            f"— should return instantly without blocking"
        )
        assert "ask requires interactive approval; not available in worker context" in msg.lower(), (
            f"Message should explain why: {msg}"
        )

    def test_ask_with_event_bus_none_returns_denied_instantly(self):
        """
        effective=``{"network": {"level": "ask", "policy": "ask"}}`` +
        ``event_bus=None`` → denied in under 1 second (same early-exit path).
        """
        # Old pin: ``{"network": {"level": "ask", "policy": "ask"}}`` (see the
        # NullEventBus sibling above) -- now the entry-policy map.
        eff = {"network": {"use": "ask"}}

        start = time.perf_counter()
        ok, msg = check_required_categories(
            ["network:use"],
            eff,
            "NetworkTool",
            {},
            "Test tool requiring approval",
            None,
        )
        elapsed = time.perf_counter() - start

        assert ok is False, "Should be denied with event_bus=None"
        assert elapsed < 1.0, (
            f"event_bus=None prompt path took {elapsed:.3f}s "
            f"— should return instantly without blocking"
        )
        assert "ask requires interactive approval; not available in worker context" in msg.lower(), (
            f"Message should explain why: {msg}"
        )

    def test_ask_multi_category_with_null_bus(self):
        """
        Multiple 'ask' categories with NullEventBus → all denied immediately.
        """
        # Old pin: the two-axis pair dicts (``{"level": "ask", "policy": "ask"}``);
        # the effective profile is now one policy per ENTRY.
        eff = {
            "filesystem": {"write": "ask"},
            "network": {"use": "ask"},
        }
        bus = NullEventBus()

        start = time.perf_counter()
        ok, msg = check_required_categories(
            ["filesystem:write", "network:use"],
            eff,
            "MultiTool",
            {},
            "Multiple asks",
            bus,
        )
        elapsed = time.perf_counter() - start

        assert ok is False
        assert elapsed < 1.0
        # Message should mention all ask categories
        assert "filesystem:write" in msg
        assert "network:use" in msg

    def test_unsatisfiable_requirement_denied_before_null_bus_check(self):
        """
        The plain deny branch is reached *before* the NullEventBus early-exit.

        This test used to prove the same ordering via the (now deleted)
        worker ``permission_footprint`` overlay: a footprint narrowed the
        effective grant so the requirement became impossible, and the gate
        returned a plain deny instead of the ask/NullEventBus message.  With
        the overlay gone the pre-bus deny branch is still reachable -- by an
        unanswerable requirement in the effective dict itself.
        """
        # Old pin: a flat ``{"network": "write"}`` grant could not satisfy the
        # (now retired) ``network:outbound`` requirement, so the plain deny branch
        # answered.  The same pre-bus deny is reached now by an entry the session
        # policy explicitly DENIES: ``network:use`` -> plain deny, no ask, no bus.
        eff = {"network": {"use": "deny"}}
        bus = NullEventBus()

        ok, msg = check_required_categories(
            ["network:use"],
            eff,
            "WriteTool",
            {},
            "",
            bus,
        )
        # Denied straight away, by the deny branch rather than the ask branch.
        assert ok is False
        assert "denied" in msg.lower()
        assert "ask" not in msg.lower()

    def test_existing_callers_still_work(self):
        """
        Callers that pass ``event_bus=None`` and do **not** hit the
        ``"ask"`` path continue to work exactly as before.
        """
        # Old pin: the flat scalar grants ``{"filesystem": "write", "network": True}``.
        eff = {
            "filesystem": {"write": "allow"},
            "network": {"use": "allow"},
        }

        # allow
        ok, msg = check_required_categories(
            ["filesystem:write"], eff, "Tool", {}, "", None
        )
        assert ok is True

        # deny
        ok2, msg2 = check_required_categories(
            ["filesystem:read"],
            {"filesystem": {"read": "deny"}},
            "Tool",
            {},
            "",
            None,
        )
        assert ok2 is False

        # Multiple categories, all allowed
        ok3, _ = check_required_categories(
            ["filesystem:write", "network:use"],
            eff,
            "Tool",
            {},
            "",
            None,
        )
        assert ok3 is True

    def test_null_bus_with_no_ask_requirements(self):
        """
        When effective permissions are sufficient (no 'ask' triggered),
        NullEventBus behaves identically to None — returns (True, "").
        """
        eff = {"filesystem": "write"}
        bus = NullEventBus()

        ok, msg = check_required_categories(
            ["filesystem:write"], eff, "WriteTool", {}, "", bus
        )
        assert ok is True
        assert msg == ""
