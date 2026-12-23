// ── Shared canonical permission vocabulary (frontend mirror) ────────────────
// Single source of truth for the permission values/order/pill styling that the
// UI displays. Mirrors the backend session permission vocabulary
// (thoughtmachine/security.py PERMISSION_SCHEMA / SessionPermissions —
//  and security/security_gate.py _LEVEL_MAP).
// Consumers: SessionSidebar (effective-permission words), SessionWorkspaceTab and
// WorkerManagementPanel (effective-permission pills), and the transcript's
// permissions-changed notice (chat/PermissionsNotice.jsx). ConfigPanel imports
// ONLY the deny-axis helpers from this module (isDeniedValue, grainLevel,
// serializeGrain - imported at ConfigPanel.jsx:9): it still keeps its OWN
// <option> sets (SESSION_PERMISSION_OPTION_ORDER) and its own
// normalizeSessionPermissions() copy, which are not read from here.

// Session resources are the ONLY keys a session may store / the ConfigPanel may
// PUT: git, filesystem, container, network, mcp, host_bash, ci, credential, visual
// (mirrors the backend session-permission store). Legacy frontend resources
// (system, execution) and gate grains (git_read, git_write) are NOT session
// resources.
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

export const PERMISSION_RANK_ORDER = {
  banned: 0,
  none: 1,
  ask: 2,
  read: 1,
  // visual view grant: ranks ABOVE ask (2) at 2.5, like the backend
  // security.resource_catalog.GRANT_LEVEL_RANKS table -- an ``ask`` session
  // value no longer satisfies a ``view`` requirement silently.
  view: 2.5,
  connect: 1,
  outbound: 3.5,
  write: 3,
  // Same write tier as the security-gate rank — not a separate level.
  write_on_feature_branch: 3,
  // credential value-injection grant: same tier as write.
  use: 3,
  full: 4,
};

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
export function getPill(key) {
  const normalizedKey = String(key);
  return PILL_COLORS[normalizedKey] || { bg: '#6c7086', fg: '#cdd6f4', label: normalizedKey };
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
