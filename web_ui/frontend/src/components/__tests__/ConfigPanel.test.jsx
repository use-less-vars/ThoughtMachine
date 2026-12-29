// @vitest-environment jsdom
/*
 * ConfigPanel.test.jsx — Phase 0 Frontend Truthfulness Sprint
 *
 * jsdom + @testing-library/react.  Covers:
 *   - loading placeholder (config === null)
 *   - header / save-as-default button
 *   - all 8 tab buttons
 *   - /api/tools fetch on mount (global fetch is mocked)
 *   - Permissions tab: one <select> per SERVED entry -- entry set, order,
 *     labels, policy tokens AND the row set (permissionEntryRows) all come from
 *     the served vocabulary (see
 *     GET /api/permission-vocab) — 15 in served order; every entry reads
 *     'deny' when the stored grant does not name it (legacy SCALAR session
 *     grants included: absent = deny, there is no empty/unset option); zero
 *     controls plus a stated reason while the mirror is unavailable or
 *     pre-hydration
 *   - set_default_config flow + pending/saved button states
 *   - apply_config flow + disabled state when ws is disconnected
 *   - mode badge (a mode is a default, not a lock: no "(locked)" hint anywhere)
 *   - Tools tab: tool count, checkbox checked state, empty list placeholder
 *     and tool checkboxes that stay ENABLED in agent/engineer mode
 *
 * Note: ConfigPanel has no `test` config in vite.config.js, so the jsdom
 * environment is declared per-file via the docblock above; RTL cleanup and
 * jest-dom matchers are imported explicitly (no globals).
 */

import React from 'react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, cleanup, waitFor, act } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import ConfigPanel, { permissionEntryRows } from '../ConfigPanel';
import useStore from '../../store/useStore';

// The store's permissionDefaults slice is hydrated from the backend single
// owner (GET /api/permission-defaults) and starts {} (fail-closed), so these
// tests seed it directly to exercise the "no session permissions" fallbacks.
const TEST_PERMISSION_DEFAULTS = {
  git: 'read',
  filesystem: 'read',
  container: false,
  network: 'banned',
  mcp: 'banned',
  host_bash: 'banned',
  ci: 'banned',
  credential: 'banned',
  visual: 'banned',
};

// VERBATIM copy of security/resource_catalog.py ENTRY_VOCAB (order = display
// order) + ENTRY_POLICIES, wrapped in the shape GET /api/permission-vocab
// really serves (server.py ~5114-5130):
//   { resource: { entries: [{name, label, ask_meaningful, display_only}],
//                 policies: [...], display_only: bool } }
// display_only is RESOURCE-level (not entries) — true for the catalog rows
// ENTRY_VOCAB declares no grain for (tty, jtag).
// ORDER NOTE: this fixture's KEY ORDER mirrors ENTRY_VOCAB, while the real GET /api/permission-vocab
// serves the /api/resource-catalog ROW order (git, filesystem, container, host_bash, tty, jtag, network,
// mcp, ci, credential, visual, ee_solver); the panel is order-agnostic (Object.keys of the payload),
// so the tests below pin "the panel follows the served order", not one particular order.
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
  container: { use: { label: 'spawn and control containers', ask_meaningful: false } },
  network: { use: { label: 'use the network', ask_meaningful: true } },
  host_bash: { use: { label: 'run a shell command on the host', ask_meaningful: false } },
  ee_solver: { use: { label: 'start an EE solver job on the host', ask_meaningful: false } },
  mcp: {
    connect: { label: 'connect to an MCP server', ask_meaningful: true },
    call: { label: 'call an MCP tool', ask_meaningful: true },
  },
  ci: { read: { label: 'read CI runs', ask_meaningful: true } },
  credential: { use: { label: 'inject credential values', ask_meaningful: true } },
  visual: { view: { label: 'view and render artifacts', ask_meaningful: true } },
};

const ENTRY_POLICIES = ['deny', 'ask', 'allow'];

function buildServedVocab() {
  const vocab = {};
  for (const [name, spec] of Object.entries(ENTRY_VOCAB)) {
    const displayOnly = Object.keys(spec).length === 0;
    vocab[name] = {
      entries: Object.entries(spec).map(([entry, row]) => ({
        name: entry,
        label: String(row.label || ''),
        ask_meaningful: Boolean(row.ask_meaningful),
        display_only: false,
      })),
      policies: displayOnly ? [] : ENTRY_POLICIES.slice(),
      display_only: displayOnly,
    };
  }
  // Catalog rows the ENTRY_VOCAB declares no grain for.
  for (const name of ['tty', 'jtag']) {
    vocab[name] = { entries: [], policies: [], display_only: true };
  }
  return vocab;
}

// The SERVED vocabulary mirror (store slice `permissionVocab`, hydrated from
// GET /api/permission-vocab). Seeded so the entry editors render enabled.
const TEST_PERMISSION_VOCAB = buildServedVocab();

const baseConfig = {
  mode: 'custom',
  temperature: 0.7,
  max_turns: 10,
  provider: 'openai',
  provider_id: 'p1',
  model: 'gpt-4o',
  system_prompt: 'Be nice',
  tools: [{ name: 'read_file', enabled: true }],
  session_permissions: { filesystem: 'write' },
  workspace_path: '/home/jojo/work',
};

function renderPanel(props = {}) {
  const sendCommand = vi.fn();
  const onClearDefaultSaveStatus = vi.fn();
  const utils = render(
    <ConfigPanel
      config={baseConfig}
      sendCommand={sendCommand}
      providers={[]}
      availableTools={[]}
      wsConnected
      defaultConfigSaveStatus={null}
      onClearDefaultSaveStatus={onClearDefaultSaveStatus}
      {...props}
    />
  );
  return { sendCommand, onClearDefaultSaveStatus, ...utils };
}

beforeEach(() => {
  useStore.setState({ permissionDefaults: { ...TEST_PERMISSION_DEFAULTS } });
  useStore.setState({ permissionVocab: TEST_PERMISSION_VOCAB });
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => ({
      ok: true,
      json: async () => ({ tools: [] }),
      text: async () => '',
    }))
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  // Never leak a served vocabulary into the next test (beforeEach re-seeds it).
  useStore.setState({ permissionVocab: {} });
});

// ==========================================================================
// Loading placeholder
// ==========================================================================
describe('loading placeholder', () => {
  it('renders "Loading config..." when config is null', () => {
    render(
      <ConfigPanel
        config={null}
        sendCommand={vi.fn()}
        providers={[]}
        availableTools={[]}
        wsConnected
        defaultConfigSaveStatus={null}
      />
    );
    expect(screen.getByText('Loading config...')).toBeInTheDocument();
  });
});

// ==========================================================================
// Header & save-as-default
// ==========================================================================
describe('header', () => {
  it('renders the Config heading and Save as Default button', () => {
    renderPanel();
    expect(screen.getByRole('heading', { name: 'Session Panel' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save as Default' })).toBeInTheDocument();
  }, 20000);

  it('renders all 8 tab buttons', () => {
    renderPanel();
    const labels = ['Live View', 'Permissions', 'Prompt', 'General', 'Model', 'Tools', 'Container', 'Advanced'];
    for (const label of labels) {
      expect(screen.getByRole('button', { name: label })).toBeInTheDocument();
    }
  }, 20000);
});

// ==========================================================================
// Backend tool fetch
// ==========================================================================
describe('backend tool fetch', () => {
  it('fetches the tool list from /api/tools on mount', async () => {
    renderPanel();
    await waitFor(() => {
      expect(globalThis.fetch).toHaveBeenCalled();
    });
    const url = String(globalThis.fetch.mock.calls[0][0]);
    expect(url).toEqual(expect.stringContaining('/api/tools'));
  });
});

// ==========================================================================
// Permissions tab
// ==========================================================================
describe('Permissions tab', () => {
  // The SERVED vocabulary owns the entry set, its ORDER and the policy tokens.
  // One <select> per served entry, per resource the tab edits -- and the ROW SET
  // is served too (permissionEntryRows): every served resource that is not
  // display_only, in SERVED order:
  // git(4) filesystem(2) container(1) network(1) host_bash(1) ee_solver(1)
  // mcp(2) ci(1) credential(1) visual(1) = 15 selects.
  const ENTRY_SELECT_ORDER = [
    'perm-entry-git-read',
    'perm-entry-git-commit_on_feature_branches',
    'perm-entry-git-commit_all_branches',
    'perm-entry-git-push',
    'perm-entry-filesystem-read',
    'perm-entry-filesystem-write',
    'perm-entry-container-use',
    'perm-entry-network-use',
    'perm-entry-host_bash-use',
    'perm-entry-ee_solver-use',
    'perm-entry-mcp-connect',
    'perm-entry-mcp-call',
    'perm-entry-ci-read',
    'perm-entry-credential-use',
    'perm-entry-visual-view',
  ];

  it('renders one select per SERVED entry, in served order (15 total)', () => {
    const { container } = renderPanel({ config: { ...baseConfig, session_permissions: undefined } });
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    const selects = Array.from(container.querySelectorAll('select'));
    expect(selects).toHaveLength(15);
    expect(selects.map((s) => s.getAttribute('data-testid'))).toEqual(ENTRY_SELECT_ORDER);
    // Options are exactly the served policy list: there is NO empty/'unset'
    // option, because an entry the stored grant does not name is DENY at the
    // gate, so the select shows 'deny' for it.
    expect(
      Array.from(screen.getByTestId('perm-entry-git-read').querySelectorAll('option')).map((o) => o.value)
    ).toEqual(['deny', 'ask', 'allow']);
    expect(screen.getByTestId('perm-entry-git-read')).toHaveValue('deny');

    // slice 4: the list-only session resource block is still mounted on the
    // Permissions tab beside the editable entry controls.
    expect(screen.getByText('Session resources (list-only)', { selector: 'strong' })).toBeInTheDocument();
  });

  it('reads "deny" for legacy SCALAR session grants (a scalar names no entry)', () => {
    // baseConfig.session_permissions is { filesystem: 'write' } — the retired
    // single-level shape. It is NOT an entry map, so no entry carries a stored
    // policy: every entry reads 'deny' (absent = deny), never the scalar.
    renderPanel();
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    expect(screen.getByTestId('perm-entry-filesystem-read')).toHaveValue('deny');
    expect(screen.getByTestId('perm-entry-filesystem-write')).toHaveValue('deny');
  });

  it('renders a per-entry select for every served editable resource, and no card for a display-only row', () => {
    const { container } = renderPanel();
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    // The row set is DERIVED from the served vocabulary, so a served resource
    // outside the legacy nine (ee_solver) gets its editor row: it used to be in
    // the PUT payload with no way to edit it.
    expect(screen.getByTestId('perm-entry-ee_solver-use')).toBeInTheDocument();
    // A display_only row (tty, jtag) can never carry a policy, so the edit
    // surface grows no card for it (WorkspaceDetailPage lists them read-only).
    expect(container.querySelector('[data-testid="perm-entry-disabled-tty"]')).toBeNull();
    expect(container.querySelector('[data-testid="perm-entry-disabled-jtag"]')).toBeNull();
    // container is a per-entry select now, never the retired toggle-switch.
    expect(screen.getByTestId('perm-entry-container-use').tagName).toBe('SELECT');
    expect(container.querySelector('.toggle-switch input[type="checkbox"]')).toBeNull();
  });

  it('renders zero selects and states the reason when the served vocab is UNAVAILABLE ({})', () => {
    // The store mirror {} means the backend did not answer — it is UNKNOWN, not
    // "no entries". The control must print that reason and offer nothing.
    useStore.setState({ permissionVocab: {} });
    const { container } = renderPanel();
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    expect(container.querySelectorAll('select')).toHaveLength(0);
    expect(screen.getAllByTestId('perm-entry-disabled-git')[0].textContent).toContain(
      'Permission vocabulary unavailable'
    );
    // ws is connected and the defaults ARE hydrated: nothing gates Apply.
    expect(screen.getByRole('button', { name: 'Apply' })).toBeEnabled();
  });

  it('gates the permission controls while permissionDefaults is still {} (pre-hydration)', () => {
    // Truthfulness: an EMPTY permissionDefaults slice means the backend owner
    // (GET /api/permission-defaults) has not answered yet — it is UNKNOWN,
    // not "all permissions banned". No entry control is rendered at all against
    // an unknown baseline, and a note explains the wait.
    useStore.setState({ permissionDefaults: {} });
    const { container } = renderPanel();
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));

    expect(container.querySelectorAll('select')).toHaveLength(0);
    expect(screen.queryByTestId('perm-entry-git-read')).toBeNull();

    expect(screen.getByText(/Loading permission defaults/)).toBeInTheDocument();

    // ws is connected in this render, so the Apply button is disabled ONLY by
    // the pre-hydration gate on the Permissions tab.
    expect(screen.getByRole('button', { name: 'Apply' })).toBeDisabled();
  });
});

// ==========================================================================
// Token monitor thresholds (backend-derived truth)
// ==========================================================================
describe('token monitor thresholds', () => {
  const criticalInput = () =>
    screen.getByPlaceholderText('default 80000');

  it('renders the configured critical value and reports the warning threshold', () => {
    renderPanel({
      config: {
        ...baseConfig,
        token_monitor_warning_threshold: 96000,
        token_monitor_critical_threshold: 128000,
      },
    });
    fireEvent.click(screen.getByRole('button', { name: 'General' }));
    expect(criticalInput()).toHaveValue(128000);
    expect(screen.getByTestId('warning-threshold-hint').textContent).toContain('96000');
  });

  it('leaves both thresholds empty when the config carries none (backend derives them)', () => {
    renderPanel();
    fireEvent.click(screen.getByRole('button', { name: 'General' }));
    expect(criticalInput().value).toBe('');
    expect(screen.getByTestId('warning-threshold-hint').textContent).toContain('default 65000');
  });

  it('sends only the edited critical threshold and never derives the warning one', () => {
    const { sendCommand } = renderPanel();
    fireEvent.click(screen.getByRole('button', { name: 'General' }));
    fireEvent.change(criticalInput(), { target: { value: '90000' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save as Default' }));
    const call = sendCommand.mock.calls.find(([cmd]) => cmd === 'set_default_config');
    expect(call).toBeTruthy();
    expect(call[1].config.token_monitor_critical_threshold).toBe(90000);
    expect(call[1].config.token_monitor_warning_threshold).toBeNull();
  });
});

// ==========================================================================
// Save as Default flow
// ==========================================================================
describe('Save as Default', () => {
  it('sends set_default_config and shows the pending state', () => {
    const { sendCommand } = renderPanel();
    fireEvent.click(screen.getByRole('button', { name: 'Save as Default' }));
    expect(sendCommand).toHaveBeenCalledWith(
      'set_default_config',
      expect.objectContaining({ config: expect.any(Object) })
    );
    expect(screen.getByRole('button', { name: 'Saving…' })).toBeInTheDocument();
  });

  it('shows the success state when the backend confirms', () => {
    renderPanel({ defaultConfigSaveStatus: 'ok' });
    expect(screen.getByRole('button', { name: '✓ Default saved!' })).toBeInTheDocument();
  });

  it('shows the error state when the backend reports an error', () => {
    renderPanel({ defaultConfigSaveStatus: 'error' });
    expect(screen.getByRole('button', { name: '✗ Save failed' })).toBeInTheDocument();
  });

  // GUARD (characterization): the payload already strips session_permissions and
  // carries every safe-draft key (13 as of the system-prompt addendum).
  it('sends set_default_config with the full defaults payload (session_permissions stripped)', () => {
    const { sendCommand } = renderPanel();
    fireEvent.click(screen.getByRole('button', { name: 'Save as Default' }));
    const [command, payload] = sendCommand.mock.calls[0];
    expect(command).toBe('set_default_config');
    expect(payload.config.session_permissions).toBeUndefined();
    expect(Object.keys(payload.config).sort()).toEqual([
      'max_turns',
      'mode',
      'model',
      'provider',
      'provider_id',
      'system_prompt',
      'system_prompt_addendum',
      'temperature',
      'token_monitor_critical_threshold',
      'token_monitor_warning_threshold',
      'tool_output_token_limit',
      'tools',
      'workspace_path',
    ]);
  });

  it('renders the saved/dropped notice on backend confirmation', () => {
    renderPanel({
      defaultConfigSaveStatus: {
        status: 'ok',
        saved_keys: ['provider_id', 'model'],
        dropped_keys: ['mode', 'provider_type'],
      },
    });
    const notice = screen.getByRole('status');
    expect(notice.textContent).toContain('Saved 2 settings');
    expect(notice.textContent).toContain('Not global defaults: Mode, Provider');
  });

  it('shows the stale-session timeout message when no confirmation arrives', () => {
    vi.useFakeTimers();
    try {
      renderPanel();
      fireEvent.click(screen.getByRole('button', { name: 'Save as Default' }));
      act(() => {
        vi.advanceTimersByTime(5000);
      });
      expect(screen.getByRole('alert').textContent).toBe(
        'Not saved — session may be stale. Try Start New Session.'
      );
    } finally {
      vi.useRealTimers();
    }
  });
});

// ==========================================================================
// Apply button
// ==========================================================================
describe('Apply button', () => {
  it('is disabled with a reconnecting hint when the ws is disconnected', () => {
    renderPanel({ wsConnected: false });
    expect(screen.getByRole('button', { name: 'Apply' })).toBeDisabled();
    expect(screen.getByText(/Reconnecting/)).toBeInTheDocument();
  });

  it('sends apply_config and shows the applying state when connected', () => {
    const { sendCommand } = renderPanel();
    const applyButton = screen.getByRole('button', { name: 'Apply' });
    expect(applyButton).toBeEnabled();
    fireEvent.click(applyButton);
    expect(sendCommand).toHaveBeenCalledWith(
      'apply_config',
      expect.objectContaining({ config: expect.any(Object) })
    );
    expect(screen.getByRole('button', { name: 'Applying…' })).toBeInTheDocument();
  });

  it('shows the queued label and disarms the 6s timeout while the apply is queued', () => {
    vi.useFakeTimers();
    try {
      const utils = renderPanel();
      fireEvent.click(screen.getByRole('button', { name: 'Apply' }));
      expect(utils.sendCommand).toHaveBeenCalledWith('apply_config', expect.anything());
      // Backend ACKs config_queued → queued label, timeout effect disarmed.
      utils.rerender(
        <ConfigPanel
          config={baseConfig}
          sendCommand={utils.sendCommand}
          providers={[]}
          availableTools={[]}
          wsConnected
          defaultConfigSaveStatus={null}
          onClearDefaultSaveStatus={utils.onClearDefaultSaveStatus}
          configQueued
        />
      );
      expect(
        screen.getByRole('button', { name: 'Queued — applying when idle…' })
      ).toBeInTheDocument();
      // 7s pass — NO false 'Apply timed out' error while queued.
      act(() => {
        vi.advanceTimersByTime(7000);
      });
      expect(screen.queryByText(/Apply timed out/)).not.toBeInTheDocument();
      expect(
        screen.getByRole('button', { name: 'Queued — applying when idle…' })
      ).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('surfaces a server-reported apply failure immediately', () => {
    renderPanel({ applyFailed: '⚠ Failed to apply config: boom' });
    expect(screen.getByText(/Failed to apply config: boom/)).toBeInTheDocument();
    // Applying state is cleared → the button is enabled again.
    expect(screen.getByRole('button', { name: 'Apply' })).toBeEnabled();
  });
});

// ==========================================================================
// Mode badge
// ==========================================================================
describe('mode badge', () => {
  it('shows the mode badge without a locked hint in agent mode', () => {
    renderPanel({ mode: 'agent', config: { ...baseConfig, mode: 'agent' } });
    expect(screen.getByText('Agent')).toBeInTheDocument();
    expect(screen.queryByText('(locked)')).not.toBeInTheDocument();
  });

  it('shows the mode badge without a locked hint in engineer mode', () => {
    renderPanel({ mode: 'engineer', config: { ...baseConfig, mode: 'engineer' } });
    expect(screen.getAllByText('Engineer')[0]).toBeInTheDocument();
    expect(screen.queryByText('(locked)')).not.toBeInTheDocument();
  });

  it('shows the mode badge without the locked hint for custom mode', () => {
    renderPanel();
    expect(screen.getByText('Custom')).toBeInTheDocument();
    expect(screen.queryByText('(locked)')).not.toBeInTheDocument();
  });
});

// ==========================================================================
// Tools tab
// ==========================================================================
describe('Tools tab', () => {
  it('renders available tools with the correct checked state', () => {
    renderPanel({ availableTools: ['read_file', 'write_file'] });
    fireEvent.click(screen.getByRole('button', { name: 'Tools' }));
    expect(screen.getByText('Tools (2 total)')).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: 'read_file' })).toBeChecked();
    expect(screen.getByRole('checkbox', { name: 'write_file' })).not.toBeChecked();
  });

  it('shows the loading placeholder when no tools are available', () => {
    renderPanel({ availableTools: [] });
    fireEvent.click(screen.getByRole('button', { name: 'Tools' }));
    expect(screen.getByText('Loading tool list...')).toBeInTheDocument();
  });

  it('keeps every tool checkbox enabled in a non-custom mode (mode is a default)', () => {
    renderPanel({
      mode: 'agent',
      config: { ...baseConfig, mode: 'agent', tools: [{ name: 'read_file', enabled: true }] },
      availableTools: ['read_file', 'write_file'],
    });
    fireEvent.click(screen.getByRole('button', { name: 'Tools' }));

    expect(screen.getByText('Tools (2 total)')).toBeInTheDocument();
    const readBox = screen.getByRole('checkbox', { name: 'read_file' });
    const writeBox = screen.getByRole('checkbox', { name: 'write_file' });
    expect(readBox).toBeEnabled();
    expect(writeBox).toBeEnabled();
    expect(readBox).toBeChecked();
    expect(screen.getByTestId('mode-default-hint-tools')).toBeInTheDocument();
    expect(screen.queryByText(/Tools are locked/)).toBeNull();

    // the draft actually edits: clicking the checkbox toggles it on
    fireEvent.click(writeBox);
    expect(screen.getByRole('checkbox', { name: 'write_file' })).toBeChecked();
  });

  it('shows no mode hint in custom mode', () => {
    renderPanel({ availableTools: ['read_file', 'write_file'] });
    fireEvent.click(screen.getByRole('button', { name: 'Tools' }));
    expect(screen.queryByTestId('mode-default-hint-tools')).toBeNull();
    expect(screen.getByRole('checkbox', { name: 'read_file' })).toBeEnabled();
  });
});

// ==========================================================================
// Config reset (Wave 4a)
// POST /api/config/reset — destructive, global. Confirm-gated, one POST.
// ==========================================================================
describe('Config reset', () => {
  function resetPostCalls() {
    return globalThis.fetch.mock.calls.filter(([, init]) => init && init.method === 'POST');
  }

  it('renders a Reset button in the header', () => {
    renderPanel();
    expect(screen.getByRole('button', { name: 'Reset' })).toBeInTheDocument();
  });

  it('reveals a confirmation without POSTing when Reset is clicked', () => {
    renderPanel();
    fireEvent.click(screen.getByRole('button', { name: 'Reset' }));
    expect(screen.getByRole('alertdialog')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Confirm reset' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeInTheDocument();
    expect(resetPostCalls()).toHaveLength(0);
  });

  it('fires exactly one POST to /api/config/reset when confirmed', async () => {
    renderPanel();
    fireEvent.click(screen.getByRole('button', { name: 'Reset' }));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm reset' }));
    await waitFor(() => {
      expect(resetPostCalls()).toHaveLength(1);
    });
    const url = String(resetPostCalls()[0][0]);
    expect(url).toEqual(expect.stringContaining('/api/config/reset'));
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
  });

  it('fires no POST when Cancel is clicked', () => {
    renderPanel();
    fireEvent.click(screen.getByRole('button', { name: 'Reset' }));
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    expect(resetPostCalls()).toHaveLength(0);
  });

  it('surfaces a role="status" notice on success', async () => {
    renderPanel();
    fireEvent.click(screen.getByRole('button', { name: 'Reset' }));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm reset' }));
    const notice = await screen.findByRole('status');
    expect(notice.textContent).toMatch(/reset/i);
  });

  it('surfaces a role="alert" notice on failure', async () => {
    globalThis.fetch.mockImplementation(async (url, init) => {
      if (init && init.method === 'POST') {
        return {
          ok: false,
          status: 500,
          json: async () => ({ detail: 'Failed to reset config' }),
          text: async () => '',
        };
      }
      return { ok: true, json: async () => ({ tools: [] }), text: async () => '' };
    });
    renderPanel();
    fireEvent.click(screen.getByRole('button', { name: 'Reset' }));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm reset' }));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('Reset failed');
  });
});

// ==========================================================================
// Permissions tab — per-entry edits PUT the resource ENTRY MAP
// The PUT body IS the flat raw grant map keyed by resource, and for an
// entry-map grain its value IS the entry dict ({entry: policy}) — the shape
// web_ui/backend/session_routes.py put_session_permissions accepts
// (_is_entry_map → ENTRY_VOCAB / ENTRY_POLICIES). One PUT, FULL REPLACE.
// ==========================================================================
describe('Permissions tab — per-entry edits PUT the entry map', () => {
  const SESSION_RAW = {
    git: 'write',
    filesystem: 'read',
    container: false,
    network: 'ask',
    mcp: 'connect',
    host_bash: 'banned',
  };

  function stubSessionPerms(raw = SESSION_RAW) {
    const calls = [];
    globalThis.fetch.mockImplementation(async (url, init = {}) => {
      const text = String(url);
      if (text.includes('/api/session/s1/permissions')) {
        const body = init.body ? JSON.parse(init.body) : null;
        calls.push({ url: text, method: init.method || 'GET', body });
        if (init.method === 'PUT') {
          // Echo the stored sidecar back (full replace semantics).
          return {
            ok: true,
            status: 200,
            json: async () => ({ raw: body, effective: { ...body }, resolved_at: '2024-01-01T00:00:00Z' }),
            text: async () => '',
          };
        }
        return {
          ok: true,
          status: 200,
          json: async () => ({ raw: { ...raw }, effective: { ...raw }, resolved_at: '2024-01-01T00:00:00Z' }),
          text: async () => '',
        };
      }
      return { ok: true, status: 200, json: async () => ({ tools: [] }), text: async () => '' };
    });
    return calls;
  }

  // An edit is only ACCEPTED once the GET echo has landed: before that the tab
  // is a display-only fallback and handlePermissionChange drops edits
  // (fail-closed, no sessionPerms source). Retry until the control adopts it.
  async function selectPolicy(testId, policy) {
    await waitFor(() => {
      fireEvent.change(screen.getByTestId(testId), { target: { value: policy } });
      expect(screen.getByTestId(testId)).toHaveValue(policy);
    });
  }

  it('PUTs the resource ENTRY MAP for an edited entry, preserving every other resource', async () => {
    const calls = stubSessionPerms();
    renderPanel({ sessionId: 's1' });
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    await selectPolicy('perm-entry-filesystem-read', 'allow');
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }));
    await waitFor(() => expect(calls.filter((c) => c.method === 'PUT')).toHaveLength(1));
    const put = calls.find((c) => c.method === 'PUT');
    expect(put.url).toEqual(expect.stringContaining('/api/session/s1/permissions'));
    // The edited grain becomes an ENTRY MAP ({entry: policy}).
    expect(put.body.filesystem).toEqual({ read: 'allow' });
    // FULL REPLACE, merged: no other grant is dropped or rewritten.
    expect(put.body.git).toBe('write');
    expect(put.body.container).toBe(false);
    expect(put.body.network).toBe('ask');
    expect(put.body.mcp).toBe('connect');
    expect(put.body.host_bash).toBe('banned');
  });

  it('keeps several entries of one resource in ONE entry map', async () => {
    const calls = stubSessionPerms();
    renderPanel({ sessionId: 's1' });
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    await selectPolicy('perm-entry-git-read', 'allow');
    await selectPolicy('perm-entry-git-push', 'deny');
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }));
    await waitFor(() => expect(calls.filter((c) => c.method === 'PUT')).toHaveLength(1));
    const put = calls.find((c) => c.method === 'PUT');
    expect(put.body.git).toEqual({ read: 'allow', push: 'deny' });
  });

  it('never stores "": an absent entry reads "deny" and is only written once a policy is chosen', async () => {
    const calls = stubSessionPerms({ ...SESSION_RAW, filesystem: { read: 'allow' } });
    renderPanel({ sessionId: 's1' });
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    // The GET echo hydrates the stored entry map into the selects.
    await waitFor(() => {
      expect(screen.getByTestId('perm-entry-filesystem-read')).toHaveValue('allow');
    });
    // 'write' is served but ABSENT from the stored grant: absent = deny, and the
    // served policy list offers no empty option to clear an entry with.
    const write = screen.getByTestId('perm-entry-filesystem-write');
    expect(write).toHaveValue('deny');
    expect(Array.from(write.querySelectorAll('option')).map((o) => o.value)).not.toContain('');
    fireEvent.change(write, { target: { value: 'ask' } });
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }));
    await waitFor(() => expect(calls.filter((c) => c.method === 'PUT')).toHaveLength(1));
    const put = calls.find((c) => c.method === 'PUT');
    // The chosen entry is written; no policy is ever stored as "".
    expect(put.body.filesystem).toEqual({ read: 'allow', write: 'ask' });
    expect(JSON.stringify(put.body)).not.toContain('""');
  });
});

// ==========================================================================
// Permissions tab — host_bash_state from the permissions echo
// The header badge's FIRST PAINT on a fresh tab is ConfigPanel's GET echo (and
// the PUT echo after a grant). Both ride as a TOP-LEVEL `host_bash_state`
// sibling of the effective dict, and the store's single writer patches
// sessionConfigs[id].hostBashState from it. An ABSENT sibling CLEARS it to
// null (the 'unknown' chip): the server seeds the field on every path, so an
// omission is a producer regression, never a revocation to keep a stale state
// across.
// ==========================================================================
describe('Permissions tab — host_bash_state from the permissions echo', () => {
  const ARMED_GET = {
    raw: { host_bash: 'allow' },
    effective: { host_bash: 'banned' },
    host_bash_state: 'armed',
    resolved_at: '2024-01-01T00:00:00Z',
  };

  function withoutState(body) {
    const copy = { ...body };
    delete copy.host_bash_state;
    return copy;
  }

  function stubEcho({ getBody, putBody }) {
    globalThis.fetch.mockImplementation(async (url, init = {}) => {
      const text = String(url);
      if (text.includes('/api/session/s1/permissions')) {
        if (init.method === 'PUT') {
          const body = init.body ? JSON.parse(init.body) : null;
          return {
            ok: true,
            status: 200,
            json: async () => ({ raw: body, effective: { ...body }, ...(putBody ?? {}) }),
            text: async () => '',
          };
        }
        return { ok: true, status: 200, json: async () => getBody, text: async () => '' };
      }
      return { ok: true, status: 200, json: async () => ({ tools: [] }), text: async () => '' };
    });
  }

  // The store's single writer is a PATCH that only SEEDS a missing entry from a
  // payload carrying a `permissions` map (the echo always carries one), so these
  // tests register the session first unless they are pinning the seeding itself.
  function registerSession() {
    useStore.getState().receiveSessionLoaded('s1', {
      session_id: 's1',
      session_name: 'S1',
      config: { mode: 'custom' },
    });
  }

  function hostBashState() {
    return useStore.getState().sessionConfigs.s1?.hostBashState ?? null;
  }

  it("seeds hostBashState 'armed' from the GET echo (the badge's first paint)", async () => {
    registerSession();
    expect(hostBashState()).toBeNull();
    stubEcho({ getBody: ARMED_GET });
    renderPanel({ sessionId: 's1' });
    await waitFor(() => expect(hostBashState()).toBe('armed'));
    // Same echo, same single writer: the enforced profile lands too.
    expect(useStore.getState().sessionConfigs.s1.permissions).toEqual({ host_bash: 'banned' });
  });

  it('does NOT seed hostBashState when the GET echo omits the sibling', async () => {
    registerSession();
    stubEcho({ getBody: withoutState(ARMED_GET) });
    renderPanel({ sessionId: 's1' });
    await waitFor(() =>
      expect(useStore.getState().sessionConfigs.s1.permissions).toEqual({ host_bash: 'banned' })
    );
    expect(hostBashState()).toBeNull();
  });

  it('CLEARS a KNOWN hostBashState when the GET echo omits the sibling (no silent retain)', async () => {
    registerSession();
    useStore.getState().receivePermissionsChanged('s1', { host_bash_state: 'live' });
    expect(hostBashState()).toBe('live');
    stubEcho({ getBody: withoutState(ARMED_GET) });
    renderPanel({ sessionId: 's1' });
    await waitFor(() =>
      expect(useStore.getState().sessionConfigs.s1.permissions).toEqual({ host_bash: 'banned' })
    );
    // An absent sibling CLEARS the badge to 'unknown' (null): the server seeds
    // host_bash_state on every path, so an omission must not leave a stale
    // 'live' on screen.
    expect(hostBashState()).toBeNull();
  });

  it('forwards host_bash_state from the PUT echo', async () => {
    registerSession();
    stubEcho({
      getBody: {
        raw: { host_bash: 'banned' },
        effective: { host_bash: 'banned' },
        resolved_at: '2024-01-01T00:00:00Z',
      },
      putBody: { host_bash_state: 'live' },
    });
    renderPanel({ sessionId: 's1' });
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    // The retired host_bash quick action is gone: the PUT now rides Apply
    // after an entry policy is chosen (the entry map is the wire shape).
    await waitFor(() => {
      fireEvent.change(screen.getByTestId('perm-entry-host_bash-use'), { target: { value: 'allow' } });
      expect(screen.getByTestId('perm-entry-host_bash-use')).toHaveValue('allow');
    });
    expect(hostBashState()).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }));
    await waitFor(() => expect(hostBashState()).toBe('live'));
  });

  it('seeds the store from the GET echo even when the session is NOT in the store', async () => {
    // No registerSession(): the store holds NO entry for s1 (session_loaded
    // never landed, or the session load failed). The echo carries a FULL
    // permissions map, which the server owns -- so the write must seed the
    // entry instead of being dropped.
    useStore.setState({ sessionConfigs: {} });
    expect(useStore.getState().sessionConfigs.s1).toBeUndefined();
    stubEcho({ getBody: ARMED_GET });
    renderPanel({ sessionId: 's1' });
    await waitFor(() => expect(hostBashState()).toBe('armed'));
    const entry = useStore.getState().sessionConfigs.s1;
    expect(entry.permissions).toEqual({ host_bash: 'banned' });
    expect(entry.raw).toEqual({ host_bash: 'allow' });
    expect(entry.permissionsResolvedAt).toBe('2024-01-01T00:00:00Z');
    // The seeded entry keeps the store's normal entry shape.
    expect(entry.config).toBeNull();
    expect(entry.providers).toEqual([]);
    expect(entry.tools).toEqual([]);
    expect(entry.isLoaded).toBe(false);
  });
});

// ==========================================================================
// Live workspace binding (unbound sessions must be rendered as unbound)
// ==========================================================================

describe('live workspace binding', () => {
  const UNBOUND_TEXT = /No workspace — session is unbound/;

  function seedLiveWorkspace(sessionId, workspacePath) {
    useStore.setState({
      sessionConfigs: {
        [sessionId]: {
          config: baseConfig,
          permissions: null,
          providers: [],
          tools: [],
          isLoaded: true,
          workspace_path: workspacePath,
        },
      },
    });
  }

  it('renders the LIVE binding reported by session_loaded, not the snapshot', () => {
    seedLiveWorkspace('ws-live-sess', '/ws/live');
    renderPanel({ sessionId: 'ws-live-sess' });
    expect(screen.getByText('/ws/live')).toBeInTheDocument();
    expect(screen.queryByText('/home/jojo/work')).not.toBeInTheDocument();
  });

  it('renders the unbound warning when the live binding is explicitly null', () => {
    // The static config snapshot still carries a project root; an explicitly
    // unbound session must NOT display it.
    seedLiveWorkspace('ws-unbound-sess', null);
    renderPanel({ sessionId: 'ws-unbound-sess' });
    expect(screen.getByText(UNBOUND_TEXT)).toBeInTheDocument();
    expect(screen.queryByText('/home/jojo/work')).not.toBeInTheDocument();
  });

  it('falls back to the config snapshot while the live binding is unknown', () => {
    // No sessionConfigs entry at all -> workspace_path is undefined (unknown),
    // which is NOT the same as unbound.
    renderPanel({ sessionId: 'ws-unknown-sess' });
    expect(screen.getByText('/home/jojo/work')).toBeInTheDocument();
    expect(screen.queryByText(UNBOUND_TEXT)).not.toBeInTheDocument();
  });

  it('falls back to the config snapshot when session_loaded omits workspace_path', () => {
    // The third state: the key is ABSENT (unknown), which must NOT be coerced
    // to null (explicitly unbound).  The snapshot path stays visible.
    act(() => {
      useStore.getState().receiveSessionLoaded('ws-absent-sess', { config: baseConfig });
    });
    expect('workspace_path' in useStore.getState().sessionConfigs['ws-absent-sess']).toBe(true);
    expect(useStore.getState().sessionConfigs['ws-absent-sess'].workspace_path).toBeUndefined();
    renderPanel({ sessionId: 'ws-absent-sess' });
    expect(screen.getByText('/home/jojo/work')).toBeInTheDocument();
    expect(screen.queryByText(UNBOUND_TEXT)).not.toBeInTheDocument();
  });

  it('receiveSessionLoaded stores the top-level workspace_path', () => {
    useStore.getState().receiveSessionLoaded('ws-store-sess', {
      config: baseConfig,
      workspace_path: '/ws/a',
    });
    expect(useStore.getState().sessionConfigs['ws-store-sess'].workspace_path).toBe('/ws/a');
  });

  it('receiveConfigChanged preserves the live binding when the payload omits it', () => {
    seedLiveWorkspace('ws-keep-sess', '/ws/b');
    useStore.getState().receiveConfigChanged('ws-keep-sess', {
      config: baseConfig,
      permissions: null,
    });
    expect(useStore.getState().sessionConfigs['ws-keep-sess'].workspace_path).toBe('/ws/b');
  });
});

// ==========================================================================
// System Prompt Addendum (the one prompt field editable in EVERY mode)
// ==========================================================================
//
// The ADDENDUM is the ADDITIVE channel: it is appended AFTER the base prompt by
// LLMClient.ensure_system_prompt, stays editable in every mode, and must
// therefore reach Apply in the payload.  (The base System Prompt is now a real
// editable textarea in every mode as well - a session mode is a default, not a
// lock - so these tests guard the addendum's own path to Apply.)
describe('System Prompt Addendum', () => {
  const lockedAgentConfig = {
    ...baseConfig,
    mode: 'agent',
    system_prompt_addendum: 'Always answer in British English.',
  };

  it('is editable in agent mode, alongside the now-editable base prompt', () => {
    renderPanel({ config: lockedAgentConfig });
    fireEvent.click(screen.getByRole('button', { name: 'Prompt' }));

    const addendum = screen.getByTestId('system-prompt-addendum');
    expect(addendum).toBeInTheDocument();
    expect(addendum).not.toBeDisabled();
    expect(addendum.value).toBe('Always answer in British English.');

    // The base prompt is now a real editable textarea in agent mode too.
    const textareas = Array.from(document.querySelectorAll('textarea'));
    expect(textareas.some((t) => t.value === baseConfig.system_prompt)).toBe(true);
  });

  it('sends the edited addendum to apply_config in agent mode', () => {
    const { sendCommand } = renderPanel({ config: lockedAgentConfig });
    fireEvent.click(screen.getByRole('button', { name: 'Prompt' }));

    fireEvent.change(screen.getByTestId('system-prompt-addendum'), {
      target: { value: 'Prefer tables over prose.' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }));

    const [, payload] = sendCommand.mock.calls.find(([cmd]) => cmd === 'apply_config');
    expect(payload.config.system_prompt_addendum).toBe('Prefer tables over prose.');
  });

  it('renders next to the editable base prompt in custom mode', () => {
    renderPanel({ config: { ...baseConfig, system_prompt_addendum: '' } });
    fireEvent.click(screen.getByRole('button', { name: 'Prompt' }));

    const addendum = screen.getByTestId('system-prompt-addendum');
    expect(addendum.value).toBe('');
    const textareas = Array.from(document.querySelectorAll('textarea'));
    expect(textareas.some((t) => t.value === baseConfig.system_prompt)).toBe(true);
  });
});

// ==========================================================================
// System Prompt tab in a non-custom mode
// ==========================================================================
describe('System Prompt tab in a non-custom mode', () => {
  it('renders the base prompt as an editable textarea in agent mode', () => {
    renderPanel({ mode: 'agent', config: { ...baseConfig, mode: 'agent' } });
    fireEvent.click(screen.getByRole('button', { name: 'Prompt' }));

    const base = screen.getByTestId('system-prompt-textarea');
    expect(base.value).toBe(baseConfig.system_prompt);
    expect(base).not.toBeDisabled();
    expect(base).not.toHaveAttribute('readonly');
    expect(screen.getByTestId('mode-default-hint-prompt')).toBeInTheDocument();
    expect(screen.queryByText(/Factory Prompt/)).toBeNull();
    expect(screen.getAllByText('Prompt Library').length).toBeGreaterThan(0);
  });

  it('sends the edited base prompt to apply_config in agent mode', () => {
    const { sendCommand } = renderPanel({ mode: 'agent', config: { ...baseConfig, mode: 'agent' } });
    fireEvent.click(screen.getByRole('button', { name: 'Prompt' }));

    fireEvent.change(screen.getByTestId('system-prompt-textarea'), {
      target: { value: 'You are a careful reviewer.' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }));

    const [, payload] = sendCommand.mock.calls.find(([cmd]) => cmd === 'apply_config');
    expect(payload.config.system_prompt).toBe('You are a careful reviewer.');
  });
});

// ==========================================================================
// Permissions tab — the resolved_at of the session PERMISSIONS payload
// `permissions-resolved-at` shows the server's resolved_at of
// GET/PUT /api/session/{id}/permissions (NOT the resources endpoint's —
// SessionResourceList keeps its own testid for that). Precedence mirrors the
// enforced profile: the store field wins, the tab-local echo is the fallback,
// and with neither known the line is not rendered at all.
// ==========================================================================
describe('Permissions tab — permissions resolved_at', () => {
  const RESOLVED_TESTID = 'permissions-resolved-at';

  function stubPermissionsGet(body) {
    globalThis.fetch.mockImplementation(async (url) => {
      const text = String(url);
      if (text.includes('/permissions')) {
        return { ok: true, status: 200, json: async () => body, text: async () => '' };
      }
      return { ok: true, status: 200, json: async () => ({ tools: [] }), text: async () => '' };
    });
  }

  it('shows the STORE permissionsResolvedAt over a stale tab-local resolved_at', async () => {
    useStore.getState().receiveSessionLoaded('s-resolved-store', {
      session_id: 's-resolved-store',
      session_name: 'S',
      config: { mode: 'custom' },
    });
    // The GET echo lands a STALE resolved_at in the tab-local sidecar ...
    stubPermissionsGet({ raw: {}, effective: {}, resolved_at: 'T-TAB-STALE' });
    renderPanel({ sessionId: 's-resolved-store' });
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    await waitFor(() => expect(screen.getByTestId(RESOLVED_TESTID)).toHaveTextContent('T-TAB-STALE'));
    // ... and the store's field (the live source) then supersedes it.
    act(() => {
      useStore.getState().receivePermissionsChanged('s-resolved-store', { resolved_at: 'T-STORE' });
    });
    const line = screen.getByTestId(RESOLVED_TESTID);
    expect(line).toHaveTextContent('Permissions resolved: T-STORE');
    expect(line).not.toHaveTextContent('T-TAB-STALE');
  });

  it('falls back to the tab-local resolved_at and renders nothing when neither is known', async () => {
    // NOT registered in the store: the echo carries an EMPTY effective map,
    // which still seeds the entry (a full permissions map is authoritative), and
    // its resolved_at is the tab-local one -- so the line reads the same
    // whichever source wins.
    stubPermissionsGet({ raw: {}, effective: {}, resolved_at: 'T-TAB-ONLY' });
    renderPanel({ sessionId: 's-resolved-unregistered' });
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    await waitFor(() => expect(screen.getByTestId(RESOLVED_TESTID)).toHaveTextContent('T-TAB-ONLY'));

    cleanup();

    // A DIFFERENT session, where NEITHER source knows a resolved_at: the server
    // sent none and the store has never seen one for it.
    stubPermissionsGet({ raw: {}, effective: {} });
    renderPanel({ sessionId: 's-resolved-neither' });
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    await waitFor(() => expect(screen.getByTestId('perm-entry-git-read')).toBeInTheDocument());
    expect(screen.queryByTestId(RESOLVED_TESTID)).toBeNull();
  });
});

// ==========================================================================
// Permissions tab -- entry editor rows derive from the served vocabulary
// ==========================================================================
// permissionEntryRows(vocab) is the ROW RULE of the Permissions tab, exported
// so it can be asserted directly as well as through the rendered DOM. The rule:
//   * WITH a served vocabulary -- the SERVED resources in SERVED order, minus
//     every row served display_only (tty, jtag), which can never carry a policy;
//   * WITHOUT one ({} -- the endpoint's failure return) -- the legacy nine, in
//     the legacy order and with the legacy labels (fail-closed: an unanswered
//     vocabulary must not empty the tab);
//   * LABEL -- the SERVED row label when the row carries one (trimmed; an
//     absent, blank or non-string label counts as none), then the curated label
//     when PERMISSION_ENTRY_RESOURCES names the resource, then the
//     de-underscored Title Case of the key.
describe('Permissions tab -- entry editor rows derive from the served vocabulary', () => {
  const LEGACY_ROWS = [
    { resource: 'git', label: 'Git' },
    { resource: 'filesystem', label: 'Filesystem' },
    { resource: 'container', label: 'Container' },
    { resource: 'network', label: 'Network' },
    { resource: 'mcp', label: 'MCP' },
    { resource: 'host_bash', label: 'Host Bash' },
    { resource: 'ci', label: 'CI' },
    { resource: 'credential', label: 'Credential' },
    { resource: 'visual', label: 'Visual' },
  ];

  // The row LABELS the tab actually renders, in DOM order (the list-only
  // session-resource heading is a label too, so it is filtered out).
  const rowLabels = (container) =>
    Array.from(container.querySelectorAll('label > strong'))
      .map((node) => node.textContent)
      .filter((text) => text !== 'Session resources (list-only)');

  it('(a) a served resource outside the legacy nine (ee_solver) gets an editor row, in served order', () => {
    const { container } = renderPanel();
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    // ENTRY_VOCAB order is git, filesystem, container, network, host_bash,
    // ee_solver, mcp, ci, credential, visual -- so BOTH the row set AND the
    // order differ from the legacy nine (host_bash moved up, ee_solver is new).
    expect(rowLabels(container)).toEqual([
      'Git',
      'Filesystem',
      'Container',
      'Network',
      'Host Bash',
      'Ee Solver',
      'MCP',
      'CI',
      'Credential',
      'Visual',
    ]);
    expect(screen.getByTestId('perm-entry-ee_solver-use').tagName).toBe('SELECT');
  });

  it('(b) a display_only served row (tty, jtag) gets NO editor row', () => {
    const { container } = renderPanel();
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    const labels = rowLabels(container);
    expect(labels).not.toContain('Tty');
    expect(labels).not.toContain('Jtag');
    expect(container.querySelector('[data-testid="perm-entry-disabled-tty"]')).toBeNull();
    expect(container.querySelector('[data-testid="perm-entry-disabled-jtag"]')).toBeNull();
  });

  it('(c) an UNAVAILABLE vocabulary ({}) falls back to the legacy nine, legacy order and labels', () => {
    // {} is the endpoint's failure return: UNKNOWN, not "no permissions". The
    // tab must still list the fallback rows (each showing the stated reason).
    useStore.setState({ permissionVocab: {} });
    const { container } = renderPanel();
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    expect(rowLabels(container)).toEqual([
      'Git',
      'Filesystem',
      'Container',
      'Network',
      'MCP',
      'Host Bash',
      'CI',
      'Credential',
      'Visual',
    ]);
  });

  it('(d) permissionEntryRows is pure: served order, display_only skipped, curated else Title Case', () => {
    // No vocabulary -> the legacy nine.
    expect(permissionEntryRows({})).toEqual(LEGACY_ROWS);
    // Served vocabulary -> the served rows, in SERVED order.
    expect(permissionEntryRows(TEST_PERMISSION_VOCAB)).toEqual([
      { resource: 'git', label: 'Git' },
      { resource: 'filesystem', label: 'Filesystem' },
      { resource: 'container', label: 'Container' },
      { resource: 'network', label: 'Network' },
      { resource: 'host_bash', label: 'Host Bash' },
      { resource: 'ee_solver', label: 'Ee Solver' },
      { resource: 'mcp', label: 'MCP' },
      { resource: 'ci', label: 'CI' },
      { resource: 'credential', label: 'Credential' },
      { resource: 'visual', label: 'Visual' },
    ]);
    // Malformed rows are dropped and a display_only row is skipped, while a
    // plain-object editable row survives.
    expect(
      permissionEntryRows({
        git: { entries: [], policies: ['deny'], display_only: false },
        broken: [],
        junk: 'write',
        tty: { entries: [], policies: [], display_only: true },
      })
    ).toEqual([{ resource: 'git', label: 'Git' }]);
    // A fresh array per call: a caller cannot mutate a shared row list.
    const first = permissionEntryRows(TEST_PERMISSION_VOCAB);
    const second = permissionEntryRows(TEST_PERMISSION_VOCAB);
    expect(second).not.toBe(first);
    // A resource the backend adds later gets the de-underscored Title Case.
    expect(
      permissionEntryRows({ some_new_grain: { entries: [], policies: ['deny'], display_only: false } })
    ).toEqual([{ resource: 'some_new_grain', label: 'Some New Grain' }]);
  });

  it('(e) a served row carrying its own label is labelled by THAT, over the curated label', () => {
    expect(
      permissionEntryRows({
        visual: { entries: [], policies: ['deny'], display_only: false, label: 'JTAG' },
      })
    ).toEqual([{ resource: 'visual', label: 'JTAG' }]);
  });

  it('(f) a served row with no label keeps the curated label; a whitespace-only label counts as none', () => {
    expect(
      permissionEntryRows({ visual: { entries: [], policies: ['deny'], display_only: false } })
    ).toEqual([{ resource: 'visual', label: 'Visual' }]);
    expect(
      permissionEntryRows({
        visual: { entries: [], policies: ['deny'], display_only: false, label: '   ' },
      })
    ).toEqual([{ resource: 'visual', label: 'Visual' }]);
  });

  it('(g) a label-less served row outside the curated nine falls back to de-underscored Title Case', () => {
    expect(
      permissionEntryRows({ ee_solver: { entries: [], policies: ['deny'], display_only: false } })
    ).toEqual([{ resource: 'ee_solver', label: 'Ee Solver' }]);
  });
});

