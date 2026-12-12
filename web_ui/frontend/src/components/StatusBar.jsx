/*
 * StatusBar.jsx
 *
 * Shows session status (coloured dot + label), tokensIn/Out, contextLength.
 *
 * The status dot carries `data-state` with the raw session state string, so CSS
 * (and tests) can tell apart states that share a colour — notably the transient
 * PAUSING from the settled PAUSED, which also gets a "Resume to continue" hint.
 *
 * Props: status, tokensIn, tokensOut, contextLength
 */

import React from 'react'

function statusDisplay(status) {
  switch (status) {
    case 'IDLE':
      return { className: 'status-idle', label: '● Idle' }
    case 'RUNNING':
      return { className: 'status-running', label: '● Running' }
    case 'PAUSING':
      return { className: 'status-pausing', label: '⏸ Pausing…' }
    case 'PAUSED':
      return {
        className: 'status-paused',
        label: '⏸ Paused',
        hint: 'Resume to continue',
      }
    case 'WAITING_FOR_USER':
      return { className: 'status-waiting', label: '● Waiting' }
    default:
      return { className: 'status-idle', label: status }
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
