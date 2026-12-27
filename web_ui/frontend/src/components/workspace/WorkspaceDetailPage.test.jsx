// @vitest-environment jsdom
// --- WorkspaceDetailPage.test.jsx ---
// Tests for the workspace detail page (Layer 2 core): summary rendering,
// exact security-posture strings, the host-execution toggle + confirm modal,
// permission-ceiling editing, containers / workers / tools / credentials tabs,
// the placeholder tab and the no-dummy-data guarantee.
//
// Fetch is stubbed by substring route (longest key wins) — the same pattern
// used by the other component suites. The summary route returns a fresh copy
// per call so a refetch after Apply reflects server-persisted mutations.

import React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, cleanup, act, waitFor, within } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import WorkspaceDetailPage from './WorkspaceDetailPage'
import useStore from '../../store/useStore'

const WORKSPACE_ID = 'ws-1'

const POSTURE_SAFE =
  'Host resources are forbidden. This workspace can withstand interactions with untrusted content.'
const POSTURE_HOST =
  'Host resources allowed. This workspace is suitable only for trusted, supervised work.'
const HOST_ENABLE_WARNING =
  'This allows resources to run on the host. Only enable for trusted, supervised workspaces.'

// VERBATIM copy of security/resource_catalog.py ENTRY_VOCAB (order = display
// order) + ENTRY_POLICIES, wrapped in the shape GET /api/permission-vocab
// really serves (the same fixture ConfigPanel.test.jsx uses):
//   { resource: { entries: [{name, label, ask_meaningful, display_only}],
//                 policies: [...], display_only: bool } }
// display_only is RESOURCE-level (not per entry) — true for the catalog rows
// ENTRY_VOCAB declares no grain for (tty, jtag). The Permissions tab takes its
// resource SET and display ORDER from this object — never from a local table.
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

function jsonOk(data, status = 200) {
  return { ok: true, status, json: async () => data, text: async () => JSON.stringify(data) }
}

function jsonErr(detail, status = 500) {
  return {
    ok: false,
    status,
    json: async () => ({ detail }),
    text: async () => JSON.stringify({ detail }),
  }
}

const DEFAULT_FALLBACK = {
  ok: true,
  status: 200,
  json: async () => ({}),
  text: async () => '',
}

// Faithful logs-route stub: GET .../containers/{name}/logs returns a JSON body
// only ({container, success, stdout, stderr, duration}). A real HTTP Response
// exposes that payload through .text() as its serialized form, so .text()
// yields the JSON string, NOT the bare log text. A viewer that reverts to
// response.text() renders the envelope blob and the marker assertions fail.
function logsOk(stdout, container = 'research-runner') {
  const envelope = { container, success: true, stdout, stderr: '', duration: 0.01 }
  return {
    ok: true,
    status: 200,
    json: async () => envelope,
    text: async () => JSON.stringify(envelope),
  }
}

function stubFetchByUrl(routes, defaultResponse = DEFAULT_FALLBACK) {
  const fetchMock = vi.fn(async (url, init) => {
    const key = Object.keys(routes)
      .filter((k) => String(url).includes(k))
      .sort((a, b) => b.length - a.length)[0]
    if (!key) return defaultResponse
    const resp = routes[key]
    return typeof resp === 'function' ? resp(url, init) : resp
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

// Realistic summary fixture matching the backend GET /api/workspace/{id}/summary
// shape: {workspace_id, label, root_path, allow_host_resources, permissions,
// capabilities, dockerfile, active_workers, active_sessions,
// containers_in_use, containers_listed, tools, resource_catalog}.
function makeSummary(overrides = {}) {
  return {
    workspace_id: WORKSPACE_ID,
    label: 'Research Sandbox',
    root_path: '/home/jojo/workspaces/research',
    allow_host_resources: false,
    permissions: {
      git: 'read',
      filesystem: 'read',
      container: false,
      network: 'ask',
      mcp: 'banned',
      host_bash: 'banned',
    },
    capabilities: ['docker', 'network'],
    dockerfile: {
      path: '/home/jojo/workspaces/research/Dockerfile',
      content: 'FROM python:3.11\n',
    },
    active_workers: [
      { worker_name: 'worker-1', instance_id: 7, status: 'running', elapsed: 125.4 },
    ],
    active_sessions: [
      {
        session_id: 'sess-1',
        workspace_id: WORKSPACE_ID,
        name: 'Main',
        mode: 'sandbox',
        started_at: '2026-08-31T10:00:00Z',
      },
    ],
    containers_in_use: [
      {
        id: 'abc123',
        name: 'research-runner',
        type: 'resource',
        workspace_id: WORKSPACE_ID,
        status: 'running',
      },
    ],
    containers_listed: 1,
    tools: ['git', 'file_editor'],
    resource_catalog: [
      {
        name: 'git',
        display_name: 'Git',
        description: 'Version control access to repositories.',
        permission_grain_set: ['banned', 'read', 'ask', 'write'],
        execution_mode: 'container',
        container_image: null,
        dockerfile_reference: null,
        tools: ['git_read', 'git_write'],
      },
      {
        name: 'filesystem',
        display_name: 'Filesystem',
        description: 'Read and write access to workspace files.',
        permission_grain_set: ['banned', 'read', 'ask', 'write'],
        execution_mode: 'container',
        container_image: null,
        dockerfile_reference: null,
        tools: ['read_file', 'file_editor', 'apply_edits'],
      },
      {
        name: 'host_bash',
        display_name: 'Host shell',
        description: 'Execute commands directly on the host machine.',
        permission_grain_set: ['banned', 'read', 'ask', 'write'],
        execution_mode: 'host',
        container_image: null,
        dockerfile_reference: null,
        tools: ['host_bash'],
      },
    ],
    ...overrides,
  }
}

// Fresh copy per call so a refetch after Apply returns the mutated state.
function summaryRoute(summary) {
  return () => jsonOk({ ...summary, permissions: { ...summary.permissions } })
}

// Realistic GET /api/workspace/{id}/credential-references payload (see
// thoughtmachine/workspace_references.credential_references_report):
//   {workspace_id, references: [{name, status, resolved_from, imported_at,
//    reason?}], fail_closed_reason, resolved_at}
// `status` is 'resolved' | 'dangling'; `reason` is present only when dangling.
const CREDENTIAL_REFERENCES_URL = `/api/workspace/${WORKSPACE_ID}/credential-references`

function credentialReferencesPayload(overrides = {}) {
  return {
    workspace_id: WORKSPACE_ID,
    references: [],
    fail_closed_reason: null,
    resolved_at: '2026-09-01T12:00:00Z',
    ...overrides,
  }
}

// Realistic GET /api/workspace/{id}/provider-references payload (see
// thoughtmachine/workspace_references.provider_references_report):
//   {workspace_id, references: [{provider_id, status, label, imported_at,
//    reason?}], fail_closed_reason, resolved_at}
// `status` is 'resolved' | 'dangling'; `reason` is present only when dangling;
// `label` is the profile's public label and is null when dangling;
// `imported_at` is null on every row (the reused allowed_providers list holds
// ids only).
const PROVIDER_REFERENCES_URL = `/api/workspace/${WORKSPACE_ID}/provider-references`

function providerReferencesPayload(overrides = {}) {
  return {
    workspace_id: WORKSPACE_ID,
    references: [],
    fail_closed_reason: null,
    resolved_at: '2026-09-01T12:00:00Z',
    ...overrides,
  }
}

function routesFor(summary, extra = {}) {
  return {
    [`/api/workspace/${WORKSPACE_ID}/summary`]: summaryRoute(summary),
    '/api/tools': jsonOk({ tools: [] }),
    [CREDENTIAL_REFERENCES_URL]: jsonOk(credentialReferencesPayload()),
    [PROVIDER_REFERENCES_URL]: jsonOk(providerReferencesPayload()),
    ...extra,
  }
}

beforeEach(() => {
  localStorage.clear()
  window.location.hash = ''
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  // The permission-vocab mirror is a global store slice: clear it so a seeded
  // test never leaks its vocabulary into the next one.
  useStore.getState().reset()
})

describe('WorkspaceDetailPage', () => {
  it('renders the summary truth: label, workspace id, root path and the safe posture string', async () => {
    stubFetchByUrl(routesFor(makeSummary()))
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)

    expect(await screen.findByText('Research Sandbox')).toBeInTheDocument()
    expect(screen.getByText(WORKSPACE_ID)).toBeInTheDocument()
    expect(screen.getByText('/home/jojo/workspaces/research')).toBeInTheDocument()
    expect(screen.getByText(POSTURE_SAFE)).toBeInTheDocument()
    expect(screen.queryByText(POSTURE_HOST)).toBeNull()
    expect(screen.getByText('Host execution disabled')).toBeInTheDocument()
  })

  it('shows the host-allowed posture string when allow_host_resources is true', async () => {
    stubFetchByUrl(routesFor(makeSummary({ allow_host_resources: true })))
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)

    await screen.findByText('Research Sandbox')
    expect(screen.getByText(POSTURE_HOST)).toBeInTheDocument()
    expect(screen.queryByText(POSTURE_SAFE)).toBeNull()
    expect(screen.getByText('Host execution enabled')).toBeInTheDocument()
  })

  it('shows a loading state before the summary resolves, then the content', async () => {
    let release
    const gate = new Promise((resolve) => {
      release = resolve
    })
    const summary = makeSummary()
    stubFetchByUrl({
      [`/api/workspace/${WORKSPACE_ID}/summary`]: {
        ok: true,
        status: 200,
        json: async () => {
          await gate
          return summary
        },
        text: async () => JSON.stringify(summary),
      },
    })

    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    expect(screen.getByLabelText('Loading workspace')).toBeInTheDocument()
    expect(screen.queryByText('Research Sandbox')).toBeNull()

    await act(async () => {
      release()
    })
    expect(await screen.findByText('Research Sandbox')).toBeInTheDocument()
    expect(screen.queryByLabelText('Loading workspace')).toBeNull()
  })

  it('shows an error with a Retry button on summary fetch failure and recovers on retry', async () => {
    const routes = {
      [`/api/workspace/${WORKSPACE_ID}/summary`]: jsonErr('Backend exploded', 500),
    }
    const fetchMock = stubFetchByUrl(routes)
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)

    expect(await screen.findByText('Backend exploded')).toBeInTheDocument()
    const retry = screen.getByRole('button', { name: 'Retry' })

    routes['/api/workspace/' + WORKSPACE_ID + '/summary'] = jsonOk(makeSummary())
    fireEvent.click(retry)

    expect(await screen.findByText('Research Sandbox')).toBeInTheDocument()
    const summaryCalls = fetchMock.mock.calls.filter(([url]) =>
      String(url).includes('/api/workspace/' + WORKSPACE_ID + '/summary')
    )
    expect(summaryCalls.length).toBeGreaterThanOrEqual(2)
  })

  it('toggles host execution through the confirm modal and PUTs allow_host_resources', async () => {
    const summary = makeSummary()
    const putBodies = []
    stubFetchByUrl(
      routesFor(summary, {
        [`/api/workspace/${WORKSPACE_ID}/permissions`]: (url, init) => {
          putBodies.push(JSON.parse(init.body))
          return jsonOk({ ok: true })
        },
      })
    )
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')

    const toggle = screen.getByRole('switch', { name: 'Toggle host resource execution' })
    expect(toggle).toHaveAttribute('aria-checked', 'false')

    fireEvent.click(toggle)
    expect(screen.getByText('Enable host resource execution?')).toBeInTheDocument()
    expect(screen.getByText(HOST_ENABLE_WARNING)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }))
    expect(screen.queryByText('Enable host resource execution?')).toBeNull()
    expect(screen.getByRole('switch', { name: 'Toggle host resource execution' })).toHaveAttribute(
      'aria-checked',
      'true'
    )
    expect(screen.getByText('Unsaved changes')).toBeInTheDocument()

    // The server persisted the change; the refetch must reflect it.
    summary.allow_host_resources = true
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }))
    await waitFor(() => expect(putBodies.length).toBe(1))
    expect(putBodies[0]).toEqual({
      permissions: summary.permissions,
      allow_host_resources: true,
    })

    expect(await screen.findByText(POSTURE_HOST)).toBeInTheDocument()
    expect(screen.getByRole('switch', { name: 'Toggle host resource execution' })).toHaveAttribute(
      'aria-checked',
      'true'
    )
    expect(screen.getByText('Host execution enabled')).toBeInTheDocument()
    expect(screen.queryByText('Unsaved changes')).toBeNull()
  })

  it('keeps the host toggle pending and shows an inline error when the permission PUT fails', async () => {
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [`/api/workspace/${WORKSPACE_ID}/permissions`]: jsonErr('Permission denied', 403),
      })
    )
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')

    fireEvent.click(screen.getByRole('switch', { name: 'Toggle host resource execution' }))
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }))
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }))

    expect(await screen.findByText('Permission denied')).toBeInTheDocument()
    // The toggle keeps the pending value (On) even though the summary still says false.
    expect(screen.getByRole('switch', { name: 'Toggle host resource execution' })).toHaveAttribute(
      'aria-checked',
      'true'
    )
    expect(screen.getByText(POSTURE_SAFE)).toBeInTheDocument()
    expect(screen.getByText('Unsaved changes')).toBeInTheDocument()
  })

  it('renders a card per SERVED vocab resource and applies a flipped ceiling switch', async () => {
    // The resource SET and display ORDER come from the served permission
    // vocabulary (GET /api/permission-vocab), never from a local table.
    useStore.setState({ permissionVocab: TEST_PERMISSION_VOCAB })
    const summary = makeSummary()
    const putBodies = []
    stubFetchByUrl(
      routesFor(summary, {
        [`/api/workspace/${WORKSPACE_ID}/permissions`]: (url, init) => {
          putBodies.push(JSON.parse(init.body))
          return jsonOk({ ok: true })
        },
      })
    )
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')
    fireEvent.click(screen.getByRole('tab', { name: 'Permissions & Resources' }))

    // 12 cards in SERVED order: the 10 non display_only resources render as
    // switch cards and the 2 display_only rows (tty, jtag) as read-only cards
    // after them. There is NO dropdown anywhere — the ceiling is BINARY.
    expect(document.querySelectorAll('.wdp-resource-card').length).toBe(12)
    expect(screen.queryAllByRole('combobox')).toHaveLength(0)
    expect(
      Array.from(document.querySelectorAll('.wdp-resource-name')).map((el) => el.textContent)
    ).toEqual([
      'Git',
      'Filesystem',
      'Container',
      'Network',
      'Host shell',
      'ee_solver',
      'MCP',
      'ci',
      'credential',
      'visual',
      'tty',
      'jtag',
    ])
    // One switch per ceiling key — and NOTHING for the display_only rows.
    expect(document.querySelectorAll('.wdp-resource-card .wdp-toggle')).toHaveLength(10)
    for (const name of ['tty', 'jtag']) {
      const card = within(screen.getByTestId(`perm-ceiling-readonly-${name}`))
      expect(card.queryByRole('switch')).toBeNull()
      expect(card.getByText('Not editable here.')).toBeInTheDocument()
      // A display_only card makes no gating-status claim.
      expect(card.queryByText('Enabled')).toBeNull()
      expect(card.queryByText('Disabled')).toBeNull()
    }

    // Metadata: catalog rows supply label/description/context/tools, the keys
    // the catalog omits fall back to CEILING_METADATA_FALLBACK (network, mcp,
    // container here) and then to the raw resource name as the label.
    expect(screen.getByText('Version control access to repositories.')).toBeInTheDocument()
    expect(screen.getByText('Read and write access to workspace files.')).toBeInTheDocument()
    expect(screen.getByText('Execute commands directly on the host machine.')).toBeInTheDocument()
    expect(
      screen.getByText('Outbound network access from the execution context.')
    ).toBeInTheDocument()
    expect(screen.getByText('MCP server connections and tool access.')).toBeInTheDocument()
    expect(
      screen.getByText('Container-sandboxed code execution (Docker runtime).')
    ).toBeInTheDocument()
    // Execution-context badges exist only on catalog rows (3 of the 12 here).
    expect(screen.getAllByText('container')).toHaveLength(2)
    expect(screen.getAllByText('host')).toHaveLength(1)
    // Tools render as individual chips (not a comma-joined string).
    expect(screen.getByText('git_read')).toBeInTheDocument()
    expect(screen.getByText('git_write')).toBeInTheDocument()
    expect(screen.getByText('read_file')).toBeInTheDocument()
    expect(screen.getByText('file_editor')).toBeInTheDocument()
    expect(screen.getByText('apply_edits')).toBeInTheDocument()
    // A key neither the catalog nor the fallback table describes says so
    // rather than inventing a description (ee_solver, ci, credential, visual,
    // tty, jtag).
    expect(screen.getAllByText('No description provided.')).toHaveLength(6)

    // The switch reads the PERSISTED ceiling value: a deny spelling ('banned')
    // and an absent key are OFF, a granted legacy level ('read'/'ask') is ON,
    // and the boolean false is OFF.
    const checked = (name) =>
      screen.getByTestId(`perm-ceiling-${name}`).getAttribute('aria-checked')
    expect(checked('git')).toBe('true') // 'read'
    expect(checked('filesystem')).toBe('true') // 'read'
    expect(checked('container')).toBe('false') // boolean false
    expect(checked('network')).toBe('true') // 'ask'
    expect(checked('mcp')).toBe('false') // 'banned'
    expect(checked('host_bash')).toBe('false') // 'banned'
    // Absent from summary.permissions → OFF (fail-closed).
    expect(checked('ee_solver')).toBe('false')
    expect(checked('ci')).toBe('false')
    expect(checked('credential')).toBe('false')
    expect(checked('visual')).toBe('false')
    expect(screen.getAllByText('Enabled')).toHaveLength(3)
    expect(screen.getAllByText('Disabled')).toHaveLength(7)

    // Flipping a switch writes a REAL boolean: git was ON ('read'), so the
    // click turns it OFF (false) — that boolean, not a level, is what the PUT
    // carries.
    const gitSwitch = screen.getByTestId('perm-ceiling-git')
    fireEvent.click(gitSwitch)
    expect(gitSwitch).toHaveAttribute('aria-checked', 'false')
    expect(screen.getByText('Unsaved changes')).toBeInTheDocument()

    const applyButton = screen.getByRole('button', { name: 'Apply Permissions' })
    expect(applyButton).not.toBeDisabled()
    // Simulate the server persisting the flip so the refetch reflects it.
    summary.permissions.git = false
    fireEvent.click(applyButton)

    await waitFor(() => expect(putBodies.length).toBe(1))
    // allow_host_resources is sent ONLY when the host toggle changed; a pure
    // permission edit omits it (the backend treats an absent key as unchanged).
    // Every SERVED ceiling key travels as a REAL boolean — including the ones
    // the user never touched, whose SAVED values are legacy level tokens
    // ('read'/'ask') the PUT validator refuses.
    expect(putBodies[0]).toEqual({
      permissions: { ...EXPECTED_CEILINGS, git: false },
    })

    // After the refetch the switch still reads OFF and the draft is cleared.
    await waitFor(() =>
      expect(screen.getByTestId('perm-ceiling-git')).toHaveAttribute('aria-checked', 'false')
    )
    expect(screen.queryByText('Unsaved changes')).toBeNull()
  })

  it('renders worker blueprints and active workers in separated sections', async () => {
    stubFetchByUrl(routesFor(makeSummary()))
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')
    fireEvent.click(screen.getByRole('tab', { name: 'Workers' }))

    // The retired read-only "Worker Templates" card was superseded by the
    // editable WorkerBlueprintPanel (feature C.2). The fixture stubs no
    // blueprints route, so the panel settles into its empty state.
    expect(screen.getByText('Worker Blueprints')).toBeInTheDocument()
    expect(screen.getByText('Active Workers')).toBeInTheDocument()
    expect(await screen.findByTestId('worker-blueprint-panel')).toBeInTheDocument()
    expect(await screen.findByTestId('blueprint-empty')).toBeInTheDocument()

    expect(screen.getByText('worker-1')).toBeInTheDocument()
    expect(screen.getByText('#7')).toBeInTheDocument()
    expect(screen.getByText('running')).toBeInTheDocument()
    expect(screen.getByText('2m 5s')).toBeInTheDocument()
  })

  it('renders tools from /api/tools with disabled reasons and no false empty string', async () => {
    stubFetchByUrl(
      routesFor(makeSummary(), {
        '/api/tools': jsonOk({
          tools: [
            {
              name: 'host_bash',
              enabled: false,
              disabled_reason: 'requires allow_host_resources: true',
              permission_level: 'banned',
            },
            { name: 'git', enabled: true, disabled_reason: null, permission_level: 'write' },
          ],
        }),
      })
    )
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')
    fireEvent.click(screen.getByRole('tab', { name: 'Tools' }))

    expect(await screen.findByText('host_bash')).toBeInTheDocument()
    expect(screen.getByText('git')).toBeInTheDocument()
    expect(screen.getByText('requires allow_host_resources: true')).toBeInTheDocument()
    expect(screen.getByText('permission: banned')).toBeInTheDocument()
    // Both fixture tools carry a permission_level, so the ceiling note appears twice.
    expect(screen.getAllByText('Controlled by permission ceiling')).toHaveLength(2)
    expect(screen.getByText('Disabled')).toBeInTheDocument()
    expect(screen.getByText('Enabled')).toBeInTheDocument()
    // CRITICAL: no false empty-state string while tools exist.
    expect(screen.queryByText('No tools configured')).toBeNull()
    expect(screen.queryByText('No tools available.')).toBeNull()
  })

  it('shows an inline error and Retry in the tools tab when /api/tools fails', async () => {
    const routes = routesFor(makeSummary(), {
      '/api/tools': jsonErr('Tools service down', 503),
    })
    stubFetchByUrl(routes)
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')
    fireEvent.click(screen.getByRole('tab', { name: 'Tools' }))

    expect(await screen.findByText('Tools service down')).toBeInTheDocument()
    const retry = screen.getByRole('button', { name: 'Retry' })

    routes['/api/tools'] = jsonOk({
      tools: [{ name: 'git', enabled: true, disabled_reason: null, permission_level: null }],
    })
    fireEvent.click(retry)

    expect(await screen.findByText('git')).toBeInTheDocument()
    // The page did not crash: the summary header is still rendered.
    expect(screen.getByText('Research Sandbox')).toBeInTheDocument()
  })

  it('renders the dockerfile card and mounts the container list panel', async () => {
    stubFetchByUrl(routesFor(makeSummary()))
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')
    fireEvent.click(screen.getByRole('tab', { name: 'Containers' }))

    expect(screen.getByText('/home/jojo/workspaces/research/Dockerfile')).toBeInTheDocument()
    expect(screen.getByText('Dockerfile content available')).toBeInTheDocument()
    // The tab's container list is now the shared C.1 panel.
    expect(await screen.findByTestId('container-group-ephemeral')).toBeInTheDocument()
    // The minimal logs element still lists the summary container name.
    expect(screen.getByText('research-runner')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Logs' })).toBeInTheDocument()
  })

  it('shows the empty panel state and the null-dockerfile note', async () => {
    stubFetchByUrl(
      routesFor(
        makeSummary({
          containers_in_use: [],
          containers_listed: 0,
          dockerfile: { path: '/home/jojo/workspaces/research/Dockerfile', content: null },
        })
      )
    )
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')
    fireEvent.click(screen.getByRole('tab', { name: 'Containers' }))

    // The shared panel owns the empty state; the retired summary table is gone.
    expect(await screen.findByText('No ephemeral containers.')).toBeInTheDocument()
    expect(screen.queryByText('No active containers.')).toBeNull()
    expect(screen.getByText('No Dockerfile content recorded')).toBeInTheDocument()
    expect(screen.queryByText('Dockerfile content available')).toBeNull()
  })

  it('never renders hardcoded risk-score dummy data', async () => {
    stubFetchByUrl(routesFor(makeSummary()))
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')

    expect(screen.queryByText(/risk score/i)).toBeNull()
    expect(screen.queryByText(/critical/i)).toBeNull()
    // The page no longer carries its own back link; that affordance now lives
    // in the shared App-level <LayerNav> (not mounted in this standalone render).
    expect(screen.queryByRole('link', { name: /back to workspaces/i })).toBeNull()
  })

  it('shows the exact placeholder string in the Session Defaults tab', async () => {
    stubFetchByUrl(routesFor(makeSummary()))
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')

    fireEvent.click(screen.getByRole('tab', { name: 'Session Defaults' }))
    expect(screen.getByText('Session defaults will be configurable here soon.')).toBeInTheDocument()
    // Credentials is no longer a placeholder tab.
    expect(screen.queryByText('Workspace credential attachments coming soon.')).toBeNull()
  })

  it('renders the new detail page, not the old WorkspacePanel', async () => {
    stubFetchByUrl(routesFor(makeSummary()))
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')

    // The new page's key headings are present...
    expect(screen.getByText('Root path')).toBeInTheDocument()
    expect(screen.getByText('Security posture')).toBeInTheDocument()
    expect(screen.getAllByText('Host execution').length).toBeGreaterThanOrEqual(1)
    expect(screen.getByText('Active sessions')).toBeInTheDocument()
    expect(screen.getByText('Active containers')).toBeInTheDocument()
    // ...and the legacy panel's error chrome is not; the page no longer carries
    // its own back link — the shared App-level <LayerNav> owns the breadcrumb.
    expect(screen.queryByRole('link', { name: /back to workspaces/i })).toBeNull()
    expect(screen.queryByText('Workspace not found.')).toBeNull()
  })

  it('opens the New Session modal from the header button', async () => {
    stubFetchByUrl(
      routesFor(makeSummary(), {
        '/api/session/list?workspace_id=ws-1': jsonOk([]),
      })
    )
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')

    const newSessionBtn = screen.getByRole('button', { name: '+ New Session' })
    expect(newSessionBtn).toBeInTheDocument()
    expect(screen.queryByRole('dialog', { name: /^New session$/ })).toBeNull()

    fireEvent.click(newSessionBtn)
    expect(screen.getByRole('dialog', { name: /^New session$/ })).toBeInTheDocument()
    expect(screen.getByText('Sessions in this workspace')).toBeInTheDocument()
  })

  it('creates a session sending the absolute root path as workspace_path', async () => {
    const createBodies = []
    stubFetchByUrl(
      routesFor(makeSummary(), {
        '/api/session/list?workspace_id=ws-1': jsonOk([]),
        '/api/session/create': (url, init) => {
          createBodies.push(JSON.parse(init.body))
          return jsonOk({ session_id: 's-new-1', mode: 'engineer' })
        },
      })
    )
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')

    fireEvent.click(screen.getByRole('button', { name: '+ New Session' }))
    await screen.findByRole('dialog', { name: /^New session$/ })
    fireEvent.click(screen.getByRole('button', { name: 'Create Session' }))

    await waitFor(() => expect(createBodies.length).toBe(1))
    // The store has no list entry for ws-1, so the summary's absolute
    // root_path must be forwarded verbatim as workspace_path.
    expect(createBodies[0]).toEqual({
      mode: 'engineer',
      workspace_id: WORKSPACE_ID,
      workspace_path: '/home/jojo/workspaces/research',
    })
    expect(await screen.findByText('Session created.')).toBeInTheDocument()
  })

  it('closes the New Session modal via Cancel without creating a session', async () => {
    const createBodies = []
    stubFetchByUrl(
      routesFor(makeSummary(), {
        '/api/session/list?workspace_id=ws-1': jsonOk([]),
        '/api/session/create': (url, init) => {
          createBodies.push(JSON.parse(init.body))
          return jsonOk({ session_id: 's-cancel-1', mode: 'engineer' })
        },
      })
    )
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')

    fireEvent.click(screen.getByRole('button', { name: '+ New Session' }))
    expect(screen.getByRole('dialog', { name: /^New session$/ })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('dialog', { name: /^New session$/ })).toBeNull()
    expect(createBodies.length).toBe(0)
  })

  // --- Containers tab: shared panel + minimal logs element -----------------
  // The tab mounts the shared C.1 ContainerListPanel (the single UI container
  // list, reading GET /containers) and keeps a minimal read-only logs element
  // over the summary container names. The former read-only summary table that
  // projected the agent set is retired.

  it('mounts the container list panel with its three kind groups', async () => {
    stubFetchByUrl(routesFor(makeSummary()))
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')
    fireEvent.click(screen.getByRole('tab', { name: 'Containers' }))

    expect(await screen.findByTestId('container-group-ephemeral')).toBeInTheDocument()
    expect(screen.getByTestId('container-group-persistent')).toBeInTheDocument()
    expect(screen.getByTestId('container-group-resource')).toBeInTheDocument()
    // The retired read-only summary table no longer renders.
    expect(screen.queryByRole('columnheader', { name: 'Name' })).toBeNull()
  })

  it('renders a resource container from the live /containers route in the panel', async () => {
    stubFetchByUrl(
      routesFor(makeSummary(), {
        '/api/workspace/ws-1/containers': jsonOk({
          containers: [
            { id: 'ctr-res', name: 'research-runner', kind: 'resource', state: 'running' },
          ],
        }),
      })
    )
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')
    fireEvent.click(screen.getByRole('tab', { name: 'Containers' }))

    // The panel reads the UI set (GET /containers), which includes resource
    // containers -- the retired summary table projected the agent set instead.
    const row = await screen.findByTestId('container-row-ctr-res')
    expect(row).toHaveTextContent('research-runner')
    expect(screen.queryByText('Container detail')).toBeNull()
  })

  it('loads container logs on demand into a pre element with the read-only route', async () => {
    const logText = 'boot\nlistening on :8080\n'
    const fetchMock = stubFetchByUrl(
      routesFor(makeSummary(), {
        '/api/workspace/ws-1/containers/research-runner/logs': logsOk(logText),
      })
    )
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')
    fireEvent.click(screen.getByRole('tab', { name: 'Containers' }))

    fireEvent.click(screen.getByRole('button', { name: 'Logs' }))

    const pre = await screen.findByText(/listening on :8080/)
    expect(pre.tagName).toBe('PRE')
    // Rendered output is the decoded stdout, not the JSON envelope blob.
    expect(pre.textContent).toMatch(/listening on :8080/)
    expect(pre.textContent).not.toMatch(/"container"|"success"|"duration"/)
    const urls = fetchMock.mock.calls.map(([u]) => String(u))
    expect(
      urls.some((u) =>
        u.includes('/api/workspace/ws-1/containers/research-runner/logs?tail=200')
      )
    ).toBe(true)
  })

  it('shows an inline error when container logs fail to load', async () => {
    stubFetchByUrl(
      routesFor(makeSummary(), {
        '/api/workspace/ws-1/containers/research-runner/logs': jsonErr('no such container', 404),
      })
    )
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')
    fireEvent.click(screen.getByRole('tab', { name: 'Containers' }))

    fireEvent.click(screen.getByRole('button', { name: 'Logs' }))
    expect(await screen.findByText(/Failed to load logs/)).toBeInTheDocument()
  })

  it('mounts the container list panel and keeps the read-only logs toggle', async () => {
    stubFetchByUrl(routesFor(makeSummary()))
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')
    fireEvent.click(screen.getByRole('tab', { name: 'Containers' }))

    // The tab now hosts the shared C.1 panel; with an unstubbed /containers
    // route it settles into three empty groups (no lifecycle controls render
    // until the route returns containers).
    expect(await screen.findByTestId('container-group-ephemeral')).toBeInTheDocument()
    // The minimal logs element keeps the read-only logs affordance.
    expect(screen.getByRole('button', { name: 'Logs' })).toBeInTheDocument()
  })
})

// --- Container logs viewer extraction (integration) -------------------------
// The inline logs viewer was extracted into ContainerLogsViewer; the tab now
// delegates to it. These tests pin the accessible contract the tab exposes:
// a labelled logs region, the single long-log affordance (a tail-size select),
// a logs toggle whose accessible name still contains "Logs", and the exact
// backend error string.

describe('WorkspaceDetailPage \u2014 container logs viewer', () => {
  it('exposes an accessible logs region and a tail-size select after opening logs', async () => {
    stubFetchByUrl(
      routesFor(makeSummary(), {
        '/api/workspace/ws-1/containers/research-runner/logs': logsOk('boot\nlistening on :8080\n'),
      })
    )
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')
    fireEvent.click(screen.getByRole('tab', { name: 'Containers' }))

    // The logs toggle's accessible name still contains "Logs".
    fireEvent.click(screen.getByRole('button', { name: /Logs/ }))

    // A labelled region wraps the log output.
    const region = await screen.findByRole('region', { name: 'Container logs' })
    expect(region).toBeInTheDocument()
    const pre = screen.getByText(/listening on :8080/)
    expect(pre.tagName).toBe('PRE')

    // The single long-log affordance is the tail-size select.
    const select = screen.getByRole('combobox', { name: 'Log tail size' })
    expect(Array.from(select.options).map((o) => Number(o.value))).toEqual([
      200, 500, 1000, 2000,
    ])
  })

  it('refetches container logs with the newly chosen tail', async () => {
    const fetchMock = stubFetchByUrl(
      routesFor(makeSummary(), {
        '/api/workspace/ws-1/containers/research-runner/logs': logsOk('boot\nlistening on :8080\n'),
      })
    )
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')
    fireEvent.click(screen.getByRole('tab', { name: 'Containers' }))
    fireEvent.click(screen.getByRole('button', { name: /Logs/ }))

    const select = await screen.findByRole('combobox', { name: 'Log tail size' })
    fireEvent.change(select, { target: { value: '500' } })

    await waitFor(() => {
      const urls = fetchMock.mock.calls.map(([u]) => String(u))
      expect(
        urls.some((u) =>
          u.includes('/api/workspace/ws-1/containers/research-runner/logs?tail=500')
        )
      ).toBe(true)
    })
  })
})


// ── Rename the workspace label (PUT /api/workspace/{id}/label) ────────────────
//
// The route is LABEL-ONLY: the client PUTs `{ label }` and nothing else. A
// blank label is refused client-side (no request leaves the page), and whatever
// message the backend returns (422 / 404) is rendered VERBATIM — never
// re-worded by the page. A successful rename refreshes BOTH label surfaces:
// the summary (this page's title) plus the workspace list and global summary
// (the sidebar / header).
describe('WorkspaceDetailPage — rename workspace', () => {
  const labelUrl = `/api/workspace/${WORKSPACE_ID}/label`

  it('PUTs {label} to the label route, then shows the new title and refreshes both label surfaces', async () => {
    const state = { label: 'Research Sandbox' }
    const putCalls = []
    const fetchMock = stubFetchByUrl({
      [`/api/workspace/${WORKSPACE_ID}/summary`]: () =>
        jsonOk(makeSummary({ label: state.label })),
      [labelUrl]: (url, init) => {
        putCalls.push({ url, init })
        state.label = JSON.parse(init.body).label
        return jsonOk({ workspace_id: WORKSPACE_ID, label: state.label, root_path: '/tmp' })
      },
      '/api/tools': jsonOk({ tools: [] }),
    })

    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')

    fireEvent.click(screen.getByRole('button', { name: 'Rename' }))
    const input = screen.getByLabelText('Workspace label')
    expect(input).toHaveValue('Research Sandbox')

    fireEvent.change(input, { target: { value: '  Lab Two  ' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(putCalls).toHaveLength(1))
    const [{ url, init }] = putCalls
    expect(String(url)).toContain(labelUrl)
    expect(init.method).toBe('PUT')
    expect(init.headers).toEqual({ 'Content-Type': 'application/json' })
    // Label ONLY — no workspace id, no permissions in the body.
    expect(JSON.parse(init.body)).toEqual({ label: 'Lab Two' })

    // The editor closes and the refetched summary's label is the new title.
    expect(await screen.findByText('Lab Two')).toBeInTheDocument()
    expect(screen.queryByLabelText('Workspace label')).toBeNull()
    expect(screen.queryByText('Research Sandbox')).toBeNull()

    // Both other surfaces that render the label were refreshed.
    const urls = fetchMock.mock.calls.map(([u]) => String(u))
    expect(urls.some((u) => u.includes('/api/workspace/list'))).toBe(true)
    expect(urls.some((u) => u.includes('/api/global/summary'))).toBe(true)
  })

  it('refuses a blank label client-side: no PUT is sent at all', async () => {
    const fetchMock = stubFetchByUrl(routesFor(makeSummary()))
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')

    fireEvent.click(screen.getByRole('button', { name: 'Rename' }))
    fireEvent.change(screen.getByLabelText('Workspace label'), { target: { value: '   ' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    expect(await screen.findByText('label must not be empty')).toBeInTheDocument()
    const urls = fetchMock.mock.calls.map(([u]) => String(u))
    expect(urls.some((u) => u.includes('/label'))).toBe(false)
    // The editor stays open with the draft intact.
    expect(screen.getByLabelText('Workspace label')).toBeInTheDocument()
  })

  it('shows the 422 backend message verbatim and keeps the editor open with the draft intact', async () => {
    stubFetchByUrl({
      [`/api/workspace/${WORKSPACE_ID}/summary`]: summaryRoute(makeSummary()),
      [labelUrl]: {
        ok: false,
        status: 422,
        json: async () => ({ detail: { errors: ['label must not be empty'] } }),
        text: async () => JSON.stringify({ detail: { errors: ['label must not be empty'] } }),
      },
      '/api/tools': jsonOk({ tools: [] }),
    })
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')

    fireEvent.click(screen.getByRole('button', { name: 'Rename' }))
    fireEvent.change(screen.getByLabelText('Workspace label'), {
      target: { value: 'Existing Name' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    expect(await screen.findByText('label must not be empty')).toBeInTheDocument()
    // Not reset on failure: the typed draft is still there.
    expect(screen.getByLabelText('Workspace label')).toHaveValue('Existing Name')
    // The editor replaces the title while it is open; the failed rename left the
    // label untouched, so Cancel shows the original one again.
    expect(screen.queryByText('Research Sandbox')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.getByText('Research Sandbox')).toBeInTheDocument()
  })

  it('shows the 404 message verbatim', async () => {
    const NOT_FOUND = `Workspace '${WORKSPACE_ID}' not found`
    stubFetchByUrl({
      [`/api/workspace/${WORKSPACE_ID}/summary`]: summaryRoute(makeSummary()),
      [labelUrl]: {
        ok: false,
        status: 404,
        json: async () => ({ detail: NOT_FOUND }),
        text: async () => JSON.stringify({ detail: NOT_FOUND }),
      },
      '/api/tools': jsonOk({ tools: [] }),
    })
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')

    fireEvent.click(screen.getByRole('button', { name: 'Rename' }))
    fireEvent.change(screen.getByLabelText('Workspace label'), { target: { value: 'Lab Two' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    expect(await screen.findByText(NOT_FOUND)).toBeInTheDocument()
    expect(screen.queryByText('Lab Two')).toBeNull()
  })

  it('Cancel sends nothing and restores the title', async () => {
    const fetchMock = stubFetchByUrl(routesFor(makeSummary()))
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')

    fireEvent.click(screen.getByRole('button', { name: 'Rename' }))
    fireEvent.change(screen.getByLabelText('Workspace label'), { target: { value: 'Lab Two' } })
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))

    expect(screen.getByText('Research Sandbox')).toBeInTheDocument()
    expect(screen.queryByLabelText('Workspace label')).toBeNull()
    const urls = fetchMock.mock.calls.map(([u]) => String(u))
    expect(urls.some((u) => u.includes('/label'))).toBe(false)
    expect(urls.some((u) => u.includes('/api/workspace/list'))).toBe(false)
  })

  it('sends exactly one PUT while a save is in flight (Save disabled, re-entry guarded)', async () => {
    let resolvePut
    const putCalls = []
    stubFetchByUrl({
      [`/api/workspace/${WORKSPACE_ID}/summary`]: summaryRoute(makeSummary()),
      [labelUrl]: (url, init) => {
        putCalls.push({ url, init })
        return new Promise((resolve) => {
          resolvePut = resolve
        })
      },
      '/api/tools': jsonOk({ tools: [] }),
    })
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')

    fireEvent.click(screen.getByRole('button', { name: 'Rename' }))
    fireEvent.change(screen.getByLabelText('Workspace label'), { target: { value: 'Lab Two' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(putCalls).toHaveLength(1))
    const inFlight = screen.getByRole('button', { name: /Saving/ })
    expect(inFlight).toBeDisabled()
    fireEvent.click(inFlight)
    expect(putCalls).toHaveLength(1)

    await act(async () => {
      resolvePut(jsonOk({ workspace_id: WORKSPACE_ID, label: 'Lab Two', root_path: '/tmp' }))
    })
    await waitFor(() => expect(screen.queryByLabelText('Workspace label')).toBeNull())
    expect(putCalls).toHaveLength(1)
  })
})

describe('WorkspaceDetailPage \u2014 Credentials tab', () => {
  async function openCredentialsTab() {
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')
    fireEvent.click(screen.getByRole('tab', { name: 'Credentials' }))
  }

  it('reads the workspace credential-references route and lists resolved and dangling rows', async () => {
    const fetchMock = stubFetchByUrl(
      routesFor(makeSummary(), {
        [CREDENTIAL_REFERENCES_URL]: jsonOk(
          credentialReferencesPayload({
            references: [
              {
                name: 'github-token',
                status: 'resolved',
                resolved_from: 'workspace',
                imported_at: '2026-08-01T00:00:00Z',
              },
              {
                name: 'openai-key',
                status: 'resolved',
                resolved_from: 'global',
                imported_at: null,
              },
              {
                name: 'missing-key',
                status: 'dangling',
                resolved_from: null,
                imported_at: '2026-08-02T00:00:00Z',
                reason:
                  "credential 'missing-key' not found in the workspace or global credential store",
              },
            ],
          })
        ),
      })
    )
    await openCredentialsTab()

    expect(await screen.findByTestId('credential-reference-row-github-token')).toBeInTheDocument()
    expect(screen.getByTestId('credential-reference-status-github-token')).toHaveTextContent(
      'resolved'
    )
    expect(screen.getByTestId('credential-reference-from-github-token')).toHaveTextContent(
      'resolved from: workspace'
    )
    expect(screen.getByTestId('credential-reference-from-openai-key')).toHaveTextContent(
      'resolved from: global'
    )

    // The dangling row is LISTED, never filtered out, and carries the
    // backend's reason verbatim.
    expect(screen.getByTestId('credential-reference-row-missing-key')).toBeInTheDocument()
    expect(screen.getByTestId('credential-reference-status-missing-key')).toHaveTextContent(
      'dangling'
    )
    expect(screen.getByTestId('credential-reference-reason-missing-key')).toHaveTextContent(
      "credential 'missing-key' not found in the workspace or global credential store"
    )
    expect(screen.getByTestId('credential-reference-dangling-missing-key')).toBeInTheDocument()

    // imported_at is never rendered by this tab.
    expect(screen.queryByText(/2026-08-01T00:00:00Z/)).toBeNull()
    expect(screen.queryByText(/2026-08-02T00:00:00Z/)).toBeNull()

    // resolved_at is echoed; the request went to the workspace's own route.
    expect(screen.getByTestId('credentials-resolved-at')).toHaveTextContent(
      'resolved 2026-09-01T12:00:00Z'
    )
    expect(fetchMock.mock.calls.map(([u]) => String(u))).toContain(CREDENTIAL_REFERENCES_URL)
  })

  it('shows the loading note with zero rows while the fetch is in flight', async () => {
    let settle
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [CREDENTIAL_REFERENCES_URL]: () =>
          new Promise((resolve) => {
            settle = resolve
          }),
      })
    )
    await openCredentialsTab()

    expect(screen.getByTestId('credentials-loading')).toBeInTheDocument()
    expect(screen.queryByTestId(/^credential-reference-row-/)).toBeNull()
    expect(screen.queryByTestId('credentials-empty')).toBeNull()

    await act(async () => {
      settle(jsonOk(credentialReferencesPayload({ references: [] })))
    })
    expect(await screen.findByTestId('credentials-empty')).toBeInTheDocument()
  })

  it('renders the empty copy only for a successful response with an empty references array', async () => {
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [CREDENTIAL_REFERENCES_URL]: jsonOk(credentialReferencesPayload({ references: [] })),
      })
    )
    await openCredentialsTab()

    expect(
      await screen.findByText('This workspace references no credentials.')
    ).toBeInTheDocument()
    expect(screen.queryByTestId('credentials-fail-closed')).toBeNull()
    expect(screen.queryByTestId('credentials-error')).toBeNull()
  })

  it('echoes fail_closed_reason verbatim and never claims the workspace references nothing', async () => {
    const reason =
      'workspace config.json is unreadable, so the credential reference list cannot be resolved: Expecting value: line 1 column 1 (char 0)'
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [CREDENTIAL_REFERENCES_URL]: jsonOk(
          credentialReferencesPayload({ references: [], fail_closed_reason: reason })
        ),
      })
    )
    await openCredentialsTab()

    expect(await screen.findByTestId('credentials-fail-closed')).toHaveTextContent(reason)
    expect(screen.queryByText('This workspace references no credentials.')).toBeNull()
  })

  it('shows an alert carrying the backend message when the request fails', async () => {
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [CREDENTIAL_REFERENCES_URL]: jsonErr('workspace ws-1 not found', 404),
      })
    )
    await openCredentialsTab()

    const alert = await screen.findByTestId('credentials-error')
    expect(alert).toHaveAttribute('role', 'alert')
    expect(alert).toHaveTextContent('workspace ws-1 not found')
    expect(screen.queryByTestId('credentials-empty')).toBeNull()
  })

  it('treats a 2xx without a references array as a failed read, not an empty list', async () => {
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [CREDENTIAL_REFERENCES_URL]: jsonOk({ workspace_id: WORKSPACE_ID }),
      })
    )
    await openCredentialsTab()

    const error = await screen.findByTestId('credentials-error')
    expect(error).toHaveTextContent('no references array')
    expect(screen.queryByTestId('credentials-empty')).toBeNull()
  })
})

describe('WorkspaceDetailPage \u2014 Providers tab', () => {
  async function openProvidersTab() {
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')
    fireEvent.click(screen.getByRole('tab', { name: 'Providers' }))
  }

  it('reads the workspace provider-references route and lists resolved and dangling rows', async () => {
    const fetchMock = stubFetchByUrl(
      routesFor(makeSummary(), {
        [PROVIDER_REFERENCES_URL]: jsonOk(
          providerReferencesPayload({
            references: [
              {
                provider_id: 'openai',
                status: 'resolved',
                label: 'OpenAI',
                imported_at: null,
              },
              {
                provider_id: 'anthropic',
                status: 'resolved',
                label: 'Anthropic',
                imported_at: null,
              },
              {
                provider_id: 'ghost-provider',
                status: 'dangling',
                label: null,
                imported_at: null,
                reason: "provider 'ghost-provider' not found in the provider store",
              },
            ],
          })
        ),
      })
    )
    await openProvidersTab()

    expect(await screen.findByTestId('provider-reference-row-openai')).toBeInTheDocument()
    expect(screen.getByTestId('provider-reference-status-openai')).toHaveTextContent(
      'resolved'
    )
    expect(screen.getByTestId('provider-reference-label-openai')).toHaveTextContent(
      'label: OpenAI'
    )
    expect(screen.getByTestId('provider-reference-label-anthropic')).toHaveTextContent(
      'label: Anthropic'
    )
    // a resolved row carries no dangling copy
    expect(screen.queryByTestId('provider-reference-dangling-openai')).toBeNull()

    // The dangling row is LISTED, never filtered out, and carries the backend's
    // reason verbatim; it has no label to show.
    expect(screen.getByTestId('provider-reference-row-ghost-provider')).toBeInTheDocument()
    expect(screen.getByTestId('provider-reference-status-ghost-provider')).toHaveTextContent(
      'dangling'
    )
    expect(screen.getByTestId('provider-reference-reason-ghost-provider')).toHaveTextContent(
      "provider 'ghost-provider' not found in the provider store"
    )
    expect(screen.getByTestId('provider-reference-dangling-ghost-provider')).toBeInTheDocument()
    expect(screen.queryByTestId('provider-reference-label-ghost-provider')).toBeNull()

    // imported_at is never rendered by this tab.
    expect(screen.getByTestId('providers-tab').textContent).not.toContain('imported')

    // resolved_at is echoed; the request went to the workspace's own route.
    expect(screen.getByTestId('providers-resolved-at')).toHaveTextContent(
      'resolved 2026-09-01T12:00:00Z'
    )
    expect(fetchMock.mock.calls.map(([u]) => String(u))).toContain(PROVIDER_REFERENCES_URL)
  })

  it('shows the loading note with zero rows while the fetch is in flight', async () => {
    let settle
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [PROVIDER_REFERENCES_URL]: () =>
          new Promise((resolve) => {
            settle = resolve
          }),
      })
    )
    await openProvidersTab()

    expect(screen.getByTestId('providers-loading')).toBeInTheDocument()
    expect(screen.queryByTestId(/^provider-reference-row-/)).toBeNull()
    expect(screen.queryByTestId('providers-empty')).toBeNull()

    await act(async () => {
      settle(jsonOk(providerReferencesPayload({ references: [] })))
    })
    expect(await screen.findByTestId('providers-empty')).toBeInTheDocument()
  })

  it('renders the empty copy only for a successful response with an empty references array', async () => {
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [PROVIDER_REFERENCES_URL]: jsonOk(providerReferencesPayload({ references: [] })),
      })
    )
    await openProvidersTab()

    expect(
      await screen.findByText('This workspace references no providers.')
    ).toBeInTheDocument()
    expect(screen.queryByTestId('providers-fail-closed')).toBeNull()
    expect(screen.queryByTestId('providers-error')).toBeNull()
  })

  it('echoes fail_closed_reason verbatim and never claims the workspace references nothing', async () => {
    const reason =
      'workspace capabilities.json is unreadable, so the provider reference list cannot be resolved: Expecting value: line 1 column 1 (char 0)'
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [PROVIDER_REFERENCES_URL]: jsonOk(
          providerReferencesPayload({ references: [], fail_closed_reason: reason })
        ),
      })
    )
    await openProvidersTab()

    expect(await screen.findByTestId('providers-fail-closed')).toHaveTextContent(reason)
    expect(screen.queryByText('This workspace references no providers.')).toBeNull()
  })

  it('shows an alert carrying the backend message when the request fails', async () => {
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [PROVIDER_REFERENCES_URL]: jsonErr('workspace ws-1 not found', 404),
      })
    )
    await openProvidersTab()

    const alert = await screen.findByTestId('providers-error')
    expect(alert).toHaveAttribute('role', 'alert')
    expect(alert).toHaveTextContent('workspace ws-1 not found')
    expect(screen.queryByTestId('providers-empty')).toBeNull()
  })

  it('treats a 2xx without a references array as a failed read, not an empty list', async () => {
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [PROVIDER_REFERENCES_URL]: jsonOk({ workspace_id: WORKSPACE_ID }),
      })
    )
    await openProvidersTab()

    const error = await screen.findByTestId('providers-error')
    expect(error).toHaveTextContent('no references array')
    expect(screen.queryByTestId('providers-empty')).toBeNull()
  })
})

describe('WorkspaceDetailPage \u2014 credentials reference mutations', () => {
  async function openCredentialsTab() {
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')
    fireEvent.click(screen.getByRole('tab', { name: 'Credentials' }))
  }

  it('POSTs exactly {name} to the credential-references route and repaints from the returned report', async () => {
    const mutationCalls = []
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [CREDENTIAL_REFERENCES_URL]: (url, init) => {
          if (init && init.method === 'POST') {
            mutationCalls.push({ url, init })
            return jsonOk(
              credentialReferencesPayload({
                references: [
                  {
                    name: 'github-token',
                    status: 'resolved',
                    resolved_from: 'workspace',
                    imported_at: null,
                  },
                  {
                    name: 'db-password',
                    status: 'resolved',
                    resolved_from: 'workspace',
                    imported_at: null,
                  },
                ],
              })
            )
          }
          return jsonOk(
            credentialReferencesPayload({
              references: [
                {
                  name: 'github-token',
                  status: 'resolved',
                  resolved_from: 'workspace',
                  imported_at: null,
                },
              ],
            })
          )
        },
      })
    )
    await openCredentialsTab()

    expect(await screen.findByTestId('credential-reference-row-github-token')).toBeInTheDocument()
    // The GET report does not carry the new name yet.
    expect(screen.queryByTestId('credential-reference-row-db-password')).toBeNull()

    fireEvent.change(screen.getByTestId('credentials-add-input'), {
      target: { value: 'db-password' },
    })
    fireEvent.click(screen.getByTestId('credentials-add-button'))

    // The row appears only because the POST report listed it -- never optimistically.
    expect(await screen.findByTestId('credential-reference-row-db-password')).toBeInTheDocument()
    expect(screen.getByTestId('credential-reference-status-db-password')).toHaveTextContent(
      'resolved'
    )

    expect(mutationCalls.length).toBe(1)
    expect(mutationCalls[0].url).toBe(CREDENTIAL_REFERENCES_URL)
    expect(mutationCalls[0].init.method).toBe('POST')
    expect(JSON.parse(mutationCalls[0].init.body)).toEqual({ name: 'db-password' })
  })

  it('renders the 404 detail.errors message verbatim and keeps the rows and the typed value', async () => {
    const message = "credential reference 'db-password' is not declared in this workspace"
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [CREDENTIAL_REFERENCES_URL]: (url, init) => {
          if (init && init.method === 'POST') {
            return jsonErr({ errors: [{ code: 'credential_not_found', message }] }, 404)
          }
          return jsonOk(
            credentialReferencesPayload({
              references: [
                {
                  name: 'github-token',
                  status: 'resolved',
                  resolved_from: 'workspace',
                  imported_at: null,
                },
              ],
            })
          )
        },
      })
    )
    await openCredentialsTab()

    expect(await screen.findByTestId('credential-reference-row-github-token')).toBeInTheDocument()

    fireEvent.change(screen.getByTestId('credentials-add-input'), {
      target: { value: 'db-password' },
    })
    fireEvent.click(screen.getByTestId('credentials-add-button'))

    const alert = await screen.findByTestId('credentials-mutation-error')
    expect(alert).toHaveAttribute('role', 'alert')
    // The {code, message} entry is reduced to its message text, never stringified.
    expect(alert).toHaveTextContent(message)
    expect(alert.textContent).not.toContain('[object Object]')

    // The list is untouched: nothing was added or removed.
    expect(screen.getByTestId('credential-reference-row-github-token')).toBeInTheDocument()
    expect(screen.queryByTestId('credential-reference-row-db-password')).toBeNull()
    // The typed value stays so the user can retry.
    expect(screen.getByTestId('credentials-add-input')).toHaveValue('db-password')
  })

  it('DELETEs the row url with no body and repaints from the returned {workspace_id, removed, references}', async () => {
    const deleteCalls = []
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [`${CREDENTIAL_REFERENCES_URL}/db-password`]: (url, init) => {
          deleteCalls.push({ url, init })
          return jsonOk({
            workspace_id: WORKSPACE_ID,
            removed: 'db-password',
            references: [
              {
                name: 'github-token',
                status: 'resolved',
                resolved_from: 'workspace',
                imported_at: null,
              },
            ],
          })
        },
        [CREDENTIAL_REFERENCES_URL]: jsonOk(
          credentialReferencesPayload({
            references: [
              {
                name: 'github-token',
                status: 'resolved',
                resolved_from: 'workspace',
                imported_at: null,
              },
              {
                name: 'db-password',
                status: 'resolved',
                resolved_from: 'workspace',
                imported_at: null,
              },
            ],
          })
        ),
      })
    )
    await openCredentialsTab()

    expect(await screen.findByTestId('credential-reference-row-db-password')).toBeInTheDocument()
    expect(screen.getByTestId('credentials-resolved-at')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('credential-reference-remove-db-password'))

    await waitFor(() =>
      expect(screen.queryByTestId('credential-reference-remove-db-password')).toBeNull()
    )
    expect(screen.getByTestId('credential-reference-row-github-token')).toBeInTheDocument()
    // The DELETE body carries no resolved_at, so the resolved note is gone.
    expect(screen.queryByTestId('credentials-resolved-at')).toBeNull()

    expect(deleteCalls.length).toBe(1)
    expect(deleteCalls[0].url).toBe(`${CREDENTIAL_REFERENCES_URL}/db-password`)
    expect(deleteCalls[0].init.method).toBe('DELETE')
    expect(deleteCalls[0].init.body).toBeUndefined()
  })

  it('renders the DELETE 404 detail.errors message verbatim and keeps the row', async () => {
    const message = "credential reference 'db-password' is not declared in this workspace"
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [`${CREDENTIAL_REFERENCES_URL}/db-password`]: jsonErr(
          { errors: [{ code: 'credential_not_found', message }] },
          404
        ),
        [CREDENTIAL_REFERENCES_URL]: jsonOk(
          credentialReferencesPayload({
            references: [
              {
                name: 'db-password',
                status: 'resolved',
                resolved_from: 'workspace',
                imported_at: null,
              },
            ],
          })
        ),
      })
    )
    await openCredentialsTab()

    expect(await screen.findByTestId('credential-reference-row-db-password')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('credential-reference-remove-db-password'))

    const alert = await screen.findByTestId('credentials-mutation-error')
    expect(alert).toHaveTextContent(message)
    expect(alert.textContent).not.toContain('[object Object]')
    // The row survives a failed removal.
    expect(screen.getByTestId('credential-reference-row-db-password')).toBeInTheDocument()
    expect(screen.getByTestId('credential-reference-remove-db-password')).toBeInTheDocument()
    expect(screen.getByTestId('credential-reference-remove-db-password')).not.toBeDisabled()
  })

  it('disables the add button for a blank or whitespace-only name and issues no POST', async () => {
    const fetchMock = stubFetchByUrl(
      routesFor(makeSummary(), {
        [CREDENTIAL_REFERENCES_URL]: (url, init) => {
          if (init && init.method === 'POST') {
            return jsonOk(credentialReferencesPayload({ references: [] }))
          }
          return jsonOk(
            credentialReferencesPayload({
              references: [
                {
                  name: 'github-token',
                  status: 'resolved',
                  resolved_from: 'workspace',
                  imported_at: null,
                },
              ],
            })
          )
        },
      })
    )
    await openCredentialsTab()

    expect(await screen.findByTestId('credential-reference-row-github-token')).toBeInTheDocument()
    expect(screen.getByTestId('credentials-add-button')).toBeDisabled()

    fireEvent.change(screen.getByTestId('credentials-add-input'), {
      target: { value: '   ' },
    })
    expect(screen.getByTestId('credentials-add-button')).toBeDisabled()

    fireEvent.click(screen.getByTestId('credentials-add-button'))

    expect(fetchMock.mock.calls.some(([, init]) => init && init.method === 'POST')).toBe(false)
    expect(screen.queryByTestId('credentials-mutation-error')).toBeNull()
    expect(screen.queryByTestId('credentials-loading')).toBeNull()
  })

  it('locks every control while an add is in flight, then repaints on release with one POST', async () => {
    let release
    const gate = new Promise((resolve) => {
      release = resolve
    })
    const fetchMock = stubFetchByUrl(
      routesFor(makeSummary(), {
        [CREDENTIAL_REFERENCES_URL]: (url, init) => {
          if (init && init.method === 'POST') {
            return gate.then(() =>
              jsonOk(
                credentialReferencesPayload({
                  references: [
                    {
                      name: 'github-token',
                      status: 'resolved',
                      resolved_from: 'workspace',
                      imported_at: null,
                    },
                    {
                      name: 'db-password',
                      status: 'resolved',
                      resolved_from: 'workspace',
                      imported_at: null,
                    },
                  ],
                })
              )
            )
          }
          return jsonOk(
            credentialReferencesPayload({
              references: [
                {
                  name: 'github-token',
                  status: 'resolved',
                  resolved_from: 'workspace',
                  imported_at: null,
                },
              ],
            })
          )
        },
      })
    )
    await openCredentialsTab()

    expect(await screen.findByTestId('credential-reference-row-github-token')).toBeInTheDocument()

    fireEvent.change(screen.getByTestId('credentials-add-input'), {
      target: { value: 'db-password' },
    })
    fireEvent.click(screen.getByTestId('credentials-add-button'))

    // While the mutation is pending every write control is locked and the
    // list has not been touched optimistically.
    await waitFor(() => expect(screen.getByTestId('credentials-add-button')).toBeDisabled())
    expect(screen.getByTestId('credentials-add-button')).toHaveTextContent('Adding...')
    expect(screen.getByTestId('credential-reference-remove-github-token')).toBeDisabled()
    expect(screen.queryByTestId('credential-reference-row-db-password')).toBeNull()

    // A second click while pending is a no-op.
    fireEvent.click(screen.getByTestId('credentials-add-button'))
    fireEvent.click(screen.getByTestId('credential-reference-remove-github-token'))
    expect(
      fetchMock.mock.calls.filter(([, init]) => init && init.method === 'POST').length
    ).toBe(1)
    expect(
      fetchMock.mock.calls.filter(([, init]) => init && init.method === 'DELETE').length
    ).toBe(0)

    await act(async () => {
      release()
    })

    expect(await screen.findByTestId('credential-reference-row-db-password')).toBeInTheDocument()
    expect(
      fetchMock.mock.calls.filter(([, init]) => init && init.method === 'POST').length
    ).toBe(1)
    expect(screen.getByTestId('credential-reference-remove-github-token')).not.toBeDisabled()
  })
})

describe('WorkspaceDetailPage \u2014 providers reference mutations', () => {
  async function openProvidersTab() {
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')
    fireEvent.click(screen.getByRole('tab', { name: 'Providers' }))
  }

  it('POSTs exactly {provider_id} to the provider-references route and repaints from the returned report', async () => {
    const mutationCalls = []
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [PROVIDER_REFERENCES_URL]: (url, init) => {
          if (init && init.method === 'POST') {
            mutationCalls.push({ url, init })
            return jsonOk(
              providerReferencesPayload({
                references: [
                  {
                    provider_id: 'anthropic',
                    status: 'resolved',
                    label: 'Anthropic',
                    imported_at: null,
                  },
                  {
                    provider_id: 'openai',
                    status: 'resolved',
                    label: 'OpenAI',
                    imported_at: null,
                  },
                ],
              })
            )
          }
          return jsonOk(
            providerReferencesPayload({
              references: [
                {
                  provider_id: 'anthropic',
                  status: 'resolved',
                  label: 'Anthropic',
                  imported_at: null,
                },
              ],
            })
          )
        },
      })
    )
    await openProvidersTab()

    expect(await screen.findByTestId('provider-reference-row-anthropic')).toBeInTheDocument()
    // The GET report does not carry the new id yet.
    expect(screen.queryByTestId('provider-reference-row-openai')).toBeNull()

    fireEvent.change(screen.getByTestId('providers-add-input'), {
      target: { value: 'openai' },
    })
    fireEvent.click(screen.getByTestId('providers-add-button'))

    // The row appears only because the POST report listed it -- never optimistically.
    expect(await screen.findByTestId('provider-reference-row-openai')).toBeInTheDocument()
    expect(screen.getByTestId('provider-reference-status-openai')).toHaveTextContent('resolved')
    expect(screen.getByTestId('provider-reference-label-openai')).toHaveTextContent('label: OpenAI')

    expect(mutationCalls.length).toBe(1)
    expect(mutationCalls[0].url).toBe(PROVIDER_REFERENCES_URL)
    expect(mutationCalls[0].init.method).toBe('POST')
    expect(JSON.parse(mutationCalls[0].init.body)).toEqual({ provider_id: 'openai' })
  })

  it('renders the 404 detail.errors message verbatim and keeps the rows and the typed value', async () => {
    const message = "provider reference 'ghost-provider' is not declared in this workspace"
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [PROVIDER_REFERENCES_URL]: (url, init) => {
          if (init && init.method === 'POST') {
            return jsonErr({ errors: [{ code: 'provider_not_found', message }] }, 404)
          }
          return jsonOk(
            providerReferencesPayload({
              references: [
                {
                  provider_id: 'anthropic',
                  status: 'resolved',
                  label: 'Anthropic',
                  imported_at: null,
                },
              ],
            })
          )
        },
      })
    )
    await openProvidersTab()

    expect(await screen.findByTestId('provider-reference-row-anthropic')).toBeInTheDocument()

    fireEvent.change(screen.getByTestId('providers-add-input'), {
      target: { value: 'ghost-provider' },
    })
    fireEvent.click(screen.getByTestId('providers-add-button'))

    const alert = await screen.findByTestId('providers-mutation-error')
    expect(alert).toHaveAttribute('role', 'alert')
    // The {code, message} entry is reduced to its message text, never stringified.
    expect(alert).toHaveTextContent(message)
    expect(alert.textContent).not.toContain('[object Object]')

    // The list is untouched: nothing was added or removed.
    expect(screen.getByTestId('provider-reference-row-anthropic')).toBeInTheDocument()
    expect(screen.queryByTestId('provider-reference-row-ghost-provider')).toBeNull()
    // The typed value stays so the user can retry.
    expect(screen.getByTestId('providers-add-input')).toHaveValue('ghost-provider')
  })

  it('DELETEs the row url with no body and repaints from the returned {workspace_id, removed, references}', async () => {
    const deleteCalls = []
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [`${PROVIDER_REFERENCES_URL}/ghost-provider`]: (url, init) => {
          deleteCalls.push({ url, init })
          return jsonOk({
            workspace_id: WORKSPACE_ID,
            removed: 'ghost-provider',
            references: [
              {
                provider_id: 'anthropic',
                status: 'resolved',
                label: 'Anthropic',
                imported_at: null,
              },
            ],
          })
        },
        [PROVIDER_REFERENCES_URL]: jsonOk(
          providerReferencesPayload({
            references: [
              {
                provider_id: 'anthropic',
                status: 'resolved',
                label: 'Anthropic',
                imported_at: null,
              },
              {
                provider_id: 'ghost-provider',
                status: 'dangling',
                label: null,
                imported_at: null,
                reason: "provider 'ghost-provider' not found in the provider store",
              },
            ],
          })
        ),
      })
    )
    await openProvidersTab()

    expect(await screen.findByTestId('provider-reference-row-ghost-provider')).toBeInTheDocument()
    expect(screen.getByTestId('providers-resolved-at')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('provider-reference-remove-ghost-provider'))

    await waitFor(() =>
      expect(screen.queryByTestId('provider-reference-remove-ghost-provider')).toBeNull()
    )
    expect(screen.getByTestId('provider-reference-row-anthropic')).toBeInTheDocument()
    // The DELETE body carries no resolved_at, so the resolved note is gone.
    expect(screen.queryByTestId('providers-resolved-at')).toBeNull()

    expect(deleteCalls.length).toBe(1)
    expect(deleteCalls[0].url).toBe(`${PROVIDER_REFERENCES_URL}/ghost-provider`)
    expect(deleteCalls[0].init.method).toBe('DELETE')
    expect(deleteCalls[0].init.body).toBeUndefined()
  })

  it('renders the DELETE 404 detail.errors message verbatim and keeps the row', async () => {
    const message = "provider reference 'ghost-provider' is not declared in this workspace"
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [`${PROVIDER_REFERENCES_URL}/ghost-provider`]: jsonErr(
          { errors: [{ code: 'provider_not_found', message }] },
          404
        ),
        [PROVIDER_REFERENCES_URL]: jsonOk(
          providerReferencesPayload({
            references: [
              {
                provider_id: 'ghost-provider',
                status: 'dangling',
                label: null,
                imported_at: null,
                reason: "provider 'ghost-provider' not found in the provider store",
              },
            ],
          })
        ),
      })
    )
    await openProvidersTab()

    expect(await screen.findByTestId('provider-reference-row-ghost-provider')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('provider-reference-remove-ghost-provider'))

    const alert = await screen.findByTestId('providers-mutation-error')
    expect(alert).toHaveTextContent(message)
    expect(alert.textContent).not.toContain('[object Object]')
    // The row survives a failed removal.
    expect(screen.getByTestId('provider-reference-row-ghost-provider')).toBeInTheDocument()
    expect(screen.getByTestId('provider-reference-remove-ghost-provider')).not.toBeDisabled()
  })

  it('disables the add button for a blank or whitespace-only id and issues no POST', async () => {
    const fetchMock = stubFetchByUrl(
      routesFor(makeSummary(), {
        [PROVIDER_REFERENCES_URL]: (url, init) => {
          if (init && init.method === 'POST') {
            return jsonOk(providerReferencesPayload({ references: [] }))
          }
          return jsonOk(
            providerReferencesPayload({
              references: [
                {
                  provider_id: 'anthropic',
                  status: 'resolved',
                  label: 'Anthropic',
                  imported_at: null,
                },
              ],
            })
          )
        },
      })
    )
    await openProvidersTab()

    expect(await screen.findByTestId('provider-reference-row-anthropic')).toBeInTheDocument()
    expect(screen.getByTestId('providers-add-button')).toBeDisabled()

    fireEvent.change(screen.getByTestId('providers-add-input'), { target: { value: '   ' } })
    expect(screen.getByTestId('providers-add-button')).toBeDisabled()

    fireEvent.click(screen.getByTestId('providers-add-button'))

    expect(fetchMock.mock.calls.some(([, init]) => init && init.method === 'POST')).toBe(false)
    expect(screen.queryByTestId('providers-mutation-error')).toBeNull()
    expect(screen.queryByTestId('providers-loading')).toBeNull()
  })

  it('locks every control while an add is in flight, then repaints on release with one POST', async () => {
    let release
    const gate = new Promise((resolve) => {
      release = resolve
    })
    const fetchMock = stubFetchByUrl(
      routesFor(makeSummary(), {
        [PROVIDER_REFERENCES_URL]: (url, init) => {
          if (init && init.method === 'POST') {
            return gate.then(() =>
              jsonOk(
                providerReferencesPayload({
                  references: [
                    {
                      provider_id: 'anthropic',
                      status: 'resolved',
                      label: 'Anthropic',
                      imported_at: null,
                    },
                    {
                      provider_id: 'openai',
                      status: 'resolved',
                      label: 'OpenAI',
                      imported_at: null,
                    },
                  ],
                })
              )
            )
          }
          return jsonOk(
            providerReferencesPayload({
              references: [
                {
                  provider_id: 'anthropic',
                  status: 'resolved',
                  label: 'Anthropic',
                  imported_at: null,
                },
              ],
            })
          )
        },
      })
    )
    await openProvidersTab()

    expect(await screen.findByTestId('provider-reference-row-anthropic')).toBeInTheDocument()

    fireEvent.change(screen.getByTestId('providers-add-input'), {
      target: { value: 'openai' },
    })
    fireEvent.click(screen.getByTestId('providers-add-button'))

    // While the mutation is pending every write control is locked and the
    // list has not been touched optimistically.
    await waitFor(() => expect(screen.getByTestId('providers-add-button')).toBeDisabled())
    expect(screen.getByTestId('providers-add-button')).toHaveTextContent('Adding...')
    expect(screen.getByTestId('provider-reference-remove-anthropic')).toBeDisabled()
    expect(screen.queryByTestId('provider-reference-row-openai')).toBeNull()

    // A second click while pending is a no-op.
    fireEvent.click(screen.getByTestId('providers-add-button'))
    fireEvent.click(screen.getByTestId('provider-reference-remove-anthropic'))
    expect(
      fetchMock.mock.calls.filter(([, init]) => init && init.method === 'POST').length
    ).toBe(1)
    expect(
      fetchMock.mock.calls.filter(([, init]) => init && init.method === 'DELETE').length
    ).toBe(0)

    await act(async () => {
      release()
    })

    expect(await screen.findByTestId('provider-reference-row-openai')).toBeInTheDocument()
    expect(
      fetchMock.mock.calls.filter(([, init]) => init && init.method === 'POST').length
    ).toBe(1)
    expect(screen.getByTestId('provider-reference-remove-anthropic')).not.toBeDisabled()
  })

  it('lists a dangling row returned by the POST report with its Remove control and dangling copy', async () => {
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [PROVIDER_REFERENCES_URL]: (url, init) => {
          if (init && init.method === 'POST') {
            return jsonOk(
              providerReferencesPayload({
                references: [
                  {
                    provider_id: 'openai',
                    status: 'resolved',
                    label: 'OpenAI',
                    imported_at: null,
                  },
                  {
                    provider_id: 'ghost-provider',
                    status: 'dangling',
                    label: null,
                    imported_at: null,
                    reason: "provider 'ghost-provider' not found in the provider store",
                  },
                ],
              })
            )
          }
          return jsonOk(providerReferencesPayload({ references: [] }))
        },
      })
    )
    await openProvidersTab()

    expect(await screen.findByTestId('providers-empty')).toBeInTheDocument()

    fireEvent.change(screen.getByTestId('providers-add-input'), {
      target: { value: 'ghost-provider' },
    })
    fireEvent.click(screen.getByTestId('providers-add-button'))

    // A dangling row is LISTED, never filtered out, and stays removable.
    expect(await screen.findByTestId('provider-reference-row-ghost-provider')).toBeInTheDocument()
    expect(screen.getByTestId('provider-reference-status-ghost-provider')).toHaveTextContent(
      'dangling'
    )
    expect(screen.getByTestId('provider-reference-dangling-ghost-provider')).toHaveTextContent(
      'Dangling: the referenced provider profile is missing and cannot be used.'
    )
    expect(
      screen.getByTestId('provider-reference-reason-ghost-provider')
    ).toHaveTextContent("provider 'ghost-provider' not found in the provider store")
    expect(screen.queryByTestId('provider-reference-label-ghost-provider')).toBeNull()
    expect(screen.getByTestId('provider-reference-remove-ghost-provider')).toBeInTheDocument()
    expect(screen.getByTestId('provider-reference-remove-ghost-provider')).not.toBeDisabled()

    // The resolved sibling row renders alongside it.
    expect(screen.getByTestId('provider-reference-label-openai')).toHaveTextContent('label: OpenAI')
    expect(screen.getByTestId('providers-tab').textContent).not.toContain('imported')
  })
})

// Realistic GET /api/workspace/{id}/mcp_servers payload: the route serves the
// workspace's mcp_servers.json VERBATIM as a bare JSON array (no field
// whitelist, no redaction), so a row MAY carry env / args / headers /
// secret-shaped keys. The tab must render a row by NAME and COUNT only.
const MCP_SERVERS_URL = `/api/workspace/${WORKSPACE_ID}/mcp_servers`

function mcpServersPayload(rows = []) {
  return rows
}

describe('WorkspaceDetailPage \u2014 MCP servers tab', () => {
  async function openMcpServersTab() {
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')
    fireEvent.click(screen.getByRole('tab', { name: 'MCP Servers' }))
  }

  it('reads GET /api/workspace/<id>/mcp_servers when the tab opens and lists the row names', async () => {
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [MCP_SERVERS_URL]: jsonOk(
          mcpServersPayload([
            { name: 'github', transport: 'stdio' },
            { name: 'search', transport: 'http' },
          ])
        ),
      })
    )
    await openMcpServersTab()

    expect(await screen.findByTestId('mcp-server-row-github')).toBeInTheDocument()
    expect(screen.getByTestId('mcp-server-row-search')).toBeInTheDocument()
    expect(screen.queryByTestId('mcp-servers-empty')).toBeNull()
  })

  it('does not read the mcp_servers route while another tab is active', async () => {
    const fetchMock = stubFetchByUrl(
      routesFor(makeSummary(), {
        [MCP_SERVERS_URL]: jsonOk(mcpServersPayload([{ name: 'github' }])),
      })
    )
    const readMcpServers = () =>
      fetchMock.mock.calls.some(([url]) => String(url).includes('/mcp_servers'))

    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')
    expect(readMcpServers()).toBe(false)

    fireEvent.click(screen.getByRole('tab', { name: 'MCP Servers' }))

    expect(await screen.findByTestId('mcp-server-row-github')).toBeInTheDocument()
    expect(readMcpServers()).toBe(true)
  })

  it('never renders env values, only the entry count', async () => {
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [MCP_SERVERS_URL]: jsonOk(
          mcpServersPayload([
            {
              name: 'github',
              env: { GITHUB_TOKEN: 'ghp_super_secret_env_value', DEBUG: '1' },
            },
          ])
        ),
      })
    )
    await openMcpServersTab()

    expect(await screen.findByText('env: 2 entries')).toBeInTheDocument()
    expect(document.body.textContent).not.toContain('ghp_super_secret_env_value')
    // The entry KEY is not rendered either -- only the count.
    expect(screen.queryByText('GITHUB_TOKEN')).toBeNull()
  })

  it('never renders args values, only the entry count', async () => {
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [MCP_SERVERS_URL]: jsonOk(
          mcpServersPayload([
            {
              name: 'github',
              args: ['--token', 'tok_super_secret_arg_value', '--verbose'],
            },
          ])
        ),
      })
    )
    await openMcpServersTab()

    expect(await screen.findByText('args: 3 entries')).toBeInTheDocument()
    expect(document.body.textContent).not.toContain('tok_super_secret_arg_value')
    expect(document.body.textContent).not.toContain('--verbose')
  })

  it('renders an unknown secret-shaped key as hidden and headers as an entry count', async () => {
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [MCP_SERVERS_URL]: jsonOk(
          mcpServersPayload([
            {
              name: 'github',
              api_key: 'sk-live-do-not-render-me',
              headers: { Authorization: 'Bearer nope-do-not-render', 'X-Trace': 'z' },
            },
          ])
        ),
      })
    )
    await openMcpServersTab()

    expect(await screen.findByText('api_key: hidden')).toBeInTheDocument()
    expect(screen.getByText('headers: 2 entries')).toBeInTheDocument()
    expect(document.body.textContent).not.toContain('sk-live-do-not-render-me')
    expect(document.body.textContent).not.toContain('Bearer nope-do-not-render')
  })

  it('shows a safe url by value and hides a url carrying a query or userinfo', async () => {
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [MCP_SERVERS_URL]: jsonOk(
          mcpServersPayload([
            { name: 'safe', url: 'http://localhost:8080/mcp' },
            { name: 'query', url: 'https://api.example.com/mcp?token=tok_abc123' },
            { name: 'userinfo', url: 'https://user:pw_abc123@api.example.com/mcp' },
          ])
        ),
      })
    )
    await openMcpServersTab()

    expect(await screen.findByText('url: http://localhost:8080/mcp')).toBeInTheDocument()
    expect(screen.getByTestId('mcp-server-row-query')).toHaveTextContent('url: hidden')
    expect(screen.getByTestId('mcp-server-row-userinfo')).toHaveTextContent('url: hidden')
    expect(document.body.textContent).not.toContain('tok_abc123')
    expect(document.body.textContent).not.toContain('pw_abc123')
  })

  it('shows the fail-closed banner and no rows when the read fails', async () => {
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [MCP_SERVERS_URL]: jsonErr('workspace ws-1 not found', 500),
      })
    )
    await openMcpServersTab()

    const banner = await screen.findByTestId('mcp-servers-fail-closed')
    expect(banner).toHaveTextContent('workspace ws-1 not found')
    expect(screen.queryByTestId(/^mcp-server-row-/)).toBeNull()
    expect(screen.queryByTestId('mcp-servers-empty')).toBeNull()
  })

  it('treats a 2xx whose body is not an array as a failed read, not an empty list', async () => {
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [MCP_SERVERS_URL]: jsonOk({ detail: 'not an array' }),
      })
    )
    await openMcpServersTab()

    const banner = await screen.findByTestId('mcp-servers-fail-closed')
    expect(banner).toHaveTextContent('array')
    expect(screen.queryByTestId('mcp-servers-empty')).toBeNull()
    expect(screen.queryByTestId(/^mcp-server-row-/)).toBeNull()
  })

  it('renders the empty state when the workspace declares no MCP servers', async () => {
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [MCP_SERVERS_URL]: jsonOk(mcpServersPayload([])),
      })
    )
    await openMcpServersTab()

    expect(await screen.findByTestId('mcp-servers-empty')).toBeInTheDocument()
    expect(screen.queryByTestId(/^mcp-server-row-/)).toBeNull()
  })
})

// Realistic GET /api/workspace/{id}/vendors payload: the route serves
// {workspace_id, vendors: [...], count}. Each row is listed by name and
// declared endpoint only; an 'unavailable' row carries a null endpoint plus a
// non-empty blocked_reason. A 2xx whose body has no vendors array is a failed
// read, not an empty list.
const VENDORS_URL = `/api/workspace/${WORKSPACE_ID}/vendors`

describe('WorkspaceDetailPage \u2014 Vendors tab', () => {
  async function openVendorsTab() {
    render(<WorkspaceDetailPage workspaceId={WORKSPACE_ID} />)
    await screen.findByText('Research Sandbox')
    fireEvent.click(screen.getByRole('tab', { name: 'Vendors' }))
  }

  it('lists the rows and the count from the payload', async () => {
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [VENDORS_URL]: jsonOk({
          workspace_id: WORKSPACE_ID,
          count: 3,
          vendors: [
            {
              id: 'tavily',
              label: 'Tavily Search',
              endpoint: 'https://x/{region}/v1',
              endpoint_class: 'template',
              blocked_reason: null,
            },
            {
              id: 'github',
              label: 'GitHub API',
              endpoint: 'https://api.github.com/v1',
              endpoint_class: 'fixed',
              blocked_reason: null,
            },
            {
              id: 'internal-crm',
              label: 'Internal CRM',
              endpoint: null,
              endpoint_class: 'unavailable',
              blocked_reason: 'no public endpoint known for this vendor',
            },
          ],
        }),
      })
    )
    await openVendorsTab()

    expect(await screen.findByTestId('vendors-count')).toHaveTextContent('3 of 3 vendors')
    expect(screen.getByTestId('vendors-row-tavily')).toBeInTheDocument()
    expect(screen.getByTestId('vendors-row-github')).toBeInTheDocument()
    expect(screen.getByTestId('vendors-row-internal-crm')).toBeInTheDocument()
    // The declared endpoint is echoed verbatim, template placeholder included.
    expect(screen.getByTestId('vendors-row-tavily')).toHaveTextContent('https://x/{region}/v1')
  })

  it('shows the backend message and no empty state when the vendors read fails', async () => {
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [VENDORS_URL]: jsonErr('vendors registry unavailable', 500),
      })
    )
    await openVendorsTab()

    const error = await screen.findByTestId('vendors-error')
    expect(error).toHaveTextContent('vendors registry unavailable')
    expect(screen.queryByTestId('vendors-empty')).toBeNull()
  })

  it('treats a 2xx without a vendors array as a failed read, not an empty list', async () => {
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [VENDORS_URL]: jsonOk({ workspace_id: WORKSPACE_ID }),
      })
    )
    await openVendorsTab()

    const error = await screen.findByTestId('vendors-error')
    expect(error).toHaveTextContent('no vendors array in the response')
    expect(screen.queryByTestId('vendors-empty')).toBeNull()
  })

  it('narrows the rows and the count as the filter is typed', async () => {
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [VENDORS_URL]: jsonOk({
          workspace_id: WORKSPACE_ID,
          count: 3,
          vendors: [
            {
              id: 'tavily',
              label: 'Tavily Search',
              endpoint: 'https://x/{region}/v1',
              endpoint_class: 'template',
              blocked_reason: null,
            },
            {
              id: 'github',
              label: 'GitHub API',
              endpoint: 'https://api.github.com/v1',
              endpoint_class: 'fixed',
              blocked_reason: null,
            },
            {
              id: 'internal-crm',
              label: 'Internal CRM',
              endpoint: null,
              endpoint_class: 'unavailable',
              blocked_reason: 'no public endpoint known for this vendor',
            },
          ],
        }),
      })
    )
    await openVendorsTab()

    const input = await screen.findByTestId('vendors-filter-input')
    fireEvent.change(input, { target: { value: 'tavily' } })

    expect(await screen.findByTestId('vendors-row-tavily')).toBeInTheDocument()
    expect(screen.queryByTestId('vendors-row-github')).toBeNull()
    expect(screen.queryByTestId('vendors-row-internal-crm')).toBeNull()
    expect(screen.getByTestId('vendors-count')).toHaveTextContent('1 of 3 vendors')

    fireEvent.change(input, { target: { value: 'no-such-vendor' } })
    expect(await screen.findByTestId('vendors-filter-empty')).toHaveTextContent(
      'No vendors match the filter.'
    )
    expect(screen.getByTestId('vendors-count')).toHaveTextContent('0 of 3 vendors')
  })

  it('shows the blocked reason and no endpoint text for an unavailable vendor', async () => {
    stubFetchByUrl(
      routesFor(makeSummary(), {
        [VENDORS_URL]: jsonOk({
          workspace_id: WORKSPACE_ID,
          count: 1,
          vendors: [
            {
              id: 'internal-crm',
              label: 'Internal CRM',
              endpoint: null,
              endpoint_class: 'unavailable',
              blocked_reason: 'no public endpoint known for this vendor',
            },
          ],
        }),
      })
    )
    await openVendorsTab()

    const row = await screen.findByTestId('vendors-row-internal-crm')
    expect(screen.getByTestId('vendors-endpoint-class-internal-crm')).toHaveTextContent(
      'unavailable'
    )
    expect(screen.getByTestId('vendors-blocked-internal-crm')).toHaveTextContent(
      'no public endpoint known for this vendor'
    )
    // No endpoint text is painted for a blocked row, and the null never leaks.
    expect(row.textContent).not.toContain('null')
  })
})
