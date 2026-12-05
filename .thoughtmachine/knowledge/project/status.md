---
tier: 0
title: ThoughtMachine status
owner: housekeeping
last_verified: 2026-12-05
verified_against: []
expires_when: never
---

# ThoughtMachine -- Status

Updated: Gen 61 close — Phase 9 CLOSED, W7/W8/W9 stabilization COMPLETE. See "Current state — Gen 61 close" below; this banner supersedes the Gen 60, Gen 54 and Gen 56 wording.

## Current state — Gen 61 close: The Control Plane

The event-driven state machine is live: the agent's run state (`ExecutionState.PAUSED` / `STOPPED`) is server-owned and reaches the UI as an event, so the operator's view is derived from the backend instead of being inferred by the frontend. The four Lego Pieces — Persistent State, Interrupt Signal, Tool Return Contract, Loop Gate — are implemented: state survives the turn, the interrupt reaches a blocked container wait within a poll slice, every tool call returns a paired result envelope, and the loop re-reads the flags at each checkpoint before dispatching work.

The UI is deduplicated: a tool call and its result render as one bubble because both rows carry a `tool_call_id` and the store folds on it, including when a prepend delivers the call after the result. Docker interrupts mid-flight: a paused or stopped worker's in-flight container command comes back as an `interrupted` payload instead of running to completion, though the process inside the container is not killed — only the wait is abandoned.

**Merge state:** C29 is in `dev`; C26, C27 and C28 are on `fix/gen61-control-plane-ui-cases` and await merge. **Next:** Phase 10 (EM-Solver / Resources).

---

**Gen 48 close-out snapshot (historical):** **dev HEAD:** `cf10c358` (merge of #189 — `fix/census-burn-down-no-tool-wrapping`:
  burn down census letters (b) and (c), add registry accessors, fix the guard's
  vacuous scan) *(superseded 2026-10-25 by §Current state below — kept as historical record; see also the 2026-10-22 reading at lines 27–29 for the same convention.)*
**Landed since the Gen-47 reading, in merge order:** `75f51e25` (#166) →
  `cb5d2279` (#168) → `75d992cb` (#169) → `f24648e6` (#170) → `2fde54f8` (#171) →
  `6b392f44` (#172) → `4d6c608d` (#173) → `12fe3bbc` (#174) → `892d2780` (#176) →
  `a5dadaaa` (#175) → `b6382aeb` (#177) → `bc8c7700` (#178) → `5abd2e47` (#179) →
  `e7ff09b8` (#180) → `f08ae63a` (#181) → `9ef9cfd0` (#182) → `5ad00aec` (#183) →
  `09a06495` (#184) → `c0749fc7` (#185) → `3379d68c` (#187) → `531da1e2` (#188) →
  `b519532d` (#186) → `cf10c358` (#189).
  Two things about that chain are recorded rather than smoothed: **no commit on
  `dev` carries #167** (Gen 47 recorded the same shape for #160), and **merge order
  is not PR order** — #176 landed before #175, and #186 landed after #188.
**In flight:** none on `dev`. Three branches sit on top of it, all unpushed, all
  awaiting the operator's host terminal: `docs/gen48-onboarding-contract-tracked`
  @ `65aac9e2`; `docs/gen48-container-base-ticket` @ `11782051` (created on top of
  the first, so it stacks); `docs/gen48-status-and-handoffs` (this commit).
**Verified how:** `git rev-parse dev` = `cf10c35892c0145f2b00fb52c2296b668952b116`.
  Every SHA above was read from the local object DB of the `dev` first-parent
  chain, in the order the merges appear on that chain. No `fetch` was run from this
  seat — remote-tracking refs are last-fetch state, not a live probe of `origin`.

*(2026-10-22 reading, kept because it was true when written: updated 2026-10-22,
bookkeeping seat (chunk B) — "The isolation wave is merged; the long tail is still
indexed"; **dev HEAD** `75f51e25` (#166, gen-47 KB write); **in flight** none.)*


**Gen 49 W4-minimal — ruled, not yet shipped (2026-10-24).** Push
verb will ship on `SandboxedExecution`; `credential_inject=True` is NOT used
and git does NOT route through `host_run`. Decision 1 L33 amended:
"The plumbing is built; the population of `git_environment` is a separate
wave (`feat/credential-resolution`), which is the next thing dispatched
after W4 merges." Status line for this wave, verbatim: "Credential
injection plumbed for `host_run` callers; git path on `SandboxedExecution`;
port migration filed as `design/host-port-git-authorization`."
**Gen 49 housekeeping snapshot (2026-10-25) — read from git, not taken from the brief.** dev HEAD `e0670545` = #199 `feat/credential-w3-w4` (merge of W3b `54a302e2`, W3c `8fc3fbd8`, F-A `aacbbca0`). **PRs #190–#199 merged:** `d1fc8b82`, `b2a3cdf3`, `be0a5f87`, `476fc35f`, `7160f58b`, `10e4daf9`, `abcb80ee`, `e92f479f`, `7b4c2e96`, `e0670545`. **W4 code-complete; being committed in this PR:** 11 modified, 7 untracked (`git status`, 2026-10-25). The wave status line above — the block ending "port migration filed as `design/host-port-git-authorization`" — is re-affirmed verbatim and is **not** superseded by this note. Open state: "11 findings still awaiting a keep-or-delete ruling" (client claim); no-tool-wrapping census stands at 13 sites at park, 8 burned down in `cf10c358`, residual letter (a) recounted by nothing in CI.

## Current state — Gen 61 close: Phase 9 CLOSED — W7/W8/W9 stabilization COMPLETE

**Machine state: STABLE. The stabilization sprint is CLOSED — W7, W8 and W9 are all complete as of this block. No new feature work, no further audits, and no new code is starting from this close.** This section supersedes the Gen 60 close block immediately below; that block and every older `## Current state` block are kept as history, not as current truth.

**Where this close sits in history:** this block was written when `dev` HEAD was `d28d8faa` and the Phase 9 fix was still in flight on `fix/phase9-registry-recovery`. Both facts have since been overtaken. **`dev` is now at `e88e067b`** (merge of PR #310). Phase 9 landed as PR #309 → merge commit `13fdba8c`, which contains the stack `527ae5a7` → `980af2df` → `fbc563d5`. The documentation close-out landed as PR #310 from `docs/gen60-final-close`, which was merged and its branch deleted. Both are checked by ancestry, not by report: `git merge-base --is-ancestor fbc563d5 dev` exits 0.

### Phase 9 — the last open defect: "0 sessions" on a healthy registry

**Symptom reported:** the UI showed "0 sessions", "idle", and "No active sessions." for workspaces that existed and worked. The standing hypothesis was that the session registry had been destroyed and needed a recovery pass.

**Root cause — measured, not inferred.** `SessionRegistry.rebuild_from_disk()` (`session/session_registry.py`) hardcodes `is_open: False` on every entry produced by its disk scan, and on `dev` it ran **unconditionally at every startup**. Every restart therefore flattened the registry to all-closed; only sessions opened afterwards were re-marked open. The live registry at the time: **17,300 bytes, 50 entries, all 50 with a valid `workspace_id`, and only 4 with `is_open: true`** — 46 sessions silently closed by a restart.

**Nothing was lost.** No session data was missing, corrupt, or unreachable. No recovery code exists in this repository and none should be written; the 15 empty workspace directories observed during the investigation are simply unused workspaces, not damage. The registry was lying about one boolean — and every UI surface labelled "sessions" (`active_sessions_count` in `global_routes._build_summary`, the `WorkspaceSelector` card, the `WorkspaceDetailPage` stats) was in fact counting **open** sessions only. The renderer was honest; the state layer was not.

**The fix — `fbc563d5`, 12 files, +237/−21:**

1. `rebuild_from_disk()` takes **one** `_load()` snapshot and reuses it both for the empty-scan guard and to carry `is_open` (plus a `workspace_id` the scan could not derive) over from the registry being replaced. A session the scan has never seen still defaults to closed. Both existing guards keep their exact prior behaviour: `_quarantine` on unparseable session files, and `RuntimeError` when a scan returns zero entries over a registry that still holds some — both still inside `_file_lock`.
2. `total_sessions_count` added beside the open-only `active_sessions_count` in `_build_summary()` and in `GET /api/workspace/{id}/summary`. The UI now says "open sessions" explicitly and shows the total next to it, so an open-only number can never again be read as a workspace's session count.
3. `tryGetResult()` → `sessionsError` in the frontend store: a **failed** session fetch is no longer collapsed to `[]` by `tryGet`'s `null` contract. The panel renders "Sessions could not be loaded" rather than "No sessions yet." when the backend is unreachable. A stale list that fails to refresh stays on screen instead of being replaced by a false empty state.

**Verified, not taken on trust:** a worker's report was treated as a claim, checked against `git status` / `git diff` and re-run from a clean tree before the commit was signed. Summary lines verbatim: `17 passed` (registry + both summary suites), `300 passed, 5 xfailed` (backend), `Test Files 60 passed (60) / Tests 751 passed (751)` (frontend). `git diff --stat` at stage time: 12 files, +237/−21.

### W7 / W8 / W9 — declared complete

- **W7** — isolation wave: design and implementation landed (see the 2026-11-02 block below and the Gen 60 close above).
- **W8** — the residual backlog filed at Gen 56b is closed; no W8 item is carried forward by this close.
- **W9** — this phase. The session-registry truth fix plus the UI honesty pass above.

These closures are declared by the infra engineer at Gen 61; the W9 specifics are the ones documented here and are the only part this seat verified end to end.

### The pattern worth remembering (three instances in one session)

Every "the machine is broken" report adjacent to Phase 9 had the same shape: **the state was fine and something in the middle was lying.** (a) A stale restart badge kept claiming a restart was pending after the restarts had happened. (b) "The guards were never committed" — the working tree was checked out on `dev`, so `git show` rendered pre-fix code and an agent confidently reported that hardening that existed was absent. (c) This one: a healthy 17,300-byte registry reporting 46 of its 50 sessions closed.

The transferable rule: before believing any report about state, establish **which tree, which layer, and which boolean** the renderer is actually reading. `git read` the exact file on the exact branch first — cheapest check available, and it would have saved all three detours.

### Handoff — where Gen 61 leaves the machine

**The engine is safe, the state layer is honest, but the process seams need structural verification (see `vision_ledger.md` V1 and V2).**

- `dev` @ `e88e067b` = PR #310, this documentation close-out. Phase 9 merged as PR #309 → `13fdba8c`, which contains `fbc563d5`. Verified by ancestry, not by report: `git merge-base --is-ancestor fbc563d5 dev` exits 0.
- **Closed:** W7, W8 and W9. The session-registry truth fix (`fbc563d5`) and the state-honesty pass are in `dev`; `total_sessions_count` and `sessionsError` are the two surfaces that stop an open-only number from being read as a workspace's total.
- **Open, and structural rather than cosmetic:** worker dispatch is not trustworthy in either direction (V1 — `context["meta"]` is dropped, long inline queries are truncated, and `status` / `telemetry` can contradict the content they arrive with). Every seam that crosses a process boundary needs an artifact check rather than a testimony check (V2 — worker git access is not uniform, worker `host_bash` fails closed, the vault is unreachable from workers).
- **Standing mitigations that must not be quietly dropped:** park long worker payloads in a `WorkingDocument` and name the `doc_id` in the query; re-verify every claim with the orchestrator's own git tools before anything is committed; add the `.gitignore` negation in the same commit as any new KB file and confirm it with `git ls-tree`.
- **Standing gap, deliberately not closed here:** `project/core.md` — the single home for pending core work, 39.6 kB, pointed at by `KB_MAP.md` and `INFRA_ONBOARDING.md` — is **untracked and gitignored**, so it does not survive a clone. Committing it is a tier ruling, not a housekeeping change, so this commit leaves it untouched and the Vision Ledger lives in its own tracked file with a non-colliding V namespace.
- **Next seat's first three reads:** `vision_ledger.md` (V1–V5), then `MAIN_ONBOARDING.md` tier 1, then the newest block in this file. New documents since this close: `vision_ledger.md` (the Vision Ledger), `MAIN_ONBOARDING.md` (the entry point), `lessons_learned.md` ("Gen 60 — The Heat of the Moment").
- **Do not re-litigate:** the registry was never wiped and no recovery code exists or should exist (Guards 1–3 all still hold); `vault_repair` does not delete directories; there is no `.githooks/pre-commit`; `core.md`'s C1–C9 are backlog items and are unrelated to the Vision Ledger's V1–V5.

## Current state — Gen 60 close: stabilization sprint COMPLETE

**Sprint status: CLOSED.** No new feature work is starting. For any question about current state, this section supersedes the Gen 56 close and every older `## Current state` block below; those are kept as history, not as current truth.

`dev` HEAD at close: `27d19459` (merge of PR #304). If any number in this document disagrees with `git log dev`, believe `git log dev`.

### The four stabilization defects — all fixed and merged

| # | Defect | Fix | Landed as |
|---|---|---|---|
| 1 | Slow boot — the Vite build ran when it was not needed | build skipped when not required | fast-boot change |
| 2 | Dirty worker spawns — a stale instance could survive and be reused | stale instance force-cleared before spawn | force-clear change |
| 3 | Wrong workspace binding — the category gate resolved the enforced workspace from a deprecated config snapshot | precedence inverted (see below) | PR #304 / `9a4a606f` |
| 4 | Slow session loading — session load fetched twice | duplicate fetch removed | PR #303 / `2e3e8d04` |

### The "Gentle Wolf" root cause — the one that mattered

The original report was: *a reused executor leaks a previous session's `workspace_path`, so the worker gets the wrong path and fails closed.*

**That premise is false and was refuted by audit.** There is no executor reuse anywhere: one `ToolExecutor` per `Agent` (`agent/core/agent.py:497`), one `Agent` per bridge (`web_ui/backend/bridge.py:1708`), a fresh `WebAgentBridge` per session load (`web_ui/backend/server.py:1442/1744/2597/3309/3555`), and one executor per worker spawn (`tools/workspace/worker_thread.py:3704`). A test asserting cross-session leakage would have passed vacuously while the real defect survived.

**The real defect was a precedence inversion** in the workspace gate inside `ToolExecutor._execute_single_tool`. The gate derived the workspace id it enforces from `self.config.workspace_path` *first*, and only fell back to the explicitly passed `workspace_id` or the persisted session record when no path was configured. But `AgentConfig.workspace_path` (`agent/config/models.py:179`) is deprecated, restart-required, construction-time only, defaults to `None`, and is omitted entirely by `agent/presenter/state_bridge.py:245`, `web_ui/backend/config_manager.py:508` and `agent/config/audit.py:176`. Worse, `Agent._hot_swap()` (`agent/core/agent.py:791-797`) replaces `self.config` wholesale — with a config carrying no `workspace_path` — without rebuilding the executor, so a live executor can end up with `workspace_path = None`.

Consequence: the fail-closed branch denied **every** category-gated tool while a perfectly correct workspace id was already in hand. Not a leak — an ordering bug in which a deprecated snapshot outranked live state.

New precedence, documented in the gate block because it decides *who* may run gated tools:

1. the explicit `workspace_id` argument — the live session id, `agent/core/agent.py:1952`;
2. the persisted session record — the `store.load_session_workspace_id` probe, then the legacy payload probe;
3. `resolve_workspace_id(config.workspace_path)` — legacy fallback only.

The fail-closed refusal is preserved, and its message now names all three sources so an "unresolvable workspace" denial stays distinguishable from a category denial. Separately, `_get_session_store()` caches one lazily-created session store on the executor, shared by the gate probe and `_resolve_workspace_id_from_session`, where previously each allocated a throwaway store per gated call.

Test evidence: `TestWorkspaceIdResolutionPrecedence` covers session-record resolution with a pathless config, an explicit id beating a competing config path, the session record beating a competing config path, nothing-resolvable staying denied with the gate never consulted, and a hot-swap onto a `workspace_path`-less config. Assertions land on the id the gate actually receives, not on log text. Pre-fix RED was 5 failures; post-fix, 101 passed (`tests/test_tool_executor.py` plus `tests/test_worker_permission_hardening.py`), 556 passed and 28 skipped (`tests/security`), and 96 passed across six related permission and workspace suites. Those counts were reproduced by an independent clean-context verifier, not taken from the implementing worker's report.

### Open follow-up tickets — audited, deliberately not fixed

1. `tools/workspace/worker_thread.py:5255-5266` — the comment says "injected path wins", the code is `registry_ws or parent_ws` (registry-first). Comment and behaviour disagree.
2. The injected `agent_config` dict omits `workspace_path` even though `tools/base.py:62-65` documents that it carries it.
3. The worker spawn chain re-derives workspace identity four times. It needs one source of truth.
4. `ToolExecutor._resolve_workspace_id_from_session` still full-parses the session payload on a cache miss and caches forever; it should delegate entirely to `load_session_workspace_id`.
5. `AgentConfig.workspace_path` deprecation is unenforced. PR #304 removed its last security-relevant reader; nothing stops the next one. Remove the field or make reads loud.
6. `Agent._hot_swap()` mutates `config` without re-deriving dependent state.

### Known tooling gaps — agent-side, reported, not yet fixed

- No fetch verb in either git tool: `git_read` has none, and `git_write` offers commit/init/clone/push/branch_create/checkout/stage/unstage/worktree/stash. Remote history the agent did not create is invisible to it.
- `git_write push` is advertised but blocked by session policy (`network:banned`: "Tool requires network:outbound"). Publishing is the operator's job; an agent must never report a push it did not verify.
- `git` is not installed in the `DockerCodeRunner` image (exit 127), so workers cannot produce diffs; they report line numbers and the agent must reconstruct from `git_read diff`.
- `Worker spawn` and `Worker query` require an explicit `worker_name` despite the documented default.
- `WorkingDocument create` ignores a supplied `doc_id`; later appends must reuse the returned id or they write to a new document.
- `DockerCodeRunner` containers are fresh per invocation, so `/tmp` does not survive between tool calls.
- `FileSearchTool` under-reported headings in this very file (one match for thirteen headings) — do not use it to outline documents.

### Rule extracted for future generations

Verify object lifecycle — *is the object actually reused?* — before hypothesising state leakage. And when a gate takes its authority from a config snapshot, audit that snapshot's provenance: deprecated plus construction-time plus hot-swappable is a three-way guarantee that it will eventually be stale.

## Current state — 2026-10-28, Gen 54 mid-session
**Gen 56 close — 2026-11-02.** (Section content replaced in place; the heading above still carries the Gen 54 date.)
**dev HEAD:** `f419c721` — `feat(w7): interruptible control plane & system notices (#278)`. *(The W6-closing reading below recorded `6c2061f7` = `feat(w6): Stop=Detach & FIFO Queue (#277)`, squash-merged after docs revision `#276`; #278 has landed on top of it since. Read from `git log` on `dev`, 2026-11-03.)*
**W7 first increment merged:** `#278` — the interruptible control plane and system notices.

**W6: CLOSED.** The blocking-thread era is over. What shipped:
- **Stop = Detach + FIFO queue.** A kill and a detach are both observed while a worker is parked; the park loop consumes cross-process commands instead of going deaf; the detached worker is registered *before* it is published, so it can always be killed.
- **`visual` permission grain** (`banned | ask | view`) across backend catalog, security gate, worker preset maps and the UI ceiling table.
- **VisualTool** — a render tool that is fail-closed until `VISUAL_RENDER_IMAGE` is set *and* the repo name is in `ADMISSION_IMAGE_ALLOWLIST`. Ephemeral container, `heal_missing=False`, removed in `finally`, read-only workspace mount, PNG-magic-checked artifacts with an 8 MiB cap and a host-chosen filename.

**Gate:** whole tree proven green — 5950 passed / 69 skipped / 5 xfailed / **0 failed**, every directory in `testpaths`. This figure comes from **8 foreground chunks, not one process**: a single `pytest tests/ web_ui/backend/tests/` cannot finish behind the ~180 s dispatch wall, and backgrounded runs die. JS tests remain unrun (no `node_modules`).

**Rulings carried forward (do not re-litigate):**
- **R1** — `view` ranks 2.5, *above* the `ask` tier. Consequence accepted: an `ask` workspace ceiling now **caps a `view` grant down to `ask`** (prompt/deny). This is the only non-fail-open option.
- No PID limit exists anywhere in the codebase. Operator agreed it is a **W7 prerequisite**, deliberately not patched into W6.

**W7: IN PROGRESS — Process Isolation & Security Hardening.** Control plane merged (`#278`). Three scope items: (A) move workers out of the API server's threads so the cancellation token crosses a real process boundary; (B) `pids_limit` on container config so a fork bomb dies in the container instead of taking the host; (C) route the Visual tool's `artifacts/visual/*.png` host write through the existing host-write permission gate — reuse, do not invent.

**P3 (socket extraction) — being implemented, stage S0.** Worktree `.worktrees/w8-p3s0` carries `tools/workspace/worker_runtime.py` (180 lines), `tools/workspace/worker_runtime_protocol.py` (1009 lines) and `tests/test_worker_runtime_protocol.py` (987 lines). S0 is the **spawn-time seam**, not the transport: the activation flag is read at spawn (`worker_runtime.py:125-131`) and never memoised, and the module states in terms that `spawn + AF_UNIX socketpair + framed dispatch` lands in **stage S2** (`worker_runtime.py:72`). Nothing in `.worktrees/w7-isolation` contains a `socketpair` or `get_context` call — the design lives there, the code does not. Per `docs/design-process-isolation.md:693-699`, **P2 (`command.json` fence) is a hard gate for P3**: a second reader is only safe after the fence exists.

**Open residuals carried into W7:** the ungated visual artifact write (C above); container leak window if `start()` raises after creation; `_render_argv` contract unverified; `ci` missing from `_WORKSPACE_RESOURCE_MAP` (same fail-open class as the fixed `visual` gap); `_worker_registry` survives a poll-kill; `tool_presets` 4-of-36 unresolvable; `infra/container_manager.py:814` hardcodes `cpu_quota=100000` instead of `DEFAULT_CPU_QUOTA`.

## W8 backlog — filed 2026-11-03 (Gen 56b)

Four items were handed down to be filed. Only one survived verification against `dev` `f419c721`. The other three are recorded here **with their evidence** so the next seat does not re-file them as phantom tickets — the failure mode the W2 wave already paid for once.

1. **Core Stats UI badge — STILL OPEN.** Not investigated this pass; no cite came with the brief. Carried forward unchanged.
2. **`"paused": "PAUSED"` (`web_ui/backend/bridge.py:3163`) — WITHDRAWN, not a defect.** The *cite* is correct (line 3163 is exactly `"paused": "PAUSED"`; note the file is `web_ui/backend/bridge.py`, not `agent/presenter/`). But the entry is live: `:3158` receives `execution_state_change`, builds `frontend_state`, and `:3171` broadcasts `state_changed` — precisely what the frontend consumes at `web_ui/frontend/src/components/TabBar.jsx:23` (`case 'PAUSED'`), covered by `web_ui/frontend/src/components/__tests__/SessionTabHubStatus.test.jsx`. The paired half of this ticket — a "dead `'paused'` handler in `agent/presenter/event_processor.py:78`" — **does not exist**: that file contains no `paused` match at all, and line 78 is `elif event_type == 'stop_reason':`. Removing either would have been a change with no defect behind it.
   - *Real residue, if anyone wants it:* the fallback at `:3170` (`.get(new_state.lower(), new_state.upper())`) **manufactures** a state token for any unmapped key, and `TabBar._tabStatusClass` (`:19-31`) paints unknown tokens `idle`. That is an instance of the **Inert Default Trap** (see `working_agreements.md`), not dead code. Deferred as cosmetic — the fallback is also the only reason `stopping` renders at all.
3. **Line-number drift in `docs/design-worker-lifecycle.md` — CONFIRMED, both bounds measured.** Against `dev` `f419c721`, `tools/workspace/worker_thread.py` (6097 lines):
   - `_park_event` / `_resume_event`: doc cites `:1123-1124` → actual `:1141` / `:1142` = **+18**.
   - park loop `while self._park_event.is_set() and not self._stop_event.is_set()`: doc cites `:2436` / `:2685` → actual `:2889` / `:3167` = **+453** / **+482**.
   So `+18..+482` was right, and the cite `:2436` now lands on `if _partial_content:`. The doc carries **99** `worker_thread.py:` cites, so this is a bounded mechanical re-pin — do it with a verification script that fails on mismatch, never by hand.
4. **`tools/visual_tool.py:442` (exception outside `try`) — WITHDRAWN, already fixed.** Line 442 is a comment. The `ContainerManager(...)` construction is inside a `try` whose `except Exception` returns the existing `_fail` envelope, and `manager.start()` carries its own `try`/`except` → `_fail`. The fail-closed property holds; filing this would have been a phantom ticket.



## The generation in one line

Six waves landed; the last one — tool refusals reported to the UI as success — is built, gated and pushed but NOT yet merged, and a spec-level lie was found underneath it.

## Waves merged this generation (#233 → #236)

- #233 `ca413e7f` — `fix/resource-leaks`.
- #234 `2ac3148c` — `test/core-concurrency-wall`: pins per-thread loop isolation, thread-death cleanup and event-bus concurrency; its controller case is mutation-verified (it goes red if the teardown call is deleted).
- #235 `d8fda869` — `docs/kb-catchup`.
- #236 `12bd6408` — `fix/integration-bugs` (`56479062`): Stop now cascades to the session's worker sub-agents. The turn-scoped path (`server.py:1507` → `bridge.request_stop()` → `controller.request_halt()`) was the only Stop path that did not reach workers.

## In flight: `fix/tool-refusal-structure` @ `c37943a1`

- A denied tool call was reported to the UI as `success: True`. The cause is structural, not cosmetic. (1) No producer in the tree emits the `TOOL CALL REJECTED` literal the classifier greps for — only `agent/core/agent.py:1653` reads it, while gate denials say `Permission denied: …` and `_create_tool_rejection_message` says `Tool not allowed. …` — so the sniffer could not fire for a real refusal. (2) The per-call verdict was dropped at the `execute_tool_calls` boundary, which built `executed_tools` entries as `{name, arguments, result}` only.
- Fix: the nine `_execute_single_tool` refusal/failure returns gain `'success': False` with byte-identical prose; the three non-execution appends in `execute_tool_calls` (state rejection, invalid JSON, unknown tool) gain it too; the verdict is forwarded into `executed_tools`; and `agent.py` reads `tool_info.get('success')` first, keeping the prose sniff only as a fallback for producers outside the executor path.
- Success paths stay key-less on purpose: `agent/presenter/event_processor.py:300-306` does `event.get('success', True)`, so flipping that default would turn every legacy producer into a failure. An absent key keeps meaning "no verdict".
- Tests: `TestToolFailureSuccessFlag` (6) in `tests/test_tool_executor.py`; `tests/test_provider_token_truth_midturn.py` flips its documented KNOWN-BUG pin `success is True` → `is False`, which that test's own comment required once the bug was fixed.
- Gate: `python -m pytest -q` → 5592 passed, 66 skipped, 5 xfailed, 12 subtests passed, exit 0.
- Not on dev: `grep -c "'success': False" agent/core/tool_executor.py` is 0 at `12bd6408`. Any earlier statement that this had already landed on dev is wrong.
- `docs/agent-core-spec.md` still documents the pre-fix behaviour — §8.6 at `:619-625` ("a refused call is emitted with `success: true`"), plus `:420`, `:477`, `:1106` — and its line citations have drifted (`:496` cites `agent/core/agent.py:1324-1333`; the classifier is at `:1650-1666`). Correction owed with the merge; not done in this wave.

## Seam B — verdict

- Seam B in `docs/design-concurrency-and-affinity.md` §3.B ("The Worker-Spawn Path") is CLOSED as an ownership seam. A worker is an in-process daemon thread (`tools/workspace/worker_thread.py:901`, `:939`) that lazily builds its own `Agent` on its first query (`:2522`, `:2534-2538`); `grep -c asyncio tools/workspace/worker_thread.py` is 0; its loop comes from the thread-local at `agent/core/agent.py:151` (defined `:106`). It never touches the controller's loop or its bound httpx pool.
- It is OPEN as a teardown leak. `_close_stream_resources` is called only from `agent/controller/__init__.py:784-786`; `WorkerThread.run()`'s `finally` (`worker_thread.py:2925-2965`) closes no loop, provider or client, and `reset()` (`:1584`) drops `self._agent` without `LLMClient.close()` (`agent/core/llm_client.py:344`). Hygiene on thread death, not cross-thread corruption. Filed as `ticket-hygiene-worker-stream-loop-teardown-leak.md`.

## Next

- Merge `fix/tool-refusal-structure` (PR pending; `12bd6408` is its base, so it merges without a rebase).
- Correct `docs/agent-core-spec.md` §8.6 in that PR or immediately after it.
- `fix/vault-schema-root-and-git-identity` in flight on a disjoint front: declare `root` and `git_identity` in `agent/config/schema_manifest.json` under `workspaces/*/config.json`, and route the engine-read keys through one `_ENGINE_READ_KEYS` frozenset in `thoughtmachine/vault_repair.py` so `--apply` can never quarantine them.
- Open operator rulings: idle-stop ack honesty (pinned by `tests/integration/test_state_transitions.py::test_ws_stop_session_status_only`), the CI advisory-vs-blocking flip, and keep-or-revert plain-text-while-streaming in `MessageBubble.jsx`.
- macOS path-normalisation test failures are tracked separately and are not to be fixed.
- Publication-tier contradiction, unresolved: `working_agreements.md:60` ("Never staged, never committed: everything under `.thoughtmachine/knowledge/`") contradicts `.gitignore:228-247`, which deliberately re-includes the seven-file onboarding contract set (this file among them) and `docs/KB_POLICY.md:127`. This commit follows the `.gitignore` intent; the agreement text needs an operator ruling.

## Ruled this generation (do not re-litigate)

- Failure is carried as data, not prose. Do not re-robustify the string sniffer and do not delete the marker fallback.
- Do not flip `event_processor.py`'s `event.get('success', True)` default. An absent key means "no verdict".
- Success paths stay key-less. Blanket `success: True` on every return is not wanted.
- Workers own their loops. The remaining Seam B work is teardown only, not re-architecture.

## Current state — 2026-10-27, Gen 52 close

**Supersedes the 2026-10-26 Gen 51 close (kept below as historical record).**

**dev HEAD:** `45b0ca68`

**The core is streaming-only.** The synchronous turn loop has been deleted.
- **Wave 0:** API-key redaction (`Secret[str]`), Anthropic `tool_result` blocks, ConfigService delegation.
- **Wave 2:** Canonical IR types (`agent/core/ir.py`), OpenAI streaming adapter (`stream_completion`).
- **Wave 3:** The streaming turn loop rewrite (`process_query`). D1 (Respond+Summary) dissolved via `final_pending`. D2 (first tool call) fixed via `UsageUpdate`. E2E stub updated to SSE.

**What was deliberately dropped:**
- **Mid-stream cancellation:** `should_stop()` returns `'PAUSED'`. Checkpoint [1] cancellation remains. A `should_halt()` boolean is a future ticket.
- **The `streaming` flag:** Deleted. Zero production call sites.

**What is next:**
- `fix/tool-refusal-structure` (Fix the classifier to use structured fields, not string matching).
- Wave 4 (Responses API adapter for GPT-6).
- Wave 5 (Sysprompt addendum, multimodal).

## Current state — 2026-10-26, Gen 51 close

**Supersedes the 2026-10-26 Gen 51 mid-session block and the 2026-10-25 Gen 50 close (both kept below as historical record).**

**dev HEAD:** `392e6b7a` — merge of PR 211 (`docs/d4-caller-identity`); tree clean, nothing in flight.

**Auth Arc complete (D1–D4).**
- **D3 (PR 207):** `_ownership_refusal_ids` primitive + adapters.
- **D2 (PR 209):** `_bind_workspace` authority + WS handshake binding + 2 unaudited site closes.
- **D1 (PR 210):** `_origin_check_request` on all 37 non-GET routes + enumeration test + `/api/browse` guard.
- **D4 (PR 211):** Design note — caller identity as predicate's first operand.

**Delivery Wave queued.** The friend incident proved Layer 5 (fresh install) is the sharpest gap. Ruled: `feat/fresh-install-diagnostic` (startup banner + doctor) queues behind auth arc. `host_bash` default-off must surface at install time. Provider URL validation is partial.

**Tickets filed (PR 208):** SSRF (CRITICAL), logging-config (HIGH), macOS advisory (LOW).
**Hygiene filed:** `route-workspace-mutations-through-bind-authority`, `site-2543-bootstrap-bypass`.

## Current state — 2026-10-26, Gen 51 mid-session

**Supersedes the 2026-10-25 Gen 50 close (kept below as historical record).**

**dev HEAD:** `23a57a61` (merge of PR 209, D2 bind-authority).

**Merged since Gen 50 close:** #206 (KB close), #207 (D3), #208 (three tickets), #209 (D2).

**D3 (PR 207):** id-form primitive `_ownership_refusal_ids` at `bridge.py:308` — identity comparison, no registry lookup, None fails closed both sides. Path adapter `_ownership_refusal` at `:372`; session adapter `_ownership_refusal_by_id` at `:349` (D2's hook, zero call sites). Three collapses: `bridge.py:2327/:2346`, `server.py:2388`, `server.py:3096`. Two commits: `16e79d68` (code) + `fd9050f1` (ripple, 4 test files, +10/−0).

**D2 (PR 209):** `_bind_workspace(workspace_id, mode)` at `bridge.py:575` — central binding authority (None refused, unknown mode refused, both modes bootstrap unbound, equal no-op, bootstrap refuses rebind, switch delegates to `_ownership_refusal_ids`, never resets). WS handshake binding; three `register_by_root` bootstraps routed; site 1 (`server.py:2627`, inverted-guard) closed with reordered path-update; site 2 (`bridge.py:2506`, bootstrap-bypass) routed; seven tests (`86 passed` on fresh-worker re-run). Two commits: `52fbcb0d` (code) + `82200114` (four comments naming the unreachable-refusal assumption).

**Tickets filed (PR 208):** `bug/onboarding-ssrf-ambient-credentials` (CRITICAL), `bug/logging-config-unauthenticated-write` (HIGH), `hygiene/macos-advisory-check-triage` (LOW, triage in delivery wave).

**Hygiene tickets filed at this KB close, not dispatched:** `hygiene/route-workspace-mutations-through-bind-authority`, `hygiene/site-2543-bootstrap-bypass`. Both read D2's §Corrections classification as input.

**Classes and patterns earned (this PR, `working_agreements.md`):** `contract-change-fixture-ripple`, `audit-names-guards-flow-has-more-assignments`, `verification-accepted-without-reading`, `sha-pinned-blocks-go-stale-on-correction` — all Gen 51.

**Next: D1** — request-time form of the `--allow-remote-bind` boot-time declaration, with `origin_policy._origin_allowed` as default for state-changing routes. Then D4-note. Then credential-delivery.

**On disk only (gitignored):** `redteam-surface-complete.md`, `vault-ownership-sites.md`, `brief-d3-ownership-refusal.md` (§Corrections 13 items), `brief-d2-binding-authority.md`, `pr-body-d2.md`, `pr-body-three-tickets.md`, `pr-body-kb-close.md`.

## 2026-11-02 — W7 design pass COMPLETE — commit 00a1f091 on branch w7/isola...

W7 design pass COMPLETE — commit 00a1f091 on branch w7/isolation (worktree .worktrees/w7-isolation, based on 6c2061f7). NOT PUSHED (network banned); operator must push.

`docs/design-process-isolation.md` (744 lines) + `.gitignore` negation line (public-doc tier rule: `docs/*` is a catch-all, every public doc needs its own `!docs/...` line or it never gets versioned — this is why the first `git add` was refused).

DESIGN DECISION (one choice, defended, alternatives rejected in §4.3):
- One worker-runtime **process per session**, `multiprocessing.get_context("spawn")`, supervised by the API process over a single duplex AF_UNIX socketpair with length-prefixed JSON frames. `fork` disqualified by live lock+socket inheritance in a threaded parent (Docker client socket at infra/container_manager.py:853).
- `WorkerThread` objects survive unchanged — threads change *which process* owns them. FIFO `_queued_job_ids` (worker_thread.py:1140) stays single-writer inside the child. Containers are label-addressable (worker_container.py:30-36) so a replacement runtime reattaches rather than recreates.
- Phase order P0 itemC → P1 pids_limit → **P2 command.json fence (HARD GATE)** → P3 socket extraction → P4 event pump → P5 death detection → P6 retire fast-paths.

THREE PREMISE CORRECTIONS now on the record:
1. No `CancellationToken` class exists in this repo. Cancellation = per-worker `threading.Event` triple (worker_thread.py:1131/:1132/:1133) + module-global `_prompt_cancelled` (thoughtmachine/security.py:50). Intent crosses the boundary; the flags do not.
2. `thoughtmachine/host_port.py` is the host **command launcher** (`host_run`, only module allowed to import subprocess), NOT a write gate. Item C routes through the security gate.
3. The command channel is ALREADY filesystem-mediated (routes write command.json, worker polls it; the direct method call is a documented best-effort fast-path). So W7-A is not "invent IPC" — it is "retire in-process fast-path assumptions + serialise the event bus". Smaller wave than the brief implied.

RECON CORRECTION (my own error, corrected by the writer): the per-operation gate is `security/security_gate.py:1386 check_atomic_operation(operation_required, effective_permissions, tool_name, description="") -> bool`, NOT `thoughtmachine/security.py:1066 is_allowed` (which is the config-level tool allowance check). `ask` is treated as DENIED there.

FINDING that re-scopes item C: `tools/visual_tool.py:295` DOES declare `required_categories` — but as `["visual:view", "container:true"]`, i.e. gated on the wrong axes. Fix is declarative (add `filesystem:write`) + one atomic re-check before the write at :501, refusal via the existing `_fail` envelope (:351), not an exception.

OPEN: `pids_limit` needs the seam at container_create.py:439-441 plus 5 hand-set create sites (drift surface) + a structural parity test; `infra/container_manager.py:814 cpu_quota=100000` is a hardcoded literal where DEFAULT_CPU_QUOTA belongs (latent defect).

## 2026-12-03 — **Housekeeping 037 — four-tier KB paradigm landed, but only ...

**Housekeeping 037 — four-tier KB paradigm landed, but only on a branch.**
Commit **b7dbbd49** on `kb/paradigm-tiers` (11 files, +1151). NOT pushed: `network:banned` (tool says "requires network:outbound, but the effective grant is network:banned") — a human must push from the host and merge. Until that happens nothing below is in the live KB, deliberately: the five canonical files are committed at `.thoughtmachine/knowledge/project/{ORIENTATION,RULES,LORE,LOG,CONTRACTS}.md` **inside that worktree**, so they reach this directory only on merge and there is exactly one home instead of a forked copy.
Created: `docs/DESIGN_KNOWLEDGE_BASE.md` (tiers T0–T3, front-matter schema, rot rules, reconciliation table, §9 "what was NOT executed"); the skeleton (ORIENTATION — 124 lines, links 22 inherited files so they stay reachable; RULES 68; LORE 101; LOG 34 seeded; CONTRACTS 44, a thin ledger that points at `docs/CONTRACTS.md` instead of shadowing it; `DISPATCH/`, `TRASH/` empty on purpose, `PRIVATE/`); `scripts/kb_audit.py` (424 lines; stale T2 / expired / orphans / old T3 / untiered; `--json`, `--strict`). `check_kb_staleness.sh` untouched.
Measured findings to keep: (1) `tools/knowledge_base.py` walks only `[project, personal]`, one level, `.md` only — a directory at the KB **root** is invisible to `KB list`, which is why every canonical file lives under `project/`; (2) the KB tool never reads or strips YAML front-matter, so the schema is enforced by the audit script alone; (3) `.gitignore:143 docs/*` and `:257 project/**/*.md` both hid the new files from git — negations are now appended at the end of `.gitignore` for all nine tracked files (`PRIVATE/README.md` is the only tracked thing in `PRIVATE/`); (4) `manifest.yaml` is still read by nothing; the real manifest is §2 of `HANDOFF.md`.
Tier-3 migration refused on purpose (data-loss risk): the legacy logs are gitignored, so moving them into `TRASH/` moves the only copy. Procedure is written in §9 and gated on committing them first.
First real `kb_audit.py` run in the worktree: `0 stale, 0 expired, 5 orphans, 0 old-scratch, 35 untiered`. Stale and expired are **vacuously** empty (no tier-2/tier-3 file exists yet) and the stale check degraded to `UNKNOWN - git not found on PATH` — honest degradation, not a pass.
