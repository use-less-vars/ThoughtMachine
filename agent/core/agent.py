"""
Refactored Agent class - facade coordinating modular components.

This is the main Agent class that delegates to specialized modules:
- TokenCounter for token management
- LLMClient for LLM communication  
- ConversationManager for history management
- ToolExecutor for tool execution
- DebugContext for debugging

The original Agent class (1972 lines) is reduced to a coordinator.
"""
from __future__ import annotations
import asyncio
import hashlib
import json
import os
import queue
import sys
import time
import threading
import traceback
import uuid
from datetime import datetime
from typing import Optional, List, Dict, Any, Mapping, TYPE_CHECKING, Generator
from agent.control_ledger import current_scope, record, root_here
from agent.logging import log
from agent.logging_helpers import dump_messages
from pydantic import ValidationError
from llm_providers.exceptions import ProviderError, RateLimitExceeded
from tools.utils import model_to_openai_tool
from tools.summarize_tool import SummarizeTool
from tools.cancellation import _active_pause_event
from agent.core.message import (
    PAUSE_NOTICE_TEXT,
    Message,
    is_system_notice_text,
    make_system_notice,
)
from session.context_builder import ContextBuilder
from agent.core.state import AgentState, ExecutionState, SessionState, TimeState
from agent import events as ev
from agent.events import global_event_bus
from .token_counter import TokenCounter
from .llm_client import LLMClient, LLMError, compose_addendum_into_messages
from .stream_events import Done, Interrupted, ReasoningDelta, TextDelta, ToolCallComplete, UsageUpdate
from .conversation_manager import ConversationManager
from .tool_executor import ToolExecutor, _stopped_tool_content, is_interrupted_tool_entry
from .turn_transaction import TurnTransaction
from .turn_demand import Demand, Disposition, compose_demand
from .debug_context import DebugContext
from .message_utils import group_messages_into_turns, group_messages_into_turns_with_indices
from .context_overflow import is_context_length_error, prune_oldest
if TYPE_CHECKING:
    from agent.config import AgentConfig
    from session.models import Session

from .debug_context import PAUSE_DEBUG, pause_debug
from agent.config.defaults import DEFAULT_RESPONSE_TOKENS, TERMINAL_STATUSES
from agent.config.audit import log_config_audit
from agent.config.models import normalize_base_url


def _config_diff(old_config, new_config) -> List[str]:
    """Return a list of ``'field: old -> new'`` strings for changed config fields.

    Mirrors ``Agent._configs_are_identical`` semantics: excludes sensitive
    (``api_key``) and non-comparable (``stop_check``) fields, and treats
    ``None``/``''`` as equivalent for string fields so trivial normalisation
    mismatches are not reported as changes.
    """
    excluded_fields = {'api_key', 'stop_check'}
    diff = []
    for field_name in type(old_config).model_fields:
        if field_name in excluded_fields:
            continue
        old_val = getattr(old_config, field_name)
        new_val = getattr(new_config, field_name)
        if isinstance(old_val, str) and old_val == '':
            old_val = None
        if isinstance(new_val, str) and new_val == '':
            new_val = None
        if old_val != new_val:
            diff.append(f'{field_name}: {repr(old_val)[:80]} -> {repr(new_val)[:80]}')
    return diff


def config_requires_respawn(old_config, new_config) -> bool:
    """True when *new_config* cannot be hot-swapped onto *old_config*.

    The single authority for the config tier (W9): ``Agent._can_hot_swap``
    delegates here, so a caller that holds two config objects but no ``Agent``
    instance -- the worker runtime, which has to answer a ``config_ack`` with a
    tier -- reaches exactly the verdict this process will act on.

    The field list is NOT spelled out here (it used to be, and drifted): it is
    ``agent.config.models.RESPAWN_BLOCKING_FIELDS``, the one declaration of
    that fact, compared by ``agent.config.models.respawn_fields_differ``.  It
    is a different question from ``AgentConfig.FIELD_CATEGORIES``, which is
    UI metadata and answers a wider one.
    """
    from agent.config.models import respawn_fields_differ

    return respawn_fields_differ(old_config, new_config)


def _tier_probe_value(value: Any) -> Any:
    """A value guaranteed to differ from *value* for a one-field probe.

    Type-directed but deliberately dumb: the point is only that
    ``config_requires_respawn`` *sees* a difference, so the probe must differ
    under the comparison the authority actually performs. Anything this does
    not recognise becomes a fresh ``object()``, which is unequal to every
    other value -- including ``None`` -- under ``!=``.
    """
    if isinstance(value, bool):
        return not value
    if isinstance(value, str):
        return value + '-tier-probe'
    if isinstance(value, (int, float)):
        return value + 1
    if isinstance(value, dict):
        return {**value, '_tier_probe': True}
    if isinstance(value, (list, tuple)):
        return [*value, '_tier_probe']
    if value is None:
        return '-tier-probe'
    return object()


def config_field_tiers(base_config=None) -> Dict[str, str]:
    """Map every ``AgentConfig`` field name to its config tier (W9).

    The tier of a field is not a property anyone declares -- it is whatever
    :func:`config_requires_respawn` decides when that *one* field differs. So
    this builds a one-field-differing copy of *base_config* per field and asks
    the authority, using ``CONFIG_TIER_HOT_SWAP`` /
    ``CONFIG_TIER_REQUIRES_RESPAWN`` from the protocol module so the strings
    cannot drift from the ones a ``config_ack`` carries.

    That is why the compared-field list is never written down here: a UI badge
    built from this map shows the verdict the agent will actually act on, and
    the two cannot disagree even after someone edits the authority.

    A field whose probe cannot even be classified (the authority raised) is
    reported ``requires_respawn``: fail closed, because claiming a hot swap the
    agent will not perform is the one wrong answer here.
    """
    from tools.workspace.worker_runtime_protocol import (
        CONFIG_TIER_HOT_SWAP,
        CONFIG_TIER_REQUIRES_RESPAWN,
    )

    if base_config is None:
        from agent.config import AgentConfig

        base_config = AgentConfig.model_construct()

    tiers: Dict[str, str] = {}
    for field_name in type(base_config).model_fields:
        current = getattr(base_config, field_name, None)
        try:
            candidate = base_config.model_copy(
                update={field_name: _tier_probe_value(current)}
            )
            requires = bool(config_requires_respawn(base_config, candidate))
        except Exception:  # noqa: BLE001 - unclassifiable is not a hot swap
            tiers[field_name] = CONFIG_TIER_REQUIRES_RESPAWN
            continue
        tiers[field_name] = (
            CONFIG_TIER_REQUIRES_RESPAWN if requires else CONFIG_TIER_HOT_SWAP
        )
    return tiers


#: ``WorkerDefinition`` field -> the ``AgentConfig`` field it becomes.
#:
#: A worker definition (``workers.json``) is NOT an agent config: it carries the
#: per-worker knobs, and ``WorkerThread._build_agent_config`` folds them into the
#: config the agent is born with.  This table is that fold, named in one place so
#: the truth layer can compare a persisted definition against the live config
#: without re-implementing it -- and so a definition field with no config
#: counterpart is visibly absent from the comparison instead of being guessed at.
#:
#: What is deliberately NOT here, because the fold does not carry it:
#: ``tools`` (``enabled_tools`` is resolved through the capability registry, not
#: from the definition), ``max_tokens``/``truncation_limit`` (no ``AgentConfig``
#: field exists) and ``description`` (no runtime counterpart).  Permissions are
#: absent on purpose: a worker inherits the live session grant, so no definition
#: field maps to a config field for them.
DEFINITION_CONFIG_FIELD_MAP: Dict[str, str] = {
    'system_prompt': 'system_prompt',
    'temperature': 'temperature',
    'max_turns': 'max_turns',
    'timeout_seconds': 'timeout_seconds',
    'provider': 'provider_type',
    'token_limit': 'token_limit',
    'tool_output_token_limit': 'tool_output_token_limit',
    'reasoning_effort': 'reasoning_effort',
    'warning_threshold_tokens': 'token_monitor_warning_threshold',
    'critical_threshold_tokens': 'token_monitor_critical_threshold',
    'token_limit': 'token_limit',
    'tool_output_token_limit': 'tool_output_token_limit',
}


def config_fields_agreement(
    live_config, persisted_definition: Any
) -> Dict[str, Dict[str, Any]]:
    """Compare the live config against the values a persisted definition declares.

    Answers, per :data:`DEFINITION_CONFIG_FIELD_MAP` entry, the question a UI
    cannot otherwise answer without guessing: *does the agent that is running
    right now still have the value that is written down?*  A compiled worker
    can be ahead of or behind ``workers.json`` -- a hot-swap changes the former
    and not the latter, a definition edit the latter and not the former -- and
    the two are never reconciled for you.

    Returns a dict keyed by the LIVE ``AgentConfig`` field name (so it lines up
    with :func:`config_field_tiers` keys), each value:

    ``{'definition_field', 'live', 'persisted', 'agrees'}``

    ``agrees`` is the honest three-valued answer, not a boolean:

    * ``True``  -- the definition declares the field and the live value matches
      under :func:`agent.config.models.respawn_compare_value`, i.e. under the
      very rule that decides whether such a change would respawn;
    * ``False`` -- the definition declares the field and the live value differs;
    * ``None``  -- the definition does not declare the field (``None``), so
      there is nothing to agree with.  The worker is running the config it
      inherited or its own default; that is not a divergence and it must not be
      reported as one.

    ``live_config`` of ``None`` means no live agent exists yet: every ``live``
    is ``None`` and every declared field reads ``agrees=False`` (the definition
    says something that nothing is running).  Never raises.
    """
    from agent.config.models import respawn_compare_value

    declared = persisted_definition if isinstance(persisted_definition, Mapping) else {}

    result: Dict[str, Dict[str, Any]] = {}
    for definition_field, config_field in DEFINITION_CONFIG_FIELD_MAP.items():
        persisted = declared.get(definition_field)
        live = (
            getattr(live_config, config_field, None)
            if live_config is not None
            else None
        )
        if persisted is None:
            agrees: Optional[bool] = None
        else:
            try:
                agrees = (
                    respawn_compare_value(config_field, live)
                    == respawn_compare_value(config_field, persisted)
                )
            except Exception:  # noqa: BLE001 - incomparable is not agreement
                agrees = None
        result[config_field] = {
            'definition_field': definition_field,
            'live': live,
            'persisted': persisted,
            'agrees': agrees,
        }
    return result


def _audit_config_change(old_config, new_config, restart_required: bool) -> None:
    """Audit a worker-side config change (redacted); never raises.

    ``restart_required=True`` is used for full-restart applications
    (component ``agent.restart``), ``False`` for hot-swaps
    (component ``agent.hot_swap``).
    """
    try:
        log_config_audit(
            source='worker',
            component='agent.restart' if restart_required else 'agent.hot_swap',
            old=old_config,
            new=new_config,
            restart_required=restart_required,
            injected=None,
        )
    except Exception:
        pass


#: Per-thread private event loop, used to drive streaming LLM adapters from
#: synchronous code. Created lazily by :func:`_iter_stream_events` and kept for
#: the lifetime of the thread: a loop object must be owned by exactly one
#: driving thread, and each provider's async HTTP client is bound to the loop it
#: was first used on, so the loop must be stable across calls. It is closed once
#: the thread is done with it, by :func:`_close_stream_resources`, which closes
#: the client first and then forgets this thread-local.
_STREAM_LOCAL = threading.local()


def _iter_stream_events(agen):
    """Drive an async-generator stream from synchronous code, one event at a time.

    ``agen`` is an ``AsyncIterator`` (today: ``LLMClient.stream_completion``).
    Each ``__anext__()`` is run to completion on this thread's private event
    loop, so the caller can stay a plain sync generator (``process_query``) and
    keep yielding dict events to its own consumers.

    Thread safety: each thread gets its own private event loop, so concurrent
    callers on different threads cannot contend for a shared loop object. Within
    a thread the loop is reused rather than recreated, because each provider's
    async HTTP client is bound to the loop it was first used on - a fresh loop
    per call would break that client on the next turn.

    Termination: ``StopAsyncIteration`` is the normal end of the stream, not an
    error. An exception raised by ``agen`` propagates to the caller.

    Reentrancy: if ``asyncio.get_running_loop()`` succeeds in the calling thread
    there is already a running loop, and ``run_until_complete()`` would raise
    ``RuntimeError: This event loop is already running`` - the stream could never
    be driven from here. A dedicated-thread fallback is deliberately NOT
    provided (it would silently reorder events / hide cancellation); instead a
    clear ``RuntimeError`` is raised immediately. The only supported caller is
    the synchronous controller worker thread, so this is a programming error,
    not a runtime condition.

    Closing: the ``finally`` block guarantees ``agen.aclose()`` - an abandoned
    async generator would otherwise leak the provider's HTTP stream. It is a
    no-op when the stream was already exhausted (the ``exhausted`` flag skips it
    entirely) and idempotent when the generator is already closed; errors raised
    *while* closing are logged rather than propagated, so they can never mask
    the caller's own exception or a ``GeneratorExit``.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        raise RuntimeError('_iter_stream_events() must be called from synchronous code: this thread already has a running event loop, so the stream cannot be driven with run_until_complete().')
    local = _STREAM_LOCAL
    loop = getattr(local, 'loop', None)
    if loop is None or loop.is_closed():
        loop = asyncio.new_event_loop()
        local.loop = loop
    exhausted = False
    try:
        while True:
            try:
                event = loop.run_until_complete(agen.__anext__())
            except StopAsyncIteration:
                exhausted = True
                break
            yield event
    finally:
        # Guarantee the stream is closed even on cancellation,
        # GeneratorExit or an exception from the consumer.
        if not exhausted:
            try:
                loop.run_until_complete(agen.aclose())
            except (StopAsyncIteration, GeneratorExit):
                pass
            except RuntimeError as close_error:
                log('WARNING', 'core.agent', f'_iter_stream_events: could not close stream: {close_error}')


def _close_stream_resources(provider=None) -> bool:
    """Close this thread's private stream loop and everything bound to it.

    Must be called on the thread that owns the loop - in practice the
    controller worker thread, at the end of ``AgentController._run``:
    ``_STREAM_LOCAL`` is a thread-local and a loop object may only be driven by
    the thread that created it.

    Order matters. The provider's async HTTP client is bound to the loop it was
    first used on, so it has to be closed *by* that loop through
    ``run_until_complete()`` before the loop itself is closed. The thread-local
    is dropped afterwards, so the next turn on this thread builds a fresh loop
    instead of finding a closed corpse (a closed loop cannot drive anything,
    and the old client went with it).

    Best-effort by construction: every step is guarded and nothing is raised,
    because this runs from a ``finally`` where an exception would replace the
    one that ended the thread. Idempotent: a second call after the loop is gone
    is a no-op.

    Returns:
        True when a live loop was found and closed, False when there was
        nothing to do.
    """
    local = _STREAM_LOCAL
    loop = getattr(local, 'loop', None)
    if loop is None:
        return False
    if loop.is_closed():
        # Already cleaned up (or closed behind our back): just forget it, so a
        # later turn cannot be handed a corpse.
        try:
            del local.loop
        except AttributeError:
            pass
        return False
    if loop.is_running():
        # A running loop cannot be driven with run_until_complete(), and closing
        # it would abandon whatever is in flight. Leave it alone.
        log('WARNING', 'core.agent', '_close_stream_resources: stream loop is running, skipping cleanup')
        return False
    try:
        aclose = getattr(provider, 'aclose', None)
        if callable(aclose):
            try:
                loop.run_until_complete(aclose())
            except Exception as close_error:
                log('WARNING', 'core.agent', f'_close_stream_resources: closing provider failed: {close_error}')
        try:
            loop.run_until_complete(loop.shutdown_asyncgens())
        except Exception as asyncgen_error:
            log('WARNING', 'core.agent', f'_close_stream_resources: closing async generators failed: {asyncgen_error}')
        pending = [task for task in asyncio.all_tasks(loop) if not task.done()]
        if pending:
            # Never abandon work silently: cancel it, record how much there was,
            # then let the cancellations settle before the loop is closed.
            log('WARNING', 'core.agent', f'_close_stream_resources: cancelling {len(pending)} pending task(s)')
            for task in pending:
                task.cancel()
            try:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception as gather_error:
                log('WARNING', 'core.agent', f'_close_stream_resources: awaiting cancelled tasks failed: {gather_error}')
        # Only touch the executor when one was actually created: the shutdown
        # call waits for its threads, which must not happen speculatively.
        if getattr(loop, '_default_executor', None) is not None:
            try:
                loop.run_until_complete(loop.shutdown_default_executor())
            except Exception as executor_error:
                log('WARNING', 'core.agent', f'_close_stream_resources: shutting down executor failed: {executor_error}')
    finally:
        try:
            loop.close()
        except Exception as loop_error:
            log('WARNING', 'core.agent', f'_close_stream_resources: closing loop failed: {loop_error}')
        try:
            del local.loop
        except AttributeError:
            pass
    return True


#: Provider exception class names an adapter may report through
#: ``Interrupted.reason`` (``'provider_error: <ClassName>'``) mapped to the
#: error the synchronous ``chat_completion()`` path would have raised for the
#: same failure. ``llm_providers/openai_compatible.py`` raises those mapped
#: errors from ``chat_completion`` and only names the raw class in the event,
#: so the class name is the whole discrimination the event carries.
_INTERRUPTED_ERROR_TYPES = {
    'ratelimiterror': ('rate_limit_exceeded', 'Rate limit exceeded'),
    'apitimeouterror': ('timeout', 'Request timed out'),
    'timeouterror': ('timeout', 'Request timed out'),
    'authenticationerror': ('authentication_error', 'Authentication failed'),
    'modelnotfounderror': ('model_not_found', 'Model not found'),
    'tokenlimitexceedederror': ('token_limit_exceeded', 'Token limit exceeded'),
}


def _exception_for_interrupted(reason: str):
    """Turn an ``Interrupted`` reason into the exception the turn loop handles.

    The stream cannot raise across the adapter boundary, so an ``Interrupted``
    event stands in for the exception ``chat_completion()`` used to raise. The
    caller re-raises this inside the ``try`` that owns the LLMError /
    RateLimitExceeded / ProviderError handlers, so retry, backoff and the
    user-facing error event stay reachable. An unrecognised (or empty) reason
    falls back to a generic provider error rather than a silent empty turn.
    """
    detail = reason.split(':', 1)[1].strip() if ':' in reason else ''
    error_type, label = _INTERRUPTED_ERROR_TYPES.get(detail.lower(), ('provider_error', 'Provider error'))
    message = f'{label} during streaming: {reason or "stream interrupted"}'
    if error_type == 'rate_limit_exceeded':
        return RateLimitExceeded(message)
    return LLMError(error_type=error_type, message=message)


def _discard_session_main_pause(session_id: Optional[str], *, worker_mode: bool) -> bool:
    """Drop a stranded session-level "main agent paused" marker.

    ``Worker(action="pause")`` with main scope records the session id in
    ``tools.workspace.worker_thread._SESSION_MAIN_PAUSED``; while an id is in
    that set ``join`` / ``wait_for_job`` short-circuit to
    ``{"status": "paused"}`` and ``pause`` keeps reporting
    ``main_agent_paused: true``.  The operator-facing resume path (workspace
    HTTP route -> ``WorkerThread.resume()``) only clears the WORKER-scope
    ``_manual_only_pause`` marker, and the agent-facing ``resume`` action no
    longer exists (operator-only), so the session marker would otherwise
    outlive the pause forever.  The genuine "this session is no longer
    paused" event is the start of the next operator turn, which is where this
    is called.

    Worker (sub-)agent turns share the parent ``session_id`` (``WorkerThread``
    builds its ``WorkerContext`` from it), so ``worker_mode`` turns must NOT
    clear the marker: a worker finishing a turn is not an operator turn.

    Returns True when a marker was actually discarded.
    """
    if worker_mode or not session_id:
        return False
    # The marker lives in the worker stack; if that module was never imported
    # in this process the set cannot have been populated, so skip the import.
    module = sys.modules.get("tools.workspace.worker_thread")
    paused = getattr(module, "_SESSION_MAIN_PAUSED", None) if module is not None else None
    if not paused or session_id not in paused:
        return False
    paused.discard(session_id)
    # PHASE 2g (operator ruling): the session pause is over, so the worker
    # pauses this proxy applied on its behalf must be lifted too.  The marker
    # could not have been set unless the worker stack was already imported, so
    # reusing ``module`` here cannot create the agent <-> tools import cycle.
    # Scoped to the targets this process actually recorded, never a sweep.
    # Wrapped so a failed resume can never break the operator's turn.
    resume_proxied = getattr(module, "_resume_proxied_join_targets", None)
    if resume_proxied is not None:
        try:
            resume_proxied(session_id)
        except Exception as exc:  # pragma: no cover - defensive
            log('WARNING', 'core.agent', f'process_query: lifting proxied worker pauses failed: {exc}')
    return True


def _discard_manual_only_worker_pause(
    session_id: Optional[str], *, worker_mode: bool
) -> list[str]:
    """Release the operator's ``manual_only`` worker pauses at a user-turn start.

    ``Worker(action="pause", worker_query="manual_only")`` latches every worker
    it parks (``WorkerThread._manual_only_pause``) *and* records it
    session-scoped (``tools.workspace.worker_thread._MANUAL_ONLY_PAUSED``).
    Nothing in the agent's own repertoire releases that latch -- by design, the
    agent has no resume action -- so without this the pause would outlive the
    turn that requested it and the workers would stay parked across every later
    turn.  The genuine "the operator is here again" event is the start of the
    next OPERATOR turn, which is where this is called (``process_query``).

    Worker (sub-)agent turns share the parent ``session_id`` (``WorkerThread``
    builds its ``WorkerContext`` from it), so ``worker_mode`` turns must NOT
    release it: a worker finishing its own turn is not an operator turn.

    Deliberately independent of :func:`_discard_session_main_pause`: the
    operator can pause their workers without pausing the main agent, so this
    must not hide behind the session main-pause marker (which may never have
    been set).

    Returns the worker names actually resumed (``[]`` when there was nothing to
    do).
    """
    if worker_mode or not session_id:
        return []
    # The record lives in the worker stack; if that module was never imported in
    # this process it cannot have been populated, so skip the import.
    module = sys.modules.get("tools.workspace.worker_thread")
    if module is None:
        return []
    recorded = getattr(module, "_MANUAL_ONLY_PAUSED", None)
    if not recorded or not recorded.get(session_id):
        return []
    resume_manual_only = getattr(module, "_resume_manual_only_paused", None)
    if resume_manual_only is None:
        return []
    # Wrapped so a failed resume can never break the operator's turn.
    try:
        resumed = resume_manual_only(session_id)
    except Exception as exc:  # pragma: no cover - defensive
        log('WARNING', 'core.agent',
            f'process_query: releasing manual-only worker pauses failed: {exc}')
        return []
    return list(resumed or [])


def _pause_aware_sleep(seconds: float) -> bool:
    """Sleep *seconds* on this thread, waking early when a pause is requested.

    The two rate-limit waits in :meth:`Agent.process_query` block the
    turn-running thread for up to a minute, and a pause request has no way to
    reach a thread that is sitting in ``time.sleep``.  The pause signal does
    reach it as the SHARED ``Event`` the controller owns and
    ``tools.cancellation.bind_pause_event`` holds a per-thread reference to, so
    the wait is taken one slice at a time and that event ends it within one
    slice -- the same plumbing ``Sleep`` uses for a tool call.

    The event is resolved ONCE for the calling thread.  ``None`` (unbound: the
    worker/direct path, tests) means a plain ``time.sleep`` with no early
    return, so without a pause binding the behaviour is what it was.  Nothing
    here sets or clears the event: it belongs to the controller.

    Returns:
        True when a pause request cut the wait short, False when the full
        duration elapsed.
    """
    pause_event = _active_pause_event()
    deadline = time.monotonic() + seconds
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        # 0.1 s slices bound the pause latency, and each slice is clipped to
        # what is left so the wait never runs past the deadline.
        slice_seconds = min(0.1, remaining)
        if pause_event is None:
            time.sleep(slice_seconds)
        elif pause_event.wait(slice_seconds):
            return True


#: Actor for a reading-mode ledger record when the ambient control scope names
#: none.  'operator' / 'system:worker_control' arrive through that scope
#: (bridge Pause/Resume, WorkerThread.pause()/resume()); every other path -- the
#: controller resuming on its own thread, a worker's implicit unpause on a new
#: query -- is this code deciding, and the line says so instead of being
#: written with actor=None.  Attribution is not fail-closed (see
#: agent/control_ledger.py) but a nameless line is weaker evidence.
_READING_MODE_SYSTEM_ACTOR = "system:reading_mode"


def _reading_mode_actor() -> str:
    """Who took this reading-mode decision: the scope's actor, else this code.

    The AMBIENT scope wins when it names one: it carries the actor of the verb
    that led here (the operator's Pause/Resume press, a worker control verb),
    and that actor is the truth about who decided.  No scope (or a scope with
    no actor, e.g. a worker turn's) means no human was named anywhere in the
    chain, so the honest answer is the machinery that made the call.

    A module-level function, not a method: the same value is needed by both
    reading-mode verbs, and a test double standing in for the agent must not
    have to grow a method to be recorded truthfully.
    """
    ambient = current_scope().get("actor")
    if ambient is not None and str(ambient).strip():
        return str(ambient)
    return _READING_MODE_SYSTEM_ACTOR


def _gate_effective_permissions(config, session_id, workspace_id, purpose: str):
    """Resolve the security gate's EFFECTIVE permission map for one session.

    The ONE derivation of the effective profile in this module: the map comes
    from the very gate call a tool call is judged by
    (``get_effective_permissions``), with the same disk-authoritative /
    fail-closed split, so anything computed from it agrees with the gate that
    will judge the call.

    Module-level, not a method: a test double standing in for the agent must
    not have to grow a method to be judged.

    Returns the effective map, or ``None`` when the gate cannot be imported or
    the profile cannot be resolved -- callers MUST then FAIL CLOSED.
    """
    try:
        from security.security_gate import (
            get_workspace_capabilities,
            get_effective_permissions,
            _DISK_FAIL_CLOSED_SESSION,
        )
        from thoughtmachine.workspace_capabilities import WorkspaceCapabilities
    except ImportError as gate_import_error:
        log('ERROR', 'core.gate',
            f"gate unavailable for {purpose}: {gate_import_error}")
        return None

    try:
        session_perms_obj = getattr(config, 'session_permissions', None)
        if session_perms_obj is None:
            from thoughtmachine.security import SessionPermissions
            session_perms_obj = SessionPermissions()
        caps = (
            get_workspace_capabilities(workspace_id)
            if workspace_id and get_workspace_capabilities
            else WorkspaceCapabilities()
        )
        if session_id and workspace_id:
            # Disk-authoritative: the stored session record is the authority,
            # exactly as for a tool call.
            return get_effective_permissions(
                session_perms_obj,
                caps,
                session_id=session_id,
                workspace_id=workspace_id,
            )
        # Fail-closed: no on-disk authority to read, so merge against the
        # deny-all profile (restrict only).
        return get_effective_permissions(_DISK_FAIL_CLOSED_SESSION, caps)
    except Exception as gate_error:
        log('ERROR', 'core.gate',
            f"gate could not evaluate the effective profile for {purpose}: {gate_error}")
        return None


def _gate_offered_tool_names(config, session_id, workspace_id):
    """The gate-derived offered tool-name set for the runtime tool list.

    ``security_gate.allowed_tool_names`` answers which tool classes the gate
    would actually OFFER for this session's effective profile; that set is the
    BASE of the runtime list, which every other filter
    (``get_filtered_tool_classes(gate_names=...)``) can only NARROW.

    FAILS CLOSED: an unresolvable profile or an unimportable gate yields an
    EMPTY set -- the gate cannot say a tool is allowed, so none is offered
    (and ``get_filtered_tool_classes`` logs the wipe-out rather than hiding it).
    """
    effective = _gate_effective_permissions(
        config, session_id, workspace_id, 'the offered tool set'
    )
    if not isinstance(effective, dict):
        return frozenset()
    try:
        from security.security_gate import allowed_tool_names
    except ImportError as gate_import_error:
        log('ERROR', 'core.gate',
            f"gate unavailable for the offered tool set: {gate_import_error}")
        return frozenset()
    # Read the registry at CALL time: ``tools.SIMPLIFIED_TOOL_CLASSES`` is
    # REBOUND (never mutated) by ``tools/__init__`` while it populates, so a
    # module-level ``from tools import SIMPLIFIED_TOOL_CLASSES`` taken while
    # ``tools`` is mid-init freezes an EMPTY/partial list forever -- and this
    # gate would then offer nothing. ``simplified_tool_classes()`` is the
    # late-bound accessor for the live registry.
    from tools import simplified_tool_classes
    try:
        return allowed_tool_names(effective, simplified_tool_classes())
    except Exception as gate_error:
        log('ERROR', 'core.gate',
            f"gate could not derive the offered tool set: {gate_error}")
        return frozenset()


class Agent:
    """Modular agent coordinating specialized components."""
    SAFETY_MARGIN = 1000
    DEFAULT_RESPONSE_TOKENS = DEFAULT_RESPONSE_TOKENS

    def __init__(self, config: AgentConfig, session=None, session_id: str=None, event_bus=None):
        """
        Initialize modular agent.
        
        Args:
            config: Agent configuration.
            session: Optional session object.
            session_id: Session ID if no session provided.
        """
        self.config = config
        self._session = session
        self._conversation = []
        self.logger = None
        try:
            from agent.logging import create_logger
            LOGGING_AVAILABLE = True
        except ImportError:
            LOGGING_AVAILABLE = False
            create_logger = None
        if LOGGING_AVAILABLE and config.enable_logging:
            self.logger = create_logger(config)
            # Register the logger with unified.py so _get_logger() returns it
            try:
                from agent.logging.unified import set_logger as unified_set_logger
                unified_set_logger(self.logger)
            except ImportError:
                pass
            try:
                from thoughtmachine.security import set_logger as security_set_logger
                self.security_available = True
                security_set_logger(self.logger)
            except ImportError:
                self.security_available = False
        else:
            self.security_available = False
        if session is not None:
            self.session_id = session.session_id
            self._conversation = session.user_history
        else:
            self._session = None
            self.session_id = session_id
            self._conversation = []
        user_msg_count = 0
        for msg in self.conversation:
            if msg.get('role') == 'user':
                content = msg.get('content', '')
                if not content.startswith('[SYSTEM]'):
                    user_msg_count += 1
        self._display_turn = user_msg_count
        self._conversation_start_time = time.time()
        self.token_counter = TokenCounter(config)
        self._resolve_credential_placeholder(config)
        self.llm_client = LLMClient(config, session, self.logger)
        self.conversation_manager = ConversationManager(session, None, self.logger)
        self.debug_context = DebugContext(self.logger)
        self._pending_warnings = []  # Buffer for token warnings, flushed after turn commit
        self._pending_warning_events = []  # Buffer for token warning events, yielded after turn commit
        # The BASE of the runtime list is the GATE-DERIVED offered set: a tool
        # the security gate would refuse for this session's effective profile
        # is never handed out, whatever enabled_tools / the registry ask for.
        # Defence in depth on top of it: ``resolved_tool_names`` (set only by a
        # worker spawn from its frozen capability registry) narrows the list
        # further by INTERSECTION; ``None`` on the main agent leaves it alone.
        self.tool_classes = config.get_filtered_tool_classes(
            allowed_names=config.resolved_tool_names,
            gate_names=_gate_offered_tool_names(
                config, self.session_id,
                getattr(self._session, 'workspace_id', None),
            ),
        )
        # Register MCP tools in background (non-blocking, no startup delay)
        # MCP tools become available later once background registration completes.
        # The identity handed over is the SESSION's: a stdio MCP server is a host
        # process the execution port gates on the workspace/session authority
        # facts, so without them it cannot be spawned (fail-closed) and the
        # session would get no stdio MCP tools.
        try:
            from tools.mcp_manager import register_mcp_tools
            register_mcp_tools(
                workspace_id=getattr(self._session, 'workspace_id', None),
                session_id=self.session_id,
            )
        except Exception as e:
            log('WARNING', 'core.agent', f"Failed to start MCP background registration: {e}")
        self.tool_definitions = [model_to_openai_tool(cls) for cls in self.tool_classes]
        self.tool_executor = ToolExecutor(self.tool_classes, config, None, self.logger, self.security_available, agent=self, event_bus=event_bus or global_event_bus, is_worker_context=config.worker_mode)
        self.provider = self.llm_client.provider
        from session.models import RuntimeParams
        self.runtime_params = RuntimeParams(temperature=config.temperature, top_p=None)
        self._token_encoder = None
        if session is not None:
            self._token_counts = {'input': session.total_input_tokens, 'output': session.total_output_tokens}
        else:
            self._token_counts = {'input': 0, 'output': 0}
        self.conversation = self.llm_client.ensure_system_prompt(self.conversation)
        self.context_builder = self.llm_client.create_context_builder()
        log('DEBUG', 'core.context_builder', f'Agent init: session is None={session is None}, cb is None={self.context_builder is None}')
        if self.context_builder:
            self.conversation_manager.context_builder = self.context_builder
        self.stop_check = config.stop_check
        # Hard stop (halt) is deliberately SEPARATE from stop_check: stop_check
        # returns 'PAUSED' at a checkpoint and lets the turn finish cleanly,
        # whereas a halt is terminal and must truncate the running stream.
        self.halt_check = getattr(config, 'halt_check', None)
        self._next_query_queue = queue.Queue()
        self._paused = False
        self._should_reset = False
        self._pause_requested = False
        # Pause EPOCH: a monotonic counter bumped by the single pause writer,
        # enter_reading_mode().  The stream loop compares it against the epoch
        # captured at turn start, so a pause that LANDS mid-stream cuts the
        # stream WITHOUT consuming _pause_requested (the reading-mode
        # checkpoints own that consume, and their edge must not be stolen),
        # while a pause that predates the turn can never cut a stream it was
        # never asked to cut.
        self._pause_epoch = 0
        self._turn_pause_epoch = 0
        # Reading mode: at most ONE pause nudge per turn.
        self._pause_nudge_sent = False
        # Resume notice: armed by leave_reading_mode() when a 'pause'-owned
        # restriction is actually released, consumed ONCE by
        # _apply_resume_notice() on the turn thread.  Starts disarmed, so a
        # session that was never paused never emits a resume notice.
        self._resume_notice_pending = False
        # Pause wind-down: set while the loop is re-entering so the model can
        # write its own summary after an interrupted tool batch.
        self._pause_winddown = False
        # ...and how many wind-down turns this pause has already been granted.
        # The grant is bounded to ONE turn per pause: a wind-down turn that
        # does not answer must stop cleanly, never re-arm and loop.
        self._pause_winddown_turns = 0
        # Stop: at most ONE stop notice per turn.
        self._stop_notice_sent = False
        # Report turn: a halt whose demand OWES a report (disposition
        # TERMINAL_WITH_REPORT / TERMINAL_WITH_RECEIPT) re-enters the turn loop
        # for ONE fresh report generation instead of returning.
        # `_report_required_detail` carries the demand's own detail into the
        # notice; `_report_turn_granted` is the one-shot guard, so a halt that
        # keeps firing can never loop (one report turn per query).
        self._report_required_detail = None
        self._report_turn_granted = False
        self.rate_limit_delay = 1.0
        self.rate_limit_base_wait = 10.0
        self.rate_limit_backoff_factor = 1.2
        self.rate_limit_count = 0
        self.rate_limit_max_wait = 60.0
        self.rate_limit_active = False
        self.state = AgentState(self.config, self.logger)
        self.tool_executor.state = self.state
        self._initialize_session_state()
        self._update_conversation_token_estimate()
        # Token monitoring is always configured now: AgentConfig's validator
        # gives an unset session a budget (DEFAULT_TOKEN_LIMIT = 80,000) and both
        # thresholds, so this notice can only fire for a config object that
        # bypassed validation.  Kept as a defensive check, not a live path.
        self._warn_if_token_monitoring_disabled()
        # Mailbox pattern: pending config update to be applied at next process_query()
        self._pending_config: Optional[AgentConfig] = None
        self._last_config_error: Optional[str] = None
        # Tier 1 (ruling D-5): addendum writes are queued here and drained at the
        # per-stream-event poll, so a mid-turn write reaches the UI between tokens
        # instead of waiting for the turn boundary. The queue is exposed on the
        # session so the write boundary (session/addendum.py) can enqueue without
        # holding this Agent; it is NOT persisted -- Session.to_persistable_dict
        # lists its keys explicitly, so the session file shape is unchanged.
        # Imported here, not at module scope: ``session/models.py`` imports
        # ``agent.core.message``, which imports this package, so a module-level
        # ``session.addendum`` import would close a cycle for anyone who imports
        # ``session.models`` first (e.g. tests/test_addendum_schema.py).
        from session.addendum import AddendumQueue

        self._addendum_queue = AddendumQueue()
        if session is not None:
            try:
                session.addendum_queue = self._addendum_queue
            except Exception as e:
                log('WARNING', 'core.agent', f'could not attach the addendum queue to the session: {e}')

    def should_halt(self) -> bool:
        """
        Return True when a HARD stop has been requested.

        Distinct from stop_check, which is a cooperative checkpoint that
        returns 'PAUSED' and lets the current turn complete. A halt is
        terminal: the stream is truncated and the partial answer is kept.

        Returns:
            bool: True if the configured halt_check callable is set and truthy.
        """
        if not callable(self.halt_check):
            return False
        try:
            return bool(self.halt_check())
        except Exception as e:
            log('WARNING', 'core.agent', f'halt_check raised, treating as no halt: {e}')
            return False

    def should_pause_stream(self) -> bool:
        """Return True when a PAUSE has landed since the baseline was taken.

        The comparison is a LEVEL comparison of a monotonic counter: the pause
        epoch bumped by enter_reading_mode() against the baseline epoch.  It
        therefore never consumes the request -- consuming it is the
        reading-mode checkpoints' job, and a stream loop that ate the edge would
        silently disarm them -- and it never resurrects a pause that ended
        before the baseline was taken: such a pause is already inside the
        baseline, so the epoch cannot differ because of it.

        The baseline is captured once per QUERY (process_query), not once per
        turn, so a pause pressed while the model is thinking is still caught on
        its next stream event.  It is re-baselined only when the pause wind-down
        gate grants a turn: the pause that earned that turn must not cut the very
        stream it is owed.

        Returns:
            bool: True if a pause arrived after the baseline was taken.
        """
        return self._pause_epoch != self._turn_pause_epoch

    def should_timeout_stream(self) -> bool:
        """Return True when the state says a turn timeout is in force.

        The time monitor decides that a turn has timed out; this predicate only
        REPORTS the decision the monitor already recorded on ``self.state``.  It
        is a pure read -- no clock is consulted, nothing is mutated and nothing
        is consumed -- so polling it on every stream event can never itself
        expire a turn.

        The reason alone is not enough.  ``restrict()`` can set a restriction
        reason without raising ``restrictions_active``, so requiring BOTH is
        load-bearing, not redundant: an inactive restriction must never be read
        as a halt.

        A timeout is not resumable (``compose_demand`` maps it to
        TERMINAL_WITH_RECEIPT with the detail 'turn timeout: not resumable,
        receipt required'), and the halt path spends that grace as a fresh report
        generation rather than by resuming the truncated turn.

        Returns:
            bool: True if restriction_reason is 'timeout' AND restrictions_active.
        """
        return self.state.restriction_reason == 'timeout' and self.state.restrictions_active

    def _drain_addendum_queue(self):
        """Yield every queued Tier-1 addendum notification exactly once.

        Called from the stream loop immediately after the halt poll and before
        the event-type ladder, so it runs on EVERY stream event -- text and
        reasoning deltas, tool calls, ``Done`` and ``Interrupted`` alike -- and
        always *between* ``__anext__`` calls, which is the only window a
        synchronous consumer has (ruling D-5, design doc §7.2).

        ``AddendumQueue.drain`` pops, so a payload is delivered at most once
        even if this is called again later in the same turn. The payloads are
        runtime-channel dicts (design doc §7.3), never ``StreamEvent``s: they
        are re-yielded verbatim and never enter the ladder below.
        """
        for payload in self._addendum_queue.drain():
            log('DEBUG', 'core.addendum', f"draining addendum event: {payload.get('type')}")
            yield payload

    def request_config_update(self, new_config: AgentConfig):
        """
        Request a configuration update via the mailbox pattern.
        
        The update is queued in _pending_config and will be applied at the
        start of the next process_query() call. This allows safe, atomic
        config changes at turn boundaries.
        
        Args:
            new_config: New AgentConfig to apply.
        """
        self._pending_config = new_config
        log('DEBUG', 'core.agent', f'Pending config update queued: provider={new_config.provider_type}, model={new_config.model}')

    def _apply_pending_config(self) -> bool:
        """Apply pending configuration update if one exists.

        Called at the start of process_query(). Determines whether
        the change can be hot-swapped (simple parameter changes like
        temperature, top_p, enabled_tools) or requires
        a full agent restart.

        Preserves _pending_config on failure so the change can be
        retried on the next process_query() call.

        Returns:
            True if config was successfully applied (or no pending config),
            False if restart failed or no API key available.
        """
        if self._pending_config is None:
            return True

        new_config = self._pending_config
        old_config = self.config  # Capture pre-application config for diff

        # ── Early return if config is semantically unchanged ──────────────
        # Prevents spurious "config updated" notifications on every query
        # when the frontend re-sends an identical config.
        if self._configs_are_identical(old_config, new_config):
            log('DEBUG', 'core.agent',
                f'Skipping no-op config update: pending config is identical '
                f'to current config (provider={new_config.provider_type}, '
                f'model={new_config.model})')
            self._pending_config = None
            return True

        if self._can_hot_swap(new_config):
            diff = _config_diff(old_config, new_config)
            log('INFO', 'core.config',
                f'Hot-swapping config ({len(diff)} changed field(s)): ' + '; '.join(diff))
            self._hot_swap(new_config)
            self._pending_config = None
            self._notify_config_change(old_config, new_config)
            _audit_config_change(old_config, new_config, restart_required=False)
            return True
        else:

            # Validate that the new config has an API key available before attempting restart
            if not self._has_api_key(new_config):
                log('WARNING', 'core.agent', f'Cannot restart with provider {new_config.provider_type}: '
                    f'no API key available. Set {new_config.provider_type.upper()}_API_KEY '
                    f'environment variable or provide api_key in config.')
                log('WARNING', 'core.config',
                    'Pending config PRESERVED for retry on next turn '
                    f'(no API key for provider={new_config.provider_type})')
                self._last_config_error = (
                    f'No API key available for provider "{new_config.provider_type}". '
                    f'Set {new_config.provider_type.upper()}_API_KEY environment variable '
                    f'or provide an api_key in the configuration.')
                return False
            diff = _config_diff(old_config, new_config)
            log('INFO', 'core.config',
                f'Full restart required for config change '
                f'({len(diff)} changed field(s)): ' + '; '.join(diff))
            success = self._restart_with_config(new_config)
            if success:
                self._pending_config = None
                self._notify_config_change(old_config, new_config)
                _audit_config_change(old_config, new_config, restart_required=True)
            return success

    def _configs_are_identical(self, config_a: 'AgentConfig', config_b: 'AgentConfig') -> bool:
        """Compare two AgentConfig instances field-by-field for semantic equality.

        Excludes fields that are sensitive (api_key) or non-comparable (stop_check).
        Treats None and empty string as equivalent for Optional[str] fields.

        This prevents spurious "config updated" notifications when the
        frontend re-sends a config that is semantically identical.
        """
        # Fields to exclude from comparison
        excluded_fields = {'api_key', 'stop_check'}

        for field_name in type(config_a).model_fields:
            if field_name in excluded_fields:
                continue

            old_val = getattr(config_a, field_name)
            new_val = getattr(config_b, field_name)

            # Normalize None vs "" for string fields to avoid trivial mismatches
            if isinstance(old_val, str) and old_val == '':
                old_val = None
            if isinstance(new_val, str) and new_val == '':
                new_val = None

            # base_url is a URL: a trailing slash or a differently-cased host
            # is the same endpoint, not a config change.
            if field_name == 'base_url':
                old_val = normalize_base_url(old_val)
                new_val = normalize_base_url(new_val)

            # enabled_tools is a SET of capabilities, not a sequence: the mode
            # preset lists the same tools in a different order than the tool
            # catalogue the frontend echoes back, and an explicitly supplied
            # list now survives the preset, so a pure re-order is not a change.
            if field_name == 'enabled_tools':
                old_val = set(old_val or ())
                new_val = set(new_val or ())

            if old_val != new_val:
                log('DEBUG', 'core.agent',
                    f'Config field "{field_name}" differs: '
                    f'old={type(old_val).__name__}({repr(old_val)[:60]}) '
                    f'!= new={type(new_val).__name__}({repr(new_val)[:60]})')
                return False

        return True

    def _notify_config_change(self, old_config, new_config) -> None:
        """Add a system notification describing the config changes that were applied.

        Called after a successful hot-swap or restart so the LLM and the user
        are explicitly aware of what changed.

        Uses programmatic field comparison across all AgentConfig model fields,
        excluding sensitive fields (api_key) and non-comparable fields (stop_check).
        """
        changes = []
        # Fields to exclude from diff notification
        sensitive_fields = {'api_key', 'stop_check'}

        import json as _json2
        field_log = []

        for field_name in type(new_config).model_fields:
            if field_name in sensitive_fields:
                continue

            old_val = getattr(old_config, field_name)
            new_val = getattr(new_config, field_name)
            if field_name == 'base_url':
                # Compare URLs in normalised form so a trailing slash or a
                # differently-cased host does not report a phantom change.
                changed = normalize_base_url(old_val) != normalize_base_url(new_val)
            else:
                changed = old_val != new_val

            field_log.append(f'{field_name}: changed={changed} old={_json2.dumps(old_val, default=str) if not callable(old_val) else "<callable>"} new={_json2.dumps(new_val, default=str) if not callable(new_val) else "<callable>"}')

            if changed:
                # Use friendlier display names for certain fields
                if field_name == 'enabled_tools':
                    changes.append("tools updated")
                elif field_name == 'system_prompt':
                    changes.append("system_prompt updated")
                elif field_name == 'provider_type':
                    changes.append(f"provider={new_val}")
                elif field_name == 'workspace_path':
                    changes.append(f"workspace={new_val}")
                else:
                    changes.append(f"{field_name}={new_val}")


        if changes:
            msg = "[SYSTEM NOTIFICATION] Configuration updated: " + ", ".join(changes) + "."
            log('DEBUG', 'core.config', f'NOTIFICATION CREATED: {msg}')
            self._add_to_conversation(Message(role='user', content=msg, is_system_notification=True))

    def _can_hot_swap(self, new_config: AgentConfig) -> bool:
        """Check if a config change can be applied via hot-swap.
        
        Hot-swap is safe when only simple runtime parameters change
        (temperature, top_p, enabled_tools). Changes to
        model, provider, system_prompt, tool_classes, api_key, base_url,
        provider_config etc. require a full restart.
        """
        return not config_requires_respawn(self.config, new_config)

    def _hot_swap(self, new_config: AgentConfig):
        """Apply a lightweight config update without restarting.
        
        Updates only runtime parameters (temperature, top_p)
        and tool definitions. Does NOT re-initialise the LLM provider.
        """
        changed = []
        
        # Update runtime params
        if new_config.temperature != self.config.temperature:
            self.runtime_params.temperature = new_config.temperature
            changed.append(f'temperature={self.config.temperature} -> {new_config.temperature}')
        # Update config reference
        old_config = self.config
        self.config = new_config
        # Also update downstream config references so they pick up
        # workspace_path, token thresholds, and other HOT_SWAPPABLE fields
        self.state.config = new_config
        self.tool_executor.config = new_config

        # Rebuild tools if enabled_tools changed
        if new_config.enabled_tools != old_config.enabled_tools:
            # Re-derive the gate's offered set for the NEW config: the hot swap
            # must not hand out a tool the gate refuses today.
            self.tool_classes = new_config.get_filtered_tool_classes(
                allowed_names=new_config.resolved_tool_names,
                gate_names=_gate_offered_tool_names(
                    new_config, self.session_id,
                    getattr(self._session, 'workspace_id', None),
                ),
            )
            self.tool_definitions = [model_to_openai_tool(cls) for cls in self.tool_classes]
            # Preserve event bus from old executor before closing
            event_bus = self.tool_executor._event_bus if self.tool_executor else None
            self.tool_executor.close()
            self.tool_executor = ToolExecutor(
                self.tool_classes, new_config, None, self.logger,
                self.security_available, agent=self,
                event_bus=event_bus or global_event_bus,
                is_worker_context=new_config.worker_mode,
            )
            self.tool_executor.state = self.state
            changed.append(f'enabled_tools={", ".join(new_config.enabled_tools)}')
        
        if changed:
            log('DEBUG', 'core.agent', f'Config hot-swapped: {", ".join(changed)}')
            if self.logger:
                self.logger.log_system_event(f'Config hot-swapped: {", ".join(changed)}')

    def _restart_with_config(self, new_config: AgentConfig) -> bool:
        """Perform a full agent restart with new configuration.

        Closes old LLM client and tool executor, then re-initialises
        everything from the new config while preserving conversation history.

        Returns:
            True if restart succeeded, False otherwise.
        """
        success = self.restart(new_config)
        if not success:
            error_detail = self._last_config_error or 'Unknown error during restart'
            log('ERROR', 'core.agent', f'Agent restart with provider={new_config.provider_type} failed: {error_detail}')
        return success

    @staticmethod
    def _has_api_key(config: AgentConfig) -> bool:
        """Check if the config has an API key available (either directly or via env var).

        Args:
            config: The AgentConfig to check.

        Returns:
            True if an API key is available, False otherwise.
        """
        if config.api_key:
            return True
        # The environment-variable convention lives in ONE place
        # (llm_providers.key_resolution), shared with ProviderFactory, so the
        # pre-flight check and provider construction cannot disagree about
        # where a key comes from.
        from llm_providers.key_resolution import has_api_key
        # A profile that pins ``auth.env_var`` makes that the ONLY variable
        # consulted, so the pre-flight check must be told about it too --
        # otherwise a config would pass here and then fail to build.
        auth = getattr(config, 'auth', None) or {}
        return has_api_key(
            getattr(config, 'provider_type', '') or '',
            api_key=config.api_key,
            env_var=auth.get('env_var', '') if isinstance(auth, dict) else '',
        )

    def _resolve_credential_placeholder(self, config: 'AgentConfig') -> None:
        """Resolve {{credential:key}} placeholders in config.api_key in-place.
        
        If the api_key contains a placeholder, resolve it from the vault
        using the session's workspace_id.
        """
        if not config.api_key or not isinstance(config.api_key, str) or "{{credential:" not in config.api_key:
            if config.api_key and isinstance(config.api_key, str):
                from agent.logging import log
                log('INFO', 'credential', 'Using direct API key for provider (no credential placeholder)')
            return  # No placeholder, nothing to do
        
        if not self._session or not self._session.workspace_id:
            from agent.credentials import CredentialError
            raise CredentialError(
                "Cannot resolve credential placeholder: no workspace associated with session"
            )
        
        from agent.credentials import CredentialInjector
        import re as _re
        
        match = _re.search(r"\{\{credential:([^}]+)\}\}", config.api_key)
        if not match:
            from agent.credentials import CredentialError
            raise CredentialError("Invalid credential placeholder syntax in api_key config")
        
        key_name = match.group(1).strip()
        ws_id = self._session.workspace_id

        # SECURITY: a ``{{credential:<name>}}`` placeholder is a request to READ
        # A SECRET, so resolving it is gated by the SAME ``credential:use``
        # layer the tool-argument placeholder is gated by in
        # ``agent/core/tool_executor.py`` -- and it FAILS CLOSED: a gate that
        # cannot judge the request (unimportable, or an unresolved/None
        # permission profile) is a DENIAL, never an allow.  The vault is not
        # read until the grant is confirmed.
        from agent.logging import log
        try:
            from security.security_gate import check_required_categories
        except ImportError as gate_import_error:
            check_required_categories = None
            log('ERROR', 'core.credentials',
                f"credential:use gate unavailable for the api_key placeholder: {gate_import_error}")

        effective = None
        if check_required_categories is not None:
            # The SAME effective profile the offered tool set is derived from:
            # one derivation, so the two can never disagree.
            effective = _gate_effective_permissions(
                self.config, self.session_id, ws_id, 'the api_key placeholder'
            )

        event_bus = getattr(getattr(self, 'tool_executor', None), '_event_bus', None) or global_event_bus
        if (
            check_required_categories is not None
            and isinstance(effective, dict)
        ):
            ok_cred, err_cred = check_required_categories(
                ['credential:use'],
                effective,
                tool_name='agent_api_key_placeholder',
                tool_args={'api_key': '{{credential:%s}}' % key_name},
                description="Resolve the {{credential:<name>}} placeholder in the agent api_key",
                event_bus=event_bus,
                session_id=self.session_id or '',
                is_worker_context=bool(getattr(self.config, 'worker_mode', False)),
                workspace_id=ws_id or '',
            )
        else:
            ok_cred = False
            err_cred = (
                "Permission denied: Resolving the agent api_key credential "
                "placeholder requires credential:use, but the security gate is "
                "unavailable, so credential injection is refused."
            )
        if not ok_cred:
            log('WARNING', 'core.credentials',
                f"credential:use denied for the api_key placeholder '{key_name}': {err_cred}")
            from agent.credentials import CredentialError
            raise CredentialError(err_cred)

        injector = CredentialInjector(ws_id)
        
        try:
            resolved = injector.resolve(key_name)
        except Exception as e:
            from agent.logging import log
            log('WARNING', 'credential', f"Failed to resolve credential '{key_name}': {e}")
            from agent.credentials import CredentialError
            raise CredentialError(f"Failed to resolve credential '{key_name}': {e}") from e
        
        config.api_key = resolved

        # Audit trail: one CREDENTIAL_USE event per resolved credential name.
        # Names only -- the value is never placed on the bus.
        try:
            from agent.events import create_event, EventType
            if event_bus is not None:
                event_bus.publish(
                    create_event(
                        EventType.CREDENTIAL_USE,
                        {
                            'credential_name': key_name,
                            'tool_name': 'agent_api_key_placeholder',
                            'session_id': self.session_id,
                        },
                        source='agent_core',
                        session_id=self.session_id or None,
                    )
                )
        except Exception as exc:
            log('ERROR', 'core.credentials',
                "Credential audit event failed for the api_key placeholder '%s': %s", key_name, exc)

    def restart(self, new_config: AgentConfig) -> bool:
        """
        Restart the agent with a new configuration while preserving conversation history.

        Closes old LLM client and tool executor, then re-initialises
        everything from the new config. Preserves conversation history,
        logger, token counts, and system event logger.

        Args:
            new_config: New AgentConfig to apply.

        Returns:
            True on success, False on error.
        """
        log('DEBUG', 'core.agent', f'restart: new_config provider={new_config.provider_type}, model={new_config.model}')
        # Save old references BEFORE closing, so we can restore on failure
        old_logger = self.logger
        old_system_event_logger = getattr(self, 'system_event_logger', None)
        old_config = getattr(self, 'config', None)
        old_llm_client = getattr(self, 'llm_client', None)
        old_tool_executor = getattr(self, 'tool_executor', None)
        # Capture event bus from old executor before closing
        old_event_bus = old_tool_executor._event_bus if old_tool_executor else None

        try:
            # Preserve conversation and token state BEFORE closing
            current_conversation = self.conversation.copy()
            token_counts = self._token_counts.copy()

            # Close old resources
            if old_llm_client is not None:
                old_llm_client.close()
            if old_tool_executor is not None:
                old_tool_executor.close()

            # Reset execution state
            self.state.set_execution_state(ExecutionState.READY)
            self._next_query_queue = queue.Queue()
            self._paused = False
            self._pause_requested = False
            self._should_reset = False
            self._pause_nudge_sent = False

            # Update config reference
            self.config = new_config
            # Also update downstream config references (state picks up token thresholds etc.)
            self.state.config = new_config
            self.token_counter = TokenCounter(new_config)

            # Re-initialise LLM client and provider from new_config
            self._resolve_credential_placeholder(new_config)
            self.llm_client = LLMClient(new_config, self._session, old_logger)
            self.provider = self.llm_client.provider

            # Rebuild tool_classes and tool_definitions (gate-derived BASE,
            # re-read on restart so a revocation made in between wins)
            self.tool_classes = new_config.get_filtered_tool_classes(
                allowed_names=new_config.resolved_tool_names,
                gate_names=_gate_offered_tool_names(
                    new_config, self.session_id,
                    getattr(self._session, 'workspace_id', None),
                ),
            )
            self.tool_definitions = [model_to_openai_tool(cls) for cls in self.tool_classes]
            _cp_state_before = getattr(self, 'state', None)
            _cp_exec_state_before = getattr(getattr(self, 'tool_executor', None), 'state', None)
            log('INFO', '[CONTROL_PLANE_RESTART]', f'phase=before state_id={id(_cp_state_before) if _cp_state_before is not None else None} executor_state_id={id(_cp_exec_state_before) if _cp_exec_state_before is not None else None} same_object={_cp_exec_state_before is _cp_state_before}')
            self.tool_executor = ToolExecutor(self.tool_classes, new_config, self.state, old_logger, self.security_available, agent=self, event_bus=old_event_bus or global_event_bus, is_worker_context=new_config.worker_mode)
            _cp_state_after = getattr(self, 'state', None)
            _cp_exec_state_after = getattr(getattr(self, 'tool_executor', None), 'state', None)
            log('INFO', '[CONTROL_PLANE_RESTART]', f'phase=after state_id={id(_cp_state_after) if _cp_state_after is not None else None} executor_state_id={id(_cp_exec_state_after) if _cp_exec_state_after is not None else None} same_object={_cp_exec_state_after is _cp_state_after}')

            # Rebuild context builder
            self.context_builder = self.llm_client.create_context_builder()
            if self.context_builder:
                self.conversation_manager.context_builder = self.context_builder

            # Update runtime params
            from session.models import RuntimeParams
            self.runtime_params = RuntimeParams(
                temperature=new_config.temperature,
                top_p=None
            )

            # Restore conversation with updated system prompt
            self.conversation = self.llm_client.ensure_system_prompt(current_conversation)
            self._token_counts = token_counts

            # Restore logger and system event logger
            self.logger = old_logger
            if old_system_event_logger:
                self.system_event_logger = old_system_event_logger

            # Reset rate limiting
            self.reset_rate_limiting()

            log('DEBUG', 'core.agent', f'Agent restarted with provider={new_config.provider_type}, model={new_config.model}')
            if self.logger:
                self.logger.log_info('AGENT_RESTART', f'Configuration reloaded, provider: {self.provider}')
            return True
        except Exception as e:
            log('ERROR', 'core.agent', f'Failed to restart agent: {e}')
            self._last_config_error = str(e)
            # Restore old LLM client so agent isn't left in a broken state
            if old_config is not None and old_logger is not None:
                try:
                    self._resolve_credential_placeholder(old_config)
                    self.llm_client = LLMClient(old_config, self._session, old_logger)
                    self.provider = self.llm_client.provider
                except Exception as restore_error:
                    log('CRITICAL', 'core.agent', f'Failed to restore old LLM client after restart failure: {restore_error}')
            else:
                self.llm_client = None
                self.provider = None
            # Restore config to previous value
            self.config = old_config
            return False

    @property
    def session(self):
        """Return the session object."""
        return self._session

    @session.setter
    def session(self, value):
        self._session = value
        if self.llm_client:
            self.llm_client.session = value
        if hasattr(self, 'context_builder') and self.context_builder is not None and hasattr(self.context_builder, 'session'):
            self.context_builder.session = value
        elif value is not None and hasattr(self, 'llm_client') and (self.llm_client is not None):
            self.context_builder = self.llm_client.create_context_builder()
            log('DEBUG', 'core.context_builder', f'Session setter: cb created, is None={self.context_builder is None}')
            if hasattr(self, 'conversation_manager') and self.conversation_manager is not None:
                self.conversation_manager.context_builder = self.context_builder
        if hasattr(self, 'conversation_manager') and self.conversation_manager is not None:
            self.conversation_manager.session = value

    @property
    def conversation(self):
        """Single source of truth for conversation data.
        
        Returns:
            When session exists: session.user_history
            When no session: internal _conversation list
        """
        if self._session is not None:
            return self._session.user_history
        return self._conversation

    @conversation.setter
    def conversation(self, value):
        """Control how conversation is replaced.

        When session exists: replaces contents of session.user_history in-place,
        updates session.updated_at, and invalidates HistoryProvider cache.

        When no session: assigns to _conversation.
        """
        if self._session is not None:
            log('DEBUG', 'core.agent', f'conversation setter: replacing session.user_history with {len(value)} messages')
            self._session.user_history[:] = value
            self._session.updated_at = datetime.now()
            self._session._on_conversation_changed()
            if hasattr(self, 'context_builder') and self.context_builder is not None and hasattr(self.context_builder, '_cached_context'):
                self.context_builder._cached_context = None
        else:
            self._conversation = value

    def _initialize_session_state(self):
        """Initialize session state based on existing history."""
        if self.session is not None:
            if len(self.session.user_history) > 0:
                events = self.state.set_session_state(SessionState.CONTINUING)
                for event in events:
                    list(self._handle_state_event(event))
        elif self.conversation is not None and len(self.conversation) > 0:
            events = self.state.set_session_state(SessionState.CONTINUING)
            for event in events:
                list(self._handle_state_event(event))

    def _handle_state_event(self, event):
        """Process a state event (e.g., token warning, turn warning).

        Events are dictionaries with 'type' field.
        For warning events, inject warning message into conversation.
        """
        if event.get('type') == 'token_warning':
            if self.logger:
                pass
            self._add_conversation_data_to_event(event)
            yield event
        elif event.get('type') == 'turn_warning':
            if self.logger:
                log('DEBUG', 'core.token', f'Turn warning event: {event.get("warning_message", "")}')
            self._add_conversation_data_to_event(event)
            yield event
        elif event.get('type') == 'execution_state_change':
            old_state = event.get('old_state')
            new_state = event.get('new_state')
            if self.logger:
                log('DEBUG', 'core.agent', f'Execution state change: {old_state} -> {new_state}')
            self._add_conversation_data_to_event(event)
            yield event
        elif event.get('type') == 'session_state_change':
            old_state = event.get('old_state')
            new_state = event.get('new_state')
            if self.logger:
                log('DEBUG', 'core.agent', f'Session state change: {old_state} -> {new_state}')
            self._add_conversation_data_to_event(event)
            yield event
        elif event.get('type') == 'token_recovery':
            if self.logger:
                log('DEBUG', 'core.token', f'Token recovery event: {event.get("recovery_message", "")}')
            self._add_conversation_data_to_event(event)
            yield event
        elif event.get('type') == 'context_summarized':
            if self.logger:
                log('DEBUG', 'core.token', 'Context summarized event after summarization')
            self._add_conversation_data_to_event(event)
            yield event
        elif event.get('type') == 'context_cleared':
            if self.logger:
                log('DEBUG', 'core.token', 'Context cleared event after summarization')
            self._add_conversation_data_to_event(event)
            yield event
    def _update_conversation_token_estimate(self):
        """Update current_conversation_tokens by estimating tokens for runtime context."""
        if self.session is not None:
            needs_update = False
            if not hasattr(self, 'context_builder') or self.context_builder is None:
                needs_update = True
            if needs_update:
                if hasattr(self, 'llm_client') and self.llm_client is not None:
                    self.llm_client.session = self.session
                    self.context_builder = self.llm_client.create_context_builder()
                    if self.context_builder and hasattr(self, 'conversation_manager') and (self.conversation_manager is not None):
                        self.conversation_manager.context_builder = self.context_builder
        if not hasattr(self, 'context_builder') or self.context_builder is None:
            runtime_context = self.conversation
        elif hasattr(self.context_builder, 'get_context_for_llm'):
            runtime_context = self.context_builder.get_context_for_llm()
        else:
            runtime_context = self.context_builder.build(self.conversation)
        original_len = len(runtime_context)
        runtime_context = ContextBuilder._cleanup_orphaned_tool_messages(runtime_context)
        estimated_tokens = 0
        for msg in runtime_context:
            estimated_tokens += self.token_counter.estimate_tokens(msg)
        self.state.current_conversation_tokens = estimated_tokens
        cleaned = original_len - len(runtime_context)
        cb_status = hasattr(self, 'context_builder') and self.context_builder is not None
        token_limit = getattr(getattr(self, 'context_builder', None), 'token_limit', None) if cb_status else None
        log('DEBUG', 'core.token', f'Token estimate: {estimated_tokens} tokens ({len(runtime_context)}/{len(self.conversation)} msgs, cleaned={cleaned}, cb={cb_status}, limit={token_limit})')

    def _add_to_conversation(self, message):
        """Add a message via conversation_manager (ensures cache invalidation)."""

        updated = self.conversation_manager.add_message(message, self.conversation)
        self.conversation = updated
        # Validation: flag consistency check
        role = message.get('role', '')
        content = message.get('content', '')
        is_sys_notif = message.get('is_system_notification', False)
        content_preview = content[:100]
        if is_system_notice_text(content):
            if is_sys_notif is not True:
                log('WARNING', 'core.validation', 'Flag inconsistency detected', {
                    'reason': 'missing is_system_notification flag',
                    'role': role,
                    'content_preview': content_preview,
                })
        else:
            if is_sys_notif is True:
                log('WARNING', 'core.validation', 'Flag inconsistency detected', {
                    'reason': 'unexpected is_system_notification flag',
                    'role': role,
                    'content_preview': content_preview,
                })
        if hasattr(self, 'context_builder') and self.context_builder is not None:
            if hasattr(self.context_builder, '_cached_context'):
                self.context_builder._cached_context = None

    def _estimate_tokens(self, message):
        """Estimate tokens for a message."""
        return self.token_counter.estimate_tokens(message)

    def _update_tokens_after_tool(self, tool_tokens=None):
        """Update token count after a tool result and inject any warnings.

        This is a regular function (not a generator) so it executes immediately.
        Unlike the old generator version, it consumes warning events from
        update_token_state() and injects them as [SYSTEM NOTIFICATION] messages.

        Args:
            tool_tokens: Optional estimated token count for tool result to add.
        """
        if tool_tokens is not None:
            self.state.current_conversation_tokens += tool_tokens
            log('DEBUG', 'core.token', f'Tool result: +{tool_tokens} tokens, total={self.state.current_conversation_tokens}')

        # Process any warnings or state changes from the token update
        for event in self.state.update_token_state(self.state.current_conversation_tokens):
            if event['type'] == 'token_warning':
                # Buffer the warning instead of injecting immediately — it will be flushed
                # after turn_transaction.commit() so it lands in correct chronological order.
                warning_msg = Message(role='user', content=f'[SYSTEM NOTIFICATION] {event.get("warning_message", event.get("message", event.get("warning", "")))}', is_system_notification=True, metadata={'warning_id': str(uuid.uuid4())})
                self._pending_warnings.append(warning_msg)
                # Also buffer the raw event for yielding to event stream subscribers
                self._add_conversation_data_to_event(event)
                self._pending_warning_events.append(event)
                log('DEBUG', 'core.token', f"warning buffered: state={self.state.token_state.value if hasattr(self.state, 'token_state') else 'N/A'}, count={len(self._pending_warnings)}")
                log('DEBUG', '**pipeline.warning**', f"Warning buffered in _update_tokens_after_tool: state={self.state.token_state.value if hasattr(self.state, 'token_state') else 'N/A'}, count={len(self._pending_warnings)}")
            elif event['type'] == 'token_recovery':
                # Buffer the raw event for yielding to event stream subscribers
                self._add_conversation_data_to_event(event)
                self._pending_warning_events.append(event)
                log('DEBUG', '**pipeline.warning**', f"Recovery buffered in _update_tokens_after_tool: token_state={self.state.token_state.value if hasattr(self.state, 'token_state') else 'N/A'}")
    @property
    def total_input_tokens(self):
        if self.session is not None:
            return self.session.total_input_tokens
        return self._token_counts['input']

    @total_input_tokens.setter
    def total_input_tokens(self, value):
        if self.session is not None:
            self.session.total_input_tokens = value
        self._token_counts['input'] = value

    @property
    def total_output_tokens(self):
        if self.session is not None:
            return self.session.total_output_tokens
        return self._token_counts['output']

    @total_output_tokens.setter
    def total_output_tokens(self, value):
        if self.session is not None:
            self.session.total_output_tokens = value
        self._token_counts['output'] = value

    def _get_conversation_data_for_event(self) -> Dict[str, Any]:
        """
        Get conversation data for events with version tracking.
        Returns dict with conversation metadata for version tracking.
        """
        if self.session is not None:
            base_data = {'conversation_version': self.session.conversation_version, 'conversation_hash': self.session.conversation_hash}
        else:
            import hashlib
            from session.utils import normalize_conversation_for_hash
            conv_str = normalize_conversation_for_hash(self.conversation)
            version_hash = hashlib.md5(conv_str.encode()).hexdigest()[:8]
            version = int(version_hash, 16) if version_hash else 0
            base_data = {'conversation_version': version, 'conversation_hash': version_hash}
        conversation_id = self.session_id if self.session_id else base_data.get('conversation_hash', '')
        conversation_timestamp = getattr(self, '_conversation_start_time', time.time())
        conversation_tokens = self.state.current_conversation_tokens
        conversation_turns = self.state.current_turn
        return {**base_data, 'conversation_id': conversation_id, 'conversation_timestamp': conversation_timestamp, 'conversation_tokens': conversation_tokens, 'conversation_turns': conversation_turns}

    def _add_conversation_data_to_event(self, event: Dict[str, Any]) -> None:
        """Add conversation version and history to event."""
        current_time = time.time()
        event['created_at'] = current_time
        if 'timestamp' not in event:
            event['timestamp'] = current_time
        if self.session:
            event['seq'] = self.session._get_next_seq()
        conv_data = self._get_conversation_data_for_event()
        event.update(conv_data)

    def _create_token_update_event(self) -> dict:
        """Create token update event."""
        event = {'type': 'token_update', 'context_length': self.state.current_conversation_tokens, 'total_input': self.total_input_tokens, 'total_output': self.total_output_tokens}
        self._add_conversation_data_to_event(event)
        return event

    def reset_rate_limiting(self):
        """Reset rate limiting state."""
        self.rate_limit_delay = 1.0
        self.rate_limit_count = 0
        self.rate_limit_active = False

    def enter_reading_mode(self, reason: str = 'pause') -> bool:
        """Put the agent into reading mode: it concludes, it does not act.

        This is what the Pause button calls. It does NOT stop, truncate or
        interrupt the running turn -- the turn concludes itself. The turn
        thread's pause checkpoint (see _apply_pause_reading_mode) notices the
        restriction and nudges the model to wrap up with a Respond, and every
        further tool call is refused by the executor, because
        AgentState.get_allowed_tools() narrows the allow-list to ['Respond']
        for the 'pause' reason. So the agent stops taking actions without the
        turn being cut short.

        CROSS-THREAD BOUNDARY: this runs on the bridge thread (Pause button)
        or a worker's manager thread -- never on the agent's turn thread. It
        therefore performs single atomic assignments only: the state
        restriction plus the _pause_requested flag that makes the turn
        thread's checkpoint fire. NO Message is constructed or appended here;
        all message construction happens on the turn thread inside
        _apply_pause_reading_mode().

        Returns whatever AgentState.restrict() returned: True only when this
        call changed the restriction, False when 'pause' was already in force.
        """
        changed = self.state.restrict(reason)
        log('INFO', '[CONTROL_PLANE_PAUSE]', f'event=enter_reading_mode reason={reason} session_id={self.session_id} state_id={id(self.state)}')
        self._pause_requested = True
        # The single WRITER of the pause epoch (see should_pause_stream).  Unlike
        # the assignments above, this is a read-modify-write and NOT atomic --
        # and it does not need to be: the reader captures the epoch once per
        # QUERY and re-baselines it at the wind-down grant, and it only ever
        # tests the counter for INEQUALITY, so it just has to stay monotonic.  A
        # lost increment (two presses interleaving so one update is overwritten)
        # collapses two presses into one, and that single bump still fires the
        # pause; the residual risk is a missed second notification, never a
        # pause that fails to fire.
        self._pause_epoch += 1
        record("reading_mode_enter", reason=reason,
               actor=_reading_mode_actor(),
               session_id=getattr(self, 'session_id', None),
               workspace_id=getattr(getattr(self, '_session', None), 'workspace_id', None),
               outcome="applied" if changed else "noop",
               root=root_here())
        pause_debug(f'enter_reading_mode({reason!r}) -> changed={changed} epoch={self._pause_epoch}')
        return changed

    def leave_reading_mode(self, reason: str = 'pause') -> bool:
        """Take the agent out of reading mode.

        CROSS-THREAD BOUNDARY: same rule as enter_reading_mode() -- flags and
        state attributes only, no message construction, no turn interaction.

        The clear is OWNER-SCOPED: with the default reason='pause' only a
        pause-owned restriction is released, so resuming a paused session can
        never wipe a 'token'/'timeout'/'turn' restriction owned by the
        monitors. Pass reason=None for the owner-agnostic clear.

        Returns True only when this call actually released the restriction.
        """
        prior_reason = getattr(self.state, 'restriction_reason', None)
        # EXPLICIT ids, not the ambient scope: the release runs on whichever
        # thread called resume(), and a ContextVar does not cross a thread
        # boundary (see agent/control_ledger.py) -- on such a thread the
        # restriction_release line was DROPPED fail-closed, no workspace_id.
        _workspace_id = getattr(getattr(self, '_session', None), 'workspace_id', None)
        _session_id = getattr(self, 'session_id', None)
        _actor = _reading_mode_actor()
        released = self.state.clear_restriction(reason,
                                                workspace_id=_workspace_id,
                                                session_id=_session_id,
                                                actor=_actor)
        if released:
            self._pause_requested = False
            self._pause_nudge_sent = False
            # The wind-down grant is over the moment the pause is released.
            self._pause_winddown = False
            self._pause_winddown_turns = 0
            # RESUME NOTICE (symmetric with the pause nudge): the model was
            # told "tool calls are refused, the session stays paused until it
            # is resumed".  Without the matching notice on the way OUT it stays
            # latched in that state.  Flag only -- no Message is built here
            # (see the cross-thread rule above); the turn thread materialises
            # it once via _apply_resume_notice().  Guarded on prior_reason so
            # an owner-agnostic clear that released a 'token'/'timeout'/'turn'
            # restriction never claims a pause was lifted.
            if prior_reason == 'pause':
                self._resume_notice_pending = True
        record("reading_mode_leave", reason=reason,
               actor=_actor,
               session_id=_session_id,
               workspace_id=_workspace_id,
               outcome="applied" if released else "noop",
               root=root_here())
        pause_debug(f'leave_reading_mode({reason!r}) -> released={released}')
        return released

    def _apply_pause_reading_mode(self, tool_calls=None) -> None:
        """Reading-mode checkpoint: nudge the model to conclude, never halt.

        Runs ON THE TURN THREAD, after the LLM response has been received and
        before the pending tool calls execute. When the active restriction is
        owned by 'pause' it buffers at most one [System Notice: ...] message
        asking the model to summarise and reply with Respond, then consumes
        the pause request.

        Delivery: the nudge is pushed onto _pending_warnings -- the very same
        buffer the token/timeout/turn monitors use -- which the tool-execution
        branch flushes after turn_transaction.commit(). The nudge therefore
        lands in user_history AFTER the tool results and is part of the
        messages the NEXT LLM iteration reads.

        It deliberately does none of the following: no early return, no state
        transition to PAUSING, no halt flag, no truncation of the turn, and no
        hand-rejection of the pending tool calls (the executor refuses them
        because of the restriction -- one rejection path, not two).

        A restriction owned by anything other than 'pause' makes this a no-op:
        the monitors own those and inject their own warnings.
        """
        if getattr(self.state, 'restriction_reason', None) != 'pause':
            return
        if not self._pause_nudge_sent and tool_calls:
            nudge = make_system_notice(
                PAUSE_NOTICE_TEXT,
                kind='pause_nudge',
                pause_nudge=True,
            )
            self._pending_warnings.append(nudge)
            self._pause_nudge_sent = True
            log('DEBUG', 'core.pause', 'PAUSE CHECKPOINT [2] after_llm: reading-mode nudge buffered')
        # Reading mode is in force, so there is nothing left to pause: consume
        # the request. The turn keeps running and concludes with a Respond.
        if self._pause_requested:
            pause_debug('Consuming _pause_requested: reading mode is in force')
            self._pause_requested = False

    def _apply_resume_notice(self) -> None:
        """Emit the one-shot resume notice, mirroring the pause nudge.

        Runs ON THE TURN THREAD, before the next LLM call -- the exact
        counterpart of _apply_pause_reading_mode().  leave_reading_mode()
        arms ``_resume_notice_pending`` from whatever thread performs the
        resume; this method is the only place a Message is constructed, so
        the cross-thread contract on enter/leave_reading_mode() holds.

        Delivered straight to history rather than via _pending_warnings:
        every _pending_warnings flush site sits AFTER the LLM call, so a
        notice buffered there would not be in the messages the model reads
        on the first call after the resume -- which is the whole point.
        The stop-notice path writes to history the same way.

        Once per resume: the flag is cleared before the message is built, so
        a second resume would have to arm it again, and calling resume twice
        does not (leave_reading_mode() returns False the second time because
        nothing is left to release).

        It is a no-op when nothing is armed, which is the never-paused case.
        """
        if not getattr(self, '_resume_notice_pending', False):
            return
        self._resume_notice_pending = False
        notice = make_system_notice(
            'You are resumed. The pause is lifted. Tool calls are allowed.',
            kind='resume_notice',
            resume_notice=True,
        )
        self._add_to_conversation(notice)
        log('DEBUG', 'core.pause', 'RESUME NOTICE: pause lifted, resume notice written to history')

    def request_pause(self):
        """Request pause at the next atomic turn boundary.

        Kept as a thin alias of enter_reading_mode() for existing callers
        (tools/workspace/worker_thread.py, web_ui/backend/bridge.py). See
        enter_reading_mode() for the actual semantics.
        """
        pause_debug(f'request_pause -> enter_reading_mode(pause)')
        return self.enter_reading_mode('pause')

    def process_query(self, query, images=None):
        """Process a user query, appending it to conversation and running the agent.
        Yields events as dicts.

        ``images`` is an optional list of image METADATA dicts
        (``id``/``media_type``/``width``/``height``); the bytes stay in
        the process-wide image store, so only the ids travel with the message.
        """
        # PHASE 2.1a: a new operator turn un-pauses the session.  Drop any
        # stranded main-pause marker here so join/wait_for_job stop reporting
        # "paused" for a pause that ended turns ago (see the helper).
        _discard_session_main_pause(
            self.session_id,
            worker_mode=bool(getattr(self.config, 'worker_mode', False)),
        )
        # ... and the operator's worker-scope pause, which is a sibling latch
        # (not a subset): the operator may pause workers WITHOUT pausing the
        # main agent, so it is released here in its own right (see the helper).
        _discard_manual_only_worker_pause(
            self.session_id,
            worker_mode=bool(getattr(self.config, 'worker_mode', False)),
        )
        self._emergency_retries = 0
        # Per-query guard: at most ONE context-overflow prune + retry per turn,
        # so a provider that keeps rejecting the (already pruned) prompt cannot
        # spin the turn loop; the second context error is terminal.
        self._context_overflow_pruned = False
        final_pending = False
        # TURN-END RECORD: these are LOCALS (not attributes) so nothing from an
        # earlier query can leak into this one, and the ONE publish lives in the
        # ``finally`` at the bottom of this method -- so every exit path,
        # including a consumer that closes this generator, records exactly one
        # termination reason (see ``_record_turn_end``).
        _turn_end_started_at = time.time()
        _turn_end_reason = None
        _turn_end_stop_signal = None
        # TURN CANCELLATION: this thread is about to run a turn, so it needs a
        # token of its own.  Bind a FRESH event for the whole turn (binding also
        # drops any stale reason, so the turn starts clear) and publish it on the
        # agent, because the Stop button runs on the BRIDGE thread and needs a
        # handle it can set.  Polling sites (container exec waits, sleep) only
        # ever read this thread's binding.
        _turn_cancel = threading.Event()
        try:
            from tools.cancellation import bind_turn_cancel
            bind_turn_cancel(_turn_cancel)
        except Exception as _cancel_exc:  # pragma: no cover - import guard
            log('WARNING', 'core.agent',
                f'process_query: turn-cancel binding unavailable: {_cancel_exc}')
        self._turn_cancel_event = _turn_cancel
        try:
            log('DEBUG', 'core.agent', f'process_query: query="{query[:80]}..." turn_display={self._display_turn}')

            # Add query to conversation FIRST so it's never lost, even on config failure
            user_msg = {'role': 'user', 'content': query, 'images': images or []}
            # The image store is process-wide and content-addressed, so the
            # per-session collector (agent.core.image_gc) can only know what
            # this session owns if the turn registers it.  This is the one
            # place a turn's images join the conversation, whatever transport
            # queued the query.
            from agent.core import image_gc
            image_gc.track_images(
                self.session_id,
                images,
                getattr(getattr(self, '_session', None), 'workspace_id', None),
            )
            self._add_to_conversation(user_msg)
            estimated_tokens = self._estimate_tokens(user_msg)
            self.state.current_conversation_tokens += estimated_tokens
            log('DEBUG', '**pipeline.token_update**', f"Token update after user query: tokens={self.state.current_conversation_tokens}, input={self.total_input_tokens}, output={self.total_output_tokens}")
            yield self._create_token_update_event()
            self._display_turn = getattr(self, '_display_turn', 0) + 1
            log('DEBUG', 'core.agent', f"User query added: turn={self._display_turn}")
    
            # Apply any pending configuration update BEFORE yielding user_query,
            # so the [SYSTEM NOTIFICATION] is already in user_history when the
            # bridge syncs the conversation for the frontend.
            config_applied = self._apply_pending_config()
    
            if not config_applied:
                error_detail = self._last_config_error or 'Unknown error'
                log('ERROR', 'core.agent', f'Configuration update failed: {error_detail}')
    
                # Add a visible system notification to the conversation
                error_message = (
                    '[SYSTEM NOTIFICATION] Configuration change failed: '
                    f'{error_detail}. '
                    'The previous configuration remains active. '
                    'Please fix the settings and retry.'
                )
                notif_msg = Message(role='user', content=error_message, is_system_notification=True)
                self._add_to_conversation(notif_msg)
    
                _turn_end_reason = 'invalid_config'
                event_dict = {
                    'type': 'error',
                    'error_type': 'invalid_config',
                    'stop_reason': 'error',
                    'message': error_detail,
                    'turn': self._display_turn,
                }
                self._add_conversation_data_to_event(event_dict)
                yield event_dict
                return
    
            # Now yield user_query — the bridge syncs the conversation, and any
            # config-change notification from _apply_pending_config is already visible.
            event_dict = {'type': 'user_query', 'content': query, 'turn': self._display_turn}
            self._add_conversation_data_to_event(event_dict)
            if 'timestamp' not in event_dict:
                event_dict['timestamp'] = event_dict.get('created_at', time.time())
            yield event_dict
    
            pause_debug(f"process_query called with query: '{query[:50]}...'")
            pause_debug(f'Current execution state: {self.state.execution_state}')
            pause_debug(f'Conversation length after adding query: {len(self.conversation)}')
            pause_debug(f'context_builder exists: {self.context_builder is not None}')
            if self.context_builder and hasattr(self.context_builder, 'session'):
                pause_debug(f'context_builder.session: {self.context_builder.session}')
                if self.context_builder.session:
                    pause_debug(f'context_builder.session.session_id: {self.context_builder.session.session_id}')
            pause_debug(f'agent.session: {self.session}')
            if self.session:
                pause_debug(f'agent.session.session_id: {self.session.session_id}')
            self.conversation = self.llm_client.ensure_system_prompt(self.conversation)
            pause_debug(f'Clearing _pause_requested (was {self._pause_requested})')
            self._pause_requested = False
            self._pause_nudge_sent = False
            self._stop_notice_sent = False
            # One report turn per QUERY: the grant is re-armed here, so a second
            # halt in the same query cannot spend a second one.
            self._report_turn_granted = False
            self._report_required_detail = None
            # Per-QUERY capture: a pause already in force now is part of this
            # turn's baseline, so only a pause that lands DURING the turn can
            # cut its stream (should_pause_stream).
            self._turn_pause_epoch = self._pause_epoch
            # The wind-down grant is scoped to a single query.
            self._pause_winddown = False
            self._pause_winddown_turns = 0
            # A resume that happened while the session was IDLE delivers its
            # notice here, at the start of the next turn.
            self._apply_resume_notice()
            current_exec_state = self.state.execution_state
            if current_exec_state == ExecutionState.RUNNING:
                log('WARNING', 'core.agent', f'process_query called while already in RUNNING state')
                if self.logger:
                    self.logger.log_error('EXECUTION_STATE', 'process_query called while already RUNNING')
            elif current_exec_state == ExecutionState.READY:
                events = self.state.set_execution_state(ExecutionState.RUNNING)
                for event in events:
                    for yielded_event in self._handle_state_event(event):
                        yield yielded_event
            else:
                events = self.state.set_execution_state(ExecutionState.RUNNING)
                for event in events:
                    for yielded_event in self._handle_state_event(event):
                        yield yielded_event
            if self.logger:
                config_data = {'model': self.config.model, 'temperature': self.config.temperature, 'max_turns': self.config.max_turns}
                self.logger.log_agent_start(query, config_data)
                self.logger.log_system_resources()
            prev_conversation_len = len(self.conversation)
            last_input_tokens = 0
            last_output_tokens = 0
            # Initialize time monitoring at start of agent execution
            self.state.time_start = time.time()
            # max_turns is a per-query limit: read fresh at loop entry so a
            # mailbox config update (Agent.request_config_update / hot-swap)
            # is honored on the next query. Mid-loop changes do not extend
            # the already-computed range.
            for turn in range(self.config.max_turns):
                turn_start_time = time.time()
                log('DEBUG', 'core.agent', f'process_query: starting turn {turn}/{self.config.max_turns}, conversation length={len(self.conversation)}')
                # A resume that lands WHILE this turn is running delivers its
                # notice at the top of the next iteration, before messages are
                # built, so the model reads it on this turn's next LLM call.
                self._apply_resume_notice()

                # A halt that OWED a report re-enters here: its notice is delivered at
                # the top of the iteration, BEFORE messages are built, so the report
                # generation is the first thing that reads it.  Consuming the detail
                # here is what makes the grant one-shot.
                report_turn = self._report_required_detail is not None
                if report_turn:
                    _report_detail = self._report_required_detail
                    self._report_required_detail = None
                    self._add_to_conversation(make_system_notice(
                        _report_detail,
                        kind='report_required',
                    ))

                if self.logger:
                    self.logger.log_turn_start(turn)
                    if turn % 5 == 0:
                        self.logger.log_system_resources()
                log('DEBUG', 'core.pause', 'PAUSE CHECKPOINT [1] turn_start')
                _winddown = (getattr(self, '_pause_winddown', False)
                             and getattr(self.state, 'restriction_reason', None) == 'pause')
                if _winddown:
                    log('DEBUG', 'core.pause', 'PAUSE CHECKPOINT [1] turn_start: waved through -- pause wind-down in progress, stop_check suppressed so the model can write its summary')
                    # Consume the grant: it buys THIS turn only.  If the model
                    # spends it without answering, the next turn_start takes
                    # the normal stop path (clean terminal), never a second
                    # wave-through.
                    self._pause_winddown = False
                # Keep the stop_check RETURN VALUE: it names WHY the turn is
                # ending ('PAUSED' for a pause, ``True`` for a stop), and
                # discarding it made a pause report stop_reason 'stopped'.
                _stop_signal = self.stop_check() if not _winddown and self.stop_check else None
                if _stop_signal:
                    log('DEBUG', 'core.pause', 'PAUSE CHECKPOINT [1] turn_start: DETECTED')
                    _end_reason = 'paused' if _stop_signal == 'PAUSED' else 'stopped'
                    _turn_end_reason = 'stopped_at_turn_start'
                    _turn_end_stop_signal = _stop_signal
                    events = self.state.set_execution_state(ExecutionState.PAUSING)
                    for event in events:
                        for yielded_event in self._handle_state_event(event):
                            yield yielded_event
                    if self.logger:
                        self.logger.log_stop_signal()
                        self.logger.log_system_resources()
                        self.logger.log_agent_end('stopped', 'Stop signal received')
                        self.logger.close()
                    stopped_event = {'type': 'stopped', 'stop_reason': _end_reason, 'turn': self._display_turn, 'context_length': self.state.current_conversation_tokens, 'usage': {'input': last_input_tokens, 'output': last_output_tokens, 'total_input': self.total_input_tokens, 'total_output': self.total_output_tokens}}
                    self._add_conversation_data_to_event(stopped_event)
                    yield stopped_event
                    return
                # Time monitoring
                if self.state.time_start is not None:
                    elapsed = time.time() - self.state.time_start
                    time_events = self.state.update_time_state(elapsed)
                    for event in time_events:
                        if event['type'] == 'time_warning':
                            warning_msg = Message(
                                role='user',
                                content='[SYSTEM NOTIFICATION] ' + event.get('message', event.get('warning_message', '')),
                                is_system_notification=True
                            )
                            self._add_to_conversation(warning_msg)
                            log('DEBUG', '**pipeline.token_update**', f"Token update after time_warning: tokens={self.state.current_conversation_tokens}")
                            yield self._create_token_update_event()
                            # If time is critical, log it but don't stop — soft restriction
                            if self.state.time_state == TimeState.CRITICAL:
                                log('WARNING', 'core.agent', f'Time critical: soft restriction applied after {elapsed:.1f}s')
                                if self.logger:
                                    self.logger.log_agent_end('timeout', f'Agent execution timed out after {elapsed:.1f}s')
                        event_dict = {'type': event['type'], 'message': event.get('message', event.get('warning_message', '')), 'elapsed_seconds': event.get('elapsed_seconds', elapsed), 'turn': self._display_turn, 'context_length': self.state.current_conversation_tokens, 'usage': {'input': last_input_tokens, 'output': last_output_tokens, 'total_input': self.total_input_tokens, 'total_output': self.total_output_tokens}}
                        self._add_conversation_data_to_event(event_dict)
                        yield event_dict
    
                turn_events = self.state.update_turn_state(turn)
                for event in turn_events:
                    if event['type'] == 'turn_warning':
                        warning_msg = Message(role='user', content='[SYSTEM NOTIFICATION] ' + event.get('warning_message', event.get('message', event.get('warning', ''))), is_system_notification=True)
                        self._add_to_conversation(warning_msg)
                        log('DEBUG', '**pipeline.token_update**', f"Token update after turn_warning: tokens={self.state.current_conversation_tokens}")
                        yield self._create_token_update_event()
                    event_dict = {'type': event['type'], 'message': event.get('warning_message', event.get('message', event.get('warning', ''))), 'turn_count': event.get('turn_count', turn), 'turn': self._display_turn, 'context_length': self.state.current_conversation_tokens, 'usage': {'input': last_input_tokens, 'output': last_output_tokens, 'total_input': self.total_input_tokens, 'total_output': self.total_output_tokens}}
                    self._add_conversation_data_to_event(event_dict)
                    yield event_dict
                # Don't recalculate full estimate here - truth-based current_conversation_tokens
                # is maintained by LLM prompt_tokens + estimated additions for new content
                log('DEBUG', '**pipeline.token_update**', f"Token update after turn state: tokens={self.state.current_conversation_tokens}, turn={self._display_turn}")
                yield self._create_token_update_event()
                token_events = self.state.update_token_state(self.state.current_conversation_tokens)
                for event in token_events:
                    if event['type'] == 'token_warning':
                        warning_msg = Message(role='user', content='[SYSTEM NOTIFICATION] ' + event.get('warning_message', event.get('message', event.get('warning', ''))), is_system_notification=True, metadata={'warning_id': str(uuid.uuid4())})
                        self._add_to_conversation(warning_msg)
                        log('DEBUG', '**pipeline.token_update**', f"Token update after token_warning: tokens={self.state.current_conversation_tokens}")
                        yield self._create_token_update_event()
                    # Yield the original event (not reconstructed) to preserve all fields
                    self._add_conversation_data_to_event(event)
                    yield event
                for msg in self.conversation:
                    if msg.get('role') == 'assistant' and 'tool_calls' in msg:
                        if msg.get('reasoning_content') is None:
                            msg['reasoning_content'] = ''
                if self.logger and hasattr(self.logger, 'py_logger'):
                    system_msgs = [msg for msg in self.conversation if msg.get('role') == 'system']
                    log('INFO', 'core.agent', f'[CONVERSATION] Total messages: {len(self.conversation)}, system messages: {len(system_msgs)}')
                self.debug_context.debug_context('before_build', context_builder=self.context_builder)
                if hasattr(self, 'context_builder') and self.context_builder is not None:
                    messages = self.context_builder.build(self.conversation)
                else:
                    messages = self.conversation
                self.debug_context.debug_context('after_build', messages=messages, context_builder=self.context_builder)
                pause_debug(f'Messages being sent to LLM ({len(messages)}):')
                for i, msg in enumerate(messages):
                    role = msg.get('role', 'unknown')
                    content_preview = str(msg.get('content', ''))[:100]
                    pause_debug(f'  [{i}] {role}: {content_preview}...')
                original_len = len(messages)
                messages = ContextBuilder._cleanup_orphaned_tool_messages(messages)
                if len(messages) < original_len:
                    log('DEBUG', 'core.agent', f'[DEBUG_CONTEXT] Agent: cleaned {original_len - len(messages)} orphaned tool messages from final context')
                # The session addendum joins the request HERE, on every turn, and
                # only in the OUTGOING payload: ``build()`` hands back references
                # into ``session.user_history``, so composing in place would write
                # the block back into the durable record (and into compaction
                # summaries) and freeze the entry set again.  This is the ONE
                # composition site; ``ensure_system_prompt`` no longer touches the
                # addendum, so whatever the operator wrote, edited or removed is
                # what the very next query carries.
                messages = compose_addendum_into_messages(messages, self.session)
                if self.logger and hasattr(self.logger, 'py_logger'):
                    import tiktoken
                    try:
                        encoder = tiktoken.get_encoding('cl100k_base')
                    except Exception:
                        encoder = None
                    total_tokens = sum((self.token_counter.estimate_tokens(msg) for msg in messages))
                    log('INFO', 'core.agent', f'[CONTEXT] Built context: {len(messages)} messages, ~{total_tokens} tokens')
                if self.logger:
                    self.logger.log_llm_request(messages, self.tool_definitions)
                if self.rate_limit_active:
                    delay = min(self.rate_limit_delay, self.rate_limit_max_wait)
                    if delay > 0:
                        if self.logger and hasattr(self.logger, 'py_logger'):
                            log('INFO', 'core.agent', f'[RATE_LIMIT] Applying rate limit delay: {delay}s between turns')
                        # Pause-aware: a pause request ends this wait within one
                        # slice instead of holding the turn thread for `delay`.
                        _pause_aware_sleep(delay)
                if report_turn:
                    # Narrow the menu to what the executor will actually allow, so the
                    # one report turn is not spent on calls that are refused.
                    tools = self.llm_client.format_tools(self._report_turn_tool_definitions())
                else:
                    tools = self.llm_client.format_tools(self.tool_definitions)
                # EMERGENCY TRACE: dump conversation and messages before LLM call
                log('DEBUG', 'core.emergency', f'====== EMERGENCY TRACE: self.conversation ({len(self.conversation)} msgs) ======')
                for i, msg in enumerate(self.conversation):
                    role = msg.get('role', 'unknown')
                    content = msg.get('content', '')
                    preview = content[:80].replace('\n', '\\n')
                    log('DEBUG', 'core.emergency', f'  CONV[{i}] role={role}: {preview}')
                log('DEBUG', 'core.emergency', f'====== EMERGENCY TRACE: messages from build() ({len(messages)} msgs) ======')
                for i, msg in enumerate(messages):
                    role = msg.get('role', 'unknown')
                    content = msg.get('content', '')
                    preview = content[:80].replace('\n', '\\n')
                    log('DEBUG', 'core.emergency', f'  MSG[{i}] role={role}: {preview}')
                try:
                    chat_kwargs = {'temperature': self.runtime_params.temperature}
                    if self.runtime_params.top_p is not None:
                        chat_kwargs['top_p'] = self.runtime_params.top_p
                    # Reasoning effort is HOT_SWAPPABLE, so it is read from
                    # self.config here, per request: _hot_swap updates
                    # self.config but not llm_client.config, and a stale copy
                    # would silently keep sending the previous effort.  The
                    # adapter decides whether this model can take it (see
                    # reasoning_effort_applicability); the turn loop only
                    # states the intent.
                    reasoning_effort = getattr(self.config, 'reasoning_effort', None)
                    if reasoning_effort:
                        chat_kwargs['reasoning_effort'] = reasoning_effort
                    # ── Agent messages diagnostic ──────────────────────────────────
                    log('DEBUG', 'core.agent', f"[AGENT MESSAGES BEFORE API] turn={turn} len(messages)={len(messages)} "
                        f"roles={[m.get('role') for m in messages[-5:]]} "
                        f"last_user={'present' if any(m['role']=='user' for m in messages[-2:]) else 'MISSING'}")
                    log('DEBUG', 'core.pause', 'LLM CALL START')
                    llm_start_time = time.time()
                    # Token truth vs. estimate: current_conversation_tokens holds the
                    # pre-call ESTIMATE, so capture it BEFORE the stream reports
                    # provider truth or the drift log below loses its baseline.
                    previous_tokens = self.state.current_conversation_tokens
                    content = ''
                    reasoning = None
                    tool_calls = []
                    input_tokens = 0
                    output_tokens = 0
                    # Prompt-cache tokens reported with this turn's usage (0 for
                    # providers whose prompt_tokens is already cache-inclusive).
                    reported_cache_tokens = 0
                    final_pending = False
                    halted = False
                    paused_midstream = False
                    # Per-turn tool observations; empty on a tool-less turn.
                    executed_tools: list = []
                    stream_agen = self.llm_client.stream_completion(messages=messages, tools=tools if tools else None, **chat_kwargs)
                    for stream_event in _iter_stream_events(stream_agen):
                        # In-stream HARD STOP interception. A cooperative pause is
                        # still handled only by PAUSE CHECKPOINT [1] (turn_start),
                        # which returns 'PAUSED' and lets the turn finish; a hard
                        # stop is different and must truncate the answer, so it is
                        # tested here at the top of every iteration.
                        #
                        # This reuses the SAME stop_reason terminal shape as the
                        # checkpoint path (the controller already converts
                        # stop_reason into session_stop), so the 'interrupted'
                        # event below is a report of partial content, not a second
                        # stop producer.
                        #
                        # A half-parsed tool call is still never acted on: tool
                        # execution happens AFTER this loop, so a partial call can
                        # never run. Complete wire calls already received are NOT
                        # discarded, though: the halt commits them on the partial
                        # assistant message, each answered by a 'not executed'
                        # result, so the model keeps its own stated intent.
                        # Only `stop`, `timeout` and `pause` are supplied. The token
                        # ceiling must NEVER be wired in here: the ceiling is a
                        # RESTRICTION (compaction: Respond + SummarizeTool + write
                        # escape), not a halt. The turn budget is deliberately absent
                        # for the same reason in the other direction: it narrows the
                        # allow-list rather than halting, and the turn range already
                        # guarantees termination.
                        #
                        # The report turn is exempt from the `timeout` halt, for
                        # the same reason the pause wind-down gate above pins
                        # `_turn_pause_epoch`: the very halt that earned the turn
                        # must not cut its stream. A timeout is LATCHED -- a real
                        # timer stays CRITICAL -- so the turn it earned would
                        # re-halt on its own first stream event and, the grant
                        # already being spent, produce EMPTY content. The
                        # exemption is scoped to the report turn alone because
                        # `report_turn` is loop-local and recomputed on every
                        # iteration: the timeout is enforced again, unchanged,
                        # from the very next turn. This is a control with a
                        # ONE-TURN hole, not a control that stops working.
                        # `stop` is deliberately NOT exempt (a user stop is
                        # absolute) and neither is `paused` (it already has its
                        # own epoch mechanism).
                        stream_demand = compose_demand(
                            stop=self.should_halt(),
                            timeout=False if report_turn else self.should_timeout_stream(),
                            paused=self.should_pause_stream(),
                        )
                        if stream_demand.demand is Demand.STOP:
                            log('DEBUG', 'core.pause', f'[HALT] hard stop requested mid-stream (turn={turn})')
                            halted = True
                            break
                        if stream_demand.demand is Demand.PAUSE:
                            log('DEBUG', 'core.pause', f'[PAUSE] pause requested mid-stream (turn={turn})')
                            paused_midstream = True
                            break
                        # Tier 1 drain (ruling D-5): fires on EVERY stream event,
                        # including the Done and Interrupted terminals below,
                        # because it sits before the type ladder opens. Between
                        # __anext__ calls is the only window a sync loop has.
                        for _addendum_event in self._drain_addendum_queue():
                            yield _addendum_event
                        if isinstance(stream_event, TextDelta):
                            content += stream_event.text or ''
                            yield {'type': 'text_delta', 'text': stream_event.text, 'turn': self._display_turn}
                        elif isinstance(stream_event, ReasoningDelta):
                            reasoning = (reasoning or '') + (stream_event.text or '')
                            yield {'type': 'reasoning_delta', 'text': stream_event.text, 'turn': self._display_turn}
                        elif isinstance(stream_event, ToolCallComplete):
                            canonical = stream_event.tool_call
                            raw_arguments = canonical.raw_arguments
                            if raw_arguments is None:
                                raw_arguments = json.dumps(canonical.arguments or {})
                            wire_call = {'id': canonical.id, 'type': 'function', 'function': {'name': canonical.name, 'arguments': raw_arguments}}
                            if stream_event.parse_error is not None:
                                wire_call['parse_error'] = stream_event.parse_error
                            tool_calls.append(wire_call)
                            if canonical.name == 'Respond':
                                # Terminal is emitted further down, after tool results
                                # are committed - keep consuming the stream.
                                final_pending = True
                        elif isinstance(stream_event, UsageUpdate):
                            # Provider truth replaces the estimate.  The provider's
                            # input_tokens EXCLUDES the prompt cache, so the cached
                            # prompt has to be added back: a mostly cached 460k
                            # context otherwise reports as a few thousand tokens
                            # and the token ladder never leaves LOW.
                            input_tokens = stream_event.input_tokens or 0
                            output_tokens = stream_event.output_tokens or 0
                            cache_read_tokens = stream_event.cache_read_tokens or 0
                            cache_creation_tokens = stream_event.cache_creation_tokens or 0
                            reported_cache_tokens = cache_read_tokens + cache_creation_tokens
                            prompt_total = input_tokens + reported_cache_tokens
                            token_events = []
                            if prompt_total > 0:
                                self.state.current_conversation_tokens = prompt_total
                                log('DEBUG', 'core.token', f'LLM prompt_tokens={input_tokens} (+ cache_read={cache_read_tokens}, cache_creation={cache_creation_tokens} = {prompt_total}), overwriting current_tokens (was {previous_tokens})')
                                token_events = self.state.update_token_state(prompt_total)
                            else:
                                # A usage report carrying no counts must not clobber
                                # the counter: writing 0 here disarmed the monitor
                                # and told the ladder the context was empty.  Keep
                                # the estimate.
                                log('DEBUG', 'core.token', f'UsageUpdate carried no token counts - keeping current_tokens={self.state.current_conversation_tokens}')
                            for token_event in token_events:
                                if token_event['type'] == 'token_warning':
                                    warning_msg = Message(role='user', content='[SYSTEM NOTIFICATION] ' + token_event.get('warning_message', token_event.get('message', token_event.get('warning', ''))), is_system_notification=True, metadata={'warning_id': str(uuid.uuid4())})
                                    self._add_to_conversation(warning_msg)
                                    log('DEBUG', '**pipeline.token_update**', f"Token update after token_warning: tokens={self.state.current_conversation_tokens}")
                                    yield self._create_token_update_event()
                                # Yield the original event (not reconstructed) to preserve all fields
                                self._add_conversation_data_to_event(token_event)
                                yield token_event
                        elif isinstance(stream_event, Done):
                            break
                        elif isinstance(stream_event, Interrupted):
                            # The adapter closed the stream because the provider
                            # failed (it cannot raise across the async boundary),
                            # so this event stands in for the exception the
                            # non-streaming path raised. Re-raise it here - still
                            # inside the try that owns the LLMError /
                            # RateLimitExceeded / ProviderError handlers below -
                            # so retry, rate-limit backoff, the token-limit
                            # emergency retry and the user-facing error event all
                            # stay reachable. Swallowing it would end the turn as
                            # an empty "success" and loop to max_turns.
                            raise _exception_for_interrupted(stream_event.reason or '')
                        # ToolCallStart / ToolCallArgumentsDelta are progress signals
                        # only (no UI event).
                    if paused_midstream:
                        _turn_end_reason = 'paused_midstream'
                        _turn_end_stop_signal = 'PAUSE'
                        yield from self._finalize_paused_stream(
                            content=content,
                            reasoning=reasoning,
                            input_tokens=input_tokens,
                            output_tokens=output_tokens,
                        )
                        return
                    if halted:
                        yield from self._finalize_halted_stream(
                            content=content,
                            reasoning=reasoning,
                            input_tokens=input_tokens,
                            output_tokens=output_tokens,
                            tool_calls=tool_calls,
                            demand=stream_demand,
                        )
                        if self._report_required_detail is not None:
                            # A report is owed.  `continue` is only legal while a turn
                            # REMAINS: on the last allowed turn there is nothing left to
                            # grant, so the halt stays terminal and no report is
                            # fabricated.  (This is exactly why the turn budget will later
                            # be wired at turn_start rather than mid-stream.)
                            if turn + 1 < self.config.max_turns:
                                continue
                            log('WARNING', 'core.agent', 'HALT: a report is owed but no turn remains - report turn not granted (last allowed turn)')
                            self._report_required_detail = None
                        _turn_end_reason = 'halted_midstream'
                        _turn_end_stop_signal = 'STOP'
                        return
                    llm_duration_ms = (time.time() - llm_start_time) * 1000
                    log('DEBUG', 'core.pause', f'LLM CALL END (duration_ms={llm_duration_ms:.0f})')
                    if self.logger:
                        self.logger.log_latency('llm_call', llm_duration_ms, {'turn': turn, 'model': self.config.model, 'has_tools': bool(tools)})
                    # Token drift detection: compare pre-call estimate vs LLM-reported
                    if reported_cache_tokens > 0:
                        # On a cached prompt these two numbers measure different
                        # things: the provider's prompt_tokens omits the prompt
                        # cache while the local estimator has no cache knowledge,
                        # so a >5% gap is expected rather than drift.
                        log('DEBUG', 'core.token', 'Token drift check skipped (cached prompt)', {
                            'estimated': previous_tokens,
                            'reported': input_tokens,
                            'cache_tokens': reported_cache_tokens,
                        })
                    elif previous_tokens is not None and previous_tokens > 0 and input_tokens > 0:
                        drift = abs(input_tokens - previous_tokens)
                        drift_pct = (drift / input_tokens) * 100
                        if drift_pct > 5:
                            log('WARNING', 'core.token', 'Token estimate drift detected', {
                                'estimated': previous_tokens,
                                'reported': input_tokens,
                                'drift_pct': round(drift_pct, 2),
                            })
                        else:
                            log('DEBUG', 'core.token', 'Token estimate within tolerance', {
                                'estimated': previous_tokens,
                                'reported': input_tokens,
                                'drift_pct': round(drift_pct, 2),
                            })
                    elif input_tokens > 0:
                        log('INFO', 'core.token', 'LLM prompt_tokens received (no prior estimate)', {
                            'reported': input_tokens,
                        })
                    last_input_tokens = input_tokens
                    last_output_tokens = output_tokens
                    self.total_input_tokens += input_tokens
                    self.total_output_tokens += output_tokens
                except LLMError as e:
                    # A provider context-length rejection is the one error we can
                    # repair locally: prune the oldest history and retry ONCE
                    # (guarded per query by _context_overflow_pruned).  Both the
                    # provider-agnostic marker scan and the classifier's own
                    # error_type are honoured -- providers word this differently.
                    if e.error_type == 'token_limit_exceeded' or is_context_length_error(e):
                        if not self._context_overflow_pruned:
                            self._context_overflow_pruned = True
                            dropped = self._prune_context_after_overflow()
                            if dropped:
                                # One retry: the loop top rebuilds the prompt
                                # from the (now shorter, durable) history.
                                self._emergency_retries = 1
                                self.context_builder.emergency_mode = True
                                log('WARNING', 'core.agent', 'Context length exceeded – retrying after pruning oldest messages',
                                    {'dropped': dropped, 'remaining': len(self.conversation)})
                                continue
                        # Already pruned once this turn (or nothing left to drop):
                        # a further retry would just burn the provider again.
                        self.context_builder.emergency_mode = False
                        self._emergency_retries = 0
                        log('ERROR', 'core.agent', 'Context length exceeded and no further pruning possible',
                            {'error': str(e), 'pruned_this_turn': self._context_overflow_pruned})
                        _turn_end_reason = 'context_overflow'
                        yield {
                            'type': 'error',
                            'error_type': 'CONTEXT_OVERFLOW',
                            'message': (
                                'Context limit exceeded and the oldest messages of this conversation '
                                'were already pruned for this turn. Increase `token_limit` in the '
                                f'config (or run SummarizeTool) and retry. ({str(e)})'
                            ),
                            'stop_reason': 'context_full'
                        }
                        return
                    # For any other LLMError, yield a detailed error event (same pattern as line 1002)
                    _turn_end_reason = 'llm_error'
                    error_type = e.error_type.upper()
                    if self.logger:
                        self.logger.log_error(error_type, str(e))
                        self.logger.log_system_resources()
                        self.logger.log_agent_end('provider_error', f'Provider error: {e}')
                        self.logger.close()
                    # Persist the partial answer so the truncated text is not lost.
                    # The stream loop raised out of the LLM call before reaching the
                    # normal commit site further down, so whatever the model already
                    # streamed would vanish from history while the UI kept it. This
                    # mirrors the hard-stop commit above: same TurnTransaction usage,
                    # same message shape. It is gated on a non-empty accumulator so an
                    # immediate failure that streamed nothing leaves history untouched
                    # instead of pushing a blank assistant message.
                    # Unexecuted tool_calls are deliberately not persisted (see the if halted: block above).
                    if content or reasoning:
                        try:
                            error_tx = TurnTransaction(self.session, self.context_builder, conversation=None if self._session is not None else self._conversation)
                            error_msg = {'role': 'assistant', 'content': content}
                            if reasoning is not None:
                                error_msg['reasoning_content'] = reasoning
                            error_tx.add_assistant_message(error_msg)
                            if error_tx.has_assistant_message():
                                error_tx.commit_assistant_only()
                            else:
                                error_tx.rollback()
                            log('DEBUG', 'core.agent', f'[PROVIDER ERROR] committed partial assistant message (chars={len(content)})')
                        except Exception as commit_error:
                            # Persistence must never suppress the error event or
                            # change the turn's stop reason.
                            log('WARNING', 'core.agent', f'[PROVIDER ERROR] could not persist partial assistant message: {commit_error}')
                    if self.session is not None:
                        self._add_to_conversation(Message(role='user', content=f'[SYSTEM NOTIFICATION] Error: {error_type}: {e}', is_system_notification=True))
                    event_dict = {'type': 'error', 'error_type': error_type, 'message': str(e), 'stop_reason': 'error', 'traceback': traceback.format_exc(), 'turn': self._display_turn, 'context_length': self.state.current_conversation_tokens, 'usage': {'input': last_input_tokens, 'output': last_output_tokens, 'total_input': self.total_input_tokens, 'total_output': self.total_output_tokens}}
                    self._add_conversation_data_to_event(event_dict)
                    yield event_dict
                    return
                except RateLimitExceeded as e:
                    _turn_end_reason = 'rate_limit'
                    self.rate_limit_count += 1
                    self.rate_limit_active = True
                    if self.rate_limit_count > 1:
                        self.rate_limit_delay = min(self.rate_limit_delay * self.rate_limit_backoff_factor, self.rate_limit_max_wait)
                    wait_time = self.rate_limit_base_wait
                    if self.logger:
                        self.logger.log_error('RATE_LIMIT', f'Rate limit exceeded, waiting {wait_time}s, delay between turns: {self.rate_limit_delay}s')
                    event_dict = {'type': 'rate_limit_warning', 'message': f'Rate limit exceeded. Waiting {wait_time}s before retrying. Delay between turns: {self.rate_limit_delay}s', 'wait_time': wait_time, 'turn_delay': self.rate_limit_delay, 'rate_limit_count': self.rate_limit_count, 'turn': self._display_turn}
                    self._add_conversation_data_to_event(event_dict)
                    yield event_dict
                    # Only the WAIT is pause-aware: the event / notification
                    # sequence below is unchanged, it just stops waiting out the
                    # full backoff once a pause has been requested.
                    _pause_aware_sleep(wait_time)
                    if self.session is not None:
                        self._add_to_conversation(Message(role='user', content=f'[SYSTEM NOTIFICATION] Error: RATE_LIMIT_EXCEEDED: rate limit exceeded after {self.rate_limit_count} attempts', is_system_notification=True))
                    stop_reason_event = {'type': 'stop_reason', 'stop_reason': 'rate_limit', 'message': f'Rate limit exceeded after {self.rate_limit_count} attempts', 'turn': self._display_turn, 'context_length': self.state.current_conversation_tokens, 'usage': {'input': last_input_tokens, 'output': last_output_tokens, 'total_input': self.total_input_tokens, 'total_output': self.total_output_tokens}}
                    self._add_conversation_data_to_event(stop_reason_event)
                    yield stop_reason_event
                    return
                except (ProviderError, LLMError) as e:
                    _turn_end_reason = 'provider_error'
                    error_type = 'PROVIDER_ERROR'
                    if isinstance(e, LLMError):
                        error_type = e.error_type.upper()
                    if self.logger:
                        self.logger.log_error(error_type, str(e))
                        self.logger.log_system_resources()
                        self.logger.log_agent_end('provider_error', f'Provider error: {e}')
                        self.logger.close()
                    if self.session is not None:
                        self._add_to_conversation(Message(role='user', content=f'[SYSTEM NOTIFICATION] Error: {error_type}: {e}', is_system_notification=True))
                    event_dict = {'type': 'error', 'error_type': error_type, 'message': str(e), 'stop_reason': 'error', 'traceback': traceback.format_exc(), 'turn': self._display_turn, 'context_length': self.state.current_conversation_tokens, 'usage': {'input': last_input_tokens, 'output': last_output_tokens, 'total_input': self.total_input_tokens, 'total_output': self.total_output_tokens}}
                    self._add_conversation_data_to_event(event_dict)
                    yield event_dict
                    return
                except Exception as e:
                    _turn_end_reason = 'unexpected_error'
                    log('ERROR', 'core.agent', f'[Agent] Unexpected exception in process_query: {e}')
                    if self.logger:
                        self.logger.log_error('UNEXPECTED_ERROR', str(e))
                        self.logger.log_system_resources()
                        self.logger.log_agent_end('unexpected_error', f'Unexpected error: {e}')
                        self.logger.close()
                    if self.session is not None:
                        self._add_to_conversation(Message(role='user', content=f'[SYSTEM NOTIFICATION] Error: UNEXPECTED_ERROR: {e}', is_system_notification=True))
                    event_dict = {'type': 'error', 'error_type': 'UNEXPECTED_ERROR', 'message': str(e), 'stop_reason': 'error', 'traceback': traceback.format_exc(), 'turn': self._display_turn, 'context_length': self.state.current_conversation_tokens, 'usage': {'input': last_input_tokens, 'output': last_output_tokens, 'total_input': self.total_input_tokens, 'total_output': self.total_output_tokens}}
                    self._add_conversation_data_to_event(event_dict)
                    yield event_dict
                    return
                # Log raw tool call arguments at the closest point to the LLM response
                if tool_calls:
                    log('DEBUG', 'core.agent', 'RAW TOOL CALL ARGUMENTS from LLM response',
                        {'tool_calls': tool_calls}, truncate_hint=None)
                else:
                    log('DEBUG', 'core.agent', 'NO TOOL CALLS in LLM response', truncate_hint=None)
                user_interaction_message = None
                pause_debug(f'Checking pause request before turn: _pause_requested={self._pause_requested}')
                log('DEBUG', 'core.pause', f'PAUSE CHECKPOINT [2] after_llm: _pause_requested={self._pause_requested}, has_tool_calls={bool(tool_calls)}')
                # READING MODE (pause): the turn is never halted or truncated
                # here. If a pause is in force the helper buffers a one-shot
                # nudge telling the model to wrap up with Respond. The tool
                # calls below are still handed to the executor, which refuses
                # them because the state restriction limits the allow-list to
                # ['Respond']. The old "defer until the tools have executed"
                # branch is gone -- with reading mode there is nothing to
                # defer to, and the old no-tool-calls branch is gone too: that
                # turn was already concluding.
                self._apply_pause_reading_mode(tool_calls)
                turn_transaction = TurnTransaction(self.session, self.context_builder, conversation=None if self._session is not None else self._conversation)
                assistant_msg = {'role': 'assistant', 'content': content}
                if reasoning is not None:
                    assistant_msg['reasoning_content'] = reasoning
                elif tool_calls:
                    assistant_msg['reasoning_content'] = ''
                if tool_calls:
                    assistant_msg['tool_calls'] = tool_calls
                turn_transaction.add_assistant_message(assistant_msg)
                log('DEBUG', 'core.agent', f'Added assistant message to turn_transaction: has_tool_calls={bool(tool_calls)}, content_len={len(content)}')
                # Commit assistant message to user_history BEFORE yielding ANY event
                # (token_update, turn, tool_call, tool_result) so a pause between yields
                # doesn't lose the assistant's tool_calls data from user_history.
                if turn_transaction and turn_transaction.has_assistant_message():
                    turn_transaction.commit_assistant_only()
                log('DEBUG', '**pipeline.token_update**', f"Token update after assistant commit: tokens={self.state.current_conversation_tokens}")
                yield self._create_token_update_event()
                turn_event = {'type': 'turn', 'content': content, 'assistant_content': content, 'tool_calls': [], 'turn': self._display_turn, 'context_length': self.state.current_conversation_tokens, 'usage': {'input': last_input_tokens, 'output': last_output_tokens, 'total_input': self.total_input_tokens, 'total_output': self.total_output_tokens}}
                if reasoning is not None:
                    turn_event['reasoning'] = reasoning
                elif tool_calls:
                    turn_event['reasoning'] = ''
                self._add_conversation_data_to_event(turn_event)
                yield turn_event
                if tool_calls:
                    # Emit a START event for each tool call BEFORE executing it, so
                    # consumers (e.g. the worker panel) can render a pending
                    # "running" tool-call row. The post-completion tool_call /
                    # tool_result events below remain the source of truth for the
                    # outcome. Emitted before execute_tool_calls() so the pending
                    # row appears while the tool is still running.
                    for _tc in tool_calls:
                        _fn = _tc.get('function', {}) if isinstance(_tc, dict) else {}
                        start_event = {
                            'type': 'tool_call_start',
                            'tool_name': _fn.get('name', '') if isinstance(_fn, dict) else '',
                            'arguments': _fn.get('arguments', '') if isinstance(_fn, dict) else '',
                            'tool_call_id': _tc.get('id', '') if isinstance(_tc, dict) else '',
                            'turn': self._display_turn,
                        }
                        self._add_conversation_data_to_event(start_event)
                        yield start_event
                    executed_tools, final_detected, respond_result, summary_text, summary_keep_recent_turns = self.tool_executor.execute_tool_calls(tool_calls, add_to_conversation_func=self._add_to_conversation, agent_id=0, session_id=self.session_id, workspace_id=getattr(getattr(self, '_session', None), 'workspace_id', None) or "", turn_transaction=turn_transaction)
                    processed_tools = []
                    for tool_info in executed_tools:
                        result = tool_info.get('result', '')
                        error = None
                        # Structural verdict first: the executor marks every
                        # refusal / failure path with an explicit success=False.
                        # Prose sniffing only runs when the executor supplied no
                        # verdict (None), i.e. for results produced outside the
                        # executor path; a denial's prose carries no marker, which
                        # is why sniffing alone reported refusals as successes.
                        success = tool_info.get('success', None)
                        if success is None:
                            success = True
                            if isinstance(result, str):
                                if result.startswith('❌') or 'TOOL CALL REJECTED' in result or 'Error executing tool' in result:
                                    success = False
                        if not success:
                            error = result
                        processed_tool = {'name': tool_info.get('name'), 'arguments': tool_info.get('arguments'), 'result': result, 'success': success, 'error': error, 'turn': self._display_turn, 'tool_call_id': tool_info.get('tool_call_id', '')}
                        # Image attachment ids (ViewImageTool) ride the SAME
                        # ``images`` key the main-turn transcript tool message
                        # carries, so the worker panel's tool_result event keeps
                        # them.  Never invented: absent unless there are ids.
                        if tool_info.get('images'):
                            processed_tool['images'] = list(tool_info['images'])
                        processed_tools.append(processed_tool)
                    # Commit ALL tool results to user_history BEFORE yielding any events
                    # (tool_call, tool_result) so a pause between yields doesn't lose data.
                    if turn_transaction:
                        turn_transaction.commit()
                    for tool in processed_tools:
                        event_dict = {'type': 'tool_call', 'tool_name': tool['name'], 'arguments': tool['arguments'], 'success': tool['success'], 'error': tool['error'], 'turn': tool['turn'], 'tool_call_id': tool['tool_call_id']}
                        self._add_conversation_data_to_event(event_dict)
                        yield event_dict
                    for tool in processed_tools:
                        event_dict = {'type': 'tool_result', 'tool_name': tool['name'], 'result': tool['result'], 'success': tool['success'], 'error': tool['error'], 'turn': tool['turn'], 'tool_call_id': tool['tool_call_id']}
                        if tool.get('images'):
                            event_dict['images'] = list(tool['images'])
                        self._add_conversation_data_to_event(event_dict)
                        yield event_dict
                    # Flush any buffered token warnings after the turn is committed
                    # so they land chronologically after tool results in user_history
                    log('DEBUG', '**pipeline.warning**', f"Flushing {len(self._pending_warnings)} buffered warnings after tool execution")
                    for warning in self._pending_warnings:
                        self._add_to_conversation(warning)
                    # Yield token_warning events to event stream subscribers (worker, EventLogger, etc.)
                    for warning_event in self._pending_warning_events:
                        yield warning_event
                    self._pending_warnings.clear()
                    self._pending_warning_events.clear()
                    log('DEBUG', 'core.agent', f"[TOOL LOOP] conversation length now {len(self.conversation)}, last 3 roles: {[m.get('role') for m in self.conversation[-3:]]}")
                    if summary_text is not None:
                        log('DEBUG', 'core.summary', f'Processing summary request: summary length={len(summary_text)}, keep_recent_turns={summary_keep_recent_turns}')
                        recovery_events = self._apply_summary_pruning(summary_text, summary_keep_recent_turns)
                        log('DEBUG', '**pipeline.token_update**', f"Token update after summary pruning: tokens={self.state.current_conversation_tokens}")
                        yield self._create_token_update_event()
                        # Yield ONLY a context_summarized event — the canonical notification.
                        # The old token_recovery + context_summarized double-emit caused
                        # duplicate "Token usage has returned to safe levels" + "Context has been
                        # summarized" messages in the worker panel.  context_summarized alone
                        # is sufficient: it carries the meaningful user-facing message, while
                        # (context_cleared was already removed for the same reason)
                        summarized_event = {'type': 'context_summarized', 'message': 'Context has been summarized. You now have a fresh context window and full access to tools.'}
                        yield summarized_event

                        # Continue the turn loop — summary frees context, agent keeps working
                        turn_duration = time.time() - turn_start_time
                        if self.logger:
                            self.logger.log_system_resources()
                            self.logger.log_turn_complete(turn, {'input': last_input_tokens, 'output': last_output_tokens, 'duration_ms': turn_duration * 1000, 'context_tokens': self.state.current_conversation_tokens})
                        # Skip the 'if not tool_calls' check since we had tools (SummarizeTool)
                        # D1: Respond AND SummarizeTool in the SAME batch. Pruning has
                        # happened, but a terminal is still owed — so fall through to
                        # the deferred `if final_pending:` block below (which emits the
                        # agent_responded terminal and returns) instead of continuing
                        # the loop, which would drop the terminal entirely.
                        if not final_pending:
                            continue
                    if final_pending:
                        # Unified respond event — carries response_type so consumers
                        # can distinguish 'answer' (no reply needed) from 'question' (waiting for user).
                        # Emitted only here: after the Respond tool result has been
                        # committed above and after the summary branch, so a Respond
                        # tool call never produces a terminal before its own result
                        # is in history (and never twice).
                        # The status this event carries is a terminal claim, and
                        # every reader downstream trusts it: the job registry
                        # only advances on TERMINAL_STATUSES, the dispatch
                        # _JOB_TERMINAL check skips a null status, and
                        # _reply_terminal_status() falls back to 'completed'.
                        # A producer that names a still-running value here
                        # ('progress', 'partial', ...) therefore publishes a
                        # turn that has already ended claiming it is still in
                        # flight. This event is only emitted on the path that
                        # returns below, so the attempt has finished either
                        # way: normalise the claim instead of forwarding it,
                        # keep genuinely terminal claims untouched, and carry
                        # any rewritten claim in 'producer_status_claim' so
                        # the contradiction stays visible rather than dropped.
                        #
                        # 'final' is Respond's OWN terminal token and is not a
                        # still-running word: tools/respond.py types the claim
                        # as Optional[Literal['final', 'progress', 'timeout']],
                        # where 'final' means the task is complete. It is absent
                        # from the registry-oriented TERMINAL_STATUSES, so
                        # matching on that tuple alone collapsed it to
                        # 'completed' -- rewriting a public value callers and
                        # tests select the event BY. The agent-side terminal set
                        # therefore includes it, and only genuinely non-terminal
                        # tokens ('progress', 'partial', ...) are normalised.
                        _claimed_status = respond_result.get('status') if respond_result else None
                        _agent_terminal_statuses = TERMINAL_STATUSES + ('final',)
                        _terminal_status = (
                            _claimed_status
                            if _claimed_status in _agent_terminal_statuses
                            else 'completed'
                        )
                        respond_event = {
                            'type': 'agent_responded',
                            'response_type': respond_result['response_type'] if respond_result else 'answer',
                            'content': respond_result['content'] if respond_result else content,
                            'status': _terminal_status,
                            'confidence': respond_result.get('confidence') if respond_result else None,
                            'meta': respond_result.get('meta') if respond_result else None,
                            'turn': self._display_turn,
                            'context_length': self.state.current_conversation_tokens,
                            'usage': {'input': last_input_tokens, 'output': last_output_tokens, 'total_input': self.total_input_tokens, 'total_output': self.total_output_tokens}
                        }
                        if _claimed_status != _terminal_status:
                            respond_event['producer_status_claim'] = _claimed_status
                        if reasoning is not None:
                            respond_event['reasoning'] = reasoning
                        elif tool_calls:
                            respond_event['reasoning'] = ''
                        _turn_end_reason = 'respond'
                        self._add_conversation_data_to_event(respond_event)
                        yield respond_event
                        turn_duration = time.time() - turn_start_time
                        if self.logger:
                            self.logger.log_system_resources()
                            self.logger.log_turn_complete(turn, {'input': last_input_tokens, 'output': last_output_tokens, 'duration_ms': turn_duration * 1000, 'context_tokens': self.state.current_conversation_tokens})
                        return
                pause_debug(f'Checking pause request after turn processing: _pause_requested={self._pause_requested}')
                log('DEBUG', 'core.pause', f'PAUSE CHECKPOINT [3] after_turn: _pause_requested={self._pause_requested}')
                # A pause that arrived WHILE the tools were executing used to
                # truncate the turn here (PAUSING + 'paused' event + return).
                # It is the same reading mode as checkpoint [2]: one nudge to
                # conclude with a Respond, and the turn runs on. Checkpoint
                # [2]'s flush point (after the turn commit) is already behind
                # us, so the nudge is flushed inline; that flush also cleared
                # _pending_warnings, so only the helper's nudge can be in it.
                self._apply_pause_reading_mode(tool_calls)
                for warning in self._pending_warnings:
                    self._add_to_conversation(warning)
                self._pending_warnings.clear()
                # ── PAUSE WIND-DOWN GATE ──────────────────────────────────
                # An interrupted tool batch is a CONTROL signal (see
                # ToolExecutor.is_interrupted_tool_entry): the model must read
                # the interrupted results plus the pause notice flushed above
                # and write its OWN summary, ending the turn when it calls
                # Respond -- never be handed a hardcoded terminal with empty
                # content.  Everything that had to be persisted or yielded
                # (turn_transaction.commit(), the tool_call/tool_result events,
                # the notice flush) is already behind us, so continuing the
                # loop here is safe.
                if (tool_calls
                        and getattr(self.state, 'restriction_reason', None) == 'pause'
                        and self._pause_nudge_sent
                        and self._pause_winddown_turns < 1):
                    self._pause_winddown = True
                    self._pause_winddown_turns += 1
                    # The granted turn is OWED to the model, so the very pause that earned it
                    # must not cut its stream: take the current epoch as this turn's baseline.
                    # A NEW pause during the wind-down turn bumps the epoch again and still
                    # cuts it (should_pause_stream compares for inequality, never for a value).
                    self._turn_pause_epoch = self._pause_epoch
                    if any(is_interrupted_tool_entry(entry) for entry in executed_tools):
                        log('DEBUG', 'core.pause', f'PAUSE WIND-DOWN: interrupted tool batch in turn {turn}; continuing the loop so the model writes the summary')
                    else:
                        # The pause landed while a tool was running, but that
                        # tool returned a normal result: nothing in the batch is
                        # interrupted, yet the model has just been told about
                        # the pause and is owed its reply.
                        log('DEBUG', 'core.pause', f'PAUSE WIND-DOWN: pause landed while a normal tool batch completed in turn {turn}; granting one wind-down turn so the model answers')
                    continue
                if not tool_calls:
                    log('DEBUG', 'core.agent', f'No tool calls in turn {turn}, committing directly and yielding final')
                    if turn_transaction and turn_transaction.has_assistant_message():
                        turn_transaction.commit()
                    # Flush any buffered token warnings (unlikely here, but be safe)
                    log('DEBUG', '**pipeline.warning**', f"Flushing {len(self._pending_warnings)} buffered warnings in non-tool branch")
                    for warning in self._pending_warnings:
                        self._add_to_conversation(warning)
                    # Yield token_warning events to event stream subscribers
                    for warning_event in self._pending_warning_events:
                        yield warning_event
                    self._pending_warnings.clear()
                    self._pending_warning_events.clear()
                    if self.logger:
                        self.logger.log_system_resources()
                        self.logger.log_agent_end('completed', 'Assistant provided direct answer with no tool calls')
                        self.logger.close()
                    _turn_end_reason = 'no_tool_calls'
                    final_event = {'type': 'agent_responded', 'response_type': 'answer', 'content': content, 'status': 'completed', 'confidence': None, 'meta': None, 'turn': self._display_turn, 'context_length': self.state.current_conversation_tokens, 'usage': {'input': last_input_tokens, 'output': last_output_tokens, 'total_input': self.total_input_tokens, 'total_output': self.total_output_tokens}}
                    if reasoning is not None:
                        final_event['reasoning'] = reasoning
                    elif tool_calls:
                        final_event['reasoning'] = ''
                    self._add_conversation_data_to_event(final_event)
                    yield final_event
                    return
    

            # Max turns reached - loop exhausted naturally
            log('WARNING', 'core.agent', f'Max turns ({self.config.max_turns}) reached - loop exhausted')
            if final_pending:
                # A Respond tool call arrived in the final turn but the loop ran out
                # before the terminal could be emitted (the summary branch continues).
                # Emit it now, before the max_turns stop_reason, so the answer is not lost.
                final_pending_event = {
                    'type': 'agent_responded',
                    'response_type': 'answer',
                    'content': content,
                    'status': 'completed',
                    'confidence': None,
                    'meta': None,
                    'turn': self._display_turn,
                    'context_length': self.state.current_conversation_tokens,
                    'usage': {'input': last_input_tokens, 'output': last_output_tokens, 'total_input': self.total_input_tokens, 'total_output': self.total_output_tokens}
                }
                if reasoning is not None:
                    final_pending_event['reasoning'] = reasoning
                self._add_conversation_data_to_event(final_pending_event)
                yield final_pending_event
            if self.logger:
                self.logger.log_agent_end('max_turns_reached', f'Max turns ({self.config.max_turns}) reached')
                self.logger.close()
            max_turns_event = {
                'type': 'stop_reason',
                'stop_reason': 'max_turns_reached',
                'turns': self.config.max_turns,
                'turn': self._display_turn,
                'context_length': self.state.current_conversation_tokens,
                'usage': {'input': last_input_tokens, 'output': last_output_tokens, 'total_input': self.total_input_tokens, 'total_output': self.total_output_tokens}
            }
            _turn_end_reason = 'max_turns'
            self._add_conversation_data_to_event(max_turns_event)
            yield max_turns_event
            return
        finally:
            # TURN CANCELLATION: the turn is over.  Drop this thread's binding and
            # the published handle, so a Stop that arrives after the turn cannot
            # latch an event nobody polls (the next turn binds a fresh one).
            try:
                from tools.cancellation import unbind
                unbind()
            except Exception:
                pass
            self._turn_cancel_event = None
            self.state.execution_state = ExecutionState.READY
            log('DEBUG', 'core.agent', 'process_query finished, reset execution_state to READY')
            # TURN-END RECORD: the single funnel.  Every `return` above named its
            # reason; a reason of None here means the generator was closed by its
            # consumer (GeneratorExit) or an exception escaped the turn loop, so
            # name that too rather than leaving the turn unexplained.
            if _turn_end_reason is None:
                _turn_end_exc = sys.exc_info()[1]
                _turn_end_reason = (
                    'abandoned' if _turn_end_exc is None or isinstance(_turn_end_exc, GeneratorExit)
                    else 'unexpected_error'
                )
            self._record_turn_end(
                reason=_turn_end_reason,
                stop_signal=_turn_end_stop_signal,
                turn=self._display_turn,
                tokens=getattr(self.state, 'current_conversation_tokens', None),
                duration_ms=(time.time() - _turn_end_started_at) * 1000,
            )
    def _record_turn_end(self, *, reason, stop_signal, turn, tokens, duration_ms):
        """Publish the ONE record of why this turn ended.

        Bounded by construction: one event per ``process_query`` call, carrying
        only a reason string, the stop signal (if any) and three counters -- no
        prompt, no model output, no tool arguments.  It rides the existing event
        bus, so the EventLogger's rotation (5 MB + one 5 MB backup) bounds it on
        disk; there is no second sink and no new I/O.

        This must never change the outcome of a turn, so it swallows its own
        failures: a turn that ran fine cannot fail because bookkeeping did.
        """
        try:
            event = ev.create_event(
                ev.EventType.TURN_ENDED,
                {
                    'reason': reason,
                    'stop_signal': stop_signal,
                    'tokens': tokens,
                    'duration_ms': round(duration_ms, 1),
                },
                source='agent.core.agent',
                session_id=self.session_id,
                turn=turn,
            )
            global_event_bus.publish(event)
        except Exception as e:
            log('WARNING', 'core.agent', f'could not record turn end ({reason}): {e}')

    def _report_turn_tool_definitions(self):
        """The tool definitions a report turn may offer.

        The state restriction is enforced at EXECUTION time, so an unfiltered
        ``tools=`` list invites calls that will be refused.  This applies the
        SAME allow-list the executor enforces (``AgentState.get_allowed_tools()``)
        to ``self.tool_definitions``, by name.

        An EMPTY allow-list means UNRESTRICTED (``AgentState.get_allowed_tools``
        returns ``[]`` and its callers treat that as "no restriction"), so
        narrowing is a NO-OP there -- the model is never handed an empty tool set.
        """
        allowed = set(self.state.get_allowed_tools())
        if not allowed:
            return self.tool_definitions
        return [
            definition for definition in self.tool_definitions
            if (definition.get('function') or {}).get('name') in allowed
        ]

    def _finalize_halted_stream(self, *, content, reasoning, input_tokens, output_tokens, tool_calls=(), demand=None):
        """Finalize a halted stream: the only place the partial assistant message is committed.

        A halt whose ``demand`` OWES a report (disposition TERMINAL_WITH_REPORT or
        TERMINAL_WITH_RECEIPT) is NOT terminal: the caller re-enters the turn loop
        for ONE fresh report generation, and the arming below is what tells it to.
        RESUMABLE (a user stop) and DESTROYED (a kill) owe nothing beyond the
        partial message and the stop notice.
        """
        report_owed = demand is not None and (
            demand.disposition is Disposition.TERMINAL_WITH_REPORT
            or demand.disposition is Disposition.TERMINAL_WITH_RECEIPT
        )
        if report_owed and not self._report_turn_granted:
            # Arm the one-shot.  `detail` was authored by compose_demand, so the
            # notice the report turn reads is the halt's own reason verbatim --
            # the reason and the notice can never drift apart.
            self._report_turn_granted = True
            self._report_required_detail = demand.detail
        # Persist the partial answer so the truncated text is not
        # lost with the discarded stream. Mirror the normal commit
        # path exactly, but gate on has_assistant_message() so an
        # empty halt (stopped before any delta) leaves history
        # untouched instead of pushing a blank assistant message.
        halt_tx = TurnTransaction(self.session, self.context_builder, conversation=None if self._session is not None else self._conversation)
        halt_msg = {'role': 'assistant', 'content': content}
        if reasoning is not None:
            halt_msg['reasoning_content'] = reasoning
        if tool_calls:
            halt_msg['tool_calls'] = list(tool_calls)
        halt_tx.add_assistant_message(halt_msg)
        if halt_tx.has_assistant_message():
            if tool_calls:
                # The model had already decided to act, so the calls it stated
                # are kept -- each answered by the SAME 'never ran' envelope the
                # tool loop uses for a stopped batch. They are committed WITH the
                # assistant message in one commit(), because
                # commit_assistant_only() would leave the calls unanswered in
                # history and an orphan assistant message may never be written.
                #
                # The sentence names the authority that ACTUALLY halted the
                # turn, read off ``demand.disposition`` -- never inferred from a
                # string, and never re-derived here.  A demand-less halt
                # (``demand is None``) makes no claim, so it takes the generic
                # default and logs nothing.
                if demand is None:
                    _halt_content = _stopped_tool_content()
                else:
                    _halt_content = _stopped_tool_content(
                        disposition=demand.disposition,
                    )
                for _tool_call in tool_calls:
                    halt_tx.add_tool_result({
                        'role': 'tool',
                        'tool_call_id': _tool_call.get('id', ''),
                        'content': _halt_content,
                    })
                halt_tx.commit()
            else:
                halt_tx.commit_assistant_only()
        else:
            halt_tx.rollback()
        # The model has to learn WHY its stream vanished, or the
        # next turn resumes as if the answer had been finished.
        # This cannot go through _pending_warnings: every flush
        # site is behind the `return` below, so it is written
        # straight to history -- and only now, AFTER the partial
        # assistant message committed above, so the truncated
        # answer stays ahead of the notice that explains it.
        if not self._stop_notice_sent:
            self._add_to_conversation(make_system_notice(
                'You were stopped by the user. Review your current progress and resume.',
                kind='stop_notice',
            ))
            self._stop_notice_sent = True
        self.total_input_tokens += input_tokens
        self.total_output_tokens += output_tokens
        interrupted_event = {
            'type': 'interrupted',
            'stop_reason': 'interrupted',
            'content': content,
            'turn': self._display_turn,
            'context_length': self.state.current_conversation_tokens,
            'usage': {'input_tokens': input_tokens, 'output_tokens': output_tokens, 'total_input': self.total_input_tokens, 'total_output': self.total_output_tokens},
        }
        if reasoning is not None:
            interrupted_event['reasoning'] = reasoning
        self._add_conversation_data_to_event(interrupted_event)
        log('DEBUG', 'core.pause', f'[HALT] committed partial assistant message (chars={len(content)})')
        yield interrupted_event
        return
    def _finalize_paused_stream(self, *, content, reasoning, input_tokens, output_tokens):
        """Finalize a stream cut by a mid-stream PAUSE: the partial stays a DRAFT.

        A pause is RESUMABLE, so none of the halt vocabulary applies here: no
        assistant commit (the answer was not finished, and committing a
        truncated one would present half an answer as the answer), no
        'interrupted' event and no stop notice -- 'interrupted' is terminal and a
        pause is not.  The partial text the user already watched arrive is
        persisted under its own ``paused_draft`` role so the next turn can see
        how far the model got without mistaking it for something it stands
        behind.

        ``_pause_requested`` and the 'pause' state restriction are deliberately
        left EXACTLY as they were: the reading-mode checkpoints own that edge and
        the session is still paused until it is resumed.
        """
        marker = '[Paused by the user - partial draft, resumable]'
        self._add_to_conversation({
            'role': 'paused_draft',
            'content': f'{content}\n{marker}' if content else marker,
        })
        # The tokens were spent, even though the answer was not finished.
        self.total_input_tokens += input_tokens
        self.total_output_tokens += output_tokens
        paused_event = {
            'type': 'stream_paused',
            'content': content,
            'turn': self._display_turn,
            'context_length': self.state.current_conversation_tokens,
            'usage': {'input_tokens': input_tokens, 'output_tokens': output_tokens, 'total_input': self.total_input_tokens, 'total_output': self.total_output_tokens},
        }
        if reasoning is not None:
            paused_event['reasoning'] = reasoning
        self._add_conversation_data_to_event(paused_event)
        log('DEBUG', 'core.pause', f'[PAUSE] kept partial answer as paused_draft (chars={len(content)})')
        yield paused_event
        return
    def _warn_if_token_monitoring_disabled(self):
        """Emit ONE startup notice when token monitoring is somehow unconfigured.

        Monitoring is DERIVED from ``token_limit``: an unset ``token_limit`` is
        given ``DEFAULT_TOKEN_LIMIT`` (80,000), the critical (prune) point IS
        that budget, and the warning fires ``TOKEN_LIMIT_WARNING_OFFSET``
        (15,000) below it.  A validated ``AgentConfig`` therefore always carries
        a budget and both thresholds, so ``update_token_state`` always has a
        critical point to compare against -- this notice cannot fire for one.

        It survives as a defensive check for a config object that reached the
        agent without validation (``model_construct``, a stub, or a config
        mutated after construction): there, no ``token_limit`` and no explicit
        ``token_monitor_*`` threshold would leave ``update_token_state``
        permanently LOW, and saying it once at startup beats failing silently.
        """
        config = getattr(self, 'config', None)
        if config is None:
            return
        if getattr(config, 'token_limit', None) is not None:
            return
        if getattr(config, 'token_monitor_warning_threshold', None) is not None:
            return
        if getattr(config, 'token_monitor_critical_threshold', None) is not None:
            return
        log('WARNING', 'core.token',
            'Token monitoring disabled: neither `token_limit` nor explicit token_monitor_* thresholds are configured',
            {'model': getattr(config, 'model', None)})

    def _prune_context_after_overflow(self) -> int:
        """Drop the oldest ~10% of the conversation after a provider context rejection.

        Returns the number of messages dropped (0 when nothing droppable is
        left).  The prune is DURABLE: the shortened history is written back
        through the ``conversation`` property setter, so it survives the retry,
        the rest of the turn, and session persistence -- retrying against the
        same oversized prompt would only fail again.
        """
        history = self.conversation
        kept, dropped = prune_oldest(history)
        if not dropped:
            log('WARNING', 'core.token', 'Context length exceeded but no droppable messages remain',
                {'remaining': len(kept)})
            return 0
        previous_estimated_tokens = self.state.current_conversation_tokens
        self.conversation = kept
        self._update_conversation_token_estimate()
        self.state.update_token_state(self.state.current_conversation_tokens)
        log('WARNING', 'core.token', 'Context length exceeded by provider - pruned oldest messages', {
            'dropped': dropped,
            'remaining': len(kept),
            'estimated_tokens': self.state.current_conversation_tokens,
            'previous_estimated_tokens': previous_estimated_tokens,
        })
        return dropped

    def _apply_summary_pruning(self, summary: str, keep_recent_turns: int):
        """Add summary message to append-only history with metadata.
        
        This implements the HistoryProvider pattern: session.user_history is append-only.
        We insert a summary message with metadata (pruning_keep_recent_turns, pruning_insertion_idx)
        that indicates where pruning conceptually occurred. The HistoryProvider will use this
        metadata to build runtime context: main prompt + latest summary + recent turns after summary.
        """
        log('DEBUG', 'core.pruning', f'_apply_summary_pruning called with summary length={len(summary)}, keep_recent_turns={keep_recent_turns}')
        log('DEBUG', 'core.session_history', f'self.session exists: {self.session is not None}')
        # Phase 4 logging: summarization
        log('DEBUG', 'core.pruning', f'Conversation length: {len(self.conversation) if self.conversation else 0}')
        if self.conversation:
            dump_messages(self.conversation, "Conversation before summarization")
        if self.session is None:
            log('WARNING', 'core.pruning', 'No session available, using fallback pruning')
            self._apply_summary_pruning_fallback(summary, keep_recent_turns)
            old_token_count = self.state.current_conversation_tokens
            self._update_conversation_token_estimate()
            # Immediately re-evaluate token state to clear restrictions if below critical
            self.state.update_token_state(self.state.current_conversation_tokens)
            log('DEBUG', 'core.pruning', f'Fallback pruning token change: {old_token_count} -> {self.state.current_conversation_tokens}')
            if self.logger and hasattr(self.logger, 'py_logger'):
                log('INFO', 'core.agent', f'[PRUNING] Updated token estimate after fallback: {self.state.current_conversation_tokens} tokens (was {old_token_count})')
            return
        user_history = self.session.user_history
        log('DEBUG', 'core.session_history', f'session.user_history length: {len(user_history)}')
        log('DEBUG', 'core.session_history', f'session.summary set: {self.session.summary is not None}')
        insertion_idx = self._find_summary_insertion_index(user_history, keep_recent_turns)
        log('DEBUG', 'core.summary', f"insertion_idx={insertion_idx}, keep_recent_turns={keep_recent_turns}")
        log('DEBUG', 'core.pruning', f'Computed insertion_idx={insertion_idx} for keep_recent_turns={keep_recent_turns}')
        other_messages = [msg for msg in user_history if msg.get('role') != 'system']
        turns = self._group_messages_into_turns(other_messages) if other_messages else []
        kept_turns_count = min(keep_recent_turns, len(turns)) if keep_recent_turns > 0 else 0
        log('DEBUG', 'core.pruning', f'Found {len(turns)} turns total, keeping {kept_turns_count} turns')
        if insertion_idx >= len(user_history):
            discarded_msg_count = len(user_history)
        else:
            discarded_msg_count = 0
            for i in range(insertion_idx):
                if user_history[i].get('role') != 'system':
                    discarded_msg_count += 1
        MAX_SUMMARY_LENGTH = 20000
        truncated_summary = summary
        if len(truncated_summary) > MAX_SUMMARY_LENGTH:
            truncated_summary = truncated_summary[:MAX_SUMMARY_LENGTH] + '... [truncated]'
        # Insert summary message into history
        summary_msg = {'role': 'system', 'content': f'Summary of previous conversation: {truncated_summary}', 'summary': True, 'pruning_keep_recent_turns': keep_recent_turns, 'pruning_discarded_msg_count': discarded_msg_count, 'pruning_insertion_idx': insertion_idx}
        if insertion_idx >= len(user_history):
            user_history.append(summary_msg)
            log('DEBUG', 'core.message_insertion', f'Appended summary at end (insertion_idx={insertion_idx} >= len={len(user_history)})')
        else:
            user_history.insert(insertion_idx, summary_msg)
            log('DEBUG', 'core.message_insertion', f'Inserted summary at index {insertion_idx}')
        context_cleared_msg = Message(role='user', content='[SYSTEM NOTIFICATION] Context has been summarized. You now have a fresh context window and full access to tools.', is_system_notification=True)
        # Append unwarning after the tool result (at the end of user_history)
        user_history.append(context_cleared_msg)
        log('DEBUG', 'core.message_insertion', f'Appended context cleared message at end (history length: {len(user_history)})')
        self.session.summary = summary_msg
        self.session.updated_at = datetime.now()
        if self.conversation is not user_history:
            self.conversation = user_history
        log('DEBUG', 'core.context_builder', f"_apply_summary_pruning: clearing context_builder cache, exists={hasattr(self, 'context_builder')}, is None={(self.context_builder if hasattr(self, 'context_builder') else 'no attr')}, has _cached_context={(hasattr(self.context_builder, '_cached_context') if hasattr(self, 'context_builder') and self.context_builder is not None else False)}")
        # Update token estimate AFTER summary insertion
        old_token_count = self.state.current_conversation_tokens
        self._update_conversation_token_estimate()
        # Immediately re-evaluate token state to clear restrictions if below critical
        token_events = self.state.update_token_state(self.state.current_conversation_tokens)
        log('INFO', 'core.token', f"post-summary: tokens={self.state.current_conversation_tokens}, token_state={self.state.token_state.value if hasattr(self.state, 'token_state') else 'N/A'}, turn_state={self.state.turn_state.value if hasattr(self.state, 'turn_state') else 'N/A'}, restrictions_active={self.state.restrictions_active}")
        log('DEBUG', 'core.pruning', f'Summary pruning token change: {old_token_count} -> {self.state.current_conversation_tokens}, summary_idx={insertion_idx}, kept_turns={kept_turns_count}')
        if self.logger and hasattr(self.logger, 'py_logger'):
            log('INFO', 'core.agent', f'[PRUNING] Updated token estimate: {self.state.current_conversation_tokens} tokens (was {old_token_count})')
        log('DEBUG', 'core.pruning', f'_apply_summary_pruning completed. History length: {len(user_history)} messages')
        log('DEBUG', 'core.session_history', f'session.summary exists: {self.session.summary is not None}')
        # Reset emergency mode after a successful summary
        self.context_builder.emergency_mode = False
        self._emergency_retries = 0
        return [ev for ev in token_events if ev['type'] == 'token_recovery']


    def _apply_summary_pruning_fallback(self, summary: str, keep_recent_turns: int):
        """Fallback pruning for when no session is available (legacy behavior).

        This mirrors the main _apply_summary_pruning path: it mutates the existing
        conversation list via insert/append rather than replacing it entirely.
        """
        log('WARNING', 'core.pruning', '[DEBUG_PRUNING] Using fallback pruning (no session)')
        if not self.conversation:
            return
        # Use _find_summary_insertion_index (which uses the shared turn-grouping utility)
        # to find the correct insertion point
        insertion_idx = self._find_summary_insertion_index(self.conversation, keep_recent_turns)
        MAX_SUMMARY_LENGTH = 20000
        truncated_summary = summary
        if len(truncated_summary) > MAX_SUMMARY_LENGTH:
            truncated_summary = truncated_summary[:MAX_SUMMARY_LENGTH] + '... (truncated)'
        summary_msg = {'role': 'system', 'content': f'Summary of previous conversation: {truncated_summary}', 'summary': True, 'pruning_keep_recent_turns': keep_recent_turns, 'pruning_insertion_idx': insertion_idx}
        context_cleared_msg = Message(role='user', content='[SYSTEM NOTIFICATION] Context has been summarized. You now have a fresh context window and full access to tools.', is_system_notification=True)
        # Insert summary at the computed position (mutating the existing list)
        self.conversation.insert(insertion_idx, summary_msg)
        log('DEBUG', 'core.message_insertion', f'Fallback: inserted summary at index {insertion_idx}')
        # Append context-cleared notification at the end
        self.conversation.append(context_cleared_msg)
        log('DEBUG', 'core.message_insertion', f'Fallback: appended context cleared message (history length: {len(self.conversation)})')
        # Invalidate context_builder cache to pick up the new summary
        if hasattr(self, 'context_builder') and self.context_builder is not None and hasattr(self.context_builder, '_cached_context'):
            self.context_builder._cached_context = None
            log('DEBUG', 'core.context_builder', 'Fallback pruning: cleared _cached_context')
        log('DEBUG', 'core.pruning', f'[DEBUG_PRUNING] Fallback pruning: conversation length {len(self.conversation)}')

    def _find_summary_insertion_index(self, user_history: List[Dict[str, Any]], keep_recent_turns: int) -> int:
        """Find index in user_history where summary should be inserted.

        Uses the shared group_messages_into_turns_with_indices utility which
        supports multi-tool-call scenarios (checking ANY message in the turn
        for assistant with tool_calls, not just the last message).

        Returns the index of the first message of the first kept turn.
        If keep_recent_turns is 0 or no turns to keep, returns len(user_history).
        """
        if keep_recent_turns <= 0:
            return len(user_history)
        turns, turn_start_indices = group_messages_into_turns_with_indices(user_history)
        if not turns:
            return len(user_history)
        if keep_recent_turns > len(turns):
            keep_recent_turns = len(turns)
        first_kept_idx = len(turns) - keep_recent_turns
        return turn_start_indices[first_kept_idx]

    def _group_messages_into_turns(self, messages: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
        """Group non-system messages into turns.

        Delegates to the shared group_messages_into_turns utility which provides
        a single source of truth for turn-grouping logic. The shared version
        uses the more robust multi-tool-call approach (checking ANY message in
        the turn for assistant with tool_calls, not just the last message).
        """
        return group_messages_into_turns(messages)

    def reset(self):
        """Reset agent state."""
        pass



    def submit_next_query(self, query: str):
        """Submit next query to waiting agent."""
        pass

    def request_reset(self):
        """Request agent reset."""
        pass

    def _wait_for_next_query(self):
        """Wait for next query."""
        pass

    @classmethod
    def from_preset(cls, preset_name_or_obj, api_key: str='', base_url: str='https://api.deepseek.com', session: Optional['Session']=None, **overrides):
        """Create an Agent instance from a preset configuration."""
        from agent.config.preset import get_preset_loader
        if isinstance(preset_name_or_obj, str):
            loader = get_preset_loader()
            preset = loader.get_preset(preset_name_or_obj)
            if preset is None:
                raise ValueError(f"Preset '{preset_name_or_obj}' not found. Available: {loader.list_presets()}")
        else:
            preset = preset_name_or_obj
        from tools import simplified_tool_classes
        tool_classes = []
        preset_tool_names = set(preset.tools or [])
        for tool_cls in simplified_tool_classes():
            if tool_cls.__name__ in preset_tool_names:
                tool_classes.append(tool_cls)
        config_data = {'api_key': api_key or '', 'base_url': base_url, 'model': preset.model, 'temperature': preset.temperature, 'enabled_tools': list(preset_tool_names), 'system_prompt': preset.system_prompt, 'provider_type': 'openai_compatible', 'max_turns': overrides.get('max_turns', 100), 'detail': overrides.get('detail', 'normal'), 'workspace_path': overrides.get('workspace_path'), 'tool_output_token_limit': overrides.get('tool_output_token_limit', 10000), 'token_monitor_warning_threshold': overrides.get('token_monitor_warning_threshold'), 'token_monitor_critical_threshold': overrides.get('token_monitor_critical_threshold'), 'turn_monitor_enabled': overrides.get('turn_monitor_enabled', True), 'enable_logging': overrides.get('enable_logging', True), 'log_dir': overrides.get('log_dir'), 'log_level': overrides.get('log_level', 'INFO'), 'enable_file_logging': overrides.get('enable_file_logging', True), 'jsonl_format': overrides.get('jsonl_format', True), 'log_categories': overrides.get('log_categories', ['SESSION', 'LLM', 'TOOLS']), 'max_file_size_mb': overrides.get('max_file_size_mb', 10)}
        config_data.update(overrides)
        from agent.config import AgentConfig
        config = AgentConfig(**config_data)
        return cls(config, session=session)