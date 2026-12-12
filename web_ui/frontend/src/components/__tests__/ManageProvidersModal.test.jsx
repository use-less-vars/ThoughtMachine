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

describe('protocol column and quarantine warning', () => {
  // `protocol` is the backend's resolved protocol; `provider_type` may still be
  // a legacy alias (`openai`, `local`) that the protocol layer resolves. The
  // Type column must show what actually talks to the endpoint, so the protocol
  // wins and provider_type is only the fallback.
  const MIXED = [
    { id: 'q1', label: 'Has protocol', provider_type: 'openai', protocol: 'openai_compatible', base_url: '' },
    { id: 'q2', label: 'Legacy only', provider_type: 'local', base_url: '' },
  ]

  it('shows the protocol, falling back to provider_type for a legacy profile', () => {
    render(<ManageProvidersModal providers={MIXED} onClose={vi.fn()} readOnly />)

    expect(screen.getByText('openai_compatible')).toBeInTheDocument()
    expect(screen.getByText('local')).toBeInTheDocument()
    // q1's legacy provider_type must NOT be what the column shows.
    expect(screen.queryByText('openai')).toBeNull()
  })

  it('warns about every quarantined profile the backend could not load', () => {
    render(
      <ManageProvidersModal
        providers={MIXED}
        onClose={vi.fn()}
        readOnly
        invalidProfiles={[
          { id: 'bad-1', reason: 'missing provider_type' },
          { id: 'bad-2', reason: 'store position #3: not an object' },
        ]}
      />
    )

    expect(screen.getByTestId('invalid-profiles-warning')).toBeInTheDocument()
    expect(screen.getAllByTestId(/^invalid-profile-/)).toHaveLength(2)
    expect(screen.getByTestId('invalid-profile-bad-1')).toHaveTextContent('missing provider_type')
    expect(screen.getByTestId('invalid-profile-bad-2')).toHaveTextContent('store position #3: not an object')
  })

  it('renders no warning when nothing was quarantined', () => {
    render(<ManageProvidersModal providers={MIXED} onClose={vi.fn()} readOnly invalidProfiles={[]} />)

    expect(screen.queryByTestId('invalid-profiles-warning')).toBeNull()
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

// ==========================================================================
// Where provider management actually lives
//
// The picker can only SELECT. The old hint pointed at "Global management",
// which is not a place the operator can navigate to from here; the link names
// the real destination in the operator's own words.
// ==========================================================================
describe('picker: where provider management lives', () => {
  it('links to the Workspaces page and drops the internal-only wording', () => {
    renderPicker()

    const link = screen.getByTestId('manage-providers-goto-workspaces')
    expect(link).toHaveAttribute('href', '#/workspaces')
    expect(link).toHaveTextContent(/Workspaces page/i)
    expect(screen.queryByText(/Global management/i)).toBeNull()
  })

  it('does not show the pointer in full management mode, where edits happen here', () => {
    renderManager()

    expect(screen.queryByTestId('manage-providers-goto-workspaces')).toBeNull()
  })
})
