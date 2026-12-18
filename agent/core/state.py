from __future__ import annotations
import enum
from typing import Optional, Dict, Any, Iterable, List
from dataclasses import dataclass, field
import typing
from agent import events as ev
from agent.control_ledger import record, root_here
from agent.logging import log
from thoughtmachine.timeout_constants import (
    SOFT_BUDGET_FALLBACK_SECONDS,
    TIMEOUT_WRITE_ESCAPE_TOOLS,
)

# The ONE write escape hatch set. Only the 'token' row grants it today: the
# ceiling protects the CONTEXT WINDOW and must never strand work that is already
# finished -- a write is bounded input, so letting a prepared edit reach disk
# costs almost nothing, while refusing it loses an entire turn (the agent can
# only paste the patch into chat). NO halt reason grants it: a halt (pause,
# stop, timeout, turn-limit) spends its one grace generation on a single
# Respond and takes no offer to continue. Reads and searches stay refused under
# every restriction reason: they are exactly what grows the context and what a
# yielding agent keeps doing instead of stopping.
#
# ``TIMEOUT_WRITE_ESCAPE_TOOLS`` (the constant this is derived from) keeps
# working untouched: it is imported above, named in the docs, and pinned by
# tests/test_state_timeout.py. This is the sorted tuple the 'token' row is
# built from -- there are no separate allow-list branches left to keep in
# agreement.
WRITE_ESCAPE_TOOLS: tuple[str, ...] = tuple(sorted(TIMEOUT_WRITE_ESCAPE_TOOLS))


@dataclass(frozen=True)
class RestrictionRule:
    """What one restriction reason permits, and how narrow it is.

    ``extra_tools`` is everything the reason grants ON TOP OF the base
    Respond-only set; ``severity`` ranks how narrow the rule is (higher = more
    restrictive) so that when several reasons are live at once the arbitration
    below can pick the narrowest one without any caller hand-ordering names.
    """
    extra_tools: tuple[str, ...] = ()
    severity: int = 0


# The ONE restriction table. Every consumer derives from it: the display
# allow-list (``get_allowed_tools()``), the enforcement gate
# (``is_tool_allowed()``) and the token-critical warning sentence. That is what
# keeps the message and the gate from contradicting each other -- the bug this
# replaced hardcoded "Only the Respond tool is available" in one place and the
# allow-list in another. ``describe_allowed_tools()`` stays the ONLY place tool
# names are turned into prose.
#
# Severities are DECLARED, not inferred from the number of tools: every halt
# reason ('timeout', 'pause', 'turn', 'stop') grants nothing beyond Respond, so
# tool-count could never order them, and a future reason granting a superset
# must still be able to say it is the narrower one.
RESTRICTION_RULES: Dict[str, RestrictionRule] = {
    # Context ceiling: SummarizeTool frees the window, and the write escape
    # hatch lets an already-prepared edit reach disk before the summary lands
    # (reads/searches stay refused -- they are what grows the context).
    'token': RestrictionRule(('SummarizeTool',) + WRITE_ESCAPE_TOOLS, severity=10),
    # Runtime budget spent: a TIMEOUT IS A HALT. A halt spends its one grace
    # generation on a single Respond and grants nothing else -- a summarise is
    # an offer to continue, and a halted turn must not take it (summary belongs
    # to the token ceiling, not to halting). The worker may summarise later,
    # when the main agent re-queries it.
    'timeout': RestrictionRule((), severity=20),
    # Externally paused: wait it out -- nothing to compact or land.
    'pause': RestrictionRule((), severity=30),
    # Turn exhausted: finish now.
    'turn': RestrictionRule((), severity=40),
    # External stop: the fastest halt, and the most final of the known reasons
    # -- so it declares the highest known severity. It has a row of its own so a
    # stop can never fall through to UNKNOWN_RESTRICTION_RULE: a known reason
    # reaching the fail-safe path makes the fail-safe load-bearing, and the next
    # edit to the fail-safe would then silently rewrite stop.
    'stop': RestrictionRule((), severity=50),
}

# The base set every rule is defined against: a restricted agent may always
# answer (yielding is never refused).
BASE_ALLOWED_TOOLS: tuple[str, ...] = ('Respond',)

# Fail-safe for an unattributable reason (unknown, None, non-str): Respond only,
# ranked above every known reason so it always wins arbitration. Otherwise a
# misspelled or future reason would silently re-enable tool access.
UNKNOWN_RESTRICTION_RULE: RestrictionRule = RestrictionRule((), severity=1000)


def restriction_rule(reason: Any) -> RestrictionRule:
    """The rule for `reason`, failing safe to Respond-only when unrecognised."""
    if not isinstance(reason, str):
        return UNKNOWN_RESTRICTION_RULE
    return RESTRICTION_RULES.get(reason, UNKNOWN_RESTRICTION_RULE)


def allowed_tools_for_rule(rule: RestrictionRule) -> List[str]:
    """The allow-list one rule yields: Respond plus that rule's extra tools."""
    return list(BASE_ALLOWED_TOOLS + rule.extra_tools)


def arbitrate_restriction_reasons(reasons: Iterable[Any]) -> Any:
    """Pick the most restrictive of several simultaneously live reasons.

    Most-restrictive-wins, ordered by the severity each reason DECLARES in
    ``RESTRICTION_RULES`` -- never by tool count, and never by the order the
    reasons arrive in. AgentState holds at most one reason today
    (``restriction_reason``, last-writer-wins), so this composes a
    single-element list; it exists so that the rule for COMBINING reasons is
    stated once, next to the table, instead of being re-invented when a second
    reason source appears.

    Returns the winning reason verbatim (callers keep attributing in logs and
    telemetry). An unknown/None reason wins over every known one; ``None`` is
    returned only for an empty input.
    """
    winner: Any = None
    winner_severity = -1
    for reason in reasons:
        severity = restriction_rule(reason).severity
        if severity > winner_severity:
            winner, winner_severity = reason, severity
    return winner


def resolve_restriction_rule(
    owner: Any, default_active: bool = True
) -> Optional[RestrictionRule]:
    """The rule ``owner``'s restriction state resolves to, or None.

    The ONE place a restriction state is turned into a rule: an unbound helper
    rather than a method because ``is_tool_allowed()`` is deliberately called
    on objects that are not AgentState instances at all (a stub, an older
    pickled state, a mock) -- see the fail-closed note there. Both readers
    (``get_allowed_tools()`` for display, ``is_tool_allowed()`` for
    enforcement) go through it, and the live reason is run through
    ``arbitrate_restriction_reasons()`` here, so the rule for COMBINING reasons
    exists in exactly one place.

    `default_active` is the caller's fail-safe for an object with no
    `restrictions_active` attribute, and the two callers deliberately disagree:
    display defaults to UNRESTRICTED (an empty allow-list already means "no
    restriction") while enforcement defaults to RESTRICTED.
    """
    if not getattr(owner, 'restrictions_active', default_active):
        return None
    reason = arbitrate_restriction_reasons(
        [getattr(owner, 'restriction_reason', None)]
    )
    return restriction_rule(reason)


def describe_allowed_tools(allowed: List[str]) -> str:
    """Render an allow-list as the sentence shown to the model.

    The ONE place tool names are turned into prose. Every restriction warning
    must go through here (and hand it ``get_allowed_tools()``), so the message
    can never contradict the gate that actually refuses the call -- the
    divergence bug this replaced hardcoded "Only the Respond tool is
    available" and kept saying it long after the allow-list had changed.
    """
    if not allowed:
        return 'No tools are available.'
    if len(allowed) == 1:
        return f'Only the {allowed[0]} tool is available.'
    return f'Only the following tools are available: {", ".join(allowed)}.'


class TokenState(enum.Enum):
    """Token usage state based on conversation token count."""
    LOW = 'low'
    WARNING = 'warning'
    CRITICAL = 'critical'

class TurnState(enum.Enum):
    """Turn usage state based on turn count."""
    LOW = 'low'
    WARNING = 'warning'
    CRITICAL = 'critical'

class ExecutionState(enum.Enum):
    """Unified execution state for agent and GUI."""
    RUNNING = 'running'
    PAUSING = 'pausing'
    PAUSED = 'paused'
    STOPPED = 'stopped'
    READY = 'ready'

class TimeState(enum.Enum):
    """Time-based execution state based on elapsed runtime."""
    LOW = 'low'
    WARNING = 'warning'
    CRITICAL = 'critical'

class SessionState(enum.Enum):
    """Session state of the agent."""
    NEW = 'new'
    CONTINUING = 'continuing'
    RESETTING = 'resetting'

@dataclass
class AgentState:
    """Encapsulates all agent states with transition logic."""
    config: Any
    logger: Optional[Any] = None
    security_config: Optional[Dict[str, Any]] = None
    token_state: TokenState = TokenState.LOW
    turn_state: TurnState = TurnState.LOW
    time_state: TimeState = TimeState.LOW
    execution_state: ExecutionState = ExecutionState.READY
    session_state: SessionState = SessionState.NEW
    current_conversation_tokens: int = 0
    current_turn: int = 0
    restrictions_pending: bool = False
    restrictions_active: bool = False
    last_token_warning_state: TokenState = TokenState.LOW
    _token_warning_has_fired: bool = False
    last_turn_warning_state: TurnState = TurnState.LOW
    last_time_warning_state: TimeState = TimeState.LOW
    last_token_warning: Optional[str] = None
    last_token_warning_count: int = 0
    last_turn_warning: Optional[str] = None
    last_turn_warning_count: int = 0
    last_time_warning: Optional[str] = None
    last_time_warning_count: int = 0
    timeout_seconds: int = SOFT_BUDGET_FALLBACK_SECONDS
    time_warning_threshold: int = 240
    time_start: Optional[float] = None
    restriction_reason: Optional[str] = None
    _pending_events: List[Dict[str, Any]] = field(default_factory=list)


    def _create_event(self, event_type, data):
        """Create a typed event and convert to legacy dictionary format."""
        event = ev.create_event(event_type, data, source='agent_state')
        legacy_dict = ev.convert_to_legacy_format(event)
        return legacy_dict

    def _format_tokens(self, tokens: int) -> str:
        """Format token count in thousands with 'k' suffix."""
        if tokens >= 1000:
            return f'{tokens // 1000}k'
        return str(tokens)

    def update_token_state(self, total_tokens: int) -> List[Dict[str, Any]]:
        """Update token state based on current token count.
        
        Returns list of events (e.g., warnings) that should be yielded.
        """
        self.current_conversation_tokens = total_tokens
        log('DEBUG', 'pipeline.warning', f'ENTER update_token_state: total_tokens={total_tokens}, current_state={self.token_state.value}, warning_threshold={self.config.token_monitor_warning_threshold}, critical_threshold={self.config.token_monitor_critical_threshold}')
        log('DEBUG', 'core.token', f'total_tokens={total_tokens}, warning_threshold={self.config.token_monitor_warning_threshold}, critical_threshold={self.config.token_monitor_critical_threshold}')
        # NO BUDGET DECLARED = NO LADDER.  Both thresholds are None when the
        # operator set neither ``token_limit`` nor an explicit threshold, and
        # comparing an int against None would raise.  Monitoring is then
        # DISABLED -- silently, permanently LOW -- rather than comparing the
        # conversation against a number nobody declared.  A context-length
        # rejection from the provider is what surfaces a missing/too-small
        # budget (see agent/core/context_overflow.py).
        warning_threshold = self.config.token_monitor_warning_threshold
        critical_threshold = self.config.token_monitor_critical_threshold
        if warning_threshold is None or critical_threshold is None:
            self.token_state = TokenState.LOW
            self.last_token_warning_state = TokenState.LOW
            return []
        if total_tokens < warning_threshold:
            new_state = TokenState.LOW
        elif total_tokens < critical_threshold:
            new_state = TokenState.WARNING
        else:
            new_state = TokenState.CRITICAL
        old_state = self.token_state
        self.token_state = new_state
        events = []
        state_order = {TokenState.LOW: 0, TokenState.WARNING: 1, TokenState.CRITICAL: 2}
        
        # ── Upward transitions: fire warning/critical events ──
        if state_order[new_state] > state_order[old_state] and (new_state in (TokenState.WARNING, TokenState.CRITICAL)):
            should_fire = False
            if new_state == TokenState.CRITICAL:
                # CRITICAL always fires regardless of previous WARNING,
                # but not if we already fired a CRITICAL event.
                should_fire = (self.last_token_warning_state != TokenState.CRITICAL)
            elif new_state == TokenState.WARNING:
                # WARNING fires only if no warning/critical has fired yet in this cycle
                should_fire = not self._token_warning_has_fired
            
            if should_fire:
                log('DEBUG', 'pipeline.warning', f'WARNING DETECTED: transitioning {old_state.value} -> {new_state.value} at {total_tokens} tokens')
                if new_state == TokenState.WARNING:
                    formatted = self._format_tokens(total_tokens)
                    critical_formatted = self._format_tokens(self.config.token_monitor_critical_threshold)
                    warning = (
                        f'**Token usage warning: Conversation is nearing context window limits** ({formatted} tokens). '
                        f'Critical threshold is at {critical_formatted} tokens. '
                        f'This is not a problem: simply use SummarizeTool to summarize the session and keep a number of recent turns. '
                        f'The summary will free up the context window and you can continue working smoothly. '
                        f'Tip: For long-running tasks, store intermediate results and subtask status in KnowledgeBase '
                        f'to avoid losing context when summarizing.'
                    )
                else:
                    formatted = self._format_tokens(total_tokens)
                    # Rendered from the SAME table row the allow-list uses, so
                    # the sentence cannot drift from what is actually permitted.
                    _token_allowed = ', '.join(
                        allowed_tools_for_rule(restriction_rule('token'))
                    )
                    warning = f'Token usage is at the critical threshold ({formatted} tokens). Please summarize to reduce context size or complete work. Only {_token_allowed} are available; reads and searches stay disabled.'
                self.last_token_warning = warning
                self.last_token_warning_count = total_tokens
                self.last_token_warning_state = new_state
                self._token_warning_has_fired = True
                if self.logger:
                    self.logger.log_token_warning(old_state.value, new_state.value, total_tokens, warning)
                log('DEBUG', 'pipeline.warning', f'CREATED token_warning event: old={old_state.value}, new={new_state.value}, count={total_tokens}')
                log('DEBUG', 'pipeline.hops', f'[PIPELINE:HOPS] CREATED token_warning event: old={old_state.value}, new={new_state.value}, count={total_tokens}')
                token_warning_data = {'old_state': old_state.value, 'new_state': new_state.value, 'token_count': total_tokens, 'warning_message': warning, 'state': new_state.value}
                events.append(self._create_event('token_warning', token_warning_data))

        # ── Downward transition: recovery event when tokens drop back to safe level ──
        if new_state == TokenState.LOW and old_state in (TokenState.WARNING, TokenState.CRITICAL) and self._token_warning_has_fired:
            recovery_message = 'Token usage has returned to safe levels after summarization.'
            log('DEBUG', 'pipeline.warning', f'TOKEN RECOVERY: transitioning {old_state.value} -> {new_state.value} at {total_tokens} tokens')
            log('DEBUG', 'pipeline.hops', f'[PIPELINE:HOPS] CREATED token_recovery event: old={old_state.value}, new={new_state.value}, count={total_tokens}')
            self.last_token_warning_state = TokenState.LOW
            self._token_warning_has_fired = False
            token_recovery_data = {
                'old_state': old_state.value,
                'new_state': new_state.value,
                'token_count': total_tokens,
                'recovery_message': recovery_message,
            }
            events.append(self._create_event('token_recovery', token_recovery_data))

        # Immediate restriction activation: no grace turn
        if self.token_state == TokenState.CRITICAL:
            self.restrictions_active = True
            self.restrictions_pending = False
            self.restriction_reason = 'token'
        elif self.token_state != TokenState.CRITICAL and self.turn_state == TurnState.LOW:
            self.restrictions_pending = False
            if self.restriction_reason == 'token':
                self.restrictions_active = False
                self.restriction_reason = None

        if new_state == TokenState.LOW and not self._token_warning_has_fired:
            self.last_token_warning_state = TokenState.LOW
        log('DEBUG', '[STATE_OBSERVE]', f"token low-no-recovery: last_token_warning_state reset to LOW (has_fired={self._token_warning_has_fired})")
        log('DEBUG', '[STATE_OBSERVE]', f"token: {old_state.value}→{new_state.value} | tokens={total_tokens} | thresholds=({self.config.token_monitor_warning_threshold},{self.config.token_monitor_critical_threshold}) | event={'token_warning' if any(e.get('type')=='token_warning' for e in events) else 'token_recovery' if any(e.get('type')=='token_recovery' for e in events) else 'none'} | has_fired={self._token_warning_has_fired}")
        return events

    def update_time_state(self, elapsed_seconds: float) -> List[Dict[str, Any]]:
        """Update time state based on elapsed runtime.

        Compares elapsed runtime against configured timeout thresholds.
        Issues a single warning when elapsed passes the warning threshold
        and activates restrictions when elapsed passes the critical threshold.

        Returns list of events (e.g., warnings) that should be yielded.
        """
        if not hasattr(self.config, 'time_monitor_enabled') or not self.config.time_monitor_enabled:
            self.time_state = TimeState.LOW
            return []

        timeout = getattr(self.config, 'timeout_seconds', self.timeout_seconds)
        warning_at = getattr(self.config, 'time_warning_threshold', self.time_warning_threshold)
        log('DEBUG', 'pipeline.warning', f'ENTER update_time_state: elapsed={elapsed_seconds:.1f}s, timeout={timeout}, warning_at={warning_at}')

        # Defensive: if warning_at >= timeout, skip WARNING and go straight to CRITICAL
        if warning_at >= timeout:
            if elapsed_seconds < timeout:
                new_state = TimeState.LOW
            else:
                new_state = TimeState.CRITICAL
        elif elapsed_seconds < warning_at:
            new_state = TimeState.LOW
        elif elapsed_seconds < timeout:
            new_state = TimeState.WARNING
        else:
            new_state = TimeState.CRITICAL

        old_state = self.time_state
        self.time_state = new_state
        events = []

        state_order = {TimeState.LOW: 0, TimeState.WARNING: 1, TimeState.CRITICAL: 2}
        if state_order[new_state] > state_order[old_state] and self.last_time_warning_state != new_state:
            log('DEBUG', 'pipeline.warning', f'WARNING: time warning at {elapsed_seconds:.1f}s, new_state={new_state.value}')
            if new_state == TimeState.WARNING:
                remaining = timeout - elapsed_seconds
                warning = (
                    f'**Time warning**: Agent has been running for '
                    f'{elapsed_seconds:.1f}s ({remaining:.1f}s remaining before timeout). '
                    f'Tool restrictions will be applied when the timeout is reached.'
                )
            else:
                # Set the restriction BEFORE composing the sentence, then
                # DERIVE the sentence from get_allowed_tools(): the prose and
                # the gate that refuses the call are then the same decision,
                # so they cannot drift apart (no second hardcoded tool list).
                self.restrictions_active = True
                self.restrictions_pending = False
                self.restriction_reason = 'timeout'
                warning = (
                    f'**Time critical**: Agent has exceeded the timeout '
                    f'({timeout}s). Tool restrictions are now active. '
                    f'{describe_allowed_tools(self.get_allowed_tools())} '
                    f'Please finish your work and respond immediately.'
                )
            self.last_time_warning = warning
            self.last_time_warning_count = int(elapsed_seconds)
            self.last_time_warning_state = new_state

            # The 'timeout' restriction itself was set just above, before the
            # warning sentence was derived from it (single mutation site).

            if self.logger:
                self.logger.log_time_warning(old_state.value, new_state.value, elapsed_seconds, warning)

            log('DEBUG', 'pipeline.warning', f'CREATED time_warning event: old={old_state.value}, new={new_state.value}, elapsed={elapsed_seconds:.1f}s')
            time_warning_data = {
                'old_state': old_state.value,
                'new_state': new_state.value,
                'elapsed_seconds': elapsed_seconds,
                'warning_message': warning,
                'state': new_state.value,
            }
            events.append(self._create_event('time_warning', time_warning_data))

        if new_state == TimeState.LOW:
            self.last_time_warning_state = TimeState.LOW
            # Time returned to LOW — this monitor clears its own restrictions
            # (mirrors the turn/token LOW branches; timeout is NOT a hard stop
            # for the rest of the turn). Do NOT clear restrictions set by
            # other monitors (reason != 'timeout').
            if self.restriction_reason == 'timeout':
                self.restrictions_active = False
                self.restrictions_pending = False
                self.restriction_reason = None

        log('DEBUG', '[STATE_OBSERVE_TIME]', f"time: {old_state.value}→{new_state.value} | elapsed={elapsed_seconds} | timeout={self.config.timeout_seconds} | event={'time_warning' if events else 'none'}")
        return events

    def update_turn_state(self, current_turn: int) -> List[Dict[str, Any]]:
        """Update turn state based on current turn count.

        Two-stage restriction:
          - WARNING at max_turns-8: agent is warned but tools are NOT restricted.
          - CRITICAL at max_turns-5: tool restrictions activate (only Respond allowed).

        Returns list of events (e.g., warnings) that should be yielded.
        """
        self.current_turn = current_turn
        if not self.config.turn_monitor_enabled:
            self.turn_state = TurnState.LOW
            return []
        max_turns = self.config.max_turns
        log('DEBUG', 'pipeline.warning', f'ENTER update_turn_state: current_turn={current_turn}, max_turns={max_turns}')

        # Compute thresholds — guard against small max_turns
        critical_turn = max(max_turns - 5, 1) if max_turns >= 2 else max_turns
        warning_turn = max(max_turns - 8, 0) if max_turns >= 8 else 0

        if current_turn >= critical_turn:
            new_state = TurnState.CRITICAL
        elif current_turn >= warning_turn:
            new_state = TurnState.WARNING
        else:
            new_state = TurnState.LOW

        old_state = self.turn_state
        self.turn_state = new_state
        events = []

        # ── WARNING: message only, no restrictions ─────────────────────
        if new_state == TurnState.WARNING and old_state != TurnState.WARNING and self.last_turn_warning_state != TurnState.WARNING:
            log('DEBUG', 'pipeline.warning', f'WARNING: turn warning fired at {current_turn}/{max_turns}')
            warning = (
                f'**Turn limit warning**: You are running out of turns ({current_turn}/{max_turns}). '
                f'Please finish your work and prepare a final response.'
            )
            self.last_turn_warning = warning
            self.last_turn_warning_count = current_turn
            self.last_turn_warning_state = TurnState.WARNING
            if self.logger:
                self.logger.log_turn_warning(old_state.value, new_state.value, current_turn, warning)
            log('DEBUG', 'pipeline.warning', f'CREATED turn_warning event: old={old_state.value}, new={new_state.value}, count={current_turn}')
            turn_warning_data = {'old_state': old_state.value, 'new_state': new_state.value, 'turn_count': current_turn, 'warning_message': warning, 'state': new_state.value}
            events.append(self._create_event('turn_warning', turn_warning_data))

        # ── CRITICAL: restrictions active, only Respond allowed ────────
        if new_state == TurnState.CRITICAL and old_state != TurnState.CRITICAL:
            log('DEBUG', 'pipeline.warning', f'CRITICAL: turn critical fired at {current_turn}/{max_turns}')
            self.restrictions_active = True
            self.restrictions_pending = False
            self.restriction_reason = 'turn'
            warning = (
                f'**Turn limit critical**: You are at turn {current_turn}/{max_turns}. '
                f'Tool restrictions are now active. Only Respond is available. '
                f'Please provide your final answer now.'
            )
            self.last_turn_warning = warning
            self.last_turn_warning_count = current_turn
            self.last_turn_warning_state = TurnState.CRITICAL
            if self.logger:
                self.logger.log_turn_warning(old_state.value, new_state.value, current_turn, warning)
            log('DEBUG', 'pipeline.warning', f'CREATED turn_warning event (CRITICAL): old={old_state.value}, new={new_state.value}, count={current_turn}')
            turn_warning_data = {'old_state': old_state.value, 'new_state': new_state.value, 'turn_count': current_turn, 'warning_message': warning, 'state': new_state.value}
            events.append(self._create_event('turn_warning', turn_warning_data))

        # ── LOW: clear restrictions (only if reason is 'turn') ─────────────────
        # IMPORTANT: Do NOT clear restrictions set by other monitors (e.g.
        # 'timeout' from time_state, 'token' from token_state). Each monitor
        # is responsible for clearing its own restrictions only.
        if new_state == TurnState.LOW:
            self.last_turn_warning_state = TurnState.LOW
            if self.restriction_reason == 'turn':
                self.restrictions_active = False
                self.restrictions_pending = False
                self.restriction_reason = None

        return events
    def set_execution_state(self, new_state: ExecutionState) -> List[Dict[str, Any]]:
        """Transition to a new execution state.
        
        Returns list of events (e.g., state change notifications).
        """
        old_state = self.execution_state
        self.execution_state = new_state
        if self.logger:
            self.logger.log_execution_state_change(old_state.value, new_state.value)
        execution_state_data = {'old_state': old_state.value, 'new_state': new_state.value}
        return [self._create_event('execution_state_change', execution_state_data)]

    def set_session_state(self, new_state: SessionState) -> List[Dict[str, Any]]:
        """Transition to a new session state.
        
        Returns list of events (e.g., session notifications).
        """
        old_state = self.session_state
        self.session_state = new_state
        if self.logger:
            self.logger.log_session_state_change(old_state.value, new_state.value)
        session_state_data = {'old_state': old_state.value, 'new_state': new_state.value}
        return [self._create_event('session_state_change', session_state_data)]

    def reset(self) -> List[Dict[str, Any]]:
        """Reset all states to initial values.

        Returns list of events for the reset.
        """
        events = []
        self.token_state = TokenState.LOW
        self.current_conversation_tokens = 0
        self.last_token_warning_state = TokenState.LOW
        self._token_warning_has_fired = False
        self.last_token_warning = None
        self.last_token_warning_count = 0
        self.restrictions_pending = False
        self.restrictions_active = False
        self.restriction_reason = None
        self.turn_state = TurnState.LOW
        self.current_turn = 0
        self.last_turn_warning_state = TurnState.LOW
        self.last_turn_warning = None
        self.last_turn_warning_count = 0
        self.time_state = TimeState.LOW
        self.time_start = None
        self.last_time_warning_state = TimeState.LOW
        self.last_time_warning = None
        self.last_time_warning_count = 0
        events.extend(self.set_execution_state(ExecutionState.READY))
        events.extend(self.set_session_state(SessionState.NEW))
        return events

    def restrict(self, reason: str) -> bool:
        """Enter restricted mode, attributing it to `reason`.

        `reason` must be a non-empty string ('token', 'turn', 'timeout',
        'pause', ...). It is what get_allowed_tools() keys the allow-list
        off, so a falsy or blank reason is rejected with ValueError rather
        than left unattributable.

        Returns True only when the state actually changed. This is
        last-writer-wins: a repeat call with the same reason is a no-op
        (returns False), a different reason re-attributes the restriction
        (returns True).

        Safe to call from another thread: no lock is taken, each attribute
        write is individually atomic and every reader tolerates the
        intermediate mixture. Correctness under concurrent use comes from
        ownership on clear, not from mutual exclusion -- see
        clear_restriction().
        """
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError('restrict() requires a non-empty reason string')
        was_active = bool(getattr(self, 'restrictions_active', False))
        was_reason = getattr(self, 'restriction_reason', None)
        already = was_active and was_reason == reason
        self.restrictions_active = True
        self.restrictions_pending = False
        self.restriction_reason = reason
        # Control-plane instrumentation (Gen 61 dispatch 13). Diagnostic only:
        # logged so the mutation site's state identity can be compared with the
        # identity seen by ToolExecutor's dispatch gate. Removed once the
        # propagation question is answered. AgentState carries no session id;
        # the join key is the id() stamped here.
        log('INFO', '[CONTROL_PLANE_STATE]',
            f'event=restriction-set reason={reason} state_id={id(self)} '
            f'restrictions_active={self.restrictions_active} '
            f'restriction_reason={self.restriction_reason}')
        record("restriction_set", reason=reason,
               outcome="noop" if already else "applied",
               root=root_here())
        return not already

    def clear_restriction(self, reason: Optional[str] = None, *,
                          workspace_id: Optional[str] = None,
                          session_id: Optional[str] = None,
                          actor: Optional[str] = None) -> bool:
        """Leave restricted mode, optionally only if `reason` owns it.

        Without `reason` the restriction is cleared unconditionally -- the
        owner-agnostic exit. With `reason` it is only cleared when
        `restriction_reason` matches, so a subsystem that pauses the agent
        can never release a token/timeout restriction it does not own.

        Returns True only when it actually cleared the restriction; False
        when the state was already idle or when the restriction belongs to
        a different reason.

        Safe to call from another thread: no lock is taken, each attribute
        write is individually atomic, and ownership-on-clear is exactly
        what stops one caller from clobbering another's restriction.

        `workspace_id` / `session_id` / `actor` are passed EXPLICITLY through
        to every ``restriction_release`` ledger record. AgentState holds no
        session, so it cannot resolve them itself, and its callers are not
        always inside a control-ledger scope (a ContextVar does NOT cross a
        thread boundary -- see ``agent/control_ledger.py``): relying on the
        ambient scope alone meant the release line was DROPPED (fail-closed,
        no workspace_id) whenever the release ran on a thread that had not
        opened one. Leaving one of these as ``None`` keeps the old behaviour
        for it -- ``record()`` still falls back to the ambient scope.
        """
        was_active = bool(getattr(self, 'restrictions_active', False))
        was_pending = bool(getattr(self, 'restrictions_pending', False))
        was_reason = getattr(self, 'restriction_reason', None)
        if not was_active and not was_pending and was_reason is None:
            record("restriction_release", outcome="noop",
                   workspace_id=workspace_id, session_id=session_id,
                   actor=actor,
                   root=root_here(),
                   extra={"was_active": was_active,
                          "was_pending": was_pending,
                          "was_reason": was_reason})
            return False
        if reason is not None and was_reason != reason:
            # The silent refusal: until this line, a subsystem that tried to
            # release a restriction it did not own left no witness anywhere.
            record("restriction_release", outcome="refused", reason=reason,
                   workspace_id=workspace_id, session_id=session_id,
                   actor=actor,
                   root=root_here(),
                   extra={"owner": was_reason, "requested": reason})
            return False
        self.restrictions_active = False
        self.restrictions_pending = False
        self.restriction_reason = None
        record("restriction_release", outcome="applied", reason=reason,
               workspace_id=workspace_id, session_id=session_id,
               actor=actor,
               root=root_here(),
               extra={"was_active": was_active,
                      "was_pending": was_pending,
                      "owner": was_reason})
        return True

    def get_allowed_tools(self) -> List[str]:
        """Get list of allowed tool names based on current states.

        Returns an empty list when the state is unrestricted (callers treat
        an empty allow-list as "no restriction"). When restrictions_active
        is True the allow-list is chosen strictly by restriction_reason:

        - 'turn': Only Respond is allowed (agent must finish immediately).
        - 'timeout': Only Respond is allowed. A timeout is a HALT: it spends
          its one grace generation on a single Respond and takes no offer to
          continue, so SummarizeTool and the write escape are refused here.
          Summary is the token ceiling's mechanism and has nothing to do with
          halting; a timed-out worker may summarise later, when the main agent
          re-queries it.
        - 'pause': Only Respond is allowed (externally paused; wait it out).
        - 'stop': Only Respond is allowed (the fastest, most final halt: no
          grace respond, no compaction, no write escape).
        - 'token': Respond + SummarizeTool + WRITE_ESCAPE_TOOLS (SummarizeTool
          needed to reduce context). The ceiling protects the CONTEXT WINDOW,
          so reads and searches stay refused -- they are what grows it -- but a
          prepared write must still reach disk: refusing it strands a finished
          turn. This is the ONLY reason that grants the escape set.
        - anything else (unknown, None, empty string): Only Respond.

        Display-only: enforcement happens in ``is_tool_allowed()``. Both read
        the same ``RESTRICTION_RULES`` row through
        ``resolve_restriction_rule()``, so the two cannot answer differently --
        the tool-rejection prose in ``agent/core/tool_executor.py`` renders its
        ``Allowed:`` line directly from this method, and so do the restriction
        warnings.

        An unattributable reason (see ``restriction_rule()``) must never grant
        a broader allow-list than the narrowest one, otherwise a misspelled or
        future reason would silently re-enable tool access.
        """
        rule = resolve_restriction_rule(self, default_active=False)
        if rule is None:
            return []
        return allowed_tools_for_rule(rule)

    def is_tool_allowed(self, tool_name: str) -> bool:
        """Check if a specific tool is allowed in current state.

        Fail-closed by construction (docs/CONTROL_PLANE.md 6.3 Option B):
        the decision is computed here from `restrictions_active` and
        `restriction_reason` -- never from an empty allow-list.
        `get_allowed_tools()` remains display-only, but resolves the SAME rule
        (see ``resolve_restriction_rule()``), so the two cannot disagree.

        A missing `restrictions_active` attribute is treated as RESTRICTED
        (Respond-only), not as unrestricted. The prior implementation read
        `getattr(..., False)` through `get_allowed_tools()` and then treated
        `[]` as "allow everything", so any object without the attribute --
        an older pickled state, a stub, a state-class refactor, a mock --
        silently became a fully-armed agent.
        """
        if not getattr(self, 'restrictions_active', True):
            return True
        rule = resolve_restriction_rule(self, default_active=True)
        if rule is None:
            return True
        return tool_name in allowed_tools_for_rule(rule)
