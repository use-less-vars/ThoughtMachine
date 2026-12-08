// @vitest-environment jsdom
// --- WorkspaceSelector.test.jsx ---
// Global Management landing view: summary-driven sections, host risk tags,
// session navigation, vault health banner, credentials/resources rendering,
// refresh and the custom-workspace modal flow.

import React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, cleanup, waitFor, within } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import WorkspaceSelector from '../WorkspaceSelector'
import useWorkspaceStore from '../../store/workspaceStore'

vi.mock('../../globalApi', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    fetchVaultRepairStatus: vi.fn().mockResolvedValue(null),
    fetchVaultRepairApply: vi.fn().mockResolvedValue(null),
  }
})

function jsonOk(data, status = 200) {
  return { ok: true, status, json: async () => data, text: async () => JSON.stringify(data) }
}

function stubFetchByUrl(routes) {
  const calls = []
  const fetchMock = vi.fn(async (input, init) => {
    const url = typeof input === 'string' ? input : String(input)
    calls.push(url)
    const func = routes.find((r) => typeof r.match === 'function' && r.match(url, init))
    const str = routes
      .filter((r) => typeof r.match === 'string' && url.includes(r.match))
      .sort((a, b) => b.match.length - a.match.length)[0]
    const route = func || str
    if (!route) return { ok: true, status: 200, json: async () => ({}), text: async () => '' }
    const value = typeof route.value === 'function' ? route.value(url, init) : route.value
    return value
  })
  vi.stubGlobal('fetch', fetchMock)
  return { fetchMock, calls }
}

const SUMMARY = {
  workspaces: [
    {
      id: 'ws-a',
      label: 'Alpha Workspace',
      active_sessions_count: 2,
      total_workers: 3,
      last_active: '2026-08-01T10:00:00Z',
      status: 'running',
      allow_host_resources: true,
    },
    {
      id: 'ws-b',
      label: 'Beta Workspace',
      active_sessions_count: 0,
      total_workers: 0,
      last_active: null,
      status: 'idle',
      allow_host_resources: false,
    },
  ],
  active_sessions: [
    {
      session_id: 'sess-1',
      workspace_id: 'ws-a',
      name: 'Refactor Session',
      mode: 'engineer',
      worker_count: 2,
      started_at: '2026-08-30T12:00:00Z',
    },
    {
      session_id: 'sess-2',
      workspace_id: 'ws-b',
      name: 'Research Session',
      mode: 'research',
      worker_count: 1,
      started_at: '2026-08-29T08:00:00Z',
    },
  ],
  containers_in_use: [
    { name: 'alpha-ctr', type: 'free_use', workspace_id: 'ws-a', status: 'running' },
    { name: 'beta-ctr', type: 'resource', workspace_id: 'ws-b', status: 'stopped' },
  ],
  containers_listed: 2,
  providers: [],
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

const ROUTES = [
  { match: '/api/global/summary', value: jsonOk(SUMMARY) },
  { match: '/api/vault/status', value: jsonOk({ ok: true }) },
  { match: '/api/credentials', value: jsonOk({ credentials: [{ name: 'github_token' }, { name: 'openai_api_key' }] }) },
  { match: '/api/resource-catalog', value: jsonOk({ items: [RESOURCE] }) },
  { match: '/api/prompts', value: jsonOk([]) },
]

const MODAL_ROUTES = [
  ...ROUTES,
  { match: '/api/user-home', value: jsonOk({ home: '/home/test' }) },
  {
    match: (url) => url.startsWith('/api/browse'),
    value: (url) => {
      const p = new URL(url, 'http://x').searchParams.get('path')
      return jsonOk({ success: true, current_path: p, entries: p === '/home/test' ? [{ name: 'project-a', is_dir: true }] : [] })
    },
  },
  { match: '/api/workspace/resolve', value: jsonOk({ workspace_id: 'ws-custom', root: '/home/test/project-a' }) },
]

beforeEach(() => {
  localStorage.clear()
  window.location.hash = ''
  useWorkspaceStore.getState().reset()
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('WorkspaceSelector', () => {
  it('renders all global management sections and fetches the summary', async () => {
    const { calls } = stubFetchByUrl(ROUTES)
    render(<WorkspaceSelector />)

    await screen.findByRole('heading', { name: 'Alpha Workspace' })

    expect(screen.getByRole('heading', { name: 'Workspaces' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Active Sessions' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Active Containers' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Global Resources' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Global Credentials' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Global Sysprompts' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Providers' })).toBeInTheDocument()

    expect(calls.some((u) => u.includes('/api/global/summary'))).toBe(true)
  })

  it('shows host allow/forbid tags', async () => {
    stubFetchByUrl(ROUTES)
    const { container } = render(<WorkspaceSelector />)

    await screen.findByRole('heading', { name: 'Alpha Workspace' })

    expect(screen.getByText('Host: allowed')).toBeInTheDocument()
    expect(screen.getByText('Host: forbidden')).toBeInTheDocument()
    expect(container.querySelector('.ws-card .ws-risk.allow').textContent).toBe('Host: allowed')
    expect(container.querySelector('.ws-card .ws-risk.forbid').textContent).toBe('Host: forbidden')
  })

  it('navigates to a workspace when a card is clicked', async () => {
    stubFetchByUrl(ROUTES)
    render(<WorkspaceSelector />)

    await screen.findByRole('heading', { name: 'Alpha Workspace' })

    fireEvent.click(screen.getByRole('heading', { level: 4, name: 'Alpha Workspace' }).closest('.ws-card'))
    expect(window.location.hash).toBe('#/workspace/ws-a')
  })

  it('navigates to a session when a session row is clicked', async () => {
    stubFetchByUrl(ROUTES)
    render(<WorkspaceSelector />)

    await screen.findByText('Refactor Session')

    fireEvent.click(screen.getByRole('button', { name: /Refactor Session/ }))
    expect(window.location.hash).toBe('#/session/sess-1')
  })

  it('shows vault healthy banner', async () => {
    stubFetchByUrl(ROUTES)
    render(<WorkspaceSelector />)

    await screen.findByText('✓ Vault healthy')
  })

  it('masks credentials and renders resources', async () => {
    stubFetchByUrl(ROUTES)
    render(<WorkspaceSelector />)

    await screen.findByText('github_token')
    expect(screen.getByText('openai_api_key')).toBeInTheDocument()
    expect(screen.getAllByText('••••••••').length).toBe(2)
    expect(screen.queryByText(/sk-secret|abc123/)).toBeNull()

    await screen.findByText('npm cache')
    expect(screen.getByText('Shared npm cache')).toBeInTheDocument()
    expect(screen.getByText('Containerized')).toBeInTheDocument()
    expect(screen.getByText('Context: container')).toBeInTheDocument()
  })

  it('Refresh refetches the summary', async () => {
    const { calls } = stubFetchByUrl(ROUTES)
    render(<WorkspaceSelector />)

    await screen.findByRole('heading', { name: 'Alpha Workspace' })

    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }))
    await waitFor(() => expect(calls.filter((u) => u.includes('/api/global/summary')).length).toBe(2))
  })

  it('opens the custom workspace modal', async () => {
    stubFetchByUrl(MODAL_ROUTES)
    render(<WorkspaceSelector />)

    await screen.findByRole('heading', { name: 'Alpha Workspace' })

    fireEvent.click(screen.getByRole('button', { name: '+ New Workspace' }))
    expect(screen.getByRole('dialog', { name: 'Create custom workspace' })).toBeInTheDocument()
  })

  it('custom modal resolves a folder and navigates', async () => {
    stubFetchByUrl(MODAL_ROUTES)
    render(<WorkspaceSelector />)

    await screen.findByRole('heading', { name: 'Alpha Workspace' })

    fireEvent.click(screen.getByRole('button', { name: '+ New Workspace' }))
    await screen.findByText('Select This Folder')

    fireEvent.click(screen.getByText(/project-a/))
    await waitFor(() => expect(screen.getByText('Select This Folder')).toBeInTheDocument())

    fireEvent.click(screen.getByText('Select This Folder'))
    await waitFor(() => expect(window.location.hash).toBe('#/workspace/ws-custom'))
    expect(localStorage.getItem('thoughtmachine_last_workspace')).toBe('/home/test/project-a')
  })

  it('creates a session through the chooser when several workspaces exist', async () => {
    const createBodies = []
    stubFetchByUrl([
      ...ROUTES,
      { match: '/api/session/list?workspace_id=ws-b', value: jsonOk([]) },
      {
        match: '/api/session/create',
        value: (url, init) => {
          createBodies.push(JSON.parse(init.body))
          return jsonOk({ session_id: 's-x', mode: 'engineer' })
        },
      },
    ])
    render(<WorkspaceSelector />)
    await screen.findByRole('heading', { name: 'Alpha Workspace' })

    fireEvent.click(screen.getByRole('button', { name: '+ New Session' }))
    const chooser = screen.getByRole('dialog', { name: /choose workspace/ })
    expect(chooser).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('Workspace'), { target: { value: 'ws-b' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create Session' }))

    // The chooser closes and the real session modal opens targeted at ws-b.
    const modal = await screen.findByRole('dialog', { name: /^New session$/ })
    expect(screen.queryByRole('dialog', { name: /choose workspace/ })).toBeNull()
    expect(modal).toHaveTextContent('Beta Workspace')

    fireEvent.click(screen.getByRole('button', { name: 'Create Session' }))
    await waitFor(() => expect(createBodies.length).toBe(1))
    // ws objects in the summary carry no root; no name typed -> plain body.
    expect(createBodies[0]).toEqual({ mode: 'engineer', workspace_id: 'ws-b' })
    expect(await screen.findByText('Session created.')).toBeInTheDocument()
  })

  it('opens the session modal directly when exactly one workspace exists', async () => {
    stubFetchByUrl(
      ROUTES.map((r) =>
        r.match === '/api/global/summary'
          ? { match: r.match, value: jsonOk({ ...SUMMARY, workspaces: [SUMMARY.workspaces[0]] }) }
          : r
      ).concat([{ match: '/api/session/list?workspace_id=ws-a', value: jsonOk([]) }])
    )
    render(<WorkspaceSelector />)
    await screen.findByRole('heading', { name: 'Alpha Workspace' })

    fireEvent.click(screen.getByRole('button', { name: '+ New Session' }))
    const modal = await screen.findByRole('dialog', { name: /^New session$/ })
    expect(screen.queryByRole('dialog', { name: /choose workspace/ })).toBeNull()
    expect(modal).toHaveTextContent('Alpha Workspace')
  })

  it('hides the New Session button when there are no workspaces', async () => {
    stubFetchByUrl(
      ROUTES.map((r) =>
        r.match === '/api/global/summary'
          ? { match: r.match, value: jsonOk({ ...SUMMARY, workspaces: [], active_sessions: [] }) }
          : r
      )
    )
    render(<WorkspaceSelector />)
    await screen.findByText('No workspaces yet. Create one to get started.')
    expect(screen.queryByRole('button', { name: '+ New Session' })).toBeNull()
  })

  it('surfaces a notice when a prompt is selected from the library', async () => {
    stubFetchByUrl(
      ROUTES.map((r) =>
        r.match === '/api/prompts'
          ? { match: r.match, value: jsonOk([{ name: 'summarize', content: 'Summarize the text.' }]) }
          : r
      )
    )
    render(<WorkspaceSelector />)
    await screen.findByText('summarize')
    fireEvent.click(screen.getByText('summarize'))
    expect(screen.getByText('Prompt selected - open a session to apply it')).toBeInTheDocument()
  })

  it('saves a new provider through the REST provider API', async () => {
    const providerRoutes = [
      ...ROUTES,
      { match: '/api/providers', value: jsonOk([]) },
      {
        match: (url, init) =>
          url.includes('/api/providers') && (init?.method || 'GET').toUpperCase() === 'POST',
        value: jsonOk({ created: true, provider: { id: 'test-provider-1' } }),
      },
    ]
    const { fetchMock } = stubFetchByUrl(providerRoutes)
    render(<WorkspaceSelector />)

    await screen.findByRole('heading', { name: 'Alpha Workspace' })

    // Open the modal: this button label cannot collide with the modal's own
    // 'Manage Providers' header (that is a <strong>, not a button).
    fireEvent.click(screen.getByRole('button', { name: /Manage Providers/i }))

    // List view -> '+ Add Provider' opens the create form.
    fireEvent.click(await screen.findByRole('button', { name: /Add Provider/i }))

    fireEvent.change(screen.getByPlaceholderText('e.g., openai, my-custom-vllm'), {
      target: { value: 'test-provider-1' },
    })
    fireEvent.change(screen.getByPlaceholderText('e.g., OpenAI GPT-4, My Local vLLM'), {
      target: { value: 'Test Provider' },
    })
    fireEvent.change(screen.getByPlaceholderText('https://api.openai.com/v1'), {
      target: { value: 'https://example.test/v1' },
    })

    // The create form replaces the list, so the footer '+ Add Provider' is gone;
    // the only remaining 'Add Provider' button is the form's submit.
    fireEvent.click(screen.getByRole('button', { name: /^Add Provider$/ }))

    await waitFor(() => expect(fetchMock).toHaveBeenCalled())
    const postCalls = fetchMock.mock.calls
      .map(([input, init]) => ({
        url: typeof input === 'string' ? input : String(input),
        method: (init?.method || 'GET').toUpperCase(),
        body: init?.body,
      }))
      .filter((c) => c.method === 'POST' && c.url.endsWith('/api/providers'))

    expect(postCalls.length).toBe(1)
    const sent = JSON.parse(postCalls[0].body)
    expect(sent.id ?? sent.provider?.id).toBe('test-provider-1')
  })

  it('deletes a provider through the REST provider API', async () => {
    const providerRoutes = [
      ...ROUTES,
      { match: '/api/providers', value: jsonOk([{ id: 'x', label: 'X' }]) },
      {
        match: (url, init) =>
          url.includes('/api/providers/') && (init?.method || 'GET').toUpperCase() === 'DELETE',
        value: jsonOk({ deleted: true }),
      },
    ]
    const { fetchMock } = stubFetchByUrl(providerRoutes)
    render(<WorkspaceSelector />)

    await screen.findByRole('heading', { name: 'Alpha Workspace' })

    fireEvent.click(screen.getByRole('button', { name: /Manage Providers/i }))

    // Row 'Delete' (scoped by its title) swaps the list for the confirm overlay;
    // the overlay's own 'Delete' lives in the 'Delete Provider' panel.
    fireEvent.click(await screen.findByTitle('Delete provider'))
    const confirmPanel = screen.getByText('Delete Provider').parentElement
    fireEvent.click(within(confirmPanel).getByRole('button', { name: 'Delete' }))

    await waitFor(() => {
      const delCalls = fetchMock.mock.calls.filter(
        ([input, init]) =>
          (init?.method || 'GET').toUpperCase() === 'DELETE' &&
          (typeof input === 'string' ? input : String(input)).endsWith('/api/providers/x')
      )
      expect(delCalls.length).toBe(1)
    })
  })

  it('keeps full management and sets the store default through the activate API', async () => {
    const providerRoutes = [
      ...ROUTES,
      {
        match: '/api/providers',
        value: jsonOk([
          { id: 'p1', label: 'OpenAI', provider_type: 'openai', base_url: 'https://api.openai.com/v1' },
          { id: 'p2', label: 'Local vLLM', provider_type: 'openai_compatible', base_url: 'http://localhost:8000/v1' },
        ]),
      },
      {
        match: (url, init) =>
          url.includes('/api/providers/p2/activate') && (init?.method || 'GET').toUpperCase() === 'POST',
        value: jsonOk({ activated: true, provider: { id: 'p2' } }),
      },
    ]
    const { fetchMock } = stubFetchByUrl(providerRoutes)
    render(<WorkspaceSelector />)

    await screen.findByRole('heading', { name: 'Alpha Workspace' })

    fireEvent.click(screen.getByRole('button', { name: /Manage Providers/i }))

    // Global management is unchanged: full Add / Edit / Delete stays available.
    expect(await screen.findByRole('button', { name: /Add Provider/i })).toBeInTheDocument()
    expect(screen.getAllByTitle('Edit provider')).toHaveLength(2)
    expect(screen.getAllByTitle('Delete provider')).toHaveLength(2)

    fireEvent.click(screen.getByTestId('set-default-p2'))

    await waitFor(() => {
      const activateCalls = fetchMock.mock.calls.filter(
        ([input, init]) =>
          String(input).includes('/api/providers/p2/activate') &&
          (init?.method || 'GET').toUpperCase() === 'POST'
      )
      expect(activateCalls).toHaveLength(1)
    })

    // The dialog re-reads the list and now marks the new default.
    expect(await screen.findByTestId('provider-default-badge')).toHaveTextContent('Default')
    expect(screen.queryByTestId('set-default-p2')).toBeNull()
  })

  it('seeds the default marker from the summary without an activate round-trip', async () => {
    const providerRoutes = [
      ...ROUTES.map((r) =>
        r.match === '/api/global/summary'
          ? {
              match: r.match,
              value: jsonOk({
                ...SUMMARY,
                active_profile_id: 'p2',
                providers: [
                  { id: 'p1', label: 'OpenAI', provider_type: 'openai', base_url: 'https://api.openai.com/v1' },
                  { id: 'p2', label: 'Local vLLM', provider_type: 'openai_compatible', base_url: 'http://localhost:8000/v1' },
                ],
              }),
            }
          : r
      ),
      {
        match: '/api/providers',
        value: jsonOk([
          { id: 'p1', label: 'OpenAI', provider_type: 'openai', base_url: 'https://api.openai.com/v1' },
          { id: 'p2', label: 'Local vLLM', provider_type: 'openai_compatible', base_url: 'http://localhost:8000/v1' },
        ]),
      },
    ]
    const { fetchMock } = stubFetchByUrl(providerRoutes)
    render(<WorkspaceSelector />)

    await screen.findByRole('heading', { name: 'Alpha Workspace' })

    fireEvent.click(screen.getByRole('button', { name: /Manage Providers/i }))

    // Correct on the FIRST open: the summary's active_profile_id is authoritative.
    expect(
      within(await screen.findByTestId('provider-row-p2')).getByTestId('provider-default-badge')
    ).toHaveTextContent('Default')
    expect(screen.queryByTestId('set-default-p2')).toBeNull()
    expect(screen.getByTestId('set-default-p1')).toBeInTheDocument()

    // Reading the marker never mutates the store-wide default.
    const activateCalls = fetchMock.mock.calls.filter(([input]) => String(input).includes('/activate'))
    expect(activateCalls).toHaveLength(0)
  })

  it('alerts when the REST provider API rejects a save', async () => {
    const providerRoutes = [
      ...ROUTES,
      { match: '/api/providers', value: jsonOk([]) },
      {
        match: (url, init) =>
          url.includes('/api/providers') && (init?.method || 'GET').toUpperCase() === 'POST',
        value: { ok: false, status: 500, json: async () => ({}), text: async () => '' },
      },
    ]
    stubFetchByUrl(providerRoutes)
    render(<WorkspaceSelector />)

    await screen.findByRole('heading', { name: 'Alpha Workspace' })

    fireEvent.click(screen.getByRole('button', { name: /Manage Providers/i }))
    fireEvent.click(await screen.findByRole('button', { name: /Add Provider/i }))

    fireEvent.change(screen.getByPlaceholderText('e.g., openai, my-custom-vllm'), {
      target: { value: 'test-provider-1' },
    })
    fireEvent.change(screen.getByPlaceholderText('e.g., OpenAI GPT-4, My Local vLLM'), {
      target: { value: 'Test Provider' },
    })
    fireEvent.change(screen.getByPlaceholderText('https://api.openai.com/v1'), {
      target: { value: 'https://example.test/v1' },
    })

    fireEvent.click(screen.getByRole('button', { name: /^Add Provider$/ }))

    const alert = await screen.findByRole('alert')
    expect(alert.textContent).toBe('Could not save provider.')
  })

  it('alerts when the REST provider API rejects a delete', async () => {
    const providerRoutes = [
      ...ROUTES,
      { match: '/api/providers', value: jsonOk([{ id: 'x', label: 'X' }]) },
      {
        match: (url, init) =>
          url.includes('/api/providers/') && (init?.method || 'GET').toUpperCase() === 'DELETE',
        value: { ok: false, status: 500, json: async () => ({}), text: async () => '' },
      },
    ]
    stubFetchByUrl(providerRoutes)
    render(<WorkspaceSelector />)

    await screen.findByRole('heading', { name: 'Alpha Workspace' })

    fireEvent.click(screen.getByRole('button', { name: /Manage Providers/i }))
    fireEvent.click(await screen.findByTitle('Delete provider'))
    const confirmPanel = screen.getByText('Delete Provider').parentElement
    fireEvent.click(within(confirmPanel).getByRole('button', { name: 'Delete' }))

    const alert = await screen.findByRole('alert')
    expect(alert.textContent).toBe('Could not delete provider.')
  })

  // ── Provider credentials are WRITE-ONLY ───────────────────────────────────
  // The backend emits { ..., key_set, key_hint } and NEVER api_key. The edit
  // form must therefore not read a key back, must not round-trip one, and must
  // OMIT api_key from the request entirely when the operator leaves the field
  // blank (blank = "keep the stored key").
  const STORED_PROVIDER = {
    id: 'p-stored',
    label: 'Stored Provider',
    provider_type: 'openai',
    base_url: 'https://api.example.test/v1',
    default_model: 'gpt-4o',
    models: ['gpt-4o'],
    timeout: 120,
    key_set: true,
    key_hint: '...1234',
    // Present on purpose: even if a stale backend (or cache) leaked the key,
    // the UI must never read it — it may never reach the DOM or a request.
    api_key: 'sk-stored-secret-9999',
  }

  function storedProviderRoutes() {
    return [
      ...ROUTES,
      { match: '/api/providers', value: jsonOk([STORED_PROVIDER]) },
      {
        match: (url, init) =>
          url.includes('/api/providers') && (init?.method || 'GET').toUpperCase() === 'POST',
        value: jsonOk({ created: false, provider: { id: 'p-stored' } }),
      },
    ]
  }

  function providerPostBodies(fetchMock) {
    return fetchMock.mock.calls
      .map(([input, init]) => ({
        url: typeof input === 'string' ? input : String(input),
        method: (init?.method || 'GET').toUpperCase(),
        body: init?.body,
      }))
      .filter((c) => c.method === 'POST' && c.url.endsWith('/api/providers'))
  }

  async function openStoredProviderForEdit() {
    render(<WorkspaceSelector />)
    await screen.findByRole('heading', { name: 'Alpha Workspace' })
    fireEvent.click(screen.getByRole('button', { name: /Manage Providers/i }))
    fireEvent.click(await screen.findByTitle('Edit provider'))
  }

  it('editing a provider shows the saved-key hint and an EMPTY key field', async () => {
    stubFetchByUrl(storedProviderRoutes())
    await openStoredProviderForEdit()

    // The hint is the backend's own marker, rendered as text.
    const hint = await screen.findByTestId('provider-key-hint')
    expect(hint.textContent).toBe('Saved key: ...1234')

    // The field itself is empty and says what a blank submission means.
    const keyField = screen.getByLabelText('API Key')
    expect(keyField).toHaveValue('')
    expect(keyField).toHaveAttribute('placeholder', 'Leave blank to keep the saved key')
  })

  it('never renders a stored key anywhere in the DOM', async () => {
    stubFetchByUrl(storedProviderRoutes())
    await openStoredProviderForEdit()
    await screen.findByTestId('provider-key-hint')

    expect(screen.getByLabelText('API Key').value).not.toBe('sk-stored-secret-9999')
    expect(document.body.innerHTML).not.toContain('sk-stored-secret')
    expect(document.body.textContent).not.toContain('sk-stored-secret')
  })

  it('submitting a blank key sends a body with NO api_key property at all', async () => {
    const { fetchMock } = stubFetchByUrl(storedProviderRoutes())
    await openStoredProviderForEdit()

    const save = screen.getByRole('button', { name: /^Save Changes$/ })
    // A blank key is legitimate while editing: it must not block the save.
    expect(save).toBeEnabled()
    fireEvent.click(save)

    await waitFor(() => expect(providerPostBodies(fetchMock).length).toBe(1))
    const sent = JSON.parse(providerPostBodies(fetchMock)[0].body)
    expect(sent.provider.id).toBe('p-stored')
    expect(Object.prototype.hasOwnProperty.call(sent.provider, 'api_key')).toBe(false)
    expect(sent.provider).not.toHaveProperty('api_key')
  })

  it('saves a legacy-ALIAS profile without forcing a protocol change', async () => {
    // STORED_PROVIDER carries provider_type 'openai' — a legacy alias the
    // picker no longer lists. Round B blanked that value, which refused the
    // save entirely: rotating a key must not demand a protocol decision first.
    // The stored token rides through unchanged, and the backend stays the
    // authority on what it resolves to.
    const { fetchMock } = stubFetchByUrl(storedProviderRoutes())
    await openStoredProviderForEdit()

    expect(screen.getByLabelText('Protocol').value).toBe('openai')
    fireEvent.click(screen.getByRole('button', { name: /^Save Changes$/ }))

    await waitFor(() => expect(providerPostBodies(fetchMock).length).toBe(1))
    const sent = JSON.parse(providerPostBodies(fetchMock)[0].body)
    expect(sent.provider.provider_type).toBe('openai')
  })

  it('typing a key in this session includes it in the request', async () => {
    const { fetchMock } = stubFetchByUrl(storedProviderRoutes())
    await openStoredProviderForEdit()

    fireEvent.change(screen.getByLabelText('API Key'), {
      target: { value: 'sk-typed-in-session' },
    })
    fireEvent.click(screen.getByRole('button', { name: /^Save Changes$/ }))

    await waitFor(() => expect(providerPostBodies(fetchMock).length).toBe(1))
    const sent = JSON.parse(providerPostBodies(fetchMock)[0].body)
    expect(sent.provider.api_key).toBe('sk-typed-in-session')
  })

  it('clamps a long workspace label inside the card and keeps the full text in title', async () => {
    // workspace_registry derives the label from the folder basename and never
    // truncates it, so the card must clamp it in CSS. One unbroken 64-char
    // token is the worst case: it is the element's min-content width.
    const longLabel = 'x'.repeat(64)
    stubFetchByUrl(
      ROUTES.map((r) =>
        r.match === '/api/global/summary'
          ? {
              match: r.match,
              value: jsonOk({
                ...SUMMARY,
                workspaces: [{ ...SUMMARY.workspaces[0], label: longLabel }, SUMMARY.workspaces[1]],
              }),
            }
          : r
      )
    )
    const { container } = render(<WorkspaceSelector />)

    const title = await screen.findByRole('heading', { level: 4, name: longLabel })
    expect(title).toHaveClass('ws-card-title')
    // The heading is clipped, so the untruncated label must be reachable here.
    expect(title).toHaveAttribute('title', longLabel)
    // ...and the host badge sharing that flex row is still rendered.
    expect(container.querySelector('.ws-card .ws-risk.allow').textContent).toBe('Host: allowed')
  })
})
