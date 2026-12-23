// @vitest-environment jsdom
/*
 * workspaceStore.test.js — workspace store tests (Phase 4).
 *
 * The store (src/store/workspaceStore.js) is the REAL API-wired Zustand store
 * for the Workspace Panel. Tests use the real store + a stubbed global fetch
 * (same pattern as useStore.test.js / SessionTab.test.jsx).
 *
 * DEVIATIONS FROM THE ORIGINAL SPEC (matched to real code):
 *   - Spec named startContainer/stopContainer/fetchDockerHealth. Real API:
 *     containerAction(id, name, 'start'|'stop'|'remove') and dockerAvailable
 *     is derived inside fetchWorkspaceConfig from GET /api/health/containers.
 *   - Spec: updateWorkspaceConfig "reverts on failure". Real code performs the
 *     optimistic merge and, on worker-persist failure, ONLY sets store.error —
 *     it does NOT revert. The test documents that reality.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import useWorkspaceStore from '../workspaceStore'
import useStore from '../useStore'
import useSessionTabsStore from '../../sessionTabsStore'

// ---------------------------------------------------------------------------
// fetch stubs
// ---------------------------------------------------------------------------
function jsonOk(data, status = 200) {
  return { ok: true, status, json: async () => data, text: async () => JSON.stringify(data) }
}

function jsonErr(detail, status = 500) {
  return { ok: false, status, json: async () => ({ detail }), text: async () => JSON.stringify({ detail }) }
}

// Routes: substring -> response (longest key wins, so specific endpoints
// always beat generic ones regardless of insertion order).
function stubFetchByUrl(routes) {
  const fetchMock = vi.fn(async (url, options) => {
    const key = Object.keys(routes)
      .filter((k) => String(url).includes(k))
      .sort((a, b) => b.length - a.length)[0]
    if (!key) return jsonErr(`unexpected url: ${url}`)
    const resp = routes[key]
    return typeof resp === 'function' ? resp(url, options) : resp
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

const CONFIG_ROUTES = {
  '/api/workspace/list': jsonOk([{ id: 'ws-1', label: 'Code Development', root: '/root' }]),
  '/api/workspace/ws-1/effective_permissions': jsonOk({
    effective_permissions: {
      filesystem: 'read',
      network: 'banned',
      git: 'write',
      mcp: 'banned',
      host_bash: 'banned',
      container: true,
    },
    // The endpoint reports the workspace ceiling SEPARATELY from the effective
    // values, listing only the resources the ceiling actually restricted.
    // filesystem is capped at 'write' (its effective is the lower 'read').
    workspace_ceiling: { filesystem: 'write' },
    contradictions: [],
  }),
  '/api/health/containers': jsonOk({ docker: 'reachable' }),
  '/api/workspace/ws-1/workers': jsonOk([{ name: 'w1', runtime_status: 'ready', system_prompt: 'p', tools: ['FileEditor'] }]),
  '/api/workspace/ws-1/containers': jsonOk({ containers: [{ name: 'c1', state: 'running' }] }),
  '/api/session/list': jsonOk([{ session_id: 's1' }]),
}

beforeEach(() => {
  localStorage.clear()
  useWorkspaceStore.getState().reset()
  useSessionTabsStore.setState({ byWorkspace: {} })
  // The served permission vocabulary is a global store slice: start EVERY test
  // from the UNAVAILABLE {} (the legacy-six fallback) unless a test seeds it.
  useStore.setState({ permissionVocab: {} })
})

afterEach(() => {
  useStore.setState({ permissionVocab: {} })
  vi.unstubAllGlobals()
})

// ==========================================================================
// fetchWorkspaces — GET /api/workspace/list
// ==========================================================================
describe('fetchWorkspaces', () => {
  it('populates workspaceList from GET /api/workspace/list', async () => {
    stubFetchByUrl({
      '/api/workspace/list': jsonOk([
        { id: 'ws-1', label: 'Alpha', root: '/alpha' },
        { id: 'ws-2', root: '/beta' },
      ]),
    })
    await useWorkspaceStore.getState().fetchWorkspaces()
    const st = useWorkspaceStore.getState()
    expect(st.workspaceList).toEqual([
      { id: 'ws-1', name: 'Alpha', path: '/alpha', root: '/alpha' },
      { id: 'ws-2', name: 'ws-2', path: '/beta', root: '/beta' },
    ])
    expect(st.isLoading).toBe(false)
    expect(st.error).toBe('')
  })

  it('falls back to the demo workspaces and sets error on failure', async () => {
    stubFetchByUrl({ '/api/workspace/list': jsonErr('boom') })
    await useWorkspaceStore.getState().fetchWorkspaces()
    const st = useWorkspaceStore.getState()
    expect(st.workspaceList.map((w) => w.id)).toEqual(['ws-demo-dev', 'ws-demo-writing'])
    expect(st.error).toBe('boom')
    expect(st.isLoading).toBe(false)
  })
})

// ==========================================================================
// clearError
// ==========================================================================
describe('clearError', () => {
  it('clears the store-level error set by a failed fetch', async () => {
    stubFetchByUrl({ '/api/workspace/list': jsonErr('boom') })
    await useWorkspaceStore.getState().fetchWorkspaces()
    expect(useWorkspaceStore.getState().error).toBe('boom')
    useWorkspaceStore.getState().clearError()
    expect(useWorkspaceStore.getState().error).toBe('')
  })
})

// ==========================================================================
// createWorkspace — local-only creation from a purpose definition
// ==========================================================================
describe('createWorkspace', () => {
  it('builds the workspace from the purpose, prepends it to the list and returns its id', () => {
    const id = useWorkspaceStore.getState().createWorkspace('code-development')
    expect(id).toMatch(/^ws-/)
    const st = useWorkspaceStore.getState()
    expect(st.workspaceList[0].id).toBe(id)
    expect(st.workspaceList[0].name).toBe('Code Development')
    expect(st.currentWorkspace.id).toBe(id)
    expect(st.safetyAdvisory.status).toBe('green') // Low risk
  })

  it('returns null for an unknown purpose id and changes nothing', () => {
    const before = useWorkspaceStore.getState().workspaceList.length
    expect(useWorkspaceStore.getState().createWorkspace('nope')).toBeNull()
    expect(useWorkspaceStore.getState().workspaceList.length).toBe(before)
    expect(useWorkspaceStore.getState().currentWorkspace).toBeNull()
  })

  it('marks the container ceiling as the boolean true, not the string "enabled"', () => {
    // container is the one boolean resource in the canonical backend catalog
    // (security/resource_catalog.py: RESOURCE_CATALOG.container === [True, False]),
    // so its ceiling is a boolean, never the display string 'enabled'.
    useWorkspaceStore.getState().createWorkspace('hardware-hacking')
    const st = useWorkspaceStore.getState()
    const perm = st.currentWorkspace.permissions.find((p) => p.name === 'container')
    expect(perm).toBeTruthy()
    expect(perm.ceiling).toBe(true)
  })

  it('never invents a ceiling the purpose preset did not state (no PERMISSION_CEILINGS table)', () => {
    useWorkspaceStore.getState().createWorkspace('code-development')
    const perms = useWorkspaceStore.getState().currentWorkspace.permissions
    expect(perms.length).toBeGreaterThan(0)
    // A purpose preset states ONE value per resource; the old table claimed a
    // hardcoded 'write' cap on top of it.
    for (const perm of perms) expect(perm.ceiling).toBe(perm.effective)
  })
})

// ==========================================================================
// fetchWorkspaceConfig — loads list + permissions + health + workers +
// containers + sessions for one workspace
// ==========================================================================
describe('fetchWorkspaceConfig', () => {
  it('sets currentWorkspace with permissions, workers, containers, sessions and dockerAvailable', async () => {
    // Seed a list entry with a root so the containers endpoint is queried.
    useWorkspaceStore.setState({ workspaceList: [{ id: 'ws-1', name: 'WS One', root: '/root' }] })
    stubFetchByUrl(CONFIG_ROUTES)
    await useWorkspaceStore.getState().fetchWorkspaceConfig('ws-1')
    const st = useWorkspaceStore.getState()
    expect(st.currentWorkspace.id).toBe('ws-1')
    expect(st.currentWorkspace.name).toBe('Code Development')
    expect(st.currentWorkspace.permissions.map((p) => p.name)).toEqual([
      'git', 'filesystem', 'container', 'network', 'mcp', 'host_bash',
    ])
    const filesystemPerm = st.currentWorkspace.permissions.find((p) => p.name === 'filesystem')
    // ceiling comes from the response workspace_ceiling, NOT echoed from the
    // effective value ('read').
    expect(filesystemPerm.ceiling).toBe('write')
    expect(filesystemPerm.effective).toBe('read')
    const containerPerm = st.currentWorkspace.permissions.find((p) => p.name === 'container')
    // container is absent from workspace_ceiling → undefined ceiling (the panel
    // renders its em-dash placeholder); effective passes through as-is.
    expect(containerPerm.ceiling).toBeUndefined()
    expect(containerPerm.effective).toBe(true)
    expect(st.currentWorkspace.workers).toEqual([
      expect.objectContaining({ name: 'w1', runtimeStatus: 'ready', systemPrompt: 'p' }),
    ])
    expect(st.currentWorkspace.containers).toEqual([{ name: 'c1', state: 'running' }])
    expect(st.currentWorkspace.sessions).toEqual([{ session_id: 's1' }])
    expect(st.containerStatus).toEqual({ c1: 'running' })
    expect(st.dockerAvailable).toBe(true)
    expect(st.isLoading).toBe(false)
    expect(st.error).toBe('')
  })

  it('sets dockerAvailable=false when health reports not reachable', async () => {
    useWorkspaceStore.setState({ workspaceList: [{ id: 'ws-1', root: '' }] })
    stubFetchByUrl({ ...CONFIG_ROUTES, '/api/health/containers': jsonOk({ docker: 'down' }) })
    await useWorkspaceStore.getState().fetchWorkspaceConfig('ws-1')
    expect(useWorkspaceStore.getState().dockerAvailable).toBe(false)
  })

  it('keeps dockerAvailable=null (unverified) when the health fetch fails', async () => {
    useWorkspaceStore.setState({ workspaceList: [{ id: 'ws-1', root: '' }] })
    stubFetchByUrl({ ...CONFIG_ROUTES, '/api/health/containers': jsonErr('down') })
    await useWorkspaceStore.getState().fetchWorkspaceConfig('ws-1')
    expect(useWorkspaceStore.getState().dockerAvailable).toBeNull()
  })

  it('passes the active session id as a session_id query param (session-scoped fetch)', async () => {
    useWorkspaceStore.setState({ workspaceList: [{ id: 'ws-1', name: 'WS One', root: '/root' }] })
    useSessionTabsStore.setState({
      byWorkspace: {
        'ws-1': { tabs: [{ sessionId: 'sess-42', title: 'T' }], activeSessionId: 'sess-42' },
      },
    })
    const fetchMock = stubFetchByUrl(CONFIG_ROUTES)
    await useWorkspaceStore.getState().fetchWorkspaceConfig('ws-1')
    const urls = fetchMock.mock.calls.map(([url]) => String(url))
    expect(urls.some((u) => u.includes('/effective_permissions?session_id=sess-42'))).toBe(true)
    expect(useWorkspaceStore.getState().currentWorkspace.permissionsSessionScoped).toBe(true)
  })

  it('omits session_id and flags permissionsSessionScoped=false when no session is active', async () => {
    useWorkspaceStore.setState({ workspaceList: [{ id: 'ws-1', name: 'WS One', root: '/root' }] })
    const fetchMock = stubFetchByUrl(CONFIG_ROUTES)
    await useWorkspaceStore.getState().fetchWorkspaceConfig('ws-1')
    const urls = fetchMock.mock.calls.map(([url]) => String(url))
    expect(urls.some((u) => u.includes('/effective_permissions?session_id='))).toBe(false)
    expect(urls.some((u) => u.endsWith('/api/workspace/ws-1/effective_permissions'))).toBe(true)
    expect(useWorkspaceStore.getState().currentWorkspace.permissionsSessionScoped).toBe(false)
  })

  it('takes the ceiling column from the response workspace_ceiling, not the effective value', async () => {
    useWorkspaceStore.setState({ workspaceList: [{ id: 'ws-1', name: 'WS One', root: '/root' }] })
    stubFetchByUrl(CONFIG_ROUTES)
    await useWorkspaceStore.getState().fetchWorkspaceConfig('ws-1')
    const filesystem = useWorkspaceStore
      .getState()
      .currentWorkspace.permissions.find((p) => p.name === 'filesystem')
    expect(filesystem.ceiling).toBe('write') // from workspace_ceiling
    expect(filesystem.effective).toBe('read') // from effective_permissions
  })

  it('leaves every ceiling undefined when workspace_ceiling is a present-but-empty object', async () => {
    useWorkspaceStore.setState({ workspaceList: [{ id: 'ws-1', name: 'WS One', root: '/root' }] })
    stubFetchByUrl({
      ...CONFIG_ROUTES,
      '/api/workspace/ws-1/effective_permissions': jsonOk({
        effective_permissions: { git: 'write', filesystem: 'read', container: true },
        workspace_ceiling: {},
        contradictions: [],
      }),
    })
    await useWorkspaceStore.getState().fetchWorkspaceConfig('ws-1')
    const perms = useWorkspaceStore.getState().currentWorkspace.permissions
    // {} ⇒ the ceiling restricted nothing ⇒ no per-resource ceiling (the panel
    // renders its em-dash placeholder instead of echoing the effective value).
    expect(perms.length).toBeGreaterThan(0)
    expect(perms.every((p) => p.ceiling === undefined)).toBe(true)
    expect(perms.find((p) => p.name === 'git').effective).toBe('write')
  })

  it('passes non-boolean effective values through unchanged (no container coercion)', async () => {
    useWorkspaceStore.setState({ workspaceList: [{ id: 'ws-1', name: 'WS One', root: '/root' }] })
    stubFetchByUrl({
      ...CONFIG_ROUTES,
      '/api/workspace/ws-1/effective_permissions': jsonOk({
        effective_permissions: { container: 'banned', filesystem: 'read' },
        workspace_ceiling: {},
        contradictions: [],
      }),
    })
    await useWorkspaceStore.getState().fetchWorkspaceConfig('ws-1')
    const container = useWorkspaceStore
      .getState()
      .currentWorkspace.permissions.find((p) => p.name === 'container')
    // The old store coerced container with `=== true` (→ false); non-boolean
    // values now pass straight through.
    expect(container.effective).toBe('banned')
  })

  it('consumes the response contradictions and carries them on the workspace', async () => {
    useWorkspaceStore.setState({ workspaceList: [{ id: 'ws-1', name: 'WS One', root: '/root' }] })
    const contradictions = [
      {
        resource: 'network',
        session_value: 'read',
        workspace_value: 'banned',
        reason: 'session exceeds workspace ceiling',
        guidance: 'lower network back to banned',
      },
    ]
    stubFetchByUrl({
      ...CONFIG_ROUTES,
      '/api/workspace/ws-1/effective_permissions': jsonOk({
        effective_permissions: { network: 'read' },
        workspace_ceiling: { network: 'banned' },
        contradictions,
      }),
    })
    await useWorkspaceStore.getState().fetchWorkspaceConfig('ws-1')
    expect(useWorkspaceStore.getState().currentWorkspace.permissionContradictions).toEqual(contradictions)
  })

  it('defaults contradictions to an empty list when the response omits the field', async () => {
    useWorkspaceStore.setState({ workspaceList: [{ id: 'ws-1', name: 'WS One', root: '/root' }] })
    stubFetchByUrl({
      ...CONFIG_ROUTES,
      '/api/workspace/ws-1/effective_permissions': jsonOk({
        effective_permissions: { git: 'write' },
        workspace_ceiling: {},
      }),
    })
    await useWorkspaceStore.getState().fetchWorkspaceConfig('ws-1')
    expect(useWorkspaceStore.getState().currentWorkspace.permissionContradictions).toEqual([])
  })
})

// ==========================================================================
// permission rows — the SERVED permission vocabulary names and orders the row
// set (the legacy six are the UNAVAILABLE fallback only)
// ==========================================================================
// The served shape (GET /api/permission-vocab) is keyed by resource name. ci,
// credential and tty are outside the legacy six: `ci` and `credential` are real
// grains the backend serves, `tty` is a display-only row.
const SERVED_VOCAB = {
  git: { entries: [{ name: 'read', label: 'Read' }], policies: ['deny', 'ask', 'allow'], display_only: false },
  ci: { entries: [{ name: 'read', label: 'Read' }], policies: ['deny', 'ask', 'allow'], display_only: false },
  credential: { entries: [{ name: 'use', label: 'Use' }], policies: ['deny', 'ask', 'allow'], display_only: false },
  tty: { entries: [], policies: [], display_only: true },
}

const VOCAB_ROUTES = {
  ...CONFIG_ROUTES,
  '/api/workspace/ws-1/effective_permissions': jsonOk({
    effective_permissions: {
      git: 'write',
      ci: 'read',
      credential: 'banned',
      tty: 'ask',
      filesystem: 'read',
    },
    workspace_ceiling: { ci: 'read' },
    contradictions: [],
  }),
}

describe('permission rows from the served vocabulary', () => {
  it('lists exactly the SERVED resources, in served order, including resources outside the legacy six', async () => {
    useStore.setState({ permissionVocab: SERVED_VOCAB })
    useWorkspaceStore.setState({ workspaceList: [{ id: 'ws-1', label: 'Code Development', root: '/root' }] })
    stubFetchByUrl(VOCAB_ROUTES)
    await useWorkspaceStore.getState().fetchWorkspaceConfig('ws-1')
    const rows = useWorkspaceStore.getState().currentWorkspace.permissions
    expect(rows.map((p) => p.name)).toEqual(['git', 'ci', 'credential', 'tty'])
    // values still pass through as-is; ceiling from workspace_ceiling only
    expect(rows).toEqual([
      { name: 'git', ceiling: undefined, effective: 'write' },
      { name: 'ci', ceiling: 'read', effective: 'read' },
      { name: 'credential', ceiling: undefined, effective: 'banned' },
      { name: 'tty', ceiling: undefined, effective: 'ask' },
    ])
  })

  it('falls back to the legacy six in canonical order while the vocabulary is UNAVAILABLE', async () => {
    expect(useStore.getState().permissionVocab).toEqual({})
    useWorkspaceStore.setState({ workspaceList: [{ id: 'ws-1', label: 'Code Development', root: '/root' }] })
    stubFetchByUrl(VOCAB_ROUTES)
    await useWorkspaceStore.getState().fetchWorkspaceConfig('ws-1')
    const rows = useWorkspaceStore.getState().currentWorkspace.permissions
    expect(rows.map((p) => p.name)).toEqual([
      'git', 'filesystem', 'container', 'network', 'mcp', 'host_bash',
    ])
  })

  it('recomputes the rows when the vocabulary lands AFTER the fetch, with no second request', async () => {
    useWorkspaceStore.setState({ workspaceList: [{ id: 'ws-1', label: 'Code Development', root: '/root' }] })
    const fetchMock = stubFetchByUrl(VOCAB_ROUTES)
    await useWorkspaceStore.getState().fetchWorkspaceConfig('ws-1')
    expect(useWorkspaceStore.getState().currentWorkspace.permissions.map((p) => p.name)).toEqual([
      'git', 'filesystem', 'container', 'network', 'mcp', 'host_bash',
    ])
    const callsAfterFetch = fetchMock.mock.calls.length

    // The vocab arrives late (the normal boot order: GET /api/permission-vocab
    // resolves after the workspace config).
    useStore.setState({ permissionVocab: SERVED_VOCAB })

    expect(useWorkspaceStore.getState().currentWorkspace.permissions.map((p) => p.name)).toEqual([
      'git', 'ci', 'credential', 'tty',
    ])
    const ci = useWorkspaceStore.getState().currentWorkspace.permissions.find((p) => p.name === 'ci')
    expect(ci).toEqual({ name: 'ci', ceiling: 'read', effective: 'read' })
    // No extra network request: the rows were recomputed from the raw maps.
    expect(fetchMock.mock.calls.length).toBe(callsAfterFetch)
  })

  it('keeps NO rows when effective_permissions could not be read, even after the vocabulary arrives (Contract 5)', async () => {
    useWorkspaceStore.setState({ workspaceList: [{ id: 'ws-1', label: 'Code Development', root: '/root' }] })
    stubFetchByUrl({
      ...VOCAB_ROUTES,
      '/api/workspace/ws-1/effective_permissions': jsonErr('permissions unavailable', 500),
    })
    await useWorkspaceStore.getState().fetchWorkspaceConfig('ws-1')
    expect(useWorkspaceStore.getState().currentWorkspace.permissions).toEqual([])

    useStore.setState({ permissionVocab: SERVED_VOCAB })
    expect(useWorkspaceStore.getState().currentWorkspace.permissions).toEqual([])
  })
})

// ==========================================================================
// updateWorkspaceConfig — optimistic merge + localStorage overlay + worker
// persistence (POST new / PUT kept / DELETE removed)
// ==========================================================================
describe('updateWorkspaceConfig', () => {
  it('merges the partial into the store optimistically before any backend call', async () => {
    useWorkspaceStore.setState({
      currentWorkspace: { id: 'ws-1', name: 'WS', tools: ['a'], workers: [] },
      workspaceList: [{ id: 'ws-1', name: 'WS', tools: ['a'], workers: [] }],
    })
    // updateWorkspaceConfig is async; awaiting also returns the merged config.
    const merged = await useWorkspaceStore.getState().updateWorkspaceConfig('ws-1', { tools: ['a', 'b'] })
    // The merge is synchronous; only worker persistence is async.
    expect(useWorkspaceStore.getState().currentWorkspace.tools).toEqual(['a', 'b'])
    expect(useWorkspaceStore.getState().workspaceList[0].tools).toEqual(['a', 'b'])
    expect(merged.tools).toEqual(['a', 'b'])
    // The local-only overlay is persisted to localStorage.
    expect(JSON.parse(localStorage.getItem('tm.workspace.local.ws-1')).tools).toEqual(['a', 'b'])
  })

  it('POSTs new workers, PUTs kept workers and DELETEs removed workers', async () => {
    useWorkspaceStore.setState({
      currentWorkspace: { id: 'ws-1', name: 'WS', workers: [{ name: 'w1' }, { name: 'w2' }] },
      workspaceList: [{ id: 'ws-1', name: 'WS', workers: [{ name: 'w1' }, { name: 'w2' }] }],
    })
    const fetchMock = stubFetchByUrl({ '/api/workspace/ws-1/workers': jsonOk({}) })
    await useWorkspaceStore.getState().updateWorkspaceConfig('ws-1', {
      workers: [{ name: 'w1' }, { name: 'w3' }],
    })
    const calls = fetchMock.mock.calls.map(([url, opts]) => [String(url), (opts && opts.method) || 'GET'])
    expect(calls).toContainEqual(['/api/workspace/ws-1/workers/w1', 'PUT'])   // kept
    expect(calls).toContainEqual(['/api/workspace/ws-1/workers', 'POST'])     // new
    expect(calls).toContainEqual(['/api/workspace/ws-1/workers/w2', 'DELETE']) // removed
    expect(useWorkspaceStore.getState().error).toBe('')
  })

  it('sets error but does NOT revert the optimistic merge when worker persistence fails', async () => {
    useWorkspaceStore.setState({
      currentWorkspace: { id: 'ws-1', name: 'WS', workers: [] },
      workspaceList: [{ id: 'ws-1', name: 'WS', workers: [] }],
    })
    stubFetchByUrl({ '/api/workspace/ws-1/workers': jsonErr('worker create failed') })
    await useWorkspaceStore.getState().updateWorkspaceConfig('ws-1', { workers: [{ name: 'w1' }] })
    const st = useWorkspaceStore.getState()
    expect(st.error).toContain('worker create failed')
    // Reality: no revert — the optimistic merge stays in place (spec said
    // "reverts on failure"; the real store does not, so we document it).
    expect(st.currentWorkspace.workers.map((w) => w.name)).toEqual(['w1'])
  })
})

// ==========================================================================
// fetchContainers — GET /api/workspace/{id}/containers?workspace_path=
// ==========================================================================
describe('fetchContainers', () => {
  it('updates containerStatus and the current workspace containers', async () => {
    useWorkspaceStore.setState({
      workspaceList: [{ id: 'ws-1', name: 'WS', root: '/root' }],
      currentWorkspace: { id: 'ws-1', name: 'WS', root: '/root' },
    })
    stubFetchByUrl({
      '/api/workspace/ws-1/containers': jsonOk({
        containers: [
          { name: 'c1', state: 'running' },
          { name: 'c2', state: 'stopped' },
        ],
      }),
    })
    await useWorkspaceStore.getState().fetchContainers('ws-1')
    const st = useWorkspaceStore.getState()
    expect(st.containerStatus).toEqual({ c1: 'running', c2: 'stopped' })
    expect(st.currentWorkspace.containers).toEqual([
      { name: 'c1', state: 'running' },
      { name: 'c2', state: 'stopped' },
    ])
    expect(st.error).toBe('')
  })

  it('still fetches (with no workspace_path) when the workspace has no root', async () => {
    useWorkspaceStore.setState({ workspaceList: [{ id: 'ws-1', root: '' }] })
    const fetchMock = stubFetchByUrl({
      '/api/workspace/ws-1/containers': jsonOk({ containers: [{ name: 'c1', state: 'running' }] }),
    })
    await useWorkspaceStore.getState().fetchContainers('ws-1')
    const containerCalls = fetchMock.mock.calls.filter(([url]) =>
      String(url).includes('/api/workspace/ws-1/containers')
    )
    expect(containerCalls.length).toBe(1)
    expect(String(containerCalls[0][0])).toBe('/api/workspace/ws-1/containers')
    expect(String(containerCalls[0][0])).not.toContain('workspace_path')
  })
})

// ==========================================================================
// containerAction — start / stop (spec named startContainer/stopContainer;
// the real store exposes containerAction(id, name, action))
// ==========================================================================
describe('containerAction (start/stop)', () => {
  it('start POSTs to .../containers/{name}/start, optimistically marks running and refreshes', async () => {
    useWorkspaceStore.setState({
      workspaceList: [{ id: 'ws-1', root: '/root' }],
      currentWorkspace: { id: 'ws-1', root: '/root' },
    })
    const fetchMock = stubFetchByUrl({
      '/api/workspace/ws-1/containers': jsonOk({ containers: [{ name: 'c1', state: 'running' }] }),
    })
    await useWorkspaceStore.getState().containerAction('ws-1', 'c1', 'start')
    const actionCall = fetchMock.mock.calls.find(([url]) => String(url).includes('/containers/c1/start'))
    expect(actionCall).toBeTruthy()
    expect(actionCall[1].method).toBe('POST')
    const st = useWorkspaceStore.getState()
    expect(st.containerStatus.c1).toBe('running')
    expect(st.busyContainers.c1).toBeUndefined()
    expect(st.error).toBe('')
  })

  it('stop POSTs to .../containers/{name}/stop and reflects the refreshed status', async () => {
    useWorkspaceStore.setState({
      workspaceList: [{ id: 'ws-1', root: '/root' }],
      currentWorkspace: { id: 'ws-1', root: '/root' },
    })
    const fetchMock = stubFetchByUrl({
      '/api/workspace/ws-1/containers': jsonOk({ containers: [{ name: 'c1', state: 'stopped' }] }),
    })
    await useWorkspaceStore.getState().containerAction('ws-1', 'c1', 'stop')
    const actionCall = fetchMock.mock.calls.find(([url]) => String(url).includes('/containers/c1/stop'))
    expect(actionCall).toBeTruthy()
    expect(actionCall[1].method).toBe('POST')
    expect(useWorkspaceStore.getState().containerStatus.c1).toBe('stopped')
  })

  it('sets error, clears the busy flag and rethrows when the action fails', async () => {
    useWorkspaceStore.setState({ workspaceList: [{ id: 'ws-1', root: '/root' }] })
    stubFetchByUrl({ '/api/workspace/ws-1/containers': jsonErr('cannot stop container') })
    await expect(useWorkspaceStore.getState().containerAction('ws-1', 'c1', 'stop')).rejects.toThrow(
      /cannot stop container/
    )
    const st = useWorkspaceStore.getState()
    expect(st.error).toContain('cannot stop container')
    expect(st.busyContainers.c1).toBeUndefined()
  }, 20000)
})

// ==========================================================================
// fetchSessions — GET /api/session/list?workspace_id=
// ==========================================================================
describe('fetchSessions', () => {
  it('updates store.sessions and the current workspace sessions', async () => {
    useWorkspaceStore.setState({
      workspaceList: [{ id: 'ws-1' }],
      currentWorkspace: { id: 'ws-1', sessions: [] },
    })
    stubFetchByUrl({ '/api/session/list': jsonOk([{ session_id: 's1' }, { session_id: 's2' }]) })
    await useWorkspaceStore.getState().fetchSessions('ws-1')
    const st = useWorkspaceStore.getState()
    expect(st.sessions).toEqual([{ session_id: 's1' }, { session_id: 's2' }])
    expect(st.currentWorkspace.sessions).toEqual([{ session_id: 's1' }, { session_id: 's2' }])
    expect(st.sessionsError).toBe('')
  })

  it('records sessionsError on failure so an unreachable list is not read as empty', async () => {
    useWorkspaceStore.setState({
      workspaceList: [{ id: 'ws-1' }],
      currentWorkspace: { id: 'ws-1', sessions: [] },
      sessionsError: '',
    })
    stubFetchByUrl({ '/api/session/list': jsonErr('registry unavailable') })
    await useWorkspaceStore.getState().fetchSessions('ws-1')
    const st = useWorkspaceStore.getState()
    // The list itself is untouched (still []), but the failure is recorded.
    expect(st.sessions).toEqual([])
    expect(st.sessionsError).toBe('registry unavailable')
    expect(st.currentWorkspace.sessionsError).toBe('registry unavailable')
  })

  it('clears sessionsError after a later successful fetch', async () => {
    useWorkspaceStore.setState({ sessionsError: 'registry unavailable' })
    stubFetchByUrl({ '/api/session/list': jsonOk([{ session_id: 's1' }]) })
    await useWorkspaceStore.getState().fetchSessions('ws-1')
    expect(useWorkspaceStore.getState().sessionsError).toBe('')
  })
})
