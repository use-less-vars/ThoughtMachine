---
title: Gen 70 Master Onboarding Snapshot
status: FROZEN SNAPSHOT
generation: 70
frozen_at_base: 8f11716e
branch: docs/gen70-onboarding
purpose: A frozen, evidence-tagged record of what generation 70 knew about this machine at base commit 8f11716e, including what it got wrong.
maintenance: none
snapshot_note: This is a snapshot, not a living wiki. It is not updated as the tree moves; see section 0.1.
---

## 0. How to read this document

### 0.1 The frozen contract

[MEASURED] This file was written in one pass against base commit `8f11716e` on branch `docs/gen70-onboarding`; every line number it quotes was read at that base.
[MEASURED] "Frozen" means the file is not maintained, is not revised when the tree moves, and no later generation is asked to keep it true.
[INFERRED] Precedence rule: where this document and a living source disagree, the living source wins and this file is simply wrong — permanently, not pending a fix.
[MEASURED] Line numbers drift between commits and between worktrees (source: docs/ARCHITECTURE_SPINE.md:9); re-verify a cite before relying on it. A claim with no source named after it is a hypothesis, not knowledge (source: docs/ARCHITECTURE_SPINE.md:7).

### 0.2 The evidence tag legend

Five tags and only five, in a fixed shape: uppercase, in square brackets, at the START of a line, then one space (or tab), then the claim — the gate matches `^\[(CLASS)\][ \t]+\S` (source: tools/kb_schema.py:92-95).

[MEASURED] `[MEASURED]` — verified by reading a file or running a command on this tree.
[INFERRED] `[INFERRED]` — derived reasoning from something measured, but not itself observed.
[PLAN] `[PLAN]` — intended future work; intent, not fact.
[REFUTED] `[REFUTED]` — a claim that is demonstrably false; the false claim stays written down, because a refutation that is not recorded gets re-invented (source: docs/ARCHITECTURE_SPINE.md:7).
[UNVERIFIED] `[UNVERIFIED]` — believed but no written record found; treat as a hypothesis.
[REFUTED] `[OPERATOR-RULED]` is NOT part of the vocabulary. A previous generation believed it was an accepted tag; it is not, it never was, and no claim line here uses it. The closed set is the five above, case-sensitive; `[measured]` is a near-miss, not a class (source: tools/kb_schema.py:78-86).
[MEASURED] Untagged prose here is framing or a pointer only, never a factual claim.

### 0.3 Source map

For each section of this document, the living file(s) it was condensed from. Sizes are `wc -c` on this tree.

| § | Section title | Condensed from | Size |
|---|---|---|---|
| 0 | How to read this document | authored for this snapshot; tag vocabulary and precedence rule follow docs/ARCHITECTURE_SPINE.md:3-11 | — |
| 1 | Architecture Spine | docs/ARCHITECTURE_SPINE.md, read at `.worktrees/arch-spine/docs/ARCHITECTURE_SPINE.md` | 19,954 B, 177 lines |
| 2 | Threat model, security boundary, invariants | docs/MACHINE_INVARIANTS_AND_LORE.md; docs/SECURITY_BOUNDARY.md; docs/threat-model-audit-2026-12-10.md; docs/security-audit-gen64.md | 44,320 B; 6,812 B; 49,534 B; 49,863 B |
| 3 | Historical incidents | .thoughtmachine/knowledge/project/lessons_learned.md; machine_history_and_vision.md; hall_of_fame.md | not measured |
| 4 | The three state machines and Pause/Stop/Timeout | docs/DESIGN_STATE_MACHINE.md; docs/design-worker-lifecycle.md; docs/audit-pause-stop-timeout.md | 23,789 B; 156,242 B; 136,833 B |
| 5 | The knowledge base and its evidence gate | docs/KB_POLICY.md; docs/DESIGN_KNOWLEDGE_BASE.md; docs/DESIGN_KB_KINDS.md; .thoughtmachine/knowledge/project/KB_MAP.md | 7,994 B; 17,819 B; 10,787 B; 3,601 B |
| 6 | Roadmap W12/W13 and known residuals | .thoughtmachine/knowledge/project/PRIORITIES.md; v3_roadmap.md; open_items_register.md; development_guides.md; docs/CONTROL_PLANE.md; docs/ARCHITECTURE_MACHINE_MODEL.md | 144,173 B; 21,657 B; 63,868 B; 71,272 B; 52,818 B; 23,172 B |
| 7 | Corrections appendix | docs/onboarding/NEW_ENGINEER_HANDBOOK.md; the `[REFUTED]` entries carried by this snapshot | 97,843 B |

[MEASURED] Every size above is my own `wc -c` on this tree except three taken from the Spine: SECURITY_BOUNDARY.md 6,812 B, KB_POLICY.md 7,994 B, KB_MAP.md 3,601 B (source: docs/ARCHITECTURE_SPINE.md:13-40).
[MEASURED] The KB documents live under `.thoughtmachine/knowledge/project/`; a bare `project/PRIORITIES.md` does not resolve.
[UNVERIFIED] The section 3 sources were not measured for this snapshot, so no size is stated for them.

### 0.4 What this is not

[MEASURED] docs/onboarding/NEW_ENGINEER_HANDBOOK.md (97,843 B, 1,602 lines) is the LIVING onboarding document, and its own status line records a last source sweep of 2026-11-16 (source: docs/onboarding/NEW_ENGINEER_HANDBOOK.md:4). It is maintained, and it is what a new engineer should read first.
[MEASURED] Its confidence legend is a different three-tag scheme — VERIFIED, REPORTED, UNVERIFIED (source: docs/onboarding/NEW_ENGINEER_HANDBOOK.md:27) — not the five-tag vocabulary of §0.2.
[INFERRED] This snapshot records what generation 70 knew at `8f11716e`, including what it got wrong, and carries evidence tags; the handbook records what is currently known and is corrected in place. Where the two differ, the handbook wins.
[REFUTED] That `[OPERATOR-RULED]` is an evidence tag accepted by the project's KB evidence gate: it is not in the vocabulary (see §0.2), and a previous generation believed it was.

---

## 1. Architecture Spine (condensed from docs/ARCHITECTURE_SPINE.md)

[MEASURED] docs/ARCHITECTURE_SPINE.md measures 19,954 B in 177 lines (`wc -c`, `wc -l` on this tree) and at freeze time exists only at `.worktrees/arch-spine/docs/ARCHITECTURE_SPINE.md`; `ls docs/ARCHITECTURE_SPINE.md` fails in the main checkout and in this worktree.
[UNVERIFIED] At freeze time — dev HEAD `8f11716e` — docs/ARCHITECTURE_SPINE.md is not committed, so a reader of this snapshot may find the file missing, or, if that branch has since been merged or edited, changed. Every line cite below is the Spine's claim and can only be re-verified once that commit lands.
[MEASURED] The Spine says its measured line numbers were taken on dev tip `0210bb60`, plus one diff against branch commit `747fd992` (docs/ARCHITECTURE_SPINE.md:9) — a different base from this snapshot's `8f11716e`.
[MEASURED] The Spine is deliberately the router for this machine's knowledge — which document is authoritative for what, which beliefs are measured, which widely-held beliefs the repository measured FALSE; not a tutorial and not a brain dump (docs/ARCHITECTURE_SPINE.md:3). It is not an overview of the system, deep material is linked in its §1, and every generation must resist rewriting it from memory (docs/ARCHITECTURE_SPINE.md:5).

### 1.1 Router: which document is authoritative

[MEASURED] Router table, sizes `wc -c` on dev tip `0210bb60` (docs/ARCHITECTURE_SPINE.md:13-40), all under docs/: MACHINE_INVARIANTS_AND_LORE.md 44,320 B; docs/onboarding/NEW_ENGINEER_HANDBOOK.md 97,843 B; ONBOARDING.md 11,210 B; ARCHITECTURE_MACHINE_MODEL.md 23,172 B; SECURITY_BOUNDARY.md 6,812 B; host-port.md 29,422 B; KB_POLICY.md 7,994 B; worktree-sop.md and docs/testing/ci_process.md with no size stated. Also .thoughtmachine/knowledge/project/HANDOFF.md 23,953 B and KB_MAP.md 3,601 B.
[MEASURED] `wc -c` over ten files returned 264,191 B in total, a measurement that includes docs/GEN72_SESSION_REPORT.md (15,864 B), which the Spine lists as an archive candidate, not in the table (docs/ARCHITECTURE_SPINE.md:13-40).
[MEASURED] The "100 kB onboarding document" a generation was asked to write already exists at docs/onboarding/NEW_ENGINEER_HANDBOOK.md, tracked and shipping; another would have been the tenth competing onboarding document, and the Spine exists instead (docs/ARCHITECTURE_SPINE.md:13-40).
[MEASURED] Twenty design docs are present and tracked (DESIGN_STATE_MACHINE, DESIGN_WORKERS, DESIGN_KNOWLEDGE_BASE, DESIGN_KB_KINDS, DESIGN_RESOURCES, DESIGN_CREDENTIALS, DESIGN_NARROWED_HOST, DESIGN_TURN_LIFECYCLE, DESIGN_INNER_SIGNALLING, DESIGN_NERVOUS_SYSTEM, DESIGN_CONTROL_CHANNEL, DESIGN_CONTROL_AUTHORITY, DESIGN_AUTHORITY_RECONCILER, DESIGN_SYSTEM_PROMPT, DESIGN_UI_RENDERING, CONTROL_PLANE, CONTRACTS, GUARANTEES, CAPABILITIES, W11_NORTH_STAR, all `.md`), and nine per-generation narrative docs are archive candidates once absorbed — GEN72_SESSION_REPORT.md (15,864 B), gen70-dispatch-triage-2026-12-11.md, gen79-tooling-handoff.md, gen80-engineer-report.md, DISPATCH_022_MEASURED.md, the DIRECTION files of 2026-11-22, 2026-11-22_GEN67, 2026-11-24_GEN67_RULINGS and 2026-12-01 (docs/ARCHITECTURE_SPINE.md:13-40).
[MEASURED] Generation numbering in filenames is broken: GEN72, gen79 and gen80 coexist while the writing session called itself Gen 70; generation numbers belong in commit messages, not filenames (docs/ARCHITECTURE_SPINE.md:13-40).

### 1.2 Topology

[MEASURED] Host-side Python in-repo: `agent/core/` (agent.py, state.py, tool_executor.py, token_counter.py, context_overflow.py, conversation_manager.py, turn_transaction.py, turn_demand.py, llm_client.py, ir.py, stream_events.py, message.py, worker_context.py), `agent/controller/`, `agent/presenter/`, `agent/config/` (resource_catalog.py, resource_catalog.json, models.py, defaults.py, secret.py, vault_drift.py), `agent/knowledge/` (base.py, global_kb.py, codebase_kb.py, codebase_indexer.py, dependencies.py), `agent/credentials/injector.py`, `agent/logging/`, `agent/events.py`, `agent/control_ledger.py` (docs/ARCHITECTURE_SPINE.md:41-56).
[MEASURED] The permission boundary is its own package, `security/` — admission_gate.py, gate_helpers.py, permission_axis.py, resource_catalog.py, sandboxed_execution.py, security_gate.py. It is not under `agent/` and not under `tools/`; look here first when reasoning about what a tool is allowed to do (docs/ARCHITECTURE_SPINE.md:41-56).
[MEASURED] Tool surface: `tools/` is 40 modules (knowledge_base.py, kb_schema.py, kb_size_ratchet.py, git_info_tool.py, git_write_tool.py, host_bash_tool.py, docker_code_runner.py, mcp_client.py, mcp_manager.py, mcp_server_connect.py, summarize_tool.py, respond.py, ...) and `tools/workspace/` is 20 modules (worker_thread.py, worker_runtime*.py, worker_manager.py, worker_lifecycle.py, worker_container.py, worker_registry.py, worker_query.py, worker_timeout.py, worker_stale_watchdog.py, job_registry.py, pause_delivery.py, notice_delivery.py, command_channel.py, inflight_journal.py, working_document.py, worktree_defaults.py) (docs/ARCHITECTURE_SPINE.md:41-56).
[MEASURED] Backend: `web_ui/backend/{server,bridge,event_forwarder}.py`, server.py large — single uvicorn binding at `:7372-7377`, FastAPI app object at `:1853-1857`, default port at `:7244-7249`. `web_ui/frontend/src/components/` gained the W12 batch: WaitingOnWorkers.jsx, WorkerInstanceConfigModal.jsx, WorkerManagementPanel.jsx, ChatPanel.jsx, with waitingOnWorkers.js and tests (docs/ARCHITECTURE_SPINE.md:41-56).

### 1.3 Pause — it arrives, and it arrives as a restriction

[MEASURED] `agent/core/state.py:69` — `'pause': RestrictionRule((), severity=30)`; restriction rules narrow `AgentState.get_allowed_tools()` (docs/ARCHITECTURE_SPINE.md:59-68).
[MEASURED] A mid-stream pause sets `_turn_end_reason='paused_midstream'` with stop signal `'PAUSE'`; `_finalize_paused_stream` yields `stream_paused` and persists `paused_draft` (`agent/core/agent.py:2223-2232`, `2890-2932`). No `Respond` is issued by the pausing party (docs/ARCHITECTURE_SPINE.md:59-68).
[MEASURED] A pause landing *after* a normal tool batch does **not** truncate: `agent/core/agent.py:2646-2667` grants one wind-down turn and continues, and the docstring at `agent/core/agent.py:1549-1552` says it outright — "It does NOT stop, truncate or interrupt the running turn -- the turn concludes itself" (docs/ARCHITECTURE_SPINE.md:59-68).
[REFUTED] "Pause does not arrive at all." False: pause is the mechanism that *does* work — it narrows the tool surface so the turn must conclude (docs/ARCHITECTURE_SPINE.md:59-68).

### 1.4 Stop — it arrives, but not while a tool call is running

[MEASURED] Two channels: `agent/controller/__init__.py:59` (`self.stop_event`) and `:66` (`self.halt_event`), wired as `stop_check` / `halt_check` at `:738` / `:761`; the docstring says hard stop "only truncates the running turn. It is checked by the agent mid-stream via halt_check" (docs/ARCHITECTURE_SPINE.md:69-82).
[MEASURED] The stop flag is polled in exactly two places — at turn start (`agent/core/agent.py:1922`) and between tool calls (`agent/core/tool_executor.py:413-418`, `stop_signal = stop_check() if callable(stop_check) else None`). There is no poll inside a blocking tool call (docs/ARCHITECTURE_SPINE.md:69-82).
[INFERRED] Load-bearing consequence: a parent agent blocked inside `Worker(spawn)` cannot observe stop, so the child keeps running until it finishes on its own. "Stop never arrives" is therefore true *for a blocked parent*, not in general (docs/ARCHITECTURE_SPINE.md:69-82).
[MEASURED] The worker's own flag is `tools/workspace/worker_thread.py:2973` and `:3714`, exported as `worker_cfg["stop_check"] = self._stop_event.is_set` at `:5319`; `worker_runtime.stop()` is only a control frame (`tools/workspace/worker_runtime.py:1854-1881`) (docs/ARCHITECTURE_SPINE.md:69-82).
[REFUTED] "Check the stop flag inside the tool loop in `worker_runtime.py`." That file has no tool loop; the fix belongs at its callers or, for the agent side, at `agent/core/tool_executor.py:413-418` — a tool call must be interruptible, not merely checked between calls (see `docs/design-interruptible-tool-calls.md`) (docs/ARCHITECTURE_SPINE.md:69-82).
[MEASURED] Residual, deliberately not fixed: stop is not observed inside a blocking tool call. Documented, not closed (docs/ARCHITECTURE_SPINE.md:69-82).

### 1.5 Token ladder

[MEASURED] `agent/config/models.py:97` — `DEFAULT_TOKEN_LIMIT = 80_000`; `:105` — `TOKEN_LIMIT_WARNING_OFFSET = 15_000`. The validator `derive_token_monitor_thresholds` (`:573-605`, fields at `:357-358`) derives `token_monitor_warning_threshold = max(1, limit - 15_000)` and `token_monitor_critical_threshold = max(1, limit)`: the warning sits 15,000 below the budget and the critical point **is** the budget. Consumer: `agent/core/state.py:260-262` (both `None` means no ladder, `TokenState.LOW`). Related: `SAFETY_MARGIN = 1000` at `agent/core/agent.py:612` (docs/ARCHITECTURE_SPINE.md:83-90).
[REFUTED] "The token thresholds live in `agent/core/token_counter.py`." That file is 161 lines of pure estimation and formatting — `IMAGE_TOKEN_ESTIMATE = 1024` at `:18`, a `TokenCounter` at `:82` delegating to tiktoken, no limit, threshold or compaction constant anywhere in it (docs/ARCHITECTURE_SPINE.md:83-90).
[INFERRED] There is no separate "summarise" trigger: the critical threshold *is* the trigger, and reaching it restricts the tool surface so the only available move is `SummarizeTool` (docs/ARCHITECTURE_SPINE.md:83-90).

### 1.6 Job / worker terminal states

[MEASURED] The constant is defined once, at `agent/config/defaults.py:117`: `TERMINAL_STATUSES = ("completed", "paused", "timeout", "error", "stopped", "interrupted")`; `tools/workspace/job_registry.py:38` imports it (docs/ARCHITECTURE_SPINE.md:91-98).
[MEASURED] There is **no single guard function**: the refuse-to-overwrite check is three identical inline blocks, in `register()`, `terminalize()` and `complete()` — `tools/workspace/job_registry.py:153-164`, `:265-267`, `:321-323`. If you need one symbol to test, there isn't one; a new writer must copy the check or factor it out first (docs/ARCHITECTURE_SPINE.md:91-98).

### 1.7 Permissions and the boundary

[MEASURED] The nine grains are the keys of `RESOURCE_CATALOG` in `security/resource_catalog.py:142-152`: `git`, `filesystem`, `container`, `network`, `mcp`, `host_bash`, `ci`, `credential`, `visual`; levels per grain are the lists there (e.g. `git`: `banned`/`ask`/`read`/`write`/`write_on_feature_branch`; `container`: `True`/`False`), ranks at `GRANT_LEVEL_RANKS` (`:173-177`). `agent/config/resource_catalog.py:99` is a loader alias of `WORKSPACE_CEILING_VOCAB` (`:241`), not a second source of truth (docs/ARCHITECTURE_SPINE.md:99-110).
[MEASURED] Legacy grains `git_read`, `git_write`, `system`, `execution` were removed and are now rejected by validation — not silently aliased. `tty` and `jtag` are display-only array resources in the catalogue and are **not** permission grains (docs/ARCHITECTURE_SPINE.md:99-110).
[MEASURED] The host port has one binding site, `web_ui/backend/server.py:7372-7377` — `uvicorn.run(app, host=args.host, port=args.port, reload=args.reload)` (docs/ARCHITECTURE_SPINE.md:99-110).
[UNVERIFIED] "Single chokepoint" is only literally true of the port; the loopback / `--allow-remote-bind` refusal is an authorisation decision in the module docstring (`web_ui/backend/server.py:25-40`), and calling it the same chokepoint conflates two mechanisms (docs/ARCHITECTURE_SPINE.md:99-110).
[MEASURED] MCP: `tools/mcp_client.py` is a raw transport client (stdio/HTTP/SSE) with no permission or path validation. The gate is `tools/mcp_server_connect.py:93-105`, running the server through `SandboxedExecution(...).run([command] + args, timeout=30, required_category="mcp:connect", ...)`; `security/sandboxed_execution.py:124-126` calls `self._check_permission(required_category)` (check at `:157-170`) **before** the subprocess starts, raising `PermissionError: Permission denied: unknown or missing category ...` (docs/ARCHITECTURE_SPINE.md:99-110).
[INFERRED] The no-bypass claim therefore rests on fail-closed `SandboxedExecution`, not on an allowlist inside the MCP layer — a new MCP transport that forgets `required_category` re-opens the hole (docs/ARCHITECTURE_SPINE.md:99-110).

### 1.8 Signals

[REFUTED] "The signal hub is an inbox with a cursor." There is no inbox in shipped code: `docs/DESIGN_STATE_MACHINE.md:227` records zero Python hits for `mailbox|inbox|pending_report|unread_report|message_stack`, and `docs/DESIGN_SYSTEM_PROMPT.md:76-77` states plainly that there is no inbox (docs/ARCHITECTURE_SPINE.md:111-120).
[MEASURED] The real mechanism is `tools/workspace/notice_delivery.py`: a per-session queued-notice map `_pending` and a monotonic per-session completion cursor `_completion_cursors` (`:582`, read at `:631-640`, advanced only on delivered/queued at `:719-724`). The session-scoped read fails closed — `pending_notices` returns `()` when the session id is unusable: `if not _real_str(session_id): return ()` (`:210-214`) (docs/ARCHITECTURE_SPINE.md:111-120).
[MEASURED] Contrast, and do not confuse the two: `tools/workspace/job_registry.py:356-364` scopes `job()` reads by session but is explicitly fail-**safe** — unattributed records stay readable. Two neighbouring reads, opposite failure directions, both deliberate (docs/ARCHITECTURE_SPINE.md:111-120).

### 1.9 Knowledge base

[MEASURED] `KnowledgeBaseTool` has exactly eleven modes, in this order: `list`, `read`, `append`, `update`, `status`, `search`, `create_domain`, `summary`, `archive`, `health`, `report_friction` (`tools/knowledge_base.py:380-382`) (docs/ARCHITECTURE_SPINE.md:121-142).
[MEASURED] Archive destination is `_archive/{rel_path}` under the KB root (`tools/knowledge_base.py:1636-1637`), default age `_KB_ARCHIVE_DEFAULT_DAYS = 30` (`:71`), applied at `:1567`. It is a **top-level** `_archive/` prefix, which is why the size ratchet's `_is_archived` (`tools/kb_size_ratchet.py:50-52` on dev tip) is a bare `startswith("_archive/")`: literal, case-sensitive, top level only. Archiving into a nested `project/archive/` does **not** exempt a file (docs/ARCHITECTURE_SPINE.md:121-142).
[MEASURED] The size ratchet defines exactly one numeric ceiling, `KB_MAX_NEW_FILE_BYTES = 16384` (`tools/kb_size_ratchet.py:71`), applied to a measured file (`.md` or `.jsonl`) with no baseline entry. Per-file limits are data, not constants — recorded per path in the baseline JSON's `files` map, resolved at `:247` as `limit = KB_MAX_NEW_FILE_BYTES if max_new is None else int(max_new)`. `BASELINE_VERSION = 1` (`:41`) and `MARKDOWN_SUFFIX = ".md"` (`:42`) are not ceilings (docs/ARCHITECTURE_SPINE.md:121-142).
[MEASURED] `scripts/kb_audit.py:552-565` accepts exactly these ratchet/baseline flags: `--baseline`, `--update-baseline`, `--ratchet-record`, `--ratchet-bless`, `--ratchet-force`, `--ratchet-down`; `--update-baseline` and `--ratchet-record` are two spellings of one `dest` on the same `add_argument` call (docs/ARCHITECTURE_SPINE.md:121-142).
[MEASURED] The KB evidence gate exists on branch commit `747fd992` (`feat/kb-evidence-gate`) and NOT on dev tip `0210bb60` — the Spine measured this from a diff of `dev..747fd992`, not from dev. It is `_require_evidence_class` in `tools/knowledge_base.py`, called from `create_domain`, `append` and `update` — deliberately not from `report_friction` or `archive`, because a friction line is not knowledge. The accepted classes are the five in §0.2; a class must open a line then whitespace then the claim; a class inside a sentence or in backticks classifies nothing; a bad entry leaves the file byte-identical. Escape hatch `TM_KB_EVIDENCE_OFF=1`/`true`, default ENFORCE, deliberately not a workspace-config key (docs/ARCHITECTURE_SPINE.md:121-142).
[MEASURED] Therefore, until that branch is merged, appending an unclassified claim to the KB **succeeds**; do not describe the gate as live before the merged commit is on dev (docs/ARCHITECTURE_SPINE.md:121-142).
[MEASURED] Known defect, at the code site and not fixed: `scripts/kb_audit.py:579-582` — `--kb-root` (`:545`, default `DEFAULT_KB_ROOT = ".thoughtmachine/knowledge"` at `:84`) is resolved in `main()` only as `kb_root = Path(os.path.abspath(args.kb_root))` (`:579`), i.e. against the process cwd and not `REPO_ROOT` (`:67`), with an exit-2 guard when it is not a directory (`:580-582`); `tools/kb_size_ratchet.py` never resolves a root — every entry point takes `root: Path`. [UNVERIFIED] no `_resolve_kb_root` helper and no "KNOWN DEFECT" comment exist anywhere in `scripts/kb_audit.py` on this tree at freeze time. Consequence: `--ratchet-record` and `--ratchet-bless` are unrunnable from a linked worktree (docs/ARCHITECTURE_SPINE.md:121-142).
[MEASURED] One tracked baseline, no split: `scripts/kb_size_baseline.json` carries 158 ceilings covering this checkout's KB documents, tracked and gitignored alike (the local-half mechanism - `local=` params, `--split-baseline`, `--assume-tracked-paths` - was deleted at the fold); `pytest -k kb`: 354 passed, 4 skipped. Never run the bare suite (10,371 tests) (docs/ARCHITECTURE_SPINE.md:121-142).
[UNVERIFIED] Roughly 100 of ~140 KB documents carry no `last_verified`, so staleness badges report `unknown` almost everywhere; backfilling from git history is mechanical, asserting each document is expensive. Not started (docs/ARCHITECTURE_SPINE.md:121-142).

### 1.10 `.gitignore` is the shredder

[MEASURED] `.gitignore` on dev tip ends with a `docs/*` catch-all followed by roughly 120 individual `!docs/...` negation lines, and a `.thoughtmachine/knowledge/project/**/*.md` catch-all followed by negations for each named onboarding file. Git cannot re-include a file beneath an excluded **directory**, so several entries need a directory negation plus a `**` re-include, and the ordering is load-bearing (docs/ARCHITECTURE_SPINE.md:143-160).
[MEASURED] This is the mechanism that deleted `KB_SCHEMA_V2.md`: a document written into ignored space is never staged, is gone on the next clone, and leaves every pointer that names it dangling while the pointers survive. Not a backup failure — a silence (docs/ARCHITECTURE_SPINE.md:143-160).
[MEASURED] Operating rule, non-negotiable: a new public document needs its own negation line in `.gitignore`, in the same commit, or it does not exist; for the Spine that line is `!docs/ARCHITECTURE_SPINE.md` (docs/ARCHITECTURE_SPINE.md:143-160).
[MEASURED] `.thoughtmachine/handoffs/` is untracked **and** unignored, so it shows as untracked work in every shared checkout — a landmine for any `git add .`; operator ruling recorded by the Spine: local scratch. `.worktrees/` is ignored, `wt/` is not yet (the `/wt/` ignore lives on an unmerged branch), hence `?? wt/` in a fresh checkout (docs/ARCHITECTURE_SPINE.md:143-160).
[MEASURED] On this tree the negation pair this snapshot relies on is present: `!docs/onboarding/` at `.gitignore:190` and `!docs/onboarding/**` at `.gitignore:191`, with the reason above them — `docs/*` excludes the directory itself and git cannot re-include files beneath an excluded directory (source: .gitignore:185-191).

### 1.11 Residuals — the known-unfixed list

[MEASURED] Residual 1: stop is not observed inside a blocking tool call (§1.4); fix site `agent/core/tool_executor.py:413-418` or an interruptible tool call — **not** `worker_runtime.py` (docs/ARCHITECTURE_SPINE.md:161-170).
[MEASURED] Residual 2: `scripts/kb_audit.py:579-582` — root resolution in `main()` makes ratchet record/bless unusable from a worktree (§1.9) (docs/ARCHITECTURE_SPINE.md:161-170).
[MEASURED] Residual 3: no `last_verified` on most KB documents, so staleness is unknown rather than reported (§1.9) (docs/ARCHITECTURE_SPINE.md:161-170).
[MEASURED] Residual 4: no single terminal-status guard symbol in `job_registry.py`; three inline copies kept in sync by hand (§1.6) (docs/ARCHITECTURE_SPINE.md:161-170).
[MEASURED] Residual 5: `tools/kb_size_ratchet.py` per-file limits are baseline data, so a ceiling change is a data change, not a code review (§1.9) (docs/ARCHITECTURE_SPINE.md:161-170).

### 1.12 Maintenance contract for this file

[MEASURED] Every entry carries a class tag and, where applicable, a `file:line`; re-verify a cite before relying on it, because line numbers move between commits and between worktrees; and never restate a document you have not read in the same session — link it in the Spine's §1 instead (docs/ARCHITECTURE_SPINE.md:171-177).
[MEASURED] When a belief is measured false, move it to `[REFUTED]` with the cite that refutes it; do not delete it, the refutation is the value. When the Spine and a design doc disagree, the code wins, then the Spine, then the design doc (docs/ARCHITECTURE_SPINE.md:171-177).

The living `docs/ARCHITECTURE_SPINE.md`, not this section, is authoritative. This section is a condensation frozen at `8f11716e`; the Spine is maintained by the contract restated in §1.12, and where the two differ the Spine wins.

## 2. Threat model, security boundary, invariants

### 2.1 The threat model — what the system is actually defending and against whom

[MEASURED] The audit is ordered by the operator's ranked fears, not by module, and its unit of proof is a four-part frame: Claim (one falsifiable sentence), Chokepoint (`path:line`), Receipt (the test that goes red if that line is deleted), Residual (what the claim does not cover) (docs/threat-model-audit-2026-12-10.md:19-24).
[MEASURED] Verdict vocabulary is fixed and is deliberately not a severity scale: ENFORCED, ENFORCED-BUT-NARROWER-THAN-DOCUMENTED, DECISION-LAYER-ONLY, UNPROVEN, WISH, FALSE-AS-STATED, UNVERIFIABLE-OFFLINE (docs/threat-model-audit-2026-12-10.md:32-40).
[MEASURED] `UNPROVEN` in that document means *unreceipted*, not *absent*: the code may well assert the thing and no test would notice if the assertion were deleted, because the code is not the guarantee, the receipt is (docs/threat-model-audit-2026-12-10.md:26-28).
[MEASURED] Commit audited `efb98a16`; the method was static reading of the enforcement paths plus targeted execution of the existing suite, 195 passed and 4 skipped (docs/threat-model-audit-2026-12-10.md:7-9).
[MEASURED] Four assets are defended, each written as a fear: the truthfulness of the permissions the user is shown; the operator's computer, on which the agent must never execute outside a named gate; the kill switch, which must be absolute; and one workspace's authority, which must never reach another (docs/threat-model-audit-2026-12-10.md:66, :76, :89, :99).
[MEASURED] Two further assets ride in the cross-cutting rows: `api_key` never leaving the agent in serialized state (X.2), and the merge gate actually being enforced (X.4) (docs/threat-model-audit-2026-12-10.md:109-118).
[MEASURED] The document carries no adversary taxonomy and no severity scale anywhere in it; it is an audit of gates, not a penetration test, and "no exploit payloads were written" (docs/threat-model-audit-2026-12-10.md:55-57).
[MEASURED] The actors that do appear are named by the failure each one produces: a model-driven agent spending authority it was granted; a tool that declares a narrow category then instantiates and runs a wider tool out of `tools.TOOL_CLASSES`, a confused-deputy class (docs/SECURITY_BOUNDARY.md:45); the stdio MCP client, a child process spawned outside the port (docs/threat-model-audit-2026-12-10.md:240); a repository admin holding ruleset `bypass_actors` (X.4); and an external control plane, declared out of scope (docs/threat-model-audit-2026-12-10.md:53-54).
[MEASURED] The headline is a distribution, not a list of breakages: of the 27 claims in §1, 16 are ENFORCED, 4 UNPROVEN, 4 FALSE-AS-STATED, 1 WISH, 1 ENFORCED-BUT-NARROWER-THAN-DOCUMENTED and 1 UNVERIFIABLE-OFFLINE (docs/threat-model-audit-2026-12-10.md:61-118).

### 2.2 The security boundary as it stands

[MEASURED] The boundary is two mechanisms and nothing else: a container envelope and a per-call gate. Neither is a setting and neither is a snapshot — the envelope is a birth certificate, so changing it means a different container rather than an edited flag, and the gate is re-evaluated from what is on disk at that moment, not from what a session was told at startup (docs/SECURITY_BOUNDARY.md:7-12).
[MEASURED] The envelope is pinned by test, not by intent: `network_mode == "none"`, `cap_drop == ["ALL"]`, `security_opt == ["no-new-privileges:true"]`, `read_only is True`, `mounts == []` (tests/test_container_create_spec.py:252-268, cited at docs/SECURITY_BOUNDARY.md:16-18).
[MEASURED] Free-use container memory default is `2g`; `512m` survives only as the git-resource ceiling and the visual-render cap (agent/config/defaults.py:151, :158, cited at docs/SECURITY_BOUNDARY.md:20).
[MEASURED] A weaker recipe presented at exec time is denied rather than downgraded: exit 126, empty stdout, `exec_calls == []`; what was asked for and what was recorded are both checked (tests/test_container_exec_hardening_drift.py:197-247, tests/test_container_record_hook.py:416-423, cited at docs/SECURITY_BOUNDARY.md:20-23).
[MEASURED] What crosses the boundary is authority, and the crossing is re-read per call: `agent/core/tool_executor.py:815` and `:829` read the authority for the tool being executed from the filesystem on each call and delegate to `security/security_gate.py:1133`, whose disk read is `:1072`, invoked at `:1220`, fail-closed at `:1223-1241`. No cached permission set is carried forward (docs/SECURITY_BOUNDARY.md:25-28).
[MEASURED] The kill switch crosses nothing: `agent/core/tool_executor.py:417-418` re-reads the stop signal before each batch of tool calls, `:433` refuses the batch once set, `:445-455` records a skipped result for every remaining call; the single exemption is one named tool riding a `'PAUSED'` signal, matched by value and never by truthiness (docs/SECURITY_BOUNDARY.md:30-36).
[MEASURED] The sanctioned route to host execution is one port: all tool-invoked host execution funnels through `thoughtmachine/host_port.py:557` (`host_run`) under the ordered contract at `:574-587`; `host_bash` authorizes only on `"allow"` (`:83`), spent at `:671-697`; the operator kill switch is honoured at `:656-669` (rows 2.1-2.3, docs/threat-model-audit-2026-12-10.md:76).
[MEASURED] That route is not the only door, and the source says so: "`host_run()` is *a* door to host execution, not the only one" (docs/host-port.md:32).
[MEASURED] git is a sanctioned container path and refuses loudly instead of silently falling back to the host (row 2.7) — but that guarantee is mock-based and decision-layer only (docs/SECURITY_BOUNDARY.md:38-42).
[MEASURED] `docs/SECURITY_BOUNDARY.md` was last reconciled 2026-12-01 against dev `c1d30960` (docs/SECURITY_BOUNDARY.md:5); the audit is dated 2026-12-10 against `efb98a16` (docs/threat-model-audit-2026-12-10.md:7), so where the two disagree the later-dated audit wins.

### 2.3 The boundary's known holes

[MEASURED] There is no HIGH-severity list to copy: the audit has no severity scale, only the verdict vocabulary (docs/threat-model-audit-2026-12-10.md:32-40). Its harshest class is FALSE-AS-STATED — the repository's own prose contradicted by the repository's own code or tests — and exactly four claims sit in it: 1.4, 2.5, 2.6, 2.8 (docs/threat-model-audit-2026-12-10.md:66, :76). The file ranks nothing inside that class, so a "top 3" in its own words does not exist; all four, flatly:
[MEASURED] 2.5 — the stdio MCP client bypasses the port. `tools/mcp_client.py:239-247` is a bare `subprocess.Popen([self.command] + self.args)`, and `tests/test_mcp_client_uses_host_port.py:200-225` **pins the bypass** (row 2.5 at docs/threat-model-audit-2026-12-10.md:76; section heading `### 3.3 The stdio MCP client bypasses the port — and a test currently pins the bypass` at :240).
[MEASURED] 2.8 — "every permitted host call is audited" is false. `thoughtmachine/host_port.py:230-266`: `_audit_path` returns `None` when there is no `audit_dir`/env/log root and `_write_audit` "never raises", so a permitted call with no audit destination executes unrecorded (row 8.6, docs/threat-model-audit-2026-12-10.md:537-556).
[MEASURED] 2.6 — "git never runs on the operator's host" is false. `tools/git_info_tool.py:393-425`, with `:417-424` returning `"host"` when the catalog says so; `tests/security/test_git_execution_mode.py:39-44` asserts host mode wins (row 8.2, docs/threat-model-audit-2026-12-10.md:537-556).
[MEASURED] 1.4 — the permission vocabulary cannot express *how much* authority separately from *under what rule* it is spent. `security/security_gate.py:212` and `:332` define one ordered scale `banned(0) < read(1) == connect(1) == none(1) < ask(2)`, and `write_on_feature_branch` had to be wedged in at `:216` as rank 2.5 (row 1.4, docs/threat-model-audit-2026-12-10.md:66).
[MEASURED] 1.5 — a truthful permission badge for the UI is a WISH: no chokepoint exists, and `SecurityGate` returns one string per grain (row 1.5, docs/threat-model-audit-2026-12-10.md:66).
[MEASURED] UNPROVEN, flatly: 1.3 no receipt that effective permissions are never served from a cache (the absence of `lru_cache` is a negative, not a receipt); 2.4 and 3.3 no test flips the kill-switch config between two calls; 4.4 the resource envelope is measured on the four hardening axes only, with network, mounts and privileged not jointly measured (docs/threat-model-audit-2026-12-10.md:66, :76, :89, :99).
[MEASURED] 2.1 stands at ENFORCED-BUT-NARROWER-THAN-DOCUMENTED: the "one chokepoint" claim is backed by a static AST census carrying declared holes (docs/threat-model-audit-2026-12-10.md:216).
[MEASURED] The tool-wrapping hole is guarded by convention and review, not by a gate. The AST no-tool-wrapping guard lives at `.thoughtmachine/working_docs/tool_no_wrapping_guard.py`, outside `tests/`, so default collection ignores it (`pyproject.toml:51-52`); the repo has no `.pre-commit-config.yaml`; `tests/test_tool_no_wrapping.py` has never existed on `dev`; and rule (a), "no `tools/**` module imports another tool", is violated about a dozen times in shipped code. Do not quote a violation count: two censuses exist and disagree (docs/SECURITY_BOUNDARY.md:65).
[MEASURED] The merge gate has a named bypass: ruleset 24214086 grants `bypass_actors` to the repository role and the API reports `current_user_can_bypass: "always"`, so an admin can merge a red change every time; the gate constrains everyone who is not an admin (docs/SECURITY_BOUNDARY.md:83; verdict X.4 UNVERIFIABLE-OFFLINE at docs/threat-model-audit-2026-12-10.md:109-118).
[MEASURED] Authority snapshots are not covered: what the user is shown about permissions can outlive the permissions themselves (docs/SECURITY_BOUNDARY.md:83, pointing at docs/DESIGN_AUTHORITY_RECONCILER.md).
[MEASURED] Eight prose corrections were required before any document may assert the corresponding claim: 8.1 free-use memory is `2g`, not `512m`; 8.2 git can run in host mode; 8.3 the "host execution" band must split into enforced / named exception / what closes it; 8.4 the mutation anchor `agent/core/tool_executor.py:401` is a blank line, the PAUSED branch is `:445`; 8.5 the permission-gate citation moves to `agent/core/tool_executor.py:815,:829`; 8.6 auditing is best-effort; 8.7 `docs/BRANCH_PROTECTION.md` is not verifiable offline; 8.8 `enabled_tools` no longer lives at the cited `agent/core/agent.py` lines (docs/threat-model-audit-2026-12-10.md:537-556).
[MEASURED] The proof itself has a remaining gap: containerised git is proven at the decision layer only, mock-based (`tests/security/test_git_execution_mode.py:19`), and no test drives a real `docker run` (docs/SECURITY_BOUNDARY.md:38-42, :83).

The full text lives in the named documents — `docs/threat-model-audit-2026-12-10.md`, `docs/SECURITY_BOUNDARY.md`, `docs/host-port.md` — and this section is the Gen-70 reading of them, not a replacement.

### 2.4 The invariants

[MEASURED] `docs/MACHINE_INVARIANTS_AND_LORE.md` carries the invariant list as `## 3. Invariants` (`:93`), a four-column table headed `# | Invariant | Why it matters | Cite` (`:95`) whose rows run `:97-110` and number exactly fourteen, ids `I1` through `I14`. No `INV-n` id form occurs in the table, and none is invented here.
[MEASURED] What an invariant means in this tree is fixed by the preamble, not the table: "the slowly-changing layer: the invariants that must stay true, the failure modes they prevent, and the traps that have already caught someone" — "not a feature tour, not a changelog" (`docs/MACHINE_INVARIANTS_AND_LORE.md:5-7`).
[MEASURED] The authority rule is stated flatly: "when this document and the code disagree, the code wins and this document is a bug." Fix the document in the same change (`docs/MACHINE_INVARIANTS_AND_LORE.md:19-20`). Every line number in the file, including its own, is "a hint to grep, not as truth" (`:16-17`), on the evidence of a pass in which `docs/ARCHITECTURE_MACHINE_MODEL.md` had three code facts right and all four coordinates wrong (`:9-16`).
[MEASURED] Two labels are used deliberately: **Verified** — cited to a line read in this checkout; and **Reported history (not reconstructable from the code)** — consistent with the code, substantiated by no artefact in the tree, "do not build on it" (`docs/MACHINE_INVARIANTS_AND_LORE.md:24-27`).

[MEASURED] **I1** — the default runtime mode is `process`; thread mode is explicit opt-in. Why it matters: the whole isolation story is that one line (`docs/MACHINE_INVARIANTS_AND_LORE.md:97`).
[MEASURED] **I2** — an invalid `WORKER_RUNTIME_MODE` raises instead of falling back, so a typo cannot silently downgrade isolation (`docs/MACHINE_INVARIANTS_AND_LORE.md:98`).
[MEASURED] **I3** — all child→parent events go through the outbox, which is built before `start()`; the failure it prevents is drop or reorder of the first incarnation's events (`docs/MACHINE_INVARIANTS_AND_LORE.md:99`).
[MEASURED] **I4** — the outbox is the process's only writer and `seq` has exactly one owner, because a second writer breaks the ordering guarantee (`docs/MACHINE_INVARIANTS_AND_LORE.md:100`).
[MEASURED] **I5** — `_frame_sink` is a non-blocking `put`, so a heartbeat tick never waits on the socket (`docs/MACHINE_INVARIANTS_AND_LORE.md:101`).
[MEASURED] **I6** — bus registration happens in `run()` and is versioned by `epoch`, so a stale incarnation cannot overwrite a live one (`docs/MACHINE_INVARIANTS_AND_LORE.md:102`).
[MEASURED] **I7** — `_registry_lock` and `_bus_registry_lock` are separate locks, so bus bookkeeping cannot block the worker registry (`docs/MACHINE_INVARIANTS_AND_LORE.md:103`).
[MEASURED] **I8** — no registry-lock critical section contains a spawn or IPC (`docs/MACHINE_INVARIANTS_AND_LORE.md:104`).
[MEASURED] **I9** — tests import *this* checkout's packages, and a static guard enforces it (`docs/MACHINE_INVARIANTS_AND_LORE.md:105`).
[MEASURED] **I10** — no file under `tools/` may import another tool class or look up `TOOL_CLASSES` at runtime (`docs/MACHINE_INVARIANTS_AND_LORE.md:106`).
[MEASURED] **I11** — host execution goes through `host_run`, which re-checks identity → kill switch → grant → env → cwd → argv, in that order; the claim is structural, not convention (`docs/MACHINE_INVARIANTS_AND_LORE.md:107`).
[MEASURED] **I12** — `stop` detaches and `kill` is the only termination path, because "stop" must be recoverable (`docs/MACHINE_INVARIANTS_AND_LORE.md:108`).
[MEASURED] **I13** — a timeout does not stop the worker: a timeout is about the caller, not the worker (`docs/MACHINE_INVARIANTS_AND_LORE.md:109`).
[MEASURED] **I14** — a declared state never overrides a measured one, because a stale declaration cannot fail and so outlives the fact it names (`docs/MACHINE_INVARIANTS_AND_LORE.md:110`).

[MEASURED] The narrative, unnumbered companion ledger is `.thoughtmachine/knowledge/project/architecture_invariants.md` (9,698 B, 171 lines). Each entry names the invariant in one sentence, **where it is enforced** (`file:symbol`, so it can be read and verified), **what breaks** when it is violated, and a pointer to the long-form document (`:25-30`).
[MEASURED] It is not a design document and not a second home for any content class: it owns exactly one class — "cross-cutting invariants that a re-derivation would break" — and points at design docs rather than restating them, per `KB_MAP.md`'s "one class, one home" (`:32-40`).
[MEASURED] It carries no `I<n>` ids and no table; it is grouped by area — "1. The container permission envelope" (`:43`), "2. Host access: one chokepoint, checked at the point of action" (`:106`), "2a. The killswitch is fail-closed and shares one config read" (`:124`), "2b. The grain is a category name" (`:135`) — and closes with "How to add an invariant here" (`:159`).
[INFERRED] The division of labour is therefore: `docs/MACHINE_INVARIANTS_AND_LORE.md` numbers the machine's hard core (`I1`-`I14`, one row each, with "why it matters"), while the knowledge-base ledger keeps the shorter cross-cutting list with enforcement coordinates and the pointer discipline.

### 2.5 CDD — Contract-Driven Development

[REFUTED] `CDD` is not "concept-driven development": a case-insensitive grep for `concept-driven` / `concept driven` over this tree (excluding `.git`, `.worktrees`, `.venv`, `temp`) surfaces no document using the phrase — the single hit is this generation's own build plan, `.thoughtmachine/working_docs/gen70-onboarding-build.json:8`.
[MEASURED] The definition, verbatim (`docs/onboarding/NEW_ENGINEER_HANDBOOK.md:1492`): "**CDD** | Contract-Driven Development. No claim without a test that can fail. No test without a mutation that proves it bites. No cross-layer claim without a cross-layer test."
[MEASURED] What CDD demands of an engineer in this repo, leg by leg:
[MEASURED] A claim is admissible only with a test that can fail — no claim without one (`docs/onboarding/NEW_ENGINEER_HANDBOOK.md:1492`).
[MEASURED] A test is admissible only with a mutation that proves it bites; a test that cannot be made to fail proves nothing (`docs/onboarding/NEW_ENGINEER_HANDBOOK.md:1492`).
[MEASURED] A claim that crosses layers needs a cross-layer test; a same-layer test does not discharge it (`docs/onboarding/NEW_ENGINEER_HANDBOOK.md:1492`).
[MEASURED] A doc claim that cannot be tested must be marked rather than asserted plainly: the glossary's next two rows define `UNVERIFIED` as the "explicit label for a claim nobody has demonstrated" (`:1493`) and require any claim about a moving file to be a dated snapshot, `verified at dev@<SHA>` (`:1494`).
[MEASURED] That is also the handbook's own Rule zero: "where a fact could not be verified from a file, it says so"; on finding a statement marked `UNVERIFIED`, "do not build on it silently — ask, or verify it yourself and correct this file" (`docs/onboarding/NEW_ENGINEER_HANDBOOK.md:21-23`).
[MEASURED] The hard rules that give CDD teeth day to day (`docs/onboarding/NEW_ENGINEER_HANDBOOK.md:795`): a test must not depend on the suite's order (`:800-803`); must not depend on a global it did not set itself (`:804-805`); must never assert a margin equal to the production constant it measures (`:806-808`); and must name the symbol, not the line number, because "line numbers rot" (`:809-810`).
[INFERRED] Applied to documentation, CDD is the same standard behind the audit's harshest verdict class, FALSE-AS-STATED — a claim the repository's own prose makes and the repository's own code or tests contradict (rows 2.3 above).


## 3. Historical incidents

The four incidents a Gen-70 engineer is expected to know. None was fixed by tightening a check; each ended as a rule about where authority may live. Each entry has the same shape — WHAT HAPPENED / HOW IT WAS CAUGHT / THE FIX / WHAT REMAINS.

### 3.1 The paginate laundering hop (found and removed, Gen 48)

[MEASURED] **WHAT HAPPENED.** `PaginateTool` declared `required_categories = ["filesystem:read"]`, then accepted a tool *name*, instantiated that class from the global `tools.TOOL_CLASSES` registry and ran it — no second check (`.thoughtmachine/knowledge/project/machine_history_and_vision.md:97-98`; `.thoughtmachine/knowledge/personal/handoffs.md:544`). The gate evaluates the top-level tool's declared categories, never what the call reaches (`agent/core/tool_executor.py:419` → `:468-469`, quoted at `docs/ARCHITECTURE_MACHINE_MODEL.md:295-296`).
[MEASURED] **WHY THE DECLARATION WAS A LIE.** It was a claim about the entry point standing in for a claim about the work: pre-fix, a stock filesystem-only profile really did construct `ContainerRemoveTool` and `HostBashTool` (`.thoughtmachine/knowledge/personal/handoffs.md:583-584`). The forwarded context dict also omitted `workspace_id` — containment *and* attribution defect, reachable from workers (`docs/ARCHITECTURE_MACHINE_MODEL.md:301-302`). The knowledge base names it **authority laundering**: a cheap declared cost fronting for an expensive real one (`.thoughtmachine/knowledge/project/machine_history_and_vision.md:103`).
[MEASURED] **HOW IT WAS CAUGHT, AND THE FIX** — three attempts, the first two patches; filed 2026-10-23 as `ticket-bug-paginate-tool-bypasses-required-categories.md` (`docs/ARCHITECTURE_MACHINE_MODEL.md:304-322`; `.thoughtmachine/knowledge/project/machine_history_and_vision.md:114-116`).
[MEASURED] `8aa17e0d` contained the forwarded context fields (`_CONTEXT_FIELDS`), but wrote them as a list of **paths**, so `workspace_id` — not a path — was never in it: a containment list is not an identity list.
[MEASURED] `0c125856` re-gated inside `execute()` — `get_required_categories(params)` run through the executor's own `check_required_categories` before instantiation, fail-closed if the gate cannot be imported — plus `_NEVER_FORWARD = ('workspace_id',)` and `_NEVER_PAGINATE`, a structural blocklist needed because several blocked tools declare **no** categories at all (`.thoughtmachine/knowledge/personal/handoffs.md:545-546`).
[MEASURED] `4a4bd692` deleted the tool: 223 lines gone, 18 tests retired not silently. Rationale, verbatim: *"a safe wrapper is still a wrapper and the class survives wherever the pattern is copied."* The registry entry is now a pointer comment naming `hygiene/no-tool-wrapping` (`docs/ARCHITECTURE_MACHINE_MODEL.md:319-322`).

[MEASURED] **WHAT REMAINS.** Neither guard constant exists in source at freeze time: a grep for `_NEVER_PAGINATE` and `_NEVER_FORWARD` across this tree (excluding `wt/`, `.git`, `.worktrees`, `.venv`, `temp`) hits only documents, knowledge-base notes and saved reports — never a `.py` file — and `tools/paginate_tool.py` does not exist. The names survive as history, not as live guards.
[MEASURED] What the tree still carries is a pointer, `tools/__init__.py:272`: "Removed Gen 48 - tool-wrapping pattern banned as a class (see hygiene/no-tool-wrapping)". The class rule is written but not enforced — `docs/SECURITY_BOUNDARY.md:65`, a correction dated 2026-12-01: "the tool-wrapping guard is parked, not enforced", quoting `.thoughtmachine/knowledge/project/PRIORITIES.md:518` (`:68`).
[INFERRED] So the hole is closed by deleting the pattern's only instance, while the guard that would stop a copy re-opening it is parked: read the ban as doctrine with nothing enforcing it. The three SHAs are documented, not re-verified — this checkout ships no git binary — so the records cited here are the whole evidence for them.

### 3.2 Git hooks: three commit paths, three behaviours

[MEASURED] **WHAT HAPPENED.** One repository, three answers to "do hooks run?" — the answer is a property of the **path**, not of the repo (`docs/ARCHITECTURE_MACHINE_MODEL.md:333-339`).
[MEASURED] **Container:** `-c core.hooksPath=/workspace/.githooks` (absolute, container-mapped), **no** `--no-verify`; the container is the boundary, so repo-local hooks are confined to the workspace dir and allowed to run (`docs/ARCHITECTURE_MACHINE_MODEL.md:337`; code `tools/git_info_tool.py:1541-1554`, comment `:1607-1609`).
[MEASURED] **Host:** hooks neutralized by construction on *every* invocation — `core.hooksPath=/dev/null`, `core.attributesFile=/dev/null`, `diff.external=`, `core.fsmonitor=`, `filter.clean=`, `filter.smudge=` — plus `--no-verify` on commit (`docs/ARCHITECTURE_MACHINE_MODEL.md:338`); pins at `tools/git_info_tool.py:1438-1441`, `--no-verify` prepended at `:1456`, inside `_exec_host_raw` at `:1411`.
[MEASURED] **Bare shell:** whatever `core.hooksPath` resolves to where you stand. `/workspace/.git` is an ~84-byte gitfile into the host worktree gitdir, so the hook that fires is the host's — not a tool path: a human or a stray subprocess (`docs/ARCHITECTURE_MACHINE_MODEL.md:339`; `docs/git_resource_execution_audit.md` section (d)).
[MEASURED] **HOW IT WAS CAUGHT.** `.githooks/pre-commit` was **deleted** in `85035605` because `core.hooksPath` read as *unset* from a bare shell — judged dormant — while the container path sets it explicitly and the hook was live. Lesson: **one shell's default is not a fact about the machine** (`docs/ARCHITECTURE_MACHINE_MODEL.md:341-344`). The inherited incident is therefore not "a host commit that ran the repo's hook" — on the tool paths the host is the one that refuses — but the reverse: a live hook deleted because one shell read it as dormant.
[MEASURED] **THE FIX** (`docs/ARCHITECTURE_MACHINE_MODEL.md:346-353`): host mode no longer *silently* bypasses — if `<workspace>/.githooks/pre-commit` exists in host mode the commit is **refused**, the wording held as one constant `_HOST_COMMIT_HOOKS_REFUSAL` (`tools/git_info_tool.py:50-56`) returned at `:1431` after the probe at `:1423`. The rule: *fail closed only when hooks are configured-but-unenforceable*; silence in the face of unknowability is the bug. The vault-hook mechanism is gone: hooks are the workspace-local `.githooks` dir (container) or fully neutralized (host), nothing else. `tests/security/test_git_hardening.py` pins the container argv and asserts `--no-verify` is absent from it.
[MEASURED] The hardening is **argv level**, in `tools/git_info_tool.py` — not a hook, not the container manager. `docs/git_resource_execution_audit.md` section (d) says so, and its `:1051-1064` / `:1034-1044` citations have drifted: the same constructs now sit at `:1438-1441`/`:1456` and `:50-56`/`:1431`.

[MEASURED] **WHAT REMAINS — the verdict as the docs state it.** Closed on both *tool* paths: nothing repository-controlled runs on the host through `GitReadTool`. **Still open** elsewhere, and the sources say so:
[MEASURED] The bare-shell row has no fix — nothing applies the pins to a human shell or a stray subprocess, and `/workspace/.git` still resolves to the host gitdir (`docs/ARCHITECTURE_MACHINE_MODEL.md:339`).
[MEASURED] Gap **G1**, HIGH: "Resource container `/workspace` bind is READ-WRITE; malicious git hook can mutate the real repo", status "By design", the mitigation a *suggestion* ("Bound further: sanitize `core.hooksPath`, snapshot-restore `.git` after run"), not an implementation (`docs/audit_resource_container_isolation_2026_08_13.md:120`, evidence `infra/resource_container_manager.py:513-519`).
[MEASURED] The host fallback is itself still a MEDIUM gap — git runs as a host subprocess whenever `_use_container_mode()` is False, hooks neutralized but "boundary = host OS", verdict "GAP — MEDIUM (host fallback executes outside the container boundary)" (`docs/audit_resource_container_isolation_2026_08_13.md:35`, `:43`; `_use_container_mode` at `tools/git_info_tool.py:1751`). `docs/SECURITY_BOUNDARY.md:58-61` records that as a **state**, not a dated event: no commit sha, because the container ships no git binary and the tool exposes no pickaxe search.
[MEASURED] Today the refusal cannot fire — no `.githooks` directory exists here (`ls .githooks` → "No such file or directory") — so the pins, not the refusal, protect the host path. A tool commit can also **time out while the hook is still running** (paths staged, HEAD not advanced): weak evidence the suite passed, and never a reason to reach for `--no-verify` (`docs/ARCHITECTURE_MACHINE_MODEL.md:356-359`).

### 3.3 The host-port chokepoint: "three doors" was a docstring, not a design

The claim was written and was wrong; the correction is the state of the tree. Sources are named inline; `:LINE` marks a line read here.

[MEASURED] `thoughtmachine/host_port.py:3-4`, at freeze time: "``host_run()`` is *a* door to the host process surface, **not the only one**. The tree has eight doors, in three kinds, and they do not carry the same guarantees."
[MEASURED] **Door count at freeze time: eight**, counted from the `INVENTORY` rows at `thoughtmachine/host_port.py:16-23` rather than from prose: 2 `gated chokepoint` (`host_port.py`, `security/sandboxed_execution.py`), 1 `ungated at spawn` (`tools/mcp_client.py`), 5 `fixed argv internal`. The table is normative: `tests/test_host_execution_door_inventory.py` (696 lines) parses those rows (`thoughtmachine/host_port.py:12`) and fails on drift in EITHER direction.

[REFUTED] `.thoughtmachine/knowledge/personal/bugs_and_fixes.md:591` quotes `thoughtmachine/host_port.py:1-47` as stating it is "the ONLY module in `thoughtmachine/` or `tools/` permitted to import `subprocess`". The file does not say that at freeze time: its Layering section (`thoughtmachine/host_port.py:45-46`) reads "This module imports ``subprocess`` -- one of several modules that do (see the inventory above)". That KB line records a superseded state, not the code.
[MEASURED] **The defect.** `.thoughtmachine/knowledge/personal/lessons_learned.md:600-602`: the guard pinned the eight-row table in BOTH directions and banned three refuted phrases, green at 21 tests — and "The docstring still opened with **"The tree has three doors"** — over a table listing eight." Found "not by CI but by a worker reading the file to quote it". Rule at `:604`: pin the prose that summarises a table in the same commit; a count sentence is a claim like any other.
[MEASURED] `docs/host-port.md:31-35` carries the correction forward: "`host_run()` is *a* door to host execution, not the only one"; the guarantee is "every site is either through the chokepoint or enumerated in ALLOWED_EXCEPTIONS with a named reason. Not 'every site is through the port.'" — "The pinning is the win; the migration is the follow-up."

**The live bypass.**
[MEASURED] `docs/threat-model-audit-2026-12-10.md:240` is headed `### 3.3 The stdio MCP client bypasses the port — and a test currently pins the bypass`. Its truth (`:243-247`): `tools/mcp_client.py:239-247` calls `subprocess.Popen([self.command] + self.args)` directly inside `StdioMCPClient.start()`, the comment above (`:226-238`) saying the migration is blocked because `host_run_async` (`thoughtmachine/host_port.py:854-881`) is a signature-only stub raising `NotImplementedError`.
[MEASURED] Verified here, not taken from the audit: `tools/mcp_client.py:11` is `import subprocess`, `:239` is `self.process = subprocess.Popen(`, the deferral comment above naming `host_run_async(..., grain="mcp", ...)` as the destination.
[MEASURED] **A test pins the bypass.** `tests/test_mcp_client_uses_host_port.py` (9 tests) holds three assertions that go red the day the hole is closed: `test_mcp_client_still_imports_subprocess` (`:200`), `test_mcp_client_still_calls_subprocess_popen` (`:206`), `test_mcp_client_has_not_been_half_migrated_to_the_host_port` (`:212`) — the last asserting `host_run`/`host_run_async` are NOT called and no `thoughtmachine` import exists. The audit's remedy (`:257-265`): **invert** them, do not delete them — deleted, the bypass goes invisible; inverted, closing the hole turns them green, and they stay red until `host_run_async` stops being a stub.
[MEASURED] The bypass is allowlisted, not merely missed: `tools/mcp_client.py` is a named `ALLOWED_OFFENDERS` entry (`tests/test_host_port_kill_switch.py:252`, site-count pin `:329`) with the written reason "documented async deferral" (`.thoughtmachine/knowledge/project/PRIORITIES.md:499-506`, the **C74** correction, re-measured 2026-11-24 at `3d0be36d`).
[MEASURED] **Status at freeze time: OPEN, pinned open.** `.thoughtmachine/knowledge/project/PRIORITIES.md:498` carries **C74** — "`tools/mcp_client.py` bypasses the host-port chokepoint" — in a block whose header (`:493`) states the moved items "are still open unless the body says otherwise"; the body closes nothing and calls the residual "narrow and real" (`:520-522`). C74's second clause, "~11 other unadjudicated `import subprocess` sites", is corrected in place to **zero**, measured by running that module's own scanner (`:511-513`).
[MEASURED] Not an active breach: mcp is `banned` by default (`thoughtmachine/security.py:155-158`) and in the fail-closed session/ceiling maps (`security/security_gate.py:81-99`, mcp at `:86`, `:95`), so "the bypass is latent: it goes live, ungated and unaudited, the moment mcp is enabled for a workspace" (`docs/threat-model-audit-2026-12-10.md:248-252`).
[INFERRED] The guard measured the rows and never the sentence summarising them, so the sentence was free to lie — the same shape as the neighbouring lesson's negative universal (`.thoughtmachine/knowledge/personal/lessons_learned.md:606-610`).

### 3.4 The vault shredder near-miss: no written record found

A hook, not a history. Read the tags: the absence is the finding, and nothing below reconstructs the event.

[UNVERIFIED] **What the name refers to.** The "vault shredder" was a near-miss in which the ThoughtMachine vault (`~/.thoughtmachine`) was nearly wiped. That is believed, not written down — no primary record was found in this tree, so no detail of it is asserted here.
[MEASURED] **No primary record in `docs/` or the KB at freeze time.** A case-insensitive recursive grep for `shred` over `docs/` and `.thoughtmachine/knowledge/` returns **zero files** (the substring also covers `shredder`).
[MEASURED] Widened to the whole tree (excluding `wt/`, `.worktrees/`, `.git/`, `.venv/`, `node_modules/`, `__pycache__`) the same grep returns three files, all transient, none an incident record: `.thoughtmachine/working_docs/gen70-onboarding-build.json`, listing "Vault Shredder near-miss" only as a keyword in this generation's own build brief; plus two unrelated uses — "claim lists get shredded" in `.thoughtmachine/working_docs/572813b12479.json` and "the difference between a buffer and a shredder" in `.thoughtmachine/tmp/pr-bridge-prep.md:210`.
[MEASURED] **Nearest written evidence:** `.thoughtmachine/knowledge/project/vault_manifest_report.md` (31,336 B) — a report on vault manifest schema, drift checking and repair, not an incident record, itself headed "**Status: OPEN — no code change made (repo read-only).**" (`:508`). Its semantics are quarantine-not-delete: "removed nodes are quarantined as redacted JSON under a hidden `<vault_root>/.quarantine` (mode 0700)" (`:259-260`); repair classifies a node `manual_review` and "**never auto-removes it**" (`:267`); vault-side deletion appears only as what the fix is *not* (`:507-509`).
[UNVERIFIED] That report is not corroboration: it shows a removal path built to quarantine, which is a reason a near-miss would have been survivable, not evidence that one happened.
[UNVERIFIED] No date, commit, session id, severity, scale of data at risk, finder, or recovery appears in any file this pass reached. Anything a later reader "reconstructs" from this subsection is invention.
[PLAN] Close the gap: whoever holds the primary record (a log, a commit, a transcript, an operator note) should write the incident into `.thoughtmachine/knowledge/personal/bugs_and_fixes.md` in the existing `## <date> — <title>` shape — what was at risk, how it was caught, the fix and its commit — then replace this subsection with a [MEASURED] summary citing that entry.
[UNVERIFIED] This subsection exists so the knowledge a near-miss occurred is not silently lost when this generation's working notes are discarded. It is a hook, not a record: it must be **corrected from the primary record by someone who has it**, or refuted. If nobody can find that record, record *that* and delete this entry.

## 4. The three state machines, and what Pause and Stop actually do

### 4.1 The three machines, and the signal that drives each

The authoritative enumeration is `.thoughtmachine/knowledge/project/ARCHITECTURE_HANDOFF_GEN71.md:27`, headed `## §2 Three state machines, and the signal that drives each`. Three, not four, and not to be merged. The design vocabularies are `docs/DESIGN_STATE_MACHINE.md:1` (`# Design · The state machine (turn, tool, worker)`), `docs/CONTROL_PLANE.md:789` (§10) and `docs/audit-pause-stop-timeout.md:1183` ("(three machines, three vocabularies)").

**STM 1 — the agent turn loop.** States in order: `READY` → `RUNNING` → `PAUSING` → `PAUSED`. Driver: "the operator's UI buttons and the LLM's tool calls", recorded as `execution_state_change` rows in `event_log.jsonl` (`.thoughtmachine/knowledge/project/ARCHITECTURE_HANDOFF_GEN71.md:29`).
[MEASURED] That four-state line is the pause path only. The run-state table at `docs/CONTROL_PLANE.md:812-821` adds `STOPPED`, six rows: `RUNNING`+`pause()`→`PAUSING` (`pause_event` set, pause restriction applied, `execution_state_change` emitted); `PAUSING`+turn winds down→`PAUSED` (the model's own summary, worker parks); `PAUSED`+`resume()`→`RUNNING`; `PAUSED`+new operator query→`RUNNING` (implicit unpause, "only while `restriction_reason == 'pause'`"); `RUNNING` or `PAUSED`+`stop()`→`STOPPED`; `STOPPED`+`resume()`→`RUNNING`; `STOPPED`+new operator query→stays `STOPPED`, no implicit unpause.
[MEASURED] Every transition must go through `set_execution_state()` "so that `execution_state_change` is emitted" — `agent/controller/__init__.py:542` assigns `PAUSING` to the field directly, "so that one transition emits nothing" (`docs/CONTROL_PLANE.md:823-827`).

**STM 2 — the context/token monitor.** `NORMAL` → `WARNING` → `CRITICAL`. Driver: the token counter, "not the operator" (handoff `:30`).
[MEASURED] It "restricts the tool surface and does not stop the loop": at `CRITICAL` only `Respond`, `SummarizeTool` and `WorkingDocument` remain. It is the one machine that changes what a turn may do without moving the turn's state.

**STM 3 — the worker job.** Not a chain of states: the envelope carries a terminal `status`, a `producer_status_claim` and `work_complete` (`.thoughtmachine/knowledge/project/ARCHITECTURE_HANDOFF_GEN71.md:31`, `fix/terminal-status-refuses@78b3c92f`).
[MEASURED] `status` describes the JOB ("it ended") and `work_complete` describes the WORK; a `progress` claim on an ended job reads `status: completed, work_complete: false`. `final` is a claim meaning task complete and must map to `work_complete: true`.
[MEASURED] Its vocabulary is worker-defined, not enumerated by the design: CONTROL_PLANE §10.1 (`:797`) gives the worker `status` as "worker-defined string", owned by the worker run loop.
[MEASURED] G3 is open at the handoff: a killed worker's job reads `completed`, not `stopped` — one line, deliberately not yet fixed.

### 4.2 Three axes — three objects, three vocabularies — for one system

`docs/CONTROL_PLANE.md:796` (§10.1, "Three axes, three objects") fixes which object owns which fact:

| Axis | Object | Values | Owner | Must never be used for |
|---|---|---|---|---|
| session lifecycle | `SessionState` | `new`, `continuing`, `resetting` | session / bridge layer | pause or stop |
| run state | `ExecutionState` | `running`, `pausing`, `ready` today; `paused`, `stopped` added here | `AgentController` | session existence |
| worker availability | worker `status` | worker-defined string | worker run loop | operator intent |

[MEASURED] "**Adding `PAUSED` to `SessionState` is rejected.** A paused session has not ended, and neither has a stopped one; session lifecycle and run state answer different questions, and a single enum cannot answer both." Conflating them makes "resume" ambiguous between *continue this turn* and *start a new session* (`docs/CONTROL_PLANE.md:804-810`).
[MEASURED] The audit is less kind than the three-vocabulary framing: "As stated (three machines, three vocabularies) it is true but too kind." Its root cause R-B finds the same park state machine hand-copied three times **inside** `WorkerThread` — `detach()`, `pause()`, `resume()` against their channel-`stop` branches — with the copies already diverged (guarded `resume()` vs an unguarded branch writing `status="ready"`), and concludes "the missing thing is therefore not a shared enum but a **transition function**" (`docs/audit-pause-stop-timeout.md:1182-1190`).
[INFERRED] Three vocabularies is the design, not the defect: the axes are right. What the audit adds is that a vocabulary only holds when one implementation reads it — strings without a transition function drift apart per copy.

### 4.3 Pause vs Stop vs Timeout

Verbatim, `docs/CONTROL_PLANE.md:829-840` (§10.3, "The four semantics"):

> **Pause** is a soft wind-down: the current turn is asked to stop, is summarised, and the agent parks with state intact and resumable.
>
> **Stop** is a hard abort: the turn is abandoned, its partial output is not committed, no summary is produced, and the worker is parked or detached.
>
> **Timeout** is a detach: the caller stops waiting; it says nothing about what the work is doing. Resumability is §9 question 3.

[MEASURED] The fourth semantic in the same block, implicit unpause, "clears the pause restriction and nothing else. It is not a resume of a stopped turn, and it never clears the token restriction" (`:840`).
[MEASURED] **The current turn, Pause:** asked to stop, not aborted. The audit (`:531`): "Reading mode is advisory: the model is nudged to summarise and reply `Respond`; remaining tool calls are *rejected* one by one (`agent/core/tool_executor.py:320`), not aborted."
[MEASURED] **The current turn, Stop:** abandoned (`:832`).
[MEASURED] **In-flight work, Pause:** it reaches a tool only if that tool polls `pause_event` — `infra/container_manager.py:2645`, `infra/resource_container_manager.py:1667`, `tools/sleep_tool.py:189`; everything else sees it at the next boundary (`docs/audit-pause-stop-timeout.md:530`).
[MEASURED] **Partial output:** Stop does not commit it (`:832`); on a Timeout "the report must leave now or go on the stack" (`docs/DESIGN_STATE_MACHINE.md:196-198`), and the stack is design only, not implemented (`:206`).
[MEASURED] **The summary:** only Pause produces one ("the model's own summary", `docs/CONTROL_PLANE.md:814`); Stop produces none by ruling (`:832`).
[MEASURED] **Resumability:** Pause parks with state intact — measured, a worker resumed, recalled its own last task unprompted and continued at 53,603 tokens (`ARCHITECTURE_HANDOFF_GEN71.md` §3). Stop leaves `STOPPED`, and a new operator query does not unpause it (`docs/CONTROL_PLANE.md:820`). Timeout's resumability is explicitly deferred to §9 question 3.
[MEASURED] **What a caller may conclude:** from a Timeout, nothing about the work — the definition says so; from a Stop, that the turn was abandoned and nothing was summarised; from a Pause, that state is intact and resumable.
[MEASURED] **The measured contradiction, Stop:** the Worker panel Stop is DETACH, not a terminate; the only real terminate is `worker_thread.kill()`, which `WorkerManager.stop_worker` maps to. `Worker(action='stop')` answers `status:"detached"` (`tools/worker_thread.py:7281`) before the worker has parked (`docs/audit-pause-stop-timeout.md:873-878`, `:1174-1177`). The word "stop" promises an end it does not deliver.

### 4.4 Known residuals at freeze time

The audit's defect register records what was still open; three rows are marked **blocker** (`docs/audit-pause-stop-timeout.md:1398-1419`).

[MEASURED] **D16 (blocker):** "a pause cannot unblock a turn already waiting on a worker (300+60 s, then \"timeout\")" — `tools/worker_thread.py:1841`, `tools/worker_timeout.py:61-78` (`:1413`).
[MEASURED] **D19 (blocker):** "the detached-TTL reaper has no production caller; detached workers are permanent (containers sweep-exempt)" — `tools/worker_manager.py:809` (no caller), `:207-238`, `infra/container_manager.py:5289` (`:1416`). The audit's own words: detach is "a **one-way transition into an unswept, un-reaped state** that survives until process exit" (`:886`).
[MEASURED] **D22 (blocker) — the clearest contradiction of the stated Timeout semantics:** the "hard deadline" reports `timeout` "while the worker is alive, parked and sweep-exempt", because `_hard_deadline_fallback` (`tools/worker_timeout.py:141`) calls `thread.stop()`, which is detach (`:889-890`, `:1419`). Timeout is defined to say nothing about the work; here it also leaves the work running while reporting a terminal label.
[MEASURED] **D15:** "a pause exit emits `session_stop{stop_reason:\"completed\"}`" (`agent/controller/__init__.py:858-861,889`) — a pause reporting completion. **D18:** "two indistinguishable farewells; the transcript cannot show \"interrupted\"" (`:1412`, `:1415`).
[MEASURED] The handoff measured the same shape from the log side: a pause emits both `execution_state_change → paused` and `session_stop {\"stop_reason\":\"interrupted\"}`, "so log forensics cannot separate an operator Pause from an operator Stop" (`ARCHITECTURE_HANDOFF_GEN71.md` §3).
[UNVERIFIED] Those two records are not reconcilable from the text: the audit pins a pause's `stop_reason` to `completed` at `agent/controller/__init__.py:889`, the handoff reports `interrupted` in an observed event order. Whether these are the same emit site is established by neither. Re-measure before quoting either value as current.
[MEASURED] **D3:** resume is gated on *observed* `status == "paused"`, so paused-mid-turn workers are never resumed (`web_ui/backend/bridge.py:1845-1847`, `:1402`); the verdict box answers "Does Resume restore what Pause suspended? **No.**" (`:533`).
[MEASURED] **The hard detach does not exist.** `docs/DESIGN_STATE_MACHINE.md:178-183`: "the claimed detach site `tools/worker_thread.py:3422-3425` is inside `pause()`", "Nothing collects a detached worker's final `Respond`", naming `docs/audit-pause-stop-timeout.md:714` and `docs/DESIGN_TURN_LIFECYCLE.md:177`. The message stack that would collect it is design only (`:206`).
[MEASURED] Two holes `docs/DESIGN_STATE_MACHINE.md:163-169` names as measured and out of its slice: whether the narrowed-allow-list notice is visible in the current turn (**UNMEASURED**), and `AgentController.continue_session` calling `self.resume()` unconditionally, so "a queued message therefore cancels a pause rather than waiting behind it" — C132 territory.
[PLAN] No code was written for any of these at freeze time; the audit assigns each register row a smallest fix, a cost and a remediation order (`docs/audit-pause-stop-timeout.md:1442`).

## 5. The knowledge base and its evidence gate

The knowledge base (KB) is the agent-facing notebook under `.thoughtmachine/knowledge/`. Two mechanisms police it: an evidence gate on what may be written, and a byte ratchet on how large an existing file may grow. The gate is the one most often misreported.

### 5.1 The evidence gate

[MEASURED] `tools/kb_schema.py:80-86` defines `EVIDENCE_CLASSES` as a tuple of five tokens, in this order: `MEASURED`, `INFERRED`, `PLAN`, `REFUTED`, `UNVERIFIED`.
[MEASURED] The comment above it (`tools/kb_schema.py:78-79`) declares the set closed and case-sensitive: "`[measured]` is not a class, it is a near-miss."
[MEASURED] The tag pattern is built from that tuple at `tools/kb_schema.py:92-95`: `^\[(MEASURED|INFERRED|PLAN|REFUTED|UNVERIFIED)\][ \t]+\S`, compiled with `re.MULTILINE`. Three rules live in that pattern: the tag OPENS the line, it is bracketed and upper-case, and the trailing `\S` demands at least one non-space character of claim.
[MEASURED] The docstring above the pattern (`tools/kb_schema.py:88-91`) says it in words: a tag "inside a sentence, in backticks, or with nothing after it names a class but says nothing about a claim, so it does not match".
[MEASURED] The refusal is `KnowledgeBaseTool._require_evidence_class` at `tools/knowledge_base.py:1412`, returning `str | None` — a message means refused, `None` means compliant.
[MEASURED] It REFUSES the write; it does not warn. `tools/knowledge_base.py:1415-1417`: `append`, `update` and `create_domain` call it "before any byte is written -- a refusal leaves the file byte-identical"; the docstring at `:1419` calls the tag rule "the whole gate". The three call sites are `:1096`, `:1535` and `:1786`.
[MEASURED] An unknown class is refused with its own message, "does not know the class {token!r} -- allowed: {allowed} (upper case, in brackets); nothing was written", where `allowed` is `", ".join(kb_schema.EVIDENCE_CLASSES)` (`tools/knowledge_base.py:1442`) — the message therefore prints the five tokens in the file's own order.
[MEASURED] A line-opening bracket with no claim after it is refused separately as "found the class tag but no claim after it" — the branch at `:1448` tests `not token or token in kb_schema.EVIDENCE_CLASSES`. A class written mid-sentence or in backticks is refused as "requires the tag to begin a line" — the test at `:1462` is `token.strip() in kb_schema.EVIDENCE_CLASSES`.
[MEASURED] The fallback for an entry whose lines open with no bracket at all spells the set out literally: "one of [MEASURED] [INFERRED] [PLAN] [REFUTED] [UNVERIFIED] followed by a space and the claim; nothing was written" (`tools/knowledge_base.py:1467-1471`).
[REFUTED] `[OPERATOR-RULED]` is not an evidence class. The set is exactly the five tokens above, and any other bracket token is refused as an unknown class; a previous generation that reported a fourth or fifth variant outside that tuple was wrong.
[MEASURED] Escape hatch: `TM_KB_EVIDENCE_OFF=1` (or `true`) is checked first and skips the gate entirely; the default is ENFORCE, and there is "deliberately no workspace-config key" for it (`tools/knowledge_base.py:1424-1427`).
[MEASURED] `report_friction` and `archive` deliberately do NOT call the gate: "a friction-log line is not knowledge" (`tools/knowledge_base.py:1429-1430`).
[MEASURED] The same tuple is enforced a second time on the front-matter `evidence:` field: `if evidence not in EVIDENCE_CLASSES:` at `tools/kb_schema.py:310`, allowed list joined at `:313`.

### 5.2 The size ratchet

[MEASURED] `scripts/kb_size_baseline.json` is 7,654 bytes with five top-level keys: `files`, `free_bytes`, `note`, `recorded_at`, `version`.
[MEASURED] `files` is an object of 158 entries mapping a KB-relative POSIX path to an integer ceiling; no key appears twice (parsed with `object_pairs_hook`, which reports duplicates, and reported none). `free_bytes` is 16384, `version` is 1, `recorded_at` is `2026-12-16T15:49:30+00:00`.
[MEASURED] The baseline's own `note` states the intent: "Frozen ceilings: these are the sizes the KB had when the ratchet was installed, not targets. Growth is a finding; lowering any ceiling is always allowed."
[MEASURED] A byte CEILING is a frozen per-file number, not a target: `tools/kb_size_ratchet.py:4-8` — "A ratchet instead freezes the size each file has TODAY as a ceiling and only ever complains about growth. Shrinking is not punished - it makes the ceiling slack".
[MEASURED] `evaluate` yields eight outcomes and exactly two are findings (`tools/kb_size_ratchet.py:9-30`): `grown` and `oversized-new`; `shrunk`, `absent`, `unbaselined`, `append-only`, `declared-overage` and `overage-expired` are advisory only.
[MEASURED] Exceeding a ceiling produces a `grown` finding carrying current bytes, the ceiling, the delta and a percent, with a message ending "split the file, or raise the ceiling deliberately with --ratchet-record --ratchet-bless {rel}" (`evaluate`, `tools/kb_size_ratchet.py:240` and its `grown` branch). `tests/test_kb_size_ratchet.py:94-106` asserts that shape exactly: `(bytes, ceiling, delta) == (160, 100, 60)` and `percent == "60.0%"`.
[MEASURED] The finding becomes an exit code only under `--strict`: `scripts/kb_audit.py:48` ("Exit is 0 even with findings unless `--strict`; findings are a report") and `:631` (`return 1 if (args.strict and findings) else 0`).
[MEASURED] A ceiling is raised by naming the path. `record` is asymmetric: "adding an entry is always allowed, raising a ceiling requires the caller to name the path (`bless`) or to force every raise, and LOWERING one is a deliberate act of its own (`--ratchet-down`)" (`tools/kb_size_ratchet.py:32-39`). The CLI threads `bless`/`force` through `write_baseline` (`scripts/kb_audit.py:397`) and tells the caller to "re-run with `--ratchet-bless {path}` or `--ratchet-force`" (`:406`).
[MEASURED] A measured file with no baseline entry larger than `KB_MAX_NEW_FILE_BYTES = 16384` (`tools/kb_size_ratchet.py:71`) is an `oversized-new` finding (`:297`), except under `_archive/` where there is no baseline entry (`:290`).
[MEASURED] The ratchet governs the knowledge base and NOT `docs/**`: the audit CLI's root defaults to `DEFAULT_KB_ROOT = ".thoughtmachine/knowledge"` (`scripts/kb_audit.py:84`), and `scan` walks `root.rglob("*")` keeping every path whose `Path(rel).suffix.lower()` is in `MEASURED_SUFFIXES = (".md", ".jsonl")` (`tools/kb_size_ratchet.py:65`, suffix test `:186`). All 158 baseline keys are KB-relative; 157 end in `.md`, and the one left over is `friction.jsonl` (see §5.4).
[INFERRED] Nothing under `docs/` is measured by this ratchet, so no `docs/` file carries, or can breach, a KB ceiling.

### 5.3 How to use the KB

[MEASURED] Two scopes, chosen by the `scope` parameter (`tools/knowledge_base.py:321-333`, `:455`): `workspace` (`.thoughtmachine/knowledge/`, local to the project) and `global` (`~/.thoughtmachine/global/`, user-wide, with `system/` read-only built-in reference and `user/` read-only personal notes).
[MEASURED] The global KB is read-only for agents — "append/update/create_domain are refused there; use scope=workspace for writable notes" (`tools/knowledge_base.py:332-333`); the check is `if self.scope == "global" and mode in write_modes` (`:563`).
[MEASURED] Workspace domains the tool names (`tools/knowledge_base.py:334-340`): `system_architecture`, `development_guides`, `roadmap`, `bugs_and_fixes`, `lessons_learned`, `task_tracker`. `create_domain` adds custom ones, and `list` shows the built-ins plus custom files (`:792`).
[MEASURED] The `mode` field's `Literal` (`tools/knowledge_base.py:380`) admits exactly eleven values: `list`, `read`, `append`, `update`, `status`, `search`, `create_domain`, `summary`, `archive`, `health`, `report_friction`; an unknown mode answers "Unknown mode: ... Supported modes: ..." with the same eleven (`:600`).
[MEASURED] Permission cost per mode (`tools/knowledge_base.py:357-372`): `read`/`search`/`list` need `filesystem:read`; `append`/`update`/`create_domain`/`archive`/`report_friction` need `filesystem:write`; `status` and `summary` need none.
[MEASURED] `list` with `tree=true` renders an indented navigation tree carrying "a per-file [tier | staleness | owner] badge" (`tools/knowledge_base.py:343`, `:468`). Tier is one of `0,1,2,3` (`tools/kb_schema.py:76`); the staleness verdict the badge carries is one of `fresh`, `stale`, `expired`, `unknown` (`tools/knowledge_base.py:2038`).
[MEASURED] `mode=append` writes the entry under a `## {date} — {summary}` heading unless the entry already opens with its own `## ` heading, in which case it is written as-is so it is never double-headed (`_mode_append`, `tools/knowledge_base.py:1474-1480`).
[MEASURED] The payload field is `entry`, not `content`, and `mode` is mandatory: pass `content` and the tool answers "Error: entry parameter is required for append mode" (`.thoughtmachine/knowledge/project/development_guides.md:615`).
[MEASURED] `report_friction` records "a tool, permission or protocol limitation that stopped you from completing the task. Appends ONE line to the workspace friction ledger; append-only, never edited" (`tools/knowledge_base.py:353-355`); the ledger is `friction.jsonl` at the KB root (`FRICTION_FILENAME` at `tools/kb_schema.py:774`, `friction_path` at `:875-877`).
[MEASURED] Where a given content class belongs is tabulated in `.thoughtmachine/knowledge/project/KB_MAP.md` (3,601 bytes; front matter: tier 1, owner infra, last_verified 2026-12-05): current state in `.thoughtmachine/knowledge/project/status.md`, design decisions in pinned `project/design_*.md`, patterns and lessons in `.thoughtmachine/knowledge/personal/lessons_learned.md`, fixed bugs in `.thoughtmachine/knowledge/personal/bugs_and_fixes.md`, task history in `.thoughtmachine/knowledge/personal/task_tracker.md` — under the rule "one class, one home. A second site for the same class is a bug."
[MEASURED] The practical rule that makes an entry pass: the gate looks only for at least one line that OPENS with a legal tag followed by a real claim — no other property of the entry is checked (`parse_evidence_tag` succeeds on `_EVIDENCE_TAG_RE.search(text)`, `tools/kb_schema.py:328`).
[MEASURED] `.thoughtmachine/knowledge/project/development_guides.md` (71,272 bytes) contains no how-to section on the KB itself: grepping it for "knowledge base", "KnowledgeBase", "evidence" and "friction" returns only the payload-shape note at `:615` and two unrelated uses of the word "evidence".

### 5.4 The one design tension

[MEASURED] `friction.jsonl` IS under a byte ceiling: `scripts/kb_size_baseline.json` carries `"friction.jsonl": 47342` — the only non-`.md` key among the 158 — and the ratchet measures `.jsonl` as well as `.md` (`MEASURED_SUFFIXES = (".md", ".jsonl")`, `tools/kb_size_ratchet.py:65`, suffix test `:186`), so the ledger is scanned and sized like any other measured file: 48,618 bytes on this tree, already past the 47,342 ceiling. Because `friction.jsonl` is in `APPEND_ONLY_JOURNALS`, `evaluate` reports that overage as an `append-only` advisory and NOT as a finding; `test_a_baselined_ledger_is_ratcheted_like_a_markdown_file` still pins the `grown` finding for a `.jsonl` ledger that is NOT exempt (`events.jsonl`).
[MEASURED] It stays green because the exemption is by CLASS, not by an absent number: `APPEND_ONLY_JOURNALS = frozenset({"friction.jsonl"})` (`tools/kb_size_ratchet.py:102-104`) is honoured by `evaluate` itself — the three policy constants `APPEND_ONLY_JOURNALS`, `DECLARED_KB_OVERAGE` and `DECLARED_KB_OVERAGE_UNTIL` (`tools/kb_size_ratchet.py:93-107`) are applied there, so an exempt journal over its ceiling is an `append-only` advisory rather than a `grown` finding, a declared path within its declared bytes is a `declared-overage` advisory, and the map stops excusing anything once its deadline has passed. The exemption is therefore no longer a test-layer fact alone: `exempt = set(DECLARED_KB_OVERAGE) | APPEND_ONLY_JOURNALS` (`tests/test_kb_size_ratchet.py:975`) remains in the real-KB guard as belt-and-braces, and the split tool skips those paths too (`tests/test_kb_split_md.py:585-588`). The worry that an append-only ledger sits under a frozen byte ceiling — structurally at odds with itself, since a merge of two copies unions the lines — is therefore real at the data level, and answered by class exemption rather than by the absence of a ceiling.
[INFERRED] Neither mechanism described in this section bounds the ledger's length; the append-only ledger grows unchecked by the ratchet at any size.


## 6. Roadmap W12/W13, and what is still open

Sources are named inline; `:LINE` marks a line read for this section.

### 6.1 The next two waves

[MEASURED] The two wave headings are `### W12 — Worker Instances` (`.thoughtmachine/knowledge/project/v3_roadmap.md:305`) and `### W13 — Credentials & MCP` (`:311`). The block's provenance line states the wave intent below it is the operator's `[O]`, that `[V]` marks where engineering reality already constrains a wave, and that "Do not treat an `[O]` line as a spec — it is the destination, and the design pass for each wave is still owed" (`.thoughtmachine/knowledge/project/v3_roadmap.md:296`).
[MEASURED] **W12 contains**, verbatim (`.thoughtmachine/knowledge/project/v3_roadmap.md:306-309`): "Make workers physical, visible entities" — an instance is "a thing with an id, a lifecycle and a face in the UI, not a transient thread behind a name"; "Sleep / Join as async tools" — a worker can be parked and resumed and the spawning agent can *join* it, which "replaces today's blocking spawn as the default pattern"; and one bug fix, the worker token-reuse bug `[V, reproduced live 2026-11-06]`, where `spawn(force=true)` rehydrates the previous transcript from disk so a worker "can be born already over `critical_threshold_tokens` (observed 92k and 99,298 → every tool refused with `not allowed. Reason: token`, zero commands run, and it answered from stale memory instead of failing)". The stated fix is "auto-compact or refuse at spawn", plus stopping the reporting of a post-prune `token_usage` that hides the saturated start.
[MEASURED] W12's existing surface as the roadmap records it (`:309`): `Worker` exposes list/spawn/check/query/stop/submit_query/job_status/join/wait_for_job/pause/reset, with branches `feat/worker-instance-ui`, `feat/worker-tray-truth-fields`, `feature/worker-cap-reset-continue`.
[MEASURED] **W13 contains** (`:312-313`): "Secure vault injection" — credentials handed to a tool or container at the moment of use and scoped to that call, "never exported into an environment a worker can dump"; and "Network allowlists" — gate the internet per workspace or per tool, because "the container simply has no route worth speaking of, which is not the same thing as a policy". The named footholds (`:314`) are KB `design_credential_resource` and `personal/w2_credential_closeout`; the wave is stated to be about "injection and egress, not storage".
[MEASURED] W13 carries a limits note (`:315`): the agent container cannot reach Docker at all (no CLI, no `/var/run/docker.sock`), so egress and allowlist work "cannot be validated from inside the sandbox — it needs a host-side test lane".
[MEASURED] **The stated order** is one line (`:320`): "Sequenced order for the next Main: **W11 → W12 → W13 → W14**, with the boot-hang and pagination fixes (status §Owed) taken *before* W11, because both waves land more UI and a 35 s boot tax is paid on every test cycle." W14, the ThoughtMachine → Tima naming migration, is at `:317-319` and is ruled **last**.
[MEASURED] `.thoughtmachine/knowledge/project/PRIORITIES.md:789` and `:791` restate both waves in one line each, inside the block headed `## Archived (pre-Gen 42 brain dump — do not read as current work)`: "**W12 (Worker Instances):** Physical UI for workers, Sleep/Join async tools, editable Modes." and "**W13 (Credentials & MCP):** Scoped vault injection, MCP connections, Network allowlists."
[INFERRED] Those archived lines are not the spec. They add "editable Modes" to W12 and "MCP connections" to W13, neither of which appears in the corresponding `v3_roadmap.md` wave block, and the block labels itself as not current work. Where the two disagree, the roadmap wave owns the slot: its decay note (`:328`) says live status lives in `PRIORITIES.md` "and in the W11-W14 wave plan above", and that "`### W12 — Worker Instances` owns the worker-instance slot".
[MEASURED] `docs/W11_NORTH_STAR.md` gives the target use case for "W11-W13" (`:2-3`) and each wave's part in it: W11 is the `run_location: host` declaration, W13 is the security plane — the solver executes via `host_port.py`, with allowed executables and argument schemas (`:7`) — and W12 is the async plane: "Solver runs take minutes. The agent uses `spawn -> job_id -> poll -> fetch`, not a blocking call" (`:8`).

**CAUTION — "W12" names two different waves in this tree. Do not conflate them.**
[MEASURED] `docs/DESIGN_WORKERS.md:123` is headed `### W12 — Kill requires an owner and a name`, and belongs to that document's own local W1–W12 enumeration of rulings: `:237` states "W1–W4 and W6–W11 are rulings against measured behaviour, not descriptions of it", and the W12 entry there rules that "Termination is operator-only, from the UI, of a named instance; a model may not choose a kill target".
[REFUTED] The belief that these are the same W12 does not survive reading either heading. The roadmap's W12 is Worker Instances — a visible instance, Sleep/Join, the token-reuse bug. The `DESIGN_WORKERS.md` W12 is a kill-authority ruling. The same wave number carries unrelated content in the two files.
[INFERRED] Practical rule: cite the file together with the wave number, never the bare string "W12".

### 6.2 Live status at freeze time

[MEASURED] The live W12 status is a dated entry in `.thoughtmachine/knowledge/personal/task_tracker.md`, headed `## 2026-12-14 — **[MEASURED] W12 status — 2026 (commit cdd0ea79 + 8a7fa39c, ...` (`:444`). Note the path: the tracker lives under `personal/`, not `project/`.
[MEASURED] The entry's own header records both commits as "both LOCAL, unpushed: my env has no git credential, TM_GIT_ASKPASS_SECRET unset — operator must push" (`:446`).
[MEASURED] **DONE — `W12-1`, the cogwheel** (`:448`): `WorkerInstanceConfigModal.jsx` (new, 773 lines) plus 13 tests; reads `GET /workers/{name}/config/effective`; shows live vs template vs definition with per-field tier badges; two actions, "Apply to this instance now" (persist:false, ephemeral) and "Save to template" (inline confirm, persist:true, template-wide); the verdict block prints the backend's own `tier/applied_live/durability/unpersisted_fields/persist_error`, and a 409 `requires_respawn` "renders amber, no optimistically-false success".
[MEASURED] **DONE — `W12-2`, the hierarchy** (`:449`): instances already nested under definitions (`worker-template-row` / `worker-instance-row`); added a 2px `#45475a` left border, an indent, explicit template/instance labels, and a `#N` chip with dedupe (`coder#2` no longer renders `#2` twice).
[MEASURED] **DONE (bug) — the phantom `tools` field** (`:450`): `/workers/active` never sends `tools`, and the normaliser's `?? []` made every instance claim "0 tools"; now `tools_reported` distinguishes absent ('—') from a true empty array.
[MEASURED] **BLOCKED — `W12-3`, the async "waiting on N workers"** (`:451`): "needs Main Agent's event contract: event names, identity field (`turn_id`/`message_id`/hub `seq`), upsert-vs-append, whether a partial updates an existing id". The block is on a decision owed by another agent, not on code.
[MEASURED] The entry also records a payload trap (`:452`): definition-side names are not config-side names — `max_tokens` → `token_limit`, `warning_threshold_tokens` → `token_monitor_warning_threshold`, `critical_threshold_tokens` → `token_monitor_critical_threshold`, mapped in `DEFINITION_CONFIG_FIELD_MAP` at `agent/core/agent.py:192-204`; `tools`/`description`/`name` are not `AgentConfig` fields and so cannot go through the config POST at all.
[MEASURED] Test counts as recorded in the entry (`:453`): "Tests after W12: 79 passed / 9 files. Full frontend suite last known: 1038 passed, 5 skipped, 0 failures."
[UNVERIFIED] None of those results was re-run for this document. They are quoted from the tracker entry, at the lines named, and were not re-measured at freeze time.
[INFERRED] W12 was therefore **partial** at freeze time: the visible, editable instance surface landed, the async Sleep/Join half did not, and the roadmap's W12 text (`.thoughtmachine/knowledge/project/v3_roadmap.md:306-309`) is wider than the three line items this entry tracks.

### 6.3 What is still open

Top five, from the live registers. Ids are as written there.

[MEASURED] **M1** — "Container create **+ exec** unification (one hardened-create primitive, one exec wrapper)", status "**IN FLIGHT — design pass delivered, no code**", risks moved "R3/F1, R1, R4/F2 (three top-10 risks at once)" (`.thoughtmachine/knowledge/project/open_items_register.md:56`). The register carries the ruled order: `R1 verify → M1 design → M1 execute (R2 folded in) → R3/R4 close → M3 → M2 → M5 → M7 → M6 → M8` (`:65`).
[MEASURED] **B5** — "Container drift checker is blind + computes the opposite `desired`", status "CONFIRMED LIVE" (`.thoughtmachine/knowledge/project/open_items_register.md:41`): the name lookup omits the `-<session_tag>` suffix and two SSOTs disagree, so any visible container in a permissive-network workspace is "a **guaranteed false drift**".
[MEASURED] **B4** — "Container notes race", status "OPEN — fix direction agreed" (`:40`): a fixed shared non-exclusive temp filename plus an unlocked read-modify-write; the probe measured 10 of 24 concurrent writes lost, the error swallowed by design.
[MEASURED] **B11** — "`git_write commit` sweeps pre-staged files", status "OPEN / recurring" (`:47`): commit runs with no pathspec, so the whole index is committed — "3rd occurrence in 48 h; cost one bad commit, repaired host-side".
[MEASURED] **C114** — "The heavy required CI jobs carry no `timeout-minutes`, so a real hang burns GitHub's 360-minute default before it fails", status "**Open.**" (`.thoughtmachine/knowledge/project/PRIORITIES.md:782`); the measured fix is `timeout-minutes: 30` on each of those jobs. Register §3 also carries **R2 still open**: 10 undeclared `AgentConfig` fields, including two security-relevant container flags (`.thoughtmachine/knowledge/project/open_items_register.md:76`).

**Residuals already measured earlier in this document**, not re-derived here:

[MEASURED] The **bare-shell git-hook path has no fix** — nothing applies the hook pins to a human shell or a stray subprocess, and `/workspace/.git` still resolves to the host gitdir (§3.2, `docs/ARCHITECTURE_MACHINE_MODEL.md:339`).
[MEASURED] Gap **G1**, HIGH, is **STILL OPEN**: "Resource container `/workspace` bind is READ-WRITE; malicious git hook can mutate the real repo", status "By design", with the mitigation only a suggestion — "Bound further: sanitize `core.hooksPath`, snapshot-restore `.git` after run" (§3.2, `docs/audit_resource_container_isolation_2026_08_13.md:120`).
[MEASURED] The **host fallback gap is MEDIUM**: git runs as a host subprocess whenever `_use_container_mode()` is False, hooks neutralized but "boundary = host OS", verdict "GAP — MEDIUM (host fallback executes outside the container boundary)" (§3.2, `docs/audit_resource_container_isolation_2026_08_13.md:35`, `:43`).
[MEASURED] The **stdio MCP client bypasses the host-port chokepoint and a test pins the bypass**: `tools/mcp_client.py:239-247` is a bare `subprocess.Popen([self.command] + self.args)`, and `tests/test_mcp_client_uses_host_port.py:200-225` goes red the day the hole is closed (§2.3, row 2.5 at `docs/threat-model-audit-2026-12-10.md:76`). Status at freeze time: OPEN, pinned open (C74, `.thoughtmachine/knowledge/project/PRIORITIES.md:498`).
[MEASURED] The **no-tool-wrapping AST guard is parked, not enforced** — it lives at `.thoughtmachine/working_docs/tool_no_wrapping_guard.py`, outside `tests/`, so default collection ignores it, and the repo has no `.pre-commit-config.yaml` (§2.3; `docs/SECURITY_BOUNDARY.md:65` quoting it from `PRIORITIES.md`).
[MEASURED] Citation drift inside that last residual: `docs/SECURITY_BOUNDARY.md:67` attributes the quoted sentence to `.thoughtmachine/knowledge/project/PRIORITIES.md:518`; at freeze time the sentence "The AST no-tool-wrapping guard is parked, not enforced" sits at `.thoughtmachine/knowledge/project/PRIORITIES.md:527` (C75). Line 518 is inside the C74 MCP block. Quote the sentence, re-locate the line.

## 7. Corrections appendix — things this generation got wrong

A frozen snapshot is allowed to be wrong. It is not allowed to be silent about having been wrong when it was written. Each entry below is a belief held while this document was being built, and the measurement that displaces it. Shape: FALSE BELIEF / WHAT IS ACTUALLY MEASURED / SOURCE.

### 7.1 The corrections

**(i) "The KB has four evidence classes."**
[REFUTED] The count is five. `tools/kb_schema.py:80-86` defines `EVIDENCE_CLASSES` as `MEASURED`, `INFERRED`, `PLAN`, `REFUTED`, `UNVERIFIED`, and the same tuple builds the entry-parsing regex (`tools/kb_schema.py:93`), so the fifth class is the set the gate actually accepts.
[MEASURED] `tools/kb_schema.py:78-79` states the set is closed and case-sensitive: "`[measured]` is not a class, it is a near-miss."
[MEASURED] `[OPERATOR-RULED]` appears nowhere: a recursive grep for it over `tools/` and `tests/` returns 0 matching lines. It is not a legal tag, whatever surrounding prose may say.

**(ii) "Token counting lives in `models.py`."**
[MEASURED] `agent/core/token_counter.py` exists (5,845 bytes) and is exported at `agent/core/__init__.py:7` as `from .token_counter import TokenCounter`.
[INFERRED] The belief is not merely incomplete: it names the wrong module, so a reader who follows it edits the wrong file.

**(iii) "`notice_delivery.py` implements the Signal Hub inbox."**
[MEASURED] `tools/workspace/notice_delivery.py` exists (33,070 bytes) and is the canonical system-notice delivery path.
[MEASURED] It carries no signal-hub or inbox reference: a case-insensitive grep for `signal.hub`, `signalhub` and `inbox` inside that file returns 0 matching lines.
[MEASURED] There is no `signal_hub*.py` module in the main checkout: a tree-wide find for that name returns 0 files.

**(iv) "The size ratchet holds 96 shredded ceilings."**
[REFUTED] `scripts/kb_size_baseline.json` is 7,654 bytes, has 5 top-level keys (`files`, `free_bytes`, `note`, `recorded_at`, `version`), and `files` holds 158 entries. Parsed with `object_pairs_hook` reporting duplicates, it yields no duplicate key at any level. There is no 96 in it.
[MEASURED] No key in `files` contains the string "shred" or "ceiling": the ceilings are per-path integers, not shredded records. Full derivation in §5.2.

**(v) "The tree has three doors."**
[REFUTED] That was a docstring, not a design — `host_port.py`'s prose opened with "three doors" over an `INVENTORY` table listing eight rows. At freeze time the count is eight: 2 gated chokepoint, 1 ungated at spawn, 5 fixed argv internal.
[MEASURED] Full entry, sources and the test that pins the table: §3.3. Re-read it there; do not re-derive it from this line.

**(vi) "The vault shredder near-miss is a recorded incident."**
[UNVERIFIED] No written record was found. A case-insensitive recursive grep for `shred` over `docs/` and the knowledge base returns zero files; the only tree-wide hits are this generation's own build brief and two unrelated uses of the word. The nearest artifact is a vault manifest report, which is not an incident record.
[MEASURED] Full entry: §3.4. That subsection is a hook, not a record, and says so in its own text.

**(vii) "The threat model ranks findings by severity."**
[REFUTED] It ranks nothing. The audit has no severity scale, only a verdict vocabulary, and it is verdict-based: of the 27 claims in its §1, 16 are ENFORCED, 4 UNPROVEN, 4 FALSE-AS-STATED, 1 WISH, 1 ENFORCED-BUT-NARROWER-THAN-DOCUMENTED and 1 UNVERIFIABLE-OFFLINE.
[MEASURED] Full entry: §2.1 for that distribution, §2.3 for the boundary's known holes. A "top 3" in the audit's own words does not exist; any list presented as one is invented.

### 7.2 What to do when you find another one

[PLAN] **Measure before you assert.** Run the command, read the line, then write the sentence. A claim you have not sourced is `[UNVERIFIED]` in that word — not a fact wearing a citation-shaped decoration.
[PLAN] **Name the instrument, not the conclusion.** "`grep -rn` over `tools/` and `tests/` returns 0 lines" is evidence; "there is no such tag" is the inference drawn from it. Write both, in that order, so the next reader can re-run the first and audit the second.
[PLAN] **Keep the correction in the KB, with an evidence tag.** A fix that lives only in a chat turn or a diff comment is lost at the next rebuild. An entry whose first line opens with `[REFUTED]` passes the gate and tells the next reader what the wrong belief was, which is the part a corrected sentence alone destroys.
[PLAN] **If a document in this snapshot is wrong, the living source wins.** The tree, the tests and the code are the measurement; this file is one day's reading of them. Cite the living source, and correct this file by appending — a frozen snapshot is corrected forward, never quietly edited.
[INFERRED] One pattern behind (i)–(vii): a summarising sentence was written over a table and never re-checked when the table changed. Pin the prose that summarises a table in the same commit that changes the table (§3.3).

---

END OF FROZEN SNAPSHOT — GOAL 70 — frozen at dev commit 8f11716e — this document is not maintained; when it and a living source disagree, the living source wins.
