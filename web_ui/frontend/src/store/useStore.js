/*
 * useStore.js — Zustand store
 *
 * The store is the single source of truth for all per-session state. Each
 * session's { name, status, history, tokens, config, permissions, error }
 * lives in the slices below, so every consumer (SessionTab, TabBar, header,
 * sidebar) reads the same data and stays consistent:
 *   - sessions: the sessions list
 *   - sessionModes: per-session mode ('agent' | 'engineer' | 'custom'),
 *     written by App handlers and read by SessionTab
 *   - tabRunningStates: per-session running status string
 *     ('RUNNING' | 'PAUSED' | 'WAITING_FOR_USER' | ...), written by
 *     SessionTab and consumed (via a tabId-keyed map) by TabBar.
 *   - sessionConfigs: per-session config snapshot
 *     ({ [sessionId]: { config, permissions, providers, tools, isLoaded } })
 *   - sessionMessages: per-session conversation
 *     ({ [sessionId]: [messages] })
 *   - sessionStates: per-session runtime state
 *     ({ [sessionId]: { isRunning, state, contextLength, tokensIn, tokensOut } })
 *   - sessionErrors: per-session last error message string
 *     ({ [sessionId]: '...' }), written by SessionTab on 'error' / abnormal
 *     'session_stop' events and cleared on dismiss or session close.
 *   - sessionDrafts: per-session ConfigPanel draft with unsaved edits
 *     ({ [sessionId]: draft }), written by ConfigPanel so unsaved changes
 *     survive tab switches that unmount the panel.
 *   - addendumEntries: per-session addendum entries keyed by entry_id
 *     ({ [sessionId]: { [entryId]: entry } }), written from the
 *     'addendum_updated' runtime event. Keying by entry_id is what makes a
 *     duplicate or out-of-order event converge instead of duplicating.
 *   - runtimeNotices: per-session Tier-2 notices for REJECTED addendum writes
 *     ({ [sessionId]: [{ level, code, message }] }).
 *
 * SessionTab does not keep status/history/tokens/config in local useState —
 * it subscribes via useStore selectors, and the WS event handlers in this
 * file (receiveSessionLoaded, receiveConfigChanged, receiveConversationChanged,
 * receiveStateChanged, receiveTokensUpdated, updateSessionName, the
 * sessionErrors slice, ...) mutate the store as events arrive.
 */

import { create } from 'zustand'
import { fetchPermissionDefaults, fetchPermissionVocab } from '../globalApi'
import { normalizePermissionVocab } from '../data/permissionVocab'

// Permission safe defaults have a SINGLE OWNER: the backend
// (thoughtmachine.security.SAFE_DEFAULTS), served via GET
// /api/permission-defaults and fetched with fetchPermissionDefaults()
// (globalApi.js).  The store mirrors that response verbatim in the
// `permissionDefaults` slice -- there is NO hand-copied literal here (the
// frontend must never become a second source of truth).  Until the fetch
// resolves the slice stays {} (fail-closed: consumers render no defaults
// rather than guessing a value).

// Default per-session entries created by registerSession / receive* actions.
const DEFAULT_SESSION_CONFIG = { config: null, permissions: null, providers: [], tools: [], isLoaded: false }
const DEFAULT_SESSION_STATE = { isRunning: false, state: null, contextLength: 0, tokensIn: 0, tokensOut: 0 }

/* -------------------------------------------------------------------------
 * Tool-call folding (chat transcript)
 *
 * The backend emits a tool call and its outcome as TWO conversation rows that
 * share one backend `tool_call_id`: role 'tool_call' carries the name/args
 * JSON in `content`, role 'tool_result' carries the outcome in `content`.
 * MessageBubble renders ONE bubble per call (args on top, outcome below), so
 * the conversation slice folds the pair by id and puts the outcome where the
 * bubble reads it — the `result` field.  `content` therefore stays the call's
 * name/args JSON.
 *
 * This is deliberately NOT components/chat/adaptWorkerEvent.js#mergeToolMessages():
 * that helper stamps the caller's `_seq` counter onto every row it appends or
 * merges (a WorkerOutputPanel ordering artifact; chat rows must stay exactly
 * the server's shape) and its match path force-keeps `base.content` while
 * letting the incoming `role` overlay — which only holds because every
 * worker-stream phase is role 'tool_call'.  In the conversation the two
 * phases have DIFFERENT roles, so those rules would either flip the bubble to
 * 'tool_result' (drawing the args JSON as the outcome) or keep the outcome as
 * the bubble's args when the call arrives later (prepend/pagination).  Hence
 * the dedicated, narrower fold below.
 * ---------------------------------------------------------------------- */

// The id that pairs a call with its outcome; anything else is not foldable.
function pairId(msg) {
  const tcId = msg && msg.tool_call_id
  return typeof tcId === 'string' && tcId.length > 0 ? tcId : null
}

// First value that is actually text (undefined / null / '' count as absent).
function firstText(...values) {
  for (const v of values) {
    if (v !== undefined && v !== null && String(v) !== '') return v
  }
  return undefined
}

// True when a row is the terminal answer / question card rather than a phase of
// a tool call.  Those flags make MessageBubble render the row's `content` as
// markdown instead of routing on `role`.
function carriesTerminalRenderFlag(msg) {
  if (!msg) return false
  if (msg.is_final) return true
  return msg.response_type !== undefined && msg.response_type !== null && msg.response_type !== ''
}

// Collapse two rows carrying the SAME tool_call_id into one 'tool_call' bubble:
// `content` = the call's name/args JSON, `result` = the outcome text.  The
// earlier row owns identity, position and every field it already had; only
// fields the incoming row actually defines are overlaid.
function foldToolPair(base, msg) {
  const merged = { ...base }
  for (const key of Object.keys(msg)) {
    if (msg[key] !== undefined) merged[key] = msg[key]
  }
  // The call side owns `content` — it is what ToolCallContent parses.  When the
  // call arrives second (prepend), its content wins over the outcome text the
  // earlier row had in `content`.
  const callRow = base.role === 'tool_call' ? base : msg.role === 'tool_call' ? msg : null
  merged.content = callRow ? callRow.content : base.content
  if (callRow) merged.role = 'tool_call'
  // The outcome travels in `result`; a result row may carry it in `content`
  // only (no explicit `result` field).
  const incomingOutcome =
    msg.role === 'tool_result' ? firstText(msg.result, msg.content) : firstText(msg.result)
  const baseOutcome =
    base.role === 'tool_result' ? firstText(base.result, base.content) : firstText(base.result)
  const outcome = incomingOutcome !== undefined ? incomingOutcome : baseOutcome
  if (outcome !== undefined) merged.result = outcome
  return merged
}

// Upsert-by-tool_call_id fold.  Rows without a usable id are appended verbatim
// (never merged); distinct ids never merge; a matched row keeps its position
// and never leaves the list.
function foldToolRows(list, incoming) {
  const next = list.slice()
  for (const msg of incoming) {
    const tcId = pairId(msg)
    let idx = tcId ? next.findIndex((m) => m && m.tool_call_id === tcId) : -1
    // A terminal row (the Respond answer / question) is its OWN card and is
    // never folded with the call row it shares an id with: the folded bubble
    // takes the call's `content` (the raw {"name":…,"arguments":…} envelope)
    // while the terminal `is_final` / `response_type` flags ride along, and
    // MessageBubble prints `content` for every is_final row — which is how a
    // Respond question ended up showing its own argument JSON as the question
    // body.  Appending keeps both rows.
    if (idx !== -1 && (carriesTerminalRenderFlag(msg) || carriesTerminalRenderFlag(next[idx]))) {
      // Idempotent re-broadcast of the same terminal row: keep exactly one.
      const already = next.some((m) => m && m.tool_call_id === tcId
        && carriesTerminalRenderFlag(m)
        && String(m.content) === String(msg.content))
      if (already) continue
      idx = -1
    }
    if (idx === -1) next.push(msg)
    else next[idx] = foldToolPair(next[idx], msg)
  }
  return next
}

/* ── Image attachments survive a 'replace' ──
 *
 * The backend re-broadcasts the FULL history on every `conversation_version`
 * bump (user_query, tool_call, tool_result, turn, agent_responded), so a row that
 * arrives WITHOUT its image attachments must not lose the ones an earlier echo
 * of the same row carried.  Rows are matched on the identity the transcript
 * actually has: `role` + `content` (+ `tool_call_id` when present); the image
 * ids cannot be the key here because the row that needs rescuing is precisely
 * the one arriving without them.
 *
 * ONLY the two image fields are rescued.  Nothing else is.
 */
function imageAttachments(msg) {
  if (!msg) return null
  const images = Array.isArray(msg.images) && msg.images.length > 0 ? msg.images : null
  const localImagePreviews = Array.isArray(msg.localImagePreviews)
    ? msg.localImagePreviews
    : null
  if (!images && !localImagePreviews) return null
  return { images, localImagePreviews }
}

function messageIdentity(msg) {
  if (!msg) return null
  const role = typeof msg.role === 'string' ? msg.role : ''
  const content = typeof msg.content === 'string' ? msg.content : ''
  return `${role}\u0000${pairId(msg) || ''}\u0000${content}`
}

// Give every incoming row back the image attachments its previous echo carried.
// Returns `incoming` itself when nothing needed rescuing (no needless churn).
function preserveImageAttachments(incoming, prev) {
  const pool = new Map()
  for (const msg of prev || []) {
    const carried = imageAttachments(msg)
    if (!carried) continue
    const key = messageIdentity(msg)
    if (!pool.has(key)) pool.set(key, [])
    pool.get(key).push(carried)
  }
  if (pool.size === 0) return incoming
  let out = incoming
  for (let i = 0; i < incoming.length; i += 1) {
    const msg = incoming[i]
    const queue = pool.get(messageIdentity(msg))
    if (!queue || queue.length === 0) continue
    const carried = queue[0]
    const needsImages = !(Array.isArray(msg.images) && msg.images.length > 0)
    const needsPreviews = !Array.isArray(msg.localImagePreviews)
    if (!needsImages && !needsPreviews) continue
    const patch = {}
    if (needsImages && carried.images) patch.images = carried.images
    if (needsPreviews && carried.localImagePreviews) {
      patch.localImagePreviews = carried.localImagePreviews
    }
    if (Object.keys(patch).length === 0) continue
    queue.shift() // one previous row rescues at most one incoming row
    if (out === incoming) out = incoming.slice()
    out[i] = { ...msg, ...patch }
  }
  return out
}

// Normalize a tools list to plain names: string entries stay as-is,
// object entries (e.g. { name, enabled }) become their name.
function normalizeTools(tools) {
  return (tools || []).map((t) => (typeof t === 'string' ? t : t?.name ?? ''))
}

const initialState = {
  sessions: [],            // list of { session_id, name, created_at, updated_at, preview }
  sessionModes: {},        // { [sessionId]: 'agent' | 'engineer' | 'custom' }
  tabRunningStates: {},    // { [sessionId]: status string ('RUNNING' | 'PAUSED' | ...) }
  tabIsRunning: {},        // { [sessionId]: bool } backend's is_running (controller busy)
  pauseIntent: {},         // { [sessionId]: 'pending' | null } pause sent, outcome unknown
  sessionConfigs: {},      // { [sessionId]: { config, permissions, hostBashState, providers, tools, isLoaded } }
  sessionMessages: {},     // { [sessionId]: [messages] }
  sessionStates: {},       // { [sessionId]: { isRunning, state, contextLength, tokensIn, tokensOut } }
  sessionErrors: {},        // { [sessionId]: last error message string }
  sessionDrafts: {},        // { [sessionId]: ConfigPanel draft with unsaved edits (survives tab unmount) }
  sessionQueryDrafts: {},   // { [sessionId]: QueryBar prompt text (survives pane remount / tab switch) }
  addendumEntries: {},      // { [sessionId]: { [entryId]: { id, ts, source, text, pinned } } }
  runtimeNotices: {},       // { [sessionId]: [{ level, code, message }] }
  permissionDefaults: {},   // safe defaults served by GET /api/permission-defaults (single owner: backend)
  // The entry-policy vocab served by GET /api/permission-vocab (single owner:
  // backend security/resource_catalog.py ENTRY_VOCAB / ENTRY_POLICIES).  {} means
  // UNAVAILABLE (the endpoint's own failure return), never "no permissions".
  permissionVocab: {},
  // The SERVED rank order (GET /api/permission-vocab -> "ranks", the ONE
  // owner security/resource_catalog.py GRANT_LEVEL_RANKS).  {} = the payload
  // did not carry ranks: an explicit UNKNOWN for every lookup (permissionRank
  // answers null), never a client-side table.
  permissionRanks: {},
}

const useStore = create((set) => ({
  ...initialState,

  setSessions: (sessions) => set({ sessions }),

  // Upsert a session's display name into the sessions list (the single source
  // of truth for names). Called on session_loaded / session_renamed / optimistic
  // rename so the header, TabBar and sidebar stay consistent immediately.
  updateSessionName: (sessionId, name) =>
    set((state) => {
      const exists = state.sessions.some((s) => s.session_id === sessionId)
      if (exists) {
        return { sessions: state.sessions.map((s) => (s.session_id === sessionId ? { ...s, name } : s)) }
      }
      return { sessions: [...state.sessions, { session_id: sessionId, name }] }
    }),

  setSessionMode: (sessionId, mode) =>
    set((state) => ({ sessionModes: { ...state.sessionModes, [sessionId]: mode } })),

  setTabRunningState: (sessionId, status) =>
    set((state) => ({ tabRunningStates: { ...state.tabRunningStates, [sessionId]: status } })),

  // The backend's is_running flag from the same `state_changed` frame the
  // status comes from: the controller is busy even when the state string says
  // otherwise (e.g. blocked inside a worker dispatch).
  setTabIsRunning: (sessionId, isRunning) =>
    set((state) => ({ tabIsRunning: { ...state.tabIsRunning, [sessionId]: isRunning } })),

  // 'pending' while a pause_session has been sent and its outcome is still
  // unknown; cleared by the pause status_message or a settled state.
  setPauseIntent: (sessionId, intent) =>
    set((state) => ({ pauseIntent: { ...state.pauseIntent, [sessionId]: intent } })),

  // Persist ConfigPanel's in-progress draft so unsaved edits survive tab
  // switches (the panel unmounts when the user leaves the Config tab).
  setSessionDraft: (sessionId, draft) =>
    set((state) => ({ sessionDrafts: { ...state.sessionDrafts, [sessionId]: draft } })),

  clearSessionDraft: (sessionId) =>
    set((state) => {
      const { [sessionId]: _removedDraft, ...sessionDrafts } = state.sessionDrafts
      return { sessionDrafts }
    }),

  // Persist QueryBar's typed-but-unsent prompt so the text survives the pane
  // being unmounted (route change / keep-mounted deck eviction) and remounted.
  // A SIBLING of sessionDrafts on purpose: that slice holds ConfigPanel's config
  // OBJECT; this one holds a string, and the two must never share a key space.
  setSessionQueryDraft: (sessionId, text) =>
    set((state) => ({ sessionQueryDrafts: { ...state.sessionQueryDrafts, [sessionId]: text } })),

  clearSessionQueryDraft: (sessionId) =>
    set((state) => {
      const { [sessionId]: _removedQueryDraft, ...sessionQueryDrafts } = state.sessionQueryDrafts
      return { sessionQueryDrafts }
    }),

  registerSession: (sessionId) =>
    set((state) => {
      // Create per-session entries if missing; never overwrite existing data.
      const config = state.sessionConfigs[sessionId] || DEFAULT_SESSION_CONFIG
      const messages = state.sessionMessages[sessionId] || []
      const runtimeState = state.sessionStates[sessionId] || DEFAULT_SESSION_STATE
      return {
        sessionConfigs: { ...state.sessionConfigs, [sessionId]: config },
        sessionMessages: { ...state.sessionMessages, [sessionId]: messages },
        sessionStates: { ...state.sessionStates, [sessionId]: runtimeState },
      }
    }),

  // Full purge — must touch every per-session slice in initialState.
  removeSession: (sessionId) =>
    set((state) => {
      // Destructure-rest: drop the session's entries from ALL per-session slices
      // (including the sessions list, sessionModes and tabRunningStates).
      const { [sessionId]: _removedConfig, ...sessionConfigs } = state.sessionConfigs
      const { [sessionId]: _removedMessages, ...sessionMessages } = state.sessionMessages
      const { [sessionId]: _removedStates, ...sessionStates } = state.sessionStates
      const { [sessionId]: _removedErrors, ...sessionErrors } = state.sessionErrors
      const { [sessionId]: _removedMode, ...sessionModes } = state.sessionModes
      const { [sessionId]: _removedRunning, ...tabRunningStates } = state.tabRunningStates
      const { [sessionId]: _removedDraft, ...sessionDrafts } = state.sessionDrafts
      const { [sessionId]: _removedQueryDraft, ...sessionQueryDrafts } = state.sessionQueryDrafts
      const { [sessionId]: _removedAddendum, ...addendumEntries } = state.addendumEntries
      const { [sessionId]: _removedNotices, ...runtimeNotices } = state.runtimeNotices
      return {
        sessionConfigs,
        sessionMessages,
        sessionStates,
        sessionErrors,
        sessionModes,
        tabRunningStates,
        sessionDrafts,
        sessionQueryDrafts,
        addendumEntries,
        runtimeNotices,
        sessions: state.sessions.filter((s) => s.session_id !== sessionId),
      }
    }),

  receiveSessionLoaded: (sessionId, payload) =>
    set((state) => ({
      // session_loaded is the authoritative snapshot: it carries metadata
      // (session_id/name/workspace) plus is_running so the session's runtime
      // state is set atomically on (re)load. Config / providers / tools arrive
      // via their own events, so default any missing fields here -- except
      // `permissions`, which is PRESERVED when the payload omits it (below).
      sessionConfigs: {
        ...state.sessionConfigs,
        [sessionId]: {
          config: payload?.config ?? null,
          // NEVER BLANK BY OMISSION: a (re)load snapshot that omits
          // `permissions` is not a revocation -- the profile also arrives via
          // permissions_changed / the REST echo -- so a known map survives the
          // reload.  Nulling it here would leave every consumer reading null
          // and silently rendering the safe-deny defaults instead of the
          // enforced profile.  A FIRST load (no entry) still defaults to null.
          permissions: payload?.permissions ?? state.sessionConfigs[sessionId]?.permissions ?? null,
          // session_loaded CARRIES host_bash_state ('live' | 'armed' |
          // 'capped' | 'off') whenever a session could be resolved, so a
          // (re)load REPLACES the state from the snapshot; a frame that omits
          // it (the load_error frames carry none) RESETS it to null -> the
          // 'unknown' chip. Either way a state from a previous snapshot must
          // not outlive the snapshot it belonged to.
          hostBashState: payload?.host_bash_state ?? null,
          providers: payload?.providers || [],
          tools: normalizeTools(payload?.tools),
          // The LIVE workspace binding: session_loaded carries the top-level
          // workspace_path the server actually bound.  null = explicitly
          // unbound; undefined (key absent -> unknown) so consumers fall back
          // to the config snapshot.  An ABSENT key must NOT be coerced to null:
          // that would assert "unbound" for a state we simply do not know.
          workspace_path: payload && ('workspace_path' in payload) ? (payload.workspace_path ?? null) : undefined,
          isLoaded: true,
        },
      },
      // `state` from the payload is authoritative: the server maps the live
      // execution state through the same table the live state_changed path
      // uses, so it is already a frontend token and is stored VERBATIM (it can
      // express PAUSED/PAUSING, which is_running alone cannot).  Only when the
      // payload has no usable state (older payloads / null snapshot) do we fall
      // back to the is_running-derived RUNNING/IDLE token so nothing breaks.
      sessionStates: {
        ...state.sessionStates,
        [sessionId]: {
          ...(state.sessionStates[sessionId] || DEFAULT_SESSION_STATE),
          state: typeof payload?.state === 'string'
            ? payload.state
            : (payload?.is_running ? 'RUNNING' : 'IDLE'),
          isRunning: !!payload?.is_running,
        },
      },
    })),

  receiveConfigChanged: (sessionId, payload) =>
    set((state) => {
      // The backend's config_changed is authoritative for config/permissions,
      // but it does NOT always carry top-level providers/tools (those arrive
      // via providers_list / tools_list, and the deferred queued apply sends
      // only config/settings/permissions/merged_config).  Preserve the previous
      // lists when the payload omits them so a partial config_changed never
      // wipes the Tools tab to 0 / 'Loading tool list...'.
      const existing = state.sessionConfigs[sessionId] || DEFAULT_SESSION_CONFIG
      return {
        sessionConfigs: {
          ...state.sessionConfigs,
          [sessionId]: {
            config: payload?.config ?? null,
            // Same rule as providers/tools below: the payload that omits
            // `permissions` is not a revocation, so a known map survives it.
            permissions: payload?.permissions ?? existing.permissions ?? null,
            // The server-decided host_bash badge state ('live' | 'armed' |
            // 'capped' | 'off'), a TOP-LEVEL sibling of `permissions` -- NEVER a
            // key inside it (that dict is the permission vocabulary and is
            // iterated).  An ABSENT key CLEARS it (-> null -> the 'unknown'
            // chip) rather than keeping a stale 'live': the field is seeded by
            // the server on every path, so an omission means a producer
            // regressed (guarded by
            // tests/test_host_bash_state_payload_completeness.py).
            hostBashState: payload?.host_bash_state ?? null,
            providers: payload?.providers || existing.providers || [],
            tools: payload?.tools !== undefined ? normalizeTools(payload.tools) : (existing.tools ?? []),
            // Never drop the live binding on a partial config_changed: keep the
            // previous value (undefined stays undefined -> snapshot fallback).
            workspace_path: payload?.workspace_path ?? existing.workspace_path,
            isLoaded: true,
          },
        },
      }
    }),

  // Cross-tab permission write: PUT /api/session/{id}/permissions publishes a
  // `permissions_changed` frame to EVERY connected tab (agent bridge or not),
  // so a pill already on screen learns about a change made elsewhere.
  // This is a PATCH, never a replacement: the frame carries only the
  // permissions/raw/resolved_at triple (plus the top-level `host_bash_state`
  // sibling the header badge reads), so config / providers / tools /
  // workspace_path / isLoaded must survive it.  It also never NULLS a known
  // set out -- a frame without `permissions` keeps the previous grants, since
  // an absent field is not a revocation (same reasoning as providers/tools in
  // receiveConfigChanged above).  `host_bash_state` is the ONE exception: the
  // server seeds that sibling on every path, so an ABSENT key clears the badge
  // to unknown (null) instead of keeping a stale state -- an omission means a
  // producer regressed (guarded by
  // tests/test_host_bash_state_payload_completeness.py).
  // It SEEDS a missing entry from ONE authoritative payload only: a payload
  // that carries a `permissions` map (the GET/PUT echo ConfigPanel feeds
  // through this writer and a `permissions_changed` frame both do).  The server
  // is then the source of truth for a session the store never registered, so
  // the enforced profile lands instead of being silently dropped.  A payload
  // WITHOUT `permissions` (a bare `host_bash_state` / `resolved_at` patch) has
  // nothing authoritative to write for an absent session and leaves the state
  // untouched -- an absent field is not a revocation.
  receivePermissionsChanged: (sessionId, payload) =>
    set((state) => {
      const existing = state.sessionConfigs[sessionId]
      // No entry: only a payload carrying a permissions map may seed one.
      const seeds = payload?.permissions !== undefined && payload?.permissions !== null
      if (!existing && !seeds) return state
      const base = existing || DEFAULT_SESSION_CONFIG
      return {
        sessionConfigs: {
          ...state.sessionConfigs,
          [sessionId]: {
            ...base,
            permissions: payload?.permissions ?? base.permissions ?? null,
            // Server-decided badge state ('live' | 'armed' | 'capped' | 'off'),
            // a TOP-LEVEL sibling of `permissions`; an ABSENT key CLEARS it
            // (-> null -> the 'unknown' chip) rather than keeping a stale
            // 'live' -- the server seeds the field on every path, so an
            // omission means a producer regressed (guarded by
            // tests/test_host_bash_state_payload_completeness.py).
            hostBashState: payload?.host_bash_state ?? null,
            raw: payload?.raw ?? base.raw ?? null,
            permissionsResolvedAt: payload?.resolved_at ?? base.permissionsResolvedAt ?? null,
          },
        },
      }
    }),

  // Controller busy → config queued for deferred apply (FIX7).  Keeps
  // ConfigPanel's Apply button in a visible "queued" state and disarms its
  // 6s timeout instead of showing a false 'Apply timed out' error.
  receiveConfigQueued: (sessionId) =>
    set((state) => ({
      sessionConfigs: {
        ...state.sessionConfigs,
        [sessionId]: {
          ...(state.sessionConfigs[sessionId] || DEFAULT_SESSION_CONFIG),
          configQueued: true,
        },
      },
    })),

  // The (possibly queued) apply failed — clear queued state and surface the
  // real server error to ConfigPanel (FIX7).
  receiveConfigApplyFailed: (sessionId, text) =>
    set((state) => ({
      sessionConfigs: {
        ...state.sessionConfigs,
        [sessionId]: {
          ...(state.sessionConfigs[sessionId] || DEFAULT_SESSION_CONFIG),
          configQueued: false,
          applyFailed: text || 'Config apply failed',
        },
      },
    })),

  // `activeProfileId` is the server's default marker (the sibling
  // `active_profile_id` of the providers_list frame).  `public_dict()` carries
  // no active flag, so this id is the ONLY source of truth for which provider
  // is the default; it is kept beside `providers` so a component can render
  // the 'default' badge without inventing local state.
  receiveProvidersList: (sessionId, providers, activeProfileId = null, invalidProfiles = []) =>
    set((state) => ({
      sessionConfigs: {
        ...state.sessionConfigs,
        [sessionId]: {
          ...(state.sessionConfigs[sessionId] || DEFAULT_SESSION_CONFIG),
          providers,
          defaultProviderId: activeProfileId || '',
          // Quarantined profiles of the backend store ({id, reason}): they are
          // NOT in `providers` because they could not be loaded. Kept beside
          // the list so the manage-providers surface can warn about them
          // instead of pretending the store is complete.
          invalidProfiles: Array.isArray(invalidProfiles) ? invalidProfiles : [],
        },
      },
    })),

  receiveToolsList: (sessionId, tools) =>
    set((state) => ({
      sessionConfigs: {
        ...state.sessionConfigs,
        [sessionId]: { ...(state.sessionConfigs[sessionId] || DEFAULT_SESSION_CONFIG), tools: normalizeTools(tools) },
      },
    })),

  // The merge strategy is EXPLICIT at every call site (cold-start
  // status-notice fix).  `mode`:
  //   'replace' — the server payload is authoritative; the previous array is
  //               discarded.  When `preserveClientOnly` is true, client-only
  //               notices flagged `client_only: true` (e.g. the CASE-3 cold
  //               start status notice) are kept and re-appended at the tail,
  //               because the server never knows about them and would
  //               otherwise silently wipe them on the next conversation_changed.
  //   'append'  — append the incoming messages after the existing history.
  //   'prepend' — insert the incoming (older) messages before the history.
  //
  // In ALL THREE modes the incoming rows are folded by `tool_call_id` (see
  // foldToolRows above): a tool call and its outcome share ONE bubble, and the
  // outcome lands in `result` whatever order the two phases arrive in.
  // Rows without a `tool_call_id` are never merged, so nothing else changes.
  receiveConversationChanged: (sessionId, messages, { mode = 'replace', preserveClientOnly = false } = {}) =>
    set((state) => {
      const incoming = messages || [];
      const prev = state.sessionMessages[sessionId] || [];
      let next;
      if (mode === 'append') {
        next = foldToolRows(prev, incoming);
      } else if (mode === 'prepend') {
        // Older rows go first; a call arriving here folds into the outcome that
        // is already on screen (and keeps its own, older position).
        next = foldToolRows(incoming, prev);
      } else {
        const preserved = preserveClientOnly
          ? prev.filter((m) => m && m.client_only === true)
          : [];
        // The payload is authoritative, so discarded rows never fold into it —
        // but the payload itself may carry both phases of one call.
        // Image attachments are the ONE exception (see
        // preserveImageAttachments): a re-broadcast row keeps the pictures its
        // earlier echo carried instead of dropping them on the floor.
        const folded = foldToolRows([], incoming);
        next = [...preserveImageAttachments(folded, prev), ...preserved];
      }
      return { sessionMessages: { ...state.sessionMessages, [sessionId]: next } };
    }),

  receiveStateChanged: (sessionId, newState) =>
    set((state) => ({
      sessionStates: {
        ...state.sessionStates,
        [sessionId]: {
          ...(state.sessionStates[sessionId] || DEFAULT_SESSION_STATE),
          isRunning: newState === 'RUNNING',
          state: newState,
        },
      },
    })),

  // Store the last error message for a session ("dead events → visible errors").
  // Written by SessionTab on 'error' events and abnormal 'session_stop' events;
  // read via s.sessionErrors[storeKey] to render the dismissible banner.
  setSessionError: (sessionId, message) =>
    set((state) => ({ sessionErrors: { ...state.sessionErrors, [sessionId]: message } })),

  clearSessionError: (sessionId) =>
    set((state) => {
      const { [sessionId]: _removedError, ...sessionErrors } = state.sessionErrors
      return { sessionErrors }
    }),

  updateContextLength: (sessionId, length) =>
    set((state) => ({
      sessionStates: {
        ...state.sessionStates,
        [sessionId]: { ...(state.sessionStates[sessionId] || DEFAULT_SESSION_STATE), contextLength: length },
      },
    })),

  receiveTokensUpdated: (sessionId, payload) =>
    set((state) => ({
      // tokens_updated payload carries { input, output } — FLAGGED EXTENSION:
      // tokensIn/tokensOut live in sessionStates so token info can be read from
      // the store instead of SessionTab local state.
      sessionStates: {
        ...state.sessionStates,
        [sessionId]: {
          ...(state.sessionStates[sessionId] || DEFAULT_SESSION_STATE),
          tokensIn: payload?.input ?? 0,
          tokensOut: payload?.output ?? 0,
        },
      },
    })),

  // Tier-1 addendum write notification (design doc §7.3). D-6 requires every
  // client arm to converge on the same display for duplicate and out-of-order
  // arrival, so this MERGES the payload's FULL resulting entry set into a map
  // keyed by entry_id instead of appending: a repeat writes the same keys, and
  // a late-arriving older set cannot resurrect evicted entries by position.
  // `entry_id`/`ts`/`source` ride along on the event but the authoritative
  // list is `entries`, so they are not stored separately.
  //
  // `mode` follows the receiveConversationChanged options idiom:
  //   'merge'   (default) — fold the payload into the existing map, never
  //               deleting. A broadcast event is a convergence signal, so a
  //               duplicate or a late-arriving OLDER event must neither
  //               duplicate an entry nor drop the ones only the newer event
  //               knew about.
  //   'replace' — the caller holds an AUTHORITATIVE full set (a REST response
  //               it just received), so the map becomes exactly the payload's
  //               entries. This is the only mode that can represent a clear or
  //               a removal; `merge` by construction only ever adds.
  receiveAddendumUpdated: (sessionId, payload, { mode = 'merge' } = {}) =>
    set((state) => {
      const merged = mode === 'replace' ? {} : { ...(state.addendumEntries[sessionId] || {}) }
      for (const entry of payload?.entries || []) {
        // Entries are { id, ts, source, text, pinned }; skip anything without
        // an id rather than inventing a key that could collide.
        if (entry && entry.id) merged[entry.id] = entry
      }
      return { addendumEntries: { ...state.addendumEntries, [sessionId]: merged } }
    }),

  // Tier-2 notice for a REJECTED addendum write. Appended (not overwritten) so
  // consecutive rejections stay visible; the message alone is useless without
  // its code, so both are kept.
  receiveRuntimeNotice: (sessionId, payload) =>
    set((state) => ({
      runtimeNotices: {
        ...state.runtimeNotices,
        [sessionId]: [
          ...(state.runtimeNotices[sessionId] || []),
          {
            level: payload?.level || 'warning',
            code: payload?.code || '',
            message: payload?.message || '',
          },
        ],
      },
    })),

  // Replace the permission-defaults mirror with the backend's response.  Any
  // non-object (null / array / undefined) resets it to {} (fail-closed).
  setPermissionDefaults: (defaults) =>
    set({
      permissionDefaults:
        defaults && typeof defaults === 'object' && !Array.isArray(defaults) ? defaults : {},
    }),

  // Replace the permission-vocab mirror with the backend's response.  Any
  // non-object (null / array / undefined) resets it to {} (fail-closed); an
  // empty object from the endpoint stays {} = UNAVAILABLE.
  setPermissionVocab: (vocab) => {
    // ONE normalisation point: the wire shape {"resources", "ranks"} is split
    // here so every consumer keeps reading a resource-keyed map AND the served
    // ranks land in their own slice.  No client module re-derives either.
    const { resources, ranks } = normalizePermissionVocab(vocab)
    set({ permissionVocab: resources, permissionRanks: ranks })
  },

  reset: () => set({ ...initialState }),
}))

// Hydrate the permission-defaults mirror from the backend SINGLE OWNER
// (GET /api/permission-defaults) at module init.  Exposed so callers/tests can
// await or re-run it; a failed fetch leaves the slice {} (fail-closed).
export async function hydratePermissionDefaults() {
  const defaults = await fetchPermissionDefaults()
  if (defaults) useStore.getState().setPermissionDefaults(defaults)
  return defaults
}

// Hydrate the permission-vocab mirror from the backend SINGLE OWNER
// (GET /api/permission-vocab) at module init.  Same shape as
// hydratePermissionDefaults: a failed fetch OR the endpoint's documented {}
// failure return leaves the slice {} -- which the readers in
// data/permissionVocab.js report as UNAVAILABLE (isVocabAvailable), never as
// "this resource has no entries".
export async function hydratePermissionVocab() {
  const vocab = await fetchPermissionVocab()
  if (vocab) useStore.getState().setPermissionVocab(vocab)
  return vocab
}

// Boot hydration: fire once when the store module loads.  Not awaited -- the
// app renders immediately and updates when the response lands (or stays {}).
void hydratePermissionDefaults()
void hydratePermissionVocab()

// Convenience selector: the served vocabulary object ({} = UNAVAILABLE).
// Components that only need to read it can use this instead of repeating the
// `useStore((s) => s.permissionVocab) || {}` selector, and then hand it to the
// pure readers in data/permissionVocab.js (entriesFor, policiesFor,
// isDisplayOnly, entryLabel, askMeaningful, editingDisabledReason).
export function usePermissionVocab() {
  return useStore((s) => s.permissionVocab) || {}
}

// The SERVED permission ranks ({} = the payload named none: explicit UNKNOWN).
export function usePermissionRanks() {
  return useStore((s) => s.permissionRanks) || {}
}

export default useStore
