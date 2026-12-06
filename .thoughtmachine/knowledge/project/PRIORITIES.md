---
tier: 1
title: Priorities - pending C-items
owner: housekeeping
last_verified: 2026-12-05
verified_against: []
expires_when: never
---

# PRIORITIES.md — pending C-items

**What this file is.** The active pending-work queue. Ordered. Tracked in git.
**Not** `vision_ledger.md` — that file holds the five standing *commitments* (V1–V5)
the machine must keep. This file holds *work items* (C1–…). Different concept,
different file, different name. Never rename one to the other.

**Rules.**
- One item per bullet. Status line: `open` / `blocked (why)` / `landed (PR/SHA)`.
- Name symbols, not line numbers. When a line number is load-bearing for a bug cite,
  it is a dated snapshot with a `verified at dev@<SHA>` stamp.
- Corrected, disproved, or rescoped items get a `**Correction:**` line in place.
  Do not silently rewrite — the next reader needs to know the premise moved.

---

## Active

- **C1: Stop Signal Propagation (transport).** **Landed** `fea41200`, PR #312.
  Cancel frame crosses the socketpair, `request_id` correlates, ack `accepted`
  within 5s, fake container detaches (not killed). Transport layer proven.
  Semantic layer proven separately by C10.

- **C2: Worker Process Boundary (workspace confinement).** **Blocked.**
  The child runtime boundary accepts six supervisor→runtime kinds:
  `dispatch_query`, `cancel`, `control`, `shutdown`, `config_update`, `ping`.
  None carries a tool/bash/git/read verb — tool execution is one layer down in
  `WorkerThread._run_tool_loop`, needing a live provider + Docker. So confinement
  cannot be tested at the IPC layer; it must be tested at the child's
  `SecurityGate`. **Open question before designing:** does the child's
  `SecurityGate` input include workspace identity? If not, the test is vacuous.
  Read `security/security_gate.py` first. File `tests/test_worker_runtime_cross_workspace.py`
  exists and skips at module level with the reason in the skip text.

- **C3: Host Bash Danger Color.** **Open.** UI. When `host_bash` is enabled on a
  session, the session tab / header must turn red/orange. `web_ui/frontend/src/`.
  Parallel-safe with C10/C11 (different files).

- **C4: Agent Sysprompt Addendum.** **Open.** UI + tooling. The agent must be able
  to write to its own sysprompt addendum.

- **C5: Vision Tool.** **Open.** The agent must be able to view images.

- **C10: "Cancel reaches the runtime" is not "the tool stops" — the promptness
  lives in `ContainerManager`, not the tools.** **Landed** `82589a23`, PR #313.
  C1 proves a cancel reaches a worker blocked in a long tool call and detaches it.
  What makes the *in-flight* call come back is not the tool: `DockerCodeRunner`
  never polls. The promptness comes from `ContainerManager.exec()`
  (`infra/container_manager.py:2498`), which runs `exec_run` on a daemon thread
  and polls `is_interrupted()` every `_WAIT_SLICE_SECONDS = 0.5` (`:2582`),
  returning an `interrupted` payload (`exit_code -3`, `reason "turn_cancelled"`);
  measured 0.501s, 4/4 trials. `sleep` polls separately at its own 0.1s slice.
  The token itself is `tools/cancellation.py:17 threading.local`, bound once per
  turn at `tools/workspace/worker_thread.py:2824`, unbound `:3201`, second site
  `agent/core/agent.py:1385` — **deliberately outside every tool, so never assert
  that a tool class exposes a cancellation API; no tool class does.** Pin the
  behaviour at the seam: a blocked call returns within a poll slice of the cancel
  AND returns the *interrupted* payload, not merely quickly. **Never set an
  assertion margin equal to the production constant it measures** (join(0.5)
  against a 0.5s poll = 3 XPASS / 2 XFAIL in 5 runs); use 3–5× and record why.
  Corollary: repo-wide greps over `bind_turn_cancel` hit `.worktrees/` stale
  checkouts and inflate counts ~3× (57 vs 19) — exclude `.worktrees`.

- **C11: `ContainerManager.exec()` abandons the PID by design; callers own
  cleanup, and three don't.** **Open.** The exec layer's interrupted branch is a
  bare return with an explicit note (`infra/container_manager.py:2611-2628`):
  "Stopped WAITING because the turn was cancelled. The process inside the
  container was NOT killed and may still be running." No kill, no remove, no
  second exec. `container.kill()` + `_drop_container()` at `:2632-2637` are on
  the timeout path only. Recovery relies on the caller's `finally: manager.stop()`
  — `tools/docker_code_runner.py:449-458` has it and it works (stop returns
  `'stopped'`, container `status` → `'exited'`); `tools/git_info_tool.py:1233`
  and `tools/visual_tool.py:486,515` do not. Those paths leave a cancelled
  process in a live container. The design is intentional (comment `:2574-2581`).
  **First sub-task, before the fix:** pin the finally that works —
  hermetic mutation-verified test: token pre-fired → `cm.stopped` contains the id,
  payload `status: interrupted`; removing the finally turns it red. That converts
  an accidental safety into a pinned invariant. Second-order: the payload's own
  note is stale on this path (says "may still be running" after the container
  was destroyed) — cosmetic but misleading.

- **C13: Persistent Container Timeout Self-Healing.** **Open.** Filed by Gen 61
  (dispatch 6) under the operator's Ruling 1. `ResourceContainerManager.exec`
  now has three outcomes: success; timeout (`container.kill()` but deliberately
  NOT remove, then `TimeoutError`); interrupted (returns a payload, container
  untouched). The timeout path leaves a **killed-but-retained** container:
  `_container_id()` resolves it by label, so every later git command on that
  workspace targets a dead container and fails until someone intervenes.
  Deliberately NOT fixed in C11-prime: the green tests
  `tests/test_resource_container_exec_timeout_survival.py` and
  `..._recovery.py` pin `container.removed == []` ("survive the timeout, do not
  delete"), and rebuilding the git sandbox on a timeout risks uncommitted work.
  **Ruling in force (Option A):** status quo plus explicit reporting in the
  payload (`container_killed=False`, `container_removed=False`). Do not
  self-heal via `ensure_container()` without a dedicated design pass.
  **Open questions for that pass:** who owns sandbox recreation; can uncommitted
  work be detected/preserved before teardown; should a timeout instead be
  surfaced to the model as a retryable condition rather than a hard failure.

- **C22: `ToolExecutor` is constructed with `state=None`, and the dispatch gate has no `None` guard.** **Open.**
  Filed by Gen 61 (dispatch 13) under the operator's Ruling 4: file it, do not fix it on
  the instrumentation branch. Found while instrumenting the control plane, not while
  looking for it. Construction sites are `agent/core/agent.py:497` (patched `ToolExecutor`
  wired at `:531`) and `agent/core/agent.py:802` (patched at `:807`) — snapshot
  `verified at dev@1fe89e70`, i.e. a dated stamp, not a stable address.
  **Consequence.** Any tool dispatch landing inside either window reaches
  `if not self.state.is_tool_allowed(tool_name)` with `self.state is None` and raises
  `AttributeError: 'NoneType' object has no attribute 'is_tool_allowed'`. That is a crash,
  not a clean refusal — and **not** a silent allow.
  **Why it matters past the crash.** The gate cannot tell "no state yet" from "state says
  allowed", so any future `None`-tolerant variant of that check is fail-open by
  construction — the same class as the `getattr(..., default)` fail-open recorded in
  `docs/CONTROL_PLANE.md` 6.2. Crash is the safe failure; a fix must not trade it for a
  permissive one.
  **Fix direction: deliberately NOT decided.** The dispatch that owns it must choose between
  passing a real `AgentState` at construction (closing the window) and failing closed on
  `None` with an explicit refusal (making the window loud). Deciding here would prejudge
  that design pass.
  **Numbering.** C22 was assigned by operator ruling; C15–C21 are unused.
  **Correction (dispatch 14):** the `state=None` hole does not reproduce on the worker path —
  `Agent.__init__` re-binds `self.tool_executor.state = self.state` (agent.py:531), and the
  worker-path test now fails loudly if `executor.state` ever becomes `None`.

- **C23: Control plane — unprobed paths (worker lazy build, resume-side clear).** **Open.**
  Test-coverage gap, not a bug claim: no failing behaviour is known on any of these paths;
  they simply have no test that reads the instrumentation.
  **Proven identical, therefore ruled out.** Direct path dispatch 13 and worker path
  dispatch 14: loop, executor and dispatch gate all hold ONE `AgentState` — the
  `[CONTROL_PLANE_GATE]` state id equals the `[CONTROL_PLANE_STATE]` mutation id, and the
  worker test asserts `worker._agent.tool_executor.state is worker._agent.state`.
  Identity propagation is not a live defect on either path; what is missing is coverage.
  **Unprobed surfaces (four).** (1) the worker's TRUE lazy build — `Agent(...)` constructed
  inside `run()` when `_agent is None`; (2) the resume-side clear — `Controller.resume()` →
  `agent.leave_reading_mode('pause')`; (3) the restart re-point — `Agent.restart()`
  rebuilding `ToolExecutor` from the new config; (4) the controller's idle pause branch —
  `_agent_enter_reading_mode('request_pause[idle]')`.
  **Why the lazy build needs its own test.**
  `tests/test_control_plane_instrumentation.py::test_worker_pause_executor_observes_the_same_state_object`
  assigns `worker._agent` directly, so it probes the post-build wiring only. A test of the
  real lazy build needs a started worker thread, a stubbed provider, and a
  poll-until-built (not a fixed sleep) before the states' ids can be read.
  **Grep contract for whoever writes those tests:** `[CONTROL_PLANE_STATE]`,
  `[CONTROL_PLANE_PAUSE]`, `[CONTROL_PLANE_GATE]`, `[CONTROL_PLANE_RESTART]`,
  `[CONTROL_PLANE_CONTROLLER]`, `[CONTROL_PLANE_WORKER_CLEAR]`.

- **C26: Resume notice is symmetric with the pause notice.** **Landed** `3f839766` (branch `fix/gen61-control-plane-ui-cases`; not yet in `dev` at T0). The pause notice was one-way, so a resumed agent kept obeying the pause instruction from earlier in its own history. `Agent.leave_reading_mode()` is the only `clear_restriction()` caller outside `state.py`, so every resume path funnels through it: the flag is armed there and `_apply_resume_notice` materialises the `Message` on the turn thread and writes it straight to history rather than into `_pending_warnings`, because every flush site for that buffer runs after the LLM call and a buffered notice would miss the first post-resume call — which was the whole bug. Guarded on `prior_reason == 'pause'`, consumed once. 11 tests.

- **C27: `Controller.resume()` never left `ExecutionState.PAUSED`.** **Landed** `e5260677` (branch above; not yet in `dev` at T0). Resume released the pause flags but emitted no `execution_state_change`, so no `state_changed` reached the UI and the banner stayed grey until F5. Resume now settles to `RUNNING` (turn in flight) or `READY` via `_set_execution_state`. A pinned test asserting "resume emits NO events" was **superseded** under operator ruling: it died at `AttributeError` because the fixture stubbed `SimpleNamespace(state=…)` without the method, so the claim it made had never been exercised. It was replaced by resume-from-READY = no events plus a parametrised resume-from-PAUSED/PAUSING = exactly one `state_changed`, against a real `AgentState` parked through the real `set_execution_state()`.

- **C28: One tool call rendered as two bubbles.** **Landed** `dc7b0899` (backend) + `d8d65dd6` (frontend), branch above; not yet in `dev` at T0. One stored call yields two rows — the assistant `tool_calls` array and the `{"role": "tool", "tool_call_id": …}` result — and the chat had no pairing step. The normalizer's branches are mutually exclusive (`continue`) and `agent/` never persists `role: "tool_call"` at all (it is synthesised at emit), so the row count was never going to be one. Both emit paths (`bridge.py` and `session_manager.py`) now carry `tool_call_id`, with position-derived `legacy:{msg}:{tc}:{name}` / `legacy:result:{msg}` fallbacks for pre-existing history (an id-less result is never paired). The frontend folds on `pairId` inside `useStore` across replace/append/prepend, including a prepend that delivers the call after the result. Deliberately not `mergeToolMessages`, which stamps a panel-only `_seq` and would render the args JSON as the outcome.

- **C29: Worker pause never reached container exec.** **Landed** `9082e2cd` (in `dev`). `bind_pause_event` was bound only for the main agent, so a paused worker's in-flight container command ran to completion. It is now bound at the worker turn boundary via `_park_event` and polled in both container managers, sharing `_interrupted_payload(reason="paused")`.

- **C31: Pre-commit gate covers ~630 of ~6482 tests.** **Open.** File only. The pre-commit hook runs a subset; ~90% of the suite is not gated at commit. Quantify the gap and decide whether that is intentional — do not change the hook here.

- **C32: `git_read` selectors silently ignored.** **Open.** File only. `git_read log`, `git_read rev_parse` and `git_read show_file` ignore `commit`/`ref` and return HEAD (except `rev_parse`, which honours `ref` but not `commit`). Produces plausible wrong history — an agent can report SHAs that never contained the work.

- **C33: `gen_handoff.py` open-item parser mis-files and re-slices the queue.** **Open** — all three defects below are fixed in branch `docs/gen62-rules-of-engagement`; this entry stays open only until the merge SHA is known. Three defects in one loop: (a) the filter tested the *bold title* capture (`body`) for the done-marker word, but the regex `^- \*\*(C\d+):\s+(.*?)\*\*` stops at the closing `**`, so the marker sits after the capture and the test never fired — the handoff consequently advertised **C1** (closed) as its "First task", and would have re-advertised C26-C29 had they sat early enough in the file; (b) an item whose bold title **wraps across two lines** was dropped from `open_items` entirely, because the regex was anchored to one physical line — **C10 at lines 43-44** is written that way, and was saved from being a live bug only by being closed; (c) `open_items[:3]` at the "First task" emit was hardcoded, so the handoff showed an arbitrary three-item slice of a 16-item queue and the other thirteen were unreachable unless you already knew to open PRIORITIES.md. **Residual closed:** the first cut of the fix scanned the whole line for the bare marker word, so an open item whose prose quoted it was dropped as closed — this entry collided with itself and the parse fell to 12 items instead of 13; the filter now matches the marker as a bold status token, which is how the count reached 13. **Evidence the defect was live, not theoretical:** fixing (b) raised the parse from 15 to 16 open items, and the extra item is **C11** (ContainerManager exec cleanup) -- open the whole time, and silently invisible to every generated handoff because its title wraps. A queue that cannot see an item cannot prioritise it. **Fix landed:** a block, not a physical line, is now the unit of parsing and the whole queue is emitted; the parser is exercised by a direct probe (`_parse_open_items` against a synthetic wrapped item), because no test in `tests/` covers the generator at all.

- **C34: `scripts/gen_handoff.py` cannot run without a `git` binary.** **Open.** File only — do not fix. The generator shells out to `git rev-parse --show-toplevel`, `git rev-parse --short dev`, `git log -1 --format=%s dev` and `git log -5 --oneline dev`. In any sandbox with no `git` on `PATH` (agent container, worker sandbox) every call returns 127 and the generator dies before writing a byte, so the mandated "run the generator to refresh" instruction is unfollowable exactly where the handoff is most needed. Gen 62 got round it by putting a throwaway `.gen62-shim/git` stub on `PATH` (never committed). A real fix reads the four values out of `.git` directly, or accepts them as CLI arguments with the git calls as fallback.

- **C35: Worker force-summarisation drops pending dispatch payloads.** **Open.** File only. Gen 62: a worker dispatched with a two-part brief (a one-line source fix plus two verbatim ~250-word KB entries) completed part 1, then its own context hit the ceiling and was force-summarised mid-turn. The verbatim payload was gone from its memory, existed nowhere on disk, and part 2 was silently not done — while the envelope still returned `status: "final"`. That is a dispatch-integrity violation: a worker can report success on steps 1..n-1 and drop step n with no signal to the dispatching agent. Mitigation in use, not a fix: write long verbatim payloads to a `WorkingDocument` or workspace scratch file first so a summarised worker can re-read them, and send large inserts as their own follow-up query. Real fix not designed.

- **C36: `personal/bugs_and_fixes.md` is ~81,000 tokens and effectively unreadable.** **Open.** File only. Appending to it now trips the knowledge-base tool's own size warning. The file cannot be read in one pass — reading it costs an entire context window — so the bug log has quietly become write-only, which defeats the point of keeping it. Needs splitting by theme or era, or archiving closed entries into a separate file, plus a size discipline for future appends. `personal/lessons_learned.md` is smaller but growing on the same pattern and will hit the same wall.

- **C37: `scripts/gen_handoff.py` has no test coverage.** **Open.** `grep -rln 'gen_handoff\|First task' tests --include=*.py` returns nothing and `pytest -k handoff` collects zero tests (exit 5: 4 skipped, 6548 deselected), so the onboarding-truth file is verified by nothing. A generator change or a PRIORITIES.md format change can silently drop the whole live queue again -- that is exactly how C11 stayed invisible for a generation and how the dead filter advertised an already-closed C1 as 'First task'. Needs tests/test_gen_handoff.py that runs the parser against a fixture queue and asserts: titles wrapping across two lines are parsed (C11/C10 case); every '**Open.**' block is emitted and no block carrying the done-marker is; the emitted item set equals the parsed set (no [:3] style truncation regression); and the emitted list is non-empty whenever the fixture queue has open items. Must not require a git binary -- monkeypatch the git probe / use a temp git-less fixture (see C34).

- **C25: Worker State Reattachment.** **Open.** Named in the Gen 61 close dispatch as a recommended start after the Control Plane, but it was carried as a name with no scope, and nothing else is known about it. **The first task is to write the scope** — do not infer a design from the title, and do not assume the worker's saved context and its containers are re-attached by the same mechanism until that is read in the code.

---


- **C30: Expose `cpu_quota` on container recreate/restart.** **Open.** Filed by Gen 62, per Main ruling. `infra/container_manager.py` hardcodes `cpu_quota=100000` (0.5 CPU) on the persistent-container create path, so an operator (or EE engineer running scientific solves) cannot raise it. **Ruling in force: the container envelope is its birth certificate — do not mutate cgroups at runtime.** The Stop -> Edit Config -> Restart (recreate) flow is the correct architecture. **Fix path:** allow the caller (`docker_code_runner.py`, or a new operator/agent action) to pass `cpu_quota` when stopping and recreating a persistent container; wire it through `container_manager` create. **Do not fix on the Gen 62 onboarding branch — file only.** This is the container-strand work the EE engineer is blocked on.

- **Correction (Gen 62):** the pre-Gen-62 `HANDOFF.md` referenced "Phase 10 (EM-Solver / Resources) OPEN" and "C25 (Worker State Reattachment) open". **Neither exists in this queue — no C25, no Phase 10 section. The prior handoff hallucinated them.** Do not search the queue for either; if either is real work, it needs a fresh ID and a real scope, not an inheritance.


## Filed by the seat, Gen 63 — MODE_PROCESS follow-ups (scope only; do not fix here)

- **C38: `WorkerRuntimeHandle` still defaults to in-process when built by hand.**
  **Open.** `WorkerRuntimeHandle.__init__` keeps `mode: str = MODE_THREAD` as its default
  (`tools/workspace/worker_runtime.py`), so any caller that constructs a handle directly
  instead of going through spawn silently stays in-process. The Gen 62 flip gated the
  **spawn site** on `resolve_runtime_mode()`; it did not move the constructor's default.
  **Verified at HEAD `c1771222`.** Scope: decide whether the constructor default flips to
  process or direct construction is fenced and refused. Do not change the default here.

- **C39: the "em dash reaches users as a raw u-escape" claim is DISPROVED.**
  **Disproved** — do not re-chase without new evidence. Carried into Gen 63 as a known
  defect with a line citation in `tools/workspace/worker_thread.py`; both halves were
  checked and neither holds. The cited line is, at HEAD `c1771222`,
  `project_root = config_data.get("root")` — unrelated code, so that citation had drifted
  rather than pointing at a bug. A full scan of `tools/**/*.py` and `agent/**/*.py` for
  four-hex-digit `u`-escapes returns **11 hits, every one a single backslash inside a
  non-raw string literal or a comment, and zero doubled-backslash occurrences**. A single
  backslash escape in a non-raw literal is interpreted by Python at parse time, so nothing
  renders to model or operator as a literal escape. **Most likely origin of the report:**
  the em dash arriving in escaped form inside JSON-serialised tool envelopes
  (`ensure_ascii`), which is a display artefact of the envelope, not of the source.

- **C40: no end-to-end test spawns a real child process through the tool spawn path.**
  **Open** — coverage gap, not a bug claim, same standing as C23. The process-mode suite
  exercises `WorkerRuntimeHandle` and the supervisor protocol in isolation; nothing drives
  `Worker(action="spawn")` itself in process mode and asserts the envelope came back from
  the child. Scope: one hermetic test, spawn then dispatch then envelope, red if the
  runtime falls back to in-process. **The claim is filed unverified** — first task is to
  confirm the gap by reading the fixtures. If this test fails, the mode wiring is broken on
  `dev`; if it passes, the tree in the batch-1/2 measurement is the authority and the
  failing tests come from a different branch. Either way the test stands.

- **C41: `docs/` is a catch-all ignore, so every design deliverable needs its own negation line.**
  **Open.** `.gitignore` carries `docs/*` plus roughly sixty `!docs/<file>` negations, one
  per session that needed a doc published; a doc written without one is never staged and
  dies on the next clone, and `git clean -xdf` destroys it first. Verified at HEAD
  `c1771222`. Scope: decide the tier policy — negation for an approved directory, or keep
  the per-file tax and say so in KB_POLICY. Housekeeping; no code.

- **C42: Host Port seal / kill-switch CI contract (fail-closed).**
  **Open.** Resurrects the archived "Prove the Host Port is sealed" scope. A CI test must
  walk `tools/**` by **AST, not grep**, so docstrings and comments cannot false-positive,
  and fail if any module references `subprocess.`, `Popen`, `os.system`, `os.exec*` or
  `os.spawn*` outside the two sanctioned modules `tools/host_resource_policy.py` and
  `tools/host_bash_tool.py`. The default is **fail-closed**: an unlisted hit fails and the
  scan is never widened to make it pass. Legitimate pre-existing hits get an explicit
  allowlist entry with a comment naming why. Proof obligation: the test must be shown to
  **bite** (deliberate violating fixture, or an injected fake module), not merely to pass.
  Scope only — Batch 1a, one commit.

- **C43: Frontend scroll jump on new messages.**
  **Open.** Resurrects the phantom "C37". New WebSocket events currently snap the message
  list to the bottom unconditionally (`useStore.js`, message-array region near the 350s).
  Fix: track `isAtBottom` with a few-pixel threshold; auto-scroll only while pinned; when
  not pinned, surface a "New messages below" affordance that scrolls on click. Frontend
  only, no backend change, no new dependency without a flag. Scope only — Batch 1b, one
  commit.

- **C44: Worker trust boundary under borrowed context.**
  **Open.** Resurrects the archived "Verify Worker Trust Boundary" scope. **Batch 2 — no
  brief yet, do not start before Batch 1 merges.** The scope line stays deliberately thin
  until then, because the archived entry is a historical note, not a specification.

- **C45: worker briefing is stripped before turn 1.**
  **Done (pending a CI-green confirmation).** The brief now rides a `role="user"` message
  and the sanitizer has nothing to delete; the process-mode hole and the test gap are both
  closed. The original report is kept below, unedited — the file's rule is that a corrected
  item says so in place — and the evidence, including which premises moved, is in the
  **Correction** at the end of this entry.
  **Open (as filed)** — bug, high. `agent/core/llm_client.py:201` `ensure_system_prompt()` deletes, in
  place on `session.user_history`, every `role="system"` message whose content does not start
  with `"Summary of previous conversation:"`. It runs at `Agent.__init__` (`agent.py:554`) and
  every turn (`agent.py:1562`). Worker briefings are appended as exactly such a system message
  (`worker_thread.py:3747` and `3805`), so the brief is erased from persisted history before the
  first turn; queries survive only because they arrive as `user` turns via `_input_queue`.
  **Second, independent hole (process mode only).** `_initial_context` is set after construction
  (`worker_thread.py:6292`) and is missing from `_OPTIONAL_KWARGS`
  (`worker_runtime_process.py:112-127`), so the child builds `WorkerThread(**kwargs)` with
  `_initial_context=None` and the system message is never built at all.
  **Test gap.** `TestBriefingDeliveredInFull` (`tests/test_worker_timeout_audit.py`) asserts only
  the append; nothing runs `ensure_system_prompt` over the constructed history.
  **Fix direction (agreed).** Carry the briefing on the first `user` message instead of adding a
  new survivor prefix to `ensure_system_prompt` — that rule guards token explosion elsewhere.
  The regression test must run the real `ensure_system_prompt()` over the history the worker
  actually builds. Cited at `25be340a`; the fix's first step is to re-verify each line number.
  **Correction (Gen 70 — closed).** Every window was re-read at dev@`7bf3f1ab`, and the
  mechanism described above no longer exists:
  (1) **The brief is not a system message at all.** `initial_context_message()`
      (`tools/workspace/worker_thread.py:1669-1690`) returns
      `{"role": "user", "content": "Initial context: " + <json>}`, and its docstring names
      the exact sanitizer pass it dodges (`agent/core/llm_client.py:229-234`). The erasure
      path had no input left to erase.
  (2) **The process-mode hole is closed.** `_OPTIONAL_KWARGS`
      (`tools/workspace/worker_runtime_process.py:115-127`) carries
      `("initial_context", "_initial_context")`, commented "Without this line the child
      interpreter builds a worker with no brief at all." The child no longer constructs
      `WorkerThread` with `_initial_context=None`.
  (3) **The test gap is closed.**
      `tests/test_worker_timeout_audit.py::TestBriefingSurvivesRealSystemPromptSanitizer::test_briefing_survives_real_ensure_system_prompt`
      (1082-1113) runs the REAL `LLMClient.ensure_system_prompt()` over the history the
      worker actually builds, and asserts that only the real system prompt keeps
      `role="system"` — i.e. it fails if the brief is dropped again.
  (4) **The "fix direction" recorded above is what shipped, not a plan.** Carrying the
      brief on the first `user` message was done; no new survivor prefix was added to
      `ensure_system_prompt`.
  **Status is "Done (pending a CI-green confirmation)" deliberately: no merge SHA is
  claimed.** The change was read on a working tree, not on a commit, and this file does not
  cite a SHA it has not seen.

- **C46: host-port kill-switch scan root is the wrong shape (class fix, not a point fix).**
  **Open.** C42's guard scans `tools/**` only. `thoughtmachine/doctor.py` has `import subprocess`
  plus `subprocess.run` and is covered by neither C42 nor
  `tests/test_tool_import_declaration_match.py`.
  **Ruling: the defect is the scan root, not doctor.** C46 = determine whether `doctor.py` is
  agent-reachable (via any tool or HTTP route) and audit the scan root itself. If reachable,
  route it through `thoughtmachine/host_port.host_run()`. If not reachable, allowlist it with a
  written reason AND a reachability pin (a test that fails the day it becomes reachable).
  **Separately decide** whether `thoughtmachine/**` enters C42 scope or gets its own named
  allowlist. Do not widen C42 inside the C42 commit; that scope decision belongs here.
  **Correction (Gen 70 — re-scoped to the scan-root half only).** Half of this entry has
  landed: the reachability audit of `thoughtmachine/doctor.py` exists, and its reachability
  pin exists. What is still open is the SCAN ROOT. `tests/test_host_port_kill_switch.py:53`
  still reads `SCAN_ROOTS = ("tools",)`, so `thoughtmachine/**` has import coverage (from
  `tests/test_tool_import_declaration_match.py`) but **no kill-switch reachability
  coverage**: a module under `thoughtmachine/` can reach the host process surface without
  the AST guard ever considering it. The remaining scope is exactly the named decision this
  entry was filed to force — does `thoughtmachine/**` enter C42's scope, or get its own
  named allowlist — and it still stays out of the C42 commit.

- **C47: onboarding bundle is a stale snapshot, not a living artifact (delivered on this branch).**
  **Open** — delivered on `feat/gen64-taskB-c47-onboarding`; the entry stays open only until
  the merge SHA is known (same standing as C33). Acceptance contract: the emitted onboarding
  bundle must include `HANDOFF.md` verbatim, and its manifest must cover `MANDATORY_STOP.md`,
  `docs/ARCHITECTURE_MACHINE_MODEL.md` and
  `.thoughtmachine/knowledge/project/architecture_invariants.md`; staleness must be
  content-addressed (sha256), not mtime-based; `--check` mode must exist and exit non-zero when
  the bundle is stale, and it must be wired into CI so staleness fails the build.
  **Maintenance rule.** When a bug reveals a missing rule, the same commit that fixes the bug
  updates `MANDATORY_STOP.md` / `ARCHITECTURE_MACHINE_MODEL.md` / `HANDOFF.md`.

- **C60: Test Isolation Failures.** **FIXED** in `35c11fbc` ("fix(test): restore the
  provider registry between tests"). Four pytest fixtures in
  `tests/test_worker_loop_spike.py` and `tests/test_worker_tool_call_start.py` wrote the
  CLASS attribute `ProviderFactory._providers` by bare assignment with no teardown, which
  permanently disabled the factory's lazy population for the rest of the process; they are
  now `monkeypatch.setattr`-based and self-restoring, plus an autouse
  `_restore_provider_registry` guard in `tests/conftest.py`. The reproducing pair
  (`tests/test_worker_loop_spike.py tests/test_worker_pause_reading_mode.py`) went
  **8 failed / 35 passed -> 43 passed**, and the failure signature
  `ProviderNotFoundError: Provider 'openai_compatible' not found. Available: ['echotool']`
  is gone. Original description kept below. The suite is not order-independent, and
  it does not fit in one process. Evidence, measured on this branch: `pytest tests/`
  collects **6771** tests; a single-process full run is **OOM-killed (exit 137) at ~79%**
  (~5,300 tests, zero failures to that point), so the suite can only be run today by
  chunking into separate processes. The chunked run gives **6697 passed / 10 failed /
  67 skipped**. All 10 failures are order/isolation artifacts and **every one passes in
  isolation**: 8 in `tests/test_worker_pause_reading_mode.py` (they pass in their own
  10-file chunk and standalone), 2 in `tests/test_worker_operation_semantics.py`
  (`TestWorkerPauseResumeSemantics::test_next_operator_turn_clears_stranded_main_pause`
  and `::test_worker_turn_does_not_clear_main_pause`), plus
  `tests/test_worker_stale_watchdog.py::test_stale_check_disabled_by_default` (flaky).
  **Root-cause hypothesis:** a global LLM provider registry polluted by an earlier test
  file in the same process; the symptom is
  `ProviderNotFoundError: Provider 'openai_compatible' not found. Available: ['echotool']`
  raised from `ProviderFactory.create_provider` during `Agent()` construction. File it as
  a hypothesis, not a diagnosis — the polluting file is not yet identified.
  **Acceptance criteria (desired state, not a proposed fix):** the full suite must pass
  in a **single process with no order-dependent failures**, run in either order
  (collection order and reverse), and the run must not exceed the container's memory
  envelope; failing that, a **deterministic chunking harness** must exist — one
  committed entry point that partitions the suite into fixed, documented chunks in
  separate processes, aggregates a single pass/fail summary, and is what CI runs.
  The suite must not be "green only if you know which files to keep apart".

- **C61: In-flight Tool Cancellation & Dispatch Window.** **Open** — proposal /
  hypothesis, not a confirmed mechanism. Two measured defects in the same seam, both
  observed with the TimeBudget live (`thoughtmachine/timebudget.py`, envelope keys
  `requested_timeout_seconds` / `effective_timeout_seconds` / `timeout_clamped` /
  `timeout_clamped_by` / `timeout_source`).
  **Defect 1 — the budget stops NEW tool calls and never an in-flight one.** Measured with
  `effective_timeout_seconds=60`: the worker issued `python3 -c 'time.sleep(200)'`, the call
  completed in **205.63 s** (`timed_out: false`, exit 0) and the worker survived ~210 s.
  The worker's own words: "every other tool was restricted at the 60 s tick, yet the
  already-dispatched sleep ran to 200.0 s undisturbed." The timeout is enforced at
  *admission* time only, so anything already dispatched outlives the deadline by an
  unbounded factor.
  **Defect 2 — the caller's dispatch window is ~2x the effective budget.** Measured:
  effective 60 -> `dispatch_duration_wall` **120.0 s**; effective 240 -> blocked **300 s**;
  effective 300 -> returned **277 s**. `timeout_seconds` therefore bounds the *worker's*
  new-work deadline, not the *caller's* block: the caller can wait twice as long as the
  number it passed in.
  **Fix direction (proposal).** Worker/command execution already runs as a real OS process
  inside the container, so cancel at the process level instead of in the loop: keep a
  handle for the currently-running command (the `Popen` and the `docker exec` session id)
  in the supervisor; on budget expiry send **SIGTERM**, wait a short grace (~2 s), then
  **SIGKILL**; **reap** the child so nothing is orphaned; then return an envelope with
  `status: "timeout"`, the **partial stdout captured so far**, and the five budget keys
  extended with an explicit `timeout_enforced` / `cancelled_in_flight` flag so a caller can
  distinguish "answered in time" from "killed at the deadline". Separately, clamp the
  dispatch window to `effective_timeout_seconds` instead of a multiple of it.
  **Constraints the fix must respect.** No orphaned or leaked processes; the container must
  remain reusable after a cancellation (no wedged exec session); cancellation must be
  **idempotent** (a second expiry/cancel is a no-op, never a second signal to a recycled
  pid); a cancelled command must **not corrupt an in-progress KB/file write**; and the
  mechanism must not be confused with the C12 `interrupt()` sticky-fallback trap.
  **Acceptance criteria.** (1) With `effective_timeout_seconds=60`, a tool that sleeps 200 s
  returns in **<= ~62 s** with `status: "timeout"`, `cancelled_in_flight: true`, a
  non-success exit, and the partial stdout produced so far. (2) Caller wall time for that
  call is `<= effective_timeout_seconds + grace`, never ~2x. (3) After the cancellation the
  container is still usable (a following `echo` succeeds) and no surviving sleep process
  remains in it. (4) A second cancel of the same execution neither raises nor kills an
  unrelated pid. (5) Every timeout envelope carries `timeout_enforced` /
  `cancelled_in_flight`, so "no timeout" and "timeout not enforced" are distinguishable.
  (6) A short command that finishes inside the budget is unchanged (same envelope, no new
  key flipping true).
  **Test sketch.** Seed a worker with `effective_timeout_seconds=60`; dispatch
  `python3 -c 'time.sleep(200)'`; assert the round-trip wall time is `<= 65 s`, the
  envelope says `status: "timeout"` + `cancelled_in_flight: true`, and elapsed time is
  nowhere near 200 s; then run a follow-up `python3 -c 'print(1)'` through the same
  container, asserting it returns 1 (container reusable) and that no `sleep 200` process
  survived; finally invoke the cancel path a second time and assert it is a silent no-op.
  The numbers above are a dated snapshot measured on this branch — re-measure before
  fixing.

- **C68: Fail-closed worker session identity; injected fields off the schema.**
  **Done** `ab102eab` (fail-closed session identity) + `ff9ce1e0` (injected-field schema
  leak). A worker whose session identity cannot be established now refuses the dispatch
  instead of running under an ambient default, so a dispatch can neither widen nor inherit
  an identity it was not given. Separately, the executor-injected fields
  (`session_permissions`, `effective_permissions`, `agent_config`, `is_worker_context`,
  `session_id`) are declared `pydantic.json_schema.SkipJsonSchema` on the tool base model:
  they still validate and stay usable at runtime, but no longer appear in
  `model_json_schema()` or in the `model_to_openai_tool()` parameters, so a model can
  neither see nor forge them. Pinned by `tests/tools/test_tool_schemas.py`.

- **C69: Replay Resistance via Spec Nonce.** **Open** — filed by the agent during the C68
  work; scope only, nothing designed. A dispatch that is replayed or duplicated (a resend,
  a retry, or a second reader of the same envelope) can be executed more than once today,
  and the repeat runs under whatever identity is current rather than the identity the
  dispatch was issued under. Scope: mint a nonce into the worker spec at dispatch and echo
  it in the envelope, so the runtime refuses a nonce it has already executed and a stale
  nonce is rejected instead of replayed under a newer identity. First task is to decide
  where the nonce is minted and for how long it is remembered — do not infer a design
  from this line.

## Numbering (Gen 63 housekeeping)

- **The Archived block reuses two live IDs.** It holds a **C35** ("Prove the Host Port is
  sealed") and a **C36** ("Verify Worker Trust Boundary"), each printed **twice**, while
  the Active list's C35 is worker force-summarisation and its C36 is the
  `bugs_and_fixes.md` size. An ID is not a key in this file any more: quote the title when
  briefing work. Not renumbered here, because archived entries are a historical record.

- **C37 is unassigned and reserved.** The Gen 63 handover names C37 as the message-list
  scroll-jump item ("track at-bottom; auto-scroll only when pinned, else 'New messages
  below'", in the `useStore` message-array region), but no C37 entry exists in this file.
  The seat did not invent one: the scope above is the engineer's wording, not a reading of
  the code, and this file's rule is that a line number is a dated snapshot of something
  read. It is filed when someone reads it.

- **The Gen 62 Correction block contradicts this file.** It states that neither C25 nor a
  Phase 10 section exists, but an active **C25: Worker State Reattachment** entry does sit
  in the Active list (its scope: "the first task is to write the scope"). One of the two
  must go. Not edited here — a ruling decides that, not housekeeping.

- **C42/C43/C44 are fresh scoped items resurrecting archived and phantom scopes, per the
  Infra 63 ruling; active C35/C36 are untouched.** Each new entry quotes the scope it
  resurrects, so the archive collisions stop biting. Do not un-archive or renumber the
  duplicate historical entries.

- **The Gen 62 "Correction" block is stale with respect to C25.** It asserts that no C25
  exists, but an active C25 does, and **the Active list wins.** The block stays as
  historical text; do not delete it.

- **Tool defects noted (C32 class, not scheduled) — partly retracted at the Gen 69 housekeeping
  pass.** The `show_file` half of the note below did not reproduce: `git_read
  show_file(source='committed', ref='49ab4e5a', path='docs/design-worker-presence.md')` honoured
  the `ref` and reported which source it used — the file exists at that commit and not at dev
  HEAD, and the content returned matched the commit. The `ls_tree`/`prefix` claim was not re-tested
  and still stands unverified. Original wording, kept as historical text:
  > `git_read show_file` ignores its `ref` argument and silently returns HEAD; `git_read ls_tree`
  > ignores `prefix` and dumps the whole tree; `Worker(action="spawn")` rejects a call that omits
  > `worker_name` although its documentation says it defaults. The first two are the dangerous
  > ones: reads of authority files that quietly answer a different question than the one asked. A
  > fourth report — worker briefings arriving stripped — is filed as **C45** in the Generation 64
  > section above, and is no longer "under probe and not filed".

- **The `docs/CONTRACTS.md` row request is a design pass, not housekeeping (Gen 69 finding — ruling
  needed).** A Gen 69 punch list asked for `docs/CONTRACTS.md` to grow rows for C76 / C81 /
  C82-C86 / C90 / C92. That file has **no C-id row index**: measured at 293 lines, its headings are
  "Contract 1", "Contract 2", "Contract 3", "Known gaps", "How this document stays honest" and
  "What CI actually runs — and what this document does not claim", and the only two literal C-ids in
  the whole file are C68 at line 20 and C91 at line 270. It is also machine-checked by
  `tests/test_contracts_ledger_parity.py`, which requires every backticked path in it to exist and
  to appear in the pytest list in `.github/workflows/contract-gate.yml` — so adding claim rows is
  not a formatting exercise. Adding such rows is a **design pass** (each claim needs an enforcement
  site plus a mutation-proof test), not housekeeping. C81 and C82-C85 appear nowhere in this file,
  so there is no prior scope to transcribe. Ruling needed.

## Live items recovered from the Archive block (Gen 70 restructure)

These thirteen entries were live, unscoped-for-deletion work that sat BELOW the
`## Archived` heading and were therefore invisible to `scripts/gen_handoff.py`, which used to
slice the file at that heading. Nothing about their content changed here: the bodies below are
moved verbatim, only their position moved. They are still open unless the body says otherwise.

- **C12: `cancellation.interrupt()` sticky-fallback trap.** **Open.** Calling `interrupt()` with no bound token arms a per-thread fallback event. `unbind()` does not clear it, so every subsequent `is_interrupted()` on that thread reads True permanently. This poisons the thread for the rest of the process (found during C11). Fix: clear the fallback on `unbind()`.

- **C14: `visual_tool.py` missing cancellation reporting.** **Open.** An interrupted render drops the `reason` and returns `"visual: the renderer exited with code None."` to the model. This looks like a renderer crash, not an operator cancel, causing the model to hallucinate a failure. Teardown runs correctly (pinned by test). Fix: detect `status == "interrupted"` and return a clear cancellation message. (Discovered during C11').

- **C74** — `tools/mcp_client.py` bypasses the host-port chokepoint. (~11 other unadjudicated `import subprocess` sites).
  **Correction (Gen 67, re-measured 2026-11-24 at `3d0be36d` — scanner executed, not inferred).**
  The bypass is real: `tools/mcp_client.py:11` imports `subprocess`, and `:239` is a live
  `self.process = subprocess.Popen([self.command] + self.args, ...)` — five recorded sites in all
  (`:11,:239,:241,:242,:243`). **The second clause is false, and its count is false.** This file is
  not an unadjudicated hit: it is a named entry in `ALLOWED_OFFENDERS`
  (`tests/test_host_port_kill_switch.py:210`) carrying a written reason — "documented async
  deferral: StdioMCPClient.start() needs a long-lived child (`subprocess.Popen` at line 239) and
  host_run_async() is still a signature-only stub raising NotImplementedError." The allowlist is an
  exact-path `tuple[tuple[str, str], ...]` of (path, reason) pairs, 19 entries, declared at `:91`;
  `test_allowlist_is_exact_paths_with_reasons` (`:466`) rejects globs, prefixes and duplicates, and
  `test_allowlist_has_not_grown` (`:493`) fails on a new unlisted offender file. **Census stale:**
  running that module's own `scan_paths()` over its own `SCAN_ROOTS` (`:62`) finds 20 offending
  files / 76 sites, every one of them either allowlisted by exact path (19 files, 70 sites) or the
  sanctioned `thoughtmachine/host_port.py` (6 sites) — the unlisted set is empty, so there are
  **zero** "unadjudicated" `import subprocess` sites in the tree, not ~11. (Measured by calling the
  scanner in-container; a pytest run of that file survives only with memory raised to 2g — at the
  default 512m the C90 reaper kills it — and passes 16/16 there.) The deferral is pinned, not
  forgotten: `tests/test_mcp_client_uses_host_port.py` (10 tests) goes red if the note moves or the
  spawn is half-migrated — `test_deferral_comment_sits_directly_above_the_stdio_popen_call`
  (`:170`), `test_deferral_markers_exist_in_the_mcp_client_source` (`:193`),
  `test_mcp_client_still_calls_subprocess_popen` (`:206`), and
  `test_mcp_client_has_not_been_half_migrated_to_the_host_port` (`:212`). **Residual, narrow and
  real:** stdio must spawn a long-lived child and `host_run_async` does not exist
  (`tools/mcp_client.py:232-238` says exactly that at the call site), so the chokepoint keeps one
  documented hole until the async primitive lands. **Evidence decay:** the census pin this rests on
  (`PINNED_SITE_COUNTS` + `test_allowlisted_files_have_no_new_sites`) lives in `3d0be36d`, which is
  NOT an ancestor of this branch's HEAD — on the tree read here the census is unpinned, and the
  numbers above were re-measured rather than quoted.
- **C75** — The AST no-tool-wrapping guard is parked, not enforced. 3 of its 4 own tests fail on an untouched checkout.
  **Correction (Gen 67, static scan — NOT executed; pytest is unreliable here, see C90).** The
  guard is genuinely parked: it lives at `.thoughtmachine/working_docs/tool_no_wrapping_guard.py`
  (335 lines, tracked by a negation at `.gitignore:125-126`), is never collected
  (`pyproject.toml:51-52 testpaths`), the repo has no `.pre-commit-config.yaml` at all, and
  `.github/` has zero hits. Its own header (`:4-10`, `:20-25`) declares the parking and names
  `tests/test_tool_no_wrapping.py` as the activation home — a path that has never existed on
  `dev`. **Census stale:** there are five tests, not four (`:280,:286,:292,:298,:314`), with zero
  `skip`/`xfail`; the "3 of 4" figure matches an older four-test version whose node ids are still
  in `.pytest_cache`. Today a static scan finds rule (a) 12 violations, rule (b) 0, rule (c) 1, so
  the live shape is ~2 of 5 failing. Exact pass/fail is UNVERIFIABLE without execution.
  **Substantive finding, independent of the census:** a real invariant ("no `tools/**` module
  imports another tool") is violated 12 times in shipped code, and the only instrument that would
  catch it is parked in a scratch directory where nothing runs it. Pending operator ruling on
  whether the invariant is still wanted before anyone activates the guard.
  **Ruling (Infra 68, 2026-12-01):** the invariant is still wanted. C75 stays open, and the
  tool-wrapping guarantee is banded ASPIRATIONAL until the guard is un-parked and the count of
  rule (a) sites is zero. Activation means moving the guard to `tests/test_tool_no_wrapping.py`
  and landing it green in the same PR - not loosening the rule to fit the tree. Until then,
  treat "wrapping is guarded" as unproven; the public statement of the band is
  `docs/GUARANTEES.md`, entry "Tool wrapping".
- **C77** — `web_ui/backend/tests/test_bridge_dedup.py` poisons `sys.modules` at collection, causing real-bridge tests to skip.
  **Correction (Gen 67, re-read 2026-11-24 at `3d0be36d` — source read plus file history).** The
  poisoning is real; the consequence in the second clause is not. `:38-70` builds a 21-key patch map
  of `MagicMock()` attribute chains, `:72-75` binds them into `sys.modules` (`agent`,
  `agent.config.*`, `session`, `session.*`, `tools`, `tools.workspace.*`), and the `finally` at
  `:77-85` restores `sys.modules` — but the names `web_ui.backend.bridge` and
  `web_ui.backend.session_manager` had already bound at import time (`Session`,
  `FileSystemSessionStore`), and those bindings stay MagicMocks for the rest of the process.
  **"Causing real-bridge tests to skip" is false: nothing is skipped.** The only skip mechanism in
  `web_ui/backend/tests` is `pytest.mark.skipif(os.name == "nt", ...)` at `test_auth_token.py:33-35`
  (POSIX permission bits); the directory's other markers are five `xfail`s, not skips
  (`test_permission_routes.py:500`; `test_worker_stats_routes.py:64,126,154,179`). **The real damage
  is a `TypeError`, already documented at a second call site:**
  `web_ui/backend/tests/test_config_pipeline.py:25-58` is a helper,
  `_restore_real_session_types`, whose own docstring (`:28-38`) records that `save_session` then
  builds a MagicMock `Session` whose `session_id`/`metadata['name']` are not strings, so
  `session.store._sanitize_filename` raises `TypeError: expected string or bytes-like object, got
  'MagicMock'` and no session file is written; the helper is called at `:76`. So the residual is
  **test-isolation fragility that has been papered over in a second file**, not a quiet loss of
  coverage. The file is also not untouched — it moved in `fa9387dc`, `6ba1cd38` and `776677d6` —
  so the defect has survived three edits, which is the argument for fixing it where it is created
  rather than at each victim.
- **C78** — Preflight diagnostics truth: two port probes, FAIL weight on advisory output.
- **C79** — Undeclared load-bearing config key (`git_allow_worktree_commits`) and worker worktree bootstrap failure (crash loop).
  **Correction (Gen 67, measured via source read — both causal claims refuted).** The key is a
  *retired* legacy name, not a live gate: it survives only as `values.pop(...)` inside two
  `model_validator(mode='before')` migration shims (`agent/config/models.py:333`,
  `agent/config/session_config.py:110`) and one cleanup script
  (`scripts/vault_permission_cleanup_dryrun.py:150,273`). There is **no behavioural read**; commit
  authority is the `git` grain (`tools/git_write_tool.py:1010-1013,1014-1039,1051-1065`), and
  `:112,253,276,330` explicitly disclaim the legacy `agent_config` path. So it is not load-bearing.
  **The real defect is the inverse:** absent or `False` is dropped (fail-closed, correct), but
  present and `True` silently escalates `session_permissions['git'] = 'write'`
  (`models.py:334-341`, `session_config.py:110-117`) — an invisible grant from a key the schema
  manifest explicitly "will not be validated or repaired" (`logs/backend_startup.log:8`).
  Declaring it would not remove the escalation; only removal does. **The "crash loop" does not
  exist.** The resolver fails open by design (`tools/workspace/worktree_defaults.py:9,154-249`,
  nine `return None` sites); the caller treats a falsy `worktree_root` as normal
  (`tools/workspace/worker_thread.py:4112,4122`); and `self._worker_max_retries`
  (`worker_thread.py:2223`) is written and never read repo-wide, so there is no retry machinery
  to loop. The property is pinned green by `tests/test_worktree_failopen_does_not_block_spawn.py`.
  **Evidence decay:** cited hash `724dcc89` does not exist (real commit `c3781927`), and every
  cited `worktree_defaults.py` line is stale (`worktree add --detach` is now `-b <branch>` at
  `:223`). Pending operator ruling on the escalation channel.
- **C80** — `terminate_all` skips subprocesses with no pid during shutdown.

- **C86** — Process-Mode Observability (State Seam). Event seam is fixed, but state seam is leaking. Enforced deadline != reported deadline (10s requested, 70s blocked). No exit-code reader exists. Cache `_last_event` is never read. See audit doc for 12 proposals.
- **C88** — Host Resource Guardrails. System OOM-killed backend/workers under heavy parallel load (3 workspaces). Pre-flight memory check needed before spawning workers/containers. Enforce hard caps on child processes.
- **C89** — Session Autosave. Lossy crashes drop active conversational context and UI state. Needs periodic write-to-disk for session state (beyond just the final prompt).

- **C90** — Exec Reaper SIGTERM. `ContainerExecTool`/`DockerCodeRunner` reaper kills the process group (rc=143) even on low memory. Workaround: run via `setsid` and ignore SIGTERM. See logs/5b_sigterm_finding.md.
  **Later observation — the former `C90 (CRITICAL)` escalation, merged into this entry at the
  Gen 69 housekeeping pass:** Local Exec Reaper is now killing pytest runs at 3-27 seconds.
  `oom_kill=0`, memory is fine. It's killing the process group (exit 143). Local verification of
  large suites is impossible until this is fixed.
  **Workaround correction (measured, Gen 69 housekeeping pass):** `setsid` is not available in
  this container, so the workaround as written cannot be used. The practical rule is instead: run
  each verification as one self-contained command, and retry once if it dies without a summary
  line. `logs/5b_sigterm_finding.md` still stands as the original evidence.

- **C92** — `agent/knowledge/codebase_indexer.py:38-39` installs module-level `SIGINT`/`SIGTERM` handlers on import. This is a latent defect that could hijack the server's signal handling. **[CLOSED — fixed by `77cb6cfc` (#400), verified 2026-11-24]**
  **Correction (Gen 67, re-read 2026-11-24 at `3d0be36d` — source read; entry closed, never
  deleted).** The premise was true when filed and the code no longer contains it.
  `agent/knowledge/codebase_indexer.py` imports only `hashlib`, `os`, `pathlib.Path`, `typing`
  names, `fnmatch`, `gc`, `time`, `AgentConfig`, `agent.knowledge.dependencies` and `atexit`
  (`:8-18`); the word `signal` appears nowhere in the file, and the sole module-level side effect is
  `:31 atexit.register(_cleanup_client)`, which is benign teardown and is deliberately kept. **The
  cited lines were never the handler site:** `:35` is
  `def split_text_with_overlap(text, chunk_size=1500, chunk_overlap=200)` and `:38-39` are docstring
  prose (`Args:`), so the entry as filed could not have survived a check against its citation —
  a reminder that line numbers here are dated snapshots, not addresses. Fixed by `77cb6cfc`
  ("fix(c92): stop codebase_indexer hijacking SIGINT/SIGTERM at import", #400), which deletes
  `import signal`, `import sys`, `_signal_handler` and both `signal.signal(...)` registrations, and
  keeps `atexit.register(_cleanup_client)`: with the handler gone SIGINT raises `KeyboardInterrupt`,
  the chroma teardown still runs, and the exit status becomes an honest 130 instead of a false 0.
  The fix is pinned by
  `tests/test_server_import_no_signal_hijack.py::test_cli_import_does_not_hijack_signal_handlers`
  (`:86`), which imports `agent.cli.rag_commands` in a subprocess and asserts SIGINT is still
  `signal.default_int_handler` and SIGTERM still `signal.SIG_DFL`.

## Filed Gen 70 (verification debt)

Debt found while repairing the generator's own blind spot, filed rather than fixed.

- **C95: The onboarding router is pinned to a SHA that is not dev.** **Open.** `tests/test_onboarding_bundle_contract.py:93` holds `PINNED_DEV_SHA = "3eef2b56"`, and `HANDOFF.md`/`MAIN_ONBOARDING.md` quote `dev@3eef2b56` as the current dev tip. Measured this generation: the real dev tip is `7bf3f1ab5c6602f6fe07828937cfdce618311a8d`. The pin is documented as deliberate coupling (comment at :91-92), so this is not a simple stale literal — either the router is meant to describe a frozen point and the prose must say so, or it is meant to describe dev HEAD and the pin must be refreshed. Ruling needed; not changed here.

- **C96: The handoff generator was reading a truncated file, so the live queue was smaller than the file.** **Open.** `scripts/gen_handoff.py` sliced `PRIORITIES.md` at `## Archived` before parsing, so every open item below that heading was dropped: measured 28 open ids from the pre-archive slice against 41 from the whole file (13 invisible: C12, C14, C74, C75, C77, C78, C79, C80, C86, C88, C89, C90, C92). The generator now parses the whole file and the movers are re-headed above. Two halves remain: (a) the C33 half of the same class — its slice and its vocab — was left unrepaired; (b) this entry stays open until the repair has a merge SHA. Do not close it on the strength of a working tree.

- **C97: Claim repair outranks code repair.** **Open.** In this generation the file's own claims were wrong more often than the code was: C45 was recorded open for six generations after the mechanism it describes was already pinned working, and C46 described a guard that does not exist in the scope it named. Both were settled by reading code, not by writing it. Standing rule for the next runner: read the cited file before scheduling the work, and repair the entry before repairing code that may not be broken.

- **C98: The knowledge base advertises domains it cannot serve.** **Open.** The KB tool's domain list names surfaces that do not resolve for an agent session; `MAIN_ONBOARDING` and `project/MAIN_ONBOARDING` were both rejected. Workaround that works: `git_read show_file(source='committed'|'working', path=...)`, which reports which source it used. Not repaired here — the domain list and the readable set must be reconciled, and that is a tool-surface change, not a doc edit.

## Filed Gen 71 — LEDGER audit (branch `docs/ledger-c95-and-audit-tickets`)

**Numbering correction (measured).** The audit brief said "start at C95; C94 is the
high-water mark; C88/C89/C90/C91 are taken". Measured in this file at `c89cb56b`:
**C95, C96, C97 and C98 are all already allocated** under `## Filed Gen 70 (verification
debt)` (`:516`, `:518`, `:520`, `:522`), so C95 is not free; **C93 and C94 have no row at
all** (zero hits for either id); **C91 has no row either** — only a cross-reference at
`:471`. The highest allocated id is **C98**. These tickets are therefore filed as
**C99–C105**. No existing id was renumbered and no gap was back-filled. Every citation
below was read at `c89cb56b`; anything not read there is marked **UNVERIFIED**.

**Id mapping against the audit brief (recorded so the cross-reference resolves).** The brief's working id "C95" for the auth-e2e finding is filed here as **C99** — C95 (`:516`) is the onboarding `PINNED_DEV_SHA` ticket and stays that, and the auth-e2e material does not belong in it. The branch-protection measurement is not C98 either: C98 (`:522`) is the KB-domain-list ticket, so a citation of "C98" for branch protection is a mis-mapping. The stale-declaration finding is carried by **I14** (`docs/MACHINE_INVARIANTS_AND_LORE.md`) plus **C99** and **C105**.

- **C99**: The auth e2e job is a job *id*, not a required-context *string* — promote it to a required status check on `dev` and stop the docs conflating the two. **Open.**
  - `.github/workflows/platform-matrix.yml:175` `  linux-e2e-auth:` (the job id) and `:176` `    name: Linux - auth e2e (browser)` (the required-context string) — both verified byte-exact.
  - `scripts/apply_branch_protection.sh:79` registers the *name*: `  "Linux - auth e2e (browser)"                  # job linux-e2e-auth (platform-matrix.yml)`. So the in-tree protection script already lists it.
  - `docs/CONTRACTS.md:245` and `:264` refer to `linux-e2e-auth`, i.e. a job id, in a position where a required-context string is what GitHub matches. Same conflation class the doc corrections (see the doc-fix commit on this branch) address.
  - **Confirmed against the live ruleset (operator measurement, 2026-11-19).** `Linux - auth e2e (browser)` is **not** among the required contexts: ruleset `24214086` stores 12 entries resolving to 11 unique contexts, and this name is not one of the 11. The instrument is recorded in `docs/BRANCH_PROTECTION.md`. The audit's "asserted only by an in-repo ticket" status is **superseded** by that measurement, not retracted — the ticket was right.
  - Promoting it is safe, and the reason is worth writing down instead of assuming: the job carries no `if:`, so it always reports, and its conditional work self-skips when no auth file changed — a skip reports as success to GitHub. A required-but-skipping context therefore does not block unrelated merges.
  - Done means: a push to `dev` missing only the auth e2e check is rejected, and `docs/CONTRACTS.md` names the context string, not the job id.

- **C100**: The worker worktree resolver fails *open*; it must fail *closed* — a worker that cannot get its own worktree must be refused, not silently handed the main agent's tree. **Open.**
  - `tools/workspace/worktree_defaults.py:9` states the design intent: `Everything here is deliberately FAIL-OPEN and side-effect-scoped:`, and `:15-16` spells out the consequence: "which leaves the caller on the workspace root -- exactly the pre-existing behaviour."
  - `:113` `def resolve_worker_worktree_root(`; `:170` `status = runner(["worktree", "add", "--detach", worktree], root)`; `:171` `except Exception as exc:  # a runner must never break the spawn boundary`; `:177` `if status != 0:`; the failure returns are `:130, :138, :145, :158, :164, :175, :182, :189` (all `return None`); the only non-`None` return is `:191` `return worktree`. **There is no refusal path anywhere in the function.**
  - Caller: `tools/workspace/worker_thread.py:3922` `if not worker_cfg.get("worktree_root"):` — on failure `worktree_root` is simply left unset (`:3927-3933`), so the worker runs on the workspace root and two workers can collide. The caller's own comments admit it: `:3917-3919` `# Fail-open: no workspace root, no git` / ``# binary, no repository, or a failing `git worktree add` all leave`` / `# worktree_root unset`; `:3914` `# An explicitly configured root (the parent session's) always wins.`
  - Coordinate with commit `724dcc89` ("fix(worktree): create the worker worktree on a branch, not detached"), which rewrites the `--detach` at `:170`. Line numbers in `worktree_defaults.py` are ref-sensitive: re-read before citing.
  - Done means: a worker whose worktree cannot be created fails the spawn with a named error, and no code path returns a worker with an inherited root by accident.

- **C101**: The `mode` layer silently overrides `enabled_tools`, and the UI offers no way to tell that a save was discarded — needs a design pass, not a patch. **Open (design pass only).**
  - Coercion at model-construction time: `agent/config/session_config.py:226` `@model_validator(mode='after')`, `:227` `def enforce_mode_presets(self)`, `:242` `preset_tools = get_tools_for_mode(self.mode)`, `:243` `if preset_tools:`, `:244` `object.__setattr__(self, 'enabled_tools', list(preset_tools))`; the custom-mode variant is at `:237`.
  - **Correction to the circulating claim.** The brief said `update_tools` ends in a "bare return". It does not. `:266` `def update_tools(self, new_tools)`, `:272` `if self.mode and self.mode != 'custom':`, `:273` `return  # mode-locked — cannot override`, `:274` `self.enabled_tools = list(new_tools)`. It is a **mode-conditional silent discard**, not an unconditional one: in `custom` mode the assignment does happen. Any ticket text that says "bare return" is wrong and should be corrected wherever it repeats.
  - UI: `web_ui/frontend/src/components/ConfigPanel.jsx:1735` `disabled={!wsConnected || isApplying}` — the Apply button has **no mode term**, so in a locked mode it is enabled, accepts the click, and the write is thrown away. Contrast the per-tool checkbox at `:1449` `disabled={isModeLocked}`, which does model the lock. Apply handlers at `:1733` and `:1752`.
  - Done means: a design note that decides whether the lock belongs in the model (reject), the API (400), or the UI (disable) — and the UI stops offering a control whose effect is conditional.

- **C102**: Branch names are hardcoded as literals in tooling and in a test fixture; the audit's "~40 occurrences" count is not reproducible and must not be quoted. **Open — deferred.**
  - Measured at `c89cb56b` over `agent/`, `scripts/`, `tools/`, `web_ui/backend/` (regex `(['\"])(dev|master|origin/dev|origin/master)\1`, extensions .py/.js/.jsx/.ts/.tsx/.sh/.yml/.yaml/.json/.md/.html, excluding `tests/`, `node_modules`, `dist`): **5 occurrences on 4 lines** — `agent/` 0, `scripts/` 3, `tools/` 2, `web_ui/backend/` 0. The "~40" figure in the audit input is **UNVERIFIED** in that scope; a whole-repo count including `docs/`, `tests/` and `resources/` has not been done.
  - Hits: `scripts/gen_handoff.py:315` `dev_sha = sh("git", "rev-parse", "--short", "dev")`, `:319`, `:323` `recent = sh("git", "log", "-5", "--oneline", "dev")`; `:174` renders ``- `dev` at `{dev_sha}` -- *{dev_subj}*`` into the handoff, `:342` writes it; `tools/git_write_tool.py:163` `_PROTECTED_BRANCHES: ClassVar[tuple] = ("dev", "master", "main")`.
  - Test fixture pins a moving target: `tests/test_onboarding_bundle_contract.py:96` `PINNED_DEV_SHA = "7bf3f1ab"`, asserted at `:278`, guarded by `:427` `def test_pinned_dev_sha_is_an_ancestor_of_dev():` (`:449-450`, `:460-461`).
  - The contract gate that would police this is `contract-gate` — `.github/workflows/contract-gate.yml:38` `  contract-gate:`, `:39` `    name: Contract gate (docs/CONTRACTS.md)` (lowercase `g` in the display name; the two strings differ, so copy both verbatim).
  - Done means: a single source for the integration branch name, and a real count to justify the work.

- **C103**: There is no principal in the tool surface for merging; a merge cannot be performed by the agent at all, only simulated by a human. **BLOCKED.**
  - No code citation can be produced, because the capability does not exist: `tools/git_write_tool.py:196-199` is the operation `Literal` and contains no `merge`, `pr` or pull-request verb; `:181-182` is the refusal comment that enumerates what the tool will not do.
  - Blocked on credentials: the blocking factor is the vault-held principal used for authenticated writes, and the vault is not readable from the workspace container. Do not close this ticket on the basis of repository evidence alone.

- **C104**: Twelve smaller audit findings, each with the evidence and the verification status it actually reached. **Open (batch).**
  - **B1 — a merge cannot be committed.** `tools/git_write_tool.py:1097` `args = ["commit", "-m", self.message, "--"] + rels` — a pathspec is always appended, and `:1094` `add_output = self._git_add(repo_root)` stages everything first; `file_path` is required (`:1046-1049`). git itself refuses a partial commit while `MERGE_HEAD` exists, so a conflicted merge cannot be concluded through this surface. Observed in-session; the git half is upstream behaviour, not a bug here.
  - **B2 — the refusal list is incomplete.** `tools/git_write_tool.py:181-182` names fetch, reset, clean, cherry-pick and rebase as deliberately absent, but **never mentions `merge`** — so the one absent verb that a reader is most likely to look for is the one the docstring omits. The authoritative surface is the `Literal` at `:196-199`.
  - **B3 — the tool's own docstring under-reports the surface.** `:104-105` lists 8 operations; the `Literal` at `:196-199` lists 13. Undocumented in prose: `worktree_add`, `worktree_remove`, `stash_push`, `stash_pop`, `stash_drop`.
  - **B4 — test scratch directories leak into the repo root.** `tmpgc4ksvne/` was present as `??` (untracked) in `git status` during this audit. Untracked means no existing check sees it. Verified by direct observation, single instance, cause not investigated.
  - **B5 — `delete_branch_on_merge` is nowhere in the tree. CLOSED as measured (operator, 2026-11-19).** The repository setting is `delete_branch_on_merge = false`, and `default_branch = dev`. The branch count is **150+**, an operator count with **no instrument recorded**: it is recorded here as approximate and must not be laundered into an exact figure. The in-tree half still stands — grep over `scripts/`, `docs/`, `.github/` returns 0 matches, so nothing in the repo reports or asserts either setting, which is why both were UNVERIFIED in the first place. Standing rule, filed with the correction: record the instrument or do not quote the number.
  - **B6 — a py3.11 flake in `test_worker_tray_truth_fields`.** Reported in the audit input; **UNVERIFIED** — not reproduced in this session, no log captured. Needs a reproduction before it is worth work.
  - **B7 — an out-of-range committed read succeeds silently with an empty body.** `tools/git_info_tool.py:2497-2505` (`_slice_line_window`, whose comment says "an out-of-range `end` simply clamps to the end of the file", ending `return "\n".join(lines[start - 1:end])`); `:2563-2567` always prepends a header and never checks that the body is empty; `:2590` states the contract as a feature: ``* both given: honoured exactly (`end` clamps to EOF);``. Confirmed for `show_file`. **The `show` operation is a different code path** — it shells out to `git -L` at `:2066-2069` and was **not** verified to behave the same: **UNVERIFIED**.
  - **B8 — "`ls_tree` re-roots its output on `path`" is REFUTED, and the refutation has a second half.** `_git_ls_tree` (`tools/git_info_tool.py:2228-2245`) builds `["ls-tree", "-r", treeish, "--", *rels]`: `path` reaches git as a pathspec after `--` (`:2243-2245`), so it **filters** the listing and full paths are preserved — operator-measured, `path=".github/workflows", recursive=true` returns 6 entries with full paths. Two corrections follow.
    - **`prefix=` is not an `ls_tree` parameter at all.** It is declared under `# for_each_ref parameters` (`:578-582`); the `ls_tree` surface is exactly `treeish`, `recursive`, `path` (`:584-596`). The older note that "ls_tree ignores `prefix`" was therefore never observing a dropped filter — it was passing an argument the operation does not have.
    - **What actually re-roots is `treeish`.** `treeish="<rev>:<path>"` makes git emit a tree rooted at that path. `path=` does not, and never did.
    - **The real trap, and the one worth carrying forward:** `path="<dir>"` **without** `recursive=true` returns the single tree entry for that directory — one line, the directory's own object — which reads exactly like "the filter was ignored". `recursive=true` is what turns it into a listing, and `-r` is honoured at `:2235-2236`.
  - **B9 — the worker timeout advisory overshoots, and the overshoot is normal.** Measured in this session: requested 200s, actual elapsed **213.8s**, with `timeout_triggered: true`. Overshoot confirmed. The circulating variant ("150 → 224s with `timeout_triggered` **false**") is **UNVERIFIED** — in this run the flag reported `true`.
  - **B10 — the `Worker` tool's `inspect` action is described but not exercised.** Its description promises runtime mode and child pid, and null without a runtime handle; not reached during this audit: **UNVERIFIED**.
  - **B11 — the remote `master` branch is gone, and this one is proven rather than assumed.** `git fetch --prune` printed `- [deleted] (none) -> origin/master` — the prune removed the stale remote-tracking ref because `refs/heads/master` no longer exists on the remote. Recorded because the `docs/MACHINE_INVARIANTS_AND_LORE.md` §3.1 retraction rests on that ref being absent, and a count of "copies of `master`" is only honest if the tombstone is named: one of the copies is now a deletion notice.
  - **B12 — the write surface has no `amend` and no `reset`.** `tools/git_write_tool.py:196-199` enumerates thirteen operations and neither of them appears; the docstring at `:181-182` does not name them as deliberately absent. So "amend the previous commit" is not merely discouraged, it is unimplementable: a correction lands as a follow-up commit or as an operator rebase. The tool's vocabulary decides the shape of history — a commit cannot be quietly rewritten by anyone who has only the tool.

- **C105**: A job made blocking inside its workflow is not a required context — blocking-ness and gating are independent, and the repo's job names conflate them. **Open.**
  - Two mechanisms, neither implying the other: *blocking-ness* is a property of the workflow job (`continue-on-error`, and whether its failure fails the pull request's workflow verdict), while *gating* is membership in the branch ruleset's `required_status_checks`. A red check that is not in the ruleset fails **its own run** and stops **no merge**.
  - Measured against ruleset `24214086` (the 11 unique required contexts, listed with the instrument in `docs/BRANCH_PROTECTION.md`): **`web-ui-backend-suite` is not among them.** C91 promoted that job to blocking and dropped `(advisory)` from its name — the promotion changed a name, not the ruleset. **`Windows Python 3.14 gate proof`** is not among the 11 either, so a red one proves nothing at the gate; the qualifier lives in the display name and nowhere else.
  - Same family as `(advisory)` being a *name* rather than a policy: a qualifier in a job's display name is prose, and only the ruleset is enforcement. Reading `blocking` or `gate proof` in a workflow and inferring gating is the error this ticket records.
  - Done means: every name meant to gate a merge is in the ruleset, **or** the docs stop calling it blocking — plus a name-level check that fails when a `blocking`, `gate proof` or `(advisory)` qualifier in a job name disagrees with the ruleset's membership set.
  - `docs/BRANCH_PROTECTION.md` and `docs/CONTRACTS.md` already cite C105; this entry is what makes those cross-references resolve rather than dangle.
  - **Measured after this ticket was filed** (operator, `gh api`, the same ruleset 24214086): it now stores **13 entries / 12 unique contexts** — `web-ui-frontend-suite` has been added — while the ruleset page renders only **12 rows**, because the UI **de-duplicates** the repeated `Unit tests - Python 3.12`. Two views of one ruleset disagree by exactly the entry this ticket is about, and only the API reading is truthful.
  - **The predicted consequence has now happened, with a broken default branch attached.** `327d931f` (#424) merged with a RED `web-ui-frontend-suite` run because that context was not required, so nothing stopped it; `dev` carried the failure until a human repaired it (#426, squashed as `b8587e5`, CI green at that commit). Break and repair were both done by hand — the gate never entered into it.

- **C106**: A leaked session bridge contaminates every later test in the same process — and may never release at all, which would make it a production leak with a test symptom. **Open.**
  - Failure: `tests/test_worker_tray_truth_fields.py:154` (`test_paused_manually_true_only_for_manual_only_pause`) failed on `Unit tests - Python 3.14` with a dozen-plus `server.bridge` instances bound to **foreign** sessions still subscribed and logging `DROPPING WORKER_SPAWNED 'w1'`. It passed on re-run (12m27s), which is what makes this a flake rather than a break — and the flake is the smaller half of the finding.
  - Cause: no teardown. The bridges outlive the test. **Open question, and the reason this is filed as more than a test chore: does a session bridge EVER unsubscribe?** If not, a long-lived backend accumulates one subscriber per session and every event is walked past all of them — a cost that grows with uptime and is invisible in any single test run.
  - Verification: the py3.14 failure was observed by the operator; the unsubscribe question is **UNVERIFIED** (the teardown path has not been read). Line number operator-supplied, not re-read on this branch.

- **C107**: `terminalize` failures are downgraded to a warning, so journaling can silently do nothing and leave a record asserting the job is still running, forever. **Open.**
  - Mechanism: `tools/workspace/worker_thread.py:3590` wraps `registry.terminalize(...)` (`:3578-3589`) in `except Exception as exc:` and logs a warning.
  - Observed: when `3a` added `worker_name`/`session_id`/`instance_id`, two test doubles still carried the old signature and raised `TypeError` — which degraded into "journaling silently does nothing" and surfaced as unrelated assertion failures somewhere else entirely.
  - Why it outlives the tests: a `terminalize` that never ran leaves a journal record asserting the job is still running, permanently, and nothing notices. The warning is emitted into a stream nobody reads after the fact.
  - Proposed: narrow the handler so contract drift propagates — `TypeError` and `AttributeError` should not be caught at all — and count failed terminalizations into the response envelope the agent reads, not only into `job_status`, where nothing looks.
  - Verification: source read by the operator; line numbers operator-supplied, not re-read on this branch.

- **C108**: `ContainerStartTool` records an image it ignores, so the record can misstate what is actually running. **Open.**
  - Observed: a container named `git-runner-alpine`, requested with `alpine/git:latest`, came up as **Debian trixie with no `git` in it**, while the record kept the requested name. A record that misstates its own image is worse than a refusal: a refusal is visible at the call, while a misstatement is read back as fact later.
  - Same class, adjacent: container drift is **detected but not remediable**. The remedy text is "recreate the container to restore the desired isolation", and for `persistent` containers recreation is itself out of the agent's hands, because removal is an operator-grain permission. Detection whose only available action is unavailable is a report nobody can act on.
  - Verification: observed live by the operator; not reproduced here.

**Numbering correction, second pass (measured 2026-11-25).** The two runtime tickets below were filed against the worker-runtime process path, after C108. Measured in this file at `95de754c`: the highest allocated id is **C108** (`:708`), and **C109/C110 have no row** — zero hits for either id over the whole file before this block, no renumbering of any existing entry, and the C93/C94 gap is still a gap: it is **not** back-filled here. Every citation below was read at `95de754c`; nothing in this block is inherited from the C99–C105 pass, whose readings were taken at `c89cb56b`.

- **C109**: The runtime supervisor's query clock starts at *dispatch*, not at *acceptance* — `query_accepted` is plumbed end to end and then never awaited, so a slow accept is charged to the query's own timeout. **Open.**
  - Design says accept-first: `docs/design-worker-runtime-process.md:199` gives the message's whole rationale in one table cell — `query_accepted`, keyed by `query_id`, "lets the supervisor start its wait clock before any reply" — and `:227` lists it among the never-droppable: "**Never drop:** `reply`, `query_accepted`, `cancel_ack`, `control_ack`, `fatal`."
  - The wire type exists: `tools/workspace/worker_runtime_protocol.py:522-528` declares `class QueryAccepted(Message):` with `KIND: ClassVar[str] = "query_accepted"` and a docstring that states the contract outright: "query_accepted -- lets the supervisor start its wait clock (§4.4)."
  - The child does signal it: `tools/workspace/worker_runtime_main.py:408` `outbox.put(QueryAccepted(query_id=message.query_id))`, one statement after the triple is queued at `:405-407` and before `pump_query` is started at `:409-414`.
  - The supervisor does receive it: `tools/workspace/worker_runtime_process.py:1109` `accepted = self._accepted_events.get(message.query_id)`, `:1111` `accepted.set()`. The Event is created at `:635` `acceptance = threading.Event()`, registered at `:637` `self._accepted_events[query_id] = acceptance`, and popped on both exits — `:651` on the `TimeoutError` branch and `:657` in the `finally`.
  - **Nothing ever waits on it.** The clock is `:646` `reply = future.result(timeout=timeout)`, which runs after the `DispatchQuery` is queued at `:639-645` and therefore before any accept could possibly be observed. The file's only three `.wait(` calls are `:517` `if not self._hello_event.wait(HELLO_TIMEOUT_SECONDS):`, `:919` `woken = slot.event.wait(timeout)` and `:987` `if not slot.event.wait(timeout):` — the hello and the ping/ack slots. There is no `acceptance.wait(` in the tree.
  - The `accepted` property at `:1061-1063` (a frozenset over the same map) has no reader either: `git grep '\.accepted\b'` over `tools/` returns zero matches, so both halves of the mechanism — the Event and the correlation set — are write-only.
  - Not the same finding as `e352805f` ("fix(runtime): a query that timed out is not a runtime that died"): that commit reclassifies the timeout, it does not move the clock, and it is not an ancestor of `95de754c`, so it is absent from this tree.
  - Done means: `dispatch_query` waits on the acceptance Event for its own bounded interval and only then arms `future.result(timeout=...)`, or `QueryAccepted` is removed from the protocol and the design doc stops claiming a pre-reply clock.

- **C110**: A worker-internal turn timeout travels the runtime channel as an **accepted** reply — `ok=True` with `status: "timeout"` inside the envelope — and every consumer treats `ok` as the whole verdict, so a timed-out turn is journalled as completed. **Open.** The claim is **partial**: it holds for the worker's own turn envelope and does **not** hold for the pump-level timeout (see the second-last bullet).
  - The flag is status-blind by construction: `tools/workspace/worker_runtime_main.py:753` `ok = not (isinstance(envelope, dict) and envelope.get("status") == "error")`. `"timeout"` is not `"error"`, so a turn envelope carrying it reaches the supervisor with `ok=True` (`:754-761` puts the `Reply`, immediately after `:752` `envelope = _envelope_from_reply(raw)`).
  - That status is the worker's own soft-timeout verdict: `tools/workspace/worker_thread.py:5494-5496` `status = self._respond_metadata.get("status")` / `if self._timeout_triggered: status = "timeout"`, carried into the envelope at `:5499-5501` and defaulted again at `:5530` `envelope["status"] = envelope["status"] or ("timeout" if self._timeout_triggered else "error")`.
  - The supervisor never reads it: `tools/workspace/worker_runtime_process.py:658-663` `if not reply.ok: raise WorkerRuntimeLost(...)`, then `:664-670` takes `envelope.get("response")` — present on the pump-level envelope, absent on a turn envelope, whose text is under `content` — and falls through to `return json.dumps(envelope)`. A soft-timeout turn is therefore handed back as a JSON blob, indistinguishable in kind from any ordinary reply.
  - Downstream, four consumers, none inspecting status: `tools/workspace/worker_thread.py:7638` `response = deliver_query_to_worker(reuse_thread, query, timeout=wait)` and `:8783` `response = deliver_query_to_worker(thread, delivered_query, timeout=wait)` place the string under a `"response"` key (`:8787-8792`); `:7745` and `:8324` `final_result = handle.dispatch_query(...)` reach `:7787-7794` / `:8375-8382` `parsed = json.loads(final_result)` followed by setdefaults only.
  - The one place that does inspect it is unreachable for this case: `worker_thread.py:1998` `if error is None and bool(getattr(reply, "ok", False)): registry.complete(...)` runs first, and the `status = envelope.get("status")` / `if status == "timeout": registry.terminalize(... status="timeout")` branch that follows it is only reached when `ok` is false. So an `ok=True` / `status="timeout"` reply is recorded **completed**.
  - Severity is therefore **latent**, not live: no happy-path branch keys on `status`, so today's damage is a misleading journal record plus a JSON blob returned where a timeout verdict was meant. It becomes live the moment any consumer starts trusting the envelope.
  - **Partial, and the correction matters.** The *pump-level* timeout does not arrive `ok=True`: `worker_runtime_main.py:741-751` sets `ok=False` with `envelope={"status": "timeout", "response": None}`, which the supervisor's `if not reply.ok` turns into `WorkerRuntimeLost` — a lost-runtime verdict, which is exactly the misclassification `e352805f` addresses, and that commit is not an ancestor of `95de754c`.
  - Thread mode already has the strict contract this path lacks: `tools/workspace/worker_query.py:427` `if reply.get("status") == "timeout": return _resolve_terminal(...)`, backed by `is_timeout_envelope` at `:114` — status `"timeout"` **and** a non-empty note **and** a numeric `elapsed_seconds`. The runtime path has no equivalent.
  - Done means: `ok` is derived from the terminal statuses enumerated at `worker_thread.py:5536` (`stopped`, `paused`, `error`, `timeout`, `max_turns`, `max_turns_reached`) rather than from `"error"` alone, and a timed-out turn reaches the registry as `timeout` instead of `completed`.

## Filed Gen 68 — dispatch 013 follow-ups (instruments that lie silently)

**Numbering (measured).** Read at `3030179b` (branch `fix/container-name-index-revalidates`, base `dev@d9b0311a`): the highest allocated id in this file is **C110** (`:725`), and neither `C111` nor `C112` has any hit anywhere in the repo before this block. These two are therefore filed as **C111** and **C112**. No existing id is renumbered; the C93/C94 gap is **not** back-filled (same ruling as the two numbering corrections above). Every line number below was read at `3030179b`. The vault measurements (parked records, leaked temp files, live generation) were taken against the live vault on 2026-11-30 and are dated snapshots of a running system, not of a commit.

- **C111: A `recoverable` journal record from a dead incarnation can be adopted by nobody and cleared by nobody, so every later turn in that worker directory runs unjournalled — while the docstring promises a session-close sweep that exists nowhere.** **Open.**
  - **Symptom.** Turns keep running — the API answers, the tray looks normal — but no inflight record is written for them. Crash recovery, replay and "what was this turn doing" are silently unavailable, and the file on disk goes on asserting a *stale* state forever.
  - **Adoption accepts only `inflight`.** `tools/workspace/worker_thread.py:1923-1926` — `if existing.status != STATUS_INFLIGHT:` … `return None`, with the comment at `:1924-1925` saying ``recoverable`` "belongs to the RESUME path (the detach park left it for replay)". A `recoverable` record is invisible to every successor.
  - **Clearing is fenced to the owner, and the policy names `recoverable` explicitly.** `inflight_journal.clear_inflight` (`tools/workspace/inflight_journal.py:913`) refuses whenever `fence_rejection_reason(...)` (`:938`) is non-`None` (`:939-945`): "A record that is not this incarnation's is LEFT INTACT" (`:919-920`). The module policy at `:77-80` is explicit — "A foreign record that is WORK IN PROGRESS (``inflight``, ``recoverable``, ``adopted``) is refused with a reason and left byte-identical: overwriting it would destroy the only evidence that a turn can still be recovered." The dead incarnation cannot clear it (it is dead); the live one is not it. Nothing else deletes it.
  - **The refusal is a warning, and the turn continues.** `_journal_write` (`worker_thread.py:3866`) treats a refusal as normal: `:3929-3937` `if refusal is not None:` → `log("WARNING", "tools.worker", "[journal] write refused …")` → `return False`. The caller reads the `False` as "not journalled" and proceeds. Nothing counts it; nothing tells the agent.
  - **The promised sweep does not exist.** The docstring names it twice — `inflight_journal.py:76` ("sweeping those belongs to the session-close sweep") and `:613-616` ("sweeping those is the session-close sweep's job, and the interim liability is accepted rather than papered over") — and there is **no `def …sweep…` in `inflight_journal.py` or `worker_thread.py` at all**. The accepted liability has no owner.
  - **Live evidence (measured 2026-11-30).** Exactly two parked records in the vault, both `status='recoverable'`, `reason='detached-midturn-park'`:
    - `~/.thoughtmachine/workspaces/clear-vole-43/workers/77f4224b-1876-44ea-bf38-3e08244a496f/default/inflight.json` — `generation: 688`, `epoch: 687`, written `2026-11-18T19:29:08Z`, **12 days old**; the live worker's `context.json:303` in that same directory now reads `"generation": 926`.
    - `~/.thoughtmachine/workspaces/divine-owl-58/workers/default/inflight.json` — **no `generation` field at all** (pre-C63-4 schema), written `2026-11-04T22:49:15Z`, **26 days old**. A successor cannot even compare itself to it.
  - **The only unblock in the tree today** is destructive: `Worker action="reset"` (`worker_thread.py:6960`, dispatch at `:7101`), whose `_action_reset` (`:10252`) unlinks the inflight journal outright (`:10268-10275`, S7b-3) along with the worker's other state files.
  - **Why it belongs to the "instrument lies silently" class.** Every surface that could report the problem reports the *previous* truth: the file keeps a 12-day-old claim, the warning lands in a log nobody reads after the fact, and `_journal_write`'s boolean is discarded by its caller.
  - **Smallest repair (no implementation here).** One sweep at session open: a record whose `status == 'recoverable'` and whose `generation` (or `updated_at`, when the field is absent) predates the current incarnation is recorded as evidence, then cleared — one audit line saying which record and why, then the delete — so a successor journals again. Done means: after a kill-and-restart in the two directories above, the next turn writes a fresh inflight record and the stale one is gone with an audit line that explains it.

- **C112: `status.json`'s lock budget is 1.0 s against a 10 s default, on a file the code itself calls a "non-essential mirror"; a dropped write is logged, unlinked and never retried, so the previously published status silently stays published.** **Open.** The ask is a measurement and a decision, not a patch: is 1.0 s survivable at this write rate, and should a dropped write be retried or surfaced as an explicit stale marker instead of freezing the old value?
  - **Mechanism.** `tools/workspace/worker_thread.py:6382` `_write_status_file` → `:6406-6410` `tempfile.mkstemp(prefix=".status_", suffix=".tmp")` → `:6417-6419` `with FileLock(str(target), timeout=1.0): os.replace(tmp_path_str, str(target))`. The rationale is in the code at `:6414-6416`: "this file is a non-essential mirror and the except below already logs and continues, so a contended disk must not cost the caller 10s." The default it departs from is `session/lock.py:51` `DEFAULT_TIMEOUT = 10.0  # seconds`.
  - **The failure path drops the write.** `:6436-6442` `except (OSError, Exception) as exc:` → `logger.error("Failed to write worker status file: %s", exc)` → best-effort `os.unlink(tmp_path_str)` → **no retry, no marker, no propagation**. `status.json` keeps its previous contents. And `:6422-6426` documents that the state frame is deliberately *not* emitted either ("a status write that failed has no state worth announcing"), so one failure is invisible on both channels at once.
  - **Production evidence (measured 2026-11-30).** `find ~/.thoughtmachine -name ".status_*.tmp"` → **425 leaked temp files**, spanning 2026-11-15 → 2026-11-30: `clear-vole-43` 259, `fierce-owl-43` 161, `crisp-eagle-24` 4, `divine-owl-58` 1. One worker directory alone — `clear-vole-43/workers/77f4224b-…/default` — holds **251**. Size distribution: **392 × 387 B** (a *complete* payload that never reached `os.replace`), 27 × 0 B (died between `mkstemp` and the dump), 6 larger/odd. 392 writes' worth of state was produced and never installed.
  - **Honest scoping of that evidence.** Leaked temps are left by process death between `mkstemp` and `os.replace` (a lock timeout unlinks its own temp in `:6438-6442`), so the 425 measure **write pressure and kill frequency**, not timeouts specifically. The 1.0 s budget itself is **UNMEASURED** — which is exactly the question this item asks, and the reason the ask is a measurement rather than a patch.
  - **Why it belongs to the "instrument lies silently" class.** `status.json` is what the tray and the ops dashboards read. A dropped write does not blank it, it **freezes** it, and a frozen status is indistinguishable from a quiet worker.
  - **Smallest repair (options only).** (a) Measure the lock-wait distribution under normal load before touching the number. (b) On a drop, publish an explicit marker — e.g. `{"stale": true, "since": <previous last_heartbeat>}` or a `dropped_writes` counter inside the payload — so a reader can tell "quiet" from "stale". (c) If a retry is preferred, bound it (one retry, same 1.0 s) and record both attempts. Done means: a simulated lock-hold yields a visible stale marker, and the temp-file leak stops growing.
## Filed Gen 68 — CI and clock instruments (measured 2026-11-30)

**Numbering (measured).** Read at `3ec2600b` (branch `chore/file-c113-c114-clock-and-timeouts`, base `dev@3ec2600b`, i.e. after #521 landed): the highest allocated id in this file is **C112** (`:753`), and neither `C113` nor `C114` has any hit anywhere in the file before this block. These two are therefore filed as **C113** and **C114**. No existing id is renumbered; the C93/C94 gap is **not** back-filled (same ruling as the numbering corrections above).

- **C113: `DateTimeTool` returns naive LOCAL time, not UTC, so any arithmetic against GitHub or other UTC API timestamps is wrong by the host's UTC offset.** **Open.** Measured this session, 2026-11-30: the tool answered `2026-11-30T02:50:41` while `date -u` simultaneously answered `2026-11-30T01:51:19Z` on a UTC+1 host.
  - **Why it matters, and the fix.** That 59-minute skew turned a healthy 11m37s CI job into a phantom 70-minute "stall" and was nearly reported as a queue failure. Return timezone-aware UTC, or state the offset explicitly in the returned string; add a test pinning the value to `datetime.now(timezone.utc)` within a second and to a `+00:00` offset.

- **C114: The heavy required CI jobs carry no `timeout-minutes`, so a real hang burns GitHub's 360-minute default before it fails.** **Open.** Measured this session, 2026-11-30: the `.github/workflows/python-version-matrix.yml` unit-test jobs run 11–14 min nominal and `platform-matrix.yml`'s `Ubuntu - full test suite` ~13 min nominal, with no job-level timeout on any of them; `timeout-minutes` appears exactly once across those two files (`platform-matrix.yml:182`, auth e2e).
  - **Fix.** `timeout-minutes: 30` on each of those jobs.

## Archived (pre-Gen 42 brain dump — do not read as current work)

- **W11 (Resource Composition):** Bins (granular permissions), Dynamic Imports,
  Host vs. Container execution flags.
- **W12 (Worker Instances):** Physical UI for workers, Sleep/Join async tools,
  editable Modes.
- **W13 (Credentials & MCP):** Scoped vault injection, MCP connections,
  Network allowlists.
- **W14 (Tima Rebrand):** The final naming migration.
- **UI Polish:** Session tab syncing, breadcrumb fix, tab persistence (F5 bug),
  resource panel scrollbar.

- **Known and deliberately preserved (Gen 69 housekeeping pass).** The reuse of the live ids
  C35/C36 by the Archive block below, and the double-printing of C74-C77 (a long form, then a
  short form a few lines later), are KNOWN and are preserved on purpose as historical record, per
  the ruling in the Numbering block above ("archived entries are a historical record"). Do not
  delete or renumber them, and do not read an id as a key: quote titles, not ids. The collision is
  documented, not resolved.
  **Correction (Gen 70 restructure):** the C12/C14 bodies and the C74/C75/C77 long forms have
  moved UP, out of this block, because they were live work rather than history (see
  `## Live items recovered from the Archive block`). What remains below is the C35/C36 historical
  pair and the CLOSED C76 pair. The C35/C36 lines still read `**Open.**` because that is what the
  record said when it was written — they are record, not status, and the live C35/C36 entries in
  the Active list are the status. `scripts/gen_handoff.py` de-duplicates by id (first occurrence
  wins), so the copies below never reach the generated handoff; that masking is why the double
  printing was survivable, and it is also why it went unnoticed.

- **C35: Prove the Host Port is sealed.** **Open.** Create a CI test (AST scan or grep) that proves subprocess and docker invocations only occur inside the approved wrappers. No tool may bypass the kill switch.
- **C36: Verify Worker Trust Boundary.** **Open.** Write a test proving that a worker is bound to its session workspace_id and cannot execute tools using permissions of a different session if borrowed.

- **C35: Prove the Host Port is sealed.** **Open.** Create a CI test (AST scan or grep) that proves subprocess and docker invocations only occur inside the approved wrappers. No tool may bypass the kill switch.
- **C36: Verify Worker Trust Boundary.** **Open.** Write a test proving that a worker is bound to its session workspace_id and cannot execute tools using permissions of a different session if borrowed.

- **C76** — **CLOSED (Gen 69 housekeeping pass).** The flag is no longer on for the whole suite. The shipped default is `TRUST_TEST_HARNESS = False` at `web_ui/backend/auth_boundary.py:229`, and `conftest.py:160-183` forces the closed value session-wide through `set_suite_trust_value(False)` / `enable_test_harness_trust(False)`. A test opts in by name with `@pytest.mark.trust_harness`, declared at `conftest.py:215-221` and gated at `conftest.py:276`; at least 9 root-tree test files already carry it. This line was true when it was written — the session-wide grant it describes has since been replaced by per-test opt-in — so it is stale, not mistaken.
- **C76** — **CLOSED (Gen 69).** No longer suite-wide: default `TRUST_TEST_HARNESS = False` (`web_ui/backend/auth_boundary.py:229`), closed session-wide by `conftest.py:160-183`; per-test opt-in via `@pytest.mark.trust_harness` (`conftest.py:215-221`, gated at `conftest.py:276`).

## Filed Gen 70 — container identity, adoption predicates, and two uncovered broadcasts (measured 2026-12-01)

**Numbering (measured).** Read at `db25124e` (branch `fix/c112-status-publish-retry`, base `dev@5c191ef1`): the highest allocated id in this file is **C115**, and none of C116-C119 has a hit anywhere in the repo. These four are therefore filed as C116, C117, C118 and C119. The container-identity readings were taken against the live docker daemon on 2026-12-01 and are a dated snapshot of a running system, not of a commit; the full measurement is `reports/2026-12-01_f3-container-identity.md`.

- **C116: three name-only container adoption sites verify no ownership before using a container that the docker labels and the record store attribute to another workspace.** **Open.**
  - **Label.** `infra/containers/executor.py:434` (`_resolve_integrity_container` fallback), `:810` (`DockerExecutor._ensure_container`) and `:1417` (reconcile) all call `client.containers.get(container_name)` and never compare `container.labels["thoughtmachine.workspace_id"]` against the asking workspace.
  - **Why it is reachable.** The name is `sha256(normalize_workspace_path(path))[:12]` plus an envelope hash (`infra/containers/executor.py:267-293`) — keyed on the PATH, never on `workspace_id`, which lives only in the docker label and in the record store's directory partition. `tests/docker/test_pool_envelope_keying.py:81-87` pins the normalisation collapse (`WS` and `WS + "/"` are the same name), so two workspace ids resolving to one folder share one name.
  - **Severity, measured.** `DockerExecutor._ensure_container` has no production caller: `tools/docker_code_runner.py:53` uses `ContainerManager`, whose `_record_for_name` index key is `(workspace_id, name)` (`infra/container_manager.py:1427`) and whose `_find_by_labels` filters both labels (`:4857-4865`). Only `tools/workspace/check_system.py:77` imports `DockerExecutor`, status only. Latent surface, not a live hole — so fix by making adoption REFUSE, not by renaming containers.
  - **Done means:** adoption of a container whose `thoughtmachine.workspace_id` label differs from the asking workspace returns a named refusal (`container_owned_by_another_workspace`) and never removes or replaces that container; the absent-label case is decided explicitly (refuse vs adopt-with-warning) instead of defaulted; a test asserts the refusal at all three sites.

- **C117: no test asserts cross-workspace refusal for container naming or adoption.** **Open.**
  - **Label.** `tests/docker/test_pool_envelope_keying.py` covers name shape and envelope keying only; `tests/test_wave9c_container_scope.py` covers `ContainerStatusTool`; nothing covers `build_container_name` or `_reuse_container` refusing a foreign owner.
  - **Done means:** a test creates a container labelled workspace A and asserts workspace B's adoption path refuses it.

- **C118: `broadcast_rename` and `broadcast_logging_config` are uncovered controls that swallow every exception, and one of them emits nothing at all.** **Open.**
  - **Label.** No test in `tests/` references either name. `web_ui/backend/event_forwarder.py:104-113` `broadcast_rename` is a pure in-memory metadata mutation (`b._loaded_session.metadata["name"]`, `b._session.metadata["name"]`) ending in `except Exception: pass`; the tab learns of a rename only from `web_ui/backend/server.py:3593-3595`. `:115-122` `broadcast_logging_config` emits `logging_config_changed` and also ends in `except Exception: pass`.
  - **Not a production outage.** Nothing outside tests purges or reloads `web_ui.backend*` (`tests/test_permission_routes.py:1068`, `sys.modules.pop` in `tests/test_bridge_dedup.py:85`), so production never sees the module split. What is missing is coverage and self-reporting.
  - **Done means:** both paths log a WARNING naming the bridge when a tab cannot be reached, and tests assert (a) a rename reaches both `_loaded_session` and `_session` for the matching session and no other, (b) `logging_config_changed` reaches every registered bridge exactly once.

- **C119: `_save_context` publishes `context.json` under the same silent-loss shape C112 just fixed for `status.json`.** **Open.**
  - **Label.** `tools/workspace/worker_thread.py:6553` `with FileLock(str(target), timeout=1.0):` inside `_save_context` (`:6496`), with the same `except (OSError, Exception)` + `logger.error` + unlink shape.
  - **Why filed rather than fixed with C112.** `context.json` is a durable payload, not a mirror; C112's retry rests on the payload being re-derivable and the file being advisory. Losing a context save is a different severity and the right answer may be to propagate rather than retry.
  - **Related drift (same file family).** `tests/test_worker_pause_deadlock.py:44-46` justifies `PROMPT_BUDGET = 1.0` as "an order of magnitude below the 10s FileLock timeout" while the status publish budget is now 3 x 0.5 s, and its docstring cites `worker_thread.py:5304-5323` where HEAD is 6392-6479.
  - **Done means:** an explicit recorded decision on whether a context-save lock timeout propagates, retries or is swallowed, with the code matching the decision.

- **C121: no startup enforcement of dependency versions, so a violated requirements range installs and runs unnoticed.** **Open.**
  - **Label.** `agent/config/loader.py:454` is `def validate_config`, the only function that turns a raw config dict into a validated `AgentConfig`, and it has no production caller: the census is `agent/config/__init__.py:13` (re-export) and `:27` (`__all__`), plus three test files (`tests/test_bridge_permissions_sync.py:29`, `tests/test_config_merging.py:28`, `tests/smoke_test_config.py:110`). Every call site is a test.
  - **The health check has the same shape.** `agent/startup_health_check.py:334-339` is an `if __name__ == '__main__':` guard that calls `run_health_check(verbose=True)` at `:336`, so the checks run only when someone types `python -m agent.startup_health_check`. Nothing that starts the application runs them.
  - **Measured 2026-12-01:** .venv holds openai 2.54.0, which satisfies the declared range, so nothing is violated today - the defect is the missing tripwire. The declared range is `openai>=1.0.0,<3` at `requirements.txt:5`.
  - **Done means:** startup compares each installed distribution version against the range declared in `requirements.txt` and refuses to start with a named error listing every violated range; a test asserts the refusal for an out-of-range install and the pass for the current one.

## Filed Gen 72 — the vault checker cannot see the configuration audit log, and one REST call can move it out of the vault (measured 2026-12-01)

**Numbering (measured).** Read on branch `kb/gen72-reconcile` (cut from `origin/dev@c1d30960`): **C119 is the last filed entry in this file**. C120 is allocated only in code comments (`tools/workspace/inflight_journal.py:180`) and C121 is filed on branch `docs/security-truth`, not on `dev` — so these five are filed as C122-C126, after the C121 that has not merged yet, and the numbering stays unique when it does.

- **C122: `config_audit.jsonl` is absent from `agent/config/schema_manifest.json`, so the configuration audit log is an "unknown root file" to the drift checker and invisible to it.** **Open.**
  - **Label.** The manifest's `files` map is the whole set of vault-root files the checker knows; `config_audit.jsonl` is not in it (no occurrence of `config_audit` in `agent/config/schema_manifest.json`). `_check_unknown_root_files` (`agent/config/vault_drift.py:616-638`) walks `self.vault_root.iterdir()` (`:623`), keeps only `entry.is_file()` (`:624`), skips dotfiles and `*.bak`/`*.tmp` (`:630`) and logs everything else as `unknown_root_file` — with its own detail line "Unknown file '<name>' in vault root is not declared in the schema manifest; it will be ignored by the checker" (`:632-638`).
  - **The file being ignored.** `AUDIT_LOG_PATH = Path.home() / '.thoughtmachine' / 'config_audit.jsonl'` (`agent/config/audit.py:27`), written by `log_config_audit` (`agent/config/audit.py:97`), called from `agent/core/agent.py:55` (import) and `:207` (worker-side restart / hot-swap), `web_ui/backend/session_manager.py:22,166`, `web_ui/backend/bridge.py:141,2551`.
  - **Why it matters.** The record of who changed configuration sits outside the set of things the vault checker can see: not declared, therefore reported as unknown, therefore "ignored by the checker" in the checker's own words.
  - **Done means:** the manifest declares `config_audit.jsonl`, so a drift run reports it as declared rather than unknown; a test writes one audit record and asserts the checker no longer warns on that name.

- **C123: `report["repair"]["backups"]` undercounts rollback material.** **Open.**
  - **Label.** `_backup_file` (`thoughtmachine/vault_repair.py:930`) writes a fresh `<name>.bak-<ts>` sibling on every call (`:935`, uniquified through `_unique_path`), but records it in a dict keyed by the ORIGINAL path — `made[str(path)] = str(target)` (`:940`) — so a second backup of the same file overwrites the first entry and orphans the earlier sibling. The receipt is then built one line item per dict entry: `for orig, bak in sorted(made.items())` (`:1612-1617`), printed as "%d backups" (`:1818-1819`).
  - **Measured (mechanism, reproduced on `c1d30960`).** Calling `_backup_file` three times on one path leaves `settings.json.bak-<ts>`, `…-1`, `…-2` on disk and `len(made) == 1`: three rollback files, one receipt line. The live repair run this was filed against left 11 `*.bak-<ts>` files on disk and reported 1.
  - **Why it matters.** A receipt that miscounts its own backups is a receipt that lies about how recoverable a repair is — the operator sizes the rollback from that number, and the number is a dict-key count, not a file count.
  - **Done means:** the receipt lists one entry per backup file actually on disk (or `made` accumulates instead of overwriting), and a test asserts that 2 backups of one path produce 2 entries.

- **C124: every repair run creates `<vault>/.quarantine` even when nothing is quarantined, and the drift scan cannot see the directory it creates.** **Open.**
  - **Label.** `_resolve_quarantine_dir` (`thoughtmachine/vault_repair.py:880-891`) resolves the path at `:882-885` and creates it unconditionally — `q.mkdir(parents=True, exist_ok=True)` (`:886`) — then chmods it 0700 (`:887-890`). It is called on every mutating run, selection or not: `:1598` (selection path) and `:1605` (apply path), even when the selection touches no root file.
  - **Invisible.** `_check_unknown_root_files` keeps only files (`agent/config/vault_drift.py:624`) and skips dotfiles (`:630`), so `.quarantine` (`_DEFAULT_QUARANTINE_REL`, `thoughtmachine/vault_repair.py:120`) can never be reported: an empty or stale quarantine directory cannot drift, and nothing tells the operator it exists.
  - **Done means:** the directory is created lazily at the first quarantine move, and a drift run reports a pre-existing `.quarantine` (entry count, size) instead of silently ignoring it.

- **C125 (highest priority of these five): the only path that moves an unknown root file into quarantine is unreachable from the CLI but live over REST.** **Open.**
  - **Label.** `_quarantine_root_file` (`thoughtmachine/vault_repair.py:1420-1437`) is a bare `shutil.move(str(source), str(dest))` (`:1434`); its own docstring states the shape — "no rewrite, no sibling backup, nothing deleted" (`:1423-1424`). It has exactly one caller: `_apply_selected_fixes` (`:1475`), at `:1531-1533` (`if category == "extra_file": _quarantine_root_file(root, quarantine_dir, issue.get("file") or "")`).
  - **Reachable over REST.** `web_ui/backend/vault_repair_routes.py:114-116` calls `run_repair(root, apply=True, restore_seeds=False, yes=False, repair_ids=ids or None, categories=cats or None)`, with `categories` taken from the request body (`:35-36`, `:86`), and `unknown_root_file` is a first-class alias of the engine's `extra_file` (`thoughtmachine/vault_repair.py:1307`, documented at `:1576`).
  - **Not reachable from the CLI.** `main()` (`thoughtmachine/vault_repair.py:1755-1790`) declares only `--vault-root`, `--report-json`, `--dry-run`, `--apply`, `--quarantine-dir`, `--restore-seeds` and `--yes` (`:1766-1779`), and calls `run_repair` with no selection (`:1786-1788`). There is no `--categories` and no `--repair-ids`, so the CLI cannot construct a selection and can never reach `_apply_selected_fixes`.
  - **What that means together with C122.** `config_audit.jsonl` IS an unknown root file, so a single authenticated POST `{"categories": ["unknown_root_file"]}` moves the configuration audit log out of the vault with no sibling backup — a control destroying the evidence it exists to protect. The doctor's own recommended command is safe only because the flag it would need does not exist.
  - **Done means:** the quarantine move takes a sibling backup first (the `_backup_file` shape) or refuses a deny-listed name that includes `config_audit.jsonl`; REST and CLI expose the same selection surface under the same guard; a test asserts the audit log's bytes survive a `categories: ["unknown_root_file"]` repair.

- **C126: the preflight cannot distinguish a live instance from a stale listener.** **Open.**
  - **Label.** `_check_port` (`thoughtmachine/doctor.py:139-143`) reports `Port 8000 free` as FAIL with the fix "free port 8000 (stop the process using it)" (`:143`) whenever `_port_free` (`:80-89`) cannot bind `127.0.0.1:8000` (`:84`). The probe answers one bit — bind or not — and never names the holder: no pid, no command line, no LISTEN-vs-established. Backend port comes from `TM_BACKEND_PORT`, default 8000 (`:228`); the launcher runs the table with `python3 -m thoughtmachine.doctor || true` (`start_thoughtmachine.sh:475`).
  - **Measured cost.** Following that prescription (`lsof -ti:8000 | xargs -r kill`) killed the running backend and the operator's browser: `lsof -ti:PORT` lists every process holding the port, client as well as listener. A preflight that cannot tell "leaked listener" from "the instance the operator is using" issues an instruction that destroys work.
  - **Done means:** the check prints the pid and full command line of every holder of the port (and whether each is the listener), and names which case it is — leaked process vs the instance being deliberately used — before prescribing anything.

- **C127: `git_write(operation="restore_path")` accepts `ref` and restores from HEAD instead, silently.** **Open.**
  - **Label.** `_git_restore_path` (`tools/git_write_tool.py:791`) takes its revision from exactly one place — `rev = self.commit or "HEAD"` (`:810`) — and `commit` defaults to `"HEAD"` (`tools/git_info_tool.py:520-524`), so "the caller passed HEAD" and "the caller passed nothing" are the same call.
  - **The field a caller reaches for.** `ref` is defined once, on `GitReadTool` (`tools/git_info_tool.py:584-590`), and inherited by `GitWriteTool(GitReadTool)` (`tools/git_write_tool.py:102`), so it is on the write schema; its description scopes it to "rev_parse (default HEAD); also scopes log, reflog, blame and show_file(source='committed')" — restore_path is not named there, though `commit`'s description does name it (`tools/git_info_tool.py:522-523`). An AST census of `tools/git_write_tool.py` (1530 lines) finds **zero** reads of `self.ref`: on the write surface the field is accepted and read by nothing.
  - **Measured.** `restore_path(file_path=…, ref="<requested revision>")` returned `Restored 1 path(s) from 'HEAD' (<sha>)` and wrote HEAD's bytes — the requested revision was discarded and the call reported success.
  - **Contrast inside the same toolset.** `log` refuses ambiguous revision input outright ("Error: log takes ONE revision selector; got … Pass only one of branch/ref/commit.", `tools/git_info_tool.py:1994-2010`), and the only other per-parameter refusal on the write surface is `push` rejecting `force=True` (`tools/git_write_tool.py:1265-1269`): nothing refuses a parameter an operation cannot honour.
  - **Untested.** The verb is exercised only by `tests/test_git_tool_verbs.py`, and every call there passes `commit=` (`:937`, `:1074`); no test passes `ref=` (`test_restore_path_refuses_unresolvable_rev`, `:972`).
  - **Done means:** `restore_path` honours `ref` (with `commit` as the documented alias) or refuses `ref` when it cannot, refuses conflicting `ref`/`commit` the way `log` does, and a test asserts `ref="<older sha>"` restores that revision's bytes rather than HEAD's.

(C122-C127 are in PR #536; numbering continues at C128 so the merge does not renumber anything.)
- **C128: a paused session's tab can display `pausing` for ever — the pause never settles.** **Open.**
  - **Label.** `TabBar.jsx:19-32` maps `PAUSING` to CSS class `pausing` (yellow, `#f1c40f`; `.paused` is `#f39c12`). `useStore.js:236` `setTabRunningState` is a blind merge with no guard and no timeout, and it is written only from `state_changed` frames (`App.jsx:566-567`, `SessionTab.jsx:351`); no HTTP response ever writes `tabRunningStates` (`QueryBar.jsx:367-369` sends `pause_session` with no optimistic state). So the tab leaves `pausing` only when a later frame arrives.
  - **The adjacent bug is fixed; this one is not.** `1537ff80` stopped the `session_stop` broadcast from clobbering `PAUSED` with `IDLE` (three sites, `bridge.py` pre-fix `:3903-3927`, `:3929-3933`, `:4011-4016`). That removes a *false idle*. It does not help a session that never reaches the settle point at `agent/controller/__init__.py:915-916` — which is what a permanently yellow tab is evidence of.
  - **Measured cost.** Reported by the operator on a live paused session: the tab stayed yellow while the session was paused.
  - **Done means:** a session that accepts a pause reaches `PAUSED` within a bounded time, or the UI shows a bounded `stopping` state with a reason instead of an unbounded `pausing`; and a frontend test asserts the tab leaves `pausing` when a `PAUSED` frame arrives (no frontend test asserts tab colour today).

- **C129: ephemeral container ownership is decided by the NAME alone, while adoption elsewhere decides by label.** **Open.**
  - **Label.** `infra/container_manager.py:4387-4388` (docstring of `list_containers`): ephemeral rows are visible only to the session that owns the container name, and "the NAME is the sole ownership vector (the worker label is never consulted)". The name shape is `agent-exec-ephemeral-{ws}-{session_tag}-{env}`; a non-matching name is dropped from the listing (fail-closed to hidden, `:4396-4401`).
  - **The inconsistency.** Adoption paths already verify the `thoughtmachine.workspace_id` label (C116), and `thoughtmachine.container_type` exists (`agent/config/defaults.py:147-149`). So the product trusts a label for one ownership decision and a string for another.
  - **Severity today.** Visibility only — nothing kills, adopts or re-workspaces off the name match, and the failure direction is hiding, not exposure.
  - **Done means:** the ownership decision for ephemeral rows consults the label, states what it does when the label and the name disagree, and a test covers the disagreeing case.

- **C130: `container.unattributed_death` reaches the ledger and the log and is rendered nowhere — the alarm is durable but invisible.** **Open.**
  - **Label.** `infra/container_manager.py:5879` `_alarm_unattributed_death` emits ONE WARNING plus ONE `container.unattributed_death` control-ledger row (event name `:5874`) for every exited container whose death no record can carry (`:6011` no record label, `:6029` `RecordNotFound`). `control_event` has **zero** consumers in `web_ui/frontend/src` (measured: 0 matches), so no UI surface ever reads that row.
  - **The gap.** The write side is complete and tested; the read side does not exist. The operator learns of an unattributed death only by grepping the log, which is exactly the surface the ledger row was added to outlive.
  - **Severity.** Durable but invisible — the record survives restarts and is never shown. Visibility only: nothing kills, adopts or re-workspaces off it.
  - **Done means:** a real consumer of `control_event` frames (the first consumer of the #531 frame contract) renders a "Warning: Unattributed Container Death" banner from those frames, a test asserts the banner appears on the frame, and the banner carries a dismiss control that does not silence the ledger row.

- **C131: every git VERB silently drops the revision arguments it was not coded to read, and the refusal idiom that fixes this was written once for `blame` and never generalised.** **Open.**
  - **Label.** Measured 2026-12-01 on dev@35cd352. A census of both tool modules (`tools/git_info_tool.py`, `tools/git_write_tool.py`) resolved 40 declared input fields and found ZERO that are never read — every field is read by at least one verb. So "declared but unread" is the wrong axis and a field-level census finds nothing. The defect is the (verb × field) cell: `_git_diff` (git_info_tool.py:1831-1845) consults only `name_only`, `commit1`, `commit2`, `file_path`, and `_git_show` (2189-2328) consults only `line_start`, `line_end`, `file_path`, `format`, `commit`. `self.ref`, `self.treeish`, `self.a`, `self.b` are read elsewhere (`ref` by log/blame/rev_parse/reflog/show_file_committed; `a`/`b` by `_git_merge_base` at 2556-2562) and are silently dropped by show/diff; `_git_restore_path` takes `rev = self.commit or "HEAD"` (git_write_tool.py:810) and never reads `ref`.
  - Two live instances measured the same morning. `diff(a="origin/dev", b="HEAD", name_only=True)` returned `changed_paths: 0 / complete: true` — a plausible zero, no error, no warning — while the same comparison written as `commit1=`/`commit2=` returned the correct 3 paths. `show(ref=<sha>, file_path=...)` likewise returned HEAD's bytes. Both are indistinguishable from a correct answer, which is what makes them dangerous: an audit that cites `show(ref=…)` cites HEAD and says nothing.
  - Precedent that proves this is a class, not a bug: the `blame` docstring at 2337-2343 records `ref` "used to be accepted here and IGNORED", fixed to travel as its own argv element; `tests/test_git_tool_verbs.py:616` pins it, and the refusal idiom there is `assert argv == []` (708-719, 731-753) naming an "unhonourable" argument. Every subsequent instrument repair has been per-verb and has not touched the neighbours.
  - **Done means:** each verb declares its accepted fields as a table in code; a field outside that set is REFUSED, naming the verb and the field and the spelling that works (`show` wants `commit`, `diff` wants `commit1`/`commit2`, `restore_path` wants `commit`); never silently defaulted. Refusal leaves `argv == []` (the established idiom) so nothing reaches git. `restore_path` either honours `ref` as a documented alias or refuses it — not both. A test per (verb, field) pair asserts the refusal, and a guard test asserts the accepted-fields table covers every declared field exactly once, so the matrix cannot drift silently.

- **C132: a message typed while a turn is in flight is delivered a full turn late, and its arrival silently cancels a pause.**  **Open.**
  - **Label (measured 2026-12-01, dev@35cd352; `agent/controller/__init__.py` is 949 lines).** `web_ui/frontend/src/components/QueryBar.jsx:450` makes the composer always writable and `:467` disables Run only when `isConnecting`, or when the box is empty AND the session is idle — `isRunning` does not appear in that expression — so a mid-turn submit is accepted. `web_ui/backend/bridge.py:2077-2078` gates on `is_running` and calls `AgentController.continue_session`, which at `:404` calls `self.resume()` and at `:405` puts the payload on `self.query_queue`. The only consumer of that queue is the turn loop: `:847 query, images = _split_queue_payload(self.query_queue.get(timeout=1.0))` and `:882 for event in local_agent.process_query(query, images=images)`. Nothing reads the queue between `:865` and `:909`, so the typed text reaches the model only after the current turn ends — minutes later, invisible to the turn that was running when it was typed, which is indistinguishable from being ignored.
  - **The mechanism for this was scaffolded and never wired.** `agent/core/agent.py:634` (re-created at `:1091`) builds `self._next_query_queue = queue.Queue()`, and the two methods that would serve it are `pass` stubs: `_wait_for_next_query` (`agent/core/agent.py:2678`) and `submit_next_query` (`:2686`); a repo-wide grep finds no put and no get on that queue. Meanwhile the Tier-1 addendum drain IS shipped and does deliver mid-stream — `agent/core/agent.py:688 AddendumQueue`, drained at `:736-751`, fired on every stream event at `:1964-1969`, pinned by `tests/test_addendum_drain.py` — but it carries addendum and config payloads only, never typed text. The two queues are disjoint, so the fix belongs at the controller boundary: either route the typed text into `agent._addendum_queue`, or implement `submit_next_query`.
  - **Independent defect in the same path, do not fold into the fix.** `continue_session` calls `self.resume()` unconditionally (`:404`): `:615` clears `pause_event`, `:621-623` calls `agent.leave_reading_mode('pause')` (releasing the pause-owned tool allow-list), and `:657-658` flips PAUSING/PAUSED to RUNNING. A queued follow-up therefore silently un-pauses a paused agent and restores full tool access. An operator's pause does not survive a message sent while paused; that needs its own ruling and its own test.
  - **Silent-discard paths, where the text is gone with no per-query log and no UI event.** `:821-822` (the `agent is None` branch: a bare `continue`, zero log calls, zero events); `:858-861` (a `[STOP]` sentinel strands every item queued behind it); `:924-926` (`if not self._keep_alive: break` abandons the queue); `:910-114` (`reset()` drains with `get_nowait()`). Name these rather than claiming the queue is reliable.
  - **Done means:** text typed during a turn is either delivered into the running turn at the next stream boundary via the existing Tier-1 drain, or visibly queued in the UI as "sent — delivered after this turn" with its delivery named in the transcript. No path discards a user query without both a log line and a UI event. `continue_session` no longer clears a pause as a side effect of queuing, pinned by a test that asserts pause survives a queued query. And a test asserts that a query placed while `_processing_query` is true is still in the queue after the turn's `finally` — i.e. the absence of loss is proven by a counter, not by a raise nobody catches.

- **C133: no single test asserts that the displayed permission pill, the gate's enforced state and the advertised tool schema agree.** **Open.**
  - **Label.** Claim-driven development is a lens: only claims a test is pointed at are proven, and no test mounts the UI, so "the pill says X" and "the gate does X" are proven separately and never jointly. **Done means:** one test mounts the pill and asserts pill == gate decision == advertised schema for the same (session, tool).
  - **Closest existing home:** `docs/GUARANTEES.md` (the claim bands). The gap is that none of its claims is cross-layer.

- **C134: parent<->worker mailbox, with Sleep and Join as first-class tools.** **Open.**
  - **Label.** `spawn` returns a `job_id`; the parent sleeps, the worker writes to a per-session mailbox (JSONL ledger), the parent wakes and reads it. Answer this before building the ledger: a detached worker's `Respond` has no catcher — decide the delivery rule first.
  - **Closest existing home:** `project/operator_observations.md:1193,1196` (sleep tool and async container runs are one strand; "a sleep tool is the primitive"), `personal/parking_lot.md` section F-B (workspace mailboxes, POST-V3, no design). Note `project/working_agreements.md:336` forbids using the current async worker pattern (`submit_query` + `job_status`) as a workaround.

- **C135: contextual pause/wake semantics, and per-instance Pause/Kill in a worker panel.** **Open.**
  - **Label.** If the parent is blocking, Pause must propagate to the parent; if the parent is sleeping, the button should read "Wake Up"; per-instance Pause/Kill belongs on the instance, not on the template.
  - **Closest existing home:** `project/open_items_register.md` section 4 ("Worker panels / async join -> V3 vision thread 6 territory; worker timeout + output-loss explicitly parking lot, owner to assign").

- **C136: the worker UI must split TEMPLATE view from INSTANCE view (pids, start times), backed by a durable process ledger.** **Open.**
  - **Label.** The template half answers "what kind of worker is this"; the instance half answers "which process is running it, since when, under which pid". Without the ledger the instance view has nothing truthful to render.
  - **Closest existing home:** `docs/ONBOARDING.md:73` row D5 and `docs/evidence/process-truth-2026-11-26.md:122` ("D5. A durable process ledger"). D5 is the docs-side question; this item is the UI half on top of it. `project/v3_roadmap.md` "W12 — Worker Instances" owns the backlog slot.

- **C137: workspace rename is blocked because the workspace name IS the folder path.** **Open.**
  - **Label.** Fix: `.thoughtmachine/workspace.json` carrying `display_name` separate from the on-disk directory. Measured 2026-12-02: `workspace.json` has 0 grep hits across the knowledge base and docs, so this is genuinely new.
  - **Closest existing home:** none.

- **C138: network permission must become per-endpoint vocabulary (`network:github`, `network:pypi`), not one coarse `network` key.** **Open.**
  - **Label.** Composition takes the most restrictive bin per vocabulary item; and monotonicity is dead — write is not "weaker" than outbound, and `git:commit` is not "stronger" than `git:write`.
  - **Closest existing home:** `project/design_permission_bins_shape.md` (Pass 2b "Shape A", vocabulary x bin, deny<ask<allow meet) designs the shape; this item is the network-vocabulary split plus retirement of the monotonic ladder.

- **C139: shutdown should kill the process GROUP, not just the listener.** **Open.**
  - **Label.** After Ctrl+C a uvicorn or worker child can keep port 8000 bound; the launcher currently frees the port by killing stale listeners (`docs/installation_guide.md:111,144,149,159`), which masks a SIGTERM that never reached the tree. Verify-and-extend: (a) confirm whether the launcher signals the process group or only the listener, (b) if only the listener, make `terminate_all` reap the group.
  - **Closest existing home:** `docs/installation_guide.md:149,159`.

- **C140: one runaway script in one workspace can still take the whole backend down.** **Open.**
  - **Label.** `run_s1_pml.py` in the EE workspace at ~745% CPU drove the host to ~99% swap and earlyoom killed the backend. Decide the containment question — per-workspace CPU/memory caps inside TM (TM's own containers use only ~195MB each), versus declaring the RAM limit a host responsibility and documenting it.
  - **Closest existing home:** `personal/bugs_and_fixes.md:1858` (the 2026-11-25 earlyoom post-mortem and its still-open threshold follow-up).

- **C141: one reply is three different strings — the Respond content, the raw assistant body the transcript keeps, and the worker-panel copy cut at 1000 characters.** **Open.**
  - **Label.** Two emit sites produce `agent_responded` with different content sources: the Respond branch uses `respond_result['content']` (`agent/core/agent.py:2407`), while the no-tool-calls branch emits the raw assistant `content` variable (`agent/core/agent.py:2486`). The transcript is written by `turn_transaction.commit()` (`agent/core/agent.py:2471-2472`, guarded by `has_assistant_message`, `agent/core/turn_transaction.py:171`), which persists the raw assistant body — the tool-call envelope — not the unwrapped reply. The worker panel is a third string: `WorkerBusAdapter.forward_agent_event` re-publishes the event as `worker_message` with `"content": str(content)[:1000]` (`tools/workspace/worker_thread.py:625-626`), reason truncated at 2000, silently, with no flag that truncation happened.
  - **The renderer repairs the shape.** `unwrapToolCallEnvelope` (`web_ui/frontend/src/components/chat/MessageBubble.jsx:461`, called by `finalCardText` at `:489`) exists only to turn a raw `{"name":…,"arguments":{"content":…}}` envelope back into printable text. It matches one exact shape — exactly two keys, string `name`, object `arguments` with a non-empty string `content` — so any other envelope shape renders as raw JSON in a chat bubble. The adapter above it takes `content: resp.content || ''` and derives `is_final` from `response_type` (`web_ui/frontend/src/components/chat/adaptWorkerEvent.js:252-258`), so shape is decided by the producer, not the reader.
  - **Why it matters.** An envelope reaching a bubble is a producer-side shape error being papered over by a JSON sniff in the renderer; a reply over 1000 characters is complete in the chat panel and quietly incomplete in the worker panel, which is exactly where an operator looks to see what a worker said.
  - **Closest existing home:** `agent/core/agent.py` `_run_tool_loop` end-of-turn emit sites; the worker-panel truncation is C105-adjacent worker-panel rendering work.
  - **Done means:** one published shape carries the full respond content (truncation, if any, is flagged and lossless on scroll), the transcript stores the same text the operator saw, and a test asserts a >1000-character reply is byte-identical across the chat panel, the worker panel and a reloaded session.

- **C142: an agent-created container is only attributable if each call site remembers to write the workspace label, and its lifecycle class is inferred from a fallback that calls itself fail-closed.** **Open.**
  - **Label.** `record_creation` (`thoughtmachine/container_record/hook.py:247`) injects exactly two keys into the caller's `labels` dict — `record_label(record.id)` and `CREATED_BY_LABEL` (`:313-317`). `WORKSPACE_ID_LABEL` is not record-owned, so attribution depends on the creating call site remembering it (e.g. `infra/container_registry.py:697-703`).
  - **The delete path requires what the create path does not guarantee.** `_workspace_ownership_refusal` (`tools/container_control.py:1031`) returns `"cannot verify container ownership: container carries no workspace label"` (`:1057-1059`) when the label is absent, and it is checked before the lifecycle refusals (`:1096-1104`). The comment there calls the asymmetry deliberate — the read path warns and proceeds, delete fails closed — which is right for delete and wrong as the only enforcement point for a label nothing writes.
  - **The class is inferred, not declared.** `manager.class_of(container)` (`tools/container_control.py:1107`) delegates to `ContainerManager.class_of` (`infra/container_manager.py:4882`) → `_container_lifecycle_class` (`:5957`) → `lifecycle_class_from_labels` (`thoughtmachine/container_record/api.py:62`), whose final statement is `return LIFECYCLE_PERSISTENT` (`:99`); its own docstring says a record-less container is persistent even when `thoughtmachine.container_type` says `free_use`. `DeleteContainerTool` then refuses it as persistent (`tools/container_control.py:1119-1128`), operator-only.
  - **Neither refusal offers a remedy, and there is no way to fix the class.** No adopt or re-classify path exists (`adopt_` grep hits only `job_registry`/`inflight_journal`, unrelated), and the UI exposes no lifetime control at all — `web_ui/frontend/src/components/ConfigPanel.jsx:1594-1612` is a boolean session permission, "Allow container operations."
  - **Measured.** A lifecycle probe container was stopped by the lifecycle manager and logged as such — `logs/backend_startup.20261202T042405Z.log:130926`, `container stopped container_id=audit-lifecycle-probe` — while the classification of such a container remains unobservable to the operator: nothing in the UI states a container's class, so "persistent" arriving by fallback and "persistent" by record are indistinguishable.
  - **Closest existing home:** `thoughtmachine/container_record/hook.py` (the record-owned label set) and C116 (label-based adoption ownership).
  - **Done means:** the record-creation hook writes the workspace label itself, so every container created through the record path is attributable by construction; the class refusal paths name the remedy; and a test creates a container through `record_creation` and asserts both the ownership check and `class_of` resolve without the persistent fallback.

- **C143: the JSON-escape bleed the Respond fix closes is still live in every other tool-call card — a string-typed `arguments`, a quoted Python repr or a literal `None` renders as an escaped envelope.** **Open — deferred to the State-Machine phase.**
  - **Label.** This is D1b in `docs/respond-render-audit.md` (section 5). Root cause `web_ui/backend/bridge.py:2856` `args_obj = args_str` (twinned at `session_manager.py:735`): when the provider's `arguments` string does not parse, the raw **string** is placed into the envelope, and `message_display.py:26` escapes it a second time. The victim is `ToolCallContent` (`web_ui/frontend/src/components/chat/MessageBubble.jsx:84-122`), which does `JSON.parse(content)` at `:88`, leaving `args` a string, and prints `JSON.stringify(args, null, 2)` at `:98` — the inner JSON with `\n`, `\"` and `\u2014` visible as literal escape text. The `MAX_LINES = 5` cap (`:85`, `:100-105`) truncates the visible damage to five lines, and the `truncated` flag set at `:102` is never read. The file's own comment (`:124-140`) documents exactly this ("`arguments` can reach the client as a *string containing an encoded JSON document*"), and `parseToolArguments` (`:147-161`, depth 2) is the decoder written to fix it — but its only call site is `:201`, inside `RespondToolCallContent`, so every non-Respond tool goes through `ToolCallContent`, which never decodes.
  - **Why it matters.** It is the same decode-and-render defect the Respond fix closes, generalised past Respond: the class of bug is "the renderer was handed an encoded document", and only one of the two renderers was taught to decode. Deferred to the State-Machine phase because the remedy is not a second call to `parseToolArguments` — the decoder has to be wired into the ordinary tool-card path, and the dead `truncated` flag has to be given a reader or removed.
  - **Closest existing home:** `parseToolArguments` (`web_ui/frontend/src/components/chat/MessageBubble.jsx:147-161`) and its single call site `:201`; the Respond decode fix's tests are `web_ui/frontend/src/components/chat/__tests__/MessageBubble.respond.test.jsx`.
  - **Done means:** every tool-call card renders a string-typed `arguments` as the decoded document (or as an explicit "cannot decode" state), with no literal `\n`, `\"` or `\u2014` in the card; the `truncated` flag is either read or removed; and a test asserts the same string-typed payload renders identically in a Respond card and in a non-Respond card.

- **C144: a pause notice is neither routed nor de-duplicated, so one pause can produce up to three rows in three severities, and the row that explains it is silently dropped when no bridge is live.** **Open — deferred to the State-Machine phase.**
  - **Label.** This is D3 in `docs/respond-render-audit.md` (section 6). Three encodings coexist: `SYSTEM_NOTIFICATION_PREFIX = '[SYSTEM NOTIFICATION]'` (`agent/core/message.py:17`) and `SYSTEM_NOTICE_PREFIX = '[System Notice:'` (`:22`), with the factory `make_system_notice` (`:48`) bypassed by hand-written literals — including the config-updated notice at `agent/core/agent.py:953-955`. Those literals set `is_system_notification=True` but no `kind`, so the only predicate that unifies both families is `is_system_notice_text` (`message.py:66-68`) and severity cannot be derived from `kind`; that is why a neutral "Worker status: paused" is styled as an error.
  - **Not routed.** `_notify_permissions_changed` (`web_ui/backend/session_routes.py:497-541`) builds the text at `:500-506`, resolves `_live_bridges(session_id)` and calls `bridge.inject_system_notice` at `:535`; `web_ui/backend/bridge.py:3573-3614` shows the no-live-session path, where `:3596-3599` logs and `return False`. There is no queue, no replay on resume and no fan-out to workers, so a paused session silently loses the notice.
  - **Not de-duplicated.** One pause produced three rows: the Respond payloads written at `tools/workspace/worker_thread.py:4867-4870` ("Worker stopped by user") and `:4905-4908` ("Worker paused by user") render as dashed, low-contrast "worker paused" text, while the main-side status row renders as an error — two producers, no de-duplication, severity keyed off the producer rather than the event.
  - **Why it matters.** The operator's single act reads as three events in three styles, so severity is decoration rather than information; and the version that goes missing is the one with no live bridge — precisely the paused session the notice was written for.
  - **Closest existing home:** `agent/core/message.py` (the two prefixes and `make_system_notice`); `docs/respond-render-audit.md` section 6 is the full finding (three encodings, two transports, no inbound worker path).
  - **Done means:** one notice per event, produced once, with severity derived from the event and not the producer; a delivery contract that either reaches the session or is queued for replay on resume (never `return False` with only a log line); and a test asserting one pause produces exactly one row.

- **C145: the container budget is a fixed per-workspace slot count that one session can consume alone, and the only way out of it is to run code inside another session's container.** **Open.**
  - **Label.** Measured 2026-12-06 in this workspace: the daemon held 7 `agent-executor` containers, 6 of them running, and 5 of those 6 were created by ONE session (`thoughtmachine.created_by: agent:session:03ee2b77-…` — `pause-control`, `pause-control-work`, `pause-ctx`, `audit-probe`, `census2`), the sixth by a second session (`prompt-recon`, `745bd7d3-…`), the seventh exited but still present (`hygiene-guard-verify`). At 6/6 the container tool refused to create another, the refusal named neither the holders nor a remedy, and the only path that kept a worker running was `ContainerExecTool` against `census2` — a container created by a session that is not the caller's. That reuse is reported as `envelope_status: "within"`: the envelope is proven against the WORKSPACE policy, so exec'ing into another session's container is compliant, and two sessions' processes, `/tmp`, environment and writable files share one container.
  - **Why it matters.** Two defects hide behind one number: (a) exhaustion is unattributable and unrecoverable from the agent side — no per-session quota, no caller named in the refusal, no exit path, so one long-lived or leaky session starves every other session in the workspace; (b) the isolation boundary is the workspace, not the session, so the workaround for (a) crosses session lines silently and no field distinguishes "my container" from "someone else's".
  - **Closest existing home:** C142 (container attribution and the fallback lifecycle class) is the delete/adopt half of the same ownership question. A plausible leak source is `_drop_container` (`infra/container_manager.py:5119`), whose docstring is "remove all registry entries": the timeout path kills the container and then drops only the registry entry (`:2757-2760`), and the stop path does the same (`:3805-3810`), so the container is never `remove()`d — consistent with the exited `hygiene-guard-verify` above. Whether an exited container still consumes a slot is UNMEASURED: 6 running and 6/6 coincide on this snapshot.
  - **Done means:** the budget is per-session (or the refusal names the owning sessions and the count), a creator can reap its own exited containers, and a payload that execs into another session's container says so instead of reporting `within`.
