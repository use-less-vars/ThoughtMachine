/*
 * App.jsx
 *
 * Root component — hub WebSocket for sessions list + per-workspace tab strip.
 *
 * Architecture (workspace panel shell, Phase 4 + R7):
 *   ┌──────────────────────────────────────────────────────────────────────┐
 *   │  [WorkspaceDetailPage | WorkspaceSelector]   route                   │
 *   │  [TabBar strip]  — per-workspace session tabs (frontend-only state)  │
 *   │  ┌─ SessionTab ─┐ (tabs visited on the session layer stay mounted   │
 *   │  │ (own WS)     │  as a hidden deck, so tab switches preserve state  │
 *   │  └──────────────┘  (no remount); leaving the layer unmounts all)     │
 *   ├──────────────────────────────────────────────────────────────────────┤
 *   │           WorkerOutputPanel (sidebar)                                │
 *   └──────────────────────────────────────────────────────────────────────┘
 *
 * App maintains one "hub" WebSocket that only handles:
 *   - list_sessions        → sessions_list
 *   - get_open_sessions    → open_sessions (R7 restore/merge)
 *   - session_saved / session_deleted / session_renamed / session_closed
 *
 * Each SessionTab creates its OWN WebSocket for session interaction.
 *
 * Tab state lives in src/sessionTabsStore.js, keyed by workspace id and
 * persisted to localStorage (`tm.sessionTabs.<workspaceId>`). Closing a tab
 * is frontend-only — the session stays open server-side.
 *
 * Routing (see src/router.js):
 *   #/workspaces          → WorkspaceSelector (no strip)
 *   #/workspace/:id       → WorkspaceDetailPage (+ session tab strip)
 *   #/session/:sessionId  → tabbed session view (tab ensured + activated)
 */

import React, { useEffect, useRef, useCallback, useState, useMemo } from 'react'
import useStore from './store/useStore'
import useWorkspaceStore from './store/workspaceStore'
import useSessionTabsStore from './sessionTabsStore'
import SessionTab from './components/SessionTab'
import TabBar from './components/TabBar'
import WorkerPanelArea from './components/WorkerPanelArea'
import { isWorkerEventRenderable } from './components/chat/adaptWorkerEvent'
import { routeEventsToPanels } from './components/chat/workerEventRouting'
import LoggingPanel from './components/LoggingPanel'
import OnboardingWizard from './components/OnboardingWizard'
import WorkspaceSelector from './components/WorkspaceSelector'
import WorkspaceDetailPage from './components/workspace/WorkspaceDetailPage'
import LayerNav from './components/LayerNav'
import { useRoute, useNavigate } from './router'
import { apiUrl, wsUrl } from './apiBase'
import { isSessionInWorkspace } from './sessionLookup'
import './styles.css'

const TABS_PREFIX = 'tm.sessionTabs.'
const WORKER_PANELS_PREFIX = 'tm.workerPanels.'
const PANEL_SIZE_MIN = 250
const PANEL_SIZE_MAX = 600
const PANEL_SIZE_DEFAULT = 350
// Instance key uniquely identifying a worker panel within a session
// (worker name + instance id; missing instance id treated as '0').
const workerPanelInstanceKey = (panel) => `${panel.worker_name}#${panel.instance_id ?? '0'}`
// Normalise a panel restored from localStorage. A panel persisted by an older
// build can carry no instance identity at all (`JSON.stringify` drops
// `undefined`), while the backend reports instance 1 for every single-instance
// worker (`getattr(thread, 'instance_id', 1)` in workspace_routes.py). The
// same default is backfilled here: a restored panel keyed `<name>#0` matches no
// event (every event carries instance_id 1), so it would render nothing.
// Warned once per panel key so a stale store cannot flood the console on boot.
const warnedPersistedPanelIdentity = new Set()
const normalisePersistedPanel = (panel) => {
  const instanceId = panel.instance_id ?? 1
  const instanceLabel = panel.instance_label
    ?? (instanceId > 1 ? `${panel.worker_name}#${instanceId}` : panel.worker_name)
  if (panel.instance_id == null || panel.instance_label == null) {
    const key = `${panel.worker_name}#${instanceId}`
    if (!warnedPersistedPanelIdentity.has(key)) {
      warnedPersistedPanelIdentity.add(key)
      console.warn(
        `[workerPanels] restored panel ${key} carried no instance identity ` +
        `(instance_id=${String(panel.instance_id)}, ` +
        `instance_label=${String(panel.instance_label)}); backfilled ` +
        `instance_id=${instanceId}, instance_label=${instanceLabel}`
      )
    }
  }
  return { ...panel, instance_id: instanceId, instance_label: instanceLabel }
}
// Session ids that already have tabs in the tab store. Used at boot to
// decide which per-session worker-panel state to restore from localStorage.
function bootSessionIds() {
  try {
    const tabState = useSessionTabsStore.getState()
    const sessions = new Set()
    Object.values(tabState.byWorkspace || {}).forEach(we => {
      (we?.tabs || []).forEach(t => {
        if (t?.sessionId) sessions.add(t.sessionId)
      })
    })
    return sessions
  } catch {
    return new Set()
  }
}

export default function App() {
  const route = useRoute()
  const navigate = useNavigate()

  // ── Workspace context (sessionId → workspaceId mapping) ──────────────
  const sessionWorkspacesRef = useRef({})   // sessionId → workspaceId (learned from server)
  const lastKnownWorkspaceRef = useRef(null)
  const currentWsRef = useRef(null)
  const routeRef = useRef(route)
  routeRef.current = route

  // The workspace that owns the current tab strip. For workspace routes it is
  // the route id; for session routes it is whatever workspace we know the
  // session belongs to (learned from sessions_list / open_sessions /
  // session_loaded via onWorkspaceKnown); otherwise the last known workspace.
  const currentWs = route?.view === 'workspace'
    ? route.id
    : route?.view === 'session'
      ? (route.workspaceId || sessionWorkspacesRef.current[route.id] || lastKnownWorkspaceRef.current || null)
      : (lastKnownWorkspaceRef.current || null)
  currentWsRef.current = currentWs

  const wsRef = useRef(null)
  const [hubWs, setHubWs] = useState(null)
  const hubHasConnectedOnceRef = useRef(false)   // persist past StrictMode double-mount
  const [hubReady, setHubReady] = useState(false)
  const hydratedRef = useRef(false)              // boot-time restore ran once
  const tabsSeenOnceRef = useRef(new Set())      // session ids ever seen in tabs (guards the LS sweep)
  const panelsRestoredRef = useRef(false)        // worker-panel LS restore ran once
  const bootWsRef = useRef(null)                 // workspace hydrated at boot
  const [workspaceKnownTick, setWorkspaceKnownTick] = useState(0)  // bump when a session→workspace mapping appears
  // Deep-link admission: `${workspaceId}:${sessionId}` → true | false |
  // 'pending' | null (null = the probe could not answer → fail open). See the
  // deep-link membership validation effect below.
  const deepLinkVerdictsRef = useRef({})
  const [deepLinkTick, setDeepLinkTick] = useState(0)  // bump when a verdict lands

  // ── Worker panels state per session ───────────────────────────────────
  // workerPanelsBySession: { [sessionId]: [panel, ...] } — panel = { instance_id,
  //   instance_label, worker_name, workspaceId, size, maximized, pinned, order }
  // focusedPanelBySession: { [sessionId]: instanceKey | null } — focused panel
  //   per session (null → fall back to the most recently opened panel).
  // Persisted per-session in localStorage (tm.workerPanels.<sid> and .focused).
  const [workerPanelsBySession, setWorkerPanelsBySession] = useState(() => {
    try {
      const sessions = bootSessionIds()
      const result = {}
      sessions.forEach(sid => {
        const saved = localStorage.getItem(WORKER_PANELS_PREFIX + sid)
        if (!saved) return
        const parsed = JSON.parse(saved)
        if (!Array.isArray(parsed)) return
        const panels = parsed
          .filter(p => p && typeof p === 'object' && p.worker_name)
          .map(normalisePersistedPanel)
        if (panels.length > 0) result[sid] = panels
      })
      return result
    } catch {
      return {}
    }
  })
  const [focusedPanelBySession, setFocusedPanelBySession] = useState(() => {
    try {
      const sessions = bootSessionIds()
      const result = {}
      sessions.forEach(sid => {
        const saved = localStorage.getItem(WORKER_PANELS_PREFIX + sid + '.focused')
        if (saved != null) result[sid] = saved
      })
      return result
    } catch {
      return {}
    }
  })

  // ── Keep-mounted session deck (per workspace, in-memory only) ─────────
  // mountedSessions[ws] = session ids whose SessionTab is currently mounted
  // (visible or hidden) on the session layer. A tab is mounted on its first
  // activation on this layer and STAYS mounted while the layer is active, so
  // switching tabs preserves each session's in-memory state (query drafts,
  // loaded conversation) instead of unmount/remount churn. Leaving the
  // session layer (workspace/selector route) clears the deck — panes unmount
  // and the next session entry mounts lazily again (workspace-panel model).
  const [mountedSessions, setMountedSessions] = useState({})

  const [showLoggingPanel, setShowLoggingPanel] = useState(false)
  const [loggingConfig, setLoggingConfig] = useState(null)
  const [loggingConfigError, setLoggingConfigError] = useState(null)
  const [workerEvents, setWorkerEvents] = useState({})  // { [sessionId]: [event, ...] } live WS worker events
  const [dockerHealth, setDockerHealth] = useState(null)  // /api/health/containers payload (null while loading or backend down)
  const [backendDown, setBackendDown] = useState(false)   // health fetch failed or non-200 → backend unreachable
  const [backendBannerDismissed, setBackendBannerDismissed] = useState(false)
  const [onboardingDone, setOnboardingDone] = useState(null)  // null = unknown / fetch failed (wizard hidden); false → show wizard

  const pendingWorkerSelectionRef = useRef(null)  // { workerName, workspaceId, instanceId, instanceLabel } queued before activeSessionId is set
  const tabActionsRef = useRef({})                // tabId -> { sendCommand, getSessionId }
  const healthInFlightRef = useRef(false)         // guards overlapping health polls

  // ── Per-workspace tab strip selectors (currentWs-scoped) ─────────────
  const storeEntry = useSessionTabsStore(s => (currentWs ? s.byWorkspace[currentWs] : null))
  const tabs = storeEntry?.tabs || []
  const activeSessionId = storeEntry?.activeSessionId || null
  const activeTab = tabs.find(t => t.sessionId === activeSessionId) || null
  // Focused worker panel per session: explicit focus wins, else the most
  // recently opened (last) panel. selectedWorker exposes the consumer
  // contract: name, workspaceId, instance_id, instance_label.
  const focusedPanelInstanceKeyFor = (sid) => {
    const panels = workerPanelsBySession[sid] || []
    if (panels.length === 0) return null
    const focused = focusedPanelBySession[sid]
    if (focused != null && panels.some(p => workerPanelInstanceKey(p) === focused)) return focused
    return workerPanelInstanceKey(panels[panels.length - 1])
  }
  // Per-session selected worker — the keep-mounted deck renders several
  // SessionTabs, each of which needs the worker selection of ITS session.
  const selectedWorkerFor = (sid) => {
    if (!sid) return null
    const key = focusedPanelInstanceKeyFor(sid)
    if (!key) return null
    const panels = workerPanelsBySession[sid] || []
    const entry = panels.find(p => workerPanelInstanceKey(p) === key) || null
    return entry ? { ...entry, name: entry.worker_name, workspaceId: entry.workspaceId } : null
  }
  const selectedWorker = activeSessionId ? selectedWorkerFor(activeSessionId) : null
  // Worker events pre-routed to per-panel buckets ({ [instanceKey]: [event, ...] }).
  // Routing is pure — every event goes to EVERY panel it matches.
  const routedEvents = useMemo(
    () => routeEventsToPanels(workerEvents[activeSessionId] || [], workerPanelsBySession[activeSessionId] || []),
    [workerEvents, activeSessionId, workerPanelsBySession]
  )

  const tabRunningStates = useStore(s => s.tabRunningStates)
  const routeSessionConfig = useStore(s => (route?.view === 'session' && route.id ? s.sessionConfigs[route.id] : undefined))
  // Live session name for the ROUTED session, from the shared sessions store
  // (sessions_list owner). Subscribed so a rename re-renders the breadcrumb
  // immediately, without waiting for a strip tab title to be repaired.
  const routeSessionStoreName = useStore(s => (route?.view === 'session' && route.id ? (s.sessions.find(x => x.session_id === route.id)?.name ?? '') : ''))
  const workspaceList = useWorkspaceStore(s => s.workspaceList)

  // Human-readable session name from the shared store (sessions_list data).
  const nameFromStore = (sessionId) => {
    if (!sessionId) return ''
    const s = useStore.getState().sessions.find(x => x.session_id === sessionId)
    return s?.name || ''
  }

  // --- Shared top-left breadcrumb (LayerNav) labels -------------------
  // Workspace label comes from workspaceStore.workspaceList ({ id, name }).
  const layerNavWorkspaceLabel =
    route?.view === 'workspace'
      ? (workspaceList.find(w => w.id === route.id)?.name ?? null)
      : route?.view === 'session' && route.workspaceId
        ? (workspaceList.find(w => w.id === route.workspaceId)?.name ?? null)
        : null
  // Session label: the LIVE shared-store name first (a rename is visible at
  // once), else the current-strip tab title. A strip tab can carry a stale
  // title (persisted from an earlier load), so it may only fill a hole. If
  // both are empty, the first 8 chars of the session id name the session —
  // never a hole that LayerNav would fill with the generic 'Session'.
  const layerNavSessionLabel =
    route?.view === 'session' && route.id
      ? (routeSessionStoreName || tabs.find(t => t.sessionId === route.id)?.title || String(route.id).slice(0, 8))
      : null

  // Resolve a session's owning workspace from EVIDENCE only: a tab-strip
  // bucket that actually holds a tab for this session id (the strip is what
  // renders the session), tie-broken by the server-learned mapping. The
  // 'current' / last-known workspace refs are NOT owner evidence — they name
  // the workspace the UI happens to be looking at, which can be a different
  // one.
  const resolveSessionOwnerWs = useCallback((sessionId) => {
    if (!sessionId) return null
    const byWs = useSessionTabsStore.getState().byWorkspace || {}
    const owning = Object.keys(byWs).filter(ws => (byWs[ws]?.tabs || []).some(t => t.sessionId === sessionId))
    const learned = sessionWorkspacesRef.current[sessionId]
    if (learned && owning.includes(learned)) return learned
    return owning[0] || null
  }, [])

  // Central rename application. Session renames reach this component through
  // two paths — the inline rename UI and WS session_renamed events (the tab
  // WS via SessionTab's onSessionRenamed callback, or the hub when relayed).
  // Both must update the persisted tab-strip title IMMEDIATELY (no reload),
  // not just the shared sessions name store. updateSessionName is idempotent,
  // so a rename applied twice (optimistic UI + echoed WS event) is harmless.
  const applySessionRename = useCallback((sessionId, newName) => {
    if (!sessionId || !newName) return
    useStore.getState().updateSessionName(sessionId, newName)
    const st = useSessionTabsStore.getState()
    // Resolve the OWNING workspace by evidence, never by a guess. A rename may
    // only write the title into the bucket that actually holds this session's
    // tab (setTabTitle no-ops for any other bucket, so a wrong guess silently
    // lost the rename). Two owner proofs exist: a bucket whose tabs contain
    // the session id (SCAN ALL BUCKETS - the strip is what renders the title),
    // and the server-learned session -> workspace mapping. The "current" /
    // last-known workspace refs are NOT owner evidence: they name the
    // workspace the UI happens to be looking at, which can be a different one,
    // so they are deliberately not consulted here. A rename may legitimately
    // arrive BEFORE the tab exists, so the server-learned mapping is still
    // accepted as a last resort here (unlike state_changed / loadTab, which
    // need a bucket that actually renders the session).
    const ws = resolveSessionOwnerWs(sessionId) || sessionWorkspacesRef.current[sessionId] || null
    if (ws) st.setTabTitle(ws, sessionId, newName)
  }, [resolveSessionOwnerWs])

  // ── Hub WebSocket (sessions list only) with auto-reconnect ────────────
  const reconnectTimeoutRef = useRef(null)
  const reconnectAttemptsRef = useRef(0)
  const MAX_RECONNECT_ATTEMPTS = 5
  const connectHub = useCallback(() => {
    // Guard: prevent duplicate connections (StrictMode double-mount)
    if (hubHasConnectedOnceRef.current) {
      console.log('[Hub WS] Already connected once, skipping duplicate')
      return null
    }
    // Set immediately — before new WebSocket() — so StrictMode remount sees it
    hubHasConnectedOnceRef.current = true

    // Clear any pending reconnect
    if (reconnectTimeoutRef.current) {
      clearTimeout(reconnectTimeoutRef.current)
      reconnectTimeoutRef.current = null
    }

    const ws = new WebSocket(wsUrl())
    wsRef.current = ws

    ws.onopen = () => {
      console.log("[Hub WS] onopen")
      hubHasConnectedOnceRef.current = true
      reconnectAttemptsRef.current = 0
      setHubWs(ws)
      ws.send(JSON.stringify({ command: 'list_sessions' }))
    }

    ws.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data)
        handleHubEventRef.current(msg)
        // Tabs may connect only after hub has received open_sessions
        if (msg.type === 'open_sessions') {
          console.log('[Hub WS] open_sessions processed, tabs may connect now')
          setHubReady(true)
        }
      } catch (err) {
        console.error('[Hub WS] Failed to parse message:', event.data, err)
      }
    }

    ws.onclose = (e) => {
      // Guard: only act if this WS is still the "current" one.
      if (wsRef.current !== ws) {
        console.log('[Hub WS] ignoring stale onclose (not the current WS)')
        return
      }
      setHubWs(null)
      setHubReady(false)
      // 1001 = normal close (component unmounting / page unload), keep flag, don't reconnect
      if (e.code !== 1001) {
        reconnectAttemptsRef.current += 1
        if (reconnectAttemptsRef.current > MAX_RECONNECT_ATTEMPTS) {
          console.warn(`[Hub WS] Reconnect limit (${MAX_RECONNECT_ATTEMPTS}) reached after ${reconnectAttemptsRef.current} attempts — giving up`)
          return
        }
        hubHasConnectedOnceRef.current = false  // allow reconnection on real errors
        // First retry is faster (0.5–1s), subsequent attempts use wider jitter (1–4s)
        const delay = reconnectAttemptsRef.current <= 1
          ? 500 + Math.random() * 500
          : 1000 + Math.random() * 3000
        console.log(`[Hub WS] disconnected (attempt ${reconnectAttemptsRef.current}/${MAX_RECONNECT_ATTEMPTS}), reconnecting in ${Math.round(delay)}ms...`)
        reconnectTimeoutRef.current = setTimeout(connectHub, delay)
      }
    }

    ws.onerror = () => {
      // onclose fires right after onerror, so we let onclose handle reconnection
    }

    return ws
  }, [])

  // ── WebSocket lifecycle + clean close on page unload ─────────────────
  useEffect(() => {
    const ws = connectHub()

    const handleBeforeUnload = () => {
      if (reconnectTimeoutRef.current) {
        clearTimeout(reconnectTimeoutRef.current)
        reconnectTimeoutRef.current = null
      }
      try {
        const current = wsRef.current
        if (current && (current.readyState === WebSocket.OPEN || current.readyState === WebSocket.CONNECTING)) {
          current.close(1001, 'page unload')
        }
      } catch {
        // ignore — WebSocket may already be closed
      }
    }

    window.addEventListener('beforeunload', handleBeforeUnload)

    return () => {
      window.removeEventListener('beforeunload', handleBeforeUnload)
      if (reconnectTimeoutRef.current) {
        clearTimeout(reconnectTimeoutRef.current)
      }
      wsRef.current = null
      hubHasConnectedOnceRef.current = false
      ws?.close()  // may be null if connectHub guard skipped duplicate
    }
  }, [connectHub])

  // ── Request open sessions when hub WS connects ───────────────────────
  useEffect(() => {
    if (hubWs && hubWs.readyState === WebSocket.OPEN) {
      hubWs.send(JSON.stringify({ command: 'get_open_sessions' }))
      console.log('[Hub WS] Sent get_open_sessions')
    }
  }, [hubWs])

  // ── Hub event router ─────────────────────────────────────────────────
  function handleHubEvent(msg) {
    const store = useStore.getState()
    switch (msg.type) {
      case 'sessions_list': {
        const list = msg.sessions ?? []
        store.setSessions(list)
        // sessions_list entries carry workspace_id (session registry) — use
        // them to learn which workspace owns each session.
        let changed = false
        list.forEach(s => {
          if (s.workspace_id && sessionWorkspacesRef.current[s.session_id] !== s.workspace_id) {
            sessionWorkspacesRef.current[s.session_id] = s.workspace_id
            lastKnownWorkspaceRef.current = s.workspace_id
            changed = true
          }
        })
        if (changed) setWorkspaceKnownTick(t => t + 1)
        break
      }
      case 'session_saved':
        // session_saved is never sent to the hub WS (only to tab WSes).
        // Tab WS triggers refresh via onSessionSaved callback → hubSend('list_sessions').
        break
      case 'session_deleted': {
        const deletedId = msg.session_id
        if (deletedId) {
          useStore.getState().removeSession(deletedId)
          const ws = sessionWorkspacesRef.current[deletedId] || currentWsRef.current
          if (ws) {
            useSessionTabsStore.getState().closeTab(ws, deletedId)
            removeMounted(ws, deletedId)
          }
          delete sessionWorkspacesRef.current[deletedId]
          // If the user is viewing the deleted session, drop back to the
          // workspace list (the tab is gone, so there is nothing left to show).
          if (route?.view === 'session' && route.id === deletedId) {
            navigate('/workspaces')
          }
        }
        wsRef.current?.send(JSON.stringify({ command: 'list_sessions' }))
        break
      }
      case 'session_renamed':
        // Apply the new name immediately (tab strip + persisted tab state +
        // shared name store) — no page reload — then re-fetch the full
        // session list to keep the sidebar and mappings in sync.
        if (msg.new_name) applySessionRename(msg.session_id, msg.new_name)
        wsRef.current?.send(JSON.stringify({ command: 'list_sessions' }))
        break
      case 'session_closed':
        // re-fetch the full session list to keep sidebar + mappings in sync
        wsRef.current?.send(JSON.stringify({ command: 'list_sessions' }))
        break
      case 'open_sessions':
        console.log('[Hub WS] open_sessions received:', msg.sessions)
        // R7 restore/merge: add server-open sessions that are not yet in the
        // persisted strip (LAZY — strip entries only; the active tab is the
        // persisted activeSessionId, restored by hydrate at boot).
        {
          const sessions = Array.isArray(msg.sessions) ? msg.sessions : []
          const openIds = new Set(sessions.map(s => s.session_id))
          let changed = false
          let removedStrayTabs = false
          // Candidate strips for the repair pass below: everything currently in
          // memory plus every strip persisted in localStorage (hydrated on
          // demand so a strip we have never visited can still be cleaned).
          const stripWs = (() => {
            const keys = new Set(Object.keys(useSessionTabsStore.getState().byWorkspace))
            try {
              for (let i = 0; i < localStorage.length; i += 1) {
                const k = localStorage.key(i)
                if (k && k.startsWith(TABS_PREFIX)) keys.add(k.slice(TABS_PREFIX.length))
              }
            } catch { /* ignore */ }
            keys.forEach(w => { if (w) useSessionTabsStore.getState().hydrate(w) })
            return [...keys]
          })()
          sessions.forEach(s => {
            // ``open_sessions`` is GLOBAL — it lists every open session from
            // EVERY workspace. Resolve the owning workspace from authoritative
            // sources only: the workspace_id the server sends, the
            // sessions_list mapping held in the store, or the mapping learned
            // from earlier session events.
            const knownWs = useStore.getState().sessions.find(x => x.session_id === s.session_id)?.workspace_id
            const ws = s.workspace_id || knownWs || sessionWorkspacesRef.current[s.session_id]
            // FAIL CLOSED. Guessing "whatever workspace is on screen" (the old
            // lastKnownWorkspaceRef || currentWsRef tail) is exactly what piled
            // every workspace's open sessions into a single strip.
            if (!ws) return
            if (sessionWorkspacesRef.current[s.session_id] !== ws) {
              sessionWorkspacesRef.current[s.session_id] = ws
              changed = true
            }
            // Repair: a session belongs to exactly one workspace, so drop any
            // tab for it that an earlier (guessing) build filed under another
            // strip — including strips restored from localStorage.
            stripWs.forEach(other => {
              if (other === ws) return
              const stray = useSessionTabsStore.getState().byWorkspace[other]
              if (stray?.tabs.some(t => t.sessionId === s.session_id)) {
                // dropTab, NOT closeTab: this is bookkeeping, and recording a
                // dismissal here would forbid the workspace that DOES own the
                // session from ever showing it as a tab again.
                useSessionTabsStore.getState().dropTab(other, s.session_id)
                removedStrayTabs = true
              }
            })
            const st = useSessionTabsStore.getState()
            /* A tab the operator closed is a DECISION, not a gap in the strip.
             * Without this, closing a tab was undone by the next F5: the
             * session is still open server-side, open_sessions still lists it,
             * and the merge below would open a fresh tab for it. */
            if (st.isDismissed(ws, s.session_id)) return
            const entry = st.byWorkspace[ws]
            if (!entry?.tabs.some(t => t.sessionId === s.session_id)) {
              // restoreTab, not openTab: a background restore must not retract
              // a dismissal (it is skipped above anyway; this keeps the seam
              // honest for any future path that reaches it).
              st.restoreTab(ws, { sessionId: s.session_id, title: s.name || '' })
            } else if (s.name) {
              // Tab already exists (e.g. opened early by route-driven
              // activation before the hub knew its name) — fill an EMPTY
              // title, and correct a STALE one: the server-side name is
              // authoritative, so a persisted title that no longer matches it
              // is repaired here (an out-of-band rename never reaches this
              // strip otherwise).
              const existing = entry.tabs.find(t => t.sessionId === s.session_id)
              if (existing && existing.title !== s.name) st.setTabTitle(ws, s.session_id, s.name)
            }
          })
          // Legacy migration: no persisted tm.sessionTabs.<ws> state, but a
          // legacy 'activeSessionId' key points at a session that is still
          // open server-side → restore it as the active tab (and persist).
          const ws = currentWsRef.current
          if (ws) {
            const st = useSessionTabsStore.getState()
            const entry = st.byWorkspace[ws]
            if (entry) {
              let persisted = null
              try { persisted = localStorage.getItem(TABS_PREFIX + ws) } catch { /* ignore */ }
              const legacy = (() => { try { return localStorage.getItem('activeSessionId') } catch { return null } })()
              if (!persisted && legacy && openIds.has(legacy) && entry.tabs.some(t => t.sessionId === legacy)) {
                st.setActiveTab(ws, legacy)
              }
              // st is a pre-mutation snapshot — re-fetch before reading post-mutation state.
              const fresh = useSessionTabsStore.getState().byWorkspace[ws]
              if (!fresh.activeSessionId && fresh.tabs.length > 0) {
                useSessionTabsStore.getState().setActiveTab(ws, fresh.tabs[0].sessionId)
              }
            }
          }
          if (changed || removedStrayTabs) setWorkspaceKnownTick(t => t + 1)
        }
        break
      case 'session_loaded':
        // New session created via hub WS — open a tab with the real sessionId
        if (msg.session_id) {
          loadTab(msg.session_id, undefined, msg.workspace_id)
          // Refresh sessions list so the new session appears in the sidebar
          wsRef.current?.send(JSON.stringify({ command: 'list_sessions' }))
        }
        break

      case 'state_changed': {
        // Hub-relayed session runtime state (IDLE/RUNNING/PAUSING/PAUSED/
        // WAITING_FOR_USER). The hub broadcasts state_changed for sessions, so
        // the tab strip shows live status even while no SessionTab is mounted
        // (e.g. on the workspace route). SessionTab's own WebSocket also
        // delivers state_changed — store writes are idempotent, so a duplicate
        // is harmless.
        const sid = msg.session_id
        if (!sid) break
        const rawState = typeof msg.state === 'string' ? msg.state.trim() : ''
        if (!rawState) break
        const state = rawState.toUpperCase()
        // Evidence-only owner: a strip bucket that actually holds a tab for
        // this session. No bucket holds one -> there is nothing to paint.
        const ws = resolveSessionOwnerWs(sid)
        if (!ws) break
        // Never paint a status for a session that belongs to another workspace
        // (only tabs of the current strip should reflect live state).
        if (currentWs && ws !== currentWs) break
        const st = useStore.getState()
        st.receiveStateChanged(sid, state)
        st.setTabRunningState(sid, state)
        // The backend's only activity signal: `is_running` says the controller
        // is busy even when `state` does not (blocked inside a worker dispatch).
        if (typeof msg.is_running === 'boolean') st.setTabIsRunning(sid, msg.is_running)
        // A settled state proves any in-flight pause either landed or was never
        // needed, so the pending intent must not outlive it.
        if (state === 'PAUSED' || state === 'IDLE') st.setPauseIntent(sid, null)
        // A resume intent is answered by any settled frame: RUNNING means the
        // resume landed, PAUSED/IDLE (above) means it did not.
        if (state === 'RUNNING' && useStore.getState().pauseIntent[sid] === 'resuming') {
          st.setPauseIntent(sid, null)
        }
        break
      }

      default:
        // Other events (conversation_changed, tokens_updated, etc.)
        // are handled by individual SessionTab WebSockets.
        break
    }
  }

  // Ref to capture the latest handleHubEvent (avoids stale closure in ws.onmessage)
  const handleHubEventRef = useRef(handleHubEvent)
  handleHubEventRef.current = handleHubEvent

  // ── Hub sendCommand (only for sessions-list operations) ───────────────
  const hubSend = useCallback((command, payload = {}) => {
    const ws = wsRef.current
    if (!ws || ws.readyState !== WebSocket.OPEN) return
    ws.send(JSON.stringify({ command, ...payload }))
  }, [])

  // ── Wizard sendCommand (used ONLY for save_provider) ───────────────────
  // Returns false when the hub WS is not open so the wizard can surface a
  // "backend not ready" message instead of silently dropping the provider.
  const wizardSend = useCallback((command, payload = {}) => {
    const ws = wsRef.current
    if (!ws || ws.readyState !== WebSocket.OPEN) return false
    ws.send(JSON.stringify({ command, ...payload }))
    return true
  }, [])

  // ── Handle session renamed (triggered by SessionTab via callback) ─────
  // Both the inline rename UI and the tab-WS session_renamed event funnel
  // here: update the tab title (persisted strip) + shared name store
  // immediately, then re-fetch the session list for sidebar consistency.
  const handleSessionRenamed = useCallback((sessionId, newName) => {
    applySessionRename(sessionId, newName)
    hubSend('list_sessions')
  }, [applySessionRename, hubSend])

  // ── SessionTab reports the workspace it loaded into (session_loaded) ──
  const handleWorkspaceKnown = useCallback((sessionId, workspaceId) => {
    if (!sessionId || !workspaceId) return
    sessionWorkspacesRef.current[sessionId] = workspaceId
    lastKnownWorkspaceRef.current = workspaceId
    setWorkspaceKnownTick(t => t + 1)
  }, [])

  // ── Tab management (per-workspace strip) ──────────────────────────────
  // Open a tab for a session that exists server-side. With a workspaceIdHint
  // (session_loaded) the workspace is known; otherwise the owner must come
  // from EVIDENCE (resolveSessionOwnerWs) — never from the current/last-known
  // workspace refs, which name what the UI happens to be looking at. Only a
  // preferred session becomes active.
  const loadTab = useCallback((sessionId, preferredSessionId, workspaceIdHint) => {
    if (!sessionId) return
    const st = useSessionTabsStore.getState()
    const ws = workspaceIdHint || resolveSessionOwnerWs(sessionId)
    if (!ws) return
    if (workspaceIdHint) {
      sessionWorkspacesRef.current[sessionId] = workspaceIdHint
      lastKnownWorkspaceRef.current = workspaceIdHint
    }
    const entry = st.byWorkspace[ws]
    if (entry?.tabs.some(t => t.sessionId === sessionId)) {
      // Tab already exists — only activate when nothing is active yet.
      if ((!preferredSessionId || sessionId === preferredSessionId) && !st.byWorkspace[ws].activeSessionId) {
        st.setActiveTab(ws, sessionId)
        navigate(`/workspace/${ws}/session/${encodeURIComponent(sessionId)}`)
      }
      return
    }
    st.openTab(ws, { sessionId, title: nameFromStore(sessionId) })
    if (!preferredSessionId || sessionId === preferredSessionId) {
      st.setActiveTab(ws, sessionId)
      navigate(`/workspace/${ws}/session/${encodeURIComponent(sessionId)}`)
    }
  }, [navigate, resolveSessionOwnerWs])

  // Drop a session id from the mounted deck (tab closed / adopted /
  // deleted). The pane unmounts; if the tab is later reopened it mounts
  // fresh (lazy) instead of resurrecting a hidden pane.
  const removeMounted = useCallback((ws, sessionId) => {
    if (!ws || !sessionId) return
    setMountedSessions(prev => {
      const cur = prev[ws]
      if (!cur || !cur.includes(sessionId)) return prev
      const next = cur.filter(id => id !== sessionId)
      const rest = { ...prev }
      if (next.length === 0) delete rest[ws]
      else rest[ws] = next
      return rest
    })
  }, [])

  // Close a tab — FRONTEND ONLY: the session stays open server-side.
  // If the active tab is closed, activate the neighbor (store picks it) and
  // follow it; with no tabs left, leave the session view (or stay on the
  // workspace view, which simply shows no strip).
  const handleCloseTab = useCallback((ws, sessionId) => {
    if (!ws || !sessionId) return
    const st = useSessionTabsStore.getState()
    const wasActive = st.byWorkspace[ws]?.activeSessionId === sessionId
    st.closeTab(ws, sessionId)
    // The closed tab leaves the mounted deck too — reopening it later mounts
    // a fresh SessionTab instead of resurrecting the hidden pane.
    removeMounted(ws, sessionId)
    if (wasActive) {
      // Re-fetch: st is a pre-mutation snapshot (zustand set() replaces the
      // state object), so reading st.byWorkspace here would return the OLD
      // active tab (the one just closed).
      const newActive = useSessionTabsStore.getState().byWorkspace[ws]?.activeSessionId
      if (newActive) {
        navigate(`/workspace/${ws}/session/${encodeURIComponent(newActive)}`)
      } else if (routeRef.current?.view === 'session') {
        navigate('/workspaces')
      }
    }
  }, [navigate, removeMounted])

  const openPanel = useCallback((sessionId, { name, workspaceId, instance_id, instance_label }) => {
    if (!sessionId || !name) return
    const newKey = `${name}#${instance_id ?? '0'}`
    setWorkerPanelsBySession(prev => {
      const panels = prev[sessionId] || []
      if (panels.some(p => workerPanelInstanceKey(p) === newKey)) return prev
      return {
        ...prev,
        [sessionId]: [
          ...panels,
          {
            instance_id,
            instance_label,
            worker_name: name,
            workspaceId,
            size: PANEL_SIZE_DEFAULT,
            maximized: false,
            pinned: false,
            order: panels.length,
          },
        ],
      }
    })
    setFocusedPanelBySession(prev => ({ ...prev, [sessionId]: newKey }))
  }, [])

  const closePanel = useCallback((sessionId, instanceKey) => {
    if (!sessionId || !instanceKey) return
    const panels = workerPanelsBySession[sessionId] || []
    const idx = panels.findIndex(p => workerPanelInstanceKey(p) === instanceKey)
    if (idx === -1) return
    const nextPanels = panels.filter((_, i) => i !== idx).map((p, i) => ({ ...p, order: i }))
    setWorkerPanelsBySession(prev => ({ ...prev, [sessionId]: nextPanels }))
    setFocusedPanelBySession(prev => {
      if (prev[sessionId] !== instanceKey) return prev
      const nextKey = nextPanels.length > 0
        ? workerPanelInstanceKey(nextPanels[Math.min(idx, nextPanels.length - 1)])
        : null
      return { ...prev, [sessionId]: nextKey }
    })
  }, [workerPanelsBySession])

  const reorderPanel = useCallback((sessionId, instanceKey, direction) => {
    if (!sessionId || !instanceKey) return
    const panels = workerPanelsBySession[sessionId] || []
    const idx = panels.findIndex(p => workerPanelInstanceKey(p) === instanceKey)
    if (idx === -1) return
    const to = direction === 'left' ? idx - 1 : idx + 1
    if (to < 0 || to >= panels.length) return
    const next = panels.slice()
    const [moved] = next.splice(idx, 1)
    next.splice(to, 0, moved)
    setWorkerPanelsBySession(prev => ({
      ...prev,
      [sessionId]: next.map((p, i) => ({ ...p, order: i })),
    }))
  }, [workerPanelsBySession])

  const resizePanel = useCallback((sessionId, instanceKey, width) => {
    if (!sessionId || !instanceKey) return
    const clamped = Math.max(PANEL_SIZE_MIN, Math.min(PANEL_SIZE_MAX, width))
    setWorkerPanelsBySession(prev => {
      const panels = prev[sessionId] || []
      if (!panels.some(p => workerPanelInstanceKey(p) === instanceKey)) return prev
      return {
        ...prev,
        [sessionId]: panels.map(p => (workerPanelInstanceKey(p) === instanceKey ? { ...p, size: clamped } : p)),
      }
    })
  }, [])

  const toggleMaximize = useCallback((sessionId, instanceKey) => {
    if (!sessionId || !instanceKey) return
    setWorkerPanelsBySession(prev => {
      const panels = prev[sessionId] || []
      if (!panels.some(p => workerPanelInstanceKey(p) === instanceKey)) return prev
      return {
        ...prev,
        [sessionId]: panels.map(p => (workerPanelInstanceKey(p) === instanceKey ? { ...p, maximized: !p.maximized } : p)),
      }
    })
  }, [])

  const togglePin = useCallback((sessionId, instanceKey) => {
    if (!sessionId || !instanceKey) return
    setWorkerPanelsBySession(prev => {
      const panels = prev[sessionId] || []
      if (!panels.some(p => workerPanelInstanceKey(p) === instanceKey)) return prev
      return {
        ...prev,
        [sessionId]: panels.map(p => (workerPanelInstanceKey(p) === instanceKey ? { ...p, pinned: !p.pinned } : p)),
      }
    })
  }, [])

  const focusPanel = useCallback((sessionId, instanceKey) => {
    if (!sessionId || !instanceKey) return
    setFocusedPanelBySession(prev => ({ ...prev, [sessionId]: instanceKey }))
  }, [])

  const handleSelectWorker = useCallback((workerName, workspaceId, instanceId, instanceLabel) => {
    if (!activeSessionId) {
      // Queue the selection — activeSessionId may not be available yet
      pendingWorkerSelectionRef.current = { workerName, workspaceId, instanceId, instanceLabel }
      return
    }
    pendingWorkerSelectionRef.current = null
    openPanel(activeSessionId, { name: workerName, workspaceId, instance_id: instanceId, instance_label: instanceLabel })
  }, [activeSessionId, openPanel])

  const handleCloseWorkerPanel = useCallback(() => {
    if (!activeSessionId) return
    const panels = workerPanelsBySession[activeSessionId] || []
    if (panels.length === 0) return
    const focused = focusedPanelBySession[activeSessionId]
    const key = (focused != null && panels.some(p => workerPanelInstanceKey(p) === focused))
      ? focused
      : workerPanelInstanceKey(panels[panels.length - 1])
    closePanel(activeSessionId, key)
  }, [activeSessionId, workerPanelsBySession, focusedPanelBySession, closePanel])

  // ── Handle worker lifecycle events from SessionTab WS ─────────────────
  const handleWorkerEvent = useCallback((sessionId, event) => {
    console.log('[PIPELINE:HOPS] App.handleWorkerEvent: called', { type: event.type, sessionId, context_length: event.context_length, source: event.source })
    console.log('[TOKEN_PIPELINE] App.handleWorkerEvent: called', { type: event.type, sessionId, context_length: event.context_length, source: event.source })
    if (!sessionId) {
      console.warn('[TOKEN_PIPELINE] App.handleWorkerEvent: DROPPED — sessionId is falsy')
      return
    }
    setWorkerEvents(prev => {
      const events = prev[sessionId] || []
      // Use canonical dedup key: normalize worker_message/assistant_message/final_response
      // variants to 'final_response' so the same logical event arriving with different
      // WS type values (e.g. worker:assistant_message vs worker:worker_message) is caught.
      // Dedup key helper: canonical type + timestamp + instance identity (when present)
      const evtKey = (e) => {
        const eRawType = e.type?.replace('worker:', '') || ''
        const eCanonicalType = (
          eRawType === 'worker_message' ||
          eRawType === 'final_response' ||
          eRawType === 'assistant_message'
        ) ? 'final_response' : eRawType
        const instancePart =
          (e.instance_id != null ? `|i${e.instance_id}` : '') +
          (e.instance_label ? `|l${e.instance_label}` : '')
        // Backend tool_call_id (when present) distinguishes sibling tool events
        // that share a type AND a timestamp; absent → key is unchanged.
        const eToolCallId = e.data?.tool_call_id
        const toolCallPart =
          (typeof eToolCallId === 'string' && eToolCallId) ? '|tc' + eToolCallId : ''
        return eCanonicalType + '|' + (e.timestamp || '') + instancePart + toolCallPart
      }
      const key = evtKey(event)
      const incomingVisible = isWorkerEventRenderable(event)
      // Only renderable stored events can block a duplicate — an earlier empty
      // placeholder must not consume the dedup key, otherwise the full-content
      // message for the same logical event is wrongly dropped. Non-renderable
      // incoming events are always stored (the panel needs them for the live
      // ctx counter and token updates), never blocked.
      if (incomingVisible && events.some(e => {
        if (!isWorkerEventRenderable(e)) return false
        return evtKey(e) === key
      })) {
        console.log('[TOKEN_PIPELINE] App.handleWorkerEvent: DEDUPED event', { type: event.type, key })
        return prev  // dedup
      }
      // Cap at 500 events per session (trim oldest)
      const updated = [...events, event]
      if (updated.length > 500) {
        return { ...prev, [sessionId]: updated.slice(-500) }
      }
      console.log('[PIPELINE:HOPS] App.handleWorkerEvent: stored event', { type: event.type, sessionId, count: updated.length })
      console.log('[TOKEN_PIPELINE] App.handleWorkerEvent: stored event', { type: event.type, sessionId, count: updated.length })
      return { ...prev, [sessionId]: updated }
    })
  }, [])

  const handleSessionSaved = useCallback((sessionId) => {
    // Refresh sessions list
    hubSend('list_sessions')
  }, [hubSend])

  const handleNewSessionCreated = useCallback((sessionId, sessionName) => {
    // SessionTab created a brand-new session (tab WS session_loaded).
    if (!sessionId) return
    const ws = currentWsRef.current
    if (!ws) return
    const st = useSessionTabsStore.getState()
    if (!st.byWorkspace[ws]?.tabs.some(t => t.sessionId === sessionId)) {
      st.openTab(ws, { sessionId, title: sessionName || nameFromStore(sessionId) })
    }
    st.setActiveTab(ws, sessionId)
    if (sessionName) {
      useStore.getState().updateSessionName(sessionId, sessionName)
    }
    // Refresh the sidebar so the new session appears in the list.
    hubSend('list_sessions')
    navigate(`/workspace/${ws}/session/${encodeURIComponent(sessionId)}`)
  }, [hubSend, navigate])

  // ── Handle tab session adoption (intentional replacement) ─────────────
  // Called by SessionTab when a session_loaded flagged `replacement: true`
  // rebinds the ACTIVE tab to a NEW session id (workspace switch via
  // apply_config). Replace the old tab entry and follow the new session.
  const handleSessionAdopted = useCallback((oldSessionId, newSessionId) => {
    if (!newSessionId || newSessionId === oldSessionId) return
    const ws = sessionWorkspacesRef.current[newSessionId] || currentWsRef.current
    if (!ws) return
    const st = useSessionTabsStore.getState()
    if (oldSessionId) {
      st.closeTab(ws, oldSessionId)
      removeMounted(ws, oldSessionId)
    }
    if (!st.byWorkspace[ws]?.tabs.some(t => t.sessionId === newSessionId)) {
      st.openTab(ws, { sessionId: newSessionId, title: nameFromStore(newSessionId) })
    }
    st.setActiveTab(ws, newSessionId)
    hubSend('list_sessions')
    navigate(`/workspace/${ws}/session/${encodeURIComponent(newSessionId)}`)
  }, [hubSend, navigate, removeMounted])

  const handleOpenNewTab = useCallback((sessionId, sessionName) => {
    // Called by SessionTab when a workspace switch creates a NEW session
    // while the active tab keeps the old session. Opens a fresh tab.
    if (!sessionId) return
    const ws = currentWsRef.current
    if (!ws) return
    const st = useSessionTabsStore.getState()
    if (!st.byWorkspace[ws]?.tabs.some(t => t.sessionId === sessionId)) {
      st.openTab(ws, { sessionId, title: sessionName || nameFromStore(sessionId) })
    }
    st.setActiveTab(ws, sessionId)
    // Initialize store slices for the new session (keyed by sessionId)
    useStore.getState().setSessionMode(sessionId, localStorage.getItem('lastSessionMode') || 'engineer')
    useStore.getState().setTabRunningState(sessionId, false)
    if (sessionName) {
      useStore.getState().updateSessionName(sessionId, sessionName)
    }
    hubSend('list_sessions')
    navigate(`/workspace/${ws}/session/${encodeURIComponent(sessionId)}`)
  }, [hubSend, navigate])

  // ── Tab action registry (for save from SessionTab) ────────────────────
  const handleRegisterTab = useCallback((tabId, actions) => {
    tabActionsRef.current[tabId] = actions
    // load_session is sent by the tab's own onopen (deduped); do not send here.
  }, [])

  // ── R7 BOOT restore: hydrate the persisted strip for the boot workspace ──
  useEffect(() => {
    if (hydratedRef.current) return
    const initialRoute = routeRef.current
    let bootWs = null
    if (initialRoute?.view === 'workspace') {
      bootWs = initialRoute.id
    } else if (initialRoute?.view === 'session') {
      const target = initialRoute.id
      // Nested route (#/workspace/:wsId/session/:sid) carries the workspace
      // explicitly — use it directly instead of searching persisted strips.
      if (initialRoute.workspaceId) {
        bootWs = initialRoute.workspaceId
      } else {
        try {
          const keys = Object.keys(localStorage)
          const findWs = (sid) => {
            for (const key of keys) {
              if (!key.startsWith(TABS_PREFIX)) continue
              const parsed = JSON.parse(localStorage.getItem(key) || 'null')
              if (parsed?.tabs?.some(t => t.sessionId === sid)) return key.slice(TABS_PREFIX.length)
            }
            return null
          }
          bootWs = findWs(target)
          if (!bootWs) {
            // Legacy migration source: old global activeSessionId key
            const legacy = localStorage.getItem('activeSessionId')
            if (legacy === target) bootWs = findWs(legacy)
          }
        } catch {
          // malformed localStorage — fall through to open_sessions flow
        }
      }
    }
    if (bootWs) {
      const entry = useSessionTabsStore.getState().hydrate(bootWs)
      bootWsRef.current = bootWs
      if (entry.activeSessionId && initialRoute?.view !== 'session') {
        // Re-persist (no-op when already hydrated); keeps legacy key in sync.
        useSessionTabsStore.getState().setActiveTab(bootWs, entry.activeSessionId)
      }
    }
    hydratedRef.current = true
  }, [])

  // ── Restore per-session worker panels from localStorage ───────────────
  // Runs once, AFTER the R7 boot hydration (the tab store is still empty when
  // the useState initializers above run, so boot-time restore cannot happen
  // there). Merges saved panels/focused keys for every session that already
  // has a tab, only ADDING sessions that are not yet in memory (no clobber).
  useEffect(() => {
    if (panelsRestoredRef.current) return
    panelsRestoredRef.current = true
    try {
      const tabState = useSessionTabsStore.getState()
      const sessionIds = new Set()
      Object.values(tabState.byWorkspace || {}).forEach(we => {
        (we?.tabs || []).forEach(t => {
          if (t?.sessionId) sessionIds.add(t.sessionId)
        })
      })
      sessionIds.forEach(sid => {
        const saved = localStorage.getItem(WORKER_PANELS_PREFIX + sid)
        if (saved) {
          try {
            const parsed = JSON.parse(saved)
            if (Array.isArray(parsed)) {
              const panels = parsed
                .filter(p => p && typeof p === 'object' && p.worker_name)
                .map(normalisePersistedPanel)
              if (panels.length > 0) {
                setWorkerPanelsBySession(prev => (prev[sid] ? prev : { ...prev, [sid]: panels }))
              }
            }
          } catch {
            // malformed entry — ignore
          }
        }
        const focused = localStorage.getItem(WORKER_PANELS_PREFIX + sid + '.focused')
        if (focused != null) {
          setFocusedPanelBySession(prev => (prev[sid] != null ? prev : { ...prev, [sid]: focused }))
        }
      })
    } catch {
      // localStorage unavailable — memory state still works this session
    }
  }, [])

  // ── Hydrate the strip whenever we land on a workspace route ───────────
  useEffect(() => {
    if (route?.view === 'workspace' && route.id) {
      useSessionTabsStore.getState().hydrate(route.id)
      lastKnownWorkspaceRef.current = route.id
    }
  }, [route])

  // ── Deep-link membership validation ───────────────────────────────────
  // A bare session deep link (#/session/<id>) carries no workspace, so the
  // activation effect below would otherwise open a tab for ANY id — including
  // one that does not belong to the workspace we resolved. Probe
  // /api/session/list for that workspace first (tri-state, see sessionLookup).
  // A refusal redirects to the workspace SELECTOR, never to a workspace route:
  // the workspace id in such a URL is itself client-supplied, so adopting it
  // would only move the same trust problem one hop downstream.
  useEffect(() => {
    if (route?.view !== 'session' || !route.id) return
    const sid = route.id
    const ws = currentWs || bootWsRef.current || null
    if (!ws) return   // no workspace resolved yet — nothing to validate against
    const key = `${ws}:${sid}`
    if (deepLinkVerdictsRef.current[key] !== undefined) return
    // A tab already open for this session is proof of membership from an
    // authoritative source (sessions_list / session_loaded): never re-probe it
    // and never retract a tab the user is already looking at.
    const openTabs = useSessionTabsStore.getState().byWorkspace?.[ws]?.tabs || []
    if (openTabs.some(t => t.sessionId === sid)) {
      deepLinkVerdictsRef.current[key] = true
      return
    }
    deepLinkVerdictsRef.current[key] = 'pending'
    let cancelled = false
    isSessionInWorkspace(ws, sid).then(verdict => {
      if (cancelled) return
      const resolved = verdict === true ? true : verdict === false ? false : null
      deepLinkVerdictsRef.current[key] = resolved
      if (resolved === false) {
        console.warn(`[App] deep link refused: session ${sid} is not in workspace ${ws}`)
        navigate('/workspaces')
      }
      setDeepLinkTick(t => t + 1)
    })
    return () => {
      cancelled = true
      // Still undecided (StrictMode double-mount / deps changed): drop the
      // marker so the next run re-probes instead of deadlocking the gate.
      if (deepLinkVerdictsRef.current[key] === 'pending') delete deepLinkVerdictsRef.current[key]
    }
  }, [route, currentWs, navigate])

  // ── Route-driven tab activation ───────────────────────────────────────
  // The session route (#/session/<id>) is the single entry point for opening
  // a session: if a tab for that session already exists, activate it;
  // otherwise create one (lazily — strip entry only until it becomes active).
  useEffect(() => {
    if (route?.view === 'session' && route.id) {
      // (b) Learn the workspace from the loaded session config when we don't
      // know it yet (deep link where the tab's own session_loaded hasn't come).
      const cfg = routeSessionConfig
      if (cfg?.config?.workspace_path && !sessionWorkspacesRef.current[route.id]) {
        const wsPath = cfg.config.workspace_path
        const match = workspaceList.find(w => w.root === wsPath || w.path === wsPath)
        if (match) {
          sessionWorkspacesRef.current[route.id] = match.id
          lastKnownWorkspaceRef.current = match.id
        }
      }
      // (a) Ensure the tab exists and is active in the owning workspace.
      const ws = currentWs || bootWsRef.current || null
      if (ws) {
        // Re-read after hydrate: zustand's set() produces a NEW state object,
        // so a snapshot taken before hydrate cannot see the newly added workspace.
        const st0 = useSessionTabsStore.getState()
        if (!st0.byWorkspace[ws]) st0.hydrate(ws)
        const st = useSessionTabsStore.getState()
        /* A restored URL is not a request to reopen a closed tab. F5 keeps
         * #/workspace/<ws>/session/<id> in the address bar, so this effect ran
         * on every reload and called openTab() — which ALSO retracted the
         * dismissal, erasing the operator's decision for good. #613 guarded the
         * open_sessions merge and missed this second door. Honour the decision
         * and leave the session view: the strip is what they chose to keep. */
        if (st.isDismissed(ws, route.id)) {
          navigate(`/workspace/${encodeURIComponent(ws)}`)
          return
        }
        if (!st.byWorkspace[ws].tabs.some(t => t.sessionId === route.id)) {
          // (c) Deep-link admission: only CREATE a tab once the membership probe
          // has confirmed the session belongs to this workspace. Undecidable
          // probes (null) fail OPEN = historical behaviour; an already-open tab
          // is never refused here (the probe is skipped for it).
          const verdict = deepLinkVerdictsRef.current[`${ws}:${route.id}`]
          if (verdict !== true && verdict !== null) return
          // restoreTab: this is restoration, not the operator asking.
          st.restoreTab(ws, { sessionId: route.id, title: nameFromStore(route.id) })
        }
        st.setActiveTab(ws, route.id)
      }
    } else if (route?.view === 'workspace') {
      lastKnownWorkspaceRef.current = route.id
    }
  }, [route, workspaceKnownTick, routeSessionConfig, currentWs, deepLinkTick, navigate])

  // ── Keep-mounted session deck lifecycle ───────────────────────────────
  // Sessions activated on the session layer stay mounted (hidden when not
  // active) so tab switches preserve their state instead of remounting.
  // Leaving the session layer clears the deck — every pane unmounts and the
  // next session entry mounts fresh/lazy again. Entries are pruned whenever
  // the underlying tab disappears (closed/adopted/deleted).
  useEffect(() => {
    if (route?.view !== 'session') {
      setMountedSessions({})
      return
    }
    if (!route.id || !currentWs) return
    setMountedSessions(prev => {
      const live = new Set(
        (useSessionTabsStore.getState().byWorkspace[currentWs]?.tabs || []).map(t => t.sessionId)
      )
      const pruned = (prev[currentWs] || []).filter(id => live.has(id))
      const next = pruned.includes(route.id) ? pruned : [...pruned, route.id]
      const prevWs = prev[currentWs]
      if (
        prevWs &&
        prevWs.length === next.length &&
        prevWs.every((id, i) => id === next[i])
      ) {
        return prev
      }
      if (next.length === 0) {
        if (prevWs === undefined) return prev
        const rest = { ...prev }
        delete rest[currentWs]
        return rest
      }
      return { ...prev, [currentWs]: next }
    })
  }, [route?.view, route?.id, currentWs])

  // ── Persist worker panels state to localStorage (per session) ───────────
  useEffect(() => {
    Object.entries(workerPanelsBySession).forEach(([sid, panels]) => {
      try {
        localStorage.setItem(WORKER_PANELS_PREFIX + sid, JSON.stringify(panels))
      } catch {
        // ignore quota / security errors — memory state still works this session
      }
    })
  }, [workerPanelsBySession])

  // Focused key per session: null → remove the focused key entirely.
  useEffect(() => {
    Object.entries(focusedPanelBySession).forEach(([sid, key]) => {
      try {
        if (key == null) {
          localStorage.removeItem(WORKER_PANELS_PREFIX + sid + '.focused')
        } else {
          localStorage.setItem(WORKER_PANELS_PREFIX + sid + '.focused', key)
        }
      } catch {
        // ignore
      }
    })
  }, [focusedPanelBySession])

  // One-time migration: drop the legacy global 'workerPanelState' key.
  useEffect(() => {
    try {
      localStorage.removeItem('workerPanelState')
    } catch {
      // ignore
    }
  }, [])

  // ── Clean up stale keys when sessions are removed from tabs ───────────
  useEffect(() => {
    const activeSessionIds = new Set(tabs.map(t => t.sessionId).filter(Boolean))
    // Remember every session id ever seen in tabs. The LS sweep below only
    // removes keys for sessions that were seen at least once and are gone
    // now, so a mount-time run with empty/stale tabs can never wipe other
    // (not yet hydrated) workspaces' panel state.
    activeSessionIds.forEach(sid => tabsSeenOnceRef.current.add(sid))
    setWorkerPanelsBySession(prev => {
      const stale = Object.keys(prev).filter(id => !activeSessionIds.has(id))
      if (stale.length === 0) return prev
      const next = { ...prev }
      stale.forEach(id => delete next[id])
      return next
    })
    setFocusedPanelBySession(prev => {
      const stale = Object.keys(prev).filter(id => !activeSessionIds.has(id))
      if (stale.length === 0) return prev
      const next = { ...prev }
      stale.forEach(id => delete next[id])
      return next
    })
    // Remove persisted per-session keys for sessions that no longer have tabs.
    // Skipped until at least one tab has been observed (mount runs with empty
    // tabs must not wipe freshly-restored localStorage).
    if (tabsSeenOnceRef.current.size > 0) {
      Object.keys(localStorage).forEach(key => {
        if (!key.startsWith(WORKER_PANELS_PREFIX)) return
        const sid = key.slice(WORKER_PANELS_PREFIX.length).replace(/\.focused$/, '')
        if (tabsSeenOnceRef.current.has(sid) && !activeSessionIds.has(sid)) {
          localStorage.removeItem(key)
        }
      })
    }
  }, [tabs])

  // ── Flush any pending worker selection once activeSessionId becomes available ──
  useEffect(() => {
    const pending = pendingWorkerSelectionRef.current
    if (pending && activeSessionId) {
      pendingWorkerSelectionRef.current = null
      openPanel(activeSessionId, {
        name: pending.workerName,
        workspaceId: pending.workspaceId,
        instance_id: pending.instanceId,
        instance_label: pending.instanceLabel,
      })
    }
  }, [activeSessionId, openPanel])

  // ── Fetch logging config (callable for retry) ─────────────────────────
  const fetchLoggingConfig = useCallback(() => {
    setLoggingConfigError(null)
    fetch(apiUrl('/api/logging/config'))
      .then(res => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`)
        return res.json()
      })
      .then(data => setLoggingConfig(data))
      .catch(err => {
        console.error('Failed to fetch logging config:', err)
        setLoggingConfigError(err.message || 'Failed to load')
      })
  }, [])

  // ── Poll backend health (drives the backend-down + degraded-Docker banners) ─
  // Two-step probe, run on mount then every 10s:
  //   Step 1  GET /api/health           — liveness only. A fetch failure or
  //             non-200 means the backend itself is down → the
  //             "Backend not running" banner.
  //   Step 2  GET /api/health/containers — only when Step 1 succeeded. A 200
  //             renders the structured docker payload (available/reason/hint);
  //             a failure here leaves Docker "unverified" (no banner, no raw
  //             error text) — the backend is up, so the backend-down banner
  //             would be wrong.
  // The ref guard skips a poll tick while the previous request is still in
  // flight, so polls never overlap.
  const checkBackendHealth = useCallback(async () => {
    if (healthInFlightRef.current) return
    healthInFlightRef.current = true
    try {
      // Step 1: backend liveness
      const healthRes = await fetch(apiUrl('/api/health'))
      if (!healthRes.ok) throw new Error(`HTTP ${healthRes.status}`)
      try {
        // Step 2: structured Docker availability (only when the backend is up)
        const res = await fetch(apiUrl('/api/health/containers'))
        if (!res.ok) throw new Error(`HTTP ${res.status}`)
        setDockerHealth(await res.json())
      } catch (err) {
        // Backend is up but the containers probe failed → Docker unverified.
        // Deliberately NOT backendDown: no banner, no raw error text.
        console.error('Failed to fetch Docker health:', err)
        setDockerHealth(null)
      }
      setBackendDown(false)
      // Recovery re-arms the "Backend not running" banner for a future outage.
      setBackendBannerDismissed(false)
    } catch (err) {
      console.error('Failed to fetch backend health:', err)
      setDockerHealth(null)
      setBackendDown(true)
    } finally {
      healthInFlightRef.current = false
    }
  }, [])

  useEffect(() => {
    checkBackendHealth()
    const interval = setInterval(checkBackendHealth, 10000)
    return () => clearInterval(interval)
  }, [checkBackendHealth])

  // ── First-run wizard: fetch onboarding status once on mount ────────────
  // null (fetch failed / non-OK) keeps the wizard hidden — the backend-down
  // banner already covers an unreachable backend.
  useEffect(() => {
    let cancelled = false
    fetch(apiUrl('/api/onboarding/status'))
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`)
        return res.json()
      })
      .then((data) => {
        if (!cancelled) setOnboardingDone(data.onboarding_complete === true)
      })
      .catch((err) => {
        console.error('Failed to fetch onboarding status:', err)
      })
    return () => {
      cancelled = true
    }
  }, [])

  // ── Fetch initial logging config on mount ─────────────────────────────
  useEffect(() => {
    fetchLoggingConfig()
  }, [fetchLoggingConfig])

  // ── Persist active session ID in localStorage (legacy key, still written;
  //    the new tm.sessionTabs.<ws> entry is the source of truth) ─────────
  useEffect(() => {
    if (activeSessionId) {
      localStorage.setItem('activeSessionId', activeSessionId)
    }
    // Don't clear on unmount/mount — the old key must survive page reload
    // so the open_sessions handler can read it before any tab is active.
  }, [activeSessionId])

  // ── Docker availability (tri-state, mirrors workspaceStore) ──────────
  // null while loading; true/false from the health payload. Tolerates both
  // the legacy flat string ("reachable"/other) and the structured dispatch
  // shape ({"available": bool, "reason": ..., "hint": ...}).
  const dockerInfo = dockerHealth?.docker
  const dockerAvailable =
    dockerHealth === null
      ? null
      : typeof dockerInfo === 'string'
        ? dockerInfo === 'reachable'
        : dockerInfo
          ? dockerInfo.available === true
          : false
  const dockerHint =
    dockerInfo && typeof dockerInfo === 'object' ? dockerInfo.hint : null
  // Only the actionable hint is shown — never raw error text. Fall back to a
  // still-actionable generic line when the hint is missing/empty (the banner
  // already prefixes "⚠ Docker unavailable — ").
  const degradedText =
    dockerHint && typeof dockerHint === 'string' && dockerHint.trim()
      ? dockerHint
      : 'see the backend startup log for details'
  // Docker is OPTIONAL (W8): the backend's cached probe ships a one-line
  // "Docker not available - optional: <reason>" note. Show that single chip
  // instead of a resolution hint when it is present.
  const dockerOptionalNote =
    dockerHealth?.docker_availability?.available === false
      && typeof dockerHealth.docker_availability.note === 'string'
      && dockerHealth.docker_availability.note.trim()
      ? dockerHealth.docker_availability.note
      : null

  // Keep-mounted session deck: every tab activated on the session layer
  // stays mounted (hidden unless it is the active one), so switching tabs
  // preserves per-session state without unmount/remount churn. The active
  // session is always in the deck (first activation mounts immediately).
  const deckSessions = tabs
    .filter(t => t.sessionId === activeSessionId || (mountedSessions[currentWs] || []).includes(t.sessionId))
    .map(t => t.sessionId)

  // ── Render ────────────────────────────────────────────────────────────
  return (
    <div className="app-container">
      {backendDown && !backendBannerDismissed && (
        <div className="docker-health-banner" role="alert">
          <span className="docker-health-banner-text">Backend not running — check logs/backend_startup.log</span>
          <button
            className="docker-health-banner-dismiss"
            onClick={() => setBackendBannerDismissed(true)}
            aria-label="Dismiss"
          >
            ✕
          </button>
        </div>
      )}
      {!backendDown && dockerAvailable === false && (
        <div className="docker-health-banner" role="alert">
          {dockerOptionalNote ? `⚠ ${dockerOptionalNote}` : `⚠ Docker unavailable — ${degradedText}`}
        </div>
      )}
      <div className="app-main">
        <div className="app-center tab-content-area">
          <LayerNav route={route} workspaceLabel={layerNavWorkspaceLabel} sessionLabel={layerNavSessionLabel} />
          {/* Per-workspace session tab strip (frontend-only state).
              Only shown on workspace/session views — never on the selector. */}
          {route?.view !== 'selector' && currentWs && tabs.length > 0 && (
            <TabBar
              tabs={tabs.map(t => ({ id: t.sessionId, name: t.title }))}
              activeTabId={activeSessionId}
              onSelectTab={(id) => {
                useSessionTabsStore.getState().setActiveTab(currentWs, id)
                navigate(`/workspace/${currentWs}/session/${encodeURIComponent(id)}`)
              }}
              onCloseTab={(id) => handleCloseTab(currentWs, id)}
              onNewTab={() => navigate(`/workspace/${encodeURIComponent(currentWs)}`)}
              onLoggingClick={() => setShowLoggingPanel(true)}
              runningStates={tabRunningStates}
            />
          )}

          {/* Keep-mounted session deck (own WebSocket per pane). Rendered
              only while actually ON a session route — on the workspace route
              the strip is visible but no session body mounts. Tabs activated
              on this layer stay mounted (hidden via .session-tab-pane-hidden)
              so switching tabs preserves each session's in-memory state;
              leaving the session layer unmounts the whole deck. */}
          {route?.view === 'session' && currentWs && activeTab && tabs.length > 0 && (
            <div className="tab-wrapper">
              {deckSessions.map(sid => (
                <div
                  key={sid}
                  className={
                    sid === activeSessionId
                      ? 'session-tab-pane'
                      : 'session-tab-pane session-tab-pane-hidden'
                  }
                >
                  <SessionTab
                    sessionId={sid}
                    tabId={`tab-${sid}`}
                    hubReady={hubReady}
                    isActive={sid === activeSessionId}
                    staggerMs={0}
                    loadOnConnect={true}
                    onClose={() => handleCloseTab(currentWs, sid)}
                    onNewSession={handleNewSessionCreated}
                    onSessionAdopted={(newId) => handleSessionAdopted(sid, newId)}
                    onOpenNewTab={handleOpenNewTab}
                    onSessionSaved={handleSessionSaved}
                    onRegister={handleRegisterTab}
                    onSessionRenamed={handleSessionRenamed}
                    selectedWorker={selectedWorkerFor(sid)}
                    onSelectWorker={handleSelectWorker}
                    onClearWorker={handleCloseWorkerPanel}
                    onWorkerEvent={handleWorkerEvent}
                    onLoggingConfigChanged={(config) => setLoggingConfig(config)}
                    onWorkspaceKnown={handleWorkspaceKnown}
                    routeWorkspaceId={route?.workspaceId || null}
                  />
                </div>
              ))}
            </div>
          )}

          {/* Route views */}
          {route?.view === 'workspace' && <WorkspaceDetailPage workspaceId={route.id} />}
          {route?.view === 'selector' && <WorkspaceSelector />}
          {route?.view === 'session' && !tabs.some((t) => t.sessionId === route.id) && (
            <div className="session-loading-placeholder">Loading session…</div>
          )}
        </div>

        {/* Logging Panel — toggle via button above */}
        {showLoggingPanel && (
          <LoggingPanel
            config={loggingConfig}
            configError={loggingConfigError}
            onRetry={fetchLoggingConfig}
            onSaveConfig={async (configPayload) => {
              const res = await fetch(apiUrl('/api/logging/config'), {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(configPayload),
              })
              if (!res.ok) throw new Error(`HTTP ${res.status}`)
              const data = await res.json()
              setLoggingConfig(data.config || data)
              return data.config || data
            }}
            onClose={() => setShowLoggingPanel(false)}
          />
        )}

        {/* Worker Panel Area — multi-panel sidebar for worker event logs */}
        <WorkerPanelArea
          sessionId={activeSessionId}
          workspaceId={currentWs}
          panels={workerPanelsBySession[activeSessionId] || []}
          focusedKey={focusedPanelBySession[activeSessionId] || null}
          eventsByKey={routedEvents}
          onClose={(key) => closePanel(activeSessionId, key)}
          onFocus={(key) => focusPanel(activeSessionId, key)}
          onResize={(key, w) => resizePanel(activeSessionId, key, w)}
          onToggleMaximize={(key) => toggleMaximize(activeSessionId, key)}
          onTogglePin={(key) => togglePin(activeSessionId, key)}
          onMoveLeft={(key) => reorderPanel(activeSessionId, key, 'left')}
          onMoveRight={(key) => reorderPanel(activeSessionId, key, 'right')}
        />

      </div>

      {/* First-run setup wizard — last child of .app-container */}
      {onboardingDone === false && (
        <OnboardingWizard
          onFinished={() => setOnboardingDone(true)}
          sendCommand={wizardSend}
        />
      )}
    </div>
  )
}
