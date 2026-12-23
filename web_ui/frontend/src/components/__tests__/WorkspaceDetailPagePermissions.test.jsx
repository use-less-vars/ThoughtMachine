// @vitest-environment jsdom
/*
 * WorkspaceDetailPagePermissions.test.jsx — the Permissions & Resources tab of
 * the WorkspaceDetailPage (Layer 2) against a stubbed backend.
 *
 * Stubs GET /api/workspace/{id}/summary, PUT /api/workspace/{id}/permissions
 * and /api/vault/status (WorkspaceDetailPage mounts VaultHealthBanner) and
 * exercises the resource cards, dirty tracking, tool chips and the apply flow.
 *
 * The resource SET and display ORDER come from the SERVED permission
 * vocabulary (the permissionVocab mirror in the store, filled from
 * GET /api/permission-vocab), never from a local table, and each ceiling is a
 * real boolean SWITCH rather than a level dropdown.
 */
import React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, cleanup, waitFor, within } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import WorkspaceDetailPage from '../workspace/WorkspaceDetailPage'
import useStore from '../../store/useStore'

function jsonOk(data, status = 200) {
  return { ok: true, status, json: async () => data, text: async () => JSON.stringify(data) }
}
function jsonErr(data, status = 422) {
  return { ok: false, status, json: async () => data, text: async () => JSON.stringify(data) }
}
const DEFAULT_FALLBACK = { ok: true, status: 200, json: async () => ({}), text: async () => '' }

function stubFetchByUrl(routes, defaultResponse = DEFAULT_FALLBACK) {
  const fetchMock = vi.fn(async (url, options) => {
    const key = Object.keys(routes)
      .filter((k) => String(url).includes(k))
      .sort((a, b) => b.length - a.length)[0]
    if (!key) return defaultResponse
    const resp = routes[key]
    return typeof resp === 'function' ? resp(url, options) : resp
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

// VERBATIM copy of security/resource_catalog.py ENTRY_VOCAB (order = display
// order) + ENTRY_POLICIES, wrapped in the shape GET /api/permission-vocab
// really serves (the same fixture ConfigPanel.test.jsx uses):
//   { resource: { entries: [{name, label, ask_meaningful, display_only}],
//                 policies: [...], display_only: bool } }
// display_only is RESOURCE-level (not per entry) — true for the catalog rows
// ENTRY_VOCAB declares no grain for (tty, jtag).
const ENTRY_VOCAB = {
  git: {
    read: { label: 'read the repository (status, diff, log)', ask_meaningful: true },
    commit_on_feature_branches: { label: 'commit on a feature branch', ask_meaningful: true },
    commit_all_branches: { label: 'commit on any branch, protected ones included', ask_meaningful: true },
    push: { label: 'push to a remote', ask_meaningful: true },
  },
  filesystem: {
    read: { label: 'read files', ask_meaningful: true },
    write: { label: 'write files', ask_meaningful: true },
  },
  container: { use: { label: 'spawn and control containers', ask_meaningful: false } },
  network: { use: { label: 'use the network', ask_meaningful: true } },
  host_bash: { use: { label: 'run a shell command on the host', ask_meaningful: false } },
  ee_solver: { use: { label: 'start an EE solver job on the host', ask_meaningful: false } },
  mcp: {
    connect: { label: 'connect to an MCP server', ask_meaningful: true },
    call: { label: 'call an MCP tool', ask_meaningful: true },
  },
  ci: { read: { label: 'read CI runs', ask_meaningful: true } },
  credential: { use: { label: 'inject credential values', ask_meaningful: true } },
  visual: { view: { label: 'view and render artifacts', ask_meaningful: true } },
}

const ENTRY_POLICIES = ['deny', 'ask', 'allow']

function buildServedVocab() {
  const vocab = {}
  for (const [name, spec] of Object.entries(ENTRY_VOCAB)) {
    vocab[name] = {
      entries: Object.entries(spec).map(([entry, row]) => ({
        name: entry,
        label: String(row.label || ''),
        ask_meaningful: Boolean(row.ask_meaningful),
        display_only: false,
      })),
      policies: ENTRY_POLICIES.slice(),
      display_only: false,
    }
  }
  // Catalog rows the ENTRY_VOCAB declares no grain for.
  for (const name of ['tty', 'jtag']) {
    vocab[name] = { entries: [], policies: [], display_only: true }
  }
  return vocab
}

const TEST_PERMISSION_VOCAB = buildServedVocab()

// The permissions dict the editor PUTs for the untouched summary fixture: one
// REAL BOOLEAN per SERVED ceiling key, in served order (the display_only rows
// tty/jtag are never written). The served summary's legacy level tokens ('read',
// 'ask') never travel back — the PUT validator refuses a level token for a
// ceiling key and would 422 the whole Apply.
const EXPECTED_CEILINGS = {
  git: true,
  filesystem: true,
  container: false,
  network: true,
  host_bash: false,
  ee_solver: false,
  mcp: false,
  ci: false,
  credential: false,
  visual: false,
}

const CATALOG = [
  {
    name: 'git',
    display_name: 'Git',
    description: 'Version control access',
    permission_grain_set: ['banned', 'read', 'ask', 'write'],
    execution_mode: 'container',
    container_image: null,
    dockerfile_reference: null,
    tools: ['git_read', 'git_write'],
  },
  {
    name: 'filesystem',
    display_name: 'Filesystem',
    description: 'Filesystem access',
    permission_grain_set: ['banned', 'read', 'ask', 'write'],
    execution_mode: 'container',
    container_image: null,
    dockerfile_reference: null,
    tools: ['read_file', 'file_editor', 'apply_edits', 'file_search', 'glob'],
  },
  {
    name: 'container',
    display_name: 'Container',
    description: 'Container sandboxed code execution (Docker runtime)',
    permission_grain_set: ['banned', 'read', 'ask', 'write'],
    execution_mode: 'container',
    container_image: null,
    dockerfile_reference: null,
    tools: ['docker_code_runner', 'container_control'],
  },
  {
    name: 'host_bash',
    display_name: 'Host bash',
    description: 'Host shell execution',
    permission_grain_set: ['banned', 'read', 'ask', 'write'],
    execution_mode: 'host',
    container_image: null,
    dockerfile_reference: null,
    tools: ['host_bash'],
  },
  {
    name: 'tty',
    display_name: 'TTY',
    description: 'Terminal device access',
    permission_grain_set: ['banned', 'read', 'ask', 'write'],
    execution_mode: 'host',
    container_image: null,
    dockerfile_reference: null,
    tools: [],
  },
  {
    name: 'jtag',
    display_name: 'JTAG',
    description: 'Hardware debug access',
    permission_grain_set: ['banned', 'read', 'ask', 'write'],
    execution_mode: 'host',
    container_image: null,
    dockerfile_reference: null,
    tools: [],
  },
]

function makeSummary(overrides = {}) {
  return {
    workspace_id: 'ws-test-1',
    label: 'Code Development',
    root_path: '~/workspaces/ws-test-1',
    allow_host_resources: false,
    permissions: {
      git: 'read',
      filesystem: 'read',
      container: false,
      network: 'ask',
      mcp: 'banned',
      host_bash: 'banned',
    },
    resource_catalog: CATALOG,
    active_sessions: [],
    active_workers: [],
    containers_in_use: [],
    containers_listed: 0,
    dockerfile: null,
    worker_templates: [],
    tools: [],
    ...overrides,
  }
}

// Stub the summary + vault status and record PUT /permissions bodies.
function stubBackend(entry = makeSummary(), extra = {}) {
  const id = entry.workspace_id
  const putCalls = []
  const fetchMock = stubFetchByUrl({
    [`/api/workspace/${id}/summary`]: () => jsonOk({ ...entry, permissions: { ...entry.permissions } }),
    '/api/vault/status': () => jsonOk({ ok: true }),
    [`/api/workspace/${id}/permissions`]: (url, options) => {
      putCalls.push(options && options.body ? JSON.parse(options.body) : null)
      return jsonOk({ ok: true })
    },
    ...extra,
  })
  return { fetchMock, putCalls }
}

async function renderPermissionsTab() {
  const stub = stubBackend()
  render(<WorkspaceDetailPage workspaceId="ws-test-1" />)
  await screen.findByText('Code Development')
  fireEvent.click(screen.getByRole('tab', { name: 'Permissions & Resources' }))
  await screen.findByText('Resource permissions')
  return stub
}

function cardFor(displayName) {
  return within(screen.getByText(displayName).closest('.wdp-resource-card'))
}

beforeEach(() => {
  localStorage.clear()
  window.location.hash = ''
  // The vocab is a global store slice seeded from GET /api/permission-vocab;
  // without it the tab fails CLOSED (no cards at all).
  useStore.setState({ permissionVocab: TEST_PERMISSION_VOCAB })
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  // The permission-vocab mirror is a global store slice: clear it so a seeded
  // test never leaks its vocabulary into the next one.
  useStore.getState().reset()
})

describe('WorkspaceDetailPage \u2014 Permissions & Resources', () => {
  it('renders a switch card per SERVED vocab resource with the correct ceiling state', async () => {
    await renderPermissionsTab()
    // The resource SET and display ORDER come from the served permission
    // vocabulary: the 10 ceiling rows in served order, then the 2 display_only
    // rows (tty, jtag) as read-only cards.
    expect(document.querySelectorAll('.wdp-resource-card').length).toBe(12)
    expect(
      Array.from(document.querySelectorAll('.wdp-resource-card .wdp-resource-name')).map(
        (el) => el.textContent
      )
    ).toEqual([
      'Git',
      'Filesystem',
      'Container',
      'Network',
      'Host bash',
      'ee_solver',
      'MCP',
      'ci',
      'credential',
      'visual',
      'TTY',
      'JTAG',
    ])
    // Ceilings are SWITCHES now: no level dropdown anywhere on the tab, and
    // exactly one switch per non-display_only resource.
    expect(screen.queryAllByRole('combobox')).toHaveLength(0)
    expect(document.querySelectorAll('.wdp-resource-card .wdp-toggle')).toHaveLength(10)
    // Fallback metadata labels the ceiling keys the catalog does not describe.
    expect(screen.getByText('Network')).toBeInTheDocument()
    expect(screen.getByText('MCP')).toBeInTheDocument()
    // The persisted ceiling reads ON when it grants some authority (the boolean
    // true or a legacy level token) and OFF for a deny spelling / false /
    // absent value. git/filesystem/network are granted; the rest are OFF.
    const checked = (label) =>
      cardFor(label).getByRole('switch', { name: 'Toggle ' + label }).getAttribute('aria-checked')
    expect(checked('Git')).toBe('true')
    expect(checked('Filesystem')).toBe('true')
    expect(checked('Container')).toBe('false')
    expect(checked('Network')).toBe('true')
    expect(checked('Host bash')).toBe('false')
    expect(checked('MCP')).toBe('false')
    expect(checked('ee_solver')).toBe('false')
    expect(checked('ci')).toBe('false')
    expect(checked('credential')).toBe('false')
    expect(checked('visual')).toBe('false')
    // Off resources render Disabled + an Off switch; granted ones Enabled + On.
    expect(cardFor('Container').getByText('Disabled')).toBeInTheDocument()
    expect(cardFor('Container').getByText('Off')).toBeInTheDocument()
    expect(cardFor('Git').getByText('Enabled')).toBeInTheDocument()
    expect(cardFor('Git').getByText('On')).toBeInTheDocument()
    expect(screen.getAllByText('Enabled')).toHaveLength(3)
    expect(screen.getAllByText('Disabled')).toHaveLength(7)
    // Catalog rows carry their execution-context badge (git/filesystem/container
    // carry 'container'; host_bash/tty/jtag carry 'host'); the fallback-only
    // keys (network, mcp, ee_solver, ci, credential, visual) carry none.
    expect(screen.getAllByText('container')).toHaveLength(3)
    expect(screen.getAllByText('host')).toHaveLength(3)
    // Keys with no catalog row and no fallback metadata use the placeholder.
    expect(screen.getAllByText('No description provided.')).toHaveLength(4)
    // display_only rows (tty/jtag) have no grain and therefore no ceiling key:
    // the card makes no gating-status claim and offers no switch.
    for (const name of ['tty', 'jtag']) {
      const card = within(screen.getByTestId('perm-ceiling-readonly-' + name))
      expect(card.getByText('Not editable here.')).toBeInTheDocument()
      expect(card.queryByRole('switch')).toBeNull()
      expect(card.queryByText('Enabled')).toBeNull()
      expect(card.queryByText('Disabled')).toBeNull()
    }
  })

  it('applies a network ceiling change through its fallback card', async () => {
    const { putCalls } = await renderPermissionsTab()
    // network has no catalog row here: it renders from CEILING_METADATA_FALLBACK.
    // Its stored ceiling 'ask' is a legacy level token, so the switch reads ON;
    // flipping it writes the real boolean false.
    const networkSwitch = cardFor('Network').getByRole('switch', { name: 'Toggle Network' })
    expect(networkSwitch).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(networkSwitch)
    expect(networkSwitch).toHaveAttribute('aria-checked', 'false')
    expect(screen.getByText('Unsaved changes')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Apply Permissions' }))
    await screen.findAllByText('Permissions updated')
    expect(putCalls.length).toBe(1)
    expect(putCalls[0].permissions).toEqual({ ...EXPECTED_CEILINGS, network: false })
  })

  it('persists the container ceiling as a real boolean', async () => {
    const { putCalls } = await renderPermissionsTab()
    const containerToggle = cardFor('Container').getByRole('switch', {
      name: 'Toggle Container',
    })
    expect(containerToggle).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(containerToggle)
    expect(containerToggle).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByText('Unsaved changes')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Apply Permissions' }))
    await screen.findAllByText('Permissions updated')
    expect(putCalls.length).toBe(1)
    // The container ceiling leaves the editor as a real boolean, never a
    // 'banned'/'ask' string (the fixture's canonical default is false).
    expect(putCalls[0].permissions).toEqual({
      ...EXPECTED_CEILINGS,
      container: true,
    })
  })

  it('renders tools as chips and none for empty tool lists', async () => {
    await renderPermissionsTab()
    const gitCard = cardFor('Git')
    expect(gitCard.getByText('Tools:')).toBeInTheDocument()
    expect(gitCard.getByText('git_read')).toBeInTheDocument()
    expect(gitCard.getByText('git_write')).toBeInTheDocument()
    expect(cardFor('TTY').getByText('none')).toBeInTheDocument()
  })

  it('marks changes dirty and enables Apply when a permission changes', async () => {
    await renderPermissionsTab()
    const applyHeader = screen.getByRole('button', { name: 'Apply' })
    const applyTab = screen.getByRole('button', { name: 'Apply Permissions' })
    expect(applyHeader).toBeDisabled()
    expect(applyTab).toBeDisabled()
    fireEvent.click(cardFor('Git').getByRole('switch', { name: 'Toggle Git' }))
    expect(screen.getByText('Unsaved changes')).toBeInTheDocument()
    expect(applyHeader).toBeEnabled()
    expect(applyTab).toBeEnabled()
  })

  it('applies the full permission dict and shows a success message', async () => {
    const { putCalls } = await renderPermissionsTab()
    // git is granted ('read', so the switch reads ON); flipping it writes false.
    fireEvent.click(cardFor('Git').getByRole('switch', { name: 'Toggle Git' }))
    fireEvent.click(screen.getByRole('button', { name: 'Apply Permissions' }))
    await screen.findAllByText('Permissions updated')
    expect(putCalls.length).toBe(1)
    // Host toggle untouched \u2192 allow_host_resources must be OMITTED.
    expect(putCalls[0]).toEqual({
      permissions: { ...EXPECTED_CEILINGS, git: false },
    })
    // Draft is discarded once the refetch lands.
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Apply' })).toBeDisabled()
    })
  })

  it('sends allow_host_resources only when the host toggle changed', async () => {
    const { putCalls } = await renderPermissionsTab()
    fireEvent.click(screen.getByRole('switch', { name: 'Toggle host resource execution' }))
    await screen.findByText('Enable host resource execution?')
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }))
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }))
    await screen.findAllByText('Permissions updated')
    expect(putCalls.length).toBe(1)
    expect(putCalls[0].allow_host_resources).toBe(true)
    expect(putCalls[0].permissions).toEqual(EXPECTED_CEILINGS)
  })

  it('posts real booleans for untouched keys whose SAVED value is a legacy level token', async () => {
    // GET /permissions echoes the saved config un-normalised: git is 'read' and
    // network is 'ask'. Neither switch is touched here — the Apply is triggered
    // by the host toggle alone — yet BOTH keys must leave as real booleans,
    // never as the strings the summary served (the PUT validator refuses a
    // level token for a ceiling key and would 422 the whole Apply).
    const { putCalls } = await renderPermissionsTab()
    fireEvent.click(screen.getByRole('switch', { name: 'Toggle host resource execution' }))
    await screen.findByText('Enable host resource execution?')
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }))
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }))
    await screen.findAllByText('Permissions updated')
    expect(putCalls.length).toBe(1)
    expect(putCalls[0].permissions.git).toBe(true)
    expect(putCalls[0].permissions.network).toBe(true)
    expect(putCalls[0].permissions.filesystem).toBe(true)
    expect(putCalls[0].permissions.mcp).toBe(false)
    expect(putCalls[0].permissions).toEqual(EXPECTED_CEILINGS)
    // Every key that travels is a boolean, and no display_only key travels.
    for (const [key, value] of Object.entries(putCalls[0].permissions)) {
      expect(typeof value, key).toBe('boolean')
    }
    expect(putCalls[0].permissions).not.toHaveProperty('tty')
    expect(putCalls[0].permissions).not.toHaveProperty('jtag')
  })

  it('keeps the draft and shows the backend error when apply fails', async () => {
    const summary = makeSummary()
    stubFetchByUrl({
      [`/api/workspace/${summary.workspace_id}/summary`]: jsonOk(summary),
      '/api/vault/status': jsonOk({ ok: true }),
      [`/api/workspace/${summary.workspace_id}/permissions`]: jsonErr({
        detail: { errors: ['invalid permission level'] },
      }),
    })
    render(<WorkspaceDetailPage workspaceId={summary.workspace_id} />)
    await screen.findByText('Code Development')
    fireEvent.click(screen.getByRole('tab', { name: 'Permissions & Resources' }))
    await screen.findByText('Resource permissions')
    const gitSwitch = cardFor('Git').getByRole('switch', { name: 'Toggle Git' })
    expect(gitSwitch).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(gitSwitch)
    expect(gitSwitch).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(screen.getByRole('button', { name: 'Apply Permissions' }))
    await screen.findAllByText(/invalid permission level/)
    // Draft preserved on failure \u2014 the editor must not be reset.
    expect(cardFor('Git').getByRole('switch', { name: 'Toggle Git' })).toHaveAttribute(
      'aria-checked',
      'false'
    )
    expect(screen.getByRole('button', { name: 'Apply Permissions' })).toBeEnabled()
  })

  it('omits workspace_path when the workspace root is a tilde path', async () => {
    const createBodies = []
    stubBackend(makeSummary(), {
      '/api/session/list?workspace_id=ws-test-1': jsonOk([]),
      '/api/session/create': (url, init) => {
        createBodies.push(JSON.parse(init.body))
        return jsonOk({ session_id: 's-tilde-1', mode: 'engineer' })
      },
    })
    render(<WorkspaceDetailPage workspaceId="ws-test-1" />)
    await screen.findByText('Code Development')

    fireEvent.click(screen.getByRole('button', { name: '+ New Session' }))
    await screen.findByRole('dialog', { name: /^New session$/ })
    fireEvent.click(screen.getByRole('button', { name: 'Create Session' }))

    await waitFor(() => expect(createBodies.length).toBe(1))
    // '~/workspaces/ws-test-1' is not an absolute path, so workspace_path must
    // be omitted and the backend resolves the root on its own.
    expect(createBodies[0]).toEqual({ mode: 'engineer', workspace_id: 'ws-test-1' })
    expect(createBodies[0]).not.toHaveProperty('workspace_path')
  })
})
