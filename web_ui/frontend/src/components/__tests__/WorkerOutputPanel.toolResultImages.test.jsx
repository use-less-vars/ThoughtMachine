// @vitest-environment jsdom
/**
 * WorkerOutputPanel.toolResultImages.test.jsx
 *
 * The worker panel must SHOW the images a worker's own tool hands back (e.g.
 * view_image).  Producer (measured): tools/workspace/worker_thread.py:680-699
 * copies `event['images']` into the published `tool_result` payload — a JSON
 * array of BARE minted image-id strings on the key `images`, ABSENT when the
 * tool returned none — and web_ui/backend/bridge.py:1637-1648 forwards that
 * payload verbatim as the WS event's `data`.
 *
 * Three hops used to drop it, and this file pins each one:
 *   1. normaliseToolEvent() (WorkerOutputPanel) rebuilt `response` as
 *      `{ result }` only — the `images` key is carried through now;
 *   2. adaptWorkerEvent('tool_result') never copied images onto the msg row
 *      MessageBubble renders;
 *   3. MessageBubble's paired `tool_call` bubble (the role adaptWorkerEvent
 *      gives a result that carries a tool_call_id — adaptWorkerEvent.js:346)
 *      rendered no images at all.
 *
 * Bytes are NOT in the event: the panel renders the durable route
 * GET /api/session/{session_id}/image/{image_id} (cookie auth is
 * SameSite=Strict, so a plain <img src> authenticates).
 */
import React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, cleanup, act, waitFor } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import WorkerOutputPanel, { normaliseToolEvent } from '../WorkerOutputPanel'
import adaptWorkerEvent from '../chat/adaptWorkerEvent'
import useStore from '../../store/useStore'

class MockResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}

const SESSION = 'sess-A'
const IMAGE_ID = 'img-42'
const DURABLE_SRC = `/api/session/${SESSION}/image/${IMAGE_ID}`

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

/* The raw WS shape the bridge forwards for a worker tool result. */
function toolResultEvent(data = {}, extra = {}) {
  return {
    type: 'worker:tool_result',
    worker_name: 'w1',
    timestamp: '2026-08-15T00:00:00.000Z',
    data: {
      tool_name: 'view_image',
      success: true,
      result: 'Image loaded',
      ...data,
    },
    ...extra,
  }
}

function toolCallStartEvent(toolCallId, ts) {
  return {
    type: 'worker:tool_call_start',
    worker_name: 'w1',
    timestamp: ts,
    data: {
      tool_name: 'view_image',
      arguments: '{"path":"/tmp/shot.png"}',
      tool_call_id: toolCallId,
    },
  }
}

function thumbs(container) {
  return container.querySelectorAll('[data-testid="message-image-thumb"]')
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

// ── Hop 1: normaliseToolEvent keeps the ids ────────────────────────────────
describe('normaliseToolEvent — worker tool_result images', () => {
  it('carries the bare id strings through into response.images', () => {
    const { response } = normaliseToolEvent('tool_result', {
      tool_name: 'view_image',
      success: true,
      result: 'Image loaded',
      tool_call_id: 'tc-1',
      images: [IMAGE_ID],
    })

    expect(response).toEqual({ result: 'Image loaded', images: [IMAGE_ID] })
  })

  it('copies the list (a later mutation of the event cannot rewrite the row)', () => {
    const ids = [IMAGE_ID]
    const { response } = normaliseToolEvent('tool_result', { images: ids })
    ids.push('img-late')

    expect(response.images).toEqual([IMAGE_ID])
  })

  it('adds NO images key when the producer sent none (absent = none)', () => {
    for (const data of [{}, { images: [] }, { images: null }, { images: 'not-a-list' }]) {
      const { response } = normaliseToolEvent('tool_result', {
        tool_name: 'read_file',
        success: true,
        result: 'ok',
        ...data,
      })
      expect('images' in response).toBe(false)
    }
  })
})

// ── Hop 2: adaptWorkerEvent puts the ids on the rendered row ───────────────
describe('adaptWorkerEvent — tool_result images', () => {
  it('puts the ids on msg.images', () => {
    const msg = adaptWorkerEvent({
      event: 'tool_result',
      timestamp: '2026-08-15T00:00:00.000Z',
      request: { tool: 'view_image', success: true },
      response: { result: 'Image loaded', images: [IMAGE_ID] },
    })

    expect(msg.images).toEqual([IMAGE_ID])
    expect(msg.result).toBe('Image loaded')
  })

  it('leaves msg without an images key when the event has none', () => {
    const msg = adaptWorkerEvent({
      event: 'tool_result',
      timestamp: '2026-08-15T00:00:00.000Z',
      request: { tool: 'read_file', success: true },
      response: { result: 'file contents' },
    })

    expect('images' in msg).toBe(false)
  })
})

// ── Hop 3: the panel actually renders the thumbnail ────────────────────────
describe('WorkerOutputPanel — worker tool result images', () => {
  it('renders a thumbnail from the durable route for an unpaired result', async () => {
    const { container, rerender } = render(<WorkerOutputPanel {...panelProps()} />)
    await act(async () => {
      rerender(
        <WorkerOutputPanel
          {...panelProps({
            incomingEvents: [toolResultEvent({ images: [IMAGE_ID] })],
          })}
        />,
      )
    })

    await waitFor(() => expect(thumbs(container)).toHaveLength(1))
    const thumb = thumbs(container)[0]
    expect(thumb).toHaveAttribute('src', DURABLE_SRC)
    expect(thumb).toHaveAttribute('alt', 'Attached image 1')
    // The textual outcome is still rendered next to the picture.
    expect(container.textContent).toContain('Image loaded')
  })

  it('renders the thumbnail on the paired result row, adding no bubble of its own', async () => {
    const { container, rerender } = render(<WorkerOutputPanel {...panelProps()} />)
    await act(async () => {
      rerender(
        <WorkerOutputPanel
          {...panelProps({
            incomingEvents: [
              toolCallStartEvent('tc-1', '2026-08-15T00:00:00.000Z'),
              toolResultEvent({
                tool_call_id: 'tc-1',
                images: [IMAGE_ID],
                result: 'Image loaded',
              }, { timestamp: '2026-08-15T00:00:01.000Z' }),
            ],
          })}
        />,
      )
    })

    await waitFor(() => expect(thumbs(container)).toHaveLength(1))
    expect(thumbs(container)[0]).toHaveAttribute('src', DURABLE_SRC)
    // The call and its result now FOLD into ONE row.  The mechanism, measured:
    // the panel adapts each stored envelope BEFORE folding it
    // (WorkerOutputPanel.jsx:607-615), so the message handed to
    // mergeToolMessages carries the TOP-LEVEL tool_call_id the pairing looks
    // for (mergeToolMessages pairs on `msg.tool_call_id`,
    // adaptWorkerEvent.js:107-110); adaptWorkerEvent gives a paired result the
    // role 'tool_call' and the call's own _id (adaptWorkerEvent.js:344-346, the
    // id from toolCallEventId), so the fold lands on the call bubble.
    //
    // What the images must NOT do is mint a bubble of their own: two events in,
    // ONE row out, and the single image block rides that folded row.
    const rows = container.querySelectorAll('.worker-event-row')
    expect(rows).toHaveLength(1)
    expect(container.querySelectorAll('.message-images')).toHaveLength(1)
    expect(rows[0].querySelectorAll('[data-testid="message-image-thumb"]')).toHaveLength(1)
  })

  it('renders NO image markup for a tool result without images', async () => {
    const { container, rerender } = render(<WorkerOutputPanel {...panelProps()} />)
    await act(async () => {
      rerender(
        <WorkerOutputPanel
          {...panelProps({
            incomingEvents: [toolResultEvent({ tool_name: 'read_file', result: 'file contents' })],
          })}
        />,
      )
    })

    await waitFor(() => expect(container.textContent).toContain('file contents'))
    expect(container.querySelector('.message-images')).toBeNull()
    expect(thumbs(container)).toHaveLength(0)
    expect(
      container.querySelectorAll('[data-testid="message-image-placeholder"]'),
    ).toHaveLength(0)
  })
})
