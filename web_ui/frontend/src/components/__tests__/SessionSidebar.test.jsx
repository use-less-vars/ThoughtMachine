// @vitest-environment jsdom
/*
 * SessionSidebar.test.jsx — session details slide-out panel tests (Phase 4).
 *
 * Tests the REAL SessionSidebar (src/components/SessionSidebar.jsx) against
 * the real workspaceStore + useStore with a stubbed global fetch (same
 * pattern as SessionTab.test.jsx / workspaceStore.test.js).
 *
 * DEVIATIONS FROM THE ORIGINAL SPEC (matched to real code):
 *   - Spec named startContainer/stopContainer store actions; the real store
 *     exposes a single containerAction(id, name, 'start'|'stop'|'remove').
 *   - Spec called for a "containers used" counter in the sidebar; the real
 *     component has none (asserted absent in the containers test).
 *   - Stop-worker endpoint in the spec matches the real code:
 *     POST /api/workspace/{ws}/workers/{name}/stop.
 */

import React from 'react'
import {
  describe,
  it,
  expect,
  vi,
  beforeEach,
  afterEach,
} from 'vitest'
import {
  render,
  screen,
  fireEvent,
  cleanup,
  act,
  waitFor,
  within,
} from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import SessionSidebar from '../SessionSidebar'
import SessionTab from '../SessionTab'
import useWorkspaceStore from '../../store/workspaceStore'
import useStore from '../../store/useStore'
import useSessionTabsStore from '../../sessionTabsStore'

// ---------------------------------------------------------------------------
// Mock WebSocket (SessionTab wiring test) + ResizeObserver (jsdom lacks it)
// ---------------------------------------------------------------------------
class MockWebSocket {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSING = 2;
  static CLOSED = 3;
  static instances = [];

  constructor(url) {
    this.url = url;
    this.readyState = MockWebSocket.CONNECTING;
    this.sent = [];
    this.onopen = null;
    this.onmessage = null;
    this.onclose = null;
    this.onerror = null;
    MockWebSocket.instances.push(this);
  }

  send(data) {
    this.sent.push(data);
  }

  close(code = 1001) {
    this.readyState = MockWebSocket.CLOSED;
    this.onclose?.({ code });
  }

  open() {
    this.readyState = MockWebSocket.OPEN;
    this.onopen?.({});
  }

  receive(msg) {
    this.onmessage?.({ data: JSON.stringify(msg) });
  }
}

class MockResizeObserver {
  constructor(callback) {
    this.callback = callback;
  }
  observe() {}
  unobserve() {}
  disconnect() {}
}

// ---------------------------------------------------------------------------
// fetch stubs — substring routes, longest key wins
// ---------------------------------------------------------------------------
function jsonOk(data, status = 200) {
  return { ok: true, status, json: async () => data, text: async () => JSON.stringify(data) }
}

function jsonErr(detail, status = 500) {
  return { ok: false, status, json: async () => ({ detail }), text: async () => JSON.stringify({ detail }) }
}

// Default fallback for URLs these tests don't care about (e.g. the
// ConfigPanel /api/tools fetch when the panel mounts inside SessionTab) —
// mirrors SessionTab.test.jsx's generic stub.
const DEFAULT_FALLBACK = {
  ok: true,
  status: 200,
  json: async () => ({ tools: [] }),
  text: async () => '',
}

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

// Backend for ws-1: list entry, effective permissions (container:true →
// 'Enabled'), reachable docker health, two workers, empty containers/sessions.
const DEFAULT_ROUTES = {
  '/api/workspace/list': jsonOk([{ id: 'ws-1', label: 'Code Development', root: '/root' }]),
  '/api/workspace/ws-1/effective_permissions': jsonOk({
    effective_permissions: {
      git: 'write',
      filesystem: 'read',
      container: true,
      network: 'banned',
      mcp: 'banned',
      host_bash: 'banned',
    },
    // The endpoint reports the workspace ceiling separately, listing only the
    // resources it actually restricted. container + the three banned resources
    // are ceiling-bound; git/filesystem are 'present but never restrictive' and
    // omitted → their ceiling renders the em-dash placeholder.
    workspace_ceiling: {
      container: true,
      network: 'banned',
      mcp: 'banned',
      host_bash: 'banned',
    },
    contradictions: [],
  }),
  '/api/health/containers': jsonOk({ docker: 'reachable' }),
  '/api/workspace/ws-1/workers/active': jsonOk([
    { worker_name: 'w1', instance_id: 1, status: 'ready' },
    { worker_name: 'w2', instance_id: 1, status: 'busy' },
  ]),
  '/api/workspace/ws-1/containers': jsonOk({ containers: [] }),
  '/api/session/list': jsonOk([]),
}

function stubBackend(extra = {}) {
  return stubFetchByUrl({ ...DEFAULT_ROUTES, ...extra })
}

// ---------------------------------------------------------------------------
// Render helpers
// ---------------------------------------------------------------------------
function renderSidebar(props = {}) {
  const sendCommand = vi.fn()
  const onClose = vi.fn()
  const merged = {
    workspaceId: 'ws-1',
    config: { mode: 'custom' },
    tools: ['read_file', 'web_search'],
    sendCommand,
    onClose,
    ...props,
  }
  const utils = render(<SessionSidebar {...merged} />)
  return {
    sendCommand,
    onClose,
    rerender: (next) => utils.rerender(<SessionSidebar {...{ ...merged, ...next }} />),
  }
}

function renderTab(props = {}) {
  const mocks = {
    onClose: vi.fn(),
    onNewSession: vi.fn(),
    onOpenNewTab: vi.fn(),
    onSessionSaved: vi.fn(),
    onRegister: vi.fn(),
    onSessionRenamed: vi.fn(),
    onWorkerEvent: vi.fn(),
    onLoggingConfigChanged: vi.fn(),
    onSessionAdopted: vi.fn(),
  }
  const merged = {
    sessionId: null,
    tabId: 'tab-1',
    hubReady: true,
    staggerMs: 0,
    loadOnConnect: true,
    isActive: true,
    ...mocks,
    ...props,
  }
  const utils = render(<SessionTab {...merged} />)
  return {
    ...mocks,
    rerender: (next) => utils.rerender(<SessionTab {...{ ...merged, ...next }} />),
  }
}

async function connectWs() {
  await waitFor(() => {
    expect(MockWebSocket.instances.length).toBeGreaterThan(0)
  })
  const ws = MockWebSocket.instances[MockWebSocket.instances.length - 1]
  await act(async () => ws.open())
  return ws
}

// ---------------------------------------------------------------------------
// Setup / teardown
// ---------------------------------------------------------------------------
beforeEach(() => {
  localStorage.clear()
  MockWebSocket.instances = []
  vi.stubGlobal('WebSocket', MockWebSocket)
  vi.stubGlobal('ResizeObserver', MockResizeObserver)
  useWorkspaceStore.getState().reset()
  useStore.getState().reset()
  useSessionTabsStore.setState({ byWorkspace: {} })
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

// ===========================================================================
// Structure: sections, title, close button, loading + empty states
// ===========================================================================
describe('SessionSidebar — structure', () => {
  it(
    'renders the three sections, the title and a close button that calls onClose',
    async () => {
    const { onClose } = renderSidebar()
    await act(async () => {}) // let fetchWorkspaceConfig settle
    expect(screen.getByText('Session Details')).toBeInTheDocument()
    expect(screen.getByRole('complementary')).toBeInTheDocument()
    expect(screen.getAllByRole('heading', { level: 4 })).toHaveLength(3)
    expect(screen.getByRole('heading', { name: 'Permissions' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Active Tools' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Workers' })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Containers' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByTitle('Close panel'))
    expect(onClose).toHaveBeenCalledTimes(1)
  }, 20000)

  it('shows loading placeholders while the workspace config is loading', () => {
    useWorkspaceStore.setState({
      currentWorkspace: { id: 'ws-1', permissions: [], workers: [], containers: [] },
      isLoading: true,
    })
    stubBackend()
    renderSidebar({ config: null, tools: [] })
    expect(screen.getByText('Loading permissions...')).toBeInTheDocument()
    expect(screen.getByText('Loading workers...')).toBeInTheDocument()
    expect(screen.getByText('Session config not loaded yet.')).toBeInTheDocument()
  })

  it('renders every empty-state message when the backend has no data', async () => {
    stubBackend({
      '/api/workspace/list': jsonOk([{ id: 'ws-1', label: 'Blank Workspace', root: '/root' }]),
      '/api/workspace/ws-1/effective_permissions': jsonErr('no perms'),
      '/api/workspace/ws-1/workers/active': jsonOk([]),
    })
    renderSidebar({ tools: [] })
    await act(async () => {})
    expect(screen.getByText('No permission data for this workspace.')).toBeInTheDocument()
    expect(screen.getByText('No tools enabled for this session.')).toBeInTheDocument()
    expect(screen.getByText('No active workers in this workspace.')).toBeInTheDocument()
  })

  it('shows "Session config not loaded yet." when the config prop is null', async () => {
    renderSidebar({ config: null })
    await act(async () => {})
    expect(screen.getByText('Session config not loaded yet.')).toBeInTheDocument()
  })
})

// ===========================================================================
// Permissions (read-only ceiling + effective table)
// ===========================================================================
describe('SessionSidebar — permissions (read-only)', () => {
  it('renders the permission table with ceiling + effective columns; container:true → Enabled', async () => {
    stubBackend()
    renderSidebar({ tools: [] })
    await act(async () => {})
    expect(screen.getByText('Permission')).toBeInTheDocument()
    // Three explicit layers: the ceiling is a CAP only, the session grant is the
    // user's choice within it, and effective is what the agent actually gets.
    expect(screen.getByText('Ceiling (workspace max — cap, cannot grant)')).toBeInTheDocument()
    expect(screen.getByText('Session grant (your choice within the cap)')).toBeInTheDocument()
    expect(screen.getByText('Effective (what the agent actually has)')).toBeInTheDocument()
    expect(screen.getByText('filesystem')).toBeInTheDocument()
    // container is the one boolean resource; the sidebar renders its raw boolean
    // as the display label 'Enabled' (once for ceiling, once for effective).
    expect(screen.getAllByText('Enabled')).toHaveLength(2)
    expect(screen.queryByText('enabled')).not.toBeInTheDocument()
    // network, mcp and host_bash are banned by the CEILING cap, which keeps the
    // level token ('banned') — a cap names a choice, not an outcome.
    expect(screen.getAllByText('banned')).toHaveLength(3)
    // In the EFFECTIVE column those same three denials read 'Disabled': one word
    // per state, so the outcome never echoes the cap's token.
    expect(screen.getAllByText('Disabled')).toHaveLength(3)
  })

  it('shows a "no active session" notice when the workspace has no active session', async () => {
    stubBackend()
    renderSidebar({ tools: [] })
    await act(async () => {})
    expect(screen.getByText('No active session — showing defaults')).toBeInTheDocument()
  })

  it('hides the notice once an active session resolves the effective permissions', async () => {
    useSessionTabsStore.setState({
      byWorkspace: {
        'ws-1': { tabs: [{ sessionId: 's1', title: 'T' }], activeSessionId: 's1' },
      },
    })
    stubBackend()
    renderSidebar({ tools: [] })
    await act(async () => {})
    expect(screen.queryByText('No active session — showing defaults')).not.toBeInTheDocument()
    // The column labels no longer depend on whether a session is active: the
    // table always spells out ceiling → session grant → effective.
    expect(screen.getByText('Effective (what the agent actually has)')).toBeInTheDocument()
    expect(screen.queryByText('Effective (active session)')).not.toBeInTheDocument()
    expect(screen.queryByText('Effective (session default)')).not.toBeInTheDocument()
  })

  it('renders the ceiling column from the response workspace_ceiling, not the effective value', async () => {
    stubBackend({
      '/api/workspace/ws-1/effective_permissions': jsonOk({
        effective_permissions: { git: 'read', filesystem: 'read' },
        workspace_ceiling: { git: 'write', filesystem: 'write' },
        contradictions: [],
      }),
    })
    renderSidebar({ tools: [] })
    await act(async () => {})
    // ceiling column 'write' (2 rows), effective column 'read' (2 rows).
    expect(screen.getAllByText('write')).toHaveLength(2)
    expect(screen.getAllByText('read')).toHaveLength(2)
  })

  it('renders an em-dash ceiling (not the effective value) when workspace_ceiling is {}', async () => {
    stubBackend({
      '/api/workspace/ws-1/effective_permissions': jsonOk({
        effective_permissions: { git: 'write', filesystem: 'read' },
        workspace_ceiling: {},
        contradictions: [],
      }),
    })
    renderSidebar({ tools: [] })
    await act(async () => {})
    const section = screen.getByRole('heading', { name: 'Permissions' }).closest('section')
    const rows = Array.from(section.querySelectorAll('tbody tr'))
    expect(rows).toHaveLength(6)
    for (const row of rows) {
      // Ceiling column [1] is the em-dash; it must NOT echo the effective value.
      expect(row.querySelectorAll('td')[1].textContent).toBe('\u2014')
    }
    const gitRow = rows.find((r) => r.querySelectorAll('td')[0].textContent === 'git')
    // Cell layout is now name | ceiling [1] | session grant [2] | effective [3].
    // No session-permission route is stubbed here → the grant is unknown → em-dash.
    expect(gitRow.querySelectorAll('td')[2].textContent).toBe('\u2014')
    expect(gitRow.querySelectorAll('td')[3].textContent).toBe('write') // effective preserved
  })

  it('renders one word per state: an effective "banned" and a boolean false both read Disabled — never Enabled, never blank', async () => {
    // One state, one word. A workspace ceiling that bans a resource denies it,
    // and the gate spells that denial two ways for the same state: 'banned' on a
    // LEVEL axis (git, network, filesystem, mcp, ...) and a literal JSON boolean
    // `false` on the boolean axis (container). The effective column asks "what
    // does the agent actually have?", so both spellings must read the same word.
    // Both classic slips are pinned here: a truthiness test would print 'Enabled'
    // for `false`, and a bare `?? '—'` would fall to the em-dash placeholder —
    // either one reports the denied capability as available/unknown instead of
    // denied.
    stubBackend({
      '/api/workspace/ws-1/effective_permissions': jsonOk({
        // Both spellings in one envelope: the level-axis deny arrives as the
        // string 'banned', the boolean-axis deny as a literal `false`.
        effective_permissions: { network: 'banned', git: false, filesystem: 'read' },
        workspace_ceiling: { network: 'banned', git: 'banned' },
        contradictions: [],
      }),
    })
    renderSidebar({ tools: [] })
    await act(async () => {})
    const section = screen.getByRole('heading', { name: 'Permissions' }).closest('section')
    const rows = Array.from(section.querySelectorAll('tbody tr'))
    const rowFor = (name) => rows.find((r) => r.querySelectorAll('td')[0].textContent === name)
    // Cell layout is name | ceiling [1] | session grant [2] | effective [3].
    const effective = (name) => rowFor(name).querySelectorAll('td')[3].textContent
    expect(effective('network')).toBe('Disabled') // the 'banned' spelling
    expect(effective('git')).toBe('Disabled') // the boolean `false` spelling
    // Same state, same word: neither spelling may stand out on its own.
    expect(effective('network')).toBe(effective('git'))
    // The CEILING column keeps the level token — it names the cap the operator
    // was given, not an outcome, and 'banned' is that cap's own word.
    expect(rowFor('network').querySelectorAll('td')[1].textContent).toBe('banned')
    // A string level still passes through verbatim (lower-case, as sent).
    expect(effective('filesystem')).toBe('read')
    // No deny may leak out as an enablement claim, and none may render blank
    // or as the unknown-value em-dash.
    expect(screen.queryByText('Enabled')).not.toBeInTheDocument()
    for (const name of ['network', 'git', 'filesystem']) {
      expect(effective(name)).not.toBe('')
      expect(effective(name)).not.toBe('\u2014')
    }
  })

  it('renders exactly the three layer headers: ceiling cap, session grant, effective', async () => {
    stubBackend()
    renderSidebar({ tools: [] })
    await act(async () => {})
    const section = screen.getByRole('heading', { name: 'Permissions' }).closest('section')
    const headers = Array.from(section.querySelectorAll('thead th')).map((th) => th.textContent)
    expect(headers).toEqual([
      'Permission',
      'Ceiling (workspace max — cap, cannot grant)',
      'Session grant (your choice within the cap)',
      'Effective (what the agent actually has)',
    ])
  })

  it('marks a ceiling the session grant does not accept as cap-only', async () => {
    useSessionTabsStore.setState({
      byWorkspace: {
        'ws-1': { tabs: [{ sessionId: 's1', title: 'T' }], activeSessionId: 's1' },
      },
    })
    stubBackend({
      '/api/workspace/ws-1/effective_permissions': jsonOk({
        effective_permissions: { host_bash: 'banned' },
        workspace_ceiling: { host_bash: 'allow' },
        contradictions: [],
      }),
      '/api/session/s1/permissions': jsonOk({
        raw: { host_bash: 'banned' },
        effective: { host_bash: 'banned' },
        resolved_at: '2024-01-01T00:00:00Z',
      }),
    })
    renderSidebar({ tools: [] })
    await waitFor(() => {
      expect(screen.getByTestId('cap-only-host_bash')).toBeInTheDocument()
    })
    const section = screen.getByRole('heading', { name: 'Permissions' }).closest('section')
    const row = Array.from(section.querySelectorAll('tbody tr')).find(
      (r) => r.querySelectorAll('td')[0].textContent === 'host_bash'
    )
    // ceiling 'allow' (a cap only) | session grant 'banned' | effective 'Disabled'
    // The grant echoes the level token it stores; the outcome reads the state
    // word ('banned' and boolean false are one state, so one word).
    expect(row.querySelectorAll('td')[1].textContent).toContain('allow')
    expect(row.querySelectorAll('td')[2].textContent).toBe('banned')
    expect(row.querySelectorAll('td')[3].textContent).toBe('Disabled')
  })

  it('does not mark a ceiling the session grant already meets (let alone exceeds)', async () => {
    useSessionTabsStore.setState({
      byWorkspace: {
        'ws-1': { tabs: [{ sessionId: 's1', title: 'T' }], activeSessionId: 's1' },
      },
    })
    stubBackend({
      '/api/workspace/ws-1/effective_permissions': jsonOk({
        effective_permissions: { host_bash: 'banned' },
        workspace_ceiling: { host_bash: 'banned' },
        contradictions: [],
      }),
      '/api/session/s1/permissions': jsonOk({
        raw: { host_bash: 'allow' },
        effective: { host_bash: 'banned' },
        resolved_at: '2024-01-01T00:00:00Z',
      }),
    })
    renderSidebar({ tools: [] })
    // The permissive session grant renders…
    await waitFor(() => {
      const section = screen.getByRole('heading', { name: 'Permissions' }).closest('section')
      const row = Array.from(section.querySelectorAll('tbody tr')).find(
        (r) => r.querySelectorAll('td')[0].textContent === 'host_bash'
      )
      expect(row.querySelectorAll('td')[2].textContent).toBe('allow')
    })
    // …but a 'banned' ceiling is never "cap only": there is nothing to grant.
    expect(screen.queryByTestId('cap-only-host_bash')).not.toBeInTheDocument()
  })

  it('never marks an UNLIMITED (boolean true) ceiling as cap-only', async () => {
    useSessionTabsStore.setState({
      byWorkspace: {
        'ws-1': { tabs: [{ sessionId: 's1', title: 'T' }], activeSessionId: 's1' },
      },
    })
    stubBackend({
      '/api/workspace/ws-1/effective_permissions': jsonOk({
        effective_permissions: { network: 'use' },
        workspace_ceiling: { network: true },
        contradictions: [],
      }),
      '/api/session/s1/permissions': jsonOk({
        raw: { network: { use: 'allow' } },
        effective: { network: { use: 'allow' } },
        resolved_at: '2024-01-01T00:00:00Z',
      }),
    })
    renderSidebar({ tools: [] })
    await waitFor(() => {
      const section = screen.getByRole('heading', { name: 'Permissions' }).closest('section')
      expect(section.querySelectorAll('tbody tr').length).toBeGreaterThan(0)
    })
    // A true (unlimited) ceiling caps nothing, so there is no cap-only hint.
    expect(screen.queryByTestId('cap-only-network')).not.toBeInTheDocument()
  })

  it('marks an entry-map grant capped by a DENIED (boolean false) ceiling', async () => {
    useSessionTabsStore.setState({
      byWorkspace: {
        'ws-1': { tabs: [{ sessionId: 's1', title: 'T' }], activeSessionId: 's1' },
      },
    })
    stubBackend({
      '/api/workspace/ws-1/effective_permissions': jsonOk({
        effective_permissions: { network: { use: 'deny' } },
        workspace_ceiling: { network: false },
        contradictions: [],
      }),
      '/api/session/s1/permissions': jsonOk({
        raw: { network: { use: 'allow' } },
        effective: { network: { use: 'deny' } },
        resolved_at: '2024-01-01T00:00:00Z',
      }),
    })
    renderSidebar({ tools: [] })
    await waitFor(() => {
      expect(screen.getByTestId('cap-only-network')).toBeInTheDocument()
    })
  })

  it('does not mark an entry-map grant whose entries are all denied', async () => {
    useSessionTabsStore.setState({
      byWorkspace: {
        'ws-1': { tabs: [{ sessionId: 's1', title: 'T' }], activeSessionId: 's1' },
      },
    })
    stubBackend({
      '/api/workspace/ws-1/effective_permissions': jsonOk({
        effective_permissions: { network: { use: 'deny' } },
        workspace_ceiling: { network: false },
        contradictions: [],
      }),
      '/api/session/s1/permissions': jsonOk({
        raw: { network: { use: 'deny' } },
        effective: { network: { use: 'deny' } },
        resolved_at: '2024-01-01T00:00:00Z',
      }),
    })
    renderSidebar({ tools: [] })
    await waitFor(() => {
      const section = screen.getByRole('heading', { name: 'Permissions' }).closest('section')
      expect(section.querySelectorAll('tbody tr').length).toBeGreaterThan(0)
    })
    expect(screen.queryByTestId('cap-only-network')).not.toBeInTheDocument()
  })

  it('surfaces permission contradictions (one <li> each) when the response reports them', async () => {
    stubBackend({
      '/api/workspace/ws-1/effective_permissions': jsonOk({
        effective_permissions: { network: 'read', git: 'write' },
        workspace_ceiling: { network: 'banned', git: 'read' },
        contradictions: [
          { resource: 'network', session_value: 'read', workspace_value: 'banned', reason: 'network exceeds the workspace ceiling' },
          { resource: 'git', session_value: 'write', workspace_value: 'read', reason: '' },
        ],
      }),
    })
    renderSidebar({ tools: [] })
    await act(async () => {})
    const list = screen.getByTestId('permission-contradictions')
    // one <li> per reported contradiction
    expect(within(list).getAllByRole('listitem')).toHaveLength(2)
    // server-provided reason is used verbatim…
    expect(screen.getByText('network exceeds the workspace ceiling')).toBeInTheDocument()
    // …and an empty reason falls back to the session-vs-ceiling sentence.
    expect(screen.getByText('session write exceeds ceiling read')).toBeInTheDocument()
  })

  it('omits the contradictions list when the response reports none', async () => {
    stubBackend() // DEFAULT_ROUTES carries contradictions: []
    renderSidebar({ tools: [] })
    await act(async () => {})
    expect(screen.queryByTestId('permission-contradictions')).not.toBeInTheDocument()
  })

  it('is read-only — no buttons, checkboxes or text inputs inside the section', async () => {
    renderSidebar({ tools: [] })
    await act(async () => {})
    const section = screen.getByRole('heading', { name: 'Permissions' }).closest('section')
    expect(within(section).queryByRole('button')).not.toBeInTheDocument()
    expect(within(section).queryByRole('checkbox')).not.toBeInTheDocument()
    expect(within(section).queryByRole('textbox')).not.toBeInTheDocument()
  })
})

// ===========================================================================
// Active tools: checkboxes, apply_config emission, optimistic override reset
// ===========================================================================
describe('SessionSidebar — active tools', () => {
  it('renders a checked checkbox per enabled tool', async () => {
    renderSidebar()
    await act(async () => {})
    const boxes = screen.getAllByRole('checkbox')
    expect(boxes).toHaveLength(2)
    expect(boxes.every((b) => b.checked)).toBe(true)
  })

  it('toggles a tool off optimistically and sends apply_config with the next tools list', async () => {
    const { sendCommand } = renderSidebar()
    await act(async () => {})
    fireEvent.click(screen.getAllByRole('checkbox')[0]) // uncheck read_file
    expect(sendCommand).toHaveBeenCalledWith('apply_config', {
      config: { mode: 'custom', tools: ['web_search'] },
    })
    const boxes = screen.getAllByRole('checkbox')
    expect(boxes).toHaveLength(1)
    expect(boxes[0].checked).toBe(true)
    expect(screen.queryByLabelText('read_file')).not.toBeInTheDocument()
  })

  it('resets the optimistic override when the tools prop changes (backend confirm)', async () => {
    const { rerender } = renderSidebar({ tools: ['read_file'] })
    await act(async () => {})
    fireEvent.click(screen.getAllByRole('checkbox')[0]) // uncheck → empty override
    expect(screen.getByText('No tools enabled for this session.')).toBeInTheDocument()
    rerender({ tools: ['read_file', 'web_search', 'git'] })
    const boxes = screen.getAllByRole('checkbox')
    expect(boxes).toHaveLength(3)
    expect(boxes.every((b) => b.checked)).toBe(true)
  })
})

// ===========================================================================
// Workers: status dots, Detach action, error surfacing
// ===========================================================================
describe('SessionSidebar — workers', () => {
  it('renders worker names, statuses and a colored dot per worker', async () => {
    stubBackend()
    renderSidebar({ tools: [] })
    await act(async () => {})
    expect(screen.getByText('w1')).toBeInTheDocument()
    expect(screen.getByText('w2')).toBeInTheDocument()
    expect(screen.getByText('ready')).toBeInTheDocument()
    expect(screen.getByText('busy')).toBeInTheDocument()
    expect(document.querySelectorAll('.session-sidebar-dot')).toHaveLength(2)
    expect(screen.getAllByRole('button', { name: 'Detach' })).toHaveLength(2)
  })

  it('stops a worker via POST /api/workspace/{ws}/workers/{name}/stop', async () => {
    const fetchMock = stubBackend()
    renderSidebar({ tools: [] })
    await act(async () => {})
    fireEvent.click(screen.getAllByRole('button', { name: 'Detach' })[0]) // w1
    await act(async () => {})
    const calls = fetchMock.mock.calls.map(([url, opts]) => [String(url), opts])
    expect(
      calls.some(
        ([url, opts]) => url.includes('/api/workspace/ws-1/workers/w1/stop') && opts.method === 'POST'
      )
    ).toBe(true)
  })

  it('surfaces a worker stop error under the Workers section', async () => {
    stubBackend({ '/api/workspace/ws-1/workers/w1/stop': jsonErr({ error: 'worker busy' }) })
    renderSidebar({ tools: [] })
    await act(async () => {})
    fireEvent.click(screen.getAllByRole('button', { name: 'Detach' })[0]) // w1
    expect(await screen.findByText('worker busy')).toBeInTheDocument()
  })

  it('scopes the stop request to the worker instance via ?instance_id=', async () => {
    // The active-workers payload carries the instance id; the Detach action must
    // forward it as the instance query.
    const fetchMock = stubBackend({
      '/api/workspace/ws-1/workers/active': jsonOk([
        { worker_name: 'w1', instance_id: 4242, status: 'ready' },
      ]),
    })
    renderSidebar({ tools: [] })
    await act(async () => {})
    fireEvent.click(screen.getByRole('button', { name: 'Detach' })) // w1#4242
    await act(async () => {})
    const calls = fetchMock.mock.calls.map(([url, opts]) => [String(url), opts])
    expect(
      calls.some(
        ([url, opts]) =>
          url.includes('/api/workspace/ws-1/workers/w1/stop?instance_id=4242') &&
          opts.method === 'POST'
      )
    ).toBe(true)
  })

  it('does not show a configured-but-not-running worker', async () => {
    // The workspace config still lists a worker, but it is not running, so the
    // active-workers endpoint returns nothing and the sidebar must not show it.
    stubBackend({
      '/api/workspace/ws-1/workers': jsonOk([{ name: 'configured-but-idle' }]),
      '/api/workspace/ws-1/workers/active': jsonOk([]),
    })
    renderSidebar({ tools: [] })
    await act(async () => {})
    expect(screen.getByText('No active workers in this workspace.')).toBeInTheDocument()
    expect(screen.queryByText('configured-but-idle')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Detach' })).not.toBeInTheDocument()
  })

  it('renders a detached worker as "Detached", not the raw backend token', async () => {
    stubBackend({
      '/api/workspace/ws-1/workers/active': jsonOk([
        { worker_name: 'w1', instance_id: 1, status: 'detached' },
      ]),
    })
    renderSidebar({ tools: [] })
    expect(await screen.findByText('Detached')).toBeInTheDocument()
    expect(screen.queryByText('detached')).not.toBeInTheDocument()
  })

  it('surfaces an active-workers fetch error under the Workers section', async () => {
    stubBackend({
      '/api/workspace/ws-1/workers/active': jsonErr({ error: 'boom' }, 503),
    })
    renderSidebar({ tools: [] })
    expect(await screen.findByText('HTTP 503')).toBeInTheDocument()
  })
})

// ===========================================================================
// Containers: NOT a sidebar section — the list is workspace-scoped
// ===========================================================================
describe('SessionSidebar — containers (workspace-scoped, not in the sidebar)', () => {
  it('renders no Containers section and does not poll the container list', async () => {
    useWorkspaceStore.setState({
      workspaceList: [
        { id: 'ws-1', label: 'Code Development', name: 'Code Development', root: '/root', path: '/root' },
      ],
    })
    const fetchMock = stubBackend({
      '/api/workspace/ws-1/containers': jsonOk({
        containers: [{ name: 'app-1', kind: 'ephemeral', state: 'running' }],
      }),
    })
    renderSidebar({ tools: [] })
    await act(async () => {})
    expect(screen.queryByRole('heading', { name: 'Containers' })).not.toBeInTheDocument()
    expect(screen.queryByText('app-1')).not.toBeInTheDocument()
    // The ONLY container-list request is the one the shared
    // workspaceStore.fetchWorkspaceConfig() loader issues for every
    // workspace load (it loads permissions/health/workers/containers in
    // parallel). The sidebar must not add its own poll on top: exactly one
    // call, and the rows are never rendered above.
    const urls = fetchMock.mock.calls.map(([url]) => String(url))
    const listCalls = urls.filter((u) => u.includes('/api/workspace/ws-1/containers'))
    expect(listCalls).toHaveLength(1)
  })
})

// ===========================================================================
// SessionTab wiring: Details button toggles the panel, props come from the
// loaded session config
// ===========================================================================
describe('SessionSidebar — SessionTab wiring', () => {
  it('is closed by default and toggles open via the Details button, receiving the session config', async () => {
    stubBackend()
    renderTab()
    const ws = await connectWs()
    act(() =>
      ws.receive({
        type: 'session_loaded',
        session_id: 'sess-1',
        session_name: 'S1',
        workspace_id: 'ws-1',
        config: { mode: 'custom' },
        tools: ['read_file'], // top-level, like the real backend sends
      })
    )
    expect(await screen.findByText('S1')).toBeInTheDocument()
    expect(screen.queryByRole('complementary')).not.toBeInTheDocument()
    fireEvent.click(screen.getByTitle('Toggle session details panel'))
    const sidebar = await screen.findByRole('complementary')
    expect(within(sidebar).getByText('Session Details')).toBeInTheDocument()
    expect(within(sidebar).getByRole('heading', { name: 'Permissions' })).toBeInTheDocument()
    expect(within(sidebar).getByText('read_file')).toBeInTheDocument()
  })
})

// ===========================================================================
// The deny axis — a session grain's second axis: { level, policy: 'deny' }
// ===========================================================================
describe('SessionSidebar — a denied grain is a hard block', () => {
  const seedActiveSession = () =>
    useSessionTabsStore.setState({
      byWorkspace: {
        'ws-1': { tabs: [{ sessionId: 's1', title: 'T' }], activeSessionId: 's1' },
      },
    })

  const rowFor = (name) => {
    const section = screen.getByRole('heading', { name: 'Permissions' }).closest('section')
    const row = Array.from(section.querySelectorAll('tbody tr')).find(
      (r) => r.querySelectorAll('td')[0].textContent === name
    )
    return { section, cells: row.querySelectorAll('td') }
  }

  it('reads Denied in the session-grant column and Disabled in the effective column', async () => {
    seedActiveSession()
    stubBackend({
      '/api/workspace/ws-1/effective_permissions': jsonOk({
        effective_permissions: { host_bash: 'banned' },
        workspace_ceiling: { host_bash: 'allow' },
        contradictions: [],
      }),
      '/api/session/s1/permissions': jsonOk({
        raw: { host_bash: { level: 'allow', policy: 'deny' } },
        effective: { host_bash: 'banned' },
        resolved_at: '2024-01-01T00:00:00Z',
      }),
    })
    renderSidebar({ tools: [] })
    await waitFor(() => {
      expect(screen.getByTestId('denied-host_bash')).toBeInTheDocument()
    })
    const { section, cells } = rowFor('host_bash')
    // Column layout: name | ceiling [1] | session grant [2] | effective [3].
    expect(cells[1].textContent).toBe('allow') // the ceiling keeps its cap token
    // The hard block is named, and the level ('allow') is NOT presented as if it
    // applied — a denied grain grants nothing whatever its level says.
    expect(cells[2].textContent).toContain('Denied')
    expect(cells[2].textContent).not.toContain('allow')
    // Effective is an OUTCOME: the same word a level/boolean denial prints.
    expect(cells[3].textContent).toBe('Disabled')
    // A denied grain is hard-blocked, so the cap-only hint must not claim the
    // permissive ceiling could grant anything.
    expect(screen.queryByTestId('cap-only-host_bash')).not.toBeInTheDocument()
    expect(section.textContent).not.toContain('[object Object]')
  })

  it('never leaks a two-axis object into the effective column', async () => {
    stubBackend({
      '/api/workspace/ws-1/effective_permissions': jsonOk({
        effective_permissions: { git: { level: 'write', policy: 'deny' } },
        workspace_ceiling: { git: 'write' },
        contradictions: [],
      }),
    })
    renderSidebar({ tools: [] })
    await act(async () => {})
    const { section, cells } = rowFor('git')
    expect(cells[3].textContent).toBe('Disabled')
    expect(cells[2].textContent).toBe('\u2014') // no session grant stubbed
    expect(section.textContent).not.toContain('[object Object]')
  })
})
