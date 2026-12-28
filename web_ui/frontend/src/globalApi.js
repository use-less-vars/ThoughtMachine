// --- globalApi.js ---
// API access for the Global Management landing view (WorkspaceSelector).
// Every endpoint here is optional: the backend may not expose it yet, so all
// fetchers degrade to null / [] instead of throwing.

const API_BASE = ''

async function safeGet(url) {
  try {
    const res = await fetch(API_BASE + url)
    if (!res.ok) return null
    return await res.json()
  } catch {
    return null
  }
}

export async function fetchGlobalSummary() {
  const data = await safeGet('/api/global/summary')
  return data && typeof data === 'object' ? data : null
}

export async function fetchVaultStatus() {
  const data = await safeGet('/api/vault/status')
  return data && typeof data === 'object' ? data : null
}

export async function fetchResourceCatalog() {
  const data = await safeGet('/api/resource-catalog')
  if (Array.isArray(data)) return data
  if (data && Array.isArray(data.items)) return data.items
  return []
}

// Permission safe defaults published by the backend's SINGLE owner
// (thoughtmachine.security.SAFE_DEFAULTS via GET /api/permission-defaults).
// Returns the object (network defaults to 'banned') or null when the backend
// does not expose the endpoint yet -- callers then keep their boot fallback.
export async function fetchPermissionDefaults() {
  const data = await safeGet('/api/permission-defaults')
  return data && typeof data === 'object' && !Array.isArray(data) ? data : null
}

// The entry-policy permission VOCABULARY published by the backend's single owner
// (security/resource_catalog.py ENTRY_VOCAB / ENTRY_POLICIES via
// GET /api/permission-vocab).  The body is an object keyed by resource name:
//   { resource: { entries: [{ name, label, ask_meaningful, display_only }],
//                 policies: ['deny','ask','allow'], display_only: bool } }
// It degrades to null on any transport/parse failure -- and the endpoint itself
// answers {} when its ENTRY_VOCAB import fails, which the readers in
// data/permissionVocab.js treat as UNAVAILABLE (isVocabAvailable).
export async function fetchPermissionVocab() {
  const data = await safeGet('/api/permission-vocab')
  return data && typeof data === 'object' && !Array.isArray(data) ? data : null
}

// GET /api/credentials serves a BARE ARRAY OF NAME STRINGS
// (web_ui/backend/global_routes.py) -- ["ALPHA","BETA"], no wrapper object.
// The view (components/GlobalCredentials.jsx) reads `c.name` for the label,
// the React key and the delete target, so EVERY tolerated payload is mapped
// here to [{ name: <non-empty string> }].  Entries with no usable name are
// dropped: a nameless row must never reach a component (it renders blank and
// its Delete button cannot fire).
function toCredentialRows(list) {
  if (!Array.isArray(list)) return []
  const rows = []
  for (const entry of list) {
    const raw = typeof entry === 'string' ? entry : entry && typeof entry === 'object' ? entry.name : null
    if (typeof raw !== 'string' || raw.trim() === '') continue
    rows.push({ name: raw })
  }
  return rows
}

export async function fetchCredentials() {
  const data = await safeGet('/api/credentials')
  if (Array.isArray(data)) return toCredentialRows(data)
  if (data && Array.isArray(data.credentials)) return toCredentialRows(data.credentials)
  if (data && Array.isArray(data.items)) return toCredentialRows(data.items)
  return []
}

// GET /api/credentials as a list of NAMES, or null when the vault list could
// NOT be read (transport error, HTTP error, or a payload in none of the
// tolerated shapes).  fetchCredentials() above folds "vault unreadable" and
// "vault empty" to the same [], which is right for the vault list view and
// wrong for a reader that must never claim a secret is MISSING on the strength
// of a failed read -- that reader calls this instead.
export async function fetchCredentialNames() {
  const data = await safeGet('/api/credentials')
  if (Array.isArray(data)) return toCredentialRows(data).map((c) => c.name)
  if (data && Array.isArray(data.credentials)) return toCredentialRows(data.credentials).map((c) => c.name)
  if (data && Array.isArray(data.items)) return toCredentialRows(data.items).map((c) => c.name)
  return null
}

export async function createCredential({ name, secret }) {
  try {
    const res = await fetch(API_BASE + '/api/credentials', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, value: secret }),
    })
    return res.ok
  } catch {
    return false
  }
}

// POST /api/credentials is an UPSERT (web_ui/backend/global_routes.py): the same
// route creates a credential the vault does not hold yet ({"created": true})
// or REPLACES the stored value of one it already holds ({"updated": true}, the
// rotation path, which also emits the CREDENTIAL_ROTATED audit event).  The
// response body is the only place that distinction exists, so it is resolved
// HERE into one outcome token the view turns into its own message:
//   'created' | 'rotated' | 'saved' (a 2xx whose body names neither), and null
// when nothing was written (non-2xx or transport failure).
export async function upsertCredential({ name, secret }) {
  try {
    const res = await fetch(API_BASE + '/api/credentials', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, value: secret }),
    })
    if (!res.ok) return null
    let data = null
    try {
      data = await res.json()
    } catch {
      data = null
    }
    if (data && data.created) return 'created'
    if (data && data.updated) return 'rotated'
    return 'saved'
  } catch {
    return null
  }
}

// The SAME POST, but a failure is REPORTED instead of collapsed to null: the
// route answers 400 with a JSON `detail` saying why the name was refused
// (thoughtmachine/validation.py `validate_credential_name`, reached through
// global_routes._validate_credential_name), and upsertCredential() above throws
// that body away.  Success is unchanged ('created' | 'rotated' | 'saved'); a
// non-2xx resolves { error: true, detail } -- detail the body's non-empty
// string `detail`, else null -- and a transport failure resolves null, exactly
// as upsertCredential() does today (so the caller keeps its own fallback).
export async function upsertCredentialDetailed({ name, secret }) {
  try {
    const res = await fetch(API_BASE + '/api/credentials', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, value: secret }),
    })
    let data = null
    try {
      data = await res.json()
    } catch {
      data = null
    }
    if (!res.ok) {
      const detail = data && typeof data.detail === 'string' && data.detail.trim() ? data.detail : null
      return { error: true, detail }
    }
    if (data && data.created) return 'created'
    if (data && data.updated) return 'rotated'
    return 'saved'
  } catch {
    return null
  }
}

// The definition label a "used by" join shows: the catalog row's own
// display_name (the backend's label), else its name.
function definitionLabel(row) {
  const display = typeof row.display_name === 'string' ? row.display_name.trim() : ''
  if (display) return display
  return typeof row.name === 'string' ? row.name.trim() : ''
}

// The "used by" join: which DECLARED DEFINITIONS name each credential.
// Source of truth: GET /api/resource-catalog, whose rows carry the DERIVED
// `needs.credentials` (server.py `_with_resource_declaration` reads it from the
// solver definitions' `needs.credentials` -- the only per-resource credential
// declaration in the tree).
//
// Resolves to { <credential name>: [<definition label>, ...] }, or NULL when the
// payload could not be read as an ARRAY: an unreadable catalog means UNKNOWN,
// never "declared nowhere", and the view renders no line at all for it.  The
// {items:[...]} wrapper is deliberately NOT unwrapped here -- the served body is
// the bare array, and accepting a wrapper would turn a stub/absent catalog into
// a confident (and false) "not declared in any definition" on every row.
export async function fetchCredentialUsedBy() {
  const data = await safeGet('/api/resource-catalog')
  if (!Array.isArray(data)) return null
  const references = {}
  for (const row of data) {
    if (!row || typeof row !== 'object') continue
    const needs = row.needs
    const declared = needs && Array.isArray(needs.credentials) ? needs.credentials : []
    const label = definitionLabel(row)
    if (!label) continue
    for (const credential of declared) {
      if (typeof credential !== 'string' || credential.trim() === '') continue
      const key = credential.trim()
      if (!references[key]) references[key] = []
      if (!references[key].includes(label)) references[key].push(label)
    }
  }
  return references
}

export async function deleteCredential(name) {
  try {
    const res = await fetch(API_BASE + '/api/credentials/' + encodeURIComponent(name), {
      method: 'DELETE',
    })
    return res.ok
  } catch {
    return false
  }
}

export async function fetchVaultRepairStatus() {
  const data = await safeGet('/api/vault/repair/status')
  return data && typeof data === 'object' ? data : null
}

export async function fetchVaultRepairApply(payload) {
  try {
    const res = await fetch(API_BASE + '/api/vault/repair/apply', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload || {}),
    })
    if (!res.ok) return null
    return await res.json()
  } catch {
    return null
  }
}

export async function fetchProviders() {
  const data = await safeGet('/api/providers')
  return Array.isArray(data) ? data : null
}

export async function saveProvider(provider) {
  try {
    const res = await fetch(API_BASE + '/api/providers', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ provider: provider || {} }),
    })
    if (!res.ok) return null
    return await res.json()
  } catch {
    return null
  }
}

// Make one provider profile the store-wide default agent provider.
// POST /api/providers/{id}/activate echoes {activated, provider}; returns the
// echoed payload, or null when the backend refused / is unreachable.
export async function activateProvider(id) {
  try {
    const res = await fetch(API_BASE + '/api/providers/' + encodeURIComponent(id) + '/activate', {
      method: 'POST',
    })
    if (!res.ok) return null
    return await res.json()
  } catch {
    return null
  }
}

export async function deleteProvider(id) {
  try {
    const res = await fetch(API_BASE + '/api/providers/' + encodeURIComponent(id), {
      method: 'DELETE',
    })
    if (!res.ok) return null
    return await res.json()
  } catch {
    return null
  }
}

