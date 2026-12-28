// @vitest-environment jsdom
/*
 * waitSummary.test.js
 *
 * formatWaitSummary is the ONE place a derived wait summary becomes text, so
 * the property that matters is not just the wording but the TYPE: whatever it is
 * handed, it answers with a string. React refuses an object child ("Objects are
 * not valid as a React child (found: object with keys {waitingTargets,
 * waitingCalls, runningCalls, calls})", error #31), and that object is exactly
 * what `derivePendingWorkerCalls` returns -- so the reported payload
 * { waitingTargets: 0, waitingCalls: 0, runningCalls: 0, calls: [] } must come
 * back as '' and never as itself.
 *
 * Also pinned: the wording matrix (unchanged from what the strip said before),
 * no fabricated counts, and that hostile input neither throws nor leaks an
 * object through String() coercion.
 */
import { describe, it, expect } from 'vitest'
import { formatWaitSummary } from '../utils/waitSummary'
import { derivePendingWorkerCalls } from '../components/derivePendingWorkerCalls'

const HOURGLASS = '\u23f3'
const GEAR = '\u2699'
const ELLIPSIS = '\u2026'

const WAITING_UNKNOWN = `${HOURGLASS} Waiting on workers${ELLIPSIS}`
const WAITING_ONE = `${HOURGLASS} Waiting on 1 worker${ELLIPSIS}`
const WAITING_THREE = `${HOURGLASS} Waiting on 3 workers${ELLIPSIS}`
const RUNNING_ONE = `${GEAR} Worker running${ELLIPSIS}`
const RUNNING_TWO = `${GEAR} 2 workers running${ELLIPSIS}`

function envelope(name, args) {
  return JSON.stringify({ name, arguments: args })
}

function call(id, args) {
  return { role: 'tool_call', tool_call_id: id, content: envelope('Worker', args) }
}

describe('formatWaitSummary - the reported object', () => {
  it('turns the idle summary into an empty STRING, never the object itself', () => {
    const reported = { waitingTargets: 0, waitingCalls: 0, runningCalls: 0, calls: [] }
    const out = formatWaitSummary(reported)

    expect(typeof out).toBe('string')
    expect(out).toBe('')
    expect(out).not.toBe(reported)
  })

  it('turns a pending summary into the sentence the strip shows', () => {
    const reported = {
      waitingTargets: 2,
      waitingCalls: 1,
      runningCalls: 0,
      calls: [{ tool_call_id: 't1', action: 'join', kind: 'waiting', targetCount: 2 }],
    }
    const out = formatWaitSummary(reported)

    expect(typeof out).toBe('string')
    expect(out).toBe(`${HOURGLASS} Waiting on 2 workers${ELLIPSIS}`)
  })
})

describe('formatWaitSummary - values that are not a summary', () => {
  it('renders nothing for null and undefined', () => {
    expect(formatWaitSummary(null)).toBe('')
    expect(formatWaitSummary(undefined)).toBe('')
  })

  it('passes a string through unchanged', () => {
    expect(formatWaitSummary('already text')).toBe('already text')
  })

  it('keeps a finite number as a string and drops a non-finite one', () => {
    expect(formatWaitSummary(7)).toBe('7')
    expect(formatWaitSummary(0)).toBe('0')
    expect(formatWaitSummary(NaN)).toBe('')
    expect(formatWaitSummary(Infinity)).toBe('')
    expect(formatWaitSummary(-Infinity)).toBe('')
  })

  it('renders nothing for a boolean, a function or a symbol', () => {
    expect(formatWaitSummary(true)).toBe('')
    expect(formatWaitSummary(false)).toBe('')
    expect(formatWaitSummary(() => 'x')).toBe('')
    expect(formatWaitSummary(Symbol('x'))).toBe('')
  })

  it('renders nothing for an empty object or an empty array', () => {
    expect(formatWaitSummary({})).toBe('')
    expect(formatWaitSummary([])).toBe('')
  })

  it('joins the parts of an array, skipping the empty ones', () => {
    expect(formatWaitSummary(['a', 'b'])).toBe('a, b')
    expect(formatWaitSummary([null, { waitingCalls: 1, runningCalls: 0, waitingTargets: 3 }]))
      .toBe(WAITING_THREE)
  })
})

describe('formatWaitSummary - the wording matrix', () => {
  it('stays honest about an unknown target count', () => {
    expect(formatWaitSummary({ waitingCalls: 1, runningCalls: 0, waitingTargets: null }))
      .toBe(WAITING_UNKNOWN)
    expect(formatWaitSummary({ waitingCalls: 1, runningCalls: 0 })).toBe(WAITING_UNKNOWN)
  })

  it('says "1 worker" for one target and "N workers" above it', () => {
    expect(formatWaitSummary({ waitingCalls: 1, runningCalls: 0, waitingTargets: 1 }))
      .toBe(WAITING_ONE)
    expect(formatWaitSummary({ waitingCalls: 1, runningCalls: 0, waitingTargets: 3 }))
      .toBe(WAITING_THREE)
  })

  it('never borrows the waiting wording for a running-only summary', () => {
    expect(formatWaitSummary({ waitingCalls: 0, runningCalls: 1, waitingTargets: 0 }))
      .toBe(RUNNING_ONE)
    expect(formatWaitSummary({ waitingCalls: 0, runningCalls: 2, waitingTargets: 0 }))
      .toBe(RUNNING_TWO)
  })

  it('mentions the running calls when both kinds are pending', () => {
    expect(formatWaitSummary({ waitingCalls: 1, runningCalls: 1, waitingTargets: 2 }))
      .toBe(`${HOURGLASS} Waiting on 2 workers${ELLIPSIS} (+1 running)`)
    expect(formatWaitSummary({ waitingCalls: 2, runningCalls: 3, waitingTargets: 5 }))
      .toBe(`${HOURGLASS} Waiting on 5 workers${ELLIPSIS} (+3 running)`)
  })

  it('renders nothing when nothing is pending', () => {
    expect(formatWaitSummary({ waitingCalls: 0, runningCalls: 0, waitingTargets: 0 })).toBe('')
  })
})

describe('formatWaitSummary - hostile input', () => {
  const hostile = [
    { waitingCalls: 'many', runningCalls: NaN, waitingTargets: 'x' },
    { waitingCalls: -1 },
    { waitingCalls: Infinity },
    { waitingCalls: 1, waitingTargets: {} },
    Object.create(null),
    { waitingCalls: 2.7, runningCalls: 0, waitingTargets: 1.9 },
  ]

  it('never throws and never stringifies an object', () => {
    for (const value of hostile) {
      let out
      expect(() => { out = formatWaitSummary(value) }).not.toThrow()
      expect(typeof out).toBe('string')
      expect(out).not.toContain('[object Object]')
      expect(out).not.toContain('waitingTargets')
      expect(out).not.toContain('undefined')
      expect(out).not.toContain('NaN')
    }
  })

  it('floors a fractional count instead of echoing the fraction', () => {
    // 2.7 waiting calls over 1.9 targets -> two calls, one target.
    expect(formatWaitSummary({ waitingCalls: 2.7, runningCalls: 0, waitingTargets: 1.9 }))
      .toBe(WAITING_ONE)
  })

  it('treats a non-numeric target count as unknown, not as a number', () => {
    expect(formatWaitSummary({ waitingCalls: 1, runningCalls: 0, waitingTargets: 'x' }))
      .toBe(WAITING_UNKNOWN)
    expect(formatWaitSummary({ waitingCalls: 1, runningCalls: 0, waitingTargets: -4 }))
      .toBe(WAITING_UNKNOWN)
  })

  it('survives a self-referential array without blowing the stack', () => {
    const cyclic = []
    cyclic.push(cyclic)
    expect(formatWaitSummary(cyclic)).toBe('')
    expect(() => formatWaitSummary(cyclic)).not.toThrow()
  })
})

describe('formatWaitSummary - end to end with the real derivation', () => {
  it('renders nothing for a transcript with no pending worker call', () => {
    const out = formatWaitSummary(derivePendingWorkerCalls([]))
    expect(typeof out).toBe('string')
    expect(out).toBe('')
  })

  it('renders nothing once the join has returned', () => {
    const pending = call('t1', { action: 'join', query_ids: ['a'] })
    const out = formatWaitSummary(derivePendingWorkerCalls([{ ...pending, result: 'ok' }]))
    expect(out).toBe('')
  })

  it('produces the strip sentence for a pending join', () => {
    const out = formatWaitSummary(
      derivePendingWorkerCalls([call('t1', { action: 'join', query_ids: ['a', 'b'] })])
    )
    expect(typeof out).toBe('string')
    expect(out).toBe(`${HOURGLASS} Waiting on 2 workers${ELLIPSIS}`)
  })

  it('produces the unknown-count sentence for a bare join', () => {
    expect(formatWaitSummary(derivePendingWorkerCalls([call('t1', { action: 'join' })])))
      .toBe(WAITING_UNKNOWN)
  })

  it('produces the running sentence and the mixed sentence', () => {
    expect(formatWaitSummary(derivePendingWorkerCalls([call('t1', { action: 'query', worker_query: 'x' })])))
      .toBe(RUNNING_ONE)
    expect(
      formatWaitSummary(
        derivePendingWorkerCalls([
          call('t1', { action: 'join', query_ids: ['a', 'b'] }),
          call('t2', { action: 'query', worker_query: 'x' }),
        ])
      )
    ).toBe(`${HOURGLASS} Waiting on 2 workers${ELLIPSIS} (+1 running)`)
  })
})
