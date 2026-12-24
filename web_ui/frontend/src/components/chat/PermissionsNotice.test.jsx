// @vitest-environment jsdom
/*
 * PermissionsNotice.test.jsx — the operator-facing body of a
 * 'permissions_changed' system notice.
 *
 * The defect this pins: the backend builds that notice for the MODEL
 * (web_ui.backend.session_routes._permissions_changed_text embeds the whole
 * effective grant map as compact JSON), and the transcript printed it verbatim,
 * so the operator read
 *     Your permissions have been updated. Current permissions: {"ci":"banned",…}.
 * The backend string is deliberate and pinned byte-exactly by
 * web_ui/backend/tests/test_permission_routes.py — the fix is display-only, so
 * these tests assert the DISPLAY: prose without the blob, one chip per grain in
 * canonical order, human words ('Disabled', not the 'Banned' token), and a
 * total fallback to today's paragraph whenever no map can be trusted.
 */
import React from 'react'
import { describe, it, expect, afterEach } from 'vitest'
import { render, cleanup } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import PermissionsNotice, {
  CANONICAL_PERMISSION_ORDER,
  extractPermissionMap,
  noticeSentence,
  grainLabel,
  orderPermissionEntries,
} from './PermissionsNotice'
import MessageBubble from './MessageBubble'
import useStore from '../../store/useStore'

afterEach(() => {
  cleanup()
  // Never leak a served vocabulary into the next test.
  useStore.setState({ permissionVocab: {} })
})

// ── Fixtures ───────────────────────────────────────────────────────────────
const KIND = 'permissions_changed'

// The nine grains the security gate emits (security/security_gate.py
// _merge_with_capabilities), deliberately in the blob's alphabetical order —
// the chip row must NOT inherit it.
const EFFECTIVE = {
  ci: 'banned',
  container: true,
  credential: 'use',
  filesystem: 'write',
  git: 'write_on_feature_branch',
  host_bash: 'allow',
  mcp: 'connect',
  network: 'outbound',
  visual: 'banned',
}

const noticeText = (map) =>
  'Your permissions have been updated. Current permissions: ' +
  `${JSON.stringify(map)}. Adjust your plan accordingly.`

// ── Helpers ────────────────────────────────────────────────────────────────
const renderNotice = (text, metadata = { kind: KIND }) => {
  const { container } = render(<PermissionsNotice text={text} metadata={metadata} />)
  return container
}

const chips = (container) => Array.from(container.querySelectorAll('.permission-chip'))
const grains = (container) => chips(container).map((chip) => chip.getAttribute('data-grain'))
const labels = (container) =>
  chips(container).map((chip) => chip.querySelector('.permission-chip-value').textContent)
const grainLabels = (container) =>
  chips(container).map((chip) => chip.querySelector('.permission-chip-grain').textContent)

const renderBubble = (msg) => render(<MessageBubble msg={msg} index={0} />).container

// ==========================================================================
// 1. Happy path — nine grains, canonical order, human labels, no JSON
// ==========================================================================
describe('permissions_changed notice — happy path', () => {
  it('renders one chip per grain in canonical order with human labels', () => {
    const container = renderNotice(noticeText(EFFECTIVE))

    expect(CANONICAL_PERMISSION_ORDER).toEqual([
      'filesystem',
      'network',
      'git',
      'mcp',
      'host_bash',
      'container',
      'ci',
      'credential',
      'visual',
    ])
    expect(chips(container)).toHaveLength(9)
    expect(grains(container)).toEqual(CANONICAL_PERMISSION_ORDER)
    expect(labels(container)).toEqual([
      'Write',
      'Outbound',
      'Feature Branch',
      'Connect',
      'Allowed',
      'Enabled',
      'Disabled',
      'Use',
      'Disabled',
    ])
  })

  it('shows the operator a name, not the backend key', () => {
    const container = renderNotice(noticeText(EFFECTIVE))

    expect(grainLabels(container)).toEqual([
      'Filesystem',
      'Network',
      'Git',
      'MCP',
      'Host Bash',
      'Container',
      'CI',
      'Credential',
      'Visual',
    ])
    /* the raw key stays the programmatic handle (data-grain), it is only the
       VISIBLE text that is humanised — 'host_bash Allowed' was the defect. */
    expect(grains(container)).toEqual(CANONICAL_PERMISSION_ORDER)
    expect(container.textContent).not.toContain('host_bash')
    expect(container.textContent).not.toContain('_')
  })

  it('title-cases a grain neither the order nor the name map knows', () => {
    expect(grainLabel('zeta')).toBe('Zeta')
    expect(grainLabel('some_new_grain')).toBe('Some New Grain')

    const container = renderNotice(noticeText({ zeta: 'read', git: 'read' }))
    expect(grainLabels(container)).toEqual(['Git', 'Zeta'])
  })

  it('never leaks the JSON blob into the visible text', () => {
    const container = renderNotice(noticeText(EFFECTIVE))
    const text = container.textContent

    expect(text).not.toContain('{')
    expect(text).not.toContain('"')
    /* The prose survives — minus the blob and the label it dangled from. */
    expect(text).toContain('Your permissions have been updated.')
    expect(text).toContain('Adjust your plan accordingly.')
    expect(text).not.toContain('Current permissions')
    /* and no doubled sentence stop is left where the blob used to be. */
    expect(text).not.toContain('..')
  })

  it('keeps the sentence in a single system-text paragraph above the chips', () => {
    const container = renderNotice(noticeText(EFFECTIVE))
    const paragraphs = container.querySelectorAll('.permissions-notice p.system-text')

    expect(paragraphs).toHaveLength(1)
    expect(paragraphs[0].textContent).toBe(
      'Your permissions have been updated. Adjust your plan accordingly.'
    )
  })

  it('sorts a grain the canonical list does not know after the rest, alphabetically', () => {
    const container = renderNotice(noticeText({ zeta: 'read', git: 'read', alpha: 'read' }))
    expect(grains(container)).toEqual(['git', 'alpha', 'zeta'])
  })
})

// ==========================================================================
// 2. Boolean container — the one grain on the boolean axis
// ==========================================================================
describe('permissions_changed notice — boolean container grain', () => {
  it('renders container true as Enabled', () => {
    const container = renderNotice(noticeText({ container: true }))
    expect(chips(container)).toHaveLength(1)
    expect(grains(container)).toEqual(['container'])
    expect(labels(container)).toEqual(['Enabled'])
  })

  it('renders container false as Disabled', () => {
    const container = renderNotice(noticeText({ container: false }))
    expect(labels(container)).toEqual(['Disabled'])
    expect(chips(container)[0].getAttribute('data-value')).toBe('false')
  })
})

// ==========================================================================
// 3. 'banned' is a STATE, not a token
// ==========================================================================
describe('permissions_changed notice — banned reads Disabled', () => {
  it('renders a banned level as Disabled, never as the ceiling token Banned', () => {
    const container = renderNotice(noticeText({ git: 'banned', filesystem: 'banned' }))
    expect(labels(container)).toEqual(['Disabled', 'Disabled'])
    expect(container.textContent).not.toContain('Banned')
    /* One word per state: the level axis and the boolean axis agree. */
    expect(labels(renderNotice(noticeText({ git: 'banned' })))).toEqual(
      labels(container).slice(0, 1)
    )
  })
})

// ==========================================================================
// 4. metadata wins over the text
// ==========================================================================
describe('permissions_changed notice — structured metadata beats prose', () => {
  it('prefers metadata.effective_permissions', () => {
    const container = renderNotice(noticeText({ git: 'write' }), {
      kind: KIND,
      effective_permissions: { git: 'read' },
    })
    expect(chips(container)).toHaveLength(1)
    expect(chips(container)[0].getAttribute('data-value')).toBe('read')
    expect(labels(container)).toEqual(['Read'])
  })

  it('falls back to metadata.permissions', () => {
    const container = renderNotice(noticeText({ git: 'write' }), {
      kind: KIND,
      permissions: { git: 'read', mcp: 'full' },
    })
    expect(grains(container)).toEqual(['git', 'mcp'])
    expect(labels(container)).toEqual(['Read', 'Full'])
  })

  it('ignores an empty or non-object metadata map and parses the text instead', () => {
    const container = renderNotice(noticeText({ git: 'write' }), {
      kind: KIND,
      effective_permissions: {},
      permissions: 'nope',
    })
    expect(labels(container)).toEqual(['Write'])
  })
})

// ==========================================================================
// 5. Fallbacks — today's paragraph, never a throw, never an empty bubble
// ==========================================================================
describe('permissions_changed notice — fallbacks', () => {
  it('falls back to one plain paragraph when the text carries no map', () => {
    const text = 'Your permissions have been updated. Adjust your plan accordingly.'
    const container = renderNotice(text)

    expect(container.querySelector('.permissions-notice')).toBeNull()
    expect(container.querySelectorAll('.permission-chip')).toHaveLength(0)
    const paragraphs = container.querySelectorAll('p')
    expect(paragraphs).toHaveLength(1)
    expect(paragraphs[0].className).toBe('system-text')
    /* Byte-for-byte what the transcript printed before this component existed. */
    expect(paragraphs[0].textContent).toBe(text)
  })

  it('falls back without throwing on a malformed JSON blob', () => {
    const text = 'Your permissions have been updated. Current permissions: {"a": }'
    let container
    expect(() => {
      container = renderNotice(text)
    }).not.toThrow()

    expect(container.querySelector('.permission-chip')).toBeNull()
    expect(container.querySelector('p').textContent).toBe(text)
  })

  it('falls back on an unbalanced blob and on an empty object', () => {
    for (const bad of ['Current permissions: {"a":', 'Current permissions: {}']) {
      const container = renderNotice(bad)
      expect(container.querySelector('.permission-chip')).toBeNull()
      expect(container.querySelector('p').textContent).toBe(bad)
      cleanup()
    }
  })

  it('extractPermissionMap never throws and reports no map for non-strings', () => {
    expect(extractPermissionMap(undefined, undefined)).toBeNull()
    expect(extractPermissionMap(null, {})).toBeNull()
    expect(extractPermissionMap(42, { kind: KIND })).toBeNull()
  })

  it('noticeSentence collapses the hole the blob leaves', () => {
    const text = noticeText({ git: 'banned' })
    const map = extractPermissionMap(text, { kind: KIND })
    expect(noticeSentence(text, map.span)).toBe(
      'Your permissions have been updated. Adjust your plan accordingly.'
    )
  })
})

// ==========================================================================
// 6. Routing — MessageBubble triggers on metadata.kind ONLY
// ==========================================================================
describe('MessageBubble routing', () => {
  it('routes a permissions_changed notice to the chip row', () => {
    const raw = `[System Notice: ${noticeText(EFFECTIVE)}]`
    const container = renderBubble({
      role: 'user',
      content: raw,
      is_system_notification: true,
      metadata: { kind: KIND, system_notice: true, warning_id: 'w-1' },
    })

    expect(container.querySelector('.message-system-notice')).not.toBeNull()
    expect(grains(container)).toEqual(CANONICAL_PERMISSION_ORDER)
    expect(container.textContent).not.toContain('{')
  })

  it('leaves a notice of any other kind on today\'s path, braces and all', () => {
    const raw = '[System Notice: paused by the user {"git":"write"}]'
    const container = renderBubble({
      role: 'system',
      content: raw,
      metadata: { kind: 'pause_nudge', system_notice: true },
    })

    expect(container.querySelector('.permissions-notice')).toBeNull()
    expect(container.querySelectorAll('.permission-chip')).toHaveLength(0)
    expect(container.querySelector('p.system-text').textContent).toBe(
      'paused by the user {"git":"write"}'
    )
  })

  it('leaves an unnotified system message alone (no metadata at all)', () => {
    const container = renderBubble({ role: 'system', content: 'Heads up' })
    expect(container.querySelector('.permissions-notice')).toBeNull()
    expect(container.querySelector('p.system-text').textContent).toBe('Heads up')
  })
})

describe('PermissionsNotice — an entry-map grain is one chip per entry', () => {
  // The chip defect: getPill({ read: 'allow' }) stringified the map, so the chip
  // read '[object Object]'. One chip per stored entry instead, keyed by the
  // resource (`data-grain`) with the entry named alongside (`data-entry`).
  it('renders one chip per stored entry and never "[object Object]"', () => {
    const container = render(
      <PermissionsNotice
        text={'Your permissions have been updated. Current permissions: {}.'}
        metadata={{
          kind: 'permissions_changed',
          effective_permissions: { filesystem: { read: 'allow', write: 'deny' } },
        }}
      />
    ).container
    const chips = Array.from(container.querySelectorAll('.permission-chip'))
    expect(chips.map((c) => c.getAttribute('data-entry'))).toEqual(['read', 'write'])
    chips.forEach((c) => expect(c.getAttribute('data-grain')).toBe('filesystem'))
    expect(chips.map((c) => c.querySelector('.permission-chip-value').textContent)).toEqual([
      'read: allow',
      'write: deny',
    ])
    expect(container.textContent).not.toContain('[object Object]')
  })

  it('a two-axis pair (an object) emits no data-value, never the string "[object Object]"', () => {
    const container = render(
      <PermissionsNotice
        text={'Your permissions have been updated. Current permissions: {}.'}
        metadata={{
          kind: 'permissions_changed',
          effective_permissions: { filesystem: { level: 'write', policy: 'deny' } },
        }}
      />
    ).container
    const chips = Array.from(container.querySelectorAll('.permission-chip'))
    expect(chips).toHaveLength(1)
    const chip = chips[0]
    expect(chip.hasAttribute('data-value')).toBe(false)
    expect(chip.textContent).not.toContain('[object Object]')
    expect(chip.outerHTML).not.toContain('[object Object]')
  })
})

// ==========================================================================
// 7. The SERVED vocabulary owns the order (the nine are the fallback only)
// ==========================================================================
const SERVED_VOCAB = {
  // display_only grains (tty, jtag) are KEPT -- the same rule permissionRows()
  // uses in the store. Served order: tty, filesystem, git.
  tty: { entries: [], policies: [], display_only: true },
  filesystem: {
    entries: [
      { name: 'read', label: 'Read files', ask_meaningful: false, display_only: false },
      { name: 'write', label: 'Write files', ask_meaningful: false, display_only: false },
    ],
    policies: ['deny', 'ask', 'allow'],
    display_only: false,
  },
  git: {
    entries: [{ name: 'read', label: 'Read repo', ask_meaningful: false, display_only: false }],
    policies: ['deny', 'ask', 'allow'],
    display_only: false,
  },
}

describe('permissions_changed notice -- the served vocabulary owns the order', () => {
  it('orders chips by the SERVED grain order, including a grain outside the nine', () => {
    useStore.setState({ permissionVocab: SERVED_VOCAB })
    const container = renderNotice(noticeText({ git: 'read', filesystem: 'write', tty: 'view' }))

    expect(grains(container)).toEqual(['tty', 'filesystem', 'git'])
    expect(grainLabels(container)).toEqual(['Tty', 'Filesystem', 'Git'])
  })

  it('still sorts a key neither list names after the served ones, alphabetically', () => {
    useStore.setState({ permissionVocab: SERVED_VOCAB })
    const container = renderNotice(noticeText({ zeta: 'read', git: 'read', alpha: 'read' }))

    expect(grains(container)).toEqual(['git', 'alpha', 'zeta'])
  })

  it('with the vocabulary unavailable ({}) the canonical nine order is unchanged', () => {
    useStore.setState({ permissionVocab: {} })
    const container = renderNotice(noticeText(EFFECTIVE))

    expect(grains(container)).toEqual(CANONICAL_PERMISSION_ORDER)
    expect(chips(container)).toHaveLength(9)
  })

  it('renders one chip per stored entry under the SERVED entry label', () => {
    useStore.setState({ permissionVocab: SERVED_VOCAB })
    // Stored order is write-then-read: served entry order (read, write) and the
    // served labels both come from the vocabulary.
    const container = renderNotice(noticeText({ filesystem: { write: 'deny', read: 'allow' } }))

    expect(chips(container).map((c) => c.getAttribute('data-entry'))).toEqual(['read', 'write'])
    expect(labels(container)).toEqual(['Read files: allow', 'Write files: deny'])
  })

  it('orderPermissionEntries(map) with no vocab is unchanged', () => {
    expect(orderPermissionEntries({ zeta: 'read', git: 'read', alpha: 'read' })).toEqual([
      ['git', 'read'],
      ['alpha', 'read'],
      ['zeta', 'read'],
    ])
    expect(orderPermissionEntries(EFFECTIVE).map(([grain]) => grain)).toEqual(
      CANONICAL_PERMISSION_ORDER
    )
    // An unavailable vocabulary behaves exactly like no vocabulary at all.
    expect(orderPermissionEntries({ zeta: 'read', git: 'read' }, {}).map(([g]) => g)).toEqual([
      'git',
      'zeta',
    ])
    expect(orderPermissionEntries({ zeta: 'read', git: 'read' }, null).map(([g]) => g)).toEqual([
      'git',
      'zeta',
    ])
    expect(orderPermissionEntries({ zeta: 'read', git: 'read' }, ['git']).map(([g]) => g)).toEqual([
      'git',
      'zeta',
    ])
  })

  it('orderPermissionEntries(map, vocab) uses the served order when it is available', () => {
    const ordered = orderPermissionEntries(
      { git: 'read', filesystem: 'write', tty: 'view', alpha: 'read' },
      SERVED_VOCAB
    )
    expect(ordered).toEqual([
      ['tty', 'view'],
      ['filesystem', 'write'],
      ['git', 'read'],
      ['alpha', 'read'],
    ])
  })
})
