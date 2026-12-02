"""Frontend display helpers shared by the bridge and the session manager.

Both ``web_ui.backend.bridge`` and ``web_ui.backend.session_manager`` build the
frontend transcript, and both used to carry their own copy of the tool-call
serialisation below.  The copies had to stay byte-identical (the frontend
parses the string as JSON and the wire format must not drift), so the format now
has exactly one owner: this module.
"""

from __future__ import annotations

import json
from typing import Any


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
