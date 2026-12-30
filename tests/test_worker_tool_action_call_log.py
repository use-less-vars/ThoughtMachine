"""The ``tool call raw`` console line must name the Worker tool's action.

On 2026-12-26 the backend hung with three ``Worker`` tool calls unanswered.
The console line ``tool call raw name=Worker ... repaired=False`` recorded the
tool NAME but not WHICH action was called, so it was impossible to tell a
hung spawn from a hung query, check or stop.

``agent.core.tool_executor.execute_tool_calls`` now threads the call's PARSED
arguments into ``log_tool_call_raw``, which appends `` action=<name>`` to that
line for the ``Worker`` tool only.

SECURITY: only a short identifier action NAME may be logged.  A value that
does not match ``^[a-z][a-z0-9_]{0,32}$`` is logged as ``action=<omitted>``,
unparseable arguments as ``action=<unparsed>``, and no other argument content
(queries, paths, secrets) is ever placed on the line.  These tests assert that
absence explicitly.
"""

import io
import json
import logging
from contextlib import contextmanager

import pytest

import agent.core.tool_executor as tool_executor
from agent.core.tool_executor import ToolExecutor
from agent.logging import lifecycle

_CONSOLE_LOGGER_NAME = "thoughtmachine.lifecycle"


# --------------------------------------------------------------------------
# harness
# --------------------------------------------------------------------------

class _FakeConfig:
    """Minimal config stub for ToolExecutor."""

    workspace_path = None
    tool_output_token_limit = None

    def __init__(self, permissions=None):
        self.session_permissions = permissions


class _AllowAllState:
    """State stub that allows every tool (the gate is not under test)."""

    security_config = None

    def is_tool_allowed(self, tool_name):
        return True


@contextmanager
def _captured_lifecycle_console():
    """Capture the formatted ``thoughtmachine.lifecycle`` console lines."""
    stream = io.StringIO()
    handler = lifecycle._ClosedStreamSafeHandler(stream)
    console = logging.getLogger(_CONSOLE_LOGGER_NAME)
    console.addHandler(handler)
    try:
        yield stream
    finally:
        console.removeHandler(handler)


def _run_tool_call(tool_name, arguments_json):
    """Drive one tool call through execute_tool_calls; return the raw output."""
    executor = ToolExecutor(
        tool_classes=[],
        config=_FakeConfig(None),
        state=_AllowAllState(),
        logger=None,
        security_available=False,
        agent=None,
    )
    collected = []
    with _captured_lifecycle_console() as stream:
        executor.execute_tool_calls(
            [{
                "id": "call_1",
                "function": {"name": tool_name, "arguments": arguments_json},
            }],
            add_to_conversation_func=collected.append,
            session_id="sess-1",
        )
    return stream.getvalue()


def _tool_call_raw_line(output):
    lines = [ln for ln in output.splitlines() if "tool call raw" in ln]
    assert len(lines) == 1, "expected exactly one 'tool call raw' line, got: %r" % (lines,)
    return lines[0]


@pytest.fixture
def hermetic(tmp_path, monkeypatch):
    """Keep the raw-argument JSONL stream out of the real vault."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(tmp_path))
    yield tmp_path
    lifecycle.close_streams()


# --------------------------------------------------------------------------
# the three required behaviours
# --------------------------------------------------------------------------

class TestWorkerActionOnConsoleLine:
    def test_worker_query_call_logs_action_name_and_no_query_text(self, hermetic):
        """The action NAME is logged; the query text never reaches the line."""
        secret = "SECRET-QUERY-TEXT"
        output = _run_tool_call(
            "Worker",
            json.dumps({"action": "query", "worker_query": secret}),
        )
        line = _tool_call_raw_line(output)
        assert "action=query" in line
        # SECURITY: no argument content other than the action NAME is logged.
        assert secret not in line

    def test_existing_fields_and_order_are_preserved(self, hermetic):
        """The new field is APPENDED: name, tool_call_id, repaired, action."""
        output = _run_tool_call(
            "Worker",
            json.dumps({"action": "spawn", "worker_query": "SECRET-QUERY-TEXT"}),
        )
        line = _tool_call_raw_line(output)
        assert line.endswith(
            "tool call raw name=Worker tool_call_id=call_1 repaired=False action=spawn"
        )

    def test_worker_action_that_is_not_an_identifier_is_omitted(self, hermetic):
        """An action value carrying text is reported as <omitted>, never echoed."""
        ugly = "a b; rm -rf /"
        output = _run_tool_call(
            "Worker",
            json.dumps({"action": ugly, "worker_query": "SECRET-QUERY-TEXT"}),
        )
        line = _tool_call_raw_line(output)
        assert "action=<omitted>" in line
        assert ugly not in line
        assert "rm -rf" not in line
        assert "SECRET-QUERY-TEXT" not in line

    def test_non_worker_tool_call_line_is_unchanged(self, hermetic):
        """A non-Worker call gets no action field: its line keeps its shape.

        The call below even carries an ``action`` key, and the field is still
        absent -- the field is Worker-only.
        """
        output = _run_tool_call(
            "ReadFile",
            json.dumps({"action": "query", "path": "/tmp/SECRET-PATH"}),
        )
        line = _tool_call_raw_line(output)
        assert "action=" not in line
        assert "SECRET-PATH" not in line
        assert line.endswith(
            "tool call raw name=ReadFile tool_call_id=call_1 repaired=False"
        )


# --------------------------------------------------------------------------
# the other two dispositions
# --------------------------------------------------------------------------

class TestWorkerActionEdgeCases:
    def test_unparseable_arguments_log_unparsed(self, hermetic, monkeypatch):
        """JSON that neither parses nor repairs -> action=<unparsed>."""
        def _boom(_raw):
            raise ValueError("no repair available")

        monkeypatch.setattr(tool_executor, "repair_loads", _boom)
        output = _run_tool_call("Worker", '{"action": "query", SECRET-QUERY-TEXT')
        line = _tool_call_raw_line(output)
        assert "action=<unparsed>" in line
        assert "SECRET-QUERY-TEXT" not in line
        assert "repaired=True" in line

    def test_worker_call_with_no_action_key_adds_no_field(self, hermetic):
        """No action key -> no field (the line keeps its pinned shape)."""
        output = _run_tool_call("Worker", json.dumps({"worker_name": "w1"}))
        line = _tool_call_raw_line(output)
        assert "action=" not in line
        assert line.endswith(
            "tool call raw name=Worker tool_call_id=call_1 repaired=False"
        )

    @pytest.mark.parametrize(
        "value,expected",
        [
            ("query_2", " action=query_2"),
            ("Query", " action=query"),
            ("q" + "a" * 32, " action=q" + "a" * 32),        # 33 chars: still valid
            ("a" * 34, " action=<omitted>"),                 # too long for the rule
            ("a b; rm -rf /", " action=<omitted>"),          # spaces + shell metachars
            ("query\nstop", " action=<omitted>"),            # newline injection attempt
            ("1query", " action=<omitted>"),                 # must start with a letter
            ("", " action=<omitted>"),                       # empty
            (None, " action=<omitted>"),                     # null action
            ({"nested": "SECRET"}, " action=<omitted>"),     # non-string action
            (["SECRET"], " action=<omitted>"),               # non-string action
        ],
    )
    def test_action_value_sanitisation(self, value, expected):
        """Only a short identifier is echoed; everything else is <omitted>."""
        got = lifecycle._tool_action_field("Worker", {"action": value})
        assert got == expected
        # SECURITY: no argument content other than the action NAME leaks.
        assert "SECRET" not in got

    def test_field_is_worker_only(self):
        """Any other tool -- even one with an action key -- gets nothing."""
        assert lifecycle._tool_action_field("WorkingDocument", {"action": "append"}) == ""
        assert lifecycle._tool_action_field("ReadFile", {"action": "query"}) == ""
        assert lifecycle._tool_action_field("Worker", {"action": "spawn"}) == " action=spawn"

    def test_unparsed_and_missing_key_dispositions(self):
        assert lifecycle._tool_action_field("Worker", None) == " action=<unparsed>"
        assert lifecycle._tool_action_field("Worker", {"worker_name": "w"}) == ""
        assert lifecycle._tool_action_field("ReadFile", None) == ""


def test_non_dict_parsed_arguments_add_no_field():
    """A JSON scalar/array parse is not an action dict -> no field, no crash."""
    assert lifecycle._tool_action_field("Worker", ["SECRET"]) == ""
    assert lifecycle._tool_action_field("Worker", "SECRET") == ""
