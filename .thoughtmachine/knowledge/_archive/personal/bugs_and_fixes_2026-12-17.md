## Gen 68 session-2 (2026-11-28) — MACHINERY: the pytest reporter can be killed by a test, and the count becomes unmeasurable

- id: 4e409494-9f5b-4ff5-b74f-c39a3492b850 | evidence: MEASURED

`pytest tests/` can lose its summary line on any branch. Measured on `fix/pause-respond-exempt` (base local dev `52a1fc13`): 2635 passed / 61 skipped streamed under `-v`, then the run died in the reporting path at `_pytest/_io/terminalwriter.py:37 should_do_markup -> os.environ.get("PY_COLORS")`, tripping the hermetic-IO trap in `tests/test_container_record_snapshot.py::test_snapshot_performs_no_io` (`_boom` at that file's `:197`).

Why it outranks a flake: the reporter dies while writing THAT node's result line, so `FAILED` is never written; `grep -c FAILED` returns 0 and "0 failed" is a lie — the count is *unmeasurable* and every other failure in the directory hides behind it (same class as a skip reading as a pass). The node is green in isolation (28/28 module) ⇒ order-dependent pollution, not a broken test.

Both fixes verified: `PY_COLORS=0 NO_COLOR=1 TERM=dumb` before pytest ⇒ reporter survives (dots past the node, no traceback, no INTERNALERROR) — use always. And the trap patches `type(os.environ).__getitem__` AND `.get`, which pytest 9.2.0 calls unconditionally, so the read still happens (returns instead of raising) — hazard latent for any later node.

Second constraint: `tests/` needs ~650 s (46% in 300 s) vs an ~480 s turn cut, so one worker call cannot verify it. Shard, or scope to blast radius: `grep -rln 'execute_tool_calls\|ToolExecutor' tests/` = 46 files = 682 tests = 66 s — prefer blast radius for a diff.

## 2026-11-29 — ### 2026-11-29 · every Windows CI job was red from one phant...

- id: 607f01b0-95b1-4051-b14e-3d7be770e52c | evidence: MEASURED

**2026-11-29 · every Windows CI job was red from one phantom dependency (lxml)** — Symptom: all three Windows jobs fail in the dependency step on every PR with an MSVC traceback — `fatal error C1083: Cannot open include file: 'libxml/xmlversion.h'`, `Could not find function xmlXPathInit in library libxml2`, `ERROR: Failed to build wheel for lxml` / `failed-wheel-build-for-install`. Jobs: `platform-matrix.yml` → `windows-import-smoke` (:346), `windows-thin-pytest` (:382); `cross-platform-smoke.yml` → `windows-smoke` (:123). Both pin Python 3.14 for Windows (`PYTHON_VERSION: "3.14"` platform-matrix.yml:61, `python-version: '3.14'` cross-platform-smoke.yml:212); pip has no cp314 win_amd64 wheel for lxml, so it builds the sdist without libxml2 headers.

Root cause is not the compiler: **nothing in the repo imports lxml** — `grep -rn 'import lxml\|from lxml' --include=*.py .` → 0 hits; with a `PYTHONPATH` shim raising ImportError on `import lxml` (proved live: exits 1 with our message), `import web_ui.backend.server` still exits 0. `beautifulsoup4>=4.12.0` is equally unconsumed, deliberately left alone (single-purpose change).

Fix: one deleted line, `requirements.txt` 26 → 25, branch `fix/drop-unused-lxml`, commit `0fad81c1`, baseline `origin/dev` `23ff09a6`. Rejected: re-pinning Windows to 3.13 deletes the "3.14 is supported" claim the matrix exists to test; `--only-binary=:all:` only makes the compile crash clearer and stays red. Unverified leg: no Windows runner reachable (`network:banned`), so the pip resolution is read from the CI log and confirmed by the next run of those jobs.

## 2026-11-30 — ### 2026-11-30 · #517 pause-wind-down RED after dev merge = ...

- id: daa2fa14-b847-474e-b181-36c5f8ceb6f1 | evidence: MEASURED

**Symptom.** `tests/test_pause_winddown_delivers.py` (2 tests) passes on plain #517 (`5b153519`) but fails on the same branch after GitHub's `update-branch` merged dev (`3cdaa480`): 0 `agent_responded`, 0 `stopped`, 0 `error` — the turn ends with **no terminal event at all**. Red on CI Python 3.12/3.14/macOS, green Windows; reproduced locally by the operator on the exact merged tree (`EXIT=1`).

**Root cause (static, exact).** dev's #509 added `should_pause_stream()` — `agent/core/agent.py:712-729`, `return self._pause_epoch != self._turn_pause_epoch` — with no wind-down exemption, capturing the baseline once per QUERY (`_turn_pause_epoch = _pause_epoch`, agent.py:1706). `enter_reading_mode()` bumps `_pause_epoch` (agent.py:1464). The wind-down gate (#517, agent.py:2339-2353) grants one extra turn *because* that pause was armed, so turn 1 starts with `_pause_epoch != _turn_pause_epoch` ⇒ the first stream-loop iteration (`compose_demand(stop=should_halt(), paused=should_pause_stream())`, agent.py:1935-1946) breaks with `paused_midstream=True` ⇒ `_finalize_paused_stream()` (agent.py:2473-2509) yields `stream_paused` and returns. Non-terminal: #517's wind-down turn can never stream on merged dev. The two PRs contradict each other in design, not in line number.

Only two writers of `_turn_pause_epoch` (agent.py:644 `__init__`, :1706 query start) — no re-baseline path, so the cut is unavoidable, not a race.

**Fix shape.** Re-baseline `self._turn_pause_epoch = _pause_epoch` inside the wind-down grant (after `_pause_winddown_turns += 1`), so the pause that *earned* the turn cannot cut it while a NEW pause during it (fresh epoch bump) still cuts. Do not move the capture to per-turn: a pause pressed between turns would then run a whole further turn, regressing #509.

**FALSE LEAD (cost: most of a session).** `log('DEBUG', 'core.pause'|'core.agent', ...)` output does **not** appear in pytest's `--log-cli-level=DEBUG` capture; only plain `logging` loggers (`session.store`, `tools.mcp_manager`, `asyncio`) and INFO `agent.core.tool_executor` lines do. Concluding "PAUSE CHECKPOINT [2] never logged ⇒ nudge not buffered" was invalid — every `core.*` DEBUG line was equally absent, including ones that provably ran. **Instrument rule: a log's absence is evidence only after proving the logger is captured.** Reliable instruments: the event-type list in the assertion, and reading the writers of the latch/epoch counter.

**Verification (needs an execution channel).** `.venv/bin/python -m pytest tests/test_pause_winddown_delivers.py -q` on a branch off `3cdaa480`; mutant control = delete the re-baseline line ⇒ both tests red again.

## 2026-11-30 — ### 2026-11-30 (later) · #517 wind-down collision — **VERIFI...

- id: ea09fe29-a3bc-47bc-9689-280f725bf910 | evidence: MEASURED

**2026-11-30 (later) · #517 wind-down collision — VERIFIED on the operator's machine.** A/B receipt, same machine, same venv (Python 3.12.3), same command:

| tree | result |
|---|---|
| `3cdaa480` (merged, pre-fix) | `2 failed` — both tests, 0 terminals |
| `bc2c25f1` (branch `fix/pause-winddown-vs-stream-cut`) | **`3 passed, 25 warnings in 2.79s`** |

The only behavioural delta between those commits is `agent/core/agent.py:2355` (`self._turn_pause_epoch = self._pause_epoch`) plus its comment and two docstring corrections — so the original failing case re-executed through the channel that failed, and flipped green. Root named, not a rumour.

Lesson: **the winning instrument was the parent-commit A/B**, not a synthetic mutant. A mutant proves a *pin bites*; a parent-vs-child run on the reviewer's own machine proves the *diagnosis is the cause*. When the pre-fix tree is still available, run that first — one command, closes the loop without inventing a mutation.

## 2026-11-30 · Agent-plane tool defects observed in Gen 69/70 (git_read family)

- id: 0e956248-d602-4dc3-b4d0-defa2803e37f | evidence: TOLD

1. **`git_read show` with `file_path` returns the file's CONTENT at that commit** (10k tokens of `test_permission_routes.py` for a wanted "which files changed" check). To count/name files in a commit use `git_read log` (stat line, e.g. `1 file changed, 26 insertions(+), 6 deletions(-)`) or `git_read diff --name-only`. Documented behaviour I ignored, not a tool bug; recorded because the cost is silent and large.
2. **`git_read status` returns EMPTY output every call** (whole session, repeatedly, `execution_mode: containerized` and host; workers report the same). Substitute `git_read diff --name-only` (working-vs-index) + `git_read diff_cached --name-only` (index-vs-HEAD) — together they answer "is the tree clean". A read tool that silently returns nothing is the same disease as the stale permission pill: absence rendered as "nothing to report". Wants a ticket.
3. `git_read diff` ignores `commit1`/`commit2` unless `name_only` is set (worker observation, unverified) — use `show`/`log -p` for commit-to-commit patches.
4. `show_file` requires `path` (not `file_path`); error is `path is required`, no argument-name hint. Minor ergonomics.

**False-green note (related):** a container green is not a CI green when the difference is collection order — see `lessons_learned` 2026-11-30 for the reproduction recipe.

## 2026-12-02 — FINDING (Gen 73, dispatch 024/025, measured — not yet in DES...

- id: ccf8ba12-8b2f-4d37-aa69-03d0a4d48caa | evidence: MEASURED

FINDING (Gen 73, dispatch 024/025, measured — not yet in DESIGN_STATE_MACHINE.md §9; amendment queued): "supply the four missing compose_demand inputs" is a SEMANTICS decision, not a wiring task. Wiring `timeout=token_budget=turn_budget=` alongside stop/paused under `agent/core/turn_demand.py:78-103` at `agent/core/agent.py:1952` gives 8 failed / 499 passed in the 44-file caller-derived band; baseline of the same 8 node ids with the kwargs removed is 8 passed ⇒ 0 pre-existing, 8 caused. Instrumented probe (DEMANDPROBE, reverted) attributed each cut: 6x `('turn_budget',) BUDGET TERMINAL_WITH_REPORT`, 1x `('token_budget',) BUDGET TERMINAL_WITH_REPORT`, 1x `('timeout',) TIMER TERMINAL_WITH_RECEIPT`; stop/halt never fired. TWO root causes: (1) `critical_turn = max(max_turns-5, 1)` (state.py:434-439) makes `max_turns=2` already CRITICAL at turn 1, so a WARNING-grade signal is fed into a terminal demand; (2) the break site at `:1952-1963` inspects only `demand is Demand.STOP` and DISCARDS `disposition`, so 7 of 8 TERMINAL_WITH_REPORT turns ended as bare `{'type':'interrupted'}` with no report (`agent_responded` never emitted). Timeout-only: 8 failures -> 1, the survivor being `tests/test_worker_agent_transplant.py::TestTimeoutEnforcesRestrictions::test_timeout_enforces_restrictions`, whose docstring says "soft restriction (no hard stop)" and which asserts `get_allowed_tools() == ['Respond']` (fails at :394 `restriction_reason == 'turn'`, the turn no longer advancing). So the designed behaviour for a spent clock is ALREADY forced-Respond via `restrictions_active` + allowed-tools narrowing, NOT termination — compose_demand maps the same three signals to terminal STOPs. Fix direction (not approved): honour `disposition` at the break site — TERMINAL_WITH_REPORT should narrow tools to Respond and let the turn report, not return bare interrupted; only then is wiring the three inputs safe. Related gap: `kill=` has NO session-level predicate (only worker-scoped `WorkerThread.kill()`, worker_thread.py:3283), so it must not be wired until one is defined. Shipped instead: `tests/test_pause_input_wired.py` (commit b97a10b7) pinning `paused=`, previously unpinned — replacing it with `paused=False` reddened nothing, because `process_query` re-baselines `_turn_pause_epoch = _pause_epoch` at agent.py:1723, so no test ever saw paused=True. Pause's terminal event is `stream_paused` (resumable), never `interrupted`.

## TOOLING DEFECT (unfixed, reported 2026-11-21, Gen 73): StaleWorkerFence after a killed worker

- id: 5aaf5dae-b647-414a-83a6-520458ed3746 | evidence: MEASURED

Symptom, verbatim from `Worker(action="spawn")`:

```
error_type: StaleWorkerFence
Worker 'default' spawn query failed in process mode: StaleWorkerFence: worker runtime handle is stale:
the registry has recorded a newer epoch (session_id='03ee2b77-...', worker_name='default', instance_id=2,
expected epoch=5, observed epoch=204)
  tools/workspace/worker_runtime.py:1143  in _assert_current()
  tools/workspace/worker_runtime.py:1177  in dispatch_query()
```

Sequence: 1) `Worker(spawn)` runs a long pytest band -> 180 s dispatch window exceeded -> "got no reply within 180.0s (§4.4)", instance SURVIVES. 2) `Worker(action='query')` on it -> exceeded -> "stopped cooperatively (its containers were reclaimed)", `status: killed`. 3) Immediately `Worker(action='spawn')` -> the fence above; the spawn DID register (`instance_id: 2`, `spawned: true`) but its handle was built with `expected epoch=5` while the registry held `observed epoch=204`.

Reading: the epoch is read once at handle construction and never refreshed from the registry before dispatch, so after a kill the handle is permanently behind and every dispatch refuses. The `note` ("registered and can be retried via action='query'") suggests the intended recovery is query-not-spawn. Why the gap is so large (5 -> 204) is unexplained: `_assert_current()` compares equality of an integer that also increments on unrelated events, so the fence can fire for reasons other than staleness.

Impact: after one killed worker the only route to verification is a retry of the same call, so a single dispatch overrun can cost several turns — it lands on the "two instruments beat one" rule, the second instrument vanishing when most needed.

Status: NOT fixed. Owner should (a) refresh the epoch from the registry immediately before `dispatch_query`, or (b) compare a monotonic generation rather than an exact integer, and (c) name the recovery action in the message.

## RECOVERY for StaleWorkerFence (same session, measured)

- id: 1362067a-ec5a-4ab6-920f-62c933d14b57 | evidence: MEASURED

`Worker(action="spawn", force=True, ...)` clears it. Plain `spawn` and `query` keep refusing with `expected epoch=N, observed epoch=204`; `force=True` stops this session's instances and builds a fresh handle, and the next dispatch succeeded (80 tests, exit 0).

Rule after any killed worker: **do not retry plain spawn — retry with `force=True`.** Not knowing this cost 3 turns and a lost band run.

Secondary measurement: a ~2.5 min pytest band cannot be dispatched at all — requesting 110-118 s against a 180 s window, it overran twice and the worker was killed both times, losing its output entirely; a 5-file targeted run finished in 31 s. So split bands to under ~60 s of pytest per dispatch, or accept that a wide band must be run by the operator.

## FIXED 2026-12-02 (`0361fe6f`, branch `fix/worktree-isolation`): worktree_add silently ignored `branch`

- id: e27a98ae-b3ae-4d0c-9db7-9c2063361b82 | evidence: MEASURED

`GitWriteTool._git_worktree_add` (tools/git_write_tool.py) reads `self.base` and **never `self.branch`**: `branch=my-branch` produced a DETACHED worktree at HEAD and returned `Created worktree at '<path>' (base: HEAD)` — a success message that reads as confirmation.

Worst in a shared checkout: several agents and one operator share ONE directory, so `git checkout` in one moves HEAD under everyone; isolated `git worktree` dirs are the mitigation, and an add that hands back a different commit defeats it exactly when it is needed — quietly.

Fix: supplied branch validated → resolved through `refs/heads` → **refused if absent, before any `worktree add`** (nothing created, no fallback to HEAD); refused if already checked out elsewhere, naming the holder path; argv is `worktree add <rel> <branch>`, else `<base>`; **both paths read back what they created** with `git -C <rel> rev-parse HEAD`, so the message names the actual commit (`DETACHED at <sha>` without a branch).

Proof: 4 fake-git twins (no binary needed) pinning exact argv + message strings; the mutation re-introduces the bug and fails with `['worktree','add','wt','HEAD'] != ['worktree','add','wt','feat/target']`. The 4 real-git tests SKIP in the sandbox (no git binary, `host_bash` banned) — CI-only, and NOT the proof.

## SESSION LESSON: two agents, one worktree, one HEAD

- id: 7820cc51-95d3-45c5-92d7-91cee0de9f11 | evidence: INFERRED

Symptom: a worker reported `tests/test_halt_path_invariants.py` missing and `agent.py` with no `demand=` parameter, while my own git reads showed both present. Not a stale container, not an overlay bug — **the worktree switched branches mid-run** when the other agent checked out. Every "file not found" was true; it was the right path in a different commit.

Rule: one worktree per agent/session, created with `worktree_add` **plus an explicit `checkout`** (worktree_add bases on HEAD and, until `0361fe6f`, ignored the branch); a caller that cannot see its own branch tip should refuse to measure rather than reason from what it finds.

Also measured: the default worker sandbox has **no git binary and no network**, and `host_bash` can be banned by session grant, so real-git tests skip there. A skip is never a pass — pair every real-git test with a fake-git twin pinning argv and strings so the sandbox can execute the proof.

## 2026-12-02 — A worker's "edits applied" is a rumour until `git status` in the DESTINATION tree shows them (2nd occurrence, cost ~6 min + a revert)

- id: a7ef656b-2870-4459-8352-20cc2327487b | evidence: MEASURED

**Measured (2nd occurrence, ~6 min + a revert).** Dispatched a fence fix with an explicit absolute worktree path (`/workspace/.worktrees/stale-fence`). The worker reported "6 edits applied" plus a diff-like narrative, then soft-timed-out at confidence: low. The next worker, told to run the suite there, found the tree **pristine** — 0 occurrences of the new helper, original condition at :1141; verified two ways (container grep + host-side search + reading :1120-1165). `git_read status` on `/workspace` showed the edits in the **repo root**, on branch `fix/container-lifecycle-and-respond-render` — another agent's line.

**Root:** the worker wrote to whatever tree its tools defaulted to, not the one in the brief, despite a path naming the worktree. Same class as the earlier "file missing / parameter absent" report.

**Rule now in force:** after ANY worker claiming file edits, run `git_read status` in the intended worktree AND the repo root before trusting anything. Two calls, ~2 s, kills the class. A worker narrative is not evidence; a status line is.

**Remedy (reusable):** (1) hash-verified copy (`sha256sum` + `cmp`) from the contaminated tree into the correct worktree, (2) `git_write restore_path` on the contaminated one, (3) re-check status on both, (4) commit the draft on its own branch with a "WIP/PARKED — DO NOT MERGE" message naming what is unverified. Nothing lost, no foreign line contaminated, the draft diffable instead of pasted.

**Related tooling defect:** `git_read operation=diff` IGNORES `commit` and `commit1/commit2` — every variant returns `source: working-tree-vs-index`; a range prints "Nothing matched ... against A..B" while the trailer still says working-tree-vs-index. Never use `diff` to inspect a commit; use `show_file source=committed ref=<sha>` or ask for the filename list. It returned a *plausible* diff, so the error was invisible.

**Also measured:** `git_write push` is refused under this session's grant (`network:outbound` banned). Commits are mine; pushes are the operator's. Do not retry.

## 2026-12-02 — CORRECTION: `git_read diff` DOES honour commit ranges. My earlier entry was measuring a stale build.

- id: a1e420a8-aa86-4a6d-9940-8f6d9fa5a038 | evidence: MEASURED | supersedes: a7ef656b-2870-4459-8352-20cc2327487b

**Retracts the `diff` claim in the entry above**, measured on the *deployed* tool in a process not yet restarted onto #544. After the restart (`container_status.runtime_commit: 33bbc693`), two experiments in `.worktrees/fence-r2` (working tree CLEAN, so a working-tree diff must be empty):
- `diff(commit=…)` → **refused with a named remedy**: `Error: diff: does not honour commit (a comparison takes commit1=/commit2=); see the operation list for the arguments it takes. Nothing was run.` — #544's `_GIT_OPERATION_FIELDS` matrix doing its job.
- `diff(commit1=33bbc693, commit2=f5f07f71)` → **returned the real commit-to-commit patch.** Honoured. The queue item "add diff to the refuse-unhonoured-args table" was ALREADY DONE in #544; dispatching a worker for it would have re-implemented `_GIT_OPERATION_FIELDS` — the "re-wiring something that already exists" error flagged in DESIGN_STATE_MACHINE §9.5.

**The real defect is in the reporting:** on a commit-to-commit diff the trailing diagnostic still says `source: working-tree-vs-index`. Patch right, label wrong — for a charter whose law is "a measurement without a stated root is a rumour", a wrong root is a lie even when the payload is honest. Fix: the trailer must name the actual source (`commit1..commit2`), asserted by a test — nothing pins it today.

**Method note that caught this:** measure the same behaviour on both sides of a restart before filing a tool defect. A running process serves the code it imported, so "deployed build ≠ repo source" silently invalidated a defect report already written into KB and into an operator dispatch. Two instruments — check which artifact each is reading.

## 2026-12-02 — Addendum to the 2026-11-25 earlyoom post-mortem: we now know what ate the memory

- id: d97d9334-d61d-47af-bf7b-eac32fda1283 | evidence: TOLD

Cross-reference, not a restatement: post-mortem and journald evidence at `:1858` above ("SOLVED: the weird backend death was the machine's own earlyoom"). Only new material here.

- **Culprit.** A runaway `run_s1_pml.py` in the EE workspace, ~745% CPU, drove swap to ~99% and let earlyoom kill the backend.
- **The 26GB was legacy debt, not a live leak.** `docker prune` reclaimed ~26GB, but that image graveyard PREDATES the container-sweep fixes — legacy debt, not a still-growing leak.
- **Second, independent load source.** The poller storm (`pip list` every 5s) was fixed; its own contributor, not part of the solver story.
- **Recommendation.** Monthly `docker system prune` on the operator's cadence list instead of waiting for the next crash.
- **Sizing.** TM's containers sit at ~195MB each, so the RAM limit is a property of the HOST; TM's footprint will not fix it.

Whether TM should cap a single workspace's CPU/memory is tracked as C140 in `project/PRIORITIES.md`.

## 2026-12-03 — pause/stop/timeout family: measured facts before any fix

- id: 3e6ef753-ffb7-4bdc-a5d3-1fd513d367e4 | evidence: MEASURED

STATE: dev @ 81916b90 (PR #556 merged, squash). Fix IN, server NOT restarted — nothing in the stop path exercised live yet.

**P — pause does not interrupt an in-flight tool call (MEASURED).** Operator pressed Pause while a `DockerCodeRunner` call was 12 s into a 300 s timeout. The call ran on and returned ~30 s later; only then were tools restricted and the worker forced to `Respond`. Pause is a cooperative flag checked at the gate *between* calls, never mid-call.
- "Does the container stop as fast as it can?" — UNKNOWN, no instrument answers it. Candidate truths: (a) the host call is not cancellable and 30 s is the tool's own runtime, or (b) cancellation exists but nothing signals it. Distinguish by cancelling a long `sleep 120` exec and timing the return.
- Design question (not a bug yet): SHOULD pause abort in-flight work? A pause leaving a 5-minute script running is "stop starting new work". Decide deliberately, then make the UI text match.

**P — pause has no ACK and no verification (same shape as the stop bug).** Stop broke because a verb whose verdict mattered had its verdict dropped. Pause sets flags in the worker's own loop; nothing asks the body whether it obeyed. Observed: no system message in the worker's own UI (U1); tool restriction unreceipted from the worker's side (U1); the main agent does not treat a paused worker's report as "stop your turn" (U2); pausing mid-generation discards the partial text (U3).
⇒ Every control verb needs request → ACK → verify → report, and a refusal when it cannot be verified. Pause is next.

**P — timeout is a wall-clock opinion held by the caller while the body keeps working.** Three long dispatches (~11 min) returned `no reply within 660.0s` while the WORK LANDED ON DISK, and the instance then reported `status: ready, current_context_tokens: 0, conversation_length: 0` — reply and conversation dropped, only disk survived. A careless agent reads `ready` as "nothing happened" and re-dispatches, duplicating edits. `submit_query` is worse: job `submitted` 20+ min, `updated_at` unmoved.
⇒ Same invariant as the stop bug: a RESULT that exists must not become unreachable because the CHANNEL forgot it. The result belongs in a durable record; `job_status` must report a body that outlived its query, not a job that never started. Working rule: never put long work on a blocking dispatch; write receipts to a file and read it; keep dispatches under ~3 min.

**P — leaked worker body observed pre-fix (the bug this PR fixes).** Host pids 292185 and 347906, both `spawn_main` children of server 285811. `Worker(inspect)` knew only 292185; 347906 was referenced by nothing and its start time matched no spawn. Registry said `stopped`; the OS disagreed. Root cause: sweeps and stop paths gated on `handle.is_alive()`, False by design for a process-mode worker.

## 2026-12-03 — gen74 worker BODY lifecycle: three PRs, and what is still NOT verified

- id: 298bd410-90b6-4436-a9ef-12ecd80528c7 | evidence: MEASURED

SHIPPED (dev): #556 (squash 81916b90) — a stop must kill the body or say it could not. `_reap_body` = shutdown frame → grace (TM_WORKER_STOP_GRACE_MS 2s) → close()/SIGKILL → verify pid gone → drop reference ONLY then; unverified ⇒ reference retained + WORKER-STOP-UNVERIFIED + False; `detach()` raises WorkerBodyNotStopped; `stop()` never spawns via `_ensure_process_runtime`; sweeps ask the runtime body, never `handle.is_alive()`; probe fails CLOSED; `unregister_worker` refuses while a body lives.
#557 (squash, merged) — tools/workspace/worker_bodies.py: one atomic JSON record per body pid (pid, worker, instance, generation, incarnation_id, session_id, workspace_id, workspace_dir, started_at, boot_id as EVIDENCE, /proc stat field 22 starttime, server_pid + server_starttime), written between process.start() and the handshake, removed only on VERIFIED death; boot sweep `reap_orphan_bodies` in server.py lifespan before worker adoption.
#558 (open) — CheckSystem(query="worker_bodies") live read + `bodies_without_instance` leak detector. BLOCKED on a squash-merge conflict.

ROOT CAUSE: a worker is an OS PROCESS (MODE_PROCESS); the WorkerThread handle is deliberately never started (worker_runtime.py:917-921), so `handle.is_alive()` is False for a healthy child. Every leak in this family came from that inverted predicate. Producer of the confusion: file `worker_thread.py`, class `WorkerThread`. Rename (L5) still owed.

FOUR RULES the reaper obeys (do not weaken): (1) ownership is THIS SERVER INCARNATION = server_pid + its starttime, never boot id (a restart does not change boot_id, so a boot test would protect every leaked body until reboot); (2) scope is THIS WORKSPACE — a legitimate foreign body passes EVERY identity fact, so scope may not rest on identity or the directory alone; (3) identity before the signal — alive + cmdline carries multiprocessing.spawn + starttime matches, else never signal; (4) refusal beats a wrong kill — any doubt keeps the record and names the layer.

TRI-STATE ORIGIN (caught by a failing test): "unknown origin" was collapsed into "not ours", which would kill a body of unprovable owner. Now ours / other / unknown, and UNKNOWN REFUSES.

F4 NEAR-MISS: records first lived in a shared vault dir with no workspace filter; the naive ownership fix would have had workspace A SIGKILL workspace B's live bodies. Fixed: per-workspace record dir + foreign records COUNTED never described + refuse.

macOS RED (CI), two layers: (a) a test read the real /proc boot id as inert payload — gratuitous platform dependency, fixed with a synthetic constant, no skip; (b) REAL: where starttimes are unreadable (no procfs) the reaper refused everything while `bodies_without_instance` returned [] — a zero that reads as an all-clear. Fixed: capability probe `procfs_available()` (probes ProcTable.starttime(os.getpid()) through the production seam), `identity_supported` + reason on EVERY return including early refusals, `bodies_without_instance: None` when unmeasurable, one line per sweep WORKER-BODY-REAPER-INERT. Prior art reused: fix/procfs-not-measured, fix/proc-state-seam-darwin (PROCFS_REQUIRED_REASON, PROCFS_ONLY, _PROC_STATE_GONE/_UNMEASURABLE/_NOT_MEASURED).

STILL UNVERIFIED — all three PRs are TESTED, not WORKING. Live receipts owed (Linux host): stop one worker ⇒ body pid AND registry row gone; Stop-All ⇒ 0; Ctrl-C ⇒ 0; plant an orphan record ⇒ WORKER-BODY-ORPHAN-SWEEP seen=1 reaped=1; same record ⇒ listed under `bodies_without_instance` before the sweep eats it.

**SUBSTRATE DEFECTS (measured, filed, not fixed)**
1. PERMISSION CHANGES EMIT NO SIGNAL TO THE AGENT. host_bash granted then revoked across turns; nothing in the agent's context — no event, no config diff; only the operator's prose. So probe capability at the moment of use, and never verify a permission change from an import-time config snapshot. F1-adjacent: the agent cannot know from its own context what it may do.
2. LONG DISPATCH LOSES ITS REPLY. 5× now (660s, 541s, 540s, 449s envelopes) while the work LANDED on disk, uncommitted. Recovery that works: `git_read status`/`log` in the worktree, read the diff, then query only the REMAINDER. A careless agent concludes "nothing happened" and duplicates everything (twice today).
3. `submit_query` never serviced (job `submitted` 20+ min, updated_at unmoved) — non-blocking dispatch unusable.
4. WORKER CONTEXT IS CUMULATIVE PER INSTANCE (~85-90k ceiling hit twice, cut mid-task once mid-edit). RULE: fresh instance (force) per substantial dispatch; dispatches <3 min or receipts to disk.
5. SHARED WORKTREE RACE: the main checkout was switched off a branch mid-dispatch by another agent, deleting a file under a running task. FIX: one worktree per workstream. Two agents + operator on one checkout is how #556 shipped an unrelated bridge fix.
6. `Worker(list)` returns full system prompts (~3k tokens) to answer a status question; `Worker(inspect)` is the cheap read-only check. Spawn telemetry stale/cumulative.
7. Portable-instrument gaps: GlobTool returns "Page 1 of 0" for valid patterns under .worktrees/; the DockerCodeRunner image has no git binary (git_read runs containerized, host_bash unavailable).
8. KB `bugs_and_fixes.md` is ~86k tokens — unreadable whole; only search/section work. Needs splitting or an enforced budget.
9. UI lie: a container call created with `timeout: 180` renders as if 180s were its elapsed time (actual 40s sleep / 45.7s reported).

## The "secret 120 s timeout cap" is a stale snapshot, not a cap (measured 2026-12-04)

- id: ecd641ad-5f3e-4c9e-b970-d0e552e8816e | evidence: MEASURED

**Symptom.** Dispatches cut at ~120-140 s while the envelope reported `requested_timeout_seconds: 260`, `effective_timeout_seconds: 260`, `timeout_clamped: false`. Two spawns asking 200 s and 300 s were cut at 139 s and 130 s. Looked like a hidden global cap.

**Measurement.** A read-only census of `agent/` + `tools/` found NO 120 s ceiling on any dispatch path: resolve defaults are 600 (`WORKER_TIMEOUT_SECONDS`), 300 (`DEFAULT_REQUEST_SECONDS` / `SOFT_BUDGET_FALLBACK_SECONDS`) or 60 (`JOIN_DEFAULT_WAIT_SECONDS`); `worker_timeout_seconds` defaults to None in both config models. `host_bash`/LLM 120 s literals are per-call and cannot set `restriction_reason`.

**Root cause, two parts.**
1. `cut_by: "agent_turn_restriction"` is emitted whenever ANY restriction reason is set (`worker_thread.py:6267-6271`), so the envelope cannot distinguish a time cut from a token cut from a turn cut. The 130 s cut was a **token** cut; no time clock fired.
2. `cut.effective_seconds` is the worker THREAD's own budget (`worker_thread.py:6253-6258`: `_budget.effective` if stored, else `self._timeout_seconds`), fixed at thread construction (`:2660`), fed on the spawn path from the FIRST spawn call's resolved timeout (`:9264` → `:4729`). Later dispatches never re-derive it.

**Corroboration (two points, one mechanism).** Instance `default` was created by a 300 s spawn, reports `effective_seconds: 300`, ran 326 s. Instance `default2` was created by a 120 s spawn and reports `effective_seconds: 120` in every later envelope, including ones requesting 260 s. Both definitions have `timeout_seconds: null`, so the value can only come from the spawn that created the instance.

**Why it matters.** The invariant the charter names: *no snapshot of authority may outlive the moment it was true*. The budget was true for the spawn call; it is frozen for the instance's lifetime and silently re-applied. "Find the 120 and delete it" would be wrong — the number is legitimate; the snapshot is the bug.

**Related defect, same census.** On `action='query'` the caller's timeout is DECLARED, not applied: `_action_query` waits on `thread._timeout_seconds` (`worker_thread.py:9849-9853`) while the request only appears in envelope fields. A 300 s query against a 600 s worker waits 660 s and dies at 600.

**Fix shape (not implemented).** Per-dispatch authority: re-derive the budget from the request at every dispatch (`PAUSE_WHILE_IN_FLIGHT_QUERY` is the same shape — one constant, one read site); `cut_by` names the clock that actually fired; no time number printed on a non-time cut; refuse when a request exceeds the ceiling instead of letting the frozen value win (the >600 refusal exists via `TimeBudget.resolve(..., strict=True)`).

