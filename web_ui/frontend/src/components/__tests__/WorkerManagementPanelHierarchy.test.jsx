// @vitest-environment jsdom
/*
 * WorkerManagementPanelHierarchy.test.jsx — the READ-ONLY definition/instance
 * hierarchy in the running list.
 *
 * Contract under test (docs/DESIGN_WORKERS.md:32,34 — definition is a
 * workers.json row identified by `name`; an instance is one live incarnation
 * carrying (worker_name, instance_id, …)):
 *   - one template (definition) row per worker name, its live instances nested
 *     UNDER it (hierarchy, not a flat list)
 *   - spawned-at is rendered as a relative age from `elapsed`
 *   - the latest dispatch's state is a compact badge on the instance row,
 *     derived from `queued_query_ids` (FIFO — latest = last id)
 *   - an instance with no dispatch renders with no badge and no junk text
 *
 * Fetch stubbing mirrors WorkerManagementPanelActiveInstances.test.jsx.
 */
import React from 'react'
import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, cleanup, waitFor, within } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import WorkerManagementPanel from '../WorkerManagementPanel'

function jsonOk(data) {
  return { ok: true, status: 200, json: async () => data, text: async () => JSON.stringify(data) }
}
const FALLBACK = { ok: true, status: 200, json: async () => ({}), text: async () => '' }

function stubFetchByUrl(routes, defaultResponse = FALLBACK) {
  const fetchMock = vi.fn(async (url) => {
    const key = Object.keys(routes)
      .filter((k) => String(url).includes(k))
      .sort((a, b) => b.length - a.length)[0]
    if (!key) return defaultResponse
    const resp = routes[key]
    return typeof resp === 'function' ? resp(url) : resp
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

const WS = 'ws-hier-1'
const SESSION = 'sess-hier'
const ACTIVE_URL = `/api/workspace/${WS}/workers/active`
const WORKERS_URL = `/api/workspace/${WS}/workers`
const TEMPLATES_URL = '/api/workspace/templates'

// Two LIVE INSTANCES of ONE definition. Instance 2 has an accepted (queued)
// dispatch, instance 1 has none.
const INSTANCE_1 = {
  worker_name: 'coder',
  instance_id: 1,
  instance_label: 'coder',
  status: 'busy',
  elapsed: 130,
  queued_query_count: 0,
  queued_query_ids: [],
}
const INSTANCE_2 = {
  worker_name: 'coder',
  instance_id: 2,
  instance_label: 'coder#2',
  status: 'ready',
  elapsed: 5,
  queued_query_count: 2,
  queued_query_ids: ['q-aaa', 'q-zzz'],
}
const DEFINITION_CODER = { name: 'coder', description: 'writes code', tools: ['bash'] }

function renderPanel({ workers = [INSTANCE_1, INSTANCE_2], definitions = [DEFINITION_CODER] } = {}) {
  const fetchMock = stubFetchByUrl({
    [ACTIVE_URL]: jsonOk(workers),
    [WORKERS_URL]: jsonOk(definitions),
    [TEMPLATES_URL]: jsonOk([]),
  })
  render(
    <WorkerManagementPanel
      workspaceId={WS}
      sessionId={SESSION}
      onSelectWorker={vi.fn()}
      selectedWorker={null}
      isActive
    />
  )
  return { fetchMock }
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('WorkerManagementPanel — read-only definition/instance hierarchy', () => {
  it('nests TWO instances of one template under ONE template row (not a flat list)', async () => {
    renderPanel()

    await waitFor(() => expect(screen.getAllByTestId('worker-instance-row')).toHaveLength(2))

    // Exactly one template row for the single definition `coder`, naming its source.
    const templateRows = screen.getAllByTestId('worker-template-row')
    expect(templateRows).toHaveLength(1)
    expect(templateRows[0]).toHaveAttribute('data-worker-name', 'coder')
    expect(screen.getByTestId('worker-template-name').textContent).toBe('coder')
    // The source is a SEPARATE node — never glued onto the name.
    expect(screen.getByTestId('worker-template-source').textContent).toBe('workers.json')

    // MUTATION-SENSITIVE: both instance rows asserted BY TESTID, plus the count.
    const rows = screen.getAllByTestId('worker-instance-row')
    expect(rows).toHaveLength(2)
    expect(rows.map((r) => r.getAttribute('data-instance-id'))).toEqual(['1', '2'])
    expect(rows.every((r) => r.getAttribute('data-worker-name') === 'coder')).toBe(true)

    // Hierarchy: the template row PRECEDES both instance rows in the DOM.
    const tpl = templateRows[0]
    expect(tpl.compareDocumentPosition(rows[0]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(tpl.compareDocumentPosition(rows[1]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()

    // Spawned-at is a relative age on the instance row (elapsed 130s / 5s).
    expect(screen.getAllByTestId('worker-instance-spawned').map((n) => n.textContent)).toEqual([
      'spawned 2m 10s ago',
      'spawned 5s ago',
    ])
  })

  it("the dispatch badge reflects the LATEST dispatch's state", async () => {
    renderPanel()

    const badges = await screen.findAllByTestId('worker-dispatch-badge')
    // Only instance 2 has an accepted dispatch.
    expect(badges).toHaveLength(1)
    // FIFO deque -> latest accepted dispatch is the LAST id.
    expect(badges[0]).toHaveAttribute('data-dispatch-id', 'q-zzz')
    expect(badges[0]).toHaveAttribute('data-dispatch-state', 'queued')
    expect(badges[0].textContent).toBe('queued')
    // It lives on instance 2's row, not instance 1's.
    const row2 = screen.getAllByTestId('worker-instance-row')[1]
    expect(row2.contains(badges[0])).toBe(true)
  })

  it('renders an instance with NO dispatch cleanly — no badge, no placeholder junk', async () => {
    renderPanel()

    const rows = await screen.findAllByTestId('worker-instance-row')
    const row1 = rows[0]
    const row2 = rows[1]
    expect(within(row1).queryAllByTestId('worker-dispatch-badge')).toHaveLength(0)
    expect(within(row2).queryAllByTestId('worker-dispatch-badge')).toHaveLength(1)

    // No undefined / NaN / null text anywhere in the row.
    // (Named, and never a line-initial '[': that literal was parsed as an index
    // expression chained onto the expect(...) above, so this loop never ran.)
    const JUNK = ['undefined', 'NaN', 'null']
    JUNK.forEach((junk) => {
      expect(row1.textContent).not.toContain(junk)
    })
    // ... and the spawn age is still stated for it.
    expect(row1.textContent).toContain('spawned 2m 10s ago')
  })

  it('renders a template row per definition name and keeps instances under the right one', async () => {
    renderPanel({
      workers: [
        { ...INSTANCE_1, worker_name: 'alpha', name: 'alpha', instance_id: 1, elapsed: 10 },
        { ...INSTANCE_1, worker_name: 'beta', name: 'beta', instance_id: 1, elapsed: 20 },
        { ...INSTANCE_1, worker_name: 'beta', name: 'beta', instance_id: 2, elapsed: 30 },
      ],
      definitions: [{ name: 'alpha' }, { name: 'beta' }],
    })

    await waitFor(() => expect(screen.getAllByTestId('worker-instance-row')).toHaveLength(3))
    const tplRows = screen.getAllByTestId('worker-template-row')
    expect(tplRows.map((r) => r.getAttribute('data-worker-name'))).toEqual(['alpha', 'beta'])
    // `beta` carries two instances, `alpha` one.
    const byName = screen.getAllByTestId('worker-instance-row').map((r) => r.getAttribute('data-worker-name'))
    expect(byName).toEqual(['alpha', 'beta', 'beta'])
  })
})
