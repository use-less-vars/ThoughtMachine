import React, { useCallback, useEffect, useState } from 'react'
import useWorkspaceStore from '../store/workspaceStore'
import { effectivePermissionLabel, isDeniedValue, isEntryMap, entryMapSummary } from '../data/permissionVocab'
import './SessionSidebar.css'

const WORKER_STATUS_COLORS = {
  ready: '#a6e3a1',
  busy: '#f9e2af',
  pausing: '#f9e2af',
  paused: '#f9e2af',
  error: '#f38ba8',
  stopped: '#6c7086',
}

// Display LABEL for a worker status token. Keyed on the RAW token the API
// returns (the colour map above stays keyed on the same raw tokens) so the
// visible text matches the panel's vocabulary.
//
// `detached` is the token a PARKED-BY-DETACH worker actually carries:
// WorkerThread.stop() is an alias for detach(), which sets status
// 'detaching' -> 'detached' (tools/workspace/worker_thread.py), and
// GET /workers/active emits `getattr(thread, "status", "unknown")` verbatim.
// No entry is added for `stopped`: it is NOT the detach token (nothing in the
// current WorkerThread assigns it to `thread.status`), so relabelling it
// "Detached" would be a lie.
const WORKER_STATUS_LABELS = {
  detached: 'Detached',
}

const workerStatusLabel = (status) => WORKER_STATUS_LABELS[status] || status

// container is the one boolean session resource; render its raw boolean as a
// display label. Component-local on purpose — the store keeps booleans.
// This renders the two INPUT columns (the ceiling cap and the session grant),
// which echo the token the operator chose or was capped to — so a 'banned' cap
// keeps its own word. The EFFECTIVE column is an outcome, not a token, and goes
// through permissionVocab.effectivePermissionLabel (one word per state).
// A grain's stored value is EITHER a level scalar OR the two-axis object
// { level, policy: 'deny' } (see data/permissionVocab.js). A denied grain is a
// HARD BLOCK whatever level it carries, so the cell must say 'Denied': printing
// the level would present a block as if it applied, and String(value) on the
// object would leak the literal '[object Object]'. NOTE: grainLevel() is
// deliberately NOT used here — it answers the LEVEL of any pair, and this
// cell must say 'Denied' for a policy='deny' grain whatever level it carries.
// So the deny word is decided first and only `.level` is unwrapped.
const renderPermissionValue = (value) => {
  if (isDeniedValue(value)) return 'Denied'
  // Entry map (one policy per entry, e.g. filesystem: {read: allow, write: deny}):
  // render the shared vocab's summary rather than recursing into the object,
  // whose `.level` such a grant does not carry.
  const summary = entryMapSummary(value)
  if (summary) return summary
  if (value && typeof value === 'object') return renderPermissionValue(value.level ?? '—')
  return typeof value === 'boolean' ? (value ? 'Enabled' : 'Disabled') : (value ?? '—')
}

// ── "Cap only" marker against a BINARY workspace ceiling ────────────────
// The workspace ceiling is no longer an ordered level scale: it is BINARY.
// A ceiling is UNLIMITED (the JSON boolean true, or any stored token that is
// not one of the honest deny spellings) or DENIED (the boolean false, or the
// spellings 'banned' / 'deny' / 'none' / 'false' / ''). There is therefore no
// rank table to mirror any more and none is kept: the old CEILING_RANK /
// HOST_BASH_CEILING_RANK scales cannot order a boolean ceiling, and a table
// kept "just in case" would invent an ordering the backend no longer applies.
const CEILING_DENY_TOKENS = new Set(['banned', 'deny', 'none', 'false', ''])

// 'unlimited' | 'deny' | 'legacy' for a ceiling value; null when the value is
// not a ceiling shape at all (absent / object / number) — an undecidable
// ceiling never paints the marker.
//   boolean true  -> 'unlimited'   (the ceiling caps nothing)
//   boolean false -> 'deny'
//   'true'        -> 'unlimited'
//   deny spelling -> 'deny'
//   any other string -> 'legacy': a stored legacy LEVEL token from an older
//     payload. It is neither a boolean nor a deny spelling, so it is not a
//     binary ceiling; the marker falls back to the grant-presence rule below
//     rather than pretending the token orders a scale that no longer exists.
const ceilingVerdict = (ceiling) => {
  if (typeof ceiling === 'boolean') return ceiling ? 'unlimited' : 'deny'
  if (typeof ceiling === 'string') {
    const label = ceiling.trim().toLowerCase()
    if (label === 'true') return 'unlimited'
    if (CEILING_DENY_TOKENS.has(label)) return 'deny'
    return 'legacy'
  }
  return null
}

// True when a session grant asks for something an entry-level ceiling denies:
// an entry map with at least one non-deny policy.
const entryMapAsksForSomething = (grant) =>
  isEntryMap(grant) && Object.values(grant).some((policy) => policy !== 'deny')

// "Cap only" marker condition. A ceiling never grants anything on its own, so
// the marker says exactly that: the ceiling contributes no capability and the
// session grant is what has to be set.
//   - an UNLIMITED ceiling (boolean true / 'true') renders NO marker;
//   - a DENIED ceiling renders it when the session grant still asks for
//     something — an entry map holding an 'allow' or 'ask' entry, or a legacy
//     grant token the ceiling does not spell as a deny;
//   - a LEGACY (non-boolean, non-deny) token renders it whenever a grant is
//     present, byte-identical to what the old rank comparison produced for the
//     payloads it was written for.
// Absent ceiling, absent grant, an undecidable ceiling and a hard-blocked
// (denied) grain never render it: the cap-only hint ("cap only — will not
// grant; set the session grant to enable") would be a lie there.
const isCapOnly = (name, ceiling, grant) => {
  if (ceiling === undefined || ceiling === null) return false
  if (grant === undefined || grant === null) return false
  // A denied grain is HARD-BLOCKED whatever the ceiling says.
  if (isDeniedValue(grant)) return false
  const verdict = ceilingVerdict(ceiling)
  if (verdict === null || verdict === 'unlimited') return false
  if (verdict === 'legacy') return true
  // verdict === 'deny'. An ENTRY-MAP grant is compared ENTRY-WISE: the ceiling
  // denies the resource outright, so an entry the session grants as 'allow' or
  // 'ask' is an entry the ceiling does not back — that is the cap-only fact.
  // A legacy scalar grant keeps the old answer (no marker): a denying ceiling
  // has nothing to grant at any level, so there is no permissive cap to warn
  // about.
  if (isEntryMap(grant)) return entryMapAsksForSomething(grant)
  return false
}

/**
 * Slide-out session details panel (toggled from the SessionTab header).
 * Three read-only/action sections:
 *  1. Permissions  — workspace ceiling + session grant + effective (read-only)
 *  2. Active Tools — session tools checkboxes, applied via apply_config
 *  3. Workers      — runtime status per worker + Detach action
 *
 * The workspace CONTAINER list is deliberately NOT a section here: it is
 * workspace-scoped (ContainerListPanel takes workspaceId only, the manager is
 * built with session_id=None, the rows carry no session_id), so the sidebar's
 * bespoke third copy listed the same workspace rows with no session scope. It
 * lives on the session's Workspace tab ("Workspace containers") and on
 * /workspace/:id. Removing it also dropped this component's /containers poll.
 */
export default function SessionSidebar({ workspaceId, config, tools, sendCommand, onClose }) {
  const currentWorkspace = useWorkspaceStore((s) => s.currentWorkspace)
  const wsLoading = useWorkspaceStore((s) => s.isLoading)

  const [toolsOverride, setToolsOverride] = useState(null)
  const [stopError, setStopError] = useState(null)
  const [activeWorkers, setActiveWorkers] = useState([])
  const [workersError, setWorkersError] = useState(null)

  // Refresh the workspace config (permissions) while open. This component no
  // longer renders the container list, so it no longer polls /containers: the
  // workspace-scoped list owns its own poller in ContainerListPanel.
  useEffect(() => {
    if (!workspaceId) return
    useWorkspaceStore.getState().fetchWorkspaceConfig(workspaceId)
  }, [workspaceId])

  // Fetch the LIVE active workers (running instances) for this workspace.
  const fetchActiveWorkers = useCallback(async () => {
    if (!workspaceId) return
    try {
      setWorkersError(null)
      const res = await fetch(
        `/api/workspace/${encodeURIComponent(workspaceId)}/workers/active`
      )
      if (!res.ok) throw new Error(`HTTP ${res.status}`)
      const data = await res.json()
      const list = Array.isArray(data) ? data : []
      setActiveWorkers(
        list.map((e) => ({
          name: e.worker_name ?? e.name,
          instance_id: e.instance_id ?? null,
          status: e.status ?? 'unknown',
        }))
      )
    } catch (err) {
      setWorkersError(err.message || String(err))
      setActiveWorkers([])
    }
  }, [workspaceId])

  // Poll the active workers while the panel is open.
  useEffect(() => {
    fetchActiveWorkers()
    const interval = setInterval(fetchActiveWorkers, 3000)
    return () => clearInterval(interval)
  }, [fetchActiveWorkers])

  // Keep the optimistic tools override in sync once the backend confirms.
  useEffect(() => {
    setToolsOverride(null)
  }, [tools])

  const wsMatch = currentWorkspace?.id === workspaceId
  const permissions = wsMatch ? (currentWorkspace.permissions || []) : []
  // Whether the store resolved these permissions for an ACTIVE session. When
  // false, the panel must not present the backend's default response as
  // authoritative (see fetchWorkspaceConfig in store/workspaceStore.js).
  const permissionsSessionScoped = wsMatch && !!currentWorkspace.permissionsSessionScoped
  // Session permission values that exceed their workspace ceiling, as reported
  // by the backend (carried on the workspace by the store). [] when none.
  const permissionContradictions = wsMatch ? (currentWorkspace.permissionContradictions || []) : []
  // The session's OWN uncapped grant map, threaded through from the GET
  // /api/session/{id}/permissions envelope key `raw`. Never recomputed
  // client-side from the effective values (those are already ceiling-capped).
  const sessionGrants = wsMatch ? (currentWorkspace.sessionPermissionGrants || {}) : {}
  const workers = wsMatch ? activeWorkers : []

  const effectiveTools = toolsOverride ?? (Array.isArray(tools) ? tools : [])

  const toggleTool = (name) => {
    if (!config) return
    const next = effectiveTools.includes(name)
      ? effectiveTools.filter((t) => t !== name)
      : [...effectiveTools, name]
    setToolsOverride(next)
    sendCommand('apply_config', { config: { ...config, tools: next } })
  }

  const handleStopWorker = async (name, instanceId) => {
    if (!workspaceId) return
    try {
      setStopError(null)
      const instanceQuery = instanceId != null ? `?instance_id=${instanceId}` : ''
      const res = await fetch(
        `/api/workspace/${encodeURIComponent(workspaceId)}/workers/${encodeURIComponent(name)}/stop${instanceQuery}`,
        { method: 'POST' }
      )
      if (!res.ok) {
        const body = await res.json().catch(() => ({}))
        throw new Error(body?.detail?.error || `HTTP ${res.status}`)
      }
    } catch (err) {
      setStopError(err.message || String(err))
    }
  }

  return (
    <div className="session-sidebar" role="complementary" aria-label="Session details">
      <div className="session-sidebar-header">
        <span className="session-sidebar-title">Session Details</span>
        <button className="session-sidebar-close" onClick={onClose} title="Close panel">✕</button>
      </div>

      <div className="session-sidebar-body">
        {/* ── 1. Permissions (read-only ceiling + effective) ─────────────── */}
        <section className="session-sidebar-section">
          <h4>Permissions</h4>
          {wsMatch && !wsLoading && !permissionsSessionScoped && (
            <p className="session-sidebar-hint">No active session — showing defaults</p>
          )}
          {wsMatch && !wsLoading && permissionContradictions.length > 0 && (
            <ul className="session-sidebar-hint" data-testid="permission-contradictions">
              {permissionContradictions.map((c) => (
                <li key={c.resource}>
                  {typeof c.reason === 'string' && c.reason
                    ? c.reason
                    : `session ${renderPermissionValue(c.session_value)} exceeds ceiling ${renderPermissionValue(c.workspace_value)}`}
                </li>
              ))}
            </ul>
          )}
          {wsLoading && wsMatch ? (
            <p className="session-sidebar-empty">Loading permissions...</p>
          ) : permissions.length === 0 ? (
            <p className="session-sidebar-empty">No permission data for this workspace.</p>
          ) : (
            <table className="session-sidebar-table">
              <thead>
                <tr>
                  <th>Permission</th>
                  <th>Ceiling (workspace max — cap, cannot grant)</th>
                  <th>Session grant (your choice within the cap)</th>
                  <th>Effective (what the agent actually has)</th>
                </tr>
              </thead>
              <tbody>
                {permissions.map((p) => {
                  const grant = sessionGrants[p.name]
                  return (
                    <tr key={p.name}>
                      <td>{p.name}</td>
                      <td>
                        {renderPermissionValue(p.ceiling)}
                        {isCapOnly(p.name, p.ceiling, grant) && (
                          <span
                            className="session-sidebar-cap-only"
                            data-testid={`cap-only-${p.name}`}
                          >{' '}cap only — will not grant; set the session grant to enable.</span>
                        )}
                      </td>
                      <td>
                        {renderPermissionValue(grant)}
                        {isDeniedValue(grant) && (
                          <span
                            className="session-sidebar-denied"
                            data-testid={`denied-${p.name}`}
                          >{' '}denied — hard block; its level cannot apply.</span>
                        )}
                      </td>
                      <td>
                        {isDeniedValue(p.effective)
                          ? 'Disabled'
                          : effectivePermissionLabel(p.effective)}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          )}
        </section>

        {/* ── 2. Active tools (session) ───────────────────────────────────── */}
        <section className="session-sidebar-section">
          <h4>Active Tools</h4>
          {!config ? (
            <p className="session-sidebar-empty">Session config not loaded yet.</p>
          ) : effectiveTools.length === 0 ? (
            <p className="session-sidebar-empty">No tools enabled for this session.</p>
          ) : (
            <ul className="session-sidebar-tools">
              {effectiveTools.map((t) => (
                <li key={t}>
                  <label className="session-sidebar-tool-row">
                    <input
                      type="checkbox"
                      checked={effectiveTools.includes(t)}
                      onChange={() => toggleTool(t)}
                    />
                    <span>{t}</span>
                  </label>
                </li>
              ))}
            </ul>
          )}
        </section>

        {/* ── 3. Workers ──────────────────────────────────────────────────── */}
        <section className="session-sidebar-section">
          <h4>Workers</h4>
          {wsLoading && wsMatch ? (
            <p className="session-sidebar-empty">Loading workers...</p>
          ) : workers.length === 0 ? (
            <p className="session-sidebar-empty">No active workers in this workspace.</p>
          ) : (
            <ul className="session-sidebar-workers">
              {workers.map((w) => {
                const status = w.status || 'unknown'
                const color = WORKER_STATUS_COLORS[status] || '#6c7086'
                return (
                  <li key={w.name} className="session-sidebar-worker">
                    <span className="session-sidebar-dot" style={{ background: color }} />
                    <div className="session-sidebar-worker-info">
                      <span className="session-sidebar-worker-name">{w.name}</span>
                      <span className="session-sidebar-worker-status">{workerStatusLabel(status)}</span>
                    </div>
                    <button className="session-sidebar-stop-btn" onClick={() => handleStopWorker(w.name, w.instance_id)}>
                      Detach
                    </button>
                  </li>
                )
              })}
            </ul>
          )}
          {stopError && <p className="session-sidebar-error">{stopError}</p>}
          {workersError && <p className="session-sidebar-error">{workersError}</p>}
        </section>
      </div>
    </div>
  )
}
