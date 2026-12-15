/*
 * WorkerCompletionBadge.jsx
 *
 * Presentation only — the unread-completion chip that sits at the top of the
 * worker panel frame (WorkerPanelArea).  All state (cursor, polling, failure)
 * lives in useWorkerCompletions; this component renders what it is handed and
 * reports the single user action back (`markSeen`).
 *
 * Three states, and the difference between them matters:
 *
 *   unreadCount > 0       → amber chip "N finished since you last looked".
 *                           Clicking expands the list of those completions.
 *   unreadCount === 0     → render NOTHING (nothing to say).
 *   unavailable / null    → neutral (NOT amber, NOT red) "completion log
 *                           unavailable".  A registry outage must never look
 *                           like "0 finished" — that would be a confident lie.
 *
 * Inline styles only (this file owns no CSS class).
 */

import React, { useState } from 'react'

const COLORS = {
  surface: '#1e1e2e',
  text: '#cdd6f4',
  secondary: '#a6adc8',
  border: '#45475a',
  amber: '#f9e2af',
  green: '#a6e3a1',
}

const UNAVAILABLE_COPY = 'completion log unavailable'

// job ids are opaque and long; the panel is narrow, so show the head only.
function truncateId(id) {
  if (typeof id !== 'string' || !id) return null
  return id.length > 12 ? `${id.slice(0, 8)}…` : id
}

export default function WorkerCompletionBadge({
  unreadCount = null,
  entries = [],
  dropped = null,
  unavailable = false,
  sessionScoped = false,
  markSeen,
}) {
  const [open, setOpen] = useState(false)
  // The counts only describe THIS session when the query carried a session_id;
  // say so, because an unscoped chip would read as "the whole workspace".
  const scopeLabel = sessionScoped ? ' in this session' : ''

  if (unavailable || unreadCount == null) {
    return (
      <div
        title="The backend could not read the completion log (job registry unavailable). No completions are lost — the cursor this panel sends is unchanged."
        style={{
          flexShrink: 0,
          padding: '.3rem .6rem',
          fontFamily: 'var(--font-mono, monospace)',
          fontSize: '.72rem',
          color: COLORS.secondary,
          borderBottom: `1px solid ${COLORS.border}`,
        }}
      >
        {UNAVAILABLE_COPY}
      </div>
    )
  }

  if (unreadCount <= 0) return null

  const rows = Array.isArray(entries) ? entries : []
  const evicted = Number.isInteger(dropped) && dropped > 0 ? dropped : 0

  return (
    <div
      style={{
        flexShrink: 0,
        display: 'flex',
        flexDirection: 'column',
        background: COLORS.surface,
        borderBottom: `1px solid ${COLORS.border}`,
      }}
    >
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        title={`${open ? 'Hide' : 'Show'} the completed workers${scopeLabel}`}
        style={{
          alignSelf: 'flex-start',
          margin: '.25rem .5rem',
          display: 'inline-flex',
          alignItems: 'center',
          gap: '.35rem',
          padding: '.2rem .55rem',
          background: COLORS.surface,
          border: `1px solid ${COLORS.amber}`,
          borderRadius: 999,
          color: COLORS.amber,
          fontFamily: 'var(--font-mono, monospace)',
          fontSize: '.75rem',
          cursor: 'pointer',
        }}
      >
        <span>
          {unreadCount} finished since you last looked
          {sessionScoped ? ' (this session)' : ''}
        </span>
        <span aria-hidden="true">{open ? '▴' : '▾'}</span>
      </button>

      {open && (
        <div
          style={{
            margin: '0 .5rem .35rem',
            padding: '.3rem .5rem',
            background: COLORS.surface,
            border: `1px solid ${COLORS.border}`,
            borderRadius: 6,
            fontSize: '.72rem',
            fontFamily: 'var(--font-mono, monospace)',
          }}
        >
          {evicted > 0 && (
            <div style={{ color: COLORS.secondary, paddingBottom: '.2rem' }}>
              {evicted} earlier completions {evicted === 1 ? 'was' : 'were'} evicted from the log
            </div>
          )}
          {rows.length === 0 && (
            <div style={{ color: COLORS.secondary }}>no completion details available</div>
          )}
          {rows.map((entry, idx) => {
            const jobId = truncateId(entry?.job_id)
            return (
              <div
                key={entry?.seq ?? idx}
                style={{
                  display: 'flex',
                  flexWrap: 'wrap',
                  alignItems: 'baseline',
                  gap: '.4rem',
                  padding: '.15rem 0',
                  borderTop: idx === 0 ? 'none' : `1px solid ${COLORS.border}`,
                }}
              >
                {entry?.worker_name && (
                  <span style={{ color: COLORS.text }}>{entry.worker_name}</span>
                )}
                {entry?.status && (
                  <span style={{ color: COLORS.secondary }}>{entry.status}</span>
                )}
                {jobId && (
                  <span style={{ color: COLORS.secondary, opacity: 0.8 }} title={entry.job_id}>
                    {jobId}
                  </span>
                )}
                {entry?.completed_at && (
                  <span style={{ color: COLORS.secondary }}>{entry.completed_at}</span>
                )}
              </div>
            )
          })}
          {typeof markSeen === 'function' && (
            <button
              type="button"
              onClick={() => {
                markSeen()
                setOpen(false)
              }}
              style={{
                marginTop: '.35rem',
                padding: '.1rem .45rem',
                background: 'transparent',
                border: `1px solid ${COLORS.green}`,
                borderRadius: 4,
                color: COLORS.green,
                fontFamily: 'inherit',
                fontSize: '.72rem',
                cursor: 'pointer',
              }}
            >
              mark seen
            </button>
          )}
        </div>
      )}
    </div>
  )
}
