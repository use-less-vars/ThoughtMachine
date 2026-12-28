// @vitest-environment jsdom
/*
 * derivePendingWorkerCalls.test.js
 *
 * The derivation behind the "agent is waiting on workers" strip. It is the only
 * thing allowed to decide WHAT the strip claims, so every case here is a
 * statement about the transcript:
 *
 *   - a call that has already returned (`result` present) is NOT pending,
 *   - a non-Worker tool, or one whose envelope cannot be trusted
 *     (`arguments_error`, broken JSON), is skipped — never guessed at,
 *   - only the actions that actually block or occupy a worker count
 *     (join/wait_for_job => waiting, query/spawn/submit_query => running);
 *     list/check/job_status/inspect say nothing about a pending wait,
 *   - a waiting call's target count is read from its own arguments
 *     (query_ids, then worker_query), and a BARE join reports `null`
 *     ("unknown"), never 0 and never a fabricated number,
 *   - resolved/foreign rows cannot inflate the counts.
 */
import { describe, it, expect } from 'vitest'
import { derivePendingWorkerCalls } from '../derivePendingWorkerCalls'

function envelope(name, args) {
  return JSON.stringify({ name, arguments: args })
}

/* One pending tool-call row, shaped like the store's folded representation. */
function call(id, args, extra = {}) {
  return { role: 'tool_call', tool_call_id: id, content: envelope('Worker', args), ...extra }
}

/* The same row once its tool_result has been folded in. */
function resolved(id, args) {
  return { ...call(id, args), result: 'done' }
}

describe('derivePendingWorkerCalls — what counts as pending', () => {
  it('returns empty zeros when nothing is pending', () => {
    expect(derivePendingWorkerCalls([])).toEqual({
      waitingTargets: 0,
      waitingCalls: 0,
      runningCalls: 0,
      calls: [],
    })
    expect(derivePendingWorkerCalls(undefined)).toEqual({
      waitingTargets: 0,
      waitingCalls: 0,
      runningCalls: 0,
      calls: [],
    })
  })

  it('ignores a call whose result already landed', () => {
    const r = derivePendingWorkerCalls([resolved('t1', { action: 'join', query_ids: ['a', 'b'] })])
    expect(r.waitingCalls).toBe(0)
    expect(r.waitingTargets).toBe(0)
    expect(r.calls).toEqual([])
  })

  it('treats ANY recorded result as resolved, including falsy ones', () => {
    // `foldToolPair` (store/useStore.js) writes `result` only when its
    // `firstText(...)` found something, so the presence of the key is the
    // "outcome landed" signal -- its VALUE is not a running flag. Truthiness
    // here would leave the strip claiming a wait forever after an empty/0/false
    // outcome.
    for (const result of ['', 0, false, 'done']) {
      const r = derivePendingWorkerCalls([
        { ...call('t1', { action: 'join', query_ids: ['a'] }), result },
      ])
      expect(r.waitingCalls, String(result)).toBe(0)
      expect(r.calls, String(result)).toEqual([])
    }
  })

  it('still counts a row whose result key is absent or null', () => {
    for (const result of [undefined, null]) {
      const r = derivePendingWorkerCalls([
        { ...call('t1', { action: 'join', query_ids: ['a'] }), result },
      ])
      expect(r.waitingCalls, String(result)).toBe(1)
      expect(r.waitingTargets, String(result)).toBe(1)
    }
  })

  it('ignores non-tool_call rows', () => {
    const r = derivePendingWorkerCalls([
      { role: 'user', content: 'hi' },
      { role: 'assistant', content: 'ok' },
      { role: 'tool_result', tool_call_id: 't1', result: 'x' },
    ])
    expect(r.calls).toEqual([])
    expect(r.waitingCalls + r.runningCalls).toBe(0)
  })

  it('ignores calls to tools other than Worker', () => {
    const r = derivePendingWorkerCalls([
      { role: 'tool_call', tool_call_id: 't1', content: envelope('Container', { action: 'join' }) },
      { role: 'tool_call', tool_call_id: 't2', content: envelope('Filesystem', { action: 'spawn' }) },
    ])
    expect(r.calls).toEqual([])
  })

  it('matches the Worker name case-insensitively', () => {
    const r = derivePendingWorkerCalls([
      { role: 'tool_call', tool_call_id: 't1', content: envelope('worker', { action: 'query', worker_query: 'find x' }) },
    ])
    expect(r.runningCalls).toBe(1)
    expect(r.calls[0]).toEqual({ tool_call_id: 't1', action: 'query', kind: 'running', targetCount: 1 })
  })
})

describe('derivePendingWorkerCalls — untrustworthy envelopes', () => {
  it('skips a broken content string', () => {
    const r = derivePendingWorkerCalls([{ role: 'tool_call', tool_call_id: 't1', content: '{not json' }])
    expect(r.calls).toEqual([])
  })

  it('skips a row the backend recorded as arguments_error', () => {
    const r = derivePendingWorkerCalls([
      {
        role: 'tool_call',
        tool_call_id: 't1',
        content: JSON.stringify({ name: 'Worker', arguments_error: 'bad', raw_arguments: '{{{' }),
      },
    ])
    expect(r.waitingCalls + r.runningCalls).toBe(0)
  })

  it('skips a row whose arguments string is itself unparseable', () => {
    const r = derivePendingWorkerCalls([
      { role: 'tool_call', tool_call_id: 't1', content: JSON.stringify({ name: 'Worker', arguments: '{oops' }) },
    ])
    expect(r.calls).toEqual([])
  })

  it('accepts an envelope that is already an object', () => {
    const r = derivePendingWorkerCalls([
      { role: 'tool_call', tool_call_id: 't1', content: { name: 'Worker', arguments: { action: 'wait_for_job', query_ids: ['q1'] } } },
    ])
    expect(r.waitingCalls).toBe(1)
    expect(r.waitingTargets).toBe(1)
  })

  it('parses arguments that arrive as a JSON string', () => {
    const r = derivePendingWorkerCalls([
      {
        role: 'tool_call',
        tool_call_id: 't1',
        content: JSON.stringify({ name: 'Worker', arguments: JSON.stringify({ action: 'join', query_ids: ['a', 'b', 'c'] }) }),
      },
    ])
    expect(r.waitingTargets).toBe(3)
    expect(r.waitingCalls).toBe(1)
  })
})

describe('derivePendingWorkerCalls — actions that count', () => {
  it('counts join/wait_for_job as waiting', () => {
    const r = derivePendingWorkerCalls([
      call('t1', { action: 'join', query_ids: ['a', 'b'] }),
      call('t2', { action: 'wait_for_job', query_ids: ['c'] }),
    ])
    expect(r.waitingCalls).toBe(2)
    expect(r.waitingTargets).toBe(3)
    expect(r.calls.map((c) => c.kind)).toEqual(['waiting', 'waiting'])
  })

  it('counts query/spawn/submit_query as running', () => {
    const r = derivePendingWorkerCalls([
      call('t1', { action: 'query', worker_query: 'a' }),
      call('t2', { action: 'spawn', worker_query: 'b' }),
      call('t3', { action: 'submit_query', worker_query: 'c' }),
    ])
    expect(r.runningCalls).toBe(3)
    expect(r.waitingCalls).toBe(0)
    // Running-only: there is no waiting count to be unknown about.
    expect(r.waitingTargets).toBe(0)
    expect(r.calls.every((c) => c.kind === 'running' && c.targetCount === 1)).toBe(true)
  })

  it('ignores actions that say nothing about a pending wait', () => {
    for (const action of ['list', 'check', 'job_status', 'inspect', 'pause', 'reset', 'stop']) {
      const r = derivePendingWorkerCalls([call('t1', { action })])
      expect(r.calls, action).toEqual([])
    }
    // ...including a missing one.
    expect(derivePendingWorkerCalls([call('t1', {})]).calls).toEqual([])
  })
})

describe('derivePendingWorkerCalls — how many workers a wait targets', () => {
  it('uses query_ids length', () => {
    expect(derivePendingWorkerCalls([call('t1', { action: 'join', query_ids: ['a', 'b', 'c', 'd'] })]).waitingTargets).toBe(4)
  })

  it('falls back to a worker_query array length', () => {
    expect(derivePendingWorkerCalls([call('t1', { action: 'join', worker_query: ['a', 'b'] })]).waitingTargets).toBe(2)
  })

  it('treats a single worker_query string as one worker', () => {
    expect(derivePendingWorkerCalls([call('t1', { action: 'wait_for_job', worker_query: 'just this one' })]).waitingTargets).toBe(1)
  })

  it('reports an unknown count for a bare join', () => {
    const r = derivePendingWorkerCalls([call('t1', { action: 'join' })])
    expect(r.waitingCalls).toBe(1)
    expect(r.waitingTargets).toBeNull()
    expect(r.calls[0]).toEqual({ tool_call_id: 't1', action: 'join', kind: 'waiting', targetCount: null })
  })

  it('a single unknown count makes the total unknown rather than under-reporting', () => {
    const r = derivePendingWorkerCalls([
      call('t1', { action: 'join', query_ids: ['a', 'b'] }),
      call('t2', { action: 'join' }),
    ])
    expect(r.waitingCalls).toBe(2)
    expect(r.waitingTargets).toBeNull()
  })

  it('treats an empty query_ids array as zero targets', () => {
    expect(derivePendingWorkerCalls([call('t1', { action: 'join', query_ids: [] })]).waitingTargets).toBe(0)
  })
})

describe('derivePendingWorkerCalls — mixed transcript', () => {
  it('counts waiting and running calls separately and keeps ids', () => {
    const r = derivePendingWorkerCalls([
      call('t1', { action: 'query', worker_query: 'a' }),
      resolved('t2', { action: 'join', query_ids: ['old'] }),
      call('t3', { action: 'join', query_ids: ['b', 'c'] }),
      { role: 'assistant', content: 'thinking' },
    ])
    expect(r.waitingCalls).toBe(1)
    expect(r.runningCalls).toBe(1)
    expect(r.waitingTargets).toBe(2)
    expect(r.calls).toEqual([
      { tool_call_id: 't1', action: 'query', kind: 'running', targetCount: 1 },
      { tool_call_id: 't3', action: 'join', kind: 'waiting', targetCount: 2 },
    ])
  })

  it('normalises a missing tool_call_id to an empty string', () => {
    const r = derivePendingWorkerCalls([{ role: 'tool_call', content: envelope('Worker', { action: 'join', query_ids: ['a'] }) }])
    expect(r.calls[0].tool_call_id).toBe('')
  })
})
