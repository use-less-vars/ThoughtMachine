# Design: named vocabularies with per-entry policy

Status: proposal for ruling. No code changes in this document.
Date: 2026-12-20.

## Trees and labels

- `[S3]` = `/workspace/.worktrees/ceiling-slice3` @ `a6b6b72b` (branched from `origin/dev` `0cfe669d`).
- `[DEV]` = `origin/dev` `0cfe669d`.
- Files the S3 branch did NOT touch are byte-identical at `origin/dev`; where a cite is
  from such a file the two trees agree and it is labelled `[DEV=S3]`.
  Measured: the S3 diff `0cfe669d..a6b6b72b` touches 62 paths, of which the source files are
  `security/permission_axis.py`, `security/resource_catalog.py`, `security/security_gate.py`,
  `agent/config/resource_catalog.py`, `agent/config/workspace_purpose.py`, `agent/config/risk_model.py`,
  `scripts/vault_workspace_permissions_migrate.py`, `thoughtmachine/security.py`,
  `thoughtmachine/vault_repair.py`, `thoughtmachine/container_record/drift.py`,
  `tools/host_bash_tool.py`, `web_ui/backend/workspace_routes.py`,
  `web_ui/frontend/src/data/permissionVocab.js` (+ `SessionSidebar.jsx`).
  Every other cited source file is unchanged between the trees.
- `[MEASURED]` read from the tree today. `[INFERRED]` reasoned from measured facts. `[PLAN]` to build.

## The model (operator-fixed; this document operationalises it, it does not redesign it)

1. A resource defines a VOCABULARY of named entries (areas/operations), not a rank ladder.
   `git`: `read`, `commit_on_feature_branches`, `commit_all_branches`, `push`;
   `filesystem`: `read`, `write`; `container`: `use`; `network`: `use` (+ `outbound` later);
   `host_bash`: `use`; `ee_solver`: `use`; proposals for `mcp`, `ci`, `credential`, `visual` in §3.
2. Each entry carries its OWN three-way policy: `deny` | `ask` | `allow`. No entry is named `ask`.
   No rank, no cross-grain monotonicity, no `{level, policy}` threshold.
3. A tool call declares `resource:entry` (e.g. `git:push`). The gate checks THAT entry's policy
   directly: `deny` -> refuse, `ask` -> prompt (worker context: deny for now), `allow` -> permit.
4. The workspace ceiling stays BINARY per resource (S3 model, unchanged).
   The host-execution switch stays a SEPARATE workspace gate for host placement.
   `host_bash` is ONE tool with ONE gate and ONE entry (`use`).
5. The EE solver is its OWN resource (`ee_solver`, entry `use`), not borrowing `host_bash`.
   S1's per-grain ordering and S2's `{level, policy}` pair + "ask -> lowest non-banned tier"
   are a STEPPING STONE and are superseded.

Correction recorded (do not delete the old docs; they are history):
`[S3]` `docs/engineer-plan-2026-12-18-resource-arc.md:15` ("slice 1 keeps borrowing `host_bash:allow`
(the solver already does)") and `:38` ("truly 'gated' rather than borrowed from `host_bash`");
`[S3]` `docs/w11-resource-scope-and-two-axis-plan-2026-12-18.md:17` ("A solver runs on the host under
grain `host_bash`"), `:111-112` ("Borrowing `host_bash` makes a solver indistinguishable from a shell
command in the same audit row ... hands the session every other `host_bash` ..."), `:121` (D-b1) and
`:181` already recommended the dedicated grain. The code agrees with the older docs today:
`[DEV=S3]` `tools/host_solver_tool.py:510-513` — `required_categories = ["host_bash:allow"]` with the
comment "a solver run spends the `host_bash` grain". That is the borrow this slice retires.

## 1. Storage schema

### 1.1 Session grants: nested `{resource: {entry: policy}}` (recommended)

Recommend NESTED, per resource, entry -> policy:

    {"git": {"read": "allow", "commit_on_feature_branches": "allow",
             "commit_all_branches": "deny", "push": "ask"},
     "filesystem": {"read": "allow", "write": "ask"},
     "host_bash": {"use": "deny"}}

Against flat `"resource:entry"` keys (`{"git:push": "ask"}`):

- The ceiling is per RESOURCE (`{resource: bool}`) and the UI renders RESOURCE cards; a nested map
  makes "every entry of git" a one-key lookup instead of a prefix scan with a separator that a
  user-defined resource name could collide with. `[INFERRED]`
- `security/resource_catalog.py` and `agent/config/resource_catalog.py` are already keyed by resource
  name (`catalog_entry(name)` `[S3]` `agent/config/resource_catalog.py:219`), and the session store
  normalises per resource (`_normalize_session_permissions` `[DEV=S3]`
  `thoughtmachine/permission_store.py:227`). Nesting means one storage key per resource and NO new
  key grammar to validate. `[INFERRED]`
- A malformed entry is attributable to a resource without parsing. `[INFERRED]`
- Cost: one level of dict parsing on read, already the shape S2 stores for non-allow grains
  (`_NESTED_KEYS = {"level", "policy"}` `[S3]` `security/permission_axis.py:113`). `[MEASURED]`

Where it lives: unchanged — the sidecar
`<vault>/workspaces/<ws>/sessions/<sid>/permissions.json` (`[DEV=S3]`
`thoughtmachine/permission_store.py:150-163`), which is the SOLE grants source; session metadata is
not a grants holder (`[DEV=S3]` same file, module docstring `:1-25`). `[MEASURED]`

### 1.2 What ABSENT means: deny, and defaults are written EXPLICITLY

Recommendation: **absent = deny** (fail closed, per resource and per entry).

- Today the opposite is true in one place and it is the trap to remove: an EMPTY sidecar returns `{}`,
  and the gate then builds `SessionPermissions(**{})`, whose pydantic defaults are WIDER than deny —
  `git`/`filesystem` default to `read` (`[DEV=S3]` `thoughtmachine/permission_store.py:44-52`,
  and `coerce_resource_permissions` keeps a known unusable key so the default can never refill it,
  `[S3]` `security/resource_catalog.py:367-373`). `[MEASURED]`
- Under the new model every grant that is meant to be a permit is a stored `allow`. Therefore the seed
  primitive (`seed_session_permissions_if_absent` `[DEV=S3]` `thoughtmachine/permission_store.py:461`)
  writes the FULL explicit entry map at session creation instead of `{}`; the value written is the
  safe default (deny everywhere) plus whatever the create path deliberately grants. Absent entry ->
  deny, absent resource -> deny, absent sidecar -> the existing raise -> all-banned. `[PLAN]`

### 1.3 Workspace ceiling: `{resource: bool}`, unchanged from S3

`[S3]` `agent/config/resource_catalog.py:236-332` `validate_workspace_permissions` already enforces
exactly this: a real bool per resource; a nested (policy-bearing) ceiling value is refused BY NAME
(`:276-286`, message `CEILING_BINARY_REFUSAL` `[S3]` `security/permission_axis.py:597`); `container`
is boolean-only; `docker` is a legacy alias read through the single parser (`normalize_ceiling`
`[S3]` `security/permission_axis.py:501`); a level BOUND or an `ask` ceiling is refused rather than
turned into a permit (`CEILING_ASK_REFUSAL` `:605`, `CEILING_BOUND_REFUSAL` `:614`,
`CEILING_UNKNOWN_REFUSAL` `:623`). Stored at `workspaces/<id>/config.json` top-level `permissions`.
`[MEASURED]` The ceiling is NOT re-shaped by this model: `True` = "this resource is not blocked here",
which grants nothing; `False` = every entry of the resource is denied.

### 1.4 Migration: legacy value -> entry map, per resource, NEVER widen

One table, `LEGACY_ENTRY_EXPANSION[resource][legacy_value] -> {entry: policy}` `[PLAN]`.

- **Scalar level** (e.g. `git: "write"`, `filesystem: "read"`, `host_bash: "allow"`,
  `network: "outbound"`, `mcp: "full"`, `credential: "use"`, `visual: "view"`, `ci: "read"`):
  expand to the entries that level actually granted TODAY, `allow` on each — e.g.
  `git: "read"` -> `{read: allow}`; `git: "write_on_feature_branch"` -> `{read: allow,
  commit_on_feature_branches: allow}`; `git: "write"` -> `{read, commit_on_feature_branches,
  commit_all_branches}` all `allow`. `push` is deliberately NOT granted by `git: write`: today `push`
  needs `git:write` AND `network:outbound` (`[DEV=S3]` `tools/git_write_tool.py:213-223`), so the
  migration must leave `git:push` absent. That is the "never widen" rule made concrete. `[MEASURED]`
- **`{level: L, policy: P}` pair**: the policy P applies to EVERY entry that level L granted — NOT to
  "the lowest non-banned tier". `{level: "write", policy: "ask"}` on git becomes
  `{read: ask, commit_on_feature_branches: ask, commit_all_branches: ask}`; `{level: "read",
  policy: "deny"}` becomes `{read: deny}`. `deny` never becomes `allow`. `[PLAN]`
  This is a real change of meaning from S2 (`migrate_legacy_ask` `[S3]` `security/permission_axis.py:332`
  folds a bare `ask` onto `to_wire(lowest_non_banned_tier, POLICY_ASK)` — one tier, one prompt).
- **Legacy bare `"ask"`**: today a LEVEL, not a policy (`PROMPT_LEVEL = "ask"` `[S3]`
  `security/permission_axis.py:110` — the level/policy spelling collision is the reason this model
  exists). Migrate to the `ask` POLICY on the entries a bare ask could have meant for that resource:
  `git: "ask"` -> `{read: ask}`; a single-entry resource (`host_bash`, `container`, `ee_solver`) ->
  `{use: ask}`. It never becomes `allow`. `[PLAN]`
- **Bools (container)**: `container: true` -> `{"use": "allow"}`; `container: false` -> absent
  (deny). Because the container vocabulary has ONE entry today there is no widening ambiguity.
  `[MEASURED]` for the bool form (`container: [true, false]` `[S3]` `web_ui/frontend/src/data/permissionVocab.js:22`).
- **Legacy aliases** already in one table and reused unchanged: `LEGACY_VALUE_ALIASES`
  (`write_feature_branches -> write_on_feature_branch`, `full -> write`) `[S3]`
  `security/resource_catalog.py:259`; `git_read`/`git_write` folding in
  `_normalize_session_permissions` `[DEV=S3]` `thoughtmachine/permission_store.py:262-272`.
- **Ceiling legacy aliases** (S3, unchanged): `WORKSPACE_CEILING_VOCAB` `[S3]` `resource_catalog.py:277`,
  `WORKSPACE_CEILING_ALLOW_TOKENS` `:240`, `CEILING_DENY_TOKENS` `:255`,
  `docker` -> `container` in `validate_workspace_permissions`. `[MEASURED]`

### 1.5 Where the migration runs, and its report line

Three layers, one shared function, all fail-closed `[PLAN]`:

1. **Validator coercion** — `coerce_resource_permissions` (`[S3]` `security/resource_catalog.py:359`),
   which every session write AND read already passes through (`[DEV=S3]`
   `permission_store.py:227-274`, `:418`). It accepts an entry map as-is and expands a legacy
   scalar/pair through `LEGACY_ENTRY_EXPANSION`, so the disk is migrated on first sight.
2. **Vault migrate script** — a sibling of `scripts/vault_workspace_permissions_migrate.py`
   (`[S3]` docstring `:1-62`): dry-run default, `--apply` writes after a byte-exact
   config.json.bak-<14 digits> backup copy of the workspace config, vault-root resolution `--vault-root` ->
   `THOUGHTMACHINE_VAULT_ROOT` -> `~/.thoughtmachine`, exit codes 0/2/3. It already reduces a
   workspace ceiling through `normalize_ceiling` (`scripts/vault_workspace_permissions_migrate.py:94`) and prints the report as `"  ! %s"` (`scripts/vault_workspace_permissions_migrate.py:107`).
   The session-grant migrator adds one named report line per rewrite:
   `<resource>: <legacy value> -> {<entry>: <policy>, ...} (expanded; entries not named stay deny)`.
3. **vault_repair finding** — a new category beside the existing ones (`[S3]`
   `thoughtmachine/vault_repair.py`: `legacy_permission_key` `:668`, `legacy_ceiling_value` `:712`,
   `unknown_nested_key` `:689`), named `legacy_entry_map` and reported per file per resource, so a
   read-only inspection surfaces un-migrated grants without writing. `[PLAN]`

### 1.6 Round-trip / parity receipt

A test that, for every resource and every legacy value, asserts
`migrate(legacy) -> write -> read == migrate(legacy)` byte-for-byte (sorted JSON), and that
`migrate(legacy)` is entry-wise ⊆ `{entries the legacy value permitted today}` (never widen).
Closest existing precedent: `tests/test_ceiling_roundtrip`-style pins in
`tests/test_permission_axis.py`, `tests/test_policy_axis_slice2.py`, `tests/test_two_axis_policy_deny_wire.py`.
`[PLAN]`

## 2. Tool requirement declaration

**Format.** The existing `"category:value"` string list becomes a `"resource:entry"` list. The
declaration point does NOT move: `ToolBase.required_categories: ClassVar[List[str]]`
(`[DEV=S3]` `tools/base.py:109`) and the classmethod override
`get_required_categories(cls, params)` (`:154-169`) for per-operation declarations. `[MEASURED]`

- **Static** (whole-tool): `["filesystem:read"]` `[DEV=S3]` `tools/read_file_tool.py:26`;
  `["filesystem:write"]` `tools/apply_edits.py:346`; `["container:use"]` (today
  `["container:true"]` `tools/container_control.py:139`); `["host_bash:use"]` (today
  `["host_bash:allow"]` `tools/host_bash_tool.py:109`); `["ee_solver:use"]` (today
  `["host_bash:allow"]` `tools/host_solver_tool.py:513`). `[MEASURED]`
- **Per-operation** (one call, different entries): `tools/git_write_tool.py:213-223` is already the
  shape — `clone`/`push` -> `["git:write", "filesystem:write", "network:outbound"]`, other writes ->
  `["git:write", "filesystem:write"]`, no params -> `["git:write"]`. Under the model:
  `push` -> `["git:push", "filesystem:write", "network:outbound"]`; `commit` ->
  `["git:commit_all_branches", "filesystem:write"]` (the feature-branch narrowing stays tool-side,
  exactly as `write_on_feature_branch` is enforced today per the comment at
  `thoughtmachine/host_port.py:104-131`). `[MEASURED]`/`[PLAN]`
- **Multiple requirements per call**: ALL must pass (already the loop semantics of
  `check_required_categories` `[S3]` `security/security_gate.py:1729-1808`), and
  `["container:use", "filesystem:write"]` at `tools/container_control.py:362` is the live example.
  `[MEASURED]`
- **Validation against the served vocabulary, fail closed.** Today the opposite happens: a
  requirement with no `":"` is SKIPPED (`[S3]` `security_gate.py:1729-1731`), which is why both
  `host_bash_tool.py:95-99` and `host_solver_tool.py:510-512` carry comments insisting the value
  part is mandatory. An unknown category is refused at call time (`security_gate.py:1738-1739`). The model moves the
  first check to IMPORT time: every declared `resource:entry` must exist in the vocabulary the gate
  serves, otherwise the tool fails closed and is not registered. `[PLAN]`
- **Where it is enforced**: the dispatch call site is `agent/core/tool_executor.py:860`
  (`check_required_categories(...)`), with a late-bound module global wired at `:103/:116/:171/:180/:192-193`,
  a credential re-check at `:1047-1050`, and the worker-side call at
  `tools/workspace/worker_thread.py:10076-10077` (import `:8061-8069`);
  `is_worker_context` comes from `agent/core/tool_executor.py:853-865`. `[MEASURED]`

## 3. Vault `resources` JSON schema

Today's nearest artefact is the array catalog `agent/config/resource_catalog.json`
(`[DEV=S3]`, seeded to `~/.thoughtmachine/system/resource_catalog.json`,
`web_ui/backend/server.py:5020-5028`) whose 11 entries carry `name`, `display_name`, `description`,
`permission_grain_set`, `execution_mode`, `container_image`, `dockerfile_reference`, `tools`,
`risk_level`, `ui_category`, `required_workspace_switch`. `[MEASURED]`
`execution_mode` is validated to `("container", "host")` (`[S3]`
`agent/config/resource_catalog.py:106-131`) and a bad value raises rather than defaulting — the
precedent for fail-closed import.

Proposed per-resource record `[PLAN]`:

    {"name": "ee_solver", "label": "EE solver", "version": 1,
     "builtin": false,                       // true = shipped in code, false = vault-defined
     "placement": "host",                    // docker | host | sandbox
     "runs": {"kind": "command", "command": "python", "path": "solvers/ee_solver.py"},
     "workspace_switch": "allow_host_resources",   // required_workspace_switch, as today
     "vocab": {"use": {"label": "start a solver job", "ask_meaningful": false}},
     "tools": {"host_solver": "use"},        // tool/operation -> entry
     "operations": {"host_solver.run": "use"},
     "policies": ["deny", "ask", "allow"], "default_policy": "deny"}

- **identity/label**: `name` is the storage key and the `resource:` prefix; `label` is display only.
- **placement**: `docker | host | sandbox`. `host` implies the workspace switch check in the gate
  (§4 step 3), because the switch is the existing expression of "host placement is allowed in this
  workspace" (`[DEV=S3]` `tools/host_resource_policy.py:74`). `sandbox` covers the in-container
  sandboxed execution path.
- **how it runs**: either `{"kind": "command", "command": ..., "path": ...}` (as the EE solver does)
  or `{"kind": "builtin_tool", "tool": "read_file"}` for a shipped tool binding.
- **vocab entries**: per entry a `label` and whether `ask` is meaningful (`ask_meaningful`):
  `false` where the execution layer cannot prompt — `host_bash:use` (the port has no event bus and
  refuses any level but allow, `[DEV=S3]` `thoughtmachine/host_port.py:34-43`, `AUTHORIZED_VALUES`
  `:107-131`) and `ee_solver:use` for the same reason.
- **built-in vs user-defined**: built-ins are declared in code and cannot be shadowed; a
  vault-defined resource adds to the vocabulary but may not redefine a built-in name. The scope
  ladder that already implements "declared once globally, reached only by import" is
  `tools/resource_registry.py` (`[DEV=S3]`: docstring `:1-30`, `WORKSPACE_CONFIG_KEY = "resources"`
  at `:48`, `definition_revision` `:52`, `global_definition` `:72`, layer labels
  `global definition`/`workspace import`/`workspace import revision` `:40-42`). `[MEASURED]`
- **workspace import BY REFERENCE, not a grant**: the workspace holds
  `{"resources": [{"kind": "solver", "name": "python", "revision": "<hash>"}]}` — a pointer pinned to
  a content hash, re-read on every call, refusing when the definition changed. Importing a resource
  grants NOTHING; it only makes the resource usable, and the session entry policy still decides.
  `[MEASURED]` for the mechanism; `[PLAN]` to extend it from `solver` to every resource kind.
- **worked example (EE solver)**: `{"name": "ee_solver", "placement": "host",
  "runs": {"kind": "command", "command": "python", "path": "<the EE solver script>"},
  "workspace_switch": "allow_host_resources", "vocab": {"use": {"label": "run solver",
  "ask_meaningful": false}}, "tools": {"host_solver": "use"}, "default_policy": "deny"}`.
  Its tool declares `required_categories = ["ee_solver:use"]` instead of `["host_bash:allow"]`
  (`tools/host_solver_tool.py:513`), so a solver run no longer spends the shell grain and is no
  longer indistinguishable from a shell command in the audit row (the complaint recorded at
  `docs/w11-resource-scope-and-two-axis-plan-2026-12-18.md:111-112`).

**Vocabularies, including the proposed entries for the four unnamed resources** `[PLAN]`:

| resource | entries | notes |
|---|---|---|
| `git` | `read`, `commit_on_feature_branches`, `commit_all_branches`, `push` | `push` was never a git level; it stays an explicit entry |
| `filesystem` | `read`, `write` | today's levels minus `ask`/`banned` |
| `container` | `use` | legacy bool ceiling/level; ask meaningful: no (docker lifecycle cannot prompt) |
| `network` | `use`, + `outbound` later | today `network:outbound` is required by push/clone and MCP-over-HTTP |
| `host_bash` | `use` | ONE tool, ONE gate, ONE entry |
| `ee_solver` | `use` | its own resource; correction to the arc |
| `mcp` | `connect`, `call` | today `mcp:connect` (stdio, `tools/mcp_manager.py:261`) and `mcp:full`; `full` -> `{connect: allow, call: allow}` |
| `ci` | `read`, (`comment` reserved) | today `ci:read` only (`tools/ci_read_tool.py:176-179`) |
| `credential` | `use` | today `credential:use` is the ONLY consulted value (`web_ui/frontend/src/data/permissionVocab.js:30-35` notes `credential:read` is consulted nowhere) |
| `visual` | `view` | today `visual:view`; `ask` is meaningful here (a screenshot prompt is a real prompt) |

## 4. Gate evaluation order

One entry point does four checks in this order, first refusal wins `[PLAN]`:

1. **Vocabulary**: the declared `resource:entry` must exist in the served vocabulary. Unknown
   resource or unknown entry -> refuse, no prompt. (Today: unknown category refused at
   `[S3]` `security/security_gate.py:1732-1735`; the malformed-requirement SKIP at `:1729-1731` is
   removed.)
2. **Workspace ceiling** (binary, per resource): `False` -> refuse, NO prompt. Justification: the
   ceiling is workspace policy, not a session choice — prompting would offer the user a permit the
   workspace forbids, and a prompt that can only be answered "no" is a false affordance. Today's
   ordering already does this: the ceiling is applied in `get_effective_permissions`
   (`[S3]` `security_gate.py:1051`) via `apply_workspace_ceiling` (`:257`), and the prompt path is
   only reached when the post-ceiling disposition is `PROMPT` (`:1803-1807`). The ceiling refusal
   messages already name the ceiling layer (`_denial_clause` `:665`, `_ceiling_denial_note` `:808`,
   `_session_exceeds_ceiling_message` `:921`).
3. **Host-execution switch**, only when the resource's placement is `host`: the workspace
   `allow_host_resources` must be `true` (`[DEV=S3]` `tools/host_resource_policy.py:64-74`), else
   refuse — again with no prompt, for the same reason (it is a workspace gate, and the host port
   cannot prompt: `[DEV=S3]` `thoughtmachine/host_port.py:34-43`). The refusal is already worded
   once: "Host execution is disabled for this workspace (allow_host_resources=false)"
   (`[DEV=S3]` `tools/host_solver_tool.py:657`; same switch at `tools/ci_read_tool.py:239-255` and
   `tools/git_info_tool.py:581-615`). The UI already shows this as a separate badge state
   (`host_bash_state`: `live`/`armed`/`capped`/`off`, `[S3]` `security_gate.py:625`).
4. **Session entry policy**: absent -> deny; `deny` -> refuse; `ask` -> prompt; `allow` -> permit.
   `ask` in WORKER context is DENY today and stays deny: `[S3]` `security_gate.py:1810-1815`
   ("ask requires interactive approval; not available in worker context"), reached because
   `is_worker_context` is threaded from `agent/core/tool_executor.py:853-865` into
   `check_required_categories(..., is_worker_context=...)` (`:860`). A null event bus denies the
   same way. `[MEASURED]`

**Effective permissions / UI payload** `[PLAN]`: the REST `effective_permissions` map becomes the
per-entry policy map `{resource: {entry: policy}}`; the response carries, beside it, the ceiling
`{resource: bool}` and the host switch bool (plus the existing `host_bash_state` chip). The flat
one-token-per-grain projection and its `policies` sidecar
(`[DEV=S3]` `web_ui/backend/session_routes.py:438-479`, consumed at `:554`, `:644`, `:953`,
`web_ui/backend/workspace_routes.py:1611`, `web_ui/backend/config_manager.py:1133-1189`) are retired
with the levels, because a policy map IS the flat form. The frontend mirror
`SESSION_RESOURCE_VOCAB` and `PERMISSION_RANK_ORDER`
(`[S3]` `web_ui/frontend/src/data/permissionVocab.js:19-55`) become a per-entry three-state select;
`grainLevel`/`serializeGrain` (`:128-137`) lose their reason to exist.

## 5. Symbols retired, and in which slice

Slice N+1 (gate + storage rewrite) `[PLAN]`:
- `needs_prompt(required, granted_level, policy)` (`[S3]` `security/permission_axis.py:394`) and its
  dispositions `DISPOSITION_ALLOW/PROMPT/DENY` (`:389-391`): SUPERSEDED by a direct entry-policy
  lookup. Delete with the gate loop that calls it (`security_gate.py:1757`).
- S2's `to_wire`/`from_wire` pair (`:557`/`:573`) and `_NESTED_KEYS` (`:113`): the pair is accepted
  on READ as a legacy shape only (migration), never emitted again; delete once the migrate script
  reports no legacy pair left.
- `migrate_legacy_ask` (`:332`), `lowest_non_banned_tier` (`:312`), `PROMPT_LEVEL` (`:110`): SUPERSEDED
  by `LEGACY_ENTRY_EXPANSION` (§1.4). `PROMPT_LEVEL`'s spelling collision with `POLICY_ASK` (`:92`)
  disappears with the levels.
- `effective_level` (`:367`), `clamp_to_ceiling` (`:476`), `_ceiling_permits` (`:454`): re-expressed
  per entry; the ceiling comparison stops being a level comparison.

Slice N+2 (after the last rank consumer is gone) `[PLAN]`:
- `level_satisfies(grain, required, allowed)` (`[S3]` `permission_axis.py:163`), `GRANT_LEVEL_TIERS`
  (`[S3]` `security/resource_catalog.py:154`) and `tier_rank` (`:178`), `GRANT_LEVEL_RANKS`
  (`:189-206`), `GIT_BREADTH_RANKS` (`:295+`, used by `vault_repair`), `KNOWN_LEVELS`
  (`permission_axis.py:119`), and every rank table in the frontend
  (`permissionVocab.js:40-55`). `GRANT_LEVEL_RANKS` is already annotated as surviving only for
  display (`resource_catalog.py:87-92`); under the model there is nothing to order, so the display
  order goes too.
- `WORKSPACE_CEILING_VOCAB` (`resource_catalog.py:277`) and the legacy ceiling aliases: kept until
  the migrate script reports no workspace left un-migrated, then deleted.
- The host-port grade vocabulary `AUTHORIZED_VALUES` (`[DEV=S3]` `thoughtmachine/host_port.py:107-131`)
  collapses to "the entry's policy must be `allow`".

**Tests that break** (files that pin these symbols, `[S3]` tree):
`tests/test_permission_axis.py`, `tests/test_policy_axis_slice2.py`, `tests/test_level_rank_completeness.py`,
`tests/test_git_write_wofb.py`, `tests/test_credential_resource_grain.py`,
`tests/test_credential_grain_seam.py`, `tests/test_visual_grain_closure.py`,
`tests/test_visual_tool_contract.py`, `tests/test_ceiling_map_completeness.py`,
`tests/test_ceiling_binary_slice3.py`, `tests/test_gate_catalog_migration.py`,
`tests/test_workspace_permissions.py`, `tests/test_permission_hierarchy.py`,
`tests/test_two_axis_policy_deny_wire.py`, `tests/test_session_grants_canonical_pins.py`,
`tests/test_session_permissions_collapse_fix.py`, `tests/test_session_permissions_restart_fix.py`,
`tests/test_session_switch_preserves_grants.py`, `tests/test_git_write_filesystem_binding.py`,
`tests/test_workspace_permission_vocab_unification.py`, `tests/test_security_defaults.py`,
`tests/test_permission_store.py`, `tests/security/test_gate_import_order.py`,
`tests/security/test_security_gate.py` (`TestCheckRequiredCategoriesHostBash`),
`tests/security/test_ceiling_prompt_gating.py`, `tests/security/test_ceiling_denial_messages.py`,
`tests/test_risk_model.py`, `web_ui/frontend/src/components/__tests__/permissionVocab.test.jsx`.
`GRANT_LEVEL_RANKS` pins: `tests/test_workspace_permissions.py`, `tests/test_visual_grain_closure.py`,
`tests/test_credential_grain_seam.py`, `tests/security/test_gate_import_order.py`,
`permissionVocab.js` + its test. `migrate_legacy_ask` pins: the nine files listed above plus
`tests/test_permission_hierarchy.py`. `lowest_non_banned_tier`: no test names it directly. `[MEASURED]`

## 6. Parity and absence receipts

- **What is served to the UI**: the vocab. Today the endpoint is
  `resource_catalog_endpoint` (`[DEV=S3]` `web_ui/backend/server.py:5020-5028`) serving
  `agent/config/resource_catalog.json`, and a workspace payload embeds the same array
  (`web_ui/backend/workspace_routes.py:4005-4031`). Under the model the served payload is the
  vocabulary + per-entry label + `ask_meaningful`, i.e. exactly the storage keys and the declaration
  keys. Pins: `tests/test_resource_catalog_endpoint.py`, `tests/test_resource_catalog_single_store.py`,
  `tests/test_schema_manifest_resource_catalog_seed.py`, `tests/test_resource_catalog.py`,
  `tests/test_resource_catalog_grain_projection.py`. `[MEASURED]`
- **One test pinning served vocab == tool declarations == storage keys** `[PLAN]`: walk every
  registered `ToolBase` subclass, collect `get_required_categories` (with a params probe per declared
  operation), collect the served vocabulary, collect the keys the store will accept, and assert the
  three sets are equal (and that the frontend `SESSION_RESOURCE_VOCAB` mirror equals them).
  Nearest existing pins: `tests/test_r13_step6_vocabulary_closure.py`,
  `tests/test_workspace_permission_vocab_unification.py`, `tests/test_credential_resource_grain.py`,
  `tests/test_level_rank_completeness.py` (end-to-end through the real gate).
- **A resource/entry with no tool is shown unavailable**: the catalog already represents tool-less
  resources — `network`, `mcp`, `tty`, `jtag` carry `tools: []` — so "no tool declares this entry"
  is a displayable state, not an error. The vocab endpoint must mark such an entry
  `unavailable: true` and the gate must still accept a *declared* entry with no tool (a policy for it
  is inert), while a *tool* that declares an undeclared entry fails closed. `[MEASURED]` for the
  tool-less rows, `[PLAN]` for the flag.
- **A tool requiring an undeclared entry fails closed at IMPORT time** `[PLAN]`: at tool
  registration each declared `resource:entry` is resolved against the served vocabulary; a miss
  refuses the tool with the resource and entry named. Precedent for loud import-time validation:
  `_validate_execution_mode` (`[S3]` `agent/config/resource_catalog.py:112-131`) raises on a bad
  `execution_mode` rather than defaulting. The current tree has the OPPOSITE behaviour for a
  malformed requirement (`security_gate.py:1729-1731` skips it), and two tools carry comments
  documenting that hazard (`tools/host_bash_tool.py:95-99`, `tools/host_solver_tool.py:510-512`).

## 7. Signalling / async status

All of this is `[PLAN]` for the entry-policy work; nothing here is built in this slice. Verified
against the tree:

- `SignalBus` is IN-PROCESS ONLY: one lock and one condition variable for the whole bus; "not
  cross-process ... refused at the door" (`[DEV=S3]` `tools/signal_bus.py:24-27`, `:55-63`).
- No durable mailbox: channels keep a monotonic `seq` and the LAST payload only, "not a queue"
  (`tools/signal_bus.py:16-18`); `tools/signal_tool.py:1-25` — "a signal is a doorbell, not a
  mailbox", payload refused over `PAYLOAD_BOUND_BYTES = 2048` (`:37`), `MAX_CHANNELS = 8` (`:40`),
  `MAX_SECONDS = 300.0` (`:44`).
- No general resource join tool: the two signal tools declare `required_categories = []`
  (`tools/signal_tool.py:50`, `:135`) and carry no resource/entry requirement. A worker join is a
  registry wait — `WorkerJobRegistry.wait_for_change` (`[DEV=S3]` `tools/workspace/job_registry.py:471`),
  used at `tools/workspace/worker_thread.py:11851`/`:11862`. `[MEASURED]`
- Tool on/off stays independent of permission mode: permission policy decides whether a call is
  permitted; whether the tool is registered is a separate surface
  (`tools/capability_registry.py:14`). `[PLAN]`
- Worker-context `ask` forwarding is still DENY (`[S3]` `security_gate.py:1810-1815`); forwarding a
  worker prompt to the user is `[PLAN]` and NOT part of this model.
- `wait_for_change` is a single process-global condition variable, not per resource
  (`tools/workspace/job_registry.py:74`, `:491`). `[PLAN]` to scope per resource if the model ever
  needs it.

## OPEN QUESTIONS FOR RULING

- Q1 Session grant key shape: nested `{resource: {entry: policy}}` vs flat `"resource:entry"` keys.
  Default: **nested `{resource: {entry: policy}}`**.
- Q2 What does an absent entry/resource mean? Default: **deny, always fail closed**; session
  defaults are seeded as explicit `allow`/`deny` values, never implied.
- Q3 Entries for `mcp`, `ci`, `credential`, `visual`. Default: **`mcp`: `connect` + `call`;
  `ci`: `read` (`comment` reserved); `credential`: `use`; `visual`: `view`**.
- Q4 Is `ask` allowed on single-entry resources (`host_bash`, `container`, `ee_solver`)? Default:
  **the value is storable but not offered** — `ask_meaningful: false`, because the host port and
  container path cannot prompt (`host_port.py:34-43`); the gate refuses `ask` there as today.
- Q5 Do legacy levels keep a display-only order? Default: **no** — no rank table survives, not even
  for display; the UI shows named entries with a three-state control.
- Q6 Does migration edit stored data in place or leave it to a script? Default: **both, one function
  two callers** — coerce-on-read/write in `coerce_resource_permissions` (so nothing is ever read
  legacy), plus a dry-run-default `--apply` migrate script for the bulk rewrite, plus a read-only
  `vault_repair` finding named `legacy_entry_map` that names what would change.
- Q7 Does a legacy `git: "write"` grant `git:push`? Default: **no** — the expansion is exactly the
  entry set the legacy value permitted; `push` stays absent until granted explicitly.
- Q8 Does the workspace ceiling gain any per-entry axis? Default: **no** — ceiling stays
  `{resource: bool}`, exactly as S3.
- Q9 Is the host switch a ceiling row or its own gate? Default: **its own workspace gate**
  (`allow_host_resources`), evaluated at step 3 only for `placement: host`.

## 10. RULINGS (operator, 2026-12-20)

Every OPEN QUESTION above is ruled; where a ruling and an earlier section disagree, the ruling wins.

- **Q1** nested `{resource: {entry: policy}}` accepted — a flat `"resource:entry"` key is not a storage shape.
- **Q2** absent = deny, always; session defaults are seeded EXPLICITLY, never implied.
- **Q3** `mcp` = `connect` + `call`; `ci` = `read` (`comment` reserved, not offered); `credential` = `use`; `visual` = `view`.
- **Q4** `ask` is storable on EVERY resource; `ask_meaningful: false` is set ONLY where the path is measured unable to prompt (§10.1).
- **Q5** no display rank: no order table survives, not even for display.
- **Q6** coerce-on-read/write PLUS a dry-run-default `--apply` migrate script PLUS a read-only `vault_repair` finding named `legacy_entry_map`.
- **Q7** a legacy `git: "write"` does NOT grant `git:push`; push stays absent until granted by name.
- **Q8** the ceiling stays `{resource: bool}` — no per-entry axis.
- **Q9** the host switch is its own workspace gate (`allow_host_resources`), evaluated at step 3 for `placement: host` only; it is not a ceiling row.

### 10.1 Correction 1 — `ask` at the host port, MEASURED (main checkout `f7e44ceb`)

Q4's default said only that the port "cannot prompt". Measured, the refusal is a VALUE refusal, and
gate approval is not threaded anywhere:

- **No raw disk re-read on this path.** `_resolve_permissions` returns a caller-injected
  `effective_permissions` FIRST (`thoughtmachine/host_port.py:712`) and falls back to
  `get_effective_permissions(...)` — the gate's disk mode — only when that argument is `None`
  (`:733`). `tools/host_bash_tool.py:386` injects `effective_permissions=self.effective_permissions`,
  the same dict it read its grain from (`:329`); `tools/host_solver_tool.py:688` injects it the same way.
- **Approval is not threaded to the port.** `host_run()` / `host_run_async()` take no `approved`
  argument (the only `approval` in `host_port.py` is the docstring, `:36-45`). Step (5) (`:1091`)
  authorizes on the grant VALUE alone: `granted not in AUTHORIZED_VALUES[grain]` (`:1124`) with
  `AUTHORIZED_VALUES["host_bash"] == frozenset({"allow"})` (`:113`). An `ask` grant is refused BY
  NAME ("this port cannot prompt ... an 'ask' grant has nowhere to go"), so an approval obtained
  upstream is still refused: no approval promotes a grant.
- `ask_meaningful` from that measurement: `host_bash` = `false` (the port refuses `ask` by value,
  `:113`/`:1124`); `ee_solver` = `false` (`if grain != "allow"` refuses in-tool,
  `host_solver_tool.py:660`, then the port refuses again); `container` = `false` (`needs_prompt`
  returns ALLOW for a boolean granted level BEFORE consulting the policy,
  `security/permission_axis.py:438-439`).
- **`[PLAN]`** — ask-for-`host_bash` cannot ship until the port accepts a gate-approved call (an
  explicit, audited approval receipt on `host_run()` / `host_run_async()`) and `needs_prompt`
  honours `POLICY_ASK` above its boolean short-circuit. Until then `ask` is storable everywhere and
  offered nowhere.

### 10.2 Correction 2 — RULED: NO cross-entry implication

No entry implies another, in either direction. The TOOL declares the narrower entry when it
applies: commit on a feature branch declares `git:commit_on_feature_branches`, commit on a
protected branch declares `git:commit_all_branches`; `commit_all_branches: allow` does NOT satisfy a
`commit_on_feature_branches` requirement. Per-entry policy stays literal, and the branch-type
decision stays in the tool — where today's WOFB logic already lives.

### 10.3 Correction 3 — migration report line; clone/fetch/pull map

The migration report MUST name `git: push not granted — legacy git:write did not imply it`. Map:
`clone` -> `git:read` + `filesystem:write` + `network:outbound`; `fetch` / `pull` -> `git:read` +
`network:outbound` (`[PLAN]` in N+1 — no tool declares them today; `tools/git_write_tool.py:222-223`
declares `git:write` + `filesystem:write`, plus `network:outbound` for clone/push only).

### 10.4 RULING (main agent, 2026-12-21) — a stored `ask` on an `ask_meaningful: false` resource REFUSES

A stored `ask` policy on a resource whose `ask_meaningful` is `false` (`host_bash`, `container`,
`ee_solver`) REFUSES at layer `"entry_policy"` with a reason naming `ask_meaningful:false`. No prompt
is ever shown for those entries, because the underlying layer cannot honour an approval (the host port
refuses on the grant VALUE alone, §10.1 `thoughtmachine/host_port.py:1124`). Storing `ask` stays allowed (Q4); it is simply not
promptable. Implemented as a branch in `evaluate_entry_policy` (`thoughtmachine/security.py`) plus a
literal test. This supersedes §10.1's `[PLAN]` opening line ("ask for host_bash cannot ship until") for
this slice only.

**Ownership note**: Agent 1 supersedes the old documents (the resource arc, w11,
`design_permission_facts_ownership.md`); the arc's "the solver borrows `host_bash`" is a corrected
placeholder; the KB-alive write-time size check is a `[PLAN]` owned by Agent 1.
