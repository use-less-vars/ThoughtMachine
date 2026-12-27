// @vitest-environment jsdom
// --- GlobalCredentials.test.jsx ---
// Vault credential management: list (names + masks, never secrets), inline
// two-step delete, and the add-credential modal.

import React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import GlobalCredentials from '../GlobalCredentials'
import useWorkspaceStore from '../../store/workspaceStore'
import useStore from '../../store/useStore'
import useSessionTabsStore from '../../sessionTabsStore'

function jsonOk(data, status = 200) {
  return { ok: true, status, json: async () => data, text: async () => JSON.stringify(data) }
}

function jsonNotOk(data, status = 500) {
  return { ok: false, status, json: async () => data, text: async () => JSON.stringify(data) }
}

const DEFAULT_FALLBACK = { ok: true, status: 200, json: async () => ({}), text: async () => '' }

function stubFetchByUrl(routes, defaultResponse = DEFAULT_FALLBACK) {
  const calls = []
  const requests = []
  const fetchMock = vi.fn(async (input, init) => {
    const url = typeof input === 'string' ? input : String(input)
    calls.push(url)
    requests.push({ url, init: init || {} })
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
  return { fetchMock, calls, requests }
}

// The REAL served shape: GET /api/credentials is a bare array of name strings
// (web_ui/backend/global_routes.py).
const CRED_NAMES = ['github_token', 'openai_api_key']
// Tolerated only -- never what the backend returns.
const CREDS = [{ name: 'github_token' }, { name: 'openai_api_key' }]

function isGet(url, init) {
  return url === '/api/credentials' && (!init || !init.method || init.method === 'GET')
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

describe('GlobalCredentials', () => {
  it('shows the loading placeholder then fetches credentials', async () => {
    const { calls } = stubFetchByUrl([
      { match: (url, init) => isGet(url, init), value: jsonOk(CRED_NAMES) },
    ])
    const { container } = render(<GlobalCredentials />)
    expect(container.textContent).toContain('Loading credentials')
    await screen.findByText('github_token')
    expect(calls.some((u) => u.includes('/api/credentials'))).toBe(true)
  })

  it('renders names with masked secrets and never plaintext', async () => {
    stubFetchByUrl([{ match: (url, init) => isGet(url, init), value: jsonOk(CRED_NAMES) }])
    render(<GlobalCredentials />)
    await screen.findByText('github_token')
    expect(screen.getByText('openai_api_key')).toBeInTheDocument()
    expect(screen.getAllByText('\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022').length).toBe(2)
    expect(screen.queryByText(/sk-secret|abc123/)).toBeNull()
  })

  it('shows the empty state when no credentials exist', async () => {
    stubFetchByUrl([{ match: (url, init) => isGet(url, init), value: jsonOk([]) }])
    render(<GlobalCredentials />)
    expect(await screen.findByText('No credentials stored in the vault.')).toBeInTheDocument()
  })

  it('shows the empty state when the API returns no credential list', async () => {
    stubFetchByUrl([{ match: (url, init) => isGet(url, init), value: jsonOk({}) }])
    render(<GlobalCredentials />)
    expect(await screen.findByText('No credentials stored in the vault.')).toBeInTheDocument()
  })

  it('deletes a credential after inline confirmation', async () => {
    let remaining = CRED_NAMES
    const { requests } = stubFetchByUrl([
      { match: (url, init) => isGet(url, init), value: () => jsonOk(remaining) },
      {
        match: (url, init) => url === '/api/credentials/github_token' && init && init.method === 'DELETE',
        value: () => {
          remaining = remaining.filter((n) => n !== 'github_token')
          return jsonOk({ ok: true })
        },
      },
    ])
    render(<GlobalCredentials />)
    await screen.findByText('github_token')

    fireEvent.click(screen.getAllByRole('button', { name: 'Delete' })[0])
    expect(screen.getByRole('button', { name: 'Confirm' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }))
    await waitFor(() => expect(screen.queryByText('github_token')).toBeNull())
    expect(
      requests.some((r) => r.url === '/api/credentials/github_token' && r.init.method === 'DELETE')
    ).toBe(true)
    expect(screen.getByText('openai_api_key')).toBeInTheDocument()
  })

  it('Cancel aborts the delete flow', async () => {
    stubFetchByUrl([{ match: (url, init) => isGet(url, init), value: jsonOk(CRED_NAMES) }])
    render(<GlobalCredentials />)
    await screen.findByText('github_token')

    fireEvent.click(screen.getAllByRole('button', { name: 'Delete' })[0])
    expect(screen.getByRole('button', { name: 'Confirm' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('button', { name: 'Confirm' })).toBeNull()
    expect(screen.getByText('github_token')).toBeInTheDocument()
  })

  it('resets the confirm flow and keeps the row when deletion fails', async () => {
    const { requests } = stubFetchByUrl([
      { match: (url, init) => isGet(url, init), value: jsonOk(CRED_NAMES) },
      {
        match: (url, init) => url === '/api/credentials/github_token' && init && init.method === 'DELETE',
        value: jsonNotOk({ ok: false }),
      },
    ])
    render(<GlobalCredentials />)
    await screen.findByText('github_token')

    fireEvent.click(screen.getAllByRole('button', { name: 'Delete' })[0])
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }))
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Confirm' })).toBeNull())
    expect(
      requests.some((r) => r.url === '/api/credentials/github_token' && r.init.method === 'DELETE')
    ).toBe(true)
    // The row remains after the failed delete.
    expect(screen.getByText('github_token')).toBeInTheDocument()
  })

  it('requires name and secret before saving', async () => {
    stubFetchByUrl([{ match: (url, init) => isGet(url, init), value: jsonOk(CRED_NAMES) }])
    render(<GlobalCredentials />)
    await screen.findByText('github_token')

    fireEvent.click(screen.getByRole('button', { name: '+ Add Credential' }))
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText('Name and secret are required.')).toBeInTheDocument()
    expect(screen.getByRole('dialog', { name: 'Add credential' })).toBeInTheDocument()
  })

  it('adds a credential via the modal', async () => {
    const created = []
    stubFetchByUrl([
      {
        match: (url, init) => isGet(url, init),
        value: () => jsonOk(CRED_NAMES.concat(created.map((c) => c.name))),
      },
      {
        match: (url, init) => url === '/api/credentials' && init && init.method === 'POST',
        value: (url, init) => {
          created.push(JSON.parse(init.body))
          return jsonOk({ ok: true })
        },
      },
    ])
    render(<GlobalCredentials />)
    await screen.findByText('github_token')

    fireEvent.click(screen.getByRole('button', { name: '+ Add Credential' }))
    expect(screen.getByRole('dialog', { name: 'Add credential' })).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'stripe_key' } })
    fireEvent.change(screen.getByLabelText('Secret'), { target: { value: 'sk-live-xyz' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Add credential' })).toBeNull())
    await screen.findByText('stripe_key')
    // Locks the backend contract: POST /api/credentials requires {name, value}.
    expect(created).toEqual([{ name: 'stripe_key', value: 'sk-live-xyz' }])
    // The secret value never appears as text.
    expect(screen.queryByText(/sk-live-xyz/)).toBeNull()
  })

  it('shows an error when saving fails and keeps the modal open', async () => {
    stubFetchByUrl([
      { match: (url, init) => isGet(url, init), value: jsonOk(CRED_NAMES) },
      {
        match: (url, init) => url === '/api/credentials' && init && init.method === 'POST',
        value: jsonNotOk({ ok: false }),
      },
    ])
    render(<GlobalCredentials />)
    await screen.findByText('github_token')

    fireEvent.click(screen.getByRole('button', { name: '+ Add Credential' }))
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'stripe_key' } })
    fireEvent.change(screen.getByLabelText('Secret'), { target: { value: 'sk-live-xyz' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText('Failed to save credential.')).toBeInTheDocument()
    expect(screen.getByRole('dialog', { name: 'Add credential' })).toBeInTheDocument()
  })

  it('closes the add modal with Cancel', async () => {
    stubFetchByUrl([{ match: (url, init) => isGet(url, init), value: jsonOk(CRED_NAMES) }])
    render(<GlobalCredentials />)
    await screen.findByText('github_token')

    fireEvent.click(screen.getByRole('button', { name: '+ Add Credential' }))
    expect(screen.getByRole('dialog', { name: 'Add credential' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('dialog', { name: 'Add credential' })).toBeNull()
  })

  // The REAL backend body: ["ALPHA","BETA"].  Before the api-layer fix every
  // row rendered blank-named with a dead Delete button.
  it('renders both names from a bare string array (the served shape)', async () => {
    stubFetchByUrl([{ match: (url, init) => isGet(url, init), value: jsonOk(['ALPHA', 'BETA']) }])
    render(<GlobalCredentials />)
    expect(await screen.findByText('ALPHA')).toBeInTheDocument()
    expect(screen.getByText('BETA')).toBeInTheDocument()
    // A nameless row would leave Delete dead, so both rows must be deletable.
    expect(screen.getAllByRole('button', { name: 'Delete' })).toHaveLength(2)
  })

  it('deletes by name from a bare string array (DELETE /api/credentials/ALPHA)', async () => {
    let remaining = ['ALPHA', 'BETA']
    const { requests } = stubFetchByUrl([
      { match: (url, init) => isGet(url, init), value: () => jsonOk(remaining) },
      {
        match: (url, init) => url === '/api/credentials/ALPHA' && init && init.method === 'DELETE',
        value: () => {
          remaining = remaining.filter((n) => n !== 'ALPHA')
          return jsonOk({ ok: true })
        },
      },
    ])
    render(<GlobalCredentials />)
    await screen.findByText('ALPHA')

    fireEvent.click(screen.getAllByRole('button', { name: 'Delete' })[0])
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }))

    await waitFor(() => expect(screen.queryByText('ALPHA')).toBeNull())
    expect(
      requests.some((r) => r.url === '/api/credentials/ALPHA' && r.init.method === 'DELETE')
    ).toBe(true)
    expect(screen.getByText('BETA')).toBeInTheDocument()
  })

  // Tolerance only: the {credentials:[...]} wrapper is NOT what the backend
  // serves, but it must keep working.
  it('tolerates the {credentials:[...]} wrapper shape', async () => {
    stubFetchByUrl([{ match: (url, init) => isGet(url, init), value: jsonOk({ credentials: CREDS }) }])
    render(<GlobalCredentials />)
    expect(await screen.findByText('github_token')).toBeInTheDocument()
    expect(screen.getByText('openai_api_key')).toBeInTheDocument()
  })

  // ── "used by" join: the DECLARED DEFINITIONS that name a credential ────────
  // The served catalog rows carry `needs.credentials` (server.py
  // _with_resource_declaration, read from the solver definitions).
  const CATALOG = [
    { name: 'ee_solver', display_name: 'EE Solver', needs: { credentials: ['EE_KEY'] } },
    { name: 'solver_two', display_name: 'Solver Two', needs: { credentials: ['EE_KEY', 'OTHER'] } },
    { name: 'git', display_name: 'Git', needs: { credentials: [] } },
  ]
  const isCatalog = (url) => url === '/api/resource-catalog'

  it('names the definition(s) that declare a credential and says so when none does', async () => {
    stubFetchByUrl([
      { match: (url, init) => isGet(url, init), value: jsonOk(['EE_KEY', 'github_token']) },
      { match: (url) => isCatalog(url), value: jsonOk(CATALOG) },
    ])
    render(<GlobalCredentials />)
    expect(
      await screen.findByText('used by (declared in definitions): EE Solver, Solver Two')
    ).toBeInTheDocument()
    expect(screen.getByText('not declared in any definition')).toBeInTheDocument()
  })

  it('renders no join line at all when the catalog is unreadable', async () => {
    // The default stub answers {} for the catalog: not an array, so UNKNOWN.
    stubFetchByUrl([{ match: (url, init) => isGet(url, init), value: jsonOk(CRED_NAMES) }])
    render(<GlobalCredentials />)
    await screen.findByText('github_token')
    expect(screen.queryByText(/declared in/)).toBeNull()
    expect(screen.queryByText('not declared in any definition')).toBeNull()
  })

  it('treats the {items:[...]} wrapper as unreadable (never "declared nowhere")', async () => {
    stubFetchByUrl([
      { match: (url, init) => isGet(url, init), value: jsonOk(CRED_NAMES) },
      { match: (url) => isCatalog(url), value: jsonOk({ items: CATALOG }) },
    ])
    render(<GlobalCredentials />)
    await screen.findByText('github_token')
    expect(screen.queryByText(/declared in/)).toBeNull()
  })

  // ── rotation: the SAME modal, name locked, current value never required ───
  it('rotates a credential through the modal and reports the rotation', async () => {
    const posts = []
    stubFetchByUrl([
      { match: (url, init) => isGet(url, init), value: jsonOk(CRED_NAMES) },
      {
        match: (url, init) => url === '/api/credentials' && init && init.method === 'POST',
        value: (url, init) => {
          posts.push(JSON.parse(init.body))
          return jsonOk({ updated: true })
        },
      },
    ])
    render(<GlobalCredentials />)
    await screen.findByText('github_token')

    fireEvent.click(screen.getAllByRole('button', { name: 'Rotate' })[0])
    expect(screen.getByRole('dialog', { name: 'Rotate credential' })).toBeInTheDocument()
    expect(
      screen.getByText('Replaces the stored value. The current value is never shown and is not required.')
    ).toBeInTheDocument()
    // The name is LOCKED: shown, but not editable.
    expect(screen.getByLabelText('Name')).toHaveAttribute('readonly')
    expect(screen.getByLabelText('Name')).toHaveValue('github_token')

    fireEvent.change(screen.getByLabelText('Secret'), { target: { value: 'ghp-rotated' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    // Locks the backend contract: POST /api/credentials {name, value}.
    expect(posts).toEqual([{ name: 'github_token', value: 'ghp-rotated' }])
    expect(await screen.findByText('Credential rotated.')).toBeInTheDocument()
    expect(screen.queryByText(/ghp-rotated/)).toBeNull()
  })

  it('reports "Credential created." when the write created the credential', async () => {
    stubFetchByUrl([
      { match: (url, init) => isGet(url, init), value: jsonOk(CRED_NAMES) },
      {
        match: (url, init) => url === '/api/credentials' && init && init.method === 'POST',
        value: jsonOk({ created: true }),
      },
    ])
    render(<GlobalCredentials />)
    await screen.findByText('github_token')

    fireEvent.click(screen.getByRole('button', { name: '+ Add Credential' }))
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'stripe_key' } })
    fireEvent.change(screen.getByLabelText('Secret'), { target: { value: 'sk-live-xyz' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText('Credential created.')).toBeInTheDocument()
  })

  it('reports "Credential saved." when the 2xx body names neither created nor updated', async () => {
    stubFetchByUrl([
      { match: (url, init) => isGet(url, init), value: jsonOk(CRED_NAMES) },
      {
        match: (url, init) => url === '/api/credentials' && init && init.method === 'POST',
        value: jsonOk({ ok: true }),
      },
    ])
    render(<GlobalCredentials />)
    await screen.findByText('github_token')

    fireEvent.click(screen.getByRole('button', { name: '+ Add Credential' }))
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'stripe_key' } })
    fireEvent.change(screen.getByLabelText('Secret'), { target: { value: 'sk-live-xyz' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText('Credential saved.')).toBeInTheDocument()
  })

  it('requires a new secret before rotating', async () => {
    stubFetchByUrl([{ match: (url, init) => isGet(url, init), value: jsonOk(CRED_NAMES) }])
    render(<GlobalCredentials />)
    await screen.findByText('github_token')

    fireEvent.click(screen.getAllByRole('button', { name: 'Rotate' })[0])
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText('Name and secret are required.')).toBeInTheDocument()
    expect(screen.getByRole('dialog', { name: 'Rotate credential' })).toBeInTheDocument()
  })

  it('keeps the rotate modal open when the rotation fails', async () => {
    stubFetchByUrl([
      { match: (url, init) => isGet(url, init), value: jsonOk(CRED_NAMES) },
      {
        match: (url, init) => url === '/api/credentials' && init && init.method === 'POST',
        value: jsonNotOk({ ok: false }),
      },
    ])
    render(<GlobalCredentials />)
    await screen.findByText('github_token')

    fireEvent.click(screen.getAllByRole('button', { name: 'Rotate' })[0])
    fireEvent.change(screen.getByLabelText('Secret'), { target: { value: 'ghp-rotated' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText('Failed to save credential.')).toBeInTheDocument()
    expect(screen.getByRole('dialog', { name: 'Rotate credential' })).toBeInTheDocument()
  })

  it('closes the rotate modal with Cancel', async () => {
    stubFetchByUrl([{ match: (url, init) => isGet(url, init), value: jsonOk(CRED_NAMES) }])
    render(<GlobalCredentials />)
    await screen.findByText('github_token')

    fireEvent.click(screen.getAllByRole('button', { name: 'Rotate' })[0])
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  // The name shape the modal states is the BACKEND's rule (thoughtmachine/
  // validation.py CREDENTIAL_NAME_PATTERN): the add modal says it inline and
  // complains while typing.  ADVISORY ONLY -- submit() never blocks on it, so
  // nothing here asserts that a lower-case name is refused.
  it('the add modal states the UPPER_SNAKE_CASE name shape and complains about a name that is not one', async () => {
    stubFetchByUrl([{ match: (url, init) => isGet(url, init), value: jsonOk(CRED_NAMES) }])
    render(<GlobalCredentials />)
    await screen.findByText('github_token')

    fireEvent.click(screen.getByRole('button', { name: '+ Add Credential' }))
    // Empty name -> the default guidance.
    expect(screen.getByTestId('credential-name-hint')).toHaveTextContent(
      'UPPER_SNAKE_CASE, e.g. OPENAI_API_KEY'
    )

    fireEvent.change(screen.getByTestId('credential-name-input'), {
      target: { value: 'stripe_key' },
    })
    // A name that is not UPPER_SNAKE_CASE gets the complaint instead.
    expect(screen.getByTestId('credential-name-hint')).toHaveTextContent(
      /Name must be UPPER_SNAKE_CASE/
    )
  })

  // A refused save reports the backend's own 400 detail instead of collapsing
  // it to the flat fallback copy.
  it('a refused save shows the backend detail instead of the flat message', async () => {
    const DETAIL =
      'credential name must match ^[A-Z][A-Z0-9_]*$ (a usable environment variable name: it becomes the child env key verbatim)'
    stubFetchByUrl([
      { match: (url, init) => isGet(url, init), value: jsonOk(CRED_NAMES) },
      {
        match: (url, init) => url === '/api/credentials' && init && init.method === 'POST',
        value: jsonNotOk({ detail: DETAIL }, 400),
      },
    ])
    render(<GlobalCredentials />)
    await screen.findByText('github_token')

    fireEvent.click(screen.getByRole('button', { name: '+ Add Credential' }))
    fireEvent.change(screen.getByTestId('credential-name-input'), {
      target: { value: 'stripe_key' },
    })
    fireEvent.change(screen.getByLabelText('Secret'), { target: { value: 'sk-live-xyz' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    expect(await screen.findByTestId('credential-modal-error')).toHaveTextContent(DETAIL)
    expect(screen.queryByText('Failed to save credential.')).toBeNull()
    expect(screen.getByRole('dialog', { name: 'Add credential' })).toBeInTheDocument()
  })
})
