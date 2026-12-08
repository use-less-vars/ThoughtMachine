// @vitest-environment jsdom
/*
 * ManageProvidersModal.test.jsx — provider ownership (P0).
 *
 * The modal serves two callers with ONE component:
 *   - Global management (full mode): Add / Edit / Delete over save_provider /
 *     delete_provider.
 *   - A session's ConfigPanel (readOnly): no profile mutation at all; rows pick
 *     THIS session's provider and non-active rows can be made the store default.
 *
 * These tests pin the mode split so a session can never reach the profile
 * mutation paths, and so a failed "Set as default" is surfaced rather than
 * swallowed.
 */

import React from 'react'
import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import ManageProvidersModal from '../ManageProvidersModal'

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

function renderPicker(overrides = {}) {
  const sendCommand = vi.fn()
  const onSelectProvider = vi.fn()
  const onSetDefault = vi.fn().mockResolvedValue(true)
  const onClose = vi.fn()
  const onProviderSaved = vi.fn()
  const utils = render(
    <ManageProvidersModal
      providers={PROVIDERS}
      sendCommand={sendCommand}
      onClose={onClose}
      onProviderSaved={onProviderSaved}
      readOnly
      activeProviderId="p1"
      onSelectProvider={onSelectProvider}
      onSetDefault={onSetDefault}
      {...overrides}
    />
  )
  return { sendCommand, onSelectProvider, onSetDefault, onClose, onProviderSaved, ...utils }
}

function renderManager(overrides = {}) {
  const sendCommand = vi.fn()
  const onSetDefault = vi.fn().mockResolvedValue(true)
  const onProviderSaved = vi.fn()
  const utils = render(
    <ManageProvidersModal
      providers={PROVIDERS}
      sendCommand={sendCommand}
      onClose={vi.fn()}
      onProviderSaved={onProviderSaved}
      onSetDefault={onSetDefault}
      {...overrides}
    />
  )
  return { sendCommand, onSetDefault, onProviderSaved, ...utils }
}

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

describe('read-only session picker', () => {
  it('offers no Add / Edit / Delete affordance', () => {
    renderPicker()

    expect(screen.getByText('Select Provider')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Add Provider/i })).toBeNull()
    expect(screen.queryByTitle('Edit provider')).toBeNull()
    expect(screen.queryByTitle('Delete provider')).toBeNull()
    expect(screen.getByText('Close')).toBeInTheDocument()
  })

  it('never dispatches save_provider / delete_provider', () => {
    const { sendCommand } = renderPicker()

    fireEvent.click(screen.getByTestId('provider-row-p2'))
    fireEvent.click(screen.getByTestId('set-default-p2'))

    expect(sendCommand).not.toHaveBeenCalled()
  })

  it('selects the clicked row for this session', () => {
    const { onSelectProvider } = renderPicker()

    fireEvent.click(screen.getByTestId('provider-row-p2'))

    expect(onSelectProvider).toHaveBeenCalledTimes(1)
    expect(onSelectProvider.mock.calls[0][0]).toMatchObject({ id: 'p2', label: 'Local vLLM' })
  })

  it('marks the active provider and offers the default action on the other rows only', () => {
    renderPicker()

    const activeBadge = screen.getAllByTestId('provider-active-badge')
    expect(activeBadge).toHaveLength(1)
    expect(activeBadge[0]).toHaveTextContent('Active')

    expect(screen.queryByTestId('set-default-p1')).toBeNull()
    expect(screen.getByTestId('set-default-p2')).toBeInTheDocument()
  })

  it('makes a non-active provider the store default exactly once', async () => {
    const { onSetDefault } = renderPicker()

    fireEvent.click(screen.getByTestId('set-default-p2'))

    await waitFor(() => expect(onSetDefault).toHaveBeenCalledTimes(1))
    expect(onSetDefault).toHaveBeenCalledWith('p2')
  })

  it('surfaces a refused set-default instead of swallowing it', async () => {
    const onSetDefault = vi.fn().mockResolvedValue(false)
    renderPicker({ onSetDefault })

    fireEvent.click(screen.getByTestId('set-default-p2'))

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(/Could not set Local vLLM as the default provider/i)
  })
})

describe('global management mode', () => {
  it('keeps Add / Edit / Delete and still offers Set as default', () => {
    renderManager()

    expect(screen.getByText('Manage Providers')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Add Provider/i })).toBeInTheDocument()
    expect(screen.getAllByTitle('Edit provider')).toHaveLength(2)
    expect(screen.getAllByTitle('Delete provider')).toHaveLength(2)
    expect(screen.getByTestId('set-default-p1')).toBeInTheDocument()
    expect(screen.getByTestId('set-default-p2')).toBeInTheDocument()
    expect(screen.queryByTestId('provider-active-badge')).toBeNull()
  })

  it('still deletes through delete_provider', () => {
    const { sendCommand } = renderManager()

    fireEvent.click(screen.getAllByTitle('Delete provider')[0])
    const panel = screen.getByText('Delete Provider').parentElement
    fireEvent.click(panel.querySelector('button:last-of-type'))

    expect(sendCommand).toHaveBeenCalledWith('delete_provider', { provider_id: 'p1' })
  })

  it('hides the default action on the row that is already the default', () => {
    renderManager({ defaultProviderId: 'p2' })

    expect(screen.getByTestId('provider-default-badge')).toHaveTextContent('Default')
    expect(screen.queryByTestId('set-default-p2')).toBeNull()
    expect(screen.getByTestId('set-default-p1')).toBeInTheDocument()
  })
})
