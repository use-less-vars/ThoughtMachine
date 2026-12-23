/*
 * permissionVocabServed.test.js — the SERVED-vocab readers
 * (GET /api/permission-vocab, web_ui/backend/server.py:5068).
 *
 * The fixture below is the REAL served shape, verbatim as the endpoint builds
 * it from security/resource_catalog.py ENTRY_VOCAB / ENTRY_POLICIES: an object
 * keyed by resource name, in catalog order, each row
 *   { entries: [{ name, label, ask_meaningful, display_only: false }],
 *     policies: ['deny','ask','allow'], display_only: bool }
 * with display_only TRUE (and entries/policies EMPTY) for a resource ENTRY_VOCAB
 * declares no grain for (tty, jtag).
 *
 * These readers are pure: they never sort, never invent an entry/label/policy
 * and never read a hardcoded table.  {} (the endpoint's documented failure
 * return) is UNAVAILABLE, which is a DIFFERENT fact from "this resource has no
 * entries".
 */

import { describe, it, expect } from 'vitest';
import {
  isVocabAvailable,
  resourceInVocab,
  entriesFor,
  policiesFor,
  isDisplayOnly,
  servedEntry,
  entryLabel,
  askMeaningful,
  editingDisabledReason,
  canEditEntries,
  VOCAB_UNAVAILABLE,
  RESOURCE_NOT_IN_VOCAB,
  RESOURCE_DISPLAY_ONLY,
  RESOURCE_NO_ENTRIES,
} from '../permissionVocab';

const ALLOW_ALL = ['deny', 'ask', 'allow'];

const entry = (name, label, askMeaningful) => ({
  name,
  label,
  ask_meaningful: askMeaningful,
  display_only: false,
});

const grain = (entries) => ({ entries, policies: [...ALLOW_ALL], display_only: false });

// Real served shape, real labels from security/resource_catalog.py ENTRY_VOCAB.
const SERVED = {
  git: grain([
    entry('read', 'read the repository (status, diff, log)', true),
    entry('commit_on_feature_branches', 'commit on a feature branch', true),
    entry('commit_all_branches', 'commit on any branch, protected ones included', true),
    entry('push', 'push to a remote', true),
  ]),
  filesystem: grain([entry('read', 'read files', true), entry('write', 'write files', true)]),
  container: grain([entry('use', 'spawn and control containers', false)]),
  mcp: grain([entry('connect', 'connect to an MCP server', true), entry('call', 'call an MCP tool', true)]),
  host_bash: grain([entry('use', 'run a shell command on the host', false)]),
  // A resource ENTRY_VOCAB declares NO grain for: it still arrives, with empty
  // entries/policies and display_only: true.
  tty: { entries: [], policies: [], display_only: true },
  jtag: { entries: [], policies: [], display_only: true },
};

describe('isVocabAvailable — {} is UNAVAILABLE, not "no permissions"', () => {
  it('reports the served vocab as available', () => {
    expect(isVocabAvailable(SERVED)).toBe(true);
  });

  it('reports the endpoint failure return {} as UNAVAILABLE (fail-closed)', () => {
    expect(isVocabAvailable({})).toBe(false);
  });

  it('reports non-objects as UNAVAILABLE', () => {
    expect(isVocabAvailable(null)).toBe(false);
    expect(isVocabAvailable(undefined)).toBe(false);
    expect(isVocabAvailable([{ entries: [] }])).toBe(false);
    expect(isVocabAvailable('git')).toBe(false);
  });

  it('does not count a resource row that is not an object', () => {
    expect(isVocabAvailable({ git: null })).toBe(false);
  });
});

describe('resourceInVocab — an available vocab that does not name a resource', () => {
  it('names served resources, including a display-only one', () => {
    expect(resourceInVocab(SERVED, 'git')).toBe(true);
    expect(resourceInVocab(SERVED, 'tty')).toBe(true);
  });

  it('is false for a resource the vocab does not name, and for an unavailable vocab', () => {
    expect(resourceInVocab(SERVED, 'docker')).toBe(false);
    expect(resourceInVocab({}, 'git')).toBe(false);
    expect(resourceInVocab(null, 'git')).toBe(false);
  });

  it('is false for a resource named on Object.prototype', () => {
    expect(resourceInVocab(SERVED, 'toString')).toBe(false);
    expect(resourceInVocab(SERVED, '__proto__')).toBe(false);
  });
});

describe('entriesFor — served display order, never sorted', () => {
  it('returns the entries in exactly the served order', () => {
    const names = entriesFor(SERVED, 'git').map((e) => e.name);
    expect(names).toEqual(['read', 'commit_on_feature_branches', 'commit_all_branches', 'push']);
    // Explicitly NOT alphabetical: 'commit_all_branches' sorts before
    // 'commit_on_feature_branches', and the served order is the display order.
    expect(names).not.toEqual([...names].sort());
  });

  it('returns the served entry rows themselves, not copies invented from a local table', () => {
    const rows = entriesFor(SERVED, 'filesystem');
    expect(rows).toEqual(SERVED.filesystem.entries);
    expect(rows[0]).toBe(SERVED.filesystem.entries[0]);
    expect(rows[1]).toBe(SERVED.filesystem.entries[1]);
  });

  it('returns [] for a display-only resource (tty / jtag)', () => {
    expect(entriesFor(SERVED, 'tty')).toEqual([]);
    expect(entriesFor(SERVED, 'jtag')).toEqual([]);
  });

  it('returns [] for a resource the vocab does not name', () => {
    expect(entriesFor(SERVED, 'docker')).toEqual([]);
    expect(entriesFor(SERVED, 'git_read')).toEqual([]);
  });

  it('returns [] when the vocab is UNAVAILABLE ({} / null)', () => {
    expect(entriesFor({}, 'git')).toEqual([]);
    expect(entriesFor(null, 'git')).toEqual([]);
    expect(entriesFor(undefined, 'git')).toEqual([]);
  });
});

describe('policiesFor — the served policy tokens only', () => {
  it('returns the served token list', () => {
    expect(policiesFor(SERVED, 'git')).toEqual(['deny', 'ask', 'allow']);
  });

  it('returns [] for a display-only resource, an unknown resource and an unavailable vocab (never a local default)', () => {
    expect(policiesFor(SERVED, 'tty')).toEqual([]);
    expect(policiesFor(SERVED, 'docker')).toEqual([]);
    expect(policiesFor({}, 'git')).toEqual([]);
  });

  it('does not hand out the served array itself (a caller cannot mutate the store slice)', () => {
    const served = { git: { entries: [], policies: ['deny', 'ask', 'allow'], display_only: false } };
    const tokens = policiesFor(served, 'git');
    tokens.push('allow');
    expect(served.git.policies).toEqual(['deny', 'ask', 'allow']);
  });
});

describe('isDisplayOnly — the RESOURCE-level flag', () => {
  it('is true for tty and jtag', () => {
    expect(isDisplayOnly(SERVED, 'tty')).toBe(true);
    expect(isDisplayOnly(SERVED, 'jtag')).toBe(true);
  });

  it('is false for a resource that carries grains, and for an unknown resource', () => {
    expect(isDisplayOnly(SERVED, 'git')).toBe(false);
    expect(isDisplayOnly(SERVED, 'docker')).toBe(false);
  });

  it('is false when the vocab is UNAVAILABLE', () => {
    expect(isDisplayOnly({}, 'tty')).toBe(false);
  });
});

describe('entryLabel — served label, entry-name fallback, never undefined', () => {
  it('returns the served label for a served entry', () => {
    expect(entryLabel(SERVED, 'git', 'read')).toBe('read the repository (status, diff, log)');
    expect(entryLabel(SERVED, 'host_bash', 'use')).toBe('run a shell command on the host');
  });

  it('accepts an entry ROW as well as an entry NAME', () => {
    expect(entryLabel(SERVED, 'filesystem', SERVED.filesystem.entries[1])).toBe('write files');
  });

  it('falls back to the entry NAME for an entry the vocab does not name', () => {
    expect(entryLabel(SERVED, 'git', 'force_push')).toBe('force_push');
    expect(entryLabel({}, 'git', 'read')).toBe('read');
  });

  it('falls back to the entry NAME for a resource the vocab does not name', () => {
    expect(entryLabel(SERVED, 'docker', 'run')).toBe('run');
    expect(entryLabel(SERVED, 'tty', 'read')).toBe('read');
  });

  it('falls back to the entry NAME when the served label is blank', () => {
    const blank = { git: { entries: [{ name: 'read', label: '', ask_meaningful: true, display_only: false }], policies: [...ALLOW_ALL], display_only: false } };
    expect(entryLabel(blank, 'git', 'read')).toBe('read');
    const spaced = { git: { entries: [{ name: 'read', label: '   ', ask_meaningful: true, display_only: false }], policies: [...ALLOW_ALL], display_only: false } };
    expect(entryLabel(spaced, 'git', 'read')).toBe('read');
  });

  it('is never undefined, even with no usable entry argument', () => {
    expect(entryLabel(SERVED, 'git', undefined)).toBe('');
    expect(entryLabel(SERVED, undefined, 'read')).toBe('read');
    expect(entryLabel(undefined, undefined, undefined)).toBe('');
    expect(entryLabel(SERVED, 'git', {})).toBe('');
  });
});

describe('askMeaningful — the served hint, false unless served true', () => {
  it('reads the served hint per entry', () => {
    expect(askMeaningful(SERVED, 'git', 'read')).toBe(true);
    expect(askMeaningful(SERVED, 'container', 'use')).toBe(false);
    expect(askMeaningful(SERVED, 'host_bash', 'use')).toBe(false);
  });

  it('is false for an entry / resource the vocab does not name, and for an unavailable vocab', () => {
    expect(askMeaningful(SERVED, 'git', 'force_push')).toBe(false);
    expect(askMeaningful(SERVED, 'docker', 'run')).toBe(false);
    expect(askMeaningful(SERVED, 'tty', 'read')).toBe(false);
    expect(askMeaningful({}, 'git', 'read')).toBe(false);
  });

  it('accepts an entry row as well as an entry name', () => {
    expect(askMeaningful(SERVED, 'mcp', SERVED.mcp.entries[0])).toBe(true);
  });

  it('does not manufacture a hint from a local table for a served entry', () => {
    const served = { ci: { entries: [{ name: 'read', label: 'read CI runs', display_only: false }], policies: [...ALLOW_ALL], display_only: false } };
    expect(askMeaningful(served, 'ci', 'read')).toBe(false);
  });
});

describe('editingDisabledReason / canEditEntries — fail-closed, and the two failures stay distinct', () => {
  it('allows editing a served grain resource', () => {
    expect(editingDisabledReason(SERVED, 'git')).toBe(null);
    expect(canEditEntries(SERVED, 'git')).toBe(true);
    expect(canEditEntries(SERVED, 'filesystem')).toBe(true);
  });

  it('reports VOCAB_UNAVAILABLE when the endpoint answered {} (the backend failure return)', () => {
    expect(editingDisabledReason({}, 'git')).toBe(VOCAB_UNAVAILABLE);
    expect(canEditEntries({}, 'git')).toBe(false);
    // ...and that is NOT the same as "this resource has no entries".
    expect(VOCAB_UNAVAILABLE).not.toBe(RESOURCE_NOT_IN_VOCAB);
    expect(VOCAB_UNAVAILABLE).not.toBe(RESOURCE_NO_ENTRIES);
    expect(VOCAB_UNAVAILABLE).not.toBe(RESOURCE_DISPLAY_ONLY);
  });

  it('reports VOCAB_UNAVAILABLE when the slice is still {} pre-hydration or the fetch failed', () => {
    expect(editingDisabledReason({}, 'tty')).toBe(VOCAB_UNAVAILABLE);
    expect(editingDisabledReason(null, 'git')).toBe(VOCAB_UNAVAILABLE);
    expect(editingDisabledReason(undefined, 'git')).toBe(VOCAB_UNAVAILABLE);
  });

  it('distinguishes a display-only resource from an unavailable vocab', () => {
    expect(editingDisabledReason(SERVED, 'tty')).toBe(RESOURCE_DISPLAY_ONLY);
    expect(canEditEntries(SERVED, 'tty')).toBe(false);
    expect(editingDisabledReason(SERVED, 'jtag')).toBe(RESOURCE_DISPLAY_ONLY);
  });

  it('distinguishes a resource the vocab does not name from an unavailable vocab', () => {
    expect(editingDisabledReason(SERVED, 'docker')).toBe(RESOURCE_NOT_IN_VOCAB);
    expect(canEditEntries(SERVED, 'docker')).toBe(false);
  });

  it('reports NO_ENTRIES for a served, non-display-only resource that carries no entries', () => {
    const empty = { git: { entries: [], policies: [...ALLOW_ALL], display_only: false } };
    expect(editingDisabledReason(empty, 'git')).toBe(RESOURCE_NO_ENTRIES);
    expect(canEditEntries(empty, 'git')).toBe(false);
  });
});

describe('servedEntry — the raw served row', () => {
  it('finds the row for a served entry', () => {
    expect(servedEntry(SERVED, 'mcp', 'call')).toBe(SERVED.mcp.entries[1]);
  });

  it('is null for anything the vocab does not name', () => {
    expect(servedEntry(SERVED, 'mcp', 'disconnect')).toBe(null);
    expect(servedEntry(SERVED, 'docker', 'use')).toBe(null);
    expect(servedEntry({}, 'mcp', 'call')).toBe(null);
    expect(servedEntry(SERVED, 'mcp', '')).toBe(null);
  });
});
