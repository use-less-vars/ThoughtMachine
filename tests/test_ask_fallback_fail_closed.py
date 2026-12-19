"""``_request_security_prompt`` must FAIL CLOSED on every undecided path.

The legacy "ask" path (``thoughtmachine.security._request_security_prompt``,
reached from ``is_allowed`` for an ``ask`` policy) used to degrade to ALLOW
whenever it could not actually ask the user, and it read a live dict response
as consent.  These tests pin the fail-closed contracts:

A. no event system / ``global_event_bus is None`` -> DENY
B. publishing the SECURITY_PROMPT event raises -> DENY
C. live dict response ``{'approved': False, 'remember': False}`` -> DENY
D. non-bool ``approved`` (the string ``"false"``) -> DENY
E. legacy tuple response ``(False, False)`` -> DENY
F. positive control: dict ``{'approved': True, 'remember': False}`` -> ALLOW
G. no answer within the deadline -> DENY
"""

import threading
import time

import pytest

import thoughtmachine.security as _security_module
from agent.events import create_event as _create_event
from thoughtmachine.security import (
    _pending_security_requests,
    _pending_requests_lock,
    _prompt_cancelled,
    get_default_security_config,
    is_allowed,
    resolve_security_prompt,
)


# =========================================================================
# Harness
# =========================================================================

@pytest.fixture
def clean_prompts():
    """Reset the prompt machinery so ask-flow tests never leak pending state."""
    yield
    _prompt_cancelled.clear()
    with _pending_requests_lock:
        _pending_security_requests.clear()


class RespondingBus:
    """Event bus whose ``publish`` answers the prompt through ``responder``.

    Deterministic and single-threaded: ``publish`` runs to completion BEFORE
    the helper calls ``queue.get()``, so no thread and no timing race is
    needed.  ``responder`` receives the published ``request_id``.
    """

    def __init__(self, responder):
        self._responder = responder
        self.published = []

    def subscribe(self, *args, **kwargs):
        pass

    def publish(self, event):
        self.published.append(event)
        self._responder(event.data["request_id"])


def _wire(monkeypatch, responder):
    """Install a deterministic event bus + event factory on the module."""
    bus = RespondingBus(responder)
    monkeypatch.setattr(_security_module, "global_event_bus", bus)
    monkeypatch.setattr(_security_module, "EVENT_SYSTEM_AVAILABLE", True)
    monkeypatch.setattr(_security_module, "create_event", _create_event)
    return bus


def _ask_is_allowed():
    """Raise a real security prompt through the public ``is_allowed`` API.

    An explicit ``"ask"`` tool override is what makes ``is_allowed`` raise the
    prompt (the same path the live gate uses for an ``ask`` policy).
    """
    config = get_default_security_config()
    config["session_policy"]["tool_overrides"] = {"TestTool": "ask"}
    return is_allowed(
        agent_id="test-agent",
        tool_name="TestTool",
        security_config=config,
    )


# =========================================================================
# A. No event system -> DENY
# =========================================================================

class TestNoEventSystemDenies:
    def test_no_event_system_denies_ask_tool(self, monkeypatch, clean_prompts):
        monkeypatch.setattr(_security_module, "EVENT_SYSTEM_AVAILABLE", False)
        monkeypatch.setattr(_security_module, "global_event_bus", None)

        assert _ask_is_allowed() is False

    def test_none_event_bus_denies_ask_tool(self, monkeypatch, clean_prompts):
        monkeypatch.setattr(_security_module, "EVENT_SYSTEM_AVAILABLE", True)
        monkeypatch.setattr(_security_module, "global_event_bus", None)

        assert _ask_is_allowed() is False


# =========================================================================
# B. Event publish raises -> DENY
# =========================================================================

class TestEventPublishFailureDenies:
    def test_publish_raises_denies(self, monkeypatch, clean_prompts):
        def boom(request_id):
            raise RuntimeError("event bus exploded")

        _wire(monkeypatch, boom)

        assert _ask_is_allowed() is False
        # The dead request must not be left registered.
        with _pending_requests_lock:
            assert len(_pending_security_requests) == 0


# =========================================================================
# C/D/E/F. Response parsing (dict + tuple, strict bools) 
# =========================================================================

class TestResponseParsing:
    """The dict form (live web path) and the tuple form (legacy subscriber).

    ``resolve_security_prompt`` is the LIVE producer: the web UI's
    ``security_response`` websocket message lands there and it pushes a dict.
    The tuple form is what the event-bus subscriber
    ``_handle_security_response`` pushes.
    """

    def test_dict_deny_is_denied_through_live_producer(self, monkeypatch, clean_prompts):
        """{'approved': False, 'remember': False} must NOT read as approval.

        Iterating the dict yields its two keys — both truthy — which is how a
        user DENY used to be recorded as consent.
        """
        _wire(
            monkeypatch,
            lambda request_id: resolve_security_prompt(
                request_id, approved=False, remember=False
            ),
        )

        assert _ask_is_allowed() is False

    def test_non_bool_approved_is_denied(self, monkeypatch, clean_prompts):
        """``approved: "false"`` is a truthy non-bool — not consent."""
        _wire(
            monkeypatch,
            lambda request_id: resolve_security_prompt(request_id, approved="false"),
        )

        assert _ask_is_allowed() is False

    def test_legacy_tuple_deny_is_denied(self, monkeypatch, clean_prompts):
        """The tuple form pushed by ``_handle_security_response`` still works."""
        def push_tuple(request_id):
            with _pending_requests_lock:
                q = _pending_security_requests[request_id]
            q.put((False, False))

        _wire(monkeypatch, push_tuple)

        assert _ask_is_allowed() is False

    def test_dict_approve_is_approved(self, monkeypatch, clean_prompts):
        """Positive control: the fix must not deny everything."""
        _wire(
            monkeypatch,
            lambda request_id: resolve_security_prompt(
                request_id, approved=True, remember=False
            ),
        )

        assert _ask_is_allowed() is True


# =========================================================================
# G. Timeout -> DENY
# =========================================================================

class TestTimeoutDenies:
    def test_timeout_denies(self, monkeypatch, clean_prompts):
        """A prompt nobody answers is DENIED, and the wait is bounded."""
        monkeypatch.setattr(_security_module, "_SECURITY_PROMPT_TIMEOUT", 0.2)

        # A bus that delivers the prompt but nobody ever answers it.
        _wire(monkeypatch, lambda request_id: None)

        started = time.monotonic()
        assert _ask_is_allowed() is False
        elapsed = time.monotonic() - started
        assert elapsed < 5.0, f"wait was not bounded by the timeout: {elapsed}s"
        with _pending_requests_lock:
            assert len(_pending_security_requests) == 0
