/*
 * EntryPolicyControl — the per-entry policy editor (one <select> per served
 * entry) driven ENTIRELY by the vocabulary the backend serves at
 * GET /api/permission-vocab (owned by security/resource_catalog.py
 * ENTRY_VOCAB / ENTRY_POLICIES).
 *
 * Nothing here is invented locally: the entry set, the entry ORDER, the
 * entry labels, the policy tokens and the "can this be edited at all" reason
 * all come from the served object via ../data/permissionVocab readers. A
 * resource the served vocab does not name yields ZERO selects.
 *
 * `value` is the resource ENTRY MAP ({ entryName: policy }), possibly
 * undefined or partial. An entry the stored map does NOT name is DENY at the
 * gate, so its select shows 'deny' -- there is no empty/unset option. Editing
 * emits `onChange(next)` with a NEW entry map: the entry just chosen carries
 * its policy, the entries the stored map already named keep theirs, and an
 * entry the stored map never named stays ABSENT (no deny is materialised for
 * it, because absent already reads as deny). A policy is never stored as "".
 *
 * Stored state the served vocabulary does NOT name is never silently dropped:
 * an entry-map key outside the served entry set is rendered as a named
 * read-only line and PRESERVED verbatim in every emitted map, and a stored
 * legacy single-level scalar is named in the same way (it is replaced only
 * once an entry policy is actually chosen for this resource).
 *
 * The per-entry `display_only` field the endpoint sends is a constant false
 * and is never read here; only the RESOURCE-level display_only (via
 * editingDisabledReason) can disable the control.
 */
import React from 'react'
import {
  entriesFor,
  policiesFor,
  entryLabel,
  askMeaningful,
  editingDisabledReason,
  VOCAB_UNAVAILABLE,
  RESOURCE_NOT_IN_VOCAB,
  RESOURCE_DISPLAY_ONLY,
  RESOURCE_NO_ENTRIES,
} from '../data/permissionVocab'

// One visible sentence per editingDisabledReason token. The vocab-unavailable
// wording is deliberately NOT the same as the three "the backend answered"
// tokens: the UI must be able to tell "the backend did not tell us" apart from
// "this resource has no entries".
const DISABLED_REASON_TEXT = {
  [VOCAB_UNAVAILABLE]: 'Permission vocabulary unavailable — the backend did not answer.',
  [RESOURCE_DISPLAY_ONLY]: 'Display only — this resource has no permission entries.',
  [RESOURCE_NO_ENTRIES]: 'No permission entries for this resource.',
  [RESOURCE_NOT_IN_VOCAB]: 'This resource is not in the served vocabulary.',
}

const ASK_DISABLED_TITLE =
  'ask is not meaningful for this entry — this execution path cannot prompt'

// A stored value is shown, never coerced with String(): an object would print
// '[object Object]' and hide what is actually stored.
function formatStored(value) {
  if (value !== null && typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

export default function EntryPolicyControl({ resource, vocab, value, onChange }) {
  const entries = entriesFor(vocab, resource)
  const policies = policiesFor(vocab, resource)
  const reason = editingDisabledReason(vocab, resource)
  const editingDisabled = reason !== null
  // The value is an ENTRY MAP when it is a plain object that is NOT a two-axis
  // {level, policy} pair. A malformed entry value (e.g. a {level, policy} pair
  // stored under one entry) stays INSIDE the map rather than the whole resource
  // losing every other entry's value.
  const isEntryMap =
    value !== null &&
    typeof value === 'object' &&
    !Array.isArray(value) &&
    !('level' in value || 'policy' in value)
  const current = isEntryMap ? value : {}
  // A stored single-level value (a bare scalar, or any non-map shape) is NOT an
  // entry map: it is named as legacy state and kept unless an entry is chosen.
  const legacyStored =
    value === undefined || value === null || value === '' || isEntryMap ? null : value
  const servedNames = new Set(entries.map((entry) => entry.name))
  // Keys the served vocabulary does not name, kept verbatim in every emitted map.
  const unserved = isEntryMap
    ? Object.entries(current).filter(([name]) => !servedNames.has(name))
    : []

  const handleEntryChange = (entryName, nextPolicy) => {
    const next = {}
    for (const entry of entries) {
      const name = entry.name
      const policy = name === entryName ? nextPolicy : current[name] ?? ''
      // A policy is never stored as "": an entry with no policy stays ABSENT
      // from the emitted map (an absent entry is DENY at the gate, so leaving
      // it out and writing 'deny' say the same thing -- and leaving it out
      // keeps the stored map as sparse as it was).
      if (policy) next[name] = policy
    }
    for (const [name, stored] of unserved) next[name] = stored
    onChange(next)
  }

  return (
    <div className="entry-policy-control" data-testid={`perm-entry-control-${resource}`}>
      {editingDisabled && (
        <div
          className="entry-policy-disabled-reason"
          data-testid={`perm-entry-disabled-${resource}`}
        >
          {DISABLED_REASON_TEXT[reason] || String(reason)}
        </div>
      )}
      {entries.map((entry) => {
        // An entry the stored map does not name is DENY at the gate, so the
        // control shows 'deny' rather than an empty selection.
        const selected = current[entry.name] ?? 'deny'
        const askDisabled = askMeaningful(vocab, resource, entry.name) === false
        return (
          <label key={entry.name} className="entry-policy-row">
            <span className="entry-policy-label">
              {entryLabel(vocab, resource, entry)}
            </span>
            <select
              data-testid={`perm-entry-${resource}-${entry.name}`}
              value={selected}
              disabled={editingDisabled}
              onChange={(event) => handleEntryChange(entry.name, event.target.value)}
            >
              {policies.map((policy) => (
                <option
                  key={policy}
                  value={policy}
                  disabled={policy === 'ask' && askDisabled}
                  title={policy === 'ask' && askDisabled ? ASK_DISABLED_TITLE : undefined}
                >
                  {policy}
                </option>
              ))}
            </select>
          </label>
        )
      })}
      {!editingDisabled && legacyStored !== null && (
        <div
          className="entry-policy-unserved"
          data-testid={`perm-entry-legacy-${resource}`}
        >
          {`stored single-level value: ${formatStored(legacyStored)} — kept unchanged unless an entry policy is chosen for this resource`}
        </div>
      )}
      {!editingDisabled && unserved.map(([name, stored]) => (
        <div
          key={name}
          className="entry-policy-unserved"
          data-testid={`perm-entry-unserved-${resource}-${name}`}
        >
          {`stored but not in the served vocabulary: ${name} = ${formatStored(stored)} — kept unchanged when you save`}
        </div>
      ))}
    </div>
  )
}
