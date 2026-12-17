/*
 * TabBar.jsx
 *
 * Top tab bar that displays open session tabs (like browser tabs).
 * Each tab shows the session name and a close (✕) button.
 * A "+" button creates a new tab.
 *
 * Props:
 *   tabs            — array of { id, name }
 *   activeTabId     — currently active tab id
 *   onSelectTab     — called with (tabId)
 *   onCloseTab      — called with (tabId)
 *   onNewTab        — called with ()
 *   runningStates   — { [tabId]: status }
 */

import React from 'react'

function _tabStatusClass(status) {
  switch (status) {
    case 'RUNNING':
      return 'running'
    case 'PAUSED':
      return 'paused'
    case 'PAUSING':
      return 'pausing'
    case 'WAITING_FOR_USER':
      return 'running'
    default:
      return 'idle'
  }
}

// Truthful tab label: the real session name when we have one, else the first
// 8 chars of the tab id (App passes the sessionId as the tab id). 'Untitled'
// named nothing the operator could recognise or match to a session.
function _tabLabel(tab) {
  return tab.name || (tab.id ? String(tab.id).slice(0, 8) : '')
}

export default function TabBar({ tabs, activeTabId, onSelectTab, onCloseTab, onNewTab, onLoggingClick, runningStates = {} }) {
  if (tabs.length === 0) {
    return null
  }

  return (
    <div className="tab-bar">
      <div className="tab-list">
        {tabs.map((tab) => (
          <div
            key={tab.id}
            className={`tab-item ${activeTabId === tab.id ? 'tab-active' : ''} ${_tabStatusClass(runningStates[tab.id])}`}
            onClick={() => onSelectTab(tab.id)}
            title={tab.name || tab.id}
          >
            <span className="tab-label">{_tabLabel(tab)}</span>
            <button
              className="tab-close-btn"
              onClick={(e) => {
                e.stopPropagation()
                onCloseTab(tab.id)
              }}
              title="Close session"
            >
              ✕
            </button>
          </div>
        ))}
        <button className="tab-new-btn" onClick={onNewTab} title="New session">
          +
        </button>
      </div>
      <div className="tab-actions">
        <button className="tab-action-btn" onClick={onLoggingClick} title="Toggle logging panel">
          Logging
        </button>
      </div>
    </div>
  )
}
