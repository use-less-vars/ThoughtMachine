// @vitest-environment jsdom
/*
 * PermissionPillLive.test.jsx — the effective-permission pill repaints from
 * the STORE, with no refetch and no new props.
 *
 * The defect this pins: the pill could be fed the tab-local REST snapshot
 * (`sessionPerms.effective`, only refreshed by ConfigPanel's own GET/PUT), so a
 * grant revoked from another tab — delivered as a `permissions_changed`
 * websocket frame — left the pill lit.  ConfigPanel now passes
 * `effectivePermissions={null}` in exactly this situation and the pill must
 * follow `receivePermissionsChanged` instead.
 *
 * So: mount ONCE with effectivePermissions={null}, patch the store the way the
 * frame handler does, and require the rendered text to change.  There is no
 * second render call and no fetch — a component that caches the value in state
 * or reads the prop only at mount fails here.
 *
 * Matches the existing component-test pattern (SessionSidebar.test.jsx): the
 * real component, the real useStore, and a stubbed global fetch so the sibling
 * worker/container panels do not reach the network (absent in this sandbox).
 */

import React from 'react'
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, act, cleanup } from '@testing-library/react'

import SessionWorkspaceTab from '../SessionWorkspaceTab'
import useStore from '../../store/useStore'

const SID = 's1'

beforeEach(() => {
  // Sibling panels fetch on mount; answer with empty collections.
  vi.stubGlobal('fetch', vi.fn(async () => ({
    ok: true,
    status: 200,
    json: async () => ({ workers: [], containers: [], items: [], entries: [] }),
  })))
  useStore.setState({
    sessionConfigs: {
      [SID]: { permissions: { host_bash: 'allow' }, raw: {}, permissionsResolvedAt: 'T0' },
    },
    permissionDefaults: {},
  })
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('effective-permission pill follows the store', () => {
  it('repaints host_bash allow -> banned on a permissions_changed store patch', async () => {
    render(
      <SessionWorkspaceTab
        workspaceId="ws1"
        sessionId={SID}
        effectivePermissions={null}
        isActive={false}
      />
    )

    // The pill element carries the raw value in `title` and the label in the
    // (multi-node) text, so match on the stable title attribute.
    expect(screen.getByTitle('Host Bash: allow')).toBeTruthy()
    expect(screen.queryByTitle('Host Bash: banned')).toBeNull()

    const fetchCallsAfterMount = fetch.mock.calls.length

    // Same entry point the websocket frame handler uses (SessionTab.jsx) and the
    // GET/PUT echo uses (ConfigPanel.jsx): ONE writer.
    act(() => {
      useStore.getState().receivePermissionsChanged(SID, {
        permissions: { host_bash: 'banned' },
        raw: {},
        resolved_at: 'T1',
      })
    })

    // The pill label is DERIVED (effectivePermissionLabel): a level-axis `banned`
    // and a boolean-axis `false` are one denial, so both pills read 'Disabled' --
    // the same word the effective column prints. `title` keeps the raw token.
    expect(screen.getByTitle('Host Bash: banned').textContent).toContain('Disabled')
    expect(screen.queryByTitle('Host Bash: allow')).toBeNull()
    // The repaint came from the store patch alone: the element is still the same
    // mount, no new props, no refetch (fetch count is unchanged).
    expect(fetch.mock.calls.length).toBe(fetchCallsAfterMount)
  })
})
