// @vitest-environment jsdom
/*
 * QueryBar.resume_limbo.test.jsx
 *
 * The resume path has no answer channel of its own (resume_session is
 * fire-and-forget, like pause_session): pauseIntent 'resuming' is cleared only
 * by a state frame, by Stop, or — new — by QueryBar's own bound. A server that
 * says nothing used to leave the bar claiming to resume indefinitely with the
 * Resume control withdrawn, so the wait is bounded the same way the send ack is
 * (RESUME_TIMEOUT_MS = 10000) and the silence is reported.
 *
 * Same harness as QueryBar.ui_truth.test.jsx: the REAL SessionTab is rendered
 * and every frame travels the real WS handler, so the composer is driven the
 * way the operator drives it.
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
  cleanup,
  act,
  waitFor,
  fireEvent,
} from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import SessionTab from '../SessionTab';
import useStore from '../../store/useStore';

// ────────────────────────────────────────────────────────────────────────────
// Mock WebSocket (identical idiom to QueryBar.ui_truth.test.jsx)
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
    this.closed = false;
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

class MockResizeObserver {
  constructor(callback) {
    this.callback = callback;
  }
  observe() {}
  unobserve() {}
  disconnect() {}
}

function lastWs() {
  return MockWebSocket.instances[MockWebSocket.instances.length - 1];
}

async function connectWs() {
  await waitFor(() => {
    expect(MockWebSocket.instances.length).toBeGreaterThan(0);
  });
  const ws = lastWs();
  await act(async () => ws.open());
  return ws;
}

/* Fake-clock twin of connectWs (same flush sequence as
 * SessionTab.test.jsx's dropAndQueueOne): the mount effect always defers the
 * first connection via setTimeout(staggerMs) — even with staggerMs=0 — and
 * onopen defers load_session by one tick, so both are flushed on the fake
 * clock. */
function connectWsOnFakeClock() {
  act(() => vi.advanceTimersByTime(0)); // mount-effect stagger (even at 0 ms)
  const ws = lastWs();
  act(() => ws.open());
  act(() => vi.advanceTimersByTime(0)); // one-tick load_session deferral
  return ws;
}

function renderTab(props = {}) {
  const mergedProps = {
    sessionId: null,
    tabId: 'tab-1',
    hubReady: true,
    staggerMs: 0,
    loadOnConnect: true,
    isActive: true,
    onClose: vi.fn(),
    onNewSession: vi.fn(),
    onOpenNewTab: vi.fn(),
    onSessionSaved: vi.fn(),
    onRegister: vi.fn(),
    onSessionRenamed: vi.fn(),
    onWorkerEvent: vi.fn(),
    onLoggingConfigChanged: vi.fn(),
    onSessionAdopted: vi.fn(),
    ...props,
  };
  render(<SessionTab {...mergedProps} />);
}

/* The button area only — never the transcript, which can legitimately contain
 * the words "Pausing…" as a system bubble. */
function queryButtons() {
  const el = document.querySelector('.query-buttons');
  expect(el).not.toBeNull();
  return el;
}

/* What actually left the client: SessionTab's sendCommand writes
 * JSON.stringify({ command, ...payload }) to the socket. */
function sentCommands(ws) {
  return ws.sent.map((data) => JSON.parse(data));
}

function queryInput() {
  return screen.getByPlaceholderText(/Enter your query/);
}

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

describe('QueryBar resume limbo', () => {
  it('resume silence clears the pending resume and says so, keeping the draft', () => {
    vi.useFakeTimers();
    try {
      renderTab({ sessionId: 'sess-1' });
      const ws = connectWsOnFakeClock();
      act(() => ws.receive({ type: 'state_changed', state: 'PAUSED', is_running: false }));

      // A draft the operator is holding while the turn is paused.
      fireEvent.change(queryInput(), { target: { value: 'keep this draft' } });

      fireEvent.click(screen.getByRole('button', { name: /resume/i }));
      expect(useStore.getState().pauseIntent['sess-1']).toBe('resuming');
      expect(screen.queryByTestId('query-resume-notice')).not.toBeNull();

      // Ten seconds of silence: the server never answers the resume with a
      // state frame, so the bound fires.
      act(() => vi.advanceTimersByTime(10001));

      // The limbo intent is dropped...
      expect(useStore.getState().pauseIntent['sess-1'] ?? null).toBeNull();
      // ...its "resuming turn …" notice goes with it...
      expect(screen.queryByTestId('query-resume-notice')).toBeNull();
      // ...the silence is reported in words...
      expect(screen.getByTestId('query-send-notice')).toHaveTextContent(
        /No confirmation from the server that the resume took effect/
      );
      // ...the control comes back...
      expect(screen.getByRole('button', { name: /resume/i })).not.toBeDisabled();
      expect(queryButtons().textContent).toContain('Resume');
      // ...and the timeout is a report, not a reason to lose the text.
      expect(queryInput()).toHaveValue('keep this draft');
    } finally {
      vi.useRealTimers();
    }
  });

  it('a state frame that settles the resume cancels the silence timer', () => {
    vi.useFakeTimers();
    try {
      renderTab({ sessionId: 'sess-1' });
      const ws = connectWsOnFakeClock();
      act(() => ws.receive({ type: 'state_changed', state: 'PAUSED', is_running: false }));

      fireEvent.click(screen.getByRole('button', { name: /resume/i }));
      expect(useStore.getState().pauseIntent['sess-1']).toBe('resuming');

      // Part-way through the window the resume is still unanswered: the timer
      // is armed and the bar is still saying so.
      act(() => vi.advanceTimersByTime(2000));
      expect(screen.queryByTestId('query-resume-notice')).not.toBeNull();

      // The server answers (the resume did not take — it re-announces PAUSED),
      // which settles the intent and disarms the timer with the effect.
      act(() => ws.receive({ type: 'state_changed', state: 'PAUSED', is_running: false }));
      expect(useStore.getState().pauseIntent['sess-1'] ?? null).toBeNull();
      expect(screen.queryByTestId('query-resume-notice')).toBeNull();

      // Past the window: nothing fires for a resume that was already settled.
      act(() => vi.advanceTimersByTime(10001));
      expect(screen.queryByTestId('query-send-notice')).toBeNull();
      expect(useStore.getState().pauseIntent['sess-1'] ?? null).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('Stop cancels a pending resume', async () => {
    renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    act(() => ws.receive({ type: 'state_changed', state: 'PAUSED', is_running: false }));

    fireEvent.click(screen.getByRole('button', { name: /resume/i }));
    expect(useStore.getState().pauseIntent['sess-1']).toBe('resuming');
    expect(screen.queryByTestId('query-resume-notice')).not.toBeNull();

    // Stop is the operator's escape from a resume that never settles.
    fireEvent.click(screen.getByRole('button', { name: /stop/i }));

    expect(useStore.getState().pauseIntent['sess-1'] ?? null).toBeNull();
    expect(screen.queryByTestId('query-resume-notice')).toBeNull();
    expect(sentCommands(ws).filter((c) => c.command === 'stop_session')).toHaveLength(1);
  });

  it('a paused Run with an empty draft resumes instead of sending an empty query', async () => {
    renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    act(() => ws.receive({ type: 'state_changed', state: 'PAUSED', is_running: false }));

    // Empty draft, no attached image: there is nothing to continue WITH.
    expect(queryInput()).toHaveValue('');
    fireEvent.click(screen.getByRole('button', { name: /Run/ }));

    expect(useStore.getState().pauseIntent['sess-1']).toBe('resuming');
    const cmds = sentCommands(ws);
    expect(cmds.some((c) => c.command === 'resume_session')).toBe(true);
    // The backend refuses an empty query, so no blank continue_session may go
    // out on this path.
    expect(cmds.filter((c) => c.command === 'continue_session')).toHaveLength(0);
  });

  it('a paused Run with a draft still sends continue_session with that draft', async () => {
    renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    act(() => ws.receive({ type: 'state_changed', state: 'PAUSED', is_running: false }));

    fireEvent.change(queryInput(), { target: { value: 'pick up where you left off' } });
    fireEvent.click(screen.getByRole('button', { name: /Run/ }));

    const continues = sentCommands(ws).filter((c) => c.command === 'continue_session');
    expect(continues).toHaveLength(1);
    expect(continues[0].query).toBe('pick up where you left off');
    // A draft means there IS something to continue with: no resume is needed.
    expect(sentCommands(ws).some((c) => c.command === 'resume_session')).toBe(false);
  });
});
