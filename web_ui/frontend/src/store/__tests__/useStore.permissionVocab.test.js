/*
 * useStore.permissionVocab.test.js — the SERVED-vocab fetch + store path
 * (GET /api/permission-vocab; same shape as the permissionDefaults channel).
 *
 * The fetch boundary IS the boundary: global fetch is stubbed and nothing is
 * mocked above it, so fetchPermissionVocab() -> hydratePermissionVocab() ->
 * the store slice -> the pure readers in data/permissionVocab.js is exercised
 * end to end.
 *
 * FAIL-CLOSED: the endpoint answers {} when the backend's ENTRY_VOCAB import
 * fails, and the fetcher answers null on any transport/parse failure.  BOTH
 * leave the slice {} — which the readers report as UNAVAILABLE
 * (isVocabAvailable false / editingDisabledReason 'vocab-unavailable'), which
 * is NOT the same fact as "this resource has no entries".
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import useStore, { hydratePermissionVocab } from '../useStore';
import { fetchPermissionVocab } from '../../globalApi';
import {
  isVocabAvailable,
  entriesFor,
  policiesFor,
  isDisplayOnly,
  editingDisabledReason,
  VOCAB_UNAVAILABLE,
  RESOURCE_DISPLAY_ONLY,
} from '../../data/permissionVocab';

// The REAL served shape (web_ui/backend/server.py:5068 builds it from
// security/resource_catalog.py ENTRY_VOCAB / ENTRY_POLICIES): keyed by resource
// name, catalog order, per-entry { name, label, ask_meaningful, display_only }.
const SERVED_VOCAB = {
  git: {
    entries: [
      { name: 'read', label: 'read the repository (status, diff, log)', ask_meaningful: true, display_only: false },
      { name: 'commit_on_feature_branches', label: 'commit on a feature branch', ask_meaningful: true, display_only: false },
      { name: 'commit_all_branches', label: 'commit on any branch, protected ones included', ask_meaningful: true, display_only: false },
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
  // A resource ENTRY_VOCAB declares NO grain for: still listed, empty
  // entries/policies, display_only TRUE.
  tty: { entries: [], policies: [], display_only: true },
  jtag: { entries: [], policies: [], display_only: true },
};

const jsonOk = (data, status = 200) => ({
  ok: true,
  status,
  json: async () => data,
  text: async () => JSON.stringify(data),
});

const jsonNotOk = (status = 503, detail = 'unavailable') => ({
  ok: false,
  status,
  json: async () => ({ detail }),
  text: async () => JSON.stringify({ detail }),
});

function stubFetch(handler) {
  const fetchMock = vi.fn(async (url) => handler(String(url)));
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

beforeEach(() => {
  useStore.getState().reset();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

// ==========================================================================
// The slice: starts {} (UNAVAILABLE) until hydrated — the permissionDefaults
// contract, mirrored.
// ==========================================================================
describe('permissionVocab slice', () => {
  it('starts {} and reads as UNAVAILABLE (fail-closed)', () => {
    expect(useStore.getState().permissionVocab).toEqual({});
    expect(isVocabAvailable(useStore.getState().permissionVocab)).toBe(false);
    expect(editingDisabledReason(useStore.getState().permissionVocab, 'git')).toBe(VOCAB_UNAVAILABLE);
  });

  it('setPermissionVocab stores the served map verbatim', () => {
    useStore.getState().setPermissionVocab(SERVED_VOCAB);
    expect(useStore.getState().permissionVocab).toEqual(SERVED_VOCAB);
    expect(useStore.getState().permissionVocab).toBe(SERVED_VOCAB);
  });

  it('setPermissionVocab falls back to {} for a non-object (fail-closed)', () => {
    useStore.getState().setPermissionVocab(SERVED_VOCAB);
    useStore.getState().setPermissionVocab(null);
    expect(useStore.getState().permissionVocab).toEqual({});
    useStore.getState().setPermissionVocab([SERVED_VOCAB]);
    expect(useStore.getState().permissionVocab).toEqual({});
    useStore.getState().setPermissionVocab('git');
    expect(useStore.getState().permissionVocab).toEqual({});
  });

  it('reset clears the mirror back to {} (UNAVAILABLE again)', () => {
    useStore.getState().setPermissionVocab(SERVED_VOCAB);
    useStore.getState().reset();
    expect(useStore.getState().permissionVocab).toEqual({});
    expect(isVocabAvailable(useStore.getState().permissionVocab)).toBe(false);
  });
});

// ==========================================================================
// fetchPermissionVocab — the fetch boundary
// ==========================================================================
describe('fetchPermissionVocab (GET /api/permission-vocab)', () => {
  it('returns the served object verbatim on success', async () => {
    const fetchMock = stubFetch(() => jsonOk(SERVED_VOCAB));
    await expect(fetchPermissionVocab()).resolves.toEqual(SERVED_VOCAB);
    expect(fetchMock).toHaveBeenCalledWith('/api/permission-vocab');
  });

  it('returns null when the response is not ok (HTTP failure)', async () => {
    stubFetch(() => jsonNotOk(503));
    await expect(fetchPermissionVocab()).resolves.toBe(null);
  });

  it('returns null when the fetch THROWS (network failure)', async () => {
    stubFetch(() => {
      throw new Error('network down');
    });
    await expect(fetchPermissionVocab()).resolves.toBe(null);
  });

  it('returns null for a non-object body (array / scalar)', async () => {
    stubFetch(() => jsonOk([SERVED_VOCAB]));
    await expect(fetchPermissionVocab()).resolves.toBe(null);
    stubFetch(() => jsonOk('git'));
    await expect(fetchPermissionVocab()).resolves.toBe(null);
  });

  it('passes the endpoint {} failure return through — the reader calls it UNAVAILABLE', async () => {
    stubFetch(() => jsonOk({}));
    const vocab = await fetchPermissionVocab();
    expect(vocab).toEqual({});
    expect(isVocabAvailable(vocab)).toBe(false);
  });
});

// ==========================================================================
// hydratePermissionVocab — fetch -> slice, end to end
// ==========================================================================
describe('hydratePermissionVocab', () => {
  it('fills the slice from the endpoint, and the readers then see the served vocab', async () => {
    stubFetch(() => jsonOk(SERVED_VOCAB));
    await hydratePermissionVocab();

    const vocab = useStore.getState().permissionVocab;
    expect(vocab).toEqual(SERVED_VOCAB);
    expect(isVocabAvailable(vocab)).toBe(true);

    // served display order, never sorted
    expect(entriesFor(vocab, 'git').map((e) => e.name)).toEqual([
      'read',
      'commit_on_feature_branches',
      'commit_all_branches',
      'push',
    ]);
    expect(policiesFor(vocab, 'git')).toEqual(['deny', 'ask', 'allow']);

    // the display_only ROW: resource-level flag, empty entries/policies
    expect(isDisplayOnly(vocab, 'tty')).toBe(true);
    expect(entriesFor(vocab, 'tty')).toEqual([]);
    expect(policiesFor(vocab, 'tty')).toEqual([]);
    expect(editingDisabledReason(vocab, 'tty')).toBe(RESOURCE_DISPLAY_ONLY);

    // a real grain resource is editable
    expect(editingDisabledReason(vocab, 'filesystem')).toBe(null);
  });

  it('leaves the slice {} when the endpoint answers {} (backend ENTRY_VOCAB import failed)', async () => {
    stubFetch(() => jsonOk({}));
    await hydratePermissionVocab();

    expect(useStore.getState().permissionVocab).toEqual({});
    expect(isVocabAvailable(useStore.getState().permissionVocab)).toBe(false);
    expect(editingDisabledReason(useStore.getState().permissionVocab, 'git')).toBe(VOCAB_UNAVAILABLE);
  });

  it('leaves the slice {} when the fetch fails (HTTP error)', async () => {
    stubFetch(() => jsonNotOk(500));
    await hydratePermissionVocab();

    expect(useStore.getState().permissionVocab).toEqual({});
    expect(isVocabAvailable(useStore.getState().permissionVocab)).toBe(false);
  });

  it('leaves the slice {} when the fetch throws (network failure)', async () => {
    stubFetch(() => {
      throw new Error('network down');
    });
    await hydratePermissionVocab();

    expect(useStore.getState().permissionVocab).toEqual({});
    expect(isVocabAvailable(useStore.getState().permissionVocab)).toBe(false);
    expect(entriesFor(useStore.getState().permissionVocab, 'git')).toEqual([]);
  });

  it('replaces a previously hydrated vocab with the newly served one (no merge)', async () => {
    stubFetch(() => jsonOk(SERVED_VOCAB));
    await hydratePermissionVocab();
    expect(entriesFor(useStore.getState().permissionVocab, 'git')).toHaveLength(4);

    stubFetch(() => jsonOk({ ci: { entries: [{ name: 'read', label: 'read CI runs', ask_meaningful: true, display_only: false }], policies: ['deny', 'ask', 'allow'], display_only: false } }));
    await hydratePermissionVocab();

    expect(Object.keys(useStore.getState().permissionVocab)).toEqual(['ci']);
    expect(entriesFor(useStore.getState().permissionVocab, 'git')).toEqual([]);
  });
});
