# Engineer plan — the resource arc and the next sprint (2026-12-18)

Recorded by the main agent from the engineer's message of 2026-12-18, before a planned
several-hour server downtime. State anchor at recording time: `dev` = 1e91ce84 (after #764,
#766, #767, #768 landed). Everything below is [PLAN] unless it names a landed PR.
The operator's word on it: "I think his plan is good"; the operator may overrule any ruling.
The [PLAN] page with the measured evidence for the 8 rulings is
`docs/w11-resource-scope-and-two-axis-plan-2026-12-18.md` (branch
docs/w11-resource-scope-plan-1218).

## 1. Rulings on the W11 plan's 8 questions

Recommended; the operator may overrule any:

1. **Grain** — slice 1 keeps borrowing `host_bash:allow` (the solver already does); file `[PLAN]` for a dedicated `resource` grain when the two-axis gate lands. Don't widen the grain vocabulary twice.
> CORRECTED 2026-12-20 — the EE solver borrows nothing: it is its own resource with its own single use entry, gated by the binary resource ceiling and the host-execution switch.
2. **Import = bare reference, no override** — yes. A workspace imports the definition; a global change/revocation propagates at next read. No copy, no local shadow.
3. **Changed/removed global definition refuses at use** — yes, fail closed. No silent re-resolve to a different definition.
4. **`POLICY_ASK` refused at declaration where no prompt machinery** — yes. Slice 1: allow/deny only; ask comes with the policy axis UI.
5. **Workspace ceiling stays binary** — yes for slice 1.
6. **`credential_ref` resolved in the port, not the adapter** — yes. Secrets never reach the tool/adapter; the port injects at use.
7. **`network_allowlist` containerized-only in slice 1** — yes; host-trusted has no per-destination control — name it as residual.
8. **Order** — **scope ladder first** (definition registry + global → workspace import-by-ref → session grant + fail-closed resolution), then **two-axis gate + UI** as slice 2. The gate needs to know what grains/resources exist before it can be two-axis.

With those answered, the plan page becomes the implementation map for the resource arc.

## 2. The upcoming strands (in the order the engineer would run them)

### Strand A — Resources & the scope ladder (W11) — the next product arc
*What "attach a resource safely" actually is.*
- **Definition/registry**: global resource definitions (executable + arg schema, man page/`--help`, placement, credential refs, network policy, grain) → workspace imports by reference → session grant beneath ceiling; effective = min; global revoke propagates; fail-closed on change/remove.
- **First resource**: solver slice 1 exists (`host_solver_tool`, frozen `SolverDefinition`, `host_run_async`, job-id + waiter, session-close teardown). Landed since (measured at dev@6b33ebbd): async **pause/stop** on `host_run_async` (#783 `1a77c238`) and a non-blocking stdio for the async child (#803 `5ffe81d3`: the solver passes `stdio="discard"`, `tools/host_solver_tool.py:692`, so nothing is piped; the only pipe drain is still `_reap_in_background` called at `host_port.py:1504`, on `host_run`'s pause path). Next: credential refs, detach/join/wait, "sleep = join with user/signal".
- **Placement tiers**: containerized / host-sandboxed (bubblewrap/seatbelt) / host-trusted — middle tier later; today containerized and host-trusted.
- **Contract shape per resource**: definition → gate → port → audit → job → receipt → residual, recorded as a KB contract entry.

### Strand B — Two-axis permissions + kill the mode lock
- **level × policy** (allow/ask/deny), per-resource grains; effective = min(workspace ceiling, session grant, definition); UI toggles both axes; approval flow for "ask" later.
- **Remove the Engineer (locked) tool-lock** — product decision already filed (`project/product_decisions.md`): one general system-prompt family; engineer = longer range/no legwork, not a different tool set; user toggles tools freely.
- This is what makes resources truly "gated" rather than borrowed from `host_bash`.

### Strand C — Signals / waiting — one family, not four mechanisms
Pause is a signal; sleep is a join with user/signal. Pieces exist:
- pause/stop on `host_run` (sliced wait; `host_bash` pollable) — done;
- worker join/wake via registry — done (#731); solver waiter — done; completion cursor — done;
- **remaining** (measured at dev@6b33ebbd): per-job wait (`wait_for_change` takes no job id — `tools/workspace/job_registry.py:471` is one condition variable for the whole registry); a generic "run → job_id → subscribe/wait → wake" primitive so any resource can publish completion and any waiter (agent turn, worker, another resource) can wake on it; notices/expiry. **Landed:** pause/stop on `host_run_async` (#783 `1a77c238`) through the in-process bus `tools/signal_bus.py`; sleep and join wait on that bus (#791 `32fcc2bc`); STOP observed by the mirroring waits (#800, #801, #802).

### Strand D — Credentials & network (W13)
- Vault injection at use, scoped to the call; `credential_ref` resolved in the port; never exported to worker env; `credential:use` only (read is unconsulted — do not offer fake levels).
- Network allowlists per workspace/tool; containerized first; MCP already goes through the host gate.

### Strand E — KB: brief + the "alive" KB
- **Brief** (design on dev, `brief_design_2026-12-17.md`): smallest slice = optional `brief:` path key on spawn, read-first, spawn record names the file. This is the piece that reduces "I tell the agent a thousand times".
- **Alive KB** (Agent 1 design note queued): claim identity, revisions/supersession/refutation (never silent overwrite — the Jira mangling problem), conflict detection on concurrent edits, artifact freshness clock (`verified_against`), current-truth query, todo/calendar views, agent exchange items, global/workspace/session knowledge scopes. Same truth discipline as CDD.
- **KB v0.1 four items** still held until 5 field sessions (only 1–2 real field notes). Don't build on two anecdotes.
- **Housekeeping**: ORIENTATION dead link fix (+13 B, ceiling bump) + `worktree_remove` ignored-files guard ticket — Agent 1 has it prepared; **rot clock** `project/operator-dashboard.md` expires **2026-12-31** (13 days) — operator decides renew/archive; 95 gitignored KB files curation ticket; 49 worktrees cleanup once `worktree_remove` guard exists.

### Strand F — UI: "panel of things" + slice 4
- Session panel as the panel of things: workers, containers, resources (when they exist), permissions, workspace path — "where am I, what stuff do I have, what can it do"; addendums lower (second glance).
- Slices 1–3 done (containers label/collapse, worker row/chip, ConfirmDialog danger/accent, vault labels, breadcrumb truth, hydration gate). Next: two-axis controls UI, remove mode lock UI, resource rows when resources land.
- Paused vs Idle UX: after the resume re-announce fix, show draft/turn in Paused, hide Resume in Idle.

### Strand G — Truthfulness leftovers / tooling
- abandoned-handle audit row; worker-lost-spawn note (spawn may have mutated tree — check status before re-dispatch); token-cap auto-checkpoint [PLAN]; worktree_remove guard; worker `query` after completed ("not running") fix or doc; timeouts envelope fix (600 default) merged; async child on a non-blocking stdio done (#803 `5ffe81d3`: the solver passes `stdio="discard"`, `tools/host_solver_tool.py:692`, so nothing is piped; the only pipe drain is still `_reap_in_background` called at `host_port.py:1504`, on `host_run`'s pause path); check_ignore/worktree_list/branch_delete done.

## 3. Suggested next-sprint order

1. Land remaining PRs (reapply lessons, W11 plan), close #767; answer the 8 rulings (above).
2. **Scope ladder slice**: definition registry + global → workspace import-by-ref → session grant + fail-closed resolution (mostly backend + schema; no UI yet).
3. **Two-axis gate backend** + **UI toggles** + remove mode lock (they pair).
4. **Signals**: pause/stop on `host_run_async`; per-job waiter; generic completion/wake for resources; "sleep = join with user".
5. **Credentials/network** in the port for resources (slice 1 containerized allowlist; credential_ref in port).
6. **KB brief slice** (small) + alive-KB design note; operator-dashboard rot decision before Dec 31.
7. **UI panel of things** slice 4 (resource rows after step 2–3).

That is the horizon: resources are the first thing that turns all the machinery — permission gate, host door, signals, credentials, contracts, KB — into a capability a user can hold. Everything else (KB brief, UI panel, rot clocks) is making it usable and current.
