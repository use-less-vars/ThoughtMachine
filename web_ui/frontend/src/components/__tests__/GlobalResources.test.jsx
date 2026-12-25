// @vitest-environment jsdom
// --- GlobalResources.test.jsx ---
// Shared resource catalog: card rendering, badges, optional fields and the
// disabled Edit action.

import React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import GlobalResources from '../GlobalResources'
import useWorkspaceStore from '../../store/workspaceStore'
import useStore from '../../store/useStore'
import useSessionTabsStore from '../../sessionTabsStore'

function jsonOk(data, status = 200) {
  return { ok: true, status, json: async () => data, text: async () => JSON.stringify(data) }
}

const DEFAULT_FALLBACK = { ok: true, status: 200, json: async () => ({}), text: async () => '' }

function stubFetchByUrl(routes, defaultResponse = DEFAULT_FALLBACK) {
  const calls = []
  const fetchMock = vi.fn(async (input, init) => {
    const url = typeof input === 'string' ? input : String(input)
    calls.push(url)
    const func = routes.find((r) => typeof r.match === 'function' && r.match(url, init))
    const str = routes
      .filter((r) => typeof r.match === 'string' && url.includes(r.match))
      .sort((a, b) => b.match.length - a.match.length)[0]
    const route = func || str
    if (!route) return defaultResponse
    const value = typeof route.value === 'function' ? route.value(url, init) : route.value
    return value
  })
  vi.stubGlobal('fetch', fetchMock)
  return { fetchMock, calls }
}

const RESOURCE = {
  id: 'npm_cache',
  display_name: 'npm cache',
  description: 'Shared npm cache',
  permission_grain_set: ['read', 'write'],
  execution_mode: 'container',
  tools: ['npm'],
  dockerfile_reference: 'cache.Dockerfile',
}

beforeEach(() => {
  localStorage.clear()
  window.location.hash = ''
  useWorkspaceStore.getState().reset()
  useStore.getState().reset()
  useSessionTabsStore.getState().reset()
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('GlobalResources', () => {
  it('shows the loading placeholder then renders catalog cards', async () => {
    const { calls } = stubFetchByUrl([
      { match: '/api/resource-catalog', value: jsonOk({ items: [RESOURCE] }) },
    ])
    const { container } = render(<GlobalResources />)
    expect(container.textContent).toContain('Loading resources')
    await screen.findByText('npm cache')
    expect(calls.some((u) => u.includes('/api/resource-catalog'))).toBe(true)

    expect(screen.getByText('Shared npm cache')).toBeInTheDocument()
    expect(screen.getByText('Containerized')).toBeInTheDocument()
    expect(screen.getByText('Context: container')).toBeInTheDocument()
    expect(screen.getByText('Tools: npm')).toBeInTheDocument()
    expect(screen.getByText('read')).toBeInTheDocument()
    expect(screen.getByText('write')).toBeInTheDocument()

    const edit = screen.getByRole('button', { name: 'Edit' })
    expect(edit).toBeDisabled()
    expect(edit).toHaveAttribute('title', 'Coming soon')
  })

  it('accepts a plain array catalog response', async () => {
    stubFetchByUrl([{ match: '/api/resource-catalog', value: jsonOk([RESOURCE]) }])
    render(<GlobalResources />)
    await screen.findByText('npm cache')
  })

  it('shows the empty state when no resources exist', async () => {
    stubFetchByUrl([{ match: '/api/resource-catalog', value: jsonOk([]) }])
    render(<GlobalResources />)
    expect(await screen.findByText('No resources available.')).toBeInTheDocument()
  })

  it('falls back to name and omits optional fields', async () => {
    stubFetchByUrl([
      { match: '/api/resource-catalog', value: jsonOk([{ name: 'plain-tool', description: 'A plain tool' }]) },
    ])
    render(<GlobalResources />)
    await screen.findByText('plain-tool')
    expect(screen.getByText('A plain tool')).toBeInTheDocument()
    expect(screen.queryByText('Containerized')).toBeNull()
    expect(screen.queryByText(/Context:/)).toBeNull()
    expect(screen.queryByText(/Tools:/)).toBeNull()
    expect(screen.queryByText('read')).toBeNull()
  })
})

// The catalog row carries its DERIVED `needs` (web_ui/backend/server.py:5086-5093):
// {credentials: [names]} on a real row, null on a display-only row (tty, jtag),
// and no `needs` key at all on a row the backend did not decorate.  The card
// renders one `needs credentials: ...` line and marks any declared name that is
// absent from GET /api/credentials -- but only when the vault list was READ.
const RESOURCE_WITH_NEEDS = {
  ...RESOURCE,
  needs: { credentials: ['ALPHA', 'BETA'] },
}

describe('GlobalResources — declared credential needs', () => {
  it('renders the needs line and marks a name missing from the vault', async () => {
    const { calls } = stubFetchByUrl([
      { match: '/api/resource-catalog', value: jsonOk([RESOURCE_WITH_NEEDS]) },
      { match: '/api/credentials', value: jsonOk(['ALPHA']) },
    ])
    render(<GlobalResources />)
    await screen.findByText('npm cache')

    expect(screen.getByText('needs credentials: ALPHA, BETA (not in vault)')).toBeInTheDocument()
    expect(calls.some((u) => u.includes('/api/credentials'))).toBe(true)
    // the needs line is an ordinary .gms-resource-line, in the card's idiom
    expect(screen.getByText('needs credentials: ALPHA, BETA (not in vault)')).toHaveClass(
      'gms-resource-line'
    )
  })

  it('renders the needs line with no markers when every name is in the vault', async () => {
    stubFetchByUrl([
      { match: '/api/resource-catalog', value: jsonOk([RESOURCE_WITH_NEEDS]) },
      { match: '/api/credentials', value: jsonOk(['ALPHA', 'BETA']) },
    ])
    const { container } = render(<GlobalResources />)
    await screen.findByText('npm cache')

    expect(screen.getByText('needs credentials: ALPHA, BETA')).toBeInTheDocument()
    expect(container.textContent).not.toContain('not in vault')
  })

  it('marks every declared name when the vault list is readable and empty', async () => {
    stubFetchByUrl([
      { match: '/api/resource-catalog', value: jsonOk([RESOURCE_WITH_NEEDS]) },
      { match: '/api/credentials', value: jsonOk([]) },
    ])
    render(<GlobalResources />)
    await screen.findByText('npm cache')

    expect(
      screen.getByText('needs credentials: ALPHA (not in vault), BETA (not in vault)')
    ).toBeInTheDocument()
  })

  it('claims nothing missing when the vault list request fails', async () => {
    stubFetchByUrl([
      { match: '/api/resource-catalog', value: jsonOk([RESOURCE_WITH_NEEDS]) },
      {
        match: '/api/credentials',
        value: { ok: false, status: 500, json: async () => ['ALPHA'], text: async () => '' },
      },
    ])
    const { container } = render(<GlobalResources />)
    await screen.findByText('npm cache')

    expect(screen.getByText('needs credentials: ALPHA, BETA')).toBeInTheDocument()
    expect(container.textContent).not.toContain('not in vault')
  })

  it('claims nothing missing when the vault payload is not a recognised list', async () => {
    stubFetchByUrl([
      { match: '/api/resource-catalog', value: jsonOk([RESOURCE_WITH_NEEDS]) },
      { match: '/api/credentials', value: jsonOk({ unexpected: true }) },
    ])
    const { container } = render(<GlobalResources />)
    await screen.findByText('npm cache')

    expect(screen.getByText('needs credentials: ALPHA, BETA')).toBeInTheDocument()
    expect(container.textContent).not.toContain('not in vault')
  })

  it('renders nothing extra when a resource declares no credential needs', async () => {
    stubFetchByUrl([
      {
        match: '/api/resource-catalog',
        value: jsonOk([
          { ...RESOURCE, needs: { credentials: [] } },
          { ...RESOURCE, id: 'tty', display_name: 'TTY', description: 'Interactive terminal sessions.', needs: null },
          { name: 'plain-tool', description: 'A plain tool' },
        ]),
      },
      { match: '/api/credentials', value: jsonOk(['ALPHA']) },
    ])
    const { container } = render(<GlobalResources />)
    await screen.findByText('TTY')

    expect(screen.queryByText(/needs credentials/)).toBeNull()
    expect(container.textContent).not.toContain('not in vault')
  })
})
