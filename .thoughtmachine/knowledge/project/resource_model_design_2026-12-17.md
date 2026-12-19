---
tier: 2
title: Design pass - the Resource model (add a resource to the machine safely and gated)
owner: infra
last_verified: 2026-12-18
verified_against: [thoughtmachine/host_port.py, security/resource_catalog.py, security/sandboxed_execution.py, tools/host_resource_policy.py, tools/mcp_server_connect.py, tools/mcp_client.py, tools/mcp_manager.py, thoughtmachine/container_record/models.py, thoughtmachine/container_record/lifecycle_policy.py, infra/container_manager.py, infra/resource_container_manager.py, tools/workspace/job_registry.py, tools/workspace/worker_lifecycle.py, tools/workspace/worker_thread.py, tools/capability_registry.py]
expires_when: never
---

[MEASURED] Read-only design pass on branch docs/kb-ledger-17-18 off dev 8107054a. No code was changed. Every line number was read in this tree; anything not read is tagged [INFERRED] or [PLAN]. This page carries NO contract id -- `docs/CONTRACTS.md` names no Resource contract yet.

## 1. What a Resource is

[PLAN] A **Resource** is a named thing the machine can USE that lives outside the per-call tool boundary: a host solver, an SSH target, an MCP server, a long-lived container. The model has eight fields, and each one is answered by something that already exists in the tree:

[MEASURED] **Identity** -- `(workspace_id, session_id, kind, name)` plus an integer `instance_id`. The worker already carries exactly this shape: `WorkerThread` is constructed with `worker_name`, `session_id`, `instance_id` and derives `instance_label` (`tools/workspace/worker_thread.py:532-544`), and the MCP stdio lookup is keyed on the same three facts `(workspace_id, session_id, server_name)` with the explicit note that a lookup keeps one session's child out of another session's hands (`tools/mcp_manager.py:472-484`).

[MEASURED] **Type / kind** -- a closed vocabulary, never free text. Lifecycle class already is one: `ephemeral | persistent | resource | service` (`thoughtmachine/container_record/models.py:56-63`) with a fail-closed table lookup `policy_for()` that raises `UnknownLifecycleClass` rather than defaulting permissively (`thoughtmachine/container_record/lifecycle_policy.py:221-232`).

[MEASURED] **Placement / envelope** -- three values, in trust order: `containerized` (today's hardened container), `host-sandboxed` (no such thing yet, see section 3), `host-trusted` (a bare host child). The container envelope is already spelled out field-by-field in the hidden git resource container: `cap_drop=["ALL"]`, `no-new-privileges`, read-only rootfs, non-root `1000:1000`, mem/cpu quotas, no network, no vault mount, no docker socket (`infra/resource_container_manager.py:33-42`).

[MEASURED] **Lifecycle states** -- five, and four of them are already names in the tree: `creating` then `running` are the record's own states (`thoughtmachine/container_record/models.py:74-79`, resolved by `resolve_container_state` at `thoughtmachine/container_record/state.py:166-193`); `paused`, `stopped`, `exited` are the outcomes the host port already reports distinctly (`thoughtmachine/host_port.py:188-194`: `paused=True` with `exit_code=None` and the child NOT killed; `stopped=True` with the process group killed; `timed_out` with `TIMEOUT_EXIT_CODE = -9` at `:162`). [PLAN] A resource record should carry exactly those five and no more -- `creating -> running -> {paused | stopped | exited}`, with `paused` a WAIT state, not a terminal one.

[MEASURED] **Permission grain / ceiling** -- two axes, not one. The session grant is a key of `RESOURCE_CATALOG` (`security/resource_catalog.py:142`, `:155`) with a per-key value vocabulary (`git`, `filesystem`, `container`, `network`, `mcp`, `host_bash`, `ci`, `credential`, `visual`); the workspace ceiling is the separate narrow `WORKSPACE_CEILING_VOCAB` surface (`security/resource_catalog.py:22-31`), and the gate caps session by ceiling at enforcement time. The host port keeps its own subset: `AUTHORIZED_VALUES` admits four rows: `host_bash: {allow}`, `mcp: {connect, full}`, `network: {outbound, write}`, and `git: {write, write_on_feature_branch}` (`thoughtmachine/host_port.py:109-131`, the `git` row at `:130`), and an `ask` grant is refused BY NAME because the port has no prompt machinery (`host_port.py:36-45`).

[MEASURED] **Credential needs** -- one boolean opt-in, gated on both sides: `credential_inject=False` refuses caller-supplied credential-shaped env keys AND strips inherited ones (recording key NAMES only in the PRE audit row, never values); `True` forwards both and stamps `credential_inject: true` on the PRE line (`thoughtmachine/host_port.py:1145-1162` (caller-key refusal) + `:1234-1248` (inherited strip) + `:1283, :1286` (PRE fields)`).

[MEASURED] **Tool adapter** -- a thin translation layer. The host port is already the adapter contract: `host_run()` (`thoughtmachine/host_port.py:1304`) and `host_run_async()` (`:1549`) take `grain=`, `client_type=`, `credential_inject=`, `cwd=`, `env=`, `timeout=`, and the module docstring names FOUR callers of the port, "not doors" (`host_port.py:26-32`): `tools/host_bash_tool.py`, `tools/workspace/worktree_defaults.py`, `tools/kb_schema.py` and `tools/mcp_client.py`.

[MEASURED] **Observability** -- one JSONL audit trail, fail-closed ("no log, no action"), PRE/POST rows around execution (`thoughtmachine/host_port.py:65-73`), POST written exactly once by whichever of `poll()`/`wait()`/`kill()` first sees the child finish (`host_port.py:226-251`, `:408-453`). For a long-lived resource the async handle is the observation surface: `poll()`, `wait()`, `kill()` and the child's live `stdin`/`stdout`/`stderr` (`host_port.py:225-397`).

## 2. Precedents to align with (already in this tree)

[MEASURED] **`host_port` is the only sanctioned host door, and there are seven doors total, inventoried normatively** (`thoughtmachine/host_port.py:11-22`) with a test that fails on drift in either direction (`tests/test_host_execution_door_inventory.py`, named at `host_port.py:11-14`). `host_run_async` is implemented: it runs the SAME fixed-order preflight and returns a live `HostRunHandle` (`host_port.py:1549-1646`), which is what `tools/mcp_client.py:239-244` already spends under `grain="mcp", client_type="mcp"`.

[MEASURED] **Pause and stop are two distinct events, and pause NEVER kills** -- `host_run` takes `pause_event` and `stop_event` (`host_port.py:1320-1321`), waits in slices of `PAUSE_SLICE_SECONDS = 0.5` (`:172`), and the slice loop the PORT owns is `host_port.py:1455-1490`: it observes `stop_event` (STOP kills the process group) and `pause_event` (pause NEVER kills). A pause abandons the wait with `paused=True`/`exit_code=None` and a background reaper draining the pipes so the child keeps running (`host_port.py:1495`). `host_run_async` has neither event -- its signature ends at `audit_dir`.

[MEASURED] **The worker is already a resource-like object**: identity (`worker_thread.py:532-544`), a job registry with a job id and a waiter wake (`tools/workspace/job_registry.py:60` `WorkerJobRegistry`, `:471-488` `wait_for_change` with the explicit "callers must never `time.sleep`-poll the store again"), completion records addressed by sequence with declared eviction (`:435-468`), a lifecycle observer with heartbeat staleness and hung-action derivation (`tools/workspace/worker_lifecycle.py:38`, `:143-198`), and a per-spawn frozen tool set (`tools/capability_registry.py:1-12`, resolved at `worker_thread.py:5125-5157`).

[MEASURED] **A resource container kind already exists, and it is deliberately invisible to the agent**: `ResourceContainerManager` owns one long-lived workspace-scoped git container labelled `thoughtmachine.resource=git`, named `tm-res-*`, excluded from the agent-facing container tooling (`infra/resource_container_manager.py:1-21`; the exclusion is enforced at `infra/container_manager.py:1656-1660` and `:1697-1700`). Its class is `LIFECYCLE_RESOURCE`: `agent_reachable=False`, `own_lifecycle=True`, so the workspace GC skips it outright (`thoughtmachine/container_record/lifecycle_policy.py:191-199`), and it is outside the removable allow-list (`:245-249`). Its `exec()` mirrors the poll shape -- timeout recovers the container in place, interruption returns a structured payload and kills NOTHING (`infra/resource_container_manager.py:56-70`, `:1520`).

[MEASURED] **An MCP server is half-gated today, on two different paths.** `MCPServerConnect` declares `required_categories = ["mcp:connect"]` (`tools/mcp_server_connect.py:54-57`) but executes through `SandboxedExecution.run(..., required_category="mcp:connect", timeout=30)` (`:97-107`), and `security/sandboxed_execution.py` is itself listed as a door that "does NOT call host_run(), so the kill switch, cwd containment and host_port audit trail do not apply on that path" (`host_port.py:17`). The live stdio path, by contrast, spends the port properly (`tools/mcp_client.py:239-244`). [MEASURED] The two therefore disagree: one MCP entry bypasses the audit trail, the workspace `allow_host_resources` kill switch (`tools/host_resource_policy.py:1-16`, `:61`) and the credential-shaped env strip.

[MEASURED] **Network today is all-or-nothing per container**: `network_mode='none'` by default, "anything other than an explicit grant must stay `'none'`" (`infra/resource_container_manager.py:37-39`); the `network` grain vocabulary is `banned|ask|write|outbound` (`security/resource_catalog.py:146`). [PLAN] There is no per-destination allowlist anywhere in the tree.

[MEASURED] **sandboxed_execution is a KNOWN GAP, not a sandbox in the modern sense**: it is a shell-free, hermetic-env, metacharacter-rejecting runner (`security/sandboxed_execution.py:1-25`, `_SHELL_METACHARS` at `:30`, `_STRIPPED_ENV` = `HOME=/dev/null` + fixed PATH at `:34-37`) gated by `_check_permission` (`:157`). It isolates the ENV and the ARGV, not the filesystem, the network or the process tree -- no bubblewrap, no seatbelt, no namespace. [INFERRED] Host-sandboxed placement cannot be built by adding a flag to it.

## 3. Missing pieces

[PLAN] **Resource registry and definition schema.** Nothing enumerates resources: the MCP registry is a vault JSON read-only file (`tools/mcp_server_connect.py:7-22`) and the worker registry is in-process memory whose durability is explicitly "deliberate and honest" (`tools/workspace/job_registry.py:443-449`). A definition needs: `kind`, `name`, `placement`, `grain`, `credential_ref`, `network_allowlist`, `adapter`, `lifecycle_class`, `retention_mode`.

[PLAN] **Attach-to-session.** The precedent is `get_stdio_client(workspace_id, session_id, server_name)` + `release_session` -- the O3 lifetime rule that "no snapshot of authority outlives the session" (`tools/mcp_manager.py:472-523`). Generalise that: a resource holds no grant of its own; the ATTACHMENT does, and it dies with the session.

[PLAN] **Adapter contract.** Every resource type gets ONE thin adapter whose whole job is: resolve definition -> call `host_run` / `host_run_async` / the container manager with the declared grain -> return a structured result. No branching, no policy, no retries, no shell assembly. [INFERRED] Any adapter that inspects permissions has become an eighth door.

[PLAN] **Credential injection at use time, scoped to the call.** Today `credential_inject` is a per-call boolean forwarded to the child env (`host_port.py:1145-1162` (caller-key refusal) + `:1234-1248` (inherited strip)`). The resource version adds a *reference* resolved at call time, never stored on the resource record, and the key NAMES still land in the audit row only.

[MEASURED] **The credential reference is already a port PARAMETER, and it coexists with the boolean.** `credential_ref` is a parameter of `host_run` (`thoughtmachine/host_port.py:1315`), `host_run_async` (`:1560`) and `_preflight` (`:1010`) alongside `credential_inject` (`:1006`, `:1314`, `:1559`); check (7c) (`:1188-1201`) requires the `credential` grain's `use` level for a `credential_ref`, and `credential` is deliberately NOT a row of `AUTHORIZED_VALUES` (`:109-131`, comment `:1185-1187`). The PRE row carries all four fields: `credential_inject` (`:1283`), `credential_ref` (`:1284`), `credential_key_names` (`:1285`) and `stripped_env_keys` (`:1286`).

[PLAN] **Network allowlist.** Per-resource destination list, enforced at spawn, defaulting to deny; composes with the `network` grain rather than replacing it.

[MEASURED] `network_allowlist` is likewise already a parameter of `host_run` (`host_port.py:1316`), `host_run_async` (`:1561`) and `_preflight` (`:1011`), but check (10) (`:1222-1232`) refuses any non-empty value by name -- the parameter exists and honouring it is unbuilt.

[PLAN] **Host-sandboxed placement.** A fourth placement that is neither "bare host child" nor "docker": bubblewrap on Linux / seatbelt on macOS, applied inside the adapter so the port stays the only door. [INFERRED] This is the largest piece and should not gate the first resource.

[PLAN] **Q2: the solver gets its OWN `resource` grain, not a borrowed `host_bash`.** A dedicated `resource` session-grant key belongs in `RESOURCE_CATALOG` and in the port's `AUTHORIZED_VALUES` at the same time as its adapter; borrowing `host_bash: allow` would make a solver indistinguishable from a shell command in the audit row and would hand a solver session every other host_bash power.

[PLAN] **Q4 residual: a solver can outlive its session if teardown times out.** Session close releases the solver's jobs by `(workspace_id, session_id)` and terminalises them as `stopped`, but a `kill()` that cannot finish inside its grace window leaves the child running on the host. The resource record and its audit row must report that survivor rather than claim a clean stop.

[PLAN] **Slice-1 residuals carried forward** (recorded, not fixed): an abandoned `host_run_async` handle writes no POST row -- a run nobody polls, waits or kills leaves only the PRE line in `host_port_audit.jsonl` (pinned by `tests/test_host_solver_async_no_pause.py::test_an_abandoned_run_writes_no_post_row`); `host_run_async` never drains the child's stdout/stderr pipes, so a chatty solver can block once the pipe buffer fills (the reaper at `host_port.py:1495` is on the `host_run` pause path only); the `host-trusted` placement is a bare host child with no sandbox and no filesystem or network isolation (section 3, "Host-sandboxed placement"); there is no per-destination network control (section 3, "Network allowlist").

## 4. Smallest first resource

[PLAN] **Recommendation: an external solver on the host via `host_run_async`, addressed by `job_id`, with a waiter wake.** It is the smallest because every part of it already exists and none of it is new policy: `host_run_async` is implemented and returns a live handle (`host_port.py:1549`), the port's pause slice loop and stop kill are `host_run`-ONLY -- `host_run_async` takes neither `pause_event` nor `stop_event` (its signature ends at `audit_dir`), so slice 1 ships the solver WITHOUT a pause (declared residual, Q1 below), and the job-id-plus-waiter pattern is proven in `WorkerJobRegistry.wait_for_change` (`tools/workspace/job_registry.py:471`).

[PLAN] **C14 / Q1 ruling (slice 1): the async door carries NO pause and NO stop.** `host_run_async` takes no `pause_event` and no `stop_event` -- its signature ends at `audit_dir` -- so the pause slice loop and the stop kill described above are `host_run`-only. The solver therefore ships WITHOUT a pause in slice 1: not paused-by-omission, not a flag that silently does nothing, just absent. Pausing a live async solver is a declared residual, and the waiter wake (`wait_for_change`) is the only thing that interrupts a waiting caller.

[PLAN] Why not the alternatives: an MCP server is NOT already safely gated -- it has two paths and one of them bypasses the audited port (`tools/mcp_server_connect.py:93-105` vs `host_port.py:17`), so resource-ising it means first collapsing that split; and a generic "long host command tool" has no natural identity and would be `host_bash` with a longer timeout.

[PLAN] Smallest receipt per claim: (a) `host_run_async` spawn with `grain="host_bash"` is REFUSED when the workspace `allow_host_resources` is not JSON `true` `[MEASURED baseline: tools/host_resource_policy.py:61]`; (b) one PRE row and exactly one POST row appear in `host_port_audit.jsonl` per run, including the `kill()` path `[MEASURED: host_port.py:408-453]`; (c) a pause returns `paused=True` and the child is still alive afterwards `[MEASURED: host_port.py:1455-1490]`; (d) a waiter wakes on completion without any poll slice `[MEASURED: job_registry.py:471]`; (e) credential-shaped caller env is refused with `credential_inject=False` `[MEASURED: host_port.py:1145-1162]`.

## 5. What NOT to build

[PLAN] **No per-resource custom loops.** One waiter primitive (`wait_for_change`), one pause primitive (`bind_pause_event` + `pause_event`), one runtime. A resource that owns its own `while` loop will drift from the pause contract the way `host_bash` did.

[PLAN] **No new door bypassing `host_port`.** A new door is only legitimate if it is added to the normative inventory in `host_port.py:11-22` and its drift test; the containerized placement goes through the container manager, the host placements through the port.

[PLAN] **No kill dressed as pause.** `pause` abandons the wait and leaves the child running; `stop` kills the process group. The port already distinguishes them (`host_port.py:188-194`) and the resource result must carry the same distinction, never collapsing `paused` into `stopped` or into `timed_out`.

[PLAN] **No "sandboxed" label on `SandboxedExecution`.** It strips env and rejects metacharacters and nothing else (`security/sandboxed_execution.py:1-37`); calling it host-sandboxed would be the same overclaim as calling a hard timeout a pause.
