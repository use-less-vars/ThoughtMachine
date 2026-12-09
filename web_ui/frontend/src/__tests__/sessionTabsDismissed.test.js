// @vitest-environment jsdom
/*
 * sessionTabsStore — `dismissed`, the tab strip's negative state.
 *
 * The bug this file exists to prevent: close a tab, press F5, the tab is back.
 * Closing a tab is frontend-only, so the session stays open server-side; the
 * boot merge saw "open on the server, no tab in the strip" and opened a fresh
 * tab for it. `tabs` could not express "the operator closed this on purpose",
 * so the decision was forgotten on every reload.
 *
 * What is pinned here:
 *   1. closeTab records a dismissal, and it SURVIVES a reload (persisted).
 *   2. openTab retracts it — re-opening from the sidebar is not a mistake.
 *   3. dropTab removes WITHOUT dismissing (the stray-repair pass must not
 *      forbid a workspace from ever showing that session again).
 *   4. sanitize drops contradictory state (an id both tab and dismissed).
 *   5. entries persisted by older builds (no `dismissed`) still load.
 *
 * The consumer side of this contract is one line in App.jsx's `open_sessions`
 * handler — `if (st.isDismissed(ws, s.session_id)) return` — which is why the
 * store must answer isDismissed() correctly for a workspace it has NOT hydrated
 * into memory yet (see the last test).
 */

import { describe, it, expect, beforeEach, vi } from 'vitest'
import useSessionTabsStore from '../sessionTabsStore'

const WS = 'ws-1'
const PREFIX = 'tm.sessionTabs.'

function persisted(ws = WS) {
  const raw = localStorage.getItem(PREFIX + ws)
  return raw ? JSON.parse(raw) : null
}

beforeEach(() => {
  localStorage.clear()
  useSessionTabsStore.getState().reset()
})

describe('closeTab records a decision', () => {
  it('removes the tab and marks the session dismissed', () => {
    const s = useSessionTabsStore.getState()
    s.openTab(WS, { sessionId: 'a', title: 'Agent_2' })
    s.closeTab(WS, 'a')

    const entry = useSessionTabsStore.getState().byWorkspace[WS]
    expect(entry.tabs).toHaveLength(0)
    expect(entry.dismissed).toEqual(['a'])
    expect(useSessionTabsStore.getState().isDismissed(WS, 'a')).toBe(true)
  })

  it('persists the dismissal, so an F5 does not undo it', () => {
    const s = useSessionTabsStore.getState()
    s.openTab(WS, { sessionId: 'a', title: 'A' })
    s.openTab(WS, { sessionId: 'b', title: 'B' })
    s.closeTab(WS, 'a')

    // The stored payload is the thing that survives a reload.
    expect(persisted().dismissed).toEqual(['a'])

    // Simulate F5: memory is gone, localStorage is not.
    useSessionTabsStore.getState().reset()
    const restored = useSessionTabsStore.getState().hydrate(WS)

    expect(restored.tabs.map((t) => t.sessionId)).toEqual(['b'])
    expect(restored.dismissed).toEqual(['a'])
    expect(useSessionTabsStore.getState().isDismissed(WS, 'a')).toBe(true)
  })

  it('records a dismissal for a session with no tab of its own', () => {
    // The strip exists, but not for this session: the merge has not opened it
    // yet (or it was already removed). Closing it is still a decision, so the
    // id is recorded and the boot merge will not bring it back.
    const s = useSessionTabsStore.getState()
    s.openTab(WS, { sessionId: 'a' })

    s.closeTab(WS, 'ghost')

    const entry = useSessionTabsStore.getState().byWorkspace[WS]
    expect(entry.tabs.map((t) => t.sessionId)).toEqual(['a']) // untouched
    expect(useSessionTabsStore.getState().isDismissed(WS, 'ghost')).toBe(true)
  })

  it('no-ops on a workspace with no strip at all', () => {
    // Nothing to close and no strip to record against: must not throw, and must
    // not invent an entry.
    expect(() => useSessionTabsStore.getState().closeTab('ws-none', 'a')).not.toThrow()
    expect(useSessionTabsStore.getState().byWorkspace['ws-none']).toBeUndefined()
  })

  it('activates the neighbour when the active tab is closed', () => {
    const s = useSessionTabsStore.getState()
    s.openTab(WS, { sessionId: 'a' })
    s.openTab(WS, { sessionId: 'b' })
    s.openTab(WS, { sessionId: 'c' })
    s.setActiveTab(WS, 'b')

    s.closeTab(WS, 'b')

    const entry = useSessionTabsStore.getState().byWorkspace[WS]
    expect(entry.tabs.map((t) => t.sessionId)).toEqual(['a', 'c'])
    expect(entry.activeSessionId).toBe('c') // the tab that took its place
  })
})

describe('openTab retracts a dismissal', () => {
  it('clears the id so a later boot keeps the tab', () => {
    const s = useSessionTabsStore.getState()
    s.openTab(WS, { sessionId: 'a' })
    s.closeTab(WS, 'a')
    expect(useSessionTabsStore.getState().isDismissed(WS, 'a')).toBe(true)

    // The operator re-opens it from the sidebar.
    s.openTab(WS, { sessionId: 'a', title: 'A again' })

    expect(useSessionTabsStore.getState().isDismissed(WS, 'a')).toBe(false)
    expect(persisted().dismissed).toEqual([])

    useSessionTabsStore.getState().reset()
    const restored = useSessionTabsStore.getState().hydrate(WS)
    expect(restored.tabs.map((t) => t.sessionId)).toEqual(['a'])
  })
})

describe('dropTab is bookkeeping, not a decision', () => {
  it('removes the tab without dismissing it', () => {
    const s = useSessionTabsStore.getState()
    s.openTab(WS, { sessionId: 'a' })

    s.dropTab(WS, 'a')

    const entry = useSessionTabsStore.getState().byWorkspace[WS]
    expect(entry.tabs).toHaveLength(0)
    expect(entry.dismissed).toEqual([])
    expect(useSessionTabsStore.getState().isDismissed(WS, 'a')).toBe(false)
  })

  it('no-ops on a tab that does not exist (nothing to repair)', () => {
    useSessionTabsStore.getState().openTab(WS, { sessionId: 'a' })
    const before = JSON.stringify(useSessionTabsStore.getState().byWorkspace[WS])

    useSessionTabsStore.getState().dropTab(WS, 'nope')

    expect(JSON.stringify(useSessionTabsStore.getState().byWorkspace[WS])).toBe(before)
  })
})

describe('sanitize repairs contradictory or legacy state', () => {
  it('drops a dismissal for an id that is also a live tab', () => {
    localStorage.setItem(PREFIX + WS, JSON.stringify({
      v: 1,
      tabs: [{ sessionId: 'a', title: 'A' }],
      activeSessionId: 'a',
      dismissed: ['a', 'b'],
    }))

    const entry = useSessionTabsStore.getState().hydrate(WS)

    // 'a' is visible, so it cannot also be dismissed — the tab wins, otherwise
    // it would be un-closable and un-restorable at once.
    expect(entry.dismissed).toEqual(['b'])
    expect(entry.tabs.map((t) => t.sessionId)).toEqual(['a'])
  })

  it('loads an entry written by a build with no dismissed field', () => {
    localStorage.setItem(PREFIX + WS, JSON.stringify({
      v: 1,
      tabs: [{ sessionId: 'a', title: 'A' }],
      activeSessionId: 'a',
    }))

    const entry = useSessionTabsStore.getState().hydrate(WS)

    expect(entry.dismissed).toEqual([])
    expect(entry.tabs.map((t) => t.sessionId)).toEqual(['a'])
  })

  it('drops junk ids (null, empty, duplicates)', () => {
    localStorage.setItem(PREFIX + WS, JSON.stringify({
      v: 1, tabs: [], activeSessionId: null,
      dismissed: ['a', 'a', null, '', undefined, 'b'],
    }))

    expect(useSessionTabsStore.getState().hydrate(WS).dismissed).toEqual(['a', 'b'])
  })
})

describe('isDismissed is answerable for a workspace never hydrated', () => {
  it('returns false instead of throwing, and true once hydrated', () => {
    const s = useSessionTabsStore.getState()
    // App.jsx asks isDismissed() inside the open_sessions merge, which can run
    // before any strip for that workspace has been loaded into memory.
    expect(() => s.isDismissed('ws-unknown', 'a')).not.toThrow()
    expect(s.isDismissed('ws-unknown', 'a')).toBe(false)

    s.openTab('ws-unknown', { sessionId: 'a' })
    s.closeTab('ws-unknown', 'a')
    expect(useSessionTabsStore.getState().isDismissed('ws-unknown', 'a')).toBe(true)
  })
})

describe('restoreTab never retracts a decision', () => {
  it('opens a tab but leaves the dismissal in place', () => {
    const s = useSessionTabsStore.getState()
    s.openTab(WS, { sessionId: 'a' })
    s.closeTab(WS, 'a')

    // Background restoration (merge / route effect) reaches for restoreTab.
    useSessionTabsStore.getState().restoreTab(WS, { sessionId: 'a', title: 'A' })

    const entry = useSessionTabsStore.getState().byWorkspace[WS]
    expect(entry.tabs.map((t) => t.sessionId)).toEqual(['a'])
    // The decision survives, so the next boot does not treat this as explicit.
    expect(entry.dismissed).toEqual(['a'])
  })

  it('openTab still retracts, so sidebar re-open is honoured', () => {
    const s = useSessionTabsStore.getState()
    s.openTab(WS, { sessionId: 'a' })
    s.closeTab(WS, 'a')

    useSessionTabsStore.getState().openTab(WS, { sessionId: 'a', title: 'A' })

    expect(useSessionTabsStore.getState().byWorkspace[WS].dismissed).toEqual([])
  })
})

describe('the route effect must not reopen a dismissed tab (#613 bypass)', () => {
  it('a restored URL for a closed session opens nothing, and does not erase the decision', () => {
    const s = useSessionTabsStore.getState()
    s.openTab(WS, { sessionId: 'kept' })
    s.openTab(WS, { sessionId: 'closed' })
    s.closeTab(WS, 'closed')

    /* Exactly the shape of App.jsx's route effect: F5 on
     * #/workspace/<ws>/session/closed. Before the fix this called openTab()
     * and the dismissal vanished; now it is a redirect, not an open. */
    const applyRoute = (ws, id) => {
      const store = useSessionTabsStore.getState()
      if (store.isDismissed(ws, id)) return 'redirect-to-workspace'
      if (!store.byWorkspace[ws].tabs.some((t) => t.sessionId === id)) {
        store.restoreTab(ws, { sessionId: id, title: '' })
      }
      store.setActiveTab(ws, id)
      return 'opened'
    }

    expect(applyRoute(WS, 'closed')).toBe('redirect-to-workspace')

    const entry = useSessionTabsStore.getState().byWorkspace[WS]
    expect(entry.tabs.map((t) => t.sessionId)).toEqual(['kept'])
    expect(entry.dismissed).toEqual(['closed'])   // decision intact after the reload

    // And a NON-dismissed session still restores normally (no over-correction).
    expect(applyRoute(WS, 'brand-new')).toBe('opened')
    expect(useSessionTabsStore.getState().byWorkspace[WS].tabs.map((t) => t.sessionId))
      .toEqual(['kept', 'brand-new'])
  })
})

describe('the merge contract, stated as a simulation', () => {
  it('a dismissed session is skipped; an unknown open session is restored', () => {
    const s = useSessionTabsStore.getState()
    s.openTab(WS, { sessionId: 'kept' })
    s.openTab(WS, { sessionId: 'closed' })
    s.closeTab(WS, 'closed')

    /* Exactly what App.jsx's open_sessions handler does per server session,
     * with the in-memory state left by the close. */
    const merge = (id) => {
      const store = useSessionTabsStore.getState()
      if (store.isDismissed(WS, id)) return
      const entry = store.byWorkspace[WS]
      if (!entry?.tabs.some((t) => t.sessionId === id)) {
        store.openTab(WS, { sessionId: id, title: '' })
      }
    }

    // The server still reports all three as open (closing a tab closes nothing).
    ;['kept', 'closed', 'brand-new'].forEach(merge)

    const strip = useSessionTabsStore.getState().byWorkspace[WS]
      .tabs.map((t) => t.sessionId)
    expect(strip).toContain('kept')
    expect(strip).not.toContain('closed')      // the decision survives the merge
    expect(strip).toContain('brand-new')       // unknown open sessions still restore
  })
})
