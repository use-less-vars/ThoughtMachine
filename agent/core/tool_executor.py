"""
Tool execution and dispatch logic.

Extracted from agent.py to separate tool execution concerns.
"""
import contextvars
import json
import logging
import threading
from datetime import datetime, timezone
from typing import List, Dict, Any, Optional, Tuple
import tiktoken
from pydantic import ValidationError
from agent.logging import log
from agent.logging.lifecycle import log_tool_call_raw
try:
    from fast_json_repair import loads as repair_loads
except ImportError:  # pragma: no cover - optional dependency
    # Fast path unavailable (package not installed): fall back to the standard
    # parser so a missing optional dependency never breaks importing the tool
    # executor.  Malformed model JSON then simply fails like plain json.loads.
    def repair_loads(s):
        return json.loads(s)
from agent.control_ledger import current_scope, record, root_here
from agent.core.state import allowed_tools_for_rule, restriction_rule
from agent.core.turn_transaction import TurnTransaction
from agent.core.turn_demand import Disposition
from tools.cancellation import active_pause_event
from tools.respond import Respond
from tools.summarize_tool import SummarizeTool
from agent.core.tool_signal_classes import (
    BOUNDED_SYNC,
    ToolDeadlineExceeded,
    UnclassifiedToolError,
    bounded_sync_deadline_seconds,
    container_denial_refusal,
    is_registered_tool_class,
    signal_class_for,
)

# Module logger used for the fail-closed id-less entry observation below.
logger = logging.getLogger(__name__)

# D5b: a control-plane refusal is emitted as ONE structured, machine-readable
# record on its own logger, so a refusal can be counted/grepped without parsing
# the ``[CONTROL_PLANE_GATE]`` diagnostics or the prose the model reads.
TOOL_REFUSAL_LOGGER_NAME = 'thoughtmachine.control_plane.tool_refusal'
refusal_logger = logging.getLogger(TOOL_REFUSAL_LOGGER_NAME)

# D5b: the last line of a refusal tells the model what to do NEXT, keyed by the
# restriction that refused it. 'token' and 'timeout' are the two ceilings whose
# escape hatch is a WRITE (WorkingDocument, see WRITE_ESCAPE_TOOLS in
# agent/core/state.py) -- the model's remaining useful act is to dump its
# working memory and yield. A per-turn limit ('turn') or an operator pause ends
# the turn with the only tool that is left: Respond.
_REFUSAL_ADVICE = {
    'token': 'Save your working memory with WorkingDocument, then yield.',
    'timeout': 'Save what you have with WorkingDocument, then yield.',
    'turn': 'Finish your turn with Respond.',
    'pause': 'Finish your turn with Respond.',
}
#: Unknown/absent reason: the allow-list is already advertised above, so the
#: safe instruction is the one that always applies to a restricted turn.
_REFUSAL_ADVICE_DEFAULT = 'Finish your turn with Respond.'

#: C22: the reason stamped on a refusal the dispatch gate could not adjudicate at
#: all.  ``ToolExecutor.state`` is None in two real windows: between construction
#: and the first re-bind (``agent.py`` constructs the executor with
#: ``state=None`` and then assigns ``self.tool_executor.state = self.state``), and
#: forever after ``close()``.  In both, ``is_tool_allowed()`` cannot be consulted,
#: so the gate FAILS CLOSED: the call is refused, the refusal names the layer
#: that could not decide, and no tool body runs.
_NO_STATE_REFUSAL_REASON = (
    'dispatch gate has no AgentState bound (ToolExecutor.state is None)'
)

# Try to import event system for security prompts
try:
    from agent.events import create_event, global_event_bus, EventType
    _EVENT_SYSTEM_AVAILABLE = True
except ImportError:
    _EVENT_SYSTEM_AVAILABLE = False
    global_event_bus = None

# Try to import security module
from thoughtmachine.security import SessionPermissions

# Audit emitter for the permission-widening observation below.  A missing
# audit logger must never stop a tool call, but it is expected to be present.
try:
    from thoughtmachine.audit_logger import audit_event
except ImportError:  # pragma: no cover - defensive only

    def audit_event(event_type: str, details: str) -> None:  # type: ignore
        return None


# Worker-name context var (stdlib-only leaf module — no circular import):
# carries the name of the worker sub-agent whose query is executing on this
# thread, so tools can stamp ownership labels (e.g. ``thoughtmachine.worker``
# on containers they create).
try:
    from agent.core.worker_context import current_worker_name
except ImportError:

    def current_worker_name():  # type: ignore
        return None

# Import unified security gate (always available)
try:
    from security.security_gate import (
        get_workspace_capabilities,
        get_effective_permissions,
        check_required_categories,
        check_requires_resource,
        _DISK_FAIL_CLOSED_SESSION,
    )
    from thoughtmachine.workspace_capabilities import (
        WorkspaceCapabilities,
        resolve_workspace_id,
    )
    GATE_AVAILABLE = True
except ImportError:
    GATE_AVAILABLE = False
    get_workspace_capabilities = None
    get_effective_permissions = None
    check_required_categories = None
    check_requires_resource = None
    WorkspaceCapabilities = None
    resolve_workspace_id = None
    _DISK_FAIL_CLOSED_SESSION = None


def _grant_label(grain: str, value: Any) -> Any:
    """Render one observed permission value as its readable GRANT-LEVEL LABEL.

    The effective profile carries an ENTRY MAP per category
    (``{"read": "allow", "write": "deny"}``), which is not a level token and
    cannot be ranked or read by an operator.  ``entry_map_label`` (the
    resource-catalog vocabulary's own inverse of its legacy expansion table) is
    the ONE renderer: the map above reads ``read``, ``{"read": "allow",
    "write": "allow"}`` reads ``write``.  A value that is not a mapping is
    already its own label and is returned untouched.
    """
    if not isinstance(value, dict):
        return value
    try:
        from security.resource_catalog import entry_map_label
    except ImportError:
        return value
    return entry_map_label(grain, value)


def _permission_rank(grain: str, value: Any) -> Optional[float]:
    """Rank one permission value on its OWN grain's grant-level tier list.

    Ranks come from ``security.resource_catalog.tier_rank`` over
    ``GRANT_LEVEL_TIERS`` -- the per-grain order the gate compares with (there
    is no cross-grain scale any more: two tokens of DIFFERENT grains are not
    comparable, so a value that is not a tier of ``grain`` ranks ``None``).
    Booleans are ranked on the same numeric scale (``True`` = write level,
    ``False`` = ban) because the gate may hand back boolean values for
    non-container categories.

    Returns ``None`` for any value that cannot be placed on this grain's scale;
    callers must treat an unrankable pair as "not comparable" and never report
    it.
    """
    if isinstance(value, bool):
        return 3.0 if value else 0.0
    if value is None:
        return None
    if not isinstance(grain, str):
        return None
    try:
        from security.resource_catalog import tier_rank
    except Exception:  # noqa: BLE001 - leaf module; keep the caller alive
        return None
    rank = tier_rank(grain, value)
    return None if rank is None else float(rank)


def _ensure_gate_imported() -> bool:
    """Rebind gate functions after a circular-import interruption.

    The module-level import above can execute while ``security.security_gate``
    is still mid-initialisation (its first import triggered from inside a
    circular chain), which makes the ``from``-import fail and latches
    ``GATE_AVAILABLE`` to False even though the gate is perfectly importable
    once module import has settled.  This helper re-attempts the binding at
    first gate entry; if the gate genuinely cannot be imported, the caller
    denies (fail closed) -- the gate is never silently skipped.

    Bindings are written as module globals so gate calls below keep reading
    them at call time (late binding): a monkeypatched
    ``tool_executor_module.get_workspace_capabilities`` (e.g. test fixtures)
    is preserved instead of being clobbered by the rebind.
    """
    global GATE_AVAILABLE  # noqa: PLW0603
    global get_workspace_capabilities  # noqa: PLW0603
    global get_effective_permissions  # noqa: PLW0603
    global check_required_categories  # noqa: PLW0603
    global check_requires_resource  # noqa: PLW0603
    global WorkspaceCapabilities  # noqa: PLW0603
    global resolve_workspace_id  # noqa: PLW0603
    global _DISK_FAIL_CLOSED_SESSION  # noqa: PLW0603
    try:
        from security.security_gate import (
            get_workspace_capabilities as _new_get_workspace_capabilities,
            get_effective_permissions as _new_get_effective_permissions,
            check_required_categories as _new_check_required_categories,
            check_requires_resource as _new_check_requires_resource,
            _DISK_FAIL_CLOSED_SESSION as _new_DISK_FAIL_CLOSED_SESSION,
        )
        from thoughtmachine.workspace_capabilities import (
            WorkspaceCapabilities as _new_WorkspaceCapabilities,
            resolve_workspace_id as _new_resolve_workspace_id,
        )
        if get_workspace_capabilities is None:
            get_workspace_capabilities = _new_get_workspace_capabilities
        if get_effective_permissions is None:
            get_effective_permissions = _new_get_effective_permissions
        if check_required_categories is None:
            check_required_categories = _new_check_required_categories
        if check_requires_resource is None:
            check_requires_resource = _new_check_requires_resource
        if WorkspaceCapabilities is None:
            WorkspaceCapabilities = _new_WorkspaceCapabilities
        if resolve_workspace_id is None:
            resolve_workspace_id = _new_resolve_workspace_id
        if _DISK_FAIL_CLOSED_SESSION is None:
            _DISK_FAIL_CLOSED_SESSION = _new_DISK_FAIL_CLOSED_SESSION
        GATE_AVAILABLE = True
        return True
    except ImportError:
        return False


# Fallback session-permissions profile (re-exported from
# agent/config/defaults.py so existing importers keep seeing it here).
from agent.config.defaults import DEFAULT_SESSION_PERMISSIONS


#: Slice of the bounded-sync waiter's join, in seconds.  The join used to be ONE
#: call for the whole deadline, so a pause raised during a bounded-sync tool was
#: noticed only AFTER the call ended -- i.e. at the deadline.  The slice is the
#: pause slice the tree already uses for its own waits (``tools.sleep_tool``
#: SLICE_SECONDS; ``agent/core/agent.py`` slices 0.1 s), so a pause releases the
#: waiter within one slice instead of one deadline.
_BOUNDED_SYNC_JOIN_SLICE_SECONDS = 0.1


#: The one PAUSED tool-result shape.  A pause is resumable, so it must never be
#: announced in the stop vocabulary: the envelope says so explicitly
#: (``interrupted`` / ``paused`` / ``skipped``), and the remaining calls of the
#: batch are skipped rather than executed.
def _paused_tool_content(
    message: str = "Not run: the session was paused while an earlier tool was executing.",
) -> str:
    return json.dumps({
        "status": "interrupted",
        "interrupted": True,
        "reason": "paused",
        "skipped": True,
        "message": message,
    })


_NO_DISPOSITION = object()

#: The generic sentence: what a hard stop -- and a halt with no composed demand
#: at all -- has always said.  It is also the fallback for a value this table
#: does not know, because a halt path must never invent a cause.
_STOPPED_SENTENCE = 'Worker stopped before tool execution'

#: Disposition -> the sentence the model reads.  Identity, not ``==``: the
#: values are exact enum members, and a lookup that cannot raise is what a
#: halt path needs.
_HALT_SENTENCES = (
    (Disposition.RESUMABLE, _STOPPED_SENTENCE),
    (Disposition.TERMINAL_WITH_RECEIPT, 'Worker timed out before tool execution'),
    (Disposition.TERMINAL_WITH_REPORT, 'Worker ran out of budget before tool execution'),
    (Disposition.DESTROYED, 'Worker was killed before tool execution'),
)


def _halt_sentence(disposition):
    """The sentence one disposition earns, or the generic sentence + one warning."""
    if disposition is _NO_DISPOSITION:
        # Not supplied: the caller made no claim about WHY the turn ended.
        return _STOPPED_SENTENCE
    for known, sentence in _HALT_SENTENCES:
        if disposition is known:
            return sentence
    log('WARNING', 'core.tool_executor',
        f'Unrecognised halt disposition {disposition!r}: the synthetic tool '
        f'result keeps the generic stop sentence')
    return _STOPPED_SENTENCE


def _stopped_tool_content(*, disposition=_NO_DISPOSITION) -> str:
    """The terminal HALT shape -- one producer for every 'never ran' envelope.

    ``disposition`` is the composed halt demand's own disposition, so the
    sentence names the authority that actually ended the turn: a timeout must
    not be announced as a stop.  The keyword is keyword-only and defaults to
    "not supplied", which reproduces the historical stop bytes exactly -- the
    batch-skip caller is a hard stop and passes nothing.

    An explicit ``None``, or any value the table does not know, keeps the
    generic stop sentence and logs exactly one warning naming the value: this
    runs on a halt path, so it never raises and never guesses.
    """
    return json.dumps({
        "status": "stopped",
        "message": _halt_sentence(disposition),
    })


def _final_answer_tool_content() -> str:
    """The FINAL-ANSWER shape: an OBSERVATION, not an interruption.

    A batch ends when an executed Respond has produced the answer, so the
    remaining calls of that batch are padded with this envelope.  It carries
    NO ``interrupted`` key and no ``status == 'interrupted'``: both the pause
    wind-down here and the caller's own wind-down gate key on
    ``is_interrupted_tool_entry``, and a finished answer must never be routed
    into the resumable-pause path.
    """
    return json.dumps({
        "status": "skipped",
        "skipped": True,
        "reason": "final_answer",
        "message": "Not run: the final answer ended the batch.",
    })


def is_interrupted_tool_entry(entry: Any) -> bool:
    """Report whether an executed tool entry records an interrupted result.

    An interrupted tool result is a CONTROL signal, not an observation: it
    says the call did not complete because the turn was paused or cancelled.
    The dispatch loop must recognise it (via this predicate) so the turn can
    be concluded with Respond instead of feeding the envelope back to the
    model as if it were an ordinary tool observation.

    Two envelope dialects are accepted:

    * the sleep tool reports ``{"tool": "sleep", "ok": false,
      "interrupted": true, "reason": "paused" | "turn_cancelled"}`` -- a
      boolean flag and no ``status`` key at all;
    * container / DockerCodeRunner calls report ``{"status":
      "interrupted", "interrupted": true, "exit_code": null}``.

    Args:
        entry: An entry from ``execute_tool_calls``' returned list. Its
            ``result`` may be a JSON string (the normal case), an already
            parsed dict, or absent.

    Returns:
        True if the entry's result is an interrupted envelope, otherwise
        False. Malformed input (non-dict entry, missing/unparseable result,
        non-dict result) is simply not an interruption; this predicate never
        raises and never mutates its argument.
    """
    if not isinstance(entry, dict):
        return False
    result = entry.get("result")
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except (TypeError, ValueError):
            return False
    if not isinstance(result, dict):
        return False
    return result.get("interrupted") is True or result.get("status") == "interrupted"


class ToolExecutor:
    """Handles tool execution, JSON repair, and tool result processing."""

    def __init__(self, tool_classes, config, state, logger=None, security_available=False, agent=None, event_bus=None, is_worker_context=False):
        """
        Initialize tool executor.
        
        Args:
            tool_classes: List of tool classes available.
            config: AgentConfig instance.
            state: AgentState instance for tool allowance checking.
            logger: Optional logger instance.
            security_available: Whether security module is available.
            agent: Optional Agent instance for token update callbacks.
            is_worker_context: Whether this executor runs inside a worker (no interactive user).
        """
        self.tool_classes = tool_classes
        self.config = config
        self.state = state
        self.logger = logger
        self.security_available = security_available
        self.agent = agent
        self._event_bus = event_bus
        self._is_worker_context = is_worker_context
        self._session_workspace_id_cache = {}
        # Last observed effective permissions (worker context only), used to
        # detect and audit per-category widening between tool calls -- i.e. an
        # on-disk grant that took effect without respawning the worker.
        self._last_effective_permissions: Dict[str, Any] = {}

    def execute_tool_calls(self, tool_calls: List[Dict[str, Any]], add_to_conversation_func, update_token_func=None, agent_id: int = 0, session_id: str = "", workspace_id: str = "", turn_transaction: Optional[TurnTransaction]=None) -> Tuple[List[Dict[str, Any]], bool, Optional[Dict[str, Any]], Optional[str], Optional[int]]:
        """
        Execute multiple tool calls from an assistant message.
        
        Args:
            tool_calls: List of tool call dictionaries from LLM.
            add_to_conversation_func: Function to add messages to conversation.
            update_token_func: Deprecated, use agent._update_tokens_after_tool.
            agent_id: ID of the agent for security checks.
            turn_transaction: Optional TurnTransaction to buffer messages (if None, use add_to_conversation_func).
            
        Returns:
            Tuple of:
            - executed_tools: List of executed tool information
            - final_detected: Whether a terminal tool was executed (Respond, Final, etc.)
            - respond_result: Dict with 'response_type', 'content', 'status', 'confidence', 'meta' if Respond was executed, else None
            - summary_text: Summary text if SummarizeTool was called
            - summary_keep_recent_turns: Number of turns to keep for summarization
        """
        # Fail-closed entry observation: entering with neither a session id
        # nor a workspace id means the permission gate has NO on-disk
        # authority to read, so its effective profile is the deny-all
        # _DISK_FAIL_CLOSED_SESSION and any category-gated tool call is
        # DENIED.  Warn (do NOT raise / change behaviour) so the missing
        # identity is observable.
        if not session_id and not workspace_id:
            logger.warning(
                "execute_tool_calls entered with NO session identity "
                "(session_id=%r) and NO workspace identity (workspace_id=%r); "
                "permission checks are fail-closed and category-gated tool "
                "calls will be DENIED (deny-all _DISK_FAIL_CLOSED_SESSION).",
                session_id,
                workspace_id,
            )
        # Resolve update_token_func: if not provided, use agent._update_tokens_after_tool
        if update_token_func is None:
            if self.agent is not None:
                update_token_func = self.agent._update_tokens_after_tool
            else:
                update_token_func = lambda x: None
        executed_tools = []
        final_detected = False
        # At most ONE call per batch may ride a pause (see the gate below).
        pause_exempt_used = False
        respond_result = None
        summary_requested = False
        summary_text = None
        summary_keep_recent_turns = 0

        def add_tool_result(message):
            if turn_transaction is not None:
                turn_transaction.add_tool_result(message)
            else:
                add_to_conversation_func(message)
        for _tc_index, tool_call in enumerate(tool_calls):
            tool_name = tool_call['function']['name']
            # Cooperative cancellation: if a stop was requested between tool
            # calls, skip execution and record a clean result for every pending
            # call -- 'stopped' for a real stop, the paused envelope for a
            # pause, which is resumable and must not be announced as terminal.
            # The agent's turn_start stop_check
            # checkpoint then terminates the turn with a 'stopped' event.
            # stop_check is only consulted when callable (None by default,
            # so main-agent paths are unaffected).
            stop_check = getattr(self.config, "stop_check", None)
            stop_signal = stop_check() if callable(stop_check) else None
            # The ONE exemption from the stop gate: a pause must not refuse the
            # single tool the paused notice promises.  Matched by VALUE, never
            # truthiness -- a real stop (True) is never exempt -- and limited to
            # the intersection of what the pause rule advertises and what the
            # live gate allows, so either check alone still fails closed.  The
            # pause-rule membership is load-bearing: with restrictions_active
            # False, is_tool_allowed on its own says yes to EVERYTHING and a
            # pause would stop nothing.
            # C22: the exemption is an INTERSECTION, so a missing state cannot
            # satisfy it -- ``self.state is not None`` is checked BEFORE the
            # is_tool_allowed() call it would otherwise raise on, and a None state
            # yields pause_exempt False (fail closed: the batch stays skipped).
            pause_exempt = (
                stop_signal == 'PAUSED'
                and not pause_exempt_used
                and self.state is not None
                and tool_name in allowed_tools_for_rule(restriction_rule('pause'))
                and self.state.is_tool_allowed(tool_name)
            )
            if stop_signal and not pause_exempt:
                # Truthiness is not the answer.  The supplier returns the truthy
                # STRING 'PAUSED' for a pause (``should_stop`` in
                # ``agent/controller/__init__.py``, where the park gate compares
                # it by value) and True for a real stop, so testing truthiness
                # alone announced a resumable pause in terminal vocabulary.
                # Branch on WHICH signal it is, and reuse the one paused shape
                # instead of inventing a second envelope.  The SIGNAL is the
                # sole authority: a 'pause' left in restriction_reason by an
                # earlier pause must not soften a later real stop into
                # resumable vocabulary (most-restrictive-wins), and a falsy
                # signal must not skip a batch that used to run.
                if stop_signal == 'PAUSED':
                    skipped_content = _paused_tool_content(
                        "Not run: the session was paused before this tool could run."
                    )
                else:
                    skipped_content = _stopped_tool_content()
                for tc in tool_calls[_tc_index:]:
                    add_tool_result({
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "content": skipped_content,
                    })
                    executed_tools.append({
                        "name": tc["function"]["name"],
                        "arguments": {},
                        "result": skipped_content,
                        "tool_call_id": tc.get("id", ""),
                    })
                return (executed_tools, False, None, None, None)
            if pause_exempt:
                pause_exempt_used = True
            # Control-plane instrumentation (Gen 61 dispatch 13). Diagnostic only:
            # prints the identity of the state object that reached the gate so it
            # can be compared with the identity stamped at the mutation site.
            # getattr() is READ-ONLY here: it does not change the fail-open
            # semantics under test, it only reports them.
            logger.info(
                '[CONTROL_PLANE_GATE] event=gate-check tool=%s state_id=%s '
                'restrictions_active=%s restriction_reason=%s session_id=%s',
                tool_name, id(self.state),
                getattr(self.state, 'restrictions_active', None),
                getattr(self.state, 'restriction_reason', None), session_id,
            )
            # C22: a gate with no state cannot decide, and "cannot decide" is a
            # REFUSAL, never a pass.  The None check short-circuits first, so
            # is_tool_allowed() is never reached on a None state.
            if self.state is None or not self.state.is_tool_allowed(tool_name):
                if self.state is None:
                    tool_result = self._create_no_state_refusal_message(tool_name)
                else:
                    tool_result = self._create_tool_rejection_message(tool_name)
                add_tool_result({'role': 'tool', 'tool_call_id': tool_call['id'], 'content': tool_result})
                tool_tokens = self.agent.token_counter.estimate_tokens(tool_result) if self.agent is not None else self._estimate_tokens_fallback(tool_result)
                update_token_func(tool_tokens)
                # A state-level rejection is a refusal: record it structurally so the
                # caller does not have to sniff the prose (which carries no marker).
                executed_tools.append({'name': tool_name, 'arguments': {}, 'result': tool_result, 'success': False, 'tool_call_id': tool_call.get('id', '')})
                continue
            arguments_str = tool_call['function']['arguments']
            json_repair_needed = False
            try:
                arguments = json.loads(arguments_str)
            except json.JSONDecodeError:
                try:
                    arguments = repair_loads(arguments_str)
                    json_repair_needed = True
                    if self.logger:
                        log('INFO', 'core.tool_executor', f'JSON repaired for {tool_name}')
                except Exception as e:
                    tool_result = f'Invalid JSON in arguments: {e}. Raw: {arguments_str}'
                    if self.logger:
                        self.logger.log_error('JSON_DECODE_ERROR', f'Failed to parse JSON for {tool_name}: {e}')
                    add_tool_result({'role': 'tool', 'tool_call_id': tool_call['id'], 'content': tool_result})
                    executed_tools.append({'name': tool_name, 'arguments': {'error': 'Invalid JSON', 'raw': arguments_str}, 'result': tool_result, 'success': False, 'tool_call_id': tool_call.get('id', '')})
                    log_tool_call_raw(tool_name=tool_name, tool_call_id=tool_call['id'], arguments_raw=arguments_str, json_repair_needed=True, session_id=session_id)
                    continue
            log_tool_call_raw(tool_name=tool_name, tool_call_id=tool_call['id'], arguments_raw=arguments_str, json_repair_needed=json_repair_needed, session_id=session_id, parsed_arguments=arguments)
            if self.logger:
                self.logger.log_tool_call(tool_name, arguments, tool_call['id'])
            # Resolve by stable tool name first (tool_name()); fall back to the
            # class name so legacy/worker-internal callers keep working.
            tool_class = next(
                (
                    cls
                    for cls in self.tool_classes
                    if cls.tool_name() == tool_name or cls.__name__ == tool_name
                ),
                None,
            )
            if not tool_class:
                # The offered set IS the gate-allowed set, so a tool the
                # session's permissions withhold reaches this branch.  Do NOT
                # answer "Unknown tool: X" for a tool the registry knows
                # about -- that blames the wrong layer; re-adjudicate the
                # call and report what the gate actually says.
                error_msg = self._withheld_tool_result(
                    tool_name,
                    arguments,
                    agent_id,
                    session_id=session_id,
                    workspace_id=workspace_id,
                )
                tool_result = error_msg
                tool_execution_result = {'result': tool_result, 'tool_type': 'normal', 'success': False}
                tool_type = 'normal'
            else:
                tool_execution_result = self._execute_single_tool(tool_class, arguments, tool_name, agent_id, lambda: summary_requested, lambda: summary_text, lambda: summary_keep_recent_turns, session_id=session_id, workspace_id=workspace_id)
                tool_result = tool_execution_result['result']
                tool_type = tool_execution_result.get('tool_type', 'normal')
                if tool_type == 'respond':
                    final_detected = True
                    respond_result = {
                        'response_type': tool_execution_result.get('response_type'),
                        'content': tool_execution_result.get('content'),
                        'status': tool_execution_result.get('status'),
                        'confidence': tool_execution_result.get('confidence'),
                        'meta': tool_execution_result.get('meta'),
                    }
                elif tool_type == 'summary':
                    summary_requested = True
                    summary_text = tool_execution_result.get('summary_text')
                    summary_keep_recent_turns = tool_execution_result.get('summary_keep_recent_turns')
                    log('DEBUG', 'core.summary', f'SummarizeTool executed: summary length={len(summary_text)}, keep_recent_turns={summary_keep_recent_turns}')
            if self.logger:
                self.logger.log_tool_result(tool_name, tool_result, tool_call['id'])
            tool_result_msg = {'role': 'tool', 'tool_call_id': tool_call['id'], 'content': tool_result}
            if tool_type == 'respond':
                tool_result_msg['response_type'] = tool_execution_result.get('response_type')
            # An image attachment (ViewImageTool) rides the SAME ``images`` key a
            # pasted image uses on a user message, so token accounting,
            # retention, GC and provider conversion apply unchanged.  The key is
            # never invented: absent unless the tool actually attached an image.
            _attachment_ids = tool_execution_result.get('attachment_ids') or []
            if _attachment_ids:
                tool_result_msg['images'] = list(_attachment_ids)
            add_tool_result(tool_result_msg)
            tool_tokens = self.agent.token_counter.estimate_tokens(tool_result) if self.agent is not None else self._estimate_tokens_fallback(tool_result)
            update_token_func(tool_tokens)
            if self.logger:
                pass
            tool_entry = {'name': tool_name, 'arguments': arguments, 'result': tool_result, 'tool_call_id': tool_call.get('id', '')}
            # Forward the executor's structural verdict when it has one, so a
            # refusal stays distinguishable from a success without prose
            # sniffing upstream.  Success paths stay key-less (no invented
            # 'success': True), so an absent key keeps meaning "no verdict".
            if 'success' in tool_execution_result:
                tool_entry['success'] = tool_execution_result['success']
            # An image attachment (ViewImageTool) rides the SAME ``images`` key
            # the transcript tool message above carries, so the event stream
            # (worker panel) does not lose the ids.  Never invented: absent
            # unless the tool actually attached an image.
            if _attachment_ids:
                tool_entry['images'] = list(_attachment_ids)
            executed_tools.append(tool_entry)
            # Pause wind-down: an interrupted tool result is a CONTROL signal,
            # not an observation.  When the interruption was caused by a pause,
            # stop running this batch instead of feeding the envelope back to
            # the model as if it were an ordinary result -- the caller then
            # lets the model write its own summary.
            if (is_interrupted_tool_entry(tool_entry)
                    and getattr(self.state, 'restriction_reason', None) == 'pause'):
                remaining_content = _paused_tool_content()
                # One tool result per tool_call id is REQUIRED for pairing: the
                # provider rejects an assistant tool_calls message whose ids are
                # not all answered, so the skipped calls are padded (the same
                # idiom as the stop_check early exit above), never dropped.
                for tc in tool_calls[_tc_index + 1:]:
                    add_tool_result({
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "content": remaining_content,
                    })
                    executed_tools.append({
                        "name": tc["function"]["name"],
                        "arguments": {},
                        "result": remaining_content,
                        "tool_call_id": tc.get("id", ""),
                    })
                return (executed_tools, final_detected, respond_result, summary_text if summary_requested else None, summary_keep_recent_turns if summary_requested else None)
            # Final-answer wind-down: an executed Respond IS the terminal, so the
            # remaining calls of this batch must not run after the answer was
            # already produced.  They are PADDED, never dropped (one tool result
            # per tool_call id, the same idiom as the two early exits above): the
            # provider rejects an assistant tool_calls message whose ids are not
            # all answered, and the caller emits a tool_call_start for every call.
            # The accumulated values are carried out, not hardcoded: a SummarizeTool
            # earlier in the same batch must not lose its request here.
            if tool_type == 'respond' and tool_calls[_tc_index + 1:]:
                remaining_content = _final_answer_tool_content()
                for tc in tool_calls[_tc_index + 1:]:
                    add_tool_result({
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "content": remaining_content,
                    })
                    executed_tools.append({
                        "name": tc["function"]["name"],
                        "arguments": {},
                        "result": remaining_content,
                        "tool_call_id": tc.get("id", ""),
                    })
                return (executed_tools, final_detected, respond_result, summary_text if summary_requested else None, summary_keep_recent_turns if summary_requested else None)
        return (executed_tools, final_detected, respond_result, summary_text if summary_requested else None, summary_keep_recent_turns if summary_requested else None)

    def _gate_verdict_for_call(
        self,
        tool_class,
        tool_name: str,
        arguments: Dict[str, Any],
        agent_id: int,
        session_perms_obj,
        session_id: str = "",
        workspace_id: str = "",
    ) -> Tuple[Optional[Dict[str, Any]], Optional[str], Optional[str]]:
        """Adjudicate ONE tool call through the unified security gate.

        Returns ``(effective, ws_id, refusal)``: ``refusal`` is the gate's own
        refusal message (``None`` when the call is allowed), ``effective`` is
        the resolved effective permission set and ``ws_id`` the workspace id
        the gate resolved.  ``effective`` is ``None`` when the gate never
        adjudicated the call (gate unavailable) -- which is itself a
        fail-closed denial the caller must not read as an allow.

        This is the ONE gate path for a call: an OFFERED call
        (``_execute_single_tool``) and the refusal of a WITHHELD call
        (``_withheld_tool_result``) both come through here, so neither can
        disagree with the other about the layer or the wording.
        """

        # The live resolution, handed back to the caller: the caller's
        # worker-context injection has to tell whether a live
        # resolution happened (instead of relying on ``locals()``).  Bound
        # BEFORE the gate-unavailable early return below, which hands both
        # names back: an unbound local there is an UnboundLocalError, not a
        # fail-closed denial.
        effective: Optional[Dict[str, Any]] = None

        # SECURITY (F4): the workspace id is resolved INSIDE the gate branch
        # below (the precedence there is security-relevant), but the
        # pinned-tool injection at the session_id injection site needs a
        # binding that exists even when the gate branch does not run -- so
        # the seed (the explicitly passed workspace id) is hoisted here and
        # the cascade in the branch refines it in place.
        ws_id: Optional[str] = workspace_id or None

        # A circular import can interrupt the module-level gate import
        # above (security.security_gate caught mid-initialisation), leaving
        # GATE_AVAILABLE False even though the gate is importable now that
        # module import has settled.  Re-attempt the binding at first gate
        # entry -- and if the gate genuinely cannot be resolved, deny
        # (fail closed) rather than silently executing the tool ungated.
        if session_perms_obj is not None and not GATE_AVAILABLE:
            if not _ensure_gate_imported():
                return effective, ws_id, (
                    'Permission denied: security gate unavailable; '
                    'tool execution denied (fail-closed).'
                )

        if GATE_AVAILABLE and session_perms_obj is not None:
            # Resolve the workspace ID the gate is entitled to enforce.
            #
            # PRECEDENCE (security-relevant -- do not reorder):
            #   1. the explicitly passed `workspace_id`, i.e. the id the
            #      agent hands down from its LIVE session record on every
            #      tool call (agent.py:1952);
            #   2. the persisted session record, read through the store's
            #      purpose-built probe (`load_session_workspace_id`: one
            #      file-existence check / registry hit, no payload parse)
            #      or, when the store does not expose it, the legacy
            #      payload probe;
            #   3. `self.config.workspace_path` -- LAST, and only as a
            #      legacy fallback.
            #
            # `config.workspace_path` is a DEPRECATED, RESTART_REQUIRED
            # construction-time snapshot: a hot-swap replaces
            # `self.config` wholesale with an AgentConfig that carries no
            # workspace_path at all (agent.py:791-797), so resolving from
            # the snapshot FIRST silently loses the workspace the session
            # is actually pinned to and the gate then enforces the wrong
            # capability ceiling (or the fail-closed floor). The live
            # identities are authoritative; the snapshot is not.
            #
            # Widening or narrowing this set changes WHO can execute
            # category-gated tools: whichever id wins decides the
            # capability ceiling and the on-disk grant record the gate
            # reads, so a source that yields the wrong id both under- and
            # over-privileges.
            workspace_path = getattr(self.config, 'workspace_path', None)
            required_categories = tool_class.get_required_categories(arguments)
            if not ws_id and session_id:
                try:
                    _store = self._get_session_store()
                    _load_ws_id = getattr(_store, 'load_session_workspace_id', None)
                    if callable(_load_ws_id):
                        ws_id = _load_ws_id(session_id) or None
                except Exception:  # noqa: BLE001 - best-effort probe
                    pass
                if not ws_id:
                    ws_id = self._resolve_workspace_id_from_session(session_id)
            if not ws_id and workspace_path and resolve_workspace_id:
                ws_id = resolve_workspace_id(workspace_path)
            # Fail-closed: when a workspace_path is configured but NO
            # source above could resolve a workspace id, deny execution
            # instead of silently falling back to (potentially
            # permissive) default capabilities. The refusal NAMES why it
            # is refusing, so an unresolvable-workspace denial stays
            # distinguishable from a category denial. Only tools that
            # actually declare required capability categories are gated
            # -- tools with no required categories have nothing to be
            # permissive about and keep executing (e.g. introspection
            # probes in tests).
            if workspace_path and not ws_id and required_categories:
                return effective, ws_id, (
                    f"DENIED: could not resolve workspace_id for workspace_path={workspace_path}; "
                    "tool execution denied (fail-closed). No workspace id resolved from the "
                    "explicit workspace_id argument, the persisted session record, or the "
                    "configured workspace_path."
                )
            caps = get_workspace_capabilities(ws_id) if ws_id else WorkspaceCapabilities()
            # Disk-authoritative permissions mode: when BOTH a session id
            # and a workspace id are available, ask the gate to read the
            # session's on-disk permissions record (vault sidecar,
            # fail-closed on any store error) instead of trusting the
            # in-memory mirror.  Workers now carry the REAL parent
            # session/workspace ids (propagated at spawn through
            # WorkerContext), so their vault sidecar record exists and
            # disk-pure mode applies uniformly to main agents AND worker
            # sub-agents: grants/revocations made to the parent session
            # are re-read on every tool call, so stale in-memory mirrors
            # no longer outlive the vault.  The legacy 2-arg merge below
            # is kept only for genuinely id-less executors (direct
            # construction, legacy paths, empty session_id).
            if session_id and ws_id:
                effective = get_effective_permissions(
                    session_perms_obj,
                    caps,
                    session_id=session_id,
                    workspace_id=ws_id,
                )
            else:
                # Fail-closed: an id-less executor (no session_id and/or
                # no resolvable workspace_id) has no on-disk authority to
                # read, so it must NOT inherit the in-memory mirror
                # (self.config.session_permissions), which can be
                # over-broad relative to the workspace ceiling / stored
                # record.  Merge against the deny-all profile so the
                # result can only ever restrict, never grant.
                effective = get_effective_permissions(
                    _DISK_FAIL_CLOSED_SESSION, caps
                )

            # ── Bounded-sync contract: a container denial is a FAST refusal ──
            # The verdict is already in ``effective``, so a container-category
            # tool whose grant denies containers is refused HERE -- before the
            # category gate and before any container client is touched, so a
            # denied call costs no Docker round trip and cannot hang. The
            # wording is the container manager's own, so the refusal the agent
            # reads and the refusal the resource layer would raise agree.
            _container_refusal = container_denial_refusal(
                required_categories,
                effective,
                session_permissions=session_perms_obj,
                workspace_id=ws_id,
                session_id=session_id,
            )
            if _container_refusal is not None:
                return effective, ws_id, _container_refusal

            ok, error_msg = check_required_categories(
                required_categories,
                effective,
                tool_name=tool_name,
                tool_args=arguments,
                description=getattr(tool_class, 'describe_action', lambda a: '')(arguments),
                event_bus=self._event_bus or global_event_bus,
                agent_id=str(agent_id),
                session_id=session_id,
                is_worker_context=self._is_worker_context,
                # The workspace whose config.json records the host-execution
                # switch (``allow_host_resources``); the gate reads it from
                # its single owner with this id.
                workspace_id=ws_id or '',
            )

            # ── Widening observability (worker context only) ──────────
            # Compare this call's resolution against the one observed on a
            # previous call by this executor and audit every category that
            # became MORE permissive.  This is the visible signature of a
            # post-spawn GRANT: the resolution above is re-read from disk,
            # so a grant written between two tool calls shows up here as a
            # rank increase even though the worker was never respawned.
            # Observe the resolved dict: ``effective`` is the live session ∩
            # workspace-ceiling resolution the gate just authorised — a
            # worker declares no permissions of its own and inherits the
            # session grant — so what is compared is what this worker can
            # actually do.  The event reports a change in EFFECTIVE
            # authority.  Storing the baseline from the same point keeps
            # consecutive observations comparable.  Runs before the
            # ``if not ok`` early return so a denied call also refreshes
            # the baseline.
            if self._is_worker_context:
                self._record_permission_widening(effective, session_id)

            if not ok:
                return effective, ws_id, error_msg

            # Resource binding check: tools bound to a hidden resource
            # (requires_resource, e.g. git) may only run when the session
            # holds the resource's read grain.
            requires_resource = getattr(tool_class, 'requires_resource', None)
            if requires_resource:
                ok2, err2 = check_requires_resource(
                    requires_resource,
                    effective,
                    tool_name=tool_name,
                    description=getattr(tool_class, 'describe_action', lambda a: '')(arguments),
                )
                if not ok2:
                    return effective, ws_id, err2
        return effective, ws_id, None

    def _withheld_tool_result(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        agent_id: int,
        session_id: str = "",
        workspace_id: str = "",
    ) -> str:
        """Result text for a call whose tool is NOT in the offered set.

        The offered set IS the gate-allowed set, so a tool withheld by the
        session's permissions never appears in ``self.tool_classes`` and its
        call lands in the not-found branch.  Answering "Unknown tool: X" for
        a tool the registry KNOWS about blames the wrong layer and hides the
        real reason, so the call is re-adjudicated through the same gate path
        an offered call takes and the gate's own wording is returned.
        "Unknown tool: X" is kept ONLY for a name that matches no registered
        tool class at all.
        """
        try:
            import tools as _tools_module

            _registry = list(_tools_module.simplified_tool_classes() or ())
        except Exception:  # noqa: BLE001 - registry unreadable, fall back
            _registry = list(self.tool_classes or ())

        known_class = None
        for _cls in _registry:
            try:
                _cls_tool_name = _cls.tool_name()
            except Exception:  # noqa: BLE001 - a class without a readable name
                _cls_tool_name = ""
            if _cls_tool_name == tool_name or getattr(_cls, '__name__', '') == tool_name:
                known_class = _cls
                break

        if known_class is None:
            return f'Unknown tool: {tool_name}'

        session_perms_obj = self.config.session_permissions
        if session_perms_obj is None:
            session_perms_obj = SessionPermissions() if SessionPermissions else None

        try:
            effective, _ws_id, refusal = self._gate_verdict_for_call(
                known_class,
                tool_name,
                arguments,
                agent_id,
                session_perms_obj,
                session_id=session_id,
                workspace_id=workspace_id,
            )
        except Exception as exc:  # noqa: BLE001 - fail closed, never allow
            return (
                'Permission denied: the security gate could not adjudicate '
                f"'{tool_name}': {exc}"
            )

        if refusal is not None:
            return refusal
        if effective is None:
            return (
                'Permission denied: security gate unavailable; '
                'tool execution denied (fail-closed).'
            )
        return (
            f'Permission denied: {tool_name} is not offered in this session: '
            "withheld by the session's enabled_tools allowlist."
        )

    def _execute_single_tool(self, tool_class, arguments: Dict[str, Any], tool_name: str, agent_id: int, get_summary_requested, get_summary_text, get_summary_keep_recent_turns, session_id: str = "", workspace_id: str = "") -> Dict[str, Any]:
        """
        Execute a single tool instance.

        Returns:
            Dictionary with keys:
            - result: tool result string
            - tool_type: 'normal', 'respond', or 'summary'
            - response_type: if tool_type == 'respond'
            - content: if tool_type == 'respond'
            - status: if tool_type == 'respond'
            - confidence: if tool_type == 'respond'
            - meta: if tool_type == 'respond'
            - summary_text: if tool_type == 'summary'
            - summary_keep_recent_turns: if tool_type == 'summary'
            - success: False on every refusal / failure path.  Absent when the
              tool actually executed, so an absent key means "no verdict".
        """
        try:
            tool_args = arguments.copy()
            # Validate LLM's original arguments BEFORE injecting infrastructure fields.
            # This ensures that if validation fails, the error message shows the LLM's
            # own input (e.g., empty {}) rather than the injected fields like
            # {'workspace_path': '/home/...', 'token_limit': 10000} which makes it
            # look like a system bug.
            #
            # First, strip any keys that aren't valid model fields.
            # The JSON repair library (fast_json_repair) can create bogus fields like
            # "Number" when the LLM passes malformed JSON (e.g., line_numbers="229-245"
            # written without quotes as 229-245, which isn't valid JSON).
            # These ghost fields trigger "Extra inputs not permitted" errors from Pydantic.
            valid_field_names = set(tool_class.model_fields.keys())
            for extra_key in list(tool_args.keys()):
                if extra_key not in valid_field_names:
                    tool_args.pop(extra_key)

            # SECURITY (C68): the authenticated session is an AUTHORITY FACT,
            # never an argument.  A caller-supplied ``session_id`` is dropped
            # HERE -- before validation -- so it can never reach the args model
            # at all: a hallucinated or wrongly-typed value is ignored rather
            # than rejected, and it can never win.  The authoritative value is
            # injected below from this executor's own ``session_id``.
            tool_args.pop('session_id', None)

            # SECURITY (F4): a tool that is scoped to ONE workspace must never
            # receive that workspace from the caller either -- same reasoning,
            # same place: dropped HERE before validation, so a hallucinated or
            # disagreeing value is ignored rather than rejected, and it can
            # never win.  Declaration-gated: only tools that declare
            # ``pinned_workspace_id`` own the value, so a tool whose public
            # ``workspace_id`` field is a genuine argument (e.g. a credential
            # scope) keeps it.
            if getattr(tool_class, 'pinned_workspace_id', False):
                tool_args.pop('workspace_id', None)

            # SECURITY (C68): fail CLOSED when a tool whose actions reach a
            # session-scoped resource (worker spawn/park/journal) declares that
            # it needs an authenticated session and the executor has none.
            # ``''`` must never be injected: the worker layer degrades it to the
            # shared ``'<no-session>'`` scope, which lets a sessionless call
            # touch resources that belong to nobody.  Refusing is the only
            # alternative to inventing an owner, and the caller's own value was
            # just dropped, so there is nothing to fall back TO.
            if (
                getattr(tool_class, 'requires_authenticated_session', False)
                and not session_id
            ):
                _refused_tool = (
                    getattr(tool_class, 'name', '') or tool_class.__name__
                )
                return {
                    'result': (
                        "Refused: '%s' requires an AUTHENTICATED session and this "
                        "executor has none. The session is an authority fact, not "
                        "an argument -- a caller-supplied session_id is never "
                        "used. Nothing was executed." % _refused_tool
                    ),
                    'tool_type': 'normal',
                    'success': False,
                    'failure_reason': 'unauthenticated_session',
                }
            try:
                tool_class.model_validate(tool_args)
            except ValidationError as e:
                # Provide LLM-friendly error with valid field names
                try:
                    infra_fields = {"workspace_path", "worktree_root", "token_limit", "is_docker", "container_workspace_path", "tool", "agent_config", "session_permissions", "session_id", "is_worker_context"}
                    valid_fields = [f for f in valid_field_names if f not in infra_fields]
                    valid_fields_str = ', '.join(valid_fields)
                    return {'result': f'Invalid arguments: {e}\n\nValid fields: {valid_fields_str}', 'tool_type': 'normal', 'success': False, 'failure_reason': 'invalid_arguments'}
                except Exception:
                    return {'result': f'Invalid arguments: {e}', 'tool_type': 'normal', 'success': False, 'failure_reason': 'invalid_arguments'}
            # Now inject infrastructure fields (safe because validation passed)
            # workspace_path is ALWAYS taken from the executor config: it is an
            # infrastructure field, so a caller-supplied value must never win.
            tool_args['workspace_path'] = self.config.workspace_path
            # worktree_root is an infrastructure field too, but it is injected
            # ONLY when the config carries one: a None config must leave
            # tool_args byte-identical to the pre-worktree behaviour, so
            # existing tool instances keep seeing no key at all.
            if getattr(self.config, 'worktree_root', None):
                tool_args['worktree_root'] = self.config.worktree_root
            if self.config.tool_output_token_limit is not None:
                tool_args['token_limit'] = self.config.tool_output_token_limit
            # Check permission categories using the unified security gate
            session_perms_obj = self.config.session_permissions
            if session_perms_obj is None:
                session_perms_obj = SessionPermissions() if SessionPermissions else None

            # The verdict comes from ONE shared path
            # (``_gate_verdict_for_call``) so an offered call and the refusal
            # of a WITHHELD tool cannot disagree about the layer or the
            # wording.
            effective, ws_id, gate_refusal = self._gate_verdict_for_call(
                tool_class,
                tool_name,
                arguments,
                agent_id,
                session_perms_obj,
                session_id=session_id,
                workspace_id=workspace_id,
            )
            if gate_refusal is not None:
                return {'result': gate_refusal, 'tool_type': 'normal', 'success': False, 'failure_reason': 'permission_denied'}
            # Inject session permissions dict so the tool can apply
            # fine-grained security (e.g., DockerCodeRunner uses it
            # to decide container network/filesystem modes).
            if self._is_worker_context and effective is not None:
                # Worker context: hand the tool the SAME live resolution the
                # gate just authorised (on-disk session permissions capped by
                # the workspace ceiling), not the spawn-time
                # ``self.config.session_permissions`` snapshot.  A plain dict
                # copy is injected so no gate-private dict attributes leak
                # into tool code.
                tool_args['session_permissions'] = dict(effective)
            elif session_perms_obj is not None:
                tool_args['session_permissions'] = session_perms_obj.to_dict()
            else:
                tool_args['session_permissions'] = DEFAULT_SESSION_PERMISSIONS

            # Inject effective permissions for in-tool atomic re-checks
            if GATE_AVAILABLE and session_perms_obj is not None:
                tool_args['effective_permissions'] = effective
                tool_args['workspace_id'] = ws_id
            else:
                tool_args['effective_permissions'] = {}

            # Inject agent config for introspection tools
            if hasattr(self, 'config') and self.config is not None:
                tool_args['agent_config'] = {
                    'temperature': getattr(self.config, 'temperature', None),
                    'max_turns': getattr(self.config, 'max_turns', None),
                    'provider': getattr(self.config, 'provider_type', None),
                    'base_url': getattr(self.config, 'base_url', None),
                    'model': getattr(self.config, 'model', None),
                    'token_limit': getattr(self.config, 'token_limit', None),
                    'tool_output_token_limit': getattr(self.config, 'tool_output_token_limit', None),
                    'token_monitor_warning_threshold': getattr(self.config, 'token_monitor_warning_threshold', None),
                    'token_monitor_critical_threshold': getattr(self.config, 'token_monitor_critical_threshold', None),
                    'use_workspace_lifecycle_manager': getattr(self.config, 'use_workspace_lifecycle_manager', False),
                    'log_dir': getattr(self.config, 'log_dir', None),
                    'max_workers_per_session': getattr(self.config, 'max_workers_per_session', None),
                    'worker_timeout_seconds': getattr(self.config, 'worker_timeout_seconds', None),
                    'worker_max_retries': getattr(self.config, 'worker_max_retries', None),
                }

                # Credential handover: only tools that declare
                # ``inherits_parent_api_key`` (they build a child agent in the
                # same session trust domain) receive the live provider key.
                # Every handover is recorded as a CREDENTIAL_USE event; the
                # event carries the credential NAME only, never the value.
                if getattr(tool_class, 'inherits_parent_api_key', False):
                    tool_args['agent_config']['api_key'] = getattr(
                        self.config, 'api_key', None
                    )
                    if _EVENT_SYSTEM_AVAILABLE:
                        try:
                            event_bus = self._event_bus or global_event_bus
                            if event_bus is not None:
                                event_bus.publish(
                                    create_event(
                                        EventType.CREDENTIAL_USE,
                                        {
                                            'credential_name': 'parent_api_key',
                                            'tool_name': tool_name,
                                            'session_id': session_id,
                                        },
                                        source='tool_executor',
                                        session_id=session_id or None,
                                    )
                                )
                        except Exception as exc:
                            log('ERROR', 'core.credentials', "Credential audit event failed for tool '%s': %s", tool_name, exc)
            else:
                tool_args['agent_config'] = None

            # Inject session_id only for tools that support it (e.g. Worker)
            if 'session_id' in valid_field_names:
                tool_args['session_id'] = session_id

            # SECURITY (F4): the pinned workspace id is injected from THIS
            # executor's own resolution -- never from the caller, whose value
            # was dropped before validation.  This is the single pin site for
            # the workspace, mirroring the ``session_id`` injection above.
            if (
                getattr(tool_class, 'pinned_workspace_id', False)
                and 'workspace_id' in valid_field_names
            ):
                tool_args['workspace_id'] = ws_id

            # Inject the calling worker's name (if any) for tools that declare
            # the field (e.g. ContainerStartTool / DockerCodeRunner), so
            # containers they create carry the ``thoughtmachine.worker``
            # ownership label and worker teardown can reclaim them.
            if 'worker_name' in valid_field_names:
                _worker_name = current_worker_name()
                if _worker_name:
                    tool_args['worker_name'] = _worker_name

            # Inject the worker-context flag unconditionally: tools that
            # self-gate on the 'ask' grain (e.g. host_bash) must deny from a
            # worker context instead of reaching an interactive approval
            # prompt.  Worker executors pass is_worker_context=True; main-agent
            # executors default to False and keep the interactive ask flow.
            tool_args['is_worker_context'] = self._is_worker_context

            # Credential injection: resolve {{credential:...}} placeholders in tool args
            if tool_args:
                credential_names: List[str] = []
                try:
                    from agent.credentials import CredentialInjector
                    from agent.credentials.injector import _PLACEHOLDER_RE
                    # Get workspace_id from the session context already available
                    ws_id = None
                    if 'session_permissions' in tool_args and isinstance(tool_args['session_permissions'], dict):
                        ws_id = tool_args['session_permissions'].get('workspace_id')
                    if not ws_id and 'workspace_id' in tool_args:
                        ws_id = tool_args['workspace_id']
                    if ws_id:
                        # Collect the credential NAMES before injection: inject()
                        # replaces every placeholder with its secret value, so
                        # the names are unrecoverable afterwards.
                        for value in tool_args.values():
                            if isinstance(value, str):
                                match = _PLACEHOLDER_RE.fullmatch(value)
                                if match:
                                    credential_names.append(match.group(1))

                        # SECURITY (D1): a ``{{credential:<name>}}`` placeholder
                        # is a request to READ A SECRET, so it is gated by the
                        # ``credential`` grain at its ``use`` level -- the level
                        # ``RESOURCE_CATALOG`` / ``SessionPermissions`` already
                        # declare for exactly this purpose.
                        #
                        # The check keys off the placeholder just collected, NOT
                        # off ``required_categories``: the declaration-based gate
                        # upstream (``check_required_categories`` at the dispatch
                        # site) can only judge what a tool ASKS for, and every
                        # tool that declares nothing is permitted through it --
                        # which is how values reached tools that never asked.
                        # A call with no placeholder has nothing to gate.
                        if credential_names:
                            if (
                                GATE_AVAILABLE
                                and check_required_categories is not None
                                and isinstance(effective, dict)
                            ):
                                ok_cred, err_cred = check_required_categories(
                                    ['credential:use'],
                                    effective,
                                    tool_name=tool_name,
                                    tool_args=arguments,
                                    description=getattr(tool_class, 'describe_action', lambda a: '')(arguments),
                                    event_bus=self._event_bus or global_event_bus,
                                    session_id=session_id,
                                    is_worker_context=self._is_worker_context,
                                    workspace_id=ws_id or '',
                                )
                            else:
                                # Fail closed: a placeholder with no gate able to
                                # judge it is a DENIAL, not an allow.  An
                                # unavailable gate or an unresolved (None)
                                # permission profile must never hand out a
                                # secret, so no ``.get()`` on a possibly-None
                                # profile happens here.
                                ok_cred = False
                                err_cred = (
                                    "Permission denied: Tool requires credential:use, "
                                    "but the security gate is unavailable, so credential "
                                    "injection is refused."
                                )
                            if not ok_cred:
                                return {
                                    'result': err_cred,
                                    'failure_reason': 'credential_denied',
                                    'tool_type': 'normal',
                                    'success': False,
                                }

                            # Only a call that actually carries a placeholder
                            # needs the injector: `inject()` resolves exactly the
                            # values collected above, so a placeholder-free call
                            # would be a deep-copy no-op.  Keeping the two
                            # together means the injector is never constructed on
                            # a refusal path either.
                            injector = CredentialInjector(ws_id)
                            tool_args = injector.inject(tool_args)
                except Exception as exc:
                    log('ERROR', 'core.credentials', "Credential injection failed for tool '%s': %s", tool_name, exc)
                    return {'result': f"Credential injection failed: {exc}", 'tool_type': 'normal', 'success': False, 'failure_reason': 'credential_injection_failed'}

                # Audit trail: one CREDENTIAL_USE event per injected credential
                # name.  Names only -- values are never placed on the bus.
                if _EVENT_SYSTEM_AVAILABLE:
                    for credential_name in dict.fromkeys(credential_names):
                        try:
                            event_bus = self._event_bus or global_event_bus
                            if event_bus is None:
                                continue
                            event_bus.publish(
                                create_event(
                                    EventType.CREDENTIAL_USE,
                                    {
                                        'credential_name': credential_name,
                                        'tool_name': tool_name,
                                        'session_id': session_id,
                                    },
                                    source='tool_executor',
                                    session_id=session_id or None,
                                )
                            )
                        except Exception as exc:
                            log('ERROR', 'core.credentials', "Credential audit event failed for tool '%s': %s", tool_name, exc)

            try:
                tool_instance = tool_class(**tool_args)
            except ValidationError:
                # Safety net: if an injected infra field isn't accepted by this
                # tool (e.g. a field was added unconditionally instead of gated),
                # strip any key not in the model and retry once.
                valid = set(tool_class.model_fields.keys())
                for key in list(tool_args.keys()):
                    if key not in valid:
                        tool_args.pop(key)
                tool_instance = tool_class(**tool_args)
            if self.logger:
                if hasattr(self.logger, 'py_logger'):
                    tool_instance._set_logger(self.logger.py_logger)
                    if hasattr(tool_instance, '_set_agent_logger'):
                        tool_instance._set_agent_logger(self.logger)
                elif hasattr(self.logger, 'log_tool_debug'):
                    tool_instance._set_logger(self.logger)
                    if hasattr(self.logger, 'log_tool_debug') and hasattr(tool_instance, '_set_agent_logger'):
                        tool_instance._set_agent_logger(self.logger)
            log('DEBUG', 'core.pause', f'TOOL EXECUTE START [{tool_name}]')
            tool_result = self._run_under_signal_class(tool_instance, tool_class, tool_name)
            log('DEBUG', 'core.pause', f'TOOL EXECUTE END [{tool_name}]')
            # Apply framework-level output truncation unless tool opts out
            if not tool_instance.skip_output_truncation:
                tool_result = tool_instance._truncate_output(tool_result)
            if isinstance(tool_instance, Respond):
                return {
                    'result': tool_result,
                    'tool_type': 'respond',
                    'response_type': tool_instance.response_type,
                    'content': tool_result,
                    'status': tool_instance.status,
                    'confidence': tool_instance.confidence,
                    'meta': tool_instance.meta,
                }
            elif isinstance(tool_instance, SummarizeTool):
                return {'result': tool_result, 'tool_type': 'summary', 'summary_text': tool_instance.summary, 'summary_keep_recent_turns': tool_instance.keep_recent_turns}
            else:
                _single_result = {'result': tool_result, 'tool_type': 'normal'}
                # An image-attachment tool (ViewImageTool) mints one id per call
                # and parks it on the instance.  Carry it out on the existing
                # result dict so the batch loop can put it on the transcript
                # tool message.  The success path stays key-less otherwise (no
                # invented 'success' key).
                if getattr(tool_instance, 'returns_image_attachment', False):
                    _attachment_ids = [
                        _id
                        for _id in (getattr(tool_instance, '_image_attachment_ids', None) or [])
                        if isinstance(_id, str) and _id
                    ]
                    if _attachment_ids:
                        _single_result['attachment_ids'] = _attachment_ids
                return _single_result
        except ToolDeadlineExceeded as e:
            # Contract 12: the call was ABANDONED at its bounded-sync deadline
            # (it was NOT interrupted -- see _run_under_signal_class).
            return {
                'result': f'Tool call abandoned: {e}',
                'tool_type': 'normal',
                'success': False,
                'failure_reason': e.failure_reason,
            }
        except UnclassifiedToolError as e:
            return {
                'result': f'Error executing tool: {e}',
                'tool_type': 'normal',
                'success': False,
                'failure_reason': e.failure_reason,
            }
        except ValidationError as e:
            return {
                'result': f'Invalid arguments: {e}',
                'tool_type': 'normal',
                'success': False,
                'failure_reason': 'invalid_arguments',
            }
        except Exception as e:
            return {
                'result': f'Error executing tool: {e}',
                'tool_type': 'normal',
                'success': False,
                'failure_reason': 'tool_error',
            }

    def _run_under_signal_class(self, tool_instance, tool_class, tool_name: str) -> Any:
        """Run ONE tool call under its declared signal class (Contract 12).

        ``bounded_sync`` tools run under a wall-clock deadline: the call is
        dispatched on a daemon worker thread (inside a copy of the caller's
        contextvars, so the tool still sees the ambient session/ledger state)
        and joined for at most ``bounded_sync_deadline_seconds()``. On expiry
        :class:`ToolDeadlineExceeded` is raised and the caller turns it into a
        ``failure_reason='tool_timeout'`` result. The call is ABANDONED, not
        interrupted -- Python cannot kill a thread -- which is why the deadline
        is a waiter-side bound and why container state may still be pending.

        ``cooperative_long`` and ``async_job`` tools run INLINE, exactly as
        before: they own their own cancellation (stop token, wait cursor, job
        handle) and must never be abandoned by the executor.

        PAUSE: the wait for the bounded-sync thread is SLICED, and every slice
        first reads the turn's bound pause event (``tools.cancellation.
        active_pause_event``) -- the interrupt check precedes the deadline
        check, so a pause is reported as a pause and never as a timeout.  A
        paused call returns the SAME interrupted envelope the between-calls gate
        returns (``_paused_tool_content``) and hands it to the batch wind-down,
        instead of burning the rest of the deadline.  The WAITER is released;
        the daemon thread is NOT killed (Python cannot kill a thread), so this
        is an abandon, not a preempt, and any work the call started may still be
        pending.  The stop event is deliberately NOT observed here: a pause is
        resumable, and the paused envelope must never be used to announce a
        terminal stop, so a stop keeps this path's existing outcome.

        Raises:
            UnclassifiedToolError: the tool declares no signal class.
            ToolDeadlineExceeded: a bounded-sync call outlived its deadline.
        """
        try:
            signal_class = signal_class_for(tool_class)
        except UnclassifiedToolError:
            if is_registered_tool_class(tool_class):
                raise
            # An UNREGISTERED class is a test double, not a shipped tool: run
            # it inline, byte-for-byte as before this contract.  Every shipped
            # tool is registered, and the parity test
            # (tests/test_bounded_sync_contract.py) refuses to ship one that
            # declares no signal class.
            return tool_instance.execute()
        if signal_class != BOUNDED_SYNC:
            return tool_instance.execute()

        deadline = bounded_sync_deadline_seconds()
        box: Dict[str, Any] = {}

        def _run() -> None:
            try:
                box['result'] = tool_instance.execute()
            except BaseException as exc:  # re-raised on the caller's thread
                box['error'] = exc

        context = contextvars.copy_context()
        thread = threading.Thread(
            target=context.run,
            args=(_run,),
            name=f'tool-{tool_name}',
            daemon=True,
        )
        thread.start()
        # The turn's pause primitive, bound to the thread RUNNING the turn (this
        # one) by the controller.  ``None`` when nothing is bound (direct/test
        # use): the sliced join then behaves exactly as the single join did.
        pause_event = active_pause_event()
        remaining = deadline
        while True:
            # ORDER IS LOAD-BEARING (audit D16, the same rule as
            # tools/workspace/worker_thread.py:3386-3390): the interrupt check
            # PRECEDES the deadline check, so a pause is reported as PAUSED and
            # never mislabelled as a timeout.
            if pause_event is not None and pause_event.is_set():
                # The WAITER is released; the daemon thread is NOT killed
                # (Python cannot kill a thread) and keeps running, so the
                # envelope names the abandon rather than claiming a preempt.
                return _paused_tool_content(
                    "Not run: the session was paused while this tool was "
                    "executing. The call was abandoned, not interrupted, so any "
                    "work it started may still be pending."
                )
            if remaining <= 0:
                break
            step = min(_BOUNDED_SYNC_JOIN_SLICE_SECONDS, remaining)
            thread.join(step)
            if not thread.is_alive():
                break
            remaining -= step
        if thread.is_alive():
            raise ToolDeadlineExceeded(tool_name, deadline)
        if 'error' in box:
            raise box['error']
        return box['result']

    def _record_permission_widening(self, effective: Any, session_id: str) -> None:
        """Audit per-category permission WIDENING between tool calls (worker).

        A worker's effective permissions are resolved from the session's live
        on-disk record on every tool call, so a grant written after the worker
        was spawned now takes effect immediately (no respawn).  That is the
        intended behaviour, but a silent widening is exactly the kind of event
        an operator must be able to see afterwards, so every category whose
        rank increased since this executor's previous observation is emitted as
        a ``worker_permission_widened`` audit record.

        Rules:
          * only categories present in BOTH observations are compared (a
            category seen for the first time is a baseline, not a widening);
          * a pair is skipped when either side cannot be ranked;
          * an equal or lower rank is never reported (narrowing is already
            recorded by the store that performed it).

        ``actor`` is reported as ``"unknown"``: this executor only observes the
        widening post-hoc and has no identity for whoever wrote the grant.  The
        authority that knows the actor is the permission-store write path, which
        is out of scope here; the record therefore carries the observation
        context (``worker_id`` from the worker-name context var, ``session_id``
        from the tool call) instead of guessing an actor.

        Never raises: audit failures must not affect tool execution.
        """
        try:
            previous = self._last_effective_permissions or {}
            current = dict(effective or {})
            for category, new_value in current.items():
                if category not in previous:
                    continue
                # Both sides are rendered as their readable GRANT-LEVEL LABEL
                # first: the profile stores an ENTRY MAP per category, and the
                # rank comparison -- like the audit payload -- speaks levels.
                old_value = _grant_label(category, previous[category])
                new_value = _grant_label(category, new_value)
                old_rank = _permission_rank(category, old_value)
                new_rank = _permission_rank(category, new_value)
                if old_rank is None or new_rank is None:
                    continue
                if new_rank <= old_rank:
                    continue
                audit_event(
                    "worker_permission_widened",
                    json.dumps(
                        {
                            "worker_id": current_worker_name(),
                            "session_id": session_id,
                            "category": category,
                            "old_value": old_value,
                            "new_value": new_value,
                            "actor": "unknown",
                        },
                        sort_keys=True,
                        default=str,
                    ),
                )
            if current:
                self._last_effective_permissions = current
        except Exception:  # noqa: BLE001 - observability only, never blocking
            pass

    def _get_session_store(self):
        """Lazily create and cache the session store used for workspace-id probes.

        Cached so the workspace gate above and the legacy resolver below share
        ONE instance instead of allocating a throwaway store per gated tool
        call.  A probe that cannot get a store simply falls through to the next
        resolution source, so construction failures return None rather than
        raising.

        The import stays local to this method on purpose: tests (and the gate
        probe) monkeypatch ``session.store.FileSystemSessionStore``, so the
        lookup has to happen at call time, not at executor construction.
        """
        store = getattr(self, '_session_store', None)
        if store is not None:
            return store
        try:
            from session.store import FileSystemSessionStore
        except Exception:  # noqa: BLE001 - optional dependency / partial import
            return None
        try:
            store = FileSystemSessionStore()
        except Exception:  # noqa: BLE001 - best-effort probe
            return None
        self._session_store = store
        return store

    def _resolve_workspace_id_from_session(self, session_id: str) -> Optional[str]:
        """Best-effort resolve a session's workspace_id from its persisted
        session record (top-level 'workspace_id' field).  Never raises and
        never fails closed: any lookup error simply yields None, letting the
        caller fall back to legacy mirror behaviour."""
        if not session_id:
            return None
        cached = self._session_workspace_id_cache.get(session_id)
        if cached:
            return cached
        try:
            store = self._get_session_store()
            if store is None:
                return None
            path = store._find_session_path(session_id)
            if path is None:
                return None
            raw = json.loads(path.read_text(encoding='utf-8'))
            ws_id = raw.get('workspace_id') if isinstance(raw, dict) else None
            if ws_id:
                self._session_workspace_id_cache[session_id] = ws_id
                return ws_id
        except Exception:
            pass
        return None

    def close(self):
        """Close and release any resources held by this executor."""
        self.tool_classes = []
        self.agent = None
        self.state = None

    @staticmethod
    def _estimate_tokens_fallback(text: str) -> int:
        """Fallback token estimation using tiktoken when agent is unavailable."""
        try:
            encoder = tiktoken.get_encoding('cl100k_base')
            return len(encoder.encode(str(text)))
        except Exception:
            return len(str(text)) // 4

    def _create_tool_rejection_message(self, tool_name: str) -> str:
        """Create the refusal the model reads for one disallowed tool call.

        Three lines, in this order (D5b):

        * what was refused and WHY -- ``Tool 'X' not allowed. Reason: token.``;
        * the allow-list the gate actually enforces, rendered from
          ``get_allowed_tools()`` so the advertisement can never contradict
          the gate that just refused the call;
        * what to do NEXT, keyed by the reason (see ``_REFUSAL_ADVICE``).

        The previous wording (``Available tools: ...``) was prose inside one
        line: a model reading it could retry the same blocked call without ever
        learning the one action it still had.
        """
        allowed_tools = list(self.state.get_allowed_tools() or [])
        restriction_reason = getattr(self.state, 'restriction_reason', None)
        self._record_tool_refusal(tool_name, restriction_reason, allowed_tools)
        if restriction_reason:
            headline = f"Tool '{tool_name}' not allowed. Reason: {restriction_reason}."
        else:
            headline = f"Tool '{tool_name}' not allowed."
        allowed_line = 'Allowed: %s.' % (
            ', '.join(allowed_tools) if allowed_tools else 'none'
        )
        advice = _REFUSAL_ADVICE.get(restriction_reason, _REFUSAL_ADVICE_DEFAULT)
        return '\n'.join((headline, allowed_line, advice))

    def _create_no_state_refusal_message(self, tool_name: str) -> str:
        """Create the refusal for a call the dispatch gate could not adjudicate.

        C22: ``self.state`` is None, so ``is_tool_allowed()`` cannot be
        consulted at all and the gate fails CLOSED.  Same three-line shape as
        ``_create_tool_rejection_message`` -- what was refused and why, the
        allow-list the gate enforces, and what to do next -- except the reason
        names the layer that could not decide instead of a restriction the
        state would have had to supply, and the allow-list is ``none`` because
        nothing could be established as allowed.
        """
        self._record_tool_refusal(tool_name, _NO_STATE_REFUSAL_REASON, [])
        headline = (
            f"Tool '{tool_name}' not allowed. "
            f"Reason: {_NO_STATE_REFUSAL_REASON}."
        )
        allowed_line = 'Allowed: none.'
        return '\n'.join((headline, allowed_line, _REFUSAL_ADVICE_DEFAULT))

    def _record_tool_refusal(
        self, tool_name: str, reason: Optional[str], allowed_tools: List[str]
    ) -> None:
        """Emit ONE structured record for a refusal (D5b).

        Shape (one JSON object in the message, on its own logger
        ``TOOL_REFUSAL_LOGGER_NAME``): ``tool``, ``reason``, ``allowed_set``
        (sorted, so two refusals under the same gate compare equal),
        ``requested_at`` (ISO-8601, UTC) and ``turn_id``.

        ``turn_id`` is the COMPOSITE ``"<query_id>:<turn_index>"``: the query
        id from the ambient control-ledger scope (opened by whoever owns the
        query) joined to ``state.current_turn``.  Both halves are real, so the
        pair names one turn of one query.  The counter ALONE is still not an
        id -- it restarts at 0 for every query, so two turns of two workers
        would compare equal while looking correlated -- and when no query id is
        in scope ``turn_id`` is ``None``: the absence is recorded, never guessed
        from the bare counter.  The same holds when the query id is in scope but
        the state has no ``current_turn``: half an id is not an id, so
        ``turn_id`` is ``None`` rather than the misleading ``"<query_id>:None"``.

        The same refusal also leaves ONE control-ledger receipt
        (``kind="tool.refused"``, see ``agent/control_ledger.py``).  The two
        paths are independent on purpose: the log line is emitted first and
        under its own guard, so a workspace-less (or unwritable) ledger still
        yields the log line, and a broken log record still yields the receipt.

        Never raises: a broken log record must not turn a refusal into a crash.
        """
        ambient = current_scope()
        query_id = ambient.get('query_id')
        turn_index = getattr(self.state, 'current_turn', None)
        turn_id = (
            f"{query_id}:{turn_index}"
            if (query_id and turn_index is not None)
            else None
        )
        try:
            record_payload = {
                'tool': tool_name,
                'reason': reason,
                'allowed_set': sorted(allowed_tools),
                'requested_at': datetime.now(timezone.utc).isoformat(),
                'turn_id': turn_id,
            }
            refusal_logger.warning('%s', json.dumps(record_payload, sort_keys=True))
        except Exception:  # pragma: no cover - defensive only
            pass
        # Never raises (see agent/control_ledger.py): no local try/except.
        record(
            'tool.refused',
            actor='agent:tool_gate',
            target=tool_name,
            reason=reason,
            root=root_here(),
            outcome='refused',
            session_id=ambient.get('session_id'),
            workspace_id=ambient.get('workspace_id'),
            extra={
                'allowed_set': sorted(allowed_tools),
                'turn_id': turn_id,
                'query_id': query_id,
                'turn_index': turn_index,
            },
        )