/*
 * useWorkerCompletions.js
 *
 * Client half of the worker COMPLETION CURSOR (backend route
 * `GET /api/workspace/{ws_id}/workers/completions?since=<int>&session_id=<str>`).
 *
 * The backend keeps an append-only completion log and answers with everything
 * that happened AFTER the `since` cursor it is given:
 *
 *   { seq, dropped, session_id, count,
 *     completions: [{ seq, job_id, worker_name, instance_id, session_id,
 *                     status, completed_at }] | null }
 *
 * `completions: null` is NOT an error status: the route answers 200 with every
 * field null while the job registry is down, because "we cannot tell you" is a
 * different thing from "nothing finished".  A negative `since` is a 400 (our
 * bug, not an outage).
 *
 * Rules this hook enforces — each one exists because the naive version lies:
 *
 *   - WARM-UP.  A first-time visitor has no cursor; polling with `since=0`
 *     without care would report the ENTIRE retained log as "new since you last
 *     looked".  So the very first probe is a BASELINE: its records are
 *     discarded and only the returned `seq` is kept (0 unread).
 *
 *   - THE CURSOR NEVER MOVES ON ITS OWN.  `unreadCount` is "records after the
 *     cursor", so it is stable across repeated polls until the user explicitly
 *     acknowledges with `markSeen()`; only `markSeen` persists the new cursor.
 *     (A cursor advanced by polling would silently swallow completions that
 *     arrived while nobody was looking at the panel.)
 *
 *   - FAILURE IS REPORTED, NOT HIDDEN.  A rejected fetch, `!ok`, or
 *     `completions: null` sets `unavailable` and leaves the cursor untouched —
 *     the next successful poll re-reads from the same position, so nothing is
 *     lost and nothing is invented.  A 400 stops the poll loop instead of
 *     retrying a request that cannot become valid.
 *
 *   - NO POLLING AFTER UNMOUNT.  One AbortController per request + an interval
 *     cleared in the effect teardown; a response that lands after teardown is
 *     dropped (the `cancelled` flag), so a late reply cannot setState.
 *
 * The cursor is persisted in sessionStorage (per workspace + session) so a
 * remount of the panel does not replay the warm-up and lose the "unread" state.
 * Storage is best-effort: private modes / quota errors degrade to in-memory.
 */

import { useCallback, useEffect, useRef, useState } from 'react'

// Poll period. Deliberately the same 3000 ms the worker list poll uses
// (WorkerManagementPanel.jsx:866), so the two views refresh in one rhythm.
export const COMPLETIONS_POLL_MS = 3000

const CURSOR_KEY_PREFIX = 'workerCompletionsCursor'

// Cursor storage key — one cursor per (workspace, session) pair.  `sessionId`
// is part of the key because the completion query itself is session scoped.
export function completionsCursorKey(workspaceId, sessionId) {
  return `${CURSOR_KEY_PREFIX}:${workspaceId}:${sessionId ?? ''}`
}

// The exact URL this hook requests (exported so tests and callers can assert on
// it without re-deriving the query string).
export function completionsUrl(workspaceId, sessionId, since) {
  const params = new URLSearchParams({ since: String(since) })
  if (sessionId) params.set('session_id', sessionId)
  return `/api/workspace/${workspaceId}/workers/completions?${params.toString()}`
}

function readCursor(key) {
  try {
    const raw = window.sessionStorage.getItem(key)
    if (raw == null) return null
    const parsed = Number(raw)
    return Number.isInteger(parsed) && parsed >= 0 ? parsed : null
  } catch (_err) {
    // Storage unavailable (private mode, disabled cookies, quota) — degrade to
    // an in-memory cursor instead of failing the panel.
    return null
  }
}

function writeCursor(key, seq) {
  try {
    window.sessionStorage.setItem(key, String(seq))
  } catch (_err) {
    // Best-effort: the cursor still lives in a ref for this mount.
  }
}

export default function useWorkerCompletions({ workspaceId, sessionId } = {}) {
  const [unreadCount, setUnreadCount] = useState(null)
  const [entries, setEntries] = useState([])
  const [seq, setSeq] = useState(null)
  const [dropped, setDropped] = useState(null)
  const [unavailable, setUnavailable] = useState(false)

  const cursorRef = useRef(null) // last seq the USER acknowledged (the `since` we send)
  const seqRef = useRef(null) // last seq the SERVER reported
  const storageKey = completionsCursorKey(workspaceId, sessionId)

  useEffect(() => {
    seqRef.current = seq
  }, [seq])

  useEffect(() => {
    // New (workspace, session) pair → start from THAT pair's persisted cursor.
    cursorRef.current = readCursor(storageKey)
    seqRef.current = null
    setUnreadCount(null)
    setEntries([])
    setSeq(null)
    setDropped(null)
    setUnavailable(false)

    if (!workspaceId) return undefined

    let cancelled = false
    let stopped = false
    let warned = false
    let intervalId = null
    let controller = null

    // One console warning per mount, not one per poll: a registry outage must
    // not produce a log line every 3 s.
    const fail = (reason) => {
      if (cancelled) return
      setUnavailable(true)
      if (!warned) {
        warned = true
        console.warn(`[useWorkerCompletions] ${reason} — completion log unavailable`)
      }
    }

    const poll = async () => {
      if (cancelled || stopped) return
      const warmup = cursorRef.current == null
      const since = warmup ? 0 : cursorRef.current

      controller?.abort()
      controller = new AbortController()

      let res
      try {
        res = await fetch(completionsUrl(workspaceId, sessionId, since), {
          signal: controller.signal,
        })
      } catch (err) {
        if (cancelled || err?.name === 'AbortError') return
        fail(`request failed (${err?.message || 'network error'})`)
        return
      }
      if (cancelled) return

      if (!res.ok) {
        fail(`HTTP ${res.status}`)
        if (res.status === 400) {
          // An invalid cursor cannot become valid by asking again: stop the
          // loop instead of hammering the endpoint with the same bad request.
          stopped = true
          if (intervalId) clearInterval(intervalId)
        }
        return
      }

      let data
      try {
        data = await res.json()
      } catch (_err) {
        if (cancelled) return
        fail('malformed response body')
        return
      }
      if (cancelled) return

      const records = Array.isArray(data?.completions) ? data.completions : null
      if (records == null) {
        // 200 + completions:null ⇒ the job registry is down. Cursor untouched.
        fail('job registry unavailable')
        return
      }

      const nextSeq = Number.isInteger(data?.seq) ? data.seq : since
      seqRef.current = nextSeq
      setSeq(nextSeq)
      setDropped(Number.isInteger(data?.dropped) ? data.dropped : null)
      setUnavailable(false)

      if (warmup) {
        // Baseline probe: everything already in the log predates this panel, so
        // the records are discarded and only the position is remembered.
        cursorRef.current = nextSeq
        writeCursor(storageKey, nextSeq)
        setUnreadCount(0)
        setEntries([])
        return
      }

      // The cursor deliberately stays put, so this is "everything after the
      // cursor", stable across polls until markSeen().
      setEntries(records)
      setUnreadCount(records.length)
    }

    poll()
    intervalId = setInterval(poll, COMPLETIONS_POLL_MS)

    return () => {
      cancelled = true
      if (intervalId) clearInterval(intervalId)
      controller?.abort()
    }
  }, [workspaceId, sessionId, storageKey])

  // The ONLY way the cursor advances: the user acknowledged what they saw.
  const markSeen = useCallback(() => {
    const target = seqRef.current
    if (target == null) return
    cursorRef.current = target
    writeCursor(storageKey, target)
    setUnreadCount(0)
    setEntries([])
  }, [storageKey])

  return {
    unreadCount,
    entries,
    seq,
    dropped,
    unavailable,
    // Whether the counts describe THIS session (the query carries session_id)
    // rather than the whole workspace.
    sessionScoped: Boolean(sessionId),
    markSeen,
  }
}
