// @vitest-environment jsdom
/*
 * SessionWorkspaceTab.test.jsx — Effective Permissions pills cover ALL nine
 * session grains.
 *
 * The backend session-grain vocabulary is the nine keys of
 * security/resource_catalog.py RESOURCE_CATALOG:
 *
 *   git, filesystem, container, network, mcp, host_bash, ci, credential, visual
 *
 * SessionWorkspaceTab used to render only the first six (its local
 * CATEGORY_LABELS map + `categories` array), so a session holding `ci`,
 * `credential` or `visual` silently showed no pill for that grain — the UI
 * under-reported the grant. These tests pin the full nine and the display
 * names ('CI', 'Credential', 'Visual') for the three late grains.
 *
 * The labels stay LOCAL to SessionWorkspaceTab (CATEGORY_LABELS): the shared
 * permissionVocab module is not modified by this change.
 *
 * The two child panels (WorkerManagementPanel, ContainerListPanel) are stubbed
 * so the test needs no backend: the assertions are about the pills only.
 */
import React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, cleanup, within } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import useStore from '../../store/useStore'
import SessionWorkspaceTab, { permissionCategoryOrder } from '../SessionWorkspaceTab'

vi.mock('../WorkerManagementPanel', () => ({ default: () => null }))
vi.mock('../workspace/ContainerListPanel', () => ({ default: () => null }))

// Values are legal levels in RESOURCE_CATALOG (container is the boolean grain).
const NINE = {
  git: 'write',
  filesystem: 'read',
  container: true,
  network: 'ask',
  mcp: 'connect',
  host_bash: 'ask',
  ci: 'read',
  credential: 'use',
  visual: 'view',
}

// The six grains the tab rendered before the fix.
const SIX = {
  git: 'write',
  filesystem: 'read',
  container: true,
  network: 'ask',
  mcp: 'connect',
  host_bash: 'ask',
}

// A pill is <span title="<grain>: <value>">Name: Label</span>.
function pillGrainNames() {
  return Array.from(document.querySelectorAll('span[title]')).map((el) =>
    el.textContent.split(':')[0]
  )
}

function renderTab(props = {}) {
  return render(
    <SessionWorkspaceTab workspaceId="ws-1" sessionId="s1" isActive {...props} />
  )
}

beforeEach(() => {
  localStorage.clear()
  useStore.getState().reset()
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  // Never leak a served vocabulary into the next test.
  useStore.setState({ permissionVocab: {} })
})

describe('SessionWorkspaceTab — effective permission pills cover nine session grains', () => {
  it('renders a pill for all nine grains, labelled CI / Credential / Visual', () => {
    renderTab({ effectivePermissions: NINE })

    // The three grains that used to be missing.
    expect(screen.getByText(/^CI: /)).toBeInTheDocument()
    expect(screen.getByText(/^Credential: /)).toBeInTheDocument()
    expect(screen.getByText(/^Visual: /)).toBeInTheDocument()

    // …and the six pre-existing grains still render.
    expect(screen.getByText(/^Git: /)).toBeInTheDocument()
    expect(screen.getByText(/^Filesystem: /)).toBeInTheDocument()
    expect(screen.getByText(/^Container: /)).toBeInTheDocument()
    expect(screen.getByText(/^Network: /)).toBeInTheDocument()
    expect(screen.getByText(/^MCP: /)).toBeInTheDocument()
    expect(screen.getByText(/^Host Bash: /)).toBeInTheDocument()

    // Each display name is paired with its own grain's value (title attribute is
    // "<display name>: <value>").
    expect(screen.getByTitle('CI: read')).toBeInTheDocument()
    expect(screen.getByTitle('Credential: use')).toBeInTheDocument()
    expect(screen.getByTitle('Visual: view')).toBeInTheDocument()
    expect(screen.getByTitle('Host Bash: ask')).toBeInTheDocument()
    expect(screen.getByTitle('Container: true')).toBeInTheDocument()
  })

  it('keeps the original six-grain order and appends the three new grains after host_bash', () => {
    renderTab({ effectivePermissions: NINE })
    expect(pillGrainNames()).toEqual([
      'Git',
      'Filesystem',
      'Container',
      'Network',
      'MCP',
      'Host Bash',
      'CI',
      'Credential',
      'Visual',
    ])
  })

  it('does not render a pill for a grain the session has no value for', () => {
    // Non-vacuity guard: the new names come from the data, not from a hard-coded
    // list of always-rendered labels.
    renderTab({ effectivePermissions: SIX })
    expect(pillGrainNames()).toEqual([
      'Git',
      'Filesystem',
      'Container',
      'Network',
      'MCP',
      'Host Bash',
    ])
    expect(screen.queryByText(/^CI: /)).not.toBeInTheDocument()
    expect(screen.queryByText(/^Credential: /)).not.toBeInTheDocument()
    expect(screen.queryByText(/^Visual: /)).not.toBeInTheDocument()
  })

  it('falls back to sessionConfigs[sessionId].permissions when no prop is given', () => {
    useStore.setState({ sessionConfigs: { s1: { permissions: NINE } } })
    renderTab()
    expect(pillGrainNames()).toEqual([
      'Git',
      'Filesystem',
      'Container',
      'Network',
      'MCP',
      'Host Bash',
      'CI',
      'Credential',
      'Visual',
    ])
  })

  it('falls back to the permissionDefaults store slice when nothing else is loaded', () => {
    useStore.getState().setPermissionDefaults(NINE)
    renderTab({ sessionId: null })
    expect(screen.getByText(/^CI: /)).toBeInTheDocument()
    expect(screen.getByText(/^Credential: /)).toBeInTheDocument()
    expect(screen.getByText(/^Visual: /)).toBeInTheDocument()
  })

  it('prefers the effectivePermissions prop over the store copy', () => {
    // The session GET/PUT effective dict is authoritative; the store copy must
    // never win, or a stale store could resurrect grains the session lacks.
    useStore.setState({ sessionConfigs: { s1: { permissions: NINE } } })
    renderTab({ effectivePermissions: SIX })
    expect(pillGrainNames()).toHaveLength(6)
    expect(screen.queryByText(/^CI: /)).not.toBeInTheDocument()
  })

  it('renders the pills inside the Effective Permissions section', () => {
    renderTab({ effectivePermissions: NINE })
    expect(screen.getByText('Effective Permissions')).toBeInTheDocument()
    const label = screen.getByText('Effective Permissions')
    const section = label.closest('div')
    expect(within(section).getByText(/^CI: /)).toBeInTheDocument()
    expect(within(section).getByText(/^Visual: /)).toBeInTheDocument()
  })

  it('labels the container section as workspace-scoped with the shared caption', async () => {
    renderTab()

    expect(await screen.findByText('Workspace containers')).toBeInTheDocument()
    expect(screen.getByText('Shared by every session in this workspace.')).toBeInTheDocument()
    expect(screen.queryByText('Containers')).toBeNull()
  })
})

describe('SessionWorkspaceTab — entry-map grants render one pill per entry', () => {
  // The pill defect: getPill({ read: 'allow' }) stringified the map and printed
  // '[object Object]'. An entry map is one policy PER ENTRY, so it is one pill
  // per entry; a legacy scalar keeps the single pill pinned above.
  it('renders one pill per stored entry and never "[object Object]"', () => {
    renderTab({ effectivePermissions: { filesystem: { read: 'allow', write: 'deny' } } })
    expect(screen.getByTestId('permission-pills-filesystem')).toBeInTheDocument()
    expect(screen.getByTestId('permission-pill-filesystem-entry-read').textContent).toBe(
      'Filesystem: read: allow'
    )
    expect(screen.getByTestId('permission-pill-filesystem-entry-write').textContent).toBe(
      'Filesystem: write: deny'
    )
    expect(document.body.textContent).not.toContain('[object Object]')
  })
})

// ---------------------------------------------------------------------------
// Served permission vocabulary: the category SET and ORDER come from
// GET /api/permission-vocab (the same rule permissionRows() uses in the
// store), so a resource the backend serves outside the legacy nine renders,
// and the legacy nine stand in only while the vocabulary is UNAVAILABLE.
// ---------------------------------------------------------------------------
const LEGACY_ORDER = [
  'git',
  'filesystem',
  'container',
  'network',
  'mcp',
  'host_bash',
  'ci',
  'credential',
  'visual',
]

const SERVED_VOCAB = {
  filesystem: {
    entries: [
      { name: 'read', label: 'Read files', ask_meaningful: false, display_only: false },
      { name: 'write', label: 'Write files', ask_meaningful: false, display_only: false },
    ],
    policies: ['deny', 'ask', 'allow'],
    display_only: false,
  },
  // display_only resources (tty, jtag) are KEPT, exactly as permissionRows()
  // keeps them -- the section renders whatever the backend serves.
  tty: { entries: [], policies: [], display_only: true },
  git: {
    entries: [{ name: 'read', label: 'Read repo', ask_meaningful: false, display_only: false }],
    policies: ['deny', 'ask', 'allow'],
    display_only: false,
  },
}

describe('SessionWorkspaceTab -- the served vocabulary orders the categories', () => {
  it('renders a served resource outside the legacy nine, in served order', () => {
    useStore.setState({ permissionVocab: SERVED_VOCAB })
    renderTab({ effectivePermissions: { filesystem: 'write', tty: 'view', git: 'read' } })

    // Served order (filesystem, tty, git), not the legacy order, and `tty` is
    // a resource the fixed nine never named.
    expect(pillGrainNames()).toEqual(['Filesystem', 'Tty', 'Git'])
    expect(screen.getByTitle('Tty: view')).toBeInTheDocument()
    expect(permissionCategoryOrder(SERVED_VOCAB, { git: 'read' })).toEqual([
      'filesystem',
      'tty',
      'git',
    ])
  })

  it('keeps the legacy nine order when the vocabulary is unavailable ({})', () => {
    useStore.setState({ permissionVocab: {} })
    renderTab({ effectivePermissions: NINE })

    expect(permissionCategoryOrder({}, NINE)).toEqual(LEGACY_ORDER)
    expect(pillGrainNames()).toEqual([
      'Git',
      'Filesystem',
      'Container',
      'Network',
      'MCP',
      'Host Bash',
      'CI',
      'Credential',
      'Visual',
    ])
  })

  it('appends a held grant neither list names, alphabetically, after the list', () => {
    useStore.setState({ permissionVocab: {} })
    const held = { git: 'write', zeta: 'read', alpha: 'read' }

    expect(permissionCategoryOrder({}, held)).toEqual([...LEGACY_ORDER, 'alpha', 'zeta'])

    renderTab({ effectivePermissions: held })
    expect(pillGrainNames()).toEqual(['Git', 'Alpha', 'Zeta'])
  })

  it('still shows a held grant the served vocabulary does not name', () => {
    useStore.setState({ permissionVocab: { git: SERVED_VOCAB.git } })
    renderTab({ effectivePermissions: { git: 'read', zeta: 'read' } })

    expect(pillGrainNames()).toEqual(['Git', 'Zeta'])
  })

  it('renders one pill per stored entry under the SERVED entry label', () => {
    useStore.setState({ permissionVocab: SERVED_VOCAB })
    // Stored order is write-then-read: the served entry order (read, write)
    // and the served labels both come from the vocabulary.
    renderTab({ effectivePermissions: { filesystem: { write: 'deny', read: 'allow' } } })

    expect(screen.getByTestId('permission-pill-filesystem-entry-read').textContent).toBe(
      'Filesystem: Read files: allow'
    )
    expect(screen.getByTestId('permission-pill-filesystem-entry-write').textContent).toBe(
      'Filesystem: Write files: deny'
    )
  })

  it('treats a non-object vocabulary and a non-object grant map as unavailable', () => {
    expect(permissionCategoryOrder(null, { git: 'write' })).toEqual(LEGACY_ORDER)
    expect(permissionCategoryOrder(undefined, { git: 'write' })).toEqual(LEGACY_ORDER)
    expect(permissionCategoryOrder(['git'], { git: 'write' })).toEqual(LEGACY_ORDER)
    expect(permissionCategoryOrder({}, undefined)).toEqual(LEGACY_ORDER)
    expect(permissionCategoryOrder({}, null)).toEqual(LEGACY_ORDER)
  })
})
