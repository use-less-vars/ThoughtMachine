"""
OpenAI-compatible provider implementation.
Works with OpenAI, DeepSeek, OpenCode/Big Pickle, and any OpenAI-compatible API.
"""
from typing import Dict, List, Any, Optional, AsyncIterator
import asyncio
import base64
import json
import logging
import time
import os
import sys
from openai import OpenAI, AsyncOpenAI, APIError, RateLimitError, APIConnectionError
try:
    from openai import APITimeoutError
except ImportError:  # pragma: no cover - SDK < 1.0
    class APITimeoutError(APIError):  # never raised by old SDKs
        pass
import tiktoken
from .base import (
    LLMProvider,
    ProviderConfig,
    LLMResponse,
    _redact_headers,
    catalogue_vendor,
    model_supports_images,
    reasoning_effort_applicability,
)
from .model_catalogue import get_model
from agent.config.secret import reveal_secret
from .exceptions import ProviderError, RateLimitExceeded, AuthenticationError, TokenLimitExceededError, ProviderTimeoutError
from agent.core.ir import CanonicalToolCall, UnsupportedContentError
from agent.core import image_store
from agent.core.image_store import (
    IMAGE_UNAVAILABLE_PLACEHOLDER,
    IMAGE_UNSUPPORTED_PLACEHOLDER,
)
from agent.core.token_counter import estimate_message_tokens
from agent.core.stream_events import TextDelta, ReasoningDelta, ToolCallStart, ToolCallArgumentsDelta, ToolCallComplete, UsageUpdate, Interrupted, Done, StreamEvent
from agent.logging import log

# Streaming retry policy. The provider owns streaming retries so that a
# single budget covers them; the SDK clients are pinned at max_retries=0
# for the same reason (otherwise one attempt can be retried twice, once by
# each layer). Waits are 1s, 2s, 4s, ... capped at
# _RETRY_BACKOFF_MAX_SECONDS, and the whole retry sequence is additionally
# bounded by _RETRY_TOTAL_BUDGET_SECONDS so that a provider which hangs on
# every attempt cannot pin the turn for minutes.
_RETRY_BACKOFF_BASE_SECONDS = 1.0
_RETRY_BACKOFF_MAX_SECONDS = 8.0
_RETRY_TOTAL_BUDGET_SECONDS = 30.0

logger = logging.getLogger(__name__)

# Models already reported as having no pricing entry, so cost reporting warns
# once per model rather than once per response.
#
# Two facts decide what "no pricing entry" means here, and both are load-bearing:
#
# * ``provider_type`` is a PROTOCOL, not a vendor.  The profiles in this tree
#   carry ``openai_compatible`` / ``anthropic`` (see
#   ``llm_providers/protocol_specs.PROTOCOLS`` and ``derive_provider_type``), and
#   ``catalogue_vendor`` only accepts a string the catalogue already knows as a
#   vendor id -- it will not guess.  So for the whole OpenAI-compatible family
#   no vendor resolves, the catalogue tier of ``_calculate_cost`` is skipped, and
#   the deprecated ``PRICING`` table is what prices those models.  Plumb real
#   vendor identity from the profile and that table can go.
# * the catalogue is FORWARD-DATED (it names gpt-5/gpt-6-era ids), so historical
#   models such as ``deepseek-reasoner`` or the Claude 3 family are legitimately
#   absent from it.  Absent means unpriced -- 0.0 plus one warning -- and never a
#   substituted rate: a wrong number is worse than a missing one.
_warned_unpriced_models = set()

# Image ids already reported as unresolvable, so a transcript replayed on every
# turn warns once per image instead of once per turn.
_warned_missing_images = set()

# Images already reported as unsendable to a given model, keyed by
# ``(model, image_id)``.  Keyed by model as well as id because one image can be
# unsendable to the current model and perfectly sendable after a switch to a
# vision-capable one; the second case deserves its own (single) warning rather
# than being suppressed by the first.
_warned_unsupported_images = set()

# Canonical audit marker set by the save-time retention pass
# (``session/image_retention.py``): the ids were released from the durable
# transcript and the message ``content`` was left exactly as the user typed it.
# Like every other adapter, this one only ever tests it for truthiness -- the
# value records why the ids went, not something to interpret here.
_TOMBSTONE_KEY = 'images_tombstoned'


def _resolve_image_id(entry: Any) -> Optional[str]:
    """Return the image id carried by one ``images`` entry.

    Entries are ids (``str``); a dict with an ``id`` key is tolerated because
    the frontend may hand over the richer upload descriptor instead.  The
    legacy ``image_id`` key is accepted too so a transcript or message built
    before the metadata key was renamed still resolves to its bytes rather
    than silently degrading to the placeholder.
    """
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        for key in ('id', 'image_id'):
            candidate = entry.get(key)
            if isinstance(candidate, str):
                return candidate
    return None


def _warn_unsendable_images(model: str, image_ids: List[Any]) -> None:
    """Log, once per ``(model, image)``, that an image is being withheld.

    The transcript is rebuilt on every turn, so an unguarded warning here would
    fill the log with one line per image per turn for the life of the session.
    """
    for entry in image_ids:
        image_id = _resolve_image_id(entry) or str(entry)
        key = (model, image_id)
        if key in _warned_unsupported_images:
            continue
        _warned_unsupported_images.add(key)
        log(
            'WARNING',
            'llm.openai',
            f'Pasted image {image_id} is not being sent: model {model!r} is not known '
            f'to accept image input. The model is told the screenshot cannot be viewed. '
            f'Switch to a vision-capable model to have it see the image.',
        )


_TOOL_ATTACHMENT_NOTE = 'Attached image from ViewImageTool'


def _tool_attachment_note(content: Any, image_ids: List[Any]) -> str:
    """Short text for the synthetic user message that carries a tool's image.

    Best-effort: a tool result is usually the JSON envelope carrying the
    workspace ``path``, but a non-JSON or path-less result must never make
    this raise (the adapter's one invariant is that nothing here raises for
    image content).
    """
    path = None
    if isinstance(content, str):
        try:
            payload = json.loads(content)
        except Exception:
            payload = None
        if isinstance(payload, dict):
            candidate = payload.get('path')
            if isinstance(candidate, str) and candidate.strip():
                path = candidate.strip()
    if path:
        return f'{_TOOL_ATTACHMENT_NOTE}: {path}'
    return _TOOL_ATTACHMENT_NOTE


#: Internal-only transcript roles that still have to reach the wire.
#:
#: ``paused_draft`` is a partial answer the user interrupted mid-stream: it is
#: model-facing history, but the OpenAI chat API accepts only
#: system/user/assistant/tool and rejects the WHOLE request (400) on anything
#: else.  Mapping it here, at the one outbound translation point for the OpenAI
#: family, is what keeps a paused transcript sendable; it is also what makes
#: this adapter agree with ``anthropic_provider._serialize_messages``, which
#: maps the same role to ``assistant``.
_WIRE_ROLE_OVERRIDES = {'paused_draft': 'assistant'}


def build_wire_messages(
    messages: List[Dict[str, Any]],
    *,
    model: str,
    supports_images: Optional[bool] = None,
    vendor: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Convert canonical messages into OpenAI chat-completions wire messages.

    Canonical messages reference pasted images by id (``{"images": [id]}``);
    the OpenAI wire format needs base64 data URLs in a content *block* list.
    This function performs that translation and is the only place the image
    bytes are touched on the way out.

    * A message with no ``images`` key is passed through untouched (the list is
      still rebuilt, so callers never mutate the caller's transcript).
    * A message whose ``images`` are all resolvable becomes
      ``content = [{'type': 'text', ...}] + [{'type': 'image_url', ...}, ...]``;
      the text block is omitted when the prompt is empty, because OpenAI
      rejects an empty text part.
    * An image whose bytes are gone (evicted from the ephemeral store, or a
      transcript replayed in a fresh process) is replaced by
      ``IMAGE_UNAVAILABLE_PLACEHOLDER`` text and logged once, so the model is
      told it cannot see the screenshot instead of the turn failing.
    * A message tombstoned at save time (``images_tombstoned`` with its ids
      released and ``content`` left as the user typed it) becomes
      ``content = [{'type': 'text', ...}, {'type': 'text', ...}]`` with a
      single ``IMAGE_UNAVAILABLE_PLACEHOLDER``; the bytes are gone for every
      model, so the capability branch is not consulted.
    * A ``role == 'tool'`` message that carries ``images`` (a ViewImageTool
      attachment) is NOT rewritten into a content block list: the chat API
      pairs a tool message with ``tool_call_id`` and takes its content as a
      string, so a block list there is a 400, not a degradation.  The tool
      message is emitted untouched (``images`` / ``images_tombstoned`` popped)
      and the attachment is carried by ONE synthetic user message immediately
      after it -- legal after a tool message, and folded into a user turn
      anyway by the Anthropic adapter.
    * An image the target model cannot receive is replaced by
      ``IMAGE_UNSUPPORTED_PLACEHOLDER`` text and logged once per image per
      model; its bytes are left in the store.  Refusing the conversation
      instead - the behaviour this replaced - made a session permanently
      unusable: the image stays in the persisted transcript, this function
      runs on every turn, so every later turn rebuilt the same request and
      raised the same error.  Withholding one image keeps the turn, the
      session, and the option of switching to a vision-capable model.

    Args:
        messages: Canonical messages.
        model: Target model, used for the capability check and the warning.
        supports_images: Configured capability override; ``None`` falls back to
            the model catalogue, then to the model-name heuristic in
            ``base.model_supports_images``.
        vendor: Catalogue vendor id for *model* (the profile's ``provider_type``
            when it is a catalogue vendor id - see ``base.catalogue_vendor``);
            ``None`` means "vendor unknown" and the name heuristic decides.

    Returns:
        A new list of messages in OpenAI wire format.

    Note:
        Nothing here raises for image content.  There is no image a text-only
        model can be sent and no conversation that has to be abandoned because
        one is in it; the canonical messages are untouched, so the image is
        still in the transcript and still resolvable from the store.
    """
    # A capability mismatch is degraded, never raised: this function rebuilds
    # the whole persisted transcript on every turn, so a raise here outlives the
    # paste that caused it and makes the session unusable for good.
    accepts_images = model_supports_images(model, supports_images, vendor=vendor)

    wire_messages: List[Dict[str, Any]] = []
    for message in messages:
        role = message.get('role') if isinstance(message, dict) else None
        if isinstance(role, str) and role in _WIRE_ROLE_OVERRIDES:
            # Rewritten before any branch below: a role the API does not know
            # would otherwise be copied through verbatim and fail the request.
            message = dict(message)
            message['role'] = _WIRE_ROLE_OVERRIDES[role]
        if not isinstance(message, dict) or (
            'images' not in message and not message.get(_TOMBSTONE_KEY)
        ):
            wire_messages.append(dict(message) if isinstance(message, dict) else message)
            continue
        wire_message = dict(message)
        image_ids = wire_message.pop('images', None) or []
        tombstoned = wire_message.pop(_TOMBSTONE_KEY, None)
        if not image_ids and not tombstoned:
            wire_messages.append(wire_message)
            continue
        content = wire_message.get('content')
        text = content if isinstance(content, str) else ('' if content is None else str(content))
        if role == 'tool':
            # OPTION A -- a synthetic user message, emitted here at the one
            # outbound translation point.  The tool message itself keeps its
            # STRING content and its ``tool_call_id`` (pairing intact); the
            # image rides the user turn that follows it.  Nothing below this
            # point is reachable for a tool message, so its content is never a
            # block list.
            wire_messages.append(wire_message)
            attachment_parts: List[Dict[str, Any]] = [
                {'type': 'text', 'text': _tool_attachment_note(content, image_ids)}
            ]
            if not image_ids:
                # Tombstoned at save time: the ids were released, so the bytes
                # are gone for every model and the capability branch is not
                # consulted.  Same rule as a tombstoned user message.
                attachment_parts.append(
                    {'type': 'text', 'text': IMAGE_UNAVAILABLE_PLACEHOLDER}
                )
            elif not accepts_images:
                # The bytes are deliberately not read: withholding the image
                # is what lets a later vision-capable turn replay it.
                attachment_parts.extend(
                    {'type': 'text', 'text': IMAGE_UNSUPPORTED_PLACEHOLDER}
                    for _ in image_ids
                )
                _warn_unsendable_images(model, image_ids)
            else:
                missing = []
                for entry in image_ids:
                    image_id = _resolve_image_id(entry)
                    stored = image_store.get(image_id) if image_id else None
                    if stored is None:
                        missing.append(image_id or str(entry))
                        continue
                    data, media_type = stored
                    encoded = base64.b64encode(data).decode('ascii')
                    attachment_parts.append({
                        'type': 'image_url',
                        'image_url': {'url': f'data:{media_type};base64,{encoded}'},
                    })
                for image_id in missing:
                    if image_id not in _warned_missing_images:
                        _warned_missing_images.add(image_id)
                        log(
                            'WARNING',
                            'llm.openai',
                            f'Attached image {image_id} is no longer in the image store; '
                            f'sending placeholder text instead of image content',
                        )
                    attachment_parts.append(
                        {'type': 'text', 'text': IMAGE_UNAVAILABLE_PLACEHOLDER}
                    )
            wire_messages.append({'role': 'user', 'content': attachment_parts})
            continue
        parts: List[Dict[str, Any]] = []
        if text.strip():
            parts.append({'type': 'text', 'text': text})
        if not image_ids:
            # Tombstoned at save time: the ids were released from the transcript
            # while ``content`` was left byte-identical, so the placeholder is
            # derived here, at render time.  Exactly one, and it does not matter
            # which model is asking -- the bytes are gone for every adapter.
            parts.append({'type': 'text', 'text': IMAGE_UNAVAILABLE_PLACEHOLDER})
            wire_message['content'] = parts
            wire_messages.append(wire_message)
            continue
        if not accepts_images:
            # The bytes are deliberately not read: they are not being sent, and
            # leaving them in the store is what makes a later vision-capable
            # turn able to replay the image.
            parts.extend(
                {'type': 'text', 'text': IMAGE_UNSUPPORTED_PLACEHOLDER}
                for _ in image_ids
            )
            _warn_unsendable_images(model, image_ids)
            wire_message['content'] = parts
            wire_messages.append(wire_message)
            continue
        missing = []
        for entry in image_ids:
            image_id = _resolve_image_id(entry)
            stored = image_store.get(image_id) if image_id else None
            if stored is None:
                missing.append(image_id or str(entry))
                continue
            data, media_type = stored
            encoded = base64.b64encode(data).decode('ascii')
            parts.append({
                'type': 'image_url',
                'image_url': {'url': f'data:{media_type};base64,{encoded}'},
            })
        for image_id in missing:
            if image_id not in _warned_missing_images:
                _warned_missing_images.add(image_id)
                log(
                    'WARNING',
                    'llm.openai',
                    f'Pasted image {image_id} is no longer in the image store; '
                    f'sending placeholder text instead of image content',
                )
            parts.append({'type': 'text', 'text': IMAGE_UNAVAILABLE_PLACEHOLDER})
        wire_message['content'] = parts
        wire_messages.append(wire_message)
    return wire_messages


class OpenAICompatibleProvider(LLMProvider):
    """
    Provider for OpenAI-compatible APIs.
    Supports: OpenAI, DeepSeek, OpenCode/Big Pickle, Local LLMs with OpenAI interface.
    """

    #: DEPRECATED -- superseded by the model catalogue, kept as the second tier
    #: of ``_calculate_cost`` so that removing it cannot LOWER a price we already
    #: knew.  It survives only because ``provider_type`` is a PROTOCOL
    #: (``openai_compatible`` / ``anthropic``), not a vendor: ``catalogue_vendor``
    #: therefore resolves nothing for this whole family and tier 1 is skipped, so
    #: without this table every model below would report 0.0.  The snapshot is
    #: also forward-dated, so ids such as ``deepseek-reasoner`` are legitimately
    #: absent from it.  Delete this table once a profile can name its vendor --
    #: see the vendor-identity follow-up (plumbing provider/vendor identity from
    #: the profile through ``ProviderConfig.provider_type``).
    PRICING = {'gpt-4': {'input': 30.0, 'output': 60.0}, 'gpt-4-turbo': {'input': 10.0, 'output': 30.0}, 'gpt-3.5-turbo': {'input': 0.5, 'output': 1.5}, 'deepseek-reasoner': {'input': 0.14, 'output': 0.28}, 'opencode/big-pickle': {'input': 0.0, 'output': 0.0}}

    def __init__(self, config: ProviderConfig):
        super().__init__(config)
        # REVEAL SITE: the raw key crosses into the OpenAI SDK here (it becomes
        # the ``Authorization: Bearer ...`` header inside the SDK).
        client_kwargs = {'api_key': reveal_secret(config.api_key), 'timeout': config.timeout, 'max_retries': config.max_retries}
        log('DEBUG', 'llm.openai', f'client config: base_url={config.base_url}, model={config.model}, api_key={config.api_key}, timeout={config.timeout}, max_retries={config.max_retries}, extra_headers={_redact_headers(config.extra_headers)}')
        if config.base_url:
            client_kwargs['base_url'] = config.base_url
        if config.extra_headers:
            client_kwargs['default_headers'] = config.extra_headers
        log('DEBUG', 'llm.openai', f"client final kwargs: base_url={client_kwargs.get('base_url')}, default_headers={_redact_headers(client_kwargs.get('default_headers'))}")
        self.client = OpenAI(**client_kwargs)
        log('DEBUG', 'llm.openai', f"client created with base_url={(self.client.base_url if hasattr(self.client, 'base_url') else 'default')}")
        self.encoding = None

    def _load_encoding(self):
        """Lazily load tiktoken encoding for token counting"""
        if self.encoding is not None:
            return
        try:
            self.encoding = tiktoken.encoding_for_model(self.config.model)
            log('DEBUG', 'llm.openai', f'Loaded tokenizer for model: {self.config.model}')
        except KeyError:
            try:
                model_lower = self.config.model.lower()
                if 'gpt-4' in model_lower or 'gpt-3.5' in model_lower:
                    self.encoding = tiktoken.get_encoding('cl100k_base')
                elif 'deepseek' in model_lower:
                    self.encoding = tiktoken.get_encoding('cl100k_base')
                elif 'opencode' in model_lower or 'big-pickle' in model_lower:
                    self.encoding = tiktoken.get_encoding('cl100k_base')
                else:
                    self.encoding = tiktoken.get_encoding('cl100k_base')
            except Exception as e:
                log('WARNING', 'llm.openai', f'Failed to load tokenizer: {e}. Token counting will be approximate.')
                self.encoding = None
        except Exception as e:
            log('WARNING', 'llm.openai', f'Failed to load tokenizer: {e}. Token counting will be approximate.')
            self.encoding = None

    def _normalize_deepseek_tool_calls(self, messages):
        """Normalize messages for DeepSeek API, ensuring proper IDs and tool call format.

         Key improvements:
         1. Preserve existing tool call IDs (don't overwrite)
         2. Only generate new IDs when ID is missing or None
         3. Convert IDs to strings
         4. Log mismatches between tool messages and assistant tool calls
        """
        messages_with_ids = []
        tool_call_ids = []
        for msg in messages:
            if msg.get('role') == 'tool' and 'tool_call_id' in msg:
                tool_call_ids.append(msg['tool_call_id'])
        for i, msg in enumerate(messages):
            msg_copy = msg.copy()
            if 'id' not in msg_copy or msg_copy['id'] is None or (not isinstance(msg_copy['id'], str)):
                msg_copy['id'] = str(i)
            if msg_copy.get('role') == 'assistant' and 'tool_calls' in msg_copy:
                tool_calls = msg_copy['tool_calls']
                if tool_calls and isinstance(tool_calls, list):
                    normalized_tool_calls = []
                    for j, tc in enumerate(tool_calls):
                        if not isinstance(tc, dict):
                            tc = dict(tc) if hasattr(tc, '__dict__') else {'function': {'name': '', 'arguments': '{}'}}
                        tc_copy = tc.copy() if isinstance(tc, dict) else {}
                        if 'id' not in tc_copy or tc_copy['id'] is None:
                            if j < len(tool_call_ids):
                                tc_copy['id'] = tool_call_ids[j]
                            else:
                                tc_copy['id'] = f'call_{i}_{j}'
                        if isinstance(tc_copy['id'], (int, float)):
                            tc_copy['id'] = str(tc_copy['id'])
                        if 'type' not in tc_copy:
                            tc_copy['type'] = 'function'
                        if 'function' not in tc_copy:
                            tc_copy['function'] = {'name': tc_copy.get('name', ''), 'arguments': tc_copy.get('arguments', '{}')}
                            tc_copy.pop('name', None)
                            tc_copy.pop('arguments', None)
                            tc_copy.pop('result', None)
                        normalized_tool_calls.append(tc_copy)
                    msg_copy['tool_calls'] = normalized_tool_calls
            if msg_copy.get('role') == 'tool':
                if 'tool_call_id' not in msg_copy:
                    msg_copy['tool_call_id'] = msg_copy.get('id', f'tool_{i}')
            messages_with_ids.append(msg_copy)
        log('DEBUG', 'llm.openai', f'Processed {len(messages)} messages')
        for i, msg in enumerate(messages_with_ids):
            if msg.get('role') == 'assistant' and 'tool_calls' in msg:
                for tc in msg['tool_calls']:
                    log('DEBUG', 'llm.openai', f"Assistant tool call id={tc.get('id')}")
            if msg.get('role') == 'tool':
                log('DEBUG', 'llm.openai', f"Tool message tool_call_id={msg.get('tool_call_id')}")
        return messages_with_ids

    def _normalize_stepfun_tool_calls(self, messages, is_openrouter=False):
        """Normalize messages for StepFun API via OpenRouter.
        
        StepFun expects tool calls to have either 'function' field (when type='function') 
        or 'custom' field (when type='custom'). OpenRouter may add 'index' field.
        This ensures tool calls have the required structure.
        
        When is_openrouter=True, convert to standard OpenAI format (type='function' with 'function' field)
        since OpenRouter expects that format.
        """
        messages_normalized = []
        for idx, msg in enumerate(messages):
            if msg.get('role') == 'assistant' and 'tool_calls' in msg:
                pass
        for i, msg in enumerate(messages):
            msg_copy = msg.copy()
            if msg_copy.get('role') == 'assistant' and 'tool_calls' in msg_copy:
                tool_calls = msg_copy['tool_calls']
                if tool_calls and isinstance(tool_calls, list):
                    normalized_tool_calls = []
                    for j, tc in enumerate(tool_calls):
                        if not isinstance(tc, dict):
                            tc = dict(tc) if hasattr(tc, '__dict__') else {}
                        tc_copy = tc.copy() if isinstance(tc, dict) else {}

                        if 'type' not in tc_copy:
                            tc_copy['type'] = 'function'
                        current_type = tc_copy.get('type', 'function')
                        if is_openrouter:
                            if current_type == 'custom' and 'custom' in tc_copy:
                                custom_data = tc_copy.pop('custom')
                                tc_copy['function'] = custom_data
                                tc_copy['type'] = 'function'
                            elif current_type == 'function' and 'custom' in tc_copy:
                                tc_copy['function'] = tc_copy.pop('custom')
                                tc_copy['type'] = 'function'
                            elif current_type == 'custom' and 'function' not in tc_copy:
                                arguments = tc_copy.get('arguments', '{}')
                                if isinstance(arguments, str):
                                    try:
                                        import json
                                        arguments = json.loads(arguments)
                                    except:
                                        arguments = {}
                                tc_copy['function'] = {'name': tc_copy.get('name', ''), 'arguments': arguments}
                                tc_copy['type'] = 'function'
                                tc_copy.pop('name', None)
                                tc_copy.pop('arguments', None)
                                tc_copy.pop('result', None)
                            if tc_copy.get('type') != 'function':
                                tc_copy['type'] = 'function'
                        else:
                            if current_type == 'function':
                                if 'function' in tc_copy:
                                    tc_copy['custom'] = tc_copy.pop('function')
                                else:
                                    arguments = tc_copy.get('arguments', '{}')
                                    if isinstance(arguments, str):
                                        try:
                                            import json
                                            arguments = json.loads(arguments)
                                        except:
                                            arguments = {}
                                    tc_copy['custom'] = {'name': tc_copy.get('name', ''), 'arguments': arguments}
                                    tc_copy.pop('name', None)
                                    tc_copy.pop('arguments', None)
                                    tc_copy.pop('result', None)
                                tc_copy['type'] = 'custom'
                            elif not is_openrouter and tc_copy.get('type') == 'custom':
                                if 'custom' not in tc_copy:
                                    if 'function' in tc_copy:
                                        tc_copy['custom'] = tc_copy.pop('function')
                                    else:
                                        arguments = tc_copy.get('arguments', '{}')
                                        if isinstance(arguments, str):
                                            try:
                                                import json
                                                arguments = json.loads(arguments)
                                            except:
                                                arguments = {}
                                        tc_copy['custom'] = {'name': tc_copy.get('name', ''), 'arguments': arguments}
                                        tc_copy.pop('name', None)
                                        tc_copy.pop('arguments', None)
                                        tc_copy.pop('result', None)
                            custom_field = tc_copy.get('custom')
                            if not isinstance(custom_field, dict):
                                tc_copy['custom'] = {}
                                custom_field = {}
                            if not custom_field:
                                if 'name' in tc_copy or 'arguments' in tc_copy:
                                    arguments = tc_copy.get('arguments', '{}')
                                    if isinstance(arguments, str):
                                        try:
                                            import json
                                            arguments = json.loads(arguments)
                                        except:
                                            arguments = {}
                                    tc_copy['custom'] = {'name': tc_copy.get('name', ''), 'arguments': arguments}
                                    tc_copy.pop('name', None)
                                    tc_copy.pop('arguments', None)
                                    tc_copy.pop('result', None)
                                elif 'function' in tc_copy:
                                    tc_copy['custom'] = tc_copy.pop('function')
                                else:
                                    tc_copy['custom'] = {'name': '', 'arguments': {}}

                        normalized_tool_calls.append(tc_copy)
                    msg_copy['tool_calls'] = normalized_tool_calls
            messages_normalized.append(msg_copy)
        for i, msg in enumerate(messages_normalized):
            if msg.get('role') == 'assistant' and 'tool_calls' in msg:
                for tc in msg['tool_calls']:
                    pass
        for idx, msg in enumerate(messages_normalized):
            if msg.get('role') == 'assistant' and 'tool_calls' in msg:
                pass
        return messages_normalized

    def chat_completion(self, messages: List[Dict[str, str]], tools: Optional[List[Dict]]=None, **kwargs) -> LLMResponse:
        """Execute chat completion with OpenAI-compatible API"""
        start_time = time.time()
        try:
            if 'deepseek' in self.config.model.lower() or (self.config.base_url and 'deepseek' in self.config.base_url.lower()):
                messages_with_ids = []
                for i, msg in enumerate(messages):
                    msg_copy = msg.copy()
                    if 'id' not in msg_copy or msg_copy['id'] is None or (not isinstance(msg_copy['id'], str)):
                        msg_copy['id'] = str(i)
                    if msg_copy.get('role') == 'tool' and 'tool_call_id' in msg_copy:
                        pass
                    messages_with_ids.append(msg_copy)
                messages = messages_with_ids
                messages = self._normalize_deepseek_tool_calls(messages)
                log('DEBUG', 'llm.openai', f'DeepSeek: Added IDs to {len(messages)} messages')
                for i, msg in enumerate(messages):
                    pass
            is_stepfun = 'stepfun' in self.config.model.lower()
            is_openrouter = self.config.base_url and 'openrouter' in self.config.base_url.lower()
            if is_stepfun or (is_openrouter and is_stepfun):
                messages = self._normalize_stepfun_tool_calls(messages, is_openrouter=is_openrouter)
            # Pasted images are resolved here, at the last moment before the
            # request leaves the provider.  A model that cannot receive them is
            # degraded, not refused: see build_wire_messages.
            completion_kwargs = {
                'model': self.config.model,
                'messages': build_wire_messages(
                    messages,
                    model=self.config.model,
                    supports_images=getattr(self.config, 'supports_images', None),
                    # The catalogue is keyed by (vendor, model).  The profile's
                    # inferred ``vendor`` wins (it is the only hint that can
                    # name the vendor behind ``openai_compatible``); without it
                    # the provider_type is probed, and the name heuristic
                    # decides when neither names a catalogue vendor.
                    vendor=(
                        getattr(self.config, 'vendor', None)
                        or catalogue_vendor(getattr(self.config, 'provider_type', None))
                    ),
                ),
            }
            completion_kwargs.update(kwargs)
            # reasoning_effort is OUR parameter, not the SDK's: it goes back into
            # the body only when the model catalogue says this model takes that
            # effort.  Popping it unconditionally first is what keeps an inert
            # setting off the wire (an unsupported value is a 400, not a
            # degradation), and the reason is logged so the operator can see the
            # setting is doing nothing.
            reasoning_effort = completion_kwargs.pop('reasoning_effort', None)
            if reasoning_effort is not None:
                effort_verdict = reasoning_effort_applicability(
                    reasoning_effort,
                    self.config.model,
                    vendor=(
                        getattr(self.config, 'vendor', None)
                        or catalogue_vendor(getattr(self.config, 'provider_type', None))
                    ),
                )
                if effort_verdict.send:
                    completion_kwargs['reasoning_effort'] = reasoning_effort
                else:
                    log('INFO', 'llm.openai', f'reasoning_effort not sent: {effort_verdict.reason}')
            if 'temperature' not in completion_kwargs:
                completion_kwargs['temperature'] = self.config.temperature
            if 'top_p' not in completion_kwargs and getattr(self.config, 'top_p', None) is not None:
                completion_kwargs['top_p'] = self.config.top_p
            if tools:
                completion_kwargs['tools'] = self.format_tools(tools)
                completion_kwargs['tool_choice'] = kwargs.get('tool_choice', 'auto')
            log('DEBUG', 'llm.openai', f"OpenAI API call: model={completion_kwargs.get('model')}, temperature={completion_kwargs.get('temperature')}, max_tokens={completion_kwargs.get('max_tokens')}, tools_count={(len(tools) if tools else 0)}, base_url={(self.client.base_url if hasattr(self.client, 'base_url') else 'default')}, api_key={self.config.api_key}")
            if 'deepseek' in self.config.model.lower() or (self.config.base_url and 'deepseek' in self.config.base_url.lower()):
                for i, msg in enumerate(completion_kwargs.get('messages', [])):
                    pass
            if 'stepfun' in self.config.model.lower():
                for i, msg in enumerate(completion_kwargs.get('messages', [])):
                    pass
            else:
                for i, msg in enumerate(completion_kwargs.get('messages', [])):
                    if msg.get('role') == 'assistant' and 'tool_calls' in msg:
                        pass
            # ── [REQUEST LOG] Diagnostic: dump full request payload ──────────────
            import json as _json
            _safe_messages = []
            for _m in completion_kwargs.get('messages', []):
                _mc = {k: v for k, v in _m.items() if k != 'id'}
                if isinstance(_mc.get('content'), str) and len(_mc['content']) > 200:
                    _mc['content'] = _mc['content'][:200] + f'... [truncated, total {len(_mc["content"])} chars]'
                elif isinstance(_mc.get('content'), list):
                    # Image blocks carry base64 data URLs; never dump those into
                    # a log line.
                    _mc['content'] = [
                        {'type': 'image_url', 'image_url': {'url': '<image data>'}}
                        if isinstance(_part, dict) and _part.get('type') == 'image_url'
                        else _part
                        for _part in _mc['content']
                    ]
                _safe_messages.append(_mc)
            _log_payload = {
                'model': completion_kwargs.get('model'),
                'base_url': str(self.client.base_url) if hasattr(self.client, 'base_url') else 'N/A',
                'api_key_present': bool(self.config.api_key),
                'temperature': completion_kwargs.get('temperature'),
                'max_tokens': completion_kwargs.get('max_tokens'),
                'tool_choice': completion_kwargs.get('tool_choice'),
                'tools_count': len(completion_kwargs.get('tools', [])),
                'tools_names': [t.get('function', {}).get('name', '?') for t in (completion_kwargs.get('tools') or [])],
                'messages_count': len(_safe_messages),
                'messages_roles': [m.get('role') for m in _safe_messages],
                'messages_preview': _safe_messages[:6],  # first 6 messages
            }
            log('DEBUG', 'llm.openai', '[REQUEST LOG] FULL REQUEST PAYLOAD:\n' + _json.dumps(_log_payload, indent=2, default=str, ensure_ascii=False))
            log('DEBUG', 'llm.openai', f"[NEW REQUEST] model={self.config.model}, tools_count={len(tools) if tools else 0}, tool_choice={kwargs.get('tool_choice', 'NOT SET')}, base_url={self.config.base_url}")
            log('DEBUG', 'llm.openai', f"[MESSAGES] system_prompt={'present' if any(m['role']=='system' for m in messages) else 'MISSING'}, message_count={len(messages)}")
            if tools:
                log('DEBUG', 'llm.openai', f"[TOOLS SAMPLE] first_tool={tools[0]['function']['name']}, format={type(tools)}")
            # Last point where this repo still owns the request body: every
            # provider-side massage (build_wire_messages image/tool degradation at
            # :498, deepseek/stepfun tool-call normalisation above, tools /
            # tool_choice assembly) is already folded in, and the next statement
            # hands the dict to the SDK, which serializes it internally.  Opt-in
            # dump; a no-op (first line: ``if not self.enabled: return``) when off.
            self.config.payload_dump.dump(
                provider='openai_compatible',
                model=self.config.model,
                base_url=self.config.base_url,
                body=completion_kwargs,
            )
            response = self.client.chat.completions.create(**completion_kwargs)
            # ── [REQUEST LOG] Diagnostic: log response ────────────────────────
            _response_lines = ['[REQUEST LOG] RAW RESPONSE (first choice):']
            try:
                _choice = response.choices[0] if response.choices else None
                if _choice:
                    _msg = _choice.message
                    _response_lines.append(f'  finish_reason: {_choice.finish_reason}')
                    _response_lines.append(f'  content_preview: {str(_msg.content)[:200] if _msg.content else "(empty)"}')
                    _response_lines.append(f'  has_tool_calls: {bool(hasattr(_msg, "tool_calls") and _msg.tool_calls)}')
                    if hasattr(_msg, 'tool_calls') and _msg.tool_calls:
                        for _tc in _msg.tool_calls[:5]:
                            _response_lines.append(f'  -> ToolCall: id={getattr(_tc, "id", "?")} name={getattr(_tc.function, "name", "?") if hasattr(_tc, "function") else "?"}')
                    if hasattr(_msg, 'reasoning_content') and _msg.reasoning_content:
                        _response_lines.append(f'  reasoning_content: {str(_msg.reasoning_content)[:200]}')
                _response_lines.append(f'  usage: {response.usage}')
            except Exception as _e:
                _response_lines.append(f'  (error parsing response: {_e})')
            log('DEBUG', 'llm.openai', '\n'.join(_response_lines))
            import os
            if os.environ.get('DEBUG_OPENAI'):
                raw_str = str(response)
                if len(raw_str) > 1000:
                    raw_str = raw_str[:1000] + f'... (truncated, total {len(raw_str)} chars)'
            import os
            if os.environ.get('DEBUG_OPENAI'):
                log('DEBUG', 'llm.openai', f'Response type: {type(response)}')
                if hasattr(response, '__dict__'):
                    log('DEBUG', 'llm.openai', f'Response has __dict__, keys: {list(response.__dict__.keys())}')
                    try:
                        import json
                        resp_json = json.dumps(response.__dict__, default=str, indent=2)
                        if len(resp_json) > 2000:
                            resp_json = resp_json[:2000] + '... (truncated)'
                        log('DEBUG', 'llm.openai', f'Response JSON: {resp_json}')
                    except:
                        pass
                elif isinstance(response, dict):
                    log('DEBUG', 'llm.openai', f'Response is dict, keys: {list(response.keys())}')
                elif isinstance(response, str):
                    log('WARNING', 'llm.openai', f'WARNING: Response is string, not JSON object: {response[:500]}')
                else:
                    log('DEBUG', 'llm.openai', f'Response repr: {repr(response)[:500]}')
            try:
                llm_response = self.parse_response(response, start_time)
            except Exception as parse_error:
                if os.environ.get('DEBUG_OPENAI'):
                    log('ERROR', 'llm.openai', f'Failed to parse response: {parse_error}')
                    log('ERROR', 'llm.openai', f'Response that caused error: {response}')
                parse_provider_error = ProviderError(f'Failed to parse API response: {parse_error}')
                parse_provider_error.raw_response = response
                raise parse_provider_error
            self.track_usage(llm_response)
            return llm_response
        except RateLimitError as e:
            rate_limit_error = RateLimitExceeded(f'Rate limit exceeded: {e}')
            if hasattr(e, 'response'):
                rate_limit_error.raw_response = e.response
            raise rate_limit_error
        except APIError as e:
            if isinstance(e, APITimeoutError):
                raise ProviderTimeoutError(f'Request timed out: {e}')
            import os
            if os.environ.get('DEBUG_OPENAI'):
                log('DEBUG', 'llm.openai', f'APIError caught: {e}')
                log('DEBUG', 'llm.openai', f'Error type: {type(e)}')
                log('DEBUG', 'llm.openai', f'Error string: {str(e)}')
                if hasattr(e, 'response'):
                    try:
                        resp_text = str(e.response)
                        if len(resp_text) > 1000:
                            resp_text = resp_text[:1000] + f'... (truncated, total {len(resp_text)} chars)'
                        log('DEBUG', 'llm.openai', f'Error response: {resp_text}')
                    except:
                        pass
            if isinstance(e, APIConnectionError):
                if os.environ.get('DEBUG_OPENAI'):
                    log('DEBUG', 'llm.openai', f'APIConnectionError caught: {e}')
                    log('DEBUG', 'llm.openai', f'Base URL: {self.config.base_url}')
                base_url = str(self.config.base_url or '').lower()
                if 'deepseek' in base_url:
                    if os.environ.get('DEBUG_OPENAI'):
                        log('DEBUG', 'llm.openai', f'Treating as DeepSeek authentication error')
                    auth_error = AuthenticationError(f'Authentication failed (DeepSeek connection error): {e}')
                    if hasattr(e, 'response'):
                        auth_error.raw_response = e.response
                    raise auth_error
                elif os.environ.get('DEBUG_OPENAI'):
                    log('DEBUG', 'llm.openai', f'Not DeepSeek, passing through as API error')
            # Detect context-length exceeded errors (OpenAI returns 400 with code context_length_exceeded)
            error_str = str(e)
            has_context_length_error = 'context_length_exceeded' in error_str.lower() or 'maximum context length' in error_str.lower() or 'context length' in error_str.lower()
            if has_context_length_error:
                log('WARNING', 'llm.openai', f'Token limit exceeded detected: {error_str[:200]}')
                token_error = TokenLimitExceededError(f'Token limit exceeded: {error_str[:500]}')
                if hasattr(e, 'response'):
                    token_error.raw_response = e.response
                raise token_error
            if 'authentication' in str(e).lower() or 'api key' in str(e).lower():
                auth_error = AuthenticationError(f'Authentication failed: {e}')
                if hasattr(e, 'response'):
                    auth_error.raw_response = e.response
                raise auth_error
            api_error = ProviderError(f'API error: {e}')
            if hasattr(e, 'response'):
                api_error.raw_response = e.response
            raise api_error
        except UnsupportedContentError:
            # Defensive: an image capability mismatch is degraded inside
            # build_wire_messages now, so this adapter no longer raises this
            # itself.  Anything that still does (an adapter meeting content it
            # genuinely cannot express) is a caller error, not a provider
            # failure: keep its type so the reason survives to the UI instead of
            # being flattened into 'Unexpected error: ...'.
            raise
        except Exception as e:
            if isinstance(e, APITimeoutError):
                raise ProviderTimeoutError(f'Request timed out: {e}')
            import os
            if os.environ.get('DEBUG_OPENAI'):
                log('DEBUG', 'llm.openai', f'Exception type: {type(e)}')
                log('DEBUG', 'llm.openai', f'Exception message: {e}')
                if hasattr(e, 'response'):
                    try:
                        resp_text = str(e.response)
                        if len(resp_text) > 1000:
                            resp_text = resp_text[:1000] + f'... (truncated, total {len(resp_text)} chars)'
                        log('DEBUG', 'llm.openai', f'Exception response: {resp_text}')
                    except:
                        pass
            err_msg = f'Unexpected error: {e}'
            provider_error = ProviderError(err_msg)
            if hasattr(e, 'response'):
                provider_error.raw_response = e.response
                provider_error.args = (f'{err_msg}. Response: {e.response}',)
            if 'response' in locals():
                provider_error.raw_response = response
            raise provider_error

    def _ensure_async_client(self) -> Any:
        """Return the async SDK client, creating it on first use.

        ``__init__`` is deliberately left untouched: a provider that never
        streams should not pay for a second HTTP client. This client is closed
        by :meth:`aclose` - which must be driven by the loop that owns it, see
        ``agent.core.agent._close_stream_resources``.
        """
        if getattr(self, '_async_client', None) is None:
            # The provider owns streaming retries (see ``stream_completion``): the
            # SDK's own retry must stay at 0 so one attempt is never retried twice.
            client_kwargs = {'api_key': reveal_secret(self.config.api_key), 'timeout': self.config.timeout, 'max_retries': 0}
            if self.config.base_url:
                client_kwargs['base_url'] = self.config.base_url
            if self.config.extra_headers:
                client_kwargs['default_headers'] = self.config.extra_headers
            self._async_client = AsyncOpenAI(**client_kwargs)
            log('DEBUG', 'llm.openai', f"async client created with base_url={(self._async_client.base_url if hasattr(self._async_client, 'base_url') else 'default')}")
        return self._async_client

    async def aclose(self) -> None:
        """Close the async SDK client on the loop that owns it.

        ``AsyncOpenAI`` holds an ``httpx.AsyncClient`` whose connection pool is
        bound to the loop it was first used on, so it can only be closed *by*
        that loop: awaiting this from another loop - or from a thread with no
        loop - does not release the transport and can raise. The caller that
        owns the loop drives this coroutine with ``run_until_complete()`` and
        only then closes the loop; see ``agent.core.agent._close_stream_resources``.

        The reference is dropped before awaiting, so a later turn rebuilds a
        client bound to whatever loop it runs on instead of reusing one whose
        pool is attached to a loop that no longer exists. Never raises.
        """
        client = getattr(self, '_async_client', None)
        self._async_client = None
        if client is None:
            return
        try:
            await client.close()
        except Exception as exc:
            log('WARNING', 'llm.openai', f'Closing async client failed: {exc}')

    def close(self) -> None:
        """Release the synchronous SDK client; the async one needs ``aclose``.

        Safe from any thread: ``self.client`` is an ``httpx.Client``, whose pool
        is thread-safe, so closing it here is enough. The async client is
        deliberately left alone - :meth:`aclose` explains why it can only be
        closed by its own loop, and this method is called from threads that do
        not own that loop (``LLMClient.close()`` on a config restart).
        """
        client = getattr(self, 'client', None)
        if client is None:
            return
        try:
            client.close()
        except Exception as exc:
            log('WARNING', 'llm.openai', f'Closing client failed: {exc}')

    async def stream_completion(self, messages: List[Dict[str, str]], tools: Optional[List[Dict]]=None, **kwargs) -> AsyncIterator[StreamEvent]:
        """Stream a chat completion as provider-neutral events.

        The terminal event is exactly one of ``Done`` (normal end) or
        ``Interrupted`` (the provider failed mid-stream); each tool call is
        reported as ``ToolCallStart`` / ``ToolCallArgumentsDelta`` /
        ``ToolCallComplete``, and at most one ``UsageUpdate`` is emitted before
        ``Done`` when the provider reports token counts.
        """
        # Message normalisation is deliberately the same as chat_completion's:
        # the same providers need the same fixups on the streaming path.
        if 'deepseek' in self.config.model.lower() or (self.config.base_url and 'deepseek' in self.config.base_url.lower()):
            messages_with_ids = []
            for i, msg in enumerate(messages):
                msg_copy = msg.copy()
                if 'id' not in msg_copy or msg_copy['id'] is None or (not isinstance(msg_copy['id'], str)):
                    msg_copy['id'] = str(i)
                messages_with_ids.append(msg_copy)
            messages = self._normalize_deepseek_tool_calls(messages_with_ids)
        is_stepfun = 'stepfun' in self.config.model.lower()
        is_openrouter = self.config.base_url and 'openrouter' in self.config.base_url.lower()
        if is_stepfun or (is_openrouter and is_stepfun):
            messages = self._normalize_stepfun_tool_calls(messages, is_openrouter=is_openrouter)
        # Same request shape as chat_completion, plus streaming - including the
        # image resolution and the capability degradation (see
        # build_wire_messages).
        completion_kwargs = {
            'model': self.config.model,
            'messages': build_wire_messages(
                messages,
                model=self.config.model,
                supports_images=getattr(self.config, 'supports_images', None),
                # The profile's inferred ``vendor`` wins over the provider_type
                # probe (see chat_completion).
                vendor=(
                    getattr(self.config, 'vendor', None)
                    or catalogue_vendor(getattr(self.config, 'provider_type', None))
                ),
            ),
        }
        completion_kwargs.update(kwargs)
        # Same handling as chat_completion: reasoning_effort leaves kwargs, and
        # only a verdict that allows it puts it back in the streamed body.
        reasoning_effort = completion_kwargs.pop('reasoning_effort', None)
        if reasoning_effort is not None:
            effort_verdict = reasoning_effort_applicability(
                reasoning_effort,
                self.config.model,
                vendor=(
                    getattr(self.config, 'vendor', None)
                    or catalogue_vendor(getattr(self.config, 'provider_type', None))
                ),
            )
            if effort_verdict.send:
                completion_kwargs['reasoning_effort'] = reasoning_effort
            else:
                log('INFO', 'llm.openai', f'reasoning_effort not sent: {effort_verdict.reason}')
        if 'temperature' not in completion_kwargs:
            completion_kwargs['temperature'] = self.config.temperature
        if 'top_p' not in completion_kwargs and getattr(self.config, 'top_p', None) is not None:
            completion_kwargs['top_p'] = self.config.top_p
        if tools:
            completion_kwargs['tools'] = self.format_tools(tools)
            completion_kwargs['tool_choice'] = kwargs.get('tool_choice', 'auto')
        completion_kwargs['stream'] = True
        # include_usage is what makes the provider send the final usage-only
        # chunk; set only when the caller has not chosen stream_options itself,
        # so an explicit opt-out (or a provider that rejects the field) is not
        # silently overridden.
        if 'stream_options' not in kwargs:
            completion_kwargs['stream_options'] = {'include_usage': True}
        log('DEBUG', 'llm.openai', f"[STREAM REQUEST] model={self.config.model}, tools_count={len(tools) if tools else 0}, tool_choice={completion_kwargs.get('tool_choice', 'NOT SET')}, base_url={self.config.base_url}")

        # index -> {'id': str|None, 'name': str|None, 'raw': str,
        #           'emitted': int, 'started': bool}
        pending: Dict[int, Dict[str, Any]] = {}

        def _state(index: int) -> Dict[str, Any]:
            if index not in pending:
                pending[index] = {'id': None, 'name': None, 'raw': '', 'emitted': 0, 'started': False}
            return pending[index]

        def _start_events(state: Dict[str, Any]) -> List[StreamEvent]:
            # A ToolCallStart needs both id and name. Arguments that arrive
            # before both are known are buffered and flushed here, never emitted
            # against an empty id.
            if state['started'] or not state['id'] or not state['name']:
                return []
            state['started'] = True
            events: List[StreamEvent] = [ToolCallStart(id=state['id'], name=state['name'])]
            buffered = state['raw'][state['emitted']:]
            if buffered:
                state['emitted'] = len(state['raw'])
                events.append(ToolCallArgumentsDelta(id=state['id'], arguments_delta=buffered))
            return events

        def _complete_event(state: Dict[str, Any]) -> StreamEvent:
            raw = state['raw']
            arguments: Dict[str, Any] = {}
            parse_error: Optional[str] = None
            if not state['name']:
                parse_error = 'incomplete tool call: no function name received'
            elif raw.strip():
                try:
                    parsed = json.loads(raw)
                except ValueError as exc:
                    parse_error = str(exc)
                else:
                    if isinstance(parsed, dict):
                        arguments = parsed
                    else:
                        parse_error = f'tool call arguments are {type(parsed).__name__}, not an object'
            # §2 inv 6: a malformed call carries no partial arguments. The error
            # is reported both on the IR object and on the event, so the turn
            # loop can read whichever it looks at first.
            return ToolCallComplete(
                tool_call=CanonicalToolCall(id=state['id'] or '', name=state['name'] or '', arguments=arguments, raw_arguments=(raw or None), parse_error=parse_error),
                parse_error=parse_error,
            )

        # Retry budget: ``max_retries`` counts retries, not attempts.
        max_attempts = 1 + max(0, int(self.config.max_retries or 0))
        attempt = 0
        total_wait = 0.0
        stream = None
        # Set immediately before every payload delta reaches the caller. Once
        # true the retry window is closed: a second stream would duplicate
        # text the operator has already seen.
        emitted = False
        try:
            while True:
                # Every per-attempt accumulator is reset here: a retry that
                # reused ``pending`` would splice argument fragments from two
                # different streams into one malformed tool call.
                pending.clear()
                try:
                    # Same body as the sync path, dumped per attempt: a retry is
                    # a real second HTTP call, so it gets its own file.  Opt-in;
                    # a no-op when the dump is off.
                    self.config.payload_dump.dump(
                        provider='openai_compatible',
                        model=self.config.model,
                        base_url=self.config.base_url,
                        body=completion_kwargs,
                    )
                    stream = await self._ensure_async_client().chat.completions.create(**completion_kwargs)
                    async for chunk in stream:
                        usage = getattr(chunk, 'usage', None)
                        if usage is not None:
                            # This protocol's `prompt_tokens` is ALREADY
                            # cache-inclusive (cached reads are subtracted out
                            # of it, if the provider reports them at all), so the
                            # cache fields are deliberately left at 0 here: they
                            # are only a separate line item on Anthropic's wire
                            # format.  Filling them would double count.
                            yield UsageUpdate(input_tokens=getattr(usage, 'prompt_tokens', 0) or 0, output_tokens=getattr(usage, 'completion_tokens', 0) or 0)
                        choices = getattr(chunk, 'choices', None) or []
                        if not choices:
                            # usage-only chunk
                            continue
                        choice = choices[0]
                        delta = getattr(choice, 'delta', None)
                        if delta is not None:
                            reasoning = getattr(delta, 'reasoning_content', None)
                            if reasoning:
                                emitted = True
                                yield ReasoningDelta(text=reasoning)
                            content = getattr(delta, 'content', None)
                            if content:
                                emitted = True
                                yield TextDelta(text=content)
                            for fragment in getattr(delta, 'tool_calls', None) or []:
                                state = _state(getattr(fragment, 'index', 0) or 0)
                                fragment_id = getattr(fragment, 'id', None)
                                if fragment_id:
                                    state['id'] = fragment_id
                                function = getattr(fragment, 'function', None)
                                if function is not None:
                                    name = getattr(function, 'name', None)
                                    if name:
                                        state['name'] = name
                                    arguments_delta = getattr(function, 'arguments', None)
                                    if arguments_delta:
                                        state['raw'] += arguments_delta
                                        if state['started']:
                                            state['emitted'] = len(state['raw'])
                                            emitted = True
                                            yield ToolCallArgumentsDelta(id=state['id'], arguments_delta=arguments_delta)
                                for event in _start_events(state):
                                    emitted = True
                                    yield event
                        if getattr(choice, 'finish_reason', None) == 'tool_calls':
                            for index in sorted(pending):
                                state = pending[index]
                                for event in _start_events(state):
                                    emitted = True
                                    yield event
                                emitted = True
                                yield _complete_event(state)
                            pending.clear()
                    # The stream can end without finish_reason == 'tool_calls' (some
                    # providers report 'stop' for tool calls), so finalise anything left.
                    for index in sorted(pending):
                        state = pending[index]
                        for event in _start_events(state):
                            emitted = True
                            yield event
                        emitted = True
                        yield _complete_event(state)
                    pending.clear()
                    yield Done()
                    break
                except (GeneratorExit, asyncio.CancelledError):
                    # Cancellation is never retried; it must win over any
                    # timeout handling below.
                    raise
                except APITimeoutError as exc:
                    wait = min(_RETRY_BACKOFF_MAX_SECONDS, _RETRY_BACKOFF_BASE_SECONDS * (2 ** attempt))
                    # Not retryable once anything reached the caller, once the
                    # attempts are spent, or once the next wait would breach the
                    # total budget; ``raise`` falls through to the Interrupted
                    # path below, which is today's behaviour unchanged.
                    if emitted or attempt + 1 >= max_attempts or total_wait + wait > _RETRY_TOTAL_BUDGET_SECONDS:
                        raise
                    if stream is not None:
                        try:
                            await stream.close()
                        except Exception as close_exc:
                            log('DEBUG', 'llm.openai', f'Closing stream failed: {close_exc}')
                        # Never reuse a dead stream: the retry re-issues create().
                        stream = None
                    attempt += 1
                    total_wait += wait
                    log('WARNING', 'llm.openai', f'Stream timed out before the first token (attempt {attempt} of {max_attempts} used); retrying in {wait:.1f}s: {type(exc).__name__}: {exc}')
                    await asyncio.sleep(wait)
        except (GeneratorExit, asyncio.CancelledError):
            # Both derive from BaseException, so the clause below cannot swallow
            # them; spelled out so a future widening of that clause cannot turn a
            # cancellation into an Interrupted event. Never retried.
            raise
        except Exception as exc:
            # Broad by design, mirroring chat_completion's own final except:
            # the event carries only the failure's type and the turn loop
            # classifies it, so a provider that answers with a non-stream object
            # (AttributeError/TypeError here) must not escape as a crash.
            log('WARNING', 'llm.openai', f'Stream failed mid-flight: {type(exc).__name__}: {exc}')
            yield Interrupted(reason=f'provider_error: {type(exc).__name__}')
            return
        finally:
            if stream is not None:
                try:
                    await stream.close()
                except Exception as exc:
                    log('DEBUG', 'llm.openai', f'Closing stream failed: {exc}')

    def parse_response(self, raw_response: Any, start_time: float) -> LLMResponse:
        """Parse OpenAI-compatible response"""
        import os
        import sys
        latency = (time.time() - start_time) * 1000
        if os.environ.get('DEBUG_OPENAI'):
            log('DEBUG', 'llm.openai', f'[DEBUG_PARSE_RESPONSE] Starting parse, raw_response type: {type(raw_response)}')
            if hasattr(raw_response, '__dict__'):
                log('DEBUG', 'llm.openai', f'[DEBUG_PARSE_RESPONSE] raw_response has __dict__')
                for key, value in raw_response.__dict__.items():
                    if key == '_response' or key == 'response':
                        continue
                    log('DEBUG', 'llm.openai', f'[DEBUG_PARSE_RESPONSE]   {key}: {value}')
            elif isinstance(raw_response, dict):
                log('DEBUG', 'llm.openai', f'[DEBUG_PARSE_RESPONSE] raw_response is dict, keys: {list(raw_response.keys())}')
            elif isinstance(raw_response, str):
                log('DEBUG', 'llm.openai', f'[DEBUG_PARSE_RESPONSE] raw_response is string (len={len(raw_response)}): {raw_response[:200]}')
            else:
                log('DEBUG', 'llm.openai', f'[DEBUG_PARSE_RESPONSE] raw_response repr: {repr(raw_response)[:200]}')
        if isinstance(raw_response, str):
            if os.environ.get('DEBUG_OPENAI'):
                pass
            raise ValueError(f'API returned string instead of JSON response: {raw_response[:200]}')
        if not hasattr(raw_response, 'choices'):
            if os.environ.get('DEBUG_OPENAI'):
                log('DEBUG', 'llm.openai', f"[DEBUG_PARSE_RESPONSE] ERROR: raw_response missing 'choices' attribute")
                log('DEBUG', 'llm.openai', f'[DEBUG_PARSE_RESPONSE] raw_response attributes: {dir(raw_response)}')
                if hasattr(raw_response, '__dict__'):
                    log('DEBUG', 'llm.openai', f'[DEBUG_PARSE_RESPONSE] raw_response __dict__ keys: {list(raw_response.__dict__.keys())}')
            raise AttributeError(f"Response missing 'choices' attribute. Response type: {type(raw_response)}")
        if not raw_response.choices:
            if os.environ.get('DEBUG_OPENAI'):
                log('DEBUG', 'llm.openai', f'[DEBUG_PARSE_RESPONSE] ERROR: raw_response.choices is empty')
            raise ValueError('Response has empty choices list')
        message = raw_response.choices[0].message
        content = message.content or ''
        tool_calls = None
        if hasattr(message, 'tool_calls') and message.tool_calls:
            tool_calls = []
            for idx, tc in enumerate(message.tool_calls):
                if hasattr(tc, '__dict__'):
                    pass
                elif isinstance(tc, dict):
                    pass
                if hasattr(tc, 'function'):
                    name = tc.function.name
                    arguments = tc.function.arguments
                    tc_id = tc.id
                elif 'custom' in tc:
                    custom_data = tc.get('custom', {})
                    name = custom_data.get('name')
                    arguments = custom_data.get('arguments')
                    tc_id = tc.get('id')
                else:
                    func = tc.get('function', {})
                    name = func.get('name')
                    arguments = func.get('arguments')
                    tc_id = tc.get('id')
                tc_type = 'function'
                if hasattr(tc, 'type'):
                    tc_type = tc.type
                elif isinstance(tc, dict) and 'type' in tc:
                    tc_type = tc.get('type')
                is_stepfun = 'stepfun' in self.config.model.lower()
                is_openrouter = self.config.base_url and 'openrouter' in self.config.base_url.lower()
                if is_openrouter and is_stepfun and (tc_type == 'custom'):
                    tool_calls.append({'id': tc_id, 'type': 'function', 'function': {'name': name, 'arguments': arguments}})
                else:
                    if tc_type not in ['function', 'custom']:
                        tc_type = 'function'
                    tool_calls.append({'id': tc_id, 'type': 'function', 'function': {'name': name, 'arguments': arguments}})
        usage = {}
        if hasattr(raw_response, 'usage'):
            usage = {'prompt_tokens': raw_response.usage.prompt_tokens, 'completion_tokens': raw_response.usage.completion_tokens, 'total_tokens': raw_response.usage.total_tokens}
        reasoning = None
        for attr_name in ('reasoning_content', 'reasoning', 'thinking'):
            if hasattr(message, attr_name) and getattr(message, attr_name):
                reasoning = getattr(message, attr_name)
                break
        if not reasoning:
            import re
            think_match = re.search('<think>(.*?)</think>', content, flags=re.DOTALL)
            if think_match:
                reasoning = think_match.group(1).strip()
                content = re.sub('<think>.*?</think>', '', content, flags=re.DOTALL).strip()
        return LLMResponse(content=content, reasoning=reasoning if reasoning else None, tool_calls=tool_calls, usage=usage, raw_response=raw_response, provider=self.provider_name, model=self.config.model, latency_ms=latency)

    def count_tokens(self, messages: List[Dict], tools: Optional[List]=None) -> int:
        """Count tokens using tiktoken

        Per-message counts come from the shared estimator
        (agent.core.token_counter.estimate_message_tokens), so a message with
        pasted images is billed as its text plus a flat per-image allowance
        rather than as the id characters, and the same message costs the same
        here as in the context builder.
        """
        if self.encoding is None:
            self._load_encoding()
        try:
            total = 0
            for msg in messages:
                total += estimate_message_tokens(msg, encoder=self.encoding)
                # The wire format prefixes every message with its role.
                total += estimate_message_tokens(f"{msg.get('role', '')}: ", encoder=self.encoding)
            if tools:
                total += estimate_message_tokens(str(tools), encoder=self.encoding)
            return total
        except Exception as e:
            log('WARNING', 'llm.openai', f'Token counting failed: {e}')
            return 0

    def _calculate_cost(self, response: LLMResponse) -> float:
        """Price a response in three tiers, most precise first.

        1. **The model catalogue** -- ``cost_input_per_million`` /
           ``cost_output_per_million`` (already USD per million tokens) for this
           model under this provider's vendor.  Used only when a vendor resolves
           AND both numbers are published; a half price is not a price.
        2. **The deprecated ``PRICING`` table** -- the hand-maintained rates that
           pre-date the catalogue.  Tier 1 is skipped for almost every real
           profile (see the note on ``PRICING``), so this table is what keeps a
           known model's cost from collapsing to 0.0.
        3. **No price** -- warn once per model and report 0.0, which is what
           ``LLMProvider.track_usage`` accumulates.  A model nobody can price
           costs nothing here rather than carrying an invented rate presented as
           a measurement.

        The ordering is deliberately lossless: the catalogue can only ADD
        precision, never subtract a price the table already knew.
        """
        model = self.config.model
        prompt_tokens = response.usage.get('prompt_tokens', 0)
        completion_tokens = response.usage.get('completion_tokens', 0)

        vendor = (
            getattr(self.config, 'vendor', None)
            or catalogue_vendor(getattr(self.config, 'provider_type', None))
        )
        info = get_model(vendor, model) if vendor and model else None
        if info is not None:
            cost_input = info.cost_input_per_million
            cost_output = info.cost_output_per_million
            if cost_input is not None and cost_output is not None:
                return (prompt_tokens * cost_input + completion_tokens * cost_output) / 1000000

        pricing = self.PRICING.get(model)
        if pricing is not None:
            return (
                prompt_tokens * pricing['input'] / 1000000
                + completion_tokens * pricing['output'] / 1000000
            )

        if model not in _warned_unpriced_models:
            _warned_unpriced_models.add(model)
            logger.warning(
                'no pricing entry for model %r; cost reporting will show 0',
                model,
            )
        return 0.0