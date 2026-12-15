// @vitest-environment jsdom
/**
 * WorkerCompletionBadge.test.jsx — the unread-completion chip + the cursor hook.
 *
 * Contract under test (the whole point of the completion cursor):
 *
 *   (a) WARM-UP — a first-time mount probes with `since=0`, DISCARDS the records
 *       it gets back (they are history, not news), stores the returned seq and
 *       shows NOTHING. The next poll re-reads from that seq.
 *   (b) ONE new completion → amber chip "1 finished since you last looked"; the
 *       expanded list names the worker.
 *   (c) `completions: null` (job registry down, still HTTP 200) → neutral
 *       "completion log unavailable" and NEVER a "0" — "we cannot tell you" must
 *       not be rendered as "nothing happened".
 *   (d) the request carries `session_id` when the panel has a session.
 *   (e) `mark seen` advances + PERSISTS the cursor; the following poll (which now
 *       returns no records) shows no chip.
 *   (f) `dropped > 0` → the eviction caveat is shown.
 *   (g) HTTP 400 → unavailable, and the poll loop STOPS (no retry storm).
 *   (h) the chip is mounted inside the real worker panel frame (WorkerPanelArea).
 *
 * Poll period is 3000 ms (COMPLETIONS_POLL_MS, same as the worker list poll),
 * so every test drives time with fake timers instead of waiting.
 */
import React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, cleanup, act, fireEvent } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import useWorkerCompletions, {
  COMPLETIONS_POLL_MS,
  completionsCursorKey,
} from '../../hooks/useWorkerCompletions'
import WorkerCompletionBadge from '../WorkerCompletionBadge'
import WorkerPanelArea from '../WorkerPanelArea'

const WORKSPACE_ID = 'ws-1'
const SESSION_ID = 'sess-1'
const CURSOR_KEY = completionsCursorKey(WORKSPACE_ID, SESSION_ID)
const COMPLETIONS_URL = `/api/workspace/${WORKSPACE_ID}/workers/completions`
// The chip names the scope after the count ("1 finished since you last looked
// (this session)"), so the matcher allows that suffix without losing the core
// phrase.
const CHIP_RE = /finished since you last looked(?: \(this session\))?/
const UNAVAILABLE = 'completion log unavailable'

function jsonOk(data, status = 200) {
  return { ok: status >= 200 && status < 300, status, json: async () => data }
}

// Queue of responses; the LAST one repeats, so a test that says "nothing new
// after this" just appends a single empty page.
function stubFetch(responses) {
  const queue = [...responses]
  const fn = vi.fn(async () => (queue.length > 1 ? queue.shift() : queue[0]))
  vi.stubGlobal('fetch', fn)
  return fn
}

const rec = (seq, workerName = 'coder') => ({
  seq,
  job_id: `job-${seq}-0123456789abcdef`,
  worker_name: workerName,
  instance_id: 1,
  session_id: SESSION_ID,
  status: 'completed',
  completed_at: '2025-01-01T00:00:00Z',
})

const page = (overrides = {}) => ({
  seq: 0,
  dropped: 0,
  session_id: SESSION_ID,
  count: 0,
  completions: [],
  ...overrides,
})

// Only the badge needs the hook; the harness wires the two REAL pieces together
// exactly the way WorkerPanelArea does.
function Harness({ workspaceId = WORKSPACE_ID, sessionId = SESSION_ID }) {
  const completions = useWorkerCompletions({ workspaceId, sessionId })
  return <WorkerCompletionBadge {...completions} />
}

const flush = async () => {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })
}
const advance = async (ms = COMPLETIONS_POLL_MS) => {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
}
const requestUrl = (call) => String(call[0])

class MockResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}

beforeEach(() => {
  sessionStorage.clear()
  vi.useFakeTimers()
  // One warn per outage is expected behaviour; keep the test output clean.
  vi.spyOn(console, 'warn').mockImplementation(() => {})
  vi.stubGlobal('ResizeObserver', MockResizeObserver)
})

afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('useWorkerCompletions + WorkerCompletionBadge', () => {
  it('(a) warm-up probe with since=0 discards history, persists the cursor and shows no chip', async () => {
    const fetchMock = stubFetch([
      jsonOk(page({ seq: 12, count: 2, completions: [rec(11), rec(12)] })),
      jsonOk(page({ seq: 12 })),
    ])

    const { container } = render(<Harness />)
    await flush()

    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(requestUrl(fetchMock.mock.calls[0])).toBe(
      `${COMPLETIONS_URL}?since=0&session_id=${SESSION_ID}`,
    )
    // History is not news: nothing rendered, and the baseline is persisted.
    expect(container.firstChild).toBeNull()
    expect(screen.queryByText(CHIP_RE)).toBeNull()
    expect(sessionStorage.getItem(CURSOR_KEY)).toBe('12')

    // The next poll re-reads from the persisted position (no 2nd warm-up).
    await advance()
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(requestUrl(fetchMock.mock.calls[1])).toContain('since=12')
    expect(screen.queryByText(CHIP_RE)).toBeNull()
  })

  it('(b) one new completion → chip with the count, expanded list names the worker', async () => {
    sessionStorage.setItem(CURSOR_KEY, '5')
    stubFetch([
      jsonOk(page({ seq: 6, count: 1, completions: [rec(6, 'scout')] })),
      jsonOk(page({ seq: 6 })),
    ])

    render(<Harness />)
    await flush()

    const chip = screen.getByRole('button', { name: CHIP_RE })
    expect(chip).toHaveTextContent('1 finished since you last looked')
    // Collapsed by default.
    expect(screen.queryByText('scout')).toBeNull()

    fireEvent.click(chip)
    expect(screen.getByText('scout')).toBeInTheDocument()
    expect(screen.getByText('completed')).toBeInTheDocument()
    expect(screen.getByText('2025-01-01T00:00:00Z')).toBeInTheDocument()
    // job_id is truncated for the narrow panel, full value stays in the title.
    expect(screen.getByText('job-6-01…')).toHaveAttribute('title', rec(6).job_id)
  })

  it('(c) completions:null → "completion log unavailable" and never a "0"', async () => {
    sessionStorage.setItem(CURSOR_KEY, '5')
    const fetchMock = stubFetch([
      jsonOk({ seq: null, dropped: null, session_id: SESSION_ID, count: null, completions: null }),
    ])

    render(<Harness />)
    await flush()

    expect(screen.getByText(UNAVAILABLE)).toBeInTheDocument()
    expect(screen.queryByText(CHIP_RE)).toBeNull()
    expect(screen.queryByText('0')).toBeNull()
    expect(document.body.textContent).not.toMatch(/\b0\b/)
    // The cursor was NOT advanced by a failure.
    expect(sessionStorage.getItem(CURSOR_KEY)).toBe('5')
    expect(requestUrl(fetchMock.mock.calls[0])).toContain('since=5')
  })

  it('(d) the request carries session_id when the panel is session scoped', async () => {
    const fetchMock = stubFetch([jsonOk(page({ seq: 3 }))])
    render(<Harness />)
    await flush()
    expect(requestUrl(fetchMock.mock.calls[0])).toContain('session_id=sess-1')
  })

  it('(d2) omits session_id when there is no session', async () => {
    const fetchMock = stubFetch([jsonOk(page({ seq: 3 }))])
    render(<Harness sessionId={null} />)
    await flush()
    const url = requestUrl(fetchMock.mock.calls[0])
    expect(url).toBe(`${COMPLETIONS_URL}?since=0`)
    expect(url).not.toContain('session_id')
  })

  it('(e) mark seen advances + persists the cursor; the next poll shows no chip', async () => {
    sessionStorage.setItem(CURSOR_KEY, '5')
    const fetchMock = stubFetch([
      jsonOk(page({ seq: 7, count: 2, completions: [rec(6), rec(7)] })),
      jsonOk(page({ seq: 7 })),
    ])

    const { container } = render(<Harness />)
    await flush()

    expect(screen.getByRole('button', { name: CHIP_RE })).toHaveTextContent(
      '2 finished since you last looked',
    )

    fireEvent.click(screen.getByRole('button', { name: CHIP_RE }))
    fireEvent.click(screen.getByRole('button', { name: 'mark seen' }))

    // Acknowledged: cursor = last returned seq, chip gone.
    expect(sessionStorage.getItem(CURSOR_KEY)).toBe('7')
    expect(container.firstChild).toBeNull()

    // The following poll starts from the NEW cursor and returns nothing → no chip.
    await advance()
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(requestUrl(fetchMock.mock.calls[1])).toContain('since=7')
    expect(container.firstChild).toBeNull()
  })

  it('(f) dropped > 0 → eviction caveat in the expanded list', async () => {
    sessionStorage.setItem(CURSOR_KEY, '9')
    stubFetch([
      jsonOk(page({ seq: 10, dropped: 3, count: 1, completions: [rec(10, 'scout')] })),
      jsonOk(page({ seq: 10, dropped: 0 })),
    ])

    render(<Harness />)
    await flush()

    fireEvent.click(screen.getByRole('button', { name: CHIP_RE }))
    expect(
      screen.getByText('3 earlier completions were evicted from the log'),
    ).toBeInTheDocument()
    expect(screen.getByText('scout')).toBeInTheDocument()
  })

  it('(g) HTTP 400 → unavailable and the poll loop stops (no retry storm)', async () => {
    const fetchMock = stubFetch([jsonOk({ detail: 'since must be >= 0' }, 400)])

    render(<Harness />)
    await flush()

    expect(screen.getByText(UNAVAILABLE)).toBeInTheDocument()
    expect(fetchMock).toHaveBeenCalledTimes(1)

    await advance()
    await advance()
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('(i) a poll that returns records does NOT advance the persisted cursor', async () => {
    sessionStorage.setItem(CURSOR_KEY, '5')
    const fetchMock = stubFetch([
      jsonOk(page({ seq: 6, count: 1, completions: [rec(6, 'scout')] })),
      jsonOk(page({ seq: 6, count: 1, completions: [rec(6, 'scout')] })),
    ])

    render(<Harness />)
    await flush()

    // The chip reports what lies after the cursor...
    expect(screen.getByRole('button', { name: CHIP_RE })).toHaveTextContent(
      '1 finished since you last looked',
    )
    // ...but polling MUST NOT persist the new seq: only markSeen does.
    expect(sessionStorage.getItem(CURSOR_KEY)).toBe('5')

    // So the next poll asks for the SAME position again.
    await advance()
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(requestUrl(fetchMock.mock.calls[1])).toContain('since=5')
    expect(sessionStorage.getItem(CURSOR_KEY)).toBe('5')
  })

  it('(j) unmount clears the poll interval and aborts the in-flight request', async () => {
    sessionStorage.setItem(CURSOR_KEY, '5')
    const signals = []
    const fetchMock = vi.fn((url, options) => {
      signals.push(options?.signal)
      // Never settles: this request is still in flight when the panel goes away.
      return new Promise(() => {})
    })
    vi.stubGlobal('fetch', fetchMock)

    const { unmount } = render(<Harness />)
    await flush()

    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(signals[0].aborted).toBe(false)

    unmount()

    // Teardown aborts the pending request...
    expect(signals[0].aborted).toBe(true)
    // ...and clears the interval: no further poll happens after unmount.
    await advance()
    await advance()
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('(h) the chip is mounted inside the worker panel frame', async () => {
    sessionStorage.setItem(CURSOR_KEY, '1')
    stubFetch([
      jsonOk(page({ seq: 2, count: 1, completions: [rec(2, 'scout')] })),
      jsonOk(page({ seq: 2 })),
    ])

    const panel = { worker_name: 'wA', instance_id: null, instance_label: null, size: 350 }
    const { container } = render(
      <WorkerPanelArea
        sessionId={SESSION_ID}
        workspaceId={WORKSPACE_ID}
        panels={[panel]}
        focusedKey="wA#0"
        eventsByKey={{}}
        onClose={vi.fn()}
        onFocus={vi.fn()}
        onResize={vi.fn()}
        onToggleMaximize={vi.fn()}
        onTogglePin={vi.fn()}
        onMoveLeft={vi.fn()}
        onMoveRight={vi.fn()}
      />,
    )
    await flush()

    const frame = container.querySelector('.worker-output-panel')
    expect(frame).not.toBeNull()
    expect(frame).toContainElement(screen.getByRole('button', { name: CHIP_RE }))
    // The frame itself still renders the panel it always did.
    expect(container.querySelector('.worker-output-header-label')).toHaveTextContent(
      'Worker: wA',
    )
  })
})
