// @vitest-environment jsdom
import React from 'react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, cleanup, act, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import ConfigPanel from '../ConfigPanel';
import useStore from '../../store/useStore';
import {
  SESSION_RESOURCE_VOCAB,
  PERMISSION_RANK_ORDER,
  PILL_COLORS,
  getPill,
  effectivePermissionLabel,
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

// Permissions-tab select order (DOM order: Git, Filesystem, Network, MCP, Host Bash,
// CI, Credential, Visual; Container is a checkbox, not a select). Every resource
// key of SESSION_RESOURCE_VOCAB except the boolean `container` has a select.
const TAB_RESOURCE_ORDER = [
  'git',
  'filesystem',
  'network',
  'mcp',
  'host_bash',
  'ci',
  'credential',
  'visual',
];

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
      credential: ['banned', 'read', 'use'],
      visual: ['banned', 'ask', 'view'],
    });
  });

  it('keeps container vocabulary as booleans (not strings)', () => {
    expect(SESSION_RESOURCE_VOCAB.container.every((v) => typeof v === 'boolean')).toBe(true);
    expect(SESSION_RESOURCE_VOCAB.container.map(String)).toEqual(['true', 'false']);
  });
});

describe('PERMISSION_RANK_ORDER (frontend mirror of backend)', () => {
  it('mirrors the backend permission ranks (thoughtmachine/security.py, security/security_gate.py) exactly', () => {
    expect(PERMISSION_RANK_ORDER).toEqual({
      banned: 0,
      none: 1,
      ask: 2,
      read: 1,
      view: 2.5,
      connect: 1,
      outbound: 3.5,
      write: 3,
      write_on_feature_branch: 3,
      use: 3,
      full: 4,
    });
  });

  it('ranks read below ask and carries connect (canonical ordering)', () => {
    // Canonical source: security/resource_catalog.py::GRANT_LEVEL_RANKS
    // (banned 0, read 1, ask 2, connect 1, ... outbound 3.5, full 4).
    // At HEAD this mirror carries {ask: 1.5, read: 2, outbound: 2.5} and has
    // no `connect` key at all.
    expect(PERMISSION_RANK_ORDER.read).toBe(1);
    expect(PERMISSION_RANK_ORDER.ask).toBe(2);
    expect(PERMISSION_RANK_ORDER.outbound).toBe(3.5);
    expect(PERMISSION_RANK_ORDER.connect).toBe(1);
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
    // The operator ruling: an effective 'Disabled' never reaches the screen as
    // the token 'Banned'. PILL_COLORS.banned.label IS effectivePermissionLabel
    // ('banned') -- not an independently spelled literal that could drift.
    expect(getPill('banned').label).toBe('Disabled');
    expect(getPill('banned').label).toBe(effectivePermissionLabel('banned'));
    expect(getPill(false).label).toBe('Disabled');
  });
});

describe('ConfigPanel permission option drift guard', () => {
  it('renders exactly 8 permission selects — one per gate grain (Git, Filesystem, Network, MCP, Host Bash, CI, Credential, Visual)', () => {
    renderPanel();
    openPermissionsTab();
    const selects = Array.from(document.querySelectorAll('select'));
    expect(selects).toHaveLength(TAB_RESOURCE_ORDER.length);
  });

  it('renders only option values from the canonical vocab, with none missing', () => {
    renderPanel();
    openPermissionsTab();
    const selects = Array.from(document.querySelectorAll('select'));
    expect(selects).toHaveLength(TAB_RESOURCE_ORDER.length);

    selects.forEach((select, i) => {
      const resource = TAB_RESOURCE_ORDER[i];
      const renderedValues = Array.from(select.options).map((o) => o.value);
      const vocabValues = SESSION_RESOURCE_VOCAB[resource].map(String);
      // every rendered option is a canonical value
      expect(renderedValues.every((v) => vocabValues.includes(v))).toBe(true);
      // and every canonical value is rendered (no drift like a missing 'outbound')
      expect([...renderedValues].sort()).toEqual([...vocabValues].sort());
    });
  });

  it('keeps the intended per-resource option ordering', () => {
    renderPanel();
    openPermissionsTab();
    const selects = Array.from(document.querySelectorAll('select'));
    const optionValues = (i) => Array.from(selects[i].options).map((o) => o.value);

    // permissive-first
    expect(optionValues(0)).toEqual(['write', 'write_on_feature_branch', 'read', 'ask', 'banned']); // git
    expect(optionValues(1)).toEqual(['write', 'read', 'banned']); // filesystem
    expect(optionValues(2)).toEqual(['write', 'outbound', 'ask', 'banned']); // network (includes outbound)
    expect(optionValues(3)).toEqual(['full', 'connect', 'banned']); // mcp
    expect(optionValues(4)).toEqual(['allow', 'ask', 'banned']); // host_bash
    // the three grains the tab used to omit entirely
    expect(optionValues(5)).toEqual(['read', 'banned']); // ci
    expect(optionValues(6)).toEqual(['use', 'read', 'banned']); // credential
    expect(optionValues(7)).toEqual(['view', 'ask', 'banned']); // visual
  });

  it('renders one labelled control per canonical session grain (none silently missing)', () => {
    // The grain NAME is the label above each select: a grain the panel forgets
    // is invisible here (the option-value guard above cannot see a missing select).
    renderPanel();
    openPermissionsTab();
    const labels = Array.from(document.querySelectorAll('select')).map((select) => {
      const strong = select.parentElement.querySelector('label strong');
      return strong ? strong.textContent.trim() : null;
    });
    expect(labels).toEqual(['Git', 'Filesystem', 'Network', 'MCP', 'Host Bash', 'CI', 'Credential', 'Visual']);
  });

  it('saves a newly-exposed grain: a CI edit marks the tab dirty and reaches the session PUT payload', async () => {
    // CANONICAL_SESSION_PERMISSION_KEYS is BOTH the PUT payload whitelist and the
    // dirty-compare projection. A grain rendered in the tab but missing there
    // looks editable and is silently never saved — pin the whole path.
    const fetchMock = vi.fn(async (url, options) => {
      const target = String(url);
      if (target.includes('/api/session/s1/permissions')) {
        if (options && options.method === 'PUT') return jsonOk({ raw: JSON.parse(options.body) });
        return jsonOk({ raw: { git: 'read' } });
      }
      const key = Object.keys(DEFAULT_ROUTES)
        .filter((k) => target.includes(k))
        .sort((a, b) => b.length - a.length)[0];
      return DEFAULT_ROUTES[key] || DEFAULT_FALLBACK;
    });
    vi.stubGlobal('fetch', fetchMock);

    renderPanel();
    openPermissionsTab();
    await act(async () => {}); // let the session-permission GET settle

    const ciSelect = screen.getByText('CI').closest('div').querySelector('select');
    fireEvent.change(ciSelect, { target: { value: 'read' } });
    expect(ciSelect.value).toBe('read');
    expect(screen.getByText('Unsaved permission changes')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Apply' }));
    await waitFor(() => {
      const put = fetchMock.mock.calls.find(
        ([url, opts]) => String(url).includes('/api/session/s1/permissions') && opts && opts.method === 'PUT'
      );
      expect(put).toBeTruthy();
      expect(JSON.parse(put[1].body)).toEqual({ git: 'read', ci: 'read' });
    });
  });

  it('renders each option label from the shared vocabulary (the denial reads Disabled)', () => {
    renderPanel();
    openPermissionsTab();
    const selects = Array.from(document.querySelectorAll('select'));
    const labels = Array.from(selects[2].options).map((o) => o.textContent.trim());
    // The denial LEVEL paints with the one word the rest of the app uses for that
    // state (effectivePermissionLabel → 'Disabled'), never the raw 'banned' token.
    expect(labels).toEqual(['Write', 'Outbound', 'Ask', 'Disabled']);
    const gitLabels = Array.from(selects[0].options).map((o) => o.textContent.trim());
    expect(gitLabels).toEqual(['Write', 'Write on feature branches', 'Read', 'Ask', 'Disabled']);
  });
});
