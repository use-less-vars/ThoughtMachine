---
tier: 1
title: Architecture handoff Gen 71/72 - measured claims with evidence classes
owner: main
last_verified: 2026-12-14
verified_against: ["dev@66c94a95", "feat/kb-evidence-gate@747fd992", "reports/2026-12-13_15-08-40_KB_SCHEMA_V2__D_rewrite_blocked___spec_file_contra.md"]
expires_when: 2027-01-14
---

# Architecture handoff — Gen 71/72 (2026-12-14)

Every claim carries an evidence class. `[MEASURED]` = executed and observed; `[INFERRED]` = follows from measured facts but was not itself executed; `[PLAN]` = intent, not yet true. A claim with no class is not knowledge.

## §0 Provenance, and four corrections to the Gen 70 draft
`ARCHITECTURE_HANDOFF_GEN70` was drafted from memory. Four of its claims did not survive measurement. They are corrected here rather than overwritten, so the superseded reading stays visible:
1. "Pause and Stop do not interrupt in-flight blocking tool calls" — half true, and the halves fail in opposite directions (§3). `[MEASURED]`
2. "Fix is in W12" — asserted, never measured. `[PLAN]`, nothing written.
3. "JobRegistry: RUNNING, COMPLETED, FAILED" — a killed worker's job reads `completed`. `[MEASURED]`
4. "Evidence Classes are mandatory" — no enforcement existed anywhere at draft time. `[MEASURED]` implemented at `feat/kb-evidence-gate@747fd992`; not merged, not live in the running tool.

## §1 Machine model
- `[MEASURED]` Host Python processes (agent, workers) drive Docker containers (tools). The executor image has no `git`; every git verb goes through `git_read`/`git_write`.
- `[MEASURED]` Two independent publish gates: `network:banned` refuses `git_write push` before any transport exists; `host_bash:banned` refuses shell before a shell exists. A context can hold working local git writes and be unable to publish — so a handover is a command block, never an action.
- `[MEASURED]` Workspace `permissions` are intent; `effective_permissions` is truth. In this workspace the block advertises `network: outbound` and `host_bash: allow` while effective reads `network: banned` and `host_bash: banned`. Read the effective grain or be lied to.
- `[MEASURED]` The container envelope is a birth certificate, not a setting: changing it means a different container. No snapshot of authority may outlive the moment it was true.

## §2 Three state machines, and the signal that drives each
- STM 1 — agent turn loop. READY → RUNNING → PAUSING → PAUSED. Drivers: the operator's UI buttons and the LLM's tool calls. `[MEASURED]` as `execution_state_change` rows in `event_log.jsonl`.
- STM 2 — context/token monitor. NORMAL → WARNING → CRITICAL. Driver: the token counter, not the operator. `[MEASURED]` it restricts the tool surface and does not stop the loop: at critical only Respond, SummarizeTool and WorkingDocument remain.
- STM 3 — worker job. The envelope carries a terminal `status`, a `producer_status_claim` and `work_complete` (`fix/terminal-status-refuses@78b3c92f`). `[MEASURED]` `status` describes the JOB ("it ended"); `work_complete` describes the WORK. A `progress` claim on an ended job is `status: completed, work_complete: false`.
- `[MEASURED]` `final` is a claim meaning task complete and must map to `work_complete: true`. Collapsing `final` into `completed` was a live regression this generation: it broke the puppet-agent and credential-e2e tests, and only a pre-existing test disagreeing with the new test exposed it.
- `[MEASURED]` G3 remains open: a killed worker's job reads `completed`, not `stopped`. One line, deliberately not yet fixed.

## §3 The interrupt bug — measured shape
- `[MEASURED]` Stop does not reach a worker while the parent is blocked. With `Worker(action="query")` in flight, Stop set the session flag; the parent stayed inside the blocking call and never observed it. The worker went on to complete three tool calls and write its deliverable.
- `[MEASURED]` Pause does reach it, at the wrong grain. Pause revoked the next tool call; the worker finished its in-flight call, found its tool surface gone, and ended its turn without calling Respond. Event order: `execution_state_change running→pausing` → `worker_status busy→paused (current_context_tokens 52735)` → `tool_result` (768-byte envelope) → `execution_state_change ready→paused` → `session_stop {"stop_reason":"interrupted"}`.
- `[MEASURED]` The pause report is a lie by omission. The blocking call returned `status:"paused", intermediate:true, response:"", partial:{tool_calls:0, last_tool:null}, elapsed_seconds:null` although the worker had already written its deliverable. "Paused after doing the work" and "paused before starting" are indistinguishable, so a retry silently redoes work.
- `[MEASURED]` `current_task` is nulled on pause though it is populated while busy, and `CheckSystem running_workers` reported `status:"ready", conversation_length:0, last_heartbeat:null` for an instance holding 52,735 context tokens and 33 tool calls. Never read `conversation_length` as history.
- `[MEASURED]` Pause is non-destructive to worker memory: after resume the worker recalled its own last task unprompted, continued at 53,603 tokens, and answered a query in 3.3 s. The state survives; the reporting does not.
- `[INFERRED]` Fix shape: test the pause/stop flags inside the tool loop rather than at the turn boundary; have the bridge emit `worker_paused` when the session pauses rather than when the worker finishes a thought; carry the worker's own counters into the pause envelope. `[PLAN]` — no code written as of this handoff.
- `[MEASURED]` A pause emits both `execution_state_change → paused` and `session_stop {"stop_reason":"interrupted"}`, so log forensics cannot separate an operator Pause from an operator Stop. A distinct `stop_reason` would.

## §4 Signal hub and WS delivery
- `[MEASURED]` A frame naming a session reaches only discoverable, equal subscribers; an undiscoverable subscriber is DENIED, counted in `_undelivered_scoped_frames`, and logged once per key. A falsy publisher is process-wide. Fail-closed is the ruling; the original fail-open was the leak.
- `[MEASURED]` A rename is a cross-session fact — the sidebar every tab renders — and must publish with a falsy session: `session_renamed` → `broadcast("")` (`fix/completion-visible-and-scoped@530a1c97`). The 34 scoped `bridge.py` sites, `event_forwarder.py:295` and `control_event_sink.py:145` stay scoped, deliberately.
- `[MEASURED]` `test_session_renamed_payload_contract` is green both before and after that fix: it asserts payload SHAPE, not routing. A test green at the branch point is not evidence of protection; the deny-counter assertion in `test_event_forwarder_session_scope.py` is.

## §5 Permissions
- `[MEASURED]` Two axes, a level axis and a policy/boolean axis, already encoded in `security/resource_catalog.py`, `thoughtmachine/security.py` (`PERMISSION_SCHEMA`) and `web_ui/frontend/src/data/permissionVocab.js`.
- `[PLAN]` A new Pydantic model would be a fifth source of truth. Inventory before drafting.
- `[MEASURED]` Workspace ceilings narrow, never grant.

## §6 The KB, and the spec that is not there
- `[MEASURED]` `KB_SCHEMA_V2.md` does not exist. Not in `.thoughtmachine/knowledge/**` (142 files globbed), not under `wt/*`, never in a commit message, no `git_read log` history for the path. It measured 14,921 B / 152 lines on 2026-12-13 per `reports/2026-12-13_15-08-40_KB_SCHEMA_V2__D_rewrite_blocked___spec_file_contra.md`, and `scripts/kb_size_baseline.json` was re-recorded after it vanished, so the size audit no longer flags it. A locked contract disappeared and the ratchet that would have caught it was re-baselined: measure the baseline, not the badge.
- `[MEASURED]` The live schema is `tools/kb_schema.py` (VERSION 1): `PRIORITY_KEYS = (tier, title, owner, last_verified, verified_against, expires_when)`; `parse_front_matter` returns `({}, text)` for a doc not starting with `---`; `validate` guards every field with `is not None`, so `{}` is valid and every field is optional.
- `[MEASURED]` Before the gate, `_mode_append` validated only the EXISTING file's front matter (`knowledge_base.py:1442-1448`) and never the incoming entry, and `_mode_update` never validated at all. An untagged claim was filed silently, with an advisory hint at most.
- `[MEASURED]` `feat/kb-evidence-gate@747fd992` adds `EVIDENCE_CLASSES`, `parse_evidence_tag`, an `evidence` front-matter field and `_require_evidence_class` on append, update and create_domain: untagged, bare, unknown-class and mid-line tags are refused before any byte is written, every message naming `KB evidence gate`. 18 new tests; 115 tests green across 7 suites. `report_friction` and `archive` are deliberately NOT gated — a friction line is not knowledge.
- `[MEASURED]` The gate is NOT live in the running tool until that branch is merged and the runtime reloads. An append made through the agent tool today still bypasses it.
- `[MEASURED]` The surviving spec text sets a 2027-06-30 cut-off for requiring `evidence:`. The gate enforces seven months early, deliberately, on operator instruction.
- `[INFERRED]` A naive check is bypassable: `[MEASURED] anything` satisfies a "contains a tag" regex. The gate therefore requires a class at the START of a line followed by whitespace and content, and refuses a bare tag, an unknown class and a mid-line tag.
- `[MEASURED]` The agent-facing KB tool cannot address this tree: `create_domain` and `append` reject any domain containing a slash, so only the six flat default domains are writable and `project/*.md` is unreachable through the tool. KB writes therefore go through file tools, which also means the evidence gate never sees them. Filed in `friction.jsonl`.

## §7 Vault and resource manifest
- `[MEASURED]` The vault is inspectable and never writable by an agent; the manifest defines its schema, and `CheckSystem vault_repair_status` is the dry-run instrument to read before claiming parity.
- `[PLAN]` Resource Manifest: resources are binaries gated by capability and declared in the KB. Not measured, not implemented, no design pass done.

## §8 What the next generation must not re-learn
- `[MEASURED]` After a squash merge, `merge_base --is-ancestor` is the wrong instrument; a content diff is the only honest presence test.
- `[MEASURED]` A worker's turn is cut at roughly 300 s wall, and its token budget is cumulative per instance (~85–95k); a fresh budget needs a forced spawn.
- `[MEASURED]` The last step is always the commit. Put "commit" in the brief before extra verification, and state the measured worktree status in any handoff so a retry never re-applies edits.
- `[MEASURED]` `git_write worktree_add` resolves `path` relative to `working_dir`; a wrong path nests the tree and the container silently runs at `/workspace`, producing a green result on the wrong tree.
