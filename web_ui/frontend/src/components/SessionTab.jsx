/*
 * SessionTab.jsx
 *
 * Self-contained session tab with its own WebSocket connection.
 * Each tab creates a separate bridge on the backend, enabling
 * independent session interaction per tab.
 *
 * Props:
 *   sessionId  — existing session to load, or null for a fresh session
 *   onClose    — called when the user or backend closes this tab
 *   onSessionSaved — called with (sessionId) so App can track new sessions
 *   onNewSession   — called with (sessionId) when a new session is created
 *
 * State (session-scoped — in Zustand store, sub-step 2.2):
 *   status, history, tokensIn/Out, contextLength, isRunning, config,
 *   providers, availableTools — keyed by sessionId, read via selectors
 *
 * Child components receive session state as props sourced from store
 * selectors; prop-drilling removal is sub-step 2.4.
 */

import React, { useEffect, useMemo, useRef, useState, useCallback } from 'react'
import useStore, { usePermissionVocab } from '../store/useStore'
import { entriesFor, isEntryMap } from '../data/permissionVocab'
import useSessionTabsStore from '../sessionTabsStore'
import ChatPanel from './ChatPanel'
import QueryBar from './QueryBar'
import StatusBar from './StatusBar'
import ConfigPanel from './ConfigPanel'
import SecurityDialog from './SecurityDialog'
import SessionSidebar from './SessionSidebar'
import { wsUrl } from '../apiBase'
import { attachLocalImagePreviews } from '../utils/pastedImagePreviews'

const CONFIG_PANEL_MIN_WIDTH = 200
const CONFIG_PANEL_MAX_WIDTH = 500

/* ── Command-envelope redaction for logs ──
 *
 * sendCommand logs every envelope it sends. Ordinary payloads are tiny, but a
 * pasted-image turn carries the pictures THEMSELVES (base64, up to ~13 MiB of
 * text for a full 4-image / 10 MiB turn). Logging that would flood devtools and
 * copy raw picture bytes into any captured console log, so an `images` list is
 * reduced to a shape-only summary. Every other field is logged verbatim, so
 * debugging a command is unchanged.
 */
export function redactCommandForLog(envelope) {
  if (!envelope || !Array.isArray(envelope.images)) return envelope
  return {
    ...envelope,
    images: envelope.images.map((img) => ({
      media_type: img?.media_type,
      width: img?.width,
      height: img?.height,
      data_url: typeof img?.data_url === 'string' ? `<${img.data_url.length} chars>` : img?.data_url,
    })),
  }
}
const CONFIG_PANEL_DEFAULT_WIDTH = 280

/* ── Reconnect replay: how long a queued command waits for the session ──
 * A command queued while the socket was down is replayed only once the NEW
 * connection has a session (session_loaded), because the backend's per-
 * connection bridge holds no session until load_session / new_session has
 * been processed. If that confirmation never arrives (server dead, load_error,
 * a session that no longer exists), the queue must not strand, so a timer
 * armed on open replays it anyway. 3000 ms is a short, human-scale grace
 * period: well inside the composer's own 10 s 'No confirmation' notice, and
 * long enough for a healthy backend to answer load_session on a local socket.
 */
const PENDING_REPLAY_SAFETY_MS = 3000

// ── Fix 3a: stable empty array + memoized equality for sessionMessages ──
// SessionTab re-renders on ANY store slice change (status, tokens, etc.);
// without a stable messages reference, React.memo(ChatPanel) is defeated and
// ChatPanel re-renders (and re-runs its scroll effects) on every update.
const EMPTY_MESSAGES = []
// Chat messages carry no id/message_id in this app (verified: only session /
// workspace metadata has ids). The previous version only compared role +
// content of the FIRST and LAST message, so a change in the MIDDLE of the list
// was invisible: inserting a message (e.g. a system notice) anywhere between
// the first and last element left length, first and last identical, the
// equality fn returned true and the selector handed back the stale array —
// ChatPanel never rendered the new message.  Hence the full walk below.
// It is deliberately allocation-free (no joined string / hash / JSON dump):
// this runs as the zustand equality fn on every store update, i.e. once per
// streamed token, so it must stay a cheap early-exit loop.
function messagesEqual(a, b) {
  if (a === b) return true
  if (!a || !b) return false
  const len = a.length
  if (len !== b.length) return false
  for (let i = 0; i < len; i++) {
    const ma = a[i]
    const mb = b[i]
    if (ma === mb) continue
    // One side empty/undefined: differ unless BOTH are (handled above).
    if (!ma || !mb) return false
    if (
      ma.role !== mb.role ||
      ma.content !== mb.content ||
      ma.is_system_notification !== mb.is_system_notification ||
      ma.is_final !== mb.is_final ||
      ma.is_summary !== mb.is_summary ||
      ma.client_only !== mb.client_only ||
      ma.is_streaming !== mb.is_streaming ||
      ma.response_type !== mb.response_type
    ) {
      return false
    }
  }
  return true
}

// ────────────────────────────────────────────────────────────────────────────
// Initial per-tab state
// ────────────────────────────────────────────────────────────────────────────
// Session-scoped initial values now live in the Zustand store
// (see DEFAULT_SESSION_CONFIG / DEFAULT_SESSION_STATE in useStore.js).

// ────────────────────────────────────────────────────────────────────────────
// Component
// ────────────────────────────────────────────────────────────────────────────
function SessionTab({ sessionId, tabId, hubReady, staggerMs = 0, loadOnConnect = true, isActive = false, onClose, onNewSession, onOpenNewTab, onSessionSaved, onRegister, onSessionRenamed, onSessionAdopted, selectedWorker, onSelectWorker, onWorkerEvent, onWorkspaceKnown, onLoggingConfigChanged, routeWorkspaceId }) {
  const [currentSessionId, setCurrentSessionId] = useState(sessionId)
  const [isRenaming, setIsRenaming] = useState(false)
  const renameInputRef = useRef(null)
  const [showDeleteConfirm, setShowDeleteConfirm] = useState(false)
  const [sidebarOpen, setSidebarOpen] = useState(false) // session details slide-out panel
  const deleteConfirmRef = useRef(null)
  const currentSessionIdRef = useRef(currentSessionId)
  const [workspaceId, setWorkspaceId] = useState(null) // session metadata; no store slice yet (kept local)
  const wsRef = useRef(null)
  const closedRef = useRef(false)  // prevent double-close
  const tabConnectingRef = useRef(false)  // prevent StrictMode duplicate
  const pendingCommandsRef = useRef([])  // queued commands for retry
  // Reconnect replay: armed in ws.onopen while commands are queued, cleared
  // by the flush (see flushPendingCommands).
  const pendingReplayTimerRef = useRef(null)
  const connectSessionWsRef = useRef(null)  // ref to avoid circular deps in sendCommand
  /* The tab's own channel, as ONE three-state value: 'connecting' (this
   * component has not had its socket open yet), 'open', 'down' (closed;
   * a reconnect attempt stays 'down' so the UI never claims a channel it
   * does not have). `wsConnected` is DERIVED from it, never stored: a
   * second stored copy of the same channel is exactly how the UI starts
   * lying -- one write updates the boolean and not the state, or vice
   * versa. */
  const [connectionState, setConnectionState] = useState('connecting')
  const wsConnected = connectionState === 'open'
  const [defaultConfigSaveStatus, setDefaultConfigSaveStatus] = useState(null) // null | 'ok' | 'error'
  const [securityPrompt, setSecurityPrompt] = useState(null) // null | { request_id, tool_name, capabilities, ... }
  const [containerRebuildResult, setContainerRebuildResult] = useState(null) // null | { status, buildLog }
  /* The latest query_accepted / query_rejected frame, handed DOWN to QueryBar,
   * which owns the composer draft: a send is confirmed only by an ack
   * correlated on client_msg_id. The frames arrive here because this component
   * owns the socket; a fresh object per frame is what makes the consumer's
   * effect fire. */
  const [queryOutcome, setQueryOutcome] = useState(null) // null | { client_msg_id, outcome, reason }
  const [sessionReady, setSessionReady] = useState(false) // true after session_loaded confirms session is ready
  // Fix 3b: stale-session recovery (backend restart). staleSessionRef gates
  // sendCommand (must be a ref — sendCommand is a []-deps callback); the state
  // drives banner rendering. pendingAdoptRef stashes the replacement session
  // the backend created for the dead id so 'Start New Session' can adopt it
  // through the same acceptance path a fresh tab uses.
  const [staleSession, setStaleSession] = useState(false)
  const staleSessionRef = useRef(false)
  const pendingAdoptRef = useRef(null)
  // Fix 3C: brief pulse on the existing recovery banner when a send is blocked
  // by the stale-session gate, so a dead click gives visible feedback.
  const [staleClickPulse, setStaleClickPulse] = useState(false)
  const staleClickPulseTimerRef = useRef(null)
  useEffect(() => () => clearTimeout(staleClickPulseTimerRef.current), [])
  // Fix 4d: set while awaiting the reply to a recovery new_session (load_error
  // path). The reply carries a DIFFERENT id than the dead one this tab was
  // waiting for — the flag makes the handler accept it via the normal path
  // instead of re-triggering stale-session detection.
  const expectingNewSessionRef = useRef(false)
  const [isDeferred, setIsDeferred] = useState(false) // true = load skipped; waiting for activation
  const [totalMessages, setTotalMessages] = useState(0) // total messages in the session
  const [hasMore, setHasMore] = useState(false) // true if older messages are available
  const [scrollToBottomKey, setScrollToBottomKey] = useState(0) // incremented to force scroll to bottom (R3)
  const loadSentRef = useRef(false) // true once load_session has been sent (by any path)
  const dataReceivedRef = useRef(false) // true once we've received a response to our load
  // ── Streaming assistant text (feat/token-streaming) ──────────────────────
  // The in-flight assistant bubble lives ONLY in this component's local state:
  // a delta-only message must never be persisted to the store. It is built from
  // coalesced `assistant_delta` events and reconciled (replaced) by the terminal
  // `conversation_changed` for the same turn.
  const [inFlight, setInFlight] = useState(null) // null | { content, reasoning_content }
  // Chunks received since the last flush, keyed by the field they land in, so
  // thinking and answer text coalesce independently and never interleave.
  const streamBufferRef = useRef({ content: '', reasoning_content: '' })
  const streamFrameRef = useRef(null)  // pending rAF/timeout handle
  // Cancel a pending coalescing frame on unmount (no setState after unmount).
  useEffect(() => () => {
    if (streamFrameRef.current != null) {
      if (typeof cancelAnimationFrame === 'function') cancelAnimationFrame(streamFrameRef.current)
      else clearTimeout(streamFrameRef.current)
      streamFrameRef.current = null
    }
  }, [])
  // Read mode from the store (sessionModes is keyed by sessionId; the prop
  // was removed — SessionTab reads it directly like other consumers).
  const mode = useStore((s) => (sessionId ? (s.sessionModes[sessionId] || null) : null))
  const modeRef = useRef(mode)
  modeRef.current = mode
  // ── Store subscriptions (sub-step 2.2): session-scoped state lives in Zustand ──
  const storeKey = currentSessionId || sessionId
  // Single source of truth for the display name: store.sessions (refreshed by
  // sessions_list, upserted immediately via updateSessionName on load/rename).
  const sessionName = useStore((s) =>
    storeKey ? (s.sessions.find((x) => x.session_id === storeKey)?.name || '') : ''
  )
  // Live strip title for this session: the tab strip is what renders a
  // session's title, so it fills the hole when the store name is empty (a tab
  // opened before sessions_list landed). Scan EVERY workspace bucket — the tab
  // may live in a bucket other than the workspace on screen.
  const stripTitle = useSessionTabsStore((s) => {
    if (!storeKey) return ''
    const byWs = s.byWorkspace || {}
    for (const ws of Object.keys(byWs)) {
      const tab = (byWs[ws]?.tabs || []).find((t) => t.sessionId === storeKey)
      if (tab && tab.title) return tab.title
    }
    return ''
  })
  // Truthful header label: store name, else live strip title, else the first
  // 8 chars of the session id ('Untitled' named nothing).
  const headerName = sessionName || stripTitle || (storeKey ? String(storeKey).slice(0, 8) : '')
  const sessionConfig = useStore((s) => s.sessionConfigs[storeKey])
  const sessionMessages = useStore((s) => s.sessionMessages[storeKey], messagesEqual)
  const sessionState = useStore((s) => s.sessionStates[storeKey])
  const sessionError = useStore((s) => (storeKey ? (s.sessionErrors[storeKey] || '') : ''))
  const config = sessionConfig?.config ?? null
  const providers = sessionConfig?.providers ?? []
  const availableTools = sessionConfig?.tools ?? []
  // ── Host-shell danger flag ──
  // host_bash runs commands on the HOST, outside the sandbox, so an ENABLED
  // grant must never read as just another permission: it earns a danger badge
  // in the header. The grant is read in the shape the security gate now
  // serves: an ENTRY MAP (host_bash { use: 'deny' | 'ask' | 'allow' }), whose
  // entries come from the SERVED vocabulary (GET /api/permission-vocab,
  // read through data/permissionVocab.js) — ENABLED only when EVERY served
  // host_bash entry is 'allow'. A legacy scalar grant ('allow' / the boolean
  // true) is still honoured as the FALLBACK shape; every other value (ask /
  // banned / false / absent) shows NOTHING — an unknown grant is never
  // painted as dangerous.
  //
  // ONE source for the GRANT, and it is the live WS-sourced EFFECTIVE grant.
  // The fallback to the config snapshot is deliberately GONE: a config snapshot
  // can be OLDER than the grant (it is only refreshed by a config apply), so
  // after a revoke it would keep re-lighting the badge the backend had just
  // taken away — a revoked host-shell grant kept looking available. The live
  // set is kept current by the `permissions_changed` frame, patched into the
  // store by receivePermissionsChanged.
  //
  // The badge itself, though, is NOT derived from that grant alone: the server
  // decides it and ships `host_bash_state` as a TOP-LEVEL sibling of the
  // permission dict ('live' | 'armed' | 'off', security_gate.host_bash_state),
  // because the EFFECTIVE grant cannot tell "granted, but the workspace
  // host-execution switch is off" from "not granted" — the veto OVERWRITES
  // host_bash to 'banned' in exactly both cases. Two states, two meanings:
  //   'live'  -> RED   chip: granted AND the switch is on (commands may run)
  //   'armed' -> AMBER chip: granted, switch OFF (refused until it is on)
  //   'off'   -> nothing: no grant to warn about (ask / banned / absent)
  // Colour is never the only carrier: text, title and aria-label all say it.
  // An ABSENT state string (an older producer that never sends the sibling)
  // falls back to the original grant-only rule, byte-identical to the badge
  // this replaced, so nothing regresses for such a payload.
  const permissionVocab = usePermissionVocab()
  const hostBashGrant = sessionConfig?.permissions?.host_bash
  // Entry map: ENABLED when every entry the SERVED vocab names for host_bash is
  // 'allow'. When the vocab is UNAVAILABLE ({} -> no entries) the grant's own
  // values decide, so an unserved vocab never silently hides a real grant.
  const hostBashEntryNames = entriesFor(permissionVocab, 'host_bash').map((entry) => entry.name)
  const hostBashEntryMapValues = isEntryMap(hostBashGrant) ? Object.values(hostBashGrant) : []
  const hostBashEnabled = isEntryMap(hostBashGrant)
    ? (hostBashEntryNames.length > 0
      ? hostBashEntryNames.every((name) => hostBashGrant[name] === 'allow')
      : hostBashEntryMapValues.length > 0 && hostBashEntryMapValues.every((policy) => policy === 'allow'))
    : (hostBashGrant === 'allow' || hostBashGrant === true || hostBashGrant === 'true')
  const hostBashState = sessionConfig?.hostBashState
  const hostBashBadge =
    hostBashState === 'armed' ? 'armed'
      : hostBashState === 'live' ? 'live'
        : hostBashState === 'off' ? null
          : (hostBashEnabled ? 'live' : null)
  const history = sessionMessages ?? EMPTY_MESSAGES
  // Streaming view: history plus (only while a turn is streaming) the in-flight
  // assistant bubble. Kept out of `history` because the store may not hold a
  // delta-only message and because `history.length` is the pagination offset.
  const viewMessages = useMemo(() => {
    if (!inFlight) return history
    const content = inFlight.content || ''
    const reasoningContent = inFlight.reasoning_content || ''
    // Reasoning-only: a model can think for many frames before the first token
    // of answer text, and that phase must be visible too.
    if (!content && !reasoningContent) return history
    return [...history, {
      role: 'assistant',
      content,
      reasoning_content: reasoningContent,
      // Drives the cheap plain-text render path in MessageBubble (no Markdown
      // re-parse per frame). The reconciled/persisted message has no such flag.
      is_streaming: true,
    }]
  }, [history, inFlight])
  const status = sessionState?.state ?? 'IDLE'
  const isRunning = sessionState?.isRunning ?? false
  const contextLength = sessionState?.contextLength ?? 0
  const tokensIn = sessionState?.tokensIn ?? 0
  const tokensOut = sessionState?.tokensOut ?? 0
  const isActiveRef = useRef(isActive)
  isActiveRef.current = isActive
  const prevIsActiveRef = useRef(isActive)
  const providersRef = useRef(providers)
  providersRef.current = providers
  const configRef = useRef(config)
  configRef.current = config
  const availableToolsRef = useRef(availableTools)
  availableToolsRef.current = availableTools
  const availableToolsModeRef = useRef(null)
  const isWsConnectedOrConnecting = () => {
    const ws = wsRef.current
    return ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)
  }

  // ── Config panel resize state (persisted per tab) ──────────────────
  const [configPanelWidth, setConfigPanelWidth] = useState(() => {
    // R7: key the persisted width by sessionId (stable across reloads); the
    // tabId is ephemeral (regenerated on every page load). Fall back to tabId
    // when sessionId is not known yet (fresh tab).
    const widthKey = sessionId || tabId
    if (widthKey) {
      const saved = localStorage.getItem(`config-panel-width:${widthKey}`)
      if (saved) return Math.max(CONFIG_PANEL_MIN_WIDTH, Math.min(CONFIG_PANEL_MAX_WIDTH, Number(saved)))
    }
    return CONFIG_PANEL_DEFAULT_WIDTH
  })
  const dragRef = useRef(null) // { startX, startWidth }

  // Persist width changes (R7: keyed by sessionId so widths survive reloads;
  // fall back to tabId while sessionId is unknown).
  const handleWidthChange = useCallback((newWidth) => {
    setConfigPanelWidth(newWidth)
    const widthKey = sessionId || tabId
    if (widthKey) {
      localStorage.setItem(`config-panel-width:${widthKey}`, String(newWidth))
    }
  }, [sessionId, tabId])

  const handleResizeStart = useCallback((e) => {
    e.preventDefault()
    dragRef.current = { startX: e.clientX, startWidth: configPanelWidth }

    // Set cursor on body during drag
    document.body.style.cursor = 'col-resize'
    document.body.style.userSelect = 'none'

    const handleMouseMove = (e) => {
      if (!dragRef.current) return
      const delta = e.clientX - dragRef.current.startX
      const newWidth = Math.max(CONFIG_PANEL_MIN_WIDTH, Math.min(CONFIG_PANEL_MAX_WIDTH, dragRef.current.startWidth + delta))
      handleWidthChange(newWidth)
    }

    const handleMouseUp = () => {
      dragRef.current = null
      document.body.style.cursor = ''
      document.body.style.userSelect = ''
      document.removeEventListener('mousemove', handleMouseMove)
      document.removeEventListener('mouseup', handleMouseUp)
    }

    document.addEventListener('mousemove', handleMouseMove)
    document.addEventListener('mouseup', handleMouseUp)
  }, [configPanelWidth])

  // ── Clear deferred state when a response arrives from a triggered load ──
  // Exits deferred on ANY conversation_changed or session_loaded response,
  // even if the session is empty (history.length === 0).
  useEffect(() => {
    if (isDeferred && dataReceivedRef.current) {
      setIsDeferred(false)
      loadSentRef.current = true
    }
  }, [isDeferred, history])

  // ── Derived helpers ─────────────────────────────────────────────────────
  // ── Keep currentSessionIdRef in sync (avoids stale closure in handleEvent) ──
  useEffect(() => {
    currentSessionIdRef.current = currentSessionId
  }, [currentSessionId])

  // ── Report running state to the store (for tab color) ────────────────
  // Written directly to Zustand (keyed by sessionId); previously went via
  // the onRunningChange prop keyed by tabId.
  useEffect(() => {
    const sid = currentSessionIdRef.current || sessionId
    if (sid) {
      useStore.getState().setTabRunningState(sid, status)
    }
  }, [status, sessionId])

  // ── sendCommand — sends over this tab's WebSocket with auto-queue ───
  // If the WS is not OPEN, the command is queued and resent once the
  // connection is re-established.
  //
  // Returns what actually happened to the envelope, so a caller that owns a
  // draft (QueryBar) can tell "gone" from "waiting" from "refused":
  //   'sent'    — handed to an OPEN socket
  //   'queued'  — socket not OPEN, stashed in pendingCommandsRef for reconnect
  //   'blocked' — stale session, nothing was sent and nothing will be
  const sendCommandRef = useRef(null)
  const sendCommand = useCallback((command, payload = {}) => {
    // Fix 3b: stale session — block ALL further commands (load_more, rename,
    // delete, security responses, config apply, query sends, ...) until the
    // user starts a new session.
    if (staleSessionRef.current) {
      console.warn('[SessionTab] Stale session — command blocked:', command)
      // Fix 3C: pulse the existing recovery banner so the blocked click is visible.
      setStaleClickPulse(true)
      if (staleClickPulseTimerRef.current) clearTimeout(staleClickPulseTimerRef.current)
      staleClickPulseTimerRef.current = setTimeout(() => setStaleClickPulse(false), 400)
      return 'blocked'
    }
    const ws = wsRef.current
    if (!ws || ws.readyState !== WebSocket.OPEN) {
      console.warn('[SessionTab] WebSocket not connected. Command queued for retry.')
      pendingCommandsRef.current.push({ command, payload })
      // Attempt immediate reconnect
      if (reconnectTimeoutRef.current) {
        clearTimeout(reconnectTimeoutRef.current)
        reconnectTimeoutRef.current = null
      }
      connectSessionWsRef.current?.()
      return 'queued'
    }
    console.log(`[SessionTab] Sending command: ${command}`, JSON.stringify(redactCommandForLog({ command, ...payload })))
    ws.send(JSON.stringify({ command, ...payload }))
    // Fix 3a: force ChatPanel scroll to bottom when the user sends a query.
    // Scoped to the two query-send commands ONLY — sendCommand is generic and
    // also serves get_providers / get_available_tools / load_more_messages /
    // rename_session / delete_session, which must NOT yank the viewport.
    // setScrollToBottomKey is a stable useState setter, so this stays valid
    // inside the []-deps callback.
    if (command === 'start_session' || command === 'continue_session') {
      setScrollToBottomKey(k => k + 1)
    }
    return 'sent'
  }, [])
  sendCommandRef.current = sendCommand

  // ── Pending-command replay (reconnect ordering) ───────────────────────────
  // sendCommand queues an envelope when the socket is not OPEN. That queue is
  // replayed ONLY on a connection whose backend bridge already has a session,
  // i.e. after the session_loaded reply to load_session / new_session, or from
  // the safety timer armed in ws.onopen if no such reply ever arrives. Both
  // paths go through here; it reads refs only, so a stale closure is harmless.
  const cancelPendingReplay = () => {
    if (pendingReplayTimerRef.current) {
      clearTimeout(pendingReplayTimerRef.current)
      pendingReplayTimerRef.current = null
    }
  }

  const flushPendingCommands = (reason) => {
    cancelPendingReplay()
    const ws = wsRef.current
    if (!ws || ws.readyState !== WebSocket.OPEN) {
      // Nothing to replay on: KEEP the queue (clearing it here would lose the
      // commands for good) — the next open re-arms the safety timer.
      console.warn(`[SessionTab] Pending queue kept (${reason}): socket not open`)
      return
    }
    const pending = pendingCommandsRef.current
    pendingCommandsRef.current = []
    for (const cmd of pending) {
      console.log(`[SessionTab] Sending queued command (${reason}): ${cmd.command}`)
      try {
        ws.send(JSON.stringify({ command: cmd.command, ...cmd.payload }))
      } catch (err) {
        console.warn(`[SessionTab] queued command send failed (socket closed): ${cmd.command}`, err.message)
      }
    }
  }

  // ── WebSocket lifecycle with auto-reconnect ────────────────────────────
  const reconnectTimeoutRef = useRef(null)
  const sessionIdRef = useRef(sessionId)
  sessionIdRef.current = sessionId
  const onRegisterRef = useRef(onRegister)
  onRegisterRef.current = onRegister
  const loadOnConnectRef = useRef(loadOnConnect)
  loadOnConnectRef.current = loadOnConnect
  const onWorkerEventRef = useRef(onWorkerEvent)
  onWorkerEventRef.current = onWorkerEvent
  const onLoggingConfigChangedRef = useRef(onLoggingConfigChanged)
  onLoggingConfigChangedRef.current = onLoggingConfigChanged
  const onWorkspaceKnownRef = useRef(onWorkspaceKnown)
  onWorkspaceKnownRef.current = onWorkspaceKnown

  const connectSessionWs = useCallback(() => {
    // Guard: prevent duplicate connections from StrictMode double-mount
    if (tabConnectingRef.current) {
      console.log(`[SessionTab ${sessionId || 'new'}] Already connecting, skipping duplicate`)
      return
    }
    tabConnectingRef.current = true

    // Reset closed guard — allows StrictMode double-effect and reconnections
    closedRef.current = false

    // Clear any pending reconnect
    if (reconnectTimeoutRef.current) {
      clearTimeout(reconnectTimeoutRef.current)
      reconnectTimeoutRef.current = null
    }

    if (closedRef.current) return  // component unmounted (may be set during clearTimeout)

    const ws = new WebSocket(wsUrl())
    wsRef.current = ws

    // Listener-ordering fix: register message/close/error listeners BEFORE
    // onopen so no event can be missed if the connection opens before the
    // onopen handler is installed (reconnects, StrictMode remounts, or any
    // WS implementation that fires `open` synchronously). onopen is the only
    // handler that sends commands, so it is attached last.
    ws.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data)
        handleEvent(msg)
      } catch (err) {
        console.error('[SessionTab] Failed to parse message:', event.data, err)
      }
    }

    ws.onclose = (e) => {
      tabConnectingRef.current = false
      setConnectionState('down')
      // Fix 4b: reset one-shot guards so a reconnect can send load_session
      // again (the connection is fresh; the per-connection dedup restarts).
      loadSentRef.current = false
      dataReceivedRef.current = false
      // 1001 = normal close (component unmounting), don't reconnect
      if (e.code !== 1001 && !closedRef.current) {
        const delay = 1000 + Math.random() * 3000  // 1–4s jitter
        console.log(`[SessionTab ${sessionIdRef.current || '?'}] disconnected, reconnecting in ${Math.round(delay)}ms...`)
        reconnectTimeoutRef.current = setTimeout(connectSessionWs, delay)
      }
    }

    ws.onerror = () => {
      // onclose fires right after onerror, so we let onclose handle reconnection
    }

    ws.onopen = () => {
      console.log(`[SessionTab ${sessionId || 'new'}] WS onopen, isActive=${isActiveRef.current}, loadOnConnect=${loadOnConnectRef.current}, sessionId=${sessionIdRef.current}`)
      tabConnectingRef.current = false
      setConnectionState('open')

      // Fix 3b: stale session — don't re-load the dead session or re-drain
      // queued commands on reconnect (raw ws.send below bypasses sendCommand).
      if (staleSessionRef.current) {
        console.warn('[SessionTab] Stale session — skipping load_session / queued drain on reconnect')
        return
      }

      // Reconnect ordering: queued commands are NOT drained here. Replaying
      // them now would put them on a connection whose backend bridge has no
      // session yet (load_session / new_session is only sent a tick below), and
      // the server answers that with "No active session — your message was
      // not sent". The queue is flushed from the session_loaded handler
      // instead; the timer armed here is the safety net for a confirmation
      // that never arrives (server dead, load_error, dead session id).
      if (pendingCommandsRef.current.length > 0) {
        cancelPendingReplay()
        pendingReplayTimerRef.current = setTimeout(() => {
          pendingReplayTimerRef.current = null
          flushPendingCommands('no session confirmation')
        }, PENDING_REPLAY_SAFETY_MS)
      }

      // Register sendCommand with parent (use ref to avoid stale closure)
      onRegisterRef.current?.({ sendCommand: sendCommandRef.current, getSessionId: () => currentSessionId })

      // If we have a sessionId, load it immediately (active tab) or defer (inactive tab)
      // Fix 4b: the tab owns the single, deduped load path. On EVERY connect
      // (initial or reconnect) we send load_session for an existing session —
      // active tabs reload immediately, and inactive tabs still send it so
      // their session state refreshes after a disconnect. The ONLY skip is a
      // stale session (Fix 3b, above) or a closing/unmounting tab.
      const sid = sessionIdRef.current
      if (sid) {
        // Defer load_session by one tick so the parent's synchronous setup (handlers, etc.) completes first
        setTimeout(() => {
          if (loadSentRef.current) return  // Fix 4b: one load_session per connection
          loadSentRef.current = true
          try {
            wsRef.current?.send(JSON.stringify({
              command: 'load_session',
              session_id: sid
            }))
          } catch (err) {
            console.warn('[SessionTab] load_session send failed (socket closed):', err.message)
          }
        }, 0)
        if (loadOnConnectRef.current) {
          console.log(`[SessionTab ${sid}] Sent load_session (active tab)`)
        } else {
          // Fix 4b: inactive tabs still send load_session (state may have
          // changed while disconnected); keep the placeholder until the
          // response (or activation) clears it.
          setIsDeferred(true)
          console.log(`[SessionTab ${sid}] Sent load_session (deferred tab)`)
        }
      } else {
        if (loadSentRef.current) return  // Fix 4b: one new_session per connection
        loadSentRef.current = true
        try {
          wsRef.current?.send(JSON.stringify({
            command: 'new_session',
            mode: modeRef.current || 'custom',
          }))
        } catch (err) {
          console.warn('[SessionTab] new_session send failed (socket closed):', err.message)
        }
      }

      // Fetch providers and tools list only if not already cached
      if (!providersRef.current || providersRef.current.length === 0) {
        sendCommand('get_providers')
      } else {
        console.log('[SessionTab] Skipping get_providers (already cached)')
      }
      if (!availableToolsRef.current || availableToolsRef.current.length === 0) {
        sendCommand('get_available_tools', { mode: mode || 'custom' })
        if (mode) {
          availableToolsModeRef.current = mode
        }
      } else {
        console.log('[SessionTab] Skipping get_available_tools (already cached)')
      }
    }

  }, [])  // all external values via refs — no cascade on sessionId/onRegister change
  connectSessionWsRef.current = connectSessionWs

  // Connect only after hub is ready, with optional stagger delay
  // NOTE: deps = [hubReady] only — connectSessionWs is read via ref to avoid
  // reconnect cascades when sessionId/onRegister change at the parent.
  useEffect(() => {
    if (!hubReady) return

    const timer = setTimeout(() => {
      connectSessionWsRef.current()
    }, staggerMs)

    return () => {
      clearTimeout(timer)
      closedRef.current = true
      if (reconnectTimeoutRef.current) {
        clearTimeout(reconnectTimeoutRef.current)
      }
      cancelPendingReplay()
      try {
        wsRef.current?.close()
      } catch {
        // ignore — WebSocket may still be in CONNECTING state
      }
    }
  }, [hubReady])

  // ── Activation safety net (reconnect on tab switch) ────────────────────
  // This fires when the user clicks an inactive tab. If the tab somehow lost
  // its WebSocket (e.g. server restart), this reconnects it.
  // NOTE: On initial mount, the mount effect (hubReady + staggerMs) handles
  // the first connection attempt. This effect only activates on isActive
  // *transitions* (false → true), not on the initial mount where isActive
  // is already true.
  useEffect(() => {
    const prevIsActive = prevIsActiveRef.current
    prevIsActiveRef.current = isActive
    console.log(`[DEBUG SessionTab Activate effect] tabId=${tabId}, sessionId=${sessionId}, isActive=${isActive}, prevIsActive=${prevIsActive}, hubReady=${hubReady}, wsConnected=${isWsConnectedOrConnecting()}, tabConnecting=${tabConnectingRef.current}`)
    // Skip on initial mount — mount effect handles the first connection
    if (prevIsActive === isActive) return
    // Only reconnect on inactive → active transitions (user clicked tab)
    if (!isActive) return
    if (!hubReady) return
    if (isWsConnectedOrConnecting()) {
      console.log(`[DEBUG SessionTab Activate effect] tab ${tabId} already connected — skipping`)
      return
    }
    if (tabConnectingRef.current) return

    console.log(`[SessionTab ${sessionId || 'new'}] Activating — connecting WS now`)
    closedRef.current = false
    connectSessionWsRef.current()
  }, [hubReady, isActive])

  // ── Streaming deltas: rAF coalescing + in-flight bubble ──────────────────
  // Deltas arrive once per token; flushing each one straight into React state
  // would re-render the chat per token, so text received since the last frame
  // is buffered and flushed once per animation frame (≈60 Hz — the display
  // rate, nothing faster is observable). Coalescing lives here rather than in
  // the bridge: a bridge-side timer would have to be flushed before the
  // terminal `turn` conversation_changed, or a late delta could land AFTER the
  // replace and resurrect the bubble.
  const clearInFlight = () => {
    if (streamFrameRef.current != null) {
      if (typeof cancelAnimationFrame === 'function') cancelAnimationFrame(streamFrameRef.current)
      else clearTimeout(streamFrameRef.current)
      streamFrameRef.current = null
    }
    streamBufferRef.current = { content: '', reasoning_content: '' }
    setInFlight(null)
  }

  const flushDeltas = () => {
    streamFrameRef.current = null
    const pending = streamBufferRef.current
    streamBufferRef.current = { content: '', reasoning_content: '' }
    if (!pending.content && !pending.reasoning_content) return
    setInFlight((prev) => ({
      content: ((prev && prev.content) || '') + pending.content,
      reasoning_content: ((prev && prev.reasoning_content) || '') + pending.reasoning_content,
    }))
  }

  // `target` names the in-flight field to append to: 'content' for assistant
  // text, 'reasoning_content' for the thinking phase.
  const pushDelta = (target, text) => {
    if (!text) return
    streamBufferRef.current[target] = (streamBufferRef.current[target] || '') + text
    if (streamFrameRef.current != null) return
    if (typeof requestAnimationFrame === 'function') streamFrameRef.current = requestAnimationFrame(flushDeltas)
    else streamFrameRef.current = setTimeout(flushDeltas, 16)
  }

  // ── Event router ─────────────────────────────────────────────────────────
  function handleEvent(msg) {
    // ── Debug: log conversation data ─────────────────────────────────
    if (msg.type === 'conversation_changed') {
      console.log('[SessionTab] conversation_changed:', {
        messagesCount: msg.messages?.length,
        firstMsg: msg.messages?.[0]?.content?.slice(0, 60),
        lastMsg: msg.messages?.[msg.messages?.length - 1]?.content?.slice(0, 60),
      })
    }
    switch (msg.type) {
      case 'state_changed':
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] state_changed for different session, ignoring:', msg.session_id)
          break
        }
        useStore.getState().receiveStateChanged(msg.session_id || currentSessionIdRef.current, msg.state)
        // A resume is fire-and-forget too: the first state frame after it IS
        // the answer, whatever it says (RUNNING = it landed, PAUSED = it did
        // not, so the Resume control must come back). Only the 'resuming'
        // intent settles here - 'pending' keeps its own pause-ack contract.
        {
          const resumeKey = msg.session_id || currentSessionIdRef.current
          const store = useStore.getState()
          if (store.pauseIntent[resumeKey] === 'resuming') store.setPauseIntent(resumeKey, null)
        }
        // Crash tolerance: the run is over without a terminal conversation_changed
        // for the streamed turn, so drop the half-streamed bubble rather than
        // leaving phantom text on screen.
        if (msg.is_running === false) clearInFlight()
        break

      case 'tokens_updated':
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] tokens_updated for different session, ignoring:', msg.session_id)
          break
        }
        console.log('[TOKEN_PIPELINE] SessionTab: tokens_updated arrived', { type: msg.type, input: msg.input, output: msg.output, source: msg.source })
        useStore.getState().receiveTokensUpdated(msg.session_id || currentSessionIdRef.current, msg)
        // Forward to worker panel if this is a worker-sourced token update
        // IMPORTANT: Use currentSessionIdRef to avoid stale closure (connectSessionWs has [] deps)
        if (msg.source === 'worker') {
          const effectiveSessionId = currentSessionIdRef.current || sessionId
          console.log('[TOKEN_PIPELINE] SessionTab: forwarding tokens_updated to worker panel', { sessionId: effectiveSessionId })
          onWorkerEventRef.current?.(effectiveSessionId, msg)
        }
        break

      case 'context_updated':
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] context_updated for different session, ignoring:', msg.session_id)
          break
        }
        console.log('[TOKEN_PIPELINE] SessionTab: context_updated arrived', { context_length: msg.context_length, source: msg.source, worker_name: msg.worker_name })
        useStore.getState().updateContextLength(msg.session_id || currentSessionIdRef.current, msg.context_length ?? 0)
        // Forward to worker panel if this is a worker-sourced context update
        // IMPORTANT: Use currentSessionIdRef to avoid stale closure (connectSessionWs has [] deps)
        if (msg.source === 'worker') {
          const effectiveSessionId = currentSessionIdRef.current || sessionId
          console.log('[TOKEN_PIPELINE] SessionTab: forwarding context_updated to worker panel', { sessionId: effectiveSessionId, worker_name: msg.worker_name })
          onWorkerEventRef.current?.(effectiveSessionId, msg)
        }
        break

      case 'assistant_delta': {
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] assistant_delta for different session, ignoring:', msg.session_id)
          break
        }
        // Append to the in-flight bubble (coalesced per frame). Never a store
        // write, and never a list replace.
        pushDelta('content', msg.text || '')
        break
      }

      case 'reasoning_delta': {
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] reasoning_delta for different session, ignoring:', msg.session_id)
          break
        }
        // Thinking phase: same per-frame coalescing as assistant text, but into
        // the reasoning buffer so it renders in the bubble's Thinking block and
        // never mixes with the answer.
        pushDelta('reasoning_content', msg.text || '')
        break
      }

      case 'addendum_updated': {
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] addendum_updated for different session, ignoring:', msg.session_id)
          break
        }
        // Tier-1 addendum write (design doc §7.3, ruling D-6). The payload
        // carries entry_id/ts plus the FULL resulting entry set, so the store
        // merges by entry_id: a duplicate or out-of-order event overwrites the
        // same keys and converges on the same display instead of replaying a
        // diff. Stored only - rendering the addendum is a later slice.
        useStore.getState().receiveAddendumUpdated(msg.session_id || currentSessionIdRef.current, msg)
        break
      }

      case 'runtime_notice': {
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] runtime_notice for different session, ignoring:', msg.session_id)
          break
        }
        // Tier-2 notice for a REJECTED addendum write (design doc §7.3). Stored
        // next to the entries so the rejection is visible rather than silent;
        // no render here (the addendum panel is a later slice).
        useStore.getState().receiveRuntimeNotice(msg.session_id || currentSessionIdRef.current, msg)
        break
      }

      case 'conversation_changed':
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] conversation_changed for different session, ignoring:', msg.session_id)
          break
        }
        console.log('conversation_changed RAW:', msg)
        // Mark that we've received a response (even if empty) so deferred
        // tabs can exit their placeholder state.
        dataReceivedRef.current = true;
        // Trust the server's is_system_notification flag — no index-based
        // fallback that could leak the flag to wrong messages (Bug 2 & 3).
        const serverMessages = msg.messages ?? [];
        // Pasted-image previews: the server keeps metadata only, so re-attach
        // the browser's own copy of each picture (drained from the paste
        // registry — exactly once per echo) BEFORE the store replace.
        const mergedMessages = attachLocalImagePreviews(serverMessages.map((m) => ({
          ...m,
          is_system_notification: m.is_system_notification || false,
        })));
        // TODO: Backend dedup tracked for cleanup sprint — the backend re-emits
        // "[SYSTEM NOTIFICATION] Configuration updated: provider_id=..." on every
        // query when a pending config is re-applied, even when the provider is
        // unchanged from what this tab already displays.  Suppress the
        // user-visible bubble here; proper dedup belongs on the backend.
        const activeProvider = configRef.current?.provider || configRef.current?.provider_id
        const visibleMessages = mergedMessages.filter((m) => {
          if (!m.is_system_notification) return true
          const text = m.content || ''
          if (!text.startsWith('[SYSTEM NOTIFICATION] Configuration updated')) return true
          if (!activeProvider) return true
          const provMatch = text.match(/(?:provider_id|provider)=([^\s,]+)/)
          return !(provMatch && provMatch[1] === String(activeProvider))
        })
        const notes = visibleMessages.filter(m => m.is_system_notification);
        if (notes.length > 0) console.log('🔔 SYSTEM NOTIFICATIONS:', notes);
        // No substring-triggered scrolling here: stick-to-bottom is owned by
        // useStickToBottom inside the panels, so message TEXT must never move the
        // viewport (compaction/summary notices used to force-scroll via markers
        // like 'summar'/'compact').
        // Server-authoritative replace, but client-only notices (e.g. the
        // CASE-3 cold-start status notice) are not part of the server payload,
        // so keep them instead of letting this replace wipe them.
        useStore.getState().receiveConversationChanged(
          msg.session_id || currentSessionIdRef.current,
          visibleMessages,
          { mode: 'replace', preserveClientOnly: true }
        )
        // Pagination metadata from the server
        if (msg.total_count !== undefined) {
          setTotalMessages(msg.total_count)
        }
        setHasMore(msg.has_more === true)
        // The terminal turn event for the streamed text has arrived: the server
        // history now owns those characters, so drop the in-flight bubble in the
        // same handler (no duplicate render, no resurrect-on-late-delta).
        clearInFlight()
        break

      case 'more_messages':
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] more_messages for different session, ignoring:', msg.session_id)
          break
        }
        // Prepend older messages to the current history
        console.log('[SessionTab] more_messages:', msg.messages?.length, 'messages, offset:', msg.offset, 'has_more:', msg.has_more)
        const olderMessages = (msg.messages ?? []).map((m) => ({
          ...m,
          is_system_notification: m.is_system_notification || false,
        }))
        {
          const key = msg.session_id || currentSessionIdRef.current
          useStore.getState().receiveConversationChanged(key, olderMessages, { mode: 'prepend' })
        }
        setHasMore(msg.has_more === true)
        break

      case 'config_changed':
        // Defensive guard: apply_config must NEVER trigger tab creation or
        // session switching.  If a config_changed event ever carries a
        // session_id for a DIFFERENT session, ignore it here — tab management
        // is driven exclusively by new_session / session_loaded.
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] config_changed for different session, ignoring:', msg.session_id)
          break
        }
        // Replace config entirely with what the backend sends.
        // The backend is now the single source of truth; it always sends
        // a complete frontend-format config (including tools, provider, etc.).
        useStore.getState().receiveConfigChanged(msg.session_id || currentSessionIdRef.current, msg)
        // Re-fetch available tools if the mode changed (e.g. session loaded
        // from disk where mode wasn't known at initial WS connection time).
        if (msg.config?.mode && msg.config.mode !== (availableToolsModeRef.current || 'custom')) {
          availableToolsModeRef.current = msg.config.mode
          sendCommand('get_available_tools', { mode: msg.config.mode })
        }
        break

      case 'permissions_changed':
        // Cross-tab permission write: PUT /api/session/{id}/permissions (and a
        // workspace-ceiling write, which fans out per session) publishes the
        // recomputed EFFECTIVE set to every connected tab -- deliberately
        // un-gated on live agent bridges, because the pill is a tab-level
        // widget.  PATCH the store entry; do NOT replace it, the frame carries
        // only permissions/raw/resolved_at.
        // No "different session" ignore-guard here, unlike config_changed: the
        // store is keyed by session_id, so applying another session's frame
        // updates THAT session's entry and this tab's own state is untouched --
        // dropping it would leave the other tab's pill stale, which is the bug.
        useStore.getState().receivePermissionsChanged(
          msg.session_id || currentSessionIdRef.current,
          msg
        )
        break

      case 'config_queued':
        // Controller was busy → the config is queued on the bridge and will be
        // applied automatically when the agent goes idle.  Track the queued
        // state so ConfigPanel does NOT fire its 6s 'Apply timed out' error.
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] config_queued for different session, ignoring:', msg.session_id)
          break
        }
        useStore.getState().receiveConfigQueued(msg.session_id || currentSessionIdRef.current)
        break

      case 'config_apply_failed':
        // The (possibly queued) apply failed — clear the queued state and hand
        // the real server error to ConfigPanel instead of a false timeout.
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] config_apply_failed for different session, ignoring:', msg.session_id)
          break
        }
        useStore.getState().receiveConfigApplyFailed(
          msg.session_id || currentSessionIdRef.current,
          msg.text || 'Config apply failed'
        )
        break

      case 'rebuild_result':
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] rebuild_result for different session, ignoring:', msg.session_id)
          break
        }
        setContainerRebuildResult({ status: msg.status, buildLog: msg.build_log })
        break

      case 'status_message':
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] status_message for different session, ignoring:', msg.session_id)
          break
        }
        {
          const key = msg.session_id || currentSessionIdRef.current
          // Client-only notice: the server never echoes it back in a
          // conversation_changed payload, so it is flagged `client_only` and
          // preserved across a later server-driven replace.
          useStore.getState().receiveConversationChanged(
            key,
            [
              { role: 'system', content: msg.text ?? '', is_system_notification: true, client_only: true },
            ],
            { mode: 'append' }
          )
          // The pause ack: the pause_session the operator sent has an outcome
          // now (delivered / refused / in process), so the bar stops saying
          // "Pausing…" and offers the truthful control again.
          if (msg.pause && typeof msg.pause === 'object') {
            useStore.getState().setPauseIntent(key, null)
          }
        }
        break

      case 'session_loaded':
        dataReceivedRef.current = true;
        if (msg.workspace_id) {
          // Session metadata — no dedicated store slice yet (kept local).
          setWorkspaceId(msg.workspace_id)
          // Tell App which workspace this session belongs to (R7 restore).
          onWorkspaceKnownRef.current?.(msg.session_id, msg.workspace_id)
        }
        if (msg.session_id) {
          const expectedSessionId = currentSessionIdRef.current
          // Fix 4d: captured before the branches below so the normal path can
          // tell "fresh new_session reply" from "ordinary load" (used to route
          // onNewSession when the sessionId prop still points at the dead id).
          const wasExpectingNew = expectingNewSessionRef.current
          // Fix 4d: load_error — the backend could not load the requested
          // session (dead id after a restart). The payload carries the SAME id
          // the tab requested, so this sits in the id-matching path. Show the
          // recovery banner and block further commands; 'Start New Session'
          // creates a fresh one.
          if (msg.load_error) {
            console.warn('[SessionTab] LOAD ERROR: session', msg.session_id, 'could not be loaded')
            staleSessionRef.current = true
            setStaleSession(true)
            setSessionReady(false)
            pendingAdoptRef.current = null
            useStore.getState().setSessionError(
              storeKey,
              'Session could not be loaded (it was lost in a restart).'
            )
            break
          }
          // Fix 3b: stale-session detection. After a backend restart, old
          // session ids are invalid: load_session on a dead id makes the
          // backend create a REPLACEMENT session and reply session_loaded with
          // a DIFFERENT session_id. That must never silently rebind this tab to
          // another session's data — show a recovery banner instead.
          // A fresh tab (currentSessionIdRef null/undefined) accepts any
          // session id (normal new-session creation).
          if (expectingNewSessionRef.current) {
            // Fix 4d: we asked the backend for a NEW session (load-error
            // recovery) — whatever id it replies with is authoritative, so skip
            // the stale detection that would otherwise fire for the dead id.
            expectingNewSessionRef.current = false
            staleSessionRef.current = false
            setStaleSession(false)
            useStore.getState().clearSessionError(storeKey)
          } else if (expectedSessionId && expectedSessionId !== msg.session_id) {
            // Intentional replacement (e.g. workspace switch via apply_config):
            // the backend created a NEW session for this tab on purpose and
            // flagged the session_loaded with `replacement: true`. Adopt it
            // SILENTLY — no stale banner, no purge of the old session's store
            // slices (the old session still exists server-side and may be
            // reopened from the sidebar).
            if (msg.replacement) {
              console.log('[SessionTab] Adopting replacement session:', msg.session_id)
              staleSessionRef.current = false
              setStaleSession(false)
              pendingAdoptRef.current = null
              useStore.getState().clearSessionError(expectedSessionId)
              useStore.getState().registerSession(msg.session_id)
              useStore.getState().receiveSessionLoaded(msg.session_id, msg)
              // F2 parity: re-request providers if the fresh session has none
              // cached yet so the provider dropdown populates.
              {
                const loadedConfig = useStore.getState().sessionConfigs[msg.session_id]
                const loadedProviders = loadedConfig?.providers
                if (!loadedProviders || loadedProviders.length === 0) {
                  sendCommand('get_providers')
                }
              }
              setCurrentSessionId(msg.session_id)
              if (msg.session_name) useStore.getState().updateSessionName(msg.session_id, msg.session_name)
              setSessionReady(true)
              // Notify App so the tab entry and the persisted activeSessionId
              // follow the tab to its new session id (NOT onNewSession — that
              // is reserved for fresh tabs whose sessionId prop was null).
              onSessionAdopted?.(msg.session_id)
              break
            }
            console.warn('[SessionTab] STALE SESSION: expected', expectedSessionId, 'got', msg.session_id, '— backend may have restarted')
            // Fix 4c: purge the dead session's store slices (config, messages,
            // state, mode, running state, sessions list, ...) so none of its
            // data can leak into the replacement session.
            useStore.getState().removeSession(expectedSessionId)
            staleSessionRef.current = true
            setStaleSession(true)
            setSessionReady(false)
            // Stash the replacement so 'Start New Session' can adopt it via the
            // same path a fresh tab uses (register + receiveSessionLoaded +
            // setCurrentSessionId + onNewSession).
            pendingAdoptRef.current = msg
            useStore.getState().setSessionError(
              expectedSessionId,
              'This session is no longer available (backend may have restarted).'
            )
            break
          }
          // Normal path: fresh tab or confirmed same session.
          pendingAdoptRef.current = null
          useStore.getState().registerSession(msg.session_id)
          useStore.getState().receiveSessionLoaded(msg.session_id, msg)
          // F2: the onopen-time get_providers reply may have landed before
          // session_loaded (routed under a null/stale key because the backend
          // reply had no session_id yet). If the freshly loaded session has no
          // providers cached, re-request so the reply carries the real
          // session_id and the provider dropdown populates.
          {
            const loadedConfig = useStore.getState().sessionConfigs[msg.session_id]
            const loadedProviders = loadedConfig?.providers
            if (!loadedProviders || loadedProviders.length === 0) {
              sendCommand('get_providers')
            }
          }
          setCurrentSessionId(msg.session_id)
          if (msg.session_name) useStore.getState().updateSessionName(msg.session_id, msg.session_name)
          setSessionReady(true)
          // Notify parent that this tab now has a real sessionId. wasExpectingNew
          // (load-error recovery) is treated like a fresh tab: the sessionId prop
          // still points at the dead id, but App must follow the new one.
          if (!sessionId || wasExpectingNew) {
            onNewSession?.(msg.session_id, msg.session_name)
          }
        }
        // The connection now HAS a session (this reply is the only proof the
        // backend bridge can accept a query), so anything queued while it was
        // down can be replayed — in order, once. A fresh tab's new_session
        // reply lands here too, so both confirmation types flush here. The
        // error paths above (load_error, stale/replacement) break out before
        // this line: their queue is replayed by the safety timer instead, so a
        // dead session never swallows it silently.
        flushPendingCommands('session_loaded')
        break

      case 'providers_list':
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] providers_list for different session, ignoring:', msg.session_id)
          break
        }
        // active_profile_id is the sibling default marker of the frame: the
        // provider entries carry no active flag, so it must be forwarded too.
        // invalid_profiles is the quarantine companion of the list: entries
        // the backend could NOT load, so they are absent from `providers`.
        useStore.getState().receiveProvidersList(
          msg.session_id || currentSessionIdRef.current,
          msg.providers || [],
          msg.active_profile_id ?? null,
          msg.invalid_profiles || [],
        )
        break

      case 'provider_saved':
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] provider_saved for different session, ignoring:', msg.session_id)
          break
        }
        console.log('[SessionTab] Provider saved:', msg.provider?.id)
        // Refresh providers from the backend (it will push a fresh providers_list)
        sendCommand('get_providers')
        break

      case 'provider_deleted':
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] provider_deleted for different session, ignoring:', msg.session_id)
          break
        }
        console.log('[SessionTab] Provider deleted:', msg.provider_id)
        break

      case 'tools_list':
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] tools_list for different session, ignoring:', msg.session_id)
          break
        }
        useStore.getState().receiveToolsList(msg.session_id || currentSessionIdRef.current, msg.tools || [])
        break

      case 'default_config_saved':
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] default_config_saved for different session, ignoring:', msg.session_id)
          break
        }
        setDefaultConfigSaveStatus({
          status: msg.status,
          saved_keys: msg.saved_keys ?? [],
          dropped_keys: msg.dropped_keys ?? [],
          session_id: msg.session_id ?? null,
          message: msg.message ?? null,
        })
        break

      case 'session_saved':
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] session_saved for different session, ignoring:', msg.session_id)
          break
        }
        onSessionSaved?.()
        break

      case 'session_renamed':
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] session_renamed for different session, ignoring:', msg.session_id)
          break
        }
        // The session was renamed; update our currentSessionId if needed
        if (msg.session_id) {
          setCurrentSessionId(msg.session_id)
        }
        if (msg.new_name) useStore.getState().updateSessionName(msg.session_id, msg.new_name)
        onSessionRenamed?.(msg.session_id, msg.new_name)
        break

      case 'session_closed':
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] session_closed for different session, ignoring:', msg.session_id)
          break
        }
        closedRef.current = true
        setSessionReady(false)
        onClose?.()
        break

      case 'session_deleted':
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] session_deleted for different session, ignoring:', msg.session_id)
          break
        }
        // Session was deleted from the store — close the tab
        setSessionReady(false)
        onClose?.()
        break

      case 'security_prompt':
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] security_prompt for different session, ignoring:', msg.session_id)
          break
        }
        // Show the security approval dialog (tool permission request)
        console.log('[SessionTab] security_prompt:', msg)
        setSecurityPrompt({
          request_id: msg.request_id,
          tool_name: msg.tool_name,
          capabilities: msg.capabilities || [],
          arguments: msg.arguments || {},
          description: msg.description || `Tool '${msg.tool_name || 'unknown'}' requires your approval.`,
        })
        break

      // ── Worker lifecycle events + per-worker bus events (real-time from bridge) ──
      case 'worker:tool_call_start':
      case 'worker:tool_call':
      case 'worker:tool_result':
      // worker:token_warning/turn_warning/time_warning now come via per-worker bus (not global bus)
      case 'worker:token_warning':
      case 'worker:turn_warning':
      case 'worker:time_warning':
      case 'worker:assistant_message':
      case 'worker:worker_spawned':
      case 'worker:worker_status':
      case 'worker:worker_completed':
      case 'worker:worker_error':
      case 'worker:worker_partial_result':
      case 'worker:worker_paused':
      case 'worker:worker_resumed':
      case 'worker:system_notification':
      case 'worker:user_message':
      case 'worker:worker_message':
      case 'worker:tokens_updated':
      case 'worker:context_updated':
      case 'worker:context_summarized':
      case 'worker:context_cleared':
      case 'worker:token_recovery':
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] worker event for different session, ignoring:', msg.session_id)
          break
        }
        // For worker:tokens_updated, also update the token counter display
        // (belt-and-suspenders — the bridge should flatten to 'tokens_updated',
        //  but if it doesn't, this ensures the counter still updates).
        if (msg.type === 'worker:tokens_updated') {
          useStore.getState().receiveTokensUpdated(msg.session_id || currentSessionIdRef.current, {
            input: msg.data?.total_input ?? 0,
            output: msg.data?.total_output ?? 0,
          })
        }
        // Use refs to avoid stale closure (connectSessionWs has [] deps)
        if (onWorkerEventRef.current) {
          onWorkerEventRef.current(currentSessionIdRef.current || currentSessionId, msg)
        }
        break

      case 'logging_config_changed':
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] logging_config_changed for different session, ignoring:', msg.session_id)
          break
        }
        if (onLoggingConfigChangedRef.current) {
          onLoggingConfigChangedRef.current(msg.config)
        }
        break

      case 'error':
        // bridge.py broadcasts {"type":"error","error_type":...,"message":...,"traceback":...}
        // via EventForwarder, which does NOT inject session_id into the payload.
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] error for different session, ignoring:', msg.session_id)
          break
        }
        useStore.getState().setSessionError(msg.session_id || currentSessionIdRef.current, msg.error || msg.message || 'Unknown error')
        break

      case 'interrupted': {
        // Hard stop: the backend truncated the stream mid-answer and committed
        // whatever text had already been produced. Fold that partial text into
        // the transcript as a FINAL assistant message and drop the in-flight
        // bubble, so the text the user watched stream in does not vanish and
        // no spinner is left running. The server may already have shipped the
        // same partial in a conversation_changed, so de-duplicate against the
        // tail of the history instead of trusting arrival order.
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] interrupted for different session, ignoring:', msg.session_id)
          break
        }
        const interruptedKey = msg.session_id || currentSessionIdRef.current
        const partial = typeof msg.text === 'string' ? msg.text : ''
        if (partial && interruptedKey) {
          const existing = useStore.getState().sessionMessages[interruptedKey] || []
          const tail = existing[existing.length - 1]
          const alreadyRetained = !!(tail && tail.role === 'assistant' && tail.content === partial)
          if (!alreadyRetained) {
            useStore.getState().receiveConversationChanged(
              interruptedKey,
              [{ role: 'assistant', content: partial }],
              { mode: 'append' }
            )
          }
        }
        // Always clear, even when the halt produced no text: no stuck spinner,
        // and no blank bubble because nothing is appended above.
        clearInFlight()
        break
      }

      case 'stream_paused': {
        // Mid-stream PAUSE — resumable, so NOT the halt vocabulary: the agent
        // kept the text it had already produced as a `paused_draft` row (with a
        // trailing marker line) instead of committing an assistant message.
        // `conversation_changed` is a server-authoritative REPLACE of the whole
        // history (see the case below) and the backend syncs the conversation
        // version BEFORE dispatching this event, so the draft normally lands
        // there first, marker and all. Appending a local copy only when the tail
        // is not already that draft therefore keeps the partial visible EXACTLY
        // ONCE in either arrival order: a later replace overwrites the local copy
        // instead of joining it, and the prefix test tolerates the trailing
        // marker line the persisted row carries and the local copy does not.
        if (msg.session_id && currentSessionIdRef.current && msg.session_id !== currentSessionIdRef.current) {
          console.warn('[SessionTab] stream_paused for different session, ignoring:', msg.session_id)
          break
        }
        const pausedKey = msg.session_id || currentSessionIdRef.current
        const pausedPartial = typeof msg.text === 'string' ? msg.text : ''
        if (pausedPartial && pausedKey) {
          const existing = useStore.getState().sessionMessages[pausedKey] || []
          const tail = existing[existing.length - 1]
          const alreadyDrafted = !!(tail && tail.role === 'paused_draft'
            && typeof tail.content === 'string' && tail.content.startsWith(pausedPartial))
          if (!alreadyDrafted) {
            useStore.getState().receiveConversationChanged(
              pausedKey,
              [{ role: 'paused_draft', content: pausedPartial }],
              { mode: 'append' }
            )
          }
        }
        // Always clear, even when the pause produced no text: this turn is over
        // (a resume starts a NEW turn), so the in-flight bubble must not survive
        // it — no stuck spinner, no bubble joined to the draft row.
        clearInFlight()
        break
      }

      case 'session_stop':
        // Defensive: the bridge normally folds session_stop into state_changed
        // + conversation_changed and never forwards the raw type, but handle it
        // here so the tab can never stay stuck in RUNNING. Only surface a
        // banner when the stop was abnormal (not 'completed'/'ok').
        useStore.getState().receiveStateChanged(msg.session_id || currentSessionIdRef.current, 'IDLE')
        if (msg.stop_reason && msg.stop_reason !== 'completed' && msg.stop_reason !== 'ok') {
          useStore.getState().setSessionError(msg.session_id || currentSessionIdRef.current, `Session stopped: ${msg.stop_reason}`)
        }
        break

      case 'session_cleared':
        // bridge.py broadcasts session_cleared ({} — no session_id) on
        // close_session; the conversation is gone, so drop it and any error.
        useStore.getState().receiveConversationChanged(
          msg.session_id || currentSessionIdRef.current,
          [],
          { mode: 'replace' }
        )
        useStore.getState().clearSessionError(msg.session_id || currentSessionIdRef.current)
        break

      /* Query acknowledgement (additive server frames). The composer's send is
       * confirmed or refused here and routed down to QueryBar, which decides
       * what happens to the draft. Correlated STRICTLY by client_msg_id, never
       * by session_id: the frame's session_id is best-effort by contract (a
       * freshly started session reports None), while client_msg_id is the
       * client's own and unique per send. */
      case 'query_accepted':
      case 'query_rejected':
        if (!msg.client_msg_id) {
          console.warn('[SessionTab] Query ack without client_msg_id, ignoring:', msg.type)
          break
        }
        setQueryOutcome({
          client_msg_id: msg.client_msg_id,
          outcome: msg.type === 'query_accepted' ? 'accepted' : 'rejected',
          reason: msg.reason ?? null,
        })
        break

      default:
        console.warn('[SessionTab] Unknown event type:', msg.type)
    }
  }

  // ── Global keydown: auto-focus query input on keystroke ───────────────────
  // Whenever the user presses a key and no form field (input/textarea/select)
  // is focused, bounce focus to the query bar. This handles the common case
  // where someone clicks a copy button (which doesn't steal focus thanks to
  // the onMouseDown trick in CopyButton) or clicks on blank space, then just
  // starts typing — the next keystroke lands in the prompt.
  useEffect(() => {
    const handler = (e) => {
      // Never steal focus from active form fields
      const tag = e.target?.tagName?.toLowerCase()
      if (tag === 'input' || tag === 'textarea' || tag === 'select') return
      if (e.target?.isContentEditable) return

      // Don't intercept keyboard shortcuts (Ctrl+C, Cmd+V, etc.)
      if (e.ctrlKey || e.metaKey || e.altKey) return

      // Only redirect printable-character keystrokes — arrow keys, Escape,
      // Tab, Enter, etc. are left alone
      if (e.key.length !== 1) return

      const queryInput = document.querySelector('.query-input')
      if (queryInput && document.activeElement !== queryInput) {
        queryInput.focus()
      }
    }

    document.addEventListener('keydown', handler, true)  // capture phase
    return () => document.removeEventListener('keydown', handler, true)
  }, [])


  // ── Load more (pagination) ────────────────────────────────────────────────
  const loadMore = useCallback(() => {
    const offset = history.length
    sendCommand('load_more_messages', { offset, limit: 20 })
  }, [history.length, sendCommand])

  // ── Start New Session (stale-session recovery) ─────────────────────────────
  // Fix 3b: adopt the replacement session the backend created for the dead id
  // (stashed by the stale branch of session_loaded) using the exact acceptance
  // sequence a fresh tab uses, then notify App via the onNewSession prop (same
  // mechanism as normal new-session creation).
  const startNewSession = useCallback(() => {
    staleSessionRef.current = false
    setStaleSession(false)
    const pending = pendingAdoptRef.current
    pendingAdoptRef.current = null
    if (!pending?.session_id) {
      // Fix 4d: no stashed replacement (load_error path) — ask the backend for
      // a brand new session, exactly like a fresh tab does on open. The reply
      // session_loaded carries a different id than the dead one; the
      // expectingNewSessionRef flag makes the handler accept it.
      console.warn('[SessionTab] startNewSession: no stashed replacement session — creating a new one')
      useStore.getState().clearSessionError(storeKey)
      expectingNewSessionRef.current = true
      sendCommand('new_session', { mode: modeRef.current || 'custom' })
      return
    }
    if (pending.workspace_id) setWorkspaceId(pending.workspace_id)
    useStore.getState().registerSession(pending.session_id)
    useStore.getState().receiveSessionLoaded(pending.session_id, pending)
    setCurrentSessionId(pending.session_id)
    if (pending.session_name) useStore.getState().updateSessionName(pending.session_id, pending.session_name)
    setSessionReady(true)
    useStore.getState().clearSessionError(storeKey)
    onNewSession?.(pending.session_id, pending.session_name)
  }, [storeKey, onNewSession, sendCommand])

  // ── Auto-focus delete confirm button ────────────────────────────────────────
  useEffect(() => {
    if (showDeleteConfirm && deleteConfirmRef.current) {
      deleteConfirmRef.current.focus()
    }
  }, [showDeleteConfirm])

  // ── Render ───────────────────────────────────────────────────────────────
  // When deferred, show a placeholder instead of the full tab UI
  if (isDeferred) {
    return (
      <div className="session-tab-content session-tab-deferred">
        <div className="deferred-placeholder">
          <div className="deferred-placeholder-message">Click tab to load conversation</div>
        </div>
      </div>
    )
  }

  // Pass per-tab state to children as props
  return (
    <div className="session-tab-content">
      {/* ── Inline rename header ──────────────────────── */}
      <div className="session-header">
        {currentSessionId ? (
          isRenaming ? (
            <input
              ref={renameInputRef}
              className="session-header-input"
              defaultValue={sessionName}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  const newName = e.target.value.trim()
                  if (newName && newName !== sessionName) {
                    sendCommand('rename_session', { session_id: currentSessionId, new_name: newName })
                    useStore.getState().updateSessionName(currentSessionId, newName)
                    onSessionRenamed?.(currentSessionId, newName)
                  }
                  setIsRenaming(false)
                } else if (e.key === 'Escape') {
                  setIsRenaming(false)
                }
              }}
              onBlur={(e) => {
                const newName = e.target.value.trim()
                if (newName && newName !== sessionName) {
                  sendCommand('rename_session', { session_id: currentSessionId, new_name: newName })
                  useStore.getState().updateSessionName(currentSessionId, newName)
                  onSessionRenamed?.(currentSessionId, newName)
                }
                setIsRenaming(false)
              }}
              autoFocus
            />
          ) : (
            <>
              <span className="session-header-name">{headerName}</span>
              <button
                className="session-header-rename-btn"
                onClick={() => {
                  setIsRenaming(true)
                  setTimeout(() => renameInputRef.current?.focus(), 0)
                }}
                title="Rename session"
              >
                Rename
              </button>
              {hostBashBadge === 'armed' ? (
                <span
                  className="session-header-host-bash-badge session-header-host-bash-badge--armed"
                  title="Host shell allowed by session grant; workspace host-execution switch is OFF — host calls will be refused until it is on."
                  aria-label="Host shell allowed by session grant; workspace host-execution switch is OFF — host calls will be refused until it is on."
                >
                  host_bash · switch off
                </span>
              ) : null}
              {hostBashBadge === 'live' ? (
                <span
                  className="session-header-host-bash-badge"
                  title="Host shell (host_bash) is ENABLED for this session: the agent may run commands on the host, outside the sandbox."
                  aria-label="Host shell (host_bash) is ENABLED for this session: the agent may run commands on the host, outside the sandbox."
                >
                  host_bash
                </span>
              ) : null}
              <div className="session-header-spacer" />
              <button
                className="session-header-btn session-header-details-btn"
                onClick={() => setSidebarOpen((v) => !v)}
                title="Toggle session details panel"
              >
                Details
              </button>

              {showDeleteConfirm ? (
                <span className="session-header-delete-confirm">
                  <span className="session-header-delete-warn">Delete?</span>
                  <button
                    ref={deleteConfirmRef}
                    className="session-header-btn session-header-confirm-delete-btn"
                    onClick={() => {
                      sendCommand('delete_session', { session_id: currentSessionId })
                      setShowDeleteConfirm(false)
                    }}
                  >
                    Yes
                  </button>
                  <button
                    className="session-header-btn session-header-cancel-btn"
                    onClick={() => setShowDeleteConfirm(false)}
                  >
                    No
                  </button>
                </span>
              ) : (
                <button
                  className="session-header-btn session-header-delete-btn"
                  onClick={() => {
                    setShowDeleteConfirm(true)
                    setTimeout(() => deleteConfirmRef.current?.focus(), 0)
                  }}
                  title="Delete session"
                >
                  Delete
                </button>
              )}
            </>
          )
        ) : null}
      </div>
      {sessionError ? (
        <div
          className={`session-error-banner${staleClickPulse ? ' session-error-banner--pulse' : ''}`}
          role="alert"
        >
          <span className="session-error-banner-text">⚠ {sessionError}</span>
          {staleSession ? (
            <button
              className="session-error-banner-action"
              onClick={startNewSession}
            >Start New Session</button>
          ) : (
            <button
              className="session-error-banner-dismiss"
              onClick={() => useStore.getState().clearSessionError(storeKey)}
              title="Dismiss"
            >✕</button>
          )}
        </div>
      ) : null}
      <StatusBar
        status={status}
        tokensIn={tokensIn}
        tokensOut={tokensOut}
        contextLength={contextLength}
      />
      <div className="app-main">
        <ConfigPanel
          mode={mode}
          config={config}
          sendCommand={sendCommand}
          providers={providers}
          availableTools={availableTools}
          panelWidth={configPanelWidth}
          wsConnected={wsConnected}
          workspaceId={workspaceId}
          sessionId={currentSessionId}
          configQueued={sessionConfig?.configQueued ?? false}
          applyFailed={sessionConfig?.applyFailed ?? null}
          defaultConfigSaveStatus={defaultConfigSaveStatus}
          onClearDefaultSaveStatus={() => {
            setDefaultConfigSaveStatus(null)
          }}
          containerRebuildResult={containerRebuildResult}
          onClearRebuildResult={() => setContainerRebuildResult(null)}
          selectedWorker={selectedWorker}
          onSelectWorker={onSelectWorker}
          isActive={isActive}
        />
        <div
          className="resize-handle"
          onMouseDown={handleResizeStart}
          title="Drag to resize"
        />
        <div className="app-center">
          {securityPrompt && (
            <SecurityDialog
              prompt={securityPrompt}
              sendCommand={sendCommand}
              onDismiss={() => setSecurityPrompt(null)}
            />
          )}
          <ChatPanel
            messages={viewMessages}
            loadMore={loadMore}
            hasMore={hasMore}
            scrollToBottomKey={scrollToBottomKey}
            sessionId={currentSessionId}
          />
          <QueryBar
            sendCommand={sendCommand}
            status={status}
            isRunning={isRunning}
            config={config}
            mode={mode}
            sessionId={currentSessionId}
            sessionReady={sessionReady}
            connectionState={connectionState}
            /* The loaded session's own workspace, else the route's: a fresh
             * session has no id yet, so this is the only way the server can
             * place a first-turn pasted image durably. */
            workspaceId={workspaceId || routeWorkspaceId}
            /* Ack channel: query_accepted / query_rejected for the composer's
             * sends, correlated by client_msg_id. */
            queryOutcome={queryOutcome}
            /* The turn a pause interrupted: the 1-based position of the last
             * user message in the transcript - resume_session continues THAT
             * turn, so that is the number the bar must name. 1 when nothing
             * has been sent yet. */
            turnNumber={viewMessages.reduce((n, m) => n + (m && m.role === 'user' ? 1 : 0), 0) || 1}
          />
        </div>
        {/* Session list is rendered by App, not per-tab */}
      </div>
      {sidebarOpen && (
        <SessionSidebar
          workspaceId={workspaceId}
          config={config}
          tools={availableTools}
          sendCommand={sendCommand}
          onClose={() => setSidebarOpen(false)}
        />
      )}
    </div>
  )
}

export default React.memo(SessionTab, (prevProps, nextProps) => {
  // Only re-render if session-specific props change
  // or selectedWorker changes (affects worker highlighting)
  // Ignore changes to callback props (onClose, onRegister, etc.)
  // which create new references on every parent render
  return (
    prevProps.sessionId === nextProps.sessionId &&
    prevProps.hubReady === nextProps.hubReady &&
    prevProps.staggerMs === nextProps.staggerMs &&
    prevProps.loadOnConnect === nextProps.loadOnConnect &&
    prevProps.isActive === nextProps.isActive &&
    prevProps.selectedWorker?.name === nextProps.selectedWorker?.name &&
    prevProps.selectedWorker?.workspaceId === nextProps.selectedWorker?.workspaceId &&
    prevProps.selectedWorker?.instance_id === nextProps.selectedWorker?.instance_id &&
    prevProps.onLoggingConfigChanged === nextProps.onLoggingConfigChanged
  )
})
