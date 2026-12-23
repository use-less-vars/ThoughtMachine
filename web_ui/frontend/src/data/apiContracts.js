// --- apiContracts.js ---
// API contract documentation for the Phase 3 Workspace Panel.
//
// This module is PURE DOCUMENTATION (dependency-free): nothing imports it at
// runtime. It exists so the frontend/backend boundary stays reviewable in one
// place and so the status of every endpoint the UI touches is explicit.
//
// Routers: workspace_router (prefix `/api/workspace`) and session_router
// (prefix `/api/session`) live in web_ui/backend; the container + health
// endpoints live in server.py.
//
// `status` semantics:
//   'implemented' — the route exists in the backend (verified by grepping the
//                   decorator + path in web_ui/backend); the entry carries
//                   `notes: 'backend source: <file>'`.
//   'pending'     — no backend route found; the entry describes the current
//                   UI fallback so the gap stays visible.

/**
 * API endpoint contract table.
 * implemented: routes the backend actually serves today.
 * pending:     documented contracts with no backend route yet — the UI falls
 *              back (localStorage overlay, bundled placeholder data, or a
 *              placeholder modal).
 * Each entry: { method, path, query?, status, notes }.
 */
export const API_ENDPOINTS = {
  implemented: [
    // --- Workspaces ---------------------------------------------------------
    {
      method: 'GET',
      path: '/api/workspace/list',
      status: 'implemented',
      notes: 'backend source: web_ui/backend/workspace_routes.py',
    },
    {
      method: 'GET',
      path: '/api/workspace/:workspace_id/effective_permissions',
      query: { session_id: 'optional string' },
      status: 'implemented',
      notes: 'backend source: web_ui/backend/workspace_routes.py',
    },

    // --- Health / Docker ----------------------------------------------------
    {
      method: 'GET',
      path: '/api/health/containers',
      status: 'implemented',
      notes: 'backend source: web_ui/backend/server.py (response { status, docker: { available, reason, hint, version, error }, checked_at }; reason: daemon_down|permission_denied|lib_missing|import_failed|docker_host_unreachable)',
    },

    // --- Workers ------------------------------------------------------------
    {
      method: 'GET',
      path: '/api/workspace/:workspace_id/workers',
      query: { name: 'optional string (filter single worker)' },
      status: 'implemented',
      notes: 'backend source: web_ui/backend/workspace_routes.py',
    },
    {
      method: 'POST',
      path: '/api/workspace/:workspace_id/workers',
      status: 'implemented',
      notes: 'backend source: web_ui/backend/workspace_routes.py (201 created; 409 duplicate name)',
    },
    {
      method: 'PUT',
      path: '/api/workspace/:workspace_id/workers/:name',
      status: 'implemented',
      notes: 'backend source: web_ui/backend/workspace_routes.py (404 if worker not found)',
    },
    {
      method: 'DELETE',
      path: '/api/workspace/:workspace_id/workers/:name',
      status: 'implemented',
      notes: 'backend source: web_ui/backend/workspace_routes.py (204 No Content)',
    },

    // --- Containers ---------------------------------------------------------
    {
      method: 'GET',
      path: '/api/workspace/:workspace_id/containers',
      query: { workspace_path: 'string (workspace root)' },
      status: 'implemented',
      notes: 'backend source: web_ui/backend/server.py (response wrapped in { containers: [...] })',
    },
    {
      method: 'POST',
      path: '/api/workspace/:workspace_id/containers/:container_name/start',
      query: { workspace_path: 'string (workspace root)' },
      status: 'implemented',
      notes: 'backend source: web_ui/backend/server.py',
    },
    {
      method: 'POST',
      path: '/api/workspace/:workspace_id/containers/:container_name/stop',
      query: { workspace_path: 'string (workspace root)' },
      status: 'implemented',
      notes: 'backend source: web_ui/backend/server.py',
    },
    {
      method: 'DELETE',
      path: '/api/workspace/:workspace_id/containers/:container_name',
      query: { workspace_path: 'string (workspace root)' },
      status: 'implemented',
      notes: 'backend source: web_ui/backend/server.py',
    },

    // --- Sessions -----------------------------------------------------------
    {
      method: 'POST',
      path: '/api/session/create',
      status: 'implemented',
      notes: 'backend source: web_ui/backend/session_routes.py (response_model CreateSessionResponse)',
    },
    {
      method: 'GET',
      path: '/api/session/list',
      query: { workspace_id: 'optional string (filter by workspace)' },
      status: 'implemented',
      notes: 'backend source: web_ui/backend/session_routes.py (response_model List[SessionListItem])',
    },
    {
      method: 'DELETE',
      path: '/api/session/:session_id',
      query: { workspace_id: 'optional string' },
      status: 'implemented',
      notes: 'backend source: web_ui/backend/session_routes.py (404 if session not found)',
    },
    {
      method: 'GET',
      path: '/api/session/:session_id/resources',
      status: 'implemented',
      notes: 'backend source: web_ui/backend/session_routes.py (LIST-ONLY, no write path; response { resources: [{ name, session_level, session_policy, workspace_ceiling, effective_level, source }], resolved_at, fail_closed_reason }). source is exactly one of "session grant" | "workspace ceiling (<level>)" | "workspace host-resource policy"; effective_level may be "banned" (or the boolean false for container); workspace_ceiling is the raw ceiling value or null; 404 unknown session or no stored permission source, 500 permission store unreadable.',
    },
    {
      method: 'GET',
      path: '/api/resource-catalog',
      status: 'implemented',
      notes: 'backend source: web_ui/backend/server.py (bare JSON array from agent/config/resource_catalog.json, the same file seeded into <vault>/system/resource_catalog.json). READ-ONLY: no route exists to create or edit a catalog entry.',
    },

    // --- Vault repair -------------------------------------------------------
    {
      method: 'GET',
      path: '/api/vault/repair/status',
      status: 'implemented',
      notes: 'backend source: web_ui/backend/vault_repair_routes.py (origin-guarded: 403 unless Origin/Referer matches ^https?://(localhost|127.0.0.1)(:port)?$). Response { run, summary, issues, extra_files, seeded_files, findings, repairs_available }. findings[] = { id, category, issue_category, severity, file, message, suggested_fix, classification, path_in_file }; category is the RISK axis (security_critical|permission_integrity|config_drift|cosmetic) while issue_category is the internal engine category and is never surfaced in the UI. classification: machine_apply|manual_review; severity: error|warning|info; repairs_available = any(classification === "machine_apply").',
    },
    {
      method: 'POST',
      path: '/api/vault/repair/apply',
      status: 'implemented',
      notes: 'backend source: web_ui/backend/vault_repair_routes.py (origin-guarded). Body { repair_ids?: string[], categories?: string[], confirmed: boolean }. Exactly one of repair_ids/categories is required and confirmed must be true; a categories-only request that would sweep a machine_apply security_critical finding is rejected 400 ("security_critical findings require explicit repair_ids selection"). 200 -> { report, backups_created, files_changed, quarantine_moves, errors }.',
    },
  ],

  pending: [
    // --- Workspace config persistence ---------------------------------------
    {
      method: 'PUT',
      path: '/api/workspace/:workspace_id/config',
      status: 'pending',
      notes: 'No backend route. UI fallback: updateWorkspaceConfig persists resources / tools / credentials / sessionDefaults / purposeId / risk to localStorage under `tm.workspace.local.<id>`.',
    },

    // --- Vault credentials --------------------------------------------------
    {
      method: 'GET',
      path: '/api/vault/credentials',
      status: 'pending',
      notes: 'No backend route. UI fallback: CredentialModal offers VAULT_PLACEHOLDERS entries (openai_api_key, github_token, docker_registry_auth, ssh_deploy_key, huggingface_token) with hint "stored in vault".',
    },

    // --- Container logs -----------------------------------------------------
    {
      method: 'GET',
      path: '/api/workspace/:workspace_id/containers/:container_name/logs',
      query: {
        workspace_path: 'string (workspace root)',
        tail: 'number (default 200, max 10000)',
      },
      status: 'implemented',
      notes: 'Implemented at web_ui/backend/server.py:3690 (GET /api/workspace/{workspace_id}/containers/{container_name}/logs, tail default 200 clamped to 10000); returns {container, success, stdout, stderr, duration}. Consumed by src/components/workspace/ContainerLogsViewer.jsx.',
    },
  ],
}

// ---------------------------------------------------------------------------
// OBJECT SHAPES (frontend-facing, as produced/consumed by workspaceStore.js)
// ---------------------------------------------------------------------------

/**
 * Workspace object (frontend shape — store / workspaceStore.js).
 * @typedef {Object} Workspace
 * @property {string}   id          — workspace id (backend `id`; local fallback `ws-<ts>-<rand>`)
 * @property {string}   name        — display label (backend `label` or purpose label)
 * @property {string}   path        — display path, e.g. `~/workspaces/<id>`
 * @property {string}   root        — absolute workspace root path (backend `root`); used as
 *                                    `workspace_path` query param for container endpoints
 * @property {string}   risk        — 'Low' | 'Medium' | 'High' | 'Critical'
 * @property {string}   purposeId   — purpose definition id (e.g. 'code-development')
 * @property {string}   createdAt   — ISO timestamp
 * @property {Array<Resource>}    resources     — granted resources (git/filesystem/network/container)
 * @property {Array<Permission>}  permissions   — name/ceiling/effective triples
 * @property {Array<Tool>}        tools         — enabled tool definitions
 * @property {Array<Credential>}  credentials   — stored credentials (local overlay)
 * @property {Array<Container>}   containers    — docker containers (backend GET containers)
 * @property {Array<Worker>}      workers       — worker definitions + runtime status (backend /workers)
 * @property {Array<Session>}     sessions      — sessions for this workspace (backend /session/list)
 * @property {SessionDefaults}    sessionDefaults — per-workspace session defaults (local overlay)
 */

/**
 * Resource object.
 * @typedef {Object} Resource
 * @property {string}  name        — resource key as the backend serves it (the served row set is larger than these four; owner: GET /api/permission-vocab, see ConfigPanel.jsx permissionEntryRows)
 * @property {string}  icon        — emoji icon
 * @property {string}  description — human description
 * @property {boolean} containerized — derived from purposeDefinitions requiresDocker
 * @property {string}  risk        — inherited purpose risk
 * @property {boolean} enabled     — whether the resource is currently granted
 */

/**
 * Permission object.
 * @typedef {Object} Permission
 * @property {string} name      — resource key as served by GET /api/permission-vocab (not a fixed four-value list; row set owner: ConfigPanel.jsx permissionEntryRows)
 * @property {string|boolean} ceiling   — the workspace's OWN workspace_ceiling value for this resource; there is no frontend ceiling table any more (PERMISSION_CEILINGS is deleted from workspaceStore.js), so an absent ceiling stays undefined
 * @property {string|Object} effective — for a session grant, a per-ENTRY policy map ({entryName: 'deny'|'ask'|'allow'}); for a workspace row, the raw effective permission value the backend serves
 */

/**
 * Tool object.
 * @typedef {Object} Tool
 * @property {string} name       — tool class name (e.g. 'FileEditor')
 * @property {string} resource   — owning resource key (TOOL_RESOURCE mapping)
 * @property {string} permission — required permission level
 * @property {boolean} enabled   — granted?
 * @property {boolean} defaultOn — on by default?
 */

/**
 * Worker object (frontend shape — store mapWorker()).
 * @typedef {Object} Worker
 * @property {string}  name              — unique worker name
 * @property {string}  description       — human description
 * @property {string}  systemPrompt      — system prompt (backend `system_prompt`)
 * @property {string[]} tools            — allowed tool class names
 * @property {number|null} tokenLimit    — warning/critical threshold tokens
 * @property {number|null} temperature
 * @property {number|null} maxTurns
 * @property {number|null} timeoutSeconds
 * @property {string|null} runtimeStatus  — backend `runtime_status`
 * @property {string|null} currentTask    — backend `current_task`
 * @property {string|null} lastHeartbeat  — backend `last_heartbeat`
 * @property {string|null} error
 * @property {string|null} sessionId      — backend `session_id`
 * @property {number|null} currentContextTokens
 * @property {number|null} maxContextTokens
 * @property {boolean} hasPersistedContext
 */

/**
 * Container object (frontend shape).
 * @typedef {Object} Container
 * @property {string} name   — container name
 * @property {string} status — 'running' | 'stopped' | 'created' | 'exited' | ...
 * @property {string} [id]   — docker container id (when backend provides it)
 * @property {string} [image]
 */

/**
 * Session object (frontend shape — backend SessionListItem).
 * @typedef {Object} Session
 * @property {string} session_id   — session id
 * @property {string} name         — display name
 * @property {string} mode         — 'agent' | 'engineer' | 'custom' | ...
 * @property {string} workspace_id — owning workspace
 * @property {string} created_at   — ISO timestamp
 * @property {string} updated_at   — ISO timestamp
 * @property {string} [preview]    — last message preview
 */

/**
 * SessionDefaults object (local overlay until backend support).
 * @typedef {Object} SessionDefaults
 * @property {string} systemPrompt
 * @property {number} tokenLimit
 * @property {number} temperature
 * @property {number} maxTurns
 * @property {number} toolOutputTokenLimit
 * @property {string[]} allowedProviders
 * @property {string} defaultPreset
 */

export default API_ENDPOINTS
