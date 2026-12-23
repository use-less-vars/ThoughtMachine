import React, { useState, useEffect, useMemo, useCallback, useRef } from 'react';
import ManageProvidersModal from './ManageProvidersModal';
import ContainerPanelContent from './ContainerPanel';
import SessionWorkspaceTab from './SessionWorkspaceTab';
import SessionResourceList from './SessionResourceList';
import PromptLibrary from './PromptLibrary';
import useStore from '../store/useStore';
import { apiUrl } from '../apiBase';
import { activateProvider } from '../globalApi';
import { isDeniedValue, grainLevel, serializeGrain, isEntryMap, entryMapSummary, completeEntryMap } from '../data/permissionVocab';

// Canonical-only option lists, permissive-first; no rank map needed — some
// canonical levels share a rank (write_on_feature_branch is a write-tier grant).
// Container is a boolean toggle, so it has no option list here.
const SESSION_PERMISSION_OPTION_ORDER = {
  git: ['write', 'write_on_feature_branch', 'read', 'ask', 'banned'],
  filesystem: ['write', 'read', 'banned'],
  network: ['write', 'outbound', 'ask', 'banned'],
  mcp: ['full', 'connect', 'banned'],
  host_bash: ['allow', 'ask', 'banned'],
  // ci/credential/visual: permissive-first, matching the five above.
  ci: ['read', 'banned'],
  credential: ['use', 'banned'],
  visual: ['view', 'ask', 'banned'],
}
// Only these keys may be PUT to /api/session/{id}/permissions (mirrors the
// backend session-permission store schema). The list must cover EVERY grain the
// backend persists: the PUT is a FULL REPLACE, so a grain missing from here is
// dropped from the payload and the backend re-fills it from its safe defaults
// (banned) -- a save would silently REVOKE grants the panel never showed.
// ci/credential/visual now have controls in this tab, but they stay in this list
// because it must cover EVERY grain the backend persists: the PUT is a FULL REPLACE,
// so a grain missing from it is dropped from the payload and the backend re-fills it
// from its safe defaults (banned), silently REVOKING a grant.
const CANONICAL_SESSION_PERMISSION_KEYS = ['git', 'filesystem', 'container', 'network', 'mcp', 'host_bash', 'ci', 'credential', 'visual']

// Canonical-key subset of a raw permission map. BOTH sides of the permissions
// dirty compare go through this: a GET can carry legacy `system`/`execution` or
// gate grains (which is exactly why the PUT below may send canonical keys only),
// and comparing the FULL raw map against a canonical-only applied baseline would
// pin the panel dirty forever -- Apply stays blue and 'Unsaved permission
// changes' never clears. Identity for canonical-only data. Null-safe.
const canonicalPermKeySubset = (raw) =>
  !raw || typeof raw !== 'object'
    ? {}
    : Object.fromEntries(
        CANONICAL_SESSION_PERMISSION_KEYS.filter((k) => k in raw).map((k) => [k, raw[k]])
      );
const permissionOptionStyle = { background: '#1e1e2e', color: '#cdd6f4' }
const permissionOptionLabel = (value) => value === 'write_on_feature_branch'
  ? 'Write on feature branches'
  : String(value).charAt(0).toUpperCase() + String(value).slice(1)

// A stored level this panel does not offer must still be NAMEABLE. A <select>
// whose value matches no <option> renders blank, hiding what the session really
// holds -- a legacy credential:'read' (consulted nowhere: only credential:use
// is, at agent/core/tool_executor.py:1024) or a level the backend catalog
// carries that this panel does not offer, e.g. filesystem:'ask'
// (security/resource_catalog.py RESOURCE_CATALOG['filesystem']). So the option
// list gains ONE extra, DISABLED option naming the stored value, appended LAST
// so the offered ordering is untouched. Rendering never rewrites the value:
// the stored level stays on the wire exactly as it arrived.
const permissionOptionsFor = (grain, storedValue) => {
  const offered = SESSION_PERMISSION_OPTION_ORDER[grain] || []
  const stored = grainLevel(storedValue)
  const notOffered =
    stored !== undefined && stored !== null && stored !== '' && !offered.includes(stored)
  return [
    ...offered.map((value) => ({ value, notOffered: false })),
    ...(notOffered ? [{ value: stored, notOffered: true }] : []),
  ]
}

// ── Read-only summary of an ENTRY-MAP grant ─────────────────────────────
// The security gate now serves a grain as an ENTRY MAP (one policy PER entry:
// filesystem { read: 'allow', write: 'deny' }, git { read, … }). This panel's
// per-grain controls speak the retired flat vocabulary (one level + a Deny
// toggle), so they CANNOT edit such a grant -- rendering the <select> over it
// would paint the browser's first (most permissive) option, which is a lie.
// Per-entry editing belongs to the entry-policy rework, so until then the
// grant is shown READ-ONLY, exactly as it was served, with a note saying why
// no control is offered.
//
// `completed` says whether `value` was completed to the resource's FULL entry
// set (every absent entry shown as deny). It only changes the second sentence
// of the note: when the served entry list is unavailable nothing is invented,
// and the note says so instead of claiming deny rows it does not have.
function EntryMapGrantSummary({ grain, value, completed = false }) {
  return (
    <div data-testid={`perm-entry-map-wrap-${grain}`}>
      <div
        data-testid={`perm-entry-map-${grain}`}
        style={{
          fontFamily: 'monospace',
          fontSize: '0.78rem',
          color: '#cdd6f4',
          background: '#1e1e2e',
          border: '1px solid #45475a',
          borderRadius: '4px',
          padding: '0.3rem 0.5rem',
        }}
      >
        {entryMapSummary(value)}
      </div>
      <div
        data-testid={`perm-entry-map-note-${grain}`}
        style={{ color: '#f9e2af', fontSize: '0.72rem', fontStyle: 'italic', marginTop: '0.25rem' }}
      >
        This grant is served as one policy per entry, so it is shown read-only —
        no level control is offered for it. Per-entry editing lands with the
        entry-policy rework.{' '}
        {completed
          ? 'An entry the stored grant does not name is shown as deny — absent is deny at the gate.'
          : 'The entry list for this resource has not loaded, so only the entries the grant carries are shown.'}
      </div>
    </div>
  );
}

//: What "applied" means for the addendum. There is no deferred-apply path here:
//: a write is saved immediately and composed into the request built for the next
//: message, so the config form's "applied after Apply" vocabulary (and the greyed
//: Apply button beside it) would describe a mechanism that does not exist.
const ADDENDUM_APPLIED_LABELS = {
  next_query: 'applies to your next message',
}

const addendumAppliedLabel = (applied) =>
  ADDENDUM_APPLIED_LABELS[applied] ?? `applied ${applied ?? 'next_query'}`

// Deep equality for the permissions raw maps. A grain's value is a level scalar
// (a string, or a boolean for container) or, once denied, the two-axis object
// { level, policy } — an object compared by identity would pin the panel dirty
// forever, so one grain's value is compared by its own fields.
const sameRawValue = (a, b) => {
  if (a === b) return true;
  if (!a || !b || typeof a !== 'object' || typeof b !== 'object') return false;
  // An ENTRY MAP is a THIRD shape: comparing only `level`/`policy` would make
  // two DIFFERENT maps compare EQUAL (undefined === undefined) and silently
  // drop a real edit from the dirty check. Compare the whole read instead.
  if (isEntryMap(a) || isEntryMap(b)) return entryMapSummary(a) === entryMapSummary(b);
  return a.level === b.level && a.policy === b.policy;
}
const isEqualRaw = (a, b) => {
  if (a === b) return true;
  if (!a || !b || typeof a !== 'object' || typeof b !== 'object') return false;
  const keysA = Object.keys(a);
  const keysB = Object.keys(b);
  if (keysA.length !== keysB.length) return false;
  return keysA.every((k) => sameRawValue(a[k], b[k]));
}

// Stable empty array: a zustand selector must not return a fresh [] on every
// render, or the subscription re-renders forever.
const EMPTY_LIST = [];

// Backend-canonical key → human label for the "Not global defaults" notice.
// translate_frontend_config renames provider→provider_type and tools→enabled_tools
// BEFORE the allowlist split, so dropped_keys carries the BACKEND names.
const DEFAULT_KEY_LABELS = {
  provider: 'Provider',
  provider_type: 'Provider',
  tools: 'Tools',
  enabled_tools: 'Tools',
  mode: 'Mode',
  workspace_path: 'Workspace path',
  token_monitor_warning_threshold: 'Token warning threshold',
  token_monitor_critical_threshold: 'Token critical threshold',
  tool_output_token_limit: 'Tool output limit',
  system_prompt_addendum: 'System Prompt Addendum',
};

function humanizeDefaultKey(key) {
  if (DEFAULT_KEY_LABELS[key]) return DEFAULT_KEY_LABELS[key];
  return String(key)
    .split('_')
    .map((w) => (w ? w[0].toUpperCase() + w.slice(1) : w))
    .join(' ');
}

// Keys in dropped_keys ARE saved (as session-level config) — just not as global
// defaults — so the copy must never say "not saved".
function buildDefaultSaveNotice(savedKeys, droppedKeys) {
  const saved = savedKeys ?? [];
  const dropped = droppedKeys ?? [];
  let text =
    saved.length === 0
      ? 'No settings saved as global defaults.'
      : `Saved ${saved.length} settings as global defaults.`;
  if (dropped.length > 0) {
    text += ` Not global defaults: ${dropped.map(humanizeDefaultKey).join(', ')}.`;
  }
  return text;
}

const DEFAULT_SAVE_TIMEOUT_MS = 5000;

// ── Read-only field-tier badge ────────────────────────────────────────────
// Whether an AgentConfig field can be hot-swapped onto a RUNNING session or
// needs a restart is decided by the backend authority
// (agent.core.agent.config_field_tiers) and published at
// GET /api/workspace/{ws_id}/config_tiers. This component only ever renders
// that verdict: no field list lives here, nothing is guessed locally, and a
// field the map has no entry for gets no badge at all.
function ConfigTierBadge({ field, tiers }) {
  const tier = tiers?.[field];
  if (tier !== 'hot_swap' && tier !== 'requires_respawn') return null;
  const hot = tier === 'hot_swap';
  return (
    <span
      data-testid={`config-tier-${field}`}
      style={{
        marginLeft: '0.4rem',
        padding: '0.05rem 0.3rem',
        borderRadius: '3px',
        fontSize: '0.65rem',
        fontWeight: 600,
        whiteSpace: 'nowrap',
        background: hot ? '#a6e3a1' : '#fab387',
        color: '#1e1e2e',
      }}
      title={
        hot
          ? 'Applies to the next query — no restart needed'
          : 'Requires restarting the session to take effect'
      }
    >
      {hot ? 'Applies to next query' : 'Requires restart'}
    </span>
  );
}

function ConfigPanel({ mode = null, config, sendCommand, providers, availableTools, panelWidth, wsConnected, defaultConfigSaveStatus, onClearDefaultSaveStatus, workspaceId, sessionId, containerRebuildResult, onClearRebuildResult, selectedWorker, onSelectWorker, isActive, configQueued = false, applyFailed = null }) {
  const [defaultSaved, setDefaultSaved] = useState(false);  // false | 'pending' | true | 'error' | 'timeout'
  const [notice, setNotice] = useState(null);  // null | { kind: 'status' | 'alert', text }
  const [confirmReset, setConfirmReset] = useState(false);
  const [showManageProviders, setShowManageProviders] = useState(false);
  const [providerVersion, setProviderVersion] = useState(0);  // incremented when a provider is saved
  const [allTools, setAllTools] = useState([]);
  // {} until (and unless) GET /config_tiers answers — no badges is a valid render.
  const [configTiers, setConfigTiers] = useState({});
  // Entry vocabulary served by GET /api/permission-vocab (owner:
  // security/resource_catalog.py ENTRY_VOCAB): {resource: {entries: [{name,
  // label, ask_meaningful, display_only}], policies, display_only}}. {} until
  // the fetch resolves (or when it fails) — NEVER a hand-copied entry list.
  const [permissionVocab, setPermissionVocab] = useState({});
  // Permission safe defaults mirror the backend SINGLE OWNER through the store's
  // `permissionDefaults` slice (hydrated from GET /api/permission-defaults);
  // {} until the fetch resolves (fail-closed).  No hand-copied literal here.
  const CANONICAL_PERMISSION_DEFAULTS = useStore((s) => s.permissionDefaults) || {};
  // Hydration gate: the slice is {} until the boot fetch of GET
  // /api/permission-defaults resolves, and EMPTY MEANS UNKNOWN (not "all
  // banned") -- the frontend is not a second source of truth for defaults.
  // While it is unknown the grain controls below must not render a value:
  // a <select value={undefined}> is UNCONTROLLED and the browser paints its
  // FIRST option, which is the most permissive one on every grain.
  const permissionDefaultsHydrated = Object.keys(CANONICAL_PERMISSION_DEFAULTS).length > 0;
  const normalizeSessionPermissions = (permissions) => {
    const normalized = {
      ...CANONICAL_PERMISSION_DEFAULTS,
      ...(permissions ?? {}),
    };

    // Backward compatibility: old configs/sessions stored network as boolean.
    if (typeof normalized.network === 'boolean') {
      normalized.network = normalized.network ? 'write' : 'banned';
    }

    return normalized;
  };

  const getSafeDraft = (cfg) => ({
    mode: cfg?.mode ?? null,
    temperature: cfg?.temperature ?? 0.7,
    max_turns: cfg?.max_turns ?? 10,
    provider: cfg?.provider,
    provider_id: cfg?.provider_id,
    model: cfg?.model,
    system_prompt: cfg?.system_prompt ?? '',
    // Additive prompt channel: editable in EVERY mode, appended after the base
    // prompt by LLMClient.ensure_system_prompt.
    system_prompt_addendum: cfg?.system_prompt_addendum ?? '',
    tools: cfg?.tools ?? [],
    // NOTE: session_permissions deliberately NOT included — permissions now live
    // in the disk-pure session endpoint (/api/session/{id}/permissions) and the
    // draft / apply_config payload must never carry them again.

    // Token thresholds are BACKEND truth: the agent derives them from the
    // session's token_limit (critical = the budget itself, warning = the budget
    // - 15,000), and token_limit itself defaults to 80,000 when nothing is
    // declared. The backend may legitimately report no explicit value; null
    // means "absent — derived by the backend", never a constant.
    token_monitor_warning_threshold: cfg?.token_monitor_warning_threshold ?? null,
    token_monitor_critical_threshold: cfg?.token_monitor_critical_threshold ?? null,
    workspace_path: cfg?.workspace_path ?? '',
    tool_output_token_limit: cfg?.tool_output_token_limit ?? 10000,
  });

  const [activeTab, setActiveTab] = useState('live_view');
  // Draft persistence: the draft lives in the Zustand store (sessionDrafts)
  // while sessionId is known, so unsaved edits survive tab switches that
  // unmount this panel. localDraft is a fallback for the brief window where
  // sessionId is still null (fresh tab, pre-load) but config already exists.
  const storeDraft = useStore((s) => (sessionId ? s.sessionDrafts[sessionId] : undefined))
  const setSessionDraft = useStore((s) => s.setSessionDraft)
  const clearSessionDraft = useStore((s) => s.clearSessionDraft)
  const [localDraft, setLocalDraft] = useState(null)
  const draft = storeDraft ?? localDraft ?? getSafeDraft(config)
  // Workspace precedence: the LIVE binding reported by session_loaded (null =
  // explicitly unbound) wins when known; otherwise fall back to the config
  // snapshot.  Never invent a path for an unbound session.
  const liveWorkspacePath = useStore((s) => (sessionId ? s.sessionConfigs[sessionId]?.workspace_path : undefined))
  const resolvedWorkspacePath = liveWorkspacePath !== undefined
    ? liveWorkspacePath
    : (draft.workspace_path || config?.workspace_path || null)
  const updateDraft = (next) => {
    if (sessionId) setSessionDraft(sessionId, next)
    else setLocalDraft(next)
  }

  // ── Directory browser state ────────────────────────────────────────
  // ── Dirty tracking & apply feedback ────────────────────────────────
  const [lastAppliedConfig, setLastAppliedConfig] = useState(null);
  const [isApplying, setIsApplying] = useState(false);
  const [applyError, setApplyError] = useState(null);

  // ── Sync defaultConfigSaveStatus from backend into local UI state ────
  // Accepts the new object payload { status, saved_keys, dropped_keys, session_id,
  // message } OR the legacy bare string ('ok' | 'error') for backward compat.
  useEffect(() => {
    const incoming = defaultConfigSaveStatus;
    if (!incoming) return;
    const isObject = typeof incoming === 'object';
    const status = isObject ? incoming.status : incoming;

    if (status === 'ok') {
      setDefaultSaved(true);
      // Only the structured payload can describe which keys were global vs local.
      if (isObject) {
        setNotice({ kind: 'status', text: buildDefaultSaveNotice(incoming.saved_keys, incoming.dropped_keys) });
      }
      const t = setTimeout(() => {
        setDefaultSaved(false);
        setNotice(null);
        onClearDefaultSaveStatus?.();
      }, DEFAULT_SAVE_TIMEOUT_MS);
      return () => clearTimeout(t);
    } else if (status === 'error') {
      setDefaultSaved('error');
      if (isObject && incoming.message) {
        setNotice({ kind: 'alert', text: incoming.message });
      }
      const t = setTimeout(() => {
        setDefaultSaved(false);
        setNotice(null);
        onClearDefaultSaveStatus?.();
      }, 4000);
      return () => clearTimeout(t);
    }
  }, [defaultConfigSaveStatus, onClearDefaultSaveStatus]);

  // ── Stuck-pending guard: if the backend never confirms (e.g. the session went
  // stale and SessionTab dropped the message), surface an honest timeout instead
  // of leaving the button on 'Saving…' forever. Cleanup is keyed on defaultSaved,
  // so a pending → ok/error transition clears the timer.
  useEffect(() => {
    if (defaultSaved !== 'pending') return;
    const t = setTimeout(() => {
      setDefaultSaved('timeout');
      setNotice({ kind: 'alert', text: 'Not saved — session may be stale. Try Start New Session.' });
    }, DEFAULT_SAVE_TIMEOUT_MS);
    return () => clearTimeout(t);
  }, [defaultSaved]);

  useEffect(() => {
    const seeded = getSafeDraft(config)
    setLastAppliedConfig(seeded)
    // When an apply is in flight, the incoming config is the applied truth:
    // drop any pending draft so the panel re-seeds from it. Otherwise a
    // store-backed draft is the user's unsaved work and must NOT be clobbered
    // by this config update — it only falls back to getSafeDraft(config) when
    // no draft is pending.
    if (isApplying) {
      if (sessionId) clearSessionDraft(sessionId)
      setLocalDraft(null)
      setIsApplying(false)
    }
    setApplyError(null);
  }, [config]);

  // Apply error timeout: if no config change after 6s, show error.
  // Disarmed while the apply is QUEUED (controller busy — the config_changed
  // arrives later via the deferred apply, so no false 'timed out' error).
  const applyTimeoutRef = React.useRef(null);
  useEffect(() => {
    if (isApplying && !configQueued) {
      applyTimeoutRef.current = setTimeout(() => {
        setIsApplying(false);
        setApplyError('Apply timed out — check server connection');
      }, 6000);
    }
    return () => {
      if (applyTimeoutRef.current) {
        clearTimeout(applyTimeoutRef.current);
        applyTimeoutRef.current = null;
      }
    };
  }, [isApplying, configQueued]);

  // Server-reported apply failure (config_apply_failed) — surface the real
  // error immediately instead of waiting for the 6s timeout.
  useEffect(() => {
    if (applyFailed) {
      setIsApplying(false);
      setApplyError(applyFailed);
    }
  }, [applyFailed]);

  // Auto-clear error after 5 seconds
  useEffect(() => {
    if (applyError) {
      const t = setTimeout(() => setApplyError(null), 5000);
      return () => clearTimeout(t);
    }
  }, [applyError]);

  // Fetch the complete list of all available tools from the backend
  useEffect(() => {
    fetch(apiUrl('/api/tools'))
      .then(res => res.json())
      .then(data => {
        if (data.tools) setAllTools(data.tools);
      })
      .catch(() => {
        // Ignore — tools tab will just show whatever the session config provides
      });
  }, []);

  // Fetch the field tiers for the badges below. Read-only and best-effort: a
  // failure leaves configTiers empty, so the panel renders exactly as it did
  // before (no badges) rather than inventing a verdict the backend would
  // disagree with. Nothing here touches the draft, the save or the apply path.
  useEffect(() => {
    if (!workspaceId) return undefined;
    let cancelled = false;
    fetch(apiUrl(`/api/workspace/${workspaceId}/config_tiers`))
      .then(async (res) => {
        if (!res.ok) return;
        const data = await res.json();
        if (!cancelled && data?.tiers && typeof data.tiers === 'object') {
          setConfigTiers(data.tiers);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [workspaceId]);

  // ── Permissions tab: disk-pure REST state ──────────────────────────
  // Tab-LOCAL: raw (editable grant map), effective (read-only enforced
  // profile) and resolved_at come from GET/PUT /api/session/{id}/permissions.
  // Permission edits NEVER enter the draft.
  const [sessionPerms, setSessionPerms] = useState(null);    // { raw, effective, resolved_at } | null
  const [lastAppliedRaw, setLastAppliedRaw] = useState(null); // raw from the last GET/PUT response
  const [permsLoadError, setPermsLoadError] = useState(null); // muted tab note when GET fails

  // The STORED (persisted) raw map as of the last GET/PUT echo. A ref, so the
  // tab-switch reset below can rewind the tab without a network round-trip and
  // without depending on the identity of any other state value.
  const persistedRawRef = useRef(null)

  // ── Single source for the ENFORCED profile ─────────────────────────────
  // The store field (sessionConfigs[id].permissions, written by BOTH the
  // permissions_changed frame and the GET/PUT echo below) is what the box and
  // the pill read. sessionPerms.effective is only a mount-time fallback, so a
  // live push can never leave the display showing a stale profile.
  const storeEnforcedPermissions = useStore((s) => (
    sessionId ? (s.sessionConfigs[sessionId]?.permissions ?? null) : null
  ))
  const storePermissionsResolvedAt = useStore((s) => (
    sessionId ? (s.sessionConfigs[sessionId]?.permissionsResolvedAt ?? null) : null
  ))
  const enforcedPermissions = storeEnforcedPermissions ?? sessionPerms?.effective ?? null
  const enforcedResolvedAt = storePermissionsResolvedAt ?? sessionPerms?.resolved_at ?? null

  // Single GET path for the tab's stored sidecar.
  const loadSessionPermissions = useCallback((sid, isCancelled = () => false) => {
    setPermsLoadError(null);
    if (!sid) {
      persistedRawRef.current = null;
      setSessionPerms(null);
      setLastAppliedRaw(null);
      return;
    }
    fetch(apiUrl(`/api/session/${encodeURIComponent(sid)}/permissions`))
      .then(async (res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        if (isCancelled()) return;
        const raw = data && typeof data.raw === 'object' && data.raw !== null ? data.raw : {};
        persistedRawRef.current = { ...raw };
        setSessionPerms({
          raw,
          effective: data && typeof data.effective === 'object' && data.effective !== null ? data.effective : null,
          resolved_at: data?.resolved_at ?? null,
        });
        // Seed the ONE permission source from disk so the box/pill have a
        // profile even before any permissions_changed frame lands. The payload
        // shape is the frame's, so the single writer owns both paths.
        useStore.getState().receivePermissionsChanged(sid, {
          permissions: data && typeof data.effective === 'object' && data.effective !== null ? data.effective : null,
          raw,
          resolved_at: data?.resolved_at ?? null,
          // The server-decided host_bash badge state ('live' | 'armed' | 'off')
          // rides as a TOP-LEVEL sibling of the effective dict, exactly like a
          // permissions_changed frame. This GET echo is the FIRST PAINT of the
          // header badge on a fresh tab, so dropping the sibling would leave
          // that tab on the grant-only fallback until some frame arrived.
          // `?? undefined` states the intent: an absent key stays ABSENT so
          // the store KEEPS the state it already knows, while a present key
          // wins. (The store's writer coalesces on `??`, so a null would not
          // clear the state today either -- absence is spelled out, not relied
          // on.)
          host_bash_state: data?.host_bash_state ?? undefined,
        });
        // Baseline is the canonical projection, never the full raw map: see
        // canonicalPermKeySubset.
        setLastAppliedRaw(canonicalPermKeySubset(raw));
      })
      .catch(() => {
        if (isCancelled()) return;
        // No permission source for this session (or server unreachable): the
        // tab falls back to display-only values; Apply skips the PUT.
        persistedRawRef.current = null;
        setSessionPerms(null);
        setLastAppliedRaw(null);
        setPermsLoadError('Session permissions unavailable — showing stored values');
      });
  }, []);

  // Load the session's permission profile whenever the session changes.
  useEffect(() => {
    let cancelled = false;
    loadSessionPermissions(sessionId, () => cancelled);
    return () => { cancelled = true; };
  }, [sessionId, loadSessionPermissions]);

  // The resource → entry list map the read-only grant summaries complete
  // against. Fetched once, fail-quiet: without it the summaries print the
  // entries the grant carries and invent nothing (see completeEntryMap).
  useEffect(() => {
    let cancelled = false;
    fetch(apiUrl('/api/permission-vocab'))
      .then((res) => (res && res.ok && typeof res.json === 'function' ? res.json() : null))
      .then((data) => {
        if (cancelled) return;
        if (data && typeof data === 'object' && !Array.isArray(data)) setPermissionVocab(data);
      })
      .catch(() => {});
    return () => { cancelled = true; };
  }, []);

  // ── Tab-switch reset (permissions are DISK-PURE, not a draft) ──────
  // The session deck keeps every pane mounted (App.jsx
  // `.session-tab-pane-hidden`) so the window stays alive across tab switches,
  // which means this panel is NOT remounted when the operator leaves the
  // session. Permission edits are different from config drafts: the raw map is
  // a STORED sidecar (GET/PUT /api/session/{id}/permissions), never part of the
  // draft, so an un-applied edit must not outlive the view. Leaving the tab
  // rewinds the raw map to the last persisted value; returning re-reads disk.
  // Panes are keyed by session id, so this only ever fires for one session.
  // `isActive` undefined means no deck is driving us (unit tests) — no-op.
  const wasActiveRef = useRef(Boolean(isActive))
  useEffect(() => {
    if (typeof isActive !== 'boolean') return;
    const wasActive = wasActiveRef.current;
    wasActiveRef.current = isActive;
    if (!sessionId || wasActive === isActive) return;
    if (!isActive) {
      if (persistedRawRef.current) {
        const stored = persistedRawRef.current;
        setSessionPerms((prev) => (prev ? { ...prev, raw: { ...stored } } : prev));
        setLastAppliedRaw(canonicalPermKeySubset(stored));
      }
    } else {
      loadSessionPermissions(sessionId);
    }
  }, [isActive, sessionId, loadSessionPermissions]);

  // The STORED map the Permissions tab edits and diffs: REST raw once loaded,
  // otherwise a display-only seed from config.session_permissions.
  const storedRaw = sessionPerms?.raw ?? normalizeSessionPermissions(config?.session_permissions);

  // Display map: the STORED map COMPLETED with the defaults mirror.
  // The REST `raw` is the sidecar as the server serves it, and a fresh
  // session's sidecar stores `{}` (permission_store normalises `{}` to `{}`),
  // so a grain the sidecar does not carry is ABSENT -- not a legacy level
  // string. Its value is the server's entry-map default, which is what the
  // read-only summary has to show. Passing the bare raw here left every grain
  // `undefined`, so the render fell into the retired per-grain <select>
  // branch, where the value matched no <option> and the browser painted its
  // FIRST (most permissive) option -- a grant the operator never chose.
  const permsRaw = normalizeSessionPermissions(storedRaw);

  // ── Read-only grant summaries: the FULL entry set of the resource ──────
  // The stored grant is SPARSE and an absent entry is DENY at the gate, so
  // printing the named entries alone under-reports the grant (a fresh
  // session's filesystem {read: 'allow'} would read 'read: allow' while the
  // gate also blocks `write`). The summary is therefore completed over the
  // resource's SERVED entry list, absent entries defaulting to deny. The
  // entry names come from GET /api/permission-vocab, never a local copy; when
  // that fetch has not answered the map is shown as it arrived (omission, no
  // invented deny rows) and the note beside it says so.
  const entryNamesFor = (grain) => {
    const spec = permissionVocab?.[grain]
    if (!spec || !Array.isArray(spec.entries)) return null
    return spec.entries.map((e) => (typeof e === 'string' ? e : e?.name)).filter(Boolean)
  }
  // What the read-only summary prints for a grain: the STORED grant (through
  // the defaults-completed display map) completed to the resource's entries.
  const displayGrant = (grain) => completeEntryMap(permsRaw[grain], entryNamesFor(grain));
  const grantIsCompleted = (grain) => displayGrant(grain) !== permsRaw[grain];

  // ── Store-wide DEFAULT provider marker ─────────────────────────────
  // providers_list carries `active_profile_id` BESIDE the list (a provider's
  // public_dict() has no active flag); SessionTab forwards it and the store
  // keeps it as sessionConfigs[id].defaultProviderId. It is the only source
  // for the modal's "default" badge — nothing is inferred from the draft.
  const storeDefaultProviderId = useStore((s) => (
    sessionId ? (s.sessionConfigs[sessionId]?.defaultProviderId || '') : ''
  ))

  // Quarantined profiles ({id, reason}) riding beside `providers` in the same
  // providers_list frame: they could not be loaded, so they are missing from
  // the list above and must be surfaced instead of silently omitted.
  const storeInvalidProfiles = useStore((s) => (
    sessionId ? (s.sessionConfigs[sessionId]?.invalidProfiles || EMPTY_LIST) : EMPTY_LIST
  ))

  // ── Derived: selected provider object ──────────────────────────────
  // Backend sends 'provider' in config_changed; fall back if 'provider_id' not set.
  // Try matching by UUID id first, then by legacy provider_type string.
  const activeProviderId = (() => {
    if (draft.provider_id) {
      const match = providers.find(p => p.id === draft.provider_id);
      if (match) return draft.provider_id;
    }
    if (draft.provider) {
      // `provider` carries the PROTOCOL token, provider_type is the legacy
      // field: match the same field the modal's Type column shows.
      const match = providers.find(p => (p.protocol || p.provider_type) === draft.provider);
      if (match) return match.id;
    }
    return '';
  })();
  const selectedProvider = providers.find((p) => p.id === activeProviderId);
  const availableModels = useMemo(() => {
    if (!selectedProvider) return []
    const models = selectedProvider.models || []
    const defaultModel = selectedProvider.default_model
    const combined = defaultModel ? [defaultModel, ...models] : models
    return [...new Set(combined)] // deduplicate
  }, [selectedProvider])

  // ── Dirty detection ────────────────────────────────────────────────
  const isDirty = useMemo(() => {
    if (!lastAppliedConfig || !draft) return false;
    return JSON.stringify(draft) !== JSON.stringify(lastAppliedConfig);
  }, [draft, lastAppliedConfig]);

  // Permissions-tab dirty: JSON-diff of the tab raw edits vs the raw returned
  // by the last GET/PUT response. Only meaningful while a REST source is loaded.
  const permsDirty = useMemo(() => {
    if (!sessionPerms || !lastAppliedRaw) return false;
    // Compare canonical projections on both sides (a legacy key in the GET raw
    // must never pin the panel dirty).
    // Compared on the STORED map, never the defaults-completed display map: an
    // absent grain is not an edit, so the defaults mirror must not pin the
    // panel dirty.
    return !isEqualRaw(canonicalPermKeySubset(storedRaw), lastAppliedRaw);
  }, [sessionPerms, lastAppliedRaw, storedRaw]);

  const handleProviderChange = (e) => {
    const providerId = e.target.value
    const provider = providers.find((p) => p.id === providerId)
    // Reset model when provider changes; prefer default_model
    updateDraft({
      ...draft,
      provider_id: providerId,
      model: provider?.default_model || (provider?.models?.[0]) || '',
    })
  }

  const handleModelChange = (e) => {
    updateDraft({ ...draft, model: e.target.value })
  }

  // ── Session-scoped provider picker (ManageProvidersModal in read-only mode) ──
  // Picking a provider for THIS session reuses the existing session mechanism:
  // the same draft.provider_id / draft.model fields handleProviderChange writes,
  // applied through the existing apply_config command (precedent: the tool
  // toggles in SessionSidebar). It can never mutate provider profiles —
  // save_provider / delete_provider belong to Global management.
  const handleSelectProvider = (provider) => {
    if (!provider || !provider.id) return
    const next = {
      ...draft,
      provider_id: provider.id,
      model: provider.default_model || (provider.models?.[0]) || '',
    }
    updateDraft(next)
    // Same defensive strip as handleApply: the payload never carries permissions.
    const { session_permissions, ...configPayload } = next
    sendCommand('apply_config', { config: configPayload })
  }

  // Store-wide default provider: POST /api/providers/{id}/activate. Returns
  // false when the backend refused so the modal can surface the failure instead
  // of silently swallowing it.
  const handleSetProviderDefault = async (providerId) => {
    const result = await activateProvider(providerId)
    if (!result) return false
    // Activation changes no provider data, so the backend announces nothing;
    // re-request the list, whose reply carries the sibling `active_profile_id`
    // that seeds the store's default marker (and thus this modal's badge).
    sendCommand('get_providers')
    return true
  }

  // ── Permissions tab: raw-map edits (tab-local state only) ──────────
  const handlePermissionChange = (key, value) => {
    if (!sessionPerms) return; // display-only fallback (no session REST source)
    if (!permissionDefaultsHydrated) return; // defaults unknown: fail closed
    setSessionPerms({ ...sessionPerms, raw: { ...(sessionPerms.raw ?? {}), [key]: value } });
  }

  // ── Shared session-permissions save (single fetch path) ──
  // PUTs the given raw map (the endpoint is a FULL REPLACE), then adopts the
  // echoed effective/resolved_at without overwriting the tab's raw edits — the
  // user may have edited the tab again while the PUT was in flight, and those
  // newer edits must survive (stay dirty until the next save) instead of being
  // silently swallowed by echo adoption. Used by Apply AND the host_bash quick
  // action, so the fetch/error-decoding lives here only.
  const putSessionPermissions = async (rawMap) => {
    // Fail closed: while the defaults mirror is {} the panel does not know a
    // grain's value, so it must not write one either -- a PUT built on the
    // browser's first-option fallback would grant the most permissive level
    // nobody chose.  This is the single write path, so every caller is covered.
    if (!permissionDefaultsHydrated) {
      throw new Error('Permission defaults are still loading')
    }
    // PUT only canonical session-permission keys — the backend schema rejects
    // any other key (legacy system/execution or gate grains).
    const payload = canonicalPermKeySubset(rawMap)
    const res = await fetch(apiUrl(`/api/session/${encodeURIComponent(sessionId)}/permissions`), {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
    if (!res.ok) {
      let message = `HTTP ${res.status}`
      try {
        const errData = await res.json()
        if (errData?.detail?.errors?.length) message = errData.detail.errors.join('; ')
        else if (typeof errData?.detail === 'string') message = errData.detail
        else if (errData?.detail) message = JSON.stringify(errData.detail)
      } catch { /* non-JSON error body */ }
      throw new Error(message)
    }
    const data = await res.json()
    // Applied baseline = exactly what we PUT (canonical values the backend
    // persists unchanged).
    setSessionPerms((prev) => ({
      ...prev,
      effective: data && typeof data.effective === 'object' && data.effective !== null ? data.effective : (prev?.effective ?? null),
      resolved_at: data?.resolved_at ?? null,
    }))
    setLastAppliedRaw(payload)
    // Same single writer as the frame/GET path: the PUT echo is authoritative
    // for the enforced profile, so push it into the store too.
    useStore.getState().receivePermissionsChanged(sessionId, {
      permissions: data && typeof data.effective === 'object' && data.effective !== null ? data.effective : null,
      raw: data?.raw ?? payload,
      resolved_at: data?.resolved_at ?? null,
      // Same TOP-LEVEL sibling as the GET echo and the permissions_changed
      // frame: the PUT response carries the recomputed host_bash_state, so
      // forward it. `?? undefined` keeps an absent key absent -> the store
      // keeps the state it already knows; a present key wins.
      host_bash_state: data?.host_bash_state ?? undefined,
    })
    // The sidecar is now exactly what we PUT (full replace): keep the
    // tab-switch reset baseline in sync so returning to the tab shows this.
    persistedRawRef.current = { ...(persistedRawRef.current ?? {}), ...payload }
    return data
  }

  // ── Quick action: grant host_bash 'allow' to THIS session ──
  // Session-sidecar write through the shared helper above, MERGED into the
  // session's current grants so no other capability is ever dropped.
  const [grantHostBashError, setGrantHostBashError] = useState(null)
  const handleGrantHostBash = async () => {
    if (!sessionId || !sessionPerms) return
    setGrantHostBashError(null)
    try {
      await putSessionPermissions({ ...(sessionPerms.raw ?? {}), host_bash: 'allow' })
      // Adopt the grant into the tab's raw map too: the PUT is a full replace,
      // so the merged map IS now the stored sidecar — the select and the dirty
      // baseline must agree with it.
      setSessionPerms((prev) => ({
        ...prev,
        raw: { ...(prev?.raw ?? {}), host_bash: 'allow' },
      }))
    } catch (err) {
      setGrantHostBashError(`Failed to save permissions: ${err.message}`)
    }
  }

  // ── Addendum (W1.5) ────────────────────────────────────────────────
  // The operator's addendum is session state reached over its own REST
  // surface (GET/POST/DELETE /api/session/{id}/addendum), never through the
  // config draft or apply_config: the write boundary owns the budget verdict
  // (refuse, never truncate), so the panel only mirrors what the server
  // returns. ONE read paints this section: GET .../addendum/effective returns
  // the entry set AND the block the next query carries, resolved once by the
  // one resolver, so the list and the preview below cannot disagree. A second
  // list request would be a second resolution of the same state, and the two
  // would eventually answer differently.
  const [addendumState, setAddendumState] = useState({ entries: [], total_chars: 0, budget_chars: null, max_entries: null })
  const [addendumText, setAddendumText] = useState('')
  const [addendumBusy, setAddendumBusy] = useState(false)
  const [addendumRefusal, setAddendumRefusal] = useState(null)  // { reason, message } | null — the 409 channel
  const [addendumError, setAddendumError] = useState(null)      // every other non-2xx
  const [confirmClearAddendum, setConfirmClearAddendum] = useState(false)
  // The ONE read of this section (GET /addendum/effective): the block the NEXT
  // turn actually receives -- rendered by the same resolver a turn uses -- and
  // the entry set it was rendered from. `addendumState` below is populated from
  // THIS payload, never from a list request of its own.
  const [addendumEffective, setAddendumEffective] = useState(null)
  // Bumped after every accepted mutation to re-fetch the preview: the REST write
  // lands in the session STORE (not in a running agent's in-memory Session), so
  // the preview is the only place the resolved block is visible.
  const [addendumEpoch, setAddendumEpoch] = useState(0)
  // Per-entry editing: PATCH/DELETE target ONE entry, so they carry their own
  // busy flag and text buffer — the append composer must stay usable meanwhile.
  const [editingAddendumId, setEditingAddendumId] = useState(null)
  const [addendumEditText, setAddendumEditText] = useState('')
  const [addendumEntryBusy, setAddendumEntryBusy] = useState(false)

  // Adopt the read payload into the rendered state without inventing numbers: a
  // field the payload does not carry keeps its previous value (a partial answer
  // must not silently zero the budget or blank the list).
  const adoptAddendum = (data) => {
    setAddendumState((prev) => ({
      entries: Array.isArray(data?.entries) ? data.entries : prev.entries,
      total_chars: typeof data?.total_chars === 'number' ? data.total_chars : prev.total_chars,
      budget_chars: typeof data?.budget_chars === 'number' ? data.budget_chars : prev.budget_chars,
      max_entries: typeof data?.max_entries === 'number' ? data.max_entries : prev.max_entries,
    }))
  }

  const addendumUrl = () => apiUrl(`/api/session/${encodeURIComponent(sessionId)}/addendum`)
  const addendumEntryUrl = (entryId) =>
    apiUrl(`/api/session/${encodeURIComponent(sessionId)}/addendum/entries/${encodeURIComponent(entryId)}`)

  // A new session starts from nothing: never show the previous session's
  // entries (or its refusal banner) while the read below is in flight. The read
  // itself lives in ONE place, the effective-block effect, so the list and the
  // preview can never come from two different resolutions.
  useEffect(() => {
    setAddendumError(null)
    setAddendumRefusal(null)
    setConfirmClearAddendum(false)
    setEditingAddendumId(null)
    setAddendumEditText('')
    setAddendumState({ entries: [], total_chars: 0, budget_chars: null, max_entries: null })
  }, [sessionId])

  // THE read of the addendum section, and the only one. The backend resolves the
  // session ONCE and answers with both the entry set and the block the NEXT turn
  // receives, rendered by the same resolver a turn uses -- so the list and the
  // preview are two views of one payload instead of two answers that can drift.
  // Refetched after every write (`addendumEpoch`), because a REST write lands in
  // the session store and this read is the authority on the resulting state, but
  // only while the addendum is actually on screen.
  useEffect(() => {
    let cancelled = false
    if (!sessionId || activeTab !== 'live_view') {
      setAddendumEffective(null)
      return () => { cancelled = true }
    }
    setAddendumError(null)
    fetch(apiUrl(`/api/session/${encodeURIComponent(sessionId)}/addendum/effective`))
      .then(async (res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`)
        const data = await res.json()
        if (cancelled) return
        // Only a payload that actually carries a rendered block becomes the
        // preview: a partial answer must neither fabricate nor clear one.
        setAddendumEffective(typeof data?.rendered_block === 'string' ? data : null)
        // ...and the list is adopted from that same payload, which is what makes
        // "the rows you see" and "the block you see" the same resolution.
        adoptAddendum(data)
      })
      .catch((err) => {
        if (cancelled) return
        setAddendumEffective(null)
        setAddendumError(`Failed to load addendum: ${err?.message || err}`)
      })
    return () => { cancelled = true }
  }, [sessionId, activeTab, addendumEpoch])

  // Append one entry. `text` is sent exactly as typed — the boundary measures
  // it, so trimming here would misreport the budget.
  const handleAddendumSubmit = async (e) => {
    e?.preventDefault?.()
    if (!sessionId || addendumBusy) return
    const text = addendumText
    setAddendumBusy(true)
    setAddendumRefusal(null)
    setAddendumError(null)
    try {
      const res = await fetch(addendumUrl(), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text }),
      })
      const data = await res.json().catch(() => null)
      if (res.status === 409) {
        // Refusal channel: the write boundary dropped the entry and persisted
        // nothing, so the stored set is unchanged. Keep the typed text so it can
        // be edited down; render the boundary's own sentence verbatim.
        setAddendumRefusal({
          reason: data?.reason ?? 'refused',
          message: data?.message ?? 'addendum write refused',
        })
        // Nothing was persisted, so the set is unchanged -- but the list is
        // re-read from the authority rather than patched from a response body:
        // one renderer, one resolution.
        setAddendumEpoch((n) => n + 1)
        return
      }
      if (!res.ok || data?.status !== 'accepted') {
        setAddendumError(`Failed to add entry: HTTP ${res.status}`)
        return
      }
      // Persisted, not pushed: the REST write lands in the session STORE
      // (FileSystemSessionStore.load_session() returns a fresh deserialised
      // Session), so a running Agent's in-memory Session keeps its old addendum
      // and this entry reaches a turn only once that agent loaded/updated its
      // session from disk. Hence the store echo here is UI coherence, not
      // delivery to the model.
      // mode:'replace' — the response carries the authoritative FULL set, and
      // only replace can retract entries (a refusal or a removal otherwise
      // leaves stale rows in the store slice).
      useStore.getState().receiveAddendumUpdated(sessionId, { entries: data.entries }, { mode: 'replace' })
      setAddendumEpoch((n) => n + 1)
      setAddendumText('')
    } catch (err) {
      setAddendumError(`Failed to add entry: ${err?.message || err}`)
    } finally {
      setAddendumBusy(false)
    }
  }

  // Clear every entry (two-step: this is the CONFIRMED half).
  const handleAddendumClear = async () => {
    if (!sessionId || addendumBusy) return
    setConfirmClearAddendum(false)
    setAddendumBusy(true)
    setAddendumRefusal(null)
    setAddendumError(null)
    try {
      const res = await fetch(addendumUrl(), { method: 'DELETE' })
      const data = await res.json().catch(() => null)
      if (!res.ok || data?.status !== 'cleared') {
        setAddendumError(`Failed to clear addendum: HTTP ${res.status}`)
        return
      }
      // Same echo as the write, but this one MUST be replace: the point of a
      // clear is that the set becomes empty, which a merge-by-id echo cannot
      // represent.
      useStore.getState().receiveAddendumUpdated(sessionId, { entries: data.entries ?? [] }, { mode: 'replace' })
      setAddendumEpoch((n) => n + 1)
    } catch (err) {
      setAddendumError(`Failed to clear addendum: ${err?.message || err}`)
    } finally {
      setAddendumBusy(false)
    }
  }

  // Edit ONE entry in place (PATCH). The boundary re-validates the whole set, so
  // an edit can be refused on budget exactly like an append — same 409 channel,
  // same "nothing was persisted" semantics, and the typed text is kept.
  const handleAddendumEntryUpdate = async (entryId) => {
    if (!sessionId || addendumEntryBusy) return
    const text = addendumEditText
    setAddendumEntryBusy(true)
    setAddendumRefusal(null)
    setAddendumError(null)
    try {
      const res = await fetch(addendumEntryUrl(entryId), {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text }),
      })
      const data = await res.json().catch(() => null)
      if (res.status === 409) {
        setAddendumRefusal({
          reason: data?.reason ?? 'refused',
          message: data?.message ?? 'addendum write refused',
        })
        // Nothing was persisted, so the set is unchanged -- but the list is
        // re-read from the authority rather than patched from a response body:
        // one renderer, one resolution.
        setAddendumEpoch((n) => n + 1)
        return
      }
      if (res.status === 404 || data?.status === 'not_found') {
        // The entry went away underneath us (another client cleared it). Report
        // it and re-fetch so the list reconciles instead of keeping a ghost row.
        setAddendumError(`Failed to update entry: ${data?.message ?? `HTTP ${res.status}`}`)
        setAddendumEpoch((n) => n + 1)
        return
      }
      if (!res.ok || data?.status !== 'updated') {
        setAddendumError(`Failed to update entry: HTTP ${res.status}`)
        return
      }
      // Same authoritative-set echo as the append: the PATCH response carries
      // the full resulting set.
      useStore.getState().receiveAddendumUpdated(sessionId, { entries: data.entries }, { mode: 'replace' })
      setAddendumEpoch((n) => n + 1)
      setEditingAddendumId(null)
      setAddendumEditText('')
    } catch (err) {
      setAddendumError(`Failed to update entry: ${err?.message || err}`)
    } finally {
      setAddendumEntryBusy(false)
    }
  }

  // Remove one entry (DELETE /addendum/entries/{id}). The response carries the
  // resulting set plus `removed_id`, so the list is re-derived from the server
  // rather than filtered locally.
  const handleAddendumEntryRemove = async (entryId) => {
    if (!sessionId || addendumEntryBusy) return
    setAddendumEntryBusy(true)
    setAddendumRefusal(null)
    setAddendumError(null)
    try {
      const res = await fetch(addendumEntryUrl(entryId), { method: 'DELETE' })
      const data = await res.json().catch(() => null)
      if (res.status === 409) {
        setAddendumRefusal({
          reason: data?.reason ?? 'refused',
          message: data?.message ?? 'addendum write refused',
        })
        // Nothing was persisted, so the set is unchanged -- but the list is
        // re-read from the authority rather than patched from a response body:
        // one renderer, one resolution.
        setAddendumEpoch((n) => n + 1)
        return
      }
      if (res.status === 404 || data?.status === 'not_found') {
        setAddendumError(`Failed to remove entry: ${data?.message ?? `HTTP ${res.status}`}`)
        setAddendumEpoch((n) => n + 1)
        return
      }
      if (!res.ok || data?.status !== 'removed') {
        setAddendumError(`Failed to remove entry: HTTP ${res.status}`)
        return
      }
      // A removal is exactly the case a merge-by-id echo cannot represent.
      useStore.getState().receiveAddendumUpdated(sessionId, { entries: data.entries ?? [] }, { mode: 'replace' })
      setAddendumEpoch((n) => n + 1)
      if (editingAddendumId === entryId) {
        setEditingAddendumId(null)
        setAddendumEditText('')
      }
    } catch (err) {
      setAddendumError(`Failed to remove entry: ${err?.message || err}`)
    } finally {
      setAddendumEntryBusy(false)
    }
  }

  // ── Apply: PUT permissions first (when a session REST source is loaded),
  // then apply_config for the rest of the draft (never carrying permissions).
  const handleApply = async () => {
    setIsApplying(true);
    setApplyError(null);
    setProviderVersion(0);

    // Permission edits are persisted by the REST PUT below — immediate and
    // independent of the WebSocket apply_config pipeline (which may be queued
    // while the controller is busy).  When the ONLY pending change is the
    // permissions tab, finish right after the PUT and skip apply_config so the
    // save is never deferred behind the busy-queue ('Queued — applying…').
    const permissionsOnlyApply = Boolean(sessionPerms) && permsDirty && !isDirty && providerVersion === 0;

    // Only a PENDING permission edit may write the session sidecar. A
    // config-only Apply (temperature, max_turns, model, provider, ...) must
    // never touch PUT /api/session/{id}/permissions: that write is what tells
    // the live agent "Your permissions have been updated" (backend
    // _notify_permissions_changed), so firing it on a config change reports a
    // permission change that never happened.
    if (sessionId && sessionPerms && permsDirty) {
      try {
        await putSessionPermissions(sessionPerms.raw ?? {})
      } catch (err) {
        // PUT failed: surface the error, re-enable Apply, DO NOT touch apply_config.
        setIsApplying(false);
        setApplyError(`Failed to save permissions: ${err.message}`);
        return;
      }
    }

    if (permissionsOnlyApply) {
      // The PUT already applied the permission edits and refreshed
      // lastAppliedRaw (clearing permsDirty).  Nothing config-level changed, so
      // there is nothing to queue behind the controller — re-enable Apply now.
      setIsApplying(false);
      return;
    }

    // Strip session_permissions defensively (stale store drafts may still hold
    // the legacy key); the apply_config payload must never carry permissions.
    const { session_permissions, ...configPayload } = draft;
    sendCommand('apply_config', { config: configPayload });
  }

  // ── Load prompt from library and switch to system_prompt tab ──
  const handleLoadPromptFromLibrary = useCallback(async (promptName) => {
    if (!promptName) return;
    try {
      const res = await fetch(apiUrl(`/api/prompts/${promptName}`));
      if (!res.ok) return;
      const text = await res.text();
      const base = useStore.getState().sessionDrafts[sessionId] ?? getSafeDraft(config);
      if (sessionId) setSessionDraft(sessionId, { ...base, system_prompt: text });
      else setLocalDraft({ ...base, system_prompt: text });
      setActiveTab('system_prompt');
    } catch (e) {
      // silent
    }
  }, [sessionId, config]);

  if (!config) {
    return (
      <div style={{ padding: '1rem', fontFamily: 'sans-serif', background: '#313244', color: '#cdd6f4', width: panelWidth || 280, minWidth: 200, maxWidth: 500, flexShrink: 0, overflowY: 'auto', height: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        Loading config...
      </div>
    );
  }

  const tabStyle = (tab) => ({
    background: activeTab === tab ? '#45475a' : 'transparent',
    color: activeTab === tab ? '#cdd6f4' : '#6c7086',
    border: 'none',
    borderRadius: '4px',
    padding: '0.3rem 0.6rem',
    cursor: 'pointer',
    fontWeight: activeTab === tab ? 600 : 400,
    fontSize: '0.8rem',
  });

  const inputStyle = {
    width: '100%',
    marginTop: '0.25rem',
    background: '#1e1e2e',
    color: '#cdd6f4',
    border: '1px solid #45475a',
    borderRadius: '4px',
    padding: '0.3rem',
    boxSizing: 'border-box',
  };

  const labelStyle = {
    display: 'block',
    marginBottom: '0.25rem',
    fontSize: '0.85rem',
    color: '#a6adc8',
  };

  // Fallback: use config?.mode when the mode prop is null (e.g. on session load)
  const effectiveMode = mode || config?.mode || null;

  const TAB_KEYS = ['live_view', 'permissions', 'system_prompt', 'general', 'model', 'tools', 'container', 'advanced'];
  const TAB_LABELS = { live_view: 'Live View', permissions: 'Permissions', system_prompt: 'Prompt', general: 'General', model: 'Model', tools: 'Tools', container: 'Container', advanced: 'Advanced' };

  const modeBadge = effectiveMode === 'agent' ? 'Agent' : effectiveMode === 'engineer' ? 'Engineer' : effectiveMode === 'custom' ? 'Custom' : null
  const modeBadgeColor = effectiveMode === 'agent' ? '#89b4fa' : effectiveMode === 'engineer' ? '#a6e3a1' : effectiveMode === 'custom' ? '#f9e2af' : '#6c7086'

  return (
    <div style={{ padding: '1rem', fontFamily: 'sans-serif', background: '#313244', color: '#cdd6f4', width: panelWidth || 280, minWidth: 200, maxWidth: 500, flexShrink: 0, overflowY: 'auto', height: '100%' }}>
      {/* Mode badge */}
      {modeBadge && (
        <div style={{
          display: 'inline-flex',
          alignItems: 'center',
          gap: '0.3rem',
          marginBottom: '0.5rem',
          padding: '0.2rem 0.5rem',
          borderRadius: '4px',
          background: modeBadgeColor + '22',
          border: `1px solid ${modeBadgeColor}`,
          color: modeBadgeColor,
          fontSize: '0.78rem',
          fontWeight: 600,
        }}>
          {modeBadge}
        </div>
      )}
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '0.75rem' }}>
        <h3 style={{ margin: 0 }}>Session Panel</h3>
        <div style={{ display: 'flex', gap: '0.5rem' }}>
          <button
            className="btn btn-accent"
            style={{ fontSize: '0.8rem', padding: '0.25rem 0.75rem' }}
            onClick={() => {
              // Save-as-Default never carries session_permissions (disk-pure split).
              const { session_permissions, ...defaultsPayload } = draft;
              sendCommand('set_default_config', { config: defaultsPayload });
              setDefaultSaved('pending');
            }}
          >
            {defaultSaved === 'pending' ? 'Saving…' : defaultSaved === 'error' ? '✗ Save failed' : defaultSaved === true ? '✓ Default saved!' : 'Save as Default'}
          </button>
          <button
            className="btn"
            style={{ fontSize: '0.8rem', padding: '0.25rem 0.75rem', color: '#f38ba8', borderColor: '#f38ba8' }}
            onClick={() => setConfirmReset(true)}
          >
            Reset
          </button>
        </div>
      </div>
      {notice && (
        <p
          role={notice.kind === 'alert' ? 'alert' : 'status'}
          style={{ margin: '0.5rem 0 0 0', fontSize: '0.85rem', color: notice.kind === 'alert' ? '#f38ba8' : '#a6e3a1' }}
        >
          {notice.text}
        </p>
      )}
      {confirmReset && (
        <div
          role="alertdialog"
          aria-label="Confirm config reset"
          style={{ margin: '0.5rem 0 0 0', padding: '0.6rem 0.75rem', border: '1px solid #f38ba8', borderRadius: '4px', background: '#f38ba811' }}
        >
          <p style={{ margin: '0 0 0.5rem 0', fontSize: '0.85rem', color: '#f38ba8' }}>
            Reset config to factory defaults? This deletes your custom system prompt and global config, and cannot be undone.
          </p>
          <div style={{ display: 'flex', gap: '0.5rem' }}>
            <button
              className="btn"
              style={{ fontSize: '0.8rem', padding: '0.25rem 0.75rem', color: '#f38ba8', borderColor: '#f38ba8' }}
              onClick={async () => {
                // Destructive: POST once. The reset is global, but carry the
                // scope it is applied in (workspace_id + session_id) whenever we
                // know it, so the backend does not have to guess the session's
                // workspace from the session id alone. Absent keys are omitted,
                // which keeps the historical body shape exactly.
                setConfirmReset(false);
                const body = {
                  ...(workspaceId ? { workspace_id: workspaceId } : {}),
                  ...(sessionId ? { session_id: sessionId } : {}),
                };
                try {
                  const res = await fetch(apiUrl('/api/config/reset'), {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(body),
                  });
                  if (!res.ok) {
                    setNotice({ kind: 'alert', text: `Reset failed: HTTP ${res.status}` });
                    return;
                  }
                  setNotice({ kind: 'status', text: 'Config reset to factory defaults' });
                } catch (err) {
                  setNotice({ kind: 'alert', text: `Reset failed: ${err?.message || err}` });
                }
              }}
            >
              Confirm reset
            </button>
            <button
              className="btn"
              style={{ fontSize: '0.8rem', padding: '0.25rem 0.75rem' }}
              onClick={() => setConfirmReset(false)}
            >
              Cancel
            </button>
          </div>
        </div>
      )}

      {/* Tab bar */}
      <div style={{ display: 'flex', gap: '0.25rem', marginBottom: '1rem', borderBottom: '1px solid #45475a', paddingBottom: '0.5rem' }}>
        {TAB_KEYS.map((tab) => (
          <button key={tab} onClick={() => setActiveTab(tab)} style={tabStyle(tab)}>
            {TAB_LABELS[tab]}
          </button>
        ))}
      </div>

      {/* ── Live View Tab ── */}
      {activeTab === 'live_view' && (
        <div>
          {/* ── Workspace Path (read-only) ── */}
          <div style={{ marginBottom: '1rem' }}>
            <label style={labelStyle}>
              <strong>Workspace Path</strong>
            </label>
            <div style={{
              marginTop: '0.3rem',
              padding: '0.4rem 0.6rem',
              background: '#1e1e2e',
              borderRadius: '4px',
              color: '#cdd6f4',
              fontSize: '0.85rem',
              fontFamily: 'monospace',
              wordBreak: 'break-all',
            }}>
              {resolvedWorkspacePath
                ? resolvedWorkspacePath
                : <span style={{ color: '#f38ba8', fontWeight: 'bold' }}>⚠️ No workspace — session is unbound. Set a workspace.</span>}
            </div>
          </div>

          <SessionWorkspaceTab workspaceId={workspaceId} sessionId={sessionId} selectedWorker={selectedWorker} onSelectWorker={onSelectWorker} isActive={isActive} effectivePermissions={enforcedPermissions} />

          {/* ── Addendum (W1.5) ── */}
          <div style={{ marginTop: '1rem', borderTop: '1px solid #45475a', paddingTop: '0.75rem' }}>
            <label style={labelStyle}><strong>Addendum</strong></label>
            {/* Every control below writes through to the session store on its own:
                there is no draft state here and therefore nothing for the panel's
                Apply button to apply. Saying so explicitly keeps the (correctly)
                grey Apply button from reading as a pending save. */}
            <div
              data-testid="addendum-persist-note"
              style={{ margin: '0.15rem 0 0.35rem 0', fontSize: '0.72rem', color: '#6c7086', fontStyle: 'italic' }}
            >
              Saved immediately — no Apply needed. Each add, edit or removal is
              included in the system prompt of your next message.
            </div>
            <div
              data-testid="addendum-totals"
              style={{ margin: '0.25rem 0 0.5rem 0', fontSize: '0.75rem', color: '#a6adc8' }}
            >
              {`${addendumState.total_chars} / ${addendumState.budget_chars ?? '—'} chars · ${addendumState.entries.length} / ${addendumState.max_entries ?? '—'} entries`}
            </div>

            {addendumRefusal && (
              <div
                role="alert"
                data-testid="addendum-refusal"
                style={{ margin: '0 0 0.5rem 0', padding: '0.4rem 0.6rem', border: '1px solid #f38ba8', borderRadius: '4px', background: '#f38ba811', color: '#f38ba8', fontSize: '0.78rem' }}
              >
                <div>{addendumRefusal.message}</div>
                <div style={{ opacity: 0.75, fontSize: '0.72rem' }}>{addendumRefusal.reason}</div>
              </div>
            )}
            {addendumError && (
              <div data-testid="addendum-error" style={{ color: '#f38ba8', fontSize: '0.75rem', marginBottom: '0.5rem' }}>
                {addendumError}
              </div>
            )}

            {addendumState.entries.length === 0 ? (
              <p style={{ color: '#6c7086', fontSize: '0.8rem', fontStyle: 'italic', margin: '0 0 0.5rem 0' }}>
                No addendum entries.
              </p>
            ) : (
              <ul data-testid="addendum-list" style={{ listStyle: 'none', margin: '0 0 0.5rem 0', padding: 0 }}>
                {addendumState.entries.map((entry) => (
                  <li
                    key={entry.id}
                    data-testid={`addendum-entry-${entry.id}`}
                    style={{ marginBottom: '0.4rem', padding: '0.4rem 0.6rem', background: '#1e1e2e', border: '1px solid #45475a', borderRadius: '4px', fontSize: '0.78rem' }}
                  >
                    <div style={{ display: 'flex', justifyContent: 'space-between', gap: '0.5rem', fontSize: '0.7rem', color: '#6c7086' }}>
                      <span>{entry.id}</span>
                      <span>{(entry.text || '').length} chars</span>
                    </div>
                    <div
                      title={entry.text}
                      style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word', display: '-webkit-box', WebkitLineClamp: 3, WebkitBoxOrient: 'vertical', overflow: 'hidden' }}
                    >
                      {entry.text}
                    </div>
                    <div style={{ marginTop: '0.2rem', fontSize: '0.7rem', color: '#6c7086' }}>
                      {`${entry.ts} · ${entry.source}${entry.pinned ? ' · pinned' : ''}`}
                    </div>
                    {/* Per-entry controls. Both act on ONE entry and both adopt
                        the resulting set the server returns. */}
                    {editingAddendumId === entry.id ? (
                      <div style={{ marginTop: '0.3rem' }}>
                        <textarea
                          aria-label={`Edit addendum entry ${entry.id}`}
                          value={addendumEditText}
                          onChange={(e) => setAddendumEditText(e.target.value)}
                          rows={3}
                          style={{ ...inputStyle, resize: 'vertical' }}
                        />
                        <div style={{ display: 'flex', gap: '0.5rem', marginTop: '0.3rem' }}>
                          <button
                            type="button"
                            className="btn btn-accent"
                            disabled={addendumEntryBusy}
                            onClick={() => handleAddendumEntryUpdate(entry.id)}
                            style={{ fontSize: '0.75rem', padding: '0.2rem 0.6rem' }}
                          >
                            Save entry
                          </button>
                          <button
                            type="button"
                            className="btn"
                            disabled={addendumEntryBusy}
                            onClick={() => { setEditingAddendumId(null); setAddendumEditText('') }}
                            style={{ fontSize: '0.75rem', padding: '0.2rem 0.6rem' }}
                          >
                            Cancel edit
                          </button>
                        </div>
                      </div>
                    ) : (
                      <div style={{ display: 'flex', gap: '0.5rem', marginTop: '0.3rem' }}>
                        <button
                          type="button"
                          className="btn"
                          disabled={addendumEntryBusy}
                          onClick={() => { setEditingAddendumId(entry.id); setAddendumEditText(entry.text || '') }}
                          style={{ fontSize: '0.75rem', padding: '0.2rem 0.6rem' }}
                        >
                          Edit
                        </button>
                        <button
                          type="button"
                          className="btn"
                          disabled={addendumEntryBusy}
                          onClick={() => handleAddendumEntryRemove(entry.id)}
                          style={{ fontSize: '0.75rem', padding: '0.2rem 0.6rem' }}
                        >
                          Remove
                        </button>
                      </div>
                    )}
                  </li>
                ))}
              </ul>
            )}

            <form onSubmit={handleAddendumSubmit}>
              <textarea
                aria-label="Addendum entry text"
                value={addendumText}
                onChange={(e) => setAddendumText(e.target.value)}
                rows={3}
                style={{ ...inputStyle, resize: 'vertical' }}
              />
              <div style={{ display: 'flex', gap: '0.5rem', marginTop: '0.4rem' }}>
                <button
                  type="submit"
                  className="btn btn-accent"
                  disabled={addendumBusy || !sessionId}
                  style={{ fontSize: '0.8rem', padding: '0.25rem 0.75rem' }}
                >
                  {addendumBusy ? 'Saving…' : 'Add entry'}
                </button>
                {confirmClearAddendum ? (
                  <>
                    <button
                      type="button"
                      className="btn"
                      disabled={addendumBusy}
                      onClick={handleAddendumClear}
                      style={{ fontSize: '0.8rem', padding: '0.25rem 0.75rem', color: '#f38ba8', borderColor: '#f38ba8' }}
                    >
                      Confirm clear
                    </button>
                    <button
                      type="button"
                      className="btn"
                      onClick={() => setConfirmClearAddendum(false)}
                      style={{ fontSize: '0.8rem', padding: '0.25rem 0.75rem' }}
                    >
                      Cancel
                    </button>
                  </>
                ) : (
                  <button
                    type="button"
                    className="btn"
                    disabled={addendumBusy || addendumState.entries.length === 0}
                    onClick={() => setConfirmClearAddendum(true)}
                    style={{ fontSize: '0.8rem', padding: '0.25rem 0.75rem' }}
                  >
                    Clear all
                  </button>
                )}
              </div>
            </form>

            {/* What the NEXT turn receives, rendered by the turn's own resolver:
                the panel never re-derives the framing, so the operator sees the
                exact block (or the absence of one) the model will get. */}
            <div style={{ marginTop: '0.75rem', borderTop: '1px solid #45475a', paddingTop: '0.5rem' }}>
              <label style={labelStyle}><strong>Effective block (next query)</strong></label>
              {/* "next query" is the resolver's term; the meta line below spells
                  out in operator terms when this block is actually sent. */}
              {addendumEffective && (
                <>
                  <div data-testid="addendum-effective-meta" style={{ margin: '0.25rem 0', fontSize: '0.7rem', color: '#6c7086' }}>
                    {`${addendumEffective.block_chars ?? 0} chars · ${addendumAppliedLabel(addendumEffective.applied)} · resolved via ${addendumEffective.resolved_via ?? 'store'} · ${(addendumEffective.entries || []).length} / ${addendumEffective.max_entries ?? '—'} entries`}
                  </div>
                  {addendumEffective.diagnostics && (
                    <div data-testid="addendum-effective-diagnostics" style={{ margin: '0 0 0.25rem 0', fontSize: '0.7rem', color: '#6c7086' }}>
                      {`live bridges: ${addendumEffective.diagnostics.live_bridges ?? 0} · agent-bearing: ${addendumEffective.diagnostics.agent_bearing_bridges ?? 0} · same session object: ${addendumEffective.diagnostics.same_object ? 'yes' : 'no'}`}
                    </div>
                  )}
                  <pre
                    data-testid="addendum-effective-block"
                    style={{ margin: 0, padding: '0.4rem 0.6rem', background: '#1e1e2e', border: '1px solid #45475a', borderRadius: '4px', color: '#cdd6f4', fontSize: '0.75rem', whiteSpace: 'pre-wrap', wordBreak: 'break-word', maxHeight: '12rem', overflow: 'auto' }}
                  >
                    {addendumEffective.rendered_block}
                  </pre>
                </>
              )}
            </div>
          </div>
        </div>
      )}

      {/* ── General Tab ──────────────────────────────────────────────── */}
      {activeTab === 'general' && (
        <div>


          <div style={{ marginBottom: '1rem' }}>
            <label style={labelStyle}>
              <strong>Temperature:</strong> {draft.temperature}
              <ConfigTierBadge field="temperature" tiers={configTiers} />
            </label>
            <input
              type="range" min="0" max="2" step="0.1"
              value={draft.temperature}
              onChange={(e) => updateDraft({ ...draft, temperature: parseFloat(e.target.value) })}
              style={{ width: '100%' }}
            />
          </div>

          <div style={{ marginBottom: '1rem' }}>
            <label style={labelStyle}>
              <strong>Max Turns</strong>
              <ConfigTierBadge field="max_turns" tiers={configTiers} />
            </label>
            <input
              type="number" min="1" max="150"
              value={draft.max_turns}
              onChange={(e) => updateDraft({ ...draft, max_turns: parseInt(e.target.value, 10) || 1 })}
              style={inputStyle}
            />
          </div>



          <div style={{ marginBottom: '1rem' }}>
            <label style={labelStyle}>
              <strong>Critical Threshold</strong>{' '}
              <span style={{ color: '#6c7086', fontSize: '0.75rem' }}>(tokens)</span>
              <ConfigTierBadge field="token_monitor_critical_threshold" tiers={configTiers} />
            </label>
            <input
              type="number" min="0"
              value={draft.token_monitor_critical_threshold ?? ''}
              placeholder="default 80000"
              onChange={(e) => {
                // Edit ONLY the critical value. The warning threshold is its own
                // field (backend default 65000: 15000 below the critical
                // threshold) and must never be recomputed from this one by
                // subtraction.
                const raw = e.target.value;
                const parsed = parseInt(raw, 10);
                updateDraft({
                  ...draft,
                  token_monitor_critical_threshold: raw === '' || Number.isNaN(parsed) ? null : parsed,
                });
              }}
              style={inputStyle}
            />
            <div data-testid="warning-threshold-hint" style={{ color: '#6c7086', fontSize: '0.75rem', marginTop: '0.25rem' }}>
              Warning threshold:{' '}
              {draft.token_monitor_warning_threshold != null
                ? draft.token_monitor_warning_threshold
                : 'default 65000 (15000 below the critical threshold)'}
            </div>
          </div>
        </div>
      )}

      {/* ── Model Tab ────────────────────────────────────────────────── */}
      {activeTab === 'model' && (
        <div>
          <div style={{ marginBottom: '1rem' }}>
            <label style={labelStyle}>
              <strong>Provider</strong>
              <ConfigTierBadge field="provider_type" tiers={configTiers} />
            </label>
            <select
              value={activeProviderId}
              onChange={handleProviderChange}
              style={inputStyle}
            >
              <option value="" style={{ background: '#1e1e2e', color: '#cdd6f4' }}>-- Select provider --</option>
              {providers.map((p) => (
                <option key={p.id} value={p.id} style={{ background: '#1e1e2e', color: '#cdd6f4' }}>
                  {p.label}
                </option>
              ))}
            </select>
          </div>

          <div style={{ marginBottom: '1rem' }}>
            <label style={labelStyle}>
              <strong>Model</strong>
              <ConfigTierBadge field="model" tiers={configTiers} />
            </label>
            <select
              value={draft.model || ''}
              onChange={handleModelChange}
              disabled={!selectedProvider}
              style={{
                ...inputStyle,
                opacity: selectedProvider ? 1 : 0.5,
              }}
            >
              <option value="" style={{ background: '#1e1e2e', color: '#cdd6f4' }}>-- Select model --</option>
              {availableModels.map((m) => (
                <option key={m} value={m} style={{ background: '#1e1e2e', color: '#cdd6f4' }}>
                  {m}
                </option>
              ))}
            </select>
          </div>

          {/* Manage Providers button */}
          <div style={{ marginTop: '0.75rem' }}>
            <button
              onClick={() => {
                // Pull fresh provider data on EVERY open: the store slice can be
                // stale after a provider was added or edited in Global management.
                sendCommand('get_providers')
                setShowManageProviders(true)
              }}
              style={{
                background: '#45475a',
                color: '#89b4fa',
                border: '1px solid #89b4fa',
                borderRadius: '4px',
                padding: '0.35rem 0.75rem',
                cursor: 'pointer',
                fontSize: '0.8rem',
                fontWeight: 500,
                width: '100%',
              }}
            >⚙ Manage Providers...</button>
          </div>

          {/* Manage Providers Modal */}
          {showManageProviders && (
            <ManageProvidersModal
              providers={providers}
              sendCommand={sendCommand}
              readOnly
              activeProviderId={activeProviderId}
              defaultProviderId={storeDefaultProviderId}
              onSelectProvider={handleSelectProvider}
              onSetDefault={handleSetProviderDefault}
              invalidProfiles={storeInvalidProfiles}
              onClose={() => setShowManageProviders(false)}
              onProviderSaved={() => setProviderVersion(v => v + 1)}
            />
          )}
        </div>
      )}

      {/* ── Tools Tab ────────────────────────────────────────────────── */}
      {activeTab === 'tools' && (
        <div>
          {effectiveMode && effectiveMode !== 'custom' && (
            <div
              data-testid="mode-default-hint-tools"
              style={{ color: '#6c7086', fontSize: '0.75rem', fontStyle: 'italic', marginBottom: '0.75rem' }}
            >
              These are the {effectiveMode === 'agent' ? 'Agent' : 'Engineer'} mode defaults.
              Change them any time — they are saved with this session.
            </div>
          )}
          {/* ── Tool Output Token Limit (above tool checkboxes) ───── */}
          <div style={{ marginBottom: '1rem' }}>
            <label style={labelStyle} htmlFor="tool_output_token_limit">
              <strong>Tool Output Token Limit</strong>
              <ConfigTierBadge field="tool_output_token_limit" tiers={configTiers} />
            </label>
            <input
              id="tool_output_token_limit"
              type="number"
              min="0"
              step="100"
              style={{
                ...inputStyle,
                width: '100%',
                marginTop: '0.3rem',
              }}
              value={draft.tool_output_token_limit ?? 10000}
              onChange={(e) => {
                const val = e.target.value === '' ? null : parseInt(e.target.value, 10);
                updateDraft({ ...draft, tool_output_token_limit: val });
              }}
              placeholder="Default: 10000"
            />
            <small style={{ color: '#6c7086', fontSize: '0.75rem', marginTop: '0.25rem', display: 'block' }}>
              Maximum tokens per tool output. 0 or empty = no limit.
            </small>
          </div>
          <div style={{ borderTop: '1px solid #45475a', paddingTop: '0.75rem' }}>
            {(() => {
              const displayTools = availableTools?.length ? availableTools : allTools;
              return (
                <>
                  <label style={labelStyle}>
                    <strong>Tools ({displayTools.length} total)</strong>
                    <ConfigTierBadge field="enabled_tools" tiers={configTiers} />
                  </label>
                  {displayTools.length > 0 ? (
                    displayTools.map((tool) => {
                      const toolName = typeof tool === 'string' ? tool : tool?.name;
                      const toolConfig = draft.tools?.find(t => t.name === toolName);
                      const enabled = toolConfig ? toolConfig.enabled : false;
                return (
                  <div key={toolName} style={{ marginBottom: '0.35rem' }}>
                    <label style={{ cursor: 'pointer', display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.85rem' }}>
                      <input
                        type="checkbox"
                        checked={enabled}
                        onChange={(e) => {
                          const updatedTools = draft.tools?.map(t =>
                            t.name === toolName ? { ...t, enabled: e.target.checked } : t
                          ) || [];
                          if (!updatedTools.find(t => t.name === toolName)) {
                            updatedTools.push({ name: toolName, enabled: e.target.checked });
                          }
                          updateDraft({ ...draft, tools: updatedTools });
                        }}
                      />
                      {toolName}
                    </label>
                  </div>
                );
              })
            ) : (
              <div style={{ color: '#6c7086', fontSize: '0.8rem', fontStyle: 'italic', padding: '0.5rem 0' }}>
                Loading tool list...
              </div>
            )}
                </>
              );
            })()}
          </div>
        </div>
      )}

      {/* ── Permissions Tab ───────────────────────────────────────────── */}
      {activeTab === 'permissions' && (
        <div>
          {permsLoadError && (
            <div style={{ color: '#f9e2af', fontSize: '0.75rem', fontStyle: 'italic', marginBottom: '0.5rem' }}>
              ⚠ {permsLoadError}
            </div>
          )}
          {/* Fail-closed gate: the defaults mirror is {} until the boot fetch of
              GET /api/permission-defaults resolves.  Until then every grain
              control is disabled (a <select value={undefined}> is uncontrolled
              and paints its FIRST option - the most permissive on each grain),
              so the panel shows no value it cannot back. */}
          <div
            data-testid="perm-two-axis-note"
            style={{ color: '#6c7086', fontSize: '0.75rem', fontStyle: 'italic', marginBottom: '0.5rem' }}
          >
            Each grain has two independent axes: the level says how much it allows,
            and Deny hard-blocks it whatever the level says — Deny never asks first.
          </div>
          {!permissionDefaultsHydrated && (
            <div style={{ color: '#f9e2af', fontSize: '0.75rem', fontStyle: 'italic', marginBottom: '0.5rem' }}>
              Loading permission defaults… controls are disabled until they arrive
            </div>
          )}
          {enforcedPermissions && (
            <div style={{ marginBottom: '0.75rem', padding: '0.4rem 0.6rem', background: '#1e1e2e', border: '1px solid #45475a', borderRadius: '4px', fontSize: '0.75rem', color: '#a6adc8' }}>
              <strong>Effective profile (enforced):</strong>{' '}
              {(() => {
                const e = enforcedPermissions;
                const pairs = [
                  ['git', e.git],
                  ['filesystem', e.filesystem],
                  ['container', e.container],
                  ['network', e.network],
                  ['mcp', e.mcp],
                  ['host_bash', e.host_bash],
                ];
                return pairs
                  .filter(([, v]) => v !== undefined && v !== null)
                  .map(([k, v]) => isDeniedValue(v)
                    ? `${k}: Denied`
                    : entryMapSummary(v)
                      ? `${k} — ${entryMapSummary(v)}`
                      : `${k}: ${typeof v === 'boolean' ? (v ? 'Enabled' : 'Disabled') : permissionOptionLabel(String(grainLevel(v)))}`)
                  .join(' · ');
              })()}
              {enforcedResolvedAt && (
                <span style={{ color: '#6c7086' }}>{' · resolved '}{enforcedResolvedAt}</span>
              )}
            </div>
          )}

          {/* Session resources (list-only) -- rows come ONLY from
              GET /api/session/{id}/resources. Nothing in this block writes:
              it is a read surface beside the editable grain controls. */}
          <div style={{ marginBottom: '1rem' }}>
            <label style={labelStyle}><strong>Session resources (list-only)</strong></label>
            <SessionResourceList sessionId={sessionId} />
          </div>

          <div style={{ marginBottom: '1rem' }}>
            <label style={labelStyle}><strong>Git</strong></label>
            {isEntryMap(permsRaw.git) ? (
              <EntryMapGrantSummary grain="git" value={displayGrant('git')} completed={grantIsCompleted('git')} />
            ) : (
              <>
                <select
                  value={grainLevel(permsRaw.git) ?? CANONICAL_PERMISSION_DEFAULTS.git}
                  onChange={(e) => handlePermissionChange('git', e.target.value)}
                  disabled={!permissionDefaultsHydrated || isDeniedValue(permsRaw.git)}
                  style={inputStyle}
                >
                  {permissionOptionsFor('git', permsRaw.git).map(({ value, notOffered }) => (
                    <option key={value} value={value} disabled={notOffered} style={permissionOptionStyle}>
                      {permissionOptionLabel(value)}{notOffered ? ' (not offered)' : ''}
                    </option>
                  ))}
                </select>
                <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', marginTop: '0.3rem', color: '#cdd6f4', fontSize: '0.8rem' }}>
                  <input
                    type="checkbox"
                    data-testid="perm-deny-git"
                    checked={isDeniedValue(permsRaw.git)}
                    onChange={(e) => handlePermissionChange('git', serializeGrain(grainLevel(permsRaw.git) ?? CANONICAL_PERMISSION_DEFAULTS.git, e.target.checked))}
                    disabled={!permissionDefaultsHydrated}
                  />
                  Deny Git
                </label>
              </>
            )}
            <small style={{ color: '#6c7086', fontSize: '0.75rem', marginTop: '0.25rem', display: 'block' }}>
              Access level for Git operations. "Ask" prompts for approval on each write operation (commit, push, pull, etc.); "Write on feature branches" restricts writes to feature branches.
            </small>
          </div>

          <div style={{ marginBottom: '1rem' }}>
            <label style={labelStyle}><strong>Filesystem</strong></label>
            {isEntryMap(permsRaw.filesystem) ? (
              <EntryMapGrantSummary grain="filesystem" value={displayGrant('filesystem')} completed={grantIsCompleted('filesystem')} />
            ) : (
              <>
                <select
                  value={grainLevel(permsRaw.filesystem) ?? CANONICAL_PERMISSION_DEFAULTS.filesystem}
                  onChange={(e) => handlePermissionChange('filesystem', e.target.value)}
                  disabled={!permissionDefaultsHydrated || isDeniedValue(permsRaw.filesystem)}
                  style={inputStyle}
                >
                  {permissionOptionsFor('filesystem', permsRaw.filesystem).map(({ value, notOffered }) => (
                    <option key={value} value={value} disabled={notOffered} style={permissionOptionStyle}>
                      {permissionOptionLabel(value)}{notOffered ? ' (not offered)' : ''}
                    </option>
                  ))}
                </select>
                <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', marginTop: '0.3rem', color: '#cdd6f4', fontSize: '0.8rem' }}>
                  <input
                    type="checkbox"
                    data-testid="perm-deny-filesystem"
                    checked={isDeniedValue(permsRaw.filesystem)}
                    onChange={(e) => handlePermissionChange('filesystem', serializeGrain(grainLevel(permsRaw.filesystem) ?? CANONICAL_PERMISSION_DEFAULTS.filesystem, e.target.checked))}
                    disabled={!permissionDefaultsHydrated}
                  />
                  Deny Filesystem
                </label>
              </>
            )}
            <small style={{ color: '#6c7086', fontSize: '0.75rem', marginTop: '0.25rem', display: 'block' }}>
              Read/write access to the workspace filesystem.
            </small>
          </div>

          <div style={{ marginBottom: '1rem' }}>
            <label style={labelStyle}><strong>Container</strong></label>
            {isEntryMap(permsRaw.container) ? (
              <EntryMapGrantSummary grain="container" value={displayGrant('container')} completed={grantIsCompleted('container')} />
            ) : (
              <div style={{ display: 'flex', alignItems: 'center', gap: '0.6rem', marginTop: '0.3rem' }}>
                <label className="toggle-switch">
                  <input
                    type="checkbox"
                    checked={permsRaw.container ?? CANONICAL_PERMISSION_DEFAULTS.container}
                    onChange={(e) => handlePermissionChange('container', e.target.checked)}
                    disabled={!permissionDefaultsHydrated}
                  />
                  <span className="toggle-slider"></span>
                </label>
                <span style={{ fontSize: '0.85rem', color: permsRaw.container ? '#a6e3a1' : '#f38ba8' }}>
                  {!permissionDefaultsHydrated ? '—' : (permsRaw.container ? 'Enabled' : 'Disabled')}
                </span>
              </div>
            )}
            <small style={{ color: '#6c7086', fontSize: '0.75rem', marginTop: '0.25rem', display: 'block' }}>
              Allow container operations.
            </small>
          </div>

          <div style={{ marginBottom: '1rem' }}>
            <label style={labelStyle}><strong>Network</strong></label>
            {isEntryMap(permsRaw.network) ? (
              <EntryMapGrantSummary grain="network" value={displayGrant('network')} completed={grantIsCompleted('network')} />
            ) : (
              <>
                <select
                  value={grainLevel(permsRaw.network) ?? CANONICAL_PERMISSION_DEFAULTS.network}
                  onChange={(e) => handlePermissionChange('network', e.target.value)}
                  disabled={!permissionDefaultsHydrated || isDeniedValue(permsRaw.network)}
                  style={inputStyle}
                >
                  {permissionOptionsFor('network', permsRaw.network).map(({ value, notOffered }) => (
                    <option key={value} value={value} disabled={notOffered} style={permissionOptionStyle}>
                      {permissionOptionLabel(value)}{notOffered ? ' (not offered)' : ''}
                    </option>
                  ))}
                </select>
                <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', marginTop: '0.3rem', color: '#cdd6f4', fontSize: '0.8rem' }}>
                  <input
                    type="checkbox"
                    data-testid="perm-deny-network"
                    checked={isDeniedValue(permsRaw.network)}
                    onChange={(e) => handlePermissionChange('network', serializeGrain(grainLevel(permsRaw.network) ?? CANONICAL_PERMISSION_DEFAULTS.network, e.target.checked))}
                    disabled={!permissionDefaultsHydrated}
                  />
                  Deny Network
                </label>
              </>
            )}
            <small style={{ color: '#6c7086', fontSize: '0.75rem', marginTop: '0.25rem', display: 'block' }}>
              Allow the agent to make network requests.
            </small>
          </div>

          <div style={{ marginBottom: '1rem' }}>
            <label style={labelStyle}><strong>MCP</strong></label>
            {isEntryMap(permsRaw.mcp) ? (
              <EntryMapGrantSummary grain="mcp" value={displayGrant('mcp')} completed={grantIsCompleted('mcp')} />
            ) : (
              <>
                <select
                  value={grainLevel(permsRaw.mcp) ?? CANONICAL_PERMISSION_DEFAULTS.mcp}
                  onChange={(e) => handlePermissionChange('mcp', e.target.value)}
                  disabled={!permissionDefaultsHydrated || isDeniedValue(permsRaw.mcp)}
                  style={inputStyle}
                >
                  {permissionOptionsFor('mcp', permsRaw.mcp).map(({ value, notOffered }) => (
                    <option key={value} value={value} disabled={notOffered} style={permissionOptionStyle}>
                      {permissionOptionLabel(value)}{notOffered ? ' (not offered)' : ''}
                    </option>
                  ))}
                </select>
                <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', marginTop: '0.3rem', color: '#cdd6f4', fontSize: '0.8rem' }}>
                  <input
                    type="checkbox"
                    data-testid="perm-deny-mcp"
                    checked={isDeniedValue(permsRaw.mcp)}
                    onChange={(e) => handlePermissionChange('mcp', serializeGrain(grainLevel(permsRaw.mcp) ?? CANONICAL_PERMISSION_DEFAULTS.mcp, e.target.checked))}
                    disabled={!permissionDefaultsHydrated}
                  />
                  Deny MCP
                </label>
              </>
            )}
            <small style={{ color: '#6c7086', fontSize: '0.75rem', marginTop: '0.25rem', display: 'block' }}>
              Allow the agent to connect to external MCP servers.
            </small>
          </div>

          <div style={{ marginBottom: '1rem' }}>
            <label style={labelStyle}><strong>Host Bash</strong></label>
            {isEntryMap(permsRaw.host_bash) ? (
              <EntryMapGrantSummary grain="host_bash" value={displayGrant('host_bash')} completed={grantIsCompleted('host_bash')} />
            ) : (
              <>
                <select
                  value={grainLevel(permsRaw.host_bash) ?? CANONICAL_PERMISSION_DEFAULTS.host_bash}
                  onChange={(e) => handlePermissionChange('host_bash', e.target.value)}
                  disabled={!permissionDefaultsHydrated || isDeniedValue(permsRaw.host_bash)}
                  style={inputStyle}
                >
                  {permissionOptionsFor('host_bash', permsRaw.host_bash).map(({ value, notOffered }) => (
                    <option key={value} value={value} disabled={notOffered} style={permissionOptionStyle}>
                      {permissionOptionLabel(value)}{notOffered ? ' (not offered)' : ''}
                    </option>
                  ))}
                </select>
                <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', marginTop: '0.3rem', color: '#cdd6f4', fontSize: '0.8rem' }}>
                  <input
                    type="checkbox"
                    data-testid="perm-deny-host_bash"
                    checked={isDeniedValue(permsRaw.host_bash)}
                    onChange={(e) => handlePermissionChange('host_bash', serializeGrain(grainLevel(permsRaw.host_bash) ?? CANONICAL_PERMISSION_DEFAULTS.host_bash, e.target.checked))}
                    disabled={!permissionDefaultsHydrated}
                  />
                  Deny Host Bash
                </label>
              </>
            )}
            <small style={{ color: '#6c7086', fontSize: '0.75rem', marginTop: '0.25rem', display: 'block' }}>
              Supervised host-shell access outside the sandbox. "Ask" prompts for approval before each command.
            </small>
            {/* Quick action: writes host_bash:'allow' into the SESSION sidecar
                (merged into the current grants), disabled once granted. It
                writes the retired flat level, so it is NOT offered while the
                grain is served as an entry map -- that grant is reported
                read-only above with the reason.
                */}
            {!isEntryMap(permsRaw.host_bash) && (
              <button
                type="button"
                onClick={handleGrantHostBash}
                disabled={!permissionDefaultsHydrated || (grainLevel(permsRaw.host_bash) ?? CANONICAL_PERMISSION_DEFAULTS.host_bash) === 'allow'}
                style={{ marginTop: '0.4rem', padding: '0.3rem 0.6rem', background: '#313244', color: '#cdd6f4', border: '1px solid #45475a', borderRadius: '4px', fontSize: '0.75rem', cursor: 'pointer' }}
              >
                Grant host_bash: allow to this session
              </button>
            )}
            {grantHostBashError && (
              <div style={{ color: '#f38ba8', fontSize: '0.75rem', marginTop: '0.25rem' }}>
                {grantHostBashError}
              </div>
            )}
          </div>

          <div style={{ marginBottom: '1rem' }}>
            <label style={labelStyle}><strong>CI</strong></label>
            {isEntryMap(permsRaw.ci) ? (
              <EntryMapGrantSummary grain="ci" value={displayGrant('ci')} completed={grantIsCompleted('ci')} />
            ) : (
              <>
                <select
                  value={grainLevel(permsRaw.ci) ?? CANONICAL_PERMISSION_DEFAULTS.ci}
                  onChange={(e) => handlePermissionChange('ci', e.target.value)}
                  disabled={!permissionDefaultsHydrated || isDeniedValue(permsRaw.ci)}
                  style={inputStyle}
                >
                  {permissionOptionsFor('ci', permsRaw.ci).map(({ value, notOffered }) => (
                    <option key={value} value={value} disabled={notOffered} style={permissionOptionStyle}>
                      {permissionOptionLabel(value)}{notOffered ? ' (not offered)' : ''}
                    </option>
                  ))}
                </select>
                <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', marginTop: '0.3rem', color: '#cdd6f4', fontSize: '0.8rem' }}>
                  <input
                    type="checkbox"
                    data-testid="perm-deny-ci"
                    checked={isDeniedValue(permsRaw.ci)}
                    onChange={(e) => handlePermissionChange('ci', serializeGrain(grainLevel(permsRaw.ci) ?? CANONICAL_PERMISSION_DEFAULTS.ci, e.target.checked))}
                    disabled={!permissionDefaultsHydrated}
                  />
                  Deny CI
                </label>
              </>
            )}
            <small style={{ color: '#6c7086', fontSize: '0.75rem', marginTop: '0.25rem', display: 'block' }}>
              Allow the agent to read CI run results. "Read" permits listing workflow runs; "Banned" refuses every CI lookup.
            </small>
          </div>

          {/* credential:read is deliberately withheld from the UI: it is consulted nowhere
              in the backend - only credential:use is, at agent/core/tool_executor.py:1024 - so offering it would promise a grant that does not exist. */}
          <div style={{ marginBottom: '1rem' }}>
            <label style={labelStyle}><strong>Credential</strong></label>
            {isEntryMap(permsRaw.credential) ? (
              <EntryMapGrantSummary grain="credential" value={displayGrant('credential')} completed={grantIsCompleted('credential')} />
            ) : (
              <>
                <select
                  value={grainLevel(permsRaw.credential) ?? CANONICAL_PERMISSION_DEFAULTS.credential}
                  onChange={(e) => handlePermissionChange('credential', e.target.value)}
                  disabled={!permissionDefaultsHydrated || isDeniedValue(permsRaw.credential)}
                  style={inputStyle}
                >
                  {permissionOptionsFor('credential', permsRaw.credential).map(({ value, notOffered }) => (
                    <option key={value} value={value} disabled={notOffered} style={permissionOptionStyle}>
                      {permissionOptionLabel(value)}{notOffered ? ' (not offered)' : ''}
                    </option>
                  ))}
                </select>
                <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', marginTop: '0.3rem', color: '#cdd6f4', fontSize: '0.8rem' }}>
                  <input
                    type="checkbox"
                    data-testid="perm-deny-credential"
                    checked={isDeniedValue(permsRaw.credential)}
                    onChange={(e) => handlePermissionChange('credential', serializeGrain(grainLevel(permsRaw.credential) ?? CANONICAL_PERMISSION_DEFAULTS.credential, e.target.checked))}
                    disabled={!permissionDefaultsHydrated}
                  />
                  Deny Credential
                </label>
              </>
            )}
            <small style={{ color: '#6c7086', fontSize: '0.75rem', marginTop: '0.25rem', display: 'block' }}>
              {'Allow the agent to use vault credentials. "Use" permits resolving {{credential:...}} placeholders in tool arguments; "Banned" refuses credential injection.'}
            </small>
          </div>

          <div style={{ marginBottom: '1rem' }}>
            <label style={labelStyle}><strong>Visual</strong></label>
            {isEntryMap(permsRaw.visual) ? (
              <EntryMapGrantSummary grain="visual" value={displayGrant('visual')} completed={grantIsCompleted('visual')} />
            ) : (
              <>
                <select
                  value={grainLevel(permsRaw.visual) ?? CANONICAL_PERMISSION_DEFAULTS.visual}
                  onChange={(e) => handlePermissionChange('visual', e.target.value)}
                  disabled={!permissionDefaultsHydrated || isDeniedValue(permsRaw.visual)}
                  style={inputStyle}
                >
                  {permissionOptionsFor('visual', permsRaw.visual).map(({ value, notOffered }) => (
                    <option key={value} value={value} disabled={notOffered} style={permissionOptionStyle}>
                      {permissionOptionLabel(value)}{notOffered ? ' (not offered)' : ''}
                    </option>
                  ))}
                </select>
                <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', marginTop: '0.3rem', color: '#cdd6f4', fontSize: '0.8rem' }}>
                  <input
                    type="checkbox"
                    data-testid="perm-deny-visual"
                    checked={isDeniedValue(permsRaw.visual)}
                    onChange={(e) => handlePermissionChange('visual', serializeGrain(grainLevel(permsRaw.visual) ?? CANONICAL_PERMISSION_DEFAULTS.visual, e.target.checked))}
                    disabled={!permissionDefaultsHydrated}
                  />
                  Deny Visual
                </label>
              </>
            )}
            <small style={{ color: '#6c7086', fontSize: '0.75rem', marginTop: '0.25rem', display: 'block' }}>
              Allow the agent to render an image of a workspace file. "View" permits the render (it also needs filesystem write and container access); "Ask" prompts before each render.
            </small>
          </div>

          <p style={{ color: '#6c7086', fontSize: '0.8rem', fontStyle: 'italic', borderTop: '1px solid #45475a', paddingTop: '0.75rem' }}>
            Changes take effect on the next tool call.
          </p>
        </div>
      )}

      {/* ── Container Tab ─────────────────────────────────────────────── */}
      {activeTab === 'container' && (
        <ContainerPanelContent
          workspacePath={resolvedWorkspacePath || ''}
          sendCommand={sendCommand}
          containerRebuildResult={containerRebuildResult}
          onClearRebuildResult={onClearRebuildResult}
        />
      )}

      {/* ── System Prompt Tab (merged with library) ───────────────────────────────── */}
      {activeTab === 'system_prompt' && (
        <div>
          {/* ── System Prompt Addendum — editable in EVERY mode ── */}
          <div style={{ marginBottom: '1rem' }}>
            <label style={labelStyle}>
              <strong>System Prompt Addendum</strong>{' '}
              <span style={{ color: '#6c7086', fontSize: '0.7rem' }}>
                (appended — available in every mode)
              </span>
              <ConfigTierBadge field="system_prompt_addendum" tiers={configTiers} />
            </label>
            <div
              data-testid="system-prompt-addendum-note"
              style={{ margin: '0.15rem 0 0.35rem 0', fontSize: '0.72rem', color: '#6c7086', fontStyle: 'italic' }}
            >
              Appended to the end of the system prompt, after the base prompt.
              It never replaces the base prompt. Takes effect on Apply.
            </div>
            <textarea
              rows={5}
              data-testid="system-prompt-addendum"
              style={{ ...inputStyle, fontFamily: 'monospace', resize: 'vertical' }}
              value={draft.system_prompt_addendum || ''}
              onChange={(e) => updateDraft({ ...draft, system_prompt_addendum: e.target.value })}
              placeholder="Extra instructions appended to the system prompt for this session..."
            />
          </div>

          {effectiveMode && effectiveMode !== 'custom' && (
            <div
              data-testid="mode-default-hint-prompt"
              style={{ color: '#6c7086', fontSize: '0.75rem', fontStyle: 'italic', marginBottom: '0.5rem' }}
            >
              This is the {effectiveMode === 'agent' ? 'Agent' : 'Engineer'} mode default prompt.
              Edit it any time — it is saved with this session.
            </div>
          )}
          <div style={{ marginBottom: '1rem' }}>
            <label style={labelStyle}>
              <strong>System Prompt</strong>
              <ConfigTierBadge field="system_prompt" tiers={configTiers} />
            </label>
            <textarea
              rows={6}
              data-testid="system-prompt-textarea"
              style={{ ...inputStyle, fontFamily: 'monospace', resize: 'vertical' }}
              value={draft.system_prompt || ''}
              onChange={(e) => updateDraft({ ...draft, system_prompt: e.target.value })}
              placeholder="Optional system-level instructions for the agent..."
            />
          </div>
          {/* Prompt Library section — always enabled */}
          <div style={{ borderTop: '1px solid #45475a', paddingTop: '0.75rem', marginTop: '0.75rem' }}>
            <label style={labelStyle}><strong>Prompt Library</strong></label>
            <div style={{ marginTop: '0.35rem' }}>
              <PromptLibrary onSelectPrompt={handleLoadPromptFromLibrary} />
            </div>
          </div>
        </div>
      )}

      {/* ── Advanced Tab ──────────────────────────────────────────────── */}
      {activeTab === 'advanced' && (
        <div>
          <p style={{ color: '#6c7086', fontSize: '0.85rem', fontStyle: 'italic' }}>No advanced options at this time.</p>
        </div>
      )}

      {/* ── Apply Button ─────────────────────────────────────────────── */}
      <div style={{ marginTop: '1rem', display: 'flex', flexDirection: 'column', gap: '0.4rem' }}>
        <button
          onClick={() => {
            handleApply();
          }}
          disabled={!wsConnected || isApplying || (!permissionDefaultsHydrated && activeTab === 'permissions')}
          style={{
            background: !wsConnected ? '#585b70' : isApplying ? '#585b70' : (isDirty || permsDirty || providerVersion > 0) ? '#89b4fa' : '#45475a',
            color: !wsConnected || (!isDirty && !permsDirty && !isApplying && providerVersion === 0) ? '#6c7086' : '#1e1e2e',
            border: 'none',
            borderRadius: '4px',
            padding: '0.5rem 1.5rem',
            fontWeight: 600,
            cursor: !wsConnected || isApplying ? 'not-allowed' : 'pointer',
            width: '100%',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            gap: '0.4rem',
          }}
        >
          {isApplying && <span className="config-spinner" />}
          {isApplying ? (configQueued ? 'Queued — applying when idle…' : 'Applying…') : 'Apply'}
        </button>
        {!wsConnected && (
          <span style={{ color: '#f9e2af', fontSize: '0.8rem', fontWeight: 500 }}>
            ⚠ Reconnecting...
          </span>
        )}
        {(isDirty || permsDirty || providerVersion > 0) && !isApplying && wsConnected && (
          <span style={{ color: '#f9e2af', fontSize: '0.75rem', fontStyle: 'italic' }}>
            {isDirty ? 'Unsaved changes' : permsDirty ? 'Unsaved permission changes' : 'Provider credentials updated'}
          </span>
        )}
        {applyError && (
          <span style={{ color: '#f38ba8', fontSize: '0.8rem' }}>
            ⚠ {applyError}
          </span>
        )}
      </div>
    </div>
  );
};

export default React.memo(ConfigPanel)
