"""A reply that has ended never publishes a still-running status.

The reply status is a terminal claim, and every reader downstream trusts it:
the job registry only advances on ``TERMINAL_STATUSES``, the dispatch
``_JOB_TERMINAL`` check skips a null status, and ``_reply_terminal_status()``
falls back to ``"completed"``. A producer that claims a still-running value
therefore publishes a turn that has already ended claiming it is still in
flight -- and the caller waits on an attempt that is over.

Both boundaries are guarded, and both are pinned here:

  * ``agent/core/agent.py`` (the ``agent_responded`` terminal of the Respond
    path) -- ``Respond`` takes ``status`` from the fixed vocabulary
    ``final | progress | timeout`` where ``final`` means "task complete", so
    the *normal* claim is ``final`` and ``None``/``progress`` are the rest.
    Only ``timeout`` (and the other genuinely terminal values) is a terminal
    token, so the raw claim must not be echoed verbatim.
  * ``tools/workspace/worker_thread.py`` (the reply envelope) -- the same
    claim arrives from the producer and used to be forwarded unchanged for
    anything but a null (the null case got its own backstop).

Both sites normalise rather than refuse, and both keep the producer's own
claim beside the published status as ``producer_status_claim``: the attempt
has already ended (each site sits on the path that publishes the finished
reply), so the status it can *evidence* is the one it publishes, and the
contradiction stays visible as data instead of being dropped or silently
overwritten.

Remove either guard and the corresponding table below fails.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from unittest import mock

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent.config.defaults import TERMINAL_STATUSES  # noqa: E402
from agent.config.models import AgentConfig  # noqa: E402
from agent.core.agent import Agent  # noqa: E402
from agent.core.llm_client import _to_canonical_tool_call  # noqa: E402
from agent.core.stream_events import Done, TextDelta, ToolCallComplete  # noqa: E402
from tools.workspace.job_registry import WorkerJobRegistry  # noqa: E402
from tools.workspace.worker import WorkerThread  # noqa: E402

_WS = "ws-terminal-status-guard"
SYS_PROMPT = "You are a helpful worker assistant."
# worker_thread.py:911 -- logger = logging.getLogger("tools.workspace.worker")
WORKER_LOGGER = "tools.workspace.worker"
NON_TERMINAL_WARNING = "is not terminal for a finished attempt"

# Claims a producer can make that are NOT terminal: 'final' and 'progress' are
# the Respond tool's own vocabulary for a finished-but-labelled reply, the rest
# are the still-running words the envelope readers recognise as in-flight.
STILL_RUNNING_CLAIMS = ("final", "progress", "partial", "running", "pending", "in_progress")
TERMINAL_CLAIMS = tuple(TERMINAL_STATUSES)


def _tool_call_event(name, arguments, call_id):
    wire = {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }
    canonical = _to_canonical_tool_call(wire)
    return ToolCallComplete(tool_call=canonical, parse_error=canonical.parse_error)


class _ScriptedLLM:
    def __init__(self, turns):
        self._turns = [list(turn) for turn in turns]
        self.calls = 0

    async def stream_completion(self, messages, tools=None, **kwargs):
        index = min(self.calls, len(self._turns) - 1)
        self.calls += 1
        for event in self._turns[index]:
            yield event


def _respond_terminal(respond_arguments):
    """Drive one real ``Agent.process_query`` turn ending in a Respond call."""
    agent = Agent(config=AgentConfig(api_key="test-key", enable_logging=False),
                  session_id="test-session")
    agent.llm_client.stream_completion = _ScriptedLLM([
        [
            TextDelta(text="working"),
            _tool_call_event("Respond", respond_arguments, "call_respond"),
            Done(),
        ],
        # Must NOT be reached: Respond owes the terminal for its own batch.
        [TextDelta(text="WRONG: loop continued"), Done()],
    ]).stream_completion

    events = list(agent.process_query("answer please"))

    terminals = [event for event in events if event.get("type") == "agent_responded"]
    assert len(terminals) == 1, [event.get("type") for event in events]
    return terminals[0]


class TestRespondTerminalIsTerminal:
    """agent/core/agent.py -- the Respond path's ``agent_responded`` status."""

    @pytest.mark.parametrize(
        "claimed,expected",
        [
            ("progress", "completed"),
            ("final", "completed"),
            (None, "completed"),
            # Respond's own vocabulary is `final | progress | timeout`, so
            # 'timeout' is the only terminal token a real Respond call can put
            # here; the guard leaves it alone (the other terminal values reach
            # this site only from a producer that is not Respond).
            ("timeout", "timeout"),
        ],
    )
    def test_published_status_is_terminal(self, claimed, expected):
        arguments = {"content": "the answer"}
        if claimed is not None:
            arguments["status"] = claimed

        terminal = _respond_terminal(arguments)

        assert terminal["status"] == expected, terminal
        assert terminal["status"] in TERMINAL_STATUSES, terminal
        assert terminal["content"] == "the answer", terminal

    @pytest.mark.parametrize("claimed", ["progress", "final", None])
    def test_rewritten_claim_is_preserved(self, claimed):
        """A normalised claim is carried, not dropped: the producer stays visible."""
        arguments = {"content": "the answer"}
        if claimed is not None:
            arguments["status"] = claimed

        terminal = _respond_terminal(arguments)

        assert terminal.get("producer_status_claim") == claimed, terminal

    @pytest.mark.parametrize("claimed", ["timeout"])
    def test_terminal_claim_passes_through_untouched(self, claimed):
        terminal = _respond_terminal({"content": "the answer", "status": claimed})

        assert terminal["status"] == claimed, terminal
        assert "producer_status_claim" not in terminal, terminal


class _FakeEventBus:
    """Callable stand-in for agent.events.EventBus (no real subscription)."""

    def __init__(self, *a, **k):
        pass

    def publish(self, *a, **k):
        return None


class _RecordingBus:
    """Records published events and dispatches them to subscribers."""

    def __init__(self):
        self.events = []
        self._callbacks = []

    def subscribe(self, event_type, callback):
        self._callbacks.append(callback)

    def publish(self, evt):
        self.events.append(evt)
        for cb in list(self._callbacks):
            try:
                cb(evt)
            except Exception:
                pass


class _FinishedProducer:
    """Agent stand-in for a FINISHED attempt with a controllable status claim.

    Same shape as the fake in tests/test_worker_envelope_status_invariant.py:
    ``process_query`` yields one ``agent_responded`` terminal and stops.
    Deliberately has NO ``state`` attribute: worker.py gates the per-query
    state reset on ``hasattr(self._agent, 'state')``.
    """

    def __init__(self, status=None):
        self._status = status

    def process_query(self, query):
        yield {
            "type": "agent_responded",
            "content": "final answer",
            "reasoning": "r",
            "status": self._status,
            "confidence": None,
            "meta": None,
        }


def make_thread(workspace_dir, name="w-terminal-guard", timeout=60, session_id="s1"):
    return WorkerThread(
        workspace_id=_WS,
        name=name,
        definition={"system_prompt": SYS_PROMPT},
        agent_config={"model": "gpt-4o"},
        workspace_dir=workspace_dir,
        session_id=session_id,
        timeout_seconds=timeout,
    )


class TestWorkerEnvelopeIsTerminal:
    """tools/workspace/worker_thread.py -- the reply envelope's status."""

    def setup_method(self):
        self.fake_bus = _RecordingBus()
        patchers = [
            mock.patch("tools.workspace.worker.EventBus", new=_FakeEventBus),
            mock.patch("tools.workspace.worker.register_worker_event_bus",
                       new=lambda *a, **k: None),
            mock.patch("tools.workspace.worker.unregister_worker_event_bus",
                       new=lambda *a, **k: None),
            mock.patch("tools.workspace.worker.global_event_bus", new=self.fake_bus),
        ]
        for patcher in patchers:
            patcher.start()
        registry = WorkerJobRegistry(event_bus=self.fake_bus)
        registry.ensure_subscribed()
        self._registry_patcher = mock.patch(
            "tools.workspace.worker._WORKER_JOB_REGISTRY", new=registry)
        self._registry_patcher.start()
        self._started = patchers

    def teardown_method(self):
        self._registry_patcher.stop()
        for patcher in self._started:
            patcher.stop()

    def _published_envelope(self, producer):
        """Run one query through the real run() loop; return the envelope it published."""
        with tempfile.TemporaryDirectory() as tmp:
            thread = make_thread(tmp)
            thread._agent = producer
            thread._input_queue.put(("job-env", "hello", None))
            thread._input_queue.put(None)
            thread.start()
            thread.join(timeout=15)
            assert not thread.is_alive(), "worker thread did not exit"
            payloads = []
            while not thread._output_queue.empty():
                payloads.append(thread._output_queue.get_nowait())
        assert payloads, "worker published no reply on the output queue"
        envelopes = [
            json.loads(payload)
            for payload in payloads
            if isinstance(payload, str) and payload.lstrip().startswith("{")
        ]
        envelopes = [e for e in envelopes if isinstance(e, dict) and "content" in e]
        assert envelopes, f"no envelope among published payloads: {payloads!r}"
        return envelopes[-1]

    @pytest.mark.parametrize("claim", STILL_RUNNING_CLAIMS)
    def test_non_terminal_claim_is_normalised_and_preserved(self, claim, caplog):
        with caplog.at_level("WARNING", logger=WORKER_LOGGER):
            envelope = self._published_envelope(_FinishedProducer(status=claim))

        assert envelope["status"] == "completed", envelope
        assert envelope["status"] in TERMINAL_STATUSES, envelope
        assert envelope["producer_status_claim"] == claim, envelope
        assert NON_TERMINAL_WARNING in caplog.text, caplog.text

    @pytest.mark.parametrize("claim", TERMINAL_CLAIMS)
    def test_terminal_claim_passes_through_untouched(self, claim):
        envelope = self._published_envelope(_FinishedProducer(status=claim))

        assert envelope["status"] == claim, envelope
        assert "producer_status_claim" not in envelope, envelope

    @pytest.mark.parametrize("claim", STILL_RUNNING_CLAIMS + TERMINAL_CLAIMS + (None,))
    def test_every_published_envelope_status_is_terminal(self, claim):
        """The invariant itself, over the whole claim vocabulary."""
        envelope = self._published_envelope(_FinishedProducer(status=claim))

        assert envelope["status"] in TERMINAL_STATUSES, envelope
        if envelope["status"] != claim:
            assert envelope.get("producer_status_claim") == claim, envelope
