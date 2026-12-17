// @vitest-environment jsdom
/*
 * WorkerInstanceConfigModal.test.jsx
 *
 * The modal must never conflate the three things the backend keeps apart
 * (live config / workers.json template / in-memory definition), and its two
 * write paths (persist:false = ephemeral, persist:true = rewrite the template)
 * must stay separately visible and separately confirmed.
 *
 * The fixture below is built from the REAL response shape of
 * GET /api/workspace/{ws}/workers/{name}/config/effective, read in source:
 * web_ui/backend/workspace_routes.py:2100-2263 + agent/core/agent.py:192,207
 * (fields entries are {definition_field, live, persisted, agrees} plus a
 * `tier` added by the route and optional `applicability` on reasoning_effort).
 */

import React from 'react'
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest'
import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import { WorkerInstanceConfigModal } from '../WorkerInstanceConfigModal'

const FAKE_KEY = 'sk-live-ABCDEF1234'

const effectiveFixture = {
  workspace_id: 'ws1',
  name: 'researcher',
  instance_id: 2,
  session_id: 'sess-1',
  live: {
    model: 'deepseek-reasoner',
    api_key: FAKE_KEY,
    system_prompt: 'You are a researcher',
    temperature: 0.3,
    max_turns: 12,
    timeout_seconds: null,
    token_limit: 80000,
    tool_output_token_limit: 4000,
    reasoning_effort: 'medium',
    token_monitor_warning_threshold: 65000,
    token_monitor_critical_threshold: 80000,
  },
  live_available: true,
  live_error: null,
  persisted: {
    name: 'researcher',
    description: 'Researches things',
    system_prompt: 'You are a researcher',
    tools: ['read_file'],
    timeout_seconds: null,
    max_turns: 10,
    temperature: 0.3,
    token_limit: 80000,
    tool_output_token_limit: 4000,
    reasoning_effort: 'medium',
    warning_threshold_tokens: 65000,
    critical_threshold_tokens: 80000,
    api_key: FAKE_KEY,
  },
  persisted_source: 'workers.json',
  definition: {
    in_memory: { name: 'researcher', max_turns: 10 },
    in_memory_agrees: false,
    stale_fields: ['max_turns'],
  },
  fields: {
    system_prompt: {
      definition_field: 'system_prompt',
      live: 'You are a researcher',
      persisted: 'You are a researcher',
      agrees: true,
      tier: 'requires_respawn',
    },
    temperature: {
      definition_field: 'temperature',
      live: 0.3,
      persisted: 0.3,
      agrees: true,
      tier: 'hot_swap',
    },
    max_turns: {
      definition_field: 'max_turns',
      live: 12,
      persisted: 10,
      agrees: false,
      tier: 'hot_swap',
    },
    timeout_seconds: {
      definition_field: 'timeout_seconds',
      live: null,
      persisted: null,
      agrees: null,
      tier: 'hot_swap',
    },
    token_limit: {
      definition_field: 'token_limit',
      live: 80000,
      persisted: 80000,
      agrees: true,
      tier: 'hot_swap',
    },
    tool_output_token_limit: {
      definition_field: 'tool_output_token_limit',
      live: 4000,
      persisted: 4000,
      agrees: true,
      tier: 'hot_swap',
    },
    reasoning_effort: {
      definition_field: 'reasoning_effort',
      live: 'medium',
      persisted: 'medium',
      agrees: true,
      tier: 'hot_swap',
      applicability: { applies: true },
    },
    token_monitor_warning_threshold: {
      definition_field: 'warning_threshold_tokens',
      live: 65000,
      persisted: 65000,
      agrees: true,
      tier: 'hot_swap',
    },
    token_monitor_critical_threshold: {
      definition_field: 'critical_threshold_tokens',
      live: 80000,
      persisted: 80000,
      agrees: true,
      tier: 'hot_swap',
    },
  },
  diverged_fields: ['max_turns'],
  matching_fields: ['temperature', 'token_limit'],
  undeclared_fields: ['timeout_seconds'],
  secret_fields: { api_key: { key_set: true, key_hint: '...1234' } },
}

const tiersFixture = {
  workspace_id: 'ws1',
  tiers: { system_prompt: 'requires_respawn', temperature: 'hot_swap', max_turns: 'hot_swap' },
  tier_values: ['hot_swap', 'requires_respawn'],
}

const appliedPost = {
  status: 200,
  body: {
    ok: true,
    tier: 'hot_swap',
    status: 'applied',
    request_id: 'req-1',
    applied_live: true,
    name: 'researcher',
    instance_id: 2,
    session_id: 'sess-1',
    persisted: false,
    persisted_fields: [],
    unpersisted_fields: ['temperature'],
    durability: 'live_only',
    persist_error: null,
  },
}

function jsonResponse(body, ok = true, status = 200) {
  return Promise.resolve({ ok, status, json: async () => body })
}

function installFetch({ effective = effectiveFixture, tiers = tiersFixture, post = appliedPost } = {}) {
  const calls = []
  const fn = vi.fn((url, options = {}) => {
    const href = String(url)
    calls.push({ url: href, options })
    if (href.includes('/config/effective')) return jsonResponse(effective)
    if (href.includes('/config_tiers')) return jsonResponse(tiers)
    if (href.includes('/config?')) return jsonResponse(post.body, post.status < 400, post.status)
    return Promise.reject(new Error(`unexpected fetch: ${href}`))
  })
  global.fetch = fn
  const posts = () => calls.filter((call) => call.options && call.options.method === 'POST')
  return { fn, calls, posts }
}

function renderModal(props = {}) {
  const onClose = vi.fn()
  const onApplied = vi.fn()
  render(
    <WorkerInstanceConfigModal
      workspaceId="ws1"
      workerName="researcher"
      instanceId={2}
      instanceLabel="researcher#2"
      sessionId="sess-1"
      configTiers={{
        system_prompt: 'requires_respawn',
        temperature: 'hot_swap',
        max_turns: 'hot_swap',
      }}
      onClose={onClose}
      onApplied={onApplied}
      {...props}
    />
  )
  return { onClose, onApplied }
}

beforeEach(() => {
  installFetch()
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  delete global.fetch
})

describe('WorkerInstanceConfigModal', () => {
  it('renders loading, then one row per field reported by /config/effective', async () => {
    renderModal()
    expect(screen.getByTestId('wcm-loading')).toBeInTheDocument()

    const rows = await screen.findAllByTestId(/^wcm-field-/)
    expect(rows).toHaveLength(Object.keys(effectiveFixture.fields).length)
    expect(screen.getByTestId('wcm-field-temperature')).toBeInTheDocument()
    expect(screen.getByText('instance of template researcher')).toBeInTheDocument()
  })

  it('separates live / template / definition and flags the divergence', async () => {
    renderModal()
    await screen.findByTestId('wcm-field-temperature')

    expect(screen.getByTestId('wcm-state-live')).toHaveTextContent('running')
    expect(screen.getByTestId('wcm-state-template')).toHaveTextContent('workers.json')
    expect(screen.getByTestId('wcm-state-definition')).toHaveTextContent('stale: max_turns')

    const chips = screen.getByTestId('wcm-diverged-chips')
    expect(chips).toHaveTextContent('differs from template:')
    expect(chips).toHaveTextContent('max_turns')
  })

  it("renders the em dash for an absent live value and 'no live agent' when nothing runs", async () => {
    installFetch({
      effective: {
        ...effectiveFixture,
        live: null,
        live_available: false,
        live_error: 'thread has no agent yet',
      },
    })
    renderModal()
    await screen.findByTestId('wcm-field-timeout_seconds')

    const liveCell = screen.getByTestId('wcm-live-timeout_seconds')
    expect(liveCell).toHaveTextContent('—')
    expect(screen.getByTestId('wcm-state-live')).toHaveTextContent('no live agent')
    // The reason the live config is unavailable must be surfaced, not swallowed.
    expect(screen.getByTestId('wcm-live-error')).toHaveTextContent('thread has no agent yet')
    expect(document.body.textContent).not.toContain('undefined')
  })

  it('fetches /config_tiers itself when the panel hands no tier map', async () => {
    const { calls } = installFetch()
    renderModal({ configTiers: {} })
    await screen.findByTestId('wcm-field-system_prompt')

    expect(calls.some((call) => call.url.includes('/api/workspace/ws1/config_tiers'))).toBe(true)
    await waitFor(() =>
      expect(screen.getByTestId('wcm-tier-system_prompt')).toHaveTextContent('needs respawn')
    )
    expect(screen.getByTestId('wcm-tier-temperature')).toHaveTextContent('applies next turn')
  })

  it('disables both actions until something is edited', async () => {
    renderModal()
    await screen.findByTestId('wcm-field-temperature')

    expect(screen.getByTestId('wcm-apply')).toBeDisabled()
    expect(screen.getByTestId('wcm-save-template')).toBeDisabled()
    expect(screen.getByText('no changes yet')).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('temperature value'), { target: { value: '0.7' } })
    expect(screen.getByTestId('wcm-apply')).not.toBeDisabled()
  })

  it('POSTs persist:false with ONLY the edited definition-carryable fields', async () => {
    const { posts } = installFetch()
    const { onApplied } = renderModal()
    await screen.findByTestId('wcm-field-temperature')

    fireEvent.change(screen.getByLabelText('temperature value'), { target: { value: '0.7' } })
    fireEvent.click(screen.getByTestId('wcm-apply'))

    await waitFor(() => expect(posts()).toHaveLength(1))
    const { url, options } = posts()[0]
    expect(url).toBe('/api/workspace/ws1/workers/researcher/config?instance_id=2&session_id=sess-1&persist=false')
    const body = JSON.parse(options.body)
    expect(body.persist).toBe(false)
    expect(body.config).toEqual({ temperature: 0.7 })
    expect(Object.keys(body.config)).toEqual(['temperature'])
    expect(body.config).not.toHaveProperty('api_key')

    await waitFor(() => expect(onApplied).toHaveBeenCalledTimes(1))
    expect(screen.getByTestId('wcm-verdict')).toHaveTextContent('Applied to the running worker')
  })

  it('"Save to template" posts NOTHING until the inline confirm is clicked (then persist:true)', async () => {
    const { posts } = installFetch()
    renderModal()
    await screen.findByTestId('wcm-field-temperature')

    fireEvent.change(screen.getByLabelText('max_turns value'), { target: { value: '10' } })
    fireEvent.click(screen.getByTestId('wcm-save-template'))

    expect(posts()).toHaveLength(0)
    const confirm = screen.getByTestId('wcm-template-confirm')
    expect(confirm).toHaveTextContent('workers.json')
    expect(confirm).toHaveTextContent('ALL instances spawned from template researcher')

    fireEvent.click(screen.getByTestId('wcm-template-confirm-yes'))
    await waitFor(() => expect(posts()).toHaveLength(1))
    const { url, options } = posts()[0]
    expect(url).toBe('/api/workspace/ws1/workers/researcher/config?instance_id=2&session_id=sess-1&persist=true')
    const body = JSON.parse(options.body)
    expect(body.persist).toBe(true)
    expect(body.config).toEqual({ max_turns: 10 })
  })

  it('renders the 409 requires_respawn verdict and does NOT call onApplied', async () => {
    installFetch({
      post: {
        status: 409,
        body: {
          ok: false,
          tier: 'requires_respawn',
          status: 'requires_respawn',
          applied_live: false,
          name: 'researcher',
          instance_id: 2,
          session_id: 'sess-1',
        },
      },
    })
    const { onApplied } = renderModal()
    await screen.findByTestId('wcm-field-temperature')

    fireEvent.change(screen.getByLabelText('temperature value'), { target: { value: '0.7' } })
    fireEvent.click(screen.getByTestId('wcm-apply'))

    const verdict = await screen.findByTestId('wcm-verdict')
    expect(verdict).toHaveTextContent('Not applied — needs a respawn')
    expect(verdict).toHaveTextContent('tier: requires_respawn')
    expect(verdict).toHaveTextContent('applied_live: false')
    expect(verdict).toHaveTextContent('HTTP 409')
    expect(onApplied).not.toHaveBeenCalled()
  })

  it('shows unpersisted_fields and durability verbatim when a persist only partly landed', async () => {
    installFetch({
      post: {
        status: 200,
        body: {
          ok: true,
          tier: 'hot_swap',
          status: 'applied',
          request_id: 'req-2',
          applied_live: true,
          name: 'researcher',
          instance_id: 2,
          session_id: 'sess-1',
          persisted: true,
          persisted_fields: ['max_turns'],
          unpersisted_fields: ['model', 'provider_type'],
          durability: 'partial',
          persist_error: null,
        },
      },
    })
    renderModal()
    await screen.findByTestId('wcm-field-temperature')

    fireEvent.change(screen.getByLabelText('max_turns value'), { target: { value: '10' } })
    fireEvent.click(screen.getByTestId('wcm-save-template'))
    fireEvent.click(screen.getByTestId('wcm-template-confirm-yes'))

    const unpersisted = await screen.findByTestId('wcm-unpersisted')
    expect(unpersisted).toHaveTextContent('not written: model, provider_type')
    expect(screen.getByTestId('wcm-durability-warning')).toBeInTheDocument()
    expect(screen.getByTestId('wcm-verdict')).toHaveTextContent('durability: partial')
  })

  it('shows persist_error verbatim when the template write failed', async () => {
    installFetch({
      post: {
        status: 200,
        body: {
          ok: true,
          tier: 'hot_swap',
          applied_live: true,
          persisted: false,
          persisted_fields: [],
          unpersisted_fields: ['max_turns'],
          durability: 'live_only',
          persist_error: "worker 'ghost' is not in workers.json",
        },
      },
    })
    renderModal()
    await screen.findByTestId('wcm-field-temperature')

    fireEvent.change(screen.getByLabelText('max_turns value'), { target: { value: '10' } })
    fireEvent.click(screen.getByTestId('wcm-apply'))

    expect(await screen.findByTestId('wcm-persist-error')).toHaveTextContent(
      "worker 'ghost' is not in workers.json"
    )
  })

  it('never renders or posts secret material', async () => {
    const { posts } = installFetch()
    renderModal()
    await screen.findByTestId('wcm-field-temperature')

    expect(screen.getByTestId('wcm-secret-api_key')).toHaveTextContent('set (...1234)')
    expect(document.body.textContent).not.toContain(FAKE_KEY)

    fireEvent.change(screen.getByLabelText('temperature value'), { target: { value: '0.7' } })
    fireEvent.click(screen.getByTestId('wcm-apply'))
    await waitFor(() => expect(posts()).toHaveLength(1))

    expect(posts()[0].options.body).not.toContain('api_key')
    expect(posts()[0].options.body).not.toContain(FAKE_KEY)
  })

  it('shows a compact error row with Retry instead of a blank modal', async () => {
    global.fetch = vi.fn(() => jsonResponse({ detail: 'boom' }, false, 500))
    renderModal()

    const errorRow = await screen.findByTestId('wcm-load-error')
    expect(errorRow).toHaveTextContent('HTTP 500')
    expect(screen.getByTestId('wcm-retry')).toBeInTheDocument()
    expect(screen.queryByTestId('wcm-apply')).toBeNull()
  })

  it('shows the backend not-found message instead of a bare HTTP status', async () => {
    global.fetch = vi.fn(() =>
      jsonResponse(
        {
          detail: {
            status: 'not_found',
            name: 'researcher',
            instance_id: 2,
            session_id: 'sess-ghost',
            looked_in: ['/w/workers/sess-ghost/researcher#2'],
            message:
              "No worker directory for worker 'researcher' instance 2 of session 'sess-ghost' in workspace 'ws1'",
          },
        },
        false,
        404,
      ),
    )
    renderModal()

    const errorRow = await screen.findByTestId('wcm-load-error')
    expect(errorRow).toHaveTextContent("No worker directory for worker 'researcher'")
    expect(errorRow).not.toHaveTextContent('HTTP 404')
  })

  it('closes on overlay click and on Escape', async () => {
    const { onClose } = renderModal()
    await screen.findByTestId('wcm-field-temperature')

    fireEvent.click(screen.getByTestId('wcm-overlay'))
    expect(onClose).toHaveBeenCalledTimes(1)

    fireEvent.keyDown(window, { key: 'Escape' })
    expect(onClose).toHaveBeenCalledTimes(2)
  })
})
