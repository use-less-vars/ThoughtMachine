// @vitest-environment jsdom
// --- MessageBubble.test.jsx ---
// Component under test: ../chat/MessageBubble (default export + named exports).
//
// Pins the TWO system-bubble families and their visual separation:
//
//   * persisted notice — role 'system' (or role 'user' + is_system_notification)
//     as delivered by the backend. Rendered with the historic, enclosed
//     .message-system-as-user bubble and WITHOUT .message-ephemeral. The
//     backend's transport tag ('[SYSTEM NOTIFICATION]', see
//     agent/core/message.py:SYSTEM_NOTIFICATION_PREFIX) is not part of the
//     text the operator wrote, so it is stripped from the visible content and
//     kept verbatim in the element's `title`.
//   * ephemeral notice — the same role/flags plus client_only === true
//     (status_message acks, worker paused/stopped/resumed). Those frames are
//     never echoed back by the server and vanish on the next
//     conversation_changed replace, so they additionally carry the
//     .message-ephemeral modifier (muted, dashed).
//
// The wrapper stripping must NOT touch a real user message that happens to
// start with the tag. The backend recognises notices by content
// (agent/core/message.py:is_system_notice_text) as well as through the
// explicit is_system_notification field, but the renderer still only strips
// once a message already renders as system -- so a genuine user message
// keeps its text verbatim.

import React from 'react'
import { describe, it, expect, afterEach } from 'vitest'
import { render, cleanup } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import MessageBubble, { stripSystemNoticeWrapper } from '../chat/MessageBubble'

afterEach(cleanup)

// ── Helpers ────────────────────────────────────────────────────────────────
function renderBubble(msg, index = 0) {
  const { container } = render(<MessageBubble msg={msg} index={index} />)
  const bubble = container.querySelector('.message')
  const paragraph = container.querySelector('.system-text, .message-text')
  return { bubble, paragraph }
}

// ==========================================================================
// 1. stripSystemNoticeWrapper
// ==========================================================================
describe('stripSystemNoticeWrapper', () => {
  it('removes the leading [SYSTEM NOTIFICATION] tag', () => {
    expect(stripSystemNoticeWrapper('[SYSTEM NOTIFICATION] Heads up')).toBe('Heads up')
  })

  it('removes the tag when it is followed by a colon', () => {
    expect(stripSystemNoticeWrapper('[SYSTEM NOTIFICATION]: Heads up')).toBe('Heads up')
  })

  it('matches the tag case-insensitively', () => {
    expect(stripSystemNoticeWrapper('[system notification] heads up')).toBe('heads up')
  })

  it('removes the [System Notice: wrapper', () => {
    expect(stripSystemNoticeWrapper('[System Notice: heads up')).toBe('heads up')
  })

  it('strips the closing bracket of the [System Notice: ...] family', () => {
    expect(stripSystemNoticeWrapper('[System Notice: You were paused by the user. Do not call tools.]'))
      .toBe('You were paused by the user. Do not call tools.')
  })

  it('strips the closing bracket after trailing whitespace, exactly once', () => {
    expect(stripSystemNoticeWrapper('[System Notice: heads up]  ')).toBe('heads up')
  })

  it('returns the original when the [System Notice: ...] body is empty', () => {
    expect(stripSystemNoticeWrapper('[System Notice: ]')).toBe('[System Notice: ]')
  })

  it('preserves a legacy body that ends in its own bracket', () => {
    expect(stripSystemNoticeWrapper('[SYSTEM NOTIFICATION] see [docs]')).toBe('see [docs]')
  })

  it('strips the legacy tag and leaves the body verbatim', () => {
    expect(stripSystemNoticeWrapper('[SYSTEM NOTIFICATION] plain text')).toBe('plain text')
  })

  it('leaves unwrapped text untouched', () => {
    expect(stripSystemNoticeWrapper('Session started.')).toBe('Session started.')
  })

  it('leaves a tag that is not a prefix untouched', () => {
    expect(stripSystemNoticeWrapper('Heads up [SYSTEM NOTIFICATION]')).toBe('Heads up [SYSTEM NOTIFICATION]')
  })

  it('returns the original text when stripping would leave nothing', () => {
    expect(stripSystemNoticeWrapper('[SYSTEM NOTIFICATION]')).toBe('[SYSTEM NOTIFICATION]')
  })

  it('is defensive about null / undefined / non-strings', () => {
    expect(stripSystemNoticeWrapper(null)).toBe('')
    expect(stripSystemNoticeWrapper(undefined)).toBe('')
    expect(stripSystemNoticeWrapper(42)).toBe('42')
  })
})

// ==========================================================================
// 2. Persisted system notice (unchanged bubble, tag hidden)
// ==========================================================================
describe('persisted system notice', () => {
  it('keeps the enclosed system-as-user bubble and adds no ephemeral modifier', () => {
    const { bubble } = renderBubble({ role: 'system', content: 'Heads up' })
    expect(bubble.classList.contains('message-system-as-user')).toBe(true)
    expect(bubble.classList.contains('message-ephemeral')).toBe(false)
  })

  it('hides the transport tag from the visible text and keeps it in title', () => {
    const raw = '[SYSTEM NOTIFICATION] Agent restart required'
    const { paragraph } = renderBubble({ role: 'system', content: raw })
    expect(paragraph).toHaveTextContent('Agent restart required')
    expect(paragraph.textContent).not.toContain('[SYSTEM NOTIFICATION]')
    expect(paragraph.getAttribute('title')).toBe(raw)
  })

  it('leaves title unset for content that carries no tag', () => {
    const { paragraph } = renderBubble({ role: 'system', content: 'Token usage has returned to safe levels.' })
    expect(paragraph.getAttribute('title')).toBeNull()
    expect(paragraph).toHaveTextContent('Token usage has returned to safe levels.')
  })

  it('renders role user + is_system_notification through the same path', () => {
    const raw = '[SYSTEM NOTIFICATION] Turn limit near (Turns: 18)'
    const { bubble, paragraph } = renderBubble({ role: 'user', content: raw, is_system_notification: true })
    expect(bubble.classList.contains('message-system-as-user')).toBe(true)
    expect(bubble.classList.contains('message-ephemeral')).toBe(false)
    expect(paragraph.textContent).toBe('Turn limit near (Turns: 18)')
  })
})

// ==========================================================================
// 3. Ephemeral (client-only) notice
// ==========================================================================
describe('ephemeral client-only notice', () => {
  it('adds the message-ephemeral modifier alongside the system role class', () => {
    const { bubble } = renderBubble({ role: 'system', content: '⏸ Pausing…', client_only: true })
    expect(bubble.classList.contains('message-system-as-user')).toBe(true)
    expect(bubble.classList.contains('message-ephemeral')).toBe(true)
  })

  it('treats only client_only === true as ephemeral', () => {
    const { bubble } = renderBubble({ role: 'system', content: '⏸ Pausing…', client_only: 'yes' })
    expect(bubble.classList.contains('message-ephemeral')).toBe(false)
  })

  it('never marks an ordinary assistant message ephemeral', () => {
    const { bubble } = renderBubble({ role: 'assistant', content: 'plain answer' })
    expect(bubble.classList.contains('message-ephemeral')).toBe(false)
  })
})

// ==========================================================================
// 4. Tag stripping must not leak onto real user content
// ==========================================================================
describe('user message starting with the tag', () => {
  it('is rendered verbatim (no flag, no strip)', () => {
    const raw = '[SYSTEM NOTIFICATION] this is literally what I typed'
    const { bubble, paragraph } = renderBubble({ role: 'user', content: raw })
    expect(bubble.classList.contains('message-user')).toBe(true)
    expect(bubble.classList.contains('message-ephemeral')).toBe(false)
    expect(paragraph.textContent).toBe(raw)
    expect(paragraph.getAttribute('title')).toBeNull()
  })
})

// ==========================================================================
// 5. Paused draft is provisional, never an assistant answer
// ==========================================================================
describe('paused draft', () => {
  it('renders with the paused-draft role style and its own content path', () => {
    const text = 'The answer stopped mid-sentence because the run was paused'
    const { bubble, paragraph } = renderBubble({ role: 'paused_draft', content: text })
    expect(bubble.classList.contains('message-paused-draft')).toBe(true)
    expect(bubble.classList.contains('message-assistant')).toBe(false)
    expect(bubble).toHaveTextContent('⏸ Paused draft')
    expect(paragraph).toHaveTextContent(text)
  })
})


// ==========================================================================
// 6. Notice severity scale — one red (security), everything else grey
// ==========================================================================
// The colours themselves live in styles.css (.message-severity-*); what the
// component must guarantee is that EVERY notice bubble lands on the scale, at
// exactly one rung, and that only a permission change reaches 'danger'.
const SEVERITY_CLASSES = [
  'message-severity-danger',
  'message-severity-warning',
  'message-severity-info',
]

function severityClassesOf(bubble) {
  return SEVERITY_CLASSES.filter((cls) => bubble.classList.contains(cls))
}

describe('notice severity scale', () => {
  it('a permission change is the one alarming (danger) notice', () => {
    const { bubble } = renderBubble({
      role: 'user',
      content: '[System Notice: Tools were granted for this session.]',
      is_system_notification: true,
      metadata: { warning_id: 'w-1', system_notice: true, kind: 'permissions_changed' },
    })
    expect(bubble.classList.contains('message-system-notice')).toBe(true)
    expect(severityClassesOf(bubble)).toEqual(['message-severity-danger'])
  })

  it('an untagged token warning is grey (warning), never red', () => {
    const { bubble } = renderBubble({
      role: 'user',
      content: '[SYSTEM NOTIFICATION] **Token usage warning: Conversation is nearing context window limits** (1,234 tokens).',
      is_system_notification: true,
    })
    expect(bubble.classList.contains('message-system-as-user')).toBe(true)
    expect(severityClassesOf(bubble)).toEqual(['message-severity-warning'])
  })

  it('lifecycle chatter is the quiet rung (info)', () => {
    const { bubble } = renderBubble({
      role: 'user',
      content: '[System Notice: You were stopped by the user.]',
      is_system_notification: true,
      metadata: { warning_id: 'w-2', system_notice: true, kind: 'stop_notice' },
    })
    expect(bubble.classList.contains('message-system-notice')).toBe(true)
    expect(severityClassesOf(bubble)).toEqual(['message-severity-info'])
  })

  it('an unrecognised kind falls to info, not danger', () => {
    const { bubble } = renderBubble({
      role: 'user',
      content: '[System Notice: something happened]',
      is_system_notification: true,
      metadata: { warning_id: 'w-3', system_notice: true, kind: 'brand_new_kind' },
    })
    expect(severityClassesOf(bubble)).toEqual(['message-severity-info'])
  })

  it('a plain system row (no metadata.system_notice) is on the scale too', () => {
    const { bubble } = renderBubble({ role: 'system', content: 'Token usage has returned to safe levels.' })
    expect(severityClassesOf(bubble)).toEqual(['message-severity-info'])
  })

  it('an ordinary message never joins the scale', () => {
    const assistant = renderBubble({ role: 'assistant', content: 'plain answer' })
    expect(severityClassesOf(assistant.bubble)).toEqual([])
    const user = renderBubble({ role: 'user', content: 'my question' })
    expect(severityClassesOf(user.bubble)).toEqual([])
  })

  it('keeps the ephemeral modifier independent of the severity rung', () => {
    const { bubble } = renderBubble({
      role: 'user',
      content: '[System Notice: You were stopped by the user.]',
      is_system_notification: true,
      client_only: true,
      metadata: { warning_id: 'w-4', system_notice: true, kind: 'stop_notice' },
    })
    expect(bubble.classList.contains('message-ephemeral')).toBe(true)
    expect(severityClassesOf(bubble)).toEqual(['message-severity-info'])
  })
})


// ==========================================================================
// 7. React.memo comparator — metadata-backed classes must re-render
// ==========================================================================
// The bubble root carries TWO class values that are derived from msg.metadata
// rather than from a compared field: the bubble family (metadata.system_notice
// → .message-system-notice vs .message-system-as-user) and the severity rung
// (metadata.kind → .message-severity-*). Callers hand the bubble a freshly
// built message object on every store update, so a message whose CONTENT and
// every other compared field are identical but whose metadata was retagged must
// still re-render — otherwise the class (and the colour it selects) freezes at
// whatever the first render resolved.
describe('memo comparator — metadata-derived classes', () => {
  const NOTICE_TEXT = '[System Notice: Tools were granted for this session.]'

  function noticeMsg(kind) {
    return {
      role: 'user',
      content: NOTICE_TEXT,
      is_system_notification: true,
      metadata: { warning_id: 'w-9', system_notice: true, kind },
    }
  }

  it('re-renders when a metadata kind change moves the severity rung', () => {
    const { container, rerender } = render(
      <MessageBubble msg={noticeMsg('permissions_changed')} index={0} />
    )
    expect(severityClassesOf(container.querySelector('.message')))
      .toEqual(['message-severity-danger'])

    // Same instance, same index, same content — ONLY metadata.kind differs.
    rerender(<MessageBubble msg={noticeMsg('pause_nudge')} index={0} />)

    expect(severityClassesOf(container.querySelector('.message')))
      .toEqual(['message-severity-info'])
  })

  it('re-renders when metadata starts marking the row as an enclosed notice', () => {
    const unmarked = {
      role: 'user',
      content: NOTICE_TEXT,
      is_system_notification: true,
    }
    const { container, rerender } = render(<MessageBubble msg={unmarked} index={0} />)
    expect(container.querySelector('.message').classList.contains('message-system-as-user'))
      .toBe(true)

    // Again: content and every other compared field are unchanged; the row is
    // only now tagged metadata.system_notice === true.
    rerender(
      <MessageBubble
        msg={{ ...unmarked, metadata: { warning_id: 'w-9', system_notice: true, kind: 'pause_nudge' } }}
        index={0}
      />
    )

    const bubble = container.querySelector('.message')
    expect(bubble.classList.contains('message-system-notice')).toBe(true)
    expect(bubble.classList.contains('message-system-as-user')).toBe(false)
  })
})

