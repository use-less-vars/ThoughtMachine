// @vitest-environment jsdom
// --- QueryBar.connectionState.test.jsx ---
// Component under test: ../QueryBar (default export).
//
// Pins the STATE-scoped channel strip: the composer's own report that its
// channel is not up yet ('connecting') or has gone away ('down'). The point of
// these tests is what the strip must NOT do -- it must never disable the
// textarea or the Run button, because SessionTab QUEUES a send on a closed
// socket ('queued' from sendCommand) and a disabled composer would hide that
// path instead of exercising it. The send-scoped notice
// (data-testid="query-send-notice") is a different element and stays the only
// thing a send outcome writes to.

import React from 'react'
import { describe, it, expect, afterEach, vi } from 'vitest'
import { render, cleanup, fireEvent, screen } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import QueryBar from '../QueryBar'

afterEach(cleanup)

const CONNECTING_TEXT = 'Connecting to the session channel\u2026'
const DOWN_TEXT =
  'Session channel disconnected \u2014 reconnecting. Your message will be queued and sent when the connection returns.'

function setup(overrides = {}) {
  const sendCommand = vi.fn()
  render(
    <QueryBar
      sendCommand={sendCommand}
      status="IDLE"
      isRunning={false}
      config={{}}
      mode="default"
      sessionId="sess-1"
      sessionReady
      {...overrides}
    />
  )
  return { sendCommand }
}

function strip() {
  return screen.queryByTestId('composer-connection-notice')
}

describe('QueryBar \u2014 composer channel strip', () => {
  it('renders nothing for connectionState="open"', () => {
    setup({ connectionState: 'open' })
    expect(strip()).not.toBeInTheDocument()
  })

  it('renders nothing when the prop is not passed at all (existing call sites)', () => {
    setup()
    expect(strip()).not.toBeInTheDocument()
  })

  it('renders nothing for an unknown value \u2014 no invented message', () => {
    setup({ connectionState: 'reticulating' })
    expect(strip()).not.toBeInTheDocument()
  })

  it("shows the connecting text for connectionState='connecting'", () => {
    setup({ connectionState: 'connecting' })
    expect(strip()).toBeInTheDocument()
    // Exact text, not a substring: a typo in the copy must fail here.
    expect(strip().textContent).toBe(CONNECTING_TEXT)
  })

  it("shows the disconnected text for connectionState='down'", () => {
    setup({ connectionState: 'down' })
    expect(strip()).toBeInTheDocument()
    expect(strip().textContent).toBe(DOWN_TEXT)
  })

  it('is a polite status region, not an alert', () => {
    setup({ connectionState: 'down' })
    expect(strip()).toHaveAttribute('role', 'status')
  })

  it('does NOT disable the draft or the Run button while the channel is down', () => {
    setup({ connectionState: 'down' })
    const input = screen.getByPlaceholderText(/Enter your query/)
    fireEvent.change(input, { target: { value: 'a queued question' } })

    // The standing channel strip is visible ...
    expect(strip().textContent).toBe(DOWN_TEXT)
    // ... and the composer is still fully usable: the send is QUEUED, not refused.
    expect(input).not.toBeDisabled()
    expect(screen.getByRole('button', { name: /\u25b6 Run/ })).not.toBeDisabled()
  })

  it('leaves the send-scoped notice alone (both may be visible at once)', () => {
    const { sendCommand } = setup({ connectionState: 'down' })
    sendCommand.mockReturnValue('queued')
    const input = screen.getByPlaceholderText(/Enter your query/)
    fireEvent.change(input, { target: { value: 'a queued question' } })
    fireEvent.click(screen.getByRole('button', { name: /\u25b6 Run/ }))

    expect(sendCommand).toHaveBeenCalledTimes(1)
    // Both elements coexist: state-scoped strip + send-scoped report.
    expect(screen.getByTestId('composer-connection-notice')).toBeInTheDocument()
    expect(screen.getByTestId('query-send-notice')).toBeInTheDocument()
  })
})
