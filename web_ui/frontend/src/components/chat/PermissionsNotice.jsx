/* ── PermissionsNotice.jsx ──
 *
 * Body of the 'permissions_changed' system notice (metadata.kind).
 *
 * That notice is written for the MODEL, not for the operator: the backend
 * builds it with
 *     json.dumps(effective, sort_keys=True, separators=(',', ':'))
 * (web_ui.backend.session_routes._permissions_changed_text) so the agent reads
 * the exact effective grant set — compact, sorted, machine punctuation. The
 * frontend then printed that sentence verbatim, so the operator got a wall of
 * {"ci":"banned","container":true,...} in a pink bubble. The backend string is
 * deliberately NOT the thing to change (it is what the model reads, and its
 * shape is pinned byte-exactly by web_ui/backend/tests/test_permission_routes.py),
 * so the fix is display-only, here: keep the prose, render the map as chips.
 *
 * Degradation is deliberate: no trustworthy map → a single <p> with the text
 * exactly as received, i.e. today's rendering. It never throws and never
 * renders an empty bubble.
 */
import React from 'react'
import { getPill, effectivePermissionLabel, isEntryMap, isVocabAvailable, permissionPills } from '../../data/permissionVocab'
import { usePermissionVocab } from '../../store/useStore'

/* FALLBACK ONLY -- the canonical order used when the SERVED permission
 * vocabulary (GET /api/permission-vocab) is UNAVAILABLE: {} (the endpoint's own
 * failure return) or not fetched yet. When it IS available it owns the order
 * (see orderPermissionEntries below): the served grains in the order the
 * backend serves them, so a grain outside these nine (tty, jtag, any later
 * grain) still renders -- the same shape as permissionRows() in the store,
 * where PERMISSION_RESOURCE_NAMES is the equivalent fallback.
 *
 * The nine are the grains the security gate emits
 * (security/security_gate.py _merge_with_capabilities), led by the four an
 * operator reasons about first. A key the backend adds later is never dropped —
 * it sorts after these, alphabetically. */
export const CANONICAL_PERMISSION_ORDER = [
  'filesystem',
  'network',
  'git',
  'mcp',
  'host_bash',
  'container',
  'ci',
  'credential',
  'visual',
]

/* Operator-facing display names for those grains. `data-grain` and every other
 * programmatic handle keep the raw key (host_bash), because that is what the
 * backend speaks; only the VISIBLE text is prettified ('Host Bash'). MCP and CI
 * are initialisms, so they stay uppercase instead of Title Case. */
export const GRAIN_DISPLAY_NAMES = {
  filesystem: 'Filesystem',
  network: 'Network',
  git: 'Git',
  mcp: 'MCP',
  host_bash: 'Host Bash',
  container: 'Container',
  ci: 'CI',
  credential: 'Credential',
  visual: 'Visual',
}

/* A grain's display name: the curated name above, else de-underscored Title
 * Case ('some_new_grain' -> 'Some New Grain') so a grain the backend adds later
 * still reads as words instead of a snake_case identifier. */
export function grainLabel(grain) {
  const key = String(grain)
  if (GRAIN_DISPLAY_NAMES[key]) return GRAIN_DISPLAY_NAMES[key]
  return key
    .split('_')
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ')
}

function isNonEmptyMap(value) {
  return (
    !!value &&
    typeof value === 'object' &&
    !Array.isArray(value) &&
    Object.keys(value).length > 0
  )
}

/* The span of the embedded value map, or null when the text carries no braces.
 * First '{' to last '}' — the blob is the whole map, so a greedy span is the
 * map and nothing else. */
function locateBlob(text) {
  if (typeof text !== 'string') return null
  const start = text.indexOf('{')
  const end = text.lastIndexOf('}')
  return start !== -1 && end > start ? [start, end] : null
}

/* The value map plus where it came from, or null when there is none to trust.
 *
 *   (a) metadata.effective_permissions / metadata.permissions, when a future
 *       backend ships the map structurally — that beats anything parsed out of
 *       prose;
 *   (b) otherwise the first '{' … last '}' of the sentence, JSON.parse'd inside
 *       a try/catch (today's backend: the blob IS the map).
 *
 * A malformed blob (e.g. '{"a":') is caught and reported as "no map", never
 * thrown: the caller then falls back to the raw text. */
export function extractPermissionMap(text, metadata) {
  const meta = metadata && typeof metadata === 'object' ? metadata : {}
  const span = locateBlob(text)
  for (const candidate of [meta.effective_permissions, meta.permissions]) {
    if (isNonEmptyMap(candidate)) return { map: candidate, span }
  }
  if (!span) return null
  try {
    const parsed = JSON.parse(text.slice(span[0], span[1] + 1))
    if (isNonEmptyMap(parsed)) return { map: parsed, span }
  } catch (err) {
    /* Not a map we can render — fall through to the raw-text fallback. */
  }
  return null
}

/* The sentence with the value map removed. Called ONLY once a map has been
 * found, so these clean-ups never touch ordinary prose. Three things go, in
 * order: the blob itself (and the separators either side of it), the
 * 'Current permissions:' label the blob hung off — otherwise it dangles in
 * front of the next sentence — and the doubled period that removal leaves
 * behind. */
export function noticeSentence(text, span) {
  if (typeof text !== 'string') return ''
  const withoutBlob = span
    ? `${text.slice(0, span[0])} ${text.slice(span[1] + 1)}`
    : text
  return withoutBlob
    .replace(/\bcurrent permissions\b\s*:?/i, ' ')
    .replace(/\s+([.,;:!?])/g, '$1')
    .replace(/\.{2,}/g, '.')
    .replace(/\s{2,}/g, ' ')
    .trim()
}

/* The grain order in force: the SERVED vocabulary's own key order when it
 * arrived (filtered to plain-object rows -- the rule permissionRows() uses in
 * the store; display_only grains such as tty/jtag are NOT filtered out), else
 * the fallback nine above. */
function permissionGrainOrder(vocab) {
  if (!isVocabAvailable(vocab)) return CANONICAL_PERMISSION_ORDER
  return Object.keys(vocab).filter((grain) => {
    const row = vocab[grain]
    return row && typeof row === 'object' && !Array.isArray(row)
  })
}

/* Canonical order, then any unexpected key alphabetically. `vocab` is OPTIONAL:
 * with no vocabulary (or an unavailable one) this is byte-for-byte the legacy
 * behaviour -- the fallback nine, then extras alphabetically. */
export function orderPermissionEntries(map, vocab) {
  const canonical = permissionGrainOrder(vocab)
  const keys = Object.keys(map)
  const known = canonical.filter((grain) => keys.includes(grain))
  const extra = keys
    .filter((grain) => !canonical.includes(grain))
    .sort()
  return [...known, ...extra].map((grain) => [grain, map[grain]])
}

/* A boolean and a 'banned' level are OUTCOMES, not tokens, and the effective
 * vocabulary has exactly one word per state (permissionVocab
 * effectivePermissionLabel): a revoked grain reads 'Disabled', never the
 * ceiling/grant token 'Banned'. Every other level uses its pill's capitalised
 * label ('Write', 'Ask', 'Allowed', …). */
function chipLabel(value, pill) {
  const isOutcome =
    value === null ||
    value === undefined ||
    typeof value === 'boolean' ||
    String(value).toLowerCase() === 'banned'
  return isOutcome ? effectivePermissionLabel(value) : pill.label
}

/* The stored token a chip's `data-value` names. A token is a string, a number
 * or a boolean, and String() of each is that token. A two-axis pair
 * ({ level, policy }) is an OBJECT: String(pair) is the placeholder
 * '[object Object]', which names nothing and matches no assertion, so an
 * object contributes NO data-value at all (React omits an undefined
 * attribute). Saying nothing beats saying a placeholder. */
function chipDataValue(value) {
  if (value !== null && typeof value === 'object') return undefined
  return String(value)
}

/* Props: { text, metadata } — `text` is the notice body with the backend's
 * bracketed envelope already stripped by MessageBubble. */
export default function PermissionsNotice({ text, metadata }) {
  // The SERVED vocabulary names and orders an entry-map grant's entries; when
  // it is UNAVAILABLE ({}) an entry still renders under its raw stored name.
  const vocab = usePermissionVocab()
  const found = extractPermissionMap(text, metadata)

  /* No map we can trust: today's behaviour, byte-for-byte. A malformed blob
   * therefore still shows raw — acceptable, and far better than hiding the
   * notice or throwing inside the transcript. */
  if (!found) {
    return <p className="system-text">{text}</p>
  }

  const { map, span } = found
  const sentence = noticeSentence(text, span)
  const entries = orderPermissionEntries(map, vocab)

  return (
    <div className="permissions-notice">
      {sentence ? <p className="system-text">{sentence}</p> : null}
      <ul className="permission-chips" aria-label="Current permissions">
        {entries.map(([grain, value]) => {
          /* An ENTRY MAP holds one policy PER ENTRY: one chip cannot state it,
           * and String(map) is '[object Object]'. One chip per stored entry --
           * the served entry label (or the raw entry name when the vocab is
           * UNAVAILABLE) with the stored policy token, toned by that policy.
           * `data-grain` stays the resource key; `data-entry` names the entry. */
          if (isEntryMap(value)) {
            return permissionPills(value, vocab, grain).map((pill) => (
              <li
                key={`${grain}:${pill.key}`}
                className="permission-chip"
                data-grain={grain}
                data-entry={pill.key}
                data-value={pill.value}
                style={{ backgroundColor: pill.tone.bg, color: pill.tone.fg }}
              >
                <span className="permission-chip-grain">{grainLabel(grain)}</span>
                <span className="permission-chip-value">{pill.label}</span>
              </li>
            ))
          }
          const pill = getPill(value)
          /* Colour comes from PILL_COLORS at runtime (the same map the
           * permission pills use) — never a second hardcoded palette. */
          return (
            <li
              key={grain}
              className="permission-chip"
              data-grain={grain}
              data-value={chipDataValue(value)}
              style={{ backgroundColor: pill.bg, color: pill.fg }}
            >
              <span className="permission-chip-grain">{grainLabel(grain)}</span>
              <span className="permission-chip-value">{chipLabel(value, pill)}</span>
            </li>
          )
        })}
      </ul>
    </div>
  )
}
