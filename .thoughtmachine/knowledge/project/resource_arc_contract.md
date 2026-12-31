---
tier: 2
title: The Resource arc — definition, gate, port, audit, job, receipt, residual
owner: infra
created: 2026-12-18
last_verified: 2026-12-31
verified_against:
  - thoughtmachine/host_port.py
  - security/permission_axis.py
  - security/resource_catalog.py
  - security/security_gate.py
  - tools/host_solver_tool.py
  - tools/host_resource_policy.py
  - tools/workspace/job_registry.py
  - tools/mcp_server_connect.py
  - thoughtmachine/container_record/models.py
  - thoughtmachine/container_record/lifecycle_policy.py
  - infra/resource_container_manager.py
  - docs/w11-resource-scope-and-two-axis-plan-2026-12-18.md
  - docs/onboarding/NEW_ENGINEER_HANDBOOK.md
  - .thoughtmachine/knowledge/project/resource_model_design_2026-12-17.md
verified_blobs:
  - thoughtmachine/host_port.py=9f312e315c6abb7eab3c93aacda9946119db37f7
  - security/permission_axis.py=80ae773e5f5896d0a3fdd87a45fe34a6643c69dc
  - security/resource_catalog.py=a14b8b6e3713d657f155adee05d7c6622f0af149
  - security/security_gate.py=ac676b6d037598875d760b7792641a953c86fc1a
  - tools/host_solver_tool.py=0fc9e64f2dd1b52efc10f6e950393e01eaed0a55
  - tools/host_resource_policy.py=af5f310cde2efb3689560925ace6f2d2ce3fc1be
  - tools/workspace/job_registry.py=007bf4a202c32c6932383bf19881533f50a4873c
  - thoughtmachine/container_record/models.py=b11f6991d24868ea43b1cfe47f2911ecebe10653
  - thoughtmachine/container_record/lifecycle_policy.py=acfe2c20345a974cf7717e4ae27e0b9e558c5a3b
  - infra/resource_container_manager.py=e512df90e1914f3b1631bdc952d82f12aa798be5
  - docs/w11-resource-scope-and-two-axis-plan-2026-12-18.md=4f0403858b44f4353a9297176b346ec6603d0f8e
  - docs/onboarding/NEW_ENGINEER_HANDBOOK.md=fe625db254a2e00056655694f512fae40ab6f1a9
  - .thoughtmachine/knowledge/project/resource_model_design_2026-12-17.md=d6fa2e06d0d5349e8e1444b7e7384b6541cdf515
expires_when: never
---

## 0. The arc, the shape, and the rule

[MEASURED] Rule obeyed: `docs/onboarding/NEW_ENGINEER_HANDBOOK.md:1492` — "Contract-Driven Development. No claim without a test that can fail. No test without a mutation that proves it bites. No cross-layer claim without a cross-layer test." This page's own rule is the first clause: no claim without a test that can fail.

[MEASURED] Tags: `[MEASURED]` read at the cited line; `[INFERRED]` from cited facts; `[PLAN]` not built; `[REFUTED]` corrects a claim; `[UNVERIFIED]` not re-read.

[MEASURED] Seven stations in call order: Definition, Gate, Port (where `credential_ref` is resolved), Audit, Job, Receipt, Residual — Residual is a station of the contract, not a footnote; `w11-resource-scope-and-two-axis-plan-2026-12-18.md` covers three of them: the scope ladder at :35, the two-axis gate at :81, the credential and network fields at :129.

[REFUTED] The design page's `host_port.py:1044` and `:1273` are stale: `def host_run(` is :1313 and `def host_run_async(` is :1565 — drift +269 and +292, on dev tip `c0ec9cda`, whose host_port.py is 1693 lines, after #777 grew it to 1535 lines and #783 (pause/stop on `host_run_async`) grew it to 1646.

## 1. Definition — the record a Resource is declared by

[MEASURED] `thoughtmachine/container_record/models.py:56-59` declare four lifecycle classes (ephemeral, persistent, resource, service); `lifecycle_policy.py:221` `policy_for()` fails closed on an unknown class (:229-233).

[MEASURED] `tools/host_solver_tool.py:103` `class SolverDefinition:` is a frozen dataclass — :111 kind, name, executable, argument_schema, placement, grain, timeout.

[MEASURED] `infra/resource_container_manager.py:33-35`: `network_mode='none'` default, "anything other than an explicit grant must stay 'none'"; :36-40 cap_drop=["ALL"], no-new-privileges, read-only rootfs, 1000:1000, quotas.

[PLAN] W11:131 adds `credential_ref` and `network_allowlist` to the definition record, tagged [PLAN] there and sourced to KB:50; no validator accepts either today.

[MEASURED] `security/resource_catalog.py:142-152` `RESOURCE_CATALOG` has nine keys (:143-151 git, filesystem, container, network, mcp, host_bash, ci, credential, visual) — no `resource` key.

[INFERRED] So a Resource today = a container record with a lifecycle class, a SolverDefinition-shaped invocation and a none-default network mode, borrowing the `container` row (:145).

## 2. Gate — the two-axis permission decision

[MEASURED] `security/permission_axis.py:2` is the view of ONE permission as `(level, policy)`; :6-11 the levels belong to `resource_catalog.RESOURCE_CATALOG`, this module only validates.

[MEASURED] Ceiling: `security/resource_catalog.py:241` `WORKSPACE_CEILING_VOCAB` (from :23-26); `security/security_gate.py:222-233` `_WORKSPACE_RESOURCE_MAP` (ten entries), :292 `apply_workspace_ceiling(`.

[MEASURED] The port's narrower table — `host_port.py:109` `AUTHORIZED_VALUES`: host_bash {allow} :113, mcp {connect, full} :114, network {outbound, write} :115, git {write, write_on_feature_branch} :130 — and :36-45 refuses `ask` by name (:44).

[MEASURED] `host_port.py:1032-1033` refuses an unknown grain, :1124 an unlisted grant; `tools/host_resource_policy.py:1-15` documents workspace `allow_host_resources` (fail-closed; only JSON true enables), :61 `workspace_allows_host_resources()`.

[PLAN] W11 §4 D-b1 decides a dedicated `resource` grain; `resource_catalog.py:142-152` has no such key — no `resource:<level>` value can be written today.

[INFERRED] A Resource call is gated three times — catalog level (resource_catalog.py:142/241), workspace ceiling (security_gate.py:292), port grant (host_port.py:109/:1124): naming one gate is a cross-layer claim.

## 3. Port — the one host door, and where credential_ref is resolved

[MEASURED] `host_port.py:11-22` is the normative door inventory (seven `INVENTORY |` rows :16-22); the :17 row: sandboxed_execution.py "does NOT call host_run(), so the kill switch, cwd containment and host_port audit trail do not apply on that path".

[MEASURED] The preflight is `def _preflight(` at :1005 (body :1005-1310; the `_Prepared` NamedTuple it returns is declared at :990, `return _Prepared(` :1305); :1022 "Checks (1)-(10) in the fixed order, then the PRE audit row."; `host_run` (:1313) calls it at :1419; `host_run_async` is :1565.

[MEASURED] Credential gate: `credential_inject: bool` (:1015), `credential_ref` (:1019) and `network_allowlist` (:1020) are `_preflight` params; check (7) :1154-1171 refuses caller-supplied credential-shaped env (:1163); (7b) :1178-1187 plain-str env only then; (7c) :1197-1210 a `credential_ref` needs the `credential` grain's `use` level, and `credential` is deliberately NOT a row of AUTHORIZED_VALUES (:1194-1196); (10) :1231-1241 refuses a non-empty `network_allowlist` by name; :1243-1257 merges `os.environ.copy()` (:1251), strips unless credential_inject (:1253-1256) and sorts `stripped_env_keys` (:1257); the PRE row :1279-1297 carries credential_inject (:1292), credential_ref (:1293), credential_key_names (:1294) and stripped_env_keys (:1295).

[REFUTED] The design page's credential cites (:948, :967, :999-1010, :1028-1029) were off; live anchors :1154-1171, :1243-1257, :1279-1297. [MEASURED] W11 §5 D-c1 is built at the port: `credential_ref` is gated by (7c) (:1197-1210) and resolved at :1259-1275 (`_credential_env(` :1267), so the PORT — not the adapter — is the one place a secret becomes environment (:1243-1257 strips, :1267 resolves, :1300 merges).

[MEASURED] Pause/stop belong to `host_run` (:1329-1330 `pause_event`/`stop_event`) and, since #783 `1a77c238`, to `host_run_async` too (:1580-1581); :1452 the both-None branch; :1469-1499 the port-owned slice loop — :1470 STOP wins, :1481-1482 `paused = True; break`, :1495 `min(PAUSE_SLICE_SECONDS, remaining)` with :172 = 0.5, :1504 `_reap_in_background(proc)`, whose `_drain_and_reap()` (:870) runs on a daemon thread (:876-879); :162 `TIMEOUT_EXIT_CODE = -9`.

[REFUTED] The design page's pause loop (:1179-1214) and reaper (:1216-1223) were stale: loop :1469-1499, reaper call :1504, reaper function `_reap_in_background` :856. [MEASURED] `host_run_async` (:1565) takes both events (:1580-1581) and returns a live `HostRunHandle` (:1584); its POST row is written by `_finalise` (:417-462, `"event": "post"` :433).

[MEASURED] One path skips the audited port: `tools/mcp_server_connect.py:54` `MCPServerConnect` with `required_categories ["mcp:connect"]` (:57) runs `SandboxedExecution` (:93), `executor.run` (:99-102). [INFERRED] So "the one host door" is a claim about the seven inventory rows only.

## 4. Audit — the row that proves the call happened

[MEASURED] `host_port.py:65-72`: "no log, no action" — a missing log is a `PermissionError`; `AUDIT_FILENAME = "host_port_audit.jsonl"` (:153), `AUDIT_DIR_ENV = "HOST_PORT_AUDIT_DIR"` (:156), `_audit_path(` (:512), `return directory / AUDIT_FILENAME` (:535).

[MEASURED] Writers `_write_audit(` :538, `_write_audit_or_refuse(` :572 (PRE, failure becomes PermissionError), `_write_audit_after_run(` :580; :1541 is host_run's one POST write (the `post_record` dict built at :1521-1530, `"event": "post"` :1523); the literal `"event": "post"` occurs twice in the module — here and in `_finalise` (:433), the async handle's writer; the PRE record (:1279-1297) carries credential_inject (:1292), credential_ref (:1293), credential_key_names (:1294) and stripped_env_keys (:1295).

[MEASURED] The async handle's POST writer (`_finalise` :417-462) writes once and caches. [INFERRED] One call's receipt is two rows — PRE proves intent, POST proves outcome — and a PRE with no POST is the signal of an abandoned run.

## 5. Job — the id a long-lived resource is addressed by

[MEASURED] `tools/workspace/job_registry.py:60` `WorkerJobRegistry`, :62-64 keyed by `query_id` (the job_id from `action='submit_query'`); :471 `wait_for_change(timeout)` is the wake primitive, :477 says never `time.sleep`-poll again; :446-450 the log lives in process memory only.

[INFERRED] A Resource's job id is a `query_id` that dies with the process, so a claim outliving a restart rests on the on-disk container record (models.py:56-65), not the registry; host_port.py:1682 returns a `HostRunHandle`, not an id.

[MEASURED] `tests/test_job_registry_wake.py:1` "The job waiter is WOKEN by the registry, never sleep-polled." and `tests/test_job_registry_event_completions.py:1` "Event-fed terminal transitions must be VISIBLE as completions." pin :471. No test was run here (the container runner is blocked): the receipt is the file plus that docstring/assertion read, not a pass.

## 6. Receipt — the tests that pin each claim

[MEASURED] `tests/test_host_port_async.py:212` `test_refuses_unknown_grain_before_spawning` and :221 `test_refuses_unauthorized_grant_before_spawning` pin §2's grant refusals (host_port.py:1032-1033, :1124); :251 pins the kill switch.

[MEASURED] `tests/test_host_port_async.py:329` `test_pre_audit_row_is_written_before_the_child_starts`, :347 `test_refuses_when_no_audit_destination_resolves` pin the PRE row (:572).

[MEASURED] `tests/test_host_port_pause_signal.py:202` `test_host_run_pause_abandons_the_wait_without_killing_the_child` (:1480-1482), :234 `test_paused_post_audit_row_carries_the_paused_marker` (:188-194), :263 `test_host_run_without_pause_event_waits_to_the_boundary` (:1452).

[MEASURED] `tests/test_host_port_stop.py:169` `test_stop_kills_the_child_and_returns_the_stop_receipt`, :306 `test_stop_wins_over_pause` pin :1471; `tests/test_host_port_audit_fail_closed.py:137` `test_no_audit_destination_refuses_before_spawning`, :160 `test_writable_audit_runs_the_command_and_writes_one_pre_and_one_post`, :199 `test_post_audit_failure_reports_that_the_command_had_already_run` pin "no log, no action".

[MEASURED] `tests/test_host_solver_async_no_pause.py:206` `test_the_async_door_has_no_pause_event_and_no_stop_event`, :211 `test_the_signature_ends_at_audit_dir` pin §3's async signature; :302 `test_an_abandoned_run_writes_no_post_row` pins §4's asymmetry; `tests/test_host_solver_session_release.py:164`, :178 pin the per-session release.

[MEASURED] `tests/test_host_execution_door_inventory.py:1` "Door inventory: what KIND of host-execution door each spawning module is." (named normative at host_port.py:11), `tests/test_permission_axis.py:1` "Pin the two-axis permission schema ``security.permission_axis`` (D3)." and `tests/test_two_axis_policy_deny_wire.py:1` "Slice-3 part-1 pins: the two-axis (level, policy) value at every SESSION gate." pin §2's two-axis claims. No test was run here (the container runner is blocked): the receipt is the file plus that docstring read, not a pass.

## 7. Residual — what this arc does not do, and says so

[MEASURED] No `resource` key in `RESOURCE_CATALOG` (resource_catalog.py:142-152), so no `resource:<level>` value can be written; W11 §4 D-b1 is a decision, not code, and §2's gate runs on the `container` row (:145).

[MEASURED] MCP connects bypass the audited port (mcp_server_connect.py:99-102; named at host_port.py:17): an MCP-backed Resource has no kill switch or audit trail on that path.

[MEASURED] The registry is memory-only (job_registry.py:446-450) and an abandoned async run writes only the PRE row (test_host_solver_async_no_pause.py:302): "the call happened" is provable, "the call finished" is not.

[MEASURED] No per-destination network allowlist: `network_mode` defaults to `none` (resource_container_manager.py:33-35), the vocabulary is the four network levels (resource_catalog.py:146), and the port refuses a non-empty `network_allowlist` by name (host_port.py:1231-1241) — honouring one is [PLAN] (W11:131). [MEASURED] `credential_ref` is resolved in the port (:1259-1275) behind check (7c) (:1197-1210); `credential_inject` (:1015) is the port's other credential switch.

[REFUTED] Text quoting host_port.py:1044/:1273, :1179-1214, :1216-1223, :948/:967/:999-1010/:1028-1029, :848-849, :941, :824, :1067, :1296, :1362 or :1279 is stale; correct anchors :1313, :1565, :1469-1499, :1504, :856-880, :1154-1171, :1243-1257, :1279-1297, :1032-1033, :1124, :1005, :1682.

[INFERRED] The arc is documented end to end but built only for Definition, Port and Audit; Gate (no grain) and Job (no durable id) are the two open joints — why W11 §7's open questions are still open.

## 8. Correction (2026-12-20) — the EE solver is its own resource, not a host_bash borrower

[MEASURED] The arc's slice-1 placeholder let the EE solver borrow `host_bash:allow`. That is a CORRECTED PLACEHOLDER, not a design: one permission gate would then cover two things, so disabling the shell would disable the solver and allowing the solver would allow the shell.

[PLAN] Target shape: `ee_solver` is its OWN resource — placement host, one vocabulary entry `use`, its own per-entry policy. It is gated by (1) the workspace's binary resource ceiling for `ee_solver`, (2) the separate host-execution switch, and (3) the policy on `ee_solver:use`. `host_bash` remains its own tool with its own single `use` entry and its own gate.

[PLAN] The permission vocabulary everywhere in this contract is per-entry policy (deny | ask | allow per NAMED entry), not a rank ladder — see project/design_permission_facts_ownership.md for the shape and for what is superseded.
