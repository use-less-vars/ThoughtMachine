// @vitest-environment jsdom
/*
 * EntryPolicyControl.test.jsx — unit tests for the per-entry policy editor.
 *
 * The fixture below is the SHAPE the backend really serves, not an invented
 * one: `web_ui/backend/server.py` `/api/permission-vocab` (line ~5068) reads
 * `security/resource_catalog.py:153 ENTRY_VOCAB` + `:220 ENTRY_POLICIES` and
 * emits, per resource name:
 *   { entries: [{ name, label, ask_meaningful, display_only: false }],
 *     policies: [...ENTRY_POLICIES], display_only: bool }
 * where `display_only` is RESOURCE-level (`not entries` — true for the
 * catalog rows the ENTRY_VOCAB declares no grain for: tty, jtag, which arrive
 * with entries [] and policies []). With ENTRY_VOCAB unimportable the endpoint
 * returns {} — UNAVAILABLE, which is what `vocab={}` reproduces here.
 */
import React from 'react'
import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, cleanup, fireEvent } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import EntryPolicyControl from '../EntryPolicyControl'

// VERBATIM copy of security/resource_catalog.py ENTRY_VOCAB (order = display
// order, labels and ask_meaningful included).
const ENTRY_VOCAB = {
  git: {
    read: { label: 'read the repository (status, diff, log)', ask_meaningful: true },
    commit_on_feature_branches: { label: 'commit on a feature branch', ask_meaningful: true },
    commit_all_branches: { label: 'commit on any branch, protected ones included', ask_meaningful: true },
    push: { label: 'push to a remote', ask_meaningful: true },
  },
  filesystem: {
    read: { label: 'read files', ask_meaningful: true },
    write: { label: 'write files', ask_meaningful: true },
  },
  container: {
    use: { label: 'spawn and control containers', ask_meaningful: false },
  },
  network: {
    use: { label: 'use the network', ask_meaningful: true },
  },
  host_bash: {
    use: { label: 'run a shell command on the host', ask_meaningful: false },
  },
  ee_solver: {
    use: { label: 'start an EE solver job on the host', ask_meaningful: false },
  },
  mcp: {
    connect: { label: 'connect to an MCP server', ask_meaningful: true },
    call: { label: 'call an MCP tool', ask_meaningful: true },
  },
  ci: { read: { label: 'read CI runs', ask_meaningful: true } },
  credential: { use: { label: 'inject credential values', ask_meaningful: true } },
  visual: { view: { label: 'view and render artifacts', ask_meaningful: true } },
}

const ENTRY_POLICIES = ['deny', 'ask', 'allow']

// Mirror of the `/api/permission-vocab` handler (server.py ~5114-5130).
function buildServedVocab() {
  const vocab = {}
  for (const [name, spec] of Object.entries(ENTRY_VOCAB)) {
    const displayOnly = Object.keys(spec).length === 0
    vocab[name] = {
      entries: Object.entries(spec).map(([entry, row]) => ({
        name: entry,
        label: String(row.label || ''),
        ask_meaningful: Boolean(row.ask_meaningful),
        display_only: false, // constant false, never read by the control
      })),
      policies: displayOnly ? [] : ENTRY_POLICIES.slice(),
      display_only: displayOnly,
    }
  }
  // Catalog rows the ENTRY_VOCAB declares no grain for.
  for (const name of ['tty', 'jtag']) {
    vocab[name] = { entries: [], policies: [], display_only: true }
  }
  return vocab
}

const VOCAB = buildServedVocab()

function renderControl(props) {
  const onChange = vi.fn()
  const utils = render(
    <EntryPolicyControl resource={props.resource} vocab={props.vocab} value={props.value} onChange={onChange} />
  )
  return { ...utils, onChange }
}

afterEach(() => cleanup())

describe('EntryPolicyControl', () => {
  it('(a) renders one select per served git entry in SERVED order, with served labels', () => {
    const { container } = renderControl({ resource: 'git', vocab: VOCAB, value: undefined })
    const selects = Array.from(container.querySelectorAll('select'))
    expect(selects).toHaveLength(4)
    expect(selects.map((s) => s.getAttribute('data-testid'))).toEqual([
      'perm-entry-git-read',
      'perm-entry-git-commit_on_feature_branches',
      'perm-entry-git-commit_all_branches',
      'perm-entry-git-push',
    ])
    const labels = Array.from(container.querySelectorAll('.entry-policy-label')).map((n) => n.textContent)
    expect(labels).toEqual([
      'read the repository (status, diff, log)',
      'commit on a feature branch',
      'commit on any branch, protected ones included',
      'push to a remote',
    ])
    // the served policies only: there is NO empty/'unset' option, because an
    // entry the stored map does not name is DENY at the gate.
    const options = Array.from(selects[0].querySelectorAll('option'))
    expect(options.map((o) => o.value)).toEqual(['deny', 'ask', 'allow'])
    expect(options.map((o) => o.textContent)).not.toContain('unset')
    // an undefined value shows 'deny' everywhere (absent = deny).
    expect(selects.every((s) => s.value === 'deny')).toBe(true)
  })

  it('(b) changing one entry emits a FULL entry map preserving the other entries', () => {
    const { container, onChange } = renderControl({
      resource: 'git',
      vocab: VOCAB,
      value: { read: 'allow', push: 'deny' },
    })
    const push = container.querySelector('[data-testid="perm-entry-git-push"]')
    expect(push.value).toBe('deny')
    fireEvent.change(push, { target: { value: 'ask' } })
    expect(onChange).toHaveBeenCalledTimes(1)
    const next = onChange.mock.calls[0][0]
    expect(typeof next).toBe('object')
    expect(next).toEqual({ read: 'allow', push: 'ask' })
    // never a scalar / label string
    expect(typeof next).not.toBe('string')
  })

  it('(c) choosing a policy for an ABSENT entry emits it; untouched absent entries stay absent', () => {
    const { container, onChange } = renderControl({
      resource: 'git',
      vocab: VOCAB,
      value: { read: 'allow' },
    })
    // an entry the stored map does not name reads 'deny' (absent = deny), and
    // the control offers no empty/'unset' option to clear it with.
    const push = container.querySelector('[data-testid="perm-entry-git-push"]')
    expect(push.value).toBe('deny')
    expect(Array.from(push.querySelectorAll('option')).map((o) => o.value)).toEqual(ENTRY_POLICIES)
    fireEvent.change(push, { target: { value: 'ask' } })
    const next = onChange.mock.calls[0][0]
    expect(typeof next).toBe('object')
    expect(next).toEqual({ read: 'allow', push: 'ask' })
    // the two untouched absent entries are NOT materialised as 'deny'.
    expect('commit_on_feature_branches' in next).toBe(false)
    expect('commit_all_branches' in next).toBe(false)
    expect(Object.values(next)).not.toContain('')
  })

  it('(d) disables the ask option exactly where ask is not meaningful', () => {
    for (const resource of ['container', 'host_bash', 'ee_solver']) {
      cleanup()
      const { container } = renderControl({ resource, vocab: VOCAB, value: undefined })
      const select = container.querySelector(`[data-testid="perm-entry-${resource}-use"]`)
      const ask = Array.from(select.querySelectorAll('option')).find((o) => o.value === 'ask')
      expect(ask).toBeTruthy()
      expect(ask.disabled).toBe(true)
      expect(ask.getAttribute('title')).toBeTruthy()
    }
    cleanup()
    const git = renderControl({ resource: 'git', vocab: VOCAB, value: undefined })
    for (const name of ['read', 'commit_on_feature_branches', 'commit_all_branches', 'push']) {
      const select = git.container.querySelector(`[data-testid="perm-entry-git-${name}"]`)
      const ask = Array.from(select.querySelectorAll('option')).find((o) => o.value === 'ask')
      expect(ask.disabled).toBe(false)
      expect(ask.getAttribute('title')).toBeNull()
    }
  })

  it('(e) an UNAVAILABLE vocab ({}) disables the control, says so, and invents nothing', () => {
    const { container } = renderControl({ resource: 'git', vocab: {}, value: { read: 'allow' } })
    expect(container.querySelectorAll('select')).toHaveLength(0)
    const reason = screen.getByTestId('perm-entry-disabled-git')
    expect(reason.textContent).toBe('Permission vocabulary unavailable — the backend did not answer.')
    expect(container.textContent).not.toMatch(/deny|allow|read the repository/)
    expect(reason.textContent).not.toBe('Display only — this resource has no permission entries.')
  })

  it('(f) a display-only resource (tty) renders disabled with the display-only wording', () => {
    const { container } = renderControl({ resource: 'tty', vocab: VOCAB, value: undefined })
    expect(container.querySelectorAll('select')).toHaveLength(0)
    const reason = screen.getByTestId('perm-entry-disabled-tty')
    expect(reason.textContent).toBe('Display only — this resource has no permission entries.')
    expect(reason.textContent).not.toBe('Permission vocabulary unavailable — the backend did not answer.')
  })

  it('(g) never renders "[object Object]" or "(not offered)"', () => {
    const { container } = renderControl({
      resource: 'filesystem',
      vocab: VOCAB,
      value: { read: { level: 'read', policy: 'deny' }, write: 'allow' },
    })
    const text = container.textContent
    expect(text).not.toContain('[object Object]')
    expect(text).not.toContain('(not offered)')
    // a malformed {level, policy} pair names no entry policy: that entry is
    // absent from the entry map, so it reads 'deny' (absent = deny at the
    // gate) -- and the object is still never rendered as text.
    expect(container.querySelector('[data-testid="perm-entry-filesystem-read"]').value).toBe('deny')
    expect(container.querySelector('[data-testid="perm-entry-filesystem-write"]').value).toBe('allow')
  })
})
