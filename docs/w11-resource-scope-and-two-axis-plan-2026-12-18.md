# W11 Resource Scope Ladder and Two-Axis Gate -- design plan (2026-12-18)
> SUPERSEDED 2026-12-20 — the permission shape in this document is the retired rank/level model; it is superseded by the named-vocabulary, per-entry-policy model (each named entry carries its own deny | ask | allow). Kept as history, not authority.

## 1. Status

- **[PLAN]** read-only design pass. No product code, no KB edit, no commit.
- Date 2026-12-18, base `dev` 3994a33b, branch `docs/w11-resource-scope-plan-1218`.
- Legend: **[MEASURED]** read in this tree in this pass, cited `path:line`; **[INFERRED]** follows from measured code, no line states it; **[PLAN]** a proposal, no code exists.
- Short form below: `KB:N` is line N of `.thoughtmachine/knowledge/project/resource_model_design_2026-12-17.md`.
- Sources read: `docs/W11_NORTH_STAR.md`, `docs/DESIGN_RESOURCES.md`, `docs/resource_execution_contract.md`, `docs/design_permission_bins_shape.md`, the KB design note above, `security/permission_axis.py`, `security/resource_catalog.py`, `security/security_gate.py`, `thoughtmachine/host_port.py`, `tools/host_solver_tool.py`, `tools/host_resource_policy.py`, `infra/resource_container_manager.py`.
- Named but NOT read here: `docs/evidence/resources-ceilings.md` and `docs/evidence/resources-bindings.md` (both required by `docs/DESIGN_RESOURCES.md:4`), and item 19 of the KB ledger (`execution_tooling_limitations.md`). Nothing below rests on them.
- KB counterparts: `design_permission_bins_shape.md`, design_resource_contract.md and design_credential_resource.md do live in the workspace KB and the main checkout, but each KB copy is ignored by `.gitignore:286` (`.thoughtmachine/knowledge/project/**/*.md`, with no re-include negation for it), so the KB copy is **absent from any clone and from this worktree**. What is tracked is a page a later negation re-includes — e.g. `resource_arc_contract.md` (`.gitignore:417`) — and, for `design_permission_bins_shape`, the separate docs/ copy at `.gitignore:552` (`!docs/**design_permission_bins_shape**.md`).

## 2. Today, measured

| Claim | Cite |
| --- | --- |
| A solver runs on the host under grain `host_bash` | `tools/host_solver_tool.py:66` |
| The solver registry is a module constant: no workspace layer | `tools/host_solver_tool.py:187` |
| Grain from executor-injected `effective_permissions`; absent -> banned | `tools/host_solver_tool.py:494-496` |
| Workspace kill switch fails closed; the solver refuses any level but `allow` | `tools/host_solver_tool.py:500-502`, `tools/host_solver_tool.py:510` |
| Port admits four grains; `host_bash` only `allow`; ask refused by name | `thoughtmachine/host_port.py:107-130`, `thoughtmachine/host_port.py:34-43` |
| Preflight (1)-(9), then a fail-closed PRE audit row | `thoughtmachine/host_port.py:834-849` |
| `credential_inject=False` strips inherited credential-shaped env | `thoughtmachine/host_port.py:999-1010` |
| A grain is a category name, never `category:value` | `thoughtmachine/host_port.py:105-107` |
| Policy axis exists as `(level, policy)`, pure leaf functions, no I/O | `security/permission_axis.py:2`, `security/permission_axis.py:31-36` |
| Legacy data has NO policy axis; a scalar parses as `(level, allow)` | `security/permission_axis.py:38-43` |
| Ceiling binary; session policy ternary and may only reduce | `security/permission_axis.py:16-29` |
| A prompt only where the call could proceed (false affordance) | `security/permission_axis.py:243` |
| Ceiling vocab exists and has NO `container` key | `security/resource_catalog.py:241` |
| The gate re-reads permissions from disk at the moment of use | `security/security_gate.py:1220-1224` |
| Refusals already name the layer | `security/security_gate.py:802-814` |
| Rulings R1-R9 govern declarations, gates and records | `docs/DESIGN_RESOURCES.md:84-116` |
| The credential is the first band of work | `docs/DESIGN_RESOURCES.md:12`, `docs/DESIGN_RESOURCES.md:188` |

## 3. (a) The scope ladder: global definition -> workspace import -> session

Authority runs one way only, narrow never widen (`docs/DESIGN_RESOURCES.md:92`).

**Layer 1, global definition [PLAN].** The `SolverDefinition`-shaped record (`tools/host_solver_tool.py:103-116`)
plus the resource fields the KB names (KB:50). Today the registry is a module constant
(`tools/host_solver_tool.py:187`), so a shipped definition is global by construction, with no
per-workspace layer at all.

**Layer 2, workspace import [PLAN].** The workspace config holds a REFERENCE to a definition, never a
copy: a copy is a second declaration, and R1 demands one declaration that is an import
(`docs/DESIGN_RESOURCES.md:84`).
- definition removed or changed: the reference fails to resolve at use time and the gate refuses
  instead of substituting (R5, `docs/DESIGN_RESOURCES.md:100`); the refusal names the import layer.
- workspace drops the import: the resource is gone for that workspace although the global definition
  still exists; no session grant survives it (R8, `docs/DESIGN_RESOURCES.md:112`; O3, KB:52).
- the import lives in the workspace config file the port already reads for `allow_host_resources`
  (`thoughtmachine/host_port.py:374`) -- one read per call, never cached across calls.

**Layer 3, session grant and ceiling [MEASURED seam].** The session grant is a key of `RESOURCE_CATALOG`
(`security/resource_catalog.py:142`); the workspace ceiling is the narrower `WORKSPACE_CEILING_VOCAB`
(`security/resource_catalog.py:22-31`, `security/resource_catalog.py:241`); the gate caps session by
ceiling at enforcement time (`security/security_gate.py:1220-1224`). `docs/DESIGN_RESOURCES.md:57`
records three rows re-read at use and three that capture a snapshot -- the snapshot rows are the
counter-example, not the model.

**Moment of use [PLAN].**

| Layer | Read from | When |
| --- | --- | --- |
| global definition | code/service, by reference | every call |
| workspace import | workspace config file | every call |
| session grant + ceiling | permission store | every call |

A value captured at bind time is a snapshot, not a gate (`docs/DESIGN_RESOURCES.md:96`), and no
snapshot of authority may outlive the moment it was true (`docs/DESIGN_RESOURCES.md:28`).

Decisions:
- **D-a1** Is an import a bare reference or reference plus narrowing override? Recommendation: bare
  reference in slice 1 -- an override is a second declaration (R1), and narrowing already lives at the
  policy/ceiling layer (`security/permission_axis.py:23-29`).
- **D-a2** Global definition changed or removed under a live import: refuse at use, or re-resolve
  silently? Recommendation: refuse, naming the import layer; a silent re-resolve is a substitution (R5).
- **D-a3** May a workspace import a host-trusted definition with no credential and no operator acknowledgement? Recommendation: no -- the import is where host-trusted placement is acknowledged, since the only switch today is the workspace-wide flag (`tools/host_resource_policy.py`, `thoughtmachine/host_port.py:374`).
- **D-a4** When the import is dropped, do live attachments die at once or at the next call? Recommendation: the next call refuses; killing live work belongs to the session owner's teardown (`tools/host_solver_tool.py:324`).

## 4. (b) The two-axis gate

The seam already exists: `security/permission_axis.py:2` calls itself "the two-axis view of ONE
permission value: (level, policy)".

- levels belong to `RESOURCE_CATALOG`; the module validates and never redefines, so a new grain token
  is added in exactly one place (`security/permission_axis.py:6-11`, `security/permission_axis.py:111`);
- policy is ternary allow/ask/deny (`security/permission_axis.py:79-91`) and may only REDUCE authority
  (`security/permission_axis.py:23-29`);
- the axes are not symmetric: the ceiling is binary and carries no policy (`security/permission_axis.py:281`);
- legacy scalars parse as `(level, POLICY_ALLOW)`, and the nested form is written only for a
  non-default policy, so no stored bytes move (`security/permission_axis.py:61-68`).

**Resolution at a call site [PLAN].**
1. the definition declares ONE grain, a category name (`thoughtmachine/host_port.py:105-107`);
2. grain -> `(level, policy)` from the session grant;
3. a denying ceiling forces `POLICY_DENY`; a permitting ceiling leaves the session policy untouched,
   ask included (`security/permission_axis.py:16-22`);
4. `effective_level` is monotone non-increasing (`security/permission_axis.py:222`);
5. the port preflight order (1)-(9) is unchanged (`thoughtmachine/host_port.py:834-849`).

**The ask problem for a bare host child [MEASURED constraint].** The port has no event bus, no
pending-request queue and no interactive user, so it refuses the `host_bash` ask level by name
(`thoughtmachine/host_port.py:34-43`), and the solver refuses anything but `allow`
(`tools/host_solver_tool.py:510`). A `POLICY_ASK` there would be exactly the false affordance
`security/permission_axis.py:243` forbids. So [PLAN] ask is expressible only where the layer can
prompt: either the gate refuses ask for a placement with no prompt machinery and names the layer
(R6, `docs/DESIGN_RESOURCES.md:104`), or a prompt-capable adapter arrives later. Recommendation:
refuse now, at declaration time -- visible and fail-closed (`security/permission_axis.py:54-59`).

**Grain naming [PLAN].** Borrowing `host_bash` makes a solver indistinguishable from a shell command in
the same audit row (`thoughtmachine/host_port.py:63-71`) and hands the session every other `host_bash`
power (KB:62). Recommendation: a dedicated `resource` grain with its own vocabulary, added in exactly
one place.

**Refusal text names the layer** (R6; the enforcement form of Inv.5,
`docs/design_permission_bins_shape.md:28-31`). Precedent exists: `security/security_gate.py:802-814`
labels "workspace host-resource policy", "workspace ceiling (<level>)" and "session grant".

Decisions:
- **D-b1** Dedicated `resource` grain for solvers, or keep borrowing `host_bash`? Recommendation: dedicated.
- **D-b2** `POLICY_ASK` on host-trusted placement: refuse at declaration (recommendation) or accept and
  prompt later?
- **D-b3** Does the policy axis ride the existing session-grant record in its nested form, needing no
  migration (`security/permission_axis.py:61-68`)? Recommendation: yes.
- **D-b4** Does the workspace ceiling get a policy axis? Measured answer is no -- a ternary ceiling is
  refused (`security/permission_axis.py:281`). Confirm it stays so.

## 5. (c) Credential and network fields on a resource definition

Fields [PLAN]: `credential_ref` and `network_allowlist` (KB:50). The credential is where the capability
band and the consumption band meet (`docs/DESIGN_RESOURCES.md:12`).

**Credentials today [MEASURED].** One boolean opt-in, gated on both sides (`thoughtmachine/host_port.py:948`,
`thoughtmachine/host_port.py:967`, `thoughtmachine/host_port.py:1028`); the credential-shaped env regex
is `thoughtmachine/host_port.py:131-152`; with `credential_inject=False` inherited credential-shaped
keys are stripped from the child (`thoughtmachine/host_port.py:999-1010`). The solver passes no
`credential_inject` (`tools/host_solver_tool.py:528`) against a default of False
(`thoughtmachine/host_port.py:1273`), so a solver gets nothing today.

**Plan [PLAN].** `credential_ref` is the NAME of a vault entry, resolved at call time into that call's
child env only and never stored on the resource record; key NAMES land in the audit row (KB:56). The
session must hold the credential grain at use level, and a denying ceiling overrides it
(`security/permission_axis.py:16-22`). Revocation is a transition with an owner
(R8, `docs/DESIGN_RESOURCES.md:112`), not an absence; an attachment dies with its session (O3, KB:52),
but a solver can outlive its own session when teardown times out (KB:64) and the record must report
the survivor.

**Network [MEASURED gap].** All-or-nothing per container, `network_mode` defaulting to `none`
(`infra/resource_container_manager.py:37-39`), grain vocabulary `banned|ask|write|outbound`
(`security/resource_catalog.py:146`), no per-destination allowlist anywhere (KB:44). Plan:
`network_allowlist` is a per-resource destination list enforced at spawn, default deny, composing with
the network grain (KB:58); it belongs to the same declaration as the grain
(R1, `docs/DESIGN_RESOURCES.md:84`).

Decisions:
- **D-c1** `credential_ref` resolved inside the port or inside the adapter? Recommendation: the port --
  "any adapter that inspects permissions has become an eighth door" (KB:54).
- **D-c2** Does `network_allowlist` bind host-trusted placement? Recommendation: containerized only; a
  host child's network is the host's, and a refusal must name the layer.
- **D-c3** Is the credential grain required at declaration time or per call? Recommendation: per call
  (R4, `docs/DESIGN_RESOURCES.md:96`).

## 6. Invariants and the tests that name them

- **I1 no eighth door**: every host execution path goes through the port, and the seven-door inventory is parsed not copied -- `tests/test_host_execution_door_inventory.py`, `tests/test_host_solver_no_new_door.py` (KB:34, KB:82).
- **I2 the two-axis seam is lossless**: legacy scalars round-trip, and a prompt is offered only where
  the call could proceed -- `tests/test_permission_axis.py`.
- **I3 residual defaults have one owner** -- `tests/test_safe_defaults_single_owner.py`.
- **I4 pause and stop stay distinct on the async door**: the door carries the thread's own `pause_event`/`stop_event` by identity and invents nothing, a pause abandons the wait and leaves the child alive while a stop kills it and returns the stop receipt, and an abandoned run writes no POST row -- `tests/test_host_solver_async_no_pause.py` (13 tests), `tests/test_host_solver_session_release.py` (KB:72). Rescoped 2026-12-19: the earlier wording ("no pause or stop event") described the async door until #783 `1a77c238` gave it both.
- **I5 credentials never leak by inheritance** -- `tests/test_host_solver_credentials.py`.
- **I6 the workspace host-resource switch is the last gate** -- `tests/test_host_resource_policy.py`
  (`docs/design_permission_bins_shape.md:83`).
- **I7 a doc is versioned or it vanishes** -- `tests/test_gitignore_docs_tracking.py`,
  `tests/test_check_docs_tracked.py`.
- **I8 every citation points at a real file and a real line** -- `tests/test_verify_doc_citations.py`.
- **I9 any refusal names its layer** (R6, `docs/DESIGN_RESOURCES.md:104`), and a distinction enforced only when a flag is on is a distinction the default denies (`docs/DESIGN_RESOURCES.md:112-114`).

## 7. Open questions for the operator

1. Dedicated `resource` grain for solvers instead of borrowed `host_bash` (D-b1)? yes / no
2. Workspace import as a bare reference with no narrowing override (D-a1)? yes / no
3. A changed or removed global definition refuses at use, never re-resolves (D-a2)? yes / no
4. `POLICY_ASK` refused at declaration where no prompt machinery exists (D-b2)? yes / no
5. The workspace ceiling stays binary with no policy axis (D-b4)? confirm / change
6. `credential_ref` resolved inside the port, not the adapter (D-c1)? yes / no
7. `network_allowlist` is containerized-only in slice 1 (D-c2)? yes / no
8. Order of work: scope ladder first and credential field second -- or both in one slice?
