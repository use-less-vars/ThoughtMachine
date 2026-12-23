// @vitest-environment jsdom
// --- SessionResourceList.test.jsx ---
// Tests for slice 4 (session resource rows, LIST-ONLY).
// Component under test: ./SessionResourceList.jsx, default export
// `function SessionResourceList({ sessionId })`.
//
// Contract pinned by these tests:
//   * on mount inline-fetches GET /api/session/${sessionId}/resources with a
//     bare GET: ONE call, one argument, no options/method.
//   * payload shape: { resources: [{ name, session_level, session_policy,
//     workspace_ceiling, effective_level, source }], resolved_at,
//     fail_closed_reason }.
//   * FIRST PAINT is the loading note with ZERO row elements. The empty copy is
//     never a stand-in for "not loaded yet".
//   * rows come ONLY from the response array: an unusable row (effective_level
//     "banned", or the boolean false of the container resource) is LISTED, with
//     the literal effective_level and its source layer -- never filtered out.
//   * workspace_ceiling null renders as an em dash; a boolean renders as the
//     text "false"/"true" (React paints a bare boolean as nothing at all).
//   * session_policy is echoed verbatim when it is "deny", and is NOT painted
//     for an "allow" row (it is never recomputed here).
//   * fail_closed_reason and resolved_at are echoed verbatim.
//   * the two store failures stay apart: 404 = no stored permission source,
//     any other status = the permission store read failed. A 2xx whose body
//     carries no resources array is ALSO an error, never the empty copy.
//   * the empty copy appears ONLY for a successful empty array.
//   * there is no write path: zero button/input/select elements.
//
// The fetch boundary IS the boundary: we stub global fetch and never mock any
// component internal or helper.

import React from 'react'
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest'
import { render, screen, cleanup, waitFor, act } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import SessionResourceList from './SessionResourceList'
import useStore from '../store/useStore'

const SESSION_ID = 'sess-1'
const RESOURCES_URL = '/api/session/sess-1/resources'
const EM_DASH = '\u2014'

// The SERVED permission vocabulary, in the shape GET /api/permission-vocab
// returns. Entry labels are the only sanctioned NAMES of an entry: the panel
// reads them from here, never from a local table.
const TEST_PERMISSION_VOCAB = {
  filesystem: {
    entries: [
      { name: 'read', label: 'read files', ask_meaningful: false, display_only: false },
      { name: 'write', label: 'write files', ask_meaningful: true, display_only: false },
    ],
    policies: ['deny', 'ask', 'allow'],
    display_only: false,
  },
  git: {
    entries: [
      { name: 'read', label: 'read the repository (status, diff, log)', ask_meaningful: false, display_only: false },
      { name: 'commit_on_feature_branches', label: 'commit on a feature branch', ask_meaningful: true, display_only: false },
      { name: 'commit_all_branches', label: 'commit on any branch, protected ones included', ask_meaningful: true, display_only: false },
      { name: 'push', label: 'push to a remote', ask_meaningful: true, display_only: false },
    ],
    policies: ['deny', 'ask', 'allow'],
    display_only: false,
  },
}

// The multi-entry resource row: its grant axes are ENTRY MAPS, one policy per
// entry, exactly as the gate serves them.
function entryMapResources() {
  return [
    resource({
      name: 'filesystem',
      session_level: { write: 'deny', read: 'ask' },
      session_policy: 'allow',
      workspace_ceiling: { read: 'allow', write: 'ask' },
      effective_level: { read: 'ask', write: 'deny' },
      source: 'session grant',
    }),
  ]
}

function resource(overrides = {}) {
  return {
    name: 'workspace_files',
    session_level: 'allow',
    session_policy: 'allow',
    workspace_ceiling: 'read',
    effective_level: 'read',
    source: 'workspace ceiling (read)',
    ...overrides,
  }
}

// The three rows the honesty cases below lean on: a LIVE grant, a BANNED row
// and the container row whose effective_level is the boolean false.
function mixedResources() {
  return [
    resource({
      name: 'workspace_files',
      effective_level: 'read',
      session_policy: 'allow',
      workspace_ceiling: 'read',
      source: 'workspace ceiling (read)',
    }),
    resource({
      name: 'npm_cache',
      session_level: 'deny',
      session_policy: 'deny',
      workspace_ceiling: 'write',
      effective_level: 'banned',
      source: 'session grant',
    }),
    resource({
      name: 'container',
      session_level: 'allow',
      session_policy: 'allow',
      workspace_ceiling: null,
      effective_level: false,
      source: 'workspace host-resource policy',
    }),
  ]
}

function payload({ resources = [], resolved_at = '2026-12-19T02:00:00Z', fail_closed_reason = '' } = {}) {
  return { resources, resolved_at, fail_closed_reason }
}

function okResponse(body) {
  return { ok: true, status: 200, json: async () => body }
}

function stubFetch(response) {
  const fetchMock = vi.fn(async () => response)
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

// Every row element on screen, whatever resource it is for.
function rowNodes() {
  return Array.from(document.querySelectorAll('[data-testid^="session-resource-row-"]'))
}

// The served vocabulary is seedable store state, so every test starts with the
// SAME vocab and the store is reset afterwards (never left mutated).
beforeEach(() => {
  useStore.setState({ permissionVocab: TEST_PERMISSION_VOCAB })
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  useStore.getState().reset()
})

describe('SessionResourceList (list-only session resource rows)', () => {
  it('first paint is the loading note with zero rows while the fetch is still in flight, and never the empty copy', async () => {
    let settle
    const fetchMock = vi.fn(() => new Promise((resolve) => { settle = resolve }))
    vi.stubGlobal('fetch', fetchMock)

    render(<SessionResourceList sessionId={SESSION_ID} />)

    // the assertion runs BEFORE the deferred fetch resolves
    expect(screen.getByTestId('session-resource-loading')).toBeInTheDocument()
    expect(rowNodes()).toHaveLength(0)
    expect(screen.queryByTestId('session-resource-empty')).toBeNull()
    expect(screen.queryByTestId('session-resource-error')).toBeNull()
    expect(fetchMock).toHaveBeenCalledTimes(1)

    // settle so the effect's promise chain is not left dangling
    await act(async () => { settle(okResponse(payload({ resources: mixedResources() }))) })
    await waitFor(() => expect(rowNodes()).toHaveLength(3))
    expect(screen.queryByTestId('session-resource-loading')).toBeNull()
  })

  it('renders one row per resource verbatim -- a banned row and the boolean-false container row ARE listed, with their source layer', async () => {
    stubFetch(okResponse(payload({ resources: mixedResources() })))

    render(<SessionResourceList sessionId={SESSION_ID} />)
    await screen.findByTestId('session-resource-row-workspace_files')

    // one row per resource, nothing synthesized and nothing filtered out
    expect(rowNodes()).toHaveLength(3)
    ;['workspace_files', 'npm_cache', 'container'].forEach((name) => {
      expect(screen.getByTestId(`session-resource-row-${name}`)).toBeInTheDocument()
    })

    // live row: name / effective_level / source verbatim
    expect(screen.getByTestId('session-resource-row-workspace_files')).toHaveTextContent('workspace_files')
    expect(screen.getByTestId('session-resource-effective-workspace_files')).toHaveTextContent('effective: read')
    expect(screen.getByTestId('session-resource-source-workspace_files')).toHaveTextContent('source: workspace ceiling (read)')

    // the banned row IS listed, carrying its literal effective_level + source
    expect(screen.getByTestId('session-resource-effective-npm_cache')).toHaveTextContent('effective: banned')
    expect(screen.getByTestId('session-resource-source-npm_cache')).toHaveTextContent('source: session grant')

    // the container row's boolean false renders as the TEXT "false"
    expect(screen.getByTestId('session-resource-effective-container')).toHaveTextContent('effective: false')
    expect(screen.getByTestId('session-resource-effective-container').textContent).toBe('effective: false')

    // a null workspace_ceiling renders as an em dash
    expect(screen.getByTestId('session-resource-ceiling-container').textContent).toBe(
      'workspace ceiling: ' + EM_DASH
    )
    // ... and a present ceiling is its raw value
    expect(screen.getByTestId('session-resource-ceiling-npm_cache').textContent).toBe(
      'workspace ceiling: write'
    )

    // session_policy "deny" is echoed verbatim ...
    expect(screen.getByTestId('session-resource-session-npm_cache')).toHaveTextContent('policy: deny')
    // ... while an "allow" row does NOT paint a policy at all
    expect(screen.getByTestId('session-resource-session-workspace_files').textContent).not.toContain('policy')
  })

  it('echoes a non-empty fail_closed_reason verbatim in the fail-closed note', async () => {
    const reason = 'permission store unreadable: vault key missing'
    stubFetch(okResponse(payload({ resources: mixedResources(), fail_closed_reason: reason })))

    render(<SessionResourceList sessionId={SESSION_ID} />)

    const note = await screen.findByTestId('session-resource-fail-closed')
    expect(note).toHaveTextContent(reason)
    expect(note.textContent).toContain(reason)
  })

  it('renders no fail-closed note at all when fail_closed_reason is empty', async () => {
    stubFetch(okResponse(payload({ resources: mixedResources(), fail_closed_reason: '' })))

    render(<SessionResourceList sessionId={SESSION_ID} />)
    await screen.findByTestId('session-resource-row-workspace_files')

    expect(screen.queryByTestId('session-resource-fail-closed')).toBeNull()
    expect(rowNodes()).toHaveLength(3)
  })

  it('HTTP 404 is reported as the missing permission source (role=alert), with zero rows and no empty copy', async () => {
    stubFetch({ ok: false, status: 404, json: async () => ({ detail: 'session not found' }) })

    render(<SessionResourceList sessionId={SESSION_ID} />)

    const alert = await screen.findByTestId('session-resource-error')
    expect(alert).toHaveAttribute('role', 'alert')
    expect(screen.getByRole('alert')).toBe(alert)
    expect(alert).toHaveTextContent('has no stored permission source')
    expect(alert).toHaveTextContent('HTTP 404')

    expect(rowNodes()).toHaveLength(0)
    expect(screen.queryByTestId('session-resource-empty')).toBeNull()
  })

  it('HTTP 500 is reported as a permission store read failure, with zero rows and no empty copy', async () => {
    stubFetch({ ok: false, status: 500, json: async () => ({ detail: 'store unreadable' }) })

    render(<SessionResourceList sessionId={SESSION_ID} />)

    const alert = await screen.findByTestId('session-resource-error')
    expect(alert).toHaveAttribute('role', 'alert')
    expect(alert).toHaveTextContent('permission store read failed')
    expect(alert).toHaveTextContent('HTTP 500')

    expect(rowNodes()).toHaveLength(0)
    expect(screen.queryByTestId('session-resource-empty')).toBeNull()
  })

  it('a 2xx whose body carries no resources array becomes the ERROR note, not the empty copy', async () => {
    stubFetch(okResponse({ resources: { nope: true }, resolved_at: '', fail_closed_reason: '' }))

    render(<SessionResourceList sessionId={SESSION_ID} />)

    const alert = await screen.findByTestId('session-resource-error')
    expect(alert).toHaveAttribute('role', 'alert')
    expect(alert).toHaveTextContent('permission store read failed')

    expect(rowNodes()).toHaveLength(0)
    expect(screen.queryByTestId('session-resource-empty')).toBeNull()
  })

  it('a successful EMPTY array renders the empty copy and zero rows', async () => {
    stubFetch(okResponse(payload({ resources: [] })))

    render(<SessionResourceList sessionId={SESSION_ID} />)

    const empty = await screen.findByTestId('session-resource-empty')
    expect(empty).toHaveTextContent('No resources in the session grant map or the workspace ceiling.')
    expect(rowNodes()).toHaveLength(0)
    expect(screen.queryByTestId('session-resource-error')).toBeNull()
  })

  it('is list-only: zero button/input/select elements and exactly ONE bare GET-shaped fetch call', async () => {
    const fetchMock = stubFetch(okResponse(payload({ resources: mixedResources() })))

    const { container } = render(<SessionResourceList sessionId={SESSION_ID} />)
    await screen.findByTestId('session-resource-row-workspace_files')

    // no write surface of any kind
    expect(container.querySelectorAll('button')).toHaveLength(0)
    expect(container.querySelectorAll('input')).toHaveLength(0)
    expect(container.querySelectorAll('select')).toHaveLength(0)

    // exactly one call, to the /resources URL, with no options/method argument
    expect(fetchMock).toHaveBeenCalledTimes(1)
    const call = fetchMock.mock.calls[0]
    expect(String(call[0])).toBe(RESOURCES_URL)
    expect(call.length).toBe(1)
    expect(call[1]).toBeUndefined()
  })

  it('echoes resolved_at verbatim', async () => {
    const resolvedAt = '2026-12-19T02:00:00.123456+00:00'
    stubFetch(okResponse(payload({ resources: mixedResources(), resolved_at: resolvedAt })))

    render(<SessionResourceList sessionId={SESSION_ID} />)

    const note = await screen.findByTestId('session-resource-resolved-at')
    expect(note.textContent).toContain(resolvedAt)
  })

  it('renders an entry-map session grant per entry: SERVED labels in SERVED order, the STORED policy tokens, and any UNNAMED stored entry kept last', async () => {
    stubFetch(okResponse(payload({
      resources: [
        resource({
          name: 'filesystem',
          // stored order is NOT the served order, and 'chmod' is not in the
          // served vocabulary at all
          session_level: { chmod: 'allow', write: 'deny', read: 'ask' },
          session_policy: 'allow',
          workspace_ceiling: { read: 'allow', write: 'ask' },
          effective_level: { write: 'deny', read: 'ask' },
          source: 'session grant',
        }),
      ],
    })))

    render(<SessionResourceList sessionId={SESSION_ID} />)

    const sessionCell = await screen.findByTestId('session-resource-session-filesystem')
    const entries = Array.from(
      sessionCell.querySelectorAll('[data-testid^="session-resource-entries-filesystem-entry-"]'),
    )
    // served entries first, in the exact order the vocab served them; the
    // unnamed stored entry ('chmod') is preserved AFTER them, never dropped
    expect(entries.map((node) => node.getAttribute('data-testid'))).toEqual([
      'session-resource-entries-filesystem-entry-read',
      'session-resource-entries-filesystem-entry-write',
      'session-resource-entries-filesystem-entry-chmod',
    ])
    // served LABELS, stored policy tokens
    expect(entries.map((node) => node.textContent)).toEqual([
      'read files: ask',
      'write files: deny',
      'chmod: allow',
    ])
    // an entry the served vocab does not name is flagged, never invented
    expect(entries.map((node) => node.getAttribute('data-entry-served'))).toEqual([
      'true',
      'true',
      'false',
    ])
    expect(sessionCell.textContent).toBe('session: read files: ask, write files: deny, chmod: allow')

    // the effective read, also an entry map, is named by the served vocab too
    const effectiveCell = screen.getByTestId('session-resource-effective-filesystem')
    const effectiveEntries = Array.from(
      effectiveCell.querySelectorAll('[data-testid^="session-resource-effective-entries-filesystem-entry-"]'),
    )
    expect(effectiveEntries.map((node) => node.textContent)).toEqual([
      'read files: ask',
      'write files: deny',
    ])

    // the ceiling is echoed verbatim (the server-authored tokens, its order)
    expect(screen.getByTestId('session-resource-ceiling-filesystem').textContent)
      .toBe('workspace ceiling: read: allow, write: ask')
  })

  it('renders a legacy two-axis {level, policy} read as its two stored axes, never as JSON or [object Object]', async () => {
    stubFetch(okResponse(payload({
      resources: [
        resource({
          name: 'filesystem',
          session_level: { level: 'read', policy: 'allow' },
          session_policy: 'allow',
          workspace_ceiling: { level: 'read', policy: 'allow' },
          effective_level: { level: 'write', policy: 'deny' },
          source: 'workspace ceiling (read)',
        }),
      ],
    })))

    const { container } = render(<SessionResourceList sessionId={SESSION_ID} />)

    const sessionCell = await screen.findByTestId('session-resource-session-filesystem')
    expect(sessionCell.textContent).toBe('session: read \u00b7 policy: allow')
    expect(screen.getByTestId('session-resource-effective-filesystem').textContent)
      .toBe('effective: write \u00b7 policy: deny')
    expect(screen.getByTestId('session-resource-ceiling-filesystem').textContent)
      .toBe('workspace ceiling: read \u00b7 policy: allow')
    // no raw JSON and no JS object coercion anywhere in the row
    expect(container.textContent).not.toContain('[object Object]')
    expect(container.textContent).not.toContain('"level"')
  })

  it('with the vocabulary UNAVAILABLE ({}) still lists an entry map by its stored entry names, flagged as not served, and invents nothing', async () => {
    // the endpoint's documented failure return: {} = UNAVAILABLE, not "no permissions"
    useStore.setState({ permissionVocab: {} })
    stubFetch(okResponse(payload({
      resources: [
        resource({
          name: 'filesystem',
          session_level: { read: 'ask', write: 'deny' },
          session_policy: 'allow',
          workspace_ceiling: null,
          effective_level: { read: 'ask', write: 'deny' },
          source: 'session grant',
        }),
      ],
    })))

    const { container } = render(<SessionResourceList sessionId={SESSION_ID} />)

    const sessionCell = await screen.findByTestId('session-resource-session-filesystem')
    const entries = Array.from(
      sessionCell.querySelectorAll('[data-testid^="session-resource-entries-filesystem-entry-"]'),
    )
    // the stored entry names are the only honest labels left; the stored order
    expect(entries.map((node) => node.textContent)).toEqual(['read: ask', 'write: deny'])
    expect(entries.map((node) => node.getAttribute('data-entry-served'))).toEqual(['false', 'false'])
    // nothing the store did not serve is painted
    expect(container.textContent).not.toContain('read files')
    expect(container.textContent).not.toContain('write files')
    expect(container.textContent).not.toContain('[object Object]')
  })
})
