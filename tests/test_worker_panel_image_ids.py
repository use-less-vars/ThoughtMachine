"""test_worker_panel_image_ids.py -- image ids survive the WORKER panel path.

The main-turn path carries a tool result's image attachment ids on the
transcript tool message (``tool['images'] = [id, ...]``, see
``tools/tool_executor.py``) and the bridge forwards them to the frontend as
the message's ``images`` list (bare ids, the shape the frontend accepts after
#855).

The WORKER panel does not read the transcript: it renders the worker's event
stream.  Two fixed-key rebuilds sit on that stream and both used to drop the
ids:

  * ``Agent.process_query`` rebuilds each executed tool into a fixed-key
    ``{'name','arguments','result','success','error','turn','tool_call_id'}``
    and a fixed-key ``{'type':'tool_result', ...}`` event;
  * ``WorkerBusAdapter.forward_agent_event`` republishes the ``tool_result``
    with a fixed-key payload for the worker panel.

Both must now carry the SAME ``images`` key (same key, same shape: a list of
attachment id strings) and must never invent the key when there is no image.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

import pytest

from agent.core.agent import Agent
from agent.core.worker_context import WorkerContext
from agent.config.models import AgentConfig
from llm_providers.base import LLMProvider, ProviderConfig, LLMResponse
from llm_providers.factory import ProviderFactory

import tools.workspace.worker as worker_module


IMAGE_ID = "att_worker_panel_001"


class OneToolCallProvider(LLMProvider):
    """First call: one ``Thought`` tool call. Later calls: plain text."""

    def __init__(self, config: ProviderConfig) -> None:
        super().__init__(config)
        self.call_count = 0

    def chat_completion(self, messages, tools=None, **kwargs) -> LLMResponse:
        self.call_count += 1
        if self.call_count == 1:
            return LLMResponse(
                content="",
                reasoning="mock-reasoning",
                tool_calls=[
                    {
                        "id": "call_img_001",
                        "type": "function",
                        "function": {
                            "name": "Thought",
                            "arguments": json.dumps({"content": "looking at the screenshot"}),
                        },
                    }
                ],
                usage={"prompt_tokens": 10, "completion_tokens": 5},
                provider="imgtool",
                model="mock-model",
            )
        return LLMResponse(
            content="Done.",
            reasoning="mock-reasoning-final",
            tool_calls=None,
            usage={"prompt_tokens": 5, "completion_tokens": 3},
            provider="imgtool",
            model="mock-model",
        )

    def count_tokens(self, messages, tools=None) -> int:
        return 42


@pytest.fixture
def register_img_provider(monkeypatch):
    monkeypatch.setattr(
        ProviderFactory,
        "_providers",
        {**(ProviderFactory._providers or {}), "imgtool": OneToolCallProvider},
    )


def _run_agent_with_tool_images(monkeypatch, images: Optional[List[str]]) -> Dict[str, Any]:
    """Run the real ``Agent.process_query`` rebuild and return the tool_result event.

    ``images`` is what the executor hands back on the tool entry; ``None`` is
    the control (a tool that attached nothing).
    """
    ctx = WorkerContext(session_id="worker-panel-img-001")
    config = AgentConfig(
        api_key="sk-test-workerpanel",
        base_url="http://localhost:9999",
        model="mock-model",
        provider_type="imgtool",
        enabled_tools=["Thought"],
        system_prompt="You are a helpful assistant.",
        max_turns=2,
        enable_logging=False,
    )
    agent = Agent(config, session=ctx)

    def fake_execute(tool_calls, add_to_conversation_func=None, **kwargs):
        add_to_conversation_func({
            "role": "tool",
            "tool_call_id": "call_img_001",
            "content": "attached",
        })
        entry = {
            "name": "ViewImageTool",
            "arguments": "{}",
            "result": "attached",
            "tool_call_id": "call_img_001",
            "success": True,
        }
        if images is not None:
            entry["images"] = list(images)
        return [entry], False, None, None, None

    monkeypatch.setattr(agent.tool_executor, "execute_tool_calls", fake_execute)

    events = list(agent.process_query("what is in the screenshot?"))
    return next(e for e in events if e.get("type") == "tool_result")


class TestWorkerBusAdapterToolResultImages:

    @staticmethod
    def _adapter(published):
        class FakeBus:
            def publish(self, event):
                published.append((
                    event.type.value if hasattr(event.type, "value") else str(event.type),
                    event.data,
                ))

        return worker_module.WorkerBusAdapter(event_bus=FakeBus(), worker_name="w1")

    def test_tool_result_keeps_image_ids(self):
        """(positive) the relayed worker tool_result carries the ids."""
        published = []
        adapter = self._adapter(published)

        adapter.forward_agent_event({
            "type": "tool_result",
            "tool_name": "ViewImageTool",
            "result": "attached",
            "success": True,
            "tool_call_id": "call_img_001",
            "images": [IMAGE_ID],
        })

        payload = next(d for t, d in published if t == "tool_result")
        assert payload["images"] == [IMAGE_ID], payload

    def test_tool_result_without_images_has_no_images_key(self):
        """(control) no ids -> the key is never invented."""
        published = []
        adapter = self._adapter(published)

        adapter.forward_agent_event({
            "type": "tool_result",
            "tool_name": "Thought",
            "result": "ok",
            "success": True,
            "tool_call_id": "call_img_002",
        })

        payload = next(d for t, d in published if t == "tool_result")
        assert "images" not in payload, payload


@pytest.mark.usefixtures("register_img_provider")
class TestAgentToolResultEventImages:

    def test_tool_result_event_keeps_image_ids(self, monkeypatch):
        """(positive) agent.py's rebuild keeps the executor's image ids."""
        event = _run_agent_with_tool_images(monkeypatch, [IMAGE_ID])

        assert event["images"] == [IMAGE_ID], event
        # The rest of the fixed-key payload is untouched.
        assert event["tool_call_id"] == "call_img_001", event
        assert event["result"] == "attached", event

    def test_tool_result_event_without_images_has_no_images_key(self, monkeypatch):
        """(control) no ids -> no ``images`` key on the event."""
        event = _run_agent_with_tool_images(monkeypatch, None)

        assert "images" not in event, event
