// @vitest-environment jsdom
/*
 * ConfigPanel.test.jsx — Phase 0 Frontend Truthfulness Sprint
 *
 * jsdom + @testing-library/react.  Covers:
 *   - loading placeholder (config === null)
 *   - header / save-as-default button
 *   - all 8 tab buttons
 *   - /api/tools fetch on mount (global fetch is mocked)
 *   - Permissions tab: 8 selects in order (Git, Filesystem, Network, MCP, Host
 *     Bash, CI, Credential, Visual), canonical safe defaults when
 *     session_permissions is missing,
 *     container checkbox, legacy boolean network normalization (true → 'write',
 *     false → 'banned')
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
import ConfigPanel from '../ConfigPanel';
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
  it('shows canonical safe-default values when session_permissions is missing', () => {
    const { container } = renderPanel({ config: { ...baseConfig, session_permissions: undefined } });
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    const selects = container.querySelectorAll('select');
    expect(selects).toHaveLength(8);
    // Order must be: Git, Filesystem, Network, MCP, Host Bash, CI, Credential, Visual
    expect(selects[0].value).toBe(TEST_PERMISSION_DEFAULTS.git);        // 'read'
    expect(selects[1].value).toBe(TEST_PERMISSION_DEFAULTS.filesystem); // 'read'
    expect(selects[2].value).toBe(TEST_PERMISSION_DEFAULTS.network);    // 'banned'
    expect(selects[3].value).toBe(TEST_PERMISSION_DEFAULTS.mcp);        // 'banned'
    expect(selects[4].value).toBe(TEST_PERMISSION_DEFAULTS.host_bash);  // 'banned'
    expect(selects[5].value).toBe(TEST_PERMISSION_DEFAULTS.ci);         // 'banned'
    expect(selects[6].value).toBe(TEST_PERMISSION_DEFAULTS.credential); // 'banned'
    expect(selects[7].value).toBe(TEST_PERMISSION_DEFAULTS.visual);     // 'banned'
    const checkbox = container.querySelector('.toggle-switch input[type="checkbox"]');
    expect(checkbox).not.toBeChecked();

    // slice 4: the list-only session resource block is mounted on the
    // Permissions tab beside the editable grain controls.
    expect(screen.getByText('Session resources (list-only)', { selector: 'strong' })).toBeInTheDocument();
  });

  it('keeps explicit session_permissions values (filesystem write)', () => {
    const { container } = renderPanel();
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    const selects = container.querySelectorAll('select');
    expect(selects[1].value).toBe('write'); // filesystem select (index 0 is now Git)
  });

  it('normalizes legacy boolean network permission true → write', () => {
    const { container } = renderPanel({ config: { ...baseConfig, session_permissions: { network: true } } });
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    const selects = container.querySelectorAll('select');
    expect(selects[2].value).toBe('write');
  });

  it('normalizes legacy boolean network permission false → banned', () => {
    const { container } = renderPanel({ config: { ...baseConfig, session_permissions: { network: false } } });
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    const selects = container.querySelectorAll('select');
    expect(selects[2].value).toBe('banned');
  });

  it('keeps the panel defaults in lockstep with the store permissionDefaults', () => {
    // Equivalence pin: ConfigPanel reads its canonical defaults from the store's
    // permissionDefaults slice (single owner: the backend). The rendered panel
    // must mirror the seeded store values exactly.
    // Select order is Git, Filesystem, Network, MCP, Host Bash, CI, Credential,
    // Visual; container is a checkbox.
    const { container } = renderPanel({ config: { ...baseConfig, session_permissions: undefined } });
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    const selects = container.querySelectorAll('select');
    expect(selects).toHaveLength(8);
    const selectKeys = ['git', 'filesystem', 'network', 'mcp', 'host_bash', 'ci', 'credential', 'visual'];
    selectKeys.forEach((key, i) => {
      expect(selects[i].value).toBe(TEST_PERMISSION_DEFAULTS[key]);
    });
    const checkbox = container.querySelector('.toggle-switch input[type="checkbox"]');
    expect(checkbox.checked).toBe(TEST_PERMISSION_DEFAULTS.container);
  });

  it('gates the permission controls while permissionDefaults is still {} (pre-hydration)', () => {
    // Truthfulness: an EMPTY permissionDefaults slice means the backend owner
    // (GET /api/permission-defaults) has not answered yet — it is UNKNOWN,
    // not "all permissions banned". Rendering interactive grain selects against
    // an unknown baseline would let a user (or a scripted click) write a
    // permission choice computed from a hole, so every edit surface is
    // disabled and a note explains the wait until the defaults arrive.
    useStore.setState({ permissionDefaults: {} });
    const { container } = renderPanel();
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));

    const selects = container.querySelectorAll('select');
    expect(selects).toHaveLength(8);
    selects.forEach((select) => {
      expect(select).toBeDisabled();
    });

    const checkbox = container.querySelector('.toggle-switch input[type="checkbox"]');
    expect(checkbox).toBeDisabled();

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
// Permissions tab — host_bash quick action
// One PUT of the MERGED canonical grant map to /api/session/{id}/permissions.
// ==========================================================================
describe('Permissions tab — grant host_bash quick action', () => {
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

  it('PUTs host_bash allow while preserving every other session grant', async () => {
    const calls = stubSessionPerms();
    renderPanel({ sessionId: 's1' });
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    const grantButton = await screen.findByRole('button', {
      name: 'Grant host_bash: allow to this session',
    });
    // GET has not landed yet → the display fallback still says 'banned' → enabled.
    expect(grantButton).toBeEnabled();
    fireEvent.click(grantButton);
    await waitFor(() => {
      expect(calls.filter((c) => c.method === 'PUT')).toHaveLength(1);
    });
    const put = calls.find((c) => c.method === 'PUT');
    expect(put.url).toEqual(expect.stringContaining('/api/session/s1/permissions'));
    // FULL REPLACE, merged: host_bash flipped, no other grant dropped.
    expect(put.body).toEqual({ ...SESSION_RAW, host_bash: 'allow' });
    // Once adopted, the action is a no-op and disables itself.
    await waitFor(() => {
      expect(
        screen.getByRole('button', { name: 'Grant host_bash: allow to this session' })
      ).toBeDisabled();
    });
  });

  it('is disabled when the session already grants host_bash allow', async () => {
    stubSessionPerms({ host_bash: 'allow' });
    renderPanel({ sessionId: 's1' });
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    const grantButton = screen.getByRole('button', {
      name: 'Grant host_bash: allow to this session',
    });
    await waitFor(() => expect(grantButton).toBeDisabled());
  });

  it('hydrates a denied grain from the GET: checkbox checked, level locked, enforced profile says Denied', async () => {
    stubSessionPerms({ ...SESSION_RAW, ci: 'banned', credential: 'banned', visual: 'banned', git: { level: 'write', policy: 'deny' } });
    renderPanel({ sessionId: 's1' });
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    await waitFor(() => expect(screen.getByTestId('perm-deny-git')).toBeChecked());
    // Deny wins whatever the level says, so the level control is locked.
    expect(screen.getByTestId('perm-deny-git').closest('div').querySelector('select')).toBeDisabled();
    const enforced = await screen.findByText(/Effective profile \(enforced\)/);
    await waitFor(() => expect(enforced.closest('div').textContent).toContain('git: Denied'));
  });

  it('PUTs the two-axis object for a denied grain and the legacy scalar for the rest', async () => {
    const calls = stubSessionPerms({ ...SESSION_RAW, ci: 'banned', credential: 'banned', visual: 'banned' });
    renderPanel({ sessionId: 's1' });
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    // Wait for the session-permissions GET: until it lands the tab is a
    // display-only fallback and edits are ignored (fail-closed). The enforced
    // profile block only renders once that GET has resolved.
    await screen.findByText(/Effective profile \(enforced\)/);
    const denyGit = screen.getByTestId('perm-deny-git');
    fireEvent.click(denyGit);
    expect(denyGit).toBeChecked();
    expect(denyGit.closest('div').querySelector('select')).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Grant host_bash: allow to this session' }));
    await waitFor(() => expect(calls.filter((c) => c.method === 'PUT')).toHaveLength(1));
    const put = calls.find((c) => c.method === 'PUT');
    expect(put.body.git).toEqual({ level: 'write', policy: 'deny' });
    expect(put.body.host_bash).toBe('allow');
    expect(put.body.network).toBe('ask');
  });
});

// ==========================================================================
// Permissions tab — host_bash_state from the permissions echo
// The header badge's FIRST PAINT on a fresh tab is ConfigPanel's GET echo (and
// the PUT echo after a grant). Both ride as a TOP-LEVEL `host_bash_state`
// sibling of the effective dict, and the store's single writer patches
// sessionConfigs[id].hostBashState from it. An ABSENT sibling must keep the
// state already known.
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

  // The store's single writer is a PATCH: it never CREATES an entry, so the
  // session must be registered (session_loaded) before the echo can land.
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

  it('keeps a KNOWN hostBashState when the GET echo omits the sibling', async () => {
    registerSession();
    useStore.getState().receivePermissionsChanged('s1', { host_bash_state: 'live' });
    expect(hostBashState()).toBe('live');
    stubEcho({ getBody: withoutState(ARMED_GET) });
    renderPanel({ sessionId: 's1' });
    await waitFor(() =>
      expect(useStore.getState().sessionConfigs.s1.permissions).toEqual({ host_bash: 'banned' })
    );
    // An absent sibling is not a revocation: the state we already knew survives.
    expect(hostBashState()).toBe('live');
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
    const grantButton = await screen.findByRole('button', {
      name: 'Grant host_bash: allow to this session',
    });
    await waitFor(() => expect(grantButton).toBeEnabled());
    expect(hostBashState()).toBeNull();
    fireEvent.click(grantButton);
    await waitFor(() => expect(hostBashState()).toBe('live'));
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

