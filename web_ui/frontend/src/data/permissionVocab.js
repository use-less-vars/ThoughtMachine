// ── Shared canonical permission vocabulary (frontend mirror) ────────────────
// Single source of truth for the permission values/order/pill styling that the
// UI displays. Mirrors the backend session permission vocabulary
// (thoughtmachine/security.py PERMISSION_SCHEMA / SessionPermissions —
//  and security/security_gate.py _LEVEL_MAP).
// Consumers: SessionSidebar (effective-permission words), SessionWorkspaceTab and
// WorkerManagementPanel (effective-permission pills), and the transcript's
// permissions-changed notice (chat/PermissionsNotice.jsx). ConfigPanel imports
// ONLY the deny-axis/entry-map helpers from this module (isEntryMap,
// entryMapSummary, isVocabAvailable - imported by ConfigPanel.jsx). Its
// per-entry editor ROWS are NOT a local list: the row set, the row ORDER and
// every per-entry label/policy come from the SERVED vocabulary
// (GET /api/permission-vocab, shaped into rows by ConfigPanel.jsx
// permissionEntryRows), and the serialized grant values are per-ENTRY policy
// maps. ConfigPanel.jsx still keeps its own normalizeSessionPermissions() copy,
// and the LEVEL table below stays a mirror for legacy SCALAR grants - neither
// is the owner of which resources exist.

// The LEVEL vocabulary mirror (legacy SCALAR grants only): the resource keys a
// legacy scalar session grant may store, with the level tokens each accepts -
// git, filesystem, container, network, mcp, host_bash, ci, credential, visual
// (mirrors the backend session-permission store). It is NOT the owner of which
// resources exist: the Permissions tab's row set and order come from the SERVED
// vocabulary (GET /api/permission-vocab, via ConfigPanel.jsx
// permissionEntryRows), and a grant the gate serves is a per-ENTRY policy map,
// not a level. Legacy frontend resources (system, execution) and gate grains
// (git_read, git_write) are NOT session resources.
export const SESSION_RESOURCE_VOCAB = {
  git: ['banned', 'ask', 'read', 'write', 'write_on_feature_branch'],
  filesystem: ['banned', 'read', 'write'],
  container: [true, false], // booleans, not strings
  network: ['banned', 'ask', 'write', 'outbound'],
  mcp: ['banned', 'connect', 'full'],
  host_bash: ['banned', 'ask', 'allow'],
  // The ninth grain the gate emits. Same two levels as the backend catalog:
  // security/resource_catalog.py RESOURCE_CATALOG['ci'] == ['banned', 'read']
  // (and the ceiling whitelist WORKSPACE_CEILING_VOCAB['ci']).
  ci: ['banned', 'read'],
  // credential:'read' is in the backend catalog
  // (security/resource_catalog.py RESOURCE_CATALOG['credential']) but is
  // consulted NOWHERE: only credential:use is, at
  // agent/core/tool_executor.py:1024. The frontend mirror therefore does NOT
  // advertise it; Main Agent's backend catalog deletion makes the two agree.
  credential: ['banned', 'use'],
  visual: ['banned', 'ask', 'view'],
};

// ── The RANK fact is SERVED, never a client table ───────────────────────────
// GET /api/permission-vocab publishes {"resources": {...}, "ranks": {...}},
// where `ranks` IS security/resource_catalog.py GRANT_LEVEL_RANKS -- the ONE
// computation.  This module keeps NO rank table: a hand-copied mirror drifts
// silently (the table that lived here was missing the server's `allow: 4.0`),
// so the payload is SPLIT at the ONE normalisation point and every rank lookup
// goes through permissionRank(), which answers `null` -- an EXPLICIT UNKNOWN,
// never a default rank -- for an unavailable payload or a value the served
// ranks do not name.
//
// A FLAT payload (no "resources" key) is read as a resources map with NO
// ranks: that is what an unavailable / pre-ranks server answers, and it must
// not be mistaken for a resource called "resources".
export function normalizePermissionVocab(payload) {
  const obj = payload && typeof payload === 'object' && !Array.isArray(payload) ? payload : null;
  if (!obj) return { resources: {}, ranks: {} };
  const nested = obj.resources && typeof obj.resources === 'object' && !Array.isArray(obj.resources);
  const resources = nested ? obj.resources : obj;
  const rawRanks = nested ? obj.ranks : null;
  const ranks = {};
  if (rawRanks && typeof rawRanks === 'object' && !Array.isArray(rawRanks)) {
    for (const [key, value] of Object.entries(rawRanks)) {
      if (typeof value === 'number' && Number.isFinite(value)) ranks[key] = value;
    }
  }
  return { resources, ranks };
}

// The rank of ONE permission value, from the SERVED ranks: a finite number, or
// `null` when the value is unnamed (explicit unknown -- never 0, which is the
// rank of `banned` and would be a silent deny).
export function permissionRank(ranks, value) {
  if (!ranks || typeof ranks !== 'object') return null;
  const rank = ranks[String(value)];
  return typeof rank === 'number' && Number.isFinite(rank) ? rank : null;
}

// ── Catppuccin permission-pill map (previously duplicated in consumers) ─────
// A denied grain's pill therefore reads 'Disabled', not 'Banned': the label is
// DERIVED from effectivePermissionLabel below, the same word the effective
// column prints (one vocabulary for state and pill alike).
export const PILL_COLORS = {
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
  banned: { bg: '#f38ba8', fg: '#1e1e2e', label: effectivePermissionLabel('banned') },
  true: { bg: '#a6e3a1', fg: '#1e1e2e', label: 'Enabled' },
  false: { bg: '#f38ba8', fg: '#1e1e2e', label: 'Disabled' },
};

// Consumers call getPill(value); the lookup key is String(value) so boolean
// container values ('true'/'false') resolve to their map entries.
//
// getPill answers for ONE token, and stays for every caller still holding a
// legacy scalar. An ENTRY MAP is not a token: String(map) is '[object Object]'
// -- the very pill text this module used to produce. A map is never
// stringified here (its honest read is the entry summary); its honest PILLS
// come from permissionPills() below.
const PILL_FALLBACK_TONE = { bg: '#6c7086', fg: '#cdd6f4' };

function scalarPill(value) {
  const normalizedKey =
    value && typeof value === 'object' ? (entryMapSummary(value) || '') : String(value);
  const entry = PILL_COLORS[normalizedKey];
  return {
    key: normalizedKey,
    value: normalizedKey,
    label: entry ? entry.label : normalizedKey,
    tone: entry ? { bg: entry.bg, fg: entry.fg } : PILL_FALLBACK_TONE,
  };
}

export function getPill(key) {
  const pill = scalarPill(key);
  return { bg: pill.tone.bg, fg: pill.tone.fg, label: pill.label };
}

// ── One pill per ENTRY (the entry-map axis) ──────────────────────────────
// The single expansion both pill renderers use. A LEGACY scalar yields exactly
// the ONE pill getPill already returned, so an existing render does not
// change; an ENTRY MAP yields one pill PER SERVED ENTRY, in the order the
// SERVED vocabulary names them, then any stored entry the vocabulary does not
// name (in stored order) -- nothing stored is dropped, and an unserved entry
// keeps its raw name as its label.
//
// The map is COMPLETED first (completeEntryMap): an entry the stored grant does
// NOT name is DENY at the gate, so it renders as `<label>: deny` rather than
// being left out ("unset" would misstate the gate). The completion is DISPLAY
// ONLY -- the stored map is never rewritten, so dirty-compare and the PUT key
// subset still see exactly what is stored. When the served entry list is
// unavailable completeEntryMap returns the map unchanged and only the stored
// entries appear.
// Each pill is { key, value, label, tone }: `key` the entry name (or the
// scalar token), `value` the policy token, `label` the visible word, `tone`
// the { bg, fg } pair from PILL_COLORS.
const POLICY_TONES = {
  allow: PILL_COLORS.allow,
  ask: PILL_COLORS.ask,
  deny: PILL_COLORS.banned,
};

export function permissionPills(value, vocab, resource) {
  if (!isEntryMap(value)) return [scalarPill(value)];
  // Absent = deny: complete the DISPLAY map with the served entry names so an
  // entry the stored grant does not name still gets its `deny` pill. The
  // stored map itself is untouched.
  const served = entriesFor(vocab, resource).map((entry) => entry && entry.name);
  const completed = completeEntryMap(value, served);
  const order = [];
  served.forEach((entry) => {
    if (typeof entry !== 'string' || !entry) return;
    if (order.indexOf(entry) === -1) order.push(entry);
  });
  Object.keys(completed).forEach((entry) => {
    if (order.indexOf(entry) === -1) order.push(entry);
  });
  return order.map((entry) => {
    const policy = String(completed[entry]);
    const tone = POLICY_TONES[policy] || PILL_FALLBACK_TONE;
    return {
      key: entry,
      value: policy,
      label: `${entryLabel(vocab, resource, entry)}: ${policy}`,
      tone: { bg: tone.bg, fg: tone.fg },
    };
  });
}

// ── One word per state (the effective column) ───────────────────────────────
// PILL_COLORS keys above are TOKENS, not states: 'banned' is a level a ceiling
// or a grant may name. It is still a TOKEN, not a state, but its pill label is
// DERIVED from effectivePermissionLabel below, so it reads 'Disabled' -- the
// same word the boolean axis uses for the same denial. An *effective*
// value is an OUTCOME instead -- the question "what does the agent actually
// have?" -- and it has exactly two answers plus "unknown".
//
// The gate spells that denial two ways for the same state: 'banned' on a LEVEL
// axis (git, network, filesystem, mcp, host_bash, credential, visual) and a
// literal boolean `false` on the boolean axis (container). Same state, so same
// word -- otherwise the same denial prints 'Banned' or 'Disabled' depending on
// which axis it happened to land on.
export function effectivePermissionLabel(value) {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'boolean') return value ? 'Enabled' : 'Disabled';
  // An ENTRY MAP carries no single word: it holds one policy PER ENTRY. Print
  // the entries it names together with their policies (the honest read) rather
  // than String()ing the map into '[object Object]', which states nothing.
  const summary = entryMapSummary(value);
  if (summary) return summary;
  const token = String(value);
  // A level-axis denial is the same state as a boolean-axis denial.
  return token.toLowerCase() === 'banned' ? 'Disabled' : token;
}

// ── The policy axis (a second, independent axis) ───────────────────
// A session grain's stored value is EITHER a legacy level scalar (a string
// like 'write'/'banned', or a boolean for container) OR the two-axis object
// { level, policy }. The LEVEL says how much the grain would allow; the
// POLICY says how that authority is exercised: 'allow', 'ask' (an extra
// interactive prompt on top of the level) or 'deny' (hard-blocked whatever
// the level says). This mirrors security/permission_axis.py, where
// from_wire() accepts both shapes and to_wire() re-serialises ONLY
// policy='allow' to the flat scalar: a policy='ask' pair therefore arrives
// NESTED from the stored sidecar exactly as a 'deny' pair does. Deny stays
// the one policy isDeniedValue() answers for: an 'ask' grain still carries
// its level, gated, so only 'deny' is a hard block.
export const DENY_POLICY = 'deny';

export function isDeniedValue(value) {
  return !!value && typeof value === 'object' && value.policy === DENY_POLICY;
}

// The level a grain carries, whether it arrived as a scalar or wrapped in a
// two-axis object ({ level, policy } — ANY policy, 'ask' as well as 'deny').
// Callers that need a <select> value use this, never the raw: String() on an
// unwrapped object yields '[object Object]', which matches no <option>.
// An ENTRY MAP has no level at all (it holds one policy per entry) and there
// is no <option> that could represent it, so it answers `undefined` here and
// callers fall back to their own default -- never '[object Object]'.
export function grainLevel(value) {
  if (isEntryMap(value)) return undefined;
  return value && typeof value === 'object' && 'level' in value ? value.level : value;
}

// Build the value that is stored / PUT for a grain: the legacy scalar while
// the deny toggle is off (so an unchanged panel keeps sending the same wire
// shape it always did), the two-axis object only when it is on.
export function serializeGrain(level, denied) {
  return denied ? { level, policy: DENY_POLICY } : level;
}

// ── The ENTRY-MAP axis (one policy per entry) ────────────────────────
// The security gate now serves a grain as an ENTRY MAP: a dict of
// entry -> policy, e.g. filesystem { read: 'allow', write: 'deny' } or git
// { read, commit_on_feature_branches, commit_all_branches, push }. It is a
// THIRD shape, distinct from BOTH earlier ones:
//   - a legacy level scalar / boolean   ('read', 'banned', true)
//   - a two-axis pair                   ({ level, policy })  -- has a `level`
//   - an entry map                      ({ read: 'allow', write: 'deny' })
// The pair is recognised by reference to level/policy; the entry map by its
// values ALL being policies from ENTRY_POLICIES (mirrors
// security/resource_catalog.py ENTRY_POLICIES).
export const ENTRY_POLICIES = ['deny', 'ask', 'allow'];

// True only for an entry map. A two-axis pair is NOT one (it has a `level` or
// a `policy` key), and neither is an empty object.
export function isEntryMap(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
  if ('level' in value || 'policy' in value) return false;
  const entries = Object.entries(value);
  return entries.length > 0 && entries.every(([, policy]) => ENTRY_POLICIES.includes(policy));
}

// The honest read of an entry map: every entry it names with its policy, in
// the order the map was served ('read: allow, write: deny'). Returns null for
// every other shape so callers can fall back to their own formatting.
export function entryMapSummary(value) {
  if (!isEntryMap(value)) return null;
  return Object.entries(value).map(([entry, policy]) => `${entry}: ${policy}`).join(', ');
}

// ── Completing a SPARSE entry map to the resource's FULL entry set ─────────
// A stored grant is SPARSE: the sidecar carries only the entries the operator
// named, and an ABSENT entry is DENY at the gate (absent = deny).  Printing
// only the named entries therefore UNDER-REPORTS the grant — a fresh session's
// filesystem {read: 'allow'} reads 'read: allow' while the gate also blocks
// `write`.  The display completes the map over the resource's entry list, which
// is SERVED by GET /api/permission-vocab (owner: security/resource_catalog.py
// ENTRY_VOCAB — never a second copy of the vocabulary here), and every absent
// entry is filled with DENY_POLICY.
//
// `entries` is the served entry-name list, or null/[] when the vocabulary has
// not loaded (or its fetch failed).  Then the map is returned UNCHANGED: the
// entries the payload carries and NO invented 'deny' rows.  That is an
// OMISSION, not a claim — without the served list we do not know WHICH entries
// the resource has, and inventing `deny` rows would state the policy of
// entries we cannot name.
// An entry the map carries that the vocabulary does not name is KEPT (last), so
// a stale grant is never silently hidden by a short vocabulary.
export function completeEntryMap(value, entries) {
  if (!isEntryMap(value)) return value;
  if (!Array.isArray(entries) || entries.length === 0) return value;
  const completed = {};
  for (const entry of entries) {
    if (typeof entry !== 'string' || !entry) continue;
    completed[entry] = Object.prototype.hasOwnProperty.call(value, entry)
      ? value[entry]
      : DENY_POLICY;
  }
  for (const [entry, policy] of Object.entries(value)) {
    if (!Object.prototype.hasOwnProperty.call(completed, entry)) completed[entry] = policy;
  }
  return completed;
}

// ── The SERVED vocabulary (GET /api/permission-vocab) ─────────────────────
// Everything above this line is the frontend's own mirror of the gate's
// vocabulary. The helpers below are NOT a mirror: they are pure READERS of the
// vocabulary the backend serves (web_ui/backend/server.py "/api/permission-vocab",
// owned by security/resource_catalog.py ENTRY_VOCAB / ENTRY_POLICIES). They
// never fall back to a hardcoded table -- a resource or entry the served
// object does not name yields an EMPTY/PLAIN value, never an invented one, so
// the UI can tell "the backend did not tell us" from "this resource has no
// entries" (see isVocabAvailable / editingDisabledReason below).
//
// The served shape is keyed by resource name:
//   { "<resource>": { "entries": [{ "name", "label", "ask_meaningful",
//     "display_only" /* constant false -- do NOT branch on it */ }],
//     "policies": ["deny", "ask", "allow"], "display_only": bool } }
// `display_only` is a RESOURCE-level fact: true for a resource the backend
// ENTRY_VOCAB declares no grain for (tty, jtag), which arrives with entries []
// and policies [].
//
// The endpoint returns {} when the backend's ENTRY_VOCAB import fails, so an
// EMPTY object is UNAVAILABLE, not "no permissions": see isVocabAvailable().

// The resource row of the served vocab, or null when the vocab does not name
// it (or is not an object at all).
function servedResourceRow(vocab, resource) {
  if (!vocab || typeof vocab !== 'object' || Array.isArray(vocab)) return null;
  if (typeof resource !== 'string' || !resource) return null;
  if (!Object.prototype.hasOwnProperty.call(vocab, resource)) return null;
  const row = vocab[resource];
  return row && typeof row === 'object' && !Array.isArray(row) ? row : null;
}

// True when the served vocab actually arrived. {} (the endpoint's documented
// failure return) and any non-object are UNAVAILABLE -- fail-closed.
export function isVocabAvailable(vocab) {
  if (!vocab || typeof vocab !== 'object' || Array.isArray(vocab)) return false;
  return Object.values(vocab).some((row) => row && typeof row === 'object' && !Array.isArray(row));
}

// True when the served vocab names this resource at all. An available vocab
// that does not name it is NOT the same fact as an unavailable vocab.
export function resourceInVocab(vocab, resource) {
  return servedResourceRow(vocab, resource) !== null;
}

// The served entries of a resource, in the EXACT order the backend served
// them (the backend owns display order; this never sorts). [] when the vocab
// is unavailable, does not name the resource, or the resource carries no
// entries (tty/jtag).
export function entriesFor(vocab, resource) {
  const row = servedResourceRow(vocab, resource);
  if (!row || !Array.isArray(row.entries)) return [];
  return row.entries.filter((entry) => entry && typeof entry === 'object');
}

// The served policy token list of a resource. [] when unavailable / unnamed /
// display-only -- never a locally invented ['deny','ask','allow'].
export function policiesFor(vocab, resource) {
  const row = servedResourceRow(vocab, resource);
  if (!row || !Array.isArray(row.policies)) return [];
  return row.policies.slice();
}

// The RESOURCE-level display_only flag (tty, jtag). The per-entry
// display_only field the endpoint sends is a constant false and is never read.
export function isDisplayOnly(vocab, resource) {
  const row = servedResourceRow(vocab, resource);
  return !!(row && row.display_only === true);
}

// The entry NAME this argument refers to: a bare string, or an entry row as
// served ({ name, label, ... }). '' when neither yields a name.
function entryName(entry) {
  if (typeof entry === 'string') return entry;
  if (entry && typeof entry === 'object' && typeof entry.name === 'string') return entry.name;
  return '';
}

// The served entry row for (resource, entry), or null when the vocab does not
// name it.
export function servedEntry(vocab, resource, entry) {
  const name = entryName(entry);
  if (!name) return null;
  return entriesFor(vocab, resource).find((row) => row.name === name) || null;
}

// The served LABEL of an entry. Falls back to the entry name itself when the
// vocab does not name the resource/entry or serves a blank label -- and is
// never `undefined` ('' only when no name was supplied at all).
export function entryLabel(vocab, resource, entry) {
  const name = entryName(entry);
  const row = servedEntry(vocab, resource, entry);
  const served = row && typeof row.label === 'string' ? row.label.trim() : '';
  return served || name;
}

// The served `ask_meaningful` hint of an entry (whether an "ask" policy means
// anything for it). false when the vocab does not name it -- fail-closed.
export function askMeaningful(vocab, resource, entry) {
  const row = servedEntry(vocab, resource, entry);
  return !!(row && row.ask_meaningful === true);
}

// ── Why the per-entry editor must stay disabled ────────────────────────────
// One stable, testable token per reason, so a caller can both disable editing
// and say WHY. Nothing here is inferred from a local table.
export const VOCAB_UNAVAILABLE = 'vocab-unavailable';
export const RESOURCE_NOT_IN_VOCAB = 'resource-not-in-vocab';
export const RESOURCE_DISPLAY_ONLY = 'display-only';
export const RESOURCE_NO_ENTRIES = 'no-entries';

// null when (vocab, resource) can be edited from the served vocabulary;
// otherwise one of the four tokens above. 'vocab-unavailable' (the backend did
// not answer) is deliberately distinct from 'resource-not-in-vocab' /
// 'display-only' / 'no-entries' (the backend answered and this resource has no
// entries) -- callers must be able to tell those two apart.
export function editingDisabledReason(vocab, resource) {
  if (!isVocabAvailable(vocab)) return VOCAB_UNAVAILABLE;
  const row = servedResourceRow(vocab, resource);
  if (!row) return RESOURCE_NOT_IN_VOCAB;
  if (row.display_only === true) return RESOURCE_DISPLAY_ONLY;
  if (entriesFor(vocab, resource).length === 0) return RESOURCE_NO_ENTRIES;
  return null;
}

// The boolean half of the above.
export function canEditEntries(vocab, resource) {
  return editingDisabledReason(vocab, resource) === null;
}
