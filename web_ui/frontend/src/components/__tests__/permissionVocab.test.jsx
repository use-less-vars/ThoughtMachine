// @vitest-environment jsdom
import React from 'react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, cleanup } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import ConfigPanel from '../ConfigPanel';
import useStore from '../../store/useStore';
import {
  SESSION_RESOURCE_VOCAB,
  PERMISSION_RANK_ORDER,
  PILL_COLORS,
  getPill,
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

// Permissions-tab select order (DOM order: Git, Filesystem, Network, MCP, Host Bash,
// CI, Credential, Visual; Container is a checkbox, not a select).
const TAB_RESOURCE_ORDER = ['git', 'filesystem', 'network', 'mcp', 'host_bash', 'ci', 'credential', 'visual'];

// Canonical levels the UI deliberately does NOT offer, because the backend never
// consults them: credential:read is consulted nowhere (only credential:use is, at
// agent/core/tool_executor.py:1024), so offering it would promise a grant that does
// not exist. The frontend mirror no longer advertises 'read' either
// (SESSION_RESOURCE_VOCAB.credential), so this map is belt-and-braces: it still
// guards the rendered <option> list if a level is ever re-added to the mirror.
const WITHHELD_UI_OPTIONS = { credential: ['read'] };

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
    // 'banned' is a stored CEILING value, but the pill renders the effective
    // vocabulary: one outcome word, 'Disabled'.
    expect(getPill('banned').label).toBe('Disabled');
    expect(getPill(false).label).toBe('Disabled');
  });
});

describe('ConfigPanel permission option drift guard', () => {
  it('renders exactly 8 permission selects (Git, Filesystem, Network, MCP, Host Bash, CI, Credential, Visual)', () => {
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
      const withheld = WITHHELD_UI_OPTIONS[resource] || [];
      const vocabValues = SESSION_RESOURCE_VOCAB[resource].map(String);
      // every rendered option is a canonical value
      expect(renderedValues.every((v) => vocabValues.includes(v))).toBe(true);
      // and every canonical value not deliberately withheld is rendered (no drift
      // like a missing 'outbound')
      expect([...renderedValues].sort()).toEqual(
        [...vocabValues.filter((v) => !withheld.includes(v))].sort()
      );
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
    expect(optionValues(5)).toEqual(['read', 'banned']); // ci
    expect(optionValues(6)).toEqual(['use', 'banned']); // credential (read deliberately withheld)
    expect(optionValues(7)).toEqual(['view', 'ask', 'banned']); // visual
  });

  it('capitalises rendered option labels', () => {
    renderPanel();
    openPermissionsTab();
    const selects = Array.from(document.querySelectorAll('select'));
    const labels = Array.from(selects[2].options).map((o) => o.textContent.trim());
    expect(labels).toEqual(['Write', 'Outbound', 'Ask', 'Banned']);
    const gitLabels = Array.from(selects[0].options).map((o) => o.textContent.trim());
    expect(gitLabels).toEqual(['Write', 'Write on feature branches', 'Read', 'Ask', 'Banned']);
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

// ── A stored level the panel does not offer must still be NAMED ───────
// A <select> whose value matches no <option> renders blank, hiding what the
// session actually holds. The panel therefore appends ONE extra DISABLED
// option naming the stored value, and leaves the stored value untouched.
describe('withheld stored level is named, not hidden', () => {
  const selectAt = (i) => document.querySelectorAll('select')[i];
  const valuesOf = (sel) => Array.from(sel.options).map((o) => o.value);
  const storedConfig = (grain, value) => ({
    mode: 'custom',
    session_permissions: { [grain]: value },
  });

  it('names a stored credential:read (consulted nowhere) as a disabled option', () => {
    renderPanel(storedConfig('credential', 'read'));
    openPermissionsTab();
    const credential = selectAt(6);
    const options = Array.from(credential.options);
    expect(options.map((o) => o.value)).toEqual(['use', 'banned', 'read']);
    expect(options[2].disabled).toBe(true);
    expect(options[2].textContent.trim()).toBe('Read (not offered)');
    // the control shows what the session actually holds, not the first option
    expect(credential.value).toBe('read');
    // and the offered options keep their own order and stay selectable
    expect(options[0].disabled).toBe(false);
    expect(options[1].disabled).toBe(false);
  });

  it('names a stored filesystem:ask, which the panel does not offer', () => {
    renderPanel(storedConfig('filesystem', 'ask'));
    openPermissionsTab();
    const filesystem = selectAt(1);
    const options = Array.from(filesystem.options);
    expect(options.map((o) => o.value)).toEqual(['write', 'read', 'banned', 'ask']);
    expect(options[3].disabled).toBe(true);
    expect(options[3].textContent.trim()).toBe('Ask (not offered)');
    expect(filesystem.value).toBe('ask');
  });

  it('adds no extra option when the stored level is one the panel offers', () => {
    renderPanel(storedConfig('credential', 'use'));
    openPermissionsTab();
    expect(valuesOf(selectAt(6))).toEqual(['use', 'banned']);
  });

  it('unwraps a denied two-axis value before deciding, so no phantom option appears', () => {
    renderPanel(storedConfig('network', { level: 'write', policy: 'deny' }));
    openPermissionsTab();
    const network = selectAt(2);
    expect(valuesOf(network)).toEqual(['write', 'outbound', 'ask', 'banned']);
    // denied: the level control is locked, the deny box is what is left to edit
    expect(network.disabled).toBe(true);
  });
});
