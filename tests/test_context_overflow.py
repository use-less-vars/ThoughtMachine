"""Tests for ``agent/core/context_overflow.py``.

Two contracts are covered:

``is_context_length_error``
    Recognise the phrasings providers actually publish when they reject a
    request for LENGTH (and nothing else -- a false positive would prune
    history for an unrelated failure).

``prune_oldest``
    Shrink the history without corrupting the request: system prompts and the
    newest message survive, tool-call/result pairs stay together, the input is
    never mutated, and the caller learns how much was dropped.

No model context window is involved anywhere: the limit is whatever the user
declared as ``token_limit``.
"""
from __future__ import annotations

import pytest

from agent.core.context_overflow import (
    CONTEXT_LENGTH_MARKERS,
    is_context_length_error,
    prune_oldest,
)


# ─────────────────────────────────────────────────────────────────────────────
# is_context_length_error — true positives (one per known provider phrasing)
# ─────────────────────────────────────────────────────────────────────────────


class _ProvError(Exception):
    """Stand-in for a typed provider error carrying extra fields."""

    def __init__(self, message: str, code=None, body=None):
        super().__init__(message)
        self.code = code
        self.body = body


@pytest.mark.parametrize("marker", CONTEXT_LENGTH_MARKERS)
def test_every_declared_marker_is_recognised(marker):
    assert is_context_length_error(Exception(f"provider said: {marker} (try again)")) is True


def test_openai_error_message_is_recognised():
    exc = Exception(
        "This model's maximum context length is 128000 tokens. "
        "However, your messages resulted in 140000 tokens."
    )
    assert is_context_length_error(exc) is True


def test_openai_error_code_is_recognised():
    """The OpenAI client surfaces the reason on ``code``, not the message."""
    exc = _ProvError("Bad request", code="context_length_exceeded")
    assert is_context_length_error(exc) is True


def test_openai_hint_text_is_recognised():
    exc = Exception("Please reduce the length of the messages and try again.")
    assert is_context_length_error(exc) is True


def test_anthropic_prompt_too_long_is_recognised():
    exc = Exception("prompt is too long: 210000 tokens > 200000 maximum")
    assert is_context_length_error(exc) is True


def test_anthropic_input_plus_max_tokens_is_recognised():
    exc = Exception(
        "input length and `max_tokens` exceed context limit: 190000 + 20000 > 200000"
    )
    assert is_context_length_error(exc) is True


def test_nested_http_body_is_recognised():
    """A transport error keeps the provider JSON on ``body``/``response``."""
    exc = _ProvError(
        "400 Bad Request",
        body={"error": {"code": "context_length_exceeded", "message": "too long"}},
    )
    assert is_context_length_error(exc) is True


def test_matching_is_case_insensitive():
    assert is_context_length_error(Exception("PROMPT IS TOO LONG")) is True


# ─────────────────────────────────────────────────────────────────────────────
# is_context_length_error — negatives (must never trigger a prune)
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "exc",
    [
        Exception("rate limit exceeded, retry in 20s"),
        Exception("invalid api key"),
        Exception("connection reset by peer"),
        Exception(""),
        ValueError("boom"),
        RuntimeError("tool execution failed"),
        _ProvError("Bad request", code="invalid_request_error"),
        _ProvError("500", body={"error": {"code": "server_error"}}),
    ],
)
def test_other_errors_are_not_context_length_errors(exc):
    assert is_context_length_error(exc) is False


@pytest.mark.parametrize("value", [None, "", 0, object(), [], {}, b"", 3.5])
def test_non_exception_values_are_false_and_never_raise(value):
    assert is_context_length_error(value) is False


def test_hostile_str_never_raises():
    class Hostile:
        def __str__(self):  # pragma: no cover - exercised through the guard
            raise RuntimeError("no str for you")

        def __repr__(self):  # pragma: no cover
            raise RuntimeError("no repr for you")

    assert is_context_length_error(Hostile()) is False


def test_raising_attribute_never_raises():
    class Exploding(Exception):
        @property
        def body(self):  # pragma: no cover - exercised through the guard
            raise RuntimeError("attribute exploded")

    assert is_context_length_error(Exploding("ordinary failure")) is False


def test_deeply_nested_garbage_never_raises():
    payload = {"a": [{"b": ({"c": object()},)}], "d": {1: None}}
    exc = _ProvError("nope", body=payload)
    assert is_context_length_error(exc) is False


# ─────────────────────────────────────────────────────────────────────────────
# prune_oldest — shape guarantees
# ─────────────────────────────────────────────────────────────────────────────


def _user(n: int) -> dict:
    return {"role": "user", "content": f"user-{n}"}


def _assistant(n: int) -> dict:
    return {"role": "assistant", "content": f"assistant-{n}"}


def _tool_calls(n: int) -> dict:
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"id": f"call-{n}", "function": {"name": "read_file"}}],
    }


def _tool_result(n: int) -> dict:
    return {"role": "tool", "tool_call_id": f"call-{n}", "content": "result"}


def _system(text: str = "SYSTEM") -> dict:
    return {"role": "system", "content": text}


def test_empty_history_is_a_no_op():
    kept, dropped = prune_oldest([])
    assert (kept, dropped) == ([], 0)


def test_drops_the_oldest_messages_and_keeps_the_newest():
    history = [_system()] + [_user(i) for i in range(10)]
    kept, dropped = prune_oldest(history)

    assert dropped == 1
    assert len(kept) == len(history) - 1
    # The oldest real message goes...
    assert _user(0) not in kept
    # ...the newest stays, as does the system prompt.
    assert kept[-1] == _user(9)
    assert any(msg["role"] == "system" for msg in kept)


def test_default_fraction_is_ten_percent():
    history = [_user(i) for i in range(20)]
    _, dropped = prune_oldest(history)
    assert dropped == 2  # round(20 * 0.10)


def test_system_messages_are_never_dropped():
    history = [_system("first"), _user(0), _system("second"), _user(1), _user(2)]
    kept, dropped = prune_oldest(history, fraction=1.0)

    assert dropped >= 1
    assert [msg for msg in kept if msg["role"] == "system"] == [
        _system("first"),
        _system("second"),
    ]
    assert kept[-1] == _user(2)


def test_an_assistant_tool_call_and_its_results_move_together():
    history = [
        _user(0),
        _tool_calls(1),
        _tool_result(1),
        _assistant(1),
        _user(2),
    ]
    kept, dropped = prune_oldest(history, fraction=0.4)

    assert dropped == 3  # user-0 plus the two-message tool pair
    assert kept == [_assistant(1), _user(2)]
    # No half-pair survived: no tool result without its assistant carrier.
    assert not any(msg["role"] == "tool" for msg in kept)


def test_a_tool_pair_is_never_split_even_when_it_is_the_only_candidate():
    history = [_tool_calls(1), _tool_result(1), _user(9)]
    kept, dropped = prune_oldest(history, fraction=1.0)

    assert dropped == 2
    assert kept == [_user(9)]


def test_the_input_list_is_never_mutated():
    history = [_system()] + [_user(i) for i in range(10)]
    before = list(history)

    kept, _ = prune_oldest(history)

    assert history == before
    assert len(history) == 11
    assert kept is not history


def test_nothing_droppable_returns_the_history_unchanged():
    history = [_system(), _user(0)]
    kept, dropped = prune_oldest(history, fraction=1.0)

    assert dropped == 0
    assert kept == history
    assert kept is not history  # still a copy: the caller may store it


def test_a_single_message_is_never_dropped():
    history = [_user(0)]
    kept, dropped = prune_oldest(history, fraction=1.0)

    assert dropped == 0
    assert kept == history


def test_at_least_one_real_exchange_survives():
    history = [_system(), _user(0), _assistant(0)]
    kept, _ = prune_oldest(history, fraction=1.0)

    assert [msg for msg in kept if msg["role"] != "system"], (
        "pruning must never empty the conversation of real exchanges"
    )


@pytest.mark.parametrize("fraction", [None, "garbage", 0, -1, float("nan"), float("inf")])
def test_garbage_fractions_degrade_to_the_default_and_never_raise(fraction):
    history = [_user(i) for i in range(10)]
    kept, dropped = prune_oldest(history, fraction=fraction)

    assert isinstance(kept, list)
    assert isinstance(dropped, int)
    assert dropped >= 1
    assert kept[-1] == _user(9)


def test_unreadable_entries_never_raise():
    history = [None, "not-a-message", {"role": "user", "content": "kept"}]
    kept, dropped = prune_oldest(history, fraction=0.5)

    assert isinstance(kept, list)
    assert isinstance(dropped, int)
    assert kept[-1] == {"role": "user", "content": "kept"}
