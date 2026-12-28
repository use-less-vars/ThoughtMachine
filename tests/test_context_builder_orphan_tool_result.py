"""A tool call whose result never landed KEEPS its call and gets a stand-in result.

THE LIVE FAILURE THIS PINS
--------------------------
``agent.py`` commits the assistant message (with its ``tool_calls``) BEFORE the
tools execute (``turn_transaction.commit_assistant_only()``).  When the turn is
interrupted / paused / stopped before the tool result is committed, the durable
history holds ``assistant(tool_calls=[...])`` with NO ``role: 'tool'`` message.

``ContextBuilder._cleanup_orphaned_tool_messages`` used to fix that by POPPING
the assistant's ``tool_calls`` (and warning that the result was an "EMPTY
assistant message").  That erased the only record that the call had ever been
made: the next generation saw an assistant message that read as if it had never
called anything, and reported the work as never attempted.

THE INVARIANT NOW
-----------------
The ``tool_calls`` stay, and ONE synthetic ``role: 'tool'`` message per missing
``tool_call_id`` is emitted -- in ``tool_calls`` order, where a real result
would have gone (after the assistant, before any deferred system notice).
Committed results are untouched.  The window is idempotent: a second pass sees
the synthesized result as the call's result and emits nothing further.

Deterministic throughout: no live LLM, no network, no sleeps.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List

# Imported first: breaks the circular import chain (see
# tests/test_turn_history_persistence.py).
from agent.core.message_utils import group_messages_into_turns as _  # noqa: F401
from session.context_builder import ContextBuilder, MISSING_TOOL_RESULT_CONTENT


# ── helpers ──────────────────────────────────────────────────────────────────

def _call(call_id: str, name: str = "Worker", arguments: str = "{}") -> Dict[str, Any]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


def _assistant(calls: List[Dict[str, Any]], content: str = "") -> Dict[str, Any]:
    return {
        "role": "assistant",
        "content": content,
        "reasoning_content": "",
        "tool_calls": calls,
    }


def _result(call_id: str, content: str = "done", name: str | None = None) -> Dict[str, Any]:
    msg: Dict[str, Any] = {
        "role": "tool",
        "tool_call_id": call_id,
        "content": content,
    }
    if name is not None:
        msg["name"] = name
    return msg


def _clean(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return ContextBuilder._cleanup_orphaned_tool_messages(list(messages))


def _tool_msgs(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [m for m in messages if m.get("role") == "tool"]


def _assistants_with_calls(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [m for m in messages if m.get("role") == "assistant" and m.get("tool_calls")]


# ── (a) one call, no result ──────────────────────────────────────────────────

def test_one_call_with_no_result_keeps_the_call_and_synthesizes_one_result(caplog):
    """The interrupted call survives, and its missing result is named."""
    history = [
        {"role": "system", "content": "You are ThoughtMachine."},
        {"role": "user", "content": "Resolve the merge conflict."},
        _assistant([_call("call_worker_1", "Worker")]),
        {"role": "user", "content": "What happened?"},
    ]

    with caplog.at_level(logging.DEBUG, logger="session.context_builder"):
        cleaned = _clean(history)

    assistants = _assistants_with_calls(cleaned)
    assert len(assistants) == 1, (
        f"the assistant lost its tool_calls, so the interrupted call is invisible "
        f"to the next generation: {cleaned}"
    )
    assert [tc["id"] for tc in assistants[0]["tool_calls"]] == ["call_worker_1"]

    tools = _tool_msgs(cleaned)
    assert len(tools) == 1, f"expected exactly one synthesized result, got {tools}"
    assert tools[0]["tool_call_id"] == "call_worker_1"
    assert tools[0]["content"] == MISSING_TOOL_RESULT_CONTENT
    assert "no result committed" in tools[0]["content"]

    # Where a real result would have gone: right after the assistant, before the
    # next user turn.
    at = cleaned.index(tools[0])
    assert cleaned[at - 1] is assistants[0]
    assert cleaned[at + 1]["role"] == "user"

    # The old behaviour's warning must not fire for this case.
    assert "EMPTY assistant message" not in caplog.text, caplog.text
    assert "Dropping tool_calls" not in caplog.text, caplog.text


# ── (b) two calls, one result ────────────────────────────────────────────────

def test_two_calls_with_one_result_leaves_it_untouched_and_synthesizes_the_other():
    """A committed result is evidence: never rewritten, never re-ordered away."""
    committed = _result("call_a", "the committed evidence", name="Worker")
    history = [
        {"role": "user", "content": "go"},
        _assistant([_call("call_a", "Worker"), _call("call_b", "Worker")]),
        committed,
        {"role": "user", "content": "next"},
    ]

    cleaned = _clean(history)

    assistants = _assistants_with_calls(cleaned)
    assert len(assistants) == 1
    assert [tc["id"] for tc in assistants[0]["tool_calls"]] == ["call_a", "call_b"]

    tools = _tool_msgs(cleaned)
    assert [t["tool_call_id"] for t in tools] == ["call_a", "call_b"], tools
    assert tools[0] is committed, "the committed result was replaced, not kept"
    assert tools[0]["content"] == "the committed evidence"
    assert tools[1]["content"] == MISSING_TOOL_RESULT_CONTENT
    # The existing results carry ``name``, so the stand-in names its call too.
    assert tools[1]["name"] == "Worker"
    assert len([t for t in tools if t["content"] == MISSING_TOOL_RESULT_CONTENT]) == 1


# ── (c) idempotent ───────────────────────────────────────────────────────────

def test_cleanup_is_idempotent():
    """Building twice must not multiply the synthesized results."""
    cases = [
        [
            {"role": "user", "content": "go"},
            _assistant([_call("call_only", "Worker")]),
            {"role": "user", "content": "next"},
        ],
        [
            {"role": "user", "content": "go"},
            _assistant([_call("call_a", "Worker"), _call("call_b", "Worker")]),
            _result("call_a", "the committed evidence"),
            {"role": "user", "content": "next"},
        ],
    ]
    for history in cases:
        once = _clean(history)
        twice = _clean(once)
        assert twice == once, (
            "a second pass changed the request: the synthesized result was not "
            f"recognised as the call's result.\nonce={once}\ntwice={twice}"
        )
        assert len(_tool_msgs(twice)) == len(_tool_msgs(once))


# ── (d) surrounding behaviour preserved ──────────────────────────────────────

def test_respond_answer_is_still_recovered_and_the_notice_follows_the_result():
    """Respond payloads still land in assistant content; notices stay last."""
    answer = "The answer to your first question is FORTY-TWO."
    notice = {
        "role": "user",
        "content": "[System Notice: paused by the user]",
        "is_system_notification": True,
    }
    history = [
        {"role": "user", "content": "What is the answer?"},
        _assistant([_call(
            "call_respond_1",
            "Respond",
            json.dumps({"content": answer, "response_type": "answer"}),
        )]),
        notice,
    ]

    cleaned = _clean(history)

    assistants = _assistants_with_calls(cleaned)
    assert [tc["id"] for tc in assistants[0]["tool_calls"]] == ["call_respond_1"]
    assert assistants[0]["content"] == answer, (
        "the Respond answer was not recovered into the assistant content"
    )

    # assistant -> synthesized result -> deferred notice (the notice is never
    # allowed to end the tool window).
    assert [m.get("role") for m in cleaned] == ["user", "assistant", "tool", "user"]
    assert cleaned[2]["tool_call_id"] == "call_respond_1"
    assert cleaned[2]["content"] == MISSING_TOOL_RESULT_CONTENT
    assert cleaned[3] is notice


def test_an_empty_assistant_message_with_no_tool_calls_is_left_alone():
    """The genuinely-empty-message path is untouched: nothing to synthesize."""
    history = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": ""},
        {"role": "user", "content": "are you there?"},
    ]
    assert _clean(history) == history
