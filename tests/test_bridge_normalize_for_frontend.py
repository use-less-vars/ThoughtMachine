"""Tests for ``WebAgentBridge._normalize_for_frontend`` tool-only turns.

``web_ui/backend/bridge.py`` drops an assistant message whose ``content`` is
empty, via the gate at the top of the ``tool_calls`` branch::

    if role == "assistant" and msg.get("tool_calls"):
        assistant_msg = {k: v for k, v in msg.items() if k != "tool_calls"}
        if assistant_msg.get("content"):     # <-- drops tool-only turns
            normalized.append(assistant_msg)
        ...

A *tool-only* turn (assistant message whose ``content`` is empty and whose
work lives entirely in the top-level ``tool_calls`` list) therefore had its
assistant placeholder silently dropped.  The fix narrows the gate to

    if assistant_msg.get("content") or msg.get("tool_calls"):

so a tool-only turn survives, while a *genuinely* empty assistant turn
(no content and no tool calls) is still dropped by the sibling branch that
guards the plain-string path (``if isinstance(content, str) and
content.strip() == "": continue``) -- that sibling guard is untouched.

``_normalize_for_frontend`` is a ``@staticmethod`` on ``WebAgentBridge``; the
call form used below is ``WebAgentBridge._normalize_for_frontend(messages)``.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from web_ui.backend.bridge import WebAgentBridge


def _roles(messages):
    return [m.get("role") for m in messages]


def test_tool_only_assistant_message_survives():
    """An assistant message carrying only tool_calls must not be dropped."""
    messages = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": "Respond",
                        "arguments": "{\"message\": \"hi\"}",
                    },
                }
            ],
        }
    ]

    out = WebAgentBridge._normalize_for_frontend(messages)

    assistants = [m for m in out if m.get("role") == "assistant"]
    assert len(assistants) == 1, (
        "tool-only assistant message was dropped; got roles="
        f"{_roles(out)}"
    )
    # The tool call itself must still be surfaced as a tool_call entry.
    assert any(m.get("role") == "tool_call" for m in out), (
        f"tool_call entry missing; got roles={_roles(out)}"
    )


def test_genuinely_empty_assistant_message_is_dropped():
    """Empty content *and* no tool_calls must still be dropped (no over-narrowing)."""
    for msg in (
        {"role": "assistant", "content": ""},
        {"role": "assistant", "content": "", "tool_calls": []},
    ):
        out = WebAgentBridge._normalize_for_frontend([dict(msg)])
        assert all(m.get("role") != "assistant" for m in out), (
            f"genuinely-empty assistant message survived: {out!r}"
        )


# ── C28: tool_call_id propagation out of both normalizer copies ──────────────

import copy as _copy

import pytest

from web_ui.backend.session_manager import SessionManager

_MISSING = object()

NORMALIZERS = [
    pytest.param(WebAgentBridge._normalize_for_frontend, id="bridge"),
    pytest.param(SessionManager._normalize_for_frontend, id="session_manager"),
]


def _tc(call_id=_MISSING, name="Read", args='{"path": "a.txt"}'):
    call = {"type": "function", "function": {"name": name, "arguments": args}}
    if call_id is not _MISSING:
        call["id"] = call_id
    return call


def _by_role(messages, role):
    return [m for m in messages if m.get("role") == role]


@pytest.mark.parametrize("normalize", NORMALIZERS)
def test_structured_tool_calls_each_keep_their_real_id(normalize):
    out = normalize([
        {"role": "assistant", "content": "", "tool_calls": [_tc("call_a"), _tc("call_b")]},
    ])
    calls = _by_role(out, "tool_call")
    assert len(calls) == 2
    assert [m["tool_call_id"] for m in calls] == ["call_a", "call_b"]


@pytest.mark.parametrize("normalize", NORMALIZERS)
def test_tool_result_carries_the_same_id_as_its_call(normalize):
    out = normalize([
        {"role": "assistant", "content": "", "tool_calls": [_tc("call_x")]},
        {"role": "tool", "tool_call_id": "call_x", "content": "done"},
    ])
    call = _by_role(out, "tool_call")[0]
    result = _by_role(out, "tool_result")[0]
    assert call["tool_call_id"] == "call_x"
    assert result["tool_call_id"] == "call_x"


@pytest.mark.parametrize("normalize", NORMALIZERS)
def test_identical_duplicate_calls_get_distinct_ids(normalize):
    out = normalize([
        {"role": "assistant", "content": "", "tool_calls": [_tc(), _tc(), _tc()]},
    ])
    ids = [m["tool_call_id"] for m in _by_role(out, "tool_call")]
    assert len(ids) == 3
    assert len(set(ids)) == 3
    assert all(i.startswith("legacy:") for i in ids)


@pytest.mark.parametrize("normalize", NORMALIZERS)
@pytest.mark.parametrize("blank", [_MISSING, None, ""])
def test_missing_id_falls_back_to_unique_synthetic_id(normalize, blank):
    out = normalize([
        {"role": "assistant", "content": "", "tool_calls": [_tc(blank), _tc(blank)]},
    ])
    ids = [m["tool_call_id"] for m in _by_role(out, "tool_call")]
    assert len(ids) == 2
    assert ids[0] != ids[1]
    assert all(i.startswith("legacy:") for i in ids)


@pytest.mark.parametrize("normalize", NORMALIZERS)
def test_tool_result_without_id_gets_synthetic_id(normalize):
    out = normalize([{"role": "tool", "content": "orphan"}])
    result = _by_role(out, "tool_result")[0]
    assert result["tool_call_id"].startswith("legacy:")


@pytest.mark.parametrize("normalize", NORMALIZERS)
def test_legacy_text_tool_call_gets_stable_synthetic_id(normalize):
    history = [{"role": "assistant", "content": "[Tool call: Read({'path': 'a.txt'})]"}]
    first = [m["tool_call_id"] for m in _by_role(normalize(_copy.deepcopy(history)), "tool_call")]
    second = [m["tool_call_id"] for m in _by_role(normalize(_copy.deepcopy(history)), "tool_call")]
    assert len(first) == 1
    assert first[0].startswith("legacy:")
    assert first == second


def test_both_normalizers_agree_on_tool_call_ids():
    history = [
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": "", "tool_calls": [_tc("call_a"), _tc()]},
        {"role": "tool", "tool_call_id": "call_a", "content": "ok"},
        {"role": "tool", "content": "orphan"},
        {"role": "assistant", "content": "[Tool call: Read({'path': 'a.txt'})]"},
    ]
    bridge_out = WebAgentBridge._normalize_for_frontend(_copy.deepcopy(history))
    sm_out = SessionManager._normalize_for_frontend(_copy.deepcopy(history))
    assert bridge_out == sm_out


# ── Respond echo suppression (the reply rendered twice) ───────────────────

def _respond_turn(text, call_id="call_r", name="Respond",
                  args='{"message": "hello"}'):
    """One assistant turn that echoes ``text`` plus its Respond tool_result."""
    return [
        {
            "role": "assistant",
            "content": text,
            "tool_calls": [
                {"id": call_id, "type": "function",
                 "function": {"name": name, "arguments": args}},
            ],
        },
        {"role": "tool", "tool_call_id": call_id, "content": "hello"},
    ]


def test_respond_echo_duplicate_text_is_dropped():
    """(c) the echo row is dropped; the collapsed pair and card survive."""
    out = WebAgentBridge._normalize_for_frontend(_respond_turn("hello"))
    assert _by_role(out, "assistant") == []
    assert len(_by_role(out, "tool_call")) == 1
    assert _by_role(out, "tool_result")[0]["is_final"] is True


def test_respond_echo_duplicate_matches_after_whitespace_collapse():
    """(c) comparison is whitespace-collapsed on both sides."""
    out = WebAgentBridge._normalize_for_frontend(_respond_turn("  hello \n\n "))
    assert _by_role(out, "assistant") == []
    assert len(_by_role(out, "tool_result")) == 1


def test_respond_envelope_shaped_echo_is_dropped():
    """(b) a serialised Respond envelope echoed as text is dropped."""
    envelope = '{"name": "Respond", "arguments": {"content": "hello"}}'
    out = WebAgentBridge._normalize_for_frontend(_respond_turn(envelope))
    assert _by_role(out, "assistant") == []
    assert len(_by_role(out, "tool_call")) == 1


def test_non_respond_envelope_echo_is_kept():
    """(b) only Respond-shaped envelopes are dropped."""
    envelope = '{"name": "Read", "arguments": {"path": "a.txt"}}'
    out = WebAgentBridge._normalize_for_frontend(_respond_turn(envelope))
    assert len(_by_role(out, "assistant")) == 1


def test_prose_preamble_that_differs_from_the_card_is_kept():
    """Genuine prose that differs from the card must survive."""
    out = WebAgentBridge._normalize_for_frontend(
        _respond_turn("Let me check that first.")
    )
    assistants = _by_role(out, "assistant")
    assert len(assistants) == 1
    assert assistants[0]["content"] == "Let me check that first."


def test_blank_echo_row_paired_with_a_blank_card_is_dropped():
    """(a) an empty echo answering an empty card leaves no stray bubble."""
    turn = _respond_turn("   ")
    turn[1]["content"] = ""
    out = WebAgentBridge._normalize_for_frontend(turn)
    assert _by_role(out, "assistant") == []


def test_pending_final_does_not_leak_to_a_later_assistant():
    """The is_final flag applies to at most the immediately next message."""
    messages = _respond_turn("hello") + [
        {"role": "user", "content": "next"},
        {"role": "assistant", "content": "unrelated later answer"},
    ]
    out = WebAgentBridge._normalize_for_frontend(messages)
    assistants = _by_role(out, "assistant")
    assert len(assistants) == 1
    assert assistants[0].get("is_final") is False


def test_immediately_following_assistant_still_gets_is_final():
    """One-shot does not mean never: the next message still inherits it."""
    messages = _respond_turn("hello") + [
        {"role": "assistant", "content": "acknowledgement"},
    ]
    out = WebAgentBridge._normalize_for_frontend(messages)
    assert _by_role(out, "assistant")[0]["is_final"] is True


# ── the two normaliser copies must agree on echo suppression too ──────────

@pytest.mark.parametrize("echo", [
    "hello",                                                    # (c) duplicate
    "  hello \n ",                                             # (c) whitespace
    '{"name": "Respond", "arguments": {"content": "hello"}}',   # (b) envelope
    "Let me check that first.",                                 # kept preamble
])
def test_both_normalizers_agree_on_respond_echo_suppression(echo):
    """Bridge and SessionManager must suppress the identical echo rows."""
    history = [
        {"role": "user", "content": "go"},
        {
            "role": "assistant",
            "content": echo,
            "tool_calls": [
                {"id": "call_r", "type": "function",
                 "function": {"name": "Respond",
                              "arguments": '{"message": "hello"}'}},
            ],
        },
        {"role": "tool", "tool_call_id": "call_r", "content": "hello"},
        {"role": "user", "content": "next"},
        {"role": "assistant", "content": "later"},
    ]
    bridge_out = WebAgentBridge._normalize_for_frontend(_copy.deepcopy(history))
    sm_out = SessionManager._normalize_for_frontend(_copy.deepcopy(history))
    assert bridge_out == sm_out

    assert _by_role(bridge_out, "tool_result")[0]["is_final"] is True
    assistants = [m["content"] for m in _by_role(bridge_out, "assistant")]
    expected = (["Let me check that first."] if echo.startswith("Let") else []) + ["later"]
    assert assistants == expected



# ── Core-R1: is_system_notification is DECLARED, never sniffed ───────────────
#
# Both normaliser copies used to derive ``is_system_notification`` from the
# message *content* (the ``[System Notice:`` / ``[SYSTEM NOTIFICATION]``
# prefixes).  That is content-based derivation, which ``agent/core/message.py``
# forbids: the producer declares the flag (``make_system_notice``) and the
# transport must not guess it.  The sniff is deleted from both copies; the tests
# below pin the new contract and replace the two content-sniffing pins that used
# to live in ``web_ui/backend/tests/test_permission_routes.py``
# (``TestSystemNoticeNormalisation``).


@pytest.mark.parametrize("normalize", NORMALIZERS)
@pytest.mark.parametrize("content", [
    "[SYSTEM NOTIFICATION] legacy wording",
    "[System Notice: permissions changed]",
    "a real user message",
])
def test_undeclared_notice_prefix_is_not_flagged(normalize, content):
    """A notice-shaped *content* is not evidence: no flag means not a notice."""
    out = normalize([{"role": "user", "content": content}])
    assert len(out) == 1, out
    assert out[0]["is_system_notification"] is False, (
        f"content {content!r} was sniffed into a system notification: {out!r}"
    )


@pytest.mark.parametrize("normalize", NORMALIZERS)
def test_declared_notice_flag_is_preserved(normalize):
    """The producer's declaration survives normalisation untouched."""
    out = normalize([
        {"role": "user", "content": "permissions changed",
         "is_system_notification": True},
    ])
    assert out[0]["is_system_notification"] is True, out


@pytest.mark.parametrize("normalize", NORMALIZERS)
def test_notice_defaults_still_reach_every_row(normalize):
    """The setdefault loop that replaced the sniff still fills all three keys."""
    out = normalize([
        {"role": "user", "content": "[SYSTEM NOTIFICATION] legacy wording"},
        {"role": "assistant", "content": "acknowledged"},
    ])
    assert [m["is_system_notification"] for m in out] == [False, False]
    assert [m["is_final"] for m in out] == [False, False]
    assert [m["response_type"] for m in out] == [None, None]

