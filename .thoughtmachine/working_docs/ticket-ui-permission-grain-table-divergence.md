# ticket: `ui/permission-grain-table-divergence`

**Filed:** 2026-12-12 (live-view / observe-only arc)
**Status:** filed, not started
**Severity:** high — the Permissions & Resources tab renders the three backend-gated grains `ci`,
`credential` and `visual` with **no control** and an affirmative badge reading **Not permission-gated**
(`WorkspaceDetailPage.jsx:174`). A missing control is an omission; that badge is a positive false claim
about a security surface. (Not a privilege escalation — the backend ceiling still fails closed — which
is why it is high and not critical.)

## Symptom

On the workspace Permissions & Resources tab, the cards for `ci`, `credential` and `visual` carry the
badge **Not permission-gated** (`web_ui/frontend/src/components/workspace/WorkspaceDetailPage.jsx:174`,
text `` Not permission-gated ``) and the text `No ceiling control.` (`:203`) — for three grains the
backend does gate. The operator is told, affirmatively, that no ceiling applies, on a page whose entire
job is to show them the ceiling. There is no error, no unknown-grain state, and no way from inside the UI
to tell that the statement is wrong.

The mechanism is a cardinality mismatch treated as an absence of gating: the ceiling table lists 6 keys
(`CEILING_KEY_ORDER`, `WorkspaceDetailPage.jsx:95-102`) while the backend's ceiling surface has 9; any
grain outside the local table is filtered into `informationalCards` (`:271-285`) and rendered with
`options: undefined` (`:281`), which is what triggers the badge branch (`noCeilingControl`, `:159`).
The count mismatch is the cause; the false badge is the defect.

Below that sits a second, quieter version of the same defect: there is no single table of permission
grains in the frontend. There are three, plus a private pair of lists in the settings panel, plus the
backend's. `permissionVocab.js` declares itself the single source of truth and names `ConfigPanel` as a
consumer; `ConfigPanel` does not import it and keeps its own orderings — and `permissionVocab.js`
itself omits `ci`, so `ci` is invisible in the ceiling table, in the vocab table, *and* in the settings
panel.

## Severity justification

- **Severity of the class:** reassuring copy on a security surface is a distinct defect from a missing
  widget. An absent control is an omission the operator can notice ("why can I not set this?"); a badge
  asserting *not permission-gated* removes the very question. It converts a gap into misinformation,
  and this repo already treats false-reassurance copy as its own defect class rather than a cosmetic
  nit — this ticket is filed as that class, not as "the table has the wrong number of rows".
- **Three real controls are missing**, not one: `ci`, `credential` and `visual` are all in
  `WORKSPACE_CEILING_VOCAB` (`security/resource_catalog.py:225-234`), all mapped in the security gate's
  `_WORKSPACE_RESOURCE_MAP` (`security/security_gate.py:242-253`, entries at `:250-252`), and all
  validated by the PUT endpoint (verified empirically, below). The UI offers no control for any of them.
- **Why not critical:** the frontend cannot widen access. The ceiling is applied server-side
  (`apply_workspace_ceiling`), the gate's fail-closed default for an absent ceiling still applies
  (`_DISK_FAIL_CLOSED_CEILING`, `security/security_gate.py:89-99`), and this UI gap therefore cannot
  grant a permission that the backend would refuse. The damage is to operator decision-making, not to
  the enforcement boundary — high severity, bounded blast radius.

## Evidence

### Backend: 9 ceiling grains, verified by reading and by running

`security/resource_catalog.py:225-234`:

```python
WORKSPACE_CEILING_VOCAB: Dict[str, tuple] = {
    "git": ("banned", "ask", "read", "write_on_feature_branch", "write"),      # :226
    "filesystem": ("banned", "ask", "read", "write"),                          # :227
    "network": ("banned", "ask", "write", "outbound"),                         # :228
    "mcp": ("banned", "connect", "full"),                                      # :229
    "host_bash": ("banned", "ask", "allow"),                                   # :230
    "ci": ("banned", "read"),                                                  # :231
    "credential": ("banned", "read", "use"),                                   # :232
    "visual": ("banned", "ask", "view"),                                       # :233
}                                                                              # :234
```

8 string keys, plus the boolean `container` grain = **9** ceiling grains. The docstring above it
(`:23-26`) states the ceiling surface "is exactly the keys of `WORKSPACE_CEILING_VOCAB` (`container`
boolean; `git`, `filesystem`, `network`, `mcp`, `host_bash`, `ci`, `credential`, `visual`)".

The ceiling surface is also the *validator's* surface: `agent/config/resource_catalog.py:99` binds
`_PERMISSION_LEVELS_BY_RESOURCE = WORKSPACE_CEILING_VOCAB`, and `validate_workspace_permissions`
(`:253-347`) accepts the known names from `catalog_resource_names()` (`:231-233`, which returns all nine
including `container`) and then checks each value against that resource's level tuple (`:337-346`).
Run this pass:

```
catalog_resource_names() -> ['git','filesystem','container','network','mcp','host_bash','ci','credential','visual']
validate_workspace_permissions({'ci':'read','credential':'use','visual':'view','container':True})
    -> ({'ci':'read','credential':'use','visual':'view','container':True}, [])   # no errors
```

So the PUT validator accepts all three of the supposedly ungated grains. The claim in the frontend
comment at `WorkspaceDetailPage.jsx:68-69` that the validator "accepts exactly the 6 ceiling keys in
`CEILING_KEY_ORDER`" is **false** — the 6-key set is a frontend invention, not the validator's contract.

The gate consumes all three too: `security/security_gate.py:242-253` `_WORKSPACE_RESOURCE_MAP` carries
`"ci": "ci"` (`:250`), `"credential": "credential"` (`:251`), `"visual": "visual"` (`:252`), with
`_DISK_FAIL_CLOSED_CEILING` (`:89-99`) giving `ci`/`credential`/`visual` the `"banned"` default
(`:96-98`). The comment at `:232-241` records that this map was itself once incomplete — "That was
exactly the `ci` hole … a configured `ci` ceiling was dropped without a trace" — and is now locked by
`tests/test_ceiling_map_completeness.py` (present). The backend has already been burned by exactly this
failure mode and hardened against it; the frontend still exhibits it.

### Frontend: 6 controls, and the fall-through that produces the badge

`components/workspace/WorkspaceDetailPage.jsx`:

- `:86-92` — the level arrays, and `export const CONTAINER_CEILING = 'boolean'` at `:92`.
- `:95-102` — `CEILING_KEY_ORDER` = git, filesystem, container, network, mcp, host_bash (**6**).
- `:107-124` — `CEILING_METADATA_FALLBACK`; `:126-133` `WORKSPACE_CEILING_OPTIONS` — **6** keys, no
  `ci`, no `credential`, no `visual`.
- `:157` `renderResourceCard`; `:159` `const noCeilingControl = options === undefined`; badge rendered at
  `:173-174`; `No ceiling control.` at `:203`; the real controls are the `<select>` at `:208-218` and the
  boolean toggle at `:220-231`.
- `:252-269` `ceilingCards` (comment `:252-253`: "Fixed-order 6 ceiling-gated cards");
  `:271-285` `informationalCards` — `.filter((entry) => WORKSPACE_CEILING_OPTIONS[entry.name] === undefined)`
  (`:274`) with `options: undefined` (`:281`) and the comment `:271-272` asserting that "Catalog rows
  outside the 6-key ceiling map (tty/jtag...) are not permission-gated". The parenthetical is true of
  tty/jtag and false of `ci`/`credential`/`visual`, which fall into the same bucket.

`summary.resource_catalog` is the **raw** catalog array, not a filtered one: `web_ui/backend/workspace_routes.py:3408-3414`
loads `agent/config/resource_catalog.json` and `:3434` returns it; that JSON's entries include `ci`
("CI"), `credential` ("Credential") and `visual` ("Visual") alongside git, filesystem, container,
host_bash, tty, jtag, network, mcp. The page reads it at `:154-155` (`catalog` / `catalogByName`), so
those three rows *do* arrive at the renderer — and are rendered by the informational branch.

### The divergence, grain by grain

| backend grain | ceiling levels (`resource_catalog.py:226-233`) | frontend card state |
| --- | --- | --- |
| `git` | banned / ask / read / write_on_feature_branch / write | ceiling card, level `<select>` |
| `filesystem` | banned / ask / read / write | ceiling card, level `<select>` |
| `container` | boolean | ceiling card, on/off toggle |
| `network` | banned / ask / write / outbound | ceiling card, level `<select>` |
| `mcp` | banned / connect / full | ceiling card, level `<select>` |
| `host_bash` | banned / ask / allow | ceiling card, level `<select>` |
| **`ci`** | **banned / read** | **informational card — no control, `Not permission-gated` badge** |
| **`credential`** | **banned / read / use** | **informational card — no control, `Not permission-gated` badge** |
| **`visual`** | **banned / ask / view** | **informational card — no control, `Not permission-gated` badge** |
| `tty`, `jtag` | *not ceiling-gated* (correct) | informational card — badge is accurate here |

### The fourth table, and `ci`'s third disappearance

`src/data/permissionVocab.js` declares itself the "Single source of truth" (`:2-3`) and names `ConfigPanel`
as a consumer (`:6`). Its `SESSION_RESOURCE_VOCAB` (`:14-23`) has 8 keys — git `:15`, filesystem `:16`,
container `:17`, network `:18`, mcp `:19`, host_bash `:20`, credential `:21`, visual `:22` — and **no
`ci`**. So `ci` is absent from the ceiling table (6), absent from the vocab table (8), and absent from
the settings panel. `ConfigPanel.jsx` does not import the module at all (imports `:1-8`); it keeps
`SESSION_PERMISSION_OPTION_ORDER` at `:13-19` (**5**) and `CANONICAL_SESSION_PERMISSION_KEYS` at `:22`
(**6**). Actual importers of `permissionVocab.js`: `WorkerManagementPanel.jsx:2`, `SessionSidebar.jsx:3`,
`SessionWorkspaceTab.jsx:5`, `__tests__/permissionVocab.test.jsx:14`.

The API's own grain set is already surfaced to the client and used only for display:
`components/GlobalResources.jsx:40-48` renders `permission_grain_set` as badges.

## Impact

- The operator cannot see or set the ceiling for `ci`, `credential` or `visual`, and the page asserts
  that no such ceiling exists. A workspace running with `credential: banned` looks identical to one
  running with `credential: use` — and in both cases the page says the grain is not gated at all.
- Adding a grain to the backend vocabulary produces no frontend signal: the new row simply appears as
  another "not permission-gated" informational card. The failure mode is "everything still renders",
  which is the worst possible shape for a permission surface.
- The divergence is four-way (vocab.js 8, ceiling table 6, ConfigPanel 5+6, backend 9), so
  reconciliation has four call sites to find, one of which (`permissionVocab.js:6`) advertises a consumer
  that does not exist.
- The existing frontend test pins the current, wrong shape:
  `components/__tests__/WorkspaceDetailPagePermissions.test.jsx:75` asserts
  `getAllByRole('combobox')` has length 5, `:98-99` assert Enabled 3 / Disabled 3, and `:208`/`:210`
  assert the `Not permission-gated` badge on TTY and JTAG. Any fix must update this suite — it currently
  locks in 6-card behaviour and cannot distinguish a correctly-ungated grain from a wrongly-ungated one.

## Proposed fix

1. **Stop hand-maintaining three tables; derive the ceiling card set from what the API reports.** The
   response already carries each catalog row's `permission_grain_set` (rendered today, display-only, at
   `GlobalResources.jsx:40-48`). Drive both the ceiling card set and the level `<select>` options from
   that data, and delete `CEILING_KEY_ORDER` / `WORKSPACE_CEILING_OPTIONS` / `CEILING_METADATA_FALLBACK`
   as independent sources of truth. Honest caveat: `permission_grain_set` is *per resource* (the levels
   that resource offers), not a statement of *which grains are ceiling-gated*, so a dedicated
   ceiling-grains field on the summary payload would be cleaner — but the per-resource set is already
   available and is enough to remove the false badge today.
2. **Make "not gated" an explicit backend fact, not a frontend inference from absence.** The badge must
   be driven by a positive `ceiling_gated: false` from the API; an unknown grain must render as an
   *unknown grain / schema drift* card, never as "not permission-gated".
3. **Reconcile the vocab tables.** `permissionVocab.js` gains `ci` and becomes the table it claims to be
   (`:2-3`), or the claim and the `ConfigPanel` consumer reference (`:6`) are deleted; either way
   `ConfigPanel`'s `:13-19` / `:22` lists come from it instead of being restated.
4. **Acceptance test:** the number of rendered ceiling cards equals the number of gated grains the API
   reports, **and** no card carries the `Not permission-gated` badge for a grain the API lists as gated;
   a fixture with `ci`/`credential`/`visual` present must render three controls. This necessarily
   rewrites `WorkspaceDetailPagePermissions.test.jsx:75` and `:208-210`, and requires a companion test
   pinning the frontend table's key set to `WORKSPACE_CEILING_VOCAB` so the next drift is a red test,
   not a reassuring badge.

## Why not now

Blocked on two things that are not UI edits. First, the two-axis permission schema work (D3) renames
and re-splits these axes, so consolidating the tables now means consolidating them twice. Second, the
alignment target is known but not yet decided: the backend dict's `ci`/`credential`/`visual` entries
are verified (see Evidence), so what remains open is a product decision — which of them deserve a
workspace-level ceiling control, and what the gate should default to for an absent ceiling — and making
the UI agree by *adding* controls for grains the gate treats differently would
be worse than the current gap. Filed rather than fixed. Until D3 lands, the fastest honest mitigation
needs no new schema at all: delete the misleading `Not permission-gated` badge
(`WorkspaceDetailPage.jsx:174`) — a one-line change that removes a false claim and leaves only a
visible absence of a control.
