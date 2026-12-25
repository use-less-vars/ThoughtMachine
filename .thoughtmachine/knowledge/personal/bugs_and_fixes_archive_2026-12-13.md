---
tier: 0
title: Bugs and fixes - frozen archive (entries to 2026-12-13)
owner: agent-1
---

> **STOP — DO NOT READ THIS FILE WHOLE.** It is ~100k+ tokens and reading it in
> one go will consume most of an agent's context window (it has happened). Use
> `KnowledgeBaseTool(mode="search", query="...")` or `grep -n` on disk instead.
> Entries are append-ordered, oldest first: whatever you are looking for is
> almost certainly in the LAST third of the file.

# Bugs and Fixes
Record of bugs encountered, root causes, and fixes applied. **Restructured 2026-08-16**: entries before 2026-08-01 moved to `archive_bugs_a.md` / `archive_bugs_b.md`; this file holds current status + August 2026 log.
> Older entries (146 of 256) archived verbatim to personal/bugs_and_fixes_archive_2026-11-05.md. Do not rewrite those entries here.

## Gen 68 session-2 (2026-11-28) — MACHINERY: the pytest reporter can be killed by a test, and the count becomes unmeasurable

`pytest tests/` on any branch can lose its summary line completely. Measured on
`fix/pause-respond-exempt` (base local dev `52a1fc13`): 2635 passed / 61 skipped
streamed under `-v`, then the run died inside the reporting path with
`_pytest/_io/terminalwriter.py:37 should_do_markup -> os.environ.get("PY_COLORS")`
tripping the hermetic-IO trap in
`tests/test_container_record_snapshot.py::test_snapshot_performs_no_io` (`_boom` at
that file's `:197`).

Why this matters more than a normal flake: the reporter crashes while writing THAT
node's result line, so the `FAILED` token is never written. `grep -c FAILED` over the
log returns 0 and a "0 failed" reading is a lie — the failure count is *unmeasurable*,
and every other failure in the directory is hidden behind it. Same defect class as a
skip that reads as a pass. The node is green in isolation (28/28 module), so it is
order-dependent pollution, not a broken test.

Fixes, both verified:
- `PY_COLORS=0 NO_COLOR=1 TERM=dumb` in front of pytest -> the reporter no longer dies
  (dots flowed past the node, no traceback, no INTERNALERROR). Use this always.
- The trap patches `type(os.environ).__getitem__` AND `.get`, and pytest 9.2.0 calls
  `os.environ.get("PY_COLORS")` unconditionally, so the read still happens; it merely
  returns instead of raising. The hazard is latent for any later node.

Second constraint: the full `tests/` directory needs ~650 s (46% in 300 s) and an
agent turn is cut at ~480 s, so `tests/` cannot be verified to completion in one worker
call. Shard, or scope to blast radius — the executor-touching subset is cheap:
`grep -rln 'execute_tool_calls\|ToolExecutor' tests/` = 46 files = 682 tests = 66 s.
Prefer blast radius for a diff; use shards only when the whole-suite claim is needed.

## 2026-11-29 — ### 2026-11-29 · every Windows CI job was red from one phant...

### 2026-11-29 · every Windows CI job was red from one phantom dependency (lxml)

Symptom: all three Windows jobs fail in their dependency step, on every PR, with an MSVC traceback —
`fatal error C1083: Cannot open include file: 'libxml/xmlversion.h'`, `Could not find function xmlXPathInit
in library libxml2`, `ERROR: Failed to build wheel for lxml` / `failed-wheel-build-for-install`. Jobs:
`platform-matrix.yml` → `windows-import-smoke` (:346) and `windows-thin-pytest` (:382);
`cross-platform-smoke.yml` → `windows-smoke` (:123). Both workflows pin Python 3.14 for Windows
(`PYTHON_VERSION: "3.14"` at platform-matrix.yml:61, `python-version: '3.14'` at cross-platform-smoke.yml:212),
and pip has no cp314 win_amd64 wheel for lxml, so it builds the sdist without libxml2 headers.

Root cause is not the compiler, it is that **nothing in the repository imports lxml**:
`grep -rn 'import lxml\|from lxml' --include=*.py .` → 0 hits; and with a `PYTHONPATH` shim that raises
ImportError on `import lxml` (proved live: `import lxml` exits 1 with our message),
`import web_ui.backend.server` still exits 0. `beautifulsoup4>=4.12.0` sits next to it and is equally
unconsumed — deliberately left alone (single-purpose change).

Fix: one deleted line, `requirements.txt` 26 → 25 lines, branch `fix/drop-unused-lxml`, commit `0fad81c1`,
baseline `origin/dev` `23ff09a6`. Rejected alternatives, and why they are worse: re-pinning the Windows jobs
to 3.13 buys green by deleting the "3.14 is supported" claim the matrix exists to test; `--only-binary=:all:`
turns the compile crash into a clearer crash and is still red. Unverified leg: no Windows runner is reachable
from here (`network:banned`), so the pip resolution is read from the CI log and is confirmed by the next run of
those three jobs.

## 2026-11-30 — ### 2026-11-30 · #517 pause-wind-down RED after dev merge = ...

### 2026-11-30 · #517 pause-wind-down RED after dev merge = semantic collision with #509 (`should_pause_stream`)

**Symptom.** `tests/test_pause_winddown_delivers.py` (2 tests) passes on plain #517 (`5b153519`) but fails on the same branch after GitHub's `update-branch` merged dev (`3cdaa480`): 0 `agent_responded`, 0 `stopped`, 0 `error` — the turn ends with **no terminal event at all**. Red on CI Python 3.12/3.14/macOS, green Windows. Reproduced locally by the operator on the exact merged tree (`EXIT=1`).

**Root cause (static, exact).** dev's #509 ("pause cuts generation") added `should_pause_stream()` — `agent/core/agent.py:712-729` — `return self._pause_epoch != self._turn_pause_epoch`, with **no wind-down exemption**, and captures the baseline **once per QUERY** (`_turn_pause_epoch = _pause_epoch`, agent.py:1706). `enter_reading_mode()` bumps `_pause_epoch` (agent.py:1464). The wind-down gate (#517, agent.py:2339-2353) grants one extra turn *because* that pause was armed — so turn 1 begins with `_pause_epoch != _turn_pause_epoch` ⇒ first iteration of the stream loop (`compose_demand(stop=should_halt(), paused=should_pause_stream())`, agent.py:1935-1946) breaks with `paused_midstream=True` ⇒ `_finalize_paused_stream()` (agent.py:2473-2509) yields `stream_paused` and `return`s. Non-terminal. #517's wind-down turn can never stream on merged dev; the two PRs contradict each other in design, not in line number.

Only two writers of `_turn_pause_epoch` (agent.py:644 `__init__`, :1706 query start) — no re-baseline path exists, so the cut is unavoidable, not a race.

**Fix shape.** Re-baseline `self._turn_pause_epoch = self._pause_epoch` inside the wind-down grant (right after `_pause_winddown_turns += 1`), so the pause that *earned* the wind-down turn cannot cut it, while a NEW pause during that turn (fresh epoch bump) still cuts. Do **not** move the capture to per-turn: that would let a pause pressed between turns run a whole further turn, regressing #509's intent.

**FALSE LEAD to not repeat (cost: most of a session).** The `log('DEBUG', 'core.pause'|'core.agent', ...)` helper output does **not** appear in pytest's `--log-cli-level=DEBUG` capture; only plain `logging` module loggers (`session.store`, `tools.mcp_manager`, `asyncio`) and INFO-level `agent.core.tool_executor` lines do. Concluding "PAUSE CHECKPOINT [2] never logged ⇒ nudge not buffered" from that log was invalid — every `core.*` DEBUG line was equally absent, including ones that provably ran. **Instrument rule: a log's absence is evidence only after proving the logger is captured.** The reliable instruments were (a) the event-type list in the assertion, (b) reading the writers of the latch/epoch counter.

**Verification (needs an execution channel).** `.venv/bin/python -m pytest tests/test_pause_winddown_delivers.py -q` on a branch off `3cdaa480`; mutant control = delete the re-baseline line ⇒ both tests red again.

## 2026-11-30 — ### 2026-11-30 (later) · #517 wind-down collision — **VERIFI...

### 2026-11-30 (later) · #517 wind-down collision — **VERIFIED on the operator's machine**

A/B receipt on the same machine, same venv (Python 3.12.3), same command:

| tree | result |
|---|---|
| `3cdaa480` (merged, pre-fix) | `2 failed` — both tests, 0 terminals |
| `bc2c25f1` (branch `fix/pause-winddown-vs-stream-cut`) | **`3 passed, 25 warnings in 2.79s`** |

The only behavioural delta between those two commits is `agent/core/agent.py:2355` (`self._turn_pause_epoch = self._pause_epoch`) plus its comment and two docstring corrections — so the original failing case re-executed through the channel that failed, and flipped green. Root named, not a rumour.

Lesson that generalises: **the winning instrument was the parent-commit A/B**, not a synthetic mutant. A mutant control proves a *pin bites*; a parent-vs-child run on the reviewer's own machine proves the *diagnosis is the cause*. When the pre-fix tree is still available, run that first — it is one command and it closes the loop without inventing a mutation.

## 2026-11-30 · Agent-plane tool defects observed in Gen 69/70 (git_read family)

1. **`git_read show` with `file_path` returns the file's CONTENT at that commit** (10k
   tokens of `test_permission_routes.py` for what I wanted to be a "which files changed"
   check). To count/name the files in a commit, use `git_read log` (its `format` renders
   the stat line, e.g. `1 file changed, 26 insertions(+), 6 deletions(-)`) or
   `git_read diff --name-only`. Not a bug in the tool — a documented behaviour I ignored;
   recorded because the cost is silent and large.
2. **`git_read status` returns EMPTY output every call** (whole session, repeatedly, both
   `execution_mode: containerized` and host). Workers report the same. Substitute:
   `git_read diff --name-only` (working-vs-index) + `git_read diff_cached --name-only`
   (index-vs-HEAD) — together they answer "is the tree clean", which `status` is for. A
   read tool that silently returns nothing is the same disease as the stale permission
   pill: absence rendered as "nothing to report". Wants a ticket.
3. `git_read diff` ignores `commit1`/`commit2` unless `name_only` is set (worker
   observation, unverified) — use `show`/`log -p` for commit-to-commit patches.
4. `show_file` requires `path` (not `file_path`); the error is `path is required`, no
   argument-name hint. Minor ergonomics.

**False-green machinery note (related):** a container green is not a CI green when the
difference is collection order — see `lessons_learned` 2026-11-30 for the reproduction
recipe.

## 2026-12-02 — FINDING (Gen 73, dispatch 024/025, measured — not yet in DES...

FINDING (Gen 73, dispatch 024/025, measured — not yet in DESIGN_STATE_MACHINE.md §9; doc amendment queued): "supply the four missing compose_demand inputs" is a SEMANTICS decision, not a wiring task. Measured: wiring timeout=token_budget=turn_budget= alongside stop/paused under `agent/core/turn_demand.py:78-103` at `agent/core/agent.py:1952` gives 8 failed / 499 passed in the 44-file caller-derived band, and a baseline run of the same 8 node ids with the kwargs removed is 8 passed — so 0 pre-existing, 8 caused. Instrumented probe (DEMANDPROBE, reverted) attributed each cut: 6x `('turn_budget',) BUDGET TERMINAL_WITH_REPORT`, 1x `('token_budget',) BUDGET TERMINAL_WITH_REPORT`, 1x `('timeout',) TIMER TERMINAL_WITH_RECEIPT`; stop/halt never fired. TWO root causes: (1) `critical_turn = max(max_turns-5, 1)` (state.py:434-439) means `max_turns=2` is already CRITICAL at turn 1, so `turn_state is CRITICAL` is a WARNING-grade signal being fed into a terminal demand; (2) the break site at `:1952-1963` inspects only `demand is Demand.STOP` and DISCARDS `disposition` — so 7 of 8 turns that were disposed TERMINAL_WITH_REPORT ended as bare `{'type':'interrupted'}` with no report (`agent_responded` never emitted). Narrowing to timeout-only: 8 failures -> 1, and that survivor is `tests/test_worker_agent_transplant.py::TestTimeoutEnforcesRestrictions::test_timeout_enforces_restrictions`, whose own docstring says "soft restriction (no hard stop)" and which asserts `get_allowed_tools() == ['Respond']` (fails at :394 `restriction_reason == 'turn'` because the turn no longer advances). So the repo's designed behaviour for a spent clock is ALREADY forced-Respond via `restrictions_active` + allowed-tools narrowing, NOT termination — compose_demand maps the same three signals to terminal STOPs. Recommended fix direction (not yet approved): honour `disposition` at the break site — TERMINAL_WITH_REPORT should narrow tools to Respond and let the turn produce its report instead of returning bare interrupted; only then is wiring the three inputs safe. Related measured gap: `kill=` has NO session-level predicate (only worker-scoped `WorkerThread.kill()` at worker_thread.py:3283), so it must not be wired until one is defined. Shipped instead: `tests/test_pause_input_wired.py` (commit b97a10b7) pinning `paused=`, which was entirely unpinned — replacing it with `paused=False` reddened nothing; why: `process_query` re-baselines `_turn_pause_epoch = _pause_epoch` at agent.py:1723, so no test ever observed paused=True. Pause's terminal event is `stream_paused` (resumable), never `interrupted`.

## TOOLING DEFECT (unfixed, reported 2026-11-21, Gen 73): StaleWorkerFence after a killed worker

Symptom, verbatim from `Worker(action="spawn")`:

```
error_type: StaleWorkerFence
Worker 'default' spawn query failed in process mode: StaleWorkerFence: worker runtime handle is stale:
the registry has recorded a newer epoch (session_id='03ee2b77-...', worker_name='default', instance_id=2,
expected epoch=5, observed epoch=204)
  tools/workspace/worker_runtime.py:1143  in _assert_current()
  tools/workspace/worker_runtime.py:1177  in dispatch_query()
```

Sequence that produced it:
1. `Worker(spawn)` runs a long pytest band -> dispatch window (180 s) exceeded -> "got no reply within 180.0s (§4.4)", instance SURVIVES.
2. `Worker(action='query')` on that instance -> exceeded again -> "stopped cooperatively (its containers were reclaimed)", `status: killed`.
3. Immediately `Worker(action='spawn')` -> the fence above. The spawn DID register (`instance_id: 2`, `spawned: true`) but its runtime handle was built with `expected epoch=5` while the registry already held `observed epoch=204`.

Reading of the defect: the epoch is read once when the runtime handle is constructed and is not refreshed from the registry before dispatch, so after a kill the handle is permanently behind and every dispatch on it refuses. The `note` says "registered and can be retried via action='query'", which suggests the intended recovery path is query-not-spawn.

Why the epoch gap is so large (5 -> 204) is itself unexplained and worth a look: `_assert_current()` compares equality of an integer that apparently also increments on unrelated events, which would make the fence fire for reasons other than staleness.

Impact on the agent: after one killed worker, the only remaining route to verification is a retry of the same call, so a single dispatch overrun can cost several turns. Not fatal, but it lands exactly on the "two instruments beat one" rule - the second instrument becomes unavailable at the moment it is most needed.

Status: NOT fixed. Next owner should (a) refresh the epoch from the registry immediately before `dispatch_query`, or (b) make the fence compare a monotonic generation rather than an exact integer, and (c) make the error message name the recovery action explicitly.

## RECOVERY for StaleWorkerFence (same session, measured)

`Worker(action="spawn", force=True, ...)` clears it. Plain `spawn` and `query` both keep refusing with `expected epoch=N, observed epoch=204`; `force=True` stops this session's instances and builds a fresh handle, and the very next dispatch succeeded (80 tests, exit 0).

So the practical rule after any killed worker: **do not retry plain spawn — retry with `force=True`.** Cost of not knowing this was 3 turns and a lost band run.

Secondary measurement worth keeping: a ~2.5 min pytest band cannot be dispatched at all. Requesting 110-118 s against a 180 s dispatch window, the band overran twice and the worker was killed both times, losing its output entirely. A 5-file targeted run finished in 31 s. So: split bands to under ~60 s of pytest per dispatch, or accept that a wide band must be run by the operator, never by a worker.

## FIXED 2026-12-02 (`0361fe6f`, branch `fix/worktree-isolation`): worktree_add silently ignored `branch`

`GitWriteTool._git_worktree_add` (tools/git_write_tool.py) read `self.base` and **never read `self.branch`**. A call with `branch=my-branch` produced a DETACHED worktree at HEAD and returned `Created worktree at '<path>' (base: HEAD)` — a success message that reads as confirmation.

Why it matters more here than anywhere: several agents and one operator share ONE working directory, so `git checkout` in one moves HEAD and the files under everyone else. Isolated `git worktree` dirs are the mitigation, and a worktree-add that hands back a different commit than requested defeats the mitigation exactly when it is needed — quietly, which is the worst failure mode for a control.

Fix: supplied branch validated → resolved through `refs/heads` → **refused if it does not exist, before any `worktree add`** (nothing created, no silent fallback to HEAD); refused if already checked out elsewhere, naming the holder path; argv is `worktree add <rel> <branch>`, else `<base>`; and **both paths read back what they created** with `git -C <rel> rev-parse HEAD`, so the message names the commit the new worktree actually has (`DETACHED at <sha>` for the no-branch case).

Proof: 4 fake-git twins (no binary needed) pinning exact argv + exact message strings; mutation re-introduces the bug and fails with `['worktree','add','wt','HEAD'] != ['worktree','add','wt','feat/target']`. 4 real-git tests exist but SKIP in the sandbox — no git binary and `host_bash` banned — so they are CI-only and are NOT the proof.

## SESSION LESSON: two agents, one worktree, one HEAD
Symptom seen: a worker reported `tests/test_halt_path_invariants.py` missing and `agent.py` with no `demand=` parameter, while my own git reads showed both present. It was neither a stale container nor an overlay bug — **the worktree switched branches underneath the worker mid-run** when the other agent checked out. Every "file not found" was true; it was looking at the right path in a different commit.

Rule: one worktree per agent/session, created with `worktree_add` **plus an explicit `checkout`** (worktree_add bases on HEAD and, until `0361fe6f`, ignored the branch), and a caller that cannot see its own branch tip should refuse to measure rather than reason from what it finds.

Also measured: the default worker sandbox has **no git binary and no network**, and `host_bash` can be banned by session grant. Any real-git test therefore skips there. A skip is never a pass — pair every real-git test with a fake-git twin that pins argv and strings, so the sandbox can actually execute the proof.

## 2026-12-02 — A worker's "edits applied" is a rumour until `git status` in the DESTINATION tree shows them (2nd occurrence, cost ~6 min + a revert)
**Measured.** Dispatched a fence fix with an explicit absolute worktree path (`/workspace/.worktrees/stale-fence`). Worker reported "6 edits applied" and a detailed diff-like narrative, then soft-timed-out, flagging confidence: low. Next worker, told to run the suite in that worktree, reported the tree **pristine** — 0 occurrences of the new helper, original condition at :1141. Verified two independent ways (container grep + host-side file search + reading :1120-1165). `git_read status` on `/workspace` then showed the truth: the edits were sitting in the **repo root**, on branch `fix/container-lifecycle-and-respond-render` — a different agent's line, different branch, different base.
**Root:** the worker wrote to whatever tree its tools defaulted to, not the one in the brief, despite a path that named the worktree. Same failure class as the earlier "file missing / parameter absent" report — the brief can name a tree and the write still lands in another.
**Rule now in force:** after ANY worker that claims file edits, run `git_read status` in **both** the intended worktree and the repo root before trusting anything. Two calls, ~2 s, kills the whole class. A worker narrative is not evidence; a status line is.
**Remedy used (reusable):** (1) hash-verified copy (`sha256sum` src/dst + `cmp`) from the contaminated tree into the correct worktree, (2) `git_write restore_path` on the contaminated tree to put it back on HEAD, (3) re-check status on both, (4) commit the draft on its own branch with a "WIP/PARKED — DO NOT MERGE" message naming what is unverified. Nothing lost, no foreign line contaminated, and the draft is diffable instead of pasted.
**Related tooling defect (same session):** `git_read operation=diff` IGNORES `commit` and `commit1/commit2` — every variant returns `source: working-tree-vs-index` and the working-tree diff. Asking for commit A vs B silently returns the uncommitted diff; asking for a range prints "Nothing matched ... against A..B" while the trailer still says working-tree-vs-index. Never use `diff` to inspect a commit; read the file with `show_file source=committed ref=<sha>` or ask for the filename list instead. A tool that silently answers a different question than the one asked is the worst kind: it returned a *plausible* diff, so the error was invisible.
**Also measured:** `git_write push` is refused under this session's grant (`network:outbound` banned, denied by session grant). Commits are mine; pushes are the operator's. Do not spend turns retrying it.

## 2026-12-02 — CORRECTION: `git_read diff` DOES honour commit ranges. My earlier entry was measuring a stale build.
**Retracting the claim in the entry above ("`git_read diff` silently ignores `commit`/`commit1`/`commit2`").** That measurement was taken from the *deployed* tool in a process that had NOT yet restarted onto #544. After the restart (`container_status.runtime_commit: 33bbc693`, the #544 merge), two direct experiments in `.worktrees/fence-r2` (working tree CLEAN, so a working-tree diff must be empty):
- `diff(commit=…)` → **refused with a named remedy**: `Error: diff: does not honour commit (a comparison takes commit1=/commit2=); see the operation list for the arguments it takes. Nothing was run.` That is #544's `_GIT_OPERATION_FIELDS` matrix doing exactly its job.
- `diff(commit1=33bbc693, commit2=f5f07f71)` → **returned the real commit-to-commit patch.** Honoured. So the queue item "add diff to the refuse-unhonoured-args table" was ALREADY DONE by Agent 2 in #544; there was no code to write. Had I dispatched a worker for it, I would have re-implemented `_GIT_OPERATION_FIELDS` — the same "re-wiring something that already exists" error I had just flagged in DESIGN_STATE_MACHINE §9.5.
**The one defect that IS real, and it is in the reporting, not the diffing:** on a commit-to-commit diff the trailing diagnostic still says `source: working-tree-vs-index`. The patch was right and the label was wrong — for a charter whose law is "a measurement without a stated root is a rumour", a wrong root is a lie even when the payload is honest. Fix: the trailer must name the actual source (`commit1..commit2`) and should be asserted by a test, since nothing currently pins it.
**Method note that caught this:** measure the same behaviour on both sides of a restart before filing a tool defect. A running process serves the code it imported, so "deployed build ≠ repo source" is not just a possibility — it silently invalidated a defect report I had already written into KB and into a dispatch to the operator. Two instruments, and check which artifact each one is reading.

## 2026-12-02 — Addendum to the 2026-11-25 earlyoom post-mortem: we now know what ate the memory

Cross-reference, not a restatement: the post-mortem and its journald evidence are at `:1858` above ("SOLVED: the weird backend death was the machine's own earlyoom"). Only the new material is recorded here.

- **The culprit.** A runaway `run_s1_pml.py` in the EE workspace, burning ~745% CPU, drove swap to ~99% and let earlyoom kill the backend.
- **The 26GB was legacy debt, not a live leak.** `docker prune` reclaimed ~26GB, but that image graveyard PREDATES the container-sweep fixes, so the 26GB is legacy debt rather than a leak that is still growing.
- **A second, independent load source.** The poller storm (`pip list` every 5s) was fixed; it was its own contributor and is not part of the solver story.
- **Recommendation.** Put a monthly `docker system prune` on the operator's cadence list instead of waiting for the next crash.
- **Sizing note.** TM's own containers sit at ~195MB each, so the RAM limit is a property of the HOST; TM's container footprint will not fix it.

Whether TM should cap a single workspace's CPU/memory is tracked as C140 in `project/PRIORITIES.md`.

## 2026-12-03 — pause/stop/timeout family: measured facts before any fix

STATE: dev @ 81916b90 (PR #556 merged, squash). Fix is IN but the server has NOT been restarted, so nothing in the stop path has been exercised live yet.

### P: pause does not interrupt an in-flight tool call (MEASURED)
Operator pressed Pause while a `DockerCodeRunner` call was 12 s into a 300 s timeout. The call continued and returned ~30 s later; only then did tools get restricted and the worker get forced to `Respond`. So pause is a cooperative flag checked at the gate *between* calls, never mid-call.
- "Does the container stop as fast as it can?" — UNKNOWN. No instrument yet answers it. The two candidate truths: (a) the host call is not cancellable and 30 s is the tool's own runtime, or (b) cancellation exists but nothing signals it. Distinguish by cancelling a long `sleep 120` container exec and timing the return.
- Open design question (not a bug yet): SHOULD pause abort in-flight work? A pause that leaves a 5-minute script running is not a pause, it is "stop starting new work". Decide deliberately, then make the UI text match the decision.

### P: pause has no ACK and no verification (the same shape as the stop bug)
Stop was broken because a verb whose verdict mattered had its verdict dropped. Pause today sets flags in the worker's own loop; nothing asks the body whether it obeyed. Observed consequences: no system message appears in the worker's own UI (U1); tool restriction is unreceipted from the worker's side (U1); the main agent does not treat a paused worker's report as "stop your turn" (U2); pausing mid-generation discards the partial text (U3).
⇒ Every control verb needs the same contract: request -> ACK -> verify -> report, and a refusal when it cannot be verified. Pause is the next one to get it.

### P: timeout is a wall-clock opinion held by the caller while the body keeps working
Three long dispatches (~11 min each) returned `no reply within 660.0s` while the WORK LANDED ON DISK, and the instance afterwards reported `status: ready, current_context_tokens: 0, conversation_length: 0`. The reply and the conversation were dropped; only the disk survived. A careless agent reads `ready` as "nothing happened" and re-dispatches, duplicating edits. `submit_query` is worse: job stayed `submitted` for 20+ min with `updated_at` unmoved.
⇒ Same invariant as the stop bug: a RESULT that exists must not become unreachable because the CHANNEL forgot it. The result belongs in a durable record, and `job_status` must report a body that outlived its query rather than a job that never started.
Working rule until fixed: never put long work on a blocking dispatch; write receipts to a log file and read the file; keep dispatches under ~3 minutes.

### P: leaked worker body observed pre-fix (the bug this PR fixes)
Host pids 292185 and 347906, both `spawn_main` children of server 285811. `Worker(inspect)` knew only 292185; 347906 was referenced by nothing and its start time matched no worker spawn. Registry said `stopped`; the OS disagreed. Root cause: the sweeps and stop paths gated on `handle.is_alive()`, which is False by design for a process-mode worker.

## 2026-12-03 — gen74 worker BODY lifecycle: three PRs, and what is still NOT verified

SHIPPED (dev): #556 (squash 81916b90) — a stop must kill the body or say it could not. `_reap_body` = shutdown frame → grace (TM_WORKER_STOP_GRACE_MS 2s) → close()/SIGKILL → verify pid gone → drop reference ONLY then; unverified ⇒ reference retained + WORKER-STOP-UNVERIFIED + False; `detach()` raises WorkerBodyNotStopped; `stop()` never spawns via `_ensure_process_runtime`; sweeps ask the runtime body, never `handle.is_alive()`; probe fails CLOSED; `unregister_worker` refuses while a body lives.
#557 (squash, merged) — tools/workspace/worker_bodies.py: one atomic JSON record per body pid (pid, worker, instance, generation, incarnation_id, session_id, workspace_id, workspace_dir, started_at, boot_id as EVIDENCE, /proc stat field 22 starttime, server_pid + server_starttime), written between process.start() and the handshake, removed only on VERIFIED death; boot sweep `reap_orphan_bodies` at server.py lifespan before worker adoption.
#558 (open) — CheckSystem(query="worker_bodies") live read + `bodies_without_instance` (leak detector). BLOCKED on a squash-merge conflict (see below).

ROOT CAUSE ESTABLISHED: a worker is an OS PROCESS (MODE_PROCESS); the WorkerThread handle is deliberately never started (worker_runtime.py:917-921), so `handle.is_alive()` is False for a healthy child. Every leak in this family came from that inverted predicate. Producer of the confusion: file `worker_thread.py`, class `WorkerThread`. Rename (L5) still owed.

THE FOUR RULES the reaper obeys (doctrine, do not weaken): (1) ownership is THIS SERVER INCARNATION = server_pid + its starttime, never the machine boot id (a restart does not change boot_id, so a boot test would protect every leaked body until reboot); (2) scope is THIS WORKSPACE — a legitimate foreign body passes EVERY identity fact, so scope may not rest on identity or on the directory alone; (3) identity before the signal — alive + cmdline carries multiprocessing.spawn + starttime matches, else never signal; (4) refusal beats a wrong kill — any doubt keeps the record and names the layer.

TRI-STATE ORIGIN (a failing test caught this): "unknown origin" was being collapsed into "not ours", which would kill a body of unprovable owner. Now ours / other / unknown, and UNKNOWN REFUSES.

F4 NEAR-MISS: records first lived in a shared vault dir with no workspace filter; the naive ownership fix would have made workspace A SIGKILL workspace B's live bodies. Fixed: per-workspace record dir + foreign records COUNTED never described + refuse.

macOS RED (CI), two layers: (a) a test read the real /proc boot id only as inert payload — gratuitous platform dependency, fixed with a synthetic constant, no skip; (b) REAL: where starttimes are unreadable (no procfs), the reaper refused everything while `bodies_without_instance` returned [] — a zero that reads as an all-clear. Fixed: capability probe `procfs_available()` (probing ProcTable.starttime(os.getpid()) through the production seam), `identity_supported` + reason on EVERY return including early refusals, `bodies_without_instance: None` when unmeasurable, one line per sweep WORKER-BODY-REAPER-INERT. Prior art reused: fix/procfs-not-measured, fix/proc-state-seam-darwin (PROCFS_REQUIRED_REASON, PROCFS_ONLY, _PROC_STATE_GONE/_UNMEASURABLE/_NOT_MEASURED).

STILL UNVERIFIED — all three PRs are TESTED, not WORKING. Live receipts owed (Linux host): stop one worker ⇒ body pid AND registry row gone, Stop-All ⇒ 0, Ctrl-C ⇒ 0; plant an orphan record ⇒ WORKER-BODY-ORPHAN-SWEEP seen=1 reaped=1; same record ⇒ listed under bodies_without_instance before the sweep eats it.

### SUBSTRATE DEFECTS (measured, filed, not fixed)
1. PERMISSION CHANGES EMIT NO SIGNAL TO THE AGENT. host_bash was granted then revoked across turns; nothing appeared in the agent's context — no event, no config diff. Only the operator's prose said so. Consequence: capability must be PROBED at the moment of use, and an import-time config snapshot must never be used to verify a permission change. F1-adjacent: the agent cannot know what it is allowed to do from its own context.
2. LONG DISPATCH LOSES ITS REPLY. Fired 5× now (660s, 541s, 540s, 449s timeout envelopes) while the work LANDED on disk, uncommitted. Recovery that works: git_read status/log in the worktree, read the diff, then query only the REMAINDER. A careless agent concludes "nothing happened" and duplicates everything (happened twice today).
3. `submit_query` is never serviced (job stuck `submitted` 20+ min, updated_at unmoved) — non-blocking dispatch is unusable.
4. WORKER CONTEXT IS CUMULATIVE PER INSTANCE (hit ~85-90k ceiling twice, cut mid-task once mid-edit). RULE: fresh instance (force) per substantial dispatch; keep dispatches <3 min or write receipts to disk.
5. SHARED WORKTREE RACE: main checkout was switched off a branch mid-dispatch by another agent, deleting a file under a running task. FIX: one worktree per workstream. Also: two agents + operator on one checkout is how #556 shipped an unrelated bridge fix.
6. `Worker(list)` returns full system prompts (~3k tokens) to answer a status question; `Worker(inspect)` is the cheap read-only substrate check. Spawn telemetry is stale/cumulative.
7. Portable-instrument gaps: GlobTool returns "Page 1 of 0" for valid patterns under .worktrees/; the DockerCodeRunner image has no git binary (git_read runs containerized, host_bash unavailable).
8. KB `bugs_and_fixes.md` is ~86k tokens — unreadable whole; only search/section work. Needs splitting or an enforced budget.
9. UI lie: a container call created with `timeout: 180` renders as if 180s were its elapsed time (actual 40s sleep / 45.7s reported).

## The "secret 120 s timeout cap" is a stale snapshot, not a cap (measured 2026-12-04)

**Symptom.** Worker dispatches were cut at ~120-140 s while the envelope reported `requested_timeout_seconds: 260`, `effective_timeout_seconds: 260`, `timeout_clamped: false`. Two spawns that asked for 200 s and 300 s were cut at 139 s and 130 s. Looked like a hidden global cap.

**Measurement.** A read-only census of `agent/` + `tools/` found NO 120 s ceiling on any dispatch path: every resolve default is 600 (`WORKER_TIMEOUT_SECONDS`), 300 (`DEFAULT_REQUEST_SECONDS` / `SOFT_BUDGET_FALLBACK_SECONDS`) or 60 (`JOIN_DEFAULT_WAIT_SECONDS`); `worker_timeout_seconds` defaults to None in both config models. `host_bash`/LLM 120 s literals are per-call and cannot set `restriction_reason`.

**Root cause, two parts.**
1. `cut_by: "agent_turn_restriction"` is emitted whenever ANY restriction reason is set (`worker_thread.py:6267-6271`), so the envelope cannot distinguish a time cut from a token cut from a turn cut. The 130 s cut I was investigating was a **token** cut; no time clock fired at all.
2. `cut.effective_seconds` is the worker THREAD's own budget (`worker_thread.py:6253-6258`: `_budget.effective` if a budget was stored, else `self._timeout_seconds`), and `_timeout_seconds` is fixed when the thread is constructed (`:2660`), fed on the spawn path from the FIRST spawn call's resolved timeout (`:9264` -> `:4729`). Later dispatches never re-derive it.

**Corroboration (two points, same mechanism).** Worker instance `default` was created by a 300 s spawn and reports `effective_seconds: 300` and ran 326 s. Instance `default2` was created by a 120 s spawn and reports `effective_seconds: 120` in every later envelope, including ones requesting 260 s. Both worker definitions have `timeout_seconds: null`, so the value can only come from the spawn call that created the instance.

**Why this matters.** It is exactly the invariant violation the charter names: *no snapshot of authority may outlive the moment it was true*. The budget was true for the spawn call; it is then frozen for the instance's lifetime and silently re-applied to every later dispatch. "Find the 120 and delete it" would be wrong — the number is legitimate; the snapshot is the bug.

**Related defect found in the same census.** On `action='query'` the caller's timeout is DECLARED, not applied: `_action_query` computes its wait from `thread._timeout_seconds` (`worker_thread.py:9849-9853`), while the request only appears in envelope fields. So a 300 s query against a 600 s worker waits 660 s and dies at 600.

**Fix shape (not yet implemented).** Per-dispatch authority: re-derive the budget from the request at every dispatch (`PAUSE_WHILE_IN_FLIGHT_QUERY` is the same shape — one constant, one read site); make `cut_by` name the clock that actually fired; stop printing a time number as metadata on a non-time cut; refuse when a request exceeds the ceiling instead of letting the frozen value win (the >600 refusal already exists via `TimeBudget.resolve(..., strict=True)`).

## 2026-12-05 · TOOLING DEFECT (agent↔worker): a worker's answer is DROPPED when its Respond payload fails schema validation

MEASURED in Gen 76. A `Worker(action="query")` dispatch returned to the main agent as
`{"content": "Worker finished with no output.", "status": null, "confidence": null, "telemetry": {"elapsed_seconds": 533.8, "tool_call_count": 146}}`.
The worker had in fact RUN the task — a ~4 min pytest sweep — and produced a complete answer; on the next dispatch it reported that its previous `Respond` payload "was rejected by a schema error, so the message never reached you".

IMPACT: a 4-minute measurement was silently discarded and the main agent had no way to distinguish "worker produced nothing" from "worker produced something the transport refused". The `content` string asserts an outcome ("finished with no output") that is FALSE — the worker did not finish with no output, the transport dropped it. This is the same class as the rest of tonight's findings: a control that cannot do its job reports success-shaped silence.

WHAT RECOVERED IT (works today, needs no fix): redirect the measurement to a FILE inside the command — `(cmd; echo "EXIT=$?") > .sweep.log 2>&1` — then read the tail in a second call, and have the worker tail the same file. A claim in chat that was never received is worthless; a file survives a cut turn. Adopt this for every long run in a brief.

WHAT THE ENVELOPE SHOULD SAY instead of "finished with no output": the transport's rejection reason (the schema error text) plus a `transport_rejected: true` flag, or at minimum `content` = "" with a non-null `status`/`meta.error`. Today `status` is null and the caller cannot tell the two cases apart. REPRO not yet isolated (needs the exact payload the worker built).

## 2026-12-06 · `git_read log` advertises a `format` argument it refuses

`GitReadTool`'s schema lists `format` and the docstring says it applies to `log`, but the
call is rejected: `log: does not honour format; see the operation list for the arguments it
takes. Nothing was run.` The rejection is *safe* (nothing executes, argument-validation
errors keep their byte-exact form and carry no trailer), but the interface lies in the
direction that costs the most: an agent that wants `%h %s` gets one error and then has to
guess whether other listed arguments are equally decorative.

Not a workaround, a note: `log` emits its own fixed format (full sha, iso timestamp,
subject, per-commit numstat) which is enough for every proof made this session. So the
defect is cosmetic-ish — but it is the same class as the ones that matter: *a declared
capability that is not a measured capability*. If it is advertised, it should be honoured;
if it is not honoured, it should not be advertised.

Second, smaller: `git_read diff` has no `--stat`/`--stat-width`, so a worker wanting file
sizes must sum hunk headers by hand (observed, adds ~5 tool calls per patched file).

## 2026-12-06 — ### 2026-12-06 — `test_check_system_worker_bodies.py` matrix...

### 2026-12-06 — `test_check_system_worker_bodies.py` matrix failure: an ambient fact dressed as a control (TEST DEFECT, not flake, not product)

Symptom: `tests/test_check_system_worker_bodies.py::test_query_reports_the_documented_fields` failed on ONE of four Python-matrix jobs with `assert body["alive"] is False` → `assert True is False` (line 139). The operator's first instinct was "rare matrix flake, re-run it". Measurement says the re-run will probably go green and that green would mean nothing.

Cause: the test hardcodes `PID = 4242` (`tests/test_check_system_worker_bodies.py:37`) and its comment asserts "nothing in /proc answers for it". 4242 ≤ `/proc/sys/kernel/pid_max` = 4194304, so it is a legal pid any Linux box may hand out. On a runner with dozens of processes the number is sometimes taken, and then `alive` is legitimately True. The test's premise is an environment fact the test does not control — the same family as the `scripts/` double-import vacuous control: a control that cannot do its job, printing a verdict anyway.

Decisive receipt (one token changed, whole file copied to /tmp, nothing else altered): with `PID` = 4242 → 1 passed; with `PID` = 1 or `PID` = `os.getpid()` → the CI failure reproduced exactly (`assert True is False` at the same line). No order, fixture or Python version in the causal chain. Negative control on a same-shape split: `tools/workspace/worker_bodies.py:685` `alive = proc.alive(pid)`; `ProcTable.alive` (`:249-267`) is `os.kill(pid, 0)` → True on success, True on `PermissionError`, **True on any other OSError/ValueError ("probe unanswerable ⇒ True")**, False only on `ProcessLookupError`. So `alive` means "a process with this pid exists, or the probe could not say" — pid existence, not body existence.

Why this is NOT a product defect (measured, not assumed): every safety decision conjoins identity. The named-leak verdict needs `alive and identity_ok` (`tools/workspace/check_system.py`); `identity_ok` = `identify_body()` (`worker_bodies.py:467-519`) requires the SPAWN_MARKER in `/proc/<pid>/cmdline` AND recorded starttime == `/proc/<pid>/stat` field 22. A reused pid yields `identity_ok=False` and is not named live. The reaper's gate is `identify_body`, never `alive` alone. And `alive=False` — the only value that discards a record — comes only from `ProcessLookupError`, a positive observation of absence, so "a live body declared dead" is not reachable. Reuse is refuted in the same payload.

Residue worth keeping: the field NAME overclaims. `alive=True` also covers "probe unanswerable", so the honest name is `pid_exists_or_unprobeable`; nothing in the schema or docs promises more, so it is a naming debt, not a lie. Do not rename it inside a flake fix — the payload key is in the advertised field list (`check_system.py:24`) and `DOCUMENTED_FIELDS` (`test:40`), and the conflated verdict would blur two different findings.

Fix (queued, not applied): test-side injection, ~5 lines, no product change. The in-repo template already exists — `tests/test_worker_body_records.py:47` uses the SAME `PID = 4242` but injects a fake `ProcTable.alive` at `:77` ("liveness is the fake /proc entry, never os.kill") and therefore cannot flake. Note the seam: `CheckSystem._query_worker_bodies` passes no `proc` root down to `list_body_records`, so the patch must target `worker_bodies.list_body_records` / `ProcTable.alive` (the file's own `_patch_records` at `:216` already does this) rather than a temp `/proc`.

Doctrine this adds: **a test that asserts an ambient fact (no process has pid N) is not a control; it is a coin toss that prints a pass.** Assert what the fixture owns, or inject the probe. And: a green re-run after a red is not evidence of a fix — it is evidence that the ambient state changed, which is exactly what this test was measuring.


## 2026-12-07 — DEFECT D1 (gen80 protocol run, Step 2, found live): a pause ...

DEFECT D1 (gen80 protocol run, Step 2, found live): a pause during a reasoning-only phase destroys what the user watched.
Observed: operator watched my reasoning stream live (Thinking block), pressed Pause mid-thought; the block was replaced in the transcript by a grey PAUSED DRAFT row whose whole body is "[Paused by the user - partial draft, resumable]". After resume my context held only that marker - no recollection of thoughts produced a second earlier.
Anchors (read from disk by me): agent/core/agent.py:2664-2668 (draft row = role + `content` only; marker alone when content is empty); :2048 (`content += stream_event.text` only under `isinstance(stream_event, TextDelta)`); :2679-2680 (`reasoning` attached to the pause EVENT only, never the stored row). Frontend side: SessionTab.jsx:1294-1331 reads `msg.text` only, so the durable row provably has no reasoning.
Consequence: the data is in hand at pause time and the row shape drops it. Fix choice still open: store what was shown, or stop labelling an empty row as a draft.
DEFECT D2 (refined during filing - my original hypothesis was WRONG): a pause-side notice DOES exist (agent/core/agent.py:1575-1585, kind='pause_nudge', gated on live state at :1572-1573). The defect is the asymmetry: the pause notice re-reads the state it asserts, the resume notice does not - it is gated on a one-shot flag (armed :1539-1540, guarded :1617-1619) rather than on `restriction_reason`, and enter_reading_mode never clears the flag. So pause -> resume -> pause before the next turn injects "Tool calls are allowed." into history while restriction_reason == 'pause'. Anchors only, NOT yet measured as a live run.
SELF-CORRECTION worth keeping: I twice reported "the draft was empty, nothing was lost, not a defect" - true of `content`, false of what the operator watched. When a user reports seeing something, the screen is an instrument and it outranks a code read of one variable. Second correction: I asserted "there is no pause-side injection" from one screenshot; the code had one all along. A missing thing in a transcript is a hypothesis, not a measurement.
FILED AT: docs/defect-ledger.md (new file, created after docs/audit-pause-stop-timeout.md was found to already own ids D1-D35), with a `!docs/defect-ledger.md` negation added to .gitignore.

## D14 — pause notice sent to a WORKER is invisible to the operator (Gen 80, 2026-12-07)
**Symptom (operator-observed, live):** pause the main agent → red SYSTEM NOTICE with full text in the transcript. Pause a worker → only a grey dashed pill "SYSTEM — Worker paused". The operator cannot audit what the core instructed the worker to do. F1 (what the user SEES must not lie) at the observability layer.
**Root cause (read-only trace, high confidence, file:line):**
1. ONE notice builder: `agent/core/agent.py:1549-1586` (`_apply_pause_reading_mode` → `make_system_notice`, text at `:1575-1586`, buffered into `_pending_warnings` at `:1586`). The worker agent is the same `Agent` class, so `worker_thread.py:5527` → `request_pause()` → same notice, same text.
2. The builder's product is a `role='user'` Message in the child worker's own history (`agent.py:2356-2357` via `_add_to_conversation`). The worker forwarder DROPS user-role events: `worker_thread.py:780-783`.
3. The notice is therefore unobservable by construction. The only UI-facing pause record is the `worker_paused` event with a 5-field body-less dict: `worker_thread.py:5535-5541` (also `:6159-6165`, `:6457-6463`), published to bridge `bridge.py:1828-1836` which forwards `data` verbatim.
4. Render side: `web_ui/frontend/src/components/chat/adaptWorkerEvent.js:427-435` switches on `evt.event` only, prints constant `WORKER_PAUSED_TEXT` (`:19`), sets `client_only: true` → ephemeral styling (`MessageBubble.jsx:628-630`). Never reads `evt.data`.
5. Red notices require `msg.metadata.system_notice === true` (`MessageBubble.jsx:618-621`); worker events never set metadata, so no worker record can render red today.
**Layer verdict:** WRITE-SIDE loss (nothing for a renderer to read), plus a read-side hardcode that must change for the text to become visible. Not a "two diverging builders" problem.
**Generalisation (open, NOT bundled):** `_apply_pause_reading_mode` buffers into `_pending_warnings`, not `_pending_warning_events` (`agent.py:1391/1397`, flushed `:2359`), so this is a special case of "system notices injected into workers are not observable at all" — including truncation/limit warnings. Needs its own measurement of event-stream noise before any generic fix.

## D14b — the worker panel's data -> response copy is a single unguarded line (found while fixing D14, Gen 80)
`web_ui/frontend/src/components/WorkerOutputPanel.jsx:525` is the ONLY code that puts a backend worker-event payload where `adaptWorkerEvent` can read it (`evt.response`). It lives in the generic default branch of the mapping switch (389-538), guarded by `if (!e.request && !e.response)`, and it fires for every lifecycle event that has no dedicated case.
**Why it matters:** if the bridge envelope ever gains `request` or `response` keys, that branch stops copying and payload fields vanish for ALL lifecycle events — not just the pause notice. Nothing failed before D14's fix; the panel would have silently fallen back to a label.
**Current guard:** the D14 seam test (`workerPauseNoticeTransport.test.jsx`) pins it for `worker_paused` only, via a jsdom render of the real panel from the real envelope, plus a mutation probe (break line 525 -> seam test fails, 120 adapter tests stay green).
**Open:** no generic assertion exists that every lifecycle event carrying a `data` payload survives into `evt.response`. Worth one table-driven test over the event types, not N bespoke ones.
**Reusable discipline:** a seam test is only honest if breaking the seam makes it fail. The mutation probe (break, observe red, revert, observe green) is the cheap way to prove a test is not a tautology — used here and it caught the exact hole.

## Gen 81 — timeout matrix first live receipts (2026-12-07/08), three findings
Runtime under test: backend PID 3387376 started 17:01:25Z, `dev` = c79f5724 (code-equivalent; #599 is docs-only and landed after start). Container: proto-2, Docker id 73d4634…a95, `lifecycle_class: persistent`, `owner: workspace`, `grain_required_for_remove: operator`. Criteria pre-registered in `.thoughtmachine/working_docs/gen81-timeout-matrix.json` BEFORE any run. Receipts: `.run/gen81-timeouts/*.log`.

### Verdicts
| test | result |
|---|---|
| T0 control (`echo`, t/o 30) | PASS 0.19 s |
| T2 control pair (`sleep 3`, t/o 30) | PASS `timed_out:false`, 3.2475 s — so `timed_out` is a real discriminator, not a constant |
| T1 exec timeout (`sleep 60`, t/o 8) | timed_out:true, exit_code **-2**, "Command timed out after 8 seconds", 8.1738 s / 8.1720 s — **container EXITED both times** (deterministic 2/2), next exec 409 "is not running", oom_killed false |
| T1 clause 4 (kill/reap block or explained absence) | FAILED twice — the timeout path reports only exit_code -2 + English, no status/reason vocabulary |
| T1b (no poisoned state) | FAIL — 409, container gone |
| T7 post-timeout orphan count | NOT RUN (needs a survivable destructive design; a live container must witness the ps) |
| T3 worker-timeout winds down cooperatively | CANNOT BE TESTED — see finding 2 |
| T5 `wait_for_job` >600 refuses | NOT RUN — tool absent from a sub-agent's surface; my citation `tools/workspace/timebudget.py` does not exist at that path, so the cap behaviour is unmeasured |

### D15 — an EXEC timeout destroys the container, deterministically
`ContainerExecTool` with `timeout: 8` on `sleep 60` kills the whole container, not the command: 8.174 s and 8.172 s on two independent runs, container `running` immediately before and `exited` (uptime 59 s, oom_killed false) immediately after, next call 409 in 0.026 s. Tool docstring states "on timeout the container is killed", so this is designed rather than accidental. Recovery: `ContainerRestartTool` revives the same Docker id in 0.13 s (in place, not recreated).
**Why it matters:** this is the pause bug inverted. Pause now kills the payload and SPARES the container (verified live, attempt 6). Timeout kills the CONTAINER on a `persistent` container whose entire purpose is to outlive the call — so the control designed to bound one command destroys the state it was bounding. Same class as the charter's "a control that cannot do its job must REFUSE, never degrade into a different control."

### D16 — a DISPATCH timeout is declared, reported, and NOT enforced
Two dispatches requested `timeout_seconds: 20`. API reported `requested_timeout_seconds: 20`, `effective_timeout_seconds: 20`, `timeout_clamped: false` — and the dispatches ran **128.9 s** (one blocking 120.2 s exec inside) and **33.2 s** (ten short calls), both `status: final`, both `timeout_triggered: false`.
So the timeout is neither preemptive (it did not interrupt the blocking call) nor boundary-checked (after the 120 s call returned, it did not fire; the worker composed a full report). The reported `effective_timeout_seconds` is therefore a declared value the runtime does not honour.
**Consequence for the infra ruling:** "verify a worker timeout triggers cooperative wind-down" is unmeasurable because there is no timeout event to wind down. Pause was given the ability to interrupt a C-level blocking call; timeout was not. The two mechanisms are asymmetric, and only pause has been verified.

### Security-adjacent finding — restart/remove gating is asymmetric
`ContainerStatusTool` reports `grain_required_for_remove: operator`, yet an AGENT session restarted that same container in 0.13 s with no refusal. If the operator's remove is the containment act, an agent being able to revive it undermines that containment. Either the gate is missing or the asymmetry is intended; it needs an explicit ruling, because it touches F3 (the kill switch must be absolute).

### Method notes
- A sub-agent cannot test worker-level liveness at all: its tool surface has no worker spawner and no `CheckSystem`/`running_workers`/`worker_bodies`. Refusal happens at tool selection and emits nothing quotable. Worker-level measurements are inherently the orchestrator's job.
- T3b's first design failed to discriminate (10 iterations finished at 16.8 s, before the 20 s boundary). Report the non-discriminating run as such rather than promoting it; budget iterations to exceed the boundary by a wide margin.
- `ContainerRestartTool` returning the same Docker id proved the subject does not silently swap between runs.

## D17 — Pause is unreachable for an async/detached worker (operator-reported, Gen 82, 2026-12-08)
**Symptom (operator, live).** With the worker dispatched NON-BLOCKING (`submit_query`), the main session goes idle the moment my turn ends. The session-level `Stop` control greys out (nothing in flight from the session's point of view), and the worker panel offers only **`Stop`** — there is no Pause affordance for a running worker. Operator's words: "When you call the worker async, and you go write a finish message, you go into idle. Then there is nothing I can press."
**Consequence.** An async or detached worker can be STOPPED but not PAUSED. The two mechanisms are asymmetric in reachability, not just in semantics.
**Root of the asymmetry (inferred from the two working cases, to be confirmed by reading the UI + dispatch code):** pause is a DISPATCH-level verb. In attempt 6 the worker was reached by pause because my turn was blocked inside `spawn`; the pause targeted the in-flight dispatch and propagated down to the worker. With `submit_query` there is no in-flight dispatch in the session, so the verb has no route to latch onto.
**Why it matters.** The ruling's requirement — "pause during a SleepTool call" — cannot be executed through the async path at all. "Full control" is therefore not yet true: the operator has stop-reach for a parked worker and pause-reach only for a synchronously dispatched one.
**Fix direction (not yet designed).** Pause must become a WORKER-level verb bound to the worker's live instance, not to a dispatch that happens to be waiting on it. `pause_delivery.py` vocabulary ("acknowledged" = a live instance latched the verb) already implies instance-addressed delivery; the gap is that the UI exposes the control only where a dispatch exists.

### Adjacent finding — `job_status` progress fields are frozen
`Worker(job_status)` returned `status: running` while the job had been sleeping for minutes, with `updated_at` byte-identical to `created_at` and `has_result: false, preview: ""`. So the registry reports a correct-ish state word but records no progress: a caller cannot distinguish "working" from "wedged" by that instrument. Same family as D11 (in-memory job registry) — the job record needs a heartbeat, not just a status.

### Positive finding worth keeping
`SleepTool`'s envelope is already structured for interruption: `{"tool": "sleep", "ok": true, "interrupted": false, "requested_seconds": 120.0, "elapsed_seconds": 120.002, "reason": ...}`. `interrupted` is a real discriminator (like `timed_out` at the exec layer), so the pause-interrupt test has a precise oracle to read rather than a guess about promptness.

## D18 — one worker, four instruments, four different states, measured at a single instant (Gen 82, 2026-12-08)
Measured simultaneously for worker `default` (session 03ee2b77) right after the operator pressed Resume:
| instrument | reported state |
|---|---|
| worker panel header (operator's screen) | `Paused` |
| Workers table (operator's screen) | `ready` (buttons Pause/Stop/Kill/Apply & Kill) |
| `Worker(action='job_status')` for the drained queued query `7e76264a…` | **`running`**, created 23:45:54, updated_at 23:49:53, `has_result: false`, `preview: ""` |
| `CheckSystem running_workers` | `status: "ready"`, `alive: true`, `current_task: null`, `conversation_length: 0` |
**The loudest field:** `conversation_length: 0` on a worker whose panel header shows `ctx: 83.0K / 80.0K`. The liveness record is not stale — it is EMPTY, so it cannot falsify anything, and any audit that trusts it will conclude "no conversation".

### Four separate vocabularies for one lifecycle
`paused` (UI header, and the word the core writes when the operator pressed STOP), `ready` (workers table + running_workers), `running` (job registry), `detached` (dispatcher, when the worker is parked and a dispatch is queued). Infra ruling: these must become disjoint — `paused` = cooperative wind-down, `detached` = Stop/parked/queued, `timeout` = clock. Evidence in hand:
- Stop press produced `{"status": "paused", "message": "Worker paused by user"}` in `job_status` (two intents, one word).
- A dispatch to a parked worker **silently queued** and my blocking spawn timed out after 660 s, reporting a timeout rather than "worker is parked, resume it first". Operator's Resume drained the queue and the job then ran. So the parked state is invisible to the dispatcher and looks exactly like a hang.
- The Workers table QUEUE column read `none queued` while a queued job existed and subsequently drained — the queue display does not read the queue.

### Why this is the operator's central complaint, not cosmetics
He said he cannot trust "what does the llm get? what is shown on the panel?" and that the worker UI is "an educated guess". Four contradictory state readouts, one of which (`conversation_length: 0`) is structurally incapable of being right, is the measurement that proves him correct. This belongs in the W2/W3 sections of the context-injection audit as the worked example.

### Instrument lesson
`CheckSystem running_workers` and `job_status` are two instruments over the same substrate and they disagree; neither is authoritative alone. Per the two-instruments rule: report BOTH and the disagreement, never collapse to one. And the operator's screenshot is a third, independent instrument — it caught the header/table contradiction that no API would have shown.

## D18b — `running_workers.last_heartbeat: null` while the heartbeat event fired seconds earlier (Gen 82, 2026-12-07T23:50Z)
Addendum to D18, with the sharpest receipt so far. Two CheckSystem-family views, same substrate, same instant:
- `event_log` tail contains `[worker_heartbeat] worker:default` with `{"session_id":"03ee2b77…","worker_name":"default","instance_id":1,"instance_label":"default","status":"busy","current_task":"Follow-up context for this query:\nRe…"}` — created_at epoch 1796687402 ≈ 23:50:02Z.
- `CheckSystem running_workers` returns for the SAME worker: `{"status":"ready","alive":true,"current_task":null,"last_heartbeat":null,"conversation_length":0}`.

`last_heartbeat: null` on a worker whose heartbeat fired seconds ago ⇒ the `running_workers` projection is NOT built from the heartbeat stream. It is a separate, empty source of truth. Any consumer (agent, UI, audit) that trusts it concludes "no task, no conversation, no heartbeat" about a worker that is demonstrably busy.

**Vocabulary count is now five for one lifecycle:** `paused` (UI header + the core's word for a Stop press) / `ready` (workers table, running_workers) / `running` (job registry) / `detached` (dispatcher park/queue) / `busy` (heartbeat stream). W3 of the audit must map these onto one state machine and delete the losers.

**Positive corollary (record it too):** the heartbeat `current_task` text starting `"Follow-up context for this query:"` is the only instrument in the whole set that proved which query the worker was actually executing. When "worker looks hung", the heartbeat stream is currently the only honest window — read the event_log, not `running_workers`.

## 2026-12-08 — F4 AGAIN, THIRD VERB — Pause is unscoped (live repro 2026-12...

F4 AGAIN, THIRD VERB — Pause is unscoped (live repro 2026-12-08, gen82).

MEASURED (worker code read, roots): `pause_worker` = `web_ui/backend/routes/workspace_routes.py:1868-1877`, params `instance_id: Query` ONLY — **no session_id parameter exists**. Resolution `:1938` `resolved_session_id = None`, then `:1940-1952` `for subdir in workers_dir.iterdir(): ... resolved_session_id = subdir.name; break` — first-directory-wins, unordered, caller-blind. Delivered via `:2007-2011 signal_pause` + `tools/workspace/pause_delivery.py:172-173`. Log proof: `enter_reading_mode reason=pause` for session `4fe1fea3…` while the pressed panel was `03ee2b77…`.

REFUTED (my own hypothesis): "pause is cooperative so a blocked tool call cannot be paused" — WRONG. `ContainerManager.exec` polls `_pause_requested()`/`_is_interrupted()` every 0.5 s (`infra/container_manager.py:2985-3008`) and kills via `_kill_exec` (`:2772`, call `:2957`) inside `_interrupt`. Had the signal reached that exec it would have died in ~0.5 s. It ran all 600 ticks (`14:17:32 tick 1` … `14:27:33 tick 600`) ⇒ signal never arrived ⇒ pure addressing defect. So the pause test (C1 exit 143) is achievable with ZERO new machinery once addressing is fixed.

WIRE FACT (decides the fix): pause/stop/kill/resume carry ONLY `ws_id` + `name` + `?instance_id=` — session_id never leaves the tab (`WorkerOutputPanel.jsx:653-656` pause, `:623-626` stop, `:680-683` resume; `WorkerManagementPanel.jsx:1023-1027`). The tab HAS `workerInfo.session_id` (`WorkerManagementPanel.jsx:840`) and uses it only for a client-side string `'Cannot pause worker from another session'` (`WorkerOutputPanel.jsx:616/645/673`) — a guard that displays safety and implements none. `stop_all_workers` (`:1520-1546`, `body.session_id`, filter `_enumerate_worker_instances:1504/1513`) is the only verb with session scope: the pattern to copy.

CONSEQUENCE FOR #609 (S1, unmerged): it makes Stop/Kill hit ONE arbitrary session instead of EVERY session. Blast radius down, target still not the caller's. Do not describe it as "the right session windows".

REFUTED (Infra 69 dispatch, 3 of 4 claims): (a) `kill_exec` exists — TRUE (`infra/container_exec_kill.py:508`, CLI `:707`); (b) "wired into docker build" — FALSE, build has only a client-side read predicate (`infra/containers/executor.py:206,223-227` "the daemon was never told to stop"; `ContainerBuildTool` docstring "no kill handle for a build in flight"); (c) "not wired into ContainerExecTool" — FALSE, reachable via `ContainerExecTool:381-385` → `manager.exec:2639` → `_kill_exec:2772`; (d) "timeout failed to call the kill switch" — the timeout NEVER cancels, by written design: `worker_thread.py:3336` "Only the wait ends — the query itself is not cancelled"; `_timeout_triggered` consumers (`:6632,:6664,:6699,:6711,:6746`) are bookkeeping only. So timeout-cancels-tool is a PRODUCT DECISION, not a dropped call.

SIDE FINDING: a worker query timeout leaves its in-flight `ContainerExecTool` orphaned — job `5f1b6b3d` stamped `timeout` at 14:24:30 while the exec kept ticking to 14:27:33.

TOOLING FRICTION (for the fix session): `git_write branch_create` IGNORES `commit`/`base` and always branches at HEAD (measured: asked for 28bc2058, got HEAD `717184bf`); `GitWriteTool` has no branch delete and no reset — so a misbased branch cannot be undone by me. `git_read show_file` uses `path`, NOT `file_path` (file_path error is explicit). `Worker job_status` returns only a truncated `preview`; long results cannot be re-read — long answers must be written to disk by the worker instead.

## 2026-12-10 — Gen83 — TWO path/diagnostic defects cost the operator two fa...

Gen83 — TWO path/diagnostic defects cost the operator two failed commands. Both avoidable, both now rules.

(1) MY ERROR, D4 VIOLATION: I handed the operator `cd /workspace/...` — that is the CONTAINER path for the workspace root. His host root is `~/PycharmProjects/ThoughtMachine-dev`; `/workspace` does not exist on the host. Also true: the operator's shell cwd is unknown at the time he pastes, so a relative `cd .thoughtmachine/tmp/X` fails if he is already inside `.thoughtmachine` (he pasted it twice from there: `.thoughtmachine/.thoughtmachine/tmp/...`). RULE: operator commands must either start with a `cd <repo-root-relative>` that assumes NOTHING, be a single `cd` into a tree already proven to exist, or avoid `cd` entirely by addressing the branch by name (`git push -u origin <branch>`, `gh pr create --head <branch> --base dev` — neither needs that branch checked out). Container paths in a host shell are a lie about the layer.

(2) TOOL DEFECT (open): `git_read` with a `working_dir` that does not exist reports `git executable not available: git command failed (exit code 127)` — it names the WRONG LAYER (missing binary) for a missing cwd, and emits no git output. Indistinguishable from a sandbox that genuinely lacks git, which is exactly the confusion that made me suspect a silent root-checkout fallback. Additionally inconsistent: diffs in container s2-stagea-tests succeed (`execution_mode: containerized`) while `rev_parse` there returns exit 127 — same container, two backends. A diagnostic that misattributes its cause is a control that cannot do its job; it should REFUSE naming "no such working directory", not degrade into a git-missing message.

(3) Also learned about this workspace's topology: worktrees under `.thoughtmachine/tmp/*` are registered in `/home/jojo/PycharmProjects/ThoughtMachine/.git/worktrees/<name>` (main repo) but the directories live inside the `-dev` tree — the `-dev` root checkout is not the repo that owns them. So `git -C <the -dev root>` and `git -C <.thoughtmachine/tmp/field-map>` are DIFFERENT repos with different refs. Always run repo commands from a worktree proven to resolve the branch, not from the tree root.

## 2026-12-10 — FOUND (not yet fixed): token monitor never fires on long cac...

FOUND (not yet fixed): token monitor never fires on long cached sessions. Two independent defects, both proven by reading code on `dev`:
(1) UNDERCOUNT — `agent/core/agent.py:2143` hard-OVERWRITES `state.current_conversation_tokens` with `UsageUpdate.input_tokens`; `agent/core/stream_events.py:85-90` has only input/output fields; `llm_providers/anthropic_provider.py:488` maps Anthropic `usage.input_tokens` -> prompt_tokens, which EXCLUDES `cache_read_input_tokens` + `cache_creation_input_tokens`; `grep -rn "cache_read_input_tokens|cache_creation_input_tokens|cached_tokens" agent/ tools/ llm_providers/` => ZERO hits. So a 460k context that is ~95% cache reads is measured as a few thousand tokens and the ladder stays LOW forever.
(2) RESET TO ZERO — `agent/core/agent.py:2141` `input_tokens = stream_event.input_tokens or 0` then `=:` assignment, so an absent/0 usage report wipes the counter accumulated by `_update_conversation_token_estimate()` (agent.py:1382-1411).
Ladder itself is fine: `state.py:266-271` compares, `:336-344` sets restrictions_active/restriction_reason='token', `tool_executor.py:478` genuinely refuses the tool call. But it only gates TOOL CALLS; a main session at CRITICAL looks normal in the transcript, and per-turn restriction telemetry is emitted ONLY by the worker (`tools/workspace/worker_thread.py:7015-7028` => `cut_by: agent_turn_restriction`) — which is why a sub-agent visibly "got restricted" while the main session ran to 460k.
Enablement: thresholds are only armed when non-None; `state.py:262-265` returns [] silently otherwise. `token_limit` is declared & editable NOWHERE: absent from `resources/default_config.json`, `agent/config/defaults.py`, the UI default payload (`web_ui/backend/config_manager.py:116-146`) and the apply_config mutable whitelist (`:1280-1285` lists only the two thresholds). So no UI path can set the budget at all.
Also settled: there are NO `DEFAULT_TOKEN_LIMIT`/`TOKEN_LIMIT_WARNING_OFFSET` constants and no 80k default in this tree (contrary to my earlier belief about #640) — the real constants are `TOKEN_LIMIT_WARNING_RATIO=0.60` / `TOKEN_LIMIT_CRITICAL_RATIO=0.80` at `agent/config/models.py:86-88` with validator `derive_token_monitor_thresholds` at `:552-592`.
Correction of a dead lead: `agent/core/agent.py:158 AgentConfig.model_construct()` is a fallback inside `config_field_tiers()` (UI tier map), NOT the live config — the main agent's config IS always validated.
Fix sketch: fold cache_read+cache_creation into prompt_tokens at `anthropic_provider.py:488` + `agent/core/llm_client.py:452` (NOT `openai_compatible.py:950`, whose prompt_tokens is already cache-inclusive); guard `if input_tokens > 0` before the overwrite; then decide whether `token_limit` should ship in the UI payload.

## 2026-12-11 — A null grep measured the search environment, not the product: the KB tool is at tools/knowledge_base.py:320 and tracked.

KB tool source located — the "no source hits" finding was an artifact of the searching tool, not a missing file (Gen 70, K0). An outside evaluator grepped for `KnowledgeBaseTool`, `report_friction`, `append_section`, `create_domain`, `verified_against` and reported nothing. Measured: all five are present in-repo. The class is a literal `class KnowledgeBaseTool(ToolBase):` at `tools/knowledge_base.py:320`, registered at `tools/__init__.py:267-268`, and tracked at HEAD — so a `git grep` would find it. The null result reproduces only where `/workspace/.git` is a 0-byte regular file and `rg`/`git` are absent: an index-based search then reads an empty index and reports zero hits silently, with no error. Fix/rule: a null grep is evidence about the search tool, not about the product — corroborate with `grep -rn 'class KnowledgeBaseTool' tools/` before concluding a file is missing. Same failure family as the `wt/` worktree greps that produced two earlier false findings.

## 2026-12-11 — 2026-12-11 · DEFECT (fixed, branch fix/host-bash-footprint-r...

2026-12-11 · DEFECT (fixed, branch fix/host-bash-footprint-rank, commit 773a8d7e): a worker footprint declaring `host_bash: ask` — the CAUTIOUS setting — produced an UNPROMPTED host shell when the session grant was `allow`. Chain: (1) `RESOURCE_CATALOG['host_bash'] == banned|ask|allow`, so `allow` is a legal stored level; (2) `security/resource_catalog.py::GRANT_LEVEL_RANKS` did not contain `allow`; (3) `security_gate._level()` reads any unranked token as 2.0, exactly `ask`'s rank; (4) `_min_permission(effective, override)` keeps the override only when strictly lower, so `2.0 < 2.0` is False and the footprint was DISCARDED — `_min_permission('allow','ask') == 'allow'`; (5) `check_required_categories` applies exactly that call for the worker footprint (security_gate.py:1796-1812), so the worker's `ask` became `allow`; (6) `host_bash_tool` runs an `allow` grain and never reaches its ask branch ("ask requires interactive approval; not available in worker context" → hard deny). Net: declaring LESS authority produced MORE. The code already encoded the true ordering in `_HOST_BASH_CEILING_RANKS` (banned 0, ask 1, allow 2) with a comment saying so — only the footprint path used the table without `allow`. Fix = one entry, `GRANT_LEVEL_RANKS['allow'] = 4.0` (no grain carries both allow and full). Verified absent first: NO test pinned it; the only `_min_permission` test call sites used git/read/write, and every host_bash ask-vs-allow test went through `apply_workspace_ceiling`, which uses the OTHER table and was always correct. Receipt discipline that mattered: the new suite was run BEFORE the fix and produced 4 failed (incl. the end-to-end case returning `(True, "")`, i.e. permitted), then 33 passed after; ripple suites 404/125/66/28 passed, no test needed adjusting. Added a completeness RATCHET rather than just the regression: every string level of every catalog grain must have a rank, parametrized per (grain, level), so the next vocabulary addition cannot silently inherit the 2.0 default; the boolean `container` grain is asserted as the only exemption. ADJACENT, VERIFIED, NOT FIXED: `security_gate.py:384-388` fails OPEN on an unknown ceiling RESOURCE key (logs "fail-open: no ceiling applied" and continues), so a renamed grain silently stops being ceiling-enforced — a ceiling is a security control, that needs its own ticket.

## 2026-12-12 — 2026-12-11 · CORRECTION to the entry above (worker footprint...

2026-12-11 · CORRECTION to the entry above (worker footprint allow/ask collapse, commit 773a8d7e on fix/host-bash-footprint-rank): OPERATOR RULING supersedes the fix. The architecture is three layers only — (1) kill switch / host security boundary, (2) workspace ceiling = max, (3) session grant = effective. WORKERS INHERIT THE SESSION GRANT EXACTLY. There is no fourth layer: a worker definition must not carry a `permission_footprint` at all. So 773a8d7e fixed the arithmetic of a mechanism that is being deleted; the branch must NOT be pushed as a fix. What survives and should be reused: the rank-completeness RATCHET (every string level of every catalog grain must have a rank in GRANT_LEVEL_RANKS, parametrized per (grain, level), container booleans asserted as the only exemption) — that guards the shared table regardless of footprints. Whether `GRANT_LEVEL_RANKS['allow']=4.0` is still needed depends on whether `_level`'s string-comparison branch keeps a caller after the footprint path is removed: `_min_permission` purpose 1 only ever passes Optional[bool]/None, so the rank comparison may become dead code. MEASURE before keeping or reverting that entry. Second, larger lesson recorded here: a footprint that turns `ask` into a hard deny forces users to pick `allow` to make a worker function, which destroys the meaning of `ask` — the silent-downgrade pattern appeared in THREE places in one seam: (a) gate `_min_permission` collapsing allow/ask, (b) `worker_thread` spawn-time filtering REMOVING tools whose requirement needs `ask` (no event bus passed), (c) `host_bash_tool` hard-denying `ask` in worker context. Deleting the footprint layer must fix all three, not just (a).

## 2026-12-12 — Three measured probe results: no Signal Hub exists; pause symptom is a same-colour affordance plus three real state bugs; two genuine container-status lies today and an ungated DELETE removal path; extra='forbid' safe but needs the schema artifact; macOS needs a policy edit.

2026-12-12 · THREE PROBE RESULTS (measured on disk, HEAD = feat/no-worker-footprint-b2 = ecd10398 on dev 009e8bbf)

## 1. "Signal Hub cursor is live" — FALSE. No such mechanism exists in this repo.
Zero grep hits for `signal_hub|SignalHub|signalHub|Signal Hub|signal-hub` across agent/ thoughtmachine/ web_ui/ tools/ security/ session/. Zero for `sequence_number`, `seq_no`, `event_seq`, `inbox`.
- `monotonic` hits are clocks and one LRU counter; `agent/core/agent.py:709,801,1577` is the internal **pause EPOCH** (bumped by `enter_reading_mode()` :1582), compared by inequality only, never serialized, never sent to the browser.
- `_seq` in `web_ui/frontend/src/components/chat/adaptWorkerEvent.js:91,104,134,142` is a **browser-local render-order counter**, not a backend sequence.
- `last_seq` exists only in `tools/workspace/worker_runtime_protocol.py:976-998` — the worker-runtime **process-to-process** channel, never to the browser.
- `cursor`: real monotonic cursors exist at `tools/workspace/job_registry.py:77,387,442` and `tools/workspace/notice_delivery.py:567-731` — backend-internal exactly-once projection, not UI delivery.
- Transport is `web_ui/backend/event_forwarder.py` (215 lines): `broadcast()` at :89-101 is a bare fan-out loop — **no queue, no replay, no sequence, no per-client watermark**. A dropped frame is dropped forever and the client cannot detect the gap. "Hub" exists only as a name in comments (`App.jsx:552,561`).

## 2. Why the status bar "stayed yellow" after a pause — three causes, none of them drift
- **PAUSED and PAUSING are the same colour**: `web_ui/frontend/src/styles.css:83-88` — both `.status-pausing` and `.status-paused` = `var(--warning)` `#f9e2af`. Yellow IS the correct paint for PAUSED (`StatusBar.jsx:19-20` → `status-paused` / "Paused"). The tab strip DOES distinguish them (`styles.css:1560-1566`, `#f1c40f` vs `#f39c12`). Symptom is a missing affordance, not a stale value.
- **There is no pause banner in the frontend at all.** Only banner component is `VaultHealthBanner.jsx`. "No red paused banner" = never implemented, not dropped.
- Mapping/transport eliminated: `paused`→`PAUSED` exists (`web_ui/backend/bridge.py:219`); the default branch is `status-idle` **grey**, so a missing mapping cannot produce yellow; no REST endpoint exposes run state (`session_routes.py:102-110`); no frontend poll writes run state; no react-query/SWR in the tree.

THREE REAL BUGS FOUND (code-confirmed, separate from the report):
- **(A) PAUSED erased microseconds later.** `agent/controller/__init__.py:921-922` settles `PAUSED` when `pause_event.is_set()`, then `:929` emits `session_stop` with `stop_reason or 'completed'`; `bridge.py:4261-4262` → `_to_settling_state` (:241-252) folds that to `IDLE`. Reading mode never produces a `'paused'` stop reason by design (`controller:416-417`), so pausing a BUSY turn always ends grey.
- **(B) Raw `session_stop` paints IDLE unconditionally**: `SessionTab.jsx:1347-1356` writes `receiveStateChanged(..., 'IDLE')` at :1352 **before** the abnormal-reason guard at :1353.
- **(C) A pause can emit no state frame at all**: `bridge.pause()` (`bridge.py:2294-2343`) broadcasts nothing; the no-controller branch (:2317-2328) only sets `_paused_event` and calls `agent.request_pause()` (alias of `enter_reading_mode()`, `agent.py:1703-1711`, builds no Message); `AgentController.request_pause()` returns early when not running (`controller:472-474`). Pausing an idle session changes nothing on screen except the ack line.

**Cheapest honest fixes, in order:** (1) give `.status-paused` a colour distinct from `.status-pausing` (one CSS rule); (2) emit `stop_reason='paused'` at `controller/__init__.py:929` when `pause_event.is_set()` (one expression; keeps PAUSED through the fold); (3) put `state: 'PAUSED'` on the existing pause-ack frame (`server.py:2309-2315`) and have `SessionTab.jsx:961-963` apply it alongside `setPauseIntent(key, null)` — closes (C) with no new transport, no endpoint, no polling. A real banner is a new component, not a fix.
Price of a genuine monotonic sequence later: seq stamping is trivial (single fan-out primitive); the cost is replay ring buffer + resume handshake + per-client watermark + out-of-order tests ≈ 1-2 days for detect-and-reload, ~1 week for a resumable stream. It fixes a class of bugs that is NOT this symptom.

## 3. Container removal — branch not on this checkout, but TWO REAL LIES exist today
`feat/container-remove-persistent` / `e2a088d3` / `_REMOVABLE_LIFECYCLE_CLASSES` → **0 grep hits repo-wide**: HEAD is the footprint branch, so `ContainerRemoveTool` on disk still refuses `persistent` (`tools/container_control.py:1198-1207`). Status payload and behaviour agree for `persistent` HERE; the earlier brief wrongly assumed the branch was checked out.
- **Lie today #1:** `service` advertises `grain_required_for_remove = "container:true"` (`container_control.py:710-718` `else` branch) but `ContainerManager._agent_access_denial` refuses it (`infra/container_manager.py:4182`, `:5267-5280`, `thoughtmachine/container_record/lifecycle_policy.py:167-205`: `service` → `agent_reachable=False`).
- **Lie today #2:** unclassifiable/`None` also advertises `container:true` while the manager refuses with `REASON_UNKNOWN_LIFECYCLE_CLASS`; the tool's own comment at :636-641 admits this.
- `operator` is not a permission grain at all — vocabulary is `container:true`, `filesystem:*`, `git:*`, `host_bash`. `grain_required_for_remove: "operator"` is a category error even where behaviour is right.
- **SECURITY FIND — `DELETE /api/workspace/{ws}/containers/{name}` (`web_ui/backend/server.py:5978-6014`) is a second removal path with NO lifecycle allow-list and NO `_container_write_allowed()` ceiling gate**, unlike the record-action route (`:6359` allow-list, `:6436` class check, `:6443` ceiling check). It resolves a caller-supplied name via `_find_container_id` (:5267-5276, linear scan) then calls `manager.remove`. Only class gate is downstream `_agent_access_denial`, which blocks just `resource`/`service` — and names a `service` container "Resource container access denied" (wrong noun, same F1 class). Not agent-reachable (agents get tools, not this API), which is why the docstring leaned on "surface separation" — but that holds only while the tool is the STRICTER of the two, and stops holding the moment the tool is relaxed.
- Prior art before touching the field: `.thoughtmachine/working_docs/wave-container-remove-grain-removal.md:157-171` — same defect one wave earlier (`container:remove` → `container:true`), already required updating `tests/test_container_status_describe.py` ~109,123,129,153.
- Consumers of the field: **0** in `web_ui/` (frontend+backend). Blast radius is agent payload, tests, docs.

## 4. `extra='forbid'` on WorkerDefinition — VERDICT (b) SAFE, with an artifact cost
- Current: `agent/models/worker_definition.py:74` `ConfigDict(populate_by_name=True)` (no extra → ignore). No field carries any alias; `populate_by_name` is vestigial.
- The `mode='before'` footprint validator (`:177-188`, helper `:30-60`) runs BEFORE the extra check and returns a fresh dict with the keys removed — proven by the shipping `AgentConfig` precedent (`agent/config/models.py:717` `extra='forbid'` + same validator `:499-511`, pinned by `tests/test_worker_footprint_deprecation.py:171-188`). Legacy `permission_footprint`/`worker_permissions` keep loading; NO deprecation window needed.
- On-disk inventory: 558 JSON files scanned; exactly ONE live definition file with a key outside the 15 — `.thoughtmachine/workers.json` entry `default`, carrying `permission_footprint` (popped). `resources/worker_templates/default.json` clean.
- **Real cost:** `resources/worker_definition_schema.json` must gain `"additionalProperties": false` — three tests compare it to `model_json_schema()` (`tests/test_worker_definition.py:138-149`, `tests/test_worker_permission_hardening.py:452-457`, `tests/test_worker_definition_reasoning_effort.py:151-153`). **No schema generator script exists in-repo.**
- Behaviour delta to declare: unknown keys in POST/PUT/PATCH → 422; `GET .../workers/blueprints` now 422s as a whole if any single `workers.json` entry carries an unknown key (today silently dropped). Templates endpoint keeps skipping-and-logging. No test asserts that `WorkerDefinition` tolerates an unknown key — nothing to invert, only to add.

## 5. macOS spawn — re-stated, unchanged
No code change needed (`worker_runtime_process.py:763` `start_method="spawn"` → `:848-850` `get_context(method)`; module-level target; factories travel as TEXT; tests pin it in 4 modules). The gap is **governance**: `platform-matrix-macos.yml` check names are absent from `REQUIRED_CHECKS`, so red macOS is reported but not merge-blocking. The audit is already answered; the open action is a policy edit.

## 2026-12-12 — Editing a file listed in HANDOFF's manifest reds EIGHT required checks

**Symptom.** PR #668: 8 required checks red (Contract Gate; Platform Matrix macOS + Ubuntu full
suites; Installer version-contract; Python Version Matrix 3.11/3.12/3.13/3.14 unit tests). Two
failing tests: `test_checked_in_handoff_matches_fresh_generation` and
`test_every_recorded_hash_matches_the_file_on_disk` ->
`AssertionError: docs/ARCHITECTURE_MACHINE_MODEL.md does not match its recorded sha256`.

**Cause.** Commit 2d24d661 rewrote §3 removal-policy prose in
`docs/ARCHITECTURE_MACHINE_MODEL.md`. That path is entry 5 of `MANIFEST` in
`scripts/gen_handoff.py`, and each of the ten manifest entries records a `sha256:` of the file's
BYTES inline in `.thoughtmachine/knowledge/project/HANDOFF.md` §2. Changing the doc without
re-recording the digest makes the router describe a tree that no longer exists. One stale digest
-> 8 reds because all eight jobs run the same suite on different platforms/versions.

**Fix (and the rule).** `.thoughtmachine/knowledge/project/HANDOFF.md:23`, recorded
`042d4f47…0acf4` -> `41a48155…d9b4`. **Rule: any commit that touches a `MANIFEST` path (or
`PRIORITIES.md`'s open items) must carry the router update in the SAME commit.** MANIFEST paths are
`PRIORITIES.md`, `docs/CONTROL_PLANE.md`, `MANDATORY_STOP.md`, `architecture_invariants.md`,
`docs/ARCHITECTURE_MACHINE_MODEL.md`, `machine_history_and_vision.md`, `vision_ledger.md`,
`ORCHESTRATOR_GUIDE.md`, `CI_PROCESS.md`, `INFRA_ONBOARDING.md`. `PRIORITIES.md` is the ADVISORY
member and records no digest.

**Trap: a full regeneration CANNOT satisfy the contract on this tree.** `scripts/gen_handoff.py`
parses ALL of `PRIORITIES.md` (deliberate, the C33/C96 fix) and therefore emits 7 queue bullets
(C134–C140) the checked-in block omits; `test_queue_block_names_only_items_that_are_still_open`
then reds with `router_ids - live_open = ['C134'…'C140']`. Measured on e587774b's tree: 67 ids
emitted vs 60 counted live, because the test's `_live_region()`
(`tests/test_onboarding_bundle_contract.py:155`) cuts at `^## Archived` (PRIORITIES.md:785) while
the generator does not. `test_checked_in_handoff_matches_fresh_generation` deliberately EXCLUDES
the queue block from its byte comparison, which is exactly what makes the one-line digest patch
legitimate rather than a hand-edit around a test. **Open defect: generator and `_live_region`
disagree; fixing it is a contract redesign, not a digest fix.**

**Receipts.** `tests/test_onboarding_bundle_contract.py` -> 13 passed, 1 skipped (worktree, no git
binary). Contract Gate's own pytest list executed end-to-end: stale digest = `2 failed, 773
passed` (both failures in that one file); fixed = `775 passed, 14 skipped, exit 0`. The single
skip that matters is `test_pinned_dev_sha_is_an_ancestor_of_dev` (needs git); verified out of band
with the git tool: **7bf3f1ab IS an ancestor of e587774b**, so it passes on the runner.

**Lesson.** My local "105 passed" was a green on the wrong tree: it covered the container suites
and nothing else. The onboarding/contract suite was never run before I pushed.

## 2026-12-13 — SECURITY MEASUREMENTS, Gen 71 (2026-12-12) — vault reachabil...

SECURITY MEASUREMENTS, Gen 71 (2026-12-12) — vault reachability. Two instruments (targeted grep/read by workers, cross-checked by the main agent reading the same lines). All citations are file:line in this tree at dev `fcf6b0aa`.

FINDING 1 — the vault is NOT on any container mount (good, and it re-ranks a ticket).
Mount construction exists in two places: `infra/containers/executor.py:1057-1083` (the `tools/docker_code_runner.py` path; MountSpecs built at `:1159-1168`) and `infra/container_manager.py:2390-2408`. Both mount exactly: the workspace (`/workspace`, rw iff `workspace_mode == "rw"`), a docker volume `tm-packages-<ws_id>` at `/home/agent/.local`, and — only when the workspace `.git` is a FILE — a zero-byte `<vault>/workspaces/<ws>/.git-shadow-mask` at `/workspace/.git` read-only (`container_create.py:150-156`). `/home/agent` and `/tmp` are tmpfs (`executor.py:1034-1037`). **`$HOME` is never a mount source anywhere in the tree** (mount-site inventory: `executor.py:1058,1068,1079,1160`, `container_manager.py:577`, `container_create.py:151`, `container_registry.py:193,223`, `resource_container_manager.py:1206`). Resource/git-sandbox containers mount the workspace unconditionally rw (`infra/container_registry.py:680-693`). Worker containers add no mounts (`tools/workspace/worker_container.py` has none).
Consequence: a session cannot reach the vault from inside a container; `<vault>` is simply absent there.

FINDING 2 — vault path resolution, and the one configuration that inverts Finding 1.
`thoughtmachine/vault.py:29-39` is the ONLY definition: env `THOUGHTMACHINE_VAULT_ROOT` (expanduser+resolve) else `Path.home()/".thoughtmachine"`. One vault per OS user, created 0o700 (`vault.py:77-87`) — a same-uid control only, no barrier to a process running as that user. Per-workspace data lives INSIDE it (`<vault>/workspaces/<ws>/`, `thoughtmachine/workspace_capabilities.py:236`). The env var is honoured host-side only and is never consulted when building a mount list (no mount source derives from it), and containers do not receive it (`executor.py:1086`). So if an operator points `THOUGHTMACHINE_VAULT_ROOT` at a path inside a mounted workspace, the vault becomes a writable subtree of the rw `/workspace` bind. **No containment guard exists** (grep `vault_root` across `infra/`, `tools/`, `security/` finds only host-side record/Dockerfile readers). Low likelihood (operator misconfiguration), high impact; unguarded today.

FINDING 3 — host_bash DOES expose the vault, past two independent operator switches, and is audited fail-closed.
Chain: `tools/host_bash_tool.py:321` → `host_run()` → `thoughtmachine/host_port.py:859 subprocess.Popen(argv, shell=True, ...)`, running as the vault-owning OS user. Gates: (a) grain `host_bash` must be `allow` — `AUTHORIZED_VALUES["host_bash"] = frozenset({"allow"})` at `host_port.py:82-88`, so an **`ask` grant cannot be spent through the port at all**; (b) `<vault>/workspaces/<ws>/config.json` must carry `allow_host_resources: true` (strict JSON boolean, `tools/host_resource_policy.py:69-74`), enforced at `host_bash_tool.py:274-285`, `security/security_gate.py:1362-1379`, `host_port.py:719-727`. Defaults are safe: `SessionPermissions.host_bash` default `'banned'` (`thoughtmachine/security.py:159-162`), `allow_host_resources` absent ⇒ False. Worker context refuses `ask` outright (`host_bash_tool.py:296-304`, "no interactive operator exists").
**NO PATH RESTRICTION FOUND**: the only containment is the initial cwd, pinned to the workspace root (`host_port.py:485-530`, applied `:813-821`); command text is never inspected (`_build_argv` with `shell=True` returns `[command]` verbatim, `:551-556`). The cwd pin is trivially defeated by absolute paths or `$HOME` (HOME survives env stripping — only credential-shaped keys are removed, `host_port.py:119-121`, `:826-834`). So `cat $HOME/.thoughtmachine/system/providers.json` and the credentials dir are readable, and the vault writable, once allowed.
Audit: fail-closed PRE row before exec (`host_port.py:838-855`) and POST after (`:889`) with argv/shell/cwd/workspace_id/session_id/grain; unwritable audit ⇒ `PermissionError` and nothing executes (`_write_audit_or_refuse`, `:303-309`). Plus best-effort `host_bash_audit.jsonl` (`host_bash_tool.py:145-175`). Detection, not prevention. No actor/user id, only workspace+session.

FINDING 4 — a SECOND host-execution door bypasses the chokepoint and its audit.
`tools/kb_schema.py:597` states the design intent: "Host execution has exactly ONE door in this repository: `host_run()`". The MCP stdio server spawn is a documented exception: `tools/mcp_client.py:239 subprocess.Popen([self.command] + self.args, ...)`, with the comment at `:227-238` ("DEFERRED HOST EXECUTION — DO NOT MIGRATE YET … bypasses the thoughtmachine/host_port.py chokepoint"). Command comes from MCP server config, not agent free text, so it is not agent-authored — but it is host execution with no grain check and no `host_port_audit.jsonl` row. This is the "control that cannot do its job" class: the invariant is documented, the door is open, and nothing tests the invariant. Needs either migration or a named, tested exemption.

FINDING 5 — the unauthenticated `POST /api/vault/repair/apply` is NOT the top of the risk list, and gating it with the existing pattern would be wrong.
`web_ui/backend/vault_repair_routes.py` handler has no auth/role/grain check (only body validation + origin middleware). The house pattern for a mutating HTTP route is `_container_write_allowed(workspace_id)` (`web_ui/backend/server.py:6137-6158`) and its docstring states the design fact: "HTTP carries no session object, so the workspace permission ceiling … is the sole positive authority". It is **target-keyed, not caller-keyed**. Applying it here would let workspace X's `filesystem: write` authorise a mutation of EVERY workspace's session config — an F4 violation (one workspace's authority reaching another). There is no caller identity at the HTTP layer at all: one shared token (`web_ui/backend/auth_token.py:1`), no `require_operator`/`require_role`/`require_admin` anywhere. A JSON-body "role" flag would therefore be theatre. Engine is also reachable directly by anything that can run Python (`thoughtmachine/vault_repair.py:1557 run_repair`, CLI re-entry `:1791`). Correct gate is a browser-side authority (httpOnly cookie + CSRF) bound to the human, or an explicit operator scope — a vocabulary decision, not a patch. UI blast radius: `web_ui/frontend/src/globalApi.js:81-93` and `VaultHealthPanel.jsx` (Auto-Repair posts `{repair_ids, confirmed:true}`), and the shipped bundle `web_ui/frontend/dist/assets/index-*.js` already contains the call.

UNVERIFIED, recorded so nobody upgrades them to facts: exact directory of `agent_config.json` (referenced by basename at `thoughtmachine/vault_repair.py:195`); whether `<vault>/credentials/` matches that name today (capability is filename-independent); whether the env var is attacker-influenceable on the host.

## 2026-12-13 — MCP HOST-EXECUTION DOOR, measured Gen 71 (2026-12-12), dev `...

MCP HOST-EXECUTION DOOR, measured Gen 71 (2026-12-12), dev `fcf6b0aa`. The operator's ruling was "migrate `tools/mcp_client.py` onto `host_run()` immediately — the invariant must be true". Measurement shows that as literally specified is NOT a wiring change. Two independent blockers, both cited.

THE CLAIM vs REALITY. `thoughtmachine/host_port.py:1-47` states it is "the ONLY module in `thoughtmachine/` or `tools/` permitted to import `subprocess`". Aspirational, not current — **three doors exist**:
- A `thoughtmachine/host_port.py` `host_run` (`:617-628`): registry identity (`_check_identity:371-427`), workspace kill switch (`:712-727`), grant via `AUTHORIZED_VALUES` (`:82-124`), cwd containment (`:485-530`), env credential stripping (`:826-834`), fail-closed PRE audit (`_write_audit_or_refuse:303-309`, row at `:836-855`), POST audit `:886-903`. Strongest. **Exec-and-collect only**: `Popen(..., stdout=PIPE, stderr=PIPE)` at `:859-867` with no `stdin=`, blocking `communicate(timeout=…)` at `:877`; `HostRunHandle` (`:167-194`) poll/wait/kill all raise `NotImplementedError`; `host_run_async` (`:914-941`) is a stub.
- B `security/sandboxed_execution.py:145` `subprocess.run` — supports `input=`, checks `session_permissions` (`_check_permission:157-205`), but has NO audit, NO kill switch, NO session registry.
- C `tools/mcp_client.py:239` bare `Popen` — ungated at spawn; gated only per tool call by `required_categories=["mcp:connect"]` (`tools/mcp_manager.py:223-224`) enforced at `agent/core/tool_executor.py:770` with fail-closed workspace resolution `:743-800`.

BLOCKER 1 — API SHAPE. MCP needs a long-lived bidirectional stdio child. The port cannot express one (see A). Fixing this means a new streaming spawn entry point + a new spawn/exit audit lifecycle (today's POST row assumes an `exit_code` exists).

BLOCKER 2 — IDENTITY IS ABSENT AT THE SPAWN SITE. `StdioMCPClient.__init__` (`tools/mcp_client.py:209-215`) and `start()` carry `command, args, env` only; `mcp_manager.start_all()` (`:261-299`) and `get_mcp_manager()` (`:322-339`, a PROCESS-GLOBAL singleton) carry no `workspace_id` and no `session_id`. The only frame with a session id is `Agent.__init__` (`agent/core/agent.py:651-655`), two calls up and in a daemon thread, with `session_id` possibly `None`. `MCP_CONFIG_PATH` is process-cwd relative (`tools/mcp_manager.py:79`). The env vars `THOUGHTMACHINE_SESSION_ID`/`THOUGHTMACHINE_WORKSPACE_ID` exist only for CONTAINER env (`infra/container_env.py:30-31`), never set on the host process. `host_run` refuses when the session is not in the registry unless `effective_permissions` is passed — and passing that from the spawn site is the spawn site declaring its own authority, i.e. THE FORBIDDEN BYPASS. Rejected, not an option.

WHY THE OBVIOUS MIGRATION WOULD BE A LIE. Attributing the global child to the first session makes every subsequent call — including calls from other workspaces — audited under a session that did not make it. That is an authority snapshot outliving the moment it was true, and an audit trail that lies about origin. Unacceptable even though it makes the test pass.

THE PRECEDENT THAT SOLVES IT: `tools/mcp_server_connect.py:96-109` already spawns an MCP stdio server WITH truthful identity — `self.workspace_id`, `self.session_permissions`, `required_category="mcp:connect"`, and `input=<initialize JSON>` — via door B. Spawning at TOOL-CALL time makes identity truthful by construction; spawning at process start cannot.

OPTIONS (operator ruling needed; not a patch):
- O1 plumb the first session's identity down through manager→client→new `host_spawn`. Smallest diff; knowingly false attribution for later sessions; MCP silently stops working wherever `session_id is None` (the port correctly refuses).
- O2 make the manager per-workspace, then O1. Kills cross-workspace reuse; still one session per child.
- O3 spawn at tool-call time, following `mcp_server_connect.py`. Truthful; removes the singleton; collapses doors B and C toward A. Largest blast radius (per-session lifecycle, warm-up latency).
- O4 (pass `effective_permissions` at the spawn site) — REJECTED as the forbidden bypass; recorded so the record shows it was considered.

ALSO NEEDED UNDER ANY OPTION: streaming spawn API in `host_port.py`; spawn/exit audit lifecycle; env collision — `mcp_client.py:222-224` passes `os.environ.copy()` + server env, which the port refuses/strips for credential-shaped keys (`CREDENTIAL_SHAPED:119-121` matches `*_TOKEN|SECRET|PASSWORD|KEY|PAT|CREDENTIALS`), so an MCP server legitimately needing e.g. `GITHUB_TOKEN` would break without `credential_inject=True`; cwd shifts from inherited process cwd to the workspace root.

SEQUENCING RULED BY MAIN AGENT: this is a V3 blocker, not a Mac-launch blocker. Do not land an architecture change during the endgame. First make the CLAIM honest and pin the DOOR INVENTORY with a test (no behaviour change), then do O3 for V3.
