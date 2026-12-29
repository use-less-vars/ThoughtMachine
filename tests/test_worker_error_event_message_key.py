"""The worker boundary must surface the REAL provider-error text.

The defect this module pins
---------------------------
``agent/core/agent.py`` builds the agent's ``error`` event with the text under
``message`` (the ``except LLMError`` handler at the provider-error branch, the
``RateLimitExceeded`` handler, the ``UNEXPECTED_ERROR`` handler, the
``invalid_config`` handler and ``agent/controller``'s three ``_emit_event``
sites).  ``agent/events.py``'s ``ErrorEvent`` pydantic schema REQUIRES
``message``, the presenter's ``_process_error_event`` and the web bridge's
``_map_and_emit`` both READ ``message``.

``WorkerThread._run_tool_loop`` read ``event.get("error", "Unknown error")``
instead, so every LLM-error turn was reported to the caller as the literal
string ``"Unknown error"`` -- the provider's own text (e.g.
``APIConnectionError: Connection error.``) never left the worker.

What is pinned here
-------------------
1. An ``error`` event built the way ``agent.py`` builds it reaches the worker's
   reply carrying the provider's text (the real ``_run_tool_loop`` path, not a
   copy of the logic).
2. The ``CONTEXT_OVERFLOW`` error event -- the one producer that used to spell
   the text ``error`` -- carries ``message`` too.
3. No dual-key fallback: an ``error`` event that carries the text only under
   ``error`` must NOT be silently read (the operator forbade a silent
   ``event.get("message") or event.get("error")``).
4. Every ``{'type': 'error', ...}`` dict literal in the ``agent`` package keys
   the text as ``message`` and never as ``error``.

Construction is the ``_unstarted_thread`` + scripted-agent pattern of
``tests/test_worker_pause_midturn_cooperative.py``: no Docker, no network, no
live agent loop.
"""

from __future__ import annotations

_WS = "ws-test"

import ast
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools.workspace.worker_thread import WorkerThread

_ROOT = Path(__file__).resolve().parent.parent

# The provider text observed in the incident: the openai provider's
# APIConnectionError.  Deliberately distinctive so a failure says exactly what
# was lost.
PROVIDER_ERROR_TEXT = "APIConnectionError: Connection error."

# What the worker used to report instead.
LEGACY_BOGUS_TEXT = "Unknown error"


def _unstarted_thread(tmp_path) -> WorkerThread:
    """A REAL ``WorkerThread`` that is never ``start()``ed.

    ``_run_tool_loop`` is driven directly, so a live ``run()`` loop would only
    race the assertions by rewriting status.json on its own cadence.
    """
    return WorkerThread(workspace_id=_WS,
        name="test-worker-error-key",
        definition={"name": "test-worker-error-key",
                    "system_prompt": "You are a test worker."},
        agent_config={},
        workspace_dir=Path(tmp_path),
        session_id="sess-error-key",
        container_manager=None,
        max_container_count=4,
        max_token_usage=None,
        max_runtime_s=None,
    )


def _error_event_llm_error() -> dict:
    """The agent's LLM-error event, built exactly as ``agent.py`` builds it.

    Mirrors the ``except LLMError`` handler's ``event_dict`` literal (the same
    keys, the same spelling): the text lives under ``message``.
    """
    return {
        'type': 'error',
        'error_type': 'APICONNECTION',
        'message': PROVIDER_ERROR_TEXT,
        'stop_reason': 'error',
        'traceback': 'Traceback (most recent call last):\n  ...\n',
        'turn': 1,
        'context_length': 1234,
        'usage': {'input': 10, 'output': 5, 'total_input': 10, 'total_output': 5},
    }


def _error_event_context_overflow() -> dict:
    """The ``CONTEXT_OVERFLOW`` error event as its producer builds it."""
    return {
        'type': 'error',
        'error_type': 'CONTEXT_OVERFLOW',
        'message': PROVIDER_ERROR_TEXT,
        'stop_reason': 'context_full',
    }


class _ErrorEventAgent:
    """Agent stand-in whose turn yields exactly the events it is handed."""

    def __init__(self, events) -> None:
        self._events = list(events)
        self.queries = []

    def process_query(self, query: str):
        self.queries.append(query)
        for event in self._events:
            yield event


class _NullStateBridge:
    """Minimal stand-in for the presenter bridge (keeps it out of this test)."""

    context_length = 0


def _wire(thread: WorkerThread) -> list[tuple[str, dict]]:
    """Isolate the loop from the event bus and record what it publishes."""
    thread._state_bridge = _NullStateBridge()
    events: list[tuple[str, dict]] = []
    thread._publish_event = lambda etype, data: events.append((etype, dict(data)))
    return events


def _drive_error_event(tmp_path, event: dict) -> str:
    """Push one error event through the REAL ``_run_tool_loop`` and return the reply."""
    thread = _unstarted_thread(tmp_path)
    _wire(thread)
    thread._agent = _ErrorEventAgent([event])
    return thread._run_tool_loop("do the thing")


def test_provider_error_text_reaches_the_worker_reply(tmp_path):
    """An LLM-error event's ``message`` must reach the worker's reply verbatim."""
    reply = _drive_error_event(tmp_path, _error_event_llm_error())

    assert json.loads(reply) == {"error": PROVIDER_ERROR_TEXT}, (
        "the worker boundary lost the provider's error text: the tool loop "
        f"replied {reply!r} instead of the LLMError event's message "
        f"{PROVIDER_ERROR_TEXT!r}"
    )
    assert LEGACY_BOGUS_TEXT not in reply


def test_context_overflow_error_text_reaches_the_worker_reply(tmp_path):
    """The CONTEXT_OVERFLOW event carries the text under the same key."""
    reply = _drive_error_event(tmp_path, _error_event_context_overflow())

    assert json.loads(reply) == {"error": PROVIDER_ERROR_TEXT}, reply


def test_error_text_is_not_read_from_a_second_key(tmp_path):
    """No dual-key fallback: a lone ``error`` key is NOT the agent event's text.

    The canonical key is ``message`` for producers and readers alike.  A silent
    ``event.get("message") or event.get("error")`` would let two shapes drift
    apart again, so its absence is pinned here.
    """
    event = {"type": "error", "error_type": "APICONNECTION", "error": PROVIDER_ERROR_TEXT}

    reply = _drive_error_event(tmp_path, event)

    assert json.loads(reply) == {"error": LEGACY_BOGUS_TEXT}, reply


def _agent_error_event_dict_literals():
    """Every ``{'type': 'error', ...}`` dict literal in the ``agent`` package."""
    found = []
    for path in sorted((_ROOT / "agent").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue
            keys = [
                k.value for k in node.keys
                if isinstance(k, ast.Constant) and isinstance(k.value, str)
            ]
            is_error_event = any(
                isinstance(k, ast.Constant) and k.value == "type"
                and isinstance(v, ast.Constant) and v.value == "error"
                for k, v in zip(node.keys, node.values)
            )
            if is_error_event:
                found.append((path.relative_to(_ROOT).as_posix(), node.lineno, keys))
    return found


def test_every_agent_error_event_producer_keys_the_text_as_message():
    """One canonical key across the producers: ``message``, never ``error``."""
    producers = _agent_error_event_dict_literals()

    assert producers, (
        "no {'type': 'error', ...} dict literal found in the agent package -- "
        "this audit test has lost its subjects (renamed/moved producers?)"
    )
    bad = [
        f"{path}:{lineno} keys={keys}"
        for path, lineno, keys in producers
        if "message" not in keys or "error" in keys
    ]
    assert not bad, (
        "agent error events must key their text as 'message' only "
        "(ErrorEvent's schema, the presenter and the bridge all read 'message'):\n"
        + "\n".join(bad)
    )
