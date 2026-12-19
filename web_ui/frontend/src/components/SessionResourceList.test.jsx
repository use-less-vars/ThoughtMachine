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
import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, cleanup, waitFor, act } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import SessionResourceList from './SessionResourceList'

const SESSION_ID = 'sess-1'
const RESOURCES_URL = '/api/session/sess-1/resources'
const EM_DASH = '\u2014'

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

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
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
})
