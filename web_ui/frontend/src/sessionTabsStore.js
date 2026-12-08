/*
 * sessionTabsStore.js
 *
 * Per-workspace session tab strip state.
 *
 * byWorkspace[workspaceId] = {
 *   tabs: [{ sessionId, title }],
 *   activeSessionId,
 *   dismissed: [sessionId],
 * }
 *
 * Persisted to localStorage under `tm.sessionTabs.<workspaceId>` as
 * { v: 1, tabs, activeSessionId, dismissed } on every mutation.
 * hydrate(ws) loads the persisted entry back into memory (validated).
 *
 * The strip is frontend-only state: closing a tab here does NOT close the
 * server-side session (no removeSession call). Server deletions arrive via
 * the hub `session_deleted` event and are handled in App.jsx.
 *
 * ── `dismissed`: why closing a tab needed NEGATIVE state ──
 *
 * `tabs` alone cannot express "the operator closed this one on purpose", so a
 * closed tab used to come back on every F5: the session was still open on the
 * server, `open_sessions` still listed it, and the boot merge read "open
 * server-side, no tab" as "restore it". The merge had no way to tell an
 * unvisited session from a deliberately closed one.
 *
 * `dismissed` is that missing decision, per workspace and persisted:
 *   * `closeTab` records the id — the × is a DECISION;
 *   * `openTab` clears it — re-opening from the sidebar retracts the decision;
 *   * `restoreTab` does NOT clear it — background restores (the `open_sessions`
 *     merge, the boot route effect) must never retract a decision, or one F5
 *     silently undoes a close;
 *   * both restore paths skip dismissed ids instead of resurrecting;
 *   * `dropTab` removes WITHOUT recording (bookkeeping only: the stray-tab
 *     repair pass, which has no opinion about the operator's intent).
 *
 * A session id may never be both a tab and dismissed; `sanitize` enforces that
 * on load (the tab wins — otherwise a visible tab could not be closed again).
 */
import { create } from 'zustand'

const STORAGE_PREFIX = 'tm.sessionTabs.'

function loadEntry(ws) {
  try {
    const raw = localStorage.getItem(STORAGE_PREFIX + ws)
    if (!raw) return null
    const parsed = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object') return null
    return parsed
  } catch {
    return null
  }
}

function saveEntry(ws, entry) {
  try {
    localStorage.setItem(STORAGE_PREFIX + ws, JSON.stringify({ v: 1, ...entry }))
  } catch {
    // ignore quota / security errors — memory state still works this session
  }
}

// Validate a persisted entry: drop falsy sessionIds, coerce shapes, and make
// sure activeSessionId actually points at one of the tabs (fallback: first).
function sanitize(entry) {
  const rawTabs = Array.isArray(entry?.tabs) ? entry.tabs : []
  const tabs = rawTabs
    .filter((t) => t && typeof t === 'object' && t.sessionId)
    .map((t) => ({ sessionId: String(t.sessionId), title: typeof t.title === 'string' ? t.title : '' }))
  let activeSessionId = entry?.activeSessionId || null
  if (activeSessionId && !tabs.some((t) => t.sessionId === activeSessionId)) {
    activeSessionId = tabs.length > 0 ? tabs[0].sessionId : null
  }
  /* Dismissals: sessions the operator closed out of the strip on purpose. An
   * entry persisted by an older build simply has none. An id that is ALSO a
   * live tab is contradictory — the tab wins, or a visible tab would be
   * un-closable and un-restorable on the next refresh. */
  const rawDismissed = Array.isArray(entry?.dismissed) ? entry.dismissed : []
  const dismissed = [...new Set(
    rawDismissed
      .filter((id) => id !== null && id !== undefined && String(id) !== '')
      .map((id) => String(id))
      .filter((id) => !tabs.some((t) => t.sessionId === id)),
  )]
  return { tabs, activeSessionId, dismissed }
}

const initialState = {
  byWorkspace: {},
}

const useSessionTabsStore = create((set, get) => ({
  ...initialState,

  /* Two verbs, one difference that matters: whether a dismissal is retracted.
   *
   *   openTab    — an EXPLICIT request from the operator (sidebar click, tab
   *                strip action). It retracts the dismissal: they asked for
   *                this tab back, so a later boot must not close it again.
   *   restoreTab — BACKGROUND restoration (the open_sessions merge, the boot
   *                route effect). It must NOT retract. A restore that cleared
   *                the dismissal let one F5 erase the operator's decision —
   *                which is exactly how the route effect bypassed the guard
   *                added in #613.
   *
   * Neither verb opens a tab for a dismissed session; callers check
   * isDismissed() first (App.jsx does, in both restore paths).
   */
  _addTab: (ws, { sessionId, title }, { retract }) => {
    if (!ws || !sessionId) return
    const entry = get().byWorkspace[ws] || { tabs: [], activeSessionId: null, dismissed: [] }
    if (entry.tabs.some((t) => t.sessionId === sessionId)) return
    const tabs = [...entry.tabs, { sessionId, title: title || '' }]
    const activeSessionId = entry.activeSessionId || sessionId
    const dismissed = retract
      ? (entry.dismissed || []).filter((id) => id !== sessionId)
      : (entry.dismissed || [])
    const next = { ...get().byWorkspace, [ws]: { tabs, activeSessionId, dismissed } }
    set({ byWorkspace: next })
    saveEntry(ws, next[ws])
  },

  // Explicit open (the operator asked for this tab): retracts a dismissal.
  openTab: (ws, tab) => get()._addTab(ws, tab, { retract: true }),

  // Background restore (boot merge, route effect): leaves the dismissal alone.
  restoreTab: (ws, tab) => get()._addTab(ws, tab, { retract: false }),

  /* Remove a tab from the strip. The ONE difference between the two public
   * verbs is `dismiss`, and it is the whole point of this store's negative
   * state:
   *
   *   closeTab — the operator closed it. Record the decision, so the boot
   *              merge stops resurrecting the tab while the session stays
   *              open server-side and visible in the sidebar.
   *   dropTab  — bookkeeping. Remove the tab, express NO opinion about the
   *              future: the stray-repair pass moves a misplaced tab and must
   *              not thereby forbid that workspace from ever showing it again.
   *
   * Closing the active tab activates its neighbour: the tab that took its
   * place (next), else the previous one, else nothing.
   */
  _removeTab: (ws, sessionId, { dismiss }) => {
    if (!ws || !sessionId) return
    const entry = get().byWorkspace[ws]
    if (!entry) return
    const idx = entry.tabs.findIndex((t) => t.sessionId === sessionId)
    /* A dismissal is recorded even when no tab is present: the merge may not
     * have run yet, and "closed before it ever appeared" is still a decision. */
    if (idx === -1 && !dismiss) return
    const tabs = entry.tabs.filter((t) => t.sessionId !== sessionId)
    let activeSessionId = entry.activeSessionId
    if (activeSessionId === sessionId) {
      const neighbor = tabs[idx] || tabs[idx - 1] || null
      activeSessionId = neighbor ? neighbor.sessionId : null
    }
    const dismissed = dismiss
      ? [...new Set([...(entry.dismissed || []), sessionId])]
      : (entry.dismissed || [])
    const next = { ...get().byWorkspace, [ws]: { tabs, activeSessionId, dismissed } }
    set({ byWorkspace: next })
    saveEntry(ws, next[ws])
  },

  // Close a tab (frontend-only; the session stays open server-side).
  closeTab: (ws, sessionId) => get()._removeTab(ws, sessionId, { dismiss: true }),

  // Remove a tab without recording a decision (repair/bookkeeping only).
  dropTab: (ws, sessionId) => get()._removeTab(ws, sessionId, { dismiss: false }),

  // Has the operator closed this session out of this workspace's strip?
  isDismissed: (ws, sessionId) => {
    if (!ws || !sessionId) return false
    const entry = get().byWorkspace[ws]
    return !!entry && (entry.dismissed || []).includes(sessionId)
  },

  setActiveTab: (ws, sessionId) => {
    if (!ws || !sessionId) return
    const entry = get().byWorkspace[ws]
    if (!entry || !entry.tabs.some((t) => t.sessionId === sessionId)) return
    const next = { ...get().byWorkspace, [ws]: { ...entry, activeSessionId: sessionId } }
    set({ byWorkspace: next })
    saveEntry(ws, next[ws])
  },

  setTabTitle: (ws, sessionId, title) => {
    if (!ws || !sessionId) return
    const entry = get().byWorkspace[ws]
    if (!entry) return
    const tabs = entry.tabs.map((t) => (t.sessionId === sessionId ? { ...t, title: title || '' } : t))
    const next = { ...get().byWorkspace, [ws]: { ...entry, tabs } }
    set({ byWorkspace: next })
    saveEntry(ws, next[ws])
  },

  // Load the persisted entry for a workspace into memory (validated).
  // Idempotent: every mutation persists, so an in-memory entry is always
  // at least as fresh as localStorage.
  hydrate: (ws) => {
    if (!ws) return { tabs: [], activeSessionId: null }
    const existing = get().byWorkspace[ws]
    if (existing) return existing
    const loaded = sanitize(loadEntry(ws))
    set({ byWorkspace: { ...get().byWorkspace, [ws]: loaded } })
    return loaded
  },

  reset: () => set({ ...initialState }),
}))

export default useSessionTabsStore
