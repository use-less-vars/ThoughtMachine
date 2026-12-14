/*
 * StatusBar.jsx
 *
 * Shows session status (coloured dot + label), tokensIn/Out, contextLength.
 *
 * The status dot carries `data-state` with the raw session state string, so CSS
 * (and tests) can tell apart states that share a colour — notably the transient
 * PAUSING from the settled PAUSED, which also gets a "Resume to continue" hint.
 *
 * The incoming token is normalised (trimmed + lower-cased) before matching, so
 * `paused`, `Paused` and `PAUSED` all land on the same branch instead of falling
 * through to the idle default. `data-state` keeps the RAW prop untouched.
 *
 * Props: status, tokensIn, tokensOut, contextLength
 */

import React from 'react'

function normaliseStatus(status) {
  return String(status ?? '')
    .trim()
    .toLowerCase()
}

function statusDisplay(status) {
  const token = normaliseStatus(status)

  switch (token) {
    case 'idle':
      return { className: 'status-idle', label: '● Idle' }
    case 'running':
      return { className: 'status-running', label: '● Running' }
    case 'pausing':
      return { className: 'status-pausing', label: '⏸ Pausing…' }
    case 'paused':
      return {
        className: 'status-paused',
        label: '⏸ Paused',
        hint: 'Resume to continue',
      }
    case 'waiting_for_user':
      return { className: 'status-waiting', label: '● Waiting' }
    default:
      // Fail-open: echo the (normalised) token under the idle styling.
      return { className: 'status-idle', label: token }
  }
}

function StatusBar({ status, tokensIn, tokensOut, contextLength }) {
  const { className, label, hint } = statusDisplay(status)

  return (
    <div className="status-bar">
      <span className={`status-indicator ${className}`} data-state={status}>
        {label}
        {hint ? <span className="status-hint">{hint}</span> : null}
      </span>
      <span className="status-sep">|</span>
      <span>Tokens: In={tokensIn} / Out={tokensOut}</span>
      <span className="status-sep">|</span>
      <span>Context: {contextLength}</span>
    </div>
  )
}

export default React.memo(StatusBar)
