// @vitest-environment jsdom
/*
 * ConfigPanelDraft.test.jsx — ConfigPanel draft persistence against the
 * disk-pure permissions flow.
 *
 * Permissions no longer live in the draft: the Permissions tab is REST-driven
 * (GET/PUT /api/session/{id}/permissions, see the session-permission route in
 * stubBackend) and edits stay TAB-LOCAL. The store draft (sessionDrafts) only
 * carries the 13 non-permission config keys, so it survives tab switches that
 * unmount the panel and is cleared when an apply succeeds. Renders the REAL
 * ConfigPanel with a stubbed global fetch (same pattern as
 * ConfigPanel.test.jsx / SessionSidebar.test.jsx).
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

// Raw grant map the backend stores for session s1. Canonical safe-default grant
// map matching useStore's PERMISSION_DEFAULTS (git/filesystem read, container
// false, network/mcp/host_bash banned).
const RAW_PROFILE = {
  filesystem: 'read',
  network: 'banned',
  container: false,
  git: 'read',
  mcp: 'banned',
  host_bash: 'banned',
}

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
        // Deterministic refusal sentinel: the container grant is locked by
        // workspace policy, so PUTs carrying container:true fail with HTTP
        // 422. The default profile (RAW_PROFILE) and test 4's successful PUT
        // both carry container:false, so only this test hits the refusal.
        if (sent.container === true) {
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
// intentionally differs from the REST profile the GET returns (network
// 'banned'), so tests can wait for the REST load to land before editing.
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

// Click the Permissions tab; return the Network <select> (the label's wrapping
// div contains exactly one select).
function openPermissionsTab() {
  fireEvent.click(screen.getByRole('button', { name: 'Permissions' }))
  const networkLabel = screen.getByText('Network')
  return networkLabel.closest('div').querySelector('select')
}

// Open the Permissions tab and wait until the session GET has resolved:
// permission edits are a no-op until a REST source is loaded, and the loaded
// select shows RAW_PROFILE.network ('banned'), not the 'write' fallback.
async function openPermissionsTabLoaded() {
  const select = openPermissionsTab()
  await waitFor(() => expect(select.value).toBe(RAW_PROFILE.network))
  return select
}

beforeEach(() => {
  useStore.getState().reset()
  useStore.setState({ permissionDefaults: { ...TEST_PERMISSION_DEFAULTS } })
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
    // The server profile (network 'banned') is re-fetched from the GET; the
    // lost tab-local 'ask' never entered the store draft.
    expect(select2.value).toBe(RAW_PROFILE.network)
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
    await waitFor(() => expect(select.value).toBe(RAW_PROFILE.network))
    expect(screen.queryByText('Unsaved permission changes')).not.toBeInTheDocument()
    expect(screen.queryByText('Unsaved changes')).not.toBeInTheDocument()

    // Reactivated: the tab is clean and shows the stored sidecar, not 'ask'.
    rerender(panelElement(BASE_CONFIG, sendCommand, true))
    await waitFor(() => expect(select.value).toBe(RAW_PROFILE.network))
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

    // The PUT carried the full edited raw map...
    const putCall = fetchMock.mock.calls.find(
      ([url, opts]) => String(url).includes('/api/session/s1/permissions') && opts && opts.method === 'PUT'
    )
    expect(putCall).toBeTruthy()
    expect(JSON.parse(putCall[1].body)).toEqual({ ...RAW_PROFILE, network: 'ask' })

    // ...and that is the WHOLE apply: no config-level change is pending, so
    // apply_config is never sent — the save is immediate (REST) and can never
    // enter the apply_config busy-queue.
    expect(sendCommand).not.toHaveBeenCalled()
    expect(sendCommand).not.toHaveBeenCalledWith('apply_config', expect.anything())

    // The PUT echo became the applied baseline: dirty labels cleared, Network
    // shows the persisted value, no draft was created (permissions never live
    // in the draft).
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
    const putCall = fetchMock.mock.calls.find(
      ([url, opts]) => String(url).includes('/api/session/s1/permissions') && opts && opts.method === 'PUT'
    )
    expect(putCall).toBeUndefined()

    // The config change itself still travels: apply_config, permission-free.
    const applyCall = sendCommand.mock.calls.find(([cmd]) => cmd === 'apply_config')
    expect(applyCall[1].config.temperature).toBe(0.9)
    expect(applyCall[1].config.session_permissions).toBeUndefined()
  })

  it('clears the permissions dirty state after a successful PUT even when the GET raw carries a non-canonical legacy key', async () => {
    // The stored profile carries a legacy `system` grant next to the six
    // canonical keys: the GET returns it, but the PUT may send canonical keys
    // only (see CANONICAL_SESSION_PERMISSION_KEYS). Seeding the applied baseline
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
    const putCall = fetchMock.mock.calls.find(
      ([url, opts]) => String(url).includes('/api/session/s1/permissions') && opts && opts.method === 'PUT'
    )
    expect(putCall).toBeTruthy()
    expect(JSON.parse(putCall[1].body)).toEqual({ ...RAW_PROFILE, network: 'ask' })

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
    // Edit 1 (banned → ask) + Apply → PUT #1 is in flight with the FIRST value.
    fireEvent.change(select, { target: { value: 'ask' } })
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }))
    await waitFor(() => expect(pendingPuts).toHaveLength(1))
    expect(pendingPuts[0].body).toEqual({ ...RAW_PROFILE, network: 'ask' })
    // Mid-flight the panel shows the plain applying state — never the queued
    // indicator (no apply_config was sent, so no config_queued ACK can come).
    expect(screen.getByRole('button', { name: 'Applying…' })).toBeDisabled()
    expect(screen.queryByText('Queued — applying when idle…')).not.toBeInTheDocument()
    // Edit 2 lands while PUT #1 is still pending (permission selects stay
    // editable mid-flight). 'outbound' is a valid network level distinct from
    // the persisted 'ask' (and from the 'write' display-only fallback).
    fireEvent.change(select, { target: { value: 'outbound' } })
    expect(select.value).toBe('outbound')
    // Resolve PUT #1 (server persisted 'ask') — the newer 'outbound' edit must
    // NOT be swallowed by the echo: the tab stays on 'outbound' and dirty.
    await act(async () => {
      pendingPuts[0].resolve(jsonOk(PERMISSIONS_RESPONSE({ ...RAW_PROFILE, network: 'ask' })))
    })
    await waitFor(() => expect(screen.getByRole('button', { name: 'Apply' })).toBeEnabled())
    expect(select.value).toBe('outbound')
    expect(screen.getByText('Unsaved permission changes')).toBeInTheDocument()
    expect(screen.queryByText('Queued — applying when idle…')).not.toBeInTheDocument()
    // Clicking Apply again sends PUT #2 with the SECOND value (full map).
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }))
    await waitFor(() => expect(pendingPuts).toHaveLength(2))
    expect(pendingPuts[1].body).toEqual({ ...RAW_PROFILE, network: 'outbound' })
    // Resolving PUT #2 leaves the panel clean and matching the last edit.
    await act(async () => {
      pendingPuts[1].resolve(jsonOk(PERMISSIONS_RESPONSE({ ...RAW_PROFILE, network: 'outbound' })))
    })
    await waitFor(() => expect(screen.getByRole('button', { name: 'Apply' })).toBeEnabled())
    expect(select.value).toBe('outbound')
    expect(screen.queryByText('Unsaved permission changes')).not.toBeInTheDocument()
    // Sequential REST applies only — nothing ever routed to the busy-queue.
    expect(sendCommand).not.toHaveBeenCalled()
    expect(sendCommand).not.toHaveBeenCalledWith('apply_config', expect.anything())
  })

  it('PUTs permission edits immediately AND sends a permission-free apply_config when config edits are also pending', async () => {
    const fetchMock = globalThis.fetch
    const { sendCommand, container, rerender } = renderPanel()
    // Permission edit — Permissions tab.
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

    const putCall = fetchMock.mock.calls.find(
      ([url, opts]) => String(url).includes('/api/session/s1/permissions') && opts && opts.method === 'PUT'
    )
    expect(putCall).toBeTruthy()
    expect(JSON.parse(putCall[1].body)).toEqual({ ...RAW_PROFILE, network: 'ask' })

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
        permissions: { network: 'ask' },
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
    const selectAfter = screen.getByText('Network').closest('div').querySelector('select')
    await waitFor(() => expect(selectAfter.value).toBe('ask'))
    expect(screen.queryByText('Unsaved permission changes')).not.toBeInTheDocument()
  })

  it('surfaces a failed permissions PUT (422) and aborts apply_config — Apply re-enabled, no draft write, edit stays dirty', async () => {
    const fetchMock = globalThis.fetch
    const { sendCommand, container } = renderPanel()
    await openPermissionsTabLoaded()
    // Flip the container grant on (RAW_PROFILE.container is false): the stub
    // refuses any PUT carrying container:true with 422, so this edit can never
    // be persisted and handleApply must abort before apply_config.
    const checkbox = container.querySelector('.toggle-switch input[type="checkbox"]')
    expect(checkbox.checked).toBe(false)
    fireEvent.click(checkbox)
    expect(checkbox.checked).toBe(true)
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

    // The refusal reached the stub with the edited raw map (container:true).
    const putCall = fetchMock.mock.calls.find(
      ([url, opts]) => String(url).includes('/api/session/s1/permissions') && opts && opts.method === 'PUT'
    )
    expect(putCall).toBeTruthy()
    expect(JSON.parse(putCall[1].body).container).toBe(true)

    // (2) apply_config was never sent — the PUT failure aborts the apply.
    expect(sendCommand).not.toHaveBeenCalledWith('apply_config', expect.anything())
    expect(sendCommand).not.toHaveBeenCalled()

    // (3) Apply is re-enabled after the failure (isApplying cleared).
    expect(screen.getByRole('button', { name: 'Apply' })).toBeEnabled()

    // (4) The failed apply left no draft behind.
    expect(useStore.getState().sessionDrafts['s1']).toBeUndefined()

    // (5) The edit is still tab-local and unpersisted → the dirty label stays.
    expect(screen.getByText('Unsaved permission changes')).toBeInTheDocument()
    expect(container.querySelector('.toggle-switch input[type="checkbox"]').checked).toBe(true)
  })

  it('a permission save never revokes grains the UI did not show (ci/credential/visual round-trip untouched)', async () => {
    // The PUT is a FULL REPLACE: the body IS the whole stored sidecar, and the
    // backend coerces the omitted grains over its schema, filling them from its
    // safe defaults (banned). This tab renders controls for six grains only, so
    // a grain missing from CANONICAL_SESSION_PERMISSION_KEYS is dropped from the
    // payload and silently REVOKED by a save the operator made for another
    // grain. Seed the stored profile with non-banned ci/credential/visual grants
    // and save an unrelated edit.
    const GATE_RAW = { ...RAW_PROFILE, ci: 'read', credential: 'use', visual: 'view' }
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
    // The ONLY edit is network; the three unshown grains are never touched.
    fireEvent.change(select, { target: { value: 'ask' } })
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }))

    const findPut = () => fetchMock.mock.calls.find(
      ([url, opts]) => String(url).includes('/api/session/s1/permissions') && opts && opts.method === 'PUT'
    )
    await waitFor(() => expect(findPut()).toBeTruthy())
    await waitFor(() => expect(screen.getByRole('button', { name: 'Apply' })).toBeEnabled())

    const body = JSON.parse(findPut()[1].body)
    // The edit that was actually made...
    expect(body.network).toBe('ask')
    // ...and every unshown grain is present at its ORIGINAL value: not dropped
    // from the payload, never reset to the safe default 'banned'.
    expect(body.ci).toBe('read')
    expect(body.credential).toBe('use')
    expect(body.visual).toBe('view')
    // Exact payload: the stored grants plus the one edit, nothing invented.
    expect(body).toEqual({ ...GATE_RAW, network: 'ask' })
    // The save landed clean (no phantom dirty state from the extra keys).
    expect(screen.queryByText('Unsaved permission changes')).not.toBeInTheDocument()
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
