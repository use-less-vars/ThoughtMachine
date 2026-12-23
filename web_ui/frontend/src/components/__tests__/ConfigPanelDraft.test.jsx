// @vitest-environment jsdom
/*
 * ConfigPanelDraft.test.jsx — ConfigPanel draft persistence against the
 * disk-pure permissions flow (per-ENTRY policy surface).
 *
 * Permissions no longer live in the draft: the Permissions tab is REST-driven
 * (GET/PUT /api/session/{id}/permissions, see the session-permission route in
 * stubBackend) and edits stay TAB-LOCAL. Each row is an EntryPolicyControl fed
 * by the SERVED vocabulary (GET /api/permission-vocab, mirrored in the store's
 * `permissionVocab` slice): one <select> per served entry, found by
 * data-testid `perm-entry-<resource>-<entry>`, whose value is a POLICY token
 * (deny/ask/allow) and whose onChange hands the panel the resource's ENTRY MAP
 * ({ entry: policy }). The store draft (sessionDrafts) only carries the 13
 * non-permission config keys, so it survives tab switches that unmount the
 * panel and is cleared when an apply succeeds. Renders the REAL ConfigPanel
 * with a stubbed global fetch (same pattern as ConfigPanel.test.jsx /
 * SessionSidebar.test.jsx).
 */

import React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, cleanup, act, waitFor } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import ConfigPanel from '../ConfigPanel'
import useStore from '../../store/useStore'

function jsonOk(data, status = 200) {
  return { ok: true, status, json: async () => data, text: async () => JSON.stringify(data) }
}

function jsonError(status, detail) {
  return { ok: false, status, json: async () => ({ detail }), text: async () => '' }
}

const DEFAULT_FALLBACK = {
  ok: true,
  status: 200,
  json: async () => ({ tools: [] }),
  text: async () => '',
}

// Routes needed by ConfigPanel's mount fetch (/api/tools), the session
// workspace section it mounts by default (workers/effective_permissions) and
// the workspace list.
const DEFAULT_ROUTES = {
  '/api/tools': jsonOk({ tools: [] }),
  '/api/health/containers': jsonOk({ docker: 'reachable' }),
  '/api/workspace/ws-1/workers': jsonOk([]),
  '/api/workspace/ws-1/containers': jsonOk({ containers: [] }),
  '/api/workspace/ws-1/effective_permissions': jsonOk({
    effective_permissions: { git: 'read', filesystem: 'read', container: true, network: 'banned', mcp: 'banned', host_bash: 'banned' },
  }),
  '/api/workspace/list': jsonOk([{ id: 'ws-1', label: 'Code Development', root: '/root' }]),
}

// VERBATIM copy of security/resource_catalog.py ENTRY_VOCAB (order = display
// order) + ENTRY_POLICIES, wrapped in the shape GET /api/permission-vocab
// really serves (same fixture ConfigPanel.test.jsx seeds): the entry set, the
// entry ORDER, the served labels, the policy tokens and the ask_meaningful
// hint all come from the served vocabulary — nothing here is invented by the
// component.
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
  return vocab
}

// The SERVED vocabulary mirror (store slice `permissionVocab`, hydrated from
// GET /api/permission-vocab). Seeded so the per-entry editors render enabled
// and each served entry gets its <select>.
const TEST_PERMISSION_VOCAB = buildServedVocab()

// Raw grant map the backend stores for session s1: an ENTRY MAP per session
// resource ({ entry: policy }), which is the shape the entry editors read and
// the shape PUT /api/session/{id}/permissions accepts (a per-entry dict).
const RAW_PROFILE = {
  git: { read: 'allow', commit_on_feature_branches: 'ask', commit_all_branches: 'deny', push: 'deny' },
  filesystem: { read: 'allow', write: 'deny' },
  container: { use: 'allow' },
  network: { use: 'deny' },
  mcp: { connect: 'deny', call: 'deny' },
  host_bash: { use: 'deny' },
  ci: { read: 'deny' },
  credential: { use: 'deny' },
  visual: { view: 'deny' },
}

// The entry editors the tests drive, by the data-testid EntryPolicyControl
// renders for each SERVED entry: `perm-entry-<resource>-<entry>`.
const NETWORK_USE = 'perm-entry-network-use'
const GIT_PUSH = 'perm-entry-git-push'

// The store's permissionDefaults slice is hydrated from the backend single
// owner (GET /api/permission-defaults) and starts {} (fail-closed).  ConfigPanel
// gates every permission control on that slice being non-empty, so the store
// must be hydrated before rendering or the selects stay disabled and edits are
// ignored.  Same canonical 9-key fixture ConfigPanel.test.jsx seeds.
const TEST_PERMISSION_DEFAULTS = {
  git: 'read',
  filesystem: 'read',
  container: false,
  network: 'banned',
  mcp: 'banned',
  host_bash: 'banned',
  ci: 'banned',
  credential: 'banned',
  visual: 'banned',
}

// Error body the stub returns for refused permission PUTs (mirrors the real
// backend envelope: { detail: { errors: [...] } } — joined with '; ' by
// handleApply before it surfaces as 'Failed to save permissions: <msg>').
const PUT_422_ERRORS = [
  'container permission rejected by workspace policy',
  'mcp grant locked to read-only',
]

const PERMISSIONS_RESPONSE = (raw = RAW_PROFILE) => ({
  raw,
  effective: { ...raw },
  resolved_at: '2025-06-01T12:00:00Z',
})

function stubBackend() {
  const fetchMock = vi.fn(async (url, options) => {
    const s = String(url)
    // Disk-pure session permission endpoint: GET loads the profile,
    // PUT persists the edited raw map and echoes it back.
    if (s.includes('/api/session/s1/permissions')) {
      if (options && options.method === 'PUT') {
        const sent = JSON.parse(options.body)
        // Deterministic refusal sentinel: the git `push` entry is locked by
        // workspace policy, so a PUT carrying git.push 'allow' fails with HTTP
        // 422. The default profile (RAW_PROFILE) and every other test's PUT
        // (a network entry edit only) never set it, so only that edit hits the
        // refusal.
        if (sent.git && sent.git.push === 'allow') {
          return jsonError(422, { errors: PUT_422_ERRORS })
        }
        return jsonOk(PERMISSIONS_RESPONSE(sent))
      }
      return jsonOk(PERMISSIONS_RESPONSE())
    }
    const key = Object.keys(DEFAULT_ROUTES)
      .filter((k) => s.includes(k))
      .sort((a, b) => b.length - a.length)[0]
    return DEFAULT_ROUTES[key] || DEFAULT_FALLBACK
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

// The display-only fallback (network 'write', from config.session_permissions)
// is a legacy SCALAR, not an entry map, so it renders the `perm-entry-legacy-
// network` line; the loaded entry map has no such line. Both states now read
// 'deny' in the select (absent = deny), so tests wait on the LEGACY LINE
// disappearing to prove the REST load landed before editing.
const BASE_CONFIG = { mode: 'custom', session_permissions: { network: 'write' } }
const APPLIED_CONFIG = { mode: 'custom', session_permissions: { network: 'ask' } }

function panelElement(config, sendCommand, isActive) {
  return (
    <ConfigPanel
      config={config}
      sendCommand={sendCommand}
      providers={[]}
      availableTools={[]}
      wsConnected
      workspaceId="ws-1"
      sessionId="s1"
      isActive={isActive}
    />
  )
}

function renderPanel(config = BASE_CONFIG) {
  const sendCommand = vi.fn()
  const utils = render(panelElement(config, sendCommand))
  return { sendCommand, ...utils }
}

// Click the Permissions tab; return the Network row's `use` entry editor —
// the policy <select> the served vocabulary renders for network/use.
function openPermissionsTab() {
  fireEvent.click(screen.getByRole('button', { name: 'Permissions' }))
  return screen.getByTestId(NETWORK_USE)
}

// Open the Permissions tab and wait until the session GET has resolved:
// permission edits are a no-op until a REST source is loaded. The loaded select
// shows RAW_PROFILE.network.use ('deny'), but so does the pre-load legacy scalar
// (absent = deny), so the wait is on the legacy line DISAPPEARING.
async function openPermissionsTabLoaded() {
  const select = openPermissionsTab()
  await waitFor(() => expect(screen.queryByTestId('perm-entry-legacy-network')).toBeNull())
  return select
}

const findPut = (fetchMock) => fetchMock.mock.calls.find(
  ([url, opts]) => String(url).includes('/api/session/s1/permissions') && opts && opts.method === 'PUT'
)

beforeEach(() => {
  useStore.getState().reset()
  useStore.setState({ permissionDefaults: { ...TEST_PERMISSION_DEFAULTS } })
  useStore.setState({ permissionVocab: TEST_PERMISSION_VOCAB })
  stubBackend()
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  useStore.getState().reset()
})

describe('ConfigPanel draft persistence (disk-pure permissions flow)', () => {
  it('keeps permission edits tab-local, marks the panel dirty, and never writes them to the store draft', async () => {
    renderPanel()
    const select = await openPermissionsTabLoaded()
    expect(select.value).toBe('deny')
    fireEvent.change(select, { target: { value: 'ask' } })
    expect(select.value).toBe('ask')
    // Permissions-tab dirty label (the draft itself is untouched, so the
    // generic "Unsaved changes" label must NOT appear).
    expect(screen.getByText('Unsaved permission changes')).toBeInTheDocument()
    expect(screen.queryByText('Unsaved changes')).not.toBeInTheDocument()
    // Permission edits never enter the store draft.
    expect(useStore.getState().sessionDrafts['s1']).toBeUndefined()
  })

  it('keeps draft (non-permission) edits in the store across unmount/remount', () => {
    const { container } = renderPanel()
    fireEvent.click(screen.getByRole('button', { name: 'General' }))
    const temperature = container.querySelector('input[type="range"]')
    expect(temperature.value).toBe('0.7')
    fireEvent.change(temperature, { target: { value: '0.9' } })
    expect(screen.getByText('Unsaved changes')).toBeInTheDocument()
    const stored = useStore.getState().sessionDrafts['s1']
    expect(stored.temperature).toBe(0.9)
    // Drafts are permission-free by construction.
    expect(stored.session_permissions).toBeUndefined()

    cleanup()
    const { container: container2 } = renderPanel()
    fireEvent.click(screen.getByRole('button', { name: 'General' }))
    const temperature2 = container2.querySelector('input[type="range"]')
    expect(temperature2.value).toBe('0.9')
    expect(screen.getByText('Unsaved changes')).toBeInTheDocument()
  })

  it('drops tab-local permission edits on unmount — the remounted panel re-fetches the persisted profile', async () => {
    renderPanel()
    const select = await openPermissionsTabLoaded()
    fireEvent.change(select, { target: { value: 'ask' } })
    expect(screen.getByText('Unsaved permission changes')).toBeInTheDocument()

    cleanup()
    renderPanel()
    const select2 = await openPermissionsTabLoaded()
    // The server profile (network.use 'deny') is re-fetched from the GET; the
    // lost tab-local 'ask' never entered the store draft.
    expect(select2.value).toBe(RAW_PROFILE.network.use)
    expect(screen.queryByText('Unsaved permission changes')).not.toBeInTheDocument()
    expect(screen.queryByText('Unsaved changes')).not.toBeInTheDocument()
  })

  // The session deck keeps every pane MOUNTED (App.jsx renders
  // `.session-tab-pane-hidden` and only toggles `isActive`), so leaving a tab
  // does NOT unmount ConfigPanel. Permissions are a stored sidecar, not a
  // draft: an un-applied permission edit must therefore be dropped on the
  // isActive true→false edge, and returning must show the stored profile.
  it('drops tab-local permission edits when the pane goes inactive (keep-mounted deck) and re-reads the stored profile on return', async () => {
    const sendCommand = vi.fn()
    const { rerender } = render(panelElement(BASE_CONFIG, sendCommand, true))
    const select = await openPermissionsTabLoaded()
    fireEvent.change(select, { target: { value: 'ask' } })
    expect(select.value).toBe('ask')
    expect(screen.getByText('Unsaved permission changes')).toBeInTheDocument()

    // Same instance, deactivated — no unmount, exactly as the deck does it.
    rerender(panelElement(BASE_CONFIG, sendCommand, false))
    await waitFor(() => expect(select.value).toBe(RAW_PROFILE.network.use))
    expect(screen.queryByText('Unsaved permission changes')).not.toBeInTheDocument()
    expect(screen.queryByText('Unsaved changes')).not.toBeInTheDocument()

    // Reactivated: the tab is clean and shows the stored sidecar, not 'ask'.
    rerender(panelElement(BASE_CONFIG, sendCommand, true))
    await waitFor(() => expect(select.value).toBe(RAW_PROFILE.network.use))
    expect(screen.queryByText('Unsaved permission changes')).not.toBeInTheDocument()
    expect(screen.queryByText('Unsaved changes')).not.toBeInTheDocument()
    // The dropped edit never reached the store draft either.
    expect(useStore.getState().sessionDrafts['s1']).toBeUndefined()
  })

  it('applies a permission-only change immediately via the session PUT — no apply_config, never queued', async () => {
    const fetchMock = globalThis.fetch
    const { sendCommand } = renderPanel()
    const select = await openPermissionsTabLoaded()
    fireEvent.change(select, { target: { value: 'ask' } })
    expect(screen.getByText('Unsaved permission changes')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }))

    // The permission path must never surface the queued state: no apply_config
    // is sent, so no config_queued ACK can ever arrive — assert the absence of
    // the 'Queued — applying when idle…' indicator explicitly (requirement b).
    expect(screen.queryByText('Queued — applying when idle…')).not.toBeInTheDocument()

    // The permission-only apply completes on the PUT success ALONE: Apply
    // re-enables without any config_changed echo (and thus without ever being
    // deferred as 'Queued — applying when idle…' behind a busy controller).
    await waitFor(() => expect(screen.getByRole('button', { name: 'Apply' })).toBeEnabled())

    // Immediate-success feedback — Apply re-enabled on PUT success alone,
    // nothing queued, no stuck 'Applying…' state lingers.
    expect(screen.queryByText('Queued — applying when idle…')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Applying…' })).not.toBeInTheDocument()

    // The PUT carried the full edited raw map: the canonical session grains,
    // with the ONE edited resource replaced by its new ENTRY MAP...
    const putCall = findPut(fetchMock)
    expect(putCall).toBeTruthy()
    expect(JSON.parse(putCall[1].body)).toEqual({ ...RAW_PROFILE, network: { use: 'ask' } })

    // ...and that is the WHOLE apply: no config-level change is pending, so
    // apply_config is never sent — the save is immediate (REST) and can never
    // enter the apply_config busy-queue.
    expect(sendCommand).not.toHaveBeenCalled()
    expect(sendCommand).not.toHaveBeenCalledWith('apply_config', expect.anything())

    // The PUT echo became the applied baseline: dirty labels cleared, the entry
    // select shows the persisted policy, no draft was created (permissions
    // never live in the draft).
    expect(screen.queryByText('Unsaved permission changes')).not.toBeInTheDocument()
    expect(screen.queryByText('Unsaved changes')).not.toBeInTheDocument()
    expect(select.value).toBe('ask')
    expect(useStore.getState().sessionDrafts['s1']).toBeUndefined()
  })

  it('a config-only apply never writes the session permission sidecar (config change -> config message, never a permissions notice)', async () => {
    // Trust invariant: a pure config change (temperature here, likewise
    // max_turns/model/provider) must NOT PUT /api/session/{id}/permissions.
    // That PUT is what makes the backend append "Your permissions have been
    // updated..." to the live session, so firing it on a config change tells
    // the user their PERMISSIONS changed when only CONFIG did. The counterpart
    // (permission change -> permission message) is the permission-only apply
    // test above: it still PUTs, so the permissions notice still fires.
    const fetchMock = globalThis.fetch
    const { sendCommand, container } = renderPanel()
    // Let the sidecar GET land so the permissions tab is LOADED but CLEAN.
    await openPermissionsTabLoaded()

    fireEvent.click(screen.getByRole('button', { name: 'General' }))
    const temperature = container.querySelector('input[type="range"]')
    fireEvent.change(temperature, { target: { value: '0.9' } })
    expect(screen.getByText('Unsaved changes')).toBeInTheDocument()
    expect(screen.queryByText('Unsaved permission changes')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Apply' }))
    await waitFor(() => {
      expect(sendCommand).toHaveBeenCalledWith('apply_config', expect.anything())
    })

    // No permission write at all -> the backend can never emit the
    // permissions-changed notice for a config-only apply.
    expect(findPut(fetchMock)).toBeUndefined()

    // The config change itself still travels: apply_config, permission-free.
    const applyCall = sendCommand.mock.calls.find(([cmd]) => cmd === 'apply_config')
    expect(applyCall[1].config.temperature).toBe(0.9)
    expect(applyCall[1].config.session_permissions).toBeUndefined()
  })

  it('clears the permissions dirty state after a successful PUT even when the GET raw carries a non-canonical legacy key', async () => {
    // The stored profile carries a legacy `system` grant next to the nine
    // canonical grains: the GET returns it, but the PUT may send canonical keys
    // only (see sessionPermissionKeys in ConfigPanel). Seeding the applied baseline
    // from the FULL raw map made the canonical PUT payload compare unequal to it
    // forever — Apply stayed blue and 'Unsaved permission changes' never cleared.
    const LEGACY_RAW = { ...RAW_PROFILE, system: 'ask' }
    const fetchMock = vi.fn(async (url, options) => {
      const s = String(url)
      if (s.includes('/api/session/s1/permissions')) {
        if (options && options.method === 'PUT') {
          return jsonOk(PERMISSIONS_RESPONSE(JSON.parse(options.body)))
        }
        return jsonOk(PERMISSIONS_RESPONSE(LEGACY_RAW))
      }
      const key = Object.keys(DEFAULT_ROUTES).filter((k) => s.includes(k)).sort((a, b) => b.length - a.length)[0]
      return DEFAULT_ROUTES[key] || DEFAULT_FALLBACK
    })
    vi.stubGlobal('fetch', fetchMock)

    const { sendCommand } = renderPanel()
    const select = await openPermissionsTabLoaded()
    // Untouched profile — legacy key included — is clean: no dirty label and
    // Apply is not highlighted.
    expect(screen.queryByText('Unsaved permission changes')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Apply' })).toHaveStyle({ background: '#45475a' })

    fireEvent.change(select, { target: { value: 'ask' } })
    expect(screen.getByText('Unsaved permission changes')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Apply' })).toHaveStyle({ background: '#89b4fa' })

    fireEvent.click(screen.getByRole('button', { name: 'Apply' }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Apply' })).toBeEnabled())

    // The PUT carried canonical keys only — the legacy key was dropped.
    const putCall = findPut(fetchMock)
    expect(putCall).toBeTruthy()
    expect(JSON.parse(putCall[1].body)).toEqual({ ...RAW_PROFILE, network: { use: 'ask' } })

    // The save landed, so the panel is clean again despite the legacy key that
    // is still present in the tab's raw map.
    expect(screen.queryByText('Unsaved permission changes')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Apply' })).toHaveStyle({ background: '#45475a' })
    expect(select.value).toBe('ask')

    // Still a permission-only apply: nothing routed to apply_config.
    expect(sendCommand).not.toHaveBeenCalled()
  })

  it('applies rapid successive permission changes sequentially via the session PUT — no dropped edits', async () => {
    const { sendCommand } = renderPanel()
    const select = await openPermissionsTabLoaded()
    // Deferred PUT stub: every session-permission PUT resolves only when this
    // test resolves it, so request order/bodies are asserted exactly.
    const pendingPuts = []
    const deferredFetch = vi.fn(async (url, options) => {
      const s = String(url)
      if (s.includes('/api/session/s1/permissions') && options && options.method === 'PUT') {
        return new Promise((resolve) => pendingPuts.push({ resolve, body: JSON.parse(options.body) }))
      }
      const key = Object.keys(DEFAULT_ROUTES).filter((k) => s.includes(k)).sort((a, b) => b.length - a.length)[0]
      return DEFAULT_ROUTES[key] || DEFAULT_FALLBACK
    })
    vi.stubGlobal('fetch', deferredFetch)
    // Edit 1 (deny → ask) + Apply → PUT #1 is in flight with the FIRST value.
    fireEvent.change(select, { target: { value: 'ask' } })
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }))
    await waitFor(() => expect(pendingPuts).toHaveLength(1))
    expect(pendingPuts[0].body).toEqual({ ...RAW_PROFILE, network: { use: 'ask' } })
    // Mid-flight the panel shows the plain applying state — never the queued
    // indicator (no apply_config was sent, so no config_queued ACK can come).
    expect(screen.getByRole('button', { name: 'Applying…' })).toBeDisabled()
    expect(screen.queryByText('Queued — applying when idle…')).not.toBeInTheDocument()
    // Edit 2 lands while PUT #1 is still pending (permission entry selects stay
    // editable mid-flight). 'allow' is a policy the served vocabulary offers
    // for network/use, distinct from the persisted 'ask'.
    fireEvent.change(select, { target: { value: 'allow' } })
    expect(select.value).toBe('allow')
    // Resolve PUT #1 (server persisted 'ask') — the newer 'allow' edit must
    // NOT be swallowed by the echo: the tab stays on 'allow' and dirty.
    await act(async () => {
      pendingPuts[0].resolve(jsonOk(PERMISSIONS_RESPONSE({ ...RAW_PROFILE, network: { use: 'ask' } })))
    })
    await waitFor(() => expect(screen.getByRole('button', { name: 'Apply' })).toBeEnabled())
    expect(select.value).toBe('allow')
    expect(screen.getByText('Unsaved permission changes')).toBeInTheDocument()
    expect(screen.queryByText('Queued — applying when idle…')).not.toBeInTheDocument()
    // Clicking Apply again sends PUT #2 with the SECOND entry map.
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }))
    await waitFor(() => expect(pendingPuts).toHaveLength(2))
    expect(pendingPuts[1].body).toEqual({ ...RAW_PROFILE, network: { use: 'allow' } })
    // Resolving PUT #2 leaves the panel clean and matching the last edit.
    await act(async () => {
      pendingPuts[1].resolve(jsonOk(PERMISSIONS_RESPONSE({ ...RAW_PROFILE, network: { use: 'allow' } })))
    })
    await waitFor(() => expect(screen.getByRole('button', { name: 'Apply' })).toBeEnabled())
    expect(select.value).toBe('allow')
    expect(screen.queryByText('Unsaved permission changes')).not.toBeInTheDocument()
    // Sequential REST applies only — nothing ever routed to the busy-queue.
    expect(sendCommand).not.toHaveBeenCalled()
    expect(sendCommand).not.toHaveBeenCalledWith('apply_config', expect.anything())
  })

  it('PUTs permission edits immediately AND sends a permission-free apply_config when config edits are also pending', async () => {
    const fetchMock = globalThis.fetch
    const { sendCommand, container, rerender } = renderPanel()
    // Permission edit — Permissions tab (one ENTRY of the network entry map).
    const select = await openPermissionsTabLoaded()
    fireEvent.change(select, { target: { value: 'ask' } })
    expect(screen.getByText('Unsaved permission changes')).toBeInTheDocument()

    // Config edit — General tab (draft in the store; permissions NOT in it).
    fireEvent.click(screen.getByRole('button', { name: 'General' }))
    const temperature = container.querySelector('input[type="range"]')
    expect(temperature.value).toBe('0.7')
    fireEvent.change(temperature, { target: { value: '0.9' } })
    expect(screen.getByText('Unsaved changes')).toBeInTheDocument()
    expect(useStore.getState().sessionDrafts['s1'].temperature).toBe(0.9)
    expect(useStore.getState().sessionDrafts['s1'].session_permissions).toBeUndefined()

    // With config edits pending the apply still routes through apply_config
    // (only a PERMISSION-ONLY apply skips it) — but the permission PUT fires
    // first and lands immediately regardless of the controller's busy state.
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }))
    await waitFor(() => {
      expect(sendCommand).toHaveBeenCalledWith('apply_config', expect.anything())
    })

    const putCall = findPut(fetchMock)
    expect(putCall).toBeTruthy()
    expect(JSON.parse(putCall[1].body)).toEqual({ ...RAW_PROFILE, network: { use: 'ask' } })

    // apply_config carries the config draft only — never session_permissions.
    expect(sendCommand).toHaveBeenCalledWith('apply_config', {
      config: expect.not.objectContaining({ session_permissions: expect.anything() }),
    })
    const applyCall = sendCommand.mock.calls.find(([cmd]) => cmd === 'apply_config')
    expect(applyCall[1].config.mode).toBe('custom')
    expect(applyCall[1].config.temperature).toBe(0.9)

    // Backend echoes the applied config; SessionTab then re-renders ConfigPanel
    // with the new config prop — the pending draft is dropped on success.
    act(() => {
      useStore.getState().receiveConfigChanged('s1', {
        config: APPLIED_CONFIG,
        permissions: { network: { use: 'ask' } },
      })
    })
    rerender(panelElement(APPLIED_CONFIG, sendCommand))
    await waitFor(() => {
      expect(useStore.getState().sessionDrafts['s1']).toBeUndefined()
    })
    expect(screen.queryByText('Unsaved changes')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Apply' })).toBeEnabled()

    // The permission PUT echo became the applied baseline for the tab.
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }))
    const selectAfter = screen.getByTestId(NETWORK_USE)
    await waitFor(() => expect(selectAfter.value).toBe('ask'))
    expect(screen.queryByText('Unsaved permission changes')).not.toBeInTheDocument()
  })

  it('surfaces a failed permissions PUT (422) and aborts apply_config — Apply re-enabled, no draft write, edit stays dirty', async () => {
    const fetchMock = globalThis.fetch
    const { sendCommand } = renderPanel()
    await openPermissionsTabLoaded()
    // Pick a policy the stub refuses: git push → 'allow' is locked by workspace
    // policy, so this edit can never be persisted and handleApply must abort
    // before apply_config.
    const pushSelect = screen.getByTestId(GIT_PUSH)
    expect(pushSelect.value).toBe(RAW_PROFILE.git.push)
    fireEvent.change(pushSelect, { target: { value: 'allow' } })
    expect(pushSelect.value).toBe('allow')
    expect(screen.getByText('Unsaved permission changes')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Apply' }))

    // (1) The PUT failure surfaces with the server's joined detail.errors text.
    const joinedErrors = PUT_422_ERRORS.join('; ')
    let errorSpan
    await waitFor(() => {
      errorSpan = screen.getByText((content, node) => node.tagName === 'SPAN' && content.includes('Failed to save permissions: '))
      expect(errorSpan).toHaveTextContent(`Failed to save permissions: ${joinedErrors}`)
    })
    // The rendered span prefixes the message with the ⚠ icon.
    expect(errorSpan.textContent.replace(/\s+/g, ' ').trim()).toMatch(/^⚠ Failed to save permissions: /)

    // The refusal reached the stub with the edited entry map.
    const putCall = findPut(fetchMock)
    expect(putCall).toBeTruthy()
    expect(JSON.parse(putCall[1].body).git.push).toBe('allow')

    // (2) apply_config was never sent — the PUT failure aborts the apply.
    expect(sendCommand).not.toHaveBeenCalledWith('apply_config', expect.anything())
    expect(sendCommand).not.toHaveBeenCalled()

    // (3) Apply is re-enabled after the failure (isApplying cleared).
    expect(screen.getByRole('button', { name: 'Apply' })).toBeEnabled()

    // (4) The failed apply left no draft behind.
    expect(useStore.getState().sessionDrafts['s1']).toBeUndefined()

    // (5) The edit is still tab-local and unpersisted → the dirty label stays
    // and the entry select still shows the unpersisted policy.
    expect(screen.getByText('Unsaved permission changes')).toBeInTheDocument()
    expect(screen.getByTestId(GIT_PUSH).value).toBe('allow')
  })

  it('a permission save never revokes grains the UI did not show (ci/credential/visual round-trip untouched)', async () => {
    // The PUT is a FULL REPLACE: the body IS the whole stored sidecar, and the
    // backend coerces the omitted grains over its schema, filling them from its
    // safe defaults (banned/deny). This tab saves ONE entry of ONE resource, so
    // every other grain must travel at its ORIGINAL value: a grain missing from
    // the canonical key set (derived from the served vocabulary, see
    // ConfigPanel's sessionPermissionKeys) is dropped from the payload and
    // silently REVOKED by a save the operator made for another grain. Seed the
    // stored profile with granted ci/credential/visual entries and save an
    // unrelated edit.
    const GATE_RAW = {
      ...RAW_PROFILE,
      ci: { read: 'allow' },
      credential: { use: 'allow' },
      visual: { view: 'allow' },
    }
    const fetchMock = vi.fn(async (url, options) => {
      const s = String(url)
      if (s.includes('/api/session/s1/permissions')) {
        if (options && options.method === 'PUT') {
          return jsonOk(PERMISSIONS_RESPONSE(JSON.parse(options.body)))
        }
        return jsonOk(PERMISSIONS_RESPONSE(GATE_RAW))
      }
      const key = Object.keys(DEFAULT_ROUTES).filter((k) => s.includes(k)).sort((a, b) => b.length - a.length)[0]
      return DEFAULT_ROUTES[key] || DEFAULT_FALLBACK
    })
    vi.stubGlobal('fetch', fetchMock)

    renderPanel()
    const select = await openPermissionsTabLoaded()
    // The ONLY edit is the network `use` entry; the three other granted grains
    // are never touched.
    fireEvent.change(select, { target: { value: 'ask' } })
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }))

    await waitFor(() => expect(findPut(fetchMock)).toBeTruthy())
    await waitFor(() => expect(screen.getByRole('button', { name: 'Apply' })).toBeEnabled())

    const body = JSON.parse(findPut(fetchMock)[1].body)
    // The edit that was actually made...
    expect(body.network.use).toBe('ask')
    // ...and every other grain is present at its ORIGINAL value: not dropped
    // from the payload, never reset to the safe default.
    expect(body.ci.read).toBe('allow')
    expect(body.credential.use).toBe('allow')
    expect(body.visual.view).toBe('allow')
    expect(body.git).toEqual(RAW_PROFILE.git)
    expect(body.mcp).toEqual(RAW_PROFILE.mcp)
    // Exact payload: the stored grants plus the one edit, nothing invented.
    expect(body).toEqual({ ...GATE_RAW, network: { use: 'ask' } })
    // The save landed clean (no phantom dirty state from the extra grains).
    expect(screen.queryByText('Unsaved permission changes')).not.toBeInTheDocument()
  })

  it('PUTs a resource that exists ONLY in the SERVED vocabulary (the legacy nine-key list never had it)', async () => {
    // The canonical key set is DERIVED from GET /api/permission-vocab, never a
    // fixed list. ee_solver is a resource the served vocabulary names and this
    // tab renders NO row for -- its grant exists only in the stored raw map.
    // The PUT is a FULL REPLACE, so a resource missing from the key set is
    // dropped from the payload and the backend re-fills it from its safe
    // defaults: the retired fixed nine-key list silently REVOKED it on every
    // save the operator made for some other resource.
    useStore.setState({
      permissionVocab: {
        ...TEST_PERMISSION_VOCAB,
        ee_solver: {
          entries: [
            {
              name: 'use',
              label: 'start an EE solver job on the host',
              ask_meaningful: false,
              display_only: false,
            },
          ],
          policies: ENTRY_POLICIES.slice(),
          display_only: false,
        },
      },
    })
    const SOLVER_RAW = { ...RAW_PROFILE, ee_solver: { use: 'allow' } }
    const fetchMock = vi.fn(async (url, options) => {
      const s = String(url)
      if (s.includes('/api/session/s1/permissions')) {
        if (options && options.method === 'PUT') {
          return jsonOk(PERMISSIONS_RESPONSE(JSON.parse(options.body)))
        }
        return jsonOk(PERMISSIONS_RESPONSE(SOLVER_RAW))
      }
      const key = Object.keys(DEFAULT_ROUTES).filter((k) => s.includes(k)).sort((a, b) => b.length - a.length)[0]
      return DEFAULT_ROUTES[key] || DEFAULT_FALLBACK
    })
    vi.stubGlobal('fetch', fetchMock)

    renderPanel()
    const select = await openPermissionsTabLoaded()
    // The control for ee_solver NOW EXISTS: this tab's editor rows come from the
    // SERVED vocabulary, so the served-only resource gets a row like any other.
    // The PUT below still preserves ee_solver at its ORIGINAL stored value.
    expect(screen.getByTestId('perm-entry-ee_solver-use')).toBeInTheDocument()
    // Untouched profile is CLEAN: both sides of the dirty compare are projected
    // with the served key set, so the extra resource cannot pin it dirty.
    expect(screen.queryByText('Unsaved permission changes')).not.toBeInTheDocument()

    fireEvent.change(select, { target: { value: 'ask' } })
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }))
    await waitFor(() => expect(findPut(fetchMock)).toBeTruthy())
    await waitFor(() => expect(screen.getByRole('button', { name: 'Apply' })).toBeEnabled())

    const body = JSON.parse(findPut(fetchMock)[1].body)
    // The served-only resource travelled at its ORIGINAL stored value...
    expect(body.ee_solver).toEqual({ use: 'allow' })
    // ...beside the edit that was actually made, and nothing else was invented.
    expect(body).toEqual({ ...SOLVER_RAW, network: { use: 'ask' } })
    expect(screen.queryByText('Unsaved permission changes')).not.toBeInTheDocument()
  })

  it('keeps the LEGACY key set when the served vocabulary is UNAVAILABLE ({}) -- the PUT is never emptied', async () => {
    // {} is the endpoint's own failure return: UNKNOWN, not "no permissions".
    // Deriving the key set from it would empty every PUT payload and revoke
    // every grant, so the legacy list is the ONLY fallback -- and the dirty
    // compare keeps working against it, so the save still happens.
    const fetchMock = globalThis.fetch
    const { sendCommand } = renderPanel()
    const select = await openPermissionsTabLoaded()
    fireEvent.change(select, { target: { value: 'ask' } })
    expect(screen.getByText('Unsaved permission changes')).toBeInTheDocument()

    // The vocabulary becomes UNAVAILABLE before the save.
    act(() => { useStore.getState().setPermissionVocab({}) })
    expect(screen.queryByTestId(NETWORK_USE)).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: 'Apply' }))
    await waitFor(() => expect(findPut(fetchMock)).toBeTruthy())
    await waitFor(() => expect(screen.getByRole('button', { name: 'Apply' })).toBeEnabled())

    // Every legacy grain travelled at its stored value: nothing was dropped by
    // the unavailable vocabulary, and the edit still landed.
    const body = JSON.parse(findPut(fetchMock)[1].body)
    expect(body).toEqual({ ...RAW_PROFILE, network: { use: 'ask' } })
    expect(Object.keys(body).sort()).toEqual(Object.keys(RAW_PROFILE).sort())
    expect(sendCommand).not.toHaveBeenCalled()
  })

  it('store actions round-trip session drafts (setSessionDraft/clearSessionDraft)', () => {
    // Drafts carry config keys only — never session_permissions.
    const draft = { mode: 'custom', temperature: 0.9, system_prompt: 'Be nice' }
    act(() => { useStore.getState().setSessionDraft('x', draft) })
    expect(useStore.getState().sessionDrafts['x']).toEqual(draft)
    act(() => { useStore.getState().clearSessionDraft('x') })
    expect(useStore.getState().sessionDrafts['x']).toBeUndefined()
  })
})
