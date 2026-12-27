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
import {
  fetchCredentialUsedBy,
  fetchCredentials,
  upsertCredential,
  upsertCredentialDetailed,
} from '../globalApi'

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

/*
 * upsertCredential() resolves the POST /api/credentials BODY to one outcome
 * token -- {"created": true} (new), {"updated": true} (rotation) or 'saved' for
 * any other 2xx -- and null when nothing was written.
 */
describe('upsertCredential outcome (POST /api/credentials)', () => {
  function stubPost(body, ok = true) {
    const fetchMock = vi.fn(async () => ({
      ok,
      status: ok ? 200 : 500,
      json: async () => body,
      text: async () => JSON.stringify(body),
    }))
    vi.stubGlobal('fetch', fetchMock)
    return fetchMock
  }

  it("answers 'created' for the newly-created body", async () => {
    stubPost({ created: true })
    await expect(upsertCredential({ name: 'ALPHA', secret: 's3cret' })).resolves.toBe('created')
  })

  it("answers 'rotated' for the updated body (the rotation path)", async () => {
    stubPost({ updated: true })
    await expect(upsertCredential({ name: 'ALPHA', secret: 's3cret' })).resolves.toBe('rotated')
  })

  it("answers 'saved' for a 2xx body naming neither", async () => {
    stubPost({ ok: true })
    await expect(upsertCredential({ name: 'ALPHA', secret: 's3cret' })).resolves.toBe('saved')
  })

  it('answers null on a non-2xx and never throws', async () => {
    stubPost({ detail: 'bad' }, false)
    await expect(upsertCredential({ name: 'ALPHA', secret: 's3cret' })).resolves.toBeNull()
  })

  it('answers null when the request throws', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        throw new Error('offline')
      })
    )
    await expect(upsertCredential({ name: 'ALPHA', secret: 's3cret' })).resolves.toBeNull()
  })

  it('posts the backend body {name, value} to /api/credentials', async () => {
    const fetchMock = stubPost({ created: true })
    await upsertCredential({ name: 'ALPHA', secret: 's3cret' })
    expect(fetchMock).toHaveBeenCalledWith('/api/credentials', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: 'ALPHA', value: 's3cret' }),
    })
  })
})

/*
 * fetchCredentialUsedBy() joins each credential name to the definitions that
 * DECLARE it, read from the catalog rows' `needs.credentials`.
 */
describe('fetchCredentialUsedBy (GET /api/resource-catalog)', () => {
  function stubCatalog(body) {
    const fetchMock = vi.fn(async () => jsonOk(body))
    vi.stubGlobal('fetch', fetchMock)
    return fetchMock
  }

  it('joins each credential to the definitions that declare it', async () => {
    const fetchMock = stubCatalog([
      { name: 'ee_solver', display_name: 'EE Solver', needs: { credentials: ['EE_KEY'] } },
      { name: 'solver_two', display_name: 'Solver Two', needs: { credentials: ['EE_KEY', 'OTHER'] } },
      { name: 'git', display_name: 'Git', needs: { credentials: [] } },
    ])
    await expect(fetchCredentialUsedBy()).resolves.toEqual({
      EE_KEY: ['EE Solver', 'Solver Two'],
      OTHER: ['Solver Two'],
    })
    expect(fetchMock).toHaveBeenCalledWith('/api/resource-catalog')
  })

  it('labels a definition by its name when the row carries no display_name', async () => {
    stubCatalog([{ name: 'ee_solver', needs: { credentials: ['EE_KEY'] } }])
    await expect(fetchCredentialUsedBy()).resolves.toEqual({ EE_KEY: ['ee_solver'] })
  })

  it('ignores rows without a needs block or with a non-list credentials field', async () => {
    stubCatalog([
      { name: 'git', display_name: 'Git', needs: null },
      { name: 'other', display_name: 'Other' },
      { name: 'bad', display_name: 'Bad', needs: { credentials: 'EE_KEY' } },
    ])
    await expect(fetchCredentialUsedBy()).resolves.toEqual({})
  })

  // UNKNOWN is never rendered as "declared nowhere", so anything that is not a
  // bare ARRAY (including the {items:[...]} wrapper) resolves to null.
  it('answers null for a payload that is not an array', async () => {
    const bodies = [
      null,
      7,
      'ALPHA',
      {},
      { items: [] },
      { items: [{ name: 'ee_solver', needs: { credentials: ['EE_KEY'] } }] },
    ]
    for (const body of bodies) {
      stubCatalog(body)
      await expect(fetchCredentialUsedBy()).resolves.toBeNull()
    }
  })
})

/*
 * upsertCredentialDetailed() is the SAME POST, but it REPORTS the failure the
 * outcome token above collapses to null: a non-2xx resolves { error: true,
 * detail } -- the body's non-empty string `detail`, else null -- a transport
 * failure still resolves null, and the success tokens are unchanged.
 */
describe('upsertCredentialDetailed outcome (POST /api/credentials)', () => {
  function stubPost(body, ok = true) {
    const fetchMock = vi.fn(async () => ({
      ok,
      status: ok ? 200 : 500,
      json: async () => body,
      text: async () => JSON.stringify(body),
    }))
    vi.stubGlobal('fetch', fetchMock)
    return fetchMock
  }

  it('answers the backend detail on a non-2xx body carrying one', async () => {
    const detail =
      'credential name must match ^[A-Z][A-Z0-9_]*$ (a usable environment variable name: it becomes the child env key verbatim)'
    stubPost({ detail }, false)
    await expect(upsertCredentialDetailed({ name: 'ALPHA', secret: 's3cret' })).resolves.toEqual({
      error: true,
      detail,
    })
  })

  it('answers a null detail on a non-2xx body carrying none', async () => {
    stubPost({ ok: false }, false)
    await expect(upsertCredentialDetailed({ name: 'ALPHA', secret: 's3cret' })).resolves.toEqual({
      error: true,
      detail: null,
    })
  })

  it('answers null when the request throws', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        throw new Error('offline')
      })
    )
    await expect(upsertCredentialDetailed({ name: 'ALPHA', secret: 's3cret' })).resolves.toBeNull()
  })

  it("answers 'created' for the newly-created body", async () => {
    stubPost({ created: true })
    await expect(upsertCredentialDetailed({ name: 'ALPHA', secret: 's3cret' })).resolves.toBe(
      'created'
    )
  })

  it("answers 'rotated' for the updated body (the rotation path)", async () => {
    stubPost({ updated: true })
    await expect(upsertCredentialDetailed({ name: 'ALPHA', secret: 's3cret' })).resolves.toBe(
      'rotated'
    )
  })

  it("answers 'saved' for a 2xx body naming neither", async () => {
    stubPost({ ok: true })
    await expect(upsertCredentialDetailed({ name: 'ALPHA', secret: 's3cret' })).resolves.toBe(
      'saved'
    )
  })
})
