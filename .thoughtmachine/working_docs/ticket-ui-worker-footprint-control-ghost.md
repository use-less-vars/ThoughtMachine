# ticket: `ui/worker-footprint-control-ghost`

**Filed:** 2026-12-12 (live-view / observe-only arc)
**Status:** filed, not started
**Severity:** medium — the control the operator uses to *grant* a worker its permissions validates
JSON syntax only, and the pills it produces read as effective permissions that nothing ever compared
against a ceiling.

## Symptom

The worker create/edit form renders the worker's permission footprint as a free-text **JSON textarea**.
Its entire validation is `JSON.parse` — no key vocabulary, no level vocabulary, no ceiling comparison.
Whatever the operator types (a misspelled grain, a grain that does not exist, a level the ceiling will
never allow) is accepted, POSTed, echoed back by the worker status event, and rendered as permission
pills in the panel. The form therefore has no way to *disagree with itself*: the only error it can
ever raise is "not valid JSON".

## Evidence

Form state is the raw string, seeded from whatever the API last returned —
`web_ui/frontend/src/components/WorkerManagementPanel.jsx:553` (component), `:561-563` (state):

```jsx
const [permFootprint, setPermFootprint] = useState(worker?.permission_footprint ? JSON.stringify(worker.permission_footprint, null, 2) : '{}');
```

Validation, `:595-602` — the whole of it:

```jsx
let footprint;
try { footprint = permFootprint.trim() ? JSON.parse(permFootprint) : {}; }
catch { setSaveError('Permission footprint must be valid JSON (e.g. {"filesystem": "write"}).'); }
```

Payload, `:604-610` (key at `:609`) — `footprint` goes out verbatim: `permission_footprint: footprint`.

The control itself, `:685-699` — a textarea with a JSON placeholder, no picker and no suggestions:

```jsx
{/* Permission footprint (JSON) */}
<label>Permission Footprint <span>(JSON)</span></label>
<textarea ... value={permFootprint} onChange={(e) => setPermFootprint(e.target.value)}
  placeholder='{"filesystem": "write", "container": true}' />
```

The file imports only `getPill` from the vocabulary module (`:1-2`), so the
`SESSION_RESOURCE_VOCAB` grain/level table (`src/data/permissionVocab.js:17-26`) is never consulted
for validation — nothing in this path knows what a legal grain or level is.

The value returns unvalidated and is turned straight into pills —
`:882` (`permission_footprint: e.permission_footprint ?? {}` on the worker status/update event),
`src/store/workspaceStore.js:208` (`workerPermissions: w.permission_footprint || w.worker_permissions || {}`),
then the read-only row at `:2124-2149`: `Object.entries(perms)` (`:2129`) → `<PermissionPill key={k} name={k} value={v} />` (`:2145`).
`PermissionPill` (`:336-337`) does `getPill(value)` and renders whatever style the token matches — there
is no comparison against the workspace ceiling, so "what the worker asked for" and "what the worker is
allowed" are the same pixels.

Template prefill takes the same untrusted path (`:1361`, `permission_footprint: template.permission_footprint || {}`).

Minor, adjacent: `:1557` declares `const perms = w.permission_footprint || {};` in the instance row and
never references it (dead local).

## Impact

- A footprint wider than the workspace ceiling (e.g. `{"filesystem": "write"}` on a read-only ceiling)
  renders as a normal, fully-granted pill. The operator's only visual signal says "granted"; the gate
  refuses at call time instead, which surfaces as a tool refusal in the transcript, not as a form error.
- A misspelled grain (`{"flilesystem": "write"}`) saves cleanly, and the pill row shows a pill named
  `flilesystem` — the UI *displays* the typo as a permission rather than rejecting it.
- Because there is no picker, the form cannot tell the operator which grains exist. Combined with the
  grain-table divergence (`ui/permission-grain-table-divergence`) the operator's mental model of the
  footprint vocabulary is whatever they can guess.
- The form and the panel are two disconnected representations of one field: the form is freetext, the
  panel is pills. Nothing reconciles them.

## Proposed fix

1. Validate the parsed object in the form submit handler: every key must be in
   `SESSION_RESOURCE_VOCAB`, every non-boolean value in that grain's level list, `container` must be
   boolean. Report the offending key/level in `saveError` instead of a generic JSON message.
2. Replace the textarea with per-grain controls driven by the same vocabulary table (a level `<select>`
   per grain, a switch for `container`), mirroring the workspace ceiling editors. Keep the JSON view as
   a read-only/debug affordance, not the primary input.
3. Make the pill row honest: render `min(footprint, ceiling)` for the effective value, and mark a
   requested-but-clamped grain distinctly (e.g. "requested: write · ceiling: read").

## Why not now

Step 2 is exactly the shape the two-axis permission schema work (D3) changes: the footprint payload
splits the host axis from the resource-ceiling axis, and a picker built against today's flat
`SESSION_RESOURCE_VOCAB` would have to be rebuilt against the new payload. Step 3 additionally needs
the ceiling for a worker's workspace to be readable in the panel, which the panel does not currently
fetch. Filed rather than fixed; steps 1 and 3 are the shippable subset once D3 settles.
