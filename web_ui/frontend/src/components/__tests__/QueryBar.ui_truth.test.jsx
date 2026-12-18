// @vitest-environment jsdom
/*
 * QueryBar.ui_truth.test.jsx
 *
 * UI truth (D9): the query bar must never offer a control that contradicts what
 * the backend actually told us.
 *
 *   * `is_running` (store tabIsRunning) means the controller is busy even when
 *     the state string says otherwise (blocked inside a worker dispatch), so
 *     Run must not be offered then.
 *   * A sent pause_session is fire-and-forget: until the server answers
 *     (status_message `pause` / a settled state) the bar says "Pausing…" and
 *     offers neither Run nor Resume.
 *   * `metadata.system_notice` messages are urgent, not grey chatter.
 *
 * The session-level cases render the REAL SessionTab (same harness as
 * SessionTab.stop_resume.test.jsx) so the frames travel the real WS handler.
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
} from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import SessionTab from '../SessionTab';
import MessageBubble from '../chat/MessageBubble';
import useStore from '../../store/useStore';

// ─────────────────────────────────────────────────────────────────────────────
// Mock WebSocket (identical idiom to SessionTab.stop_resume.test.jsx)
// ─────────────────────────────────────────────────────────────────────────────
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

describe('QueryBar UI truth (D9)', () => {
  it('PAUSED with no pending pause and no busy controller still offers Resume', async () => {
    renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    act(() => ws.receive({ type: 'state_changed', state: 'PAUSED', is_running: false }));

    expect(useStore.getState().pauseIntent['sess-1'] ?? null).toBeNull();
    expect(useStore.getState().tabIsRunning['sess-1'] ?? false).toBe(false);

    const resumeBtn = screen.queryByRole('button', { name: /resume/i });
    expect(resumeBtn).not.toBeNull();
    expect(resumeBtn).not.toBeDisabled();
  });

  it('a pending pause shows "Pausing…" and withdraws Resume', async () => {
    renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    act(() => ws.receive({ type: 'state_changed', state: 'PAUSED', is_running: false }));
    act(() => useStore.getState().setPauseIntent('sess-1', 'pending'));

    expect(screen.queryByRole('button', { name: /resume/i })).toBeNull();

    const pausingBtn = screen.getByRole('button', { name: /pausing/i });
    expect(pausingBtn).toBeDisabled();
    // No second, contradictory control next to it.
    expect(queryButtons().textContent).not.toContain('▶ Run');
  });

  it('IDLE offers no Resume control at all', async () => {
    renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    act(() => ws.receive({ type: 'state_changed', state: 'IDLE', is_running: false }));

    expect(useStore.getState().pauseIntent['sess-1'] ?? null).toBeNull();
    // Nothing to resume: an Idle session must not offer a control that would
    // do nothing.
    expect(queryButtons().textContent).not.toContain('Resume');
    expect(document.querySelector('[data-testid="query-resume-notice"]')).toBeNull();
  });

  it('a sent resume says so, names the turn and withdraws the Resume button', async () => {
    renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    act(() => ws.receive({ type: 'state_changed', state: 'PAUSED', is_running: false }));

    const resumeBtn = screen.getByRole('button', { name: /resume/i });
    act(() => { resumeBtn.click(); });

    expect(useStore.getState().pauseIntent['sess-1']).toBe('resuming');
    // The wire frame is unchanged: still one resume_session command.
    expect(ws.sent.some((raw) => String(raw).includes('resume_session'))).toBe(true);
    // No second click while the resume is unanswered, and the bar says what
    // it is doing with the held draft.
    expect(queryButtons().textContent).not.toContain('Resume');
    const notice = document.querySelector('[data-testid="query-resume-notice"]');
    expect(notice).not.toBeNull();
    expect(notice.textContent).toContain('resuming turn 1 · draft held');
  });

  it('a PAUSED frame after the resume settles the intent and re-offers Resume', async () => {
    renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    act(() => ws.receive({ type: 'state_changed', state: 'PAUSED', is_running: false }));
    act(() => useStore.getState().setPauseIntent('sess-1', 'resuming'));

    expect(document.querySelector('[data-testid="query-resume-notice"]')).not.toBeNull();
    expect(queryButtons().textContent).not.toContain('Resume');

    // The resume did not take: the backend re-announces PAUSED, so the bar
    // must stop claiming to resume and hand the control back.
    act(() => ws.receive({ type: 'state_changed', state: 'PAUSED', is_running: false }));

    expect(useStore.getState().pauseIntent['sess-1'] ?? null).toBeNull();
    expect(document.querySelector('[data-testid="query-resume-notice"]')).toBeNull();
    expect(screen.getByRole('button', { name: /resume/i })).not.toBeDisabled();
  });

  it('a RUNNING frame settles the resume intent and offers Pause instead', async () => {
    renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    act(() => ws.receive({ type: 'state_changed', state: 'PAUSED', is_running: false }));
    act(() => useStore.getState().setPauseIntent('sess-1', 'resuming'));

    act(() => ws.receive({ type: 'state_changed', state: 'RUNNING', is_running: true }));

    expect(useStore.getState().pauseIntent['sess-1'] ?? null).toBeNull();
    expect(document.querySelector('[data-testid="query-resume-notice"]')).toBeNull();
    expect(screen.queryByRole('button', { name: /resume/i })).toBeNull();
    expect(queryButtons().textContent).toContain('Pause');
  });

  /* FIXME(dead-hub-relay): this block and the one below it write the store
     directly (`setTabIsRunning`) because the hub is not mounted here -- and in
     production that write has exactly one caller, the hub relay at
     App.jsx:560-586, which is unreachable: no backend `state_changed` frame
     carries a `session_id` (EventForwarder.broadcast takes it as an unused
     `_session_id`; see docs/ticket-dead-hub-relay-state-changed.md). The frame
     these tests feed is the REALISTIC anonymous shape, not the impossible one,
     so they are left enabled: they pin QueryBar's own contract for the case
     where the slice is written, which resolution (b) of that ticket would
     revive. Nothing in production writes it today. */
  it('a busy controller (is_running true) withdraws Run', async () => {
    renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    act(() => ws.receive({ type: 'state_changed', state: 'IDLE', is_running: false }));
    // The hub (App.jsx) is the site that mirrors `is_running` into the store;
    // this test mounts the tab alone, so it performs that write directly.
    act(() => useStore.getState().setTabIsRunning('sess-1', true));

    expect(useStore.getState().tabIsRunning['sess-1']).toBe(true);
    expect(queryButtons().textContent).not.toContain('▶ Run');
  });

  it('IDLE + busy controller still offers an interrupt (Pause, not Run) and keeps Stop live', async () => {
    renderTab({ sessionId: 'sess-1' });
    const ws = await connectWs();
    act(() => ws.receive({ type: 'state_changed', state: 'IDLE', is_running: false }));
    // Same store-action setup as the Run case above: the hub is not mounted.
    act(() => useStore.getState().setTabIsRunning('sess-1', true));

    expect(useStore.getState().tabIsRunning['sess-1']).toBe(true);
    // The bar must never be entirely dead: Pause is the truthful control.
    expect(screen.queryByRole('button', { name: /pause/i })).not.toBeNull();
    expect(queryButtons().textContent).not.toContain('▶ Run');
    expect(screen.getByRole('button', { name: /stop/i })).not.toBeDisabled();
  });

  it('a metadata.system_notice message renders as an urgent system notice', () => {
    const { container } = render(
      <MessageBubble
        index={0}
        sessionId="sess-1"
        msg={{
          role: 'system',
          content: 'Worker refused the pause request.',
          metadata: { system_notice: true },
        }}
      />
    );
    const bubble = container.querySelector('.message-system-notice');
    expect(bubble).not.toBeNull();
    expect(bubble.classList.contains('message-system-as-user')).toBe(false);
    expect(bubble.textContent).toContain('System notice');
  });
});
