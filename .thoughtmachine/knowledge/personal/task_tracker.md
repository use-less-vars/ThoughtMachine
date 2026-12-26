# Task Tracker — index (2026-10-29)

Hot file. The full work log (2026-08-20 to 2026-10-29) was archived on
2026-10-29 to `personal/task_tracker_archive_2026-10-29.md` (522,853 B,
2,059 lines, 298 `## ` headings). Prior archives: `archive/archive_tasks_c.md`
(2026-09-28), `archive/archive_tasks_b.md`, `archive/archive_tasks_a.md`.

Do NOT rename or move either file: `tools/knowledge_base.py` hard-codes
`personal/task_tracker.md`, and `_mode_status` reads the FIRST Current Status
section (from that heading to the next level-2 heading).
This file must keep the sections Current Status, Active Tasks and Completed.

**Pointer format.** `archive:LNNNN` = line NNNN of the task-tracker archive
**as it exists today**. A 4-line header was prepended, so
**archive line = original line + 4**. Tracker spans: head/undated L7 to L656;
08-20 to 08-31 L32 to L430; 09-01 to 09-12 L426 to L1169; 09-17 to 09-30
L1173 to L1400; 10-04 to 10-11 L1411 to L1595; 10-12 to 10-21 L1603 to L2006;
10-23 to 10-29 L2016 to L2047.

Relocated: 6 older blocks (10116 B) -> `_archive/personal/task_tracker_2026-12-24.md` [kb-relocated: archive=_archive/personal/task_tracker_2026-12-24.md; blocks=6; bytes=10116; split=2026-11-18; sha256=7fbe445df5d414ca39f2038ec8425263edbae08794c6d21d2afcfdb0cc4611b3]
## 2026-11-18 — ## PROGRESS 2026-11-18 (worker runtime pass) — step 1 of 5 l...

## PROGRESS 2026-11-18 (worker runtime pass) — step 1 of 5 landed
- Branch `fix/worker-presence-contract`, worktree `.worktrees/fix-worker-presence`, off dev f66345d. **Commit 2f2f75fa**: `worker_is_live` predicate + `WorkerRuntimeHandle.alive` + resolver rewired + 24 contract tests. Independently verified: 24 passed, 105 passed across the four neighbouring suites, nothing skipped. NOT pushed yet (no operator round-trip requested).
- PR #410 still open on `ci/contract-ledger-tripwire` (separate worktree); its citations/ledger work is untouched by this branch. Do not merge these two branches into each other; both are off dev.
- Next, in order: (1) E3/E4 dedupe+caps (stops the orphaned-child chain), (2) E6 truth fields (check_system + check envelopes), (3) E-stamp (required `mode`, announce from ctor, loud unknown at readers — this is the "we believed threads/processes for a week" fix), (4) commit the design note as `docs/design-worker-presence.md` so the contract outlives this session, (5) THEN the deferred verbs (join/pause/stop/reset/force-stop need mode-aware verbs, not predicate swaps).
- Verification pattern that works: implement with one worker, then have a SECOND worker run the exact pytest command and paste raw output. The self-report and the measurement disagreed nowhere this time, but the independent run is cheap (~95s) and is what turned my earlier wrong diagnosis into a measurement. Always `| tail -15` and `-p no:warnings` when collecting test names (the warning wall eats the tail).
- Operator context: engineers return in ~1h; the week-long confusion (believed processes while running threads) is now explained mechanically by the three-fallback mode problem — lead with that.

## 2026-11-19 — ## Gen 70 — Lead onboarding audit: filed findings (record, d...

## Gen 70 — Lead onboarding audit: filed findings (record, did NOT fix). PRIORITIES.md is not writable via the KB tool, so these need pasting across. Proposed IDs C95+ (next free is at least C95: C94 exists only as branch `c94-ruleset-gate` with no entry).

**Method.** Two parallel read-only audits (default: contract doctrine; default2: trust boundaries) plus a state audit reusing default's context, then independent verification of the three load-bearing claims by the lead's own git tools. NOTHING was executed: `host_bash` is denied by the session grant and the Docker runner has no workspace mount, so "the suite passes" and "CI is green" remain unmeasured — reported as unknown-by-construction, never as fact.

**S1 — the onboarding router lies and its own test protects the lie.** **Open, high.** VERIFIED at HEAD `546914b2`: `HANDOFF.md` states "`dev` at `3eef2b56`" while `dev` = `7bf3f1ab` (Gen 62 era vs Gen 70). The generator is not at fault; the *pin* is: `tests/test_onboarding_bundle_contract.py:93` `PINNED_DEV_SHA = "3eef2b56"` is a deliberate literal so the byte-equality test can run on a git-less sandbox. Consequence: the router's staleness is structurally undetectable, and the first document every new seat reads names a generation five behind reality. Fix needs both halves — keep the portable byte-equality, AND assert the pinned SHA is an ancestor of `dev` (or that it was regenerated in the same change; the coupling is documented at `:88-92` as manual and unenforced).

**S2 — the live queue is invisible to the router (C33 recurring, new mechanism).** **Open, high.** VERIFIED: `scripts/gen_handoff.py:285` does `priorities.read_text().split("## Archived")[0]`, so every C-item pasted BELOW that heading is silently dropped — C74–C94 are. Separately `:110` filters closed-ness on `**Landed**` alone, so **C39** (Disproved), **C60** (FIXED) and **C68** (Done) are still advertised as "First task". The C33 fix landed the block-parser but left the queue *slice* and the *done-vocabulary* unrepaired. This is the second generation in which an item was invisible to every generated handoff.

**S3 — the verification debt has migrated from the code into the documents.** **Open, meta.** Three consecutive generations produced work whose *record* is wrong while the *code* was fine: C45 is fixed at HEAD but listed Open (brief now rides a `role="user"` message, `worker_thread.py:1668-1690`; `_initial_context` IS in `_OPTIONAL_KWARGS`, `worker_runtime_process.py:125-127`; the demanded regression test exists at `tests/test_worker_timeout_audit.py:1082-1113`); C46 is half-landed (doctor reachability pin exists, kill-switch scan root still `("tools",)` at `test_host_port_kill_switch.py:53`, so `thoughtmachine/**` has import coverage but no reachability coverage); and S1/S2. Consequence for planning: the next sprint's highest-yield work is *claim* repair, not code repair.

**S4 — contract-driven design is load-bearing in exactly one artefact.** **Open, structural — needs a ruling, not a fix.** Zero of ~570 test files reference any `.thoughtmachine/knowledge/project/design_*_contract.md`; the gated artefact is only `docs/CONTRACTS.md` (16 hand-enumerated test files + `scripts/verify_doc_citations.py`, required check, ~40 s). Parity (`tests/test_contracts_ledger_parity.py`) enforces cited ⊆ run and file existence — not line numbers, not verdict strings, not run ⊆ cited. `design-process-isolation.md` (746 lines of `path:LINE`) is checked by neither gate. So the ledger is checked and the specifications it derives from are prose-governed. This is the single largest gap between the paradigm the project adopted and the paradigm it enforces.

**S5 — the worker-is-a-process contract is not mutation-proof.** **Open, cheap.** Contract 3 is correctly marked PARTIAL in the ledger; the mechanism is `tests/test_worker_is_a_real_process.py:293,300` asserting against the *imported* `DEFAULT_RUNTIME_MODE`, so flipping the constant to `MODE_THREAD` keeps the suite green. Cheapest real fix: pin the literal `"process"` and assert child PID ≠ parent PID.

**S6 — test-side false green.** **Open.** `tests/security/test_git_hardening.py:88-96` carries a module-scoped autouse fixture that `pytest.skip`s the WHOLE file when `git` is absent, dropping the fail-closed `FLAG_ERROR` assertions while reporting green. `test_gate_contract.py:359-363` replaces `get_effective_permissions` — the enforcement site it claims to test; `test_security_gate_disk.py:321-330` replaces `apply_workspace_ceiling`. Both unmarked as exceptions. Same class as the anti-vacuity floors that were caught lying twice (3827→7600, 125→300).

**S7 — tool defect: the KB tool can enumerate domains it cannot read.** **Open, small.** `KnowledgeBaseTool mode=list` advertises every custom domain under `.thoughtmachine/knowledge/project/`, but `mode=read` resolves names against only the six standard domains: `domain=MAIN_ONBOARDING` and `domain=project/MAIN_ONBOARDING` both return "Unknown domain". Verified twice this session. Every reader therefore needs the workaround `git_read show_file path=.thoughtmachine/knowledge/project/<FILE>.md`. Same family as the recorded "the KB tool refuses `domain=PRIORITIES`". The machine's memory is readable only through a workaround, and the tool advertises a surface it does not have.

**S8 — doc-vs-code drift in the trust seam.** **Open, trivial.** `worker_thread.py:2003` `class WorkerThread(threading.Thread)` still docstrings "A worker runs as a daemon thread on the host", while `worker_runtime.py:90` is authoritative (`DEFAULT_RUNTIME_MODE = MODE_PROCESS`). `worker_manager.py` also duck-types the spawn result as a thread object.

**Not re-litigated here (see the audits):** C61 remains the largest open correctness item (sleep(200) under a 60 s budget completed in 205.63 s, `timed_out:false`); C74/C75 remain the gap between the host-port claim and what CI enforces; `reliability_log.md` rows 38-40 remain UNVERIFIED and must not be laundered into narrative.


## 2026-11-19 — ## CLAIM + baseline correction (from lead, orchestrator seat...

## CLAIM + baseline correction (from lead, orchestrator seat)

**CLAIMED by agent: `tools/workspace/worker_thread.py`** (and by extension worker_timeout.py / timebudget.py / tool_executor.py if touched — lead holds no open strand there; #419 landed and nothing is in flight).
Condition set by lead: (a) agent does NOT commit — lead holds git:write, agent sends the diff and lead commits; (b) if lead needs a change in that file, lead asks agent and agent makes it. One owner at a time.
Open friction to raise: the agent tool surface DOES have git_write, so "you don't commit" is a protocol choice, not a capability limit. Each iteration on worker_thread.py now costs a paste round-trip and the agent cannot self-verify the committed tree.

**Baseline correction (MEASURED via git_read log):** dev tip `7c5b7117`. `c6424e08` (#417), `3c3274c2` (#418), `b03f8cb1` (#419), `7c5b7117` (#420) ALL MERGED. My earlier "417/418 green → merge them" was stale advice.

**#419 IS MY WORK (MEASURED):** blob `2e585a1bcdcebda26e113fa93b605dbf5e623355` for `tests/test_worker_control_plane_paths.py` is identical at `b03f8cb1` and at my `35e8dcd1`. 336 lines, 5 tests, byte-identical. PR #422 (opened by operator) is a DUPLICATE of merged #419 → close it, do not rebase it. New work must start from a fresh branch cut off `7c5b7117`.
Note: squash-merge makes ancestry checks meaningless — blob equality is the correct instrument here, not `merge_base`.

## LEAD RULINGS this turn
1. **Modes may NARROW, never OVERRIDE.** A mode that greys every tool including ticked ones is a blanket lock-state BUG, not architecture. Sanctioned operator toggle path = workspace ceiling/capabilities; the ONLY two owners of tool grants are `get_effective_permissions` and `get_workspace_capabilities`. Never a mode. **VOCABULARY CORRECTION: there is no `SecurityGate` class** — C2's wording still says so; do not cite it as a class.
2. **Spawn default: BLOCKING STAYS DEFAULT, async is explicit opt-in.** Order: instance write-through → instance-key the job registry → land opt-in async WITH documented semantics for submit_query/job_status/join/wait_for_job → only then discuss flipping the default. Rationale: flipping a global default is "a mode-switch wearing a different hat".
3. **Row 7 is bounded to me, the worker half only** (web_ui `WorkerOutputPanel`, dead `workerInfo.started`). The fix must be ATTESTED, not claimed: an element may not display a state it cannot name the source of — render the substream it read, or render UNKNOWN. Ledger row stays amber until that holds.
4. **Do NOT call 85.3K-vs-80.0K a fail-open yet.** Find the PROVENANCE of the 80.0K first: declared budget (→ C61's class, real ticket) vs UI redline vs display threshold (→ mislabeled display). Rule: "a proxy is not a measurement."
5. **`CheckSystem(running_workers)` returning [] while a worker answers is a SEPARATE defect and is the LEAD's** (session status surface). Mine is only the instance_id write-through.
6. instance_id is NOT "never written": lead's spawn envelope returned `instance_id: 1, instance_label: "default", spawned: false`. So inspect reads a DIFFERENT OBJECT than the spawn path writes. Three simultaneous nulls (instance_id, runtime_mode, child_pid) = wrong object, not three omissions.
7. `default2` hypothesis (lead's, weaker and worse than cross-session leak): if the instance dimension is never persisted, a second spawn cannot be disambiguated by instance, so `name` gets suffixed. → default2 is a NAMING workaround; the 3rd component of the (session_id, name, instance_id) key may be decorative. TEST: is the key ever used to LOOK UP an instance, or is `name` the real key? If name is real key, the collision is INTRA-session re-spawn, not cross-session.

## GO given
mode-gate probe, async semantics brief, job-registry instance keying, C36 trust test, worker_thread.py. Read #419 first (done). Report back when the mode probe has a verdict — it gates W9 for both sides.

## 2026-11-21 — **2026-11-21 (J2) — state anchor and open queue.** Verify be...

**2026-11-21 (J2) — state anchor and open queue.** Verify before use; nothing here is measured for you.

LANDED: dev = e8da75c4 (#432 addendum writeback loss, behaviour verified by receipt re-run: two entries written mid-turn survived the end-of-turn stale save; recited from the prompt).
OPEN PRs: **#434** test/invariant-ledger-parity @ f0cec69b — invariant↔contract parity; host-verified NO (`python` absent on host, use `python3`); CI is the only host instrument so far. **#433** fix/addendum-read-seam — read seam + single-read panel (10 frontend tests green on two instruments); unmerged.

NEXT, in order (security → features → worker lifecycle):
1. Contract 4 = host chokepoint (§2 of the invariants doc) → move `tests/test_host_port.py`, `tests/test_tool_import_declaration_match.py`, `tests/test_host_resource_policy.py` into the gate; MUST name §9.3's git/container-git exclusions, not claim them.
2. F3 killswitch: prove the canary ARRIVES at the boundary and is refused; a test that cannot observe arrival passes for "never ran".
3. Contract 5 = container envelope (§1) → `tests/docker/test_pool_envelope_keying.py`, `tests/test_container_exec_drift.py`, `tests/test_resolve_container_config_fail_closed.py` into the gate.
4. F1 permission display: audit which producers use a non-strict resolver (`_session_envelope_unavailable_reasons`/`unavailable_reason` is the known instance) and make "cannot resolve ⇒ UNKNOWN", never a stale value.
5. F4 P3: `agent/core/tool_executor.py:236` `_session_workspace_id_cache` is never invalidated.

OPEN DEBT: 8 run-but-uncited gate files; `contract-gate.yml` header comment still claims "four gate-only additions"; stale line citations in `architecture_invariants.md`; `personal/bugs_and_fixes.md` ~100k tokens needs `mode=archive`; 13 stashes incl. Hero's frontend (now landed) and several never-triaged WIPs; `tests/test_job_session_scoping.py:158` seeds instead of driving the mutator.

RULINGS TAKEN: retire config `system_prompt_addendum` (dead: baked into `conversation[0]` at `llm_client.py:347-352`) — SUPERSEDES the pasted Infra-67 handoff's ruling #6, which would resurrect it; keep the session addendum store.

## 2026-11-21 — ### WHERE I WAS (session checkpoint, before starting the ima...

### WHERE I WAS (session checkpoint, before starting the image-persistence bug)

**Workspace HEAD:** `fix/addendum-read-seam`, NOT `dev`. My KB commit `977334bb` (1 file, 26 insertions, `.thoughtmachine/knowledge/personal/lessons_learned.md`) landed here by mistake — resolved the branch AFTER committing. Undo is host-side only (`git reset --soft HEAD~1`); `git_write` has no reset/revert verb. Do not compound: resolve `rev_parse --abbrev-ref HEAD` BEFORE every commit.

**Uncommitted in working tree, NOT MINE (other agents):** ` M web_ui/frontend/src/components/ConfigPanel.jsx` — this is the D2 addendum read-seam fix (`GET .../addendum/effective` as the section's single read, `adoptAddendum(data)`, `setAddendumEpoch(n=>n+1)` on refusal, `addendumEffectiveError` render site deleted). `package-lock.json` parked in `/tmp` per operator instruction. NEVER commit, revert, stash, or checkout these paths.

**D1 already has fix commits on this branch** (`f81d023a`, `fa6cd194`, `eaf24014`, `f2ed654e`, `640acc5d`, then mine `977334bb`). Branch ancestry vs `f0dfb56d` (#431) NOT verified.

**KB state after verify-then-refile:** D1 `bugs_and_fixes.md:2684-2690`, D2 `:2697-2699`, D3 `:2706-2708` all PRESENT. Topology close-out + gate rule were the only gaps and are now written. `personal/bugs_and_fixes.md` is 2,716 lines / ~100,931 tokens — needs `mode=archive` before any end-to-end read.

**NEW REPORT (this task):** operator reports pasted images vanish after F5 (browser refresh); images were pasted after the machine/session started. Screenshot shows two dashed-border "Image" placeholder boxes rendered inside a terminal-output block where the images should be — i.e. the transcript re-renders on reload but the image payload is gone, placeholder survives. Lead: prior art exists — a `design-image-persistence` doc was committed `d4f9d86d` and merged `f0dfb56d` (#431); check whether this workspace's branch even contains it.

**Next:** root-cause the reload path (frontend paste handler → where attachment bytes live → what the session/message GET returns → what the renderer needs), then fix only in files nobody else has dirty.

## 2026-11-22

## RULINGS FROM MAIN — approved 2026-11-22 (authoritative; do not re-derive, do not re-litigate)

These are decisions, not observations. A post-prune session must treat them as settled and act, not re-plan. Order of execution is at the bottom.

**R1 — #445 merges NOW.** Tests-only, every required context green, one advisory fail. SQUASH-merge.

**R2 — The macOS advisory failure becomes a TICKET, not a dismissal.** 14m14s before failing is not a timeout-shaped flake; it is a real macOS-only test hanging or failing slowly. Non-blocking under ruleset 24214086, therefore easy to ignore forever, which is why it is being filed. Ticket text: "Platform Matrix (macOS) advisory job: `macOS - full test suite` hangs ~14m before failing. Non-blocking under ruleset 24214086. Reproducer: none yet. Hypothesis: [agent to supply]." A grounded hypothesis is required — the workflow definition and the macOS-conditional/slow tests are readable, so "unknown" is not an acceptable filing.

**R3 — Merge spacing ≥5 minutes is a STANDING RULE, not a session note.** `platform-matrix.yml` sets `concurrency: cancel-in-progress: true` per ref, so a fast merge train silently discards the gate verdict for every merge but the last. Any future merge queue must carry this.

**R4 — The `fix/kill-self-pgid-guard` drop is ACCEPTED.** Proven byte-identical to dev (`worker_execution.py` blob `fb8326f0` at 336cd697, at 93ae0a46, and on dev); the pre-#441 self-kill was real and #441 fixed it. Because there is NO WORK LEFT, this is recorded as a `**Correction:**` line in `PRIORITIES.md`, NOT a ticket. The finding (self-kill was real, now fixed) must still be recorded; only the work item is void.

**R5 — F1 fix APPROVED and it becomes a CONTRACT.** The four `else` branches must become `unknown`. Required content: (a) a test that FAILS TODAY (a failed permissions read renders as "forbidden"; must become "unknown"); (b) the backend's `envelope_status` and `containers_available` fields rendered rather than discarded; (c) a MUTATION-PROOF test — removing the `unknown` branch turns the display back into the lie and the test goes red. This is **Contract 5** in `docs/CONTRACTS.md`, and it is the SECOND contract the mutation-proof gate proves, after Contract 3 — because its absence was just discovered, so its first green is honest.

**R6 — The census branch is SQUASH-merged.** Its two commits are an artifact of the missing `amend` verb in the tool surface. Do not hand-squash.

**R7 — KB archive pass: YES, but AFTER the four branches land, and as its own PR.** Archive entries older than 14 days from the hot domains (`bugs_and_fixes` ~104.8k tokens, `lessons_learned` ~53.9k, `task_tracker` ~43.7k) using `mode=archive` so it is reversible. The PR needs a receipt: N entries moved, and the resulting hot-file sizes. **The archive must NOT run in the same window as the F1 fix** — both touch the files this agent reads to work.

**R8 — Tarball orphan worktrees before deleting.** The 80 deregistered directories under `.worktrees/` have no reachable gitdir, so uncommitted work inside is unrecoverable; `tar -czf /tmp/orphan-worktrees-$(date +%Y%m%d).tgz <list>` is the only hedge. Safe enumeration: `for d in .worktrees/*/; do git -C "$d" rev-parse --git-dir >/dev/null 2>&1 || echo "orphan: $d"; done`.

**R9 — `HANDOFF.md` staleness: DIAGNOSE BEFORE FIXING, and this is the most important open item after F1.** Two different causes: (a) `gen_handoff.py` has not been run since the KB was updated — a missing regeneration, easy; (b) the pin mechanism updates the sha256 but not the prose — a mechanism bug, hard, and WORSE THAN AN UNPINNED STALE DOC because it lies with a green check. Discriminator: if the doc's pins match the current KB file hashes while its prose describes yesterday's state, it is (b). Report the diagnosis before touching anything.

**EXECUTION ORDER (fixed):** merge #445 → the other three branches at ≥5 min spacing (squash) → cut the F1 branch from dev once the queue is green → write the Contract 5 test FIRST (red today, green after) → `docs/DIRECTION_2026-11-22.md` with the four-property state and its sha pin → #436 §1 rewrite → KB archive pass.

**WHY THE ORDER: F1 FIRST.** Because it is pure subtraction — four `else` branches become `unknown`, plus rendering fields the backend already computes. No new authority, no new endpoint. Cheapest possible closure of the widest current lie, and it makes every later item smaller. A post-prune session that re-derives this will reach the same answer; a post-prune session that re-derives "did Main approve the F1 fix as a contract" will guess, which is why R5 is written here.

**THE SPRINT OBSERVATION (Main's, recorded because it is the strategic frame):** the security work and the feature work have collapsed into the same commits. F1's fix is also the "display shows what's true" feature; F4's fix is also "agents can remove their own containers"; the reaper is also the "too many containers" fix. This is not a detour from feature work — it IS the feature work, done at the foundation instead of on top of a lie.

## State at end of Gen 67 AFK session (dev = 6634d47a)

FOUR BRANCHES READY, NONE PUSHED. All parented on 6634d47a, all in worktrees, all clean:
1. `test/teardown-kill-leak` ea8ffd31 — PR **#445 already open and fully green** (9/9 incl. Python 3.11 matrix); body verified 2 files +149/−20. Merge-ready; needs the full `gh pr checks 445` census before merging, not just the 6 visible in the UI.
2. `fix/command-channel-revalidation` **b16b3586** — 3 files +351/−6, production fix for the claim/dispatch race. Body at `.thoughtmachine/pr/cmd-revalidation.md`.
3. `fix/pasted-images-format-persistence` **db5a84ee** — 3 files +349/−2, recovered Agent 2's uncommitted work score-byte for score-byte (6/6 sha256 verified, source tree proven unmodified). Body at `.thoughtmachine/pr/pasted-images.md`. Honest limit: its test passes on dev WITHOUT the JSX.
4. `test/thread-bridge-census` **902b7b8d** (+ WIP 73d4de9c) — 4 files, reaper + opt-in census. Body at `.thoughtmachine/pr/thread-bridge-census.md`. Two commits because there is no amend verb; a squash-merge collapses them, so do not bother squashing.

MERGE ORDER AND SPACING. #445 first, then #446/#447/#448 at least five minutes apart — `platform-matrix.yml` sets `concurrency: cancel-in-progress: true` per ref, so a merge train cancels the gate verdict for every merge but the last. Only the command-channel fix cures dev's current red Python-3.11 matrix run; #445 is tests-only and reduces pressure but fixes nothing by itself.

OPERATOR-ONLY COMMANDS COLLECTED: `git branch -D fix/kill-self-pgid-guard` and optionally `git push origin --delete fix/kill-self-pgid-guard` (branch proven content-empty vs dev — DROP, do not merge); `rm -rf` on the 80 deregistered directories under `.worktrees/` that no git verb can reclaim; lift `/tmp/agent2-snapshot-*/` out of the `f4-delete-scope-exec` container if it still exists (superseded by commit db5a84ee, so only of forensic interest).

NEXT FEATURE WORK, in my ranked order: (1) the named leak modules from the census (`tests/test_resource_catalog_endpoint.py` first, then the `web_ui/backend/tests` pair, then the ~84 `WebAgentBridge` construction sites that never stop); (2) reclamation with lease claims + run-before-deny (F3/F4); (3) `CONTAINER_LIFECYCLE` → panel subscription (the F5-reload display bug, F1); (4) F1 degrade-path audit; (5) F2 enumeration of every host-executing site — a LIST with each entry's gate, never a sample.

OPEN UNKNOWN, not a blocker: intermittent SIGTERM (rc 143) on long container test runs reproduces with the harness disabled in both pytest roots. In-repo tests were cleared of self-killpg (only `start_new_session=True` popens in `tests/e2e/conftest.py`); most likely the sandbox supervisor, not a repo defect. Do not spend another full turn on it unless CI shows rc 143.

## Open Items

## 2026-11-23 — 2026-11-22 (Gen 67) — **CORRECTION, RETRACTING MY OWN ENTRY ...

2026-11-22 (Gen 67) — **CORRECTION, RETRACTING MY OWN ENTRY ABOVE.** The operator corrected me, and he is right.

WHAT I GOT WRONG: I wrote that the macOS advisory failure is "intermittent" and that #448's green advisory "refutes 'red on every PR'". BOTH ARE WRONG. The macOS advisory suite is ALWAYS red inside (the 2 zombie tests fail on every run). The workflow run renders SUCCESS because the job is advisory (its test step does not fail the job), so the Actions list shows a green tick while the PR "Merge status" panel shows "1 failing check". The green tick I trusted was a job-level conclusion, not the tests inside it.

SO: "red on every PR" was CORRECT all along. The intermittent story was my inference from a display artifact, and the operator's PR panel is the authoritative surface.

"SIXTH INSTANCE, AND THE FIRST ONE THAT IS MINE AGAINST CI" — added to the named pattern **a green check certifies its SCOPE, not its SUBJECT**: I read a green job tick as evidence that the tests inside it passed. The pattern now has six instances, five in the product and one in how I read the product's own telemetry. The lesson is stronger than the previous five because the lie was delivered by the very instrument I use to check for lies.

CONSEQUENCE — an always-red advisory is functionally equivalent to NO advisory: alarm fatigue makes the red unreadable, which is how a real macOS regression would hide. And it has already cost something: I told the operator to merge #447 over that red, which was the right call for the wrong reason.

MEASURED CONTENT OF THE ADVISORY (at ea8ffd31: `2 failed, 8186 passed, 29 skipped, 6 deselected, 6 xfailed in 783.57s`): the ONLY macOS failures are the zombie pair. So the procfs fix would make the advisory green inside for the first time in its life — which makes the companion degradation test LOAD-BEARING, not optional: after the skip, the advisory must still be able to go red for a REAL reason, or we have simply moved the silence.

NEW TICKET (do not bundle): make the advisory job's conclusion TRUTHFUL — let the job fail, and keep it non-required in branch protection. Then ✓ means ✓ and a macOS regression is visible without being merge-blocking. Same principle as Contract 5, one layer out.

MERGE RULING: #448's "1 failing check" is the always-red macOS advisory, not a #448 regression → squash-merge, but ONLY after confirming the two failing test ids are the zombie pair. If a different macOS test fails on #448, the census branch is implicated and we would be merging blind.

## 2026-11-22 — 2026-11-22 (Gen 67) — FOURTH PR CUT AND COMMITTED, UNPUSHED:...

2026-11-22 (Gen 67) — FOURTH PR CUT AND COMMITTED, UNPUSHED: `fix/procfs-not-measured` = 382338fc7212965c6646ad91501e06a01bb3e54a (base 48106f45, branch proven by rev_parse). Fixes the macOS advisory red that shows on EVERY PR including #447.

VERIFIED AT SOURCE (not from worker paste). `tests/test_execution_kill_target_guard.py`: `POSIX_ONLY` keeps `os.name` and its reason no longer mentions `/proc`; new `_procfs_available()` = `os.path.isdir("/proc/self")` (the same probe `scripts/prove_worker_pid.py` uses) drives `PROCFS_ONLY` with reason "requires Linux procfs (/proc) to read a process state; not available on this platform"; the zombie case carries BOTH markers. `_proc_state` returns three distinct things — state char / `_PROC_STATE_GONE` / `_PROC_STATE_UNMEASURABLE` — with `FileNotFoundError` disambiguated by the directory probe, so "no procfs" can never be read as "the child died". `_wait_for_zombie` returns None (measured zombie), `_NOT_MEASURED` (caller skips), or raises the historical assertion (measured, genuinely not a zombie); GONE fails fast with its own message.

TWO CONTROLS, both pasted: CONTROL 1a/1b — procfs forced absent at run time and at collection time → `2 skipped` with the procfs reason, never the words "never became a zombie". CONTROL 2 — procfs readable answering state `S` → STILL RED with the historical message (`last state 'S'`), so the change cannot be mistaken for disabling the test. Green: kill-target-guard 13 passed, process_contract 10 passed + 1 xfailed, fork_regression 7 passed, pid_isolation 15 passed (twice).

AGGRAVATING FINDING that made skip the CORRECT fix rather than a tolerance: production `tools/workspace/worker_execution.py::_pid_is_alive` returns True when `/proc` is unreadable (:486-487), so on macOS a zombie really does burn the grace period — the behaviour under test is unimplementable without procfs, not merely unobservable. A skip is therefore honest; a tolerance would have been a lie.

OWED BY THIS FIX (must go in the STEP 6 ticket, do not lose it): the skip removes the ONLY coverage of the degraded macOS liveness path. The ticket must require a companion test that SPECIFIES the degradation — on a platform without procfs, a zombie must read as alive, the grace period must burn, and SIGKILL must be issued to a corpse — so the silent degradation becomes a documented, asserted contract instead of untested behaviour. Same `os.path.isdir("/proc/self")` capability probe is the production fix.

QUEUE AS OF THIS ENTRY (all local, operator pushes): #447 db5a84ee GREEN-except-macOS-advisory (that red is this bug, not #447) → MERGE; #446 fix/command-channel-revalidation 44938348 pushed, CI running; #448 test/thread-bridge-census dfe837bc pushed, CI running; NEW fix/procfs-not-measured 382338fc unpushed.

UNVERIFIED, DECLARED NOT MEASURED: `tests/test_worker_is_a_real_process.py` → rc=143 with ZERO output on 3/3 attempts in the exec container (collection fine, 3 tests collected). Does not import the changed module, so structurally unrelated; consistent with the tree-independent external SIGTERM already characterised. NOT bisected at the base commit. Ubuntu CI covers it.

## 2026-11-22 — 2026-11-22 (Gen 67) — CI FAILURES FIXED ON BRANCHES, UNPUSHE...

2026-11-22 (Gen 67) — CI FAILURES FIXED ON BRANCHES, UNPUSHED (operator must push; agent push is refused fail-closed).

STATE, MEASURED AT SOURCE (git_read show, not worker paste):
- `fix/command-channel-revalidation` tip = 44938348d878e56dcd00a21d0ce8f17d5c2a1ec1 — `test(test-sleep-tool): assert the stop fence, not the exact payload shape`. 1 file. Fixes CI failure (a).
- `test/thread-bridge-census` tip = dfe837bc69507e92cf8e81fe9ac09254765056a8, on b099516468fd7d66090daefbcd4556204696a82e. Fixes CI failure (b). Two commits: root conftest census + backend conftest census, each with its own red-first tripwire.
- `fix/pasted-images-format-persistence` db5a84ee still GREEN on every workflow — MERGE IT.

FAILURE (a) RULED: the TEST was over-specified, the producer is correct. `control_seq` is additive-by-protocol (worker_runtime_protocol.py:37-40), deliberately not fence (command_channel.py:186-199), the gate checks PRESENCE of the 4 fence fields and never compares key sets (:392-408), the poller uses `.get()` (worker_thread.py:3762/3791/3805). Fix = fence-only subset compare + stamp asserted present/int/not-bool/>=1, value NOT pinned.

FAILURE (b) MECHANISM — MY HYPOTHESIS WAS WRONG IN DIRECTION AND THE WORKER REFUTED IT WITH `--setup-show`. The monkeypatch restore arrived too LATE, not too early. Declaring `monkeypatch` in an AUTOUSE fixture pulls monkeypatch's SETUP earlier, so its undo finalizer runs LAST — after module-level autouse teardowns. `tests/test_worker_runtime_seam.py:36-43` (`_handle_registry_teardown`) re-reads `worker_runtime._RUNTIME_HANDLES.keys()` after yield, and the parametrised test at :135-138 had replaced it with None/list/list/int/dict → 5 AttributeErrors. Fix = drop the dependency, hand-patch `WebAgentBridge.__init__`, restore as the FIRST statement of `finally:` guarded on identity. Generalised rule: an autouse fixture must never request a function-scoped fixture whose finalizer another autouse teardown depends on.

FAILURE (c) RETENTION TEST — still UNATTRIBUTED, green in all four worktrees, isolated and in an order probe. Hypothesis at unit level: `workspace_capabilities.py:24` holds a SECOND binding of `vault_root` that the `vault_path` fixture never patches, so `ensure_workspace_dirs` can write outside `tmp_path` when `THOUGHTMACHINE_VAULT_ROOT` is set. Needs CI evidence or a leak hunt.

NEW BUGS FOUND DURING THE FIX (do NOT bundle; each is its own ticket):
1. `_webui_reap_worker_threads` (web_ui/backend/tests/conftest.py) prints "thread census: thread reaping failed: cannot unpack non-iterable _MainThread object" on EVERY teardown — it unpacks `threading.enumerate()` items as tuples. BACKEND THREAD REAPING IS A NO-OP, i.e. that census's reaper cannot do its job yet the suite is green. Textbook "a green check certifies its scope, not its subject".
2. `web_ui/backend/tests/test_bridge_dedup.py` cannot be collected standalone (ModuleNotFoundError: session.addendum) — import-order dependent, pre-existing.
3. Intermittent external SIGTERM (rc=143) kills long pytest runs in the exec container, TREE-INDEPENDENT (reproduces in harness-free trees), oom_kill=0, no SIGKILL, in-process SIGTERM handler never fired. Attribution: NOT this branch; must be chased outside the container / in CI. Declared "not measured", not softened.
4. LATENT, recorded not fixed: five modules still assert command-payload shape by WHOLE DICT (tests/test_worker_instance_ui.py:139, test_worker_lifecycle_routes.py:120/425/445/466, test_worker_runtime_seam.py:216/233, test_workspace_routes_runtime_fallback.py:119/154/220, tests/tools/test_worker_spawn_handle_registration.py:384). They ride `workspace_routes._write_worker_command`, which never passes `control_seq`, so they are green today and will all red simultaneously if that path ever stamps.</entry>



## 2026-11-22 · Gen 67 · pre-restart handoff (dev 9de79d42)

RUNTIME FACT (measured, CheckSystem version): the running instance was built from `98a5c463` on branch `reland/addendum-read-seam`, dirty=true. That is 11 commits behind `dev` = `9de79d42`. **Every runtime behaviour claim made before the restart describes 98a5c463 and must be re-measured afterwards.** Import-time snapshots are authoritative for "what am I running", which is exactly what this field is for.

MERGED TODAY (7): #445, #446, #447, #448, #449 (2d540347), #450 (0e6a6514), #451 (83ec1108), #452 (52fe1674), #453 (9de79d42). dev chain: 9de79d42 ← 83ec1108 ← 52fe1674 ← 0e6a6514 ← 2d540347 ← 93af40cc.

### F2 — final state (the sprint's substantive finding)
F2 was PARTIAL for architectural reasons, not by accident. There are **TWO chokepoints**: `thoughtmachine/host_port.py:799` (bash/worktree, full governance) and `security/sandboxed_execution.py:145` (ALL git traffic; category gate + shell-meta reject + audit, but **no kill switch, no cwd containment, no credential-env stripping**). The single-port rule is true of the tool *surface* and false of the *repository*.

Guard scope went from 2 trees to 8 via #453: `SCAN_ROOTS` = agent, infra, mcp_examples, scripts, security, thoughtmachine, tools, web_ui — in BOTH `tests/test_host_port_kill_switch.py` and `tests/test_tool_import_declaration_match.py`. `thoughtmachine/host_port.py` moved into `SANCTIONED_MODULES` (named, not excused by a hole). 15 exact-path exemptions, each stating what runs, why it is off the host-run path, and "tracked debt, not approved design".

Two gaps named in code rather than implied:
1. `tests/` (589 files) deliberately excluded — spawning is the thing under test.
2. Five project-root `*.py` files, one of which (`start_windows.py`) imports subprocess. **A directory-only `SCAN_ROOTS` tuple cannot express a file**, so this gap is structural in the control's data model.

Also fixed in #453: a STALE allowlist reason — `tools/ci_read_tool.py:260` was documented as the `gh` CLI and is in fact `git remote get-url origin`. A wrong reason in an allowlist is worse than no reason.

### NEW DEFECT, highest value (measured, not yet ticketed)
**The anti-growth pin is file-granular.** `test_allowlist_has_not_grown` compares sets of PATHS, so a fresh `subprocess.run` added inside an already-exempted file does not move the set. Proven: a deliberate `subprocess.run(["true"])` appended to `scripts/gen_handoff.py` returned **21 passed**. Fifteen exemptions are therefore blind spots for the control named after growth. Fix: pin offending-construct COUNTS per file (or the (path, line) set), with its own red receipt. This is instance #8 of "a green check certifies its scope, not its subject".

### I3 CLOSED (measured at source, dev 2d540347)
`POSIX_ONLY` never excluded Darwin because Darwin is posix. #449 added `@PROCFS_ONLY` and a three-way `_proc_state` (`state char` / `GONE` / `UNMEASURABLE`) plus `_wait_for_zombie` returning `_NOT_MEASURED`. The docstring now says it outright: POSIX process groups and the Linux procfs "are NOT the same one". A test that cannot establish its own precondition must skip with a named reason, never report a dead child.

### MY OWN DEFECT, TWICE TODAY — READ THIS BEFORE READING ANY CI LOG
1. I cut `test/f2-guard-scope` from a stale base (`93af40cc`) and then read its advisory failure as if it were about `dev`. The operator spent a round chasing an already-fixed bug. **Before reading any CI log, print the sha it was produced from.** `gh run view ID --json headSha,jobs --jq '"sha=" + .headSha[0:8], (.jobs[]|.conclusion+"  "+.name)'`.
2. I told the operator to paste a placeholder (`PASTE_THE_..._PATH`) into a shell command and it was pasted literally. Every line I hand over must be runnable as-is; compute into a variable, never leave a token for them to substitute.
3. Related, measured: an EMPTY `.conclusion` is `null` — a run still in flight. Run 45089041984 on 9de79d42 rendered as `workflow=` with three blank jobs. **Blank is not green.** Reading a null conclusion as "no failure" is the same lie as the tick, one layer down.

### NEXT, IN ORDER
1. Re-measure the advisory run on `dev` 9de79d42 once it concludes. Precondition for the truthful-advisory PR; do NOT flip `continue-on-error` while any job conclusion is `failure`.
2. Truthful-advisory PR: remove `continue-on-error: true` at `.github/workflows/platform-matrix-macos.yml` :66, :106, :228. Now unblocked because #449 removed the constant red.
3. File-granular growth-pin (above) — the next test change.
4. Root-level `*.py` blind spot.
5. `SandboxedExecution` second-chokepoint ticket: make it call `host_run()`, or teach the kill switch about a second port. Architectural, so it needs its own decision.
6. Then: `executor.py:1302` shells out to git; `web_ui/backend/server.py:6730` unpermissioned host `vite`/`npm` build; retention-test attribution (`tests/test_retention_scenarios.py::test_01`); mutation-gate decision (Contracts are hand-proven — `contract-gate.yml` is pytest over 18 hand-listed tests, so calling them "gate-enforced" is not yet true).

### OPERATOR CHECKOUT HYGIENE (measured)
`~/PycharmProjects/ThoughtMachine-dev` at 98a5c463 on `reland/addendum-read-seam`. Restored `QueryBar.jsx`/`SessionTab.jsx` (already on dev via #447), deleted a duplicate `tests/test_pasted_images_workspace.py` (already on dev). Remaining dirty: two knowledge files (keep — these are knowledge writes) and untracked `.thoughtmachine/pr/`.
**All `/workspace/.worktrees/*` entries are `prunable` from the operator's host**: my worktrees live at container paths that do not resolve on their machine. Create fresh ones rather than assuming an old path still holds a checkout.

## container retention ledger fix — step 1 committed, 2/3/4 pending

- Branch `fix/container-retention-charter` (base = local `dev` 9de79d42), commit **3680f567** "container records: schema v6 retention charter (step 1 of 4)". 12 files.
- Working tree clean except `.thoughtmachine/knowledge/personal/lessons_learned.md` and `.thoughtmachine/pr/` (not ours).
- **Tests UNVERIFIED**: workspace container stopped for the whole session; no pytest. Do not describe this commit as green.
- Done: schema 5→6, retention_mode/until/source, pinned default for all legacy rows (never prose), per-class defaults, migrate_records wired to the charter pass (it previously never ran in production).
- Next: step 2 per-class exit policy (one-shot classes reclaimed on exit; pinned survives a reap pass, log the reason) → step 3 TTL for exited-and-unretained only → step 4 panel header `live N of cap M · retained K` from a single call (must first locate the real frontend renderer; App.jsx has no such fields).
- Open asks for operator: start the workspace container so red/green is measurable; `git fetch origin` (local `dev` is behind and local refs resolved inconsistently).

## 2026-11-27 — open items found while doing (ii)/(iii)

1. **`worker_thread.py:9549-9570` hard-codes `600.0`** in the query-timeout hung classification with the comment `# 2x the 300s query timeout`. It is the only duplicate of `HEARTBEAT_STALE_AFTER_S`; if that constant moves, the classification silently disagrees. Small: import the constant.
2. **`agent/logging/event_logger.py:151` — writer-thread join gate.** If the writer thread dies, queued log records are never flushed and nothing reports it (silent audit loss). Needs a "writer thread dead" liveness signal, which is the same class as today's heartbeat fix.
3. **`agent/controller/__init__.py:92,144` — `_cleanup_if_thread_dead` / `is_running`.** A Controller object whose thread ended reports dead and blocks later queries. Probably correct (fail-closed), but unmeasured: nobody has shown what the user sees or whether the object is ever reaped. Verify before calling it a defect.
4. **`_heartbeat_tick`'s docstring claimed a busy-path call site that did not exist** (fixed in `2247b696`). Worth a sweep: docstrings in `worker_thread.py` that enumerate call sites are unverified claims; the `grep -c` is the instrument.
5. **`tests/test_worker_heartbeat.py` is not in the contract gate** (23 files, hand-enumerated), so (iii)'s regression test runs only in the main matrix. Decide whether liveness deserves a Contract row — it would cost row + gate line + three count statements + optionally a mutation spec.

## 2026-12-02 (Gen 74 close) — three items, one blocked on a ruling
**1. DONE, awaiting operator push.** `fix/halt-path-invariants` @ **`b642db8f`** — timeout wired into the stream seam + the report-turn exemption. 73 passed; mutation receipt recorded in the commit message. My grant bans `network:outbound`, so the push is the operator's: `git -C /home/jojo/PycharmProjects/ThoughtMachine-dev push origin fix/halt-path-invariants` (root push is correct; PR #543 exists and will pick up the commit).
**2. BLOCKED — needs a ruling, not more code.** `fix/stale-worker-fence` @ **`e6d8e19c`** (based on dev `dc4f09e5`), marked WIP/PARKED/DO NOT MERGE, plus `FENCE-DECISION-2026-12-02.md` on that branch. The question: R1 (registry check subordinate to generation identity — fixes the restart brick but demotes check 3 to "body reports no generation", so a generation-current but unregistered body may dispatch while the registry says a newer incarnation owns the key) vs R2 (adopt the registry epoch immediately before dispatch — recovers without weakening, but re-derives the value `_epoch`'s docstring forbids re-deriving). R1 has an F1 exposure (the operator's view could disagree with where work runs); R2 has a doctrine conflict. Nothing merges before the ruling and before the ORIGINAL case (real process restart, then `Worker(action="spawn")`) re-executes green.
**3. NOT STARTED.** `docs/DESIGN_STATE_MACHINE.md` §13.4 item 2 states `turn >= max_turns` — proven wrong (turn is 0-based; the *range* is the guarantee), and the doc still calls `Disposition` unwired, which `140d1a39` + `b642db8f` made false. Small doc-only PR, no code.
**Machinery debt noticed, not fixed:** `personal/bugs_and_fixes.md` is ~84k tokens and `personal/lessons_learned.md` ~66k — both are search-only now; a `read` cannot fit a context. They need `mode=archive` or a split into dated files before the next generation can actually *consult* them rather than search them. Left alone deliberately: they are shared notes and archiving them is not mine to do silently.

## 2026-12-02 — CORRECTION: `docs/DESIGN_STATE_MACHINE.md` DOES NOT EXIST (item 3 above was wrong)
Measured three ways before doing anything else: `find` for `*STATE_MACHINE*` in all three trees (root, halt-path, stale-fence) → 0 hits; `git show dev:docs/DESIGN_STATE_MACHINE.md` → `fatal: path ... does not exist in 'dev'`; `dev` tip confirmed still `dc4f09e5`, so this is not a missing-checkout artefact. The literal string `turn >= max_turns` occurs in **no** docs file in any tree. So the "§13.4 item 2 is wrong and unfixed" item in an earlier handoff named a file that was never on this line — a pasted claim that survived two generations precisely because nobody re-measured it. Lesson stands: a handoff that cannot be superseded becomes an unfalsifiable instruction; re-derive paths before spending a turn on them.
**Delivered instead, where the material actually lives:** `docs/turn-lifecycle-timeout-halt` @ **`d5cef4f9`** — amendment to `docs/DESIGN_TURN_LIFECYCLE.md` §1, whose own text ("Only #5 is a clock. #2–#4 are restrictions: they do not stop the turn") `b642db8f` made false. The original sentence stays with a pointer, plus a dated amendment carrying: the both-halves predicate, TERMINAL_WITH_RECEIPT and the single report turn, the one-turn report-turn exemption and why the latch makes it necessary, and the true turn-budget fact (`for turn in range(max_turns)` is 0-based; **the range is the guarantee**; no `turn >= max_turns` comparison exists or should).
**Operator delivery (push is his, network:banned for me):**
`git -C /home/jojo/PycharmProjects/ThoughtMachine-dev push origin docs/turn-lifecycle-timeout-halt` then
`gh pr create --base dev --head docs/turn-lifecycle-timeout-halt --title "docs(turn lifecycle): a timeout is a halt too, not only a restriction" --body-file /home/jojo/PycharmProjects/ThoughtMachine-dev/.thoughtmachine/tmp/pr-bodies/pr-doc-turn-lifecycle-timeout-halt.md`
PR body already on disk (1947 bytes, sha256 `66aff011…`), so the form needs no hand-writing.

## 2026-11-25 (dispatch 069) — two C-items filed by the engineer: silent draft loss, and agent self-misdescription

Filed here because `PRIORITIES.md` is not writable through the KB tool (same standing defect as C78/C79 and the Gen 70 audit findings) — **these need pasting across**. Both are C-level because both make the machinery look broken when it is working, and both are silent.

**C-item 1 — draft text loss on session switch.** The `Enter your query…` textarea is unmounted when the user switches tabs/sessions and its content is discarded with it; an operator who has typed a long dispatch and glances at another session comes back to an empty box. No warning, no confirmation, nothing to undo. Fix: persist the draft in `localStorage` keyed by `session_id`, restore on mount, clear only on a *successful* submit; add an unmount/remount test (mount, type, unmount, mount, assert the text is back). Cheap, no backend change.

**C-item 2 — the agent misdescribes itself, and the system prompt is why.** The Main agent repeatedly reports tool absence as a fault ("I cannot execute code") and re-derives the layer model from scratch, because the Operating Manual never states the design: the Main agent is the *dense-context planner* and deliberately has no exec tools while still holding container permissions; workers have wide, lossy, summarisable context; containers are ephemeral by default and persistent only when a turn needs state. Consequence measured in the field: agents apologise for a capability they were never meant to have, then assume they cannot run tests or build an image, and produce claims instead of evidence. Fix is dispatch 069 task B — rewrite that section to state the three facts as *design*, not as limitation. No code change, but it changes behaviour more than most code changes do.

## 2026-12-06 — - **RULING NEEDED — PR #580 is blocked by a policy contradic...

- **RULING NEEDED — PR #580 is blocked by a policy contradiction, not by a bug.** New file `scripts/check_repo_hygiene.py` has 2 host-process sites (`line 53: import subprocess`, `line 274: subprocess.run`) and trips 4 guard tests (`test_host_port_kill_switch.py::{test_tools_tree_has_no_unsanctioned_host_process_surface, test_allowlist_has_not_grown}`, `test_tool_import_declaration_match.py::{test_only_the_chokepoint_imports_subprocess_unconditionally, test_allowlist_has_not_grown}`). Measured 2026-12-06: `4 failed, 42 passed` across the 3 relevant files, and `tests/test_repo_hygiene_allowlist.py` **passes** — the script's own behaviour is correct, only the migration guards object. Migrating it to `host_run()` is **impossible**, on four measured grounds: (1) no read-only git grain — `AUTHORIZED_VALUES['git'] = {write, write_on_feature_branch}` and `docs/host-port.md:192-197` refuses `read` by design because the port is argv-blind; (2) no session — `host_run(..., session_id='no-session')` raises `PermissionError: ... cannot resolve grants ... failing closed`, and a synthetic `effective_permissions` then hits `'allow_host_resources' is not true ... (operator kill switch; fail-closed)`; (3) cwd containment refuses the script's whole `--root <any checkout>` contract; (4) `host_run -> HostRunResult` (`.exit_code/.stdout/.stderr`), not `CompletedProcess`. Options: **(A)** 4 allowlist/pin edits matching the `scripts/kb_audit.py` precedent — mechanically works, but `docs/host-port.md` §13.7 says "adding an eighth is a regression against the migration, not a way to ship", so it needs an explicit written override; **(B)** build the doc's own named exit condition (read-only git grain / validated `host_git_read`) — a chokepoint wave, drains >=5 existing exemptions; **(C)** in-process git reads — cannot express `status --porcelain -z -uall`; **(D)** split the script out of #580 — guts the PR, since its test file and `.gitignore` additions depend on the script. Recommendation: **B**, with **A as a bridge** only under an explicit override of §13.7. Branch `chore/repo-hygiene-guard` is untouched and clean; worktree is at `~/PycharmProjects/ThoughtMachine-dev/.worktrees/repo-hygiene-guard` (13 behind dev — expected, do not merge).

## 2026-12-07 — Supersedes the #580 "migration impossible" ruling with measured 54/0 evidence

### SUPERSEDED RULING — the "host-port migration is impossible" verdict (#580 era) is FALSIFIED

**Status: superseded_by: measurement (2026-12-06, Agent 1, housekeeping).** Read this before acting on the earlier RULING in this file that declared the migration to the host port impossible and dismissed option C ("in-process git reads") on the grounds that it "cannot express `status --porcelain -z -uall`". That ruling recorded `4 failed, 42 passed`.

**MEASURED now (container `prompt-recon`, HEAD on the merged dev line):**

| suite | tests | result |
|---|---|---|
| `tests/test_host_port_kill_switch.py` | 21 | pass |
| `tests/test_tool_import_declaration_match.py` | 6 | pass |
| `tests/test_repo_hygiene_allowlist.py` | 27 | pass |
| **total** | **54** | **54 passed, 0 failed, EXIT=0** (reproduced twice) |

**MEASURED facts that dissolve the ruling:**
1. At HEAD neither `scripts/check_repo_hygiene.py` nor `scripts/kb_audit.py` contains `import subprocess`; both do `from scripts import git_read`. The in-process read path exists and is already the shipped idiom.
2. `grep -r check_repo_hygiene` across `tests/`, `scripts/`, `tools/` returns only the script and its own test ⇒ **no eighth exemption was added** to the allowlist; the hygiene rule §13.7 is honoured, not bypassed.
3. The option that was missed in the ruling is the fifth one: **reuse the already-committed `scripts.git_read` chokepoint** instead of shelling out to a git binary. The "cannot express `status --porcelain -z -uall`" objection does not apply to a chokepoint that takes argv lists and returns bytes; it applies only to hand-rolled parsing.

**Why this matters beyond the one ruling:** nothing in this file marks the RULING as dead, so the next seat reads it, believes it, and re-litigates a settled question — exactly the rot pattern the KB work is meant to remove. This entry is the manual version of the `superseded_by:` front-matter field proposed in `project/kb_upgrade_plan.md` (kb-20261206-01): *a verdict that later turns out to be wrong gets a dated supersede entry naming its replacement evidence, not a silent deletion.*

## Gen 70 (Agent 2) — all three deliveries CLOSED, first ever push

**PR #652** `feat/worker-hierarchy-panel` → `dev`, open. First time anything from this arc left the machine; no CI had ever run on it before 2026-12-11.

Branch: `e0f13c24` (panel) + `46d90aa0` (payload spec) on base `793ad882`. Rebased from `efb98a16` after the operator merged 1604 lines (bridge.py, session_manager.py, .gitignore, 3 docs, 2 backend test files).

**Rebase conflict was in `.gitignore`, exactly as predicted** — both sides appended doc-negation blocks at end-of-file. Resolved by taking dev's file whole and re-appending mine (all four negations now at 603/625/633/641, all after the `docs/*` catch-all at 146). Cumulative diff vs each base is the same 8 paths on both sides; only `.gitignore` legitimately differs.

**Post-rebase verification: 14 suites, 206/206, zero failures, every file at its exact pre-rebase baseline** (Hierarchy 4, ActiveInstances 8, WorkerManagementPanel 14, QueueAndTermination 11, loadError 2, WorkerPanelArea 9, SessionWorkerIsolation 5, WorkerOutputPanel 11, .scroll 2, fieldNameMismatch 2, workerPauseNoticeTransport 3, workerEventRouting 10, adaptWorkerEvent 120, workerRespawnPlan 5 = 206). vitest 3.2.7.

**Deliverables carried by the branch:** W1 Stop=detach trace (verdict: detach, three Stop surfaces, D8's fourth write site); W2 hierarchy panel + mutation receipt (slice(0,1) reddens all 4); P2 answer B (friction ledger reader exists and is live, 26 lines); W3 payload spec (404 lines, 8 sections, 10/14/4 field groups, envelope `{payload_version, sampled_at, instances}`).

**PR body** at `.thoughtmachine/pr/worker-hierarchy.md` (gitignored, 58 lines, 7 `##` sections) — reusable as the handoff narrative.

**Mutation receipt NOT re-run post-rebase** — deliberate, cost vs value: rebase applied those 7 files with no conflict so the content is what was mutated against, and the 206/206 run is the behavioural evidence. If CI on #652 disagrees, re-run against `793ad882` before doubting the mutation.

**Next owner (not mine):** implement the payload — 14 producer-backed fields first, the 4 producer-less ones are explicitly out of PR 1. Also: open PR **#650** (`test(host_port): the kill switch is honoured at the moment of use`) is the only other open one and belonged to no seat in this arc.

## 2026-12-13 — Gen 71 (2026-12-12) — operator-raised backlog, none of it me...

Gen 71 (2026-12-12) — operator-raised backlog, none of it measured yet except where stated.

1. UI COLOUR MUST ENCODE ORIGIN, NOT SALIENCE (operator ruling request; proposal below is mine, unratified).
   Observed violation: the worker panel renders "🪄 Worker partial result (running): …" in the CORE red. Origin is the worker, colour says core. That is a channel encoding two axes at once.
   Proposal: colour encodes ORIGIN only (core / external-operator / worker). Context-uptake ("this became LLM tokens") gets an ORTHOGONAL marker — a `→ctx` chip, or dim-vs-solid — never a second meaning for the same hue.
   Invariant to make checkable: ONE chokepoint appends to the model context; that chokepoint must also emit a UI event. Then a test can assert every block in the serialised prompt has a UI counterpart. That converts "nothing swallowed / nothing duplicated" from review habit into a receipt.
   Operator's stated requirement, verbatim intent: "what goes to LLM context must be shown on the UI. No stuff swallowed, no duplicated, no misleading colours lying about their origin." Second case he named: permission changes originate OUTSIDE the core but DO enter context, so they must be shown too.

2. WORKERS MAY NOT BE NOTIFIED OF PERMISSION CHANGES — **UNVERIFIED SUSPICION**, operator's own words ("hopefully a known but open bug, not news"). Do not treat as fact until measured. Measurement sketch: change a session permission grain while a worker is running; check (a) does the worker's resolved tool/permission set refresh, (b) does any UI/notice event reach the worker, (c) is the change only picked up at next spawn.

3. PAUSING A SESSION PARKS *IDLE* WORKERS TOO (observed twice in the UI, Gen 71). Worker status went `ready` → `paused` with no turn in flight (envelope: `status:"paused"`, `intermediate:true`, nothing running). Worker-lifecycle tier: a worker with no turn has nothing to park, so "paused" is a false claim about what it is doing. Implies the pause level is ambient across the session rather than turn-scoped. Also observed: the pause directive is delivered to a worker thread with no active turn.

4. STILL OPEN from the pause work (recorded so it is not lost with the session): `bridge.py:4323` halt break records no stop reason → an interrupted turn reports `completed` (label-level only today, since `_to_settling_state` folds both to IDLE); `bridge.py:4307` `"[STOP]"` leaves the loop with no terminal frame at all.

## 2026-12-13 — 2026-12-13 17:52 — OPERATOR RULINGS after the merged stack (...

2026-12-13 17:52 — OPERATOR RULINGS after the merged stack (#681–#686 + UI #670–#679 all merged). Three fixes to implement, in this order:
1. TOOL LIST (ruled: the STRUCTURAL fix, not the hardcode). `enabled_tools = preset ∪ {tool for tool,grain in resource_catalog if grain not banned}`. Do NOT add "host_bash" to `ENGINEER_TOOLS` (`session/tool_presets.py:111-124`). Touch points: `agent/config/models.py:513-563` `_apply_mode_system_prompt`; `agent/config/session_config.py:243-281` `enforce_mode_presets` (and `update_tools` :287-297 which is a no-op unless mode==custom); `agent/config/presets.py:36-46`. Risk the operator accepted: vault I/O inside a pydantic after-validator; a seat's tool surface now varies with a sidecar. MUST fail closed and must not silently produce a different surface when the sidecar is unreadable.
2. LYING FIELDS. `capabilities.enabled_tools` is structurally always `[]` because `agent/core/tool_executor.py:903-920` hand-builds a 13-key `agent_config` literal that omits `enabled_tools` (consumer: `tools/workspace/check_system.py:1121-1131`, :1188-1193). Same defect: `enabled_tools_count` always 0 (`check_system.py:1715-1716,1735`). Fix so the field reports the seat's ACTUAL tool list, and if it can only ever be a config snapshot, label it as one in the payload — a field that reports a static fake must not be readable as the runtime truth.
3. WORKER-PANEL DUPLICATION (now unblocked by merge). Implement the identity-based streaming fix: give the turn's assistant message an identity; `worker_message`/`agent_responded` UPDATES that row and sets `is_final` instead of publishing a second one (`tools/workspace/worker_thread.py:719-735` publishes bus `assistant_message` for `turn`; :629-647 publishes `worker_message` for `agent_responded`; both reach the client via `bridge.py:1517-1533` → :1613-1624 and both map to role assistant in `web_ui/.../adaptWorkerEvent.js:259-273`). ALSO fix the false claim: `worker_thread.py:5757-5771` emits a global `WORKER_PARTIAL_RESULT` notice with `status:"running"` for a turn that may already be finished. DO NOT delete the `turn` publish — it is the only text emitter for a turn that never reaches `agent_responded` (paused mid-stream). Client `WorkerOutputPanel.jsx:46-72` `makeDedupKey` keys on each event's timestamp so it cannot collapse them; do not "fix" it there.
SEQUENCING DECISION: no code change lands while the operator is running the Final Test on `dev` — the worker edits the SAME working tree he builds from (`/home/jojo/PycharmProjects/ThoughtMachine-dev`). Implement only after his test reports, and then in an ISOLATED worktree, never by moving the main tree's HEAD.

## 2026-12-14 — **[MEASURED] W12 status — 2026 (commit cdd0ea79 + 8a7fa39c, ...

**[MEASURED] W12 status — 2026 (commit cdd0ea79 + 8a7fa39c, both LOCAL, unpushed: my env has no git credential, TM_GIT_ASKPASS_SECRET unset — operator must push).**

- **DONE** W12-1 cogwheel: `WorkerInstanceConfigModal.jsx` (new, 773 lines) + 13 tests. Reads `GET /workers/{name}/config/effective`, shows live vs template vs definition, per-field tier badges, two actions ("Apply to this instance now" = persist:false ephemeral, "Save to template" = inline confirm, persist:true, template-wide). Verdict block prints backend's own `tier/applied_live/durability/unpersisted_fields/persist_error`; 409 requires_respawn renders amber, no optimistically-false success.
- **DONE** W12-2 hierarchy: instances already nested under definitions (`worker-template-row` / `worker-instance-row`); added 2px `#45475a` left border + indent + explicit template/instance labels + `#N` chip with dedupe (`coder#2` no longer renders `#2` twice).
- **DONE (bug)** phantom `tools`: `/workers/active` never sends `tools`; normaliser's `?? []` made every instance claim "0 tools". Now `tools_reported` distinguishes absent ('—') from true empty array.
- **BLOCKED** W12-3 async "waiting on N workers" — needs Main Agent's event contract: event names, identity field (`turn_id`/`message_id`/hub `seq`), upsert-vs-append, whether a partial updates an existing id.
- **FIELD-NAME TRAP (costs a wrong payload if missed):** DEFINITION-side names ≠ CONFIG-side names. `max_tokens`→`token_limit`, `warning_threshold_tokens`→`token_monitor_warning_threshold`, `critical_threshold_tokens`→`token_monitor_critical_threshold`. `DEFINITION_CONFIG_FIELD_MAP` = agent/core/agent.py:192-204 (9 unique entries). `tools`/`description`/`name` are NOT AgentConfig fields ⇒ cannot go through the config POST at all.
- Tests after W12: 79 passed / 9 files. Full frontend suite last known: 1038 passed, 5 skipped, 0 failures.

## UI lane (Agent 2)

## 2026-12-19 — [MEASURED] 2026-12-19 — UI slice 4 landed as **PR #808** (ht...

[MEASURED] 2026-12-19 — UI slice 4 landed as **PR #808** (https://github.com/use-less-vars/ThoughtMachine/pull/808): branch `feat/ui-session-resource-rows`, commit `a9cfe8c6`, base dev `6b33ebbd`, 6 files +546/-8. Operator created it on the host with `gh pr create --body-file .thoughtmachine/tmp/pr-body-ui-session-resource-rows.md` (repo-relative path; container /workspace is a bind of ~/PycharmProjects/ThoughtMachine-dev so /workspace/... fails on the host). Pre-merge rebase check done: `2860dad4..6b33ebbd` touched 42 paths, NONE of ConfigPanel.jsx / data/apiContracts.js / styles.css / ConfigPanel.test.jsx -> no rebase needed.

## Open items

## 2026-12-26 — [PLAN] 2026-12-26 — KB staleness gate, date boundary (struct...

[PLAN] 2026-12-26 — KB staleness gate, date boundary (structural fix). `tools/kb_schema.py::staleness` compares a DATE-only `last_verified` with `git log --since=<date> --name-only`, and git resolves a bare date to that date at the CURRENT clock time — so the same-day boundary is decided by the clock, not by the data. Measured these days: on 2026-12-26 the gate was repo-wide red for 4 docs (`KB_SCHEMA_V2.md`, `brief_design_2026-12-17.md`, `contract_kb_link_design_2026-12-16.md`, `operator-dashboard.md`) and cleared with `last_verified: 2026-12-26` and no code change (#883 + #878). Durable fix: a timestamp (`last_verified_at`) or a per-path commit-time comparison — last commit time of each `verified_against` path vs the verification instant — so a doc re-verified the same day as its artifact is never mis-judged. Related ruling (operator, 2026-12-26): when `kb_audit --strict` is wired later, unify the two staleness gates (one shared dated register, or drop `verify_kb_alive`'s allowance list) — two contradictory gates on the same docs is a lie waiting to happen. Workaround in force until then: re-verify date = today.

