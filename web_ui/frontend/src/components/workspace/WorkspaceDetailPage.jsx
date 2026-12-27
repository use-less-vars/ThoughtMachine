// --- WorkspaceDetailPage.jsx ---
// Layer 2 core: the workspace detail page. Shows the overview (root path,
// security posture, host-execution state, live counts), a host-execution
// toggle that persists through PUT /api/workspace/{id}/permissions, and
// tabbed sections: Permissions & Resources, Containers, Records, Workers,
// Tools, Credentials, Providers (Session Defaults remains a placeholder this pass).
// Reads GET /api/workspace/{id}/summary via useWorkspaceSummary.

import React, { useEffect, useState } from 'react'
import useWorkspaceSummary from './useWorkspaceSummary'
import {
  addCredentialReference,
  addProviderReference,
  fetchCredentialReferences,
  fetchMcpServers,
  fetchProviderReferences,
  fetchTools,
  fetchVendors,
  removeCredentialReference,
  removeProviderReference,
  updateWorkspaceLabel,
  updateWorkspacePermissions,
} from './workspaceApi'
import VaultHealthBanner from '../VaultHealthBanner'
import NewSessionModal from './modals/NewSessionModal'
import ContainerLogsViewer from './ContainerLogsViewer'
import ContainerListPanel from './ContainerListPanel'
import RecordContainerPanel from '../RecordContainerPanel'
import WorkerBlueprintPanel from '../WorkerBlueprintPanel'
import DockerfileEditor from '../DockerfileEditor'
import DomainAllowlistEditor from '../DomainAllowlistEditor'
import { usePermissionVocab } from '../../store/useStore'
import useWorkspaceStore from '../../store/workspaceStore'
import { fetchGlobalSummary } from '../../globalApi'
import { isVocabAvailable, isDisplayOnly } from '../../data/permissionVocab'
import './WorkspaceDetailPage.css'

const TABS = [
  'Overview',
  'Permissions & Resources',
  'Containers',
  'Records',
  'Workers',
  'Session Defaults',
  'Tools',
  'MCP Servers',
  'Credentials',
  'Providers',
  'Vendors',
]

const HOST_ENABLE_WARNING =
  'This allows resources to run on the host. Only enable for trusted, supervised workspaces.'

// Inline styles for visuals the stylesheet does not define (CSS files are out
// of scope this pass): the success message and the per-tool chips.
const SUCCESS_STYLE = { color: '#a6e3a1', fontSize: '0.78rem' }
const TOOL_CHIP_STYLE = {
  display: 'inline-block',
  background: '#313244',
  border: '1px solid #45475a',
  borderRadius: '10px',
  padding: '0.05rem 0.5rem',
  marginRight: '0.3rem',
  fontSize: '0.72rem',
  color: '#a6adc8',
}

function placeholderMessage(tab) {
  if (tab === 'Session Defaults') return 'Session defaults will be configurable here soon.'
  return 'implemented in next pass'
}

function TabPlaceholder({ tab }) {
  return (
    <div className="wdp-placeholder">
      <div className="wdp-placeholder-title">{tab}</div>
      <div className="wdp-placeholder-text">{placeholderMessage(tab)}</div>
    </div>
  )
}

// ---- Permissions & Resources tab --------------------------------------------

// The workspace ceiling is BINARY. PUT /api/workspace/{id}/permissions
// validates every ceiling key as a real JSON boolean: true (the resource is
// enabled for this workspace) or false (capped off). A LEVEL token — 'read',
// 'ask', 'write', 'connect', ... — is REFUSED with 422; the only strings the
// validator still tolerates are the honest deny spellings
// ('banned'|'deny'|'none'|'false' -> False) and the resource's own top token
// (-> True). So the editor is ONE SWITCH per ceiling key, and the switch writes
// a real boolean — never a level dropdown.
//
// WHICH resources are ceiling keys is not decided here. The SERVED permission
// vocabulary (GET /api/permission-vocab, mirrored in the store slice
// `permissionVocab`) names every resource the backend knows: each non
// display_only row is a ceiling key and renders as a switch, each display_only
// row (tty, jtag — the backend declares no grain for them) is NOT a ceiling key
// and renders as a read-only card. The served order IS the display order: this
// file never re-sorts and never adds a resource the backend did not name.
//
// An UNAVAILABLE vocabulary ({} — the endpoint's documented failure return) is
// UNKNOWN, not "no permissions": the tab states the reason and renders NO
// ceiling rows at all rather than inventing controls. Fail-closed.
//
// summary.resource_catalog only supplies card metadata (label, description,
// tools, execution context); a ceiling key with no catalog row falls back to
// CEILING_METADATA_FALLBACK and then to the raw resource name.

// Display metadata for ceiling keys that may have no summary.resource_catalog
// row (the catalog usually covers git/filesystem/container/host_bash; these
// fallbacks keep every card readable even when a row is missing).
const CEILING_METADATA_FALLBACK = {
  network: {
    display_name: 'Network',
    description: 'Outbound network access from the execution context.',
  },
  mcp: {
    display_name: 'MCP',
    description: 'MCP server connections and tool access.',
  },
  container: {
    display_name: 'Container',
    description: 'Container-sandboxed code execution (Docker runtime).',
  },
  host_bash: {
    display_name: 'Host bash',
    description: 'Direct shell command execution on the host machine.',
  },
}

// Does the PERSISTED ceiling value read ENABLED on the switch?
//   - the boolean true (what this editor stores) is ON, the boolean false OFF;
//   - an honest deny spelling ('banned'|'deny'|'none'|'false') and an absent
//     value are OFF;
//   - any other stored token is a legacy LEVEL bound ('read', 'ask', 'write',
//     ...) the validator still accepts as "some authority is granted" — it
//     reads ON so a granted ceiling is never shown as off.
const CEILING_DENY_SPELLINGS = ['banned', 'deny', 'none', 'false', '']

function ceilingEnabled(value) {
  if (value === true) return true
  if (value === false || value === null || value === undefined) return false
  return !CEILING_DENY_SPELLINGS.includes(String(value).trim().toLowerCase())
}

// Build the OUTGOING permissions dict from the SERVED vocabulary.
//
// The PUT validator accepts, per ceiling key, a real JSON boolean (or an honest
// deny spelling) — it REFUSES a legacy level token ('read', 'ask', a bound) and
// any resource name it does not know. GET /permissions echoes the SAVED config
// un-normalised, so an untouched saved 'read'/'ask' MUST NOT be echoed back
// verbatim: it would 422 the whole Apply.
//
// So: every served resource that is NOT display_only travels as the boolean the
// existing ceilingEnabled() reader already produces from the current local
// value, and a local key the served vocab does not name is DROPPED (that is how
// the alias 'docker' collapses onto the served 'container' key — only the served
// name travels).
//
// Returns null when the vocab is UNAVAILABLE: there is no served resource set to
// build from, and the caller must NOT invent an empty payload.
function buildPermissionsPayload(vocab, localPermissions) {
  if (!isVocabAvailable(vocab)) return null
  const source = localPermissions || {}
  const payload = {}
  Object.keys(vocab).forEach((name) => {
    if (isDisplayOnly(vocab, name)) return
    payload[name] = ceilingEnabled(source[name])
  })
  return payload
}

function PermissionsResourcesTab({
  summary,
  localPermissions,
  onPermissionChange,
  onApply,
  saving,
  applyError,
  applySuccess,
  dirty,
}) {
  const workspaceId = summary.workspace_id
  const catalog = Array.isArray(summary.resource_catalog) ? summary.resource_catalog : []
  const catalogByName = new Map(catalog.map((entry) => [entry.name, entry]))
  // The SERVED permission vocabulary. Anything that is not an object carrying
  // at least one resource row is UNAVAILABLE (never "no permissions").
  const vocab = usePermissionVocab()
  const vocabAvailable = isVocabAvailable(vocab)

  function cardMeta(name) {
    const entry = catalogByName.get(name)
    const fallback = CEILING_METADATA_FALLBACK[name]
    return {
      name,
      label: (entry && entry.display_name) || (fallback && fallback.display_name) || name,
      context: entry ? entry.execution_mode || 'unknown context' : null,
      description:
        (entry && entry.description) ||
        (fallback && fallback.description) ||
        'No description provided.',
      tools: entry ? entry.tools : null,
    }
  }

  function renderResourceCard({ name, label, context, description, tools, enabled, readOnly }) {
    return (
      <div
        className="wdp-resource-card"
        key={name}
        data-testid={readOnly ? 'perm-ceiling-readonly-' + name : undefined}
      >
        <div className="wdp-resource-header">
          <span className="wdp-resource-name">{label}</span>
          {context !== null && (
            <span className="wdp-badge wdp-context-badge">{context}</span>
          )}
          {!readOnly && (
            <span
              className={
                enabled ? 'wdp-badge wdp-badge-enabled' : 'wdp-badge wdp-badge-disabled'
              }
            >
              {enabled ? 'Enabled' : 'Disabled'}
            </span>
          )}
        </div>
        <div className="wdp-resource-desc">{description}</div>
        <div className="wdp-resource-controls">
          {readOnly ? (
            // display_only: the backend declares no grain for this resource, so
            // there is NO ceiling key to switch — the card claims no status.
            <span className="wdp-tools-none">Not editable here.</span>
          ) : (
            <React.Fragment>
              <label className="wdp-perm-label">Permission</label>
              <button
                type="button"
                className={'wdp-toggle' + (enabled ? ' wdp-toggle-on' : '')}
                onClick={() => onPermissionChange(name, !enabled)}
                role="switch"
                aria-checked={enabled}
                aria-label={'Toggle ' + label}
                data-testid={'perm-ceiling-' + name}
              >
                <span className="wdp-toggle-knob" />
              </button>
              <span className="wdp-toggle-state">{enabled ? 'On' : 'Off'}</span>
            </React.Fragment>
          )}
        </div>
        <div className="wdp-tools-list">
          <span className="wdp-tools-label">Tools:</span>
          {Array.isArray(tools) && tools.length > 0 ? (
            tools.map((tool) => (
              <span className="wdp-tools-chip" style={TOOL_CHIP_STYLE} key={tool}>
                {tool}
              </span>
            ))
          ) : (
            <span className="wdp-tools-none">none</span>
          )}
        </div>
      </div>
    )
  }

  // The served vocab owns the resource SET and the display ORDER.
  const vocabResources = vocabAvailable ? Object.keys(vocab) : []

  // Every served non-display_only resource is a ceiling key: one switch card,
  // writing a real JSON boolean.
  const ceilingCards = vocabResources
    .filter((name) => !isDisplayOnly(vocab, name))
    .map((name) =>
      renderResourceCard({
        ...cardMeta(name),
        enabled: ceilingEnabled(localPermissions?.[name]),
        readOnly: false,
      })
    )

  // A display_only row (tty, jtag) has no grain and therefore no ceiling key:
  // a read-only card, after the switches.
  const displayOnlyCards = vocabResources
    .filter((name) => isDisplayOnly(vocab, name))
    .map((name) => renderResourceCard({ ...cardMeta(name), enabled: false, readOnly: true }))

  return (
    <div className="wdp-tab-content">
      <div className="wdp-card">
        <div className="wdp-card-label">Domain Allowlist</div>
        <DomainAllowlistEditor workspaceId={workspaceId} />
      </div>

      <div className="wdp-section-title">Resource permissions</div>
      {vocabAvailable ? (
        <React.Fragment>
          {ceilingCards}
          {displayOnlyCards}
        </React.Fragment>
      ) : (
        <div className="wdp-note" data-testid="perm-ceiling-unavailable">
          Permission vocabulary unavailable — resource permissions cannot be edited here.
        </div>
      )}

      <div className="wdp-perm-apply-row">
        {applyError && <div className="wdp-apply-error">{applyError}</div>}
        {applySuccess && (
          <div className="wdp-apply-success" style={SUCCESS_STYLE}>
            {applySuccess}
          </div>
        )}
        <button type="button" className="wdp-apply" disabled={!dirty || saving} onClick={onApply}>
          {saving ? 'Saving…' : 'Apply Permissions'}
        </button>
      </div>
    </div>
  )
}

// ---- Containers tab ----------------------------------------------------------

function ContainersTab({ summary }) {
  const dockerfile = summary.dockerfile || null
  const workspaceId = summary.workspace_id
  // C.3 step 2: the tab's single container list is the shared C.1
  // ContainerListPanel (ephemeral / persistent / resource groups plus lifecycle
  // controls), which reads the UI set from GET /containers. The retired
  // read-only summary.containers_in_use table projected the AGENT set -- the
  // wrong audience for this slot. ContainerListPanel carries no logs
  // affordance, so a MINIMAL logs element survives here over the same summary
  // container names: one Logs toggle per container that lazily mounts
  // ContainerLogsViewer.
  const logContainers = Array.isArray(summary.containers_in_use)
    ? summary.containers_in_use
    : []
  const [logsOpenKey, setLogsOpenKey] = useState(null)

  const keyFor = (container, index) => container.id || container.name || `container-${index}`

  return (
    <div className="wdp-tab-content">
      <div className="wdp-card">
        <div className="wdp-card-label">Dockerfile</div>
        <div className="wdp-dockerfile-path">
          {dockerfile && dockerfile.path ? dockerfile.path : 'No Dockerfile path recorded'}
        </div>
        <div className="wdp-dockerfile-note">
          {dockerfile && dockerfile.content
            ? 'Dockerfile content available'
            : 'No Dockerfile content recorded'}
        </div>
      </div>

      <div className="wdp-card">
        <div className="wdp-card-label">Dockerfile content</div>
        <DockerfileEditor workspaceId={workspaceId} />
      </div>

      <div className="wdp-card">
        <div className="wdp-card-label">Containers</div>
        <ContainerListPanel workspaceId={workspaceId} />
      </div>

      {logContainers.length > 0 && (
        <div className="wdp-card">
          <div className="wdp-card-label">Container logs</div>
          <div className="wdp-container-logs-list">
            {logContainers.map((container, index) => {
              const key = keyFor(container, index)
              const isLogsOpen = key === logsOpenKey
              return (
                <div className="wdp-container-logs-item" key={key}>
                  <span className="wdp-container-logs-name">
                    {container.name || 'unnamed'}
                  </span>
                  <button
                    type="button"
                    className="wdp-logs-toggle"
                    onClick={() =>
                      setLogsOpenKey((current) => (current === key ? null : key))
                    }
                  >
                    {isLogsOpen ? 'Hide logs' : 'Logs'}
                  </button>
                  {isLogsOpen && (
                    <ContainerLogsViewer
                      workspaceId={workspaceId}
                      containerName={container.name || ''}
                    />
                  )}
                </div>
              )
            })}
          </div>
        </div>
      )}
    </div>
  )
}

// ---- Workers tab -------------------------------------------------------------

function formatElapsed(elapsed) {
  if (elapsed == null || Number.isNaN(Number(elapsed))) return '—'
  const total = Math.max(0, Math.floor(Number(elapsed)))
  if (total < 60) return total + 's'
  return Math.floor(total / 60) + 'm ' + (total % 60) + 's'
}

function WorkersTab({ summary, workspaceId }) {
  const activeWorkers = Array.isArray(summary.active_workers) ? summary.active_workers : []

  return (
    <div className="wdp-tab-content">
      {/* Editable blueprints (feature C.2) supersede the former read-only
          "Worker Templates" card: both projected the workspace's workers.json,
          but the blueprint panel is the one that can edit it. */}
      <div className="wdp-card">
        <div className="wdp-card-label">Worker Blueprints</div>
        <WorkerBlueprintPanel workspaceId={workspaceId} />
      </div>

      <div className="wdp-card">
        <div className="wdp-card-label">Active Workers</div>
        {activeWorkers.length === 0 ? (
          <div className="wdp-empty">No active workers.</div>
        ) : (
          <div className="wdp-worker-list">
            {activeWorkers.map((worker) => (
              <div
                className="wdp-active-worker"
                key={worker.worker_name + '-' + worker.instance_id}
              >
                <span className="wdp-worker-name">{worker.worker_name || 'unknown'}</span>
                <span className="wdp-worker-instance">
                  #{worker.instance_id != null ? worker.instance_id : '—'}
                </span>
                <span className="wdp-badge wdp-context-badge">{worker.status || 'unknown'}</span>
                <span className="wdp-elapsed" title="Elapsed time">
                  {formatElapsed(worker.elapsed)}
                </span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}

// ---- Tools tab ---------------------------------------------------------------

function isPermissionCeilingTool(tool) {
  return (
    tool &&
    (tool.permission_level != null ||
      (typeof tool.disabled_reason === 'string' &&
        tool.disabled_reason.indexOf('allow_host_resources') !== -1))
  )
}

function ToolsTab() {
  const [tools, setTools] = useState(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(null)
  const [tick, setTick] = useState(0)

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    setError(null)
    fetchTools()
      .then((data) => {
        if (!cancelled) setTools(Array.isArray(data.tools) ? data.tools : [])
      })
      .catch((err) => {
        if (!cancelled) setError((err && err.message) || 'Failed to load tools')
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [tick])

  if (loading && tools === null) {
    return (
      <div className="wdp-loading">
        <div className="wdp-spinner" aria-label="Loading tools" />
      </div>
    )
  }

  if (error && tools === null) {
    return (
      <div className="wdp-error">
        <div className="wdp-error-text">{error}</div>
        <button
          type="button"
          className="wdp-retry"
          onClick={() => setTick((t) => t + 1)}
        >
          Retry
        </button>
      </div>
    )
  }

  if (tools === null) return null

  return (
    <div className="wdp-tab-content">
      <div className="wdp-note">
        Tool availability is controlled globally and is read-only from this workspace.
      </div>
      {tools.length === 0 ? (
        <div className="wdp-empty">No tools available.</div>
      ) : (
        <div className="wdp-tool-list">
          {tools.map((tool) => (
            <div className="wdp-tool-row" key={tool.name}>
              <span className="wdp-tool-name">{tool.name}</span>
              <span
                className={
                  tool.enabled ? 'wdp-badge wdp-badge-enabled' : 'wdp-badge wdp-badge-disabled'
                }
              >
                {tool.enabled ? 'Enabled' : 'Disabled'}
              </span>
              {tool.permission_level != null && (
                <span className="wdp-tool-perm">permission: {tool.permission_level}</span>
              )}
              {isPermissionCeilingTool(tool) && (
                <span className="wdp-tool-ceiling">Controlled by permission ceiling</span>
              )}
              {tool.disabled_reason && (
                <span className="wdp-tool-reason">{tool.disabled_reason}</span>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

// ---- Credentials tab --------------------------------------------------------

// The workspace's credential REFERENCES, read from
//   GET /api/workspace/{id}/credential-references
// Response: { workspace_id, references: [{name, status, resolved_from,
//             imported_at, reason?}], fail_closed_reason, resolved_at }
//
// A workspace records credential NAMES only and copies nothing: no value is
// stored, accepted or served by this surface, so a row renders the name, its
// served status ('resolved' / 'dangling'), where a resolved name was found
// ('workspace' / 'global') and -- for a dangling one -- the backend's reason
// VERBATIM. `imported_at` is deliberately NOT rendered: this tab reports
// resolution, not history.
//
// Honesty rules (mirroring SessionResourceList):
//   - While the fetch is in flight the tab shows the loading note and ZERO
//     rows; the empty copy is never a stand-in for "not loaded".
//   - A dangling row is LISTED, never filtered out and never reported as usable.
//   - fail_closed_reason is echoed VERBATIM; when it is set the list is unknown
//     (config.json unreadable), so the empty copy says the list could not be
//     resolved rather than claiming the workspace references nothing.
//   - A 2xx whose body carries no references array is a FAILED read, not an
//     empty list.
//
// Write controls: the add form (POST /api/workspace/{id}/credential-references
// with exactly {name}) and a per-row Remove button (DELETE
// .../credential-references/{name}). Both repaint the list ONLY from the
// mutation's own response; see the ReferenceAddForm note below.

// ---- Reference write controls ------------------------------------------------
//
// The ONLY write controls on the reference surfaces (credentials and providers
// share them). Honesty rules:
//   - the list is repainted ONLY from the mutation's own response `references`
//     array -- never optimistically, and never by inventing a row;
//   - a failed mutation leaves the list exactly as it was and echoes the
//     backend's message VERBATIM in an alert;
//   - a 2xx mutation whose body carries no references array is a FAILED
//     mutation, not an empty list;
//   - DELETE answers no `resolved_at`, so that note is dropped rather than left
//     stale;
//   - every control is disabled while a mutation is in flight (no double
//     submit), and a blank name is not submittable at all (no request is sent).

function ReferenceAddForm({
  label,
  placeholder,
  inputTestId,
  buttonTestId,
  value,
  onChange,
  onAdd,
  locked,
  busy,
}) {
  return (
    <div className="wdp-ref-add">
      <input
        type="text"
        className="wdp-ref-add-input"
        aria-label={label}
        placeholder={placeholder}
        data-testid={inputTestId}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        disabled={locked}
      />
      <button
        type="button"
        className="wdp-ref-add-button"
        data-testid={buttonTestId}
        onClick={() => onAdd(value)}
        disabled={locked || value.trim() === ''}
      >
        {busy ? 'Adding...' : 'Add'}
      </button>
    </div>
  )
}

function CredentialReferenceRow({ row, onRemove, busy, locked }) {
  const name = row && row.name !== null && row.name !== undefined ? String(row.name) : ''
  const status = row && row.status ? String(row.status) : 'unknown'
  const resolvedFrom =
    row && row.resolved_from !== null && row.resolved_from !== undefined
      ? String(row.resolved_from)
      : ''
  const reason = row && typeof row.reason === 'string' ? row.reason : ''
  const dangling = status !== 'resolved'

  return (
    <div className="wdp-tool-row" data-testid={`credential-reference-row-${name}`}>
      <span className="wdp-tool-name">{name || '\u2014'}</span>
      <span
        className={
          dangling ? 'wdp-badge wdp-badge-disabled' : 'wdp-badge wdp-badge-enabled'
        }
        data-testid={`credential-reference-status-${name}`}
      >
        {status}
      </span>
      {resolvedFrom ? (
        <span className="wdp-tool-perm" data-testid={`credential-reference-from-${name}`}>
          resolved from: {resolvedFrom}
        </span>
      ) : null}
      {dangling ? (
        <span className="wdp-tool-ceiling" data-testid={`credential-reference-dangling-${name}`}>
          Dangling: the referenced credential is missing and cannot be used.
        </span>
      ) : null}
      {reason ? (
        <span className="wdp-tool-reason" data-testid={`credential-reference-reason-${name}`}>
          {reason}
        </span>
      ) : null}
      {onRemove ? (
        <button
          type="button"
          className="wdp-ref-remove"
          data-testid={`credential-reference-remove-${name}`}
          onClick={() => onRemove(name)}
          disabled={locked}
        >
          {busy ? 'Removing...' : 'Remove'}
        </button>
      ) : null}
    </div>
  )
}

function CredentialsTab({ workspaceId }) {
  // phase: 'loading' | 'error' | 'ready'. The FIRST paint is 'loading', so the
  // tab can never flash the empty copy before the fetch settles.
  const [phase, setPhase] = useState('loading')
  const [rows, setRows] = useState([])
  const [failClosed, setFailClosed] = useState('')
  const [resolvedAt, setResolvedAt] = useState('')
  const [errorNote, setErrorNote] = useState('')
  const [newName, setNewName] = useState('')
  const [pending, setPending] = useState(null)
  const [mutErr, setMutErr] = useState('')

  useEffect(() => {
    // Stale-response guard: a settle that lands after unmount, or after the
    // workspace changed, must not reach state.
    let cancelled = false

    setPhase('loading')
    setRows([])
    setFailClosed('')
    setResolvedAt('')
    setErrorNote('')
    setNewName('')
    setPending(null)
    setMutErr('')

    fetchCredentialReferences(workspaceId)
      .then((data) => {
        if (cancelled) return
        const list = data && Array.isArray(data.references) ? data.references : null
        if (list === null) {
          // A 2xx with no references array is still a failed read: painting the
          // empty copy would claim the workspace references nothing.
          setErrorNote(
            'The credential reference read failed \u2014 the response carried no references array.'
          )
          setPhase('error')
          return
        }
        setRows(list)
        setFailClosed(
          typeof data.fail_closed_reason === 'string' ? data.fail_closed_reason : ''
        )
        setResolvedAt(
          data.resolved_at === null || data.resolved_at === undefined
            ? ''
            : String(data.resolved_at)
        )
        setPhase('ready')
      })
      .catch((err) => {
        if (cancelled) return
        setErrorNote(
          `The credential reference read failed \u2014 ${
            (err && err.message) || 'the request did not complete'
          }.`
        )
        setPhase('error')
      })

    return () => {
      cancelled = true
    }
  }, [workspaceId])

  // Repaint from a mutation's own response. A 2xx without a references array is
  // still a failed mutation: the old list stays on screen and the alert says so.
  function repaintFromMutation(data, what) {
    const list = data && Array.isArray(data.references) ? data.references : null
    if (list === null) {
      setMutErr(`${what} failed \u2014 the response carried no references array.`)
      return false
    }
    setRows(list)
    setFailClosed(
      typeof data.fail_closed_reason === 'string' ? data.fail_closed_reason : ''
    )
    setResolvedAt(
      data.resolved_at === null || data.resolved_at === undefined
        ? ''
        : String(data.resolved_at)
    )
    return true
  }

  function handleAdd(rawName) {
    const name = rawName.trim()
    if (!name || pending !== null) return
    setPending({ op: 'add', id: name })
    setMutErr('')
    addCredentialReference(workspaceId, name)
      .then((data) => {
        if (repaintFromMutation(data, `Adding credential reference '${name}'`)) {
          setNewName('')
        }
      })
      .catch((err) => {
        setMutErr(
          `Adding credential reference '${name}' failed \u2014 ${
            (err && err.message) || 'the request did not complete'
          }.`
        )
      })
      .then(() => setPending(null))
  }

  function handleRemove(rawName) {
    const name = rawName === null || rawName === undefined ? '' : String(rawName)
    if (!name || pending !== null) return
    setPending({ op: 'remove', id: name })
    setMutErr('')
    removeCredentialReference(workspaceId, name)
      .then((data) => repaintFromMutation(data, `Removing credential reference '${name}'`))
      .catch((err) => {
        setMutErr(
          `Removing credential reference '${name}' failed \u2014 ${
            (err && err.message) || 'the request did not complete'
          }.`
        )
      })
      .then(() => setPending(null))
  }

  return (
    <div className="wdp-tab-content" data-testid="credentials-tab">
      <div className="wdp-note">
        This workspace records credential references by NAME only. No credential value is
        stored or shown here, and a dangling reference is never usable.
      </div>

      {phase === 'loading' ? (
        <div className="wdp-loading" data-testid="credentials-loading">
          <div className="wdp-spinner" aria-label="Loading credential references" />
        </div>
      ) : null}

      {phase === 'error' ? (
        <div className="wdp-error" role="alert" data-testid="credentials-error">
          <div className="wdp-error-text">{errorNote}</div>
        </div>
      ) : null}

      {phase === 'ready' ? (
        <>
          {failClosed ? (
            <div className="wdp-error-text" data-testid="credentials-fail-closed">
              Credential reference list fail-closed cause: {failClosed}
            </div>
          ) : null}

          {mutErr ? (
            <div
              className="wdp-error"
              role="alert"
              data-testid="credentials-mutation-error"
            >
              <div className="wdp-error-text">{mutErr}</div>
            </div>
          ) : null}

          <ReferenceAddForm
            label="Credential reference name"
            placeholder="credential name"
            inputTestId="credentials-add-input"
            buttonTestId="credentials-add-button"
            value={newName}
            onChange={setNewName}
            onAdd={handleAdd}
            locked={pending !== null}
            busy={pending !== null && pending.op === 'add'}
          />

          {rows.length === 0 ? (
            <div className="wdp-empty" data-testid="credentials-empty">
              {failClosed
                ? 'The credential reference list could not be resolved, so no references are listed.'
                : 'This workspace references no credentials.'}
            </div>
          ) : (
            <div className="wdp-tool-list">
              {rows.map((row, index) => (
                <CredentialReferenceRow
                  key={
                    row && row.name !== null && row.name !== undefined
                      ? String(row.name)
                      : index
                  }
                  row={row}
                  onRemove={handleRemove}
                  busy={
                    pending !== null && pending.op === 'remove' && pending.id === String(row && row.name)
                  }
                  locked={pending !== null}
                />
              ))}
            </div>
          )}

          {resolvedAt ? (
            <div className="wdp-note" data-testid="credentials-resolved-at">
              resolved {resolvedAt}
            </div>
          ) : null}
        </>
      ) : null}
    </div>
  )
}

// ---- Providers tab ----------------------------------------------------------

// The workspace's provider REFERENCES, read from
//   GET /api/workspace/{id}/provider-references
// Response: { workspace_id, references: [{provider_id, status, label,
//             imported_at, reason?}], fail_closed_reason, resolved_at }
//
// A workspace records provider IDs only -- the reused capabilities.json
// `allowed_providers` list -- and copies nothing: no API key, no profile copy.
// A row renders the provider id, its served status ('resolved' / 'dangling'),
// the provider profile's public `label` when the id resolves, and -- for a
// dangling one -- the backend's reason VERBATIM. `imported_at` is null on
// every row of this surface (the reused list holds ids only) and is never
// rendered.
//
// Honesty rules (the CredentialsTab's, unchanged):
//   - first paint is 'loading' with zero rows; the empty copy is never a
//     stand-in for "not loaded";
//   - a dangling row is LISTED, never filtered out and never reported as usable;
//   - fail_closed_reason is echoed VERBATIM; when it is set the list is unknown
//     (capabilities.json unreadable), so the empty copy says the list could not
//     be resolved rather than claiming the workspace references nothing;
//   - a 2xx whose body carries no references array is a FAILED read, not an
//     empty list.
//
// Write controls: the add form (POST /api/workspace/{id}/provider-references
// with exactly {provider_id}) and a per-row Remove button (DELETE
// .../provider-references/{provider_id}). Both repaint the list ONLY from the
// mutation's own response (a POST answers the full report), never optimistically.

function ProviderReferenceRow({ row, onRemove, busy, locked }) {
  const providerId =
    row && row.provider_id !== null && row.provider_id !== undefined
      ? String(row.provider_id)
      : ''
  const status = row && row.status ? String(row.status) : 'unknown'
  const label = row && typeof row.label === 'string' ? row.label : ''
  const reason = row && typeof row.reason === 'string' ? row.reason : ''
  const dangling = status !== 'resolved'

  return (
    <div className="wdp-tool-row" data-testid={`provider-reference-row-${providerId}`}>
      <span className="wdp-tool-name">{providerId || '\u2014'}</span>
      <span
        className={
          dangling ? 'wdp-badge wdp-badge-disabled' : 'wdp-badge wdp-badge-enabled'
        }
        data-testid={`provider-reference-status-${providerId}`}
      >
        {status}
      </span>
      {label ? (
        <span className="wdp-tool-perm" data-testid={`provider-reference-label-${providerId}`}>
          label: {label}
        </span>
      ) : null}
      {dangling ? (
        <span className="wdp-tool-ceiling" data-testid={`provider-reference-dangling-${providerId}`}>
          Dangling: the referenced provider profile is missing and cannot be used.
        </span>
      ) : null}
      {reason ? (
        <span className="wdp-tool-reason" data-testid={`provider-reference-reason-${providerId}`}>
          {reason}
        </span>
      ) : null}
      {onRemove ? (
        <button
          type="button"
          className="wdp-ref-remove"
          data-testid={`provider-reference-remove-${providerId}`}
          onClick={() => onRemove(providerId)}
          disabled={locked}
        >
          {busy ? 'Removing...' : 'Remove'}
        </button>
      ) : null}
    </div>
  )
}

// ---- MCP Servers tab --------------------------------------------------------

// The workspace's MCP server CONFIGURATIONS, read from
//   GET /api/workspace/{id}/mcp_servers
// The route serves the workspace's mcp_servers.json VERBATIM as a bare JSON
// array (no field whitelist, no redaction), so a row MAY carry env, args,
// headers or a secret-shaped key (api_key, token, ...). This tab is therefore
// fail-closed and VALUE-FREE by default: a row is rendered by NAME and COUNT,
// never by value.
//
// Honesty rules (mirroring CredentialsTab):
//   - While the fetch is in flight the tab shows the loading note and ZERO rows.
//   - A 2xx whose body is not an array is a FAILED read, not an empty list.
//   - No row, and no value from a row, is ever JSON.stringify'd or rendered as
//     an object; a collection only ever contributes its ENTRY COUNT.
//
// Read-only: no create / edit / delete control lives here.

const MCP_SAFE_URL_RE = /^https?:\/\/[A-Za-z0-9._~:/%\-]+$/

// The ONLY keys whose value this tab may show verbatim -- and only as a scalar.
const MCP_VALUE_KEYS = ['name', 'transport', 'type', 'description', 'enabled', 'disabled']

// Row identity: the served name when it is a non-empty string, else its 1-based
// position. Nothing else in the row can supply the label.
function mcpServerRowLabel(row, index) {
  const name = row && typeof row === 'object' ? row.name : null
  return typeof name === 'string' && name ? name : '#' + (index + 1)
}

// Project one row into the ONLY strings this tab may render. Pure, so the
// rendering rule is unit-testable without the DOM:
//   allow-listed key, safe scalar   -> `<key>: <value>`
//   url matching MCP_SAFE_URL_RE    -> `url: <value>`; anything else -> `url: hidden`
//   env / headers                   -> `<key>: <N> entries` (own keys, never names)
//   args                            -> `args: <N> entries` (length, never values)
//   any other array or plain object -> `<key>: <N> entries`
//   any other scalar (api_key, ...) -> `<key>: hidden`
function mcpServerEntries(row) {
  if (!row || typeof row !== 'object' || Array.isArray(row)) return []
  return Object.keys(row).map((key) => {
    const value = row[key]
    if (
      MCP_VALUE_KEYS.indexOf(key) !== -1 &&
      (typeof value === 'string' || typeof value === 'boolean')
    ) {
      return { key, text: `${key}: ${String(value)}` }
    }
    if (key === 'url') {
      return {
        key,
        text:
          typeof value === 'string' && MCP_SAFE_URL_RE.test(value)
            ? `url: ${value}`
            : 'url: hidden',
      }
    }
    if (key === 'env' || key === 'headers') {
      const count =
        value && typeof value === 'object' && !Array.isArray(value)
          ? Object.keys(value).length
          : 0
      return { key, text: `${key}: ${count} entries` }
    }
    if (key === 'args') {
      return { key, text: `args: ${Array.isArray(value) ? value.length : 0} entries` }
    }
    if (Array.isArray(value) || (value && typeof value === 'object')) {
      return { key, text: `${key}: ${Object.keys(value).length} entries` }
    }
    return { key, text: `${key}: hidden` }
  })
}

function McpServerRow({ row, index }) {
  const label = mcpServerRowLabel(row, index)
  const entries = mcpServerEntries(row)

  return (
    <div className="wdp-tool-row" data-testid={`mcp-server-row-${label}`}>
      <span className="wdp-tool-name">{label}</span>
      {entries.map((entry) => (
        <span
          className="wdp-tool-perm"
          key={entry.key}
          data-testid={`mcp-server-field-${label}-${entry.key}`}
        >
          {entry.text}
        </span>
      ))}
    </div>
  )
}

function ProvidersTab({ workspaceId }) {
  // phase: 'loading' | 'error' | 'ready'. The FIRST paint is 'loading', so the
  // tab can never flash the empty copy before the fetch settles.
  const [phase, setPhase] = useState('loading')
  const [rows, setRows] = useState([])
  const [failClosed, setFailClosed] = useState('')
  const [resolvedAt, setResolvedAt] = useState('')
  const [errorNote, setErrorNote] = useState('')
  const [newId, setNewId] = useState('')
  const [pending, setPending] = useState(null)
  const [mutErr, setMutErr] = useState('')

  useEffect(() => {
    // Stale-response guard: a settle that lands after unmount, or after the
    // workspace changed, must not reach state.
    let cancelled = false

    setPhase('loading')
    setRows([])
    setFailClosed('')
    setResolvedAt('')
    setErrorNote('')
    setNewId('')
    setPending(null)
    setMutErr('')

    fetchProviderReferences(workspaceId)
      .then((data) => {
        if (cancelled) return
        const list = data && Array.isArray(data.references) ? data.references : null
        if (list === null) {
          // A 2xx with no references array is still a failed read: painting the
          // empty copy would claim the workspace references nothing.
          setErrorNote(
            'The provider reference read failed \u2014 the response carried no references array.'
          )
          setPhase('error')
          return
        }
        setRows(list)
        setFailClosed(
          typeof data.fail_closed_reason === 'string' ? data.fail_closed_reason : ''
        )
        setResolvedAt(
          data.resolved_at === null || data.resolved_at === undefined
            ? ''
            : String(data.resolved_at)
        )
        setPhase('ready')
      })
      .catch((err) => {
        if (cancelled) return
        setErrorNote(
          `The provider reference read failed \u2014 ${
            (err && err.message) || 'the request did not complete'
          }.`
        )
        setPhase('error')
      })

    return () => {
      cancelled = true
    }
  }, [workspaceId])

  // Repaint from a mutation's own response. A 2xx without a references array is
  // still a failed mutation: the old list stays on screen and the alert says so.
  function repaintFromMutation(data, what) {
    const list = data && Array.isArray(data.references) ? data.references : null
    if (list === null) {
      setMutErr(`${what} failed \u2014 the response carried no references array.`)
      return false
    }
    setRows(list)
    setFailClosed(
      typeof data.fail_closed_reason === 'string' ? data.fail_closed_reason : ''
    )
    setResolvedAt(
      data.resolved_at === null || data.resolved_at === undefined
        ? ''
        : String(data.resolved_at)
    )
    return true
  }

  function handleAdd(rawId) {
    const id = rawId.trim()
    if (!id || pending !== null) return
    setPending({ op: 'add', id: id })
    setMutErr('')
    addProviderReference(workspaceId, id)
      .then((data) => {
        if (repaintFromMutation(data, `Adding provider reference '${id}'`)) {
          setNewId('')
        }
      })
      .catch((err) => {
        setMutErr(
          `Adding provider reference '${id}' failed \u2014 ${
            (err && err.message) || 'the request did not complete'
          }.`
        )
      })
      .then(() => setPending(null))
  }

  function handleRemove(rawId) {
    const id = rawId === null || rawId === undefined ? '' : String(rawId)
    if (!id || pending !== null) return
    setPending({ op: 'remove', id: id })
    setMutErr('')
    removeProviderReference(workspaceId, id)
      .then((data) => repaintFromMutation(data, `Removing provider reference '${id}'`))
      .catch((err) => {
        setMutErr(
          `Removing provider reference '${id}' failed \u2014 ${
            (err && err.message) || 'the request did not complete'
          }.`
        )
      })
      .then(() => setPending(null))
  }

  return (
    <div className="wdp-tab-content" data-testid="providers-tab">
      <div className="wdp-note">
        This workspace records provider references by ID only. No API key or other key
        material is stored or shown here, and a dangling reference is never usable.
      </div>

      {phase === 'loading' ? (
        <div className="wdp-loading" data-testid="providers-loading">
          <div className="wdp-spinner" aria-label="Loading provider references" />
        </div>
      ) : null}

      {phase === 'error' ? (
        <div className="wdp-error" role="alert" data-testid="providers-error">
          <div className="wdp-error-text">{errorNote}</div>
        </div>
      ) : null}

      {phase === 'ready' ? (
        <>
          {failClosed ? (
            <div className="wdp-error-text" data-testid="providers-fail-closed">
              Provider reference list fail-closed cause: {failClosed}
            </div>
          ) : null}

          {mutErr ? (
            <div
              className="wdp-error"
              role="alert"
              data-testid="providers-mutation-error"
            >
              <div className="wdp-error-text">{mutErr}</div>
            </div>
          ) : null}

          <ReferenceAddForm
            label="Provider id"
            placeholder="provider id"
            inputTestId="providers-add-input"
            buttonTestId="providers-add-button"
            value={newId}
            onChange={setNewId}
            onAdd={handleAdd}
            locked={pending !== null}
            busy={pending !== null && pending.op === 'add'}
          />

          {rows.length === 0 ? (
            <div className="wdp-empty" data-testid="providers-empty">
              {failClosed
                ? 'The provider reference list could not be resolved, so no references are listed.'
                : 'This workspace references no providers.'}
            </div>
          ) : (
            <div className="wdp-tool-list">
              {rows.map((row, index) => (
                <ProviderReferenceRow
                  key={
                    row && row.provider_id !== null && row.provider_id !== undefined
                      ? String(row.provider_id)
                      : index
                  }
                  row={row}
                  onRemove={handleRemove}
                  busy={
                    pending !== null && pending.op === 'remove' && pending.id === String(row && row.provider_id)
                  }
                  locked={pending !== null}
                />
              ))}
            </div>
          )}

          {resolvedAt ? (
            <div className="wdp-note" data-testid="providers-resolved-at">
              resolved {resolvedAt}
            </div>
          ) : null}
        </>
      ) : null}
    </div>
  )
}

function McpServersTab({ workspaceId }) {
  // phase: 'loading' | 'error' | 'ready'. The FIRST paint is 'loading', so the
  // tab can never flash the empty copy before the fetch settles.
  const [phase, setPhase] = useState('loading')
  const [rows, setRows] = useState([])
  const [errorNote, setErrorNote] = useState('')

  useEffect(() => {
    // Stale-response guard: a settle that lands after unmount, or after the
    // workspace changed, must not reach state.
    let cancelled = false

    setPhase('loading')
    setRows([])
    setErrorNote('')

    fetchMcpServers(workspaceId)
      .then((data) => {
        if (cancelled) return
        if (!Array.isArray(data)) {
          // A 2xx with no array is still a failed read: painting the empty copy
          // would claim the workspace declares no MCP servers.
          setErrorNote('The MCP server read failed \u2014 the response carried no array.')
          setPhase('error')
          return
        }
        setRows(data)
        setPhase('ready')
      })
      .catch((err) => {
        if (cancelled) return
        setErrorNote(
          `The MCP server read failed \u2014 ${
            (err && err.message) || 'the request did not complete'
          }.`
        )
        setPhase('error')
      })

    return () => {
      cancelled = true
    }
  }, [workspaceId])

  return (
    <div className="wdp-tab-content" data-testid="mcp-servers-tab">
      <div className="wdp-note">
        Read-only. A server's environment variables, arguments, headers and every other
        non-listed value are never shown here (entry counts only). This workspace's
        mcp_servers.json is displayed, never executed.
      </div>

      {phase === 'loading' ? (
        <div className="wdp-loading" data-testid="mcp-servers-loading">
          <div className="wdp-spinner" aria-label="Loading MCP servers" />
        </div>
      ) : null}

      {phase === 'error' ? (
        <div className="wdp-error" role="alert" data-testid="mcp-servers-error">
          <div className="wdp-error-text" data-testid="mcp-servers-fail-closed">
            {errorNote}
          </div>
        </div>
      ) : null}

      {phase === 'ready' ? (
        rows.length === 0 ? (
          <div className="wdp-empty" data-testid="mcp-servers-empty">
            This workspace declares no MCP servers.
          </div>
        ) : (
          <div className="wdp-tool-list">
            {rows.map((row, index) => (
              <McpServerRow
                key={`${mcpServerRowLabel(row, index)}-${index}`}
                row={row}
                index={index}
              />
            ))}
          </div>
        )
      ) : null}
    </div>
  )
}

function VendorsTab({ workspaceId }) {
  // phase: 'loading' | 'error' | 'ready'. The FIRST paint is 'loading', so the
  // tab can never flash the empty copy before the fetch settles.
  const [phase, setPhase] = useState('loading')
  const [vendors, setVendors] = useState([])
  const [error, setError] = useState('')
  const [filter, setFilter] = useState('')

  useEffect(() => {
    // Stale-response guard: a settle that lands after unmount, or after the
    // workspace changed, must not reach state.
    let cancelled = false

    setPhase('loading')
    setVendors([])
    setError('')
    setFilter('')

    fetchVendors(workspaceId)
      .then((data) => {
        if (cancelled) return
        if (!Array.isArray(data?.vendors)) {
          // A 2xx with no vendors array is still a failed read: painting the
          // empty copy would claim the workspace reaches no vendors.
          setError('no vendors array in the response')
          setPhase('error')
          return
        }
        setVendors(data.vendors)
        setPhase('ready')
      })
      .catch((err) => {
        if (cancelled) return
        setError((err && err.message) || String(err))
        setPhase('error')
      })

    return () => {
      cancelled = true
    }
  }, [workspaceId])

  // Case-insensitive substring match over id / label / endpoint only.
  const needle = filter.trim().toLowerCase()
  const shown = needle
    ? vendors.filter((row) =>
        [row.id, row.label, row.endpoint].some((value) =>
          String(value ?? '')
            .toLowerCase()
            .includes(needle)
        )
      )
    : vendors

  return (
    <div className="wdp-tab-content" data-testid="vendors-tab">
      <div className="wdp-note">
        Read-only. Each vendor is listed by name and declared endpoint. Key
        environment variable names and placeholders appear as variable NAMES only,
        never as values.
      </div>

      {phase === 'loading' ? (
        <div className="wdp-loading" data-testid="vendors-loading">
          <div className="wdp-spinner" aria-label="Loading vendors" />
        </div>
      ) : null}

      {phase === 'error' ? (
        <div className="wdp-error" role="alert" data-testid="vendors-error">
          <div className="wdp-error-text">{error}</div>
        </div>
      ) : null}

      {phase === 'ready' ? (
        vendors.length === 0 ? (
          <div className="wdp-empty" data-testid="vendors-empty">
            No vendors reported for this workspace.
          </div>
        ) : (
          <div className="wdp-tool-list">
            <div className="wdp-note" data-testid="vendors-count">
              {shown.length} of {vendors.length} vendors
            </div>
            <input
              type="text"
              className="wdp-input"
              data-testid="vendors-filter-input"
              placeholder="Filter vendors"
              aria-label="Filter vendors"
              value={filter}
              onChange={(event) => setFilter(event.target.value)}
            />
            {shown.length === 0 ? (
              <div className="wdp-empty" data-testid="vendors-filter-empty">
                No vendors match the filter.
              </div>
            ) : (
              shown.map((row) => {
                const hasEndpoint =
                  typeof row.endpoint === 'string' && row.endpoint.length > 0
                return (
                  <div
                    key={row.id}
                    className="wdp-tool-row"
                    data-testid={`vendors-row-${row.id}`}
                  >
                    <div className="wdp-tool-name">{row.label || row.id}</div>
                    <div className="wdp-tool-perm">{row.id}</div>
                    <div
                      className="wdp-tool-perm"
                      data-testid={`vendors-endpoint-class-${row.id}`}
                    >
                      {row.endpoint_class}
                    </div>
                    {row.endpoint_class === 'unavailable' || !hasEndpoint ? (
                      <div
                        className="wdp-tool-perm"
                        data-testid={`vendors-blocked-${row.id}`}
                      >
                        {row.blocked_reason || 'unavailable'}
                      </div>
                    ) : (
                      <div className="wdp-tool-perm">{row.endpoint}</div>
                    )}
                  </div>
                )
              })
            )}
          </div>
        )
      ) : null}
    </div>
  )
}

// ---- Page --------------------------------------------------------------------

export default function WorkspaceDetailPage({ workspaceId }) {
  const { summary, loading, error, refetch } = useWorkspaceSummary(workspaceId)
  const [hostAllowed, setHostAllowed] = useState(false)
  const [showWarning, setShowWarning] = useState(false)
  const [localPermissions, setLocalPermissions] = useState(null)
  const [saving, setSaving] = useState(false)
  const [applyError, setApplyError] = useState(null)
  const [applySuccess, setApplySuccess] = useState(null)
  const [activeTab, setActiveTab] = useState('Overview')
  const [showNewSession, setShowNewSession] = useState(false)
  // Inline rename of the workspace label (PUT /api/workspace/{id}/label).
  const [renaming, setRenaming] = useState(false)
  const [renameDraft, setRenameDraft] = useState('')
  const [renameSaving, setRenameSaving] = useState(false)
  const [renameError, setRenameError] = useState(null)
  // The served permission vocabulary — the apply path normalises the outgoing
  // permissions dict against it (see buildPermissionsPayload).
  const permissionVocab = usePermissionVocab()

  // Keep the toggle and the permissions editor in sync with the persisted
  // values each time the summary (re)loads — including after a successful
  // Apply (refetch) so pending edits are discarded on success.
  useEffect(() => {
    if (summary) {
      setHostAllowed(!!summary.allow_host_resources)
      setLocalPermissions({ ...(summary.permissions || {}) })
    }
  }, [summary])

  // Switching workspaces must never carry the previous draft into the editor.
  useEffect(() => {
    setRenaming(false)
    setRenameDraft('')
    setRenameError(null)
    setRenameSaving(false)
  }, [workspaceId])

  const hostChanged = summary ? hostAllowed !== !!summary.allow_host_resources : false
  const permissionsDirty =
    summary != null &&
    localPermissions != null &&
    JSON.stringify(localPermissions) !== JSON.stringify(summary.permissions || {})
  const pendingChanges = hostChanged || permissionsDirty

  const activeSessions = summary?.active_sessions?.length || 0
  // Every registered session for this workspace (open or closed). The backend
  // reports it as `total_sessions_count`; older payloads omit it.
  const totalSessions =
    typeof summary?.total_sessions_count === 'number' ? summary.total_sessions_count : null
  const activeWorkers = summary?.active_workers?.length || 0
  const containerCount = summary?.containers_listed ?? 0

  // Contract 5 (docs/CONTRACTS.md): `allow_host_resources` is only a claim when
  // the summary reports a real boolean. An absent / null field means this page
  // could not READ the permission surface -- that is UNKNOWN, and reporting it
  // as "forbidden" would dress an unknown up as a security guarantee.
  const hostResourcesKnown = typeof summary?.allow_host_resources === 'boolean'
  const posture = !hostResourcesKnown
    ? 'Workspace permissions could not be read. The security posture of this workspace is unknown; do not treat it as safe.'
    : summary.allow_host_resources
      ? 'Host resources allowed. This workspace is suitable only for trusted, supervised work.'
      : 'Host resources are forbidden. This workspace can withstand interactions with untrusted content.'

  const handleToggle = () => {
    if (hostAllowed) {
      // Turning OFF is safe — apply immediately to the pending state.
      setHostAllowed(false)
      setApplyError(null)
      setApplySuccess(null)
    } else {
      // Turning ON requires explicit confirmation.
      setShowWarning(true)
    }
  }

  const confirmHostEnable = () => {
    setHostAllowed(true)
    setShowWarning(false)
    setApplyError(null)
    setApplySuccess(null)
  }

  const handlePermissionChange = (resourceName, level) => {
    setLocalPermissions((prev) => ({ ...(prev || {}), [resourceName]: level }))
    setApplyError(null)
    setApplySuccess(null)
  }

  // Shared by the header Apply button and the tab's "Apply Permissions"
  // button. Both send the merged permission state; allow_host_resources is
  // included ONLY when the host toggle actually changed (the backend treats
  // an absent key as "unchanged").
  const handleApply = async () => {
    if (!summary || !pendingChanges || saving) return
    setSaving(true)
    setApplyError(null)
    setApplySuccess(null)
    try {
      // Untouched keys must not be echoed as the summary served them: the
      // outgoing dict is built from the SERVED vocabulary, every ceiling key as
      // a real boolean. With the vocab UNAVAILABLE the tab offers no controls
      // and the previous verbatim state is preserved (still fail-closed — never
      // an invented empty dict).
      const servedPermissions = buildPermissionsPayload(
        permissionVocab,
        localPermissions || summary.permissions || {}
      )
      const payload = {
        permissions: servedPermissions || localPermissions || summary.permissions || {},
        ...(hostChanged ? { allow_host_resources: hostAllowed } : {}),
      }
      await updateWorkspacePermissions(workspaceId, payload)
      setShowWarning(false)
      await refetch()
      setApplySuccess('Permissions updated')
    } catch (err) {
      // Keep the local pending state — the editor must NOT be reset on failure.
      setApplyError((err && err.message) || 'Failed to update workspace permissions')
    } finally {
      setSaving(false)
    }
  }

  const startRename = () => {
    setRenameDraft(summary?.label || summary?.workspace_id || '')
    setRenameError(null)
    setRenaming(true)
  }

  const cancelRename = () => {
    setRenaming(false)
    setRenameDraft('')
    setRenameError(null)
  }

  // The backend refuses a blank label (422); the client refuses it first and
  // sends NOTHING. Any message the backend does return is shown VERBATIM.
  const handleRenameSave = async () => {
    if (renameSaving) return
    const next = renameDraft.trim()
    if (!next) {
      setRenameError('label must not be empty')
      return
    }
    setRenameSaving(true)
    setRenameError(null)
    try {
      await updateWorkspaceLabel(workspaceId, next)
      await refetch()
      // Every surface that renders the label refreshes: the workspace list and
      // the global summary. Neither can fail the rename that already succeeded.
      try {
        await useWorkspaceStore.getState().fetchWorkspaces()
      } catch {
        // list refresh is best-effort
      }
      try {
        await fetchGlobalSummary()
      } catch {
        // fetchGlobalSummary already degrades to null
      }
      setRenaming(false)
      setRenameDraft('')
      setRenameError(null)
    } catch (err) {
      setRenameError((err && err.message) || 'Failed to rename workspace')
    } finally {
      setRenameSaving(false)
    }
  }

  if (!workspaceId) {
    return (
      <div className="wdp-empty-wrap">
        <div className="wdp-empty">No workspace selected.</div>
      </div>
    )
  }

  if (error && !summary) {
    return (
      <div className="wdp-error">
        <div className="wdp-error-text">{error}</div>
        <button type="button" className="wdp-retry" onClick={refetch}>
          Retry
        </button>
      </div>
    )
  }

  if (loading && !summary) {
    return (
      <div className="wdp-loading">
        <div className="wdp-spinner" aria-label="Loading workspace" />
      </div>
    )
  }

  if (!summary) return null

  return (
    <div className="wdp-panel">
      <div className="wdp-header">
        <div className="wdp-title-block">
          {renaming ? (
            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: '0.4rem',
                flexWrap: 'wrap',
              }}
            >
              <input
                type="text"
                aria-label="Workspace label"
                value={renameDraft}
                onChange={(e) => setRenameDraft(e.target.value)}
                disabled={renameSaving}
                style={{
                  fontSize: '1.05rem',
                  fontWeight: 600,
                  color: '#cdd6f4',
                  background: '#181825',
                  border: '1px solid #45475a',
                  borderRadius: '4px',
                  padding: '0.15rem 0.4rem',
                }}
              />
              <button
                type="button"
                className="wdp-new-session-btn"
                onClick={handleRenameSave}
                disabled={renameSaving}
              >
                {renameSaving ? 'Saving\u2026' : 'Save'}
              </button>
              <button
                type="button"
                className="wdp-new-session-btn"
                onClick={cancelRename}
                disabled={renameSaving}
              >
                Cancel
              </button>
              {renameError && <div className="wdp-apply-error">{renameError}</div>}
            </div>
          ) : (
            <>
              <div className="wdp-title">{summary.label || summary.workspace_id}</div>
              <button type="button" className="wdp-new-session-btn" onClick={startRename}>
                Rename
              </button>
            </>
          )}
          <div className="wdp-ws-id">{summary.workspace_id}</div>
        </div>
        <div className="wdp-header-controls">
          <button
            type="button"
            className="wdp-new-session-btn"
            onClick={() => setShowNewSession(true)}
          >
            + New Session
          </button>
          <div className="wdp-counts">
            <span className="wdp-count" title="Sessions open right now">
              {activeSessions} open sessions
            </span>
            {totalSessions != null && (
              <span className="wdp-count" title="All sessions registered to this workspace">
                {totalSessions} total sessions
              </span>
            )}
            <span className="wdp-count" title="Active workers">
              {activeWorkers} workers
            </span>
            <span className="wdp-count" title="Active containers">
              {containerCount} containers
            </span>
          </div>
          <div className="wdp-toggle-row">
            <span className="wdp-toggle-label">Host execution</span>
            <button
              type="button"
              className={'wdp-toggle' + (hostAllowed ? ' wdp-toggle-on' : '')}
              onClick={handleToggle}
              role="switch"
              aria-checked={hostAllowed}
              aria-label="Toggle host resource execution"
            >
              <span className="wdp-toggle-knob" />
            </button>
            <span className="wdp-toggle-state">{hostAllowed ? 'On' : 'Off'}</span>
          </div>
          {pendingChanges && <span className="wdp-pending-hint">Unsaved changes</span>}
          <button
            type="button"
            className="wdp-apply"
            disabled={!pendingChanges || saving}
            onClick={handleApply}
          >
            {saving ? 'Saving…' : 'Apply'}
          </button>
        </div>
        {applyError && <div className="wdp-apply-error">{applyError}</div>}
        {applySuccess && (
          <div className="wdp-apply-success" style={SUCCESS_STYLE}>
            {applySuccess}
          </div>
        )}
      </div>

      <VaultHealthBanner />

      <div className="wdp-tabs" role="tablist">
        {TABS.map((tab) => (
          <button
            key={tab}
            type="button"
            role="tab"
            aria-selected={activeTab === tab}
            className={'wdp-tab' + (activeTab === tab ? ' wdp-tab-active' : '')}
            onClick={() => setActiveTab(tab)}
          >
            {tab}
          </button>
        ))}
      </div>

      <div className="wdp-body">
        {activeTab === 'Overview' ? (
          <div className="wdp-overview">
            <div className="wdp-card">
              <div className="wdp-card-label">Root path</div>
              <div className="wdp-root-path">{summary.root_path}</div>
            </div>
            <div className="wdp-card">
              <div className="wdp-card-label">Security posture</div>
              <div
                className={
                  'wdp-posture' +
                  (!hostResourcesKnown
                    ? ' wdp-posture-unknown'
                    : summary.allow_host_resources
                      ? ' wdp-posture-host'
                      : ' wdp-posture-safe')
                }
              >
                {posture}
              </div>
            </div>
            <div className="wdp-card">
              <div className="wdp-card-label">Host execution</div>
              <div
                className={
                  !hostResourcesKnown
                    ? 'wdp-host-unknown'
                    : summary.allow_host_resources
                      ? 'wdp-host-on'
                      : 'wdp-host-off'
                }
              >
                {!hostResourcesKnown
                  ? 'Host execution state unknown'
                  : summary.allow_host_resources
                    ? 'Host execution enabled'
                    : 'Host execution disabled'}
              </div>
            </div>
            <div className="wdp-card wdp-card-row">
              <div className="wdp-stat">
                <div className="wdp-stat-value">{activeSessions}</div>
                <div className="wdp-stat-label">Active sessions</div>
              </div>
              {totalSessions != null && (
                <div className="wdp-stat">
                  <div className="wdp-stat-value">{totalSessions}</div>
                  <div className="wdp-stat-label">Total sessions</div>
                </div>
              )}
              <div className="wdp-stat">
                <div className="wdp-stat-value">{containerCount}</div>
                <div className="wdp-stat-label">Active containers</div>
              </div>
            </div>
          </div>
        ) : activeTab === 'Permissions & Resources' ? (
          <PermissionsResourcesTab
            summary={summary}
            localPermissions={localPermissions}
            onPermissionChange={handlePermissionChange}
            onApply={handleApply}
            saving={saving}
            applyError={applyError}
            applySuccess={applySuccess}
            dirty={permissionsDirty}
          />
        ) : activeTab === 'Containers' ? (
          <ContainersTab summary={summary} />
        ) : activeTab === 'Records' ? (
          <RecordContainerPanel workspaceId={summary.workspace_id} />
        ) : activeTab === 'Workers' ? (
          <WorkersTab summary={summary} workspaceId={workspaceId} />
        ) : activeTab === 'Tools' ? (
          <ToolsTab />
        ) : activeTab === 'MCP Servers' ? (
          <McpServersTab workspaceId={workspaceId} />
        ) : activeTab === 'Credentials' ? (
          <CredentialsTab workspaceId={workspaceId} />
        ) : activeTab === 'Providers' ? (
          <ProvidersTab workspaceId={workspaceId} />
        ) : activeTab === 'Vendors' ? (
          <VendorsTab workspaceId={workspaceId} />
        ) : (
          <TabPlaceholder tab={activeTab} />
        )}
      </div>

      {showWarning && (
        <div className="wdp-modal-overlay">
          <div className="wdp-modal">
            <div className="wdp-modal-title">Enable host resource execution?</div>
            <div className="wdp-modal-text">{HOST_ENABLE_WARNING}</div>
            <div className="wdp-modal-actions">
              <button
                type="button"
                className="wdp-modal-cancel"
                onClick={() => setShowWarning(false)}
              >
                Cancel
              </button>
              <button type="button" className="wdp-modal-confirm" onClick={confirmHostEnable}>
                Confirm
              </button>
            </div>
          </div>
        </div>
      )}

      {showNewSession && (
        <NewSessionModal
          workspace={{
            id: summary.workspace_id,
            name: summary.label || summary.workspace_id,
            path: summary.root_path || '',
            root: summary.root_path || '',
          }}
          onClose={() => setShowNewSession(false)}
        />
      )}
    </div>
  )
}
