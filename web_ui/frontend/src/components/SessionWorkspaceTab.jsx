import React from 'react';
import useStore, { usePermissionVocab } from '../store/useStore';
import WorkerManagementPanel from './WorkerManagementPanel';
import ContainerListPanel from './workspace/ContainerListPanel';
import { getPill, isEntryMap, isVocabAvailable, permissionPills } from '../data/permissionVocab';

// ── Catppuccin palette matching ConfigPanel ──────────────────────────────
const labelStyle = {
  display: 'block',
  marginBottom: '0.25rem',
  fontSize: '0.85rem',
  color: '#a6adc8',
};

const sectionStyle = {
  marginBottom: '1.25rem',
};

// One pill's inline styling. Shared by the legacy single pill and by each pill
// of an entry-map group, so the two can never drift apart.
const pillStyle = (p) => ({
  display: 'inline-block',
  background: p.bg,
  color: p.fg,
  borderRadius: '12px',
  padding: '0.15rem 0.6rem',
  fontSize: '0.75rem',
  fontWeight: 600,
  marginRight: '0.35rem',
  marginBottom: '0.25rem',
  whiteSpace: 'nowrap',
});

function PermissionPill({ name, resource, value, vocab }) {
  // A LEGACY scalar grant is the single pill this component always rendered,
  // unchanged down to its attributes.
  if (!isEntryMap(value)) {
    const p = getPill(value);
    return (
      <span style={pillStyle(p)} title={`${name}: ${value}`}>
        {name}: {p.label}
      </span>
    );
  }
  // An ENTRY MAP is one policy PER ENTRY: one pill cannot state it, and
  // String(map) is '[object Object]'. One pill per stored entry, labelled from
  // the SERVED vocabulary and toned by the stored policy.
  const pills = permissionPills(value, vocab, resource);
  return (
    <span className="permission-pill-group" data-testid={`permission-pills-${resource}`}>
      {pills.map((pill) => (
        <span
          key={pill.key}
          style={pillStyle(pill.tone)}
          data-testid={`permission-pill-${resource}-entry-${pill.key}`}
          title={`${resource}.${pill.key}: ${pill.value}`}
        >
          {name}: {pill.label}
        </span>
      ))}
    </span>
  );
}

// ── Section: Effective Permissions ───────────────────────────────────────
const CATEGORY_LABELS = {
  git: 'Git',
  filesystem: 'Filesystem',
  container: 'Container',
  network: 'Network',
  mcp: 'MCP',
  host_bash: 'Host Bash',
  ci: 'CI',
  credential: 'Credential',
  visual: 'Visual',
};

// -- The rendered category list ------------------------------------------
// The LEGACY nine resources (FALLBACK ONLY) -----------------------------
// NOT the permission category source any more: the category SET and ORDER come
// from the SERVED permission vocabulary (GET /api/permission-vocab) via
// permissionCategoryOrder() below, so a resource the backend serves that is not
// in these nine (tty, jtag, any future grain) still renders. This list is used
// ONLY when that vocabulary is UNAVAILABLE ({}, the endpoint's own failure
// return, or not fetched yet) so the section keeps its stable legacy order
// instead of inventing a new one.
const LEGACY_CATEGORY_ORDER = [
  'git',
  'filesystem',
  'container',
  'network',
  'mcp',
  'host_bash',
  // Session grains added after host_bash render last; the six above keep
  // their original order (array order IS render order).
  'ci',
  'credential',
  'visual',
];

// The keys to render, in render order. Mirrors permissionRows() in
// store/workspaceStore.js: the SERVED vocabulary owns the resource set AND the
// order (its own key order, filtered to plain-object rows; display_only
// resources such as tty/jtag are NOT filtered out), and the legacy nine stand
// in only while it is unavailable. Any key the effective grant map holds that
// neither list names is then appended alphabetically, so a grant the session
// actually holds can never be invisible here.
export function permissionCategoryOrder(vocab, effectivePermissions) {
  const ep =
    effectivePermissions &&
    typeof effectivePermissions === 'object' &&
    !Array.isArray(effectivePermissions)
      ? effectivePermissions
      : {};
  const served = isVocabAvailable(vocab)
    ? Object.keys(vocab).filter((name) => {
        const row = vocab[name];
        return row && typeof row === 'object' && !Array.isArray(row);
      })
    : LEGACY_CATEGORY_ORDER;
  const extras = Object.keys(ep)
    .filter((name) => served.indexOf(name) === -1)
    .sort();
  return [...served, ...extras];
}

function EffectivePermissionsSection({ sessionId, effectivePermissions }) {
  // Preferred source: the session GET/PUT effective dict passed down by
  // ConfigPanel (sessionPerms.effective from /api/session/{id}/permissions),
  // which is authoritative for the currently loaded session.
  // Fallback (prop null): the store copy saved verbatim by the WS
  // 'config_changed' / 'session_loaded' events from
  // config_manager.resolve_effective_permissions(bridge._session_config)
  // (sessionConfigs[sessionId].permissions). Reading from the store keeps the
  // pills live after apply_config when no REST session profile is loaded.
  const permissions = useStore((s) => (sessionId ? (s.sessionConfigs[sessionId]?.permissions ?? null) : null));
  // Fallback source: the backend-published safe defaults mirrored in the store
  // (GET /api/permission-defaults).  {} until hydrated (fail-closed: no pills).
  const permissionDefaults = useStore((s) => s.permissionDefaults) || {};
  // The SERVED vocabulary names and orders an entry-map grant's entries; when
  // it is UNAVAILABLE ({}) an entry still renders under its raw stored name.
  const vocab = usePermissionVocab();
  const ep = effectivePermissions || permissions || permissionDefaults;
  // Served order when the vocabulary arrived, the legacy nine when it did not,
  // plus any held grant neither names (see permissionCategoryOrder).
  const categories = permissionCategoryOrder(vocab, ep);

  return (
    <div>
      {categories.map((cat) => {
        if (cat in ep) {
          return (
            <PermissionPill
              key={cat}
              name={CATEGORY_LABELS[cat] || cat.charAt(0).toUpperCase() + cat.slice(1)}
              resource={cat}
              value={ep[cat]}
              vocab={vocab}
            />
          );
        }
        return null;
      })}
    </div>
  );
}

// ── Main SessionWorkspaceTab ─────────────────────────────────────────
// Session-scoped survivors of the retired WorkspacePanel: the session worker
// control (WorkerManagementPanel) and the resolved effective-permission pills
// (a (session_id, workspace_id) session-scope resolution). The read-only
// "Workspace Path" field stays in ConfigPanel. The container list is mounted
// here (Live View tab). The remaining workspace-scoped editors (blueprints,
// dockerfile, domain allowlist) live on the /workspace/:id page
// (WorkspaceDetailPage).
export default function SessionWorkspaceTab({ workspaceId, sessionId, onSelectWorker, selectedWorker, isActive, effectivePermissions }) {
  if (!workspaceId) {
    return (
      <div style={{ color: '#6c7086', fontSize: '0.85rem', padding: '1rem 0', textAlign: 'center' }}>
        No workspace loaded.
      </div>
    );
  }

  return (
    <div>
      {/* Workers */}
      <div style={sectionStyle}>
        <label style={labelStyle}><strong>Workers</strong></label>
        <WorkerManagementPanel workspaceId={workspaceId} onSelectWorker={onSelectWorker} selectedWorker={selectedWorker} sessionId={sessionId} isActive={isActive} />
      </div>

      {/* Containers */}
      {/* Workspace containers: the list is WORKSPACE-scoped (ContainerListPanel
          takes workspaceId only, the manager is built with session_id=None and
          the rows carry no session_id), so the label must not imply this
          session owns them. A session-scoped view needs a server-side
          session_id on the container rows (filed as a [PLAN] ticket). */}
      <div style={sectionStyle}>
        <label style={labelStyle}><strong>Workspace containers</strong></label>
        <small style={{ color: '#6c7086', fontSize: '0.75rem', display: 'block', marginBottom: '0.3rem' }}>
          Shared by every session in this workspace.
        </small>
        <ContainerListPanel workspaceId={workspaceId} />
      </div>

      {/* Effective Permissions */}
      <div style={sectionStyle}>
        <label style={labelStyle}><strong>Effective Permissions</strong></label>
        <small style={{ color: '#6c7086', fontSize: '0.75rem', display: 'block', marginBottom: '0.3rem' }}>
          Merged session + workspace capabilities.
        </small>
        <EffectivePermissionsSection sessionId={sessionId} effectivePermissions={effectivePermissions} />
      </div>
    </div>
  );
}
