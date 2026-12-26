// @vitest-environment jsdom
/**
 * WorkerOutputPanel.toolCallFold.test.jsx
 *
 * The worker panel must FOLD the phases of one tool call (start → call →
 * result) into ONE row.  The mechanism, measured:
 *
 *   - mergeToolMessages pairs on the TOP-LEVEL `msg.tool_call_id`
 *     (adaptWorkerEvent.js:107-110) and keeps the first-insert row's identity,
 *     position, content AND `_ts` (adaptWorkerEvent.js:130-141);
 *   - the panel stores its own { event, timestamp, request, response } objects
 *     whose id sits at `request.tool_call_id`, so it adapts each envelope
 *     BEFORE folding it, and attaches the envelope timestamp as `_ts`
 *     (WorkerOutputPanel.jsx:607-615) — without that adapt-first step the fold
 *     never fired and every phase rendered its own row
 *     (WorkerOutputPanel.jsx:926-933);
 *   - the render path therefore receives ALREADY-adapted rows and displays
 *     `evt._ts ?? evt.timestamp` (WorkerOutputPanel.jsx:930).
 *
 * A legacy stream with no backend tool_call_id has nothing to pair on and must
 * keep rendering one row per event — unchanged behaviour.
 */
import React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, cleanup, act, waitFor } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import WorkerOutputPanel from '../WorkerOutputPanel'
import useStore from '../../store/useStore'

class MockResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}

const SESSION = 'sess-A'

function panelProps(overrides = {}) {
  return {
    workspaceId: 'ws-test-1',
    workerName: 'w1',
    sessionId: SESSION,
    onClose: vi.fn(),
    incomingEvents: [],
    ...overrides,
  }
}

/* Raw WS shapes the bridge forwards.  `tool_call_id` is omitted entirely when
 * the provider gave none (legacy streams). */
function toolCallStartEvent(toolCallId, ts) {
  return {
    type: 'worker:tool_call_start',
    worker_name: 'w1',
    timestamp: ts,
    data: {
      tool_name: 'read_file',
      arguments: '{"path":"/tmp/a.txt"}',
      ...(toolCallId ? { tool_call_id: toolCallId } : {}),
    },
  }
}

function toolCallEvent(toolCallId, ts) {
  return {
    type: 'worker:tool_call',
    worker_name: 'w1',
    timestamp: ts,
    data: {
      tool_name: 'read_file',
      arguments: '{"path":"/tmp/a.txt"}',
      tool_call_id: toolCallId,
    },
  }
}

function toolResultEvent(toolCallId, result, ts) {
  return {
    type: 'worker:tool_result',
    worker_name: 'w1',
    timestamp: ts,
    data: {
      tool_name: 'read_file',
      success: true,
      result,
      ...(toolCallId ? { tool_call_id: toolCallId } : {}),
    },
  }
}

function rows(container) {
  return container.querySelectorAll('.worker-event-row')
}

async function renderWith(events) {
  const view = render(<WorkerOutputPanel {...panelProps()} />)
  await act(async () => {
    view.rerender(<WorkerOutputPanel {...panelProps({ incomingEvents: events })} />)
  })
  return view
}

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

describe('WorkerOutputPanel — tool call/result fold', () => {
  it('folds start + call + result into ONE row that keeps the CALL-START time', async () => {
    const START_TS = '2020-01-01T00:00:00.000Z'
    const { container } = await renderWith([
      toolCallStartEvent('tc-1', START_TS),
      toolCallEvent('tc-1', '2020-01-01T00:00:01.000Z'),
      toolResultEvent('tc-1', 'file contents', new Date().toISOString()),
    ])

    await waitFor(() => expect(rows(container)).toHaveLength(1))
    const row = rows(container)[0]

    // All three phases are in the ONE row: the call JSON (name + args, kept
    // from the first insert) and the outcome.
    expect(row.textContent).toContain('read_file')
    expect(row.textContent).toContain('/tmp/a.txt')
    expect(row.textContent).toContain('file contents')

    // merged._ts = base._ts (adaptWorkerEvent.js:141): the timestamp is the
    // CALL-START one, not the tool_result timestamp that arrived last, which
    // here is "now" and would render as 'just now'.  relativeTime
    // (WorkerOutputPanel.jsx:134-147) renders a 2020 timestamp as "<N>h <M>m ago".
    const stamp = row.querySelector('.worker-event-timestamp').textContent
    expect(stamp).not.toBe('just now')
    expect(stamp).toMatch(/\d+h \d+m ago/)
  })

  it('keeps a legacy id-less pair as two rows (nothing to pair on)', async () => {
    const { container } = await renderWith([
      toolCallStartEvent(null, '2026-08-15T00:00:00.000Z'),
      toolResultEvent(null, 'file contents', '2026-08-15T00:00:01.000Z'),
    ])

    await waitFor(() => expect(rows(container)).toHaveLength(2))
    expect(rows(container)[0].textContent).toContain('read_file')
    expect(rows(container)[0].textContent).toContain('/tmp/a.txt')
    expect(rows(container)[1].textContent).toContain('file contents')
    expect(rows(container)[1].textContent).not.toContain('read_file')
  })

  it('keeps a row each when the ids do not match (result pairs with nothing)', async () => {
    const { container } = await renderWith([
      toolCallStartEvent('tc-1', '2026-08-15T00:00:00.000Z'),
      toolResultEvent('tc-9', 'file contents', '2026-08-15T00:00:01.000Z'),
    ])

    await waitFor(() => expect(rows(container)).toHaveLength(2))
    expect(rows(container)[0].textContent).toContain('read_file')
    expect(rows(container)[0].textContent).not.toContain('file contents')
    expect(rows(container)[1].textContent).toContain('file contents')
  })
})
