// --- noticeSeverity.test.js ---
// Unit under test: ../noticeSeverity (the transcript's notice severity scale).
//
// Contract pinned here:
//   * exactly ONE kind is allowed the alarming red — `permissions_changed`
//     (the F1/security flow). Nothing else may reach 'danger', because a scale
//     with two alarms has none.
//   * a degradation (token / turn / time / budget warnings) is 'warning'.
//   * lifecycle chatter is 'info', and anything the scale does not recognise is
//     'info' too: an unknown notice fails QUIET, never red.
//
// The untagged cases are the notices built in components/chat/adaptWorkerEvent.js:
// they carry `is_system_notification: true` and NO metadata at all (no kind to
// read), so only their sentence is left to classify on. The fixtures below are
// the sentences agent/core/state.py emits.
//
// The two transport prefixes ('[System Notice:' from the backend helper,
// '[SYSTEM NOTIFICATION]' from the worker-event adapter) are presentation only
// and must never change a severity.

import { describe, it, expect } from 'vitest'
import {
  NOTICE_SEVERITY,
  SEVERITY_CLASS,
  SECURITY_KINDS,
  WARNING_KINDS,
  noticeSeverity,
  noticeSeverityClass,
} from '../noticeSeverity'

/* A backend notice exactly as agent/core/message.py:make_system_notice builds
 * it: role 'user', is_system_notification, metadata carrying the required kind
 * and the '[System Notice:' transport prefix. */
function backendNotice(kind, text = 'Heads up') {
  return {
    role: 'user',
    content: `[System Notice: ${text}]`,
    is_system_notification: true,
    metadata: { warning_id: 'w-1', system_notice: true, kind },
  }
}

/* An untagged notice as components/chat/adaptWorkerEvent.js builds it: no
 * metadata key at all. */
function untaggedNotice(content, role = 'user') {
  return { role, content: `[SYSTEM NOTIFICATION] ${content}`, is_system_notification: true }
}

// ==========================================================================
// 1. The scale itself
// ==========================================================================
describe('the scale has three rungs and one red', () => {
  it('names the three severities', () => {
    expect(NOTICE_SEVERITY).toEqual({ DANGER: 'danger', WARNING: 'warning', INFO: 'info' })
  })

  it('maps every severity to its own modifier class', () => {
    const classes = Object.values(SEVERITY_CLASS)
    expect(classes).toEqual([
      'message-severity-danger',
      'message-severity-warning',
      'message-severity-info',
    ])
    expect(new Set(classes).size).toBe(3)
    for (const severity of Object.values(NOTICE_SEVERITY)) {
      expect(SEVERITY_CLASS[severity]).toBe(`message-severity-${severity}`)
    }
  })

  it('reserves danger for security kinds alone', () => {
    expect(SECURITY_KINDS).toEqual(['permissions_changed'])
  })
})

// ==========================================================================
// 2. The complete production kind set (grep 'make_system_notice')
// ==========================================================================
describe('backend kinds map onto the scale', () => {
  it('a permission change is the one alarming notice', () => {
    expect(noticeSeverity(backendNotice('permissions_changed', 'Tools were granted'))).toBe('danger')
  })

  it('a completed worker is info', () => {
    expect(noticeSeverity(backendNotice('worker_completed', 'Worker finished'))).toBe('info')
  })

  it('pause / resume / report / stop are all info', () => {
    for (const kind of ['pause_nudge', 'resume_notice', 'report_required', 'stop_notice']) {
      expect(noticeSeverity(backendNotice(kind))).toBe('info')
    }
  })

  it('no production kind other than permissions_changed is danger', () => {
    const productionKinds = [
      'pause_nudge',
      'resume_notice',
      'report_required',
      'stop_notice',
      'permissions_changed',
      'worker_completed',
    ]
    const dangers = productionKinds.filter((kind) => noticeSeverity(backendNotice(kind)) === 'danger')
    expect(dangers).toEqual(['permissions_changed'])
  })

  it('a degradation kind is warning, not danger', () => {
    for (const kind of WARNING_KINDS) {
      expect(noticeSeverity(backendNotice(kind))).toBe('warning')
    }
  })
})

// ==========================================================================
// 3. Untagged notices: the content heuristic (adaptWorkerEvent family)
// ==========================================================================
describe('untagged warnings read as warning', () => {
  it('a token warning', () => {
    const msg = untaggedNotice(
      '**Token usage warning: Conversation is nearing context window limits** (1,234 tokens). Please summarize.'
    )
    expect(noticeSeverity(msg)).toBe('warning')
  })

  it('a token CRITICAL notice', () => {
    const msg = untaggedNotice(
      'Token usage is at the critical threshold (95,000 tokens). Please summarize to reduce context size or complete work.'
    )
    expect(noticeSeverity(msg)).toBe('warning')
  })

  it('a turn-limit warning and a turn-limit critical', () => {
    expect(noticeSeverity(untaggedNotice(
      '**Turn limit warning**: You are running out of turns (18/20). Please finish your work and prepare a final response. (Turns: 18)'
    ))).toBe('warning')
    expect(noticeSeverity(untaggedNotice(
      '**Turn limit critical**: You are at turn 20/20. Tool restrictions are now active. Only Respond is available.'
    ))).toBe('warning')
  })

  it('a time warning and a timeout', () => {
    expect(noticeSeverity(untaggedNotice(
      '**Time warning**: Agent has been running for 240.0s (120.0s remaining before timeout). (Elapsed: 240s)'
    ))).toBe('warning')
    expect(noticeSeverity(untaggedNotice(
      '**Time critical**: Agent has exceeded the timeout (360s). Tool restrictions are now active.'
    ))).toBe('warning')
  })
})

describe('untagged all-clear notices stay quiet', () => {
  it('a context_summarized notice is info, not a warning', () => {
    const msg = untaggedNotice(
      'Context has been summarized. You now have a fresh context window and full access to tools. (Tokens: 5000)'
    )
    expect(noticeSeverity(msg)).toBe('info')
  })

  it('a token recovery notice is info', () => {
    expect(noticeSeverity(untaggedNotice(
      'Token usage has returned to safe levels after summarization.'
    ))).toBe('info')
  })

  it('worker lifecycle notices are info', () => {
    for (const text of ['🧵 Started with input: do the thing', '✅ Completed', '⏸ Paused at user request']) {
      expect(noticeSeverity(untaggedNotice(text, 'system'))).toBe('info')
    }
  })
})

// ==========================================================================
// 4. Fail quiet: unknown kinds and malformed input
// ==========================================================================
describe('an unrecognised notice is info, never red', () => {
  it('a kind the scale does not know', () => {
    expect(noticeSeverity(backendNotice('some_future_kind', 'something happened'))).toBe('info')
  })

  it('a kind that merely sounds alarming', () => {
    expect(noticeSeverity(backendNotice('critical_warning_error'))).toBe('info')
  })

  it('no metadata at all and neutral text', () => {
    expect(noticeSeverity({ role: 'system', content: '[SYSTEM NOTIFICATION] System notification' }))
      .toBe('info')
  })

  it('a missing message', () => {
    expect(noticeSeverity(undefined)).toBe('info')
    expect(noticeSeverity(null)).toBe('info')
    expect(noticeSeverity({})).toBe('info')
  })

  it('a non-string kind neither throws nor escalates', () => {
    expect(noticeSeverity({ metadata: { system_notice: true, kind: null }, content: '' })).toBe('info')
    expect(noticeSeverity({ metadata: { system_notice: true, kind: 42 }, content: '' })).toBe('info')
  })
})

// ==========================================================================
// 5. Transport prefixes are presentation, not severity
// ==========================================================================
describe('the transport prefix never changes a severity', () => {
  it('the same body under both prefixes gets the same severity', () => {
    const body = '**Time warning**: Agent has been running for 240.0s.'
    const backend = backendNotice('time_warning', body)
    const untagged = untaggedNotice(body)
    expect(noticeSeverity(backend)).toBe('warning')
    expect(noticeSeverity(untagged)).toBe('warning')
  })

  it('dangerous-looking prose cannot escalate an untagged notice to red', () => {
    const msg = {
      role: 'user',
      content: '[System Notice: Tools were granted. Review the change.]',
      is_system_notification: true,
      metadata: { system_notice: true },
    }
    expect(noticeSeverity(msg)).toBe('info')
  })
})

// ==========================================================================
// 6. The class helper
// ==========================================================================
describe('noticeSeverityClass', () => {
  it('returns the modifier class for each rung', () => {
    expect(noticeSeverityClass(backendNotice('permissions_changed'))).toBe('message-severity-danger')
    expect(noticeSeverityClass(backendNotice('token_warning'))).toBe('message-severity-warning')
    expect(noticeSeverityClass(backendNotice('stop_notice'))).toBe('message-severity-info')
  })

  it('agrees with noticeSeverity for every production kind', () => {
    const productionKinds = [
      'pause_nudge',
      'resume_notice',
      'report_required',
      'stop_notice',
      'permissions_changed',
      'worker_completed',
    ]
    for (const kind of productionKinds) {
      const msg = backendNotice(kind)
      expect(noticeSeverityClass(msg)).toBe(SEVERITY_CLASS[noticeSeverity(msg)])
    }
  })
})
