// @vitest-environment jsdom
/*
 * TabBar.test.jsx
 *
 * Label contract: a tab must be named TRUTHFULLY — the real session name when
 * we have one, else the first 8 chars of its session id (App passes the
 * sessionId as the tab id, so the label names something the operator can match
 * to a session). 'Untitled' named nothing and is gone; the SessionTab header
 * (see SessionRename.test.jsx) uses the same chain, so strip and header agree.
 */
import React from 'react'
import { describe, it, expect, beforeEach, afterEach } from 'vitest'
import { render, cleanup } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import TabBar from '../TabBar'

const noop = () => {}

function labels() {
  return Array.from(document.querySelectorAll('.tab-item .tab-label')).map((n) => n.textContent)
}

beforeEach(() => {
  cleanup()
})

afterEach(() => {
  cleanup()
})

describe('TabBar label fallback', () => {
  it('falls back to the tab id for an empty/absent name and keeps a real name', () => {
    render(
      <TabBar
        tabs={[{ id: 'a', name: '' }, { id: 'b' }, { id: 'c', name: 'Real Name' }]}
        activeTabId="a"
        onSelectTab={noop}
        onCloseTab={noop}
        onNewTab={noop}
      />
    )
    expect(labels()).toEqual(['a', 'b', 'Real Name'])
  })

  it('shows the first 8 chars of the session id for a nameless tab and carries the FULL id in title', () => {
    const longId = 'abcdef12-3456-7890-abcd-ef1234567890'
    render(
      <TabBar
        tabs={[{ id: longId, name: '' }, { id: 'short', name: 'Named' }]}
        activeTabId={longId}
        onSelectTab={noop}
        onCloseTab={noop}
        onNewTab={noop}
      />
    )
    // 8 chars of the id, never the generic 'Untitled'.
    expect(labels()).toEqual(['abcdef12', 'Named'])
    expect(document.body.textContent).not.toContain('Untitled')
    const items = document.querySelectorAll('.tab-item')
    // The tooltip carries the whole id, not the truncated label.
    expect(items[0]).toHaveAttribute('title', longId)
    expect(items[1]).toHaveAttribute('title', 'Named')
  })
})
