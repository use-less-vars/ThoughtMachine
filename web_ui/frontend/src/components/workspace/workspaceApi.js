// --- workspaceApi.js ---
// API access for the Workspace Detail page (Layer 2 core).
// Unlike globalApi.js (degrading safeGet), these fetchers throw on non-ok so
// the page can surface backend errors inline.

const API_BASE = ''

// Extract a human-readable message from an error response body. Handles:
//   {errors: [string, ...]}                  — PUT /permissions validation errors
//   {detail: {errors: [string, ...]}}        — same, wrapped by FastAPI HTTPException
//   {detail: {errors: [{code, message}]}}    — the reference routes
//   {detail: "message"}                      — plain FastAPI detail
//   {detail: [{loc, msg, type}, ...]}        — FastAPI request-validation errors
//
// Errors arrive as plain strings on the permission route and as {code, message}
// OBJECTS on the reference routes; joining an object into a string would render
// "[object Object]" to the user, so each entry is reduced to its message text
// first.
function errorEntryText(entry) {
  if (typeof entry === 'string') return entry || null
  if (entry && typeof entry === 'object') {
    if (typeof entry.message === 'string' && entry.message) return entry.message
    if (typeof entry.msg === 'string' && entry.msg) return entry.msg
  }
  return null
}

function errorListText(list) {
  if (!Array.isArray(list)) return null
  const messages = list.map(errorEntryText).filter(Boolean)
  return messages.length > 0 ? messages.join('; ') : null
}

function extractErrorMessage(body) {
  if (!body || typeof body !== 'object') return 'Request failed'
  const topLevel = errorListText(body.errors)
  if (topLevel) return topLevel
  const detail = body.detail
  if (typeof detail === 'string' && detail) return detail
  if (detail && typeof detail === 'object') {
    const nested = errorListText(detail.errors)
    if (nested) return nested
    if (Array.isArray(detail)) {
      const messages = detail.map(errorEntryText).filter(Boolean)
      if (messages.length > 0) return messages.join('; ')
    }
  }
  return 'Request failed'
}

async function parseError(res) {
  let body = null
  try {
    body = await res.json()
  } catch {
    // Non-JSON error body — fall through to the generic message.
  }
  return new Error(extractErrorMessage(body))
}

export async function fetchWorkspaceSummary(workspaceId) {
  const res = await fetch(
    API_BASE + '/api/workspace/' + encodeURIComponent(workspaceId) + '/summary'
  )
  if (!res.ok) throw await parseError(res)
  return res.json()
}

// `payload` is { permissions: {...} } plus allow_host_resources ONLY when the
// caller wants to change it (the backend treats an absent key as "unchanged").
export async function updateWorkspacePermissions(workspaceId, payload) {
  const res = await fetch(
    API_BASE + '/api/workspace/' + encodeURIComponent(workspaceId) + '/permissions',
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }
  )
  if (!res.ok) throw await parseError(res)
  return res.json()
}

// Renames a workspace: PUT /api/workspace/{id}/label with `{ label }` and
// NOTHING else (the route changes the label only, never permissions). A blank
// label is refused with 422 and an unknown id with 404; both bodies travel
// through parseError so the page shows the backend message verbatim.
export async function updateWorkspaceLabel(workspaceId, label) {
  const res = await fetch(
    API_BASE + '/api/workspace/' + encodeURIComponent(workspaceId) + '/label',
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ label }),
    }
  )
  if (!res.ok) throw await parseError(res)
  return res.json()
}

// Global tool registry (read-only list for the Tools tab). Measured truth:
// `enabled` is the literal `true` for every tool, and `disabled_reason` is
// computed only for `host_bash`, from the GLOBAL
// `user/defaults.json` `session_permissions.host_bash`
// (web_ui/backend/server.py:4854-4869). Neither comes from this workspace's
// config and neither comes from a global `allow_host_resources`: that switch
// is a WORKSPACE key only — read by tools/host_resource_policy.py:74, written
// by web_ui/backend/workspace_routes.py:3476, served in the workspace summary
// at :4055/:4068 (no global owner exists; pinned by
// tests/test_allow_host_resources_one_truth.py).
// Response: { tools: [{name, enabled, disabled_reason, permission_level}] }
export async function fetchTools() {
  const res = await fetch(API_BASE + '/api/tools')
  if (!res.ok) throw await parseError(res)
  return res.json()
}

// The workspace's credential REFERENCES (names only) with their resolution
// status (read-only list for the Credentials tab). No credential value is
// accepted, stored or returned by this surface.
// Response: { workspace_id, references: [{name, status, resolved_from,
//   imported_at, reason?}], fail_closed_reason, resolved_at }
// `status` is 'resolved' or 'dangling'; `reason` is present only when dangling.
export async function fetchCredentialReferences(workspaceId) {
  const res = await fetch(
    API_BASE +
      '/api/workspace/' +
      encodeURIComponent(workspaceId) +
      '/credential-references'
  )
  if (!res.ok) throw await parseError(res)
  return res.json()
}

// The workspace's provider REFERENCES (ids only, the reused capabilities.json
// `allowed_providers` list) with their resolution status (read-only list for
// the Providers tab). No API key or other key material is accepted, stored or
// returned by this surface.
// Response: { workspace_id, references: [{provider_id, status, label,
//   imported_at, reason?}], fail_closed_reason, resolved_at }
// `status` is 'resolved' or 'dangling'; `reason` is present only when dangling;
// `label` is the profile's public label and is null when dangling;
// `imported_at` is always null on this surface.
export async function fetchProviderReferences(workspaceId) {
  const res = await fetch(
    API_BASE +
      '/api/workspace/' +
      encodeURIComponent(workspaceId) +
      '/provider-references'
  )
  if (!res.ok) throw await parseError(res)
  return res.json()
}

// ── Reference mutations ──────────────────────────────────────────────────────
// The four writes on the workspace reference surfaces. The request bodies are
// EXACT: the backend rejects any unexpected key, so each POST sends exactly one
// key (`name` / `provider_id`) and each DELETE sends no body at all.
//
// Responses:
//   POST   returns the FULL report {workspace_id, references, fail_closed_reason,
//          resolved_at}
//   DELETE returns {workspace_id, removed, references} — no fail_closed_reason
//          and no resolved_at, so the caller must not carry those two notes over.

export async function addCredentialReference(workspaceId, name) {
  const res = await fetch(
    API_BASE +
      '/api/workspace/' +
      encodeURIComponent(workspaceId) +
      '/credential-references',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name }),
    }
  )
  if (!res.ok) throw await parseError(res)
  return res.json()
}

export async function removeCredentialReference(workspaceId, name) {
  const res = await fetch(
    API_BASE +
      '/api/workspace/' +
      encodeURIComponent(workspaceId) +
      '/credential-references/' +
      encodeURIComponent(name),
    { method: 'DELETE' }
  )
  if (!res.ok) throw await parseError(res)
  return res.json()
}

export async function addProviderReference(workspaceId, providerId) {
  const res = await fetch(
    API_BASE +
      '/api/workspace/' +
      encodeURIComponent(workspaceId) +
      '/provider-references',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ provider_id: providerId }),
    }
  )
  if (!res.ok) throw await parseError(res)
  return res.json()
}

export async function removeProviderReference(workspaceId, providerId) {
  const res = await fetch(
    API_BASE +
      '/api/workspace/' +
      encodeURIComponent(workspaceId) +
      '/provider-references/' +
      encodeURIComponent(providerId),
    { method: 'DELETE' }
  )
  if (!res.ok) throw await parseError(res)
  return res.json()
}

// The workspace's MCP server CONFIGURATIONS (read-only list for the MCP Servers
// tab). GET /api/workspace/{id}/mcp_servers serves the workspace's
// mcp_servers.json VERBATIM as a bare JSON array -- no field whitelist -- so a
// row MAY carry env / args / headers / a secret-shaped key. This fetcher is
// transport only: the tab renders entries by NAME and COUNT, never by value.
// Response: [ {name?, transport?, type?, description?, enabled?, disabled?,
//   url?, env?, args?, headers?, ...}, ... ]
// A 2xx whose body is NOT an array is a failed read, not an empty list.
export async function fetchMcpServers(workspaceId) {
  const res = await fetch(
    API_BASE + '/api/workspace/' + encodeURIComponent(workspaceId) + '/mcp_servers'
  )
  if (!res.ok) throw await parseError(res)
  const payload = await res.json()
  if (!Array.isArray(payload)) {
    throw new Error('no mcp_servers array in the response')
  }
  return payload
}

// The vendors this workspace can reach (read-only list for the Vendors tab).
// GET /api/workspace/{id}/vendors serves { workspace_id, vendors: [...], count }.
// Each row is EXACTLY these 11 keys:
//   {id, label, endpoint, placeholders, endpoint_class, protocol, docs_url,
//    key_env_vars, evidence, source, blocked_reason}
// `endpoint_class` is 'fixed' | 'template' | 'unavailable'; an 'unavailable'
// row carries a null `endpoint` plus a non-empty `blocked_reason`.
// A 2xx whose body has no `vendors` array is a failed read, not an empty list.
export async function fetchVendors(workspaceId) {
  const res = await fetch(
    API_BASE + '/api/workspace/' + encodeURIComponent(workspaceId) + '/vendors'
  )
  if (!res.ok) throw await parseError(res)
  const payload = await res.json()
  if (!payload || typeof payload !== 'object' || !Array.isArray(payload.vendors)) {
    throw new Error('no vendors array in the response')
  }
  return payload
}

