// @vitest-environment jsdom
/*
 * ConfigPanel.entryPolicyReadOnly.test.jsx — the read-only entry-map contract
 *
 * The security gate serves a permission grain as an ENTRY MAP (one policy per
 * entry: filesystem { read: 'allow', write: 'deny' }), and GET
 * /api/permission-defaults — the backend single owner of the safe defaults —
 * publishes the same shape.  ConfigPanel's per-grain controls however speak the
 * RETIRED flat vocabulary (one level + a Deny toggle), so rendering that
 * <select> over an entry map paints the browser's FIRST (most permissive)
 * option, which is a grant the operator never chose.
 *
 * The contract pinned here:
 *   - a grain served as an entry map renders the READ-ONLY summary
 *     (perm-entry-map-<grain>) showing the served policies verbatim, and NEVER
 *     a <select> / container toggle / Deny checkbox;
 *   - this holds for a FRESH session too: the sidecar is seeded `{}`, so every
 *     grain is ABSENT from the stored raw map and its value is the server's
 *     entry-map default.  The stored map is therefore completed with the
 *     defaults mirror for DISPLAY only.
 *   - an empty stored sidecar is NOT an edit: the defaults mirror must never
 *     pin the panel dirty ('Unsaved permission changes' stays absent).
 *   - the branch is chosen PER GRAIN by value shape, so a grain still served as
 *     a legacy scalar keeps its (retired) control.
 */

import React from 'react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import ConfigPanel from '../ConfigPanel';
import useStore from '../../store/useStore';

// GET /api/permission-defaults (thoughtmachine.security.SAFE_DEFAULTS): the
// server's safe defaults are ENTRY MAPS, one policy per entry.
const ENTRY_MAP_DEFAULTS = {
  git: { read: 'allow' },
  filesystem: { read: 'allow' },
  container: { use: 'deny' },
  network: { use: 'deny' },
  host_bash: { use: 'deny' },
  ee_solver: { use: 'deny' },
  mcp: { connect: 'deny', call: 'deny' },
  ci: { read: 'deny' },
  credential: { use: 'deny' },
  visual: { view: 'deny' },
};

// The 9 grains the Permissions tab renders a control for (ee_solver has none).
const RENDERED_GRAINS = [
  'git',
  'filesystem',
  'container',
  'network',
  'mcp',
  'host_bash',
  'ci',
  'credential',
  'visual',
];

// entryMapSummary() of each default — exactly what the read-only summary must
// show for a fresh session (the default is the grant).
const EXPECTED_DEFAULT_SUMMARY = {
  git: 'read: allow',
  filesystem: 'read: allow',
  container: 'use: deny',
  network: 'use: deny',
  host_bash: 'use: deny',
  mcp: 'connect: deny, call: deny',
  ci: 'read: deny',
  credential: 'use: deny',
  visual: 'view: deny',
};

const RESOLVED_AT = '2025-06-01T12:00:00Z';

const jsonOk = (body) => ({ ok: true, status: 200, json: async () => body, text: async () => '' });

// Routes the panel needs on mount (tool list + the workspace section it mounts
// beside the tabs) and the session resource list on the Permissions tab.
const DEFAULT_ROUTES = {
  '/api/tools': jsonOk({ tools: [] }),
  '/api/health/containers': jsonOk({ docker: 'reachable' }),
  '/api/workspace/ws-1/workers': jsonOk([]),
  '/api/workspace/ws-1/containers': jsonOk({ containers: [] }),
  '/api/workspace/ws-1/effective_permissions': jsonOk({ effective_permissions: {} }),
  '/api/workspace/list': jsonOk([]),
  '/api/session/s1/resources': jsonOk({ resources: [], resolved_at: RESOLVED_AT }),
};
const DEFAULT_FALLBACK = jsonOk({ tools: [] });

// A FRESH custom session: SessionConfig().model_dump() carries
// session_permissions=None and the sidecar is seeded `{}`, so the config the
// frontend receives carries `{}` — NO legacy level strings anywhere.
const BASE_CONFIG = {
  mode: 'custom',
  temperature: 0.7,
  max_turns: 10,
  provider: 'openai',
  provider_id: 'p1',
  model: 'gpt-4o',
  system_prompt: 'Be nice',
  tools: [{ name: 'read_file', enabled: true }],
  session_permissions: {},
  workspace_path: '/home/jojo/work',
};

// raw = the stored sidecar ({} for a fresh session); effective = the resolved
// (enforced) profile the server serves beside it.
function stubBackend({ raw = {}, effective = ENTRY_MAP_DEFAULTS } = {}) {
  const fetchMock = vi.fn(async (url, options) => {
    const s = String(url);
    if (s.includes('/api/session/s1/permissions')) {
      if (options && options.method === 'PUT') {
        return jsonOk({ raw: JSON.parse(options.body), effective, resolved_at: RESOLVED_AT });
      }
      return jsonOk({ raw, effective, resolved_at: RESOLVED_AT });
    }
    const key = Object.keys(DEFAULT_ROUTES)
      .filter((k) => s.includes(k))
      .sort((a, b) => b.length - a.length)[0];
    return DEFAULT_ROUTES[key] || DEFAULT_FALLBACK;
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function renderPanel(props = {}) {
  const sendCommand = vi.fn();
  const utils = render(
    <ConfigPanel
      config={BASE_CONFIG}
      sendCommand={sendCommand}
      providers={[]}
      availableTools={[]}
      wsConnected
      defaultConfigSaveStatus={null}
      sessionId="s1"
      {...props}
    />
  );
  return { sendCommand, ...utils };
}

function openPermissionsTab() {
  fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
}

// Wait until the Permissions tab's GET /api/session/s1/permissions has landed:
// the enforced-profile block only renders once the store holds the echo.
async function waitForPermissionsLoaded() {
  await screen.findByText(/Effective profile \(enforced\)/);
}

beforeEach(() => {
  useStore.setState({ permissionDefaults: { ...ENTRY_MAP_DEFAULTS } });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

// ==========================================================================
// A grain served as an entry map is READ-ONLY
// ==========================================================================
describe('entry-map grants are read-only', () => {
  it('shows the read-only summary for every grain when the stored sidecar is {}', async () => {
    // A fresh session: raw = {} carries NO grain at all. Every grain's value is
    // the server's entry-map default, and every grain must render the summary.
    stubBackend({ raw: {} });
    renderPanel();
    openPermissionsTab();
    await waitForPermissionsLoaded();

    for (const grain of RENDERED_GRAINS) {
      const summary = screen.getByTestId(`perm-entry-map-${grain}`);
      expect(summary).toHaveTextContent(EXPECTED_DEFAULT_SUMMARY[grain]);
      expect(screen.getByTestId(`perm-entry-map-wrap-${grain}`)).toBeInTheDocument();
      expect(screen.getByTestId(`perm-entry-map-note-${grain}`)).toHaveTextContent(/read-only/);
    }
  });

  it('shows the STORED entry map, not the default, when the sidecar carries one', async () => {
    stubBackend({
      raw: {
        network: { use: 'ask' },
        filesystem: { read: 'allow', write: 'deny' },
      },
    });
    renderPanel();
    openPermissionsTab();
    await waitForPermissionsLoaded();

    await waitFor(() =>
      expect(screen.getByTestId('perm-entry-map-network')).toHaveTextContent('use: ask')
    );
    expect(screen.getByTestId('perm-entry-map-filesystem')).toHaveTextContent(
      'read: allow, write: deny'
    );
    // A grain the sidecar does not carry still shows its entry-map default.
    expect(screen.getByTestId('perm-entry-map-container')).toHaveTextContent('use: deny');
  });

  it('renders no per-grain <select>, container toggle or Deny checkbox for entry maps', async () => {
    stubBackend({ raw: {} });
    const { container } = renderPanel();
    openPermissionsTab();
    await waitForPermissionsLoaded();

    expect(container.querySelectorAll('select')).toHaveLength(0);
    expect(container.querySelector('.toggle-switch')).toBeNull();
    for (const grain of RENDERED_GRAINS) {
      expect(screen.queryByTestId(`perm-deny-${grain}`)).toBeNull();
    }
  });

  it('does not offer the host_bash quick grant button while host_bash is an entry map', async () => {
    stubBackend({ raw: {} });
    renderPanel();
    openPermissionsTab();
    await waitForPermissionsLoaded();

    expect(
      screen.queryByRole('button', { name: 'Grant host_bash: allow to this session' })
    ).toBeNull();
  });

  it('keeps a fresh session CLEAN: the defaults mirror never pins the panel dirty', async () => {
    // raw = {} and the applied baseline is {} too: the display map is completed
    // with the defaults mirror for DISPLAY only, so the diff stays empty.
    stubBackend({ raw: {} });
    renderPanel();
    openPermissionsTab();
    await waitForPermissionsLoaded();

    expect(screen.queryByText('Unsaved permission changes')).not.toBeInTheDocument();
    expect(screen.queryByText('Unsaved changes')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Apply' })).toBeEnabled();
  });

  it('chooses the branch PER GRAIN: a legacy scalar keeps its control beside the summaries', async () => {
    stubBackend({ raw: { network: 'banned' } });
    const { container } = renderPanel();
    openPermissionsTab();
    await waitForPermissionsLoaded();

    // network is served as a legacy scalar -> the retired <select> still renders
    // and shows the stored level (never the browser's first option).
    expect(screen.queryByTestId('perm-entry-map-network')).toBeNull();
    const selects = container.querySelectorAll('select');
    expect(selects).toHaveLength(1);
    expect(selects[0].value).toBe('banned');
    // Every other grain is an entry map -> read-only summary.
    expect(screen.getByTestId('perm-entry-map-git')).toHaveTextContent('read: allow');
  });
});
