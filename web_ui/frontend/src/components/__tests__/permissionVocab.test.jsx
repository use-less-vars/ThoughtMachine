// @vitest-environment jsdom
import React from 'react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import ConfigPanel from '../ConfigPanel';
import useStore from '../../store/useStore';
import fs from 'node:fs';
import path from 'node:path';
import * as permissionVocabModule from '../../data/permissionVocab';
import {
  SESSION_RESOURCE_VOCAB,
  normalizePermissionVocab,
  permissionRank,
  PILL_COLORS,
  getPill,
  permissionPills,
  effectivePermissionLabel,
  DENY_POLICY,
  isDeniedValue,
  grainLevel,
  serializeGrain,
} from '../../data/permissionVocab';

// ── Backend stub (same conventions as ConfigPanelDraft.test.jsx) ─────────────
const jsonOk = (data, status = 200) => ({
  ok: true,
  status,
  json: async () => data,
  text: async () => JSON.stringify(data),
});

const DEFAULT_FALLBACK = {
  ok: true,
  status: 200,
  json: async () => ({ tools: [] }),
  text: async () => '',
};

const DEFAULT_ROUTES = {
  '/api/tools': jsonOk({ tools: [] }),
  '/api/health/containers': jsonOk({ docker: 'reachable' }),
  '/api/workspace/ws-1/workers': jsonOk([]),
  '/api/workspace/ws-1/containers': jsonOk({ containers: [] }),
  '/api/workspace/ws-1/effective_permissions': jsonOk({
    effective_permissions: {
      git: 'read',
      filesystem: 'read',
      container: true,
      network: 'banned',
      mcp: 'banned',
      host_bash: 'banned',
    },
  }),
  '/api/workspace/list': jsonOk([{ id: 'ws-1', label: 'Code Development', root: '/root' }]),
};

const stubBackend = () => {
  const fetchMock = vi.fn(async (url) => {
    const key = Object.keys(DEFAULT_ROUTES)
      .filter((k) => String(url).includes(k))
      .sort((a, b) => b.length - a.length)[0];
    return DEFAULT_ROUTES[key] || DEFAULT_FALLBACK;
  });
  vi.stubGlobal('fetch', fetchMock);
};

const BASE_CONFIG = { mode: 'custom', session_permissions: { network: 'banned' } };

const panelElement = (config, sendCommand) => (
  <ConfigPanel
    config={config}
    sendCommand={sendCommand}
    providers={[]}
    availableTools={[]}
    wsConnected
    workspaceId="ws-1"
    sessionId="s1"
  />
);

const renderPanel = (config = BASE_CONFIG) => {
  const sendCommand = vi.fn();
  const utils = render(panelElement(config, sendCommand));
  return { sendCommand, ...utils };
};

const openPermissionsTab = () => {
  fireEvent.click(screen.getByRole('button', { name: 'Permissions' }));
};

// VERBATIM copy of security/resource_catalog.py ENTRY_VOCAB (order = display
// order) + ENTRY_POLICIES, wrapped in the shape GET /api/permission-vocab
// really serves (server.py ~5114-5130):
//   { resource: { entries: [{name, label, ask_meaningful, display_only}],
//                 policies: [...], display_only: bool } }
// display_only is RESOURCE-level (not entries): true for the catalog rows
// ENTRY_VOCAB declares no grain for (tty, jtag). Same fixture as
// ConfigPanel.test.jsx / EntryPolicyControl.test.jsx -- nothing is invented.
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

const TEST_PERMISSION_VOCAB = buildServedVocab();

// The per-ENTRY editors the Permissions tab renders, in the tab's display order
// (ConfigPanel PERMISSION_ENTRY_RESOURCES). The tab names WHICH resources it
// shows; the SERVED vocabulary names what each one CONTAINS.
const SERVED_ENTRY_RESOURCES = [
  'git', 'filesystem', 'container', 'network', 'mcp', 'host_bash', 'ci', 'credential', 'visual',
];

// Seed BOTH store slices the tab reads: permissionDefaults (fail-closed until
// hydrated -- without it the entry editors do not render at all) and
// permissionVocab (the served vocabulary that drives them).
const seedServedVocab = () => {
  useStore.setState({
    permissionDefaults: {
      git: 'read', filesystem: 'read', container: false, network: 'banned', mcp: 'banned',
      host_bash: 'banned', ci: 'banned', credential: 'banned', visual: 'banned',
    },
  });
  useStore.setState({ permissionVocab: TEST_PERMISSION_VOCAB });
};

const controlFor = (resource) =>
  document.querySelector(`[data-testid="perm-entry-control-${resource}"]`);
const entrySelects = (resource) => Array.from(controlFor(resource).querySelectorAll('select'));

// Canonical levels the UI deliberately does NOT offer, because the backend never
// consults them: credential:read is consulted nowhere (only credential:use is, at
// agent/core/tool_executor.py:1024), so offering it would promise a grant that does
// not exist. The frontend mirror no longer advertises 'read' either
// (SESSION_RESOURCE_VOCAB.credential), so this map is belt-and-braces: it still
// guards the rendered <option> list if a level is ever re-added to the mirror.
// (The retired grain-level option list is gone: the served vocabulary now
// decides every rendered option — see the per-entry describes below.)

beforeEach(() => {
  useStore.getState().reset();
  stubBackend();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  useStore.getState().reset();
});

describe('SESSION_RESOURCE_VOCAB (frontend mirror of backend)', () => {
  it('mirrors the backend permission vocabulary (thoughtmachine/security.py, security/security_gate.py) exactly', () => {
    expect(SESSION_RESOURCE_VOCAB).toEqual({
      git: ['banned', 'ask', 'read', 'write', 'write_on_feature_branch'],
      filesystem: ['banned', 'read', 'write'],
      container: [true, false],
      network: ['banned', 'ask', 'write', 'outbound'],
      mcp: ['banned', 'connect', 'full'],
      host_bash: ['banned', 'ask', 'allow'],
      // The ninth grain the gate emits — security/resource_catalog.py
      // RESOURCE_CATALOG['ci'] == ['banned', 'read'].
      ci: ['banned', 'read'],
      // credential:read is in the backend catalog but is consulted NOWHERE, so
      // the frontend mirror does not advertise it (the backend catalog deletion
      // lands separately).
      credential: ['banned', 'use'],
      visual: ['banned', 'ask', 'view'],
    });
  });

  it('keeps container vocabulary as booleans (not strings)', () => {
    expect(SESSION_RESOURCE_VOCAB.container.every((v) => typeof v === 'boolean')).toBe(true);
    expect(SESSION_RESOURCE_VOCAB.container.map(String)).toEqual(['true', 'false']);
  });
});

describe('permission ranks are SERVED, never a client table', () => {
  // The ONE owner is security/resource_catalog.py GRANT_LEVEL_RANKS.  This
  // guard reads the SERVER file itself (not a JS copy of it), so it is
  // equality against the owner: the deleted client table drifted silently --
  // it was missing the server's `allow: 4.0`.
  const CATALOG_PATH = path.resolve(__dirname, '../../../../../security/resource_catalog.py');
  const catalog = fs.readFileSync(CATALOG_PATH, 'utf8');
  const block = catalog.match(/GRANT_LEVEL_RANKS: Dict\[str, float\] = \{([\s\S]*?)\n\}/);

  const servedRanksFromServer = () => {
    const ranks = {};
    for (const line of (block ? block[1] : '').split('\n')) {
      if (line.trim().startsWith('#')) continue;
      const m = line.match(/"([a-z_]+)"\s*:\s*(-?[\d.]+)/);
      if (m) ranks[m[1]] = Number(m[2]);
    }
    return ranks;
  };

  it('reads the SERVER rank table (owner found, entries > 0)', () => {
    expect(block).not.toBeNull();
    const serverRanks = servedRanksFromServer();
    expect(Object.keys(serverRanks).length).toBeGreaterThan(0);
    // The key the deleted mirror was missing.
    expect(serverRanks.allow).toBe(4);
  });

  it('the client module exports NO rank table', () => {
    expect(permissionVocabModule.PERMISSION_RANK_ORDER).toBeUndefined();
  });

  it('the served payload splits into resources + ranks, ranks never a resource', () => {
    const serverRanks = servedRanksFromServer();
    const { resources, ranks } = normalizePermissionVocab({
      resources: {
        git: { entries: [], policies: [], display_only: false, label: 'Git' },
        host_bash: { entries: [], policies: [], display_only: false, label: 'Host Bash' },
      },
      ranks: serverRanks,
    });
    expect(Object.keys(resources)).toEqual(['git', 'host_bash']);
    expect(ranks).toEqual(serverRanks);
  });

  it('permissionRank answers the served rank, and null (UNKNOWN) for an unnamed value', () => {
    const ranks = servedRanksFromServer();
    expect(permissionRank(ranks, 'read')).toBe(1);
    expect(permissionRank(ranks, 'ask')).toBe(2);
    expect(permissionRank(ranks, 'outbound')).toBe(3.5);
    expect(permissionRank(ranks, 'connect')).toBe(1);
    expect(permissionRank(ranks, 'allow')).toBe(4);
    // An explicit UNKNOWN is null -- never 0, the rank of `banned`.
    expect(permissionRank(ranks, 'not-a-served-value')).toBeNull();
    expect(permissionRank({}, 'read')).toBeNull();
  });

  it('a FLAT (pre-ranks) payload is a resources map with NO ranks, and normalises to empty ranks', () => {
    const flat = { git: { entries: [], policies: [], display_only: false, label: 'Git' } };
    const { resources, ranks } = normalizePermissionVocab(flat);
    expect(Object.keys(resources)).toEqual(['git']);
    expect(ranks).toEqual({});
    expect(permissionRank(ranks, 'full')).toBeNull();
  });
});

describe('PILL_COLORS / getPill', () => {
  it('has the exact Catppuccin pill map for every key', () => {
    expect(PILL_COLORS).toEqual({
      full: { bg: '#a6e3a1', fg: '#1e1e2e', label: 'Full' },
      write: { bg: '#a6e3a1', fg: '#1e1e2e', label: 'Write' },
      write_on_feature_branch: { bg: '#a6e3a1', fg: '#1e1e2e', label: 'Feature Branch' },
      outbound: { bg: '#a6e3a1', fg: '#1e1e2e', label: 'Outbound' },
      allow: { bg: '#a6e3a1', fg: '#1e1e2e', label: 'Allowed' },
      use: { bg: '#a6e3a1', fg: '#1e1e2e', label: 'Use' },
      read: { bg: '#89b4fa', fg: '#1e1e2e', label: 'Read' },
      view: { bg: '#89b4fa', fg: '#1e1e2e', label: 'View' },
      connect: { bg: '#89b4fa', fg: '#1e1e2e', label: 'Connect' },
      ask: { bg: '#f9e2af', fg: '#1e1e2e', label: 'Ask' },
      banned: { bg: '#f38ba8', fg: '#1e1e2e', label: 'Disabled' },
      true: { bg: '#a6e3a1', fg: '#1e1e2e', label: 'Enabled' },
      false: { bg: '#f38ba8', fg: '#1e1e2e', label: 'Disabled' },
    });
  });

  it('resolves known keys, boolean keys, and unknown-key fallback', () => {
    expect(getPill('write')).toEqual(PILL_COLORS.write);
    expect(getPill('full')).toEqual(PILL_COLORS.full);
    expect(getPill('write_on_feature_branch')).toEqual(PILL_COLORS.write_on_feature_branch);
    expect(getPill(true)).toEqual(PILL_COLORS.true);
    expect(getPill(false)).toEqual(PILL_COLORS.false);
    expect(getPill('unknown')).toEqual({ bg: '#6c7086', fg: '#cdd6f4', label: 'unknown' });
    // values with no dedicated pill entry fall back with their stringified key
    expect(getPill('none')).toEqual({ bg: '#6c7086', fg: '#cdd6f4', label: 'none' });
    // the levels that used to have no pill now resolve to their own label
    expect(getPill('outbound')).toEqual(PILL_COLORS.outbound);
    expect(getPill('allow').label).toBe('Allowed');
    expect(getPill('connect').label).toBe('Connect');
    expect(getPill('use').label).toBe('Use');
  });
});

describe('effectivePermissionLabel (one word per state)', () => {
  it('renders a level-axis denial and a boolean-axis denial as the same word', () => {
    // The gate spells a capability deny as 'banned' on a LEVEL axis and as a
    // literal `false` on the boolean axis (container); one state, one word.
    expect(effectivePermissionLabel('banned')).toBe('Disabled');
    expect(effectivePermissionLabel(false)).toBe('Disabled');
    expect(effectivePermissionLabel('banned')).toBe(effectivePermissionLabel(false));
  });

  it('renders an allow as Enabled and passes a level token through verbatim', () => {
    expect(effectivePermissionLabel(true)).toBe('Enabled');
    expect(effectivePermissionLabel('read')).toBe('read');
    expect(effectivePermissionLabel('ask')).toBe('ask');
    // 'write_on_feature_branch' must survive untouched (no lower-casing pass-through).
    expect(effectivePermissionLabel('write_on_feature_branch')).toBe('write_on_feature_branch');
  });

  it('renders an absent value as the em-dash placeholder, never as a state word', () => {
    expect(effectivePermissionLabel(undefined)).toBe('\u2014');
    expect(effectivePermissionLabel(null)).toBe('\u2014');
  });

  it('derives the banned pill label from the effective vocabulary (one word, not two)', () => {
    // 'banned' is a stored CEILING value, but the pill renders the effective
    // vocabulary: one outcome word, 'Disabled'.
    expect(getPill('banned').label).toBe('Disabled');
    expect(getPill(false).label).toBe('Disabled');
  });
});

describe('ConfigPanel per-entry controls are driven only by the served vocabulary', () => {
  it('renders ONE select per SERVED entry per resource, in the SERVED entry order', () => {
    seedServedVocab();
    renderPanel();
    openPermissionsTab();
    SERVED_ENTRY_RESOURCES.forEach((resource) => {
      expect(controlFor(resource)).not.toBeNull();
      expect(entrySelects(resource).map((s) => s.getAttribute('data-testid'))).toEqual(
        Object.keys(ENTRY_VOCAB[resource]).map((name) => `perm-entry-${resource}-${name}`)
      );
    });
  });

  it('offers exactly the SERVED policy tokens per entry and nothing else', () => {
    seedServedVocab();
    renderPanel();
    openPermissionsTab();
    SERVED_ENTRY_RESOURCES.forEach((resource) => {
      entrySelects(resource).forEach((select) => {
        // The served policies in the order the backend served them, and NO
        // empty/"unset" option: an entry the stored grant does not name is DENY
        // at the gate, so the control shows 'deny' instead of an empty choice.
        expect(Array.from(select.options).map((o) => o.value)).toEqual(ENTRY_POLICIES);
        expect(Array.from(select.options).map((o) => o.value)).not.toContain('');
      });
    });
  });

  it('renders the SERVED entry labels verbatim (no local caption)', () => {
    seedServedVocab();
    renderPanel();
    openPermissionsTab();
    SERVED_ENTRY_RESOURCES.forEach((resource) => {
      const labels = Array.from(controlFor(resource).querySelectorAll('.entry-policy-label')).map(
        (el) => el.textContent
      );
      expect(labels).toEqual(Object.values(ENTRY_VOCAB[resource]).map((row) => row.label));
    });
  });

  it('offers ask disabled exactly where the served vocabulary says it is not meaningful', () => {
    seedServedVocab();
    renderPanel();
    openPermissionsTab();
    const askOption = (testId) =>
      Array.from(screen.getByTestId(testId).options).find((o) => o.value === 'ask');
    // container.use and host_bash.use carry ask_meaningful: false in ENTRY_VOCAB
    expect(askOption('perm-entry-container-use').disabled).toBe(true);
    expect(askOption('perm-entry-host_bash-use').disabled).toBe(true);
    // git.read carries ask_meaningful: true
    expect(askOption('perm-entry-git-read').disabled).toBe(false);
    // an entry the served vocabulary does not name has NO control (credential
    // names only 'use' -- the 'read' level that is consulted nowhere is gone)
    expect(entrySelects('credential')).toHaveLength(1);
    expect(screen.queryByTestId('perm-entry-credential-read')).toBeNull();
  });
});

// ── The deny axis (a second, independent axis) ────────────────────────
describe('deny axis vocabulary', () => {
  it('isDeniedValue is true only for an object carrying the deny policy', () => {
    expect(isDeniedValue({ level: 'write', policy: 'deny' })).toBe(true);
    expect(isDeniedValue('write')).toBe(false);
    expect(isDeniedValue(true)).toBe(false);
    expect(isDeniedValue(null)).toBe(false);
    expect(isDeniedValue(undefined)).toBe(false);
    // an object WITHOUT the policy is not a denial
    expect(isDeniedValue({ level: 'write' })).toBe(false);
  });

  it('grainLevel unwraps the deny object and passes a scalar through', () => {
    expect(grainLevel({ level: 'write', policy: 'deny' })).toBe('write');
    expect(grainLevel('write')).toBe('write');
    expect(grainLevel(true)).toBe(true);
    expect(grainLevel(false)).toBe(false);
  });

  // A policy='ask' pair arrives NESTED from storage exactly like a deny pair
  // (only policy='allow' serialises flat -- mirror of permission_axis.to_wire),
  // so it must unwrap to its LEVEL too: an unwrapped object would render the
  // select as '[object Object]' (the e2e tab-switch round-trip failure).
  it('grainLevel unwraps an ask pair to its level, and it is not a denial', () => {
    expect(grainLevel({ level: 'ask', policy: 'ask' })).toBe('ask');
    expect(grainLevel({ level: 'read', policy: 'ask' })).toBe('read');
    expect(grainLevel({ level: false, policy: 'ask' })).toBe(false);
    expect(isDeniedValue({ level: 'ask', policy: 'ask' })).toBe(false);
  });

  it('serializeGrain keeps the legacy scalar unless the deny toggle is on', () => {
    expect(serializeGrain('write', true)).toEqual({ level: 'write', policy: 'deny' });
    expect(serializeGrain('write', false)).toBe('write');
    expect(serializeGrain(true, false)).toBe(true);
    expect(DENY_POLICY).toBe('deny');
  });
});

// ── Stored state the served vocabulary does not name must still be NAMED ──
// A session can hold a value the served vocabulary says nothing about: an
// entry-map key the served ENTRY_VOCAB omits (e.g. credential:read, consulted
// nowhere), a legacy single-level scalar ('ask'), or a two-axis pair
// ({level, policy}). Hiding it would show a grant the session does not hold and
// would silently DROP it on the next save (the PUT is a full replace), so each
// one is printed as a named read-only line and preserved verbatim.
describe('stored state the served vocabulary does not name is named, not hidden', () => {
  function stubSessionPerms(raw) {
    const calls = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url, init = {}) => {
        const text = String(url);
        if (text.includes('/api/session/s1/permissions')) {
          const body = init.body ? JSON.parse(init.body) : null;
          calls.push({ url: text, method: init.method || 'GET', body });
          if (init.method === 'PUT') {
            return {
              ok: true,
              status: 200,
              json: async () => ({
                raw: body,
                effective: { ...body },
                resolved_at: '2024-01-01T00:00:00Z',
              }),
              text: async () => '',
            };
          }
          return {
            ok: true,
            status: 200,
            json: async () => ({
              raw: { ...raw },
              effective: { ...raw },
              resolved_at: '2024-01-01T00:00:00Z',
            }),
            text: async () => '',
          };
        }
        return { ok: true, status: 200, json: async () => ({ tools: [] }), text: async () => '' };
      })
    );
    return calls;
  }
  const putCount = (calls) => calls.filter((c) => c.method === 'PUT').length;
  const lastPut = (calls) => calls.filter((c) => c.method === 'PUT').slice(-1)[0];
  const choose = async (testId, policy) => {
    await waitFor(() => {
      fireEvent.change(screen.getByTestId(testId), { target: { value: policy } });
      expect(screen.getByTestId(testId)).toHaveValue(policy);
    });
  };

  it('names a stored entry key the served vocab omits and PRESERVES it on save', async () => {
    seedServedVocab();
    const calls = stubSessionPerms({
      credential: { use: 'allow', read: 'allow' },
      git: 'write',
    });
    renderPanel({ sessionId: 's1' });
    openPermissionsTab();
    // the served entry is editable and shows what the session holds
    await waitFor(() =>
      expect(screen.getByTestId('perm-entry-credential-use')).toHaveValue('allow')
    );
    // the unserved key (credential:read is consulted nowhere) is NAMED
    const line = screen.getByTestId('perm-entry-unserved-credential-read');
    expect(line.textContent).toContain('read');
    expect(line.textContent).toContain('allow');
    expect(line.textContent).not.toContain('[object Object]');
    // ...and survives a save that edits another entry of the same resource
    await choose('perm-entry-credential-use', 'deny');
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }));
    await waitFor(() => expect(putCount(calls)).toBe(1));
    expect(lastPut(calls).body.credential).toEqual({ use: 'deny', read: 'allow' });
  });

  it('names a stored legacy scalar and replaces it only once an entry is chosen', async () => {
    seedServedVocab();
    const calls = stubSessionPerms({ filesystem: 'ask', git: 'write' });
    renderPanel({ sessionId: 's1' });
    openPermissionsTab();
    await waitFor(() => expect(screen.getByTestId('perm-entry-legacy-filesystem')).toBeTruthy());
    const line = screen.getByTestId('perm-entry-legacy-filesystem');
    expect(line.textContent).toContain('ask');
    expect(line.textContent).not.toContain('[object Object]');
    // a legacy scalar names no entry, so every served entry is absent from the
    // entry map and reads 'deny' (absent = deny at the gate); choosing one
    // entry replaces the scalar with the entry map.
    expect(screen.getByTestId('perm-entry-filesystem-read')).toHaveValue('deny');
    expect(screen.getByTestId('perm-entry-filesystem-write')).toHaveValue('deny');
    await choose('perm-entry-filesystem-read', 'allow');
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }));
    await waitFor(() => expect(putCount(calls)).toBe(1));
    // choosing an entry replaces the single-level value with the entry map,
    // and leaves every other resource's stored scalar alone
    expect(lastPut(calls).body.filesystem).toEqual({ read: 'allow' });
    expect(lastPut(calls).body.git).toBe('write');
  });

  it('adds no unserved or legacy line when every stored entry is served', async () => {
    seedServedVocab();
    stubSessionPerms({ filesystem: { read: 'allow' }, ci: { read: 'deny' } });
    renderPanel({ sessionId: 's1' });
    openPermissionsTab();
    await waitFor(() =>
      expect(screen.getByTestId('perm-entry-filesystem-read')).toHaveValue('allow')
    );
    expect(screen.queryByTestId('perm-entry-legacy-filesystem')).toBeNull();
    expect(screen.queryByTestId('perm-entry-legacy-ci')).toBeNull();
    expect(document.querySelector('[data-testid^="perm-entry-unserved-"]')).toBeNull();
  });

  it('names a stored two-axis pair ({level, policy}) without printing [object Object]', async () => {
    seedServedVocab();
    stubSessionPerms({ network: { level: 'write', policy: 'deny' }, git: 'write' });
    renderPanel({ sessionId: 's1' });
    openPermissionsTab();
    await waitFor(() => expect(screen.getByTestId('perm-entry-legacy-network')).toBeTruthy());
    const line = screen.getByTestId('perm-entry-legacy-network');
    expect(line.textContent).toContain('write');
    expect(line.textContent).toContain('deny');
    expect(document.body.textContent).not.toContain('[object Object]');
  });
});

// ── permissionPills: ONE pill per ENTRY for the entry-map axis ──────────────
// The pill defect: getPill({use:'allow'}) went through String(map) and produced
// '[object Object]'. A grant value that is an entry map now expands to one pill
// per entry; a legacy scalar keeps yielding exactly the one pill it always did.
describe('permissionPills (entry-map axis)', () => {
  const VOCAB = {
    filesystem: {
      entries: [
        { name: 'read', label: 'Read files', ask_meaningful: false, display_only: false },
        { name: 'write', label: 'Write files', ask_meaningful: false, display_only: false },
      ],
      policies: ['deny', 'ask', 'allow'],
      display_only: false,
    },
    host_bash: {
      entries: [{ name: 'use', label: 'Run a shell command on the host', ask_meaningful: false, display_only: false }],
      policies: ['deny', 'ask', 'allow'],
      display_only: false,
    },
  };

  it('keeps a LEGACY scalar grant as the single pill it always was', () => {
    expect(permissionPills('write', VOCAB, 'git')).toEqual([
      { key: 'write', value: 'write', label: 'Write', tone: { bg: '#a6e3a1', fg: '#1e1e2e' } },
    ]);
    expect(permissionPills(true, VOCAB, 'container')[0].label).toBe('Enabled');
  });

  it('expands an ENTRY MAP into one pill per entry, in SERVED order, with the stored policy tone', () => {
    const pills = permissionPills({ write: 'deny', read: 'allow' }, VOCAB, 'filesystem');
    expect(pills.map((p) => p.key)).toEqual(['read', 'write']);
    expect(pills.map((p) => p.label)).toEqual(['Read files: allow', 'Write files: deny']);
    expect(pills[0].tone).toEqual({ bg: PILL_COLORS.allow.bg, fg: PILL_COLORS.allow.fg });
    expect(pills[1].tone).toEqual({ bg: PILL_COLORS.banned.bg, fg: PILL_COLORS.banned.fg });
  });

  it('gives a served entry the stored map does NOT name its own deny pill', () => {
    // absent = deny: 'write' is served but absent from the stored map, so it
    // must still render, reading 'deny' -- never omitted.
    const pills = permissionPills({ read: 'allow' }, VOCAB, 'filesystem');
    expect(pills.map((p) => p.key)).toEqual(['read', 'write']);
    expect(pills.map((p) => p.label)).toEqual(['Read files: allow', 'Write files: deny']);
    expect(pills[1].value).toBe('deny');
    expect(pills[1].tone).toEqual({ bg: PILL_COLORS.banned.bg, fg: PILL_COLORS.banned.fg });
  });

  it('keeps a stored-but-unserved entry after the served ones, under its raw name', () => {
    const pills = permissionPills({ exec: 'ask', read: 'allow' }, VOCAB, 'filesystem');
    // 'write' is served and absent from the stored map, so it still gets a pill
    // ahead of the stored-but-unserved 'exec' entry.
    expect(pills.map((p) => p.key)).toEqual(['read', 'write', 'exec']);
    expect(pills[1].label).toBe('Write files: deny');
    expect(pills[2].label).toBe('exec: ask');
  });

  it('falls back to raw entry names when the vocabulary is UNAVAILABLE ({})', () => {
    const pills = permissionPills({ use: 'allow' }, {}, 'host_bash');
    expect(pills).toEqual([
      { key: 'use', value: 'allow', label: 'use: allow', tone: { bg: '#a6e3a1', fg: '#1e1e2e' } },
    ]);
  });

  it('never stringifies a map: no pill label or getPill answer reads "[object Object]"', () => {
    const pills = permissionPills({ use: 'allow' }, VOCAB, 'host_bash');
    pills.forEach((p) => expect(p.label).not.toContain('[object Object]'));
    // Even the legacy accessor must not print a map as '[object Object]'.
    expect(getPill({ use: 'allow' }).label).not.toContain('[object Object]');
  });
});
