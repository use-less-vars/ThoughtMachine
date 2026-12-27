"""
Context Builder: Decides which parts of user_history should be sent to the LLM.

Provides strategies for building the agent_context from the full user_history,
allowing the agent to operate within token limits while preserving the full
conversation for the user's view.
"""
from abc import ABC, abstractmethod
from typing import List, Dict, Any, Optional, Tuple
import tiktoken
import os
import logging
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)) + '/../')

from agent.core.message import Message

logger = logging.getLogger(__name__)
# Lazy import to avoid circular dependency
_log_real = None
def log(level, tag, message, data=None, event_type=None, truncate_hint=None):
    global _log_real
    if _log_real is None:
        from agent.logging import log as real_log
        _log_real = real_log
    return _log_real(level, tag, message, data, event_type, truncate_hint)
# Import for Phase 3 debugging
try:
    from agent.logging_helpers import dump_messages
    DUMP_MESSAGES_AVAILABLE = True
except ImportError:
    DUMP_MESSAGES_AVAILABLE = False
    dump_messages = lambda messages, label: None
DEBUG_CONTEXT = os.environ.get('DEBUG_CONTEXT') is not None

#: Content of the synthetic tool result emitted for a tool call whose result was
#: never committed.  The call itself is KEPT (dropping it erased the record that
#: the call was ever made); only its missing result is stood in for, so the
#: assistant's ``tool_calls`` have one result each.
MISSING_TOOL_RESULT_CONTENT = (
    '[no result committed: the tool call was interrupted before it returned]'
)

# Import shared turn-grouping utility
try:
    from agent.core.message_utils import group_messages_into_turns
except ImportError:
    # Fallback in case of circular import - define inline
    def group_messages_into_turns(messages):
        """Inline fallback for turn grouping (avoids circular imports)."""
        turns = []
        current_turn = []
        for msg in messages:
            role = msg.get('role')
            if role == 'system' or msg.get('is_system_notification') is True:
                continue
            if role == 'user':
                if current_turn:
                    turns.append(current_turn)
                current_turn = [msg]
            elif role == 'assistant' and msg.get('tool_calls'):
                if current_turn:
                    turns.append(current_turn)
                current_turn = [msg]
            elif current_turn:
                if role == 'tool':
                    has_tool_call_assistant = any(
                        m.get('role') == 'assistant' and m.get('tool_calls')
                        for m in current_turn
                    )
                    if has_tool_call_assistant:
                        current_turn.append(msg)
                    else:
                        continue
                else:
                    current_turn.append(msg)
            else:
                continue
        if current_turn:
            turns.append(current_turn)
        valid = [t for t in turns if t and (t[0].get('role') == 'user' or (t[0].get('role') == 'assistant' and t[0].get('tool_calls')))]
        return valid

class ContextBuilder(ABC):
    """Abstract base class for context building strategies."""

    @abstractmethod
    def build(self, user_history: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Build the agent_context from the full user_history.

        Args:
            user_history: Complete list of message dicts (role, content)

        Returns:
            A list of message dicts to be sent to the LLM.
        """
        pass

    def _estimate_tokens(self, message: Dict[str, Any], encoder: Optional[tiktoken.Encoding]=None) -> int:
        """Estimate token count for a message.

        Delegates to agent.core.token_counter.estimate_message_tokens, the one
        estimator shared with the token counter, the worker context and the
        provider adapters, so a message carrying pasted images is billed as
        text plus a flat per-image allowance everywhere instead of as the JSON
        text of the message dict.
        """
        log('DEBUG', 'core.context_builder', f"_estimate_tokens called, message role: {message.get('role', 'unknown')}")
        content_preview = str(message.get('content', ''))[:100].replace('\n', ' ') if 'content' in message else 'no content'
        log('DEBUG', 'core.context_builder', f'  content preview: {content_preview}')
        # Imported lazily: this module is imported while the agent bootstraps.
        from agent.core.token_counter import estimate_message_tokens
        if encoder is None:
            try:
                encoder = tiktoken.get_encoding('cl100k_base')
            except Exception:
                encoder = None
        token_count = estimate_message_tokens(message, encoder=encoder)
        log('DEBUG', 'core.context_builder', f'  estimated tokens: {token_count}')
        return token_count

    @staticmethod
    def _cleanup_orphaned_tool_messages(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Remove orphaned tool messages and fix incomplete tool call sequences.
        
        This prevents "Tool results must follow an assistant tool call" and 
        "insufficient tool messages following tool_calls message" errors from the LLM.
        
        Handles three cases:
        1. Tool messages without a preceding assistant with tool_calls (orphaned)
        2. Tool messages that don't match any tool_call_id from the preceding assistant
        3. Assistant messages with tool_calls that don't have complete tool responses
        4. Duplicate tool messages for the same tool_call_id
        
        A tool call whose result never landed KEEPS its place in the assistant
        message's ``tool_calls``; the missing result is represented by ONE
        synthetic ``role: 'tool'`` message per missing ``tool_call_id``, emitted
        in ``tool_calls`` order where a real result would have gone
        (``context_builder.MISSING_TOOL_RESULT_CONTENT``).  Dropping the
        ``tool_calls`` instead turned an interrupted call into a silent gap: an
        assistant with no calls left is indistinguishable from one that never
        called anything.  The result window is idempotent: a synthetic result
        carries its own ``tool_call_id``, so a second pass reads the window as
        complete and emits nothing further.

        INVARIANT: this may hide a tool CALL that never produced a result -- it
        may never hide a result the harness already handed to the model.  The
        result is evidence, and a model that loses evidence reports phantom
        work as if it had never happened.  A system notice that lands inside a
        tool window (a pause pressed while the tool was still running, an
        out-of-band ``inject_system_notice``, a monitor warning) therefore does
        NOT end that window: the notice is collected and re-emitted AFTER the
        results it interleaves with, so ``assistant(tool_calls) -> notice ->
        tool(result)`` is composed as ``assistant(tool_calls) ->
        tool(result) -> notice``.  The model reads the evidence before the
        instruction.

        Returns a new list with valid message sequences only.
        """
        if not messages:
            return messages
        result = []
        i = 0
        n = len(messages)
        while i < n:
            msg = messages[i]
            role = msg.get('role')
            if role == 'assistant' and msg.get('tool_calls'):
                tool_calls = msg.get('tool_calls', [])
                tool_call_id_to_call = {}
                for tc in tool_calls:
                    tc_id = tc.get('id')
                    if tc_id:
                        tool_call_id_to_call[tc_id] = tc
                tool_messages = []
                # Notices interleaved with this window's results.  Skipping
                # over them -- instead of letting one end the scan -- is what
                # keeps a result that arrives after a pause notice from being
                # read as an orphan.  They are re-emitted below, after it.
                deferred_notices = []
                j = i + 1
                while j < n:
                    next_msg = messages[j]
                    if next_msg.get('role') == 'tool':
                        tool_messages.append(next_msg)
                        j += 1
                        continue
                    if ContextBuilder._is_system_notice(next_msg):
                        deferred_notices.append(next_msg)
                        j += 1
                        continue
                    break
                tool_call_id_to_message = {}
                extra_tool_messages = []
                for tool_msg in tool_messages:
                    tool_call_id = tool_msg.get('tool_call_id')
                    if tool_call_id in tool_call_id_to_call:
                        if tool_call_id not in tool_call_id_to_message:
                            tool_call_id_to_message[tool_call_id] = tool_msg
                        else:
                            extra_tool_messages.append(tool_msg)
                            logger.warning(f'[DEBUG_CONTEXT] Removing duplicate tool message for tool_call_id: {tool_call_id}')
                    else:
                        extra_tool_messages.append(tool_msg)
                        logger.warning(f'[DEBUG_CONTEXT] Removing tool message with non-matching tool_call_id: {tool_call_id}')
                if len(tool_call_id_to_message) < len(tool_call_id_to_call):
                    missing_count = len(tool_call_id_to_call) - len(tool_call_id_to_message)
                    missing_ids = [tc_id for tc_id in tool_call_id_to_call
                                   if tc_id not in tool_call_id_to_message]
                    cleaned_msg = msg.copy()
                    # A committed Respond's answer lives only in its call
                    # arguments: Respond.execute() returns self.content as the
                    # tool result, so nothing copies it into assistant content.
                    # If that result never landed, the call's arguments are the
                    # only copy of the answer. Recover it into the assistant
                    # content as well as standing in for the missing result.
                    _content = cleaned_msg.get('content')
                    if isinstance(_content, str):
                        _empty_content = not _content.strip()
                    else:
                        _empty_content = not _content
                    recovered = ''
                    if _empty_content:
                        recovered = ContextBuilder._recover_orphaned_payloads(tool_calls, missing_ids)
                        if recovered:
                            cleaned_msg['content'] = recovered
                    # The tool_calls STAY: popping them erased the only record
                    # that the call was ever made, and left an assistant message
                    # that reads as if it had never called anything.  Every call
                    # gets a result -- the committed one where it landed, a
                    # synthetic one where it did not -- emitted in tool_calls
                    # order, so the window is complete and a second pass over
                    # this output is stable (idempotent).
                    result.append(cleaned_msg)
                    name_on_results = any('name' in tm for tm in tool_messages)
                    for tc in tool_calls:
                        tc_id = tc.get('id')
                        if not tc_id:
                            continue
                        if tc_id in tool_call_id_to_message:
                            result.append(tool_call_id_to_message[tc_id])
                            continue
                        synthesized = {
                            'role': 'tool',
                            'tool_call_id': tc_id,
                            'content': MISSING_TOOL_RESULT_CONTENT,
                        }
                        if name_on_results:
                            name = (tc.get('function') or {}).get('name') or tc.get('name')
                            if name:
                                synthesized['name'] = name
                        result.append(synthesized)
                    result.extend(deferred_notices)
                    logger.debug(f'[DEBUG_CONTEXT] Synthesizing {missing_count} missing tool result(s) for an incomplete tool sequence: {len(tool_call_id_to_call)} calls, {len(tool_call_id_to_message)} committed results, missing tool_call_ids={missing_ids}')
                    i = j
                else:
                    result.append(msg)
                    for tc in tool_calls:
                        tc_id = tc.get('id')
                        if tc_id and tc_id in tool_call_id_to_message:
                            result.append(tool_call_id_to_message[tc_id])
                    # The window is complete: every call has its result, and
                    # only now do the notices that interleaved it follow.
                    result.extend(deferred_notices)
                    i = j
            elif role == 'tool':
                found_matching_assistant = False
                tool_call_id = msg.get('tool_call_id')
                for j in range(len(result) - 1, -1, -1):
                    prev_msg = result[j]
                    prev_role = prev_msg.get('role')
                    if prev_role == 'assistant':
                        tool_calls = prev_msg.get('tool_calls', [])
                        tool_call_ids = {tc.get('id') for tc in tool_calls if tc.get('id')}
                        if tool_call_id in tool_call_ids:
                            found_matching_assistant = True
                        break
                    elif prev_role == 'user':
                        break
                if found_matching_assistant:
                    logger.warning(f'[DEBUG_CONTEXT] Removing duplicate tool message: {tool_call_id}')
                else:
                    logger.debug(f'[DEBUG_CONTEXT] Removing orphaned tool message: {tool_call_id}')
                i += 1
            else:
                result.append(msg)
                i += 1
        return result

    @staticmethod
    def _is_system_notice(msg: Dict[str, Any]) -> bool:
        """True for a system notice of either family (role ``user``, flagged).

        A notice says what happened to the turn (paused, stopped); it belongs
        to no tool call and is never evidence itself.  The flag is set
        explicitly at every injection site (``make_system_notice``,
        ``WebAgentBridge.inject_system_notice``) -- there is deliberately no
        content sniffing, so a user typing ``[System Notice: ...]`` is just a
        user message.
        """
        return msg.get('is_system_notification') is True

    @staticmethod
    def _recover_orphaned_payloads(tool_calls, missing_ids):
        """Recover terminal payloads carried only in the arguments of tool
        calls whose results never landed. Only Respond is recovered: its
        `content` argument is the user-visible answer and is otherwise
        unrecoverable once `tool_calls` is dropped."""
        import json
        missing = set(missing_ids)
        parts = []
        for tc in tool_calls:
            if tc.get('id') not in missing:
                continue
            fn = tc.get('function') or {}
            name = fn.get('name') or tc.get('name')
            if name != 'Respond':
                continue
            raw = fn.get('arguments')
            if isinstance(raw, str):
                try:
                    args = json.loads(raw)
                except (ValueError, TypeError):
                    continue
            elif isinstance(raw, dict):
                args = raw
            else:
                continue
            content = args.get('content') if isinstance(args, dict) else None
            if isinstance(content, str) and content.strip():
                parts.append(content)
        return '\n\n'.join(parts)

class SummaryBuilder(ContextBuilder):
    """
    Advanced strategy: keep recent messages + a summary of earlier conversation.
    
    Looks for summary system messages in user_history and assembles context as:
    - Main system prompt (first non-summary system message)
    - Most recent summary message (if any)
    - First N turns after summary (where N = pruning_keep_recent_turns from summary metadata)
      These are the turns that were kept from BEFORE the summarization event.
    - All newer turns that occurred after those kept turns
    
    When token limits require truncation and a summary exists, removes from the
    end (newest messages) first to preserve the originally-kept turns.
    """

    def __init__(self, default_keep_turns: int=5):
        """Initialize with default number of turns to keep when no summary exists."""
        self.default_keep_turns = default_keep_turns
        self.emergency_mode = False

    def build(self, user_history: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Build context from full history, respecting summaries.

        When a summary exists: includes all messages after the summary.
        When no summary exists: includes all messages.
        """
        log('DEBUG', 'core.context_builder', f'SummaryBuilder.build: {len(user_history)} history messages')
        if os.environ.get('DEBUG_CONTEXT'):
            logger.debug(f'[DEBUG_CONTEXT] SummaryBuilder.build called with {len(user_history)} history messages')
            if user_history:
                max_to_show = 10
                for i, msg in enumerate(user_history[:max_to_show]):
                    role = msg.get('role', 'unknown')
                    content_preview = str(msg.get('content', ''))[:100].replace('\n', ' ')
                    logger.debug(f'  [{i}] role={role}, content: {content_preview}')
                if len(user_history) > max_to_show:
                    logger.debug(f'  ... and {len(user_history) - max_to_show} more messages')
        # Enter: building context from history
        
        if not user_history:
            return []
        main_prompt, summary_idx, summary_msg = self._find_main_prompt_and_summary(user_history)
        log('DEBUG', 'session.summary_builder', f'SummaryBuilder.build: found summary_idx={summary_idx}, summary_msg exists={summary_msg is not None}')
        if os.environ.get('DEBUG_CONTEXT'):
            logger.debug(f'[DEBUG_CONTEXT] Found main_prompt at index: {(0 if main_prompt else -1)}')
            logger.debug(f"[DEBUG_CONTEXT] Found summary at index: {summary_idx}, content preview: {(summary_msg.get('content', '')[:100] if summary_msg else 'None')}")
            if summary_msg:
                logger.debug(f"[DEBUG_CONTEXT] Summary metadata: pruning_keep_recent_turns={summary_msg.get('pruning_keep_recent_turns')}, pruning_insertion_idx={summary_msg.get('pruning_insertion_idx')}")
        keep_turns = self.default_keep_turns
        if summary_msg is not None:
            keep_turns = summary_msg.get('pruning_keep_recent_turns', self.default_keep_turns)
        # Window selection: everything after the summary UNION the last keep_turns
        # turns of user_history. A summary must never silently drop the turns it
        # explicitly claims to keep, so keep_turns is authoritative, not advisory.
        start = summary_idx + 1 if summary_idx >= 0 else 0
        if keep_turns and keep_turns > 0:
            kept_turns = self._group_messages_into_turns(user_history)[-keep_turns:]
            kept_message_ids = {id(m) for turn in kept_turns for m in turn}
            selected = [i for i in range(len(user_history))
                        if i >= start or id(user_history[i]) in kept_message_ids]
        else:
            kept_turns = []
            selected = list(range(start, len(user_history)))
        post_summary = [user_history[i] for i in selected]
        log('DEBUG', 'session.summary_builder', f'SummaryBuilder.build: keep_turns={keep_turns}, kept {len(kept_turns)} turn(s), selected {len(post_summary)}/{len(user_history)} messages (summary_idx={summary_idx})')

        system_warnings = []
        non_system = []
        for msg in post_summary:
            if msg.get('role') == 'system':
                if main_prompt is not None and msg == main_prompt:
                    continue
                system_warnings.append(msg)
            else:
                non_system.append(msg)

        # Emergency mode: skip oldest 20% of non-system messages since last summary
        if self.emergency_mode and non_system:
            skip_count = max(1, int(len(non_system) * 0.2))
            log('INFO', 'core.context', f'[EMERGENCY] Skipping oldest {skip_count}/{len(non_system)} non-system messages in SummaryBuilder')
            non_system = non_system[skip_count:]
        
        if os.environ.get('DEBUG_CONTEXT'):
            logger.debug(f'[DEBUG_CONTEXT] Collected {len(system_warnings)} system warnings:')
            for i, warn in enumerate(system_warnings):
                content_preview = warn.get('content', '')[:100].replace('\n', ' ')
                logger.debug(f'  [{i}] {content_preview}')
        turns = self._group_messages_into_turns(non_system)
        log('DEBUG', 'session.summary_builder', f'SummaryBuilder.build: grouped {len(non_system)} non-system messages into {len(turns)} turns')
        # Compute turn starting indices within non_system list
        turn_offsets = []
        offset = 0
        for turn in turns:
            turn_offsets.append(offset)
            offset += len(turn)
        log('DEBUG', 'core.context', f"turns grouped: {len(turns)} turns from {len(non_system)} messages, first indices: {turn_offsets[:10]}")
        log('DEBUG', 'session.summary_builder', f'SummaryBuilder.build: after selection, keeping {len(turns)} turns')
        context = []
        if main_prompt:
            context.append(main_prompt)
        if summary_msg is not None:
            context.append(summary_msg)
        context.extend(system_warnings)
        for turn in turns:
            context.extend(turn)
        log('DEBUG', 'session.summary_builder', f'SummaryBuilder.build: assembled {len(context)} messages')
        if os.environ.get('DEBUG_CONTEXT'):
            logger.debug(f'[DEBUG_CONTEXT] Context before cleanup ({len(context)} messages):')
            for i, msg in enumerate(context):
                role = msg.get('role')
                content_preview = str(msg.get('content', ''))[:80].replace('\\n', ' ')
                logger.debug(f'  [{i}] role={role}: {content_preview}')
        context = self._cleanup_orphaned_tool_messages(context)
        # Indices for final context: find positions of key messages
        final_indices = {}
        for i, msg in enumerate(context):
            role = msg.get('role', 'unknown')
            if role not in final_indices:
                final_indices[role] = i
        log('INFO', 'core.context', f"final context: {len(context)} messages, indices={final_indices}, est_tokens=N/A")
        log('DEBUG', 'session.summary_builder', f'SummaryBuilder.build: final context length {len(context)} messages')
        # Phase 3 logging: LLM context built
        try:
            encoder = tiktoken.get_encoding('cl100k_base')
            total_tokens = sum((self._estimate_tokens(msg, encoder) for msg in context))
            log('DEBUG', 'core.context', 'LLM context built', {
                'num_messages': len(context),
                'estimated_tokens': total_tokens
            })
            if DUMP_MESSAGES_AVAILABLE:
                dump_messages(context, 'llm_context final')
        except Exception as e:
            log('DEBUG', 'core.context', f'Failed to compute token count: {e}')
        if os.environ.get('DEBUG_CONTEXT'):
            logger.debug(f'[DEBUG_CONTEXT] SummaryBuilder.build returning {len(context)} context messages')
            try:
                encoder = tiktoken.get_encoding('cl100k_base')
                total_tokens = sum((self._estimate_tokens(msg, encoder) for msg in context))
                logger.debug(f'[DEBUG_CONTEXT] Estimated token count for context: {total_tokens}')
            except Exception:
                pass
        for msg in context:
            if msg.get('role') == 'system':
                content = msg.get('content', '')
                if '[SYSTEM]' in content:
                    logger.info(f'[WARNING_IN_CONTEXT] {content[:100]}')
        # Emergency trace: log context summary before return
        log('DEBUG', 'core.emergency', f'====== EMERGENCY TRACE: context_builder.build() returning {len(context)} msgs ======')
        for i, msg in enumerate(context):
            role = msg.get('role', 'unknown')
            content = msg.get('content', '') or ''
            preview = content[:80].replace('\n', '\\n')
            log('DEBUG', 'core.emergency', f'  CTX[{i}] role={role}: {preview}')
        return context

    def _find_main_prompt_and_summary(self, user_history: List[Dict[str, Any]]) -> Tuple[Optional[Dict[str, Any]], int, Optional[Dict[str, Any]]]:
        """
        Find main system prompt and latest summary.
        
        Returns:
            (main_prompt, summary_index, summary_message)
            summary_index is -1 if no summary found
        """
        log('DEBUG', 'core.context_builder', f'_find_main_prompt_and_summary: scanning {len(user_history)} history messages')
        main_prompt = None
        summary_idx = -1
        summary_msg = None
        for msg in user_history:
            if msg.get('role') == 'system':
                content = msg.get('content', '')
                if 'Summary of previous conversation:' not in content:
                    main_prompt = msg
                    break
        summaries_found = []
        for i in range(len(user_history) - 1, -1, -1):
            msg = user_history[i]
            if msg.get('role') == 'system' and 'Summary of previous conversation:' in msg.get('content', ''):
                summaries_found.append((i, msg))
        if os.environ.get('DEBUG_CONTEXT'):
            logger.debug(f'[DEBUG_CONTEXT] Found {len(summaries_found)} summaries total')
            for idx, summ_msg in summaries_found:
                logger.debug(f"[DEBUG_CONTEXT] Summary at index {idx}: {summ_msg.get('content', '')[:100]}...")
        if summaries_found:
            summaries_found.sort(key=lambda x: x[0], reverse=True)
            summary_idx, summary_msg = summaries_found[0]
            log('DEBUG', 'core.context_builder', f'_find_main_prompt_and_summary: found summary at idx={summary_idx}')
            if os.environ.get('DEBUG_CONTEXT'):
                logger.debug(f"[DEBUG_CONTEXT] Using latest summary at index {summary_idx} with pruning_keep_recent_turns={summary_msg.get('pruning_keep_recent_turns')}")
                for key, value in summary_msg.items():
                    if key not in ['role', 'content']:
                        logger.debug(f'[DEBUG_CONTEXT]   {key}: {value}')
        else:
            summary_idx = -1
            summary_msg = None
            log('DEBUG', 'core.context_builder', '_find_main_prompt_and_summary: no summary found')
        return (main_prompt, summary_idx, summary_msg)

    def _group_messages_into_turns(self, messages: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
        """Group messages into conversation turns (user + assistant + tool responses).

        Delegates to the shared group_messages_into_turns utility which provides
        a single source of truth for turn-grouping logic. The shared version
        uses the more robust multi-tool-call approach (checking ANY message in
        the turn for assistant with tool_calls, not just the last message).

        """
        result = group_messages_into_turns(messages)
        return result

