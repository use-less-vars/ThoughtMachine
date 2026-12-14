/*
 * WaitingOnWorkers.jsx
 *
 * The one sign, inside the transcript, that the agent is deliberately blocked
 * on a Worker call (a `join` / `wait_for_job` can hold the turn for minutes and
 * is otherwise indistinguishable from model latency).
 *
 * HARD RULE: it may only claim what the transcript itself proves. It reads
 * nothing but the `messages` array it is handed — never socket events — and it
 * never asserts worker health, only what the agent's own call says. A call that
 * was already pending when this component mounted (a restored history snapshot)
 * gets NO duration: no timer for a wait this component did not personally see
 * begin.
 */

import React, { useEffect, useRef, useState } from 'react'
import { derivePendingWorkerCalls } from './waitingOnWorkers'

/* Coarse, human-scale duration: `12s` under a minute, `2m` from there on. */
function formatElapsed(ms) {
  const seconds = Math.floor(ms / 1000)
  if (seconds < 60) return `${seconds}s`
  return `${Math.floor(seconds / 60)}m`
}

function WaitingOnWorkers({ messages }) {
  const { waitingTargets, waitingCalls, runningCalls, calls } = derivePendingWorkerCalls(messages)

  // tool_call_id -> firstSeenMs. `null` marks a call that was already pending
  // on the mount pass: its wait started before this component existed.
  const firstSeenRef = useRef(new Map())
  const mountPassRef = useRef(true)
  const [, forceTick] = useState(0)

  // Recorded on every render so a call that appears later gets a real
  // timestamp while a restored one stays untimed.
  for (const call of calls) {
    if (firstSeenRef.current.has(call.tool_call_id)) continue
    firstSeenRef.current.set(call.tool_call_id, mountPassRef.current ? null : Date.now())
  }
  mountPassRef.current = false

  let oldestFirstSeen = null
  for (const call of calls) {
    const seen = firstSeenRef.current.get(call.tool_call_id)
    if (typeof seen !== 'number') continue
    if (oldestFirstSeen === null || seen < oldestFirstSeen) oldestFirstSeen = seen
  }
  const hasTimer = oldestFirstSeen !== null
  const elapsedMs = hasTimer ? Date.now() - oldestFirstSeen : 0
  // Nothing worth counting under a full second: the first age the reader can
  // see is `1s`, never a `0s` flash on the tick the wait began.
  const elapsedText = hasTimer && elapsedMs >= 1000 ? formatElapsed(elapsedMs) : ''

  useEffect(() => {
    if (!hasTimer) return undefined
    const id = setInterval(() => forceTick((n) => n + 1), 1000)
    return () => clearInterval(id)
  }, [hasTimer])

  if (waitingCalls + runningCalls === 0) return null

  let sentence
  if (waitingCalls > 0) {
    if (waitingTargets === null) sentence = '⏳ Waiting on workers…'
    else if (waitingTargets === 1) sentence = '⏳ Waiting on 1 worker…'
    else sentence = `⏳ Waiting on ${waitingTargets} workers…`
    if (runningCalls > 0) sentence += ` (+${runningCalls} running)`
  } else if (runningCalls === 1) {
    sentence = '⚙ Worker running…'
  } else {
    sentence = `⚙ ${runningCalls} workers running…`
  }

  return (
    <div
      role="status"
      aria-live="polite"
      style={{
        display: 'flex',
        gap: 8,
        alignItems: 'center',
        alignSelf: 'flex-start',
        marginTop: 4,
        backgroundColor: '#1e1e2e',
        border: '1px solid #45475a',
        borderRadius: 6,
        padding: '10px 12px',
        fontSize: 12,
        color: '#f9e2af',
      }}
    >
      <span>{sentence}</span>
      {elapsedText ? <span style={{ color: '#a6adc8' }}>· {elapsedText}</span> : null}
    </div>
  )
}

export default WaitingOnWorkers
