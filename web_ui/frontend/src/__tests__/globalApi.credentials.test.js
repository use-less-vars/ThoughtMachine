// @vitest-environment jsdom
/*
 * globalApi.credentials.test.js — fetchCredentials() maps every tolerated
 * payload to ONE row shape: [{ name: <non-empty string> }].
 *
 * GET /api/credentials serves a BARE ARRAY OF NAME STRINGS
 * (web_ui/backend/global_routes.py -> ["ALPHA","BETA"]), and the view
 * (components/GlobalCredentials.jsx) reads `c.name` for the row label, the
 * React key and the delete target.  Handing the strings straight through
 * produced blank-named rows with a dead Delete button, so the mapping lives
 * in the api layer and every entry without a usable name is dropped.
 *
 * The fetch boundary is stubbed and nothing above it is mocked: the tests
 * assert what fetchCredentials() RESOLVES TO, never its internals.
 */
import { describe, it, expect, afterEach, vi } from 'vitest'
import { fetchCredentials } from '../globalApi'

const jsonOk = (data, status = 200) => ({
  ok: true,
  status,
  json: async () => data,
  text: async () => JSON.stringify(data),
})

// Stub fetch with one GET /api/credentials body and return the rows.
async function rowsFor(body) {
  const fetchMock = vi.fn(async () => jsonOk(body))
  vi.stubGlobal('fetch', fetchMock)
  const rows = await fetchCredentials()
  return { fetchMock, rows }
}

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('fetchCredentials row normalizer (GET /api/credentials)', () => {
  it('maps the SERVED bare string array to {name} rows', async () => {
    const { fetchMock, rows } = await rowsFor(['ALPHA', 'BETA'])
    expect(rows).toEqual([{ name: 'ALPHA' }, { name: 'BETA' }])
    expect(fetchMock).toHaveBeenCalledWith('/api/credentials')
  })

  it('keeps objects that carry a string name (nothing but the name survives)', async () => {
    const { rows } = await rowsFor([
      { name: 'ALPHA', created_at: '2026-01-01', scope: 'global' },
      { name: 'BETA' },
    ])
    expect(rows).toEqual([{ name: 'ALPHA' }, { name: 'BETA' }])
  })

  it('unwraps the {credentials:[...]} wrapper', async () => {
    const { rows } = await rowsFor({ credentials: ['ALPHA', { name: 'BETA' }] })
    expect(rows).toEqual([{ name: 'ALPHA' }, { name: 'BETA' }])
  })

  it('unwraps the {items:[...]} wrapper', async () => {
    const { rows } = await rowsFor({ items: ['ALPHA', { name: 'BETA' }] })
    expect(rows).toEqual([{ name: 'ALPHA' }, { name: 'BETA' }])
  })

  it('answers [] for a payload that is not a credential list at all', async () => {
    expect((await rowsFor(null)).rows).toEqual([])
    expect((await rowsFor(7)).rows).toEqual([])
    expect((await rowsFor('ALPHA')).rows).toEqual([])
    expect((await rowsFor(undefined)).rows).toEqual([])
    expect((await rowsFor({})).rows).toEqual([])
    expect((await rowsFor({ credentials: 'ALPHA' })).rows).toEqual([])
  })

  it('drops an object with no usable name so a nameless row never reaches the view', async () => {
    const { rows } = await rowsFor([
      'ALPHA',
      null,
      undefined,
      7,
      {},
      { name: '' },
      { name: '   ' },
      { name: 42 },
      { name: null },
      { name: 'BETA' },
    ])
    expect(rows).toEqual([{ name: 'ALPHA' }, { name: 'BETA' }])
  })

  it('answers [] when the request fails (HTTP error), never a throw', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({ ok: false, status: 500, json: async () => ['ALPHA'], text: async () => '' }))
    )
    await expect(fetchCredentials()).resolves.toEqual([])
  })
})
