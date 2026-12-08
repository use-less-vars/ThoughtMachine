// @vitest-environment jsdom
/**
 * workerPauseNoticeTransport.test.jsx — D14: the TRANSPORT seam.
 *
 * adaptWorkerEvent.test.js pins the ADAPTER, but it hands the adapter a
 * hand-built `evt.response` that already looks the way the adapter wants. The
 * copy that turns the backend's `data` payload into `evt.response` lives in
 * WorkerOutputPanel's generic lifecycle branch:
 *
 *   web_ui/backend/bridge.py:1826-1834  {'type': 'worker:' + type, ..., 'data': data}
 *     -> SessionTab.jsx:1219 / 1243-1245  onWorkerEvent(sessionId, msg)
 *     -> App.jsx:816-821                  setWorkerEvents (raw frame, unchanged)
 *     -> WorkerPanelArea.jsx:65 / 147     incomingEvents={eventsByKey[key]}
 *     -> WorkerOutputPanel.jsx:521-527    default branch:
 *          response = { ...(e.data || {}), worker_name }      <-- THE COPY
 *     -> WorkerOutputPanel.jsx:843        adaptWorkerEvent(evt)
 *     -> adaptWorkerEvent.js:166-170      pauseNoticeContent(evt.response.notice)
 *
 * Remove that copy and the grey "⏸ Worker paused" pill silently returns while
 * every adapter test stays green. These tests therefore start from the exact
 * frame bridge._forward_worker_event emits and render the REAL panel.
 */
import React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, cleanup, waitFor, act } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import WorkerOutputPanel from '../WorkerOutputPanel'
import useStore from '../../store/useStore'

const WORKER_PAUSED_TEXT = '⏸ Worker paused'

// The body the worker publishes (agent/core/message.py::PAUSE_NOTICE_TEXT).
// Byte-for-byte fidelity of the constant is pinned separately by
// tests/test_worker_pause_notice_single_source.py; here the body only has to
// be something the panel could not have invented.
const NOTICE_BODY =
  'You were paused by the user. Do not start new work and do not call tools — ' +
  'tool calls are refused. Every tool result you already received — including one ' +
  'that arrived after this pause — is evidence of work that actually happened: ' +
  'report that work as done, by name and by output, and never describe completed ' +
  'work as work that was not done. Summarize what you have done (with that ' +
  'evidence) and what remains, then reply with Respond. The session stays paused ' +
  'until it is resumed.'

class MockResizeObserver {
  constructor(callback) {
    this.callback = callback
  }
  observe() {}
  unobserve() {}
  disconnect() {}
}

/**
 * The envelope bridge._forward_worker_event builds (bridge.py:1826-1834): type,
 * worker_name, instance_id, instance_label, session_id, timestamp, data. The
 * `data` object is `event.data` verbatim, i.e. the worker_paused payload
 * (worker_thread.py:5540-5548 / 6167-6172 / 6466-6471).
 */
function backendFrame({ notice } = {}) {
  const data = {
    status: 'paused',
    worker_name: 'w1',
    session_id: 'sess-A',
    current_context_tokens: 1234,
    max_context_tokens: 80000,
  }
  if (notice !== undefined) data.notice = notice
  return {
    type: 'worker:worker_paused',
    worker_name: 'w1',
    instance_id: 7,
    instance_label: 'Worker 1',
    session_id: 'sess-A',
    timestamp: '2026-08-15T00:00:00.000Z',
    data,
  }
}

function mountPanel() {
  const props = {
    workspaceId: 'ws-test-1',
    workerName: 'w1',
    instanceId: 7,
    instanceLabel: 'Worker 1',
    sessionId: 'sess-A',
    onClose: vi.fn(),
  }
  const utils = render(<WorkerOutputPanel {...props} incomingEvents={[]} />)
  return {
    ...utils,
    // Deliver frames exactly as SessionTab/App do: the raw WS object, untouched.
    push: async (frames) => {
      await act(async () => {
        utils.rerender(<WorkerOutputPanel {...props} incomingEvents={frames} />)
      })
    },
  }
}

const panelText = () => document.body.textContent || ''

beforeEach(() => {
  localStorage.clear()
  useStore.getState().reset()
  vi.stubGlobal('ResizeObserver', MockResizeObserver)
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('worker_paused transport: backend frame -> rendered notice (D14)', () => {
  it('renders the notice body carried in the backend data payload', async () => {
    const { push } = mountPanel()
    await push([backendFrame({ notice: NOTICE_BODY })])

    await waitFor(() => {
      expect(panelText()).toContain('You were paused by the user.')
    })
    // ... and the whole instruction survives, not just its first sentence.
    expect(panelText()).toContain('report that work as done, by name and by output')
    expect(panelText()).toContain('until it is resumed.')
  })

  it('the data->response copy is load-bearing: a notice outside data never shows', async () => {
    // Same frame, same body, but placed where bridge never puts it. If the
    // panel started rendering the body from anywhere else (or if the copy at
    // WorkerOutputPanel.jsx:525 stopped being what feeds the adapter), this
    // test would start passing a body the real transport cannot deliver.
    const frame = backendFrame()
    frame.notice = NOTICE_BODY
    const { push } = mountPanel()
    await push([frame])

    await waitFor(() => {
      expect(panelText()).toContain(WORKER_PAUSED_TEXT)
    })
    expect(panelText()).not.toContain('You were paused by the user.')
  })

  it('keeps the pill for a pause frame from a worker that carried no notice', async () => {
    const { push } = mountPanel()
    await push([backendFrame()])

    await waitFor(() => {
      expect(panelText()).toContain(WORKER_PAUSED_TEXT)
    })
    expect(panelText()).not.toContain('You were paused by the user.')
  })
})
