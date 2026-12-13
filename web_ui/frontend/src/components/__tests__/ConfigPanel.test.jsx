// @vitest-environment jsdom
/*
 * ConfigPanel.test.jsx — Phase 0 Frontend Truthfulness Sprint
 *
 * jsdom + @testing-library/react.  Covers:
 *   - loading placeholder (config === null)
 *   - header / save-as-default button
 *   - all 8 tab buttons
 *   - /api/tools fetch on mount (global fetch is mocked)
 *   - Permissions tab: 5 selects in order (Git, Filesystem, Network, MCP, Host
 *     Bash), canonical safe defaults when session_permissions is missing,
 *     container checkbox, legacy boolean network normalization (true → 'write',
 *     false → 'banned')
 *   - Permissions tab: object-valued grants ({ level, policy }) — rendered at
 *     their level (never snapped onto option 1, never '[object Object]'),
 *     compared for dirtiness by value, and PUT back unchanged
 *   - set_default_config flow + pending/saved button states
 *   - apply_config flow + disabled state when ws is disconnected
 *   - mode badge with (locked) hint
 *   - Tools tab: tool count, checkbox checked state, empty list placeholder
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
import { SESSION_PERMISSION_OPTION_ORDER } from '../../data/permissionVocab';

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
  // The three remaining gate grains, mirroring backend SAFE_DEFAULTS
  // (thoughtmachine/security.py) so the panel's new selects have a seeded value.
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
    const checkbox = container.querySelector('input[type="checkbox"]');
    expect(checkbox).not.toBeChecked();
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
    const checkbox = container.querySelector('input[type="checkbox"]');
    expect(checkbox.checked).toBe(TEST_PERMISSION_DEFAULTS.container);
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
  it('shows the mode badge with the locked hint for agent mode', () => {
    renderPanel({ mode: 'agent', config: { ...baseConfig, mode: 'agent' } });
    expect(screen.getByText('Agent')).toBeInTheDocument();
    expect(screen.getByText('(locked)')).toBeInTheDocument();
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
});

// ==========================================================================
// Permissions tab — object-valued grants ({ level, policy })
// A stored permission is a canonical LEVEL *or* an object-valued grant. The tab
// must show what is really stored (never a silent snap onto option 1, which
// would display — and then PUT — a grant the operator never had), format it
// from its parts, compare it by value, and send it back unchanged.
// ==========================================================================
describe('Permissions tab — object-valued grants', () => {
  const OBJECT_RAW = {
    git: { level: 'none', policy: 'deny' },
    filesystem: { level: 'write', policy: 'ask' },
    container: { level: true, policy: 'ask' },
    network: 'banned',
    mcp: 'banned',
    host_bash: 'banned',
    ci: 'banned',
    credential: 'banned',
    visual: 'banned',
  };

  function stubSessionPerms(raw = OBJECT_RAW) {
    const calls = [];
    globalThis.fetch.mockImplementation(async (url, init = {}) => {
      const text = String(url);
      if (text.includes('/api/session/s1/permissions')) {
        const body = init.body ? JSON.parse(init.body) : null;
        calls.push({ url: text, method: init.method || 'GET', body });
        if (init.method === 'PUT') {
          return {
            ok: true,
            status: 200,
            json: async () => ({ raw: body, effective: body, resolved_at: '2024-01-01T00:00:00Z' }),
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

  const selects = () => Array.from(document.querySelectorAll('select'));

  it('shows an object-valued grant at its level, labelled with its qualifier', async () => {
    stubSessionPerms();
    renderPanel({ sessionId: 's1' });
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    await waitFor(() => expect(selects()[0].value).toBe('none'));

    // 'none' is NOT in the canonical git option list, so it is prepended as an
    // explicit choice carrying the stored grant — the control must not fall back
    // to option 1 ('write'), which would misreport the grant in both directions.
    expect(selects()[0].options[0].value).toBe('none');
    expect(selects()[0].options[selects()[0].selectedIndex].textContent).toBe('None (policy: deny)');
    // A level the list DOES carry keeps its place; the qualifier rides on the
    // selected option so 'write' is never shown for write-with-approval.
    expect(selects()[1].value).toBe('write');
    expect(selects()[1].options[selects()[1].selectedIndex].textContent).toBe('Write (policy: ask)');
  });

  it('never renders "[object Object]" and formats the effective profile from its parts', async () => {
    stubSessionPerms();
    const { container } = renderPanel({ sessionId: 's1' });
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    await waitFor(() => expect(selects()[0].value).toBe('none'));
    expect(container.textContent).not.toContain('[object Object]');
    // The enforced strip goes through the same formatter (it used to coerce
    // with String(v), which is exactly how '[object Object]' reached the DOM).
    expect(container.textContent).toContain('git: None (policy: deny)');
    expect(container.textContent).toContain('filesystem: Write (policy: ask)');
  });

  it('does not light the container toggle up for an object-valued grant', async () => {
    stubSessionPerms();
    const { container } = renderPanel({ sessionId: 's1' });
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    const checkbox = container.querySelector('input[type="checkbox"]');
    await waitFor(() => expect(selects()[0].value).toBe('none'));
    // container is the boolean axis: only a literal `true` may read as enabled.
    expect(checkbox).not.toBeChecked();
    expect(container.textContent).toContain('stored: Enabled (policy: ask)');
    // The toggle's own state word (the option lists now carry 'Disabled' too,
    // since that is the shared vocabulary's word for the denial level).
    expect(screen.getByText('Disabled', { selector: 'span' })).toBeInTheDocument();
  });

  it('treats an object-valued grant equal to the stored one as applied (not dirty)', async () => {
    stubSessionPerms();
    renderPanel({ sessionId: 's1' });
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    await waitFor(() => expect(selects()[0].value).toBe('none'));
    expect(screen.queryByText('Unsaved permission changes')).not.toBeInTheDocument();
    // Control: the same indicator DOES fire on a real edit, so the assertion
    // above is about the object-valued grant and not a dead indicator.
    fireEvent.change(selects()[5], { target: { value: 'read' } });
    expect(screen.getByText('Unsaved permission changes')).toBeInTheDocument();
  });

  it('PUTs an untouched object-valued grant back unchanged', async () => {
    const calls = stubSessionPerms();
    renderPanel({ sessionId: 's1' });
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    await waitFor(() => expect(selects()[0].value).toBe('none'));
    fireEvent.change(selects()[5], { target: { value: 'read' } }); // ci
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }));
    await waitFor(() => expect(calls.filter((c) => c.method === 'PUT')).toHaveLength(1));
    const put = calls.find((c) => c.method === 'PUT');
    expect(put.body.ci).toBe('read');
    // The object-valued grants ride through the PUT untouched: the tab edits a
    // grain, it does not rewrite (or stringify) the grants it was handed.
    expect(put.body.git).toEqual({ level: 'none', policy: 'deny' });
    expect(put.body.filesystem).toEqual({ level: 'write', policy: 'ask' });
    expect(put.body.container).toEqual({ level: true, policy: 'ask' });
  });

  it('preserves the qualifier when the level is changed', async () => {
    const calls = stubSessionPerms();
    renderPanel({ sessionId: 's1' });
    fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
    await waitFor(() => expect(selects()[0].value).toBe('none'));
    // Picking a level must not silently drop the rest of an object-valued grant.
    fireEvent.change(selects()[1], { target: { value: 'read' } }); // filesystem
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }));
    await waitFor(() => expect(calls.filter((c) => c.method === 'PUT')).toHaveLength(1));
    const put = calls.find((c) => c.method === 'PUT');
    expect(put.body.filesystem).toEqual({ level: 'read', policy: 'ask' });
    // A string-valued grain keeps today's exact behaviour: the bare level.
    expect(put.body.network).toBe('banned');
  });

  it('renders its option sets from the shared vocabulary module', () => {
    // ConfigPanel used to keep a PRIVATE copy of these <option> sets. Extending
    // the shared table must reach the control, or the panel has drifted back to
    // a copy of its own.
    SESSION_PERMISSION_OPTION_ORDER.ci.push('read_logs');
    try {
      const { container } = renderPanel();
      fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
      const ciSelect = container.querySelectorAll('select')[5];
      expect(Array.from(ciSelect.options).map((o) => o.value)).toContain('read_logs');
    } finally {
      SESSION_PERMISSION_OPTION_ORDER.ci.pop();
    }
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
// Regression guard for the operator-facing defect "the system prompt does not
// work at all": in `agent` / `engineer` mode the base System Prompt is a
// read-only factory preview, so text typed there is discarded by the backend.
// The ADDENDUM is the additive channel that stays editable in every mode, is
// appended AFTER the base prompt by LLMClient.ensure_system_prompt, and must
// therefore reach Apply in the payload.
describe('System Prompt Addendum', () => {
  const lockedAgentConfig = {
    ...baseConfig,
    mode: 'agent',
    system_prompt_addendum: 'Always answer in British English.',
  };

  it('is editable in a mode-locked session (agent), unlike the base prompt', () => {
    renderPanel({ config: lockedAgentConfig });
    fireEvent.click(screen.getByRole('button', { name: 'Prompt' }));

    const addendum = screen.getByTestId('system-prompt-addendum');
    expect(addendum).toBeInTheDocument();
    expect(addendum).not.toBeDisabled();
    expect(addendum.value).toBe('Always answer in British English.');

    // The base prompt is a read-only preview in this mode: no textarea carries it.
    const textareas = Array.from(document.querySelectorAll('textarea'));
    expect(textareas.some((t) => t.value === baseConfig.system_prompt)).toBe(false);
  });

  it('sends the edited addendum to apply_config in a locked mode', () => {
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
// Model field: a typeable combobox, not a closed <select>
//
// A provider's model list is a SUGGESTION (it is a profile field, often empty).
// A provider that serves a model it does not list — or lists none at all — must
// stay usable, so the field is a text input backed by a <datalist>, and what the
// operator types is exactly what reaches apply_config. Nothing here may
// substitute a model on the operator's behalf.
// ==========================================================================
describe('model field (typeable combobox)', () => {
  const MODEL_PROVIDERS = [
    {
      id: 'p1',
      label: 'OpenAI',
      protocol: 'openai',
      provider_type: 'openai',
      base_url: 'https://api.openai.com/v1',
      default_model: 'gpt-4o',
      models: ['gpt-4o', 'gpt-4o-mini'],
    },
  ];

  const MODEL_ONLY_CONFIG = {
    ...baseConfig,
    provider: 'openai',
    provider_id: 'p1',
    model: 'gpt-4o',
  };

  const EMPTY_MODEL_PROVIDERS = [
    {
      id: 'p9',
      label: 'Local vLLM',
      protocol: 'openai_compatible',
      provider_type: 'openai_compatible',
      base_url: 'http://localhost:8000/v1',
      default_model: '',
      models: [],
    },
  ];

  function openModelTab(props = {}) {
    const utils = renderPanel({
      providers: MODEL_PROVIDERS,
      config: MODEL_ONLY_CONFIG,
      ...props,
    });
    fireEvent.click(screen.getByRole('button', { name: 'Model' }));
    return utils;
  }

  function appliedConfig(sendCommand) {
    const call = sendCommand.mock.calls.find(([cmd]) => cmd === 'apply_config');
    expect(call).toBeTruthy();
    return call[1].config;
  }

  it('offers the provider models as suggestions, not as the only choices', () => {
    openModelTab();

    const input = screen.getByLabelText(/Model/);
    expect(input.tagName).toBe('INPUT');
    expect(input).not.toBeDisabled();

    const listId = input.getAttribute('list');
    expect(listId).toBeTruthy();
    const suggestions = [
      ...document.getElementById(listId).querySelectorAll('option'),
    ].map((o) => o.value);
    expect(suggestions).toEqual(['gpt-4o', 'gpt-4o-mini']);

    expect(screen.getByTestId('model-hint')).toHaveTextContent(/type any model name/i);
  });

  it('sends a typed model the provider does not list', () => {
    const { sendCommand } = openModelTab();

    fireEvent.change(screen.getByLabelText(/Model/), {
      target: { value: 'gpt-5-preview-2026' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }));

    const applied = appliedConfig(sendCommand);
    expect(applied.model).toBe('gpt-5-preview-2026');
    expect(applied.provider_id).toBe('p1');
  });

  it('stays typeable when the provider lists no models at all', () => {
    const { sendCommand } = openModelTab({
      providers: EMPTY_MODEL_PROVIDERS,
      config: { ...MODEL_ONLY_CONFIG, provider: 'openai_compatible', provider_id: 'p9', model: '' },
    });

    const input = screen.getByLabelText(/Model/);
    expect(input).not.toBeDisabled();
    expect(input.value).toBe('');
    expect(
      document.getElementById(input.getAttribute('list')).querySelectorAll('option')
    ).toHaveLength(0);
    expect(screen.getByTestId('model-hint')).toHaveTextContent(/lists no models/i);

    fireEvent.change(input, { target: { value: 'qwen3-coder-30b' } });
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }));

    expect(appliedConfig(sendCommand).model).toBe('qwen3-coder-30b');
  });

  it('clears the model instead of falling back to a suggested one', () => {
    const { sendCommand } = openModelTab();

    fireEvent.change(screen.getByLabelText(/Model/), { target: { value: '' } });
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }));

    expect(appliedConfig(sendCommand).model).toBe('');
  });

  it('is reachable by its label and keyboard-focusable', () => {
    openModelTab();

    const input = screen.getByLabelText(/Model/);
    input.focus();
    expect(document.activeElement).toBe(input);
  });

  it('explains that a provider must be chosen before a model can be sent', () => {
    renderPanel({
      providers: MODEL_PROVIDERS,
      config: { ...MODEL_ONLY_CONFIG, provider: undefined, provider_id: undefined, model: '' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Model' }));

    expect(screen.getByLabelText(/Model/)).toBeDisabled();
    expect(screen.getByTestId('model-hint')).toHaveTextContent(/choose a provider/i);
  });

  it('points at the Workspaces page for provider management', () => {
    renderPanel({ providers: MODEL_PROVIDERS });
    fireEvent.click(screen.getByRole('button', { name: 'Model' }));
    fireEvent.click(screen.getByRole('button', { name: /Manage Providers/i }));

    const link = screen.getByRole('link', { name: /Workspaces page/i });
    expect(link).toHaveAttribute('href', '#/workspaces');
    // The old copy named an internal destination the operator cannot navigate to.
    expect(screen.queryByText(/Global management/i)).toBeNull();
  });
});
