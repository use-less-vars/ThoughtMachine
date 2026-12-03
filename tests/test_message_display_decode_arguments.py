"""Tests for ``message_display.decode_tool_arguments`` and its two callers.

The bug: a Respond answer reaches the UI only as the ``content`` string of a
``role: "tool_call"`` row, built by
``message_display.tool_call_display_content()`` -- ``json.dumps({"name": ...,
"arguments": <obj>})``.  Both row producers (``bridge`` and its
``session_manager`` twin) used to ``json.loads`` the provider's
``function.arguments`` string and, **on failure, keep the raw STRING** as
``arguments``.  The envelope then carried a string where an object belongs,
the frontend could not decode it, and the answer prose inside the payload was
lost -- the raw JSON was rendered instead.

``decode_tool_arguments`` is now the single owner of that decoding, and both
producers call it, so the two copy-paste twins cannot drift again.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import web_ui.backend.bridge as bridge_module
import web_ui.backend.session_manager as session_manager_module
from web_ui.backend.bridge import WebAgentBridge
from web_ui.backend.message_display import (
    decode_tool_arguments,
    tool_call_display_content,
)
from web_ui.backend.session_manager import SessionManager

PROSE = "Done \u2014 the guard is in place."
# The exact live shape: a Python ``repr`` of the payload dict (single quotes),
# with an em dash inside the prose.
REPR_ARGUMENTS = "{'content': '%s', 'response_type': 'answer'}" % PROSE

NORMALIZERS = [
    pytest.param(WebAgentBridge._normalize_for_frontend, id="bridge"),
    pytest.param(SessionManager._normalize_for_frontend, id="session_manager"),
]


def _envelope(tool_name, args_str):
    """Decode ``args_str`` and serialise the row content the UI receives."""
    obj, ok = decode_tool_arguments(args_str)
    return json.loads(tool_call_display_content(tool_name, obj)), ok


# ── T1: the live bug ────────────────────────────────────────────────────────


def test_repr_arguments_keep_the_answer_prose():
    """A single-quoted Python repr must still deliver the prose intact."""
    env, ok = _envelope("Respond", REPR_ARGUMENTS)

    assert ok is True
    assert len(env) == 2
    assert isinstance(env["arguments"], dict), (
        "arguments must be an object, not the raw provider string: "
        f"{env['arguments']!r}"
    )
    assert env["arguments"]["content"] == PROSE
    # The escape sequence must be gone: json.loads has to yield the real
    # em dash, not the six characters backslash-u-2-0-1-4.
    assert "\\u2014" not in env["arguments"]["content"]
    assert env["arguments"]["content"].count("\u2014") == 1
    assert env["name"] == "Respond"


# ── T2: unrecoverable payload ───────────────────────────────────────────────


def test_undecodable_arguments_become_an_error_object():
    """Undecodable input must produce an explicit error object, never a str."""
    env, ok = _envelope("Respond", "not json at all")

    assert ok is False
    assert len(env) == 2
    assert isinstance(env["arguments"], dict)
    assert not isinstance(env["arguments"], str)
    assert "arguments_error" in env["arguments"]
    assert env["arguments"]["raw_arguments"] == "not json at all"
    assert env["arguments"]["arguments_error"]


def test_truncated_object_shaped_payload_is_an_error():
    """A broken ``{...}`` must NOT be repaired into a fabricated object.

    ``fast_json_repair`` used to invent ``{'xxxx...': ''}`` here, which renders
    as if the arguments were fine -- the silent lie this decoder exists to
    remove.  The repair attempts are therefore gated on the payload being
    object-shaped, and this payload never closes its brace.
    """
    raw = '{"content": "Done \u2014 ' + "x" * 25000
    obj, ok = decode_tool_arguments(raw)

    assert ok is False
    assert isinstance(obj, dict)
    assert "arguments_error" in obj
    assert obj["raw_arguments"].startswith('{"content": "Done \u2014 ')
    # Not a fabricated mapping of the garbage back into the arguments slot.
    assert "content" not in obj
    assert set(obj) == {"arguments_error", "raw_arguments"}


def test_bare_prose_payload_is_an_error():
    """Non-object-shaped prose never reaches the repair helpers."""
    obj, ok = decode_tool_arguments("The guard is in place.")

    assert ok is False
    assert isinstance(obj, dict)
    assert set(obj) == {"arguments_error", "raw_arguments"}
    assert "not object-shaped" in obj["arguments_error"]


def test_object_shaped_but_unrecoverable_payload_keeps_the_json_error(monkeypatch):
    """An object-shaped payload that still fails names both facts in the reason."""
    import web_ui.backend.message_display as md

    # Neutralise the (aggressive) repo repair so the object-shaped failure path
    # is reached deterministically instead of depending on what fast_json_repair
    # can salvage.
    def _no_repair(text):
        raise ValueError("nope")

    monkeypatch.setattr(md, "_repo_repair_loads", lambda: _no_repair)

    obj, ok = md.decode_tool_arguments('{"a": 1 "b": 2}')

    assert ok is False
    assert "object-shaped but unrecoverable" in obj["arguments_error"]
    # The underlying json error text is preserved alongside the shape verdict.
    assert "Expecting" in obj["arguments_error"]
    assert set(obj) == {"arguments_error", "raw_arguments"}


def test_object_shaped_repairable_payloads_still_decode():
    """The hardening must not disable the useful repair case."""
    # Trailing comma inside the braces: strict JSON refuses it.
    obj, ok = decode_tool_arguments('{"a": 1,}')
    assert (obj, ok) == ({"a": 1}, True)

    # The single-quoted repr -- the live Respond case.
    obj, ok = decode_tool_arguments(REPR_ARGUMENTS)
    assert ok is True
    assert obj["content"] == PROSE


def test_repair_helper_is_gated_on_object_shape(monkeypatch):
    """The repo repair helper is only consulted for object-shaped payloads."""
    import web_ui.backend.message_display as md

    seen = []

    def _fake_repair(text):
        seen.append(text)
        return {"fabricated": True}

    monkeypatch.setattr(md, "_repo_repair_loads", lambda: _fake_repair)

    # Non-object-shaped: the helper must never be called, so nothing is invented.
    obj, ok = md.decode_tool_arguments("not json at all")
    assert ok is False
    assert "arguments_error" in obj
    assert seen == []

    # Object-shaped: the helper is still consulted (and its dict is used).
    obj, ok = md.decode_tool_arguments("{broken")
    assert ok is False, "payload does not close its brace, so it is not object-shaped"
    assert seen == []

    obj, ok = md.decode_tool_arguments("{broken: 1}")
    assert ok is True
    assert obj == {"fabricated": True}
    assert seen == ["{broken: 1}"]


def test_valid_json_that_is_not_an_object_is_an_error():
    """A JSON list is decodable but useless: still an error object."""
    obj, ok = decode_tool_arguments("[1, 2, 3]")

    assert ok is False
    assert isinstance(obj, dict)
    assert obj["raw_arguments"] == "[1, 2, 3]"


def test_oversized_raw_arguments_are_truncated():
    """The raw echo is capped at 20000 chars with a truncation marker."""
    # A payload no stage can make sense of (the repo repair helper below
    # also declines it), so the error shape -- with its capped raw echo -- is
    # what comes back.
    obj, ok = decode_tool_arguments("x" * 25000)

    assert ok is False
    assert obj["raw_arguments"].endswith("\u2026[truncated]")
    assert len(obj["raw_arguments"]) == 20000 + len("\u2026[truncated]")


# ── T3: regression -- valid JSON passes through unchanged ───────────────────


def test_json_arguments_pass_through_unchanged():
    payload = {"content": PROSE, "response_type": "answer"}
    obj, ok = decode_tool_arguments(json.dumps(payload))

    assert ok is True
    assert obj == payload

    env, _ = _envelope("Respond", json.dumps(payload))
    assert env["arguments"] == payload


def test_empty_arguments_are_an_empty_object():
    for value in (None, "", "   ", "{}"):
        assert decode_tool_arguments(value) == ({}, True)


def test_dict_arguments_are_returned_as_is():
    payload = {"content": PROSE}
    obj, ok = decode_tool_arguments(payload)

    assert ok is True
    assert obj is payload


# ── T4: anti-drift -- one helper object, shared by both producers ───────────


def test_both_producers_use_the_same_helper():
    """A future copy-paste twin would break this identity assertion."""
    assert (
        bridge_module.decode_tool_arguments
        is session_manager_module.decode_tool_arguments
    )
    assert (
        bridge_module.decode_tool_arguments is decode_tool_arguments
    )


# ── T5: the real row-building path of each producer ─────────────────────────


def _structured_history(args_str):
    return [
        {"role": "user", "content": "please answer"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "Respond", "arguments": args_str},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": "delivered"},
    ]


def _tool_call_rows(normalize, messages):
    return [m for m in normalize(messages) if m.get("role") == "tool_call"]


@pytest.mark.parametrize("normalize", NORMALIZERS)
def test_structured_row_carries_decodable_arguments(normalize):
    """The row each producer emits for a repr-style payload must be decodable."""
    rows = _tool_call_rows(normalize, _structured_history(REPR_ARGUMENTS))

    assert rows, "no tool_call row was produced"
    env = json.loads(rows[0]["content"])
    assert len(env) == 2
    assert isinstance(env["arguments"], dict)
    assert env["arguments"]["content"] == PROSE


@pytest.mark.parametrize("normalize", NORMALIZERS)
def test_structured_row_survives_undecodable_arguments(normalize):
    """An undecodable payload still yields a decodable envelope row."""
    rows = _tool_call_rows(normalize, _structured_history("not json at all"))

    assert rows, "no tool_call row was produced"
    env = json.loads(rows[0]["content"])
    assert isinstance(env["arguments"], dict)
    assert "arguments_error" in env["arguments"]


@pytest.mark.parametrize("normalize", NORMALIZERS)
def test_legacy_text_row_carries_decodable_arguments(normalize):
    """The old ``[Tool call: Name(...)]`` branch uses the same decoder."""
    history = [
        {"role": "user", "content": "please answer"},
        {"role": "assistant", "content": "[Tool call: Respond(%s)]" % REPR_ARGUMENTS},
    ]

    rows = _tool_call_rows(normalize, history)

    assert rows, "no tool_call row was produced from the legacy text form"
    env = json.loads(rows[0]["content"])
    assert isinstance(env["arguments"], dict)
    assert env["arguments"]["content"] == PROSE
