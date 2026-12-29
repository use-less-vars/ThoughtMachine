# Contract 10 — user-defined resources: define once, import by reference, invoke through the gate

Status: design note, 2026-12-26. Proposals are marked `[PLAN]`. Slice 1 is
HOST placement only. Files named as `<vault>/...` live under
`thoughtmachine/vault.py::vault_root()` (252); nothing here invents a path or
a symbol that is not cited.

Label: none.

---

## 1. Goal

An operator defines a **resource** ONCE, in the vault, in a single
resources.json (`[PLAN]`, at the vault root next to the existing vault
material that `vault.py::ensure_vault_structure()` 281 and
`ensure_vault_defaults` 487 already manage). A **workspace imports that
resource BY REFERENCE**, pinned to the revision it accepted. The **agent
invokes it through ONE generic tool**. Three properties, in order of
importance:

1. **One definition, no copies.** The definition is never copied into the
   workspace. The workspace stores a reference (`{name, revision, enabled}`),
   the same shape the vault already uses for
   the credential_references helper in `thoughtmachine/workspace_references.py`
   (`{"name", "imported_at"}` in
   `<vault>/workspaces/<ws_id>/config.json`) and `allowed_providers` in
   `<vault>/workspaces/<ws_id>/capabilities.json`. That module's own docstring
   is the precedent to copy: **a reference is visibility only, never a grant**
   — permission stays with the workspace ceiling (config.json['permissions'])
   and the session grants.
2. **A definition cannot widen permission.** The definition declares what it
   needs; the import may only NARROW. The ceiling stays the ceiling
   (`security/security_gate.py::apply_workspace_ceiling`; the ceiling is
   binary in `security/resource_catalog.py::WORKSPACE_CEILING_VOCAB`).
3. **The vocabulary already exists.** A user resource is an *entry* in the
   existing catalog shape, not a parallel universe. The built-in resources are
   already data, not code: `thoughtmachine/resource_definitions/*.json`
   (`ci, container, credential, ee_solver, filesystem, git, host_bash, jtag,
   mcp, network, tty, visual`) loaded fail-closed by
   `thoughtmachine/resource_definitions/loader.py::load_definitions` (125),
   with the refusal helper `_fail(source, field, message)` (121) that NAMES
   THE FIELD, and the validators `_validate` (183), `_validate_entries` (350),
   `_validate_default_policy` (371), `_validate_credentials` (388),
   `_validate_operations` (420). Contract 10 is the user-authored counterpart
   of that same file format, with the same refusal style.

---

## 2. Definition shape `[PLAN]`

Mirrors the keys the built-in definitions already carry
(`schema_version, order, name, kind, label, description, builtin,
display_only, placement, runs, entries, operations, needs, workspace_switch,
default_policy, legacy`), so one loader style serves both.

### 2.1 Identity

| field | rule |
|---|---|
| `name` | slug; one path segment — validate with `thoughtmachine.validation.validate_single_path_segment` (the same check `workspace_references.py` uses for reference names) |
| `title` | human label shown wherever `label` is shown in `security/resource_catalog.py::RESOURCE_CATALOG` |
| `schema_version` | integer, as in the built-ins |
| `revision` | **computed, never authored**: a content hash of the definition body. A `revision` written by hand is a definition error and is refused naming the field (`_fail` style) |

### 2.2 Placement

`"host"` only in slice 1. Anything else (`container`, unknown string) is
**refused at import**, naming the field `placement`. (The built-in catalog
already carries a `container` resource and `infra/resource_container_manager.py`
exists — slice 1 deliberately does not reach into it; see §6.)

### 2.3 `runs`

`argv` template (a command and its argv shape), `cwd`, `timeout`. The
execution target is host, and it reaches the host only through
`thoughtmachine/host_port.py::host_run(...)` (1446) — see §4.

### 2.4 `vocab`

Named **verbs**. Each verb carries: its argument schema, and the argv mapping
from arguments to argv. A verb is the unit a session grant can name — the
analogue of an `entry` in the built-in definitions
(`entries: [{name, label, ask_meaningful}]`, consumed into
`security/resource_catalog.py::ENTRY_VOCAB` 155).

### 2.5 `needs`

- `env`: **names only** — an allowlist of environment variable NAMES the
  definition requires, never values. (`host_port.py::_credential_names` 964 /
  `_credential_env` 1042 already treat env handling as named, capped
  (`CREDENTIAL_NAME_CAP = 8`) and pattern-checked (`^[A-Z][A-Z0-9_]*$`);
  credential-shaped env is refused unless credential injection is requested —
  keep that rule.)
- `credentials`: credential entry NAMES, as the built-in `ee_solver`
  definition already declares `needs: {"credentials": []}`.
- `workspace_switch`: bool — does this resource require the workspace-level
  host switch (`allow_host_resources`, the same switch `host_bash` and
  `ee_solver` declare via `workspace_switch` in their definition JSON, enforced
  as a check inside `host_run`)? A resource that needs it and a workspace that
  has not switched it on is a refusal, not a silent no-op.

### 2.6 `default_policy`

Grains the definition declares it needs (`host_bash`, `credential`, ... — the
keys of `security/resource_catalog.py::RESOURCE_CATALOG`). **The import may
only NARROW, never widen**: the effective policy for an imported resource is
the intersection of what the definition declares, the workspace ceiling and the
session grant. A definition asking for a grain the workspace ceiling denies is
importable but unusable — and the refusal must say so (§3).

---

## 3. Import by reference, pinned to a revision `[PLAN]`

Workspace entry, stored beside the existing references:

```
{ "name": "<resource>", "revision": "<content hash>", "enabled": true }
```

**Fail-closed validation, at import:** every check below must pass; a single
miss refuses, **names the field**, and **writes nothing**:

1. the definition exists in the vault's resources.json;
2. `revision` == the definition's current content hash (i.e. the caller
   imported a revision that is still the current one);
3. every credential name in `needs.credentials` resolves in the workspace's
   credential references (`workspace_references.py::load_credential_references`
   178 / `credential_references_report` 231, which already reports dangling
   entries with `status: "dangling"` + reason and never auto-prunes);
4. verb shapes are valid (each verb's argument schema and argv mapping parse,
   and the argv mapping produces an argv the port's own validation accepts).

**A definition change is a new revision.** The hash changes; the workspace's
pinned `revision` no longer matches. The imported workspace **refuses to call**
until it re-imports, and the refusal says exactly that — in the shape the
tree's refusals already take (field/layer named, no silent fallback):

> `resource "<name>" is imported at revision <pinned>, but the vault
> definition is now <current> — re-import the resource in this workspace
> before calling it (field: revision)`

Nothing is called with a mismatched revision, ever. There is no "use latest"
mode.

The import surface itself is the existing one:
`workspace_references.py::add_credential_reference` (260) /
`remove_credential_reference` (289) and `add_provider_reference` (402) /
`remove_provider_reference` (425), with `WorkspaceReferenceError` (91) as the
refusal type. A resource reference follows the same contract, adding the
`revision` pin and the `enabled` flag.

---

## 4. Invocation `[PLAN]`

**One generic tool.** Not one tool per resource: a single tool that takes
`{resource, verb, arguments}`, so the offered surface cannot grow by
definition-authoring.

- **Offered per verb**, into the model tool list, from the **effective
  permissions at dispatch time** — the same rule the P1 work in
  `docs/design/async-control-2026-12-26.md` §2 establishes: the
  offered surface is computed from the same gate the executor enforces
  (`security/security_gate.py::get_effective_permissions` 1079; injected into
  tool args by `agent/core/tool_executor.py` 962; the executor reads nothing
  else). A verb the grant does not allow is not offered.
- **Every call through the existing permission gate.** No side door: the
  gate's vocabulary is the `RESOURCE_CATALOG` shape
  (`security/resource_catalog.py`), the entry-level policy is the existing
  three-way `ENTRY_POLICIES = ("deny","ask","allow")` resolved by the entry
  path in `security/security_gate.py::check_atomic_operation` (~1674-1724),
  and a refusal still renders `(denied by: <layer>)`
  (`_denial_layer_label` 687 / 726).
- **Runs on host through the port.** Not a bespoke subprocess. The tool calls
  `thoughtmachine/host_port.py::host_run(command, *, workspace_id, session_id,
  grain, ...)` (1446) for a blocking run, or `host_run_async` (1705) with
  `HostRunHandle` (`poll()` 314, `wait(timeout)` 327, `kill()` 405) for a long
  one. The port keeps its fixed check order — grain authorised, ids non-empty,
  session not in another workspace, the `allow_host_resources` workspace
  switch, the effective grant authorised, `grain == "mcp"` needs
  `client_type == "mcp"`, credential-shaped env refused unless
  `credential_inject`, `credential_ref` requires the `credential` grain to be
  `use`, cwd inside the workspace root, `network_allowlist` must be empty —
  and its fail-closed audit ("no log, no action":
  `_write_audit_or_refuse` 592 refuses the call when the pre-run line cannot
  be written; `_write_audit_after_run` 600 re-raises naming what could not be
  recorded; `HostAuditUnavailable` 522).
- **One audit row per call**, written to the port's audit trail
  (AUDIT_FILENAME = "host_port_audit.jsonl", 173) carrying at least
  `{workspace, resource, revision, verb, decision, reason, elapsed}`. The
  port's existing record keys are the template: `timestamp`, `event`
  (`"pre"` 1415 / `"post"` 451,1663 / `"refused"` 637), `workspace_id`,
  `session_id`, `grain`, `argv`, `shell`, `timeout`, `cwd`, `decision`
  (`"allow"` / `"deny"`), `reason`, plus `exit_code` / `duration_ms` on the
  post line. `resource`, `revision` and `verb` are the added identity fields.
  (The separate `thoughtmachine/audit_logger.py::audit_event` 126 /
  `get_logger` 163 handler is for the application audit trail; the port's own
  file stays the host-call receipt.)

---

## 5. Receipts

Each row is a re-runnable artefact (`[PLAN]`: no test file names are invented
here; the receipt states what the artefact must do, and every named helper
exists in this tree or is marked as new).

| # | Step | Receipt (what the artefact asserts) | Existing anchor in tree |
|---|---|---|---|
| 1 | **define** | a definition in <vault>/resources.json loads; `revision` is computed from the body (author a `revision` → refused naming `revision`); a bad verb shape is refused naming the field | `thoughtmachine/resource_definitions/loader.py::load_definitions` 125, `_fail` 121, `_validate_entries` 350, `_validate_operations` 420, `DefinitionInvalid` 112 |
| 2 | **import** | import by reference stores `{name, revision, enabled}`; an unknown definition, a stale revision, an unresolvable credential name or a bad verb shape each refuse naming the field and write NOTHING (assert the workspace config is byte-identical after the refusal) | `workspace_references.py` `add_credential_reference` 260, `WorkspaceReferenceError` 91, `validate_single_path_segment` |
| 3 | **pin / drift** | change the definition in the vault → the hash changes → the imported workspace's call is refused with the "re-import before calling" message; after re-import it calls again | §3 |
| 4 | **gate** | a verb the effective grant denies is not offered and, when called anyway, is refused with `(denied by: <layer>)`; import cannot widen: a definition declaring a grain the ceiling denies stays unusable | `security_gate.get_effective_permissions` 1079, `_denial_layer_label` 687/726, `apply_workspace_ceiling`; `agent/core/tool_executor.py` 962 |
| 5 | **port** | the tool runs the verb through `host_run`; a workspace with `allow_host_resources` off is refused by the port; a cwd outside the workspace root is refused; `network_allowlist` non-empty is refused | `host_port.host_run` 1446, `_preflight` 1134, `_resolve_cwd` 774 |
| 6 | **audit** | the host-call audit file gains one row carrying workspace, resource, revision, verb, decision, reason, elapsed; if the audit line cannot be written the call is REFUSED (pre) / the post-run failure names the result that could not be recorded | `host_port._write_audit_or_refuse` 592, `_write_audit_after_run` 600, `AUDIT_FILENAME` 173, `HostAuditUnavailable` 522 |
| 7 | **call** | end to end: define → import → call a verb with a granted session → the command runs and the result is returned to the model; the same call from a session without the grant is refused by the gate, not by the tool | §4 |
| 8 | **revoke** | remove the reference (or set `enabled: false`) → the verb is no longer offered and any in-flight call refuses, naming that the resource is no longer imported in this workspace | `workspace_references.remove_credential_reference` 289 |

---

## 6. Non-goals (slice 1)

- **Container placement.** `placement` other than `host` is refused at import.
  `infra/resource_container_manager.py` and the built-in `container` resource
  exist; slice 1 does not route through them.
- **Resource-to-resource needs.** A resource may not declare that it needs
  another user resource. `needs.credentials` (an existing built-in
  declaration) is the only cross-reference, and it resolves through the
  existing credential references.
- **Network.** `network_allowlist` stays what it is in the port today: it must
  be empty — the host child's network is the host's, and there is no
  per-destination control. No slice-1 feature may imply otherwise.
- **A registry beyond the vault.** No remote/marketplace definition source:
  the vault's resources.json is the only source, read through the existing
  vault helpers (`vault_root()` 252).
- Also out: editing a definition through the UI, per-workspace overrides of a
  definition body (only the reference + `enabled` are workspace-local), and
  any automatic re-import on drift.

---

## 7. Rulings needed

1. **Vault file shape.** One vault-root resources.json holding every
   definition, or one file per resource under a vault directory (the way
   `thoughtmachine/resource_definitions/*.json` is one file per resource)? The
   per-file shape reuses that loader's per-source error messages verbatim.
2. **Hash definition.** What exactly is hashed into `revision` — the whole
   definition body canonicalised, or the invocation-relevant subset (runs +
   vocab + needs + placement)? A prose/title edit that changes the hash
   forces a re-import for nothing.
3. **Drift refusal level.** Refuse at *call* time only (import stays valid,
   §3), or also mark the reference dangling in the report, the way
   `credential_references_report` (231) marks `status: "dangling"`? Both may
   be done; which is the contract?
4. **`enabled` vs `revision`.** Is `enabled: false` a distinct state from "not
   imported" in the refusal text, or the same refusal?
5. **Grain naming for user resources.** Does a user resource appear as its own
   catalog key (a new entry in `RESOURCE_CATALOG`), or do all user resources
   gate under one grain (e.g. the `host_bash` grain they actually execute
   under)? This decides whether a workspace ceiling can allow one user resource
   and deny another.
6. **Verb ≠ entry.** Is each verb an `entry` in the catalog sense (so
   `ENTRY_POLICIES` deny/ask/allow applies per verb), or is the whole resource
   one entry and verbs are arguments? §2.4 assumes per-verb.
7. **Audit emitter.** Do user-resource calls write the port's own
   host_port_audit.jsonl row only, or additionally an
   `audit_logger.audit_event` line? One row per call is the requirement; which
   trail(s) is the question.
8. **Who may author.** Does an operator edit resources.json by hand only,
   or is there (later) a define path through the app? Slice 1 assumes
   hand-authored, vault-only.

---

## Rulings (operator, 2026-12-26) — accepted

1. **Vault file shape** — ONE FILE PER RESOURCE: `<vault>/resources/<name>.json`, reusing the built-in per-source loader validation and error messages.
2. **Hash definition** — hash the invocation-relevant subset only (schema_version, placement, runs, vocab, needs, default_policy, workspace_switch); exclude prose (title, description) so a wording edit does not force a re-import.
3. **Drift refusal level** — BOTH: the reference report marks `status: dangling` with reason `revision_stale` (same shape as `credential_references_report`), and the call refuses with the re-import message.
4. **`enabled: false` vs not imported** — distinct states, distinct messages: "resource is disabled in this workspace" vs "resource is not imported in this workspace".
5. **Grain naming** — each user resource gets its OWN grain generated from its definition (do not gate them all under `host_bash`). The served vocab endpoint and the ceiling include user resources per workspace. A definition may not shadow a built-in name.
6. **Verb ≠ entry** — per-verb entries with deny/ask/allow, matching the git model; a single-verb resource has one entry.
7. **Audit emitter** — the port's host_port_audit.jsonl row (workspace, resource, revision, verb, decision, reason, elapsed) IS the contract; no duplicate `audit_logger` row in slice 1.
8. **Who may author** — slice 1: hand-authored vault files only; an app define path is `[PLAN]`. No auto-writes to definitions.

Contract 10 stays GAP until the receipts (define → import → pin/drift → gate → port → audit → call → revoke) exist. Slice 1 is host placement only.

## Citation note (housekeeping, 2026-12-28)

Twelve citations in this document were repaired in place on 2026-12-28 at base 31fe43fc, without renumbering lines: the audit emitter and any later reference to this contract should read the repaired spans as the current ones. Three classes of defect were involved, all measured against the worktree, not assumed. (1) Two spans named something that exists under a different path: the vault-side .thoughtmachine/design/async-control-2026-12-26.md span was a shadow of a design doc whose real file is `docs/design/async-control-2026-12-26.md`; the loader span was missing its package prefix, and the real file is `thoughtmachine/resource_definitions/loader.py`, which defines `thoughtmachine/resource_definitions/loader.py::load_definitions` at line 123 (the line numbers quoted in the tables, 125/121/350/420/112, are approximate offsets into that same file and were left as written). (2) One span attributed a symbol that does not exist: credential_references is NOT a function in `thoughtmachine/workspace_references.py`; the module defines load_credential_references (line 178) and credential_references_report (line 231) over the CREDENTIAL_REFERENCES_KEY config key (line 64), which is the same config.json key the surrounding prose describes, so the citation was reduced to the file and the name moved into prose. (3) Nine spans backticked runtime filenames that are not repository paths at all — resources.json (the vault-root definition file), config.json (the per-workspace config keyed config.json['permissions'] here) and host_port_audit.jsonl (the port audit trail), plus the same filename inside a <vault> path — so they were un-backticked to prose, with no wording change; the citation gate reads a backticked token as a repo path and rightly failed them. After these edits the citation gate reports 0 failures for this document.
