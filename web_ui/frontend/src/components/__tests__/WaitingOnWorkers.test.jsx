// @vitest-environment jsdom
/*
 * WaitingOnWorkers.test.jsx
 *
 * The strip itself. Two things are being pinned here:
 *
 *   1. WHAT it says. The sentence is built only from the derivation's counts, so
 *      "1 worker" / "N workers" / the bare "workers" (unknown count) each have
 *      exactly one shape, and a running-only transcript never borrows the
 *      waiting wording. With nothing pending it renders NOTHING at all — the
 *      absence of the strip is the assertion that matters most.
 *
 *   2. WHEN it is allowed to show a duration. A call that was already pending on
 *      the mount pass (restored history) gets no timer: this component did not
 *      see that wait begin, so it must not invent an age for it. Only a call
 *      that appears while the component is mounted is timed — proven with fake
 *      timers, both sides of the 60s -> "Nm" boundary.
 *
 * Also asserted: one polite live region, and no error-red anywhere in it.
 */
import React from 'react'
import { describe, it, expect, afterEach, vi } from 'vitest'
import { render, cleanup, act } from '@testing-library/react'
import WaitingOnWorkers from '../WaitingOnWorkers'

const HOURGLASS = '\u23f3'
const GEAR = '\u2699'
const ELLIPSIS = '\u2026'
const MIDDOT = '\u00b7 '

const WAITING_UNKNOWN = `${HOURGLASS} Waiting on workers${ELLIPSIS}`
const WAITING_ONE = `${HOURGLASS} Waiting on 1 worker${ELLIPSIS}`
const WAITING_THREE = `${HOURGLASS} Waiting on 3 workers${ELLIPSIS}`
const RUNNING_ONE = `${GEAR} Worker running${ELLIPSIS}`
const RUNNING_TWO = `${GEAR} 2 workers running${ELLIPSIS}`

function envelope(name, args) {
  return JSON.stringify({ name, arguments: args })
}

function call(id, args, extra = {}) {
  return { role: 'tool_call', tool_call_id: id, content: envelope('Worker', args), ...extra }
}

function text(container) {
  return container.textContent || ''
}

afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

describe('WaitingOnWorkers — rendering nothing', () => {
  it('renders nothing when the transcript holds no pending worker call', () => {
    const { container } = render(<WaitingOnWorkers messages={[]} />)
    expect(container.innerHTML).toBe('')
  })

  it('renders nothing once the call has returned', () => {
    const { container } = render(
      <WaitingOnWorkers messages={[{ ...call('t1', { action: 'join', query_ids: ['a'] }), result: 'ok' }]} />
    )
    expect(container.innerHTML).toBe('')
  })

  it('renders nothing for a pending NON-waiting worker action', () => {
    const { container } = render(<WaitingOnWorkers messages={[call('t1', { action: 'list' })]} />)
    expect(container.innerHTML).toBe('')
  })

  it('renders nothing when messages is undefined', () => {
    const { container } = render(<WaitingOnWorkers />)
    expect(container.innerHTML).toBe('')
  })
})

describe('WaitingOnWorkers — the sentence', () => {
  it('says "1 worker" for a single targeted wait', () => {
    const { container } = render(<WaitingOnWorkers messages={[call('t1', { action: 'join', query_ids: ['a'] })]} />)
    expect(text(container)).toContain(WAITING_ONE)
  })

  it('counts the targets of one wait', () => {
    const { container } = render(
      <WaitingOnWorkers messages={[call('t1', { action: 'join', query_ids: ['a', 'b', 'c'] })]} />
    )
    expect(text(container)).toContain(WAITING_THREE)
  })

  it('stays honest about an unknown count rather than guessing', () => {
    const { container } = render(<WaitingOnWorkers messages={[call('t1', { action: 'join' })]} />)
    expect(text(container)).toContain(WAITING_UNKNOWN)
    // No fabricated number in place of the unknown target count.
    expect(text(container)).not.toMatch(/Waiting on \d/)
  })

  it('says "Worker running" for one running call', () => {
    const { container } = render(<WaitingOnWorkers messages={[call('t1', { action: 'query', worker_query: 'x' })]} />)
    expect(text(container)).toContain(RUNNING_ONE)
  })

  it('pluralises running calls', () => {
    const { container } = render(
      <WaitingOnWorkers messages={[call('t1', { action: 'query', worker_query: 'x' }), call('t2', { action: 'spawn', worker_query: 'y' })]} />
    )
    expect(text(container)).toContain(RUNNING_TWO)
  })

  it('mentions the running calls when both kinds are pending', () => {
    const { container } = render(
      <WaitingOnWorkers
        messages={[
          call('t1', { action: 'join', query_ids: ['a', 'b'] }),
          call('t2', { action: 'query', worker_query: 'x' }),
        ]}
      />
    )
    expect(text(container)).toContain(`${HOURGLASS} Waiting on 2 workers${ELLIPSIS} (+1 running)`)
  })

  it('is one polite live region and carries no error-red', () => {
    const { container } = render(<WaitingOnWorkers messages={[call('t1', { action: 'join', query_ids: ['a'] })]} />)
    const regions = container.querySelectorAll('[role="status"]')
    expect(regions.length).toBe(1)
    expect(regions[0].getAttribute('aria-live')).toBe('polite')
    const html = container.innerHTML.toLowerCase()
    expect(html).not.toContain('f38ba8')       // the theme's error red
    expect(html).not.toContain('243, 139, 168') // ...as rgb()
  })
})

describe('WaitingOnWorkers — duration', () => {
  it('shows no duration for a wait that was already pending at mount', () => {
    vi.useFakeTimers()
    const messages = [call('t1', { action: 'join', query_ids: ['a'] })]
    const { container } = render(<WaitingOnWorkers messages={messages} />)

    expect(text(container)).toContain(WAITING_ONE)
    // Restored history: this component did not see the wait begin.
    expect(text(container)).not.toContain(MIDDOT)

    act(() => { vi.advanceTimersByTime(12000) })
    expect(text(container)).not.toContain(MIDDOT)
  })

  it('withholds the age until a full second, then switches to minutes', () => {
    vi.useFakeTimers()
    const { container, rerender } = render(<WaitingOnWorkers messages={[]} />)
    expect(container.innerHTML).toBe('')

    rerender(<WaitingOnWorkers messages={[call('t1', { action: 'join', query_ids: ['a'] })]} />)
    expect(text(container)).toContain(WAITING_ONE)
    // No `0s` flash on the tick the wait began: the first age shown is `1s`.
    expect(text(container)).not.toContain(MIDDOT)
    expect(text(container)).not.toContain('0s')

    act(() => { vi.advanceTimersByTime(1000) })
    expect(text(container)).toContain(`${MIDDOT}1s`)

    act(() => { vi.advanceTimersByTime(11000) })
    expect(text(container)).toContain(`${MIDDOT}12s`)

    act(() => { vi.advanceTimersByTime(113000) })
    expect(text(container)).toContain(`${MIDDOT}2m`)
  })

  it('cannot fabricate an age for a restored snapshot under StrictMode', () => {
    // React 18 StrictMode double-invokes the mount render (and the mount
    // effect). A call that was ALREADY pending stays untimed through both
    // passes: the "seen at mount" mark must never turn into a start time.
    vi.useFakeTimers()
    const messages = [call('t1', { action: 'join', query_ids: ['a'] })]
    const { container } = render(
      <React.StrictMode>
        <WaitingOnWorkers messages={messages} />
      </React.StrictMode>
    )

    expect(text(container)).toContain(WAITING_ONE)
    expect(text(container)).not.toContain(MIDDOT)

    act(() => { vi.advanceTimersByTime(12000) })
    expect(text(container)).toContain(WAITING_ONE)
    expect(text(container)).not.toContain(MIDDOT)
  })

  it('stops the timer when the call returns', () => {
    vi.useFakeTimers()
    const pending = call('t1', { action: 'join', query_ids: ['a'] })
    const { container, rerender } = render(<WaitingOnWorkers messages={[]} />)

    rerender(<WaitingOnWorkers messages={[pending]} />)
    act(() => { vi.advanceTimersByTime(3000) })
    expect(text(container)).toContain(`${MIDDOT}3s`)

    rerender(<WaitingOnWorkers messages={[{ ...pending, result: 'done' }]} />)
    expect(container.innerHTML).toBe('')
    const timersAfter = vi.getTimerCount()
    expect(timersAfter).toBe(0)
  })
})

describe('WaitingOnWorkers — the summary never reaches React as an object', () => {
  it('renders the waiting sentence for a pending join among untrustworthy rows', () => {
    const messages = [
      call('t1', { action: 'join', query_ids: ['a', 'b'] }),
      // A row whose content is an already-parsed object carrying unusable
      // arguments, and one whose envelope does not parse at all. The derivation
      // must skip both -- and neither may leak into the render slot as a value.
      { role: 'tool_call', tool_call_id: 't2', content: { name: 'Worker', arguments: { action: 42 } } },
      { role: 'tool_call', tool_call_id: 't3', content: '{broken' },
    ]
    const { container } = render(<WaitingOnWorkers messages={messages} />)
    const body = text(container)

    expect(body).toContain(`${HOURGLASS} Waiting on 2 workers${ELLIPSIS}`)
    expect(body).not.toContain('[object Object]')
    expect(body).not.toContain('waitingTargets')
    expect(body).not.toContain('runningCalls')
  })
})

