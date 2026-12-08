// @vitest-environment jsdom
/*
 * ConfigPanelProviderPicker.test.jsx — provider ownership (P0), session side.
 *
 * The ConfigPanel's provider dialog is a PICKER for the current session:
 *   - it re-requests the provider list on EVERY open (get_providers), because a
 *     provider may have been added/edited in Global management since boot;
 *   - picking a row reuses the existing session mechanism (draft.provider_id /
 *     draft.model applied with apply_config) — never save_provider /
 *     delete_provider, which belong to Global management;
 *   - "Set as default" goes through POST /api/providers/{id}/activate and is
 *     attempted exactly once per click.
 */

import React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, cleanup, waitFor, within } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import ConfigPanel from '../ConfigPanel'
import useStore from '../../store/useStore'

const PROVIDERS = [
  {
    id: 'p1',
    label: 'OpenAI',
    provider_type: 'openai',
    base_url: 'https://api.openai.com/v1',
    default_model: 'gpt-4o',
    models: ['gpt-4o'],
  },
  {
    id: 'p2',
    label: 'Local vLLM',
    provider_type: 'openai_compatible',
    base_url: 'http://localhost:8000/v1',
    default_model: 'qwen2.5',
    models: ['qwen2.5'],
  },
]

const baseConfig = {
  mode: 'custom',
  temperature: 0.7,
  max_turns: 10,
  provider: 'openai',
  provider_id: 'p1',
  model: 'gpt-4o',
  system_prompt: 'Be nice',
  tools: [],
  workspace_path: '/home/jojo/work',
}

let fetchMock

function renderPanel(overrides = {}) {
  const sendCommand = vi.fn()
  const utils = render(
    <ConfigPanel
      config={baseConfig}
      sendCommand={sendCommand}
      providers={PROVIDERS}
      availableTools={[]}
      wsConnected
      defaultConfigSaveStatus={null}
      {...overrides}
    />
  )
  return { sendCommand, ...utils }
}

function openPicker(sendCommand) {
  fireEvent.click(screen.getByRole('button', { name: 'Model' }))
  fireEvent.click(screen.getByRole('button', { name: /Manage Providers/i }))
  return sendCommand
}

const commandsSent = (sendCommand) => sendCommand.mock.calls.map((c) => c[0])

beforeEach(() => {
  useStore.setState({
    permissionDefaults: { git: 'read', filesystem: 'read', container: false, network: 'banned', mcp: 'banned', host_bash: 'banned' },
  })
  fetchMock = vi.fn(async (input) => {
    const url = typeof input === 'string' ? input : String(input)
    if (url.includes('/activate')) {
      return { ok: true, status: 200, json: async () => ({ activated: true, provider: { id: 'p2' } }), text: async () => '' }
    }
    return { ok: true, status: 200, json: async () => ({ tools: [] }), text: async () => '' }
  })
  vi.stubGlobal('fetch', fetchMock)
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('session provider picker', () => {
  it('requests a fresh provider list every time it opens', () => {
    const { sendCommand } = renderPanel()

    openPicker(sendCommand)
    expect(commandsSent(sendCommand).filter((c) => c === 'get_providers')).toHaveLength(1)

    fireEvent.click(screen.getByRole('button', { name: 'Close' }))
    fireEvent.click(screen.getByRole('button', { name: /Manage Providers/i }))

    // A non-empty `providers` prop is NOT a reason to skip the refresh.
    expect(commandsSent(sendCommand).filter((c) => c === 'get_providers')).toHaveLength(2)
  })

  it('opens in read-only picker mode', () => {
    const { sendCommand } = renderPanel()

    openPicker(sendCommand)

    expect(screen.getByText('Select Provider')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Add Provider/i })).toBeNull()
    expect(screen.queryByTitle('Edit provider')).toBeNull()
    expect(screen.queryByTitle('Delete provider')).toBeNull()
  })

  it('applies the picked provider to THIS session with apply_config', () => {
    const { sendCommand } = renderPanel()

    openPicker(sendCommand)
    sendCommand.mockClear()
    fireEvent.click(screen.getByTestId('provider-row-p2'))

    const applyCalls = sendCommand.mock.calls.filter((c) => c[0] === 'apply_config')
    expect(applyCalls).toHaveLength(1)
    expect(applyCalls[0][1].config).toMatchObject({ provider_id: 'p2', model: 'qwen2.5' })
    // The payload never carries permissions (single owner: the session endpoint).
    expect(applyCalls[0][1].config.session_permissions).toBeUndefined()
    // Picking never mutates provider profiles.
    expect(commandsSent(sendCommand)).not.toContain('save_provider')
    expect(commandsSent(sendCommand)).not.toContain('delete_provider')
  })

  it('activates the store default through the REST activate route', async () => {
    const { sendCommand } = renderPanel()

    openPicker(sendCommand)
    fireEvent.click(screen.getByTestId('set-default-p2'))

    await waitFor(() => {
      const activateCalls = fetchMock.mock.calls.filter(
        ([input, init]) =>
          String(input).includes('/api/providers/p2/activate') &&
          (init?.method || 'GET').toUpperCase() === 'POST'
      )
      expect(activateCalls).toHaveLength(1)
    })
    // Still no profile mutation over the WS.
    expect(commandsSent(sendCommand)).not.toContain('save_provider')
    expect(commandsSent(sendCommand)).not.toContain('delete_provider')
  })
})

describe('session provider picker — store-wide default marker', () => {
  // The default marker comes from the store slice SessionTab fills from the
  // `active_profile_id` sibling of providers_list — never from an /activate
  // round-trip, so the badge is already correct when the modal first opens.
  beforeEach(() => {
    useStore.setState({
      sessionConfigs: { s1: { providers: PROVIDERS, defaultProviderId: 'p2' } },
    })
  })

  afterEach(() => {
    useStore.setState({ sessionConfigs: {} })
  })

  it('marks the store default without calling /activate', () => {
    const { sendCommand } = renderPanel({ sessionId: 's1' })

    openPicker(sendCommand)

    expect(
      within(screen.getByTestId('provider-row-p2')).getByTestId('provider-default-badge')
    ).toHaveTextContent('Default')
    // Two DIFFERENT concepts, deliberately on different rows: p1 is the provider
    // THIS session uses (config.provider_id -> the Active badge), p2 is the
    // store-wide default seeded from the server. The modal hides "Set as default"
    // on the default row (nothing to set) — so the absent action is asserted, and
    // the positive signal is the badge, not a button.
    expect(screen.queryByTestId('set-default-p2')).toBeNull()
    expect(
      within(screen.getByTestId('provider-row-p1')).getByTestId('provider-active-badge')
    ).toHaveTextContent('Active')
    // The session's active provider is NOT the store default: no badge collision.
    expect(
      within(screen.getByTestId('provider-row-p1')).queryByTestId('provider-default-badge')
    ).toBeNull()
    // With p1 active and p2 the default there is nothing left to set, so neither
    // row offers the action (the suppression rule, not a missing feature).
    expect(screen.queryAllByTestId(/^set-default-/)).toHaveLength(0)
    // Opening the picker must never mutate the store-wide default.
    const activateCalls = fetchMock.mock.calls.filter(([input]) => String(input).includes('/activate'))
    expect(activateCalls).toHaveLength(0)
  })
})
