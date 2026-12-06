// @vitest-environment jsdom
/* QueryBarDraftSurvivesRemount.test.jsx
 *
 * The composer's typed-but-unsent prompt used to live in component state, so a
 * remount of the pane (keep-mounted deck eviction, route change) threw the text
 * away. It now lives in the Zustand store, keyed by session id, in a SIBLING
 * slice of `sessionDrafts` (that one holds ConfigPanel's config OBJECT; this one
 * holds a string).
 *
 * Pinned here:
 *   1. type -> unmount -> remount with the SAME sessionId: the text survives
 *      (the actual regression);
 *   2. an ACCEPTED send clears the box AND drops the stored key;
 *   3. a REJECTED send keeps the text (and the stored key);
 *   4. `removeSession` purges the draft along with the rest of the session.
 *
 * Known limitation, deliberately not covered: attached images are still
 * component state, so a remount keeps the TEXT only -- the image chips are not
 * resurrected. That is accepted for this slice.
 */
import React from 'react'
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, cleanup, fireEvent, screen, act } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import QueryBar from '../QueryBar'
import useStore from '../../store/useStore'

beforeEach(() => {
  useStore.getState().reset()
})

afterEach(cleanup)

const BASE = {
  status: 'IDLE',
  isRunning: false,
  config: {},
  mode: 'default',
  sessionId: 'sess-1',
  sessionReady: true,
}

/* Same shape the other QueryBar suites render; `sendCommand` is the mock the
 * component's own ack flow needs, and `rerenderWith` re-renders with the SAME
 * sendCommand mock (so the pending client_msg_id can be matched). */
function setup(overrides = {}) {
  const sendCommand = vi.fn(() => 'sent')
  const ui = render(<QueryBar {...BASE} sendCommand={sendCommand} {...overrides} />)
  const rerenderWith = (extra) => ui.rerender(
    <QueryBar {...BASE} sendCommand={sendCommand} {...overrides} {...extra} />
  )
  return { ...ui, sendCommand, rerenderWith }
}

const input = () => screen.getByPlaceholderText(/Enter your query/)
const drafts = () => useStore.getState().sessionQueryDrafts

describe('QueryBar — draft survives a pane remount', () => {
  it('keeps the typed text across unmount + remount of the SAME session', () => {
    const first = setup()
    fireEvent.change(input(), { target: { value: 'half-written question' } })
    expect(input().value).toBe('half-written question')
    expect(drafts()['sess-1']).toBe('half-written question')

    // A remount is a brand-new component instance: local state is gone.
    first.unmount()
    setup()

    expect(input().value).toBe('half-written question')
  })

  it('an accepted send empties the box and drops the stored key', () => {
    const { sendCommand, rerenderWith } = setup()
    fireEvent.change(input(), { target: { value: 'ship it' } })
    fireEvent.click(screen.getByRole('button', { name: /Run/ }))

    expect(sendCommand).toHaveBeenCalledTimes(1)
    // Nothing is cleared on send: the ack owns the draft.
    expect(drafts()['sess-1']).toBe('ship it')

    const clientMsgId = sendCommand.mock.calls[0][1].client_msg_id
    rerenderWith({ queryOutcome: { client_msg_id: clientMsgId, outcome: 'accepted' } })

    expect(input().value).toBe('')
    expect(drafts()).toEqual({})
  })

  it('a rejected send keeps the text (and the stored draft)', () => {
    const { sendCommand, rerenderWith } = setup()
    fireEvent.change(input(), { target: { value: 'ship it' } })
    fireEvent.click(screen.getByRole('button', { name: /Run/ }))

    const clientMsgId = sendCommand.mock.calls[0][1].client_msg_id
    rerenderWith({
      queryOutcome: { client_msg_id: clientMsgId, outcome: 'rejected', reason: 'continue_failed' },
    })

    expect(input().value).toBe('ship it')
    expect(drafts()['sess-1']).toBe('ship it')
  })

  it('removeSession purges the stored draft', () => {
    setup()
    fireEvent.change(input(), { target: { value: 'doomed draft' } })
    expect(drafts()['sess-1']).toBe('doomed draft')

    act(() => {
      useStore.getState().removeSession('sess-1')
    })

    expect(drafts()['sess-1']).toBeUndefined()
    expect(drafts()).toEqual({})
    expect(input().value).toBe('')
  })
})
