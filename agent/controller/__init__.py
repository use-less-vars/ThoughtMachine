import threading
import time
import os
import sys
import queue
import traceback
import uuid
from agent.config import AgentConfig
from agent import Agent
from typing import Optional, Callable, List, Dict, Any
from agent.logging import log
from agent.core.state import ExecutionState
from thoughtmachine.security import cancel_pending_prompts
from tools.cancellation import bind_pause_event, bind_stop_event


def _queue_payload(query, images=None):
    """Build the query-queue item: ``(query, images)``.

    The queue carries BOTH the query text and the optional image METADATA
    list, so a payload can never be paired with the wrong turn.  Plain
    sentinel strings ('[STOP]', '[RESET]', '[RESTART_AFTER_CONFIG]') are
    still queued bare; :func:`_split_queue_payload` normalises both forms.
    """
    return (query, images)


def _split_queue_payload(item):
    """Inverse of :func:`_queue_payload`:: ``(query, images_or_None)``.

    Accepts the legacy bare-string form (sentinel commands) and returns
    ``(item, None)`` for it.
    """
    if isinstance(item, tuple) and len(item) == 2:
        return item[0], item[1]
    return item, None


class AgentController:
    """
    Runs the agent in a background thread and provides thread‑safe control
    via start/stop/pause/resume and a queue for receiving events.

    Properties
    ----------
    is_busy : bool
        True when the agent is RUNNING or PAUSING.
        Safe to call from synchronous code (WebSocket handlers, etc.).
        Returns False when state is READY or no agent exists.
        Note: This reads the agent's ExecutionState which is set asynchronously
        inside the background thread. After start() returns, the agent thread
        may not have reached RUNNING yet; consumers that need to poll should
        allow a brief settling period or rely on the controller's own _running
        flag for the synchronous "thread is alive" check.
    """
    def __init__(self):
        self.event_queue = queue.Queue()
        self.stop_event = threading.Event()
        # Canonical pause-REQUESTED signal: cleared = running, set = paused
        # (normal cancel polarity, so a blocked Event.wait() means "interrupted").
        # Created CLEARED: a fresh controller is running, not paused.
        self.pause_event = threading.Event()
        # Hard stop: unlike stop()/shutdown(), this only truncates the running
        # turn. It is checked by the agent mid-stream via halt_check.
        self.halt_event = threading.Event()
        self.thread = None
        self._running = False
        self._agent_override = None
        self.agent = None
        self.current_session_id = None
        self.query_queue = queue.Queue()
        self._keep_alive = True
        self._pause_requested = False
        self._processing_query = False
        self._agent_creation_failed: bool = False
        self._pending_config: Optional[AgentConfig] = None
        # Plain Python callbacks (non-Qt consumers like Web UI)
        self._config: Optional[AgentConfig] = None
        self._event_callbacks: List[Callable[[Dict[str, Any]], None]] = []

    def set_event_callback(self, callback: Callable[[Dict[str, Any]], None]) -> None:
        """
        Register a plain Python callback for events.
        Unlike the pyqtSignal, this works without a Qt event loop.
        """
        if callback not in self._event_callbacks:
            self._event_callbacks.append(callback)

    def _cleanup_if_thread_dead(self):
        """Check if background thread is dead and reset state if needed."""
        log('DEBUG', 'core.controller', f"_cleanup_if_thread_dead called, thread={('alive' if self.thread and self.thread.is_alive() else 'dead/None')}")
        if self.thread is not None and (not self.thread.is_alive()):
            log('DEBUG', 'core.controller', f'Thread dead, cleaning up state')
            self._running = False
            self.thread = None
            self.agent = None
            self._keep_alive = True
            self._pause_requested = False
            self._processing_query = False
            log('DEBUG', 'core.controller', f'Cleaned up dead thread, _running={self._running}')

    def reset(self):
        """Reset controller to initial state, clearing all queues and events."""
        log('DEBUG', 'core.controller', 'reset() called')
        while True:
            try:
                self.event_queue.get_nowait()
            except queue.Empty:
                break
        while True:
            try:
                self.query_queue.get_nowait()
            except queue.Empty:
                break
        self.stop_event.clear()
        self.halt_event.clear()
        self.pause_event.clear()
        self.thread = None
        self._running = False
        self.agent = None
        self._keep_alive = True
        self._pause_requested = False
        self._processing_query = False
        self.current_session_id = None
        log('DEBUG', 'core.controller', f'Reset to initial state')

    @property
    def is_busy(self) -> bool:
        """True when the agent is RUNNING or PAUSING.

        Safe to call from synchronous code (WebSocket handlers, etc.).
        Returns False when state is READY or no agent exists.
        """
        if self.agent is None:
            return False
        return self.agent.state.execution_state in (ExecutionState.RUNNING, ExecutionState.PAUSING)

    @property
    def is_running(self):
        """Return True if the agent thread is alive and not shutting down."""
        if not self._running:
            log('DEBUG', 'core.controller', f'is_running: _running=False, returning False (thread alive={(self.thread.is_alive() if self.thread else False)})')
            return False
        if self.thread is not None and self.thread.is_alive():
            log('DEBUG', 'core.controller', f'is_running: thread alive, returning True (_running={self._running}, pause_requested={self.pause_event.is_set()}, _pause_requested={self._pause_requested})')
            return True
        log('DEBUG', 'core.controller', f'is_running: thread dead or None, cleaning up (thread={self.thread})')
        self._cleanup_if_thread_dead()
        log('DEBUG', 'core.controller', f'is_running: after cleanup, _running={self._running}')
        return self._running

    def get_config(self):
        """Return the current AgentConfig being used."""
        return self._config

    # ── New unified API ────────────────────────────────────────────────────

    def set_session(self, session, config: AgentConfig) -> None:
        """
        Store a session and config for later use by process_query().

        Call this before the first process_query() call to configure
        the session the agent should use.

        Args:
            session: A Session instance (with user_history, session_id, etc.).
            config: An AgentConfig instance (api_key, model, etc.).
        """
        self._session = session
        self._config = config
        self._agent_override = None
        self.current_session_id = session.session_id if session is not None else None
        log('DEBUG', 'core.controller',
            f'set_session: session_id={self.current_session_id}, '
            f'config provider={config.provider_type}, model={config.model}')

    def update_config(self, config: AgentConfig) -> None:
        """
        Set a pending configuration update.

        If the agent already exists the update is forwarded via the
        mailbox pattern; otherwise it is stored and picked up when
        process_query() starts a new thread.

        Args:
            config: New AgentConfig to apply.
        """
        self._config = config
        if self.agent is not None:
            self.agent.request_config_update(config)
            log('DEBUG', 'core.controller',
                f'update_config: forwarded to agent, provider={config.provider_type}')
        else:
            log('DEBUG', 'core.controller',
                f'update_config: stored for next start, provider={config.provider_type}')

    def process_query(self, query: str, images: Optional[list] = None) -> None:
        """
        Unified entry point for submitting a query to the agent.

        Automatically handles three scenarios:

        1. **No agent exists** – starts a new background thread with
           the session and config previously stored via set_session().

        2. **Thread is alive** (possibly paused) – resumes the agent
           and queues the query so it is processed on the next turn.

        3. **Thread is dead** – cleans up stale state and starts
           a fresh thread.

        Call ``set_session(session, config)`` once before the first
        ``process_query()`` call.

        Args:
            query: The user query string.
            images: Optional image METADATA list (id/media_type/width/height),
                forwarded with the query to ``Agent.process_query``.  The
                bytes never travel: they live in the process-wide image store.
        """
        self._cleanup_if_thread_dead()

        if self.agent is None:
            # ── Scenario 1: No agent — start fresh thread ──
            self.stop_event.clear()
            self.halt_event.clear()
            self.pause_event.clear()
            self._keep_alive = True
            self._pause_requested = False
            self._processing_query = False
            self._query = query
            self.current_session_id = (
                self._session.session_id
                if getattr(self, '_session', None) is not None
                else None
            )
            self.query_queue.put(_queue_payload(query, images))
            # Daemon thread: if the agent hangs on a long LLM call during
            # shutdown, this allows the process to still exit without waiting.
            # The 5-second join in shutdown() is best-effort graceful exit.
            self.thread = threading.Thread(target=self._run, daemon=True)
            # _running will be set to True by _run() after Agent() succeeds
            log('DEBUG', 'core.controller',
                f'process_query: starting new thread for query={query[:80]!r}...')
            self.thread.start()

        elif self.thread is not None and self.thread.is_alive():
            # ── Scenario 2: Thread alive — continue session ──
            if self.agent is None:
                raise RuntimeError(
                    'Agent is None (creation failed). Cannot process query.'
                )
            log('DEBUG', 'core.controller',
                f'process_query: continuing alive thread, query={query[:80]!r}...')
            self.resume()
            self.query_queue.put(_queue_payload(query, images))

        else:
            # ── Scenario 3: Thread dead — restart fresh ──
            log('DEBUG', 'core.controller',
                'process_query: thread dead, cleaning up and restarting')
            self._running = False
            self.thread = None
            self.agent = None
            self.stop_event.clear()
            self.halt_event.clear()
            self.pause_event.clear()
            self._keep_alive = True
            self._pause_requested = False
            self._processing_query = False
            self._query = query
            self.current_session_id = (
                self._session.session_id
                if getattr(self, '_session', None) is not None
                else None
            )
            self.query_queue.put(_queue_payload(query, images))
            self.thread = threading.Thread(target=self._run, daemon=True)
            self._running = True
            self.thread.start()

    # ── Deprecated wrappers ───────────────────────────────────────────────

    def start(self, query: str, config: AgentConfig=None, session=None, preset_name: str=None, images=None, **overrides):
        """
        Start the agent with the given query and configuration.

        Args:
            query: The user query string.
            config: An AgentConfig instance (api_key, model, etc.). Mutually exclusive with preset_name.
            session: Optional Session instance to associate with this run (for history persistence).
            preset_name: Name of a preset to use instead of config. If provided, config is ignored.
            images: Optional image METADATA list (id/media_type/width/height) travelling
                with the query; the image bytes stay in the process-wide store.
            **overrides: Additional config overrides when using preset_name.
        """
        log('WARNING', 'core.controller', 'start() is deprecated. Use set_session() + process_query() instead.')
        log('INFO', 'core.controller', 'controller.start() ENTERED')
        log('INFO', 'core.controller', f'start called with query={query[:80]!r}..., config type={type(config).__name__}, session={session.session_id if session else None}, preset_name={preset_name!r}')
        self._cleanup_if_thread_dead()
        if self._running:
            if self.thread is not None and self.thread.is_alive() and self._keep_alive:
                # Thread exists and is in keep-alive mode; route to continue_session.
                self.continue_session(query, images=images)
                return
            raise RuntimeError('Agent is already running. Stop it first.')
        self.stop_event.clear()
        self.halt_event.clear()
        self.pause_event.clear()
        self._keep_alive = True
        self._pause_requested = False
        self._processing_query = False
        if preset_name is not None:
            if config is not None:
                raise ValueError('Cannot specify both config and preset_name')
            from agent import Agent
            agent = Agent.from_preset(preset_name, session=session, **overrides)
            resolved_config = agent.config
            self._agent_override = agent
        else:
            if config is None:
                raise ValueError('Must provide either config or preset_name')
            resolved_config = config
            self._agent_override = None
        if preset_name is not None:
            log('DEBUG', 'core.controller', f"[CONTROLLER start] preset agent id={id(agent)}, session={session.session_id if session else 'None'}")
        else:
            log('DEBUG', 'core.controller', f"[CONTROLLER start] config mode, _agent_override reset, session={session.session_id if session else 'None'}")
        self._query = query
        self._config = resolved_config
        self._session = session
        self.current_session_id = session.session_id if session is not None else None
        self.query_queue.put(_queue_payload(query, images))
        # Daemon thread: if the agent hangs on a long LLM call during
        # shutdown, this allows the process to still exit without waiting.
        # The 5-second join in shutdown() is best-effort graceful exit.
        self.thread = threading.Thread(target=self._run, daemon=True)
        # _running will be set to True by _run() after Agent() succeeds
        log('DEBUG', 'core.controller', 'start(): thread starting')
        self.thread.start()
        log('DEBUG', 'core.controller', 'start(): thread.start() returned')

    def shutdown(self) -> None:
        """
        Shut down the controller thread completely.

        Sets _keep_alive = False, signals the thread to stop via '[STOP]' sentinel,
        and waits up to 5 seconds for graceful exit.
        """
        cancel_pending_prompts()
        log('DEBUG', 'core.controller', 'shutdown() called')
        self._keep_alive = False
        self.query_queue.put('[STOP]')
        if self.thread is not None and self.thread.is_alive():
            self.thread.join(timeout=5.0)
            if self.thread.is_alive():
                log('WARNING', 'core.controller',
                    'shutdown(): thread did not exit within 5s timeout')
            else:
                log('DEBUG', 'core.controller', 'shutdown(): thread exited cleanly')
        self._running = False

    def stop(self):
        """Request the agent to stop completely (shuts down the thread)."""
        log('DEBUG', 'core.controller', 'stop() called - delegating to shutdown()')
        self.shutdown()

    def request_halt(self):
        """
        Request a HARD stop of the currently running turn only.

        Unlike stop(), this does not shut the controller down: it sets the
        halt flag the agent polls mid-stream, so the running turn is
        truncated and its partial content is committed. The thread, session
        and conversation survive for the next query.
        """
        log('DEBUG', 'core.controller', 'request_halt() called - truncating current turn only')
        self.halt_event.set()

    def continue_session(self, query: str, images=None):
        """Submit a new query to the already running agent.

        Args:
            query: The user query string.
            images: Optional image METADATA list travelling with the query.
        """
        log('WARNING', 'core.controller', 'continue_session() is deprecated. Use process_query() instead.')
        log('DEBUG', 'core.controller', f"[CONTROLLER continue_session] self.agent={'exists' if hasattr(self, 'agent') and self.agent else 'MISSING'}, agent.id={id(self.agent) if hasattr(self, 'agent') and self.agent else 'N/A'}")
        log('DEBUG', 'core.controller', f"continue_session called: query='{query[:50]}...' is_running={self.is_running} pause_requested={self.pause_event.is_set()}")
        if os.environ.get('PAUSE_DEBUG'):
            log('WARNING', 'presenter.pause_flow', f"Controller.continue_session: query='{query[:50]}...', is_running={self.is_running}, pause_requested={self.pause_event.is_set()}, _pause_requested={self._pause_requested}")
        if not self.is_running:
            debug_msg = f'[Controller] Agent not running, cannot continue. _running={self._running}, thread alive={(self.thread.is_alive() if self.thread else False)}'
            log('DEBUG', 'core.controller', debug_msg)
            if os.environ.get('PAUSE_DEBUG'):
                log('WARNING', 'presenter.pause_flow', f'Controller.continue_session: {debug_msg}')
            raise RuntimeError(f'Agent controller not running: {debug_msg}')
        if self.agent is None:
            debug_msg = '[Controller] Agent is None (creation failed). Cannot continue session.'
            log('ERROR', 'core.controller', debug_msg)
            raise RuntimeError(debug_msg)
        if os.environ.get('PAUSE_DEBUG'):
            log('WARNING', 'presenter.pause_flow', f'Controller.continue_session: calling resume() and queuing query')
        self.resume()
        self.query_queue.put(_queue_payload(query, images))
        log('DEBUG', 'core.controller', f'Query queued, queue size approx {self.query_queue.qsize()}')
        if os.environ.get('PAUSE_DEBUG'):
            log('WARNING', 'presenter.pause_flow', f'Controller.continue_session: query queued, queue size={self.query_queue.qsize()}')

    def _agent_enter_reading_mode(self, where: str) -> None:
        """Put the agent into reading mode: it concludes the current turn.

        Reading mode is the Pause button's semantics: the agent finishes the
        turn it is in (one [SYSTEM NOTIFICATION] nudge asks it to summarise and
        reply with Respond) but every tool call is refused, because the 'pause'
        restriction narrows the allow-list to ['Respond']. The turn is NOT
        aborted, so no turn-truncating 'paused' event is produced.

        Falls back to agent.request_pause() (the alias) for agents that predate
        the rename, and to a no-op for agents that have neither.
        """
        agent = self.agent
        if agent is None:
            return
        try:
            if hasattr(agent, 'enter_reading_mode'):
                changed = agent.enter_reading_mode('pause')
                log('DEBUG', 'core.controller', f'{where}: enter_reading_mode(pause) -> changed={changed}')
                _cp_state = getattr(agent, 'state', None)
                log('INFO', '[CONTROL_PLANE_CONTROLLER]', f'phase=pause state_id={id(_cp_state) if _cp_state is not None else None} restrictions_active={getattr(_cp_state, "restrictions_active", None)} restriction_reason={getattr(_cp_state, "restriction_reason", None)} session_id={getattr(self, "current_session_id", None) or "unknown"}')
            elif hasattr(agent, 'request_pause'):
                agent.request_pause()
                log('DEBUG', 'core.controller', f'{where}: request_pause() (legacy alias)')
        except Exception as e:
            log('WARNING', 'core.controller', f'{where}: could not enter reading mode: {e}')

    def _agent_in_reading_mode(self) -> bool:
        """True while the agent is under a pause-owned restriction.

        In reading mode the pause does NOT abort the running turn -- the agent
        is concluding it -- so its event stream must keep being consumed.
        """
        agent = self.agent
        if agent is None:
            return False
        return getattr(getattr(agent, 'state', None), 'restriction_reason', None) == 'pause'

    def _set_execution_state(self, new_state: ExecutionState) -> Optional[ExecutionState]:
        """Route a run-state write through ``AgentState.set_execution_state``.

        Every controller-side transition goes through the setter so the logger
        is notified and an ``execution_state_change`` event reaches the UI.
        Returns the previous state, or ``None`` when there is no agent yet.
        """
        agent = self.agent
        state = getattr(agent, 'state', None) if agent is not None else None
        if state is None:
            return None
        old_state = state.execution_state
        for event in state.set_execution_state(new_state):
            self._emit_event(event)
        log('DEBUG', 'core.controller', f'Execution state {old_state.value} -> {new_state.value} (via set_execution_state)')
        return old_state

    def request_pause(self):
        """Request agent to pause after current turn.

        Sets PAUSING state *immediately* — not deferred to a checkpoint — so the
        GUI shows feedback the moment the user presses the Pause button.
        """
        log('DEBUG', 'core.controller', f'request_pause called: is_running={self.is_running} _processing_query={self._processing_query} pause_requested={self.pause_event.is_set()}')
        if not self.is_running:
            log('DEBUG', 'core.controller', f'Agent not running, nothing to pause')
            return
        if self._processing_query:
            log('DEBUG', 'core.controller', f'Agent processing query, calling pause()')
            self.pause()
            # ── PAUSING state set immediately (processing branch) ──
            # pause() above has already emitted running -> pausing through the
            # setter; this guard only re-asserts it if the state is still RUNNING.
            if self.agent is not None and self.agent.state.execution_state == ExecutionState.RUNNING:
                self._set_execution_state(ExecutionState.PAUSING)
                log('DEBUG', 'core.controller', 'PAUSING state set immediately on pause request (processing)')
        else:
            log('DEBUG', 'core.controller', f'Agent idle (not processing query); setting PAUSING state then emitting session_stop')
            self.pause_event.set()
            self._pause_requested = True
            # ── PAUSING then PAUSED, both through the setter (idle branch) ──
            if self.agent is not None:
                self._set_execution_state(ExecutionState.PAUSING)
                log('DEBUG', 'core.controller', 'PAUSING state set immediately on pause request (idle)')
                # Nothing is in flight in this branch, so the wind-down is
                # already complete: settle on PAUSED.
                self._set_execution_state(ExecutionState.PAUSED)
            # Reading mode: the agent concludes whatever it is doing and takes
            # no new action. PAUSING above is the session-level 'no new turns'
            # signal for the UI -- it does not mean 'abort the running turn'.
            self._agent_enter_reading_mode('request_pause[idle]')
            # INVARIANT: a pause may stop FURTHER tool calls; it may never hide a
            # result the harness already handed to the model.  History must not be
            # rewritten here.  agent.py commits the assistant message (with its
            # tool_calls) BEFORE the tools execute, so at press time an in-flight
            # call is indistinguishable from a lost one: the old rewrite popped its
            # tool_calls and the real result, arriving moments later, could never
            # be matched and was dropped as an orphan -- the model then reported
            # phantom work.  Provider-shape repair belongs to the assembly path
            # (SummaryBuilder.build -> ContextBuilder._cleanup_orphaned_tool_messages),
            # which runs per request on the messages actually sent.
            self._emit_event({'type': 'session_stop', 'stop_reason': 'paused'})

    def get_conversation(self) -> Optional[List[Dict[str, Any]]]:
        """Return the current conversation from the agent, if available."""
        if self.agent:
            return self.agent.conversation.copy() if self.agent.conversation is not None else None
        return None

    def request_config_update(self, config: AgentConfig):
        """Request a configuration update via the mailbox pattern.
        
        The agent will apply the update at the next process_query() boundary,
        deciding internally whether to hot-swap or restart.
        
        If the agent creation previously failed, the config is stored as
        _pending_config and a [RESTART_AFTER_CONFIG] sentinel is queued
        to trigger a retry in the agentless idle loop.
        """
        if self.agent is not None:
            self.agent.request_config_update(config)
        elif self._agent_creation_failed:
            self._pending_config = config
            self.query_queue.put('[RESTART_AFTER_CONFIG]')
        # else: agent not created yet but not failed — just store silently
        self._config = config

    def restart_agent(self, new_config: AgentConfig) -> bool:
        """
        Restart the agent with a new configuration while preserving conversation history.

        This pauses the agent, applies the new config via Agent.restart(),
        and resumes execution. Safe to call from the main/GUI thread.

        Args:
            new_config: New AgentConfig to apply

        Returns:
            True if restart was successful, False otherwise
        """
        if not self.is_running or self.agent is None:
            log('DEBUG', 'core.controller', 'Cannot restart agent: not running or no agent')
            return False

        # Request pause and wait for any in-flight processing to finish
        self.request_pause()

        import time
        timeout = 5.0
        start = time.time()
        while self._processing_query and time.time() - start < timeout:
            time.sleep(0.1)

        if self._processing_query:
            log('ERROR', 'core.controller', 'Timed out waiting for agent to pause for restart')
            return False

        try:
            # Apply new config to agent (safe since agent is paused)
            self.agent.restart(new_config)
            self._config = new_config
            log('INFO', 'core.controller', f'Agent restarted with new config: provider={new_config.provider_type}, model={new_config.model}')
            return True
        except Exception as e:
            log('ERROR', 'core.controller', f'Failed to restart agent: {e}')
            return False
        finally:
            self.resume()

    def restart_session(self):
        """Restart agent with cleared history."""
        if not self.is_running:
            return
        if self.agent:
            self.agent.request_reset()
        self.query_queue.put('[RESET]')

    def pause(self):
        """Pause the agent before the next turn (finishes current turn first)."""
        cancel_pending_prompts()
        log('DEBUG', 'core.pause', f'PAUSE REQUESTED by user')
        log('DEBUG', 'core.controller', f'pause() called, setting pause_event, setting _pause_requested=True')
        self.pause_event.set()
        self._pause_requested = True
        # ── RUNNING -> PAUSING set immediately so GUI shows feedback; the write
        # goes through set_execution_state so the transition is logged and the
        # flat execution_state_change event is emitted. ──
        old_state = self._set_execution_state(ExecutionState.PAUSING)
        if old_state is not None:
            log('DEBUG', 'core.pause', f'PAUSE REQUESTED by user (state before: {old_state.value}), execution_state_change emitted')
        # Reading mode: conclude the current turn, refuse further tool calls.
        self._agent_enter_reading_mode('pause')
        # INVARIANT: a pause may stop FURTHER tool calls; it may never hide a
        # result the harness already handed to the model.  History must not be
        # rewritten here.  agent.py commits the assistant message (with its
        # tool_calls) BEFORE the tools execute, so at press time an in-flight
        # call is indistinguishable from a lost one: the old rewrite popped its
        # tool_calls and the real result, arriving moments later, could never
        # be matched and was dropped as an orphan -- the model then reported
        # phantom work.  Provider-shape repair belongs to the assembly path
        # (SummaryBuilder.build -> ContextBuilder._cleanup_orphaned_tool_messages),
        # which runs per request on the messages actually sent.
        # ── PAUSING -> PAUSED: with no turn in flight there is nothing to wind
        # down, so the agent is parked already. A turn that *is* in flight lands
        # on PAUSED when it finishes (the _run() finally block). ──
        if not self._processing_query:
            self._set_execution_state(ExecutionState.PAUSED)

    def resume(self):
        """Resume a paused agent."""
        log('DEBUG', 'core.controller', f'resume() called, clearing pause_event, clearing _pause_requested')
        if os.environ.get('PAUSE_DEBUG'):
            log('WARNING', 'presenter.pause_flow', f'Controller.resume: clearing pause_event, clearing _pause_requested')
        self.pause_event.clear()
        self._pause_requested = False
        if hasattr(self, 'agent') and self.agent is not None:
            # Leave reading mode. The clear is OWNER-SCOPED: only a 'pause'
            # restriction is released here, so a 'token'/'timeout'/'turn'
            # restriction owned by the agent's monitors survives the resume.
            if hasattr(self.agent, 'leave_reading_mode'):
                try:
                    released = self.agent.leave_reading_mode('pause')
                    log('DEBUG', 'core.controller', f'resume(): leave_reading_mode(pause) -> released={released}')
                    _cp_state = getattr(self.agent, 'state', None)
                    log('INFO', '[CONTROL_PLANE_CONTROLLER]', f'phase=resume state_id={id(_cp_state) if _cp_state is not None else None} restrictions_active={getattr(_cp_state, "restrictions_active", None)} restriction_reason={getattr(_cp_state, "restriction_reason", None)} session_id={getattr(self, "current_session_id", None) or "unknown"}')
                except Exception as e:
                    log('WARNING', 'core.controller', f'resume(): leave_reading_mode failed: {e}')
            if hasattr(self.agent, '_pause_requested'):
                log('DEBUG', 'core.controller', f'Clearing agent._pause_requested (was {self.agent._pause_requested})')
                if os.environ.get('PAUSE_DEBUG'):
                    log('WARNING', 'presenter.pause_flow', f'Controller.resume: clearing agent._pause_requested')
                self.agent._pause_requested = False
        # ── Release the RUN axis out of PAUSING/PAUSED ───────────────────
        # Pause is the ONLY owner of those two states and this is the release
        # of that pause, so the state has to leave them HERE: nothing else
        # does.  The UI's status banner is driven by this token, so without
        # this transition it stays on '⏸ Paused' until a page reload re-reads
        # the session_loaded snapshot.  The write goes through
        # _set_execution_state so the execution_state_change event reaches the
        # bridge (→ state_changed) exactly like the pause direction does.
        # The target is the REAL live state, not a guess: a turn still being
        # concluded in reading mode is in flight (RUNNING); otherwise READY,
        # the same settle value ``_run``'s finally block uses.
        cur_state = getattr(getattr(self, 'agent', None), 'state', None)
        # The ``set_execution_state`` guard keeps duck-typed / partial state
        # objects (test doubles, half-constructed agents) on the old quiet
        # no-op path: only a state object that can actually take the write is
        # transitioned here.
        if cur_state is not None and hasattr(cur_state, 'set_execution_state'):
            if cur_state.execution_state in (
                ExecutionState.PAUSED, ExecutionState.PAUSING
            ):
                target = ExecutionState.RUNNING if self._processing_query else ExecutionState.READY
                self._set_execution_state(target)
                log('DEBUG', 'core.controller',
                    f'resume(): released pause state, settled to {target.value}')
            else:
                # ── Resume from a state the pause axis does NOT own ──
                # The RUN axis may already be off PAUSED/PAUSING (e.g. the
                # _run() finally block settled READY because pause_event was
                # cleared first), yet the client can still be painted PAUSED --
                # the OTHER axis (bridge._to_settling_state, driven by a
                # session_stop stop_reason) writes the same token.  Nothing
                # else re-announces the run axis here, so the browser keeps
                # that last PAUSED frame forever.  Re-write the CURRENT state
                # through the same setter: the value is unchanged (no invented
                # transition) but the execution_state_change event reaches the
                # bridge (→ state_changed) and repaints the client with the
                # real state.
                self._set_execution_state(cur_state.execution_state)
                log('DEBUG', 'core.controller',
                    'resume(): already off the pause axis, re-announced '
                    f'{cur_state.execution_state.value}')

    def _emit_event(self, event):
        """Emit event to queue, plain callbacks, and global event bus."""
        event['session_id'] = self.current_session_id
        self.event_queue.put(event)
        log('DEBUG', 'core.controller', f"Emitting event_occurred: {event.get('type')}")
        log('DEBUG', 'pipeline.controller', f"_emit_event: type={event.get('type')}, session_id={self.current_session_id}")
        # Plain callback path (works without Qt — used by Web UI)
        for cb in self._event_callbacks:
            try:
                cb(event)
            except Exception as exc:
                log('WARNING', 'core.controller',
                    f"Event callback failed for {event.get('type')}: {exc}")
        # Publish to global event bus so EventLogger and other subscribers see it
        try:
            from agent.events import global_event_bus, convert_from_legacy_format
            if global_event_bus is not None:
                typed_event = convert_from_legacy_format(event)
                global_event_bus.publish(typed_event)
        except Exception:
            pass  # Best-effort: don't crash the agent thread if event bus publish fails

        # Lifecycle stream: session.log (best-effort, never raises).
        # Stream-only deltas are transport, not history: one session.log line per
        # streamed token floods the audit trail and pushes real events out at the
        # 5 MB rotation boundary.  They stay on the global event bus above, which
        # is what live UI streaming depends on.  The classification is asked by
        # the event's own name (never via the converted typed event), so a
        # conversion hiccup above cannot re-open the firehose.
        try:
            from agent.events import is_stream_only_event_type
            from agent.logging.lifecycle import log_session_event
            if not is_stream_only_event_type(event.get('type')):
                log_session_event(
                    event.get('type', 'event'),
                    session_id=event.get('session_id') or self.current_session_id or '',
                    data={k: v for k, v in event.items() if k not in ('session_id', 'type')},
                )
        except Exception:
            pass

    def _run(self):
        """Internal method that runs in the background thread."""
        log('INFO', 'core.controller', f'_run thread STARTED (threading.get_ident={threading.get_ident()})')
        log('INFO', 'core.controller', f'_run: self.agent={id(self.agent) if hasattr(self, "agent") and self.agent is not None else None}')
        if hasattr(self, 'agent') and self.agent is not None:
            log('DEBUG', 'core.controller', f"[CONTROLLER _run] entering with self.agent={id(self.agent)}, agent.conversation len={len(self.agent.conversation)}, first roles={[m.get('role') for m in self.agent.conversation[:3]]}")

        def should_halt():
            # Hard stop: terminal for the current turn, but the controller
            # thread keeps running.
            return self.halt_event.is_set()

        def should_stop():
            log('DEBUG', 'core.pause', f'stop_check called, pause_requested={self.pause_event.is_set()}')
            if self.stop_event.is_set():
                log('DEBUG', 'core.controller', f'should_stop: stop_event is set, returning True')
                return True
            if self.pause_event.is_set():
                log('DEBUG', 'core.controller', f'should_stop: pause requested, returning PAUSED')
                return 'PAUSED'
            # Not-logged: idle return (no decision made)
            return False

        log('INFO', 'core.controller', '_run(): about to create agent')
        # --- Agent creation (separate try/except to keep thread alive on failure) ---
        try:
            if hasattr(self, '_agent_override') and self._agent_override is not None:
                agent = self._agent_override
                agent.config.stop_check = should_stop
                agent.halt_check = should_halt
                if hasattr(self, '_session') and self._session is not None:
                    agent.session = self._session
                    agent.conversation = self._session.user_history
                    if len(self._session.user_history) > 0:
                        from session.models import SessionState
                        events = agent.state.set_session_state(SessionState.CONTINUING)
                        for event in events:
                            agent._handle_state_event(event)
                self.agent = agent
            else:
                run_config = self._config.model_copy() if hasattr(self._config, 'model_copy') else self._config
                run_config.stop_check = should_stop
                log('DEBUG', 'core.controller', "[CONTROLLER] creating new Agent instance")
                # Ensure API key is set from env vars if config doesn't have one
                api_key_val = getattr(run_config, 'api_key', None) or ''
                if not api_key_val:
                    import os
                    api_key_val = os.getenv('OPENAI_API_KEY') or os.getenv('DEEPSEEK_API_KEY') or os.getenv('OPENAI_COMPATIBLE_API_KEY') or ''
                    if api_key_val:
                        run_config.api_key = api_key_val
                        log('INFO', 'core.controller', f"[CONTROLLER] Filled missing api_key from env var")
                agent = Agent(run_config, session=self._session if hasattr(self, '_session') else None)
                agent.halt_check = should_halt
                self.agent = agent
            # Propagate agent's session_id so events carry it (needed for Web UI bridge)
            if self.agent and not self.current_session_id:
                self.current_session_id = self.agent.session_id or str(uuid.uuid4())
            self._running = True
            log('INFO', 'core.controller', f'_run: Agent created successfully, agent.id={id(self.agent) if self.agent else None}')
        except Exception as e:
            log('ERROR', 'core.controller', f'_run: Agent creation FAILED: {e}')
            traceback.print_exc()
            self.agent = None
            self._running = False
            self._agent_creation_failed = True
            # Inject system notification into session so the error is persisted
            session_obj = self._session if hasattr(self, '_session') else None
            if session_obj is not None and hasattr(session_obj, 'user_history'):
                from agent.core.message import Message
                session_obj.user_history.append(
                    Message(role='user', content=f'[SYSTEM NOTIFICATION] Agent failed to start: {e}', is_system_notification=True)
                )
            self._emit_event({'type': 'error', 'error_type': 'AGENT_CREATION_ERROR', 'message': str(e), 'traceback': traceback.format_exc()})

        # Record current thread name for verification
        thread_name = threading.current_thread().name
        log('INFO', 'core.controller', f'_run: entering main loop on thread {thread_name}')
        # --- Main processing loop ---
        try:
            while self._keep_alive:
                if self.agent is None:
                    # Agent creation failed; wait for stop, reset, or config update
                    log('DEBUG', 'core.controller', '_run: No agent available, waiting in agentless idle loop')
                    try:
                        query, images = _split_queue_payload(self.query_queue.get(timeout=1.0))
                    except queue.Empty:
                        continue
                    if query in ('[RESET]', '[STOP]'):
                        log('DEBUG', 'core.controller', '_run: Received stop/reset in agentless state, breaking')
                        break
                    if query == '[RESTART_AFTER_CONFIG]':
                        if self._pending_config:
                            try:
                                run_config = self._pending_config
                                run_config.stop_check = should_stop
                                new_agent = Agent(run_config, session=self._session if hasattr(self, '_session') else None)
                                new_agent.halt_check = should_halt
                                self.agent = new_agent
                                self._running = True
                                self._agent_creation_failed = False
                                self._pending_config = None
                                # Inject success notification
                                session_obj = self._session if hasattr(self, '_session') else None
                                if session_obj is not None and hasattr(session_obj, 'user_history'):
                                    from agent.core.message import Message
                                    session_obj.user_history.append(
                                        Message(role='user', content='[SYSTEM NOTIFICATION] Agent restarted successfully.', is_system_notification=True)
                                    )
                                log('INFO', 'core.controller', '_run: Agent restarted successfully via [RESTART_AFTER_CONFIG]')
                                continue
                            except Exception as e:
                                log('ERROR', 'core.controller', f'_run: Agent restart FAILED: {e}')
                                traceback.print_exc()
                                self.agent = None
                                self._agent_creation_failed = True
                                # leave _pending_config for next retry
                                self._emit_event({'type': 'error', 'error_type': 'AGENT_CREATION_ERROR', 'message': str(e), 'traceback': traceback.format_exc()})
                        continue
                    # Ignore other queries when agent is None
                    continue

                log('DEBUG', 'core.pause', 'CHECKING should_stop')
                stop_result = should_stop()
                if stop_result:
                    if stop_result == 'PAUSED':
                        log('DEBUG', 'core.controller', f'PAUSED returned, waiting for the pause to be lifted')
                        # The event is SET while a pause is in force, so parking
                        # means waiting for it to be CLEARED by resume()/
                        # process_query(). Poll in 0.1 s slices: Event.wait()
                        # returns immediately on a set event, and a shutdown()
                        # during a pause must still be observed.
                        while (self.pause_event.is_set() and self._keep_alive
                               and not self.stop_event.is_set()):
                            time.sleep(0.1)
                        log('DEBUG', 'core.controller', f'Pause lifted, resuming run loop')
                        continue
                    continue
                log('DEBUG', 'core.controller',
                    f'_run: waiting for next query from queue | '
                    f'_keep_alive={self._keep_alive} | '
                    f'thread alive={threading.current_thread().is_alive()} | '
                    f'agent={self.agent is not None} | '
                    f'_processing_query={self._processing_query}')
                try:
                    query, images = _split_queue_payload(self.query_queue.get(timeout=1.0))
                    log('INFO', 'core.controller', f"Got query from queue: '{query[:80]}...' (type={type(query).__name__})")
                    if thread_name != threading.current_thread().name:
                        log('WARNING', 'core.controller', f'THREAD MISMATCH! Expected={thread_name}, got={threading.current_thread().name}')
                    log('INFO', 'core.controller', f'_run: thread_name={threading.current_thread().name}, same thread as before={threading.current_thread().name == thread_name}')
                except queue.Empty:
                    # Queue-empty log removed (idle polling noise)
                    continue
                if query == '[RESET]':
                    agent.reset()
                    continue
                if query == '[STOP]':
                    log('DEBUG', 'core.controller',
                        'Received [STOP] in main loop, breaking')
                    break
                log('INFO', 'core.controller', f'Processing query: {query[:80]!r}...')
                self._processing_query = True
                stop_reason = None
                try:
                    # ── Controller diagnostic ───────────────────────────────────────
                    # PAUSE PLUMBING: a pause request reaches a thread that is
                    # blocked INSIDE the turn (a tool's wait, the between-turn
                    # rate-limit delay) only as a per-thread reference to the
                    # event this controller owns, so bind it to THIS -- the
                    # turn-running -- thread for the duration of the turn.  The
                    # event itself is never set or cleared here; released in the
                    # finally below on every exit path.
                    bind_pause_event(self.pause_event)
                    # STOP PLUMBING: the same per-thread reference for the STOP
                    # signal -- the turn-level halt request the Stop button
                    # raises through request_halt().  A pause abandons a tool's
                    # wait; a STOP kills the in-flight host command, so the two
                    # are different events and are bound separately.
                    bind_stop_event(self.halt_event)
                    local_agent = self.agent
                    if local_agent is not None:
                        if hasattr(local_agent, 'conversation'):
                            log('INFO', 'core.controller', f"[CONTROLLER _run] passing query to agent. agent.conversation has {len(local_agent.conversation)} msgs. roles={[m.get('role') for m in local_agent.conversation]}")
                            log('INFO', 'core.controller', f'[CONTROLLER _run] about to call agent.process_query()')
                        else:
                            log('DEBUG', 'core.controller', "[CONTROLLER _run] agent has NO conversation attribute")
                        for event in local_agent.process_query(query, images=images):
                            log('DEBUG', 'core.pause', f"POST-YIELD: event_type={event['type']}")
                            log('DEBUG', 'pipeline.controller', f"process_query_yield: type={event.get('type')}, turn={event.get('turn')}, stop_reason={event.get('stop_reason')}")
                            self._emit_event(event)
                            if event.get('stop_reason'):
                                log('DEBUG', 'core.controller', f"Stop reason: {event['stop_reason']}, breaking loop")
                                self._pause_requested = False
                                stop_reason = event['stop_reason']
                                break
                            if self.pause_event.is_set() and not self._agent_in_reading_mode():
                                log('DEBUG', 'core.controller', f'pause requested between events, breaking loop')
                                self._pause_requested = False
                                stop_reason = 'paused'
                                break
                except Exception as e:
                    log('ERROR', 'core.controller', f'Unhandled exception during process_query: {e}')
                    traceback.print_exc()
                    stop_reason = 'error'
                finally:
                    # Drop THIS thread's pause reference. ``bind_pause_event(None)``
                    # rather than ``unbind()``: process_query binds its own
                    # turn-cancel token on this same thread, and only the pause
                    # slot is ours to release.
                    bind_pause_event(None)
                    # Drop the stop reference too, on the same terms: only this
                    # slot is ours to release.
                    bind_stop_event(None)
                    # A halt is scoped to the turn that was running; clear it so
                    # the next query is not truncated immediately.
                    self.halt_event.clear()
                    self._processing_query = False
                    # Settle the RUN axis: a pause that is still in force parks the
                    # agent on PAUSED (the wind-down has just completed); otherwise
                    # READY, so the next query triggers a proper ready→running
                    # transition.
                    # ONE predicate for both facts: the reason stamped on the
                    # session_stop below is what downstream settling maps
                    # (bridge._to_settling_state) paint the session with, so
                    # deriving it from anything else let a pause-caused end
                    # report the turn's own reason ('completed') and be
                    # repainted IDLE right after PAUSED.
                    #
                    # The relabel is guarded by the REASON, not by the flag
                    # alone: the flag says a pause is IN FORCE, never that the
                    # pause is WHY this turn ended.  request_halt() -- the Stop
                    # button, via bridge.request_stop() -- sets halt_event and
                    # deliberately leaves pause_event SET, so a Stop pressed
                    # while paused would come out labelled 'paused' and repaint
                    # a STOP as a resumable PAUSE.  Only a turn that ended of
                    # its own accord ('completed', or no reason at all) is
                    # relabelled; a reason the turn itself produced
                    # ('interrupted', 'stopped', 'error') keeps its own
                    # vocabulary and its own settling.
                    _pause_in_force = self.pause_event.is_set()
                    if hasattr(self, 'agent') and self.agent is not None:
                        settled = ExecutionState.PAUSED if _pause_in_force else ExecutionState.READY
                        self._set_execution_state(settled)
                        log('INFO', 'core.controller',
                            f'Query finished. Agent state settled to {settled.value}. '
                            f'_keep_alive={self._keep_alive} | '
                            f'_running={self._running} | '
                            f'thread alive={self.thread.is_alive() if self.thread else False} | '
                            f'stop_reason={stop_reason!r}')
                    _reason = stop_reason or 'completed'
                    if _pause_in_force and _reason == 'completed':
                        _reason = 'paused'
                    self._emit_event({'type': 'session_stop',
                                      'stop_reason': _reason})
                if not self._keep_alive:
                    log('INFO', 'core.controller', f'_keep_alive=False, breaking outer loop')
                    break
        except Exception as e:
            log('ERROR', 'core.controller', f'Exception in _run: {e}')
            traceback.print_exc()
            self._running = False
            self._emit_event({'type': 'error', 'error_type': 'CONTROLLER_ERROR', 'message': str(e), 'traceback': traceback.format_exc()})
        finally:
            log('DEBUG', 'core.controller', f'Finally block: thread finishing')
            # Release the thread-local stream loop and the async HTTP client
            # bound to it. This runs on the thread that owns both, which is the
            # only thread allowed to close them. Best-effort in every direction:
            # cleanup must never raise out of this ``finally`` (it would replace
            # the exception that ended _run) and must never prevent the
            # ``thread_finished`` event from being emitted. The controller module
            # itself has no asyncio dependency; the teardown lives next to the
            # loop it owns.
            try:
                from agent.core.agent import _close_stream_resources
                llm_client = getattr(getattr(self, 'agent', None), 'llm_client', None)
                _close_stream_resources(getattr(llm_client, 'provider', None))
            except Exception as cleanup_error:
                log('WARNING', 'core.controller', f'Resource cleanup failed (ignored): {cleanup_error}')
            self._emit_event({'type': 'thread_finished'})
            self._running = False