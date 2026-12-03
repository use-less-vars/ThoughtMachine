"""Frontend display helpers shared by the bridge and the session manager.

Both ``web_ui.backend.bridge`` and ``web_ui.backend.session_manager`` build the
frontend transcript, and both used to carry their own copy of the tool-call
serialisation below.  The copies had to stay byte-identical (the frontend
parses the string as JSON and the wire format must not drift), so the format now
has exactly one owner: this module.
"""

from __future__ import annotations

import ast
import json
from typing import Any

# The envelope's ``arguments`` value must stay small enough to survive a
# WebSocket frame even when the provider handed us a runaway payload.
RAW_ARGUMENTS_LIMIT = 20000


def tool_call_display_content(tool_name: str, arguments: Any) -> str:
    """Serialise one tool call for a frontend ``tool_call`` bubble.

    The output is exactly ``json.dumps({"name": <tool_name>, "arguments":
    <arguments>})`` with default ``json.dumps`` settings: key order ``name``
    then ``arguments``, ``ensure_ascii`` left on, default separators.  The
    frontend parses this string as JSON (``ToolCallContent`` /
    ``RespondToolCallContent``), so the format is part of the wire contract —
    change it only together with the frontend.
    """
    return json.dumps({"name": tool_name, "arguments": arguments})


def _arguments_error(reason: str, raw: str) -> dict:
    """The explicit error object used in place of undecodable arguments."""
    if len(raw) > RAW_ARGUMENTS_LIMIT:
        raw = raw[:RAW_ARGUMENTS_LIMIT] + "\u2026[truncated]"
    return {"arguments_error": reason, "raw_arguments": raw}


def _repo_repair_loads():
    """The repository's own lenient JSON parser, or ``None`` if unavailable.

    ``agent.core.tool_executor`` already depends on this repair (it is how the
    executor itself copes with malformed model JSON), so the display path
    reuses it instead of growing a second, drifting implementation.
    """
    try:
        from agent.core.tool_executor import repair_loads
    except Exception:
        return None
    return repair_loads


def decode_tool_arguments(args_str):
    """Decode a provider-supplied function.arguments string into a JSON-safe object.

    Returns (obj, decoded_ok). Never returns a bare string for arguments: an
    undecodable payload becomes an explicit error object, because the consumer
    treats a non-object `arguments` as 'unparseable envelope' and renders the
    whole wire payload in place of the answer.
    """
    if isinstance(args_str, dict):
        return args_str, True
    if args_str is None:
        return {}, True
    if not isinstance(args_str, str):
        args_str = str(args_str)
    text = args_str.strip()
    if not text or text == "{}":
        return {}, True

    json_error = None
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        json_error = exc
    else:
        if isinstance(parsed, dict):
            return parsed, True
        # Valid JSON that is not an object (number, list, bare string): the
        # consumer cannot mine an answer out of it, so report it explicitly.
        return _arguments_error(
            "tool arguments decoded to a JSON %s, not an object" % type(parsed).__name__,
            args_str,
        ), False

    # A single-quoted Python repr -- the observed live shape of a provider
    # that stringified a dict with ``repr`` instead of ``json.dumps``.
    try:
        literal = ast.literal_eval(text)
    except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
        literal = None
    if isinstance(literal, dict):
        return literal, True

    # The repair attempts below only make sense for an object-shaped payload (a
    # broken ``{...}``).  Handing them anything else invites a *fabricated*
    # object -- fast_json_repair happily turns a truncated ``{xxxx...`` into
    # ``{'xxxx...': ''}`` -- which would render as if the arguments were fine,
    # the exact silent lie this decoder exists to remove.  So: gate them.
    object_shaped = text.startswith("{") and text.endswith("}")

    if object_shaped:
        repair_loads = _repo_repair_loads()
        if repair_loads is not None:
            try:
                repaired = repair_loads(text)
            except Exception:
                repaired = None
            if isinstance(repaired, dict):
                return repaired, True

        # The repair the legacy text branch has always done, kept as the last
        # structured attempt so both branches share one implementation.
        try:
            quoted = json.loads(text.replace("'", '"'))
        except (json.JSONDecodeError, TypeError, ValueError):
            quoted = None
        if isinstance(quoted, dict):
            return quoted, True

    detail = "payload is not object-shaped" if not object_shaped else (
        json_error if json_error is not None else "unrecognised payload"
    )
    if object_shaped and json_error is not None:
        detail = f"{json_error}; payload is object-shaped but unrecoverable"
    reason = "tool arguments were not decodable JSON (%s)" % detail
    return _arguments_error(reason, args_str), False
