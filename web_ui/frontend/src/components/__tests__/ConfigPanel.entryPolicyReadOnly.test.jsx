// @vitest-environment jsdom
/*
 * ConfigPanel.entryPolicyReadOnly.test.jsx -- the per-ENTRY policy editor
 * contract (S7)
 *
 * The security gate serves a permission grain as an ENTRY MAP (one policy per
 * entry: filesystem { read: 'allow', write: 'deny' }) and the backend publishes
 * the same shape as its safe defaults (GET /api/permission-defaults) plus the
 * served entry vocabulary (GET /api/permission-vocab, owned by
 * security/resource_catalog.py ENTRY_VOCAB / ENTRY_POLICIES).
 *
 * The RETIRED surface pinned here as GONE was a per-grain control built on the
 * old flat scalar vocabulary (one level <select> plus a Deny toggle) and then a
 * READ-ONLY summary of the entry map (perm-entry-map-<grain>). Neither exists
 * any more: the Permissions tab now renders ONE EntryPolicyControl per served
 * resource -- one policy <select> per SERVED entry -- and that editor is the
 * operator's surface for the grant.
 *
 * The contract pinned here:
 *   - every SERVED entry of every served resource gets its own policy <select>
 *     (testid perm-entry-<resource>-<entry>), ENABLED, whose options are the
 *     policies the SERVED vocabulary names (no empty option: an absent entry is
 *     deny at the gate, so it reads 'deny' and never the browser's first option);
 *   - a fresh session's stored sidecar is {}, so every select shows the server
 *     defaults mirror COMPLETED over the served entry list: an entry the mirror
 *     does NOT name reads 'deny' (absent = deny);
 *   - a stored entry map is shown AS STORED, per entry, while a grain the
 *     sidecar does not carry keeps reading its default;
 *   - an empty stored sidecar is NOT an edit: the defaults mirror must never
 *     pin the panel dirty ('Unsaved permission changes' stays absent and the
 *     PUT is never issued);
 *   - editing ONE entry emits a map that names only the entries that have a
 *     policy: the unnamed entries stay ABSENT (absent already reads as deny), so
 *     the PUT carries the sparse map the operator actually chose;
 *   - a stored value the served vocabulary does NOT name is never dropped: an
 *     unserved entry is named in a read-only line and preserved verbatim in
 *     every emitted map, and a stored legacy single-level scalar is named the
 *     same way beside the entry selects;
 *   - when the vocabulary has NOT loaded nothing is invented: the fallback nine
 *     rows render DISABLED with the vocab-unavailable reason and there are ZERO
 *     selects.
 *
 * Fixture note: the store's `permissionVocab` slice is hydrated at boot from
 * GET /api/permission-vocab, which has no network in jsdom, so beforeEach seeds
 * the mirror explicitly (the same way ConfigPanelDraft.test.jsx does). The
 * `permissionDefaults` mirror is seeded for the same reason: ConfigPanel gates
 * every permission control on it being non-empty.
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

// GET /api/permission-vocab -- the SERVED entry vocabulary (owner:
// security/resource_catalog.py ENTRY_VOCAB). The editors render from the entry
// NAMES it serves for each resource; the fixture mirrors the served payload
// shape {resource: {entries: [{name, label, ask_meaningful, display_only}],
// policies: [...], display_only: bool}}.
const ENTRY_VOCAB = {
  git: {
    entries: [
      { name: 'read', label: 'read the repository', ask_meaningful: true, display_only: false },
      { name: 'commit_on_feature_branches', label: 'commit on a feature branch', ask_meaningful: true, display_only: false },
      { name: 'commit_all_branches', label: 'commit on any branch', ask_meaningful: true, display_only: false },
      { name: 'push', label: 'push to a remote', ask_meaningful: true, display_only: false },
    ],
    policies: ['deny', 'ask', 'allow'],
    display_only: false,
  },
  filesystem: {
    entries: [
      { name: 'read', label: 'read files', ask_meaningful: true, display_only: false },
      { name: 'write', label: 'write files', ask_meaningful: true, display_only: false },
    ],
    policies: ['deny', 'ask', 'allow'],
    display_only: false,
  },
  container: {
    entries: [{ name: 'use', label: 'spawn and control containers', ask_meaningful: false, display_only: false }],
    policies: ['deny', 'ask', 'allow'],
    display_only: false,
  },
  network: {
    entries: [{ name: 'use', label: 'use the network', ask_meaningful: true, display_only: false }],
    policies: ['deny', 'ask', 'allow'],
    display_only: false,
  },
  host_bash: {
    entries: [{ name: 'use', label: 'run a shell command on the host', ask_meaningful: false, display_only: false }],
    policies: ['deny', 'ask', 'allow'],
    display_only: false,
  },
  mcp: {
    entries: [
      { name: 'connect', label: 'connect to an MCP server', ask_meaningful: true, display_only: false },
      { name: 'call', label: 'call an MCP tool', ask_meaningful: true, display_only: false },
    ],
    policies: ['deny', 'ask', 'allow'],
    display_only: false,
  },
  ci: {
    entries: [{ name: 'read', label: 'read CI runs', ask_meaningful: true, display_only: false }],
    policies: ['deny', 'ask', 'allow'],
    display_only: false,
  },
  credential: {
    entries: [{ name: 'use', label: 'inject credential values', ask_meaningful: true, display_only: false }],
    policies: ['deny', 'ask', 'allow'],
    display_only: false,
  },
  visual: {
    entries: [{ name: 'view', label: 'view and render artifacts', ask_meaningful: true, display_only: false }],
    policies: ['deny', 'ask', 'allow'],
    display_only: false,
  },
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

// Every SERVED (resource, entry) pair, in the order the vocabulary serves them,
// and the number of selects that must therefore render.
const SERVED_ENTRIES = [];
for (const resource of Object.keys(ENTRY_VOCAB)) {
  for (const entry of ENTRY_VOCAB[resource].entries) {
    SERVED_ENTRIES.push([resource, entry.name]);
  }
}

// The testid of one entry's policy select, and the policy a select must show
// for a fresh session: the defaults mirror's policy for that entry, or 'deny'
// when the mirror does not name it (absent = deny at the gate).
const entryTestId = (resource, entry) => `perm-entry-${resource}-${entry}`;
const defaultPolicyFor = (resource, entry) => {
  const mirror = ENTRY_MAP_DEFAULTS[resource];
  return (mirror && mirror[entry]) || 'deny';
};

const RESOLVED_AT = '2025-06-01T12:00:00Z';

const jsonOk = (body) => ({ ok: true, status: 200, json: async () => body, text: async () => '' });

// Routes the panel needs on mount (tool list + the workspace section it mounts
// beside the tabs) and the session resource list on the Permissions tab.
const DEFAULT_ROUTES = {
  '/api/permission-vocab': jsonOk(ENTRY_VOCAB),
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
// session_permissions=None and the sidecar is seeded {}, so the config the
// frontend receives carries {} -- NO legacy level strings anywhere.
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
// (enforced) profile the server serves beside it; vocab = the served entry
// vocabulary, or null to simulate a FAILED/absent vocab fetch.
function stubBackend({ raw = {}, effective = ENTRY_MAP_DEFAULTS, vocab = ENTRY_VOCAB } = {}) {
  const fetchMock = vi.fn(async (url, options) => {
    const s = String(url);
    if (s.includes('/api/permission-vocab')) {
      if (vocab === null) return { ok: false, status: 500, json: async () => ({}), text: async () => '' };
      return jsonOk(vocab);
    }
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
// the 'Permissions resolved: ...' line renders only once the tab-local payload
// (raw + resolved_at) is in place, and permission edits are a no-op until then.
async function waitForPermissionsLoaded() {
  await screen.findByTestId('permissions-resolved-at');
}

// The PUT /api/session/s1/permissions call issued by Apply (permissions-only
// applies save immediately over REST), or undefined when nothing was written.
const findPut = (fetchMock) => fetchMock.mock.calls.find(
  ([url, opts]) => String(url).includes('/api/session/s1/permissions') && opts && opts.method === 'PUT'
);

beforeEach(() => {
  useStore.getState().reset();
  useStore.setState({ permissionDefaults: { ...ENTRY_MAP_DEFAULTS } });
  useStore.setState({ permissionVocab: ENTRY_VOCAB });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  useStore.getState().reset();
});

// ==========================================================================
// One entry policy editor per SERVED entry
// ==========================================================================
describe('per-entry policy controls (S7)', () => {
  it('renders one ENABLED policy select per served entry, showing the defaults mirror with absent = deny', async () => {
    // A fresh session: raw = {} carries NO grain at all. Every select therefore
    // reads the defaults mirror, completed over the served entry list.
    stubBackend({ raw: {} });
    renderPanel();
    openPermissionsTab();
    await waitForPermissionsLoaded();

    for (const grain of RENDERED_GRAINS) {
      expect(screen.getByTestId(`perm-entry-control-${grain}`)).toBeInTheDocument();
    }
    for (const [resource, entry] of SERVED_ENTRIES) {
      const select = screen.getByTestId(entryTestId(resource, entry));
      expect(select.value).toBe(defaultPolicyFor(resource, entry));
      expect(select.value).not.toBe('');
      expect(select).toBeEnabled();
    }

    // The entries the defaults mirror does NOT name read 'deny' (absent = deny
    // at the gate), never a permissive value and never the browser's first
    // option coerced in by an uncontrolled <select>.
    for (const id of [
      'perm-entry-git-push',
      'perm-entry-git-commit_on_feature_branches',
      'perm-entry-git-commit_all_branches',
      'perm-entry-filesystem-write',
    ]) {
      expect(screen.getByTestId(id).value).toBe('deny');
    }
    // The two entries the mirror DOES allow keep their served policy.
    expect(screen.getByTestId('perm-entry-git-read').value).toBe('allow');
    expect(screen.getByTestId('perm-entry-filesystem-read').value).toBe('allow');
  });

  it('shows the STORED entry map per entry, not the default, when the sidecar carries one', async () => {
    stubBackend({
      raw: {
        network: { use: 'ask' },
        filesystem: { read: 'allow', write: 'deny' },
      },
    });
    renderPanel();
    openPermissionsTab();
    await waitForPermissionsLoaded();

    await waitFor(() => expect(screen.getByTestId('perm-entry-network-use').value).toBe('ask'));
    expect(screen.getByTestId('perm-entry-filesystem-read').value).toBe('allow');
    expect(screen.getByTestId('perm-entry-filesystem-write').value).toBe('deny');
    // A grain the sidecar does not carry still shows its defaults mirror.
    expect(screen.getByTestId('perm-entry-container-use').value).toBe('deny');
    expect(screen.getByTestId('perm-entry-mcp-connect').value).toBe('deny');
    expect(screen.getByTestId('perm-entry-mcp-call').value).toBe('deny');
  });

  it('renders the entry selects with no empty option and NONE of the retired per-grain surface', async () => {
    stubBackend({ raw: {} });
    const { container } = renderPanel();
    openPermissionsTab();
    await waitForPermissionsLoaded();

    // The per-entry selects ARE the surface (proves the tab is not empty).
    expect(screen.getByTestId('perm-entry-network-use')).toBeInTheDocument();
    expect(container.querySelectorAll('select')).toHaveLength(SERVED_ENTRIES.length);

    // Every option carries a real policy: no '' option exists to fall back on.
    const optionValues = Array.from(container.querySelectorAll('option')).map((o) => o.value);
    expect(optionValues.length).toBe(SERVED_ENTRIES.length * 3);
    expect(optionValues.every((value) => value !== '')).toBe(true);

    // The retired surface is gone: no per-grain level <select> / container
    // toggle / Deny checkbox, and no read-only entry-map summary.
    expect(container.querySelector('.toggle-switch')).toBeNull();
    for (const grain of RENDERED_GRAINS) {
      expect(screen.queryByTestId(`perm-entry-map-${grain}`)).toBeNull();
      expect(screen.queryByTestId(`perm-entry-map-wrap-${grain}`)).toBeNull();
      expect(screen.queryByTestId(`perm-entry-map-note-${grain}`)).toBeNull();
      expect(screen.queryByTestId(`perm-deny-${grain}`)).toBeNull();
      expect(screen.queryByTestId(`perm-${grain}`)).toBeNull();
    }
    const testIds = Array.from(container.querySelectorAll('[data-testid]')).map(
      (el) => el.getAttribute('data-testid')
    );
    expect(testIds.some((id) => /^perm-entry-map-/.test(id))).toBe(false);
    expect(testIds.some((id) => /^perm-deny-/.test(id))).toBe(false);
  });

  it('does not offer the retired host_bash quick-grant button; host_bash is edited by its entry select', async () => {
    stubBackend({ raw: {} });
    renderPanel();
    openPermissionsTab();
    await waitForPermissionsLoaded();

    expect(
      screen.queryByRole('button', { name: /Grant host_bash/ })
    ).toBeNull();
    expect(screen.getByTestId('perm-entry-host_bash-use').value).toBe('deny');
    expect(screen.getByTestId('perm-entry-host_bash-use')).toBeEnabled();
  });

  it('keeps a fresh session CLEAN: the defaults mirror never pins the panel dirty and nothing is written', async () => {
    // raw = {} and the applied baseline is {} too: the display map is completed
    // with the defaults mirror for DISPLAY only, so the diff stays empty.
    const fetchMock = stubBackend({ raw: {} });
    renderPanel();
    openPermissionsTab();
    await waitForPermissionsLoaded();

    expect(screen.queryByText('Unsaved permission changes')).not.toBeInTheDocument();
    expect(screen.queryByText('Unsaved changes')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Apply' })).toBeEnabled();
    expect(findPut(fetchMock)).toBeUndefined();
  });

  it('names a stored legacy single-level value beside the entry selects and still reads absent entries as deny', async () => {
    // filesystem is stored as the RETIRED scalar 'read', not an entry map: the
    // value is named (never coerced, never rendered as a level <select>) while
    // the per-entry selects keep the absent = deny read.
    stubBackend({ raw: { filesystem: 'read' } });
    renderPanel();
    openPermissionsTab();
    await waitForPermissionsLoaded();

    const legacy = screen.getByTestId('perm-entry-legacy-filesystem');
    expect(legacy.textContent).toContain('stored single-level value: read');
    expect(screen.getByTestId('perm-entry-filesystem-read').value).toBe('deny');
    expect(screen.getByTestId('perm-entry-filesystem-write').value).toBe('deny');
    // Every other grain is untouched by the legacy value.
    expect(screen.getByTestId('perm-entry-network-use')).toBeInTheDocument();
    expect(screen.getByTestId('perm-entry-git-read').value).toBe('allow');
  });

  it('completes a SPARSE stored grant to the served entry list: unnamed entries read deny, stay ABSENT in the map, and the PUT carries that sparse map only', async () => {
    // The sidecar names ONLY git.read. The gate reads the entries it does not
    // name as DENY, so every git select must show a policy; and the emitted map
    // must not materialise denies the operator never chose.
    const fetchMock = stubBackend({ raw: { git: { read: 'allow' } } });
    const { sendCommand } = renderPanel();
    openPermissionsTab();
    await waitForPermissionsLoaded();

    expect(screen.getByTestId('perm-entry-git-read').value).toBe('allow');
    expect(screen.getByTestId('perm-entry-git-commit_on_feature_branches').value).toBe('deny');
    expect(screen.getByTestId('perm-entry-git-commit_all_branches').value).toBe('deny');
    expect(screen.getByTestId('perm-entry-git-push').value).toBe('deny');

    fireEvent.change(screen.getByTestId('perm-entry-git-push'), { target: { value: 'ask' } });

    expect(screen.getByText('Unsaved permission changes')).toBeInTheDocument();
    // The unnamed entries still read 'deny' (they were not touched).
    expect(screen.getByTestId('perm-entry-git-commit_all_branches').value).toBe('deny');

    fireEvent.click(screen.getByRole('button', { name: 'Apply' }));
    await waitFor(() => expect(findPut(fetchMock)).toBeTruthy());

    const putCall = findPut(fetchMock);
    // The payload names ONLY the two entries that carry a policy: the
    // untouched entries stay absent (absent already reads as deny), and no
    // other grain is sent (the stored sidecar carried git alone).
    expect(JSON.parse(putCall[1].body)).toEqual({
      git: { read: 'allow', push: 'ask' },
    });

    await waitFor(() =>
      expect(screen.queryByText('Unsaved permission changes')).not.toBeInTheDocument()
    );
    // A permissions-only apply saves over REST and never routes to apply_config.
    expect(sendCommand).not.toHaveBeenCalledWith('apply_config', expect.anything());
  });

  it('invents NOTHING when the entry vocabulary has not loaded: the fallback nine rows are DISABLED and there are zero selects', async () => {
    // The vocab fetch fails / the mirror is {} (the endpoint's documented
    // failure return): no served entry list exists, so no select is invented
    // and the fallback nine rows say the vocabulary is unavailable.
    useStore.setState({ permissionVocab: {} });
    stubBackend({ raw: {}, vocab: null });
    const { container } = renderPanel();
    openPermissionsTab();
    await waitForPermissionsLoaded();

    for (const grain of RENDERED_GRAINS) {
      expect(screen.getByTestId(`perm-entry-control-${grain}`)).toBeInTheDocument();
      expect(screen.getByTestId(`perm-entry-disabled-${grain}`)).toHaveTextContent(
        /Permission vocabulary unavailable/
      );
    }
    expect(container.querySelectorAll('select')).toHaveLength(0);
    expect(screen.queryByTestId('perm-entry-network-use')).toBeNull();
  });

  it('preserves an entry the served vocabulary does not name, verbatim, in the emitted map', async () => {
    // force_push is NOT served for git, but the stored sidecar carries it. It
    // must stay visible (named, not silently hidden), get no select, and be
    // copied verbatim into the map an entry edit emits.
    const fetchMock = stubBackend({
      raw: { git: { read: 'allow', force_push: 'ask' } },
    });
    renderPanel();
    openPermissionsTab();
    await waitForPermissionsLoaded();

    const unserved = screen.getByTestId('perm-entry-unserved-git-force_push');
    expect(unserved.textContent).toContain(
      'stored but not in the served vocabulary: force_push = ask'
    );
    expect(screen.queryByTestId('perm-entry-git-force_push')).toBeNull();

    fireEvent.change(screen.getByTestId('perm-entry-git-push'), { target: { value: 'allow' } });
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }));
    await waitFor(() => expect(findPut(fetchMock)).toBeTruthy());

    expect(JSON.parse(findPut(fetchMock)[1].body)).toEqual({
      git: { read: 'allow', push: 'allow', force_push: 'ask' },
    });
  });
});
