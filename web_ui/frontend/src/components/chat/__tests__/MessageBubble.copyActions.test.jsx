// @vitest-environment jsdom
/*
 * MessageBubble — the answer-level copy action.
 *
 * The contract this file pins, in one sentence: the button at the BOTTOM of a
 * reply copies the reply, and a thinking block that happens to live in the same
 * message never rides along.
 *
 * The old behaviour copied `${reasoning}\n\n---\n\n${content}` from a 📋 in the
 * bubble header — so pasting an answer into a ticket dragged the model's
 * reasoning in front of it, and the affordance sat above the text you had just
 * finished reading.
 */

import React from 'react'
import { render, screen, fireEvent, waitFor, cleanup } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { MessageBubble } from '../MessageBubble'

const THOUGHT = 'internal reasoning that must not be copied'
const ANSWER = 'The answer the operator actually wants.'

let writeText

function setClipboard(value) {
  Object.defineProperty(navigator, 'clipboard', { value, configurable: true })
}

beforeEach(() => {
  writeText = vi.fn().mockResolvedValue(undefined)
  setClipboard({ writeText })
})

afterEach(() => {
  /* vitest globals are off in this suite, so Testing Library's automatic
   * cleanup is not registered: without this the DOM accumulates across tests
   * and every getByLabelText finds several buttons. */
  cleanup()
  setClipboard(undefined)
  vi.restoreAllMocks()
})

function renderBubble(msg) {
  return render(<MessageBubble msg={msg} index={0} sessionId="s1" />)
}

describe('answer-level copy action', () => {
  it('copies the answer and leaves the thinking block out', async () => {
    renderBubble({ role: 'assistant', content: ANSWER, reasoning_content: THOUGHT })

    fireEvent.click(screen.getByLabelText('Copy message text'))

    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1))
    expect(writeText).toHaveBeenCalledWith(ANSWER)
    expect(writeText.mock.calls[0][0]).not.toContain('internal reasoning')
  })

  it('replaces the header 📋 on an answer, keeping the thinking block copyable', () => {
    const { container } = renderBubble({
      role: 'assistant', content: ANSWER, reasoning_content: THOUGHT,
    })

    // The header action is gone (it was the one that prepended the thinking).
    expect(container.querySelector('.message-sender .copy-btn')).toBeNull()
    // The answer has exactly one copy affordance, and it is the footer one.
    expect(container.querySelectorAll('.message-action')).toHaveLength(1)
    // The thinking block keeps its own 📋: that text stays reachable, it just
    // never rides along with the answer.
    expect(container.querySelector('.reasoning-summary .copy-btn')).not.toBeNull()
  })

  it('has no copy button at all on an answer with no thinking block', () => {
    const { container } = renderBubble({ role: 'assistant', content: ANSWER })

    expect(container.querySelectorAll('.copy-btn')).toHaveLength(0)
    expect(container.querySelectorAll('.message-action')).toHaveLength(1)
  })

  it('keeps the header 📋 on rows that have no footer', () => {
    const { container } = renderBubble({ role: 'tool_result', content: 'ok' })

    expect(container.querySelectorAll('.copy-btn')).toHaveLength(1)
    expect(container.querySelectorAll('.message-action')).toHaveLength(0)
  })

  it('renders no footer when the answer is blank', () => {
    const { container } = renderBubble({ role: 'assistant', content: '   ' })

    expect(container.querySelectorAll('.message-action')).toHaveLength(0)
    // Nothing to copy, so the header button comes back rather than vanishing.
    expect(container.querySelectorAll('.copy-btn')).toHaveLength(1)
  })

  it('copies the text a final card actually prints', async () => {
    renderBubble({
      role: 'assistant', is_final: true, response_type: 'question',
      content: 'Shall I proceed?', reasoning_content: THOUGHT,
    })

    fireEvent.click(screen.getByLabelText('Copy message text'))

    await waitFor(() => expect(writeText).toHaveBeenCalledWith('Shall I proceed?'))
  })

  it('shows Copied once the write succeeded', async () => {
    renderBubble({ role: 'assistant', content: ANSWER })

    fireEvent.click(screen.getByLabelText('Copy message text'))

    await waitFor(() => expect(screen.getByLabelText('Copy message text').textContent)
      .toContain('Copied'))
    expect(screen.getByRole('status').textContent).toContain('Message copied to clipboard')
  })

  it('says Copy failed when neither clipboard path works', async () => {
    /* The LAN case: no secure context, no execCommand in jsdom -> honest label
     * rather than a silent no-op. */
    setClipboard(undefined)
    renderBubble({ role: 'assistant', content: ANSWER })

    fireEvent.click(screen.getByLabelText('Copy message text'))

    await waitFor(() => expect(screen.getByLabelText('Copy message text').textContent)
      .toContain('Copy failed'))
    expect(screen.getByRole('status').textContent).toContain('Could not copy the message')
  })

  it('never steals focus from the query bar on mousedown', () => {
    renderBubble({ role: 'assistant', content: ANSWER })
    const button = screen.getByLabelText('Copy message text')

    const notPrevented = fireEvent.mouseDown(button)

    expect(notPrevented).toBe(false) // preventDefault ran
  })
})
