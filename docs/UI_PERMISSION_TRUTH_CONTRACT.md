# The UI permission-truth surface, as measured

This document records one thing: which frontend readers of session/workspace permissions read
*which* source, and what the instrument that was supposed to gate them actually was. It is a map,
not a fix — nothing under `web_ui/` changed in this pass.

## 0. Which branch carries which instrument

| instrument | branch @ sha | on origin/dev? |
| --- | --- | --- |
| tests/test_ui_contracts.py + src/components/__tests__/SessionPanelPermissionTruth.test.jsx | fix/ui-permission-single-source (LOCAL ONLY, never pushed, no remote) | NO — `git show origin/dev:tests/test_ui_contracts.py` -> fatal: path does not exist |
| tests/test_tool_host_execution_gate.py | origin/fix/c75-host-execution-guard @ 496bc996 | NO — tree diff vs dev = that single path |
| tests/test_host_port_kill_switch.py (the host-spawn census) | origin/fix/host-census-counts-spawns-not-symbols @ 597b757b | NO |

Every claim in this document is attributed to the branch that carries its instrument, and on
`origin/dev` today those three instruments are absent — a reader who checks dev will find nothing
there, and that is not evidence the instrument is imaginary.

## 1. The instrument is not on `origin/dev`; only its compiled body is in this checkout

`tests/test_ui_contracts.py` is absent from the checkout, absent from `origin/dev`, and lives on a
**local-only branch** (`fix/ui-permission-single-source`, never pushed, no remote — §0). `git log
--follow` against the checked-out branch returns nothing, which is what "not on this branch" looks
like, not what "never committed" looks like. The only local trace is a byte-code file:

| artefact | state |
| --- | --- |
| `tests/test_ui_contracts.py` | absent from this checkout **and from `origin/dev`**; present only on the local-only branch (§0) |
| `tests/__pycache__/test_ui_contracts.cpython-312-pytest-9.2.0.pyc` | present, 8,549 B, mtime 2026-11-28 04:32:30 |
| `web_ui/frontend/src/components/__tests__/SessionPanelPermissionTruth.test.jsx` (the spec it drives) | **absent from this checkout and from `origin/dev`**; on the same local-only branch (§0) |

So the contract below is quoted from the instrument's **own compiled module docstring**, not
from a live source file, and the spec it gates cannot be run either. Anything cited from it is
reported as *declared*, never as *currently enforced*.

## 2. What it declared about itself

**Layer.** "Frontend gate for the single permission-truth store behind the session panel …
This file shells out to node and runs vitest inside `web_ui/frontend` for one spec. A green here
says the React store and the panel components agree with each other; it says NOTHING about the
FastAPI backend, the permissions route, or the vault. Do not read it as a backend claim."

It is therefore **not** a Python source-reader asserting over JavaScript text — a shape that
would have been fragile for a different reason. It is a one-test subprocess driver:

- single test `test_session_panel_permission_truth_spec_passes` ("The spec pinning the one-store
  permission contract must exit 0"), which resolves node, requires vitest, then
  `subprocess.run([VITEST_BIN, "run", "--reporter=default"], cwd=FRONTEND_DIR, timeout=…, env=NO_COLOR=1)`;
- non-zero exit → `pytest.fail("vitest run exited <code>")` plus a tail of the child's output;
  timeout → `pytest.fail("vitest run timed out after <n>s (no exit code to trust)")`;
- missing toolchain → a named refusal, not a skip: "frontend toolchain missing: … run `npm ci`
  in web_ui/frontend (node_modules is gitignored, so a fresh checkout never has it). Refusing to
  report a verdict this run cannot earn."

That last sentence is the transferable doctrine: **a control that cannot do its job refuses.**
It is the correct design, and it is the reason this instrument never lied — it went missing
instead, which is visible in `git status`, whereas a skip would not have been.

**Not the only gate.** The docstring names the authoritative CI job:
`web-ui-frontend-suite` in `.github/workflows/platform-matrix.yml:500` — `npm ci` plus the whole
frontend suite, refusing a run whose `total < 650`. The pytest driver was the *local* slice; the
suite is the gate. Why a subprocess driver at all: `web_ui/frontend/node_modules` is gitignored
(`.gitignore:48`) and the `e2e`-marked jobs are excluded from three workflows
(`platform-matrix.yml:100`, `platform-matrix-macos.yml:102`, `python-version-matrix.yml:156`),
so a Python test is the only portable way to run one spec without a built frontend.

## 3. The declared contract: three collapsed, three GAP

Quoted: "three readers collapsed to one store (ConfigPanel bar, SessionTab header pill, escape
hatch); three remain GAP (SessionSidebar, SessionWorkspaceTab / WorkerManagementPanel pills,
ConfigTierBadge + `workspaceStore.fetchWorkspaceConfig`). This driver gates the FIRST THREE
only."

What the tree supports, reader by reader (**Verified** = read in this pass):

| reader | reads | verdict |
| --- | --- | --- |
| `ConfigPanel.jsx` tab-local `sessionPerms` — `:347-353` (`{raw, effective, resolved_at}` from `GET`/`PUT` `/api/session/{id}/permissions`), `:379`, adopt-echoed at `:493-526` | the session route, directly | converted (declared) — this is the `resolved_at`-bearing source; the only place in the frontend that renders it |
| `SessionTab.jsx:199` header pill `sessionConfig?.permissions?.host_bash ?? config?.session_permissions?.host_bash` | the store's session slice, with a config-snapshot fallback; mirrors `web_ui/frontend/src/data/permissionVocab.js` | converted (declared) for the enabled/disabled verdict; the `??` fallback means two sources still feed one badge |
| "escape hatch" reader | — | **UNVERIFIED.** `escape hatch` (case-insensitive) has **0 matches** anywhere in `web_ui/frontend/src`. Either the reader is named differently or the docstring described an intent. Do not cite it. |
| `SessionSidebar.jsx` — `:116` calls `store.fetchWorkspaceConfig(workspaceId)`; `:161` `permissions`; `:165` `permissionsSessionScoped`; `:168` `permissionContradictions`; renders `<ul data-testid="permission-contradictions">` `:230-232` | the workspace store | GAP — confirmed. It additionally re-implements ceiling ranking locally (`CEILING_RANK`, `HOST_BASH_CEILING_RANK`, `ceilingScaleRank`, `:17-90`) to mirror `security/security_gate.py`, so a rank change must be made twice |
| `WorkerManagementPanel.jsx` `:525`, `:1439` — `worker.permission_footprint` | the worker **definition** (the carve-out), seeded into the editor textarea | GAP as declared, but it is a *different object* from session permissions: this is the footprint the worker was created with, not what the session is granted now |
| `ConfigTierBadge` — `ConfigPanel.jsx:109` `({field, tiers})`, `WorkerManagementPanel.jsx:491` `({tier})` | **config** tiers (`hot_swap` / `requires_respawn`), not permissions | **not a permissions reader** — confirmed. Its presence in the docstring's GAP list over-claims the surface; the docstring is wrong on the merits here and a fix list should not include it |

## 4. The two sources differ in exactly one field, and it is not the one the brief named

`web_ui/frontend/src/store/workspaceStore.js` (752 lines) `fetchWorkspaceConfig` at `:340` does
build permission rows:

| field | `workspaceStore` (workspace source) | session route (as read by `ConfigPanel`) |
| --- | --- | --- |
| `permissions[].effective` | yes, from `effective_permissions` | yes |
| `permissions[].ceiling` | **yes** — per-row `ceiling` from `permsData.workspace_ceiling` (own-property guarded, else `undefined`) | yes |
| `contradictions` | **yes**, as `permissionContradictions` (`workspaceStore.js:453`, `workspaceStore.js:539`), name-prefixed | yes |
| session-scoped grants | yes, `sessionPermissionGrants` = `sessionPermsData.raw`, plus `permissionsSessionScoped` | yes, `raw` |
| `resolved_at` | **no** — 0 matches in this file | **yes** (`ConfigPanel.jsx:349-351`, `:379`, `:525`) |

So the divergence is narrower and easier to fix than "the workspace store is missing the
truth": it is missing the **provenance stamp** (`resolved_at`), i.e. *when* the answer was
resolved, which is exactly what a reader needs to decide whether to trust a value. The naming
divergence (`permissionContradictions` vs `contradictions`) is a different kind of GAP: the same
data under two names is how a "second source" reappears after a refactor.

`workspaceStore.js:208` (`workerPermissions: w.permission_footprint || w.worker_permissions ||
{}`) is the worker-definition path flowing into the store, not a session-permission conversion.

## 5. What this means for a fix list

1. There is **no executable gate** for the three collapsed readers *on `origin/dev`*: the driver
   and the spec exist only on a local-only branch (§0). A claim of coverage would have to be
   re-earned by landing that branch first, and
   the frontend `-suite` job is not a substitute — it would not fail if a reader re-diverged.
2. The smallest closing move is to add `resolved_at` to the workspace store's permission rows
   and delete `SessionSidebar`'s local ceiling-rank mirror; neither was done here.
3. Do not list `ConfigTierBadge` as a permissions reader, and do not cite an "escape hatch"
   reader until it is located by name.
4. Any future instrument should keep the refusal-not-skip rule: a missing `node_modules` must
   fail loudly with a named refusal, never pass green and never skip.

## 6. Provenance

All line numbers above were read in the tree during this pass. The three quoted paragraphs are
the deleted module's own docstring, recovered by unmarshalling
`tests/__pycache__/test_ui_contracts.cpython-312-pytest-9.2.0.pyc`; they describe the
instrument's intent as of 2026-11-28 04:32 and cannot be re-run in this checkout.

### On the host-spawn census (branch-scoped statement)

The census is `tests/test_host_port_kill_switch.py`, and it is **not on `origin/dev`** — it lives on
`origin/fix/host-census-counts-spawns-not-symbols` @ `597b757b` (§0). Everything in this paragraph
is therefore a statement about **that branch only**. There, the census carries a **7-name
subprocess-attribute table**; a scan for `pty.spawn`, `asyncio.create_subprocess_exec`,
`asyncio.create_subprocess_shell`, `os.posix_spawn` and `os.posix_spawnp` finds **zero live
occurrences in `tools/`** (the single mention is a comment at `scripts/tm_witness.py:922`, and that
comment is about *not* using `posix_spawn`). So C75's coverage of those forms is **prophylactic,
not a demonstrated bypass**: nothing in `tools/` currently uses a form the census would miss. Do not
restate this as a live hole, and do not carry the dispatch's raw counts (3 / 9 / 17 / 66, or
"13 sites") into a statement about `dev`.

## 7. The permission ROW SET is served, not remembered

Sections 0-6 above measured the *values* a panel reads. This section records the orthogonal truth
the same pass settled: which code owns the *set of rows*, and what each frontend list still is.
It is a statement about ownership, not about what any user is allowed to do.

- **(a) The served vocabulary is the single owner of the row set.** `web_ui/backend/server.py`
  `permission_vocab_endpoint` builds `GET /api/permission-vocab` from
  `security/resource_catalog.py` `ENTRY_VOCAB` + `ENTRY_POLICIES`. The key order it emits is the
  `resource_catalog_endpoint()` row order, with any `ENTRY_VOCAB` name the catalog does not list
  appended afterwards. Measured from `agent/config/resource_catalog.json`, that row order is
  `git`, `filesystem`, `container`, `host_bash`, `tty`, `jtag`, `network`, `mcp`, `ci`,
  `credential`, `visual`, `ee_solver` (12 rows). That is deliberately NOT the order `ENTRY_VOCAB`
  itself declares (`git`, `filesystem`, `container`, `network`, `host_bash`, `ee_solver`, `mcp`,
  `ci`, `credential`, `visual`): the catalog wins. The served row SHAPE is
  `{entries: [{name, label, ask_meaningful, display_only}], policies: ['deny', 'ask', 'allow'],
  display_only: bool}`, where `display_only` is RESOURCE-level and true for the rows `ENTRY_VOCAB`
  declares no grain for - `tty` and `jtag`, served with `entries: []` and `policies: []`.
- **(b) The frontend is order-agnostic.** Every per-entry reader takes the payload's own keys
  (`Object.keys(vocab)`) in the order the backend sent them and never re-sorts them into a
  remembered order. A spec fixture whose key order happens to mirror `ENTRY_VOCAB` therefore pins
  nothing about display order; the specs pin "the panel follows the served order".
- **(c) Four frontend row lists survive, and every one of them is a fallback, not the authority.**
  Each was read in the tree and its length counted; nothing else under `web_ui/frontend/src` holds
  a permission row list.
  - `web_ui/frontend/src/store/workspaceStore.js` `PERMISSION_RESOURCE_NAMES` - **6** keys
    (`git`, `filesystem`, `container`, `network`, `mcp`, `host_bash`). Consumed by
    `permissionRows(vocab, effectivePermissions, workspaceCeiling)` in the same module, which uses
    `Object.keys(vocab)` filtered to plain-object rows whenever `isVocabAvailable(vocab)` is true
    and falls back to this list only when it is false; it returns `[]` when `effectivePermissions`
    is unreadable.
  - `web_ui/frontend/src/components/SessionWorkspaceTab.jsx` `LEGACY_CATEGORY_ORDER` - **9** keys
    (`git`, `filesystem`, `container`, `network`, `mcp`, `host_bash`, `ci`, `credential`,
    `visual`). Consumed by `permissionCategoryOrder(vocab, effectivePermissions)`, which takes the
    served order when the vocab is available, does NOT drop `display_only` rows, and appends any
    key a held grant names that neither source lists, alphabetically.
  - `web_ui/frontend/src/components/chat/PermissionsNotice.jsx` `CANONICAL_PERMISSION_ORDER` -
    **9** keys in a DIFFERENT order from the list above (`filesystem`, `network`, `git`, `mcp`,
    `host_bash`, `container`, `ci`, `credential`, `visual`). Consumed by
    `orderPermissionEntries(map, vocab)` through the module-local `permissionGrainOrder(vocab)`;
    like the previous list it keeps `display_only` rows.
  - `web_ui/frontend/src/components/ConfigPanel.jsx` `PERMISSION_ENTRY_RESOURCES` - **9** rows
    (`git`, `filesystem`, `container`, `network`, `mcp`, `host_bash`, `ci`, `credential`,
    `visual`). Consumed by `permissionEntryRows(vocab)`, which returns the SERVED rows in SERVED
    order when `isVocabAvailable(vocab)` is true, draws NO card for a `display_only` row (`tty`,
    `jtag`), takes a curated label from this table where it has one and otherwise builds one with
    `resourceTitleLabel` (de-underscored Title Case: `ee_solver` renders as "Ee Solver"), and
    returns these legacy nine rows only when the vocab is unavailable.
- **(d) Effective values are per-entry policy maps, and the ceiling has one source.** A session
  grant's `effective` value is a per-ENTRY policy map (`{entryName: 'deny' | 'ask' | 'allow'}`),
  not a scalar level; a workspace row carries the raw `effective` value the backend serves. A
  row's ceiling is the workspace's OWN `workspace_ceiling` value for that resource and nothing
  else - an absent `workspace_ceiling` entry leaves `ceiling` `undefined`. There is no frontend
  ceiling table: `PERMISSION_CEILINGS` has no definition anywhere in the tree (only a comment and
  specs that assert its absence), and with it went the `else if (purpose)` fallback in
  `web_ui/frontend/src/store/workspaceStore.js` `fetchWorkspaceConfig`: rows now come from
  `permissionRows(...)` fed with the store's `permissionVocab`, and they stay EMPTY when the read
  fails (Contract 5) instead of reporting a fabricated ceiling.
- **(e) Residual scalar readers that are still present.** Each was checked to confirm it is not a
  second row-set authority:
  - `web_ui/frontend/src/components/workspace/ContainerListPanel.jsx` `badgeText` (via
    `permissionsOf` / `badgeSourceOf`) reads a DIFFERENT map - the container record's own
    intent/live envelope grant dict (a boolean `network` on/off, a `filesystem` level), not the
    session's `effective_permissions`.
  - `web_ui/frontend/src/store/workspaceStore.js` `buildWorkspace` still maps the offline purpose
    preset's scalar `purpose.defaults.permissions` values to `{name, ceiling: effective,
    effective}` for the seed workspace.
  - `web_ui/frontend/src/components/SessionTab.jsx` `hostBashEnabled` honours a legacy scalar
    (`'allow'`, `true`, `'true'`) only in the branch where `!isEntryMap(hostBashGrant)`.
  - `web_ui/frontend/src/data/permissionVocab.js` `grainLevel` returns `undefined` for an entry
    map; it is a scalar-level helper only.
  - `web_ui/frontend/src/components/chat/PermissionsNotice.jsx` `chipLabel` is reached only for
    non-entry-map values - the component renders entry maps through its `isEntryMap(value)` branch.
