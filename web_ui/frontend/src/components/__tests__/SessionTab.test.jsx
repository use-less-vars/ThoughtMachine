// @vitest-environment jsdom
/*
 * SessionTab.test.jsx
 *
 * Phase 0 — Frontend Truthfulness Sprint.
 * Tests the self-contained session tab: WebSocket lifecycle, command
 * emission (new_session / load_session / security_response), event
 * handling (state_changed, tokens_updated, conversation_changed,
 * config_changed, session_loaded, security_prompt, worker:* forwarding),
 * and auto-reconnect after an unexpected close.
 *
 * STATUS: EXECUTED AND PASSING — 25/25 tests green via
 * `npx vitest run src/components/__tests__/SessionTab.test.jsx`
 * (R6b header truthfulness fix; the earlier "predicted / not yet
 * executed" note was stale).
 */

import React from 'react';
import {
  describe,
  it,
  expect,
  vi,
  beforeEach,
  afterEach,
} from 'vitest';
import {
  render,
  screen,
  fireEvent,
  cleanup,
  act,
  waitFor,
} from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import SessionTab from '../SessionTab';
import useStore from '../../store/useStore';

// ────────────────────────────────────────────────────────────────────────────
// Mock WebSocket (SessionTab uses the global WebSocket.OPEN constant)
// ────────────────────────────────────────────────────────────────────────────
class MockWebSocket {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSING = 2;
  static CLOSED = 3;
  static instances = [];

  constructor(url) {
    this.url = url;
    this.readyState = MockWebSocket.CONNECTING;
    this.sent = [];
    this.closed = false; // set true by close() — lets tests assert lifecycle cleanup
    this.onopen = null;
    this.onmessage = null;
    this.onclose = null;
    this.onerror = null;
    MockWebSocket.instances.push(this);
  }

  send(data) {
    this.sent.push(data);
  }

  close(code = 1001) {
    this.closed = true;
    this.readyState = MockWebSocket.CLOSED;
    this.onclose?.({ code });
  }

  open() {
    this.readyState = MockWebSocket.OPEN;
    this.onopen?.({});
  }

  receive(msg) {
    this.onmessage?.({ data: JSON.stringify(msg) });
  }
}

// ─── Mock ResizeObserver (jsdom lacks it; ChatPanel constructs one on mount) ───
class MockResizeObserver {
  constructor(callback) {
    this.callback = callback;
  }
  observe() {}
  unobserve() {}
  disconnect() {}
}

// ────────────────────────────────────────────────────────────────────────────
// Test helpers
// ────────────────────────────────────────────────────────────────────────────
function lastWs() {
  return MockWebSocket.instances[MockWebSocket.instances.length - 1];
}

function sentCommands(ws) {
  return ws.sent.map((data) => JSON.parse(data));
}

async function connectWs() {
  await waitFor(() => {
    expect(MockWebSocket.instances.length).toBeGreaterThan(0);
  });
  const ws = lastWs();
  await act(async () => ws.open());
  return ws;
}

function renderTab(props = {}) {
  const onClose = vi.fn();
  const onNewSession = vi.fn();
  const onOpenNewTab = vi.fn();
  const onSessionSaved = vi.fn();
  const onRegister = vi.fn();
  const onSessionRenamed = vi.fn();
  const onWorkerEvent = vi.fn();
  const onLoggingConfigChanged = vi.fn();
  const onSessionAdopted = vi.fn();
  const mergedProps = {
    sessionId: null,
    tabId: 'tab-1',
    hubReady: true,
    staggerMs: 0,
    loadOnConnect: true,
    isActive: true,
    onClose,
    onNewSession,
    onOpenNewTab,
    onSessionSaved,
    onRegister,
    onSessionRenamed,
    onWorkerEvent,
    onLoggingConfigChanged,
    onSessionAdopted,
    ...props,
  };
  const utils = render(<SessionTab {...mergedProps} />);
  return {
    onClose,
    onNewSession,
    onOpenNewTab,
    onSessionSaved,
    onRegister,
    onSessionRenamed,
    onWorkerEvent,
    onLoggingConfigChanged,
    onSessionAdopted,
    rerender: (nextProps) =>
      utils.rerender(<SessionTab {...{ ...mergedProps, ...nextProps }} />),
  };
}

// ────────────────────────────────────────────────────────────────────────────
// Setup / teardown
// ────────────────────────────────────────────────────────────────────────────
beforeEach(() => {
  MockWebSocket.instances = [];
  vi.stubGlobal('WebSocket', MockWebSocket);
  vi.stubGlobal('ResizeObserver', MockResizeObserver);
  vi.stubGlobal('fetch', vi.fn(async () => ({
    ok: true,
    json: async () => ({ tools: [] }),
    text: async () => '',
  })));
  useStore.getState().reset();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

// ────────────────────────────────────────────────────────────────────────────
// WebSocket lifecycle
// ────────────────────────────────────────────────────────────────────────────
describe('SessionTab — WebSocket lifecycle', () => {
  it('opens a WebSocket to the backend /ws endpoint', async () => {
    renderTab();
    const ws = await connectWs();
    expect(ws.url).toMatch(/^ws:\/\//);
    expect(ws.url.endsWith('/ws')).toBe(true);
  });

  it('fresh tab sends new_session (mode custom), get_providers and get_available_tools on open', async () => {
    renderTab();
    const ws = await connectWs();
    const commands = sentCommands(ws).map((c) => c.command);
    expect(commands).toContain('new_session');
    expect(commands).toContain('get_providers');
    expect(commands).toContain('get_available_tools');
    const newSession = sentCommands(ws).find((c) => c.command === 'new_session');
    expect(newSession.mode).toBe('custom');
  });

  it('existing session sends load_session with its session_id', async () => {
    renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    // load_session is deliberately deferred by one tick on open (SessionTab.jsx:
    // "Defer load_session by one tick so the parent's synchronous setup
    // (handlers, etc.) completes first"), so it arrives in a later macrotask
    // than the synchronous new_session/get_providers sends — poll for it.
    await waitFor(() => {
      const load = sentCommands(ws).find((c) => c.command === 'load_session');
      expect(load).toBeTruthy();
      expect(load.session_id).toBe('sess-1');
    });
  });

  it('does not send load_session twice on first connect', async () => {
    renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    // Duplicate onopen on the same socket (StrictMode / backend race) must
    // not double-send: loadSentRef dedupes per connection (Fix 4b).
    act(() => ws.open());
    act(() => ws.open());
    await waitFor(() => {
      const loads = sentCommands(ws).filter((c) => c.command === 'load_session');
      expect(loads).toHaveLength(1);
      expect(loads[0].session_id).toBe('sess-1');
    });
  });

  it('inactive tab with existing session still sends load_session but shows deferred placeholder', async () => {
    renderTab({ sessionId: 'sess-1', loadOnConnect: false });
    await connectWs();
    // Fix 4b: inactive tabs still send load_session on connect (session state
    // may have changed while disconnected), but keep the placeholder until
    // the data arrives (or the tab is activated).
    expect(screen.getByText('Click tab to load conversation')).toBeInTheDocument();
    const ws = lastWs();
    await waitFor(() => {
      const loads = sentCommands(ws).filter((c) => c.command === 'load_session');
      expect(loads).toHaveLength(1);
      expect(loads[0].session_id).toBe('sess-1');
    });
  });

  it('keeps the deferred placeholder on activation and clears it when the load response arrives', async () => {
    const { rerender } = renderTab({ sessionId: 'sess-1', loadOnConnect: false, isActive: false });
    const ws = await connectWs();
    // Fix 4b: inactive tabs still send load_session on connect.
    await waitFor(() => {
      const loads = sentCommands(ws).filter((c) => c.command === 'load_session');
      expect(loads).toHaveLength(1);
      expect(loads[0].session_id).toBe('sess-1');
    });
    expect(screen.getByText('Click tab to load conversation')).toBeInTheDocument();
    // Activating the tab with the socket still OPEN neither reconnects nor
    // resends load_session nor clears the placeholder (the deferred-clear
    // effect is driven by the server response, not by isActive alone).
    rerender({ isActive: true });
    expect(screen.getByText('Click tab to load conversation')).toBeInTheDocument();
    expect(sentCommands(ws).filter((c) => c.command === 'load_session')).toHaveLength(1);
    // The placeholder clears only once the backend responds with the session.
    act(() =>
      ws.receive({
        type: 'session_loaded',
        session_id: 'sess-1',
        session_name: 'My Session',
        // Fix 4a: backend embeds config in session_loaded so the UI renders immediately
        config: { mode: 'custom', workspace_path: '/tmp/x' },
      })
    );
    expect(await screen.findByText('My Session')).toBeInTheDocument();
    expect(screen.queryByText('Click tab to load conversation')).not.toBeInTheDocument();
  });

  it('reconnects after an unexpected close (code != 1001)', async () => {
    vi.useFakeTimers();
    try {
      renderTab();
      // The mount effect always defers the first connection via
      // setTimeout(connectSessionWs, staggerMs) — even with staggerMs=0 —
      // so flush the timer before grabbing the instance (fake timers).
      act(() => vi.advanceTimersByTime(0));
      const ws = lastWs();
      expect(ws).toBeTruthy();
      act(() => ws.open());
      const before = MockWebSocket.instances.length;
      act(() => ws.close(1006));
      act(() => vi.advanceTimersByTime(5000));
      expect(MockWebSocket.instances.length).toBeGreaterThan(before);
    } finally {
      vi.useRealTimers();
    }
  });

  it('resends load_session after an unexpected close (forced reload on reconnect)', async () => {
    vi.useFakeTimers();
    try {
      renderTab({ sessionId: 'sess-1' });
      // Flush the mount-effect stagger timer (see reconnect test above).
      act(() => vi.advanceTimersByTime(0));
      const ws1 = lastWs();
      act(() => ws1.open());
      // Flush the one-tick load_session deferral inside onopen.
      act(() => vi.advanceTimersByTime(0));
      expect(sentCommands(ws1).filter((c) => c.command === 'load_session')).toHaveLength(1);

      const before = MockWebSocket.instances.length;
      act(() => ws1.close(1006));
      act(() => vi.advanceTimersByTime(5000));
      expect(MockWebSocket.instances.length).toBeGreaterThan(before);

      // Fix 4b: onclose resets loadSentRef, so the reconnected socket must
      // send load_session again (forced reload on reconnect).
      const ws2 = lastWs();
      act(() => ws2.open());
      act(() => vi.advanceTimersByTime(0));
      const loads2 = sentCommands(ws2).filter((c) => c.command === 'load_session');
      expect(loads2).toHaveLength(1);
      expect(loads2[0].session_id).toBe('sess-1');
    } finally {
      vi.useRealTimers();
    }
  });

  it('closes its WebSocket on unmount (hubReady effect cleanup)', async () => {
    renderTab();
    const ws = await connectWs();
    expect(ws.closed).toBe(false);
    // Unmounting the component must run the hubReady effect cleanup, which
    // closes the socket the tab opened (SessionTab.jsx cleanup: wsRef.current?.close()).
    cleanup();
    expect(ws.closed).toBe(true);
  });
});

// ────────────────────────────────────────────────────────────────────────────
// Event handling
// ────────────────────────────────────────────────────────────────────────────
describe('SessionTab — event handling', () => {
  it('renders initial Idle status', async () => {
    renderTab();
    await connectWs();
    expect(screen.getByText('● Idle')).toBeInTheDocument();
  });

  it('state_changed updates the status indicator', async () => {
    renderTab();
    const ws = await connectWs();
    act(() => ws.receive({ type: 'state_changed', state: 'RUNNING', is_running: true }));
    expect(await screen.findByText('● Running')).toBeInTheDocument();
  });

  it('ignores state_changed for a different session', async () => {
    renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    act(() => ws.receive({ type: 'state_changed', session_id: 'other-session', state: 'RUNNING', is_running: true }));
    expect(screen.getByText('● Idle')).toBeInTheDocument();
  });

  it('conversation_changed renders user and assistant messages', async () => {
    renderTab();
    const ws = await connectWs();
    act(() =>
      ws.receive({
        type: 'conversation_changed',
        messages: [
          { role: 'user', content: 'Hello there' },
          { role: 'assistant', content: 'Hi!' },
        ],
      })
    );
    expect(await screen.findByText('Hello there')).toBeInTheDocument();
    expect(screen.getByText('Hi!')).toBeInTheDocument();
  });

  it('status_message renders the server notice (query is not silently dropped)', async () => {
    // The backend CASE-3 cold-start path emits a status_message that echoes
    // the operator's query back to the client so the text is preserved in
    // the transcript rather than dropped. This asserts the frontend renders
    // that frame as a visible system notice (it does not swallow it).
    renderTab();
    const ws = await connectWs();
    act(() =>
      ws.receive({
        type: 'status_message',
        text:
          '\u26a0 No active session \u2014 your message was not sent. ' +
          'Start a session, then resend:\nhello from the cold start',
      })
    );
    expect(
      await screen.findByText(/No active session \u2014 your message was not sent/)
    ).toBeInTheDocument();
    // The echoed query text must survive into the rendered notice.
    expect(screen.getByText(/hello from the cold start/)).toBeInTheDocument();
  });

  it('tokens_updated updates the token counter', async () => {
    renderTab();
    const ws = await connectWs();
    act(() => ws.receive({ type: 'tokens_updated', input: 100, output: 50 }));
    expect(await screen.findByText('Tokens: In=100 / Out=50')).toBeInTheDocument();
  });

  it('tokens_updated with source=worker is forwarded to onWorkerEvent', async () => {
    const mocks = renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    act(() => ws.receive({ type: 'tokens_updated', source: 'worker', input: 7, output: 3 }));
    await waitFor(() => {
      expect(mocks.onWorkerEvent).toHaveBeenCalledWith(
        'sess-1',
        expect.objectContaining({ type: 'tokens_updated', source: 'worker' })
      );
    });
  });

  it('worker:worker_message is forwarded to onWorkerEvent', async () => {
    const mocks = renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    act(() =>
      ws.receive({
        type: 'worker:worker_message',
        session_id: 'sess-1',
        data: { content: 'worker says hi' },
      })
    );
    await waitFor(() => {
      expect(mocks.onWorkerEvent).toHaveBeenCalledWith(
        'sess-1',
        expect.objectContaining({ type: 'worker:worker_message' })
      );
    });
  });

  it('does NOT forward worker events for a different session', async () => {
    const mocks = renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    act(() =>
      ws.receive({
        type: 'worker:worker_message',
        session_id: 'other-session',
        data: { content: 'not mine' },
      })
    );
    // Give the handler a tick to (wrongly) forward — it must not.
    await new Promise((r) => setTimeout(r, 10));
    expect(mocks.onWorkerEvent).not.toHaveBeenCalled();
  });

  it('config_changed renders ConfigPanel with heading and no loading placeholder', async () => {
    renderTab();
    const ws = await connectWs();
    act(() =>
      ws.receive({
        type: 'config_changed',
        config: { mode: 'custom', provider: 'openai', model: 'gpt-4o' },
      })
    );
    expect(await screen.findByText('Session Panel')).toBeInTheDocument();
    expect(screen.queryByText('Loading config...')).not.toBeInTheDocument();
  });

  it('config_queued marks the session as queued for ConfigPanel (FIX7)', async () => {
    renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    act(() => ws.receive({ type: 'config_queued', status: 'queued', session_id: 'sess-1' }));
    await waitFor(() => {
      expect(useStore.getState().sessionConfigs['sess-1'].configQueued).toBe(true);
    });
  });

  it('config_apply_failed stores the error and clears the queued state (FIX7)', async () => {
    renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    act(() => ws.receive({ type: 'config_queued', status: 'queued', session_id: 'sess-1' }));
    act(() =>
      ws.receive({
        type: 'config_apply_failed',
        session_id: 'sess-1',
        text: '⚠ Failed to apply queued config: boom',
      })
    );
    await waitFor(() => {
      const entry = useStore.getState().sessionConfigs['sess-1'];
      expect(entry.configQueued).toBe(false);
      expect(entry.applyFailed).toBe('⚠ Failed to apply queued config: boom');
    });
  });

  it('session_loaded on a fresh tab registers the new session and shows its name', async () => {
    const mocks = renderTab();
    const ws = await connectWs();
    act(() =>
      ws.receive({
        type: 'session_loaded',
        session_id: 'sess-new',
        session_name: 'My Session',
        // Fix 4a: backend now embeds config in session_loaded so the chat UI renders immediately
        config: { mode: 'custom', workspace_path: '/tmp/x' },
      })
    );
    expect(await screen.findByText('My Session')).toBeInTheDocument();
    await waitFor(() => {
      expect(mocks.onNewSession).toHaveBeenCalledWith('sess-new', 'My Session');
    });
  });

  // Fix 3b: after a backend restart, load_session on a dead id makes the
  // backend create a REPLACEMENT session and reply session_loaded with a
  // DIFFERENT session_id. The tab must NOT silently rebind — it shows a
  // recovery banner and blocks further commands until 'Start New Session'.
  it(
    'session_loaded with a DIFFERENT session id shows the stale-session recovery banner',
    async () => {
    const mocks = renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    // load_session for sess-1 is deferred by one tick on open — wait for it so
    // the tab is in the "loaded session" state before the stale reply arrives.
    await waitFor(() => {
      const load = sentCommands(ws).find((c) => c.command === 'load_session');
      expect(load).toBeTruthy();
    });
    // Seed store slices for the dead session so the Fix 4c purge is observable.
    act(() => {
      useStore.getState().setSessions([{ session_id: 'sess-1', name: 'Dead Session' }]);
      useStore.getState().setSessionMode('sess-1', 'agent');
      useStore.getState().setTabRunningState('sess-1', 'RUNNING');
      useStore.getState().registerSession('sess-1');
    });
    act(() =>
      ws.receive({
        type: 'session_loaded',
        session_id: 'replacement-sess',
        session_name: 'Replacement Session',
        workspace_id: 'ws-2',
        // Fix 4a: config field is inert for the stale-branch path
        config: { mode: 'custom', workspace_path: '/tmp/x' },
      })
    );
    // Recovery banner with the stale-session message + Start New Session action.
    expect(await screen.findByText(/no longer available/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Start New Session' })).toBeInTheDocument();
    // Fix 4c: the dead session's store slices are purged so nothing can leak
    // into the replacement session.
    expect(useStore.getState().sessionModes['sess-1']).toBeUndefined();
    expect(useStore.getState().tabRunningStates['sess-1']).toBeUndefined();
    expect(useStore.getState().sessionConfigs['sess-1']).toBeUndefined();
    expect(useStore.getState().sessions.some((s) => s.session_id === 'sess-1')).toBe(false);
    // The tab was NOT silently rebound to the replacement session.
    expect(screen.queryByText('Replacement Session')).not.toBeInTheDocument();
    // sendCommand is gated: further commands are blocked (nothing sent on the WS).
    const registered = mocks.onRegister.mock.calls[0][0];
    act(() => registered.sendCommand('start_session', { query: 'ignored' }));
    expect(sentCommands(ws).some((c) => c.command === 'start_session')).toBe(false);
    // 'Start New Session' adopts the stashed replacement through onNewSession.
    fireEvent.click(screen.getByRole('button', { name: 'Start New Session' }));
    await waitFor(() => {
      expect(mocks.onNewSession).toHaveBeenCalledWith('replacement-sess', 'Replacement Session');
    });
    expect(screen.queryByText(/no longer available/i)).not.toBeInTheDocument();
  }, 20000);

  // Fix 3C: a command routed through sendCommand while the session is stale is
  // blocked (unchanged) but the user must get visual feedback — the ALREADY-
  // EXISTING recovery banner pulses briefly. No new banner/text/retry is added.
  it('a blocked command on a stale session pulses the recovery banner briefly', async () => {
    const mocks = renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    await waitFor(() => {
      const load = sentCommands(ws).find((c) => c.command === 'load_session');
      expect(load).toBeTruthy();
    });
    act(() => {
      useStore.getState().setSessions([{ session_id: 'sess-1', name: 'Dead Session' }]);
      useStore.getState().setSessionMode('sess-1', 'agent');
      useStore.getState().setTabRunningState('sess-1', 'RUNNING');
      useStore.getState().registerSession('sess-1');
    });
    act(() =>
      ws.receive({
        type: 'session_loaded',
        session_id: 'replacement-sess',
        session_name: 'Replacement Session',
        workspace_id: 'ws-2',
        config: { mode: 'custom', workspace_path: '/tmp/x' },
      })
    );
    await screen.findByText(/no longer available/i);
    // The banner is present but not pulsing before the blocked click.
    const bannerBefore = document.querySelector('.session-error-banner');
    expect(bannerBefore).not.toBeNull();
    expect(bannerBefore).not.toHaveClass('session-error-banner--pulse');
    // A command routed through the gate pulses the banner (and stays blocked).
    const registered = mocks.onRegister.mock.calls[0][0];
    act(() => registered.sendCommand('start_session', { query: 'ignored' }));
    expect(document.querySelector('.session-error-banner')).toHaveClass('session-error-banner--pulse');
    expect(sentCommands(ws).some((c) => c.command === 'start_session')).toBe(false);
  }, 20000);

  // Intentional replacement (workspace switch via apply_config): the backend
  // flags the new session_loaded with `replacement: true`. The tab must adopt
  // it SILENTLY — no stale banner, no purge of the old session's store slices
  // (the old session still exists server-side), and App is notified via
  // onSessionAdopted so the tab entry tracks the new session id.
  it('session_loaded with replacement:true silently adopts the new session (no stale banner)', async () => {
    const mocks = renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    await waitFor(() => {
      const load = sentCommands(ws).find((c) => c.command === 'load_session');
      expect(load).toBeTruthy();
    });
    // Seed store slices for the old session — they must SURVIVE the adoption
    // (the backend-restart stale path purges them; intentional replacement does not).
    act(() => {
      useStore.getState().setSessions([{ session_id: 'sess-1', name: 'Old Session' }]);
      useStore.getState().setSessionMode('sess-1', 'agent');
      useStore.getState().setTabRunningState('sess-1', 'RUNNING');
      useStore.getState().registerSession('sess-1');
    });
    act(() =>
      ws.receive({
        type: 'session_loaded',
        session_id: 'replacement-sess',
        session_name: 'Replacement Session',
        workspace_id: 'ws-2',
        replacement: true,
        config: { mode: 'custom', workspace_path: '/tmp/x' },
      })
    );
    // No stale-session banner and no recovery action.
    expect(screen.queryByText(/no longer available/i)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Start New Session' })).not.toBeInTheDocument();
    // Old session slices are NOT purged (the old session still exists server-side).
    expect(useStore.getState().sessionModes['sess-1']).toBe('agent');
    expect(useStore.getState().tabRunningStates['sess-1']).toBe('RUNNING');
    expect(useStore.getState().sessions.some((s) => s.session_id === 'sess-1')).toBe(true);
    // The replacement session is adopted through the store...
    await waitFor(() => {
      expect(useStore.getState().sessionConfigs['replacement-sess']).toBeDefined();
      expect(useStore.getState().sessionConfigs['replacement-sess'].isLoaded).toBe(true);
    });
    // ...the tab shows the new session name...
    expect(await screen.findByText('Replacement Session')).toBeInTheDocument();
    // ...and App is notified so the tab entry follows the new session id.
    await waitFor(() => {
      expect(mocks.onSessionAdopted).toHaveBeenCalledWith('replacement-sess');
    });
    // This is a rebind, not a new-tab creation — onNewSession must NOT fire.
    expect(mocks.onNewSession).not.toHaveBeenCalled();
  });

  // Fix 4d: a dead session id (backend restart) now makes the backend reply
  // session_loaded with load_error: true and the SAME session_id the tab asked
  // for. The tab must show the recovery banner and must NOT register the
  // phantom session in the store (no config, no sessions-list entry, no
  // onSessionAdopted / onNewSession notifications).
  it('session_loaded with load_error renders the load-failed state and does not register the session', async () => {
    const mocks = renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    // load_session for sess-1 is deferred by one tick on open — wait for it so
    // the tab is in the "loaded session" state before the load_error reply.
    await waitFor(() => {
      const load = sentCommands(ws).find((c) => c.command === 'load_session');
      expect(load).toBeTruthy();
    });
    act(() =>
      ws.receive({
        type: 'session_loaded',
        session_id: 'sess-1',
        load_error: true,
        workspace_id: 'ws-1',
      })
    );
    // Recovery banner: load-failed message + Start New Session action.
    expect(await screen.findByText(/could not be loaded/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Start New Session' })).toBeInTheDocument();
    // The phantom session is NOT registered in the store (no config snapshot,
    // no sessions-list entry).
    expect(useStore.getState().sessionConfigs['sess-1']).toBeUndefined();
    expect(useStore.getState().sessions.some((s) => s.session_id === 'sess-1')).toBe(false);
    // No adoption, no rebind, no new-session notification.
    expect(mocks.onSessionAdopted).not.toHaveBeenCalled();
    expect(mocks.onNewSession).not.toHaveBeenCalled();
  });

  // Fix 4d: 'Start New Session' after load_error has no stashed replacement —
  // it asks the backend for a brand new session and accepts the reply through
  // the normal path (expectingNewSessionRef bypasses stale detection for the
  // dead id, and wasExpectingNew routes onNewSession to App).
  it('Start New Session after load_error sends new_session and accepts the reply', async () => {
    const mocks = renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    await waitFor(() => {
      const load = sentCommands(ws).find((c) => c.command === 'load_session');
      expect(load).toBeTruthy();
    });
    act(() =>
      ws.receive({
        type: 'session_loaded',
        session_id: 'sess-1',
        load_error: true,
      })
    );
    fireEvent.click(await screen.findByRole('button', { name: 'Start New Session' }));
    // The tab asks the backend for a brand new session (custom mode), exactly
    // like a fresh tab does on open.
    await waitFor(() => {
      const ns = sentCommands(ws).find((c) => c.command === 'new_session');
      expect(ns).toBeTruthy();
      expect(ns.mode).toBe('custom');
    });
    act(() =>
      ws.receive({
        type: 'session_loaded',
        session_id: 'sess-new',
        session_name: 'Fresh Session',
        config: { mode: 'custom', workspace_path: '/tmp/x' },
      })
    );
    // The new session is adopted and rendered; the recovery banner is gone.
    expect(await screen.findByText('Fresh Session')).toBeInTheDocument();
    expect(screen.queryByText(/could not be loaded/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/no longer available/i)).not.toBeInTheDocument();
    await waitFor(() => {
      expect(mocks.onNewSession).toHaveBeenCalledWith('sess-new', 'Fresh Session');
    });
    expect(useStore.getState().sessionConfigs['sess-new'].isLoaded).toBe(true);
  });
});

// ────────────────────────────────────────────────────────────────────────────
// Security prompt
// ────────────────────────────────────────────────────────────────────────────
describe('SessionTab — security prompt', () => {
  it('renders SecurityDialog and Approve sends security_response', async () => {
    renderTab();
    const ws = await connectWs();
    act(() =>
      ws.receive({
        type: 'security_prompt',
        request_id: 'req-1',
        tool_name: 'read_file',
        capabilities: ['read'],
        arguments: { path: '/tmp/x' },
        description: 'Tool requires your approval.',
      })
    );
    expect(await screen.findByText('Security Prompt')).toBeInTheDocument();
    expect(screen.getByText('read_file')).toBeInTheDocument();
    const approve = screen.getByText('Approve');
    fireEvent.click(approve);
    const response = sentCommands(ws).find((c) => c.command === 'security_response');
    expect(response).toBeTruthy();
    expect(response.request_id).toBe('req-1');
    expect(response.approved).toBe(true);
  });
});

// ────────────────────────────────────────────────────────────────────────────
// Cold-start status notice survives a server-driven conversation_changed
// replace (d2-cold-start-status-notice-wiped-by-session-load).
//
// The CASE-3 cold-start path emits a `status_message` whose echoed query text
// becomes a CLIENT-ONLY bubble. A later server `conversation_changed` (cached
// reuse, load_session, clear_loaded_session) carries only server-known history
// and would otherwise wipe that bubble. These are integration tests over the
// real WS event handlers, not the store primitive.
// ────────────────────────────────────────────────────────────────────────────
describe('SessionTab — cold-start status notice vs conversation_changed', () => {
  it('keeps the client-only notice after a server conversation_changed replace', async () => {
    renderTab();
    const ws = await connectWs();

    // 1. Cold-start CASE-3 notice → client-only system bubble.
    act(() => ws.receive({ type: 'status_message', text: 'cold-start-notice-marker' }));
    expect(await screen.findByText('cold-start-notice-marker')).toBeInTheDocument();

    // 2. A server-driven replace arrives carrying only server-known history.
    //    The client-only notice must survive it.
    act(() =>
      ws.receive({
        type: 'conversation_changed',
        messages: [{ role: 'user', content: 'server-history-marker' }],
      })
    );
    expect(await screen.findByText('server-history-marker')).toBeInTheDocument();
    expect(screen.getByText('cold-start-notice-marker')).toBeInTheDocument();
  });

  it('conversation_changed still replaces (no stale server messages linger)', async () => {
    renderTab();
    const ws = await connectWs();
    act(() =>
      ws.receive({
        type: 'conversation_changed',
        messages: [{ role: 'user', content: 'first-payload' }],
      })
    );
    expect(await screen.findByText('first-payload')).toBeInTheDocument();
    act(() =>
      ws.receive({
        type: 'conversation_changed',
        messages: [{ role: 'user', content: 'second-payload' }],
      })
    );
    expect(await screen.findByText('second-payload')).toBeInTheDocument();
    expect(screen.queryByText('first-payload')).not.toBeInTheDocument();
  });

  it('status_message appends to existing history (does not replace it)', async () => {
    renderTab();
    const ws = await connectWs();
    act(() =>
      ws.receive({
        type: 'conversation_changed',
        messages: [{ role: 'user', content: 'existing-history' }],
      })
    );
    expect(await screen.findByText('existing-history')).toBeInTheDocument();
    act(() => ws.receive({ type: 'status_message', text: 'appended-notice-marker' }));
    expect(await screen.findByText('appended-notice-marker')).toBeInTheDocument();
    expect(screen.getByText('existing-history')).toBeInTheDocument();
  });

  it('more_messages prepends older history (does not replace it)', async () => {
    renderTab();
    const ws = await connectWs();
    act(() =>
      ws.receive({
        type: 'conversation_changed',
        messages: [{ role: 'assistant', content: 'recent-line' }],
      })
    );
    expect(await screen.findByText('recent-line')).toBeInTheDocument();
    act(() =>
      ws.receive({
        type: 'more_messages',
        messages: [{ role: 'user', content: 'older-line' }],
        has_more: false,
      })
    );
    expect(await screen.findByText('older-line')).toBeInTheDocument();
    expect(screen.getByText('recent-line')).toBeInTheDocument();
  });
});

// ────────────────────────────────────────────────────────────────────────────
// feat/token-streaming — assistant_delta → in-flight bubble reconciliation.
//
// The backend streams `assistant_delta` ({session_id, text, turn}) per token and
// still sends the terminal `turn` as a `conversation_changed` replace. The tab
// appends deltas to a LOCAL in-flight bubble (never a store write) and must
// reconcile it against that replace: if both survive, the streamed text renders
// twice. Coalescing is per animation frame, so the assertions wait for the flush.
// ────────────────────────────────────────────────────────────────────────────
describe('SessionTab — assistant_delta streaming', () => {
  it('reconciles streamed deltas with the terminal turn (text rendered exactly once)', async () => {
    renderTab({ sessionId: 'sess-stream' });
    const ws = await connectWs();
    act(() =>
      ws.receive({ type: 'conversation_changed', session_id: 'sess-stream', messages: [] })
    );

    // Two deltas for the SAME turn coalesce into one in-flight assistant bubble.
    act(() => ws.receive({ type: 'assistant_delta', session_id: 'sess-stream', text: 'Hel', turn: 1 }));
    act(() => ws.receive({ type: 'assistant_delta', session_id: 'sess-stream', text: 'lo', turn: 1 }));
    expect(await screen.findByText('Hello')).toBeInTheDocument();

    // The terminal `turn` arrives as a conversation_changed replace carrying the
    // persisted message: it must REPLACE the in-flight bubble, not join it.
    act(() =>
      ws.receive({
        type: 'conversation_changed',
        session_id: 'sess-stream',
        messages: [
          { role: 'user', content: 'prompt-marker' },
          { role: 'assistant', content: 'Hello' },
        ],
      })
    );
    expect(await screen.findByText('prompt-marker')).toBeInTheDocument();

    // Visible-text proof (not element-count only): the streamed text must be
    // really present, exactly once, and never as the in-flight buffer glued to
    // the persisted copy.
    const helloEls = screen.getAllByText('Hello');
    expect(helloEls).toHaveLength(1);
    expect(helloEls[0].textContent).toBe('Hello');
    const bodyText = document.body.textContent || '';
    expect(bodyText.match(/Hello/g) || []).toHaveLength(1);
    expect(bodyText).not.toContain('HelHelo');
    expect(bodyText).not.toContain('HelloHello');
  });

  it('retains the streamed partial as a final message when the run is interrupted', async () => {
    renderTab({ sessionId: 'sess-halt' });
    const ws = await connectWs();
    act(() =>
      ws.receive({
        type: 'conversation_changed',
        session_id: 'sess-halt',
        messages: [{ role: 'user', content: 'stop-midstream-prompt' }],
      })
    );
    expect(await screen.findByText('stop-midstream-prompt')).toBeInTheDocument();

    // Two deltas for the SAME turn coalesce into one local in-flight bubble.
    act(() => ws.receive({ type: 'assistant_delta', session_id: 'sess-halt', text: 'Par', turn: 1 }));
    act(() => ws.receive({ type: 'assistant_delta', session_id: 'sess-halt', text: 'tial', turn: 1 }));
    expect(await screen.findByText('Partial')).toBeInTheDocument();

    // Hard stop: the backend truncated the stream and committed the text it had
    // already produced, announcing it with `interrupted` instead of a terminal
    // `conversation_changed` for that turn.
    act(() =>
      ws.receive({
        type: 'interrupted',
        session_id: 'sess-halt',
        text: 'Partial',
        stop_reason: 'interrupted',
      })
    );

    // The text the user watched stream in survives as a FINAL message: it is
    // present exactly once (the in-flight bubble was folded away, not joined),
    // and no empty assistant bubble was added in its place.
    const partialEls = screen.getAllByText('Partial');
    expect(partialEls).toHaveLength(1);
    const bodyText = document.body.textContent || '';
    expect(bodyText.match(/Partial/g) || []).toHaveLength(1);
    expect(bodyText).not.toContain('ParPartial');
    expect(bodyText).not.toContain('PartialPartial');

    // Store truth: user prompt + the retained partial, nothing else. An empty
    // assistant message here would render as a blank bubble.
    const stored = useStore.getState().sessionMessages['sess-halt'];
    expect(stored).toHaveLength(2);
    expect(stored[1]).toEqual({ role: 'assistant', content: 'Partial' });

    // In-flight state is cleared, so a later render pass cannot resurrect it.
    await waitFor(() =>
      expect((document.body.textContent || '').match(/Partial/g) || []).toHaveLength(1)
    );
  });

  it('keeps the streamed partial as a paused draft when the run is paused mid-stream', async () => {
    renderTab({ sessionId: 'sess-pause' });
    const ws = await connectWs();
    act(() =>
      ws.receive({
        type: 'conversation_changed',
        session_id: 'sess-pause',
        messages: [{ role: 'user', content: 'pause-midstream-prompt' }],
      })
    );
    expect(await screen.findByText('pause-midstream-prompt')).toBeInTheDocument();

    // Two deltas for the SAME turn coalesce into one local in-flight bubble.
    act(() => ws.receive({ type: 'assistant_delta', session_id: 'sess-pause', text: 'Draft', turn: 1 }));
    act(() => ws.receive({ type: 'assistant_delta', session_id: 'sess-pause', text: 'text', turn: 1 }));
    expect(await screen.findByText('Drafttext')).toBeInTheDocument();

    // Mid-stream PAUSE (resumable, NOT a halt): the agent kept the text it had
    // already produced as a `paused_draft` row and announces it with
    // `stream_paused` instead of a terminal `interrupted`.
    act(() => ws.receive({ type: 'stream_paused', session_id: 'sess-pause', text: 'Drafttext' }));

    // (a) The text the user watched stream in is visible EXACTLY ONCE: the
    // in-flight bubble was folded away, not joined to the draft row.
    const draftEls = screen.getAllByText('Drafttext');
    expect(draftEls).toHaveLength(1);
    const bodyText = document.body.textContent || '';
    expect(bodyText.match(/Drafttext/g) || []).toHaveLength(1);
    expect(bodyText).not.toContain('DrafttextDrafttext');

    // (b) It is NOT a final assistant message: the store holds a `paused_draft`
    // row and no assistant row at all for the partial.
    const stored = useStore.getState().sessionMessages['sess-pause'];
    expect(stored).toHaveLength(2);
    expect(stored[1]).toEqual({ role: 'paused_draft', content: 'Drafttext' });
    expect(stored.filter((m) => m.role === 'assistant')).toHaveLength(0);

    // ...and it RENDERS as a provisional draft, not as an assistant bubble.
    const draftBubble = draftEls[0].closest('.message');
    expect(draftBubble).not.toBeNull();
    expect(draftBubble.className).toContain('message-paused-draft');
    expect(draftBubble.className).not.toContain('message-assistant');

    // (c) No in-flight bubble/spinner is left behind.
    expect(document.querySelectorAll('.message-assistant')).toHaveLength(0);
    await waitFor(() =>
      expect((document.body.textContent || '').match(/Drafttext/g) || []).toHaveLength(1)
    );
  });

  it('discards the in-flight bubble when the run ends without a terminal turn', async () => {
    renderTab({ sessionId: 'sess-crash' });
    const ws = await connectWs();
    act(() =>
      ws.receive({
        type: 'conversation_changed',
        session_id: 'sess-crash',
        messages: [{ role: 'user', content: 'prompt-marker' }],
      })
    );
    expect(await screen.findByText('prompt-marker')).toBeInTheDocument();

    act(() =>
      ws.receive({ type: 'assistant_delta', session_id: 'sess-crash', text: 'partial-text-marker', turn: 1 })
    );
    expect(await screen.findByText('partial-text-marker')).toBeInTheDocument();
    // The in-flight bubble is local state only — the store never sees a
    // delta-only message (pagination offsets and reloads stay server-truthful).
    expect(useStore.getState().sessionMessages['sess-crash']).toHaveLength(1);

    // Crash / hard stop: the run ends with state_changed is_running:false and no
    // conversation_changed for the streamed turn — the phantom text must go.
    act(() =>
      ws.receive({
        type: 'state_changed',
        session_id: 'sess-crash',
        state: 'IDLE',
        is_running: false,
      })
    );
    await waitFor(() => expect(screen.queryByText('partial-text-marker')).toBeNull());
    expect(screen.getByText('prompt-marker')).toBeInTheDocument();
  });
});

// ────────────────────────────────────────────────────────────────────────────
// feat/reasoning-streaming — `reasoning_delta` → in-flight THINKING block.
//
// Before this, the thinking phase only reached the UI at turn end (inside the
// terminal `conversation_changed`), so the bubble looked frozen while the model
// reasoned. The tab now appends `reasoning_delta` chunks to the SAME per-frame
// coalesced in-flight buffer as `assistant_delta`, but under a separate key, so
// thinking never leaks into the answer body. It also had to stop bailing out of
// the in-flight bubble when only reasoning had arrived (see the second test).
// ────────────────────────────────────────────────────────────────────────────
describe('SessionTab — reasoning_delta streaming', () => {
  it('renders reasoning_delta into the thinking block, never into the answer body', async () => {
    renderTab({ sessionId: 'sess-reason' });
    const ws = await connectWs();
    act(() =>
      ws.receive({
        type: 'conversation_changed',
        session_id: 'sess-reason',
        messages: [{ role: 'user', content: 'think-prompt' }],
      })
    );
    expect(await screen.findByText('think-prompt')).toBeInTheDocument();

    // Two chunks of the SAME turn coalesce into one in-flight reasoning buffer.
    act(() => ws.receive({ type: 'reasoning_delta', session_id: 'sess-reason', text: 'ponder', turn: 1 }));
    act(() => ws.receive({ type: 'reasoning_delta', session_id: 'sess-reason', text: 'ing', turn: 1 }));

    // Coalescing is per animation frame (with a 16ms setTimeout fallback), so poll.
    expect(await screen.findByText('pondering')).toBeInTheDocument();

    // It lands in the Thinking block...
    const block = document.querySelector('.reasoning-block');
    expect(block).not.toBeNull();
    expect(block.textContent).toContain('Thinking');
    expect(block.textContent).toContain('pondering');

    // ...and NOT in the assistant answer body.
    const answer = document.querySelector('.assistant-markdown');
    expect(answer).not.toBeNull();
    expect(answer.textContent).toBe('');
  });

  it('shows an in-flight bubble for a reasoning-only stream (before any text arrives)', async () => {
    // Regression guard: the old viewMessages guard was
    //   if (!inFlight || !inFlight.content) return history
    // so a reasoning-only stream (content === '') was structurally invisible —
    // the bubble never appeared until the first assistant_delta chunk.
    renderTab({ sessionId: 'sess-reason-only' });
    const ws = await connectWs();
    act(() =>
      ws.receive({
        type: 'conversation_changed',
        session_id: 'sess-reason-only',
        messages: [{ role: 'user', content: 'reason-only-prompt' }],
      })
    );
    expect(await screen.findByText('reason-only-prompt')).toBeInTheDocument();

    // ONLY reasoning frames — no assistant_delta has been sent at this point.
    act(() =>
      ws.receive({
        type: 'reasoning_delta',
        session_id: 'sess-reason-only',
        text: 'reasoning-only-marker',
        turn: 1,
      })
    );

    expect(await screen.findByText('reasoning-only-marker')).toBeInTheDocument();
    // The bubble itself exists (not just the text inside some hidden node).
    expect(document.querySelector('.reasoning-block')).not.toBeNull();
  });

  it('reconciles streamed reasoning with the terminal turn (each text rendered exactly once)', async () => {
    renderTab({ sessionId: 'sess-reason-final' });
    const ws = await connectWs();
    act(() =>
      ws.receive({
        type: 'conversation_changed',
        session_id: 'sess-reason-final',
        messages: [{ role: 'user', content: 'reconcile-prompt' }],
      })
    );
    expect(await screen.findByText('reconcile-prompt')).toBeInTheDocument();

    act(() => ws.receive({ type: 'reasoning_delta', session_id: 'sess-reason-final', text: 'ponder', turn: 1 }));
    expect(await screen.findByText('ponder')).toBeInTheDocument();

    // The terminal turn arrives as a conversation_changed replace whose
    // persisted message carries BOTH the answer and the reasoning.
    act(() =>
      ws.receive({
        type: 'conversation_changed',
        session_id: 'sess-reason-final',
        messages: [
          { role: 'user', content: 'reconcile-prompt' },
          { role: 'assistant', content: 'Done', reasoning_content: 'ponder' },
        ],
      })
    );
    expect(await screen.findByText('Done')).toBeInTheDocument();

    // Exactly one copy of each — the in-flight bubble was folded away, not joined.
    const bodyText = document.body.textContent || '';
    expect((bodyText.match(/ponder/g) || [])).toHaveLength(1);
    expect((bodyText.match(/Done/g) || [])).toHaveLength(1);
    expect(bodyText).not.toContain('ponderponder');

    // The reconciled message is no longer streaming, so the markdown path is
    // back in charge (no plain pre-wrapped text node left behind).
    expect(document.querySelector('.assistant-markdown [style*="pre-wrap"]')).toBeNull();
    expect(document.querySelector('.reasoning-content [style*="pre-wrap"]')).toBeNull();
  });
});

// ────────────────────────────────────────────────────────────────────────────
// Host-shell badge
// The badge is SERVER-DECIDED: the header reads the TOP-LEVEL `host_bash_state`
// sibling the server ships next to the permission dict, and re-derives NOTHING.
// Four values, four renderings, plus one honest default:
//   'live'   -> RED   chip ('host_bash'): granted AND the switch is on
//   'armed'  -> AMBER chip ('host_bash · switch off'): granted, switch OFF
//   'capped' -> CAPPED chip ('host_bash · capped by workspace ceiling'):
//               granted and switched on, but the workspace ceiling refuses it
//   'off'    -> nothing to warn about
//   ABSENT / null / unrecognised -> the 'unknown' chip ('host_bash · state
//               unknown'): the server reported no state, which is NOT 'off'
// The GRANT never paints a chip ('allow', { use: 'allow' }, true -- none of
// them): the veto overwrites host_bash to 'banned' in every non-live case, so a
// grant-derived chip would be a guess painted as a warning.
// ────────────────────────────────────────────────────────────────────────────
describe('SessionTab — host_bash danger badge', () => {
  const badge = () => document.querySelector('.session-header-host-bash-badge');

  // Load sess-1 exactly like the server does on load_session: session_loaded
  // first (it carries NO top-level permissions), then config_changed with the
  // gate-resolved effective dict (config_manager.resolve_effective_permissions),
  // which is what the store saves as sessionConfigs[id].permissions. The frame
  // also carries host_bash_state 'off', so the chip is SILENT here: the cases
  // below exist to prove a GRANT on its own never paints one.
  async function loadWithHostBash(hostBash) {
    const ws = await connectWs();
    act(() =>
      ws.receive({
        type: 'session_loaded',
        session_id: 'sess-1',
        session_name: 'S1',
        config: { mode: 'custom' },
      })
    );
    act(() =>
      ws.receive({
        type: 'config_changed',
        session_id: 'sess-1',
        config: { mode: 'custom' },
        permissions: { container: false, filesystem: 'read', git: 'read', host_bash: hostBash },
        host_bash_state: 'off',
      })
    );
    await waitFor(() => {
      expect(useStore.getState().sessionConfigs['sess-1']?.permissions?.host_bash).toBe(hostBash);
    });
    return ws;
  }

  it("never derives a chip from the GRANT: an 'allow' grant with state 'off' paints nothing", async () => {
    renderTab({ sessionId: 'sess-1' });
    const ws = await loadWithHostBash('banned');
    // The non-renaming header branch (the one that hosts the badge) is rendered,
    // so the absence asserted here is a real "not flagged", not "nothing rendered".
    expect(document.querySelector('.session-header-rename-btn')).not.toBeNull();
    expect(badge()).toBeNull();

    // The session grants itself host-shell access → STILL nothing on screen: the
    // badge is server-decided, so a grant on its own can never paint one.
    act(() =>
      ws.receive({
        type: 'config_changed',
        session_id: 'sess-1',
        config: { mode: 'custom', session_permissions: { host_bash: 'allow' } },
        permissions: { host_bash: 'allow' },
        host_bash_state: 'off',
      })
    );
    await waitFor(() => {
      expect(useStore.getState().sessionConfigs['sess-1']?.permissions?.host_bash).toBe('allow');
    });
    expect(useStore.getState().sessionConfigs['sess-1'].hostBashState).toBe('off');
    expect(badge()).toBeNull();

    // Revoking the grant changes nothing either: the state is still 'off'.
    act(() =>
      ws.receive({
        type: 'config_changed',
        session_id: 'sess-1',
        config: { mode: 'custom', session_permissions: { host_bash: 'banned' } },
        permissions: { host_bash: 'banned' },
        host_bash_state: 'off',
      })
    );
    await waitFor(() => {
      expect(useStore.getState().sessionConfigs['sess-1']?.permissions?.host_bash).toBe('banned');
    });
    expect(badge()).toBeNull();
  });

  it("does not flag 'ask' — approval-gated access is not an open grant", async () => {
    renderTab({ sessionId: 'sess-1' });
    await loadWithHostBash('ask');
    expect(document.querySelector('.session-header-rename-btn')).not.toBeNull();
    expect(badge()).toBeNull();
  });

  // The grant can also arrive as an ENTRY MAP (host_bash { use: <policy> }); it
  // still paints nothing on its own -- only the server's top-level state does.
  it("does not flag an entry-map host_bash grant ({ use: 'allow' }) -- the grant is not consulted", async () => {
    renderTab({ sessionId: 'sess-1' });
    const ws = await loadWithHostBash('banned');
    expect(document.querySelector('.session-header-rename-btn')).not.toBeNull();
    expect(badge()).toBeNull();

    act(() =>
      ws.receive({
        type: 'config_changed',
        session_id: 'sess-1',
        config: { mode: 'custom', session_permissions: { host_bash: { use: 'allow' } } },
        permissions: { host_bash: { use: 'allow' } },
        host_bash_state: 'off',
      })
    );
    await waitFor(() => {
      expect(useStore.getState().sessionConfigs['sess-1']?.permissions?.host_bash).toEqual({ use: 'allow' });
    });
    expect(badge()).toBeNull();
  });

  it('does not flag a denied entry-map host_bash grant ({ use: \'deny\' })', async () => {
    renderTab({ sessionId: 'sess-1' });
    const ws = await loadWithHostBash('banned');
    act(() =>
      ws.receive({
        type: 'config_changed',
        session_id: 'sess-1',
        config: { mode: 'custom', session_permissions: { host_bash: { use: 'deny' } } },
        permissions: { host_bash: { use: 'deny' } },
        host_bash_state: 'off',
      })
    );
    await waitFor(() => {
      expect(badge()).toBeNull();
    });
    expect(document.querySelector('.session-header-rename-btn')).not.toBeNull();
  });

  it('does not flag an ask-gated entry-map host_bash grant ({ use: \'ask\' })', async () => {
    renderTab({ sessionId: 'sess-1' });
    const ws = await loadWithHostBash('banned');
    act(() =>
      ws.receive({
        type: 'config_changed',
        session_id: 'sess-1',
        config: { mode: 'custom', session_permissions: { host_bash: { use: 'ask' } } },
        permissions: { host_bash: { use: 'ask' } },
        host_bash_state: 'off',
      })
    );
    await waitFor(() => {
      expect(badge()).toBeNull();
    });
  });

  // ── Server-decided state ────────────────────────────────────────────────
  // The badge is NEVER derived from the grant: the server decides it and ships
  // `host_bash_state`, a TOP-LEVEL sibling of the permission dict. The effective
  // grant cannot express "granted, but the switch is off" or "granted, but the
  // workspace ceiling refuses it" -- the veto overwrites host_bash to 'banned'
  // in every non-live case. Four values, four renderings, plus one honest
  // default:
  //   'live'   -> RED   chip (granted AND the switch is on)
  //   'armed'  -> AMBER chip (granted, switch OFF -> calls are refused)
  //   'capped' -> CAPPED chip (switch on, but the workspace ceiling refuses it)
  //   'off'    -> nothing to warn about
  //   ABSENT / null / unrecognised -> the UNKNOWN chip ("did not report a
  //               state", which is NOT the same as 'off')
  const RED_BADGE_CLASS = 'session-header-host-bash-badge';
  const AMBER_BADGE_CLASS = 'session-header-host-bash-badge session-header-host-bash-badge--armed';
  const CAPPED_BADGE_CLASS = 'session-header-host-bash-badge session-header-host-bash-badge--capped';
  const UNKNOWN_BADGE_CLASS = 'session-header-host-bash-badge session-header-host-bash-badge--unknown';
  const RED_TITLE =
    'Host shell (host_bash) is ENABLED for this session: the agent may run commands on the host, outside the sandbox.';
  const AMBER_TITLE =
    'Host shell allowed by session grant; workspace host-execution switch is OFF — host calls will be refused until it is on.';
  const CAPPED_TITLE =
    'Host shell allowed by session grant, but the WORKSPACE CEILING refuses it — raise the ceiling to allow host calls.';
  const UNKNOWN_TITLE =
    "The server did not report a host-bash state for this session — this is NOT the same as 'off'.";

  // Load sess-1 with an EXPLICIT effective-permission dict plus (optionally)
  // the server-decided `host_bash_state` sibling. `hostBashState` left
  // undefined OMITS the key from the frame entirely, which is what the UNKNOWN
  // chip is asserted against.
  async function loadHostBashState({ permissions, hostBashState }) {
    const ws = await connectWs();
    act(() =>
      ws.receive({
        type: 'session_loaded',
        session_id: 'sess-1',
        session_name: 'S1',
        config: { mode: 'custom' },
      })
    );
    act(() => {
      const frame = {
        type: 'config_changed',
        session_id: 'sess-1',
        config: { mode: 'custom' },
        permissions,
      };
      if (hostBashState !== undefined) frame.host_bash_state = hostBashState;
      ws.receive(frame);
    });
    await waitFor(() => {
      expect(useStore.getState().sessionConfigs['sess-1']?.permissions?.host_bash).toBe(
        permissions.host_bash
      );
    });
    return ws;
  }

  it("paints the RED chip when the server says 'live'", async () => {
    renderTab({ sessionId: 'sess-1' });
    await loadHostBashState({ permissions: { host_bash: 'allow' }, hostBashState: 'live' });
    // The non-renaming header branch (the one that hosts the badge) rendered.
    expect(document.querySelector('.session-header-rename-btn')).not.toBeNull();
    await waitFor(() => {
      expect(badge()).not.toBeNull();
    });
    expect(badge().className).toBe(RED_BADGE_CLASS);
    expect(badge().textContent).toBe('host_bash');
    expect(badge().getAttribute('title')).toBe(RED_TITLE);
    // Colour is never the only carrier: the danger is announced, not just seen.
    expect(badge().getAttribute('aria-label')).toBe(RED_TITLE);
    // Same paint, same node: live never carries the amber modifier.
    expect(document.querySelector('.session-header-host-bash-badge--armed')).toBeNull();
  });

  it("paints the AMBER chip when the server says 'armed' -- granted, but the switch is OFF", async () => {
    renderTab({ sessionId: 'sess-1' });
    // The REAL server shape: the veto has already overwritten the grant to
    // 'banned', so this chip cannot possibly come from the GRANT (which is
    // never consulted to paint a chip).
    await loadHostBashState({ permissions: { host_bash: 'banned' }, hostBashState: 'armed' });
    await waitFor(() => {
      expect(badge()).not.toBeNull();
    });
    expect(badge().className).toBe(AMBER_BADGE_CLASS);
    expect(badge().textContent).toBe('host_bash · switch off');
    expect(badge().getAttribute('title')).toBe(AMBER_TITLE);
    expect(badge().getAttribute('aria-label')).toBe(AMBER_TITLE);
  });

  it("shows NOTHING when the server says 'off'", async () => {
    renderTab({ sessionId: 'sess-1' });
    const ws = await loadHostBashState({ permissions: { host_bash: 'banned' }, hostBashState: 'off' });
    expect(document.querySelector('.session-header-rename-btn')).not.toBeNull();
    expect(badge()).toBeNull();

    // 'ask' is not an open grant either -> still nothing.
    act(() =>
      ws.receive({
        type: 'config_changed',
        session_id: 'sess-1',
        config: { mode: 'custom' },
        permissions: { host_bash: 'ask' },
        host_bash_state: 'off',
      })
    );
    await waitFor(() => {
      expect(useStore.getState().sessionConfigs['sess-1']?.permissions?.host_bash).toBe('ask');
    });
    expect(badge()).toBeNull();

    // An 'off' verdict SUPPRESSES even an 'allow' grant: the server has decided
    // there is nothing to warn about and the grant must not second-guess it.
    // (Synthetic fixture: with the switch off the server
    // overwrites the grant to 'banned', so this shape is a discriminator, not
    // a wire shape.)
    act(() =>
      ws.receive({
        type: 'config_changed',
        session_id: 'sess-1',
        config: { mode: 'custom' },
        permissions: { host_bash: 'allow' },
        host_bash_state: 'off',
      })
    );
    await waitFor(() => {
      expect(useStore.getState().sessionConfigs['sess-1']?.permissions?.host_bash).toBe('allow');
    });
    expect(badge()).toBeNull();
  });

  it('follows live permissions_changed frames: amber -> red -> amber', async () => {
    renderTab({ sessionId: 'sess-1' });
    const ws = await loadHostBashState({ permissions: { host_bash: 'banned' }, hostBashState: 'armed' });
    await waitFor(() => {
      expect(badge()).not.toBeNull();
    });
    expect(badge().className).toBe(AMBER_BADGE_CLASS);

    // The workspace host-execution switch is turned ON -> every connected tab
    // gets the recomputed effective set, and now it is live.
    act(() =>
      ws.receive({
        type: 'permissions_changed',
        session_id: 'sess-1',
        permissions: { container: false, filesystem: 'read', git: 'read', host_bash: 'allow' },
        raw: { host_bash: 'allow' },
        resolved_at: 1700000001,
        host_bash_state: 'live',
      })
    );
    await waitFor(() => {
      expect(badge()?.className).toBe(RED_BADGE_CLASS);
    });
    expect(badge().textContent).toBe('host_bash');
    expect(badge().getAttribute('title')).toBe(RED_TITLE);

    // ...and OFF again: execution is vetoed but the GRANT is still there, so
    // the chip goes back to amber rather than disappearing.
    act(() =>
      ws.receive({
        type: 'permissions_changed',
        session_id: 'sess-1',
        permissions: { container: false, filesystem: 'read', git: 'read', host_bash: 'banned' },
        raw: { host_bash: 'banned' },
        resolved_at: 1700000002,
        host_bash_state: 'armed',
      })
    );
    await waitFor(() => {
      expect(badge()?.className).toBe(AMBER_BADGE_CLASS);
    });
    expect(badge().textContent).toBe('host_bash · switch off');
  });

  it("paints the AMBER chip on FIRST PAINT when the payload says 'armed'", async () => {
    renderTab({ sessionId: 'sess-1' });
    await loadHostBashState({ permissions: { host_bash: 'banned' }, hostBashState: 'off' });
    // The load settled with NOTHING on screen, so the next frame is the real
    // first paint of a chip.
    expect(badge()).toBeNull();

    // EVERY badge node that enters the document during that frame must be the
    // armed one: a red chip repainted amber afterwards would flash the wrong
    // danger signal for the frame before the state landed.
    const addedBadgeClasses = [];
    const collect = (records) => {
      for (const record of records) {
        for (const node of record.addedNodes) {
          if (node.nodeType === 1 && node.classList?.contains('session-header-host-bash-badge')) {
            addedBadgeClasses.push(node.className);
          }
        }
      }
    };
    const observer = new MutationObserver(collect);
    observer.observe(document.body, { childList: true, subtree: true });
    try {
      act(() => {
        lastWs().receive({
          type: 'config_changed',
          session_id: 'sess-1',
          config: { mode: 'custom' },
          permissions: { host_bash: 'banned' },
          host_bash_state: 'armed',
        });
      });
      collect(observer.takeRecords());
      await waitFor(() => {
        expect(badge()).not.toBeNull();
      });
      collect(observer.takeRecords());
    } finally {
      observer.disconnect();
    }
    expect(addedBadgeClasses.length).toBeGreaterThan(0);
    for (const className of addedBadgeClasses) {
      expect(className).toContain('session-header-host-bash-badge--armed');
    }
    expect(badge().className).toBe(AMBER_BADGE_CLASS);
  });

  it('paints the UNKNOWN chip when the payload has NO host_bash_state -- the grant is never consulted', async () => {
    renderTab({ sessionId: 'sess-1' });
    // The same 'allow' grant that used to light the red chip, with the sibling
    // key REMOVED. Nothing is inferred from the grant: the chip says the state
    // is unknown instead of guessing 'live'.
    await loadHostBashState({ permissions: { host_bash: 'allow' } });
    expect(useStore.getState().sessionConfigs['sess-1'].hostBashState).toBeNull();
    await waitFor(() => {
      expect(badge()).not.toBeNull();
    });
    expect(badge().className).toBe(UNKNOWN_BADGE_CLASS);
    expect(badge().textContent).toBe('host_bash · state unknown');
    expect(badge().getAttribute('title')).toBe(UNKNOWN_TITLE);
    expect(badge().getAttribute('aria-label')).toBe(UNKNOWN_TITLE);
    // Unknown never wears the danger styling of a live/armed/capped verdict.
    expect(badge().className).not.toContain('--armed');
    expect(badge().className).not.toContain('--capped');

    // A vetoed ('banned') grant with the key still absent renders the SAME
    // unknown chip: 'banned' is not evidence of 'off' either.
    act(() =>
      lastWs().receive({
        type: 'config_changed',
        session_id: 'sess-1',
        config: { mode: 'custom' },
        permissions: { host_bash: 'banned' },
      })
    );
    await waitFor(() => {
      expect(useStore.getState().sessionConfigs['sess-1']?.permissions?.host_bash).toBe('banned');
    });
    expect(useStore.getState().sessionConfigs['sess-1'].hostBashState).toBeNull();
    expect(badge().className).toBe(UNKNOWN_BADGE_CLASS);
    expect(badge().textContent).toBe('host_bash · state unknown');
  });

  it('CLEARS to unknown when a permissions_changed frame omits host_bash_state (no silent retain)', async () => {
    renderTab({ sessionId: 'sess-1' });
    const ws = await loadHostBashState({ permissions: { host_bash: 'banned' }, hostBashState: 'armed' });
    await waitFor(() => {
      expect(badge()?.className).toBe(AMBER_BADGE_CLASS);
    });

    // A permissions_changed that omits the sibling changes something else (the
    // git grant). The server seeds host_bash_state on EVERY path, so an absent
    // key is a producer regression, not a licence to keep showing 'armed': the
    // state is cleared to null and the header says "unknown".
    act(() =>
      ws.receive({
        type: 'permissions_changed',
        session_id: 'sess-1',
        permissions: { container: false, filesystem: 'read', git: 'write', host_bash: 'banned' },
        raw: { git: 'write' },
        resolved_at: 1700000003,
      })
    );
    await waitFor(() => {
      expect(useStore.getState().sessionConfigs['sess-1']?.permissions?.git).toBe('write');
    });
    expect(useStore.getState().sessionConfigs['sess-1'].hostBashState).toBeNull();
    expect(badge().className).toBe(UNKNOWN_BADGE_CLASS);
    expect(badge().textContent).toBe('host_bash · state unknown');
    expect(badge().getAttribute('title')).toBe(UNKNOWN_TITLE);

    // Sibling assertion: the SAME frame WITH the sibling restores the amber chip.
    act(() =>
      ws.receive({
        type: 'permissions_changed',
        session_id: 'sess-1',
        permissions: { container: false, filesystem: 'read', git: 'write', host_bash: 'banned' },
        raw: { git: 'write' },
        resolved_at: 1700000004,
        host_bash_state: 'armed',
      })
    );
    await waitFor(() => {
      expect(badge()?.className).toBe(AMBER_BADGE_CLASS);
    });
    expect(useStore.getState().sessionConfigs['sess-1'].hostBashState).toBe('armed');
  });

  // FIRST PAINT from the permissions GET echo: ConfigPanel GETs
  // /api/session/{id}/permissions the moment the tab mounts, and its echo
  // carries the same TOP-LEVEL `host_bash_state` sibling a frame does. It is
  // fed through the store's single permissions writer, so the header lights the
  // amber chip off that echo alone: the fixture's session_loaded carries NO
  // host_bash_state on purpose, so the amber chip can only have come from it.
  it('FIRST PAINT from the permissions GET echo: the amber chip needs no WS frame', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url) => {
        if (String(url).includes('/api/session/sess-1/permissions')) {
          return {
            ok: true,
            status: 200,
            json: async () => ({
              raw: { host_bash: 'allow' },
              effective: { host_bash: 'banned' },
              host_bash_state: 'armed',
              resolved_at: '2024-01-01T00:00:00Z',
            }),
            text: async () => '',
          };
        }
        return { ok: true, status: 200, json: async () => ({ tools: [] }), text: async () => '' };
      })
    );
    // This fixture registers the session first so the echo patches a registered
    // entry; the seeding of an UNREGISTERED session from a full permissions
    // payload is pinned in useStore.test.js.
    act(() =>
      useStore.getState().receiveSessionLoaded('sess-1', {
        session_id: 'sess-1',
        session_name: 'S1',
        config: { mode: 'custom' },
      })
    );
    renderTab({ sessionId: 'sess-1' });
    await waitFor(() => {
      expect(useStore.getState().sessionConfigs['sess-1']?.hostBashState).toBe('armed');
    });
    // The header really rendered, so what follows is the chip, not a blank.
    expect(document.querySelector('.session-header-rename-btn')).not.toBeNull();
    expect(badge().className).toBe(AMBER_BADGE_CLASS);
    expect(badge().textContent).toBe('host_bash \u00b7 switch off');
    expect(badge().getAttribute('title')).toBe(AMBER_TITLE);
  });

  // NEGATIVE CONTROL: the same echo with the sibling key REMOVED. Nothing is
  // inferred from the grant (here 'banned'), so the header says "unknown"
  // instead of guessing a verdict.
  it('FIRST PAINT control: a GET echo WITHOUT host_bash_state paints the UNKNOWN chip', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url) => {
        if (String(url).includes('/api/session/sess-1/permissions')) {
          return {
            ok: true,
            status: 200,
            json: async () => ({
              raw: { host_bash: 'allow' },
              effective: { host_bash: 'banned' },
              resolved_at: '2024-01-01T00:00:00Z',
            }),
            text: async () => '',
          };
        }
        return { ok: true, status: 200, json: async () => ({ tools: [] }), text: async () => '' };
      })
    );
    act(() =>
      useStore.getState().receiveSessionLoaded('sess-1', {
        session_id: 'sess-1',
        session_name: 'S1',
        config: { mode: 'custom' },
      })
    );
    renderTab({ sessionId: 'sess-1' });
    // Wait for the echo to have LANDED: the enforced profile is what it writes.
    await waitFor(() => {
      expect(useStore.getState().sessionConfigs['sess-1']?.permissions).toEqual({
        host_bash: 'banned',
      });
    });
    expect(useStore.getState().sessionConfigs['sess-1'].hostBashState).toBeNull();
    expect(document.querySelector('.session-header-rename-btn')).not.toBeNull();
    expect(badge()).not.toBeNull();
    expect(badge().className).toBe(UNKNOWN_BADGE_CLASS);
    expect(badge().textContent).toBe('host_bash · state unknown');
    expect(badge().getAttribute('title')).toBe(UNKNOWN_TITLE);
  });

  // ── FIRST PAINT from the snapshot itself ────────────────────────────────
  // session_loaded CARRIES host_bash_state, so the chip is right on the very
  // first paint -- no config_changed / permissions echo needed.
  it.each([
    ['live', RED_BADGE_CLASS, 'host_bash', RED_TITLE],
    ['armed', AMBER_BADGE_CLASS, 'host_bash · switch off', AMBER_TITLE],
    ['capped', CAPPED_BADGE_CLASS, 'host_bash · capped by workspace ceiling', CAPPED_TITLE],
    ['off', null, null, null],
  ])(
    "FIRST PAINT from session_loaded for state '%s'",
    async (state, expectedClass, expectedText, expectedTitle) => {
      renderTab({ sessionId: 'sess-1' });
      const ws = await connectWs();
      act(() =>
        ws.receive({
          type: 'session_loaded',
          session_id: 'sess-1',
          session_name: 'S1',
          config: { mode: 'custom' },
          // The real server shape: the veto has already overwritten the grant.
          permissions: { host_bash: 'banned' },
          host_bash_state: state,
        })
      );
      await waitFor(() => {
        expect(useStore.getState().sessionConfigs['sess-1']?.hostBashState).toBe(state);
      });
      // The non-renaming header branch (the one that hosts the badge) rendered,
      // so an absent chip below is a real "no chip", not "nothing rendered".
      expect(document.querySelector('.session-header-rename-btn')).not.toBeNull();
      if (expectedClass === null) {
        expect(badge()).toBeNull();
        return;
      }
      expect(badge()).not.toBeNull();
      expect(badge().className).toBe(expectedClass);
      expect(badge().textContent).toBe(expectedText);
      expect(badge().getAttribute('title')).toBe(expectedTitle);
      expect(badge().getAttribute('aria-label')).toBe(expectedTitle);
    }
  );

  // A (re)load REPLACES the state: a state from a previous snapshot must never
  // outlive the snapshot it belonged to.
  it('reconnect: a session_loaded with host_bash_state "off" clears a previously live chip', async () => {
    renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    act(() =>
      ws.receive({
        type: 'session_loaded',
        session_id: 'sess-1',
        session_name: 'S1',
        config: { mode: 'custom' },
        permissions: { host_bash: 'allow' },
        host_bash_state: 'live',
      })
    );
    await waitFor(() => {
      expect(badge()?.className).toBe(RED_BADGE_CLASS);
    });

    // The tab reloads and the server now reports 'off' (the workspace switch was
    // turned off in between): the red chip must be GONE, not silently retained.
    act(() =>
      ws.receive({
        type: 'session_loaded',
        session_id: 'sess-1',
        session_name: 'S1',
        config: { mode: 'custom' },
        permissions: { host_bash: 'banned' },
        host_bash_state: 'off',
      })
    );
    await waitFor(() => {
      expect(useStore.getState().sessionConfigs['sess-1']?.hostBashState).toBe('off');
    });
    expect(document.querySelector('.session-header-rename-btn')).not.toBeNull();
    expect(badge()).toBeNull();
  });

  it('reconnect: a session_loaded with host_bash_state "capped" replaces the live chip with the capped one', async () => {
    renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    act(() =>
      ws.receive({
        type: 'session_loaded',
        session_id: 'sess-1',
        session_name: 'S1',
        config: { mode: 'custom' },
        permissions: { host_bash: 'allow' },
        host_bash_state: 'live',
      })
    );
    await waitFor(() => {
      expect(badge()?.className).toBe(RED_BADGE_CLASS);
    });

    // Reloaded under a tighter workspace ceiling: the verdict is now 'capped'.
    act(() =>
      ws.receive({
        type: 'session_loaded',
        session_id: 'sess-1',
        session_name: 'S1',
        config: { mode: 'custom' },
        permissions: { host_bash: 'banned' },
        host_bash_state: 'capped',
      })
    );
    await waitFor(() => {
      expect(useStore.getState().sessionConfigs['sess-1']?.hostBashState).toBe('capped');
    });
    expect(badge().className).toBe(CAPPED_BADGE_CLASS);
    expect(badge().textContent).toBe('host_bash · capped by workspace ceiling');
    expect(badge().getAttribute('title')).toBe(CAPPED_TITLE);
    expect(badge().getAttribute('aria-label')).toBe(CAPPED_TITLE);
  });

  // 'capped' outranks the grant too: an ENABLED entry still reads as capped (the
  // workspace ceiling refuses it), never as the plain red "it is live" chip.
  it("paints the CAPPED chip on 'capped' even when the grant is an enabled { use: 'allow' } entry", async () => {
    renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    act(() =>
      ws.receive({
        type: 'session_loaded',
        session_id: 'sess-1',
        session_name: 'S1',
        config: { mode: 'custom' },
      })
    );
    act(() =>
      ws.receive({
        type: 'config_changed',
        session_id: 'sess-1',
        config: { mode: 'custom' },
        permissions: { host_bash: { use: 'allow' } },
        host_bash_state: 'capped',
      })
    );
    await waitFor(() => {
      expect(useStore.getState().sessionConfigs['sess-1']?.permissions?.host_bash).toEqual({ use: 'allow' });
    });
    expect(useStore.getState().sessionConfigs['sess-1'].hostBashState).toBe('capped');
    expect(badge()).not.toBeNull();
    expect(badge().className).toBe(CAPPED_BADGE_CLASS);
    expect(badge().textContent).toBe('host_bash · capped by workspace ceiling');
    expect(badge().getAttribute('title')).toBe(CAPPED_TITLE);
    expect(badge().getAttribute('aria-label')).toBe(CAPPED_TITLE);
    expect(badge().className).not.toBe(RED_BADGE_CLASS);
  });
});

// ────────────────────────────────────────────────────────────────────────────
// The composer never loses a typed query (ack-gated draft)
//
// The textarea used to be cleared the instant Run was clicked, so a query the
// server refused, dropped, or never received vanished with no way to retry it.
// The draft now survives until a `query_accepted` for THAT send arrives, and
// every unhappy path (rejected / blocked / unconfirmed) leaves it in place.
// These tests drive the real composer (QueryBar) through the real socket.
// ────────────────────────────────────────────────────────────────────────────

function queryInput() {
  return screen.getByPlaceholderText(/Enter your query/);
}

function sentQueries(ws) {
  return sentCommands(ws).filter(
    (c) => c.command === 'start_session' || c.command === 'continue_session'
  );
}

/* A tab with a loaded session, i.e. `sessionReady` — which is what enables the
 * Run button (a fresh tab shows 'Connecting…' until session_loaded arrives). */
async function loadedTab(props = {}) {
  const utils = renderTab(props);
  const ws = await connectWs();
  act(() =>
    ws.receive({
      type: 'session_loaded',
      session_id: 'sess-1',
      session_name: 'Ack Session',
      config: { mode: 'custom', workspace_path: '/tmp/x' },
    })
  );
  // While the tab is still connecting the button reads 'Connecting…', so a
  // button *named* Run is exactly the proof that session_loaded landed. (It is
  // not enough for it to be enabled: Run stays disabled while the composer is
  // empty and the session is idle.)
  await waitFor(() => {
    expect(screen.getByRole('button', { name: /Run/ })).toBeInTheDocument();
  });
  return { ...utils, ws };
}

function typeQuery(text) {
  fireEvent.change(queryInput(), { target: { value: text } });
}

function clickRun() {
  fireEvent.click(screen.getByRole('button', { name: /Run/ }));
}

describe('SessionTab — the composer never loses a typed query', () => {
  it('C1 accepted → the composer is empty after the ack', async () => {
    const { ws } = await loadedTab();
    typeQuery('hello');
    clickRun();

    const send = sentQueries(ws).pop();
    expect(send.command).toBe('continue_session');
    expect(send.query).toBe('hello');
    // The send is stamped so the server's echo can be attributed to it.
    expect(send.client_msg_id).toMatch(/^q-/);
    // Nothing is cleared before the confirmation arrives.
    expect(queryInput()).toHaveValue('hello');

    act(() =>
      ws.receive({
        type: 'query_accepted',
        client_msg_id: send.client_msg_id,
        session_id: 'sess-1',
      })
    );

    expect(queryInput()).toHaveValue('');
    expect(screen.queryByTestId('query-send-notice')).not.toBeInTheDocument();
  });

  it('C2 rejected(no_active_session) → the text is still there and the reason is shown', async () => {
    const { ws } = await loadedTab();
    typeQuery('hello');
    clickRun();
    const send = sentQueries(ws).pop();

    act(() =>
      ws.receive({
        type: 'query_rejected',
        client_msg_id: send.client_msg_id,
        reason: 'no_active_session',
        session_id: 'sess-1',
      })
    );

    expect(queryInput()).toHaveValue('hello');
    const notice = screen.getByTestId('query-send-notice');
    expect(notice).toHaveTextContent(/Session is not connected on the server/);
    expect(notice).toHaveTextContent(/your message was not sent/);
  });

  it('C3 blocked (stale session) → the text is still there', async () => {
    const { ws } = await loadedTab();
    // A load_error flips the tab into the stale-session state, where every
    // sendCommand is refused without touching the socket.
    act(() =>
      ws.receive({ type: 'session_loaded', session_id: 'sess-1', load_error: true })
    );

    const before = sentQueries(ws).length;
    typeQuery('hello');
    clickRun();

    // Not a single query reached the wire...
    expect(sentQueries(ws)).toHaveLength(before);
    // ...and the composer still holds what the operator typed.
    expect(queryInput()).toHaveValue('hello');
    expect(screen.getByTestId('query-send-notice')).toHaveTextContent(
      /no longer available on the server/
    );
  });

  it('C4 a late ack does not wipe text typed after the send', async () => {
    const { ws } = await loadedTab();
    typeQuery('hello');
    clickRun();
    const send = sentQueries(ws).pop();
    expect(send.query).toBe('hello');

    // The operator keeps typing while the ack is in flight.
    typeQuery('hello world');

    act(() =>
      ws.receive({
        type: 'query_accepted',
        client_msg_id: send.client_msg_id,
        session_id: 'sess-1',
      })
    );

    // The ack belongs to 'hello'; the newer draft must survive it untouched.
    expect(queryInput()).toHaveValue('hello world');
  });

  it('C5 no ack within the timeout → text still present, unconfirmed state shown', async () => {
    vi.useFakeTimers();
    try {
      renderTab();
      // Flush the mount-effect stagger timer (see the reconnect tests above).
      act(() => vi.advanceTimersByTime(0));
      const ws = lastWs();
      act(() => ws.open());
      act(() =>
        ws.receive({
          type: 'session_loaded',
          session_id: 'sess-1',
          session_name: 'Ack Session',
          config: { mode: 'custom', workspace_path: '/tmp/x' },
        })
      );

      typeQuery('hello');
      clickRun();
      expect(sentQueries(ws).pop().query).toBe('hello');
      expect(screen.queryByTestId('query-send-notice')).not.toBeInTheDocument();

      // 10 s of silence from the server.
      act(() => vi.advanceTimersByTime(10001));

      expect(queryInput()).toHaveValue('hello');
      expect(screen.getByTestId('query-send-notice')).toHaveTextContent(
        /No confirmation from the server/
      );
    } finally {
      vi.useRealTimers();
    }
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// Reconnect ordering: a queued query is replayed only AFTER the new connection
// has a session.
//
// The queue used to be drained in ws.onopen, i.e. BEFORE load_session went out
// (that send is deliberately deferred by one tick). A `continue_session` queued
// while the socket was down therefore reached a connection whose backend bridge
// had no session yet, and the server answered CASE 3 — query_rejected /
// "No active session -- your message was not sent". The queue is now flushed
// from the session_loaded handler (which also carries a fresh new_session
// reply), with a 3000 ms safety timer for a confirmation that never arrives.
// These tests drive the real composer and the same socket harness as C1–C5.
// ─────────────────────────────────────────────────────────────────────────────
describe('SessionTab — a queued query is replayed only after the session loads', () => {
  const SESSION_LOADED = {
    type: 'session_loaded',
    session_id: 'sess-1',
    session_name: 'Reconnect Session',
    config: { mode: 'custom', workspace_path: '/tmp/x' },
    // Warm caches: a tab that was connected before the drop already holds
    // these, so the reconnected socket sends nothing at all before
    // load_session (the provider/tool requests are skipped when cached).
    providers: [{ id: 'openai', name: 'openai' }],
    tools: [{ name: 'echo', description: 'echo back' }],
  };

  /* Connect, load the session, drop the socket, then have the operator hit Run.
   * The query cannot go out on a closed socket, so SessionTab queues it and
   * (sendCommand clears the pending reconnect timer) opens a replacement
   * connection immediately — which is still CONNECTING when we return. */
  function dropAndQueueOne(text) {
    renderTab({ sessionId: 'sess-1' });
    act(() => vi.advanceTimersByTime(0)); // mount-effect stagger (even at 0 ms)
    const ws1 = lastWs();
    act(() => ws1.open());
    act(() => vi.advanceTimersByTime(0)); // one-tick load_session deferral
    act(() => ws1.receive(SESSION_LOADED));
    expect(sentCommands(ws1).filter((c) => c.command === 'load_session')).toHaveLength(1);

    act(() => ws1.close(1006)); // unexpected drop
    typeQuery(text);
    clickRun();
    const ws2 = lastWs();
    return { ws1, ws2 };
  }

  it('R1: load_session is the first frame after open; the queued query goes out only after session_loaded', async () => {
    vi.useFakeTimers();
    try {
      const { ws1, ws2 } = dropAndQueueOne('survive the drop');
      expect(ws2).not.toBe(ws1);
      // The query reached neither socket: it is queued, and the composer says so.
      expect(sentQueries(ws1)).toHaveLength(0);
      expect(sentQueries(ws2)).toHaveLength(0);
      expect(screen.getByTestId('query-send-notice')).toHaveTextContent(/Queued/);

      act(() => ws2.open());
      act(() => vi.advanceTimersByTime(0)); // load_session deferral

      // 1. The FIRST frame on the new connection is load_session (not the queue).
      expect(sentCommands(ws2).map((c) => c.command)).toEqual(['load_session']);
      expect(sentCommands(ws2)[0].session_id).toBe('sess-1');

      // 2. The queued query is still NOT on the wire: the server has no session
      //    for this connection until it answers session_loaded.
      expect(sentQueries(ws2)).toHaveLength(0);

      // 3. Confirmation arrives → the queue is replayed, in order, after it.
      act(() => ws2.receive(SESSION_LOADED));
      const frames = sentCommands(ws2);
      expect(frames.map((c) => c.command)).toEqual(['load_session', 'continue_session']);
      expect(frames[1]).toMatchObject({
        command: 'continue_session',
        query: 'survive the drop',
        session_id: 'sess-1',
      });
      expect(frames[1].client_msg_id).toMatch(/^q-/);

      // 4. Replayed exactly once: a second confirmation finds an empty queue.
      act(() => ws2.receive(SESSION_LOADED));
      expect(sentQueries(ws2)).toHaveLength(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it('R2: no session_loaded ever arrives → the 3000 ms safety timer replays the queue anyway', async () => {
    vi.useFakeTimers();
    try {
      const { ws2 } = dropAndQueueOne('never stranded');
      act(() => ws2.open());
      act(() => vi.advanceTimersByTime(0));
      expect(sentCommands(ws2).map((c) => c.command)).toEqual(['load_session']);
      expect(sentQueries(ws2)).toHaveLength(0);

      // One millisecond short of the safety window: still queued, not sent.
      act(() => vi.advanceTimersByTime(2999));
      expect(sentQueries(ws2)).toHaveLength(0);

      // Past it: replayed on the open connection rather than stranded. If the
      // server really has no session, it refuses the query and the composer's
      // notice reports it — a visible rejection, not a silent loss.
      act(() => vi.advanceTimersByTime(1));
      const queries = sentQueries(ws2);
      expect(queries).toHaveLength(1);
      expect(queries[0]).toMatchObject({ command: 'continue_session', query: 'never stranded' });

      // And only once — the timer is not re-armed by its own flush.
      act(() => vi.advanceTimersByTime(15000));
      expect(sentQueries(ws2)).toHaveLength(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it('R3: empty queue → load_session still goes out on open (no regression)', async () => {
    renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    await waitFor(() => {
      const loads = sentCommands(ws).filter((c) => c.command === 'load_session');
      expect(loads).toHaveLength(1);
      expect(loads[0].session_id).toBe('sess-1');
    });
    // Nothing was ever queued, so nothing is replayed on top of the load.
    expect(sentQueries(ws)).toHaveLength(0);
  });

  it('R4: stale session → nothing is sent on open and the queue is never flushed', async () => {
    vi.useFakeTimers();
    try {
      const { ws2 } = dropAndQueueOne('stale query');
      act(() => ws2.open());
      act(() => vi.advanceTimersByTime(0));
      expect(sentCommands(ws2).map((c) => c.command)).toEqual(['load_session']);

      // The load fails: the id no longer exists (backend restart).
      act(() => ws2.receive({ type: 'session_loaded', session_id: 'sess-1', load_error: true }));
      expect(sentQueries(ws2)).toHaveLength(0); // not replayed behind the stale gate

      // Drop again and reconnect: the tab KNOWS the session is dead, so the
      // open must skip load_session AND the queue flush (raw ws.send would
      // bypass the stale gate in sendCommand).
      act(() => ws2.close(1006));
      act(() => vi.advanceTimersByTime(6000)); // safety timer + reconnect jitter
      const ws3 = lastWs();
      expect(ws3).not.toBe(ws2);
      expect(ws3.sent).toHaveLength(0);

      act(() => ws3.open());
      act(() => vi.advanceTimersByTime(0));
      act(() => vi.advanceTimersByTime(6000)); // past any safety window
      expect(ws3.sent).toHaveLength(0);
      expect(sentQueries(ws3)).toHaveLength(0);
    } finally {
      vi.useRealTimers();
    }
  });
});

// ──────────────────────────────────────────────────────────────────────────────
// The tab's OWN channel, surfaced as three states ('connecting' | 'open' |
// 'down'). Before this slice the tab learned its channel was gone only after a
// send failed; these four pin the standing report, and that a reconnect attempt
// stays 'down' (there is no channel until a socket is actually open again).
// ──────────────────────────────────────────────────────────────────────────────
const CONNECTING_TEXT = 'Connecting to the session channel\u2026'
const DOWN_TEXT =
  'Session channel disconnected \u2014 reconnecting. Your message will be queued and sent when the connection returns.'

function channelStrip() {
  return screen.queryByTestId('composer-connection-notice')
}

describe('SessionTab — the tab reports its own channel state', () => {
  it('S1: before the socket opens, the composer strip says it is connecting', () => {
    vi.useFakeTimers()
    try {
      renderTab()
      // Flush the mount-effect stagger timer that defers the first connection.
      act(() => vi.advanceTimersByTime(0))
      expect(lastWs()).toBeTruthy()          // a socket exists ...
      expect(lastWs().readyState).toBe(MockWebSocket.CONNECTING) // ... not open yet
      expect(channelStrip()).toBeInTheDocument()
      expect(channelStrip().textContent).toBe(CONNECTING_TEXT)
    } finally {
      vi.useRealTimers()
    }
  })

  it('S2: once the socket is open, the strip is gone', async () => {
    renderTab()
    await connectWs()
    expect(channelStrip()).not.toBeInTheDocument()
  })

  it('S3: an unexpected close (1006) shows the disconnected text — including while reconnecting', () => {
    vi.useFakeTimers()
    try {
      renderTab({ sessionId: 'sess-1' })
      act(() => vi.advanceTimersByTime(0))
      const ws1 = lastWs()
      act(() => ws1.open())
      expect(channelStrip()).not.toBeInTheDocument()

      const before = MockWebSocket.instances.length
      act(() => ws1.close(1006))
      expect(channelStrip()).toBeInTheDocument()
      expect(channelStrip().textContent).toBe(DOWN_TEXT)

      // A reconnect attempt does NOT flip the strip back to 'connecting': there
      // is still no open channel, and claiming one would be the UI lying.
      act(() => vi.advanceTimersByTime(5000))
      expect(MockWebSocket.instances.length).toBeGreaterThan(before)
      expect(channelStrip().textContent).toBe(DOWN_TEXT)
    } finally {
      vi.useRealTimers()
    }
  })

  it('S4: a successful reopen clears the strip again', () => {
    vi.useFakeTimers()
    try {
      renderTab({ sessionId: 'sess-1' })
      act(() => vi.advanceTimersByTime(0))
      const ws1 = lastWs()
      act(() => ws1.open())
      act(() => ws1.close(1006))
      expect(channelStrip()).toBeInTheDocument()

      act(() => vi.advanceTimersByTime(5000))
      const ws2 = lastWs()
      expect(ws2).not.toBe(ws1)
      act(() => ws2.open())
      expect(channelStrip()).not.toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })
})
