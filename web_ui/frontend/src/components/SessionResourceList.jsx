import React, { useEffect, useState } from 'react';
import { apiUrl } from '../apiBase';
import {
  entriesFor,
  entryLabel,
  entryMapSummary,
  isEntryMap,
  resourceInVocab,
  servedEntry,
} from '../data/permissionVocab';
import { usePermissionVocab } from '../store/useStore';

/*
 * SessionResourceList.jsx
 *
 * LIST-ONLY view of the session-scoped resource rows served by
 *   GET /api/session/{session_id}/resources
 * (backend contract: web_ui/backend/session_routes.py ->
 *  get_session_resources + _session_resource_rows).
 *
 * Response shape:
 *   {
 *     resources: [{ name, session_level, session_policy,
 *                   workspace_ceiling, effective_level, source }],
 *     resolved_at: ISO-8601 string,
 *     fail_closed_reason: string,
 *   }
 * `source` is one of "session grant" | "workspace ceiling (<level>)" |
 * "workspace host-resource policy". `effective_level` may be the string
 * "banned", the boolean false (the container resource) OR — as the gate now
 * serves it — an ENTRY MAP: one policy per entry, e.g. filesystem
 * { read: 'allow', write: 'deny' }. An entry map is rendered as its own read --
 * one row per entry, named by the SERVED vocabulary label, carrying the STORED
 * policy token, in SERVED order, with any entry the vocab does not name kept
 * after them under its stored name (data-entry-served="false"). Never JSON and
 * never '[object Object]'. The session grant axis is read the same way.
 * `workspace_ceiling` may be null (the ceiling has no entry for that resource).
 *
 * Honesty rules this panel enforces (the reason it exists):
 *   - Rows come ONLY from the response array. Nothing is synthesized, and an
 *     unusable row (effective_level "banned" / false) is LISTED, never filtered
 *     out -- it renders the literal effective_level and its source layer.
 *   - While a fetch is in flight the panel shows the loading note and ZERO row
 *     elements; the empty copy is never used as a stand-in for "not loaded".
 *   - The empty copy appears ONLY for a successful response carrying an empty
 *     array, and it says the grant map and ceiling are empty -- it never claims
 *     the session is "all allowed".
 *   - A failure renders the error note with its HTTP status, keeping the two
 *     store failures apart: 404 = no stored permission source, anything else =
 *     the permission store read failed.
 *   - fail_closed_reason and resolved_at are echoed verbatim, never paraphrased.
 *
 * There is no write path in this component: no button, input, select or
 * mutating fetch. The endpoint itself is list-only.
 */

// A value the backend sent is rendered VERBATIM. `false` and `null` are
// special-cased only because React paints a bare boolean as nothing at all and
// because an absent ceiling is an em dash rather than the word "null".
function rawText(value) {
  if (value === null || value === undefined) return '\u2014';
  if (typeof value === 'boolean') return value ? 'true' : 'false';
  // An ENTRY MAP states itself: every entry with its policy, as served.
  const summary = entryMapSummary(value);
  if (summary) return summary;
  // The legacy two-axis grain: { level, policy }. Rendered as its two stored
  // axes rather than as JSON, and never as '[object Object]'.
  if (typeof value === 'object' && 'level' in value) {
    const level = rawText(value.level);
    return value.policy === null || value.policy === undefined
      ? level
      : `${level} \u00b7 policy: ${String(value.policy)}`;
  }
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

// One read of a stored ENTRY MAP against the SERVED vocabulary.
//
// The stored map is the truth about WHAT was granted; the served vocabulary is
// the truth about how each entry is NAMED and in what order it is listed. So:
// served entries that the map mentions come FIRST in served order, then any
// stored entry the served vocabulary does not name is kept in stored order --
// nothing stored is dropped, and nothing served-but-not-stored is invented.
// Returns null when the value is NOT an entry map (the caller then falls back
// to rawText, so scalar / boolean / legacy reads are unchanged).
function entryRows(vocab, resource, map) {
  if (!isEntryMap(map)) return null;
  const stored = Object.keys(map);
  const order = [];
  const served = entriesFor(vocab, resource)
    .map((entry) => entry && entry.name)
    .filter((entry) => stored.indexOf(entry) !== -1);
  served.forEach((entry) => order.push(entry));
  stored.forEach((entry) => {
    if (order.indexOf(entry) === -1) order.push(entry);
  });
  return order.map((entry) => ({
    entry,
    label: entryLabel(vocab, resource, entry),
    policy: String(map[entry]),
    served: resourceInVocab(vocab, resource) && servedEntry(vocab, resource, entry) !== null,
  }));
}

// Renders one stored read: an ENTRY MAP becomes per-entry rows carrying the
// SERVED label and the STORED policy token; anything else stays verbatim.
function EntryMapRead({ vocab, resource, value, testid }) {
  const rows = entryRows(vocab, resource, value);
  if (!rows) return rawText(value);
  return (
    <span className="session-resource-entries" data-testid={testid}>
      {rows.map((item, index) => (
        <React.Fragment key={item.entry}>
          {index > 0 ? ', ' : ''}
          <span
            className="session-resource-entry"
            data-testid={`${testid}-entry-${item.entry}`}
            data-entry-served={item.served ? 'true' : 'false'}
          >
            {item.label}: {item.policy}
          </span>
        </React.Fragment>
      ))}
    </span>
  );
}

function SessionResourceRow({ row }) {
  const vocab = usePermissionVocab();
  const name = row && row.name !== null && row.name !== undefined ? String(row.name) : '';
  // session_level (+ session_policy) are the STORED grant axes. The policy is
  // surfaced only when it is NOT "allow"; it is never recomputed here.
  const policy = row ? row.session_policy : undefined;
  const showPolicy = policy === 'deny';

  return (
    <div
      className="container-row container-row--resource"
      data-testid={`session-resource-row-${name}`}
    >
      <div className="container-row-main">
        <span className="container-row-name" title={name}>{name}</span>

        <span className="session-resource-field" data-testid={`session-resource-effective-${name}`}>
          effective:{' '}
          <strong>
            <EntryMapRead
              vocab={vocab}
              resource={name}
              value={row && row.effective_level}
              testid={`session-resource-effective-entries-${name}`}
            />
          </strong>
        </span>

        <span className="session-resource-field" data-testid={`session-resource-source-${name}`}>
          source: {rawText(row && row.source)}
        </span>

        <span className="session-resource-field" data-testid={`session-resource-session-${name}`}>
          session:{' '}
          <EntryMapRead
            vocab={vocab}
            resource={name}
            value={row && row.session_level}
            testid={`session-resource-entries-${name}`}
          />
          {showPolicy ? ` \u00b7 policy: ${policy}` : ''}
        </span>

        <span className="session-resource-field" data-testid={`session-resource-ceiling-${name}`}>
          workspace ceiling: {rawText(row ? row.workspace_ceiling : undefined)}
        </span>
      </div>
    </div>
  );
}

export default function SessionResourceList({ sessionId }) {
  // phase: 'loading' | 'error' | 'ready'. The FIRST paint is 'loading', so the
  // panel can never flash the empty copy before the fetch settles.
  const [phase, setPhase] = useState('loading');
  const [rows, setRows] = useState([]);
  const [resolvedAt, setResolvedAt] = useState('');
  const [failClosed, setFailClosed] = useState('');
  const [errorNote, setErrorNote] = useState('');

  useEffect(() => {
    // Stale-response guard: a settle that lands after unmount, or after the
    // session changed, must not reach state.
    let cancelled = false;

    setPhase('loading');
    setRows([]);
    setResolvedAt('');
    setFailClosed('');
    setErrorNote('');

    if (!sessionId) {
      // Nothing to read. That is a failure to read, NOT an empty list.
      setErrorNote('The permission store read failed \u2014 no session is selected to read.');
      setPhase('error');
      return () => { cancelled = true; };
    }

    fetch(apiUrl(`/api/session/${encodeURIComponent(sessionId)}/resources`))
      .then(async (res) => {
        if (!res.ok) {
          const err = new Error(`HTTP ${res.status}`);
          err.status = res.status;
          throw err;
        }
        let data;
        try {
          data = await res.json();
        } catch (parseError) {
          const err = new Error('the response was not JSON');
          err.status = res.status;
          throw err;
        }
        if (cancelled) return;
        const list = data && Array.isArray(data.resources) ? data.resources : null;
        if (list === null) {
          // A 2xx whose body carries no resources array is still a failed read:
          // rendering the empty copy here would claim the grant map and ceiling
          // are empty when nothing was ever received.
          const err = new Error('the response carried no resources array');
          err.status = res.status;
          throw err;
        }
        setRows(list);
        setResolvedAt(
          data.resolved_at === null || data.resolved_at === undefined
            ? ''
            : String(data.resolved_at)
        );
        setFailClosed(typeof data.fail_closed_reason === 'string' ? data.fail_closed_reason : '');
        setPhase('ready');
      })
      .catch((err) => {
        if (cancelled) return;
        const status = err && typeof err.status === 'number' ? err.status : null;
        if (status === 404) {
          setErrorNote(
            'This session has no stored permission source \u2014 it is either an unknown session, or it has no stored permission source at all (HTTP 404).'
          );
        } else if (status !== null) {
          setErrorNote(`The permission store read failed (HTTP ${status}).`);
        } else {
          setErrorNote(
            `The permission store read failed \u2014 ${(err && err.message) || 'the request did not complete'} (no HTTP status).`
          );
        }
        setPhase('error');
      });

    return () => { cancelled = true; };
  }, [sessionId]);

  return (
    <div className="session-resource-list">
      {phase === 'loading' ? (
        <div className="container-empty" data-testid="session-resource-loading">
          Loading session resources{'…'}
        </div>
      ) : null}

      {phase === 'error' ? (
        <div className="container-list-error" role="alert" data-testid="session-resource-error">
          {errorNote}
        </div>
      ) : null}

      {phase === 'ready' ? (
        <>
          {failClosed ? (
            <div className="session-resource-fail-closed" data-testid="session-resource-fail-closed">
              Gate fail-closed cause: {failClosed}
            </div>
          ) : null}

          {rows.length === 0 ? (
            <div className="container-empty" data-testid="session-resource-empty">
              No resources in the session grant map or the workspace ceiling.
            </div>
          ) : (
            <div className="session-resource-rows">
              {rows.map((row, index) => (
                <SessionResourceRow
                  key={row && row.name !== null && row.name !== undefined ? String(row.name) : index}
                  row={row}
                />
              ))}
            </div>
          )}

          {resolvedAt ? (
            <div className="session-resource-resolved" data-testid="session-resource-resolved-at">
              resolved {resolvedAt}
            </div>
          ) : null}
        </>
      ) : null}
    </div>
  );
}
