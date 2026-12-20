# ARCHITECTURE_SPINE

**What this file is.** The router for this machine's knowledge: which document is authoritative for what, which beliefs are measured, and which widely-held beliefs this repository has measured to be FALSE. It is deliberately short. It is not a tutorial and not a brain dump.

**What this file is not.** It is not an overview of the system. Deep material already exists and is linked in §1; duplicating it here would create a second copy that rots out of sync. Every generation must resist rewriting this file from memory.

**The one rule.** A claim without a cite is a hypothesis, not knowledge. `[MEASURED]` means a command was run and its output is quoted, or a `file:line` was read. `[INFERRED]` means derived from something measured but not itself observed. `[UNVERIFIED]` means believed and not checked — say so. `[REFUTED]` means this repository measured it FALSE; the refuted belief stays written down, because a refutation that is not recorded gets re-invented. `[PLAN]` means intent, not fact.

**Provenance of this revision.** All `[MEASURED]` line numbers were taken on dev tip `0210bb60` (plus one diff against branch commit `747fd992`, plus `:127` and `:137` alone re-measured on dev tip `c0ec9cda` — no other line in this file was re-measured). Line numbers drift between trees and between commits: re-verify a cite before relying on it, and never copy a cite from a different worktree — this repository has been bitten by exactly that, `tools/kb_size_ratchet.py`'s `_is_archived` sits at `:50-52` in one tree and `:115-117` in another.

---

## 1. Router: which document is authoritative

[MEASURED] sizes below are `wc -c` on dev tip `0210bb60`.

| Question | Read | Size |
|---|---|---|
| What must I not break? | `docs/MACHINE_INVARIANTS_AND_LORE.md` | 44,320 B |
| Full onboarding course | `docs/onboarding/NEW_ENGINEER_HANDBOOK.md` | 97,843 B |
| Shortest correct entry | `docs/ONBOARDING.md` | 11,210 B |
| How the machine is shaped | `docs/ARCHITECTURE_MACHINE_MODEL.md` | 23,172 B |
| The trust boundary | `docs/SECURITY_BOUNDARY.md` | 6,812 B |
| The single host port | `docs/host-port.md` | 29,422 B |
| KB rules and tiers | `docs/KB_POLICY.md` | 7,994 B |
| Branch/worktree/PR loop | `docs/worktree-sop.md` | — |
| What CI actually runs | `docs/testing/ci_process.md` | — |
| Seat handoff state | `.thoughtmachine/knowledge/project/HANDOFF.md` | 23,953 B |
| KB navigation | `.thoughtmachine/knowledge/project/KB_MAP.md` | 3,601 B |

[MEASURED] `wc -c` over ten files returns 264,191 B in total, and that measurement includes `docs/GEN72_SESSION_REPORT.md` (15,864 B), which is listed as an archive candidate below rather than in the table above. **The "100 kB onboarding document" this generation was asked to write already exists**, at `docs/onboarding/NEW_ENGINEER_HANDBOOK.md` (97,843 B), tracked and shipping. Writing another one would have been the tenth competing onboarding document. This spine exists instead of it.

[MEASURED] design docs, all present and tracked: `docs/DESIGN_STATE_MACHINE.md`, `DESIGN_WORKERS.md`, `DESIGN_KNOWLEDGE_BASE.md`, `DESIGN_KB_KINDS.md`, `DESIGN_RESOURCES.md`, `DESIGN_CREDENTIALS.md`, `DESIGN_NARROWED_HOST.md`, `DESIGN_TURN_LIFECYCLE.md`, `DESIGN_INNER_SIGNALLING.md`, `DESIGN_NERVOUS_SYSTEM.md`, `DESIGN_CONTROL_CHANNEL.md`, `DESIGN_CONTROL_AUTHORITY.md`, `DESIGN_AUTHORITY_RECONCILER.md`, `DESIGN_SYSTEM_PROMPT.md`, `DESIGN_UI_RENDERING.md`, `CONTROL_PLANE.md`, `CONTRACTS.md`, `GUARANTEES.md`, `CAPABILITIES.md`, `W11_NORTH_STAR.md`.

[MEASURED] per-generation narrative docs that are candidates for archiving once their content is absorbed: `docs/GEN72_SESSION_REPORT.md` (15,864 B), `docs/gen70-dispatch-triage-2026-12-11.md`, `docs/gen79-tooling-handoff.md`, `docs/gen80-engineer-report.md`, `docs/DISPATCH_022_MEASURED.md`, `docs/DIRECTION_2026-11-22.md`, `docs/DIRECTION_2026-11-22_GEN67.md`, `docs/DIRECTION_2026-11-24_GEN67_RULINGS.md`, `docs/DIRECTION_2026-12-01.md`.

[MEASURED] the generation numbering is broken: files named GEN72, gen79 and gen80 coexist while the session writing this called itself Gen 70. Generation numbers belong in commit messages, not filenames.

---

## 2. Topology

[MEASURED] by tree listing on `0210bb60`.

**Host-side Python, in-repo:** `agent/core/` (`agent.py`, `state.py`, `tool_executor.py`, `token_counter.py`, `context_overflow.py`, `conversation_manager.py`, `turn_transaction.py`, `turn_demand.py`, `llm_client.py`, `ir.py`, `stream_events.py`, `message.py`, `worker_context.py`), `agent/controller/`, `agent/presenter/`, `agent/config/` (incl. `resource_catalog.py`, `resource_catalog.json`, `models.py`, `defaults.py`, `secret.py`, `vault_drift.py`), `agent/knowledge/` (`base.py`, `global_kb.py`, `codebase_kb.py`, `codebase_indexer.py`, `dependencies.py`), `agent/credentials/injector.py`, `agent/logging/`, `agent/events.py`, `agent/control_ledger.py`.

**The permission boundary is its own package, `security/`** — `admission_gate.py`, `gate_helpers.py`, `permission_axis.py`, `resource_catalog.py`, `sandboxed_execution.py`, `security_gate.py`. It is not under `agent/` and it is not under `tools/`; look here first when reasoning about what a tool is allowed to do.

**Tool surface:** `tools/` — 40 modules including `knowledge_base.py`, `kb_schema.py`, `kb_size_ratchet.py`, `git_info_tool.py`, `git_write_tool.py`, `host_bash_tool.py`, `docker_code_runner.py`, `mcp_client.py`, `mcp_manager.py`, `mcp_server_connect.py`, `summarize_tool.py`, `respond.py`; and `tools/workspace/` with 20 modules: `worker_thread.py`, `worker_runtime.py`, `worker_runtime_process.py`, `worker_runtime_main.py`, `worker_runtime_protocol.py`, `worker_manager.py`, `worker_lifecycle.py`, `worker_execution.py`, `worker_container.py`, `worker_bodies.py`, `worker_registry.py`, `worker_query.py`, `worker_timeout.py`, `worker_stale_watchdog.py`, `job_registry.py`, `pause_delivery.py`, `notice_delivery.py`, `command_channel.py`, `inflight_journal.py`, `working_document.py`, `worktree_defaults.py`.

**Backend:** `web_ui/backend/{server,bridge,event_forwarder}.py`. `server.py` is large (the single uvicorn binding is at `:7372-7377`; the FastAPI app object at `:1853-1857`; default port at `:7244-7249`).

[MEASURED] `web_ui/frontend/src/components/` gained the W12 batch: `WaitingOnWorkers.jsx`, `WorkerInstanceConfigModal.jsx`, `WorkerManagementPanel.jsx`, `ChatPanel.jsx`, with `waitingOnWorkers.js` and tests.

---

## 3. The state machines

### 3.1 Pause — it arrives, and it arrives as a restriction

[MEASURED] `agent/core/state.py:69` — `'pause': RestrictionRule((), severity=30)`. Restriction rules narrow `AgentState.get_allowed_tools()`.

[MEASURED] mid-stream pause sets `_turn_end_reason='paused_midstream'`, stop signal `'PAUSE'`; `_finalize_paused_stream` yields `stream_paused` and persists `paused_draft` — `agent/core/agent.py:2223-2232`, `2890-2932`. **No `Respond` is issued by the pausing party.**

[MEASURED] nuance that is easy to get wrong: a pause landing *after* a normal tool batch does **not** truncate. `agent/core/agent.py:2646-2667` grants one wind-down turn and continues; the docstring at `agent/core/agent.py:1549-1552` says it outright — "It does NOT stop, truncate or interrupt the running turn -- the turn concludes itself".

[REFUTED] "Pause does not arrive at all." False. Pause is the mechanism that *does* work: it narrows the tool surface so the turn must conclude.

### 3.2 Stop — it arrives, but not while a tool call is running

[MEASURED] two distinct channels: `agent/controller/__init__.py:59` (`self.stop_event`) and `:66` (`self.halt_event`), wired as `stop_check` / `halt_check` at `:738` / `:761`. The docstring is explicit that hard stop "only truncates the running turn. It is checked by the agent mid-stream via halt_check."

[MEASURED] the stop flag is polled in exactly two places: at turn start (`agent/core/agent.py:1922`) and between tool calls (`agent/core/tool_executor.py:413-418` — `stop_signal = stop_check() if callable(stop_check) else None`). There is no poll inside a blocking tool call.

**Consequence, and this is the load-bearing sentence of this section:** a parent agent blocked inside `Worker(spawn)` cannot observe stop. The parent's poll sites are turn-start and between-calls; the child keeps running until it finishes on its own. "Stop never arrives" is therefore true *for a blocked parent*, not true in general.

[MEASURED] the worker's own flag is `tools/workspace/worker_thread.py:2973`, `:3714`, exported as `worker_cfg["stop_check"] = self._stop_event.is_set` at `:5319`; `worker_runtime.stop()` is only a control frame (`tools/workspace/worker_runtime.py:1854-1881`).

[REFUTED] "check the stop flag inside the tool loop in `worker_runtime.py`." `tools/workspace/worker_runtime.py` has no tool loop at all. The fix belongs at `tools/workspace/worker_runtime.py`'s callers or, for the agent side, at `agent/core/tool_executor.py:413-418` — a tool call must be interruptible, not merely checked between calls (see `docs/design-interruptible-tool-calls.md`).

**Residual, deliberately not fixed:** stop is not observed inside a blocking tool call. This is documented, not closed.

### 3.3 Token ladder

[MEASURED] `agent/config/models.py:97` — `DEFAULT_TOKEN_LIMIT = 80_000`; `:105` — `TOKEN_LIMIT_WARNING_OFFSET = 15_000`. A validator `derive_token_monitor_thresholds` (`agent/config/models.py:573-605`, fields declared at `:357-358`) derives `token_monitor_warning_threshold = max(1, limit - 15_000)` and `token_monitor_critical_threshold = max(1, limit)`: the warning is 15,000 tokens below the budget, and the critical point **is** the budget. Consumer: `agent/core/state.py:260-262` (both `None` means no ladder, `TokenState.LOW`). Related: `SAFETY_MARGIN = 1000` at `agent/core/agent.py:612`.

[REFUTED] "the token thresholds live in `agent/core/token_counter.py`." That file is 161 lines of pure estimation and formatting — `IMAGE_TOKEN_ESTIMATE = 1024` at `:18`, a `TokenCounter` at `:82` delegating to tiktoken, and no limit, threshold or compaction constant anywhere in it. Any future text that says otherwise is reciting a file that does not do that.

[INFERRED] the ladder has no separate "summarise" trigger: the critical threshold *is* the trigger, and reaching it restricts the tool surface so the only available move is `SummarizeTool`.

### 3.4 Job / worker terminal states

[MEASURED] the constant is defined once, at `agent/config/defaults.py:117`: `TERMINAL_STATUSES = ("completed", "paused", "timeout", "error", "stopped", "interrupted")`. `tools/workspace/job_registry.py:38` imports it.

[MEASURED] there is **no single guard function**. The refuse-to-overwrite check is three identical inline blocks, in `register()`, `terminalize()` and `complete()` — `tools/workspace/job_registry.py:153-164`, `:265-267`, `:321-323`. If you need one symbol to test, there isn't one; a new writer must copy the check or factor it out first.

---

## 4. Permissions and the boundary

[MEASURED] the nine grains are the keys of `RESOURCE_CATALOG` in `security/resource_catalog.py:142-152`: `git`, `filesystem`, `container`, `network`, `mcp`, `host_bash`, `ci`, `credential`, `visual`. Levels per grain are the lists there (e.g. `git`: `banned`/`ask`/`read`/`write`/`write_on_feature_branch`; `container`: `True`/`False`). Ranks: `GRANT_LEVEL_RANKS` at `security/resource_catalog.py:173-177`. `agent/config/resource_catalog.py:99` is a loader alias of `WORKSPACE_CEILING_VOCAB` (`:241`), not a second source of truth.

[MEASURED] legacy grains `git_read`, `git_write`, `system`, `execution` were removed and are now **rejected by validation** — they are not silently aliased. `tty` and `jtag` exist in the catalogue as display-only array resources and are **not** permission grains.

[MEASURED] the host port has one binding site: `web_ui/backend/server.py:7372-7377` — `uvicorn.run(app, host=args.host, port=args.port, reload=args.reload)`. [UNVERIFIED] "single chokepoint" is only literally true of the port; the loopback / `--allow-remote-bind` refusal is an authorisation decision described in the module docstring (`web_ui/backend/server.py:25-40`), and calling it the same chokepoint conflates two mechanisms.

[MEASURED] MCP: `tools/mcp_client.py` is a raw transport client (stdio/HTTP/SSE) with **no** permission or path validation. The gate is `tools/mcp_server_connect.py:93-105`, which runs the server through `SandboxedExecution(...).run([command] + args, timeout=30, required_category="mcp:connect", ...)`; `security/sandboxed_execution.py:124-126` calls `self._check_permission(required_category)` (check at `:157-170`), raising `PermissionError: Permission denied: unknown or missing category ...` **before** the subprocess starts. [INFERRED] the no-bypass claim therefore rests on fail-closed `SandboxedExecution`, not on any allowlist inside the MCP layer — so a new MCP transport that forgets `required_category` re-opens the hole.

---

## 5. Signals

[REFUTED] "the signal hub is an inbox with a cursor." There is no inbox in shipped code. `docs/DESIGN_STATE_MACHINE.md:227` records that `mailbox|inbox|pending_report|unread_report|message_stack` have zero Python hits, and `docs/DESIGN_SYSTEM_PROMPT.md:76-77` states plainly that there is no inbox. Any design text that assumes one is describing a proposal.

[MEASURED] the real mechanism is `tools/workspace/notice_delivery.py`: a per-session queued-notice map `_pending`, and a monotonic **per-session** completion cursor `_completion_cursors` (`:582`, read at `:631-640`, advanced only on delivered/queued at `:719-724`). The session-scoped read fails closed: `pending_notices` returns `()` when the session id is unusable — `if not _real_str(session_id): return ()` (`:210-214`).

[MEASURED] contrast, and do not confuse the two: `tools/workspace/job_registry.py:356-364` scopes `job()` reads by session but is explicitly fail-**safe** — unattributed records stay readable. Two neighbouring reads, opposite failure directions, both deliberate.

---

## 6. Knowledge base

[MEASURED] `KnowledgeBaseTool` has exactly eleven modes, in this order: `list`, `read`, `append`, `update`, `status`, `search`, `create_domain`, `summary`, `archive`, `health`, `report_friction` (`tools/knowledge_base.py:380-382`).

[MEASURED] archive: destination is `_archive/{rel_path}` under the KB root (`tools/knowledge_base.py:1636-1637`), default age `_KB_ARCHIVE_DEFAULT_DAYS = 30` (`:71`), applied at `:1567`. The destination is a **top-level** `_archive/` prefix, which is why the size ratchet's `_is_archived` predicate (`tools/kb_size_ratchet.py:50-52` on dev tip) is a bare `startswith("_archive/")`: literal, case-sensitive, top level only. Archiving into a nested `project/archive/` does **not** exempt a file.

[MEASURED, re-measured on dev tip `c0ec9cda`] the size ratchet defines exactly one numeric ceiling: `KB_MAX_NEW_FILE_BYTES = 16384` (`tools/kb_size_ratchet.py:71`), and it applies to a `.md` with **no** baseline entry. Per-file limits are not constants — they are data recorded per path in the baseline JSON's `files` map, resolved at `:585` (in `evaluate`, `:560`) and again at `:811` (in `record`) as `limit = KB_MAX_NEW_FILE_BYTES if max_new is None else int(max_new)`. Other module constants are not ceilings: `BASELINE_VERSION = 1` (`:62`), `MARKDOWN_SUFFIX = ".md"` (`:63`).

[MEASURED] `scripts/kb_audit.py:552-565` accepts exactly these ratchet/baseline flags: `--baseline`, `--update-baseline`, `--ratchet-record`, `--ratchet-bless`, `--ratchet-force`, `--ratchet-down`; `--update-baseline` and `--ratchet-record` are two spellings of one `dest`, on the same `add_argument` call.

[MEASURED, from a diff of `dev..747fd992`, not from dev] the KB evidence gate exists on branch commit `747fd992` (`feat/kb-evidence-gate`) and **not** on dev tip `0210bb60`. It is `_require_evidence_class` in `tools/knowledge_base.py`, called from `create_domain`, `append` and `update` — deliberately **not** from `report_friction` or `archive`, because a friction line is not knowledge. The accepted classes are `[MEASURED] [INFERRED] [PLAN] [REFUTED] [UNVERIFIED]`; a class must **open a line**, followed by whitespace and the claim; a class inside a sentence or inside backticks classifies nothing; a bad entry leaves the file byte-identical. Escape hatch `TM_KB_EVIDENCE_OFF=1`/`true`, default ENFORCE, deliberately not a workspace-config key.

[MEASURED] therefore, until that branch is merged, appending an unclassified claim to the KB **succeeds**. Do not describe the gate as live before the merged commit is on dev.

[MEASURED] known defect, documented at the code site and not fixed: `scripts/kb_audit.py:1529-1536` (KNOWN DEFECT comment) sits immediately above the `_resolve_kb_root(...)` call at `:1538` in `main()`. `tools/kb_size_ratchet.py` never resolves a root — every entry point takes `root: Path`. Practical consequence: `--ratchet-record` and `--ratchet-bless` are unrunnable from a linked worktree, and per-checkout local-baseline semantics are unsatisfiable in this layout.

[MEASURED] the split: 160 tracked KB documents are baselined (measured on dev tip `c0ec9cda`); roughly 95 gitignored local-half documents sit beside them. `pytest -k kb` on this tree: 354 passed, 5 skipped. Never run the bare suite (10,371 tests).

[UNVERIFIED] roughly 100 of ~140 KB documents carry no `last_verified`, so staleness badges report `unknown` almost everywhere. Backfilling from git history is mechanical and honest; asserting each document is expensive and real. Not started.

---

## 7. `.gitignore` is the shredder

[MEASURED] `.gitignore` on dev tip ends with a `docs/*` catch-all followed by roughly 120 individual `!docs/...` negation lines, and a `.thoughtmachine/knowledge/project/**/*.md` catch-all followed by negations for each named onboarding file. Git cannot re-include a file beneath an excluded **directory**, so several entries need a directory negation plus a `**` re-include, and the ordering is load-bearing.

**This is the mechanism that deleted `KB_SCHEMA_V2.md`.** A document written into ignored space is never staged, is gone on the next clone, and leaves every pointer that names it dangling while the pointers themselves survive. It is not a backup failure; it is a silence.

**Operating rule, non-negotiable:** a new public document needs **its own negation line in `.gitignore`, in the same commit**, or it does not exist. For this file that line is:

```
!docs/ARCHITECTURE_SPINE.md
```

[MEASURED] `.thoughtmachine/handoffs/` is currently untracked **and** unignored, so it appears as untracked work in every shared checkout — a landmine for any `git add .`. Operator ruling: it is local scratch.

[MEASURED] `.worktrees/` is ignored; `wt/` is not yet, and the `/wt/` ignore lives on an unmerged branch. That is why `?? wt/` still shows in a fresh checkout.

---

## 8. Residuals — the known-unfixed list

1. Stop is not observed inside a blocking tool call (§3.2). Fix site: `agent/core/tool_executor.py:413-418` or an interruptible tool call. **Not** `worker_runtime.py`.
2. `scripts/kb_audit.py:1529-1538` — root resolution in `main()` makes ratchet record/bless unusable from a worktree (§6).
3. No `last_verified` on most KB documents, so staleness is unknown rather than reported (§6).
4. There is no single terminal-status guard symbol in `job_registry.py`; three inline copies must be kept in sync by hand (§3.4).
5. `tools/kb_size_ratchet.py` per-file limits are baseline data, so a ceiling change is a data change, not a code review (§6).

---

## 9. Maintenance contract for this file

- Every entry carries a class tag and, where applicable, a `file:line`.
- Re-verify a cite before relying on it; line numbers move between commits and between worktrees.
- Never restate a document you have not read in the same session — link it in §1 instead.
- When a belief here is measured false, move it to `[REFUTED]` with the cite that refutes it. Do not delete it: the refutation is the value.
- When this file and a design doc disagree, the code wins, then this file, then the design doc.
