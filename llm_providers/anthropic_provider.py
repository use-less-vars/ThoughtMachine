"""
Anthropic Claude provider implementation.
Supports Claude models with tool use .
"""
from typing import Dict, List, Any, Optional
import logging
import time
import json
import os
import sys
import anthropic
from anthropic import APIError, RateLimitError
try:
    from anthropic import APITimeoutError
except ImportError:  # pragma: no cover - SDK < 1.0
    class APITimeoutError(APIError):  # never raised by old SDKs
        pass
from .base import LLMProvider, ProviderConfig, LLMResponse
from agent.config.secret import reveal_secret
from .tool_converter import ToolFormatConverter
from .exceptions import ProviderError, RateLimitExceeded, AuthenticationError, TokenLimitExceededError, ProviderTimeoutError
from agent.core.image_store import (
    IMAGE_UNAVAILABLE_PLACEHOLDER,
    IMAGE_UNSUPPORTED_PLACEHOLDER,
)
from agent.core.ir import UnsupportedContentError
from .model_catalogue import get_model
from agent.logging import log

logger = logging.getLogger(__name__)

#: Output-token budget sent when neither the caller nor the catalogue says
#: otherwise.
#:
#: This is a *transport* floor, not a model fact: the Messages API requires
#: ``max_tokens`` on every request, so some value must be sent.  It is never a
#: ceiling claim -- when the model catalogue knows the model's real
#: ``max_output``, that number is sent instead.
ANTHROPIC_TRANSPORT_FLOOR_MAX_TOKENS = 4096

# Models already reported as having no pricing entry, so cost reporting warns
# once per model rather than once per response.
#
# Two facts decide what "no pricing entry" means here, and both are load-bearing:
#
# * ``provider_type`` is a PROTOCOL (see ``llm_providers/protocol_specs.PROTOCOLS``
#   and ``derive_provider_type``), but this adapter's is literally ``anthropic``
#   -- one string that is both the protocol and a catalogue vendor id, so
#   ``catalogue_vendor`` does resolve for this family and the catalogue tier of
#   ``_calculate_cost`` runs.  That is not true tree-wide: the OpenAI-compatible
#   family carries ``openai_compatible``, which names no vendor, so tier 1 is
#   skipped there and its deprecated ``PRICING`` table is what prices those
#   models.
# * the catalogue is FORWARD-DATED (it names gpt-5/gpt-6-era ids and the current
#   Claude generations), so historical models such as the Claude 3 family are
#   legitimately absent from it.  Absent means unpriced -- 0.0 plus one warning
#   -- and never a substituted rate: a wrong number is worse than a missing one.
#   The deprecated ``PRICING`` table is what keeps those old ids from collapsing
#   to 0.0.
_warned_unpriced_models = set()

# Images already reported as unsendable through this adapter, keyed by
# ``(model, image_id)``.  A transcript is rebuilt on every turn, so without this
# the warning would repeat once per image per turn.
_warned_unsupported_images = set()

# Models already reported as having no known output limit, so the fallback
# warning fires once per model rather than once per request.
_warned_unknown_output_limits = set()

#: Internal-only transcript roles that still have to reach the wire.
#:
#: ``paused_draft`` is a partial answer the user interrupted mid-stream; it is
#: assistant content, so it travels as one.  Mapped explicitly instead of
#: leaning on the catch-all ``'user' if role == 'user' else 'assistant'``
#: coercion in ``_serialize_messages``, so the two adapters state the same
#: choice in one place each rather than diverging silently (``build_wire_messages``
#: in ``openai_compatible`` carries the OpenAI-side copy).
_WIRE_ROLE_OVERRIDES = {'paused_draft': 'assistant'}


class AnthropicProvider(LLMProvider):
    """
    Provider for Anthropic Claude API.
    Supports Claude 3 Opus, Sonnet, Haiku with tool use .
    """

    #: DEPRECATED -- superseded by the model catalogue, kept as the second tier
    #: of ``_calculate_cost`` so that removing it cannot LOWER a price we already
    #: knew.  It survives because the catalogue is FORWARD-DATED (it names the
    #: claude-*-5 era), so the Claude 3 ids below are legitimately absent from it
    #: and tier 1 cannot price them; without this table they would report 0.0.
    #: Note that this adapter can reach tier 1 at all only because its
    #: ``provider_type`` happens to be the string ``anthropic`` -- which is both a
    #: PROTOCOL and a catalogue vendor id.  That coincidence is not true of the
    #: OpenAI-compatible family (``provider_type`` there is
    #: ``openai_compatible``, a protocol the catalogue does not know as a vendor).
    #: Delete this table once a profile can name its vendor explicitly -- see the
    #: vendor-identity follow-up (plumbing provider/vendor identity from the
    #: profile through ``ProviderConfig.provider_type``).
    PRICING = {'claude-3-opus-20240229': {'input': 15.0, 'output': 75.0}, 'claude-3-sonnet-20240229': {'input': 3.0, 'output': 15.0}, 'claude-3-haiku-20240307': {'input': 0.25, 'output': 1.25}, 'claude-3.5-sonnet-20240620': {'input': 3.0, 'output': 15.0}}

    def __init__(self, config: ProviderConfig):
        super().__init__(config)
        # REVEAL SITE: the raw key crosses into the Anthropic SDK here (it
        # becomes the ``x-api-key`` header inside the SDK).
        self.client = anthropic.Anthropic(
            api_key=reveal_secret(config.api_key),
            timeout=config.timeout,
            max_retries=config.max_retries,
            # The profile's endpoint, forwarded as data: a Claude-compatible
            # proxy or a self-hosted gateway is reached through this, not
            # through a new protocol.  ``None`` keeps the SDK default.
            base_url=config.base_url or None,
            # ``extra_headers`` is the profile's additive header set (an
            # ``auth.header_name`` override lands here); the SDK still sends
            # its own ``x-api-key``.
            default_headers=dict(config.extra_headers) if config.extra_headers else None,
        )
        self.converter = ToolFormatConverter()

    @staticmethod
    def _to_tool_use_block(tool_call: Any) -> Dict[str, Any]:
        """Convert one internal tool_call entry into an Anthropic ``tool_use`` block.

        Accepts both the dict shape produced by ``parse_response``
        (``{'id', 'type': 'function', 'function': {'name', 'arguments'}}``) and
        object-style tool calls (attribute access).
        """
        if isinstance(tool_call, dict):
            call_id = tool_call.get('id')
            function = tool_call.get('function')
        else:
            call_id = getattr(tool_call, 'id', None)
            function = getattr(tool_call, 'function', None)
        if isinstance(function, dict):
            name = function.get('name')
            arguments = function.get('arguments')
        elif function is not None:
            name = getattr(function, 'name', None)
            arguments = getattr(function, 'arguments', None)
        else:
            name = None
            arguments = None
        if isinstance(arguments, str):
            try:
                parsed_input = json.loads(arguments) if arguments.strip() else {}
            except (ValueError, TypeError):
                parsed_input = {}
        elif isinstance(arguments, dict):
            parsed_input = arguments
        else:
            parsed_input = {}
        return {'type': 'tool_use', 'id': call_id, 'name': name, 'input': parsed_input}

    def _serialize_messages(self, messages: List[Dict[str, Any]]):
        """Convert internal message history into Anthropic Messages API form.

        The Messages API requires structured content blocks:
          * an assistant turn that called tools carries ``tool_use`` blocks;
          * tool output travels back as a **user** turn holding ``tool_result``
            blocks (``role: 'tool'`` does not exist on this API).

        Anthropic rejects two consecutive turns with the same role, so
        consecutive ``role: 'tool'`` messages are merged into a single user
        message carrying one ``tool_result`` block each (parallel tool calls).

        Returns ``(system_prompt, anthropic_messages)``.
        """
        system_msg = None
        anthropic_messages: List[Dict[str, Any]] = []
        last_was_tool_result = False
        for msg in messages:
            role = msg.get('role')
            if isinstance(role, str):
                role = _WIRE_ROLE_OVERRIDES.get(role, role)
            if role == 'system':
                system_msg = msg.get('content')
                continue
            if role == 'tool':
                block = {'type': 'tool_result', 'tool_use_id': msg.get('tool_call_id'), 'content': msg.get('content')}
                if last_was_tool_result and anthropic_messages and anthropic_messages[-1]['role'] == 'user':
                    anthropic_messages[-1]['content'].append(block)
                else:
                    anthropic_messages.append({'role': 'user', 'content': [block]})
                last_was_tool_result = True
                continue
            last_was_tool_result = False
            tool_calls = msg.get('tool_calls') if role == 'assistant' else None
            if tool_calls:
                blocks: List[Dict[str, Any]] = []
                text = msg.get('content')
                if text:
                    blocks.append({'type': 'text', 'text': text})
                for tool_call in tool_calls:
                    blocks.append(self._to_tool_use_block(tool_call))
                anthropic_messages.append({'role': 'assistant', 'content': blocks})
            else:
                anthropic_messages.append({'role': 'user' if role == 'user' else 'assistant', 'content': msg.get('content', '')})
        return system_msg, anthropic_messages

    @staticmethod
    def _entry_id(entry: Any) -> str:
        """Return the image id carried by one ``images`` entry.

        Ids are plain strings; a dict with an ``id``/``image_id`` key is
        tolerated because the frontend may hand over the richer upload
        descriptor.  Mirrors ``openai_compatible._resolve_image_id``; the two
        should move into ``agent.core.image_store`` together.
        """
        if isinstance(entry, dict):
            for key in ('id', 'image_id'):
                candidate = entry.get(key)
                if isinstance(candidate, str):
                    return candidate
        return str(entry)

    @staticmethod
    def _degrade_image_content(
        messages: List[Dict[str, Any]], model: str
    ) -> List[Dict[str, Any]]:
        """Replace pasted images with placeholder text for this adapter.

        ``image`` content blocks are not built here yet, so an id carried past
        this point would be dropped silently and the model would answer a
        question about a screenshot it never saw.  Refusing the conversation is
        the worse option: the image stays in the persisted transcript and this
        adapter is handed it again on every turn, so a single paste would make
        the session permanently unusable.  The honest middle is to say so
        in-band - ``IMAGE_UNSUPPORTED_PLACEHOLDER`` where the screenshot was -
        and to log it once per image.

        Args:
            messages: Canonical messages.
            model: Target model, for the warning only.

        Returns:
            A new list; the caller's transcript is never mutated and the image
            bytes are left untouched in the image store.
        """
        if not any(
            isinstance(msg, dict)
            and (msg.get('images') or msg.get('images_tombstoned'))
            for msg in messages
        ):
            return messages
        degraded: List[Dict[str, Any]] = []
        for msg in messages:
            if not isinstance(msg, dict) or not (
                msg.get('images') or msg.get('images_tombstoned')
            ):
                degraded.append(msg)
                continue
            rewritten = dict(msg)
            image_ids = rewritten.pop('images', None) or []
            # The save-time audit marker never reaches the wire.
            rewritten.pop('images_tombstoned', None)
            content = rewritten.get('content')
            text = content if isinstance(content, str) else (
                '' if content is None else str(content)
            )
            if image_ids:
                placeholders = '\n\n'.join(
                    IMAGE_UNSUPPORTED_PLACEHOLDER for _ in image_ids
                )
            else:
                # Tombstoned at save time (``session/image_retention.py``): the
                # ids were released from the durable transcript, whose
                # ``content`` stays exactly what the user typed, so the
                # placeholder is derived here, at render time.  Exactly one.
                placeholders = IMAGE_UNAVAILABLE_PLACEHOLDER
            rewritten['content'] = (
                f'{text}\n\n{placeholders}' if text.strip() else placeholders
            )
            for entry in image_ids:
                image_id = AnthropicProvider._entry_id(entry)
                key = (model, image_id)
                if key in _warned_unsupported_images:
                    continue
                _warned_unsupported_images.add(key)
                log(
                    'WARNING',
                    'llm.anthropic',
                    f'Pasted image {image_id} is not being sent: the Anthropic adapter '
                    f'does not build image content blocks yet, so model {model!r} is '
                    f'told the screenshot cannot be viewed. Use an OpenAI-compatible '
                    f'vision model to have it see the image.',
                )
            degraded.append(rewritten)
        return degraded

    def _max_tokens_for_request(self, explicit: Optional[int] = None) -> int:
        """Output-token budget for one Messages API call.

        Precedence: an explicit caller override, then the model catalogue's
        ``max_output`` for this exact model id, then
        ``ANTHROPIC_TRANSPORT_FLOOR_MAX_TOKENS``.

        The catalogue is keyed on the bare model id, so an aggregator spelling
        such as ``anthropic/claude-haiku-4-5`` is simply not found and falls
        back with a warning -- never stripped and guessed at, because guessing
        wrong turns into a 400 from the API.
        """
        if explicit is not None:
            return explicit
        model = self.config.model
        # The profile's inferred vendor wins, so a profile that names a
        # different catalogue vendor is priced/capability-checked under it;
        # ``anthropic`` stays the default, which is what this adapter always
        # looked up.
        vendor = getattr(self.config, 'vendor', None) or 'anthropic'
        info = get_model(vendor, model) if model else None
        if info is not None and info.max_output:
            return info.max_output
        if model not in _warned_unknown_output_limits:
            _warned_unknown_output_limits.add(model)
            log(
                'WARNING',
                'llm.anthropic',
                f'No catalogue output limit for model {model!r}; sending '
                f'max_tokens={ANTHROPIC_TRANSPORT_FLOOR_MAX_TOKENS}. If this model '
                f'can emit more, pass max_tokens explicitly.',
            )
        return ANTHROPIC_TRANSPORT_FLOOR_MAX_TOKENS

    def chat_completion(self, messages: List[Dict[str, str]], tools: Optional[List[Dict]]=None, **kwargs) -> LLMResponse:
        """Execute chat completion with Claude API"""
        # Images this adapter cannot express are replaced in-band rather than
        # refused (see _degrade_image_content); the caller's transcript is left
        # alone and the SDK still receives an ordinary text message.
        messages = self._degrade_image_content(messages, self.config.model)
        start_time = time.time()
        try:
            system_msg, anthropic_messages = self._serialize_messages(messages)
            # reasoning_effort is never sent by this adapter.  The Messages API
            # has no effort label: extended reasoning is opted into with a
            # ``thinking`` block that carries a ``budget_tokens`` integer, and
            # this repo has no per-model mapping from low/medium/high to a token
            # budget.  Inventing one would be a guess with real money attached
            # (thinking tokens are billed), so the value is popped here instead:
            # it keeps an unknown parameter out of the request body (a 400) and
            # the log line says the setting is doing nothing.
            reasoning_effort = kwargs.pop('reasoning_effort', None)
            if reasoning_effort:
                log(
                    'INFO',
                    'llm.anthropic',
                    f'reasoning_effort {reasoning_effort!r} not sent: Anthropic '
                    f'takes an extended-reasoning token budget, not an effort '
                    f'label, and no budget is derived for model '
                    f'{self.config.model!r}.',
                )
            api_kwargs = {'model': self.config.model, 'messages': anthropic_messages, 'max_tokens': self._max_tokens_for_request(kwargs.get('max_tokens')), 'temperature': kwargs.get('temperature', self.config.temperature), **kwargs}
            if system_msg:
                api_kwargs['system'] = system_msg
            if tools:
                api_kwargs['tools'] = self.converter.to_anthropic(tools)
            log('DEBUG', 'llm.anthropic', f"[DEBUG_ANTHROPIC] API call: model={api_kwargs.get('model')}, temperature={api_kwargs.get('temperature')}, max_tokens={api_kwargs.get('max_tokens')}, tools_count={(len(tools) if tools else 0)}, api_key={self.config.api_key}")
            # Last point where this repo still owns the request body: the
            # ``system`` fold (:239) and the ``tools`` conversion (:241) are done,
            # the next statement hands the dict to the SDK.  Opt-in dump; a no-op
            # (first line: ``if not self.enabled: return``) when off.
            self.config.payload_dump.dump(
                provider='anthropic',
                model=self.config.model,
                base_url=self.config.base_url,
                body=api_kwargs,
            )
            response = self.client.messages.create(**api_kwargs)
            if os.environ.get('DEBUG_ANTHROPIC'):
                raw_str = str(response)
                if len(raw_str) > 1000:
                    raw_str = raw_str[:1000] + f'... (truncated, total {len(raw_str)} chars)'
                log('DEBUG', 'llm.anthropic', f'[DEBUG_ANTHROPIC_RAW] Raw API response type: {type(response)}')
                log('DEBUG', 'llm.anthropic', f'[DEBUG_ANTHROPIC_RAW] Raw API response: {raw_str}')
            if os.environ.get('DEBUG_ANTHROPIC'):
                log('DEBUG', 'llm.anthropic', f'[DEBUG_BEFORE_PARSE] Response type: {type(response)}')
                if hasattr(response, '__dict__'):
                    log('DEBUG', 'llm.anthropic', f'[DEBUG_BEFORE_PARSE] Response has __dict__, keys: {list(response.__dict__.keys())}')
                    try:
                        import json
                        resp_json = json.dumps(response.__dict__, default=str, indent=2)
                        if len(resp_json) > 2000:
                            resp_json = resp_json[:2000] + '... (truncated)'
                        log('DEBUG', 'llm.anthropic', f'[DEBUG_BEFORE_PARSE] Response JSON: {resp_json}')
                    except:
                        pass
                elif isinstance(response, dict):
                    log('DEBUG', 'llm.anthropic', f'[DEBUG_BEFORE_PARSE] Response is dict, keys: {list(response.keys())}')
                elif isinstance(response, str):
                    log('DEBUG', 'llm.anthropic', f'[DEBUG_BEFORE_PARSE] WARNING: Response is string, not JSON object: {response[:500]}')
                else:
                    log('DEBUG', 'llm.anthropic', f'[DEBUG_BEFORE_PARSE] Response repr: {repr(response)[:500]}')
            llm_response = self.parse_response(response, start_time)
            self.track_usage(llm_response)
            return llm_response
        except UnsupportedContentError:
            # Keep the capability refusal's own type (see _reject_image_content).
            raise
        except RateLimitError as e:
            if os.environ.get('DEBUG_ANTHROPIC'):
                log('DEBUG', 'llm.anthropic', f'[DEBUG_ANTHROPIC_ERROR] RateLimitError: {e}')
            raise RateLimitExceeded(f'Rate limit exceeded: {e}')
        except APIError as e:
            if isinstance(e, APITimeoutError):
                raise ProviderTimeoutError(f'Request timed out: {e}')
            if os.environ.get('DEBUG_ANTHROPIC'):
                log('DEBUG', 'llm.anthropic', f'[DEBUG_ANTHROPIC_ERROR] APIError: {e}')
                if hasattr(e, 'response'):
                    try:
                        resp_text = str(e.response)
                        if len(resp_text) > 1000:
                            resp_text = resp_text[:1000] + f'... (truncated, total {len(resp_text)} chars)'
                        log('DEBUG', 'llm.anthropic', f'[DEBUG_ANTHROPIC_ERROR] APIError response: {resp_text}')
                    except:
                        pass
            # Detect context-length exceeded errors (Anthropic returns 'too many tokens' or similar)
            error_str = str(e)
            has_context_length_error = 'too many tokens' in error_str.lower() or 'maximum context length' in error_str.lower() or 'context length' in error_str.lower() or 'prompt is too long' in error_str.lower()
            if has_context_length_error:
                log('WARNING', 'llm.anthropic', f'Token limit exceeded detected: {error_str[:200]}')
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
        except Exception as e:
            if isinstance(e, APITimeoutError):
                raise ProviderTimeoutError(f'Request timed out: {e}')
            if os.environ.get('DEBUG_ANTHROPIC'):
                log('DEBUG', 'llm.anthropic', f'[DEBUG_ANTHROPIC_ERROR] Exception type: {type(e)}')
                log('DEBUG', 'llm.anthropic', f'[DEBUG_ANTHROPIC_ERROR] Exception message: {e}')
                if hasattr(e, 'response'):
                    try:
                        resp_text = str(e.response)
                        if len(resp_text) > 1000:
                            resp_text = resp_text[:1000] + f'... (truncated, total {len(resp_text)} chars)'
                        log('DEBUG', 'llm.anthropic', f'[DEBUG_ANTHROPIC_ERROR] Exception response: {resp_text}')
                    except:
                        pass
            err_msg = f'Unexpected error: {e}'
            provider_error = ProviderError(err_msg)
            if hasattr(e, 'response'):
                provider_error.raw_response = e.response
            raise provider_error

    def parse_response(self, raw_response: Any, start_time: float) -> LLMResponse:
        """Parse Anthropic-specific response format """
        latency = (time.time() - start_time) * 1000
        if os.environ.get('DEBUG_ANTHROPIC'):
            log('DEBUG', 'llm.anthropic', f'[DEBUG_PARSE_RESPONSE] Starting parse, raw_response type: {type(raw_response)}')
            if hasattr(raw_response, '__dict__'):
                log('DEBUG', 'llm.anthropic', f'[DEBUG_PARSE_RESPONSE] raw_response has __dict__')
                for key, value in raw_response.__dict__.items():
                    if key == '_response' or key == 'response':
                        continue
                    log('DEBUG', 'llm.anthropic', f'[DEBUG_PARSE_RESPONSE]   {key}: {value}')
            elif isinstance(raw_response, dict):
                log('DEBUG', 'llm.anthropic', f'[DEBUG_PARSE_RESPONSE] raw_response is dict, keys: {list(raw_response.keys())}')
            elif isinstance(raw_response, str):
                log('DEBUG', 'llm.anthropic', f'[DEBUG_PARSE_RESPONSE] raw_response is string (len={len(raw_response)}): {raw_response[:200]}')
            else:
                log('DEBUG', 'llm.anthropic', f'[DEBUG_PARSE_RESPONSE] raw_response repr: {repr(raw_response)[:200]}')
        if isinstance(raw_response, str):
            if os.environ.get('DEBUG_ANTHROPIC'):
                log('DEBUG', 'llm.anthropic', f'[DEBUG_PARSE_RESPONSE] ERROR: API returned string instead of JSON: {raw_response}')
            raise ValueError(f'API returned string instead of JSON response: {raw_response[:200]}')
        if not hasattr(raw_response, 'content'):
            if os.environ.get('DEBUG_ANTHROPIC'):
                log('DEBUG', 'llm.anthropic', f"[DEBUG_PARSE_RESPONSE] ERROR: raw_response missing 'content' attribute")
                log('DEBUG', 'llm.anthropic', f'[DEBUG_PARSE_RESPONSE] raw_response attributes: {dir(raw_response)}')
                if hasattr(raw_response, '__dict__'):
                    log('DEBUG', 'llm.anthropic', f'[DEBUG_PARSE_RESPONSE] raw_response __dict__ keys: {list(raw_response.__dict__.keys())}')
            raise AttributeError(f"Response missing 'content' attribute. Response type: {type(raw_response)}")
        content = ''
        reasoning = ''
        tool_calls = []
        for content_block in raw_response.content:
            if content_block.type == 'text':
                content += content_block.text
            elif content_block.type == 'thinking':
                if hasattr(content_block, 'thinking'):
                    reasoning += content_block.thinking + '\n'
                elif isinstance(content_block, dict) and 'thinking' in content_block:
                    reasoning += content_block['thinking'] + '\n'
            elif content_block.type == 'tool_use':
                if hasattr(content_block, 'name'):
                    name = content_block.name
                    arguments = json.dumps(content_block.input)
                    cb_id = content_block.id
                else:
                    name = content_block.get('name')
                    arguments = json.dumps(content_block.get('input', {}))
                    cb_id = content_block.get('id')
                tool_calls.append({'id': cb_id, 'type': 'function', 'function': {'name': name, 'arguments': arguments}})
        usage = {}
        if hasattr(raw_response, 'usage'):
            # 'prompt_tokens' stays the UNCACHED prompt: cost pricing reads this
            # key (base.track_usage -> _calculate_cost) and cache reads are
            # billed at a different rate, so folding them in would mis-price
            # every cached turn.  The cached prompt is carried in its own keys
            # for the token monitor; getattr defaults are required because the
            # SDK may report neither field (and test doubles omit them).
            usage = {
                'prompt_tokens': raw_response.usage.input_tokens,
                'completion_tokens': raw_response.usage.output_tokens,
                'total_tokens': raw_response.usage.input_tokens + raw_response.usage.output_tokens,
                'cache_read_input_tokens': getattr(raw_response.usage, 'cache_read_input_tokens', 0) or 0,
                'cache_creation_input_tokens': getattr(raw_response.usage, 'cache_creation_input_tokens', 0) or 0,
            }
        return LLMResponse(content=content, reasoning=reasoning if reasoning else None, tool_calls=tool_calls if tool_calls else None, usage=usage, raw_response=raw_response, provider='anthropic', model=self.config.model, latency_ms=latency)

    def count_tokens(self, messages: List[Dict], tools: Optional[List]=None) -> int:
        """
        Count tokens using Anthropic's token counting API .
        Falls back to estimation if API not available.
        """
        try:
            anthropic_messages = []
            for msg in messages:
                if msg['role'] != 'system':
                    anthropic_messages.append({'role': 'user' if msg['role'] == 'user' else 'assistant', 'content': msg['content']})
            response = self.client.beta.messages.count_tokens(model=self.config.model, messages=anthropic_messages)
            return response.input_tokens
        except Exception as e:
            log('WARNING', 'llm.anthropic', f'Anthropic token counting failed: {e}')
            text = ' '.join([m.get('content', '') for m in messages])
            return len(text) // 4

    def _calculate_cost(self, response: LLMResponse) -> float:
        """Price a response in three tiers, most precise first.

        1. **The model catalogue** -- ``cost_input_per_million`` /
           ``cost_output_per_million`` for this exact model id under
           ``anthropic``, the same bare-id lookup ``_max_tokens_for_request``
           uses (so an aggregator spelling such as
           ``anthropic/claude-haiku-4-5`` is simply not found).  Used only when
           both numbers are published; a half price is not a price.
        2. **The deprecated ``PRICING`` table** -- the hand-maintained rates that
           pre-date the catalogue.  The snapshot is forward-dated, so ids such as
           the Claude 3 family are legitimately absent from it and tier 1 cannot
           price them; without this table their cost would collapse to 0.0.
        3. **No price** -- warn once per model and report 0.0, which is what
           ``LLMProvider.track_usage`` accumulates.

        The ordering is deliberately lossless: the catalogue can only ADD
        precision, never subtract a price the table already knew.
        """
        model = self.config.model
        prompt_tokens = response.usage.get('prompt_tokens', 0)
        completion_tokens = response.usage.get('completion_tokens', 0)

        # As _max_tokens_for_request: the profile's vendor wins, ``anthropic``
        # is the fallback this adapter has always used.
        vendor = getattr(self.config, 'vendor', None) or 'anthropic'
        info = get_model(vendor, model) if model else None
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